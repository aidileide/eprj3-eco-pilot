"""测试 `.eprj3` 容器文件与工程解析及无损回写能力。"""

from __future__ import annotations

from pathlib import Path

from eprj3_eco_pilot.parser import (
    load_project,
    parse_container_file,
    parse_record_line,
    serialize_container_documents,
)

BASELINE_DIR = Path(__file__).resolve().parents[1] / "examples" / "case1-blink-baseline"


def test_parse_baseline_project() -> None:
    """校验基准工程能够准确提取器件、电源标识、网络、板框与铜皮走线/过孔。"""
    proj = load_project(BASELINE_DIR)

    assert proj.name == "blink"
    assert len(proj.sch_files) == 1
    assert len(proj.pcb_files) == 1

    regular_sch = [c for c in proj.sch_components if not c.is_power_or_port]
    power_sch = [c for c in proj.sch_components if c.is_power_or_port]
    assert sorted(c.designator for c in regular_sch if c.designator) == ["D1", "J1", "R1"]
    assert len(power_sch) == 2
    assert all(c.global_net_name == "GND" for c in power_sch)

    assert sorted(c.designator for c in proj.pcb_components) == ["D1", "J1", "R1"]
    assert proj.nets == ["CTRL", "GND", "LED_A"]
    assert len(proj.pad_nets) == 6
    assert len(proj.board_outlines) == 1
    assert proj.board_outlines[0].path == ["R", 0, 300, 440, 300, 0, 0]
    assert len(proj.pcb_tracks) == 9
    assert len(proj.pcb_vias) == 2


def test_container_roundtrip_byte_exact() -> None:
    """未做变更时，容器文件解析后再序列化应与原文件字节完全一致。"""
    for container in (
        BASELINE_DIR / "sch" / "Schematic1" / "P1.esch2",
        BASELINE_DIR / "pcb" / "PCB1.epcb2",
    ):
        original = container.read_bytes().decode("utf-8")
        docs = parse_container_file(container)
        rebuilt = serialize_container_documents(docs)
        assert rebuilt == original, f"Round-trip 出现字节差异: {container.name}"


def test_parse_record_with_embedded_double_pipe() -> None:
    """载荷字符串内部包含 `||` 时不应导致行切分错乱。"""
    line = '{"type":"TEXT","ticket":10,"id":"abc"}||{"value":"A||B||C"}|'
    rec = parse_record_line(line)
    assert rec.type == "TEXT"
    assert rec.body["value"] == "A||B||C"
    assert rec.has_trailing_pipe is True
