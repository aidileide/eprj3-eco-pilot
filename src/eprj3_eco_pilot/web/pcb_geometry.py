"""从嘉立创 `.epcb2` 容器与嵌入式 `FOOTPRINT` 文档提取真实物理级 2D PCB 几何数据。

提取封装全部真实焊盘（RECT/OVAL/ELLIPSE/POLYGON + 钻孔/槽孔）、白色丝印（POLY layer 3/4/13）、
器件装配体外壳与金属引脚（layer 48/49/50/51）、铜皮走线真实线宽、过孔、板面丝印文字与实心铺铜边界。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from eprj3_eco_pilot.models import ProjectModel
from eprj3_eco_pilot.parser import parse_container_file


def _interpolate_arc(
    x0: float,
    y0: float,
    sweep_deg: float,
    x1: float,
    y1: float,
    segments: int = 12,
) -> list[list[float]]:
    """依据起止点与扫掠角计算圆弧离散点列表（含终点）。"""
    dx = x1 - x0
    dy = y1 - y0
    dist = math.hypot(dx, dy)
    if dist < 1e-6 or abs(sweep_deg) < 1e-3 or abs(abs(sweep_deg) - 360.0) < 1e-3:
        return [[round(x1, 2), round(y1, 2)]]

    half_rad = math.radians(sweep_deg) / 2.0
    tan_h = math.tan(half_rad)
    if abs(tan_h) < 1e-6:
        return [[round(x1, 2), round(y1, 2)]]

    mx = (x0 + x1) / 2.0
    my = (y0 + y1) / 2.0
    nx = -dy / dist
    ny = dx / dist
    offset = (dist / 2.0) / tan_h
    cx = mx + nx * offset
    cy = my + ny * offset
    radius = math.hypot(x0 - cx, y0 - cy)
    a0 = math.atan2(y0 - cy, x0 - cx)
    sweep_rad = math.radians(sweep_deg)

    pts: list[list[float]] = []
    for i in range(1, segments + 1):
        ang = a0 + sweep_rad * (i / segments)
        pts.append([round(cx + radius * math.cos(ang), 2), round(cy + radius * math.sin(ang), 2)])
    return pts


def _parse_single_path_seq(seq: list[Any]) -> tuple[list[list[list[float]]], list[list[float]]]:
    """解析单段 EasyEDA path 列表，返回 (polylines, circles)。"""
    polylines: list[list[list[float]]] = []
    circles: list[list[float]] = []
    if not seq:
        return polylines, circles

    head = seq[0]
    if isinstance(head, str):
        cmd = head.upper()
        if cmd == "CIRCLE" and len(seq) >= 4:
            circles.append([round(float(seq[1]), 2), round(float(seq[2]), 2), round(float(seq[3]), 2)])
            return polylines, circles
        if cmd == "R" and len(seq) >= 5:
            rx, ry, rw, rh = float(seq[1]), float(seq[2]), float(seq[3]), float(seq[4])
            x0, x1 = sorted((rx, rx + rw))
            y0, y1 = sorted((ry - rh, ry))
            rot_deg = float(seq[5]) if len(seq) >= 6 and isinstance(seq[5], (int, float)) else 0.0
            raw_corners = [(x0, y1), (x1, y1), (x1, y0), (x0, y0), (x0, y1)]
            if abs(rot_deg) > 1e-3:
                rcx, rcy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                rad = math.radians(rot_deg)
                ca, sa = math.cos(rad), math.sin(rad)
                corners = [
                    [
                        round(rcx + (px - rcx) * ca - (py - rcy) * sa, 2),
                        round(rcy + (px - rcx) * sa + (py - rcy) * ca, 2),
                    ]
                    for px, py in raw_corners
                ]
            else:
                corners = [[round(px, 2), round(py, 2)] for px, py in raw_corners]
            polylines.append(corners)
            return polylines, circles

    cur: list[list[float]] = []
    i = 0
    n = len(seq)
    while i < n:
        tok = seq[i]
        if isinstance(tok, (int, float)) and i + 1 < n and isinstance(seq[i + 1], (int, float)):
            cur.append([round(float(tok), 2), round(float(seq[i + 1]), 2)])
            i += 2
            continue
        if isinstance(tok, str):
            up = tok.upper()
            if up == "ARC" and i + 3 < n and cur and all(isinstance(v, (int, float)) for v in seq[i + 1 : i + 4]):
                x0, y0 = cur[-1]
                sweep = float(seq[i + 1])
                x1, y1 = float(seq[i + 2]), float(seq[i + 3])
                cur.extend(_interpolate_arc(x0, y0, sweep, x1, y1))
                i += 4
                continue
            if up == "L":
                i += 1
                continue
        i += 1

    if len(cur) >= 2:
        polylines.append(cur)
    return polylines, circles


def _parse_poly_path(raw: Any) -> tuple[list[list[list[float]]], list[list[float]]]:
    """兼容嵌套二维列表与扁平 path 列表提取线段与圆。"""
    if not isinstance(raw, list) or not raw:
        return [], []
    if isinstance(raw[0], list):
        all_lines: list[list[list[float]]] = []
        all_circles: list[list[float]] = []
        for sub in raw:
            if isinstance(sub, list):
                ls, cs = _parse_single_path_seq(sub)
                all_lines.extend(ls)
                all_circles.extend(cs)
        return all_lines, all_circles
    return _parse_single_path_seq(raw)


def _extract_footprint_dict(fp_doc: Any) -> dict[str, Any]:
    """提取单个嵌入式 FOOTPRINT 文档的焊盘、钻孔、器件实体与丝印轮廓。"""
    # 封装坐标以自身 CANVAS 原点为基准。先平移，再由各视图执行翻面和旋转。
    canvas = next((rec.body for rec in fp_doc.records
                   if rec.type == "CANVAS" and not rec.body_is_empty and rec.body), {})
    ox = float(canvas.get("originX") or 0)
    oy = float(canvas.get("originY") or 0)

    def local_path(path):
        lines, circles = _parse_poly_path(path)
        if ox or oy:
            for line in lines:
                for point in line:
                    point[0] = round(point[0] - ox, 2)
                    point[1] = round(point[1] - oy, 2)
            for circle in circles:
                circle[0] = round(circle[0] - ox, 2)
                circle[1] = round(circle[1] - oy, 2)
        return lines, circles

    pads: list[dict[str, Any]] = []
    silk_lines: list[dict[str, Any]] = []
    silk_circles: list[dict[str, Any]] = []
    bodies: list[list[list[float]]] = []
    pins_fill: list[list[list[float]]] = []
    pin1_dots: list[list[float]] = []
    npth_holes: list[list[float]] = []

    min_x, min_y = float("inf"), float("inf")
    max_x, max_y = float("-inf"), float("-inf")

    def _expand_pt(px: float, py: float) -> None:
        nonlocal min_x, min_y, max_x, max_y
        min_x = min(min_x, px)
        max_x = max(max_x, px)
        min_y = min(min_y, py)
        max_y = max(max_y, py)

    for rec in fp_doc.records:
        if rec.body_is_empty:
            continue
        b = rec.body
        if rec.type == "PAD":
            dp = b.get("defaultPad") or {}
            shape = str(dp.get("padType") or "RECT").upper()
            cx = float(b.get("centerX") or 0.0) - ox
            cy = float(b.get("centerY") or 0.0) - oy
            ang = float(b.get("padAngle") or 0.0)
            layer = int(b.get("layerId") or 1)
            raw_w = dp.get("width")
            raw_h = dp.get("height")
            w = float(raw_w) if raw_w is not None and float(raw_w) > 0 else 20.0
            h = float(raw_h) if raw_h is not None and float(raw_h) > 0 else 20.0
            radius = float(dp.get("radius") or 0.0)

            pad_entry: dict[str, Any] = {
                "num": str(b.get("num") or ""),
                "cx": round(cx, 2),
                "cy": round(cy, 2),
                "angle": round(ang, 2),
                "layer": layer,
                "shape": shape,
                "w": round(w, 2),
                "h": round(h, 2),
                "radius": round(radius, 2),
            }
            if shape == "POLYGON" and isinstance(dp.get("path"), list):
                lines, _ = local_path(dp["path"])
                if lines and lines[0]:
                    poly_pts = lines[0]
                    pad_entry["poly"] = poly_pts
                    # EasyEDA POLYGON 焊盘 path 顶点已是封装局部绝对坐标，严禁叠加 cx/cy
                    pxs = [pt[0] for pt in poly_pts]
                    pys = [pt[1] for pt in poly_pts]
                    for pt in poly_pts:
                        _expand_pt(pt[0], pt[1])
                    poly_w = max(pxs) - min(pxs)
                    poly_h = max(pys) - min(pys)
                    poly_cx = (min(pxs) + max(pxs)) / 2.0
                    poly_cy = (min(pys) + max(pys)) / 2.0
                    if raw_w is None or float(raw_w) <= 0:
                        w = max(poly_w, 1.0)
                    if raw_h is None or float(raw_h) <= 0:
                        h = max(poly_h, 1.0)
                    pad_entry["w"] = round(w, 2)
                    pad_entry["h"] = round(h, 2)
                    pad_entry["cx"] = round(poly_cx, 2)
                    pad_entry["cy"] = round(poly_cy, 2)
                else:
                    half = max(w, h) / 2.0
                    _expand_pt(cx - half, cy - half)
                    _expand_pt(cx + half, cy + half)
            else:
                half = max(w, h) / 2.0
                _expand_pt(cx - half, cy - half)
                _expand_pt(cx + half, cy + half)

            hole = b.get("hole") or {}
            hw = float(hole.get("width") or 0.0)
            hh = float(hole.get("height") or 0.0)
            if hw > 0.0 or hh > 0.0:
                pad_entry["hole"] = {
                    "type": str(hole.get("holeType") or "ROUND").upper(),
                    "w": round(hw, 2),
                    "h": round(hh, 2),
                }
            pads.append(pad_entry)

        elif rec.type in ("POLY", "FILL"):
            layer = int(b.get("layerId") or 0)
            lines, circles = local_path(b.get("path"))
            width = float(b.get("width") or 4.0)

            for poly in lines:
                for pt in poly:
                    if layer in (1, 2, 3, 4, 12, 13, 48, 50):
                        _expand_pt(pt[0], pt[1])

            if layer in (3, 4, 13):
                for poly in lines:
                    silk_lines.append({"layer": layer, "w": round(width, 2), "pts": poly})
                for c in circles:
                    silk_circles.append({"layer": layer, "w": round(width, 2), "cx": c[0], "cy": c[1], "r": c[2]})
            elif layer == 48:
                bodies.extend(lines)
            elif layer in (50, 51):
                pins_fill.extend(lines)
            elif layer == 49:
                pin1_dots.extend(circles)
            elif layer == 12:
                npth_holes.extend(circles)

    if min_x == float("inf"):
        min_x, min_y, max_x, max_y = -25.0, -25.0, 25.0, 25.0

    # 若原封装缺少 layer 48 本体轮廓，围绕真实焊盘中心 (mid_x, mid_y) 生成兜底贴片封装黑块
    if not bodies and len(pads) >= 2:
        xs = [p["cx"] for p in pads]
        ys = [p["cy"] for p in pads]
        mid_x = (min(xs) + max(xs)) / 2.0
        mid_y = (min(ys) + max(ys)) / 2.0
        span_x = max(xs) - min(xs)
        span_y = max(ys) - min(ys)
        if span_x >= span_y and span_x > 10:
            bx0, bx1 = mid_x - span_x * 0.36, mid_x + span_x * 0.36
            by0, by1 = mid_y - (pads[0]["h"] * 0.42), mid_y + (pads[0]["h"] * 0.42)
            bodies.append([[round(bx0, 1), round(by0, 1)], [round(bx1, 1), round(by0, 1)], [round(bx1, 1), round(by1, 1)], [round(bx0, 1), round(by1, 1)]])
        elif span_y > 10:
            by0, by1 = mid_y - span_y * 0.36, mid_y + span_y * 0.36
            bx0, bx1 = mid_x - (pads[0]["w"] * 0.42), mid_x + (pads[0]["w"] * 0.42)
            bodies.append([[round(bx0, 1), round(by0, 1)], [round(bx1, 1), round(by0, 1)], [round(bx1, 1), round(by1, 1)], [round(bx0, 1), round(by1, 1)]])

    return {
        "origin": [ox, oy],
        "bbox": [round(min_x, 2), round(min_y, 2), round(max_x, 2), round(max_y, 2)],
        "pads": pads,
        "silk_lines": silk_lines,
        "silk_circles": silk_circles,
        "bodies": bodies,
        "pins": pins_fill,
        "pin1_dots": pin1_dots,
        "npth": npth_holes,
    }


def extract_pcb_render_data(project: ProjectModel) -> dict[str, Any]:
    """提取精确可微渲染级的全部 PCB 封装、真实线宽导线、过孔、丝印文本与铺铜区。"""
    footprints: dict[str, Any] = {}
    comp_fp_map: dict[str, str] = {}
    comp_des_visible: dict[str, dict[str, Any]] = {}
    strings: list[dict[str, Any]] = []
    pours: list[dict[str, Any]] = []
    tracks_detailed: dict[str, list[list[Any]]] = {}

    if project.pcb_files and Path(project.pcb_files[0]).exists():
        docs = parse_container_file(project.pcb_files[0])
        for d in docs:
            if d.doc_type == "FOOTPRINT" and d.uuid:
                footprints[d.uuid] = _extract_footprint_dict(d)

        main_pcb = next((d for d in docs if d.doc_type == "PCB"), None)
        if main_pcb is not None:
            attrs_by_parent: dict[str, dict[str, Any]] = {}
            for rec in main_pcb.records:
                b = rec.body
                if not b or rec.body_is_empty:
                    continue
                if rec.type == "ATTR":
                    pid = b.get("parentId")
                    if pid:
                        attrs_by_parent.setdefault(str(pid), {})[str(b.get("key") or "")] = b
                elif rec.type == "STRING":
                    txt = str(b.get("text") or "").strip()
                    if txt:
                        strings.append(
                            {
                                "x": round(float(b.get("x") or 0.0), 2),
                                "y": round(float(b.get("y") or 0.0), 2),
                                "text": txt,
                                "font_size": round(float(b.get("fontSize") or 40.0), 1),
                                "angle": round(float(b.get("angle") or 0.0), 1),
                                "layer": int(b.get("layerId") or 3),
                            }
                        )
                elif rec.type == "POUR":
                    lines, _ = _parse_poly_path(b.get("path"))
                    if lines:
                        pours.append(
                            {
                                "layer": int(b.get("layerId") or 1),
                                "net": str(b.get("netName") or ""),
                                "pts": lines[0],
                            }
                        )

            for rec in main_pcb.records:
                if rec.type != "COMPONENT" or not rec.id or rec.body_is_empty:
                    continue
                att = attrs_by_parent.get(rec.id, {})
                fp_attr = att.get("Footprint")
                des_attr = att.get("Designator")
                des = str(des_attr.get("value") or "") if isinstance(des_attr, dict) else ""
                fp_uuid = str(fp_attr.get("value") or "") if isinstance(fp_attr, dict) else ""
                if des:
                    if fp_uuid:
                        comp_fp_map[des] = fp_uuid
                    if isinstance(des_attr, dict) and des_attr.get("x") is not None and des_attr.get("y") is not None:
                        comp_des_visible[des] = {
                            "x": round(float(des_attr["x"]), 2),
                            "y": round(float(des_attr["y"]), 2),
                            "size": round(float(des_attr.get("fontSize") or 36.0), 1),
                            "angle": round(float(des_attr.get("angle") or 0.0), 1),
                            "visible": bool(des_attr.get("valueVisible", True)),
                        }

    # 直接复用已过滤过空/删除记录的 project.pcb_tracks（避免纳入 {} 废弃占位记录）
    for tr in project.pcb_tracks:
        tracks_detailed.setdefault(str(tr.layer_id), []).append(
            [
                round(tr.start_x, 2),
                round(tr.start_y, 2),
                round(tr.end_x, 2),
                round(tr.end_y, 2),
                round(tr.width, 2),
                tr.net_name,
            ]
        )

    vias_detailed = [
        [round(v.center_x, 2), round(v.center_y, 2), round(v.via_diameter, 2), round(v.hole_diameter, 2), v.net_name]
        for v in project.pcb_vias
    ]

    # 器件关联全部网络与非全局信号网络，供交互高亮铜皮使用
    global_power = {
        "GND",
        "AGND",
        "DGND",
        "PGND",
        "VCC",
        "VDD",
        "VBUS",
        "3V3",
        "+3V3",
        "3.3V",
        "5V",
        "+5V",
        "+12V",
        "VIN",
        "VBAT",
        "5V_USB",
        "BAT_P",
        "BAT_N",
        "VCC_SYS",
    }
    comp_signal_nets: dict[str, list[str]] = {}
    for pn in project.pad_nets:
        if pn.designator and pn.net_name and pn.net_name.upper() not in global_power:
            arr = comp_signal_nets.setdefault(pn.designator, [])
            if pn.net_name not in arr:
                arr.append(pn.net_name)

    # 统计板内有效铜皮信号层数（准确区分 2/4/6/8 层）
    copper_layers = {int(lid) for lid in tracks_detailed.keys() if lid.isdigit() and int(lid) in (1, 2, 15, 16, 17, 18, 19, 20)}
    for p in pours:
        lid = int(p.get("layer") or 1)
        if lid in (1, 2, 15, 16, 17, 18, 19, 20):
            copper_layers.add(lid)
    inner_layers = [l for l in copper_layers if l >= 15]
    if inner_layers:
        max_inner = max(inner_layers)
        if max_inner >= 19:
            board_layers_count = 8
        elif max_inner >= 17:
            board_layers_count = 6
        else:
            board_layers_count = 4
    else:
        board_layers_count = 2

    return {
        "footprints": footprints,
        "component_fp_uuids": comp_fp_map,
        "component_labels": comp_des_visible,
        "component_signal_nets": comp_signal_nets,
        "tracks_detailed": tracks_detailed,
        "vias_detailed": vias_detailed,
        "strings": strings,
        "pours": pours,
        "board_layers_count": board_layers_count,
    }
