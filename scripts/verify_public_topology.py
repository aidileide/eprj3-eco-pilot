"""在指定版本的 easyeda-viewer/samples 上复验。输入只读，输出 JSON，不下载也不调用模型。"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from eprj3_eco_pilot.mcp_server import handle_jsonrpc_message
from eprj3_eco_pilot.graph import compare_designators
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.pcb_dfm import _extract_world_smd_and_th_pads, extract_board_bounds
from eprj3_eco_pilot.signoff import run_hardware_signoff

# 对照值逐项取自原始 PCB 的 PAD_NET 与 Designator 记录，不从待测扫描器生成。
COMMON = {"FAN1_TACH": "R789.1 R790.2 SU3.1"}
CASES = {
    "H610-eprj3": (
        "176aa4d6f7b84aac623b2735dcd61404f0028f4986656bde767536b030eb47c8",
        14, "$21N1134", ["Y1"],
        {**COMMON, "$21N1134": "CPUFAN1.3 R788.2 R790.1", "FAN2_TACH": "R827.2 R831.1 SU3.3",
         "DIMMA_VREF_CA": "C67.1 DIMMA1.146 DIMMB1.146 R23.2 R24.1 R25.1",
         "$30N1136": "PC11.2 PU3.7 R521.2 R832.1", "$24N3471": "R580.2 R588.1"},
    ),
    "X86-PC-eprj3": (
        "9abe04a1c69404883698c2c743ec58fa5d64f05d12e667b0e1381b68d831c101",
        19, "$R788_2", ["Y1", "YY1"],
        {**COMMON, "$R788_2": "CPU_FAN.3 R788.2 R790.1", "DTR2#": "R337.2 R338.1",
         "DIMMA_VREF_CA": "C67.1 DIMMA1.146 DIMMB1.146 R23.1 R24.1 R25.2",
         "$PC11_1": "PC11.1 PU3.7 R520.1 R521.2", "$R580_1": "R580.1 R588.2"},
    ),
}


def call(folder: Path, name: str, **arguments) -> dict:
    result = handle_jsonrpc_message(dict(jsonrpc="2.0", id=1, method="tools/call",
        params=dict(name=name, arguments=dict(project_dir=str(folder), **arguments))))
    if not result or "error" in result or result["result"].get("isError"):
        raise ValueError(f"{folder.name} 调用 {name} 失败")
    return json.loads(result["result"]["content"][0]["text"])


def verify_placement(project, name):
    check = compare_designators(project)
    actual = (check["schematic_refs"], check["pcb_records"], len(check["schematic_only_ni"]))
    x86 = name == "X86-PC-eprj3"
    expected = (1098, 1066, 31) if x86 else (1060, 1060, 0)
    if actual != expected or check["matched_refs"] != expected[1]:
        raise ValueError(f"{name} 位号对照有变动 {actual}")
    result = dict(schematic_refs=actual[0], pcb_records=actual[1], matched_refs=check["matched_refs"],
                  schematic_only=check["schematic_only"], ni_count=actual[2])
    if not x86:
        return result
    bounds = extract_board_bounds(project)
    pads = [p for p in _extract_world_smd_and_th_pads(project) if p["designator"] == "PCIEX1_1"]
    if len(pads) != 38 or not all(
        bounds["x_min"] <= p["wx"] <= bounds["x_max"] and bounds["y_min"] <= p["wy"] <= bounds["y_max"]
        for p in pads
    ):
        raise ValueError("PCIEX1_1 焊盘记录缺失或中心超出板框外包络")
    # 校验与同网走线端点重合的已知锚点。其他焊盘可能接覆铜或从焊盘边缘引出。
    anchors = {"A10", "A11", "A13", "A14", "A16", "A17", "B11", "B14", "B15", "B17", "B6", "B8"}
    endpoints = {}
    for t in project.pcb_tracks:
        endpoints.setdefault(t.net_name, []).extend([(t.start_x, t.start_y), (t.end_x, t.end_y)])
    matched = {p["pad_num"] for p in pads if p["pad_num"] in anchors and any(
        (x - p["wx"]) ** 2 + (y - p["wy"]) ** 2 <= 0.1 ** 2
        for x, y in endpoints.get(p["net_name"], []))}
    if matched != anchors:
        raise ValueError(f"PCIEX1_1 焊盘与同网走线不符 {sorted(anchors - matched)}")
    result.update(slot_pad_records=len(pads), matched_anchor_pads=sorted(matched))
    return result


def verify(folder: Path) -> dict:
    checksum, total, far, expected_clocks, expected = CASES[folder.name]
    pcb = folder / "pcb" / "PCB.epcb2"
    if hashlib.sha256(pcb.read_bytes()).hexdigest() != checksum:
        raise ValueError(f"{folder.name} PCB 版本不同，无法使用本组对照值")
    scan = call(folder, "discover_dividers")
    rows = {row["tap"]: row for row in scan["rows"]}
    if scan["counts"] != {"review": total} or len(rows) != total:
        raise ValueError(f"{folder.name} 候选数量或复核状态改变")
    fan = rows["FAN1_TACH"]
    if fan["inspect_nets"] != ["FAN1_TACH", far] or fan["next_tool"] != "inspect_net_topology":
        raise ValueError("未正确追到 R790 另一端")
    topology = call(folder, fan["next_tool"], nets=fan["inspect_nets"])
    refs = sorted(c["designator"] for c in topology["components"])
    if set(topology["nets"]) != set(fan["inspect_nets"]) or topology["omitted_components"]:
        raise ValueError("网络筛选错误或返回不完整")
    for net, value in expected.items():
        if net == far:
            group, = fan["trace"]["adjacent"]
            if group["via"] != ["R790"]:
                raise ValueError(f"{net} 电阻路径错误")
        else:
            group = rows[net]["trace"]["direct"]
        actual = sorted(f"{p['ref']}.{p['pad']}" for p in group["pins"])
        if group["net"] != net or group["omitted"] or actual != sorted(value.split()):
            raise ValueError(f"{net} 焊盘不符")
        if net in topology["nets"] and sorted(topology["nets"][net]) != actual:
            raise ValueError(f"{net} 工具结果不一致")
    want = {pin.split('.')[0] for net in fan["inspect_nets"] for pin in expected[net].split()}
    if set(refs) != want:
        raise ValueError(f"筛选器件不一致 {refs}")
    project = load_project(folder)
    clock, = [f for f in run_hardware_signoff(project).findings if f.rule_id == "SIGNOFF-08"]
    if any(ref + "（" not in clock.detail for ref in expected_clocks) or any(
            token in clock.detail for token in ("YC", "YR")):
        raise ValueError("晶振候选与标注不一致")
    return dict(project=folder.name, pcb_sha256=checksum, review=total, networks_checked=len(expected),
                placement=verify_placement(project, folder.name),
                pads_checked=sum(len(v.split()) for v in expected.values()), fan_nets=fan["inspect_nets"],
                fan_components=refs, clock_check=clock.detail, clock_result=clock.severity)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path)
    root = parser.parse_args().samples
    print(json.dumps([verify(root / name) for name in CASES], indent=2, ensure_ascii=False))
