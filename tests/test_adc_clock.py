"""核对离散采样档位与速率。时钟取实验输入，模拟参数沿用 LoadTap。"""
import hashlib
import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from eprj3_eco_pilot.divider_dc import ADCClockRequest, ADCRequest, plan_adc_clock, plan_dc
from eprj3_eco_pilot.mcp_server import handle_jsonrpc_message
from eprj3_eco_pilot.parser import load_project

ROOT = Path(__file__).resolve().parents[1] / "eval"
BASE = dict(tap="MON_OUT", load_ref="R45", vin=5, target=2, percent=2, bits=12,
            reference_v=3.3, sample_pf=12, switch_ohm=1000)
CLOCK = dict(adc_clock_hz=12000000, conversion_cycles=12.5,
             sample_cycles=[1.5, 7.5, 13.5, 28.5, 41.5, 55.5, 71.5, 239.5], min_rate_sps=600000)


def request(**changes):
    return ADCClockRequest(**{**BASE, **CLOCK, **changes})


@pytest.mark.parametrize("board,decision", [("verified", "keep"), ("checked", "propose")])
def test_clock_real_boards_and_mcp_readback(board, decision):
    path = ROOT / f"LoadTap-{board}"
    def hashes():
        return {f: hashlib.sha256(f.read_bytes()).digest() for f in path.rglob("*") if f.is_file()}
    before = hashes()
    proj = load_project(path)
    result = plan_adc_clock(proj, request())
    rpc = handle_jsonrpc_message(dict(jsonrpc="2.0", id=7, method="tools/call", params=dict(
        name="plan_adc_clock", arguments=dict(project_dir=str(path), **BASE, **CLOCK))))
    assert not rpc["result"]["isError"]
    assert json.loads(rpc["result"]["content"][0]["text"]) == result
    assert hashes() == before
    best = result["selected"]
    assert result["decision"] == decision
    assert best["sample_cycles"] == 7.5 and best["acquisition_ns"] == 625 and best["rate_sps"] == 600000
    if board == "checked":
        assert (best["designator"], best["ohm"]) == ("R81", 9100)
    assert [r["feasible"] for r in result["rows"]] == [False, True] + [False] * 6
    assert best["plan"] == plan_dc(proj, ADCRequest(**BASE, acquisition_ns=625))
    assert best["plan"]["simulated"] is False


def test_reject_if_only_slow_settings_settle():
    board = load_project(ROOT / "LoadTap-verified")
    for rate in [600001, 1000001]:
        report = plan_adc_clock(board, request(min_rate_sps=rate))
        assert report["selected"] is None and report["decision"] == "no_solution"
        assert "timing_trial" not in report
        assert all(not row["feasible"] for row in report["rows"])
    report = plan_adc_clock(board, request(sample_cycles=[13.5, 1.5, 1.5]))
    assert [r["sample_cycles"] for r in report["rows"]] == [1.5, 13.5]
    assert report["selected"] is None


def test_discrete_choices_and_throughput_are_independent_of_dc():
    proj = load_project(ROOT / "LoadTap-verified")
    for hz in [8000000, 10000000, 12000000, 14000000]:
        req = request(adc_clock_hz=hz, min_rate_sps=400000)
        report = plan_adc_clock(proj, req)
        for row in report["rows"]:
            cycles = row["sample_cycles"]
            assert math.isclose(row["acquisition_ns"], cycles / hz * 1e9)
            assert row["rate_ok"] == (cycles + 12.5 <= hz / 400000)
            ref = plan_dc(proj, ADCRequest(**BASE, acquisition_ns=row["acquisition_ns"]))
            assert row["electrical_decision"] == ref["decision"]
    assert plan_adc_clock(proj, request(reference_v=1.5))["selected"] is None


def test_missing_pin_blocks_selection():
    proj = load_project(ROOT / "LoadTap-verified")
    next(c for c in proj.sch_components if c.designator == "R26").pin_labels.clear()
    with pytest.raises(ValueError, match="R26"):
        plan_adc_clock(proj, request())


@pytest.mark.parametrize("invalid", [
    dict(adc_clock_hz=0), dict(adc_clock_hz=True), dict(sample_cycles=[]),
    dict(sample_cycles=[float("nan")]), dict(sample_cycles=[0]), dict(sample_cycles=[True]),
    dict(sample_cycles=[1.5] * 33), dict(conversion_cycles=-1), dict(min_rate_sps=0),
    dict(acquisition_ns=504), dict(clock_tolerance_ppm=-1), dict(clock_tolerance_ppm=1_000_000),
    dict(clock_tolerance_ppm=True), dict(clock_tolerance_ppm=float("nan")),
])
def test_clock_rejects_ambiguous_or_invalid_settings(invalid):
    with pytest.raises(ValidationError):
        request(**invalid)


def test_slow_clock_can_invalidate_an_exact_nominal_rate():
    board = load_project(ROOT / "LoadTap-verified")
    assert plan_adc_clock(board, request()) == plan_adc_clock(board, request(clock_tolerance_ppm=0))
    report = plan_adc_clock(board, request(clock_tolerance_ppm=50))
    assert report["clock_bounds_hz"] == {"min": 11_999_400, "max": 12_000_600}
    assert report["selected"] is None and report["decision"] == "no_solution"
    row = report["rows"][1]
    assert row["electrical_decision"] == "keep" and not row["rate_ok"]
    assert row["rate_sps"] == 599970 and row["rate_margin_sps"] == -30
    # 边界恰好相等应通过，不能用 round 隐去任何差额。
    assert plan_adc_clock(board, request(clock_tolerance_ppm=50, min_rate_sps=599970))["selected"]
    assert not plan_adc_clock(board, request(clock_tolerance_ppm=50, min_rate_sps=599970.001))["selected"]


@pytest.mark.parametrize("board,decision", [("verified", "keep"), ("checked", "propose")])
def test_tolerance_combines_both_endpoints_and_verifies_the_selected_plan(board, decision):
    project = load_project(ROOT / f"LoadTap-{board}")
    inputs = dict(sample_pf=14.8, min_rate_sps=450000)
    nominal = plan_adc_clock(project, request(**inputs))
    assert nominal["selected"]["sample_cycles"] == 7.5
    robust = plan_adc_clock(project, request(**inputs, clock_tolerance_ppm=10000))
    slow = plan_adc_clock(project, request(**inputs, adc_clock_hz=11_880_000))
    fast = plan_adc_clock(project, request(**inputs, adc_clock_hz=12_120_000))
    for row, lo, hi in zip(robust["rows"], slow["rows"], fast["rows"], strict=True):
        assert row["rate_sps"] == lo["rate_sps"]
        assert row["acquisition_ns"] == hi["acquisition_ns"]
        assert row["feasible"] == (lo["rate_ok"] and hi["electrical_decision"] != "no_solution")
    assert robust["decision"] == decision
    assert robust["rows"][1]["electrical_decision"] == "no_solution"
    assert robust["selected"]["sample_cycles"] == 13.5
    assert robust["selected"]["plan"] == fast["selected"]["plan"]


def test_clock_tolerance_mcp_discovery_and_renamed_project(tmp_path):
    import shutil

    board = shutil.copytree(ROOT / "LoadTap-verified", tmp_path / "unknown")
    # 同步更名，不更改阻值或拓扑。调用方只给定负载位号和电气约束。
    for path in board.rglob("*"):
        if path.suffix in (".esch2", ".epcb2"):
            data = path.read_bytes().replace(b"MON_OUT", b"PROBE_9")
            for before, after in [(b"R26", b"R61"), (b"R45", b"R73"), (b"R81", b"R25")]:
                data = data.replace(b'"' + before + b'"', b'"' + after + b'"')
            path.write_bytes(data)
    listing = handle_jsonrpc_message(dict(jsonrpc="2.0", id=1, method="tools/list", params={}))
    schema = next(t["inputSchema"] for t in listing["result"]["tools"] if t["name"] == "plan_adc_clock")
    assert schema["properties"]["clock_tolerance_ppm"]["default"] == 0
    assert "clock_tolerance_ppm" not in schema["required"]

    def call(name, **params):
        msg = dict(jsonrpc="2.0", id=2, method="tools/call",
                   params=dict(name=name, arguments={"project_dir": str(board), **params}))
        result = handle_jsonrpc_message(msg)["result"]
        assert not result["isError"], result["content"]
        return json.loads(result["content"][0]["text"])

    network, = call("discover_dividers")["rows"]
    assert network["status"] == "choose_load" and network["tap"] == "PROBE_9"
    assert network["load_choices"] == ["R61", "R73"]
    params = request(tap=network["tap"], load_ref="R73", clock_tolerance_ppm=12.5).model_dump()
    result = call("plan_adc_clock", **params)
    assert result["selected"] is None and result["rows"][1]["rate_margin_sps"] == -7.5
    retry = call("plan_adc_clock", **{**params, "min_rate_sps": 599992.5})
    assert retry["decision"] == "keep" and retry["selected"]["plan"]["upper"] == "R25"
