"""Публичный HTTPS-доступ к локальному relay через Cloudflare Quick Tunnel.

Без VPS и без аккаунта Cloudflare: агент запускает ``cloudflared tunnel --url ...``
как дочерний процесс, получает случайный адрес ``https://<...>.trycloudflare.com``
и использует его для QR-привязки iPhone. Туннель — исходящее соединение с ПК,
поэтому входящие порты на роутере открывать не нужно, а телефон может быть в
любой сети. Если cloudflared недоступен, агент просто использует локальный адрес.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("exity.tunnel")

URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com", re.IGNORECASE)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class TunnelStatus:
    state: str = "disabled"  # disabled | starting | running | error | stopped
    url: str | None = None
    error: str | None = None
    pid: int | None = None


def cloudflared_binary_name() -> str:
    return "cloudflared.exe" if os.name == "nt" else "cloudflared"


def find_cloudflared(explicit: str | None = None, roots: list[Path] | None = None) -> str | None:
    """Найти cloudflared: явный путь → <root>/bin/cloudflared[.exe] → PATH → Program Files."""
    roots = roots or []
    if explicit and explicit.strip():
        raw = explicit.strip()
        path = Path(raw).expanduser()
        if path.is_file():
            return str(path.resolve())
        for root in roots:
            candidate = Path(root) / raw
            if candidate.is_file():
                return str(candidate.resolve())
        found = shutil.which(raw)
        if found:
            return found
    for root in roots:
        candidate = Path(root) / "bin" / cloudflared_binary_name()
        if candidate.is_file():
            return str(candidate.resolve())
    which = shutil.which("cloudflared")
    if which:
        return which
    if os.name == "nt":
        program_files = os.environ.get("ProgramFiles")
        if program_files:
            candidate = Path(program_files) / "cloudflared" / "cloudflared.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def build_cloudflared_command(binary: str, target_url: str) -> list[str]:
    """Команда Quick Tunnel.

    HTTP/2 принудительно (UDP/QUIC режется на части сетей), IPv4 — потому что
    при сломанном/медленном IPv6 cloudflared теряет соединение с краем Cloudflare.
    """
    return [
        binary,
        "tunnel",
        "--url",
        str(target_url),
        "--no-autoupdate",
        "--protocol",
        "http2",
        "--edge-ip-version",
        "4",
    ]


class CloudflaredTunnel:
    """Управляет процессом cloudflared и его публичным URL с автоперезапуском."""

    def __init__(
        self,
        target_url: str,
        *,
        binary: str | None = None,
        command: list[str] | None = None,
        log_path: Path | None = None,
        on_change: Callable[[TunnelStatus], Any] | None = None,
        startup_timeout: float = 45.0,
        restart_delays: tuple[float, ...] = (2.0, 5.0, 10.0, 20.0, 30.0),
    ) -> None:
        self.target_url = target_url.rstrip("/")
        self.binary = binary
        self._command = list(command) if command else None
        self.log_path = Path(log_path) if log_path else None
        self._on_change = on_change
        self._startup_timeout = float(startup_timeout)
        self._restart_delays = tuple(float(value) for value in restart_delays) or (2.0,)
        self._status = TunnelStatus(state="stopped")
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._ready = asyncio.Event()
        self._proc: asyncio.subprocess.Process | None = None

    @property
    def status(self) -> TunnelStatus:
        return TunnelStatus(**vars(self._status))

    @property
    def url(self) -> str | None:
        return self._status.url if self._status.state == "running" else None

    def _set_status(self, **changes: Any) -> None:
        for key, value in changes.items():
            setattr(self._status, key, value)
        status = self.status
        if status.state in ("running", "error", "stopped"):
            self._ready.set()
        if self._on_change is not None:
            try:
                result = self._on_change(status)
                if inspect.isawaitable(result):
                    try:
                        asyncio.create_task(result)  # type: ignore[arg-type]
                    except RuntimeError:
                        pass
            except Exception:
                logger.exception("Ошибка обработчика состояния туннеля")

    def _log(self, line: str) -> None:
        if self.log_path is None:
            return
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
        except OSError:
            pass

    def _command_line(self) -> list[str]:
        if self._command:
            return list(self._command)
        if not self.binary:
            raise RuntimeError("Не найден cloudflared.exe (ожидается bin\\cloudflared.exe)")
        return build_cloudflared_command(self.binary, self.target_url)

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._ready = asyncio.Event()
        self._set_status(state="starting", url=None, error=None, pid=None)
        self._task = asyncio.create_task(self._run_forever(), name="exity-tunnel")

    async def wait_ready(self, timeout: float | None = None) -> str | None:
        """Дождаться публичного URL (или вернуть None по таймауту/фатальной ошибке)."""
        if self._task is None:
            return None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (self._startup_timeout if timeout is None else float(timeout))
        while True:
            if self._status.state == "running" and self._status.url:
                return self._status.url
            if self._task.done():
                return None
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            self._ready.clear()
            try:
                await asyncio.wait_for(self._ready.wait(), timeout=min(remaining, 1.0))
            except asyncio.TimeoutError:
                continue

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
        except ProcessLookupError:
            return
        except Exception:
            logger.debug("terminate() завершился ошибкой", exc_info=True)
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
            return
        except asyncio.TimeoutError:
            pass
        try:
            proc.kill()
        except ProcessLookupError:
            return
        except Exception:
            logger.debug("kill() завершился ошибкой", exc_info=True)
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except (asyncio.TimeoutError, ProcessLookupError):
            pass

    async def _sleep_or_stop(self, seconds: float) -> bool:
        """Ждёт seconds; возвращает True, если пришла команда остановки."""
        if self._stop_event.is_set():
            return True
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=max(0.0, seconds))
            return True
        except asyncio.TimeoutError:
            return False

    def _delay(self, attempt: int) -> float:
        return self._restart_delays[min(attempt, len(self._restart_delays) - 1)]

    async def _run_forever(self) -> None:
        attempt = 0
        try:
            while not self._stop_event.is_set():
                try:
                    command = self._command_line()
                except Exception as exc:
                    self._set_status(state="error", url=None, error=str(exc), pid=None)
                    return
                try:
                    kwargs: dict[str, Any] = {}
                    if os.name == "nt":
                        kwargs["creationflags"] = _CREATE_NO_WINDOW
                    proc = await asyncio.create_subprocess_exec(
                        *command,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.STDOUT,
                        stdin=asyncio.subprocess.DEVNULL,
                        **kwargs,
                    )
                except Exception as exc:
                    self._set_status(
                        state="error", url=None, error=f"Не удалось запустить cloudflared: {exc}", pid=None
                    )
                    if await self._sleep_or_stop(self._delay(attempt)):
                        break
                    attempt += 1
                    continue

                self._proc = proc
                self._set_status(state="starting", url=None, error=None, pid=proc.pid)
                found = asyncio.Event()

                async def _read() -> None:
                    assert proc.stdout is not None
                    try:
                        while True:
                            raw = await proc.stdout.readline()
                            if not raw:
                                break
                            line = raw.decode("utf-8", "replace").rstrip()
                            self._log(line)
                            if self._status.url is None:
                                match = URL_RE.search(line)
                                if match:
                                    self._set_status(
                                        state="running", url=match.group(0), error=None, pid=proc.pid
                                    )
                                    found.set()
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.debug("Ошибка чтения вывода cloudflared", exc_info=True)

                reader = asyncio.create_task(_read(), name="exity-tunnel-reader")
                proc_wait = asyncio.create_task(proc.wait(), name="exity-tunnel-wait")
                found_wait = asyncio.create_task(found.wait(), name="exity-tunnel-found")
                try:
                    done, _ = await asyncio.wait(
                        {proc_wait, found_wait},
                        timeout=self._startup_timeout,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if not done:
                        self._set_status(
                            state="error",
                            url=None,
                            error="cloudflared не выдал публичный URL за отведённое время",
                            pid=proc.pid,
                        )
                        await self._terminate(proc)
                    elif proc_wait in done and not found.is_set():
                        code = proc_wait.result()
                        self._set_status(
                            state="error",
                            url=None,
                            error=f"cloudflared завершился с кодом {code} до получения URL",
                            pid=None,
                        )
                    else:
                        stop_wait = asyncio.create_task(self._stop_event.wait(), name="exity-tunnel-stop")
                        try:
                            await asyncio.wait({proc_wait, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
                        finally:
                            if not stop_wait.done():
                                stop_wait.cancel()
                            await asyncio.gather(stop_wait, return_exceptions=True)
                        if self._stop_event.is_set() and proc.returncode is None:
                            await self._terminate(proc)
                        elif proc.returncode is not None and not found.is_set():
                            pass
                        elif proc.returncode is not None:
                            self._set_status(
                                state="error", url=None, error="Туннель закрылся — переподключаюсь…", pid=None
                            )
                finally:
                    for task in (found_wait, proc_wait, reader):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(found_wait, proc_wait, reader, return_exceptions=True)
                    if proc.returncode is None:
                        await self._terminate(proc)
                    self._proc = None

                if self._stop_event.is_set():
                    break
                if found.is_set():
                    attempt = 0
                if await self._sleep_or_stop(self._delay(attempt)):
                    break
                attempt += 1
        except asyncio.CancelledError:
            proc = self._proc
            if proc is not None:
                await self._terminate(proc)
            raise
        finally:
            self._proc = None
            if self._stop_event.is_set():
                self._set_status(state="stopped", url=None, error=None, pid=None)

    async def stop(self) -> None:
        self._stop_event.set()
        proc = self._proc
        if proc is not None and proc.returncode is None:
            await self._terminate(proc)
        task = self._task
        self._task = None
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=8.0)
            except asyncio.TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            except Exception:
                pass
        self._set_status(state="stopped", url=None, error=None, pid=None)
