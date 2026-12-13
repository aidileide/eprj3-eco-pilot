"""分压网络的只读直流规划。仅导出固定拓扑的数值网表，不执行用户提供的脚本。"""
from __future__ import annotations

import math
from fractions import Fraction
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from .divider import Goal, _E24, _check_leg_records, _divider_ohms, _tolerance, divider
from .models import ProjectModel, SchComponent
from .adc_sampling import SCOPE as SAMPLING_SCOPE, SamplingParameters, SamplingSettings, sampling_bound, transient_deck


class DCRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    tap: str = Field(min_length=1, max_length=128)
    vin: float = Field(gt=0, le=1e6)
    target: float = Field(gt=0, le=1e6)
    percent: float = Field(gt=0, lt=100, description="目标允许偏差，百分数")
    load_ref: str | None = Field(None, pattern=r"^[Rr][0-9]+$", description="板上输出对地的固定负载位号")
    load_ohm: float | None = Field(None, ge=1e-6, le=1e12, description="外接固定对地电阻，与板上负载二选一")
    resistor_pct: float = Field(1, ge=0, lt=100, description="未标注公差的板上电阻所用假定公差，百分数")
    vin_pct: float = Field(0, ge=0, lt=100, description="输入电压偏差，百分数")


class ADCRequest(DCRequest, SamplingSettings):
    """在直流目标之外，同时限制 ADC 输入量程和半 LSB 采集残差。"""


class ADCClockRequest(DCRequest, SamplingParameters):
    """按手册提供的有效采样档位和转换开销复算单通道串行采样速率。"""
    adc_clock_hz: int = Field(ge=1, le=10**10, description="ADC 标称时钟频率，Hz")
    clock_tolerance_ppm: float = Field(
        0, ge=0, lt=1_000_000, description="ADC 时钟双向最大相对偏差，单位 ppm。省略按固定时钟计算")
    sample_cycles: list[Annotated[float, Field(gt=0, le=1e6)]] = Field(
        min_length=1, max_length=32, description="允许的有效采集周期数列表，最多 32 档，支持半周期")
    conversion_cycles: float = Field(gt=0, le=1e6, description="每次转换除采集外的总固定周期数")
    min_rate_sps: float = Field(gt=0, le=1e10, description="最低单通道每秒采样次数")


def plan_adc_clock(project: ProjectModel, req: ADCClockRequest) -> dict:
    """在固定采样档位内求解，不把任意整数纳秒值误报为可配置的档位。"""
    params = req.model_dump(include=set(ADCRequest.model_fields))
    # 频率越高，采集时间越短。频率越低，吞吐量越小。先用十进制输入的有理数比较速率边界。
    offset = req.adc_clock_hz * Fraction(str(req.clock_tolerance_ppm)) / 1_000_000
    slow_hz, fast_hz = req.adc_clock_hz - offset, req.adc_clock_hz + offset
    minimum_rate = Fraction(str(req.min_rate_sps))
    overhead = Fraction(str(req.conversion_cycles))
    rows = []
    selected = None
    ranking = None
    for cycles in sorted(set(req.sample_cycles)):
        sample = Fraction(str(cycles))
        window_ns = float(1_000_000_000 * sample / fast_hz)
        rate = slow_hz / (sample + overhead)
        request = ADCRequest(**params, acquisition_ns=window_ns)
        answer = _plan(project, request, allow_trial=False)
        if answer["unchecked_refs"]:
            raise ValueError("缺少逐脚网络证据，暂停选择采样档位：" + "、".join(answer["unchecked_refs"]))
        electrical = answer["decision"]
        state = answer["candidate"] or answer["current"]
        rate_ok = rate >= minimum_rate
        row = dict(sample_cycles=cycles, acquisition_ns=window_ns, rate_sps=float(rate), rate_ok=rate_ok,
                   rate_margin_sps=float(rate - minimum_rate),
                   electrical_decision=electrical, feasible=rate_ok and electrical != "no_solution",
                   error_lsb=state["sampling"]["error_lsb"], designator=state.get("designator"),
                   ohm=state.get("ohm"))
        rows.append(row)
        # 先保留现有硬件，再在同类方案中选择满足全部约束的最短窗口。
        key = (electrical != "keep", cycles)
        if row["feasible"] and (ranking is None or key < ranking):
            ranking = key
            selected = dict(**row, plan=answer)
    if selected:
        reason = "满足目标、量程、采集残差和最低速率。优先保留电阻，其次选择最快档。"
    elif not any(row["rate_ok"] for row in rows):
        reason = "所给档位均无法满足最低采样速率。"
    elif any(row["electrical_decision"] != "no_solution" for row in rows):
        reason = "电气条件达标的档位均低于最低采样速率。"
    else:
        reason = "给定档位和单阻候选范围内无电气可行解。"
    return dict(decision=selected["electrical_decision"] if selected else "no_solution",
                clock_bounds_hz=dict(min=float(slow_hz), max=float(fast_hz)),
                selected=selected, rows=rows, assumptions=req.model_dump(), reason=reason,
                scope=SAMPLING_SCOPE + "按单通道非重叠转换估算。acquisition_ns 取最快时钟的最短窗口，"
                "rate_sps 取最慢时钟的最低理论速率。未验证芯片时钟范围、抖动和实际配置。")


def _network(project: ProjectModel, req: DCRequest, goal: Goal):
    ref, load = req.load_ref, req.load_ohm
    if req.tap.casefold() == "gnd" or not req.tap.strip():
        raise ValueError("请选择非地线的输出网络")
    if ref is not None:
        if load is not None:
            raise ValueError("板载与外接负载只选一种")
        nets = [p.net_name for p in project.pad_nets if p.designator == ref]
        parts = [p for p in project.sch_components if p.designator == ref and not p.is_power_or_port]
        if len(parts) != 1 or len(nets) != 2 or set(nets) != {req.tap, 'GND'}:
            raise ValueError("指定负载必须是输出与 GND 之间唯一可识别的双焊盘电阻")
        _check_leg_records(project, req.tap, parts)
        load = _divider_ohms(ref, parts[0].value, parts[0].name)
        # 只从临时视图剔除指定支路，剩余拓扑仍需满足双电阻规则。
        project = project.model_copy(update={'pad_nets': [p for p in project.pad_nets if p.designator != ref]})
    info = divider(project, goal, solve=False)
    for value in (info['upper_ohm'], info['lower_ohm'], load):
        if value is not None and not 1e-6 <= value <= 1e12:
            raise ValueError("阻值超出直流试算范围")
    expected = {info["upper"]: info["upper_ohm"], info["lower"]: info["lower_ohm"]}
    if ref:
        if info["ground"] != "GND":
            raise ValueError("下臂与固定负载的地线名称不一致")
        expected[ref] = load
    return info, load, board_tolerances(project, expected, req.resistor_pct)


def board_tolerances(project: ProjectModel, expected: dict[str, float], default: float) -> dict[str, float]:
    """对照原理图与 PCB 阻值和公差，保留采购标注优先级。"""
    tolerances = {p.designator: _tolerance(p, None) for p in project.sch_components
                  if p.designator in expected and not p.is_power_or_port}
    for part in project.pcb_components:
        if part.designator not in expected:
            continue
        value, name = part.pcb_value, part.pcb_name
        if name == "={Value}":
            name = None
        if not value and not name:
            continue
        pcb_ohm = _divider_ohms(part.designator, value or name, name)
        if not math.isclose(pcb_ohm, expected[part.designator], rel_tol=1e-12):
            raise ValueError(f"{part.designator} 原理图与 PCB 阻值不一致，请先在嘉立创同步变更")
        spec = SchComponent(record_id=part.record_id, designator=part.designator, value=value, name=name)
        pcb_pct = _tolerance(spec, None)
        if pcb_pct is not None:
            if tolerances[part.designator] not in (None, pcb_pct):
                raise ValueError(f"{part.designator} 原理图与 PCB 公差不一致")
            tolerances[part.designator] = pcb_pct
    return {d: default if t is None else t for d, t in tolerances.items()}


def plan_dc(project: ProjectModel, req: DCRequest) -> dict:
    return _plan(project, req, allow_trial=True)


def _plan(project: ProjectModel, req: DCRequest, *, allow_trial: bool) -> dict:
    if req.load_ref:
        refs = {p.designator for p in project.pad_nets
                if p.designator and p.designator.casefold() == req.load_ref.casefold()}
        if len(refs) != 1:
            raise ValueError("固定负载位号不存在或大小写冲突，请核对 PCB")
        req = req.model_copy(update={"load_ref": next(iter(refs))})
    goal = Goal(req.vin, req.tap, req.target, req.percent)
    info, load, tolerances = _network(project, req, goal)
    a, b = info['upper_ohm'], info['lower_ohm']
    up, down = info['upper'], info['lower']
    locked = {c.designator for c in project.sch_components if c.lcsc_part or c.manufacturer_part}
    tx, ty = tolerances[up] / 100, tolerances[down] / 100
    tz = tolerances[req.load_ref] / 100 if req.load_ref else 0
    dv = req.vin_pct / 100

    def evaluate(x, y):
        # 单调电阻网络的最小值对应低输入、高上臂、低下臂、低板载负载。
        corners = {}
        for key, sign in [('nom', 0), ('lo', -1), ('hi', 1)]:
            v = req.vin * (1 + sign * dv)
            r1, r2 = x * (1 - sign * tx), y * (1 + sign * ty)
            z = load * (1 + sign * tz) if req.load_ref else load
            equivalent = r2 if z is None else 1 / (1 / r2 + 1 / z)
            corners[key] = (v, r1, r2, z, v * equivalent / (r1 + equivalent))
        nominal, low, high = (corners[k][-1] for k in ('nom', 'lo', 'hi'))
        state = dict(output_v=nominal, min_v=low, max_v=high, nominal_ok=goal.matches(nominal),
                     worst_ok=goal.matches(low) and goal.matches(high), corners=corners)
        if isinstance(req, ADCRequest):
            # 最高输出电压和最高源阻抗不在同一组公差极值上。
            state["sampling"] = sampling_bound(
                req, high, x * (1 + tx), y * (1 + ty), load * (1 + tz) if load is not None else None,
            )
        return state

    def qualifies(state):
        if "sampling" not in state:
            return state["worst_ok"]
        adc = state["sampling"]
        return state["worst_ok"] and adc["range_ok"] and adc["settling_ok"]

    checked_pins = {part.designator for part in project.sch_components
                    if part.designator in tolerances and len(part.pin_labels) == 2
                    and {p.pad_num: p.net_name for p in project.pad_nets if p.designator == part.designator}
                    == part.pin_labels}
    # 只收集直流与量程都达标的状态。不会用延长采集时间掩盖直流问题。
    def required_window(state):
        if state["worst_ok"] and "sampling" in state and state["sampling"]["range_ok"]:
            return state["sampling"]["min_acquisition_ns"]
        return math.inf

    current = evaluate(a, b)
    earliest = required_window(current)
    options = []
    checked = 0
    dc_feasible = 0
    if not qualifies(current):
        for power in range(6):
            for base in _E24:
                r = base * 10**power
                for ref, x, y in [(up, r, b), (down, a, r)]:
                    if ref in locked or (x, y) == (a, b):
                        continue
                    checked += 1
                    alt = evaluate(x, y)
                    if alt['worst_ok']:
                        dc_feasible += 1
                        earliest = min(earliest, required_window(alt))
                    if qualifies(alt):
                        worst = max(abs(alt[k] - goal.target) for k in ('min_v', 'max_v'))
                        options.append(((worst, -(x + y), ref, r), dict(alt, designator=ref, ohm=r)))
    options.sort(key=lambda item: item[0])
    choice = options[0][1] if options else None
    decision = 'keep' if qualifies(current) else 'propose' if choice else 'no_solution'
    # 使用固定节点名，拒绝将工程字符串带入 SPICE 控制语言。
    lines = ['EPRJ3 divider DC corners']
    nodes = []
    for prefix, state in [('before', current), ('after', choice)]:
        if not state:
            continue
        for key, (v, x, y, z, _) in state.pop('corners').items():
            n = f'{prefix}_{key}'
            nodes.append(n)
            lines += [f'V{n} in_{n} 0 DC {v:.17g}', f'Ra{n} in_{n} {n} {x:.17g}', f'Rb{n} {n} 0 {y:.17g}']
            if z is not None:
                lines.append(f'Rz{n} {n} 0 {z:.17g}')
    lines += ['.control', 'set numdgt=15', 'op', *[f'print v({n})' for n in nodes], 'quit', '.endc', '.end']
    result = dict(decision=decision, upper=up, lower=down, upper_ohm=a, lower_ohm=b,
                load_ohm=load, assumptions=req.model_dump(), tolerance_pct=tolerances, current=current, candidate=choice,
                checked=checked, feasible=len(options), locked=sorted(locked.intersection((up, down))),
                spice='\n'.join(lines) + '\n', simulated=False,
                unchecked_refs=sorted(set(tolerances) - checked_pins),
                scope='只读直流等效模型。外接负载视为精确电阻，未计入瞬态、温漂和功耗。')
    if isinstance(req, ADCRequest):
        result.update(
            dc_feasible=dc_feasible,
            transient_spice=transient_deck(req, current, choice),
            scope=SAMPLING_SCOPE,
        )
        if allow_trial and decision == "no_solution" and req.acquisition_ns < earliest <= 1e10:
            # 以整纳秒向上取整并真正重算。原请求的无解状态、网表及约束保持不变。
            trial_ns = math.ceil(earliest)
            trial = _plan(project, req.model_copy(update={"acquisition_ns": trial_ns}), allow_trial=False)
            if trial["decision"] != "no_solution":
                state = trial["candidate"] or trial["current"]
                result["timing_trial"] = dict(
                    acquisition_ns=trial_ns, decision=trial["decision"],
                    designator=state.get("designator"), ohm=state.get("ohm"),
                    error_lsb=state["sampling"]["error_lsb"],
                    note="仅试算。须另行确认 ADC 支持的采样周期与吞吐量。原条件仍无解。",
                )
    return result
