"""从 PAD_NET 找出可供设计者复核的对地分压支路，不猜测输入电压或负载身份。"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from .divider import SUPPLY_NET, _check_leg_records, _divider_ohms
from .divider_dc import board_tolerances
from .models import ProjectModel


def discover_dividers(project: ProjectModel) -> dict:
    """只索引一次焊盘，先找两至三颗电阻共点且至少有一条对地支路的网络。"""
    pins, nets, sch, pcb = (defaultdict(list) for _ in range(4))
    for pad in project.pad_nets:
        pins[pad.designator].append(pad)
        if pad.net_name:
            nets[pad.net_name].append(pad.designator or "")
    for part in project.sch_components:
        if not part.is_power_or_port:
            sch[part.designator].append(part)
    for part in project.pcb_components:
        pcb[part.designator].append(part)

    rows = []
    for tap, attached in nets.items():
        if tap.upper() == "GND" or SUPPLY_NET.fullmatch(tap):
            continue
        refs = {d for d in attached if re.fullmatch(r"R\d+", d, re.I)}
        if len(refs) not in (2, 3):
            continue
        branches = {d: [p.net_name for p in pins[d] if p.net_name != tap] for d in sorted(refs)}
        grounds = [d for d, far in branches.items() if far == ["GND"]]
        if not grounds:
            continue
        extra = sorted(d for d in set(attached) - refs if not re.fullmatch(r"(?:J|TP|CN)\d+", d, re.I))
        rails = [d for d, far in branches.items() if len(far) == 1 and SUPPLY_NET.fullmatch(far[0] or "")]
        reasons = []
        if extra:
            reasons.append("存在未建模支路：" + "、".join(d or "无位号焊盘" for d in extra[:5]))
        if len(rails) != 1 or len(grounds) != len(refs) - 1:
            reasons.append("不能从网名确认唯一输入和对地支路")
        if len({d.casefold() for d in refs}) != len(refs):
            reasons.append("存在仅大小写不同的重复位号")
        parts = [c for d in branches for c in sch[d]]
        pads = [p for d in branches for p in pins[d]]
        local = project.model_copy(update={"sch_components": parts, "pad_nets": pads,
                                            "pcb_components": [c for d in branches for c in pcb[d]]})
        ohms, unchecked = {}, []
        for d, far in branches.items():
            if len(pins[d]) != 2 or len(far) != 1 or not far[0] or len(sch[d]) != 1:
                reasons.append(f"{d} 缺少唯一的双端电阻记录")
                continue
            part = sch[d][0]
            try:
                _check_leg_records(local, tap, [part])
                ohms[d] = _divider_ohms(d, part.value, part.name)
                if not 1e-6 <= ohms[d] <= 1e12:
                    raise ValueError(f"{d} 超出直流试算范围")
            except ValueError as exc:
                reasons.append(str(exc))
            if len(part.pin_labels) != 2 or part.pin_labels != {p.pad_num: p.net_name for p in pins[d]}:
                unchecked.append(d)
        if len(ohms) == len(refs):
            try:
                board_tolerances(local, ohms, 1)
            except ValueError as exc:
                reasons.append(str(exc))
        if unchecked:
            reasons.append("未逐脚确认：" + "、".join(unchecked))
        status = "review" if reasons else "choose_load" if len(grounds) == 2 else "candidate"
        rows.append(dict(tap=tap, status=status, branches=branches, ohms=ohms,
                         load_choices=grounds if status == "choose_load" else [],
                         reasons=list(dict.fromkeys(reasons)),
                         next_tool="inspect_net_topology" if reasons else "plan_divider_dc"))
    rows.sort(key=lambda r: (r["status"] == "review", r["tap"]))
    counts = Counter(row["status"] for row in rows)
    return dict(scanned_nets=len(nets), candidates=len(rows), counts=dict(counts), rows=rows,
                scope="只读初筛。仅检查两至三颗电阻共点且至少一臂接 GND 的网络，接口和测试点按高阻假设。"
                      "需确认负载、输入与目标后另行求解。")
