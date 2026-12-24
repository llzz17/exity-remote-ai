"""Захват экрана (основной монитор) и поток JPEG-кадров для EXITY REMOTE AI.

Основной бэкенд — DXGI Desktop Duplication (``dxcam``) + OpenCV (``cv2``):
захват до 60 fps и кодирование JPEG за единицы миллисекунд. Если DXGI/OpenCV
недоступны (RDP, драйвер, отсутствие пакетов), используется резервный
``mss`` + Pillow. Потокобезопасность: каждый рабочий поток создаёт собственные
экземпляры захвата; ``capture_once`` использует отдельный ``mss.mss()``.
"""

from __future__ import annotations

import ctypes
import io
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import mss
from PIL import Image

MIN_WIDTH, MAX_WIDTH = 320, 1920
MIN_HEIGHT, MAX_HEIGHT = 240, 1200
MIN_QUALITY, MAX_QUALITY = 30, 85
MIN_FPS, MAX_FPS = 1.0, 30.0

DEFAULT_WIDTH, DEFAULT_HEIGHT = 960, 540
DEFAULT_QUALITY = 58
DEFAULT_FPS = 14.0
_DXGI_TARGET_FPS = 60

_ERROR_PAUSE_SEC = 0.2
_THREAD_NAME = "exity-capture"

try:  # Pillow >= 9.1
    _LANCZOS = Image.Resampling.LANCZOS
except AttributeError:  # pragma: no cover - старые версии Pillow
    _LANCZOS = Image.LANCZOS


def _enable_dpi_awareness() -> None:
    """Сделать так, чтобы GetSystemMetrics/GetCursorPos и mss работали в физических пикселях."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_enable_dpi_awareness()


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


@dataclass
class StreamSettings:
    """Параметры потока кадров (значения приводятся к допустимым диапазонам)."""

    max_width: int = DEFAULT_WIDTH
    max_height: int = DEFAULT_HEIGHT
    quality: int = DEFAULT_QUALITY
    max_fps: float = DEFAULT_FPS


def _clamp_number(value: object, low: float, high: float, default: float, *, integer: bool) -> int | float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        number = float(default)
    if number != number or number in (float("inf"), float("-inf")):
        number = float(default)
    if number < low:
        number = low
    elif number > high:
        number = high
    return int(round(number)) if integer else float(number)


def clamp_settings(settings: StreamSettings) -> StreamSettings:
    """Вернуть новые настройки, приведённые к допустимым диапазонам протокола."""
    return StreamSettings(
        max_width=int(_clamp_number(getattr(settings, "max_width", DEFAULT_WIDTH), MIN_WIDTH, MAX_WIDTH, DEFAULT_WIDTH, integer=True)),
        max_height=int(_clamp_number(getattr(settings, "max_height", DEFAULT_HEIGHT), MIN_HEIGHT, MAX_HEIGHT, DEFAULT_HEIGHT, integer=True)),
        quality=int(_clamp_number(getattr(settings, "quality", DEFAULT_QUALITY), MIN_QUALITY, MAX_QUALITY, DEFAULT_QUALITY, integer=True)),
        max_fps=float(_clamp_number(getattr(settings, "max_fps", DEFAULT_FPS), MIN_FPS, MAX_FPS, DEFAULT_FPS, integer=False)),
    )


def fit_size(width: int, height: int, max_width: int, max_height: int) -> tuple[int, int]:
    """Вписать (width, height) в (max_width, max_height) с сохранением пропорций, не увеличивая."""
    if width <= 0 or height <= 0:
        raise ValueError("Некорректный размер кадра")
    if width <= max_width and height <= max_height:
        return int(width), int(height)
    scale = min(max_width / float(width), max_height / float(height))
    new_width = min(max_width, max(1, int(round(width * scale))))
    new_height = min(max_height, max(1, int(round(height * scale))))
    return new_width, new_height


def encode_frame(raw: bytes, width: int, height: int, max_width: int, max_height: int, quality: int) -> tuple[bytes, int, int]:
    """BGRA-кадр mss → (JPEG-байты, ширина, высота)."""
    image = Image.frombytes("RGB", (width, height), raw, "raw", "BGRX")
    target_w, target_h = fit_size(width, height, max_width, max_height)
    if (target_w, target_h) != (width, height):
        image = image.resize((target_w, target_h), _LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=int(quality), optimize=False)
    return buffer.getvalue(), target_w, target_h


def _win32_primary_screen_size() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32
        width = int(user32.GetSystemMetrics(0))
        height = int(user32.GetSystemMetrics(1))
        if width > 0 and height > 0:
            return width, height
    except Exception:
        pass
    return None


def _primary_screen_size() -> tuple[int, int]:
    """Размер основного экрана в пикселях (Windows: GetSystemMetrics, иначе mss)."""
    metrics = _win32_primary_screen_size()
    if metrics is not None:
        return metrics
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        return int(monitor["width"]), int(monitor["height"])


def _get_cursor_px() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        point = _POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
            return int(point.x), int(point.y)
    except Exception:
        pass
    return None


def cursor_normalized(cursor_px: tuple[int, int] | None, screen_w: int, screen_h: int) -> tuple[float, float]:
    """Нормализовать пиксельную позицию курсора в 0..1 в пределах экрана."""
    if cursor_px is None or screen_w <= 0 or screen_h <= 0:
        return 0.0, 0.0
    x = min(1.0, max(0.0, float(cursor_px[0]) / float(screen_w)))
    y = min(1.0, max(0.0, float(cursor_px[1]) / float(screen_h)))
    return round(x, 4), round(y, 4)


class ScreenCapture:
    """Захват основного экрана: разовый снимок и фоновый поток JPEG-кадров."""

    def __init__(
        self,
        on_frame: Callable[[dict, bytes], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self._on_frame = on_frame
        self._on_error = on_error
        self._lock = threading.Lock()
        self._settings: StreamSettings = clamp_settings(StreamSettings())
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._seq = 0

    # ------------------------------------------------------------------ API
    def screen_size(self) -> tuple[int, int]:
        """Размер основного монитора в пикселях."""
        return _primary_screen_size()

    def capture_once(self, max_width: int = DEFAULT_WIDTH, max_height: int = DEFAULT_HEIGHT, quality: int = DEFAULT_QUALITY) -> tuple[bytes, int, int]:
        """Сделать один снимок основного экрана: (JPEG, ширина, высота)."""
        width = int(_clamp_number(max_width, MIN_WIDTH, MAX_WIDTH, DEFAULT_WIDTH, integer=True))
        height = int(_clamp_number(max_height, MIN_HEIGHT, MAX_HEIGHT, DEFAULT_HEIGHT, integer=True))
        q = int(_clamp_number(quality, MIN_QUALITY, MAX_QUALITY, DEFAULT_QUALITY, integer=True))
        with mss.mss() as sct:
            monitor = sct.monitors[1]
            shot = sct.grab(monitor)
            return encode_frame(shot.raw, shot.width, shot.height, width, height, q)

    def start(self, settings: StreamSettings) -> None:
        """Запустить поток (идемпотентно). Если поток уже работает — только обновить настройки."""
        clamped = clamp_settings(settings)
        with self._lock:
            self._settings = clamped
            if self._thread is not None and self._thread.is_alive():
                return
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._seq = 0
            thread = threading.Thread(target=self._run, name=_THREAD_NAME, args=(stop_event,), daemon=True)
            self._thread = thread
        thread.start()

    def update_settings(self, settings: StreamSettings) -> None:
        """Применить новые настройки на следующей итерации рабочего потока."""
        clamped = clamp_settings(settings)
        with self._lock:
            self._settings = clamped

    def set_quality(self, quality: int) -> None:
        """Изменить только качество JPEG (30..85)."""
        with self._lock:
            current = self._settings
            self._settings = StreamSettings(
                max_width=current.max_width,
                max_height=current.max_height,
                quality=int(_clamp_number(quality, MIN_QUALITY, MAX_QUALITY, current.quality, integer=True)),
                max_fps=current.max_fps,
            )

    def stop(self, timeout: float = 3.0) -> None:
        """Остановить поток и дождаться завершения рабочего потока."""
        with self._lock:
            thread = self._thread
            self._stop_event.set()
        if thread is not None and thread is not threading.current_thread():
            try:
                thread.join(max(0.0, float(timeout)))
            except (TypeError, ValueError):
                thread.join(3.0)
        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    # -------------------------------------------------------------- internal
    def _snapshot(self) -> StreamSettings:
        with self._lock:
            current = self._settings
        return StreamSettings(current.max_width, current.max_height, current.quality, current.max_fps)

    def _report_error(self, message: str) -> None:
        callback = self._on_error
        if callback is None:
            return
        try:
            callback(message)
        except Exception:
            pass

    def _run(self, stop_event: threading.Event) -> None:
        """Сначала пробуем быстрый DXGI+OpenCV, при недоступности — mss+Pillow."""
        timer_period_set = False
        if sys.platform == "win32":
            try:
                # Точность ожидания 1 мс вместо системных ~15.6 мс — иначе 30 FPS
                # превращаются в ~21 FPS из-за округления Event.wait вверх.
                ctypes.windll.winmm.timeBeginPeriod(1)
                timer_period_set = True
            except Exception:
                pass
        try:
            try:
                if self._run_dxgi(stop_event):
                    return
            except Exception as exc:  # DXGI недоступен (RDP, драйвер, нет OpenCV) — мягкий откат
                self._report_error(f"DXGI-захват недоступен, перехожу на mss: {exc}")
            self._run_mss(stop_event)
        finally:
            if timer_period_set:
                try:
                    ctypes.windll.winmm.timeEndPeriod(1)
                except Exception:
                    pass

    def _run_dxgi(self, stop_event: threading.Event) -> bool:
        """Захват через DXGI Desktop Duplication + OpenCV: 60 fps захвата, ~5 мс на кадр.

        Возвращает False, если бэкенд недоступен (тогда вызывающий перейдёт на mss).
        """
        if sys.platform != "win32":
            return False
        try:
            import cv2
            import dxcam
        except Exception:
            return False
        camera = None
        try:
            camera = dxcam.create(output_idx=0, output_color="BGR")
            if camera is None:
                return False
            # video_mode=True: dxcam непрерывно отдаёт свежие кадры; get_latest_frame()
            # возвращает последний кадр за ~1 мс (в non-video режиме вызов заметно медленнее).
            camera.start(target_fps=_DXGI_TARGET_FPS, video_mode=True)
        except Exception:
            try:
                if camera is not None:
                    camera.stop()
            except Exception:
                pass
            return False

        frame_times: deque[float] = deque(maxlen=32)
        last_frame = None
        screen_w = 0
        screen_h = 0
        try:
            first_deadline = time.perf_counter() + 1.5
            while not stop_event.is_set() and last_frame is None and time.perf_counter() < first_deadline:
                last_frame = camera.get_latest_frame()
                if last_frame is None:
                    stop_event.wait(0.004)
            if last_frame is None:
                return False

            while not stop_event.is_set():
                loop_start = time.perf_counter()
                settings = self._snapshot()
                try:
                    raw = camera.get_latest_frame()
                    if raw is not None:
                        last_frame = raw
                    raw = last_frame
                    if screen_w <= 0 or screen_h <= 0:
                        screen_h, screen_w = int(raw.shape[0]), int(raw.shape[1])
                    target_w, target_h = fit_size(screen_w, screen_h, settings.max_width, settings.max_height)
                    if (target_w, target_h) != (screen_w, screen_h):
                        small = cv2.resize(raw, (target_w, target_h), interpolation=cv2.INTER_AREA)
                    else:
                        small = raw
                    ok, encoded = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), int(settings.quality)])
                    if not ok:
                        raise RuntimeError("cv2.imencode вернул ошибку")
                    jpeg = encoded.tobytes()
                    width, height = target_w, target_h
                    now = time.perf_counter()
                    frame_times.append(now)
                    achieved = 0.0
                    if len(frame_times) >= 2:
                        span = frame_times[-1] - frame_times[0]
                        if span > 0:
                            achieved = (len(frame_times) - 1) / span
                    cursor_x, cursor_y = cursor_normalized(_get_cursor_px(), screen_w, screen_h)
                    self._seq += 1
                    header = {
                        "t": "frame",
                        "seq": int(self._seq),
                        "ts": int(time.time() * 1000),
                        "w": int(width),
                        "h": int(height),
                        "q": int(settings.quality),
                        "fps": round(float(achieved), 2),
                        "cursor": {"x": cursor_x, "y": cursor_y, "visible": True},
                        "screen": {"width": int(screen_w), "height": int(screen_h)},
                    }
                    callback = self._on_frame
                    if callback is not None:
                        callback(header, jpeg)
                except Exception as exc:  # ошибка кадра/колбэка — не роняем поток
                    self._report_error(f"Ошибка захвата экрана: {exc}")
                    stop_event.wait(_ERROR_PAUSE_SEC)
                    continue

                interval = 1.0 / settings.max_fps
                remaining = interval - (time.perf_counter() - loop_start)
                if remaining > 0:
                    stop_event.wait(remaining)
            return True
        finally:
            try:
                camera.stop()
            except Exception:
                pass
            del camera

    def _run_mss(self, stop_event: threading.Event) -> None:
        """Резервный захват через mss + Pillow (медленнее, но работает без DXGI/OpenCV)."""
        try:
            with mss.mss() as sct:
                monitor = sct.monitors[1]
                metrics = _win32_primary_screen_size()
                if metrics is not None:
                    screen_w, screen_h = metrics
                else:
                    screen_w, screen_h = int(monitor["width"]), int(monitor["height"])
                frame_times: deque[float] = deque(maxlen=16)

                while not stop_event.is_set():
                    loop_start = time.perf_counter()
                    settings = self._snapshot()
                    try:
                        shot = sct.grab(monitor)
                        jpeg, width, height = encode_frame(
                            shot.raw, shot.width, shot.height,
                            settings.max_width, settings.max_height, settings.quality,
                        )
                        now = time.perf_counter()
                        frame_times.append(now)
                        achieved = 0.0
                        if len(frame_times) >= 2:
                            span = frame_times[-1] - frame_times[0]
                            if span > 0:
                                achieved = (len(frame_times) - 1) / span
                        cursor_x, cursor_y = cursor_normalized(_get_cursor_px(), screen_w, screen_h)
                        self._seq += 1
                        header = {
                            "t": "frame",
                            "seq": int(self._seq),
                            "ts": int(time.time() * 1000),
                            "w": int(width),
                            "h": int(height),
                            "q": int(settings.quality),
                            "fps": round(float(achieved), 2),
                            "cursor": {"x": cursor_x, "y": cursor_y, "visible": True},
                            "screen": {"width": int(screen_w), "height": int(screen_h)},
                        }
                        callback = self._on_frame
                        if callback is not None:
                            callback(header, jpeg)
                    except Exception as exc:  # ошибка захвата или колбэка — не роняем поток
                        self._report_error(f"Ошибка захвата экрана: {exc}")
                        stop_event.wait(_ERROR_PAUSE_SEC)
                        continue

                    interval = 1.0 / settings.max_fps
                    remaining = interval - (time.perf_counter() - loop_start)
                    if remaining > 0:
                        stop_event.wait(remaining)
        except Exception as exc:  # mss не создался и т.п.
            self._report_error(f"Поток захвата экрана остановлен: {exc}")
