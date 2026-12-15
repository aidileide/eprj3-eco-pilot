"""标准 MCP Server（JSON-RPC 2.0 over stdio），供各大 AI Agent 宿主直接挂载调用。"""

from __future__ import annotations

from eprj3_eco_pilot.divider import divider, parse_goal
from eprj3_eco_pilot.discovery import discover_dividers
from eprj3_eco_pilot.divider_dc import ADCClockRequest, ADCRequest, DCRequest, plan_adc_clock, plan_dc
from eprj3_eco_pilot.power_electronics import (
    BuckFeedbackRequest,
    CurrentShuntRequest,
    plan_buck_feedback,
    plan_current_shunt,
)

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.agents.planner_agent import answer_circuit_question
from eprj3_eco_pilot.cases import discover_cases
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, find_lceda_executable
from eprj3_eco_pilot.export_pack import export_production_pack
from eprj3_eco_pilot.graph import (
    audit_bom_and_supply_chain,
    compare_designators,
    compute_impact_subgraph,
    suggest_constraint_locks,
)
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit
from eprj3_eco_pilot.signoff import run_hardware_signoff

MCP_PROTOCOL_VERSION = "2025-11-25"
_SUPPORTED_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", MCP_PROTOCOL_VERSION)
_STATELESS_VERSION = "2026-07-28"
_DISCOVERY_VERSIONS = [_STATELESS_VERSION, *reversed(_SUPPORTED_VERSIONS)]
_META_KEY = "io.modelcontextprotocol/"
_READ_ONLY_PLANNERS = {
    "plan_adc_clock",
    "inspect_net_topology",
    "discover_dividers",
    "plan_adc_sampling",
    "plan_divider_dc",
    "analyze_voltage_divider",
    "plan_buck_feedback",
    "plan_current_shunt",
}
SERVER_INFO = {"name": "eprj3-eco-pilot", "version": "2.7.0"}


def build_mcp_config_dict(repo_root: Path | None = None) -> dict[str, Any]:
    """生成即插即用的 mcpServers 配置字典（适配 DeepSeek Harness / Hermes / Claude Code / Antigravity）。"""
    root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
    win_py = root / ".venv" / "Scripts" / "python.exe"
    nix_py = root / ".venv" / "bin" / "python"
    utf8_env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    if win_py.is_file():
        return {
            "mcpServers": {
                "eprj3-eco-pilot": {
                    "command": str(win_py),
                    "args": ["-m", "eprj3_eco_pilot.cli", "mcp"],
                    "env": utf8_env,
                }
            }
        }
    if nix_py.is_file():
        return {
            "mcpServers": {
                "eprj3-eco-pilot": {
                    "command": str(nix_py),
                    "args": ["-m", "eprj3_eco_pilot.cli", "mcp"],
                    "env": utf8_env,
                }
            }
        }
    return {
        "mcpServers": {
            "eprj3-eco-pilot": {
                "command": "uv",
                "args": ["run", "--project", str(root), "eco-pilot", "mcp"],
                "env": utf8_env,
            }
        }
    }

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "discover_dividers",
        "description": "只读扫描工程中的对地分压候选，无需事先知道输出网名。返回支路、证据缺口和下一步工具。"
                       "遇到待复核网络不得自动改版，不得猜测负载身份、目标电压或 ADC 参数。",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {"project_dir": {"type": "string"}}, "required": ["project_dir"],
        },
    },
    {
        "name": "plan_adc_clock",
        "description": "只读复算手册允许的采集周期与单通道采样速率。提供标称 ADC 时钟、档位和最低速率。"
                       "可给出 clock_tolerance_ppm，最快时钟验采集、最慢时钟验速率。"
                       "仅 selected 是可行建议，rows 记录各档电气与速率判定。不会更改固件或硬件。",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {"project_dir": {"type": "string"}, **ADCClockRequest.model_json_schema()["properties"]},
            "required": ["project_dir", *ADCClockRequest.model_json_schema()["required"]],
        },
    },
    {
        "name": "plan_adc_sampling",
        "description": "只读筛选分压器 E24 方案。核对直流范围、ADC 量程与满量程半 LSB 采样时间。"
                       "采样电容、开关电阻填手册上限，板载负载须明确指定位号。返回未执行的 DC 与瞬态网表。",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {"project_dir": {"type": "string"}, **ADCRequest.model_json_schema()["properties"]},
            "required": ["project_dir", *ADCRequest.model_json_schema()["required"]],
        },
    },
    {
        "name": "plan_divider_dc",
        "description": "只读比较独立分压器的直流工作点与公差边界。板载对地负载须明确 load_ref，外接负载填 load_ohm，均不填表示空载。返回单阻 E24 规划和未执行的 ngspice 网表。",
        "inputSchema": {
            "type": "object", "additionalProperties": False,
            "properties": {"project_dir": {"type": "string"}, **DCRequest.model_json_schema()["properties"]},
            "required": ["project_dir", *DCRequest.model_json_schema()["required"]],
        },
    },
    {
        "name": "analyze_voltage_divider",
        "description": "只读复核独立双电阻分压，筛选单阻 E24 建议。指令格式为 输入 5 V，输出 OUT 空载需要 1.67 V ±1%，只允许修改一个电阻。",
        "inputSchema": {
            "type": "object", "properties": {"project_dir": {"type": "string"}, "instruction": {"type": "string"}},
            "required": ["project_dir", "instruction"],
        },
    },
    {
        "name": "signoff_eprj3",
        "description": "对嘉立创 .eprj3 工程目录运行 10 项 DRC 漏报电路逻辑排雷与 5 项 PCB 物理 DFM 工艺体检，返回量化评分与问题明细。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "目标 .eprj3 工程文件夹路径"},
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "inspect_eprj3_bom_cost",
        "description": "审计 .eprj3 工程原理图 BOM，对照 PCB 位号。designator_check 列出两侧独有、重复及待定的位号，差异需人工核对。区分立创 Basic/Extended 库（兼容中英文标签）并输出无损阻容降本替代方案。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "目标 .eprj3 工程文件夹路径"},
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "compute_eco_impact",
        "description": "按给定锚点位号计算屏蔽全局电源轨后的 N-hop 最小受影响子图与全板 0.001 mil 物理约束锁清单。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "目标 .eprj3 工程文件夹路径"},
                "anchors": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "锚点位号列表，例如 ['R1', 'R2']",
                },
                "hops": {"type": "integer", "default": 1, "description": "拓扑传播跳数 (0..3)"},
            },
            "required": ["project_dir", "anchors"],
        },
    },
    {
        "name": "run_safe_eco",
        "description": "启动 4-Agent 受控改版流水线执行投产自愈或增量 ECO，自动校验约束锁并在越界时回滚。默认仅静态检查，PASSED 不代表 PCB 已同步，须核对 verification。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "源 .eprj3 工程文件夹路径"},
                "instruction": {"type": "string", "description": "自然语言改版或一键排雷自愈指令"},
                "anchors": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选锚点位号列表（留空则自动从指令推断）",
                },
                "live_eda": {"type": "boolean", "default": False, "description": "是否联动桌面嘉立创EDA客户端跑 SCH/PCB DRC"},
                "keep_window_open": {"type": "boolean", "default": True, "description": "联动时是否保留测试窗口，关闭时验证后结束本次测试会话"},
                "provider": {"type": "string", "default": "deterministic", "description": "规划引擎 ID，默认 deterministic，也可传 deepseek 等"},
                "work_dir": {"type": "string", "description": "工作副本目录，省略时自动创建，不能与原工程相同"},
            },
            "required": ["project_dir", "instruction"],
        },
    },
    {
        "name": "export_jlcpcb_pack",
        "description": "导出嘉立创 SMT 投产交付包：jlcpcb_bom.csv、jlcpcb_cpl.csv、离线签核 signoff_report.html（自动内嵌 ECO 变更单与 AI 审图）与 JSON 汇总。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "目标 .eprj3 工程文件夹路径"},
                "out_dir": {"type": "string", "description": "交付包输出目录路径"},
                "eco_result_path": {
                    "type": "string",
                    "description": "可选 eco_run_result.json 路径（留空则自动探测同级/父级目录并内嵌至 HTML 报告）",
                },
            },
            "required": ["project_dir", "out_dir"],
        },
    },
    {
        "name": "doctor_lceda",
        "description": "探测本机嘉立创EDA专业版 CLI (lceda-pro) 安装路径、运行模式与桌面客户端 Bridge 连接状态。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "inspect_net_topology",
        "description": "按网络查相连器件，或按位号查相连网络。可将 discover_dividers 的 inspect_nets 传入 nets。同时指定时各自筛选。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "目标 .eprj3 工程文件夹路径"},
                "designators": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选过滤位号列表，例如 ['U1', 'R3']",
                },
                "nets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选过滤网络名列表，例如 ['VBUS', 'CC1', 'PROG']",
                },
            },
            "required": ["project_dir"],
        },
    },
    {
        "name": "list_benchmark_cases",
        "description": "列出仓库内置的全部官方/真实 .eprj3 硬件基准测试板路径、痛点场景与推荐改版指令。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "ask_eprj3_question",
        "description": "只读交互式电路顾问：针对 .eprj3 工程提问（如计算振荡周期、核查线宽载流、分析过压风险），返回定量解答与涉事位号/网络。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "目标 .eprj3 工程文件夹路径"},
                "question": {"type": "string", "description": "自然语言硬件工程问题"},
                "provider": {"type": "string", "default": "deterministic", "description": "推理引擎 ID，默认 deterministic，可传 deepseek 等"},
            },
            "required": ["project_dir", "question"],
        },
    },
    {
        "name": "plan_buck_feedback",
        "description": "只读核算开关电源 DC-DC Buck 芯片反馈分压的最坏公差输出电压，穷举单阻 E24 方案并给出基础库推荐。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"project_dir": {"type": "string"}, **BuckFeedbackRequest.model_json_schema()["properties"]},
            "required": ["project_dir", *BuckFeedbackRequest.model_json_schema()["required"]],
        },
    },
    {
        "name": "plan_current_shunt",
        "description": "只读核算低阻值检流电阻 I²R 热功耗降额、后端检流放大器 ADC 饱和边界与 IPC-2152 载流最小线宽。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"project_dir": {"type": "string"}, **CurrentShuntRequest.model_json_schema()["properties"]},
            "required": ["project_dir", *CurrentShuntRequest.model_json_schema()["required"]],
        },
    },
]


_KNOWN_TOOL_NAMES: frozenset[str] = frozenset(t["name"] for t in TOOL_DEFINITIONS)


def _require_nonempty_str(arguments: dict[str, Any], field_name: str) -> str:
    """提取必填非空字符串参数，防止缺字段/传数字/空字符串误解析为当前目录。"""
    if field_name not in arguments:
        raise ValueError(f"缺少必填参数: {field_name}")
    raw = arguments[field_name]
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"参数 {field_name} 必须为非空字符串")
    return raw.strip()


def _optional_str(arguments: dict[str, Any], field_name: str, default: str = "") -> str:
    """提取可选字符串参数，将 None 或空白安全回退到默认值。"""
    raw = arguments.get(field_name)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise ValueError(f"参数 {field_name} 必须为字符串，当前收到: {type(raw).__name__}")
    return raw.strip() or default


def _parse_str_list(raw: Any, field_name: str, *, required: bool = False) -> list[str]:
    """解析字符串数组参数：兼容单字符串或逗号分隔字符串，严禁将字符串按单字符拆解。"""
    if raw is None:
        if required:
            raise ValueError(f"缺少必填数组参数: {field_name}")
        return []
    if isinstance(raw, str):
        items = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
    elif isinstance(raw, (list, tuple)):
        items = []
        for elem in raw:
            if elem is None:
                continue
            if isinstance(elem, (dict, list, tuple)):
                raise ValueError(f"参数 {field_name} 数组元素必须为字符串，当前包含 {type(elem).__name__}")
            txt = str(elem).strip()
            if txt:
                items.append(txt)
    else:
        raise ValueError(f"参数 {field_name} 必须为字符串数组，当前收到: {type(raw).__name__}")

    if required and not items:
        raise ValueError(f"参数 {field_name} 不能为空")
    return items


def _parse_bool(raw: Any, field_name: str, default: bool = False) -> bool:
    """安全解析布尔参数，避免 bool('false') 误判为 True。"""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off", ""):
            return False
    raise ValueError(f"参数 {field_name} 必须为布尔值，当前收到: {raw!r}")


def _parse_int(
    raw: Any,
    field_name: str,
    default: int,
    *,
    min_val: int | None = None,
    max_val: int | None = None,
) -> int:
    """安全解析整数参数，拒绝布尔值与非数字字符串并校验范围。"""
    if raw is None:
        val = default
    elif isinstance(raw, bool):
        raise ValueError(f"参数 {field_name} 必须为整数，不能为布尔值")
    else:
        try:
            val = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"参数 {field_name} 必须为整数，当前收到: {raw!r}") from exc
    if min_val is not None and val < min_val:
        raise ValueError(f"参数 {field_name} 必须 >= {min_val}，当前收到: {val}")
    if max_val is not None and val > max_val:
        raise ValueError(f"参数 {field_name} 必须 <= {max_val}，当前收到: {val}")
    return val


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """分发执行单个 MCP 工具并返回 JSON 可序列化字典。"""
    if name == "discover_dividers":
        path = Path(_require_nonempty_str(arguments, "project_dir"))
        if set(arguments) != {"project_dir"}:
            raise ValueError("发现工具只接受 project_dir")
        return discover_dividers(load_project(path))
    if name == "plan_adc_clock":
        path = Path(_require_nonempty_str(arguments, "project_dir"))
        clock = ADCClockRequest.model_validate({k: v for k, v in arguments.items() if k != "project_dir"})
        return plan_adc_clock(load_project(path), clock)
    if name in {"plan_divider_dc", "plan_adc_sampling"}:
        path = Path(_require_nonempty_str(arguments, "project_dir"))
        model = ADCRequest if name == "plan_adc_sampling" else DCRequest
        request = model.model_validate({k: v for k, v in arguments.items() if k != "project_dir"})
        return plan_dc(load_project(path), request)

    if name == "analyze_voltage_divider":
        goal = parse_goal(_require_nonempty_str(arguments, "instruction"))
        if not goal:
            raise ValueError("请按工具说明提供完整空载分压指令")
        project = load_project(Path(_require_nonempty_str(arguments, "project_dir")))
        return divider(project, goal)

    if name == "signoff_eprj3":
        proj = load_project(Path(_require_nonempty_str(arguments, "project_dir")))
        so = run_hardware_signoff(proj)
        dfm = run_pcb_dfm_audit(proj)
        return {
            "project_name": proj.name,
            "signoff": so.model_dump(mode="json"),
            "dfm": dfm.model_dump(mode="json"),
        }

    if name == "inspect_eprj3_bom_cost":
        proj = load_project(Path(_require_nonempty_str(arguments, "project_dir")))
        bom = audit_bom_and_supply_chain(proj)
        so = run_hardware_signoff(proj)
        return {
            "project_name": proj.name,
            "bom": bom.model_dump(mode="json"),
            "designator_check": compare_designators(proj),
            "cost_optimizations": [c.model_dump(mode="json") for c in so.cost_optimizations],
            "total_potential_savings_rmb": so.total_potential_savings_rmb,
        }

    if name == "compute_eco_impact":
        proj = load_project(Path(_require_nonempty_str(arguments, "project_dir")))
        anchors = _parse_str_list(arguments.get("anchors"), "anchors", required=True)
        hops = _parse_int(arguments.get("hops"), "hops", 1, min_val=0, max_val=10)
        impact = compute_impact_subgraph(proj, target_designators=anchors, hops=hops, ignore_power_nets=True)
        lock = suggest_constraint_locks(proj, impact, lock_untouched=True)
        return {
            "project_name": proj.name,
            "impact": impact.model_dump(mode="json"),
            "constraint_lock": lock.model_dump(mode="json"),
        }

    if name == "run_safe_eco":
        work_dir_str = _optional_str(arguments, "work_dir")
        project_dir = Path(_require_nonempty_str(arguments, "project_dir"))
        if work_dir_str and Path(work_dir_str).resolve() == project_dir.resolve():
            raise ValueError("工作副本不能与原工程相同。省略 work_dir 即可自动创建。")
        req = EcoRequest(
            project_dir=project_dir,
            instruction=_require_nonempty_str(arguments, "instruction"),
            target_designators=_parse_str_list(arguments.get("anchors"), "anchors", required=False),
            live_eda=_parse_bool(arguments.get("live_eda"), "live_eda", False),
            provider=_optional_str(arguments, "provider", "deterministic"),
            keep_window_open=_parse_bool(arguments.get("keep_window_open"), "keep_window_open", True),
            work_dir=Path(work_dir_str) if work_dir_str else None,
        )
        res = EcoMultiAgentOrchestrator().run(req)
        return {
            "status": res.status,
            "success": res.success,
            "provider": res.provider,
            "model": res.plan.model,
            "work_project_dir": str(res.work_project_dir),
            "duration_ms": res.duration_ms,
            "retry_count": res.retry_count,
            "rollback_triggered": res.rollback_triggered,
            "rollback_verified": res.rollback_verified,
            "verification": res.verification,
            "netlist_check": res.client_verify.netlist_check,
            "client_verify": res.client_verify.model_dump(include={
                "executed_live", "pcb_imported", "sch_drc_passed", "sch_drc_count",
                "pcb_drc_passed", "pcb_drc_count", "window_kept_open", "format_status",
            }),
            "health_before": res.signoff_before.health_score if res.signoff_before else None,
            "health_after": res.signoff_after.health_score if res.signoff_after else None,
            "dfm_before": res.dfm_before.dfm_score if res.dfm_before else None,
            "dfm_after": res.dfm_after.dfm_score if res.dfm_after else None,
            "smt_fee_before_rmb": res.bom_before.estimated_extended_fee_rmb,
            "smt_fee_after_rmb": res.bom_after.estimated_extended_fee_rmb if res.bom_after else None,
            "locked_designators_count": len(res.constraint_lock.locked_designators),
            "reasoning_summary": res.plan.reasoning_summary,
            "tool_calls_trace": res.plan.tool_calls_trace,
            "actions": [a.model_dump(mode="json") for a in res.plan.actions],
            "modified_components": [m.model_dump(mode="json") for m in res.eco_diff.modified_components],
            "widened_net_tracks": [w.model_dump(mode="json") for w in res.eco_diff.widened_net_tracks],
            "electrical_audits": [a.model_dump(mode="json") for a in res.electrical_audits],
            "ai_review": res.ai_review,
        }

    if name == "export_jlcpcb_pack":
        proj = load_project(Path(_require_nonempty_str(arguments, "project_dir")))
        out_dir_str = _require_nonempty_str(arguments, "out_dir")
        eco_res_str = _optional_str(arguments, "eco_result_path")
        eco_res_p = Path(eco_res_str) if eco_res_str else None
        files = export_production_pack(proj, Path(out_dir_str), eco_result_path=eco_res_p)
        return {
            "project_name": proj.name,
            "files": {k: str(v) for k, v in files.items()},
        }

    if name == "doctor_lceda":
        exe = find_lceda_executable()
        if exe is None:
            return {"available": False, "executable": None, "doctor": None, "mode": None}
        bridge = LcedaCliBridge(executable=exe)
        doc_info: dict[str, Any] | None = None
        mode_info: dict[str, Any] | None = None
        try:
            doc_info = bridge.doctor()
        except Exception as exc:
            doc_info = {"error": str(exc)}
        try:
            mode_info = bridge.mode_query()
        except Exception as exc:
            mode_info = {"error": str(exc)}
        return {
            "available": True,
            "executable": str(exe),
            "doctor": doc_info,
            "mode": mode_info,
        }

    if name == "inspect_net_topology":
        proj = load_project(Path(_require_nonempty_str(arguments, "project_dir")))
        filter_des = {x.upper() for x in _parse_str_list(arguments.get("designators"), "designators")}
        filter_nets = {x.upper() for x in _parse_str_list(arguments.get("nets"), "nets")}

        sch_map: dict[str, Any] = {}
        for c in proj.sch_components:
            if not c.is_power_or_port and c.designator and c.designator not in sch_map:
                sch_map[c.designator] = c

        by_net: dict[str, list[str]] = {}
        by_des: dict[str, list[dict[str, str]]] = {}
        connected_refs, connected_nets = set(), set()
        unnamed: dict[str, int] = {}
        for pn in proj.pad_nets:
            des = (pn.designator or "").strip()
            net = (pn.net_name or "").strip()
            if not net:
                continue
            if not des:
                unnamed[net] = unnamed.get(net, 0) + 1
            else:
                by_des.setdefault(des, []).append({"pad": pn.pad_num, "net": net})
                if net.upper() in filter_nets:
                    connected_refs.add(des)
                if des.upper() in filter_des:
                    connected_nets.add(net)
            by_net.setdefault(net, []).append(f"{des or '?'}.{pn.pad_num}")

        # 单侧查询须先取关联集合再分页。空命中不能回退到全板前 40 项。
        def relevant(key, explicit, other, connected):
            if explicit:
                return key.upper() in explicit
            return not other or key in connected

        refs = [d for d in sorted(sch_map) if relevant(d, filter_des, filter_nets, connected_refs)]
        nets = [n for n in sorted(by_net) if relevant(n, filter_nets, filter_des, connected_nets)]
        selected_comps = []
        for des in (refs if filter_des else refs[:40]):
            comp = sch_map[des]
            pads = by_des.get(des, [])
            if filter_nets and not filter_des:
                pads = [pad for pad in pads if pad["net"].upper() in filter_nets]
            selected_comps.append(dict(designator=des, value=comp.value,
                                       manufacturer_part=comp.manufacturer_part,
                                       footprint=comp.footprint_name, lcsc_part=comp.lcsc_part,
                                       jlcpcb_part_class=comp.jlcpcb_part_class, pads=pads))
        selected_nets = {n: by_net[n] for n in (nets if filter_nets else nets[:40])}
        return dict(project_name=proj.name, total_nets=len(by_net),
                    components=selected_comps, nets=selected_nets,
                    omitted_components=len(refs) - len(selected_comps),
                    omitted_nets=len(nets) - len(selected_nets),
                    unnamed_pads={n: unnamed[n] for n in selected_nets if n in unnamed},
                    missing_schematic_refs=sorted(connected_refs - sch_map.keys()) if not filter_des else [])

    if name == "list_benchmark_cases":
        cases = discover_cases()
        return {
            "total_cases": len(cases),
            "cases": [
                {
                    "case_id": c.case_id,
                    "title": c.title,
                    "board_name": c.board_name,
                    "project_dir": str(c.project_dir),
                    "target_designators": c.target_designators,
                    "requires_llm_reasoning": c.requires_llm_reasoning,
                    "expected_status": c.expected_status,
                    "instruction": c.instruction,
                }
                for c in cases
            ],
        }

    if name == "ask_eprj3_question":
        proj = load_project(Path(_require_nonempty_str(arguments, "project_dir")))
        return answer_circuit_question(
            proj,
            question=_require_nonempty_str(arguments, "question"),
            provider=_optional_str(arguments, "provider", "deterministic"),
        )

    if name == "plan_buck_feedback":
        path = Path(_require_nonempty_str(arguments, "project_dir"))
        req = BuckFeedbackRequest.model_validate({k: v for k, v in arguments.items() if k != "project_dir"})
        return plan_buck_feedback(load_project(path), req)

    if name == "plan_current_shunt":
        path = Path(_require_nonempty_str(arguments, "project_dir"))
        req = CurrentShuntRequest.model_validate({k: v for k, v in arguments.items() if k != "project_dir"})
        return plan_current_shunt(load_project(path), req)

    raise ValueError(f"未知 MCP 工具: {name}")


@dataclass
class McpSession:
    """每个标准输入流独立协商。未握手的旧调用方继续接收文本。"""

    version: str = "2024-11-05"


def handle_jsonrpc_message(msg: Any, *, session: McpSession | None = None) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 2.0 消息；通知类消息无 id 时返回 None，畸形入参严格返回标准错误码。"""
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request: JSON-RPC message must be an object"},
        }

    raw_method = msg.get("method")
    method = raw_method if isinstance(raw_method, str) else ""
    req_id = msg.get("id")

    if method == "notifications/initialized" or ("id" not in msg and method.startswith("notifications/")):
        return None

    if req_id is None and "id" not in msg:
        return None

    raw_params = msg.get("params")
    if raw_params is not None and not isinstance(raw_params, dict):
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": "Invalid params: params must be a JSON object"},
        }
    params: dict[str, Any] = raw_params or {}
    session = session or McpSession()
    meta = params.get("_meta", {})
    if not isinstance(meta, dict):
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid _meta"}}
    version_key = _META_KEY + "protocolVersion"
    capabilities_key = _META_KEY + "clientCapabilities"
    modern = method == "server/discover" or version_key in meta or capabilities_key in meta
    if modern:
        requested = meta.get(version_key)
        if not isinstance(requested, str) or not isinstance(meta.get(capabilities_key), dict):
            return {"jsonrpc": "2.0", "id": req_id, "error": {
                "code": -32602, "message": "Expected protocolVersion and clientCapabilities in _meta",
            }}
        if requested != _STATELESS_VERSION:
            return {"jsonrpc": "2.0", "id": req_id, "error": {
                "code": -32022, "message": "Unsupported protocol version",
                "data": {"supported": _DISCOVERY_VERSIONS, "requested": requested},
            }}
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32601, "message": "Use server/discover for this protocol version"}}
        # A modern request must never change a parallel legacy stdio handshake.
        session = McpSession(version=requested)
    reply = {"_meta": {_META_KEY + "serverInfo": SERVER_INFO}, "resultType": "complete"} if modern else {}
    if modern and method in ("server/discover", "tools/list"):
        reply.update(cacheScope="private", ttlMs=0)

    if method == "server/discover":
        return {"jsonrpc": "2.0", "id": req_id, "result": {
            **reply, "supportedVersions": _DISCOVERY_VERSIONS, "capabilities": {"tools": {}},
        }}

    if method == "initialize":
        requested = params.get("protocolVersion", session.version)
        session.version = requested if requested in _SUPPORTED_VERSIONS else MCP_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": session.version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": reply}

    if method == "tools/list":
        tools = TOOL_DEFINITIONS
        if session.version >= "2025-03-26":
            hints = {"readOnlyHint": True, "openWorldHint": False}
            tools = [dict(t, annotations=hints) if t["name"] in _READ_ONLY_PLANNERS else t for t in tools]
        return {"jsonrpc": "2.0", "id": req_id, "result": {**reply, "tools": tools}}

    if method == "tools/call":
        raw_name = params.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: missing tool name"},
            }
        tool_name = raw_name.strip()
        if tool_name not in _KNOWN_TOOL_NAMES:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"},
            }
        raw_args = params.get("arguments")
        if raw_args is not None and not isinstance(raw_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid params: arguments must be a JSON object"},
            }
        arguments: dict[str, Any] = raw_args or {}
        try:
            data = _call_tool(tool_name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    **reply,
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                    **({"structuredContent": data} if session.version >= "2025-06-18" and isinstance(data, dict) else {}),
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    **reply,
                    "content": [{"type": "text", "text": f"执行 {tool_name} 失败: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _write_stdio_payload(payload: Any, *, framed: bool) -> None:
    """将 JSON-RPC 响应按 NDJSON 或 Content-Length 帧写出并立即刷新。"""
    encoded_str = json.dumps(payload, ensure_ascii=False)
    out_buf = getattr(sys.stdout, "buffer", None)
    if framed:
        body_bytes = encoded_str.encode("utf-8")
        header = f"Content-Length: {len(body_bytes)}\r\n\r\n".encode("ascii")
        if out_buf is not None:
            out_buf.write(header + body_bytes)
            out_buf.flush()
        else:
            sys.stdout.write(f"Content-Length: {len(body_bytes)}\r\n\r\n{encoded_str}")
            sys.stdout.flush()
        return

    if out_buf is not None:
        out_buf.write((encoded_str + "\n").encode("utf-8"))
        out_buf.flush()
    else:
        sys.stdout.write(encoded_str + "\n")
        sys.stdout.flush()


def _dispatch_parsed_payload(msg: Any, session: McpSession | None = None) -> Any | None:
    """分发单条或 JSON-RPC 2.0 批处理载荷，确保任何异常均兜底为标准错误而不杀死进程。"""
    if isinstance(msg, list):
        if not msg:
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request: empty batch"},
            }
        responses: list[dict[str, Any]] = []
        for item in msg:
            try:
                r = handle_jsonrpc_message(item, session=session)
            except Exception as exc:
                rid = item.get("id") if isinstance(item, dict) else None
                r = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"Internal error: {exc}"}}
            if r is not None:
                responses.append(r)
        return responses or None

    try:
        return handle_jsonrpc_message(msg, session=session)
    except Exception as exc:
        rid = msg.get("id") if isinstance(msg, dict) else None
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"Internal error: {exc}"}}


def run_stdio_server() -> None:
    """运行标准输入输出的 MCP JSON-RPC 2.0 服务端（兼容 NDJSON 与 Content-Length 帧，强制 UTF-8 且防崩溃）。"""
    session = McpSession()
    if hasattr(sys.stdin, "reconfigure"):
        try:
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    in_buf = getattr(sys.stdin, "buffer", None)
    while True:
        framed = False
        try:
            if in_buf is not None:
                raw_line_bytes = in_buf.readline()
                if not raw_line_bytes:
                    break
                line_text = raw_line_bytes.decode("utf-8", errors="replace").strip()
            else:
                raw_line = sys.stdin.readline()
                if not raw_line:
                    break
                line_text = raw_line.strip()

            if not line_text:
                continue

            # 兼容 LSP / 早期客户端的 Content-Length 帧头协议
            if line_text.lower().startswith("content-length:"):
                framed = True
                try:
                    content_len = int(line_text.split(":", 1)[1].strip())
                    if content_len < 0:
                        raise ValueError("negative Content-Length")
                except ValueError as exc:
                    _write_stdio_payload(
                        {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                        framed=True,
                    )
                    continue
                # 消耗其余 HTTP 风格头直至空行
                while True:
                    hdr_line = (
                        in_buf.readline().decode("utf-8", errors="replace")
                        if in_buf is not None
                        else sys.stdin.readline()
                    )
                    if not hdr_line or hdr_line in ("\r\n", "\n"):
                        break
                if in_buf is not None:
                    payload_bytes = in_buf.read(content_len)
                    if not payload_bytes:
                        break
                    payload_text = payload_bytes.decode("utf-8", errors="replace")
                else:
                    payload_text = sys.stdin.read(content_len)
                    if not payload_text:
                        break
            else:
                payload_text = line_text

            try:
                msg = json.loads(payload_text)
            except json.JSONDecodeError as exc:
                _write_stdio_payload(
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}},
                    framed=framed,
                )
                continue

            resp = _dispatch_parsed_payload(msg, session=session)
            if resp is not None:
                _write_stdio_payload(resp, framed=framed)
        except Exception as exc:
            _write_stdio_payload(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": f"Internal error: {exc}"}},
                framed=framed,
            )
