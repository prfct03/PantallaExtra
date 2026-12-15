"""Pantalla para el iPad: virtual (Parsec VDD) o una pantalla existente."""

from __future__ import annotations

import base64
import subprocess
import time
import winreg
from typing import Callable

from ..backends import DisplayError, DisplayInfo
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


def _elevated_powershell(script: str, timeout: float = 180) -> bool:
    """Ejecuta un script de PowerShell como administrador (aparece el aviso de UAC)."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    outer = (
        "Start-Process -FilePath powershell.exe -Verb RunAs -Wait -WindowStyle Hidden "
        f"-ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand','{encoded}'"
    )
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", outer],
            capture_output=True, timeout=timeout, creationflags=0x08000000,
        )
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install_modes(wanted: list[tuple[int, int, int]], log: LogFn) -> bool:
    """Registra modos en el controlador y lo reinicia (pide permiso de administrador)."""
    current = registry_modes()
    free = [s for s in range(5) if s not in current]
    # Las ranuras 2-4 las puede reescribir la app de Parsec: preferimos 0 y 1.
    preferred = [s for s in (0, 1) if s in free] + [s for s in free if s not in (0, 1)] + [0, 1]
    lines = ["$ErrorActionPreference = 'Stop'"]
    used = []
    for (w, h, hz), slot in zip(wanted, preferred):
        used.append(slot)
        key = f"HKLM:\\SOFTWARE\\Parsec\\vdd\\{slot}"
        lines += [
            f"New-Item -Path '{key}' -Force | Out-Null",
            f"New-ItemProperty -Path '{key}' -Name width -PropertyType DWord -Value {w} -Force | Out-Null",
            f"New-ItemProperty -Path '{key}' -Name height -PropertyType DWord -Value {h} -Force | Out-Null",
            f"New-ItemProperty -Path '{key}' -Name hz -PropertyType DWord -Value {hz} -Force | Out-Null",
        ]
    lines += [
        "$dev = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
        "Where-Object { $_.HardwareID -contains 'Root\\Parsec\\VDA' }",
        "if ($dev) { $dev | Disable-PnpDevice -Confirm:$false; Start-Sleep -Seconds 2; "
        "$dev | Enable-PnpDevice -Confirm:$false }",
    ]
    log(f"Registrando modos {wanted} en las ranuras {used} del controlador (con permiso de administrador)")
    _elevated_powershell("\n".join(lines))
    after = set(registry_modes().values())
    ok = all(m in after for m in wanted)
    if ok:
        time.sleep(2)  # el adaptador se está reiniciando
    return ok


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
