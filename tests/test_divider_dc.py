from pathlib import Path
import pytest
from pydantic import ValidationError
from eprj3_eco_pilot.divider_dc import DCRequest, plan_dc
from eprj3_eco_pilot.models import ProjectModel, SchComponent, PadNetRef


def board():
    legs = [('R80','12k','VIN'), ('R2','10k','GND'), ('R19','15k','GND')]
    return ProjectModel(root_dir=Path('.'), name='dc',
        sch_components=[SchComponent(record_id=d, designator=d, value=v) for d,v,_ in legs],
        pad_nets=[PadNetRef(component_id=d, designator=d, net_name=n, pad_num=str(i), pad_elem_id=f'{d}-{i}')
                  for d,_,end in legs for i,n in enumerate(('OUT',end),1)])


def request(**opts):
    return DCRequest(**dict({'tap':'OUT', 'vin':5, 'target':2, 'percent':2, 'load_ref':'R19'}, **opts))


def test_load_selected_by_reference_without_mutation():
    p = board()
    before = p.model_dump()
    report = plan_dc(p, request())
    assert plan_dc(p, request(load_ref="r19")) == report
    assert p.model_dump() == before
    assert report['current']['output_v'] == pytest.approx(5/3)
    assert report['feasible'] == 1 and report['decision'] == 'propose'
    cand = report['candidate']
    assert (cand['designator'], cand['ohm']) == ('R80', 9100)
    assert 1.96 < cand['min_v'] < cand['max_v'] < 2.04
    assert report['spice'].count('print v(') == 6 and not report['simulated']
    assert plan_dc(p, request(target=5/3))['decision'] == 'keep'
    assert plan_dc(p, request(vin_pct=2))['decision'] == 'no_solution'
    p.sch_components[0].manufacturer_part = 'bound'
    assert plan_dc(p, request())['candidate'] is None


def test_annotated_tolerances_override_defaults_and_guard_load():
    p = board()
    for c in p.sch_components:
        c.value += ' ±5%'
    actual = plan_dc(p, request(resistor_pct=0, target=5/3))
    assert actual['tolerance_pct'] == {'R80': 5, 'R2': 5, 'R19': 5}
    assert not actual['current']['worst_ok']
    p.sch_components[-1].not_fitted = True
    with pytest.raises(ValueError, match="未装配"):
        plan_dc(p, request())


def test_dc_rejects_stale_board_value():
    from eprj3_eco_pilot.models import PcbComponent
    p = board()
    p.pcb_components.append(PcbComponent(designator="R80", record_id="R80", pcb_value="91k"))
    with pytest.raises(ValueError, match="PCB 阻值不一致"):
        plan_dc(p, request())


@pytest.mark.parametrize("pct,decision", [(1.999999, "no_solution"), (2, "keep"), (2.000001, "keep")])
def test_inclusive_voltage_limit(pct, decision):
    p = board()
    p.sch_components[0].value = "6k"
    result = plan_dc(p, request(resistor_pct=2, target=2.5, percent=pct))
    assert result["decision"] == decision


def test_pcb_only_tolerance_and_conflicts():
    from eprj3_eco_pilot.models import PcbComponent
    p = board()
    p.pcb_components.append(PcbComponent(designator="R19", record_id="R19", pcb_value="15k ±5%"))
    assert plan_dc(p, request())["tolerance_pct"]["R19"] == 5
    p.sch_components[-1].value += " ±1%"
    with pytest.raises(ValueError, match="公差不一致"):
        plan_dc(p, request())


def test_external_load_is_fixed_and_nominal_alone_does_not_pass():
    p = board()
    p.pad_nets = p.pad_nets[:4]
    report = plan_dc(p, request(load_ref=None, load_ohm=15000, target=5/3, percent=1))
    assert report['current']['nominal_ok'] and not report['current']['worst_ok']
    assert report['decision'] == 'no_solution'
    assert report['current']['min_v'] == pytest.approx(5 / (1 + 12120/9900 + 12120/15000))
    assert 'after_nom' not in report['spice']


@pytest.mark.parametrize('opts', [dict(load_ref=None), dict(load_ref='R80'), dict(load_ref='R88'),
                                  dict(load_ohm=10), dict(target=5)])
def test_unknown_or_ambiguous_load(opts):
    with pytest.raises(ValueError):
        plan_dc(board(), request(**opts))


@pytest.mark.parametrize('opts', [dict(vin=True), dict(target=float('nan')), dict(load_ohm=0),
                                  dict(vin_pct=100), dict(resistor_pct=-1), dict(load_ref='R1\n.end'), dict(load=2)])
def test_invalid_inputs(opts):
    with pytest.raises(ValidationError):
        request(**opts)


def test_bad_load_and_untrusted_labels():
    p = board()
    p.sch_components[-1].value = 'DNP 15k'
    with pytest.raises(ValueError, match='R19'):
        plan_dc(p, request())
    p.sch_components[-1].value = '15k'
    for pad in p.pad_nets:
        if pad.net_name == 'OUT':
            pad.net_name = 'tap\n.include private'
    assert 'private' not in plan_dc(p, request(tap='tap\n.include private'))['spice']


def test_dc_api_mcp_parity(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from eprj3_eco_pilot import mcp_server
    from eprj3_eco_pilot.web import server
    monkeypatch.setattr(server, 'load_project', lambda *args, **kwargs: board())
    monkeypatch.setattr(mcp_server, 'load_project', lambda p: board())
    client = TestClient(server.create_app(work_root=tmp_path))
    params = request().model_dump()
    url = '/api/project/divider/dc'
    data = dict(params,case_id='case0-tapeout-rescue-autoheal')
    response = client.post(url, json=data)
    assert response.status_code == 200, response.text
    assert response.json() == mcp_server._call_tool('plan_divider_dc', dict(params, project_dir='board'))
    assert client.post(url, json=dict(data,load_ref='R80')).status_code == 400
    assert client.post(url, json=dict(data,vin_pct=100)).status_code == 422

@pytest.mark.parametrize("folder,decision", [("LoadTap-checked","propose"), ("LoadTap-verified","keep")])
def test_imported_loadtap(folder, decision):
    from eprj3_eco_pilot.parser import load_project
    p = load_project(Path(__file__).resolve().parents[1] / "eval" / folder)
    req = request(tap="MON_OUT", load_ref="R45")
    report = plan_dc(p, req)
    assert report["decision"] == decision and not report["unchecked_refs"]
    assert (report["upper"], report["lower"]) == ("R81", "R26")
    assert len(p.pcb_tracks) == 18 and len(p.pad_nets) == 10
    if decision == "propose":
        assert (report["checked"], report["feasible"]) == (286, 1)
        assert report["candidate"]["ohm"] == 9100
        assert plan_dc(p, req.model_copy(update={"percent": 1}))["decision"] == "no_solution"
    else:
        assert report["current"]["output_v"] == pytest.approx(1.98675497)
    for pad in p.pad_nets:
        if pad.pad_num == "1" and pad.designator in {"R81","R26"}:
            pad.net_name = "GND" if pad.designator == "R81" else "VIN_5V"
    with pytest.raises(ValueError, match="引脚网名"):
        plan_dc(p, req)
