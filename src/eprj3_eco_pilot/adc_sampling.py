"""Full-scale settling bound for an ideal switched-capacitor ADC, SI units at the SPICE boundary."""
from __future__ import annotations

import math

from pydantic import BaseModel, ConfigDict, Field


class SamplingParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    bits: int = Field(ge=4, le=24, description="ADC 分辨率（位）")
    reference_v: float = Field(ge=0.001, le=1000, description="单极性量程上限 V，下限为 0")
    sample_pf: float = Field(ge=0.001, le=1e6, description="采样保持电容上限 pF")
    switch_ohm: float = Field(ge=0, le=1e8, description="采样开关与内部串联电阻上限 Ω")


class SamplingSettings(SamplingParameters):
    acquisition_ns: float = Field(ge=0.001, le=1e10, description="用于充电的有效采集窗口 ns，扣除额外开销")


SCOPE = (
    "理想单极性 ADC、满量程阶跃、单极点 RC，采样残差限值为半个 LSB。"
    "使用最大源阻抗，开关电阻和采样电容须填上限。未计入外部储能电容、放大器、"
    "漏电、时钟开销和 ADC 自身精度。建议仅用于试算，实际参数以器件手册为准。"
)


def sampling_bound(settings: SamplingSettings, max_v: float, high: float,
                   low: float, load: float | None) -> dict:
    """All branch resistances are at their upper limits, maximizing Thevenin impedance."""
    rth = 1 / (1 / high + 1 / low + (1 / load if load is not None else 0))
    total = rth + settings.switch_ohm
    tau_ns = total * settings.sample_pf / 1000
    minimum_ns = (settings.bits + 1) * math.log(2) * tau_ns
    error_fraction = math.exp(-settings.acquisition_ns / tau_ns)
    return {
        "source_max_ohm": rth,
        "total_max_ohm": total,
        "tau_ns": tau_ns,
        "min_acquisition_ns": minimum_ns,
        "margin_ns": settings.acquisition_ns - minimum_ns,
        "error_lsb": error_fraction * (1 << settings.bits),
        "error_v": error_fraction * settings.reference_v,
        "range_ok": max_v <= settings.reference_v + 4 * math.ulp(settings.reference_v),
        "settling_ok": settings.acquisition_ns >= minimum_ns,
    }


def transient_deck(settings: SamplingSettings, current: dict, candidate: dict | None) -> str:
    """Simulate the residual of a full-scale step. No project text enters the netlist."""
    lines = [
        "ADC settling - full scale residual, not the measured pin voltage",
        "* Error starts at Vref and decays through Rth(max) plus the sampling switch.",
        ".options method=gear reltol=1e-9 abstol=1e-18 vntol=1e-14",
    ]
    when = settings.acquisition_ns * 1e-9
    measures = []
    for key, state in (("before", current), ("after", candidate)):
        if state is None:
            continue
        resistance = state["sampling"]["total_max_ohm"]
        lines += [
            f"R{key} {key} 0 {resistance:.17g}",
            f"C{key} {key} 0 {settings.sample_pf * 1e-12:.17g} IC={settings.reference_v:.17g}",
        ]
        measures.append(f"meas tran error_{key}_v FIND v({key}) AT={when:.17g}")
    lines += [".control", "set numdgt=15",
              f"tran {when / 2048:.17g} {when * 1.01:.17g} 0 {when / 2048:.17g} uic",
              *measures, "quit", ".endc", ".end"]
    return "\n".join(lines) + "\n"
