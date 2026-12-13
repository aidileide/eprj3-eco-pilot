"""将嘉立创 Protel2 原理图网表与 PCB 的 PAD_NET 逐脚核对。"""

from __future__ import annotations

from collections import defaultdict

from .models import ProjectModel


def _read_protel2(text: str) -> tuple[set[str], dict[str, str]]:
    lines = iter(line.strip() for line in text.lstrip("\ufeff").splitlines())
    if next(lines, None) != "PROTEL NETLIST 2.0":
        raise ValueError("缺少 Protel2 网表头")
    parts: set[str] = set()
    nets: set[str] = set()
    pins: dict[str, str] = {}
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
            if (pin in pins or pin.endswith("-") or "\ufffd" in pin
                    or pin.rpartition("-")[0] not in parts):
                raise ValueError(f"网表引脚重复或无法归属器件 {pin[:80]}")
            pins[pin] = net
            count += 1
        else:
            raise ValueError("网络块被截断")
        if not count:
            raise ValueError("网表含空网络块")
    if not pins:
        raise ValueError("网表没有可比对的联网引脚")
    return parts, pins


def compare_protel_pins(project: ProjectModel, text: str) -> dict:
    """相同器件的同号同网焊盘算一个电气引脚。只比对有网络的端点，不推断实际布线。"""
    if len(project.pcb_files) != 1:
        raise ValueError("需要唯一 PCB，不能合并不同板的引脚")
    parts, sch = _read_protel2(text)
    physical = 0
    assignments: dict[str, set[str]] = defaultdict(set)
    owners: dict[str, tuple[str, str, str]] = {}
    for pad in project.pad_nets:
        if not pad.net_name:
            continue
        if not pad.designator or not pad.pad_num:
            raise ValueError("联网焊盘缺少位号或脚号")
        key = f"{pad.designator}-{pad.pad_num}"
        owner = (pad.component_id, pad.designator, pad.pad_num)
        if owners.setdefault(key, owner) != owner:
            raise ValueError(f"联网焊盘位号不唯一 {key}")
        physical += 1
        assignments[key].add(pad.net_name)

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
                mismatches=len(keys) - matched, examples=examples)
