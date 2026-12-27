"""Safe local filesystem browser for the dark-themed WebAspi folder picker."""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import string
from pathlib import Path
from typing import Any

_ILLEGAL_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SKIP_NAMES = {"System Volume Information", "$RECYCLE.BIN", "$Recycle.Bin", "Recovery"}


def _disk_usage_safe(path: Path) -> tuple[int | None, int | None]:
    try:
        usage = shutil.disk_usage(str(path))
        return int(usage.free), int(usage.total)
    except OSError:
        return None, None


def list_roots(current_download_dir: str | None = None) -> dict[str, Any]:
    """Return quick-access folders and mounted drives with free space."""
    home = Path.home()
    candidates: list[tuple[str, Path]] = []
    if current_download_dir:
        candidates.append(("Dossier actuel", Path(current_download_dir).expanduser()))
    candidates.extend(
        [
            ("Téléchargements", home / "Downloads"),
            ("Vidéos", home / "Videos"),
            ("Bureau", home / "Desktop"),
            ("Documents", home / "Documents"),
            ("Dossier personnel", home),
        ]
    )

    seen: set[str] = set()
    places: list[dict[str, str]] = []
    for label, p in candidates:
        try:
            if not p.exists() or not p.is_dir():
                continue
            resolved = str(p.resolve())
        except OSError:
            continue
        key = resolved.lower()
        if key in seen:
            continue
        seen.add(key)
        places.append({"name": label, "path": resolved})

    drives: list[dict[str, Any]] = []
    if os.name == "nt":
        try:
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        except Exception:
            bitmask = 0
        for idx, letter in enumerate(string.ascii_uppercase):
            if bitmask & (1 << idx):
                root = Path(f"{letter}:\\")
                try:
                    if not root.exists():
                        continue
                except OSError:
                    continue
                free_b, total_b = _disk_usage_safe(root)
                drives.append(
                    {
                        "name": f"Disque {letter}:",
                        "path": str(root),
                        "free_bytes": free_b,
                        "total_bytes": total_b,
                    }
                )
    else:
        free_b, total_b = _disk_usage_safe(Path("/"))
        drives.append({"name": "Racine /", "path": "/", "free_bytes": free_b, "total_bytes": total_b})

    return {"places": places, "drives": drives}


def _build_breadcrumbs(target: Path) -> list[dict[str, str]]:
    crumbs: list[dict[str, str]] = []
    parts = list(target.parts)
    if not parts:
        return [{"name": str(target), "path": str(target)}]
    current = Path(parts[0])
    crumbs.append({"name": parts[0].rstrip("\\") or parts[0], "path": str(current)})
    for part in parts[1:]:
        current = current / part
        crumbs.append({"name": part, "path": str(current)})
    return crumbs


def list_directory(raw_path: str | None = None) -> dict[str, Any]:
    """List subdirectories safely, skipping protected Windows junctions/system folders."""
    if raw_path and raw_path.strip():
        target = Path(raw_path.strip()).expanduser()
    else:
        target = Path.home()

    try:
        target = target.resolve()
    except OSError:
        raise ValueError(f"Chemin invalide : {raw_path}")

    while not target.exists() and target.parent != target:
        target = target.parent

    if not target.exists() or not target.is_dir():
        raise ValueError(f"Dossier introuvable : {raw_path}")

    folders: list[dict[str, str]] = []
    try:
        with os.scandir(target) as it:
            for entry in it:
                name = entry.name
                if name in _SKIP_NAMES or name.startswith("$"):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                folders.append({"name": name, "path": str(Path(entry.path))})
    except PermissionError:
        raise PermissionError(f"Accès refusé au dossier : {target}")
    except OSError as exc:
        raise ValueError(f"Impossible de lire le dossier : {exc}")

    folders.sort(key=lambda item: item["name"].lower())
    parent_path = str(target.parent) if target.parent != target else None
    free_b, total_b = _disk_usage_safe(target)

    return {
        "current_path": str(target),
        "parent_path": parent_path,
        "breadcrumbs": _build_breadcrumbs(target),
        "folders": folders,
        "free_bytes": free_b,
        "total_bytes": total_b,
    }


def create_subdirectory(parent_path: str, name: str) -> dict[str, Any]:
    """Create a single direct child directory safely (blocks traversal and illegal chars)."""
    if not parent_path or not str(parent_path).strip():
        raise ValueError("Dossier parent manquant.")
    parent = Path(parent_path).expanduser().resolve()
    if not parent.exists() or not parent.is_dir():
        raise ValueError("Le dossier parent n'existe pas.")

    raw_name = str(name or "").strip()
    if not raw_name or raw_name in (".", ".."):
        raise ValueError("Nom de dossier invalide.")
    if ".." in raw_name or "/" in raw_name or "\\" in raw_name:
        raise ValueError("Le nom du dossier ne peut pas contenir de séparateur de chemin ni '..'.")
    if _ILLEGAL_NAME_RE.search(raw_name):
        raise ValueError("Le nom du dossier contient des caractères interdits par Windows.")

    clean_name = raw_name.strip(" .")
    if not clean_name:
        raise ValueError("Nom de dossier invalide.")

    target = parent / clean_name
    target.mkdir(parents=False, exist_ok=True)
    return {"ok": True, "path": str(target.resolve()), "name": clean_name}
