"""Tests for animated WebP logo assets, DownloadManager activity listener, and DesktopIconAnimator."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageSequence

from backend import icon_animator
from backend.config import APP_NAME, ASSETS_DIR, UI_DIR
from backend.downloader import DownloadManager
from backend.ephemeral import EphemeralMemoryStore
from backend.storage import Storage


def test_animated_webp_assets_are_valid_rgba_loops():
    specs = [
        (UI_DIR / "assets" / "logo_anim.webp", (128, 128)),
        (ASSETS_DIR / "webaspi_anim.webp", (64, 64)),
    ]
    for path, expected_size in specs:
        assert path.is_file(), f"Asset manquant : {path}"
        with Image.open(path) as im:
            assert im.size == expected_size
            assert getattr(im, "is_animated", False) is True
            assert im.info.get("loop", 0) == 0
            frames = [f.convert("RGBA") for f in ImageSequence.Iterator(im)]
        assert len(frames) >= 32
        first = frames[0]
        w, h = first.size
        # All 4 outer corners must be transparent thanks to the squircle alpha mask
        for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
            assert first.getpixel((cx, cy))[3] == 0


def test_download_manager_activity_listener_transitions(tmp_path: Path, monkeypatch):
    ephemeral = EphemeralMemoryStore()
    storage = Storage(db_path=tmp_path / "test.db", ephemeral=ephemeral)
    manager = DownloadManager(storage, ephemeral)

    events: list[bool] = []
    manager.add_activity_listener(events.append)

    gate = threading.Event()
    started = threading.Event()

    def fake_run(dl_id: str) -> None:
        started.set()
        gate.wait(timeout=3.0)
        manager._finish_worker(dl_id)

    monkeypatch.setattr(manager, "_run_download", fake_run)

    try:
        r1 = manager.enqueue(url="https://example.com/v1.mp4", title="V1")
        assert started.wait(timeout=2.0)
        assert manager.has_active_downloads() is True
        assert events == [True]

        # Enqueue a second concurrent download: must NOT fire a duplicate True
        r2 = manager.enqueue(url="https://example.com/v2.mp4", title="V2")
        assert r1["id"] != r2["id"]
        assert manager.has_active_downloads() is True
        assert events == [True]

        # Release both workers and wait for completion
        gate.set()
        deadline = time.time() + 3.0
        while manager.has_active_downloads() and time.time() < deadline:
            time.sleep(0.02)

        assert manager.has_active_downloads() is False
        assert events == [True, False]
    finally:
        gate.set()
        manager.shutdown()


def test_desktop_icon_animator_cycle_and_restore(tmp_path: Path, monkeypatch):
    # Create a tiny 4-frame animated WebP for fast deterministic testing
    anim_path = tmp_path / "mini_anim.webp"
    colors = [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 0, 255)]
    imgs = [Image.new("RGBA", (64, 64), c) for c in colors]
    imgs[0].save(anim_path, format="WEBP", save_all=True, append_images=imgs[1:], duration=50, loop=0)

    ico_path = tmp_path / "mini.ico"
    imgs[0].save(ico_path, format="ICO", sizes=[(16, 16), (48, 48)])

    tray = MagicMock()
    applied_hicons: list[tuple[int, int | None, int | None]] = []
    destroyed: list[int] = []

    monkeypatch.setattr(icon_animator, "_apply_hicons_to_hwnd", lambda hwnd, hb, hs: applied_hicons.append((hwnd, hb, hs)))
    monkeypatch.setattr(icon_animator, "_is_window_visible", lambda hwnd: True)
    monkeypatch.setattr(icon_animator, "_destroy_hicon", lambda h: destroyed.append(h) if h else None)

    animator = icon_animator.DesktopIconAnimator(
        tray=tray,
        anim_path=anim_path,
        ico_path=ico_path,
        fps=40.0,
        win32_enabled=False,
    )
    animator.start()
    try:
        animator.set_active(True)
        deadline = time.time() + 1.5
        while tray.set_icon_image.call_count < 3 and time.time() < deadline:
            time.sleep(0.01)

        assert tray.set_icon_image.call_count >= 3
        tray.set_title.assert_any_call(f"{APP_NAME} — Téléchargement en cours…")

        # Return to idle -> static icon restored
        reset_before = tray.reset_icon.call_count
        animator.set_active(False)
        deadline = time.time() + 1.5
        while tray.reset_icon.call_count <= reset_before and time.time() < deadline:
            time.sleep(0.01)
        assert tray.reset_icon.call_count > reset_before
    finally:
        animator.stop()

    assert animator._thread is None


@pytest.mark.skipif(os.name != "nt", reason="Test Win32 HICON uniquement sur Windows")
def test_win32_pil_to_hicon_roundtrip():
    img = Image.new("RGBA", (48, 48), (6, 182, 212, 255))
    hicon = icon_animator._pil_to_hicon(img, 48)
    assert isinstance(hicon, int) and hicon != 0
    icon_animator._destroy_hicon(hicon)
