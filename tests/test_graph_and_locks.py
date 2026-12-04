"""测试拓扑连通图、全局电源网隔离、最小影响子图与物理约束锁。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from eprj3_eco_pilot.graph import compute_impact_subgraph, verify_constraint_locks
from eprj3_eco_pilot.models import ConstraintLock, PadNetRef, PcbComponent
from eprj3_eco_pilot.parser import load_project

BASELINE_DIR = Path(__file__).resolve().parents[1] / "examples" / "case1-blink-baseline"


def test_impact_subgraph_hops_0_and_1() -> None:
    """验证 hops=0 仅锁定自身属性，hops=1 精准覆盖信号直连邻居并隔离 GND。"""
    proj = load_project(BASELINE_DIR)

    hop0 = compute_impact_subgraph(proj, ["R1"], hops=0, ignore_power_nets=True)
    assert hop0.affected_designators == ["R1"]
    assert hop0.untouched_designators == ["D1", "J1"]
    assert hop0.boundary_nets == ["CTRL", "LED_A"]
    assert hop0.ignored_global_nets == ["GND"]

    hop1 = compute_impact_subgraph(proj, ["R1"], hops=1, ignore_power_nets=True)
    assert hop1.affected_designators == ["D1", "J1", "R1"]
    assert hop1.affected_signal_nets == ["CTRL", "LED_A"]
    assert hop1.untouched_designators == []


def test_impact_isolates_unrelated_component_sharing_only_gnd() -> None:
    """新增仅通过 GND 与电路共地的器件 U2 时，修改 R1 不应波及 U2。"""
    proj = load_project(BASELINE_DIR)
    proj.pcb_components.append(PcbComponent(record_id="u2_id", designator="U2", x=400, y=200))
    proj.nets = sorted(set(proj.nets) | {"SENSOR_SCL"})
    proj.pad_nets.extend(
        [
            PadNetRef(component_id="u2_id", designator="U2", pad_num="1", pad_elem_id="p1", net_name="GND"),
            PadNetRef(component_id="u2_id", designator="U2", pad_num="2", pad_elem_id="p2", net_name="SENSOR_SCL"),
        ]
    )

    isolated = compute_impact_subgraph(proj, ["R1"], hops=2, ignore_power_nets=True)
    assert "U2" in isolated.untouched_designators
    assert "U2" not in isolated.affected_designators

    # 若显式关闭电源屏蔽，则会经由 GND 扩散到 U2
    coupled = compute_impact_subgraph(proj, ["R1"], hops=2, ignore_power_nets=False)
    assert "U2" in coupled.affected_designators


def test_constraint_lock_detects_pcb_position_drift(tmp_path: Path) -> None:
    """验证锁定器件未移动时零违例；移动坐标后准确报出位移违例。"""
    before = load_project(BASELINE_DIR)
    clean_lock = ConstraintLock(lock_board_outline=True, locked_designators=["J1", "D1"])
    assert verify_constraint_locks(before, before, clean_lock) == []

    # 拷贝副本并在 PCB1.epcb2 中故意移动 J1 的 X 坐标 +25 mil
    mutated_dir = tmp_path / "mutated"
    shutil.copytree(BASELINE_DIR, mutated_dir)
    epcb = mutated_dir / "pcb" / "PCB1.epcb2"
    lines = epcb.read_text(encoding="utf-8").splitlines()
    j1_rec_id = next(c.record_id for c in before.pcb_components if c.designator == "J1")

    updated_lines: list[str] = []
    for line in lines:
        head_s, rest = line.split("||", 1)
        head = json.loads(head_s)
        if head.get("type") == "COMPONENT" and head.get("id") == j1_rec_id:
            body_s = rest[:-1] if rest.endswith("|") else rest
            body = json.loads(body_s)
            body["x"] = float(body["x"]) + 25.0
            line = head_s + "||" + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "|"
        updated_lines.append(line)
    epcb.write_bytes(("\n".join(updated_lines) + "\n").encode("utf-8"))

    after = load_project(mutated_dir)
    violations = verify_constraint_locks(before, after, clean_lock)
    assert len(violations) == 1
    assert violations[0].kind == "position_moved"
    assert violations[0].target == "J1"
    assert violations[0].delta_mil == 25.0
