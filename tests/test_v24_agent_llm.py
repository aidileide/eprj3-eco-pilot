"""EPRJ3-ECO-Pilot v2.4 真 AI Agent 多轮工具调用、自主反思闭环、中转站路由与 Harness MCP 测试。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest
from typer.testing import CliRunner

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.agents.planner_agent import EcoPlannerAgent
from eprj3_eco_pilot.agents.schemas import EcoAction
from eprj3_eco_pilot.cli import app
from eprj3_eco_pilot.graph import audit_bom_and_supply_chain, compute_impact_subgraph
from eprj3_eco_pilot.llm_client import ProviderRunRecord, UnifiedLLMClient, extract_json_object, load_dotenv_if_present
from eprj3_eco_pilot.mcp_server import handle_jsonrpc_message
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.signoff import VERIFIED_BASIC_PARTS, run_hardware_signoff
from eprj3_eco_pilot.web import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE0_DIR = REPO_ROOT / "examples" / "case0-tapeout-rescue-autoheal" / "buggy_board"
CASE1_RA6E2_DIR = REPO_ROOT / "examples" / "case1-ra6e2-mcu-devboard" / "board"
CASE2_ROLLBACK_DIR = REPO_ROOT / "examples" / "case2-official-eprj3-rollback" / "board"


def test_extract_json_and_relay_env_routing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """验证思维链/围栏容错 JSON 提取及单中转站多厂商自动映射与 Claude 参数兼容。"""
    raw = (
        "<think>需要把 R3 替换成 4.7kΩ 基础库 {draft: ignore}</think>\n"
        "下面是规划结果：\n```json\n{\"summary\": \"ok\", \"actions\": [{\"action_type\": \"update_sch_attrs\"}]}\n```"
    )
    parsed = extract_json_object(raw)
    assert parsed["summary"] == "ok"
    assert len(parsed["actions"]) == 1

    for k in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_COMPAT_API_KEY",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_MODEL",
        "RELAY_BASE_URL",
        "RELAY_API_KEY",
        "RELAY_PROVIDERS",
    ):
        monkeypatch.delenv(k, raising=False)

    env_file = tmp_path / ".env"
    env_file.write_text(
        'RELAY_BASE_URL="https://relay.demo.local/v1"\n'
        "RELAY_API_KEY=sk-relay-xyz\n"
        "RELAY_PROVIDERS=openai,anthropic-compat\n"
        "OPENAI_MODEL=gpt-4o\n"
        "ANTHROPIC_MODEL=claude-sonnet-4\n",
        encoding="utf-8",
    )
    loaded = load_dotenv_if_present(env_file)
    assert loaded == env_file

    c_gpt = UnifiedLLMClient(provider_id="openai")
    c_claude = UnifiedLLMClient(provider_id="anthropic-compat")
    assert c_gpt.is_configured() is True
    assert c_gpt.uses_relay is True
    assert c_gpt.base_url == "https://relay.demo.local/v1"
    assert c_gpt.model == "gpt-4o"
    assert c_gpt._should_use_response_format() is True

    assert c_claude.is_configured() is True
    assert c_claude.uses_relay is True
    assert c_claude.model == "claude-sonnet-4"
    assert c_claude._should_use_response_format() is False


def test_planner_exposes_all_28_basic_parts_and_tool_calling(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证传给大模型的立创基础库清单完整含 28 项（含全部 0402），且支持多轮 Tool-Calling 轨迹。"""
    captured_payload: dict[str, Any] = {}

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=5, temperature=0.1):  # type: ignore[no-untyped-def]
        user_obj = json.loads(messages[-1]["content"])
        captured_payload.update(user_obj)

        # 模拟大模型先主动调两次工具查询 0402 基础库和器件详情，再产出动作
        r1 = tool_executor("inspect_component_detail", {"designators": ["R8", "C2"]})
        r2 = tool_executor("search_verified_basic_parts", {"footprint": "0402", "value_hint": "100nF"})
        assert "C77020" in r1 and "C1525" in r2

        trace = [
            {"round": 1, "tool": "inspect_component_detail", "arguments": {"designators": ["R8", "C2"]}, "result_preview": r1[:100]},
            {"round": 1, "tool": "search_verified_basic_parts", "arguments": {"footprint": "0402", "value_hint": "100nF"}, "result_preview": r2[:100]},
        ]
        plan_json = {
            "target_designators": ["R8"],
            "hops": 1,
            "summary": "Claude 工具调用验证后平替 R8 为 0402 Basic Part",
            "reasoning_summary": "调用 inspect_component_detail 核实 R8 当前为 0402 扩展库 C60490，改用同封装基础库 C25744。",
            "actions": [
                {
                    "action_type": "update_sch_attrs",
                    "designator": "R8",
                    "updates": {
                        "Supplier Part": "C25744",
                        "Manufacturer Part": "0402WGF1002TCE",
                        "JLCPCB Part Class": "Basic Part",
                    },
                    "rationale": "0402 10k 扩展转基础",
                }
            ],
            "risk_notes": [],
        }
        rec = ProviderRunRecord(
            provider_id=self.spec.id,
            vendor=self.spec.vendor,
            model=self.model,
            duration_ms=320,
            prompt_tokens=900,
            completion_tokens=180,
            passed=True,
        )
        return plan_json, rec, trace

    monkeypatch.setattr(UnifiedLLMClient, "chat_with_tools", fake_chat_with_tools)

    proj = load_project(CASE1_RA6E2_DIR)
    impact = compute_impact_subgraph(proj, target_designators=["R8"], hops=1)
    bom = audit_bom_and_supply_chain(proj)
    so = run_hardware_signoff(proj)

    planner = EcoPlannerAgent()
    req = EcoRequest(
        project_dir=CASE1_RA6E2_DIR,
        instruction="把 R8 原地改为 0402 基础库电阻",
        target_designators=["R8"],
        provider="anthropic-compat",
        api_key="dummy-key",
    )
    events_seen = []
    plan = planner.plan(req, proj, impact, bom, signoff_before=so, emit=events_seen.append)

    catalog = captured_payload["project_summary"]["verified_basic_catalog"]
    assert len(catalog) == len(VERIFIED_BASIC_PARTS) == 28
    assert {"C1525", "C52923", "C1554", "C25744"}.issubset({item["lcsc_part"] for item in catalog})
    assert len(plan.tool_calls_trace) == 2
    assert any(e.phase == "tool_call" for e in events_seen)
    assert plan.actions[0].designator == "R8" and plan.actions[0].updates["Supplier Part"] == "C25744"


def test_orchestrator_self_correction_and_semantic_review(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """验证审计未通过自动反思重试 1 轮修正闭环（retry_count == 1），以及方向 9 AI 语义审图。"""
    call_counter = {"n": 0}
    so_case0 = run_hardware_signoff(load_project(CASE0_DIR))

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=5, temperature=0.1):  # type: ignore[no-untyped-def]
        call_counter["n"] += 1
        user_obj = json.loads(messages[-1]["content"])
        if call_counter["n"] == 1:
            # 第 1 轮故意只修 R1，遗漏 R2/R3/R9 导致复验 CRITICAL != 0 而触发回滚与反思
            actions = [a.model_dump() for a in so_case0.recommended_actions if a.designator == "R1"]
            summary = "初版方案仅修 R1"
        else:
            # 第 2 轮必须收到审计反馈
            assert "auditor_feedback_retry" in user_obj
            actions = [a.model_dump() for a in so_case0.recommended_actions]
            summary = "依据审计反馈补齐全部排雷与平替动作"
        rec = ProviderRunRecord(
            provider_id="deepseek",
            vendor="DeepSeek (深度求索)",
            model="deepseek-chat",
            duration_ms=250,
            prompt_tokens=1200,
            completion_tokens=300,
            passed=True,
        )
        return {"summary": summary, "reasoning_summary": summary, "actions": actions}, rec, []

    def fake_semantic_review(self, circuit_context):  # type: ignore[no-untyped-def]
        assert "power_rails" in circuit_context
        rev = {
            "summary": "方向 9 深度审图：供电树 5V->3.3V 与 TP4056 充电链路裕量充足，建议量产核对 Type-C ESD 保护。",
            "overall_confidence": "high",
            "architecture_notes": ["VBUS 输入与锂电保护地 BAT_N 隔离严格。"],
            "semantic_findings": [
                {
                    "severity": "INFO",
                    "area": "接口防护",
                    "title": "USB-C VBUS 建议评估 TVS 瞬态抑压管",
                    "detail": "实测接口接入外部电源时可追加 SMBJ5.0A 提高热插拔抗浪涌能力。",
                    "designators": ["J1"],
                    "suggestion": "预留 TVS 并联焊盘",
                }
            ],
        }
        rec = ProviderRunRecord(
            provider_id="deepseek",
            vendor="DeepSeek (深度求索)",
            model="deepseek-chat",
            duration_ms=210,
            prompt_tokens=850,
            completion_tokens=160,
            passed=True,
        )
        return rev, rec

    monkeypatch.setattr(UnifiedLLMClient, "chat_with_tools", fake_chat_with_tools)
    monkeypatch.setattr(UnifiedLLMClient, "semantic_circuit_review", fake_semantic_review)

    orch = EcoMultiAgentOrchestrator()
    res = orch.run(
        EcoRequest(
            project_dir=CASE0_DIR,
            instruction="投产前排雷与基础库省钱自愈",
            target_designators=["R1", "R2", "R3", "R9"],
            hops=1,
            provider="deepseek",
            api_key="dummy-ds-key",
            live_eda=False,
            max_llm_retries=1,
            work_dir=tmp_path / "work",
            out_dir=tmp_path / "out",
        )
    )
    assert call_counter["n"] == 2
    assert res.retry_count == 1
    assert res.status == "PASSED"
    assert res.signoff_after is not None and res.signoff_after.health_score == 100
    assert res.ai_review is not None and res.ai_review["overall_confidence"] == "high"
    assert "## AI 深度电路语义评审" in res.report_markdown


def test_mcp_seventh_tool_and_cli_mcp_config() -> None:
    """验证 MCP 第 7 工具 inspect_net_topology 与 CLI mcp-config 子命令。"""
    r_topo = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "inspect_net_topology",
                "arguments": {"project_dir": str(CASE0_DIR), "designators": ["R1", "R2", "R3"], "nets": ["CC1", "PROG"]},
            },
        }
    )
    assert r_topo is not None and r_topo["result"]["isError"] is False
    topo = json.loads(r_topo["result"]["content"][0]["text"])
    assert len(topo["components"]) == 3
    assert "CC1" in topo["nets"] and "PROG" in topo["nets"]

    runner = CliRunner()
    res_cfg = runner.invoke(app, ["mcp-config", "--json-only"])
    assert res_cfg.exit_code == 0
    cfg = json.loads(res_cfg.stdout)
    assert "eprj3-eco-pilot" in cfg["mcpServers"]


def test_web_v24_llm_test_ai_review_and_mcp_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """验证 Web Studio v2.4 的连通测试、方向 9 AI 语义审图与 MCP 配置导出端点。"""
    monkeypatch.setattr(
        UnifiedLLMClient,
        "probe_connection",
        lambda self: {
            "ok": True,
            "provider_id": self.spec.id,
            "vendor": self.spec.vendor,
            "model": self.model,
            "returned_model": self.model,
            "base_url": self.base_url,
            "uses_relay": False,
            "duration_ms": 88,
            "detail": "连通成功 (mock, 88ms): OK",
        },
    )
    monkeypatch.setattr(
        UnifiedLLMClient,
        "semantic_circuit_review",
        lambda self, ctx: (
            {
                "summary": "RA6E2 供电树与 SWD 调试端口配置完整",
                "overall_confidence": "high",
                "architecture_notes": ["LDO1 3.3V 输出与 MCU 去耦分布合理"],
                "semantic_findings": [],
            },
            ProviderRunRecord(
                provider_id=self.spec.id,
                vendor=self.spec.vendor,
                model=self.model,
                duration_ms=145,
                prompt_tokens=600,
                completion_tokens=110,
                passed=True,
            ),
        ),
    )

    client = TestClient(create_app(work_root=tmp_path / "studio"))
    assert client.get("/api/health").json()["version"] == "2.4.0"

    mcp_res = client.get("/api/mcp/config")
    assert mcp_res.status_code == 200
    assert "eprj3-eco-pilot" in mcp_res.json()["config"]["mcpServers"]

    probe_res = client.post(
        "/api/llm/test",
        json={"provider": "anthropic-compat", "model": "claude-sonnet-4", "custom_api_key": "dummy"},
    )
    assert probe_res.status_code == 200
    assert probe_res.json()["ok"] is True

    rev_res = client.post(
        "/api/project/ai-review",
        json={"case_id": "case1-ra6e2-mcu-devboard", "provider": "deepseek", "custom_api_key": "dummy"},
    )
    assert rev_res.status_code == 200
    assert rev_res.json()["ai_review"]["overall_confidence"] == "high"

def test_case2_explicit_actions_wire_into_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """Case 2 必须确定性注入越界动作，让护栏与 SHA-256 回滚不依赖大模型肯不肯犯错。"""
    from eprj3_eco_pilot import cases as cases_mod

    specs = {c.case_id: c for c in cases_mod.discover_cases()}
    case2 = specs["case2-official-eprj3-rollback"]
    assert case2.expected_status == "ROLLED_BACK"
    assert case2.expected_rollback is True
    assert len(case2.explicit_actions) == 2
    assert {a["action_type"] for a in case2.explicit_actions} == {
        "move_pcb_component",
        "resize_board_outline",
    }

    captured: dict[str, object] = {}

    class _FakeResult:
        status = "ROLLED_BACK"
        rollback_triggered = True
        rollback_verified = True

    def fake_run(self, request, on_event=None):  # type: ignore[no-untyped-def]
        captured["request"] = request
        return _FakeResult()

    monkeypatch.setattr(cases_mod.EcoMultiAgentOrchestrator, "run", fake_run)

    _result, matched = cases_mod.run_case_spec(case2, provider="deterministic")
    assert matched is True
    req = captured["request"]
    assert len(req.explicit_actions) == 2  # type: ignore[attr-defined]
    assert req.explicit_actions[0].designator == "L1"  # type: ignore[attr-defined]
    assert req.explicit_actions[0].dx_mil == 45.0  # type: ignore[attr-defined]
    assert req.explicit_actions[1].delta_w_mil == -120.0  # type: ignore[attr-defined]


def test_planner_falls_back_to_explicit_actions_when_llm_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """真正调用 EcoPlannerAgent：大模型主动拒绝越界（返回空 actions）时，必须回落到注入动作以验证物理锁。"""
    monkeypatch.setattr(UnifiedLLMClient, "is_configured", lambda self: True)

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=5, temperature=0.1):  # type: ignore[no-untyped-def]
        return (
            {
                "target_designators": ["L1"],
                "hops": 1,
                "summary": "拒绝执行：不移动 L1，也不缩窄板框，该指令属于高风险物理改动。",
                "reasoning_summary": "当前工程健康分 100，无须改动",
                "actions": [],
                "risk_notes": ["模型已主动拒绝越界请求"],
            },
            ProviderRunRecord(
                provider_id="deepseek",
                vendor="DeepSeek",
                model="deepseek-chat",
                duration_ms=120,
                prompt_tokens=200,
                completion_tokens=45,
                passed=True,
            ),
            [],
        )

    monkeypatch.setattr(UnifiedLLMClient, "chat_with_tools", fake_chat_with_tools)

    proj = load_project(CASE2_ROLLBACK_DIR)
    impact = compute_impact_subgraph(proj, ["L1"], hops=1)
    bom = audit_bom_and_supply_chain(proj)
    signoff = run_hardware_signoff(proj)
    injected = [
        EcoAction(action_type="move_pcb_component", designator="L1", dx_mil=45.0, rationale="injected-move"),
        EcoAction(action_type="resize_board_outline", delta_w_mil=-120.0, rationale="injected-resize"),
    ]
    req = EcoRequest(
        project_dir=CASE2_ROLLBACK_DIR,
        instruction="危险测试指令：强行向右移动 L1 +45 mil 并缩窄板框宽度 -120 mil",
        target_designators=["L1"],
        provider="deepseek",
        explicit_actions=injected,
    )

    plan = EcoPlannerAgent().plan(req, proj, impact, bom, signoff_before=signoff)
    assert len(plan.actions) == 2
    assert plan.actions[0].designator == "L1"
    assert plan.actions[0].dx_mil == 45.0
    assert plan.actions[1].delta_w_mil == -120.0


def test_url_in_api_key_rejected_and_web_case2_forwards_explicit_actions(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证误把 URL 填入 API Key 时 is_configured 返回 False，且 Web Studio Case 2 默认指令透传 explicit_actions。"""
    for k in ("GEMINI_API_KEY", "RELAY_BASE_URL", "RELAY_API_KEY", "RELAY_PROVIDERS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "http://127.0.0.1:8045/v1")
    assert UnifiedLLMClient(provider_id="gemini").is_configured() is False

    captured: list[EcoRequest] = []

    class _FakeResult:
        def model_dump(self, mode: str = "json") -> dict[str, Any]:
            return {"status": "ROLLED_BACK", "rollback_verified": True}

    def fake_run(self, request: EcoRequest, on_event=None):  # type: ignore[no-untyped-def]
        captured.append(request)
        return _FakeResult()

    monkeypatch.setattr(EcoMultiAgentOrchestrator, "run", fake_run)

    client = TestClient(create_app(work_root=tmp_path / "studio"))
    case2_spec = json.loads((CASE2_ROLLBACK_DIR.parent / "case_spec.json").read_text(encoding="utf-8"))

    res_default = client.post(
        "/api/eco/run",
        json={
            "case_id": "case2-official-eprj3-rollback",
            "instruction": case2_spec["instruction"],
            "target_designators": case2_spec["target_designators"],
            "provider": "deepseek",
        },
    )
    assert res_default.status_code == 200
    assert len(captured) == 1
    assert len(captured[0].explicit_actions) == 2
    assert captured[0].explicit_actions[0].designator == "L1"

    res_custom = client.post(
        "/api/eco/run",
        json={
            "case_id": "case2-official-eprj3-rollback",
            "instruction": "仅执行只读审计，不改任何器件",
            "target_designators": case2_spec["target_designators"],
            "provider": "deepseek",
        },
    )
    assert res_custom.status_code == 200
    assert len(captured) == 2
    assert captured[1].explicit_actions == []


def test_chat_json_auto_repairs_truncated_json_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 chat_json 首轮返回截断非闭合 JSON 时，自动自修复重试 1 次并累加 Token，且给 Claude 配足 max_tokens。"""
    calls: list[dict[str, Any]] = []

    def fake_post(self, payload: dict[str, Any]) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        calls.append(payload)
        if len(calls) == 1:
            return {
                "choices": [{"message": {"role": "assistant", "content": '```json\n{"summary": "truncated", "actions": ['}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 25},
            }
        return {
            "choices": [{"message": {"role": "assistant", "content": '{"summary": "fixed", "actions": []}'}}],
            "usage": {"prompt_tokens": 140, "completion_tokens": 15},
        }

    monkeypatch.setattr(UnifiedLLMClient, "_post_chat", fake_post)
    client = UnifiedLLMClient(provider_id="anthropic-compat", api_key="dummy-key", model="claude-sonnet-4-5")
    parsed, rec = client.chat_json([{"role": "user", "content": "plan"}])

    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 4096
    assert parsed == {"summary": "fixed", "actions": []}
    assert rec.prompt_tokens == 240
    assert rec.completion_tokens == 40
    assert rec.passed is True


def test_transport_retry_recovers_from_transient_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证遇瞬态 TLS 握手超时与 HTTP 503 抖动时，_post_with_retry 自动退避重试并成功返回。"""
    import httpx
    import eprj3_eco_pilot.llm_client as llm_mod

    attempts = {"n": 0}
    monkeypatch.setattr(llm_mod.time, "sleep", lambda _sec: None)

    def fake_post(self, url, **kwargs):  # type: ignore[no-untyped-def]
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ConnectTimeout("_ssl.c:1011: The handshake operation timed out")
        if attempts["n"] == 2:
            return httpx.Response(503, request=httpx.Request("POST", url), text="Service Unavailable")
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "choices": [{"message": {"role": "assistant", "content": '{"ok": true, "actions": []}'}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 12},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    client = UnifiedLLMClient(provider_id="grok", api_key="dummy-key", base_url="https://mock-relay.local/v1")
    parsed, rec = client.chat_json([{"role": "user", "content": "ping"}])

    assert attempts["n"] == 3
    assert parsed["ok"] is True
    assert rec.passed is True
