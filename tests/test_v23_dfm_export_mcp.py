"""EPRJ3-ECO-Pilot v2.3 新增能力（PCB DFM、交付包导出、MCP Server、CI 门禁与无客户端优雅降级）集成测试。"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from typer.testing import CliRunner

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.cases import discover_cases
from eprj3_eco_pilot.cli import app
from eprj3_eco_pilot.export_pack import export_production_pack
from eprj3_eco_pilot.mcp_server import handle_jsonrpc_message
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit
from eprj3_eco_pilot.web import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE0_DIR = REPO_ROOT / "examples" / "case0-tapeout-rescue-autoheal" / "buggy_board"
CASE1_RA6E2_DIR = REPO_ROOT / "examples" / "case1-ra6e2-mcu-devboard" / "board"
CASE2_ROLLBACK_DIR = REPO_ROOT / "examples" / "case2-official-eprj3-rollback" / "board"
CASE4_4LAYER_DIR = REPO_ROOT / "examples" / "case4-4layer-294part-audit" / "board"


def test_pcb_dfm_audit_across_all_five_boards() -> None:
    """验证 8 块内置工业/官方真板均可无报错完成 PCB DFM 物理工艺体检并准确区分 2L/4L。"""
    specs = discover_cases()
    assert len(specs) == 8

    by_id: dict[str, dict[str, object]] = {}
    for spec in specs:
        proj = load_project(spec.project_dir)
        dfm = run_pcb_dfm_audit(proj)
        assert len(dfm.findings) == 5
        assert dfm.board_width_mm > 0 and dfm.board_height_mm > 0
        assert 0 <= dfm.dfm_score <= 100
        by_id[spec.case_id] = dfm.model_dump(mode="json")

    assert by_id["case0-tapeout-rescue-autoheal"]["layers_count"] == 2
    assert by_id["case0-tapeout-rescue-autoheal"]["free_prototype_eligible"] is True
    assert by_id["case0-tapeout-rescue-autoheal"]["dfm_score"] == 100

    assert by_id["case1-ra6e2-mcu-devboard"]["min_track_mil"] == 7.0
    assert by_id["case1-ra6e2-mcu-devboard"]["min_via_drill_mil"] == 12.0

    # 4 层板内电层分布在 POUR layer 15/16，必须识别为 4 层且无 CRITICAL 阻塞
    c4 = by_id["case4-4layer-294part-audit"]
    assert c4["layers_count"] == 4
    assert c4["critical_count"] == 0
    assert c4["free_prototype_eligible"] is True


def test_export_production_pack_bom_cpl_html(tmp_path: Path) -> None:
    """验证一键导出的嘉立创 BOM CSV、CPL CSV 与离线签核 HTML 报告完整合法。"""
    proj = load_project(CASE1_RA6E2_DIR)
    files = export_production_pack(proj, tmp_path / "pack")

    assert set(files.keys()) == {"bom_csv", "cpl_csv", "report_html", "summary_json"}
    for fp in files.values():
        assert fp.exists() and fp.stat().st_size > 200

    bom_raw = files["bom_csv"].read_text(encoding="utf-8")
    assert bom_raw.startswith("\ufeff")
    bom_rows = list(csv.DictReader(io.StringIO(bom_raw.lstrip("\ufeff"))))
    assert len(bom_rows) >= 15
    assert sum(int(r["Quantity"]) for r in bom_rows) == 35
    assert "LCSC Part #" in bom_rows[0]

    cpl_raw = files["cpl_csv"].read_text(encoding="utf-8")
    assert cpl_raw.startswith("\ufeff")
    cpl_rows = list(csv.DictReader(io.StringIO(cpl_raw.lstrip("\ufeff"))))
    assert len(cpl_rows) == 35
    assert all(r["Mid X"].endswith("mm") and r["Layer"] in {"Top", "Bottom"} for r in cpl_rows)

    html_txt = files["report_html"].read_text(encoding="utf-8")
    assert "投产前电路排雷与嘉立创 DFM 签核报告" in html_txt
    assert "RA6E2" in html_txt

    summary = json.loads(files["summary_json"].read_text(encoding="utf-8"))
    assert summary["signoff"]["health_score"] == 87
    assert summary["dfm"]["layers_count"] == 2


def test_mcp_jsonrpc_protocol_and_tools(tmp_path: Path) -> None:
    """验证标准 MCP JSON-RPC 2.0 握手、7 工具清单与核心工具端到端调用。"""
    r_init = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert r_init is not None
    assert r_init["result"]["serverInfo"]["version"] == "2.7.0"
    assert handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert handle_jsonrpc_message({"jsonrpc": "2.0", "id": 99, "method": "ping"}) == {
        "jsonrpc": "2.0",
        "id": 99,
        "result": {},
    }

    r_list = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r_list is not None
    tool_names = {t["name"] for t in r_list["result"]["tools"]}
    assert tool_names == {
        "discover_dividers",
        "plan_adc_sampling",
        "plan_adc_clock",
        "plan_divider_dc",
        "analyze_voltage_divider",
        "plan_buck_feedback",
        "plan_current_shunt",
        "signoff_eprj3",
        "inspect_eprj3_bom_cost",
        "compute_eco_impact",
        "run_safe_eco",
        "export_jlcpcb_pack",
        "doctor_lceda",
        "inspect_net_topology",
        "list_benchmark_cases",
        "ask_eprj3_question",
    }

    r_so = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "signoff_eprj3", "arguments": {"project_dir": str(CASE0_DIR)}},
        }
    )
    assert r_so is not None and r_so["result"]["isError"] is False
    so_data = json.loads(r_so["result"]["content"][0]["text"])
    assert so_data["signoff"]["health_score"] == 27
    assert so_data["dfm"]["dfm_score"] == 100

    r_cost = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "inspect_eprj3_bom_cost", "arguments": {"project_dir": str(CASE1_RA6E2_DIR)}},
        }
    )
    assert r_cost is not None and r_cost["result"]["isError"] is False
    cost_data = json.loads(r_cost["result"]["content"][0]["text"])
    assert cost_data["total_potential_savings_rmb"] == 80.0

    r_pack = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "export_jlcpcb_pack",
                "arguments": {"project_dir": str(CASE4_4LAYER_DIR), "out_dir": str(tmp_path / "mcp_pack")},
            },
        }
    )
    assert r_pack is not None and r_pack["result"]["isError"] is False
    pack_data = json.loads(r_pack["result"]["content"][0]["text"])
    assert Path(pack_data["files"]["bom_csv"]).exists()


def test_cli_dfm_export_and_ci_gate(tmp_path: Path) -> None:
    """验证新增 CLI 子命令 dfm / export-pack / mcp / ci-gate 的退出码与输出文件。"""
    runner = CliRunner()
    res_help = runner.invoke(app, ["--help"])
    assert res_help.exit_code == 0
    for cmd in ("dfm", "export-pack", "mcp", "ci-gate"):
        assert cmd in res_help.stdout

    res_dfm = runner.invoke(app, ["dfm", str(CASE4_4LAYER_DIR)])
    assert res_dfm.exit_code == 0
    assert "4 层板" in res_dfm.stdout

    res_pack = runner.invoke(app, ["export-pack", str(CASE1_RA6E2_DIR), "--out-dir", str(tmp_path / "cli_pack")])
    assert res_pack.exit_code == 0
    assert (tmp_path / "cli_pack" / "jlcpcb_bom.csv").exists()

    # Case 0 含 CRITICAL 隐患应阻断（exit=2），RA6E2 无 CRITICAL 应放行（exit=0）
    md_out = tmp_path / "ci_summary.md"
    res_block = runner.invoke(app, ["ci-gate", str(CASE0_DIR), "--fail-on-critical"])
    assert res_block.exit_code == 2
    assert "BLOCKED" in res_block.stdout

    res_pass = runner.invoke(
        app,
        ["ci-gate", str(CASE1_RA6E2_DIR), "--fail-on-critical", "--markdown-out", str(md_out)],
    )
    assert res_pass.exit_code == 0
    assert "PASS" in res_pass.stdout
    assert md_out.exists() and "PASS" in md_out.read_text(encoding="utf-8")


def test_graceful_degradation_without_lceda_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """模拟 Linux CI 等未安装 lceda-pro 环境，确认自愈与 SHA-256 回滚均能无阻塞通过。"""
    import eprj3_eco_pilot.agents.executor_agent as ex_mod
    import eprj3_eco_pilot.agents.orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(ex_mod, "_try_default_bridge", lambda: None)

    orch = EcoMultiAgentOrchestrator()
    assert orch.bridge is None

    res_heal = orch.run(
        EcoRequest(
            project_dir=CASE0_DIR,
            instruction="投产前排雷与成本自愈：检出全部致命设计雷并把扩展库阻容平替为基础库",
            target_designators=["R1", "R2", "R3", "R9"],
            hops=1,
            live_eda=False,
            work_dir=tmp_path / "heal_work",
            out_dir=tmp_path / "heal_out",
        )
    )
    assert res_heal.status == "PASSED"
    assert res_heal.signoff_after is not None and res_heal.signoff_after.health_score == 100
    assert any("未安装 lceda-pro" in n for n in res_heal.client_verify.notes)

    res_rb = orch.run(
        EcoRequest(
            project_dir=CASE2_ROLLBACK_DIR,
            instruction="危险测试指令：强行向右移动 L1 +45 mil 并缩窄板框宽度 -120 mil",
            target_designators=["L1"],
            hops=1,
            live_eda=False,
            work_dir=tmp_path / "rb_work",
            out_dir=tmp_path / "rb_out",
        )
    )
    assert res_rb.status == "ROLLED_BACK"
    assert res_rb.rollback_verified is True
    assert res_rb.sha256_before == res_rb.sha256_after


def test_web_studio_v23_dfm_and_export_endpoints(tmp_path: Path) -> None:
    """验证 Web Studio v2.3 的 /api/project/dfm 与三个投产交付导出端点。"""
    app_inst = create_app(work_root=tmp_path / "studio_work")
    client = TestClient(app_inst)

    assert client.get("/api/health").json()["version"] == "2.7.0"

    r_dfm = client.get("/api/project/dfm?case_id=case4-4layer-294part-audit")
    assert r_dfm.status_code == 200
    dfm_data = r_dfm.json()
    assert dfm_data["layers_count"] == 4
    assert dfm_data["free_prototype_eligible"] is True

    r_bom = client.get("/api/project/export/bom.csv?case_id=case1-ra6e2-mcu-devboard")
    assert r_bom.status_code == 200
    assert "text/csv" in r_bom.headers["content-type"]
    assert "attachment;" in r_bom.headers["content-disposition"]
    assert "C14445" in r_bom.text

    r_cpl = client.get("/api/project/export/cpl.csv?case_id=case1-ra6e2-mcu-devboard")
    assert r_cpl.status_code == 200
    assert "Mid X,Mid Y,Layer,Rotation" in r_cpl.text

    r_html = client.get("/api/project/export/report.html?case_id=case0-tapeout-rescue-autoheal")
    assert r_html.status_code == 200
    assert "text/html" in r_html.headers["content-type"]
    assert "SIGNOFF-01" in r_html.text and "DFM-01" in r_html.text
