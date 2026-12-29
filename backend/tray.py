"""Windows System Tray integration using pystray."""
from __future__ import annotations

from typing import Callable

from PIL import Image, ImageDraw

from .config import APP_NAME, ASSETS_DIR


def _load_tray_image() -> Image.Image:
    for candidate in (ASSETS_DIR / "webaspi_tray.png", ASSETS_DIR / "webaspi.ico"):
        if candidate.exists():
            try:
                return Image.open(candidate).convert("RGBA")
            except Exception:
                pass
    # Minimal fallback icon
    img = Image.new("RGBA", (64, 64), (59, 130, 246, 255))
    d = ImageDraw.Draw(img)
    d.polygon([(24, 16), (40, 16), (40, 34), (48, 34), (32, 50), (16, 34), (24, 34)], fill=(255, 255, 255, 255))
    return img


class TrayController:
    def __init__(
        self,
        on_show: Callable[[], None],
        on_toggle_discreet: Callable[[], None],
        is_discreet: Callable[[], bool],
        on_open_folder: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._on_show = on_show
        self._on_toggle_discreet = on_toggle_discreet
        self._is_discreet = is_discreet
        self._on_open_folder = on_open_folder
        self._on_quit = on_quit
        self._static_image = _load_tray_image()
        self._icon = None

    def start(self) -> bool:
        try:
            import pystray

            menu = pystray.Menu(
                pystray.MenuItem("Ouvrir WebAspi", lambda icon, item: self._on_show(), default=True),
                pystray.MenuItem(
                    "Mode discret",
                    lambda icon, item: self._on_toggle_discreet(),
                    checked=lambda item: bool(self._is_discreet()),
                ),
                pystray.MenuItem("Ouvrir le dossier de sortie", lambda icon, item: self._on_open_folder()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quitter WebAspi", lambda icon, item: self._on_quit()),
            )
            self._icon = pystray.Icon(APP_NAME, self._static_image, APP_NAME, menu)
            self._icon.run_detached()
            return True
        except Exception:
            self._icon = None
            return False

    def set_icon_image(self, image: Image.Image) -> None:
        if self._icon is None:
            return
        try:
            self._icon.icon = image
        except Exception:
            pass

    def set_title(self, title: str) -> None:
        if self._icon is None:
            return
        try:
            self._icon.title = title
        except Exception:
            pass

    def reset_icon(self) -> None:
        self.set_icon_image(self._static_image)
        self.set_title(APP_NAME)

    def stop(self) -> None:
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
            self._icon = None
