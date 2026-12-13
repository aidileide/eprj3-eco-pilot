"""Keep raw drawing documents local to one Studio load."""

from pathlib import Path
from shutil import copytree

import pytest
from fastapi.testclient import TestClient

from eprj3_eco_pilot import parser
from eprj3_eco_pilot.web import pcb_geometry, server


BOARD = Path(__file__).resolve().parents[1] / "eval" / "LoadTap-verified"


@pytest.mark.parametrize("inspect_first", [True, False])
def test_one_pcb_read_per_revision(tmp_path, monkeypatch, inspect_first):
    folder = copytree(BOARD, tmp_path / "board")
    project = parser.load_project(folder)
    expected = pcb_geometry.extract_pcb_render_data(project)
    params = {"project_dir": str(folder)}
    reads = []
    parse = parser.parse_container_file

    def counted(path):
        if path.suffix == ".epcb2":
            reads.append(path)
        return parse(path)

    monkeypatch.setattr(parser, "parse_container_file", counted)
    monkeypatch.setattr(pcb_geometry, "parse_container_file", counted)
    with TestClient(server.create_app(work_root=tmp_path / "studio")) as client:
        if inspect_first:
            assert client.post("/api/project/inspect-local", json=params).status_code == 200
        for _ in range(2):
            response = client.get("/api/project/overview", params=params)
            assert response.status_code == 200
            assert response.json()["render_data"] == expected
        assert reads == project.pcb_files
        # 修改本地副本的文件长度，确保即使时间戳分辨率低也会重建缓存。
        with project.pcb_files[0].open("ab") as output:
            output.write(b"\n")
        refreshed = client.get("/api/project/overview", params=params)
        assert refreshed.json()["render_data"] == expected
        assert reads == project.pcb_files * 2


def test_documents_stay_out_of_serialized_project_and_survive_source_removal(tmp_path):
    folder = copytree(BOARD, tmp_path / "board")
    project, docs = parser.load_project_with_pcb_documents(folder)
    assert docs
    assert project == parser.load_project(folder)
    expected = pcb_geometry.extract_pcb_render_data(project)
    project.pcb_files[0].rename(folder / "offline.bak")
    assert pcb_geometry.extract_pcb_render_data(project, docs=docs) == expected


def test_schematic_only_needs_no_extra_parse(tmp_path):
    (tmp_path / "only.eprj3").write_text("{}", encoding="utf-8")
    project, docs = parser.load_project_with_pcb_documents(tmp_path)
    assert not docs
    assert pcb_geometry.extract_pcb_render_data(project, docs=docs) == pcb_geometry.extract_pcb_render_data(project)
