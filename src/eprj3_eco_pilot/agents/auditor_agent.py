"""HardwareAuditorAgent：负责三端 ECO Diff 审计、电气隔离与安全审查及字节级自动回滚。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import re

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
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit, verify_track_widening_clearance
from eprj3_eco_pilot.signoff import (
    SignoffReport,
    parse_capacitance_farads,
    parse_resistance_ohms,
    render_signoff_comparison_markdown,
    run_hardware_signoff,
)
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


_SMD_PKG_RE = re.compile(r"(?<!\d)(0201|0402|0603|0805|1206|1210)(?!\d)")


def _extract_smd_pkg(footprint: str | None) -> str | None:
    """从原理图或物料库封装名称中提取标准英制贴片尺寸码（如 0402、0603、0805）。"""
    if not footprint:
        return None
    m = _SMD_PKG_RE.search(str(footprint).upper())
    return m.group(1) if m else None


def _check_lcsc_and_footprint_integrity(
    before_project: ProjectModel,
    plan: EcoPlan,
) -> ElectricalAuditItem | None:
    """严格核查改版涉及的新增立创 C 编号真实在库，且与原工程焊盘封装尺寸零错配。"""
    sch_updates = [a for a in plan.actions if a.action_type == "update_sch_attrs" and a.designator]
    if not sch_updates:
        return None

    before_sch = {
        c.designator: c for c in before_project.sch_components if not c.is_power_or_port and c.designator
    }
    before_pcb = {c.designator: c for c in before_project.pcb_components if c.designator}
    verif_by_id = {v.lcsc_id.upper(): v for v in plan.lcsc_verifications}

    errors: list[str] = []
    checked_cnt = 0
    for act in sch_updates:
        des = act.designator or ""
        orig_sc = before_sch.get(des)
        orig_pc = before_pcb.get(des)
        if orig_sc is None and orig_pc is None:
            errors.append(f"目标位号 {des} 在原工程中不存在")
            continue

        orig_fp = (orig_sc.footprint_name if orig_sc else "") or (orig_pc.footprint if orig_pc else "")
        orig_pkg = _extract_smd_pkg(orig_fp)

        new_fp_attr = act.updates.get("Footprint") or act.updates.get("Supplier Footprint")
        if new_fp_attr and orig_pkg:
            attr_pkg = _extract_smd_pkg(new_fp_attr)
            if attr_pkg and attr_pkg != orig_pkg:
                errors.append(f"{des} 封装属性篡改违例：原焊盘封装为 {orig_pkg}，禁止改为 {attr_pkg}")

        sp = (act.updates.get("Supplier Part") or "").strip().upper()
        if sp:
            checked_cnt += 1
            v = verif_by_id.get(sp)
            if v is None or not v.found:
                errors.append(
                    f"{des} 拟替换立创料号 {sp} 未通过实测库核验（疑似大模型幻觉编号，请调用 search_verified_basic_parts 选用真实料号）"
                )
                continue
            cand_pkg = _extract_smd_pkg(v.footprint_name)
            if orig_pkg and cand_pkg and orig_pkg != cand_pkg:
                errors.append(
                    f"{des} 焊盘封装错配：原板封装为 {orig_pkg} ({orig_fp})，但所选料号 {sp} 封装为 {cand_pkg} ({v.footprint_name})"
                )

    if errors:
        return ElectricalAuditItem(
            check="立创物料核验与封装零错配",
            passed=False,
            detail="；".join(errors),
        )
    return ElectricalAuditItem(
        check="立创物料核验与封装零错配",
        passed=True,
        detail=f"已核验 {len(sch_updates)} 处原理图变更（含 {checked_cnt} 项立创 C 编号在库且与原焊盘封装 100% 匹配）。",
    )


def verify_semantic_eco_checks(
    after_project: ProjectModel,
    semantic_checks: dict[str, Any],
) -> tuple[bool, str]:
    """核验开放式电路语义改版（如芯片设定电阻/RC 定时参数计算）是否达成物理规格目标。"""
    comp_checks = list(semantic_checks.get("component_checks") or [])
    if not comp_checks:
        return True, "无附加语义规格断言"

    sch_by_des = {
        c.designator: c for c in after_project.sch_components if not c.is_power_or_port and c.designator
    }
    failures: list[str] = []
    verified_items: list[str] = []

    for rule in comp_checks:
        des = str(rule.get("designator") or "").strip()
        sc = sch_by_des.get(des)
        if sc is None:
            failures.append(f"未找到目标验证器件 {des}")
            continue

        allowed_lcsc = [str(x).upper() for x in (rule.get("allowed_lcsc") or [])]
        cur_lcsc = (sc.lcsc_part or "").strip().upper()
        if allowed_lcsc and cur_lcsc not in allowed_lcsc:
            failures.append(f"{des} 当前料号为 {cur_lcsc or '空'}，未命中预期规格基础库 {allowed_lcsc}")
            continue

        if rule.get("require_basic_part") and (sc.jlcpcb_part_class or "").strip() != "Basic Part":
            failures.append(f"{des} 库别为 {sc.jlcpcb_part_class}，必须选用嘉立创 Basic Part")
            continue

        ohms_rng = rule.get("ohms_range")
        if ohms_rng and len(ohms_rng) == 2:
            ohms = parse_resistance_ohms(sc.value)
            lo, hi = float(ohms_rng[0]), float(ohms_rng[1])
            if ohms is None or not (lo <= ohms <= hi):
                failures.append(f"{des} 当前阻值 {sc.value} ({ohms}Ω) 未落入目标公式区间 [{lo:.0f}, {hi:.0f}]Ω")
                continue

        farads_rng = rule.get("farads_range")
        if farads_rng and len(farads_rng) == 2:
            farads = parse_capacitance_farads(sc.value)
            lo, hi = float(farads_rng[0]), float(farads_rng[1])
            if farads is None or not (lo <= farads <= hi):
                failures.append(f"{des} 当前容值 {sc.value} ({farads}F) 未落入目标定时区间 [{lo:.2e}, {hi:.2e}]F")
                continue

        verified_items.append(f"{des}={sc.value}({cur_lcsc})")

    if failures:
        return False, "；".join(failures)
    return True, f"电路规格计算与选型全部达标：{', '.join(verified_items)}"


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
        dfm_before = run_pcb_dfm_audit(before_project)
        dfm_after = run_pcb_dfm_audit(after_project)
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

        lcsc_pkg_audit = _check_lcsc_and_footprint_integrity(before_project, plan)
        if lcsc_pkg_audit is not None:
            audits.append(lcsc_pkg_audit)

        if request.semantic_checks and request.provider != "deterministic":
            sem_ok, sem_detail = verify_semantic_eco_checks(after_project, request.semantic_checks)
            audits.append(
                ElectricalAuditItem(
                    check="开放语义电路规格达标核验",
                    passed=sem_ok,
                    detail=sem_detail,
                )
            )

        has_widen = bool(eco_diff.widened_net_tracks) or any(
            a.action_type == "widen_pcb_net_tracks" for a in plan.actions
        )
        if has_widen:
            clr_ok, clr_detail = verify_track_widening_clearance(before_project, after_project)
            dfm_ok = clr_ok and (dfm_after.dfm_score >= dfm_before.dfm_score)
            audits.append(
                ElectricalAuditItem(
                    check="PCB 铜皮加粗净距与 DFM 复验",
                    passed=dfm_ok,
                    detail=f"DFM 工艺分 {dfm_before.dfm_score} -> {dfm_after.dfm_score}/100；{clr_detail}",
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
            dfm_before=dfm_before,
            dfm_after=dfm_after,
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
