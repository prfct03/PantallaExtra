"""iPad simulado para probar el programa de la PC sin un iPad.

Hace lo mismo que la app: escucha en el puerto 52020, manda el saludo,
recibe CONFIG y fotogramas, manda pings, toques y lápiz, y pide una imagen
completa a mitad de la prueba. Guarda el video recibido en Annex B para
comprobarlo con ffprobe.

    python tools/fake_ipad.py --segundos 6 --salida /tmp/recibido.h26x
"""

from __future__ import annotations

import argparse
import base64
import json
import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "windows"))
from pantallaextra import protocol as P  # noqa: E402
from pantallaextra.flv import length_prefixed_to_annexb  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--puerto", type=int, default=P.PORT)
    ap.add_argument("--ancho", type=int, default=1366)
    ap.add_argument("--alto", type=int, default=1024)
    ap.add_argument("--max-fps", type=int, default=120)
    ap.add_argument("--codecs", default="hevc,h264")
    ap.add_argument("--segundos", type=float, default=6)
    ap.add_argument("--salida", default="recibido.bin")
    ap.add_argument("--bonjour", action="store_true", help="anunciarse por mDNS como la app real")
    args = ap.parse_args()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", args.puerto))
    srv.listen(1)
    zc = None
    if args.bonjour:
        from zeroconf import ServiceInfo, Zeroconf

        zc = Zeroconf()
        zc.register_service(ServiceInfo(P.SERVICE_TYPE, "iPad simulado." + P.SERVICE_TYPE,
                                        addresses=[socket.inet_aton("127.0.0.1")], port=args.puerto))
    print(f"[ipad] esperando a la PC en el puerto {args.puerto}…", flush=True)
    conn, addr = srv.accept()
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    print(f"[ipad] conectado desde {addr}", flush=True)
    writer = P.MessageWriter(conn)
    writer.send_json(P.MSG_HELLO, {
        "name": "iPad simulado", "width": args.ancho, "height": args.alto, "scale": 2.0,
        "maxFps": args.max_fps, "codecs": args.codecs.split(","), "version": P.PROTOCOL_VERSION,
    })

    stop = threading.Event()
    rtts: list[float] = []
    stats = {"frames": 0, "keyframes": 0, "configs": 0, "bytes": 0, "statuses": []}
    out = bytearray()
    nal_length = 4
    first_frame_at = None
    t_start = time.monotonic()

    def sender() -> None:
        i = 0
        while not stop.is_set():
            writer.send(P.MSG_PING, P.U64.pack(time.monotonic_ns() // 1000))
            # un "toque" y un trazo de lápiz cada segundo
            writer.send(P.MSG_MOUSE, P.MOUSE.pack(P.MOUSE_MOVE, 0.25, 0.5))
            writer.send(P.MSG_MOUSE, P.MOUSE.pack(P.MOUSE_LEFT_DOWN, 0.25, 0.5))
            writer.send(P.MSG_MOUSE, P.MOUSE.pack(P.MOUSE_LEFT_UP, 0.25, 0.5))
            writer.send(P.MSG_SCROLL, P.SCROLL.pack(0.0, 12.5))
            writer.send(P.MSG_PEN, P.PEN.pack(P.PEN_DOWN, 0.5, 0.5, 0.7, 10.0, -5.0))
            writer.send(P.MSG_PEN, P.PEN.pack(P.PEN_UP, 0.5, 0.5, 0.0, 0.0, 0.0))
            i += 1
            if i == 3:
                print("[ipad] pidiendo imagen completa (keyframe)", flush=True)
                writer.send(P.MSG_KEYFRAME)
            stop.wait(1.0)

    threading.Thread(target=sender, daemon=True).start()
    conn.settimeout(15)
    try:
        while time.monotonic() - t_start < args.segundos + 10:
            t, payload = P.read_message(conn)
            if t == P.MSG_CONFIG:
                cfg = json.loads(payload)
                nal_length = cfg["nalLength"]
                stats["configs"] += 1
                sets = [base64.b64decode(s) for s in cfg["parameterSets"]]
                print(f"[ipad] CONFIG {cfg['codec']} {cfg['width']}x{cfg['height']} @ {cfg['fps']} "
                      f"nal={nal_length} sets={[len(s) for s in sets]}", flush=True)
                for s in sets:
                    out += b"\x00\x00\x00\x01" + s
            elif t == P.MSG_FRAME:
                flags = payload[0]
                if first_frame_at is None:
                    first_frame_at = time.monotonic()
                stats["frames"] += 1
                stats["keyframes"] += flags & 1
                stats["bytes"] += len(payload)
                out += length_prefixed_to_annexb(payload[1:], nal_length)
                if first_frame_at and time.monotonic() - first_frame_at > args.segundos:
                    break
            elif t == P.MSG_PONG:
                (sent,) = P.U64.unpack(payload)
                rtts.append((time.monotonic_ns() // 1000 - sent) / 1000)
            elif t == P.MSG_STATUS:
                text = json.loads(payload)["text"]
                stats["statuses"].append(text)
                print(f"[ipad] estado: {text}", flush=True)
    finally:
        stop.set()
        conn.close()
        srv.close()
        if zc:
            zc.close()
    Path(args.salida).write_bytes(out)
    dur = (time.monotonic() - first_frame_at) if first_frame_at else 0
    print(f"[ipad] RESULTADO frames={stats['frames']} keyframes={stats['keyframes']} configs={stats['configs']} "
          f"fps={stats['frames'] / dur if dur else 0:.1f} mbps={stats['bytes'] * 8 / dur / 1e6 if dur else 0:.1f} "
          f"rtt_ms={sum(rtts) / len(rtts) if rtts else -1:.2f}", flush=True)
    return 0 if stats["frames"] > 0 else 1


if __name__ == "__main__":
    sys.exit(main())
