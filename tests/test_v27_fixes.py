"""EPRJ3-ECO-Pilot v2.7.0 全量 P1 / P2 / P3 回归与边界容错专项测试。"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
from typer.testing import CliRunner

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.agents.auditor_agent import (
    _check_footprint_match,
    _check_lcsc_and_footprint_integrity,
    verify_semantic_eco_checks,
)
from eprj3_eco_pilot.agents.orchestrator import build_semantic_review_context
from eprj3_eco_pilot.agents.planner_agent import EcoPlannerAgent, answer_circuit_question
from eprj3_eco_pilot.agents.schemas import EcoAction, EcoPlan, LcscVerification
from eprj3_eco_pilot.cli import app
from eprj3_eco_pilot.export_pack import export_production_pack
from eprj3_eco_pilot.llm_client import ProviderRunRecord, UnifiedLLMClient
from eprj3_eco_pilot.mcp_server import handle_jsonrpc_message
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.pcb_dfm import verify_track_widening_clearance
from eprj3_eco_pilot.signoff import find_basic_part
from eprj3_eco_pilot.web import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE0_DIR = REPO_ROOT / "examples" / "case0-tapeout-rescue-autoheal" / "buggy_board"
CLEAN_BREATH_DIR = REPO_ROOT / "examples" / "_fixtures" / "breath555-clean"
RA6E2_DIR = REPO_ROOT / "examples" / "case1-ra6e2-mcu-devboard" / "board"


class _FakeResp:
    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict[str, Any]:
        return self._payload


def test_p1_1_chat_with_tools_executes_last_round_tool_calls_before_final_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1: 跑满 max_rounds 末轮仍返回 tool_calls 时，必须先执行工具并补全 role:tool 再发收敛 user 消息。"""
    client = UnifiedLLMClient(provider_id="deepseek", api_key="sk-test-dummy", model="deepseek-chat")

    round_counter = {"n": 0}
    captured_final_conv: list[dict[str, Any]] = []
    executed_tools: list[tuple[str, dict[str, Any]]] = []

    def fake_post(self, http_client, payload):  # type: ignore[no-untyped-def]
        round_counter["n"] += 1
        r = round_counter["n"]
        return _FakeResp(
            {
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": f"call_round_{r}",
                                    "type": "function",
                                    "function": {
                                        "name": "inspect_component_detail",
                                        "arguments": json.dumps({"designators": [f"R{r}"]}),
                                    },
                                }
                            ],
                        }
                    }
                ],
            }
        )

    def fake_chat_json(self, messages, temperature=0.1):  # type: ignore[no-untyped-def]
        captured_final_conv.extend(messages)
        return (
            {"summary": "ok", "actions": []},
            ProviderRunRecord(
                provider_id="deepseek",
                vendor="DeepSeek",
                model="deepseek-chat",
                duration_ms=10,
                prompt_tokens=30,
                completion_tokens=15,
                passed=True,
                raw_content='{"summary":"ok","actions":[]}',
            ),
        )

    def fake_tool_exec(fn_name: str, args: dict[str, Any]) -> str:
        executed_tools.append((fn_name, args))
        return json.dumps({"ok": True, "args": args})

    monkeypatch.setattr(UnifiedLLMClient, "_post_with_retry", fake_post)
    monkeypatch.setattr(UnifiedLLMClient, "chat_json", fake_chat_json)

    parsed, rec, trace = client.chat_with_tools(
        messages=[{"role": "user", "content": "check board"}],
        tools=[{"type": "function", "function": {"name": "inspect_component_detail", "parameters": {"type": "object"}}}],
        tool_executor=fake_tool_exec,
        max_rounds=2,
    )

    assert parsed["summary"] == "ok"
    assert len(executed_tools) == 2
    assert len(trace) == 2
    assert rec.prompt_tokens == 130

    # 验证最终发给 chat_json 的消息链完全合规：每个含 tool_calls 的 assistant 后紧跟对应 tool_call_id 的 tool 消息
    assert captured_final_conv[-1]["role"] == "user"
    assert captured_final_conv[-2]["role"] == "tool"
    assert captured_final_conv[-2]["tool_call_id"] == "call_round_2"
    assert captured_final_conv[-3]["role"] == "assistant"
    assert captured_final_conv[-3]["tool_calls"][0]["id"] == "call_round_2"


def test_p1_2_auditor_blocks_cross_family_and_ic_footprint_mismatch() -> None:
    """P1-2: 封装零错配应拦截 0603→SOT-223、SOT-23-5→SOT-223 等跨类/跨族替换，同时放行合法同族变体。"""
    assert _check_footprint_match("R0603", "0603")[0] is True
    assert _check_footprint_match("SOT-223-3", "SOT-223")[0] is True
    assert _check_footprint_match("SOP-8", "SOIC-8")[0] is True
    assert _check_footprint_match("DO-214AC", "SMA")[0] is True

    ok1, msg1 = _check_footprint_match("0603", "SOT-223")
    assert ok1 is False and "跨类" in msg1

    ok2, msg2 = _check_footprint_match("SOT-23-5", "SOT-223")
    assert ok2 is False and "错配" in msg2

    ok3, _ = _check_footprint_match("SOIC-8", "QFN-32")
    assert ok3 is False

    # 端到端通过 _check_lcsc_and_footprint_integrity 拦截把 0603 电阻 R3 错换成 SOT-223 (C6186)
    proj = load_project(CLEAN_BREATH_DIR)
    bad_plan = EcoPlan(
        provider_id="deterministic",
        model="rule-engine-v1",
        summary="bad swap",
        actions=[
            EcoAction(
                action_type="update_sch_attrs",
                designator="R3",
                updates={"Supplier Part": "C6186"},
            )
        ],
        lcsc_verifications=[
            LcscVerification(
                lcsc_id="C6186",
                found=True,
                name="AMS1117-3.3",
                manufacturer_part="AMS1117-3.3",
                footprint_name="SOT-223",
                jlcpcb_class="Basic Part",
                source="lcsc_public_api",
            )
        ],
    )
    audit = _check_lcsc_and_footprint_integrity(proj, bad_plan)
    assert audit is not None
    assert audit.passed is False
    assert "SOT-223" in audit.detail


def test_p1_3_deterministic_10k_maps_to_correct_package_basic_part(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-3: 确定性模式按原封装精确查表映射 10k 阻值，不再错映射为 1k (C21190)。"""
    import eprj3_eco_pilot.agents.executor_agent as exec_mod
    import eprj3_eco_pilot.agents.orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)

    # 0603 电阻 R3 -> C25804 (10kΩ 0603)
    res_0603 = EcoMultiAgentOrchestrator().run(
        EcoRequest(
            project_dir=CLEAN_BREATH_DIR,
            instruction="将 R3 阻值改为 10k",
            target_designators=["R3"],
            live_eda=False,
            work_dir=tmp_path / "w0603",
        )
    )
    assert res_0603.status == "PASSED"
    assert len(res_0603.plan.actions) == 1
    assert res_0603.plan.actions[0].updates["Supplier Part"] == "C25804"
    assert res_0603.plan.actions[0].updates["Value"] == "10kΩ"

    # 0402 电阻 R8 (RA6E2) -> C25744 (10kΩ 0402)
    res_0402 = EcoMultiAgentOrchestrator().run(
        EcoRequest(
            project_dir=RA6E2_DIR,
            instruction="将 R8 替换为 10000 欧",
            target_designators=["R8"],
            live_eda=False,
            work_dir=tmp_path / "w0402",
        )
    )
    assert res_0402.status == "PASSED"
    assert res_0402.plan.actions[0].updates["Supplier Part"] == "C25744"


def test_p1_4_missing_designator_and_missing_net_blocked_and_rolled_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-4: 指令显式指向不存在位号 (R999/U99) 或不存在网络 (FAKE_NET) 必须拦截回滚，禁止静默回退。"""
    import eprj3_eco_pilot.agents.executor_agent as exec_mod
    import eprj3_eco_pilot.agents.orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)
    orch = EcoMultiAgentOrchestrator()

    # 1) 不存在位号 R999 换阻
    res_r999 = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH_DIR,
            instruction="将 R999 改为 10k 0603",
            live_eda=False,
            work_dir=tmp_path / "miss_r999",
        )
    )
    assert res_r999.status == "ROLLED_BACK"
    assert res_r999.success is False
    assert res_r999.rollback_verified is True
    assert res_r999.eco_diff.modified_components == []
    assert any((not a.passed and "R999" in a.detail) for a in res_r999.electrical_audits)

    # 2) 不存在位号 U99 移动
    res_u99 = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH_DIR,
            instruction="将 U99 向右移动 +20 mil",
            live_eda=False,
            work_dir=tmp_path / "miss_u99",
        )
    )
    assert res_u99.status == "ROLLED_BACK"
    assert res_u99.success is False
    assert res_u99.rollback_verified is True

    # 3) 不存在网络 FAKE_NET 加粗（不得静默回退加粗 RA6E2 的 +5V）
    res_net = orch.run(
        EcoRequest(
            project_dir=RA6E2_DIR,
            instruction="将 FAKE_NET 电源走线加粗至 12 mil",
            live_eda=False,
            work_dir=tmp_path / "miss_net",
        )
    )
    assert res_net.status == "ROLLED_BACK"
    assert res_net.success is False
    assert res_net.rollback_verified is True
    assert res_net.eco_diff.widened_net_tracks == []
    assert any((not a.passed and "FAKE_NET" in a.detail) for a in res_net.electrical_audits)

    # 4) explicit_actions 含未知位号/未知网络时，executor 捕获并交由 auditor 强制回滚
    res_exec_err = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH_DIR,
            instruction="执行显式动作校验",
            target_designators=["R3"],
            explicit_actions=[
                EcoAction(action_type="move_pcb_component", designator="U99", dx_mil=10.0),
                EcoAction(action_type="widen_pcb_net_tracks", net_name="FAKE_NET", target_width_mil=12.0),
            ],
            live_eda=False,
            work_dir=tmp_path / "exec_err",
        )
    )
    assert res_exec_err.status == "ROLLED_BACK"
    assert len(res_exec_err.client_verify.execution_errors) == 2
    assert any(not a.passed and a.check == "变更目标合法性与执行完整性" for a in res_exec_err.electrical_audits)


def test_p2_1_export_pack_auto_embeds_eco_and_ai_review_via_cli_and_mcp(tmp_path: Path) -> None:
    """P2-1: CLI / MCP / export_production_pack 自动探测 eco_run_result.json 并在 HTML 中内嵌 ECO 与 AI 审图。"""
    work_dir = tmp_path / "proj_copy"
    shutil.copytree(CLEAN_BREATH_DIR, work_dir)
    out_dir = tmp_path / "pack_out"
    out_dir.mkdir(parents=True, exist_ok=True)

    fake_eco = {
        "provider": "deepseek",
        "plan": {"model": "deepseek-chat", "reasoning_summary": "依据 TP4056 公式将 R3 更换为 4.7kΩ。"},
        "eco_diff": {
            "modified_components": [{"designator": "R3", "changes": {"Value": ["3k", "4.7kΩ"]}}],
            "widened_net_tracks": [],
        },
        "ai_review": {
            "model": "deepseek-chat",
            "summary": "方向 9 深度语义审图通过，无耐压越界风险。",
            "semantic_findings": [
                {"severity": "INFO", "title": "去耦裕量良好", "detail": "U1 VCC 旁路完备", "suggestion": "保持现状"}
            ],
        },
    }
    (tmp_path / "eco_run_result.json").write_text(json.dumps(fake_eco, ensure_ascii=False), encoding="utf-8")

    # 1) 直接函数调用（自动从父目录探测）
    files = export_production_pack(load_project(work_dir), out_dir)
    html_text = files["report_html"].read_text(encoding="utf-8")
    assert "零、AI 工程变更单" in html_text
    assert "附、方向 9 AI 深度电路语义评审" in html_text
    assert "依据 TP4056 公式" in html_text

    # 2) CLI export-pack
    runner = CliRunner()
    cli_out = tmp_path / "cli_pack"
    res_cli = runner.invoke(app, ["export-pack", str(work_dir), "--out-dir", str(cli_out)])
    assert res_cli.exit_code == 0
    assert "零、AI 工程变更单" in (cli_out / "signoff_report.html").read_text(encoding="utf-8")

    # 3) MCP export_jlcpcb_pack
    mcp_out = tmp_path / "mcp_pack"
    resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {
                "name": "export_jlcpcb_pack",
                "arguments": {
                    "project_dir": str(work_dir),
                    "out_dir": str(mcp_out),
                    "eco_result_path": str(tmp_path / "eco_run_result.json"),
                },
            },
        }
    )
    assert resp is not None and "result" in resp
    assert "附、方向 9 AI 深度电路语义评审" in (mcp_out / "signoff_report.html").read_text(encoding="utf-8")


def test_p2_2_web_api_unknown_provider_returns_400_chinese_json() -> None:
    """P2-2: Web API 传入未知 provider 应返回 HTTP 400 中文 JSON，绝不抛出裸 HTTP 500。"""
    client = TestClient(create_app())

    r1 = client.post(
        "/api/eco/run",
        json={
            "case_id": "case1-ra6e2-mcu-devboard",
            "instruction": "检查供电",
            "provider": "nonexistent_vendor_xyz",
        },
    )
    assert r1.status_code == 400
    assert "未知" in r1.json()["detail"] or "参数错误" in r1.json()["detail"]

    r2 = client.post("/api/llm/test", json={"provider": "nonexistent_vendor_xyz"})
    assert r2.status_code == 400
    assert "无效" in r2.json()["detail"] or "未知" in r2.json()["detail"]

    r3 = client.post(
        "/api/project/ai-review",
        json={"case_id": "case1-ra6e2-mcu-devboard", "provider": "nonexistent_vendor_xyz"},
    )
    assert r3.status_code == 400
    assert "失败" in r3.json()["detail"]

    r4 = client.post(
        "/api/eco/stream",
        json={
            "case_id": "case1-ra6e2-mcu-devboard",
            "instruction": "检查供电",
            "provider": "nonexistent_vendor_xyz",
        },
    )
    assert r4.status_code == 400


def test_p2_3_circuit_advisor_registers_fifth_tool_and_guards_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-3: answer_circuit_question 必须注册全部 5 个工具（含 lookup_lcsc_part）并对未知工具名做分支守卫。"""
    captured_tool_names: list[str] = []
    tool_outputs: dict[str, Any] = {}

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=5, temperature=0.1, fallback_context_builder=None):  # type: ignore[no-untyped-def]
        captured_tool_names.extend([t["function"]["name"] for t in tools])
        tool_outputs["lcsc"] = json.loads(tool_executor("lookup_lcsc_part", {"lcsc_ids": ["C23162"]}))
        tool_outputs["unknown"] = json.loads(tool_executor("not_a_real_tool", {}))
        return (
            {"answer": "ok", "referenced_designators": ["R3"], "referenced_nets": ["PROG"], "suggested_eco_instruction": ""},
            ProviderRunRecord(
                provider_id="deepseek",
                vendor="DeepSeek",
                model="deepseek-chat",
                duration_ms=5,
                passed=True,
            ),
            [],
        )

    monkeypatch.setattr(UnifiedLLMClient, "chat_with_tools", fake_chat_with_tools)

    proj = load_project(CLEAN_BREATH_DIR)
    ans = answer_circuit_question(proj, question="查一下 C23162", provider="deepseek", api_key="sk-dummy")
    assert ans["answer"] == "ok"
    assert len(captured_tool_names) == 11
    assert {
        "lookup_lcsc_part",
        "discover_dividers",
        "plan_divider_dc",
        "plan_adc_sampling",
        "plan_adc_clock",
        "plan_buck_feedback",
        "plan_current_shunt",
    }.issubset(captured_tool_names)
    assert tool_outputs["lcsc"]["verifications"][0]["found"] is True
    assert "error" in tool_outputs["unknown"] and "未知工具" in tool_outputs["unknown"]["error"]


def test_p2_4_offline_lcsc_degradation_and_public_api_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """P2-4 & P3: 断网时拦截假料号 C88888888、仅豁免原 BOM 既有料号；联网查无此料时标明 source=lcsc_public_api。"""
    import eprj3_eco_pilot.agents.planner_agent as pa

    planner = EcoPlannerAgent(bridge=None)

    # 1) 模拟断网 (fetch_lcsc_public_part -> None)
    monkeypatch.setattr(pa, "fetch_lcsc_public_part", lambda cid: None)
    res_offline = planner._verify_lcsc_parts(
        ["C88888888", "C60490"],
        live_eda=False,
        existing_bom_lcsc={"C60490"},
    )
    by_id = {v.lcsc_id: v for v in res_offline}
    assert by_id["C88888888"].found is False
    assert by_id["C88888888"].source == "offline_unverified"
    assert by_id["C60490"].found is True
    assert by_id["C60490"].source == "offline_unverified"

    # 2) 模拟联网查无此料 (fetch_lcsc_public_part -> {"found": False})
    monkeypatch.setattr(pa, "fetch_lcsc_public_part", lambda cid: {"found": False})
    res_not_found = planner._verify_lcsc_parts(["C77777777"], live_eda=False)
    assert res_not_found[0].found is False
    assert res_not_found[0].source == "lcsc_public_api"


def test_p2_5_chinese_basic_part_health_board_local_swap_and_52_catalog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P2-5: 中文'基础库'归一化通过、健康板局部换阻不被'基础库'遮蔽、find_basic_part 覆盖 52 颗全库。"""
    import eprj3_eco_pilot.agents.executor_agent as exec_mod
    import eprj3_eco_pilot.agents.orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)
    # 1) find_basic_part 命中扩展 E24 中的 2.2kΩ 0603 (C4190) 与 0Ω 0603 (C21189)
    p_2k2 = find_basic_part("R", 2200.0, "0603")
    assert p_2k2 is not None and p_2k2["lcsc_part"] == "C4190"
    p_0r = find_basic_part("R", 0.0, "0603")
    assert p_0r is not None and p_0r["lcsc_part"] == "C21189"

    # 2) verify_semantic_eco_checks 接受中文 "基础库"
    proj = load_project(CLEAN_BREATH_DIR)
    for sc in proj.sch_components:
        if sc.designator == "R3":
            sc.jlcpcb_part_class = "基础库"
            sc.lcsc_part = "C23162"
            sc.value = "4.7kΩ"
    ok, _ = verify_semantic_eco_checks(
        proj,
        {
            "component_checks": [
                {"designator": "R3", "allowed_lcsc": ["C23162"], "require_basic_part": True, "ohms_range": [4500, 4900]}
            ]
        },
    )
    assert ok is True

    # 3) 健康板指令包含 "基础库" 时仍执行局部换阻，不被 is_heal_mode 遮蔽
    res = EcoMultiAgentOrchestrator().run(
        EcoRequest(
            project_dir=CLEAN_BREATH_DIR,
            instruction="把 R3 换成 4.7k 基础库电阻",
            target_designators=["R3"],
            live_eda=False,
            work_dir=tmp_path / "health_swap",
        )
    )
    assert res.status == "PASSED"
    assert len(res.plan.actions) == 1
    assert res.plan.actions[0].designator == "R3"
    assert res.plan.actions[0].updates["Supplier Part"] == "C23162"


def test_p3_cli_errors_pad_clearance_drc_semantic_passives_and_ui_markup(tmp_path: Path) -> None:
    """P3: CLI 单行中文报错与文案、同层异网焊盘净距校验、方向 9 核心 IC 关联阻容与前端体验契约。"""
    runner = CliRunner()

    # 1) CLI 空目录 / 未知 -t 单行中文报错（无裸 Traceback）
    empty_dir = tmp_path / "empty_board"
    empty_dir.mkdir()
    r_empty = runner.invoke(app, ["inspect", str(empty_dir)])
    assert r_empty.exit_code == 1
    assert "错误：" in r_empty.stdout and "Traceback" not in r_empty.stdout

    r_bad_t = runner.invoke(app, ["impact", str(CLEAN_BREATH_DIR), "-t", "R999"])
    assert r_bad_t.exit_code == 1
    assert "错误：" in r_bad_t.stdout and "R999" in r_bad_t.stdout and "Traceback" not in r_bad_t.stdout

    r_help = runner.invoke(app, ["run-cases", "--help"], env={"COLUMNS": "140"})
    assert r_help.exit_code == 0
    assert "Case 0" in r_help.stdout

    # 2) 方向 9 审图上下文为 U1 / U3 附带直连关联阻容 (connected_passives)
    proj_clean = load_project(CLEAN_BREATH_DIR)
    ctx = build_semantic_review_context(proj_clean)
    ic_map = {ic["designator"]: ic for ic in ctx["active_components_and_interfaces"]}
    assert "U1" in ic_map and "connected_passives" in ic_map["U1"]
    u1_passives = {p["designator"] for p in ic_map["U1"]["connected_passives"]}
    assert "R3" in u1_passives

    # 3) 同层异网 SMD 焊盘净距校验：移除其他走线与过孔，证明仅靠 SMD 焊盘 OBB 几何也能精准拦截短路
    proj_before = load_project(RA6E2_DIR)
    proj_after = proj_before.model_copy(deep=True)
    from eprj3_eco_pilot.models import PcbTrack
    from eprj3_eco_pilot.pcb_dfm import _extract_world_smd_and_th_pads

    pads = [p for p in _extract_world_smd_and_th_pads(proj_after) if p["layer_id"] == 1 and p["net_upper"] != "+5V"]
    assert pads, "RA6E2 应提取到顶层 SMD 焊盘"
    target_pad = pads[0]
    proj_before.pcb_tracks = []
    proj_after.pcb_tracks = []
    proj_after.pcb_vias = []
    fake_before_track = PcbTrack(
        record_id="TEST_PAD_CLR_SEG",
        net_name="+5V",
        layer_id=1,
        start_x=target_pad["wx"] - 10.0,
        start_y=target_pad["wy"] + target_pad["hh"] + 6.0,
        end_x=target_pad["wx"] + 10.0,
        end_y=target_pad["wy"] + target_pad["hh"] + 6.0,
        width=6.0,
    )
    fake_after_track = fake_before_track.model_copy(update={"width": 16.0})
    proj_before.pcb_tracks.append(fake_before_track)
    proj_after.pcb_tracks.append(fake_after_track)
    ok_clr, clr_msg = verify_track_widening_clearance(proj_before, proj_after)
    assert ok_clr is False
    assert "PAD:" in clr_msg

    # 3.5) CLI eco 事件日志保留 [orchestrator:init] 方括号不被 Rich Markup 吞掉
    import eprj3_eco_pilot.agents.executor_agent as exec_mod
    import eprj3_eco_pilot.agents.orchestrator as orch_mod

    orig_o, orig_e = orch_mod._try_default_bridge, exec_mod._try_default_bridge
    try:
        orch_mod._try_default_bridge = lambda: None  # type: ignore[assignment]
        exec_mod._try_default_bridge = lambda: None  # type: ignore[assignment]
        r_eco = runner.invoke(
            app,
            ["eco", str(CLEAN_BREATH_DIR), "-i", "只读审计当前工程", "--no-live"],
            env={"COLUMNS": "140"},
        )
    finally:
        orch_mod._try_default_bridge = orig_o  # type: ignore[assignment]
        exec_mod._try_default_bridge = orig_e  # type: ignore[assignment]
    assert r_eco.exit_code == 0
    assert "[orchestrator:init]" in r_eco.stdout

    # 4) Web Studio 前端 HTML 契约：内联 favicon、动态省钱标签、API Key URL 警示、全局基线切换与同名胶囊消歧
    html_src = (REPO_ROOT / "src" / "eprj3_eco_pilot" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert 'rel="icon" type="image/svg+xml"' in html_src
    assert 'id="ov-save-label"' in html_src
    assert 'id="llm-key-warn"' in html_src
    assert "autoSwitchedForLlm" in html_src
    assert "titleCounts[key] > 1" in html_src
    assert 'dfm_after.dfm_score > parsed.dfm_before.dfm_score' in html_src
    assert '<span class="ver-tag">v2.7</span>' in html_src


def test_p3_incremental_format_validate_short_circuit_and_sha256_reuse(tmp_path: Path) -> None:
    """增量与短路 format validate：strict=0 不重复跑 lenient，改版后仅重验 SHA-256 变化的容器文件。"""
    from eprj3_eco_pilot.cli_bridge import FormatValidationResult, LcedaCliBridge

    calls: list[tuple[str, bool]] = []

    class _CountingBridge(LcedaCliBridge):
        def __init__(self) -> None:
            self.executable = Path("fake-lceda-pro")

        def format_validate(  # type: ignore[override]
            self,
            file_path: Path,
            lenient: bool = False,
            no_schema: bool = False,
            max_problems: int | None = None,
        ) -> FormatValidationResult:
            calls.append((file_path.name, lenient))
            # 模拟 PCB 文件 strict 有 1 个历史告警（需补跑 lenient），SCH 文件 strict=0（直接短路）
            is_pcb = file_path.suffix.lower() == ".epcb2"
            err_cnt = (1 if not lenient else 0) if is_pcb else 0
            return FormatValidationResult(
                file_path=file_path,
                passed=(err_cnt == 0),
                error_count=err_cnt,
                lenient=lenient,
            )

    bridge = _CountingBridge()
    orch = EcoMultiAgentOrchestrator(bridge=bridge)

    # 1) 只改原理图电阻 R3（不改 PCB）：改版前 SCH 跑 1 次 strict(短路)、PCB 跑 2 次(strict+lenient)；
    #    改版后仅重跑发生字节变化的 1 个 .esch2（1 次 strict 短路），未改动的 .epcb2 0 次重复调用！
    res = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH_DIR,
            instruction="将 R3 阻值改为 10k",
            target_designators=["R3"],
            live_eda=False,
            work_dir=tmp_path / "inc_sch",
        )
    )
    assert res.status == "PASSED"
    assert res.client_verify.format_before_strict_errors == 1
    assert res.client_verify.format_after_strict_errors == 1
    assert res.client_verify.format_after_lenient_passed is True
    pcb_calls = [c for c in calls if c[0].lower().endswith(".epcb2")]
    sch_calls = [c for c in calls if c[0].lower().endswith(".esch2")]
    # PCB 仅基线 1 次 strict + 1 次 lenient，改版后完全 SHA-256 复用
    assert len(pcb_calls) == 2
    # SCH 无 strict 错误，基线 1 次 + 改版后仅改动页 1 次，全部跳过 lenient
    assert all(lenient is False for _, lenient in sch_calls)
    assert len(sch_calls) == 2

    # 2) 只读审计（0 字节改动）：改版后 0 额外 format validate 调用
    calls.clear()
    res_ro = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH_DIR,
            instruction="只读审计当前工程",
            target_designators=["R3"],
            live_eda=False,
            work_dir=tmp_path / "inc_ro",
        )
    )
    assert res_ro.status == "PASSED"
    # 基线 1 次 SCH strict + 2 次 PCB (strict+lenient) = 3 次，改版后 0 次
    assert len(calls) == 3


def test_p3_deterministic_multi_target_batch_swap(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """确定性模式支持多目标位号批量同规格替换（将 R4、R5 同时改为 10k 基础库电阻）。"""
    import eprj3_eco_pilot.agents.executor_agent as exec_mod
    import eprj3_eco_pilot.agents.orchestrator as orch_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)

    res = EcoMultiAgentOrchestrator().run(
        EcoRequest(
            project_dir=CLEAN_BREATH_DIR,
            instruction="将 R4、R5 改为 10k 基础库电阻",
            live_eda=False,
            work_dir=tmp_path / "batch_swap",
        )
    )
    assert res.status == "PASSED"
    act_by_des = {a.designator: a for a in res.plan.actions}
    assert set(act_by_des.keys()) == {"R4", "R5"}
    assert act_by_des["R4"].updates["Supplier Part"] == "C25804"
    assert act_by_des["R5"].updates["Supplier Part"] == "C25804"
    updated = load_project(res.work_project_dir)
    sch_map = {c.designator: c for c in updated.sch_components if not c.is_power_or_port and c.designator}
    assert sch_map["R4"].lcsc_part == "C25804"
    assert sch_map["R5"].lcsc_part == "C25804"
