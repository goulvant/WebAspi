"""Built-in and custom download presets for WebAspi."""
from __future__ import annotations

import copy
import uuid
from typing import Any

VALID_FORMATS = ("mp4", "mkv", "mp3", "m4a")
AUDIO_FORMATS = ("mp3", "m4a")
VALID_VIDEO_QUALITIES = ("best", "2160", "1440", "1080", "720", "480")
VALID_AUDIO_QUALITIES = ("best", "320", "256", "192", "128", "96")
VALID_SUBTITLES = ("none", "embed", "srt")
DEFAULT_PRESET_ID = "video_1080_mp4"

BUILTIN_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "video_1080_mp4",
        "name": "Vidéo HD 1080p (MP4)",
        "format": "mp4",
        "quality": "1080",
        "subtitle_mode": "none",
        "subtitle_lang": None,
        "embed_metadata": False,
        "built_in": True,
    },
    {
        "id": "video_best_mp4",
        "name": "Vidéo Qualité Max (MP4 + Métadonnées)",
        "format": "mp4",
        "quality": "best",
        "subtitle_mode": "none",
        "subtitle_lang": None,
        "embed_metadata": True,
        "built_in": True,
    },
    {
        "id": "music_mp3_320",
        "name": "Musique MP3 320 kbps + Pochette",
        "format": "mp3",
        "quality": "320",
        "subtitle_mode": "none",
        "subtitle_lang": None,
        "embed_metadata": True,
        "built_in": True,
    },
    {
        "id": "music_m4a_256",
        "name": "Audio M4A 256 kbps + Pochette",
        "format": "m4a",
        "quality": "256",
        "subtitle_mode": "none",
        "subtitle_lang": None,
        "embed_metadata": True,
        "built_in": True,
    },
    {
        "id": "archive_4k_mkv",
        "name": "Archive 4K (MKV + Sous-titres FR + Métadonnées)",
        "format": "mkv",
        "quality": "2160",
        "subtitle_mode": "embed",
        "subtitle_lang": "fr",
        "embed_metadata": True,
        "built_in": True,
    },
)

_BUILTIN_IDS = {p["id"] for p in BUILTIN_PRESETS}


def is_builtin_preset(preset_id: str | None) -> bool:
    return bool(preset_id and preset_id in _BUILTIN_IDS)


def validate_custom_preset(payload: dict[str, Any], preset_id: str | None = None) -> dict[str, Any]:
    """Validate and normalize a custom preset payload. Raises ValueError in French on invalid data."""
    if not isinstance(payload, dict):
        raise ValueError("Données de préréglage invalides.")

    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("Le nom du préréglage est obligatoire.")
    if len(name) > 80:
        name = name[:80].strip()

    fmt = str(payload.get("format") or "").strip().lower()
    if fmt not in VALID_FORMATS:
        raise ValueError(f"Format invalide : {fmt or '(vide)'}. Formats acceptés : {', '.join(VALID_FORMATS)}.")

    is_audio = fmt in AUDIO_FORMATS
    valid_quals = VALID_AUDIO_QUALITIES if is_audio else VALID_VIDEO_QUALITIES
    quality = str(payload.get("quality") or "best").strip().lower()
    if quality not in valid_quals:
        raise ValueError(
            f"Qualité invalide pour {fmt.upper()} : {quality}. "
            f"Valeurs acceptées : {', '.join(valid_quals)}."
        )

    sub_mode = str(payload.get("subtitle_mode") or "none").strip().lower()
    if sub_mode not in VALID_SUBTITLES:
        raise ValueError(f"Mode de sous-titres invalide : {sub_mode}.")

    sub_lang_raw = str(payload.get("subtitle_lang") or "").strip()
    if is_audio or sub_mode == "none":
        sub_mode = "none"
        sub_lang = None
    else:
        sub_lang = sub_lang_raw[:24] if sub_lang_raw else "fr"

    embed_metadata = bool(payload.get("embed_metadata", False))
    pid = (preset_id or str(payload.get("id") or "").strip() or f"custom_{uuid.uuid4().hex[:8]}")

    return {
        "id": pid,
        "name": name,
        "format": fmt,
        "quality": quality,
        "subtitle_mode": sub_mode,
        "subtitle_lang": sub_lang,
        "embed_metadata": embed_metadata,
        "built_in": False,
    }


def list_all_presets(settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return all built-in and valid custom presets annotated with is_default."""
    cfg = settings or {}
    default_id = str(cfg.get("default_preset_id") or DEFAULT_PRESET_ID)

    items: list[dict[str, Any]] = [copy.deepcopy(p) for p in BUILTIN_PRESETS]
    for raw in cfg.get("custom_presets") or []:
        if not isinstance(raw, dict):
            continue
        rid = str(raw.get("id") or "").strip()
        if not rid or is_builtin_preset(rid):
            continue
        try:
            items.append(validate_custom_preset(raw, preset_id=rid))
        except ValueError:
            continue

    known_ids = {p["id"] for p in items}
    effective_default = default_id if default_id in known_ids else DEFAULT_PRESET_ID
    for p in items:
        p["is_default"] = p["id"] == effective_default
    return items


def get_preset_by_id(settings: dict[str, Any] | None, preset_id: str | None) -> dict[str, Any] | None:
    if not preset_id:
        return None
    for p in list_all_presets(settings):
        if p["id"] == preset_id:
            return p
    return None


def get_default_preset(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the active default preset, falling back to video_1080_mp4."""
    cfg = settings or {}
    default_id = str(cfg.get("default_preset_id") or DEFAULT_PRESET_ID)
    found = get_preset_by_id(cfg, default_id)
    if found:
        return found
    fallback = copy.deepcopy(BUILTIN_PRESETS[0])
    fallback["is_default"] = True
    return fallback
