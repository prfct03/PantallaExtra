"""Busca el iPad (USB primero, luego Wi-Fi) y mantiene una sesión activa."""

from __future__ import annotations

import socket
import threading
import time
from typing import Callable

from . import protocol as P
from . import usbmux
from .backends import DisplayHolder, InputSink
from .config import Settings
from .session import InputFactory, Session

LogFn = Callable[[str], None]
EventFn = Callable[[str, str, dict], None]


class WifiBrowser:
    """Encuentra iPads con la app abierta en la red local (Bonjour/mDNS)."""

    def __init__(self, log: LogFn):
        self._log = log
        self._services: dict[str, tuple[str, int, str]] = {}
        self._lock = threading.Lock()
        self._zc = None
        try:
            from zeroconf import ServiceBrowser, Zeroconf  # type: ignore

            self._zc = Zeroconf()
            self._browser = ServiceBrowser(self._zc, P.SERVICE_TYPE, handlers=[self._on_change])
        except Exception as e:  # noqa: BLE001
            self._log(f"Búsqueda por Wi-Fi no disponible: {e}")

    def _on_change(self, zeroconf, service_type, name, state_change) -> None:  # noqa: ANN001
        if state_change.name == "Removed":
            with self._lock:
                self._services.pop(name, None)
            return
        threading.Thread(target=self._resolve, args=(zeroconf, service_type, name), daemon=True).start()

    def _resolve(self, zeroconf, service_type, name) -> None:  # noqa: ANN001
        try:
            info = zeroconf.get_service_info(service_type, name, timeout=3000)
        except Exception:  # noqa: BLE001
            return
        if not info:
            return
        addrs = [a for a in info.parsed_addresses() if ":" not in a] or info.parsed_addresses()
        if addrs:
            label = name.split("." + service_type)[0].split("._")[0]
            with self._lock:
                self._services[name] = (addrs[0], int(info.port), label)

    def services(self) -> list[tuple[str, int, str]]:
        with self._lock:
            return list(self._services.values())

    def close(self) -> None:
        if self._zc:
            try:
                self._zc.close()
            except Exception:  # noqa: BLE001
                pass


class ConnectionManager:
    POLL_INTERVAL = 1.0

    def __init__(
        self,
        settings: Settings,
        ffmpeg: str,
        displays: DisplayHolder,
        input_factory: InputFactory,
        log: LogFn,
        on_event: EventFn,
        use_usb: bool = True,
    ):
        self.settings = settings
        self.ffmpeg = ffmpeg
        self.displays = displays
        self.input_factory = input_factory
        self.log = log
        self.on_event = on_event
        self.use_usb = use_usb
        self.session: Session | None = None
        self.paused = False
        self.usb_available: bool | None = None
        self.usb_devices: list[usbmux.Device] = []
        self._manual_target: tuple[str, int] | None = None
        self._last_pipeline = None
        self._retry_after = 0.0
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self.wifi = WifiBrowser(log) if settings.allow_wifi else None
        self._thread = threading.Thread(target=self._loop, daemon=True, name="manager")

    def start(self) -> None:
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        self.disconnect(pause=True)
        self.displays.release_now()
        if self.wifi:
            self.wifi.close()

    def disconnect(self, pause: bool = True) -> None:
        """Corta la sesión. Con pause=True no se reconecta solo hasta llamar resume()."""
        with self._lock:
            self.paused = pause
            s = self.session
        if s:
            s.stop()

    def resume(self) -> None:
        self.paused = False
        self._wake.set()

    def connect_ip(self, host: str, port: int = P.PORT) -> None:
        self._manual_target = (host, port)
        self.paused = False
        self._wake.set()

    # ------------------------------------------------------------------ bucle

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001
                self.log(f"Error buscando el iPad: {e!r}")
            self._wake.wait(self.POLL_INTERVAL)
            self._wake.clear()

    def _tick(self) -> None:
        active = self.session if (self.session and self.session.alive) else None
        if active is None and self.session is not None:
            self.session = None

        usb_devices = self._scan_usb()
        if self.paused:
            return
        if self.settings.allow_wifi and self.wifi is None:
            self.wifi = WifiBrowser(self.log)

        if active is None:
            if time.monotonic() < self._retry_after:
                return
            sock, transport = self._try_usb(usb_devices)
            if sock is None:
                sock, transport = self._try_manual()
            if sock is None and self.wifi and self.settings.allow_wifi:
                sock, transport = self._try_wifi()
            if sock is not None:
                self._start_session(sock, transport)
        elif active.transport != "USB" and usb_devices:
            # Ya hay sesión por Wi-Fi, pero apareció el cable: cambiamos a USB.
            sock, transport = self._try_usb(usb_devices)
            if sock is not None:
                self.log("Cable USB detectado: cambiando de Wi-Fi a USB")
                active.stop()
                active.thread.join(timeout=5)
                self._start_session(sock, transport)

    def _scan_usb(self) -> list[usbmux.Device]:
        if not self.use_usb:
            return []
        try:
            devices = [d for d in usbmux.list_devices() if d.is_usb]
            if self.usb_available is not True:
                self.usb_available = True
                self.on_event("usb", "ok", {})
        except usbmux.UsbmuxUnavailable:
            devices = []
            if self.usb_available is not False:
                self.usb_available = False
                self.on_event("usb", "missing", {})
        except usbmux.UsbmuxError as e:
            self.log(f"usbmuxd: {e}")
            devices = []
        if [d.device_id for d in devices] != [d.device_id for d in self.usb_devices]:
            self.on_event("usb-devices", str(len(devices)), {})
        self.usb_devices = devices
        return devices

    def _try_usb(self, devices: list[usbmux.Device]):
        for dev in devices:
            try:
                return usbmux.connect(dev.device_id, P.PORT), "USB"
            except usbmux.ConnectionRefused:
                continue  # el iPad está conectado pero la app no está abierta
            except usbmux.UsbmuxError as e:
                self.log(f"USB: {e}")
        return None, None

    def _try_manual(self):
        if not self._manual_target:
            return None, None
        host, port = self._manual_target
        self._manual_target = None
        try:
            return socket.create_connection((host, port), timeout=3), "Wi-Fi"
        except OSError as e:
            self.log(f"No se pudo conectar a {host}: {e}")
            self.on_event("manual-failed", f"No se pudo conectar a {host}", {})
            return None, None

    def _try_wifi(self):
        for host, port, label in self.wifi.services() if self.wifi else []:
            try:
                return socket.create_connection((host, port), timeout=2), "Wi-Fi"
            except OSError:
                continue
        return None, None

    def _start_session(self, sock: socket.socket, transport: str) -> None:
        def on_update(state: str, text: str, details: dict) -> None:
            if session.pipeline:
                self._last_pipeline = session.pipeline
            self.on_event("session", state, {"text": text, **details})
            if state == "error":
                self._retry_after = time.monotonic() + 5  # no reintentar en bucle tras un error
            if state in ("ended", "error"):
                self._wake.set()

        session = Session(
            sock, transport, self.settings, self.displays, self.input_factory,
            self.ffmpeg, self.log, on_update, preferred_pipeline=self._last_pipeline,
        )
        with self._lock:
            self.session = session
        session.start()
