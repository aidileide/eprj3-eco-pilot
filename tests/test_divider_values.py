from pathlib import Path

import pytest

from eprj3_eco_pilot.divider import Goal, divider
from eprj3_eco_pilot.models import PadNetRef, ProjectModel, SchComponent


def board():
    legs = {"R9": ("GND", "OUT"), "R198": ("OUT", "VDD")}
    return ProjectModel(
        root_dir=Path("."), name="Divider",
        sch_components=[
            SchComponent(record_id=d, designator=d, name="RES", value="4k7") for d in legs
        ],
        pad_nets=[
            PadNetRef(component_id=d, designator=d, net_name=net, pad_num=str(i), pad_elem_id=f"{d}-{i}")
            for d, nets in legs.items() for i, net in enumerate(nets, 1)
        ],
    )


@pytest.mark.parametrize("value", [
    "DNP 4k7", "4k7 (NC)", "4k7 不贴", "-4k7", "4k7/10k", "4k7 // 4k7", "4k7 or 10k",
])
@pytest.mark.parametrize("solve", [True, False])
def test_uncertain_resistance_cannot_pass_even_at_nominal_target(value, solve):
    project = board()
    project.sch_components[1].value = value
    with pytest.raises(ValueError, match="R198"):
        divider(project, Goal(3.3, "OUT", 1.65, 1), solve=solve)


@pytest.mark.parametrize("name", ["10k", "4k7 (NC)", "DNP", "不装", "4k7/10k", "Do Not Populate", "N/C", "DNI"])
def test_conflicting_resistor_name_requires_review(name):
    project = board()
    project.sch_components[0].name = name
    with pytest.raises(ValueError, match="R9"):
        divider(project, Goal(3.3, "OUT", 2.245, 1))


@pytest.mark.parametrize("value", [
    "4.7kΩ±1%", "4.7 kOhm", "4.7k Ω 1％ 100mW", "4k7 100ppm",
    "4k7", "4.7 kΩ", "4700", "4K7Ω ±1% 0603", "4.7k 1% 1/8W", "4.7kΩ 50V",
])
def test_unambiguous_resistance_keeps_units_and_ratings(value):
    project = board()
    project.sch_components[1].name = "4700R"
    project.sch_components[1].value = value
    result = divider(project, Goal(3.3, "OUT", 1.65, 1))
    assert result["upper_ohm"] == 4700 and result["meets_target"]
    assert "candidate" not in result


@pytest.mark.parametrize(("value", "expected"), [
    ("1MΩ", 1e6), ("10mR", 0.01), ("1m5", 0.0015), ("R05", 0.05), ("4R7", 4.7),
])
def test_divider_preserves_unit_case_and_decimal_notation(value, expected):
    project = board()
    project.sch_components[0].value = value
    result = divider(project, Goal(3.3, "OUT", 1.65, 1), solve=False)
    assert result["lower_ohm"] == pytest.approx(expected)
