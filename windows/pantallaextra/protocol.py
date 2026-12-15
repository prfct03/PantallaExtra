"""Protocolo entre la PC y el iPad.

Cada mensaje es: [tipo: u8][longitud: u32 big-endian][datos].
El iPad escucha en el puerto PORT (por USB a través de usbmuxd, o por Wi-Fi)
y la PC siempre es la que se conecta.

Este archivo es la referencia del protocolo; la app del iPad
(ios/PantallaExtra/WireProtocol.swift) usa los mismos números.
"""

from __future__ import annotations

import json
import socket
import struct
import threading

PORT = 52020
SERVICE_TYPE = "_pantallaextra._tcp.local."
PROTOCOL_VERSION = 1

# iPad -> PC
MSG_HELLO = 0x01      # JSON: name, width, height, scale, maxFps, codecs, version
MSG_PING = 0x02       # u64: marca de tiempo del iPad (se devuelve en PONG)
MSG_MOUSE = 0x10      # u8 acción, f32 x, f32 y   (x, y normalizados 0..1)
MSG_SCROLL = 0x11     # f32 dx, f32 dy            (puntos del iPad)
MSG_PEN = 0x12        # u8 fase, f32 x, f32 y, f32 presión 0..1, f32 tiltX, f32 tiltY (grados)
MSG_KEYFRAME = 0x13   # sin datos: el decodificador del iPad pide una imagen completa

# PC -> iPad
MSG_CONFIG = 0x81     # JSON: codec, width, height, fps, nalLength, parameterSets (base64)
MSG_FRAME = 0x82      # u8 flags (bit0 = keyframe), luego NALs con prefijo de longitud
MSG_PONG = 0x83       # u64: el mismo valor recibido en PING
MSG_STATUS = 0x84     # JSON: {"text": "..."} para mostrar en el iPad

# Acciones de MSG_MOUSE
MOUSE_MOVE = 0
MOUSE_LEFT_DOWN = 1
MOUSE_LEFT_UP = 2
MOUSE_RIGHT_DOWN = 3
MOUSE_RIGHT_UP = 4
MOUSE_MIDDLE_DOWN = 5
MOUSE_MIDDLE_UP = 6

# Fases de MSG_PEN
PEN_HOVER = 0
PEN_DOWN = 1
PEN_MOVE = 2
PEN_UP = 3
PEN_LEAVE = 4

FRAME_FLAG_KEY = 0x01

HEADER = struct.Struct(">BI")
MOUSE = struct.Struct(">Bff")
SCROLL = struct.Struct(">ff")
PEN = struct.Struct(">Bfffff")
U64 = struct.Struct(">Q")

MAX_PAYLOAD = 32 * 1024 * 1024


class ProtocolError(Exception):
    pass


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray(n)
    view = memoryview(buf)
    got = 0
    while got < n:
        k = sock.recv_into(view[got:], n - got)
        if k == 0:
            raise ConnectionError("conexión cerrada")
        got += k
    return bytes(buf)


def read_message(sock: socket.socket) -> tuple[int, bytes]:
    msg_type, length = HEADER.unpack(recv_exact(sock, HEADER.size))
    if length > MAX_PAYLOAD:
        raise ProtocolError(f"mensaje demasiado grande ({length} bytes)")
    payload = recv_exact(sock, length) if length else b""
    return msg_type, payload


class MessageWriter:
    """Envía mensajes desde varios hilos sin mezclarlos."""

    def __init__(self, sock: socket.socket):
        self._sock = sock
        self._lock = threading.Lock()

    def send(self, msg_type: int, payload: bytes = b"") -> None:
        header = HEADER.pack(msg_type, len(payload))
        with self._lock:
            # Un solo sendall para cabecera + datos pequeños; dos para datos grandes
            # (evita copiar fotogramas de cientos de KB).
            if len(payload) < 64 * 1024:
                self._sock.sendall(header + payload)
            else:
                self._sock.sendall(header)
                self._sock.sendall(payload)

    def send_json(self, msg_type: int, obj: dict) -> None:
        self.send(msg_type, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def send_frame(self, keyframe: bool, data: bytes) -> None:
        flags = FRAME_FLAG_KEY if keyframe else 0
        header = HEADER.pack(MSG_FRAME, len(data) + 1) + bytes([flags])
        with self._lock:
            self._sock.sendall(header)
            self._sock.sendall(data)


def set_low_latency(sock: socket.socket, sndbuf: int | None = None) -> None:
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    if sndbuf:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, sndbuf)
        except OSError:
            pass
