"""Concurrent download manager with RAM-only cookies, duplicate numbering, site folders, and subtitles."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import yt_dlp
from yt_dlp.utils import DownloadError, download_range_func

from .config import find_ffmpeg_dir, get_ytdlp_js_opts
from .detector import DEFAULT_UA, extract_site_name, is_valid_http_url, normalize_social_url
from .ephemeral import EphemeralMemoryStore, build_cookiefile_buffer
from .fs_browser import assert_allowed_browse_or_output_path
from .net_safety import assert_public_http_url, install_ytdlp_ssrf_guard
from .storage import Storage

_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WIN_RESERVED_RE = re.compile(r"^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])$", re.IGNORECASE)
VALID_AUDIO_BITRATES = {"320", "256", "192", "128", "96"}
SAFE_OPEN_EXTENSIONS = frozenset(
    {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".mp3", ".m4a", ".opus", ".ogg", ".wav", ".flac", ".srt", ".vtt"}
)


def escape_outtmpl_literal(value: str) -> str:
    """Escape yt-dlp outtmpl metacharacters ('%' and '$') as defense in depth."""
    return str(value or "").replace("%", "%%").replace("$", "$$")


def resolve_audio_bitrate(quality: str | None) -> str:
    """Map requested audio quality to an FFmpegExtractAudio kbps target."""
    q = str(quality or "").strip().lower()
    if q in VALID_AUDIO_BITRATES:
        return q
    if q == "best":
        return "320"
    return "192"


_TIMESTAMP_RE = re.compile(r"^(?:(\d{1,3}):)?(\d{1,2}):(\d{2}(?:\.\d+)?)$")


def parse_timestamp_seconds(ts: str | None) -> float | None:
    """Parse HH:MM:SS or MM:SS (optional decimals) into seconds. Returns None if empty."""
    raw = str(ts or "").strip()
    if not raw:
        return None
    if raw.startswith("-"):
        raise ValueError(f"Horodatage négatif non autorisé : « {raw} ».")
    match = _TIMESTAMP_RE.match(raw)
    if not match:
        raise ValueError(
            f"Format horaire invalide : « {raw} ». Utilise HH:MM:SS (ex. 00:01:30) ou MM:SS (ex. 01:30)."
        )
    hours_s, mins_s, secs_s = match.groups()
    hours = int(hours_s) if hours_s is not None else 0
    mins = int(mins_s)
    secs = float(secs_s)
    if mins >= 60 or secs >= 60.0:
        raise ValueError(f"Minutes ou secondes hors plage dans « {raw} » (attendu 00–59).")
    return hours * 3600.0 + mins * 60.0 + secs


def format_timestamp_hms(seconds: float) -> str:
    """Format non-negative seconds as HH:MM:SS."""
    total = max(0, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def validate_clip_range(
    clip_start: str | None,
    clip_end: str | None,
) -> tuple[str | None, str | None, float | None, float | None]:
    """Validate and normalize a clip range.

    Returns (start_hms, end_hms, start_seconds, end_seconds).
    Full video returns (None, None, None, None).
    """
    start_s = parse_timestamp_seconds(clip_start)
    end_s = parse_timestamp_seconds(clip_end)

    if start_s is None and end_s is None:
        return None, None, None, None
    if start_s is None:
        start_s = 0.0
    if start_s == 0.0 and end_s is None:
        return None, None, None, None
    if end_s is not None and end_s <= start_s:
        raise ValueError(
            f"L'heure de fin ({format_timestamp_hms(end_s)}) doit être strictement "
            f"postérieure à l'heure de début ({format_timestamp_hms(start_s)})."
        )
    start_hms = format_timestamp_hms(start_s)
    end_hms = format_timestamp_hms(end_s) if end_s is not None else None
    return start_hms, end_hms, start_s, end_s


class _CancelledError(Exception):
    pass


def sanitize_filename(name: str, max_len: int = 140) -> str:
    """Clean a filename stem safely for Windows NTFS (including reserved names with extensions/Unicode digits)."""
    cleaned = _ILLEGAL_CHARS_RE.sub(" ", name or "video")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "video"
    base_part = cleaned.split(".", 1)[0].rstrip(" .")
    if _WIN_RESERVED_RE.match(base_part):
        cleaned = f"{cleaned}_video"
    return cleaned[:max_len].strip(" .") or "video"


def resolve_unique_stem(
    directory: Path,
    stem: str,
    check_exts: tuple[str, ...] = (".mp4", ".mkv", ".webm", ".mp3", ".m4a", ".mov", ".part"),
) -> str:
    """Return stem, or 'stem (1)', 'stem (2)'... if any colliding file exists."""
    base = sanitize_filename(stem)
    candidate = base
    counter = 1
    while True:
        collision = False
        for ext in check_exts:
            if (directory / f"{candidate}{ext}").exists():
                collision = True
                break
        if not collision:
            return candidate
        candidate = f"{base} ({counter})"
        counter += 1


class DownloadManager:
    def __init__(
        self,
        storage: Storage,
        ephemeral: EphemeralMemoryStore,
        on_update: Callable[[str, Any], None] | None = None,
    ) -> None:
        self.storage = storage
        self.ephemeral = ephemeral
        self._on_update = on_update
        self._lock = threading.RLock()
        self._naming_lock = threading.Lock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._custom_titled_ids: set[str] = set()
        self._active_ids: set[str] = set()
        self._queue: list[str] = []
        self._activity_listeners: list[Callable[[bool], None]] = []
        self._was_active: bool = False
        max_workers = max(1, min(6, int(self.storage.get_settings().get("max_concurrent", 2))))
        self._max_workers = max_workers
        self._executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="webaspi-dl")

    def has_active_downloads(self) -> bool:
        with self._lock:
            return bool(self._active_ids)

    def add_activity_listener(self, callback: Callable[[bool], None]) -> None:
        with self._lock:
            self._activity_listeners.append(callback)

    def _notify_activity_if_changed(self) -> None:
        with self._lock:
            active = bool(self._active_ids)
            if active == self._was_active:
                return
            self._was_active = active
            listeners = list(self._activity_listeners)
        for cb in listeners:
            try:
                cb(active)
            except Exception:
                pass

    def _notify(self) -> None:
        if self._on_update:
            self._on_update("downloads_updated", {"items": self.storage.list_downloads()})

    def update_concurrency(self, max_concurrent: int) -> None:
        with self._lock:
            self._max_workers = max(1, min(6, int(max_concurrent)))
            self._dispatch_locked()
        self._notify_activity_if_changed()

    def enqueue(
        self,
        url: str,
        title: str | None = None,
        page_url: str | None = None,
        fmt: str | None = None,
        quality: str | None = None,
        format_spec: str | None = None,
        playlist_item: int | None = None,
        subtitle_mode: str | None = None,
        subtitle_lang: str | None = None,
        embed_metadata: bool | None = None,
        clip_start: str | None = None,
        clip_end: str | None = None,
        title_customized: bool = False,
        output_dir: str | None = None,
        thumbnail: str | None = None,
        source: str = "picker",
        headers: dict[str, str] | None = None,
        cookies: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not is_valid_http_url(url):
            raise ValueError("URL invalide ou non autorisée (http/https public uniquement).")
        assert_public_http_url(url, require_dns=False)

        norm_start, norm_end, _, _ = validate_clip_range(clip_start, clip_end)

        settings = self.storage.get_settings()
        base_dir = assert_allowed_browse_or_output_path(
            output_dir or settings["download_dir"], for_write=True
        )
        site_name = extract_site_name(page_url or url)
        if settings.get("organize_by_site"):
            target_dir = base_dir / sanitize_filename(site_name, max_len=48)
        else:
            target_dir = base_dir
        target_dir.mkdir(parents=True, exist_ok=True)

        fmt_clean = (fmt or settings.get("default_format") or "mp4").lower()
        if fmt_clean not in ("mp4", "mkv", "mp3", "m4a"):
            fmt_clean = "mp4"

        quality_clean = str(quality or settings.get("default_quality") or "best").lower()
        sub_mode = (subtitle_mode or settings.get("default_subtitles") or "none").lower()
        if sub_mode not in ("none", "embed", "srt"):
            sub_mode = "none"

        embed_meta = (
            bool(embed_metadata)
            if embed_metadata is not None
            else bool(settings.get("default_embed_metadata", False))
        )

        record = self.storage.create_download(
            {
                "url": url.strip(),
                "page_url": page_url or url.strip(),
                "site_name": site_name,
                "title": (title or "Vidéo").strip()[:200],
                "format": fmt_clean,
                "quality": quality_clean,
                "format_spec": (format_spec or "").strip() or None,
                "playlist_item": int(playlist_item) if playlist_item and int(playlist_item) >= 1 else None,
                "subtitle_mode": sub_mode,
                "subtitle_lang": (subtitle_lang or "").strip() or None,
                "embed_metadata": embed_meta,
                "clip_start": norm_start,
                "clip_end": norm_end,
                "output_dir": str(target_dir),
                "thumbnail": thumbnail,
                "source": source,
                "headers": headers or {},
            }
        )

        # Keep cookies strictly in RAM bound to this job ID
        if cookies:
            self.ephemeral.set_job_cookies(record["id"], cookies)

        with self._lock:
            if title_customized:
                self._custom_titled_ids.add(record["id"])
            self._cancel_events[record["id"]] = threading.Event()
            self._queue.append(record["id"])
            self._dispatch_locked()

        self._notify_activity_if_changed()
        self._notify()
        return record

    def cancel(self, dl_id: str) -> dict[str, Any] | None:
        with self._lock:
            ev = self._cancel_events.get(dl_id)
            if ev:
                ev.set()
            if dl_id in self._queue:
                self._queue.remove(dl_id)
                self.ephemeral.pop_job_cookies(dl_id)
                item = self.storage.update_download(
                    dl_id,
                    status="cancelled",
                    speed_bps=None,
                    eta_seconds=None,
                    error="Annulé par l'utilisateur.",
                )
                self._notify()
                return item
        item = self.storage.update_download(
            dl_id,
            status="cancelled",
            speed_bps=None,
            eta_seconds=None,
            error="Annulé par l'utilisateur.",
        )
        self._notify()
        return item

    def retry(self, dl_id: str) -> dict[str, Any] | None:
        item = self.storage.get_download(dl_id)
        if not item:
            return None
        updated = self.storage.update_download(
            dl_id,
            status="queued",
            progress=0.0,
            speed_bps=None,
            eta_seconds=None,
            downloaded_bytes=0,
            error=None,
            completed_at=None,
        )
        with self._lock:
            self._cancel_events[dl_id] = threading.Event()
            if dl_id not in self._queue and dl_id not in self._active_ids:
                self._queue.append(dl_id)
            self._dispatch_locked()
        self._notify_activity_if_changed()
        self._notify()
        return updated

    def _dispatch_locked(self) -> None:
        while self._queue and len(self._active_ids) < self._max_workers:
            dl_id = self._queue.pop(0)
            ev = self._cancel_events.get(dl_id)
            if ev and ev.is_set():
                continue
            self._active_ids.add(dl_id)
            self._executor.submit(self._run_download, dl_id)

    def _build_format_selector(
        self, fmt: str, quality: str, format_spec: str | None, has_ffmpeg: bool
    ) -> str:
        if format_spec:
            return format_spec
        if fmt in ("mp3", "m4a"):
            return "bestaudio/best"
        if quality != "best" and quality.isdigit():
            h = int(quality)
            if has_ffmpeg:
                return f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best"
            return f"best[height<={h}]/best"
        if has_ffmpeg:
            return "bestvideo+bestaudio/best"
        return "best"

    def _build_ydl_opts(
        self,
        *,
        outtmpl: str,
        fmt: str,
        quality: str,
        format_spec: str | None,
        sub_mode: str,
        sub_lang: str,
        embed_metadata: bool,
        clip_start: str | None,
        clip_end: str | None,
        headers: dict[str, str],
        cookie_buf: Any,
        pl_item: int | None,
        has_ffmpeg: bool,
        ffmpeg_dir: str | None,
        rate_limit_mbps: float = 0.0,
        progress_hooks: list[Any] | None = None,
        postprocessor_hooks: list[Any] | None = None,
    ) -> dict[str, Any]:
        ydl_opts: dict[str, Any] = {
            "outtmpl": outtmpl,
            "format": self._build_format_selector(fmt, quality, format_spec, has_ffmpeg),
            "noplaylist": not (isinstance(pl_item, int) and pl_item >= 1),
            "overwrites": False,
            "quiet": True,
            "no_warnings": True,
            "http_headers": headers,
            "progress_hooks": progress_hooks or [],
            "postprocessor_hooks": postprocessor_hooks or [],
            "retries": 5,
            "fragment_retries": 5,
            "concurrent_fragment_downloads": 4,
            "windowsfilenames": True,
            **get_ytdlp_js_opts(),
        }
        if cookie_buf is not None:
            ydl_opts["cookiefile"] = cookie_buf
        if isinstance(pl_item, int) and pl_item >= 1:
            ydl_opts["playlist_items"] = str(pl_item)

        if rate_limit_mbps and float(rate_limit_mbps) > 0:
            ydl_opts["ratelimit"] = int(round(float(rate_limit_mbps) * 1024 * 1024))

        _, _, start_s, end_s = validate_clip_range(clip_start, clip_end)
        if start_s is not None or end_s is not None:
            lo = 0.0 if start_s is None else start_s
            hi = float("inf") if end_s is None else end_s
            ydl_opts["download_ranges"] = download_range_func(None, [(lo, hi)])
            ydl_opts["force_keyframes_at_cuts"] = bool(has_ffmpeg)

        postprocessors: list[dict[str, Any]] = []
        if has_ffmpeg:
            ydl_opts["ffmpeg_location"] = ffmpeg_dir
            if fmt in ("mp4", "mkv"):
                ydl_opts["merge_output_format"] = fmt
            elif fmt == "mp3":
                postprocessors.append(
                    {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": resolve_audio_bitrate(quality)}
                )
            elif fmt == "m4a":
                postprocessors.append(
                    {"key": "FFmpegExtractAudio", "preferredcodec": "m4a", "preferredquality": resolve_audio_bitrate(quality)}
                )

        if sub_mode in ("embed", "srt") and fmt not in ("mp3", "m4a"):
            langs = [l.strip() for l in sub_lang.split(",") if l.strip()] or ["fr,en"]
            ydl_opts["writesubtitles"] = True
            ydl_opts["writeautomaticsub"] = True
            ydl_opts["subtitleslangs"] = langs
            if has_ffmpeg:
                postprocessors.append({"key": "FFmpegSubtitlesConvertor", "format": "srt"})
                if sub_mode == "embed":
                    ydl_opts["embedsubtitles"] = True
                    postprocessors.append({"key": "FFmpegEmbedSubtitle"})

        if embed_metadata and has_ffmpeg:
            ydl_opts["writethumbnail"] = True
            postprocessors.append({"key": "FFmpegMetadata", "add_metadata": True, "add_chapters": True})
            postprocessors.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg"})
            postprocessors.append({"key": "EmbedThumbnail"})

        if postprocessors:
            ydl_opts["postprocessors"] = postprocessors

        return ydl_opts

    def _run_download(self, dl_id: str) -> None:
        cancel_event = self._cancel_events.get(dl_id) or threading.Event()
        item = self.storage.get_download(dl_id)
        if not item:
            self._finish_worker(dl_id)
            return

        if cancel_event.is_set():
            self.storage.update_download(dl_id, status="cancelled", error="Annulé par l'utilisateur.")
            self._finish_worker(dl_id)
            return

        settings = self.storage.get_settings()
        ffmpeg_dir = find_ffmpeg_dir()
        has_ffmpeg = ffmpeg_dir is not None
        fmt = item["format"]
        quality = item["quality"]
        format_spec = item.get("format_spec")
        sub_mode = item.get("subtitle_mode") or "none"
        sub_lang = item.get("subtitle_lang") or "fr,en"
        embed_metadata = bool(item.get("embed_metadata", False))
        clip_start = item.get("clip_start")
        clip_end = item.get("clip_end")
        rate_limit_mbps = float(settings.get("rate_limit_mbps") or 0.0)
        out_dir = Path(item["output_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)

        stem_base = item["title"]
        if (clip_start or clip_end) and dl_id not in self._custom_titled_ids:
            s_slug = (clip_start or "00:00:00").replace(":", "-")
            e_slug = clip_end.replace(":", "-") if clip_end else "fin"
            stem_base = f"{stem_base} [{s_slug}_{e_slug}]"

        # Download inside a job-isolated staging folder with a LITERAL fixed outtmpl:
        # untrusted titles NEVER reach yt-dlp's template engine (prevents WA-02 cookie leak)
        # and cleanup NEVER deletes pre-existing user files like Vacances.jpg (WA-11).
        job_tmp_dir = out_dir / f".webaspi_tmp_{sanitize_filename(dl_id, max_len=48)}"
        job_tmp_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(job_tmp_dir / "media.%(ext)s")

        headers: dict[str, str] = {"User-Agent": DEFAULT_UA}
        for k, v in (item.get("headers") or {}).items():
            if k.lower() in ("user-agent", "referer", "origin", "accept-language") and v:
                headers[k] = v

        cookies = self.ephemeral.get_job_cookies(dl_id)
        cookie_buf = build_cookiefile_buffer(cookies)
        target_url, _ = normalize_social_url(item["url"], headers=headers, cookies=cookies, resolve_redirects=True)
        pl_item = item.get("playlist_item")

        last_push = 0.0
        captured_path: dict[str, str | None] = {"path": None}

        def progress_hook(d: dict[str, Any]) -> None:
            nonlocal last_push
            if cancel_event.is_set():
                raise _CancelledError("Annulé par l'utilisateur.")
            status = d.get("status")
            now = time.time()
            if status == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                pct = (downloaded / total * 100.0) if total else 0.0
                if d.get("filename"):
                    captured_path["path"] = d["filename"]
                if now - last_push >= 0.25:
                    last_push = now
                    self.storage.update_download(
                        dl_id,
                        status="downloading",
                        progress=round(min(99.5, pct), 1),
                        speed_bps=d.get("speed"),
                        eta_seconds=d.get("eta"),
                        downloaded_bytes=int(downloaded),
                        total_bytes=int(total) if total else None,
                    )
                    self._notify()
            elif status == "finished":
                if d.get("filename"):
                    captured_path["path"] = d["filename"]
                self.storage.update_download(
                    dl_id,
                    status="processing",
                    progress=99.5,
                    speed_bps=None,
                    eta_seconds=0,
                    file_path=captured_path["path"],
                )
                self._notify()

        def postprocessor_hook(d: dict[str, Any]) -> None:
            if d.get("status") == "finished":
                info = d.get("info_dict") or {}
                fp = info.get("filepath") or info.get("_filename")
                if fp:
                    captured_path["path"] = fp

        ydl_opts = self._build_ydl_opts(
            outtmpl=outtmpl,
            fmt=fmt,
            quality=quality,
            format_spec=format_spec,
            sub_mode=sub_mode,
            sub_lang=sub_lang,
            embed_metadata=embed_metadata,
            clip_start=clip_start,
            clip_end=clip_end,
            headers=headers,
            cookie_buf=cookie_buf,
            pl_item=pl_item,
            has_ffmpeg=has_ffmpeg,
            ffmpeg_dir=ffmpeg_dir,
            rate_limit_mbps=rate_limit_mbps,
            progress_hooks=[progress_hook],
            postprocessor_hooks=[postprocessor_hook],
        )

        self.storage.update_download(dl_id, status="downloading", progress=0.5, error=None)
        self._notify()

        final_path: str | None = None
        try:
            assert_public_http_url(target_url, require_dns=True)

            def _execute_ydl(opts: dict[str, Any]):
                with yt_dlp.YoutubeDL(opts) as ydl:
                    install_ytdlp_ssrf_guard(ydl)
                    extracted = ydl.extract_info(target_url, download=True)
                    if (
                        extracted
                        and item.get("source") == "context_menu"
                        and str(item.get("title") or "").strip() in ("", "Vidéo", item["url"])
                        and extracted.get("title")
                    ):
                        self.storage.update_download(dl_id, title=str(extracted["title"]).strip()[:200])
                        self._notify()
                    fp = captured_path["path"]
                    if extracted and not fp:
                        req_dl = extracted.get("requested_downloads") or []
                        if req_dl and req_dl[0].get("filepath"):
                            fp = req_dl[0]["filepath"]
                        else:
                            fp = ydl.prepare_filename(extracted)
                    return fp

            try:
                staged_path = _execute_ydl(ydl_opts)
            except DownloadError as first_exc:
                first_msg = str(first_exc).lower()
                is_drm = any(k in first_msg for k in ("drm", "widevine", "playready"))
                if "cookiefile" in ydl_opts and not is_drm:
                    retry_opts = dict(ydl_opts)
                    retry_opts.pop("cookiefile", None)
                    staged_path = _execute_ydl(retry_opts)
                else:
                    raise

            # Locate the real final media file inside job_tmp_dir
            staged_file: Path | None = Path(staged_path) if staged_path else None
            if not staged_file or not staged_file.exists():
                for ext in (f".{fmt}", ".mp4", ".mkv", ".mp3", ".m4a", ".webm", ".mov", ".opus"):
                    cand = job_tmp_dir / f"media{ext}"
                    if cand.exists():
                        staged_file = cand
                        break
            if not staged_file or not staged_file.exists():
                media_candidates = [
                    p
                    for p in job_tmp_dir.iterdir()
                    if p.is_file() and p.suffix.lower() not in (".jpg", ".jpeg", ".webp", ".png", ".part", ".ytdl")
                ]
                if media_candidates:
                    staged_file = max(media_candidates, key=lambda p: p.stat().st_size)

            # Atomically reserve unique destination name and move final file(s) out of staging dir
            out_dir_resolved = out_dir.resolve()
            if staged_file and staged_file.exists():
                with self._naming_lock:
                    unique_stem = resolve_unique_stem(out_dir, stem_base)
                    dest = (out_dir / f"{unique_stem}{staged_file.suffix.lower()}").resolve()
                    try:
                        dest.relative_to(out_dir_resolved)
                    except ValueError as exc:
                        raise ValueError("Chemin de sortie hors du dossier autorisé.") from exc
                    shutil.move(str(staged_file), str(dest))
                    final_path = str(dest)

                    # Move any generated external subtitles (.srt / .vtt) alongside the final video
                    for sub_file in list(job_tmp_dir.iterdir()):
                        if not sub_file.is_file() or sub_file.suffix.lower() not in (".srt", ".vtt"):
                            continue
                        sub_suffix = sub_file.name[len("media"):] if sub_file.name.startswith("media") else sub_file.suffix
                        sub_dest = (out_dir / f"{unique_stem}{sub_suffix}").resolve()
                        try:
                            sub_dest.relative_to(out_dir_resolved)
                            shutil.move(str(sub_file), str(sub_dest))
                        except (ValueError, OSError):
                            pass

            self.storage.update_download(
                dl_id,
                status="completed",
                progress=100.0,
                speed_bps=None,
                eta_seconds=0,
                file_path=final_path,
                completed_at=time.time(),
                error=None,
            )
        except _CancelledError:
            self.storage.update_download(
                dl_id,
                status="cancelled",
                speed_bps=None,
                eta_seconds=None,
                error="Annulé par l'utilisateur.",
            )
        except DownloadError as exc:
            msg = str(exc)
            if any(k in msg.lower() for k in ("drm", "widevine", "playready")):
                msg = "Contenu protégé par DRM : WebAspi ne contourne pas les protections DRM."
            self.storage.update_download(
                dl_id,
                status="error",
                speed_bps=None,
                eta_seconds=None,
                error=msg[:400],
            )
        except Exception as exc:
            self.storage.update_download(
                dl_id,
                status="error",
                speed_bps=None,
                eta_seconds=None,
                error=str(exc)[:400],
            )
        finally:
            # Remove ONLY the job's private staging folder (never touches pre-existing user files!)
            shutil.rmtree(job_tmp_dir, ignore_errors=True)
            # Always drop job cookies from RAM when done
            self.ephemeral.pop_job_cookies(dl_id)
            self._finish_worker(dl_id)

    def _finish_worker(self, dl_id: str) -> None:
        with self._lock:
            self._active_ids.discard(dl_id)
            self._cancel_events.pop(dl_id, None)
            self._custom_titled_ids.discard(dl_id)
            self._dispatch_locked()
        self._notify_activity_if_changed()
        self._notify()

    def cancel_all_active(self) -> int:
        """Signal cancellation for all queued/active jobs and immediately drop all job cookies from RAM."""
        with self._lock:
            count = len(self._active_ids) + len(self._queue)
            for ev in self._cancel_events.values():
                ev.set()
            for dl_id in list(self._queue) + list(self._active_ids):
                self.ephemeral.pop_job_cookies(dl_id)
            self._queue.clear()
        return count

    def shutdown(self) -> None:
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
            self._queue.clear()
            self._active_ids.clear()
        self._notify_activity_if_changed()
        self._executor.shutdown(wait=False, cancel_futures=True)


def open_in_file_manager(file_path: str) -> bool:
    p = Path(file_path)
    if p.exists() and os.name == "nt":
        if p.is_file():
            subprocess.Popen(["explorer", f"/select,{p}"])
        else:
            os.startfile(str(p))  # type: ignore[attr-defined]
        return True
    if p.parent.exists() and os.name == "nt":
        os.startfile(str(p.parent))  # type: ignore[attr-defined]
        return True
    return False


def open_file(file_path: str, expected_dir: str | None = None) -> bool:
    """Safely open a downloaded media file (blocks symlinks, non-media extensions, and escaping paths)."""
    p = Path(file_path)
    if not p.exists() or p.is_symlink() or not p.is_file():
        return False
    if p.suffix.lower() not in SAFE_OPEN_EXTENSIONS:
        return False
    resolved = p.resolve()
    if expected_dir:
        try:
            resolved.relative_to(Path(expected_dir).resolve())
        except ValueError:
            return False
    if os.name == "nt":
        os.startfile(str(resolved))  # type: ignore[attr-defined]
        return True
    return False
