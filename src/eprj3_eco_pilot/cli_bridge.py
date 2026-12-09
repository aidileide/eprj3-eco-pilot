"""嘉立创EDA专业版命令行客户端 (`lceda-pro`) 桥接封装。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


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

    def close_sessions_for_project(self, project_path: Path) -> int:
        """关闭指定工程路径下所有存活会话（精准按工程目录归属判定，防止误杀同级或前缀重名工程）。"""
        target_p = project_path.resolve(strict=False)
        target_dir = target_p.parent if target_p.suffix.lower() == ".eprj3" else target_p
        target_norm = os.path.normcase(str(target_p))
        target_dir_norm = os.path.normcase(str(target_dir))
        closed = 0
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
    ) -> dict[str, Any]:
        """在活跃会话中串行执行原理图 SCH_Drc、Protel2 网表、PCB 导入更新、重建铺铜与 PCB_Drc。"""
        sch_res = self.invoke(
            session_id,
            r"""
let pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
for (let i = 0; i < 15 && (!pages || !pages.length); i++) {
  await new Promise(r => setTimeout(r, 500));
  pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
}
if (!pages || !pages.length) throw new Error('No schematic page found');
await eda.dmt_EditorControl.openDocument(pages[0].uuid);
await new Promise(r => setTimeout(r, 1200));
await eda.sch_Document.save();
await new Promise(r => setTimeout(r, 1200));
const verbose = await eda.sch_Drc.check(true, false, true);
const passed = await eda.sch_Drc.check(true, false, false);
const netFile = await eda.sch_ManufactureData.getNetlistFile('eco_check_net', 'Protel2');
const netText = netFile ? await netFile.text() : '';
return {
  schDrcPassed: Boolean(passed),
  schDrcCount: Array.isArray(verbose) ? verbose.length : 0,
  schDrcViolations: verbose || [],
  netlistLen: netText.length,
  netlistText: netText,
};
""",
            timeout_ms=90000,
        )

        pcb_res = self.invoke(
            session_id,
            r"""
const importToPcb = Boolean(__CLI__.args.importToPcb);
const rebuildPours = Boolean(__CLI__.args.rebuildPours);
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!pcbs || !pcbs.length) return { hasPcb: false };
await eda.dmt_EditorControl.openDocument(pcbs[0].uuid);
await new Promise(r => setTimeout(r, 1200));
let imported = null;
if (importToPcb) {
  imported = await eda.pcb_Document.importChanges(undefined, true);
  await new Promise(r => setTimeout(r, 2500));
}
let pouredRegions = null;
const existingPours = await eda.pcb_PrimitivePour.getAll() || [];
if (rebuildPours && existingPours.length > 0) {
  const poured = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();
  pouredRegions = Array.isArray(poured) ? poured.length : 0;
}
await eda.pcb_Document.save();
await new Promise(r => setTimeout(r, 1500));
try { await eda.dmt_EditorControl.zoomToBoardOutline(); } catch (e) {
  try { await eda.dmt_EditorControl.zoomToAllPrimitives(); } catch (e2) {}
}
const verbose = await eda.pcb_Drc.check(true, false, true);
const passed = await eda.pcb_Drc.check(true, false, false);
const comps = (await eda.pcb_PrimitiveComponent.getAll() || []).length;
const lines = (await eda.pcb_PrimitiveLine.getAll() || []).length;
const vias = (await eda.pcb_PrimitiveVia.getAll() || []).length;
const pours = (await eda.pcb_PrimitivePour.getAll() || []).length;
return {
  hasPcb: true,
  imported,
  pouredRegions,
  pcbDrcPassed: Boolean(passed),
  pcbDrcCount: Array.isArray(verbose) ? verbose.length : 0,
  pcbDrcViolations: verbose || [],
  stats: { comps, lines, vias, pours },
};
""",
            args={"importToPcb": import_to_pcb, "rebuildPours": rebuild_pours},
            timeout_ms=150000,
        )

        if keep_open:
            try:
                self.activate()
            except LcedaCliError:
                pass
        else:
            try:
                self.session_close(session_id, destroy=True)
            except LcedaCliError:
                pass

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
            "await eda.pcb_Document.save();"
            "const verbose = await eda.pcb_Drc.check(true, false, true);"
            "const passed = await eda.pcb_Drc.check(true, false, false);"
            "return { passed, violationCount: Array.isArray(verbose) ? verbose.length : 0, violations: verbose || [] };"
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
