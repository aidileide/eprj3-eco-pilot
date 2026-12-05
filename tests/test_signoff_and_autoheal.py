"""投产前 10 项电路排雷、基础库降本自愈与 5 块官方真板零误报体检测试。"""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.cli import app
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.signoff import run_hardware_signoff

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE0_DIR = REPO_ROOT / "examples" / "case0-tapeout-rescue-autoheal" / "buggy_board"
CLEAN_BREATH_DIR = REPO_ROOT / "examples" / "_fixtures" / "breath555-clean"
RA6E2_DIR = REPO_ROOT / "examples" / "case1-ra6e2-mcu-devboard" / "board"
EPRJ3_EXAMPLE_DIR = REPO_ROOT / "examples" / "case2-official-eprj3-rollback" / "board"
KICAD_MIGRATED_DIR = REPO_ROOT / "examples" / "case3-kicad-migrated-audit" / "board"
FOUR_LAYER_DIR = REPO_ROOT / "examples" / "case4-4layer-294part-audit" / "board"


def test_clean_boards_have_zero_critical_false_positives() -> None:
    """校验 555 标准板、官方 RA6E2、官方 eprj3-example、KiCad 迁移板与 4 层板均无虚假致命误报及错跨封装替换。"""
    rep_555 = run_hardware_signoff(load_project(CLEAN_BREATH_DIR))
    assert rep_555.critical_count == 0
    assert rep_555.health_score == 100
    assert rep_555.total_potential_savings_rmb == 0.0

    rep_ra = run_hardware_signoff(load_project(RA6E2_DIR))
    assert rep_ra.critical_count == 0
    assert rep_ra.high_count == 0
    assert len(rep_ra.cost_optimizations) == 4
    assert rep_ra.total_potential_savings_rmb == 80.0

    rep_ex = run_hardware_signoff(load_project(EPRJ3_EXAMPLE_DIR))
    assert rep_ex.critical_count == 0
    assert rep_ex.cost_optimizations == []  # 0201 封装绝不跨档推荐为 0603

    rep_kc = run_hardware_signoff(load_project(KICAD_MIGRATED_DIR))
    assert rep_kc.critical_count == 0
    assert rep_kc.total_potential_savings_rmb == 0.0  # 未绑定料号不虚构省钱金额

    rep_4l = run_hardware_signoff(load_project(FOUR_LAYER_DIR))
    assert rep_4l.critical_count == 0
    assert rep_4l.high_count == 0
    assert rep_4l.health_score == 95


def test_case0_detects_hidden_bugs_and_autoheals_to_100(tmp_path: Path) -> None:
    """验证 Case 0 带雷板精准抓出 3 项 DRC 漏报致命雷与 4 组扩展库陷阱，一键自愈至 100 分且 40/40 零偏移。"""
    buggy_proj = load_project(CASE0_DIR)
    rep_before = run_hardware_signoff(buggy_proj)
    assert rep_before.health_score == 27
    assert rep_before.critical_count == 3
    assert len(rep_before.cost_optimizations) == 4
    assert rep_before.total_potential_savings_rmb == 80.0
    assert rep_before.extended_fee_before_rmb == 240.0
    assert len(rep_before.recommended_actions) == 11

    res = EcoMultiAgentOrchestrator().run(
        EcoRequest(
            project_dir=CASE0_DIR,
            instruction="投产前排雷与成本自愈：检出全部传统 DRC 漏报的致命设计雷并把扩展库阻容自动平替为嘉立创基础库，锁定全部 PCB 器件零漂移",
            target_designators=["R1", "R2", "R3", "R9"],
            live_eda=False,
            work_dir=tmp_path / "heal_work",
            out_dir=tmp_path / "heal_out",
        )
    )
    assert res.status == "PASSED"
    assert res.success is True
    assert len(res.constraint_lock.locked_designators) == 40
    assert res.eco_diff.passed_regression is True
    assert res.eco_diff.moved_pcb_components == []
    assert res.signoff_before is not None and res.signoff_after is not None
    assert res.signoff_before.health_score == 27
    assert res.signoff_after.health_score == 100
    assert res.signoff_after.critical_count == 0
    assert res.bom_before.estimated_extended_fee_rmb == 240.0
    assert res.bom_after is not None and res.bom_after.estimated_extended_fee_rmb == 160.0

    healed = load_project(res.work_project_dir)
    by_des = {c.designator: c for c in healed.sch_components if not c.is_power_or_port and c.designator}
    assert by_des["R1"].lcsc_part == "C23186"
    assert by_des["R2"].lcsc_part == "C23186"
    assert by_des["R3"].lcsc_part == "C23162"
    assert by_des["R9"].lcsc_part == "C23138"
    assert by_des["R8"].lcsc_part == "C25803"
    assert by_des["C3"].lcsc_part == "C14663"
    assert by_des["C6"].lcsc_part == "C57112"
    assert by_des["R4"].lcsc_part == "C21190"


def test_cli_signoff_command() -> None:
    """验证 eco-pilot signoff 命令可正常运行并输出健康分及立省换料费摘要。"""
    runner = CliRunner()
    res = runner.invoke(app, ["signoff", str(CASE0_DIR)])
    assert res.exit_code == 0
    assert "27/100" in res.stdout
    assert "80" in res.stdout
