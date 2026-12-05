"""标准 MCP Server（JSON-RPC 2.0 over stdio），供各大 AI Agent 宿主直接挂载调用。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, find_lceda_executable
from eprj3_eco_pilot.export_pack import export_production_pack
from eprj3_eco_pilot.graph import (
    audit_bom_and_supply_chain,
    compute_impact_subgraph,
    suggest_constraint_locks,
)
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit
from eprj3_eco_pilot.signoff import run_hardware_signoff

MCP_PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "eprj3-eco-pilot", "version": "2.3.0"}

TOOL_DEFINITIONS: list[dict[str, Any]] = [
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
        "description": "审计 .eprj3 工程原理图 BOM，区分立创 Basic/Extended 库（兼容中英文标签）并输出无损阻容降本替代方案。",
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
        "description": "启动 4-Agent 受控改版流水线执行投产自愈或增量 ECO，自动校验约束锁并在越界或格式退化时执行 SHA-256 字节级回滚。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "源 .eprj3 工程文件夹路径"},
                "instruction": {"type": "string", "description": "自然语言改版或一键排雷自愈指令"},
                "anchors": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "锚点位号列表",
                },
                "live_eda": {"type": "boolean", "default": False, "description": "是否联动桌面嘉立创EDA客户端跑 SCH/PCB DRC"},
                "provider": {"type": "string", "default": "deterministic", "description": "规划引擎 ID，默认 deterministic"},
                "work_dir": {"type": "string", "description": "可选隔离工作副本目录路径"},
            },
            "required": ["project_dir", "instruction", "anchors"],
        },
    },
    {
        "name": "export_jlcpcb_pack",
        "description": "导出嘉立创 SMT 投产交付包：jlcpcb_bom.csv、jlcpcb_cpl.csv、离线签核 signoff_report.html 与 JSON 汇总。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_dir": {"type": "string", "description": "目标 .eprj3 工程文件夹路径"},
                "out_dir": {"type": "string", "description": "交付包输出目录路径"},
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
]


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """分发执行单个 MCP 工具并返回 JSON 可序列化字典。"""
    if name == "signoff_eprj3":
        proj = load_project(Path(arguments["project_dir"]))
        so = run_hardware_signoff(proj)
        dfm = run_pcb_dfm_audit(proj)
        return {
            "project_name": proj.name,
            "signoff": so.model_dump(mode="json"),
            "dfm": dfm.model_dump(mode="json"),
        }

    if name == "inspect_eprj3_bom_cost":
        proj = load_project(Path(arguments["project_dir"]))
        bom = audit_bom_and_supply_chain(proj)
        so = run_hardware_signoff(proj)
        return {
            "project_name": proj.name,
            "bom": bom.model_dump(mode="json"),
            "cost_optimizations": [c.model_dump(mode="json") for c in so.cost_optimizations],
            "total_potential_savings_rmb": so.total_potential_savings_rmb,
        }

    if name == "compute_eco_impact":
        proj = load_project(Path(arguments["project_dir"]))
        anchors = [str(x) for x in arguments.get("anchors", [])]
        hops = int(arguments.get("hops", 1))
        impact = compute_impact_subgraph(proj, target_designators=anchors, hops=hops, ignore_power_nets=True)
        lock = suggest_constraint_locks(proj, impact, lock_untouched=True)
        return {
            "project_name": proj.name,
            "impact": impact.model_dump(mode="json"),
            "constraint_lock": lock.model_dump(mode="json"),
        }

    if name == "run_safe_eco":
        req = EcoRequest(
            project_dir=Path(arguments["project_dir"]),
            instruction=str(arguments["instruction"]),
            target_designators=[str(x) for x in arguments.get("anchors", [])],
            live_eda=bool(arguments.get("live_eda", False)),
            provider=str(arguments.get("provider", "deterministic")),
            work_dir=Path(arguments["work_dir"]) if arguments.get("work_dir") else None,
        )
        res = EcoMultiAgentOrchestrator().run(req)
        return res.model_dump(mode="json")

    if name == "export_jlcpcb_pack":
        proj = load_project(Path(arguments["project_dir"]))
        files = export_production_pack(proj, Path(arguments["out_dir"]))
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

    raise ValueError(f"未知 MCP 工具: {name}")


def handle_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 2.0 消息；通知类消息无 id 时返回 None。"""
    method = str(msg.get("method") or "")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or ("id" not in msg and method.startswith("notifications/")):
        return None

    if req_id is None and "id" not in msg:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        try:
            data = _call_tool(tool_name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"执行 {tool_name} 失败: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_server() -> None:
    """运行标准输入输出的 MCP JSON-RPC 2.0 服务端。"""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        if isinstance(msg, dict):
            resp = handle_jsonrpc_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
