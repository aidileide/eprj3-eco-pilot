"""嘉立创 SMT 投产交付包生成模块（BOM CSV、贴片坐标 CPL CSV 与离线 HTML 签核报告）。"""

from __future__ import annotations

import csv
import html
import io
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from eprj3_eco_pilot.graph import _normalize_jlcpcb_class, audit_bom_and_supply_chain
from eprj3_eco_pilot.models import ProjectModel
from eprj3_eco_pilot.pcb_dfm import PcbDfmSummary, extract_board_bounds, run_pcb_dfm_audit
from eprj3_eco_pilot.signoff import SignoffReport, run_hardware_signoff

_HEX_UUID_RE = re.compile(r"^[0-9a-f]{16,32}$", re.I)
_DES_SPLIT_RE = re.compile(r"^([A-Za-z_]+)(\d+)(.*)$")


def _natural_designator_key(des: str) -> tuple[str, int, str]:
    """将元器件位号拆解为 (前缀, 整数序号, 尾部) 以便按 R1, R2, R10 顺序排序。"""
    m = _DES_SPLIT_RE.match(des.strip())
    if m:
        return (m.group(1).upper(), int(m.group(2)), m.group(3))
    return (des.strip().upper(), 0, "")


def _clean_footprint(raw_sch_fp: str | None, raw_pcb_fp: str | None) -> str:
    """优先选取非 UUID 的可读封装名称。"""
    for cand in (raw_sch_fp, raw_pcb_fp):
        txt = (cand or "").strip()
        if txt and not _HEX_UUID_RE.match(txt):
            return txt
    return (raw_sch_fp or raw_pcb_fp or "").strip()


def generate_jlcpcb_bom_csv(project: ProjectModel) -> str:
    """生成可直接上传嘉立创 SMT 下单系统的 UTF-8-SIG 标准 BOM CSV。"""
    pcb_by_des = {c.designator: c for c in project.pcb_components if c.designator}

    seen_des: set[str] = set()
    grouped: dict[tuple[str, str, str, str, str], list[str]] = {}
    for comp in project.sch_components:
        if comp.is_power_or_port or not comp.designator:
            continue
        des = comp.designator.strip()
        if des in seen_des:
            continue
        seen_des.add(des)

        mfr_part = (comp.manufacturer_part or comp.name or "").strip()
        comment = (comp.value or mfr_part or "-").strip()
        pcb_c = pcb_by_des.get(des)
        footprint = _clean_footprint(comp.footprint_name, pcb_c.footprint if pcb_c else None)
        lcsc = (comp.lcsc_part or "").strip()
        cls_label = _normalize_jlcpcb_class(comp.jlcpcb_part_class)
        key = (comment, footprint, lcsc, cls_label, mfr_part)
        grouped.setdefault(key, []).append(des)

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Comment", "Designator", "Footprint", "LCSC Part #", "JLCPCB Class", "Quantity", "Manufacturer Part"])

    sorted_groups = sorted(
        grouped.items(),
        key=lambda item: (
            0 if item[0][3] == "Extended Part" else 1,
            _natural_designator_key(min(item[1], key=_natural_designator_key)),
            item[0][2],
        ),
    )
    for (comment, footprint, lcsc, cls_label, mfr_part), refs in sorted_groups:
        sorted_refs = sorted(refs, key=_natural_designator_key)
        writer.writerow([comment, ",".join(sorted_refs), footprint, lcsc, cls_label, len(sorted_refs), mfr_part])

    return buf.getvalue()


def generate_jlcpcb_cpl_csv(project: ProjectModel) -> str:
    """生成以板框左下角为基准原点、毫米为单位的嘉立创标准贴片坐标（CPL）CSV。"""
    bounds = extract_board_bounds(project)
    x0 = float(bounds["x_min"])
    y0 = float(bounds["y_min"])

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])

    seen_des: set[str] = set()
    comps = sorted(
        (c for c in project.pcb_components if c.designator),
        key=lambda c: _natural_designator_key(c.designator),
    )
    for comp in comps:
        des = comp.designator.strip()
        if not des or _HEX_UUID_RE.match(des) or des in seen_des:
            continue
        seen_des.add(des)
        mid_x_mm = (comp.x - x0) * 0.0254
        mid_y_mm = (comp.y - y0) * 0.0254
        layer = "Bottom" if int(comp.layer_id) == 2 else "Top"
        rot = comp.angle % 360.0
        if abs(rot - 360.0) < 0.05 or abs(rot) < 0.05:
            rot_str = "0"
        elif abs(rot - round(rot)) < 0.05:
            rot_str = str(int(round(rot)))
        else:
            rot_str = f"{rot:.1f}"
        writer.writerow([des, f"{mid_x_mm:.2f}mm", f"{mid_y_mm:.2f}mm", layer, rot_str])

    return buf.getvalue()


def _sev_badge(sev: str) -> str:
    cls_map = {
        "CRITICAL": "sev-crit",
        "HIGH": "sev-high",
        "MEDIUM": "sev-med",
        "PASS": "sev-pass",
    }
    return f'<span class="badge {cls_map.get(sev, "sev-med")}">{html.escape(sev)}</span>'


def generate_signoff_html_report(
    project: ProjectModel,
    signoff: SignoffReport | None = None,
    dfm: PcbDfmSummary | None = None,
    eco_result: dict[str, Any] | None = None,
    ai_review: dict[str, Any] | None = None,
) -> str:
    """生成零外部 CDN 依赖、可直接归档或浏览器打印 PDF 的单文件签核与 ECO 变更报告。"""
    so = signoff or run_hardware_signoff(project)
    dfm_rep = dfm or run_pcb_dfm_audit(project)
    bom = audit_bom_and_supply_chain(project)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    signoff_rows = "\n".join(
        f"<tr><td><code>{html.escape(f.rule_id)}</code></td><td>{_sev_badge(f.severity)}</td>"
        f"<td>{html.escape(f.title)}</td><td>{html.escape(', '.join(f.designators[:10]) or '-')}</td>"
        f"<td>{html.escape(f.detail)}</td></tr>"
        for f in so.findings
    )
    dfm_rows = "\n".join(
        f"<tr><td><code>{html.escape(f.rule_id)}</code></td><td>{_sev_badge(f.severity)}</td>"
        f"<td>{html.escape(f.title)}</td><td>{html.escape(', '.join(f.designators[:10] or f.nets[:8]) or '-')}</td>"
        f"<td>{html.escape(f.detail)}</td></tr>"
        for f in dfm_rep.findings
    )

    if so.cost_optimizations:
        cost_rows = "\n".join(
            f"<tr><td><code>{html.escape(c.old_lcsc)}</code></td><td><code>{html.escape(c.new_lcsc)}</code></td>"
            f"<td>{html.escape(c.new_manufacturer_part)}</td><td>{html.escape(c.value)} / {html.escape(c.footprint)}</td>"
            f"<td>{html.escape(', '.join(c.designators))}</td><td><strong>¥{c.estimated_savings_rmb:.0f}</strong></td></tr>"
            for c in so.cost_optimizations
        )
        cost_section = (
            "<table><thead><tr><th>原扩展料号</th><th>推荐基础库</th><th>厂家型号</th><th>规格封装</th><th>涉及位号</th><th>可省换料费</th></tr></thead>"
            f"<tbody>{cost_rows}</tbody></table>"
        )
    else:
        cost_section = '<p class="muted">无待平替阻容扩展料号，或均已采用立创基础库。</p>'

    bom_rows = "\n".join(
        f"<tr><td>{html.escape(g.lcsc_part or '-')}</td><td>{html.escape(g.manufacturer_part or '-')}</td>"
        f"<td>{html.escape(g.value or '-')}</td><td>{html.escape(g.footprint_name or '-')}</td>"
        f"<td>{html.escape(g.jlcpcb_part_class)}</td><td>{g.quantity}</td>"
        f"<td>{html.escape(', '.join(g.designators[:12]) + ('...' if len(g.designators) > 12 else ''))}</td></tr>"
        for g in bom.groups
    )

    eco_html = ""
    if isinstance(eco_result, dict):
        plan_obj = eco_result.get("plan") or {}
        diff_obj = eco_result.get("eco_diff") or {}
        mods = diff_obj.get("modified_components") or []
        widens = diff_obj.get("widened_net_tracks") or []
        reasoning = str(plan_obj.get("reasoning_summary") or plan_obj.get("summary") or "")
        mod_rows = "".join(
            f"<tr><td><code>{html.escape(str(m.get('designator', '')))}</code></td>"
            f"<td>{html.escape('; '.join(f'{k}: {v[0]} → {v[1]}' for k, v in (m.get('changes') or {}).items()))}</td></tr>"
            for m in mods
        )
        widen_rows = "".join(
            f"<tr><td><code>{html.escape(str(w.get('net_name', '')))}</code></td>"
            f"<td>加粗 {int(w.get('segments_widened', 0))} 段铜皮：{w.get('min_width_before_mil')} → {w.get('min_width_after_mil')} mil</td></tr>"
            for w in widens
        )
        eco_html = (
            f"<h2>零、AI 工程变更单 (ECO Diff) · 引擎 <code>{html.escape(str(plan_obj.get('model') or eco_result.get('provider') or 'rule-engine'))}</code></h2>"
            + (f"<p>{html.escape(reasoning)}</p>" if reasoning else "")
            + (
                f"<table><thead><tr><th style='width:140px'>变更对象</th><th>变更明细</th></tr></thead><tbody>{mod_rows}{widen_rows}</tbody></table>"
                if (mod_rows or widen_rows)
                else '<p class="muted">本次运行未产生属性或铜皮变更。</p>'
            )
        )

    eff_rev = ai_review or (eco_result.get("ai_review") if isinstance(eco_result, dict) else None)
    ai_rev_html = ""
    if isinstance(eff_rev, dict) and (eff_rev.get("summary") or eff_rev.get("semantic_findings")):
        sf_rows = "".join(
            f"<tr><td><code>{html.escape(str(sf.get('severity', 'INFO')))}</code></td>"
            f"<td>{html.escape(str(sf.get('title', '')))}</td>"
            f"<td>{html.escape(str(sf.get('detail', '')))}</td>"
            f"<td>{html.escape(str(sf.get('suggestion', '-')))}</td></tr>"
            for sf in (eff_rev.get("semantic_findings") or [])
        )
        ai_rev_html = (
            f"<h2>附、方向 9 AI 深度电路语义评审（<code>{html.escape(str(eff_rev.get('model', 'LLM')))}</code>）</h2>"
            f"<p>{html.escape(str(eff_rev.get('summary', '')))}</p>"
            + (
                f"<table><thead><tr><th style='width:80px'>级别</th><th style='width:200px'>审查点</th><th>分析说明</th><th>改进建议</th></tr></thead><tbody>{sf_rows}</tbody></table>"
                if sf_rows
                else ""
            )
        )

    free_tag = "符合 100×100 mm 免费打样" if dfm_rep.free_prototype_eligible else "超出免费打样尺寸"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>EPRJ3-ECO-Pilot 投产签核报告 · {html.escape(project.name)}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; padding: 28px 36px; background: #f8fafc; color: #0f172a; font-family: "PingFang SC", "Microsoft YaHei", system-ui, sans-serif; font-size: 13px; line-height: 1.5; }}
    .wrap {{ max-width: 1080px; margin: 0 auto; background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 28px 32px; }}
    header {{ display: flex; justify-content: space-between; align-items: flex-end; border-bottom: 1px solid #e2e8f0; padding-bottom: 14px; margin-bottom: 20px; }}
    h1 {{ margin: 0; font-size: 20px; }}
    h2 {{ margin: 24px 0 10px; font-size: 15px; border-left: 3px solid #2563eb; padding-left: 9px; }}
    .meta {{ color: #64748b; font-size: 12px; text-align: right; }}
    .kpis {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }}
    .kpi {{ border: 1px solid #e2e8f0; border-radius: 6px; padding: 10px 12px; background: #f8fafc; }}
    .kpi-label {{ color: #64748b; font-size: 11.5px; }}
    .kpi-val {{ font-size: 18px; font-weight: 700; margin-top: 2px; }}
    table {{ width: 100%; border-collapse: collapse; margin-top: 8px; font-size: 12.5px; }}
    th, td {{ border: 1px solid #e2e8f0; padding: 7px 9px; text-align: left; vertical-align: top; }}
    th {{ background: #f1f5f9; font-weight: 600; }}
    code {{ font-family: Consolas, monospace; font-size: 12px; background: #f1f5f9; padding: 1px 4px; border-radius: 3px; }}
    .badge {{ display: inline-block; padding: 1px 6px; border-radius: 4px; font-size: 11px; font-weight: 600; }}
    .sev-crit {{ background: #fef2f2; color: #dc2626; border: 1px solid #fecaca; }}
    .sev-high {{ background: #fffbeb; color: #b45309; border: 1px solid #fde68a; }}
    .sev-med {{ background: #eff6ff; color: #1d4ed8; border: 1px solid #bfdbfe; }}
    .sev-pass {{ background: #ecfdf5; color: #047857; border: 1px solid #a7f3d0; }}
    .muted {{ color: #64748b; }}
    @media print {{ body {{ background: #fff; padding: 0; }} .wrap {{ border: none; padding: 10px; }} }}
  </style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>投产前电路排雷与嘉立创 DFM 签核报告</h1>
      <div class="muted">工程名称：<strong>{html.escape(project.name)}</strong> · {dfm_rep.layers_count} 层板 · {dfm_rep.board_width_mm:.2f} × {dfm_rep.board_height_mm:.2f} mm（{free_tag}）</div>
    </div>
    <div class="meta">生成时间：{html.escape(now_str)}<br/>EPRJ3-ECO-Pilot v2.6.0</div>
  </header>

  <div class="kpis">
    <div class="kpi"><div class="kpi-label">电路逻辑健康分</div><div class="kpi-val">{so.health_score}/100</div></div>
    <div class="kpi"><div class="kpi-label">PCB DFM 工艺分</div><div class="kpi-val">{dfm_rep.dfm_score}/100</div></div>
    <div class="kpi"><div class="kpi-label">SMT 扩展换料费 / 可省</div><div class="kpi-val">¥{bom.estimated_extended_fee_rmb:.0f} / 省 ¥{so.total_potential_savings_rmb:.0f}</div></div>
    <div class="kpi"><div class="kpi-label">器件与布线规模</div><div class="kpi-val">{bom.total_parts} 颗 / {len(project.pcb_tracks)} 线</div></div>
  </div>

  {eco_html}
  {ai_rev_html}

  <h2>一、10 项投产前电路逻辑排雷与供应链体检</h2>
  <table>
    <thead><tr><th style="width:92px">规则</th><th style="width:82px">级别</th><th style="width:190px">体检项</th><th style="width:140px">涉及位号</th><th>详情说明</th></tr></thead>
    <tbody>{signoff_rows}</tbody>
  </table>

  <h2>二、5 项嘉立创 PCB 物理工艺（DFM）体检</h2>
  <p class="muted">最小线宽：{dfm_rep.min_track_mil or '-'} mil ｜ 最小过孔：{dfm_rep.min_via_drill_mil or '-'} mil ｜ 最小孔环：{dfm_rep.min_annular_ring_mil or '-'} mil ｜ 最小电源线宽：{dfm_rep.min_power_track_mil or '-'} mil</p>
  <table>
    <thead><tr><th style="width:92px">规则</th><th style="width:82px">级别</th><th style="width:190px">工艺项</th><th style="width:140px">涉事对象</th><th>详情说明</th></tr></thead>
    <tbody>{dfm_rows}</tbody>
  </table>

  <h2>三、立创 SMT 基础库无损降本替换清单</h2>
  {cost_section}

  <h2>四、工程合并 BOM 清单（共 {bom.total_parts} 颗 / {bom.unique_parts} 种唯一物料）</h2>
  <table>
    <thead><tr><th>立创料号</th><th>厂家型号</th><th>规格值</th><th>封装</th><th>库别</th><th>数量</th><th>位号</th></tr></thead>
    <tbody>{bom_rows}</tbody>
  </table>
</div>
</body>
</html>
"""


def export_production_pack(project: ProjectModel, out_dir: Path) -> dict[str, Path]:
    """一键写出嘉立创投产交付包（BOM CSV、CPL CSV、单文件 HTML 与 JSON 汇总）。"""
    out = out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)

    signoff = run_hardware_signoff(project)
    dfm = run_pcb_dfm_audit(project)
    bom = audit_bom_and_supply_chain(project)

    bom_path = out / "jlcpcb_bom.csv"
    cpl_path = out / "jlcpcb_cpl.csv"
    html_path = out / "signoff_report.html"
    json_path = out / "signoff_summary.json"

    bom_path.write_text(generate_jlcpcb_bom_csv(project), encoding="utf-8")
    cpl_path.write_text(generate_jlcpcb_cpl_csv(project), encoding="utf-8")
    html_path.write_text(generate_signoff_html_report(project, signoff=signoff, dfm=dfm), encoding="utf-8")

    summary_payload: dict[str, Any] = {
        "project_name": project.name,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "signoff": signoff.model_dump(mode="json"),
        "dfm": dfm.model_dump(mode="json"),
        "bom": bom.model_dump(mode="json"),
    }
    json_path.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "bom_csv": bom_path,
        "cpl_csv": cpl_path,
        "report_html": html_path,
        "summary_json": json_path,
    }
