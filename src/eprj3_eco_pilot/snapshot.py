"""事务快照管理器：支持变更前自动备份与异常/违例原子回滚。"""

from __future__ import annotations

import os
import secrets
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


class EcoTransactionError(RuntimeError):
    """ECO 事务在校验失败或执行异常并完成回滚后抛出的错误。"""


def _io_path(path: Path) -> Path:
    """快照树可能超过 MAX_PATH。只在文件操作时使用规范化的 Win32 长路径。"""
    if os.name != "nt":
        return path
    name = str(path.resolve())
    if name.startswith(("\\\\?\\", "\\\\.\\")):
        return Path(name)
    if name.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + name[2:])
    return Path("\\\\?\\" + name)


def _restore_in_place(snap: Path, target: Path) -> None:
    """原位覆写恢复快照并清理快照外新增文件，避免 Windows 单文件被锁时先 rmtree 导致整盘被删空。"""
    target.mkdir(parents=True, exist_ok=True)
    snap_files: set[Path] = set()
    snap_dirs: set[Path] = set()
    first_err: OSError | None = None

    # 1) 先确保快照内所有目录与文件完整恢复到目标目录
    for item in sorted(snap.rglob("*")):
        rel = item.relative_to(snap)
        dst = target / rel
        if item.is_dir():
            snap_dirs.add(rel)
            dst.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            snap_files.add(rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(item, dst)
            except OSError as exc:
                if first_err is None:
                    first_err = exc

    # 2) 再按从深到浅顺序删除快照中不存在的多余文件/目录
    for existing in sorted(target.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        rel = existing.relative_to(target)
        try:
            if existing.is_file() or existing.is_symlink():
                if rel not in snap_files:
                    existing.unlink()
            elif existing.is_dir():
                if rel not in snap_dirs:
                    shutil.rmtree(existing)
        except OSError as exc:
            if first_err is None:
                first_err = exc

    if first_err is not None:
        raise first_err


class SnapshotManager:
    """负责 `.eprj3` 工程目录的快照创建与全量回滚。"""

    def __init__(self, snapshot_root: Path | None = None) -> None:
        self.snapshot_root = snapshot_root

    def create_snapshot(self, project_dir: Path, label: str = "eco") -> Path:
        """将工程目录完整拷贝至外部快照目录（不污染原工程文件夹）。"""
        src = project_dir.resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"待快照工程目录不存在: {src}")

        base_root = (self.snapshot_root or (src.parent / ".eco_snapshots")).resolve()
        # 严格禁止快照目录位于待备份工程目录自身内部，防止递归自拷贝与回滚自删
        if base_root == src or src in base_root.parents:
            raise ValueError(f"快照根目录不能位于工程目录内部: {base_root}")

        _io_path(base_root).mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        snap_dir = _io_path(base_root / f"{src.name}_{label}_{stamp}_{secrets.token_hex(4)}")
        shutil.copytree(_io_path(src), snap_dir)
        return snap_dir

    def restore_snapshot(self, snapshot_dir: Path, project_dir: Path) -> None:
        """从指定快照完整恢复工程目录，优先两阶段原子切换，遇 Windows 文件句柄锁降级原位恢复不毁盘。"""
        snap = snapshot_dir.resolve()
        target = project_dir.resolve()
        if not snap.is_dir():
            raise FileNotFoundError(f"快照目录不存在: {snap}")

        # 防止意外将工程快照放到工程自身内部导致自删除
        snap, target = _io_path(snap), _io_path(target)
        if target == snap or target in snap.parents or snap in target.parents:
            raise ValueError(f"快照目录不能位于工程目录内部: {snap}")

        if not target.exists():
            shutil.copytree(snap, target)
            return

        # 第一阶段：复制到同父目录暂存目录，再尝试原子目录交换
        token = secrets.token_hex(4)
        staging = target.parent / f".{target.name}_restore_{token}"
        backup = target.parent / f".{target.name}_old_{token}"
        try:
            shutil.copytree(snap, staging)
        except Exception:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            raise

        try:
            target.rename(backup)
        except OSError:
            # Windows 下目录内有文件句柄打开导致无法 rename 目录时，清理暂存并安全降级原位覆写
            shutil.rmtree(staging, ignore_errors=True)
            _restore_in_place(snap, target)
            return

        try:
            staging.rename(target)
        except Exception:
            # 若最终切换失败，立即把原目录复原避免丢失
            if not target.exists() and backup.exists():
                backup.rename(target)
            shutil.rmtree(staging, ignore_errors=True)
            raise
        else:
            shutil.rmtree(backup, ignore_errors=True)


@contextmanager
def eco_transaction(
    project_dir: Path,
    validator_fn: Callable[[Path], bool] | None = None,
    snapshot_root: Path | None = None,
    cleanup_on_success: bool = False,
) -> Iterator[Path]:
    """为 `.eprj3` 增量变更提供原子事务保护。

    进入上下文前创建快照；若内部代码块抛出异常/中断，或退出前 `validator_fn(project_dir)`
    返回 `False` / 抛出异常，均自动回滚工程目录至快照原状。
    """
    mgr = SnapshotManager(snapshot_root=snapshot_root)
    snap_dir = mgr.create_snapshot(project_dir, label="tx")
    try:
        yield snap_dir
        if validator_fn is not None:
            passed = validator_fn(project_dir)
            if not passed:
                raise EcoTransactionError("ECO 事务回归校验未通过，已触发自动回滚。")
    except BaseException as exc:
        mgr.restore_snapshot(snap_dir, project_dir)
        if not isinstance(exc, Exception):
            # KeyboardInterrupt / SystemExit 等系统中断完成回滚后原样重抛
            raise
        if isinstance(exc, EcoTransactionError):
            raise
        raise EcoTransactionError(f"ECO 执行异常，已回滚工程至快照 {snap_dir.name}: {exc}") from exc
    else:
        if cleanup_on_success and snap_dir.exists():
            shutil.rmtree(snap_dir, ignore_errors=True)
