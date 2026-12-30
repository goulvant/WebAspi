"""Security regression tests covering DSH audit findings WA-01 through WA-14."""
from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
import socket
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from backend import fs_browser, net_safety, updater
from backend.downloader import DownloadManager, escape_outtmpl_literal, open_file, sanitize_filename
from backend.ephemeral import EphemeralMemoryStore
from backend.security import UI_SESSION_COOKIE, make_server_proof
from backend.server import create_app
from backend.storage import Storage
from backend.ws_hub import DuplicateClientIdError, WebSocketHub
from tests.conftest import TEST_BASE_URL, WS_HEADERS, authenticate_extension_ws


# --- WA-01: Mutual HMAC-SHA256 extension handshake ---
def test_wa01_extension_mutual_hmac_and_rejects_legacy_auth(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "wa01.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        token = app.state.security.pairing_token

        # 1. Legacy plaintext auth message must be rejected
        with client.websocket_connect("/ws/extension", headers=WS_HEADERS) as ws:
            ws.send_json({"type": "auth", "token": token, "info": {"client_id": "legacy_1"}})
            err = ws.receive_json()
            assert err["type"] == "auth_error"

        # 2. Invalid client HMAC proof must be rejected
        with client.websocket_connect("/ws/extension", headers=WS_HEADERS) as ws:
            cn = secrets.token_urlsafe(32)
            ws.send_json({"type": "hello", "client_nonce": cn})
            ch = ws.receive_json()
            assert ch["type"] == "challenge"
            assert ch["server_proof"] == make_server_proof(token, cn, ch["server_nonce"])
            ws.send_json(
                {
                    "type": "auth_response",
                    "client_proof": "0" * 64,
                    "info": {"client_id": "bad_client_1"},
                }
            )
            err = ws.receive_json()
            assert err["type"] == "auth_error"

        # 3. Valid mutual HMAC handshake succeeds and returns reconnect_token
        with client.websocket_connect("/ws/extension", headers=WS_HEADERS) as ws:
            ok = authenticate_extension_ws(ws, token, info={"client_id": "good_client_1"})
            assert ok["client_id"] == "good_client_1"
            assert len(ok.get("reconnect_token") or "") >= 24


# --- WA-02: yt-dlp outtmpl template injection & cookie leak prevention ---
def test_wa02_outtmpl_isolation_never_expands_title_cookies(tmp_path: Path, monkeypatch) -> None:
    assert escape_outtmpl_literal("x%(formats.0.cookies)s$HOME") == "x%%(formats.0.cookies)s$$HOME"

    out_dir = tmp_path / "dl"
    preexisting_img = out_dir / "x%(formats.0.cookies)s.jpg"
    out_dir.mkdir(parents=True)
    preexisting_img.write_bytes(b"USER_PHOTO_DO_NOT_DELETE")

    eph = EphemeralMemoryStore()
    storage = Storage(db_path=tmp_path / "wa02.db", ephemeral=eph)
    manager = DownloadManager(storage, eph)

    seen_outtmpl: list[str] = []

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts
            seen_outtmpl.append(opts["outtmpl"])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=True):
            # Even if cookies are loaded, outtmpl MUST be a literal path inside job_tmp_dir
            assert "%" not in Path(self.opts["outtmpl"]).name.replace("%(ext)s", "")
            target = Path(self.opts["outtmpl"].replace("%(ext)s", "mp4"))
            target.write_bytes(b"FAKE_VIDEO_DATA")
            return {"title": "x%(formats.0.cookies)s", "ext": "mp4", "requested_downloads": [{"filepath": str(target)}]}

        def prepare_filename(self, info):
            return self.opts["outtmpl"].replace("%(ext)s", "mp4")

    monkeypatch.setattr("backend.downloader.yt_dlp.YoutubeDL", FakeYDL)
    monkeypatch.setattr("backend.downloader.assert_public_http_url", lambda url, require_dns=True: url)
    monkeypatch.setattr("backend.downloader.install_ytdlp_ssrf_guard", lambda ydl: None)

    try:
        rec = manager.enqueue(
            url="https://example.com/video.mp4",
            title="x%(formats.0.cookies)s",
            fmt="mp4",
            output_dir=str(out_dir),
            cookies=[{"name": "SID", "value": "TOPSECRET_COOKIE", "domain": ".example.com", "path": "/"}],
        )
        deadline = time.time() + 5.0
        final = rec
        while time.time() < deadline:
            cur = storage.get_download(rec["id"])
            if cur and cur["status"] in ("completed", "error", "cancelled"):
                final = cur
                break
            time.sleep(0.05)

        assert final["status"] == "completed", final.get("error")
        fp = Path(final["file_path"])
        assert fp.exists()
        assert "TOPSECRET_COOKIE" not in fp.name
        assert "SID=" not in fp.name
        assert seen_outtmpl and "media.%(ext)s" in seen_outtmpl[0]
        # WA-11: Pre-existing user image MUST survive intact!
        assert preexisting_img.exists()
        assert preexisting_img.read_bytes() == b"USER_PHOTO_DO_NOT_DELETE"
        # No leftover staging directory
        assert not [p for p in out_dir.iterdir() if p.name.startswith(".webaspi_tmp_")]
    finally:
        manager.shutdown()


# --- WA-03: SSRF protection (loopback, RFC1918, metadata, DNS, redirects) ---
@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/secret",
        "http://localhost/admin",
        "http://[::1]/test",
        "http://[::ffff:127.0.0.1]/test",
        "http://192.168.1.1/reboot",
        "http://10.0.0.1/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://example.com:47891/api/health",
        "http://user:pass@example.com/video.mp4",
        "http://2130706433/",
        "http://0x7f000001/",
        "file:///C:/Windows/win.ini",
    ],
)
def test_wa03_ssrf_blocks_disallowed_urls(bad_url: str) -> None:
    with pytest.raises(net_safety.SSRFBlockedError):
        net_safety.assert_public_http_url(bad_url, require_dns=False)


def test_wa03_ssrf_blocks_dns_to_loopback_and_redirect(monkeypatch) -> None:
    def fake_getaddrinfo(host, port, type=0):
        if host == "rebind.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(net_safety.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(net_safety.SSRFBlockedError):
        net_safety.assert_public_http_url("https://rebind.example/video.mp4", require_dns=True)

    # Simulate 302 redirect from public host to 127.0.0.1
    fake_resp = MagicMock()
    fake_resp.is_redirect = True
    fake_resp.status_code = 302
    fake_resp.headers = {"Location": "http://127.0.0.1/admin"}
    fake_resp.raw = MagicMock(_connection=None)
    monkeypatch.setattr(net_safety.requests.Session, "get", lambda *a, **kw: fake_resp)
    with pytest.raises(net_safety.SSRFBlockedError):
        net_safety.safe_http_get("https://public.example/start")


# --- WA-04: Anti client_id hijack & RPC response bound to target client_id ---
def test_wa04_duplicate_client_id_rejected_and_rpc_bound() -> None:
    hub = WebSocketHub()

    class DummyWS:
        def __init__(self) -> None:
            self.sent: list[dict] = []

        async def send_json(self, msg):
            self.sent.append(msg)

        async def close(self, code=1000, reason=""):
            pass

    async def scenario():
        ws1, ws2 = DummyWS(), DummyWS()
        cid, rt = await hub.register_extension(ws1, info={"client_id": "prof_victim"})
        assert cid == "prof_victim"

        # Attacker without reconnect_token cannot replace active socket
        with pytest.raises(DuplicateClientIdError):
            await hub.register_extension(ws2, info={"client_id": "prof_victim"})

        # Register a second distinct profile and try to spoof RPC response for prof_victim
        await hub.register_extension(ws2, info={"client_id": "prof_attacker"})
        task = asyncio.create_task(hub.call_extension("list_tabs", {}, client_id="prof_victim", timeout=1.0))
        await asyncio.sleep(0.02)
        req_id = ws1.sent[0]["req_id"]

        # Forged response from attacker MUST be ignored
        await hub.handle_extension_message(
            ws2, {"type": "rpc_response", "req_id": req_id, "ok": True, "data": {"tabs": ["FORGED"]}}
        )
        assert not task.done()

        # Real response from prof_victim resolves the RPC
        await hub.handle_extension_message(
            ws1, {"type": "rpc_response", "req_id": req_id, "ok": True, "data": {"tabs": ["REAL"]}}
        )
        resolved_cid, data = await task
        assert resolved_cid == "prof_victim"
        assert data == {"tabs": ["REAL"]}

        # Legitimate reconnect WITH reconnect_token succeeds
        _, new_rt = await hub.register_extension(ws2, info={"client_id": "prof_victim"}, reconnect_token=rt)
        assert new_rt != rt

    asyncio.run(scenario())


# --- WA-05: Least privilege & token rotation closes active extension WebSockets ---
def test_wa05_extension_token_rejected_on_admin_and_rotation_revokes_ws(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "wa05.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        ext_token = app.state.security.pairing_token
        ui_key = app.state.security.ui_session_key

        # Extension token must NEVER access admin/UI/fs routes
        for method, path in (
            ("GET", "/api/pairing/token"),
            ("POST", "/api/pairing/rotate"),
            ("GET", "/api/settings"),
            ("GET", "/api/fs/roots"),
            ("POST", "/api/ytdlp/update"),
            ("POST", "/api/privacy/purge"),
        ):
            r = client.request(method, path, headers={"X-WebAspi-Token": ext_token})
            assert r.status_code == 403, f"{method} {path} accepted X-WebAspi-Token!"

        # Connect active extension WS and verify rotation closes it immediately
        ready = threading.Event()
        closed_flag = threading.Event()

        def ext_worker():
            try:
                with client.websocket_connect("/ws/extension", headers=WS_HEADERS) as ws:
                    authenticate_extension_ws(ws, ext_token, info={"client_id": "rot_prof"})
                    ready.set()
                    while True:
                        ws.receive_json()
            except Exception:
                closed_flag.set()

        t = threading.Thread(target=ext_worker, daemon=True)
        t.start()
        assert ready.wait(timeout=3.0)
        app.state.ephemeral.set_tab_cookies(1, [{"name": "S", "value": "1"}], client_id="rot_prof")

        rot = client.post("/api/pairing/rotate", headers={"X-WebAspi-UI-Key": ui_key})
        assert rot.status_code == 200
        assert rot.json()["revoked"] == 1
        assert closed_flag.wait(timeout=3.0)
        assert app.state.ephemeral.get_tab_cookies(1, client_id="rot_prof") == []
        t.join(timeout=2.0)


# --- WA-06: Single-use boot ticket -> HttpOnly cookie + CSRF & no ?ui_key= in WS ---
def test_wa06_boot_ticket_exchange_and_no_ui_key_in_ws(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "wa06.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        ticket = app.state.security.issue_ui_boot_ticket()
        ex = client.post("/api/auth/ui-session", json={"ticket": ticket})
        assert ex.status_code == 200
        csrf = ex.json()["csrf_token"]
        assert UI_SESSION_COOKIE in ex.cookies
        set_cookie = ex.headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie and "samesite=strict" in set_cookie

        # Ticket is single-use: replaying it on a fresh client fails
        with TestClient(app, base_url=TEST_BASE_URL) as client2:
            assert client2.post("/api/auth/ui-session", json={"ticket": ticket}).status_code == 403

        # Cookie alone without CSRF header is rejected
        assert client.get("/api/settings").status_code == 403
        # Cookie + CSRF header succeeds
        assert client.get("/api/settings", headers={"X-WebAspi-CSRF": csrf}).status_code == 200

        # ?ui_key= in WebSocket URL must be refused
        with pytest.raises(Exception):
            with client.websocket_connect(f"/ws/ui?ui_key={app.state.security.ui_session_key}") as ws:
                ws.receive_json()


# --- WA-07: Static verification of strict cookie host matching in background.js ---
def test_wa07_extension_cookie_matching_is_strict() -> None:
    bg_js = (Path(__file__).resolve().parent.parent / "extension" / "background.js").read_text(encoding="utf-8")
    assert "parts.slice(-2)" not in bg_js
    assert "function hostMatchesDomain(" in bg_js
    assert 'host.includes("facebook.com")' not in bg_js
    assert 'host.includes("youtube.com")' not in bg_js
    assert 'host.includes("tiktok.com")' not in bg_js


# --- WA-08: Updater HTTPS host allowlist, anti-downgrade & zip-bomb quotas ---
def test_wa08_updater_hardening(tmp_path: Path, monkeypatch) -> None:
    with pytest.raises(ValueError, match="Schéma"):
        updater._validate_https_host("http://files.pythonhosted.org/pkg.whl")
    with pytest.raises(ValueError, match="Hôte"):
        updater._validate_https_host("https://evil.example/pkg.whl")

    # Anti-downgrade check
    fake_resp = MagicMock()
    fake_resp.raise_for_status = MagicMock()
    fake_resp.json.return_value = {"info": {"version": "2020.01.01"}, "urls": []}
    monkeypatch.setattr(updater, "_safe_pypi_get", lambda *a, **kw: fake_resp)
    with pytest.raises(ValueError, match="Rétrogradation"):
        updater._download_and_extract_pure_wheel("yt-dlp", "yt_dlp", tmp_path, current_version="2026.12.12")

    # Zip-bomb quota check
    bomb_wheel = tmp_path / "bomb.whl"
    with zipfile.ZipFile(bomb_wheel, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("yt_dlp/__init__.py", b"x")
        zf.writestr("yt_dlp/version.py", b"__version__ = '2099.01.01'")
        zf.writestr("yt_dlp/huge.py", b"A" * (updater.MAX_SINGLE_FILE_BYTES + 10))
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(ValueError, match="volumineux"):
        updater._safe_extract_package_from_wheel(bomb_wheel, "yt_dlp", staging)


# --- WA-10: Filesystem browser blocks UNC, internal %APPDATA%\WebAspi, and reserved folder names ---
def test_wa10_fs_browser_restrictions(tmp_path: Path) -> None:
    with pytest.raises(PermissionError):
        fs_browser.list_directory(r"\\evil-server\share")
    with pytest.raises(PermissionError):
        fs_browser.assert_allowed_browse_or_output_path(fs_browser.get_data_dir(), for_write=False)
    with pytest.raises(ValueError, match="réservé"):
        fs_browser.create_subdirectory(str(tmp_path), "CON.txt")
    if os.name == "nt":
        with pytest.raises(PermissionError):
            fs_browser.assert_allowed_browse_or_output_path(r"C:\Windows\System32", for_write=True)


# --- WA-11: Windows reserved names & safe open_file allowlist ---
def test_wa11_reserved_windows_names_and_open_file_allowlist(tmp_path: Path) -> None:
    for bad in ("CON", "CON.txt", "NUL.mp4", "COM1.foo", "COM¹", "CONIN$", "LPT²"):
        assert sanitize_filename(bad).endswith("_video"), f"Failed to sanitize reserved name: {bad}"

    exe_file = tmp_path / "payload.exe"
    exe_file.write_bytes(b"MZ")
    assert open_file(str(exe_file), expected_dir=str(tmp_path)) is False


# --- WA-12, WA-13, WA-14: Security headers, TrustedHost, Origin, disabled docs, non-ASCII token ---
def test_wa12_wa13_wa14_headers_host_origin_docs_and_nonascii(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "wa13.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        # Security & no-store headers
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json() == {"ok": True}
        assert "no-store" in h.headers.get("cache-control", "")
        assert h.headers.get("x-content-type-options") == "nosniff"
        assert h.headers.get("referrer-policy") == "no-referrer"

        idx = client.get("/")
        assert idx.status_code == 200
        assert "default-src 'self'" in idx.headers.get("content-security-policy", "")

        # Disabled public OpenAPI / Swagger docs
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404

        # TrustedHost rejects arbitrary Host header
        bad_host = client.get("/api/health", headers={"Host": "evil.example"})
        assert bad_host.status_code == 400

        # Non-ASCII secret returns clean 403 (never 500 TypeError)
        assert app.state.security.verify_ui_key("éàü-non-ascii") is False
        assert app.state.security.verify_extension_token("éàü-non-ascii") is False

        # Untrusted Origin rejected on /ws/extension and /ws/ui
        with pytest.raises(Exception):
            with client.websocket_connect("/ws/extension", headers={"Origin": "https://evil.example"}) as ws:
                ws.receive_json()
        with pytest.raises(Exception):
            with client.websocket_connect(
                "/ws/ui",
                headers={"Origin": "https://evil.example", "X-WebAspi-UI-Key": app.state.security.ui_session_key},
            ) as ws:
                ws.receive_json()
