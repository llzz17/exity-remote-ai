"""Тесты захвата экрана: разовый снимок, воркер потока, настройки (реальный экран Windows)."""

from __future__ import annotations

import io
import sys
import threading
import time
from typing import Callable

import pytest
from PIL import Image

from exity_agent.capture import (
    MAX_FPS,
    MAX_HEIGHT,
    MAX_QUALITY,
    MAX_WIDTH,
    MIN_FPS,
    MIN_HEIGHT,
    MIN_QUALITY,
    MIN_WIDTH,
    ScreenCapture,
    StreamSettings,
    clamp_settings,
    cursor_normalized,
    fit_size,
)

HEADER_KEYS = {"t", "seq", "ts", "w", "h", "q", "fps", "cursor", "screen"}


def wait_until(predicate: Callable[[], bool], timeout: float = 4.0, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def decode_jpeg(data: bytes) -> tuple[int, int, str]:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image.width, image.height, str(image.format)


# ---------------------------------------------------------------------------
# Чистые функции
# ---------------------------------------------------------------------------
def test_clamp_settings_bounds() -> None:
    clamped = clamp_settings(StreamSettings(max_width=10, max_height=10, quality=1, max_fps=999))
    assert (clamped.max_width, clamped.max_height, clamped.quality, clamped.max_fps) == (MIN_WIDTH, MIN_HEIGHT, MIN_QUALITY, MAX_FPS)
    clamped = clamp_settings(StreamSettings(max_width=99999, max_height=99999, quality=500, max_fps=0))
    assert (clamped.max_width, clamped.max_height, clamped.quality, clamped.max_fps) == (MAX_WIDTH, MAX_HEIGHT, MAX_QUALITY, MIN_FPS)
    valid = StreamSettings(max_width=1280, max_height=720, quality=70, max_fps=12.5)
    assert clamp_settings(valid) == valid
    defaults = clamp_settings(StreamSettings())
    assert (defaults.max_width, defaults.max_height, defaults.quality, defaults.max_fps) == (960, 540, 58, 14.0)


def test_clamp_settings_handles_garbage() -> None:
    weird = StreamSettings(
        max_width=float("nan"),  # type: ignore[arg-type]
        max_height="abc",  # type: ignore[arg-type]
        quality=None,  # type: ignore[arg-type]
        max_fps=float("inf"),
    )
    clamped = clamp_settings(weird)
    assert (clamped.max_width, clamped.max_height, clamped.quality, clamped.max_fps) == (960, 540, 58, 14.0)


def test_stream_limits_allow_60_fps_and_high_quality() -> None:
    assert MAX_FPS == 60.0 and MIN_FPS == 1.0
    assert (MIN_QUALITY, MAX_QUALITY) == (30, 85)
    # запрос нового мобильного клиента проходит как есть
    accepted = clamp_settings(StreamSettings(max_width=1600, max_height=1000, quality=78, max_fps=60))
    assert accepted == StreamSettings(1600, 1000, 78, 60.0)
    # верхние границы: 60 fps и качество 85
    clamped = clamp_settings(StreamSettings(max_width=1600, max_height=1000, quality=120, max_fps=100))
    assert (clamped.max_width, clamped.max_height, clamped.quality, clamped.max_fps) == (1600, 1000, 85, 60.0)
    # старый клиент с 30 fps не поднимается до 60 — сохраняет свой лимит
    assert clamp_settings(StreamSettings(max_fps=30)).max_fps == 30.0
    # минимум 1 fps
    assert clamp_settings(StreamSettings(max_fps=0)).max_fps == 1.0


@pytest.mark.parametrize(
    ("width", "height", "max_w", "max_h", "expected"),
    [
        (1920, 1080, 960, 540, (960, 540)),
        (1920, 1080, 640, 360, (640, 360)),
        (1920, 1080, 1000, 1000, (1000, 562)),  # 562.5 → round-half-even → 562
        (1366, 768, 960, 540, (960, 540)),
        (500, 200, 960, 540, (500, 200)),
        (1000, 100, 960, 540, (960, 96)),
        (800, 1000, 960, 540, (432, 540)),
        (2560, 1440, 1920, 1200, (1920, 1080)),
        (1920, 1080, 320, 240, (320, 180)),
    ],
)
def test_fit_size(width: int, height: int, max_w: int, max_h: int, expected: tuple[int, int]) -> None:
    result = fit_size(width, height, max_w, max_h)
    assert result == expected
    assert result[0] <= max_w and result[1] <= max_h


def test_fit_size_no_upscale() -> None:
    assert fit_size(320, 200, 960, 540) == (320, 200)
    assert fit_size(960, 540, 960, 540) == (960, 540)


def test_cursor_normalized() -> None:
    assert cursor_normalized((960, 270), 1920, 1080) == (0.5, 0.25)
    assert cursor_normalized((0, 0), 1920, 1080) == (0.0, 0.0)
    assert cursor_normalized((5000, -50), 1920, 1080) == (1.0, 0.0)
    assert cursor_normalized(None, 1920, 1080) == (0.0, 0.0)
    assert cursor_normalized((10, 10), 0, 0) == (0.0, 0.0)


# ---------------------------------------------------------------------------
# capture_once (реальный экран)
# ---------------------------------------------------------------------------
def test_screen_size_positive() -> None:
    width, height = ScreenCapture().screen_size()
    assert width >= 640 and height >= 480


def test_capture_once_returns_valid_jpeg() -> None:
    capture = ScreenCapture()
    screen_w, screen_h = capture.screen_size()
    jpeg, width, height = capture.capture_once(960, 540, 58)
    assert isinstance(jpeg, bytes)
    assert jpeg[:2] == b"\xff\xd8"
    assert jpeg[-2:] == b"\xff\xd9"
    assert len(jpeg) > 500
    image_w, image_h, image_format = decode_jpeg(jpeg)
    assert image_format == "JPEG"
    assert (image_w, image_h) == (width, height)
    assert 0 < width <= 960 and 0 < height <= 540
    assert abs(width / height - screen_w / screen_h) < 0.02
    if screen_w > 960 or screen_h > 540:
        assert width == 960 or height == 540


def test_capture_once_small_bounds() -> None:
    jpeg, width, height = ScreenCapture().capture_once(320, 240, 30)
    assert 0 < width <= 320 and 0 < height <= 240
    assert width == 320 or height == 240
    image_w, image_h, image_format = decode_jpeg(jpeg)
    assert image_format == "JPEG"
    assert (image_w, image_h) == (width, height)


def test_capture_once_clamps_arguments() -> None:
    capture = ScreenCapture()
    jpeg, width, height = capture.capture_once(max_width=5, max_height=5, quality=1)
    assert jpeg[:2] == b"\xff\xd8"
    assert 0 < width <= MIN_WIDTH and 0 < height <= MIN_HEIGHT
    screen_w, screen_h = capture.screen_size()
    jpeg, width, height = capture.capture_once(max_width=100000, max_height=100000, quality=1000)
    assert width <= MAX_WIDTH and height <= MAX_HEIGHT
    expected_w, expected_h = fit_size(screen_w, screen_h, MAX_WIDTH, MAX_HEIGHT)
    assert (width, height) == (expected_w, expected_h)


# ---------------------------------------------------------------------------
# Поток
# ---------------------------------------------------------------------------
def test_worker_stream_frames_and_stop() -> None:
    frames: list[tuple[dict, bytes]] = []
    errors: list[str] = []
    capture = ScreenCapture(on_frame=lambda header, jpeg: frames.append((header, jpeg)), on_error=errors.append)
    started_ms = int(time.time() * 1000)
    try:
        capture.start(StreamSettings(max_width=640, max_height=360, quality=45, max_fps=10))
        assert wait_until(lambda: len(frames) >= 3, 5.0), f"кадры не пришли за 5 с; ошибки: {errors}"
        assert capture.is_running
    finally:
        capture.stop(3.0)
    assert capture.is_running is False
    assert errors == []

    captured = len(frames)
    time.sleep(0.25)
    assert len(frames) == captured, "после stop() новые кадры не должны приходить"

    now_ms = int(time.time() * 1000)
    for header, jpeg in frames[:3]:
        assert set(header.keys()) == HEADER_KEYS
        assert header["t"] == "frame"
        assert isinstance(header["seq"], int) and not isinstance(header["seq"], bool)
        assert isinstance(header["ts"], int) and started_ms - 5000 <= header["ts"] <= now_ms + 5000
        assert isinstance(header["w"], int) and isinstance(header["h"], int)
        assert 0 < header["w"] <= 640 and 0 < header["h"] <= 360
        assert header["q"] == 45
        assert isinstance(header["fps"], float)
        assert 0.0 <= header["fps"] <= 25.0
        cursor = header["cursor"]
        assert set(cursor.keys()) == {"x", "y", "visible"}
        assert 0.0 <= cursor["x"] <= 1.0 and 0.0 <= cursor["y"] <= 1.0
        assert cursor["visible"] is True
        screen = header["screen"]
        assert screen["width"] > 0 and screen["height"] > 0
        assert jpeg[:2] == b"\xff\xd8"
        image_w, image_h, image_format = decode_jpeg(jpeg)
        assert image_format == "JPEG"
        assert (image_w, image_h) == (header["w"], header["h"])
        # заголовок сериализуется в JSON как есть
        import json
        json.dumps(header)

    seqs = [header["seq"] for header, _ in frames[:3]]
    assert seqs == sorted(seqs) and len(set(seqs)) == 3


def test_worker_applies_clamps_from_settings() -> None:
    frames: list[dict] = []
    errors: list[str] = []
    capture = ScreenCapture(on_frame=lambda header, jpeg: frames.append(header), on_error=errors.append)
    try:
        capture.start(StreamSettings(max_width=10, max_height=10, quality=1, max_fps=500))
        assert wait_until(lambda: len(frames) >= 1, 5.0), f"ошибки: {errors}"
    finally:
        capture.stop()
    assert errors == []
    header = frames[0]
    assert header["w"] <= MIN_WIDTH and header["h"] <= MIN_HEIGHT
    assert header["q"] == MIN_QUALITY
    assert header["fps"] <= MAX_FPS + 0.5


def test_start_twice_does_not_spawn_second_worker() -> None:
    frames: list[dict] = []
    capture = ScreenCapture(on_frame=lambda header, jpeg: frames.append(header))
    before = sum(1 for thread in threading.enumerate() if thread.name == "exity-capture")
    try:
        capture.start(StreamSettings(max_width=800, max_height=450, quality=60, max_fps=15))
        assert wait_until(lambda: len(frames) >= 1, 5.0)
        first_thread = capture._thread
        capture.start(StreamSettings(max_width=480, max_height=270, quality=60, max_fps=15))
        assert capture._thread is first_thread
        count = sum(1 for thread in threading.enumerate() if thread.name == "exity-capture")
        assert count == before + 1
        assert wait_until(lambda: any(h["w"] <= 480 and h["h"] <= 270 for h in frames), 4.0)
        count = sum(1 for thread in threading.enumerate() if thread.name == "exity-capture")
        assert count == before + 1
    finally:
        capture.stop()
    assert capture.is_running is False


def test_update_settings_and_set_quality_apply() -> None:
    frames: list[dict] = []
    capture = ScreenCapture(on_frame=lambda header, jpeg: frames.append(header))
    try:
        capture.start(StreamSettings(max_width=800, max_height=450, quality=60, max_fps=15))
        assert wait_until(lambda: len(frames) >= 1, 5.0)
        capture.update_settings(StreamSettings(max_width=320, max_height=240, quality=35, max_fps=20))
        assert wait_until(lambda: any(h["w"] <= 320 and h["h"] <= 240 and h["q"] == 35 for h in frames), 4.0)
        capture.set_quality(80)
        assert wait_until(lambda: any(h["q"] == 80 and h["w"] <= 320 for h in frames), 4.0)
        capture.set_quality(500)  # зажимается до 85
        assert wait_until(lambda: any(h["q"] == 85 and h["w"] <= 320 for h in frames), 4.0)
        capture.set_quality(1)  # зажимается до 30
        assert wait_until(lambda: any(h["q"] == 30 for h in frames), 4.0)
    finally:
        capture.stop()


def test_callback_errors_do_not_kill_worker() -> None:
    attempts: list[int] = []
    errors: list[str] = []

    def on_frame(header: dict, jpeg: bytes) -> None:
        attempts.append(header["seq"])
        if len(attempts) < 3:
            raise RuntimeError("boom-callback")

    capture = ScreenCapture(on_frame=on_frame, on_error=errors.append)
    try:
        capture.start(StreamSettings(max_width=480, max_height=270, max_fps=20))
        assert wait_until(lambda: len(attempts) >= 4, 6.0), f"попытки: {len(attempts)}, ошибки: {errors}"
        assert capture.is_running
    finally:
        capture.stop()
    assert len(errors) >= 2
    assert any("boom-callback" in message for message in errors)


def test_error_callback_exception_is_swallowed() -> None:
    attempts: list[int] = []

    def on_frame(header: dict, jpeg: bytes) -> None:
        attempts.append(header["seq"])
        raise RuntimeError("boom")

    def on_error(message: str) -> None:
        raise RuntimeError("error-callback-boom")

    capture = ScreenCapture(on_frame=on_frame, on_error=on_error)
    try:
        capture.start(StreamSettings(max_width=480, max_height=270, max_fps=20))
        assert wait_until(lambda: len(attempts) >= 2, 6.0), "воркер должен продолжать работать, даже если on_error бросает"
        assert capture.is_running
    finally:
        capture.stop()


def test_stop_without_start_is_safe() -> None:
    capture = ScreenCapture()
    capture.stop()
    capture.stop(0)
    assert capture.is_running is False
    capture.update_settings(StreamSettings(max_width=640, max_height=360, quality=50, max_fps=10))
    capture.set_quality(70)
    assert capture.is_running is False


# ---------------------------------------------------------------------------
# Жизненный цикл DXGI-воркера и реальная частота (десктоп Windows)
# ---------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="реальный захват экрана только на Windows")
def test_worker_restart_cycle_returns_frames() -> None:
    """start → кадры → stop → start → кадры (как при переключении вкладок)."""
    frames: list[dict] = []
    errors: list[str] = []
    capture = ScreenCapture(on_frame=lambda header, jpeg: frames.append(header), on_error=errors.append)
    cycle_seqs: list[list[int]] = []
    try:
        for cycle in range(2):
            before = len(frames)
            capture.start(StreamSettings(max_width=640, max_height=360, quality=55, max_fps=60))
            assert wait_until(lambda: len(frames) >= before + 8, 6.0), (
                f"цикл {cycle}: кадры не пошли после start(); ошибки: {errors}"
            )
            assert capture.is_running
            capture.stop(3.0)
            assert capture.is_running is False
            stopped_at = len(frames)
            cycle_seqs.append([header["seq"] for header in frames[before:stopped_at]])
            time.sleep(0.2)
            assert len(frames) <= stopped_at + 1, "после stop() новые кадры не должны приходить"
    finally:
        capture.stop(3.0)
    assert errors == [], f"ошибки захвата: {errors}"
    for seqs in cycle_seqs:
        assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    # каждый перезапуск начинал нумерацию заново (seq=1) — поток реально пересоздан
    assert all(seqs and seqs[0] == 1 for seqs in cycle_seqs)


@pytest.mark.skipif(sys.platform != "win32", reason="реальный захват экрана только на Windows")
def test_worker_reaches_high_fps_at_60_target() -> None:
    """При цели 60 fps захват реально держит высокую частоту (не 30 и не 5)."""
    target_rate = 40.0
    best = 0.0
    for _attempt in range(3):
        stamps: list[float] = []
        errors: list[str] = []
        capture = ScreenCapture(on_frame=lambda header, jpeg: stamps.append(time.perf_counter()), on_error=errors.append)
        capture.start(StreamSettings(max_width=936, max_height=526, quality=58, max_fps=60))
        try:
            assert wait_until(lambda: len(stamps) >= 10, 6.0), f"кадры не пошли; ошибки: {errors}"
            time.sleep(1.2)
        finally:
            capture.stop(3.0)
        window = stamps[10:]  # отбрасываем прогрев
        if len(window) >= 20:
            span = window[-1] - window[0]
            if span > 0:
                best = max(best, (len(window) - 1) / span)
        if best >= target_rate:
            break
    assert best >= target_rate, f"реальная частота захвата {best:.1f} fps при цели 60 (ждём >= {target_rate})"


@pytest.mark.skipif(sys.platform != "win32", reason="реальный захват экрана только на Windows")
def test_stop_during_streaming_is_prompt() -> None:
    frames: list[dict] = []
    capture = ScreenCapture(on_frame=lambda header, jpeg: frames.append(header))
    capture.start(StreamSettings(max_width=1280, max_height=720, quality=70, max_fps=60))
    try:
        assert wait_until(lambda: len(frames) >= 5, 6.0)
        started = time.perf_counter()
        capture.stop(3.0)
        elapsed = time.perf_counter() - started
    finally:
        capture.stop(3.0)
    assert capture.is_running is False
    # 3.0 с — таймаут join в stop(); если поток завис, elapsed будет ~3 с.
    assert elapsed < 2.5, f"stop() занял {elapsed:.2f} с"
