"""EPRJ3-ECO-Pilot 交互式硬件 ECO 监控台 FastAPI 服务端。"""

from __future__ import annotations

import json
import queue
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.cases import CaseSpec, discover_cases
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, LcedaCliError, find_lceda_executable
from eprj3_eco_pilot.graph import (
    audit_bom_and_supply_chain,
    compute_impact_subgraph,
    suggest_constraint_locks,
)
from eprj3_eco_pilot.llm_client import BUILTIN_PROVIDERS, UnifiedLLMClient
from eprj3_eco_pilot.models import ProjectModel
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.signoff import run_hardware_signoff
from eprj3_eco_pilot.web.pcb_geometry import extract_pcb_render_data

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"
REPO_ROOT = Path(__file__).resolve().parents[3]


class EcoRunPayload(BaseModel):
    """前端或 API 调用多 Agent ECO 流水线的请求载荷。"""

    case_id: str | None = None
    project_dir: str | None = None
    instruction: str
    target_designators: list[str] = Field(default_factory=list)
    hops: int = 1
    provider: str = "deterministic"
    model: str | None = None
    custom_api_key: str | None = None
    custom_base_url: str | None = None
    live_eda: bool = False
    keep_window_open: bool = True
    lock_board_outline: bool = True


def _extract_board_bounds(project: ProjectModel) -> dict[str, Any]:
    """根据 EasyEDA 矩形板框 ['R', x, y, w, h, rot, radius]（Y 轴向上且前两项为左上角）提取准确包围盒。"""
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
            pts: list[list[float]] = []
            i = 0
            while i < len(path):
                item = path[i]
                if isinstance(item, (int, float)) and i + 1 < len(path) and isinstance(path[i + 1], (int, float)):
                    pts.append([float(item), float(path[i + 1])])
                    i += 2
                    continue
                if isinstance(item, list) and len(item) >= 2 and all(isinstance(v, (int, float)) for v in item[:2]):
                    pts.append([float(item[0]), float(item[1])])
                i += 1
            if pts:
                polygons.append(pts)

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


def create_app(
    examples_dir: Path | None = None,
    work_root: Path | None = None,
    benchmark_json_path: Path | None = None,
) -> FastAPI:
    """构建配置完整的 EPRJ3-ECO-Pilot v2.0 Web Studio 应用。"""
    app = FastAPI(title="EPRJ3-ECO-Pilot Studio v2.1", version="2.1.0")
    ex_dir = (examples_dir or (REPO_ROOT / "examples")).resolve()
    studio_work = (work_root or (REPO_ROOT / "runs" / "studio")).resolve()
    bench_path = (benchmark_json_path or (REPO_ROOT / "eval" / "benchmark_results.json")).resolve()

    project_cache: dict[str, ProjectModel] = {}
    render_cache: dict[str, dict[str, Any]] = {}

    def _get_cases_map() -> dict[str, CaseSpec]:
        return {c.case_id: c for c in discover_cases(ex_dir)}

    def _resolve_project_dir(case_id: str | None, project_dir: str | None) -> Path:
        cases_map = _get_cases_map()
        if case_id:
            if case_id not in cases_map:
                raise HTTPException(status_code=404, detail=f"未找到测试用例: {case_id}")
            return cases_map[case_id].project_dir
        if project_dir:
            p = Path(project_dir).resolve()
            if not p.exists() or not p.is_dir():
                raise HTTPException(status_code=404, detail=f"工程目录不存在: {project_dir}")
            return p
        first = next(iter(cases_map.values()), None)
        if first is None:
            raise HTTPException(status_code=404, detail="未传 case_id/project_dir 且 examples 目录为空")
        return first.project_dir

    def _load_cached(proj_dir: Path) -> ProjectModel:
        key = str(proj_dir.resolve())
        if key not in project_cache:
            project_cache[key] = load_project(proj_dir)
        return project_cache[key]

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        if not STATIC_INDEX.exists():
            raise HTTPException(status_code=500, detail="前端静态页面 static/index.html 缺失")
        return HTMLResponse(content=STATIC_INDEX.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        exe = find_lceda_executable()
        doctor_info: dict[str, Any] | None = None
        if exe is not None:
            try:
                doctor_info = LcedaCliBridge(executable=exe).doctor()
            except Exception as exc:
                doctor_info = {"error": str(exc)}
        return {
            "ok": True,
            "version": "2.1.0",
            "lceda_available": exe is not None,
            "lceda_executable": str(exe) if exe else None,
            "lceda_doctor": doctor_info,
            "cases_count": len(discover_cases(ex_dir)),
        }

    @app.get("/api/cases")
    def api_cases() -> dict[str, Any]:
        cases = discover_cases(ex_dir)
        items: list[dict[str, Any]] = []
        for c in cases:
            stats: dict[str, Any] = {}
            try:
                proj = _load_cached(c.project_dir)
                bom = audit_bom_and_supply_chain(proj)
                so = run_hardware_signoff(proj)
                stats = {
                    "project_name": proj.name,
                    "sch_parts": sum(1 for s in proj.sch_components if not s.is_power_or_port and s.designator),
                    "pcb_parts": len(proj.pcb_components),
                    "nets": len(proj.nets),
                    "tracks": len(proj.pcb_tracks),
                    "vias": len(proj.pcb_vias),
                    "basic_refs": bom.basic_part_refs,
                    "extended_refs": bom.extended_part_refs,
                    "extended_fee_rmb": bom.estimated_extended_fee_rmb,
                    "health_score": so.health_score,
                    "critical_count": so.critical_count,
                    "potential_savings_rmb": so.total_potential_savings_rmb,
                }
            except Exception as exc:
                stats = {"error": str(exc)}
            items.append(
                {
                    **c.model_dump(mode="json"),
                    "stats": stats,
                }
            )
        return {"cases": items}

    @app.get("/api/project/signoff")
    def api_project_signoff(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> dict[str, Any]:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path)
        return run_hardware_signoff(proj).model_dump(mode="json")

    @app.get("/api/project/overview")
    def api_project_overview(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> dict[str, Any]:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path)
        bom = audit_bom_and_supply_chain(proj)

        sch_by_des: dict[str, Any] = {}
        for s in proj.sch_components:
            if not s.is_power_or_port and s.designator and s.designator not in sch_by_des:
                sch_by_des[s.designator] = s

        pcb_items: list[dict[str, Any]] = []
        for c in proj.pcb_components:
            sch_c = sch_by_des.get(c.designator or "")
            pcb_items.append(
                {
                    "designator": c.designator or c.record_id,
                    "x": round(c.x, 3),
                    "y": round(c.y, 3),
                    "angle": round(c.angle, 2),
                    "layer_id": c.layer_id,
                    "footprint": c.footprint or (sch_c.footprint_name if sch_c else None) or "",
                    "value": (sch_c.value if sch_c else None) or c.device_name or "",
                    "lcsc_part": (sch_c.lcsc_part if sch_c else None) or "",
                    "jlcpcb_part_class": (sch_c.jlcpcb_part_class if sch_c else None) or "Unknown",
                }
            )

        tracks_by_layer: dict[int, list[list[float]]] = {}
        for tr in proj.pcb_tracks:
            tracks_by_layer.setdefault(tr.layer_id, []).append(
                [round(tr.start_x, 2), round(tr.start_y, 2), round(tr.end_x, 2), round(tr.end_y, 2)]
            )

        vias = [[round(v.center_x, 2), round(v.center_y, 2), round(v.via_diameter, 2)] for v in proj.pcb_vias]
        bounds = _extract_board_bounds(proj)
        cache_key = str(proj_path.resolve())
        if cache_key not in render_cache:
            render_cache[cache_key] = extract_pcb_render_data(proj)

        return {
            "project_name": proj.name,
            "project_dir": str(proj_path),
            "sch_parts_count": len(sch_by_des),
            "pcb_parts_count": len(proj.pcb_components),
            "nets_count": len(proj.nets),
            "tracks_count": len(proj.pcb_tracks),
            "vias_count": len(proj.pcb_vias),
            "bounds": bounds,
            "pcb_components": pcb_items,
            "tracks_by_layer": {str(k): v for k, v in sorted(tracks_by_layer.items())},
            "vias": vias,
            "bom": bom.model_dump(mode="json"),
            "render_data": render_cache[cache_key],
        }

    @app.get("/api/project/impact")
    def api_project_impact(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
        targets: str = Query(default="R1"),
        hops: int = Query(default=1, ge=0, le=3),
    ) -> dict[str, Any]:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path)
        target_list = [x.strip() for x in targets.split(",") if x.strip()]
        if not target_list:
            raise HTTPException(status_code=400, detail="targets 不能为空")

        impact = compute_impact_subgraph(proj, target_list, hops=hops, ignore_power_nets=True)
        lock = suggest_constraint_locks(proj, impact, lock_untouched=True)

        affected_set = set(impact.affected_designators)
        target_set = set(impact.target_designators)
        sig_nets = set(impact.affected_signal_nets)
        pwr_nets = set(impact.ignored_global_nets)

        nodes: list[dict[str, str]] = []
        for d in impact.affected_designators:
            nodes.append(
                {
                    "id": f"comp:{d}",
                    "label": d,
                    "role": "target" if d in target_set else "neighbor",
                }
            )
        for n in impact.affected_signal_nets:
            nodes.append({"id": f"net:{n}", "label": n, "role": "net"})
        for pn in impact.ignored_global_nets:
            nodes.append({"id": f"pwr:{pn}", "label": pn, "role": "power_net"})

        seen_edges: set[tuple[str, str, str]] = set()
        edges: list[dict[str, str]] = []
        for p in proj.pad_nets:
            if not p.designator or p.designator not in affected_set:
                continue
            if p.net_name in sig_nets:
                key = (f"comp:{p.designator}", f"net:{p.net_name}", "signal")
                if key not in seen_edges:
                    seen_edges.add(key)
                    edges.append({"source": key[0], "target": key[1], "kind": "signal"})
            elif p.net_name in pwr_nets and p.designator in target_set:
                key = (f"comp:{p.designator}", f"pwr:{p.net_name}", "isolated_power")
                if key not in seen_edges:
                    seen_edges.add(key)
                    edges.append({"source": key[0], "target": key[1], "kind": "isolated_power"})

        return {
            "impact": impact.model_dump(mode="json"),
            "constraint_lock": lock.model_dump(mode="json"),
            "graph": {"nodes": nodes, "edges": edges},
        }

    def _build_eco_request(payload: EcoRunPayload) -> EcoRequest:
        proj_path = _resolve_project_dir(payload.case_id, payload.project_dir)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        run_tag = payload.case_id or proj_path.name
        work_dir = studio_work / f"{run_tag}_{stamp}" / "work"
        out_dir = studio_work / f"{run_tag}_{stamp}" / "out"
        return EcoRequest(
            project_dir=proj_path,
            instruction=payload.instruction,
            target_designators=payload.target_designators,
            hops=payload.hops,
            provider=payload.provider,
            model=payload.model,
            api_key=payload.custom_api_key,
            base_url=payload.custom_base_url,
            lock_board_outline=payload.lock_board_outline,
            live_eda=payload.live_eda,
            keep_window_open=payload.keep_window_open,
            work_dir=work_dir,
            out_dir=out_dir,
        )

    @app.post("/api/eco/run")
    def api_eco_run(payload: EcoRunPayload) -> dict[str, Any]:
        req = _build_eco_request(payload)
        orch = EcoMultiAgentOrchestrator()
        res = orch.run(req)
        return res.model_dump(mode="json")

    @app.post("/api/eco/stream")
    def api_eco_stream(payload: EcoRunPayload) -> StreamingResponse:
        req = _build_eco_request(payload)
        q: queue.Queue[tuple[str, Any] | None] = queue.Queue()

        def _worker() -> None:
            try:
                orch = EcoMultiAgentOrchestrator()
                res = orch.run(
                    req,
                    on_event=lambda evt: q.put(("agent_event", evt.model_dump(mode="json"))),
                )
                q.put(("result", res.model_dump(mode="json")))
            except Exception as exc:
                q.put(("error", {"message": str(exc)}))
            finally:
                q.put(None)

        threading.Thread(target=_worker, daemon=True).start()

        def _gen():
            while True:
                item = q.get()
                if item is None:
                    break
                ev_name, data = item
                yield f"event: {ev_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/providers")
    def api_providers() -> dict[str, Any]:
        items = []
        for spec in BUILTIN_PROVIDERS:
            client = UnifiedLLMClient(provider_id=spec.id)
            items.append(
                {
                    "id": spec.id,
                    "vendor": spec.vendor,
                    "default_model": spec.default_model,
                    "env_key": spec.env_key,
                    "requires_api_key": spec.requires_api_key,
                    "configured": client.is_configured(),
                    "notes": spec.notes,
                }
            )
        return {"providers": items}

    @app.get("/api/benchmark")
    def api_benchmark() -> dict[str, Any]:
        if bench_path.exists():
            return json.loads(bench_path.read_text(encoding="utf-8"))
        return {"generated_at": None, "total_cases": len(discover_cases(ex_dir)), "rows": []}

    @app.post("/api/eda/activate")
    def api_eda_activate() -> dict[str, Any]:
        try:
            bridge = LcedaCliBridge()
            res = bridge.activate()
            return {"ok": True, "result": res}
        except (FileNotFoundError, LcedaCliError) as exc:
            raise HTTPException(status_code=503, detail=f"桌面嘉立创EDA客户端置顶失败: {exc}") from exc

    return app
