"""Listar pantallas de Windows, cambiar su resolución y extender el escritorio."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

from . import winapi as W


@dataclass
class Monitor:
    name: str            # \\.\DISPLAY3
    adapter: str         # nombre del adaptador ("Parsec Virtual Display Adapter", "NVIDIA ...")
    monitor_id: str      # MONITOR\PSCCDD0\{...}
    monitor_name: str    # "ParsecVDA", "Generic PnP Monitor"…
    attached: bool
    primary: bool
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    refresh: int = 0

    @property
    def is_parsec(self) -> bool:
        return "PSCCDD0" in self.monitor_id.upper()

    def label(self) -> str:
        kind = "virtual (Parsec)" if self.is_parsec else self.monitor_name or self.adapter
        main = ", principal" if self.primary else ""
        return f"{self.name.replace(chr(92) * 2 + '.' + chr(92), '')} — {self.width}x{self.height} {kind}{main}"


def _devmode() -> W.DEVMODEW:
    dm = W.DEVMODEW()
    dm.dmSize = ctypes.sizeof(W.DEVMODEW)
    return dm


def current_mode(name: str) -> W.DEVMODEW | None:
    dm = _devmode()
    if not W.user32.EnumDisplaySettingsExW(name, W.ENUM_CURRENT_SETTINGS, ctypes.byref(dm), 0):
        return None
    return dm


def list_monitors(include_detached: bool = False) -> list[Monitor]:
    result: list[Monitor] = []
    i = 0
    while True:
        dd = W.DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(W.DISPLAY_DEVICEW)
        if not W.user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        i += 1
        name = W.wstr(dd.DeviceName)
        attached = bool(dd.StateFlags & W.DISPLAY_DEVICE_ATTACHED_TO_DESKTOP)
        mon = W.DISPLAY_DEVICEW()
        mon.cb = ctypes.sizeof(W.DISPLAY_DEVICEW)
        has_monitor = bool(W.user32.EnumDisplayDevicesW(name, 0, ctypes.byref(mon), 0))
        if not has_monitor and not attached:
            continue
        m = Monitor(
            name=name,
            adapter=W.wstr(dd.DeviceString),
            monitor_id=W.wstr(mon.DeviceID) if has_monitor else "",
            monitor_name=W.wstr(mon.DeviceString) if has_monitor else "",
            attached=attached,
            primary=bool(dd.StateFlags & W.DISPLAY_DEVICE_PRIMARY_DEVICE),
        )
        if attached:
            dm = current_mode(name)
            if dm is not None:
                m.x, m.y = dm.dmPosition.x, dm.dmPosition.y
                m.width, m.height = dm.dmPelsWidth, dm.dmPelsHeight
                m.refresh = dm.dmDisplayFrequency
        if attached or include_detached:
            result.append(m)
    return result


def find_monitor(name: str) -> Monitor | None:
    for m in list_monitors(include_detached=True):
        if m.name.lower() == name.lower():
            return m
    return None


def available_modes(name: str) -> set[tuple[int, int, int]]:
    modes = set()
    i = 0
    while True:
        dm = _devmode()
        if not W.user32.EnumDisplaySettingsW(name, i, ctypes.byref(dm)):
            break
        modes.add((dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency))
        i += 1
    return modes


def set_mode(name: str, width: int, height: int, refresh: int | None = None) -> bool:
    dm = _devmode()
    dm.dmPelsWidth = width
    dm.dmPelsHeight = height
    dm.dmFields = W.DM_PELSWIDTH | W.DM_PELSHEIGHT
    if refresh:
        dm.dmDisplayFrequency = refresh
        dm.dmFields |= W.DM_DISPLAYFREQUENCY
    r = W.user32.ChangeDisplaySettingsExW(name, ctypes.byref(dm), None, W.CDS_UPDATEREGISTRY, None)
    return r == W.DISP_CHANGE_SUCCESSFUL


def extend_desktop() -> bool:
    """Pone todas las pantallas en modo "Extender" (como Win+P > Extender)."""
    r = W.user32.SetDisplayConfig(0, None, 0, None, W.SDC_APPLY | W.SDC_TOPOLOGY_EXTEND)
    return r == 0
