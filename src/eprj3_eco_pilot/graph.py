"""基于 NetworkX 的硬件连通拓扑、最小影响子图与物理约束锁引擎。"""

from __future__ import annotations

import math
from collections import deque
from typing import Any

import networkx as nx

from eprj3_eco_pilot.models import (
    BoardOutline,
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
        "3V3",
        "3.3V",
        "5V",
        "VBUS",
        "VBAT",
        "+3V3",
        "+5V",
        "+12V",
    }
)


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
        {n for n in project.nets if ignore_power_nets and n.upper() in global_power_nets}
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
        kind, label = node
        if kind == "component":
            pass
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


def _outline_max_diff_mil(a: BoardOutline, b: BoardOutline) -> float | None:
    """比较两份板框定义，若相同返回 0.0，数值偏移返回最大差值，结构不兼容返回 None。"""
    if a.layer_id != b.layer_id or a.poly_type != b.poly_type or len(a.path) != len(b.path):
        return None
    max_delta = 0.0
    for va, vb in zip(a.path, b.path, strict=True):
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            max_delta = max(max_delta, abs(float(va) - float(vb)))
        elif va != vb:
            return None
    return max_delta


def _angle_delta_deg(a1: float, a2: float) -> float:
    diff = abs(a1 - a2) % 360.0
    return min(diff, 360.0 - diff)


def _index_pcb_components(components: list[PcbComponent]) -> dict[str, PcbComponent]:
    return {c.designator: c for c in components}


def verify_constraint_locks(
    before: ProjectModel,
    after: ProjectModel,
    lock: ConstraintLock,
) -> list[LockViolation]:
    """校验改版前后板框轮廓及所有锁定器件在 PCB 上的物理位姿约束。"""
    violations: list[LockViolation] = []
    tol = lock.tolerance_mil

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
                            delta_mil=delta,
                        )
                    )

    before_map = _index_pcb_components(before.pcb_components)
    after_map = _index_pcb_components(after.pcb_components)

    for des in lock.locked_designators:
        if des not in before_map:
            violations.append(
                LockViolation(
                    kind="lock_missing_in_before",
                    target=des,
                    detail=f"锁定器件 {des} 在基准 PCB 中不存在",
                )
            )
            continue
        if des not in after_map:
            violations.append(
                LockViolation(
                    kind="component_removed",
                    target=des,
                    detail=f"锁定器件 {des} 在改版后 PCB 中丢失",
                )
            )
            continue

        cb = before_map[des]
        ca = after_map[des]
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
        if d_angle > tol:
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
        # 可选严格模式：校验除明显变更外全板铜线/过孔数量是否未遭破坏
        if len(before.pcb_tracks) != len(after.pcb_tracks):
            violations.append(
                LockViolation(
                    kind="copper_tracks_changed",
                    target="PCB_TRACKS",
                    detail=f"走线数量变化: {len(before.pcb_tracks)} -> {len(after.pcb_tracks)}",
                )
            )

    return violations
