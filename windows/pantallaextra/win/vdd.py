"""Control del controlador de pantallas virtuales de Parsec (Parsec VDD).

Basado en la documentación pública de https://github.com/nomi-san/parsec-vdd
(core/parsec-vdd.h y docs/PARSEC_VDD_RE.md):
- Se abre la interfaz del adaptador {00b41627-04c4-429e-a26e-0265cf50c8fa}.
- IOCTL ADD crea un monitor y devuelve su índice; REMOVE lo quita.
- Hay que mandar UPDATE (ping) cada ~100 ms; si no, el controlador quita los
  monitores ~1 s después. Así, si este programa se cierra o falla, la
  pantalla virtual desaparece sola.
- No hace falta ser administrador para estas operaciones.
"""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

from . import winapi as W

ADAPTER_GUID = "{00b41627-04c4-429e-a26e-0265cf50c8fa}"
HARDWARE_ID = "Root\\Parsec\\VDA"
DRIVER_URL = "https://builds.parsec.app/vdd/parsec-vdd-0.45.0.0.exe"

IOCTL_ADD = 0x0022E004
IOCTL_REMOVE = 0x0022A008
IOCTL_UPDATE = 0x0022A00C
IOCTL_VERSION = 0x0022E010


class VddError(Exception):
    pass


class VddNotInstalled(VddError):
    pass


class ParsecVdd:
    def __init__(self) -> None:
        self.handle = self._open()
        self._alive = threading.Event()
        self._ping_thread: threading.Thread | None = None

    # ------------------------------------------------------------ apertura

    @staticmethod
    def _open() -> int:
        guid = W.GUID.from_string(ADAPTER_GUID)
        devinfo = W.setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None,
                                                  W.DIGCF_PRESENT | W.DIGCF_DEVICEINTERFACE)
        if not devinfo or devinfo == W.INVALID_HANDLE_VALUE:
            raise VddNotInstalled("No se encontró el controlador Parsec VDD")
        try:
            i = 0
            while True:
                iface = W.SP_DEVICE_INTERFACE_DATA()
                iface.cbSize = ctypes.sizeof(W.SP_DEVICE_INTERFACE_DATA)
                if not W.setupapi.SetupDiEnumDeviceInterfaces(devinfo, None, ctypes.byref(guid), i,
                                                              ctypes.byref(iface)):
                    break
                i += 1
                needed = wintypes.DWORD(0)
                W.setupapi.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(iface), None, 0,
                                                            ctypes.byref(needed), None)
                if needed.value == 0:
                    continue
                buf = ctypes.create_string_buffer(needed.value + 4)
                # cbSize de SP_DEVICE_INTERFACE_DETAIL_DATA_W: 8 en 64 bits, 6 en 32 bits
                ctypes.c_uint32.from_buffer(buf).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
                if not W.setupapi.SetupDiGetDeviceInterfaceDetailW(devinfo, ctypes.byref(iface), buf, needed,
                                                                   ctypes.byref(needed), None):
                    continue
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                handle = W.kernel32.CreateFileW(
                    path,
                    W.GENERIC_READ | W.GENERIC_WRITE,
                    W.FILE_SHARE_READ | W.FILE_SHARE_WRITE,
                    None,
                    W.OPEN_EXISTING,
                    W.FILE_ATTRIBUTE_NORMAL | W.FILE_FLAG_NO_BUFFERING | W.FILE_FLAG_OVERLAPPED
                    | W.FILE_FLAG_WRITE_THROUGH,
                    None,
                )
                if handle and handle != W.INVALID_HANDLE_VALUE:
                    return handle
        finally:
            W.setupapi.SetupDiDestroyDeviceInfoList(devinfo)
        raise VddNotInstalled("No se pudo abrir el controlador Parsec VDD")

    def close(self) -> None:
        self.stop_keepalive()
        if self.handle:
            W.kernel32.CloseHandle(self.handle)
            self.handle = 0

    # ------------------------------------------------------------ IOCTL

    def _ioctl(self, code: int, data: bytes = b"", timeout_ms: int = 5000) -> int:
        inbuf = (ctypes.c_ubyte * 32)()
        if data:
            ctypes.memmove(inbuf, data, min(len(data), 32))
        out = wintypes.DWORD(0)
        transferred = wintypes.DWORD(0)
        ov = W.OVERLAPPED()
        ov.hEvent = W.kernel32.CreateEventW(None, True, False, None)
        try:
            W.kernel32.DeviceIoControl(self.handle, code, inbuf, 32, ctypes.byref(out), 4, None, ctypes.byref(ov))
            if not W.kernel32.GetOverlappedResultEx(self.handle, ctypes.byref(ov), ctypes.byref(transferred),
                                                    timeout_ms, False):
                # Cancelar y esperar de verdad antes de liberar los búferes.
                W.kernel32.CancelIoEx(self.handle, ctypes.byref(ov))
                W.kernel32.GetOverlappedResult(self.handle, ctypes.byref(ov), ctypes.byref(transferred), True)
                raise VddError(f"El controlador no respondió (IOCTL 0x{code:X})")
            return out.value
        finally:
            if ov.hEvent:
                W.kernel32.CloseHandle(ov.hEvent)

    def version(self) -> int:
        return self._ioctl(IOCTL_VERSION, timeout_ms=1000)

    def update(self) -> None:
        self._ioctl(IOCTL_UPDATE, timeout_ms=1000)

    def add_display(self) -> int:
        self.start_keepalive()
        # ADD/REMOVE seguidos esperan ~3 s dentro del controlador: tiempo de espera amplio.
        index = self._ioctl(IOCTL_ADD, timeout_ms=8000)
        self.update()
        if index >= 16:
            raise VddError(f"índice de pantalla inválido ({index})")
        return index

    def remove_display(self, index: int) -> None:
        # Índice de 16 bits en big-endian en los bytes 0-1 del búfer (como parsec-vdd.h).
        data = bytes([(index >> 8) & 0xFF, index & 0xFF])
        self._ioctl(IOCTL_REMOVE, data, timeout_ms=8000)
        self.update()

    # ------------------------------------------------------------ ping

    def start_keepalive(self) -> None:
        if self._ping_thread and self._ping_thread.is_alive():
            return
        self._alive.set()
        self._ping_thread = threading.Thread(target=self._keepalive, daemon=True, name="vdd-keepalive")
        self._ping_thread.start()

    def stop_keepalive(self) -> None:
        self._alive.clear()
        if self._ping_thread:
            self._ping_thread.join(timeout=1)
            self._ping_thread = None

    def _keepalive(self) -> None:
        while self._alive.is_set():
            try:
                self.update()
            except VddError:
                pass
            time.sleep(0.1)


def driver_installed() -> bool:
    """True si el controlador está instalado y su interfaz se puede abrir."""
    try:
        handle = ParsecVdd._open()
    except VddError:
        return False
    W.kernel32.CloseHandle(handle)
    return True
