"""Relaciona una pantalla de Windows (\\\\.\\DISPLAYn) con los índices DXGI.

ffmpeg/ddagrab elige la pantalla con dos números: el adaptador (GPU) y la
salida dentro de ese adaptador, en el orden de IDXGIFactory1::EnumAdapters.
Aquí recorremos ese mismo orden con COM a través de ctypes.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

from . import winapi as W

DXGI_ERROR_NOT_FOUND = ctypes.c_long(0x887A0002 - (1 << 32)).value
IID_IDXGIFactory1 = W.GUID.from_string("{770aae78-f26f-4dba-a829-253c83d1b387}")

# Posiciones en las tablas de métodos (vtables)
_RELEASE = 2
_FACTORY_ENUM_ADAPTERS = 7
_ADAPTER_ENUM_OUTPUTS = 7
_ADAPTER_GET_DESC = 8
_OUTPUT_GET_DESC = 7


@dataclass
class DxgiOutput:
    adapter_index: int
    output_index: int
    adapter_name: str
    device_name: str
    x: int
    y: int
    width: int
    height: int
    attached: bool


def _method(obj: ctypes.c_void_p, index: int, *argtypes):  # noqa: ANN202
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)  # type: ignore[attr-defined]
    return proto(vtbl[index])


def _release(obj: ctypes.c_void_p) -> None:
    if obj:
        vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[_RELEASE])(obj)  # type: ignore[attr-defined]


def list_outputs() -> list[DxgiOutput]:
    dxgi = ctypes.WinDLL("dxgi")  # type: ignore[attr-defined]
    create = dxgi.CreateDXGIFactory1
    create.argtypes = [ctypes.POINTER(W.GUID), ctypes.POINTER(ctypes.c_void_p)]
    create.restype = ctypes.c_long
    factory = ctypes.c_void_p()
    hr = create(ctypes.byref(IID_IDXGIFactory1), ctypes.byref(factory))
    if hr < 0:
        raise OSError(f"CreateDXGIFactory1 falló (0x{hr & 0xFFFFFFFF:08X})")
    outputs: list[DxgiOutput] = []
    try:
        enum_adapters = _method(factory, _FACTORY_ENUM_ADAPTERS, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))
        ai = 0
        while True:
            adapter = ctypes.c_void_p()
            hr = enum_adapters(factory, ai, ctypes.byref(adapter))
            if hr == DXGI_ERROR_NOT_FOUND or hr < 0:
                break
            try:
                adesc = W.DXGI_ADAPTER_DESC()
                _method(adapter, _ADAPTER_GET_DESC, ctypes.POINTER(W.DXGI_ADAPTER_DESC))(adapter, ctypes.byref(adesc))
                enum_outputs = _method(adapter, _ADAPTER_ENUM_OUTPUTS, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))
                oi = 0
                while True:
                    output = ctypes.c_void_p()
                    hr = enum_outputs(adapter, oi, ctypes.byref(output))
                    if hr == DXGI_ERROR_NOT_FOUND or hr < 0:
                        break
                    try:
                        odesc = W.DXGI_OUTPUT_DESC()
                        _method(output, _OUTPUT_GET_DESC, ctypes.POINTER(W.DXGI_OUTPUT_DESC))(output, ctypes.byref(odesc))
                        r = odesc.DesktopCoordinates
                        outputs.append(DxgiOutput(
                            adapter_index=ai, output_index=oi,
                            adapter_name=W.wstr(adesc.Description),
                            device_name=W.wstr(odesc.DeviceName),
                            x=r.left, y=r.top, width=r.right - r.left, height=r.bottom - r.top,
                            attached=bool(odesc.AttachedToDesktop),
                        ))
                    finally:
                        _release(output)
                    oi += 1
            finally:
                _release(adapter)
            ai += 1
    finally:
        _release(factory)
    return outputs


def find_output(device_name: str) -> DxgiOutput | None:
    for out in list_outputs():
        if out.device_name.lower() == device_name.lower():
            return out
    return None
