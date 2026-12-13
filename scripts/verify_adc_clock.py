"""复验 LoadTap 的 MCP 发现、连续窗口、离散档位、速率冲突和可选 ngspice 读数。"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from eprj3_eco_pilot.mcp_server import handle_jsonrpc_message
from verify_adc_sampling import check_log

ROOT = Path(__file__).resolve().parents[1]
CLOCK = dict(adc_clock_hz=12_000_000, conversion_cycles=12.5,
             sample_cycles=[1.5, 7.5, 13.5, 28.5, 41.5, 55.5, 71.5, 239.5])


def call(folder: Path, name: str, **arguments) -> dict:
    msg = dict(jsonrpc="2.0", id=1, method="tools/call",
               params=dict(name=name, arguments=dict(project_dir=str(folder), **arguments)))
    response = handle_jsonrpc_message(msg)
    if not response or "error" in response or response["result"].get("isError"):
        raise ValueError(f"{folder.name} 调用 {name} 失败")
    return json.loads(response["result"]["content"][0]["text"])


def verify(folder: Path, out: Path, simulator: str | None, check_logs: bool) -> dict:
    network, = call(folder, "discover_dividers")["rows"]
    if network["status"] != "choose_load" or "R45" not in network["load_choices"]:
        raise ValueError("实验板与预期拓扑不符")
    # 负载、目标、模拟参数和允许的时钟档位是实验输入，网络名和阻值由工程解析提供。
    spec = dict(tap=network["tap"], load_ref="R45", vin=5, target=2, percent=2,
                bits=12, reference_v=3.3, sample_pf=12, switch_ohm=1000)
    continuous = call(folder, "plan_adc_sampling", **spec, acquisition_ns=500)
    report = call(folder, "plan_adc_clock", **spec, **CLOCK, min_rate_sps=600000)
    faster = call(folder, "plan_adc_clock", **spec, **CLOCK, min_rate_sps=600001)
    if continuous["decision"] != "no_solution" or continuous["timing_trial"]["acquisition_ns"] != 504:
        raise ValueError("连续窗口对照结果有变动")
    selected = report["selected"]
    expected = "propose" if folder.name == "LoadTap-checked" else "keep"
    if (not selected or selected["acquisition_ns"] != 625 or selected["sample_cycles"] != 7.5
            or selected["rate_sps"] != 600000 or report["decision"] != expected
            or faster["decision"] != "no_solution" or faster["selected"] is not None):
        raise ValueError("离散档位或速率验证失败")
    plan = selected["plan"]
    if expected == "propose" and (selected["designator"], selected["ohm"]) != ("R81", 9100):
        raise ValueError("原板改阻方案有变动")
    readings = measure(out / (folder.name + ".cir"), plan, simulator, check_logs)
    return dict(board=folder.name, network=network["tap"], continuous_trial_ns=504, selected_cycles=7.5,
                selected_ns=625, decision=report["decision"], higher_rate=faster["decision"],
                rows=report["rows"], readings=readings)


def measure(deck: Path, plan: dict, simulator: str | None, check_logs: bool) -> list[dict]:
    log = deck.with_suffix(".cir.log")
    data = plan["transient_spice"].encode("ascii")
    if check_logs:
        if deck.read_bytes() != data:
            raise ValueError("瞬态网表已变动，请重跑仿真")
    else:
        deck.write_bytes(data)
    if simulator:
        result = subprocess.run([simulator, "-n", "-b", str(deck.resolve())], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, check=True, timeout=30)
        log.write_bytes(result.stdout)
    return check_log(log.read_text(encoding="utf8", errors="replace"), plan) if simulator or check_logs else []


def verify_tolerance(folder: Path, out: Path, simulator: str | None, check_logs: bool) -> dict:
    """分别复现低频端的吞吐量缺口和高频端的半 LSB 越界。"""
    network, = call(folder, "discover_dividers")["rows"]
    if network["status"] != "choose_load" or "R45" not in network["load_choices"]:
        raise ValueError("请复核实验板输出及负载")
    spec = dict(tap=network["tap"], load_ref="R45", vin=5, target=2, percent=2,
                bits=12, reference_v=3.3, sample_pf=12, switch_ohm=1000)
    edge = call(folder, "plan_adc_clock", **spec, **CLOCK, min_rate_sps=600000, clock_tolerance_ppm=50)
    speed = edge["rows"][1]
    if edge["selected"] or speed["rate_margin_sps"] != -30 or speed["rate_ok"]:
        raise ValueError("低频端应比要求每秒少 30 次")

    # 放大时钟偏差以复现实验边界，采样电容取另一组实验参数。
    spec["sample_pf"] = 14.8
    nominal = call(folder, "plan_adc_clock", **spec, **CLOCK, min_rate_sps=450000)
    corners = call(folder, "plan_adc_clock", **spec, **CLOCK, min_rate_sps=450000, clock_tolerance_ppm=10000)
    original, selected = nominal["selected"], corners["selected"]
    if (not original or original["sample_cycles"] != 7.5 or not selected or selected["sample_cycles"] != 13.5
            or selected["acquisition_ns"] != 13.5e9 / 12120000 or selected["rate_sps"] != 11880000 / 26):
        raise ValueError("时钟上下界对应的采集时间、速率或档位与预期不符")
    # 独立指定最高频率下原档的时间，保留失败网表用于仿真，不能将它当成建议。
    short = call(folder, "plan_adc_sampling", **spec, acquisition_ns=7.5e9 / 12120000)
    if short["decision"] != "no_solution" or corners["rows"][1]["feasible"]:
        raise ValueError("高频端原档应不满足采集条件")
    plans = {"nominal": original["plan"], "fast-short": short, "fast-selected": selected["plan"]}
    readings = {key: measure(out / f"{folder.name}-{key}.cir", plan, simulator, check_logs)
                for key, plan in plans.items()}
    return dict(board=folder.name, shortfall_sps=-speed["rate_margin_sps"],
                clock_bounds_hz=corners["clock_bounds_hz"], nominal_cycles=original["sample_cycles"],
                selected_cycles=selected["sample_cycles"], decision=corners["decision"],
                rate_sps=selected["rate_sps"], readings=readings)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tolerance", action="store_true", help="额外核对时钟偏差和两端的约束")
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--ngspice")
    options.add_argument("--check-logs", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    reports = [verify(ROOT / "eval" / board, args.out, args.ngspice, args.check_logs)
               for board in ("LoadTap-checked", "LoadTap-verified")]
    (args.out / "clock.json").write_text(json.dumps(reports, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    for row in reports:
        print(row["board"], row["decision"], row["selected_cycles"], row["selected_ns"],
              row["higher_rate"], len(row["readings"]))
    if args.tolerance:
        cases = [verify_tolerance(ROOT / "eval" / row["board"], args.out, args.ngspice, args.check_logs)
                 for row in reports]
        (args.out / "tolerance.json").write_text(json.dumps(cases, indent=2, ensure_ascii=False) + "\n",
                                                encoding="utf8")
        for case in cases:
            print(case["board"], case["shortfall_sps"], case["nominal_cycles"], case["selected_cycles"],
                  sum(map(len, case["readings"].values())))
