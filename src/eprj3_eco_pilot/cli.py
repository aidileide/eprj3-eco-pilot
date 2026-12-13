"""eco-pilot 命令行入口：集成工程解析、影响子图、Diff 回归、格式校验与多模型清单。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.cases import case_report_status, discover_cases, run_case_spec
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, LcedaCliError
from eprj3_eco_pilot.diff import compute_eco_diff, render_eco_diff_markdown
from eprj3_eco_pilot.export_pack import export_production_pack
from eprj3_eco_pilot.graph import compute_impact_subgraph
from eprj3_eco_pilot.llm_client import BUILTIN_PROVIDERS, UnifiedLLMClient, load_dotenv_if_present
from eprj3_eco_pilot.mcp_server import build_mcp_config_dict, run_stdio_server
from eprj3_eco_pilot.models import ConstraintLock
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit
from eprj3_eco_pilot.signoff import run_hardware_signoff


def _configure_stdio_utf8() -> None:
    """确保 Windows 默认 GBK(cp936) 终端下输出 ¥/Ω/×/→ 等符号时不触发 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                try:
                    reconf(errors="replace")
                except Exception:
                    pass


_configure_stdio_utf8()

app = typer.Typer(
    name="eco-pilot",
    help="EPRJ3-ECO-Pilot v2.7：面向嘉立创 .eprj3 与 lceda-pro CLI 的真 AI Agent 排雷、跨网表改版、PCB 线宽 DFM 闭环、电路问答与 MCP 平台",
    no_args_is_help=True,
)
console = Console()

_CLI_HANDLED_ERRORS = (
    FileNotFoundError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    OSError,
    LcedaCliError,
    json.JSONDecodeError,
)


@app.callback()
def _main_callback() -> None:
    """CLI 全局初始化：兼容 Windows 中文终端流编码。"""
    _configure_stdio_utf8()


def _fail_cli(exc: Exception) -> None:
    """将常见用户入参/空目录/损坏工程/路径冲突/未知位号等异常转为单行中文报错并退出，不打印裸 Traceback。"""
    msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
    console.print(f"[red]错误：[/red]{rich_escape(str(msg))}")
    raise typer.Exit(code=1) from None


@app.command()
def doctor() -> None:
    """检查本机嘉立创EDA专业版 CLI (`lceda-pro`) 与编辑器 Bridge 状态。"""
    try:
        bridge = LcedaCliBridge()
    except (FileNotFoundError, OSError) as exc:
        console.print(f"[red]未就绪:[/red] {rich_escape(str(exc))}")
        raise typer.Exit(code=1) from None

    console.print(f"[green]可执行文件:[/green] {rich_escape(str(bridge.executable))}")
    try:
        doc_info = bridge.doctor()
        mode_info = bridge.mode_query()
    except (LcedaCliError, OSError, ValueError) as exc:
        console.print(f"[red]CLI 探测异常:[/red] {rich_escape(str(exc))}")
        raise typer.Exit(code=1) from None

    connected = bool(doc_info.get("connected"))
    status_tag = "[green]已连接[/green]" if connected else "[yellow]未连接（请打开客户端窗口）[/yellow]"
    console.print(
        Panel(
            f"Bridge 状态: {status_tag}\n"
            f"Endpoint: {rich_escape(str(doc_info.get('endpoint')))}\n"
            f"Bridge 版本: {rich_escape(str(doc_info.get('bridgeVersion')))}\n"
            f"版本匹配: {rich_escape(str(doc_info.get('versionMatch')))}\n"
            f"运行模式: {rich_escape(str(mode_info.get('mode')))}",
            title="lceda-pro 环境诊断",
        )
    )
    if not connected:
        raise typer.Exit(code=2)


@app.command()
def inspect(
    project_dir: Path = typer.Argument(..., help=".eprj3 工程目录路径"),
) -> None:
    """解析并展示 `.eprj3` 工程的器件清单、网络拓扑与 PCB 板框信息。"""
    try:
        proj = load_project(project_dir)
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    nets_text = ", ".join(proj.nets) if proj.nets else "无"
    console.print(
        Panel(
            f"工程名称: [bold]{rich_escape(str(proj.name))}[/bold]\n"
            f"工程路径: {rich_escape(str(proj.root_dir))}\n"
            f"原理图页: {len(proj.sch_files)} | PCB 文件: {len(proj.pcb_files)}\n"
            f"板框轮廓: {len(proj.board_outlines)} | 铜皮线段: {len(proj.pcb_tracks)} | 过孔: {len(proj.pcb_vias)}\n"
            f"网络列表 ({len(proj.nets)}): {rich_escape(nets_text)}",
            title="EPRJ3 工程总览",
        )
    )

    sch_table = Table(title="元器件汇总（原理图 / PCB 对齐）")
    sch_table.add_column("位号", style="cyan")
    sch_table.add_column("原理图型号/值")
    sch_table.add_column("PCB 坐标 (mil)")
    sch_table.add_column("角度")
    sch_table.add_column("板层")

    pcb_map = {c.designator: c for c in proj.pcb_components}
    sch_map = {c.designator: c for c in proj.sch_components if not c.is_power_or_port and c.designator}
    for des in sorted(set(pcb_map) | set(sch_map)):
        sc = sch_map.get(des)
        pc = pcb_map.get(des)
        val_txt = f"{sc.name or '-'} / {sc.value or '-'}" if sc else "-"
        pos_txt = f"({pc.x}, {pc.y})" if pc else "-"
        ang_txt = f"{pc.angle}°" if pc else "-"
        layer_txt = str(pc.layer_id) if pc else "-"
        sch_table.add_row(rich_escape(des), rich_escape(val_txt), rich_escape(pos_txt), rich_escape(ang_txt), layer_txt)

    console.print(sch_table)


@app.command()
def impact(
    project_dir: Path = typer.Argument(..., help=".eprj3 工程目录路径"),
    targets: str = typer.Option(..., "--targets", "-t", help="拟修改的器件位号，多个用逗号分隔，如 R1,U1"),
    hops: int = typer.Option(1, "--hops", "-h", min=0, help="拓扑传播跳数（0=仅自身属性，1=直连信号邻居）"),
    include_power: bool = typer.Option(False, "--include-power", help="是否包含 GND/VCC 等全局供电网扩散"),
) -> None:
    """计算目标器件改版时的最小受影响拓扑子图与可冻结安全区。"""
    try:
        target_list = [x.strip() for x in targets.split(",") if x.strip()]
        if not target_list:
            raise ValueError("未指定有效目标器件位号（--targets/-t 不能为空）")
        proj = load_project(project_dir)
        res = compute_impact_subgraph(
            proj,
            target_designators=target_list,
            hops=hops,
            ignore_power_nets=not include_power,
        )
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)

    console.print(
        Panel(
            f"目标改版器件: [bold cyan]{rich_escape(', '.join(res.target_designators))}[/bold cyan] (hops={res.hops})\n"
            f"已隔离全局电源/地网: {rich_escape(', '.join(res.ignored_global_nets) if res.ignored_global_nets else '无')}\n"
            f"受影响器件 ({len(res.affected_designators)}): [yellow]{rich_escape(', '.join(res.affected_designators))}[/yellow]\n"
            f"受影响信号网: {rich_escape(', '.join(res.affected_signal_nets) if res.affected_signal_nets else '无')}\n"
            f"外部边界信号网: {rich_escape(', '.join(res.boundary_nets) if res.boundary_nets else '无')}\n"
            f"可冻结未受影响器件 ({len(res.untouched_designators)}): [green]{rich_escape(', '.join(res.untouched_designators) if res.untouched_designators else '无')}[/green]",
            title="最小影响子图分析结果",
        )
    )


@app.command()
def diff(
    before_dir: Path = typer.Argument(..., help="改版前 .eprj3 工程目录"),
    after_dir: Path = typer.Argument(..., help="改版后 .eprj3 工程目录"),
    lock: Optional[str] = typer.Option(None, "--lock", "-l", help="需要锁定 PCB 位姿的器件位号（逗号分隔）"),
    no_outline_lock: bool = typer.Option(False, "--no-outline-lock", help="关闭板框位置锁定校验"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="将 Markdown ECO Diff 报告写入文件"),
) -> None:
    """对比改版前后两个工程并执行物理约束锁回归检查。"""
    try:
        before_proj = load_project(before_dir)
        after_proj = load_project(after_dir)
        locked_list = [x.strip() for x in lock.split(",") if x.strip()] if lock else []
        constraint = ConstraintLock(
            lock_board_outline=not no_outline_lock,
            locked_designators=locked_list,
        )
        report = compute_eco_diff(before_proj, after_proj, lock=constraint)
        md = render_eco_diff_markdown(report)
        console.print(md, markup=False)

        if out is not None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(md, encoding="utf-8")
            console.print(f"[green]ECO Diff 报告已保存至:[/green] {rich_escape(str(out.resolve()))}")
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)

    if not report.passed_regression:
        raise typer.Exit(code=1)


@app.command()
def validate(
    project_dir: Path = typer.Argument(..., help="待校验的 .eprj3 工程目录"),
    lenient: bool = typer.Option(False, "--lenient", help="启用宽容模式以兼容旧版本客户端字段"),
) -> None:
    """调用官方 `lceda-pro format validate` 对工程内全部容器文件执行格式检查。"""
    try:
        bridge = LcedaCliBridge()
        summary = bridge.validate_project_files(project_dir, lenient=lenient)
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)

    table = Table(title=f"lceda-pro format validate 结果（lenient={lenient}）")
    table.add_column("文件", style="cyan")
    table.add_column("结果")
    table.add_column("Error")
    table.add_column("Warning")
    table.add_column("Info")

    for r in summary.results:
        badge = "[green]PASS[/green]" if r.passed else "[red]FAIL[/red]"
        table.add_row(
            rich_escape(r.file_path.name),
            badge,
            str(r.error_count),
            str(r.warning_count),
            str(r.info_count),
        )
    console.print(table)

    for r in summary.results:
        for prob in r.problems[:5]:
            if prob.get("severity") == "error":
                head_tag = rich_escape(f"[{r.file_path.name}:{prob.get('fileLine')}] {prob.get('code')}:")
                msg_txt = rich_escape(str(prob.get("message") or ""))
                console.print(f"[red]{head_tag}[/red] {msg_txt}")

    if not summary.all_passed:
        raise typer.Exit(code=1)


@app.command()
def providers() -> None:
    """列出内置支持的 14 家主流大模型厂商及当前 .env / 中转站凭据状态。"""
    load_dotenv_if_present()
    table = Table(title="EPRJ3-ECO-Pilot 内置多模型适配清单（14 家，兼容中转站）")
    table.add_column("ID", style="cyan")
    table.add_column("厂商")
    table.add_column("生效模型")
    table.add_column("环境变量")
    table.add_column("当前状态")

    for spec in BUILTIN_PROVIDERS:
        client = UnifiedLLMClient(provider_id=spec.id)
        if not spec.requires_api_key:
            status = "[green]本地端点（免密钥）[/green]"
        elif client.uses_relay:
            status = "[green]中转站已接管[/green]"
        elif client.is_configured():
            status = "[green]已配置[/green]"
        else:
            status = "[dim]未设置[/dim]"
        table.add_row(
            rich_escape(spec.id),
            rich_escape(spec.vendor),
            rich_escape(str(client.model)),
            rich_escape(spec.env_key),
            status,
        )

    console.print(table)


@app.command()
def eco(
    project_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="目标 .eprj3 工程目录"),
    instruction: str = typer.Option(..., "--instruction", "-i", help="自然语言硬件改版或审计需求"),
    targets: Optional[str] = typer.Option(None, "--targets", "-t", help="可选逗号分隔锚点位号，如 R3"),
    hops: int = typer.Option(1, "--hops", min=0, help="影响子图邻域跳数"),
    provider: str = typer.Option("deterministic", "--provider", "-p", help="规划引擎：deterministic 或 14 家厂商 ID"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="覆盖厂商默认模型"),
    live: bool = typer.Option(False, "--live/--no-live", help="是否驱动可见桌面嘉立创EDA完成查库与 SCH/PCB DRC"),
    keep_open: bool = typer.Option(True, "--keep-open/--no-keep-open", help="实机运行后是否保持桌面 EDA 窗口可见置顶"),
    expect_status: str = typer.Option("PASSED", "--expect-status", help="预期结束状态（PASSED 或 ROLLED_BACK）"),
    work_dir: Optional[Path] = typer.Option(None, "--work-dir", help="工作副本目录，默认自动创建，不能与原工程相同"),
    out_dir: Optional[Path] = typer.Option(None, "--out-dir", "-o", help="报告与 JSON 产出目录"),
) -> None:
    """运行 4-Agent 协作硬件增量改版（拓扑隔离 -> 立创规划 -> 客户端执行 -> 审计回滚）。"""
    target_list = [x.strip() for x in targets.split(",") if x.strip()] if targets else []
    orch = EcoMultiAgentOrchestrator()

    def _on_event(evt) -> None:  # type: ignore[no-untyped-def]
        color = {"started": "cyan", "info": "blue", "passed": "green", "rolled_back": "yellow", "failed": "red"}.get(
            evt.status, "white"
        )
        prefix = rich_escape(f"[{evt.timestamp}] [{evt.agent}:{evt.phase}]")
        console.print(f"[{color}]{prefix}[/{color}] {rich_escape(str(evt.message))}")

    try:
        if work_dir is not None and work_dir.resolve() == project_dir.resolve():
            raise ValueError("工作副本不能与原工程相同。省略 --work-dir 即可自动创建。")
        if out_dir is not None and out_dir.resolve().is_relative_to(project_dir.resolve()):
            raise ValueError("报告输出目录应放在原工程外。")
        result = orch.run(
            EcoRequest(
                project_dir=project_dir,
                instruction=instruction,
                target_designators=target_list,
                hops=hops,
                provider=provider,
                model=model,
                live_eda=live,
                keep_window_open=keep_open,
                work_dir=work_dir,
                out_dir=out_dir,
            ),
            on_event=_on_event,
        )
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)

    table = Table(title=f"4-Agent 审查汇总（状态: {rich_escape(str(result.status))}，耗时: {result.duration_ms} ms）")
    table.add_column("检查项", style="cyan")
    table.add_column("结论")
    table.add_column("详细说明")
    for item in result.electrical_audits:
        badge = "[green]PASS[/green]" if item.passed else "[red]FAIL[/red]"
        table.add_row(rich_escape(str(item.check)), badge, rich_escape(str(item.detail)))
    console.print(table)
    console.print(f"工作副本  {rich_escape(str(result.work_project_dir))}")
    if result.verification:
        console.print(f"{result.verification['title']}  {result.verification['detail']}")

    if out_dir is not None:
        console.print(
            f"[green]完整审计报告已输出至:[/green] {rich_escape(str(out_dir.resolve() / 'eco_report.md'))}"
        )

    if result.status != expect_status:
        raise typer.Exit(code=1)


@app.command(name="run-cases")
def run_cases(
    examples_dir: Optional[Path] = typer.Option(None, "--examples-dir", help="自定义用例根目录（默认 examples/）"),
    provider: str = typer.Option("deterministic", "--provider", "-p", help="规划引擎"),
    live: bool = typer.Option(False, "--live/--no-live", help="在推荐用例（Case 0）联动桌面嘉立创EDA实时客户端"),
    all_live: bool = typer.Option(False, "--all-live", help="强制全部用例均拉起桌面客户端"),
    out_dir: Path = typer.Option(Path("runs/cases"), "--out-dir", "-o", help="所有用例结果沉淀目录"),
) -> None:
    """一键串行跑通全部 6 项工业级标准回归用例（5 块官方/真实电路板 + Case 5 跨网表公式计算挑战）。"""
    try:
        specs = discover_cases(examples_dir)
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    if not specs:
        console.print("[red]未在 examples/*/case_spec.json 发现任何标准用例。[/red]")
        raise typer.Exit(code=1)

    orch = EcoMultiAgentOrchestrator()
    summary_rows: list[dict[str, object]] = []
    all_ok = True

    table = Table(title="EPRJ3-ECO-Pilot 工业级回归测试套件汇总")
    table.add_column("用例 ID", style="cyan")
    table.add_column("预期 -> 实测")
    table.add_column("健康分变化")
    table.add_column("SMT 省费")
    table.add_column("回滚验证")
    table.add_column("锁定数")
    table.add_column("实机 DRC")
    table.add_column("耗时")

    try:
        for spec in specs:
            console.print(
                Panel.fit(
                    f"[bold]{rich_escape(spec.title)}[/bold]\n{rich_escape(spec.instruction)}",
                    title=rich_escape(spec.case_id),
                )
            )
            res, matched = run_case_spec(
                spec,
                orchestrator=orch,
                provider=provider,
                live_eda=live,
                all_live=all_live,
                out_dir=out_dir,
            )
            report_status = case_report_status(spec, res, provider)
            is_rule_limit = report_status == "RULE_LIMIT"
            if not is_rule_limit:
                all_ok = all_ok and matched
            if is_rule_limit:
                status_str = f"{spec.expected_status} -> [yellow]RULE_LIMIT (需大模型)[/yellow]"
            else:
                status_str = f"{spec.expected_status} -> [{'green' if matched else 'red'}]{res.status}[/{'green' if matched else 'red'}]"
            rb_str = "SHA-256 100%" if res.rollback_verified else ("触发未验证" if res.rollback_triggered else "-")
            sb = res.signoff_before.health_score if res.signoff_before else "-"
            sa = res.signoff_after.health_score if res.signoff_after else "-"
            score_str = f"{sb} -> {sa}"
            saved_rmb = (
                max(0.0, res.bom_before.estimated_extended_fee_rmb - res.bom_after.estimated_extended_fee_rmb)
                if res.bom_after
                else 0.0
            )
            save_str = f"[green]¥{saved_rmb:.0f}[/green]" if saved_rmb > 0 else "-"
            checked = res.client_verify
            if checked.executed_live:
                drc_str = f"SCH={checked.sch_drc_count}/PCB={checked.pcb_drc_count}"
            elif checked.format_status == "CHECKED":
                drc_str = f"fmt={checked.format_after_strict_errors}"
            else:
                drc_str = {"SKIPPED": "格式未执行", "ERROR": "格式执行失败", "POST_ONLY": "仅改后格式"}[checked.format_status]
            table.add_row(
                rich_escape(spec.case_id),
                status_str,
                score_str,
                save_str,
                rb_str,
                str(len(res.constraint_lock.locked_designators)),
                drc_str,
                f"{res.duration_ms} ms",
            )
            summary_rows.append(
                {
                    "case_id": spec.case_id,
                    "title": spec.title,
                    "expected_status": spec.expected_status,
                    "actual_status": report_status,
                    "execution_status": res.status,
                    "verification": res.verification,
                    "matched": matched,
                    "health_before": res.signoff_before.health_score if res.signoff_before else None,
                    "health_after": res.signoff_after.health_score if res.signoff_after else None,
                    "critical_before": res.signoff_before.critical_count if res.signoff_before else None,
                    "critical_after": res.signoff_after.critical_count if res.signoff_after else None,
                    "smt_savings_rmb": saved_rmb,
                    "rollback_verified": res.rollback_verified,
                    "locked_count": len(res.constraint_lock.locked_designators),
                    "executed_live": res.client_verify.executed_live,
                    "format_status": res.client_verify.format_status,
                    "sch_drc_count": res.client_verify.sch_drc_count,
                    "pcb_drc_count": res.client_verify.pcb_drc_count,
                    "duration_ms": res.duration_ms,
                    "report_path": str((out_dir.resolve() / spec.case_id / "eco_report.md")),
                }
            )

        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "cases_summary.json").write_text(json.dumps(summary_rows, ensure_ascii=False, indent=2), encoding="utf-8")
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    console.print(table)
    if not all_ok:
        raise typer.Exit(code=1)


@app.command()
def studio(
    host: str = typer.Option("127.0.0.1", "--host", help="监听主机地址"),
    port: int = typer.Option(8765, "--port", help="Web 监控台服务端口"),
    open_browser: bool = typer.Option(True, "--open-browser/--no-open-browser", help="启动后自动打开默认浏览器"),
) -> None:
    """启动 EPRJ3-ECO-Pilot 交互式硬件 ECO 监控台（FastAPI + 2D PCB 视图 + 4-Agent SSE 直播）。"""
    import threading
    import time
    import webbrowser

    import uvicorn

    from eprj3_eco_pilot.web.server import create_app

    web_app = create_app()
    url = f"http://{host}:{port}"
    console.print(f"[green]正在启动 EPRJ3-ECO-Pilot 交互式工作台:[/green] {rich_escape(url)}")
    if open_browser:
        def _open() -> None:
            time.sleep(1.0)
            webbrowser.open(url)
        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run(web_app, host=host, port=port, log_level="info")


@app.command()
def signoff(
    project_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="目标 .eprj3 工程目录"),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="可选输出体检结果 JSON 文件路径"),
) -> None:
    """运行 10 项投产前电路逻辑排雷与嘉立创 SMT 基础库省钱评估。"""
    try:
        proj = load_project(project_dir)
        rep = run_hardware_signoff(proj)
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    color = "green" if rep.health_score >= 90 else ("yellow" if rep.health_score >= 60 else "red")
    console.print(
        Panel.fit(
            f"[bold {color}]投产健康分：{rep.health_score}/100[/bold {color}]\n"
            f"致命雷(CRITICAL): {rep.critical_count} | 高风险(HIGH): {rep.high_count} | 成本/优化(MEDIUM): {rep.medium_count} | 待确认: {rep.review_count} | 通过: {rep.pass_count}\n"
            f"当前 SMT 扩展换料费预估：¥{rep.extended_fee_before_rmb:.0f} -> 自愈后 ¥{rep.extended_fee_after_rmb:.0f}（立省 ¥{rep.total_potential_savings_rmb:.0f}）",
            title=f"投产前体检：{rich_escape(str(rep.project_name))}",
        )
    )

    tbl = Table(title="电路逻辑排雷与基础库体检明细")
    tbl.add_column("规则", style="cyan")
    tbl.add_column("级别")
    tbl.add_column("检查项")
    tbl.add_column("涉及位号")
    tbl.add_column("详细结论")
    for f in rep.findings:
        sev_col = {"CRITICAL": "red", "HIGH": "yellow", "MEDIUM": "cyan", "PASS": "green"}.get(f.severity, "white")
        tbl.add_row(
            rich_escape(str(f.rule_id)),
            f"[{sev_col}]{rich_escape(str(f.severity))}[/{sev_col}]",
            rich_escape(str(f.title)),
            rich_escape(", ".join(f.designators[:6]) or "-"),
            rich_escape(str(f.detail)),
        )
    console.print(tbl)

    if rep.cost_optimizations:
        ctbl = Table(title="嘉立创扩展库 -> 基础库无损省钱平替清单")
        ctbl.add_column("旧料号(扩展)", style="yellow")
        ctbl.add_column("新料号(基础)", style="green")
        ctbl.add_column("规格 / 封装")
        ctbl.add_column("涉及位号")
        ctbl.add_column("省换料费")
        for c in rep.cost_optimizations:
            ctbl.add_row(
                rich_escape(str(c.old_lcsc)),
                rich_escape(f"{c.new_lcsc} ({c.new_manufacturer_part})"),
                rich_escape(f"{c.value} / {c.footprint}"),
                rich_escape(", ".join(c.designators)),
                f"¥{c.estimated_savings_rmb:.0f}",
            )
        console.print(ctbl)

    if json_out is not None:
        try:
            json_out.parent.mkdir(parents=True, exist_ok=True)
            json_out.write_text(json.dumps(rep.model_dump(mode="json"), ensure_ascii=False, indent=2), encoding="utf-8")
        except _CLI_HANDLED_ERRORS as exc:
            _fail_cli(exc)


@app.command()
def dfm(
    project_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="目标 .eprj3 工程目录"),
    json_out: Optional[Path] = typer.Option(None, "--json-out", help="可选输出 DFM 报告 JSON 路径"),
) -> None:
    """运行 5 项嘉立创 PCB 物理工艺（DFM）体检与免费打样资格校验。"""
    try:
        proj = load_project(project_dir)
        rep = run_pcb_dfm_audit(proj)
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    color = "green" if rep.dfm_score >= 90 else ("yellow" if rep.dfm_score >= 70 else "red")
    free_tag = "[green]符合 100×100mm 免费打样[/green]" if rep.free_prototype_eligible else "[yellow]超出免费打样尺寸[/yellow]"
    console.print(
        Panel.fit(
            f"[bold {color}]PCB DFM 工艺分：{rep.dfm_score}/100[/bold {color}] | {rep.layers_count} 层板 | "
            f"{rep.board_width_mm:.2f} × {rep.board_height_mm:.2f} mm ({free_tag})\n"
            f"最小线宽：{rep.min_track_mil or '-'} mil | 最小过孔：{rep.min_via_drill_mil or '-'} mil | "
            f"最小孔环：{rep.min_annular_ring_mil or '-'} mil | 最小电源线宽：{rep.min_power_track_mil or '-'} mil",
            title=f"嘉立创 PCB DFM 体检：{rich_escape(str(rep.project_name))}",
        )
    )

    tbl = Table(title="PCB 物理工艺规则明细")
    tbl.add_column("规则", style="cyan")
    tbl.add_column("级别")
    tbl.add_column("检查项")
    tbl.add_column("详细结论")
    for f in rep.findings:
        sev_col = {"CRITICAL": "red", "HIGH": "yellow", "MEDIUM": "cyan", "PASS": "green"}.get(f.severity, "white")
        tbl.add_row(
            rich_escape(str(f.rule_id)),
            f"[{sev_col}]{rich_escape(str(f.severity))}[/{sev_col}]",
            rich_escape(str(f.title)),
            rich_escape(str(f.detail)),
        )
    console.print(tbl)

    if json_out is not None:
        try:
            json_out.parent.mkdir(parents=True, exist_ok=True)
            json_out.write_text(json.dumps(rep.model_dump(mode="json"), ensure_ascii=False, indent=2), encoding="utf-8")
        except _CLI_HANDLED_ERRORS as exc:
            _fail_cli(exc)


@app.command("export-pack")
def export_pack(
    project_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="目标 .eprj3 工程目录"),
    out_dir: Path = typer.Option(Path("runs/export_pack"), "--out-dir", help="投产交付包输出目录"),
    eco_result_json: Optional[Path] = typer.Option(None, "--eco-result", help="可选指定 eco_run_result.json（留空自动探测）"),
) -> None:
    """一键生成嘉立创 SMT BOM CSV、贴片坐标 CPL CSV 与离线签核 HTML 报告。"""
    try:
        proj = load_project(project_dir)
        files = export_production_pack(proj, out_dir, eco_result_path=eco_result_json)
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    tbl = Table(title=f"嘉立创投产交付包已生成：{rich_escape(str(proj.name))}")
    tbl.add_column("文件类型", style="cyan")
    tbl.add_column("输出路径")
    tbl.add_column("大小", justify="right")
    for label, fp in files.items():
        tbl.add_row(rich_escape(str(label)), rich_escape(str(fp)), f"{fp.stat().st_size} B")
    console.print(tbl)


@app.command()
def mcp() -> None:
    """启动标准 stdio MCP Server（JSON-RPC 2.0），供 AI Agent 宿主直接挂载调用。"""
    run_stdio_server()


@app.command("ci-gate")
def ci_gate(
    project_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="目标 .eprj3 工程目录"),
    fail_on_critical: bool = typer.Option(True, "--fail-on-critical/--no-fail-on-critical", help="存在逻辑或 DFM CRITICAL 时返回非零退出码"),
    markdown_out: Optional[Path] = typer.Option(None, "--markdown-out", help="可选写入 GitHub Actions PR 评论 Markdown 摘要"),
) -> None:
    """面向 GitHub Actions / PR 审查的硬件投产质量门禁检查。"""
    try:
        proj = load_project(project_dir)
        so = run_hardware_signoff(proj)
        dfm_rep = run_pcb_dfm_audit(proj)
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    total_crit = so.critical_count + dfm_rep.critical_count
    gate_passed = (total_crit == 0) if fail_on_critical else True

    lines = [
        f"## EPRJ3-ECO-Pilot CI 硬件质量门禁：{'PASS' if gate_passed else 'BLOCKED'}",
        "",
        f"- **工程名称**：`{proj.name}`（`{dfm_rep.layers_count}` 层板，`{dfm_rep.board_width_mm:.2f} × {dfm_rep.board_height_mm:.2f} mm`）",
        f"- **电路逻辑健康分**：`{so.health_score}/100`（CRITICAL `{so.critical_count}` / HIGH `{so.high_count}` / MEDIUM `{so.medium_count}` / 待确认 `{so.review_count}`）",
        f"- **PCB DFM 工艺分**：`{dfm_rep.dfm_score}/100`（CRITICAL `{dfm_rep.critical_count}` / HIGH `{dfm_rep.high_count}` / MEDIUM `{dfm_rep.medium_count}`）",
        f"- **SMT 基础库优化潜力**：当前扩展换料费 `¥{so.extended_fee_before_rmb:.0f}`，可无损省下 `¥{so.total_potential_savings_rmb:.0f}`",
        "",
        "### 非 PASS 检出项明细",
    ]
    non_pass = [f for f in so.findings if f.severity != "PASS"] + [f for f in dfm_rep.findings if f.severity != "PASS"]
    if non_pass:
        for item in non_pass:
            lines.append(f"- `[{item.rule_id}] [{item.severity}]` **{item.title}**：{item.detail}")
    else:
        lines.append("- 无阻塞或风险项，全部 15 项电路与工艺规则检查通过。")

    md = "\n".join(lines) + "\n"
    if markdown_out is not None:
        try:
            markdown_out.parent.mkdir(parents=True, exist_ok=True)
            markdown_out.write_text(md, encoding="utf-8")
        except _CLI_HANDLED_ERRORS as exc:
            _fail_cli(exc)

    typer.echo(md)
    if not gate_passed:
        raise typer.Exit(code=2)


@app.command("mcp-config")
def mcp_config(
    json_only: bool = typer.Option(False, "--json-only", help="仅输出纯 JSON 便于管道重定向"),
) -> None:
    """输出可直接粘贴到 DeepSeek Harness / Hermes / Claude Code / Antigravity 的 MCP 挂载配置。"""
    cfg = build_mcp_config_dict()
    text = json.dumps(cfg, ensure_ascii=False, indent=2)
    if json_only:
        typer.echo(text)
        return
    console.print(Panel(Text(text), title="即插即用 MCP Server 配置（复制到宿主 mcpServers 即可）"))


@app.command("llm-test")
def llm_test(
    provider: str = typer.Option("deepseek", "--provider", "-p", help="厂商 ID，例如 deepseek / openai / anthropic-compat"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="覆盖默认模型名"),
    base_url: Optional[str] = typer.Option(None, "--base-url", help="可选覆盖兼容接口 Base URL（中转站）"),
    api_key: Optional[str] = typer.Option(None, "--api-key", help="可选覆盖 API Key（不填则自动读 .env / 环境变量）"),
) -> None:
    """测试单家大模型或中转站接口连通性与毫秒响应速度。"""
    try:
        client = UnifiedLLMClient(provider_id=provider, model=model, api_key=api_key, base_url=base_url)
        res = client.probe_connection()
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    pid_txt = rich_escape(str(res.get("provider_id", provider)))
    model_txt = rich_escape(str(res.get("model", "")))
    detail_txt = rich_escape(str(res.get("detail", "")))
    if res.get("ok"):
        console.print(f"[green][OK][/green] {pid_txt} ({model_txt}) -> {detail_txt}")
    else:
        console.print(f"[red][FAIL][/red] {pid_txt} ({model_txt}) -> {detail_txt}")
        raise typer.Exit(code=1)


@app.command()
def ask(
    project_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="目标 .eprj3 工程目录"),
    question: str = typer.Option(..., "--question", "-q", help="针对当前硬件工程的自然语言问题"),
    provider: str = typer.Option("deterministic", "--provider", "-p", help="推理引擎：deterministic 或 14 家厂商 ID"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="可选覆盖默认模型名"),
) -> None:
    """只读交互式电路顾问：查询原理图网表、走线宽度与立创物料库回答工程问题（零文件修改）。"""
    from eprj3_eco_pilot.agents.planner_agent import answer_circuit_question

    try:
        proj = load_project(project_dir)
        ans = answer_circuit_question(proj, question=question, provider=provider, model=model)
    except _CLI_HANDLED_ERRORS as exc:
        _fail_cli(exc)
    title_txt = rich_escape(
        f"硬件电路顾问 ({ans['provider_id']} / {ans['model']} · 工具调用 {len(ans.get('tool_calls_trace') or [])} 次)"
    )
    console.print(Panel(Text(str(ans.get("answer") or "")), title=title_txt))
    if ans.get("suggested_eco_instruction"):
        console.print(f"[cyan]推荐受控 ECO 指令：[/cyan]{rich_escape(str(ans['suggested_eco_instruction']))}")


if __name__ == "__main__":
    app()
