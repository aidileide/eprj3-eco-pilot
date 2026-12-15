"""交付检查覆盖工程隔离、诊断分级、逐脚证据和规则评测口径。"""
from __future__ import annotations

import runpy
import shutil
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest, executor_agent, orchestrator
from eprj3_eco_pilot.cases import case_report_status, discover_cases, run_case_spec
from eprj3_eco_pilot.cli import app
from eprj3_eco_pilot.mcp_server import _call_tool
from eprj3_eco_pilot.models import PadNetRef, ProjectModel, SchComponent
from eprj3_eco_pilot.netlist import compare_protel_pins
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.signoff import run_hardware_signoff

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "eval" / "LoadTap-checked"
REQUEST = "将 R81 的电阻改为 9.1k。"


def test_locked_project_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf8"))["project"]
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf8"))
    assert [p["version"] for p in lock["package"] if p["name"] == project["name"]] == [project["version"]]


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for module in (orchestrator, executor_agent):
        monkeypatch.setattr(module, "_try_default_bridge", lambda: None)
    return shutil.copytree(INPUT, tmp_path / "input")


def _resistance(path):
    return next(c.value for c in load_project(path).sch_components if c.designator == "R81")


def _snapshot(path):
    return {p.relative_to(path): p.read_bytes() for p in path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("interface", ["cli", "mcp"])
def test_omitting_work_dir_edits_copy_only(isolated, interface):
    (isolated / ".env.example").write_text("EXAMPLE=ignored", encoding="ascii")
    baseline = _snapshot(isolated)
    if interface == "mcp":
        result = _call_tool("run_safe_eco", {"project_dir": str(isolated), "instruction": REQUEST, "anchors": ["R81"]})
        assert result["success"] and result["netlist_check"] is None
        assert result["verification"]["code"] == "SYNC_REQUIRED"
        assert result["client_verify"]["format_status"] == "SKIPPED"
        assert "未执行客户端格式校验" in result["verification"]["detail"]
        assert not any("format validate" in a["check"] for a in result["electrical_audits"])
        assert not result["client_verify"]["executed_live"] and result["client_verify"]["pcb_imported"] is None
        work = Path(result["work_project_dir"])
    else:
        result = CliRunner().invoke(app, ["eco", str(isolated), "-i", REQUEST, "-t", "R81"])
        assert result.exit_code == 0 and "工作副本" in result.output
        assert "待同步核对" in result.output
        work, = isolated.parent.glob("eco-*/work")
    assert work.is_dir() and not work.is_relative_to(isolated)
    assert _snapshot(isolated) == baseline and _resistance(isolated) == "12k"
    assert _resistance(work) in ("9.1k", "9.1kΩ", "9100R")
    assert not (work / ".env.example").exists()


def test_no_source_as_cli_mcp_destination(isolated):
    baseline = _snapshot(isolated)
    with pytest.raises(ValueError, match="工作副本"):
        _call_tool("run_safe_eco", dict(project_dir=str(isolated), instruction=REQUEST, work_dir=str(isolated)))
    for key, destination in (("--work-dir", isolated), ("--work-dir", isolated / "sub"),
                             ("--work-dir", isolated.parent), ("--out-dir", isolated / "reports")):
        result = CliRunner().invoke(app, ["eco", str(isolated), "-i", REQUEST, key, str(destination)])
        assert result.exit_code != 0 and "原工程" in result.output
    assert _snapshot(isolated) == baseline


def test_unavailable_post_validation_rolls_back(isolated):
    class FailingAfter:
        calls = 0

        def validate_files_dual(self, paths):
            self.calls += 1
            if self.calls > 1:
                raise TimeoutError("no result")
            return ({p.resolve(): 0 for p in paths}, {p.resolve(): 0 for p in paths})

    result = EcoMultiAgentOrchestrator(bridge=FailingAfter()).run(EcoRequest(
        project_dir=isolated, instruction=REQUEST, target_designators=["R81"], run_ai_review=False,
    ))
    assert result.status == "ROLLED_BACK" and result.rollback_verified
    assert result.client_verify.format_status == "ERROR"
    check, = (a for a in result.electrical_audits if "format validate" in a.check)
    assert not check.passed and "未完成" in check.detail


def test_replay_cleanup_only_closes_own_loadtap_copy(tmp_path):
    cleanup = runpy.run_path(str(ROOT / "scripts" / "verify_agent_session.py"))["_close_abandoned_test"]
    work = tmp_path / "eco-123" / "work"
    work.mkdir(parents=True)
    (work / "loadtap.eprj3").touch()
    closed = []

    class Sessions:
        def session_list(self):
            paths = [work / "loadtap.eprj3", work / "other.eprj3", tmp_path / "input", tmp_path / "work"]
            return [dict(status="alive", path=str(p), sessionId=f"s{i}") for i, p in enumerate(paths)]

        def session_close(self, key, destroy):
            assert destroy
            closed.append(key)

        def active_sessions_for_project(self, path):
            assert path == work
            return []

    cleanup(Sessions(), tmp_path)
    assert closed == ["s0"]


def test_rule_limit_requires_clean_noop(isolated, tmp_path):
    spec = next(c for c in discover_cases() if c.requires_llm_reasoning)
    run, matched = run_case_spec(spec, out_dir=tmp_path / "case")
    assert not matched and case_report_status(spec, run, "deterministic") == "RULE_LIMIT"
    assert case_report_status(spec, run, "scnet") == run.status
    for change in (dict(rollback_triggered=True), dict(sha256_after={}), dict(success=False)):
        assert case_report_status(spec, run.model_copy(update=change), "deterministic") != "RULE_LIMIT"
    run.client_verify.execution_errors.append("error")
    assert case_report_status(spec, run, "deterministic") != "RULE_LIMIT"


def _board(connections):
    result = ProjectModel(root_dir=Path("."), name="probe", pcb_files=[Path("test.epcb2")])
    for ref, names in connections.items():
        result.sch_components.append(SchComponent(record_id=ref, designator=ref, value="4.7k"))
        for index, name in enumerate(names, 1):
            result.pad_nets.append(PadNetRef(component_id=ref, designator=ref, pad_num=str(index),
                                             pad_elem_id=f"{ref}_{index}", net_name=name))
    result.nets = sorted({p.net_name for p in result.pad_nets})
    return result


def _bus(board, severity):
    report = run_hardware_signoff(board)
    finding, = (f for f in report.findings if f.rule_id == "SIGNOFF-04")
    assert finding.severity == severity
    assert report.review_count == (severity == "REVIEW")
    assert report.pass_count == sum(f.severity == "PASS" for f in report.findings)
    assert not finding.auto_fixes
    return finding


def test_identify_serial_lcd_and_module_uncertainty():
    display = _board({"LCD1": ["LCD_SCL", "LCD_SDA", "LCD_CS", "LCD_DC"]})
    assert "SPI" in _bus(display, "REVIEW").detail
    headers = _board({"IMU1": ["GY521_SCL", "GY521_SDA"]})
    headers.sch_components[0].description = "插孔结构 1×8"
    assert "外接模块" in _bus(headers, "REVIEW").detail
    separate = _board({"U1": ["I2C_SCL", "I2C_SDA", "LCD_CS", "LCD_DC"]})
    _bus(separate, "HIGH")


@pytest.mark.parametrize("far", ["GND", "GPIO", "3V3_ENABLE", "0V", "I2C_SCL"])
def test_signal_or_ground_is_not_pullup(far):
    board = _board({"R1": ["I2C_SDA", far], "R2": ["I2C_SCL", "VDDIO"]})
    issue = _bus(board, "HIGH")
    assert issue.nets == ["I2C_SDA"] and "R2" not in issue.designators


def test_pullup_requires_fitted_part_and_plausible_value():
    board = _board({"R1": ["I2C_SCL", "3V3"], "R2": ["I2C_SDA", "+3.3V"]})
    _bus(board, "PASS")
    board.sch_components[0].value = "470k"
    _bus(board, "REVIEW")
    board.sch_components[0].value = "4.7k"
    board.sch_components[0].not_fitted = True
    _bus(board, "HIGH")


def _netlist(groups):
    return "PROTEL NETLIST 2.0\n[\nDESIGNATOR\nJ1\n*\n]\n" + "".join(
        "(\n" + net + "\n" + "".join(f"J1-{pin}\n" for pin in pins) + ")\n"
        for net, pins in groups.items()
    )


@pytest.mark.parametrize("old,new,generated", [("$1N3", "$2N6", 1), ("VDD", "GND", 0)])
def test_equal_members_never_override_strict_net_names(old, new, generated):
    r = compare_protel_pins(_board({"J1": [new, new, "GPIO"]}), _netlist({old: [1, 2], "GPIO": [3]}))
    assert r["connectivity_match"] and not r["pins_match"]
    assert r["mismatches"] == r["name_only_pins"] == 2 and r["connectivity_changed_pins"] == 0
    assert r["renamed_nets_count"] == 1 and r["generated_renames"] == generated


def test_changed_peers_count_even_if_local_name_matches():
    r = compare_protel_pins(_board({"J1": ["A", "B", "B", "X"]}), _netlist({"A": [1, 2], "B": [3], "Y": [4]}))
    assert not r["connectivity_match"] and not r["pins_match"]
    assert r["mismatches"] == 2 and r["name_only_pins"] == 1 and r["connectivity_changed_pins"] == 3


def test_multipad_conflict_cannot_be_explained_by_rename():
    p = _board({"J1": ["X", "X"]})
    p.pad_nets.append(p.pad_nets[0].model_copy(update=dict(net_name="Y", pad_elem_id="other")))
    r = compare_protel_pins(p, _netlist({"A": [1, 2]}))
    assert not r["connectivity_match"] and r["connectivity_changed_pins"] == 2 and r["name_only_pins"] == 0


def test_same_name_but_missing_pin_cannot_pass():
    r = compare_protel_pins(_board({"J1": ["VCC", "VCC"]}), _netlist({"VCC": [1, 2, 3]}))
    assert not r["pins_match"] and not r["connectivity_match"]
    assert r["mismatches"] == 1 and r["connectivity_changed_pins"] == 3


def test_capped_rename_examples_do_not_truncate_counts():
    r = compare_protel_pins(_board({"J1": [f"X{i}" for i in range(24)]}),
                            _netlist({f"Y{i}": [i+1] for i in range(24)}))
    assert len(r["renamed_nets"]) == 20 and r["renamed_nets_count"] == r["name_only_pins"] == 24


@pytest.mark.parametrize("supply, state", [
    ("1V8_AON", "PASS"), ("3.3V_AON", "PASS"), ("3V3_SW", "REVIEW"),
    ("0V_AON", "HIGH"), ("3V3_ENABLE", "HIGH"), ("GND", "HIGH"),
])
def test_pullup_domain_and_evidence(supply, state):
    board = _board({"R44": ["SCL", supply], "C44": [supply, "GND"], "U4": [supply]})
    finding = _bus(board, state)
    if state == "HIGH":
        assert not finding.pullup_paths
    else:
        path, = finding.pullup_paths
        assert (path.net, path.ref, path.rail, path.ohms) == ("SCL", "R44", supply, 4700)
        assert path.needs_review == (state == "REVIEW")


@pytest.mark.parametrize("dnp", ["C4", "U4", "R4"])
def test_domain_requires_populated_parts(dnp):
    board = _board({"R4": ["SDA", "1V8_AON"], "C4": ["1V8_AON", "GND"], "U4": ["1V8_AON"]})
    next(c for c in board.sch_components if c.designator == dnp).not_fitted = True
    finding = _bus(board, "HIGH" if dnp == "R4" else "REVIEW")
    assert bool(finding.pullup_paths) == (dnp != "R4")


def test_bad_record_reports_location_only(tmp_path):
    from eprj3_eco_pilot.parser import parse_container_file

    path = tmp_path / "sensor.esch2"
    raw = b'\r\n{"type":"PART"}||{"name":"private"}{"type":"PART"}||{}|'
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="sensor.esch2:2") as err:
        parse_container_file(path)
    assert "private" not in str(err.value)
    assert path.read_bytes() == raw
