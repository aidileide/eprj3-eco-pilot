"""ADC cross-checks use explicit corner enumeration, exact board files and public entrypoints."""
import hashlib
import itertools
import json
import math
import random
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from eprj3_eco_pilot import mcp_server
from eprj3_eco_pilot.divider_dc import ADCRequest, DCRequest, plan_dc
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.web.server import create_app

BOARD = Path(__file__).resolve().parents[1] / "eval"
BASE = dict(vin=5, target=2, percent=2, tap="MON_OUT", load_ref="R45", resistor_pct=1)
ADC = dict(bits=12, sample_pf=12, switch_ohm=1000, reference_v=3.3, acquisition_ns=500)


def request(**kw):
    return ADCRequest(**{**BASE, **ADC, **kw})


def board(name="verified"):
    return load_project(BOARD / ("LoadTap-" + name))


def test_dc_pass_does_not_imply_settling():
    p = board()
    before = p.model_dump()
    baseline = plan_dc(p, DCRequest(**BASE))
    assert baseline["decision"] == "keep" and "sampling" not in baseline["current"]
    report = plan_dc(p, request(load_ref="r45"))
    current = report["current"]
    s = current["sampling"]
    assert current["worst_ok"] and s["range_ok"] and not s["settling_ok"]
    assert s["source_max_ohm"] == pytest.approx(3652.05298013245)
    assert s["min_acquisition_ns"] == pytest.approx(503.03095549111)
    assert s["error_lsb"] == pytest.approx(0.52789760038)
    assert report["decision"] == "no_solution" and report["candidate"] is None
    assert not report["simulated"] and "error_after_v" not in report["transient_spice"]
    slow = plan_dc(p, request(acquisition_ns=600))
    assert slow["decision"] == "keep"
    assert slow["current"]["sampling"]["error_lsb"] == pytest.approx(0.0880212711)
    assert slow["spice"] == baseline["spice"]
    assert p.model_dump() == before


@pytest.mark.parametrize("which,decision", [("checked", "propose"), ("verified", "keep")])
def test_trial_reruns_without_altering_requested_constraints(which, decision):
    p = board(which)
    req = request()
    result = plan_dc(p, req)
    trial = result["timing_trial"]
    assert trial["acquisition_ns"] == 504 and trial["decision"] == decision
    assert result["decision"] == "no_solution" and result["candidate"] is None
    assert req.acquisition_ns == result["assumptions"]["acquisition_ns"] == 500
    assert plan_dc(p, request(acquisition_ns=503))["decision"] == "no_solution"
    rerun = plan_dc(p, request(acquisition_ns=504))
    assert rerun["decision"] == decision and "timing_trial" not in rerun
    assert trial["error_lsb"] == (rerun["candidate"] or rerun["current"])["sampling"]["error_lsb"] <= .5
    assert "timing_trial" not in plan_dc(p, request(percent=1))
    assert "timing_trial" not in plan_dc(p, request(reference_v=1))


def test_threshold_is_inclusive_and_does_not_round_into_a_pass():
    p = board()
    state = plan_dc(p, request())["current"]
    ns = state["sampling"]["min_acquisition_ns"]
    exact = plan_dc(p, request(acquisition_ns=ns, reference_v=state["max_v"]))
    assert exact["decision"] == "keep"
    assert exact["current"]["sampling"]["error_lsb"] == pytest.approx(0.5)
    early = plan_dc(p, request(acquisition_ns=math.nextafter(ns, 0)))
    assert not early["current"]["sampling"]["settling_ok"]
    limited = plan_dc(p, request(acquisition_ns=600, reference_v=2))
    assert limited["current"]["output_v"] < 2 < limited["current"]["max_v"]
    assert not limited["current"]["sampling"]["range_ok"]
    assert limited["decision"] == "no_solution"


def test_solver_must_filter_all_options_before_ranking():
    p = board("checked")
    dc = plan_dc(p, DCRequest(**dict(BASE, target=1.9, percent=3)))
    assert (dc["candidate"]["designator"], dc["candidate"]["ohm"]) == ("R26", 15000)
    settings = request(target=1.9, percent=3, acquisition_ns=520)
    report = plan_dc(p, settings)
    candidate = report["candidate"]
    assert (report["dc_feasible"], report["feasible"]) == (2, 1)
    assert (candidate["designator"], candidate["ohm"]) == ("R81", 10000)
    assert candidate["sampling"]["settling_ok"]
    assert "error_after_v" in report["transient_spice"]
    next(c for c in p.sch_components if c.designator == "R81").lcsc_part = "C10000"
    blocked = plan_dc(p, settings)
    assert blocked["decision"] == "no_solution"
    assert blocked["locked"] == ["R81"] and blocked["dc_feasible"] == 1


@pytest.mark.parametrize("load", [None, 15000])
def test_external_resistance_exact_or_open(load):
    p = board()
    p.pad_nets = [pad for pad in p.pad_nets if pad.designator != "R45"]
    report = plan_dc(p, request(load_ref=None, load_ohm=load))
    model = report["current"]["sampling"]
    expected = 1 / (1 / 9191 + 1 / 10100 + (1 / load if load else 0))
    assert model["source_max_ohm"] == pytest.approx(expected)


def test_all_resistor_and_input_corners_checked_independently():
    rng = random.Random(20261212)
    p = board("checked")
    for _ in range(32):
        vals = {"R81": 12000, "R26": 10000, "R45": 15000}
        tolerances = {d: rng.choice([0.1, 0.25, 0.5, 1, 2, 5]) for d in vals}
        for part in [*p.sch_components, *p.pcb_components]:
            d = part.designator
            if d not in vals:
                continue
            value = f"{vals[d]} ±{tolerances[d]}%"
            if hasattr(part, "pcb_value"):
                part.pcb_name = part.pcb_value = value
            else:
                part.name = part.value = value
        settings = request(bits=rng.choice([8, 12, 14, 16]), sample_pf=rng.uniform(5, 16),
                           switch_ohm=rng.randint(0, 2000), acquisition_ns=rng.randint(320, 1100),
                           vin_pct=rng.choice([0, 0.5, 1]), percent=rng.randint(2, 7))
        result = plan_dc(p, settings)
        for state in (result["current"], result["candidate"]):
            if state is None:
                continue
            legs = vals.copy()
            if "designator" in state:
                legs[state["designator"]] = state["ohm"]
            volts, resistances = [], []
            for sv, sx, sy, sz in itertools.product((-1, 1), repeat=4):
                vin = settings.vin * (1 + sv * settings.vin_pct / 100)
                x, y, z = [legs[d] * (1 + sign * tolerances[d] / 100)
                           for d, sign in zip(legs, (sx, sy, sz))]
                resistance = x*y*z / (x*y + x*z + y*z)
                volts.append(vin * resistance / x)
                resistances.append(resistance)
            s = state["sampling"]
            assert (state["min_v"], state["max_v"]) == pytest.approx((min(volts), max(volts)))
            assert s["source_max_ohm"] == pytest.approx(max(resistances))
            tau = (max(resistances) + settings.switch_ohm) * settings.sample_pf / 1000
            fraction = math.exp(-settings.acquisition_ns / tau)
            assert s["error_v"] == pytest.approx(settings.reference_v * fraction)
            assert s["settling_ok"] == (fraction <= 1 / 2 ** (settings.bits + 1))


@pytest.mark.parametrize("kw", [
    {"bits": 3}, {"bits": 25}, {"bits": 12.5}, {"bits": True}, {"sample_pf": 0},
    {"switch_ohm": -1}, {"reference_v": float("inf")}, {"acquisition_ns": 0},
    {"acquisition_ns": float("nan")}, {"sample_pf": "12"}, {"time_ns": 40},
])
def test_reject_missing_units_and_malformed_parameters(kw):
    with pytest.raises(ValidationError):
        request(**kw)


def test_netlist_never_copies_project_text():
    p = board()
    label = "tap\n.include private"
    p.schematic_nets = [label if n == "MON_OUT" else n for n in p.schematic_nets]
    p.nets = [label if n == "MON_OUT" else n for n in p.nets]
    for pad in p.pad_nets:
        if pad.net_name == "MON_OUT":
            pad.net_name = label
    for part in p.sch_components:
        part.pin_labels = {k: (label if v == "MON_OUT" else v) for k, v in part.pin_labels.items()}
    result = plan_dc(p, request(tap=label))
    for key in ("spice", "transient_spice"):
        assert ".include" not in result[key] and "private" not in result[key]


def rpc(session, method, **params):
    request = dict(jsonrpc="2.0", id=1, method=method, params=params)
    return mcp_server.handle_jsonrpc_message(request, session=session)["result"]


def test_http_mcp_read_only_and_compatibility(tmp_path):
    path = BOARD / "LoadTap-checked"

    def hashes():
        return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.rglob("*") if p.is_file()}

    before = hashes()
    data = dict(request(acquisition_ns=600).model_dump(), project_dir=str(path))
    client = TestClient(create_app(work_root=tmp_path))
    url = "/api/project/divider/adc"
    response = client.post(url, json=data)
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "propose"
    assert client.post(url, json=dict(data, load_ref="R81")).status_code == 400
    assert client.post(url, json=dict(data, bits=0)).status_code == 422
    assert client.post(url, json=dict(data, apply=True)).status_code == 422
    assert client.post("/api/project/divider/dc", json=data).status_code == 422
    old = mcp_server.McpSession()
    modern = mcp_server.McpSession()
    assert rpc(old, "initialize", protocolVersion="2024-11-05")["protocolVersion"] == "2024-11-05"
    assert rpc(modern, "initialize", protocolVersion="2025-11-25")["protocolVersion"] == "2025-11-25"

    def tool(session):
        return next(t for t in rpc(session, "tools/list")["tools"] if t["name"] == "plan_adc_sampling")

    assert tool(modern)["annotations"] == dict(readOnlyHint=True, openWorldHint=False)
    assert "annotations" not in tool(old)
    assert set(tool(modern)["inputSchema"]["required"]) >= set(ADC)
    for session in (modern, old):
        result = rpc(session, "tools/call", name="plan_adc_sampling", arguments=data)
        assert result["isError"] is False
        assert json.loads(result["content"][0]["text"]) == response.json()
        if session is modern:
            assert result["structuredContent"] == response.json()
        else:
            assert "structuredContent" not in result
    assert hashes() == before


@pytest.mark.parametrize("requested,version,annotated,structured", [
    ("2025-03-26", "2025-03-26", True, False),
    ("2025-06-18", "2025-06-18", True, True),
    ("2099-01-01", "2025-11-25", True, True),
])
def test_mcp_stream_capabilities(requested, version, annotated, structured):
    session = mcp_server.McpSession()
    assert rpc(session, "initialize", protocolVersion=requested)["protocolVersion"] == version
    adc = next(t for t in rpc(session, "tools/list")["tools"] if t["name"] == "plan_adc_sampling")
    assert ("annotations" in adc) == annotated
    params = dict(request().model_dump(), project_dir=str(BOARD / "LoadTap-verified"))
    result = rpc(session, "tools/call", name="plan_adc_sampling", arguments=params)
    assert ("structuredContent" in result) == structured


def test_stateless_requests_can_interleave_with_legacy_handshake():
    session = mcp_server.McpSession()
    rpc(session, "initialize", protocolVersion="2024-11-05")
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {}}
    # Discovery is optional. The first request can be a tool invocation.
    args = dict(request().model_dump(), project_dir=str(BOARD / "LoadTap-verified"))
    result = rpc(session, "tools/call", name="plan_adc_sampling", arguments=args, _meta=meta)
    assert result["structuredContent"]["decision"] == "no_solution"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "eprj3-eco-pilot"
    info = rpc(session, "server/discover", _meta=meta)
    assert info["supportedVersions"][0] == "2026-07-28" and "tools" in info["capabilities"]
    tools = rpc(session, "tools/list", _meta=meta)
    assert tools["cacheScope"] == "private" and tools["ttlMs"] == 0
    assert any(t.get("annotations", {}).get("readOnlyHint") for t in tools["tools"])
    assert session.version == "2024-11-05"
    assert not any(t.get("annotations") for t in rpc(session, "tools/list")["tools"])


@pytest.mark.parametrize("meta,code", [
    ({}, -32602),
    ({"io.modelcontextprotocol/protocolVersion": "2026-07-28"}, -32602),
    ({"io.modelcontextprotocol/protocolVersion": "2026-07-28",
      "io.modelcontextprotocol/clientCapabilities": True}, -32602),
    ({"io.modelcontextprotocol/protocolVersion": "2099-01-01",
      "io.modelcontextprotocol/clientCapabilities": {}}, -32022),
])
def test_stateless_discovery_rejects_incomplete_and_unknown_versions(meta, code):
    msg = {"jsonrpc": "2.0", "id": 5, "method": "server/discover", "params": {"_meta": meta}}
    error = mcp_server.handle_jsonrpc_message(msg)["error"]
    assert error["code"] == code
    if code == -32022:
        assert error["data"]["requested"] == "2099-01-01"
        assert "2026-07-28" in error["data"]["supported"]
