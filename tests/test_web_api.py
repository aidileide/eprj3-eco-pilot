"""EPRJ3-ECO-Pilot Studio v2.4 FastAPI 路由、官方查看器归档与 SSE 实时推送集成测试。"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from eprj3_eco_pilot.web import create_app


def test_web_studio_v22_viewer_five_boards_and_local_inspect(tmp_path: Path) -> None:
    """验证 Studio v2.2 首页、官方查看器、ZIP 打包、本机工程加载以及 5 块独立真板接口。"""
    app = create_app(work_root=tmp_path / "studio_work")
    client = TestClient(app)

    res_idx = client.get("/")
    assert res_idx.status_code == 200
    assert "EPRJ3-ECO-Pilot Studio" in res_idx.text

    res_vendor = client.get("/vendor/easyeda-viewer.html")
    assert res_vendor.status_code == 200
    assert "easyedaViewer" in res_vendor.text

    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    health_data = res_health.json()
    assert health_data["version"] == "2.7.0"
    assert health_data["cases_count"] == 8
    assert health_data["viewer_available"] is True
    if health_data["lceda_available"]:
        assert "error" not in (health_data.get("lceda_doctor") or {})

    res_cases = client.get("/api/cases")
    assert res_cases.status_code == 200
    cases = res_cases.json()["cases"]
    assert [c["case_id"] for c in cases] == [
        "case6-indusdrive-4layer-power",
        "case7-edgesense-s3-4layer-pd",
        "case0-tapeout-rescue-autoheal",
        "case1-ra6e2-mcu-devboard",
        "case2-official-eprj3-rollback",
        "case3-kicad-migrated-audit",
        "case4-4layer-294part-audit",
        "case5-agent-semantic-eco",
    ]

    # 校验 Case 1 (官方 RA6E2 开发板) 几何与归档 ZIP
    ov1 = client.get("/api/project/overview?case_id=case1-ra6e2-mcu-devboard").json()
    assert ov1["sch_parts_count"] == 35
    assert ov1["pcb_parts_count"] == 35
    assert ov1["tracks_count"] == 485
    assert ov1["primary_pcb_file"] == "pcb/PCB1.epcb2"
    rd1 = ov1["render_data"]
    assert len(rd1["footprints"]) >= 12
    assert len(rd1["tracks_detailed"].get("1", [])) + len(rd1["tracks_detailed"].get("2", [])) == 485

    res_zip = client.get("/api/project/archive.zip?case_id=case1-ra6e2-mcu-devboard")
    assert res_zip.status_code == 200
    assert res_zip.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(res_zip.content)) as zf:
        znames = zf.namelist()
        assert any(n.endswith("RA6E2.eprj3") for n in znames)
        assert any(n.endswith("PCB1.epcb2") for n in znames)

    # 校验 Case 4 (294 器件 4 层板) 大板坐标、BOM 与 4 层真实几何（已剔除 body_is_empty 幽灵占位）
    ov4 = client.get("/api/project/overview?case_id=case4-4layer-294part-audit").json()
    assert ov4["sch_parts_count"] == 294
    assert ov4["pcb_parts_count"] == 295
    assert ov4["bounds"]["y_min"] == -1950.0
    assert ov4["bounds"]["y_max"] == 0.0
    assert ov4["layers_count"] == 4
    assert ov4["bom"]["extended_part_refs"] == 264
    assert sum(len(v) for v in ov4["render_data"]["tracks_detailed"].values()) == 2475

    # 实时影响子图重计算接口与本机任意目录加载接口
    imp = client.get("/api/project/impact?case_id=case4-4layer-294part-audit&targets=R1&hops=1").json()
    assert imp["impact"]["affected_designators"] == ["J1", "R1"]
    assert len(imp["constraint_lock"]["locked_designators"]) == 294

    clean_555 = Path(__file__).resolve().parents[1] / "examples" / "_fixtures" / "breath555-clean"
    loc = client.post("/api/project/inspect-local", json={"project_dir": str(clean_555)})
    assert loc.status_code == 200
    assert loc.json()["sch_parts"] == 40
    assert loc.json()["health_score"] == 100

    bad_loc = client.post("/api/project/inspect-local", json={"project_dir": str(tmp_path / "missing_dir")})
    assert bad_loc.status_code == 404

    # 多模型厂商清单与评测数据接口
    prov = client.get("/api/providers").json()
    assert len(prov["providers"]) == 14
    assert any(p["id"] == "scnet" for p in prov["providers"])
    assert all("default_base_url" in p and "has_env_url" in p for p in prov["providers"])
    assert client.get("/api/benchmark").status_code == 200


def test_web_studio_eco_run_and_sse_stream(tmp_path: Path) -> None:
    """验证同步 /api/eco/run 官方板回滚保护与 /api/eco/stream Case 0 自愈 SSE 事件流。"""
    app = create_app(work_root=tmp_path / "studio_work")
    client = TestClient(app)

    # 1) Case 2 (官方 eprj3-example) 同步接口应触发锁拦截并返回 ROLLED_BACK
    res_rb = client.post(
        "/api/eco/run",
        json={
            "case_id": "case2-official-eprj3-rollback",
            "instruction": "危险测试指令：强行向右移动 L1 +45 mil 并缩窄板框宽度 -120 mil",
            "target_designators": ["L1"],
            "hops": 1,
            "provider": "deterministic",
            "live_eda": False,
        },
    )
    assert res_rb.status_code == 200
    rb_data = res_rb.json()
    assert rb_data["status"] == "ROLLED_BACK"
    assert rb_data["rollback_verified"] is True

    # 2) Case 0 SSE 实时流接口应完整输出 agent_event 与自愈后 100/100 result
    so0 = client.get("/api/project/signoff?case_id=case0-tapeout-rescue-autoheal").json()
    assert so0["health_score"] == 27
    assert so0["critical_count"] == 3
    assert so0["total_potential_savings_rmb"] == 80.0

    events_seen: list[str] = []
    final_result = None
    with client.stream(
        "POST",
        "/api/eco/stream",
        json={
            "case_id": "case0-tapeout-rescue-autoheal",
            "instruction": "投产前排雷与成本自愈：检出全部传统 DRC 漏报的致命设计雷并把扩展库阻容自动平替为嘉立创基础库",
            "target_designators": ["R1", "R2", "R3", "R9"],
            "hops": 1,
            "provider": "deterministic",
            "live_eda": False,
        },
    ) as resp:
        assert resp.status_code == 200
        cur_ev = ""
        for line in resp.iter_lines():
            if line.startswith("event:"):
                cur_ev = line.split(":", 1)[1].strip()
                events_seen.append(cur_ev)
            elif line.startswith("data:") and cur_ev == "result":
                final_result = json.loads(line.split(":", 1)[1].strip())

    assert "agent_event" in events_seen
    assert "result" in events_seen
    assert final_result is not None
    assert final_result["status"] == "PASSED"
    assert final_result["signoff_after"]["health_score"] == 100
    assert final_result["signoff_after"]["critical_count"] == 0
    assert final_result["bom_after"]["estimated_extended_fee_rmb"] == 160.0
