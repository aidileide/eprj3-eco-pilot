"""EPRJ3-ECO-Pilot v2.8 4-Agent 编排、LLM 协议、安全拦截与低成本模型鲁棒性全量回归测试。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

import eprj3_eco_pilot.agents.executor_agent as exec_mod
import eprj3_eco_pilot.agents.orchestrator as orch_mod
import eprj3_eco_pilot.agents.planner_agent as planner_mod
from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.agents.auditor_agent import (
    _check_footprint_match,
    _check_lcsc_and_footprint_integrity,
    _extract_package_family,
    verify_semantic_eco_checks,
)
from eprj3_eco_pilot.agents.planner_agent import (
    EcoPlannerAgent,
    _extract_explicit_missing_nets,
    _extract_res_or_cap_spec,
    _find_mentioned_nets,
    answer_circuit_question,
    fetch_lcsc_public_part,
)
from eprj3_eco_pilot.agents.schemas import EcoAction, EcoPlan, LcscVerification
from eprj3_eco_pilot.agents.topology_agent import (
    _infer_targets_from_instruction,
    extract_missing_designators_from_instruction,
)
from eprj3_eco_pilot.cli_bridge import FormatValidationResult, LcedaCliBridge, ProjectValidationSummary
from eprj3_eco_pilot.llm_client import ProviderRunRecord, UnifiedLLMClient, extract_json_object
from eprj3_eco_pilot.parser import load_project

REPO_ROOT = Path(__file__).resolve().parents[1]
CLEAN_BREATH = REPO_ROOT / "examples" / "_fixtures" / "breath555-clean"
CASE0_DIR = REPO_ROOT / "examples" / "case0-tapeout-rescue-autoheal" / "buggy_board"
RA6E2_DIR = REPO_ROOT / "examples" / "case1-ra6e2-mcu-devboard" / "board"
CASE4_DIR = REPO_ROOT / "examples" / "case4-4layer-294part-audit" / "board"


class _FakeResp:
    def __init__(self, payload: Any, status_code: int = 200, raw_text: str | None = None) -> None:
        self._payload = payload
        self.status_code = status_code
        self._raw_text = raw_text
        self.text = raw_text if raw_text is not None else json.dumps(payload, ensure_ascii=False)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            req = httpx.Request("POST", "https://relay.example.invalid/v1/chat/completions")
            resp = httpx.Response(self.status_code, request=req, text=self.text)
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)

    def json(self) -> Any:
        if self._raw_text is not None:
            return json.loads(self._raw_text)
        return self._payload


def _mock_offline_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orch_mod, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(exec_mod, "_try_default_bridge", lambda: None)


# ==============================================================================
# P0-1 & P0-2 & P0-3: 紧凑中文边界、网络裸子串防误伤、10µF (U+00B5) 与换料语义
# ==============================================================================


def test_p0_1_tight_chinese_targets_lcsc_and_offline_qa(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P0-1: 无空格紧凑中文必须准确命中目标位号与 C 编号，绝不静默改错 R1。"""
    _mock_offline_bridge(monkeypatch)
    orch = EcoMultiAgentOrchestrator()

    # 1) "将R8改为4.7k" 必须命中 R8 而非回退修改 R1
    res_r8 = orch.run(
        EcoRequest(
            project_dir=RA6E2_DIR,
            instruction="将R8改为4.7k",
            live_eda=False,
            work_dir=tmp_path / "tight_r8",
        )
    )
    assert res_r8.status == "PASSED"
    assert res_r8.impact.target_designators == ["R8"]
    assert [m.designator for m in res_r8.eco_diff.modified_components] == ["R8"]

    # 2) "将R3替换为C23162基础库" 必须准确识别 R3 和 C23162
    res_c = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将R3替换为C23162基础库",
            live_eda=False,
            work_dir=tmp_path / "tight_c23162",
        )
    )
    assert res_c.status == "PASSED"
    assert len(res_c.plan.actions) == 1
    assert res_c.plan.actions[0].designator == "R3"
    assert res_c.plan.actions[0].updates["Supplier Part"] == "C23162"

    # 3) 离线电路顾问紧凑中文提问能识别位号 R3 / U1
    proj_b = load_project(CLEAN_BREATH)
    qa = answer_circuit_question(proj_b, "R3的阻值是多少？U1连了哪些脚？", provider="deterministic")
    assert "R3" in qa["referenced_designators"]
    assert "U1" in qa["referenced_designators"]


def test_p0_2_widen_net_boundary_prevents_substring_collateral(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P0-2: 指令含 SMD / key 时不得裸子串误中 MD / KEY 信号网，应正确回落至偏细电源网 +5V。"""
    _mock_offline_bridge(monkeypatch)
    orch = EcoMultiAgentOrchestrator()

    proj_ra = load_project(RA6E2_DIR)
    assert _find_mentioned_nets(proj_ra, "给 SMD 器件附近电源线加粗至 12 mil") == []

    res_smd = orch.run(
        EcoRequest(
            project_dir=RA6E2_DIR,
            instruction="给 SMD 器件附近电源线加粗至 12 mil",
            live_eda=False,
            work_dir=tmp_path / "smd_not_md",
        )
    )
    assert res_smd.status == "PASSED"
    planned_nets = [a.net_name for a in res_smd.plan.actions if a.action_type == "widen_pcb_net_tracks"]
    assert "MD" not in planned_nets
    assert "+5V" in planned_nets

    proj_c4 = load_project(CASE4_DIR)
    assert _find_mentioned_nets(proj_c4, "将 key 电源线加粗至 12 mil") == []
    assert _find_mentioned_nets(proj_c4, "将 KEY 网络加粗至 12 mil") == ["KEY"]


def test_p0_3_micro_sign_cap_reverse_value_zero_ohm_and_rc_cross_block(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P0-3 & P2-3: 10µF(U+00B5) 不得误写为 10Ω、原值在后取目标值、支持 0 欧、拦截电容↔电阻跨类替换。"""
    _mock_offline_bridge(monkeypatch)
    orch = EcoMultiAgentOrchestrator()

    # 1) 10µF (U+00B5) 正确匹配 0603 10uF 电容 C19702
    assert _extract_res_or_cap_spec("将 C5 改为 10\u00b5F", target_designators=["C5"])[0] == "C"
    res_mu = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将 C5 改为 10\u00b5F",
            target_designators=["C5"],
            live_eda=False,
            work_dir=tmp_path / "cap_micro",
        )
    )
    assert res_mu.status == "PASSED"
    assert res_mu.plan.actions[0].updates["Supplier Part"] == "C19702"
    assert "uF" in res_mu.plan.actions[0].updates["Value"]

    # 2) 原值在后："将 R3 改为 4.7k（原来是 3k）" 选 4.7k 而非 3k
    kind_r, val_r, _ = _extract_res_or_cap_spec("将 R3 改为 4.7k（原来是 3k）")
    assert kind_r == "R" and val_r == pytest.approx(4700.0)
    kind_c, val_c, _ = _extract_res_or_cap_spec("将 C5 换成 10uF（原 22uF）")
    assert kind_c == "C" and val_c == pytest.approx(1e-5)

    # 3) "将 R3 改为 0 欧" 匹配 0603 0Ω 基础库 C21189
    res_0r = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将 R3 改为 0 欧",
            target_designators=["R3"],
            live_eda=False,
            work_dir=tmp_path / "res_0r",
        )
    )
    assert res_0r.status == "PASSED"
    assert res_0r.plan.actions[0].updates["Supplier Part"] == "C21189"

    # 4) 禁止将 0603 电容 C5 替换为 0603 电阻 C23162
    res_rc = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将 C5 替换为 C23162",
            target_designators=["C5"],
            live_eda=False,
            work_dir=tmp_path / "rc_cross",
        )
    )
    assert res_rc.status == "ROLLED_BACK"
    assert any((not a.passed and "跨类器件错配" in a.detail) for a in res_rc.electrical_audits)


# ==============================================================================
# P0-4: 全封装族正则修复 + 断网/Live 补验防绕过
# ==============================================================================


def test_p0_4_package_family_matrix_and_offline_live_bypass_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P0-4: 修复下划线/字母后缀导致的大面积误杀与漏拦，并堵死断网/Live 封装绕过。"""
    # 1) 真实立创同封装变体必须全部放行
    must_pass = [
        ("SOIC-8_3.9x4.9mm", "SOIC-8"),
        ("SOIC-8_3.9x4.9mm", "SOP-8"),
        ("SOP-8_L4.9-W3.9-P1.27-LS6.0-BL", "SOP-8"),
        ("ESOP-8_L4.9-W3.9-P1.27-LS6.0-BL-EP", "ESOP-8"),
        ("LQFP-48_7x7mm", "LQFP-48"),
        ("QFN-32_L5.0-W5.0-P0.50-TL-EP", "QFN-32"),
        ("HWQFN-48(7x7)", "QFN-48"),
        ("TSSOP-20_4.4x6.5mm", "TSSOP-20"),
        ("DIP-8_W7.62mm", "DIP-8"),
        ("SOT-23-5_L2.9-W1.6-P0.95-LS2.8-BL", "SOT-23-5"),
        ("SOT-23-6_L2.9-W1.6-P0.95-LS2.8-TL", "SOT-23-6"),
        ("SOT-23-5L", "SOT-23-5"),
        ("SOT-23-6L", "SOT-23-6"),
        ("SOT-223_L6.5-W3.5-P2.30-LS7.0-BR", "SOT-223"),
        ("SOD-123FL", "SOD-123"),
        ("SOD-123_L2.7-W1.6-LS3.7-RD", "SOD-123"),
        ("DIODE_SOD-123", "SOD-123"),
        ("TO-220AB", "TO-220"),
        ("TO-252-2L", "TO-252"),
        ("SC-70-3", "SC-70"),
    ]
    for a, b in must_pass:
        ok, reason = _check_footprint_match(a, b)
        assert ok is True, f"合法同封装被误杀: {a} <-> {b} ({reason})"

    assert _extract_package_family("LGA-14(2.5x3)") == ("IC_SEMI", "LGA-14")

    # 2) 致命跨脚/跨族/异形错配必须全部拦截
    must_block = [
        ("SOT-23-5_L2.9-W1.6-P0.95-LS2.8-BL", "SOT-23"),
        ("SOT-23-5_L2.9-W1.6-P0.95-LS2.8-BL", "SOT-23-6_L2.9-W1.6-P0.95-LS2.8-TL"),
        ("SOT-23-5L", "SOT-23"),
        ("SOT-23-6L", "SOT-23-3L"),
        ("LQFP-48_7x7mm", "SOIC-8_3.9x4.9mm"),
        ("LQFP-48_7x7mm", "QFN-32_L5.0-W5.0-P0.50-TL-EP"),
        ("SOIC-8_3.9x4.9mm", "DIP-8_W7.62mm"),
        ("USB-C-SMD_TYPE-C-16P", "HC-49S"),
        ("SOD-123FL", "HC-49S"),
        ("CAP-SMD_BD6.3-L6.6-W6.6-LS7.3-FD", "USB-C-SMD_TYPE-C-16P"),
        ("SOP-8", "ESOP-8"),
    ]
    for a, b in must_block:
        ok, _ = _check_footprint_match(a, b)
        assert ok is False, f"非法错封装漏拦: {a} <-> {b}"

    # 3) 断网 offline_unverified 豁免原 BOM 既有料号时，必须补全原封装并拦截 0603 R3 -> ESOP-8 U1(C16581)
    proj = load_project(CLEAN_BREATH)
    u1 = next(c for c in proj.sch_components if c.designator == "U1")
    monkeypatch.setattr(planner_mod, "fetch_lcsc_public_part", lambda cid, timeout_sec=3.5: None)
    planner = EcoPlannerAgent(bridge=None)
    existing_ids = {(c.lcsc_part or "").strip().upper() for c in proj.sch_components if not c.is_power_or_port and c.lcsc_part}
    verifs = planner._verify_lcsc_parts(
        [u1.lcsc_part or ""],
        live_eda=False,
        existing_bom_lcsc=existing_ids,
        existing_bom_footprints=planner._collect_bom_footprints(proj),
    )
    assert verifs[0].footprint_name == u1.footprint_name
    bad_plan = EcoPlan(
        provider_id="deepseek",
        model="deepseek-chat",
        summary="bad",
        actions=[EcoAction(action_type="update_sch_attrs", designator="R3", updates={"Supplier Part": u1.lcsc_part or ""})],
        lcsc_verifications=verifs,
    )
    audit = _check_lcsc_and_footprint_integrity(proj, bad_plan)
    assert audit is not None and audit.passed is False

    # 4) Executor live_eda 补验必须同步回填 footprint_name，拦截 0603 R3 -> SOT-223 C6186
    class _FakeLiveBridge:
        def validate_files_dual(self, file_paths: list[Path]) -> tuple[dict[Path, int], dict[Path, int]]:
            return {p.resolve(): 0 for p in file_paths}, {p.resolve(): 0 for p in file_paths}

        def close_sessions_for_project(self, project_path: Path) -> int:
            return 0

        def session_list(self) -> list[dict[str, Any]]:
            return []

        def open_project(self, project_path: Path, headless: bool = False) -> dict[str, Any]:
            return {"sessionId": "sid-1"}

        def verify_lcsc_parts(self, session_id: str, lcsc_ids: list[str], timeout_ms: int = 12000) -> list[dict[str, Any]]:
            return [
                {
                    "lcscId": cid,
                    "found": True,
                    "name": "AMS1117-3.3",
                    "manufacturerPart": "AMS1117-3.3",
                    "footprint": "SOT-223",
                    "value": "3.3V",
                    "jlcpcbClass": "Basic Part",
                    "has3dModel": True,
                }
                for cid in lcsc_ids
            ]

        def run_sch_and_pcb_verification(self, session_id: str, **kw: Any) -> dict[str, Any]:
            return {
                "sch": {"schDrcPassed": True, "schDrcCount": 0, "netlistText": "DESIGNATOR\n"},
                "pcb": {"hasPcb": True, "imported": True, "pcbDrcPassed": True, "pcbDrcCount": 0, "stats": {}},
            }

    orch = EcoMultiAgentOrchestrator(bridge=_FakeLiveBridge())  # type: ignore[arg-type]
    res_live = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将 R3 替换为 C6186",
            target_designators=["R3"],
            live_eda=True,
            work_dir=tmp_path / "live_fp",
        )
    )
    assert res_live.status == "ROLLED_BACK"
    assert res_live.plan.lcsc_verifications[0].footprint_name == "SOT-223"
    assert any((not a.passed and "SOT-223" in a.detail) for a in res_live.electrical_audits)


# ==============================================================================
# P1-1 & P1-2: P1-4 位号与网络拦截防误杀 + 堵漏拦 + LLM 模式兜底拦截
# ==============================================================================


def test_p1_1_p1_2_designator_and_net_guards_no_false_positive_or_bypass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-1 & P1-2: 常见硬件词/层号/纯数字/英文修饰词零误杀，4位/斜杠/无引导词/LLM空动作全部拦截。"""
    _mock_offline_bridge(monkeypatch)
    proj_ra = load_project(RA6E2_DIR)
    proj_b = load_project(CLEAN_BREATH)

    # 1) 常见硬件词与层号绝不误杀
    safe_hw_words = [
        "TP4056", "CH340", "STM32", "ESP32", "SOT23", "R0603", "C0402",
        "L1层", "L2层", "L4层", "L2 层", "USB2", "I2C", "SPI1", "CAN1",
        "PWM1", "ADC0", "PA0", "PB12", "PC13", "V3", "B1",
        "BAT54", "BT5", "LDO33", "LDO5", "F103", "F407", "IC1", "R100", "R0", "C1525",
    ]
    for w in safe_hw_words:
        assert extract_missing_designators_from_instruction(proj_ra, f"涉及 {w} 的电源线加粗至 12 mil") == [], f"误杀: {w}"

    # 2) 4 位位号与斜杠/连字符缺失位号精准拦截，不再静默改 R1
    orch = EcoMultiAgentOrchestrator()
    for idx, inst in enumerate(["将 R9999 改为 4.7k", "将 R999/R998 改为 4.7k", "将 R998-R999 改为 4.7k"]):
        res = orch.run(EcoRequest(project_dir=RA6E2_DIR, instruction=inst, live_eda=False, work_dir=tmp_path / f"m_{idx}"))
        assert res.status == "ROLLED_BACK"
        assert res.eco_diff.modified_components == []

    # 3) 显式 target_designators=["R999"] 结构化拦截（不裸抛 KeyError）
    res_exp = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将目标电阻阻值改为 10k",
            target_designators=["R999"],
            live_eda=False,
            work_dir=tmp_path / "exp_r999",
        )
    )
    assert res_exp.status == "ROLLED_BACK"
    assert any("R999" in e for e in res_exp.plan.validation_errors)

    # 4) 网络误杀用例全部返回 []
    no_missing_net_insts = [
        "将 2层板 偏细电源线加粗至 12 mil",
        "对 RA6E2 加粗电源线",
        "将 12 条偏细电源线加粗至 12 mil",
        "将 0603 附近的偏细电源线加粗至 12 mil",
        "将 USB-C 电源线加粗至 12 mil",
        "对 CH340 供电走线加粗至 12 mil",
        "把 LDO 供电走线加粗至 12 mil",
        "widen thin power tracks to 12 mil",
        "检查 netlist 并加粗电源线至 12 mil",
        "优化 power network 并将偏细电源线加粗至 12 mil",
        "按 IPC_2221 标准将偏细电源线加粗至 12 mil",
    ]
    for inst in no_missing_net_insts:
        assert _extract_explicit_missing_nets(proj_ra, inst) == [], f"网络误杀: {inst}"

    # 5) 网络漏拦用例全部精准捕获
    assert _extract_explicit_missing_nets(proj_ra, "把 5V_IN 加粗") == ["5V_IN"]
    assert _extract_explicit_missing_nets(proj_ra, "加粗 MYNET 走线至 12 mil") == ["MYNET"]
    assert _extract_explicit_missing_nets(proj_ra, "加粗 5V_IN 走线至 12 mil") == ["5V_IN"]
    assert _extract_explicit_missing_nets(proj_ra, "将 +5V 和 MYNET 加粗至 12 mil") == ["MYNET"]
    assert _extract_explicit_missing_nets(proj_ra, "将 +5V 和 5V_IN 加粗至 12 mil") == ["5V_IN"]
    assert _extract_explicit_missing_nets(proj_ra, "将 3.3V 电源线加粗") == ["3.3V"]
    assert _extract_explicit_missing_nets(proj_ra, "将 12.5V 电源线加粗") == ["12.5V"]
    assert _extract_explicit_missing_nets(proj_b, "将 VBUS 和 +5V 加粗") == ["+5V"]

    # 6) LLM 模式面对不存在位号/网络返回空 actions 时仍拦截回滚
    dummy_rec = ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=10, passed=True)
    monkeypatch.setattr(
        UnifiedLLMClient,
        "chat_with_tools",
        lambda self, *a, **kw: ({"summary": "未找到目标", "actions": []}, dummy_rec, []),
    )
    res_llm_r999 = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将 R999 改为 10k",
            provider="deepseek",
            api_key="sk-test",
            max_llm_retries=0,
            run_ai_review=False,
            live_eda=False,
            work_dir=tmp_path / "llm_r999",
        )
    )
    assert res_llm_r999.status == "ROLLED_BACK"
    res_llm_net = orch.run(
        EcoRequest(
            project_dir=RA6E2_DIR,
            instruction="将 FAKE_NET 加粗至 12 mil",
            provider="deepseek",
            api_key="sk-test",
            max_llm_retries=0,
            run_ai_review=False,
            live_eda=False,
            work_dir=tmp_path / "llm_net",
        )
    )
    assert res_llm_net.status == "ROLLED_BACK"


# ==============================================================================
# P1-3 & P2-2: format validate 严格错误门禁 + 基线异常不误杀 + 阻断脏 Live 写回
# ==============================================================================


def test_p1_3_strict_regression_blocked_and_p2_2_executor_guards(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P1-3 & P2-2: 0->10 strict 错误必须拦截；基线瞬态异常只读不误杀；execution_errors 非空不调 live。"""

    # 1) before_strict=0 -> after_strict=10 必须拦截回滚
    class _StrictRegBridge:
        def __init__(self) -> None:
            self.calls = 0

        def validate_files_dual(self, file_paths: list[Path]) -> tuple[dict[Path, int], dict[Path, int]]:
            self.calls += 1
            s_val = 0 if self.calls == 1 else 10
            return {p.resolve(): s_val for p in file_paths}, {p.resolve(): 0 for p in file_paths}

    res_sr = EcoMultiAgentOrchestrator(bridge=_StrictRegBridge()).run(  # type: ignore[arg-type]
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将 R3 改为 10k",
            target_designators=["R3"],
            live_eda=False,
            work_dir=tmp_path / "strict_reg",
        )
    )
    assert res_sr.status == "ROLLED_BACK"
    fmt_a = next(a for a in res_sr.electrical_audits if "format validate" in a.check)
    assert fmt_a.passed is False

    # 2) 基线 validate_files_dual 瞬态异常时，只读审计遇历史 error 不误杀回滚
    class _FlakyBaselineBridge:
        def validate_files_dual(self, file_paths: list[Path]) -> tuple[dict[Path, int], dict[Path, int]]:
            raise RuntimeError("baseline timeout")

        def validate_project_files(self, project_dir: Path, lenient: bool = False) -> ProjectValidationSummary:
            return ProjectValidationSummary(
                project_dir=project_dir,
                all_passed=False,
                total_files=1,
                total_errors=2,
                results=[FormatValidationResult(file_path=project_dir / "a.epcb2", passed=False, error_count=2, lenient=lenient)],
            )

    res_ro = EcoMultiAgentOrchestrator(bridge=_FlakyBaselineBridge()).run(  # type: ignore[arg-type]
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="只读审计检查",
            live_eda=False,
            work_dir=tmp_path / "flaky_ro",
        )
    )
    assert res_ro.status == "PASSED"
    assert res_ro.client_verify.format_baseline_checked is False
    assert res_ro.client_verify.format_status == "POST_ONLY"

    # 3) execution_errors 非空时绝不调用 open_project 往桌面客户端写脏工程
    class _SpyLiveBridge:
        def __init__(self) -> None:
            self.open_called = False

        def validate_files_dual(self, file_paths: list[Path]) -> tuple[dict[Path, int], dict[Path, int]]:
            return {p.resolve(): 0 for p in file_paths}, {p.resolve(): 0 for p in file_paths}

        def close_sessions_for_project(self, project_path: Path) -> int:
            return 0

        def open_project(self, project_path: Path, headless: bool = False) -> dict[str, Any]:
            self.open_called = True
            return {"sessionId": "sid-dirty"}

    spy_b = _SpyLiveBridge()
    res_dirty = EcoMultiAgentOrchestrator(bridge=spy_b).run(  # type: ignore[arg-type]
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="显式部分失败动作",
            target_designators=["R3"],
            explicit_actions=[
                EcoAction(action_type="update_sch_attrs", designator="R3", updates={"Value": "10kΩ"}),
                EcoAction(action_type="widen_pcb_net_tracks", net_name="FAKE_NET", target_width_mil=12.0),
            ],
            live_eda=True,
            work_dir=tmp_path / "dirty_live",
        )
    )
    assert spy_b.open_called is False
    assert res_dirty.status == "ROLLED_BACK"


# ==============================================================================
# P1-4 & P2-4: LLM 协议容错、低成本模型怪癖、脱敏与工具折叠
# ==============================================================================


def test_p1_4_p2_4_llm_protocol_resilience_and_low_cost_model_quirks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-4 & P2-4: JSON 容错、畸形信封、tool_call_id 同步、chat_json 折叠 tool 历史、脱敏、空 key 不屏蔽环境。"""
    # 1) extract_json_object 容错尾随逗号、单行注释、未闭合 <think> 与前缀示例
    assert extract_json_object('```json\n{"summary": "ok", "actions": [],}\n```') == {"summary": "ok", "actions": []}
    assert extract_json_object('```json\n{\n  // 注释\n  "summary": "ok"\n}\n```') == {"summary": "ok"}
    assert extract_json_object('<think>草稿 {"draft": 1}\n{"summary": "real", "actions": []}')["summary"] == "real"
    assert extract_json_object('模板 {"a": 1} 实际：\n{"summary": "real", "actions": []}')["summary"] == "real"

    # 2) api_key="" 不覆盖环境变量
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-valid-999999")
    c_empty = UnifiedLLMClient(provider_id="deepseek", api_key="")
    assert c_empty.is_configured() is True

    # 3) choices=[None]、usage.prompt_tokens=None、200 HTML/list 均不抛裸 AttributeError/TypeError/JSONDecodeError
    client = UnifiedLLMClient(provider_id="deepseek", api_key="sk-secret-abc12345", base_url="https://relay.secret.invalid/v1")
    client.uses_relay = True

    monkeypatch.setattr(
        UnifiedLLMClient,
        "_post_with_retry",
        lambda self, c, p, max_attempts=4: _FakeResp(
            {"choices": [{"message": {"content": '{"ok": true}'}}], "usage": {"prompt_tokens": None, "completion_tokens": None}}
        ),
    )
    parsed, rec = client.chat_json([{"role": "user", "content": "hi"}])
    assert parsed == {"ok": True} and rec.prompt_tokens == 0 and rec.completion_tokens == 0

    monkeypatch.setattr(
        UnifiedLLMClient,
        "_post_with_retry",
        lambda self, c, p, max_attempts=4: _FakeResp(None, status_code=200, raw_text="<html>502</html>"),
    )
    with pytest.raises(RuntimeError, match="非合法 JSON"):
        client.chat_json([{"role": "user", "content": "hi"}])

    # 4) tool_calls 缺 id 同步回填 + 末轮收敛到 chat_json 时实际 HTTP payload 不含孤立 role:tool
    sent_tool_payloads: list[dict[str, Any]] = []
    sent_json_payloads: list[dict[str, Any]] = []

    def fake_tool_post(self, c, p, max_attempts=4):  # type: ignore[no-untyped-def]
        sent_tool_payloads.append(json.loads(json.dumps(p)))
        return _FakeResp(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [{"type": "function", "function": {"name": "t1", "arguments": "{}"}}],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }
        )

    def fake_post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        sent_json_payloads.append(json.loads(json.dumps(payload)))
        return {"choices": [{"message": {"content": '{"summary": "done", "actions": []}'}}], "usage": {"prompt_tokens": 5, "completion_tokens": 5}}

    monkeypatch.setattr(UnifiedLLMClient, "_post_with_retry", fake_tool_post)
    monkeypatch.setattr(UnifiedLLMClient, "_post_chat", fake_post_chat)
    res_p, _, _ = client.chat_with_tools(
        [{"role": "user", "content": "go"}],
        [{"type": "function", "function": {"name": "t1", "parameters": {"type": "object"}}}],
        lambda n, a: '{"ok":1}',
        max_rounds=2,
    )
    assert res_p["summary"] == "done"
    # 第 2 轮发出的 assistant.tool_calls[0].id 与 role:tool.tool_call_id 严格一致
    r2_msgs = sent_tool_payloads[1]["messages"]
    assert r2_msgs[1]["tool_calls"][0]["id"] == "call_1_0"
    assert r2_msgs[2]["tool_call_id"] == "call_1_0"
    # chat_json 发往网关的最终 payload 已把 role:tool 折叠为纯文本，避免 Anthropic/严格网关 400
    assert all(m.get("role") != "tool" and "tool_calls" not in m for m in sent_json_payloads[0]["messages"])

    # 5) 首轮输出纯文本计划时不直接 break，给予第 2 轮调用工具的机会
    turn = {"n": 0}

    def fake_text_then_tool(self, c, p, max_attempts=4):  # type: ignore[no-untyped-def]
        turn["n"] += 1
        if turn["n"] == 1:
            return _FakeResp({"choices": [{"message": {"role": "assistant", "content": "我先检查一下电路。"}}]})
        if turn["n"] == 2:
            return _FakeResp(
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [{"id": "c_2", "type": "function", "function": {"name": "t1", "arguments": "{}"}}],
                            }
                        }
                    ]
                }
            )
        return _FakeResp({"choices": [{"message": {"role": "assistant", "content": '{"summary":"after_tool"}'}}]})

    monkeypatch.setattr(UnifiedLLMClient, "_post_with_retry", fake_text_then_tool)
    parsed2, _, trace2 = client.chat_with_tools(
        [{"role": "user", "content": "go"}],
        [{"type": "function", "function": {"name": "t1", "parameters": {"type": "object"}}}],
        lambda n, a: '{"ok":1}',
        max_rounds=4,
    )
    assert parsed2["summary"] == "after_tool"
    assert len(trace2) == 1

    # 6) probe_connection 对 message=None 安全处理且脱敏中转站 URL 与异常密钥
    class _FakeProbeClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        def __enter__(self) -> _FakeProbeClient:
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def post(self, url: str, headers: Any = None, json: Any = None) -> _FakeResp:
            raise RuntimeError(f"failed url={url} Bearer sk-secret-abc12345")

    monkeypatch.setattr(httpx, "Client", _FakeProbeClient)
    probe = client.probe_connection()
    assert probe["ok"] is False
    assert probe["base_url"] == "relay://***"
    assert "relay.secret.invalid" not in probe["detail"]
    assert "sk-secret-abc12345" not in probe["detail"]

    # 7) semantic_circuit_review / _plan_with_llm / answer_circuit_question 容错数值与单字符串字段
    dummy_rec = ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=10, passed=True)
    monkeypatch.setattr(
        UnifiedLLMClient,
        "chat_json",
        lambda self, msgs, response_schema=None, temperature=0.1: (
            {
                "summary": "散热提醒",
                "overall_confidence": "high",
                "architecture_notes": "给U1加过孔",
                "semantic_findings": {"severity": "HIGH", "title": "散热", "detail": "d", "suggestion": "s"},
            },
            dummy_rec,
        ),
    )
    rev, _ = client.semantic_circuit_review({})
    assert rev["architecture_notes"] == ["给U1加过孔"]
    assert len(rev["semantic_findings"]) == 1 and rev["semantic_findings"][0]["title"] == "散热"

    proj = load_project(CLEAN_BREATH)
    from eprj3_eco_pilot.agents.topology_agent import TopologyImpactAgent

    _, impact, bom, _, so = TopologyImpactAgent().analyze(
        EcoRequest(project_dir=CLEAN_BREATH, instruction="改 R3", target_designators=["R3"])
    )
    monkeypatch.setattr(
        UnifiedLLMClient,
        "chat_with_tools",
        lambda self, *a, **kw: (
            {
                "target_designators": "R3",
                "hops": None,
                "summary": "改 R3",
                "actions": [{"action_type": "update_sch_attrs", "designator": "R3", "updates": {"Value": 4700, "Supplier Part": "C23162"}}],
                "risk_notes": "注意风险",
            },
            dummy_rec,
            [],
        ),
    )
    plan_q = EcoPlannerAgent()._plan_with_llm(
        EcoRequest(project_dir=CLEAN_BREATH, instruction="改 R3", provider="deepseek", api_key="sk-test"),
        proj,
        impact,
        bom,
        signoff_before=so,
    )
    assert plan_q.target_designators == ["R3"]
    assert plan_q.risk_notes == ["注意风险"]
    assert plan_q.hops == 1
    assert plan_q.actions[0].updates["Value"] == "4700"

    # 8) 5 工具顾问大小写不敏感、字符串参数不拆字、带 fallback_context_builder
    tool_probe: dict[str, Any] = {}

    def fake_qa_cwt(self, msgs, tools, tool_exec, max_rounds=5, **kw):  # type: ignore[no-untyped-def]
        tool_probe["lower"] = json.loads(tool_exec("inspect_component_detail", {"designators": ["r3"]}))
        tool_probe["str_des"] = json.loads(tool_exec("inspect_component_detail", {"designators": "R3"}))
        tool_probe["str_net"] = json.loads(tool_exec("inspect_net_connections", {"net_names": "PROG"}))
        tool_probe["search_ohm"] = json.loads(tool_exec("search_verified_basic_parts", {"footprint": "0603", "kind": "R", "value_hint": "4.7k ohm"}))
        tool_probe["has_fallback"] = kw.get("fallback_context_builder") is not None
        return ({"answer": "ok", "referenced_designators": "R3", "referenced_nets": "PROG", "suggested_eco_instruction": ""}, dummy_rec, [])

    monkeypatch.setattr(UnifiedLLMClient, "chat_with_tools", fake_qa_cwt)
    qa_out = answer_circuit_question(proj, "R3 是什么", provider="deepseek", api_key="sk-test")
    assert tool_probe["lower"]["components"][0]["value"] is not None
    assert len(tool_probe["str_des"]["components"]) == 1 and tool_probe["str_des"]["components"][0]["designator"] == "R3"
    assert "PROG" in tool_probe["str_net"]["nets"] and len(tool_probe["str_net"]["nets"]["PROG"]["pads"]) > 0
    assert len(tool_probe["search_ohm"]["parts"]) > 0
    assert tool_probe["has_fallback"] is True
    assert qa_out["referenced_designators"] == ["R3"]
    assert qa_out["referenced_nets"] == ["PROG"]


# ==============================================================================
# P2-1, P2-3(NO_PROXY/Timeout), P2-5(cli_bridge), P3-1(min_modified_count), 预检防孤儿目录
# ==============================================================================


def test_p2_1_orchestrator_precheck_event_order_and_rollback_ai_review_sync(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P2-1 & 预检：非法 hops/provider 绝不创建孤儿目录；反思事件按严格时间序；回滚后 AI 审图用 signoff_before；累加 duration_ms。"""
    _mock_offline_bridge(monkeypatch)
    orch = EcoMultiAgentOrchestrator()

    # 1) 非法 hops=-1 与未知 provider 在 copytree 之前即拦截，work_dir 不得被创建
    orphan_hops = tmp_path / "orphan_hops"
    with pytest.raises(ValueError, match="hops"):
        orch.run(EcoRequest(project_dir=CLEAN_BREATH, instruction="检查", hops=-1, work_dir=orphan_hops))
    assert not orphan_hops.exists()

    orphan_prov = tmp_path / "orphan_prov"
    with pytest.raises(ValueError, match="未知厂商"):
        orch.run(EcoRequest(project_dir=CLEAN_BREATH, instruction="检查", provider="bogus_vendor", work_dir=orphan_prov))
    assert not orphan_prov.exists()

    # 2) 反思重试事件严格按时间序：auditor.rollback 必须在 self_correction 之前，且 duration_ms 累加
    attempt = {"n": 0}
    dummy_rec_1 = ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=111, prompt_tokens=100, completion_tokens=20, passed=True)
    dummy_rec_2 = ProviderRunRecord(provider_id="deepseek", vendor="DeepSeek", model="deepseek-chat", duration_ms=222, prompt_tokens=150, completion_tokens=30, passed=True)

    def fake_retry_cwt(self, *a: Any, **kw: Any) -> Any:
        attempt["n"] += 1
        if attempt["n"] == 1:
            return (
                {"summary": "r1", "actions": [{"action_type": "update_sch_attrs", "designator": "R3", "updates": {"Supplier Part": "C99999999"}}]},
                dummy_rec_1.model_copy(),
                [],
            )
        return (
            {"summary": "r2", "actions": [{"action_type": "update_sch_attrs", "designator": "R3", "updates": {"Value": "10kΩ", "Name": "10kΩ", "Supplier Part": "C25804"}}]},
            dummy_rec_2.model_copy(),
            [],
        )

    captured_ctx: dict[str, Any] = {}
    monkeypatch.setattr(UnifiedLLMClient, "chat_with_tools", fake_retry_cwt)
    monkeypatch.setattr(
        UnifiedLLMClient,
        "semantic_circuit_review",
        lambda self, ctx: (captured_ctx.update(ctx) or {"summary": "ok", "overall_confidence": "high", "architecture_notes": [], "semantic_findings": []}, dummy_rec_1),
    )

    res_retry = orch.run(
        EcoRequest(
            project_dir=CLEAN_BREATH,
            instruction="将 R3 改为 10k",
            target_designators=["R3"],
            provider="deepseek",
            api_key="sk-test",
            max_llm_retries=1,
            run_ai_review=True,
            live_eda=False,
            work_dir=tmp_path / "retry_seq",
        )
    )
    phases = [f"{e.agent}.{e.phase}" for e in res_retry.events]
    assert phases.index("auditor.rollback") < phases.index("orchestrator.self_correction")
    assert phases.index("auditor.audit_pass") < phases.index("auditor.ai_semantic_review")
    assert res_retry.plan.llm_record is not None and res_retry.plan.llm_record.duration_ms == 333

    # 3) 回滚后 AI 审图传入 signoff_before（27 分），而非回滚前脏改版的 47 分
    captured_ctx.clear()
    monkeypatch.setattr(
        UnifiedLLMClient,
        "chat_with_tools",
        lambda self, *a, **kw: (
            {
                "summary": "bad",
                "actions": [
                    {"action_type": "update_sch_attrs", "designator": "R1", "updates": {"Value": "5.1kΩ", "Name": "5.1kΩ", "Supplier Part": "C23186"}},
                    {"action_type": "update_sch_attrs", "designator": "R2", "updates": {"Value": "5.1kΩ", "Name": "5.1kΩ", "Supplier Part": "C23186"}},
                    {"action_type": "move_pcb_component", "designator": "U3", "dx_mil": 50.0},
                ],
            },
            dummy_rec_1.model_copy(),
            [],
        ),
    )
    res_rb = orch.run(
        EcoRequest(
            project_dir=CASE0_DIR,
            instruction="修复 R1/R2",
            target_designators=["R1"],
            provider="deepseek",
            api_key="sk-test",
            max_llm_retries=0,
            run_ai_review=True,
            live_eda=False,
            work_dir=tmp_path / "rb_ai_ctx",
        )
    )
    assert res_rb.status == "ROLLED_BACK"
    assert res_rb.signoff_before is not None
    assert captured_ctx["static_signoff_summary"]["health_score"] == res_rb.signoff_before.health_score == 27


def test_p2_3_p2_5_p3_1_no_proxy_timeout_close_sessions_and_min_modified_count(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """P2-3(NO_PROXY/Timeout)、P2-5(会话精准关闭)、P3-1(min_modified_count 与非目录料号补全)。"""
    # 1) NO_PROXY 含 [::1] 时 fetch_lcsc_public_part 会先 sanitize_no_proxy，不再在 Client 构造期抛 InvalidURL
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,[::1]")
    called = {"get": False}

    class _FakeOkClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            # 确认 NO_PROXY 已被清理掉 [::1]
            import os
            assert "[::1]" not in os.environ.get("NO_PROXY", "")

        def __enter__(self) -> _FakeOkClient:
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def get(self, url: str, params: Any = None) -> _FakeResp:
            called["get"] = True
            return _FakeResp({"result": {"productCode": "C23231", "productModel": "0603WAF6802T5E", "encapStandard": "0603", "productNameEn": "68kΩ"}})

    planner_mod._LCSC_PUBLIC_CACHE.pop("C23231", None)
    monkeypatch.setattr(httpx, "Client", _FakeOkClient)
    pub = fetch_lcsc_public_part("C23231", timeout_sec=1.0)
    assert called["get"] is True and pub is not None and pub["found"] is True

    # 2) _verify_lcsc_parts 捕获 TimeoutError 优雅降级
    class _TimeoutBridge:
        def session_list(self) -> list[dict[str, Any]]:
            raise TimeoutError("timeout")

    verifs = EcoPlannerAgent(bridge=_TimeoutBridge())._verify_lcsc_parts(["C23162"], live_eda=True)  # type: ignore[arg-type]
    assert len(verifs) == 1 and verifs[0].found is True and verifs[0].source == "verified_catalog"

    # 3) close_sessions_for_project 仅关闭目标工程会话，不误杀同级兄弟目录与前缀重名目录
    proj_a = tmp_path / "proj_A"
    proj_b = tmp_path / "proj_B"
    proj_a_v2 = tmp_path / "proj_A_v2"
    b_fake = object.__new__(LcedaCliBridge)
    closed_sids: list[str] = []
    b_fake.session_list = lambda: [  # type: ignore[method-assign]
        {"sessionId": "sid_A", "status": "alive", "path": str(proj_a)},
        {"sessionId": "sid_A_file", "status": "alive", "path": str(proj_a / "board.eprj3")},
        {"sessionId": "sid_B", "status": "alive", "path": str(proj_b)},
        {"sessionId": "sid_A_v2", "status": "alive", "path": str(proj_a_v2 / "board.eprj3")},
    ]
    b_fake.session_close = lambda sid, destroy=True: closed_sids.append(sid) or {}  # type: ignore[method-assign]
    cnt = b_fake.close_sessions_for_project(proj_a)
    assert cnt == 2 and closed_sids == ["sid_A", "sid_A_file"]

    # 4) verify_semantic_eco_checks 校验 min_modified_count
    proj = load_project(CLEAN_BREATH)
    ok_min, msg_min = verify_semantic_eco_checks(proj, {"min_modified_count": 2}, modified_count=1)
    assert ok_min is False and "最小变更数 2" in msg_min
    ok_min2, _ = verify_semantic_eco_checks(proj, {"min_modified_count": 2}, modified_count=2)
    assert ok_min2 is True
