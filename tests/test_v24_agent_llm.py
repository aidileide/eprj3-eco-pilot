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
from eprj3_eco_pilot.signoff import ALL_VERIFIED_PARTS, VERIFIED_BASIC_PARTS, run_hardware_signoff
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
    """验证首轮不直接泄漏 suggested_fixes 标准答案，大模型须通过工具探索检索 28 项核验库与料号校验。"""
    captured_payload: dict[str, Any] = {}

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=6, temperature=0.1, fallback_context_builder=None):  # type: ignore[no-untyped-def]
        user_obj = json.loads(messages[-1]["content"])
        captured_payload.update(user_obj)

        # 模拟大模型主动调工具查询器件详情、全量/过滤基础库及料号核验，再产出动作
        r1 = tool_executor("inspect_component_detail", {"designators": ["R8", "C2"]})
        r2 = tool_executor("search_verified_basic_parts", {"footprint": "0402", "value_hint": "100nF"})
        r_all = json.loads(tool_executor("search_verified_basic_parts", {}))
        r_miss = json.loads(tool_executor("search_verified_basic_parts", {"footprint": "0402", "kind": "R", "value_hint": "999M"}))
        r_lkp = json.loads(tool_executor("lookup_lcsc_part", {"lcsc_ids": ["C25744", "C99999999"]}))
        assert "C60490" in r1 and "C1525" in r2
        assert r_all["count"] == len(ALL_VERIFIED_PARTS) == 52
        assert len(VERIFIED_BASIC_PARTS) == 28
        assert {"C1525", "C52923", "C1554", "C25744", "C25819", "C4190"}.issubset({item["lcsc_part"] for item in r_all["parts"]})
        assert r_miss["exact_match"] is False and all(p["footprint"] == "0402" and p["kind"] == "R" for p in r_miss["parts"])
        assert r_lkp["verifications"][0]["found"] is True and r_lkp["verifications"][1]["found"] is False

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

    ps = captured_payload["project_summary"]
    assert "verified_basic_catalog" not in ps
    assert "signoff_clues" in ps and all("suggested_fixes" not in c for c in ps["signoff_clues"])
    assert len(plan.tool_calls_trace) == 2
    assert any(e.phase == "tool_call" for e in events_seen)
    assert plan.actions[0].designator == "R8" and plan.actions[0].updates["Supplier Part"] == "C25744"


def test_orchestrator_self_correction_and_semantic_review(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """验证审计未通过自动反思重试 1 轮修正闭环（retry_count == 1），以及方向 9 AI 语义审图。"""
    call_counter = {"n": 0}
    so_case0 = run_hardware_signoff(load_project(CASE0_DIR))

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=6, temperature=0.1, fallback_context_builder=None):  # type: ignore[no-untyped-def]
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
    assert client.get("/api/health").json()["version"] == "2.7.0"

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

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=6, temperature=0.1, fallback_context_builder=None):  # type: ignore[no-untyped-def]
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


def test_auditor_blocks_wrong_footprint_and_hallucinated_lcsc_then_self_corrects(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 Auditor 精准拦截大模型选错焊盘封装(0402->0603)或幻觉假料号，SHA-256 回滚后引导第 2 轮自主修正并合并工具轨迹。"""
    from eprj3_eco_pilot.cases import discover_cases, run_case_spec

    attempt = {"n": 0}
    monkeypatch.setattr(UnifiedLLMClient, "semantic_circuit_review", lambda self, ctx: ({"summary": "ok", "semantic_findings": []}, ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=10, passed=True)))

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=6, temperature=0.1, fallback_context_builder=None):  # type: ignore[no-untyped-def]
        attempt["n"] += 1
        user_obj = json.loads(messages[-1]["content"])
        if attempt["n"] == 1:
            # 第 1 轮：故意在 0402 的 R8 上误选 0603 的 C25804、在 C2 上编造假料号 C99999999、并幻觉不存在位号 R999
            bad_actions = [
                {
                    "action_type": "update_sch_attrs",
                    "designator": "R8",
                    "updates": {"Value": "10kΩ", "Supplier Part": "C25804", "JLCPCB Part Class": "Basic Part"},
                },
                {
                    "action_type": "update_sch_attrs",
                    "designator": "C2",
                    "updates": {"Value": "100nF", "Supplier Part": "C99999999", "JLCPCB Part Class": "Basic Part"},
                },
                {
                    "action_type": "update_sch_attrs",
                    "designator": "R999",
                    "updates": {"Value": "10kΩ", "Supplier Part": "C25744", "JLCPCB Part Class": "Basic Part"},
                },
            ]
            return (
                {"summary": "误选 0603、假料号与未知位号", "actions": bad_actions},
                ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=100, prompt_tokens=300, completion_tokens=80, passed=True),
                [{"round": 1, "tool": "inspect_component_detail", "arguments": {"designators": ["R8"]}, "result_preview": "..."}],
            )
        # 第 2 轮：收到审计反馈（必须同时包含封装错配、幻觉料号与不存在位号提示），调工具查清后返回正确 0402 方案
        fb = user_obj.get("auditor_feedback_retry", "")
        assert "焊盘封装错配" in fb and "C99999999" in fb and "R999" in fb
        so = run_hardware_signoff(load_project(CASE1_RA6E2_DIR))
        good_actions = [a.model_dump() for a in so.recommended_actions]
        return (
            {"summary": "修正为 0402 真实基础库", "reasoning_summary": "依据审计报错改用 0402 C25744 等同封装料号", "actions": good_actions},
            ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=120, prompt_tokens=450, completion_tokens=110, passed=True),
            [{"round": 1, "tool": "search_verified_basic_parts", "arguments": {"footprint": "0402"}, "result_preview": "..."}],
        )

    monkeypatch.setattr(UnifiedLLMClient, "chat_with_tools", fake_chat_with_tools)
    monkeypatch.setattr(UnifiedLLMClient, "is_configured", lambda self: True)

    c1_spec = next(c for c in discover_cases() if c.case_id == "case1-ra6e2-mcu-devboard")
    res, matched = run_case_spec(
        c1_spec,
        orchestrator=EcoMultiAgentOrchestrator(bridge=None),
        provider="deepseek",
        live_eda=False,
        out_dir=tmp_path,
    )
    assert matched is True
    assert res.retry_count == 1
    assert len(res.plan.tool_calls_trace) == 2
    assert res.plan.llm_record is not None and res.plan.llm_record.prompt_tokens == 750


def test_case5_open_semantic_eco_multi_step_tool_reasoning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 Case 5 开放语义改版：大模型从芯片锚点 U1/U3 出发调工具追踪 PROG/RAMP 网络并算对 R3/C5 参数。"""
    from eprj3_eco_pilot.cases import discover_cases, run_case_spec

    monkeypatch.setattr(UnifiedLLMClient, "is_configured", lambda self: True)
    monkeypatch.setattr(UnifiedLLMClient, "semantic_circuit_review", lambda self, ctx: ({"summary": "ok", "semantic_findings": []}, ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=10, passed=True)))

    def fake_chat_with_tools(self, messages, tools, tool_executor, max_rounds=6, temperature=0.1, fallback_context_builder=None):  # type: ignore[no-untyped-def]
        t1 = tool_executor("inspect_component_detail", {"designators": ["U1", "U3"]})
        t2 = tool_executor("inspect_net_connections", {"net_names": ["PROG", "RAMP"]})
        t3 = tool_executor("inspect_component_detail", {"designators": ["R3", "C5"]})
        t4 = tool_executor("search_verified_basic_parts", {"footprint": "0603"})
        assert "PROG" in t1 and "R3" in t2 and "C5" in t2 and "22uF" in t3 and "C23162" in t4 and "C19702" in t4
        actions = [
            {
                "action_type": "update_sch_attrs",
                "designator": "R3",
                "updates": {
                    "Value": "4.7kΩ",
                    "Name": "4.7kΩ",
                    "Supplier Part": "C23162",
                    "Manufacturer Part": "0603WAF4701T5E",
                    "JLCPCB Part Class": "Basic Part",
                },
                "rationale": "TP4056 I_BAT=1200/4700≈255mA 适配 300mAh 电芯",
            },
            {
                "action_type": "update_sch_attrs",
                "designator": "C5",
                "updates": {
                    "Value": "10uF",
                    "Name": "10uF",
                    "Supplier Part": "C19702",
                    "Manufacturer Part": "CL10A106KP8NNNC",
                    "JLCPCB Part Class": "Basic Part",
                },
                "rationale": "TLC555 T≈1.386*100k*10uF=1.39s 呼吸频率翻倍",
            },
        ]
        trace = [
            {"round": 1, "tool": "inspect_component_detail", "arguments": {"designators": ["U1", "U3"]}, "result_preview": t1[:120]},
            {"round": 2, "tool": "inspect_net_connections", "arguments": {"net_names": ["PROG", "RAMP"]}, "result_preview": t2[:120]},
            {"round": 3, "tool": "inspect_component_detail", "arguments": {"designators": ["R3", "C5"]}, "result_preview": t3[:120]},
            {"round": 4, "tool": "search_verified_basic_parts", "arguments": {"footprint": "0603"}, "result_preview": t4[:120]},
        ]
        return (
            {
                "summary": "完成 TP4056 255mA 限流与 TLC555 1.39s 呼吸提速改版",
                "reasoning_summary": "追踪 U1.2(PROG)->R3 与 U3.2/6(RAMP)->C5，按手册公式选定 0603 C23162 与 C19702。",
                "actions": actions,
            },
            ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=200, prompt_tokens=1100, completion_tokens=220, passed=True),
            trace,
        )

    monkeypatch.setattr(UnifiedLLMClient, "chat_with_tools", fake_chat_with_tools)
    c5_spec = next(c for c in discover_cases() if c.case_id == "case5-agent-semantic-eco")
    res, matched = run_case_spec(
        c5_spec,
        orchestrator=EcoMultiAgentOrchestrator(bridge=None),
        provider="deepseek",
        live_eda=False,
        out_dir=tmp_path,
    )
    assert matched is True
    assert res.status == "PASSED"
    assert len(res.constraint_lock.locked_designators) == 40
    assert len(res.eco_diff.moved_pcb_components) == 0
    assert len(res.plan.tool_calls_trace) == 4


def test_v26_ra6e2_power_track_widen_dfm_100_and_overwiden_clearance_rollback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 RA6E2 +5V 电源线安全加粗至 12mil 使 DFM 升至 100 分，而超限加粗(32mil 短路风险)被二维铜皮净距拦截并 SHA-256 回滚。"""
    import eprj3_eco_pilot.agents.orchestrator as orch_mod
    import eprj3_eco_pilot.agents.executor_agent as exec_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)
    orch = EcoMultiAgentOrchestrator()

    # 1) 安全加粗 +5V -> 12 mil：21 段铜皮加粗、净距 9.40 mil >= 5.0 mil，DFM 分从 95 跃升至 100/100
    res_ok = orch.run(
        EcoRequest(
            project_dir=CASE1_RA6E2_DIR,
            instruction="将偏细电源网络 +5V 的 PCB 铜皮走线安全加粗至 12 mil，严禁改动器件布局",
            target_designators=["U1"],
            provider="deterministic",
            live_eda=False,
            work_dir=tmp_path / "widen_ok",
        )
    )
    assert res_ok.status == "PASSED"
    assert res_ok.rollback_triggered is False
    assert res_ok.dfm_before is not None and res_ok.dfm_before.dfm_score == 95
    assert res_ok.dfm_after is not None and res_ok.dfm_after.dfm_score == 100
    assert len(res_ok.eco_diff.widened_net_tracks) == 1
    assert res_ok.eco_diff.widened_net_tracks[0].segments_widened == 21
    assert res_ok.eco_diff.widened_net_tracks[0].min_width_after_mil == 12.0

    # 2) 危险加粗 +5V -> 32 mil（导致距异网边缘净距跌破 5.0 mil 短路红线）：自动拦截并 SHA-256 100% 字节级复原
    res_bad = orch.run(
        EcoRequest(
            project_dir=CASE1_RA6E2_DIR,
            instruction="危险加粗测试：将 +5V 走线强行加粗至 32 mil",
            target_designators=["U1"],
            provider="deterministic",
            live_eda=False,
            work_dir=tmp_path / "widen_bad",
        )
    )
    assert res_bad.status == "ROLLED_BACK"
    assert res_bad.rollback_triggered is True
    assert res_bad.rollback_verified is True
    assert res_bad.sha256_before == res_bad.sha256_after


def test_v26_three_tier_lcsc_public_api_prevents_false_rejection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证三级 LCSC 核验器通过公开 API 放行不在本地 52 项字典内的真实立创器件（防误杀），同时拦截假料号。"""
    import eprj3_eco_pilot.agents.planner_agent as plan_mod
    import eprj3_eco_pilot.agents.orchestrator as orch_mod
    import eprj3_eco_pilot.agents.executor_agent as exec_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(
        plan_mod,
        "fetch_lcsc_public_part",
        lambda cid, timeout_sec=3.5: (
            {
                "found": True,
                "name": "0603WAF6802T5E",
                "manufacturer_part": "0603WAF6802T5E",
                "footprint_name": "0603",
                "value": "68kΩ",
                "jlcpcb_class": "Extended Part",
                "has_3d_model": True,
            }
            if cid == "C23231"
            else {"found": False}
        ),
    )

    orch = EcoMultiAgentOrchestrator()
    clean_555 = REPO_ROOT / "examples" / "_fixtures" / "breath555-clean"
    res = orch.run(
        EcoRequest(
            project_dir=clean_555,
            instruction="将 R8 更换为 68kΩ 电阻 C23231，严禁改动 PCB 布局",
            target_designators=["R8"],
            explicit_actions=[
                EcoAction(
                    action_type="update_sch_attrs",
                    designator="R8",
                    updates={"Value": "68kΩ", "Name": "68kΩ", "Supplier Part": "C23231"},
                )
            ],
            provider="deterministic",
            live_eda=False,
            work_dir=tmp_path / "pub_ok",
        )
    )
    assert res.status == "PASSED"
    assert res.plan.lcsc_verifications[0].source == "lcsc_public_api"
    assert res.plan.lcsc_verifications[0].found is True


def test_v26_interactive_circuit_ask_and_enriched_html_report(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """验证 /api/project/ask 交互式电路顾问及导出 report.html 完整内嵌 AI 工程变更单与铜皮加粗记录。"""
    import eprj3_eco_pilot.agents.orchestrator as orch_mod
    import eprj3_eco_pilot.agents.executor_agent as exec_mod

    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)

    client = TestClient(create_app(work_root=tmp_path / "studio_v26"))

    # 1) 交互式电路顾问查询 RA6E2 的 +5V 线宽与 U1 连接
    ask_res = client.post(
        "/api/project/ask",
        json={
            "case_id": "case1-ra6e2-mcu-devboard",
            "question": "请检查 +5V 网络最小线宽以及 U1 连接",
            "provider": "deterministic",
        },
    )
    assert ask_res.status_code == 200
    ask_json = ask_res.json()
    assert "+5V" in ask_json["answer"] and "8.00 mil" in ask_json["answer"]
    assert ask_json["suggested_eco_instruction"] != ""

    # 2) 运行一次 +5V 走线加粗改版后导出 report.html，校验 ECO Diff 与加粗明细已嵌入报告
    eco_res = client.post(
        "/api/eco/run",
        json={
            "case_id": "case1-ra6e2-mcu-devboard",
            "instruction": "将 +5V 电源走线安全加粗至 12 mil",
            "target_designators": ["U1"],
            "provider": "deterministic",
            "live_eda": False,
        },
    )
    assert eco_res.status_code == 200
    eco_data = eco_res.json()
    assert eco_data["status"] == "PASSED"

    rep_res = client.get(f"/api/project/export/report.html?project_dir={eco_data['work_project_dir']}")
    assert rep_res.status_code == 200
    assert "AI 工程变更单 (ECO Diff)" in rep_res.text
    assert "加粗 21 段铜皮" in rep_res.text
    assert "v2.7.0" in rep_res.text
