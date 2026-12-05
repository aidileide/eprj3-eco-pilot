"""EPRJ3-ECO-Pilot Studio FastAPI 路由与 SSE 实时推送集成测试。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from eprj3_eco_pilot.web import create_app


def test_web_studio_overview_impact_and_cases(tmp_path: Path) -> None:
    """验证 Studio 首页、健康检查、三大用例、2D PCB 坐标以及 4 层板子图切片接口。"""
    app = create_app(work_root=tmp_path / "studio_work")
    client = TestClient(app)

    res_idx = client.get("/")
    assert res_idx.status_code == 200
    assert "EPRJ3-ECO-Pilot Studio" in res_idx.text

    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    health_data = res_health.json()
    assert health_data["cases_count"] == 4
    if health_data["lceda_available"]:
        assert "error" not in (health_data.get("lceda_doctor") or {})

    res_cases = client.get("/api/cases")
    assert res_cases.status_code == 200
    cases = res_cases.json()["cases"]
    assert [c["case_id"] for c in cases] == [
        "case0-tapeout-rescue-autoheal",
        "case1-breath555-charge-eco",
        "case2-breath555-unsafe-rollback",
        "case3-4layer-294part-audit",
    ]

    # 校验 Case 1 (40 器件 555) 板框 Y-up 换算与真实物理封装几何
    ov1 = client.get("/api/project/overview?case_id=case1-breath555-charge-eco").json()
    assert ov1["sch_parts_count"] == 40
    assert ov1["pcb_parts_count"] == 40
    assert ov1["bounds"]["y_min"] == 0.0
    assert ov1["bounds"]["y_max"] == 1260.0
    assert ov1["bounds"]["width"] == 2677.0
    rd1 = ov1["render_data"]
    assert len(rd1["footprints"]) >= 10
    assert sum(len(fp["pads"]) for fp in rd1["footprints"].values()) > 50
    assert any(s["text"] == "BREATH-555" for s in rd1["strings"])
    assert len(rd1["tracks_detailed"].get("1", [])) >= 100

    # 校验 Case 3 (294 器件 4 层板) 大板坐标、BOM 与 4 层真实几何
    ov3 = client.get("/api/project/overview?case_id=case3-4layer-294part-audit").json()
    assert ov3["sch_parts_count"] == 294
    assert ov3["pcb_parts_count"] == 301
    assert ov3["bounds"]["y_min"] == -1950.0
    assert ov3["bounds"]["y_max"] == 0.0
    assert ov3["bom"]["extended_part_refs"] == 264
    rd3 = ov3["render_data"]
    assert len(rd3["footprints"]) >= 12
    assert len(rd3["component_fp_uuids"]) >= 290
    assert sum(len(v) for v in rd3["tracks_detailed"].values()) == 2475

    # 实时影响子图重计算接口
    imp = client.get("/api/project/impact?case_id=case3-4layer-294part-audit&targets=R1&hops=1").json()
    assert imp["impact"]["affected_designators"] == ["J1", "R1"]
    assert len(imp["constraint_lock"]["locked_designators"]) == 300

    # 12 厂商与评测数据接口
    prov = client.get("/api/providers").json()
    assert len(prov["providers"]) >= 12
    assert client.get("/api/benchmark").status_code == 200


def test_web_studio_eco_run_and_sse_stream(tmp_path: Path) -> None:
    """验证同步 /api/eco/run 回滚保护与 /api/eco/stream SSE 事件推流。"""
    app = create_app(work_root=tmp_path / "studio_work")
    client = TestClient(app)

    # 1) Case 2 同步接口应触发锁拦截并返回 ROLLED_BACK
    res_rb = client.post(
        "/api/eco/run",
        json={
            "case_id": "case2-breath555-unsafe-rollback",
            "instruction": "危险测试指令：强行向右移动 J1 +45 mil 并缩窄板框宽度 -120 mil",
            "target_designators": ["J1"],
            "hops": 1,
            "provider": "deterministic",
            "live_eda": False,
        },
    )
    assert res_rb.status_code == 200
    rb_data = res_rb.json()
    assert rb_data["status"] == "ROLLED_BACK"
    assert rb_data["rollback_verified"] is True

    # 2) Case 0 SSE 实时流接口应完整输出 agent_event 与自愈后 100/100 result，且 /api/project/signoff 返回 3 致命雷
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
