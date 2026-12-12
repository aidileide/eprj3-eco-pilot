from types import SimpleNamespace as Record
import pytest
from eprj3_eco_pilot.divider import divider, parse_goal, Goal

def board():
    return Record(
        pad_nets=[Record(designator=d, net_name=n) for d, nets in
                  {"R198": ["OUT", "VDD"], "R9": ["GND", "OUT"], "TP1": ["OUT"]}.items() for n in nets],
        sch_components=[Record(designator=d, value="4k7", is_power_or_port=False,
                               lcsc_part=None, manufacturer_part=None) for d in ("R9", "R198")],
    )

def test_resistor_tolerance_is_distinct_from_nominal_error():
    from eprj3_eco_pilot.divider import tolerance_window
    goal = Goal(5, "OUT", 1.67, 1)
    both = tolerance_window(goal, 20000, 10000)
    assert both["min_v"] == pytest.approx(1.64451827)
    assert both["max_v"] == pytest.approx(1.68896321)
    assert not both["meets_target"]
    one = tolerance_window(goal, 20000, 10000, .1, 1)
    assert one["min_v"] == pytest.approx(1.65441176)
    assert one["max_v"] == pytest.approx(1.67885638)
    assert one["meets_target"]
    with pytest.raises(ValueError):
        tolerance_window(goal, 20000, 10000, -1, 1)


def test_different_names_and_voltage():
    goal = parse_goal("输入 3.3 V，输出 OUT 空载目标 2.245 V ±1%，只允许修改一个电阻。")
    p = board()
    result = divider(p, goal)
    assert result["output_v"] == pytest.approx(1.65)
    assert result["candidate"]["designator"] == "R9"
    assert result["candidate"]["value"] == "10k"
    assert result["candidate"]["tolerance_example"]["meets_target"]
    p.sch_components[0].value = "10k"
    actual = divider(p, goal)
    assert actual["meets_target"] and "candidate" not in actual
    assert actual["output_v"] == pytest.approx(3.3 * 10 / 14.7)
    assert not parse_goal("只读。输入3.3V，输出 OUT 空载为 1.2V ±1%，只允许修改一个电阻")

@pytest.mark.parametrize("problem", ["load", "linked", "bad", "extra", "voltage", "tight", "unknown"])
def test_reject_unverified_changes(problem):
    p = board()
    goal = Goal(3.3, "OUT", 2.25, .0001 if problem == "tight" else 1)
    if problem == "load":
        p.pad_nets.append(Record(designator="U2", net_name="OUT"))
    elif problem == "linked":
        for c in p.sch_components:
            c.lcsc_part = "C123"
    elif problem == "bad":
        p.sch_components[1].value = "0R"
    elif problem == "extra":
        p.pad_nets.append(Record(designator="R9", net_name="GND"))
    elif problem == "voltage":
        p.pad_nets[1].net_name = "VIN_5V"
    elif problem == "unknown":
        p.pad_nets[1].net_name = "OTHER"
    with pytest.raises(ValueError):
        divider(p, goal)


def test_studio_3d_local_assets_and_rejected_goal(tmp_path):
    from fastapi.testclient import TestClient
    from eprj3_eco_pilot.web.server import create_app
    client = TestClient(create_app(work_root=tmp_path))
    assert 'id="view-3d"' in client.get("/").text
    for name in ("board3d.js", "three.module.min.js"):
        response = client.get("/studio/" + name)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/javascript")
    assert client.get("/studio/server.py").status_code == 404
    target = "输入 5 V，输出 UNKNOWN 空载需要 1.67 V ±1%，只允许修改一个电阻。"
    response = client.post("/api/project/divider", json={
        "case_id": "case0-tapeout-rescue-autoheal", "instruction": target,
    })
    assert response.status_code == 400 and "网络" in response.json()["detail"]


def test_unlinked_does_not_imply_basic():
    from pathlib import Path
    from eprj3_eco_pilot.parser import load_project
    from eprj3_eco_pilot.signoff import run_hardware_signoff
    p = load_project(Path(__file__).resolve().parents[1] / "examples" / "case1-blink-baseline")
    check = next(f for f in run_hardware_signoff(p).findings if f.rule_id == "SIGNOFF-10")
    assert "100%" not in check.title
    assert "未关联" in check.detail
