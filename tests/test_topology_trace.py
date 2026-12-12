from pathlib import Path

import pytest

from eprj3_eco_pilot import mcp_server
from eprj3_eco_pilot.discovery import discover_dividers
from eprj3_eco_pilot.models import PadNetRef
from eprj3_eco_pilot.parser import load_project

BOARD = Path(__file__).resolve().parents[1] / "eval" / "LoadTap-verified"


def inspect(**filters):
    return mcp_server._call_tool("inspect_net_topology", {"project_dir": str(BOARD), **filters})


def pad(ref, pin, net):
    return PadNetRef(component_id=ref or "unassigned", designator=ref, net_name=net,
                     pad_num=str(pin), pad_elem_id="e" + str(pin))


def test_net_filter_only_returns_connected_components_and_pads():
    result = inspect(nets=["mon_out"])
    assert {c["designator"] for c in result["components"]} == {"J23", "R26", "R45", "R81"}
    assert all(p["net"] == "MON_OUT" for c in result["components"] for p in c["pads"])
    assert set(result["nets"]) == {"MON_OUT"}
    assert result["omitted_components"] == 0


def test_designator_filter_only_returns_connected_networks():
    result = inspect(designators="r81")
    assert [c["designator"] for c in result["components"]] == ["R81"]
    assert set(result["nets"]) == {"MON_OUT", "VIN_5V"}
    assert set(inspect(nets="GND", designators="R81")["nets"]) == {"GND"}


@pytest.mark.parametrize("filters", [{"nets": ["NOT_CONNECTED"]}, {"designators": ["U999"]}])
def test_no_fallback_on_miss(filters):
    result = inspect(**filters)
    assert not result["components"] and not result["nets"]


def test_inspection_preserves_unlabelled_pads_and_reports_caps(monkeypatch):
    proj = load_project(BOARD)
    proj.pad_nets += [pad(None, 8, "TEST"), pad("U79", 1, "TEST")]
    for i in range(45):
        ref = f"Q{i:02d}"
        part = next(c for c in proj.sch_components if c.designator == "R81")
        proj.sch_components.append(part.model_copy(update={"designator": ref}))
        proj.pad_nets.append(pad(ref, 1, "TEST"))
    monkeypatch.setattr(mcp_server, "load_project", lambda _: proj)
    result = inspect(nets="TEST")
    assert result["unnamed_pads"] == {"TEST": 1} and "?.8" in result["nets"]["TEST"]
    assert result["missing_schematic_refs"] == ["U79"]
    assert len(result["components"]) == 40 and result["omitted_components"] == 5
    assert len(result["nets"]["TEST"]) == 47
    assert inspect(nets="VIN_5V")["components"][1]["designator"] == "R81"


def test_one_hop_keeps_unmodelled_pins_separate_and_stops_at_rails():
    proj = load_project(BOARD)
    proj.pad_nets.append(pad("U31", 14, "MON_OUT"))
    row = discover_dividers(proj)["rows"][0]
    assert row["inspect_nets"] == ["MON_OUT"]
    assert row["trace"]["adjacent"] == []
    next(p for p in proj.pad_nets if p.designator == "R81" and p.pad_num == "1").net_name = "EXT"
    proj.pad_nets += [pad("J9", 3, "EXT"), pad("J9", 4, "OTHER")]
    row = discover_dividers(proj)["rows"][0]
    assert row["inspect_nets"] == ["MON_OUT", "EXT"]
    assert row["status"] == "review"
    assert dict(ref="U31", pad="14", leg=False) in row["trace"]["direct"]["pins"]
    other, = row["trace"]["adjacent"]
    assert other["via"] == ["R81"]
    assert other["pins"] == [dict(ref="J9", pad="3", leg=False), dict(ref="R81", pad="1", leg=True)]


def test_preview_is_bounded_deterministic_and_not_a_recommendation():
    proj = load_project(BOARD)
    proj.pad_nets.extend(pad(f"U{i}", 2, "MON_OUT") for i in range(20))
    row = discover_dividers(proj)["rows"][0]
    direct = row["trace"]["direct"]
    assert len(direct["pins"]) == 12 and direct["omitted"] == 12
    assert direct["total"] == 24
    proj.pad_nets.reverse()
    assert discover_dividers(proj)["rows"][0]["trace"] == row["trace"]
    assert row["next_tool"] == "inspect_net_topology" and not row["load_choices"]
