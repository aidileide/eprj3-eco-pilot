"""Checks for Studio transfers on the loopback service."""

from zipfile import ZipFile
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from eprj3_eco_pilot.web import server


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    with TestClient(server.create_app(work_root=tmp_path_factory.mktemp("studio"))) as tc:
        yield tc


@pytest.mark.parametrize("path", [
    "/", "/studio/review.js", "/studio/studio.css", "/studio/three.module.min.js",
    "/vendor/easyeda-viewer.html", "/api/project/overview?case_id=case0-tapeout-rescue-autoheal",
])
def test_gzip_payload_and_revalidation(client, path):
    plain = client.get(path, headers={"Accept-Encoding": "identity"})
    zipped = client.get(path, headers={"Accept-Encoding": "gzip"})
    assert plain.status_code == zipped.status_code == 200
    assert "content-encoding" not in plain.headers
    assert zipped.headers["content-encoding"] == "gzip"
    assert "accept-encoding" in zipped.headers["vary"].lower()
    assert int(zipped.headers["content-length"]) < len(plain.content)
    assert plain.content == zipped.content
    if path.startswith("/api/"):
        assert "etag" not in zipped.headers
        return
    etag = plain.headers["etag"]
    assert etag == zipped.headers["etag"] and etag.startswith('W/"')
    assert plain.headers["cache-control"] == "no-cache"
    cached = client.get(path, headers={"If-None-Match": '"old", ' + etag})
    assert cached.status_code == 304 and not cached.content
    assert cached.headers["etag"] == etag
    assert "accept-encoding" in cached.headers["vary"].lower()


@pytest.mark.parametrize("encoding,enabled", [
    ("gzip;q=0", False), ("gzip;q=0.000, br", False), ("no-gzip", False),
    ("GZip", True), ("br, gzip;q=0.25", True), ("gzip;q=bad", False),
])
def test_explicit_gzip_negotiation(client, encoding, enabled):
    result = client.get("/studio/review.js", headers={"Accept-Encoding": encoding})
    assert result.status_code == 200
    assert (result.headers.get("content-encoding") == "gzip") is enabled


def test_changed_asset_never_reuses_stale_cache(client, monkeypatch, tmp_path):
    index = tmp_path / "index.html"
    monkeypatch.setattr(server, "STATIC_INDEX", index)
    index.write_bytes(b"a" * 2048)
    first = client.get("/")
    index.write_bytes(b"b" * 2048)
    second = client.get("/", headers={"If-None-Match": first.headers["etag"]})
    assert second.status_code == 200
    assert second.content == b"b" * 2048
    assert second.headers["etag"] != first.headers["etag"]


def test_no_recompression_of_zip_or_small_documents(client):
    result = client.get("/api/project/archive.zip?case_id=case0-tapeout-rescue-autoheal",
                        headers={"Accept-Encoding": "gzip"})
    assert result.status_code == 200 and "content-encoding" not in result.headers
    with ZipFile(BytesIO(result.content)) as archive:
        assert archive.testzip() is None
    license_text = client.get("/studio/three-LICENSE.txt", headers={"Accept-Encoding": "gzip"})
    assert license_text.status_code == 200 and "content-encoding" not in license_text.headers
