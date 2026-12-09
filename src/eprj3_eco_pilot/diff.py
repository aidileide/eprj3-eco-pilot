"""三端硬件工程变更（ECO）Diff 计算与 Markdown 报告生成器。"""

from __future__ import annotations

import math

from eprj3_eco_pilot.graph import (
    _angle_delta_deg,
    _group_pcb_components_by_designator,
    _pair_pcb_instances,
    verify_constraint_locks,
)
from eprj3_eco_pilot.models import (
    ComponentChange,
    ConstraintLock,
    EcoDiffReport,
    PcbPoseMove,
    ProjectModel,
    SchComponent,
    TrackWidthChange,
)


def _group_sch_by_designator(components: list[SchComponent]) -> dict[str, list[SchComponent]]:
    """按位号归集非电源原理图器件列表，支持多 Part 芯片（如 U1A/U1B/U1C/U1D）逐 Part 对比。"""
    grouped: dict[str, list[SchComponent]] = {}
    for comp in components:
        if not comp.is_power_or_port and comp.designator:
            grouped.setdefault(comp.designator, []).append(comp)
    return grouped


def _pair_sch_parts(
    before_parts: list[SchComponent],
    after_parts: list[SchComponent],
) -> list[tuple[SchComponent, SchComponent]]:
    remaining = list(after_parts)
    pairs: list[tuple[SchComponent, SchComponent]] = []
    unmatched: list[SchComponent] = []
    for sb in before_parts:
        hit_idx: int | None = None
        if sb.record_id:
            for idx, sa in enumerate(remaining):
                if sa.record_id and sa.record_id == sb.record_id:
                    hit_idx = idx
                    break
        if hit_idx is not None:
            pairs.append((sb, remaining.pop(hit_idx)))
        else:
            unmatched.append(sb)
    for sb in unmatched:
        if remaining:
            pairs.append((sb, remaining.pop(0)))
    return pairs


def compute_eco_diff(
    before: ProjectModel,
    after: ProjectModel,
    lock: ConstraintLock | None = None,
) -> EcoDiffReport:
    """对比改版前后两个 `ProjectModel`，生成结构化 ECO Diff 与约束回归结果。"""
    before_sch = _group_sch_by_designator(before.sch_components)
    after_sch = _group_sch_by_designator(after.sch_components)

    before_pcb = _group_pcb_components_by_designator(before.pcb_components)
    after_pcb = _group_pcb_components_by_designator(after.pcb_components)

    all_before_des = set(before_sch) | set(before_pcb)
    all_after_des = set(after_sch) | set(after_pcb)

    added_components = sorted(all_after_des - all_before_des)
    removed_components = sorted(all_before_des - all_after_des)
    modified_components: list[ComponentChange] = []
    moved_pcb_components: list[PcbPoseMove] = []

    for des in sorted(all_before_des & all_after_des):
        sb_list = before_sch.get(des)
        sa_list = after_sch.get(des)
        if sb_list and sa_list:
            sch_changes: dict[str, tuple[str | None, str | None]] = {}
            for sb, sa in _pair_sch_parts(sb_list, sa_list):
                for field in (
                    "name",
                    "value",
                    "lcsc_part",
                    "manufacturer_part",
                    "jlcpcb_part_class",
                    "device_uuid",
                    "symbol_uuid",
                ):
                    vb = getattr(sb, field)
                    va = getattr(sa, field)
                    if vb != va and field not in sch_changes:
                        sch_changes[field] = (vb, va)
            if sch_changes:
                modified_components.append(
                    ComponentChange(designator=des, scope="schematic", changes=sch_changes)
                )

        pb_list = before_pcb.get(des)
        pa_list = after_pcb.get(des)
        if pb_list and pa_list:
            pcb_changes: dict[str, tuple[str | None, str | None]] = {}
            pcb_pairs, _, _ = _pair_pcb_instances(pb_list, pa_list)
            for pb, pa in pcb_pairs:
                for field in ("footprint", "device_name", "device_uuid"):
                    vb = getattr(pb, field)
                    va = getattr(pa, field)
                    if vb != va and field not in pcb_changes:
                        pcb_changes[field] = (vb, va)

                dx = pa.x - pb.x
                dy = pa.y - pb.y
                dist = math.hypot(dx, dy)
                if dist > 1e-6 or _angle_delta_deg(pa.angle, pb.angle) > 1e-4 or pa.layer_id != pb.layer_id:
                    moved_pcb_components.append(
                        PcbPoseMove(
                            designator=des,
                            dx_mil=round(dx, 4),
                            dy_mil=round(dy, 4),
                            delta_mil=round(dist, 4),
                            before_angle=pb.angle,
                            after_angle=pa.angle,
                            before_layer=pb.layer_id,
                            after_layer=pa.layer_id,
                        )
                    )
            if pcb_changes:
                modified_components.append(
                    ComponentChange(designator=des, scope="pcb", changes=pcb_changes)
                )

    before_tracks_by_id = {t.record_id: t for t in before.pcb_tracks if t.record_id}
    widened_by_net: dict[str, list[tuple[float, float]]] = {}
    for ta in after.pcb_tracks:
        tb = before_tracks_by_id.get(ta.record_id)
        if tb is not None and ta.width > tb.width + 1e-4:
            widened_by_net.setdefault(ta.net_name or tb.net_name, []).append((tb.width, ta.width))

    widened_net_tracks = [
        TrackWidthChange(
            net_name=net,
            segments_widened=len(pairs),
            min_width_before_mil=round(min(p[0] for p in pairs), 3),
            min_width_after_mil=round(min(p[1] for p in pairs), 3),
        )
        for net, pairs in sorted(widened_by_net.items())
    ]

    before_nets = set(before.nets)
    after_nets = set(after.nets)
    added_nets = sorted(after_nets - before_nets)
    removed_nets = sorted(before_nets - after_nets)

    effective_lock = lock or ConstraintLock(
        lock_board_outline=True,
        locked_designators=[],
    )
    violations = verify_constraint_locks(before, after, effective_lock)
    board_outline_changed = any(v.kind == "board_outline" for v in violations)
    if not effective_lock.lock_board_outline:
        # 即使未开启板框锁，依然准确标注板框是否发生实质变化
        outline_check = verify_constraint_locks(
            before,
            after,
            ConstraintLock(lock_board_outline=True, locked_designators=[]),
        )
        board_outline_changed = len(outline_check) > 0

    return EcoDiffReport(
        before_name=before.name,
        after_name=after.name,
        added_components=added_components,
        removed_components=removed_components,
        modified_components=modified_components,
        moved_pcb_components=moved_pcb_components,
        widened_net_tracks=widened_net_tracks,
        added_nets=added_nets,
        removed_nets=removed_nets,
        board_outline_changed=board_outline_changed,
        lock_violations=violations,
        passed_regression=(len(violations) == 0),
    )


def render_eco_diff_markdown(report: EcoDiffReport) -> str:
    """将结构化 `EcoDiffReport` 渲染为便于审阅与归档的简体中文 Markdown 报告。"""
    status_text = "通过 (PASSED)" if report.passed_regression else f"失败 ({len(report.lock_violations)} 项违例)"
    lines = [
        f"# 硬件工程变更单 (ECO Diff): `{report.before_name}` → `{report.after_name}`",
        "",
        f"- **约束回归验收状态**：{status_text}",
        f"- **板框 (`BOARD_OUTLINE`) 是否变更**：{'是' if report.board_outline_changed else '否 (0.00 mil)'}",
        f"- **新增器件**：{', '.join(report.added_components) if report.added_components else '无'}",
        f"- **移除器件**：{', '.join(report.removed_components) if report.removed_components else '无'}",
        f"- **新增网络**：{', '.join(report.added_nets) if report.added_nets else '无'}",
        f"- **移除网络**：{', '.join(report.removed_nets) if report.removed_nets else '无'}",
        "",
        "## 一、器件属性 / BOM 变更",
        "",
    ]

    field_labels = {
        "name": "显示名称 (Name)",
        "value": "电气规格 (Value)",
        "lcsc_part": "立创料号 (LCSC)",
        "manufacturer_part": "厂家型号 (MFR Part)",
        "jlcpcb_part_class": "立创库别 (Basic/Extended)",
        "device_uuid": "设备 UUID",
        "symbol_uuid": "符号 UUID",
        "footprint": "PCB 封装",
        "device_name": "器件名称",
    }

    if report.modified_components:
        lines.extend(
            [
                "| 位号 | 所属端 | 变更字段 | 改版前 | 改版后 |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for mc in report.modified_components:
            for field, (vb, va) in mc.changes.items():
                label = field_labels.get(field, f"`{field}`")
                lines.append(f"| `{mc.designator}` | {mc.scope} | {label} | `{vb}` | `{va}` |")
    else:
        lines.append("_无器件属性变更。_")

    lines.extend(["", "## 二、PCB 器件位姿偏移", ""])
    if report.moved_pcb_components:
        lines.extend(
            [
                "| 位号 | ΔX (mil) | ΔY (mil) | 总位移 (mil) | 角度变化 | 层变化 |",
                "| --- | --- | --- | --- | --- | --- |",
            ]
        )
        for mv in report.moved_pcb_components:
            lines.append(
                f"| `{mv.designator}` | {mv.dx_mil} | {mv.dy_mil} | {mv.delta_mil} | "
                f"{mv.before_angle}° → {mv.after_angle}° | {mv.before_layer} → {mv.after_layer} |"
            )
    else:
        lines.append("_全部 PCB 器件保持 0.00 mil 原位锁定。_")

    if report.widened_net_tracks:
        lines.extend(
            [
                "",
                "## 二（附）、PCB 铜皮走线线宽 DFM 优化",
                "",
                "| 网络名 | 调整线段数 | 原最小线宽 (mil) | 现最小线宽 (mil) |",
                "| --- | --- | --- | --- |",
            ]
        )
        for tw in report.widened_net_tracks:
            lines.append(
                f"| `{tw.net_name}` | {tw.segments_widened} | `{tw.min_width_before_mil}` | **`{tw.min_width_after_mil}`** |"
            )

    lines.extend(["", "## 三、物理约束锁校验结果", ""])
    if report.lock_violations:
        lines.extend(
            [
                "| 违例类型 | 目标对象 | 偏移量 (mil) | 详情说明 |",
                "| --- | --- | --- | --- |",
            ]
        )
        for v in report.lock_violations:
            delta_s = f"{v.delta_mil}" if v.delta_mil is not None else "-"
            lines.append(f"| `{v.kind}` | `{v.target}` | {delta_s} | {v.detail} |")
    else:
        lines.append("所有锁定器件与机械板框均严格满足 `<= tolerance_mil` 零偏移要求。")

    lines.append("")
    return "\n".join(lines)
