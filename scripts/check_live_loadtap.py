"""Optional integration test with a local EasyEDA Pro client and a fresh copy of LoadTap."""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
from pathlib import Path

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge
from eprj3_eco_pilot.divider_dc import ADCRequest, plan_dc
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.discovery import discover_dividers

SOURCE = Path(__file__).resolve().parents[1] / "eval" / "LoadTap-checked"


def hashes(path: Path) -> dict[str, str]:
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in path.rglob("*") if p.is_file()}


def check(out: Path) -> dict:
    bridge = LcedaCliBridge()
    doctor = bridge.doctor()
    if not (doctor.get("connected") and doctor.get("versionMatch")):
        raise RuntimeError("请先启动匹配版本的嘉立创 EDA 专业版客户端")
    if bridge.mode_query().get("mode") not in ("OFFLINE", "HALF_OFFLINE"):
        raise RuntimeError("此测试仅使用本地工程和离线或半离线模式")
    if out.resolve().is_relative_to(SOURCE.resolve()):
        raise ValueError("输出目录必须与原板隔离")
    out.mkdir(exist_ok=True, parents=True)
    run = Path(tempfile.mkdtemp(prefix="loadtap-", dir=out))
    before = hashes(SOURCE)
    original = load_project(SOURCE)
    scan = discover_dividers(original)
    # 仅在这块独立验证板上执行。负载身份和设计约束由实验给定，改哪颗由求解器决定。
    if len(scan["rows"]) != 1 or scan["rows"][0]["status"] != "choose_load":
        raise RuntimeError("原板没有可核对的唯一带载分压网络")
    tap = scan["rows"][0]["tap"]
    spec = dict(vin=5, target=2, percent=2, tap=tap, load_ref="R45",
                bits=12, reference_v=3.3, sample_pf=12, switch_ohm=1000)
    plan = plan_dc(original, ADCRequest(**spec, acquisition_ns=600))
    if plan["decision"] != "propose" or plan["feasible"] != 1 or plan["unchecked_refs"]:
        raise RuntimeError("未取得引脚证据完整的唯一候选")
    change = plan["candidate"]
    ref, ohms = change["designator"], change["ohm"]
    try:
        result = EcoMultiAgentOrchestrator(bridge=bridge).run(EcoRequest(
            project_dir=SOURCE, work_dir=run / "board", out_dir=run / "report",
            instruction=f"将 {ref} 的电阻改为 {ohms}R。", target_designators=[ref],
            live_eda=True, keep_window_open=False, run_ai_review=False,
        ))
    finally:
        if hashes(SOURCE) != before:
            raise RuntimeError("原始板件发生变化")
    v = result.client_verify
    failures = [a.detail for a in result.electrical_audits if not a.passed]
    if not result.success or v.pcb_imported is not True or not v.executed_live:
        raise RuntimeError(f"{result.status} {failures} {v.execution_errors}")
    if v.format_status != "CHECKED" or result.verification.get("code") != "LIVE_VERIFIED":
        raise RuntimeError("未取得格式和实机核对证据")
    pins = v.netlist_check or {}
    if not pins.get("pins_match") or pins.get("matched") != 10 or not pins.get("connectivity_match"):
        raise RuntimeError("LoadTap 的十个联网引脚未通过严格网表比对")
    if (v.sch_drc_passed is not True or v.pcb_drc_passed is not True
            or v.sch_drc_count != 0 or v.pcb_drc_count != 0):
        raise RuntimeError("未取得双端零错误 DRC 证据")
    if bridge.active_sessions_for_project(result.work_project_dir):
        raise RuntimeError("测试会话未关闭")
    checked = bridge.validate_project_files(result.work_project_dir, lenient=False)
    if checked.total_files != 2 or not checked.all_passed:
        raise RuntimeError("最终板件格式复查失败")
    project = load_project(result.work_project_dir)
    decisions = {}
    for ns in (500, 600):
        req = ADCRequest(**spec, acquisition_ns=ns)
        report = plan_dc(project, req)
        if report["upper"] != "R81" or report["upper_ohm"] != 9100:
            raise RuntimeError("R81 阻值与预期不符")
        decisions[str(ns)] = report["decision"]
    if decisions != {"500": "no_solution", "600": "keep"}:
        raise RuntimeError(f"复算结果不一致 {decisions}")
    return dict(bridge_version=doctor["bridgeVersion"], status=result.status, input_unchanged=True,
                verification=result.verification, format_status=v.format_status,
                sch_drc=v.sch_drc_count, pcb_drc=v.pcb_drc_count, parts=v.sch_netlist_parts,
                r81_ohm=9100, netlist_check=pins, pcb_imported=True, session_closed=True, format_errors=checked.total_errors,
                format_warnings=checked.total_warnings, adc_by_ns=decisions,
                discovered_tap=tap, planned_ref=ref, checked=plan["checked"], feasible=plan["feasible"],
                folder=run.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="Parent for a unique isolated test directory")
    print(json.dumps(check(parser.parse_args().out), ensure_ascii=False, indent=2))
