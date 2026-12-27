"""Built-in yt-dlp version check and update helper."""
from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import requests
import yt_dlp

from .config import IS_FROZEN, get_data_dir


def get_ytdlp_version() -> str:
    try:
        import yt_dlp.version as yv

        return str(yv.__version__)
    except Exception:
        return "inconnue"


def check_ytdlp_update() -> dict[str, Any]:
    current = get_ytdlp_version()
    try:
        resp = requests.get("https://pypi.org/pypi/yt-dlp/json", timeout=8)
        resp.raise_for_status()
        latest = str(resp.json()["info"]["version"])
        return {
            "ok": True,
            "current": current,
            "latest": latest,
            "update_available": latest != current,
        }
    except Exception as exc:
        return {
            "ok": False,
            "current": current,
            "latest": None,
            "update_available": False,
            "error": str(exc)[:200],
        }


def update_ytdlp() -> dict[str, Any]:
    before = get_ytdlp_version()
    if IS_FROZEN:
        # In packaged .exe mode, fetch official standalone yt-dlp.exe into %APPDATA%\WebAspi\bin
        bin_dir = get_data_dir() / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        exe_path = bin_dir / "yt-dlp.exe"
        try:
            url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
            with requests.get(url, stream=True, timeout=30) as r:
                r.raise_for_status()
                with open(exe_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            f.write(chunk)
            ver = subprocess.check_output([str(exe_path), "--version"], text=True, timeout=10).strip()
            return {
                "ok": True,
                "before": before,
                "after": ver,
                "message": f"yt-dlp autonome téléchargé (v{ver}) dans {bin_dir}.",
            }
        except Exception as exc:
            return {"ok": False, "before": before, "after": before, "error": str(exc)[:300]}

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            return {
                "ok": False,
                "before": before,
                "after": before,
                "error": (proc.stderr or proc.stdout or "Erreur pip")[:400],
            }
        importlib.reload(yt_dlp.version)
        after = get_ytdlp_version()
        return {
            "ok": True,
            "before": before,
            "after": after,
            "message": (
                f"yt-dlp mis à jour : {before} → {after} (redémarre WebAspi pour activer le nouveau module)."
                if after != before
                else f"yt-dlp est déjà à jour (v{after})."
            ),
        }
    except Exception as exc:
        return {"ok": False, "before": before, "after": before, "error": str(exc)[:300]}
