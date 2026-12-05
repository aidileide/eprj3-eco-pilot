"""HardwareAuditorAgent：负责三端 ECO Diff 审计、电气隔离与安全审查及字节级自动回滚。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from eprj3_eco_pilot.agents.executor_agent import sha256_project_tree
from eprj3_eco_pilot.agents.schemas import (
    AgentEvent,
    AgentRunResult,
    ClientVerifyResult,
    EcoPlan,
    EcoRequest,
    ElectricalAuditItem,
)
from eprj3_eco_pilot.diff import compute_eco_diff, render_eco_diff_markdown
from eprj3_eco_pilot.graph import audit_bom_and_supply_chain
from eprj3_eco_pilot.models import BomAuditReport, ConstraintLock, ImpactAnalysis, ProjectModel
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.signoff import SignoffReport, render_signoff_comparison_markdown, run_hardware_signoff
from eprj3_eco_pilot.snapshot import SnapshotManager

EventCallback = Callable[[AgentEvent], None]


def _check_bat_n_isolation(project: ProjectModel) -> ElectricalAuditItem | None:
    """若工程包含锂电保护负端 BAT_N，校验其绝对未与系统大 GND 混接。"""
    nets_upper = {n.upper() for n in project.nets}
    if "BAT_N" not in nets_upper:
        return None
    bat_n_pads = {(p.designator, p.pad_num) for p in project.pad_nets if p.net_name.upper() == "BAT_N"}
    gnd_pads = {(p.designator, p.pad_num) for p in project.pad_nets if p.net_name.upper() == "GND"}
    overlap = sorted(bat_n_pads & gnd_pads)
    if overlap:
        return ElectricalAuditItem(
            check="BAT_N 与 GND 电气隔离",
            passed=False,
            detail=f"检测到致命短路：BAT_N 与 GND 共用了焊盘 {overlap}！",
        )
    return ElectricalAuditItem(
        check="BAT_N 与 GND 电气隔离",
        passed=True,
        detail=f"电芯保护负极 BAT_N（{len(bat_n_pads)} 焊盘）与系统地 GND（{len(gnd_pads)} 焊盘）严格隔离，零短路。",
    )


def _check_single_pin_nets(project: ProjectModel) -> ElectricalAuditItem:
    """检查 PCB 焊盘级网络是否误引入悬空单焊盘信号网（不含 NC 空网络）。"""
    net_to_pads: dict[str, list[tuple[str | None, str]]] = {}
    for p in project.pad_nets:
        name = p.net_name.strip()
        if not name:
            continue
        net_to_pads.setdefault(name, []).append((p.designator, p.pad_num))
    singletons = sorted(net for net, pads in net_to_pads.items() if len(pads) < 2)
    if singletons:
        return ElectricalAuditItem(
            check="单焊盘悬空网络扫描",
            passed=False,
            detail=f"发现仅绑定 1 个焊盘的疑似悬空网络: {singletons[:8]}",
        )
    return ElectricalAuditItem(
        check="单焊盘悬空网络扫描",
        passed=True,
        detail=f"已校验全部 {len(net_to_pads)} 条信号/电源网络，均为 >=2 焊盘完整连通（0 悬空单引脚网）。",
    )


class HardwareAuditorAgent:
    """最终把关验收官：综合物理锁、网表隔离、格式与客户端 DRC 判定通过或自动回滚。"""

    def audit_and_finalize(
        self,
        request: EcoRequest,
        work_dir: Path,
        before_project: ProjectModel,
        impact: ImpactAnalysis,
        bom_before: BomAuditReport,
        constraint_lock: ConstraintLock,
        plan: EcoPlan,
        snap_dir: Path,
        sha_before: dict[str, str],
        verify: ClientVerifyResult,
        events: list[AgentEvent],
        duration_ms: int,
        signoff_before: SignoffReport | None = None,
        emit: EventCallback | None = None,
    ) -> AgentRunResult:
        def log(phase: str, status: str, message: str, **payload: object) -> None:
            evt = AgentEvent(agent="auditor", phase=phase, status=status, message=message, payload=dict(payload))
            events.append(evt)
            if emit:
                emit(evt)

        log("eco_diff", "started", "正在计算改版前后三端 ECO Diff 与电气安全审查...")
        after_project = load_project(work_dir)
        bom_after = audit_bom_and_supply_chain(after_project)
        signoff_after = run_hardware_signoff(after_project)
        eco_diff = compute_eco_diff(before_project, after_project, lock=constraint_lock)

        audits: list[ElectricalAuditItem] = []
        audits.append(
            ElectricalAuditItem(
                check="物理约束锁零漂移回归",
                passed=eco_diff.passed_regression,
                detail=(
                    f"已锁定板框及 {len(constraint_lock.locked_designators)} 颗安全区器件，实测违例 {len(eco_diff.lock_violations)} 项。"
                    if eco_diff.passed_regression
                    else "; ".join(v.detail for v in eco_diff.lock_violations)
                ),
            )
        )

        is_heal_mode = any(
            kw in request.instruction.lower()
            for kw in ("排雷", "自愈", "急救", "降本", "平替", "基础库", "heal", "rescue", "signoff")
        )
        is_cost_opt_mode = any(
            kw in request.instruction.lower()
            for kw in ("降本", "平替", "基础库", "省钱", "basic part", "cost")
        )
        before_score = signoff_before.health_score if signoff_before else signoff_after.health_score
        before_crit = signoff_before.critical_count if signoff_before else signoff_after.critical_count
        before_savings = signoff_before.total_potential_savings_rmb if signoff_before else 0.0
        crit_ok = (signoff_after.critical_count == 0) if is_heal_mode else (signoff_after.critical_count <= before_crit)
        cost_ok = (signoff_after.total_potential_savings_rmb == 0) if (is_cost_opt_mode and before_savings > 0) else True
        signoff_ok = crit_ok and cost_ok
        saved_fee = max(0.0, bom_before.estimated_extended_fee_rmb - bom_after.estimated_extended_fee_rmb)
        audits.append(
            ElectricalAuditItem(
                check="投产前排雷与健康分复验",
                passed=signoff_ok,
                detail=(
                    f"健康分 {before_score} -> {signoff_after.health_score}/100，"
                    f"致命雷 {before_crit} -> {signoff_after.critical_count} 项，"
                    f"SMT 扩展换料费 ¥{bom_before.estimated_extended_fee_rmb:.0f} -> ¥{bom_after.estimated_extended_fee_rmb:.0f}"
                    + (f"（立省 ¥{saved_fee:.0f}）" if saved_fee > 0 else "")
                    + (f"（尚有 ¥{signoff_after.total_potential_savings_rmb:.0f} 可省扩展料号未全部平替）" if not cost_ok else "")
                ),
            )
        )

        bat_audit = _check_bat_n_isolation(after_project)
        if bat_audit is not None:
            audits.append(bat_audit)
        if after_project.pad_nets:
            audits.append(_check_single_pin_nets(after_project))

        lenient_ok = verify.format_after_lenient_passed and (
            verify.format_after_lenient_errors <= verify.format_before_lenient_errors
        )
        fmt_ok = lenient_ok and (
            verify.format_before_strict_errors == 0
            or verify.format_after_strict_errors <= verify.format_before_strict_errors
        )
        audits.append(
            ElectricalAuditItem(
                check="lceda-pro format validate 回归",
                passed=fmt_ok,
                detail=(
                    f"宽容模式={'PASS' if lenient_ok else 'FAIL'} ({verify.format_before_lenient_errors} -> {verify.format_after_lenient_errors} err)；"
                    f"严格模式错误基线对比: {verify.format_before_strict_errors} -> {verify.format_after_strict_errors}"
                ),
            )
        )

        if verify.executed_live:
            drc_ok = (verify.sch_drc_passed is True) and (verify.pcb_drc_passed in (True, None))
            audits.append(
                ElectricalAuditItem(
                    check="嘉立创EDA客户端实时 SCH_Drc / PCB_Drc",
                    passed=drc_ok,
                    detail=(
                        f"SCH_Drc 违例={verify.sch_drc_count} (网表={verify.sch_netlist_parts}颗)，"
                        f"PCB_Drc 违例={verify.pcb_drc_count}"
                    ),
                )
            )

        all_passed = eco_diff.passed_regression and all(a.passed for a in audits)
        rollback_triggered = False
        rollback_verified = False
        sha_after = sha256_project_tree(work_dir)

        if not all_passed:
            rollback_triggered = True
            log("rollback", "rolled_back", "发现违例项，正在触发 SnapshotManager 执行字节级原子回滚...")
            SnapshotManager().restore_snapshot(snap_dir, work_dir)
            sha_after = sha256_project_tree(work_dir)
            rollback_verified = sha_after == sha_before
            log(
                "rollback_verify",
                "rolled_back" if rollback_verified else "failed",
                f"工程自动回滚完成，全文件 SHA-256 逐字节比对一致={rollback_verified}（共 {len(sha_after)} 个文件）。",
                rollback_verified=rollback_verified,
                files_checked=len(sha_after),
            )
        else:
            log(
                "audit_pass",
                "passed",
                f"全项审查通过（{len(audits)}/{len(audits)}），约束锁 0.00 mil 漂移，已签发可交付 ECO 报告。",
            )

        diff_md = render_eco_diff_markdown(eco_diff)
        status_label = "PASSED" if all_passed else "ROLLED_BACK"
        audit_rows = "\n".join(
            f"| {a.check} | {'PASS' if a.passed else 'FAIL'} | {a.detail} |" for a in audits
        )
        lcsc_rows = "\n".join(
            f"| `{v.lcsc_id}` | {'是' if v.found else '否'} | `{v.manufacturer_part or v.name}` | {v.jlcpcb_class} | {'是' if v.has_3d_model else '否'} | `{v.source}` |"
            for v in plan.lcsc_verifications
        )

        report_sections = [
            f"# EPRJ3-ECO-Pilot 协同审计报告（状态：{status_label}）",
            "",
            f"- **目标工程**：`{before_project.name}` (`{work_dir}`)",
            f"- **改版需求**：{request.instruction}",
            f"- **规划引擎**：`{plan.provider_id}` / `{plan.model}`",
            f"- **最小影响子图**：目标 `{', '.join(impact.target_designators)}` -> 受影响 `{', '.join(impact.affected_designators)}`；隔离全局网 `{', '.join(impact.ignored_global_nets) or '无'}`；冻结 `{len(constraint_lock.locked_designators)}` 颗器件",
            f"- **BOM 供应链变化**：扩展库种类 `{bom_before.unique_extended_parts} -> {bom_after.unique_extended_parts}`，估算扩展费 `¥{bom_before.estimated_extended_fee_rmb:.0f} -> ¥{bom_after.estimated_extended_fee_rmb:.0f}`",
            f"- **自动回滚保护**：{'已触发并验证 SHA-256 100% 字节级一致复原' if rollback_verified else ('已触发但部分校验失败' if rollback_triggered else '未触发（改版合规）')}",
            "",
            "## 专项硬件与格式审查",
            "",
            "| 检查项目 | 结论 | 详细说明 |",
            "| --- | --- | --- |",
            audit_rows,
        ]
        if lcsc_rows:
            report_sections.extend(
                [
                    "",
                    "## 立创拟替换物料实时核验",
                    "",
                    "| 立创编号 | 在库 | 厂家型号 | 物料分类 | 3D模型 | 来源 |",
                    "| --- | --- | --- | --- | --- | --- |",
                    lcsc_rows,
                ]
            )
        if plan.reasoning_summary:
            report_sections.extend(["", "## AI 规划推导摘要", "", plan.reasoning_summary])
        report_sections.extend(["", render_signoff_comparison_markdown(signoff_before or signoff_after, signoff_after if signoff_before else None), "", diff_md])
        full_md = "\n".join(report_sections)

        return AgentRunResult(
            success=all_passed,
            status=status_label,
            work_project_dir=work_dir,
            instruction=request.instruction,
            provider=plan.provider_id,
            impact=impact,
            bom_before=bom_before,
            bom_after=bom_after,
            signoff_before=signoff_before,
            signoff_after=signoff_after,
            constraint_lock=constraint_lock,
            plan=plan,
            client_verify=verify,
            eco_diff=eco_diff,
            electrical_audits=audits,
            rollback_triggered=rollback_triggered,
            rollback_verified=rollback_verified,
            sha256_before=sha_before,
            sha256_after=sha_after,
            report_markdown=full_md,
            events=list(events),
            duration_ms=duration_ms,
        )
