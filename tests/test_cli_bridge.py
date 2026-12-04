"""测试 lceda-pro CLI 桥接器与 12 家多模型适配器预设。"""

from __future__ import annotations

from pathlib import Path

import pytest

from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, find_lceda_executable
from eprj3_eco_pilot.llm_client import BUILTIN_PROVIDERS, UnifiedLLMClient

BASELINE_DIR = Path(__file__).resolve().parents[1] / "examples" / "case1-blink-baseline"


def test_builtin_providers_cover_at_least_10_vendors() -> None:
    """确保内置多模型清单覆盖至少 10 家主流厂商且配置互不冲突。"""
    assert len(BUILTIN_PROVIDERS) >= 10
    ids = [p.id for p in BUILTIN_PROVIDERS]
    assert len(ids) == len(set(ids))
    for spec in BUILTIN_PROVIDERS:
        assert spec.base_url.startswith(("https://", "http://"))
        assert spec.default_model
        client = UnifiedLLMClient(provider_id=spec.id, api_key="dummy-key")
        assert client.is_configured() is True


def test_lceda_cli_bridge_real_validation() -> None:
    """若本机装有 lceda-pro，实测 mode query 与严格 format validate。"""
    exe = find_lceda_executable()
    if exe is None:
        pytest.skip("本机未安装嘉立创EDA专业版，跳过真实 CLI 集成测试")

    bridge = LcedaCliBridge(exe)
    mode_val = bridge.mode_query()
    assert mode_val.get("mode") in {"OFFLINE", "HALF_OFFLINE", "ONLINE"}

    summary = bridge.validate_project_files(BASELINE_DIR, lenient=False)
    assert summary.total_files == 2
    assert summary.total_errors == 0
    assert summary.all_passed is True

    doc = bridge.doctor()
    if doc.get("connected"):
        assert doc.get("bridgeVersion")
