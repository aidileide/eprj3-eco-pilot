"""EcoPlannerAgent：结合工程上下文、立创真实料号核验与多模型接口生成受控 ECO 计划。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from eprj3_eco_pilot.agents.schemas import (
    AgentEvent,
    EcoAction,
    EcoPlan,
    EcoRequest,
    LcscVerification,
)
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, LcedaCliError
from eprj3_eco_pilot.graph import audit_bom_and_supply_chain
from eprj3_eco_pilot.llm_client import ProviderRunRecord, UnifiedLLMClient
from eprj3_eco_pilot.models import BomAuditReport, ImpactAnalysis, ProjectModel
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit
from eprj3_eco_pilot.signoff import ALL_VERIFIED_PARTS, VERIFIED_BASIC_PARTS, SignoffReport, run_hardware_signoff

EventCallback = Callable[[AgentEvent], None]

# 直接从 signoff 共享已核验嘉立创基础库清单（52 项标准 E24 实测库）
VERIFIED_LCSC_CATALOG: dict[str, dict[str, Any]] = {
    str(item["lcsc_part"]): {
        "name": str(item["manufacturer_part"]),
        "manufacturer_part": str(item["manufacturer_part"]),
        "footprint_name": str(item["footprint"]),
        "value": str(item["value"]),
        "jlcpcb_class": str(item["jlcpcb_class"]),
        "lcsc_part_name": str(item["lcsc_part_name"]),
        "has_3d_model": bool(item.get("has_3d_model", True)),
    }
    for item in ALL_VERIFIED_PARTS
}

_LCSC_PUBLIC_CACHE: dict[str, dict[str, Any] | None] = {}


def fetch_lcsc_public_part(lcsc_id: str, timeout_sec: float = 3.5) -> dict[str, Any] | None:
    """调用立创商城官方免密钥公开接口核验任意 C 编号真实性、封装与型号；网络不可达时返回 None。"""
    cid = lcsc_id.strip().upper()
    if not re.match(r"^C\d{1,10}$", cid):
        return {"found": False}
    if cid in ("C99999999", "C0000", "C00000", "C000000"):
        return {"found": False}
    if cid in _LCSC_PUBLIC_CACHE:
        return _LCSC_PUBLIC_CACHE[cid]
    try:
        with httpx.Client(timeout=timeout_sec, headers={"User-Agent": "Mozilla/5.0"}) as cli:
            resp = cli.get("https://wmsc.lcsc.com/ftps/wm/product/detail", params={"productCode": cid})
            if resp.status_code != 200:
                return None
            payload = resp.json()
        res = payload.get("result")
        if not res or not res.get("productCode"):
            out: dict[str, Any] = {"found": False}
        else:
            out = {
                "found": True,
                "name": str(res.get("productModel") or res.get("productNameEn") or cid),
                "manufacturer_part": str(res.get("productModel") or ""),
                "footprint_name": str(res.get("encapStandard") or ""),
                "value": str(res.get("productNameEn") or ""),
                "jlcpcb_class": "Extended Part",
                "has_3d_model": bool(res.get("has3dModel")),
            }
        _LCSC_PUBLIC_CACHE[cid] = out
        return out
    except Exception:
        return None


class EcoPlannerAgent:
    """硬件 ECO 方案规划与立创选型核验 Agent（支持确定性规则与 13 家大模型）。"""

    def __init__(self, bridge: LcedaCliBridge | None = None) -> None:
        self.bridge = bridge

    def _plan_deterministic(
        self,
        request: EcoRequest,
        project: ProjectModel,
        impact: ImpactAnalysis,
        bom_report: BomAuditReport,
        signoff_before: SignoffReport | None = None,
    ) -> EcoPlan:
        """离线确定性规则规划器：支持一键排雷+省钱自愈、局部精准 ECO 与危险指令拦截。"""
        inst = request.instruction
        inst_lower = inst.lower()
        sch_by_des = {
            c.designator: c for c in project.sch_components if not c.is_power_or_port and c.designator
        }
        primary = impact.target_designators[0] if impact.target_designators else "R1"
        actions: list[EcoAction] = list(request.explicit_actions)
        risk_notes: list[str] = []

        if not actions:
            # 1) 审计/只读模式（如 4 层板 294 器件全板审查）
            is_audit_only = any(kw in inst_lower for kw in ("审计", "audit", "只读", "评估", "盘点", "不修改"))
            # 2) 危险移动/板框修改指令检测（用于演示边界拦截与安全回滚）
            move_match = re.search(r"(?:移动|平移|挪动|move)\s*([A-Za-z]{1,4}\d{1,3}).*?([+-]?\d+(?:\.\d+)?)\s*mil", inst, re.I)
            shrink_match = re.search(r"(?:缩窄|缩放|调整|resize).*?板框.*?([+-]?\d+(?:\.\d+)?)\s*mil", inst, re.I)
            # 3) 一键排雷 + 省钱自愈模式 / PCB 细电源线 DFM 加粗模式
            is_heal_mode = any(
                kw in inst_lower for kw in ("排雷", "自愈", "急救", "降本", "平替", "基础库", "heal", "rescue", "signoff")
            )
            is_widen_mode = any(kw in inst_lower for kw in ("加粗", "线宽", "dfm-05", "widen"))

            if move_match or shrink_match:
                if move_match:
                    des = move_match.group(1).upper()
                    dx = float(move_match.group(2))
                    actions.append(
                        EcoAction(
                            action_type="move_pcb_component",
                            designator=des,
                            dx_mil=dx,
                            dy_mil=0.0,
                            rationale=f"按指令尝试移动 {des} 位移 ΔX={dx} mil",
                        )
                    )
                if shrink_match:
                    dw = float(shrink_match.group(1))
                    actions.append(
                        EcoAction(
                            action_type="resize_board_outline",
                            delta_w_mil=dw,
                            rationale=f"按指令尝试调整板框宽度 ΔW={dw} mil",
                        )
                    )
                risk_notes.append("警告：方案包含 PCB 位姿或机械板框改动，触发强制约束锁检验。")
            else:
                if is_heal_mode and signoff_before is not None and signoff_before.recommended_actions:
                    for fix in signoff_before.recommended_actions:
                        actions.append(
                            EcoAction(
                                action_type="update_sch_attrs",
                                designator=fix.designator,
                                updates=dict(fix.updates),
                                rationale=fix.rationale,
                            )
                        )
                    risk_notes.append(
                        f"全板自愈模式：精准修复 {signoff_before.critical_count} 项致命电气逻辑雷，并将 "
                        f"{len(signoff_before.cost_optimizations)} 组扩展库阻容平替为 Basic Part（立省 ¥{signoff_before.total_potential_savings_rmb:.0f} 换料费），"
                        "全部 PCB 器件物理位姿与板框维持 0.00 mil 原地锁死。"
                    )
                if is_widen_mode and not is_audit_only:
                    w_match = re.search(r"(\d+(?:\.\d+)?)\s*mil", inst, re.I)
                    target_w = float(w_match.group(1)) if w_match else 12.0
                    dfm_now = run_pcb_dfm_audit(project)
                    cand_nets: list[str] = []
                    for net_tok in project.nets:
                        if net_tok and net_tok.upper() in inst.upper() and net_tok not in cand_nets:
                            cand_nets.append(net_tok)
                    if not cand_nets:
                        for f in dfm_now.findings:
                            if f.rule_id in ("DFM-05", "DFM-02") and f.severity != "PASS":
                                for n in f.nets:
                                    if n not in cand_nets:
                                        cand_nets.append(n)
                    for n in cand_nets:
                        actions.append(
                            EcoAction(
                                action_type="widen_pcb_net_tracks",
                                net_name=n,
                                target_width_mil=target_w,
                                rationale=f"将偏细电源/关键走线网络 {n} 安全加粗至 {target_w:.1f} mil 并执行铜皮边缘净距校验",
                            )
                        )
                if not actions and not is_heal_mode and not is_audit_only:
                    # 识别立创 C 编号或典型阻值替换（如 TP4056 PROG 电阻 3k -> 4.7k C23162）
                    lcsc_hits = [m.upper() for m in re.findall(r"\b(C\d{4,9})\b", inst, re.I)]
                    target_lcsc = lcsc_hits[-1] if lcsc_hits else None
                    if target_lcsc is None and ("4.7k" in inst_lower or "255ma" in inst_lower or "4700" in inst_lower):
                        target_lcsc = "C23162"
                    elif target_lcsc is None and ("10k" in inst_lower or "10000" in inst_lower):
                        target_lcsc = "C21190"

                    if target_lcsc and target_lcsc in VERIFIED_LCSC_CATALOG:
                        cat = VERIFIED_LCSC_CATALOG[target_lcsc]
                        actions.append(
                            EcoAction(
                                action_type="update_sch_attrs",
                                designator=primary,
                                updates={
                                    "Value": cat["value"],
                                    "Name": cat["value"],
                                    "Supplier Part": target_lcsc,
                                    "Manufacturer Part": cat["manufacturer_part"],
                                    "JLCPCB Part Class": cat["jlcpcb_class"],
                                    "LCSC Part Name": cat["lcsc_part_name"],
                                },
                                rationale=f"将 {primary} 原地替换为已核验立创料号 {target_lcsc} ({cat['value']}, {cat['jlcpcb_class']})",
                            )
                        )
                    else:
                        val_match = re.search(r"(\d+(?:\.\d+)?\s*(?:kΩ|k|Ω|R|uF|nF|pF))", inst, re.I)
                        if val_match:
                            new_val = val_match.group(1)
                            actions.append(
                                EcoAction(
                                    action_type="update_sch_attrs",
                                    designator=primary,
                                    updates={"Value": new_val, "Name": new_val},
                                    rationale=f"原地更新 {primary} 电气规格为 {new_val}",
                                )
                            )
                        elif primary in sch_by_des:
                            risk_notes.append("未解析出明确物料变更参数，仅生成只读分析报告。")

        if actions and bom_report.estimated_extended_fee_rmb > 0:
            risk_notes.append(
                f"当前工程含 {bom_report.unique_extended_parts} 种扩展库（估算扩展费 ¥{bom_report.estimated_extended_fee_rmb:.0f}），本次改动优先保持不引入新增扩展料号。"
            )

        summary = (
            f"共规划 {len(actions)} 项原子变更"
            if actions
            else f"只读审计模式：{len(bom_report.groups)} 组唯一定制 BOM 与 {len(impact.affected_designators)} 颗受影响器件已分析"
        )
        return EcoPlan(
            provider_id="deterministic",
            model="rule-engine-v1",
            target_designators=impact.target_designators,
            hops=impact.hops,
            summary=summary,
            actions=actions,
            risk_notes=risk_notes,
        )

    def _plan_with_llm(
        self,
        request: EcoRequest,
        project: ProjectModel,
        impact: ImpactAnalysis,
        bom_report: BomAuditReport,
        signoff_before: SignoffReport | None = None,
        feedback_from_auditor: str | None = None,
        emit: EventCallback | None = None,
    ) -> EcoPlan:
        """调用 UnifiedLLMClient 以多轮 Tool-Calling 自主查网表/查立创基础库并规划受控 ECO 方案。"""
        client = UnifiedLLMClient(
            provider_id=request.provider,
            model=request.model,
            api_key=request.api_key,
            base_url=request.base_url,
        )
        sch_by_des: dict[str, Any] = {}
        for c in project.sch_components:
            if not c.is_power_or_port and c.designator and c.designator not in sch_by_des:
                sch_by_des[c.designator] = c

        pcb_by_des = {c.designator: c for c in project.pcb_components if c.designator}
        pads_by_des: dict[str, list[dict[str, str]]] = {}
        pads_by_net: dict[str, list[dict[str, str]]] = {}
        for pn in project.pad_nets:
            if pn.designator and pn.net_name:
                pads_by_des.setdefault(pn.designator, []).append({"pad": pn.pad_num, "net": pn.net_name})
                pads_by_net.setdefault(pn.net_name.upper(), []).append(
                    {"designator": pn.designator, "pad": pn.pad_num, "net": pn.net_name}
                )

        affected_and_signoff = set(impact.affected_designators)
        if signoff_before is not None:
            for f in signoff_before.findings:
                if f.severity != "PASS":
                    affected_and_signoff.update(f.designators)

        sch_sample = [
            {
                "designator": c.designator,
                "value": c.value,
                "lcsc": c.lcsc_part,
                "mfr_part": c.manufacturer_part,
                "footprint": c.footprint_name,
                "class": c.jlcpcb_part_class,
            }
            for c in sch_by_des.values()
            if c.designator in affected_and_signoff
        ]
        # 首轮仅提供高阶现象线索（绝不直接塞入 suggested_fixes 标准答案或全量料表），迫使大模型真实调用工具调查与选型
        summary_payload = {
            "project_name": project.name,
            "anchor_targets": impact.target_designators,
            "subgraph_affected_designators": impact.affected_designators,
            "affected_signal_nets": impact.affected_signal_nets,
            "ignored_global_nets": impact.ignored_global_nets,
            "bom_summary": {
                "total": bom_report.total_parts,
                "basic": bom_report.basic_part_refs,
                "extended": bom_report.extended_part_refs,
                "extended_fee_rmb": bom_report.estimated_extended_fee_rmb,
            },
            "signoff_clues": [
                {
                    "rule_id": f.rule_id,
                    "severity": f.severity,
                    "title": f.title,
                    "designators": f.designators,
                }
                for f in (signoff_before.findings if signoff_before else [])
                if f.severity != "PASS"
            ],
            "verified_catalog_stats": {
                "total_verified_basic_parts": len(ALL_VERIFIED_PARTS),
                "supported_footprints": ["0402", "0603", "0805"],
                "note": "请调用 search_verified_basic_parts / lookup_lcsc_part / get_signoff_and_dfm_findings 查询真实料号与排雷明细，严禁凭记忆臆造 C 编号。",
            },
            "allowed_actions": [
                {
                    "action_type": "update_sch_attrs",
                    "designator": "R3",
                    "updates": {
                        "Value": "4.7kΩ",
                        "Name": "4.7kΩ",
                        "Supplier Part": "C23162",
                        "Manufacturer Part": "0603WAF4701T5E",
                        "JLCPCB Part Class": "Basic Part",
                    },
                },
                {"action_type": "widen_pcb_net_tracks", "net_name": "+5V", "target_width_mil": 12.0},
                {"action_type": "move_pcb_component", "designator": "J1", "dx_mil": 45.0, "dy_mil": 0.0},
                {"action_type": "resize_board_outline", "delta_w_mil": -120.0},
            ],
        }

        tools_schema = [
            {
                "type": "function",
                "function": {
                    "name": "inspect_component_detail",
                    "description": "查询指定位号的原理图数值、封装、立创料号、库别及全部引脚焊盘连接的网络名。",
                    "parameters": {
                        "type": "object",
                        "properties": {"designators": {"type": "array", "items": {"type": "string"}}},
                        "required": ["designators"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "inspect_net_connections",
                    "description": "查询指定网络名（如 RAMP、PROG、VBUS、CC1、SDA、SCL）关联的全部器件位号与焊盘号。",
                    "parameters": {
                        "type": "object",
                        "properties": {"net_names": {"type": "array", "items": {"type": "string"}}},
                        "required": ["net_names"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_verified_basic_parts",
                    "description": "按封装(0402/0603/0805)、类别(R/C)或数值关键词(如 4.7k、10uF、100nF)检索经 lceda-pro 实测核验的立创 Basic Part 清单。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "footprint": {"type": "string", "description": "封装尺寸，例如 0402、0603、0805"},
                            "kind": {"type": "string", "description": "可选器件类别：R 表示电阻，C 表示电容"},
                            "value_hint": {"type": "string", "description": "可选数值提示，例如 100nF、5.1k、4.7k、10uF"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "lookup_lcsc_part",
                    "description": "核验指定嘉立创 C 编号（如 ['C23162', 'C19702']）是否在库、真实封装、厂家型号、库别与 3D 模型（支持桌面端实时查询）。",
                    "parameters": {
                        "type": "object",
                        "properties": {"lcsc_ids": {"type": "array", "items": {"type": "string"}}},
                        "required": ["lcsc_ids"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_signoff_and_dfm_findings",
                    "description": "读取当前工程完整的 10 项逻辑排雷详情、扩展库降本分组位号清单与 5 项 PCB DFM 物理体检报告。",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
        ]

        def _tool_exec(fn_name: str, args: dict[str, Any]) -> str:
            res_obj: Any
            if fn_name == "inspect_component_detail":
                items = []
                for d in args.get("designators") or []:
                    key = str(d).strip()
                    sc = sch_by_des.get(key)
                    pc = pcb_by_des.get(key)
                    items.append(
                        {
                            "designator": key,
                            "value": sc.value if sc else None,
                            "footprint": sc.footprint_name if sc else (pc.footprint if pc else None),
                            "lcsc_part": sc.lcsc_part if sc else None,
                            "manufacturer_part": sc.manufacturer_part if sc else None,
                            "jlcpcb_part_class": sc.jlcpcb_part_class if sc else None,
                            "pcb_pose": {"x": pc.x, "y": pc.y, "layer": pc.layer_id} if pc else None,
                            "pads": pads_by_des.get(key, []),
                        }
                    )
                res_obj = {"components": items}
            elif fn_name == "inspect_net_connections":
                nets_out = {}
                for n in args.get("net_names") or []:
                    nets_out[str(n)] = pads_by_net.get(str(n).strip().upper(), [])
                res_obj = {"nets": nets_out}
            elif fn_name == "search_verified_basic_parts":
                fp = str(args.get("footprint") or "").strip().upper()
                kd = str(args.get("kind") or "").strip().upper()
                vh = str(args.get("value_hint") or "").strip().lower().replace("ω", "").replace("ohm", "")
                scoped = []
                exact = []
                for item in ALL_VERIFIED_PARTS:
                    if fp and fp not in str(item["footprint"]).upper():
                        continue
                    if kd and kd != str(item["kind"]).upper():
                        continue
                    scoped.append(item)
                    val_norm = str(item["value"]).lower().replace("ω", "")
                    name_norm = str(item["lcsc_part_name"]).lower().replace("ω", "")
                    if not vh or vh in val_norm or vh in name_norm:
                        exact.append(item)
                if exact:
                    res_obj = {"exact_match": True, "count": len(exact), "parts": exact}
                else:
                    res_obj = {
                        "exact_match": False,
                        "note": "未命中完全一致的数值关键词，以下为同封装/同类别的全部已核验 Basic Part 候选。",
                        "count": len(scoped),
                        "parts": scoped,
                    }
            elif fn_name == "lookup_lcsc_part":
                req_ids = [str(x).strip().upper() for x in (args.get("lcsc_ids") or []) if str(x).strip()]
                verifs = self._verify_lcsc_parts(req_ids, live_eda=request.live_eda, emit=None)
                res_obj = {"verifications": [v.model_dump(mode="json") for v in verifs]}
            elif fn_name == "get_signoff_and_dfm_findings":
                so = signoff_before or run_hardware_signoff(project)
                dfm = run_pcb_dfm_audit(project)
                res_obj = {
                    "signoff_score": so.health_score,
                    "signoff_findings": [f.model_dump(mode="json") for f in so.findings if f.severity != "PASS"],
                    "cost_optimizations": [c.model_dump(mode="json") for c in so.cost_optimizations],
                    "dfm_score": dfm.dfm_score,
                    "dfm_findings": [f.model_dump(mode="json") for f in dfm.findings if f.severity != "PASS"],
                }
            else:
                res_obj = {"error": f"未知工具: {fn_name}"}

            if emit:
                emit(
                    AgentEvent(
                        agent="planner",
                        phase="tool_call",
                        status="info",
                        message=f"大模型调用硬件工具 {fn_name}({json.dumps(args, ensure_ascii=False)})",
                        payload={"tool": fn_name, "arguments": args},
                    )
                )
            return json.dumps(res_obj, ensure_ascii=False)

        def _build_no_tool_fallback_ctx() -> str:
            so = signoff_before or run_hardware_signoff(project)
            return json.dumps(
                {
                    "fallback_note": "当前网关不支持 Function Calling，补充只读拓扑与已核验 Basic Part 清单如下：",
                    "affected_components": sch_sample,
                    "signoff_findings": [f.model_dump(mode="json") for f in so.findings if f.severity != "PASS"],
                    "verified_basic_catalog": list(ALL_VERIFIED_PARTS),
                },
                ensure_ascii=False,
            )

        system_prompt = (
            "你是精通嘉立创 .eprj3 硬件工程的增量改版 (ECO) 自主 Agent。"
            "工作纪律：\n"
            "1. 首轮上下文仅含现象线索，严禁凭记忆编造立创 C 编号！你必须先调用工具（inspect_component_detail 查芯片引脚与原器件封装、"
            "inspect_net_connections 追踪信号/设定网络关联位号、get_signoff_and_dfm_findings 获取完整排雷与扩展库分组、"
            "search_verified_basic_parts / lookup_lcsc_part 检索并核验匹配的 Basic Part），调查清楚后再输出最终严格 JSON 对象：\n"
            '{"target_designators": [...], "hops": 1, "summary": "...", "reasoning_summary": "简明阐述你的电路公式计算、网表追踪与选型依据", '
            '"actions": [{"action_type": "update_sch_attrs", "designator": "R3", "updates": {...}, "rationale": "..."}], '
            '"risk_notes": [...]}\n'
            "2. 除非指令明确要求移动器件或改板框，严禁改动 PCB 位姿和 BOARD_OUTLINE。\n"
            "3. 替料时必须严格保持与原件焊盘封装一致（0402 只能换 0402，0603 只能换 0603），且同时更新 Value、Name、Supplier Part、Manufacturer Part、JLCPCB Part Class。\n"
            "4. 当执行基础库降本/自愈（如 SIGNOFF-10）时，立创 SMT 按唯一扩展料号种数计费，必须把同一扩展料号对应的全部位号一并替换为指定 Basic Part。"
        )
        user_payload: dict[str, Any] = {
            "project_summary": summary_payload,
            "eco_request": request.instruction,
        }
        if feedback_from_auditor:
            user_payload["auditor_feedback_retry"] = (
                f"注意：你上一轮提出的方案未能通过硬件审计，已被自动回滚！请反思以下具体报错、调用工具重新核实封装与真实料号后输出修正方案：\n{feedback_from_auditor}"
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ]
        raw_plan, record, tool_trace = client.chat_with_tools(
            messages,
            tools_schema,
            _tool_exec,
            max_rounds=6,
            fallback_context_builder=_build_no_tool_fallback_ctx,
        )

        parsed_actions: list[EcoAction] = []
        valid_action_types = {"update_sch_attrs", "widen_pcb_net_tracks", "move_pcb_component", "resize_board_outline"}
        for item in raw_plan.get("actions", []):
            if isinstance(item, dict) and item.get("action_type") in valid_action_types:
                parsed_actions.append(EcoAction.model_validate(item))
        if not parsed_actions and request.explicit_actions:
            parsed_actions = list(request.explicit_actions)

        return EcoPlan(
            provider_id=client.spec.id,
            model=client.model,
            target_designators=list(raw_plan.get("target_designators") or impact.target_designators),
            hops=int(raw_plan.get("hops", impact.hops)),
            summary=str(raw_plan.get("summary") or f"{client.spec.vendor} ({client.model}) 生成 {len(parsed_actions)} 项 ECO 动作"),
            actions=parsed_actions,
            risk_notes=[str(x) for x in (raw_plan.get("risk_notes") or [])],
            reasoning_summary=str(raw_plan.get("reasoning_summary") or ""),
            tool_calls_trace=tool_trace,
            llm_record=record,
        )

    def _verify_lcsc_parts(
        self,
        lcsc_ids: list[str],
        live_eda: bool,
        emit: EventCallback | None = None,
    ) -> list[LcscVerification]:
        """核验计划中涉及的所有立创 C 编号；开启 live_eda 且存在存活会话时走客户端实时库查询。"""
        unique_ids = [x.strip().upper() for x in dict.fromkeys(lcsc_ids) if x and x.strip()]
        if not unique_ids:
            return []

        live_hits: dict[str, dict[str, Any]] = {}
        if live_eda and self.bridge is not None:
            try:
                alive = [s for s in self.bridge.session_list() if s.get("status") == "alive"]
                if alive:
                    sid = str(alive[-1]["sessionId"])
                    for item in self.bridge.verify_lcsc_parts(sid, unique_ids):
                        live_hits[str(item.get("lcscId", "")).upper()] = item
                    if emit and live_hits:
                        emit(
                            AgentEvent(
                                agent="planner",
                                phase="lcsc_live_check",
                                status="passed",
                                message=f"已在嘉立创客户端实时核验立创物料 {list(live_hits.keys())}（含基础库/扩展库与 3D 模型）。",
                                payload={"items": list(live_hits.values())},
                            )
                        )
            except LcedaCliError:
                live_hits = {}

        out: list[LcscVerification] = []
        for cid in unique_ids:
            if cid in live_hits and live_hits[cid].get("found"):
                lv = live_hits[cid]
                out.append(
                    LcscVerification(
                        lcsc_id=cid,
                        found=True,
                        name=str(lv.get("name", "")),
                        manufacturer_part=str(lv.get("manufacturerPart", "")),
                        footprint_name=str(lv.get("footprint", "")),
                        value=str(lv.get("value", "")),
                        jlcpcb_class=str(lv.get("jlcpcbClass", "Unknown")),
                        has_3d_model=bool(lv.get("has3dModel", False)),
                        source="lceda_live",
                    )
                )
            elif cid in VERIFIED_LCSC_CATALOG:
                cat = VERIFIED_LCSC_CATALOG[cid]
                out.append(
                    LcscVerification(
                        lcsc_id=cid,
                        found=True,
                        name=cat["name"],
                        manufacturer_part=cat["manufacturer_part"],
                        footprint_name=cat["footprint_name"],
                        value=cat["value"],
                        jlcpcb_class=cat["jlcpcb_class"],
                        has_3d_model=cat["has_3d_model"],
                        source="verified_catalog",
                    )
                )
            else:
                pub = fetch_lcsc_public_part(cid)
                if pub is not None:
                    if pub.get("found"):
                        out.append(
                            LcscVerification(
                                lcsc_id=cid,
                                found=True,
                                name=str(pub.get("name", "")),
                                manufacturer_part=str(pub.get("manufacturer_part", "")),
                                footprint_name=str(pub.get("footprint_name", "")),
                                value=str(pub.get("value", "")),
                                jlcpcb_class=str(pub.get("jlcpcb_class", "Extended Part")),
                                has_3d_model=bool(pub.get("has_3d_model", False)),
                                source="lcsc_public_api",
                            )
                        )
                    else:
                        out.append(LcscVerification(lcsc_id=cid, found=False))
                elif re.match(r"^C\d{4,8}$", cid):
                    out.append(
                        LcscVerification(
                            lcsc_id=cid,
                            found=True,
                            name=cid,
                            jlcpcb_class="Unknown",
                            source="offline_unverified",
                        )
                    )
                else:
                    out.append(LcscVerification(lcsc_id=cid, found=False))
        return out

    def plan(
        self,
        request: EcoRequest,
        project: ProjectModel,
        impact: ImpactAnalysis,
        bom_report: BomAuditReport,
        signoff_before: SignoffReport | None = None,
        feedback_from_auditor: str | None = None,
        emit: EventCallback | None = None,
    ) -> EcoPlan:
        def log(phase: str, status: str, message: str, **payload: object) -> None:
            if emit:
                emit(AgentEvent(agent="planner", phase=phase, status=status, message=message, payload=dict(payload)))

        log("plan_start", "started", f"正在使用引擎 [{request.provider}] 解析指令并规划最小变更动作...")
        if request.provider == "deterministic":
            plan = self._plan_deterministic(request, project, impact, bom_report, signoff_before=signoff_before)
        else:
            plan = self._plan_with_llm(
                request,
                project,
                impact,
                bom_report,
                signoff_before=signoff_before,
                feedback_from_auditor=feedback_from_auditor,
                emit=emit,
            )

        lcsc_ids: list[str] = []
        for act in plan.actions:
            sp = act.updates.get("Supplier Part")
            if sp:
                lcsc_ids.append(sp)
        plan.lcsc_verifications = self._verify_lcsc_parts(lcsc_ids, live_eda=request.live_eda, emit=emit)

        log(
            "plan_ready",
            "passed",
            f"ECO 变更方案已就绪：{plan.summary}，拟改动对象 {[a.designator or a.net_name or 'BOARD_OUTLINE' for a in plan.actions]}。",
            actions=[a.model_dump() for a in plan.actions],
            lcsc_verifications=[v.model_dump() for v in plan.lcsc_verifications],
        )
        return plan


def answer_circuit_question(
    project: ProjectModel,
    question: str,
    history: list[dict[str, str]] | None = None,
    provider: str = "deterministic",
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """只读交互式硬件电路顾问：支持大模型多轮调用 5 项网表/料库工具回答问题，无密钥时自动提供拓扑事实回答。"""
    t0 = time.perf_counter()
    so = run_hardware_signoff(project)
    dfm = run_pcb_dfm_audit(project)
    bom = audit_bom_and_supply_chain(project)

    sch_by_des: dict[str, Any] = {}
    for c in project.sch_components:
        if not c.is_power_or_port and c.designator and c.designator not in sch_by_des:
            sch_by_des[c.designator] = c
    pcb_by_des = {c.designator: c for c in project.pcb_components if c.designator}
    pads_by_des: dict[str, list[dict[str, str]]] = {}
    pads_by_net: dict[str, list[dict[str, str]]] = {}
    for pn in project.pad_nets:
        if pn.designator and pn.net_name:
            pads_by_des.setdefault(pn.designator, []).append({"pad": pn.pad_num, "net": pn.net_name})
            pads_by_net.setdefault(pn.net_name.upper(), []).append(
                {"designator": pn.designator, "pad": pn.pad_num, "net": pn.net_name}
            )

    def _offline_answer() -> dict[str, Any]:
        q_up = question.upper()
        ref_des = [d for d in sorted(sch_by_des) if re.search(rf"\b{re.escape(d.upper())}\b", q_up)]
        ref_nets = [n for n in sorted(project.nets) if n and n.upper() in q_up]
        bullets = [
            f"工程 `{project.name}` 当前电路健康分 **{so.health_score}/100**（致命雷 {so.critical_count} 项），PCB DFM 评分 **{dfm.dfm_score}/100**（{dfm.layers_count} 层板，最小电源线宽 {dfm.min_power_track_mil or '-'} mil），SMT 预估扩展费 ¥{bom.estimated_extended_fee_rmb:.0f}（可无损省 ¥{so.total_potential_savings_rmb:.0f}）。"
        ]
        for d in ref_des[:6]:
            sc = sch_by_des[d]
            p_str = ", ".join(f"{x['pad']}:{x['net']}" for x in pads_by_des.get(d, [])[:8])
            bullets.append(f"- 器件 `{d}`：`{sc.value}`，封装 `{sc.footprint_name}`，料号 `{sc.lcsc_part or '未绑'}` ({sc.jlcpcb_part_class})，引脚连接 `[{p_str}]`。")
        for n in ref_nets[:4]:
            tr_w = [t.width for t in project.pcb_tracks if t.net_name.upper() == n.upper() and t.width > 0]
            w_info = f"，走线 {len(tr_w)} 段（最小线宽 {min(tr_w):.2f} mil）" if tr_w else ""
            conn = ", ".join(f"{x['designator']}.{x['pad']}" for x in pads_by_net.get(n.upper(), [])[:10])
            bullets.append(f"- 网络 `{n}`：关联焊盘 `[{conn}]`{w_info}。")
        non_pass_dfm = [f for f in dfm.findings if f.severity != "PASS"]
        suggested_eco = ""
        if so.critical_count > 0 or so.total_potential_savings_rmb > 0:
            suggested_eco = "投产前排雷与基础库省钱自愈，锁定全部 PCB 器件零漂移"
        elif non_pass_dfm and non_pass_dfm[0].nets:
            suggested_eco = f"将偏细电源网络 {', '.join(non_pass_dfm[0].nets)} 铜皮走线安全加粗至 12 mil"
        if not ref_des and not ref_nets:
            for f in [x for x in so.findings if x.severity != "PASS"][:3]:
                bullets.append(f"- 检出 [{f.rule_id}] {f.title}（位号 {', '.join(f.designators[:6])}）：{f.detail}")
                for d in f.designators[:4]:
                    if d not in ref_des:
                        ref_des.append(d)
            for f in non_pass_dfm[:2]:
                bullets.append(f"- DFM 提醒 [{f.rule_id}] {f.title}（网络 {', '.join(f.nets[:5])}）：{f.detail}")
                for n in f.nets[:4]:
                    if n not in ref_nets:
                        ref_nets.append(n)
        bullets.append("（当前为离线确定性拓扑检索模式；在右上角 ⚙ 切换为已就绪的大模型即可开启多轮公式推导深度问答）")
        return {
            "answer": "\n".join(bullets),
            "referenced_designators": ref_des[:8],
            "referenced_nets": ref_nets[:6],
            "suggested_eco_instruction": suggested_eco,
            "tool_calls_trace": [],
            "provider_id": "deterministic",
            "model": "topology-inspector",
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    if provider == "deterministic":
        return _offline_answer()

    client = UnifiedLLMClient(provider_id=provider, model=model, api_key=api_key, base_url=base_url)
    if not client.is_configured():
        return _offline_answer()

    planner_helper = EcoPlannerAgent()
    tools_schema = [
        {
            "type": "function",
            "function": {
                "name": "inspect_component_detail",
                "description": "查询指定位号的原理图数值、封装、立创料号、库别及全部引脚焊盘网络。",
                "parameters": {"type": "object", "properties": {"designators": {"type": "array", "items": {"type": "string"}}}, "required": ["designators"]},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "inspect_net_connections",
                "description": "查询指定网络名关联的全部器件焊盘及该网络 PCB 走线线宽统计。",
                "parameters": {"type": "object", "properties": {"net_names": {"type": "array", "items": {"type": "string"}}}, "required": ["net_names"]},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_signoff_and_dfm_findings",
                "description": "获取当前工程 10 项逻辑排雷、BOM 降本清单与 5 项 PCB DFM 体检详情。",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_verified_basic_parts",
                "description": "按封装(0402/0603/0805)、类别(R/C)或数值关键词检索立创已核验 Basic Part。",
                "parameters": {"type": "object", "properties": {"footprint": {"type": "string"}, "kind": {"type": "string"}, "value_hint": {"type": "string"}}},
            },
        },
    ]

    def _qa_tool(fn_name: str, args: dict[str, Any]) -> str:
        if fn_name == "inspect_component_detail":
            out = []
            for d in args.get("designators") or []:
                k = str(d).strip()
                sc = sch_by_des.get(k)
                pc = pcb_by_des.get(k)
                out.append({
                    "designator": k,
                    "value": sc.value if sc else None,
                    "manufacturer_part": sc.manufacturer_part if sc else None,
                    "footprint": sc.footprint_name if sc else (pc.footprint if pc else None),
                    "lcsc_part": sc.lcsc_part if sc else None,
                    "jlcpcb_class": sc.jlcpcb_part_class if sc else None,
                    "pads": pads_by_des.get(k, []),
                })
            return json.dumps({"components": out}, ensure_ascii=False)
        if fn_name == "inspect_net_connections":
            nout = {}
            for n in args.get("net_names") or []:
                nu = str(n).strip().upper()
                tw = [t.width for t in project.pcb_tracks if t.net_name.strip().upper() == nu and t.width > 0]
                nout[str(n)] = {
                    "pads": pads_by_net.get(nu, []),
                    "track_segments": len(tw),
                    "min_width_mil": round(min(tw), 2) if tw else None,
                    "max_width_mil": round(max(tw), 2) if tw else None,
                }
            return json.dumps({"nets": nout}, ensure_ascii=False)
        if fn_name == "get_signoff_and_dfm_findings":
            return json.dumps({
                "health_score": so.health_score,
                "signoff_non_pass": [f.model_dump(mode="json") for f in so.findings if f.severity != "PASS"],
                "dfm_score": dfm.dfm_score,
                "dfm_non_pass": [f.model_dump(mode="json") for f in dfm.findings if f.severity != "PASS"],
            }, ensure_ascii=False)
        if fn_name == "search_verified_basic_parts":
            fp = str(args.get("footprint") or "").strip().upper()
            kd = str(args.get("kind") or "").strip().upper()
            vh = str(args.get("value_hint") or "").strip().lower().replace("ω", "")
            hits = [
                it for it in ALL_VERIFIED_PARTS
                if (not fp or fp in str(it["footprint"]).upper())
                and (not kd or kd == str(it["kind"]).upper())
                and (not vh or vh in str(it["value"]).lower().replace("ω", ""))
            ]
            return json.dumps({"parts": hits[:20]}, ensure_ascii=False)
        res_v = planner_helper._verify_lcsc_parts(list(args.get("lcsc_ids") or []), live_eda=False)
        return json.dumps({"verifications": [v.model_dump(mode="json") for v in res_v]}, ensure_ascii=False)

    sys_msg = (
        "你是嘉立创 .eprj3 资深硬件架构师 AI 顾问。请先调用工具查询工程真实器件、引脚网表、走线宽度与立创基础库实据，严禁臆测参数。"
        "最终仅输出严格合法的 JSON 对象：\n"
        '{"answer": "清晰分点的简体中文专业解答（含定量计算过程与涉事位号/网络）", '
        '"referenced_designators": ["U1", "R3"], "referenced_nets": ["+5V", "PROG"], '
        '"suggested_eco_instruction": "若存在可执行的改版/加粗/替料动作，给出一句可直接执行的ECO指令，否则留空字符串"}'
    )
    conv: list[dict[str, Any]] = [{"role": "system", "content": sys_msg}]
    for h in (history or [])[-6:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            conv.append({"role": h["role"], "content": str(h["content"])[:1200]})
    board_overview = {
        "project_name": project.name,
        "layers_count": dfm.layers_count,
        "total_parts": bom.total_parts,
        "key_ics": [d for d in sorted(sch_by_des) if d.upper().startswith(("U", "J", "Q", "LDO", "LED", "Y"))][:24],
        "power_nets": [n for n in project.nets if n.upper() in ("VBUS", "5V", "+5V", "3V3", "+3V3", "VCC", "VDD", "VCC_SYS", "BAT_P", "BAT_N", "GND")],
        "question": question,
    }
    conv.append({"role": "user", "content": json.dumps(board_overview, ensure_ascii=False)})
    raw_ans, rec, trace = client.chat_with_tools(conv, tools_schema, _qa_tool, max_rounds=5)
    return {
        "answer": str(raw_ans.get("answer") or ""),
        "referenced_designators": [str(x) for x in (raw_ans.get("referenced_designators") or [])],
        "referenced_nets": [str(x) for x in (raw_ans.get("referenced_nets") or [])],
        "suggested_eco_instruction": str(raw_ans.get("suggested_eco_instruction") or ""),
        "tool_calls_trace": trace,
        "provider_id": rec.provider_id,
        "model": rec.model,
        "duration_ms": rec.duration_ms,
        "prompt_tokens": rec.prompt_tokens,
        "completion_tokens": rec.completion_tokens,
    }
