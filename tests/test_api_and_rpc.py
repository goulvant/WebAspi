"""End-to-end API + WebSocket RPC tests using a simulated browser extension."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.server import create_app
from tests.conftest import TEST_BASE_URL, WS_HEADERS, authenticate_extension_ws


def test_extension_ws_rejects_bad_token(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "test.db", token_path=tmp_path / "token.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        with client.websocket_connect("/ws/extension", headers=WS_HEADERS) as ws:
            ws.send_json({"type": "auth", "token": "invalid-token"})
            err = ws.receive_json()
            assert err["type"] == "auth_error"


def test_extension_rpc_tabs_capture_and_resolve(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "test.db", token_path=tmp_path / "token.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        token = app.state.security.pairing_token
        ui_key = app.state.security.ui_session_key
        headers = {"X-WebAspi-UI-Key": ui_key}
        stop_flag = threading.Event()
        ext_ready = threading.Event()

        def mock_extension_loop() -> None:
            with client.websocket_connect("/ws/extension", headers=WS_HEADERS) as ws:
                authenticate_extension_ws(ws, token, info={"client_id": "rpc_prof_1", "browser": "Chrome"})
                ext_ready.set()

                for _ in range(3):
                    msg = ws.receive_json()
                    if msg.get("type") == "rpc_request":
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
                                                "id": 7,
                                                "title": "YouTube",
                                                "url": "https://www.youtube.com/",
                                                "domain": "youtube.com",
                                                "active": True,
                                                "stream_count": 1,
                                            }
                                        ]
                                    },
                                }
                            )
                        elif action == "capture_tab":
                            ws.send_json(
                                {
                                    "type": "rpc_response",
                                    "req_id": req_id,
                                    "ok": True,
                                    "data": {
                                        "tab_id": 7,
                                        "url": "https://www.youtube.com/",
                                        "title": "YouTube",
                                        "screenshot_data_url": "data:image/jpeg;base64,/9j/test",
                                        "viewport_w": 1280,
                                        "viewport_h": 720,
                                        "zones": [
                                            {
                                                "id": "z_0",
                                                "kind": "thumbnail",
                                                "url": "https://www.youtube.com/watch?v=abc123",
                                                "page_url": "https://www.youtube.com/",
                                                "title": "Demo Video",
                                                "nx": 0.1,
                                                "ny": 0.2,
                                                "nw": 0.25,
                                                "nh": 0.2,
                                            }
                                        ],
                                        "streams": [
                                            {"url": "https://cdn.example.com/v.m3u8", "stream_type": "hls"}
                                        ],
                                        "cookies": [
                                            {"name": "SID", "value": "xyz", "domain": ".youtube.com", "path": "/"}
                                        ],
                                    },
                                }
                            )
                        elif action == "inspect_point":
                            ws.send_json(
                                {
                                    "type": "rpc_response",
                                    "req_id": req_id,
                                    "ok": True,
                                    "data": {
                                        "kind": "thumbnail",
                                        "url": "https://fr.xhamster.com/videos/sample-99",
                                        "page_url": "https://fr.xhamster.com/",
                                        "title": "Sample XH",
                                    },
                                }
                            )

        t = threading.Thread(target=mock_extension_loop, daemon=True)
        t.start()
        assert ext_ready.wait(timeout=5.0)
        time.sleep(0.05)

        try:
            # 1. list_tabs
            tabs_resp = client.get("/api/browser/tabs", headers=headers)
            assert tabs_resp.status_code == 200
            assert tabs_resp.json()["tabs"][0]["id"] == 7

            # 2. capture_tab stores screenshot + cookies in RAM only (cookies stripped from response)
            cap_resp = client.post("/api/browser/capture", headers=headers, json={"tab_id": 7})
            assert cap_resp.status_code == 200
            cap = cap_resp.json()["capture"]
            assert cap["tab_id"] == 7
            assert "cookies" not in cap
            assert len(cap["zones"]) == 1
            assert len(app.state.ephemeral.get_tab_cookies(7)) == 1

            # 3. picker/resolve on free click invokes inspect_point + analyze_target
            fake_result = {
                "status": "ok",
                "mode": "yt_dlp",
                "url": "https://fr.xhamster.com/videos/sample-99",
                "page_url": "https://fr.xhamster.com/",
                "site_name": "xHamster",
                "title": "Sample XH",
                "qualities": [{"value": "1080", "label": "1080p", "height": 1080}],
                "raw_formats": [],
                "subtitles": [],
            }
            with patch("backend.server.analyze_target", return_value=fake_result) as mock_analyze:
                res = client.post(
                    "/api/picker/resolve",
                    headers=headers,
                    json={"tab_id": 7, "norm_x": 0.45, "norm_y": 0.52},
                )
                assert res.status_code == 200
                assert res.json()["site_name"] == "xHamster"
                # Ensure RAM cookies from tab 7 were forwarded to analyze_target
                _, kwargs = mock_analyze.call_args
                assert len(kwargs["cookies"]) == 1
                assert kwargs["cookies"][0]["name"] == "SID"

            # 4. purge wipes RAM capture and cookies
            purge = client.post("/api/privacy/purge", headers=headers)
            assert purge.status_code == 200
            assert app.state.ephemeral.get_capture() is None
            assert app.state.ephemeral.get_tab_cookies(7) == []
        finally:
            stop_flag.set()
            t.join(timeout=2.0)
