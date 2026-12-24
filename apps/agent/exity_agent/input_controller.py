"""Управление вводом Windows через SendInput: мышь, колесо, клавиатура, Unicode-текст.

Контракт PROTOCOL §5.3. Публичные методы могут бросать ValueError/OSError на
некорректных аргументах, но ``execute_input`` (вход из сети) никогда не бросает
исключений и возвращает False для неизвестного/некорректного сообщения.
"""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable

IS_WINDOWS = sys.platform == "win32"

# ---------------------------------------------------------------------------
# Win32-структуры (64-битные размеры: INPUT=40, MOUSEINPUT=32, KEYBDINPUT=24)
# ---------------------------------------------------------------------------
ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120

_BUTTON_FLAGS: dict[str, tuple[int, int]] = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}
_BUTTON_ACTIONS = frozenset({"click", "double", "down", "up"})

_CLICK_HOLD_SEC = 0.008
_DOUBLE_GAP_SEC = 0.03
_COMBO_DELAY_SEC = 0.010

_MAX_COMBO_KEYS = 6
_MAX_TEXT_CHARS = 4000
_MAX_WHEEL_NOTCHES = 100.0

# Виртуальные коды клавиш (WinUser.h)
VK_RETURN = 0x0D
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_SHIFT = 0x10
VK_LWIN = 0x5B

_KEY_NAMES: dict[str, int] = {
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "backspace": 0x08,
    "bksp": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pageup": 0x21,
    "pgdn": 0x22,
    "pagedown": 0x22,
    "space": 0x20,
    "win": 0x5B,
    "lwin": 0x5B,
    "rwin": 0x5C,
    "ctrl": 0x11,
    "control": 0x11,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "alt": 0x12,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "altgr": 0xA5,
    "shift": 0x10,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "prtscr": 0x2C,
    "capslock": 0x14,
    "caps": 0x14,
    "pause": 0x13,
    "break": 0x13,
    "apps": 0x5D,
    "contextmenu": 0x5D,
    "numlock": 0x90,
    "scrolllock": 0x91,
    "plus": 0xBB,
    "minus": 0xBD,
    "comma": 0xBC,
    "period": 0xBE,
    "slash": 0xBF,
    "backslash": 0xDC,
    "semicolon": 0xBA,
    "quote": 0xDE,
    "backtick": 0xC0,
    "tilde": 0xC0,
    "leftbracket": 0xDB,
    "rightbracket": 0xDD,
}
for _f_index in range(1, 25):
    _KEY_NAMES[f"f{_f_index}"] = 0x6F + _f_index  # F1=0x70 ... F12=0x7B, F24=0x87

# Клавиши, которым нужен флаг KEYEVENTF_EXTENDEDKEY.
_EXTENDED_VKS = frozenset({
    0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,  # PgUp/PgDn/End/Home/стрелки
    0x2C, 0x2D, 0x2E,  # PrintScreen/Insert/Delete
    0x5B, 0x5C, 0x5D,  # Win/Apps
    0x90,  # NumLock
    0xA3, 0xA5,  # правые Ctrl/Alt
})


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_enable_dpi_awareness()

_user32: "ctypes.WinDLL | None" = None
if IS_WINDOWS:
    try:
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        _user32.SendInput.restype = wintypes.UINT
        _user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
        _user32.SetCursorPos.restype = wintypes.BOOL
        _user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        _user32.GetCursorPos.restype = wintypes.BOOL
        _user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
        _user32.GetSystemMetrics.restype = ctypes.c_int
    except Exception:  # pragma: no cover - теоретически недоступно на Windows
        _user32 = None


# ---------------------------------------------------------------------------
# Чистые вспомогательные функции (тестируются без реального ввода)
# ---------------------------------------------------------------------------
def clamp(value: float, low: float, high: float) -> float:
    if value < low:
        return low
    if value > high:
        return high
    return value


def to_finite_float(value: object) -> float | None:
    """Преобразовать число/числовую строку в конечный float; иначе None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except (ValueError, OverflowError):
            return None
    else:
        return None
    if not math.isfinite(number):
        return None
    return number


def normalized_to_pixel(value: float, size: int) -> int:
    """Нормализованная координата 0..1 → пиксель 0..size-1."""
    if size <= 1:
        return 0
    return int(round(clamp(value, 0.0, 1.0) * (size - 1)))


def take_notches(remainder: float, delta: float) -> tuple[int, float]:
    """Накопить дробные «щелчки» колеса: (целые щелчки к отправке, новый остаток)."""
    if delta == 0.0:
        return 0, remainder
    total = round(remainder + delta, 9)
    notches = int(total)  # усечение к нулю
    new_remainder = round(total - notches, 9)
    if abs(new_remainder) < 1e-9:
        new_remainder = 0.0
    return notches, new_remainder


def resolve_combo(name: str) -> list[int]:
    """Имя клавиши/сочетания → список виртуальных кодов (в порядке нажатия).

    Неизвестное имя или некорректная запись → [].
    """
    if not isinstance(name, str):
        return []
    raw = name.strip()
    if not raw:
        return []
    parts = [part.strip().lower() for part in raw.split("+")]
    if len(parts) > _MAX_COMBO_KEYS or any(not part for part in parts):
        return []
    codes: list[int] = []
    for part in parts:
        vk = _KEY_NAMES.get(part)
        if vk is None and len(part) == 1 and part.isascii() and part.isalnum():
            vk = ord(part.upper())
        if vk is None:
            return []
        codes.append(int(vk))
    return codes


# ---------------------------------------------------------------------------
# Сборка INPUT
# ---------------------------------------------------------------------------
def _key_input(vk: int, *, up: bool = False, unicode_unit: int | None = None) -> INPUT:
    flags = 0
    if unicode_unit is not None:
        flags |= KEYEVENTF_UNICODE
        w_vk = 0
        w_scan = int(unicode_unit) & 0xFFFF
    else:
        if vk in _EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        w_vk = int(vk) & 0xFFFF
        w_scan = 0
    if up:
        flags |= KEYEVENTF_KEYUP
    entry = INPUT()
    entry.type = INPUT_KEYBOARD
    entry.ki = KEYBDINPUT(wVk=w_vk, wScan=w_scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return entry


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, mouse_data: int = 0) -> INPUT:
    entry = INPUT()
    entry.type = INPUT_MOUSE
    entry.mi = MOUSEINPUT(
        dx=int(dx),
        dy=int(dy),
        mouseData=int(mouse_data) & 0xFFFFFFFF,
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=0,
    )
    return entry


def _send_input_array(inputs: list[INPUT]) -> int:
    """Низкоуровневая отправка через SendInput."""
    if _user32 is None:
        raise OSError("SendInput доступен только в Windows")
    if not inputs:
        return 0
    array = (INPUT * len(inputs))(*inputs)
    sent = int(_user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT)))
    if sent != len(inputs):
        raise OSError(ctypes.get_last_error(), f"SendInput принял {sent} из {len(inputs)} событий")
    return sent


class InputController:
    """Ввод мыши/клавиатуры в сеанс Windows.

    ``send_inputs`` — необязательный инжектируемый отправитель (для тестов):
    принимает список INPUT и возвращает число отправленных событий.
    """

    def __init__(self, send_inputs: Callable[[list[INPUT]], int] | None = None) -> None:
        self._sender = send_inputs
        self._lock = threading.RLock()
        self._wheel_x = 0.0
        self._wheel_y = 0.0

    # ------------------------------------------------------------ экран/курсор
    def screen_size(self) -> tuple[int, int]:
        """Размер основного экрана в пикселях."""
        if _user32 is None:
            raise OSError("Размер экрана доступен только в Windows")
        width = int(_user32.GetSystemMetrics(0))
        height = int(_user32.GetSystemMetrics(1))
        if width <= 0 or height <= 0:
            raise OSError("Не удалось определить размер экрана")
        return width, height

    def _cursor_px(self) -> tuple[int, int]:
        if _user32 is None:
            raise OSError("Курсор доступен только в Windows")
        point = wintypes.POINT()
        if not _user32.GetCursorPos(ctypes.byref(point)):
            raise OSError(ctypes.get_last_error(), "Не удалось получить позицию курсора")
        return int(point.x), int(point.y)

    def _set_cursor_px(self, x: int, y: int) -> None:
        if _user32 is None:
            raise OSError("Курсор доступен только в Windows")
        if not _user32.SetCursorPos(int(x), int(y)):
            raise OSError(ctypes.get_last_error(), "Не удалось переместить курсор")

    def get_cursor_norm(self) -> tuple[float, float]:
        """Текущая позиция курсора, нормализованная в 0..1 в пределах основного экрана."""
        width, height = self.screen_size()
        px, py = self._cursor_px()
        x = clamp(px / float(width), 0.0, 1.0)
        y = clamp(py / float(height), 0.0, 1.0)
        return round(x, 6), round(y, 6)

    def move_abs(self, x: float, y: float) -> None:
        """Абсолютная позиция 0..1 → пиксели основного экрана."""
        nx = to_finite_float(x)
        ny = to_finite_float(y)
        if nx is None or ny is None:
            raise ValueError("Координаты должны быть конечными числами")
        with self._lock:
            width, height = self.screen_size()
            self._set_cursor_px(normalized_to_pixel(nx, width), normalized_to_pixel(ny, height))

    def move_rel(self, dx: float, dy: float) -> None:
        """Относительное смещение в долях ширины/высоты экрана."""
        fx = to_finite_float(dx)
        fy = to_finite_float(dy)
        if fx is None or fy is None:
            raise ValueError("Смещение должно быть конечными числами")
        with self._lock:
            width, height = self.screen_size()
            current_x, current_y = self._cursor_px()
            new_x = clamp(current_x + fx * width, 0.0, float(max(0, width - 1)))
            new_y = clamp(current_y + fy * height, 0.0, float(max(0, height - 1)))
            self._set_cursor_px(int(round(new_x)), int(round(new_y)))

    # ------------------------------------------------------------------- мышь
    def _emit(self, inputs: list[INPUT]) -> None:
        if not inputs:
            return
        if self._sender is not None:
            self._sender(inputs)
            return
        _send_input_array(inputs)

    def button(self, button: str = "left", action: str = "click") -> None:
        name = button.strip().lower() if isinstance(button, str) else ""
        act = action.strip().lower() if isinstance(action, str) else ""
        if name not in _BUTTON_FLAGS:
            raise ValueError(f"Неизвестная кнопка мыши: {button!r}")
        if act not in _BUTTON_ACTIONS:
            raise ValueError(f"Неизвестное действие кнопки мыши: {action!r}")
        down, up = _BUTTON_FLAGS[name]
        if act == "down":
            self._emit([_mouse_input(down)])
            return
        if act == "up":
            self._emit([_mouse_input(up)])
            return
        count = 1 if act == "click" else 2
        for index in range(count):
            self._emit([_mouse_input(down)])
            time.sleep(_CLICK_HOLD_SEC)
            self._emit([_mouse_input(up)])
            if index + 1 < count:
                time.sleep(_DOUBLE_GAP_SEC)

    def wheel(self, dx: float = 0.0, dy: float = 0.0) -> None:
        """Прокрутка в «щелчках»; dy>0 — вверх, dx>0 — вправо. Дробные значения накапливаются."""
        fx = to_finite_float(dx)
        fy = to_finite_float(dy)
        if fx is None or fy is None:
            raise ValueError("Прокрутка должна быть конечными числами")
        fx = clamp(fx, -_MAX_WHEEL_NOTCHES, _MAX_WHEEL_NOTCHES)
        fy = clamp(fy, -_MAX_WHEEL_NOTCHES, _MAX_WHEEL_NOTCHES)
        with self._lock:
            notches_y, self._wheel_y = take_notches(self._wheel_y, fy)
            notches_x, self._wheel_x = take_notches(self._wheel_x, fx)
        if notches_y:
            self._emit([_mouse_input(MOUSEEVENTF_WHEEL, mouse_data=notches_y * WHEEL_DELTA)])
        if notches_x:
            self._emit([_mouse_input(MOUSEEVENTF_HWHEEL, mouse_data=notches_x * WHEEL_DELTA)])

    # -------------------------------------------------------------- клавиатура
    @staticmethod
    def _resolve_combo(name: str) -> list[int]:
        return resolve_combo(name)

    def _press_combo(self, codes: list[int]) -> None:
        for vk in codes:
            self._emit([_key_input(vk, up=False)])
            time.sleep(_COMBO_DELAY_SEC)
        if len(codes) > 1:
            time.sleep(_COMBO_DELAY_SEC * 0.8)
        for vk in reversed(codes):
            self._emit([_key_input(vk, up=True)])
            time.sleep(_COMBO_DELAY_SEC)

    def key(self, name: str) -> None:
        """Нажать клавишу или сочетание (например, ``ctrl+c``, ``win+d``)."""
        codes = resolve_combo(name)
        if not codes:
            raise ValueError(f"Неизвестная клавиша: {name!r}")
        self._press_combo(codes)

    def text(self, text: str) -> None:
        """Ввод Unicode-текста через KEYEVENTF_UNICODE; ``\\n`` — Enter, ``\\r`` пропускается."""
        if not isinstance(text, str):
            raise ValueError("Текст должен быть строкой")
        if not text:
            return
        for char in text[:_MAX_TEXT_CHARS]:
            if char == "\r":
                continue
            if char == "\n":
                self._emit([_key_input(VK_RETURN, up=False)])
                self._emit([_key_input(VK_RETURN, up=True)])
                continue
            encoded = char.encode("utf-16-le", "replace")
            units = [int.from_bytes(encoded[i:i + 2], "little") for i in range(0, len(encoded), 2)]
            for unit in units:
                self._emit([_key_input(0, unicode_unit=unit, up=False)])
            for unit in reversed(units):
                self._emit([_key_input(0, unicode_unit=unit, up=True)])

    # ------------------------------------------------------------- диспетчер
    def execute_input(self, msg: dict) -> bool:
        """Выполнить сообщение ввода из сети. Никогда не бросает; False для неизвестного/некорректного."""
        try:
            if not isinstance(msg, dict):
                return False
            kind = msg.get("kind")
            if kind == "move_rel":
                dx = to_finite_float(msg.get("dx"))
                dy = to_finite_float(msg.get("dy"))
                if dx is None or dy is None:
                    return False
                self.move_rel(clamp(dx, -1.0, 1.0), clamp(dy, -1.0, 1.0))
                return True
            if kind == "move_abs":
                x = to_finite_float(msg.get("x"))
                y = to_finite_float(msg.get("y"))
                if x is None or y is None:
                    return False
                self.move_abs(clamp(x, 0.0, 1.0), clamp(y, 0.0, 1.0))
                return True
            if kind == "button":
                # Поле button обязательно (PROTOCOL §5.3): без него не кликаем, чтобы
                # некорректное сообщение не превращалось в реальный клик по рабочему столу.
                raw_button = msg.get("button")
                raw_action = msg.get("action", "click")
                if raw_action is None:
                    raw_action = "click"
                if not isinstance(raw_button, str) or not isinstance(raw_action, str):
                    return False
                button = raw_button.strip().lower()
                action = raw_action.strip().lower() or "click"
                if button not in _BUTTON_FLAGS or action not in _BUTTON_ACTIONS:
                    return False
                self.button(button, action)
                return True
            if kind == "wheel":
                dx = msg.get("dx", 0.0)
                dy = msg.get("dy", 0.0)
                fx = to_finite_float(0.0 if dx is None else dx)
                fy = to_finite_float(0.0 if dy is None else dy)
                if fx is None or fy is None:
                    return False
                self.wheel(fx, fy)
                return True
            if kind == "key":
                name = msg.get("name")
                if not isinstance(name, str):
                    return False
                codes = resolve_combo(name)
                if not codes:
                    return False
                self._press_combo(codes)
                return True
            if kind == "text":
                value = msg.get("text")
                if not isinstance(value, str):
                    return False
                self.text(value)
                return True
            return False
        except Exception:
            return False
