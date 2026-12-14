"""推理大模型兼容性专项回归测试：
1. 强制 temperature=1.0 的推理模型（如 Kimi-K3.1-Pro）在 HTTP 400 下自动协商保住 Tool-Calling，并在多轮历史中透传 reasoning_content；
2. 重度长思维链模型在非流式网关超时（ReadTimeout）下自动无缝切换 SSE stream=True 流式分块聚合并还原 tool_calls 与最终 JSON。
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from eprj3_eco_pilot.llm_client import UnifiedLLMClient


def test_chat_with_tools_negotiates_temperature_one_and_preserves_reasoning_content() -> None:
    seen_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        # 模拟推理模型拒绝 temperature != 1.0
        if body.get("temperature") != 1.0:
            return httpx.Response(400, json={"error": {"message": "Invalid request parameters", "code": "10013"}})
        msgs = body.get("messages") or []
        has_tool_reply = any(m.get("role") == "tool" for m in msgs)
        if not has_tool_reply:
            return httpx.Response(
                200,
                json={
                    "model": "Kimi-K3.1-Pro",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "reasoning_content": "先调用 ping 工具核查状态",
                                "tool_calls": [
                                    {
                                        "id": "call_k1",
                                        "type": "function",
                                        "function": {"name": "ping", "arguments": '{"target": "R3"}'},
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 15},
                },
            )
        # 核验第二轮回传的 assistant 消息完整保留了 reasoning_content
        assistant_turns = [m for m in msgs if m.get("role") == "assistant" and m.get("tool_calls")]
        assert assistant_turns and assistant_turns[0].get("reasoning_content") == "先调用 ping 工具核查状态"
        return httpx.Response(
            200,
            json={
                "model": "Kimi-K3.1-Pro",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": '{"summary": "完成规划", "actions": []}',
                            "reasoning_content": "汇总输出最终 JSON",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 30, "completion_tokens": 12},
            },
        )

    transport = httpx.MockTransport(handler)
    orig_init = httpx.Client.__init__

    def patched_init(self: httpx.Client, *args: Any, **kwargs: Any) -> None:
        kwargs["transport"] = transport
        orig_init(self, *args, **kwargs)

    httpx.Client.__init__ = patched_init  # type: ignore[method-assign]
    try:
        cli = UnifiedLLMClient(provider_id="kimi", model="Kimi-K3.1-Pro", api_key="sk-unit-test", base_url="https://mock.example/v1")
        parsed, rec, trace = cli.chat_with_tools(
            messages=[{"role": "user", "content": "请检查 R3"}],
            tools=[{"type": "function", "function": {"name": "ping", "parameters": {"type": "object"}}}],
            tool_executor=lambda name, args: json.dumps({"ok": True, "echo": args}),
        )
        assert parsed == {"summary": "完成规划", "actions": []}
        assert len(trace) == 1 and trace[0]["tool"] == "ping"
        assert rec.prompt_tokens == 50 and rec.completion_tokens == 27
        # 首轮 0.1 触发 400 -> 自动重试 1.0 成功，第二轮直接记住 temperature=1.0 不再浪费 400
        assert [p.get("temperature") for p in seen_payloads] == [0.1, 1.0, 1.0]
    finally:
        httpx.Client.__init__ = orig_init  # type: ignore[method-assign]


def test_read_timeout_transparently_falls_back_to_sse_streaming() -> None:
    calls: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        is_stream = bool(body.get("stream"))
        calls.append(is_stream)
        if not is_stream:
            raise httpx.ReadTimeout("non-streaming gateway timeout after 60s thinking", request=request)
        has_tool_reply = any(m.get("role") == "tool" for m in (body.get("messages") or []))
        if not has_tool_reply:
            sse_lines = [
                'data: {"id":"s1","model":"Qwen3.8-Max","choices":[{"index":0,"delta":{"reasoning_content":"思考网表..."}}]}',
                'data: {"id":"s1","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"c_stream_1","type":"function","function":{"name":"inspect_net","arguments":"{\\"net\\":"}}]}}]}',
                'data: {"id":"s1","choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"+5V\\"}"}}]}}],"usage":{"prompt_tokens":40,"completion_tokens":60}}',
                "data: [DONE]",
            ]
        else:
            sse_lines = [
                'data: {"id":"s2","model":"Qwen3.8-Max","choices":[{"index":0,"delta":{"reasoning_content":"得出结论"}}]}',
                'data: {"id":"s2","choices":[{"index":0,"delta":{"content":"{\\"answer\\": \\"8.0 mil -> 12.0 mil\\"}"}}],"usage":{"prompt_tokens":55,"completion_tokens":25}}',
                "data: [DONE]",
            ]
        raw_sse = ("\n\n".join(sse_lines) + "\n\n").encode("utf-8")
        return httpx.Response(200, content=raw_sse, headers={"Content-Type": "text/event-stream"})

    transport = httpx.MockTransport(handler)
    orig_init = httpx.Client.__init__

    def patched_init(self: httpx.Client, *args: Any, **kwargs: Any) -> None:
        kwargs["transport"] = transport
        orig_init(self, *args, **kwargs)

    httpx.Client.__init__ = patched_init  # type: ignore[method-assign]
    try:
        cli = UnifiedLLMClient(provider_id="qwen", model="Qwen3.8-Max", api_key="sk-unit-test", base_url="https://mock.example/v1")
        parsed, rec, trace = cli.chat_with_tools(
            messages=[{"role": "user", "content": "查 +5V"}],
            tools=[{"type": "function", "function": {"name": "inspect_net", "parameters": {"type": "object"}}}],
            tool_executor=lambda name, args: json.dumps({"min_mil": 8.0, "args": args}),
        )
        assert parsed == {"answer": "8.0 mil -> 12.0 mil"}
        assert len(trace) == 1 and trace[0]["arguments"] == {"net": "+5V"}
        assert rec.prompt_tokens == 95 and rec.completion_tokens == 85
        # 首轮非流式 ReadTimeout 后即锁死 _prefer_streaming=True，后续直接流式秒回不再等超时！
        assert calls == [False, True, True]
    finally:
        httpx.Client.__init__ = orig_init  # type: ignore[method-assign]
