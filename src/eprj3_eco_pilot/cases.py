"""三大工业级基准用例发现与自动化回归运行器。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from eprj3_eco_pilot.agents import AgentEvent, AgentRunResult, EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.agents.auditor_agent import verify_semantic_eco_checks
from eprj3_eco_pilot.agents.schemas import EcoAction
from eprj3_eco_pilot.parser import load_project

DEFAULT_EXAMPLES_DIR = Path(__file__).resolve().parents[2] / "examples"


class CaseSpec(BaseModel):
    """单个工业级测试用例的元数据与验收断言。"""

    case_id: str
    order: int = 99
    title: str
    short_title: str = ""
    board_name: str = ""
    scenario_tag: str = ""
    category: str
    case_dir: Path
    project_dir: Path
    target_designators: list[str] = Field(default_factory=list)
    hops: int = 1
    instruction: str
    expected_status: Literal["PASSED", "ROLLED_BACK", "FAILED"] = "PASSED"
    expected_rollback: bool = False
    requires_llm_reasoning: bool = False
    explicit_actions: list[dict[str, Any]] = Field(default_factory=list)
    semantic_checks: dict[str, Any] = Field(default_factory=dict)
    lock_board_outline: bool = True
    live_recommended: bool = False
    keep_window_open: bool = True
    highlights: list[str] = Field(default_factory=list)


def discover_cases(examples_dir: Path | None = None, *, deterministic_only: bool = False) -> list[CaseSpec]:
    """扫描 examples/*/case_spec.json 并按预设顺序返回工业基准用例。"""
    base = (examples_dir or DEFAULT_EXAMPLES_DIR).resolve()
    specs: list[CaseSpec] = []
    if not base.exists():
        return specs

    for spec_file in sorted(base.glob("*/case_spec.json")):
        raw = json.loads(spec_file.read_text(encoding="utf-8"))
        proj_dir = (spec_file.parent / raw["project_dir"]).resolve()
        spec = CaseSpec(
            case_id=raw["case_id"],
            order=int(raw.get("order", 99)),
            title=raw["title"],
            short_title=str(raw.get("short_title") or raw["title"]),
            board_name=str(raw.get("board_name") or raw["case_id"]),
            scenario_tag=str(raw.get("scenario_tag") or raw.get("category", "硬件 ECO")),
            category=raw.get("category", "硬件 ECO 用例"),
            case_dir=spec_file.parent.resolve(),
            project_dir=proj_dir,
            target_designators=list(raw.get("target_designators") or []),
            hops=int(raw.get("hops", 1)),
            instruction=raw["instruction"],
            expected_status=raw.get("expected_status", "PASSED"),
            expected_rollback=bool(raw.get("expected_rollback", False)),
            requires_llm_reasoning=bool(raw.get("requires_llm_reasoning", False)),
            explicit_actions=list(raw.get("explicit_actions") or []),
            semantic_checks=dict(raw.get("semantic_checks") or {}),
            lock_board_outline=bool(raw.get("lock_board_outline", True)),
            live_recommended=bool(raw.get("live_recommended", False)),
            keep_window_open=bool(raw.get("keep_window_open", True)),
            highlights=list(raw.get("highlights") or []),
        )
        if deterministic_only and spec.requires_llm_reasoning:
            continue
        specs.append(spec)
    specs.sort(key=lambda c: (c.order, c.case_id))
    return specs


def evaluate_case_expectation(spec: CaseSpec, result: AgentRunResult, provider: str = "deterministic") -> bool:
    """判定运行结果是否严格命中用例预期状态、物理规格目标与字节级回滚验证。"""
    if spec.requires_llm_reasoning and provider == "deterministic":
        return False
    if result.status != spec.expected_status:
        return False
    if spec.expected_rollback:
        return bool(result.rollback_triggered and result.rollback_verified)
    if result.rollback_triggered:
        return False
    if spec.semantic_checks:
        after_proj = load_project(result.work_project_dir)
        sem_ok, _ = verify_semantic_eco_checks(
            after_proj,
            spec.semantic_checks,
            modified_count=len(result.eco_diff.modified_components),
            before_project=load_project(spec.project_dir),
        )
        if not sem_ok:
            return False
    return True


def case_report_status(spec: CaseSpec, result: AgentRunResult, provider: str) -> str:
    """规则模式未尝试语义改版时，明确标注能力边界，不掩盖回滚、异常或越界写入。"""
    if (spec.requires_llm_reasoning and provider == "deterministic"
            and result.status == "PASSED" and result.success and not result.rollback_triggered
            and not result.plan.actions and not result.plan.validation_errors
            and not result.client_verify.execution_errors and result.sha256_before
            and result.sha256_before == result.sha256_after):
        return "RULE_LIMIT"
    return result.status


def run_case_spec(
    spec: CaseSpec,
    orchestrator: EcoMultiAgentOrchestrator | None = None,
    provider: str = "deterministic",
    model: str | None = None,
    live_eda: bool = False,
    all_live: bool = False,
    out_dir: Path | None = None,
    work_dir: Path | None = None,
    on_event: object | None = None,
) -> tuple[AgentRunResult, bool]:
    """执行单个标准用例并核对验收断言。"""
    orch = orchestrator or EcoMultiAgentOrchestrator()
    case_out = (out_dir / spec.case_id) if out_dir is not None else None
    case_work = work_dir if work_dir is not None else (
        (out_dir / spec.case_id / "work") if out_dir is not None else None
    )
    use_live = bool(live_eda and (spec.live_recommended or all_live))

    req = EcoRequest(
        project_dir=spec.project_dir,
        instruction=spec.instruction,
        target_designators=list(spec.target_designators),
        hops=spec.hops,
        provider=provider,
        model=model,
        explicit_actions=[EcoAction.model_validate(a) for a in spec.explicit_actions],
        semantic_checks=dict(spec.semantic_checks),
        lock_board_outline=spec.lock_board_outline,
        live_eda=use_live,
        keep_window_open=spec.keep_window_open,
        work_dir=case_work,
        out_dir=case_out,
    )
    cb = on_event if callable(on_event) else None
    result = orch.run(req, on_event=cb)  # type: ignore[arg-type]
    return result, evaluate_case_expectation(spec, result, provider=provider)
