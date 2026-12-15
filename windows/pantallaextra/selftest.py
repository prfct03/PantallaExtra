"""Comprobaciones automáticas para Windows (las usa GitHub Actions).

    python -m pantallaextra.selftest basico     estructuras, módulos, ffmpeg
    python -m pantallaextra.selftest captura    captura real con ddagrab y codificación
    python -m pantallaextra.selftest entrada    mover el ratón con SendInput
    python -m pantallaextra.selftest vdd        crear y quitar una pantalla virtual (Parsec VDD)

Cada orden sale con código 0 si todo salió bien.
"""

from __future__ import annotations

import ctypes
import importlib
import sys
import time

# Tamaños reales en Windows x64 (de los encabezados del SDK de Windows).
EXPECTED_SIZES = {
    "GUID": 16, "RECT": 16, "POINT": 8, "LUID": 8,
    "DISPLAY_DEVICEW": 840, "DEVMODEW": 220,
    "DXGI_OUTPUT_DESC": 96, "DXGI_ADAPTER_DESC": 304,
    "SP_DEVICE_INTERFACE_DATA": 32, "OVERLAPPED": 32,
    "MOUSEINPUT": 32, "KEYBDINPUT": 24, "HARDWAREINPUT": 8, "INPUT": 40,
    "POINTER_INFO": 96, "POINTER_PEN_INFO": 120, "POINTER_TOUCH_INFO": 144, "POINTER_TYPE_INFO": 152,
}

MODULES = [
    "pantallaextra.protocol", "pantallaextra.usbmux", "pantallaextra.flv", "pantallaextra.encoder",
    "pantallaextra.config", "pantallaextra.backends", "pantallaextra.session", "pantallaextra.manager",
    "pantallaextra.app", "pantallaextra.gui",
]
WINDOWS_MODULES = [
    "pantallaextra.win.winapi", "pantallaextra.win.displays", "pantallaextra.win.dxgi",
    "pantallaextra.win.vdd", "pantallaextra.win.virtual_display", "pantallaextra.win.inputinj",
]


def log(msg: str) -> None:
    print(msg, flush=True)


def check_basico() -> bool:
    ok = True
    from .win import winapi as W

    if ctypes.sizeof(ctypes.c_void_p) == 8:
        for name, size in EXPECTED_SIZES.items():
            real = ctypes.sizeof(getattr(W, name))
            if real != size:
                log(f"FALLA tamaño {name}: {real} (esperado {size})")
                ok = False
        if ok:
            log(f"OK  {len(EXPECTED_SIZES)} estructuras con el tamaño correcto")

    # Campos dentro de uniones anónimas: se usan como en C (dm.dmPosition, inp.mi…).
    dm = W.DEVMODEW()
    inp = W.INPUT()
    pti = W.POINTER_TYPE_INFO()
    try:
        offsets = (ctypes.addressof(dm.dmPosition) - ctypes.addressof(dm),
                   ctypes.addressof(inp.mi) - ctypes.addressof(inp),
                   ctypes.addressof(pti.penInfo) - ctypes.addressof(pti))
        if offsets != (76, 8, 8):
            log(f"FALLA posición de campos en uniones: {offsets} (esperado (76, 8, 8))")
            ok = False
        else:
            log("OK  campos de uniones anónimas (dmPosition, mi, penInfo)")
    except AttributeError as e:
        log(f"FALLA campo de unión anónima: {e}")
        ok = False

    mods = MODULES + (WINDOWS_MODULES if sys.platform == "win32" else [])
    imported = 0
    for m in mods:
        try:
            importlib.import_module(m)
            imported += 1
        except Exception as e:  # noqa: BLE001
            log(f"FALLA importar {m}: {type(e).__name__}: {e}")
            ok = False
    if imported == len(mods):
        log(f"OK  {len(mods)} módulos importados")

    if sys.platform == "win32":
        log(f"    puntero sintético (lápiz): {getattr(W, 'HAS_SYNTHETIC_POINTER', False)}")

    from .encoder import find_ffmpeg, probe_encoders

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        log("FALLA no se encontró ffmpeg")
        return False
    found = probe_encoders(ffmpeg, log)
    log(f"OK  ffmpeg {ffmpeg} — codificadores que funcionan: {', '.join(sorted(found)) or 'ninguno'}")
    if not ({"libx264", "libx265"} & found):
        log("FALLA ffmpeg no tiene libx264 ni libx265")
        ok = False
    return ok


def _list_screens() -> None:
    from .win import displays, dxgi

    for m in displays.list_monitors(include_detached=True):
        log(f"    pantalla {m.label()} adjunta={m.attached} id={m.monitor_id}")
    for o in dxgi.list_outputs():
        log(f"    DXGI adaptador {o.adapter_index} ({o.adapter_name}) salida {o.output_index}: "
            f"{o.device_name} {o.width}x{o.height} en ({o.x},{o.y})")


def _capture_from(device_name: str | None, seconds: float = 3.0) -> bool:
    from .encoder import CaptureSource, Encoder, StreamParams, find_ffmpeg
    from .flv import VideoFrame
    from .win import dxgi

    outs = dxgi.list_outputs()
    out = dxgi.find_output(device_name) if device_name else (outs[0] if outs else None)
    if out is None:
        log(f"FALLA no hay salida DXGI para {device_name or 'ninguna pantalla'}")
        return False
    w, h = out.width - out.width % 2, out.height - out.height % 2
    params = StreamParams(width=w, height=h, fps=60, bitrate_kbps=20000)
    src = CaptureSource("ddagrab", out.adapter_index, out.output_index, rect=(out.x, out.y, w, h))
    enc = Encoder(find_ffmpeg() or "ffmpeg", src, params, lambda s: log("    " + s))
    try:
        cfg = enc.start()
        log(f"    {enc.pipeline.describe() if enc.pipeline else '?'}: {cfg.codec}, {len(cfg.parameter_sets)} conjuntos")
        frames = 0
        start = time.monotonic()
        for ev in enc.frames():
            if isinstance(ev, VideoFrame):
                frames += 1
            if time.monotonic() - start > seconds:
                break
        log(f"OK  captura de {out.device_name}: {frames} fotogramas en {seconds:.0f} s "
            "(una pantalla quieta manda pocos)")
        return frames > 0
    except Exception as e:  # noqa: BLE001
        log(f"FALLA captura: {type(e).__name__}: {e}")
        return False
    finally:
        enc.stop()


def check_captura() -> bool:
    _list_screens()
    return _capture_from(None)


def check_entrada() -> bool:
    from .backends import DisplayInfo
    from .win import displays
    from .win import winapi as W
    from .win.inputinj import WindowsInput
    from . import protocol as P

    mons = [m for m in displays.list_monitors() if m.attached]
    if not mons:
        log("FALLA no hay pantallas")
        return False
    m = mons[0]
    info = DisplayInfo(m.name, m.label(), m.x, m.y, m.width, m.height, m.refresh, None, False)
    inp = WindowsInput(lambda: info, lambda s: log("    " + s))
    ok = True
    for nx, ny in ((0.25, 0.25), (0.75, 0.6)):
        inp.mouse(P.MOUSE_MOVE, nx, ny)
        time.sleep(0.15)
        pt = W.POINT()
        W.user32.GetCursorPos(ctypes.byref(pt))
        want = (m.x + round(nx * (m.width - 1)), m.y + round(ny * (m.height - 1)))
        good = abs(pt.x - want[0]) <= 2 and abs(pt.y - want[1]) <= 2
        log(f"    ratón en ({pt.x},{pt.y}), esperado {want}: {'bien' if good else 'distinto'}")
        ok &= good
    inp.scroll(0, 50)
    inp.pen(P.PEN_HOVER, 0.5, 0.5, 0, 0, 0)
    inp.pen(P.PEN_DOWN, 0.5, 0.5, 0.5, 0, 0)
    inp.pen(P.PEN_MOVE, 0.52, 0.5, 0.6, 10, 0)
    inp.pen(P.PEN_UP, 0.52, 0.5, 0, 0, 0)
    inp.pen(P.PEN_LEAVE, 0.52, 0.5, 0, 0, 0)
    inp.release_all()
    log("OK  ratón movido con SendInput" if ok else "FALLA el ratón no quedó donde debía")
    return ok


def check_vdd() -> bool:
    from .win import displays
    from .win.vdd import ParsecVdd, VddError, driver_installed

    if not driver_installed():
        log("FALLA el controlador Parsec VDD no está instalado o no responde")
        return False
    vdd = ParsecVdd()
    ok = False
    index = None
    try:
        log(f"    versión del controlador: {vdd.version()}")
        before = {m.name for m in displays.list_monitors(include_detached=True) if m.is_parsec}
        index = vdd.add_display()
        log(f"    pantalla virtual creada, índice {index}")
        new = None
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and new is None:
            time.sleep(0.5)
            new = next((m for m in displays.list_monitors(include_detached=True)
                        if m.is_parsec and m.name not in before), None)
        if new is None:
            log("FALLA Windows no mostró la pantalla nueva")
            return False
        log(f"    Windows la ve como {new.name} (adjunta={new.attached})")
        if not new.attached:
            displays.extend_desktop()
            time.sleep(2)
            new = displays.find_monitor(new.name) or new
        modes = sorted(displays.available_modes(new.name))
        log(f"    {len(modes)} modos, p. ej. {modes[-5:]}")
        _list_screens()
        time.sleep(3)  # mantenerla viva unos segundos comprueba el ping
        still = displays.find_monitor(new.name)
        if still is None:
            log("FALLA la pantalla desapareció (¿no llega el ping?)")
            return False
        ok = _capture_from(new.name) if still.attached else True
        log("OK  pantalla virtual" if ok else "FALLA captura de la pantalla virtual")
        return ok
    except VddError as e:
        log(f"FALLA VDD: {e}")
        return False
    finally:
        if index is not None:
            try:
                vdd.remove_display(index)
                log("    pantalla virtual quitada")
            except VddError as e:
                log(f"    no se pudo quitar: {e}")
                ok = False
        vdd.close()


def main() -> int:
    from .app import enable_dpi_awareness

    enable_dpi_awareness()
    checks = {"basico": check_basico, "captura": check_captura, "entrada": check_entrada, "vdd": check_vdd}
    names = sys.argv[1:] or ["basico"]
    ok = True
    for n in names:
        if n not in checks:
            log(f"orden desconocida: {n} (usa {', '.join(checks)})")
            return 2
        if n != "basico" and sys.platform != "win32":
            log(f"{n}: solo en Windows")
            continue
        log(f"== {n}")
        try:
            ok &= checks[n]()
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            log(f"FALLA {n}: {type(e).__name__}: {e}")
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
