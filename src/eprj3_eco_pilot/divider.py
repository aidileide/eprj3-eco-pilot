"""空载电阻分压的受限求解器。仅对明确给定的标称直流目标生效。"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from .models import ProjectModel
from .signoff import parse_resistance_ohms

_E24 = (10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30,
        33, 36, 39, 43, 47, 51, 56, 62, 68, 75, 82, 91)
SUPPLY_NET = re.compile(r"(?:VIN|VCC|VDD)(?:_[0-9]+(?:\.[0-9]+)?V)?|\+?[0-9]+(?:\.[0-9]+)?V", re.I)
_GOAL = re.compile(
    r"输入\s*(\d+(?:\.\d+)?)\s*V\s*[,，]\s*输出\s*([A-Za-z_][\w.+-]*?)\s*"
    r"空载(?:需要|目标|为)\s*(\d+(?:\.\d+)?)\s*V\s*±\s*(\d+(?:\.\d+)?)\s*%"
    r"\s*[,，]\s*只允许修改一个电阻[。.]?", re.I | re.ASCII,
)


@dataclass(frozen=True)
class Goal:
    vin: float
    tap: str
    target: float
    percent: float

    def matches(self, voltage: float) -> bool:
        # 包含上下界，容许并联等效和除法产生的末位舍入。
        limit = self.target * (self.percent / 100)
        return math.isfinite(voltage) and abs(voltage - self.target) <= limit + 4 * math.ulp(self.target)


def parse_goal(text: str) -> Goal | None:
    m = _GOAL.fullmatch(text.strip())
    return Goal(float(m[1]), m[2], float(m[3]), float(m[4])) if m else None


def looks_like_divider_goal(text: str) -> bool:
    """识别需要分压复算的意图，不能据此推断缺失的约束或执行改版。"""
    compact = "".join(text.split())
    if "输出" not in compact and "分压" not in compact:
        return False
    single_resistor = re.search(r"只允许修改(?:一|1)(?:个|颗)电阻", compact)
    voltage = r"\d+(?:\.\d+)?(?:m?v|伏)"
    # 区分“5V 输出端的限流电阻”与“输出 OUT 需要 1.67V”。
    target = re.search(r"输出[^，。；,;]*(?:目标|需要|调整到|调到|改为|为)" + voltage, compact, re.I)
    context = any(word in compact for word in ("分压", "空载", "带载", "负载"))
    return bool(single_resistor or (re.search(voltage, compact, re.I) and (
        context or (target and ("输入" in compact or "电阻" in compact))
    )))


def tolerance_window(goal: Goal, upper: float, lower: float,
                     upper_pct: float = 1, lower_pct: float = 1) -> dict:
    """仅考虑两个电阻各自独立的误差，输入和负载保持理想。"""
    if not all(0 <= t < 100 for t in (upper_pct, lower_pct)):
        raise ValueError("器件公差必须在 0%（含）至 100%（不含）之间")
    def voltage(a: float, b: float) -> float:
        return goal.vin * (b / (a + b))

    x, y = upper_pct / 100, lower_pct / 100
    low = voltage(upper * (1 + x), lower * (1 - y))
    high = voltage(upper * (1 - x), lower * (1 + y))
    return dict(upper_pct=upper_pct, lower_pct=lower_pct, min_v=low, max_v=high,
                meets_target=goal.matches(low) and goal.matches(high))


# 通用签核解析器会从描述中提取首个阻值。自动改版需要整个字段含义唯一。
_RESISTOR_SPEC = re.compile(
    r"(?P<nominal>(?:[Rr][0-9]+|[0-9]+[RrKkmM][0-9]+)Ω?"
    r"|[0-9]+(?:\.[0-9]+)?(?:\s*(?:m[ΩRr]|[KkM]Ω?|[ΩRr]))?)"
    r"(?:\s+(?:±?[0-9]+(?:\.[0-9]+)?%|[0-9]+(?:\.[0-9]+)?(?:[Vv]|m?[Ww]|ppm)|[0-9]+/[0-9]+[Ww]"
    r"|01005|0201|0402|0603|0805|1206|1210|1812|2010|2512))*"
)
_NOT_FITTED = re.compile(
    r"(?<![A-Za-z])(?:DNP|DNI|DNF|NC|N/C|not\s+(?:fitted|populated|installed)|do\s+not\s+populate)(?![A-Za-z])"
    r"|不装|不贴|不焊|未装|未贴|未焊|空焊", re.I,
)


def _match_spec(text: str):
    text = text.replace("Ω", "Ω").replace("％", "%").replace("±", " ±")
    text = re.sub(r"\s*(?:Ω|(?i:ohms?))", "Ω", text)
    return _RESISTOR_SPEC.fullmatch(text.strip())


def _check_leg_records(project, tap, parts):
    """补查独立属性和显式网络冲突。不能替代 EDA 双向网表校验。"""
    for part in parts:
        pads = [p for p in project.pad_nets if p.designator == part.designator]
        if all(hasattr(p, "component_id") for p in pads):
            if (any(not p.component_id or not p.pad_num or not p.pad_elem_id for p in pads)
                    or len({p.component_id for p in pads}) != 1
                    or len({p.pad_num for p in pads}) != 2
                    or len({p.pad_elem_id for p in pads}) != 2):
                raise ValueError(f"{part.designator} 焊盘记录冲突，无法确认两端连接")
        if getattr(part, 'not_fitted', False):
            raise ValueError(f"{part.designator} 存在未装配标记")
        if not getattr(project, 'sch_files', None):
            continue
        if tap not in project.schematic_nets or tap in project.conflicting_nets:
            raise ValueError(f"原理图未找到明确的 {tap} 输出标签或存在共端点冲突")
        pcb = [c for c in project.pcb_components if c.designator == part.designator]
        if len(pcb) != 1 or pcb[0].record_id != pads[0].component_id:
            raise ValueError(f"{part.designator} PCB 位号或焊盘归属不明确")
        if part.pin_labels and any(
            p.pad_num in part.pin_labels and part.pin_labels[p.pad_num] != p.net_name for p in pads
        ):
            raise ValueError(f"{part.designator} 引脚网名与 PCB 焊盘网络不一致，请复核原理图")
        if part.unique_id and pcb[0].unique_id and pcb[0].unique_id != part.unique_id:
            raise ValueError(f"{part.designator} 原理图与 PCB 的 Unique ID 不一致")


def _with_ratings(part, value):
    """改阻值时保留原规格。两处标注不一致时交给人工核对。"""
    suffixes = set()
    for text in (part.value, getattr(part, "name", None)):
        if not text:
            continue
        match = _match_spec(text)
        if match:
            suffix = match.string[match.end("nominal"):].strip()
            if suffix:
                suffixes.add(suffix)
    if len(suffixes) > 1:
        raise ValueError(f"{part.designator} 的额定参数标注不一致，请人工核对")
    return value + (" " + suffixes.pop() if suffixes else "")


def _tolerance(part, fallback):
    suffix = _with_ratings(part, "")
    values = re.findall(r"(\d+(?:\.\d+)?)%", suffix)
    if len(values) > 1 or (values and not 0 <= float(values[0]) < 100):
        raise ValueError(f"{part.designator} 公差不明确")
    return float(values[0]) if values else fallback


def _divider_ohms(designator: str, value: str | None, name: str | None) -> float:
    def nominal(text: str) -> float | None:
        match = _match_spec(text)
        return parse_resistance_ohms(match["nominal"]) if match else None

    if len(value or "") > 128 or len(name or "") > 128:
        raise ValueError(f"{designator} 规格过长，请人工核对")
    label = (name or "").strip()
    ohms = nominal(value or "")
    if not ohms or not math.isfinite(ohms) or _NOT_FITTED.search(label):
        raise ValueError(f"{designator} 阻值无效、含义不明或标注不装，请核实分压支路")
    # Name 也可能是 RES 等通用名称。若它表达阻值，则必须与 Value 一致。
    if label and label != value:
        named = nominal(label)
        if named is None and not re.search(r"[0-9]", label):
            return ohms
        if named is None or not math.isclose(named, ohms, rel_tol=1e-12):
            raise ValueError(f"{designator} 的 Name 与 Value 阻值冲突或不明确，请人工核实")
    return ohms


def divider(project: ProjectModel, goal: Goal, *, solve: bool = True) -> dict:
    """从 PCB 焊盘网络和原理图阻值推导。拒绝未知负载、并联支路和歧义供电。"""
    if not (math.isfinite(goal.vin) and 0 < goal.target < goal.vin and 0 < goal.percent < 100):
        raise ValueError("要求 0 < 目标电压 < 输入电压，允许偏差在 0% 与 100% 之间")
    if goal.tap.upper() == 'GND' or not goal.tap.strip():
        raise ValueError("接地网络不能作为分压输出")
    pads: dict[str, list[str]] = {}
    for p in project.pad_nets:
        if p.designator:
            pads.setdefault(p.designator, []).append(p.net_name or "")
    connected = {d for d, nets in pads.items() if goal.tap in nets}
    if not connected or any(p.net_name == goal.tap and not p.designator for p in project.pad_nets):
        raise ValueError("找不到输出网络或存在未关联位号的焊盘")
    legs = {}
    for d in sorted(connected):
        if re.fullmatch(r"(?:J|TP|CN)\d+", d, re.I):
            continue
        nets = pads[d]
        if not re.fullmatch(r"R\d+", d, re.I) or len(nets) != 2 or len(set(nets)) != 2:
            raise ValueError(f"{d} 可能引入负载，无法按空载双电阻分压计算")
        far = next(n for n in nets if n != goal.tap)
        if far.upper() == "GND":
            role = "low"
        elif SUPPLY_NET.fullmatch(far):
            role = "high"
            specified = re.search(r"([\d.]+)V$", far, re.I)
            if specified and float(specified[1]) != goal.vin:
                raise ValueError("电源网名标注与输入电压不符")
        else:
            raise ValueError(f"无法确认 {far} 是输入电源或 GND")
        parts = [c for c in project.sch_components if c.designator == d and not c.is_power_or_port]
        if role in legs or len(parts) != 1:
            raise ValueError(f"{d} 分压支路重复或位号不唯一")
        ohms = _divider_ohms(d, parts[0].value, getattr(parts[0], "name", None))
        legs[role] = (parts[0], ohms, far)
    if len(legs) != 2:
        raise ValueError("仅支持上拉至输入、下拉至 GND 的独立双电阻分压")
    upper, a, source = legs["high"]
    lower, b, ground = legs["low"]
    _check_leg_records(project, goal.tap, (upper, lower))
    ta, tb = _tolerance(upper, 1), _tolerance(lower, 1)
    voltage = goal.vin * (b / (a + b))
    result = dict(input_net=source, output_net=goal.tap, ground=ground,
                  upper=upper.designator, lower=lower.designator, upper_ohm=a, lower_ohm=b,
                  output_v=voltage, meets_target=goal.matches(voltage),
                  tolerance_example=tolerance_window(goal, a, b, ta, tb),
                  assumption="仅按理想空载标称值判定。公差取元件标注，缺失按 ±1% 假设，未计入输入误差、负载与功率。")
    if not solve or result["meets_target"]:
        return result
    candidates = []
    for power in range(6):
        for base in _E24:
            r = base * 10**power
            for part, x, y in ((upper, r, b), (lower, a, r)):
                v = goal.vin * y / (x + y)
                if goal.matches(v) and not (part.lcsc_part or part.manufacturer_part):
                    candidates.append((abs(v - goal.target), -(x + y), part.designator, r, v))
    if not candidates:
        raise ValueError("无可用的单阻 E24 解，或器件已有采购料号，需人工核对")
    _, _, des, resistance, v = min(candidates)
    value = f"{resistance / 1000:g}k" if resistance >= 1000 else f"{resistance}R"
    x, y = (resistance, b) if des == upper.designator else (a, resistance)
    value = _with_ratings(upper if des == upper.designator else lower, value)
    result["candidate"] = dict(designator=des, value=value, output_v=v,
                               tolerance_example=tolerance_window(goal, x, y, ta, tb))
    return result
