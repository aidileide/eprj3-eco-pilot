"""13 厂商多模型 + 确定性基线在 5 块官方真板（6 项工业级硬件 ECO 用例）上的横向评测脚本。

绝不伪造未配置密钥厂商的测试通过分：仅对 `deterministic` 基线及本机已配置 API Key / 运行中
的本地 Ollama 执行真实评测，未配置厂商一律标注 `SKIPPED (未配置密钥)`。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator  # noqa: E402
from eprj3_eco_pilot.cases import case_report_status, discover_cases, run_case_spec  # noqa: E402
from eprj3_eco_pilot.llm_client import BUILTIN_PROVIDERS, PROVIDERS_BY_ID, UnifiedLLMClient, load_dotenv_if_present  # noqa: E402


def _resolve_provider_list(raw: str) -> list[str]:
    mode = raw.strip().lower()
    if mode == "deterministic":
        return ["deterministic"]
    if mode in ("all", "auto"):
        return ["deterministic", *[p.id for p in BUILTIN_PROVIDERS if p.id != "scnet"]]
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items or ["deterministic"]


def _probe_ollama_reachable(base_url: str) -> bool:
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.get(f"{base_url.rstrip('/')}/models")
            return resp.status_code < 500
    except Exception:
        return False


def _skipped_row_for_provider(pid: str, total_cases: int, *, not_selected_reason: str | None = None) -> dict[str, Any]:
    """为未配置或未列入本次评测的内置厂商构造标准 SKIPPED 行。"""
    if pid not in PROVIDERS_BY_ID:
        return {
            "provider_id": pid,
            "vendor": pid,
            "model": "-",
            "env_key": "-",
            "status": "SKIPPED",
            "reason": "未知厂商 ID",
            "passed_cases": 0,
            "total_cases": total_cases,
            "avg_duration_ms": None,
            "case_details": [],
        }
    spec = PROVIDERS_BY_ID[pid]
    client = UnifiedLLMClient(provider_id=pid)
    vendor_name = f"{spec.vendor}{' [中转站]' if client.uses_relay else ''}"
    reason = f"未设置环境变量 {spec.env_key}"
    if not client.is_configured():
        reason = f"未设置环境变量 {spec.env_key}"
    elif pid == "ollama" and not _probe_ollama_reachable(client.base_url):
        reason = f"本地端点 {client.base_url} 未启动"
    elif not_selected_reason:
        reason = not_selected_reason
    return {
        "provider_id": pid,
        "vendor": vendor_name,
        "model": client.model,
        "env_key": spec.env_key,
        "status": "SKIPPED",
        "reason": reason,
        "passed_cases": 0,
        "total_cases": total_cases,
        "avg_duration_ms": None,
        "case_details": [],
    }


_URL_IN_ERR_RE = re.compile(r"https?://[^\s'\"`<>]+", re.I)
_FOR_MORE_INFO_RE = re.compile(r"\s*For more information check:.*$", re.I | re.S)
_BEARER_SECRET_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}", re.I)
_API_KEY_SECRET_RE = re.compile(r"\b(?:sk|xai)-[A-Za-z0-9_\-]{12,}|\bAIza[0-9A-Za-z_\-]{16,}")
_KV_SECRET_RE = re.compile(r"\b(api[_-]?key|x-api-key|authorization)\s*[:=]\s*[^\s,;'\"]+", re.I)


def _sanitize_error_text(raw: str) -> str:
    """脱敏报错文本中的第三方端点 URL 与 API Key / Bearer 令牌，避免隐私进入开源评测报告。"""
    if not raw:
        return ""
    cleaned = _FOR_MORE_INFO_RE.sub("", str(raw))
    cleaned = _URL_IN_ERR_RE.sub("<redacted-endpoint>", cleaned)
    cleaned = _BEARER_SECRET_RE.sub("Bearer <redacted-secret>", cleaned)
    cleaned = _API_KEY_SECRET_RE.sub("<redacted-secret>", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1=<redacted-secret>", cleaned)
    return " ".join(cleaned.split())


def _sanitize_row_errors(row: dict[str, Any]) -> dict[str, Any]:
    """清洗单条评测汇总行内的错误信息，并保留既有通过数据。"""
    out = dict(row)
    if out.get("reason") and out.get("status") != "EVALUATED":
        out["reason"] = _sanitize_error_text(str(out["reason"]))
    details = []
    for item in out.get("case_details") or []:
        if isinstance(item, dict):
            d = dict(item)
            if d.get("error"):
                d["error"] = _sanitize_error_text(str(d["error"]))
            details.append(d)
    out["case_details"] = details
    return out


def run_benchmark(
    provider_ids: list[str],
    live_eda: bool = False,
    json_out: Path | None = None,
    md_out: Path | None = None,
    merge_existing: bool = False,
    full_table: bool = False,
    retry_failed_only: bool = False,
    only_cases: set[str] | None = None,
) -> dict[str, Any]:
    """执行横向评测并输出结构化 JSON 与 Markdown 报告。"""
    load_dotenv_if_present()
    cases = discover_cases(ROOT_DIR / "examples")
    orch = EcoMultiAgentOrchestrator()

    existing_by_id: dict[str, dict[str, Any]] = {}
    if merge_existing and json_out is not None and json_out.is_file():
        try:
            old_data = json.loads(json_out.read_text(encoding="utf-8"))
            for old_row in old_data.get("rows", []):
                if isinstance(old_row, dict) and old_row.get("provider_id"):
                    existing_by_id[str(old_row["provider_id"])] = _sanitize_row_errors(old_row)
        except Exception:
            existing_by_id = {}

    run_rows_by_id: dict[str, dict[str, Any]] = {}

    for pid in provider_ids:
        if pid == "deterministic":
            vendor_name = "确定性硬件规则 + LCSC 实库基线"
            model_name = "rule-engine-v1"
            env_key = "-"
        elif pid in PROVIDERS_BY_ID:
            spec = PROVIDERS_BY_ID[pid]
            client = UnifiedLLMClient(provider_id=pid)
            vendor_name = f"{spec.vendor}{' [中转站]' if client.uses_relay else ''}"
            model_name = client.model
            env_key = spec.env_key
            if not client.is_configured():
                run_rows_by_id[pid] = _skipped_row_for_provider(pid, len(cases))
                continue
            if pid == "ollama" and not _probe_ollama_reachable(client.base_url):
                run_rows_by_id[pid] = _skipped_row_for_provider(pid, len(cases))
                continue
        else:
            run_rows_by_id[pid] = _skipped_row_for_provider(pid, len(cases))
            continue

        existing_row = existing_by_id.get(pid) if (merge_existing and (retry_failed_only or only_cases)) else None
        old_case_map: dict[str, dict[str, Any]] = {}
        if existing_row:
            for item in existing_row.get("case_details") or []:
                if isinstance(item, dict) and item.get("case_id"):
                    old_case_map[str(item["case_id"])] = dict(item)

        case_details: list[dict[str, Any]] = []
        passed_cnt = 0
        total_ms = 0
        base_prompt_toks = int(existing_row.get("prompt_tokens") or 0) if (existing_row and old_case_map) else 0
        base_comp_toks = int(existing_row.get("completion_tokens") or 0) if (existing_row and old_case_map) else 0
        delta_prompt_toks = 0
        delta_comp_toks = 0
        preserved_count = 0
        reran_legacy_without_case_tok = False
        retries_sum = 0
        tool_calls_sum = 0
        run_error: str | None = None

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for c in cases:
                old_detail = old_case_map.get(c.case_id)
                skip_by_filter = bool(only_cases and c.case_id not in only_cases)
                skip_by_retry = bool(
                    retry_failed_only
                    and old_detail
                    and old_detail.get("actual_status") != "ERROR"
                    and old_detail.get("matched") is True
                )
                if skip_by_filter:
                    if old_detail:
                        case_details.append(old_detail)
                        preserved_count += 1
                        if old_detail.get("matched") is True:
                            passed_cnt += 1
                        total_ms += int(old_detail.get("duration_ms") or 0)
                        retries_sum += int(old_detail.get("retry_count") or 0)
                        tool_calls_sum += int(old_detail.get("tool_calls_count") or 0)
                    continue
                if skip_by_retry and old_detail:
                    case_details.append(old_detail)
                    preserved_count += 1
                    if old_detail.get("matched") is True:
                        passed_cnt += 1
                    total_ms += int(old_detail.get("duration_ms") or 0)
                    retries_sum += int(old_detail.get("retry_count") or 0)
                    tool_calls_sum += int(old_detail.get("tool_calls_count") or 0)
                    continue
                if old_detail:
                    if "case_prompt_tokens" in old_detail and "case_completion_tokens" in old_detail:
                        base_prompt_toks = max(0, base_prompt_toks - int(old_detail.get("case_prompt_tokens") or 0))
                        base_comp_toks = max(0, base_comp_toks - int(old_detail.get("case_completion_tokens") or 0))
                    else:
                        reran_legacy_without_case_tok = True
                try:
                    res, matched = run_case_spec(
                        c,
                        orchestrator=orch,
                        provider=pid,
                        live_eda=live_eda,
                        out_dir=tmp_dir,
                    )
                    if matched:
                        passed_cnt += 1
                    total_ms += res.duration_ms
                    retries_sum += res.retry_count
                    tc_cnt = len(res.plan.tool_calls_trace or [])
                    tool_calls_sum += tc_cnt
                    case_p_tok = 0
                    case_c_tok = 0
                    if res.plan.llm_record:
                        case_p_tok += res.plan.llm_record.prompt_tokens
                        case_c_tok += res.plan.llm_record.completion_tokens
                    if isinstance(res.ai_review, dict):
                        case_p_tok += int(res.ai_review.get("prompt_tokens", 0))
                        case_c_tok += int(res.ai_review.get("completion_tokens", 0))
                    delta_prompt_toks += case_p_tok
                    delta_comp_toks += case_c_tok
                    saved_rmb = (
                        max(0.0, res.bom_before.estimated_extended_fee_rmb - res.bom_after.estimated_extended_fee_rmb)
                        if res.bom_after
                        else 0.0
                    )
                    actual_st = case_report_status(c, res, pid)
                    case_details.append(
                        {
                            "case_id": c.case_id,
                            "expected_status": c.expected_status,
                            "actual_status": actual_st,
                            "execution_status": res.status,
                            "verification": res.verification,
                            "format_status": res.client_verify.format_status,
                            "matched": matched,
                            "health_before": res.signoff_before.health_score if res.signoff_before else None,
                            "health_after": res.signoff_after.health_score if res.signoff_after else None,
                            "smt_savings_rmb": saved_rmb,
                            "rollback_verified": res.rollback_verified,
                            "duration_ms": res.duration_ms,
                            "format_lenient_passed": res.client_verify.format_after_lenient_passed,
                            "locked_count": len(res.constraint_lock.locked_designators),
                            "retry_count": res.retry_count,
                            "tool_calls_count": tc_cnt,
                            "case_prompt_tokens": case_p_tok,
                            "case_completion_tokens": case_c_tok,
                        }
                    )
                except Exception as exc:
                    run_error = _sanitize_error_text(str(exc))
                    case_details.append(
                        {
                            "case_id": c.case_id,
                            "expected_status": c.expected_status,
                            "actual_status": "ERROR",
                            "matched": False,
                            "error": run_error,
                        }
                    )

        executed_total = len(case_details)
        if preserved_count == 0:
            # 本次未复用任何历史明细时，直接使用本轮新统计，避免与旧汇总双重叠加
            prompt_toks = delta_prompt_toks
            comp_toks = delta_comp_toks
        elif reran_legacy_without_case_tok and all("case_prompt_tokens" in d for d in case_details):
            prompt_toks = sum(int(d.get("case_prompt_tokens") or 0) for d in case_details)
            comp_toks = sum(int(d.get("case_completion_tokens") or 0) for d in case_details)
        elif reran_legacy_without_case_tok:
            # 历史旧条目缺少单用例分摊字段，按留存比例折算旧汇总防止重复累加
            keep_ratio = preserved_count / max(len(old_case_map), 1)
            prompt_toks = int(round(base_prompt_toks * keep_ratio)) + delta_prompt_toks
            comp_toks = int(round(base_comp_toks * keep_ratio)) + delta_comp_toks
        else:
            prompt_toks = base_prompt_toks + delta_prompt_toks
            comp_toks = base_comp_toks + delta_comp_toks

        non_llm_details = [d for d in case_details if d.get("actual_status") != "RULE_LIMIT"]
        non_llm_passed = sum(1 for d in non_llm_details if d.get("matched") is True)
        rule_limit_cnt = sum(1 for d in case_details if d.get("actual_status") == "RULE_LIMIT")
        if pid == "deterministic" and rule_limit_cnt > 0:
            if non_llm_passed == len(non_llm_details):
                default_reason = (
                    f"固定规则 {non_llm_passed}/{len(non_llm_details)} 通过；"
                    "Case 5 跨网表公式计算超出纯规则边界"
                )
            else:
                default_reason = (
                    f"固定规则 {non_llm_passed}/{len(non_llm_details)} 通过（存在规则用例未通过）；"
                    f"另 {rule_limit_cnt} 项超出纯规则边界"
                )
        elif passed_cnt < executed_total:
            default_reason = f"部分用例未通过（{passed_cnt}/{executed_total}）"
        else:
            default_reason = "全用例实测完成"

        run_rows_by_id[pid] = {
            "provider_id": pid,
            "vendor": vendor_name,
            "model": model_name,
            "env_key": env_key,
            "status": "EVALUATED" if run_error is None else "PARTIAL_ERROR",
            "reason": run_error or default_reason,
            "passed_cases": passed_cnt,
            "total_cases": executed_total,
            "pass_rate": round(passed_cnt / max(executed_total, 1), 4),
            "avg_duration_ms": int(total_ms / max(executed_total, 1)),
            "prompt_tokens": prompt_toks,
            "completion_tokens": comp_toks,
            "retries_total": retries_sum,
            "tool_calls_total": tool_calls_sum,
            "case_details": case_details,
        }

    builtin_order = ["deterministic", *[p.id for p in BUILTIN_PROVIDERS]]
    rows: list[dict[str, Any]] = []
    if full_table:
        ordered_ids = list(builtin_order)
        for pid in provider_ids:
            if pid not in ordered_ids:
                ordered_ids.append(pid)
        for pid in ordered_ids:
            if pid in run_rows_by_id:
                rows.append(run_rows_by_id[pid])
            elif pid in existing_by_id and existing_by_id[pid].get("status") != "SKIPPED":
                rows.append(existing_by_id[pid])
            else:
                rows.append(
                    _skipped_row_for_provider(
                        pid,
                        len(cases),
                        not_selected_reason="未列入本次 --providers 范围",
                    )
                )
    elif merge_existing and existing_by_id:
        merged_map = dict(existing_by_id)
        merged_map.update(run_rows_by_id)
        seen_ids: set[str] = set()
        for pid in [*builtin_order, *existing_by_id.keys(), *provider_ids]:
            if pid in merged_map and pid not in seen_ids:
                rows.append(merged_map[pid])
                seen_ids.add(pid)
    else:
        for pid in provider_ids:
            if pid in run_rows_by_id:
                rows.append(run_rows_by_id[pid])

    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_cases": len(cases),
        "cases": [{"case_id": c.case_id, "title": c.title, "expected_status": c.expected_status} for c in cases],
        "rows": rows,
    }

    md_lines = [
        "# EPRJ3-ECO-Pilot 多模型与基准回归评测报告",
        "",
        f"- **生成时间**：{report['generated_at']}",
        f"- **基准用例数**：{len(cases)} 项工业级工程回归（Case 0 排雷自愈 / Case 1 官方 RA6E2 降本 / Case 2 官方 eprj3-example 越界回滚 / Case 3 KiCad 迁移审计 / Case 4 294 器件 4 层板审计 / Case 5 跨网表公式计算开放语义改版）",
        "- **评测原则**：严禁伪造未配置凭据厂商分数；仅实测本机可用引擎。纯规则引擎在开放语义计算改版（Case 5）如实记录能力边界 `RULE_LIMIT`。",
        "",
        "| 引擎 ID | 厂商 / 类型 | 模型 | 状态 | 通过用例 | 平均耗时 | Token (In/Out) | 工具调用 | 反思次数 | 说明 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        avg_str = f"{r['avg_duration_ms']} ms" if r["avg_duration_ms"] is not None else "-"
        score_str = f"{r['passed_cases']}/{r['total_cases']}" if r["status"] != "SKIPPED" else "-"
        tok_str = (
            f"{r['prompt_tokens']}/{r['completion_tokens']}"
            if r["status"] != "SKIPPED" and (r.get("prompt_tokens") or r.get("completion_tokens"))
            else "-"
        )
        tc_str = (
            str(r.get("tool_calls_total", 0))
            if r["status"] != "SKIPPED" and r["provider_id"] != "deterministic"
            else "-"
        )
        ret_str = str(r.get("retries_total", 0)) if r["status"] != "SKIPPED" else "-"
        reason_cell = " ".join(str(r.get("reason") or "").split()).replace("|", "\\|")[:140]
        md_lines.append(
            f"| `{r['provider_id']}` | {r['vendor']} | `{r['model']}` | {r['status']} | {score_str} | {avg_str} | {tok_str} | {tc_str} | {ret_str} | {reason_cell} |"
        )

    evaluated = [r for r in rows if r["status"] != "SKIPPED"]
    if evaluated:
        md_lines.extend(["", "## 已实测引擎分用例明细", ""])
        for r in evaluated:
            md_lines.append(f"### `{r['provider_id']}` ({r['vendor']})")
            md_lines.append("")
            md_lines.append("| 用例 ID | 预期状态 | 执行状态 | 任务结论 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 工具调用 | 反思 | 耗时 |")
            md_lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
            for d in r["case_details"]:
                rb = "SHA-256 一致" if d.get("rollback_verified") else "-"
                sc = f"{d.get('health_before', '-')} -> {d.get('health_after', '-')}" if d.get("health_before") is not None else "-"
                sv = f"¥{d.get('smt_savings_rmb', 0):.0f}" if (d.get("smt_savings_rmb") or 0) > 0 else "-"
                tc_cell = str(d.get("tool_calls_count", 0)) if r["provider_id"] != "deterministic" else "-"
                md_lines.append(
                    f"| `{d['case_id']}` | `{d['expected_status']}` | `{d.get('execution_status', '-')}` | `{d['actual_status']}` | {sc} | {sv} | {rb} | {d.get('locked_count', '-')} | {tc_cell} | {d.get('retry_count', 0)} | {d.get('duration_ms', '-')} ms |"
                )
            md_lines.append("")

    md_text = "\n".join(md_lines)
    if json_out is not None:
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if md_out is not None:
        md_out.parent.mkdir(parents=True, exist_ok=True)
        md_out.write_text(md_text, encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="EPRJ3-ECO-Pilot 13 厂商与基线评测脚本")
    parser.add_argument(
        "--providers",
        default="deterministic",
        help="要评测的引擎列表：deterministic、auto/all（扫描 13 厂商），或逗号分隔 ID",
    )
    parser.add_argument("--live", action="store_true", help="是否联动本机桌面嘉立创EDA客户端执行实机 DRC")
    parser.add_argument(
        "--json-out",
        type=Path,
        default=ROOT_DIR / "runs" / "recheck" / "results.json",
    )
    parser.add_argument(
        "--md-out",
        type=Path,
        default=ROOT_DIR / "runs" / "recheck" / "report.md",
    )
    parser.add_argument(
        "--merge-existing",
        action="store_true",
        help="保留既有 benchmark_results.json 中其他已实测引擎结果，不重复重跑",
    )
    parser.add_argument(
        "--full-table",
        action="store_true",
        help="输出完整 14 行总表（1 规则基线 + 13 内置厂商，未配置厂商标为 SKIPPED）",
    )
    parser.add_argument(
        "--retry-failed-only",
        action="store_true",
        help="与 --merge-existing 配合：跳过已通过用例，仅补跑既有记录中 ERROR 或缺失的用例",
    )
    parser.add_argument(
        "--only-cases",
        default="",
        help="可选逗号分隔 case_id 列表（配合 --merge-existing 仅重跑指定用例并保留其余用例记录）",
    )
    args = parser.parse_args()
    pids = _resolve_provider_list(args.providers)
    only_set = {x.strip() for x in args.only_cases.split(",") if x.strip()} or None
    rep = run_benchmark(
        pids,
        live_eda=args.live,
        json_out=args.json_out,
        md_out=args.md_out,
        merge_existing=args.merge_existing,
        full_table=args.full_table,
        retry_failed_only=args.retry_failed_only,
        only_cases=only_set,
    )
    evaluated = [r for r in rep["rows"] if r["status"] != "SKIPPED"]
    print(f"评测完成：共检查 {len(rep['rows'])} 个引擎，其中 {len(evaluated)} 个已完成实测，输出 -> {args.md_out}")
    for r in evaluated:
        print(f"  - {r['provider_id']}: {r['passed_cases']}/{r['total_cases']} PASSED (avg {r['avg_duration_ms']} ms)")
    # 已明确标注的规则能力边界不算运行异常。禁止把未执行、异常或断言失败当成绿灯。
    if not evaluated or any(r["status"] != "EVALUATED" or not r["case_details"] for r in evaluated):
        return 1
    return int(any(d.get("matched") is not True and not (
        row["provider_id"] == "deterministic" and d.get("actual_status") == "RULE_LIMIT"
        and d.get("execution_status") == "PASSED")
        for row in evaluated for d in row["case_details"]))


if __name__ == "__main__":
    raise SystemExit(main())
