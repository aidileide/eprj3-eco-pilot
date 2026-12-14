"""嘉立创EDA专业版命令行客户端 (`lceda-pro`) 桥接封装。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from pydantic import BaseModel, Field

from .pcb_identity import match_pcb


class LcedaCliError(RuntimeError):
    """调用 `lceda-pro` CLI 失败或返回非 ok 信封时抛出的异常。"""


class FormatValidationResult(BaseModel):
    """单个容器文件 (`format validate`) 的校验结果。"""

    file_path: Path
    passed: bool
    error_count: int = 0
    warning_count: int = 0
    info_count: int = 0
    problems: list[dict[str, Any]] = Field(default_factory=list)
    lenient: bool = False


class ProjectValidationSummary(BaseModel):
    """整个 `.eprj3` 工程的批量格式校验汇总。"""

    project_dir: Path
    all_passed: bool
    total_files: int = 0
    total_errors: int = 0
    total_warnings: int = 0
    results: list[FormatValidationResult] = Field(default_factory=list)


def resolve_primary_pcb_target(project: Any) -> tuple[str | None, str | None]:
    """根据静态选定的主 PCB 文件与工程 profile.pcbs 解析桌面端目标 PCB 的 UUID 与标题。"""
    pcb_files = getattr(project, "pcb_files", None) or []
    if not pcb_files:
        return None, None
    stem = Path(pcb_files[0]).stem
    index_data = getattr(project, "index_data", None)
    profile = index_data.get("profile") if isinstance(index_data, dict) else None
    pcbs_meta = profile.get("pcbs") if isinstance(profile, dict) else None
    selected = match_pcb(stem, pcbs_meta)
    if selected:
        uuid = str(selected.get("uuid") or "").strip()
        title = str(selected.get("title") or selected.get("name") or "").strip()
        return uuid or None, title or stem
    return None, (stem or None)


def find_lceda_executable(explicit_path: Path | str | None = None) -> Path | None:
    """自动定位本机嘉立创EDA专业版 (`lceda-pro` / `easyeda-pro`) 可执行文件。"""
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))

    env_override = os.environ.get("LCEDA_PRO_EXE") or os.environ.get("EASYEDA_PRO_EXE")
    if env_override:
        candidates.append(Path(env_override))

    for cmd_name in ("lceda-pro", "easyeda-pro"):
        found = shutil.which(cmd_name)
        if found:
            candidates.append(Path(found))

    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    for base_dir in (
        Path(local_app) / "Programs" / "lceda-pro",
        Path(local_app) / "Programs" / "easyeda-pro",
        Path(prog_files) / "lceda-pro",
        Path(prog_files) / "JLCEDA Pro",
        Path(prog_files) / "EasyEDA Pro",
    ):
        for exe_name in ("lceda-pro.exe", "easyeda-pro.exe"):
            candidates.append(base_dir / exe_name)

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


# openDocument 返回标签页，不代表文档可读。旧客户端缺少同步接口时禁止出具实时通过结论。
_OPEN_READY = r"""
async function openReady(uuid) {
  const tab = await eda.dmt_EditorControl.openDocument(uuid);
  if (!tab) throw new Error('EDA 文档打开失败');
  if (typeof eda.dmt_EditorControl.waitForDocumentReady !== 'function')
    throw new Error('当前客户端无法确认文档就绪，请升级嘉立创 EDA 专业版');
  if (await eda.dmt_EditorControl.waitForDocumentReady(tab, 30000) !== true)
    throw new Error('EDA 文档未就绪，请稍后重试');
}
"""
_SCH_SAVE = r"""
if (await eda.sch_Document.save() !== true) throw new Error('原理图保存失败');
"""
_SCH_SYNC = r"""
if (typeof eda.sch_Document.waitForAllDocsConsistent !== 'function')
  throw new Error('请使用支持原理图同步检查的嘉立创 EDA 专业版（4.1.118+）');
const sync = await eda.sch_Document.waitForAllDocsConsistent({timeoutMs: 60000});
if (sync?.ok !== true)
  throw new Error(sync?.timeout ? '原理图同步超时' : '原理图同步不可用，请确认原理图页面已激活');
const project = await eda.dmt_Project.getCurrentProjectInfo();
if (project?.uuid !== projectId) throw new Error('同步期间工程已切换');
"""
_SCH_PERSIST = r"""
if (typeof eda.sch_SourceDocument?.waitForPersistReady !== 'function')
  throw new Error('无法确认原理图文件已写入磁盘');
const persisted = await eda.sch_SourceDocument.waitForPersistReady({projectId:project.uuid, timeoutMs:30000});
if (persisted?.ok !== true)
  throw new Error('原理图尚未写入本地工程，请检查磁盘或稍后重试');
"""
_PCB_SAVE = r"""
if (await eda.pcb_Document.save() !== true) throw new Error('PCB 保存失败');
"""


class LcedaCliBridge:
    """通过 `subprocess` 与本机 `lceda-pro` CLI 及桌面编辑器 Bridge 交互。"""

    def __init__(self, executable: Path | str | None = None) -> None:
        resolved = find_lceda_executable(executable)
        if resolved is None:
            raise FileNotFoundError(
                "未在本机找到 lceda-pro.exe 或 easyeda-pro.exe，请先安装嘉立创EDA专业版或设置 LCEDA_PRO_EXE。"
            )
        self.executable = resolved

    def _run_json(self, args: list[str], timeout_sec: float = 30.0) -> dict[str, Any]:
        """执行 `lceda-pro` 子命令并解析统一 JSON 响应信封。

        所有调用均使用 `subprocess.run(..., capture_output=True)` 以避免 Windows PowerShell
        无法直接捕获 GUI 子系统标准输出的问题。
        """
        proc = subprocess.run(
            [str(self.executable), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        raw = proc.stdout.strip()
        if not raw:
            err_msg = proc.stderr.strip() or f"进程无标准输出 (exit={proc.returncode})"
            raise LcedaCliError(f"执行 {' '.join(args)} 失败: {err_msg}")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LcedaCliError(f"CLI 输出非合法 JSON: {raw[:300]}") from exc
        if not isinstance(payload, dict):
            raise LcedaCliError(f"CLI 返回结构非 JSON 对象: {raw[:300]}")
        if not payload.get("ok"):
            err_obj = payload.get("error") or {}
            raise LcedaCliError(
                f"{err_obj.get('code', 'CLI_ERROR')}: {err_obj.get('message', raw[:300])}"
            )
        return payload

    def doctor(self) -> dict[str, Any]:
        """探测桌面编辑器 Bridge 连接状态与版本匹配情况。"""
        return self._run_json(["doctor"]).get("value", {})

    def mode_query(self) -> dict[str, Any]:
        """查询当前编辑器运行模式（`OFFLINE` / `HALF_OFFLINE` / `ONLINE`）。"""
        return self._run_json(["mode", "query"]).get("value", {})

    def format_validate(
        self,
        file_path: Path,
        lenient: bool = False,
        no_schema: bool = False,
        max_problems: int | None = None,
    ) -> FormatValidationResult:
        """调用官方 `lceda-pro format validate` 校验单个 `.esch2` / `.epcb2` / `.epan2` 文件。"""
        target = file_path.resolve()
        args = ["format", "validate", "--file", target.as_posix()]
        if lenient:
            args.extend(["--lenient", "true"])
        if no_schema:
            args.extend(["--no-schema", "true"])
        if max_problems is not None:
            args.extend(["--max-problems", str(max_problems)])

        val = self._run_json(args, timeout_sec=30.0).get("value", {})
        summary = val.get("summary") or {}
        return FormatValidationResult(
            file_path=target,
            passed=bool(val.get("ok", False)),
            error_count=int(summary.get("error", 0)),
            warning_count=int(summary.get("warning", 0)),
            info_count=int(summary.get("info", 0)),
            problems=list(val.get("problems", [])),
            lenient=lenient,
        )

    def validate_project_files(
        self,
        project_dir: Path,
        lenient: bool = False,
    ) -> ProjectValidationSummary:
        """递归检验工程内全部 `.esch2` / `.epcb2` / `.epan2` 容器文件。"""
        root = project_dir.resolve()
        targets = sorted(
            list(root.rglob("*.esch2")) + list(root.rglob("*.epcb2")) + list(root.rglob("*.epan2"))
        )
        results: list[FormatValidationResult] = []
        total_errors = 0
        total_warnings = 0

        for file_path in targets:
            res = self.format_validate(file_path, lenient=lenient)
            results.append(res)
            total_errors += res.error_count
            total_warnings += res.warning_count

        return ProjectValidationSummary(
            project_dir=root,
            all_passed=all(r.passed for r in results) if results else False,
            total_files=len(results),
            total_errors=total_errors,
            total_warnings=total_warnings,
            results=results,
        )

    def validate_files_dual(
        self,
        file_paths: list[Path],
    ) -> tuple[dict[Path, int], dict[Path, int]]:
        """对指定容器文件列表执行 strict/lenient 双层校验（strict=0 时短路推导 lenient=0，省去一半进程启动）。"""
        strict_map: dict[Path, int] = {}
        lenient_map: dict[Path, int] = {}
        for fp in file_paths:
            resolved = fp.resolve()
            s_res = self.format_validate(resolved, lenient=False)
            strict_map[resolved] = s_res.error_count
            if s_res.error_count == 0:
                lenient_map[resolved] = 0
            else:
                l_res = self.format_validate(resolved, lenient=True)
                lenient_map[resolved] = l_res.error_count
        return strict_map, lenient_map

    def open_project(self, project_path: Path, headless: bool = False) -> dict[str, Any]:
        """在编辑器中打开指定 `.eprj3` 工程并返回会话信息。"""
        p = project_path.resolve()
        if p.is_dir():
            eprj_files = sorted(p.glob("*.eprj3"))
            if not eprj_files:
                raise FileNotFoundError(f"目录下未找到 .eprj3 文件: {p}")
            p = eprj_files[0]
        args = ["open", "--path", p.as_posix()]
        if headless:
            args.extend(["--headless", "true"])
        return self._run_json(args, timeout_sec=45.0).get("value", {})

    def session_list(self) -> list[dict[str, Any]]:
        """列出当前所有编辑器会话。"""
        val = self._run_json(["session", "list"]).get("value", [])
        if isinstance(val, dict):
            return list(val.get("sessions", []))
        return list(val)

    def session_close(self, session_id: str, destroy: bool = True) -> dict[str, Any]:
        """关闭由 CLI 创建的编辑器会话。"""
        args = ["session", "close", "--session", session_id]
        if destroy:
            args.append("--destroy")
        return self._run_json(args).get("value", {})

    def activate(self) -> dict[str, Any]:
        """将当前桌面嘉立创EDA专业版窗口置顶激活。"""
        return self._run_json(["activate"], timeout_sec=15.0).get("value", {})

    def active_sessions_for_project(self, project_path: Path) -> list[str]:
        """按实际工程目录查找活动会话，不关闭用户窗口。"""
        target_p = project_path.resolve(strict=False)
        target_dir = target_p.parent if target_p.suffix.lower() == ".eprj3" else target_p
        target_norm = os.path.normcase(str(target_p))
        target_dir_norm = os.path.normcase(str(target_dir))
        active = []
        for s in self.session_list():
            if s.get("status") != "alive":
                continue
            raw_spath = str(s.get("path") or "").strip()
            if not raw_spath:
                continue
            sp = Path(raw_spath).resolve(strict=False)
            sp_dir = sp.parent if sp.suffix.lower() == ".eprj3" else sp
            sp_norm = os.path.normcase(str(sp))
            sp_dir_norm = os.path.normcase(str(sp_dir))
            is_same_or_child = sp_norm == target_norm or sp_dir_norm == target_dir_norm
            if not is_same_or_child:
                try:
                    is_same_or_child = Path(sp_norm).is_relative_to(Path(target_dir_norm))
                except ValueError:
                    is_same_or_child = False
            if is_same_or_child:
                sid = str(s.get("sessionId") or "")
                if sid:
                    active.append(sid)
        return active

    def close_sessions_for_project(self, project_path: Path) -> int:
        """仅供调用方明确要求关闭指定工程会话时使用。"""
        closed = 0
        for sid in self.active_sessions_for_project(project_path):
            try:
                self.session_close(sid, destroy=True)
                closed += 1
            except LcedaCliError:
                pass
        return closed

    def verify_lcsc_parts(
        self,
        session_id: str,
        lcsc_ids: list[str],
        timeout_ms: int = 12000,
    ) -> list[dict[str, Any]]:
        """在活跃客户端会话中通过 eda.lib_Device.getByLcscIds 逐个核验立创真实物料与 3D 模型。"""
        unique_ids = [x.strip().upper() for x in dict.fromkeys(lcsc_ids) if x and x.strip()]
        if not unique_ids:
            return []
        js_code = r"""
const ids = __CLI__.args.ids;
const out = [];
for (const cid of ids) {
  const res = await eda.lib_Device.getByLcscIds([cid]);
  const d = res && res[0];
  if (!d) {
    out.push({ lcscId: cid, found: false });
    continue;
  }
  const op = d.otherProperty || {};
  out.push({
    lcscId: cid,
    found: true,
    name: d.name || d.title || '',
    manufacturerPart: op['Manufacturer Part'] || d.title || '',
    manufacturer: op['Manufacturer'] || '',
    footprint: op['Supplier Footprint'] || op['Footprint'] || '',
    value: op['Value'] || op['LCSC Part Name'] || '',
    jlcpcbClass: op['JLCPCB Part Class'] || 'Unknown',
    has3dModel: Boolean(op['3D Model'] || op['3D Model Title']),
    deviceUuid: d.uuid || null,
    libraryUuid: d.libraryUuid || null,
  });
}
return out;
"""
        return list(self.invoke(session_id, js_code, args={"ids": unique_ids}, timeout_ms=timeout_ms) or [])

    def run_sch_and_pcb_verification(
        self,
        session_id: str,
        import_to_pcb: bool = True,
        rebuild_pours: bool = True,
        keep_open: bool = True,
        read_only: bool = False,
        preferred_pcb_uuid: str | None = None,
        preferred_pcb_title: str | None = None,
    ) -> dict[str, Any]:
        """只读审查等待同步但不保存。改版时另行等待落盘，按需导入 PCB 和重建铺铜。"""
        try:
            if read_only and (import_to_pcb or rebuild_pours):
                raise ValueError("只读检查不能同时导入或重铺铜")
            result = self._verify_documents(
                session_id,
                import_to_pcb,
                rebuild_pours,
                read_only,
                preferred_pcb_uuid=preferred_pcb_uuid,
                preferred_pcb_title=preferred_pcb_title,
            )
        finally:
            if not keep_open:
                self.session_close(session_id, destroy=True)
        if keep_open:
            try:
                self.activate()
            except LcedaCliError:
                pass
        return result

    def _verify_documents(
        self,
        session_id: str,
        import_to_pcb: bool,
        rebuild_pours: bool,
        read_only: bool,
        preferred_pcb_uuid: str | None = None,
        preferred_pcb_title: str | None = None,
    ) -> dict[str, Any]:
        sync = _SCH_SYNC if read_only else _SCH_SAVE + _SCH_SYNC + _SCH_PERSIST
        sch_res = self.invoke(
            session_id,
            _OPEN_READY + r"""
// CLI open 可先返回会话 ID，等这个新窗口取得工程 ID 后再等待工程树。
let projectId = null;
const deadline = Date.now() + 30000;
do {
  projectId = (await eda.dmt_Project.getCurrentProjectInfo())?.uuid;
  if (projectId) break;
  await new Promise(resolve => setTimeout(resolve, 150));
} while (Date.now() < deadline);
if (!projectId) throw new Error('等待本地工程加载超时');
if (typeof eda.dmt_Project.waitForReady !== 'function' ||
    await eda.dmt_Project.waitForReady(projectId, 30000) !== true)
  throw new Error('无法确认工程目录已就绪，请检查客户端版本');
const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
if (!pages || !pages.length) throw new Error('No schematic page found');
await openReady(pages[0].uuid);
""" + sync + r"""
const verbose = await eda.sch_Drc.check(true, false, true);
const passed = await eda.sch_Drc.check(true, false, false);
if (!Array.isArray(verbose) || typeof passed !== 'boolean') throw new Error('原理图 DRC 返回值无效');
const netFile = await eda.sch_ManufactureData.getNetlistFile('eco_check_net', 'Protel2');
const netText = netFile ? await netFile.text() : '';
if (!netText.trim()) throw new Error('未读到原理图网表');
return {
  projectId,
  schDrcPassed: passed && verbose.length === 0,
  schDrcCount: verbose.length,
  schDrcViolations: verbose || [],
  netlistLen: netText.length,
  // 长 JSON 跨 CLI 缓冲区时，中文可能被拆成替换字符。网表使用 ASCII 传输。
  netlistEncoded: encodeURIComponent(netText),
};
""",
            timeout_ms=210000,
        )

        if "netlistEncoded" in sch_res:
            text = unquote(sch_res.pop("netlistEncoded"), errors="strict")
            # JS 的 length 以 UTF-16 码元为单位。
            if len(text.encode("utf-16-le")) // 2 != sch_res["netlistLen"]:
                raise LcedaCliError("网表传输长度不符，已停止 PCB 操作")
            sch_res["netlistText"] = text

        pcb_args: dict[str, Any] = {
            "importToPcb": import_to_pcb,
            "rebuildPours": rebuild_pours,
            "projectId": sch_res["projectId"],
        }
        if preferred_pcb_uuid:
            pcb_args["preferredPcbUuid"] = preferred_pcb_uuid
        if preferred_pcb_title:
            pcb_args["preferredPcbTitle"] = preferred_pcb_title

        pcb_res = self.invoke(
            session_id,
            _OPEN_READY + r"""
const importToPcb = Boolean(__CLI__.args.importToPcb);
const rebuildPours = Boolean(__CLI__.args.rebuildPours);
const projectId = __CLI__.args.projectId;
const preferredPcbUuid = __CLI__.args.preferredPcbUuid || '';
const preferredPcbTitle = __CLI__.args.preferredPcbTitle || '';
if (!projectId || (await eda.dmt_Project.getCurrentProjectInfo())?.uuid !== projectId)
  throw new Error('原理图验证后工程已切换，已停止 PCB 操作');
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!pcbs || !pcbs.length) return { hasPcb: false };
const pcbLabel = p => String(p?.title || p?.name || '');
let selectedPcb = pcbs[0];
const matches = preferredPcbUuid ? pcbs.filter(p => p?.uuid === preferredPcbUuid)
  : preferredPcbTitle ? pcbs.filter(p => pcbLabel(p) === preferredPcbTitle) : [];
if (preferredPcbUuid && matches.length !== 1)
  throw new Error('PCB UUID 未命中唯一目标，已停止操作');
if (pcbs.length > 1) {
  if (!preferredPcbUuid && (__WRITE_PCB__ || importToPcb || rebuildPours))
    throw new Error('多板工程写入需要唯一 PCB UUID');
  if (preferredPcbTitle && matches.length !== 1)
    throw new Error('PCB 标题未命中唯一目标，已停止操作');
  const matched = matches[0];
  if (matched) {
    selectedPcb = matched;
    await openReady(selectedPcb.uuid);
  } else {
    // 未指定或未命中静态主 PCB 时，按器件/走线非空规模择优（与静态 _rank_pcb_file 对齐）
    const rankPcb = (c, l, title) => [
      c > 0 ? 1 : 0,
      l > 0 ? 1 : 0,
      l,
      c,
      /(_1|_bak|_copy)$/i.test(title) ? 0 : 1,
      -title.length,
      title,
    ];
    const cmpRank = (a, b) => {
      for (let i = 0; i < a.length; i++) {
        if (a[i] === b[i]) continue;
        return a[i] > b[i] ? 1 : -1;
      }
      return 0;
    };
    let bestPcb = pcbs[0];
    let bestRank = null;
    let lastOpenedUuid = null;
    for (const cand of pcbs) {
      await openReady(cand.uuid);
      lastOpenedUuid = cand.uuid;
      const cComps = (await eda.pcb_PrimitiveComponent.getAll() || []).length;
      const cLines = (await eda.pcb_PrimitiveLine.getAll() || []).length;
      const curRank = rankPcb(cComps, cLines, pcbLabel(cand));
      if (!bestRank || cmpRank(curRank, bestRank) > 0) {
        bestRank = curRank;
        bestPcb = cand;
      }
    }
    selectedPcb = bestPcb;
    if (lastOpenedUuid !== selectedPcb.uuid) {
      await openReady(selectedPcb.uuid);
    }
  }
} else {
  await openReady(selectedPcb.uuid);
}
let imported = null;
if (importToPcb) {
  imported = await eda.pcb_Document.importChanges(undefined, true);
  if (imported !== true) throw new Error('原理图变更未成功导入 PCB');
}
let pouredRegions = null;
const existingPours = await eda.pcb_PrimitivePour.getAll() || [];
if (rebuildPours && existingPours.length > 0) {
  const poured = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
  pouredRegions = Array.isArray(poured) ? poured.length : 0;
}
""".replace("__WRITE_PCB__", "false" if read_only else "true") + ("" if read_only else _PCB_SAVE) + r"""
try { await eda.dmt_EditorControl.zoomToBoardOutline(); } catch (e) {
  try { await eda.dmt_EditorControl.zoomToAllPrimitives(); } catch (e2) {}
}
const verbose = await eda.pcb_Drc.check(true, false, true);
const passed = await eda.pcb_Drc.check(true, false, false);
if (!Array.isArray(verbose) || typeof passed !== 'boolean') throw new Error('PCB DRC 返回值无效');
const comps = (await eda.pcb_PrimitiveComponent.getAll() || []).length;
const lines = (await eda.pcb_PrimitiveLine.getAll() || []).length;
const vias = (await eda.pcb_PrimitiveVia.getAll() || []).length;
const pours = (await eda.pcb_PrimitivePour.getAll() || []).length;
return {
  hasPcb: true,
  pcbUuid: selectedPcb?.uuid || null,
  pcbTitle: pcbLabel(selectedPcb) || null,
  imported,
  pouredRegions,
  pcbDrcPassed: passed && verbose.length === 0,
  pcbDrcCount: verbose.length,
  pcbDrcViolations: verbose || [],
  stats: { comps, lines, vias, pours },
};
""",
            args=pcb_args,
            timeout_ms=150000,
        )

        return {"sch": sch_res, "pcb": pcb_res}

    def invoke(
        self,
        session_id: str,
        code: str,
        args: dict[str, Any] | None = None,
        ext_uuid: str = "eda",
        timeout_ms: int = 60000,
    ) -> Any:
        """在指定会话内以扩展权限执行 JavaScript 扩展 API 代码并返回结果。"""
        cmd = [
            "invoke",
            "--session",
            session_id,
            "--ext-uuid",
            ext_uuid,
            "--timeout",
            str(timeout_ms),
            "--code",
            code,
        ]
        if args is not None:
            cmd.extend(["--args", json.dumps(args, ensure_ascii=False)])
        return self._run_json(cmd, timeout_sec=max(30.0, timeout_ms / 1000.0 + 10.0)).get("value")

    def run_pcb_drc(self, session_id: str) -> dict[str, Any]:
        """在会话内执行真实 PCB DRC 检查并返回详尽违例报告。"""
        js_code = (
            _PCB_SAVE +
            "const verbose = await eda.pcb_Drc.check(true, false, true);"
            "const passed = await eda.pcb_Drc.check(true, false, false);"
            "if (!Array.isArray(verbose) || typeof passed !== 'boolean') throw new Error('PCB DRC 返回值无效');"
            "return { passed: passed && !verbose.length, violationCount: verbose.length, violations: verbose };"
        )
        return self.invoke(session_id, js_code, timeout_ms=120000)

    def export_bom(self, session_id: str) -> dict[str, Any]:
        """在会话内导出原理图 CSV BOM 文本。"""
        js_code = (
            "const csv = await eda.sch_ManufactureData.getBomFile('BOM', 'csv');"
            "const csvText = await csv.text();"
            "return { name: csv.name, size: csv.size, csvText };"
        )
        return self.invoke(session_id, js_code, timeout_ms=60000)
