"""Convierte los toques y el Apple Pencil del iPad en ratón y lápiz de Windows."""

from __future__ import annotations

import ctypes
import threading
import time
from typing import Callable

from .. import protocol as P
from ..backends import DisplayInfo
from . import winapi as W

# Unidades de rueda por punto del iPad (120 = un "clic" de rueda ≈ 3 líneas).
WHEEL_PER_POINT = 2.4

_MOUSE_BUTTON_FLAGS = {
    P.MOUSE_LEFT_DOWN: (W.MOUSEEVENTF_LEFTDOWN, "left", True),
    P.MOUSE_LEFT_UP: (W.MOUSEEVENTF_LEFTUP, "left", False),
    P.MOUSE_RIGHT_DOWN: (W.MOUSEEVENTF_RIGHTDOWN, "right", True),
    P.MOUSE_RIGHT_UP: (W.MOUSEEVENTF_RIGHTUP, "right", False),
    P.MOUSE_MIDDLE_DOWN: (W.MOUSEEVENTF_MIDDLEDOWN, "middle", True),
    P.MOUSE_MIDDLE_UP: (W.MOUSEEVENTF_MIDDLEUP, "middle", False),
}
_UP_FLAGS = {"left": W.MOUSEEVENTF_LEFTUP, "right": W.MOUSEEVENTF_RIGHTUP, "middle": W.MOUSEEVENTF_MIDDLEUP}


def _clamp01(v: float) -> float:
    return 0.0 if v < 0 else 1.0 if v > 1 else v


class WindowsInput:
    def __init__(self, display_provider: Callable[[], DisplayInfo | None], log: Callable[[str], None]):
        self._provider = display_provider
        self._log = log
        self._lock = threading.Lock()
        self._rect: tuple[int, int, int, int] | None = None
        self._rect_time = 0.0
        self._buttons: set[str] = set()
        self._wheel = [0.0, 0.0]
        self._pen_ok = getattr(W, "HAS_SYNTHETIC_POINTER", False)
        self._pen_device = None
        self._pen_in_range = False
        self._pen_down = False
        self._pen_mouse_down = False
        self._last_pen_pos = (0, 0)

    # ------------------------------------------------------------ coordenadas

    def _display_rect(self) -> tuple[int, int, int, int] | None:
        now = time.monotonic()
        if self._rect is None or now - self._rect_time > 0.5:
            info = self._provider()
            if info:
                self._rect = (info.x, info.y, info.width, info.height)
            self._rect_time = now
        return self._rect

    def _to_pixels(self, nx: float, ny: float) -> tuple[int, int] | None:
        rect = self._display_rect()
        if not rect:
            return None
        x0, y0, w, h = rect
        return x0 + round(_clamp01(nx) * (w - 1)), y0 + round(_clamp01(ny) * (h - 1))

    @staticmethod
    def _absolute(px: int, py: int) -> tuple[int, int]:
        vx = W.user32.GetSystemMetrics(W.SM_XVIRTUALSCREEN)
        vy = W.user32.GetSystemMetrics(W.SM_YVIRTUALSCREEN)
        vw = max(W.user32.GetSystemMetrics(W.SM_CXVIRTUALSCREEN), 2)
        vh = max(W.user32.GetSystemMetrics(W.SM_CYVIRTUALSCREEN), 2)
        return round((px - vx) * 65535 / (vw - 1)), round((py - vy) * 65535 / (vh - 1))

    def _send_mouse(self, flags: int, pos: tuple[int, int] | None = None, data: int = 0) -> None:
        inp = W.INPUT()
        inp.type = W.INPUT_MOUSE
        if pos is not None:
            ax, ay = self._absolute(*pos)
            inp.mi.dx, inp.mi.dy = ax, ay
            flags |= W.MOUSEEVENTF_MOVE | W.MOUSEEVENTF_ABSOLUTE | W.MOUSEEVENTF_VIRTUALDESK
        inp.mi.dwFlags = flags
        inp.mi.mouseData = data & 0xFFFFFFFF
        W.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(W.INPUT))

    # ------------------------------------------------------------ ratón

    def mouse(self, action: int, x: float, y: float) -> None:
        with self._lock:
            pos = self._to_pixels(x, y)
            if pos is None:
                return
            flags = 0
            if action in _MOUSE_BUTTON_FLAGS:
                flag, button, down = _MOUSE_BUTTON_FLAGS[action]
                flags = flag
                if down:
                    self._buttons.add(button)
                else:
                    self._buttons.discard(button)
            self._send_mouse(flags, pos)

    def scroll(self, dx: float, dy: float) -> None:
        with self._lock:
            # Desplazamiento "natural" como en una pantalla táctil: los dedos arrastran el contenido.
            self._wheel[1] += dy * WHEEL_PER_POINT
            self._wheel[0] += -dx * WHEEL_PER_POINT
            vy = int(self._wheel[1])
            vx = int(self._wheel[0])
            if vy:
                self._wheel[1] -= vy
                self._send_mouse(W.MOUSEEVENTF_WHEEL, None, vy)
            if vx:
                self._wheel[0] -= vx
                self._send_mouse(W.MOUSEEVENTF_HWHEEL, None, vx)

    # ------------------------------------------------------------ lápiz

    def pen(self, phase: int, x: float, y: float, pressure: float, tilt_x: float, tilt_y: float) -> None:
        with self._lock:
            pos = self._to_pixels(x, y)
            if pos is None:
                return
            if self._pen_ok and self._pen_inject(phase, pos, pressure, tilt_x, tilt_y):
                return
            self._pen_as_mouse(phase, pos)

    def _pen_as_mouse(self, phase: int, pos: tuple[int, int]) -> None:
        if phase == P.PEN_DOWN:
            self._pen_mouse_down = True
            self._send_mouse(W.MOUSEEVENTF_LEFTDOWN, pos)
        elif phase == P.PEN_UP:
            self._pen_mouse_down = False
            self._send_mouse(W.MOUSEEVENTF_LEFTUP, pos)
        elif phase in (P.PEN_MOVE, P.PEN_HOVER):
            self._send_mouse(0, pos)

    def _pen_inject(self, phase: int, pos: tuple[int, int], pressure: float, tilt_x: float, tilt_y: float) -> bool:
        if self._pen_device is None:
            self._pen_device = W.user32.CreateSyntheticPointerDevice(W.PT_PEN, 1, W.POINTER_FEEDBACK_DEFAULT)
            if not self._pen_device:
                self._log(f"Lápiz de Windows no disponible (error {ctypes.get_last_error()}); se usará el ratón")
                self._pen_ok = False
                return False

        steps: list[tuple[int, int, float]] = []
        if phase == P.PEN_HOVER:
            steps.append((W.POINTER_FLAG_INRANGE | W.POINTER_FLAG_UPDATE, W.POINTER_CHANGE_NONE, 0.0))
            self._pen_in_range = True
        elif phase == P.PEN_DOWN:
            if not self._pen_in_range:
                steps.append((W.POINTER_FLAG_INRANGE | W.POINTER_FLAG_UPDATE, W.POINTER_CHANGE_NONE, 0.0))
            steps.append((W.POINTER_FLAG_INRANGE | W.POINTER_FLAG_INCONTACT | W.POINTER_FLAG_FIRSTBUTTON
                          | W.POINTER_FLAG_DOWN, W.POINTER_CHANGE_FIRSTBUTTON_DOWN, pressure))
            self._pen_in_range = True
            self._pen_down = True
        elif phase == P.PEN_MOVE:
            if not self._pen_down:
                return self._pen_inject(P.PEN_DOWN, pos, pressure, tilt_x, tilt_y)
            steps.append((W.POINTER_FLAG_INRANGE | W.POINTER_FLAG_INCONTACT | W.POINTER_FLAG_FIRSTBUTTON
                          | W.POINTER_FLAG_UPDATE, W.POINTER_CHANGE_NONE, pressure))
        elif phase == P.PEN_UP:
            if not self._pen_down:
                return True
            steps.append((W.POINTER_FLAG_INRANGE | W.POINTER_FLAG_UP, W.POINTER_CHANGE_FIRSTBUTTON_UP, 0.0))
            self._pen_down = False
        elif phase == P.PEN_LEAVE:
            if self._pen_down:
                self._pen_inject(P.PEN_UP, pos, 0.0, 0.0, 0.0)
            if self._pen_in_range:
                steps.append((W.POINTER_FLAG_UPDATE, W.POINTER_CHANGE_NONE, 0.0))
            self._pen_in_range = False

        for flags, change, pr in steps:
            if not self._inject_one(flags, change, pos, pr, tilt_x, tilt_y):
                return False
        self._last_pen_pos = pos
        return True

    def _inject_one(self, flags: int, change: int, pos: tuple[int, int], pressure: float,
                    tilt_x: float, tilt_y: float) -> bool:
        info = W.POINTER_TYPE_INFO()
        info.type = W.PT_PEN
        pen = info.penInfo
        pi = pen.pointerInfo
        pi.pointerType = W.PT_PEN
        pi.pointerId = 0
        pi.pointerFlags = flags
        pi.ptPixelLocation.x, pi.ptPixelLocation.y = pos
        pi.ButtonChangeType = change
        pen.penMask = W.PEN_MASK_PRESSURE | W.PEN_MASK_TILT_X | W.PEN_MASK_TILT_Y
        pen.pressure = max(0, min(1024, int(pressure * 1024)))
        pen.tiltX = max(-90, min(90, int(tilt_x)))
        pen.tiltY = max(-90, min(90, int(tilt_y)))
        if W.user32.InjectSyntheticPointerInput(self._pen_device, ctypes.byref(info), 1):
            return True
        self._log(f"No se pudo inyectar el lápiz (error {ctypes.get_last_error()}); se usará el ratón")
        self._pen_ok = False
        return False

    # ------------------------------------------------------------ limpieza

    def release_all(self) -> None:
        with self._lock:
            for button in list(self._buttons):
                self._send_mouse(_UP_FLAGS[button])
            self._buttons.clear()
            if self._pen_mouse_down:
                self._send_mouse(W.MOUSEEVENTF_LEFTUP)
                self._pen_mouse_down = False
            if self._pen_device:
                if self._pen_ok and (self._pen_down or self._pen_in_range):
                    self._pen_inject(P.PEN_LEAVE, self._last_pen_pos, 0.0, 0.0, 0.0)
                W.user32.DestroySyntheticPointerDevice(self._pen_device)
                self._pen_device = None
