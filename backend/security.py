"""Local API authentication via pairing token (extension) and ephemeral UI key."""
from __future__ import annotations

import secrets
import threading
from pathlib import Path

from fastapi import HTTPException, Request

from .config import TOKEN_PATH


class SecurityManager:
    """Manages persistent extension pairing token and RAM-only UI session key."""

    def __init__(self, token_path: Path = TOKEN_PATH) -> None:
        self._lock = threading.RLock()
        self.token_path = Path(token_path)
        self._pairing_token = self._load_or_create_token()
        self._ui_session_key = secrets.token_urlsafe(32)

    def _load_or_create_token(self) -> str:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        if self.token_path.exists():
            token = self.token_path.read_text(encoding="utf-8").strip()
            if len(token) >= 24:
                return token
        token = secrets.token_urlsafe(32)
        self.token_path.write_text(token, encoding="utf-8")
        return token

    @property
    def pairing_token(self) -> str:
        with self._lock:
            return self._pairing_token

    @property
    def ui_session_key(self) -> str:
        with self._lock:
            return self._ui_session_key

    def rotate_pairing_token(self) -> str:
        """Generate and persist a new extension pairing token."""
        with self._lock:
            new_token = secrets.token_urlsafe(32)
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            self.token_path.write_text(new_token, encoding="utf-8")
            self._pairing_token = new_token
            return new_token

    def verify_extension_token(self, candidate: str | None) -> bool:
        if not candidate or not isinstance(candidate, str):
            return False
        with self._lock:
            return secrets.compare_digest(candidate.strip(), self._pairing_token)

    def verify_ui_key(self, candidate: str | None) -> bool:
        if not candidate or not isinstance(candidate, str):
            return False
        with self._lock:
            return secrets.compare_digest(candidate.strip(), self._ui_session_key)

    def verify_any(self, extension_token: str | None, ui_key: str | None) -> bool:
        return self.verify_extension_token(extension_token) or self.verify_ui_key(ui_key)


def require_auth(request: Request) -> None:
    """FastAPI dependency enforcing local auth via X-WebAspi-Token or X-WebAspi-UI-Key."""
    security: SecurityManager = request.app.state.security
    ext_token = request.headers.get("X-WebAspi-Token")
    ui_key = request.headers.get("X-WebAspi-UI-Key")

    if not security.verify_any(ext_token, ui_key):
        raise HTTPException(
            status_code=403,
            detail="Accès refusé : jeton WebAspi ou clé de session UI invalide.",
        )
