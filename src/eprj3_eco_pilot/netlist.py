"""将嘉立创 Protel2 原理图网表与 PCB 的 PAD_NET 逐脚核对。"""

from __future__ import annotations

import re
from collections import defaultdict

from .models import ProjectModel


def _read_protel2(text: str) -> tuple[set[str], dict[str, str], dict[str, int]]:
    lines = iter(line.strip() for line in text.lstrip("\ufeff").splitlines())
    if next(lines, None) != "PROTEL NETLIST 2.0":
        raise ValueError("缺少 Protel2 网表头")
    parts: set[str] = set()
    nets: set[str] = set()
    pins: dict[str, str] = {}
    pin_rows: dict[str, str] = {}
    pin_counts: dict[str, int] = {}
    for tag in lines:
        if not tag:
            continue
        if tag == "[":
            if next(lines, None) != "DESIGNATOR":
                raise ValueError("器件块缺少位号字段")
            ref = next(lines, "")
            if not ref or ref in parts or "\ufffd" in ref:
                raise ValueError("网表位号缺失、重复或编码损坏")
            parts.add(ref)
            for field in lines:
                if field == "]":
                    break
                if field in ("[", "("):
                    raise ValueError("器件块未闭合")
            else:
                raise ValueError("器件块被截断")
            continue
        if tag != "(":
            raise ValueError("无法解析网表块")
        net = next(lines, "")
        if not net or net in nets or "\ufffd" in net:
            raise ValueError("网络名缺失、重复或编码损坏")
        nets.add(net)
        count = 0
        for row in lines:
            if row == ")":
                break
            if not row:
                continue
            # 嘉立创 Protel2 第一列为 位号-脚号。保留完整字符串，避免拆错带连字符的位号。
            pin = row.split(maxsplit=1)[0]
            if pin.endswith("-") or "\ufffd" in pin or pin.rpartition("-")[0] not in parts:
                raise ValueError(f"网表引脚无法归属器件或编码损坏 {pin[:80]}")
            if pin in pins:
                if pins[pin] != net:
                    raise ValueError(f"网表引脚跨网络重复出现 {pin[:80]}")
                if pin_rows[pin] != row:
                    raise ValueError(f"网表重复引脚行定义不一致 {pin[:80]}")
                pin_counts[pin] += 1
            else:
                pins[pin] = net
                pin_rows[pin] = row
                pin_counts[pin] = 1
            count += 1
        else:
            raise ValueError("网络块被截断")
        if not count:
            raise ValueError("网表含空网络块")
    if not pins:
        raise ValueError("网表没有可比对的联网引脚")
    return parts, pins, pin_counts


_GENERATED_NET = re.compile(r"\$\d+N\d+")


def _compare_groups(sch: dict[str, str], pcb: dict[str, set[str]]) -> dict:
    """另行核对同网端点集合。集合相等也不能忽略电源名、接口名、未布线及 DRC 差异。"""
    sch_groups: dict[str, set[str]] = defaultdict(set)
    pcb_groups: dict[str, set[str]] = defaultdict(set)
    for pin, net in sch.items():
        sch_groups[net].add(pin)
    for pin, nets in pcb.items():
        for net in nets:
            pcb_groups[net].add(pin)

    # 同号多焊盘跨网时，所有相关分组都处于冲突状态，不能解释为单纯改名。
    by_members = {frozenset(pins): net for net, pins in pcb_groups.items()
                  if all(len(pcb[pin]) == 1 for pin in pins)}
    aliases = []
    aligned = name_only = 0
    for net, pins in sch_groups.items():
        other = by_members.get(frozenset(pins))
        if other is None:
            continue
        aligned += len(pins)
        if other != net:
            name_only += len(pins)
            generated = all(_GENERATED_NET.fullmatch(n) for n in (net, other))
            aliases.append(dict(schematic=net, pcb=other, pins=len(pins), generated_names=generated))
    changed = len(sch.keys() | pcb.keys()) - aligned
    return dict(connectivity_match=changed == 0, connectivity_changed_pins=changed,
                name_only_pins=name_only, renamed_nets_count=len(aliases),
                generated_renames=sum(row["generated_names"] for row in aliases),
                renamed_nets=aliases[:20])


def compare_protel_pins(project: ProjectModel, text: str) -> dict:
    """相同器件的同号同网焊盘算一个电气引脚。只比对有网络的端点，不推断实际布线。"""
    if len(project.pcb_files) != 1:
        raise ValueError("需要唯一 PCB，不能合并不同板的引脚")
    parts, sch, sch_counts = _read_protel2(text)
    physical = 0
    assignments: dict[str, set[str]] = defaultdict(set)
    owners: dict[str, tuple[str, str, str]] = {}
    seen_comp_pad_elems: dict[tuple[str, str], set[str]] = defaultdict(set)
    connected_pad_elems: dict[str, set[str]] = defaultdict(set)
    for pad in project.pad_nets:
        if pad.net_name or (pad.component_id and pad.pad_num):
            elem_set = seen_comp_pad_elems[(pad.component_id, pad.pad_num)]
            if not pad.pad_elem_id or pad.pad_elem_id in elem_set:
                raise ValueError(f"PCB 焊盘实体标识缺失或重复 {pad.designator or pad.component_id}-{pad.pad_num}")
            elem_set.add(pad.pad_elem_id)
        if not pad.net_name:
            continue
        if not pad.designator or not pad.pad_num:
            raise ValueError("联网焊盘缺少位号或脚号")
        if not pad.pad_elem_id:
            raise ValueError(f"联网焊盘缺少实体标识 {pad.designator}-{pad.pad_num}")
        key = f"{pad.designator}-{pad.pad_num}"
        owner = (pad.component_id, pad.designator, pad.pad_num)
        if owners.setdefault(key, owner) != owner:
            raise ValueError(f"联网焊盘位号不唯一 {key}")
        connected_pad_elems[key].add(pad.pad_elem_id)
        physical += 1
        assignments[key].add(pad.net_name)

    # 同号多焊盘重复行数严格校验：仅允许 1:m（原理图单合并脚对多焊盘）或 m:m（一一对应实体焊盘）
    for pin, k in sch_counts.items():
        if k > 1:
            m = len(connected_pad_elems.get(pin, set()))
            if k != m:
                raise ValueError(
                    f"网表重复引脚行数与 PCB 独立实体焊盘数不符 {pin[:80]} (网表 {k} 行, PCB {m} 个)"
                )

    examples = []
    matched = 0
    keys = sch.keys() | assignments.keys()
    for key in sorted(keys):
        actual = assignments.get(key, set())
        if key in sch and actual == {sch[key]}:
            matched += 1
        elif len(examples) < 12:
            examples.append(dict(pin=key, schematic=sch.get(key), pcb=sorted(actual)))
    pcb_parts = {c.designator for c in project.pcb_components if c.designator}
    return dict(pins_match=matched == len(keys), schematic_parts=len(parts),
                pcb_only_refs=sorted(pcb_parts - parts), schematic_only_refs=sorted(parts - pcb_parts),
                schematic_nets=len(set(sch.values())), schematic_pins=len(sch),
                pcb_pads=physical, pcb_pins=len(assignments), matched=matched,
                mismatches=len(keys) - matched, examples=examples,
                **_compare_groups(sch, assignments))
