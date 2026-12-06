"""ExecutionBridgeAgent：负责事务快照、原子写回、format validate 与真实嘉立创EDA客户端执行。"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

from eprj3_eco_pilot.agents.schemas import AgentEvent, ClientVerifyResult, EcoPlan, EcoRequest
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, LcedaCliError
from eprj3_eco_pilot.graph import verify_constraint_locks
from eprj3_eco_pilot.models import ConstraintLock, ProjectModel
from eprj3_eco_pilot.parser import (
    load_project,
    move_pcb_component,
    resize_board_outline,
    update_component_attrs_in_sch,
    widen_pcb_net_tracks,
)
from eprj3_eco_pilot.snapshot import SnapshotManager

EventCallback = Callable[[AgentEvent], None]


def sha256_project_tree(project_dir: Path) -> dict[str, str]:
    """对工程内所有结构化工程文件计算 SHA-256，用于证明异常回滚字节级无损。"""
    root = project_dir.resolve()
    hashes: dict[str, str] = {}
    for p in sorted(
        list(root.rglob("*.eprj3"))
        + list(root.rglob("*.esch2"))
        + list(root.rglob("*.epcb2"))
        + list(root.rglob("*.epan2"))
    ):
        rel = p.relative_to(root).as_posix()
        hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return hashes


def _try_default_bridge() -> LcedaCliBridge | None:
    """尝试探测本地 lceda-pro CLI；缺失时返回 None 以便在无桌面环境下优雅降级。"""
    try:
        return LcedaCliBridge()
    except FileNotFoundError:
        return None


class ExecutionBridgeAgent:
    """负责在快照保护下落地增量改版并调用 lceda-pro CLI / 桌面客户端完成验证的 Agent。"""

    def __init__(self, bridge: LcedaCliBridge | None = None) -> None:
        self.bridge = bridge if bridge is not None else _try_default_bridge()

    def execute(
        self,
        request: EcoRequest,
        work_dir: Path,
        before_project: ProjectModel,
        constraint_lock: ConstraintLock,
        plan: EcoPlan,
        emit: EventCallback | None = None,
    ) -> tuple[Path, dict[str, str], ClientVerifyResult]:
        def log(phase: str, status: str, message: str, **payload: object) -> None:
            if emit:
                emit(AgentEvent(agent="executor", phase=phase, status=status, message=message, payload=dict(payload)))

        snap_mgr = SnapshotManager()
        sha_before = sha256_project_tree(work_dir)
        log("snapshot", "started", "正在计算改版前 SHA-256 指纹并创建原子事务快照...")
        snap_dir = snap_mgr.create_snapshot(work_dir, label="multiagent_tx")

        verify = ClientVerifyResult()

        # 1. 基线格式校验（分别记录 strict 与 lenient 基线错误数，兼容含历史外部引用差异的官方示例板）
        if self.bridge is not None:
            try:
                pre_lenient = self.bridge.validate_project_files(work_dir, lenient=True)
                verify.format_before_lenient_errors = pre_lenient.total_errors
                pre_strict = self.bridge.validate_project_files(work_dir, lenient=False)
                verify.format_before_strict_errors = pre_strict.total_errors
            except Exception as exc:
                verify.notes.append(f"基线 format validate 跳过或失败: {exc}")

        # 2. 原子写回 ECO 动作（若存在大模型幻觉的未知位号，记录异常并交由 Auditor 统一拦截回滚与反思）
        if plan.actions:
            log("apply_edits", "started", f"正在对工作副本应用 {len(plan.actions)} 项原子增量变更...")
            for act in plan.actions:
                try:
                    if act.action_type == "update_sch_attrs" and act.designator and act.updates:
                        update_component_attrs_in_sch(work_dir, act.designator, act.updates)
                    elif act.action_type == "widen_pcb_net_tracks" and act.net_name and act.target_width_mil > 0:
                        widen_pcb_net_tracks(work_dir, act.net_name, act.target_width_mil)
                    elif act.action_type == "move_pcb_component" and act.designator:
                        move_pcb_component(work_dir, act.designator, act.dx_mil, act.dy_mil, act.d_angle)
                    elif act.action_type == "resize_board_outline":
                        resize_board_outline(work_dir, act.delta_w_mil, act.delta_h_mil)
                except KeyError as exc:
                    verify.notes.append(f"跳过不存在的目标位号变更: {exc}")
                    log("apply_edits", "failed", f"目标位号不存在，等待审计器回滚与反思: {exc}")
        else:
            log("apply_edits", "info", "只读审计模式：未改动任何工程源码，保留原工程完整性。")

        # 3. 改版后双层 format validate（禁止引入任何新增 lenient 或 strict 错误）
        if self.bridge is None:
            verify.format_after_lenient_passed = True
            verify.notes.append("本机未安装 lceda-pro，已跳过 format validate（安装客户端后自动启用）")
            log("format_validate", "info", "未检测到 lceda-pro CLI，已跳过 format validate 并保留纯本地解析校验。")
        else:
            try:
                post_lenient = self.bridge.validate_project_files(work_dir, lenient=True)
                post_strict = self.bridge.validate_project_files(work_dir, lenient=False)
                verify.format_after_lenient_errors = post_lenient.total_errors
                verify.format_after_lenient_passed = post_lenient.total_errors <= verify.format_before_lenient_errors
                verify.format_after_strict_errors = post_strict.total_errors
                log(
                    "format_validate",
                    "passed" if verify.format_after_lenient_passed else "failed",
                    (
                        f"format validate 完成：lenient={'PASS' if verify.format_after_lenient_passed else 'FAIL'} "
                        f"({verify.format_before_lenient_errors} -> {post_lenient.total_errors} err), "
                        f"strict_errors {verify.format_before_strict_errors} -> {post_strict.total_errors}"
                    ),
                )
            except Exception as exc:
                verify.format_after_lenient_passed = False
                verify.notes.append(f"改版后 format validate 执行异常: {exc}")

        # 4. 提前校验约束锁（若明显违规，则不触发破坏性客户端保存，交给审计 Agent 自动回滚）
        preview_after = load_project(work_dir)
        pre_violations = verify_constraint_locks(before_project, preview_after, constraint_lock)

        if request.live_eda and self.bridge is None:
            verify.notes.append("本机未安装 lceda-pro，跳过桌面客户端实机闭环")
            log("live_client", "info", "未检测到 lceda-pro CLI，跳过桌面客户端实机闭环。")
        elif request.live_eda and not pre_violations and verify.format_after_lenient_passed:
            log("live_client", "started", "正在桌面可见嘉立创EDA专业版窗口打开工程并执行 SCH_Drc / PCB 导入 / PCB_Drc 实时闭环...")
            try:
                closed_cnt = self.bridge.close_sessions_for_project(work_dir)
                if closed_cnt:
                    verify.notes.append(f"已关闭 {closed_cnt} 个同路径旧会话以避免文件锁冲突")

                eprj_files = sorted(work_dir.glob("*.eprj3"))
                if not eprj_files:
                    raise FileNotFoundError(f"未在工作副本中找到 .eprj3 文件: {work_dir}")

                open_info = self.bridge.open_project(eprj_files[0], headless=False)
                sid = str(open_info.get("sessionId") or open_info.get("session") or open_info.get("id"))
                verify.session_id = sid
                verify.executed_live = True

                # 若有需要实时查库校验的新增 LCSC 料号且 Planner 时无活窗口，此处补充核验
                lcsc_to_verify = [
                    v.lcsc_id for v in plan.lcsc_verifications if v.source != "lceda_live"
                ]
                if lcsc_to_verify:
                    live_items = self.bridge.verify_lcsc_parts(sid, lcsc_to_verify)
                    by_id = {str(it.get("lcscId", "")).upper(): it for it in live_items}
                    for v in plan.lcsc_verifications:
                        hit = by_id.get(v.lcsc_id.upper())
                        if hit and hit.get("found"):
                            v.found = True
                            v.name = str(hit.get("name", v.name))
                            v.manufacturer_part = str(hit.get("manufacturerPart", v.manufacturer_part))
                            v.jlcpcb_class = str(hit.get("jlcpcbClass", v.jlcpcb_class))
                            v.has_3d_model = bool(hit.get("has3dModel", v.has_3d_model))
                            v.source = "lceda_live"

                # 对有实质动作的工程才向 PCB 导入变更，纯只读审计仅做非破坏性检查
                should_import_pcb = bool(request.import_to_pcb and plan.actions)
                should_repour = bool(request.rebuild_pours and plan.actions)
                cli_res = self.bridge.run_sch_and_pcb_verification(
                    sid,
                    import_to_pcb=should_import_pcb,
                    rebuild_pours=should_repour,
                    keep_open=request.keep_window_open,
                )
                sch_info = cli_res.get("sch") or {}
                pcb_info = cli_res.get("pcb") or {}

                verify.sch_drc_passed = bool(sch_info.get("schDrcPassed"))
                verify.sch_drc_count = int(sch_info.get("schDrcCount", 0))
                net_text = str(sch_info.get("netlistText") or "")
                verify.sch_netlist_parts = sum(1 for ln in net_text.splitlines() if ln.strip() == "DESIGNATOR")

                if pcb_info.get("hasPcb"):
                    verify.pcb_imported = pcb_info.get("imported")
                    verify.pcb_drc_passed = bool(pcb_info.get("pcbDrcPassed"))
                    verify.pcb_drc_count = int(pcb_info.get("pcbDrcCount", 0))
                    verify.pcb_stats = dict(pcb_info.get("stats") or {})

                verify.window_kept_open = bool(request.keep_window_open)
                log(
                    "live_client",
                    "passed" if (verify.sch_drc_passed and (verify.pcb_drc_passed in (True, None))) else "failed",
                    (
                        f"桌面客户端实时验证完成：SCH_Drc={'PASS' if verify.sch_drc_passed else 'FAIL'} "
                        f"(违例={verify.sch_drc_count})，"
                        f"PCB_Drc={'PASS' if verify.pcb_drc_passed else 'FAIL'} (违例={verify.pcb_drc_count})，"
                        f"窗口保留前台={verify.window_kept_open}。"
                    ),
                    sch_drc_count=verify.sch_drc_count,
                    pcb_drc_count=verify.pcb_drc_count,
                    pcb_stats=verify.pcb_stats,
                )
            except (LcedaCliError, Exception) as exc:
                verify.notes.append(f"桌面客户端实测执行异常: {exc}")
                log("live_client", "failed", f"桌面客户端实测异常: {exc}")
        elif request.live_eda and pre_violations:
            verify.notes.append("由于改版前瞻检测到物理约束锁违例，已阻断下发至桌面 PCB 客户端并交由审计 Agent 自动回滚。")
            log("live_client", "info", "已拦截违规改版，跳过客户端写回并直接送审自动回滚。")

        return snap_dir, sha_before, verify
