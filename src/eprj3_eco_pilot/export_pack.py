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

from eprj3_eco_pilot.graph import DEFAULT_SETUP_FEE_RMB, _normalize_jlcpcb_class, audit_bom_and_supply_chain, setup_quote
from eprj3_eco_pilot.models import ProjectModel
from eprj3_eco_pilot.pcb_dfm import PcbDfmSummary, extract_board_bounds, run_pcb_dfm_audit
from eprj3_eco_pilot.signoff import SignoffReport, run_hardware_signoff

_HEX_UUID_RE = re.compile(r"^[0-9a-f]{16,32}$", re.I)
_DES_SPLIT_RE = re.compile(r"^([A-Za-z_]+)(\d+)(.*)$")
_CSV_DANGEROUS_SIGN_EXPR_RE = re.compile(r"^[+-]\s*(?:[A-Za-z_][A-Za-z0-9_.]*\s*\(|\d+(?:\.\d+)?\s*[+\-*/])")


def _sanitize_csv_cell(raw: Any) -> str:
    """防御 Excel/表格软件 CSV 公式注入（对 =/@/Tab/CR 及危险算式前缀加单引号，保留 - 与 +5V 等正常硬件值）。"""
    txt = str(raw) if raw is not None else ""
    if not txt:
        return ""
    if txt[0] in ("=", "@", "\t", "\r") or _CSV_DANGEROUS_SIGN_EXPR_RE.match(txt):
        return "'" + txt
    return txt


def _safe_int(raw: Any, default: int = 0) -> int:
    """将任意 JSON 字段安全转为整数，避免 None 或非数字字符串触发 TypeError/ValueError。"""
    if raw is None or isinstance(raw, bool):
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _format_component_changes(raw_changes: Any) -> str:
    """稳健格式化器件属性变更明细，兼容标准二元列表、{old,new} 字典与畸形标量（防止单字符串被按字符切片）。"""
    if isinstance(raw_changes, dict):
        parts: list[str] = []
        for k, v in raw_changes.items():
            if isinstance(v, (list, tuple)) and len(v) >= 2:
                parts.append(f"{k}: {v[0]} → {v[1]}")
            elif isinstance(v, dict) and any(key in v for key in ("old", "new", "before", "after")):
                old_v = v.get("old", v.get("before", "-"))
                new_v = v.get("new", v.get("after", "-"))
                parts.append(f"{k}: {old_v} → {new_v}")
            elif isinstance(v, (list, tuple)) and len(v) == 1:
                parts.append(f"{k}: {v[0]}")
            else:
                parts.append(f"{k}: {'-' if v is None else v}")
        return "; ".join(parts)
    if raw_changes is None:
        return ""
    return str(raw_changes)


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


def _unfitted_refs(project: ProjectModel) -> set[str]:
    """一个位号可能有多条原理图单元。仅在全部单元明确不装配时剔除。"""
    flags: dict[str, set[bool]] = {}
    for part in project.sch_components:
        if part.designator and not part.is_power_or_port:
            key = part.designator.strip().casefold()
            if key:
                flags.setdefault(key, set()).add(part.not_fitted)
    return {key for key, states in flags.items() if states == {True}}


def generate_jlcpcb_bom_csv(project: ProjectModel) -> str:
    """生成可直接上传嘉立创 SMT 下单系统的 UTF-8-SIG 标准 BOM CSV。"""
    pcb_by_des = {c.designator: c for c in project.pcb_components if c.designator}

    omitted = _unfitted_refs(project)
    seen_des: set[str] = set()
    grouped: dict[tuple[str, str, str, str, str], list[str]] = {}
    for comp in project.sch_components:
        if comp.is_power_or_port or not comp.designator:
            continue
        des = comp.designator.strip()
        if not des or comp.not_fitted or des.casefold() in omitted or des in seen_des:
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
        writer.writerow(
            [
                _sanitize_csv_cell(comment),
                _sanitize_csv_cell(",".join(sorted_refs)),
                _sanitize_csv_cell(footprint),
                _sanitize_csv_cell(lcsc),
                _sanitize_csv_cell(cls_label),
                len(sorted_refs),
                _sanitize_csv_cell(mfr_part),
            ]
        )

    return buf.getvalue()


def material_review(project: ProjectModel) -> dict[str, list[str]]:
    """按实际导出的 BOM 分组逐位号检查。缺料号不代表器件不可采购。"""
    rows = csv.reader(io.StringIO(generate_jlcpcb_bom_csv(project)))
    next(rows)
    missing, packages = [], []
    for _, refs, footprint, code, *_ in rows:
        if not code.strip():
            missing.extend(refs.split(","))
        if not footprint.strip() or _HEX_UUID_RE.fullmatch(footprint):
            packages.extend(refs.split(","))
    return {"missing_codes": missing, "unknown_packages": packages}


def _material_warning(project: ProjectModel) -> str:
    review = material_review(project)
    lines = []
    omitted = _unfitted_refs(project)
    if omitted:
        refs = sorted({c.designator.strip() for c in project.sch_components
                       if c.designator and c.designator.strip().casefold() in omitted}, key=_natural_designator_key)
        lines.append("不装配，已从 BOM 和 CPL 排除　" + "、".join(html.escape(x) for x in refs))
    for key, title in (("missing_codes", "缺少立创料号"), ("unknown_packages", "封装名缺失或只有内部编号")):
        refs = review[key]
        if refs:
            sample = "、".join(html.escape(x) for x in refs[:18])
            lines.append(f"{title}（{len(refs)} 个位号）　{sample}" + (" …" if len(refs) > 18 else ""))
    if not lines:
        return ""
    return ('<section style="border-left:4px solid #bb7100;padding:12px;background:#fff6df">'
            '<strong>下单前需核对物料</strong><br>' + "<br>".join(lines) + "</section>")


def generate_jlcpcb_cpl_csv(project: ProjectModel) -> str:
    """生成以板框左下角为基准原点、毫米为单位的嘉立创标准贴片坐标（CPL）CSV。"""
    bounds = extract_board_bounds(project)
    x0 = float(bounds["x_min"])
    y0 = float(bounds["y_min"])

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])

    omitted = _unfitted_refs(project)
    seen_des: set[str] = set()
    comps = sorted(
        (c for c in project.pcb_components if c.designator),
        key=lambda c: _natural_designator_key(c.designator),
    )
    for comp in comps:
        des = comp.designator.strip()
        if not des or des.casefold() in omitted or _HEX_UUID_RE.match(des) or des in seen_des:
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
        writer.writerow([_sanitize_csv_cell(des), f"{mid_x_mm:.2f}mm", f"{mid_y_mm:.2f}mm", layer, rot_str])

    return buf.getvalue()


def _sev_badge(sev: str) -> str:
    cls_map = {
        "CRITICAL": "sev-crit",
        "HIGH": "sev-high",
        "MEDIUM": "sev-med",
        "PASS": "sev-pass",
    }
    label = "待确认" if sev == "REVIEW" else sev
    return f'<span class="badge {cls_map.get(sev, "sev-med")}">{html.escape(label)}</span>'


def generate_signoff_html_report(
    project: ProjectModel,
    signoff: SignoffReport | None = None,
    dfm: PcbDfmSummary | None = None,
    eco_result: dict[str, Any] | None = None,
    ai_review: dict[str, Any] | None = None,
    *,
    unit_fen: int = int(DEFAULT_SETUP_FEE_RMB * 100),
    free: int = 0,
) -> str:
    """生成零外部 CDN 依赖、可直接归档或浏览器打印 PDF 的单文件签核与 ECO 变更报告。"""
    so = signoff or run_hardware_signoff(project)
    dfm_rep = dfm or run_pcb_dfm_audit(project)
    bom = audit_bom_and_supply_chain(project)
    quote = setup_quote(bom.unique_extended_parts, len(so.cost_optimizations), unit_fen, free)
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
            f"<td>{html.escape(', '.join(c.designators))}</td><td><strong>¥{unit_fen / 100:.2f}</strong></td></tr>"
            for c in so.cost_optimizations
        )
        cost_section = (
            "<table><thead><tr><th>原扩展料号</th><th>推荐基础库</th><th>厂家型号</th><th>规格封装</th><th>涉及位号</th><th>每组单价（免收前）</th></tr></thead>"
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
        scope = eco_result.get("verification")
        scope = scope if isinstance(scope, dict) else {}
        scope_title = str(scope.get("title") or "未记录实机验证范围")
        scope_detail = str(scope.get("detail") or "请另行核对双端 DRC 和原理图、PCB 的同步状态。")
        raw_plan = eco_result.get("plan")
        plan_obj = raw_plan if isinstance(raw_plan, dict) else {}
        raw_diff = eco_result.get("eco_diff")
        diff_obj = raw_diff if isinstance(raw_diff, dict) else {}
        raw_mods = diff_obj.get("modified_components")
        mods = [m for m in raw_mods if isinstance(m, dict)] if isinstance(raw_mods, list) else []
        raw_widens = diff_obj.get("widened_net_tracks")
        widens = [w for w in raw_widens if isinstance(w, dict)] if isinstance(raw_widens, list) else []
        reasoning = str(plan_obj.get("reasoning_summary") or plan_obj.get("summary") or "")
        mod_rows = "".join(
            f"<tr><td><code>{html.escape(str(m.get('designator', '')))}</code></td>"
            f"<td>{html.escape(_format_component_changes(m.get('changes')))}</td></tr>"
            for m in mods
        )
        widen_rows = "".join(
            f"<tr><td><code>{html.escape(str(w.get('net_name', '')))}</code></td>"
            f"<td>加粗 {_safe_int(w.get('segments_widened'), 0)} 段铜皮："
            f"{html.escape(str(w.get('min_width_before_mil', '-')))} → "
            f"{html.escape(str(w.get('min_width_after_mil', '-')))} mil</td></tr>"
            for w in widens
        )
        eco_html = (
            f"<h2>零、AI 工程变更单 (ECO Diff) · 引擎 <code>{html.escape(str(plan_obj.get('model') or eco_result.get('provider') or 'rule-engine'))}</code></h2>"
            + f"<p><b>{html.escape(scope_title)}</b>　{html.escape(scope_detail)}</p>"
            + (f"<p>{html.escape(reasoning)}</p>" if reasoning else "")
            + (
                f"<table><thead><tr><th style='width:140px'>变更对象</th><th>变更明细</th></tr></thead><tbody>{mod_rows}{widen_rows}</tbody></table>"
                if (mod_rows or widen_rows)
                else '<p class="muted">本次运行未产生属性或铜皮变更。</p>'
            )
        )

    eff_rev = ai_review if isinstance(ai_review, dict) else (
        eco_result.get("ai_review")
        if isinstance(eco_result, dict) and isinstance(eco_result.get("ai_review"), dict)
        else None
    )
    ai_rev_html = ""
    if isinstance(eff_rev, dict) and (eff_rev.get("summary") or eff_rev.get("semantic_findings")):
        raw_sfs = eff_rev.get("semantic_findings")
        sf_items = raw_sfs if isinstance(raw_sfs, list) else ([raw_sfs] if isinstance(raw_sfs, dict) else [])
        sf_rows_list: list[str] = []
        for sf in sf_items:
            if isinstance(sf, dict):
                sf_rows_list.append(
                    f"<tr><td><code>{html.escape(str(sf.get('severity', 'INFO')))}</code></td>"
                    f"<td>{html.escape(str(sf.get('title', '')))}</td>"
                    f"<td>{html.escape(str(sf.get('detail', '')))}</td>"
                    f"<td>{html.escape(str(sf.get('suggestion', '-')))}</td></tr>"
                )
            elif sf is not None and str(sf).strip():
                sf_rows_list.append(
                    f"<tr><td><code>INFO</code></td><td>语义提示</td>"
                    f"<td>{html.escape(str(sf))}</td><td>-</td></tr>"
                )
        sf_rows = "".join(sf_rows_list)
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
    <div class="meta">生成时间：{html.escape(now_str)}<br/>EPRJ3-ECO-Pilot v2.7.0</div>
  </header>

  {_material_warning(project)}
  <div class="kpis">
    <div class="kpi"><div class="kpi-label">电路逻辑健康分</div><div class="kpi-val">{so.health_score}/100</div></div>
    <div class="kpi"><div class="kpi-label">PCB DFM 工艺分</div><div class="kpi-val">{dfm_rep.dfm_score}/100</div></div>
    <div class="kpi"><div class="kpi-label">换料费试算 / 可省</div><div class="kpi-val">¥{quote['before_fen']/100:.2f} / ¥{quote['savings_fen']/100:.2f}</div></div>
    <div class="kpi"><div class="kpi-label">器件与布线规模</div><div class="kpi-val">{bom.total_parts} 颗 / {len(project.pcb_tracks)} 线</div></div>
  </div>

  <p>换料费试算 · 当前版本 {quote['groups']} 组扩展料，可替换 {quote['replacements']} 组。
    按每组 ¥{unit_fen/100:.2f}、免收 {free} 组计算，替换后预计 ¥{quote['after_fen']/100:.2f}。
    仅为试算，规则检查与历史执行记录采用默认费率。以实际订单为准。</p>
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


def _load_explicit_json_dict(path: Path, label: str) -> dict[str, Any]:
    """加载显式指定的 JSON 对象路径；文件不存在或损坏时直接报错，不再静默忽略。"""
    resolved = path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"指定的 {label} 文件不存在: {resolved}")
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"指定的 {label} 非合法 JSON: {resolved} ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"指定的 {label} 必须为 JSON 对象: {resolved}")
    return data


def _eco_belongs_to_project(
    data: dict[str, Any],
    project: ProjectModel,
    candidate_path: Path,
    *,
    require_positive_match: bool = False,
) -> bool:
    """校验自动探测到的 eco_run_result.json 是否归属于当前工程，杜绝公用输出/父目录跨板污染。"""
    proj_root = project.root_dir.resolve()
    proj_name_low = project.name.strip().lower()
    positive_match = False

    work_dir_raw = data.get("work_project_dir")
    if isinstance(work_dir_raw, str) and work_dir_raw.strip():
        try:
            cand_work = Path(work_dir_raw).resolve()
        except OSError:
            return False
        if cand_work != proj_root:
            return False
        positive_match = True

    eco_diff = data.get("eco_diff")
    if isinstance(eco_diff, dict):
        for key in ("after_name", "before_name"):
            nm = eco_diff.get(key)
            if isinstance(nm, str) and nm.strip():
                if nm.strip().lower() != proj_name_low:
                    return False
                positive_match = True

    for blk_key in ("signoff_after", "signoff_before", "dfm_after", "dfm_before"):
        blk = data.get(blk_key)
        if isinstance(blk, dict):
            nm = blk.get("project_name")
            if isinstance(nm, str) and nm.strip():
                if nm.strip().lower() != proj_name_low:
                    return False
                positive_match = True

    if require_positive_match and not positive_match:
        return False

    # 无元数据标识时（例如精简 eco_run_result.json），若包含改动的器件位号，需与当前工程存在交集
    if not positive_match and isinstance(eco_diff, dict):
        mods = eco_diff.get("modified_components")
        if isinstance(mods, list) and mods:
            mod_des = {
                str(m.get("designator") or "").strip().upper()
                for m in mods
                if isinstance(m, dict) and str(m.get("designator") or "").strip()
            }
            proj_des = {
                (c.designator or "").strip().upper()
                for c in (*project.sch_components, *project.pcb_components)
                if getattr(c, "designator", None)
            }
            if mod_des and proj_des and not (mod_des & proj_des):
                return False

    _ = candidate_path
    return True


def _ai_review_belongs_to_project(
    data: dict[str, Any],
    project: ProjectModel,
    *,
    require_positive_match: bool = False,
) -> bool:
    """校验自动探测到的 ai_review.json 是否归属于当前工程。"""
    proj_name_low = project.name.strip().lower()
    nm = data.get("project_name")
    if isinstance(nm, str) and nm.strip():
        return nm.strip().lower() == proj_name_low
    return not require_positive_match


def _auto_load_matched_json(
    candidates: list[tuple[Path, bool]],
    matcher: Any,
) -> dict[str, Any] | None:
    """按候选优先级顺序探测首个可读且通过归属校验的 JSON 对象文件。"""
    seen: set[Path] = set()
    for p, require_positive in candidates:
        try:
            rp = p.resolve()
        except OSError:
            continue
        if rp in seen:
            continue
        seen.add(rp)
        try:
            if rp.is_file():
                data = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(data, dict) and matcher(data, rp, require_positive):
                    return data
        except Exception:
            continue
    return None


def export_production_pack(
    project: ProjectModel,
    out_dir: Path,
    eco_result: dict[str, Any] | None = None,
    ai_review: dict[str, Any] | None = None,
    eco_result_path: Path | None = None,
) -> dict[str, Path]:
    """一键写出嘉立创投产交付包（BOM CSV、CPL CSV、单文件 HTML 与 JSON 汇总）。

    若显式传入 `eco_result_path` 则严格校验文件存在与 JSON 合法性；若未显式传入则按工程目录、
    父级/`out/` 顺序自动探测且校验归属板卡，防止跨板报告污染。
    """
    out = out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    proj_root = project.root_dir.resolve()
    own_dirs = {proj_root, proj_root.parent, proj_root.parent / "out"}

    resolved_eco = eco_result
    if resolved_eco is None:
        if eco_result_path is not None:
            resolved_eco = _load_explicit_json_dict(eco_result_path, "eco_result_path")
        else:
            eco_candidates: list[tuple[Path, bool]] = [
                (proj_root / "eco_run_result.json", False),
                (proj_root.parent / "eco_run_result.json", False),
                (proj_root.parent / "out" / "eco_run_result.json", False),
                (out / "eco_run_result.json", out not in own_dirs),
            ]
            resolved_eco = _auto_load_matched_json(
                eco_candidates,
                lambda d, cp, req_pos: _eco_belongs_to_project(
                    d, project, cp, require_positive_match=req_pos
                ),
            )

    resolved_ai_review = ai_review
    if resolved_ai_review is None and isinstance(resolved_eco, dict):
        maybe_rev = resolved_eco.get("ai_review")
        if isinstance(maybe_rev, dict):
            resolved_ai_review = maybe_rev
    if resolved_ai_review is None:
        ai_candidates: list[tuple[Path, bool]] = [
            (proj_root / "ai_review.json", False),
            (proj_root.parent / "ai_review.json", False),
            (out / "ai_review.json", out not in own_dirs),
        ]
        resolved_ai_review = _auto_load_matched_json(
            ai_candidates,
            lambda d, _cp, req_pos: _ai_review_belongs_to_project(
                d, project, require_positive_match=req_pos
            ),
        )

    bounds = extract_board_bounds(project)
    outline_fallback = bool(bounds.get("outline_fallback", not project.board_outlines))
    signoff = run_hardware_signoff(project)
    dfm = run_pcb_dfm_audit(project)
    bom = audit_bom_and_supply_chain(project)

    bom_path = out / "jlcpcb_bom.csv"
    cpl_path = out / "jlcpcb_cpl.csv"
    html_path = out / "signoff_report.html"
    json_path = out / "signoff_summary.json"

    bom_path.write_text(generate_jlcpcb_bom_csv(project), encoding="utf-8")
    cpl_path.write_text(generate_jlcpcb_cpl_csv(project), encoding="utf-8")
    html_path.write_text(
        generate_signoff_html_report(
            project,
            signoff=signoff,
            dfm=dfm,
            eco_result=resolved_eco,
            ai_review=resolved_ai_review,
        ),
        encoding="utf-8",
    )

    summary_payload: dict[str, Any] = {
        "project_name": project.name,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "signoff": signoff.model_dump(mode="json"),
        "dfm": dfm.model_dump(mode="json"),
        "bom": bom.model_dump(mode="json"),
        "has_eco_result": resolved_eco is not None,
        "has_ai_review": resolved_ai_review is not None,
        "outline_fallback": outline_fallback,
    }
    json_path.write_text(json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "bom_csv": bom_path,
        "cpl_csv": cpl_path,
        "report_html": html_path,
        "summary_json": json_path,
    }
