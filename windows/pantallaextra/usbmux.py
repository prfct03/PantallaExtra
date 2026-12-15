"""Cliente mínimo de usbmuxd: conexión TCP al iPad a través del cable USB.

En Windows, usbmuxd lo provee el "Apple Mobile Device Service", que se instala
con la app "Dispositivos Apple" (Microsoft Store) o con iTunes. Escucha en
127.0.0.1:27015. En macOS/Linux es el socket Unix /var/run/usbmuxd.

Protocolo: cabecera de 16 bytes little-endian (longitud, versión=1,
tipo=8 "plist", etiqueta) seguida de un plist XML. Tras un "Connect" exitoso,
el mismo socket se convierte en un túnel TCP crudo hacia el puerto del iPad.
"""

from __future__ import annotations

import plistlib
import socket
import struct
import sys
from dataclasses import dataclass

_HEADER = struct.Struct("<IIII")
_VERSION_PLIST = 1
_TYPE_PLIST = 8

RESULT_OK = 0
RESULT_BAD_DEVICE = 2
RESULT_CONNECTION_REFUSED = 3
RESULT_BAD_VERSION = 6

_CLIENT = {
    "ClientVersionString": "pantallaextra-1",
    "ProgName": "PantallaExtra",
    "kLibUSBMuxVersion": 3,
}


class UsbmuxError(Exception):
    pass


class UsbmuxUnavailable(UsbmuxError):
    """No hay servicio usbmuxd (falta "Dispositivos Apple" o iTunes)."""


class ConnectionRefused(UsbmuxError):
    """El iPad está conectado pero la app no está abierta (puerto cerrado)."""


@dataclass
class Device:
    device_id: int
    connection_type: str  # "USB" o "Network"
    serial: str
    product_id: int

    @property
    def is_usb(self) -> bool:
        return self.connection_type == "USB"


def _open(timeout: float) -> socket.socket:
    try:
        if sys.platform == "win32":
            s = socket.create_connection(("127.0.0.1", 27015), timeout=timeout)
        else:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(timeout)
            s.connect("/var/run/usbmuxd")
    except OSError as e:
        raise UsbmuxUnavailable(str(e)) from e
    return s


def _recv_exact(s: socket.socket, n: int) -> bytes:
    data = bytearray()
    while len(data) < n:
        chunk = s.recv(n - len(data))
        if not chunk:
            raise UsbmuxError("usbmuxd cerró la conexión")
        data += chunk
    return bytes(data)


def _send(s: socket.socket, message: dict, tag: int = 1) -> None:
    body = plistlib.dumps({**message, **_CLIENT}, fmt=plistlib.FMT_XML)
    s.sendall(_HEADER.pack(_HEADER.size + len(body), _VERSION_PLIST, _TYPE_PLIST, tag) + body)


def _recv(s: socket.socket) -> dict:
    length, _version, _mtype, _tag = _HEADER.unpack(_recv_exact(s, _HEADER.size))
    if length < _HEADER.size or length > 16 * 1024 * 1024:
        raise UsbmuxError(f"respuesta de usbmuxd inválida ({length} bytes)")
    body = _recv_exact(s, length - _HEADER.size)
    return plistlib.loads(body)


def encode_port(port: int) -> int:
    """usbmuxd espera el puerto en orden de red, leído como entero little-endian."""
    return ((port & 0xFF) << 8) | ((port >> 8) & 0xFF)


def list_devices(timeout: float = 2.0) -> list[Device]:
    s = _open(timeout)
    try:
        _send(s, {"MessageType": "ListDevices"})
        reply = _recv(s)
    finally:
        s.close()
    devices = []
    for entry in reply.get("DeviceList", []):
        props = entry.get("Properties", {})
        devices.append(
            Device(
                device_id=int(entry.get("DeviceID", props.get("DeviceID", 0))),
                connection_type=str(props.get("ConnectionType", "")),
                serial=str(props.get("SerialNumber", "")),
                product_id=int(props.get("ProductID", 0) or 0),
            )
        )
    return devices


def connect(device_id: int, port: int, timeout: float = 3.0) -> socket.socket:
    """Abre un túnel TCP al puerto `port` del iPad. Devuelve el socket listo."""
    s = _open(timeout)
    try:
        _send(s, {"MessageType": "Connect", "DeviceID": device_id, "PortNumber": encode_port(port)})
        reply = _recv(s)
        if reply.get("MessageType") != "Result":
            raise UsbmuxError(f"respuesta inesperada: {reply!r}")
        number = int(reply.get("Number", -1))
        if number == RESULT_CONNECTION_REFUSED:
            raise ConnectionRefused("la app del iPad no está abierta")
        if number != RESULT_OK:
            raise UsbmuxError(f"usbmuxd rechazó la conexión (código {number})")
    except Exception:
        s.close()
        raise
    s.settimeout(None)
    return s
