"""Safe local filesystem browser for the dark-themed WebAspi folder picker."""
from __future__ import annotations

import ctypes
import os
import re
import shutil
import string
from pathlib import Path
from typing import Any

from .config import get_data_dir

_ILLEGAL_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED_RE = re.compile(r"^(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])$", re.IGNORECASE)
_SKIP_NAMES = {"System Volume Information", "$RECYCLE.BIN", "$Recycle.Bin", "Recovery"}


def _is_unc_path(raw: str) -> bool:
    s = raw.strip()
    if s.startswith("\\\\") or s.startswith("//"):
        return True
    low = s.lower()
    return low.startswith("\\\\?\\unc\\") or low.startswith("//?/unc/")


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _system_write_blocked_dirs() -> list[Path]:
    dirs: list[Path] = []
    if os.name == "nt":
        for env_key in ("SystemRoot", "WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
            val = os.environ.get(env_key)
            if val:
                try:
                    dirs.append(Path(val).resolve())
                except OSError:
                    pass
        appdata = os.environ.get("APPDATA")
        if appdata:
            dirs.append((Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup").resolve())
        programdata = os.environ.get("ProgramData")
        if programdata:
            dirs.append((Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup").resolve())
    return dirs


def assert_allowed_browse_or_output_path(raw_path: str | Path, *, for_write: bool = False) -> Path:
    """Validate that a folder path is local, non-UNC, outside WebAspi internals, and safe to write."""
    raw = str(raw_path or "").strip()
    if not raw:
        raise ValueError("Chemin de dossier manquant.")
    if _is_unc_path(raw):
        raise PermissionError("Les chemins réseau UNC ne sont pas autorisés.")

    try:
        resolved = Path(raw).expanduser().resolve()
    except OSError as exc:
        raise ValueError(f"Chemin invalide : {raw}") from exc

    if _is_unc_path(str(resolved)):
        raise PermissionError("Les chemins réseau UNC ne sont pas autorisés.")

    # Never expose or write into WebAspi's internal %APPDATA%\WebAspi (token, DB, py_overrides)
    try:
        app_data_dir = get_data_dir().resolve()
        if _is_relative_to(resolved, app_data_dir):
            raise PermissionError("Accès interdit au dossier interne de configuration WebAspi.")
    except PermissionError:
        raise
    except OSError:
        pass

    if for_write:
        for blocked in _system_write_blocked_dirs():
            if _is_relative_to(resolved, blocked):
                raise PermissionError("Impossible d'écrire dans ce dossier système Windows.")

    return resolved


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
    """List subdirectories safely, skipping UNC paths, internal app data, and protected junctions."""
    if raw_path and raw_path.strip():
        target = assert_allowed_browse_or_output_path(raw_path.strip(), for_write=False)
    else:
        target = Path.home().resolve()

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
    """Create a single direct child directory safely (blocks traversal, UNC, system dirs, and reserved names)."""
    parent = assert_allowed_browse_or_output_path(parent_path, for_write=True)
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
    base_name = clean_name.split(".", 1)[0].rstrip(" .")
    if _WIN_RESERVED_RE.match(base_name):
        raise ValueError("Nom de dossier réservé par Windows.")

    target = (parent / clean_name).resolve()
    if not _is_relative_to(target, parent):
        raise ValueError("Chemin de destination hors du dossier parent interdit.")

    target.mkdir(parents=False, exist_ok=True)
    return {"ok": True, "path": str(target), "name": clean_name}
