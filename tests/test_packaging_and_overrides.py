"""Unit tests for frozen-mode py_overrides, SHA-256 wheel updater, and bin fallback."""
from __future__ import annotations

import hashlib
import importlib
import sys
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend import config as cfg
from backend import py_overrides, updater


def _build_wheel(wheel_path: Path, entries: dict[str, bytes]) -> str:
    with zipfile.ZipFile(wheel_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return hashlib.sha256(wheel_path.read_bytes()).hexdigest()


def test_install_py_overrides_loads_override_package_and_ignores_missing(tmp_path: Path, monkeypatch):
    # Create a fake override package under a temp dir
    pkg_name = "yt_dlp"
    fake_pkg_dir = tmp_path / pkg_name
    fake_pkg_dir.mkdir(parents=True)
    (fake_pkg_dir / "__init__.py").write_text("MARKER = 'from_override'\n", encoding="utf-8")

    saved_meta = list(sys.meta_path)
    saved_modules = {k: v for k, v in sys.modules.items() if k == pkg_name or k.startswith(f"{pkg_name}.")}
    try:
        for k in list(saved_modules):
            sys.modules.pop(k, None)

        active = py_overrides.install_py_overrides(tmp_path)
        assert active == [pkg_name]
        assert isinstance(sys.meta_path[0], py_overrides._OverrideMetaPathFinder)

        # Calling again should not duplicate the finder
        count_before = sum(isinstance(f, py_overrides._OverrideMetaPathFinder) for f in sys.meta_path)
        active2 = py_overrides.install_py_overrides(tmp_path)
        count_after = sum(isinstance(f, py_overrides._OverrideMetaPathFinder) for f in sys.meta_path)
        assert active2 == [pkg_name]
        assert count_after == count_before

        mod = importlib.import_module(pkg_name)
        assert getattr(mod, "MARKER", None) == "from_override"

        # Non-overridden stdlib module continues to work normally
        assert sys.meta_path[0].find_spec("json") is None
    finally:
        sys.meta_path[:] = saved_meta
        for k in [m for m in list(sys.modules) if m == pkg_name or m.startswith(f"{pkg_name}.")]:
            sys.modules.pop(k, None)
        sys.modules.update(saved_modules)


def test_safe_extract_rejects_path_traversal(tmp_path: Path):
    wheel_path = tmp_path / "evil-1.0-py3-none-any.whl"
    _build_wheel(
        wheel_path,
        {
            "yt_dlp/__init__.py": b"",
            "yt_dlp/../escape.py": b"bad = True\n",
        },
    )
    staging = tmp_path / "staging"
    staging.mkdir()
    with pytest.raises(ValueError, match="Traversée"):
        updater._safe_extract_package_from_wheel(wheel_path, "yt_dlp", staging)


def test_download_and_extract_pure_wheel_rejects_bad_sha256(tmp_path: Path, monkeypatch):
    source_wheel = tmp_path / "src.whl"
    _build_wheel(
        source_wheel,
        {
            "yt_dlp/__init__.py": b"",
            "yt_dlp/version.py": b"__version__ = '2099.01.01'\n",
        },
    )
    wheel_bytes = source_wheel.read_bytes()

    def fake_get(self, url, stream=False, timeout=15, allow_redirects=False):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.is_redirect = False
        resp.status_code = 200
        if url.endswith("/json"):
            resp.json.return_value = {
                "info": {"version": "2099.01.01"},
                "urls": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": "yt_dlp-2099.01.01-py3-none-any.whl",
                        "url": "https://files.pythonhosted.org/fake.whl",
                        "digests": {"sha256": "0" * 64},
                    }
                ],
            }
            return resp
        resp.__enter__ = MagicMock(return_value=resp)
        resp.__exit__ = MagicMock(return_value=False)
        resp.iter_content.return_value = [wheel_bytes]
        return resp

    monkeypatch.setattr(updater.requests.Session, "get", fake_get)
    overrides = tmp_path / "overrides"
    with pytest.raises(ValueError, match="SHA-256"):
        updater._download_and_extract_pure_wheel("yt-dlp", "yt_dlp", overrides)
    assert not (overrides / "yt_dlp").exists()


def test_download_and_extract_pure_wheel_atomic_swap(tmp_path: Path, monkeypatch):
    source_wheel = tmp_path / "yt_dlp-2099.01.02-py3-none-any.whl"
    good_sha = _build_wheel(
        source_wheel,
        {
            "yt_dlp/__init__.py": b"NEW = True\n",
            "yt_dlp/version.py": b"__version__ = '2099.01.02'\n",
        },
    )
    wheel_bytes = source_wheel.read_bytes()

    def fake_get(self, url, stream=False, timeout=15, allow_redirects=False):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.is_redirect = False
        resp.status_code = 200
        if url.endswith("/json"):
            resp.json.return_value = {
                "info": {"version": "2099.01.02"},
                "urls": [
                    {
                        "packagetype": "bdist_wheel",
                        "filename": source_wheel.name,
                        "url": "https://files.pythonhosted.org/good.whl",
                        "digests": {"sha256": good_sha},
                    }
                ],
            }
            return resp
        resp.__enter__ = MagicMock(return_value=resp)
        resp.__exit__ = MagicMock(return_value=False)
        resp.iter_content.return_value = [wheel_bytes]
        return resp

    monkeypatch.setattr(updater.requests.Session, "get", fake_get)
    overrides = tmp_path / "overrides"
    old_pkg = overrides / "yt_dlp"
    old_pkg.mkdir(parents=True)
    (old_pkg / "__init__.py").write_text("OLD = True\n", encoding="utf-8")

    version, target, changed = updater._download_and_extract_pure_wheel("yt-dlp", "yt_dlp", overrides)
    assert version == "2099.01.02"
    assert changed is True
    assert target == old_pkg
    assert "NEW = True" in (target / "__init__.py").read_text(encoding="utf-8")
    assert not (overrides / "._old_yt_dlp").exists()
    assert not (overrides / ".staging_yt_dlp").exists()


def test_frozen_config_finds_binaries_in_data_bin_fallback(tmp_path: Path, monkeypatch):
    import os

    bundle_dir = tmp_path / "bundle"
    app_dir = tmp_path / "app"
    data_dir = tmp_path / "appdata"
    bin_dir = data_dir / "bin"
    bundle_dir.mkdir()
    app_dir.mkdir()
    bin_dir.mkdir(parents=True)

    ff_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    deno_name = "deno.exe" if sys.platform == "win32" else "deno"
    (bin_dir / ff_name).write_bytes(b"fake")
    (bin_dir / deno_name).write_bytes(b"fake")

    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    monkeypatch.setattr(cfg, "IS_FROZEN", True)
    monkeypatch.setattr(cfg, "BUNDLE_DIR", bundle_dir)
    monkeypatch.setattr(cfg, "APP_DIR", app_dir)
    monkeypatch.setattr(cfg, "get_data_dir", lambda: data_dir)

    assert cfg.find_ffmpeg_dir() == str(bin_dir.resolve())
    assert cfg.find_deno_path() == str((bin_dir / deno_name).resolve())
