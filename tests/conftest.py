"""Shared pytest helpers for WebAspi security-hardened tests (mutual HMAC & trusted loopback host)."""
from __future__ import annotations

import secrets
from typing import Any

from backend.security import make_client_proof, make_server_proof

TEST_BASE_URL = "http://127.0.0.1:47891"
WS_HEADERS = {"Host": "127.0.0.1:47891"}


def authenticate_extension_ws(
    ws: Any,
    token: str,
    info: dict[str, Any] | None = None,
    reconnect_token: str | None = None,
) -> dict[str, Any]:
    """Perform the full 4-step mutual HMAC-SHA256 extension WebSocket handshake."""
    profile_info = dict(info or {})
    client_id = str(profile_info.get("client_id") or "").strip() or f"prof_{secrets.token_hex(4)}"
    profile_info["client_id"] = client_id
    profile_info.setdefault("browser", "Chrome")

    client_nonce = secrets.token_urlsafe(32)
    ws.send_json({"type": "hello", "client_nonce": client_nonce})

    challenge = ws.receive_json()
    assert challenge["type"] == "challenge", f"Expected challenge, got {challenge}"
    server_nonce = challenge["server_nonce"]
    server_proof = challenge["server_proof"]

    expected_server_proof = make_server_proof(token, client_nonce, server_nonce)
    assert server_proof == expected_server_proof, "Server failed mutual HMAC verification!"

    client_proof = make_client_proof(token, client_nonce, server_nonce, client_id)
    resp_msg: dict[str, Any] = {
        "type": "auth_response",
        "client_proof": client_proof,
        "info": profile_info,
    }
    if reconnect_token:
        resp_msg["reconnect_token"] = reconnect_token
    ws.send_json(resp_msg)

    auth_ok = ws.receive_json()
    assert auth_ok["type"] == "auth_ok", f"Expected auth_ok, got {auth_ok}"
    return auth_ok
