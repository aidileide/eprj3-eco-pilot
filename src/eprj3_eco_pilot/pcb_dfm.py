"""嘉立创 PCB 物理 DFM 工艺体检引擎与板框几何计算工具。"""

from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from eprj3_eco_pilot.models import ProjectModel
from eprj3_eco_pilot.parser import parse_container_file

_EDGE_EXEMPT_PREFIX_RE = re.compile(r"^(?:USB|CON|KEY|BTN|MH|TP|SW|CN|J|H|P)(?:\d|$)", re.I)
_HEX_ID_RE = re.compile(r"^[0-9a-f]{12,32}$", re.I)
_POWER_NETS = frozenset({"VBUS", "5V", "+5V", "VCC", "VDD", "BAT_P", "VIN", "3V3", "+3V3", "3.3V", "VCC_SYS"})
_COPPER_LAYERS = frozenset({1, 2, 15, 16, 17, 18, 19, 20})


class PcbDfmFinding(BaseModel):
    """单条嘉立创 PCB 物理工艺（DFM）体检项结果。"""

    rule_id: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "PASS"]
    category: str
    title: str
    detail: str
    suggestion: str = ""
    designators: list[str] = Field(default_factory=list)
    nets: list[str] = Field(default_factory=list)


class PcbDfmSummary(BaseModel):
    """嘉立创 PCB 物理工艺体检汇总报告。"""

    project_name: str
    layers_count: int = 2
    board_width_mm: float = 0.0
    board_height_mm: float = 0.0
    free_prototype_eligible: bool = True
    min_track_mil: float | None = None
    min_via_drill_mil: float | None = None
    min_annular_ring_mil: float | None = None
    min_power_track_mil: float | None = None
    dfm_score: int = 100
    critical_count: int = 0
    high_count: int = 0
    medium_count: int = 0
    pass_count: int = 0
    findings: list[PcbDfmFinding] = Field(default_factory=list)


def extract_board_bounds(project: ProjectModel) -> dict[str, Any]:
    """根据 EasyEDA 矩形（含负宽高/转角）、多边形、圆弧或圆形板框提取统一 mil 外包络与几何轮廓。"""
    rects: list[dict[str, float]] = []
    polygons: list[list[list[float]]] = []
    circles: list[list[float]] = []

    for outline in project.board_outlines:
        path = outline.path
        if isinstance(path, list) and len(path) >= 5 and isinstance(path[0], str) and path[0].upper() == "R":
            rx = float(path[1])
            ry = float(path[2])
            w = float(path[3])
            h = float(path[4])
            rot_deg = float(path[5]) if len(path) >= 6 and isinstance(path[5], (int, float)) else 0.0
            radius = float(path[6]) if len(path) >= 7 and isinstance(path[6], (int, float)) else 0.0
            x0, x1 = sorted((rx, rx + w))
            y0, y1 = sorted((ry - h, ry))
            if abs(rot_deg) > 1e-3:
                rcx, rcy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                rad = math.radians(rot_deg)
                ca, sa = math.cos(rad), math.sin(rad)
                rot_pts = [
                    [
                        round(rcx + (px - rcx) * ca - (py - rcy) * sa, 3),
                        round(rcy + (px - rcx) * sa + (py - rcy) * ca, 3),
                    ]
                    for px, py in ((x0, y1), (x1, y1), (x1, y0), (x0, y0), (x0, y1))
                ]
                polygons.append(rot_pts)
                pxs = [p[0] for p in rot_pts]
                pys = [p[1] for p in rot_pts]
                rx_min, rx_max = min(pxs), max(pxs)
                ry_min, ry_max = min(pys), max(pys)
            else:
                rx_min, rx_max, ry_min, ry_max = x0, x1, y0, y1
            rects.append(
                {
                    "x_min": rx_min,
                    "x_max": rx_max,
                    "y_min": ry_min,
                    "y_max": ry_max,
                    "width": rx_max - rx_min,
                    "height": ry_max - ry_min,
                    "radius": radius,
                    "angle": rot_deg,
                }
            )
        elif isinstance(path, list) and path:
            from eprj3_eco_pilot.web.pcb_geometry import _parse_poly_path

            lines, circs = _parse_poly_path(path)
            for poly in lines:
                if len(poly) >= 2:
                    polygons.append(poly)
            for c in circs:
                if len(c) >= 3 and c[2] > 0:
                    circles.append(c)

    # 合并矩形、多边形与圆形板框的全局外包络（禁止因存在矩形而丢弃多边形/圆形轮廓）
    env_xs: list[float] = []
    env_ys: list[float] = []
    for r in rects:
        env_xs.extend((r["x_min"], r["x_max"]))
        env_ys.extend((r["y_min"], r["y_max"]))
    for poly in polygons:
        for pt in poly:
            env_xs.append(float(pt[0]))
            env_ys.append(float(pt[1]))
    for cx, cy, cr in circles:
        env_xs.extend((float(cx) - float(cr), float(cx) + float(cr)))
        env_ys.extend((float(cy) - float(cr), float(cy) + float(cr)))

    has_board_outline = bool(env_xs and env_ys)
    if has_board_outline:
        x_min, x_max = min(env_xs), max(env_xs)
        y_min, y_max = min(env_ys), max(env_ys)
    elif project.pcb_components:
        xs = [c.x for c in project.pcb_components]
        ys = [c.y for c in project.pcb_components]
        x_min, x_max = min(xs) - 150.0, max(xs) + 150.0
        y_min, y_max = min(ys) - 150.0, max(ys) + 150.0
    else:
        # 纯原理图无 PCB 或空 PCB 时不再伪造 2000×1200 mil (50.8×30.48mm) 假板框
        x_min, x_max, y_min, y_max = 0.0, 0.0, 0.0, 0.0

    return {
        "x_min": round(x_min, 3),
        "x_max": round(x_max, 3),
        "y_min": round(y_min, 3),
        "y_max": round(y_max, 3),
        "width": round(x_max - x_min, 3),
        "height": round(y_max - y_min, 3),
        "rects": rects,
        "polygons": polygons,
        "circles": circles,
        "has_board_outline": has_board_outline,
        "outline_fallback": not has_board_outline,
    }


def _infer_copper_layers_count(project: ProjectModel) -> int:
    """根据铜皮走线与铺铜平面（POUR）分布图层推断板卡物理层数（精确区分 2/4/6/8 层）。"""
    layers = {tr.layer_id for tr in project.pcb_tracks if tr.layer_id in _COPPER_LAYERS}
    if project.pcb_files and project.pcb_files[0].exists():
        try:
            docs = parse_container_file(project.pcb_files[0])
            main_pcb = next((d for d in docs if d.doc_type == "PCB"), None)
            if main_pcb is not None:
                for rec in main_pcb.records:
                    if rec.type == "POUR" and not rec.body_is_empty:
                        lid = int(rec.body.get("layerId") or 0)
                        if lid in _COPPER_LAYERS:
                            layers.add(lid)
        except Exception:
            pass
    inner = [lid for lid in layers if lid >= 15]
    if not inner:
        return 2
    max_inner = max(inner)
    if max_inner >= 19:
        return 8
    if max_inner >= 17:
        return 6
    return 4


def _point_in_polygon(px: float, py: float, poly: list[list[float]]) -> bool:
    """射线法判定二维点是否位于闭合多边形内部。"""
    n = len(poly)
    if n < 3:
        return False
    inside = False
    for i in range(n):
        x1, y1 = float(poly[i][0]), float(poly[i][1])
        x2, y2 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        if (y1 > py) != (y2 > py):
            x_int = (x2 - x1) * (py - y1) / (y2 - y1) + x1
            if px < x_int:
                inside = not inside
    return inside


def _point_to_polygon_edge_dist(px: float, py: float, poly: list[list[float]]) -> float:
    """计算二维点到多边形边界的最短欧氏距离。"""
    n = len(poly)
    if n < 2:
        return float("inf")
    best = float("inf")
    for i in range(n):
        x1, y1 = float(poly[i][0]), float(poly[i][1])
        x2, y2 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        if i == n - 1 and math.hypot(x1 - x2, y1 - y2) < 1e-6:
            continue
        d = _point_to_segment_dist(px, py, x1, y1, x2, y2)
        if d < best:
            best = d
    return best


def run_pcb_dfm_audit(project: ProjectModel) -> PcbDfmSummary:
    """运行 5 项嘉立创 PCB 物理工艺（DFM）硬性检查并返回量化报告。"""
    bounds = extract_board_bounds(project)
    has_pcb_file = bool(project.pcb_files)
    has_outline = bool(bounds.get("has_board_outline", False))
    width_mm = round(max(0.0, float(bounds["width"]) * 0.0254), 2) if has_outline else 0.0
    height_mm = round(max(0.0, float(bounds["height"]) * 0.0254), 2) if has_outline else 0.0
    layers_count = _infer_copper_layers_count(project)
    findings: list[PcbDfmFinding] = []

    # DFM-01: 板框尺寸与免费打样资格（嘉立创 100x100 mm 红线）
    if not has_pcb_file and not has_outline and not project.pcb_components and not project.pcb_tracks:
        free_ok = False
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-01",
                severity="HIGH",
                category="机械板框",
                title="缺失 PCB 文件或有效板框（无法判定可打样尺寸）",
                detail="当前工程未检出 `.epcb2` 或 layer 11 板框记录（纯原理图或空 PCB），不可判定为符合免费打样尺寸。",
                suggestion="请先同步原理图至 PCB 并绘制闭合的 BoardOutline（layer 11）后重跑 DFM 体检。",
            )
        )
    elif not has_outline:
        free_ok = False
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-01",
                severity="HIGH",
                category="机械板框",
                title="板框轮廓缺失（未检测到 layer 11 BOARD_OUTLINE）",
                detail="PCB 中未解析到合法的矩形/多边形/圆形板框轮廓，无法确认真实成品尺寸与免费打样资格。",
                suggestion="请在 PCB 板框层（layer 11）补齐闭合外框轮廓。",
            )
        )
    elif width_mm < 5.0 or height_mm < 5.0:
        free_ok = False
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-01",
                severity="HIGH",
                category="机械板框",
                title="板框尺寸过小或缺失",
                detail=f"检测到板框包围盒 {width_mm:.2f} × {height_mm:.2f} mm（小于 5 mm 最小加工尺寸）。",
                suggestion="请检查 PCB 板框层（layer 11）是否闭合，或调整板框至 >= 5 × 5 mm。",
            )
        )
    elif width_mm <= 100.0 and height_mm <= 100.0:
        free_ok = True
        near_limit = "（已接近 100 mm 免费红线）" if max(width_mm, height_mm) > 90.0 else ""
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-01",
                severity="PASS",
                category="机械板框",
                title="板框符合嘉立创 100×100 mm 免费打样尺寸",
                detail=f"板框外廓 {width_mm:.2f} × {height_mm:.2f} mm{near_limit}，支持免费打样券。",
            )
        )
    else:
        free_ok = False
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-01",
                severity="MEDIUM",
                category="机械板框",
                title="板框尺寸超出 100×100 mm 免费打样范围",
                detail=f"当前尺寸 {width_mm:.2f} × {height_mm:.2f} mm，任意边超出 100 mm 将按特价/正常尺寸计费。",
                suggestion="若结构允许，可将外框收缩至 100 × 100 mm 以内节省打板费用。",
            )
        )

    # DFM-02: 最小走线线宽工艺能力
    valid_tracks = [t for t in project.pcb_tracks if t.width > 0]
    min_track_mil: float | None = round(min(t.width for t in valid_tracks), 2) if valid_tracks else None
    if min_track_mil is None:
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-02",
                severity="PASS",
                category="铜皮线宽",
                title="最小走线线宽检查（当前无有效铜皮线段）",
                detail="未检出带正线宽的走线片段。",
            )
        )
    else:
        crit_lim = 3.0 if layers_count >= 4 else 3.5
        high_lim = 3.5 if layers_count >= 4 else 5.0
        thin_nets = sorted({t.net_name for t in valid_tracks if t.width < high_lim and t.net_name})
        if min_track_mil < crit_lim:
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-02",
                    severity="CRITICAL",
                    category="铜皮线宽",
                    title=f"走线线宽 {min_track_mil:.2f} mil 低于 {layers_count} 层板极限",
                    detail=f"实测最小线宽 {min_track_mil:.2f} mil 低于极限阈值 {crit_lim:.1f} mil，极易蚀刻断线。",
                    suggestion=f"建议将 {layers_count} 层板细走线加粗至 >= {high_lim:.1f} mil。",
                    nets=thin_nets[:10],
                )
            )
        elif min_track_mil < high_lim:
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-02",
                    severity="HIGH",
                    category="铜皮线宽",
                    title=f"走线线宽 {min_track_mil:.2f} mil 低于常规建议",
                    detail=f"{layers_count} 层板实测最小线宽 {min_track_mil:.2f} mil（常规免费工艺建议 >= {high_lim:.1f} mil）。",
                    suggestion=f"非必要高密引脚区域建议将线宽放宽至 >= {high_lim:.1f} mil。",
                    nets=thin_nets[:10],
                )
            )
        else:
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-02",
                    severity="PASS",
                    category="铜皮线宽",
                    title=f"走线线宽符合 {layers_count} 层板制程规范",
                    detail=f"全板 {len(valid_tracks)} 条铜皮走线最小线宽 {min_track_mil:.2f} mil（安全要求 >= {high_lim:.1f} mil）。",
                )
            )

    # DFM-03: 过孔钻孔与孔环（Annular Ring，包含 via_diameter<=0 的破盘异常过孔）
    valid_vias = [v for v in project.pcb_vias if v.hole_diameter > 0]
    min_via_drill_mil: float | None = round(min(v.hole_diameter for v in valid_vias), 2) if valid_vias else None
    rings = [(v.via_diameter - v.hole_diameter) / 2.0 for v in valid_vias]
    min_ring_mil: float | None = round(min(rings), 2) if rings else None
    if not valid_vias:
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-03",
                severity="PASS",
                category="过孔工艺",
                title="过孔钻孔与孔环检查（无过孔）",
                detail="当前工程 PCB 无过孔记录（常见于单面/纯表贴板）。",
            )
        )
    else:
        drill_high_lim = 7.8 if layers_count >= 4 else 11.5
        if (min_via_drill_mil is not None and min_via_drill_mil < 5.9) or (min_ring_mil is not None and min_ring_mil < 2.5):
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-03",
                    severity="CRITICAL",
                    category="过孔工艺",
                    title="过孔钻孔或孔环低于极限加工能力",
                    detail=f"实测最小孔径 {min_via_drill_mil or 0:.2f} mil，最小孔环 {min_ring_mil or 0:.2f} mil（破盘/断孔高风险）。",
                    suggestion="建议双面板过孔采用 >= 0.3 mm (11.8 mil) 钻孔、四层板 >= 0.2 mm (7.9 mil)，单边孔环 >= 3.5 mil。",
                )
            )
        elif (min_via_drill_mil is not None and min_via_drill_mil < drill_high_lim) or (
            min_ring_mil is not None and min_ring_mil < 3.5
        ):
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-03",
                    severity="HIGH",
                    category="过孔工艺",
                    title="过孔孔径或孔环偏紧（可能触发精密收费）",
                    detail=f"{layers_count} 层板最小孔径 {min_via_drill_mil or 0:.2f} mil，孔环 {min_ring_mil or 0:.2f} mil。",
                    suggestion=f"建议将孔径调整至 >= {drill_high_lim:.1f} mil 且单边孔环 >= 3.5 mil。",
                )
            )
        else:
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-03",
                    severity="PASS",
                    category="过孔工艺",
                    title="过孔钻孔与孔环满足嘉立创制程",
                    detail=f"共 {len(valid_vias)} 颗过孔，最小孔径 {min_via_drill_mil:.2f} mil，最小孔环 {min_ring_mil or 0:.2f} mil。",
                )
            )

    # DFM-04: 非接口器件板外越界与距板边安全距离（< 1.0 mm 触发防崩裂提醒，支持多边形/圆形板框）
    x_min, x_max = float(bounds["x_min"]), float(bounds["x_max"])
    y_min, y_max = float(bounds["y_min"]), float(bounds["y_max"])
    outline_polys: list[list[list[float]]] = list(bounds.get("polygons") or [])
    outline_circles: list[list[float]] = list(bounds.get("circles") or [])
    outline_rects: list[dict[str, float]] = list(bounds.get("rects") or [])
    near_edge_des: list[str] = []
    outside_des: list[str] = []
    min_non_exempt_edge_mm: float | None = None

    if has_outline:
        for comp in project.pcb_components:
            des = (comp.designator or "").strip()
            if not des or _HEX_ID_RE.match(des) or _EDGE_EXEMPT_PREFIX_RE.match(des):
                continue

            # 判定器件是否在任意有效板框轮廓内部并计算真实最近板边距
            inside_any = False
            edge_mil = float("inf")
            if outline_polys:
                for poly in outline_polys:
                    d_poly = _point_to_polygon_edge_dist(comp.x, comp.y, poly)
                    if d_poly < edge_mil:
                        edge_mil = d_poly
                    if _point_in_polygon(comp.x, comp.y, poly):
                        inside_any = True
            if outline_circles:
                for cx, cy, cr in outline_circles:
                    dist_c = math.hypot(comp.x - float(cx), comp.y - float(cy))
                    d_circ = abs(float(cr) - dist_c)
                    if d_circ < edge_mil:
                        edge_mil = d_circ
                    if dist_c <= float(cr) + 1e-6:
                        inside_any = True
            if outline_rects and not outline_polys:
                for r in outline_rects:
                    if r["x_min"] <= comp.x <= r["x_max"] and r["y_min"] <= comp.y <= r["y_max"]:
                        inside_any = True
                        d_rect = min(comp.x - r["x_min"], r["x_max"] - comp.x, comp.y - r["y_min"], r["y_max"] - comp.y)
                        if d_rect < edge_mil:
                            edge_mil = d_rect

            if not inside_any:
                outside_des.append(des)
                continue

            edge_mm = edge_mil * 0.0254
            if min_non_exempt_edge_mm is None or edge_mm < min_non_exempt_edge_mm:
                min_non_exempt_edge_mm = edge_mm
            if edge_mm < 1.0:
                near_edge_des.append(des)

    outside_des = sorted(set(outside_des))
    near_edge_des = sorted(set(near_edge_des))
    if outside_des:
        all_bad = sorted(set(outside_des) | set(near_edge_des))
        extra_note = f"；另有 {len(near_edge_des)} 颗距板边 < 1.0 mm" if near_edge_des else ""
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-04",
                severity="HIGH",
                category="板边装配",
                title=f"发现 {len(outside_des)} 颗非接插件器件位于板框轮廓之外",
                detail=f"器件 {', '.join(outside_des[:10])} 中心坐标落在板框轮廓外{extra_note}，无法正常贴片/成形加工。",
                suggestion="请将板外器件移回有效板框内部，并保留 >= 1.0 mm 板边安全距离。",
                designators=all_bad[:16],
            )
        )
    elif near_edge_des:
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-04",
                severity="MEDIUM",
                category="板边装配",
                title=f"发现 {len(near_edge_des)} 颗非接插件器件中心距板边 < 1.0 mm",
                detail=f"非接口器件 {', '.join(near_edge_des[:10])} 中心距板边最小仅 {min_non_exempt_edge_mm or 0:.2f} mm，分板/V-Cut 存在机械应力隐患。",
                suggestion="常规贴片阻容、IC 建议内移使器件边缘距板边保留 >= 1.0 mm 安全边距。",
                designators=near_edge_des[:16],
            )
        )
    else:
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-04",
                severity="PASS",
                category="板边装配",
                title="非接口器件板边安全距离通过" if has_outline else "非接口器件板边安全距离检查（无有效板框，跳过）",
                detail=(
                    "所有非接口/开关类器件均位于板边 >= 1.0 mm 安全装配区内（已豁免连接器与开关）。"
                    if has_outline
                    else "当前工程缺失有效板框轮廓，待补充板框后复核器件边距。"
                ),
            )
        )

    # DFM-05: 电源网络载流线宽体检
    pwr_tracks = [t for t in valid_tracks if t.net_name.strip().upper() in _POWER_NETS]
    min_pwr_mil: float | None = round(min(t.width for t in pwr_tracks), 2) if pwr_tracks else None
    if min_pwr_mil is None:
        findings.append(
            PcbDfmFinding(
                rule_id="DFM-05",
                severity="PASS",
                category="电源载流",
                title="电源网络载流线宽检查（未检测到主电源走线）",
                detail="未检出标称电源轨道（VBUS/5V/3V3/VCC/VDD/BAT_P）上的单独细铜皮走线。",
            )
        )
    else:
        narrow_pwr_nets = sorted({t.net_name for t in pwr_tracks if t.width < 10.0 and t.net_name})
        if min_pwr_mil < 6.0:
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-05",
                    severity="HIGH",
                    category="电源载流",
                    title=f"主电源线宽过窄（最小 {min_pwr_mil:.2f} mil）",
                    detail=f"电源网络 {', '.join(narrow_pwr_nets)} 存在 < 6.0 mil 窄走线，温升与压降风险高。",
                    suggestion="建议电源干线加粗至 15–20 mil 或使用大面积铺铜连接。",
                    nets=narrow_pwr_nets,
                )
            )
        elif min_pwr_mil < 10.0:
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-05",
                    severity="MEDIUM",
                    category="电源载流",
                    title=f"电源线宽偏细（最小 {min_pwr_mil:.2f} mil < 10 mil）",
                    detail=f"电源网络 {', '.join(narrow_pwr_nets)} 部分线段宽仅 {min_pwr_mil:.2f} mil，若存在大电流负载或分支建议加粗。",
                    suggestion="建议电源支路提升至 >= 12–20 mil（并核对过孔数量）。",
                    nets=narrow_pwr_nets,
                )
            )
        else:
            findings.append(
                PcbDfmFinding(
                    rule_id="DFM-05",
                    severity="PASS",
                    category="电源载流",
                    title="电源网络载流线宽充足",
                    detail=f"已检查 {len(pwr_tracks)} 条电源轨道铜皮线段，最小线宽 {min_pwr_mil:.2f} mil（>= 10 mil）。",
                )
            )

    crit = sum(1 for f in findings if f.severity == "CRITICAL")
    high = sum(1 for f in findings if f.severity == "HIGH")
    med = sum(1 for f in findings if f.severity == "MEDIUM")
    passed = sum(1 for f in findings if f.severity == "PASS")
    dfm_score = max(0, min(100, 100 - crit * 25 - high * 12 - med * 5))

    return PcbDfmSummary(
        project_name=project.name,
        layers_count=layers_count,
        board_width_mm=width_mm,
        board_height_mm=height_mm,
        free_prototype_eligible=free_ok,
        min_track_mil=min_track_mil,
        min_via_drill_mil=min_via_drill_mil,
        min_annular_ring_mil=min_ring_mil,
        min_power_track_mil=min_pwr_mil,
        dfm_score=dfm_score,
        critical_count=crit,
        high_count=high,
        medium_count=med,
        pass_count=passed,
        findings=findings,
    )


def _point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    vx, vy = x2 - x1, y2 - y1
    l2 = vx * vx + vy * vy
    if l2 < 1e-9:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * vx + (py - y1) * vy) / l2))
    return math.hypot(px - (x1 + t * vx), py - (y1 + t * vy))


def _segment_to_segment_dist(
    ax: float, ay: float, bx: float, by: float, cx: float, cy: float, dx: float, dy: float
) -> float:
    def _ccw(x1: float, y1: float, x2: float, y2: float, x3: float, y3: float) -> bool:
        return (y3 - y1) * (x2 - x1) > (y2 - y1) * (x3 - x1)

    if (_ccw(ax, ay, cx, cy, dx, dy) != _ccw(bx, by, cx, cy, dx, dy)) and (
        _ccw(ax, ay, bx, by, cx, cy) != _ccw(ax, ay, bx, by, dx, dy)
    ):
        return 0.0
    return min(
        _point_to_segment_dist(ax, ay, cx, cy, dx, dy),
        _point_to_segment_dist(bx, by, cx, cy, dx, dy),
        _point_to_segment_dist(cx, cy, ax, ay, bx, by),
        _point_to_segment_dist(dx, dy, ax, ay, bx, by),
    )


def _point_to_aabb_dist(px: float, py: float, hw: float, hh: float) -> float:
    """计算局部坐标点 (px, py) 到中心在原点的轴对齐矩形 [-hw, hw] x [-hh, hh] 的最短欧氏距离。"""
    dx = max(abs(px) - hw, 0.0)
    dy = max(abs(py) - hh, 0.0)
    return math.hypot(dx, dy)


def _segment_to_aabb_dist(
    ax: float, ay: float, bx: float, by: float, hw: float, hh: float
) -> float:
    """计算局部线段 AB 到轴对齐矩形 [-hw, hw] x [-hh, hh] 的精确 2D 最短欧氏距离。"""
    if (abs(ax) <= hw and abs(ay) <= hh) or (abs(bx) <= hw and abs(by) <= hh):
        return 0.0
    # 线段与矩形四条边界的最小距离（若相交则距离为 0）
    edges = (
        (-hw, -hh, hw, -hh),
        (hw, -hh, hw, hh),
        (hw, hh, -hw, hh),
        (-hw, hh, -hw, -hh),
    )
    best = min(_point_to_aabb_dist(ax, ay, hw, hh), _point_to_aabb_dist(bx, by, hw, hh))
    for ex1, ey1, ex2, ey2 in edges:
        d = _segment_to_segment_dist(ax, ay, bx, by, ex1, ey1, ex2, ey2)
        if d < best:
            best = d
            if best <= 1e-9:
                return 0.0
    return best


def _segment_to_polygon_dist(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    poly: list[list[float]],
) -> float:
    """计算世界坐标系线段 AB 到闭合多边形（如异形 POLYGON 焊盘）的最短欧氏距离。"""
    if _point_in_polygon(ax, ay, poly) or _point_in_polygon(bx, by, poly):
        return 0.0
    n = len(poly)
    if n < 2:
        return float("inf")
    best = float("inf")
    for i in range(n):
        x1, y1 = float(poly[i][0]), float(poly[i][1])
        x2, y2 = float(poly[(i + 1) % n][0]), float(poly[(i + 1) % n][1])
        if i == n - 1 and math.hypot(x1 - x2, y1 - y2) < 1e-6:
            continue
        d = _segment_to_segment_dist(ax, ay, bx, by, x1, y1, x2, y2)
        if d < best:
            best = d
            if best <= 1e-9:
                return 0.0
    return best


def _extract_world_smd_and_th_pads(project: ProjectModel) -> list[dict[str, Any]]:
    """提取工程内全部 PCB 焊盘（含未连网 NC 焊盘、底层 Y 镜像及 POLYGON 实边顶点）世界坐标与所在铜层。"""
    try:
        from eprj3_eco_pilot.web.pcb_geometry import extract_pcb_render_data

        rd = extract_pcb_render_data(project)
    except Exception:
        return []

    fps = rd.get("footprints") or {}
    fp_map = rd.get("component_fp_uuids") or {}
    if not fps or not fp_map:
        return []

    pad_net_lookup: dict[tuple[str, str], str] = {}
    for pn in project.pad_nets:
        if pn.designator and pn.net_name:
            pad_net_lookup[(pn.designator.strip().upper(), str(pn.pad_num).strip())] = pn.net_name.strip()

    out_pads: list[dict[str, Any]] = []
    for comp in project.pcb_components:
        des = (comp.designator or "").strip()
        if not des:
            continue
        fp = fps.get(fp_map.get(des, ""))
        if not fp:
            continue
        rad_c = math.radians(comp.angle or 0.0)
        cos_c = math.cos(rad_c)
        sin_c = math.sin(rad_c)
        is_bot = int(comp.layer_id) == 2

        for pad in fp.get("pads") or []:
            pnum = str(pad.get("num") or "").strip()
            net_name = pad_net_lookup.get((des.upper(), pnum), "")
            cx = float(pad.get("cx") or 0.0)
            cy = float(pad.get("cy") or 0.0)
            # EasyEDA Pro 底层元件 (layerId=2) 遵循 M2 变换：局部 Y 镜像后按 +comp.angle 旋转
            ly = -cy if is_bot else cy
            wx = comp.x + cx * cos_c - ly * sin_c
            wy = comp.y + cx * sin_c + ly * cos_c
            w = max(float(pad.get("w") or 0.0), 1.0)
            h = max(float(pad.get("h") or 0.0), 1.0)
            pad_layer = int(pad.get("layer") or 1)
            is_th = bool(pad.get("hole")) or pad_layer == 12
            if is_th:
                eff_layer = 0  # 通孔焊盘跨所有铜层
            elif is_bot:
                eff_layer = 2 if pad_layer == 1 else (1 if pad_layer == 2 else pad_layer)
            else:
                eff_layer = pad_layer

            pad_angle = float(pad.get("angle") or 0.0)
            theta_rad = math.radians((comp.angle or 0.0) + (-pad_angle if is_bot else pad_angle))

            world_poly: list[list[float]] | None = None
            bound_radius = math.hypot(w / 2.0, h / 2.0)
            raw_poly = pad.get("poly")
            if isinstance(raw_poly, list) and len(raw_poly) >= 3:
                world_poly = []
                for pt in raw_poly:
                    px, py = float(pt[0]), float(pt[1])
                    ply = -py if is_bot else py
                    wpx = comp.x + px * cos_c - ply * sin_c
                    wpy = comp.y + px * sin_c + ply * cos_c
                    world_poly.append([wpx, wpy])
                wx = sum(p[0] for p in world_poly) / len(world_poly)
                wy = sum(p[1] for p in world_poly) / len(world_poly)
                bound_radius = max(math.hypot(p[0] - wx, p[1] - wy) for p in world_poly)

            out_pads.append(
                {
                    "designator": des,
                    "pad_num": pnum,
                    "net_name": net_name or "UNNETTED",
                    "net_upper": net_name.upper(),
                    "layer_id": eff_layer,
                    "wx": wx,
                    "wy": wy,
                    "hw": w / 2.0,
                    "hh": h / 2.0,
                    "bound_r": bound_radius,
                    "theta_rad": theta_rad,
                    "world_poly": world_poly,
                }
            )
    return out_pads


def verify_track_widening_clearance(
    before: ProjectModel,
    after: ProjectModel,
    min_clearance_mil: float | None = None,
    max_safe_width_mil: float = 35.0,
) -> tuple[bool, str]:
    """对所有被加粗的 PCB 铜皮线段做同层异网（含无网）走线、过孔与 SMD/通孔/异形焊盘二维净距 DRC 校验。"""
    before_by_id = {t.record_id: t for t in before.pcb_tracks if t.record_id}
    modified_tracks = [
        t
        for t in after.pcb_tracks
        if t.record_id in before_by_id and abs(t.width - before_by_id[t.record_id].width) > 1e-4
    ]
    if not modified_tracks:
        return True, "无铜皮走线加粗变更"

    layers_cnt = _infer_copper_layers_count(after)
    req_clr = min_clearance_mil if min_clearance_mil is not None else (3.5 if layers_cnt >= 4 else 5.0)
    # 嘉立创 2 层板细间距 IC/Type-C 焊盘扇出极限安全净距为 4.0 mil (0.10mm)，4 层板 3.5 mil
    pad_clr = min_clearance_mil if min_clearance_mil is not None else (3.5 if layers_cnt >= 4 else 4.0)

    for mt in modified_tracks:
        if mt.width > max_safe_width_mil:
            return (
                False,
                f"网络 {mt.net_name} 目标线宽 {mt.width:.2f} mil 超出单线自动加粗安全上限 ({max_safe_width_mil:.1f} mil)",
            )

    # 按板层分桶并预计算包围盒，用于精确 Branch-and-Bound AABB 粗筛加速大工程校验
    tracks_by_layer: dict[int, list[tuple[Any, str, float, float, float, float, float]]] = {}
    for ot in after.pcb_tracks:
        half_w = ot.width / 2.0
        tracks_by_layer.setdefault(ot.layer_id, []).append(
            (
                ot,
                ot.net_name.strip().upper(),
                min(ot.start_x, ot.end_x) - half_w,
                max(ot.start_x, ot.end_x) + half_w,
                min(ot.start_y, ot.end_y) - half_w,
                max(ot.start_y, ot.end_y) + half_w,
                half_w,
            )
        )

    vias_pre = [
        (v, v.net_name.strip().upper(), v.center_x, v.center_y, v.via_diameter / 2.0)
        for v in after.pcb_vias
    ]

    world_pads = _extract_world_smd_and_th_pads(after)
    min_track_via_gap = float("inf")
    worst_track_via_pair = ("", "")
    min_pad_gap = float("inf")
    worst_pad_pair = ("", "")

    for mt in modified_tracks:
        m_net = mt.net_name.strip().upper()
        mt_hw = mt.width / 2.0
        mt_min_x = min(mt.start_x, mt.end_x) - mt_hw
        mt_max_x = max(mt.start_x, mt.end_x) + mt_hw
        mt_min_y = min(mt.start_y, mt.end_y) - mt_hw
        mt_max_y = max(mt.start_y, mt.end_y) + mt_hw

        for ot, o_net, o_min_x, o_max_x, o_min_y, o_max_y, o_hw in tracks_by_layer.get(mt.layer_id, ()):
            if ot.record_id == mt.record_id:
                continue
            if o_net and o_net == m_net:
                continue
            # Branch-and-Bound AABB 粗筛：AABB 间距 >= 当前已知最小净距时必然不可能刷新最小值
            if min_track_via_gap < float("inf"):
                dx_box = max(o_min_x - mt_max_x, mt_min_x - o_max_x, 0.0)
                if dx_box >= min_track_via_gap:
                    continue
                dy_box = max(o_min_y - mt_max_y, mt_min_y - o_max_y, 0.0)
                if dy_box >= min_track_via_gap:
                    continue
            center_d = _segment_to_segment_dist(
                mt.start_x, mt.start_y, mt.end_x, mt.end_y,
                ot.start_x, ot.start_y, ot.end_x, ot.end_y,
            )
            gap = center_d - (mt_hw + o_hw)
            if gap < min_track_via_gap:
                min_track_via_gap = gap
                worst_track_via_pair = (mt.net_name, ot.net_name or "UNNETTED")

        for v, v_net, vx, vy, v_rad in vias_pre:
            if v_net and v_net == m_net:
                continue
            if min_track_via_gap < float("inf"):
                dx_v = max(vx - v_rad - mt_max_x, mt_min_x - (vx + v_rad), 0.0)
                if dx_v >= min_track_via_gap:
                    continue
                dy_v = max(vy - v_rad - mt_max_y, mt_min_y - (vy + v_rad), 0.0)
                if dy_v >= min_track_via_gap:
                    continue
            center_d = _point_to_segment_dist(vx, vy, mt.start_x, mt.start_y, mt.end_x, mt.end_y)
            gap = center_d - (mt_hw + v_rad)
            if gap < min_track_via_gap:
                min_track_via_gap = gap
                worst_track_via_pair = (mt.net_name, f"VIA:{v.net_name or 'UNNETTED'}")

        # 同层异网（含未连网 NC）SMD/异形多边形焊盘及多层通孔焊盘精确边缘净距校验
        for pd in world_pads:
            if pd["net_upper"] and pd["net_upper"] == m_net:
                continue
            if pd["layer_id"] != 0 and pd["layer_id"] != mt.layer_id:
                continue
            bound_r = pd["bound_r"] + max(pad_clr + 5.0, min_pad_gap if min_pad_gap < 50.0 else 0.0)
            if (
                pd["wx"] + bound_r < mt_min_x
                or pd["wx"] - bound_r > mt_max_x
                or pd["wy"] + bound_r < mt_min_y
                or pd["wy"] - bound_r > mt_max_y
            ):
                continue
            if pd.get("world_poly"):
                dist_to_pad = _segment_to_polygon_dist(
                    mt.start_x, mt.start_y, mt.end_x, mt.end_y, pd["world_poly"]
                )
            else:
                cos_t = math.cos(-pd["theta_rad"])
                sin_t = math.sin(-pd["theta_rad"])
                dax, day = mt.start_x - pd["wx"], mt.start_y - pd["wy"]
                dbx, dby = mt.end_x - pd["wx"], mt.end_y - pd["wy"]
                ax_loc = dax * cos_t - day * sin_t
                ay_loc = dax * sin_t + day * cos_t
                bx_loc = dbx * cos_t - dby * sin_t
                by_loc = dbx * sin_t + dby * cos_t
                dist_to_pad = _segment_to_aabb_dist(ax_loc, ay_loc, bx_loc, by_loc, pd["hw"], pd["hh"])
            gap = dist_to_pad - mt_hw
            if gap < min_pad_gap:
                min_pad_gap = gap
                worst_pad_pair = (mt.net_name, f"PAD:{pd['designator']}.{pd['pad_num']}({pd['net_name']})")

    if min_track_via_gap < req_clr:
        return (
            False,
            f"铜皮间距违例（短路/精密风险）：{worst_track_via_pair[0]} 加粗后距异网 {worst_track_via_pair[1]} 最小边缘净距仅 {min_track_via_gap:.2f} mil（低于安全红线 {req_clr:.1f} mil）",
        )
    if min_pad_gap < pad_clr:
        return (
            False,
            f"焊盘间距违例（短路/连锡风险）：{worst_pad_pair[0]} 加粗后距异网 {worst_pad_pair[1]} 最小边缘净距仅 {min_pad_gap:.2f} mil（低于焊盘安全红线 {pad_clr:.1f} mil）",
        )
    if min_track_via_gap == float("inf") and min_pad_gap == float("inf"):
        return True, f"已校验 {len(modified_tracks)} 段加粗铜皮（无相邻异网走线/过孔/焊盘冲突）"

    summary_parts = [f"共加粗 {len(modified_tracks)} 段"]
    if min_track_via_gap < float("inf"):
        summary_parts.append(f"距异网走线/过孔最小净距 {min_track_via_gap:.2f} mil（>= {req_clr:.1f} mil）")
    if min_pad_gap < float("inf"):
        summary_parts.append(f"距异网焊盘最小净距 {min_pad_gap:.2f} mil（>= {pad_clr:.1f} mil）")
    return True, "已通过二维铜皮/过孔/焊盘净距校验：" + "，".join(summary_parts) + "。"
