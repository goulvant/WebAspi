"""Configuration, paths, default settings, and FFmpeg discovery for WebAspi."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

APP_NAME = "WebAspi"
APP_VERSION = "1.0.1"
API_HOST = "127.0.0.1"
API_PORT = 47891
API_BASE_URL = f"http://{API_HOST}:{API_PORT}"

IS_FROZEN = bool(getattr(sys, "frozen", False))

if IS_FROZEN:
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    APP_DIR = Path(sys.executable).resolve().parent
else:
    BUNDLE_DIR = Path(__file__).resolve().parent.parent
    APP_DIR = BUNDLE_DIR

UI_DIR = BUNDLE_DIR / "ui"
ASSETS_DIR = BUNDLE_DIR / "assets"
EXTENSION_DIR = APP_DIR / "extension"


def get_data_dir() -> Path:
    """Return persistent user data directory (%APPDATA%\\WebAspi on Windows)."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        path = Path(appdata) / APP_NAME
    else:
        path = APP_DIR / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_default_download_dir() -> Path:
    """Return default download folder under user Downloads\\WebAspi."""
    downloads = Path.home() / "Downloads" / APP_NAME
    downloads.mkdir(parents=True, exist_ok=True)
    return downloads


DB_PATH = get_data_dir() / "webaspi.db"
TOKEN_PATH = get_data_dir() / "pairing_token.txt"

DEFAULT_SETTINGS: dict[str, Any] = {
    "download_dir": str(get_default_download_dir()),
    "organize_by_site": False,
    "max_concurrent": 2,
    "default_format": "mp4",
    "default_quality": "best",
    "default_subtitles": "none",  # "none" | "embed" | "srt"
    "default_preset_id": "video_1080_mp4",
    "custom_presets": [],
    "rate_limit_mbps": 0.0,
    "default_embed_metadata": False,
    "auto_capture_on_focus": True,
    "close_to_tray": True,
    "discreet_mode": False,
}


def _ensure_dir_in_path(directory: str) -> str:
    """Prepend directory to os.environ['PATH'] once so yt-dlp's FFmpegFD finds ffmpeg.exe."""
    norm = str(Path(directory).resolve())
    cur = os.environ.get("PATH", "")
    parts = [p for p in cur.split(os.pathsep) if p]
    if not any(os.path.normcase(os.path.abspath(p)) == os.path.normcase(norm) for p in parts):
        os.environ["PATH"] = f"{norm}{os.pathsep}{cur}" if cur else norm
    return norm


def find_ffmpeg_dir() -> str | None:
    """Locate a directory containing ffmpeg executable (bundled, PATH, or static_ffmpeg)."""
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"

    # 1. Bundled inside PyInstaller output (or %APPDATA%\WebAspi\bin fallback)
    if IS_FROZEN:
        for candidate_dir in (
            BUNDLE_DIR / "ffmpeg",
            APP_DIR / "ffmpeg",
            BUNDLE_DIR,
            get_data_dir() / "bin",
        ):
            if (candidate_dir / exe_name).exists():
                return _ensure_dir_in_path(str(candidate_dir.resolve()))

    # 2. System PATH
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return str(Path(sys_ffmpeg).resolve().parent)

    # 3. static_ffmpeg in virtualenv
    try:
        import static_ffmpeg

        ffmpeg_path, _ = static_ffmpeg.run.get_or_fetch_platform_executables_else_raise()
        if ffmpeg_path and Path(ffmpeg_path).exists():
            return _ensure_dir_in_path(str(Path(ffmpeg_path).resolve().parent))
    except Exception:
        pass

    return None


def get_ffmpeg_info() -> dict[str, Any]:
    """Return structured availability info for FFmpeg."""
    ffdir = find_ffmpeg_dir()
    if ffdir:
        exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
        candidate = Path(ffdir) / exe_name
        return {
            "available": True,
            "path": str(candidate if candidate.exists() else ffdir),
            "dir": ffdir,
        }
    return {"available": False, "path": None, "dir": None}


def find_deno_path() -> str | None:
    """Locate deno executable for yt-dlp EJS YouTube challenge solving."""
    exe_name = "deno.exe" if sys.platform == "win32" else "deno"

    # 1. Bundled inside PyInstaller output (or %APPDATA%\WebAspi\bin fallback)
    if IS_FROZEN:
        for candidate_dir in (
            BUNDLE_DIR / "deno",
            APP_DIR / "deno",
            BUNDLE_DIR,
            get_data_dir() / "bin",
        ):
            cand = candidate_dir / exe_name
            if cand.exists():
                return str(cand.resolve())

    # 2. Next to current Python executable (virtualenv Scripts/bin)
    venv_cand = Path(sys.executable).resolve().parent / exe_name
    if venv_cand.exists():
        return str(venv_cand)

    # 3. System PATH
    sys_deno = shutil.which("deno")
    if sys_deno:
        return str(Path(sys_deno).resolve())

    # 4. deno PyPI package helper
    try:
        import deno

        finder = getattr(deno, "find_deno_bin", None)
        if callable(finder):
            found = finder()
            if found and Path(found).exists():
                return str(Path(found).resolve())
    except Exception:
        pass

    return None


def get_ytdlp_js_opts() -> dict[str, Any]:
    """Return yt-dlp js_runtimes config pointing at deno when available."""
    deno_path = find_deno_path()
    if deno_path:
        return {"js_runtimes": {"deno": {"path": deno_path}}}
    return {}
