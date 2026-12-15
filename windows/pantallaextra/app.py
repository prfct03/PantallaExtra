"""Arma las piezas (pantalla, entrada, gestor de conexión) según la plataforma."""

from __future__ import annotations

import sys
import threading
import time
from collections import deque
from typing import Callable

from .backends import DisplayHolder, RecordingInput, TestDisplayBackend
from .config import Settings, data_dir
from .encoder import find_ffmpeg
from .manager import ConnectionManager

EventFn = Callable[[str, str, dict], None]


class Logger:
    def __init__(self, echo: bool = False):
        self.echo = echo
        self.lines: deque[str] = deque(maxlen=500)
        self._lock = threading.Lock()
        self._listeners: list[Callable[[str], None]] = []
        try:
            self._file = open(data_dir() / "registro.txt", "w", encoding="utf-8")
        except OSError:
            self._file = None

    def add_listener(self, fn: Callable[[str], None]) -> None:
        self._listeners.append(fn)

    def __call__(self, msg: str) -> None:
        line = f"{time.strftime('%H:%M:%S')}  {msg}"
        with self._lock:
            self.lines.append(line)
            if self._file:
                self._file.write(line + "\n")
                self._file.flush()
        if self.echo and sys.stdout is not None:
            try:
                print(line, flush=True)
            except (OSError, ValueError):
                pass
        for fn in self._listeners:
            try:
                fn(line)
            except Exception:  # noqa: BLE001
                pass


def enable_dpi_awareness() -> None:
    """Coordenadas en píxeles reales en todas las pantallas (necesario para el toque)."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            pass


def build_manager(settings: Settings, log: Logger, on_event: EventFn, test_mode: bool = False,
                  status: Callable[[str], None] | None = None) -> ConnectionManager:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("No se encontró ffmpeg. Debe estar junto a PantallaExtra.exe (carpeta ffmpeg).")
    log(f"ffmpeg: {ffmpeg}")
    status = status or (lambda text: on_event("status", text, {}))

    if test_mode or sys.platform != "win32":
        def display_factory():
            return TestDisplayBackend(log)

        def input_factory(_display_provider):
            return RecordingInput(log=log)
    else:
        from .win.inputinj import WindowsInput
        from .win.virtual_display import ExistingDisplayBackend, VirtualDisplayBackend

        def display_factory():
            if settings.display and settings.display != "virtual":
                return ExistingDisplayBackend(settings.display, log)
            return VirtualDisplayBackend(log, status)

        def input_factory(display_provider):
            return WindowsInput(display_provider, log)

    holder = DisplayHolder(display_factory, log, keep_seconds=settings.keep_display_seconds)
    return ConnectionManager(settings, ffmpeg, holder, input_factory, log, on_event,
                             use_usb=not test_mode)
