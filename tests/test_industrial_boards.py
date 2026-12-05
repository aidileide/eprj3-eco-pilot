"""真实工业级工程（40 器件 555 呼吸灯板 & 294 器件 4 层矩阵板）解析与供应链审计测试。"""

from __future__ import annotations

from pathlib import Path

from eprj3_eco_pilot.graph import (
    audit_bom_and_supply_chain,
    compute_impact_subgraph,
    suggest_constraint_locks,
)
from eprj3_eco_pilot.parser import load_project

REPO_ROOT = Path(__file__).resolve().parents[1]
BREATH555_DIR = REPO_ROOT / "examples" / "case1-breath555-charge-eco" / "baseline"
FOUR_LAYER_DIR = REPO_ROOT / "examples" / "case3-4layer-294part-audit" / "board"


def test_parse_breath555_40_part_industrial_board() -> None:
    """验证 40 器件 BREATH-555 工程解析、元数据展开、BAT_N 隔离与 BOM 审计。"""
    project = load_project(BREATH555_DIR)
    sch_real = [c for c in project.sch_components if not c.is_power_or_port and c.designator]

    assert len(sch_real) == 40
    assert len(project.pcb_components) == 40
    assert len(project.nets) == 29
    assert len(project.pcb_tracks) == 299
    assert len(project.pcb_vias) == 16
    assert len(project.board_outlines) == 1

    r3 = next(c for c in sch_real if c.designator == "R3")
    assert r3.value == "3kΩ"
    assert r3.lcsc_part == "C4211"
    assert r3.jlcpcb_part_class == "Basic Part"

    # BAT_N 与系统 GND 焊盘严格不相交
    bat_n = {(p.designator, p.pad_num) for p in project.pad_nets if p.net_name == "BAT_N"}
    gnd = {(p.designator, p.pad_num) for p in project.pad_nets if p.net_name == "GND"}
    assert len(bat_n) >= 4
    assert not (bat_n & gnd)

    bom = audit_bom_and_supply_chain(project)
    assert bom.total_parts == 40
    assert bom.unique_parts == 20
    assert bom.basic_part_refs == 32
    assert bom.extended_part_refs == 8
    assert bom.unlinked_part_refs == 0
    assert bom.estimated_extended_fee_rmb == 160.0

    impact = compute_impact_subgraph(project, ["R3"], hops=1, ignore_power_nets=True)
    assert impact.affected_designators == ["R3", "U1"]
    lock = suggest_constraint_locks(project, impact, lock_untouched=True)
    assert len(lock.locked_designators) == 38


def test_parse_4layer_294_part_crlf_industrial_board() -> None:
    """验证 CRLF 编码的大型 294 器件 4 层矩阵胸牌解析与高频扩展库降本建议。"""
    project = load_project(FOUR_LAYER_DIR)
    sch_real = [c for c in project.sch_components if not c.is_power_or_port and c.designator]

    assert len(sch_real) == 294
    assert len(project.pcb_components) == 301
    assert len(project.nets) == 74
    assert len(project.pcb_tracks) == 2475
    assert len(project.pcb_vias) == 2900
    assert len(project.board_outlines) == 1

    bom = audit_bom_and_supply_chain(project)
    assert bom.total_parts == 294
    assert bom.unique_parts == 18
    assert bom.basic_part_refs == 30
    assert bom.extended_part_refs == 264
    assert any("256" in s and "C130719" in s for s in bom.suggestions)

    impact = compute_impact_subgraph(project, ["R1"], hops=1, ignore_power_nets=True)
    assert impact.affected_designators == ["J1", "R1"]
    assert set(impact.ignored_global_nets) >= {"3V3", "5V", "GND", "VBUS"}
    lock = suggest_constraint_locks(project, impact, lock_untouched=True)
    assert len(lock.locked_designators) == 300
