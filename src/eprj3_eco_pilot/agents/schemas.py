"""多 Agent 硬件 ECO 编排器的强类型协议模型（Pydantic v2）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr

from eprj3_eco_pilot.llm_client import ProviderRunRecord
from eprj3_eco_pilot.models import (
    BomAuditReport,
    ConstraintLock,
    EcoDiffReport,
    ImpactAnalysis,
)
from eprj3_eco_pilot.pcb_dfm import PcbDfmSummary
from eprj3_eco_pilot.signoff import SignoffReport


def now_iso() -> str:
    """生成带本地精度的可读时间戳字符串。"""
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


class AgentEvent(BaseModel):
    """单个 Agent 在执行过程中的结构化事件，用于终端进度条与 Web SSE 直播。"""

    timestamp: str = Field(default_factory=now_iso)
    agent: Literal["topology", "planner", "executor", "auditor", "orchestrator"]
    phase: str
    status: Literal["started", "info", "passed", "failed", "rolled_back"]
    message: str
    payload: dict[str, Any] = Field(default_factory=dict)


class EcoAction(BaseModel):
    """可执行原子级硬件变更动作。"""

    action_type: Literal["update_sch_attrs", "widen_pcb_net_tracks", "move_pcb_component", "resize_board_outline"]
    designator: str | None = None
    updates: dict[str, str] = Field(default_factory=dict)
    net_name: str | None = None
    target_width_mil: float = 0.0
    dx_mil: float = 0.0
    dy_mil: float = 0.0
    d_angle: float = 0.0
    delta_w_mil: float = 0.0
    delta_h_mil: float = 0.0
    rationale: str = ""


class EcoRequest(BaseModel):
    """驱动多 Agent ECO 流水线的完整输入请求。"""

    project_dir: Path
    instruction: str
    target_designators: list[str] = Field(default_factory=list)
    hops: int = 1
    provider: str = "deterministic"
    model: str | None = None
    api_key: str | None = Field(default=None, exclude=True, repr=False)
    base_url: str | None = Field(default=None, exclude=True)
    explicit_actions: list[EcoAction] = Field(default_factory=list)
    semantic_checks: dict[str, Any] = Field(default_factory=dict)
    locked_designators: list[str] | None = None
    lock_board_outline: bool = True
    live_eda: bool = False
    keep_window_open: bool = True
    work_dir: Path | None = None
    out_dir: Path | None = None
    import_to_pcb: bool = True
    rebuild_pours: bool = True
    run_ai_review: bool = True
    max_llm_retries: int = 1


class LcscVerification(BaseModel):
    """拟替换立创器件的真实性核验结果（支持客户端实时核验或本地目录）。"""

    lcsc_id: str
    found: bool
    name: str = ""
    manufacturer_part: str = ""
    footprint_name: str = ""
    value: str = ""
    jlcpcb_class: str = "Unknown"
    has_3d_model: bool = False
    source: Literal["lceda_live", "verified_catalog", "lcsc_public_api", "offline_unverified"] = "verified_catalog"


class EcoPlan(BaseModel):
    """由 EcoPlannerAgent 产出的结构化硬件 ECO 变更计划。"""

    provider_id: str
    model: str
    target_designators: list[str] = Field(default_factory=list)
    hops: int = 1
    summary: str
    actions: list[EcoAction] = Field(default_factory=list)
    lcsc_verifications: list[LcscVerification] = Field(default_factory=list)
    risk_notes: list[str] = Field(default_factory=list)
    validation_errors: list[str] = Field(default_factory=list)
    reasoning_summary: str = ""
    tool_calls_trace: list[dict[str, Any]] = Field(default_factory=list)
    llm_record: ProviderRunRecord | None = None


class ClientVerifyResult(BaseModel):
    """嘉立创EDA CLI (`format validate` + 活客户端 DRC/导入) 真实验证结果。"""

    executed_live: bool = False
    session_id: str | None = None
    format_before_strict_errors: int = 0
    format_after_strict_errors: int = 0
    format_before_lenient_errors: int = 0
    format_after_lenient_errors: int = 0
    format_after_lenient_passed: bool | None = None
    format_baseline_checked: bool = False
    format_status: Literal["SKIPPED", "CHECKED", "POST_ONLY", "ERROR"] = "SKIPPED"
    sch_drc_passed: bool | None = None
    sch_drc_count: int | None = None
    sch_netlist_parts: int | None = None
    netlist_check: dict[str, Any] | None = None
    _netlist_text: str = PrivateAttr(default="")
    pcb_imported: bool | None = None
    pcb_drc_passed: bool | None = None
    pcb_drc_count: int | None = None
    pcb_uuid: str | None = None
    pcb_title: str | None = None
    pcb_stats: dict[str, int] = Field(default_factory=dict)
    window_kept_open: bool = False
    execution_errors: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def verification_scope(
    client: ClientVerifyResult, *, passed: bool, has_pcb: bool, changed: bool,
    rolled_back: bool, restored: bool,
) -> dict[str, str]:
    """分开表达流程状态与实际取得的证据，避免把静态改版当作已同步。"""
    if rolled_back:
        if restored:
            return dict(code="ROLLED_BACK", title="已回滚", detail="结构化工程文件已通过摘要复核。以下改动为回滚前的尝试。")
        return dict(code="RESTORE_UNVERIFIED", title="回滚待确认", detail="文件摘要未能确认复原。请保留原工程并核对副本。")
    if not passed or client.execution_errors:
        return dict(code="FAILED", title="检查未通过", detail="查看审查明细，确认失败项后重新验证。")
    if not client.executed_live:
        if changed and has_pcb:
            return dict(code="SYNC_REQUIRED", title="改版后待同步核对",
                        detail="仅完成静态检查。请在嘉立创核对原理图与 PCB 同步状态，并运行两端 DRC。")
        return dict(code="STATIC_ONLY", title="仅静态检查", detail="未运行嘉立创客户端 DRC。")
    pins = client.netlist_check or {}
    if (has_pcb and (not changed or client.pcb_imported is True)
            and client.sch_drc_passed is True and client.sch_drc_count == 0
            and client.pcb_drc_passed is True and client.pcb_drc_count == 0
            and pins.get("pins_match") is True and pins.get("matched", 0) > 0):
        action = "已导入 PCB 变更" if changed else "只读核对"
        return dict(code="LIVE_VERIFIED", title="实机已核对",
                    detail=f"{action}。两端 DRC 均为 0，{pins['matched']} 个联网引脚严格匹配。仍需按投产要求复核。")
    return dict(code="LIVE_PARTIAL", title="实机检查范围有限",
                detail="未取得完整的原理图与 PCB 双端 DRC、同步及逐脚网表证据。")


class ElectricalAuditItem(BaseModel):
    """硬件安全审查单项结论。"""

    check: str
    passed: bool
    detail: str


class AgentRunResult(BaseModel):
    """4-Agent 协作 ECO 全流程的完整审计输出产物。"""

    success: bool
    status: Literal["PASSED", "ROLLED_BACK", "FAILED"]
    work_project_dir: Path
    instruction: str
    provider: str
    impact: ImpactAnalysis
    bom_before: BomAuditReport
    bom_after: BomAuditReport | None = None
    signoff_before: SignoffReport | None = None
    signoff_after: SignoffReport | None = None
    dfm_before: PcbDfmSummary | None = None
    dfm_after: PcbDfmSummary | None = None
    constraint_lock: ConstraintLock
    plan: EcoPlan
    client_verify: ClientVerifyResult
    verification: dict[str, str] = Field(default_factory=dict)
    eco_diff: EcoDiffReport
    electrical_audits: list[ElectricalAuditItem] = Field(default_factory=list)
    rollback_triggered: bool = False
    rollback_verified: bool = False
    sha256_before: dict[str, str] = Field(default_factory=dict)
    sha256_after: dict[str, str] = Field(default_factory=dict)
    report_markdown: str = ""
    events: list[AgentEvent] = Field(default_factory=list)
    duration_ms: int = 0
    retry_count: int = 0
    ai_review: dict[str, Any] | None = None
