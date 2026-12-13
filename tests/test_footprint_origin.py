from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from eprj3_eco_pilot.graph import compare_designators
from eprj3_eco_pilot.mcp_server import _call_tool
from eprj3_eco_pilot.models import PcbComponent, ProjectModel, SchComponent
from eprj3_eco_pilot.web.pcb_geometry import _extract_footprint_dict
from eprj3_eco_pilot.web.server import create_app


def rec(kind, **body):
    return SimpleNamespace(type=kind, body=body, body_is_empty=False)


def test_local_geometry_translates_all_layers_and_preserves_source():
    records = [
        rec("PAD", centerX=103, centerY=-46, num="1", defaultPad=dict(width=2, height=2)),
        rec("PAD", num="2", defaultPad=dict(padType="POLYGON", path=[104, -50, 106, -48, 104, -48])),
        rec("POLY", layerId=3, path=[100, -50, 101, -49]),
        rec("POLY", layerId=3, path=["CIRCLE", 100, -50, 1]),
        rec("FILL", layerId=48, path=[100, -50, 101, -49]),
        rec("FILL", layerId=50, path=[100, -50, 102, -48]),
        rec("FILL", layerId=49, path=["CIRCLE", 101, -48, 1]),
        rec("FILL", layerId=12, path=["CIRCLE", 102, -47, 2]),
        rec("CANVAS", originX=100, originY=-50),
    ]
    original = deepcopy(records)
    fp = _extract_footprint_dict(SimpleNamespace(records=records))
    assert fp["origin"] == [100, -50]
    assert [(p["cx"], p["cy"]) for p in fp["pads"]] == [(3, 4), (5, 1)]
    assert fp["pads"][1]["poly"][0] == [4, 0]
    assert fp["bbox"] == [0, 0, 6, 5]
    assert fp["silk_lines"][0]["pts"] == fp["bodies"][0] == [[0, 0], [1, 1]]
    assert fp["silk_circles"][0]["cx"] == fp["silk_circles"][0]["cy"] == 0
    assert fp["pins"][0][1] == [2, 2]
    assert fp["pin1_dots"] == [[1, 2, 1]]
    assert fp["npth"] == [[2, 3, 2]]
    assert records == original


@pytest.mark.parametrize("canvas", [[], [rec("CANVAS", originX=0, originY=0)]])
def test_zero_origin_preserves_board_local_values(canvas):
    doc = SimpleNamespace(records=[*canvas, rec("PAD", centerX=-3.25, centerY=2.75)])
    pad, = _extract_footprint_dict(doc)["pads"]
    assert (pad["cx"], pad["cy"]) == (-3.25, 2.75)


@pytest.mark.parametrize("ox,oy", [(0.004, -0.004), (76.7717, 127.9527), (-99.303, 567.304)])
def test_paths_translate_before_rounding_and_arc_interpolation(ox, oy):
    def geometry(x, y):
        polygon = [x + 1.004, y + 2, "L", x + 5.004, y + 7, x + 1.004, y + 7]
        records = [
            rec("CANVAS", originX=x, originY=y),
            rec("PAD", num="1", defaultPad=dict(padType="POLYGON", path=polygon)),
            rec("POLY", layerId=3, path=[
                [x + 1.004, y + 2, "ARC", 90, x + 7, y + 1.004, "ARC", -60, x + 8, y - 2],
                ["CIRCLE", x + 1.004, y - 1.004, 2.123],
                ["R", x + 1.004, y + 2, 6, 3, 30],
            ]),
            rec("FILL", layerId=48, path=polygon),
        ]
        original = deepcopy(records)
        result = _extract_footprint_dict(SimpleNamespace(records=records))
        assert records == original
        result.pop("origin")
        return result

    expected = geometry(0, 0)
    assert expected["pads"][0]["poly"] == [[1, 2], [5, 7], [1, 7]]
    assert len(expected["silk_lines"][0]["pts"]) > 3
    assert geometry(ox, oy) == expected


def test_counts_are_not_a_substitute_for_reference_matching():
    project = ProjectModel(root_dir=Path("."), name="test",
        sch_components=[SchComponent(record_id=str(i), designator=d, is_power_or_port=d == "GND",
                                     value="0 0402 /ni " if d == "R1" else None)
                        for i, d in enumerate(["U1", "U1", "R1", "U?", "C1", "GND"])],
        pcb_components=[PcbComponent(record_id=str(i), designator=d, designator_is_fallback=i == 3)
                        for i, d in enumerate(["U1", "U1", "R2", "R1"])])
    assert compare_designators(project) == dict(schematic_refs=4, pcb_records=4, matched_refs=1,
        schematic_only=["C1", "R1", "U?"], schematic_only_ni=["R1"], pcb_only=["R2"], pcb_duplicates={"U1": 2},
        pcb_unnamed=1, unresolved_refs=["U?"])


def test_mcp_and_studio_show_identical_reference_counts():
    folder = Path(__file__).resolve().parents[1] / "eval" / "LoadTap-verified"
    params = {"project_dir": str(folder)}
    result = _call_tool("inspect_eprj3_bom_cost", params)
    with TestClient(create_app()) as client:
        ov = client.get("/api/project/overview", params=params).json()
    assert result["designator_check"] == ov["designator_check"]
    assert ov["designator_check"]["matched_refs"] == ov["pcb_parts_count"] == ov["sch_parts_count"] == 5
