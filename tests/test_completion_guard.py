"""不请求远端。合成响应验证模型结束条件和工具调用边界。"""
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from eprj3_eco_pilot.cli_bridge import resolve_primary_pcb_target
from eprj3_eco_pilot.llm_client import (
    UnifiedLLMClient, _stream_collect_chat_completion, _safe_choice_message,
)


def collect(*chunks):
    body = "".join("data: " + (x if isinstance(x, str) else json.dumps(x)) + "\n\n" for x in chunks)
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=body))) as client:
        return _stream_collect_chat_completion(client, "https://mock.invalid", {}, {}).json()


def token(reason=None, **delta):
    return {"choices": [{"delta": delta, "finish_reason": reason}]}


@pytest.mark.parametrize("reason", ["length", "content_filter"])
def test_termination_not_overwritten(reason):
    data = collect(token(reason, content="{}"), "[DONE]")
    assert data["choices"][0]["finish_reason"] == reason
    with pytest.raises(RuntimeError, match=reason):
        _safe_choice_message(data)


@pytest.mark.parametrize("tail", [[], [{"error": {"message": "private input"}}], ["{", "[DONE]"],
                                  [token("stop"), token("stop")], [token(tool_calls=[{}]), "[DONE]"]])
def test_failure_never_returns_partial_json(tail):
    with pytest.raises(RuntimeError) as error:
        collect(token(content="{}"), *tail)
    assert "private input" not in str(error.value)


def test_done_and_usage():
    assert _safe_choice_message(collect(token("stop", content="ok"), {"choices": [], "usage": {"total_tokens": 4}},
                                        "[DONE]"))["content"] == "ok"
    assert collect(token(content="ok"), "[DONE]")["choices"][0]["finish_reason"] == "stop"


def request(monkeypatch, calls, seen, reason="tool_calls"):
    schemas = {"probe": {"type": "object", "properties": {"nets": {"type": "array", "items": {"type": "string"}}},
                         "required": ["nets"]}, "list": {"type": "object", "properties": {}}}
    tools = [{"type": "function", "function": {"name": key, "parameters": spec}} for key, spec in schemas.items()]
    answer = iter([{"choices": [{"finish_reason": reason, "message": {"tool_calls": [
        {"id": str(i), "type": "function", "function": {"name": name, "arguments": args}}
        for i, (name, args) in enumerate(calls)]}}]}, {"choices": [{"message": {"content": "{}"}}]}])
    client = UnifiedLLMClient(provider_id="qwen", model="fixture", api_key="dummy", base_url="https://mock.invalid")

    def respond(*args, **kwargs):
        return httpx.Response(200, json=next(answer), request=httpx.Request("POST", "https://mock.invalid"))

    monkeypatch.setattr(client, "_post_with_retry", respond)
    client.chat_with_tools(messages=[{"role": "user", "content": "test"}], tools=tools,
                           tool_executor=lambda name, args: seen.append((name, args)) or "{}")


@pytest.mark.parametrize("name,args", [("probe", v) for v in (
    '{"nets":', None, "", '[]', '{}', '{"nets":[1]}', '{"nets":"x"}', '{"nets":[],"nets":[]}',
    '{"nets":[],"bogus":true}', '{"nets":[NaN]}')] + [("other", "{}"), ("list", '{"unexpected":1}')])
def test_bad_call_rejects_entire_round(monkeypatch, name, args):
    seen = []
    with pytest.raises(RuntimeError, match="工具"):
        request(monkeypatch, [("list", "{}"), (name, args)], seen)
    assert not seen


def test_valid_batch_and_empty_object(monkeypatch):
    seen = []
    request(monkeypatch, [("list", "{}"), ("probe", '{"nets":["SCL"]}')], seen)
    assert seen == [("list", {}), ("probe", {"nets": ["SCL"]})]


def test_valid_json_but_truncated_call(monkeypatch):
    seen = []
    with pytest.raises(RuntimeError, match="length"):
        request(monkeypatch, [("list", "{}")], seen, "length")
    assert not seen


def test_ambiguous_board_name():
    pcbs = {key: {"uuid": key, "title": "PCB1"} for key in ("top", "bottom")}
    with pytest.raises(ValueError, match="标题"):
        resolve_primary_pcb_target(SimpleNamespace(pcb_files=[Path("PCB1.epcb2")],
                                                   index_data={"profile": {"pcbs": pcbs}}))


def test_selected_schematic_uses_board_uuid_too(tmp_path, monkeypatch):
    from eprj3_eco_pilot import parser

    (tmp_path / "main.epcb2").touch()
    for label in ("Cover", "Control"):
        (tmp_path / label).mkdir()
        (tmp_path / label / "P1.esch2").touch()
    profile = {
        "pcbs": {"a": {"uuid": "bezel", "title": "main", "board": "A"},
                 "b": {"uuid": "main", "title": "Control", "board": "B"}},
        "boards": {"A": {"uuid": "A"}, "B": {"uuid": "B"}},
        "schematics": {"1": {"name": "Cover", "board": "A"}, "2": {"name": "Control", "board": "B"}},
    }
    part = SimpleNamespace(designator="U1", is_power_or_port=False)
    monkeypatch.setattr(parser, "_extract_sch_data", lambda _: ([part], {}))
    pages, _ = parser._select_primary_board_files(tmp_path, {"profile": profile})
    assert pages == [tmp_path / "Control" / "P1.esch2"]
