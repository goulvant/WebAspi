"""Animated Windows taskbar (WM_SETICON) and System Tray (pystray) icon controller."""
from __future__ import annotations

import ctypes
import io
import os
import threading
from pathlib import Path
from typing import Any

from PIL import Image, ImageSequence

from .config import APP_NAME, ASSETS_DIR

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
SMTO_ABORTIFHUNG = 0x0002

_user32 = None
if os.name == "nt":
    try:
        _user32 = ctypes.windll.user32
        _user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        _user32.FindWindowW.restype = ctypes.c_void_p

        _user32.IsWindow.argtypes = [ctypes.c_void_p]
        _user32.IsWindow.restype = ctypes.c_int

        _user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        _user32.IsWindowVisible.restype = ctypes.c_int

        _user32.LoadImageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        _user32.LoadImageW.restype = ctypes.c_void_p

        _user32.CreateIconFromResourceEx.argtypes = [
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        _user32.CreateIconFromResourceEx.restype = ctypes.c_void_p

        _user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        _user32.DestroyIcon.restype = ctypes.c_int

        _user32.SendMessageTimeoutW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        _user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
    except Exception:
        _user32 = None


def find_win32_hwnd(window_title: str) -> int | None:
    """Find top-level Win32 window handle by exact title."""
    if _user32 is None:
        return None
    try:
        hwnd = _user32.FindWindowW(None, window_title)
        return int(hwnd) if hwnd else None
    except Exception:
        return None


def _pil_to_hicon(image: Image.Image, size: int) -> int | None:
    """Create a Win32 HICON in RAM from a PIL RGBA image using PNG bytes (no temp files)."""
    if _user32 is None:
        return None
    try:
        rgba = image.convert("RGBA")
        if rgba.size != (size, size):
            rgba = rgba.resize((size, size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgba.save(buf, format="PNG")
        data = buf.getvalue()
        hicon = _user32.CreateIconFromResourceEx(data, len(data), 1, 0x00030000, size, size, 0)
        return int(hicon) if hicon else None
    except Exception:
        return None


def _load_ico_hicon(ico_path: Path, size: int, default_size: bool = False) -> int | None:
    if _user32 is None or not ico_path.exists():
        return None
    try:
        flags = LR_LOADFROMFILE | (LR_DEFAULTSIZE if default_size else 0)
        hicon = _user32.LoadImageW(None, str(ico_path), IMAGE_ICON, size, size, flags)
        if hicon:
            return int(hicon)
    except Exception:
        pass
    try:
        with Image.open(ico_path) as im:
            return _pil_to_hicon(im, size)
    except Exception:
        return None


def _destroy_hicon(handle: int | None) -> None:
    if _user32 is None or not handle:
        return
    try:
        _user32.DestroyIcon(ctypes.c_void_p(handle))
    except Exception:
        pass


def _is_window_visible(hwnd: int) -> bool:
    if _user32 is None or not hwnd:
        return False
    try:
        handle = ctypes.c_void_p(hwnd)
        return bool(_user32.IsWindow(handle)) and bool(_user32.IsWindowVisible(handle))
    except Exception:
        return False


def _apply_hicons_to_hwnd(hwnd: int, hicon_big: int | None, hicon_small: int | None) -> None:
    if _user32 is None or not hwnd:
        return
    try:
        handle = ctypes.c_void_p(hwnd)
        if not _user32.IsWindow(handle):
            return
        result = ctypes.c_size_t(0)
        if hicon_big:
            _user32.SendMessageTimeoutW(
                handle, WM_SETICON, ICON_BIG, hicon_big, SMTO_ABORTIFHUNG, 100, ctypes.byref(result)
            )
        if hicon_small:
            _user32.SendMessageTimeoutW(
                handle, WM_SETICON, ICON_SMALL, hicon_small, SMTO_ABORTIFHUNG, 100, ctypes.byref(result)
            )
    except Exception:
        pass


class DesktopIconAnimator:
    """Animates both the Windows taskbar icon and System Tray icon while downloads are active."""

    def __init__(
        self,
        tray: Any = None,
        anim_path: Path | None = None,
        ico_path: Path | None = None,
        fps: float = 8.0,
        win32_enabled: bool | None = None,
    ) -> None:
        self._tray = tray
        self._anim_path = Path(anim_path) if anim_path is not None else ASSETS_DIR / "webaspi_anim.webp"
        self._ico_path = Path(ico_path) if ico_path is not None else ASSETS_DIR / "webaspi.ico"
        self._interval = 1.0 / max(1.0, float(fps))
        self._win32_enabled = (_user32 is not None) if win32_enabled is None else bool(win32_enabled and _user32 is not None)

        self._lock = threading.Lock()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._active = False
        self._hwnd: int | None = None
        self._frame_idx = 0
        self._thread: threading.Thread | None = None

        self._tray_frames: list[Image.Image] = []
        self._hicons_big: list[int | None] = []
        self._hicons_small: list[int | None] = []
        self._static_big: int | None = None
        self._static_small: int | None = None
        self._owned_hicons: list[int] = []
        self._loaded = False

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True

        if self._win32_enabled:
            self._static_big = _load_ico_hicon(self._ico_path, 48, default_size=True)
            self._static_small = _load_ico_hicon(self._ico_path, 16, default_size=False)
            if self._static_big:
                self._owned_hicons.append(self._static_big)
            if self._static_small:
                self._owned_hicons.append(self._static_small)

        if not self._anim_path.is_file():
            return

        try:
            with Image.open(self._anim_path) as im:
                for raw_frame in ImageSequence.Iterator(im):
                    rgba = raw_frame.convert("RGBA")
                    if rgba.size != (64, 64):
                        rgba = rgba.resize((64, 64), Image.Resampling.LANCZOS)
                    self._tray_frames.append(rgba)
                    if self._win32_enabled:
                        hb = _pil_to_hicon(rgba, 48)
                        hs = _pil_to_hicon(rgba, 16)
                        self._hicons_big.append(hb)
                        self._hicons_small.append(hs)
                        if hb:
                            self._owned_hicons.append(hb)
                        if hs:
                            self._owned_hicons.append(hs)
        except Exception:
            self._tray_frames.clear()
            self._hicons_big.clear()
            self._hicons_small.clear()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._ensure_loaded()
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run, name="webaspi-icon-anim", daemon=True)
            self._thread.start()

    def attach_window(self, hwnd: int) -> None:
        with self._lock:
            self._hwnd = int(hwnd) if hwnd else None
        self.sync_window_icon()

    def sync_window_icon(self) -> None:
        """Immediately apply the current static or active frame HICON to the attached window."""
        if not self._win32_enabled:
            return
        with self._lock:
            hwnd = self._hwnd
            active = self._active
            idx = self._frame_idx
        if not hwnd:
            return
        if active and self._hicons_big:
            pos = idx % len(self._hicons_big)
            _apply_hicons_to_hwnd(hwnd, self._hicons_big[pos], self._hicons_small[pos])
        else:
            _apply_hicons_to_hwnd(hwnd, self._static_big, self._static_small)

    def set_active(self, active: bool) -> None:
        with self._lock:
            new_state = bool(active)
            if new_state == self._active:
                return
            self._active = new_state
            if new_state:
                self._frame_idx = 0
        self._wake_event.set()

    def _restore_static(self) -> None:
        if self._tray is not None:
            try:
                self._tray.reset_icon()
            except Exception:
                pass
        if self._win32_enabled:
            with self._lock:
                hwnd = self._hwnd
            if hwnd:
                _apply_hicons_to_hwnd(hwnd, self._static_big, self._static_small)

    def _apply_frame(self, idx: int) -> None:
        if not self._tray_frames:
            return
        pos = idx % len(self._tray_frames)
        if self._tray is not None:
            try:
                self._tray.set_icon_image(self._tray_frames[pos])
            except Exception:
                pass
        if self._win32_enabled and self._hicons_big:
            with self._lock:
                hwnd = self._hwnd
            if hwnd and _is_window_visible(hwnd):
                _apply_hicons_to_hwnd(hwnd, self._hicons_big[pos], self._hicons_small[pos])

    def _run(self) -> None:
        was_running_anim = False
        while not self._stop_event.is_set():
            with self._lock:
                active = self._active
                has_frames = bool(self._tray_frames)

            if not active or not has_frames:
                if was_running_anim:
                    self._restore_static()
                    was_running_anim = False
                self._wake_event.clear()
                # Re-check under lock to avoid missing a transition right before wait
                with self._lock:
                    if (self._active and self._tray_frames) or self._stop_event.is_set():
                        continue
                self._wake_event.wait()
                continue

            if not was_running_anim:
                was_running_anim = True
                if self._tray is not None:
                    try:
                        self._tray.set_title(f"{APP_NAME} — Téléchargement en cours…")
                    except Exception:
                        pass

            with self._lock:
                idx = self._frame_idx
                self._frame_idx = (self._frame_idx + 1) % max(1, len(self._tray_frames))

            self._apply_frame(idx)
            self._stop_event.wait(self._interval)

        if was_running_anim:
            self._restore_static()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        self._thread = None

        self._restore_static()

        with self._lock:
            to_destroy = list(self._owned_hicons)
            self._owned_hicons.clear()
            self._hicons_big.clear()
            self._hicons_small.clear()
            self._static_big = None
            self._static_small = None
        for handle in to_destroy:
            _destroy_hicon(handle)
