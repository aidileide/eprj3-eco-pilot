from pathlib import Path
from types import SimpleNamespace

import pytest

from eprj3_eco_pilot.agents.auditor_agent import _resistor_readback
from eprj3_eco_pilot.discovery import discover_dividers
from eprj3_eco_pilot.mcp_server import _call_tool
from eprj3_eco_pilot.models import PadNetRef
from eprj3_eco_pilot.parser import load_project

BOARD = Path(__file__).resolve().parents[1] / "eval" / "LoadTap-verified"


def test_discover_without_an_input_voltage_or_target():
    p = load_project(BOARD)
    before = p.model_dump()
    result = discover_dividers(p)
    assert result == _call_tool("discover_dividers", {"project_dir": str(BOARD)})
    assert result["counts"] == {"choose_load": 1}
    row = result["rows"][0]
    assert row["load_choices"] == ["R26", "R45"]
    assert row["ohms"]["R81"] == 9100 and row["next_tool"] == "plan_divider_dc"
    assert "decision" not in row and p.model_dump() == before
    with pytest.raises(ValueError):
        _call_tool("discover_dividers", {"project_dir": str(BOARD), "load_ref": "R45"})


def test_only_two_legs_on_renamed_net():
    p = load_project(BOARD)
    p.pad_nets = [pad for pad in p.pad_nets if pad.designator != "R45"]
    p.schematic_nets.append("SENSE_X")
    for pad in p.pad_nets:
        if pad.net_name == "MON_OUT":
            pad.net_name = "SENSE_X"
    for c in p.sch_components:
        if c.pin_labels.get("2") == "MON_OUT":
            c.pin_labels["2"] = "SENSE_X"
    row = discover_dividers(p)["rows"][0]
    assert (row["tap"], row["status"], row["load_choices"]) == ("SENSE_X", "candidate", [])


@pytest.mark.parametrize("fault", ["extra", "stale", "unknown", "dnp", "unnumbered", "input"])
def test_discovery_blocks_unsupported_topology(fault):
    p = load_project(BOARD)
    leg = next(c for c in p.sch_components if c.designator == "R81")
    if fault in {"extra", "unnumbered"}:
        p.pad_nets.append(PadNetRef(component_id="other", designator="U21" if fault == "extra" else None,
                                    net_name="MON_OUT", pad_num="1", pad_elem_id="e1"))
    if fault == "stale":
        next(c for c in p.pcb_components if c.designator == "R81").pcb_value = "1k"
    if fault == "unknown":
        leg.pin_labels = {}
    if fault == "dnp":
        leg.not_fitted = True
    if fault == "input":
        next(pad for pad in p.pad_nets if pad.designator == "R81" and pad.pad_num == "1").net_name = "GPIO3"
    row = discover_dividers(p)["rows"][0]
    assert row["status"] == "review" and row["reasons"]
    assert row["next_tool"] == "inspect_net_topology"
    assert not row["load_choices"]


@pytest.mark.parametrize("fault", ["sch_name", "pcb_name", "dnp"])
def test_readback_checks_names_even_with_exact_value(fault):
    p = load_project(BOARD)
    leg = next(c for c in p.sch_components if c.designator == "R81")
    action = SimpleNamespace(action_type="update_sch_attrs", designator="R81", updates={"Value": "9.1k"})
    plan = SimpleNamespace(actions=[action])
    assert _resistor_readback(p, plan)[0].passed
    if fault == "sch_name":
        leg.name = "12k"
    elif fault == "pcb_name":
        next(c for c in p.pcb_components if c.designator == "R81").pcb_name = "12k"
    else:
        leg.not_fitted = True
    assert not _resistor_readback(p, plan)[0].passed
