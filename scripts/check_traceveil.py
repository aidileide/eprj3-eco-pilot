"""只读复核公开 GPS 工程的上拉路径。在 runs 下准备已知版本的分析副本。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from itertools import product
from pathlib import Path

os.environ["ECO_NO_DOTENV"] = "1"

from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.signoff import run_hardware_signoff

# https://github.com/Enter-tainer/gps_tracker/tree/aa18ab3edc19940b9052c5d96c7e41803d40d8a3
ROOT = Path(__file__).resolve().parents[1]
HASHES = {
    "nrf52840 gps tracker.eprj3": "5280c211adf808a0d0def55ef45aa04f4e085dfb53bc8df7ae7328153c64a152",
    "pcb/PCB1.epcb2": "ac0f24cac543bdcfe4d37a8641c3a938d2085318d82639b10aba4a4cf81c0cc9",
    "pcb/PCB_meshtastic nrf52840 prototype.epcb2": "179b116c4b5670774856c97ae8b13ec71e798c29d736a31a7e4dde5419dad994",
    "sch/TraceveilV2/AON.esch2": "29b97b3ce408e552ffef13c0ba21285d00c8b3f77c05cbb61fd9be1146dae85c",
    "sch/TraceveilV2/MCU.esch2": "c8f9a9ee372971ffd89ef863698cb8c86fe7e4611e72550c0f7f381e39ab382e",
    "sch/TraceveilV2/PWR.esch2": "adc06d918f89a366aaaf7fd91242cfb74bf1e90416689395acfeb4f588b76279",
    "sch/TraceveilV2/SW.esch2": "ab30b10fca93d0df10552a69a93eecc603ab0bc3e9a6ac68b887f4cf6c2b9a86",
    "sch/TraceveilV2/TraceveilV2.ecfg": "318daf6408d6d2adea9172f7f1cef1210c57bd862012a8ab9ca8f30e0e126580",
    "sch/v1-meshtastic-nrf52840/Sheet_1.esch2": "de68f92d9e88187b6a88735bfd5490de80f066190549ae57ca5df2834e30520d",
    "sch/v1-meshtastic-nrf52840/v1-meshtastic-nrf52840.ecfg": "0763c4be3f896894b271f5fb83b53556a24357040a280d4e062fa4b4719a43ac"
}
PAGE = "sch/TraceveilV2/MCU.esch2"
SAMPLE = ROOT / "runs/review-samples/TraceveilV2"
REFS = {"R2": "ACC_SCL", "R3": "ACC_SDA", "R8": "OLED_SCL", "R9": "OLED_SDA"}


def prepare(source: Path) -> None:
    """仅白名单文件。逐字节核对输入，绝不在原文件中自动纠错。"""
    files = {}
    for name, expected in HASHES.items():
        data = (source / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError(f"{name} 版本不匹配，停止准备副本")
        files[name] = data
    data = files[PAGE]
    offset = 454076
    files[PAGE] = data[:offset] + b"|\n" + data[offset:]
    if SAMPLE.exists():
        raise FileExistsError("分析目录已存在，不覆盖。直接省略 --prepare 复核已有副本")
    SAMPLE.mkdir(parents=True)
    for name, data in files.items():
        dest = SAMPLE / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as fp:
            fp.write(data)


def verify() -> list[dict]:
    """在内存中枚举四颗电阻的 DNP 状态。没有修改工程或调用外部模型。"""
    for name, sha in HASHES.items():
        if name == PAGE:
            sha = "6b224a922be55e4f76cd083031f9fd33a4b07a0d2282353ebb832c99258ccf61"
        if hashlib.sha256((SAMPLE / name).read_bytes()).hexdigest() != sha:
            raise ValueError(f"{name} 与分析样本不符")
    board = load_project(SAMPLE)
    parts = {p.designator: p for p in board.sch_components if p.designator in REFS}
    if set(parts) != set(REFS) or any(p.not_fitted for p in parts.values()):
        raise ValueError("四颗电阻的初始装配状态异常")
    rows = []
    for flags in product((False, True), repeat=len(REFS)):
        dnp = [r for r, off in zip(REFS, flags) if off]
        for ref, part in parts.items():
            part.not_fitted = ref in dnp
        result = run_hardware_signoff(board)
        item, = (f for f in result.findings if f.rule_id == "SIGNOFF-04")
        paths = {p.ref: (p.net, p.rail, p.ohms, p.needs_review) for p in item.pullup_paths}
        expected = {
            r: (n, "3.3V_SW" if n.startswith("OLED") else "3.3V_AON", 4700, n.startswith("OLED"))
            for r, n in REFS.items() if r not in dnp
        }
        missing = sorted(REFS[r] for r in dnp if r in {"R2", "R3"})
        if (paths != expected or len(paths) != len(item.pullup_paths)
                or set(item.nets) != set(missing) | {"OLED_SCL", "OLED_SDA"}
                or item.severity != ("HIGH" if missing else "REVIEW") or item.auto_fixes):
            raise ValueError(f"未装配 {dnp} 时结论偏离预期，请检查 {item.model_dump()}")
        rows.append(dict(dnp=dnp, paths={r: p[0] for r, p in paths.items()}, missing=missing,
                         severity=item.severity, detail=item.detail))
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", type=Path, help="指定原始工程目录，创建单独的分析副本")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.prepare)
    print(json.dumps(verify(), indent=2, ensure_ascii=False))
