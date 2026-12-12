import json

import pytest

from eprj3_eco_pilot.divider import Goal, divider
from eprj3_eco_pilot.models import PadNetRef, PcbComponent, ProjectModel


def example(tmp_path, *, label="TAP", adjacent="TAP", dnp="no", uid="a"):
    page = tmp_path / "sheet.esch2"
    rows = []

    def add(kind, ident, **body):
        head = {"type": kind, "id": ident, "ticket": len(rows) + 1}
        rows.append(json.dumps(head) + "||" + json.dumps(body) + "|\n")

    add("DOCHEAD", "page", docType="SCH_PAGE")
    for d in ("R21", "R72"):
        add("COMPONENT", d, attrs={})
        for key, val in (("Designator", d), ("Name", "10k"), ("Value", "10k")):
            add("ATTR", d+key, parentId=d, key=key, value=val)
    add("ATTR", "uid", parentId="R21", key="Unique ID", value=uid)
    add("ATTR", "fit", parentId="R21", key="DNP", value=dnp)
    for i, net in enumerate([label, adjacent]):
        add("WIRE", f"w{i}")
        add("ATTR", f"n{i}", parentId=f"w{i}", key="NET", value=net)
        add("LINE", f"l{i}", lineGroup=f"w{i}", startX=i, startY=0, endX=i + 1, endY=0)
    page.write_text("".join(rows), encoding="utf-8")
    legs = {"R21": ["VIN", "TAP"], "R72": ["GND", "TAP"]}
    from eprj3_eco_pilot.parser import _extract_sch_data
    conflicts = set()
    parts, nets = _extract_sch_data(page, conflicts=conflicts)
    assert len(parts) == 2
    return ProjectModel(
        schematic_nets=sorted(nets), conflicting_nets=sorted(conflicts),
        root_dir=tmp_path, name="probe", sch_files=[page],
        sch_components=parts,
        pcb_components=[PcbComponent(record_id=d, designator=d, unique_id=u)
                        for d, u in zip(legs, ("a", "b"))],
        pad_nets=[PadNetRef(component_id=d, designator=d, pad_num=str(i), pad_elem_id=f"e{i}", net_name=net)
                  for d, nets in legs.items() for i, net in enumerate(nets, 1)],
    )


@pytest.mark.parametrize("params", [
    {"label": "ALT", "adjacent": "ALT"}, {"adjacent": "ALT"}, {"dnp": "yes"}, {"uid": "wrong"},
])
def test_schematic_evidence_before_signoff(tmp_path, params):
    with pytest.raises(ValueError):
        divider(example(tmp_path, **params), Goal(5, "TAP", 2.5, 1), solve=False)


@pytest.mark.parametrize("field", ["pad_num", "pad_elem_id", "component_id"])
def test_one_physical_leg_required(tmp_path, field):
    p = example(tmp_path)
    setattr(p.pad_nets[0], field, "other" if field == "component_id" else getattr(p.pad_nets[1], field))
    with pytest.raises(ValueError):
        divider(p, Goal(5, "TAP", 2.5, 1))


def test_swapped_pad_networks(tmp_path):
    p = example(tmp_path)
    p.sch_components[0].pin_labels = {"1": "VIN", "2": "TAP"}
    p.pad_nets[0].net_name, p.pad_nets[2].net_name = "GND", "VIN"
    with pytest.raises(ValueError, match="引脚网名"):
        divider(p, Goal(5, "TAP", 2.5, 1))


def test_preserve_ratings_on_selected_leg(tmp_path):
    p = example(tmp_path)
    p.sch_components[0].value = "10k ±0.1% 0603 1/8W"
    result = divider(p, Goal(5, "TAP", 1.67, 1))
    assert result["candidate"]["value"] == "20k ±0.1% 0603 1/8W"


def test_conflicting_ratings_do_not_get_overwritten(tmp_path):
    p = example(tmp_path)
    p.sch_components[0].value = "10k ±0.1%"
    p.sch_components[0].name = "10k ±5%"
    with pytest.raises(ValueError, match="额定参数"):
        divider(p, Goal(5, "TAP", 1.67, 1))


def test_no_dnp_and_valid_net_still_allow_noop(tmp_path):
    p = example(tmp_path, dnp="false")
    assert divider(p, Goal(5, "TAP", 2.5, 1))["meets_target"]
