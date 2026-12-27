"""Multi-profile WebSocket Hub bridging desktop UI clients and Chrome/Edge extension RPCs."""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from fastapi import WebSocket


class ExtensionNotConnectedError(RuntimeError):
    """Raised when an RPC call requires a browser extension profile that is not connected."""


class ExtensionRpcError(RuntimeError):
    """Raised when a browser extension returns an error payload for an RPC call."""


class WebSocketHub:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ui_clients: set[WebSocket] = set()
        # client_id -> {client_id, ws, browser, profile_name, version, connected_at, last_focused_at, slot_number}
        self._extensions: dict[str, dict[str, Any]] = {}
        self._ws_to_client_id: dict[WebSocket, str] = {}
        self._slot_counter: int = 0
        # req_id -> (client_id, future)
        self._pending: dict[str, tuple[str, asyncio.Future[dict[str, Any]]]] = {}
        self._context_menu_handler = None

    def set_context_menu_handler(self, handler) -> None:
        self._context_menu_handler = handler

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    @property
    def extension_connected(self) -> bool:
        return len(self._extensions) > 0

    def _compute_profile_label(self, entry: dict[str, Any], total_clients: int) -> str:
        browser = str(entry.get("browser") or "Chrome").strip() or "Chrome"
        pname = str(entry.get("profile_name") or "").strip()
        if pname:
            return f"{browser} — {pname}"
        if total_clients > 1:
            return f"{browser} — Profil {entry.get('slot_number', 1)}"
        return browser

    def get_client_label(self, client_id: str | None) -> str:
        if not client_id or client_id not in self._extensions:
            return ""
        return self._compute_profile_label(self._extensions[client_id], len(self._extensions))

    def get_most_recent_client_id(self) -> str | None:
        if not self._extensions:
            return None
        best = max(
            self._extensions.values(),
            key=lambda e: (float(e.get("last_focused_at") or 0.0), float(e.get("connected_at") or 0.0)),
        )
        return str(best["client_id"])

    def get_extension_status(self) -> dict[str, Any]:
        total = len(self._extensions)
        clients: list[dict[str, Any]] = []
        for entry in sorted(
            self._extensions.values(),
            key=lambda e: (float(e.get("last_focused_at") or 0.0), float(e.get("connected_at") or 0.0)),
            reverse=True,
        ):
            clients.append(
                {
                    "client_id": entry["client_id"],
                    "browser": entry["browser"],
                    "profile_name": entry["profile_name"],
                    "profile_label": self._compute_profile_label(entry, total),
                    "version": entry["version"],
                    "connected_at": entry["connected_at"],
                    "last_focused_at": entry["last_focused_at"],
                }
            )
        return {
            "connected": total > 0,
            "count": total,
            "clients": clients,
            "info": clients[0] if clients else {},
        }

    # --- UI WebSockets ---
    async def register_ui(self, ws: WebSocket) -> None:
        self._loop = asyncio.get_running_loop()
        self._ui_clients.add(ws)

    def unregister_ui(self, ws: WebSocket) -> None:
        self._ui_clients.discard(ws)

    async def broadcast_ui(self, event_type: str, payload: Any = None) -> None:
        message = {"type": event_type, "payload": payload, "ts": time.time()}
        dead: list[WebSocket] = []
        for ws in list(self._ui_clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._ui_clients.discard(ws)

    def broadcast_ui_sync(self, event_type: str, payload: Any = None) -> None:
        """Thread-safe broadcast callable from worker threads (e.g., DownloadManager)."""
        loop = self._loop
        if not loop or loop.is_closed() or not self._ui_clients:
            return
        try:
            asyncio.run_coroutine_threadsafe(self.broadcast_ui(event_type, payload), loop)
        except Exception:
            pass

    # --- Extension WebSockets (multi-profile) ---
    async def register_extension(self, ws: WebSocket, info: dict[str, Any] | None = None) -> str:
        self._loop = asyncio.get_running_loop()
        raw = info or {}
        client_id = str(raw.get("client_id") or "").strip() or f"client_{uuid.uuid4().hex[:8]}"
        now = time.time()

        old_entry = self._extensions.get(client_id)
        if old_entry:
            slot_number = int(old_entry.get("slot_number", 1))
            old_ws = old_entry.get("ws")
            if old_ws and old_ws is not ws:
                self._ws_to_client_id.pop(old_ws, None)
                try:
                    await old_ws.close(code=1000, reason="Replaced by reconnection of same profile")
                except Exception:
                    pass
        else:
            self._slot_counter += 1
            slot_number = self._slot_counter

        self._extensions[client_id] = {
            "client_id": client_id,
            "ws": ws,
            "browser": str(raw.get("browser") or "Chrome").strip() or "Chrome",
            "profile_name": str(raw.get("profile_name") or "").strip()[:60],
            "version": str(raw.get("version") or "").strip(),
            "connected_at": now,
            "last_focused_at": now,
            "slot_number": slot_number,
        }
        self._ws_to_client_id[ws] = client_id
        await self.broadcast_ui("extension_status", self.get_extension_status())
        return client_id

    async def unregister_extension(self, ws: WebSocket) -> str | None:
        client_id = self._ws_to_client_id.pop(ws, None)
        if not client_id:
            return None
        entry = self._extensions.get(client_id)
        if not entry or entry.get("ws") is not ws:
            # Already replaced by a newer socket for the same client_id
            return None

        self._extensions.pop(client_id, None)
        for req_id, (req_cid, fut) in list(self._pending.items()):
            if req_cid == client_id:
                if not fut.done():
                    fut.set_exception(ExtensionNotConnectedError("Ce profil navigateur s'est déconnecté."))
                self._pending.pop(req_id, None)

        await self.broadcast_ui("extension_status", self.get_extension_status())
        return client_id

    async def handle_extension_message(self, ws: WebSocket, data: dict[str, Any]) -> None:
        client_id = self._ws_to_client_id.get(ws)
        msg_type = data.get("type")

        if msg_type == "rpc_response":
            req_id = data.get("req_id")
            pending = self._pending.pop(req_id, None) if req_id else None
            if pending:
                _, fut = pending
                if not fut.done():
                    if data.get("ok"):
                        fut.set_result(data.get("data") or {})
                    else:
                        fut.set_exception(
                            ExtensionRpcError(str(data.get("error") or "Erreur RPC extension."))
                        )
        elif msg_type == "profile_focused":
            if client_id and client_id in self._extensions:
                self._extensions[client_id]["last_focused_at"] = time.time()
        elif msg_type == "update_info":
            if client_id and client_id in self._extensions:
                info = data.get("info") or {}
                if "profile_name" in info:
                    self._extensions[client_id]["profile_name"] = str(info.get("profile_name") or "").strip()[:60]
                if "browser" in info and info.get("browser"):
                    self._extensions[client_id]["browser"] = str(info["browser"]).strip()
                await self.broadcast_ui("extension_status", self.get_extension_status())
        elif msg_type == "tabs_changed":
            payload = dict(data.get("payload") or {})
            if client_id:
                payload.setdefault("client_id", client_id)
                if "requestCaptureTabId" in payload:
                    payload.setdefault("requestCaptureClientId", client_id)
            await self.broadcast_ui("tabs_changed", payload)
        elif msg_type == "context_menu_action":
            payload = dict(data.get("payload") or {})
            if client_id:
                payload.setdefault("client_id", client_id)
            handler = self._context_menu_handler
            if handler is not None:
                async def _dispatch_ctx() -> None:
                    try:
                        await handler(client_id or str(payload.get("client_id") or "default"), payload)
                    except Exception:
                        pass
                asyncio.create_task(_dispatch_ctx())
        elif msg_type == "ping":
            try:
                await ws.send_json({"type": "pong", "ts": time.time()})
            except Exception:
                pass

    async def call_extension(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
        client_id: str | None = None,
        timeout: float = 15.0,
    ) -> tuple[str, dict[str, Any]]:
        if not self._extensions:
            raise ExtensionNotConnectedError(
                "Extension navigateur non connectée. Ouvre Chrome/Edge et vérifie l'appairage."
            )
        if client_id is not None:
            if client_id not in self._extensions:
                raise ExtensionNotConnectedError("Ce profil navigateur n'est plus connecté.")
            target_id = client_id
        else:
            target_id = self.get_most_recent_client_id() or next(iter(self._extensions))

        ws = self._extensions[target_id]["ws"]
        req_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = (target_id, fut)

        try:
            await ws.send_json(
                {
                    "type": "rpc_request",
                    "req_id": req_id,
                    "action": action,
                    "payload": payload or {},
                }
            )
            result = await asyncio.wait_for(fut, timeout=timeout)
            return target_id, result
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            raise ExtensionRpcError(
                f"Délai dépassé en attendant la réponse de l'extension ({action})."
            )
        except Exception:
            self._pending.pop(req_id, None)
            raise

    async def list_all_tabs(self, timeout: float = 8.0) -> list[dict[str, Any]]:
        if not self._extensions:
            raise ExtensionNotConnectedError(
                "Extension navigateur non connectée. Ouvre Chrome/Edge et vérifie l'appairage."
            )
        ordered = sorted(
            self._extensions.values(),
            key=lambda e: (float(e.get("last_focused_at") or 0.0), float(e.get("connected_at") or 0.0)),
            reverse=True,
        )
        total = len(ordered)

        async def fetch_one(cid: str) -> tuple[str, dict[str, Any]]:
            return await self.call_extension("list_tabs", {}, client_id=cid, timeout=timeout)

        results = await asyncio.gather(
            *(fetch_one(e["client_id"]) for e in ordered),
            return_exceptions=True,
        )

        merged: list[dict[str, Any]] = []
        for entry, res in zip(ordered, results):
            if isinstance(res, Exception):
                continue
            cid, data = res
            label = self._compute_profile_label(entry, total)
            for tab in data.get("tabs") or []:
                t = dict(tab)
                t["client_id"] = cid
                t["profile_label"] = label
                t["tab_key"] = f"{cid}:{t.get('id')}"
                merged.append(t)
        return merged
