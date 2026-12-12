from pathlib import Path

import pytest

from eprj3_eco_pilot.agents.orchestrator import _prepare_work_project
from eprj3_eco_pilot.snapshot import SnapshotManager


def test_long_snapshot_and_rollback(tmp_path):
    project = tmp_path / "原始工程"
    project.mkdir()
    item = project / "a.esch2"
    item.write_bytes(b"original")
    # Deep copies on Windows must work even with MAX_PATH still enabled.
    root = tmp_path / ("导出" * 36) / ("样板" * 34) / ("备份" * 34)
    manager = SnapshotManager(root)
    snapshot = manager.create_snapshot(project, "tx")
    assert len(str(snapshot)) > 260
    assert (snapshot / item.name).read_bytes() == b"original"
    item.write_bytes(b"modified")
    manager.restore_snapshot(snapshot, project)
    assert item.read_bytes() == b"original"


def test_work_copy_never_clears_previous_results_or_ancestor(tmp_path: Path):
    source = tmp_path / "project"
    source.mkdir()
    (source / "board.eprj3").write_text("v1")
    dest = tmp_path / "work"
    assert _prepare_work_project(source, dest) == dest.resolve()
    (dest / "notes.txt").write_text("owned")
    (source / "board.eprj3").write_text("v2")
    result = _prepare_work_project(source, dest)
    assert result != dest and result.parent == dest.parent.resolve()
    assert (result / "board.eprj3").read_text() == "v2"
    assert (dest / "notes.txt").read_text() == "owned"
    assert (dest / "board.eprj3").read_text() == "v1"
    for path in (source.parent, source / "recursive"):
        with pytest.raises(ValueError, match="互相包含"):
            _prepare_work_project(source, path)
    assert (source / "board.eprj3").read_text() == "v2"
