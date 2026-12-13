"""通过真实 MCP 标准输入输出复验两组独立的 LoadTap 约束。脚本不调用外部模型。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "eval" / "LoadTap-checked"


def _hashes(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file() and not p.name.lower().startswith(".env")}


def _require(condition, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _call(board: Path, name: str, **params) -> dict:
    """每次启动独立的 stdio 进程，防止前次解析缓存影响落盘复算。"""
    init = {"protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "loadtap-replay", "version": "1"}}
    query = {"name": name, "arguments": {"project_dir": str(board.resolve()), **params}}
    messages = [("initialize", init), ("notifications/initialized", {}), ("tools/list", {}), ("tools/call", query)]
    payload = "".join(json.dumps({"jsonrpc": "2.0", "method": method, "params": args,
                                  **({} if i == 1 else {"id": i})}, ensure_ascii=False) + "\n"
                      for i, (method, args) in enumerate(messages))
    # 桌面端先开工程，再分别校验原理图和 PCB。单次原理图调用已允许 210 秒。
    timeout = 720 if params.get("live_eda") else 180
    proc = subprocess.run([sys.executable, "-m", "eprj3_eco_pilot.cli", "mcp"], cwd=ROOT,
                          env=dict(os.environ, ECO_NO_DOTENV="1", PYTHONUTF8="1", PYTHONPATH=str(ROOT / "src")),
                          input=payload, capture_output=True, encoding="utf8", check=True, timeout=timeout)
    replies = {row["id"]: row["result"] for row in map(json.loads, proc.stdout.splitlines())}
    _require(replies[0]["protocolVersion"] == init["protocolVersion"], "MCP 握手版本不符")
    tools = [t["name"] for t in replies[2]["tools"]]
    _require(name in tools and len(set(tools)) == len(tools), "工具缺失或重名")
    return replies[3]


def _ok(response: dict) -> dict:
    if response.get("isError"):
        raise RuntimeError(response["content"][0]["text"][:200])
    return response["structuredContent"]


def _close_abandoned_test(bridge, run: Path) -> None:
    """仅清理本轮新建的工作副本，原件、其他目录及已有的桌面窗口均不处理。"""
    root = run.resolve()
    own = {p.resolve() for p in root.glob("eco-*/work")
           if p.resolve() == p and (p / "loadtap.eprj3").is_file()}
    if not own:
        return
    for session in bridge.session_list():
        if session.get("status") != "alive" or not session.get("path") or not session.get("sessionId"):
            continue
        path = Path(session["path"]).resolve()
        if path in own or (path.name.lower() == "loadtap.eprj3" and path.parent in own):
            bridge.session_close(session["sessionId"], destroy=True)
    _require(not any(bridge.active_sessions_for_project(path) for path in own), "测试窗口未完全关闭")


def replay(out: Path, live: bool) -> dict:
    if out.resolve().is_relative_to(SOURCE.resolve()):
        raise ValueError("复验目录不得位于原始样板内")
    bridge = None
    if live:
        from eprj3_eco_pilot.cli_bridge import LcedaCliBridge
        bridge = LcedaCliBridge()
        doctor = bridge.doctor()
        _require(doctor.get("connected") and doctor.get("versionMatch"), "请打开版本匹配的嘉立创客户端")
        _require(bridge.mode_query().get("mode") in ("OFFLINE", "HALF_OFFLINE"), "本实验仅允许本地工程模式")
    out.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="replay-", dir=out)).resolve()
    source = shutil.copytree(SOURCE, run / "input", ignore=shutil.ignore_patterns(".env*"))
    baseline = _hashes(SOURCE)
    scan = _ok(_call(source, "discover_dividers"))
    _require(len(scan["rows"]) == 1, "找不到唯一候选")
    found = scan["rows"][0]
    # 实验指定 R45 是固定负载。拓扑只能发现可能的负载，不能自行决定设计意图。
    _require(found["status"] == "choose_load" and set(found["load_choices"]) == {"R26", "R45"}, "负载候选不符")
    settings = dict(tap=found["tap"], load_ref="R45", vin=5, target=2, percent=2, resistor_pct=1,
                    bits=12, reference_v=3.3, sample_pf=12, switch_ohm=1000, adc_clock_hz=12000000,
                    clock_tolerance_ppm=50, sample_cycles=[7.5, 13.5], conversion_cycles=12.5)
    blocked = _ok(_call(source, "plan_adc_clock", **settings, min_rate_sps=600000))
    _require(blocked["decision"] == "no_solution" and blocked["selected"] is None
             and max(x["rate_margin_sps"] for x in blocked["rows"]) == -30, "不应放行每秒 60 万次的约束")
    _require(_hashes(source) == baseline, "只读规划改变了工程")
    # 全新的对照实验。前一组仍为无解，不允许自动修改实际需求。
    control = dict(settings, min_rate_sps=590000)
    decision = _ok(_call(source, "plan_adc_clock", **control))
    pick = decision["selected"]
    _require(decision["decision"] == "propose" and pick and pick["feasible"]
             and pick["plan"]["feasible"] == 1 and not pick["plan"]["unchecked_refs"], "未取得唯一可行方案")
    ref, ohm = pick["designator"], pick["ohm"]
    _require((ref, ohm) == ("R81", 9100), "候选器件或阻值有误")
    try:
        result = _ok(_call(source, "run_safe_eco", anchors=[ref], instruction=f"将 {ref} 的电阻改为 {ohm}R。",
                           provider="deterministic", live_eda=live, keep_window_open=False))
        work = Path(result["work_project_dir"]).resolve()
        _require(work.is_relative_to(run) and not work.is_relative_to(source), "工作副本未隔离")
        if not result["success"]:
            failed = [a["check"] for a in result["electrical_audits"] if not a["passed"]]
            raise RuntimeError(f"受控改版未通过，状态 {result['status']}，失败检查 {failed}")
        if bridge:
            _require(not bridge.active_sessions_for_project(work), "测试会话尚未关闭")
    except (Exception, KeyboardInterrupt):
        if bridge:
            _close_abandoned_test(bridge, run)
        raise
    verdict = result["verification"]["code"]
    pins = result["netlist_check"] or {}
    if bridge:
        _require(result["client_verify"]["format_status"] == "CHECKED", "缺少改版前后两次格式检查")
        _require(verdict == "LIVE_VERIFIED" and pins.get("matched") == 10 and pins.get("pins_match")
                 and result["client_verify"]["pcb_imported"] is True, "客户端验证不完整")
    else:
        _require(verdict == "SYNC_REQUIRED" and not result["client_verify"]["executed_live"], "静态模式误报同步")
    check = _call(work, "plan_adc_clock", **control)
    if live:
        verified = _ok(check)
        _require(verified["decision"] == "keep" and verified["selected"]["plan"]["upper_ohm"] == ohm,
                 "复算未读到两端保存的目标阻值")
        readback = "keep"
    else:
        _require(check["isError"] and "原理图与 PCB 阻值不一致" in check["content"][0]["text"],
                 "静态副本尚未同步，不能按已同步结果继续计算")
        readback = "rejected_unsynced"
    _require(_hashes(SOURCE) == _hashes(source) == baseline, "原始样板改变")
    report = dict(protocol="2025-06-18", engine="deterministic", live=live, input_unchanged=True,
                  load_choices=found["load_choices"], settings=settings,
                  experiment_600000=dict(decision="no_solution", rate_margin_sps=-30, written=False),
                  experiment_590000=dict(decision="propose", ref=ref, ohm=ohm, rate_margin_sps=pick["rate_margin_sps"],
                                         readback=readback, verification=result["verification"],
                                         client_verify=result["client_verify"], matched=pins.get("matched")))
    (run / "agent-session.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="输出父目录，每次新建子目录")
    parser.add_argument("--live", action="store_true", help="在独立副本上联动本地嘉立创客户端并关闭本次会话")
    args = parser.parse_args()
    print(json.dumps(replay(args.out, args.live), ensure_ascii=False, indent=2))
