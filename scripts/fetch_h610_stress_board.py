"""一键拉取嘉立创官方 H610-eprj3 电脑主板压测工程（约 93 MB，20+ 页原理图 + 完整主板 PCB）。

该工程体积较大，不直接纳入 Git 仓库；运行本脚本下载至 `runs/local_boards/H610-eprj3` 后，
即可在 EPRJ3-ECO-Pilot Studio 顶栏切换器底部「打开本地任意 .eprj3 目录」中直接打开体验。
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TARGET_DIR = REPO_ROOT / "runs" / "local_boards" / "H610-eprj3"


def main() -> None:
    TARGET_DIR.parent.mkdir(parents=True, exist_ok=True)
    if TARGET_DIR.exists():
        print(f"目标目录已存在: {TARGET_DIR}")
        return

    with tempfile.TemporaryDirectory() as tmp:
        clone_dir = Path(tmp) / "easyeda-viewer"
        subprocess.run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--filter=blob:none",
                "--sparse",
                "https://github.com/easyeda/easyeda-viewer.git",
                str(clone_dir),
            ],
            check=True,
        )
        subprocess.run(
            ["git", "-C", str(clone_dir), "sparse-checkout", "set", "samples/H610-eprj3"],
            check=True,
        )
        src = clone_dir / "samples" / "H610-eprj3"
        shutil.copytree(src, TARGET_DIR)

    print(f"已下载官方 H610 主板工程至: {TARGET_DIR}")


if __name__ == "__main__":
    main()
