"""Local API authentication: mutual HMAC-SHA256 extension handshake, UI cookie+CSRF, and rate limiting."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from pathlib import Path

from fastapi import HTTPException, Request

from .config import TOKEN_PATH

UI_SESSION_COOKIE = "webaspi_ui_session"
_NONCE_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_MAX_SECRET_LEN = 256
_RATE_LIMIT_WINDOW_S = 60.0
_RATE_LIMIT_MAX_FAILURES = 20
_RATE_LIMIT_COOLDOWN_S = 15.0


def _ct_equal(a: str | None, b: str | None) -> bool:
    """Constant-time UTF-8 comparison that never raises TypeError on non-ASCII inputs."""
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    a_clean = a.strip()
    b_clean = b.strip()
    if not a_clean or not b_clean or len(a_clean) > _MAX_SECRET_LEN or len(b_clean) > _MAX_SECRET_LEN:
        return False
    return hmac.compare_digest(a_clean.encode("utf-8"), b_clean.encode("utf-8"))


def is_valid_nonce(nonce: str | None) -> bool:
    return isinstance(nonce, str) and bool(_NONCE_RE.match(nonce.strip()))


def make_server_proof(token: str, client_nonce: str, server_nonce: str) -> str:
    msg = f"webaspi-server-v1|{client_nonce}|{server_nonce}".encode("utf-8")
    return hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def make_client_proof(token: str, client_nonce: str, server_nonce: str, client_id: str) -> str:
    msg = f"webaspi-client-v1|{client_nonce}|{server_nonce}|{client_id}".encode("utf-8")
    return hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


class SecurityManager:
    """Manages persistent extension pairing token, mutual HMAC proofs, and RAM-only UI session secrets."""

    def __init__(self, token_path: Path = TOKEN_PATH) -> None:
        self._lock = threading.RLock()
        self.token_path = Path(token_path)
        self._pairing_token = self._load_or_create_token()
        self._ui_session_key = secrets.token_urlsafe(32)
        self._ui_cookie_secret = secrets.token_urlsafe(32)
        self._ui_csrf_token = secrets.token_urlsafe(32)
        self._boot_tickets: dict[str, float] = {}
        self._auth_failures: list[float] = []
        self._rate_limited_until: float = 0.0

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

    @property
    def ui_cookie_secret(self) -> str:
        with self._lock:
            return self._ui_cookie_secret

    @property
    def ui_csrf_token(self) -> str:
        with self._lock:
            return self._ui_csrf_token

    def rotate_pairing_token(self) -> str:
        """Generate and persist a new extension pairing token."""
        with self._lock:
            new_token = secrets.token_urlsafe(32)
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            self.token_path.write_text(new_token, encoding="utf-8")
            self._pairing_token = new_token
            return new_token

    # --- Rate limiting ---
    def is_rate_limited(self) -> bool:
        now = time.monotonic()
        with self._lock:
            if now < self._rate_limited_until:
                return True
            cutoff = now - _RATE_LIMIT_WINDOW_S
            if self._auth_failures:
                self._auth_failures = [ts for ts in self._auth_failures if ts >= cutoff]
            return False

    def record_auth_failure(self) -> None:
        now = time.monotonic()
        with self._lock:
            cutoff = now - _RATE_LIMIT_WINDOW_S
            self._auth_failures = [ts for ts in self._auth_failures if ts >= cutoff]
            self._auth_failures.append(now)
            if len(self._auth_failures) >= _RATE_LIMIT_MAX_FAILURES:
                self._rate_limited_until = now + _RATE_LIMIT_COOLDOWN_S
                self._auth_failures.clear()

    # --- Extension token & mutual HMAC ---
    def verify_extension_token(self, candidate: str | None) -> bool:
        with self._lock:
            return _ct_equal(candidate, self._pairing_token)

    def compute_server_proof(self, client_nonce: str, server_nonce: str) -> str:
        with self._lock:
            return make_server_proof(self._pairing_token, client_nonce, server_nonce)

    def verify_client_proof(
        self,
        client_nonce: str,
        server_nonce: str,
        client_id: str,
        candidate_proof: str | None,
    ) -> bool:
        if not isinstance(candidate_proof, str) or not client_id:
            return False
        with self._lock:
            expected = make_client_proof(self._pairing_token, client_nonce, server_nonce, client_id)
        return _ct_equal(candidate_proof.lower(), expected)

    # --- UI session secrets (header key OR HttpOnly cookie + CSRF) ---
    def verify_ui_key(self, candidate: str | None) -> bool:
        with self._lock:
            return _ct_equal(candidate, self._ui_session_key)

    def verify_ui_cookie(self, candidate: str | None) -> bool:
        with self._lock:
            return _ct_equal(candidate, self._ui_cookie_secret)

    def verify_ui_csrf(self, candidate: str | None) -> bool:
        with self._lock:
            return _ct_equal(candidate, self._ui_csrf_token)

    def issue_ui_boot_ticket(self, ttl_seconds: float = 120.0) -> str:
        """Issue a single-use short-lived ticket exchanged via POST /api/auth/ui-session (passed in URL fragment)."""
        now = time.monotonic()
        ticket = secrets.token_urlsafe(32)
        with self._lock:
            # Prune expired tickets
            self._boot_tickets = {k: exp for k, exp in self._boot_tickets.items() if exp > now}
            self._boot_tickets[ticket] = now + max(10.0, float(ttl_seconds))
        return ticket

    def consume_ui_boot_ticket(self, ticket: str | None) -> bool:
        if not isinstance(ticket, str):
            return False
        cleaned = ticket.strip()
        if not cleaned or len(cleaned) > _MAX_SECRET_LEN:
            return False
        now = time.monotonic()
        with self._lock:
            self._boot_tickets = {k: exp for k, exp in self._boot_tickets.items() if exp > now}
            exp = self._boot_tickets.pop(cleaned, None)
            return exp is not None and exp > now

    def verify_any(self, extension_token: str | None, ui_key: str | None) -> bool:
        return self.verify_extension_token(extension_token) or self.verify_ui_key(ui_key)


def require_ui_auth(request: Request) -> None:
    """FastAPI dependency strictly enforcing UI-only authority (rejects extension pairing token)."""
    security: SecurityManager = request.app.state.security
    if security.is_rate_limited():
        raise HTTPException(
            status_code=429,
            detail="Trop de tentatives d'authentification. Patiente quelques secondes.",
        )

    ui_key = request.headers.get("X-WebAspi-UI-Key")
    if ui_key and security.verify_ui_key(ui_key):
        return

    session_cookie = request.cookies.get(UI_SESSION_COOKIE)
    csrf_header = request.headers.get("X-WebAspi-CSRF")
    if session_cookie and csrf_header and security.verify_ui_cookie(session_cookie) and security.verify_ui_csrf(csrf_header):
        return

    security.record_auth_failure()
    raise HTTPException(
        status_code=403,
        detail="Accès refusé : session interface WebAspi invalide.",
    )


# Backward-compatible alias for internal callers — strictly UI-only (least privilege, WA-05).
require_auth = require_ui_auth
