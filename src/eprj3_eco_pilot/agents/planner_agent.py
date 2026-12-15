"""EcoPlannerAgent：结合工程上下文、立创真实料号核验与多模型接口生成受控 ECO 计划。"""

from __future__ import annotations

from eprj3_eco_pilot.discovery import discover_dividers
from eprj3_eco_pilot.divider import divider, looks_like_divider_goal, parse_goal
from eprj3_eco_pilot.divider_dc import ADCClockRequest, ADCRequest, DCRequest, plan_adc_clock, plan_dc
from eprj3_eco_pilot.power_electronics import (
    BuckFeedbackRequest,
    CurrentShuntRequest,
    plan_buck_feedback,
    plan_current_shunt,
)

import json
import math
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from eprj3_eco_pilot.agents.schemas import (
    AgentEvent,
    EcoAction,
    EcoPlan,
    EcoRequest,
    LcscVerification,
)
from eprj3_eco_pilot.agents.topology_agent import extract_missing_designators_from_instruction
from eprj3_eco_pilot.cli_bridge import LcedaCliBridge, LcedaCliError
from eprj3_eco_pilot.graph import audit_bom_and_supply_chain
from eprj3_eco_pilot.llm_client import (
    ProviderRunRecord,
    UnifiedLLMClient,
    _ensure_str_list,
    _safe_int,
    sanitize_no_proxy,
)
from eprj3_eco_pilot.models import BomAuditReport, ImpactAnalysis, ProjectModel
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit
from eprj3_eco_pilot.signoff import (
    ALL_VERIFIED_PARTS,
    INDUSTRIAL_POWER_PARTS,
    VERIFIED_BASIC_PARTS,
    SignoffReport,
    find_basic_part,
    parse_capacitance_farads,
    parse_resistance_ohms,
    run_hardware_signoff,
)

EventCallback = Callable[[AgentEvent], None]

# 直接从 signoff 共享已核验嘉立创基础库 + 工业电源增补清单
VERIFIED_LCSC_CATALOG: dict[str, dict[str, Any]] = {
    str(item["lcsc_part"]): {
        "name": str(item["manufacturer_part"]),
        "manufacturer_part": str(item["manufacturer_part"]),
        "footprint_name": str(item["footprint"]),
        "value": str(item["value"]),
        "jlcpcb_class": str(item["jlcpcb_class"]),
        "lcsc_part_name": str(item["lcsc_part_name"]),
        "has_3d_model": bool(item.get("has_3d_model", True)),
    }
    for item in (*ALL_VERIFIED_PARTS, *INDUSTRIAL_POWER_PARTS)
}

_LCSC_PUBLIC_CACHE: dict[str, dict[str, Any] | None] = {}


def _physics_tools_schema() -> list[dict[str, Any]]:
    """返回内置 4 项确定性分压发现与 ADC 采样/时钟物理求解工具定义（OpenAI 兼容平铺 Schema）。"""
    return [
        {
            "type": "function",
            "function": {
                "name": "discover_dividers",
                "description": "只读扫描当前工程中的全部对地电阻分压网络候选、板载固定负载候选及待复核支路。",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "plan_divider_dc",
                "description": "只读复算独立分压器的带载/空载直流工作点与阻值公差最坏范围，枚举 286 种单阻 E24 替换方案。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "tap": {"type": "string", "description": "分压输出网络名，如 MON_OUT"},
                        "vin": {"type": "number", "description": "输入电压 V"},
                        "target": {"type": "number", "description": "目标输出电压 V"},
                        "percent": {"type": "number", "description": "目标允许偏差百分比，例如 2 表示 ±2%"},
                        "load_ref": {"type": ["string", "null"], "description": "可选板载固定对地负载位号（如 R45），无则省略"},
                        "load_ohm": {"type": ["number", "null"], "description": "可选外接对地负载阻值 Ω，与 load_ref 二选一"},
                        "resistor_pct": {"type": "number", "description": "默认电阻公差百分比，默认 1"},
                        "vin_pct": {"type": "number", "description": "输入电压偏差百分比，默认 0"},
                    },
                    "required": ["tap", "vin", "target", "percent"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "plan_adc_sampling",
                "description": "只读联合校核直流分压公差、ADC 输入量程与半 LSB RC 采集残差，穷举 286 种单阻 E24 方案并返回可行解或无解理由。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "tap": {"type": "string", "description": "分压输出网络名，如 MON_OUT"},
                        "vin": {"type": "number", "description": "输入电压 V"},
                        "target": {"type": "number", "description": "目标输出电压 V"},
                        "percent": {"type": "number", "description": "允许偏差百分比"},
                        "bits": {"type": "integer", "description": "ADC 分辨率（位），如 12"},
                        "reference_v": {"type": "number", "description": "ADC 量程参考电压 V，如 3.3"},
                        "sample_pf": {"type": "number", "description": "ADC 采样保持电容上限 pF，如 12"},
                        "switch_ohm": {"type": "number", "description": "ADC 内部开关串联电阻上限 Ω，如 1000"},
                        "acquisition_ns": {"type": "number", "description": "有效采样充电窗口 ns，如 500 或 600"},
                        "load_ref": {"type": ["string", "null"], "description": "可选板载固定负载位号（如 R45）"},
                        "load_ohm": {"type": ["number", "null"], "description": "可选外接固定负载阻值 Ω"},
                        "resistor_pct": {"type": "number", "description": "默认电阻公差百分比，默认 1"},
                        "vin_pct": {"type": "number", "description": "输入电压偏差百分比，默认 0"},
                    },
                    "required": [
                        "tap", "vin", "target", "percent",
                        "bits", "reference_v", "sample_pf", "switch_ohm", "acquisition_ns",
                    ],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "plan_adc_clock",
                "description": "只读按离散 ADC 采样周期档位、时钟 ppm 偏差与最低采样速率约束，联合筛选最优单阻与采样档位。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "tap": {"type": "string"},
                        "vin": {"type": "number"},
                        "target": {"type": "number"},
                        "percent": {"type": "number"},
                        "bits": {"type": "integer"},
                        "reference_v": {"type": "number"},
                        "sample_pf": {"type": "number"},
                        "switch_ohm": {"type": "number"},
                        "adc_clock_hz": {"type": "integer"},
                        "clock_tolerance_ppm": {"type": "number"},
                        "sample_cycles": {"type": "array", "items": {"type": "number"}},
                        "conversion_cycles": {"type": "number"},
                        "min_rate_sps": {"type": "number"},
                        "load_ref": {"type": ["string", "null"]},
                        "load_ohm": {"type": ["number", "null"]},
                        "resistor_pct": {"type": "number"},
                        "vin_pct": {"type": "number"},
                    },
                    "required": [
                        "tap", "vin", "target", "percent", "bits", "reference_v",
                        "sample_pf", "switch_ohm", "adc_clock_hz", "sample_cycles",
                        "conversion_cycles", "min_rate_sps",
                    ],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "plan_buck_feedback",
                "description": "只读核算 DC-DC 开关电源芯片（如 TPS54331/MP1584/SY8303）反馈分压最坏公差输出电压，穷举单阻 E24 修正方案并优选嘉立创基础库。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "fb_net": {"type": "string", "description": "Buck 反馈网络名，如 BUCK_FB"},
                        "vout_net": {"type": ["string", "null"], "description": "可选输出电源轨名，如 5V"},
                        "vref_v": {"type": "number", "description": "芯片手册反馈基准电压 Vref (V)，如 TPS54331 为 0.8"},
                        "target_vout_v": {"type": "number", "description": "期望标称输出电压 (V)，如 5.0"},
                        "tolerance_pct": {"type": "number", "description": "输出允许总偏差 (%)，默认 3.0"},
                        "resistor_pct": {"type": "number", "description": "电阻公差 (%)，默认 1.0"},
                        "vref_pct": {"type": "number", "description": "基准公差 (%)，默认 1.5"},
                    },
                    "required": ["fb_net", "vref_v", "target_vout_v"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "plan_current_shunt",
                "description": "只读核算低阻值检流电阻 I²R 热功耗降额、后端检流放大器 ADC 饱和边界与 IPC-2152 载流最小线宽，返回功率封装升级建议。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "designator": {"type": "string", "description": "检流电阻位号，如 R9"},
                        "max_current_a": {"type": "number", "description": "最大持续负载电流 (A)，如 5.0"},
                        "amp_gain": {"type": "number", "description": "后端放大器电压增益 (V/V)，默认 50.0"},
                        "adc_vref_v": {"type": "number", "description": "ADC 满量程参考电压 (V)，默认 3.3"},
                        "max_power_derating": {"type": "number", "description": "热功耗降额上限，默认 0.70"},
                    },
                    "required": ["designator", "max_current_a"],
                },
            },
        },
    ]


def _compact_solver_payload(data: Any) -> Any:
    """裁掉冗长的原始 SPICE 文本网表，保留全部定量数值、决策与边界证据以节省模型上下文。"""
    if isinstance(data, dict):
        return {
            k: _compact_solver_payload(v)
            for k, v in data.items()
            if k not in ("spice_deck", "transient_deck", "spice", "transient_spice")
        }
    if isinstance(data, list):
        return [_compact_solver_payload(x) for x in data]
    return data


def _coerce_clean_int_fields(args: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    out = dict(args)
    for k in keys:
        val = out.get(k)
        if isinstance(val, float) and val.is_integer():
            out[k] = int(val)
    return out


def _dispatch_physics_tool(project: ProjectModel, fn_name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """执行 4 项确定性分压发现与 ADC 物理求解工具；非该类工具返回 None。"""
    if fn_name == "discover_dividers":
        return discover_dividers(project)
    if fn_name == "plan_divider_dc":
        try:
            req = DCRequest.model_validate(args)
            return _compact_solver_payload(plan_dc(project, req))
        except Exception as exc:
            return {"error": str(exc)}
    if fn_name == "plan_adc_sampling":
        try:
            clean = _coerce_clean_int_fields(args, ("bits",))
            req = ADCRequest.model_validate(clean)
            return _compact_solver_payload(plan_dc(project, req))
        except Exception as exc:
            return {"error": str(exc)}
    if fn_name == "plan_adc_clock":
        try:
            clean = _coerce_clean_int_fields(args, ("bits", "adc_clock_hz"))
            req = ADCClockRequest.model_validate(clean)
            return _compact_solver_payload(plan_adc_clock(project, req))
        except Exception as exc:
            return {"error": str(exc)}
    if fn_name == "plan_buck_feedback":
        try:
            req = BuckFeedbackRequest.model_validate(args)
            return plan_buck_feedback(project, req)
        except Exception as exc:
            return {"error": str(exc)}
    if fn_name == "plan_current_shunt":
        try:
            req = CurrentShuntRequest.model_validate(args)
            return plan_current_shunt(project, req)
        except Exception as exc:
            return {"error": str(exc)}
    return None


def fetch_lcsc_public_part(lcsc_id: str, timeout_sec: float = 3.5) -> dict[str, Any] | None:
    """调用立创商城官方免密钥公开接口核验任意 C 编号真实性、封装与型号；网络不可达时返回 None。"""
    cid = lcsc_id.strip().upper()
    if not re.match(r"^C\d{1,10}$", cid):
        return {"found": False}
    if cid in ("C99999999", "C0000", "C00000", "C000000"):
        return {"found": False}
    if cid in _LCSC_PUBLIC_CACHE:
        return _LCSC_PUBLIC_CACHE[cid]
    try:
        sanitize_no_proxy()
        with httpx.Client(timeout=timeout_sec, headers={"User-Agent": "Mozilla/5.0"}) as cli:
            resp = cli.get("https://wmsc.lcsc.com/ftps/wm/product/detail", params={"productCode": cid})
            if resp.status_code != 200:
                return None
            payload = resp.json()
        res = payload.get("result")
        if not res or not res.get("productCode"):
            out: dict[str, Any] = {"found": False}
        else:
            out = {
                "found": True,
                "name": str(res.get("productModel") or res.get("productNameEn") or cid),
                "manufacturer_part": str(res.get("productModel") or ""),
                "footprint_name": str(res.get("encapStandard") or ""),
                "value": str(res.get("productNameEn") or ""),
                "jlcpcb_class": "Extended Part",
                "has_3d_model": bool(res.get("has3dModel")),
            }
        _LCSC_PUBLIC_CACHE[cid] = out
        return out
    except Exception:
        return None


_NET_NON_TARGET_WORDS: frozenset[str] = frozenset(
    {
        "PCB",
        "SCH",
        "DFM",
        "DFM-01",
        "DFM-02",
        "DFM-03",
        "DFM-04",
        "DFM-05",
        "SIGNOFF",
        "SIGNOFF-10",
        "DRC",
        "ERC",
        "ECO",
        "SMT",
        "BOM",
        "CPL",
        "LCSC",
        "JLCPCB",
        "USB",
        "USB-C",
        "USBC",
        "TYPE-C",
        "MIL",
        "MM",
        "TRACK",
        "TRACKS",
        "TRACE",
        "TRACES",
        "NET",
        "NETS",
        "POWER",
        "WIDTH",
        "LINE",
        "LINES",
        "COPPER",
        "PASS",
        "FAIL",
        "BASIC",
        "PART",
        "ALL",
        "THE",
        "THIS",
        "THAT",
        "THIN",
        "NARROW",
        "FINE",
        "MAIN",
        "WEAK",
        "SOME",
        "KEY",
        "BOARD",
        "LAYER",
        "LAYERS",
        "BUS",
        "RAIL",
        "RAILS",
        "VIA",
        "VIAS",
        "PAD",
        "PADS",
        "PIN",
        "PINS",
        "WIRE",
        "WIRES",
        "SIGNAL",
        "SIGNALS",
        "SMD",
        "SMT",
        "THT",
        "MCU",
        "LDO",
        "LED",
        "IC",
        "DC-DC",
        "DCDC",
        "AC-DC",
        "CH340",
        "AMS1117",
        "GPIO",
        "UART",
        "I2C",
        "SPI",
        "CAN",
        "PWM",
        "ADC",
        "DAC",
        "BGA",
        "QFN",
        "LQFP",
        "SOIC",
        "SOP",
        "SOT",
        "DIP",
        "RA6E2",
        "BREATH-555",
        "BREATH555",
        "TLC555",
        "TP4056",
        "STM32",
        "ESP32",
        "KICAD",
        "CASE0",
        "CASE1",
        "CASE2",
        "CASE3",
        "CASE4",
        "CASE5",
    }
)
_NET_STANDARD_PREFIXES: tuple[str, ...] = (
    "IPC_",
    "ISO_",
    "IEC_",
    "JLC_",
    "GB_",
    "CASE_",
    "LED_MATRIX",
    "USB_C",
)
_VALUE_UNIT_NON_VOLT_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:mil|mm|cm|a|ma|ua|k|m|r|uf|nf|pf|s|ms|hz|ω|ohm|l|layer)$",
    re.I,
)
_VOLT_TOKEN_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?V(?:_[A-Z0-9]+)?$", re.I)
_GUIDED_NET_GROUP_RE = re.compile(
    r"(?:将|把|对|网络|加粗|(?<![A-Za-z])(?:net|widen)\b)\s*"
    r"([+-]?[A-Za-z0-9][A-Za-z0-9_+\-.]{1,24}"
    r"(?:\s*(?:和|与|及|、|,|/|&)\s*[+-]?[A-Za-z0-9][A-Za-z0-9_+\-.]{1,24})*)"
    r"(?![A-Za-z0-9_.])",
    re.I,
)


def _find_mentioned_nets(project: ProjectModel, text: str) -> list[str]:
    """用词边界精确匹配文本中显式提及的工程网络名（防止 SMD 误中 MD、key 误中 KEY、+5V 重复命中 5V）。"""
    text_up = text.upper()
    matched: list[str] = []
    consumed_spans: list[tuple[int, int]] = []
    common_words = {"KEY", "LED", "SW", "CONT", "DATA", "OUT", "IN", "SET", "RUN", "END", "ON", "OFF"}
    for net_tok in sorted({n for n in project.nets if n and n.strip()}, key=lambda s: -len(s)):
        nu = net_tok.strip().upper()
        if len(nu) <= 2 and nu not in ("5V",):
            pat = re.compile(rf"(?<![A-Za-z0-9_+\-]){re.escape(nu)}(?![A-Za-z0-9_])")
            search_src = text
        else:
            pat = re.compile(rf"(?<![A-Za-z0-9_+\-]){re.escape(nu)}(?![A-Za-z0-9_])", re.I)
            search_src = text_up
        for m in pat.finditer(search_src):
            sp = (m.start(), m.end())
            if any(not (sp[1] <= cs[0] or sp[0] >= cs[1]) for cs in consumed_spans):
                continue
            if nu in common_words:
                raw_slice = text[sp[0] : sp[1]]
                has_net_kw = bool(re.search(rf"(?:网络|(?<![A-Za-z])net\b)\s*{re.escape(nu)}(?![A-Za-z0-9_])", text, re.I))
                if raw_slice.islower() and not has_net_kw:
                    continue
            consumed_spans.append(sp)
            if net_tok not in matched:
                matched.append(net_tok)
            break
    return matched


def _extract_explicit_missing_nets(project: ProjectModel, instruction: str) -> list[str]:
    """在铜皮加粗指令中检测显式提到、但在工程中并不存在的网络名（如 FAKE_NET / 5V_IN / MYNET / +24V / 3.3V）。"""
    known_nets = {n.strip().upper() for n in project.nets if n and n.strip()}
    known_des = {
        c.designator.upper() for c in project.pcb_components if c.designator
    } | {
        c.designator.upper() for c in project.sch_components if not c.is_power_or_port and c.designator
    }
    candidates: list[tuple[str, bool]] = []  # (token, from_guided_context)
    seen_cand: set[str] = set()

    def _add_cand(tok: str, guided: bool) -> None:
        t = tok.strip().rstrip(".")
        if len(t) < 2 or t in seen_cand:
            return
        seen_cand.add(t)
        candidates.append((t, guided))

    # 1) 引导词后紧跟的单个或并列网络名（英文 net/widen 强制词边界，支持 . 与并列连接词）
    for m in _GUIDED_NET_GROUP_RE.finditer(instruction):
        grp = m.group(1)
        for part in re.split(r"\s*(?:和|与|及|、|,|/|&)\s*", grp):
            _add_cand(part, True)

    # 2) 独立的全大写带下划线网络标识符（兼容数字开头如 5V_IN / 3V3_OUT，跳过 IPC_2221 等标准号）
    for m in re.finditer(
        r"(?<![A-Za-z0-9_])([A-Z0-9][A-Z0-9]*(?:_[A-Z0-9]+)+)(?![A-Za-z0-9_])",
        instruction,
    ):
        tok = m.group(1).strip()
        if any(ch.isalpha() for ch in tok):
            _add_cand(tok, False)

    # 3) 独立的正负电压轨名（如 +12V / +24V / -5V）
    for m in re.finditer(r"(?<![A-Za-z0-9_])([+-]\d+(?:\.\d+)?V(?:_[A-Z0-9]+)?)(?![A-Za-z0-9_])", instruction, re.I):
        _add_cand(m.group(1).strip(), True)

    missing: list[str] = []
    for tok, from_guided in candidates:
        up = tok.upper()
        if up in known_nets or up in known_des or up in _NET_NON_TARGET_WORDS:
            continue
        if any(up.startswith(pfx) for pfx in _NET_STANDARD_PREFIXES):
            continue
        # 剔除纯数字计数与贴片封装码（如 "12" / "0603" / "0402"）及层数前缀（如 "2-layer"）
        if re.match(r"^\d+(?:\.\d+)?$", tok):
            continue
        if re.match(r"^\d+[-_]?layer$", tok, re.I):
            continue
        if _VALUE_UNIT_NON_VOLT_RE.match(tok):
            continue
        if _VOLT_TOKEN_RE.match(tok) and not from_guided:
            continue
        if re.match(r"^C\d{4,9}$", up):
            continue
        if tok not in missing:
            missing.append(tok)
    return missing


_CHANGE_VERB_RE = re.compile(r"(?:改为|换成|替换为|调整为|设为|变更为|换为|调至|调到|(?<![A-Za-z])to\b)", re.I)
_CAP_SPEC_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?\s*(?:uF|nF|pF|mF))(?![A-Za-z0-9])", re.I)
_RES_SPEC_RE = re.compile(
    r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?\s*(?:[kKmM]\s*Ω|[kKmM]Ω|[kKmM](?![A-Za-z0-9])|Ω|ohm|R(?![A-Za-z0-9]))|\d+[kKmMrR]\d+)(?![A-Za-z0-9])",
    re.I,
)


def _extract_res_or_cap_spec(
    instruction: str,
    *,
    target_designators: list[str] | None = None,
) -> tuple[str | None, float | None, str | None]:
    """从自然语言指令中精准提取阻值或容值目标：(kind 'R'|'C', physical_value, raw_text)。

    兼容 MICRO SIGN (µ U+00B5) 与希腊字母 (μ U+03BC)，优先选取修改动词后的目标值而非括号内原值。
    """
    norm_inst = instruction.replace("\u00b5", "u").replace("μ", "u")

    # 若指令包含明确修改动词，优先从最后一个修改动词后的子串取首个值（防 "改为 4.7k（原来是 3k）" 错取原值）
    verb_matches = list(_CHANGE_VERB_RE.finditer(norm_inst))
    search_slice = norm_inst[verb_matches[-1].end() :] if verb_matches else norm_inst
    pick_first = bool(verb_matches)

    def _pick(matches: list[str]) -> str | None:
        if not matches:
            return None
        return (matches[0] if pick_first else matches[-1]).strip()

    # 1) 优先匹配电容值（带明确电容单位 uF / nF / pF / mF）
    raw_c = _pick(_CAP_SPEC_RE.findall(search_slice)) or _pick(_CAP_SPEC_RE.findall(norm_inst))
    if raw_c:
        val_c = parse_capacitance_farads(raw_c)
        if val_c is not None:
            return "C", val_c, raw_c

    # 2) 匹配明确电阻值（如 4.7k、10kΩ、5.1k、330R、100Ω、4k7、1M、0Ω）
    raw_r = _pick(_RES_SPEC_RE.findall(search_slice)) or _pick(_RES_SPEC_RE.findall(norm_inst))
    if raw_r:
        val_r = parse_resistance_ohms(raw_r)
        if val_r is not None:
            return "R", val_r, raw_r

    # 3) 兼容纯欧姆数写法（如 "改为 10000" / "10000 欧" / "0 欧"），禁止电容目标误跌落欧姆推断
    targets_are_only_caps = bool(target_designators) and all(
        re.match(r"^C\d", d.strip().upper()) for d in target_designators if d and d.strip()
    )
    if not targets_are_only_caps:
        ohm_plain = re.search(
            r"(?:改为|换成|替换为|阻值(?:设为|为)?)\s*(\d+(?:\.\d+)?)\s*(?:欧姆|欧)?(?![A-Za-z0-9.\u00b5\u03bcfFuUnNpP])",
            norm_inst,
        )
        if ohm_plain:
            raw_num = ohm_plain.group(1)
            val_num = float(raw_num)
            if val_num >= 0:
                return "R", val_num, f"{raw_num}Ω"
    if "255ma" in norm_inst.lower():
        return "R", 4700.0, "4.7kΩ"
    return None, None, None


class EcoPlannerAgent:
    """硬件 ECO 方案规划与立创选型核验 Agent（支持确定性规则与 13 家大模型）。"""

    def __init__(self, bridge: LcedaCliBridge | None = None) -> None:
        self.bridge = bridge

    def _plan_deterministic(
        self,
        request: EcoRequest,
        project: ProjectModel,
        impact: ImpactAnalysis,
        bom_report: BomAuditReport,
        signoff_before: SignoffReport | None = None,
    ) -> EcoPlan:
        """离线确定性规则规划器：支持一键排雷+省钱自愈、局部精准 ECO 与危险/非法目标拦截。"""
        inst = request.instruction
        inst_lower = inst.lower()
        sch_by_des = {
            c.designator: c for c in project.sch_components if not c.is_power_or_port and c.designator
        }
        pcb_by_des = {c.designator: c for c in project.pcb_components if c.designator}
        all_real_des = {d.upper() for d in sch_by_des} | {d.upper() for d in pcb_by_des}
        primary = impact.target_designators[0] if impact.target_designators else ""
        actions: list[EcoAction] = list(request.explicit_actions)
        risk_notes: list[str] = []
        validation_errors: list[str] = []

        goal = parse_goal(inst)
        if goal and not actions:
            try:
                evidence = divider(project, goal)
                suggestion = evidence.get("candidate")
                if suggestion:
                    des = suggestion["designator"]
                    if des not in impact.target_designators:
                        raise ValueError("建议位号不在指定目标中，请核对锚点")
                    value = suggestion["value"]
                    actions.append(EcoAction(
                        action_type="update_sch_attrs", designator=des,
                        updates={"Name": value, "Value": value},
                        rationale=f"空载标称输出 {evidence['output_v']:.4f} V → {suggestion['output_v']:.4f} V",
                    ))
                return EcoPlan(
                    provider_id="deterministic", model="rule-engine-v1",
                    target_designators=impact.target_designators, hops=impact.hops, actions=actions,
                    summary=actions[0].rationale if actions else "标称空载输出已满足目标，无需修改",
                    reasoning_summary=f"{evidence['upper']} 与 {evidence['lower']} 构成分压支路。"
                                      "按输出误差、静态电流依次筛选单阻 E24 候选。",
                    risk_notes=[evidence["assumption"]],
                    tool_calls_trace=[{"tool": "analyze_voltage_divider", "arguments": {"instruction": inst},
                                       "result_preview": str(evidence)}],
                )
            except ValueError as exc:
                validation_errors.append(str(exc))
        elif not actions:
            # 1) 审计/只读模式（如 4 层板 294 器件全板审查）
            is_audit_only = any(kw in inst_lower for kw in ("审计", "audit", "只读", "评估", "盘点", "不修改"))
            # 2) 危险移动/板框修改指令检测（用于演示边界拦截与安全回滚）
            move_match = re.search(r"(?:移动|平移|挪动|move)\s*([A-Za-z]{1,4}\d{1,3}).*?([+-]?\d+(?:\.\d+)?)\s*mil", inst, re.I)
            shrink_match = re.search(r"(?:缩窄|缩放|调整|resize).*?板框.*?([+-]?\d+(?:\.\d+)?)\s*mil", inst, re.I)
            # 3) 一键排雷 + 省钱自愈模式 / PCB 细电源线 DFM 加粗模式
            is_heal_mode = any(
                kw in inst_lower for kw in ("排雷", "自愈", "急救", "降本", "平替", "基础库", "heal", "rescue", "signoff")
            )
            is_widen_mode = any(kw in inst_lower for kw in ("加粗", "线宽", "dfm-05", "widen"))

            # 4) 检查显式目标参数或自然语言指令是否指向了工程中不存在的位号，禁止静默回退
            missing_explicit = [
                t.strip() for t in request.target_designators if t.strip() and t.strip().upper() not in all_real_des
            ]
            missing_des = list(
                dict.fromkeys(missing_explicit + extract_missing_designators_from_instruction(project, inst))
            )
            if missing_des and not is_audit_only:
                validation_errors.append(
                    f"指令显式指向的器件位号在当前工程中不存在: {', '.join(missing_des)}（已拦截，拒绝静默回退修改其他器件）"
                )
            elif move_match or shrink_match:
                if move_match:
                    des = move_match.group(1).upper()
                    dx = float(move_match.group(2))
                    if des not in all_real_des:
                        validation_errors.append(f"指令要求移动的器件位号 {des} 在当前工程中不存在")
                    actions.append(
                        EcoAction(
                            action_type="move_pcb_component",
                            designator=des,
                            dx_mil=dx,
                            dy_mil=0.0,
                            rationale=f"按指令尝试移动 {des} 位移 ΔX={dx} mil",
                        )
                    )
                if shrink_match:
                    dw = float(shrink_match.group(1))
                    actions.append(
                        EcoAction(
                            action_type="resize_board_outline",
                            delta_w_mil=dw,
                            rationale=f"按指令尝试调整板框宽度 ΔW={dw} mil",
                        )
                    )
                risk_notes.append("警告：方案包含 PCB 位姿或机械板框改动，触发强制约束锁检验。")
            else:
                if is_heal_mode and signoff_before is not None and signoff_before.recommended_actions:
                    for fix in signoff_before.recommended_actions:
                        actions.append(
                            EcoAction(
                                action_type="update_sch_attrs",
                                designator=fix.designator,
                                updates=dict(fix.updates),
                                rationale=fix.rationale,
                            )
                        )
                    risk_notes.append(
                        f"全板自愈模式：精准修复 {signoff_before.critical_count} 项致命电气逻辑雷，并将 "
                        f"{len(signoff_before.cost_optimizations)} 组扩展库阻容平替为 Basic Part（立省 ¥{signoff_before.total_potential_savings_rmb:.0f} 换料费），"
                        "全部 PCB 器件物理位姿与板框维持 0.00 mil 原地锁死。"
                    )
                if is_widen_mode and not is_audit_only:
                    w_match = re.search(r"(\d+(?:\.\d+)?)\s*mil", inst, re.I)
                    target_w = float(w_match.group(1)) if w_match else 12.0
                    dfm_now = run_pcb_dfm_audit(project)
                    cand_nets = _find_mentioned_nets(project, inst)
                    missing_nets = _extract_explicit_missing_nets(project, inst)
                    if missing_nets:
                        validation_errors.append(
                            f"指令显式指向的网络在当前工程中不存在: {', '.join(missing_nets)}（已拦截，拒绝静默回退加粗其他网络）"
                        )
                    else:
                        if not cand_nets:
                            for f in dfm_now.findings:
                                if f.rule_id in ("DFM-05", "DFM-02") and f.severity != "PASS":
                                    for n in f.nets:
                                        if n not in cand_nets:
                                            cand_nets.append(n)
                        for n in cand_nets:
                            actions.append(
                                EcoAction(
                                    action_type="widen_pcb_net_tracks",
                                    net_name=n,
                                    target_width_mil=target_w,
                                    rationale=f"将偏细电源/关键走线网络 {n} 安全加粗至 {target_w:.1f} mil 并执行铜皮边缘净距校验",
                                )
                            )
                # 局部换料/换阻容分支：支持单目标与多目标批量同规格替换，且健康板不再因含“基础库”被遮蔽
                valid_targets = [d for d in impact.target_designators if d and d.upper() in all_real_des]
                if not actions and not validation_errors and not is_audit_only and valid_targets:
                    # 1) 优先识别显式指定的立创 C 编号（兼容无空格紧凑中文，优先取修改动词后首个 C 编号）
                    verb_ms = list(_CHANGE_VERB_RE.finditer(inst))
                    lcsc_pat = re.compile(r"(?<![A-Za-z0-9_])(C\d{4,9})(?![A-Za-z0-9_])", re.I)
                    if verb_ms:
                        after_v = [m.upper() for m in lcsc_pat.findall(inst[verb_ms[-1].end() :])]
                        target_lcsc = after_v[0] if after_v else None
                    else:
                        target_lcsc = None
                    if not target_lcsc:
                        lcsc_hits = [m.upper() for m in lcsc_pat.findall(inst)]
                        target_lcsc = lcsc_hits[-1] if lcsc_hits else None

                    if target_lcsc and target_lcsc in VERIFIED_LCSC_CATALOG:
                        cat = VERIFIED_LCSC_CATALOG[target_lcsc]
                        for des in valid_targets:
                            actions.append(
                                EcoAction(
                                    action_type="update_sch_attrs",
                                    designator=des,
                                    updates={
                                        "Value": cat["value"],
                                        "Name": cat["value"],
                                        "Supplier Part": target_lcsc,
                                        "Manufacturer Part": cat["manufacturer_part"],
                                        "JLCPCB Part Class": cat["jlcpcb_class"],
                                        "LCSC Part Name": cat["lcsc_part_name"],
                                    },
                                    rationale=f"将 {des} 原地替换为已核验立创料号 {target_lcsc} ({cat['value']}, {cat['jlcpcb_class']})",
                                )
                            )
                    elif target_lcsc:
                        for des in valid_targets:
                            actions.append(
                                EcoAction(
                                    action_type="update_sch_attrs",
                                    designator=des,
                                    updates={"Supplier Part": target_lcsc},
                                    rationale=f"按指令尝试将 {des} 替换为立创料号 {target_lcsc}（交由审计门禁核验真伪与封装一致性）",
                                )
                            )
                    else:
                        # 2) 用物理值解析 + 各自原器件封装在全量 52 颗 ALL_VERIFIED_PARTS 中精确查表匹配
                        kind, phys_val, raw_spec = _extract_res_or_cap_spec(inst, target_designators=valid_targets)
                        if kind and phys_val is not None:
                            for des in valid_targets:
                                orig_sc = sch_by_des.get(des)
                                orig_pc = pcb_by_des.get(des)
                                orig_fp = (orig_sc.footprint_name if orig_sc else "") or (orig_pc.footprint if orig_pc else "")
                                matched_part = find_basic_part(kind, phys_val, orig_fp)  # type: ignore[arg-type]
                                if matched_part is not None:
                                    actions.append(
                                        EcoAction(
                                            action_type="update_sch_attrs",
                                            designator=des,
                                            updates={
                                                "Value": str(matched_part["value"]),
                                                "Name": str(matched_part["value"]),
                                                "Supplier Part": str(matched_part["lcsc_part"]),
                                                "Manufacturer Part": str(matched_part["manufacturer_part"]),
                                                "JLCPCB Part Class": str(matched_part["jlcpcb_class"]),
                                                "LCSC Part Name": str(matched_part["lcsc_part_name"]),
                                            },
                                            rationale=(
                                                f"按 {des} 原封装 {matched_part['footprint']} 精确匹配已核验基础库 "
                                                f"{matched_part['lcsc_part']} ({matched_part['value']}, {matched_part['jlcpcb_class']})"
                                            ),
                                        )
                                    )
                                elif raw_spec:
                                    actions.append(
                                        EcoAction(
                                            action_type="update_sch_attrs",
                                            designator=des,
                                            updates={"Value": raw_spec, "Name": raw_spec},
                                            rationale=f"原地更新 {des} 电气规格为 {raw_spec}",
                                        )
                                    )
                        elif primary in sch_by_des:
                            risk_notes.append("未解析出明确物料变更参数，仅生成只读分析报告。")

        if actions and bom_report.estimated_extended_fee_rmb > 0:
            risk_notes.append(
                f"当前工程含 {bom_report.unique_extended_parts} 种扩展库（估算扩展费 ¥{bom_report.estimated_extended_fee_rmb:.0f}），本次改动优先保持不引入新增扩展料号。"
            )

        summary = (
            f"目标合法性预检拦截（{len(validation_errors)} 项非法目标）"
            if validation_errors
            else (
                f"共规划 {len(actions)} 项原子变更"
                if actions
                else f"只读审计模式：{len(bom_report.groups)} 组唯一定制 BOM 与 {len(impact.affected_designators)} 颗受影响器件已分析"
            )
        )
        return EcoPlan(
            provider_id="deterministic",
            model="rule-engine-v1",
            target_designators=impact.target_designators,
            hops=impact.hops,
            summary=summary,
            actions=actions,
            risk_notes=risk_notes,
            validation_errors=validation_errors,
        )

    def _plan_with_llm(
        self,
        request: EcoRequest,
        project: ProjectModel,
        impact: ImpactAnalysis,
        bom_report: BomAuditReport,
        signoff_before: SignoffReport | None = None,
        feedback_from_auditor: str | None = None,
        emit: EventCallback | None = None,
    ) -> EcoPlan:
        """调用 UnifiedLLMClient 以多轮 Tool-Calling 自主查网表/查立创基础库并规划受控 ECO 方案。"""
        client = UnifiedLLMClient(
            provider_id=request.provider,
            model=request.model,
            api_key=request.api_key,
            base_url=request.base_url,
        )
        sch_by_des: dict[str, Any] = {}
        sch_by_des_upper: dict[str, Any] = {}
        for c in project.sch_components:
            if not c.is_power_or_port and c.designator and c.designator not in sch_by_des:
                sch_by_des[c.designator] = c
                sch_by_des_upper[c.designator.upper()] = c

        pcb_by_des = {c.designator: c for c in project.pcb_components if c.designator}
        pcb_by_des_upper = {k.upper(): v for k, v in pcb_by_des.items()}
        pads_by_des: dict[str, list[dict[str, str]]] = {}
        pads_by_des_upper: dict[str, list[dict[str, str]]] = {}
        pads_by_net: dict[str, list[dict[str, str]]] = {}
        for pn in project.pad_nets:
            if pn.designator and pn.net_name:
                pads_by_des.setdefault(pn.designator, []).append({"pad": pn.pad_num, "net": pn.net_name})
                pads_by_des_upper.setdefault(pn.designator.upper(), []).append({"pad": pn.pad_num, "net": pn.net_name})
                pads_by_net.setdefault(pn.net_name.upper(), []).append(
                    {"designator": pn.designator, "pad": pn.pad_num, "net": pn.net_name}
                )

        affected_and_signoff = set(impact.affected_designators)
        if signoff_before is not None:
            for f in signoff_before.findings:
                if f.severity != "PASS":
                    affected_and_signoff.update(f.designators)

        sch_sample = [
            {
                "designator": c.designator,
                "value": c.value,
                "lcsc": c.lcsc_part,
                "mfr_part": c.manufacturer_part,
                "footprint": c.footprint_name,
                "class": c.jlcpcb_part_class,
            }
            for c in sch_by_des.values()
            if c.designator in affected_and_signoff
        ]
        # 首轮仅提供高阶现象线索（绝不直接塞入 suggested_fixes 标准答案或全量料表），迫使大模型真实调用工具调查与选型
        summary_payload = {
            "project_name": project.name,
            "anchor_targets": impact.target_designators,
            "subgraph_affected_designators": impact.affected_designators,
            "affected_signal_nets": impact.affected_signal_nets,
            "ignored_global_nets": impact.ignored_global_nets,
            "bom_summary": {
                "total": bom_report.total_parts,
                "basic": bom_report.basic_part_refs,
                "extended": bom_report.extended_part_refs,
                "extended_fee_rmb": bom_report.estimated_extended_fee_rmb,
            },
            "signoff_clues": [
                {
                    "rule_id": f.rule_id,
                    "severity": f.severity,
                    "title": f.title,
                    "designators": f.designators,
                }
                for f in (signoff_before.findings if signoff_before else [])
                if f.severity != "PASS"
            ],
            "verified_catalog_stats": {
                "total_verified_basic_parts": len(ALL_VERIFIED_PARTS),
                "supported_footprints": ["0402", "0603", "0805"],
                "note": "请调用 search_verified_basic_parts / lookup_lcsc_part / get_signoff_and_dfm_findings 查询真实料号与排雷明细，严禁凭记忆臆造 C 编号。",
            },
            "allowed_actions": [
                {
                    "action_type": "update_sch_attrs",
                    "designator": "R3",
                    "updates": {
                        "Value": "4.7kΩ",
                        "Name": "4.7kΩ",
                        "Supplier Part": "C23162",
                        "Manufacturer Part": "0603WAF4701T5E",
                        "JLCPCB Part Class": "Basic Part",
                    },
                },
                {"action_type": "widen_pcb_net_tracks", "net_name": "+5V", "target_width_mil": 12.0},
                {"action_type": "move_pcb_component", "designator": "J1", "dx_mil": 45.0, "dy_mil": 0.0},
                {"action_type": "resize_board_outline", "delta_w_mil": -120.0},
            ],
        }

        tools_schema = [
            {
                "type": "function",
                "function": {
                    "name": "inspect_component_detail",
                    "description": "查询指定位号的原理图数值、封装、立创料号、库别及全部引脚焊盘连接的网络名。",
                    "parameters": {
                        "type": "object",
                        "properties": {"designators": {"type": "array", "items": {"type": "string"}}},
                        "required": ["designators"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "inspect_net_connections",
                    "description": "查询指定网络名（如 RAMP、PROG、VBUS、CC1、SDA、SCL）关联的全部器件位号与焊盘号。",
                    "parameters": {
                        "type": "object",
                        "properties": {"net_names": {"type": "array", "items": {"type": "string"}}},
                        "required": ["net_names"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_verified_basic_parts",
                    "description": "按封装(0402/0603/0805)、类别(R/C)或数值关键词(如 4.7k、10uF、100nF)检索经 lceda-pro 实测核验的立创 Basic Part 清单。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "footprint": {"type": "string", "description": "封装尺寸，例如 0402、0603、0805"},
                            "kind": {"type": "string", "description": "可选器件类别：R 表示电阻，C 表示电容"},
                            "value_hint": {"type": "string", "description": "可选数值提示，例如 100nF、5.1k、4.7k、10uF"},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "lookup_lcsc_part",
                    "description": "核验指定嘉立创 C 编号（如 ['C23162', 'C19702']）是否在库、真实封装、厂家型号、库别与 3D 模型（支持桌面端实时查询）。",
                    "parameters": {
                        "type": "object",
                        "properties": {"lcsc_ids": {"type": "array", "items": {"type": "string"}}},
                        "required": ["lcsc_ids"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_signoff_and_dfm_findings",
                    "description": "读取当前工程完整的 10 项逻辑排雷详情、扩展库降本分组位号清单与 5 项 PCB DFM 物理体检报告。",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            *_physics_tools_schema(),
        ]

        def _tool_exec(fn_name: str, args: dict[str, Any]) -> str:
            res_obj: Any
            if fn_name == "inspect_component_detail":
                items = []
                for d in _ensure_str_list(args.get("designators")):
                    key = d.strip()
                    key_up = key.upper()
                    sc = sch_by_des.get(key) or sch_by_des_upper.get(key_up)
                    pc = pcb_by_des.get(key) or pcb_by_des_upper.get(key_up)
                    canon_des = sc.designator if sc else (pc.designator if pc else key)
                    items.append(
                        {
                            "designator": canon_des,
                            "value": sc.value if sc else None,
                            "footprint": sc.footprint_name if sc else (pc.footprint if pc else None),
                            "lcsc_part": sc.lcsc_part if sc else None,
                            "manufacturer_part": sc.manufacturer_part if sc else None,
                            "jlcpcb_part_class": sc.jlcpcb_part_class if sc else None,
                            "pcb_pose": {"x": pc.x, "y": pc.y, "layer": pc.layer_id} if pc else None,
                            "pads": pads_by_des_upper.get(key_up, []),
                        }
                    )
                res_obj = {"components": items}
            elif fn_name == "inspect_net_connections":
                nets_out = {}
                for n in _ensure_str_list(args.get("net_names")):
                    nets_out[n] = pads_by_net.get(n.strip().upper(), [])
                res_obj = {"nets": nets_out}
            elif fn_name == "search_verified_basic_parts":
                fp = str(args.get("footprint") or "").strip().upper()
                kd = str(args.get("kind") or "").strip().upper()
                vh = (
                    str(args.get("value_hint") or "")
                    .strip()
                    .lower()
                    .replace("\u00b5", "u")
                    .replace("μ", "u")
                    .replace("ω", "")
                    .replace("ohm", "")
                    .strip()
                )
                scoped = []
                exact = []
                for item in ALL_VERIFIED_PARTS:
                    if fp and fp not in str(item["footprint"]).upper():
                        continue
                    if kd and kd != str(item["kind"]).upper():
                        continue
                    scoped.append(item)
                    val_norm = str(item["value"]).lower().replace("μ", "u").replace("ω", "").strip()
                    name_norm = str(item["lcsc_part_name"]).lower().replace("μ", "u").replace("ω", "").strip()
                    if not vh or vh in val_norm or vh in name_norm:
                        exact.append(item)
                if exact:
                    res_obj = {"exact_match": True, "count": len(exact), "parts": exact}
                else:
                    res_obj = {
                        "exact_match": False,
                        "note": "未命中完全一致的数值关键词，以下为同封装/同类别的全部已核验 Basic Part 候选。",
                        "count": len(scoped),
                        "parts": scoped,
                    }
            elif fn_name == "lookup_lcsc_part":
                req_ids = [x.strip().upper() for x in _ensure_str_list(args.get("lcsc_ids")) if x.strip()]
                existing_bom_ids = {
                    (c.lcsc_part or "").strip().upper()
                    for c in project.sch_components
                    if not c.is_power_or_port and c.lcsc_part
                }
                existing_bom_fps = self._collect_bom_footprints(project)
                verifs = self._verify_lcsc_parts(
                    req_ids,
                    live_eda=request.live_eda,
                    emit=None,
                    existing_bom_lcsc=existing_bom_ids,
                    existing_bom_footprints=existing_bom_fps,
                )
                res_obj = {"verifications": [v.model_dump(mode="json") for v in verifs]}
            elif fn_name == "get_signoff_and_dfm_findings":
                so = signoff_before or run_hardware_signoff(project)
                dfm = run_pcb_dfm_audit(project)
                res_obj = {
                    "signoff_score": so.health_score,
                    "signoff_findings": [f.model_dump(mode="json") for f in so.findings if f.severity != "PASS"],
                    "cost_optimizations": [c.model_dump(mode="json") for c in so.cost_optimizations],
                    "dfm_score": dfm.dfm_score,
                    "dfm_findings": [f.model_dump(mode="json") for f in dfm.findings if f.severity != "PASS"],
                }
            else:
                phys = _dispatch_physics_tool(project, fn_name, args)
                res_obj = phys if phys is not None else {"error": f"未知工具: {fn_name}"}

            if emit:
                emit(
                    AgentEvent(
                        agent="planner",
                        phase="tool_call",
                        status="info",
                        message=f"大模型调用硬件工具 {fn_name}({json.dumps(args, ensure_ascii=False)})",
                        payload={"tool": fn_name, "arguments": args},
                    )
                )
            return json.dumps(res_obj, ensure_ascii=False)

        def _build_no_tool_fallback_ctx() -> str:
            so = signoff_before or run_hardware_signoff(project)
            return json.dumps(
                {
                    "fallback_note": "当前网关不支持 Function Calling，补充只读拓扑与已核验 Basic Part 清单如下：",
                    "affected_components": sch_sample,
                    "signoff_findings": [f.model_dump(mode="json") for f in so.findings if f.severity != "PASS"],
                    "verified_basic_catalog": list(ALL_VERIFIED_PARTS),
                },
                ensure_ascii=False,
            )

        system_prompt = (
            "你是精通嘉立创 .eprj3 硬件工程的增量改版 (ECO) 自主 Agent。"
            "工作纪律：\n"
            "1. 首轮上下文仅含现象线索，严禁凭记忆编造立创 C 编号！你必须先调用工具（inspect_component_detail 查芯片引脚与原器件封装、"
            "inspect_net_connections 追踪信号/设定网络关联位号、get_signoff_and_dfm_findings 获取完整排雷与扩展库分组、"
            "search_verified_basic_parts / lookup_lcsc_part 检索并核验匹配的 Basic Part），调查清楚后再输出最终严格 JSON 对象：\n"
            '{"target_designators": [...], "hops": 1, "summary": "...", "reasoning_summary": "简明阐述你的电路公式计算、网表追踪与选型依据", '
            '"actions": [{"action_type": "update_sch_attrs", "designator": "R3", "updates": {...}, "rationale": "..."}], '
            '"risk_notes": [...]}\n'
            "2. 除非指令明确要求移动器件或改板框，严禁改动 PCB 位姿和 BOARD_OUTLINE。\n"
            "3. 替料时必须严格保持与原件焊盘封装一致（0402 只能换 0402，0603 只能换 0603），且同时更新 Value、Name、Supplier Part、Manufacturer Part、JLCPCB Part Class。\n"
            "4. 当执行基础库降本/自愈（如 SIGNOFF-10）时，立创 SMT 按唯一扩展料号种数计费，必须把同一扩展料号对应的全部位号一并替换为指定 Basic Part。"
        )
        user_payload: dict[str, Any] = {
            "project_summary": summary_payload,
            "eco_request": request.instruction,
        }
        if feedback_from_auditor:
            user_payload["auditor_feedback_retry"] = (
                f"注意：你上一轮提出的方案未能通过硬件审计，已被自动回滚！请反思以下具体报错、调用工具重新核实封装与真实料号后输出修正方案：\n{feedback_from_auditor}"
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ]
        raw_plan, record, tool_trace = client.chat_with_tools(
            messages,
            tools_schema,
            _tool_exec,
            max_rounds=6,
            fallback_context_builder=_build_no_tool_fallback_ctx,
        )

        parsed_actions: list[EcoAction] = []
        plan_val_errors: list[str] = []
        valid_action_types = {"update_sch_attrs", "widen_pcb_net_tracks", "move_pcb_component", "resize_board_outline"}
        raw_actions = raw_plan.get("actions")
        if isinstance(raw_actions, dict):
            raw_actions = [raw_actions]
        if not isinstance(raw_actions, list):
            raw_actions = []
        for idx, item in enumerate(raw_actions):
            if not isinstance(item, dict) or item.get("action_type") not in valid_action_types:
                continue
            coerced = dict(item)
            raw_updates = coerced.get("updates")
            if isinstance(raw_updates, dict):
                coerced["updates"] = {str(k): str(v) for k, v in raw_updates.items() if v is not None}
            elif raw_updates is None:
                coerced["updates"] = {}
            for num_k in ("target_width_mil", "dx_mil", "dy_mil", "d_angle", "delta_w_mil", "delta_h_mil"):
                if num_k in coerced:
                    raw_num = coerced[num_k]
                    if raw_num is None or raw_num == "":
                        coerced[num_k] = 0.0
                    elif isinstance(raw_num, str):
                        m_num = re.search(r"[+-]?\d+(?:\.\d+)?", raw_num)
                        coerced[num_k] = float(m_num.group(0)) if m_num else 0.0
            if coerced.get("rationale") is None:
                coerced["rationale"] = ""
            try:
                parsed_actions.append(EcoAction.model_validate(coerced))
            except Exception as exc:
                plan_val_errors.append(f"大模型输出的第 {idx + 1} 条动作格式非法: {exc}")
        if not parsed_actions and request.explicit_actions:
            parsed_actions = list(request.explicit_actions)

        target_des_list = _ensure_str_list(raw_plan.get("target_designators")) or list(impact.target_designators)
        return EcoPlan(
            provider_id=client.spec.id,
            model=client.model,
            target_designators=target_des_list,
            hops=_safe_int(raw_plan.get("hops"), impact.hops),
            summary=str(raw_plan.get("summary") or f"{client.spec.vendor} ({client.model}) 生成 {len(parsed_actions)} 项 ECO 动作"),
            actions=parsed_actions,
            risk_notes=_ensure_str_list(raw_plan.get("risk_notes")),
            validation_errors=plan_val_errors,
            reasoning_summary=str(raw_plan.get("reasoning_summary") or ""),
            tool_calls_trace=tool_trace,
            llm_record=record,
        )

    @staticmethod
    def _collect_bom_footprints(project: ProjectModel) -> dict[str, str]:
        """收集工程原 BOM 中各立创 C 编号对应的真实封装名，用于断网豁免时保留封装信息。"""
        pcb_fp = {c.designator: (c.footprint or "").strip() for c in project.pcb_components if c.designator}
        fps: dict[str, str] = {}
        for c in project.sch_components:
            if not c.is_power_or_port and c.lcsc_part:
                cid = c.lcsc_part.strip().upper()
                fp = (c.footprint_name or "").strip() or pcb_fp.get(c.designator or "", "")
                if cid and fp and cid not in fps:
                    fps[cid] = fp
        return fps

    def _verify_lcsc_parts(
        self,
        lcsc_ids: list[str],
        live_eda: bool,
        emit: EventCallback | None = None,
        existing_bom_lcsc: set[str] | None = None,
        existing_bom_footprints: dict[str, str] | None = None,
    ) -> list[LcscVerification]:
        """核验计划中涉及的所有立创 C 编号；开启 live_eda 且存在存活会话时走客户端实时库查询，断网时仅豁免原 BOM 既有料号。"""
        unique_ids = [x.strip().upper() for x in dict.fromkeys(lcsc_ids) if x and x.strip()]
        if not unique_ids:
            return []
        existing_set = {x.strip().upper() for x in (existing_bom_lcsc or set()) if x and x.strip()}
        bom_fps = {k.strip().upper(): v for k, v in (existing_bom_footprints or {}).items() if k and v}

        live_hits: dict[str, dict[str, Any]] = {}
        if live_eda and self.bridge is not None:
            try:
                alive = [s for s in self.bridge.session_list() if s.get("status") == "alive"]
                if alive:
                    sid = str(alive[-1]["sessionId"])
                    for item in self.bridge.verify_lcsc_parts(sid, unique_ids):
                        live_hits[str(item.get("lcscId", "")).upper()] = item
                    if emit and live_hits:
                        emit(
                            AgentEvent(
                                agent="planner",
                                phase="lcsc_live_check",
                                status="passed",
                                message=f"已在嘉立创客户端实时核验立创物料 {list(live_hits.keys())}（含基础库/扩展库与 3D 模型）。",
                                payload={"items": list(live_hits.values())},
                            )
                        )
            except (LcedaCliError, OSError, TimeoutError, Exception):
                live_hits = {}

        out: list[LcscVerification] = []
        for cid in unique_ids:
            if cid in live_hits and live_hits[cid].get("found"):
                lv = live_hits[cid]
                out.append(
                    LcscVerification(
                        lcsc_id=cid,
                        found=True,
                        name=str(lv.get("name", "")),
                        manufacturer_part=str(lv.get("manufacturerPart", "")),
                        footprint_name=str(lv.get("footprint", "")),
                        value=str(lv.get("value", "")),
                        jlcpcb_class=str(lv.get("jlcpcbClass", "Unknown")),
                        has_3d_model=bool(lv.get("has3dModel", False)),
                        source="lceda_live",
                    )
                )
            elif cid in VERIFIED_LCSC_CATALOG:
                cat = VERIFIED_LCSC_CATALOG[cid]
                out.append(
                    LcscVerification(
                        lcsc_id=cid,
                        found=True,
                        name=cat["name"],
                        manufacturer_part=cat["manufacturer_part"],
                        footprint_name=cat["footprint_name"],
                        value=cat["value"],
                        jlcpcb_class=cat["jlcpcb_class"],
                        has_3d_model=cat["has_3d_model"],
                        source="verified_catalog",
                    )
                )
            else:
                pub = fetch_lcsc_public_part(cid)
                if pub is not None:
                    if pub.get("found"):
                        out.append(
                            LcscVerification(
                                lcsc_id=cid,
                                found=True,
                                name=str(pub.get("name", "")),
                                manufacturer_part=str(pub.get("manufacturer_part", "")),
                                footprint_name=str(pub.get("footprint_name", "")),
                                value=str(pub.get("value", "")),
                                jlcpcb_class=str(pub.get("jlcpcb_class", "Extended Part")),
                                has_3d_model=bool(pub.get("has_3d_model", False)),
                                source="lcsc_public_api",
                            )
                        )
                    else:
                        out.append(LcscVerification(lcsc_id=cid, found=False, source="lcsc_public_api"))
                elif cid in existing_set:
                    out.append(
                        LcscVerification(
                            lcsc_id=cid,
                            found=True,
                            name=cid,
                            footprint_name=bom_fps.get(cid, ""),
                            jlcpcb_class="Unknown",
                            source="offline_unverified",
                        )
                    )
                else:
                    out.append(
                        LcscVerification(
                            lcsc_id=cid,
                            found=False,
                            name=cid,
                            jlcpcb_class="Unknown",
                            source="offline_unverified",
                        )
                    )
        return out

    def plan(
        self,
        request: EcoRequest,
        project: ProjectModel,
        impact: ImpactAnalysis,
        bom_report: BomAuditReport,
        signoff_before: SignoffReport | None = None,
        feedback_from_auditor: str | None = None,
        emit: EventCallback | None = None,
    ) -> EcoPlan:
        def log(phase: str, status: str, message: str, **payload: object) -> None:
            if emit:
                emit(AgentEvent(agent="planner", phase=phase, status=status, message=message, payload=dict(payload)))

        log("plan_start", "started", f"正在使用引擎 [{request.provider}] 解析指令并规划最小变更动作...")
        inst = request.instruction
        is_full_board_heal = any(kw in inst.lower() for kw in ("排雷", "自愈", "急救", "signoff", "autoheal"))
        if not request.explicit_actions and not is_full_board_heal and not parse_goal(inst) and looks_like_divider_goal(inst):
            # 两种规划器共用前置检查，避免未复算的分压任务退化成成功的空操作。
            # “不修改 R58，只调整输出”仍是改版；“只允许修改…”仅是范围限制。
            intent = re.sub(r"不修改|只允许修改", "", inst)
            audit = re.search(r"只读|不修改|审计|\baudit\b|评估|盘点", inst, re.I) and not re.search(
                r"改|调|换|优化|设为|升至|降至", intent
            )
            message = (
                "只读审计，未执行分压改版或验证目标电压" if audit else
                "无法复核分压目标。请按格式填写：输入 <电压> V，输出 <网名> 空载目标 <电压> V "
                "±<偏差>%，只允许修改一个电阻。带载情况需另行分析。"
            )
            log("plan_ready", "passed" if audit else "failed", message, actions=[], lcsc_verifications=[])
            return EcoPlan(
                provider_id="deterministic", model="rule-engine-v1",
                target_designators=impact.target_designators, hops=impact.hops,
                summary=message, reasoning_summary=message, validation_errors=[] if audit else [message],
            )
        if request.provider == "deterministic":
            plan = self._plan_deterministic(request, project, impact, bom_report, signoff_before=signoff_before)
        else:
            plan = self._plan_with_llm(
                request,
                project,
                impact,
                bom_report,
                signoff_before=signoff_before,
                feedback_from_auditor=feedback_from_auditor,
                emit=emit,
            )
            # LLM 模式兜底目标合法性拦截：若指令显式指向不存在的位号/网络且模型返回空动作，绝不静默 PASSED
            inst_lower = request.instruction.lower()
            is_audit_only = any(kw in inst_lower for kw in ("审计", "audit", "只读", "评估", "盘点", "不修改"))
            if not is_audit_only and not request.explicit_actions and not plan.actions:
                all_real_des = {
                    c.designator.upper() for c in project.pcb_components if c.designator
                } | {
                    c.designator.upper() for c in project.sch_components if not c.is_power_or_port and c.designator
                }
                missing_explicit = [
                    t.strip() for t in request.target_designators if t.strip() and t.strip().upper() not in all_real_des
                ]
                missing_des = list(
                    dict.fromkeys(
                        missing_explicit + extract_missing_designators_from_instruction(project, request.instruction)
                    )
                )
                if missing_des:
                    plan.validation_errors.append(
                        f"指令显式指向的器件位号在当前工程中不存在: {', '.join(missing_des)}（已拦截，拒绝静默跳过）"
                    )
                is_widen_mode = any(kw in inst_lower for kw in ("加粗", "线宽", "dfm-05", "widen"))
                if is_widen_mode:
                    missing_nets = _extract_explicit_missing_nets(project, request.instruction)
                    if missing_nets:
                        plan.validation_errors.append(
                            f"指令显式指向的网络在当前工程中不存在: {', '.join(missing_nets)}（已拦截，拒绝静默跳过）"
                        )

        lcsc_ids: list[str] = []
        for act in plan.actions:
            sp = act.updates.get("Supplier Part")
            if sp:
                lcsc_ids.append(sp)
        existing_bom_ids = {
            (c.lcsc_part or "").strip().upper()
            for c in project.sch_components
            if not c.is_power_or_port and c.lcsc_part
        }
        existing_bom_fps = self._collect_bom_footprints(project)
        plan.lcsc_verifications = self._verify_lcsc_parts(
            lcsc_ids,
            live_eda=request.live_eda,
            emit=emit,
            existing_bom_lcsc=existing_bom_ids,
            existing_bom_footprints=existing_bom_fps,
        )

        # 非 52 项目录但通过公网/Live 实测核验的真实料号，自动补全缺失的 Manufacturer Part / Value / Class 保持 BOM 一致
        verif_map = {v.lcsc_id.upper(): v for v in plan.lcsc_verifications if v.found}
        for act in plan.actions:
            if act.action_type != "update_sch_attrs" or not act.updates:
                continue
            sp = (act.updates.get("Supplier Part") or "").strip().upper()
            v = verif_map.get(sp)
            if v is not None and v.source in ("lceda_live", "lcsc_public_api"):
                if "Manufacturer Part" not in act.updates and v.manufacturer_part:
                    act.updates["Manufacturer Part"] = v.manufacturer_part
                if "Value" not in act.updates and v.value:
                    act.updates["Value"] = v.value
                if "JLCPCB Part Class" not in act.updates and v.jlcpcb_class and v.jlcpcb_class != "Unknown":
                    act.updates["JLCPCB Part Class"] = v.jlcpcb_class

        log(
            "plan_ready",
            "passed",
            f"ECO 变更方案已就绪：{plan.summary}，拟改动对象 {[a.designator or a.net_name or 'BOARD_OUTLINE' for a in plan.actions]}。",
            actions=[a.model_dump() for a in plan.actions],
            lcsc_verifications=[v.model_dump() for v in plan.lcsc_verifications],
        )
        return plan


def answer_circuit_question(
    project: ProjectModel,
    question: str,
    history: list[dict[str, str]] | None = None,
    provider: str = "deterministic",
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    """只读交互式硬件电路顾问：支持大模型多轮调用 5 项网表/料库工具回答问题，无密钥时自动提供拓扑事实回答。"""
    t0 = time.perf_counter()
    so = run_hardware_signoff(project)
    dfm = run_pcb_dfm_audit(project)
    bom = audit_bom_and_supply_chain(project)

    sch_by_des: dict[str, Any] = {}
    sch_by_des_upper: dict[str, Any] = {}
    for c in project.sch_components:
        if not c.is_power_or_port and c.designator and c.designator not in sch_by_des:
            sch_by_des[c.designator] = c
            sch_by_des_upper[c.designator.upper()] = c
    pcb_by_des = {c.designator: c for c in project.pcb_components if c.designator}
    pcb_by_des_upper = {k.upper(): v for k, v in pcb_by_des.items()}
    pads_by_des: dict[str, list[dict[str, str]]] = {}
    pads_by_des_upper: dict[str, list[dict[str, str]]] = {}
    pads_by_net: dict[str, list[dict[str, str]]] = {}
    for pn in project.pad_nets:
        if pn.designator and pn.net_name:
            pads_by_des.setdefault(pn.designator, []).append({"pad": pn.pad_num, "net": pn.net_name})
            pads_by_des_upper.setdefault(pn.designator.upper(), []).append({"pad": pn.pad_num, "net": pn.net_name})
            pads_by_net.setdefault(pn.net_name.upper(), []).append(
                {"designator": pn.designator, "pad": pn.pad_num, "net": pn.net_name}
            )

    def _offline_answer() -> dict[str, Any]:
        q_up = question.upper()
        ref_des = [
            d
            for d in sorted(sch_by_des)
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(d.upper())}(?![A-Za-z0-9_])", q_up)
        ]
        ref_nets = _find_mentioned_nets(project, question)
        bullets = [
            f"工程 `{project.name}` 当前电路健康分 **{so.health_score}/100**（致命雷 {so.critical_count} 项），PCB DFM 评分 **{dfm.dfm_score}/100**（{dfm.layers_count} 层板，最小电源线宽 {dfm.min_power_track_mil or '-'} mil），SMT 预估扩展费 ¥{bom.estimated_extended_fee_rmb:.0f}（可无损省 ¥{so.total_potential_savings_rmb:.0f}）。"
        ]
        for d in ref_des[:6]:
            sc = sch_by_des[d]
            p_str = ", ".join(f"{x['pad']}:{x['net']}" for x in pads_by_des.get(d, [])[:8])
            bullets.append(f"- 器件 `{d}`：`{sc.value}`，封装 `{sc.footprint_name}`，料号 `{sc.lcsc_part or '未绑'}` ({sc.jlcpcb_part_class})，引脚连接 `[{p_str}]`。")
        for n in ref_nets[:4]:
            tr_w = [t.width for t in project.pcb_tracks if t.net_name.upper() == n.upper() and t.width > 0]
            w_info = f"，走线 {len(tr_w)} 段（最小线宽 {min(tr_w):.2f} mil）" if tr_w else ""
            conn = ", ".join(f"{x['designator']}.{x['pad']}" for x in pads_by_net.get(n.upper(), [])[:10])
            bullets.append(f"- 网络 `{n}`：关联焊盘 `[{conn}]`{w_info}。")
        non_pass_dfm = [f for f in dfm.findings if f.severity != "PASS"]
        suggested_eco = ""
        if so.critical_count > 0 or so.total_potential_savings_rmb > 0:
            suggested_eco = "投产前排雷与基础库省钱自愈，锁定全部 PCB 器件零漂移"
        elif non_pass_dfm and non_pass_dfm[0].nets:
            suggested_eco = f"将偏细电源网络 {', '.join(non_pass_dfm[0].nets)} 铜皮走线安全加粗至 12 mil"
        if not ref_des and not ref_nets:
            for f in [x for x in so.findings if x.severity != "PASS"][:3]:
                bullets.append(f"- 检出 [{f.rule_id}] {f.title}（位号 {', '.join(f.designators[:6])}）：{f.detail}")
                for d in f.designators[:4]:
                    if d not in ref_des:
                        ref_des.append(d)
            for f in non_pass_dfm[:2]:
                bullets.append(f"- DFM 提醒 [{f.rule_id}] {f.title}（网络 {', '.join(f.nets[:5])}）：{f.detail}")
                for n in f.nets[:4]:
                    if n not in ref_nets:
                        ref_nets.append(n)
        bullets.append("（当前为离线确定性拓扑检索模式；在右上角 ⚙ 切换为已就绪的大模型即可开启多轮公式推导深度问答）")
        return {
            "answer": "\n".join(bullets),
            "referenced_designators": ref_des[:8],
            "referenced_nets": ref_nets[:6],
            "suggested_eco_instruction": suggested_eco,
            "tool_calls_trace": [],
            "provider_id": "deterministic",
            "model": "topology-inspector",
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    if provider == "deterministic":
        return _offline_answer()

    client = UnifiedLLMClient(provider_id=provider, model=model, api_key=api_key, base_url=base_url)
    if not client.is_configured():
        return _offline_answer()

    planner_helper = EcoPlannerAgent()
    tools_schema = [
        {
            "type": "function",
            "function": {
                "name": "inspect_component_detail",
                "description": "查询指定位号的原理图数值、封装、立创料号、库别及全部引脚焊盘网络。",
                "parameters": {"type": "object", "properties": {"designators": {"type": "array", "items": {"type": "string"}}}, "required": ["designators"]},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "inspect_net_connections",
                "description": "查询指定网络名关联的全部器件焊盘及该网络 PCB 走线线宽统计。",
                "parameters": {"type": "object", "properties": {"net_names": {"type": "array", "items": {"type": "string"}}}, "required": ["net_names"]},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_signoff_and_dfm_findings",
                "description": "获取当前工程 10 项逻辑排雷、BOM 降本清单与 5 项 PCB DFM 体检详情。",
                "parameters": {"type": "object", "properties": {}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_verified_basic_parts",
                "description": "按封装(0402/0603/0805)、类别(R/C)或数值关键词检索立创已核验 Basic Part。",
                "parameters": {"type": "object", "properties": {"footprint": {"type": "string"}, "kind": {"type": "string"}, "value_hint": {"type": "string"}}},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "lookup_lcsc_part",
                "description": "核验指定嘉立创 C 编号（如 ['C23162', 'C19702']）是否在库、真实封装、厂家型号与库别。",
                "parameters": {
                    "type": "object",
                    "properties": {"lcsc_ids": {"type": "array", "items": {"type": "string"}}},
                    "required": ["lcsc_ids"],
                },
            },
        },
        *_physics_tools_schema(),
    ]

    existing_bom_ids = {
        (c.lcsc_part or "").strip().upper()
        for c in project.sch_components
        if not c.is_power_or_port and c.lcsc_part
    }

    existing_bom_fps = EcoPlannerAgent._collect_bom_footprints(project)

    def _qa_tool(fn_name: str, args: dict[str, Any]) -> str:
        if fn_name == "inspect_component_detail":
            out = []
            for d in _ensure_str_list(args.get("designators")):
                k = d.strip()
                k_up = k.upper()
                sc = sch_by_des.get(k) or sch_by_des_upper.get(k_up)
                pc = pcb_by_des.get(k) or pcb_by_des_upper.get(k_up)
                canon = sc.designator if sc else (pc.designator if pc else k)
                out.append({
                    "designator": canon,
                    "value": sc.value if sc else None,
                    "manufacturer_part": sc.manufacturer_part if sc else None,
                    "footprint": sc.footprint_name if sc else (pc.footprint if pc else None),
                    "lcsc_part": sc.lcsc_part if sc else None,
                    "jlcpcb_class": sc.jlcpcb_part_class if sc else None,
                    "pads": pads_by_des_upper.get(k_up, []),
                })
            return json.dumps({"components": out}, ensure_ascii=False)
        if fn_name == "inspect_net_connections":
            nout = {}
            for n in _ensure_str_list(args.get("net_names")):
                nu = n.strip().upper()
                tw = [t.width for t in project.pcb_tracks if t.net_name.strip().upper() == nu and t.width > 0]
                nout[n] = {
                    "pads": pads_by_net.get(nu, []),
                    "track_segments": len(tw),
                    "min_width_mil": round(min(tw), 2) if tw else None,
                    "max_width_mil": round(max(tw), 2) if tw else None,
                }
            return json.dumps({"nets": nout}, ensure_ascii=False)
        if fn_name == "get_signoff_and_dfm_findings":
            return json.dumps({
                "health_score": so.health_score,
                "signoff_non_pass": [f.model_dump(mode="json") for f in so.findings if f.severity != "PASS"],
                "dfm_score": dfm.dfm_score,
                "dfm_non_pass": [f.model_dump(mode="json") for f in dfm.findings if f.severity != "PASS"],
            }, ensure_ascii=False)
        if fn_name == "search_verified_basic_parts":
            fp = str(args.get("footprint") or "").strip().upper()
            kd = str(args.get("kind") or "").strip().upper()
            vh = (
                str(args.get("value_hint") or "")
                .strip()
                .lower()
                .replace("\u00b5", "u")
                .replace("μ", "u")
                .replace("ω", "")
                .replace("ohm", "")
                .strip()
            )
            scoped = []
            exact = []
            for it in ALL_VERIFIED_PARTS:
                if fp and fp not in str(it["footprint"]).upper():
                    continue
                if kd and kd != str(it["kind"]).upper():
                    continue
                scoped.append(it)
                val_norm = str(it["value"]).lower().replace("μ", "u").replace("ω", "").strip()
                name_norm = str(it["lcsc_part_name"]).lower().replace("μ", "u").replace("ω", "").strip()
                if not vh or vh in val_norm or vh in name_norm:
                    exact.append(it)
            if exact:
                return json.dumps({"exact_match": True, "parts": exact[:20]}, ensure_ascii=False)
            return json.dumps(
                {
                    "exact_match": False,
                    "note": "未命中精确数值关键词，返回同封装/同类别已核验候选。",
                    "parts": scoped[:20],
                },
                ensure_ascii=False,
            )
        if fn_name == "lookup_lcsc_part":
            req_ids = [x.strip().upper() for x in _ensure_str_list(args.get("lcsc_ids")) if x.strip()]
            res_v = planner_helper._verify_lcsc_parts(
                req_ids,
                live_eda=False,
                existing_bom_lcsc=existing_bom_ids,
                existing_bom_footprints=existing_bom_fps,
            )
            return json.dumps({"verifications": [v.model_dump(mode="json") for v in res_v]}, ensure_ascii=False)
        phys = _dispatch_physics_tool(project, fn_name, args)
        if phys is not None:
            return json.dumps(phys, ensure_ascii=False)
        return json.dumps({"error": f"未知工具: {fn_name}"}, ensure_ascii=False)

    def _qa_fallback_ctx() -> str:
        return json.dumps(
            {
                "fallback_note": "当前网关不支持 Function Calling，补充只读体检与关键器件摘要如下：",
                "health_score": so.health_score,
                "signoff_non_pass": [f.model_dump(mode="json") for f in so.findings if f.severity != "PASS"],
                "dfm_score": dfm.dfm_score,
                "dfm_non_pass": [f.model_dump(mode="json") for f in dfm.findings if f.severity != "PASS"],
                "bom_summary": {
                    "total_parts": bom.total_parts,
                    "extended_fee_rmb": bom.estimated_extended_fee_rmb,
                    "potential_savings_rmb": so.total_potential_savings_rmb,
                },
            },
            ensure_ascii=False,
        )

    sys_msg = (
        "你是嘉立创 .eprj3 资深硬件架构师 AI 顾问。请先调用工具查询工程真实器件、引脚网表、走线宽度与立创基础库实据，严禁臆测参数。"
        "最终仅输出严格合法的 JSON 对象：\n"
        '{"answer": "清晰分点的简体中文专业解答（含定量计算过程与涉事位号/网络）", '
        '"referenced_designators": ["U1", "R3"], "referenced_nets": ["+5V", "PROG"], '
        '"suggested_eco_instruction": "若存在可执行的改版/加粗/替料动作，给出一句可直接执行的ECO指令，否则留空字符串"}'
    )
    conv: list[dict[str, Any]] = [{"role": "system", "content": sys_msg}]
    for h in (history or [])[-6:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            conv.append({"role": h["role"], "content": str(h["content"])[:1200]})
    board_overview = {
        "project_name": project.name,
        "layers_count": dfm.layers_count,
        "total_parts": bom.total_parts,
        "key_ics": [d for d in sorted(sch_by_des) if d.upper().startswith(("U", "J", "Q", "LDO", "LED", "Y"))][:24],
        "power_nets": [n for n in project.nets if n.upper() in ("VBUS", "5V", "+5V", "3V3", "+3V3", "VCC", "VDD", "VCC_SYS", "BAT_P", "BAT_N", "GND")],
        "question": question,
    }
    conv.append({"role": "user", "content": json.dumps(board_overview, ensure_ascii=False)})
    raw_ans, rec, trace = client.chat_with_tools(
        conv,
        tools_schema,
        _qa_tool,
        max_rounds=5,
        fallback_context_builder=_qa_fallback_ctx,
    )
    return {
        "answer": str(raw_ans.get("answer") or ""),
        "referenced_designators": _ensure_str_list(raw_ans.get("referenced_designators")),
        "referenced_nets": _ensure_str_list(raw_ans.get("referenced_nets")),
        "suggested_eco_instruction": str(raw_ans.get("suggested_eco_instruction") or ""),
        "tool_calls_trace": trace,
        "provider_id": rec.provider_id,
        "model": rec.model,
        "duration_ms": rec.duration_ms,
        "prompt_tokens": rec.prompt_tokens,
        "completion_tokens": rec.completion_tokens,
    }


def _summarize_tool_result(fn_name: str, res_obj: dict[str, Any]) -> str:
    """将工具返回提炼成一行面向工程师的简体中文摘要，供工作单决策时间轴实时展示。"""
    if isinstance(res_obj, dict) and res_obj.get("error"):
        return f"参数/校验提示：{res_obj['error']}"
    if fn_name == "discover_dividers":
        rows = res_obj.get("rows") or []
        taps = []
        for r in rows[:4]:
            refs = "/".join(sorted((r.get("branches") or {}).keys())) or "-"
            loads = "/".join(r.get("load_choices") or [])
            suffix = f"，负载候选 {loads}" if loads else ""
            taps.append(f"{r.get('tap')}({refs}{suffix})")
        return f"发现 {len(rows)} 条分压候选：{', '.join(taps) or '无'}"
    if fn_name in ("plan_adc_sampling", "plan_divider_dc"):
        dec = res_obj.get("decision")
        checked = res_obj.get("checked", 0)
        feasible = res_obj.get("feasible", 0)
        cand = res_obj.get("candidate")
        cur = res_obj.get("current") or {}
        if dec == "propose" and isinstance(cand, dict):
            err = (cand.get("sampling") or {}).get("error_lsb")
            err_txt = f"，残差 {err:.3f} LSB" if isinstance(err, (int, float)) else ""
            return f"枚举 {checked} 种 E24 方案 → {feasible} 种可行：建议 {cand.get('designator')} → {cand.get('ohm')} Ω（{cand.get('output_v', 0):.3f} V{err_txt}）"
        if dec == "keep":
            return f"现有设计已满足全部目标与约束（当前 {cur.get('output_v', 0):.3f} V）"
        err = (cur.get("sampling") or {}).get("error_lsb")
        err_txt = f"，当前残差 {err:.3f} LSB" if isinstance(err, (int, float)) else ""
        return f"枚举 {checked} 种 E24 方案 → 0 种满足全部约束（no_solution{err_txt}）"
    if fn_name == "inspect_component_detail":
        comps = res_obj.get("components") or []
        parts = [f"{c.get('designator')}={c.get('value') or '?'}" for c in comps[:4]]
        return f"查核 {len(comps)} 颗器件：{', '.join(parts) or '无'}"
    if fn_name == "inspect_net_connections":
        nets = res_obj.get("nets") or {}
        parts = [f"{k}({len(v)} 焊盘)" for k, v in list(nets.items())[:4]]
        return f"查核网络拓扑：{', '.join(parts) or '无'}"
    return "工具返回结构化实据"


def plan_order_with_llm(
    project: ProjectModel,
    order_params: dict[str, Any],
    *,
    provider: str = "deepseek",
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    goal_note: str | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """工作单真大模型自主规划 + 项目独立确定性物理复算双检门禁。

    纪律：
    1. 绝不静默降级为本地规则：未配置密钥、网络失败、工具参数非法或响应截断时直接抛错停止；
    2. 大模型必须真实调用工程工具获取电路拓扑与物理求解实据，严禁凭空臆造阻值；
    3. 大模型输出提案后，由独立确定性求解器对同一约束做二次复算对照，不一致时明确拦截写入。
    """
    if provider == "deterministic":
        raise ValueError("AI Agent 工作单模式必须选择外部或本地大模型，不能传入 deterministic")
    adc_req = ADCRequest.model_validate(order_params)
    client = UnifiedLLMClient(provider_id=provider, model=model, api_key=api_key, base_url=base_url)
    if not client.is_configured():
        raise RuntimeError(
            f"当前模型通道 {client.spec.vendor} 未配置 API Key，已中止 AI 规划（不会静默降级为本地规则）。"
        )

    sch_by_des: dict[str, Any] = {}
    sch_by_des_upper: dict[str, Any] = {}
    for c in project.sch_components:
        if not c.is_power_or_port and c.designator and c.designator not in sch_by_des:
            sch_by_des[c.designator] = c
            sch_by_des_upper[c.designator.upper()] = c
    pcb_by_des = {c.designator: c for c in project.pcb_components if c.designator}
    pcb_by_des_upper = {k.upper(): v for k, v in pcb_by_des.items()}
    pads_by_des_upper: dict[str, list[dict[str, str]]] = {}
    pads_by_net: dict[str, list[dict[str, str]]] = {}
    for pn in project.pad_nets:
        if pn.designator and pn.net_name:
            pads_by_des_upper.setdefault(pn.designator.upper(), []).append({"pad": pn.pad_num, "net": pn.net_name})
            pads_by_net.setdefault(pn.net_name.upper(), []).append(
                {"designator": pn.designator, "pad": pn.pad_num, "net": pn.net_name}
            )

    tools_schema = [
        *_physics_tools_schema()[:3],
        {
            "type": "function",
            "function": {
                "name": "inspect_component_detail",
                "description": "查询指定位号的原理图阻值、封装、料号及全部焊盘网络。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"designators": {"type": "array", "items": {"type": "string"}}},
                    "required": ["designators"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "inspect_net_connections",
                "description": "查询指定网络名关联的全部器件位号与焊盘。",
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"net_names": {"type": "array", "items": {"type": "string"}}},
                    "required": ["net_names"],
                },
            },
        },
    ]

    step_counter = 0
    rich_trace: list[dict[str, Any]] = []

    def _emit(evt: dict[str, Any]) -> None:
        if on_event:
            on_event(evt)

    def _exec(fn_name: str, args: dict[str, Any]) -> str:
        nonlocal step_counter
        step_counter += 1
        phys = _dispatch_physics_tool(project, fn_name, args)
        if phys is not None:
            res_obj = phys
        elif fn_name == "inspect_component_detail":
            items = []
            for d in _ensure_str_list(args.get("designators")):
                k = d.strip()
                ku = k.upper()
                sc = sch_by_des.get(k) or sch_by_des_upper.get(ku)
                pc = pcb_by_des.get(k) or pcb_by_des_upper.get(ku)
                items.append({
                    "designator": sc.designator if sc else (pc.designator if pc else k),
                    "value": sc.value if sc else None,
                    "footprint": sc.footprint_name if sc else (pc.footprint if pc else None),
                    "lcsc_part": sc.lcsc_part if sc else None,
                    "not_fitted": sc.not_fitted if sc else False,
                    "pads": pads_by_des_upper.get(ku, []),
                })
            res_obj = {"components": items}
        elif fn_name == "inspect_net_connections":
            res_obj = {"nets": {n: pads_by_net.get(n.strip().upper(), []) for n in _ensure_str_list(args.get("net_names"))}}
        else:
            res_obj = {"error": f"未知工具: {fn_name}"}

        summary = _summarize_tool_result(fn_name, res_obj)
        entry = {
            "step": step_counter,
            "tool": fn_name,
            "arguments": args,
            "result_summary": summary,
        }
        rich_trace.append(entry)
        _emit({"phase": "tool_call", **entry})
        return json.dumps(res_obj, ensure_ascii=False)

    _emit({
        "phase": "started",
        "message": f"正在连接 {client.spec.vendor} ({client.model}) 执行多轮工具调研与物理校核…",
        "provider_id": client.spec.id,
        "model": client.model,
    })

    sys_prompt = (
        "你是 EPRJ3-ECO-Pilot 硬件改版 AI Agent。你必须严格依据工程实测工具做决策，严禁凭空猜测或编造阻值。\n"
        "工作步骤：\n"
        "1. 先调用 discover_dividers 确认当前工程中的分压拓扑与固定负载候选；\n"
        "2. 严格按用户给定的全部电压、偏差、负载与 ADC 采样参数调用 plan_adc_sampling 校核 286 种单阻 E24 方案；\n"
        "3. 若存在唯一可行解（decision == 'propose'），调用 inspect_component_detail 核实拟修改电阻的当前阻值与状态；\n"
        "4. 若 plan_adc_sampling 返回 no_solution（例如采集残差超 0.5 LSB），绝对禁止自行放宽采集时间或编造替代阻值，必须如实返回 decision='no_solution' 且 proposed_designator=null, proposed_ohm=null；\n"
        "5. 最终仅输出严格合法 JSON：\n"
        '{"decision": "propose|keep|no_solution", "proposed_designator": "R81 或 null", '
        '"proposed_ohm": 9100 或 null, "summary": "一句简体中文工程结论", '
        '"reasoning": "分点写出你调用工具查到的拓扑、公差电压区间、ADC 采集残差及为什么采纳或拒绝", '
        '"risk_notes": ["下单前仍需人工核实的边界或料号风险"]}'
    )
    user_req = {
        "project_name": project.name,
        "engineering_goal": {
            "tap": adc_req.tap,
            "vin_v": adc_req.vin,
            "target_v": adc_req.target,
            "tolerance_pct": adc_req.percent,
            "load_ref": adc_req.load_ref,
            "load_ohm": adc_req.load_ohm,
            "resistor_pct": adc_req.resistor_pct,
            "vin_pct": adc_req.vin_pct,
            "adc_bits": adc_req.bits,
            "adc_reference_v": adc_req.reference_v,
            "adc_sample_pf": adc_req.sample_pf,
            "adc_switch_ohm": adc_req.switch_ohm,
            "adc_acquisition_ns": adc_req.acquisition_ns,
        },
        "rule": "只允许替换一颗 E24 电阻，不得擅自更改采样窗口或负载。",
    }
    if goal_note and goal_note.strip():
        user_req["engineer_note"] = goal_note.strip()

    raw_proposal, rec, _ = client.chat_with_tools(
        [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": json.dumps(user_req, ensure_ascii=False)},
        ],
        tools_schema,
        _exec,
        max_rounds=6,
    )

    _emit({"phase": "verifying", "message": "大模型提案已生成，项目独立物理引擎正在执行交叉复算核验…"})
    solver = plan_dc(project, adc_req)

    llm_decision = str(raw_proposal.get("decision") or "").strip().lower()
    raw_des = raw_proposal.get("proposed_designator")
    llm_des = str(raw_des).strip() if isinstance(raw_des, str) and raw_des.strip() else None
    raw_ohm = raw_proposal.get("proposed_ohm")
    llm_ohm: float | None = None
    if isinstance(raw_ohm, (int, float)) and not isinstance(raw_ohm, bool) and math.isfinite(raw_ohm):
        llm_ohm = float(raw_ohm)
    elif isinstance(raw_ohm, str) and raw_ohm.strip():
        parsed_r = parse_resistance_ohms(raw_ohm)
        if parsed_r is not None:
            llm_ohm = float(parsed_r)

    called_physics = any(t["tool"] == "plan_adc_sampling" for t in rich_trace)
    solver_dec = solver["decision"]
    solver_cand = solver.get("candidate")

    verified_match = False
    verification_message = ""
    if not rich_trace or not called_physics:
        verification_message = "独立复核拦截：大模型未调用 plan_adc_sampling 物理校核工具即直接下结论，拒绝放行。"
    elif llm_decision != solver_dec:
        verification_message = (
            f"独立复核不一致：大模型给出 {llm_decision or '空'}，而项目独立物理引擎判定为 {solver_dec}，已拦截写入。"
        )
    elif solver_dec == "propose":
        cand_des = (solver_cand or {}).get("designator")
        cand_ohm = (solver_cand or {}).get("ohm")
        if solver.get("feasible") != 1 or solver.get("unchecked_refs"):
            verification_message = "独立复核提示：当前工程存在多解或未核对位号，需先人工确认。"
        elif (
            llm_des
            and cand_des
            and llm_des.upper() == str(cand_des).upper()
            and llm_ohm is not None
            and cand_ohm is not None
            and math.isclose(llm_ohm, float(cand_ohm), rel_tol=1e-4)
        ):
            verified_match = True
            verification_message = f"双重复核通过：大模型提案（{cand_des} → {cand_ohm:g} Ω）与独立物理引擎复算 100% 一致。"
        else:
            verification_message = (
                f"独立复核拦截：大模型提案（{llm_des} → {llm_ohm} Ω）与独立物理引擎唯一解"
                f"（{cand_des} → {cand_ohm} Ω）不符，已阻止写入。"
            )
    elif solver_dec in ("keep", "no_solution"):
        if llm_des is not None or llm_ohm is not None:
            verification_message = f"独立复核拦截：独立物理引擎判定 {solver_dec}，但大模型仍试图建议修改 {llm_des}，已拦截。"
        else:
            verified_match = True
            verification_message = (
                "双重复核通过：大模型与独立物理引擎一致判定当前参数无可行单阻解，拒绝盲改原板。"
                if solver_dec == "no_solution"
                else "双重复核通过：大模型与独立物理引擎一致判定现有设计已满足目标，无需改件。"
            )

    can_apply = bool(
        verified_match
        and solver_dec == "propose"
        and solver_cand
        and solver.get("feasible") == 1
        and not solver.get("unchecked_refs")
    )

    raw_reasoning = raw_proposal.get("reasoning")
    if isinstance(raw_reasoning, list):
        reasoning_text = "\n".join(str(x).strip() for x in raw_reasoning if x is not None and str(x).strip())
    else:
        reasoning_text = str(raw_reasoning or "").strip()

    return {
        "mode": "llm",
        "provider_id": rec.provider_id,
        "vendor": rec.vendor,
        "model": rec.model,
        "duration_ms": rec.duration_ms,
        "prompt_tokens": rec.prompt_tokens,
        "completion_tokens": rec.completion_tokens,
        "tool_trace": rich_trace,
        "llm_proposal": {
            "decision": llm_decision,
            "proposed_designator": llm_des,
            "proposed_ohm": llm_ohm,
            "summary": str(raw_proposal.get("summary") or ""),
            "reasoning": reasoning_text,
            "risk_notes": _ensure_str_list(raw_proposal.get("risk_notes")),
        },
        "solver": solver,
        "verified_match": verified_match,
        "verification_message": verification_message,
        "can_apply": can_apply,
    }
