"""只读的样例复核和 SMT 费用试算。"""
from __future__ import annotations

from typing import Any

from eprj3_eco_pilot.agents.auditor_agent import verify_semantic_eco_checks
from eprj3_eco_pilot.models import ProjectModel
from eprj3_eco_pilot.signoff import ALL_VERIFIED_PARTS, normalize_footprint


def replay_case5(project: ProjectModel, checks: dict[str, Any]) -> dict[str, Any]:
    """据 v25_case5_probe 历史结果重建参数差异，在当前基线副本上重验，无写板动作。"""
    historical = (
        ("U1", "PROG", "R3", "3kΩ", "C4211", "4.7kΩ", "C23162"),
        ("U3", "RAMP", "C5", "22uF", "C59461", "10uF", "C19702"),
    )
    proposed = project.model_copy(deep=True)
    catalog = {part["lcsc_part"]: part for part in ALL_VERIFIED_PARTS}
    rows = []
    for anchor, net, ref, old, old_code, new, code in historical:
        matches = [c for c in proposed.sch_components if c.designator == ref and not c.is_power_or_port]
        part = catalog.get(code)
        if (len(matches) != 1 or matches[0].value != old or matches[0].lcsc_part != old_code
                or not part or normalize_footprint(matches[0].footprint_name) != part["footprint"]):
            raise ValueError(f"{ref} 的基线参数或物料库已变化，不能套用历史记录")
        item = matches[0]
        item.value, item.lcsc_part, item.jlcpcb_part_class = new, code, part["jlcpcb_class"]
        pads = sorted(f"{p.designator}.{p.pad_num}" for p in proposed.pad_nets if p.net_name == net)
        rows.append(dict(anchor=anchor, net=net, ref=ref, before=old, after=new, old_code=old_code,
                         code=code, footprint=part["footprint"], pads=pads))
    ok, detail = verify_semantic_eco_checks(proposed, checks, before_project=project, modified_count=len(rows))
    return dict(source="v25_case5_probe", historical_duration_ms=35065, historical_locked=40,
                historical_tools=["inspect_component_detail", "inspect_net_connections",
                                  "get_signoff_and_dfm_findings", "search_verified_basic_parts",
                                  "search_verified_basic_parts", "lookup_lcsc_part"],
                rows=rows, verified=ok, detail=detail)
