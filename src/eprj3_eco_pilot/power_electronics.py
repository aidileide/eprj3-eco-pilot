"""开关电源反馈、高边/低边检流热功耗与 IPC-2152 载流物理求解引擎。

面向工业级多电源轨与混合信号 `.eprj3` 工程，全部计算基于实测拓扑（`pad_nets` + `sch_components`）
与标准电力电子/热物理公式，只读返回定量边界与 E24/E96 单器件改版建议，绝不盲改。
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from eprj3_eco_pilot.models import ProjectModel, SchComponent
from eprj3_eco_pilot.signoff import (
    _infer_net_voltage_v,
    _is_gnd_net,
    _is_resistor_comp,
    find_basic_part,
    normalize_footprint,
    parse_resistance_ohms,
)

# 常见 DC-DC 降压芯片手册基准电压 Vref (V)
KNOWN_BUCK_VREF_V: tuple[tuple[str, float, str], ...] = (
    ("TPS54331", 0.800, "TI TPS54331 (28V/3A, Vref=0.800V)"),
    ("TPS54202", 0.596, "TI TPS54202 (28V/2A, Vref=0.596V)"),
    ("TPS54302", 0.596, "TI TPS54302 (28V/3A, Vref=0.596V)"),
    ("TPS5430", 1.221, "TI TPS5430 (36V/3A, Vref=1.221V)"),
    ("TPS563201", 0.768, "TI TPS563201 (17V/3A, Vref=0.768V)"),
    ("MP1584", 0.800, "MPS MP1584 (28V/3A, Vref=0.800V)"),
    ("MP2315", 0.800, "MPS MP2315 (24V/3A, Vref=0.800V)"),
    ("MP2307", 0.925, "MPS MP2307 (23V/3A, Vref=0.925V)"),
    ("SY8303", 0.600, "Silergy SY8303 (40V/3A, Vref=0.600V)"),
    ("SY8205", 0.600, "Silergy SY8205 (30V/5A, Vref=0.600V)"),
    ("RY9120", 0.600, "Rychip RY9120 (28V/2A, Vref=0.600V)"),
    ("LM2596", 1.230, "TI LM2596 (40V/3A, Vref=1.230V)"),
    ("XL4015", 1.250, "XLSEMI XL4015 (36V/5A, Vref=1.250V)"),
)

# 标准贴片电阻封装额定功率 (W, 70°C 工业基准)
FOOTPRINT_POWER_W: dict[str, float] = {
    "0201": 0.05,
    "0402": 0.0625,
    "0603": 0.10,
    "0805": 0.125,
    "1206": 0.25,
    "1210": 0.50,
    "2010": 0.75,
    "2512": 2.00,
}

_E24_MANTISSA: tuple[float, ...] = (
    1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0,
    3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1,
)

_STD_SHUNT_OHMS: tuple[float, ...] = (
    0.002, 0.005, 0.010, 0.015, 0.020, 0.025, 0.033, 0.050, 0.100,
)


def _e24_series(min_ohm: float = 100.0, max_ohm: float = 1_000_000.0) -> list[float]:
    vals: list[float] = []
    decade = 1.0
    while decade <= max_ohm:
        for m in _E24_MANTISSA:
            v = round(m * decade, 6)
            if min_ohm <= v <= max_ohm:
                vals.append(v)
        decade *= 10.0
    return vals


def identify_buck_vref(comp: SchComponent) -> tuple[float, str] | None:
    """根据元件型号/值/描述匹配已知 DC-DC 降压芯片基准电压。"""
    hay = f"{comp.value or ''} {comp.manufacturer_part or ''} {comp.name or ''} {comp.description or ''}".upper()
    for token, vref, desc in KNOWN_BUCK_VREF_V:
        if token in hay:
            return vref, desc
    return None


def ipc2152_min_trace_width_mil(
    current_a: float,
    *,
    temp_rise_c: float = 20.0,
    copper_oz: float = 1.0,
    internal: bool = False,
) -> dict[str, float]:
    """按 IPC-2221/2152 热载流公式计算最小安全铜皮线宽（mil 与 mm）。"""
    if current_a <= 0 or temp_rise_c <= 0 or copper_oz <= 0:
        raise ValueError("电流、温升与铜厚必须为正数")
    k = 0.024 if internal else 0.048
    area_sq_mil = (current_a / (k * (temp_rise_c ** 0.44))) ** (1.0 / 0.725)
    thickness_mil = 1.378 * copper_oz
    width_mil = area_sq_mil / thickness_mil
    return {
        "current_a": round(current_a, 3),
        "temp_rise_c": round(temp_rise_c, 2),
        "copper_oz": round(copper_oz, 2),
        "layer_kind": 0.0 if not internal else 1.0,
        "min_width_mil": round(width_mil, 2),
        "min_width_mm": round(width_mil * 0.0254, 3),
    }


class BuckFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    fb_net: str = Field(min_length=1, max_length=128, description="Buck 反馈引脚网络名，如 BUCK_FB / VSENSE")
    vout_net: str | None = Field(default=None, max_length=128, description="可选目标输出电源网络名，如 5V；省略时自动从拓扑识别")
    vref_v: float = Field(gt=0.1, le=5.0, description="开关稳压器反馈基准电压 Vref (V)，如 TPS54331 为 0.8")
    target_vout_v: float = Field(gt=0.2, le=100.0, description="期望输出电压 (V)，如 5.0")
    tolerance_pct: float = Field(default=3.0, gt=0.1, lt=50.0, description="输出电压允许总误差 (%)，默认 ±3%")
    resistor_pct: float = Field(default=1.0, ge=0.0, lt=20.0, description="电阻公差 (%)，默认 1%")
    vref_pct: float = Field(default=1.5, ge=0.0, lt=10.0, description="芯片基准电压公差 (%)，默认 1.5%")
    max_bleed_ma: float = Field(default=2.0, gt=0.01, le=50.0, description="反馈分压最大静态耗流 (mA)")


def _extract_buck_divider_legs(
    project: ProjectModel,
    fb_net: str,
    vout_net: str | None = None,
) -> tuple[SchComponent, SchComponent, str, str]:
    sch_by_des = {
        c.designator: c
        for c in project.sch_components
        if not c.is_power_or_port and c.designator
    }
    des_to_nets: dict[str, set[str]] = defaultdict(set)
    net_to_des: dict[str, set[str]] = defaultdict(set)
    for pn in project.pad_nets:
        if pn.net_name and pn.designator:
            des_to_nets[pn.designator].add(pn.net_name)
            net_to_des[pn.net_name].add(pn.designator)

    fb_res = [
        sch_by_des[d]
        for d in sorted(net_to_des.get(fb_net, set()))
        if d in sch_by_des and _is_resistor_comp(sch_by_des[d])
    ]
    if len(fb_res) < 2:
        raise ValueError(f"反馈网络 {fb_net} 上未找到完整上下臂电阻（仅发现 {len(fb_res)} 颗）")

    lower_cands: list[tuple[SchComponent, str]] = []
    upper_cands: list[tuple[SchComponent, str]] = []
    for r in fb_res:
        others = [n for n in sorted(des_to_nets.get(r.designator or "", set())) if n != fb_net]
        if len(others) != 1:
            continue
        other = others[0]
        if _is_gnd_net(other):
            lower_cands.append((r, other))
        elif vout_net is None or other.casefold() == vout_net.casefold():
            upper_cands.append((r, other))

    if len(lower_cands) != 1 or len(upper_cands) != 1:
        raise ValueError(
            f"反馈网络 {fb_net} 上下臂拓扑不唯一（上臂候选 {len(upper_cands)}，下臂候选 {len(lower_cands)}）"
        )
    r_top, actual_vout_net = upper_cands[0]
    r_bot, gnd_net = lower_cands[0]
    return r_top, r_bot, actual_vout_net, gnd_net


def plan_buck_feedback(project: ProjectModel, req: BuckFeedbackRequest) -> dict[str, Any]:
    """对 DC-DC 降压芯片反馈分压进行最坏公差核算并穷举单阻 E24 修正方案。"""
    r_top, r_bot, vout_net, gnd_net = _extract_buck_divider_legs(project, req.fb_net, req.vout_net)
    rt_ohm = parse_resistance_ohms(r_top.value)
    rb_ohm = parse_resistance_ohms(r_bot.value)
    if rt_ohm is None or rb_ohm is None or rt_ohm <= 0 or rb_ohm <= 0:
        raise ValueError(f"反馈电阻 {r_top.designator}/{r_bot.designator} 阻值无法解析")

    pcb_fp = {c.designator: (c.footprint or "") for c in project.pcb_components if c.designator}

    def _fp(comp: SchComponent) -> str:
        return normalize_footprint(comp.footprint_name or pcb_fp.get(comp.designator or ""))

    tr = req.resistor_pct / 100.0
    tv = req.vref_pct / 100.0
    lo_bound = req.target_vout_v * (1.0 - req.tolerance_pct / 100.0)
    hi_bound = req.target_vout_v * (1.0 + req.tolerance_pct / 100.0)

    def _eval(r1: float, r2: float) -> dict[str, Any]:
        nom = req.vref_v * (1.0 + r1 / r2)
        vmin = req.vref_v * (1.0 - tv) * (1.0 + (r1 * (1.0 - tr)) / (r2 * (1.0 + tr)))
        vmax = req.vref_v * (1.0 + tv) * (1.0 + (r1 * (1.0 + tr)) / (r2 * (1.0 - tr)))
        err_pct = (nom - req.target_vout_v) / req.target_vout_v * 100.0
        bleed_ma = nom / (r1 + r2) * 1000.0
        ok = (lo_bound <= vmin) and (vmax <= hi_bound) and (bleed_ma <= req.max_bleed_ma)
        return {
            "r_top_ohm": round(r1, 3),
            "r_bot_ohm": round(r2, 3),
            "vout_nom_v": round(nom, 4),
            "vout_min_v": round(vmin, 4),
            "vout_max_v": round(vmax, 4),
            "error_pct": round(err_pct, 3),
            "bleed_ma": round(bleed_ma, 4),
            "within_spec": ok,
        }

    current = _eval(rt_ohm, rb_ohm)
    candidates: list[dict[str, Any]] = []
    series = _e24_series(1000.0, 510_000.0)

    for cand in series:
        # 方案 A: 仅改上臂 R_top
        ev_top = _eval(cand, rb_ohm)
        if ev_top["within_spec"]:
            basic = find_basic_part("R", cand, _fp(r_top))
            candidates.append({
                "designator": r_top.designator,
                "leg": "upper",
                "current_ohm": rt_ohm,
                "proposed_ohm": cand,
                "basic_lcsc": basic["lcsc_part"] if basic else None,
                **ev_top,
            })
        # 方案 B: 仅改下臂 R_bot
        ev_bot = _eval(rt_ohm, cand)
        if ev_bot["within_spec"]:
            basic = find_basic_part("R", cand, _fp(r_bot))
            candidates.append({
                "designator": r_bot.designator,
                "leg": "lower",
                "current_ohm": rb_ohm,
                "proposed_ohm": cand,
                "basic_lcsc": basic["lcsc_part"] if basic else None,
                **ev_bot,
            })

    # 优先基础库有货，再按标称误差最小排序
    candidates.sort(key=lambda x: (0 if x["basic_lcsc"] else 1, abs(x["error_pct"]), x["bleed_ma"]))

    if current["within_spec"]:
        decision = "keep"
        recommended = None
        summary = f"当前反馈分压 {r_top.designator}={r_top.value}/{r_bot.designator}={r_bot.value} 输出 {current['vout_nom_v']:.3f}V（最坏 {current['vout_min_v']:.3f}~{current['vout_max_v']:.3f}V），满足目标 {req.target_vout_v:.2f}V±{req.tolerance_pct:g}%。"
    elif candidates:
        decision = "change_one"
        recommended = candidates[0]
        summary = (
            f"当前输出 {current['vout_nom_v']:.3f}V 严重偏离目标 {req.target_vout_v:.2f}V（误差 {current['error_pct']:+.2f}%）；"
            f"穷举 {len(series)*2} 种单阻 E24 方案发现 {len(candidates)} 种可行，推荐仅改 {recommended['designator']} → {recommended['proposed_ohm']:g}Ω"
            f"（输出 {recommended['vout_nom_v']:.3f}V，误差 {recommended['error_pct']:+.2f}%）。"
        )
    else:
        decision = "no_solution"
        recommended = None
        summary = (
            f"在单阻 E24 范围与 ±{req.tolerance_pct:g}% 严苛最坏公差下无可行解"
            f"（当前输出 {current['vout_nom_v']:.3f}V），需放宽公差、改用 E96 或同时调整上下臂。"
        )

    return {
        "decision": decision,
        "fb_net": req.fb_net,
        "vout_net": vout_net,
        "gnd_net": gnd_net,
        "upper_designator": r_top.designator,
        "lower_designator": r_bot.designator,
        "vref_v": req.vref_v,
        "target_vout_v": req.target_vout_v,
        "bounds_v": {"min": round(lo_bound, 4), "max": round(hi_bound, 4)},
        "current": current,
        "evaluated_count": len(series) * 2,
        "feasible_count": len(candidates),
        "recommended": recommended,
        "top_candidates": candidates[:5],
        "summary": summary,
    }


class CurrentShuntRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    designator: str = Field(min_length=1, max_length=32, description="检流电阻位号，如 R9")
    max_current_a: float = Field(gt=0.05, le=200.0, description="最大持续负载电流 (A)，如 5.0")
    amp_gain: float = Field(default=50.0, gt=0.1, le=1000.0, description="检流放大器电压增益 (V/V)，如 LM358 48× 或 INA199 50×")
    adc_vref_v: float = Field(default=3.3, gt=0.5, le=10.0, description="后端 ADC 满量程参考电压 (V)")
    max_power_derating: float = Field(default=0.70, gt=0.1, le=1.0, description="工业降额系数上限，默认 0.70（留 30% 热裕量）")


def plan_current_shunt(project: ProjectModel, req: CurrentShuntRequest) -> dict[str, Any]:
    """核对检流电阻 I²R 热功耗降额与后端放大器 ADC 饱和边界，返回封装与阻值升级建议。"""
    comp = next(
        (c for c in project.sch_components if not c.is_power_or_port and (c.designator or "").upper() == req.designator.upper()),
        None,
    )
    if comp is None:
        raise ValueError(f"工程中未找到检流电阻位号 {req.designator}")
    ohms = parse_resistance_ohms(comp.value)
    if ohms is None or ohms <= 0:
        raise ValueError(f"{req.designator} 阻值 {comp.value!r} 无法解析")

    pcb_fp = {c.designator: (c.footprint or "") for c in project.pcb_components if c.designator}
    fp = normalize_footprint(comp.footprint_name or pcb_fp.get(comp.designator or "")) or "0603"
    rated_w = FOOTPRINT_POWER_W.get(fp, 0.125)

    p_diss = (req.max_current_a ** 2) * ohms
    util = p_diss / rated_w if rated_w > 0 else 999.0
    v_sense = req.max_current_a * ohms
    v_adc = v_sense * req.amp_gain
    thermal_ok = util <= req.max_power_derating
    adc_ok = v_adc <= req.adc_vref_v * 0.92

    # 扫描标准毫欧阻值 × 功率封装
    options: list[dict[str, Any]] = []
    for cand_r in _STD_SHUNT_OHMS:
        cand_p = (req.max_current_a ** 2) * cand_r
        cand_vs = req.max_current_a * cand_r
        cand_va = cand_vs * req.amp_gain
        if cand_va > req.adc_vref_v * 0.92 or cand_va < req.adc_vref_v * 0.25:
            continue
        for cand_fp in ("0805", "1206", "1210", "2010", "2512"):
            pw = FOOTPRINT_POWER_W[cand_fp]
            cu = cand_p / pw
            if cu <= req.max_power_derating:
                options.append({
                    "proposed_ohm": cand_r,
                    "proposed_value": f"{int(round(cand_r * 1000))}mΩ",
                    "footprint": cand_fp,
                    "rated_power_w": pw,
                    "dissipated_w": round(cand_p, 4),
                    "thermal_utilization_pct": round(cu * 100.0, 1),
                    "v_sense_mv": round(cand_vs * 1000.0, 2),
                    "v_adc_v": round(cand_va, 3),
                    "adc_headroom_v": round(req.adc_vref_v - cand_va, 3),
                })
                break

    # 优选贴近 75% ADC 满量程且发热最低的方案
    options.sort(key=lambda o: (abs(o["v_adc_v"] - req.adc_vref_v * 0.75), o["dissipated_w"]))
    recommended = options[0] if options else None
    issues: list[str] = []
    if not thermal_ok:
        issues.append(f"THERMAL_BURNOUT ({p_diss:.2f}W vs {fp} 额定 {rated_w:.2f}W, 负载率 {util*100:.0f}%)")
    if not adc_ok:
        issues.append(f"ADC_SATURATION (放大输出 {v_adc:.2f}V > {req.adc_vref_v*0.92:.2f}V 线性上限)")

    decision = "keep" if (thermal_ok and adc_ok) else ("upgrade_shunt" if recommended else "redesign_gain")
    return {
        "decision": decision,
        "designator": comp.designator,
        "current": {
            "value": comp.value,
            "ohm": ohms,
            "footprint": fp,
            "rated_power_w": rated_w,
            "dissipated_w": round(p_diss, 4),
            "thermal_utilization_pct": round(util * 100.0, 1),
            "v_sense_mv": round(v_sense * 1000.0, 2),
            "v_adc_v": round(v_adc, 3),
            "thermal_ok": thermal_ok,
            "adc_ok": adc_ok,
        },
        "issues": issues,
        "recommended": recommended,
        "alternatives": options[:5],
        "ipc2152_load_trace": ipc2152_min_trace_width_mil(req.max_current_a, temp_rise_c=20.0, copper_oz=1.0),
    }
