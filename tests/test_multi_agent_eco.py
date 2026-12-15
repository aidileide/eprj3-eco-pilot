"""4-Agent 协作硬件 ECO 引擎、5 块独立真板工业基准回归与 CLI 命令集成测试。"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from eprj3_eco_pilot.cases import discover_cases, run_case_spec
from eprj3_eco_pilot.cli import app
from eprj3_eco_pilot.parser import load_project


def test_discover_and_run_all_five_distinct_board_cases(tmp_path: Path) -> None:
    """串行执行五大独立硬件基准用例（Case0 自愈 / Case1 RA6E2 降本 / Case2 eprj3-example 回滚 / Case3 KiCad 迁移 / Case4 4 层大板）。"""
    specs = discover_cases()
    assert [s.case_id for s in specs] == [
        "case6-indusdrive-4layer-power",
        "case7-edgesense-s3-4layer-pd",
        "case0-tapeout-rescue-autoheal",
        "case1-ra6e2-mcu-devboard",
        "case2-official-eprj3-rollback",
        "case3-kicad-migrated-audit",
        "case4-4layer-294part-audit",
        "case5-agent-semantic-eco",
    ]
    det_specs = discover_cases(deterministic_only=True)
    assert len(det_specs) == 7

    results = {}
    for spec in det_specs:
        res, matched = run_case_spec(spec, live_eda=False, out_dir=tmp_path)
        assert matched, f"{spec.case_id} 未达预期状态：expected={spec.expected_status}, actual={res.status}"
        assert (tmp_path / spec.case_id / "eco_report.md").exists()
        assert (tmp_path / spec.case_id / "eco_run_result.json").exists()
        results[spec.case_id] = res

    # Case 5 在纯规则引擎下如实判定为不支持开放语义推导（不乱改工程，matched=False）
    case5_spec = next(s for s in specs if s.case_id == "case5-agent-semantic-eco")
    res_c5_det, matched_c5_det = run_case_spec(case5_spec, provider="deterministic", live_eda=False, out_dir=tmp_path)
    assert matched_c5_det is False
    assert len(res_c5_det.eco_diff.modified_components) == 0

    # Case 1: 地奇星 RA6E2 官方开发板 — 4 组 0402 扩展库平替为 Basic Part (立省 ¥80) 且 35 颗器件零漂移
    c1 = results["case1-ra6e2-mcu-devboard"]
    assert c1.status == "PASSED"
    assert c1.rollback_triggered is False
    assert c1.signoff_before is not None and c1.signoff_before.health_score == 87
    assert c1.signoff_after is not None and c1.signoff_after.health_score == 100
    assert c1.bom_before.estimated_extended_fee_rmb == 240.0
    assert c1.bom_after is not None and c1.bom_after.estimated_extended_fee_rmb == 160.0
    updated = load_project(c1.work_project_dir)
    ra_by_des = {c.designator: c for c in updated.sch_components if not c.is_power_or_port and c.designator}
    assert ra_by_des["R8"].lcsc_part == "C25744"
    assert ra_by_des["C2"].lcsc_part == "C1525"
    assert ra_by_des["C1"].lcsc_part == "C52923"
    assert ra_by_des["C10"].lcsc_part == "C1554"
    assert len(c1.eco_diff.moved_pcb_components) == 0

    # Case 2: 官方 eprj3-example — 物理约束锁阻断 L1 移位与缩框，全目录 SHA-256 100% 字节级复原
    c2 = results["case2-official-eprj3-rollback"]
    assert c2.status == "ROLLED_BACK"
    assert c2.rollback_triggered is True
    assert c2.rollback_verified is True
    assert c2.sha256_before == c2.sha256_after
    assert len(c2.sha256_after) == 8
    assert c2.eco_diff.board_outline_changed is True
    assert len(c2.eco_diff.moved_pcb_components) == 1
    assert len(c2.eco_diff.lock_violations) >= 1

    # Case 3: 官方 KiCad 迁移工程 — 1-hop 收敛至 [C1, R2]，基线 format validate 误差零新增
    c3 = results["case3-kicad-migrated-audit"]
    assert c3.status == "PASSED"
    assert c3.impact.affected_designators == ["C1", "R2"]
    assert c3.client_verify.format_after_lenient_errors <= c3.client_verify.format_before_lenient_errors

    # Case 4: 验证 294 器件 4 层板只读审计收敛与 format validate 回归通过
    c4 = results["case4-4layer-294part-audit"]
    assert c4.status == "PASSED"
    assert c4.bom_before.total_parts == 294
    assert len(c4.constraint_lock.locked_designators) == 294
    loaded_json = json.loads((tmp_path / "case4-4layer-294part-audit" / "eco_run_result.json").read_text(encoding="utf-8"))
    assert loaded_json["status"] == "PASSED"


def test_cli_help_and_providers() -> None:
    """检查 CLI 子命令（eco / run-cases / studio / providers）均已注册可用。"""
    runner = CliRunner()
    res_help = runner.invoke(app, ["--help"])
    assert res_help.exit_code == 0
    for cmd in ("doctor", "inspect", "impact", "diff", "validate", "providers", "signoff", "eco", "run-cases", "studio"):
        assert cmd in res_help.stdout

    res_prov = runner.invoke(app, ["providers"])
    assert res_prov.exit_code == 0
    assert "deepseek" in res_prov.stdout
    assert "openai" in res_prov.stdout
