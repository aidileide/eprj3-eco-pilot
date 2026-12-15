"""EPRJ3-ECO-Pilot 交互式硬件 ECO 监控台 FastAPI 服务端。"""

from __future__ import annotations

from collections import OrderedDict
import io
import json
import queue
import re
import secrets
import threading
import time
from urllib.parse import urlparse
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.agents.orchestrator import build_semantic_review_context
from eprj3_eco_pilot.agents.planner_agent import answer_circuit_question, plan_order_with_llm
from eprj3_eco_pilot.agents.schemas import EcoAction
from eprj3_eco_pilot.cases import CaseSpec, discover_cases
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, LcedaCliError, find_lceda_executable
from eprj3_eco_pilot.export_pack import (
    material_review,
    generate_jlcpcb_bom_csv,
    generate_jlcpcb_cpl_csv,
    generate_signoff_html_report,
)
from eprj3_eco_pilot.graph import (
    _normalize_jlcpcb_class,
    audit_bom_and_supply_chain,
    compare_designators,
    compute_impact_subgraph,
    DEFAULT_SETUP_FEE_RMB,
    setup_quote,
    suggest_constraint_locks,
)
from eprj3_eco_pilot.llm_client import BUILTIN_PROVIDERS, UnifiedLLMClient
from eprj3_eco_pilot.mcp_server import build_mcp_config_dict
from eprj3_eco_pilot.models import ProjectModel
from eprj3_eco_pilot.parser import load_project, load_project_with_pcb_documents
from eprj3_eco_pilot.pcb_dfm import extract_board_bounds, run_pcb_dfm_audit
from eprj3_eco_pilot.divider import divider, parse_goal
from eprj3_eco_pilot.discovery import discover_dividers
from eprj3_eco_pilot.divider_dc import ADCRequest, DCRequest, plan_dc
from eprj3_eco_pilot.signoff import run_hardware_signoff
from eprj3_eco_pilot.review import replay_case5
from eprj3_eco_pilot.web.pcb_geometry import extract_pcb_render_data
from eprj3_eco_pilot.web.studio_http import StudioGZipMiddleware, studio_asset_response

STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"
VENDOR_VIEWER_HTML = Path(__file__).resolve().parent / "static" / "vendor" / "easyeda-viewer.html"
REPO_ROOT = Path(__file__).resolve().parents[3]
_HEX_UUID_RE = re.compile(r"^[0-9a-f]{16,32}$", re.I)
_EXCLUDED_WALK_DIRS = frozenset({"runs", ".git", "snapshots"})
_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.I)
_SECRET_TOKEN_RE = re.compile(
    r"(?i)(?:bearer\s+[A-Za-z0-9._\-/+=]{6,}|sk-[A-Za-z0-9._\-]{6,}|api[_-]?key\s*[=:]\s*[^\s,'\";]+)"
)
_BUILTIN_HOSTS = frozenset(
    urlparse(spec.base_url).netloc.lower() for spec in BUILTIN_PROVIDERS if spec.base_url
)


class _BoundedCache:
    """线程外部加锁使用的有界 LRU 字典，避免长时间运行导致内存无限增长。"""

    def __init__(self, maxsize: int = 64) -> None:
        self._maxsize = max(1, maxsize)
        self._data: OrderedDict[str, Any] = OrderedDict()

    def get(self, key: str, default: Any = None) -> Any:
        if key not in self._data:
            return default
        self._data.move_to_end(key)
        return self._data[key]

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value
        self._data.move_to_end(key)
        while len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    def pop(self, key: str, default: Any = None) -> Any:
        return self._data.pop(key, default)


def _redact_sensitive_text(
    raw: str,
    *,
    extra_secrets: tuple[str | None, ...] = (),
    allow_urls: tuple[str | None, ...] = (),
) -> str:
    """脱敏报错或探测响应中的私有中转站域名、Bearer 令牌与 API Key，防止向前端泄漏凭据。"""
    text = str(raw or "")
    allowed_hosts = set(_BUILTIN_HOSTS)
    for u in allow_urls:
        if u:
            host = urlparse(str(u).strip()).netloc.lower()
            if host:
                allowed_hosts.add(host)

    for secret in extra_secrets:
        s = (secret or "").strip()
        if len(s) >= 6:
            text = text.replace(s, "[REDACTED]")
            stripped = s.rstrip("/")
            if stripped and stripped != s:
                text = text.replace(stripped, "[REDACTED]")

    text = _SECRET_TOKEN_RE.sub("[REDACTED]", text)

    def _mask_url(match: re.Match[str]) -> str:
        full = match.group(0)
        parsed = urlparse(full)
        host = parsed.netloc.lower()
        if host and host in allowed_hosts:
            return full
        return f"{parsed.scheme}://[REDACTED_ENDPOINT]"

    return _URL_RE.sub(_mask_url, text)


class LocalInspectPayload(BaseModel):
    """校验并加载任意本机 `.eprj3` 工程目录的请求载荷。"""

    project_dir: str = Field(..., min_length=1, max_length=1024)

    @field_validator("project_dir")
    @classmethod
    def _validate_project_dir(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("project_dir 不能为空")
        return v


class DCWebRequest(DCRequest):
    case_id: str | None = Field(default=None, max_length=256)
    project_dir: str | None = Field(default=None, max_length=1024)


class ADCWebRequest(ADCRequest):
    case_id: str | None = Field(default=None, max_length=256)
    project_dir: str | None = Field(default=None, max_length=1024)


class OrderLlmPlanPayload(ADCWebRequest):
    """工作单真大模型自主规划与独立物理复算的请求载荷。"""

    provider: str = "deepseek"
    model: str | None = None
    custom_api_key: str | None = Field(default=None, repr=False)
    custom_base_url: str | None = None
    goal_note: str | None = Field(default=None, max_length=1000)


class EcoRunPayload(BaseModel):
    """前端或 API 调用多 Agent ECO 流水线的请求载荷。"""

    case_id: str | None = Field(default=None, max_length=256)
    project_dir: str | None = Field(default=None, max_length=1024)
    instruction: str = Field(..., min_length=1, max_length=4000)
    target_designators: list[str] = Field(default_factory=list, max_length=100)
    hops: int = Field(default=1, ge=0, le=3)
    provider: str = "deterministic"
    model: str | None = None
    custom_api_key: str | None = Field(default=None, repr=False)
    custom_base_url: str | None = None
    live_eda: bool = False
    keep_window_open: bool = True
    lock_board_outline: bool = True

    @field_validator("instruction")
    @classmethod
    def _validate_instruction(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("instruction 不能为空")
        return v


class LlmTestPayload(BaseModel):
    """测试单家大模型或中转站接口连通性的请求载荷。"""

    provider: str = "deepseek"
    model: str | None = None
    custom_api_key: str | None = Field(default=None, repr=False)
    custom_base_url: str | None = None


class AiReviewPayload(BaseModel):
    """触发只读方向 9 AI 深度电路语义审图的请求载荷。"""

    case_id: str | None = Field(default=None, max_length=256)
    project_dir: str | None = Field(default=None, max_length=1024)
    provider: str = "deepseek"
    model: str | None = None
    custom_api_key: str | None = Field(default=None, repr=False)
    custom_base_url: str | None = None


class AskCircuitPayload(BaseModel):
    """触发只读交互式硬件电路顾问问答的请求载荷。"""

    case_id: str | None = Field(default=None, max_length=256)
    project_dir: str | None = Field(default=None, max_length=1024)
    question: str = Field(..., min_length=1, max_length=4000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=30)
    provider: str = "deterministic"
    model: str | None = None
    custom_api_key: str | None = Field(default=None, repr=False)
    custom_base_url: str | None = None

    @field_validator("question")
    @classmethod
    def _validate_question(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("question 不能为空")
        return v

    @field_validator("history")
    @classmethod
    def _sanitize_history(cls, v: list[dict[str, str]]) -> list[dict[str, str]]:
        cleaned: list[dict[str, str]] = []
        for item in v[:30]:
            role = str(item.get("role") or "").strip().lower()
            content = str(item.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                cleaned.append({"role": role, "content": content[:4000]})
        return cleaned


def _extract_board_bounds(project: ProjectModel) -> dict[str, Any]:
    """委托公共板框边界计算逻辑以保持接口兼容。"""
    return extract_board_bounds(project)


def _safe_download_stem(name: str) -> str:
    """将工程名规整为纯 ASCII 文件名前缀，避免 HTTP Content-Disposition 头编码错误。"""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name or "").strip("._-")
    return cleaned or "board"


def create_app(
    examples_dir: Path | None = None,
    work_root: Path | None = None,
    benchmark_json_path: Path | None = None,
) -> FastAPI:
    """构建配置完整的 EPRJ3-ECO-Pilot v2.7 Web Studio 应用。"""
    app = FastAPI(title="EPRJ3-ECO-Pilot Studio v2.7", version="2.7.0")
    app.add_middleware(StudioGZipMiddleware, minimum_size=2048, compresslevel=3)
    ex_dir = (examples_dir or (REPO_ROOT / "examples")).resolve()
    studio_work = (work_root or (REPO_ROOT / "runs" / "studio")).resolve()
    bench_path = (benchmark_json_path or (REPO_ROOT / "eval" / "benchmark_results.json")).resolve()

    cache_lock = threading.RLock()
    project_cache = _BoundedCache(maxsize=32)
    render_cache = _BoundedCache(maxsize=32)
    last_eco_by_dir = _BoundedCache(maxsize=64)
    last_review_by_dir = _BoundedCache(maxsize=64)
    work_to_base_dir = _BoundedCache(maxsize=64)
    doctor_cache: dict[str, Any] = {"ts": 0.0, "exe": None, "info": None}

    def _get_cases_map() -> dict[str, CaseSpec]:
        return {c.case_id: c for c in discover_cases(ex_dir)}

    def _resolve_project_dir(case_id: str | None, project_dir: str | None) -> Path:
        if project_dir:
            if "\x00" in project_dir:
                raise HTTPException(status_code=400, detail="非法工程路径（含空字符）")
            try:
                raw_pd = Path(project_dir)
                if raw_pd.is_file() and raw_pd.suffix.lower() == ".eprj3":
                    raw_pd = raw_pd.parent
                p = raw_pd.resolve()
                exists_dir = p.exists() and p.is_dir()
            except (OSError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"非法工程路径: {exc}") from exc
            if not exists_dir:
                raise HTTPException(status_code=404, detail=f"工程目录不存在: {project_dir}")
            if not list(p.glob("*.eprj3")):
                raise HTTPException(status_code=400, detail=f"目录下未找到 .eprj3 索引文件: {p}")
            return p
        cases_map = _get_cases_map()
        if case_id:
            if case_id not in cases_map:
                raise HTTPException(status_code=404, detail=f"未找到测试用例: {case_id}")
            return cases_map[case_id].project_dir
        first = next(iter(cases_map.values()), None)
        if first is None:
            raise HTTPException(status_code=404, detail="未传 case_id/project_dir 且 examples 目录为空")
        return first.project_dir

    def _is_excluded_rel(rel_parts: tuple[str, ...]) -> bool:
        return any(part in _EXCLUDED_WALK_DIRS for part in rel_parts)

    def _dir_signature(proj_dir: Path) -> tuple[tuple[str, int, int], ...]:
        entries: list[tuple[str, int, int]] = []
        allowed = {".eprj3", ".esch2", ".epcb2", ".epan2"}
        for item in proj_dir.rglob("*"):
            if not item.is_file() or item.suffix.lower() not in allowed:
                continue
            rel = item.relative_to(proj_dir)
            if _is_excluded_rel(rel.parts):
                continue
            try:
                st = item.stat()
            except OSError:
                continue
            entries.append((rel.as_posix(), st.st_size, st.st_mtime_ns))
        entries.sort()
        return tuple(entries)

    def _load_cached(proj_dir: Path, *, with_render: bool = False) -> ProjectModel:
        key = str(proj_dir.resolve())
        sig = _dir_signature(proj_dir)
        with cache_lock:
            cached = project_cache.get(key)
            if cached is not None and cached[0] == sig:
                return cached[1]
        try:
            if with_render:
                loaded, docs = load_project_with_pcb_documents(proj_dir)
                rd = extract_pcb_render_data(loaded, docs=docs)
            else:
                loaded = load_project(proj_dir)
        except (json.JSONDecodeError, ValueError, UnicodeDecodeError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=f"工程文件解析失败或已损坏: {exc}") from exc
        with cache_lock:
            project_cache.set(key, (sig, loaded))
            if with_render:
                render_cache.set(key, (loaded, rd))
            else:
                render_cache.pop(key, None)
        return loaded

    def _get_render_data_cached(proj_dir: Path, proj: ProjectModel) -> dict[str, Any]:
        key = str(proj_dir.resolve())
        with cache_lock:
            cached_rd = render_cache.get(key)
            if cached_rd is not None and cached_rd[0] is proj:
                return cached_rd[1]
        rd = extract_pcb_render_data(proj)
        with cache_lock:
            current = project_cache.get(key)
            if current is not None and current[1] is proj:
                render_cache.set(key, (proj, rd))
        return rd

    def _record_eco_cache(req: EcoRequest, res: Any, dumped: dict[str, Any]) -> None:
        """仅在 PASSED 时将 ECO 结果绑定到隔离工作副本目录，严禁污染原始基线目录。"""
        work_p = getattr(res, "work_project_dir", None)
        if work_p is None or dumped.get("status") != "PASSED":
            return
        work_key = str(Path(work_p).resolve())
        base_key = str(req.project_dir.resolve())
        if work_key == base_key:
            return
        with cache_lock:
            last_eco_by_dir.set(work_key, dumped)
            work_to_base_dir.set(work_key, base_key)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> Response:
        if not STATIC_INDEX.exists():
            raise HTTPException(status_code=500, detail="前端静态页面 static/index.html 缺失")
        return studio_asset_response(request, STATIC_INDEX, "text/html")

    @app.get("/studio/{asset}")
    def studio_asset(asset: str, request: Request) -> Response:
        types = {"order.js": "text/javascript", "order.css": "text/css",
                 "review.js": "text/javascript", "studio.css": "text/css",
                 "board3d.js": "text/javascript", "three.module.min.js": "text/javascript",
                 "three-LICENSE.txt": "text/plain"}
        if asset not in types:
            raise HTTPException(status_code=404)
        return studio_asset_response(request, STATIC_INDEX.with_name(asset), types[asset])

    @app.get("/api/review/case5")
    def review_case5() -> dict[str, Any]:
        spec = _get_cases_map().get("case5-agent-semantic-eco")
        if not spec or not spec.semantic_checks:
            raise HTTPException(status_code=404, detail="当前样例集不含 Case 5")
        try:
            return replay_case5(_load_cached(spec.project_dir), spec.semantic_checks)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/project/quote")
    def project_quote(
        case_id: str | None = None,
        project_dir: str | None = None,
        unit_fen: int = Query(default=int(DEFAULT_SETUP_FEE_RMB * 100), ge=0, le=1000000),
        free: int = Query(default=0, ge=0, le=100000),
    ) -> dict[str, int]:
        proj = _load_cached(_resolve_project_dir(case_id, project_dir))
        bom = audit_bom_and_supply_chain(proj)
        so = run_hardware_signoff(proj)
        return setup_quote(bom.unique_extended_parts, len(so.cost_optimizations), unit_fen, free)

    @app.get("/vendor/easyeda-viewer.html", response_class=HTMLResponse)
    def vendor_easyeda_viewer(request: Request) -> Response:
        if not VENDOR_VIEWER_HTML.exists():
            raise HTTPException(status_code=404, detail="官方 easyeda-viewer.html 离线引擎未就绪")
        return studio_asset_response(request, VENDOR_VIEWER_HTML, "text/html")

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        exe = find_lceda_executable()
        doctor_info: dict[str, Any] | None = None
        if exe is not None:
            exe_str = str(exe)
            now_mono = time.monotonic()
            with cache_lock:
                if doctor_cache["exe"] == exe_str and (now_mono - float(doctor_cache["ts"])) < 30.0:
                    doctor_info = doctor_cache["info"]
            if doctor_info is None:
                try:
                    doctor_info = LcedaCliBridge(executable=exe).doctor()
                except Exception as exc:
                    doctor_info = {"error": str(exc)}
                with cache_lock:
                    doctor_cache["exe"] = exe_str
                    doctor_cache["ts"] = now_mono
                    doctor_cache["info"] = doctor_info
        return {
            "ok": True,
            "version": "2.7.0",
            "lceda_available": exe is not None,
            "lceda_executable": str(exe) if exe else None,
            "lceda_doctor": doctor_info,
            "viewer_available": VENDOR_VIEWER_HTML.exists(),
            "cases_count": len(discover_cases(ex_dir)),
        }

    @app.get("/api/cases")
    def api_cases() -> dict[str, Any]:
        cases = discover_cases(ex_dir)
        items: list[dict[str, Any]] = []
        for c in cases:
            stats: dict[str, Any] = {}
            try:
                proj = _load_cached(c.project_dir, with_render=True)
                bom = audit_bom_and_supply_chain(proj)
                so = run_hardware_signoff(proj)
                rd = _get_render_data_cached(c.project_dir, proj)
                stats = {
                    "project_name": proj.name,
                    "sch_parts": bom.total_parts,
                    "pcb_parts": len(proj.pcb_components),
                    "nets": len(proj.nets),
                    "tracks": len(proj.pcb_tracks),
                    "vias": len(proj.pcb_vias),
                    "layers_count": rd.get("board_layers_count", 2),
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

    @app.post("/api/project/inspect-local")
    def api_inspect_local(payload: LocalInspectPayload) -> dict[str, Any]:
        proj_path = _resolve_project_dir(None, payload.project_dir)
        proj = _load_cached(proj_path, with_render=True)
        bom = audit_bom_and_supply_chain(proj)
        so = run_hardware_signoff(proj)
        crit_targets = sorted({d for f in so.findings if f.severity == "CRITICAL" for d in f.designators})
        opt_targets = sorted({d for c in so.cost_optimizations for d in c.designators})
        first_sch = next((s.designator for s in proj.sch_components if not s.is_power_or_port and s.designator), None)
        first_pcb = proj.pcb_components[0].designator if proj.pcb_components else None
        default_targets = (crit_targets or opt_targets or ([first_sch] if first_sch else []) or ([first_pcb] if first_pcb else []) or ["R1"])[:6]
        if so.critical_count > 0 or so.total_potential_savings_rmb > 0:
            default_inst = (
                f"投产前排雷与降本自愈：修复 {so.critical_count} 项 DRC 漏报致命雷并将可替换扩展库阻容"
                f"平替为嘉立创基础库（预计省 ¥{so.total_potential_savings_rmb:.0f}），锁定全板 PCB 零漂移"
            )
        else:
            default_inst = f"全面审计本地工程 {proj.name}：生成 1-hop 影响子图并盘点 BOM 供应链扩展费（只读不修改）"
        return {
            "ok": True,
            "project_dir": str(proj_path),
            "project_name": proj.name,
            "sch_parts": bom.total_parts,
            "pcb_parts": len(proj.pcb_components),
            "nets": len(proj.nets),
            "tracks": len(proj.pcb_tracks),
            "vias": len(proj.pcb_vias),
            "health_score": so.health_score,
            "critical_count": so.critical_count,
            "potential_savings_rmb": so.total_potential_savings_rmb,
            "default_targets": default_targets,
            "default_instruction": default_inst,
        }

    @app.get("/api/project/archive.zip")
    def api_project_archive(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> Response:
        proj_path = _resolve_project_dir(case_id, project_dir)
        allowed_exts = {".eprj3", ".esch2", ".epcb2", ".epan2", ".ecfg", ".evar", ".elib", ".elibz2"}
        buf = io.BytesIO()
        root_prefix = proj_path.name or "board"
        safe_zip_stem = _safe_download_stem(root_prefix)
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(proj_path.rglob("*")):
                if not item.is_file():
                    continue
                if item.suffix.lower() not in allowed_exts:
                    continue
                rel_path = item.relative_to(proj_path)
                if _is_excluded_rel(rel_path.parts):
                    continue
                rel = rel_path.as_posix()
                zf.write(item, arcname=f"{root_prefix}/{rel}")
        return Response(
            content=buf.getvalue(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'inline; filename="{safe_zip_stem}.zip"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/project/divider/adc")
    def api_divider_adc(payload: ADCWebRequest) -> dict[str, Any]:
        project = _load_cached(_resolve_project_dir(payload.case_id, payload.project_dir))
        try:
            return plan_dc(project, ADCRequest.model_validate(payload.model_dump(include=set(ADCRequest.model_fields))))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/project/divider/dc")
    def api_divider_dc(payload: DCWebRequest) -> dict[str, Any]:
        project = _load_cached(_resolve_project_dir(payload.case_id, payload.project_dir))
        try:
            return plan_dc(project, DCRequest.model_validate(payload.model_dump(include=set(DCRequest.model_fields))))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/project/divider")
    def api_divider(payload: EcoRunPayload) -> dict[str, Any]:
        goal = parse_goal(payload.instruction)
        if not goal:
            raise HTTPException(status_code=400, detail="请输入有效的网络、电压和偏差")
        project = _load_cached(_resolve_project_dir(payload.case_id, payload.project_dir))
        try:
            return divider(project, goal)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/project/signoff")
    def api_project_signoff(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> dict[str, Any]:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path)
        return run_hardware_signoff(proj).model_dump(mode="json")

    @app.get("/api/project/dfm")
    def api_project_dfm(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> dict[str, Any]:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path)
        return run_pcb_dfm_audit(proj).model_dump(mode="json")

    @app.get("/api/project/export/bom.csv")
    def api_export_bom_csv(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> Response:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path)
        stem = _safe_download_stem(proj.name)
        return Response(
            content=generate_jlcpcb_bom_csv(proj).encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{stem}_jlcpcb_bom.csv"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/project/export/cpl.csv")
    def api_export_cpl_csv(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> Response:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path)
        stem = _safe_download_stem(proj.name)
        return Response(
            content=generate_jlcpcb_cpl_csv(proj).encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{stem}_jlcpcb_cpl.csv"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/project/export/report.html")
    def api_export_report_html(
        unit_fen: int = Query(default=int(DEFAULT_SETUP_FEE_RMB * 100), ge=0, le=1000000),
        free: int = Query(default=0, ge=0, le=100000),
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> Response:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path)
        stem = _safe_download_stem(proj.name)
        dir_key = str(proj_path.resolve())
        with cache_lock:
            eco_res = last_eco_by_dir.get(dir_key)
            ai_rev = last_review_by_dir.get(dir_key)
            if ai_rev is None and not (isinstance(eco_res, dict) and eco_res.get("ai_review")):
                base_key = work_to_base_dir.get(dir_key)
                if base_key:
                    ai_rev = last_review_by_dir.get(base_key)
        return Response(
            content=generate_signoff_html_report(proj, eco_result=eco_res, ai_review=ai_rev, unit_fen=unit_fen, free=free).encode("utf-8"),
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{stem}_signoff_report.html"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/project/overview")
    def api_project_overview(
        case_id: str | None = Query(default=None),
        project_dir: str | None = Query(default=None),
    ) -> dict[str, Any]:
        proj_path = _resolve_project_dir(case_id, project_dir)
        proj = _load_cached(proj_path, with_render=True)
        bom = audit_bom_and_supply_chain(proj)

        sch_by_des: dict[str, Any] = {}
        for s in proj.sch_components:
            if not s.is_power_or_port and s.designator and s.designator not in sch_by_des:
                sch_by_des[s.designator] = s

        nets_by_des: dict[str, list[str]] = {}
        for pn in proj.pad_nets:
            if pn.designator and pn.net_name:
                lst = nets_by_des.setdefault(pn.designator, [])
                if pn.net_name not in lst:
                    lst.append(pn.net_name)

        pcb_items: list[dict[str, Any]] = []
        for c in proj.pcb_components:
            sch_c = sch_by_des.get(c.designator or "")
            raw_fp = sch_c.footprint_name if sch_c else None
            if raw_fp and _HEX_UUID_RE.match(raw_fp):
                raw_fp = None
            pcb_fp = c.footprint if (c.footprint and not _HEX_UUID_RE.match(c.footprint)) else None
            fp_label = raw_fp or pcb_fp or c.footprint or ""
            pcb_items.append(
                {
                    "designator": c.designator or c.record_id,
                    "x": round(c.x, 3),
                    "y": round(c.y, 3),
                    "angle": round(c.angle, 2),
                    "layer_id": c.layer_id,
                    "footprint": fp_label,
                    "value": (sch_c.value if sch_c else None) or c.device_name or "",
                    "lcsc_part": (sch_c.lcsc_part if sch_c else None) or "",
                    "manufacturer_part": (sch_c.manufacturer_part if sch_c else None) or "",
                    "description": (sch_c.description if sch_c else None) or "",
                    "jlcpcb_part_class": _normalize_jlcpcb_class(sch_c.jlcpcb_part_class if sch_c else None),
                    "nets": nets_by_des.get(c.designator or "", []),
                }
            )

        tracks_by_layer: dict[int, list[list[float]]] = {}
        for tr in proj.pcb_tracks:
            tracks_by_layer.setdefault(tr.layer_id, []).append(
                [round(tr.start_x, 2), round(tr.start_y, 2), round(tr.end_x, 2), round(tr.end_y, 2)]
            )

        vias = [[round(v.center_x, 2), round(v.center_y, 2), round(v.via_diameter, 2)] for v in proj.pcb_vias]
        bounds = _extract_board_bounds(proj)
        rd = _get_render_data_cached(proj_path, proj)

        return {
            "project_name": proj.name,
            "project_dir": str(proj_path),
            "primary_sch_files": [f.relative_to(proj.root_dir).as_posix() for f in proj.sch_files],
            "primary_pcb_file": proj.pcb_files[0].relative_to(proj.root_dir).as_posix() if proj.pcb_files else None,
            "layers_count": rd.get("board_layers_count", 2),
            "board_width_mm": round(bounds["width"] * 0.0254, 2),
            "board_height_mm": round(bounds["height"] * 0.0254, 2),
            "designator_check": compare_designators(proj),
            "sch_parts_count": bom.total_parts,
            "pcb_parts_count": len(proj.pcb_components),
            "nets_count": len(proj.nets),
            "tracks_count": len(proj.pcb_tracks),
            "vias_count": len(proj.pcb_vias),
            "bounds": bounds,
            "pcb_components": pcb_items,
            "divider_scan": discover_dividers(proj),
            "material_review": material_review(proj),
            "tracks_by_layer": {str(k): v for k, v in sorted(tracks_by_layer.items())},
            "vias": vias,
            "bom": bom.model_dump(mode="json"),
            "render_data": rd,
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

        try:
            impact = compute_impact_subgraph(proj, target_list, hops=hops, ignore_power_nets=True)
        except KeyError:
            # 当切换工程或打开自定义本地工程时，自动兜底至本板首个有效位号避免 500
            fallback = (
                [c.designator for c in proj.pcb_components if c.designator][:1]
                or [s.designator for s in proj.sch_components if not s.is_power_or_port and s.designator][:1]
            )
            if not fallback:
                raise HTTPException(status_code=404, detail=f"未在工程中找到目标位号: {targets}")
            impact = compute_impact_subgraph(proj, fallback, hops=hops, ignore_power_nets=True)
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
        if payload.case_id is not None and (
            "/" in payload.case_id
            or "\\" in payload.case_id
            or ".." in payload.case_id
            or ":" in payload.case_id
            or "\x00" in payload.case_id
        ):
            raise HTTPException(status_code=400, detail="非法 case_id 参数")
        proj_path = _resolve_project_dir(payload.case_id, payload.project_dir)
        explicit_actions: list[EcoAction] = []
        semantic_checks: dict[str, Any] = {}
        spec = None
        if payload.case_id and not payload.project_dir:
            spec = _get_cases_map().get(payload.case_id)
            if spec is not None and payload.instruction.strip() == spec.instruction.strip():
                if spec.explicit_actions:
                    explicit_actions = [EcoAction.model_validate(a) for a in spec.explicit_actions]
                if spec.semantic_checks:
                    semantic_checks = dict(spec.semantic_checks)
        if payload.custom_api_key and payload.custom_api_key.strip().startswith("sk-tp-"):
            raise HTTPException(status_code=400, detail="套餐密钥请仅在支持的客户端中使用")
        if semantic_checks and spec and spec.requires_llm_reasoning and payload.provider == "deterministic":
            raise HTTPException(status_code=400, detail="该任务要求模型推导。请选择可用模型，或使用离线复核查看样例。")
        stamp = datetime.now().strftime("%y%m%d_%H%M%S")
        raw_tag = proj_path.name if payload.project_dir else (payload.case_id or proj_path.name)
        run_tag = _safe_download_stem(raw_tag)[:16].rstrip("._-") or "board"
        nonce = secrets.token_hex(4)
        run_root = (studio_work / f"{run_tag}_{stamp}_{nonce}").resolve()
        if not run_root.is_relative_to(studio_work.resolve()):
            raise HTTPException(status_code=400, detail="非法工作目录标识")
        work_dir = run_root / "work"
        out_dir = run_root / "out"
        return EcoRequest(
            project_dir=proj_path,
            instruction=payload.instruction,
            target_designators=payload.target_designators,
            hops=payload.hops,
            provider=payload.provider,
            model=payload.model,
            api_key=payload.custom_api_key,
            base_url=payload.custom_base_url,
            explicit_actions=explicit_actions,
            semantic_checks=semantic_checks,
            lock_board_outline=payload.lock_board_outline,
            live_eda=payload.live_eda,
            keep_window_open=payload.keep_window_open,
            work_dir=work_dir,
            out_dir=out_dir,
        )

    @app.post("/api/eco/run")
    def api_eco_run(payload: EcoRunPayload) -> dict[str, Any]:
        env_base_url: str | None = None
        env_api_key: str | None = None
        try:
            if payload.provider != "deterministic":
                probe_client = UnifiedLLMClient(
                    provider_id=payload.provider,
                    model=payload.model,
                    api_key=payload.custom_api_key,
                    base_url=payload.custom_base_url,
                )
                env_base_url = None if payload.custom_base_url else probe_client.base_url
                env_api_key = probe_client.api_key
            req = _build_eco_request(payload)
            orch = EcoMultiAgentOrchestrator()
            res = orch.run(req)
        except HTTPException:
            raise
        except (ValueError, KeyError, FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            safe_msg = _redact_sensitive_text(
                msg,
                extra_secrets=(payload.custom_api_key, env_api_key, env_base_url),
                allow_urls=(payload.custom_base_url,),
            )
            raise HTTPException(status_code=400, detail=f"ECO 执行参数错误: {safe_msg}") from exc
        except Exception as exc:
            safe_msg = _redact_sensitive_text(
                str(exc),
                extra_secrets=(payload.custom_api_key, env_api_key, env_base_url),
                allow_urls=(payload.custom_base_url,),
            )
            raise HTTPException(status_code=500, detail=f"ECO 执行异常: {safe_msg}") from exc
        dumped = res.model_dump(mode="json")
        _record_eco_cache(req, res, dumped)
        return dumped

    @app.post("/api/eco/stream")
    def api_eco_stream(payload: EcoRunPayload) -> StreamingResponse:
        env_base_url: str | None = None
        env_api_key: str | None = None
        try:
            if payload.provider != "deterministic":
                probe_client = UnifiedLLMClient(
                    provider_id=payload.provider,
                    model=payload.model,
                    api_key=payload.custom_api_key,
                    base_url=payload.custom_base_url,
                )
                env_base_url = None if payload.custom_base_url else probe_client.base_url
                env_api_key = probe_client.api_key
            req = _build_eco_request(payload)
        except HTTPException:
            raise
        except (ValueError, KeyError, FileNotFoundError) as exc:
            msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            safe_msg = _redact_sensitive_text(
                msg,
                extra_secrets=(payload.custom_api_key, env_api_key, env_base_url),
                allow_urls=(payload.custom_base_url,),
            )
            raise HTTPException(status_code=400, detail=f"ECO 执行参数错误: {safe_msg}") from exc
        q: queue.Queue[tuple[str, Any] | None] = queue.Queue()

        def _worker() -> None:
            try:
                orch = EcoMultiAgentOrchestrator()
                res = orch.run(
                    req,
                    on_event=lambda evt: q.put(("agent_event", evt.model_dump(mode="json"))),
                )
                dumped = res.model_dump(mode="json")
                _record_eco_cache(req, res, dumped)
                q.put(("result", dumped))
            except Exception as exc:
                safe_msg = _redact_sensitive_text(
                    str(exc),
                    extra_secrets=(payload.custom_api_key, env_api_key, env_base_url),
                    allow_urls=(payload.custom_base_url,),
                )
                q.put(("error", {"message": safe_msg}))
            finally:
                q.put(None)

        threading.Thread(target=_worker, daemon=True).start()

        def _gen():
            while True:
                try:
                    item = q.get(timeout=15.0)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                if item is None:
                    break
                ev_name, data = item
                yield f"event: {ev_name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/eco/order-plan/stream")
    def api_eco_order_plan_stream(payload: OrderLlmPlanPayload) -> StreamingResponse:
        """工作单真大模型多轮工具规划 + 独立确定性物理复算 SSE 接口（失败即停止，绝不静默降级）。"""
        env_base_url: str | None = None
        env_api_key: str | None = None
        try:
            if payload.provider == "deterministic":
                raise ValueError("工作单 AI 规划模式需要选择大模型服务商，离线规则模式请使用 /api/project/divider/adc")
            probe_client = UnifiedLLMClient(
                provider_id=payload.provider,
                model=payload.model,
                api_key=payload.custom_api_key,
                base_url=payload.custom_base_url,
            )
            env_base_url = None if payload.custom_base_url else probe_client.base_url
            env_api_key = probe_client.api_key
            proj_path = _resolve_project_dir(payload.case_id, payload.project_dir)
            project = _load_cached(proj_path)
            order_params = payload.model_dump(include=set(ADCRequest.model_fields))
        except HTTPException:
            raise
        except (ValueError, KeyError, FileNotFoundError) as exc:
            msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            safe_msg = _redact_sensitive_text(
                msg,
                extra_secrets=(payload.custom_api_key, env_api_key, env_base_url),
                allow_urls=(payload.custom_base_url,),
            )
            raise HTTPException(status_code=400, detail=f"工作单规划参数错误: {safe_msg}") from exc

        q: queue.Queue[tuple[str, Any] | None] = queue.Queue()

        def _worker() -> None:
            try:
                res = plan_order_with_llm(
                    project,
                    order_params,
                    provider=payload.provider,
                    model=payload.model,
                    api_key=payload.custom_api_key,
                    base_url=payload.custom_base_url,
                    goal_note=payload.goal_note,
                    on_event=lambda evt: q.put(("tool_event", evt)),
                )
                q.put(("result", res))
            except Exception as exc:
                safe_msg = _redact_sensitive_text(
                    str(exc),
                    extra_secrets=(payload.custom_api_key, env_api_key, env_base_url),
                    allow_urls=(payload.custom_base_url,),
                )
                q.put(("error", {"message": safe_msg}))
            finally:
                q.put(None)

        threading.Thread(target=_worker, daemon=True).start()

        def _gen():
            while True:
                try:
                    item = q.get(timeout=15.0)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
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
                    "effective_model": client.model,
                    "default_base_url": spec.base_url,
                    "has_env_url": client.base_url != spec.base_url.rstrip("/"),
                    "env_key": spec.env_key,
                    "requires_api_key": spec.requires_api_key,
                    "configured": client.is_configured(),
                    "uses_relay": client.uses_relay,
                    "notes": spec.notes,
                }
            )
        return {"providers": items}

    @app.post("/api/llm/test")
    def api_llm_test(payload: LlmTestPayload) -> dict[str, Any]:
        try:
            client = UnifiedLLMClient(
                provider_id=payload.provider,
                model=payload.model,
                api_key=payload.custom_api_key,
                base_url=payload.custom_base_url,
            )
            res = dict(client.probe_connection())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"大模型厂商或参数无效: {exc}") from exc
        using_hidden_env_url = (not (payload.custom_base_url or "").strip()) and (
            client.uses_relay or client.base_url != client.spec.base_url.rstrip("/")
        )
        secret_url = client.base_url if using_hidden_env_url else None
        if "detail" in res:
            res["detail"] = _redact_sensitive_text(
                str(res.get("detail") or ""),
                extra_secrets=(client.api_key, payload.custom_api_key, secret_url),
                allow_urls=(payload.custom_base_url,),
            )
        if using_hidden_env_url:
            res["base_url"] = "[已使用本机 .env 配置端点]"
        return res

    @app.post("/api/project/ai-review")
    def api_project_ai_review(payload: AiReviewPayload) -> dict[str, Any]:
        proj_path = _resolve_project_dir(payload.case_id, payload.project_dir)
        proj = _load_cached(proj_path)
        ctx = build_semantic_review_context(proj)
        env_base_url: str | None = None
        env_api_key: str | None = None
        try:
            client = UnifiedLLMClient(
                provider_id=payload.provider,
                model=payload.model,
                api_key=payload.custom_api_key,
                base_url=payload.custom_base_url,
            )
            env_base_url = None if payload.custom_base_url else client.base_url
            env_api_key = client.api_key
            review, rec = client.semantic_circuit_review(ctx)
        except Exception as exc:
            safe_msg = _redact_sensitive_text(
                str(exc),
                extra_secrets=(payload.custom_api_key, env_api_key, env_base_url),
                allow_urls=(payload.custom_base_url,),
            )
            raise HTTPException(status_code=400, detail=f"AI 深度电路审图失败: {safe_msg}") from exc
        ai_out = {
            **review,
            "provider_id": rec.provider_id,
            "model": rec.model,
            "duration_ms": rec.duration_ms,
            "prompt_tokens": rec.prompt_tokens,
            "completion_tokens": rec.completion_tokens,
        }
        with cache_lock:
            last_review_by_dir.set(str(proj_path.resolve()), ai_out)
        return {
            "ai_review": ai_out,
            "llm_record": rec.model_dump(mode="json"),
        }

    @app.post("/api/project/ask")
    def api_project_ask(payload: AskCircuitPayload) -> dict[str, Any]:
        proj_path = _resolve_project_dir(payload.case_id, payload.project_dir)
        proj = _load_cached(proj_path)
        env_base_url: str | None = None
        env_api_key: str | None = None
        if payload.provider != "deterministic":
            try:
                tmp_client = UnifiedLLMClient(
                    provider_id=payload.provider,
                    model=payload.model,
                    api_key=payload.custom_api_key,
                    base_url=payload.custom_base_url,
                )
                env_base_url = None if payload.custom_base_url else tmp_client.base_url
                env_api_key = tmp_client.api_key
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"电路顾问问答失败: {exc}") from exc
        try:
            return answer_circuit_question(
                proj,
                question=payload.question,
                history=payload.history,
                provider=payload.provider,
                model=payload.model,
                api_key=payload.custom_api_key,
                base_url=payload.custom_base_url,
            )
        except Exception as exc:
            safe_msg = _redact_sensitive_text(
                str(exc),
                extra_secrets=(payload.custom_api_key, env_api_key, env_base_url),
                allow_urls=(payload.custom_base_url,),
            )
            raise HTTPException(status_code=400, detail=f"电路顾问问答失败: {safe_msg}") from exc

    @app.get("/api/mcp/config")
    def api_mcp_config() -> dict[str, Any]:
        cfg = build_mcp_config_dict(REPO_ROOT)
        return {
            "config": cfg,
            "json_text": json.dumps(cfg, ensure_ascii=False, indent=2),
            "skill_path": str(REPO_ROOT / "skills" / "eprj3-eco-pilot" / "SKILL.md"),
        }

    @app.get("/api/benchmark")
    def api_benchmark() -> dict[str, Any]:
        if bench_path.exists():
            try:
                data = json.loads(bench_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (json.JSONDecodeError, OSError):
                return {
                    "generated_at": None,
                    "total_cases": len(discover_cases(ex_dir)),
                    "rows": [],
                    "error": "评测结果文件格式异常",
                }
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
