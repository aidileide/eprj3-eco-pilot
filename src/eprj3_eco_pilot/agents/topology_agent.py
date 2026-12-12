"""TopologyImpactAgent：负责工程解析、拓扑影响子图分析、供应链 BOM 审计与自动约束锁生成。"""

from __future__ import annotations

from eprj3_eco_pilot.divider import divider, parse_goal

import re
from collections.abc import Callable

from eprj3_eco_pilot.agents.schemas import AgentEvent, EcoRequest
from eprj3_eco_pilot.graph import (
    audit_bom_and_supply_chain,
    compute_impact_subgraph,
    suggest_constraint_locks,
)
from eprj3_eco_pilot.models import BomAuditReport, ConstraintLock, ImpactAnalysis, ProjectModel
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.signoff import SignoffReport, run_hardware_signoff

EventCallback = Callable[[AgentEvent], None]


_EXPLICIT_DES_PREFIXES: frozenset[str] = frozenset(
    {
        "R",
        "C",
        "U",
        "D",
        "L",
        "Q",
        "J",
        "Y",
        "F",
        "K",
        "SW",
        "LED",
        "FB",
        "RN",
        "CN",
        "CON",
        "IC",
        "LDO",
        "BAT",
        "BZ",
        "BT",
    }
)
_SMD_CODE_DIGITS: frozenset[str] = frozenset(
    {"0201", "0402", "0603", "0805", "1206", "1210", "2010", "2512"}
)
_NON_DES_HW_TOKENS: frozenset[str] = frozenset(
    {
        "BAT54",
        "BT4",
        "BT5",
        "LDO18",
        "LDO25",
        "LDO33",
        "LDO5",
        "F030",
        "F103",
        "F407",
        "F411",
        "F429",
        "R0",
        "R00",
        "R000",
        "R01",
        "R010",
        "R050",
        "R100",
        "R220",
        "R330",
        "R470",
        "IC1",
        "IC2",
    }
)
# 允许 / 与 - 分隔多个位号（如 R999/R998、R998-R999），并覆盖 1~4 位位号数字；排除小数点及字母数字黏连
_DES_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_.])([A-Za-z]{1,4})(\d{1,4})(?![A-Za-z0-9_.])")
_INFER_DES_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z]{1,4}\d{1,4})(?![A-Za-z0-9_])")


def extract_missing_designators_from_instruction(project: ProjectModel, instruction: str) -> list[str]:
    """检测自然语言指令中显式指向、但在当前工程内并不存在的元器件位号（如 R999、U99、R9999）。"""
    all_des = {
        c.designator.upper() for c in project.pcb_components if c.designator
    } | {
        c.designator.upper() for c in project.sch_components if not c.is_power_or_port and c.designator
    }
    nets_upper = {n.strip().upper() for n in project.nets if n and n.strip()}
    missing: list[str] = []
    for m in _DES_TOKEN_RE.finditer(instruction):
        prefix = m.group(1).upper()
        num_str = m.group(2)
        tok = f"{prefix}{num_str}"
        if prefix not in _EXPLICIT_DES_PREFIXES:
            continue
        if tok in all_des or tok in nets_upper:
            continue
        # 排除立创 C 料号（如 C1525 / C23162）与片式阻容封装码（如 R0603 / C0402）
        if prefix == "C" and len(num_str) >= 4:
            continue
        if prefix in ("R", "C", "L") and num_str in _SMD_CODE_DIGITS:
            continue
        # 排除常见芯片/型号/丝印阻值简写（仅在工程无此位号时生效）
        if tok in _NON_DES_HW_TOKENS:
            continue
        if prefix == "R" and num_str.startswith("0"):
            continue
        # 排除 PCB 层数简称（如 L1层 / L2层 / L4层 / L2 层 / L4 layer），不使用 \b 防汉字边界失效
        if prefix == "L" and num_str in ("1", "2", "3", "4", "6", "8"):
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(tok)}\s*(?:层|板|layer)", instruction, re.I):
                continue
        if tok not in missing:
            missing.append(tok)
    return missing


def _infer_targets_from_instruction(project: ProjectModel, instruction: str) -> list[str]:
    """当用户未显式指定 --targets 时，从自然语言指令中提取工程里存在的真实位号（兼容紧凑无空格中文）。"""
    all_des = sorted(
        {c.designator for c in project.pcb_components if c.designator}
        | {c.designator for c in project.sch_components if not c.is_power_or_port and c.designator}
    )
    valid_upper = {d.upper(): d for d in all_des}
    tokens = _INFER_DES_RE.findall(instruction)
    found: list[str] = []
    for tok in tokens:
        up = tok.upper()
        if up in valid_upper and valid_upper[up] not in found:
            found.append(valid_upper[up])
    if found:
        return found

    # 若指令显式指向了工程中不存在的位号（如 R999 / U99 / R9999），禁止静默回退到 R1
    if extract_missing_designators_from_instruction(project, instruction):
        return []

    goal = parse_goal(instruction)
    if goal:
        try:
            result = divider(project, goal, solve=False)
            return [result["upper"], result["lower"]]
        except ValueError:
            pass  # 规划及审计阶段拒绝未识别的拓扑。

    for prefix in ("R", "C", "U", "D", "LED"):
        for d in all_des:
            if d.upper().startswith(prefix):
                return [d]
    return all_des[:1]


class TopologyImpactAgent:
    """负责计算局部变更的最小影响子图与安全锁定范围的专家 Agent。"""

    def analyze(
        self,
        request: EcoRequest,
        emit: EventCallback | None = None,
    ) -> tuple[ProjectModel, ImpactAnalysis, BomAuditReport, ConstraintLock, SignoffReport]:
        def log(phase: str, status: str, message: str, **payload: object) -> None:
            if emit:
                emit(AgentEvent(agent="topology", phase=phase, status=status, message=message, payload=dict(payload)))

        log("load_project", "started", f"正在加载 .eprj3 工程并解析原理图/PCB/网表: {request.project_dir.name}")
        project = load_project(request.project_dir)
        sch_real_count = sum(1 for c in project.sch_components if not c.is_power_or_port and c.designator)

        all_real_des = sorted(
            {c.designator for c in project.pcb_components if c.designator}
            | {c.designator for c in project.sch_components if not c.is_power_or_port and c.designator}
        )
        all_real_upper = {d.upper(): d for d in all_real_des}

        missing_explicit = [
            t.strip() for t in request.target_designators if t.strip() and t.strip().upper() not in all_real_upper
        ]
        valid_explicit = [
            all_real_upper[t.strip().upper()]
            for t in request.target_designators
            if t.strip() and t.strip().upper() in all_real_upper
        ]
        missing_in_inst = (
            missing_explicit
            if request.target_designators
            else extract_missing_designators_from_instruction(project, request.instruction)
        )
        targets = (
            valid_explicit
            if request.target_designators
            else _infer_targets_from_instruction(project, request.instruction)
        )
        if not targets and not missing_in_inst:
            raise ValueError("工程内未找到可供分析的器件位号")

        if missing_in_inst and not targets:
            log(
                "impact_subgraph",
                "failed",
                f"指令显式指向不存在的器件位号 {missing_in_inst}，已拒绝静默回退至默认位号。",
                missing_designators=missing_in_inst,
            )
            impact = ImpactAnalysis(
                target_designators=list(missing_in_inst),
                hops=request.hops,
                ignored_global_nets=[],
                affected_designators=[],
                affected_signal_nets=[],
                boundary_nets=[],
                untouched_designators=all_real_des,
            )
        else:
            log(
                "impact_subgraph",
                "info",
                f"已载入 {sch_real_count} 颗原理图器件 / {len(project.pcb_components)} 颗 PCB 封装 / {len(project.nets)} 条网络，正在切割 {targets} 的 {request.hops}-hop 影响子图。",
                sch_parts=sch_real_count,
                pcb_parts=len(project.pcb_components),
                nets=len(project.nets),
                targets=targets,
            )
            impact = compute_impact_subgraph(
                project,
                target_designators=targets,
                hops=request.hops,
                ignore_power_nets=True,
            )
        bom_report = audit_bom_and_supply_chain(project)
        signoff_before = run_hardware_signoff(project)

        inst_lower = request.instruction.lower()
        is_heal_or_sch_only = any(
            kw in inst_lower
            for kw in (
                "排雷",
                "自愈",
                "急救",
                "降本",
                "平替",
                "基础库",
                "严禁改动 pcb",
                "严禁改动pcb",
                "不改布局",
                "零漂移",
                "heal",
                "rescue",
                "signoff",
            )
        )
        is_unsafe_move = bool(
            re.search(r"(?:移动|平移|挪动|move)\s*([A-Za-z]{1,4}\d{1,3}).*?([+-]?\d+(?:\.\d+)?)\s*mil", request.instruction, re.I)
            or re.search(r"(?:缩窄|缩放|调整|resize).*?板框.*?([+-]?\d+(?:\.\d+)?)\s*mil", request.instruction, re.I)
        )

        if request.locked_designators is not None:
            lock = ConstraintLock(
                lock_board_outline=request.lock_board_outline,
                locked_designators=sorted(set(request.locked_designators)),
                tolerance_mil=0.001,
            )
        elif is_heal_or_sch_only and not is_unsafe_move:
            # 投产排雷、基础库替料或声明严禁动布局的纯原理图改版：锁死全板全部 PCB 封装位姿（0.00 mil 零漂移）
            all_pcb = sorted({c.designator for c in project.pcb_components if c.designator})
            lock = ConstraintLock(
                lock_board_outline=request.lock_board_outline,
                locked_designators=all_pcb,
                tolerance_mil=0.001,
            )
        else:
            lock = suggest_constraint_locks(project, impact, lock_untouched=True)
            lock.lock_board_outline = request.lock_board_outline

        log(
            "signoff_scan",
            "info" if signoff_before.critical_count == 0 else "started",
            (
                f"投产前排雷体检完成：健康分 {signoff_before.health_score}/100，"
                f"DRC 漏报致命雷 {signoff_before.critical_count} 项，"
                f"可无损平替节省 SMT 换料费 ¥{signoff_before.total_potential_savings_rmb:.0f}。"
            ),
            health_score=signoff_before.health_score,
            critical_count=signoff_before.critical_count,
            potential_savings_rmb=signoff_before.total_potential_savings_rmb,
        )

        log(
            "lock_and_bom",
            "passed",
            (
                f"最小影响子图收敛完成：受影响 {len(impact.affected_designators)} 颗 {impact.affected_designators}，"
                f"已隔离电源轨 {len(impact.ignored_global_nets)} 条，"
                f"自动冻结安全区 {len(lock.locked_designators)} 颗器件；"
                f"BOM 基础库 {bom_report.basic_part_refs}/{bom_report.total_parts} 颗。"
            ),
            affected=impact.affected_designators,
            affected_nets=impact.affected_signal_nets,
            ignored_nets=impact.ignored_global_nets,
            untouched_count=len(impact.untouched_designators),
            locked_count=len(lock.locked_designators),
            bom_unique=bom_report.unique_parts,
            bom_ext_fee=bom_report.estimated_extended_fee_rmb,
        )
        return project, impact, bom_report, lock, signoff_before
