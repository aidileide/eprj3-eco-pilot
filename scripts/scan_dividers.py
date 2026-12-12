"""只读扫描一个或多个工程。默认输出统计，使用 --details 在本机查看网络和阻断原因。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from eprj3_eco_pilot.discovery import discover_dividers
from eprj3_eco_pilot.parser import load_project


def inspect(folder: Path, details: bool) -> dict:
    project = load_project(folder)
    scan = discover_dividers(project)
    report = dict(project=folder.name, parts=len(project.pcb_components),
                  pages=len(project.sch_files), nets=scan["scanned_nets"],
                  counts=scan["counts"], all_candidates=scan["candidates"])
    if details:
        report.update(rows=scan["rows"], scope=scan["scope"])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", type=Path, nargs="+", help="含 .eprj3 文件的工程目录")
    parser.add_argument("--details", action="store_true", help="输出网络名、位号及复核原因")
    args = parser.parse_args()
    print(json.dumps([inspect(p, args.details) for p in args.projects], ensure_ascii=False, indent=2))
