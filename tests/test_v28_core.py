"""EPRJ3-ECO-Pilot v2.8 核心模块（parser / signoff / pcb_dfm / pcb_geometry / graph / diff / snapshot）全量回归单测。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from eprj3_eco_pilot.agents import EcoMultiAgentOrchestrator, EcoRequest
from eprj3_eco_pilot.diff import compute_eco_diff
from eprj3_eco_pilot.graph import (
    audit_bom_and_supply_chain,
    compute_impact_subgraph,
    verify_constraint_locks,
)
from eprj3_eco_pilot.models import (
    BoardOutline,
    ConstraintLock,
    PadNetRef,
    PcbComponent,
    PcbTrack,
    PcbVia,
    ProjectModel,
    SchComponent,
)
from eprj3_eco_pilot.parser import (
    load_project,
    parse_container_file,
    parse_record_line,
    resize_board_outline,
    update_component_attrs_in_sch,
)
from eprj3_eco_pilot.pcb_dfm import (
    _extract_world_smd_and_th_pads,
    extract_board_bounds,
    run_pcb_dfm_audit,
    verify_track_widening_clearance,
)
from eprj3_eco_pilot.signoff import (
    find_basic_part,
    parse_capacitance_farads,
    parse_resistance_ohms,
    run_hardware_signoff,
)
from eprj3_eco_pilot.snapshot import SnapshotManager, eco_transaction
from eprj3_eco_pilot.web.pcb_geometry import extract_pcb_render_data

REPO_ROOT = Path(__file__).resolve().parents[1]
CASE0_DIR = REPO_ROOT / "examples" / "case0-tapeout-rescue-autoheal" / "buggy_board"
RA6E2_DIR = REPO_ROOT / "examples" / "case1-ra6e2-mcu-devboard" / "board"
FOUR_LAYER_DIR = REPO_ROOT / "examples" / "case4-4layer-294part-audit" / "board"


# =============================================================================
# P0-1 & P1-6 & P2-2: parser.py 幽灵删除记录 / 编码 BOM / || 字符 / null / 多板 / resize
# =============================================================================


def test_p0_1_filter_body_is_empty_tombstones_synthetic_and_case4(tmp_path: Path) -> None:
    """过滤容器内 body_is_empty 删除占位记录，合成板与真板 case4 均不再注入假过孔/假器件。"""
    pdir = tmp_path / "tomb"
    pdir.mkdir()
    (pdir / "tomb.eprj3").write_text('{"name":"tomb"}', encoding="utf-8")
    (pdir / "board.epcb2").write_text(
        "\n".join(
            [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"p1"}|',
                '{"type":"VIA","ticket":2,"id":"v_del"}||',
                '{"type":"COMPONENT","ticket":3,"id":"c_del"}||',
                '{"type":"PAD_NET","ticket":4,"id":"[\\"PAD_NET\\",\\"c_del\\",\\"1\\",\\"p1\\"]"}||',
                '{"type":"LINE","ticket":5,"id":"l_del"}||',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    pm = load_project(pdir)
    assert pm.pcb_vias == []
    assert pm.pcb_components == []
    assert pm.pad_nets == []
    assert pm.pcb_tracks == []

    # 真板 case4-4layer-294part-audit：剔除 2,520 幽灵过孔与 6 幽灵器件后为真实 380 过孔、295 器件
    p4 = load_project(FOUR_LAYER_DIR)
    assert len(p4.pcb_vias) == 380
    assert len(p4.pcb_components) == 295
    assert not any(v.center_x == 0.0 and v.center_y == 0.0 and v.net_name == "" for v in p4.pcb_vias)


def test_p1_6_utf8_bom_head_double_pipe_null_fields_and_multiboard_matching(tmp_path: Path) -> None:
    """兼容 UTF-8 BOM、head 内含 || 字符串、JSON 显式 null 数值及多板工程 SCH/PCB 同板关联。"""
    # 1) UTF-8 BOM in .eprj3 & .esch2
    pdir = tmp_path / "bom_proj"
    pdir.mkdir()
    (pdir / "demo.eprj3").write_bytes(b"\xef\xbb\xbf" + json.dumps({"name": "bom_demo"}).encode("utf-8"))
    esch = pdir / "sheet.esch2"
    esch.write_bytes(
        b"\xef\xbb\xbf"
        + (
            '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"s1"}|\r\n'
            '{"type":"COMPONENT","ticket":2,"id":"c1"}||{"x":null,"y":null}|\r\n'
            '{"type":"ATTR","ticket":3,"id":"a1"}||{"parentId":"c1","key":"Designator","value":"R1"}|\r\n'
        ).encode("utf-8")
    )
    (pdir / "board.epcb2").write_text(
        "\n".join(
            [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"p1"}|',
                '{"type":"VIA","ticket":2,"id":"v1"}||{"netName":"GND","centerX":100,"centerY":100,"holeDiameter":null,"viaDiameter":24}|',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    pm = load_project(pdir)
    assert pm.name == "bom_demo"
    assert len(pm.pcb_vias) == 1 and pm.pcb_vias[0].hole_diameter == 12.0

    # 2) head.id 内含 || 的 NET 记录不截断崩溃
    rec = parse_record_line('{"type":"NET","ticket":3,"id":"[\\"NET\\",\\"SIG_A||B\\"]"}||{"color":"#ff0000"}|')
    assert rec.type == "NET"
    assert rec.id == '["NET","SIG_A||B"]'

    # 3) 多板工程按胜出 PCB 精准关联同板原理图（不再跨板错配）
    mdir = tmp_path / "multi_board"
    mdir.mkdir()
    idx = {
        "name": "multiboard",
        "profile": {
            "boards": {
                "bA": {"uuid": "bA", "title": "Board_A", "zIndex": 0},
                "bB": {"uuid": "bB", "title": "Board_B", "zIndex": 1},
            },
            "schematics": {
                "sA": {"name": "Sch_A", "board": "bA"},
                "sB": {"name": "Sch_B", "board": "bB"},
            },
        },
    }
    (mdir / "multi.eprj3").write_text(json.dumps(idx), encoding="utf-8")
    (mdir / "Sch_A").mkdir()
    (mdir / "Sch_B").mkdir()
    (mdir / "Sch_A" / "a.esch2").write_text(
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"sa"}|\n'
        '{"type":"COMPONENT","ticket":2,"id":"ca"}||{"x":0,"y":0}|\n'
        '{"type":"ATTR","ticket":3,"id":"aa"}||{"parentId":"ca","key":"Designator","value":"RA1"}|\n',
        encoding="utf-8",
    )
    (mdir / "Sch_B" / "b.esch2").write_text(
        '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"sb"}|\n'
        '{"type":"COMPONENT","ticket":2,"id":"cb"}||{"x":0,"y":0}|\n'
        '{"type":"ATTR","ticket":3,"id":"ab"}||{"parentId":"cb","key":"Designator","value":"RB1"}|\n',
        encoding="utf-8",
    )
    (mdir / "board_a.epcb2").write_text(
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"pa"}|\n'
        '{"type":"COMPONENT","ticket":2,"id":"pca"}||{"x":0,"y":0}|\n'
        '{"type":"ATTR","ticket":3,"id":"apa"}||{"parentId":"pca","key":"Designator","value":"RA1"}|\n',
        encoding="utf-8",
    )
    (mdir / "board_b.epcb2").write_text(
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"pb"}|\n'
        '{"type":"COMPONENT","ticket":2,"id":"pcb"}||{"x":0,"y":0}|\n'
        '{"type":"ATTR","ticket":3,"id":"apb"}||{"parentId":"pcb","key":"Designator","value":"RB1"}|\n'
        '{"type":"LINE","ticket":4,"id":"l1"}||{"startX":0,"startY":0,"endX":100,"endY":0,"width":10,"layerId":1,"netName":"VCC"}|\n',
        encoding="utf-8",
    )
    mproj = load_project(mdir)
    assert [p.name for p in mproj.pcb_files] == ["board_b.epcb2"]
    assert [p.name for p in mproj.sch_files] == ["b.esch2"]
    assert [c.designator for c in mproj.sch_components] == ["RB1"]


def test_p2_2_resize_board_outline_preserves_L_and_ARC_tokens(tmp_path: Path) -> None:
    """resize_board_outline 拉伸含 L / ARC 指令的多边形板框时不发生奇偶错位或破坏扫掠角。"""
    pdir = tmp_path / "arc_resize"
    pdir.mkdir()
    (pdir / "arc.eprj3").write_text('{"name":"arc"}', encoding="utf-8")
    orig_path = [[0, 0, "L", 1000, 0, "L", 1000, 500, "ARC", 90, 950, 550, "L", 0, 550, "L", 0, 0]]
    (pdir / "arc.epcb2").write_text(
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"p1"}|\n'
        '{"type":"POLY","ticket":2,"id":"o1"}||'
        + json.dumps({"layerId": 11, "polyType": "BOARD_OUTLINE", "path": orig_path})
        + "|\n",
        encoding="utf-8",
    )
    resize_board_outline(pdir, delta_w_mil=200.0, delta_h_mil=100.0)
    after_path = load_project(pdir).board_outlines[0].path
    assert after_path == [[0, 0, "L", 1200.0, 0, "L", 1200.0, 500, "ARC", 90, 950, 650.0, "L", 0, 650.0, "L", 0, 0]]


# =============================================================================
# P0-2 & P0-3 & P1-4 & P1-5 & P1-7 & P2-3: pcb_dfm.py & web/pcb_geometry.py
# =============================================================================


def test_p0_2_bottom_layer_y_mirror_and_ra6e2_widening_regression(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """底层元件采用 M2(mirY, +angle)，拦截 RA6E2 LDO1 底层直穿短路，且官方 +5V 12mil PASS / 32mil 回滚。"""
    p_ra = load_project(RA6E2_DIR)
    ldo_pads = {pd["pad_num"]: pd for pd in _extract_world_smd_and_th_pads(p_ra) if pd["designator"] == "LDO1"}
    assert set(ldo_pads) >= {"1", "2", "3", "4", "5"}
    # 真实 Layer-2 铜皮验证：Pad 2 (GND) 中心位于 (4554.2, -2800.0)，Pad 4 无网焊盘亦被纳入
    assert abs(ldo_pads["2"]["wx"] - 4554.2) < 0.2
    assert abs(ldo_pads["2"]["wy"] - (-2800.0)) < 0.2
    assert ldo_pads["4"]["net_upper"] == ""

    # +5V 走线加粗穿过真实 LDO1.2 (GND) 必须报短路违例
    t_short = PcbTrack(
        record_id="short_ldo1_gnd",
        net_name="+5V",
        layer_id=2,
        start_x=4545.0,
        start_y=-2800.0,
        end_x=4565.0,
        end_y=-2800.0,
        width=10.0,
    )
    b_iso = p_ra.model_copy(update={"pcb_tracks": [t_short], "pcb_vias": []})
    a_iso = p_ra.model_copy(update={"pcb_tracks": [t_short.model_copy(update={"width": 16.0})], "pcb_vias": []})
    ok_short, msg_short = verify_track_widening_clearance(b_iso, a_iso)
    assert ok_short is False and "LDO1.2" in msg_short

    # 无网 NC 焊盘 LDO1.4 (4645.04, -2762.6) 被走线直穿同样必须拦截
    t_nc = PcbTrack(
        record_id="short_ldo1_nc",
        net_name="+5V",
        layer_id=2,
        start_x=4635.0,
        start_y=-2762.6,
        end_x=4655.0,
        end_y=-2762.6,
        width=6.0,
    )
    b_nc = p_ra.model_copy(update={"pcb_tracks": [t_nc], "pcb_vias": []})
    a_nc = p_ra.model_copy(update={"pcb_tracks": [t_nc.model_copy(update={"width": 12.0})], "pcb_vias": []})
    ok_nc, msg_nc = verify_track_widening_clearance(b_nc, a_nc)
    assert ok_nc is False and "LDO1.4" in msg_nc

    # 端到端确认官方 RA6E2 +5V -> 12 mil PASS、+5V -> 32 mil FAIL 回滚
    import eprj3_eco_pilot.agents.executor_agent as em
    import eprj3_eco_pilot.agents.orchestrator as om

    monkeypatch.setattr(om, "_try_default_bridge", lambda: None)
    monkeypatch.setattr(em, "_try_default_bridge", lambda: None)
    orch = EcoMultiAgentOrchestrator()

    r12 = orch.run(
        EcoRequest(
            project_dir=RA6E2_DIR,
            instruction="将 +5V 电源走线加粗至 12 mil",
            live_eda=False,
            work_dir=tmp_path / "ra12",
        )
    )
    assert r12.status == "PASSED"
    assert any(tw.net_name == "+5V" for tw in r12.eco_diff.widened_net_tracks)

    r32 = orch.run(
        EcoRequest(
            project_dir=RA6E2_DIR,
            instruction="将 +5V 电源走线加粗至 32 mil",
            live_eda=False,
            work_dir=tmp_path / "ra32",
        )
    )
    assert r32.status == "ROLLED_BACK"
    assert r32.rollback_triggered is True and r32.rollback_verified is True


def test_p0_3_polygon_pad_real_geometry_and_pcb_geometry_contracts() -> None:
    """POLYGON 焊盘提取真实宽高与世界顶点，拦截 breath555 USB-C VBUS 铜皮穿透；验证兜底本体居中与电源网扩展。"""
    p_b = load_project(CASE0_DIR)
    rd_b = extract_pcb_render_data(p_b)
    j1_fp = rd_b["footprints"][rd_b["component_fp_uuids"]["J1"]]
    a4b9 = next(p for p in j1_fp["pads"] if p["num"] == "A4B9")
    assert 22.0 <= a4b9["w"] <= 25.0
    assert 50.0 <= a4b9["h"] <= 53.0
    # fp_bbox 不再双重叠加 cx/cy
    assert abs(j1_fp["bbox"][0]) < 210.0 and abs(j1_fp["bbox"][2]) < 210.0

    # 走线 X=[288, 296] 完全落入真实 A4B9 铜皮 X=[246.8, 298.0]，必须报违例
    t_poly = PcbTrack(
        record_id="poly_short",
        net_name="SIGNAL_TEST",
        layer_id=1,
        start_x=292.0,
        start_y=985.0,
        end_x=292.0,
        end_y=1005.0,
        width=4.0,
    )
    b_p = p_b.model_copy(update={"pcb_tracks": [t_poly], "pcb_vias": []})
    a_p = p_b.model_copy(update={"pcb_tracks": [t_poly.model_copy(update={"width": 8.0})], "pcb_vias": []})
    ok_p, msg_p = verify_track_widening_clearance(b_p, a_p)
    assert ok_p is False and "J1.A4B9" in msg_p

    # RA6E2: +5V/+3V3 等电源网不再混入 component_signal_nets，且偏移焊盘封装兜底黑块居中
    p_ra = load_project(RA6E2_DIR)
    rd_ra = extract_pcb_render_data(p_ra)
    for nets in rd_ra["component_signal_nets"].values():
        assert "+5V" not in nets and "+3V3" not in nets
    # C5 的封装画布原点为 16.7323 mil。局部坐标居中后，旋转 90° 的焊盘应贴合实板走线。
    c5_fp = rd_ra["footprints"][rd_ra["component_fp_uuids"]["C5"]]
    assert c5_fp["origin"] == pytest.approx([16.7323, 0.0])
    assert sorted(pad["cx"] for pad in c5_fp["pads"]) == pytest.approx([-16.73, 16.73])
    bxs = [pt[0] for pt in c5_fp["bodies"][0]]
    assert (min(bxs) + max(bxs)) / 2 == pytest.approx(0.0, abs=0.01)
    from eprj3_eco_pilot.pcb_dfm import _extract_world_smd_and_th_pads
    c5 = [p for p in _extract_world_smd_and_th_pads(p_ra) if p["designator"] == "C5"]
    assert {p["net_name"] for p in c5} == {"GND", "XCIN"}
    for pad in c5:
        endpoints = [(x, y) for t in p_ra.pcb_tracks if t.net_name == pad["net_name"]
                     for x, y in [(t.start_x, t.start_y), (t.end_x, t.end_y)]]
        assert min((x - pad["wx"]) ** 2 + (y - pad["wy"]) ** 2 for x, y in endpoints) < 0.5 ** 2


def test_p1_5_p1_7_p2_3_dfm_empty_circular_rotated_outside_lshape_and_6layer() -> None:
    """校验无板框/圆形/旋转/负宽高/混合板框、DFM-04 板外与 L 形缺口、DFM-03 破盘过孔与 6 层板识别。"""
    # 1) 纯原理图无 PCB：不再得 100 分虚假 50.8×30.48mm
    empty = ProjectModel(root_dir=Path("."), name="pure_sch")
    b_empty = extract_board_bounds(empty)
    assert b_empty["has_board_outline"] is False and b_empty["outline_fallback"] is True
    dfm_empty = run_pcb_dfm_audit(empty)
    assert dfm_empty.free_prototype_eligible is False
    assert dfm_empty.board_width_mm == 0.0 and dfm_empty.board_height_mm == 0.0
    assert dfm_empty.findings[0].severity == "HIGH"

    # 2) 127mm 圆形板框
    circ = ProjectModel(
        root_dir=Path("."),
        name="circ127",
        board_outlines=[BoardOutline(record_id="o1", path=["CIRCLE", 0, 0, 2500])],
    )
    dfm_c = run_pcb_dfm_audit(circ)
    assert dfm_c.board_width_mm == 127.0 and dfm_c.board_height_mm == 127.0
    assert dfm_c.free_prototype_eligible is False

    # 3) 旋转 90° 与负宽高矩形 + 混合矩形多边形外包络合并
    rot_b = extract_board_bounds(
        ProjectModel(
            root_dir=Path("."),
            name="rot",
            board_outlines=[BoardOutline(record_id="o1", path=["R", 0, 0, 2000, 1000, 90, 0])],
        )
    )
    assert rot_b["width"] == 1000.0 and rot_b["height"] == 2000.0

    neg_b = extract_board_bounds(
        ProjectModel(
            root_dir=Path("."),
            name="neg",
            board_outlines=[BoardOutline(record_id="o1", path=["R", 1000, 1000, -500, -400, 0, 0])],
        )
    )
    assert neg_b["width"] == 500.0 and neg_b["height"] == 400.0

    mixed_b = extract_board_bounds(
        ProjectModel(
            root_dir=Path("."),
            name="mixed",
            board_outlines=[
                BoardOutline(record_id="o1", path=["R", 0, 100, 100, 100, 0, 0]),
                BoardOutline(record_id="o2", path=[0, 0, "L", 4000, 0, "L", 4000, 3000, "L", 0, 3000, "L", 0, 0]),
            ],
        )
    )
    assert mixed_b["width"] == 4000.0 and mixed_b["height"] == 3000.0

    # 4) DFM-04 板外器件报 HIGH，L 形缺口 0.2mm 报 MEDIUM
    out_dfm = run_pcb_dfm_audit(
        ProjectModel(
            root_dir=Path("."),
            name="out",
            board_outlines=[BoardOutline(record_id="o1", path=["R", 0, 1000, 2000, 1000, 0, 0])],
            pcb_components=[PcbComponent(record_id="c1", designator="U1", x=-500.0, y=500.0)],
        )
    )
    f04_out = next(f for f in out_dfm.findings if f.rule_id == "DFM-04")
    assert f04_out.severity == "HIGH" and "U1" in f04_out.designators

    l_dfm = run_pcb_dfm_audit(
        ProjectModel(
            root_dir=Path("."),
            name="lshape",
            board_outlines=[
                BoardOutline(
                    record_id="o1",
                    path=[0, 0, "L", 2000, 0, "L", 2000, 1000, "L", 1000, 1000, "L", 1000, 2000, "L", 0, 2000, "L", 0, 0],
                )
            ],
            pcb_components=[PcbComponent(record_id="c1", designator="C1", x=992.0, y=1500.0)],
        )
    )
    f04_l = next(f for f in l_dfm.findings if f.rule_id == "DFM-04")
    assert f04_l.severity == "MEDIUM" and "C1" in f04_l.designators

    # 5) DFM-03 via_diameter=0 破盘报 CRITICAL + 6 层板准确识别
    v_dfm = run_pcb_dfm_audit(
        ProjectModel(
            root_dir=Path("."),
            name="l6",
            board_outlines=[BoardOutline(record_id="o1", path=["R", 0, 1000, 1000, 1000, 0, 0])],
            pcb_tracks=[
                PcbTrack(record_id=f"t{lid}", net_name="N", layer_id=lid, start_x=0, start_y=0, end_x=50, end_y=0, width=6)
                for lid in (1, 2, 15, 16, 17, 18)
            ],
            pcb_vias=[PcbVia(record_id="v1", net_name="GND", center_x=50, center_y=50, hole_diameter=12.0, via_diameter=0.0)],
        )
    )
    assert v_dfm.layers_count == 6
    assert v_dfm.min_annular_ring_mil == -6.0
    assert next(f for f in v_dfm.findings if f.rule_id == "DFM-03").severity == "CRITICAL"


# =============================================================================
# P0-4 & P1-1 & P1-2 & P1-5 & P1-8 & P2-1 & P2-6 & P3-2: signoff.py
# =============================================================================


def test_p0_4_resistance_and_capacitance_parsers_matrix() -> None:
    """阻容解析器全矩阵：RKM、精度/耐压后缀、无 F 简写、U+00B5 微符号、裸数值、毫欧/兆欧及防误判。"""
    r_expected = {
        "4R7": 4.7,
        "4R7Ω": 4.7,
        "2k2": 2200.0,
        "2k2Ω": 2200.0,
        "2k2 1%": 2200.0,
        "0R": 0.0,
        "0Ω": 0.0,
        "0R 1%": 0.0,
        "10M": 10e6,
        "10MΩ": 10e6,
        "10mΩ": 0.01,
        "10mR": 0.01,
        "50mR 1%": 0.05,
        "1m5": 0.0015,
        "R05": 0.05,
        "100": 100.0,
        "330": 330.0,
        "10k 1%": 10000.0,
        "10k 5%": 10000.0,
        "10kΩ 1%": 10000.0,
        "4.7k 1%": 4700.0,
        "4.7kΩ 5%": 4700.0,
        "5.1k 1%": 5100.0,
        "5.1kΩ 1% 0603": 5100.0,
        "330R 1%": 330.0,
        "330R ±5%": 330.0,
        "10k 50V": 10000.0,
        "10k 1/10W 50V": 10000.0,
    }
    for text, exp in r_expected.items():
        got = parse_resistance_ohms(text)
        assert got is not None and abs(got - exp) <= max(1e-6, exp * 1e-6), f"{text}: {got} != {exp}"

    assert parse_resistance_ohms("0603") is None
    assert parse_resistance_ohms("100nF 50V") is None
    assert parse_resistance_ohms("10MHz") is None

    c_expected = {
        "0.1uF": 100e-9,
        "0.1\u00b5F": 100e-9,
        "0.1\u03bcF": 100e-9,
        "100nF": 100e-9,
        "100n": 100e-9,
        "100p": 100e-12,
        "22p": 22e-12,
        "0.1u": 100e-9,
        "10u": 10e-6,
        "4u7": 4.7e-6,
        "2n2": 2.2e-9,
        "100nF 50V": 100e-9,
        "0.1uF 16V": 100e-9,
        "100nF X7R 50V": 100e-9,
        "20pF C0G 50V": 20e-12,
        "10uF 10%": 10e-6,
        "10uF/16V": 10e-6,
        "100nF ±10% 50V": 100e-9,
    }
    for text, exp in c_expected.items():
        got = parse_capacitance_farads(text)
        assert got is not None and abs(got - exp) <= exp * 1e-6, f"{text}: {got} != {exp}"

    assert parse_capacitance_farads("10uH") is None
    assert parse_capacitance_farads("10kΩ") is None


def test_p1_1_p1_2_p1_8_p2_1_p2_6_signoff_rules_and_cost_guardrails() -> None:
    """验证 SIGNOFF-01~10 拓扑方向性、+3V3 防误杀、封装严匹、耐压/容差护栏、纯原理图降级与多 Part 去重。"""
    # 1) SIGNOFF-05: LED 接 +3V3 不再误伤同轨 10Ω 滤波电阻
    p_led = ProjectModel(
        root_dir=Path("."),
        name="led_3v3",
        sch_components=[
            SchComponent(record_id="c1", designator="LED1", value="Red", lcsc_part="C2286", jlcpcb_part_class="Basic Part"),
            SchComponent(record_id="c2", designator="R1", value="1kΩ", footprint_name="0603", lcsc_part="C21190", jlcpcb_part_class="Basic Part"),
            SchComponent(record_id="c3", designator="R2", value="10Ω", footprint_name="0603", lcsc_part="C22859", jlcpcb_part_class="Basic Part"),
        ],
        nets=["+3V3", "LED_K", "AVDD", "GND"],
        pad_nets=[
            PadNetRef(component_id="p1", designator="LED1", pad_num="1", pad_elem_id="e1", net_name="+3V3"),
            PadNetRef(component_id="p1", designator="LED1", pad_num="2", pad_elem_id="e2", net_name="LED_K"),
            PadNetRef(component_id="p2", designator="R1", pad_num="1", pad_elem_id="e3", net_name="LED_K"),
            PadNetRef(component_id="p2", designator="R1", pad_num="2", pad_elem_id="e4", net_name="GND"),
            PadNetRef(component_id="p3", designator="R2", pad_num="1", pad_elem_id="e5", net_name="+3V3"),
            PadNetRef(component_id="p3", designator="R2", pad_num="2", pad_elem_id="e6", net_name="AVDD"),
        ],
    )
    f05 = next(f for f in run_hardware_signoff(p_led).findings if f.rule_id == "SIGNOFF-05")
    assert f05.severity == "PASS" and f05.designators == ["R1"]

    # 2) SIGNOFF-01: CC2 上拉到 5V 报 CRITICAL；5.1k 1% 正常通过
    p_cc = ProjectModel(
        root_dir=Path("."),
        name="cc_dir",
        sch_components=[
            SchComponent(record_id="c1", designator="R1", value="5.1k 1%", footprint_name="0805", lcsc_part="C100", jlcpcb_part_class="Basic Part"),
            SchComponent(record_id="c2", designator="R2", value="5.1kΩ", footprint_name="0603", lcsc_part="C23186", jlcpcb_part_class="Basic Part"),
        ],
        nets=["CC1", "CC2", "5V", "GND"],
        pad_nets=[
            PadNetRef(component_id="p1", designator="R1", pad_num="1", pad_elem_id="e1", net_name="CC1"),
            PadNetRef(component_id="p1", designator="R1", pad_num="2", pad_elem_id="e2", net_name="GND"),
            PadNetRef(component_id="p2", designator="R2", pad_num="1", pad_elem_id="e3", net_name="CC2"),
            PadNetRef(component_id="p2", designator="R2", pad_num="2", pad_elem_id="e4", net_name="5V"),
        ],
    )
    f01 = next(f for f in run_hardware_signoff(p_cc).findings if f.rule_id == "SIGNOFF-01")
    assert f01.severity == "CRITICAL" and f01.designators == ["R2"]

    # 3) SIGNOFF-02: 0402 PROG 替换为 0402 C25900（而非 0603 C23162）
    p_tp = ProjectModel(
        root_dir=Path("."),
        name="tp0402",
        sch_components=[
            SchComponent(record_id="c1", designator="U1", value="TP4056", lcsc_part="C16581", jlcpcb_part_class="Basic Part"),
            SchComponent(record_id="c2", designator="R_PROG", value="510Ω", footprint_name="0402", lcsc_part="C25123", jlcpcb_part_class="Basic Part"),
        ],
        nets=["CHG_PROG", "GND"],
        pad_nets=[
            PadNetRef(component_id="p1", designator="U1", pad_num="2", pad_elem_id="e1", net_name="CHG_PROG"),
            PadNetRef(component_id="p2", designator="R_PROG", pad_num="1", pad_elem_id="e2", net_name="CHG_PROG"),
            PadNetRef(component_id="p2", designator="R_PROG", pad_num="2", pad_elem_id="e3", net_name="GND"),
        ],
    )
    f02 = next(f for f in run_hardware_signoff(p_tp).findings if f.rule_id == "SIGNOFF-02")
    assert f02.severity == "CRITICAL"
    assert f02.auto_fixes[0].updates["Supplier Part"] == "C25900"

    # 4) SIGNOFF-03: BAT_N 与小写 gnd 经 0Ω 桥接必须报 CRITICAL
    p_bat = ProjectModel(
        root_dir=Path("."),
        name="bat_bridge",
        sch_components=[
            SchComponent(record_id="c1", designator="R0", value="0R", lcsc_part="C21189", jlcpcb_part_class="Basic Part"),
        ],
        nets=["BAT_N", "gnd"],
        pad_nets=[
            PadNetRef(component_id="p1", designator="R0", pad_num="1", pad_elem_id="e1", net_name="BAT_N"),
            PadNetRef(component_id="p1", designator="R0", pad_num="2", pad_elem_id="e2", net_name="gnd"),
        ],
    )
    f03 = next(f for f in run_hardware_signoff(p_bat).findings if f.rule_id == "SIGNOFF-03")
    assert f03.severity == "CRITICAL" and "R0" in f03.designators

    # 5) SIGNOFF-04 & 08: I2C 下拉到 GND 报缺上拉；晶振双电容同脚报 MEDIUM
    p_bus = ProjectModel(
        root_dir=Path("."),
        name="i2c_xtal",
        sch_components=[
            SchComponent(record_id="c1", designator="R1", value="4.7kΩ", lcsc_part="C23162", jlcpcb_part_class="Basic Part"),
            SchComponent(record_id="c2", designator="R2", value="4.7kΩ 1%", lcsc_part="C23162", jlcpcb_part_class="Basic Part"),
            SchComponent(record_id="c3", designator="Y1", value="8MHz", lcsc_part="C1", jlcpcb_part_class="Basic Part"),
            SchComponent(record_id="c4", designator="C1", value="20pF", lcsc_part="C1554", jlcpcb_part_class="Basic Part"),
            SchComponent(record_id="c5", designator="C2", value="20pF", lcsc_part="C1554", jlcpcb_part_class="Basic Part"),
        ],
        nets=["I2C_SDA", "I2C_SCL", "XTAL_IN", "XTAL_OUT", "GND", "3V3"],
        pad_nets=[
            PadNetRef(component_id="p1", designator="R1", pad_num="1", pad_elem_id="e1", net_name="I2C_SDA"),
            PadNetRef(component_id="p1", designator="R1", pad_num="2", pad_elem_id="e2", net_name="GND"),
            PadNetRef(component_id="p2", designator="R2", pad_num="1", pad_elem_id="e3", net_name="I2C_SCL"),
            PadNetRef(component_id="p2", designator="R2", pad_num="2", pad_elem_id="e4", net_name="3V3"),
            PadNetRef(component_id="p3", designator="Y1", pad_num="1", pad_elem_id="e5", net_name="XTAL_IN"),
            PadNetRef(component_id="p3", designator="Y1", pad_num="3", pad_elem_id="e6", net_name="XTAL_OUT"),
            PadNetRef(component_id="p4", designator="C1", pad_num="1", pad_elem_id="e7", net_name="XTAL_IN"),
            PadNetRef(component_id="p4", designator="C1", pad_num="2", pad_elem_id="e8", net_name="GND"),
            PadNetRef(component_id="p5", designator="C2", pad_num="1", pad_elem_id="e9", net_name="XTAL_IN"),
            PadNetRef(component_id="p5", designator="C2", pad_num="2", pad_elem_id="e10", net_name="GND"),
        ],
    )
    rep_bus = run_hardware_signoff(p_bus)
    f04 = next(f for f in rep_bus.findings if f.rule_id == "SIGNOFF-04")
    f08 = next(f for f in rep_bus.findings if f.rule_id == "SIGNOFF-08")
    assert f04.severity == "HIGH" and f04.nets == ["I2C_SDA"]
    assert f08.severity == "MEDIUM" and f08.designators == ["Y1"]

    # 6) SIGNOFF-10: 阻止 25V 电容降级为 6.3V、阻止 4.99kΩ 0.1% 换 5.1kΩ 1%、同料号合并只收一次 ¥20
    p_cost = ProjectModel(
        root_dir=Path("."),
        name="cost_guard",
        sch_components=[
            SchComponent(record_id="c1", designator="C1", value="22uF", footprint_name="0603", lcsc_part="C999001", manufacturer_part="22uF_25V_X5R", jlcpcb_part_class="Extended Part"),
            SchComponent(record_id="c2", designator="R1", value="4.99kΩ", footprint_name="0603", lcsc_part="C999002", manufacturer_part="0603_4.99K_0.1%", jlcpcb_part_class="Extended Part"),
            SchComponent(record_id="c3", designator="R2", value="10k", footprint_name="0603", lcsc_part="C999003", manufacturer_part="MFR10K", jlcpcb_part_class="Extended Part"),
            SchComponent(record_id="c4", designator="R3", value="10kΩ", footprint_name="0603", lcsc_part="C999003", manufacturer_part="MFR10K", jlcpcb_part_class="Extended Part"),
            SchComponent(record_id="c5", designator="R0", value="0R", footprint_name="0603", lcsc_part="C999004", jlcpcb_part_class="Extended Part"),
        ],
    )
    rep_cost = run_hardware_signoff(p_cost)
    assert rep_cost.extended_fee_before_rmb == 80.0
    opt_des = [tuple(o.designators) for o in rep_cost.cost_optimizations]
    assert ("R2", "R3") in opt_des
    assert ("R0",) in opt_des
    assert all("C1" not in o.designators and "R1" not in o.designators for o in rep_cost.cost_optimizations)
    assert find_basic_part("R", 4990.0, "0603") is None

    # 7) 纯原理图无 PCB (pad_nets=[]) 不触发拓扑假 CRITICAL/HIGH，且 CON1 不算去耦电容
    p_pure = ProjectModel(
        root_dir=Path("."),
        name="pure_sch",
        sch_components=[
            SchComponent(record_id="c1", designator="U1", value="STM32", lcsc_part=None),
            SchComponent(record_id="c2", designator="CON1", value="100nF", lcsc_part="C1", jlcpcb_part_class="Basic Part"),
        ],
        nets=["CC1", "CC2", "I2C_SDA", "NRST"],
        pad_nets=[],
    )
    rep_pure = run_hardware_signoff(p_pure)
    assert rep_pure.critical_count == 0
    assert next(f for f in rep_pure.findings if f.rule_id == "SIGNOFF-06").severity == "HIGH"
    assert next(f for f in rep_pure.findings if f.rule_id == "SIGNOFF-09").designators == ["U1"]

    # 8) 真板 RA6E2 多 Part 去重与 USB1 排除
    rep_ra = run_hardware_signoff(load_project(RA6E2_DIR))
    f06_ra = next(f for f in rep_ra.findings if f.rule_id == "SIGNOFF-06")
    f09_ra = next(f for f in rep_ra.findings if f.rule_id == "SIGNOFF-09")
    assert "含 1 颗有源芯片" in f06_ra.detail
    assert "35 颗物理器件" in f09_ra.detail


# =============================================================================
# P1-3 & P1-9 & P2-4 & P2-5 & P0-5: diff.py / graph.py / snapshot.py
# =============================================================================


def test_p1_3_p1_9_p2_4_p2_5_multipart_diff_dup_pcb_nested_outline_and_locks(tmp_path: Path) -> None:
    """多 Part 写回+Diff 联动、重复 PCB 位号违例检出、嵌套板框容差、铜皮过孔锁、角度归一化与自定义电源网。"""
    # 1) 真板 RA6E2 多 Part U1 同步写回全部 4 Part 且 compute_eco_diff 精确捕获
    ra_copy = tmp_path / "ra6e2_u1"
    shutil.copytree(RA6E2_DIR, ra_copy)
    before_ra = load_project(ra_copy)
    update_component_attrs_in_sch(ra_copy, "U1", {"Value": "R7FA6E2_V28", "Supplier Part": "C999888"})
    after_ra = load_project(ra_copy)
    u1_parts = [c for c in after_ra.sch_components if c.designator == "U1"]
    assert len(u1_parts) == 4
    assert all(c.value == "R7FA6E2_V28" and c.lcsc_part == "C999888" for c in u1_parts)
    diff_ra = compute_eco_diff(before_ra, after_ra)
    assert any(m.designator == "U1" and "value" in m.changes for m in diff_ra.modified_components)

    # 2) 重复 PCB 位号 H1 首颗移动 500 mil 必须被约束锁与 Diff 捕获
    b_dup = ProjectModel(
        root_dir=Path("."),
        name="dup",
        pcb_components=[
            PcbComponent(record_id="c1", designator="H1", x=100.0, y=100.0),
            PcbComponent(record_id="c2", designator="H1", x=900.0, y=900.0),
        ],
    )
    a_dup = b_dup.model_copy(deep=True)
    a_dup.pcb_components[0].x = 600.0
    diff_dup = compute_eco_diff(b_dup, a_dup, ConstraintLock(locked_designators=["H1"]))
    assert len(diff_dup.lock_violations) == 1 and diff_dup.lock_violations[0].delta_mil == 500.0
    assert len(diff_dup.moved_pcb_components) == 1 and diff_dup.moved_pcb_components[0].delta_mil == 500.0

    # 3) 嵌套 2D 板框容差内 (0.0001 <= 0.001) 不误报
    b_nest = ProjectModel(root_dir=Path("."), name="n", board_outlines=[BoardOutline(record_id="o1", path=[[0.0, 0.0, 1000.0, 0.0]])])
    a_nest = ProjectModel(root_dir=Path("."), name="n", board_outlines=[BoardOutline(record_id="o1", path=[[0.0, 0.0, 1000.0001, 0.0]])])
    assert verify_constraint_locks(b_nest, a_nest, ConstraintLock(lock_board_outline=True, tolerance_mil=0.001)) == []

    # 4) 0° -> 360° 角度归一化不误报位移
    b_ang = ProjectModel(root_dir=Path("."), name="a", pcb_components=[PcbComponent(record_id="c1", designator="R1", angle=0.0)])
    a_ang = ProjectModel(root_dir=Path("."), name="a", pcb_components=[PcbComponent(record_id="c1", designator="R1", angle=360.0)])
    assert compute_eco_diff(b_ang, a_ang, ConstraintLock(locked_designators=["R1"])).moved_pcb_components == []

    # 5) lock_copper_for_unlocked_nets 检出原位走线篡改与过孔删除
    b_cu = ProjectModel(
        root_dir=Path("."),
        name="cu",
        pcb_tracks=[PcbTrack(record_id="t1", net_name="S1", layer_id=1, start_x=0, start_y=0, end_x=100, end_y=0, width=10)],
        pcb_vias=[PcbVia(record_id="v1", net_name="S1", center_x=50, center_y=0, hole_diameter=12, via_diameter=24)],
    )
    a_cu = ProjectModel(
        root_dir=Path("."),
        name="cu",
        pcb_tracks=[PcbTrack(record_id="t1", net_name="GND", layer_id=2, start_x=9, start_y=9, end_x=99, end_y=99, width=20)],
        pcb_vias=[],
    )
    cu_viols = verify_constraint_locks(b_cu, a_cu, ConstraintLock(lock_copper_for_unlocked_nets=True))
    assert {v.kind for v in cu_viols} == {"copper_tracks_changed", "copper_vias_changed"}

    # 6) 自定义小写 global_power_nets 正常隔离 GND
    p_pwr = ProjectModel(
        root_dir=Path("."),
        name="pwr",
        pcb_components=[PcbComponent(record_id="c1", designator="R1"), PcbComponent(record_id="c2", designator="R2")],
        nets=["GND"],
        pad_nets=[
            PadNetRef(component_id="c1", designator="R1", pad_num="1", pad_elem_id="e1", net_name="GND"),
            PadNetRef(component_id="c2", designator="R2", pad_num="1", pad_elem_id="e2", net_name="GND"),
        ],
    )
    imp = compute_impact_subgraph(p_pwr, ["R1"], hops=1, ignore_power_nets=True, global_power_nets=frozenset({"gnd"}))
    assert imp.ignored_global_nets == ["GND"] and imp.affected_designators == ["R1"]


def test_p0_5_snapshot_guards_keyboard_interrupt_and_windows_lock_safety(tmp_path: Path) -> None:
    """快照根目录防自包含、KeyboardInterrupt 正常回滚、Windows 锁文件不毁盘、连续快照不撞名。"""
    p_in = tmp_path / "proj_in"
    p_in.mkdir()
    (p_in / "a.txt").write_text("v1", encoding="utf-8")

    # 1) snapshot_root 位于工程内部立即抛 ValueError
    with pytest.raises(ValueError, match="不能位于工程目录内部"):
        SnapshotManager(snapshot_root=p_in / ".inner").create_snapshot(p_in)

    # 2) 连续快照带随机后缀不撞名
    mgr = SnapshotManager(snapshot_root=tmp_path / "snaps")
    s1 = mgr.create_snapshot(p_in, label="fast")
    s2 = mgr.create_snapshot(p_in, label="fast")
    assert s1 != s2 and s1.is_dir() and s2.is_dir()

    # 3) KeyboardInterrupt 触发完整回滚并原样重抛
    p_kb = tmp_path / "proj_kb"
    p_kb.mkdir()
    (p_kb / "board.txt").write_text("ORIGINAL", encoding="utf-8")
    with pytest.raises(KeyboardInterrupt):
        with eco_transaction(p_kb, snapshot_root=tmp_path / "snaps_kb"):
            (p_kb / "board.txt").write_text("DIRTY", encoding="utf-8")
            raise KeyboardInterrupt("ctrl-c")
    assert (p_kb / "board.txt").read_text(encoding="utf-8") == "ORIGINAL"

    # 4) Windows 单文件句柄占用时不毁盘：关键文件必须完整恢复而非被 rmtree 删空
    p_lock = tmp_path / "proj_lock"
    p_lock.mkdir()
    (p_lock / "a_critical.eprj3").write_text("KEEP_ME", encoding="utf-8")
    (p_lock / "z_locked.tmp").write_text("LOCKED", encoding="utf-8")
    snap_lock = mgr.create_snapshot(p_lock, label="winlock")
    (p_lock / "a_critical.eprj3").write_text("CORRUPTED", encoding="utf-8")
    (p_lock / "extra_junk.tmp").write_text("DELETE_ME", encoding="utf-8")
    with open(p_lock / "z_locked.tmp", "rb"):
        try:
            mgr.restore_snapshot(snap_lock, p_lock)
        except PermissionError:
            pass
    assert (p_lock / "a_critical.eprj3").exists()
    assert (p_lock / "a_critical.eprj3").read_text(encoding="utf-8") == "KEEP_ME"
    assert not (p_lock / "extra_junk.tmp").exists()
