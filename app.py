"""WebAspi desktop entry point: starts local FastAPI server, System Tray, and PyWebView window."""
from __future__ import annotations

import ctypes
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path

import uvicorn

from backend.py_overrides import install_py_overrides

install_py_overrides()

from backend.config import API_BASE_URL, API_HOST, API_PORT, APP_NAME, ASSETS_DIR, get_data_dir
from backend.server import create_app
from backend.tray import TrayController

WINDOWS_MUTEX_NAME = "Local\\WebAspiDesktopMutex"


def _set_windows_app_id() -> None:
    """Assign an explicit AppUserModelID so the Windows taskbar displays WebAspi's icon instead of pythonw."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WebAspi.Desktop.1")
    except Exception:
        pass


def _apply_win32_window_icon(window_title: str, ico_path: Path) -> None:
    """Apply WM_SETICON (small & big) to the PyWebView Win32 HWND for titlebar, taskbar, and Alt+Tab."""
    if os.name != "nt" or not ico_path.exists():
        return
    try:
        user32 = ctypes.windll.user32
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        LR_DEFAULTSIZE = 0x0040
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        hwnd = 0
        for _ in range(20):
            hwnd = user32.FindWindowW(None, window_title)
            if hwnd:
                break
            time.sleep(0.1)
        if not hwnd:
            return

        hicon_big = user32.LoadImageW(0, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE | LR_DEFAULTSIZE)
        hicon_small = user32.LoadImageW(0, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        if hicon_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
        if hicon_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
    except Exception:
        pass


def _ensure_stdio() -> None:
    """Under pythonw.exe / PyInstaller --windowed, stdout and stderr are None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _show_dialog(message: str, title: str = APP_NAME, error: bool = False) -> None:
    if os.name == "nt":
        flags = 0x10 if error else 0x40  # MB_ICONERROR / MB_ICONINFORMATION
        try:
            ctypes.windll.user32.MessageBoxW(0, message, title, flags)
            return
        except Exception:
            pass
    print(message)


def _is_port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.35)
        return s.connect_ex((host, port)) == 0


def _start_server(fastapi_app) -> uvicorn.Server:
    _ensure_stdio()
    config = uvicorn.Config(
        fastapi_app,
        host=API_HOST,
        port=API_PORT,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="webaspi-api", daemon=True)
    thread.start()
    for _ in range(50):
        if _is_port_in_use(API_HOST, API_PORT):
            break
        time.sleep(0.1)
    return server


def _acquire_windows_mutex(name: str) -> int | None:
    """Create a local Windows mutex so Inno Setup can detect running instances (incl. tray)."""
    if os.name != "nt":
        return None
    try:
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, name)
        return int(handle) if handle else None
    except Exception:
        return None


def _release_windows_mutex(handle: int | None) -> None:
    if os.name != "nt" or not handle:
        return
    try:
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass


def main() -> None:
    _ensure_stdio()
    _set_windows_app_id()
    mutex_handle = _acquire_windows_mutex(WINDOWS_MUTEX_NAME)
    if _is_port_in_use(API_HOST, API_PORT):
        _release_windows_mutex(mutex_handle)
        _show_dialog(
            "WebAspi est déjà en cours d'exécution (vérifie l'icône dans la barre système près de l'horloge).",
            title=APP_NAME,
            error=False,
        )
        return

    fastapi_app = create_app()
    server = _start_server(fastapi_app)
    ui_key = fastapi_app.state.security.ui_session_key
    launch_url = f"{API_BASE_URL}/?ui_key={ui_key}"

    if "--headless" in sys.argv:
        print(f"{APP_NAME} démarré en mode headless sur {API_BASE_URL}")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            server.should_exit = True
        finally:
            _release_windows_mutex(mutex_handle)
        return

    quitting = {"value": False}
    window_ref: dict[str, object | None] = {"win": None}

    def show_window() -> None:
        win = window_ref["win"]
        if win is not None:
            try:
                win.show()
                win.restore()
                try:
                    win.on_top = True
                    win.on_top = False
                except Exception:
                    pass
            except Exception:
                pass

    fastapi_app.state.bring_to_front = show_window

    def toggle_discreet() -> None:
        st = fastapi_app.state.storage
        new_val = not bool(st.get_settings().get("discreet_mode", False))
        updated = st.update_settings({"discreet_mode": new_val})
        fastapi_app.state.ws_hub.broadcast_ui_sync("settings_updated", {"settings": updated})

    def is_discreet() -> bool:
        return bool(fastapi_app.state.storage.get_settings().get("discreet_mode", False))

    def open_folder() -> None:
        folder = fastapi_app.state.storage.get_settings()["download_dir"]
        Path(folder).mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]

    def quit_app() -> None:
        quitting["value"] = True
        tray.stop()
        win = window_ref["win"]
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        server.should_exit = True

    tray = TrayController(
        on_show=show_window,
        on_toggle_discreet=toggle_discreet,
        is_discreet=is_discreet,
        on_open_folder=open_folder,
        on_quit=quit_app,
    )
    tray_started = tray.start()

    try:
        import webview

        class DesktopBridge:
            def choose_folder(self) -> str | None:
                win = window_ref["win"]
                if win is None:
                    return None
                res = win.create_file_dialog(webview.FileDialog.FOLDER)
                if res and len(res) > 0:
                    return str(res[0])
                return None

        win = webview.create_window(
            APP_NAME,
            launch_url,
            width=1260,
            height=820,
            min_size=(940, 620),
            background_color="#0b0f17",
            js_api=DesktopBridge(),
        )
        window_ref["win"] = win

        def on_closing():
            if (
                tray_started
                and not quitting["value"]
                and fastapi_app.state.storage.get_settings().get("close_to_tray", True)
            ):
                try:
                    win.hide()
                except Exception:
                    pass
                return False
            tray.stop()
            return True

        win.events.closing += on_closing
        ico_path = ASSETS_DIR / "webaspi.ico"

        def on_shown() -> None:
            threading.Thread(
                target=_apply_win32_window_icon,
                args=(APP_NAME, ico_path),
                daemon=True,
            ).start()

        win.events.shown += on_shown
        webview_cache_dir = get_data_dir() / "webview_cache"
        webview_cache_dir.mkdir(parents=True, exist_ok=True)
        webview.start(
            debug=False,
            icon=str(ico_path) if ico_path.exists() else None,
            storage_path=str(webview_cache_dir),
        )
    except Exception as exc:
        print(f"PyWebView indisponible ({exc}), ouverture dans le navigateur...")
        webbrowser.open(launch_url)
        try:
            while not quitting["value"]:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    finally:
        tray.stop()
        server.should_exit = True
        _release_windows_mutex(mutex_handle)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        tb = traceback.format_exc()
        try:
            crash_log = get_data_dir() / "crash.log"
            crash_log.parent.mkdir(parents=True, exist_ok=True)
            with open(crash_log, "a", encoding="utf-8") as f:
                f.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n{tb}\n")
        except Exception:
            pass
        _show_dialog(
            f"Erreur lors du démarrage de WebAspi :\n\n{tb[-1200:]}",
            title=f"{APP_NAME} — Erreur",
            error=True,
        )
        raise
