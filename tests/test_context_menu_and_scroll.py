"""Tests for Chrome right-click context menu actions and remote Visual Picker scrolling."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.server import create_app


def test_context_menu_quick_download_uses_default_preset_and_ram_cookies(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "ctx.db", token_path=tmp_path / "tok.txt")
    with TestClient(app) as client:
        headers = {"X-WebAspi-UI-Key": app.state.security.ui_session_key}
        token = app.state.security.pairing_token

        # Create custom MP3 320k + cover art preset and mark it default
        created = client.post(
            "/api/presets",
            headers=headers,
            json={"name": "Auto MP3", "format": "mp3", "quality": "320", "embed_metadata": True},
        ).json()["preset"]
        client.post(f"/api/presets/{created['id']}/default", headers=headers)

        enqueued_cookies: list[list[dict]] = []

        def fake_run(dl_id: str) -> None:
            enqueued_cookies.append(app.state.ephemeral.get_job_cookies(dl_id))

        with patch.object(app.state.manager, "_run_download", side_effect=fake_run):
            with client.websocket_connect("/ws/extension") as ws:
                ws.send_json(
                    {
                        "type": "auth",
                        "token": token,
                        "info": {"client_id": "prof_a", "profile_name": "Perso", "browser": "Chrome"},
                    }
                )
                assert ws.receive_json()["type"] == "auth_ok"
                ws.send_json(
                    {
                        "type": "context_menu_action",
                        "payload": {
                            "mode": "quick_download",
                            "client_id": "prof_a",
                            "tab_id": 7,
                            "url": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                            "page_url": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
                            "title": "Me at the zoo",
                            "cookies": [{"name": "SID", "value": "SECRET_A", "domain": ".youtube.com", "path": "/"}],
                            "streams": [],
                        },
                    }
                )
                deadline = time.time() + 3.0
                while time.time() < deadline and not app.state.storage.list_downloads():
                    time.sleep(0.05)

        items = app.state.storage.list_downloads()
        assert len(items) == 1
        job = items[0]
        assert job["format"] == "mp3"
        assert job["quality"] == "320"
        assert job["embed_metadata"] is True
        assert job["source"] == "context_menu"
        assert enqueued_cookies and enqueued_cookies[0][0]["value"] == "SECRET_A"


def test_context_menu_open_modal_brings_window_to_front(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "modal.db", token_path=tmp_path / "tok.txt")
    brought = {"count": 0}
    app.state.bring_to_front = lambda: brought.__setitem__("count", brought["count"] + 1)

    fake_result = {
        "status": "ok",
        "mode": "yt_dlp",
        "url": "https://www.youtube.com/watch?v=abc",
        "page_url": "https://www.youtube.com/watch?v=abc",
        "title": "Clip depuis clic droit",
        "qualities": [{"value": "best", "label": "Meilleure"}],
        "raw_formats": [],
        "subtitles": [],
    }

    with TestClient(app) as client:
        token = app.state.security.pairing_token
        ui_key = app.state.security.ui_session_key

        with patch("backend.server.analyze_target", return_value=fake_result):
            with client.websocket_connect(f"/ws/ui?ui_key={ui_key}") as ui_ws:
                assert ui_ws.receive_json()["type"] == "hello"
                with client.websocket_connect("/ws/extension") as ext_ws:
                    ext_ws.send_json(
                        {
                            "type": "auth",
                            "token": token,
                            "info": {"client_id": "prof_b", "browser": "Chrome"},
                        }
                    )
                    assert ext_ws.receive_json()["type"] == "auth_ok"
                    ext_ws.send_json(
                        {
                            "type": "context_menu_action",
                            "payload": {
                                "mode": "open_modal",
                                "client_id": "prof_b",
                                "tab_id": 9,
                                "url": "https://www.youtube.com/watch?v=abc",
                                "page_url": "https://www.youtube.com/watch?v=abc",
                                "title": "Clip",
                                "cookies": [],
                                "streams": [],
                            },
                        }
                    )
                    seen_types = []
                    for _ in range(6):
                        msg = ui_ws.receive_json()
                        seen_types.append(msg.get("type"))
                        if msg.get("type") == "open_resolve_modal":
                            assert msg["payload"]["title"] == "Clip depuis clic droit"
                            assert msg["payload"]["source"] == "context_menu"
                            break
                    assert "open_resolve_modal" in seen_types
                    assert brought["count"] == 1


def test_remote_scroll_chains_scroll_and_capture(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "scroll.db", token_path=tmp_path / "tok.txt")
    with TestClient(app) as client:
        headers = {"X-WebAspi-UI-Key": app.state.security.ui_session_key}
        token = app.state.security.pairing_token
        ready = threading.Event()
        done = threading.Event()
        rpc_log: list[tuple[str, str | None]] = []

        def mock_ext() -> None:
            with client.websocket_connect("/ws/extension") as ws:
                ws.send_json(
                    {
                        "type": "auth",
                        "token": token,
                        "info": {"client_id": "prof_s", "browser": "Chrome"},
                    }
                )
                assert ws.receive_json()["type"] == "auth_ok"
                ready.set()
                for _ in range(6):  # 3 scrolls * (scroll_tab + capture_tab)
                    msg = ws.receive_json()
                    if msg.get("type") != "rpc_request":
                        continue
                    action = msg["action"]
                    payload = msg.get("payload") or {}
                    rpc_log.append((action, payload.get("direction")))
                    if action == "scroll_tab":
                        ws.send_json({"type": "rpc_response", "req_id": msg["req_id"], "ok": True, "data": {"ok": True, "scrollY": 500}})
                    elif action == "capture_tab":
                        ws.send_json(
                            {
                                "type": "rpc_response",
                                "req_id": msg["req_id"],
                                "ok": True,
                                "data": {
                                    "tab_id": payload.get("tabId", 42),
                                    "url": "https://example.com",
                                    "title": "Example",
                                    "screenshot_data_url": "data:image/jpeg;base64,/9j/sc",
                                    "viewport_w": 1280,
                                    "viewport_h": 720,
                                    "zones": [],
                                    "streams": [],
                                    "cookies": [],
                                },
                            }
                        )
                done.wait(timeout=5.0)

        t = threading.Thread(target=mock_ext, daemon=True)
        t.start()
        assert ready.wait(timeout=5.0)
        time.sleep(0.05)

        try:
            # Invalid direction rejected
            bad = client.post(
                "/api/browser/scroll",
                headers=headers,
                json={"client_id": "prof_s", "tab_id": 42, "direction": "sideways"},
            )
            assert bad.status_code == 400

            for direction in ("down", "up", "top"):
                resp = client.post(
                    "/api/browser/scroll",
                    headers=headers,
                    json={"client_id": "prof_s", "tab_id": 42, "direction": direction},
                )
                assert resp.status_code == 200
                assert resp.json()["capture"]["screenshot_data_url"].startswith("data:image/jpeg")

            assert rpc_log == [
                ("scroll_tab", "down"),
                ("capture_tab", None),
                ("scroll_tab", "up"),
                ("capture_tab", None),
                ("scroll_tab", "top"),
                ("capture_tab", None),
            ]
        finally:
            done.set()
            t.join(timeout=2.0)
