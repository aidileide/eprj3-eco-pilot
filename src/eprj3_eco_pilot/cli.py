"""eco-pilot 命令行入口：集成工程解析、影响子图、Diff 回归、格式校验与多模型清单。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, LcedaCliError
from eprj3_eco_pilot.diff import compute_eco_diff, render_eco_diff_markdown
from eprj3_eco_pilot.graph import compute_impact_subgraph
from eprj3_eco_pilot.llm_client import BUILTIN_PROVIDERS
from eprj3_eco_pilot.models import ConstraintLock
from eprj3_eco_pilot.parser import load_project

app = typer.Typer(
    name="eco-pilot",
    help="EPRJ3-ECO-Pilot：面向嘉立创 .eprj3 与 lceda-pro CLI 的 AI 硬件增量改版与回归测试工具",
    no_args_is_help=True,
)
console = Console()


@app.command()
def doctor() -> None:
    """检查本机嘉立创EDA专业版 CLI (`lceda-pro`) 与编辑器 Bridge 状态。"""
    try:
        bridge = LcedaCliBridge()
    except FileNotFoundError as exc:
        console.print(f"[red]未就绪:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(f"[green]可执行文件:[/green] {bridge.executable}")
    try:
        doc_info = bridge.doctor()
        mode_info = bridge.mode_query()
    except LcedaCliError as exc:
        console.print(f"[red]CLI 探测异常:[/red] {exc}")
        raise typer.Exit(code=1) from exc

    connected = bool(doc_info.get("connected"))
    status_tag = "[green]已连接[/green]" if connected else "[yellow]未连接（请打开客户端窗口）[/yellow]"
    console.print(
        Panel(
            f"Bridge 状态: {status_tag}\n"
            f"Endpoint: {doc_info.get('endpoint')}\n"
            f"Bridge 版本: {doc_info.get('bridgeVersion')}\n"
            f"版本匹配: {doc_info.get('versionMatch')}\n"
            f"运行模式: {mode_info.get('mode')}",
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
    proj = load_project(project_dir)
    console.print(
        Panel(
            f"工程名称: [bold]{proj.name}[/bold]\n"
            f"工程路径: {proj.root_dir}\n"
            f"原理图页: {len(proj.sch_files)} | PCB 文件: {len(proj.pcb_files)}\n"
            f"板框轮廓: {len(proj.board_outlines)} | 铜皮线段: {len(proj.pcb_tracks)} | 过孔: {len(proj.pcb_vias)}\n"
            f"网络列表 ({len(proj.nets)}): {', '.join(proj.nets) if proj.nets else '无'}",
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
        sch_table.add_row(des, val_txt, pos_txt, ang_txt, layer_txt)

    console.print(sch_table)


@app.command()
def impact(
    project_dir: Path = typer.Argument(..., help=".eprj3 工程目录路径"),
    targets: str = typer.Option(..., "--targets", "-t", help="拟修改的器件位号，多个用逗号分隔，如 R1,U1"),
    hops: int = typer.Option(1, "--hops", "-h", min=0, help="拓扑传播跳数（0=仅自身属性，1=直连信号邻居）"),
    include_power: bool = typer.Option(False, "--include-power", help="是否包含 GND/VCC 等全局供电网扩散"),
) -> None:
    """计算目标器件改版时的最小受影响拓扑子图与可冻结安全区。"""
    proj = load_project(project_dir)
    target_list = [x.strip() for x in targets.split(",") if x.strip()]
    res = compute_impact_subgraph(
        proj,
        target_designators=target_list,
        hops=hops,
        ignore_power_nets=not include_power,
    )

    console.print(
        Panel(
            f"目标改版器件: [bold cyan]{', '.join(res.target_designators)}[/bold cyan] (hops={res.hops})\n"
            f"已隔离全局电源/地网: {', '.join(res.ignored_global_nets) if res.ignored_global_nets else '无'}\n"
            f"受影响器件 ({len(res.affected_designators)}): [yellow]{', '.join(res.affected_designators)}[/yellow]\n"
            f"受影响信号网: {', '.join(res.affected_signal_nets) if res.affected_signal_nets else '无'}\n"
            f"外部边界信号网: {', '.join(res.boundary_nets) if res.boundary_nets else '无'}\n"
            f"可冻结未受影响器件 ({len(res.untouched_designators)}): [green]{', '.join(res.untouched_designators) if res.untouched_designators else '无'}[/green]",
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
    before_proj = load_project(before_dir)
    after_proj = load_project(after_dir)
    locked_list = [x.strip() for x in lock.split(",") if x.strip()] if lock else []
    constraint = ConstraintLock(
        lock_board_outline=not no_outline_lock,
        locked_designators=locked_list,
    )
    report = compute_eco_diff(before_proj, after_proj, lock=constraint)
    md = render_eco_diff_markdown(report)
    console.print(md)

    if out is not None:
        out.write_text(md, encoding="utf-8")
        console.print(f"[green]ECO Diff 报告已保存至:[/green] {out.resolve()}")

    if not report.passed_regression:
        raise typer.Exit(code=1)


@app.command()
def validate(
    project_dir: Path = typer.Argument(..., help="待校验的 .eprj3 工程目录"),
    lenient: bool = typer.Option(False, "--lenient", help="启用宽容模式以兼容旧版本客户端字段"),
) -> None:
    """调用官方 `lceda-pro format validate` 对工程内全部容器文件执行格式检查。"""
    bridge = LcedaCliBridge()
    summary = bridge.validate_project_files(project_dir, lenient=lenient)

    table = Table(title=f"lceda-pro format validate 结果（lenient={lenient}）")
    table.add_column("文件", style="cyan")
    table.add_column("结果")
    table.add_column("Error")
    table.add_column("Warning")
    table.add_column("Info")

    for r in summary.results:
        badge = "[green]PASS[/green]" if r.passed else "[red]FAIL[/red]"
        table.add_row(
            r.file_path.name,
            badge,
            str(r.error_count),
            str(r.warning_count),
            str(r.info_count),
        )
    console.print(table)

    for r in summary.results:
        for prob in r.problems[:5]:
            if prob.get("severity") == "error":
                console.print(
                    f"[red][{r.file_path.name}:{prob.get('fileLine')}] {prob.get('code')}:[/red] {prob.get('message')}"
                )

    if not summary.all_passed:
        raise typer.Exit(code=1)


@app.command()
def providers() -> None:
    """列出内置支持的 12 家主流大模型厂商及当前环境凭据状态。"""
    table = Table(title="EPRJ3-ECO-Pilot 内置多模型适配清单（12 家）")
    table.add_column("ID", style="cyan")
    table.add_column("厂商")
    table.add_column("默认模型")
    table.add_column("环境变量")
    table.add_column("当前状态")

    for spec in BUILTIN_PROVIDERS:
        if not spec.requires_api_key:
            status = "[green]本地端点（免密钥）[/green]"
        elif os.environ.get(spec.env_key, "").strip():
            status = "[green]已配置[/green]"
        else:
            status = "[dim]未设置[/dim]"
        table.add_row(spec.id, spec.vendor, spec.default_model, spec.env_key, status)

    console.print(table)


if __name__ == "__main__":
    app()
