"""EPRJ3-ECO-Pilot v2.8 CLI / 9-Tool MCP Server / export_pack / benchmark 全量回归与边界防护测试。"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import eprj3_eco_pilot.agents.executor_agent as exec_mod
import eprj3_eco_pilot.agents.orchestrator as orch_mod
import eprj3_eco_pilot.cli as cli_mod
from eprj3_eco_pilot.cli import app
from eprj3_eco_pilot.cli_bridge import FormatValidationResult, LcedaCliError, ProjectValidationSummary
from eprj3_eco_pilot.export_pack import (
    export_production_pack,
    generate_jlcpcb_bom_csv,
    generate_signoff_html_report,
)
from eprj3_eco_pilot.llm_client import UnifiedLLMClient
from eprj3_eco_pilot.mcp_server import handle_jsonrpc_message
from eprj3_eco_pilot.models import PcbComponent, ProjectModel, SchComponent
from eprj3_eco_pilot.parser import load_project

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE0_DIR = REPO_ROOT / "examples" / "case0-tapeout-rescue-autoheal" / "buggy_board"
CLEAN_555_DIR = REPO_ROOT / "examples" / "_fixtures" / "breath555-clean"
RA6E2_DIR = REPO_ROOT / "examples" / "case1-ra6e2-mcu-devboard" / "board"


# ---------------------------------------------------------------------------
# 1. CLI Windows GBK(cp936) 编码、全异常处理、--work-dir 与 rich_escape 回归
# ---------------------------------------------------------------------------


def test_cli_windows_gbk_subprocess_never_raises_unicode_encode_error() -> None:
    """P0-1: 在 PYTHONUTF8=0 PYTHONIOENCODING=gbk 子进程下，含 ¥ 符号的 CLI 命令不得触发 UnicodeEncodeError。"""
    gbk_env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    gbk_env["PYTHONUTF8"] = "0"
    gbk_env["PYTHONIOENCODING"] = "gbk"

    for args, expected_codes in [
        (["signoff", str(CASE0_DIR)], {0}),
        (["dfm", str(RA6E2_DIR)], {0}),
        (["ci-gate", str(RA6E2_DIR)], {0}),
        (["ask", str(CLEAN_555_DIR), "-q", "检查 R3"], {0}),
        (["inspect", str(CLEAN_555_DIR)], {0}),
        (["providers"], {0}),
        (["mcp-config", "--json-only"], {0}),
    ]:
        proc = subprocess.run(
            [sys.executable, "-m", "eprj3_eco_pilot.cli", *args],
            capture_output=True,
            env=gbk_env,
            timeout=30,
        )
        stderr_txt = proc.stderr.decode("utf-8", errors="replace")
        assert "UnicodeEncodeError" not in stderr_txt, f"args={args} stderr={stderr_txt}"
        assert "Traceback" not in stderr_txt, f"args={args} stderr={stderr_txt}"
        assert proc.returncode in expected_codes, f"args={args} rc={proc.returncode} stderr={stderr_txt}"


def test_cli_handles_all_corrupted_inputs_and_missing_handlers_without_traceback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-4 & P2-3 & P2-4 & P3-3: 损坏工程、validate/run-cases/diff 异常、空 -t、--hops -1 与 --work-dir。"""
    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)
    runner = CliRunner()

    # 1) 损坏结构：.eprj3=[]、.esch2 头=[]||{}、COMPONENT x=null
    list_json_dir = tmp_path / "list_json"
    list_json_dir.mkdir()
    (list_json_dir / "a.eprj3").write_text("[]", encoding="utf-8")

    bad_head_dir = tmp_path / "bad_head"
    (bad_head_dir / "sch").mkdir(parents=True)
    (bad_head_dir / "a.eprj3").write_text('{"name":"BadHead"}', encoding="utf-8")
    (bad_head_dir / "sch" / "p1.esch2").write_text("[]||{}\n", encoding="utf-8")

    null_x_dir = tmp_path / "null_x"
    (null_x_dir / "sch").mkdir(parents=True)
    (null_x_dir / "a.eprj3").write_text('{"name":"NullX"}', encoding="utf-8")
    (null_x_dir / "sch" / "p1.esch2").write_text(
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"u1"}|\n'
        '{"type":"COMPONENT","id":"c1"}||{"x":null,"y":0,"attrs":{"DeviceName":"{\\"name\\":\\"R1\\"}"}}|\n',
        encoding="utf-8",
    )

    for bad_dir in (list_json_dir, bad_head_dir):
        for cmd in (
            ["inspect", str(bad_dir)],
            ["impact", str(bad_dir), "-t", "R1"],
            ["signoff", str(bad_dir)],
            ["dfm", str(bad_dir)],
            ["export-pack", str(bad_dir), "--out-dir", str(tmp_path / "ep_bad")],
            ["ci-gate", str(bad_dir)],
            ["ask", str(bad_dir), "-q", "查U1"],
        ):
            r = runner.invoke(app, cmd)
            assert r.exit_code == 1, f"cmd={cmd} out={r.stdout}"
            assert r.exception is None or isinstance(r.exception, SystemExit)
            assert "错误：" in r.stdout and "Traceback" not in r.stdout

    # COMPONENT x=null 已被 parser._float_or 优雅容错（零裸崩溃/零 Traceback）
    for cmd in (
        ["inspect", str(null_x_dir)],
        ["signoff", str(null_x_dir)],
        ["dfm", str(null_x_dir)],
        ["export-pack", str(null_x_dir), "--out-dir", str(tmp_path / "ep_null_x")],
        ["ask", str(null_x_dir), "-q", "查U1"],
    ):
        r = runner.invoke(app, cmd)
        assert r.exit_code == 0, f"cmd={cmd} out={r.stdout}"
        assert "Traceback" not in r.stdout
    r_null_imp = runner.invoke(app, ["impact", str(null_x_dir), "-t", "R1"])
    assert r_null_imp.exit_code == 1 and "错误：" in r_null_imp.stdout and "Traceback" not in r_null_imp.stdout

    # 2) impact 空 -t 应报错退出 1
    r_empty_t = runner.invoke(app, ["impact", str(CLEAN_555_DIR), "-t", " , "])
    assert r_empty_t.exit_code == 1
    assert "错误：" in r_empty_t.stdout

    # 3) eco --hops -1 应被参数校验拦在 exit=2
    r_neg_hops = runner.invoke(app, ["eco", str(CLEAN_555_DIR), "-i", "只读审计", "--hops", "-1", "--no-live"])
    assert r_neg_hops.exit_code == 2

    # 4) eco --work-dir 隔离副本执行，不改写原始目录
    src_copy = tmp_path / "orig_board"
    shutil.copytree(CLEAN_555_DIR, src_copy)
    iso_work = tmp_path / "isolated_work"
    r_wd = runner.invoke(
        app,
        ["eco", str(src_copy), "-i", "只读审计当前工程", "--work-dir", str(iso_work), "--no-live"],
    )
    assert r_wd.exit_code == 0, r_wd.stdout
    assert iso_work.is_dir()

    # 5) diff --out 父目录不存在时自动创建并成功写出
    diff_out = tmp_path / "nested" / "sub" / "diff.md"
    r_diff = runner.invoke(app, ["diff", str(CLEAN_555_DIR), str(CLEAN_555_DIR), "--out", str(diff_out)])
    assert r_diff.exit_code == 0, r_diff.stdout
    assert diff_out.is_file()

    # 6) 写文件目标为已有目录/已有文件时应友好报错退出 1，无裸 Traceback
    existing_dir = tmp_path / "is_a_dir"
    existing_dir.mkdir()
    existing_file = tmp_path / "is_a_file.txt"
    existing_file.write_text("x", encoding="utf-8")

    for cmd in (
        ["signoff", str(CLEAN_555_DIR), "--json-out", str(existing_dir)],
        ["dfm", str(CLEAN_555_DIR), "--json-out", str(existing_dir)],
        ["ci-gate", str(CLEAN_555_DIR), "--markdown-out", str(existing_dir)],
        ["export-pack", str(CLEAN_555_DIR), "--out-dir", str(existing_file)],
    ):
        r = runner.invoke(app, cmd)
        assert r.exit_code == 1
        assert r.exception is None or isinstance(r.exception, SystemExit)
        assert "错误：" in r.stdout

    # 7) validate 无 lceda-pro 与 run-cases 非法 provider / 损坏 case_spec.json 均友好退出 1
    class _NoBridge:
        def __init__(self) -> None:
            raise FileNotFoundError("未找到 lceda-pro.exe [C:\\tools\\[/test]]")

    monkeypatch.setattr(cli_mod, "LcedaCliBridge", _NoBridge)
    r_val = runner.invoke(app, ["validate", str(CLEAN_555_DIR)])
    assert r_val.exit_code == 1
    assert "错误：" in r_val.stdout and "Traceback" not in r_val.stdout

    r_rc_prov = runner.invoke(app, ["run-cases", "-p", "bogus_provider", "-o", str(tmp_path / "rc_out")])
    assert r_rc_prov.exit_code == 1
    assert "错误：" in r_rc_prov.stdout

    bad_cases = tmp_path / "bad_cases"
    (bad_cases / "c1").mkdir(parents=True)
    (bad_cases / "c1" / "case_spec.json").write_text("{broken", encoding="utf-8")
    r_rc_bad = runner.invoke(app, ["run-cases", "--examples-dir", str(bad_cases), "-o", str(tmp_path / "rc_out2")])
    assert r_rc_bad.exit_code == 1
    assert "错误：" in r_rc_bad.stdout


def test_cli_rich_escape_prevents_markup_crash_and_bracket_swallowing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P2-1: 路径/工程名/报错含 [v1] 或 [/bold]/[/red] 时不崩溃且完整保留方括号。"""
    runner = CliRunner()

    # 含方括号与中文的目录名 + 含闭合标签的工程名
    evil_dir = tmp_path / "测试板卡[v1]_[bold]"
    shutil.copytree(CLEAN_555_DIR, evil_dir)
    eprj_f = next(evil_dir.glob("*.eprj3"))
    eprj_f.write_text('{"name":"Board[/bold][red]Injected[/]"}', encoding="utf-8")

    r_ins = runner.invoke(app, ["inspect", str(evil_dir)], env={"COLUMNS": "180"})
    assert r_ins.exit_code == 0, r_ins.stdout
    assert "[v1]" in r_ins.stdout
    assert "Board[/bold][red]Injected[/]" in r_ins.stdout

    for cmd in (
        ["signoff", str(evil_dir)],
        ["dfm", str(evil_dir)],
        ["export-pack", str(evil_dir), "--out-dir", str(tmp_path / "导出[v1]")],
        ["ask", str(evil_dir), "-q", "检查 [/bold] R3"],
    ):
        r = runner.invoke(app, cmd, env={"COLUMNS": "180"})
        assert r.exit_code == 0, f"cmd={cmd} exc={r.exception} out={r.stdout}"

    # doctor / validate / llm-test 报错文本含 [/red] 时不触发 MarkupError
    class _ErrBridge:
        def __init__(self) -> None:
            self.executable = Path(r"C:\app[v4]\lceda-pro.exe")

        def doctor(self) -> dict[str, Any]:
            raise LcedaCliError("连接失败 [/red] [Errno 10061]")

        def validate_project_files(self, project_dir: Path, lenient: bool = False) -> ProjectValidationSummary:
            return ProjectValidationSummary(
                project_dir=project_dir,
                all_passed=False,
                total_files=1,
                total_errors=1,
                results=[
                    FormatValidationResult(
                        file_path=project_dir / "p1[1].esch2",
                        passed=False,
                        error_count=1,
                        problems=[{"severity": "error", "fileLine": 12, "code": "E01", "message": "bad [/red] token"}],
                        lenient=lenient,
                    )
                ],
            )

    monkeypatch.setattr(cli_mod, "LcedaCliBridge", _ErrBridge)
    r_doc = runner.invoke(app, ["doctor"])
    assert r_doc.exit_code == 1 and "[/red]" in r_doc.stdout
    r_val = runner.invoke(app, ["validate", str(CLEAN_555_DIR)])
    assert r_val.exit_code == 1 and "bad [/red] token" in r_val.stdout

    monkeypatch.setattr(
        UnifiedLLMClient,
        "probe_connection",
        lambda self: {"ok": False, "provider_id": self.spec.id, "model": self.model, "detail": "fail [/red] [Errno 11001]"},
    )
    r_llm = runner.invoke(app, ["llm-test", "-p", "deepseek", "--api-key", "sk-test-dummy"])
    assert r_llm.exit_code == 1 and "[/red]" in r_llm.stdout


# ---------------------------------------------------------------------------
# 2. MCP Server JSON-RPC 2.0 协议、类型校验、Content-Length/Batch 与防崩回归
# ---------------------------------------------------------------------------


def test_mcp_jsonrpc_validation_and_type_coercion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P0-2 & P1-3 & P3-1: 畸形信封、字符串单值列表、live_eda='false' 与 provider=None。"""
    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)

    # 1) 非 dict 消息返 -32600；非 dict params/arguments 与未知工具返 -32602
    assert handle_jsonrpc_message(123)["error"]["code"] == -32600  # type: ignore[index]
    r_bad_p = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "bad"})
    assert r_bad_p is not None and r_bad_p["error"]["code"] == -32602
    r_bad_a = handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "signoff_eprj3", "arguments": "bad"}}
    )
    assert r_bad_a is not None and r_bad_a["error"]["code"] == -32602
    r_unk = handle_jsonrpc_message(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "unknown_tool", "arguments": {}}}
    )
    assert r_unk is not None and r_unk["error"]["code"] == -32602

    # 2) inspect_net_topology 字符串 "U1" / "VBUS" 不再逐字符拆解
    r_topo = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "inspect_net_topology",
                "arguments": {"project_dir": str(CLEAN_555_DIR), "designators": "U1", "nets": "VBUS"},
            },
        }
    )
    assert r_topo is not None and r_topo["result"]["isError"] is False
    topo_data = json.loads(r_topo["result"]["content"][0]["text"])
    assert [c["designator"] for c in topo_data["components"]] == ["U1"]
    assert "VBUS" in topo_data["nets"]

    # 3) compute_eco_impact 字符串 anchors="R3" 正常解析；非法 hops/anchors 返回清晰 isError=True
    r_imp_ok = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "compute_eco_impact",
                "arguments": {"project_dir": str(CLEAN_555_DIR), "anchors": "R3", "hops": 1},
            },
        }
    )
    assert r_imp_ok is not None and r_imp_ok["result"]["isError"] is False
    imp_data = json.loads(r_imp_ok["result"]["content"][0]["text"])
    assert imp_data["impact"]["target_designators"] == ["R3"]

    for bad_args in (
        {"project_dir": str(CLEAN_555_DIR), "anchors": None},
        {"project_dir": str(CLEAN_555_DIR), "anchors": 123},
        {"project_dir": str(CLEAN_555_DIR), "anchors": ["R3"], "hops": "abc"},
        {"project_dir": str(CLEAN_555_DIR), "anchors": ["R3"], "hops": True},
        {"project_dir": str(CLEAN_555_DIR), "anchors": ["R3"], "hops": -1},
        {"project_dir": "", "anchors": ["R3"]},
    ):
        r_err = handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "compute_eco_impact", "arguments": bad_args}}
        )
        assert r_err is not None and r_err["result"]["isError"] is True

    # 4) run_safe_eco: live_eda="false" 正确解析为 False，provider=None 回退为 deterministic，anchors="R3" 不拆字
    r_eco = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "run_safe_eco",
                "arguments": {
                    "project_dir": str(CLEAN_555_DIR),
                    "instruction": "只读审计",
                    "anchors": "R3",
                    "live_eda": "false",
                    "provider": None,
                    "work_dir": str(tmp_path / "mcp_w1"),
                },
            },
        }
    )
    assert r_eco is not None and r_eco["result"]["isError"] is False
    eco_data = json.loads(r_eco["result"]["content"][0]["text"])
    assert eco_data["status"] == "PASSED"
    assert eco_data["provider"] == "deterministic"


def test_mcp_stdio_subprocess_survives_malformed_params_and_supports_content_length_and_batch() -> None:
    """P0-2 & P3-1: 真实 stdio MCP 子进程耐受畸形 params、支持 Content-Length 帧与 Batch 数组。"""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"

    # 1) NDJSON：畸形 params + 原始字面量 + Batch 数组 + 正常 ping 连续发送，进程全程不退出
    ndjson_in = (
        '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":"bad"}\n'
        "123\n"
        '[{"jsonrpc":"2.0","id":2,"method":"ping"},{"jsonrpc":"2.0","id":3,"method":"initialize","params":{}}]\n'
        '{"jsonrpc":"2.0","id":4,"method":"ping"}\n'
    )
    p1 = subprocess.run(
        [sys.executable, "-m", "eprj3_eco_pilot.cli", "mcp"],
        input=ndjson_in.encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert p1.returncode == 0, p1.stderr.decode("utf-8", errors="replace")
    lines = [json.loads(ln) for ln in p1.stdout.decode("utf-8").splitlines() if ln.strip()]
    assert len(lines) == 4
    assert lines[0]["error"]["code"] == -32602
    assert lines[1]["error"]["code"] == -32600
    assert isinstance(lines[2], list) and len(lines[2]) == 2 and lines[2][0]["id"] == 2
    assert lines[3] == {"jsonrpc": "2.0", "id": 4, "result": {}}

    # 2) Content-Length 帧协议往返（含中文 UTF-8 多字节长度）
    body = json.dumps({"jsonrpc": "2.0", "id": 10, "method": "ping"}, ensure_ascii=False).encode("utf-8")
    framed_in = f"Content-Length: {len(body)}\r\nContent-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n".encode("ascii") + body
    p2 = subprocess.run(
        [sys.executable, "-m", "eprj3_eco_pilot.cli", "mcp"],
        input=framed_in,
        capture_output=True,
        env=env,
        timeout=20,
    )
    assert p2.returncode == 0, p2.stderr.decode("utf-8", errors="replace")
    raw_out = p2.stdout
    assert raw_out.startswith(b"Content-Length: ")
    hdr, payload = raw_out.split(b"\r\n\r\n", 1)
    expected_len = int(hdr.decode("ascii").split(":", 1)[1].strip())
    assert len(payload) == expected_len
    assert json.loads(payload.decode("utf-8")) == {"jsonrpc": "2.0", "id": 10, "result": {}}


# ---------------------------------------------------------------------------
# 3. export_pack.py XSS、畸形字段、防跨板污染、CSV 防注入与 outline_fallback 回归
# ---------------------------------------------------------------------------


def test_export_pack_html_xss_and_malformed_eco_ai_review_resilience() -> None:
    """P1-1: HTML 签核报告完整转义 XSS 且兼容任意畸形/缺字段 eco_result 与 ai_review。"""
    proj = ProjectModel(
        root_dir=Path("."),
        name='<script>alert("name")</script>',
        sch_components=[
            SchComponent(
                record_id="s1",
                designator="R1",
                value='<img src=x onerror=alert("v")>',
                manufacturer_part="<b>MFR</b>",
                footprint_name='0603"><svg/onload=alert(2)>',
                lcsc_part="C25804",
                jlcpcb_part_class="Basic Part",
            )
        ],
    )
    xss_eco = {
        "provider": '<script>alert("p")</script>',
        "plan": {"model": '<script>alert("m")</script>', "reasoning_summary": '<script>alert("r")</script>'},
        "eco_diff": {
            "modified_components": [
                {"designator": '<script>alert("d")</script>', "changes": {"Value": ["<b>1k</b>", "<script>4.7k</script>"]}}
            ],
            "widened_net_tracks": [
                {
                    "net_name": '<script>alert("net")</script>',
                    "segments_widened": 3,
                    "min_width_before_mil": '<img src=x onerror=alert("xss_before")>',
                    "min_width_after_mil": '<script>alert("xss_after")</script>',
                }
            ],
        },
        "ai_review": {
            "model": "<script>rm</script>",
            "summary": "<script>rs</script>",
            "semantic_findings": [{"severity": "<b>HIGH</b>", "title": "<script>t</script>", "detail": "<script>d</script>", "suggestion": "<script>s</script>"}],
        },
    }
    html_txt = generate_signoff_html_report(proj, eco_result=xss_eco)
    assert "<script>" not in html_txt
    assert 'onerror=alert("xss_before")' not in html_txt
    assert "&lt;img src=x onerror=alert(&quot;xss_before&quot;)&gt;" in html_txt

    # 全部畸形 eco_result / ai_review 均不崩且单字符串 "10k" 不被切片为 "1 → 0"
    malformed_payloads: list[dict[str, Any]] = [
        {"plan": "not_a_dict", "eco_diff": []},
        {"plan": {}, "eco_diff": {"modified_components": [{"designator": "R1", "changes": {"Value": ["10k"]}}]}},
        {"plan": {}, "eco_diff": {"modified_components": [{"designator": "R1", "changes": {"Value": None}}]}},
        {"plan": {}, "eco_diff": {"modified_components": [{"designator": "R1", "changes": {"Value": "10k"}}]}},
        {"plan": {}, "eco_diff": {"modified_components": [{"designator": "R1", "changes": {"Value": {"old": "1k", "new": "10k"}}}]}},
        {"plan": {}, "eco_diff": {"modified_components": ["plain_str_item"]}},
        {"plan": {}, "eco_diff": {"widened_net_tracks": [{"net_name": "+5V", "segments_widened": None}]}},
        {"plan": {}, "eco_diff": {"widened_net_tracks": [{"net_name": "+5V", "segments_widened": "abc"}]}},
        {"plan": {}, "eco_diff": {}, "ai_review": {"summary": "ok", "semantic_findings": ["check decoupling"]}},
    ]
    for payload in malformed_payloads:
        rendered = generate_signoff_html_report(proj, eco_result=payload)
        assert "1 → 0" not in rendered
    rendered_str = generate_signoff_html_report(
        proj,
        eco_result={"plan": {}, "eco_diff": {"modified_components": [{"designator": "R1", "changes": {"Value": "10k"}}]}},
    )
    assert "Value: 10k" in rendered_str


def test_export_pack_blocks_cross_board_contamination_and_rejects_bad_explicit_path(tmp_path: Path) -> None:
    """P1-2: 显式传入无效 eco_result_path 明确报错；公用目录/父目录异板 eco_run_result.json 不得污染当前板。"""
    ra6e2 = load_project(RA6E2_DIR)

    # 1) 显式不存在路径 -> 抛 FileNotFoundError
    with pytest.raises(FileNotFoundError):
        export_production_pack(ra6e2, tmp_path / "out_missing", eco_result_path=tmp_path / "does_not_exist.json")

    # 2) 显式损坏 JSON -> 抛 ValueError
    corrupt_json = tmp_path / "corrupt.json"
    corrupt_json.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        export_production_pack(ra6e2, tmp_path / "out_corrupt", eco_result_path=corrupt_json)

    # 3) 复用 out_dir 中残留另一块板 (BREATH-555) 的 eco_run_result.json，不得污染 RA6E2
    shared_out = tmp_path / "shared_out"
    shared_out.mkdir()
    other_eco = {
        "provider": "deepseek",
        "work_project_dir": str(CLEAN_555_DIR),
        "plan": {"model": "deepseek-chat", "reasoning_summary": "BREATH-555 改版记录"},
        "eco_diff": {
            "before_name": "breath555",
            "after_name": "breath555",
            "modified_components": [{"designator": "R99_OTHER", "changes": {"Value": ["1k", "4.7k"]}}],
        },
    }
    (shared_out / "eco_run_result.json").write_text(json.dumps(other_eco, ensure_ascii=False), encoding="utf-8")
    files = export_production_pack(ra6e2, shared_out)
    assert "R99_OTHER" not in files["report_html"].read_text(encoding="utf-8")
    summary = json.loads(files["summary_json"].read_text(encoding="utf-8"))
    assert summary["has_eco_result"] is False
    assert summary["outline_fallback"] is False

    # 4) 共享父目录含异板 eco_run_result.json 也不得污染
    ws = tmp_path / "shared_parent"
    ra_copy = ws / "ra6e2_copy"
    shutil.copytree(RA6E2_DIR, ra_copy)
    (ws / "eco_run_result.json").write_text(json.dumps(other_eco, ensure_ascii=False), encoding="utf-8")
    files2 = export_production_pack(load_project(ra_copy), tmp_path / "clean_out")
    assert "R99_OTHER" not in files2["report_html"].read_text(encoding="utf-8")

    # 5) 无板框工程应在 summary_json 中标注 outline_fallback=True
    no_outline_proj = ProjectModel(
        root_dir=tmp_path,
        name="NoOutline",
        pcb_components=[PcbComponent(record_id="c1", designator="R1", x=1000.0, y=1000.0, angle=0.0, layer_id=1)],
    )
    files3 = export_production_pack(no_outline_proj, tmp_path / "no_outline_out")
    s3 = json.loads(files3["summary_json"].read_text(encoding="utf-8"))
    assert s3["outline_fallback"] is True


def test_bom_csv_neutralizes_formula_injection_while_preserving_normal_values() -> None:
    """P3-2: BOM CSV 对 =/@/Tab/CR 及算式前缀做单引号转义，同时保持 - 与 +5V 等合法硬件规格。"""
    proj = ProjectModel(
        root_dir=Path("."),
        name="CsvSafety",
        sch_components=[
            SchComponent(
                record_id="s1",
                designator="R1",
                value="=CMD|'/C calc'!A0",
                manufacturer_part="+1+1",
                footprint_name="@SUM(1+1)",
                lcsc_part="C25804",
                jlcpcb_part_class="Basic Part",
            ),
            SchComponent(
                record_id="s2",
                designator="U1",
                value="+5V",
                manufacturer_part="-",
                footprint_name="SOT-23",
                lcsc_part="C111",
                jlcpcb_part_class="Basic Part",
            ),
        ],
    )
    rows = list(csv.DictReader(io.StringIO(generate_jlcpcb_bom_csv(proj).lstrip("\ufeff"))))
    by_des = {r["Designator"]: r for r in rows}
    assert by_des["R1"]["Comment"].startswith("'=")
    assert by_des["R1"]["Footprint"].startswith("'@")
    assert by_des["R1"]["Manufacturer Part"].startswith("'+")
    assert by_des["U1"]["Comment"] == "+5V"
    assert by_des["U1"]["Manufacturer Part"] == "-"


# ---------------------------------------------------------------------------
# 4. eval/run_benchmark.py 过滤、原因文案、Ollama URL 与脱敏回归
# ---------------------------------------------------------------------------


def test_benchmark_only_cases_reason_ollama_url_and_secret_redaction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P2-2: --only-cases 真正跳过未选定用例、失败时动态生成说明、Ollama 探测 client.base_url、脱敏 Bearer/sk-。"""
    eval_dir = str(REPO_ROOT / "eval")
    if eval_dir not in sys.path:
        sys.path.insert(0, eval_dir)
    import run_benchmark as rb_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)

    # 1) --only-cases 无旧 JSON 时仅跑指定 1 个用例
    rep1 = rb_mod.run_benchmark(
        ["deterministic"],
        live_eda=False,
        json_out=tmp_path / "b1.json",
        md_out=tmp_path / "b1.md",
        merge_existing=False,
        only_cases={"case0-tapeout-rescue-autoheal"},
    )
    row1 = rep1["rows"][0]
    assert len(row1["case_details"]) == 1
    assert row1["total_cases"] == 1
    assert row1["passed_cases"] == 1
    assert row1["reason"] == "全用例实测完成"

    # 2) 模拟 deterministic 在 case0 失败且 case5 为 RULE_LIMIT，不得误报 "固定规则 5/5 通过"
    orig_run_case = rb_mod.run_case_spec

    def _fake_fail_case0(spec, **kwargs):  # type: ignore[no-untyped-def]
        res, matched = orig_run_case(spec, **kwargs)
        if spec.case_id == "case0-tapeout-rescue-autoheal":
            return res, False
        return res, matched

    monkeypatch.setattr(rb_mod, "run_case_spec", _fake_fail_case0)
    rep2 = rb_mod.run_benchmark(
        ["deterministic"],
        live_eda=False,
        only_cases={"case0-tapeout-rescue-autoheal", "case5-agent-semantic-eco"},
    )
    row2 = rep2["rows"][0]
    assert row2["passed_cases"] == 0 and row2["total_cases"] == 2
    assert "5/5" not in row2["reason"]
    assert "0/1" in row2["reason"]

    # 3) OLLAMA_BASE_URL 覆盖后应探测 client.base_url 而非硬编码 spec.base_url
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:19999/v1")
    probed: list[str] = []
    monkeypatch.setattr(rb_mod, "_probe_ollama_reachable", lambda url: probed.append(url) or False)
    row_ol = rb_mod._skipped_row_for_provider("ollama", 6)
    assert probed == ["http://127.0.0.1:19999/v1"]
    assert "19999" in row_ol["reason"]

    # 4) _sanitize_error_text 同时脱敏 URL、Bearer 令牌与 sk-/AIza 密钥
    redacted = rb_mod._sanitize_error_text(
        "HTTP 401 https://secret-relay.example/v1 Bearer sk-1234567890abcdef1234567890abcdef api_key=mysecret123"
    )
    assert "secret-relay.example" not in redacted
    assert "sk-1234567890abcdef" not in redacted
    assert "mysecret123" not in redacted
    assert "<redacted-endpoint>" in redacted
    assert "<redacted-secret>" in redacted
