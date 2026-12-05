"""EcoMultiAgentOrchestrator：串联四大硬件专家 Agent 并持久化输出可复现审计报告。"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from eprj3_eco_pilot.agents.auditor_agent import HardwareAuditorAgent
from eprj3_eco_pilot.agents.executor_agent import ExecutionBridgeAgent
from eprj3_eco_pilot.agents.planner_agent import EcoPlannerAgent
from eprj3_eco_pilot.agents.schemas import AgentEvent, AgentRunResult, EcoRequest
from eprj3_eco_pilot.agents.topology_agent import TopologyImpactAgent
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge

EventCallback = Callable[[AgentEvent], None]


def _prepare_work_project(src_dir: Path, work_dir: Path | None) -> Path:
    """准备隔离可写工作副本（避免直接破坏基线示例目录，可原位重复运行）。"""
    src = src_dir.resolve()
    if work_dir is None:
        return src
    dst = work_dir.resolve()
    if dst == src:
        return src
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    return dst


def _try_default_bridge() -> LcedaCliBridge | None:
    """尝试自动探测并创建 lceda-pro 桥接器；未安装桌面端环境（如 CI）安全返回 None。"""
    try:
        return LcedaCliBridge()
    except FileNotFoundError:
        return None


class EcoMultiAgentOrchestrator:
    """四阶段 Multi-Agent 硬件 ECO 编排器（Topology -> Planner -> Executor -> Auditor）。"""

    def __init__(self, bridge: LcedaCliBridge | None = None) -> None:
        self.bridge = bridge if bridge is not None else _try_default_bridge()
        self.topology_agent = TopologyImpactAgent()
        self.planner_agent = EcoPlannerAgent(bridge=self.bridge)
        self.executor_agent = ExecutionBridgeAgent(bridge=self.bridge)
        self.auditor_agent = HardwareAuditorAgent()

    def run(
        self,
        request: EcoRequest,
        on_event: EventCallback | None = None,
    ) -> AgentRunResult:
        t0 = time.perf_counter()
        events: list[AgentEvent] = []

        def emit(evt: AgentEvent) -> None:
            events.append(evt)
            if on_event:
                on_event(evt)

        emit(
            AgentEvent(
                agent="orchestrator",
                phase="init",
                status="started",
                message=f"启动 4-Agent 硬件增量改版编排流程（模式={'实机客户端联动' if request.live_eda else 'CLI静态+格式门禁'}）",
            )
        )

        # 若外部未显式指定 work_dir 且原路径在 examples/ 下，默认复制至 runs/ 工作副本保护基线资产
        target_work_dir = request.work_dir
        if target_work_dir is None and "examples" in [p.lower() for p in request.project_dir.resolve().parts]:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            repo_root = Path(__file__).resolve().parents[3]
            target_work_dir = repo_root / "runs" / f"{request.project_dir.name}_{stamp}"

        work_dir = _prepare_work_project(request.project_dir, target_work_dir)
        work_req = request.model_copy(update={"project_dir": work_dir, "work_dir": work_dir})

        # Agent 1: 拓扑影响子图、投产排雷扫描与 BOM 审计
        before_project, impact, bom_before, lock, signoff_before = self.topology_agent.analyze(work_req, emit=emit)

        # Agent 2: ECO 方案规划、自愈选型与立创核验
        plan = self.planner_agent.plan(
            work_req, before_project, impact, bom_before, signoff_before=signoff_before, emit=emit
        )

        # Agent 3: 快照执行 + format validate + 桌面客户端验证
        snap_dir, sha_before, verify = self.executor_agent.execute(
            work_req, work_dir, before_project, lock, plan, emit=emit
        )

        # Agent 4: 最终审查、排雷复验、Diff 回归与字节级自动回滚
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        result = self.auditor_agent.audit_and_finalize(
            request=work_req,
            work_dir=work_dir,
            before_project=before_project,
            impact=impact,
            bom_before=bom_before,
            constraint_lock=lock,
            plan=plan,
            snap_dir=snap_dir,
            sha_before=sha_before,
            verify=verify,
            events=[],  # 下方合并前序事件
            duration_ms=elapsed_ms,
            signoff_before=signoff_before,
            emit=on_event,
        )
        # 保留完整 4 个 Agent 的按序事件流
        all_events = events + result.events
        result.events = all_events
        result.duration_ms = int((time.perf_counter() - t0) * 1000)

        emit_end = AgentEvent(
            agent="orchestrator",
            phase="complete",
            status="passed" if result.success else ("rolled_back" if result.rollback_verified else "failed"),
            message=f"4-Agent 流程结束：状态={result.status}，总耗时 {result.duration_ms} ms。",
            payload={"status": result.status, "duration_ms": result.duration_ms},
        )
        result.events.append(emit_end)
        if on_event:
            on_event(emit_end)

        if request.out_dir is not None:
            out_dir = request.out_dir.resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "eco_report.md").write_text(result.report_markdown, encoding="utf-8")
            (out_dir / "eco_run_result.json").write_text(
                json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        return result
