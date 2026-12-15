"""4 层工业混合信号基准板（IndusDrive-4L / EdgeSense-S3-4L）与电力电子物理求解器回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eprj3_eco_pilot.agents.planner_agent import _dispatch_physics_tool
from eprj3_eco_pilot.cases import discover_cases, run_case_spec
from eprj3_eco_pilot.mcp_server import handle_jsonrpc_message
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit
from eprj3_eco_pilot.power_electronics import (
    BuckFeedbackRequest,
    CurrentShuntRequest,
    ipc2152_min_trace_width_mil,
    plan_buck_feedback,
    plan_current_shunt,
)
from eprj3_eco_pilot.signoff import run_hardware_signoff

REPO_ROOT = Path(__file__).resolve().parents[1]
INDUS_DIR = REPO_ROOT / "examples" / "case6-indusdrive-4layer-power" / "board"
EDGESENSE_DIR = REPO_ROOT / "examples" / "case7-edgesense-s3-4layer-pd" / "board"


def test_ipc2152_trace_width_external_and_internal() -> None:
    ext = ipc2152_min_trace_width_mil(5.0, temp_rise_c=20.0, copper_oz=1.0, internal=False)
    intr = ipc2152_min_trace_width_mil(5.0, temp_rise_c=20.0, copper_oz=1.0, internal=True)
    assert ext["min_width_mil"] > 60.0
    assert intr["min_width_mil"] > ext["min_width_mil"] * 2.0
    with pytest.raises(ValueError):
        ipc2152_min_trace_width_mil(-1.0)


def test_indusdrive_4layer_buck_shunt_and_signoff_autoheal(tmp_path: Path) -> None:
    proj = load_project(INDUS_DIR)
    dfm = run_pcb_dfm_audit(proj)
    assert dfm.layers_count == 4
    assert 85.0 <= dfm.board_width_mm <= 95.0
    assert 55.0 <= dfm.board_height_mm <= 65.0
    assert len(proj.pcb_tracks) >= 1000

    # 1. Buck 反馈物理求解器：51k/7.5k -> 6.24V 超标 -> 推荐单阻 R4 -> 39kΩ (4.96V)
    fb = plan_buck_feedback(
        proj,
        BuckFeedbackRequest(fb_net="BUCK_FB", vout_net="5V", vref_v=0.8, target_vout_v=5.0, tolerance_pct=5.0),
    )
    assert fb["decision"] == "change_one"
    assert abs(fb["current"]["vout_nom_v"] - 6.24) < 0.02
    assert fb["recommended"]["designator"] == "R4"
    assert fb["recommended"]["proposed_ohm"] == 39000.0
    assert abs(fb["recommended"]["vout_nom_v"] - 4.96) < 0.02

    # 2. 检流热功耗物理求解器：R9=0.1Ω 0603 在 5A 下 I²R=2.5W 烧毁 + 48× 放大饱和
    sh = plan_current_shunt(
        proj,
        CurrentShuntRequest(designator="R9", max_current_a=5.0, amp_gain=48.0),
    )
    assert sh["decision"] == "upgrade_shunt"
    assert sh["current"]["dissipated_w"] == 2.5
    assert sh["current"]["thermal_ok"] is False
    assert sh["current"]["adc_ok"] is False
    assert sh["recommended"]["footprint"] in ("1206", "1210", "2010", "2512")

    # 3. SIGNOFF-11/12/13 精准检出 4 项 0-DRC 工业陷阱并自动原地自愈
    so = run_hardware_signoff(proj)
    by_rule = {f.rule_id: f for f in so.findings}
    assert by_rule["SIGNOFF-11"].severity == "CRITICAL" and "C2" in by_rule["SIGNOFF-11"].designators
    assert by_rule["SIGNOFF-12"].severity == "CRITICAL" and "R4" in by_rule["SIGNOFF-12"].designators
    assert by_rule["SIGNOFF-13"].severity == "CRITICAL" and "R17" in by_rule["SIGNOFF-13"].designators
    assert by_rule["SIGNOFF-13B"].severity == "HIGH" and "R9" in by_rule["SIGNOFF-13B"].designators

    spec = next(c for c in discover_cases() if c.case_id == "case6-indusdrive-4layer-power")
    res, matched = run_case_spec(spec, live_eda=False, out_dir=tmp_path)
    assert matched is True and res.status == "PASSED"
    assert res.signoff_before is not None and res.signoff_after is not None
    assert res.signoff_before.critical_count >= 3
    assert res.signoff_after.critical_count == 0
    assert res.signoff_after.health_score > res.signoff_before.health_score
    assert res.bom_after is not None and res.bom_after.estimated_extended_fee_rmb < res.bom_before.estimated_extended_fee_rmb


def test_edgesense_s3_4layer_pd_overvoltage_cross_domain_and_autoheal(tmp_path: Path) -> None:
    proj = load_project(EDGESENSE_DIR)
    dfm = run_pcb_dfm_audit(proj)
    assert dfm.layers_count == 4
    assert 75.0 <= dfm.board_width_mm <= 85.0
    assert 50.0 <= dfm.board_height_mm <= 60.0
    assert len(proj.pcb_tracks) >= 900

    # Buck 反馈本来就是合规 39k/7.5k -> 4.96V (decision=keep)
    fb = plan_buck_feedback(
        proj,
        BuckFeedbackRequest(fb_net="BUCK_FB", vout_net="5V_BUCK", vref_v=0.8, target_vout_v=5.0, tolerance_pct=5.0),
    )
    assert fb["decision"] == "keep"

    so = run_hardware_signoff(proj)
    by_rule = {f.rule_id: f for f in so.findings}
    assert by_rule["SIGNOFF-11"].severity == "CRITICAL"
    assert {"C3", "R15"}.issubset(set(by_rule["SIGNOFF-11"].designators))
    assert by_rule["SIGNOFF-11B"].severity == "HIGH"
    assert {"I2C_SCL", "I2C_SDA"}.issubset(set(by_rule["SIGNOFF-11B"].nets))
    assert by_rule["SIGNOFF-12"].severity == "PASS"

    spec = next(c for c in discover_cases() if c.case_id == "case7-edgesense-s3-4layer-pd")
    res, matched = run_case_spec(spec, live_eda=False, out_dir=tmp_path)
    assert matched is True and res.status == "PASSED"
    assert res.signoff_before is not None and res.signoff_after is not None
    assert res.signoff_before.critical_count >= 1
    assert res.signoff_after.critical_count == 0
    assert res.signoff_after.health_score > res.signoff_before.health_score


def test_mcp_and_planner_dispatch_power_electronics_tools() -> None:
    # MCP JSON-RPC tools/call for plan_buck_feedback & plan_current_shunt
    r_fb = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 201,
            "method": "tools/call",
            "params": {
                "name": "plan_buck_feedback",
                "arguments": {
                    "project_dir": str(INDUS_DIR),
                    "fb_net": "BUCK_FB",
                    "vout_net": "5V",
                    "vref_v": 0.8,
                    "target_vout_v": 5.0,
                    "tolerance_pct": 5.0,
                },
            },
        }
    )
    assert r_fb is not None and r_fb["result"]["isError"] is False
    fb_data = json.loads(r_fb["result"]["content"][0]["text"])
    assert fb_data["decision"] == "change_one" and fb_data["recommended"]["designator"] == "R4"

    r_sh = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 202,
            "method": "tools/call",
            "params": {
                "name": "plan_current_shunt",
                "arguments": {
                    "project_dir": str(INDUS_DIR),
                    "designator": "R9",
                    "max_current_a": 5.0,
                    "amp_gain": 48.0,
                },
            },
        }
    )
    assert r_sh is not None and r_sh["result"]["isError"] is False
    sh_data = json.loads(r_sh["result"]["content"][0]["text"])
    assert sh_data["decision"] == "upgrade_shunt" and sh_data["current"]["dissipated_w"] == 2.5

    # Planner internal physics tool dispatcher
    proj = load_project(INDUS_DIR)
    disp = _dispatch_physics_tool(
        proj,
        "plan_buck_feedback",
        {"fb_net": "BUCK_FB", "vout_net": "5V", "vref_v": 0.8, "target_vout_v": 5.0, "tolerance_pct": 5.0},
    )
    assert disp is not None and disp["decision"] == "change_one"
