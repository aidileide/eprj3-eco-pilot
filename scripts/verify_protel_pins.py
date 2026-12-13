"""只读核对原理图 Protel2 网表和 PCB 联网引脚。退出码 0 为引脚匹配，1 为差异，2 为格式或输入错误。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from eprj3_eco_pilot.netlist import compare_protel_pins
from eprj3_eco_pilot.parser import load_project


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_dir", type=Path, help="包含单块 PCB 的本地工程目录")
    parser.add_argument("netlist", type=Path, help="嘉立创客户端导出的 Protel2 原理图网表")
    args = parser.parse_args()
    try:
        project = load_project(args.project_dir)
        report = compare_protel_pins(project, args.netlist.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["pins_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
