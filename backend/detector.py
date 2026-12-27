"""Hybrid media detector: yt-dlp + RAM cookies + intercepted streams + DRM/playlist/subtitles."""
from __future__ import annotations

import re
from html import unescape
from typing import Any
from urllib.parse import parse_qsl, urlencode, parse_qs, urljoin, urlparse, urlunparse

import requests
import yt_dlp
from yt_dlp.utils import DownloadError

from .config import get_ytdlp_js_opts
from .ephemeral import build_cookiefile_buffer

DRM_MARKERS = (
    "com.widevine",
    "com.apple.fps",
    "com.microsoft.playready",
    "urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed",  # Widevine
    "urn:uuid:9a04f079-9840-4286-ab92-e65be0885f95",  # PlayReady
    "urn:uuid:94ce86fb-07ff-4f43-adb8-93d2fa968ca2",  # FairPlay
    "sample-aes-ctr",
    "skd://",
)

STREAM_REGEX = re.compile(
    r"""(?P<url>https?://[^\s"'<>\\]+?\.(?:m3u8|mpd|mp4|webm|mkv|mov)(?:\?[^\s"'<>\\]*)?)""",
    re.IGNORECASE,
)
VIDEO_SRC_REGEX = re.compile(r"""<(?:video|source)[^>]+src=["']([^"']+)["']""", re.IGNORECASE)
TITLE_REGEX = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def is_valid_http_url(url: str | None) -> bool:
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def extract_site_name(url: str | None) -> str:
    """Return a clean human-friendly site folder name."""
    if not url:
        return "Autres"
    try:
        host = urlparse(url).netloc.lower()
    except Exception:
        return "Autres"
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]
    if any(k in host for k in ("youtube.com", "youtu.be", "youtube-nocookie.com")):
        return "YouTube"
    if any(k in host for k in ("facebook.com", "fb.watch", "fbcdn.net")):
        return "Facebook"
    if any(k in host for k in ("instagram.com", "instagr.am", "cdninstagram.com")):
        return "Instagram"
    if "tiktok.com" in host:
        return "TikTok"
    if "dailymotion." in host or host == "dai.ly":
        return "Dailymotion"
    if "vimeo.com" in host:
        return "Vimeo"
    if "twitch.tv" in host:
        return "Twitch"
    if any(k in host for k in ("reddit.com", "redd.it", "v.redd.it")):
        return "Reddit"
    if "twitter.com" in host or host == "x.com" or host.endswith(".x.com"):
        return "X"
    if "rumble.com" in host:
        return "Rumble"
    if "odysee.com" in host:
        return "Odysee"
    if "bilibili.com" in host or host == "b23.tv":
        return "BiliBili"
    if "arte.tv" in host:
        return "Arte"
    if "france.tv" in host or "francetvinfo.fr" in host:
        return "FranceTV"
    if "xhamster" in host or host in ("xh.video", "xhms.pro"):
        return "xHamster"
    if "pornhub." in host:
        return "Pornhub"
    if "xvideos." in host:
        return "XVideos"
    if "xnxx." in host:
        return "XNXX"
    if "youporn." in host:
        return "YouPorn"
    if "redtube." in host:
        return "RedTube"
    if "spankbang." in host:
        return "SpankBang"
    if "eporner." in host:
        return "Eporner"
    # Clean generic hostname
    base = host.split(":")[0]
    base = re.sub(r"[^a-zA-Z0-9._-]+", "_", base).strip("._-")
    return base or "Autres"


def _sanitize_headers(headers: dict[str, str] | None, referer_fallback: str | None = None) -> dict[str, str]:
    clean: dict[str, str] = {"User-Agent": DEFAULT_UA}
    if referer_fallback and is_valid_http_url(referer_fallback):
        clean["Referer"] = referer_fallback
    if headers:
        allowed = {"user-agent", "referer", "origin", "accept-language"}
        for k, v in headers.items():
            if k.lower() in allowed and isinstance(v, str) and v.strip():
                clean[k] = v.strip()
    return clean


def _check_manifest_drm(url: str, headers: dict[str, str]) -> bool:
    lower = url.lower()
    if ".m3u8" not in lower and ".mpd" not in lower:
        return False
    try:
        resp = requests.get(url, headers=headers, timeout=6, stream=True)
        chunk = resp.raw.read(65536, decode_content=True).decode("utf-8", errors="ignore").lower()
        resp.close()
        return any(marker in chunk for marker in DRM_MARKERS)
    except Exception:
        return False


def format_duration(seconds: float | int | None) -> str | None:
    if seconds is None or seconds < 0:
        return None
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:d}:{s:02d}"


def _is_pure_playlist_url(url: str) -> bool:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if "/playlist" in parsed.path.lower() and "list" in qs:
        return True
    return False


def _detect_playlist_companion_url(url: str) -> str | None:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if "list" in qs and qs["list"]:
        list_id = qs["list"][0]
        if "youtube.com" in parsed.netloc.lower() and not _is_pure_playlist_url(url):
            return f"https://www.youtube.com/playlist?list={list_id}"
    return None


def _build_subtitles_list(info: dict[str, Any]) -> list[dict[str, Any]]:
    subs: list[dict[str, Any]] = []
    seen: set[str] = set()
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}

    def label_for(code: str, tracks: list[dict[str, Any]], is_auto: bool) -> str:
        name = ""
        if tracks and isinstance(tracks[0], dict):
            name = tracks[0].get("name") or ""
        if not name:
            known = {
                "fr": "Français",
                "en": "Anglais",
                "es": "Espagnol",
                "de": "Allemand",
                "it": "Italien",
                "pt": "Portugais",
                "ja": "Japonais",
                "nl": "Néerlandais",
                "ar": "Arabe",
            }
            name = known.get(code.split("-")[0].lower(), code)
        return f"{name} (auto)" if is_auto else name

    def sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
        lang = item["lang"].lower()
        prio = 0 if lang.startswith("fr") else 1 if lang.startswith("en") else 2
        return (1 if item["auto"] else 0, prio, lang)

    for code, tracks in manual.items():
        if code == "live_chat" or code in seen:
            continue
        seen.add(code)
        subs.append({"lang": code, "label": label_for(code, tracks, False), "auto": False})

    for code, tracks in auto.items():
        if code == "live_chat" or code in seen:
            continue
        # Avoid flooding with 150 auto-translated tracks; keep main bases
        if code in ("fr", "en", "es", "de", "it", "pt", "fr-orig", "en-orig") or len(subs) < 12:
            seen.add(code)
            subs.append({"lang": code, "label": label_for(code, tracks, True), "auto": True})

    subs.sort(key=sort_key)
    return subs[:30]


def _build_formats_data(formats: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    non_drm = [f for f in formats if not f.get("has_drm") and f.get("format_id")]

    # Find best audio size estimate for combined quality preview
    best_audio_size = 0
    best_audio_id = None
    best_audio_abr = 0.0
    for f in non_drm:
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        if vcodec == "none" and acodec != "none":
            abr = float(f.get("abr") or f.get("tbr") or 0)
            sz = int(f.get("filesize") or f.get("filesize_approx") or 0)
            if abr > best_audio_abr or (abr == best_audio_abr and sz > best_audio_size):
                best_audio_abr = abr
                best_audio_size = sz
                best_audio_id = str(f.get("format_id"))

    heights: dict[int, dict[str, Any]] = {}
    raw_formats: list[dict[str, Any]] = []

    for f in non_drm:
        fid = str(f.get("format_id"))
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        has_v = vcodec != "none"
        has_a = acodec != "none"
        height = f.get("height")
        width = f.get("width")
        fps = f.get("fps")
        ext = f.get("ext") or ""
        tbr = f.get("tbr")
        sz = f.get("filesize") or f.get("filesize_approx") or 0
        dynamic_range = f.get("dynamic_range") or ""

        if has_v and has_a:
            kind = "video+audio"
        elif has_v:
            kind = "video"
        elif has_a:
            kind = "audio"
        else:
            continue

        resolution = f"{width}x{height}" if (width and height) else (f"{height}p" if height else ("Audio" if kind == "audio" else "—"))
        raw_formats.append(
            {
                "format_id": fid,
                "ext": ext,
                "kind": kind,
                "resolution": resolution,
                "height": height if isinstance(height, int) else None,
                "fps": round(fps) if isinstance(fps, (int, float)) and fps else None,
                "vcodec": vcodec if has_v else None,
                "acodec": acodec if has_a else None,
                "tbr": round(float(tbr), 1) if isinstance(tbr, (int, float)) and tbr else None,
                "filesize": int(sz) if sz else None,
                "hdr": bool(dynamic_range and dynamic_range.upper() != "SDR"),
            }
        )

        if has_v and isinstance(height, int) and height > 0:
            est_size = int(sz) + (0 if has_a else best_audio_size)
            fps_num = round(fps) if isinstance(fps, (int, float)) and fps else 0
            hdr = bool(dynamic_range and dynamic_range.upper() != "SDR")
            existing = heights.get(height)
            # Prefer higher FPS, then mp4/h264 friendly, then larger size estimate
            score = (fps_num if fps_num > 30 else 30, 1 if ext == "mp4" else 0, est_size)
            if not existing or score > existing["_score"]:
                label_parts = [f"{height}p"]
                if fps_num > 30:
                    label_parts.append(f"{fps_num} fps")
                if hdr:
                    label_parts.append("HDR")
                heights[height] = {
                    "value": str(height),
                    "label": " ".join(label_parts),
                    "height": height,
                    "fps": fps_num or None,
                    "hdr": hdr,
                    "filesize": est_size or None,
                    "ext": ext,
                    "has_audio": has_a,
                    "best_audio_id": best_audio_id,
                    "_score": score,
                }

    qualities: list[dict[str, Any]] = [
        {"value": "best", "label": "Meilleure qualité disponible", "height": 99999, "filesize": None, "fps": None, "hdr": False}
    ]
    for h in sorted(heights.keys(), reverse=True):
        entry = dict(heights[h])
        entry.pop("_score", None)
        qualities.append(entry)

    if len(qualities) == 1:
        qualities.extend(
            [
                {"value": "1080", "label": "1080p (si disponible)", "height": 1080, "filesize": None, "fps": None, "hdr": False},
                {"value": "720", "label": "720p (si disponible)", "height": 720, "filesize": None, "fps": None, "hdr": False},
                {"value": "480", "label": "480p (si disponible)", "height": 480, "filesize": None, "fps": None, "hdr": False},
            ]
        )

    # Sort raw formats: video+audio and video by height desc, then audio by bitrate desc
    kind_order = {"video+audio": 0, "video": 1, "audio": 2}
    raw_formats.sort(
        key=lambda r: (
            kind_order.get(r["kind"], 3),
            -(r["height"] or 0),
            -(r["fps"] or 0),
            -(r["tbr"] or 0),
        )
    )
    return qualities, raw_formats[:80]


def _ytdlp_extract(
    url: str,
    headers: dict[str, str],
    cookies: list[dict[str, Any]] | None,
    flat_playlist: bool = False,
) -> dict[str, Any] | None:
    cookie_buf = build_cookiefile_buffer(cookies)
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "http_headers": headers,
        "socket_timeout": 15,
        "noplaylist": not flat_playlist,
        **get_ytdlp_js_opts(),
    }
    if flat_playlist:
        ydl_opts["extract_flat"] = "in_playlist"
    if cookie_buf is not None:
        ydl_opts["cookiefile"] = cookie_buf

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        return ydl.extract_info(url, download=False)


def _format_playlist_response(info: dict[str, Any], url: str, page_url: str) -> dict[str, Any]:
    entries_raw = info.get("entries") or []
    entries: list[dict[str, Any]] = []
    for idx, e in enumerate(entries_raw):
        if not e:
            continue
        e_url = e.get("url") or e.get("webpage_url") or ""
        if e_url and not e_url.startswith("http"):
            # yt-dlp flat YouTube entries often return bare video id
            if len(e_url) == 11 and "youtube" in url.lower():
                e_url = f"https://www.youtube.com/watch?v={e_url}"
            else:
                e_url = urljoin(url, e_url)
        if not is_valid_http_url(e_url):
            continue
        thumbs = e.get("thumbnails") or []
        thumb = e.get("thumbnail") or (thumbs[-1].get("url") if thumbs else None)
        entries.append(
            {
                "index": idx + 1,
                "url": e_url,
                "title": e.get("title") or f"Vidéo {idx + 1}",
                "duration": e.get("duration"),
                "duration_text": format_duration(e.get("duration")),
                "thumbnail": thumb,
            }
        )
    return {
        "status": "playlist",
        "mode": "yt_dlp_playlist",
        "url": url,
        "page_url": page_url,
        "site_name": extract_site_name(url),
        "title": info.get("title") or "Playlist",
        "count": len(entries),
        "entries": entries[:200],
        "is_drm": False,
    }


def _scan_html_candidates(url: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    resp = requests.get(url, headers=headers, timeout=10)
    resp.raise_for_status()
    html = resp.text[:400_000]
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []

    for m in VIDEO_SRC_REGEX.finditer(html):
        raw_src = unescape(m.group(1).strip())
        if raw_src.startswith(("blob:", "data:")):
            continue
        full = urljoin(url, raw_src)
        if is_valid_http_url(full) and full not in seen:
            seen.add(full)
            candidates.append({"url": full, "type": _guess_stream_type(full), "source": "html_tag"})

    for m in STREAM_REGEX.finditer(html):
        raw_url = unescape(m.group("url").replace("\\/", "/"))
        if is_valid_http_url(raw_url) and raw_url not in seen:
            seen.add(raw_url)
            candidates.append({"url": raw_url, "type": _guess_stream_type(raw_url), "source": "html_scan"})
    return candidates[:20]


def _guess_stream_type(url: str) -> str:
    low = url.lower().split("?", 1)[0]
    for ext, name in (
        (".m3u8", "hls"),
        (".mpd", "dash"),
        (".mp4", "mp4"),
        (".webm", "webm"),
        (".mkv", "mkv"),
        (".mov", "mov"),
    ):
        if low.endswith(ext):
            return name
    return "video"


def _is_facebook_host(host: str) -> bool:
    h = (host or "").lower()
    return h == "fb.watch" or h.endswith(".fb.watch") or h == "facebook.com" or h.endswith(".facebook.com")


def _is_instagram_host(host: str) -> bool:
    h = (host or "").lower()
    return h in ("instagram.com", "instagr.am") or h.endswith((".instagram.com", ".instagr.am"))


def _is_fb_share_redirect(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        if host == "fb.watch" or host.endswith(".fb.watch"):
            return True
        if _is_facebook_host(host) and re.match(r"^/share/[rv]/", parsed.path, re.IGNORECASE):
            return True
    except Exception:
        pass
    return False


def _clean_social_url(url: str) -> tuple[str, int | None]:
    """Normalize Facebook/Instagram URLs and extract optional Instagram img_index."""
    img_index: int | None = None
    try:
        parsed = urlparse(url.strip())
        host = parsed.netloc.lower()
        path = parsed.path

        if _is_facebook_host(host):
            # yt-dlp FacebookReelIE matches /reel/<id> (singular)
            m_reels = re.match(r"^/reels/(\d+)/?$", path, re.IGNORECASE)
            if m_reels:
                path = f"/reel/{m_reels.group(1)}"

        is_meta = _is_facebook_host(host) or _is_instagram_host(host)
        if not is_meta:
            return url.strip(), None

        drop_keys = {"__tn__", "fbclid", "igsh", "igshid", "notif_id", "notif_t", "ref"}
        kept: list[tuple[str, str]] = []
        for k, v in parse_qsl(parsed.query, keep_blank_values=False):
            kl = k.lower()
            if _is_instagram_host(host) and kl == "img_index":
                try:
                    val = int(v)
                    if val >= 1:
                        img_index = val
                except (ValueError, TypeError):
                    pass
                continue
            if kl in drop_keys or kl.startswith("__cft__") or kl.startswith("utm_"):
                continue
            kept.append((k, v))

        query = urlencode(kept)
        cleaned = urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, query, ""))
        return cleaned, img_index
    except Exception:
        return url.strip(), None


def normalize_social_url(
    url: str,
    headers: dict[str, str] | None = None,
    cookies: list[dict[str, Any]] | None = None,
    resolve_redirects: bool = True,
) -> tuple[str, int | None]:
    """Normalize Facebook/Instagram URLs and optionally follow /share/ or fb.watch redirects in RAM."""
    cleaned, img_index = _clean_social_url(url)
    if not resolve_redirects or not _is_fb_share_redirect(cleaned):
        return cleaned, img_index

    try:
        sess = requests.Session()
        if cookies:
            for c in cookies:
                name = str(c.get("name") or "").strip()
                value = str(c.get("value") or "")
                domain = str(c.get("domain") or "").strip()
                path = str(c.get("path") or "/")
                if name and domain:
                    sess.cookies.set(name, value, domain=domain, path=path)
        resp = sess.get(cleaned, headers=headers or {}, allow_redirects=True, stream=True, timeout=8)
        final_url = resp.url or cleaned
        if _is_fb_share_redirect(final_url):
            chunk = resp.raw.read(32768, decode_content=True).decode("utf-8", errors="ignore")
            m_og = re.search(
                r"""<meta[^>]+property=["']og:url["'][^>]+content=["']([^"']+)["']""",
                chunk,
                re.IGNORECASE,
            ) or re.search(
                r"""<link[^>]+rel=["']canonical["'][^>]+href=["']([^"']+)["']""",
                chunk,
                re.IGNORECASE,
            )
            if m_og:
                candidate = unescape(m_og.group(1).strip())
                if is_valid_http_url(candidate):
                    final_url = candidate
        resp.close()
        resolved, new_idx = _clean_social_url(final_url)
        return resolved, (new_idx if new_idx is not None else img_index)
    except Exception:
        return cleaned, img_index


def _friendly_meta_error(msg: str) -> str | None:
    if not msg:
        return None
    low = msg.lower()
    if "there is no video in this post" in low or "no video formats found" in low:
        return "Ce post Instagram ne contient aucune vidéo (publication photo uniquement)."
    if any(k in low for k in ("login required", "you must log in", "registered users only", "use --cookies")):
        return (
            "Connexion requise : assure-toi d'être connecté à Facebook / Instagram dans Chrome ou Edge, "
            "puis clique sur « Rafraîchir l'aperçu »."
        )
    if "rate-limit reached" in low or "please wait a few minutes" in low:
        return "Limite temporaire atteinte côté Instagram / Facebook. Patiente quelques minutes avant de réessayer."
    return None


def _has_playable_formats(info: dict[str, Any] | None) -> bool:
    if not info:
        return False
    if info.get("url"):
        return True
    for f in info.get("formats") or []:
        if f.get("has_drm"):
            continue
        ext = (f.get("ext") or "").lower()
        if ext == "mhtml":
            continue
        if (f.get("vcodec") or "none") != "none" or (f.get("acodec") or "none") != "none":
            return True
    return False


def _build_ok_response(
    info: dict[str, Any],
    url: str,
    page_url: str,
    mode: str,
    fallback_title: str | None = None,
    use_cookies: bool = False,
    playlist_item: int | None = None,
    resolved_referer: str | None = None,
) -> dict[str, Any]:
    formats = info.get("formats") or []
    url_formats = [f for f in formats if f.get("url")]
    if info.get("drm") or (url_formats and all(f.get("has_drm") for f in url_formats)):
        return {
            "status": "drm_protected",
            "mode": "drm",
            "url": url,
            "page_url": page_url,
            "site_name": extract_site_name(page_url or url),
            "title": info.get("title") or fallback_title or "Contenu protégé par DRM",
            "is_drm": True,
            "message": (
                "Ce contenu est protégé par DRM (Widevine / PlayReady / FairPlay). "
                "WebAspi télécharge uniquement les flux non protégés."
            ),
            "qualities": [],
            "raw_formats": [],
            "subtitles": [],
        }

    qualities, raw_formats = _build_formats_data(formats)
    duration = info.get("duration")
    return {
        "status": "ok",
        "mode": mode,
        "url": url,
        "page_url": info.get("webpage_url") or page_url or url,
        "site_name": extract_site_name(info.get("webpage_url") or page_url or url),
        "title": info.get("title") or fallback_title or "Vidéo",
        "thumbnail": info.get("thumbnail"),
        "duration": duration,
        "duration_text": format_duration(duration),
        "uploader": info.get("uploader") or info.get("channel") or extract_site_name(page_url or url),
        "extractor": info.get("extractor_key") or mode,
        "is_drm": False,
        "use_cookies": bool(use_cookies),
        "playlist_item": playlist_item,
        "resolved_referer": resolved_referer,
        "has_playlist_url": _detect_playlist_companion_url(url),
        "qualities": qualities,
        "raw_formats": raw_formats,
        "subtitles": _build_subtitles_list(info),
        "candidates": [],
    }


def analyze_target(
    url: str,
    page_url: str | None = None,
    fallback_title: str | None = None,
    target_kind: str = "url",
    headers: dict[str, str] | None = None,
    cookies: list[dict[str, Any]] | None = None,
    intercepted_streams: list[dict[str, Any]] | None = None,
    allow_playlist: bool = False,
    media_src: str | None = None,
) -> dict[str, Any]:
    """Resolve a target video URL (player, thumbnail, or direct stream) into downloadable formats."""
    url = (url or "").strip()
    page_url = (page_url or url).strip()
    if not is_valid_http_url(url):
        raise ValueError("URL invalide : utilise une adresse commençant par http:// ou https://.")

    clean_headers = _sanitize_headers(headers, referer_fallback=page_url)
    url, preferred_img_index = normalize_social_url(
        url, headers=clean_headers, cookies=cookies, resolve_redirects=True
    )

    # 1. Early manifest DRM check
    if _check_manifest_drm(url, clean_headers):
        return {
            "status": "drm_protected",
            "mode": "drm",
            "url": url,
            "page_url": page_url,
            "site_name": extract_site_name(page_url),
            "title": fallback_title or "Contenu protégé par DRM",
            "is_drm": True,
            "message": (
                "Ce flux utilise une protection DRM (Widevine / PlayReady / FairPlay). "
                "WebAspi ne contourne pas les protections DRM."
            ),
            "qualities": [],
            "raw_formats": [],
            "subtitles": [],
        }

    # 2. Playlist mode (with automatic cookie-free fallback)
    if allow_playlist or _is_pure_playlist_url(url):
        attempts = [cookies, None] if cookies else [None]
        for attempt_cookies in attempts:
            try:
                pl_info = _ytdlp_extract(url, clean_headers, attempt_cookies, flat_playlist=True)
                if pl_info and pl_info.get("entries"):
                    res = _format_playlist_response(pl_info, url, page_url)
                    res["use_cookies"] = bool(attempt_cookies)
                    return res
            except DownloadError:
                continue

    # 3. Primary yt-dlp extraction (with RAM cookies, automatic cookie-free fallback)
    ytdlp_error_msg = ""
    attempts = [cookies, None] if cookies else [None]
    for attempt_cookies in attempts:
        try:
            info = _ytdlp_extract(url, clean_headers, attempt_cookies, flat_playlist=False)
            if info:
                if "entries" in info and info["entries"] is not None:
                    raw_entries = list(info["entries"])
                    playable_entries: list[tuple[int, dict[str, Any]]] = [
                        (idx, e)
                        for idx, e in enumerate(raw_entries, start=1)
                        if isinstance(e, dict) and _has_playable_formats(e)
                    ]
                    if len(playable_entries) == 0:
                        if attempt_cookies is None:
                            return {
                                "status": "error",
                                "mode": "none",
                                "url": url,
                                "page_url": page_url,
                                "site_name": extract_site_name(page_url or url),
                                "title": fallback_title or info.get("title") or "Aucune vidéo",
                                "is_drm": False,
                                "message": "Ce post ne contient aucune vidéo (publication photo uniquement).",
                                "qualities": [],
                                "raw_formats": [],
                                "subtitles": [],
                            }
                        continue
                    if len(playable_entries) == 1:
                        real_idx, single = playable_entries[0]
                        return _build_ok_response(
                            single,
                            url,
                            page_url,
                            "yt_dlp",
                            fallback_title=fallback_title or info.get("title"),
                            use_cookies=bool(attempt_cookies),
                            playlist_item=real_idx,
                        )
                    base_title = info.get("title") or fallback_title or "Carrousel"
                    target_parent_url = info.get("webpage_url") or url
                    carousel_items: list[dict[str, Any]] = []
                    for pos, (real_idx, entry) in enumerate(playable_entries, start=1):
                        thumbs = entry.get("thumbnails") or []
                        thumb = entry.get("thumbnail") or (thumbs[-1].get("url") if thumbs else None)
                        carousel_items.append(
                            {
                                "index": pos,
                                "playlist_item": real_idx,
                                "url": target_parent_url,
                                "title": entry.get("title") or f"{base_title} — Vidéo {pos}",
                                "duration": entry.get("duration"),
                                "duration_text": format_duration(entry.get("duration")),
                                "thumbnail": thumb,
                            }
                        )
                    return {
                        "status": "playlist",
                        "mode": "yt_dlp_carousel",
                        "is_carousel": True,
                        "preferred_item": preferred_img_index,
                        "use_cookies": bool(attempt_cookies),
                        "url": target_parent_url,
                        "page_url": page_url,
                        "site_name": extract_site_name(page_url or target_parent_url),
                        "title": base_title,
                        "count": len(carousel_items),
                        "entries": carousel_items[:200],
                        "is_drm": False,
                    }
                if _has_playable_formats(info):
                    return _build_ok_response(
                        info,
                        url,
                        page_url,
                        "yt_dlp",
                        fallback_title=fallback_title,
                        use_cookies=bool(attempt_cookies),
                    )
                if attempt_cookies is None:
                    return _build_ok_response(
                        info,
                        url,
                        page_url,
                        "yt_dlp",
                        fallback_title=fallback_title,
                        use_cookies=False,
                    )
        except DownloadError as exc:
            ytdlp_error_msg = str(exc)
            low = ytdlp_error_msg.lower()
            if any(k in low for k in ("drm", "widevine", "playready", "fairplay")):
                return {
                    "status": "drm_protected",
                    "mode": "drm",
                    "url": url,
                    "page_url": page_url,
                    "site_name": extract_site_name(page_url),
                    "title": fallback_title or "Contenu protégé par DRM",
                    "is_drm": True,
                    "message": "Ce contenu est protégé par DRM et ne peut pas être téléchargé par WebAspi.",
                    "qualities": [],
                    "raw_formats": [],
                    "subtitles": [],
                }
        except Exception as exc:
            ytdlp_error_msg = str(exc)

    # 4. Level 2 fallback: probe streams already intercepted by the browser extension (with initiator Referer)
    if intercepted_streams:
        non_drm_streams = [s for s in intercepted_streams if not s.get("drm_suspected") and is_valid_http_url(s.get("url"))]
        def stream_rank(s: dict[str, Any]) -> tuple[int, int]:
            st = (s.get("stream_type") or "").lower()
            prio = 0 if st == "hls" else 1 if st == "dash" else 2
            return (prio, -(int(s.get("size_bytes") or 0)))

        non_drm_streams.sort(key=stream_rank)
        for stream in non_drm_streams[:4]:
            s_url = stream["url"]
            initiator = stream.get("initiator") or ""
            stream_ref = initiator if is_valid_http_url(initiator) else page_url
            stream_headers = _sanitize_headers(headers, referer_fallback=stream_ref)
            if _check_manifest_drm(s_url, stream_headers):
                continue
            for attempt_cookies in ([cookies, None] if cookies else [None]):
                try:
                    s_info = _ytdlp_extract(s_url, stream_headers, attempt_cookies, flat_playlist=False)
                    if s_info and _has_playable_formats(s_info):
                        res = _build_ok_response(
                            s_info,
                            s_url,
                            page_url,
                            "intercepted_stream",
                            fallback_title=fallback_title or "Vidéo détectée",
                            use_cookies=bool(attempt_cookies),
                            resolved_referer=stream_headers.get("Referer"),
                        )
                        res["title"] = fallback_title or res["title"]
                        return res
                except Exception:
                    continue

        if non_drm_streams:
            return {
                "status": "candidates",
                "mode": "intercepted",
                "url": url,
                "page_url": page_url,
                "site_name": extract_site_name(page_url),
                "title": fallback_title or "Flux interceptés sur l'onglet",
                "is_drm": False,
                "candidates": [
                    {
                        "url": s["url"],
                        "type": s.get("stream_type") or _guess_stream_type(s["url"]),
                        "size_bytes": s.get("size_bytes"),
                        "initiator": s.get("initiator") or "",
                        "source": "extension",
                    }
                    for s in non_drm_streams[:15]
                ],
                "qualities": [{"value": "best", "label": "Meilleure qualité disponible", "height": 99999}],
                "raw_formats": [],
                "subtitles": [],
            }

    # 4b. Level 3 fallback: direct <video src="https://..."> URL preserved from the DOM
    if media_src and is_valid_http_url(media_src) and media_src.strip() != url:
        ms_url = media_src.strip()
        if not _check_manifest_drm(ms_url, clean_headers):
            for attempt_cookies in ([cookies, None] if cookies else [None]):
                try:
                    m_info = _ytdlp_extract(ms_url, clean_headers, attempt_cookies, flat_playlist=False)
                    if m_info and _has_playable_formats(m_info):
                        res = _build_ok_response(
                            m_info,
                            ms_url,
                            page_url,
                            "direct_media_src",
                            fallback_title=fallback_title or "Vidéo HTML5",
                            use_cookies=bool(attempt_cookies),
                            resolved_referer=clean_headers.get("Referer"),
                        )
                        res["title"] = fallback_title or res["title"]
                        return res
                except Exception:
                    continue
            # Direct raw media file extension fallback
            low_ms = ms_url.lower().split("?", 1)[0]
            if low_ms.endswith((".mp4", ".webm", ".mkv", ".mov", ".m4v")):
                return {
                    "status": "ok",
                    "mode": "direct_media_src",
                    "url": ms_url,
                    "page_url": page_url,
                    "site_name": extract_site_name(page_url),
                    "title": fallback_title or "Vidéo directe",
                    "thumbnail": None,
                    "duration": None,
                    "duration_text": None,
                    "uploader": extract_site_name(page_url),
                    "extractor": "direct",
                    "is_drm": False,
                    "use_cookies": False,
                    "playlist_item": None,
                    "resolved_referer": clean_headers.get("Referer"),
                    "has_playlist_url": None,
                    "qualities": [{"value": "best", "label": "Meilleure qualité disponible", "height": 99999, "filesize": None, "fps": None, "hdr": False}],
                    "raw_formats": [],
                    "subtitles": [],
                    "candidates": [],
                }

    # 5. Lightweight HTML scan fallback for generic pages
    if target_kind != "thumbnail":
        try:
            candidates = _scan_html_candidates(url, clean_headers)
            if candidates:
                return {
                    "status": "candidates",
                    "mode": "html_scan",
                    "url": url,
                    "page_url": page_url,
                    "site_name": extract_site_name(page_url),
                    "title": fallback_title or "Flux trouvés dans la page",
                    "is_drm": False,
                    "candidates": candidates,
                    "qualities": [{"value": "best", "label": "Meilleure qualité disponible", "height": 99999}],
                    "raw_formats": [],
                    "subtitles": [],
                }
        except Exception:
            pass

    # 6. Only prompt for playback when generic/no dedicated extractor matched
    is_generic_miss = (not ytdlp_error_msg) or ("unsupported url" in ytdlp_error_msg.lower())
    if target_kind in ("player", "iframe", "point") and is_generic_miss:
        return {
            "status": "needs_playback",
            "mode": "none",
            "url": url,
            "page_url": page_url,
            "site_name": extract_site_name(page_url),
            "title": fallback_title or "Lecteur détecté sans flux actif",
            "is_drm": False,
            "message": (
                "Ce lecteur n'a pas encore exposé son flux vidéo. "
                "Lance la lecture dans ton navigateur (clique sur Play), puis reviens sur WebAspi "
                "et clique sur « Rafraîchir l'aperçu » ou « Réessayer »."
            ),
            "qualities": [],
            "raw_formats": [],
            "subtitles": [],
        }

    friendly = _friendly_meta_error(ytdlp_error_msg)
    return {
        "status": "error",
        "mode": "none",
        "url": url,
        "page_url": page_url,
        "site_name": extract_site_name(page_url),
        "title": fallback_title or "Analyse impossible",
        "is_drm": False,
        "message": (
            friendly
            if friendly
            else (
                f"Impossible de récupérer les formats pour cette vidéo : {ytdlp_error_msg[:260]}"
                if ytdlp_error_msg
                else "Aucune vidéo exploitable n'a été trouvée à cet emplacement."
            )
        ),
        "qualities": [],
        "raw_formats": [],
        "subtitles": [],
    }
