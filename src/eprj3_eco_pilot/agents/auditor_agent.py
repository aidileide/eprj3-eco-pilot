"""HardwareAuditorAgent：负责三端 ECO Diff 审计、电气隔离与安全审查及字节级自动回滚。"""

from __future__ import annotations

from eprj3_eco_pilot.divider import _divider_ohms, divider, parse_goal

from collections.abc import Callable
import math
from pathlib import Path
import re
from typing import Any

from eprj3_eco_pilot.agents.executor_agent import sha256_project_tree
from eprj3_eco_pilot.agents.schemas import (
    AgentEvent,
    AgentRunResult,
    ClientVerifyResult,
    EcoPlan,
    EcoRequest,
    ElectricalAuditItem,
    verification_scope,
)
from eprj3_eco_pilot.diff import compute_eco_diff, render_eco_diff_markdown
from eprj3_eco_pilot.graph import _normalize_jlcpcb_class, audit_bom_and_supply_chain
from eprj3_eco_pilot.models import BomAuditReport, ConstraintLock, ImpactAnalysis, ProjectModel
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.netlist import compare_protel_pins
from eprj3_eco_pilot.pcb_dfm import run_pcb_dfm_audit, verify_track_widening_clearance
from eprj3_eco_pilot.signoff import (
    ALL_VERIFIED_PARTS,
    INDUSTRIAL_POWER_PARTS,
    SignoffReport,
    normalize_footprint,
    parse_capacitance_farads,
    parse_resistance_ohms,
    render_signoff_comparison_markdown,
    run_hardware_signoff,
)
from eprj3_eco_pilot.snapshot import SnapshotManager

EventCallback = Callable[[AgentEvent], None]


def _check_bat_n_isolation(project: ProjectModel) -> ElectricalAuditItem | None:
    """若工程包含锂电保护负端 BAT_N，校验其绝对未与系统大 GND 混接。"""
    nets_upper = {n.upper() for n in project.nets}
    if "BAT_N" not in nets_upper:
        return None
    bat_n_pads = {(p.designator, p.pad_num) for p in project.pad_nets if p.net_name.upper() == "BAT_N"}
    gnd_pads = {(p.designator, p.pad_num) for p in project.pad_nets if p.net_name.upper() == "GND"}
    overlap = sorted(bat_n_pads & gnd_pads)
    if overlap:
        return ElectricalAuditItem(
            check="BAT_N 与 GND 电气隔离",
            passed=False,
            detail=f"检测到致命短路：BAT_N 与 GND 共用了焊盘 {overlap}！",
        )
    return ElectricalAuditItem(
        check="BAT_N 与 GND 电气隔离",
        passed=True,
        detail=f"电芯保护负极 BAT_N（{len(bat_n_pads)} 焊盘）与系统地 GND（{len(gnd_pads)} 焊盘）严格隔离，零短路。",
    )


_SMD_PKG_RE = re.compile(r"(?<!\d)(0201|0402|0603|0805|1206|1210|2010|2512)(?!\d)")

_VERIFIED_KIND_BY_LCSC: dict[str, str] = {
    str(item["lcsc_part"]).upper(): str(item["kind"]).upper()
    for item in (*ALL_VERIFIED_PARTS, *INDUSTRIAL_POWER_PARTS)
    if item.get("lcsc_part") and item.get("kind")
}

_GENERIC_FP_TOKENS: frozenset[str] = frozenset(
    {"SMD", "SMT", "TH", "THT", "PLUGIN", "THROUGHHOLE", "插件", "贴片", "直插"}
)
_CUSTOM_FP_STOPWORDS: frozenset[str] = frozenset(
    {
        "SMD",
        "SMT",
        "THT",
        "TH",
        "MM",
        "BL",
        "TL",
        "BR",
        "TR",
        "RD",
        "FD",
        "EP",
        "CAP",
        "RES",
        "IND",
        "OSC",
        "CONN",
        "LED",
        "DIODE",
        "SW",
        "TYPE",
        "P",
        "L",
        "W",
        "LS",
        "BD",
    }
)


def _norm_qfn_family(prefix: str, pins: str) -> str:
    up = prefix.upper()
    if up in ("HWQFN", "WQFN", "UQFN", "VQFN"):
        up = "QFN"
    return f"{up}-{pins}"


# 使用 (?<![A-Za-z0-9]) / (?![0-9]) 代替 \b，兼容立创封装中广泛使用的 `_` 尺寸后缀/前缀及 L/FL/AB 字母后缀
_IC_SEMI_PATTERNS: tuple[tuple[re.Pattern[str], Any], ...] = (
    # SOT 族（优先精确匹配带脚数的 SOT-23-3/5/6/8 及其 L/_ 变体，防止 5/6 脚跌落成 3 脚 SOT-23）
    (
        re.compile(r"(?<![A-Za-z0-9])SOT[-_ ]?23[-_ ]([3568])L?(?![0-9])", re.I),
        lambda m: "SOT-23" if m.group(1) == "3" else f"SOT-23-{m.group(1)}",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])SOT[-_ ]?223(?:[-_ ]\d+L?)?(?![0-9])", re.I),
        lambda _: "SOT-223",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])SOT[-_ ]?(23|89|323|353|363|523)(?:[-_ ]3L?)?(?![-_ ]?\d)", re.I),
        lambda m: f"SOT-{m.group(1)}",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])SC[-_ ]?(70|88)(?:[-_ ](\d+)L?)?(?![0-9])", re.I),
        lambda m: f"SC-{m.group(1)}" if m.group(2) in (None, "3") else f"SC-{m.group(1)}-{m.group(2)}",
    ),
    # SOP / SOIC / ESOP / TSSOP / MSOP / SSOP 族
    (
        re.compile(r"(?<![A-Za-z0-9])(ESOP|HTSSOP|TSSOP|MSOP|SSOP|VSOP|SOIC|SOP)[-_ ]?(\d+)(?![0-9])", re.I),
        lambda m: f"{'SOIC' if m.group(1).upper() == 'SOP' else m.group(1).upper()}-{m.group(2)}",
    ),
    # QFN / HWQFN / WQFN / UQFN / VQFN / DFN / WSON / LGA / LQFP / TQFP / QFP / BGA / WLCSP 族
    (
        re.compile(
            r"(?<![A-Za-z0-9])(HWQFN|WQFN|UQFN|VQFN|QFN|DFN|WSON|LGA|LQFP|TQFP|QFP|BGA|WLCSP)[-_ ]?(\d+)(?![0-9])",
            re.I,
        ),
        lambda m: _norm_qfn_family(m.group(1), m.group(2)),
    ),
    # TO / DPAK / D2PAK 族（兼容 TO-220AB / TO-252-2L / TO-263-2）
    (
        re.compile(r"(?<![A-Za-z0-9])(?:D2PAK|TO[-_ ]?263(?:[-_ ]\d+L?)?)(?![0-9])", re.I),
        lambda _: "TO-263",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])(?:DPAK|TO[-_ ]?252(?:[-_ ]\d+L?)?)(?![0-9])", re.I),
        lambda _: "TO-252",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])TO[-_ ]?(220|92|247)(?:[A-Z]{0,2}|[-_ ]\d+L?)?(?![0-9])", re.I),
        lambda m: f"TO-{m.group(1)}",
    ),
    # 二极管 DO-214 / SMA / SMB / SMC / SMAF / SMBF / SOD 族（兼容 SOD-123FL / DIODE_SOD-123）
    (
        re.compile(r"(?<![A-Za-z0-9])(?:DO[-_ ]?214AC|SMAF?)(?![A-Za-z0-9])", re.I),
        lambda _: "DO-214AC",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])(?:DO[-_ ]?214AA|SMBF?)(?![A-Za-z0-9])", re.I),
        lambda _: "DO-214AA",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])(?:DO[-_ ]?214AB|SMCF?)(?![A-Za-z0-9])", re.I),
        lambda _: "DO-214AB",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])SOD[-_ ]?(123|323|523|923)(?:FL|F|W|H)?(?![0-9])", re.I),
        lambda m: f"SOD-{m.group(1)}",
    ),
    # 直插 DIP / PDIP / SIP 族
    (
        re.compile(r"(?<![A-Za-z0-9])P?(DIP|SIP)[-_ ]?(\d+)(?![0-9])", re.I),
        lambda m: f"{m.group(1).upper()}-{m.group(2)}",
    ),
)


def _extract_smd_pkg(footprint: str | None) -> str | None:
    """从原理图或物料库封装名称中提取标准英制贴片尺寸码（如 0402、0603、0805）。"""
    if not footprint:
        return None
    m = _SMD_PKG_RE.search(str(footprint).upper())
    return m.group(1) if m else None


def _extract_package_family(footprint: str | None) -> tuple[str, str] | None:
    """提取通用封装类别与归一化名称：(category, canonical_name)，覆盖 SMD 阻容与主流 IC/半导体封装族。"""
    if not footprint:
        return None
    raw = str(footprint).strip().upper()
    if not raw:
        return None
    for pat, builder in _IC_SEMI_PATTERNS:
        m = pat.search(raw)
        if m:
            return ("IC_SEMI", str(builder(m)))
    smd = _extract_smd_pkg(raw)
    if smd:
        return ("SMD_CHIP", smd)
    return None


def _custom_fp_signature_tokens(fp: str) -> set[str]:
    """提取异形封装中的实质性特征标识（剔除泛称与通用几何尺寸段）。"""
    tokens = re.findall(r"[A-Z0-9]+", fp.upper())
    sig: set[str] = set()
    for t in tokens:
        if t in _CUSTOM_FP_STOPWORDS:
            continue
        if re.match(r"^(?:L|W|P|LS|BD)\d+$", t) or t.isdigit():
            continue
        if len(t) >= 2:
            sig.add(t)
    return sig


def _check_footprint_match(orig_fp: str | None, cand_fp: str | None) -> tuple[bool, str]:
    """校验候选封装与原焊盘封装是否同族兼容，严防 0603↔SOT-223、SOT-23-5↔SOT-23、异形错配等。"""
    orig_txt = (orig_fp or "").strip()
    cand_txt = (cand_fp or "").strip()
    if not orig_txt or not cand_txt:
        return True, ""

    orig_fam = _extract_package_family(orig_txt)
    cand_fam = _extract_package_family(cand_txt)

    if orig_fam and cand_fam:
        if orig_fam[0] != cand_fam[0]:
            return (
                False,
                f"跨类封装错配：原焊盘为 {orig_fam[1]} ({orig_txt})，禁止替换为异类封装 {cand_fam[1]} ({cand_txt})",
            )
        if orig_fam[1] != cand_fam[1]:
            return (
                False,
                f"焊盘封装错配：原板封装为 {orig_fam[1]} ({orig_txt})，但所选封装为 {cand_fam[1]} ({cand_txt})",
            )
        return True, ""

    # 若一侧明确为片式阻容/标准 IC 族而另一侧为无法归类的异形非空封装，仍应拦截
    if orig_fam and not cand_fam:
        return (
            False,
            f"封装族不兼容：原焊盘为 {orig_fam[1]} ({orig_txt})，但所选封装为不兼容/异形封装 ({cand_txt})",
        )
    if cand_fam and not orig_fam:
        return (
            False,
            f"封装族不兼容：原焊盘为 ({orig_txt})，但所选封装为 {cand_fam[1]} ({cand_txt})",
        )

    # 两侧均为非标准异形封装：排除纯泛称（如 SMD / 插件）后做归一化与核心标识比对
    norm_a = re.sub(r"[\s_\-(),，]+", "", orig_txt.upper())
    norm_b = re.sub(r"[\s_\-(),，]+", "", cand_txt.upper())
    if norm_a in _GENERIC_FP_TOKENS or norm_b in _GENERIC_FP_TOKENS:
        return True, ""
    if norm_a == norm_b or (min(len(norm_a), len(norm_b)) >= 4 and (norm_a in norm_b or norm_b in norm_a)):
        return True, ""
    sig_a = _custom_fp_signature_tokens(orig_txt)
    sig_b = _custom_fp_signature_tokens(cand_txt)
    if sig_a and sig_b and (sig_a & sig_b):
        return True, ""
    return (
        False,
        f"异形封装不兼容：原焊盘为 ({orig_txt})，但所选封装为 ({cand_txt})",
    )


def _infer_passive_kind_from_designator(designator: str) -> str | None:
    up = designator.strip().upper()
    if re.match(r"^R\d", up):
        return "R"
    if re.match(r"^C\d", up):
        return "C"
    return None


def _infer_passive_kind_from_value(val: str | None) -> str | None:
    if not val:
        return None
    s = str(val).strip().replace("\u00b5", "u").replace("μ", "u")
    if re.search(r"\d+(?:\.\d+)?\s*(?:uF|nF|pF|mF)(?![A-Za-z])", s, re.I):
        return "C"
    if re.search(r"(?:\d+(?:\.\d+)?\s*(?:[kKmM]?Ω|ohm|[kKmM](?![A-Za-z0-9])|R(?![A-Za-z0-9]))|\d+[kKmMrR]\d+)", s, re.I):
        return "R"
    return None


def _check_lcsc_and_footprint_integrity(
    before_project: ProjectModel,
    plan: EcoPlan,
) -> ElectricalAuditItem | None:
    """严格核查改版涉及的新增立创 C 编号真实在库，且与原工程焊盘封装族及器件类别 100% 匹配。"""
    sch_updates = [a for a in plan.actions if a.action_type == "update_sch_attrs" and a.designator]
    if not sch_updates:
        return None

    before_sch = {
        c.designator: c for c in before_project.sch_components if not c.is_power_or_port and c.designator
    }
    before_pcb = {c.designator: c for c in before_project.pcb_components if c.designator}
    verif_by_id = {v.lcsc_id.upper(): v for v in plan.lcsc_verifications}

    # 为断网 offline_unverified 豁免的原 BOM 既有料号补全真实封装，杜绝把电阻换成板内芯片绕过封装检查
    bom_fp_by_lcsc: dict[str, str] = {}
    for c in before_project.sch_components:
        if not c.is_power_or_port and c.lcsc_part:
            cid = c.lcsc_part.strip().upper()
            fp = (c.footprint_name or "").strip()
            if not fp and c.designator and c.designator in before_pcb:
                fp = (before_pcb[c.designator].footprint or "").strip()
            if cid and fp and cid not in bom_fp_by_lcsc:
                bom_fp_by_lcsc[cid] = fp

    errors: list[str] = []
    checked_cnt = 0
    for act in sch_updates:
        des = act.designator or ""
        orig_sc = before_sch.get(des)
        orig_pc = before_pcb.get(des)
        if orig_sc is None and orig_pc is None:
            errors.append(f"目标位号 {des} 在原工程中不存在")
            continue

        orig_fp = (orig_sc.footprint_name if orig_sc else "") or (orig_pc.footprint if orig_pc else "")
        expected_kind = _infer_passive_kind_from_designator(des)

        new_fp_attr = act.updates.get("Footprint") or act.updates.get("Supplier Footprint")
        if new_fp_attr and orig_fp:
            ok_attr, attr_reason = _check_footprint_match(orig_fp, new_fp_attr)
            if not ok_attr:
                errors.append(f"{des} 封装属性篡改违例：{attr_reason}")

        # 校验写入的 Value 与原阻容类别是否矛盾（防 0603 电容误写入电阻阻值或反之）
        val_kind = _infer_passive_kind_from_value(act.updates.get("Value"))
        if expected_kind and val_kind and expected_kind != val_kind:
            errors.append(
                f"{des} 跨类器件错配：位号类别为 {'电阻' if expected_kind == 'R' else '电容'}，"
                f"禁止写入异类数值 {act.updates.get('Value')}"
            )

        sp = (act.updates.get("Supplier Part") or "").strip().upper()
        if sp:
            checked_cnt += 1
            v = verif_by_id.get(sp)
            if v is None or not v.found:
                errors.append(
                    f"{des} 拟替换立创料号 {sp} 未通过实测库核验（疑似大模型幻觉编号或离线未验证新料号，请调用 search_verified_basic_parts 选用真实料号）"
                )
                continue
            cand_fp = (v.footprint_name or "").strip() or bom_fp_by_lcsc.get(sp, "")
            ok_fp, fp_reason = _check_footprint_match(orig_fp, cand_fp)
            if not ok_fp:
                errors.append(f"{des} 所选料号 {sp} {fp_reason}")

            # 校验 LCSC 料号真实物理类别（电阻 vs 电容），严防 0603 电容替换成 0603 电阻
            cand_kind = _VERIFIED_KIND_BY_LCSC.get(sp) or _infer_passive_kind_from_value(v.value)
            if expected_kind and cand_kind and expected_kind != cand_kind:
                errors.append(
                    f"{des} 跨类器件错配：位号为 {'电阻' if expected_kind == 'R' else '电容'}，"
                    f"但所选料号 {sp} ({v.value or v.name}) 为 {'电阻' if cand_kind == 'R' else '电容'}"
                )

    if errors:
        return ElectricalAuditItem(
            check="立创物料核验与封装零错配",
            passed=False,
            detail="；".join(errors),
        )
    if not checked_cnt:
        return ElectricalAuditItem(
            check="原理图属性检查", passed=True,
            detail=f"检查 {len(sch_updates)} 项属性变更，未核验新增采购料号或实物封装。",
        )
    return ElectricalAuditItem(
        check="立创物料核验与封装零错配",
        passed=True,
        detail=f"已核验 {len(sch_updates)} 处原理图变更（含 {checked_cnt} 项立创 C 编号在库且与原焊盘封装 100% 匹配）。",
    )


def verify_semantic_eco_checks(
    after_project: ProjectModel,
    semantic_checks: dict[str, Any],
    *,
    modified_count: int | None = None,
    before_project: ProjectModel | None = None,
) -> tuple[bool, str]:
    """核验开放式电路语义改版（如芯片设定电阻/RC 定时参数计算与最少变更项数）是否达成物理规格目标。"""
    comp_checks = list(semantic_checks.get("component_checks") or [])
    min_mod = int(semantic_checks.get("min_modified_count") or 0)
    if not comp_checks and min_mod <= 0:
        return True, "无附加语义规格断言"

    sch_by_des = {
        c.designator: c for c in after_project.sch_components if not c.is_power_or_port and c.designator
    }
    failures: list[str] = []
    verified_items: list[str] = []

    if min_mod > 0 and modified_count is not None and modified_count < min_mod:
        failures.append(f"实际改版器件数 {modified_count} 低于语义要求的最小变更数 {min_mod}")

    pads = {(p.net_name, f"{p.designator}.{p.pad_num}") for p in after_project.pad_nets}
    original = {c.designator: c for c in before_project.sch_components
                if c.designator and not c.is_power_or_port} if before_project else {}
    for rule in comp_checks:
        des = str(rule.get("designator") or "").strip()
        sc = sch_by_des.get(des)
        if sc is None:
            failures.append(f"未找到目标验证器件 {des}")
            continue

        for net, pins in rule.get("required_net_pads", {}).items():
            missing = [pin for pin in pins if (net, pin) not in pads]
            if missing:
                failures.append(f"{net} 缺少焊盘 {', '.join(missing)}")

        allowed_lcsc = [str(x).upper() for x in (rule.get("allowed_lcsc") or [])]
        cur_lcsc = (sc.lcsc_part or "").strip().upper()
        if allowed_lcsc and cur_lcsc not in allowed_lcsc:
            failures.append(f"{des} 当前料号为 {cur_lcsc or '空'}，未命中预期规格基础库 {allowed_lcsc}")
            continue

        if rule.get("require_basic_part") and _normalize_jlcpcb_class(sc.jlcpcb_part_class) != "Basic Part":
            failures.append(f"{des} 库别为 {sc.jlcpcb_part_class}，必须选用嘉立创 Basic Part")
            continue

        ohms_rng = rule.get("ohms_range")
        if ohms_rng and len(ohms_rng) == 2:
            ohms = parse_resistance_ohms(sc.value)
            lo, hi = float(ohms_rng[0]), float(ohms_rng[1])
            if ohms is None or not (lo <= ohms <= hi):
                failures.append(f"{des} 当前阻值 {sc.value} ({ohms}Ω) 未落入目标公式区间 [{lo:.0f}, {hi:.0f}]Ω")
                continue

        farads_rng = rule.get("farads_range")
        if farads_rng and len(farads_rng) == 2:
            norm_cap = (sc.value or "").replace("\u00b5", "u")
            farads = parse_capacitance_farads(norm_cap)
            lo, hi = float(farads_rng[0]), float(farads_rng[1])
            if farads is None or not (lo <= farads <= hi):
                failures.append(f"{des} 当前容值 {sc.value} ({farads}F) 未落入目标定时区间 [{lo:.2e}, {hi:.2e}]F")
                continue

        if rule.get("match_catalog"):
            part = next((p for p in ALL_VERIFIED_PARTS if p["lcsc_part"] == cur_lcsc), None)
            if not part or normalize_footprint(sc.footprint_name) != part["footprint"]:
                failures.append(f"{des} 封装与目录料号 {cur_lcsc} 不符或缺少目录证据")
                continue
            parse, key = ((parse_resistance_ohms, "ohms") if part["kind"] == "R"
                          else (parse_capacitance_farads, "farads"))
            value = parse(sc.value)
            if value is None or abs(value - part[key]) > abs(part[key]) * 1e-6:
                failures.append(f"{des} 标注值与料号 {cur_lcsc} 不符")
                continue

        if limits := rule.get("prog_current_ma"):
            resistance = parse_resistance_ohms(sc.value)
            current = 1_200_000 / resistance if resistance and resistance > 0 else None
            if current is None or not limits[0] <= current <= limits[1]:
                failures.append(f"{des} 设定电流未落入 {limits} mA")
            else:
                verified_items.append(f"估算充电电流 {current:.1f} mA")

        if limits := rule.get("period_ratio_range"):
            resistor = rule["timing_resistor"]

            def rc(parts: dict[str, Any]) -> float | None:
                if resistor not in parts or des not in parts:
                    return None
                r = parse_resistance_ohms(parts[resistor].value)
                c = parse_capacitance_farads(parts[des].value)
                return r * c if r and c and r > 0 and c > 0 else None

            baseline, updated = rc(original), rc(sch_by_des)
            ratio = updated / baseline if baseline and updated else None
            if ratio is None or not limits[0] <= ratio <= limits[1]:
                failures.append(f"{des} 缺少可用基线或 RC 周期比未落入 {limits}")
            else:
                verified_items.append(f"估算周期为原来的 {ratio:.1%}")

        verified_items.append(f"{des}={sc.value}({cur_lcsc})")

    if failures:
        return False, "；".join(failures)
    return True, f"电路规格计算与选型全部达标：{', '.join(verified_items) or f'变更数={modified_count}'}"


def _check_single_pin_nets(project: ProjectModel) -> ElectricalAuditItem:
    """检查 PCB 焊盘级网络是否误引入悬空单焊盘信号网（不含 NC 空网络）。"""
    net_to_pads: dict[str, list[tuple[str | None, str]]] = {}
    for p in project.pad_nets:
        name = p.net_name.strip()
        if not name:
            continue
        net_to_pads.setdefault(name, []).append((p.designator, p.pad_num))
    singletons = sorted(net for net, pads in net_to_pads.items() if len(pads) < 2)
    if singletons:
        return ElectricalAuditItem(
            check="单焊盘悬空网络扫描",
            passed=False,
            detail=f"发现仅绑定 1 个焊盘的疑似悬空网络: {singletons[:8]}",
        )
    return ElectricalAuditItem(
        check="单焊盘悬空网络扫描",
        passed=True,
        detail=f"已校验全部 {len(net_to_pads)} 条信号/电源网络，均为 >=2 焊盘完整连通（0 悬空单引脚网）。",
    )


def _resistor_readback(project: ProjectModel, plan: EcoPlan) -> list[ElectricalAuditItem]:
    """核对实际保存的两端阻值。客户端返回导入成功仍可能未写入文件。"""
    audits = []
    targets = {
        action.designator: action.updates["Value"] for action in plan.actions
        if action.action_type == "update_sch_attrs" and re.fullmatch(r"R\d+", action.designator or "", re.I)
        and "Value" in action.updates
    }
    for ref, target in targets.items():
        sch = [p for p in project.sch_components if p.designator == ref and not p.is_power_or_port]
        pcb = [p for p in project.pcb_components if p.designator == ref]
        if len(sch) != 1 or len(pcb) != 1:
            ok, detail = False, f"{ref} 位号缺失或重复，无法确认 PCB 已同步"
        else:
            label = pcb[0].pcb_name if pcb[0].pcb_name != "={Value}" else None
            value = pcb[0].pcb_value or label
            # 即使 Value 正好相同，旧 Name 或未装配标记仍然会使导入证据失效。
            try:
                expected = _divider_ohms(ref, target, None)
                ok = not sch[0].not_fitted and all(
                    math.isclose(expected, actual, rel_tol=1e-12)
                    for actual in (_divider_ohms(ref, sch[0].value, sch[0].name),
                                   _divider_ohms(ref, value, label))
                )
            except ValueError:
                ok = False
            detail = (f"{ref} 目标 {target}，原理图 {sch[0].value or '缺失'}，PCB {value or '缺失'}"
                      + ("" if ok else "。请检查两端名称、规格和装配标注。"))
        audits.append(ElectricalAuditItem(check=f"{ref} 改阻后落盘复核", passed=ok, detail=detail))
    return audits


class HardwareAuditorAgent:
    """最终把关验收官：综合物理锁、网表隔离、格式与客户端 DRC 判定通过或自动回滚。"""

    def audit_and_finalize(
        self,
        request: EcoRequest,
        work_dir: Path,
        before_project: ProjectModel,
        impact: ImpactAnalysis,
        bom_before: BomAuditReport,
        constraint_lock: ConstraintLock,
        plan: EcoPlan,
        snap_dir: Path,
        sha_before: dict[str, str],
        verify: ClientVerifyResult,
        events: list[AgentEvent],
        duration_ms: int,
        signoff_before: SignoffReport | None = None,
        emit: EventCallback | None = None,
    ) -> AgentRunResult:
        def log(phase: str, status: str, message: str, **payload: object) -> None:
            evt = AgentEvent(agent="auditor", phase=phase, status=status, message=message, payload=dict(payload))
            events.append(evt)
            if emit:
                emit(evt)

        log("eco_diff", "started", "正在计算改版前后三端 ECO Diff 与电气安全审查...")
        after_project = load_project(work_dir)
        bom_after = audit_bom_and_supply_chain(after_project)
        signoff_after = run_hardware_signoff(after_project)
        dfm_before = run_pcb_dfm_audit(before_project)
        dfm_after = run_pcb_dfm_audit(after_project)
        eco_diff = compute_eco_diff(before_project, after_project, lock=constraint_lock)

        audits: list[ElectricalAuditItem] = []
        target_errors = list(plan.validation_errors) + list(verify.execution_errors)
        if target_errors:
            audits.append(
                ElectricalAuditItem(
                    check="变更目标合法性与执行完整性",
                    passed=False,
                    detail="；".join(target_errors),
                )
            )
        audits.append(
            ElectricalAuditItem(
                check="物理约束锁零漂移回归",
                passed=eco_diff.passed_regression,
                detail=(
                    f"已锁定板框及 {len(constraint_lock.locked_designators)} 颗安全区器件，实测违例 {len(eco_diff.lock_violations)} 项。"
                    if eco_diff.passed_regression
                    else "; ".join(v.detail for v in eco_diff.lock_violations)
                ),
            )
        )

        is_heal_mode = any(
            kw in request.instruction.lower()
            for kw in ("排雷", "自愈", "急救", "降本", "平替", "基础库", "heal", "rescue", "signoff")
        )
        is_cost_opt_mode = any(
            kw in request.instruction.lower()
            for kw in ("降本", "平替", "基础库", "省钱", "basic part", "cost")
        )
        before_score = signoff_before.health_score if signoff_before else signoff_after.health_score
        before_crit = signoff_before.critical_count if signoff_before else signoff_after.critical_count
        before_savings = signoff_before.total_potential_savings_rmb if signoff_before else 0.0
        crit_ok = (signoff_after.critical_count == 0) if is_heal_mode else (signoff_after.critical_count <= before_crit)
        cost_ok = (signoff_after.total_potential_savings_rmb == 0) if (is_cost_opt_mode and before_savings > 0) else True
        signoff_ok = crit_ok and cost_ok
        saved_fee = max(0.0, bom_before.estimated_extended_fee_rmb - bom_after.estimated_extended_fee_rmb)
        audits.append(
            ElectricalAuditItem(
                check="投产前排雷与健康分复验",
                passed=signoff_ok,
                detail=(
                    f"健康分 {before_score} -> {signoff_after.health_score}/100，"
                    f"致命雷 {before_crit} -> {signoff_after.critical_count} 项，"
                    f"SMT 扩展换料费 ¥{bom_before.estimated_extended_fee_rmb:.0f} -> ¥{bom_after.estimated_extended_fee_rmb:.0f}"
                    + (f"（立省 ¥{saved_fee:.0f}）" if saved_fee > 0 else "")
                    + (f"（尚有 ¥{signoff_after.total_potential_savings_rmb:.0f} 可省扩展料号未全部平替）" if not cost_ok else "")
                ),
            )
        )

        goal = parse_goal(request.instruction)
        if goal:
            try:
                baseline = divider(before_project, goal, solve=False)
                actual = divider(after_project, goal, solve=False)
                legs = {baseline["upper"], baseline["lower"]}
                scope_ok = len(plan.actions) <= 1 and all(
                    a.designator in legs and a.action_type == "update_sch_attrs"
                    and set(a.updates) <= {"Name", "Value"} for a in plan.actions
                )
                linked = {c.designator for c in before_project.sch_components if c.lcsc_part or c.manufacturer_part}
                scope_ok = scope_ok and not any(a.designator in linked for a in plan.actions)
                ok = scope_ok and actual["meets_target"]
                detail = (f"{goal.tap} 标称空载 {baseline['output_v']:.5f} → {actual['output_v']:.5f} V，"
                          f"目标 {goal.target:g} V ±{goal.percent:g}%。" + actual["assumption"])
                window = actual["tolerance_example"]
                verdict = "在目标内" if window["meets_target"] else "存在超差风险"
                detail += (f"上臂 ±{window['upper_pct']:g}%，下臂 ±{window['lower_pct']:g}%，范围 {window['min_v']:.5f} 至 "
                           f"{window['max_v']:.5f} V，{verdict}。")
                if not scope_ok:
                    detail += "超出单阻变更范围或已有采购料号，需人工核对。"
            except ValueError as exc:
                ok, detail = False, str(exc)
            audits.append(ElectricalAuditItem(check="空载分压目标复算", passed=ok, detail=detail))

        lcsc_pkg_audit = _check_lcsc_and_footprint_integrity(before_project, plan)
        if lcsc_pkg_audit is not None:
            audits.append(lcsc_pkg_audit)

        if request.semantic_checks and request.provider != "deterministic":
            sem_ok, sem_detail = verify_semantic_eco_checks(
                after_project,
                request.semantic_checks,
                modified_count=len(eco_diff.modified_components),
                before_project=before_project,
            )
            audits.append(
                ElectricalAuditItem(
                    check="开放语义电路规格达标核验",
                    passed=sem_ok,
                    detail=sem_detail,
                )
            )

        has_widen = bool(eco_diff.widened_net_tracks) or any(
            a.action_type == "widen_pcb_net_tracks" for a in plan.actions
        )
        if has_widen:
            clr_ok, clr_detail = verify_track_widening_clearance(before_project, after_project)
            dfm_ok = clr_ok and (dfm_after.dfm_score >= dfm_before.dfm_score)
            audits.append(
                ElectricalAuditItem(
                    check="PCB 铜皮加粗净距与 DFM 复验",
                    passed=dfm_ok,
                    detail=f"DFM 工艺分 {dfm_before.dfm_score} -> {dfm_after.dfm_score}/100；{clr_detail}",
                )
            )

        bat_audit = _check_bat_n_isolation(after_project)
        if bat_audit is not None:
            audits.append(bat_audit)
        if after_project.pad_nets:
            audits.append(_check_single_pin_nets(after_project))

        if verify.format_status == "SKIPPED":
            fmt_ok, fmt_detail = None, "本机未检测到 lceda-pro，未执行客户端格式校验。"
        elif verify.format_status == "ERROR":
            fmt_ok, fmt_detail = False, "客户端格式检查未完成，请检查客户端版本和校验日志。"
        elif not verify.format_baseline_checked:
            lenient_ok = verify.format_after_lenient_passed
            fmt_ok = lenient_ok
            fmt_detail = (
                f"基线校验因瞬态异常跳过，改版后宽容模式={'PASS' if lenient_ok else 'FAIL'} "
                f"(after={verify.format_after_lenient_errors} err, strict={verify.format_after_strict_errors})"
            )
        else:
            lenient_ok = verify.format_after_lenient_passed and (
                verify.format_after_lenient_errors <= verify.format_before_lenient_errors
            )
            fmt_ok = lenient_ok and (
                verify.format_after_strict_errors <= verify.format_before_strict_errors
            )
            fmt_detail = (
                f"宽容模式={'PASS' if lenient_ok else 'FAIL'} ({verify.format_before_lenient_errors} -> {verify.format_after_lenient_errors} err)；"
                f"严格模式错误基线对比: {verify.format_before_strict_errors} -> {verify.format_after_strict_errors}"
            )
        if fmt_ok is not None:
            audits.append(ElectricalAuditItem(
                check="lceda-pro format validate 回归", passed=fmt_ok, detail=fmt_detail,
            ))

        if request.live_eda or verify.executed_live:
            pcb_expected = bool(before_project.pcb_files or after_project.pcb_files)
            if pcb_expected and verify.executed_live:
                try:
                    check = compare_protel_pins(after_project, verify._netlist_text)
                    verify.netlist_check = check
                    verify.sch_netlist_parts = check["schematic_parts"]
                    detail = (f"联网引脚匹配 {check['matched']}，差异 {check['mismatches']}，"
                              f"仅 PCB 位号 {len(check['pcb_only_refs'])}，仅原理图位号 {len(check['schematic_only_refs'])}。"
                              "仅比对联网引脚，另查客户端 DRC。")
                    if check.get("name_only_pins"):
                        detail += (f" 其中 {check['name_only_pins']} 脚仅网名不同，同网端点集合一致；"
                                   f"{check['generated_renames']} 组两侧均符合自动编号格式。保留严格网名校验。")
                    if check.get("connectivity_changed_pins"):
                        detail += f" 端点缺失、跨网或同网成员变化涉及 {check['connectivity_changed_pins']} 脚。"
                    for item in check["examples"][:3]:
                        detail += f" {item['pin']} 原理图={item['schematic']}，PCB={item['pcb']}。"
                    pin_ok = check["pins_match"]
                except ValueError as exc:
                    pin_ok, detail = False, f"缺少可用的逐脚网表证据，需复核。{exc}"
                audits.append(ElectricalAuditItem(check="Protel2 与 PCB 联网引脚核对", passed=pin_ok, detail=detail))
            verify._netlist_text = ""
            if pcb_expected and request.import_to_pcb and verify.pcb_imported is True:
                audits.extend(_resistor_readback(after_project, plan))
            drc_ok = (
                verify.executed_live and not verify.execution_errors
                and verify.sch_drc_passed is True and verify.sch_drc_count == 0
                and ((not pcb_expected and verify.pcb_drc_passed is None)
                     or (verify.pcb_drc_passed is True and verify.pcb_drc_count == 0))
            )
            audits.append(
                ElectricalAuditItem(
                    check="嘉立创EDA客户端实时 SCH_Drc / PCB_Drc",
                    passed=drc_ok,
                    detail=(
                        f"SCH_Drc 违例={verify.sch_drc_count} (网表={verify.sch_netlist_parts}颗)，"
                        f"PCB_Drc 违例={verify.pcb_drc_count}"
                    ),
                )
            )

        all_passed = eco_diff.passed_regression and all(a.passed for a in audits)
        rollback_triggered = False
        rollback_verified = False
        sha_after = sha256_project_tree(work_dir)

        if not all_passed:
            rollback_triggered = True
            log("rollback", "rolled_back", "发现违例项，正在触发 SnapshotManager 执行字节级原子回滚...")
            SnapshotManager().restore_snapshot(snap_dir, work_dir)
            sha_after = sha256_project_tree(work_dir)
            rollback_verified = sha_after == sha_before
            log(
                "rollback_verify",
                "rolled_back" if rollback_verified else "failed",
                f"工程自动回滚完成，结构化工程文件 SHA-256 比对一致={rollback_verified}（共 {len(sha_after)} 个文件）。",
                rollback_verified=rollback_verified,
                files_checked=len(sha_after),
            )
        else:
            log(
                "audit_pass",
                "passed",
                f"本次执行的 {len(audits)} 项检查均通过。请按报告中的验证范围复核。",
            )

        diff_md = render_eco_diff_markdown(eco_diff)
        status_label = "PASSED" if all_passed else "ROLLED_BACK"
        audit_rows = "\n".join(
            f"| {a.check} | {'PASS' if a.passed else 'FAIL'} | {a.detail} |" for a in audits
        )
        lcsc_rows = "\n".join(
            f"| `{v.lcsc_id}` | {'是' if v.found else '否'} | `{v.manufacturer_part or v.name}` | {v.jlcpcb_class} | {'是' if v.has_3d_model else '否'} | `{v.source}` |"
            for v in plan.lcsc_verifications
        )

        scope = verification_scope(
            verify, passed=all_passed, has_pcb=bool(before_project.pcb_files), changed=bool(plan.actions),
            rolled_back=rollback_triggered, restored=rollback_verified,
        )
        if verify.format_status == "SKIPPED":
            scope["detail"] += fmt_detail
        elif verify.format_status == "POST_ONLY":
            scope["detail"] += "仅取得改版后格式结果，基线未验证。"
        report_sections = [
            f"# EPRJ3-ECO-Pilot 协同审计报告（状态：{status_label}）",
            "",
            f"- **{scope['title']}**  {scope['detail']}",
            f"- **目标工程**：`{before_project.name}` (`{work_dir}`)",
            f"- **改版需求**：{request.instruction}",
            f"- **规划引擎**：`{plan.provider_id}` / `{plan.model}`",
            f"- **最小影响子图**：目标 `{', '.join(impact.target_designators)}` -> 受影响 `{', '.join(impact.affected_designators)}`；隔离全局网 `{', '.join(impact.ignored_global_nets) or '无'}`；冻结 `{len(constraint_lock.locked_designators)}` 颗器件",
            f"- **BOM 供应链变化**：扩展库种类 `{bom_before.unique_extended_parts} -> {bom_after.unique_extended_parts}`，估算扩展费 `¥{bom_before.estimated_extended_fee_rmb:.0f} -> ¥{bom_after.estimated_extended_fee_rmb:.0f}`",
            f"- **自动回滚保护**：{'已触发并核对结构化工程文件 SHA-256 一致' if rollback_verified else ('已触发但部分校验失败' if rollback_triggered else '未触发')}",
            "",
            "## 专项硬件与格式审查",
            "",
            "| 检查项目 | 结论 | 详细说明 |",
            "| --- | --- | --- |",
            audit_rows,
        ]
        if lcsc_rows:
            report_sections.extend(
                [
                    "",
                    "## 立创拟替换物料实时核验",
                    "",
                    "| 立创编号 | 在库 | 厂家型号 | 物料分类 | 3D模型 | 来源 |",
                    "| --- | --- | --- | --- | --- | --- |",
                    lcsc_rows,
                ]
            )
        if plan.reasoning_summary:
            report_sections.extend(["", "## AI 规划推导摘要", "", plan.reasoning_summary])
        report_sections.extend(["", render_signoff_comparison_markdown(signoff_before or signoff_after, signoff_after if signoff_before else None), "", diff_md])
        full_md = "\n".join(report_sections)

        return AgentRunResult(
            success=all_passed,
            status=status_label,
            work_project_dir=work_dir,
            instruction=request.instruction,
            provider=plan.provider_id,
            impact=impact,
            bom_before=bom_before,
            bom_after=bom_after,
            signoff_before=signoff_before,
            signoff_after=signoff_after,
            dfm_before=dfm_before,
            dfm_after=dfm_after,
            constraint_lock=constraint_lock,
            plan=plan,
            client_verify=verify,
            verification=scope,
            eco_diff=eco_diff,
            electrical_audits=audits,
            rollback_triggered=rollback_triggered,
            rollback_verified=rollback_verified,
            sha256_before=sha_before,
            sha256_after=sha_after,
            report_markdown=full_md,
            events=list(events),
            duration_ms=duration_ms,
        )
