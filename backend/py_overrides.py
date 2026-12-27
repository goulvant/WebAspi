"""Pure-stdlib meta_path finder allowing PyInstaller builds to load updated yt-dlp wheels.

Under PyInstaller, ``PyiFrozenImporter`` sits before ``PathFinder`` in ``sys.meta_path``,
so simply prepending a folder to ``sys.path`` does not override frozen packages.
Inserting ``_OverrideMetaPathFinder`` at index 0 of ``sys.meta_path`` makes updated
pure-Python packages in ``%APPDATA%\\WebAspi\\py_overrides`` take precedence cleanly.
"""
from __future__ import annotations

import importlib.abc
import importlib.machinery
import os
import sys
from pathlib import Path
from typing import Sequence

OVERRIDE_PACKAGES: tuple[str, ...] = ("yt_dlp", "yt_dlp_ejs")


def get_overrides_dir() -> Path:
    """Return persistent directory for overridden pure-Python packages."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "WebAspi" / "py_overrides"
    if getattr(sys, "frozen", False):
        app_dir = Path(sys.executable).resolve().parent
    else:
        app_dir = Path(__file__).resolve().parent.parent
    return app_dir / "data" / "py_overrides"


class _OverrideMetaPathFinder(importlib.abc.MetaPathFinder):
    """Redirect imports of selected top-level packages to an override directory."""

    def __init__(self, override_dir: Path, prefixes: frozenset[str]) -> None:
        self.override_dir = Path(override_dir).resolve()
        self.prefixes = prefixes

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target=None,
    ) -> importlib.machinery.ModuleSpec | None:
        root = fullname.split(".", 1)[0]
        if root not in self.prefixes:
            return None
        search_path = list(path) if path is not None else [str(self.override_dir)]
        return importlib.machinery.PathFinder.find_spec(fullname, search_path, target)


def install_py_overrides(override_dir: Path | None = None) -> list[str]:
    """Install ``_OverrideMetaPathFinder`` at index 0 if valid override packages exist.

    Returns the list of active overridden top-level package names.
    Never raises so a corrupted override folder cannot break app startup.
    """
    try:
        target_dir = Path(override_dir) if override_dir is not None else get_overrides_dir()
        if not target_dir.is_dir():
            return []
        resolved = target_dir.resolve()
        active = [
            pkg
            for pkg in OVERRIDE_PACKAGES
            if (resolved / pkg).is_dir() and (resolved / pkg / "__init__.py").is_file()
        ]
        if not active:
            return []

        prefixes = frozenset(active)
        for existing in sys.meta_path:
            if (
                isinstance(existing, _OverrideMetaPathFinder)
                and existing.override_dir == resolved
            ):
                existing.prefixes = prefixes
                return active

        sys.meta_path.insert(0, _OverrideMetaPathFinder(resolved, prefixes))
        return active
    except Exception:
        return []
