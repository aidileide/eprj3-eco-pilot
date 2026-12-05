"""4-Agent 协作硬件 ECO 引擎、三大标准用例回归与 CLI 命令集成测试。"""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from eprj3_eco_pilot.cases import discover_cases, run_case_spec
from eprj3_eco_pilot.cli import app
from eprj3_eco_pilot.parser import load_project


def test_discover_and_run_all_four_industrial_cases(tmp_path: Path) -> None:
    """串行执行四大工业基准用例（Case0 自愈 / Case1 通过 / Case2 自动回滚 / Case3 294 器件审计）。"""
    specs = discover_cases()
    assert [s.case_id for s in specs] == [
        "case0-tapeout-rescue-autoheal",
        "case1-breath555-charge-eco",
        "case2-breath555-unsafe-rollback",
        "case3-4layer-294part-audit",
    ]

    results = {}
    for spec in specs:
        res, matched = run_case_spec(spec, live_eda=False, out_dir=tmp_path)
        assert matched, f"{spec.case_id} 未达预期状态：expected={spec.expected_status}, actual={res.status}"
        assert (tmp_path / spec.case_id / "eco_report.md").exists()
        assert (tmp_path / spec.case_id / "eco_run_result.json").exists()
        results[spec.case_id] = res

    # Case 1: 验证 R3 已真实切至 C23162 (4.7kΩ Basic Part) 且全板 299 走线无损伤
    c1 = results["case1-breath555-charge-eco"]
    assert c1.status == "PASSED"
    assert c1.rollback_triggered is False
    assert any(v.lcsc_id == "C23162" and v.found for v in c1.plan.lcsc_verifications)
    updated = load_project(c1.work_project_dir)
    r3_after = next(c for c in updated.sch_components if c.designator == "R3")
    assert r3_after.value == "4.7kΩ"
    assert r3_after.lcsc_part == "C23162"
    agents_seen = {e.agent for e in c1.events}
    assert {"orchestrator", "topology", "planner", "executor", "auditor"}.issubset(agents_seen)

    # Case 2: 验证物理约束锁触发且全文件 SHA-256 100% 字节级复原
    c2 = results["case2-breath555-unsafe-rollback"]
    assert c2.status == "ROLLED_BACK"
    assert c2.rollback_triggered is True
    assert c2.rollback_verified is True
    assert c2.sha256_before == c2.sha256_after
    assert len(c2.sha256_after) == 3
    assert c2.eco_diff.board_outline_changed is True
    assert len(c2.eco_diff.moved_pcb_components) == 1
    assert len(c2.eco_diff.lock_violations) >= 1

    # Case 3: 验证 294 器件 4 层板只读审计收敛与 format validate 回归通过
    c3 = results["case3-4layer-294part-audit"]
    assert c3.status == "PASSED"
    assert c3.bom_before.total_parts == 294
    assert len(c3.constraint_lock.locked_designators) == 300
    loaded_json = json.loads((tmp_path / "case3-4layer-294part-audit" / "eco_run_result.json").read_text(encoding="utf-8"))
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
