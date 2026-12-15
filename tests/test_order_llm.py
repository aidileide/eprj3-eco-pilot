"""目标改版工作单真大模型规划、9-Tool 内部物理工具与独立复核拦截回归测试。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from eprj3_eco_pilot.agents.planner_agent import (
    _dispatch_physics_tool,
    _physics_tools_schema,
    plan_order_with_llm,
)
from eprj3_eco_pilot.llm_client import UnifiedLLMClient
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.web.server import create_app

EVAL = Path(__file__).resolve().parents[1] / "eval"
LOADTAP = EVAL / "LoadTap-checked"

BASE_ORDER = dict(
    tap="MON_OUT",
    load_ref="R45",
    vin=5,
    target=2,
    percent=2,
    bits=12,
    reference_v=3.3,
    sample_pf=12,
    switch_ohm=1000,
    resistor_pct=1,
    vin_pct=0,
)


def _mock_responses(monkeypatch: pytest.MonkeyPatch, payloads: list[dict[str, Any]]) -> None:
    it = iter(payloads)

    def _fake_post(self, client, payload, max_attempts=4):
        data = next(it)
        return httpx.Response(
            200,
            json=data,
            request=httpx.Request("POST", f"{self.base_url}/chat/completions"),
        )

    monkeypatch.setattr(UnifiedLLMClient, "_post_with_retry", _fake_post)


def test_physics_tools_schema_and_dispatch() -> None:
    names = [t["function"]["name"] for t in _physics_tools_schema()]
    assert names == [
        "discover_dividers",
        "plan_divider_dc",
        "plan_adc_sampling",
        "plan_adc_clock",
        "plan_buck_feedback",
        "plan_current_shunt",
    ]

    proj = load_project(LOADTAP)
    disc = _dispatch_physics_tool(proj, "discover_dividers", {})
    assert disc is not None and any(r["tap"] == "MON_OUT" for r in disc["rows"])

    res600 = _dispatch_physics_tool(proj, "plan_adc_sampling", {**BASE_ORDER, "acquisition_ns": 600})
    assert res600 is not None
    assert res600["decision"] == "propose"
    assert res600["candidate"]["designator"] == "R81"
    assert res600["candidate"]["ohm"] == 9100
    assert "spice_deck" not in res600 and "transient_deck" not in res600


def test_order_llm_600ns_dual_check_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    proj = load_project(LOADTAP)
    _mock_responses(
        monkeypatch,
        [
            {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"id": "c1", "type": "function", "function": {"name": "discover_dividers", "arguments": "{}"}},
                            {
                                "id": "c2",
                                "type": "function",
                                "function": {
                                    "name": "plan_adc_sampling",
                                    "arguments": json.dumps({**BASE_ORDER, "acquisition_ns": 600}),
                                },
                            },
                        ],
                    },
                }],
            },
            {
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({
                            "decision": "propose",
                            "proposed_designator": "R81",
                            "proposed_ohm": 9100,
                            "summary": "600 ns 下仅 R81 改为 9.1 kΩ 同时满足直流公差与半 LSB 残差约束。",
                            "reasoning": "286 选 1：1.987 V，误差 0.088 LSB < 0.5 LSB。",
                            "risk_notes": ["5 个位号缺少立创料号，下单前需人工补齐"],
                        }, ensure_ascii=False),
                    },
                }],
            },
        ],
    )
    events: list[dict[str, Any]] = []
    out = plan_order_with_llm(
        proj,
        {**BASE_ORDER, "acquisition_ns": 600},
        provider="deepseek",
        model="mock-v4",
        api_key="sk-mock-valid-key",
        base_url="https://mock.invalid/v1",
        on_event=events.append,
    )
    assert out["mode"] == "llm"
    assert out["verified_match"] is True
    assert out["can_apply"] is True
    assert len(out["tool_trace"]) == 2
    assert any(e.get("phase") == "tool_call" and e.get("tool") == "plan_adc_sampling" for e in events)


def test_order_llm_500ns_honest_rejection(monkeypatch: pytest.MonkeyPatch) -> None:
    proj = load_project(LOADTAP)
    _mock_responses(
        monkeypatch,
        [
            {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "plan_adc_sampling",
                                "arguments": json.dumps({**BASE_ORDER, "acquisition_ns": 500}),
                            },
                        }],
                    },
                }],
            },
            {
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({
                            "decision": "no_solution",
                            "proposed_designator": None,
                            "proposed_ohm": None,
                            "summary": "500 ns 窗口下 286 种单阻方案全部超 0.5 LSB 门槛，拒绝盲改。",
                            "reasoning": "最接近的 9.1 kΩ 残差为 0.528 LSB > 0.5 LSB。",
                            "risk_notes": [],
                        }, ensure_ascii=False),
                    },
                }],
            },
        ],
    )
    out = plan_order_with_llm(
        proj,
        {**BASE_ORDER, "acquisition_ns": 500},
        provider="deepseek",
        model="mock-v4",
        api_key="sk-mock-valid-key",
        base_url="https://mock.invalid/v1",
    )
    assert out["verified_match"] is True
    assert out["can_apply"] is False
    assert out["solver"]["decision"] == "no_solution"


def test_order_llm_blocks_hallucination_and_zero_tool_guess(monkeypatch: pytest.MonkeyPatch) -> None:
    proj = load_project(LOADTAP)
    # 1) 不调用工具直接蒙一个答案 -> 必须拦截
    _mock_responses(
        monkeypatch,
        [{
            "choices": [{
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": json.dumps({
                        "decision": "propose",
                        "proposed_designator": "R81",
                        "proposed_ohm": 9100,
                        "summary": "盲猜",
                        "reasoning": "未查工具",
                        "risk_notes": [],
                    }),
                },
            }],
        }],
    )
    out_guess = plan_order_with_llm(
        proj,
        {**BASE_ORDER, "acquisition_ns": 600},
        provider="deepseek",
        model="mock-v4",
        api_key="sk-mock-valid-key",
        base_url="https://mock.invalid/v1",
    )
    assert out_guess["verified_match"] is False
    assert out_guess["can_apply"] is False

    # 2) 调用工具后仍篡改阻值（10k 代替 9.1k） -> 必须拦截
    _mock_responses(
        monkeypatch,
        [
            {
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "plan_adc_sampling",
                                "arguments": json.dumps({**BASE_ORDER, "acquisition_ns": 600}),
                            },
                        }],
                    },
                }],
            },
            {
                "choices": [{
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({
                            "decision": "propose",
                            "proposed_designator": "R81",
                            "proposed_ohm": 10000,
                            "summary": "胡编 10k",
                            "reasoning": "忽略求解器",
                            "risk_notes": [],
                        }),
                    },
                }],
            },
        ],
    )
    out_bad = plan_order_with_llm(
        proj,
        {**BASE_ORDER, "acquisition_ns": 600},
        provider="deepseek",
        model="mock-v4",
        api_key="sk-mock-valid-key",
        base_url="https://mock.invalid/v1",
    )
    assert out_bad["verified_match"] is False
    assert out_bad["can_apply"] is False


def test_order_plan_stream_never_silently_falls_back_and_redacts_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ECO_NO_DOTENV", "1")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with TestClient(create_app(work_root=tmp_path)) as api:
        # 1) 传 deterministic -> HTTP 400
        r400 = api.post(
            "/api/eco/order-plan/stream",
            json={**BASE_ORDER, "project_dir": str(LOADTAP), "acquisition_ns": 600, "provider": "deterministic"},
        )
        assert r400.status_code == 400

        # 2) 缺 API Key -> 发出 error 事件且不降级
        r_nokey = api.post(
            "/api/eco/order-plan/stream",
            json={**BASE_ORDER, "project_dir": str(LOADTAP), "acquisition_ns": 600, "provider": "deepseek"},
        )
        assert r_nokey.status_code == 200
        assert "event: error" in r_nokey.text
        assert "不会静默降级" in r_nokey.text


def test_stream_allows_trailing_empty_usage_choice_chunk() -> None:
    """真实中转站常在 finish_reason 后补发一条 choices=[{index:0,delta:{}}] 携带 usage 的尾帧，应正常兼容。"""
    from eprj3_eco_pilot.llm_client import _stream_collect_chat_completion

    chunks = [
        {"choices": [{"index": 0, "delta": {"content": '{"ok": true}'}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"choices": [{"index": 0, "delta": {}}], "usage": {"prompt_tokens": 12, "completion_tokens": 5}},
    ]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=body))) as c:
        resp = _stream_collect_chat_completion(c, "https://mock.invalid/v1/chat/completions", {}, {"model": "m"})
    data = resp.json()
    assert data["choices"][0]["finish_reason"] == "stop"
    assert data["choices"][0]["message"]["content"] == '{"ok": true}'
    assert data["usage"]["prompt_tokens"] == 12

