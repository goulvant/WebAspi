"""FastAPI local bridge and WebSocket server for WebAspi."""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import APP_NAME, APP_VERSION, DB_PATH, EXTENSION_DIR, TOKEN_PATH, UI_DIR, get_ffmpeg_info
from .detector import analyze_target, is_valid_http_url
from .downloader import DownloadManager, open_file, open_in_file_manager
from .ephemeral import EphemeralMemoryStore
from .fs_browser import (
    assert_allowed_browse_or_output_path,
    create_subdirectory,
    list_directory,
    list_roots,
)
from .presets import (
    DEFAULT_PRESET_ID,
    get_default_preset,
    get_preset_by_id,
    is_builtin_preset,
    list_all_presets,
    validate_custom_preset,
)
from .security import SecurityManager, UI_SESSION_COOKIE, is_valid_nonce, require_ui_auth
from .storage import Storage
from .updater import check_ytdlp_update, get_ytdlp_version, update_ytdlp
from .ws_hub import CLIENT_ID_RE, DuplicateClientIdError, ExtensionNotConnectedError, ExtensionRpcError, WebSocketHub


class CaptureRequest(BaseModel):
    client_id: str | None = None
    tab_id: int | None = None


class ScrollRequest(BaseModel):
    client_id: str | None = None
    tab_id: int | None = None
    direction: str = "down"


class PresetPayload(BaseModel):
    name: str
    format: str = "mp4"
    quality: str = "best"
    subtitle_mode: str = "none"
    subtitle_lang: str | None = None
    embed_metadata: bool = False


class PickerResolveRequest(BaseModel):
    client_id: str | None = None
    tab_id: int | None = None
    norm_x: float | None = None
    norm_y: float | None = None
    zone: dict[str, Any] | None = None
    url: str | None = None
    page_url: str | None = None
    title: str | None = None
    allow_playlist: bool = False


class AnalyzeUrlRequest(BaseModel):
    url: str
    page_url: str | None = None
    client_id: str | None = None
    tab_id: int | None = None
    allow_playlist: bool = False


class DownloadRequest(BaseModel):
    url: str
    title: str | None = None
    page_url: str | None = None
    format: str | None = None
    quality: str | None = None
    format_spec: str | None = None
    playlist_item: int | None = None
    subtitle_mode: str | None = None
    subtitle_lang: str | None = None
    embed_metadata: bool | None = None
    clip_start: str | None = None
    clip_end: str | None = None
    title_customized: bool = False
    output_dir: str | None = None
    thumbnail: str | None = None
    source: str = "picker"
    client_id: str | None = None
    tab_id: int | None = None
    use_cookies: bool = True
    headers: dict[str, str] = Field(default_factory=dict)


class BatchDownloadRequest(BaseModel):
    items: list[DownloadRequest]


class DiscreetToggleRequest(BaseModel):
    enabled: bool


class MkdirRequest(BaseModel):
    parent_path: str
    name: str


class UiSessionRequest(BaseModel):
    ticket: str | None = None


class SettingsUpdate(BaseModel):
    download_dir: str | None = None
    organize_by_site: bool | None = None
    max_concurrent: int | None = None
    default_format: str | None = None
    default_quality: str | None = None
    default_subtitles: str | None = None
    default_preset_id: str | None = None
    default_embed_metadata: bool | None = None
    rate_limit_mbps: float | None = None
    auto_capture_on_focus: bool | None = None
    close_to_tray: bool | None = None
    discreet_mode: bool | None = None


def create_app(
    db_path: Path | str = DB_PATH,
    token_path: Path | str = TOKEN_PATH,
) -> FastAPI:
    security = SecurityManager(Path(token_path))
    ephemeral = EphemeralMemoryStore()
    storage = Storage(db_path=db_path, ephemeral=ephemeral)
    ws_hub = WebSocketHub()
    manager = DownloadManager(storage, ephemeral, on_update=ws_hub.broadcast_ui_sync)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        ws_hub.attach_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            manager.shutdown()
            ephemeral.purge_all()

    app = FastAPI(
        title=f"{APP_NAME} Local Bridge",
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.security = security
    app.state.ephemeral = ephemeral
    app.state.storage = storage
    app.state.ws_hub = ws_hub
    app.state.manager = manager
    app.state.bring_to_front = None

    async def handle_context_menu_action(client_id: str, payload: dict[str, Any]) -> None:
        mode = str(payload.get("mode") or "open_modal")
        tab_id = payload.get("tab_id")
        target_url = str(payload.get("url") or "").strip()
        page_url = str(payload.get("page_url") or target_url).strip()
        title = str(payload.get("title") or "").strip()
        media_src = str(payload.get("media_src") or "").strip() or None
        cookies = payload.get("cookies") if isinstance(payload.get("cookies"), list) else []
        streams = payload.get("streams") if isinstance(payload.get("streams"), list) else []

        if isinstance(tab_id, int):
            if cookies:
                ephemeral.set_tab_cookies(tab_id, cookies, client_id=client_id)
            if streams:
                ephemeral.set_tab_streams(tab_id, streams, client_id=client_id)

        if not is_valid_http_url(target_url):
            await ws_hub.broadcast_ui(
                "context_menu_toast",
                {"message": "Aucune URL vidéo valide détectée sur ce clic droit.", "kind": "error"},
            )
            return

        if mode == "quick_download":
            preset = get_default_preset(storage.get_settings())
            headers = {"Referer": page_url} if is_valid_http_url(page_url) else {}
            try:
                rec = manager.enqueue(
                    url=target_url,
                    page_url=page_url,
                    title=title or "Vidéo",
                    fmt=preset["format"],
                    quality=preset["quality"],
                    subtitle_mode=preset.get("subtitle_mode") or "none",
                    subtitle_lang=preset.get("subtitle_lang"),
                    embed_metadata=bool(preset.get("embed_metadata", False)),
                    source="context_menu",
                    headers=headers,
                    cookies=cookies or None,
                )
                await ws_hub.broadcast_ui(
                    "context_menu_toast",
                    {
                        "message": f"Ajouté ({preset['name']}) : {rec['title']}",
                        "kind": "success",
                    },
                )
            except ValueError as exc:
                await ws_hub.broadcast_ui(
                    "context_menu_toast",
                    {"message": str(exc), "kind": "error"},
                )
            return

        # mode == "open_modal"
        bring_fn = app.state.bring_to_front
        if callable(bring_fn):
            try:
                bring_fn()
            except Exception:
                pass
        await ws_hub.broadcast_ui("open_resolve_loading", {"title": title or target_url})
        headers = {"Referer": page_url} if is_valid_http_url(page_url) else {}
        result = await asyncio.to_thread(
            analyze_target,
            target_url,
            page_url=page_url,
            fallback_title=title or None,
            target_kind="context_menu",
            headers=headers,
            cookies=cookies,
            intercepted_streams=streams,
            allow_playlist=False,
            media_src=media_src,
        )
        result["client_id"] = client_id
        result["tab_id"] = tab_id
        result["source"] = "context_menu"
        await ws_hub.broadcast_ui("open_resolve_modal", result)

    ws_hub.set_context_menu_handler(handle_context_menu_action)

    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "127.0.0.1:47891", "localhost", "localhost:47891"],
    )

    _UI_CSP = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https: http:; "
        "connect-src 'self' ws://127.0.0.1:47891 ws://localhost:47891; "
        "object-src 'none'; "
        "base-uri 'none'; "
        "frame-ancestors 'none'"
    )

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Frame-Options", "DENY")
        path = request.url.path
        if path.startswith("/api/") or path == "/":
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        if path == "/":
            response.headers["Content-Security-Policy"] = _UI_CSP
        return response

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True}

    @app.post("/api/auth/ui-session")
    def exchange_ui_session(req: UiSessionRequest, request: Request, response: Response) -> dict[str, Any]:
        if security.is_rate_limited():
            raise HTTPException(
                status_code=429,
                detail="Trop de tentatives d'authentification. Patiente quelques secondes.",
            )
        cookie_ok = security.verify_ui_cookie(request.cookies.get(UI_SESSION_COOKIE))
        ticket_ok = security.consume_ui_boot_ticket(req.ticket) if req.ticket else False
        if not (cookie_ok or ticket_ok):
            security.record_auth_failure()
            raise HTTPException(status_code=403, detail="Ticket de session UI invalide ou expiré.")
        response.set_cookie(
            key=UI_SESSION_COOKIE,
            value=security.ui_cookie_secret,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return {"ok": True, "csrf_token": security.ui_csrf_token}

    @app.get("/api/bootstrap", dependencies=[Depends(require_ui_auth)])
    def bootstrap() -> dict[str, Any]:
        settings = storage.get_settings()
        return {
            "app": APP_NAME,
            "version": APP_VERSION,
            "settings": settings,
            "presets": list_all_presets(settings),
            "default_preset": get_default_preset(settings),
            "downloads": storage.list_downloads(),
            "extension": ws_hub.get_extension_status(),
            "extension_dir": str(EXTENSION_DIR),
            "ffmpeg": get_ffmpeg_info(),
            "ytdlp_version": get_ytdlp_version(),
            "latest_capture": ephemeral.get_capture(),
        }

    # --- Pairing token management (UI only) ---
    @app.get("/api/pairing/token", dependencies=[Depends(require_ui_auth)])
    def get_pairing_token() -> dict[str, Any]:
        return {"token": security.pairing_token}

    @app.post("/api/pairing/rotate", dependencies=[Depends(require_ui_auth)])
    async def rotate_pairing_token() -> dict[str, Any]:
        new_token = security.rotate_pairing_token()
        revoked_ids = await ws_hub.close_all_extensions(code=4003, reason="Pairing token rotated")
        for cid in revoked_ids:
            ephemeral.purge_client(cid)
        await ws_hub.broadcast_ui("pairing_rotated", {"ok": True, "revoked": len(revoked_ids)})
        return {"token": new_token, "revoked": len(revoked_ids)}

    # --- Browser RPC (multi-profile via extension WebSockets) ---
    @app.get("/api/browser/tabs", dependencies=[Depends(require_ui_auth)])
    async def browser_tabs() -> dict[str, Any]:
        try:
            tabs = await ws_hub.list_all_tabs(timeout=8.0)
            return {"tabs": tabs, "clients": ws_hub.get_extension_status()["clients"]}
        except ExtensionNotConnectedError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except ExtensionRpcError as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.post("/api/browser/capture", dependencies=[Depends(require_ui_auth)])
    async def browser_capture(req: CaptureRequest) -> dict[str, Any]:
        try:
            resolved_client_id, data = await ws_hub.call_extension(
                "capture_tab",
                {"tabId": req.tab_id} if req.tab_id is not None else {},
                client_id=req.client_id,
                timeout=15.0,
            )
        except ExtensionNotConnectedError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except ExtensionRpcError as exc:
            raise HTTPException(status_code=502, detail=str(exc))

        data["client_id"] = resolved_client_id
        data["profile_label"] = ws_hub.get_client_label(resolved_client_id)
        ephemeral.set_capture(data)
        stored = ephemeral.get_capture()
        return {"capture": stored}

    @app.post("/api/browser/scroll", dependencies=[Depends(require_ui_auth)])
    async def browser_scroll(req: ScrollRequest) -> dict[str, Any]:
        direction = str(req.direction or "down").strip().lower()
        if direction not in ("up", "down", "top"):
            raise HTTPException(status_code=400, detail="Direction de défilement invalide (up, down, top).")

        capture = ephemeral.get_capture() or {}
        client_id = req.client_id or capture.get("client_id")
        tab_id = req.tab_id if req.tab_id is not None else capture.get("tab_id")
        if tab_id is None:
            raise HTTPException(status_code=400, detail="Aucun onglet actif à faire défiler.")

        try:
            resolved_cid, _ = await ws_hub.call_extension(
                "scroll_tab",
                {"tabId": int(tab_id), "direction": direction},
                client_id=client_id,
                timeout=8.0,
            )
            resolved_cid, data = await ws_hub.call_extension(
                "capture_tab",
                {"tabId": int(tab_id)},
                client_id=resolved_cid,
                timeout=15.0,
            )
        except ExtensionNotConnectedError as exc:
            raise HTTPException(status_code=503, detail=str(exc))
        except ExtensionRpcError as exc:
            raise HTTPException(status_code=502, detail=str(exc))

        data["client_id"] = resolved_cid
        data["profile_label"] = ws_hub.get_client_label(resolved_cid)
        ephemeral.set_capture(data)
        return {"capture": ephemeral.get_capture()}

    @app.post("/api/picker/resolve", dependencies=[Depends(require_ui_auth)])
    async def picker_resolve(req: PickerResolveRequest) -> dict[str, Any]:
        capture = ephemeral.get_capture() or {}
        client_id = req.client_id or capture.get("client_id") or ws_hub.get_most_recent_client_id() or "default"
        tab_id = req.tab_id if req.tab_id is not None else capture.get("tab_id")
        page_url = req.page_url or capture.get("url") or ""
        target_url = req.url
        fallback_title = req.title
        target_kind = "url"
        media_src: str | None = None

        if req.zone:
            target_url = req.zone.get("url") or target_url
            fallback_title = req.zone.get("title") or fallback_title
            target_kind = str(req.zone.get("kind") or "thumbnail")
            media_src = req.zone.get("media_src") or None
        elif req.norm_x is not None and req.norm_y is not None and tab_id is not None:
            # Free-click inspection via extension content script elementsFromPoint()
            try:
                _, inspected = await ws_hub.call_extension(
                    "inspect_point",
                    {"tabId": tab_id, "normX": float(req.norm_x), "normY": float(req.norm_y)},
                    client_id=client_id,
                    timeout=8.0,
                )
                target_url = inspected.get("url") or page_url
                fallback_title = inspected.get("title") or fallback_title
                target_kind = str(inspected.get("kind") or "point")
                page_url = inspected.get("page_url") or page_url
                media_src = inspected.get("media_src") or None
            except (ExtensionNotConnectedError, ExtensionRpcError):
                target_url = target_url or page_url
                target_kind = "point"

        final_url = target_url or page_url
        if not is_valid_http_url(final_url):
            raise HTTPException(status_code=400, detail="Aucune URL vidéo valide trouvée à cet emplacement.")

        cookies = ephemeral.get_tab_cookies(tab_id, client_id=client_id)
        streams = ephemeral.get_tab_streams(tab_id, client_id=client_id)
        headers = {"Referer": page_url} if is_valid_http_url(page_url) else {}

        result = await asyncio.to_thread(
            analyze_target,
            final_url,
            page_url=page_url,
            fallback_title=fallback_title,
            target_kind=target_kind,
            headers=headers,
            cookies=cookies,
            intercepted_streams=streams,
            allow_playlist=req.allow_playlist,
            media_src=media_src,
        )
        result["tab_id"] = tab_id
        result["client_id"] = client_id
        return result

    @app.post("/api/picker/playlist", dependencies=[Depends(require_ui_auth)])
    async def picker_playlist(req: AnalyzeUrlRequest) -> dict[str, Any]:
        capture = ephemeral.get_capture() or {}
        client_id = req.client_id or capture.get("client_id") or ws_hub.get_most_recent_client_id() or "default"
        cookies = ephemeral.get_tab_cookies(req.tab_id, client_id=client_id)
        page_url = req.page_url or req.url
        headers = {"Referer": page_url} if is_valid_http_url(page_url) else {}
        try:
            res = await asyncio.to_thread(
                analyze_target,
                req.url,
                page_url=page_url,
                target_kind="playlist",
                headers=headers,
                cookies=cookies,
                allow_playlist=True,
            )
            res["client_id"] = client_id
            res["tab_id"] = req.tab_id
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/analyze/url", dependencies=[Depends(require_ui_auth)])
    async def analyze_url_endpoint(req: AnalyzeUrlRequest) -> dict[str, Any]:
        capture = ephemeral.get_capture() or {}
        client_id = req.client_id or capture.get("client_id") or ws_hub.get_most_recent_client_id() or "default"
        cookies = ephemeral.get_tab_cookies(req.tab_id, client_id=client_id)
        streams = ephemeral.get_tab_streams(req.tab_id, client_id=client_id)
        page_url = req.page_url or req.url
        headers = {"Referer": page_url} if is_valid_http_url(page_url) else {}
        try:
            res = await asyncio.to_thread(
                analyze_target,
                req.url,
                page_url=page_url,
                target_kind="url",
                headers=headers,
                cookies=cookies,
                intercepted_streams=streams,
                allow_playlist=req.allow_playlist,
            )
            res["client_id"] = client_id
            res["tab_id"] = req.tab_id
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # --- Downloads ---
    @app.get("/api/downloads", dependencies=[Depends(require_ui_auth)])
    def list_downloads() -> dict[str, Any]:
        return {"items": storage.list_downloads()}

    @app.post("/api/downloads", dependencies=[Depends(require_ui_auth)])
    def create_download(req: DownloadRequest) -> dict[str, Any]:
        capture = ephemeral.get_capture() or {}
        client_id = req.client_id or capture.get("client_id") or ws_hub.get_most_recent_client_id() or "default"
        cookies = ephemeral.get_tab_cookies(req.tab_id, client_id=client_id) if req.use_cookies else None
        headers = dict(req.headers)
        if req.page_url and "Referer" not in headers and is_valid_http_url(req.page_url):
            headers["Referer"] = req.page_url
        try:
            record = manager.enqueue(
                url=req.url,
                title=req.title,
                page_url=req.page_url,
                fmt=req.format,
                quality=req.quality,
                format_spec=req.format_spec,
                playlist_item=req.playlist_item,
                subtitle_mode=req.subtitle_mode,
                subtitle_lang=req.subtitle_lang,
                embed_metadata=req.embed_metadata,
                clip_start=req.clip_start,
                clip_end=req.clip_end,
                title_customized=req.title_customized,
                output_dir=req.output_dir,
                thumbnail=req.thumbnail,
                source=req.source,
                headers=headers,
                cookies=cookies,
            )
            return {"item": record}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/downloads/batch", dependencies=[Depends(require_ui_auth)])
    def create_batch_downloads(req: BatchDownloadRequest) -> dict[str, Any]:
        created = []
        capture = ephemeral.get_capture() or {}
        fallback_cid = capture.get("client_id") or ws_hub.get_most_recent_client_id() or "default"
        for entry in req.items:
            cid = entry.client_id or fallback_cid
            cookies = ephemeral.get_tab_cookies(entry.tab_id, client_id=cid) if entry.use_cookies else None
            headers = dict(entry.headers)
            if entry.page_url and "Referer" not in headers and is_valid_http_url(entry.page_url):
                headers["Referer"] = entry.page_url
            try:
                rec = manager.enqueue(
                    url=entry.url,
                    title=entry.title,
                    page_url=entry.page_url,
                    fmt=entry.format,
                    quality=entry.quality,
                    format_spec=entry.format_spec,
                    playlist_item=entry.playlist_item,
                    subtitle_mode=entry.subtitle_mode,
                    subtitle_lang=entry.subtitle_lang,
                    embed_metadata=entry.embed_metadata,
                    clip_start=entry.clip_start,
                    clip_end=entry.clip_end,
                    title_customized=entry.title_customized,
                    output_dir=entry.output_dir,
                    thumbnail=entry.thumbnail,
                    source=entry.source,
                    headers=headers,
                    cookies=cookies,
                )
                created.append(rec)
            except ValueError:
                continue
        return {"items": created, "count": len(created)}

    @app.post("/api/downloads/{dl_id}/cancel", dependencies=[Depends(require_ui_auth)])
    def cancel_download(dl_id: str) -> dict[str, Any]:
        item = manager.cancel(dl_id)
        if not item:
            raise HTTPException(status_code=404, detail="Téléchargement introuvable.")
        return {"item": item}

    @app.post("/api/downloads/{dl_id}/retry", dependencies=[Depends(require_ui_auth)])
    def retry_download(dl_id: str) -> dict[str, Any]:
        item = manager.retry(dl_id)
        if not item:
            raise HTTPException(status_code=404, detail="Téléchargement introuvable.")
        return {"item": item}

    @app.delete("/api/downloads/{dl_id}", dependencies=[Depends(require_ui_auth)])
    def delete_download(dl_id: str) -> dict[str, Any]:
        manager.cancel(dl_id)
        ok = storage.delete_download(dl_id)
        ws_hub.broadcast_ui_sync("downloads_updated", {"items": storage.list_downloads()})
        if not ok:
            raise HTTPException(status_code=404, detail="Téléchargement introuvable.")
        return {"ok": True}

    @app.post("/api/downloads/clear-history", dependencies=[Depends(require_ui_auth)])
    def clear_history() -> dict[str, Any]:
        removed = storage.clear_finished_history()
        ws_hub.broadcast_ui_sync("downloads_updated", {"items": storage.list_downloads()})
        return {"removed": removed}

    @app.post("/api/downloads/{dl_id}/open", dependencies=[Depends(require_ui_auth)])
    def open_downloaded(dl_id: str) -> dict[str, Any]:
        item = storage.get_download(dl_id)
        if (
            not item
            or not item.get("file_path")
            or not open_file(item["file_path"], expected_dir=item.get("output_dir"))
        ):
            raise HTTPException(status_code=404, detail="Fichier introuvable ou type non autorisé.")
        return {"ok": True}

    @app.post("/api/downloads/{dl_id}/reveal", dependencies=[Depends(require_ui_auth)])
    def reveal_downloaded(dl_id: str) -> dict[str, Any]:
        item = storage.get_download(dl_id)
        if not item:
            raise HTTPException(status_code=404, detail="Téléchargement introuvable.")
        target = item.get("file_path") or item.get("output_dir")
        if not target or not open_in_file_manager(target):
            raise HTTPException(status_code=404, detail="Dossier introuvable.")
        return {"ok": True}

    # --- Privacy ---
    @app.post("/api/privacy/discreet", dependencies=[Depends(require_ui_auth)])
    async def toggle_discreet(req: DiscreetToggleRequest) -> dict[str, Any]:
        updated = storage.update_settings({"discreet_mode": bool(req.enabled)})
        await ws_hub.broadcast_ui("settings_updated", {"settings": updated})
        return {"settings": updated}

    @app.post("/api/privacy/purge", dependencies=[Depends(require_ui_auth)])
    async def purge_all() -> dict[str, Any]:
        cancelled = manager.cancel_all_active()
        removed = storage.purge_history()
        await ws_hub.broadcast_ui("purged", {"removed": removed, "cancelled": cancelled})
        await ws_hub.broadcast_ui("downloads_updated", {"items": []})
        return {"ok": True, "removed": removed, "cancelled": cancelled}

    # --- Presets CRUD ---
    def _sync_default_fields(preset: dict[str, Any]) -> dict[str, Any]:
        return {
            "default_preset_id": preset["id"],
            "default_format": preset["format"],
            "default_quality": preset["quality"],
            "default_subtitles": preset.get("subtitle_mode") or "none",
            "default_embed_metadata": bool(preset.get("embed_metadata", False)),
        }

    @app.get("/api/presets", dependencies=[Depends(require_ui_auth)])
    def get_presets() -> dict[str, Any]:
        settings = storage.get_settings()
        return {
            "presets": list_all_presets(settings),
            "default_preset": get_default_preset(settings),
        }

    @app.post("/api/presets", dependencies=[Depends(require_ui_auth)])
    async def create_preset(req: PresetPayload) -> dict[str, Any]:
        try:
            preset = validate_custom_preset(req.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        settings = storage.get_settings()
        custom = list(settings.get("custom_presets") or [])
        custom.append(preset)
        updated = storage.update_settings({"custom_presets": custom})
        presets = list_all_presets(updated)
        await ws_hub.broadcast_ui("presets_updated", {"presets": presets, "default_preset": get_default_preset(updated)})
        return {"preset": preset, "presets": presets, "default_preset": get_default_preset(updated)}

    @app.put("/api/presets/{preset_id}", dependencies=[Depends(require_ui_auth)])
    async def update_preset(preset_id: str, req: PresetPayload) -> dict[str, Any]:
        if is_builtin_preset(preset_id):
            raise HTTPException(status_code=400, detail="Les préréglages intégrés ne peuvent pas être modifiés.")
        settings = storage.get_settings()
        custom = list(settings.get("custom_presets") or [])
        idx = next((i for i, p in enumerate(custom) if isinstance(p, dict) and p.get("id") == preset_id), -1)
        if idx < 0:
            raise HTTPException(status_code=404, detail="Préréglage introuvable.")
        try:
            updated_preset = validate_custom_preset(req.model_dump(), preset_id=preset_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        custom[idx] = updated_preset
        updates: dict[str, Any] = {"custom_presets": custom}
        if settings.get("default_preset_id") == preset_id:
            updates.update(_sync_default_fields(updated_preset))
        updated_settings = storage.update_settings(updates)
        presets = list_all_presets(updated_settings)
        await ws_hub.broadcast_ui("settings_updated", {"settings": updated_settings})
        await ws_hub.broadcast_ui("presets_updated", {"presets": presets, "default_preset": get_default_preset(updated_settings)})
        return {"preset": updated_preset, "presets": presets, "default_preset": get_default_preset(updated_settings)}

    @app.delete("/api/presets/{preset_id}", dependencies=[Depends(require_ui_auth)])
    async def delete_preset(preset_id: str) -> dict[str, Any]:
        if is_builtin_preset(preset_id):
            raise HTTPException(status_code=400, detail="Les préréglages intégrés ne peuvent pas être supprimés.")
        settings = storage.get_settings()
        custom = list(settings.get("custom_presets") or [])
        new_custom = [p for p in custom if not (isinstance(p, dict) and p.get("id") == preset_id)]
        if len(new_custom) == len(custom):
            raise HTTPException(status_code=404, detail="Préréglage introuvable.")
        updates: dict[str, Any] = {"custom_presets": new_custom}
        if settings.get("default_preset_id") == preset_id:
            fallback = get_preset_by_id({"custom_presets": new_custom}, DEFAULT_PRESET_ID) or get_default_preset({})
            updates.update(_sync_default_fields(fallback))
        updated_settings = storage.update_settings(updates)
        presets = list_all_presets(updated_settings)
        await ws_hub.broadcast_ui("settings_updated", {"settings": updated_settings})
        await ws_hub.broadcast_ui("presets_updated", {"presets": presets, "default_preset": get_default_preset(updated_settings)})
        return {"ok": True, "presets": presets, "default_preset": get_default_preset(updated_settings)}

    @app.post("/api/presets/{preset_id}/default", dependencies=[Depends(require_ui_auth)])
    async def set_default_preset(preset_id: str) -> dict[str, Any]:
        settings = storage.get_settings()
        preset = get_preset_by_id(settings, preset_id)
        if not preset:
            raise HTTPException(status_code=404, detail="Préréglage introuvable.")
        updated_settings = storage.update_settings(_sync_default_fields(preset))
        presets = list_all_presets(updated_settings)
        await ws_hub.broadcast_ui("settings_updated", {"settings": updated_settings})
        await ws_hub.broadcast_ui("presets_updated", {"presets": presets, "default_preset": get_default_preset(updated_settings)})
        return {"settings": updated_settings, "presets": presets, "default_preset": get_default_preset(updated_settings)}

    # --- Settings & Maintenance ---
    @app.get("/api/settings", dependencies=[Depends(require_ui_auth)])
    def get_settings() -> dict[str, Any]:
        return {
            "settings": storage.get_settings(),
            "ffmpeg": get_ffmpeg_info(),
            "ytdlp_version": get_ytdlp_version(),
        }

    @app.put("/api/settings", dependencies=[Depends(require_ui_auth)])
    async def update_settings(req: SettingsUpdate) -> dict[str, Any]:
        payload = {k: v for k, v in req.model_dump().items() if v is not None}
        if "download_dir" in payload:
            try:
                safe_dir = assert_allowed_browse_or_output_path(payload["download_dir"], for_write=True)
                safe_dir.mkdir(parents=True, exist_ok=True)
                payload["download_dir"] = str(safe_dir)
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc))
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Dossier invalide : {exc}")
        if "rate_limit_mbps" in payload:
            rl = float(payload["rate_limit_mbps"])
            if rl < 0:
                raise HTTPException(status_code=400, detail="La limite de bande passante doit être >= 0.")
            payload["rate_limit_mbps"] = round(rl, 2)
        if "max_concurrent" in payload:
            payload["max_concurrent"] = max(1, min(6, int(payload["max_concurrent"])))
            manager.update_concurrency(payload["max_concurrent"])
        updated = storage.update_settings(payload)
        await ws_hub.broadcast_ui("settings_updated", {"settings": updated})
        return {"settings": updated}

    @app.post("/api/open-folder", dependencies=[Depends(require_ui_auth)])
    def open_output_folder() -> dict[str, Any]:
        folder = storage.get_settings()["download_dir"]
        Path(folder).mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]
        return {"ok": True, "path": folder}

    @app.post("/api/open-extension-folder", dependencies=[Depends(require_ui_auth)])
    def open_extension_folder() -> dict[str, Any]:
        if EXTENSION_DIR.exists() and os.name == "nt":
            os.startfile(str(EXTENSION_DIR))  # type: ignore[attr-defined]
        return {"ok": True, "path": str(EXTENSION_DIR)}

    @app.post("/api/ytdlp/check", dependencies=[Depends(require_ui_auth)])
    async def ytdlp_check() -> dict[str, Any]:
        return await asyncio.to_thread(check_ytdlp_update)

    @app.post("/api/ytdlp/update", dependencies=[Depends(require_ui_auth)])
    async def ytdlp_update() -> dict[str, Any]:
        return await asyncio.to_thread(update_ytdlp)

    # --- Dark-themed local folder browser ---
    @app.get("/api/fs/roots", dependencies=[Depends(require_ui_auth)])
    def fs_roots() -> dict[str, Any]:
        return list_roots(storage.get_settings().get("download_dir"))

    @app.get("/api/fs/list", dependencies=[Depends(require_ui_auth)])
    def fs_list(path: str | None = None) -> dict[str, Any]:
        try:
            return list_directory(path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/fs/mkdir", dependencies=[Depends(require_ui_auth)])
    def fs_mkdir(req: MkdirRequest) -> dict[str, Any]:
        try:
            return create_subdirectory(req.parent_path, req.name)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"Impossible de créer le dossier : {exc}")

    # --- WebSockets ---
    _ALLOWED_UI_ORIGINS = {"http://127.0.0.1:47891", "http://localhost:47891"}

    @app.websocket("/ws/ui")
    async def ws_ui(ws: WebSocket) -> None:
        # Never accept UI secret in URL query string (WA-06)
        if "ui_key" in ws.query_params:
            await ws.close(code=4003, reason="UI key in URL forbidden")
            return

        origin = (ws.headers.get("origin") or "").strip().lower().rstrip("/")
        if origin and origin not in _ALLOWED_UI_ORIGINS:
            await ws.close(code=4003, reason="Untrusted Origin")
            return

        ui_key_hdr = ws.headers.get("X-WebAspi-UI-Key")
        session_cookie = ws.cookies.get(UI_SESSION_COOKIE)
        authed_header = bool(ui_key_hdr and security.verify_ui_key(ui_key_hdr))
        authed_cookie = bool(origin in _ALLOWED_UI_ORIGINS and session_cookie and security.verify_ui_cookie(session_cookie))

        if not (authed_header or authed_cookie):
            security.record_auth_failure()
            await ws.close(code=4003, reason="Invalid UI session")
            return

        await ws.accept()
        await ws_hub.register_ui(ws)
        try:
            await ws.send_json(
                {
                    "type": "hello",
                    "payload": {
                        "extension": ws_hub.get_extension_status(),
                        "settings": storage.get_settings(),
                    },
                }
            )
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            ws_hub.unregister_ui(ws)

    @app.websocket("/ws/extension")
    async def ws_extension(ws: WebSocket) -> None:
        import secrets as _secrets

        origin = (ws.headers.get("origin") or "").strip().lower()
        if origin and not origin.startswith(("chrome-extension://", "moz-extension://")):
            await ws.close(code=4003, reason="Untrusted extension origin")
            return

        await ws.accept()
        # Step 1: Receive client hello with nonce (no secret sent over loopback!)
        try:
            hello_msg = await asyncio.wait_for(ws.receive_json(), timeout=5.0)
        except Exception:
            await ws.close(code=4003, reason="Handshake timeout")
            return

        if not isinstance(hello_msg, dict) or hello_msg.get("type") != "hello":
            await ws.send_json({"type": "auth_error", "error": "Authentification mutuelle requise (mets à jour l'extension v1.0.2)."})
            await ws.close(code=4003, reason="Mutual HMAC handshake required")
            return

        client_nonce = str(hello_msg.get("client_nonce") or "").strip()
        if not is_valid_nonce(client_nonce):
            await ws.send_json({"type": "auth_error", "error": "Nonce client invalide."})
            await ws.close(code=4003, reason="Invalid client nonce")
            return

        # Step 2: Send server challenge + HMAC proof proving possession of pairing token
        server_nonce = _secrets.token_urlsafe(32)
        server_proof = security.compute_server_proof(client_nonce, server_nonce)
        await ws.send_json(
            {
                "type": "challenge",
                "server_nonce": server_nonce,
                "server_proof": server_proof,
            }
        )

        # Step 3: Receive client HMAC proof + profile info
        try:
            auth_resp = await asyncio.wait_for(ws.receive_json(), timeout=5.0)
        except Exception:
            await ws.close(code=4003, reason="Challenge response timeout")
            return

        if not isinstance(auth_resp, dict) or auth_resp.get("type") != "auth_response":
            await ws.close(code=4003, reason="Invalid auth response")
            return

        info = auth_resp.get("info") if isinstance(auth_resp.get("info"), dict) else {}
        client_id = str(info.get("client_id") or "").strip()
        if not client_id or not CLIENT_ID_RE.match(client_id):
            await ws.send_json({"type": "auth_error", "error": "Identifiant de profil invalide."})
            await ws.close(code=4003, reason="Invalid client_id")
            return

        client_proof = auth_resp.get("client_proof")
        if not security.verify_client_proof(client_nonce, server_nonce, client_id, client_proof):
            security.record_auth_failure()
            await ws.send_json({"type": "auth_error", "error": "Preuve d'authentification invalide."})
            await ws.close(code=4003, reason="Invalid client HMAC proof")
            return

        reconnect_token = auth_resp.get("reconnect_token")
        try:
            registered_cid, new_reconnect_token = await ws_hub.register_extension(
                ws,
                info=info,
                reconnect_token=reconnect_token if isinstance(reconnect_token, str) else None,
            )
        except DuplicateClientIdError as exc:
            await ws.send_json({"type": "auth_error", "error": str(exc)})
            await ws.close(code=4009, reason="Duplicate client_id")
            return
        except ValueError as exc:
            await ws.send_json({"type": "auth_error", "error": str(exc)})
            await ws.close(code=4003, reason="Invalid profile info")
            return

        await ws.send_json(
            {
                "type": "auth_ok",
                "version": APP_VERSION,
                "client_id": registered_cid,
                "reconnect_token": new_reconnect_token,
            }
        )

        try:
            while True:
                data = await ws.receive_json()
                if isinstance(data, dict):
                    await ws_hub.handle_extension_message(ws, data)
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            removed_cid = await ws_hub.unregister_extension(ws)
            if removed_cid:
                ephemeral.purge_client(removed_cid)

    # --- Static UI ---
    if UI_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(str(UI_DIR / "index.html"))

    return app
