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
    """根据 EasyEDA 矩形或任意多边形板框提取统一 mil 包围盒与几何轮廓。"""
    rects: list[dict[str, float]] = []
    polygons: list[list[list[float]]] = []

    for outline in project.board_outlines:
        path = outline.path
        if isinstance(path, list) and len(path) >= 5 and path[0] == "R":
            rx = float(path[1])
            ry = float(path[2])
            w = float(path[3])
            h = float(path[4])
            radius = float(path[6]) if len(path) >= 7 else 0.0
            rects.append(
                {
                    "x_min": rx,
                    "x_max": rx + w,
                    "y_min": ry - h,
                    "y_max": ry,
                    "width": w,
                    "height": h,
                    "radius": radius,
                }
            )
        elif isinstance(path, list) and path:
            from eprj3_eco_pilot.web.pcb_geometry import _parse_poly_path

            lines, _ = _parse_poly_path(path)
            for poly in lines:
                if len(poly) >= 2:
                    polygons.append(poly)

    if rects:
        x_min = min(r["x_min"] for r in rects)
        x_max = max(r["x_max"] for r in rects)
        y_min = min(r["y_min"] for r in rects)
        y_max = max(r["y_max"] for r in rects)
    elif polygons:
        all_pts = [pt for poly in polygons for pt in poly]
        x_min = min(p[0] for p in all_pts)
        x_max = max(p[0] for p in all_pts)
        y_min = min(p[1] for p in all_pts)
        y_max = max(p[1] for p in all_pts)
    elif project.pcb_components:
        xs = [c.x for c in project.pcb_components]
        ys = [c.y for c in project.pcb_components]
        x_min, x_max = min(xs) - 150.0, max(xs) + 150.0
        y_min, y_max = min(ys) - 150.0, max(ys) + 150.0
    else:
        x_min, x_max, y_min, y_max = 0.0, 2000.0, 0.0, 1200.0

    return {
        "x_min": round(x_min, 3),
        "x_max": round(x_max, 3),
        "y_min": round(y_min, 3),
        "y_max": round(y_max, 3),
        "width": round(x_max - x_min, 3),
        "height": round(y_max - y_min, 3),
        "rects": rects,
        "polygons": polygons,
    }


def _infer_copper_layers_count(project: ProjectModel) -> int:
    """根据铜皮走线与铺铜平面（POUR）分布图层推断板卡物理层数（2 层或 4 层）。"""
    layers = {tr.layer_id for tr in project.pcb_tracks if tr.layer_id in _COPPER_LAYERS}
    if any(lid >= 15 for lid in layers):
        return 4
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
                            if lid >= 15:
                                return 4
        except Exception:
            pass
    return 4 if any(lid >= 15 for lid in layers) else 2


def run_pcb_dfm_audit(project: ProjectModel) -> PcbDfmSummary:
    """运行 5 项嘉立创 PCB 物理工艺（DFM）硬性检查并返回量化报告。"""
    bounds = extract_board_bounds(project)
    width_mm = round(max(0.0, float(bounds["width"]) * 0.0254), 2)
    height_mm = round(max(0.0, float(bounds["height"]) * 0.0254), 2)
    layers_count = _infer_copper_layers_count(project)
    findings: list[PcbDfmFinding] = []

    # DFM-01: 板框尺寸与免费打样资格（嘉立创 100x100 mm 红线）
    if width_mm < 5.0 or height_mm < 5.0:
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

    # DFM-03: 过孔钻孔与孔环（Annular Ring）
    valid_vias = [v for v in project.pcb_vias if v.hole_diameter > 0]
    min_via_drill_mil: float | None = round(min(v.hole_diameter for v in valid_vias), 2) if valid_vias else None
    rings = [(v.via_diameter - v.hole_diameter) / 2.0 for v in valid_vias if v.via_diameter > 0]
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

    # DFM-04: 非接口器件距板边安全距离（< 1.0 mm 触发防崩裂提醒）
    x_min, x_max = float(bounds["x_min"]), float(bounds["x_max"])
    y_min, y_max = float(bounds["y_min"]), float(bounds["y_max"])
    near_edge_des: list[str] = []
    min_non_exempt_edge_mm: float | None = None
    for comp in project.pcb_components:
        des = (comp.designator or "").strip()
        if not des or _HEX_ID_RE.match(des) or _EDGE_EXEMPT_PREFIX_RE.match(des):
            continue
        if not (x_min <= comp.x <= x_max and y_min <= comp.y <= y_max):
            continue
        edge_mil = min(comp.x - x_min, x_max - comp.x, comp.y - y_min, y_max - comp.y)
        edge_mm = edge_mil * 0.0254
        if min_non_exempt_edge_mm is None or edge_mm < min_non_exempt_edge_mm:
            min_non_exempt_edge_mm = edge_mm
        if edge_mm < 1.0:
            near_edge_des.append(des)

    near_edge_des = sorted(set(near_edge_des))
    if near_edge_des:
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
                title="非接口器件板边安全距离通过",
                detail="所有非接口/开关类器件均位于板边 >= 1.0 mm 安全装配区内（已豁免连接器与开关）。",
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


def verify_track_widening_clearance(
    before: ProjectModel,
    after: ProjectModel,
    min_clearance_mil: float | None = None,
    max_safe_width_mil: float = 35.0,
) -> tuple[bool, str]:
    """对所有被加粗的 PCB 铜皮线段做同层异网走线与过孔二维欧氏边缘净距 DRC 校验。"""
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

    for mt in modified_tracks:
        if mt.width > max_safe_width_mil:
            return (
                False,
                f"网络 {mt.net_name} 目标线宽 {mt.width:.2f} mil 超出单线自动加粗安全上限 ({max_safe_width_mil:.1f} mil)",
            )

    min_edge_gap = float("inf")
    worst_pair = ("", "")
    for mt in modified_tracks:
        m_net = mt.net_name.strip().upper()
        for ot in after.pcb_tracks:
            if ot.layer_id != mt.layer_id or not ot.net_name:
                continue
            if ot.net_name.strip().upper() == m_net:
                continue
            center_d = _segment_to_segment_dist(
                mt.start_x, mt.start_y, mt.end_x, mt.end_y,
                ot.start_x, ot.start_y, ot.end_x, ot.end_y,
            )
            gap = center_d - (mt.width + ot.width) / 2.0
            if gap < min_edge_gap:
                min_edge_gap = gap
                worst_pair = (mt.net_name, ot.net_name)

        for v in after.pcb_vias:
            if not v.net_name or v.net_name.strip().upper() == m_net:
                continue
            center_d = _point_to_segment_dist(v.center_x, v.center_y, mt.start_x, mt.start_y, mt.end_x, mt.end_y)
            gap = center_d - (mt.width + v.via_diameter) / 2.0
            if gap < min_edge_gap:
                min_edge_gap = gap
                worst_pair = (mt.net_name, f"VIA:{v.net_name}")

    if min_edge_gap == float("inf"):
        return True, f"已校验 {len(modified_tracks)} 段加粗铜皮（无相邻异网冲突）"

    if min_edge_gap < req_clr:
        return (
            False,
            f"铜皮间距违例（短路/精密风险）：{worst_pair[0]} 加粗后距异网 {worst_pair[1]} 最小边缘净距仅 {min_edge_gap:.2f} mil（低于安全红线 {req_clr:.1f} mil）",
        )
    return (
        True,
        f"已通过二维铜皮净距校验：共加粗 {len(modified_tracks)} 段，距异网最小边缘净距 {min_edge_gap:.2f} mil（>= {req_clr:.1f} mil 安全红线）。",
    )
