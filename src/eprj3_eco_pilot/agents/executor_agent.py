"""ExecutionBridgeAgent：负责事务快照、原子写回、format validate 与真实嘉立创EDA客户端执行。"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

from eprj3_eco_pilot.agents.schemas import AgentEvent, ClientVerifyResult, EcoPlan, EcoRequest
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, LcedaCliError, resolve_primary_pcb_target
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


def _drc_result(info: dict, prefix: str) -> tuple[bool, int]:
    passed, count = info.get(prefix + "DrcPassed"), info.get(prefix + "DrcCount")
    details = info.get(prefix + "DrcViolations")
    if type(passed) is not bool or type(count) is not int or count < 0:
        raise LcedaCliError(f"{prefix} DRC 结论或违例数缺失、类型不符")
    if details is not None and (not isinstance(details, list) or len(details) != count):
        raise LcedaCliError(f"{prefix} DRC 违例明细与总数不符")
    return passed and count == 0, count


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

        if request.live_eda and hasattr(self.bridge, "active_sessions_for_project"):
            if self.bridge.active_sessions_for_project(work_dir):
                raise ValueError("该工程已在桌面编辑器中打开。为保留未保存内容，请指定独立工作副本。")
        snap_mgr = SnapshotManager()
        sha_before = sha256_project_tree(work_dir)
        log("snapshot", "started", "正在计算改版前 SHA-256 指纹并创建原子事务快照...")
        snap_dir = snap_mgr.create_snapshot(work_dir, label="multiagent_tx")

        verify = ClientVerifyResult()

        # 1. 基线格式校验（strict=0 自动短路推导出 lenient=0，且按文件缓存以便改版后仅增量重跑改动文件）
        root_res = work_dir.resolve()
        container_files = sorted(
            list(root_res.rglob("*.esch2")) + list(root_res.rglob("*.epcb2")) + list(root_res.rglob("*.epan2"))
        )
        pre_strict_by_file: dict[Path, int] = {}
        pre_lenient_by_file: dict[Path, int] = {}
        used_dual_cache = False
        if self.bridge is not None:
            try:
                if hasattr(self.bridge, "validate_files_dual"):
                    pre_strict_by_file, pre_lenient_by_file = self.bridge.validate_files_dual(container_files)
                    verify.format_before_strict_errors = sum(pre_strict_by_file.values())
                    verify.format_before_lenient_errors = sum(pre_lenient_by_file.values())
                    used_dual_cache = True
                else:
                    pre_lenient = self.bridge.validate_project_files(work_dir, lenient=True)
                    verify.format_before_lenient_errors = pre_lenient.total_errors
                    pre_strict = self.bridge.validate_project_files(work_dir, lenient=False)
                    verify.format_before_strict_errors = pre_strict.total_errors
                verify.format_baseline_checked = True
            except Exception as exc:
                verify.format_baseline_checked = False
                verify.notes.append(f"基线 format validate 跳过或失败: {exc}")

        # 2. 原子写回 ECO 动作（若存在未知位号/网络，记录执行失败并交由 Auditor 统一拦截回滚与反思）
        if plan.actions:
            known_nets_upper = {n.strip().upper() for n in before_project.nets if n and n.strip()}
            log("apply_edits", "started", f"正在对工作副本应用 {len(plan.actions)} 项原子增量变更...")
            for act in plan.actions:
                try:
                    if act.action_type == "update_sch_attrs" and act.designator and act.updates:
                        update_component_attrs_in_sch(work_dir, act.designator, act.updates)
                    elif act.action_type == "widen_pcb_net_tracks" and act.net_name and act.target_width_mil > 0:
                        if act.net_name.strip().upper() not in known_nets_upper:
                            raise KeyError(f"在工程 PCB 中未找到目标网络: {act.net_name}")
                        widen_pcb_net_tracks(work_dir, act.net_name, act.target_width_mil)
                    elif act.action_type == "move_pcb_component" and act.designator:
                        move_pcb_component(work_dir, act.designator, act.dx_mil, act.dy_mil, act.d_angle)
                    elif act.action_type == "resize_board_outline":
                        resize_board_outline(work_dir, act.delta_w_mil, act.delta_h_mil)
                except (KeyError, ValueError) as exc:
                    err_msg = f"变更动作执行失败（目标不存在或参数非法）: {exc}"
                    verify.execution_errors.append(err_msg)
                    verify.notes.append(err_msg)
                    log("apply_edits", "failed", f"目标位号或网络不存在，等待审计器回滚与反思: {exc}")
        else:
            log("apply_edits", "info", "只读审计模式：未改动任何工程源码，保留原工程完整性。")

        # 3. 改版后双层 format validate（基于 SHA-256 仅重验真正发生字节变化的文件，未改动文件数学等价复用基线）
        if self.bridge is None:
            verify.notes.append("本机未安装 lceda-pro，已跳过 format validate（安装客户端后自动启用）")
            log("format_validate", "info", "未检测到 lceda-pro CLI，已跳过 format validate 并保留纯本地解析校验。")
        else:
            try:
                if used_dual_cache:
                    sha_mid = sha256_project_tree(work_dir)
                    post_files = sorted(
                        list(root_res.rglob("*.esch2"))
                        + list(root_res.rglob("*.epcb2"))
                        + list(root_res.rglob("*.epan2"))
                    )
                    changed_files: list[Path] = []
                    for fp in post_files:
                        rel = fp.resolve().relative_to(root_res).as_posix()
                        if fp.resolve() not in pre_strict_by_file or sha_mid.get(rel) != sha_before.get(rel):
                            changed_files.append(fp.resolve())

                    post_strict_map = {fp.resolve(): pre_strict_by_file[fp.resolve()] for fp in post_files if fp.resolve() in pre_strict_by_file}
                    post_lenient_map = {fp.resolve(): pre_lenient_by_file[fp.resolve()] for fp in post_files if fp.resolve() in pre_lenient_by_file}
                    if changed_files:
                        ch_strict, ch_lenient = self.bridge.validate_files_dual(changed_files)
                        post_strict_map.update(ch_strict)
                        post_lenient_map.update(ch_lenient)
                    post_lenient_errors = sum(post_lenient_map.values())
                    post_strict_errors = sum(post_strict_map.values())
                    reused_cnt = len(post_files) - len(changed_files)
                    verify.format_after_lenient_errors = post_lenient_errors
                    verify.format_after_lenient_passed = post_lenient_errors <= verify.format_before_lenient_errors
                    verify.format_after_strict_errors = post_strict_errors
                    log(
                        "format_validate",
                        "passed" if verify.format_after_lenient_passed else "failed",
                        (
                            f"增量 format validate 完成（重验 {len(changed_files)} 个变更文件，SHA-256 复用 {reused_cnt} 个未改文件）："
                            f"lenient={'PASS' if verify.format_after_lenient_passed else 'FAIL'} "
                            f"({verify.format_before_lenient_errors} -> {post_lenient_errors} err), "
                            f"strict_errors {verify.format_before_strict_errors} -> {post_strict_errors}"
                        ),
                    )
                else:
                    post_lenient = self.bridge.validate_project_files(work_dir, lenient=True)
                    post_strict = self.bridge.validate_project_files(work_dir, lenient=False)
                    verify.format_after_lenient_errors = post_lenient.total_errors
                    verify.format_after_strict_errors = post_strict.total_errors
                    if verify.format_baseline_checked:
                        verify.format_after_lenient_passed = post_lenient.total_errors <= verify.format_before_lenient_errors
                    else:
                        # 基线瞬态异常时：若只读未做字节改动则不误杀；若有改动则以宽容零报错为门禁
                        sha_mid = sha256_project_tree(work_dir)
                        verify.format_after_lenient_passed = (sha_mid == sha_before) or (post_lenient.total_errors == 0)
                    log(
                        "format_validate",
                        "passed" if verify.format_after_lenient_passed else "failed",
                        (
                            f"format validate 完成：lenient={'PASS' if verify.format_after_lenient_passed else 'FAIL'} "
                            f"({verify.format_before_lenient_errors} -> {post_lenient.total_errors} err), "
                            f"strict_errors {verify.format_before_strict_errors} -> {post_strict.total_errors}"
                        ),
                    )
                verify.format_status = "CHECKED" if verify.format_baseline_checked else "POST_ONLY"
            except Exception as exc:
                verify.format_status = "ERROR"
                verify.format_after_lenient_passed = False
                verify.notes.append(f"改版后 format validate 执行异常: {exc}")

        # 4. 提前校验约束锁（若明显违规，则不触发破坏性客户端保存，交给审计 Agent 自动回滚）
        preview_after = load_project(work_dir)
        pre_violations = verify_constraint_locks(before_project, preview_after, constraint_lock)

        if request.live_eda and self.bridge is None:
            reason = "已要求桌面联动，但未找到 lceda-pro。请检查客户端路径或改用离线模式。"
            verify.execution_errors.append(reason)
            verify.notes.append(reason)
            log("live_client", "failed", reason)
        elif (
            request.live_eda
            and not pre_violations
            and verify.format_after_lenient_passed
            and not verify.execution_errors
            and not plan.validation_errors
        ):
            log("live_client", "started", "正在嘉立创EDA专业版中打开工作副本并执行原理图与 PCB 检查…")
            delegated_close = False
            try:
                eprj_files = sorted(work_dir.glob("*.eprj3"))
                if not eprj_files:
                    raise FileNotFoundError(f"未在工作副本中找到 .eprj3 文件: {work_dir}")

                open_info = self.bridge.open_project(eprj_files[0], headless=not request.keep_window_open)
                sid = open_info.get("sessionId") or open_info.get("session") or open_info.get("id")
                if not isinstance(sid, str) or not sid.strip():
                    raise LcedaCliError("未取得有效的桌面编辑器会话 ID")
                if open_info.get("path") and Path(open_info["path"]).resolve() not in {
                    eprj_files[0].resolve(), work_dir.resolve()
                }:
                    raise LcedaCliError("桌面会话路径与工作副本不一致，已中止操作")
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
                            if hit.get("footprint"):
                                v.footprint_name = str(hit.get("footprint"))
                            if hit.get("value"):
                                v.value = str(hit.get("value"))
                            v.jlcpcb_class = str(hit.get("jlcpcbClass", v.jlcpcb_class))
                            v.has_3d_model = bool(hit.get("has3dModel", v.has_3d_model))
                            v.source = "lceda_live"

                # 对有实质动作的工程才向 PCB 导入变更，纯只读审计仅做非破坏性检查
                should_import_pcb = bool(request.import_to_pcb and plan.actions)
                should_repour = bool(request.rebuild_pours and plan.actions)
                pref_pcb_uuid, pref_pcb_title = resolve_primary_pcb_target(
                    preview_after if preview_after.pcb_files else before_project
                )
                delegated_close = True
                cli_res = self.bridge.run_sch_and_pcb_verification(
                    sid,
                    import_to_pcb=should_import_pcb,
                    rebuild_pours=should_repour,
                    keep_open=request.keep_window_open,
                    read_only=not plan.actions,
                    preferred_pcb_uuid=pref_pcb_uuid,
                    preferred_pcb_title=pref_pcb_title,
                )
                sch_info = cli_res.get("sch") or {}
                pcb_info = cli_res.get("pcb") or {}

                verify.sch_drc_passed, verify.sch_drc_count = _drc_result(sch_info, "sch")
                net_text = sch_info.get("netlistText")
                if not isinstance(net_text, str) or not net_text.strip():
                    raise LcedaCliError("未读到原理图网表")
                verify._netlist_text = net_text
                verify.sch_netlist_parts = sum(1 for ln in net_text.splitlines() if ln.strip() == "DESIGNATOR")
                if not verify.sch_netlist_parts and any(c.designator and not c.is_power_or_port for c in before_project.sch_components):
                    raise LcedaCliError("原理图有器件但导出网表没有位号")

                if pcb_info.get("hasPcb") is True:
                    verify.pcb_imported = pcb_info.get("imported")
                    if should_import_pcb and verify.pcb_imported is not True:
                        raise LcedaCliError("未确认 PCB 变更导入成功")
                    verify.pcb_drc_passed, verify.pcb_drc_count = _drc_result(pcb_info, "pcb")
                    verify.pcb_uuid = pcb_info.get("pcbUuid")
                    verify.pcb_title = pcb_info.get("pcbTitle")
                    verify.pcb_stats = dict(pcb_info.get("stats") or {})
                elif before_project.pcb_files or pcb_info.get("hasPcb") is not False:
                    raise LcedaCliError("客户端未返回预期的 PCB 检查结果")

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
            except Exception as exc:
                verify.execution_errors.append(f"桌面客户端验证未完成: {exc}")
                verify.notes.append(f"桌面客户端实测执行异常: {exc}")
                log("live_client", "failed", f"桌面客户端实测异常: {exc}")
            finally:
                if verify.session_id and not delegated_close and not request.keep_window_open:
                    try:
                        self.bridge.session_close(verify.session_id, destroy=True)
                    except Exception as exc:
                        verify.notes.append(f"本次验证会话未能关闭，需检查编辑器。{exc}")
        elif request.live_eda and (pre_violations or verify.execution_errors or plan.validation_errors):
            verify.notes.append("由于改版前瞻检测到物理约束锁违例或目标/执行报错，已阻断下发至桌面 PCB 客户端并交由审计 Agent 自动回滚。")
            log("live_client", "info", "已拦截违规或存在执行异常的改版，跳过客户端写回并直接送审自动回滚。")

        return snap_dir, sha_before, verify
