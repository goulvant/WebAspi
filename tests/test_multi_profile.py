"""Tests for simultaneous multi-profile Chrome/Edge extension connections and strict RAM isolation."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.server import create_app
from tests.conftest import TEST_BASE_URL, WS_HEADERS, authenticate_extension_ws


def _start_mock_profile(
    client: TestClient,
    token: str,
    client_id: str,
    profile_name: str,
    tab_id: int,
    account_cookie: str,
    page_url: str,
    rpc_count: int,
    ready_event: threading.Event,
    captured_log: list[str] | None = None,
    focus_after_event: threading.Event | None = None,
    trigger_next_focus: threading.Event | None = None,
    keep_alive_until: threading.Event | None = None,
) -> threading.Thread:
    def loop() -> None:
        with client.websocket_connect("/ws/extension", headers=WS_HEADERS) as ws:
            authenticate_extension_ws(
                ws,
                token,
                info={
                    "client_id": client_id,
                    "profile_name": profile_name,
                    "browser": "Chrome",
                    "version": "1.0.2",
                },
            )
            ready_event.set()

            if focus_after_event is not None:
                assert focus_after_event.wait(timeout=5.0)
                time.sleep(0.03)
                ws.send_json({"type": "profile_focused"})
                if trigger_next_focus is not None:
                    trigger_next_focus.set()

            for _ in range(rpc_count):
                msg = ws.receive_json()
                if msg.get("type") != "rpc_request":
                    continue
                req_id = msg["req_id"]
                action = msg["action"]
                if action == "list_tabs":
                    ws.send_json(
                        {
                            "type": "rpc_response",
                            "req_id": req_id,
                            "ok": True,
                            "data": {
                                "tabs": [
                                    {
                                        "id": tab_id,
                                        "title": f"Tab {profile_name}",
                                        "url": page_url,
                                        "domain": "example.com",
                                        "active": True,
                                        "stream_count": 0,
                                    }
                                ]
                            },
                        }
                    )
                elif action == "capture_tab":
                    if captured_log is not None:
                        captured_log.append(client_id)
                    ws.send_json(
                        {
                            "type": "rpc_response",
                            "req_id": req_id,
                            "ok": True,
                            "data": {
                                "tab_id": tab_id,
                                "url": page_url,
                                "title": f"Page {profile_name}",
                                "screenshot_data_url": "data:image/jpeg;base64,/9j/mp",
                                "viewport_w": 1280,
                                "viewport_h": 720,
                                "zones": [
                                    {
                                        "id": "z_0",
                                        "kind": "player",
                                        "url": page_url,
                                        "page_url": page_url,
                                        "title": f"Video {profile_name}",
                                        "nx": 0.1,
                                        "ny": 0.1,
                                        "nw": 0.5,
                                        "nh": 0.5,
                                    }
                                ],
                                "streams": [],
                                "cookies": [
                                    {
                                        "name": "ACCOUNT",
                                        "value": account_cookie,
                                        "domain": ".example.com",
                                        "path": "/",
                                    }
                                ],
                            },
                        }
                    )

            if keep_alive_until is not None:
                keep_alive_until.wait(timeout=5.0)

    t = threading.Thread(target=loop, daemon=True)
    t.start()
    return t


def test_two_chrome_profiles_stay_connected_simultaneously(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "mp.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        token = app.state.security.pairing_token
        headers = {"X-WebAspi-UI-Key": app.state.security.ui_session_key}
        ready_a, ready_b = threading.Event(), threading.Event()

        ta = _start_mock_profile(
            client, token, "client_a", "Perso", 11, "A", "https://www.youtube.com/watch?v=a", 1, ready_a
        )
        tb = _start_mock_profile(
            client, token, "client_b", "Pro", 22, "B", "https://www.instagram.com/reel/b/", 1, ready_b
        )
        assert ready_a.wait(timeout=5.0)
        assert ready_b.wait(timeout=5.0)
        time.sleep(0.05)

        try:
            status = app.state.ws_hub.get_extension_status()
            assert status["connected"] is True
            assert status["count"] == 2
            labels = {c["profile_label"] for c in status["clients"]}
            assert labels == {"Chrome — Perso", "Chrome — Pro"}

            tabs_resp = client.get("/api/browser/tabs", headers=headers)
            assert tabs_resp.status_code == 200
            tabs = tabs_resp.json()["tabs"]
            assert len(tabs) == 2
            assert {t["profile_label"] for t in tabs} == {"Chrome — Perso", "Chrome — Pro"}
            assert {t["tab_key"] for t in tabs} == {"client_a:11", "client_b:22"}
        finally:
            ta.join(timeout=2.0)
            tb.join(timeout=2.0)


def test_strict_ram_cookie_isolation_on_colliding_tab_ids(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "iso.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        token = app.state.security.pairing_token
        headers = {"X-WebAspi-UI-Key": app.state.security.ui_session_key}
        ready_a, ready_b = threading.Event(), threading.Event()
        done_evt = threading.Event()

        # Both profiles share colliding tab_id=5!
        ta = _start_mock_profile(
            client, token, "client_a", "Perso", 5, "A_SECRET", "https://www.instagram.com/reel/a/", 1, ready_a,
            keep_alive_until=done_evt,
        )
        tb = _start_mock_profile(
            client, token, "client_b", "Pro", 5, "B_SECRET", "https://www.instagram.com/reel/b/", 1, ready_b,
            keep_alive_until=done_evt,
        )
        assert ready_a.wait(timeout=5.0)
        assert ready_b.wait(timeout=5.0)
        time.sleep(0.05)

        try:
            cap_a = client.post(
                "/api/browser/capture", headers=headers, json={"client_id": "client_a", "tab_id": 5}
            )
            cap_b = client.post(
                "/api/browser/capture", headers=headers, json={"client_id": "client_b", "tab_id": 5}
            )
            assert cap_a.status_code == 200 and cap_a.json()["capture"]["client_id"] == "client_a"
            assert cap_b.status_code == 200 and cap_b.json()["capture"]["client_id"] == "client_b"

            fake_ok = {
                "status": "ok",
                "mode": "yt_dlp",
                "url": "https://www.instagram.com/reel/a/",
                "qualities": [],
                "raw_formats": [],
                "subtitles": [],
            }
            with patch("backend.server.analyze_target", return_value=fake_ok) as mock_analyze:
                client.post(
                    "/api/picker/resolve",
                    headers=headers,
                    json={
                        "client_id": "client_a",
                        "tab_id": 5,
                        "zone": {"kind": "player", "url": "https://www.instagram.com/reel/a/"},
                    },
                )
                assert mock_analyze.call_args.kwargs["cookies"][0]["value"] == "A_SECRET"

                client.post(
                    "/api/picker/resolve",
                    headers=headers,
                    json={
                        "client_id": "client_b",
                        "tab_id": 5,
                        "zone": {"kind": "player", "url": "https://www.instagram.com/reel/b/"},
                    },
                )
                assert mock_analyze.call_args.kwargs["cookies"][0]["value"] == "B_SECRET"
        finally:
            done_evt.set()
            ta.join(timeout=2.0)
            tb.join(timeout=2.0)


def test_auto_capture_targets_most_recently_focused_profile(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "focus.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        token = app.state.security.pairing_token
        headers = {"X-WebAspi-UI-Key": app.state.security.ui_session_key}
        ready_a, ready_b = threading.Event(), threading.Event()
        focus_b = threading.Event()
        b_focused_done = threading.Event()
        captured_log: list[str] = []

        ta = _start_mock_profile(
            client,
            token,
            "client_a",
            "Perso",
            1,
            "A",
            "https://www.youtube.com/watch?v=1",
            0,
            ready_a,
            captured_log=captured_log,
        )
        tb = _start_mock_profile(
            client,
            token,
            "client_b",
            "Pro",
            2,
            "B",
            "https://www.facebook.com/reel/2",
            1,
            ready_b,
            captured_log=captured_log,
            focus_after_event=focus_b,
            trigger_next_focus=b_focused_done,
        )
        assert ready_a.wait(timeout=5.0)
        assert ready_b.wait(timeout=5.0)
        focus_b.set()
        assert b_focused_done.wait(timeout=5.0)
        time.sleep(0.05)

        try:
            # Empty JSON payload == "auto" -> must target most recently focused profile (client_b)
            res = client.post("/api/browser/capture", headers=headers, json={})
            assert res.status_code == 200
            assert res.json()["capture"]["client_id"] == "client_b"
            assert captured_log == ["client_b"]
        finally:
            ta.join(timeout=2.0)
            tb.join(timeout=2.0)
