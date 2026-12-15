"""Interfaces de pantalla y de entrada (ratón/lápiz), con versiones de prueba.

Las versiones reales para Windows están en pantallaextra/win/.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .encoder import CaptureSource

LogFn = Callable[[str], None]


@dataclass
class DisplayInfo:
    name: str                 # p. ej. "\\\\.\\DISPLAY3"
    label: str                # texto para mostrar
    x: int
    y: int
    width: int
    height: int
    refresh: int
    capture: CaptureSource
    virtual: bool = False


class NeedsAdmin(Exception):
    """Hace falta un paso con permisos de administrador (se pide con UAC)."""


class DisplayError(Exception):
    pass


class DisplayBackend(Protocol):
    def acquire(self, width: int, height: int, fps: int) -> DisplayInfo: ...
    def release(self) -> None: ...
    def refresh(self) -> DisplayInfo | None: ...


class InputSink(Protocol):
    def mouse(self, action: int, x: float, y: float) -> None: ...
    def scroll(self, dx: float, dy: float) -> None: ...
    def pen(self, phase: int, x: float, y: float, pressure: float, tilt_x: float, tilt_y: float) -> None: ...
    def release_all(self) -> None: ...


class DisplayHolder:
    """Mantiene la pantalla entre reconexiones cortas.

    Al desconectarse el iPad, la pantalla virtual no se quita de inmediato:
    espera `keep_seconds` por si vuelve (p. ej. al cambiar de USB a Wi-Fi o
    al salir un momento de la app). Así las ventanas no saltan de pantalla.
    """

    def __init__(self, backend_factory: Callable[[], DisplayBackend], log: LogFn, keep_seconds: float = 10):
        self._factory = backend_factory
        self._log = log
        self.keep_seconds = keep_seconds
        self._backend: DisplayBackend | None = None
        self._info: DisplayInfo | None = None
        self._mode: tuple[int, int, int] | None = None
        self._lock = threading.RLock()
        self._release_timer: threading.Timer | None = None

    def acquire(self, width: int, height: int, fps: int) -> DisplayInfo:
        with self._lock:
            if self._release_timer:
                self._release_timer.cancel()
                self._release_timer = None
            if self._backend and self._info and self._mode == (width, height, fps):
                info = self._backend.refresh() or self._info
                self._info = info
                return info
            self._release_now()
            backend = self._factory()
            info = backend.acquire(width, height, fps)
            self._backend, self._info, self._mode = backend, info, (width, height, fps)
            return info

    def refresh(self) -> DisplayInfo | None:
        with self._lock:
            if not self._backend:
                return None
            info = self._backend.refresh()
            if info:
                self._info = info
            return self._info

    def release_later(self) -> None:
        with self._lock:
            if not self._backend:
                return
            if self._release_timer:
                self._release_timer.cancel()
            self._release_timer = threading.Timer(self.keep_seconds, self.release_now)
            self._release_timer.daemon = True
            self._release_timer.start()

    def release_now(self) -> None:
        with self._lock:
            if self._release_timer:
                self._release_timer.cancel()
                self._release_timer = None
            self._release_now()

    def _release_now(self) -> None:
        if self._backend:
            try:
                self._backend.release()
            except Exception as e:  # noqa: BLE001
                self._log(f"Error al quitar la pantalla: {e}")
        self._backend = None
        self._info = None
        self._mode = None


# --------------------------------------------------------------------------- pruebas


class TestDisplayBackend:
    """Pantalla falsa: ffmpeg genera un patrón de prueba. Para probar sin Windows."""

    def __init__(self, log: LogFn):
        self._log = log
        self._info: DisplayInfo | None = None

    def acquire(self, width: int, height: int, fps: int) -> DisplayInfo:
        self._log(f"[prueba] pantalla de {width}x{height} a {fps} Hz")
        self._info = DisplayInfo("test", "Patrón de prueba", 0, 0, width, height, fps,
                                 CaptureSource(kind="test"), virtual=True)
        return self._info

    def release(self) -> None:
        self._log("[prueba] pantalla liberada")
        self._info = None

    def refresh(self) -> DisplayInfo | None:
        return self._info


@dataclass
class RecordingInput:
    """Registra la entrada recibida (para pruebas)."""

    log: LogFn | None = None
    events: list[tuple] = field(default_factory=list)

    def _add(self, *ev) -> None:
        self.events.append((time.monotonic(), *ev))
        if self.log:
            self.log(f"[entrada] {ev}")

    def mouse(self, action: int, x: float, y: float) -> None:
        self._add("mouse", action, round(x, 4), round(y, 4))

    def scroll(self, dx: float, dy: float) -> None:
        self._add("scroll", round(dx, 2), round(dy, 2))

    def pen(self, phase: int, x: float, y: float, pressure: float, tilt_x: float, tilt_y: float) -> None:
        self._add("pen", phase, round(x, 4), round(y, 4), round(pressure, 3))

    def release_all(self) -> None:
        self._add("release_all")
