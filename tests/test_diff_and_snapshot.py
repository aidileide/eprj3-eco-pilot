"""测试三端 ECO Diff 计算、增量属性修改与事务快照异常自动回滚。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, find_lceda_executable
from eprj3_eco_pilot.diff import compute_eco_diff, render_eco_diff_markdown
from eprj3_eco_pilot.graph import verify_constraint_locks
from eprj3_eco_pilot.models import ConstraintLock
from eprj3_eco_pilot.parser import load_project, update_component_attr_in_sch
from eprj3_eco_pilot.snapshot import EcoTransactionError, eco_transaction

BASELINE_DIR = Path(__file__).resolve().parents[1] / "examples" / "case1-blink-baseline"


def _snapshot_tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_incremental_sch_edit_preserves_locks_and_passes_format_validate(tmp_path: Path) -> None:
    """修改 R1 属性后，J1/D1 保持 0 偏移、ECO Diff 准确，且仍通过严格 format validate。"""
    work_dir = tmp_path / "case1-eco"
    shutil.copytree(BASELINE_DIR, work_dir)
    before = load_project(BASELINE_DIR)

    # 修改已有 Name ATTR，同时新增 Value ATTR
    update_component_attr_in_sch(work_dir, "R1", "Name", "1k_0603")
    update_component_attr_in_sch(work_dir, "R1", "Value", "1k")

    after = load_project(work_dir)
    lock = ConstraintLock(lock_board_outline=True, locked_designators=["J1", "D1", "R1"])
    report = compute_eco_diff(before, after, lock=lock)

    assert report.passed_regression is True
    assert report.board_outline_changed is False
    assert report.moved_pcb_components == []
    assert any(m.designator == "R1" and "name" in m.changes for m in report.modified_components)

    md = render_eco_diff_markdown(report)
    assert "通过 (PASSED)" in md
    assert "`R1`" in md

    if find_lceda_executable() is not None:
        bridge = LcedaCliBridge()
        summary = bridge.validate_project_files(work_dir, lenient=False)
        assert summary.all_passed is True, f"增量修改后未通过 format validate: {summary}"
        assert summary.total_errors == 0


def test_eco_transaction_auto_rollback_on_lock_violation(tmp_path: Path) -> None:
    """当 ECO 操作破坏了锁定器件坐标或板框时，事务应自动完整回滚工程目录。"""
    work_dir = tmp_path / "case1-rollback"
    snap_root = tmp_path / "snaps"
    shutil.copytree(BASELINE_DIR, work_dir)

    baseline_proj = load_project(work_dir)
    bytes_before = _snapshot_tree_bytes(work_dir)
    lock = ConstraintLock(lock_board_outline=True, locked_designators=["J1"])

    def _validate_locks(proj_path: Path) -> bool:
        after_proj = load_project(proj_path)
        return len(verify_constraint_locks(baseline_proj, after_proj, lock)) == 0

    with pytest.raises(EcoTransactionError):
        with eco_transaction(work_dir, validator_fn=_validate_locks, snapshot_root=snap_root):
            # 1) 先正常改一个原理图属性
            update_component_attr_in_sch(work_dir, "R1", "Name", "470R")
            # 2) 再违规破坏锁定接插件 J1 的 PCB Y 坐标
            epcb = work_dir / "pcb" / "PCB1.epcb2"
            j1_id = next(c.record_id for c in baseline_proj.pcb_components if c.designator == "J1")
            out_lines: list[str] = []
            for line in epcb.read_text(encoding="utf-8").splitlines():
                head_s, rest = line.split("||", 1)
                head = json.loads(head_s)
                if head.get("type") == "COMPONENT" and head.get("id") == j1_id:
                    body = json.loads(rest[:-1] if rest.endswith("|") else rest)
                    body["y"] = float(body["y"]) - 50.0
                    line = head_s + "||" + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "|"
                out_lines.append(line)
            epcb.write_bytes(("\n".join(out_lines) + "\n").encode("utf-8"))

    bytes_after = _snapshot_tree_bytes(work_dir)
    assert bytes_after == bytes_before, "触发锁违例后工程目录未能字节级回滚！"
