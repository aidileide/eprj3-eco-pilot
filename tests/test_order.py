"""目标改版、材料预检与副本回读的回归用例。"""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from eprj3_eco_pilot.export_pack import material_review, generate_signoff_html_report
from eprj3_eco_pilot.parser import load_project
from eprj3_eco_pilot.web.server import create_app

EVAL = Path(__file__).resolve().parents[1] / "eval"
SOURCE = EVAL / "LoadTap-checked"


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with TestClient(create_app(work_root=tmp_path_factory.mktemp("web"))) as api:
        yield api


def test_order_assets(client):
    assert "order.js" in client.get("/").text
    for name in ("order.js", "order.css"):
        res = client.get("/studio/" + name)
        assert res.status_code == 200 and "order" in res.text


def test_export_preflight(client):
    opts = dict(project_dir=str(SOURCE))
    state = client.get("/api/project/overview", params=opts).json()
    missing = state["material_review"]["missing_codes"]
    assert set(missing) == {"J11", "J23", "R26", "R45", "R81"}
    assert set(state["material_review"]["unknown_packages"]) == set(missing)
    report = client.get("/api/project/export/report.html", params=opts).text
    assert "下单前需核对物料" in report and "5 个位号" in report


def test_report_follows_component_data():
    project = load_project(SOURCE)
    for c in project.sch_components:
        if c.designator:
            c.lcsc_part, c.footprint_name = "C12345", "0603"
    assert material_review(project) == {"missing_codes": [], "unknown_packages": []}
    assert "下单前需核对物料" not in generate_signoff_html_report(project)


@pytest.mark.parametrize("board,ns,decision", [
    ("LoadTap-checked", 500, "no_solution"),
    ("LoadTap-checked", 600, "propose"),
    ("LoadTap-verified", 600, "keep"),
])
def test_order_constraints(client, board, ns, decision):
    resp = client.post("/api/project/divider/adc", json=dict(
        project_dir=str(EVAL / board), tap="MON_OUT", load_ref="R45", bits=12, vin=5,
        target=2, percent=2, reference_v=3.3, sample_pf=12, switch_ohm=1000, acquisition_ns=ns))
    assert resp.status_code == 200
    q = resp.json()
    assert q["decision"] == decision
    if decision == "propose":
        assert q["feasible"] == 1 and not q["unchecked_refs"]
        assert (q["candidate"]["designator"], q["candidate"]["ohm"]) == ("R81", 9100)
    elif decision == "keep":
        assert q["current"]["output_v"] == pytest.approx(1.986755)


def test_dnp_not_exported_but_documented():
    from eprj3_eco_pilot.export_pack import generate_jlcpcb_bom_csv, generate_jlcpcb_cpl_csv

    board = load_project(SOURCE)
    r45 = next(p for p in board.sch_components if p.designator == "R45")
    r45.not_fitted = True
    assert "R45" not in generate_jlcpcb_bom_csv(board)
    assert "R45" not in generate_jlcpcb_cpl_csv(board)
    assert "R45" not in material_review(board)["missing_codes"]
    assert "不装配，已从 BOM 和 CPL 排除　R45" in generate_signoff_html_report(board)
    assert any(p.designator == "R45" for p in board.pcb_components)


def test_multipart_requires_unanimous_dnp():
    from eprj3_eco_pilot.export_pack import generate_jlcpcb_bom_csv, generate_jlcpcb_cpl_csv

    board = load_project(SOURCE)
    item = next(p for p in board.sch_components if p.designator == "R26")
    board.sch_components.insert(0, item.model_copy(update={"not_fitted": True}))
    assert generate_jlcpcb_bom_csv(board).count("R26") == 1
    assert generate_jlcpcb_cpl_csv(board).count("R26") == 1
