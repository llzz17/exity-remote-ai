"""Точка входа Windows-агента EXITY REMOTE AI."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

logger = logging.getLogger("exity.main")


def _configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except Exception:
            pass


def setup_logging(data_dir: Path, *, console: bool = True) -> None:
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = RotatingFileHandler(log_dir / "agent.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(fmt)
    file_handler.setLevel(logging.INFO)
    root.addHandler(file_handler)
    if console and sys.stderr is not None and not getattr(sys, "frozen", False):
        stream_handler = logging.StreamHandler(stream=sys.stderr)
        stream_handler.setFormatter(fmt)
        stream_handler.setLevel(logging.INFO)
        root.addHandler(stream_handler)
    logging.getLogger("websockets").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("PIL").setLevel(logging.WARNING)
    logging.getLogger("pystray").setLevel(logging.WARNING)


class AgentApp:
    """Жизненный цикл агента: конфиг, runtime, локальная панель, трей."""

    def __init__(self, *, config: Any | None = None, runtime: Any | None = None, panel: Any | None = None, no_tray: bool = False) -> None:
        from .config import load_config
        from .local_ui import LocalPanelServer
        from .runtime import AgentRuntime

        self.config = config or load_config()
        self.runtime = runtime or AgentRuntime(self.config)
        self.panel = panel or LocalPanelServer(self.runtime, port=self.config.local_ui_port)
        self.no_tray = no_tray
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self.panel_url: str = ""
        self.tray: Any | None = None
        self._tray_ready = threading.Event()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        self.loop = loop
        self._stop_event = asyncio.Event()
        await self.runtime.start()
        self.panel_url = self.panel.start()
        print_banner(self.panel_url, self.config)
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                loop.add_signal_handler(sig, self._request_stop_soon)
            except (NotImplementedError, RuntimeError, ValueError):
                pass
        if not self.no_tray and not os.environ.get("EXITY_NO_TRAY"):
            self._start_tray()
        try:
            await self._stop_event.wait()
        finally:
            self._stop_tray()
            self.panel.stop()
            await self.runtime.stop()
            logger.info("Агент остановлен")

    def _start_tray(self) -> None:
        from .tray import TrayController

        tray = TrayController(self)
        self.tray = tray
        try:
            tray.start()
        except Exception:
            logger.exception("Не удалось запустить трей")

    def _stop_tray(self) -> None:
        tray = self.tray
        self.tray = None
        if tray is not None:
            tray.stop()

    def _request_stop_soon(self) -> None:
        loop = self.loop
        event = self._stop_event
        if loop is not None and event is not None and loop.is_running():
            loop.call_soon_threadsafe(event.set)

    def request_stop(self) -> None:
        """Потокобезопасный запрос остановки (из трея или обработчика сигнала)."""
        self._request_stop_soon()

    def toggle_remote_from_tray(self) -> None:
        loop = self.loop
        if loop is None or not loop.is_running():
            return

        async def _toggle() -> None:
            target = not self.config.remote_enabled
            try:
                await self.runtime.set_remote_enabled(target, source="tray")
                logger.info("Удалённый доступ %s (трей)", "включён" if target else "выключен")
            except Exception:
                logger.exception("Не удалось переключить удалённый доступ")
            finally:
                tray = self.tray
                if tray is not None:
                    tray.update()

        asyncio.run_coroutine_threadsafe(_toggle(), loop)


def print_banner(panel_url: str, config: Any) -> None:
    relay_url = getattr(config, "relay_url", "")
    public_url = getattr(config, "public_relay_url", "")
    lines = [
        "",
        "╭──────────────────────────────────────────────────────────────╮",
        "│  EXITY REMOTE AI — Windows Agent                             │",
        "╰──────────────────────────────────────────────────────────────╯",
        f"  Локальная панель:  {panel_url}",
        f"  Relay (агент):     {relay_url}",
        f"  Relay (телефон):   {public_url}",
        f"  Данные агента:     {getattr(config, 'data_dir', '')}",
        "  Привязка телефона: откройте панель → «Подготовить привязку телефона по QR-коду»",
        "",
    ]
    try:
        print("\n".join(lines), flush=True)
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    _configure_console_encoding()
    parser = argparse.ArgumentParser(prog="exity-agent", description="EXITY REMOTE AI — Windows Agent")
    parser.add_argument("--no-tray", action="store_true", help="запустить без системного трея")
    parser.add_argument("--version", action="store_true", help="показать версию и выйти")
    args = parser.parse_args(argv)
    if args.version:
        from . import __version__
        print(f"EXITY Remote AI Agent {__version__}")
        return 0

    from .config import ConfigError, load_config

    try:
        config = load_config()
    except ConfigError as exc:
        print(f"Ошибка конфигурации агента: {exc}", file=sys.stderr)
        return 2
    # pythonw (автозапуск) не имеет stdout/stderr — файловый лог остаётся, консольный не создаём.
    setup_logging(
        config.data_dir,
        console=bool(sys.stderr is not None and sys.stdout is not None and not getattr(sys, "frozen", False)),
    )
    logger.info("Запуск EXITY Remote AI Agent; data_dir=%s", config.data_dir)
    app = AgentApp(config=config, no_tray=args.no_tray)
    try:
        asyncio.run(app.run())
        return 0
    except KeyboardInterrupt:
        logger.info("Остановка по Ctrl+C")
        return 0
    except Exception as exc:  # noqa: BLE001
        logger.exception("Агент аварийно завершился")
        try:
            print(f"Агент аварийно завершился: {exc}. Подробности: {config.data_dir / 'logs' / 'agent.log'}", file=sys.stderr)
        except Exception:
            pass
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
