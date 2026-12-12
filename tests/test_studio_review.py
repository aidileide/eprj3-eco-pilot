"""工作台在离线状态可验证的验收条件。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from eprj3_eco_pilot import signoff
from eprj3_eco_pilot.cases import discover_cases
from eprj3_eco_pilot.graph import setup_quote
from eprj3_eco_pilot.llm_client import UnifiedLLMClient
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.review import replay_case5
from eprj3_eco_pilot.web.server import create_app
from eprj3_eco_pilot.agents.auditor_agent import verify_semantic_eco_checks


@pytest.mark.parametrize("kind,field,value,params,names", [
    ("C", "farads", 1e-7, {"min_voltage_v": 25}, ["100nF", "100nF 16V", "100nF 25V"]),
    ("R", "ohms", 1000, {"max_tolerance_pct": 1}, ["1kΩ", "1kΩ ±5%", "1kΩ ±1%"]),
])
def test_catalog_missing_limits_are_not_equivalent(monkeypatch, kind, field, value, params, names):
    for index, label in enumerate(names):
        part = {"kind": kind, "footprint": "0603", field: value, "lcsc_part_name": label}
        monkeypatch.setattr(signoff, "ALL_VERIFIED_PARTS", (part,))
        assert bool(signoff.find_basic_part(kind, value, "0603", **params)) == (index == 2)


@pytest.mark.parametrize("free,saving", [(0, 8200), (10, 4100), (12, 0), (20, 0)])
def test_setup_quote_free_groups(free, saving):
    assert setup_quote(12, 4, 2050, free)["savings_fen"] == saving
    with pytest.raises(ValueError):
        setup_quote(12, 13, 2050, free)


def test_studio_cost_export_and_replay(tmp_path):
    client = TestClient(create_app(work_root=tmp_path))
    params = {"case_id": "case0-tapeout-rescue-autoheal", "unit_fen": 2050, "free": 10}
    assert client.get("/api/project/quote", params=params).json()["savings_fen"] == 4100
    html = client.get("/api/project/export/report.html", params=params).text
    assert "¥41.00" in html and "免收 10 组" in html
    assert client.get("/api/project/quote?free=-1").status_code == 422
    assert client.get("/api/project/quote?unit_fen=1.5").status_code == 422
    assert client.get("/studio/review.js").is_success
    assert client.get("/studio/studio.css").is_success
    assert client.get("/studio/index.html").status_code == 404
    res = client.get("/api/review/case5").json()
    assert res["verified"] and "255.3" in res["detail"] and "45.5%" in res["detail"]
    assert not list(tmp_path.iterdir())


def test_replay_does_not_write_and_rejects_inconsistent_baseline():
    case = next(c for c in discover_cases() if c.requires_llm_reasoning)
    project = load_project(case.project_dir)
    baseline = project.model_dump()
    assert replay_case5(project, case.semantic_checks)["verified"]
    assert project.model_dump() == baseline
    project.pad_nets = [p for p in project.pad_nets if not (p.designator == "U3" and p.pad_num == "6")]
    assert not replay_case5(project, case.semantic_checks)["verified"]
    next(c for c in project.sch_components if c.designator == "R3").value = "1kΩ"
    with pytest.raises(ValueError):
        replay_case5(project, case.semantic_checks)


def test_wrong_net_or_timing_cannot_pass_by_part_number_alone():
    case = next(c for c in discover_cases() if c.requires_llm_reasoning)
    orig = load_project(case.project_dir)
    proj = orig.model_copy(deep=True)
    parts = {c.designator: c for c in proj.sch_components}
    for row in replay_case5(orig, case.semantic_checks)["rows"]:
        target = parts[row["ref"]]
        target.value, target.lcsc_part, target.jlcpcb_part_class = row["after"], row["code"], "Basic Part"
    def check():
        return verify_semantic_eco_checks(proj, case.semantic_checks, before_project=orig, modified_count=2)
    assert check()[0]
    parts["R3"].value = "5.1kΩ"
    assert not check()[0] and "标注值" in check()[1]
    parts["R3"].value = "4.7kΩ"
    parts["R8"].value = "200kΩ"
    assert not check()[0] and "周期比" in check()[1]


def test_scnet_route_and_token_guard(monkeypatch):
    monkeypatch.setenv("RELAY_PROVIDERS", "scnet")
    monkeypatch.setenv("RELAY_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("RELAY_API_KEY", "placeholder")
    monkeypatch.delenv("SCNET_API_KEY", raising=False)
    assert not UnifiedLLMClient("scnet", model="test").is_configured()
    with pytest.raises(ValueError):
        UnifiedLLMClient("scnet", api_key="sk-tp-fixture")
    with pytest.raises(ValueError):
        UnifiedLLMClient("openai", api_key="sk-tp-fixture")
    with pytest.raises(ValueError):
        UnifiedLLMClient("scnet", base_url="https://example.invalid")
    monkeypatch.setenv("SCNET_MODEL", "unit-test")
    monkeypatch.setenv("SCNET_API_KEY", "example-credential")
    client = UnifiedLLMClient("scnet")
    assert client.is_configured() and client.model == "unit-test" and not client.uses_relay
    assert client.base_url == "https://api.scnet.ai/api/llm/v1"
    assert client._headers()["Authorization"] == "Bearer example-credential"
    api = TestClient(create_app())
    assert "example-credential" not in api.get("/api/providers").text
    response = api.post("/api/llm/test", json={"provider": "scnet", "custom_api_key": "sk-tp-fixture"})
    assert response.status_code == 400 and "sk-tp-fixture" not in response.text



def test_scnet_mock_chat_never_uses_relay(monkeypatch):
    import httpx

    def post(self, url, headers, json):
        assert url == "https://api.scnet.ai/api/llm/v1/chat/completions"
        assert headers["Authorization"] == "Bearer fake"
        assert json["model"] == "Qwen3-30B-A3B" and json["enable_thinking"] is False
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": '{"answer":"ok"}'}}]})

    monkeypatch.setattr(httpx.Client, "post", post)
    client = UnifiedLLMClient("scnet", api_key="fake", model="Qwen3-30B-A3B")
    answer, record = client.chat_json([{"role": "user", "content": "test"}])
    assert answer["answer"] == "ok" and record.provider_id == "scnet"


def test_web_semantic_task_requires_model(tmp_path):
    api = TestClient(create_app(work_root=tmp_path))
    c = next(c for c in discover_cases() if c.requires_llm_reasoning)
    payload = {"case_id": c.case_id, "instruction": c.instruction, "target_designators": ["U1", "U3"]}
    for endpoint in ["/api/eco/run", "/api/eco/stream"]:
        r = api.post(endpoint, json=payload)
        assert r.status_code == 400 and "离线复核" in r.text
    assert not list(tmp_path.iterdir())
