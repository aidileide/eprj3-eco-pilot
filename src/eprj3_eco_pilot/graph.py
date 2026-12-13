"""基于 NetworkX 的硬件连通拓扑、最小影响子图与物理约束锁引擎。"""

from __future__ import annotations

import math
from collections import Counter, deque
from typing import Any

import networkx as nx

from eprj3_eco_pilot.models import (
    BoardOutline,
    BomAuditGroup,
    BomAuditReport,
    ConstraintLock,
    ImpactAnalysis,
    LockViolation,
    PcbComponent,
    ProjectModel,
)

DEFAULT_GLOBAL_POWER_NETS: frozenset[str] = frozenset(
    {
        "GND",
        "AGND",
        "DGND",
        "PGND",
        "VCC",
        "VDD",
        "VCC_SYS",
        "BAT_P",
        "VBUS",
        "VBAT",
        "3V3",
        "3.3V",
        "5V",
        "+3V3",
        "+5V",
        "+12V",
        "5V_USB",
    }
)

# 锂电保护回路负端 BAT_N 绝对不可视为全板大 GND 忽略，须始终保持拓扑受影响边界可见
EXCLUDED_FROM_GLOBAL_POWER: frozenset[str] = frozenset({"BAT_N"})

MECHANICAL_DESIGNATOR_PREFIXES: tuple[str, ...] = ("J", "SW", "H", "USB", "CON", "KEY")


def is_global_power_net(
    net_name: str,
    global_power_nets: frozenset[str] = DEFAULT_GLOBAL_POWER_NETS,
) -> bool:
    """判定指定网络是否属于全局供电/大面积地网（显式排除电池保护负端 BAT_N，大小写无关）。"""
    up = net_name.strip().upper()
    if up in EXCLUDED_FROM_GLOBAL_POWER:
        return False
    if global_power_nets is DEFAULT_GLOBAL_POWER_NETS:
        return up in global_power_nets
    return up in {n.strip().upper() for n in global_power_nets}


def _comp_node(designator: str) -> tuple[str, str]:
    return ("COMP", designator)


def _net_node(net_name: str) -> tuple[str, str]:
    return ("NET", net_name)


def _all_component_designators(project: ProjectModel) -> list[str]:
    """汇总工程内所有普通元器件位号（优先 PCB 与非电源符号原理图器件的并集）。"""
    seen: set[str] = set()
    for pc in project.pcb_components:
        seen.add(pc.designator)
    for sc in project.sch_components:
        if not sc.is_power_or_port and sc.designator:
            seen.add(sc.designator)
    return sorted(seen)


def build_connectivity_graph(project: ProjectModel) -> nx.Graph:
    """基于 PCB 焊盘网络构建 `Component <-> Net` 双向连通图。"""
    graph = nx.Graph()

    for designator in _all_component_designators(project):
        graph.add_node(_comp_node(designator), kind="component", label=designator)

    for net_name in project.nets:
        if net_name:
            graph.add_node(_net_node(net_name), kind="net", label=net_name)

    for pad in project.pad_nets:
        if not pad.designator or not pad.net_name:
            continue
        c_node = _comp_node(pad.designator)
        n_node = _net_node(pad.net_name)
        if not graph.has_node(c_node):
            graph.add_node(c_node, kind="component", label=pad.designator)
        if not graph.has_node(n_node):
            graph.add_node(n_node, kind="net", label=pad.net_name)
        if graph.has_edge(c_node, n_node):
            graph[c_node][n_node]["pads"].append(pad.pad_num)
        else:
            graph.add_edge(c_node, n_node, pads=[pad.pad_num])

    return graph


def compute_impact_subgraph(
    project: ProjectModel,
    target_designators: list[str],
    hops: int = 1,
    ignore_power_nets: bool = True,
    global_power_nets: frozenset[str] = DEFAULT_GLOBAL_POWER_NETS,
) -> ImpactAnalysis:
    """计算目标改版器件的最小受影响拓扑子图。

    在 `Component <-> Net` 二分图中，1 跳表示从器件穿过非电源信号网抵达直连邻居器件；
    `hops=0` 表示仅修改器件自身局部参数而不向外扩散到邻居器件，仅列出边界直连信号网。
    """
    if hops < 0:
        raise ValueError(f"hops 必须 >= 0，当前收到: {hops}")

    all_designators = _all_component_designators(project)
    valid_set = set(all_designators)
    targets = sorted({t.strip() for t in target_designators if t.strip()})
    missing = [t for t in targets if t not in valid_set]
    if missing:
        raise KeyError(f"工程中未找到目标器件位号: {', '.join(missing)}")

    graph = build_connectivity_graph(project)
    ignored_nets_in_project = sorted(
        {n for n in project.nets if ignore_power_nets and is_global_power_net(n, global_power_nets)}
    )
    ignored_upper = {n.upper() for n in ignored_nets_in_project}

    affected_comps: set[str] = set(targets)
    affected_signal_nets: set[str] = set()
    boundary_nets: set[str] = set()

    # BFS 队列元素：(node, comp_hop_distance)
    queue: deque[tuple[tuple[str, str], int]] = deque((_comp_node(t), 0) for t in targets)
    visited_comps: set[str] = set(targets)

    while queue:
        node, dist = queue.popleft()
        for nbr in graph.neighbors(node):
            n_kind = graph.nodes[nbr]["kind"]
            n_label = graph.nodes[nbr]["label"]
            if n_kind != "net":
                continue
            if ignore_power_nets and n_label.upper() in ignored_upper:
                continue

            if dist < hops:
                affected_signal_nets.add(n_label)
                for next_comp in graph.neighbors(nbr):
                    if graph.nodes[next_comp]["kind"] != "component":
                        continue
                    next_des = graph.nodes[next_comp]["label"]
                    affected_comps.add(next_des)
                    if next_des not in visited_comps:
                        visited_comps.add(next_des)
                        queue.append((next_comp, dist + 1))
            else:
                boundary_nets.add(n_label)

    # 已进入 affected_signal_nets 的网络不再重复归为外部边界网
    boundary_nets -= affected_signal_nets
    untouched = sorted(set(all_designators) - affected_comps)

    return ImpactAnalysis(
        target_designators=targets,
        hops=hops,
        ignored_global_nets=ignored_nets_in_project,
        affected_designators=sorted(affected_comps),
        affected_signal_nets=sorted(affected_signal_nets),
        boundary_nets=sorted(boundary_nets),
        untouched_designators=untouched,
    )


def _path_max_diff_mil(a_val: Any, b_val: Any) -> float | None:
    """递归比较板框路径节点（兼容扁平数组与嵌套二维轮廓列表），不兼容返回 None。"""
    if isinstance(a_val, (int, float)) and not isinstance(a_val, bool) and isinstance(b_val, (int, float)) and not isinstance(b_val, bool):
        return abs(float(a_val) - float(b_val))
    if isinstance(a_val, list) and isinstance(b_val, list):
        if len(a_val) != len(b_val):
            return None
        max_delta = 0.0
        for sub_a, sub_b in zip(a_val, b_val, strict=True):
            sub_d = _path_max_diff_mil(sub_a, sub_b)
            if sub_d is None:
                return None
            if sub_d > max_delta:
                max_delta = sub_d
        return max_delta
    return 0.0 if a_val == b_val else None


def _outline_max_diff_mil(a: BoardOutline, b: BoardOutline) -> float | None:
    """比较两份板框定义，若相同返回 0.0，数值偏移返回最大差值，结构不兼容返回 None。"""
    if a.layer_id != b.layer_id or a.poly_type != b.poly_type:
        return None
    return _path_max_diff_mil(a.path, b.path)


def _angle_delta_deg(a1: float, a2: float) -> float:
    diff = abs(a1 - a2) % 360.0
    return min(diff, 360.0 - diff)


def _group_pcb_components_by_designator(components: list[PcbComponent]) -> dict[str, list[PcbComponent]]:
    """按位号归集 PCB 器件列表，避免重复位号静默覆写掩盖位移违例。"""
    grouped: dict[str, list[PcbComponent]] = {}
    for comp in components:
        grouped.setdefault(comp.designator, []).append(comp)
    return grouped


def _pair_pcb_instances(
    before_list: list[PcbComponent],
    after_list: list[PcbComponent],
) -> tuple[list[tuple[PcbComponent, PcbComponent]], list[PcbComponent], list[PcbComponent]]:
    """对同位号的多个 PCB 实例按 record_id → unique_id → 顺序精确配对。"""
    remaining_after = list(after_list)
    pairs: list[tuple[PcbComponent, PcbComponent]] = []
    unmatched_before: list[PcbComponent] = []

    for cb in before_list:
        hit_idx: int | None = None
        if cb.record_id:
            for idx, ca in enumerate(remaining_after):
                if ca.record_id and ca.record_id == cb.record_id:
                    hit_idx = idx
                    break
        if hit_idx is None and cb.unique_id:
            for idx, ca in enumerate(remaining_after):
                if ca.unique_id and ca.unique_id == cb.unique_id:
                    hit_idx = idx
                    break
        if hit_idx is not None:
            pairs.append((cb, remaining_after.pop(hit_idx)))
        else:
            unmatched_before.append(cb)

    still_missing: list[PcbComponent] = []
    for cb in unmatched_before:
        if remaining_after:
            pairs.append((cb, remaining_after.pop(0)))
        else:
            still_missing.append(cb)

    return pairs, still_missing, remaining_after


def verify_constraint_locks(
    before: ProjectModel,
    after: ProjectModel,
    lock: ConstraintLock,
) -> list[LockViolation]:
    """校验改版前后板框轮廓、所有锁定器件实例位姿及可选铜皮/过孔完整性约束。"""
    violations: list[LockViolation] = []
    tol = lock.tolerance_mil
    tol_deg = lock.tolerance_deg

    if lock.lock_board_outline:
        if len(before.board_outlines) != len(after.board_outlines):
            violations.append(
                LockViolation(
                    kind="board_outline",
                    target="BOARD_OUTLINE",
                    detail=(
                        f"板框多边形数量发生变化: {len(before.board_outlines)} -> {len(after.board_outlines)}"
                    ),
                )
            )
        else:
            for idx, (ob, oa) in enumerate(zip(before.board_outlines, after.board_outlines, strict=True)):
                delta = _outline_max_diff_mil(ob, oa)
                if delta is None or delta > tol:
                    violations.append(
                        LockViolation(
                            kind="board_outline",
                            target=f"BOARD_OUTLINE[{idx}]",
                            detail=f"板框坐标或几何结构超出锁定容差 ({tol} mil)",
                            delta_mil=round(delta, 4) if delta is not None else None,
                        )
                    )

    before_groups = _group_pcb_components_by_designator(before.pcb_components)
    after_groups = _group_pcb_components_by_designator(after.pcb_components)

    for des in lock.locked_designators:
        b_list = before_groups.get(des)
        if not b_list:
            violations.append(
                LockViolation(
                    kind="lock_missing_in_before",
                    target=des,
                    detail=f"锁定器件 {des} 在基准 PCB 中不存在",
                )
            )
            continue
        a_list = after_groups.get(des)
        if not a_list:
            violations.append(
                LockViolation(
                    kind="component_removed",
                    target=des,
                    detail=f"锁定器件 {des} 在改版后 PCB 中丢失",
                )
            )
            continue

        pairs, missing_b, _extra_a = _pair_pcb_instances(b_list, a_list)
        for cb in missing_b:
            violations.append(
                LockViolation(
                    kind="component_removed",
                    target=des,
                    detail=f"锁定器件 {des}（实例 {cb.record_id}）在改版后 PCB 中丢失",
                )
            )

        for cb, ca in pairs:
            dist_mil = math.hypot(ca.x - cb.x, ca.y - cb.y)
            d_angle = _angle_delta_deg(ca.angle, cb.angle)

            if dist_mil > tol:
                violations.append(
                    LockViolation(
                        kind="position_moved",
                        target=des,
                        detail=(
                            f"锁定器件 {des} 发生位移: ({cb.x}, {cb.y}) -> ({ca.x}, {ca.y}) mil"
                        ),
                        delta_mil=round(dist_mil, 4),
                    )
                )
            if d_angle > tol_deg:
                violations.append(
                    LockViolation(
                        kind="angle_changed",
                        target=des,
                        detail=f"锁定器件 {des} 旋转角度变化: {cb.angle}° -> {ca.angle}°",
                    )
                )
            if ca.layer_id != cb.layer_id:
                violations.append(
                    LockViolation(
                        kind="layer_changed",
                        target=des,
                        detail=f"锁定器件 {des} 所在板层变化: layer {cb.layer_id} -> {ca.layer_id}",
                    )
                )

    if lock.lock_copper_for_unlocked_nets:
        # 严格铜皮保护模式：同时校验走线数量、走线几何/网络/层/线宽，以及过孔数量/位置/孔径
        if len(before.pcb_tracks) != len(after.pcb_tracks):
            violations.append(
                LockViolation(
                    kind="copper_tracks_changed",
                    target="PCB_TRACKS",
                    detail=f"走线数量变化: {len(before.pcb_tracks)} -> {len(after.pcb_tracks)}",
                )
            )
        else:
            after_tracks_by_id = {t.record_id: t for t in after.pcb_tracks if t.record_id}
            mutated_tracks = 0
            for tb in before.pcb_tracks:
                ta = after_tracks_by_id.get(tb.record_id)
                if ta is None:
                    mutated_tracks += 1
                    continue
                if (
                    ta.net_name != tb.net_name
                    or ta.layer_id != tb.layer_id
                    or abs(ta.start_x - tb.start_x) > tol
                    or abs(ta.start_y - tb.start_y) > tol
                    or abs(ta.end_x - tb.end_x) > tol
                    or abs(ta.end_y - tb.end_y) > tol
                    or abs(ta.width - tb.width) > tol
                ):
                    mutated_tracks += 1
            if mutated_tracks > 0:
                violations.append(
                    LockViolation(
                        kind="copper_tracks_changed",
                        target="PCB_TRACKS",
                        detail=f"检测到 {mutated_tracks} 条锁定铜皮走线发生几何/网络/层或线宽变更",
                    )
                )

        if len(before.pcb_vias) != len(after.pcb_vias):
            violations.append(
                LockViolation(
                    kind="copper_vias_changed",
                    target="PCB_VIAS",
                    detail=f"过孔数量变化: {len(before.pcb_vias)} -> {len(after.pcb_vias)}",
                )
            )
        else:
            after_vias_by_id = {v.record_id: v for v in after.pcb_vias if v.record_id}
            mutated_vias = 0
            for vb in before.pcb_vias:
                va = after_vias_by_id.get(vb.record_id)
                if va is None:
                    mutated_vias += 1
                    continue
                if (
                    va.net_name != vb.net_name
                    or abs(va.center_x - vb.center_x) > tol
                    or abs(va.center_y - vb.center_y) > tol
                    or abs(va.hole_diameter - vb.hole_diameter) > tol
                    or abs(va.via_diameter - vb.via_diameter) > tol
                ):
                    mutated_vias += 1
            if mutated_vias > 0:
                violations.append(
                    LockViolation(
                        kind="copper_vias_changed",
                        target="PCB_VIAS",
                        detail=f"检测到 {mutated_vias} 颗锁定过孔发生位置/孔径/网络变更",
                    )
                )

    return violations


def suggest_constraint_locks(
    project: ProjectModel,
    impact: ImpactAnalysis,
    lock_untouched: bool = True,
) -> ConstraintLock:
    """根据影响子图与封装位号特征自动生成物理边界及安全区约束锁配置。"""
    locked: set[str] = set()
    pcb_des = {c.designator for c in project.pcb_components}
    for des in pcb_des:
        up = des.upper()
        if any(up.startswith(pfx) and (len(up) == len(pfx) or up[len(pfx) :].isdigit()) for pfx in MECHANICAL_DESIGNATOR_PREFIXES):
            locked.add(des)
        elif up.startswith(("USB", "CON", "KEY")):
            locked.add(des)
    if lock_untouched:
        locked.update(des for des in impact.untouched_designators if des in pcb_des)
    return ConstraintLock(
        lock_board_outline=True,
        locked_designators=sorted(locked),
        tolerance_mil=0.001,
    )


def _normalize_jlcpcb_class(raw: str | None) -> str:
    """将中文/英文嘉立创物料类别统一归一化为标准标签。"""
    txt = (raw or "").strip()
    if not txt:
        return "Unknown"
    low = txt.lower()
    if low in ("basic part", "basic") or "基础库" in txt:
        return "Basic Part"
    if low in ("extended part", "extended") or "扩展库" in txt or "扩展件" in txt:
        return "Extended Part"
    return txt


DEFAULT_SETUP_FEE_RMB = 20.0


def setup_quote(groups: int, replacements: int, unit_fen: int, free: int) -> dict[str, int]:
    """按唯一扩展料组计价。前后各扣一次免收组数，不作用于器件数量。"""
    if any(type(n) is not int or n < 0 for n in (groups, replacements, unit_fen, free)):
        raise ValueError("计费参数应为非负整数")
    if replacements > groups:
        raise ValueError("替代组数超出原始扩展料组数")
    before = max(0, groups - free) * unit_fen
    after = max(0, groups - replacements - free) * unit_fen
    return dict(groups=groups, replacements=replacements, unit_fen=unit_fen, free=free,
                before_fen=before, after_fen=after, savings_fen=before - after)


def compare_designators(project: ProjectModel) -> dict[str, Any]:
    """按原文对照 BOM 位号与 PCB 记录。集合差异只能用于复核，不能据此推断漏装。"""
    schematic = {c.designator for c in project.sch_components if c.designator and not c.is_power_or_port}
    counts = Counter(c.designator for c in project.pcb_components if c.designator and not c.designator_is_fallback)
    pcb = set(counts)
    # /NI 是原始文本线索，不据此删除 BOM 条目或自动判断不装。
    marked = {c.designator for c in project.sch_components if c.designator and not c.is_power_or_port
              and (c.value or "").strip().upper().endswith("/NI")}
    return {
        "schematic_refs": len(schematic),
        "pcb_records": len(project.pcb_components),
        "matched_refs": len(schematic & pcb),
        "schematic_only": sorted(schematic - pcb),
        "schematic_only_ni": sorted(marked - pcb),
        "pcb_only": sorted(pcb - schematic),
        "pcb_duplicates": {ref: n for ref, n in sorted(counts.items()) if n > 1},
        "pcb_unnamed": len(project.pcb_components) - sum(counts.values()),
        "unresolved_refs": sorted(ref for ref in schematic | pcb if "?" in ref),
    }


def audit_bom_and_supply_chain(project: ProjectModel) -> BomAuditReport:
    """分析工程原理图物料的立创料号覆盖率、基础库/扩展库占比与 SMT 换料费优化潜力。"""
    # 按 Designator 去重多部件符号（如 MCU U1A/U1B/U1C/U1D 在 BOM 中仅计 1 颗物理芯片）
    real_parts: list[Any] = []
    seen_des: set[str] = set()
    for c in project.sch_components:
        if c.is_power_or_port or not c.designator:
            continue
        if c.designator in seen_des:
            continue
        seen_des.add(c.designator)
        real_parts.append(c)

    grouped_refs: dict[tuple[str, ...], list[str]] = {}
    grouped_meta: dict[tuple[str, ...], tuple[str, str, str, str, str]] = {}
    basic_refs = 0
    extended_refs = 0
    unlinked_refs = 0

    for comp in real_parts:
        lcsc = (comp.lcsc_part or "").strip()
        norm_cls = _normalize_jlcpcb_class(comp.jlcpcb_part_class)
        if not lcsc:
            unlinked_refs += 1
        if norm_cls == "Basic Part":
            basic_refs += 1
        elif norm_cls == "Extended Part":
            extended_refs += 1

        # 已绑定立创 C 编号时按 (料号大写, 库别) 归并为同一盘料，避免 10k / 10kΩ 写法差异双算 ¥20 换料费
        if lcsc:
            gkey: tuple[str, ...] = ("LCSC", lcsc.upper(), norm_cls)
        else:
            gkey = (
                "UNLINKED",
                comp.manufacturer_part or comp.name or "",
                comp.value or "",
                comp.footprint_name or "",
                norm_cls,
            )
        grouped_refs.setdefault(gkey, []).append(comp.designator or "")
        if gkey not in grouped_meta:
            grouped_meta[gkey] = (
                lcsc,
                comp.manufacturer_part or comp.name or "",
                comp.value or "",
                comp.footprint_name or "",
                norm_cls,
            )

    groups: list[BomAuditGroup] = []
    unique_basic = 0
    unique_extended = 0
    total_ext_fee = 0.0
    suggestions: list[str] = []

    for gkey, refs in sorted(
        grouped_refs.items(),
        key=lambda item: (
            0 if grouped_meta[item[0]][4] == "Extended Part" else 1,
            -len(item[1]),
            grouped_meta[item[0]][0],
        ),
    ):
        lcsc, mfr_part, val, fp, norm_cls = grouped_meta[gkey]
        fee = DEFAULT_SETUP_FEE_RMB if norm_cls == "Extended Part" else 0.0
        hint = None
        sorted_refs = sorted(refs)
        refs_label = (
            f"{sorted_refs[0]}..{sorted_refs[-1]} (共{len(sorted_refs)}颗)"
            if len(sorted_refs) > 6
            else ", ".join(sorted_refs)
        )
        is_rc = all(r.upper().startswith(("R", "C")) and not r.upper().startswith(("CON", "CN")) for r in sorted_refs)
        if norm_cls == "Basic Part":
            unique_basic += 1
        elif norm_cls == "Extended Part":
            unique_extended += 1
            total_ext_fee += fee
            if is_rc and any(token in fp.upper() or token in (val or "").upper() for token in ("0402", "0603", "0805", "R0", "C0")):
                hint = "常规阻容属于扩展库，优先替换为同封装立创基础库可立省 ¥20 换料费。"
                suggestions.append(
                    f"器件 {refs_label} ({lcsc or mfr_part}, {val or '-'}) 为扩展库常规阻容，建议替换为立创基础库同规格料号（省 ¥20/种）。"
                )
            elif len(sorted_refs) >= 10:
                hint = "高频重复扩展库料号，若量产建议评估基础库同封装替代料。"
                suggestions.append(
                    f"大批量器件 {refs_label} ({lcsc or mfr_part}) 当前为扩展库，若存在基础库替代可省 ¥20/种换料费。"
                )
        if not lcsc:
            suggestions.append(f"器件 {refs_label} ({val or mfr_part}) 尚未绑定立创 C 编号，SMT 下单前需补齐匹配。")

        groups.append(
            BomAuditGroup(
                lcsc_part=lcsc or None,
                manufacturer_part=mfr_part or None,
                value=val or None,
                footprint_name=fp or None,
                jlcpcb_part_class=norm_cls,
                designators=sorted(refs),
                quantity=len(refs),
                extended_fee_rmb=fee,
                optimization_hint=hint,
            )
        )

    if unique_extended > 0 and not suggestions:
        suggestions.append(f"当前共 {unique_extended} 种唯一扩展库料号（接插件/IC 等），预计 SMT 扩展换料费约 ¥{total_ext_fee:.0f}。")
    if real_parts and unlinked_refs == 0 and basic_refs == len(real_parts) and total_ext_fee == 0:
        suggestions.append("全板 100% 为立创基础库且均绑定 C 编号，SMT 换料费为 ¥0。")

    return BomAuditReport(
        total_parts=len(real_parts),
        unique_parts=len(groups),
        basic_part_refs=basic_refs,
        extended_part_refs=extended_refs,
        unlinked_part_refs=unlinked_refs,
        unique_basic_parts=unique_basic,
        unique_extended_parts=unique_extended,
        estimated_extended_fee_rmb=round(total_ext_fee, 2),
        groups=groups,
        suggestions=suggestions,
    )
