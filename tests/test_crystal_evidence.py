from pathlib import Path

import pytest

from eprj3_eco_pilot.models import PadNetRef, ProjectModel, SchComponent
from eprj3_eco_pilot.signoff import run_hardware_signoff


def finding(leg2="GND", second="20pF", omit=False, bridge=False):
    parts, pads = [], []

    def add(ref, value, nets, dnp=False):
        parts.append(SchComponent(record_id=ref, designator=ref, value=value, not_fitted=dnp))
        for i, net in enumerate(nets, 1):
            pads.append(PadNetRef(component_id=ref, designator=ref, pad_num=str(i),
                                  pad_elem_id=f"{ref}.{i}", net_name=net))

    add("YR128", "22Ω", ["CLK", "CLK2"])
    add("YC1", "1uF", ["CLK", "GND"])
    add("Y2", "TCXO 8MHz", ["OUT", "GND"])
    add("Y3", "8MHz", ["CLK", "CLK2"], True)
    add("YY1", "32.768kHz", ["RTC1", "RTC2"])
    if bridge:
        add("C1", "20pF", ["RTC1", "RTC2"])
    else:
        add("C1", "20pF", ["RTC1", "GND"])
        add("C2", second, ["RTC2", leg2], omit)
    board = ProjectModel(name="clock", root_dir=Path("."), sch_components=parts, pad_nets=pads)
    return next(f for f in run_hardware_signoff(board).findings if f.rule_id == "SIGNOFF-08")


@pytest.mark.parametrize("kw", [dict(leg2="VIN"), dict(second="22pF"), dict(omit=True), dict(bridge=True)])
def test_no_pass_for_floating_unbalanced_dnp_or_bridged_loads(kw):
    result = finding(**kw)
    assert result.severity == "MEDIUM"
    assert result.designators == ["YY1"]
    assert "RTC1" in result.detail and "RTC2" in result.detail


@pytest.mark.parametrize("value", ["19pF", "20pF", "21pF"])
def test_clock_uses_frequency_evidence_and_limits_scope(value):
    result = finding(second=value)
    assert result.severity == "PASS"
    assert result.designators == ["C1", "C2"]
    assert "YY1" in result.detail and "YR128" not in result.detail and "YC1" not in result.detail
    assert "无法验证实际起振" in result.suggestion
