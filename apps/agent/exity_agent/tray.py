"""Системный трей Windows (pystray). Опционально: без трея агент работает в фоне."""
from __future__ import annotations

import logging
import threading
import webbrowser
from typing import Any

logger = logging.getLogger("exity.tray")


def _make_icon_image() -> Any:
    from PIL import Image, ImageDraw

    size = 64
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([2, 2, size - 3, size - 3], radius=18, fill=(13, 15, 18, 255), outline=(200, 255, 61, 255), width=3)
    draw.line([(18, 18), (32, 32), (46, 18)], fill=(200, 255, 61, 255), width=5, joint="curve")
    draw.line([(18, 46), (32, 32), (46, 46)], fill=(243, 246, 247, 255), width=5, joint="curve")
    draw.ellipse([29, 29, 35, 35], fill=(200, 255, 61, 255))
    return image


class TrayController:
    """Иконка в трее: открыть панель, переключить доступ, выйти."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.icon: Any = None
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        try:
            import pystray
        except Exception as exc:  # noqa: BLE001 - pystray опционален
            logger.warning("Системный трей недоступен (pystray не установлен: %s). Агент работает без трея.", exc)
            return False
        try:
            image = _make_icon_image()
            app = self.app

            def on_open(icon: Any, item: Any) -> None:
                try:
                    webbrowser.open(app.panel_url)
                except Exception:
                    logger.exception("Не удалось открыть локальную панель в браузере")

            def on_toggle(icon: Any, item: Any) -> None:
                app.toggle_remote_from_tray()
                try:
                    icon.update_menu()
                except Exception:
                    pass

            def on_quit(icon: Any, item: Any) -> None:
                app.request_stop()

            def remote_text(item: Any) -> str:
                try:
                    enabled = bool(app.runtime.config.remote_enabled)
                except Exception:
                    enabled = False
                return "Удалённый доступ: включён" if enabled else "Удалённый доступ: выключен"

            def status_text(item: Any) -> str:
                try:
                    phones = int(getattr(app.runtime, "_phones_online", 0))
                    relay_ok = bool(app.runtime.relay.connected)
                except Exception:
                    phones, relay_ok = 0, False
                if not relay_ok:
                    return "Relay: нет связи"
                return f"Телефонов в сети: {phones}" if phones else "Телефон не подключён"

            menu = pystray.Menu(
                pystray.MenuItem("Открыть панель (привязка телефона по QR)", on_open, default=True),
                pystray.MenuItem(status_text, None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(remote_text, on_toggle),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Выход", on_quit),
            )
            self.icon = pystray.Icon("exity-remote-ai", image, "EXITY REMOTE AI", menu)
            self._thread = threading.Thread(target=self._run, name="exity-tray", daemon=True)
            self._thread.start()
            return True
        except Exception:
            logger.exception("Не удалось запустить системный трей")
            return False

    def _run(self) -> None:
        try:
            self.icon.run()
        except Exception:
            logger.exception("Трей завершился с ошибкой")

    def update(self) -> None:
        icon = self.icon
        if icon is not None:
            try:
                icon.update_menu()
            except Exception:
                pass

    def stop(self) -> None:
        icon = self.icon
        self.icon = None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

