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
    dict(acquisition_ns=504),
])
def test_clock_rejects_ambiguous_or_invalid_settings(invalid):
    with pytest.raises(ValidationError):
        request(**invalid)
