"""12 厂商多模型 + 确定性基线在 5 块官方真板工业级硬件 ECO 用例上的横向评测脚本。

绝不伪造未配置密钥厂商的测试通过分：仅对 `deterministic` 基线及本机已配置 API Key / 运行中
的本地 Ollama 执行真实评测，未配置厂商一律标注 `SKIPPED (未配置密钥)`。
"""

from __future__ import annotations

import argparse
import json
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
from eprj3_eco_pilot.cases import discover_cases, run_case_spec  # noqa: E402
from eprj3_eco_pilot.llm_client import BUILTIN_PROVIDERS, PROVIDERS_BY_ID, UnifiedLLMClient, load_dotenv_if_present  # noqa: E402


def _resolve_provider_list(raw: str) -> list[str]:
    mode = raw.strip().lower()
    if mode == "deterministic":
        return ["deterministic"]
    if mode in ("all", "auto"):
        return ["deterministic", *[p.id for p in BUILTIN_PROVIDERS]]
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items or ["deterministic"]


def _probe_ollama_reachable(base_url: str) -> bool:
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.get(f"{base_url.rstrip('/')}/models")
            return resp.status_code < 500
    except Exception:
        return False


def run_benchmark(
    provider_ids: list[str],
    live_eda: bool = False,
    json_out: Path | None = None,
    md_out: Path | None = None,
) -> dict[str, Any]:
    """执行横向评测并输出结构化 JSON 与 Markdown 报告。"""
    load_dotenv_if_present()
    cases = discover_cases(ROOT_DIR / "examples")
    orch = EcoMultiAgentOrchestrator()
    rows: list[dict[str, Any]] = []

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
                rows.append(
                    {
                        "provider_id": pid,
                        "vendor": vendor_name,
                        "model": model_name,
                        "env_key": env_key,
                        "status": "SKIPPED",
                        "reason": f"未设置环境变量 {env_key}",
                        "passed_cases": 0,
                        "total_cases": len(cases),
                        "avg_duration_ms": None,
                        "case_details": [],
                    }
                )
                continue
            if pid == "ollama" and not _probe_ollama_reachable(spec.base_url):
                rows.append(
                    {
                        "provider_id": pid,
                        "vendor": vendor_name,
                        "model": model_name,
                        "env_key": env_key,
                        "status": "SKIPPED",
                        "reason": f"本地端点 {spec.base_url} 未启动",
                        "passed_cases": 0,
                        "total_cases": len(cases),
                        "avg_duration_ms": None,
                        "case_details": [],
                    }
                )
                continue
        else:
            rows.append(
                {
                    "provider_id": pid,
                    "vendor": pid,
                    "model": "-",
                    "env_key": "-",
                    "status": "SKIPPED",
                    "reason": "未知厂商 ID",
                    "passed_cases": 0,
                    "total_cases": len(cases),
                    "avg_duration_ms": None,
                    "case_details": [],
                }
            )
            continue

        case_details: list[dict[str, Any]] = []
        passed_cnt = 0
        total_ms = 0
        prompt_toks = 0
        comp_toks = 0
        retries_sum = 0
        run_error: str | None = None

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for c in cases:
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
                    if res.plan.llm_record:
                        prompt_toks += res.plan.llm_record.prompt_tokens
                        comp_toks += res.plan.llm_record.completion_tokens
                    if isinstance(res.ai_review, dict):
                        prompt_toks += int(res.ai_review.get("prompt_tokens", 0))
                        comp_toks += int(res.ai_review.get("completion_tokens", 0))
                    saved_rmb = (
                        max(0.0, res.bom_before.estimated_extended_fee_rmb - res.bom_after.estimated_extended_fee_rmb)
                        if res.bom_after
                        else 0.0
                    )
                    case_details.append(
                        {
                            "case_id": c.case_id,
                            "expected_status": c.expected_status,
                            "actual_status": res.status,
                            "matched": matched,
                            "health_before": res.signoff_before.health_score if res.signoff_before else None,
                            "health_after": res.signoff_after.health_score if res.signoff_after else None,
                            "smt_savings_rmb": saved_rmb,
                            "rollback_verified": res.rollback_verified,
                            "duration_ms": res.duration_ms,
                            "format_lenient_passed": res.client_verify.format_after_lenient_passed,
                            "locked_count": len(res.constraint_lock.locked_designators),
                            "retry_count": res.retry_count,
                        }
                    )
                except Exception as exc:
                    run_error = str(exc)
                    case_details.append(
                        {
                            "case_id": c.case_id,
                            "expected_status": c.expected_status,
                            "actual_status": "ERROR",
                            "matched": False,
                            "error": run_error,
                        }
                    )

        rows.append(
            {
                "provider_id": pid,
                "vendor": vendor_name,
                "model": model_name,
                "env_key": env_key,
                "status": "EVALUATED" if run_error is None else "PARTIAL_ERROR",
                "reason": run_error or "全用例实测完成",
                "passed_cases": passed_cnt,
                "total_cases": len(cases),
                "pass_rate": round(passed_cnt / max(len(cases), 1), 4),
                "avg_duration_ms": int(total_ms / max(len(cases), 1)),
                "prompt_tokens": prompt_toks,
                "completion_tokens": comp_toks,
                "retries_total": retries_sum,
                "case_details": case_details,
            }
        )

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
        f"- **基准用例数**：{len(cases)} 项工业级工程回归（Case 0 BREATH-555 排雷自愈 / Case 1 官方 RA6E2 降本 / Case 2 官方 eprj3-example 越界回滚 / Case 3 官方 KiCad 迁移审计 / Case 4 294 器件 4 层板审计）",
        "- **评测原则**：严禁伪造未配置凭据厂商分数；仅实测本机可用引擎。",
        "",
        "| 引擎 ID | 厂商 / 类型 | 模型 | 状态 | 通过用例 | 平均耗时 | Token (In/Out) | 反思次数 | 说明 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in rows:
        avg_str = f"{r['avg_duration_ms']} ms" if r["avg_duration_ms"] is not None else "-"
        score_str = f"{r['passed_cases']}/{r['total_cases']}" if r["status"] != "SKIPPED" else "-"
        tok_str = (
            f"{r['prompt_tokens']}/{r['completion_tokens']}"
            if r["status"] != "SKIPPED" and (r["prompt_tokens"] or r["completion_tokens"])
            else "-"
        )
        ret_str = str(r.get("retries_total", 0)) if r["status"] != "SKIPPED" else "-"
        md_lines.append(
            f"| `{r['provider_id']}` | {r['vendor']} | `{r['model']}` | {r['status']} | {score_str} | {avg_str} | {tok_str} | {ret_str} | {r['reason']} |"
        )

    evaluated = [r for r in rows if r["status"] != "SKIPPED"]
    if evaluated:
        md_lines.extend(["", "## 已实测引擎分用例明细", ""])
        for r in evaluated:
            md_lines.append(f"### `{r['provider_id']}` ({r['vendor']})")
            md_lines.append("")
            md_lines.append("| 用例 ID | 预期状态 | 实测状态 | 健康分变化 | SMT 净省 | 回滚验证 | 锁定器件数 | 耗时 |")
            md_lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
            for d in r["case_details"]:
                rb = "SHA-256 一致" if d.get("rollback_verified") else "-"
                sc = f"{d.get('health_before', '-')} -> {d.get('health_after', '-')}" if d.get("health_before") is not None else "-"
                sv = f"¥{d.get('smt_savings_rmb', 0):.0f}" if (d.get("smt_savings_rmb") or 0) > 0 else "-"
                md_lines.append(
                    f"| `{d['case_id']}` | `{d['expected_status']}` | `{d['actual_status']}` | {sc} | {sv} | {rb} | {d.get('locked_count', '-')} | {d.get('duration_ms', '-')} ms |"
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
    parser = argparse.ArgumentParser(description="EPRJ3-ECO-Pilot 12 厂商与基线评测脚本")
    parser.add_argument(
        "--providers",
        default="auto",
        help="要评测的引擎列表：deterministic、auto/all（扫描 12 厂商），或逗号分隔 ID",
    )
    parser.add_argument("--live", action="store_true", help="是否联动本机桌面嘉立创EDA客户端执行实机 DRC")
    parser.add_argument(
        "--json-out",
        type=Path,
        default=ROOT_DIR / "eval" / "benchmark_results.json",
    )
    parser.add_argument(
        "--md-out",
        type=Path,
        default=ROOT_DIR / "eval" / "benchmark_report.md",
    )
    args = parser.parse_args()
    pids = _resolve_provider_list(args.providers)
    rep = run_benchmark(pids, live_eda=args.live, json_out=args.json_out, md_out=args.md_out)
    evaluated = [r for r in rep["rows"] if r["status"] != "SKIPPED"]
    print(f"评测完成：共检查 {len(rep['rows'])} 个引擎，其中 {len(evaluated)} 个已完成实测，输出 -> {args.md_out}")
    for r in evaluated:
        print(f"  - {r['provider_id']}: {r['passed_cases']}/{r['total_cases']} PASSED (avg {r['avg_duration_ms']} ms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
