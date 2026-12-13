"""EPRJ3-ECO-Pilot v2.8 Web Studio 后端安全、API 边界、缓存并发、导出隔离与前端契约回归测试。"""

from __future__ import annotations

import concurrent.futures
from datetime import datetime as _real_dt
import io
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any
import zipfile

from fastapi.testclient import TestClient
import httpx
import pytest

import eprj3_eco_pilot.agents.executor_agent as exec_mod
import eprj3_eco_pilot.agents.orchestrator as orch_mod
import eprj3_eco_pilot.llm_client as llm_mod
import eprj3_eco_pilot.web.server as srv_mod
from eprj3_eco_pilot.llm_client import ProviderRunRecord, UnifiedLLMClient
from eprj3_eco_pilot.web import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
CLEAN_DIR = REPO_ROOT / "examples" / "_fixtures" / "breath555-clean"
INDEX_HTML = REPO_ROOT / "src" / "eprj3_eco_pilot" / "web" / "static" / "index.html"


def _patch_fast_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(srv_mod, "find_lceda_executable", lambda: None)


def test_p0_eco_blocks_case_id_path_traversal_and_abs_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P0-1: 同时传合法 project_dir 与恶意 case_id 时必须阻断路径穿越与绝对路径覆写。"""
    _patch_fast_offline(monkeypatch)
    studio_work = tmp_path / "studio_work"
    client = TestClient(create_app(work_root=studio_work))

    escaped_dir = tmp_path / "escaped_outside"
    abs_dir = tmp_path / "abs_override"

    for endpoint in ("/api/eco/run", "/api/eco/stream"):
        for bad_case in (
            "../escaped_outside/pwn",
            "..\\escaped_outside\\pwn",
            str(abs_dir),
            "bad\x00case",
        ):
            r = client.post(
                endpoint,
                json={
                    "case_id": bad_case,
                    "project_dir": str(CLEAN_DIR),
                    "instruction": "只读审计当前工程",
                    "target_designators": ["R3"],
                    "provider": "deterministic",
                },
            )
            assert r.status_code == 400, f"{endpoint} with {bad_case!r} returned {r.status_code}: {r.text}"
            assert "非法" in r.json()["detail"]

    assert not escaped_dir.exists()
    assert not abs_dir.exists()


def test_p1_archive_zip_supports_chinese_directory_name(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-1: 本机中文目录名请求 /api/project/archive.zip 应返回 200 及纯 ASCII 下载头。"""
    _patch_fast_offline(monkeypatch)
    zh_dir = tmp_path / "中文测试电路板_v2"
    shutil.copytree(CLEAN_DIR, zh_dir)

    client = TestClient(create_app(work_root=tmp_path / "studio_work"))
    r = client.get("/api/project/archive.zip", params={"project_dir": str(zh_dir)})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    cd = r.headers["content-disposition"]
    cd.encode("latin-1")  # 必须可安全编码为 HTTP Header
    assert ".zip" in cd
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
        names = zf.namelist()
        assert any(n.endswith(".eprj3") for n in names)
        assert any(n.endswith(".epcb2") for n in names)


def test_p1_corrupted_projects_and_benchmark_never_leak_500(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-2: 损坏 .eprj3 / 损坏 .esch2 / 损坏 benchmark_results.json / 运行时异常均优雅降级。"""
    _patch_fast_offline(monkeypatch)
    bad_json_dir = tmp_path / "bad_json"
    bad_json_dir.mkdir()
    (bad_json_dir / "broken.eprj3").write_text("{broken json", encoding="utf-8")

    bad_esch_dir = tmp_path / "bad_esch"
    shutil.copytree(CLEAN_DIR, bad_esch_dir)
    for sf in bad_esch_dir.rglob("*.esch2"):
        sf.write_text("CORRUPTED_LINE_NO_DELIM\n", encoding="utf-8")
        break

    bad_bench = tmp_path / "bad_bench.json"
    bad_bench.write_text("{not_json", encoding="utf-8")

    client = TestClient(
        create_app(work_root=tmp_path / "studio_work", benchmark_json_path=bad_bench),
        raise_server_exceptions=False,
    )

    for bad_dir in (str(bad_json_dir), str(bad_esch_dir)):
        assert client.post("/api/project/inspect-local", json={"project_dir": bad_dir}).status_code == 400
        assert client.get("/api/project/overview", params={"project_dir": bad_dir}).status_code == 400
        assert client.get("/api/project/signoff", params={"project_dir": bad_dir}).status_code == 400
        assert client.get("/api/project/dfm", params={"project_dir": bad_dir}).status_code == 400
        assert client.get("/api/project/impact", params={"project_dir": bad_dir, "targets": "R1"}).status_code == 400
        assert client.get("/api/project/export/bom.csv", params={"project_dir": bad_dir}).status_code == 400
        assert client.get("/api/project/export/cpl.csv", params={"project_dir": bad_dir}).status_code == 400
        assert client.get("/api/project/export/report.html", params={"project_dir": bad_dir}).status_code == 400
        assert client.post("/api/project/ask", json={"project_dir": bad_dir, "question": "检查供电"}).status_code == 400
        assert client.post("/api/eco/run", json={"project_dir": bad_dir, "instruction": "审计"}).status_code == 400

    # NUL 字节路径直接 400
    assert client.post("/api/project/inspect-local", json={"project_dir": "C:\\bad\x00path"}).status_code == 400

    # 损坏 benchmark_results.json 安全兜底空行
    r_bench = client.get("/api/benchmark")
    assert r_bench.status_code == 200
    assert r_bench.json()["rows"] == []


def test_p1_redacts_private_relay_domain_and_keys_in_all_web_routes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-3: 私有 .env 中转站域名与 API Key 绝不能在 /api/llm/test 及各接口报错中泄露。"""
    _patch_fast_offline(monkeypatch)
    fake_relay = "https://mock-private-relay-999.example.invalid/v1"
    fake_key = "sk-mock-secret-key-xyz-999"

    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("OPENAI_BASE_URL", "")
    monkeypatch.setenv("RELAY_BASE_URL", fake_relay)
    monkeypatch.setenv("RELAY_API_KEY", fake_key)
    monkeypatch.setenv("RELAY_PROVIDERS", "openai,anthropic-compat")

    client = TestClient(create_app(work_root=tmp_path / "studio_work"), raise_server_exceptions=False)

    # 1) /api/providers 不泄露
    r_prov = client.get("/api/providers")
    assert r_prov.status_code == 200
    assert fake_relay not in r_prov.text and fake_key not in r_prov.text

    # 2) /api/llm/test 失败与成功均不泄露 .env 中转域名
    class _FailHttpx:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "_FailHttpx":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def post(self, url: str, *args: Any, **kwargs: Any) -> Any:
            raise httpx.ConnectError(f"Failed connecting to {url} with Bearer {fake_key}")

    monkeypatch.setattr(llm_mod.httpx, "Client", _FailHttpx)
    r_test_fail = client.post("/api/llm/test", json={"provider": "openai"})
    assert r_test_fail.status_code == 200
    assert fake_relay not in r_test_fail.text
    assert fake_key not in r_test_fail.text
    detail_fail = r_test_fail.json()["detail"]
    assert ("REDACTED" in detail_fail) or ("***" in detail_fail)

    class _OkHttpx:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "_OkHttpx":
            return self

        def __exit__(self, *args: Any) -> None:
            pass

        def post(self, url: str, *args: Any, **kwargs: Any) -> Any:
            class _Resp:
                def raise_for_status(self) -> None:
                    pass

                def json(self) -> dict[str, Any]:
                    return {"model": "gpt-4o-mini", "choices": [{"message": {"content": "OK"}}]}

            return _Resp()

    monkeypatch.setattr(llm_mod.httpx, "Client", _OkHttpx)
    r_test_ok = client.post("/api/llm/test", json={"provider": "openai"})
    assert r_test_ok.status_code == 200
    assert r_test_ok.json()["ok"] is True
    assert fake_relay not in r_test_ok.text
    assert fake_key not in r_test_ok.text

    # 3) /api/project/ai-review & /api/project/ask 报错脱敏
    monkeypatch.setattr(
        UnifiedLLMClient,
        "semantic_circuit_review",
        lambda self, ctx: (_ for _ in ()).throw(RuntimeError(f"POST {fake_relay}/chat/completions failed {fake_key}")),
    )
    r_rev = client.post("/api/project/ai-review", json={"case_id": "case0-tapeout-rescue-autoheal", "provider": "openai"})
    assert r_rev.status_code == 400
    assert fake_relay not in r_rev.text and fake_key not in r_rev.text

    # 4) /api/eco/run 与 /api/eco/stream 异常均脱敏且 /api/eco/run 返回 JSON detail
    monkeypatch.setattr(
        orch_mod.EcoMultiAgentOrchestrator,
        "run",
        lambda self, req, on_event=None: (_ for _ in ()).throw(RuntimeError(f"HTTP 502 {fake_relay}/v1 {fake_key}")),
    )
    r_run = client.post(
        "/api/eco/run",
        json={"case_id": "case0-tapeout-rescue-autoheal", "instruction": "检查供电", "provider": "openai"},
    )
    assert r_run.status_code == 500
    assert fake_relay not in r_run.text and fake_key not in r_run.text
    assert "detail" in r_run.json()

    r_stream = client.post(
        "/api/eco/stream",
        json={"case_id": "case0-tapeout-rescue-autoheal", "instruction": "检查供电", "provider": "openai"},
    )
    assert r_stream.status_code == 200
    assert "event: error" in r_stream.text
    assert fake_relay not in r_stream.text and fake_key not in r_stream.text


def test_p1_export_report_isolates_baseline_and_inherits_ai_review(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-4: 导出基线报告严禁混入改版/回滚 ECO Diff；导出改版后报告应含 ECO Diff 并继承基线 AI 审图。"""
    _patch_fast_offline(monkeypatch)
    client = TestClient(create_app(work_root=tmp_path / "studio_work"))

    fake_rev = (
        {
            "summary": "MOCK_BASELINE_SEMANTIC_REVIEW",
            "architecture_notes": ["架构备注"],
            "semantic_findings": [
                {"area": "电源", "severity": "HIGH", "title": "测试评审项", "detail": "详情", "designators": ["U1"], "suggestion": "建议"}
            ],
        },
        ProviderRunRecord(
            provider_id="deepseek",
            vendor="DeepSeek",
            model="deepseek-chat",
            duration_ms=10,
            prompt_tokens=10,
            completion_tokens=10,
            passed=True,
        ),
    )
    monkeypatch.setattr(UnifiedLLMClient, "semantic_circuit_review", lambda self, ctx: fake_rev)

    r_rev = client.post(
        "/api/project/ai-review",
        json={"case_id": "case0-tapeout-rescue-autoheal", "provider": "deepseek", "custom_api_key": "sk-dummy"},
    )
    assert r_rev.status_code == 200

    # 运行 Case 0 确定性自愈
    r_eco = client.post(
        "/api/eco/run",
        json={
            "case_id": "case0-tapeout-rescue-autoheal",
            "instruction": "投产前排雷与成本自愈：检出全部传统 DRC 漏报的致命设计雷并把扩展库阻容自动平替为嘉立创基础库",
            "target_designators": ["R1", "R2", "R3", "R9"],
            "provider": "deterministic",
        },
    )
    assert r_eco.status_code == 200, r_eco.text
    work_dir = r_eco.json()["work_project_dir"]

    # 1) 基线报告：不得混入改版后的 ECO Diff，但保留基线 AI 审图
    rep_base = client.get("/api/project/export/report.html", params={"case_id": "case0-tapeout-rescue-autoheal"}).text
    assert "AI 工程变更单 (ECO Diff)" not in rep_base
    assert "MOCK_BASELINE_SEMANTIC_REVIEW" in rep_base

    # 2) 改版后报告：同时包含 ECO Diff 与继承的基线 AI 审图
    rep_healed = client.get("/api/project/export/report.html", params={"project_dir": work_dir}).text
    assert "AI 工程变更单 (ECO Diff)" in rep_healed
    assert "MOCK_BASELINE_SEMANTIC_REVIEW" in rep_healed

    # 3) Case 2 ROLLED_BACK 回滚后：基线报告不得混入回滚变更单
    r_rb = client.post(
        "/api/eco/run",
        json={
            "case_id": "case2-official-eprj3-rollback",
            "instruction": "危险测试指令：强行向右移动 L1 +45 mil 并缩窄板框宽度 -120 mil",
            "target_designators": ["L1"],
            "provider": "deterministic",
        },
    )
    assert r_rb.status_code == 200 and r_rb.json()["status"] == "ROLLED_BACK"
    rep_c2 = client.get("/api/project/export/report.html", params={"case_id": "case2-official-eprj3-rollback"}).text
    assert "AI 工程变更单 (ECO Diff)" not in rep_c2


def test_p2_concurrent_same_tick_sse_and_cache_signature_invalidation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P2-5: 同微秒并发 SSE 不碰撞 [WinError 183]；非最新 mtime 文件修改/还原能正确失效缓存。"""
    _patch_fast_offline(monkeypatch)
    client = TestClient(create_app(work_root=tmp_path / "studio_work"))

    # 1) 冻结 datetime.now 模拟 Windows 同 tick 并发 4 路 SSE
    fixed = _real_dt(2026, 12, 8, 12, 0, 0, 123456)

    class _FrozenDT(_real_dt):
        @classmethod
        def now(cls, tz: Any = None) -> _real_dt:
            return fixed

    monkeypatch.setattr(srv_mod, "datetime", _FrozenDT)

    def _call_sse() -> tuple[int, str | None, str | None]:
        resp = client.post(
            "/api/eco/stream",
            headers={"Accept-Encoding": "gzip"},
            json={
                "case_id": "case1-ra6e2-mcu-devboard",
                "instruction": "只读审计当前工程",
                "target_designators": ["U1"],
                "provider": "deterministic",
            },
        )
        assert "content-encoding" not in resp.headers
        cur_ev = ""
        wd, err = None, None
        for ln in resp.text.splitlines():
            if ln.startswith("event:"):
                cur_ev = ln.split(":", 1)[1].strip()
            elif ln.startswith("data:"):
                d = json.loads(ln.split(":", 1)[1].strip())
                if cur_ev == "result":
                    wd = d.get("work_project_dir")
                elif cur_ev == "error":
                    err = d.get("message")
        return resp.status_code, wd, err

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = [f.result() for f in [pool.submit(_call_sse) for _ in range(4)]]

    assert all(code == 200 and err is None and wd is not None for code, wd, err in results), results
    assert len({wd for _, wd, _ in results}) == 4

    # 2) _dir_signature 缓存失效：另一文件拥有更新 mtime 时，修改 .eprj3 仍立即失效缓存
    board_copy = tmp_path / "cache_board"
    shutil.copytree(CLEAN_DIR, board_copy)
    pcb = next(board_copy.rglob("*.epcb2"))
    idx = next(board_copy.glob("*.eprj3"))
    now_ns = time.time_ns()
    os.utime(pcb, ns=(now_ns + 10_000_000_000, now_ns + 10_000_000_000))

    r1 = client.get("/api/project/overview", params={"project_dir": str(board_copy)})
    assert r1.status_code == 200
    old_name = r1.json()["project_name"]

    idx_data = json.loads(idx.read_text(encoding="utf-8"))
    idx_data["name"] = "UPDATED_CACHE_BOARD_V28"
    idx.write_text(json.dumps(idx_data), encoding="utf-8")
    os.utime(idx, ns=(now_ns, now_ns))

    r2 = client.get("/api/project/overview", params={"project_dir": str(board_copy)})
    assert r2.status_code == 200
    assert r2.json()["project_name"] == "UPDATED_CACHE_BOARD_V28"
    assert r2.json()["project_name"] != old_name


def test_p2_payload_validation_and_p3_health_doctor_ttl_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P2-6 & P3-2: 校验 hops/空串/超长输入返 422；/api/health 短时复用 doctor 缓存不反复拉起进程。"""
    _patch_fast_offline(monkeypatch)
    client = TestClient(create_app(work_root=tmp_path / "studio_work"))

    # 非法 hops / 空串 / 超长输入在 /api/eco/run 与 /api/eco/stream 统一前置 422
    for ep in ("/api/eco/run", "/api/eco/stream"):
        assert client.post(ep, json={"case_id": "case0-tapeout-rescue-autoheal", "instruction": "audit", "hops": -1}).status_code == 422
        assert client.post(ep, json={"case_id": "case0-tapeout-rescue-autoheal", "instruction": "audit", "hops": 10}).status_code == 422
        assert client.post(ep, json={"case_id": "case0-tapeout-rescue-autoheal", "instruction": "   "}).status_code == 422
        assert client.post(ep, json={"case_id": "case0-tapeout-rescue-autoheal", "instruction": "A" * 5000}).status_code == 422

    # /api/project/ask 空问题 / 超长问题 / 超长 history 返 422
    assert client.post("/api/project/ask", json={"case_id": "case0-tapeout-rescue-autoheal", "question": "  "}).status_code == 422
    assert client.post("/api/project/ask", json={"case_id": "case0-tapeout-rescue-autoheal", "question": "Q" * 5000}).status_code == 422
    assert (
        client.post(
            "/api/project/ask",
            json={
                "case_id": "case0-tapeout-rescue-autoheal",
                "question": "ok",
                "history": [{"role": "user", "content": "hi"}] * 35,
            },
        ).status_code
        == 422
    )

    # P3-2: /api/health 30s TTL 缓存 doctor 调用
    calls = {"n": 0}

    class _FakeBridge:
        def __init__(self, executable: Path | None = None) -> None:
            self.executable = executable

        def doctor(self) -> dict[str, Any]:
            calls["n"] += 1
            return {"ok": True, "cli_version": "mock-3.0"}

    monkeypatch.setattr(srv_mod, "find_lceda_executable", lambda: Path("C:/fake/lceda-pro.exe"))
    monkeypatch.setattr(srv_mod, "LcedaCliBridge", _FakeBridge)
    client_h = TestClient(create_app(work_root=tmp_path / "studio_h"))
    assert client_h.get("/api/health").json()["lceda_doctor"]["ok"] is True
    assert client_h.get("/api/health").json()["lceda_doctor"]["ok"] is True
    assert calls["n"] == 1


def test_v28_frontend_html_contracts_layout_mirror_and_state_machine() -> None:
    """验证 index.html 修复后的布局、底层镜像、状态机竞态、基线联动与防崩契约。"""
    src = INDEX_HTML.read_text(encoding="utf-8")

    # P1-7: 5 列单行 Tab 与 1280/1366 窄屏响应规则
    assert "grid-template-columns: repeat(5, minmax(0, 1fr))" in src
    assert "@media (max-width: 1380px)" in src
    assert "max-width: 100vw" in src

    # P1-4: 统一目录路由与基线/改版后全区域联动
    assert "function activeProjectDir()" in src
    assert "function currentSignoff()" in src
    assert "function currentDfm()" in src
    assert "dfmBefore" in src and "dfmAfter" in src

    # P1-5: 请求代数令牌与 AbortController 防竞态
    assert "projectEpoch" in src
    assert "beginProjectSwitch()" in src
    assert "new AbortController()" in src

    # P1-6 & P2-2: 底层元件 Y 镜像、隐藏位号过滤、底层丝印过滤、动态省钱额、清空选中网络
    assert "if (isBot) ctx.scale(1, -1);" in src
    assert "const my = isBot ? -ly : ly;" in src
    assert "lbl.visible === false" in src
    assert "const isBotStr = s.layer === 4;" in src
    assert "省¥20" not in src
    assert "可省 ¥20" not in src

    # P2-3 & P2-4 & P3-1: fetchJson 单次读流、SSE 断流检测、不硬编码 → 0、类名白名单
    assert "await r.text().catch" in src
    assert "gotTerminal" in src
    assert "→ ${S.signoffAfter.critical_count}" in src
    assert "致命隐患 ${S.signoffBefore.critical_count} → 0" not in src
    assert '["running", "passed", "rolled_back", "failed"].includes(st.cls)' in src

    # 兼容保留 v2.7 既有前端契约
    assert re.search(r'<span class="ver-tag">v2\.7</span>', src)
    assert "dfm_after.dfm_score > parsed.dfm_before.dfm_score" in src
