"""100% RAM-only ephemeral store for screenshots, cookies, and discreet downloads (multi-profile isolated)."""
from __future__ import annotations

import copy
import io
import threading
import time
from typing import Any


def _clean_cookie_field(val: Any) -> str:
    return str(val or "").replace("\r", "").replace("\n", "").replace("\t", "")


def cookies_to_netscape(cookies: list[dict[str, Any]] | None) -> str:
    """Convert Chrome/Edge cookies.getAll() entries to Netscape HTTP Cookie File format."""
    if not cookies:
        return ""
    lines = ["# Netscape HTTP Cookie File", "# Generated strictly in RAM by WebAspi"]
    for c in cookies:
        name = _clean_cookie_field(c.get("name")).strip()
        value = _clean_cookie_field(c.get("value"))
        domain = _clean_cookie_field(c.get("domain")).strip()
        if not name or not domain:
            continue
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        path = _clean_cookie_field(c.get("path") or "/") or "/"
        secure = "TRUE" if c.get("secure") else "FALSE"
        exp = c.get("expirationDate")
        if exp is None:
            expires = "2147483647"
        else:
            try:
                expires = str(max(0, int(float(exp))))
            except (ValueError, TypeError):
                expires = "2147483647"
        lines.append("\t".join([domain, include_subdomains, path, secure, expires, name, value]))
    return "\n".join(lines) + "\n"


def build_cookiefile_buffer(cookies: list[dict[str, Any]] | None) -> io.StringIO | None:
    """Build an in-memory StringIO Netscape cookie buffer accepted by yt-dlp."""
    if not cookies:
        return None
    text = cookies_to_netscape(cookies)
    if text.count("\n") <= 2:
        return None
    return io.StringIO(text)


class EphemeralMemoryStore:
    """Thread-safe RAM-only storage isolated by (client_id, tab_id). Never written to disk."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._latest_capture: dict[str, Any] | None = None
        # Keys are strictly (client_id, tab_id)
        self._tab_cookies: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self._tab_streams: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self._job_cookies: dict[str, list[dict[str, Any]]] = {}
        self._discreet_downloads: dict[str, dict[str, Any]] = {}

    # --- Captures ---
    def set_capture(self, capture: dict[str, Any]) -> None:
        with self._lock:
            stored = copy.deepcopy(capture)
            stored.setdefault("captured_at", time.time())
            client_id = str(stored.get("client_id") or "default")
            stored["client_id"] = client_id
            # Strip raw cookies out of capture payload before exposing/caching it
            cookies = stored.pop("cookies", None)
            tab_id = stored.get("tab_id")
            if isinstance(tab_id, int) and cookies is not None:
                self._tab_cookies[(client_id, tab_id)] = list(cookies)
            streams = stored.get("streams")
            if isinstance(tab_id, int) and isinstance(streams, list):
                self._tab_streams[(client_id, tab_id)] = copy.deepcopy(streams)
            self._latest_capture = stored

    def get_capture(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._latest_capture:
                return None
            return copy.deepcopy(self._latest_capture)

    # --- Tab cookies & intercepted streams (isolated by client_id) ---
    def set_tab_cookies(self, tab_id: int, cookies: list[dict[str, Any]], client_id: str = "default") -> None:
        with self._lock:
            self._tab_cookies[(str(client_id or "default"), int(tab_id))] = copy.deepcopy(cookies)

    def get_tab_cookies(self, tab_id: int | None, client_id: str | None = None) -> list[dict[str, Any]]:
        if tab_id is None:
            return []
        tid = int(tab_id)
        with self._lock:
            if client_id is not None:
                # Strict isolation: NEVER fall back to another browser profile
                return copy.deepcopy(self._tab_cookies.get((str(client_id), tid), []))
            # Legacy compatibility when client_id is omitted
            if ("default", tid) in self._tab_cookies:
                return copy.deepcopy(self._tab_cookies[("default", tid)])
            if self._latest_capture and self._latest_capture.get("tab_id") == tid:
                cid = str(self._latest_capture.get("client_id") or "default")
                return copy.deepcopy(self._tab_cookies.get((cid, tid), []))
            matches = [v for (_, t), v in self._tab_cookies.items() if t == tid]
            return copy.deepcopy(matches[0]) if len(matches) == 1 else []

    def set_tab_streams(self, tab_id: int, streams: list[dict[str, Any]], client_id: str = "default") -> None:
        with self._lock:
            self._tab_streams[(str(client_id or "default"), int(tab_id))] = copy.deepcopy(streams)

    def get_tab_streams(self, tab_id: int | None, client_id: str | None = None) -> list[dict[str, Any]]:
        if tab_id is None:
            return []
        tid = int(tab_id)
        with self._lock:
            if client_id is not None:
                return copy.deepcopy(self._tab_streams.get((str(client_id), tid), []))
            if ("default", tid) in self._tab_streams:
                return copy.deepcopy(self._tab_streams[("default", tid)])
            if self._latest_capture and self._latest_capture.get("tab_id") == tid:
                cid = str(self._latest_capture.get("client_id") or "default")
                return copy.deepcopy(self._tab_streams.get((cid, tid), []))
            matches = [v for (_, t), v in self._tab_streams.items() if t == tid]
            return copy.deepcopy(matches[0]) if len(matches) == 1 else []

    def purge_client(self, client_id: str) -> None:
        """Remove all RAM cookies/streams belonging to a disconnected browser profile."""
        cid = str(client_id)
        with self._lock:
            for key in [k for k in self._tab_cookies if k[0] == cid]:
                self._tab_cookies.pop(key, None)
            for key in [k for k in self._tab_streams if k[0] == cid]:
                self._tab_streams.pop(key, None)
            if self._latest_capture and self._latest_capture.get("client_id") == cid:
                self._latest_capture = None

    # --- Per-download job cookies (wiped once job ends) ---
    def set_job_cookies(self, job_id: str, cookies: list[dict[str, Any]]) -> None:
        with self._lock:
            if cookies:
                self._job_cookies[job_id] = copy.deepcopy(cookies)

    def get_job_cookies(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._job_cookies.get(job_id, []))

    def pop_job_cookies(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return self._job_cookies.pop(job_id, [])

    # --- Discreet downloads (RAM only) ---
    def create_discreet_download(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            stored = copy.deepcopy(record)
            stored["discreet"] = True
            stored["thumbnail"] = None
            self._discreet_downloads[stored["id"]] = stored
            return copy.deepcopy(stored)

    def update_discreet_download(self, dl_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            rec = self._discreet_downloads.get(dl_id)
            if not rec:
                return None
            rec.update(fields)
            rec["thumbnail"] = None
            rec["updated_at"] = time.time()
            return copy.deepcopy(rec)

    def get_discreet_download(self, dl_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._discreet_downloads.get(dl_id)
            return copy.deepcopy(rec) if rec else None

    def list_discreet_downloads(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [copy.deepcopy(v) for v in self._discreet_downloads.values()]
        items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return items

    def delete_discreet_download(self, dl_id: str) -> bool:
        with self._lock:
            return self._discreet_downloads.pop(dl_id, None) is not None

    def purge_all(self) -> None:
        """Immediately erase all captures, cookies, streams, and discreet history from RAM."""
        with self._lock:
            self._latest_capture = None
            self._tab_cookies.clear()
            self._tab_streams.clear()
            self._job_cookies.clear()
            self._discreet_downloads.clear()
