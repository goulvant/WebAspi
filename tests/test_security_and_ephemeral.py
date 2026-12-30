"""Tests for local token authentication and 100% RAM-only ephemeral storage."""
from __future__ import annotations

import io
from pathlib import Path

import yt_dlp
from fastapi.testclient import TestClient

from backend.ephemeral import EphemeralMemoryStore, build_cookiefile_buffer, cookies_to_netscape
from backend.server import create_app
from tests.conftest import TEST_BASE_URL


def test_api_rejects_unauthenticated_requests(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "test.db", token_path=tmp_path / "token.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        # Public minimal health check works (without exposing version)
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"ok": True}

        # Protected routes reject missing credentials
        for path in ("/api/bootstrap", "/api/settings", "/api/downloads", "/api/pairing/token"):
            resp = client.get(path)
            assert resp.status_code == 403, f"Expected 403 for {path}, got {resp.status_code}"

        # Wrong token rejected
        resp_bad = client.get("/api/bootstrap", headers={"X-WebAspi-Token": "wrong-token"})
        assert resp_bad.status_code == 403

        # Extension pairing token MUST be rejected on UI/admin endpoints (least privilege, WA-05)
        ext_token = app.state.security.pairing_token
        resp_ext = client.get("/api/bootstrap", headers={"X-WebAspi-Token": ext_token})
        assert resp_ext.status_code == 403

        # Valid UI session key accepted
        ui_key = app.state.security.ui_session_key
        resp_ui = client.get("/api/settings", headers={"X-WebAspi-UI-Key": ui_key})
        assert resp_ui.status_code == 200


def test_token_rotation_invalidates_old_token(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "test.db", token_path=tmp_path / "token.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        old_token = app.state.security.pairing_token
        ui_key = app.state.security.ui_session_key

        assert app.state.security.verify_extension_token(old_token) is True

        rot = client.post("/api/pairing/rotate", headers={"X-WebAspi-UI-Key": ui_key})
        assert rot.status_code == 200
        new_token = rot.json()["token"]
        assert new_token != old_token

        assert app.state.security.verify_extension_token(old_token) is False
        assert app.state.security.verify_extension_token(new_token) is True


def test_ephemeral_cookies_in_ram_work_with_ytdlp() -> None:
    store = EphemeralMemoryStore()
    sample_cookies = [
        {
            "name": "session_id",
            "value": "abc123",
            "domain": ".youtube.com",
            "path": "/",
            "secure": True,
            "expirationDate": 2147483647,
        },
        {
            "name": "age_verified",
            "value": "1",
            "domain": ".xhamster.com",
            "path": "/",
            "secure": True,
        },
    ]
    netscape = cookies_to_netscape(sample_cookies)
    assert "session_id\tabc123" in netscape
    assert "age_verified\t1" in netscape

    buf = build_cookiefile_buffer(sample_cookies)
    assert isinstance(buf, io.StringIO)

    with yt_dlp.YoutubeDL({"cookiefile": buf, "quiet": True}) as ydl:
        jar_names = {c.name for c in ydl.cookiejar}
    assert jar_names == {"session_id", "age_verified"}

    # Capture strips cookies from returned capture payload while caching them in RAM
    store.set_capture(
        {
            "tab_id": 42,
            "url": "https://www.youtube.com/watch?v=test",
            "title": "Test",
            "screenshot_data_url": "data:image/jpeg;base64,/9j/4AAQ",
            "zones": [],
            "streams": [{"url": "https://cdn.example.com/master.m3u8", "stream_type": "hls"}],
            "cookies": sample_cookies,
        }
    )
    cap = store.get_capture()
    assert cap is not None
    assert "cookies" not in cap
    assert len(store.get_tab_cookies(42)) == 2
    assert len(store.get_tab_streams(42)) == 1

    # Purge wipes everything
    store.purge_all()
    assert store.get_capture() is None
    assert store.get_tab_cookies(42) == []
    assert store.get_tab_streams(42) == []


def test_uvicorn_config_works_when_stdio_is_none(tmp_path: Path) -> None:
    import sys
    import uvicorn
    import app as app_module

    app = create_app(db_path=tmp_path / "test.db", token_path=tmp_path / "token.txt")
    old_out, old_err = sys.stdout, sys.stderr
    try:
        sys.stdout = None
        sys.stderr = None
        app_module._ensure_stdio()
        cfg = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=47891,
            log_level="warning",
            log_config=None,
            access_log=False,
        )
        cfg.load()
    finally:
        if sys.stdout not in (None, old_out):
            sys.stdout.close()
        if sys.stderr not in (None, old_err):
            sys.stderr.close()
        sys.stdout, sys.stderr = old_out, old_err


def test_cookies_to_netscape_sanitizes_newlines() -> None:
    text = cookies_to_netscape(
        [{"name": "foo\nbar", "value": "val\r\n\tx", "domain": ".youtube.com", "path": "/\tbad"}]
    )
    data_lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert len(data_lines) == 1
    assert len(data_lines[0].split("\t")) == 7


def test_detector_falls_back_to_cookieless_when_cookies_fail() -> None:
    from unittest.mock import patch
    from yt_dlp.utils import DownloadError
    from backend.detector import analyze_target

    fake_info = {
        "title": "Halo OS",
        "formats": [
            {"format_id": "22", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 720, "width": 1280}
        ],
    }

    def fake_extract(url, headers, cookies, flat_playlist=False):
        if cookies:
            raise DownloadError("ERROR: [youtube] No playable formats found with cookies")
        return fake_info

    with patch("backend.detector._ytdlp_extract", side_effect=fake_extract):
        res = analyze_target(
            "https://www.youtube.com/watch?v=Jc6qqjGk1Z8",
            page_url="https://www.youtube.com/watch?v=Jc6qqjGk1Z8",
            target_kind="player",
            cookies=[{"name": "SID", "value": "abc", "domain": ".youtube.com", "path": "/"}],
        )
    assert res["status"] == "ok"
    assert res["use_cookies"] is False
    assert any(q["value"] == "720" for q in res["qualities"])


def test_detector_does_not_mask_dedicated_extractor_error_as_needs_playback() -> None:
    from unittest.mock import patch
    from yt_dlp.utils import DownloadError
    from backend.detector import analyze_target

    with patch(
        "backend.detector._ytdlp_extract",
        side_effect=DownloadError("ERROR: [youtube] Jc6qqjGk1Z8: Requested format is not available"),
    ):
        res = analyze_target(
            "https://www.youtube.com/watch?v=Jc6qqjGk1Z8",
            page_url="https://www.youtube.com/watch?v=Jc6qqjGk1Z8",
            target_kind="player",
        )
    assert res["status"] == "error"
    assert "Requested format is not available" in res["message"]


def test_deno_runtime_detected_for_ytdlp() -> None:
    from backend.config import find_deno_path, get_ytdlp_js_opts

    deno_path = find_deno_path()
    assert deno_path is not None
    assert Path(deno_path).exists()
    opts = get_ytdlp_js_opts()
    assert "js_runtimes" in opts
    assert opts["js_runtimes"]["deno"]["path"] == deno_path
