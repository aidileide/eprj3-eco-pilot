"""事务快照管理器：支持变更前自动备份与异常/违例原子回滚。"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


class EcoTransactionError(RuntimeError):
    """ECO 事务在校验失败或执行异常并完成回滚后抛出的错误。"""


class SnapshotManager:
    """负责 `.eprj3` 工程目录的快照创建与全量回滚。"""

    def __init__(self, snapshot_root: Path | None = None) -> None:
        self.snapshot_root = snapshot_root

    def create_snapshot(self, project_dir: Path, label: str = "eco") -> Path:
        """将工程目录完整拷贝至外部快照目录（不污染原工程文件夹）。"""
        src = project_dir.resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"待快照工程目录不存在: {src}")

        base_root = self.snapshot_root or (src.parent / ".eco_snapshots")
        base_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        snap_dir = base_root / f"{src.name}_{label}_{stamp}"
        shutil.copytree(src, snap_dir)
        return snap_dir

    def restore_snapshot(self, snapshot_dir: Path, project_dir: Path) -> None:
        """从指定快照完整恢复工程目录，保证字节级回到改版前状态。"""
        snap = snapshot_dir.resolve()
        target = project_dir.resolve()
        if not snap.is_dir():
            raise FileNotFoundError(f"快照目录不存在: {snap}")

        # 防止意外将工程快照放到工程自身内部导致自删除
        if target in snap.parents:
            raise ValueError(f"快照目录不能位于工程目录内部: {snap}")

        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(snap, target)


@contextmanager
def eco_transaction(
    project_dir: Path,
    validator_fn: Callable[[Path], bool] | None = None,
    snapshot_root: Path | None = None,
    cleanup_on_success: bool = False,
) -> Iterator[Path]:
    """为 `.eprj3` 增量变更提供原子事务保护。

    进入上下文前创建快照；若内部代码块抛出异常，或退出前 `validator_fn(project_dir)`
    返回 `False` / 抛出异常，均自动回滚工程目录至快照原状并抛出 `EcoTransactionError`。
    """
    mgr = SnapshotManager(snapshot_root=snapshot_root)
    snap_dir = mgr.create_snapshot(project_dir, label="tx")
    try:
        yield snap_dir
        if validator_fn is not None:
            passed = validator_fn(project_dir)
            if not passed:
                raise EcoTransactionError("ECO 事务回归校验未通过，已触发自动回滚。")
    except Exception as exc:
        mgr.restore_snapshot(snap_dir, project_dir)
        if isinstance(exc, EcoTransactionError):
            raise
        raise EcoTransactionError(f"ECO 执行异常，已回滚工程至快照 {snap_dir.name}: {exc}") from exc
    else:
        if cleanup_on_success and snap_dir.exists():
            shutil.rmtree(snap_dir, ignore_errors=True)
