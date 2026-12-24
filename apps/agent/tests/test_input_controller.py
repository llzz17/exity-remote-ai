"""Тесты InputController без реальных кликов/нажатий.

Все проверки идут через инжектируемый отправитель (fake sender) либо через
чистые функции. Реальное перемещение курсора выполняется только в одном тесте
и с восстановлением исходной позиции.
"""

from __future__ import annotations

import ctypes
import math
import sys

import pytest

import exity_agent.input_controller as ic
from exity_agent.input_controller import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYBDINPUT,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    MOUSEINPUT,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MIDDLEDOWN,
    MOUSEEVENTF_MIDDLEUP,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_WHEEL,
    InputController,
    clamp,
    normalized_to_pixel,
    resolve_combo,
    take_notches,
    to_finite_float,
)

IS_64BIT = ctypes.sizeof(ctypes.c_void_p) == 8
IS_WINDOWS = sys.platform == "win32"


class FakeSender:
    """Копит отправленные пачки INPUT вместо реального SendInput."""

    def __init__(self) -> None:
        self.calls: list[list[INPUT]] = []

    def __call__(self, inputs: list[INPUT]) -> int:
        self.calls.append(list(inputs))
        return len(inputs)

    @property
    def events(self) -> list[INPUT]:
        return [item for call in self.calls for item in call]


def _keys(events: list[INPUT]) -> list[tuple[int, int, int]]:
    """(wVk, wScan, dwFlags) для клавиатурных событий."""
    result = []
    for event in events:
        assert event.type == INPUT_KEYBOARD
        result.append((int(event.ki.wVk), int(event.ki.wScan), int(event.ki.dwFlags)))
    return result


def _mouse(events: list[INPUT]) -> list[tuple[int, int, int]]:
    """(dwFlags, signed mouseData, dx/dy) — только мышиные события."""
    result = []
    for event in events:
        assert event.type == INPUT_MOUSE
        data = ctypes.c_int32(event.mi.mouseData & 0xFFFFFFFF).value
        result.append((int(event.mi.dwFlags), int(data), int(event.mi.dx) + int(event.mi.dy)))
    return result


# ---------------------------------------------------------------------------
# Структуры Win32
# ---------------------------------------------------------------------------
def test_struct_sizes() -> None:
    if IS_64BIT:
        assert ctypes.sizeof(MOUSEINPUT) == 32
        assert ctypes.sizeof(KEYBDINPUT) == 24
        assert ctypes.sizeof(ic.HARDWAREINPUT) == 8
        assert ctypes.sizeof(INPUT) == 40
    else:
        assert ctypes.sizeof(INPUT) == 28


def test_union_alignment_and_fields() -> None:
    event = ic._key_input(0x41)
    assert event.type == INPUT_KEYBOARD
    # объединение начинается со смещения 8 (DWORD type + выравнивание)
    assert ctypes.addressof(event.ki) - ctypes.addressof(event) == (8 if IS_64BIT else 4)
    assert event.ki.wVk == 0x41
    assert event.ki.dwFlags == 0
    mouse_event = ic._mouse_input(MOUSEEVENTF_LEFTDOWN)
    assert ctypes.addressof(mouse_event.mi) - ctypes.addressof(mouse_event) == (8 if IS_64BIT else 4)
    up = ic._key_input(0x41, up=True)
    assert up.ki.dwFlags == KEYEVENTF_KEYUP
    mouse = ic._mouse_input(MOUSEEVENTF_LEFTDOWN, mouse_data=-120)
    assert mouse.type == INPUT_MOUSE
    assert mouse.mi.dwFlags == MOUSEEVENTF_LEFTDOWN
    assert mouse.mi.mouseData == 0xFFFFFF88


def test_extended_keys_have_extended_flag() -> None:
    for vk in (0x25, 0x26, 0x27, 0x28, 0x2E, 0x5B):
        assert ic._key_input(vk).ki.dwFlags & KEYEVENTF_EXTENDEDKEY
    for vk in (0x41, 0x0D, 0x20, 0x11):
        assert not (ic._key_input(vk).ki.dwFlags & KEYEVENTF_EXTENDEDKEY)


# ---------------------------------------------------------------------------
# Разбор сочетаний клавиш
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("enter", [0x0D]),
        ("esc", [0x1B]),
        ("tab", [0x09]),
        ("backspace", [0x08]),
        ("delete", [0x2E]),
        ("insert", [0x2D]),
        ("up", [0x26]),
        ("down", [0x28]),
        ("left", [0x25]),
        ("right", [0x27]),
        ("home", [0x24]),
        ("end", [0x23]),
        ("pgup", [0x21]),
        ("pgdn", [0x22]),
        ("space", [0x20]),
        ("win", [0x5B]),
        ("printscreen", [0x2C]),
        ("capslock", [0x14]),
        ("win+d", [0x5B, 0x44]),
        ("win+e", [0x5B, 0x45]),
        ("win+r", [0x5B, 0x52]),
        ("win+l", [0x5B, 0x4C]),
        ("win+tab", [0x5B, 0x09]),
        ("alt+tab", [0x12, 0x09]),
        ("alt+f4", [0x12, 0x73]),
        ("ctrl+c", [0x11, 0x43]),
        ("ctrl+v", [0x11, 0x56]),
        ("ctrl+x", [0x11, 0x58]),
        ("ctrl+z", [0x11, 0x5A]),
        ("ctrl+y", [0x11, 0x59]),
        ("ctrl+a", [0x11, 0x41]),
        ("ctrl+s", [0x11, 0x53]),
        ("ctrl+f", [0x11, 0x46]),
        ("ctrl+shift+esc", [0x11, 0x10, 0x1B]),
        ("CTRL+C", [0x11, 0x43]),
        ("Win+D", [0x5B, 0x44]),
        (" Ctrl + Shift + Esc ", [0x11, 0x10, 0x1B]),
        ("Alt+F4", [0x12, 0x73]),
        ("  enter  ", [0x0D]),
    ],
)
def test_resolve_combo(name: str, expected: list[int]) -> None:
    assert resolve_combo(name) == expected
    assert InputController._resolve_combo(name) == expected
    controller = InputController(send_inputs=FakeSender())
    assert controller._resolve_combo(name) == expected


def test_resolve_function_keys() -> None:
    for index in range(1, 13):
        assert resolve_combo(f"f{index}") == [0x6F + index]
    assert resolve_combo("f12") == [0x7B]
    assert resolve_combo("F1") == [0x70]


@pytest.mark.parametrize(
    "bad",
    ["", "   ", "unknown", "ctrl+", "+c", "ctrl+unknown", "f99", "ctrl+shift+alt+win+k+1+2+3", "ctrl++c", "++", "enter+enter+enter+enter+enter+enter+enter"],
)
def test_resolve_combo_invalid(bad: str) -> None:
    assert resolve_combo(bad) == []


def test_resolve_combo_non_string() -> None:
    assert resolve_combo(None) == []  # type: ignore[arg-type]
    assert resolve_combo(123) == []  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Чистые вспомогательные функции
# ---------------------------------------------------------------------------
def test_clamp() -> None:
    assert clamp(-1.5, 0.0, 1.0) == 0.0
    assert clamp(2.5, 0.0, 1.0) == 1.0
    assert clamp(0.25, 0.0, 1.0) == 0.25
    assert clamp(5, 0, 10) == 5


def test_to_finite_float() -> None:
    assert to_finite_float(1.5) == 1.5
    assert to_finite_float(3) == 3.0
    assert to_finite_float(" -0.25 ") == -0.25
    assert to_finite_float("1e2") == 100.0
    assert to_finite_float(float("nan")) is None
    assert to_finite_float(float("inf")) is None
    assert to_finite_float("-inf") is None
    assert to_finite_float("nan") is None
    assert to_finite_float("abc") is None
    assert to_finite_float("") is None
    assert to_finite_float(None) is None
    assert to_finite_float(True) is None
    assert to_finite_float([1]) is None


def test_normalized_to_pixel() -> None:
    assert normalized_to_pixel(0.0, 1920) == 0
    assert normalized_to_pixel(1.0, 1920) == 1919
    assert normalized_to_pixel(0.5, 1920) == round(0.5 * 1919)
    assert normalized_to_pixel(-5.0, 1920) == 0
    assert normalized_to_pixel(5.0, 1920) == 1919
    assert normalized_to_pixel(0.5, 1) == 0
    assert normalized_to_pixel(0.5, 0) == 0


@pytest.mark.parametrize(
    ("remainder", "delta", "expected"),
    [
        (0.0, 0.5, (0, 0.5)),
        (0.5, 0.5, (1, 0.0)),
        (0.0, 1.0, (1, 0.0)),
        (0.0, 2.5, (2, 0.5)),
        (0.0, -0.5, (0, -0.5)),
        (-0.5, -0.5, (-1, 0.0)),
        (0.0, -2.75, (-2, -0.75)),
        (0.0, 0.0, (0, 0.0)),
        (0.3, 0.9, (1, 0.2)),
        (0.0, 0.1, (0, 0.1)),
    ],
)
def test_take_notches(remainder: float, delta: float, expected: tuple[int, float]) -> None:
    notches, new_remainder = take_notches(remainder, delta)
    assert notches == expected[0]
    assert new_remainder == pytest.approx(expected[1], abs=1e-9)


def test_take_notches_float_noise() -> None:
    remainder = 0.0
    total_notches = 0
    for _ in range(10):
        notches, remainder = take_notches(remainder, 0.1)
        total_notches += notches
    assert total_notches == 1
    remainder = 0.0
    total_notches = 0
    for _ in range(4):
        notches, remainder = take_notches(remainder, 0.3)
        total_notches += notches
    assert total_notches == 1
    assert remainder == pytest.approx(0.2, abs=1e-9)


# ---------------------------------------------------------------------------
# execute_input: только через fake sender
# ---------------------------------------------------------------------------
def test_execute_input_rejects_unknown_and_invalid() -> None:
    sender = FakeSender()
    controller = InputController(send_inputs=sender)
    bad_messages = [
        None,
        "move_abs",
        123,
        [],
        {},
        {"kind": None},
        {"kind": "nope"},
        {"kind": "button"},
        {"kind": "button", "button": "side", "action": "click"},
        {"kind": "button", "button": "left", "action": "triple"},
        {"kind": "button", "button": 1, "action": "click"},
        {"kind": "button", "button": "left", "action": 2},
        {"kind": "key"},
        {"kind": "key", "name": 123},
        {"kind": "key", "name": "notakey"},
        {"kind": "key", "name": "ctrl+"},
        {"kind": "text"},
        {"kind": "text", "text": 42},
        {"kind": "text", "text": ["a"]},
        {"kind": "text", "text": None},
        {"kind": "wheel", "dx": "abc", "dy": 0},
        {"kind": "wheel", "dx": 0, "dy": float("nan")},
        {"kind": "wheel", "dx": 0, "dy": float("inf")},
        {"kind": "move_abs", "x": float("nan"), "y": 0.5},
        {"kind": "move_abs", "x": 0.5, "y": float("inf")},
        {"kind": "move_abs", "x": "abc", "y": 0.5},
        {"kind": "move_abs", "x": 0.5},
        {"kind": "move_abs"},
        {"kind": "move_rel", "dx": float("-inf"), "dy": 0.0},
        {"kind": "move_rel", "dx": 0.0, "dy": None},
        {"kind": "move_rel", "dx": "abc", "dy": "def"},
        {"kind": "move_rel", "dx": 0.0},
    ]
    for message in bad_messages:
        assert controller.execute_input(message) is False, message
    assert sender.calls == []


def test_execute_input_button_clicks() -> None:
    sender = FakeSender()
    controller = InputController(send_inputs=sender)

    assert controller.execute_input({"kind": "button", "button": "left"}) is True
    assert [flags for flags, _, _ in _mouse(sender.events)] == [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP]

    sender.calls.clear()
    assert controller.execute_input({"kind": "button", "button": "right", "action": "double"}) is True
    assert [flags for flags, _, _ in _mouse(sender.events)] == [
        MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP,
    ]

    sender.calls.clear()
    assert controller.execute_input({"kind": "button", "button": "MIDDLE", "action": "DOWN"}) is True
    assert [flags for flags, _, _ in _mouse(sender.events)] == [MOUSEEVENTF_MIDDLEDOWN]

    sender.calls.clear()
    assert controller.execute_input({"kind": "button", "button": "middle", "action": "up"}) is True
    assert [flags for flags, _, _ in _mouse(sender.events)] == [MOUSEEVENTF_MIDDLEUP]

    # поле button обязательно: без него — отказ, никакого «клика по умолчанию»
    sender.calls.clear()
    assert controller.execute_input({"kind": "button", "action": "click"}) is False
    assert controller.execute_input({"kind": "button", "button": None}) is False
    assert controller.execute_input({"kind": "button", "button": True}) is False
    assert sender.calls == []

    # action=null трактуется как click; button по умолчанию у метода button() — left
    assert controller.execute_input({"kind": "button", "button": "left", "action": None}) is True
    assert [flags for flags, _, _ in _mouse(sender.events)] == [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP]
    sender.calls.clear()
    controller.button()
    assert [flags for flags, _, _ in _mouse(sender.events)] == [MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP]


def test_execute_input_wheel_accumulates_fractions() -> None:
    sender = FakeSender()
    controller = InputController(send_inputs=sender)

    assert controller.execute_input({"kind": "wheel", "dx": 0, "dy": 0.5}) is True
    assert sender.calls == []  # полщелчка накапливаются, событие не отправлено
    assert controller.execute_input({"kind": "wheel", "dy": 0.5}) is True
    assert _mouse(sender.events) == [(MOUSEEVENTF_WHEEL, 120, 0)]

    sender.calls.clear()
    assert controller.execute_input({"kind": "wheel", "dx": 0.5}) is True
    assert sender.calls == []
    assert controller.execute_input({"kind": "wheel", "dx": 0.5, "dy": 0}) is True
    assert _mouse(sender.events) == [(MOUSEEVENTF_HWHEEL, 120, 0)]

    # dy>0 — вверх (положительный WHEEL), dy<0 — вниз (отрицательный)
    sender.calls.clear()
    assert controller.execute_input({"kind": "wheel", "dy": -2}) is True
    assert _mouse(sender.events) == [(MOUSEEVENTF_WHEEL, -240, 0)]

    # dx>0 — вправо (положительный HWHEEL), dx<0 — влево
    sender.calls.clear()
    assert controller.execute_input({"kind": "wheel", "dx": -1, "dy": 1.5}) is True
    events = _mouse(sender.events)
    assert events == [(MOUSEEVENTF_WHEEL, 120, 0), (MOUSEEVENTF_HWHEEL, -120, 0)]
    # остаток 0.5 щелчка по dy остался
    sender.calls.clear()
    assert controller.execute_input({"kind": "wheel", "dy": 0.5}) is True
    assert _mouse(sender.events) == [(MOUSEEVENTF_WHEEL, 120, 0)]


def test_execute_input_wheel_direction() -> None:
    sender = FakeSender()
    controller = InputController(send_inputs=sender)
    controller.wheel(0.0, 1.0)
    controller.wheel(1.0, 0.0)
    events = _mouse(sender.events)
    assert events[0] == (MOUSEEVENTF_WHEEL, 120, 0)
    assert events[1] == (MOUSEEVENTF_HWHEEL, 120, 0)


def test_execute_input_key_combo_press_release_order() -> None:
    sender = FakeSender()
    controller = InputController(send_inputs=sender)
    assert controller.execute_input({"kind": "key", "name": "ctrl+shift+esc"}) is True
    keys = _keys(sender.events)
    assert [(vk, flags) for vk, _scan, flags in keys] == [
        (0x11, 0),
        (0x10, 0),
        (0x1B, 0),  # Esc — не расширенная клавиша
        (0x1B, KEYEVENTF_KEYUP),
        (0x10, KEYEVENTF_KEYUP),
        (0x11, KEYEVENTF_KEYUP),
    ]
    # нажатие модификаторов идёт в прямом порядке, отпускание — в обратном
    down = [vk for vk, _scan, flags in keys if not flags & KEYEVENTF_KEYUP]
    up = [vk for vk, _scan, flags in keys if flags & KEYEVENTF_KEYUP]
    assert down == [0x11, 0x10, 0x1B]
    assert up == [0x1B, 0x10, 0x11]


def test_key_unknown_raises_but_execute_returns_false() -> None:
    sender = FakeSender()
    controller = InputController(send_inputs=sender)
    with pytest.raises(ValueError):
        controller.key("definitely-not-a-key")
    with pytest.raises(ValueError):
        controller.key("")
    assert sender.calls == []
    assert controller.execute_input({"kind": "key", "name": "definitely-not-a-key"}) is False


def test_button_invalid_raises() -> None:
    controller = InputController(send_inputs=FakeSender())
    with pytest.raises(ValueError):
        controller.button("side", "click")
    with pytest.raises(ValueError):
        controller.button("left", "triple")


def test_execute_input_text_unicode() -> None:
    sender = FakeSender()
    controller = InputController(send_inputs=sender)
    assert controller.execute_input({"kind": "text", "text": "Hi"}) is True
    keys = _keys(sender.events)
    assert keys == [
        (0, ord("H"), KEYEVENTF_UNICODE),
        (0, ord("H"), KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
        (0, ord("i"), KEYEVENTF_UNICODE),
        (0, ord("i"), KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
    ]

    # кириллица — тоже Unicode-код-юниты
    sender.calls.clear()
    assert controller.execute_input({"kind": "text", "text": "Я"}) is True
    assert _keys(sender.events) == [
        (0, ord("Я"), KEYEVENTF_UNICODE),
        (0, ord("Я"), KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
    ]

    # \n → Enter (VK_RETURN), \r пропускается
    sender.calls.clear()
    assert controller.execute_input({"kind": "text", "text": "a\r\nb"}) is True
    keys = _keys(sender.events)
    assert len(keys) == 6
    assert (keys[2][0], keys[2][1], keys[2][2]) == (0x0D, 0, 0)
    assert (keys[3][0], keys[3][1], keys[3][2]) == (0x0D, 0, KEYEVENTF_KEYUP)
    assert keys[4][0] == 0 and keys[4][1] == ord("b")

    # астральные символы (суррогатная пара UTF-16): down обоих юнитов, затем up в обратном порядке
    sender.calls.clear()
    assert controller.execute_input({"kind": "text", "text": "😀"}) is True
    keys = _keys(sender.events)
    assert keys == [
        (0, 0xD83D, KEYEVENTF_UNICODE),
        (0, 0xDE00, KEYEVENTF_UNICODE),
        (0, 0xDE00, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
        (0, 0xD83D, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP),
    ]


def test_text_caps_at_4000_chars() -> None:
    counter = {"events": 0}

    def sender(inputs: list[INPUT]) -> int:
        counter["events"] += len(inputs)
        return len(inputs)

    controller = InputController(send_inputs=sender)
    assert controller.execute_input({"kind": "text", "text": "x" * 5000}) is True
    assert counter["events"] == 4000 * 2
    counter["events"] = 0
    assert controller.execute_input({"kind": "text", "text": ""}) is True
    assert counter["events"] == 0


def test_text_non_string_raises() -> None:
    controller = InputController(send_inputs=FakeSender())
    with pytest.raises(ValueError):
        controller.text(123)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Реальное перемещение курсора (Windows): только move и с восстановлением позиции
# ---------------------------------------------------------------------------
@pytest.mark.skipif(not IS_WINDOWS, reason="только Windows")
def test_real_cursor_move_and_restore() -> None:
    controller = InputController()
    width, height = controller.screen_size()
    assert width > 0 and height > 0
    original = controller._cursor_px()
    try:
        try:
            controller.move_abs(0.5, 0.5)
        except OSError as exc:
            # На заблокированном/защищённом рабочем столе Windows отклоняет программное
            # перемещение курсора (SetCursorPos → FALSE). Это ограничение среды, не кода.
            pytest.skip(f"рабочий стол не принимает программное перемещение курсора: {exc}")
        x, y = controller.get_cursor_norm()
        assert x == pytest.approx(0.5, abs=0.01)
        assert y == pytest.approx(0.5, abs=0.01)
        px, py = controller._cursor_px()
        assert px == normalized_to_pixel(0.5, width)
        assert py == normalized_to_pixel(0.5, height)

        # move_abs клампит значения в 0..1
        controller.move_abs(5.0, -3.0)
        assert controller._cursor_px() == (width - 1, 0)

        # move_rel: относительное смещение в долях экрана
        controller.move_abs(0.5, 0.5)
        start_x, start_y = controller._cursor_px()
        controller.move_rel(0.05, -0.05)
        end_x, end_y = controller._cursor_px()
        assert end_x == pytest.approx(start_x + 0.05 * width, abs=1.5)
        assert end_y == pytest.approx(start_y - 0.05 * height, abs=1.5)

        # move_rel не выходит за границы экрана
        controller.move_abs(1.0, 1.0)
        controller.move_rel(10.0, 10.0)
        assert controller._cursor_px() == (width - 1, height - 1)
        controller.move_abs(0.0, 0.0)
        controller.move_rel(-10.0, -10.0)
        assert controller._cursor_px() == (0, 0)
    finally:
        # восстановить исходную позицию как можно точнее
        try:
            controller._set_cursor_px(*original)
        except Exception:
            pass


def test_execute_input_movement_validation_without_real_cursor() -> None:
    """Некорректные координаты отклоняются ДО обращения к курсору; корректные — зажимаются."""
    controller = InputController(send_inputs=FakeSender())
    calls: list[tuple[str, tuple[float, float]]] = []

    def fake_move_abs(x: float, y: float) -> None:
        calls.append(("abs", (x, y)))

    def fake_move_rel(dx: float, dy: float) -> None:
        calls.append(("rel", (dx, dy)))

    controller.move_abs = fake_move_abs  # type: ignore[method-assign]
    controller.move_rel = fake_move_rel  # type: ignore[method-assign]

    for message in (
        {"kind": "move_abs", "x": float("nan"), "y": 0.5},
        {"kind": "move_abs", "x": 0.5, "y": float("inf")},
        {"kind": "move_rel", "dx": float("inf"), "dy": 0.0},
        {"kind": "move_rel", "dx": 0.0, "dy": float("-inf")},
        {"kind": "move_rel", "dx": "abc", "dy": 0.1},
    ):
        assert controller.execute_input(message) is False
    assert calls == []

    # корректные значения доходят до движения и зажимаются в допустимые пределы
    assert controller.execute_input({"kind": "move_abs", "x": 5, "y": -2}) is True
    assert controller.execute_input({"kind": "move_abs", "x": "0.25", "y": 0.75}) is True
    assert controller.execute_input({"kind": "move_rel", "dx": 2, "dy": -3}) is True
    assert controller.execute_input({"kind": "move_rel", "dx": -0.5, "dy": 0.5}) is True
    assert calls == [
        ("abs", (1.0, 0.0)),
        ("abs", (0.25, 0.75)),
        ("rel", (1.0, -1.0)),
        ("rel", (-0.5, 0.5)),
    ]


def test_screen_size_positive_on_windows() -> None:
    if not IS_WINDOWS:
        pytest.skip("только Windows")
    controller = InputController(send_inputs=FakeSender())
    width, height = controller.screen_size()
    assert isinstance(width, int) and isinstance(height, int)
    assert width >= 640 and height >= 480
    x, y = controller.get_cursor_norm()
    assert 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0
    assert not (math.isnan(x) or math.isnan(y))
