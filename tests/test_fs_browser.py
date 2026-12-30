"""Tests for the dark-themed local folder browser API."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.server import create_app
from tests.conftest import TEST_BASE_URL


def test_fs_endpoints_require_authentication(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "fs.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        assert client.get("/api/fs/roots").status_code == 403
        assert client.get(f"/api/fs/list?path={tmp_path}").status_code == 403
        assert client.post("/api/fs/mkdir", json={"parent_path": str(tmp_path), "name": "Test"}).status_code == 403


def test_fs_roots_and_directory_listing(tmp_path: Path) -> None:
    (tmp_path / "Beta").mkdir()
    (tmp_path / "alpha").mkdir()
    (tmp_path / "file.txt").write_text("ignore me", encoding="utf-8")

    app = create_app(db_path=tmp_path / "fs.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        headers = {"X-WebAspi-UI-Key": app.state.security.ui_session_key}

        roots = client.get("/api/fs/roots", headers=headers)
        assert roots.status_code == 200
        rdata = roots.json()
        assert len(rdata["places"]) >= 1
        assert len(rdata["drives"]) >= 1
        assert rdata["drives"][0]["free_bytes"] is not None

        listing = client.get("/api/fs/list", params={"path": str(tmp_path)}, headers=headers)
        assert listing.status_code == 200
        ldata = listing.json()
        assert [f["name"] for f in ldata["folders"]] == ["alpha", "Beta"]
        assert ldata["parent_path"] == str(tmp_path.resolve().parent)
        assert len(ldata["breadcrumbs"]) >= 2


def test_fs_mkdir_creates_subfolder_and_blocks_traversal(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "fs.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        headers = {"X-WebAspi-UI-Key": app.state.security.ui_session_key}

        ok = client.post(
            "/api/fs/mkdir",
            headers=headers,
            json={"parent_path": str(tmp_path), "name": "Mes Videos"},
        )
        assert ok.status_code == 200
        assert (tmp_path / "Mes Videos").is_dir()

        for bad_name in ("../evil", "a/b", "a\\b", "bad:name", "..", "   "):
            resp = client.post(
                "/api/fs/mkdir",
                headers=headers,
                json={"parent_path": str(tmp_path), "name": bad_name},
            )
            assert resp.status_code == 400, f"Expected 400 for {bad_name!r}, got {resp.status_code}"
