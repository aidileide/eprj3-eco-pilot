"""EcoMultiAgentOrchestrator：串联四大硬件专家 Agent、支持自主反思纠错闭环与方向 9 AI 语义审图。"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from eprj3_eco_pilot.agents.auditor_agent import HardwareAuditorAgent
from eprj3_eco_pilot.agents.executor_agent import ExecutionBridgeAgent
from eprj3_eco_pilot.agents.planner_agent import EcoPlannerAgent
from eprj3_eco_pilot.agents.schemas import AgentEvent, AgentRunResult, EcoRequest
from eprj3_eco_pilot.agents.topology_agent import TopologyImpactAgent
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge
from eprj3_eco_pilot.llm_client import PROVIDERS_BY_ID, UnifiedLLMClient
from eprj3_eco_pilot.models import ProjectModel
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.pcb_dfm import PcbDfmSummary, run_pcb_dfm_audit
from eprj3_eco_pilot.signoff import SignoffReport, run_hardware_signoff

EventCallback = Callable[[AgentEvent], None]

_UNSAFE_MOVE_RE = re.compile(
    r"(?:移动|平移|挪动|move)\s*([A-Za-z]{1,4}\d{1,3}).*?([+-]?\d+(?:\.\d+)?)\s*mil"
    r"|(?:缩窄|缩放|调整|resize).*?板框.*?([+-]?\d+(?:\.\d+)?)\s*mil",
    re.I,
)
_POWER_RAILS = ("VBUS", "5V", "+5V", "3V3", "+3V3", "3.3V", "VCC", "VDD", "VCC_SYS", "BAT_P", "BAT_N", "GND")


def _try_default_bridge() -> LcedaCliBridge | None:
    """尝试自动探测并创建 lceda-pro 桥接器；未安装桌面端环境（如 CI）安全返回 None。"""
    try:
        return LcedaCliBridge()
    except FileNotFoundError:
        return None


def _prepare_work_project(src_dir: Path, work_dir: Path | None) -> Path:
    """准备隔离可写工作副本（避免直接破坏基线示例目录，可原位重复运行）。"""
    src = src_dir.resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"原工程目录不存在: {src}")
    if work_dir is None:
        # 独立的父目录也隔离 .eco_snapshots，避免污染原工程及并发写入冲突。
        work_dir = Path(tempfile.mkdtemp(dir=src.parent, prefix="eco-")) / "work"
    dst = work_dir.resolve()
    if dst == src:
        return src
    if src in dst.parents or dst in src.parents:
        raise ValueError("工作副本目录与原工程不能互相包含")
    if dst.exists() and any(dst.iterdir()):
        # 复跑可能选中含人工改动的旧副本。使用唯一同级目录，不清空调用者指定的位置。
        dst = Path(tempfile.mkdtemp(dir=dst.parent, prefix="eco-"))
    shutil.copytree(src, dst, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(".env", ".env.*", ".git", ".venv", ".eco_snapshots"))
    return dst


def build_semantic_review_context(
    project: ProjectModel,
    signoff: SignoffReport | None = None,
    dfm: PcbDfmSummary | None = None,
) -> dict[str, Any]:
    """提取对齐官方方向 9（跨手册语义与电气安全裕量审查）的紧凑电路拓扑上下文。"""
    so = signoff or run_hardware_signoff(project)
    dfm_rep = dfm or run_pcb_dfm_audit(project)

    sch_by_des: dict[str, Any] = {}
    for c in project.sch_components:
        if not c.is_power_or_port and c.designator and c.designator not in sch_by_des:
            sch_by_des[c.designator] = c

    rail_connections: dict[str, list[str]] = {}
    ic_nets: dict[str, dict[str, str]] = {}
    net_to_passives: dict[str, list[dict[str, Any]]] = {}
    passive_seen_by_net: dict[str, set[str]] = {}
    for pn in project.pad_nets:
        des = (pn.designator or "").strip()
        net = (pn.net_name or "").strip()
        if not des or not net:
            continue
        net_up = net.upper()
        if net_up in _POWER_RAILS or net_up.startswith(("VDD", "VCC", "BAT", "VBUS")):
            arr = rail_connections.setdefault(net, [])
            if des not in arr and len(arr) < 25:
                arr.append(des)
        if des.upper().startswith(("U", "J", "Q", "LDO", "USB", "IC")):
            ic_nets.setdefault(des, {})[pn.pad_num] = net
        # 收集非大 GND 信号网上的直连阻容感器件（辅助方向 9 核算设定电阻/RC 定时/去耦）
        if des.upper().startswith(("R", "C", "L")) and not des.upper().startswith("LDO") and net_up not in ("GND", "AGND", "DGND", "PGND"):
            seen_s = passive_seen_by_net.setdefault(net_up, set())
            if des not in seen_s and des in sch_by_des:
                seen_s.add(des)
                pc = sch_by_des[des]
                net_to_passives.setdefault(net_up, []).append(
                    {
                        "designator": des,
                        "value": pc.value,
                        "footprint": pc.footprint_name,
                        "lcsc_part": pc.lcsc_part,
                        "via_net": net,
                    }
                )

    active_ics = []
    for des, c in list(sch_by_des.items()):
        if des.upper().startswith(("U", "J", "Q", "LDO", "USB", "Y", "D")) and len(active_ics) < 24:
            pin_map = ic_nets.get(des, {})
            related_passives: list[dict[str, Any]] = []
            added_passives: set[tuple[str, str]] = set()
            for net_name in pin_map.values():
                nu = net_name.strip().upper()
                if nu in ("GND", "AGND", "DGND", "PGND"):
                    continue
                for item in net_to_passives.get(nu, []):
                    key = (str(item["designator"]), nu)
                    if key not in added_passives and len(related_passives) < 12:
                        added_passives.add(key)
                        related_passives.append(item)
            active_ics.append(
                {
                    "designator": des,
                    "value": c.value,
                    "manufacturer_part": c.manufacturer_part,
                    "footprint": c.footprint_name,
                    "lcsc_part": c.lcsc_part,
                    "pin_nets": pin_map,
                    "connected_passives": related_passives,
                }
            )

    pkg_counts: dict[str, int] = {}
    for c in sch_by_des.values():
        fp = (c.footprint_name or "unknown").strip()
        pkg_counts[fp] = pkg_counts.get(fp, 0) + 1

    return {
        "project_name": project.name,
        "layers_count": dfm_rep.layers_count,
        "board_size_mm": [dfm_rep.board_width_mm, dfm_rep.board_height_mm],
        "power_rails": rail_connections,
        "active_components_and_interfaces": active_ics,
        "footprint_distribution": dict(sorted(pkg_counts.items(), key=lambda kv: -kv[1])[:12]),
        "static_signoff_summary": {
            "health_score": so.health_score,
            "non_pass_findings": [
                {"rule_id": f.rule_id, "severity": f.severity, "title": f.title, "designators": f.designators}
                for f in so.findings
                if f.severity != "PASS"
            ],
        },
        "pcb_dfm_summary": {
            "dfm_score": dfm_rep.dfm_score,
            "min_track_mil": dfm_rep.min_track_mil,
            "min_power_track_mil": dfm_rep.min_power_track_mil,
            "non_pass_findings": [
                {"rule_id": f.rule_id, "severity": f.severity, "title": f.title, "nets": f.nets}
                for f in dfm_rep.findings
                if f.severity != "PASS"
            ],
        },
    }


def _build_auditor_feedback(result: AgentRunResult) -> str:
    """将审计失败原因及剩余隐患汇总成结构化反馈，供大模型反思修正。"""
    lines: list[str] = []
    for a in result.electrical_audits:
        if not a.passed:
            lines.append(f"- 审计未通过 [{a.check}]: {a.detail}")
    if result.signoff_after:
        for f in result.signoff_after.findings:
            if f.severity == "CRITICAL":
                lines.append(f"- 仍存在致命逻辑雷 [{f.rule_id}] {f.title}: 涉事={f.designators}, 建议fixes={[x.model_dump() for x in f.auto_fixes]}")
            elif f.rule_id == "SIGNOFF-10" and f.severity != "PASS":
                lines.append(
                    f"- 仍残留未清零的扩展库降本项 [{f.rule_id}] {f.title}: 涉事全部位号={f.designators}, "
                    f"必须一并补齐的建议fixes={[x.model_dump() for x in f.auto_fixes]}"
                )
    return "\n".join(lines) or f"状态={result.status}，请重新校验器件属性、封装一致性和约束锁限制。"


class EcoMultiAgentOrchestrator:
    """四阶段 Multi-Agent 硬件 ECO 编排器（支持大模型自主反思闭环与方向 9 深度审图）。"""

    def __init__(self, bridge: LcedaCliBridge | None = None) -> None:
        self.bridge = bridge if bridge is not None else _try_default_bridge()
        self.topology_agent = TopologyImpactAgent()
        self.planner_agent = EcoPlannerAgent(bridge=self.bridge)
        self.executor_agent = ExecutionBridgeAgent(bridge=self.bridge)
        self.auditor_agent = HardwareAuditorAgent()

    def run(
        self,
        request: EcoRequest,
        on_event: EventCallback | None = None,
    ) -> AgentRunResult:
        # 前置参数预检：在复制工作目录前即阻断非法 hops / 未知 provider，避免残留孤儿副本
        if request.hops < 0:
            raise ValueError(f"hops 参数必须为非负整数，当前值: {request.hops}")
        if request.provider != "deterministic" and request.provider not in PROVIDERS_BY_ID:
            valid = ", ".join(["deterministic", *PROVIDERS_BY_ID.keys()])
            raise ValueError(f"未知厂商 ID '{request.provider}'，可选值: {valid}")

        t0 = time.perf_counter()
        events: list[AgentEvent] = []

        def emit(evt: AgentEvent) -> None:
            events.append(evt)
            if on_event:
                on_event(evt)

        emit(
            AgentEvent(
                agent="orchestrator",
                phase="init",
                status="started",
                message=f"启动 4-Agent 硬件增量改版编排流程（模式={'实机客户端联动' if request.live_eda else 'CLI静态+格式门禁'}）",
            )
        )

        # 若外部未显式指定 work_dir 且原路径在 examples/ 下，默认复制至 runs/ 工作副本保护基线资产
        target_work_dir = request.work_dir
        if target_work_dir is None and "examples" in [p.lower() for p in request.project_dir.resolve().parts]:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            repo_root = Path(__file__).resolve().parents[3]
            target_work_dir = repo_root / "runs" / f"{request.project_dir.name}_{stamp}"

        work_dir = _prepare_work_project(request.project_dir, target_work_dir)
        work_req = request.model_copy(update={"project_dir": work_dir, "work_dir": work_dir})

        # Agent 1: 拓扑影响子图、投产排雷扫描与 BOM 审计
        before_project, impact, bom_before, lock, signoff_before = self.topology_agent.analyze(work_req, emit=emit)

        # Agent 2: ECO 方案规划、自愈选型与立创核验
        plan = self.planner_agent.plan(
            work_req, before_project, impact, bom_before, signoff_before=signoff_before, emit=emit
        )

        # Agent 3: 快照执行 + format validate + 桌面客户端验证
        snap_dir, sha_before, verify = self.executor_agent.execute(
            work_req, work_dir, before_project, lock, plan, emit=emit
        )

        # Agent 4: 最终审查、排雷复验、Diff 回归与字节级自动回滚（共用 emit 保证事件严格按时间序落盘）
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        result = self.auditor_agent.audit_and_finalize(
            request=work_req,
            work_dir=work_dir,
            before_project=before_project,
            impact=impact,
            bom_before=bom_before,
            constraint_lock=lock,
            plan=plan,
            snap_dir=snap_dir,
            sha_before=sha_before,
            verify=verify,
            events=[],
            duration_ms=elapsed_ms,
            signoff_before=signoff_before,
            emit=emit,
        )

        # 真 AI Agent 自主反思重试闭环（仅非确定性大模型、首轮失败且非显式越界移动测试时触发）
        retry_count = 0
        is_unsafe_test = bool(_UNSAFE_MOVE_RE.search(request.instruction))
        while (
            request.provider != "deterministic"
            and not result.success
            and result.rollback_verified
            and not is_unsafe_test
            and retry_count < request.max_llm_retries
        ):
            retry_count += 1
            feedback = _build_auditor_feedback(result)
            emit(
                AgentEvent(
                    agent="orchestrator",
                    phase="self_correction",
                    status="started",
                    message=f"触发大模型第 {retry_count} 轮自主反思纠错：依据审计反馈重新生成安全合规方案...",
                    payload={"retry": retry_count, "feedback": feedback},
                )
            )
            prev_trace = [
                {**t, "attempt": t.get("attempt", retry_count)}
                for t in (plan.tool_calls_trace or [])
            ]
            prev_prompt_toks = plan.llm_record.prompt_tokens if plan.llm_record else 0
            prev_comp_toks = plan.llm_record.completion_tokens if plan.llm_record else 0
            prev_dur_ms = plan.llm_record.duration_ms if plan.llm_record else 0
            plan = self.planner_agent.plan(
                work_req,
                before_project,
                impact,
                bom_before,
                signoff_before=signoff_before,
                feedback_from_auditor=feedback,
                emit=emit,
            )
            cur_trace = [{**t, "attempt": retry_count + 1} for t in (plan.tool_calls_trace or [])]
            plan.tool_calls_trace = prev_trace + cur_trace
            if plan.llm_record is not None:
                plan.llm_record.prompt_tokens += prev_prompt_toks
                plan.llm_record.completion_tokens += prev_comp_toks
                plan.llm_record.duration_ms += prev_dur_ms
            snap_dir, sha_before, verify = self.executor_agent.execute(
                work_req, work_dir, before_project, lock, plan, emit=emit
            )
            result = self.auditor_agent.audit_and_finalize(
                request=work_req,
                work_dir=work_dir,
                before_project=before_project,
                impact=impact,
                bom_before=bom_before,
                constraint_lock=lock,
                plan=plan,
                snap_dir=snap_dir,
                sha_before=sha_before,
                verify=verify,
                events=[],
                duration_ms=int((time.perf_counter() - t0) * 1000),
                signoff_before=signoff_before,
                emit=emit,
            )

        result.retry_count = retry_count

        # 方向 9 扩展：使用外部大模型时补充电路深度语义安全裕量评审（若已回滚则与磁盘基线对齐）
        if request.provider != "deterministic" and request.run_ai_review:
            try:
                final_proj = load_project(work_dir)
                review_signoff = result.signoff_before if result.rollback_verified else result.signoff_after
                review_dfm = result.dfm_before if result.rollback_verified else result.dfm_after
                ctx = build_semantic_review_context(final_proj, signoff=review_signoff, dfm=review_dfm)
                client = UnifiedLLMClient(
                    provider_id=request.provider,
                    model=request.model,
                    api_key=request.api_key,
                    base_url=request.base_url,
                )
                ai_rev, rev_rec = client.semantic_circuit_review(ctx)
                result.ai_review = {
                    **ai_rev,
                    "provider_id": rev_rec.provider_id,
                    "model": rev_rec.model,
                    "duration_ms": rev_rec.duration_ms,
                    "prompt_tokens": rev_rec.prompt_tokens,
                    "completion_tokens": rev_rec.completion_tokens,
                }
                emit(
                    AgentEvent(
                        agent="auditor",
                        phase="ai_semantic_review",
                        status="passed",
                        message=f"AI 深度电路语义评审完成（{rev_rec.model}, {len(ai_rev.get('semantic_findings') or [])} 条裕量建议）。",
                        payload=result.ai_review,
                    )
                )
                rev_lines = ["", "## AI 深度电路语义评审（方向 9 安全裕量）", "", f"- **总评**：{ai_rev.get('summary', '')}"]
                for note in ai_rev.get("architecture_notes") or []:
                    rev_lines.append(f"- {note}")
                for sf in ai_rev.get("semantic_findings") or []:
                    rev_lines.append(
                        f"- `[{sf.get('severity', 'INFO')}]` **{sf.get('title', '')}**：{sf.get('detail', '')}（建议：{sf.get('suggestion', '-')}）"
                    )
                result.report_markdown += "\n".join(rev_lines) + "\n"
            except Exception as exc:
                emit(
                    AgentEvent(
                        agent="auditor",
                        phase="ai_semantic_review",
                        status="info",
                        message=f"AI 深度电路语义评审跳过或异常（不影响主闭环结论）：{exc}",
                    )
                )

        # 保留完整严格按时间序排布的事件流
        result.events = list(events)
        result.duration_ms = int((time.perf_counter() - t0) * 1000)

        emit_end = AgentEvent(
            agent="orchestrator",
            phase="complete",
            status="passed" if result.success else ("rolled_back" if result.rollback_verified else "failed"),
            message=f"4-Agent 流程结束：状态={result.status}，总耗时 {result.duration_ms} ms"
            + (f"（含 {retry_count} 轮自主反思）" if retry_count else "")
            + "。",
            payload={"status": result.status, "duration_ms": result.duration_ms, "retry_count": retry_count},
        )
        result.events.append(emit_end)
        if on_event:
            on_event(emit_end)

        if request.out_dir is not None:
            out_dir = request.out_dir.resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "eco_report.md").write_text(result.report_markdown, encoding="utf-8")
            (out_dir / "eco_run_result.json").write_text(
                json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        return result
