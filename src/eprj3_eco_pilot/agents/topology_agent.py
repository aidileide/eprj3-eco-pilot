"""TopologyImpactAgent：负责工程解析、拓扑影响子图分析、供应链 BOM 审计与自动约束锁生成。"""

from __future__ import annotations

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


def _infer_targets_from_instruction(project: ProjectModel, instruction: str) -> list[str]:
    """当用户未显式指定 --targets 时，从自然语言指令中提取工程里存在的真实位号。"""
    all_des = sorted(
        {c.designator for c in project.pcb_components if c.designator}
        | {c.designator for c in project.sch_components if not c.is_power_or_port and c.designator}
    )
    valid_upper = {d.upper(): d for d in all_des}
    tokens = re.findall(r"\b([A-Za-z]{1,4}\d{1,4})\b", instruction)
    found: list[str] = []
    for tok in tokens:
        up = tok.upper()
        if up in valid_upper and valid_upper[up] not in found:
            found.append(valid_upper[up])
    if found:
        return found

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

        targets = list(request.target_designators) or _infer_targets_from_instruction(project, request.instruction)
        if not targets:
            raise ValueError("工程内未找到可供分析的器件位号")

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
