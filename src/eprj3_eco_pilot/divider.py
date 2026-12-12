"""空载电阻分压的受限求解器。仅对明确给定的标称直流目标生效。"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from .models import ProjectModel
from .signoff import parse_resistance_ohms

_E24 = (10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30,
        33, 36, 39, 43, 47, 51, 56, 62, 68, 75, 82, 91)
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
        return math.isclose(voltage, self.target, rel_tol=0, abs_tol=self.target * self.percent / 100)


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


def divider(project: ProjectModel, goal: Goal, *, solve: bool = True) -> dict:
    """从 PCB 焊盘网络和原理图阻值推导。拒绝未知负载、并联支路和歧义供电。"""
    if not (math.isfinite(goal.vin) and 0 < goal.target < goal.vin and 0 < goal.percent < 100):
        raise ValueError("要求 0 < 目标电压 < 输入电压，允许偏差在 0% 与 100% 之间")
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
        elif re.fullmatch(r"(?:VIN|VCC|VDD)(?:_[0-9.]+V)?|\+?[0-9.]+V", far, re.I):
            role = "high"
            specified = re.search(r"([\d.]+)V$", far, re.I)
            if specified and float(specified[1]) != goal.vin:
                raise ValueError("电源网名标注与输入电压不符")
        else:
            raise ValueError(f"无法确认 {far} 是输入电源或 GND")
        parts = [c for c in project.sch_components if c.designator == d and not c.is_power_or_port]
        ohms = parse_resistance_ohms(parts[0].value) if len(parts) == 1 else None
        if role in legs or not ohms or not math.isfinite(ohms) or ohms < 0:
            raise ValueError("分压支路重复、阻值无效或位号不唯一")
        legs[role] = (parts[0], ohms, far)
    if len(legs) != 2:
        raise ValueError("仅支持上拉至输入、下拉至 GND 的独立双电阻分压")
    upper, a, source = legs["high"]
    lower, b, ground = legs["low"]
    voltage = goal.vin * (b / (a + b))
    result = dict(input_net=source, output_net=goal.tap, ground=ground,
                  upper=upper.designator, lower=lower.designator, upper_ohm=a, lower_ohm=b,
                  output_v=voltage, meets_target=goal.matches(voltage),
                  tolerance_example=tolerance_window(goal, a, b),
                  assumption="仅按理想空载标称值判定。公差为假设，未计入输入误差、负载与功率。")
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
    result["candidate"] = dict(designator=des, value=value, output_v=v,
                               tolerance_example=tolerance_window(goal, x, y))
    return result
