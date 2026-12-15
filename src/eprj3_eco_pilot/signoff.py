"""投产前（Tape-out Sign-off）电路逻辑排雷与嘉立创 SMT 基础库自动降本自愈引擎。

专注捕捉传统 EDA DRC 报 0 违例但会导致通电异常/烧毁或白交 SMT 扩展库换料费的典型工程隐患，
所有推荐的基础库替代料号均已通过本机 `lceda-pro` (`eda.lib_Device.getByLcscIds`) 实时核验。
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Literal

from pydantic import BaseModel, Field

from eprj3_eco_pilot.graph import DEFAULT_SETUP_FEE_RMB, audit_bom_and_supply_chain, is_global_power_net
from eprj3_eco_pilot.models import ProjectModel, SchComponent

# 已通过本机嘉立创客户端 eda.lib_Device.getByLcscIds 实时核验的 Basic Part 替代目录
VERIFIED_BASIC_PARTS: tuple[dict[str, Any], ...] = (
    # --- 0603 电阻 Basic Part ---
    {
        "kind": "R",
        "footprint": "0603",
        "value": "5.1kΩ",
        "ohms": 5100.0,
        "lcsc_part": "C23186",
        "manufacturer_part": "0603WAF5101T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 5.1kΩ ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "4.7kΩ",
        "ohms": 4700.0,
        "lcsc_part": "C23162",
        "manufacturer_part": "0603WAF4701T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 4.7kΩ ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "10kΩ",
        "ohms": 10000.0,
        "lcsc_part": "C25804",
        "manufacturer_part": "0603WAF1002T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 10kΩ ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "1kΩ",
        "ohms": 1000.0,
        "lcsc_part": "C21190",
        "manufacturer_part": "0603WAF1001T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 1kΩ ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "330Ω",
        "ohms": 330.0,
        "lcsc_part": "C23138",
        "manufacturer_part": "0603WAF3300T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 330Ω ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "100Ω",
        "ohms": 100.0,
        "lcsc_part": "C22775",
        "manufacturer_part": "0603WAF1000T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 100Ω ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "100kΩ",
        "ohms": 100000.0,
        "lcsc_part": "C25803",
        "manufacturer_part": "0603WAF1003T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 100kΩ ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "3kΩ",
        "ohms": 3000.0,
        "lcsc_part": "C4211",
        "manufacturer_part": "0603WAF3001T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 3kΩ ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "2kΩ",
        "ohms": 2000.0,
        "lcsc_part": "C22975",
        "manufacturer_part": "0603WAF2001T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 2kΩ ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "1MΩ",
        "ohms": 1000000.0,
        "lcsc_part": "C22935",
        "manufacturer_part": "0603WAF1004T5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 1MΩ ±1% 0603",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0603",
        "value": "47Ω",
        "ohms": 47.0,
        "lcsc_part": "C23182",
        "manufacturer_part": "0603WAF470JT5E",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 47Ω ±5% 0603",
        "has_3d_model": True,
    },
    # --- 0402 电阻 Basic Part ---
    {
        "kind": "R",
        "footprint": "0402",
        "value": "5.1kΩ",
        "ohms": 5100.0,
        "lcsc_part": "C25905",
        "manufacturer_part": "0402WGF5101TCE",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 5.1kΩ ±1% 0402",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0402",
        "value": "4.7kΩ",
        "ohms": 4700.0,
        "lcsc_part": "C25900",
        "manufacturer_part": "0402WGF4701TCE",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 4.7kΩ ±1% 0402",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0402",
        "value": "10kΩ",
        "ohms": 10000.0,
        "lcsc_part": "C25744",
        "manufacturer_part": "0402WGF1002TCE",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 10kΩ ±1% 0402",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0402",
        "value": "2.2kΩ",
        "ohms": 2200.0,
        "lcsc_part": "C25879",
        "manufacturer_part": "0402WGF2201TCE",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 2.2kΩ ±1% 0402",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0402",
        "value": "10Ω",
        "ohms": 10.0,
        "lcsc_part": "C25077",
        "manufacturer_part": "0402WGF100JTCE",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 10Ω ±5% 0402",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0402",
        "value": "200Ω",
        "ohms": 200.0,
        "lcsc_part": "C25087",
        "manufacturer_part": "0402WGF2000TCE",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 200Ω ±1% 0402",
        "has_3d_model": True,
    },
    {
        "kind": "R",
        "footprint": "0402",
        "value": "510Ω",
        "ohms": 510.0,
        "lcsc_part": "C25123",
        "manufacturer_part": "0402WGF5100TCE",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "厚膜电阻 510Ω ±1% 0402",
        "has_3d_model": True,
    },
    # --- 电容 Basic Part (0603 / 0402 / 0805) ---
    {
        "kind": "C",
        "footprint": "0603",
        "value": "100nF",
        "farads": 100e-9,
        "lcsc_part": "C14663",
        "manufacturer_part": "CC0603KRX7R9BB104",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 100nF 50V 0603",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0402",
        "value": "100nF",
        "farads": 100e-9,
        "lcsc_part": "C1525",
        "manufacturer_part": "CL05B104KO5NNNC",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 100nF 16V 0402",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0603",
        "value": "10nF",
        "farads": 10e-9,
        "lcsc_part": "C57112",
        "manufacturer_part": "0603B103K500NT",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 10nF 50V 0603",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0603",
        "value": "10uF",
        "farads": 10e-6,
        "lcsc_part": "C19702",
        "manufacturer_part": "CL10A106KP8NNNC",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 10uF 10V 0603",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0603",
        "value": "22uF",
        "farads": 22e-6,
        "lcsc_part": "C59461",
        "manufacturer_part": "CL10A226MQ8NRNC",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 22uF 6.3V 0603",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0603",
        "value": "1uF",
        "farads": 1e-6,
        "lcsc_part": "C15849",
        "manufacturer_part": "CL10A105KB8NNNC",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 1uF 50V 0603",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0402",
        "value": "1uF",
        "farads": 1e-6,
        "lcsc_part": "C52923",
        "manufacturer_part": "CL05A105KA5NQNC",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 1uF 25V 0402",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0603",
        "value": "4.7uF",
        "farads": 4.7e-6,
        "lcsc_part": "C19666",
        "manufacturer_part": "CL10A475KO8NNNC",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 4.7uF 16V 0603",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0805",
        "value": "22uF",
        "farads": 22e-6,
        "lcsc_part": "C45783",
        "manufacturer_part": "CL21A226MAQNNNE",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 22uF 25V 0805",
        "has_3d_model": True,
    },
    {
        "kind": "C",
        "footprint": "0402",
        "value": "20pF",
        "farads": 20e-12,
        "lcsc_part": "C1554",
        "manufacturer_part": "0402CG200J500NT",
        "jlcpcb_class": "Basic Part",
        "lcsc_part_name": "贴片电容 20pF 50V 0402",
        "has_3d_model": True,
    },
)

# 经立创商城官方公开接口实测核验的补充 E24 标准阻容清单（供 Agent 选型探索与防误杀核验，共组成 52 项标准离线库）
EXTENDED_E24_BASIC_PARTS: tuple[dict[str, Any], ...] = (
    {"kind": "R", "footprint": "0603", "value": "0Ω", "ohms": 0.0, "lcsc_part": "C21189", "manufacturer_part": "0603WAF0000T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 0Ω 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "220Ω", "ohms": 220.0, "lcsc_part": "C22962", "manufacturer_part": "0603WAF2200T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 220Ω ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "510Ω", "ohms": 510.0, "lcsc_part": "C23193", "manufacturer_part": "0603WAF5100T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 510Ω ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "2.2kΩ", "ohms": 2200.0, "lcsc_part": "C4190", "manufacturer_part": "0603WAF2201T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 2.2kΩ ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "20kΩ", "ohms": 20000.0, "lcsc_part": "C4184", "manufacturer_part": "0603WAF2002T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 20kΩ ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "22kΩ", "ohms": 22000.0, "lcsc_part": "C31850", "manufacturer_part": "0603WAF2202T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 22kΩ ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "33kΩ", "ohms": 33000.0, "lcsc_part": "C4216", "manufacturer_part": "0603WAF3302T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 33kΩ ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "47kΩ", "ohms": 47000.0, "lcsc_part": "C25819", "manufacturer_part": "0603WAF4702T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 47kΩ ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0402", "value": "0Ω", "ohms": 0.0, "lcsc_part": "C17168", "manufacturer_part": "0402WGF0000TCE", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 0Ω 0402", "has_3d_model": True},
    {"kind": "R", "footprint": "0402", "value": "100Ω", "ohms": 100.0, "lcsc_part": "C25076", "manufacturer_part": "0402WGF1000TCE", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 100Ω ±1% 0402", "has_3d_model": True},
    {"kind": "R", "footprint": "0402", "value": "330Ω", "ohms": 330.0, "lcsc_part": "C25104", "manufacturer_part": "0402WGF3300TCE", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 330Ω ±1% 0402", "has_3d_model": True},
    {"kind": "R", "footprint": "0402", "value": "1kΩ", "ohms": 1000.0, "lcsc_part": "C11702", "manufacturer_part": "0402WGF1001TCE", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 1kΩ ±1% 0402", "has_3d_model": True},
    {"kind": "R", "footprint": "0402", "value": "47kΩ", "ohms": 47000.0, "lcsc_part": "C25792", "manufacturer_part": "0402WGF4702TCE", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 47kΩ ±1% 0402", "has_3d_model": True},
    {"kind": "R", "footprint": "0402", "value": "100kΩ", "ohms": 100000.0, "lcsc_part": "C25741", "manufacturer_part": "0402WGF1003TCE", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 100kΩ ±1% 0402", "has_3d_model": True},
    {"kind": "R", "footprint": "0805", "value": "100Ω", "ohms": 100.0, "lcsc_part": "C17408", "manufacturer_part": "0805W8F1000T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 100Ω ±1% 0805", "has_3d_model": True},
    {"kind": "R", "footprint": "0805", "value": "1kΩ", "ohms": 1000.0, "lcsc_part": "C17513", "manufacturer_part": "0805W8F1001T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 1kΩ ±1% 0805", "has_3d_model": True},
    {"kind": "R", "footprint": "0805", "value": "4.7kΩ", "ohms": 4700.0, "lcsc_part": "C17673", "manufacturer_part": "0805W8F4701T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 4.7kΩ ±1% 0805", "has_3d_model": True},
    {"kind": "R", "footprint": "0805", "value": "10kΩ", "ohms": 10000.0, "lcsc_part": "C17414", "manufacturer_part": "0805W8F1002T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 10kΩ ±1% 0805", "has_3d_model": True},
    {"kind": "C", "footprint": "0402", "value": "10nF", "farads": 10e-9, "lcsc_part": "C15195", "manufacturer_part": "CL05B103KB5NNNC", "jlcpcb_class": "Basic Part", "lcsc_part_name": "贴片电容 10nF 50V 0402", "has_3d_model": True},
    {"kind": "C", "footprint": "0402", "value": "10uF", "farads": 10e-6, "lcsc_part": "C15525", "manufacturer_part": "CL05A106MQ5NUNC", "jlcpcb_class": "Basic Part", "lcsc_part_name": "贴片电容 10uF 6.3V 0402", "has_3d_model": True},
    {"kind": "C", "footprint": "0603", "value": "20pF", "farads": 20e-12, "lcsc_part": "C1648", "manufacturer_part": "CL10C200JB8NNNC", "jlcpcb_class": "Basic Part", "lcsc_part_name": "贴片电容 20pF 50V 0603", "has_3d_model": True},
    {"kind": "C", "footprint": "0603", "value": "22pF", "farads": 22e-12, "lcsc_part": "C1653", "manufacturer_part": "CL10C220JB8NNNC", "jlcpcb_class": "Basic Part", "lcsc_part_name": "贴片电容 22pF 50V 0603", "has_3d_model": True},
    {"kind": "C", "footprint": "0805", "value": "100nF", "farads": 100e-9, "lcsc_part": "C49678", "manufacturer_part": "CC0805KRX7R9BB104", "jlcpcb_class": "Basic Part", "lcsc_part_name": "贴片电容 100nF 50V 0805", "has_3d_model": True},
    {"kind": "C", "footprint": "0805", "value": "10uF", "farads": 10e-6, "lcsc_part": "C15850", "manufacturer_part": "CL21A106KAYNNNE", "jlcpcb_class": "Basic Part", "lcsc_part_name": "贴片电容 10uF 25V 0805", "has_3d_model": True},
)

ALL_VERIFIED_PARTS: tuple[dict[str, Any], ...] = (*VERIFIED_BASIC_PARTS, *EXTENDED_E24_BASIC_PARTS)

# 经立创商城官方接口实测核验的工业电源/总线专用增补目录（独立于 52 项标准基础库，供开关电源反馈、高压 MLCC 与现场总线排雷使用）
INDUSTRIAL_POWER_PARTS: tuple[dict[str, Any], ...] = (
    {"kind": "R", "footprint": "0603", "value": "39kΩ", "ohms": 39000.0, "lcsc_part": "C23153", "manufacturer_part": "0603WAF3902T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 39kΩ ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "15kΩ", "ohms": 15000.0, "lcsc_part": "C22809", "manufacturer_part": "0603WAF1502T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 15kΩ ±1% 0603", "has_3d_model": True},
    {"kind": "R", "footprint": "0603", "value": "120Ω", "ohms": 120.0, "lcsc_part": "C22787", "manufacturer_part": "0603WAF1200T5E", "jlcpcb_class": "Basic Part", "lcsc_part_name": "厚膜电阻 120Ω ±1% 0603", "has_3d_model": True},
    {"kind": "C", "footprint": "1206", "value": "10uF 50V", "farads": 10e-6, "lcsc_part": "C13585", "manufacturer_part": "CL31A106KBHNNNE", "jlcpcb_class": "Extended Part", "lcsc_part_name": "贴片电容 10uF 50V X5R 1206", "has_3d_model": True},
)


class SignoffFixAction(BaseModel):
    """对应于单颗器件的原子级原理图自愈/省钱替换操作（与 EcoAction 字段对齐）。"""

    action_type: Literal["update_sch_attrs"] = "update_sch_attrs"
    designator: str
    updates: dict[str, str] = Field(default_factory=dict)
    rationale: str = ""
    source_rule: str = ""


class PullupPath(BaseModel):
    net: str
    ref: str
    rail: str
    ohms: float
    needs_review: bool


class SignoffFinding(BaseModel):
    """单条投产前电路逻辑/供应链体检项结论。"""

    rule_id: str
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "REVIEW", "PASS"]
    category: str
    title: str
    designators: list[str] = Field(default_factory=list)
    nets: list[str] = Field(default_factory=list)
    detail: str
    suggestion: str = ""
    pullup_paths: list[PullupPath] = Field(default_factory=list)
    auto_fixes: list[SignoffFixAction] = Field(default_factory=list)
    estimated_savings_rmb: float = 0.0


class CostOptimizationItem(BaseModel):
    """单组可平替为嘉立创基础库的扩展库降本明细。"""

    old_lcsc: str
    new_lcsc: str
    new_manufacturer_part: str
    value: str
    footprint: str
    designators: list[str] = Field(default_factory=list)
    quantity: int = 1
    estimated_savings_rmb: float = DEFAULT_SETUP_FEE_RMB


class SignoffReport(BaseModel):
    """工程投产前（Tape-out Sign-off）完整排雷与 SMT 降本评估报告。"""

    project_name: str
    health_score: int
    critical_count: int = 0
    high_count: int = 0
    medium_count: int = 0
    review_count: int = 0
    pass_count: int = 0
    findings: list[SignoffFinding] = Field(default_factory=list)
    cost_optimizations: list[CostOptimizationItem] = Field(default_factory=list)
    total_potential_savings_rmb: float = 0.0
    extended_fee_before_rmb: float = 0.0
    extended_fee_after_rmb: float = 0.0
    recommended_actions: list[SignoffFixAction] = Field(default_factory=list)


def normalize_footprint(raw: str | None) -> str:
    """从各种封装描述（如 R0603、0603_L、CAP-0402）提取标准阻容封装名。"""
    text = (raw or "").upper()
    for pkg in ("0402", "0603", "0805", "1206", "0201"):
        if pkg in text:
            return pkg
    return text.strip()


_PKG_CODES = frozenset({"0201", "0402", "0603", "0805", "1206", "1210", "2010", "2512"})
_R_EXCLUDED_PREFIX_RE = re.compile(r"^(?:RN|RP|RV|RT|RL|RY|RF|RST)(?:\d|$)", re.I)
_C_EXCLUDED_PREFIX_RE = re.compile(r"^(?:CN|CON|CONN|CR|CS|CLK|CPU)(?:\d|$)", re.I)
_VOLTAGE_RE = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*V(?![A-Za-z0-9])", re.I)
_TOLERANCE_RE = re.compile(r"(?:±|\+/-)?\s*(\d+(?:\.\d+)?)\s*%")


def _extract_voltage_v(text: str | None) -> float | None:
    if not text:
        return None
    matches = [float(m.group(1)) for m in _VOLTAGE_RE.finditer(text)]
    return max(matches) if matches else None


def _extract_tolerance_pct(text: str | None) -> float | None:
    if not text:
        return None
    matches = [float(m.group(1)) for m in _TOLERANCE_RE.finditer(text)]
    return min(matches) if matches else None


def _infer_net_voltage_v(net_name: str) -> float | None:
    up = net_name.strip().upper()
    if up in ("GND", "AGND", "DGND", "PGND", "VSS", "BAT_N"):
        return 0.0
    if up in ("3V3", "+3V3", "3.3V", "VDD_3V3", "VCC_3V3", "3V3_SYS", "V3V3"):
        return 3.3
    if up in ("5V", "+5V", "VBUS", "USB_VBUS", "5V_USB", "VCC_5V", "V5V"):
        return 5.0
    if up in ("BAT_P", "VBAT", "VCC_SYS"):
        return 4.2
    if up in ("VCC", "VDD"):
        return 5.0
    if up in ("12V", "+12V", "VIN_12V"):
        return 12.0
    if up in ("24V", "+24V", "VIN_24V"):
        return 24.0
    m = re.search(r"(?:^|[+_\-])(\d+(?:\.\d+)?)V(?:$|[_\-])", up)
    if m:
        return float(m.group(1))
    m2 = re.search(r"(?:^|[+_\-])(\d+)V(\d+)(?:$|[_\-])", up)
    if m2:
        return float(f"{m2.group(1)}.{m2.group(2)}")
    return None


def _is_gnd_net(net_name: str) -> bool:
    up = net_name.strip().upper()
    if up == "BAT_N":
        return False
    return up in ("GND", "AGND", "DGND", "PGND", "VSS", "GND_ISO", "SGND") or up.endswith("_GND") or up.startswith("GND_")


def parse_resistance_ohms(text: str | None) -> float | None:
    """解析电阻规格字符串（兼容 4R7/4R7Ω/2k2/0R/10M/10mR/R05/100 及精度耐压后缀如 10k 1%、10kΩ 1%、5.1k 1% 0603）。"""
    if not text:
        return None
    raw = text.strip().replace("\u00a0", " ")
    if not raw:
        return None

    # 明显为电容/电感/晶振频率且不含 Ω/ohm 标记时，拒绝误判为电阻
    if re.search(r"(?<![A-Za-z])(?:uF|nF|pF|μF|µF|mF|uH|nH|mH|Hz)\b", raw, re.I) and not re.search(
        r"Ω|ohm", raw, re.I
    ):
        return None

    # 1) 前导 R 小数记法（如 R05 -> 0.05Ω, R1 -> 0.1Ω）
    m_lead = re.search(r"(?<![A-Za-z0-9.])([rR])(\d+)(?:Ω|ohm)?(?![A-Za-z0-9.])", raw)
    if m_lead:
        frac_str = m_lead.group(2)
        return int(frac_str) / (10 ** len(frac_str))

    # 2) RKM 记法（4R7 / 4R7Ω / 2k2 / 2k2 1% / 1m5 / 0R1）：保留空格边界并区分 m(毫欧) 与 M(兆欧)
    m_rkm = re.search(r"(?<![A-Za-z0-9.])(\d+)([kKmMrR])(\d+)(?:Ω|ohm)?(?![A-Za-z0-9.])", raw)
    if m_rkm:
        whole = int(m_rkm.group(1))
        unit = m_rkm.group(2)
        frac_str = m_rkm.group(3)
        val = whole + int(frac_str) / (10 ** len(frac_str))
        if unit in ("k", "K"):
            return val * 1_000.0
        if unit == "M":
            return val * 1_000_000.0
        if unit == "m":
            return val * 1e-3
        return val

    # 3) 常规数值 + 显式电阻单位（如 10k 1% / 10kΩ 1% / 5.1kΩ 1% 0603 / 330R ±5% / 50mR 1% / 10k 50V）
    m_std = re.search(
        r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(m(?:Ω|ohm|[rR])|[kKM](?:Ω|ohm)?|Ω|ohm|[rR])(?![A-Za-z0-9])",
        raw,
    )
    if m_std:
        val = float(m_std.group(1))
        u_raw = m_std.group(2)
        if u_raw.startswith(("k", "K")):
            return val * 1_000.0
        if u_raw.startswith("M"):
            return val * 1_000_000.0
        if u_raw.startswith("m"):
            return val * 1e-3
        return val

    # 4) 纯数字裸阻值（如 "100" / "330" / "0"），显式排除四位贴片封装代码
    if re.fullmatch(r"\d+(?:\.\d+)?", raw) and raw not in _PKG_CODES:
        return float(raw)

    return None


def parse_capacitance_farads(text: str | None) -> float | None:
    """解析电容规格字符串（兼容 0.1uF/0.1µF/0.1μF/100nF 50V/100n/100p/0.1u/4u7/2n2/10uF 10%）。"""
    if not text:
        return None
    raw = text.strip().replace("\u00a0", " ").replace("\u03bc", "u").replace("\u00b5", "u")
    if not raw:
        return None

    # 明显为电阻或电感时拒绝误判
    if re.search(r"Ω|ohm|(?<![A-Za-z])(?:uH|nH|mH)\b", raw, re.I):
        return None

    # 1) RKM 电容记法（4u7 / 2n2 / 1p5 / 0u1 / 4u7F）
    m_rkm = re.search(r"(?<![A-Za-z0-9.])(\d+)([unpUNP])(\d+)[fF]?(?![A-Za-z0-9.])", raw)
    if m_rkm:
        whole = int(m_rkm.group(1))
        unit = m_rkm.group(2).lower()
        frac_str = m_rkm.group(3)
        val = whole + int(frac_str) / (10 ** len(frac_str))
        scale = {"u": 1e-6, "n": 1e-9, "p": 1e-12}.get(unit)
        return val * scale if scale else None

    # 2) 标准完整单位（uF / nF / pF / mF / F），保留空格边界以兼容 "100nF 50V"、"10uF 10%"
    m_full = re.search(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*(uF|nF|pF|mF|F)(?![A-Za-z0-9])", raw, re.I)
    if m_full:
        val = float(m_full.group(1))
        unit = m_full.group(2).lower()
        scale = {"f": 1.0, "mf": 1e-3, "uf": 1e-6, "nf": 1e-9, "pf": 1e-12}.get(unit)
        return val * scale if scale else None

    # 3) 工程无 F 简写（100n / 100p / 22p / 0.1u / 10u），词尾负向断言自动排除 uA/ns/um/uH 等非电容单位
    m_short = re.search(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)\s*([unp])(?![A-Za-z0-9])", raw, re.I)
    if m_short:
        val = float(m_short.group(1))
        unit = m_short.group(2).lower()
        scale = {"u": 1e-6, "n": 1e-9, "p": 1e-12}.get(unit)
        return val * scale if scale else None

    return None


def find_basic_part(
    kind: Literal["R", "C"],
    target_val: float,
    footprint: str | None,
    *,
    min_voltage_v: float | None = None,
    max_tolerance_pct: float | None = None,
) -> dict[str, Any] | None:
    """在全量 52 颗已核验 Basic Part 库中寻找同物理量（误差 <=1%）、严格同封装且满足耐压/精度下限的替代料号。"""
    fp = normalize_footprint(footprint)
    if fp not in ("0402", "0603", "0805"):
        return None
    candidates: list[dict[str, Any]] = []
    for item in ALL_VERIFIED_PARTS:
        if item["kind"] != kind or item["footprint"] != fp:
            continue
        ref_val = item.get("ohms") if kind == "R" else item.get("farads")
        if ref_val is None:
            continue
        if target_val == 0.0:
            if ref_val != 0.0:
                continue
        else:
            if ref_val <= 0:
                continue
            rel_err = abs(ref_val - target_val) / max(target_val, 1e-15)
            if rel_err > 0.01:
                continue
        if kind == "C" and min_voltage_v is not None:
            cat_v = _extract_voltage_v(item.get("lcsc_part_name"))
            if cat_v is None or cat_v + 1e-6 < min_voltage_v:
                continue
        if kind == "R" and max_tolerance_pct is not None and target_val > 0.0:
            cat_tol = _extract_tolerance_pct(item.get("lcsc_part_name"))
            if cat_tol is None or cat_tol > max_tolerance_pct + 1e-6:
                continue
        candidates.append(item)
    return candidates[0] if candidates else None


def _build_updates(cat: dict[str, Any]) -> dict[str, str]:
    return {
        "Value": str(cat["value"]),
        "Name": str(cat["value"]),
        "Supplier Part": str(cat["lcsc_part"]),
        "Manufacturer Part": str(cat["manufacturer_part"]),
        "JLCPCB Part Class": str(cat["jlcpcb_class"]),
        "LCSC Part Name": str(cat["lcsc_part_name"]),
    }


def _find_by_lcsc(lcsc_id: str) -> dict[str, Any] | None:
    target = lcsc_id.strip().upper()
    for item in (*ALL_VERIFIED_PARTS, *INDUSTRIAL_POWER_PARTS):
        if item["lcsc_part"].upper() == target:
            return item
    return None


def find_industrial_part(
    kind: Literal["R", "C"],
    target_val: float,
    footprint: str | None,
    *,
    min_voltage_v: float | None = None,
) -> dict[str, Any] | None:
    """在标准 52 项基础库 + 工业电源/总线专用增补目录中按严格同封装查找实测核验料号。"""
    fp = normalize_footprint(footprint)
    if fp not in ("0402", "0603", "0805", "1206"):
        return None
    for item in (*INDUSTRIAL_POWER_PARTS, *ALL_VERIFIED_PARTS):
        if item["kind"] != kind or item["footprint"] != fp:
            continue
        ref_val = item.get("ohms") if kind == "R" else item.get("farads")
        if ref_val is None or ref_val <= 0:
            continue
        if abs(ref_val - target_val) / max(target_val, 1e-15) > 0.015:
            continue
        if kind == "C" and min_voltage_v is not None:
            cat_v = _extract_voltage_v(item.get("lcsc_part_name"))
            if cat_v is None or cat_v + 1e-6 < min_voltage_v:
                continue
        return item
    return None


def _is_resistor_comp(comp: SchComponent) -> bool:
    des = (comp.designator or "").strip().upper()
    return des.startswith("R") and not _R_EXCLUDED_PREFIX_RE.match(des)


def _is_capacitor_comp(comp: SchComponent) -> bool:
    des = (comp.designator or "").strip().upper()
    return des.startswith("C") and not _C_EXCLUDED_PREFIX_RE.match(des)


def _is_crystal_candidate(comp: SchComponent) -> bool:
    """优先看器件标注，保留常用位号及带板区前缀的频率器件。"""
    ref = (comp.designator or "").strip().upper()
    if comp.not_fitted or not ref.startswith("Y"):
        return False
    label = " ".join(x for x in (comp.value, comp.name, comp.description) if x)
    if re.search(r"有源晶振|有源振荡|\b(?:TCXO|VCXO|OCXO|MEMS|SPXO)\b", label, re.I):
        return False
    if re.search(r"\d\s*[kmg]?hz\b|\b(?:crystal|xtal)\b|无源晶振|石英晶体", label, re.I):
        return True
    if re.search(r"Ω|ohm|电阻|电容", label, re.I) or parse_capacitance_farads(comp.value) is not None:
        return False
    return bool(re.fullmatch(r"Y[0-9]+", ref))


_BUS_LINE = re.compile(r"(?:^|[_-])(?:SDA|SCL)\d*(?:$|[_-])", re.I)
_PULL_RAIL = re.compile(
    r"(?:VCC|VDD)(?:IO|_IO|_?(?:\d+(?:\.\d+)?V|\d+V\d+))?|"
    r"\+?(?:\d+(?:\.\d+)?V|\d+V\d+)(?:_(?:A|D|SYS|IO))?", re.I)
_HEADER = re.compile(r"排针|排母|插孔结构|连接器|接插件|\b(?:HEADER|CONNECTOR|HDR)\b", re.I)


def _rail_has_support(
    rail: str, components: dict[str, SchComponent],
    net_refs: dict[str, set[str]], ref_nets: dict[str, set[str]],
) -> bool:
    """带域名的电源需同时有已装配芯片和接地电容佐证，仍不证明上电状态。"""
    ic = bypass = False
    for ref in net_refs.get(rail, ()):
        part = components.get(ref)
        if not part or part.not_fitted:
            continue
        if re.fullmatch(r"(?:U|IC)\d+[A-Z]?", ref, re.I):
            ic = True
        if _is_capacitor_comp(part) and len(ref_nets[ref]) == 2:
            bypass |= any(_is_gnd_net(n) for n in ref_nets[ref] if n != rail)
    return ic and bypass


def _bus_review(
    project: ProjectModel, components: dict[str, SchComponent],
    net_refs: dict[str, set[str]], ref_nets: dict[str, set[str]],
) -> SignoffFinding | None:
    """SCL/SDA 也用于串行显示屏。先看同端点的控制信号，再判断板上上拉。"""
    nets = sorted(n for n in project.nets if _BUS_LINE.search(n))
    if not nets or not project.pad_nets:
        return None
    review, missing, evidence, valid = [], [], set(), set()
    reasons = []
    paths = []
    for net in nets:
        refs = sorted(net_refs.get(net, ()))
        taps, headers, display = [], [], []
        other_rails = []
        uncertain = []
        for ref in refs:
            c = components.get(ref)
            if not c or c.not_fitted:
                continue
            adjacent = ref_nets[ref]
            # 同一器件同一前缀的 CS 和 DC，避免把 MCU 上另一条总线的片选算进来。
            match = re.fullmatch(r"(.*[_-])?(?:SCL|SDA)(\d*)", net, re.I)
            if match:
                prefix, suffix = (x or "" for x in match.groups())
                names = {name.upper() for name in adjacent}
                if all((prefix + token + suffix).upper() in names for token in ("SCL", "SDA", "CS", "DC")):
                    display.append(ref)
            label = " ".join(v for v in (c.name, c.description, c.footprint_name) if v)
            if re.fullmatch(r"(?:J|CN|CON|HDR)\d+", ref, re.I) or _HEADER.search(label):
                headers.append(ref)
            if not _is_resistor_comp(c) or len(adjacent) != 2:
                continue
            far, = adjacent - {net}
            ohms = parse_resistance_ohms(c.value)
            base, _, domain = far.upper().rpartition("_")
            qualified = domain in {"AON", "SW"} and bool(_PULL_RAIL.fullmatch(base))
            supply = base if qualified else far.upper()
            if _PULL_RAIL.fullmatch(supply) and not re.fullmatch(r"\+?0+(?:\.0+)?V0*", supply):
                # 仅核对电阻接到候选电源，不推断 VDDIO 的具体电压。
                voltage = _infer_net_voltage_v(supply)
                if voltage is not None and voltage <= 0:
                    continue
                if ohms is not None and 800 <= ohms <= 15000:
                    check = qualified and (domain == "SW" or not _rail_has_support(
                        far, components, net_refs, ref_nets))
                    paths.append(PullupPath(net=net, ref=ref, rail=far, ohms=ohms, needs_review=check))
                    (uncertain if check else taps).append(ref)
                else:
                    other_rails.append(ref)
        if display:
            review.append(net)
            evidence.update(display)
            reasons.append("同组信号还包含 CS 和 DC，可能是四线 SPI 显示接口。先核对屏幕引脚定义。")
        elif taps:
            valid.update(taps)
        elif headers or other_rails or uncertain or not refs:
            review.append(net)
            evidence.update(headers + other_rails + uncertain)
            if uncertain:
                reasons.append("存在候选上拉支路。电源受控或旁证不足，请核对电源域和上电时序。")
            elif headers:
                reasons.append("信号接到连接器，板上未确认上拉。请核对外接模块原理图及其供电电压。")
            if other_rails:
                reasons.append("找到接电源的支路，阻值缺失或超出 0.8–15 kΩ 初筛范围。")
            if not refs:
                reasons.append("没有可核对的联网焊盘。")
        else:
            missing.append(net)
            evidence.update(refs)
    if missing or review:
        detail = []
        if missing:
            detail.append("、".join(missing) + " 未找到已装配且接到可识别电源的上拉电阻。")
        if review:
            detail.append("、".join(review) + " 需要确认接口类型、供电或板外连接。")
            detail.extend(dict.fromkeys(reasons))
        return SignoffFinding(
            rule_id="SIGNOFF-04", category="数字通信总线",
            severity="HIGH" if missing else "REVIEW",
            title="I²C 候选网络缺少明确的板上上拉" if missing else "先确认接口类型和上拉位置",
            nets=missing + review, designators=sorted(evidence), detail="".join(detail),
            pullup_paths=paths,
            suggestion="确认使用开漏 I²C 后，再按电压、总线电容和上升时间核算上拉阻值。",
        )
    return SignoffFinding(
        rule_id="SIGNOFF-04", severity="PASS", category="数字通信总线",
        title="I²C 候选网络已识别板上上拉", designators=sorted(valid), nets=nets, pullup_paths=paths,
        detail=f"{len(nets)} 条候选网络均有接电源的电阻，阻值在 0.8–15 kΩ 初筛范围。仍需核对电压和上升时间。",
    )


def run_hardware_signoff(project: ProjectModel) -> SignoffReport:
    """运行 10 项投产前电气逻辑排雷与嘉立创 SMT 基础库省钱审计。"""
    sch_real = [c for c in project.sch_components if not c.is_power_or_port and c.designator]
    sch_by_des: dict[str, SchComponent] = {}
    for c in sch_real:
        if c.designator and c.designator not in sch_by_des:
            sch_by_des[c.designator] = c
    sch_unique = list(sch_by_des.values())

    pcb_fp_by_des = {c.designator: (c.footprint or "") for c in project.pcb_components if c.designator}

    net_to_des: dict[str, set[str]] = defaultdict(set)
    des_to_nets: dict[str, set[str]] = defaultdict(set)
    net_to_pads: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for pn in project.pad_nets:
        if not pn.net_name:
            continue
        if pn.designator:
            net_to_des[pn.net_name].add(pn.designator)
            des_to_nets[pn.designator].add(pn.net_name)
            net_to_pads[pn.net_name].add((pn.designator, pn.pad_num))

    has_pad_topology = bool(project.pad_nets)
    findings: list[SignoffFinding] = []

    def _fp_for(des: str) -> str:
        c = sch_by_des.get(des)
        return normalize_footprint((c.footprint_name if c else None) or pcb_fp_by_des.get(des))

    # =========================================================================
    # SIGNOFF-01: USB-C CC1 / CC2 下拉 5.1kΩ 握手检查（验证阻值且另一端接地）
    # =========================================================================
    cc_nets = [
        n for n in project.nets
        if re.search(r"(?:^|_)(?:USB[C\d]*_|TYPEC_)?CC[12](?:$|_)", n, re.I)
    ]
    if cc_nets and has_pad_topology:
        bad_cc_des: list[str] = []
        wrong_pull_des: list[str] = []
        missing_cc_nets: list[str] = []
        cc_fixes: list[SignoffFixAction] = []
        ok_cc_des: list[str] = []
        pd_sink_ics = {
            c.designator
            for c in sch_unique
            if c.designator
            and any(
                k in f"{c.value or ''} {c.manufacturer_part or ''} {c.name or ''}".upper()
                for k in ("CH224", "STUSB4500", "TPS25750", "IP2721", "FUSB302", "HUSB238", "LDR6328", "CYPD")
            )
        }
        pd_handled_ics: list[str] = []
        for cn in sorted(cc_nets):
            pd_on_net = sorted(net_to_des.get(cn, set()) & pd_sink_ics)
            if pd_on_net:
                pd_handled_ics.extend(pd_on_net)
                continue
            res_on_net = [d for d in sorted(net_to_des.get(cn, set())) if d in sch_by_des and _is_resistor_comp(sch_by_des[d])]
            if not res_on_net:
                missing_cc_nets.append(cn)
                continue
            for rdes in res_on_net:
                other_nets = {on for on in des_to_nets.get(rdes, set()) if on != cn}
                pulls_to_gnd = any(_is_gnd_net(on) for on in other_nets)
                ohms = parse_resistance_ohms(sch_by_des[rdes].value)
                if not pulls_to_gnd:
                    wrong_pull_des.append(rdes)
                    bad_cc_des.append(rdes)
                elif ohms is not None and 4500.0 <= ohms <= 5600.0:
                    ok_cc_des.append(rdes)
                else:
                    bad_cc_des.append(rdes)
                    fp = _fp_for(rdes)
                    cat = find_basic_part("R", 5100.0, fp)
                    if cat:
                        cc_fixes.append(
                            SignoffFixAction(
                                designator=rdes,
                                updates=_build_updates(cat),
                                rationale=f"将 USB-C {cn} 下拉电阻 {rdes} ({sch_by_des[rdes].value}) 修正为标准 5.1kΩ 基础库 ({cat['lcsc_part']})",
                                source_rule="SIGNOFF-01",
                            )
                        )
        if bad_cc_des or missing_cc_nets:
            wrong_pull_hint = (
                f"（其中 {', '.join(sorted(set(wrong_pull_des)))} 另一端未接地而是接至非地网，属错误上拉/悬空）"
                if wrong_pull_des
                else ""
            )
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-01",
                    severity="CRITICAL",
                    category="接口供电协议",
                    title="USB-C CC1/CC2 缺少或误配 5.1kΩ 下拉电阻（插 C-to-C 线将无 5V 供电）",
                    designators=sorted(set(bad_cc_des)),
                    nets=sorted(cc_nets),
                    detail=(
                        f"检测到 CC 电阻 {', '.join(sorted(set(bad_cc_des))) or '缺失'} 未正确下拉至 GND 或阻值未落入标准 4.5kΩ–5.6kΩ 区间"
                        f"（当前：{', '.join(f'{d}={sch_by_des[d].value}' for d in sorted(set(bad_cc_des))) or ', '.join(missing_cc_nets)}）{wrong_pull_hint}，"
                        "传统 DRC 不报任何错误，但接入 PD/Type-C 双头线时主机不会输出 VBUS 供电。"
                    ),
                    suggestion="确保 CC1/CC2 各自独立经 5.1kΩ Basic Part 下拉至 GND（0603→C23186 / 0402→C25905）。",
                    auto_fixes=cc_fixes,
                )
            )
        else:
            ok_detail = (
                f"已确认由专用 USB-C PD 协议芯片 {', '.join(sorted(set(pd_handled_ics)))} 内置 Rd/BMC 握手接管 CC 线，无需外置 5.1kΩ 下拉。"
                if pd_handled_ics and not ok_cc_des
                else f"已确认 {', '.join(sorted(set(ok_cc_des)))} 为 5.1kΩ 合法接地(GND)下拉，兼容 C-to-C 5V 受电握手。"
            )
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-01",
                    severity="PASS",
                    category="接口供电协议",
                    title="USB-C CC1/CC2 协议握手配置合规",
                    designators=sorted(set(ok_cc_des) | set(pd_handled_ics)),
                    nets=sorted(cc_nets),
                    detail=ok_detail,
                )
            )

    # =========================================================================
    # SIGNOFF-02: TP4056 / 4056 PROG 恒流充电安全校验（严格按原封装选型）
    # =========================================================================
    tp4056_ics = [
        c for c in sch_unique
        if re.search(r"(?:^|[^A-Z0-9])(?:TP|TC|ME|LP)?4056(?:[^0-9]|$)", f"{c.value or ''} {c.manufacturer_part or ''} {c.name or ''}".upper())
    ]
    if tp4056_ics and has_pad_topology:
        prog_bad: list[str] = []
        prog_ok: list[str] = []
        prog_fixes: list[SignoffFixAction] = []
        prog_nets_hit: list[str] = []
        for ic in tp4056_ics:
            for n in sorted(des_to_nets.get(ic.designator or "", set())):
                parts_on_n = net_to_des.get(n, set())
                r_cands = [d for d in sorted(parts_on_n) if d in sch_by_des and _is_resistor_comp(sch_by_des[d])]
                n_up = n.upper()
                is_prog_net = any(k in n_up for k in ("PROG", "ISET", "RPROG"))
                if is_prog_net and len(r_cands) == 1:
                    rdes = r_cands[0]
                    ohms = parse_resistance_ohms(sch_by_des[rdes].value)
                    if ohms is None or ohms <= 0:
                        continue
                    ichg_ma = 1200.0 / ohms * 1000.0
                    prog_nets_hit.append(n)
                    if ichg_ma > 1000.0 or ohms < 1200.0:
                        prog_bad.append(rdes)
                        fp = _fp_for(rdes)
                        cat = find_basic_part("R", 4700.0, fp)
                        if cat:
                            prog_fixes.append(
                                SignoffFixAction(
                                    designator=rdes,
                                    updates=_build_updates(cat),
                                    rationale=f"将 {ic.designator} PROG 电阻 {rdes} ({sch_by_des[rdes].value}, 约 {ichg_ma:.0f}mA 超限) 修正为同封装 4.7kΩ 基础库 {cat['lcsc_part']} (~255mA)",
                                    source_rule="SIGNOFF-02",
                                )
                            )
                    else:
                        prog_ok.append(rdes)
        if prog_bad:
            detail_vals = ", ".join(
                f"{d}={sch_by_des[d].value} (约 {1200.0 / (parse_resistance_ohms(sch_by_des[d].value) or 1) * 1000:.0f}mA)"
                for d in prog_bad
            )
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-02",
                    severity="CRITICAL",
                    category="锂电充电安全",
                    title="TP4056 PROG 恒流电阻过小导致充电电流超标过热",
                    designators=sorted(set(prog_bad)),
                    nets=sorted(set(prog_nets_hit)),
                    detail=f"检测到 PROG 电阻 {detail_vals}，远超 1000mA 单节安全阈值（易导致小容量锂电过充发热与芯片热保护失效），而常规 DRC 全绿放行。",
                    suggestion="替换为同封装 4.7kΩ 基础库（0603→C23162 / 0402→C25900 / 0805→C17673，约 255mA 安全恒流）。",
                    auto_fixes=prog_fixes,
                )
            )
        elif prog_ok:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-02",
                    severity="PASS",
                    category="锂电充电安全",
                    title="TP4056 PROG 充电电流安全边界合规",
                    designators=sorted(set(prog_ok)),
                    nets=sorted(set(prog_nets_hit)),
                    detail=f"PROG 电阻 {', '.join(f'{d}={sch_by_des[d].value}' for d in sorted(set(prog_ok)))} 对应恒流 <= 1000mA，处于安全区间。",
                )
            )

    # =========================================================================
    # SIGNOFF-03: 锂电保护负极 BAT_N 与系统地网电气隔离检查（大小写无关 + 0Ω 桥接检测）
    # =========================================================================
    bat_n_name = next((n for n in project.nets if n.upper() in ("BAT_N", "B-", "BATT_N")), None)
    if bat_n_name is not None and has_pad_topology:
        bat_pads = net_to_pads.get(bat_n_name, set())
        gnd_net_names = [n for n in net_to_pads if _is_gnd_net(n)]
        gnd_pads: set[tuple[str, str]] = set()
        for gn in gnd_net_names:
            gnd_pads.update(net_to_pads.get(gn, set()))
        overlap = sorted(bat_pads & gnd_pads)
        zero_ohm_bridges = [
            d
            for d in sorted(net_to_des.get(bat_n_name, set()))
            if d in sch_by_des
            and _is_resistor_comp(sch_by_des[d])
            and (parse_resistance_ohms(sch_by_des[d].value) == 0.0)
            and any(_is_gnd_net(on) for on in des_to_nets.get(d, set()) if on != bat_n_name)
        ]
        if overlap or zero_ohm_bridges:
            bad_des = sorted({d for d, _ in overlap} | set(zero_ohm_bridges))
            reason = (
                f"发现 {bat_n_name} 与系统地共用焊盘 {overlap}"
                if overlap
                else f"发现 0Ω 电阻 {', '.join(zero_ohm_bridges)} 直接桥接 {bat_n_name} 与系统地"
            )
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-03",
                    severity="CRITICAL",
                    category="电池保护拓扑",
                    title=f"电池保护负极 {bat_n_name} 与系统地 GND 短路（保护板失效）",
                    designators=bad_des,
                    nets=[bat_n_name, *(gnd_net_names[:2] or ["GND"])],
                    detail=f"{reason}，会旁路 DW01A/FS8205A 充放电 MOS，导致过放/短路保护彻底失效。",
                    suggestion="在原理图移除 BAT_N 到系统地的直接连线或 0Ω 短接，确保保留保护开关环路。",
                )
            )
        else:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-03",
                    severity="PASS",
                    category="电池保护拓扑",
                    title=f"电池保护负极 {bat_n_name} 与系统 GND 严格隔离",
                    designators=sorted(net_to_des.get(bat_n_name, set())),
                    nets=[bat_n_name, "GND"],
                    detail=f"{bat_n_name}（{len(bat_pads)} 焊盘）与系统地（{len(gnd_pads)} 焊盘）完全隔离，充放电保护环路有效。",
                )
            )

    # =========================================================================
    # SIGNOFF-04: 总线名称、连接器、控制信号与上拉去向
    bus = _bus_review(project, sch_by_des, net_to_des, des_to_nets)
    if bus:
        findings.append(bus)

    # =========================================================================
    # SIGNOFF-05: 离散 LED 限流安全检查（自动跳过全部全局电源/地网防误伤 + 严格同封装替换）
    # =========================================================================
    matrix_driver_des = {
        c.designator
        for c in sch_unique
        if any(k in f"{c.value or ''} {c.manufacturer_part or ''} {c.name or ''}".upper() for k in ("HT16K33", "IS31FL", "TM16", "MAX7219", "WS2812"))
    }
    matrix_nets = {n for md in matrix_driver_des if md for n in des_to_nets.get(md, set())}
    discrete_leds = [
        c for c in sch_unique
        if (c.designator or "").upper().startswith(("LED", "DL"))
        and not (des_to_nets.get(c.designator or "", set()) & matrix_nets)
    ]
    if discrete_leds and has_pad_topology:
        bad_led_res: list[str] = []
        led_fixes_by_des: dict[str, SignoffFixAction] = {}
        checked_led_res: list[str] = []
        for led in discrete_leds:
            ldes = led.designator or ""
            for ln in sorted(des_to_nets.get(ldes, set())):
                ln_up = ln.strip().upper()
                if is_global_power_net(ln) or _is_gnd_net(ln) or ln_up in ("BAT_N", "VIN", "+24V", "24V", "12V"):
                    continue
                r_cands = [d for d in net_to_des.get(ln, set()) if d in sch_by_des and _is_resistor_comp(sch_by_des[d])]
                for rdes in r_cands:
                    ohms = parse_resistance_ohms(sch_by_des[rdes].value)
                    if ohms is None:
                        continue
                    checked_led_res.append(rdes)
                    if ohms < 100.0:
                        bad_led_res.append(rdes)
                        if rdes not in led_fixes_by_des:
                            fp = _fp_for(rdes)
                            target_r = 200.0 if fp == "0402" else 330.0
                            cat = find_basic_part("R", target_r, fp)
                            if cat:
                                led_fixes_by_des[rdes] = SignoffFixAction(
                                    designator=rdes,
                                    updates=_build_updates(cat),
                                    rationale=f"将 LED 限流电阻 {rdes} ({sch_by_des[rdes].value}, 5V 下约 {(5.0 - 2.0)/max(ohms,1)*1000:.0f}mA 过流) 修正为同封装 {cat['value']} 基础库 {cat['lcsc_part']}",
                                    source_rule="SIGNOFF-05",
                                )
        if bad_led_res:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-05",
                    severity="CRITICAL",
                    category="器件过流保护",
                    title="离散 LED 限流电阻阻值过小（存在过流烧灯隐患）",
                    designators=sorted(set(bad_led_res)),
                    detail=f"检测到离散 LED 限流电阻 {', '.join(f'{d}={sch_by_des[d].value}' for d in sorted(set(bad_led_res)))} 小于 100Ω，在 3.3V–5V 驱动下电流超过 30mA，极易光衰烧毁。",
                    suggestion="原地替换为同封装 330Ω (0603→C23138) 或 200Ω (0402→C25087) 基础库电阻。",
                    auto_fixes=[led_fixes_by_des[d] for d in sorted(led_fixes_by_des)],
                )
            )
        elif checked_led_res:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-05",
                    severity="PASS",
                    category="器件过流保护",
                    title="离散 LED 限流安全检查通过",
                    designators=sorted(set(checked_led_res)),
                    detail=f"全部 {len(discrete_leds)} 颗独立发光二极管限流电阻（>=100Ω）设计安全。",
                )
            )

    # =========================================================================
    # SIGNOFF-06: IC 电源轨 100nF 高频去耦电容校验（多 Part 去重 + 排除 USB* 接插件）
    # =========================================================================
    ics = [
        c for c in sch_unique
        if (c.designator or "").upper().startswith("U")
        and not (c.designator or "").upper().startswith("USB")
    ]
    if ics:
        decouple_caps = [
            c.designator
            for c in sch_unique
            if _is_capacitor_comp(c)
            and (cap_f := parse_capacitance_farads(c.value)) is not None
            and 80e-9 <= cap_f <= 220e-9
            and c.designator
        ]
        if decouple_caps:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-06",
                    severity="PASS",
                    category="电源完整性",
                    title="IC 高频去耦电容（100nF）已配置",
                    designators=decouple_caps[:8],
                    detail=f"工程含 {len(ics)} 颗有源芯片，已配置 {len(decouple_caps)} 颗 100nF 级高频退耦电容。",
                )
            )
        else:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-06",
                    severity="HIGH",
                    category="电源完整性",
                    title="有源芯片电源轨缺少 100nF 高频去耦电容",
                    designators=[c.designator for c in ics if c.designator][:6],
                    detail=f"检测到 {len(ics)} 颗芯片（U*）但未扫描到任何 100nF 级高频去耦电容，易导致复位毛刺与 EMI 超标。",
                    suggestion="在主控与电源芯片 VCC/VDD 引脚就近加装 100nF 基础库电容（0603→C14663 / 0402→C1525）。",
                )
            )

    # =========================================================================
    # SIGNOFF-07: MCU BOOT0 / NRST 防悬空偏置校验
    # =========================================================================
    boot_rst_nets = [n for n in project.nets if any(k in n.upper() for k in ("BOOT0", "BOOT1", "NRST", "RESET"))]
    if boot_rst_nets and has_pad_topology:
        unbiased: list[str] = []
        biased_res: list[str] = []
        for bn in sorted(boot_rst_nets):
            res_hit = [
                d for d in net_to_des.get(bn, set())
                if d in sch_by_des and _is_resistor_comp(sch_by_des[d])
                and (parse_resistance_ohms(sch_by_des[d].value) or 0) >= 1000.0
            ]
            if res_hit:
                biased_res.extend(res_hit)
            else:
                unbiased.append(bn)
        if unbiased:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-07",
                    severity="HIGH",
                    category="MCU 启动可靠性",
                    title="MCU 启动/复位控制引脚缺少确定上/下拉电阻",
                    nets=unbiased,
                    detail=f"控制网络 {', '.join(unbiased)} 未检测到 >=1kΩ 确定偏置电阻，上电易随机进入 Bootloader 或误复位。",
                    suggestion="为 BOOT0/NRST 补充 10kΩ 上/下拉偏置电阻。",
                )
            )
        else:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-07",
                    severity="PASS",
                    category="MCU 启动可靠性",
                    title="MCU BOOT / NRST 启动与复位偏置可靠",
                    designators=sorted(set(biased_res)),
                    nets=sorted(boot_rst_nets),
                    detail=f"全部 {len(boot_rst_nets)} 条启动/复位控制线均挂载确定偏置电阻（{', '.join(sorted(set(biased_res)))}）。",
                )
            )

    # =========================================================================
    # SIGNOFF-08: 无源晶振对称负载电容校验（要求两条不同非地引脚各自挂载对称电容）
    # =========================================================================
    crystals = [c for c in sch_unique if _is_crystal_candidate(c)]
    if crystals and has_pad_topology:
        xtal_ok_caps: set[str] = set()
        xtal_issues: list[str] = []
        evidence = []
        for y in crystals:
            ydes = y.designator or ""
            ynets = sorted(n for n in des_to_nets.get(ydes, set()) if not _is_gnd_net(n))
            pin_cap_vals = []
            side_notes = []
            for yn in ynets:
                pin_vals = []
                for cd in sorted(net_to_des.get(yn, set())):
                    cap = sch_by_des.get(cd)
                    if not cap or cap.not_fitted or not _is_capacitor_comp(cap):
                        continue
                    # 跨接两条信号线的单颗电容不能被当成两侧各有一颗对地电容。
                    other = des_to_nets[cd] - {yn}
                    if len(other) != 1 or not _is_gnd_net(next(iter(other))):
                        continue
                    cf = parse_capacitance_farads(cap.value)
                    if cf is not None and 5e-12 <= cf <= 47e-12:
                        pin_vals.append(cf)
                        xtal_ok_caps.add(cd)
                pf = sum(pin_vals) * 1e12
                side_notes.append(f"{yn} {pf:g} pF" if pin_vals else f"{yn} 未确认")
                if pin_vals:
                    pin_cap_vals.append(pf)
            evidence.append(ydes + "（" + ("、".join(side_notes) or "缺少焊盘网络") + "）")
            if len(ynets) != 2 or len(pin_cap_vals) != 2 or abs(pin_cap_vals[0] - pin_cap_vals[1]) > 1 + 1e-9:
                xtal_issues.append(ydes)
        findings.append(
            SignoffFinding(
                rule_id="SIGNOFF-08",
                severity="MEDIUM" if xtal_issues else "PASS",
                category="时钟稳定性",
                title="晶振对地负载电容需复核" if xtal_issues else "晶振两侧对地电容标称值对称",
                designators=xtal_issues or sorted(xtal_ok_caps),
                detail="。".join(evidence) + "。仅统计单颗 5–47 pF 且未标为不装的对地电容，两侧总值相差超过 1 pF 时提示复核。",
                suggestion="请按晶体和控制器手册核对负载电容、内部电容及布线寄生。此项无法验证实际起振。",
            )
        )

    # =========================================================================
    # SIGNOFF-09: 单引脚悬空网络与未关联立创料号排查（多 Part 去重 + 纯原理图支持未绑料号检出）
    # =========================================================================
    if has_pad_topology or sch_unique:
        singletons = sorted(n for n, pads in net_to_pads.items() if len(pads) < 2) if has_pad_topology else []
        unlinked = [c.designator for c in sch_unique if not c.lcsc_part and c.designator]
        if singletons or unlinked:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-09",
                    severity="HIGH" if singletons else "MEDIUM",
                    category="可制造性完整度",
                    title="发现疑似单焊盘悬空网络或未绑定立创料号器件",
                    designators=unlinked[:10],
                    nets=singletons[:10],
                    detail=(
                        f"单引脚悬空网 {len(singletons)} 条 ({singletons[:4]})；"
                        f"未绑定 Supplier Part 器件 {len(unlinked)} 颗 ({unlinked[:4]})。"
                    ),
                    suggestion="排查悬空网是否漏连或未放 NC 标志，并为待采购器件补全立创 C 编号。",
                )
            )
        elif has_pad_topology:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-09",
                    severity="PASS",
                    category="可制造性完整度",
                    title="全板网络连通性 & BOM 料号绑定 100% 完整",
                    detail=f"已扫描 {len(net_to_pads)} 条网络（0 悬空单脚网）与 {len(sch_unique)} 颗物理器件（100% 绑定立创料号）。",
                )
            )

    # =========================================================================
    # SIGNOFF-11: 高压电源轨 (>=12V) 电容耐压、高压 ADC 遥测分压过压与双电源域 I²C 倒灌审计
    # =========================================================================
    if has_pad_topology:
        hv_cap_bad: list[str] = []
        hv_cap_fixes: list[SignoffFixAction] = []
        hv_cap_details: list[str] = []
        hv_nets_hit: set[str] = set()
        for c in sch_unique:
            if c.not_fitted or not _is_capacitor_comp(c) or not c.designator:
                continue
            cnets = des_to_nets.get(c.designator, set())
            if not any(_is_gnd_net(n) for n in cnets):
                continue
            rail_pairs = [
                (n, v)
                for n in cnets
                if not _is_gnd_net(n) and (v := _infer_net_voltage_v(n)) is not None and v >= 12.0
            ]
            if not rail_pairs:
                continue
            rail_name, rail_v = max(rail_pairs, key=lambda x: x[1])
            spec_txt = " ".join(p for p in (c.value, c.name, c.description, c.manufacturer_part) if p)
            rated_v = _extract_voltage_v(spec_txt)
            if rated_v is not None and rated_v < rail_v * 1.25:
                hv_cap_bad.append(c.designator)
                hv_nets_hit.add(rail_name)
                fp = _fp_for(c.designator)
                hv_cap_details.append(f"{c.designator}({c.value}, {fp}) 挂接 {rail_name}({rail_v:g}V) 耐压不足(<{rail_v*1.25:.0f}V)")
                # 同轨已有 >=10uF 电解/高压大电容时，0603 焊盘原地安全替换为 100nF 50V X7R 基础库高频退耦；1206 直接换 10uF 50V
                has_bulk = any(
                    other != c.designator
                    and other in sch_by_des
                    and _is_capacitor_comp(sch_by_des[other])
                    and (parse_capacitance_farads(sch_by_des[other].value) or 0.0) >= 22e-6
                    for other in net_to_des.get(rail_name, set())
                )
                repl = None
                if fp == "1206":
                    repl = find_industrial_part("C", 10e-6, "1206", min_voltage_v=rail_v * 1.5)
                elif fp in ("0603", "0805") and has_bulk:
                    repl = find_industrial_part("C", 100e-9, fp, min_voltage_v=rail_v * 1.5)
                if repl:
                    hv_cap_fixes.append(
                        SignoffFixAction(
                            designator=c.designator,
                            updates=_build_updates(repl),
                            rationale=(
                                f"将挂接在 {rail_name}({rail_v:g}V) 的欠压电容 {c.designator} ({c.value}) "
                                f"原地替换为同封装 50V 耐压电容 {repl['lcsc_part']} ({repl['value']})"
                            ),
                            source_rule="SIGNOFF-11",
                        )
                    )

        # 检查高压 (>=12V) 电阻分压接入 3.3V MCU ADC 引脚是否超过 3.3V IO 耐压红线
        hv_adc_bad: list[str] = []
        hv_adc_fixes: list[SignoffFixAction] = []
        hv_adc_details: list[str] = []
        mcu_3v3_des = {
            c.designator
            for c in sch_unique
            if c.designator
            and any(k in f"{c.value or ''} {c.manufacturer_part or ''} {c.name or ''}".upper() for k in ("STM32", "ESP32", "RA6", "RP2040", "GD32", "NRF52"))
        }
        for net_name in sorted(project.nets):
            nu = net_name.upper()
            if not any(k in nu for k in ("ADC", "MON", "SENSE", "VBUS_DIV")) or any(k in nu for k in ("FB", "EN", "SHUNT")):
                continue
            des_on = net_to_des.get(net_name, set())
            if not (des_on & mcu_3v3_des):
                continue
            r_on = [sch_by_des[d] for d in sorted(des_on) if d in sch_by_des and _is_resistor_comp(sch_by_des[d])]
            if len(r_on) < 2:
                continue
            r_top_pair = None
            r_bot_comp = None
            for rc in r_on:
                others = [on for on in des_to_nets.get(rc.designator or "", set()) if on != net_name]
                if len(others) != 1:
                    continue
                other = others[0]
                if _is_gnd_net(other):
                    r_bot_comp = rc
                elif (rv := _infer_net_voltage_v(other)) is not None and rv >= 12.0:
                    r_top_pair = (rc, other, rv)
            if r_top_pair and r_bot_comp and r_bot_comp.designator:
                r_top_c, hv_rail, hv_v = r_top_pair
                rt = parse_resistance_ohms(r_top_c.value)
                rb = parse_resistance_ohms(r_bot_comp.value)
                if rt and rb and rt > 0 and rb > 0:
                    vtap = hv_v * rb / (rt + rb)
                    if vtap > 3.30:
                        hv_adc_bad.append(r_bot_comp.designator)
                        hv_nets_hit.add(net_name)
                        fp_b = _fp_for(r_bot_comp.designator)
                        hv_adc_details.append(
                            f"{net_name} ({r_top_c.designator}={r_top_c.value}/{r_bot_comp.designator}={r_bot_comp.value}) 在 {hv_rail}({hv_v:g}V) 下输出 {vtap:.2f}V > 3.30V MCU IO 极限"
                        )
                        # 从实测 0603/0402 基础库中挑选最贴近 2.6V (安全裕量 >20%) 的下臂单阻
                        best_cand = None
                        best_err = 1e9
                        for cat in (*INDUSTRIAL_POWER_PARTS, *ALL_VERIFIED_PARTS):
                            if cat["kind"] != "R" or cat["footprint"] != fp_b or not cat.get("ohms"):
                                continue
                            cand_v = hv_v * float(cat["ohms"]) / (rt + float(cat["ohms"]))
                            if 1.80 <= cand_v <= 3.00 and abs(cand_v - 2.60) < best_err:
                                best_err = abs(cand_v - 2.60)
                                best_cand = (cat, cand_v)
                        if best_cand:
                            cat, new_v = best_cand
                            hv_adc_fixes.append(
                                SignoffFixAction(
                                    designator=r_bot_comp.designator,
                                    updates=_build_updates(cat),
                                    rationale=(
                                        f"将高压遥测分压下臂 {r_bot_comp.designator} ({r_bot_comp.value}, 输出 {vtap:.2f}V 过压) "
                                        f"修正为同封装 {cat['value']} 基础库 {cat['lcsc_part']}（输出降至 {new_v:.2f}V < 3.3V 安全）"
                                    ),
                                    source_rule="SIGNOFF-11",
                                )
                            )

        # 检查双电源域 I²C 跨域上拉倒灌（上拉至 *_AON 常供域，但从机 IC 挂载于 *_SW 开关域）
        cross_domain_des: list[str] = []
        cross_domain_nets: list[str] = []
        for net_name in sorted(project.nets):
            if not _BUS_LINE.search(net_name):
                continue
            des_on = net_to_des.get(net_name, set())
            aon_pullups: list[tuple[str, str]] = []
            sw_ics: list[tuple[str, str]] = []
            for d in sorted(des_on):
                c = sch_by_des.get(d)
                if not c or c.not_fitted:
                    continue
                dnets = des_to_nets.get(d, set())
                if _is_resistor_comp(c):
                    for on in dnets - {net_name}:
                        if on.upper().endswith("_AON"):
                            aon_pullups.append((d, on))
                elif re.fullmatch(r"(?:U|IC)\d+[A-Z]?", d, re.I):
                    has_sw = [on for on in dnets if on.upper().endswith("_SW")]
                    has_aon = [on for on in dnets if on.upper().endswith("_AON")]
                    if has_sw and not has_aon:
                        sw_ics.append((d, has_sw[0]))
            if aon_pullups and sw_ics:
                cross_domain_nets.append(net_name)
                cross_domain_des.extend([r for r, _ in aon_pullups] + [ic for ic, _ in sw_ics])

        if hv_cap_bad or hv_adc_bad:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-11",
                    severity="CRITICAL",
                    category="高压耐压与过压安全",
                    title="高压电源轨电容耐压不足或 ADC 采样分压超 MCU 3.3V 耐压红线",
                    designators=sorted(set(hv_cap_bad + hv_adc_bad)),
                    nets=sorted(hv_nets_hit),
                    detail="；".join(hv_cap_details + hv_adc_details) + "。传统 EDA DRC 全绿放行，上电极易导致电容击穿短路或烧毁 MCU IO 口。",
                    suggestion="高压输入端须选用 >=1.5× 轨压的 50V 耐压电容，且高压遥测分压输出须控制在 2.6V~3.0V 以内。",
                    auto_fixes=hv_cap_fixes + hv_adc_fixes,
                )
            )
        if cross_domain_nets:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-11B",
                    severity="HIGH",
                    category="多电源域隔离",
                    title="双电源域 I²C 跨域上拉休眠倒灌风险（3V3_AON → 3V3_SW）",
                    designators=sorted(set(cross_domain_des)),
                    nets=sorted(set(cross_domain_nets)),
                    detail=(
                        f"总线 {', '.join(sorted(set(cross_domain_nets)))} 的上拉电阻接在常供域 *_AON，而同网从机器件供电位于受控休眠域 *_SW，"
                        "当 *_SW 关断休眠时，常供域会经从机 ESD 钳位二极管倒灌供电导致整机待机漏电与总线死锁。"
                    ),
                    suggestion="将 I²C 上拉电源改接至 *_SW 开关域，或在总线间加入双 N-MOS 电平/电源域隔离开关。",
                )
            )

    # =========================================================================
    # SIGNOFF-12: 开关电源 DC-DC Buck 反馈分压物理核算（基于 Vref 公式实算输出电压）
    # =========================================================================
    if has_pad_topology:
        from eprj3_eco_pilot.power_electronics import BuckFeedbackRequest, identify_buck_vref, plan_buck_feedback

        buck_bad: list[str] = []
        buck_ok: list[str] = []
        buck_fixes: list[SignoffFixAction] = []
        buck_details: list[str] = []
        buck_nets: list[str] = []
        for ic in sch_unique:
            if not ic.designator:
                continue
            vref_info = identify_buck_vref(ic)
            if not vref_info:
                continue
            vref_v, ic_desc = vref_info
            for bn in sorted(des_to_nets.get(ic.designator, set())):
                if not any(k in bn.upper() for k in ("FB", "VSENSE", "VFB")):
                    continue
                try:
                    # 自动从与 FB 同电阻相连的输出电源网推断标称目标电压（如 5V / 5V_BUCK / 3V3）
                    r_on_fb = [sch_by_des[d] for d in net_to_des.get(bn, set()) if d in sch_by_des and _is_resistor_comp(sch_by_des[d])]
                    target_net = None
                    target_v = None
                    for rfb in r_on_fb:
                        for on in des_to_nets.get(rfb.designator or "", set()) - {bn}:
                            if not _is_gnd_net(on) and (tv := _infer_net_voltage_v(on)) is not None and tv >= 1.2:
                                target_net = on
                                target_v = tv
                    if target_net is None or target_v is None:
                        continue
                    sol = plan_buck_feedback(
                        project,
                        BuckFeedbackRequest(
                            fb_net=bn,
                            vout_net=target_net,
                            vref_v=vref_v,
                            target_vout_v=target_v,
                            tolerance_pct=5.0,
                        ),
                    )
                    buck_nets.extend([bn, target_net])
                    cur = sol["current"]
                    if abs(cur["error_pct"]) > 5.0:
                        buck_bad.extend([ic.designator, sol["upper_designator"], sol["lower_designator"]])
                        buck_details.append(
                            f"{ic.designator} ({ic_desc}) 在 {bn}→{target_net} 实算输出 {cur['vout_nom_v']:.3f}V "
                            f"（标称目标 {target_v:.2f}V，偏差 {cur['error_pct']:+.1f}%，下游芯片存在烧毁/欠压风险）"
                        )
                        rec = sol.get("recommended")
                        if rec:
                            r_des = rec["designator"]
                            fp_r = _fp_for(r_des)
                            cat = find_industrial_part("R", float(rec["proposed_ohm"]), fp_r)
                            if cat:
                                buck_fixes.append(
                                    SignoffFixAction(
                                        designator=r_des,
                                        updates=_build_updates(cat),
                                        rationale=(
                                            f"修正 {ic.designator} 反馈分压 {r_des} → {cat['value']} 基础库 {cat['lcsc_part']}，"
                                            f"将 {target_net} 从 {cur['vout_nom_v']:.2f}V 拉回 {rec['vout_nom_v']:.3f}V ({rec['error_pct']:+.2f}%)"
                                        ),
                                        source_rule="SIGNOFF-12",
                                    )
                                )
                    else:
                        buck_ok.append(f"{ic.designator}({target_net}={cur['vout_nom_v']:.2f}V)")
                except ValueError:
                    continue

        if buck_bad:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-12",
                    severity="CRITICAL",
                    category="开关电源环路安全",
                    title="DC-DC Buck 反馈分压比错误导致输出电压严重超标/偏移",
                    designators=sorted(set(buck_bad)),
                    nets=sorted(set(buck_nets)),
                    detail="；".join(buck_details) + "。传统 DRC 仅检连通性，完全无法核验开关电源输出电压。",
                    suggestion="按 Vout = Vref × (1 + R_top / R_bot) 原地更换标准 E24 1% 反馈电阻，将输出偏差收敛至 ±2% 内。",
                    auto_fixes=buck_fixes,
                )
            )
        elif buck_ok:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-12",
                    severity="PASS",
                    category="开关电源环路安全",
                    title="DC-DC Buck 反馈分压输出电压核算合规",
                    nets=sorted(set(buck_nets)),
                    detail=f"已完成已知开关电源芯片反馈分压公式校验：{', '.join(buck_ok)}，输出偏差均在 ±5% 安全区间内。",
                )
            )

    # =========================================================================
    # SIGNOFF-13: 工业现场总线 CAN/RS-485 120Ω 终端匹配 & 毫欧检流电阻 I²R 过热审计
    # =========================================================================
    if has_pad_topology:
        bus_term_bad: list[str] = []
        bus_term_fixes: list[SignoffFixAction] = []
        bus_term_details: list[str] = []
        bus_term_nets: list[str] = []
        bus_term_ok: list[str] = []
        net_upper_map = {n.upper(): n for n in project.nets}
        diff_pairs = [
            ("CANH", "CANL", "CAN"),
            ("CAN_H", "CAN_L", "CAN"),
            ("RS485_A", "RS485_B", "RS-485"),
            ("RS485A", "RS485B", "RS-485"),
        ]
        for p_hi, p_lo, proto in diff_pairs:
            if p_hi in net_upper_map and p_lo in net_upper_map:
                nh, nl = net_upper_map[p_hi], net_upper_map[p_lo]
                bridge_res = [
                    d
                    for d in sorted(net_to_des.get(nh, set()) & net_to_des.get(nl, set()))
                    if d in sch_by_des and _is_resistor_comp(sch_by_des[d])
                ]
                for rdes in bridge_res:
                    ohms = parse_resistance_ohms(sch_by_des[rdes].value)
                    if ohms is None:
                        continue
                    bus_term_nets.extend([nh, nl])
                    if not (100.0 <= ohms <= 150.0):
                        bus_term_bad.append(rdes)
                        bus_term_details.append(f"{proto} 总线 {nh}/{nl} 端接电阻 {rdes}={sch_by_des[rdes].value} 偏离标准 120Ω 特征阻抗")
                        fp_t = _fp_for(rdes)
                        cat_120 = find_industrial_part("R", 120.0, fp_t)
                        if cat_120:
                            bus_term_fixes.append(
                                SignoffFixAction(
                                    designator=rdes,
                                    updates=_build_updates(cat_120),
                                    rationale=f"将 {proto} 终端电阻 {rdes} ({sch_by_des[rdes].value}) 修正为标准 120Ω 基础库 {cat_120['lcsc_part']}",
                                    source_rule="SIGNOFF-13",
                                )
                            )
                    else:
                        bus_term_ok.append(f"{rdes}={sch_by_des[rdes].value}({proto})")

        if bus_term_bad:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-13",
                    severity="CRITICAL",
                    category="工业现场总线阻抗",
                    title="CAN / RS-485 差分总线 120Ω 终端电阻错配（信号反射导致通信丢帧）",
                    designators=sorted(set(bus_term_bad)),
                    nets=sorted(set(bus_term_nets)),
                    detail="；".join(bus_term_details) + "。传统 DRC 不会检查差分终端阻抗，高速总线将因驻波反射彻底失联。",
                    suggestion="原地替换为标准 120Ω ±1% 电阻（0603→C22787）。",
                    auto_fixes=bus_term_fixes,
                )
            )
        elif bus_term_ok:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-13",
                    severity="PASS",
                    category="工业现场总线阻抗",
                    title="CAN / RS-485 差分终端 120Ω 匹配合规",
                    nets=sorted(set(bus_term_nets)),
                    detail=f"已核验现场总线端接电阻 {', '.join(bus_term_ok)} 满足 100–150Ω 差分匹配要求。",
                )
            )

        # 低阻值检流电阻 I²R 小封装热烧毁预警（须改封装，不做破坏 0.00 mil 物理锁的原地静默改动）
        shunt_bad: list[str] = []
        shunt_details: list[str] = []
        shunt_nets: list[str] = []
        from eprj3_eco_pilot.power_electronics import CurrentShuntRequest, plan_current_shunt

        for rcomp in sch_unique:
            if rcomp.not_fitted or not _is_resistor_comp(rcomp) or not rcomp.designator:
                continue
            ohms = parse_resistance_ohms(rcomp.value)
            if ohms is None or not (0.001 <= ohms <= 0.5):
                continue
            rnets = des_to_nets.get(rcomp.designator, set())
            if not any(any(k in rn.upper() for k in ("SHUNT", "ISENSE", "LOAD_RET", "MOTOR", "CS_")) for rn in rnets):
                continue
            fp_s = _fp_for(rcomp.designator)
            if fp_s in ("0201", "0402", "0603"):
                try:
                    sh = plan_current_shunt(
                        project,
                        CurrentShuntRequest(designator=rcomp.designator, max_current_a=5.0, amp_gain=48.0),
                    )
                    if not sh["current"]["thermal_ok"]:
                        shunt_bad.append(rcomp.designator)
                        shunt_nets.extend(sorted(rnets))
                        rec = sh.get("recommended")
                        rec_str = f"，推荐改版升级为 {rec['proposed_value']} {rec['footprint']} ({rec['rated_power_w']:.0f}W, 温升负载率 {rec['thermal_utilization_pct']:.1f}%)" if rec else ""
                        shunt_details.append(
                            f"{rcomp.designator}({rcomp.value}, {fp_s} 额定 {sh['current']['rated_power_w']:.2f}W) "
                            f"在 5A 工业负载下功耗高达 {sh['current']['dissipated_w']:.2f}W（过载 {sh['current']['thermal_utilization_pct']:.0f}%）{rec_str}"
                        )
                except ValueError:
                    continue
        if shunt_bad:
            findings.append(
                SignoffFinding(
                    rule_id="SIGNOFF-13B",
                    severity="HIGH",
                    category="功率热可靠性",
                    title="低阻值电机/功率检流电阻封装过小存在 I²R 烧毁风险（需封装改版）",
                    designators=sorted(set(shunt_bad)),
                    nets=sorted(set(shunt_nets)),
                    detail="；".join(shunt_details) + "。因涉及 0603→2512 物理焊盘重布，本系统严守 0.00 mil 物理锁不静默改焊盘，须人工确认布局改版。",
                    suggestion="调用 plan_current_shunt 核对实际持续电流与运放增益，并在下次 PCB 改版中升级为 1206/2512 合金检流电阻。",
                )
            )

    # =========================================================================
    # SIGNOFF-10: 嘉立创 SMT 扩展库自动识别 & 基础库平替省钱引擎（耐压/精度安全护栏）
    # =========================================================================
    bom = audit_bom_and_supply_chain(project)
    cost_opts: list[CostOptimizationItem] = []
    cost_fixes: list[SignoffFixAction] = []
    unreplaceable_ext: list[str] = []

    for grp in bom.groups:
        if grp.jlcpcb_part_class != "Extended Part":
            continue
        rep_des = grp.designators[0] if grp.designators else None
        rep_comp = sch_by_des.get(rep_des) if rep_des else None
        if rep_comp is None:
            continue

        spec_text = " ".join(
            part for part in (grp.value, rep_comp.value, grp.manufacturer_part, rep_comp.manufacturer_part, rep_comp.description) if part
        )
        matched_basic: dict[str, Any] | None = None
        if _is_resistor_comp(rep_comp):
            ohms = parse_resistance_ohms(grp.value)
            if ohms is None:
                ohms = parse_resistance_ohms(rep_comp.value)
            if ohms is not None:
                orig_tol = _extract_tolerance_pct(spec_text)
                matched_basic = find_basic_part(
                    "R",
                    ohms,
                    grp.footprint_name or _fp_for(rep_des or ""),
                    max_tolerance_pct=orig_tol,
                )
        elif _is_capacitor_comp(rep_comp):
            farads = parse_capacitance_farads(grp.value)
            if farads is None:
                farads = parse_capacitance_farads(rep_comp.value)
            if farads is not None:
                orig_v = _extract_voltage_v(spec_text)
                rail_vs = [
                    v
                    for d in grp.designators
                    for n in des_to_nets.get(d, set())
                    if (v := _infer_net_voltage_v(n)) is not None and v > 0.0
                ]
                max_rail_v = max(rail_vs) if rail_vs else None
                req_v: float | None = max_rail_v * 1.5 if max_rail_v is not None else None
                if orig_v is not None:
                    if max_rail_v is not None and max_rail_v <= 5.5:
                        # 明确挂接在 <=5.5V 低压轨道时，允许 >=16V 基础库平替（留足 >=3 倍耐压裕量），仍严禁 6.3V/10V 降级
                        req_v = max(req_v or 0.0, min(orig_v, 16.0))
                    else:
                        req_v = max(req_v or 0.0, orig_v)
                matched_basic = find_basic_part(
                    "C",
                    farads,
                    grp.footprint_name or _fp_for(rep_des or ""),
                    min_voltage_v=req_v,
                )

        if matched_basic and matched_basic["lcsc_part"].upper() != (grp.lcsc_part or "").upper():
            cost_opts.append(
                CostOptimizationItem(
                    old_lcsc=grp.lcsc_part or "未绑定",
                    new_lcsc=matched_basic["lcsc_part"],
                    new_manufacturer_part=matched_basic["manufacturer_part"],
                    value=matched_basic["value"],
                    footprint=matched_basic["footprint"],
                    designators=list(grp.designators),
                    quantity=grp.quantity,
                    estimated_savings_rmb=grp.extended_fee_rmb,
                )
            )
            for des in grp.designators:
                cost_fixes.append(
                    SignoffFixAction(
                        designator=des,
                        updates=_build_updates(matched_basic),
                        rationale=(
                            f"将扩展库 {des} ({grp.lcsc_part}, {grp.value}) 原地平替为同封装基础库 "
                            f"{matched_basic['lcsc_part']} ({matched_basic['manufacturer_part']})，预计节省 ¥20 换料费"
                        ),
                        source_rule="SIGNOFF-10",
                    )
                )
        elif grp.quantity >= 10:
            unreplaceable_ext.append(f"{grp.lcsc_part}×{grp.quantity}({grp.value})")

    total_savings = round(sum(c.estimated_savings_rmb for c in cost_opts), 2)
    ext_after = max(0.0, round(bom.estimated_extended_fee_rmb - total_savings, 2))
    if cost_opts:
        findings.append(
            SignoffFinding(
                rule_id="SIGNOFF-10",
                severity="MEDIUM",
                category="嘉立创 SMT 成本",
                title=f"发现 {len(cost_opts)} 组扩展库阻容可直接替换为 Basic Part（预计节省 ¥{total_savings:.0f}）",
                designators=sorted({d for c in cost_opts for d in c.designators}),
                detail=(
                    f"以下 {len(cost_opts)} 种扩展库完全可用同封装同规格基础库平替：{', '.join(f'{c.old_lcsc}→{c.new_lcsc}({c.value})' for c in cost_opts)}，"
                    f"当前预估换料费 ¥{bom.estimated_extended_fee_rmb:.0f} -> 自愈后降至 ¥{ext_after:.0f}。"
                ),
                suggestion="一键运行自愈流水线原地替换 Supplier Part，零改走线直接省钱。",
                auto_fixes=cost_fixes,
                estimated_savings_rmb=total_savings,
            )
        )
    elif unreplaceable_ext:
        findings.append(
            SignoffFinding(
                rule_id="SIGNOFF-10",
                severity="MEDIUM",
                category="嘉立创 SMT 成本",
                title="高用量扩展库器件成本提醒",
                detail=f"存在高用量非标扩展库：{', '.join(unreplaceable_ext)}，量产前可评估替代以消减扩展换料费。",
            )
        )
    else:
        findings.append(
            SignoffFinding(
                rule_id="SIGNOFF-10",
                severity="PASS",
                category="嘉立创 SMT 成本",
                title="当前目录未找到可确认的无损平替",
                detail=(f"识别为基础库 {bom.basic_part_refs}/{bom.total_parts} 颗，"
                        f"未关联采购料号 {bom.unlinked_part_refs} 颗。未关联器件的换料成本待核实。"),
            )
        )

    # 合并去重 recommended_actions：逻辑排雷规则（01..09）优先级高于纯成本平替（10）
    merged_by_des: dict[str, SignoffFixAction] = {}
    for f in findings:
        for fix in f.auto_fixes:
            if fix.designator not in merged_by_des or f.severity == "CRITICAL":
                merged_by_des[fix.designator] = fix
    recommended_actions = [merged_by_des[d] for d in sorted(merged_by_des)]

    crit = sum(1 for f in findings if f.severity == "CRITICAL")
    high = sum(1 for f in findings if f.severity == "HIGH")
    med = sum(1 for f in findings if f.severity == "MEDIUM")
    passed = sum(1 for f in findings if f.severity == "PASS")

    penalty = crit * 20 + high * 12 + med * 5 + len(cost_opts) * 2
    health_score = max(0, min(100, 100 - penalty))

    return SignoffReport(
        project_name=project.name,
        health_score=health_score,
        critical_count=crit,
        high_count=high,
        medium_count=med,
        review_count=sum(f.severity == "REVIEW" for f in findings),
        pass_count=passed,
        findings=findings,
        cost_optimizations=cost_opts,
        total_potential_savings_rmb=total_savings,
        extended_fee_before_rmb=bom.estimated_extended_fee_rmb,
        extended_fee_after_rmb=ext_after,
        recommended_actions=recommended_actions,
    )


def render_signoff_comparison_markdown(before: SignoffReport, after: SignoffReport | None = None) -> str:
    """生成可直接嵌入审计报告与 Web Studio 的投产前排雷对比报告。"""
    lines = ["## 投产前电路逻辑排雷与嘉立创 SMT 成本体检", ""]
    if after is not None:
        saved = max(0.0, round(before.extended_fee_before_rmb - after.extended_fee_before_rmb, 2))
        lines.extend(
            [
                "| 核心指标 | 体检/改版前 | 自愈/改版后 | 变化 |",
                "| --- | --- | --- | --- |",
                f"| **投产健康分** | `{before.health_score}/100` | **`{after.health_score}/100`** | `{after.health_score - before.health_score:+d}` |",
                f"| **规则检出的严重问题 (`CRITICAL`)** | `{before.critical_count}` | **`{after.critical_count}`** | `{after.critical_count - before.critical_count:+d}` |",
                f"| **待确认 (`REVIEW`)** | `{before.review_count}` | **`{after.review_count}`** | `{after.review_count - before.review_count:+d}` |",
                f"| **SMT 扩展库换料费估算** | `¥{before.extended_fee_before_rmb:.0f}` | **`¥{after.extended_fee_before_rmb:.0f}`** | **预计节省 `¥{saved:.0f}`** |",
                "",
            ]
        )
        show_report = after
    else:
        lines.extend(
            [
                f"- **投产健康分**：`{before.health_score}/100`（致命 `{before.critical_count}` / 高风险 `{before.high_count}` / 提示 `{before.medium_count}` / 待确认 `{before.review_count}` / 通过 `{before.pass_count}`）",
                f"- **SMT 扩展费预估**：当前 `¥{before.extended_fee_before_rmb:.0f}`，采用全部候选后预计节省 **`¥{before.total_potential_savings_rmb:.0f}`**",
                "",
            ]
        )
        show_report = before

    lines.extend(["### 体检规则明细（自愈后复核状态）" if after else "### 体检规则明细", ""])
    lines.append("| 规则 | 级别 | 体检项 | 涉及位号 | 详情说明 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for f in show_report.findings:
        des = ", ".join(f.designators[:8]) + (f" 等{len(f.designators)}颗" if len(f.designators) > 8 else "")
        lines.append(f"| `{f.rule_id}` | `{f.severity}` | {f.title} | {des or '-'} | {f.detail} |")
    return "\n".join(lines)
