r"""PantallaExtra para Windows: usa tu iPad como segundo monitor.

Uso normal: abrir PantallaExtra.exe (ventana).
Opciones para diagnóstico:
  --consola           sin ventana, muestra el registro en la terminal
  --ip 192.168.1.20   conectar por Wi-Fi a esa IP
  --prueba            patrón de prueba en vez de la pantalla (sirve en cualquier sistema)
  --minimizado        abrir minimizado (para el inicio de Windows)
  --pantalla NOMBRE   "virtual" o una pantalla que ya existe (\\.\DISPLAY2)
"""

from __future__ import annotations

import argparse
import sys
import time


def _attach_console() -> None:
    """El .exe se compila sin consola; con --consola usamos la de la terminal que lo abrió."""
    if sys.platform != "win32" or sys.stdout is not None:
        return
    import ctypes

    if ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
        try:
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stderr = sys.stdout
        except OSError:
            pass


def main() -> int:
    # Paso con permisos de administrador (lo lanza el propio programa con el aviso de UAC).
    if len(sys.argv) == 3 and sys.argv[1] == "--registrar-modos":
        from .win.virtual_display import parse_modes_arg, write_modes_elevated

        return write_modes_elevated(parse_modes_arg(sys.argv[2]))

    parser = argparse.ArgumentParser(prog="PantallaExtra")
    parser.add_argument("--consola", action="store_true", help="sin ventana; registro en la terminal")
    parser.add_argument("--ip", help="conectar por Wi-Fi a esta IP")
    parser.add_argument("--prueba", action="store_true", help="usar patrón de prueba (sin USB ni pantalla real)")
    parser.add_argument("--fps", type=int, choices=(60, 120))
    parser.add_argument("--codec", choices=("auto", "hevc", "h264"))
    parser.add_argument("--pantalla", help='"virtual" o una pantalla existente, p. ej. \\\\.\\DISPLAY2')
    parser.add_argument("--minimizado", action="store_true", help="abrir la ventana minimizada (inicio de Windows)")
    parser.add_argument("--segundos", type=float, help="salir solo después de N segundos (pruebas)")
    args = parser.parse_args()

    from .app import Logger, build_manager, enable_dpi_awareness
    from .config import Settings

    enable_dpi_awareness()
    settings = Settings.load()
    if args.fps:
        settings.fps = args.fps
    if args.codec:
        settings.codec = args.codec
    if args.pantalla:
        settings.display = args.pantalla

    headless = args.consola or args.prueba or sys.platform != "win32"
    if not headless:
        from .gui import run_gui

        return run_gui(settings, minimized=args.minimizado)

    _attach_console()
    log = Logger(echo=True)

    def on_event(kind: str, state: str, details: dict) -> None:
        if kind == "session":
            extra = ""
            if state == "streaming" and details.get("fps"):
                extra = (f" — {details['width']}x{details['height']} {details['fps']} fps "
                         f"{details['mbps']} Mbps {details.get('encoder', '')}")
            log(f"[{state}] {details.get('text', '')}{extra}")
        elif kind in ("status", "manual-failed", "usb"):
            log(f"[{kind}] {state}")

    manager = build_manager(settings, log, on_event, test_mode=args.prueba)
    manager.start()
    if args.ip:
        manager.connect_ip(args.ip)
    log("Esperando al iPad… (Ctrl+C para salir)")
    end = time.monotonic() + args.segundos if args.segundos else None
    try:
        while end is None or time.monotonic() < end:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        manager.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
