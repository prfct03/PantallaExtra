"""Pantalla para el iPad: virtual (Parsec VDD) o una pantalla existente."""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import time
import winreg
from pathlib import Path
from typing import Callable

from ..backends import DisplayError, DisplayInfo
from ..config import APP_VERSION, data_dir
from ..encoder import CaptureSource
from . import displays, dxgi
from .vdd import DRIVER_URL, ParsecVdd, VddError, VddNotInstalled

LogFn = Callable[[str], None]

# Modos que el controlador trae de fábrica (docs/PARSEC_VDD_SPECS.md); todos admiten 60 Hz.
PRESET_MODES = [
    (4096, 2160), (3840, 2160), (3840, 1600), (3840, 1080), (3440, 1440), (3240, 2160),
    (3200, 1800), (3000, 2000), (2880, 1800), (2880, 1620), (2736, 1824), (2560, 1600),
    (2560, 1440), (2560, 1080), (2496, 1664), (2256, 1504), (2048, 1152), (1920, 1200),
    (1920, 1080), (1800, 1200), (1680, 1050), (1600, 1200), (1600, 900), (1440, 900),
    (1366, 768), (1280, 800), (1280, 720),
]
_REG_BASE = r"SOFTWARE\Parsec\vdd"
_declined: set[tuple[int, int]] = set()   # resoluciones cuyo permiso se rechazó (no volver a preguntar)


def registry_modes() -> dict[int, tuple[int, int, int]]:
    """Modos personalizados registrados (ranuras 0 a 4)."""
    modes = {}
    for slot in range(5):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{_REG_BASE}\\{slot}", 0,
                                winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
                w = int(winreg.QueryValueEx(k, "width")[0])
                h = int(winreg.QueryValueEx(k, "height")[0])
                hz = int(winreg.QueryValueEx(k, "hz")[0])
                if w and h:
                    modes[slot] = (w, h, hz)
        except OSError:
            continue
    return modes


# ------------------------------------------------------------ registrar resoluciones

_STATE_FILE = "modos.json"


def _declined_load() -> set[tuple[int, int]]:
    """Resoluciones que no se pudieron registrar (no volver a pedir permiso en cada inicio)."""
    try:
        data = json.loads((data_dir() / _STATE_FILE).read_text(encoding="utf-8"))
        if data.get("version") == APP_VERSION:
            return {tuple(x) for x in data.get("declined", [])}
    except (OSError, ValueError, TypeError):
        pass
    return set()


def _declined_save() -> None:
    try:
        (data_dir() / _STATE_FILE).write_text(
            json.dumps({"version": APP_VERSION, "declined": sorted(_declined)}), encoding="utf-8")
    except OSError:
        pass


_declined.update(_declined_load())


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32), ("fMask", ctypes.c_uint32), ("hwnd", ctypes.c_void_p),
        ("lpVerb", ctypes.c_wchar_p), ("lpFile", ctypes.c_wchar_p), ("lpParameters", ctypes.c_wchar_p),
        ("lpDirectory", ctypes.c_wchar_p), ("nShow", ctypes.c_int), ("hInstApp", ctypes.c_void_p),
        ("lpIDList", ctypes.c_void_p), ("lpClass", ctypes.c_wchar_p), ("hkeyClass", ctypes.c_void_p),
        ("dwHotKey", ctypes.c_uint32), ("hIcon", ctypes.c_void_p), ("hProcess", ctypes.c_void_p),
    ]


def _run_elevated(args: list[str], timeout: float = 120) -> bool:
    """Vuelve a abrir PantallaExtra como administrador (aviso de UAC) con `args` y espera."""
    if getattr(sys, "frozen", False):
        exe, params, cwd = sys.executable, args, None
    else:
        exe = sys.executable
        params = ["-m", "pantallaextra", *args]
        cwd = str(Path(__file__).resolve().parents[2])
    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040 | 0x00000400   # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = subprocess.list2cmdline(params)
    info.lpDirectory = cwd
    info.nShow = 0                           # SW_HIDE
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = ctypes.c_int
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    if not shell32.ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        return False                         # el usuario dijo "No" en el aviso de UAC
    try:
        kernel32.WaitForSingleObject(info.hProcess, int(timeout * 1000))
        code = ctypes.c_uint32(1)
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return code.value == 0
    finally:
        kernel32.CloseHandle(info.hProcess)


def _parsec_instance_ids() -> list[str]:
    """Identificadores de dispositivo del adaptador Parsec (para reiniciarlo con pnputil)."""
    try:
        r = subprocess.run(["pnputil", "/enum-devices", "/class", "Display"], capture_output=True,
                           text=True, errors="replace", timeout=30, creationflags=0x08000000)
    except (OSError, subprocess.TimeoutExpired):
        return []
    ids = []
    for block in r.stdout.split("\n\n"):
        lines = [ln.split(":", 1) for ln in block.splitlines() if ":" in ln]
        values = [v.strip() for _, v in lines]
        if any("Parsec" in v for v in values) and values:
            ids.append(values[0])            # la primera línea es el Instance ID
    return ids


def write_modes_elevated(spec: list[tuple[int, int, int, int]]) -> int:
    """(Proceso con permisos de administrador) escribe los modos y reinicia el adaptador.

    `spec` = [(ranura, ancho, alto, hz), …]. Devuelve el código de salida.
    """
    try:
        for slot, w, h, hz in spec:
            with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, f"{_REG_BASE}\\{slot}", 0,
                                    winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY) as k:
                winreg.SetValueEx(k, "width", 0, winreg.REG_DWORD, w)
                winreg.SetValueEx(k, "height", 0, winreg.REG_DWORD, h)
                winreg.SetValueEx(k, "hz", 0, winreg.REG_DWORD, hz)
    except OSError:
        return 2
    for dev in _parsec_instance_ids():
        try:
            r = subprocess.run(["pnputil", "/restart-device", dev], capture_output=True,
                               timeout=60, creationflags=0x08000000)
            if r.returncode != 0:
                subprocess.run(["pnputil", "/disable-device", dev], capture_output=True,
                               timeout=60, creationflags=0x08000000)
                time.sleep(2)
                subprocess.run(["pnputil", "/enable-device", dev], capture_output=True,
                               timeout=60, creationflags=0x08000000)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return 0


def install_modes(wanted: list[tuple[int, int, int]], log: LogFn) -> bool:
    """Registra modos en el controlador y lo reinicia (pide permiso de administrador)."""
    current = registry_modes()
    free = [s for s in range(5) if s not in current]
    # Las ranuras 2-4 las puede reescribir la app de Parsec: preferimos 0 y 1.
    preferred = [s for s in (0, 1) if s in free] + [s for s in free if s not in (0, 1)] + [0, 1]
    spec = [(slot, w, h, hz) for (w, h, hz), slot in zip(wanted, preferred)]
    log(f"Registrando modos {wanted} en las ranuras {[s[0] for s in spec]} del controlador "
        "(con permiso de administrador)")
    arg = ",".join(f"{slot}:{w}x{h}@{hz}" for slot, w, h, hz in spec)
    _run_elevated(["--registrar-modos", arg])
    after = set(registry_modes().values())
    ok = all(m in after for m in wanted)
    if ok:
        time.sleep(2)  # el adaptador se está reiniciando
    return ok


def parse_modes_arg(arg: str) -> list[tuple[int, int, int, int]]:
    spec = []
    for item in arg.split(","):
        slot, rest = item.split(":")
        size, hz = rest.split("@")
        w, h = size.split("x")
        spec.append((int(slot), int(w), int(h), int(hz)))
    return spec


def best_preset(width: int, height: int) -> tuple[int, int]:
    """El modo de fábrica más parecido en proporción, sin pasarse del tamaño del iPad."""
    target = width / height
    candidates = [(w, h) for (w, h) in PRESET_MODES if w <= width and h <= height] or PRESET_MODES[-1:]
    return min(candidates, key=lambda m: (round(abs(m[0] / m[1] - target), 2), -m[0] * m[1]))


def _display_info(mon: displays.Monitor, virtual: bool, label: str) -> DisplayInfo:
    out = None
    for _ in range(15):
        out = dxgi.find_output(mon.name)
        if out:
            break
        time.sleep(0.2)
    if not out:
        raise DisplayError(f"No se encontró {mon.name} para capturar (DXGI)")
    return DisplayInfo(
        name=mon.name, label=label, x=mon.x, y=mon.y, width=mon.width, height=mon.height,
        refresh=mon.refresh or 60, capture=CaptureSource("ddagrab", out.adapter_index, out.output_index,
                                                    rect=(mon.x, mon.y, mon.width, mon.height)),
        virtual=virtual,
    )


class VirtualDisplayBackend:
    """Crea una pantalla virtual con la resolución nativa del iPad."""

    def __init__(self, log: LogFn, status: Callable[[str], None]):
        self.log = log
        self.status = status
        self.vdd: ParsecVdd | None = None
        self.index: int | None = None
        self.name: str | None = None
        self._info: DisplayInfo | None = None

    def acquire(self, width: int, height: int, fps: int) -> DisplayInfo:
        target = (width, height)
        wanted = [(width, height, 60), (width, height, 120)]
        registered = set(registry_modes().values())
        presets = set(PRESET_MODES)
        if target in _declined:
            target = best_preset(width, height)
        elif target not in presets and not all(m in registered for m in wanted):
            self.status("Windows pedirá permiso de administrador para registrar la resolución del iPad "
                        "(solo la primera vez)…")
            if not install_modes(wanted, self.log):
                _declined.add(target)
                _declined_save()
                target = best_preset(width, height)
                self.log(f"No se registró la resolución nativa; se usará {target[0]}x{target[1]}")
                self.status(f"Usando {target[0]}x{target[1]} (no se registró la resolución nativa)")

        self.vdd = self._open_vdd()
        before = {m.name for m in displays.list_monitors(include_detached=True) if m.is_parsec}
        self.status("Conectando la pantalla virtual…")
        try:
            self.index = self.vdd.add_display()
        except VddError as e:
            self._close()
            raise DisplayError(f"No se pudo crear la pantalla virtual: {e}") from e
        self.log(f"Pantalla virtual creada (índice {self.index})")
        try:
            return self._setup(before, target, width, height, fps)
        except BaseException:
            # Si algo falla, quitar la pantalla: si no, cada reintento dejaría una más.
            self.release()
            raise

    def _setup(self, before: set[str], target: tuple[int, int], width: int, height: int,
               fps: int) -> DisplayInfo:
        mon = self._wait_new_monitor(before)
        if not mon.attached:
            self.log("La pantalla nueva no está en el escritorio: activando el modo Extender")
            displays.extend_desktop()
            mon = self._wait_attached(mon.name)
        self.name = mon.name

        refresh_order = [fps, 60] if fps != 60 else [60]
        modes = displays.available_modes(mon.name)
        chosen = None
        for hz in refresh_order:
            if (target[0], target[1], hz) in modes and displays.set_mode(mon.name, target[0], target[1], hz):
                chosen = (target[0], target[1], hz)
                break
        if chosen is None:
            fallback = best_preset(width, height)
            if displays.set_mode(mon.name, fallback[0], fallback[1], 60):
                chosen = (fallback[0], fallback[1], 60)
                self.log(f"La resolución {target} no está disponible; usando {fallback}")
        if chosen is None:
            self.log(f"No se pudo cambiar la resolución; se queda como está ({mon.width}x{mon.height})")
        time.sleep(0.3)
        mon = displays.find_monitor(mon.name) or mon
        self._info = _display_info(mon, True, "Pantalla virtual del iPad")
        return self._info

    def refresh(self) -> DisplayInfo | None:
        if not self.name or not self._info:
            return self._info
        mon = displays.find_monitor(self.name)
        if not mon or not mon.attached:
            return self._info
        old = self._info
        if (mon.x, mon.y, mon.width, mon.height) != (old.x, old.y, old.width, old.height):
            try:
                self._info = _display_info(mon, True, old.label)
            except DisplayError:
                pass
        return self._info

    def release(self) -> None:
        if self.vdd and self.index is not None:
            try:
                self.vdd.remove_display(self.index)
                self.log("Pantalla virtual quitada")
            except VddError as e:
                self.log(f"No se pudo quitar la pantalla virtual: {e}")
        self._close()

    # ------------------------------------------------------------ ayudantes

    def _close(self) -> None:
        if self.vdd:
            self.vdd.close()
        self.vdd = None
        self.index = None
        self.name = None

    def _open_vdd(self) -> ParsecVdd:
        deadline = time.monotonic() + 12
        while True:
            try:
                return ParsecVdd()
            except VddNotInstalled as e:
                if time.monotonic() > deadline:
                    raise DisplayError(
                        "Falta el controlador de pantalla virtual (Parsec VDD). Instálalo desde "
                        f"{DRIVER_URL} y vuelve a intentar."
                    ) from e
                time.sleep(0.5)  # puede estar reiniciándose tras registrar la resolución

    def _wait_new_monitor(self, before: set[str]) -> displays.Monitor:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            parsec = [m for m in displays.list_monitors(include_detached=True) if m.is_parsec]
            new = [m for m in parsec if m.name not in before]
            if new:
                return new[0]
            time.sleep(0.2)
        parsec = [m for m in displays.list_monitors(include_detached=True) if m.is_parsec]
        if len(parsec) == 1:
            return parsec[0]
        raise DisplayError("Windows no mostró la pantalla virtual nueva")

    def _wait_attached(self, name: str) -> displays.Monitor:
        deadline = time.monotonic() + 5
        mon = None
        while time.monotonic() < deadline:
            mon = displays.find_monitor(name)
            if mon and mon.attached:
                return mon
            time.sleep(0.2)
        raise DisplayError("La pantalla virtual no se pudo agregar al escritorio (prueba Win+P > Extender)")


class ExistingDisplayBackend:
    """Usa una pantalla que ya existe (por ejemplo, de otro controlador virtual)."""

    def __init__(self, name: str, log: LogFn):
        self.name = name
        self.log = log
        self._info: DisplayInfo | None = None

    def acquire(self, width: int, height: int, fps: int) -> DisplayInfo:
        mon = displays.find_monitor(self.name)
        if not mon or not mon.attached:
            raise DisplayError(f"La pantalla {self.name} no está activa")
        self._info = _display_info(mon, False, f"{mon.monitor_name or 'Pantalla'} ({self.name})")
        return self._info

    def refresh(self) -> DisplayInfo | None:
        mon = displays.find_monitor(self.name)
        if mon and mon.attached and self._info:
            old = self._info
            if (mon.x, mon.y, mon.width, mon.height) != (old.x, old.y, old.width, old.height):
                try:
                    self._info = _display_info(mon, False, old.label)
                except DisplayError:
                    pass
        return self._info

    def release(self) -> None:
        self._info = None
