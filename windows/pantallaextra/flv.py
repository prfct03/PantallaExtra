"""Lector de FLV para la salida de ffmpeg.

Usamos FLV como "contenedor de transporte" entre ffmpeg y nuestro programa
porque cada fotograma llega con su tamaño exacto (sin esperar al siguiente
fotograma para saber dónde termina) y ya viene en formato AVCC/HVCC
(NALs con prefijo de longitud), que es justo lo que VideoToolbox necesita en
el iPad. Soporta H.264 (FLV clásico) y HEVC (Enhanced FLV, ffmpeg >= 6.1).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import BinaryIO, Iterator, Union

TAG_AUDIO = 8
TAG_VIDEO = 9
TAG_SCRIPT = 18

_EX_HEADER = 0x80
_PT_SEQUENCE_START = 0
_PT_CODED_FRAMES = 1
_PT_SEQUENCE_END = 2
_PT_CODED_FRAMES_X = 3
_PT_MULTITRACK = 6

_HEVC_VPS, _HEVC_SPS, _HEVC_PPS = 32, 33, 34


class FlvError(Exception):
    pass


@dataclass
class VideoConfig:
    codec: str                      # "h264" o "hevc"
    nal_length: int                 # bytes del prefijo de longitud (normalmente 4)
    parameter_sets: list[bytes] = field(default_factory=list)  # [SPS, PPS] o [VPS, SPS, PPS]
    record: bytes = b""             # avcC / hvcC completo


@dataclass
class VideoFrame:
    keyframe: bool
    data: bytes                     # NALs con prefijo de longitud
    timestamp_ms: int


Event = Union[VideoConfig, VideoFrame]


def parse_avcc(record: bytes) -> tuple[int, list[bytes]]:
    if len(record) < 7 or record[0] != 1:
        raise FlvError("avcC inválido")
    nal_length = (record[4] & 0x03) + 1
    sets: list[bytes] = []
    pos = 5
    num_sps = record[pos] & 0x1F
    pos += 1
    for _ in range(num_sps):
        (n,) = struct.unpack_from(">H", record, pos)
        pos += 2
        sets.append(record[pos:pos + n])
        pos += n
    num_pps = record[pos]
    pos += 1
    for _ in range(num_pps):
        (n,) = struct.unpack_from(">H", record, pos)
        pos += 2
        sets.append(record[pos:pos + n])
        pos += n
    if not sets or any(len(s) == 0 for s in sets):
        raise FlvError("avcC sin SPS/PPS")
    return nal_length, sets


def parse_hvcc(record: bytes) -> tuple[int, list[bytes]]:
    if len(record) < 23 or record[0] != 1:
        raise FlvError("hvcC inválido")
    nal_length = (record[21] & 0x03) + 1
    num_arrays = record[22]
    pos = 23
    by_type: dict[int, list[bytes]] = {}
    for _ in range(num_arrays):
        nal_type = record[pos] & 0x3F
        (count,) = struct.unpack_from(">H", record, pos + 1)
        pos += 3
        for _ in range(count):
            (n,) = struct.unpack_from(">H", record, pos)
            pos += 2
            by_type.setdefault(nal_type, []).append(record[pos:pos + n])
            pos += n
    sets: list[bytes] = []
    for t in (_HEVC_VPS, _HEVC_SPS, _HEVC_PPS):
        if t not in by_type:
            raise FlvError(f"hvcC sin NAL tipo {t}")
        sets.extend(by_type[t])
    return nal_length, sets


class FlvReader:
    """Lee eventos de video de un flujo FLV (p. ej. el stdout de ffmpeg)."""

    def __init__(self, stream: BinaryIO):
        self._stream = stream
        self._header_done = False

    def _read_exact(self, n: int) -> bytes | None:
        chunks = []
        remaining = n
        while remaining:
            chunk = self._stream.read(remaining)
            if not chunk:
                if remaining == n:
                    return None
                raise FlvError("FLV truncado")
            chunks.append(chunk)
            remaining -= len(chunk)
        return chunks[0] if len(chunks) == 1 else b"".join(chunks)

    def _read_header(self) -> None:
        head = self._read_exact(9)
        if head is None or head[:3] != b"FLV":
            raise FlvError("la salida de ffmpeg no es FLV")
        (offset,) = struct.unpack(">I", head[5:9])
        if offset > 9:
            self._read_exact(offset - 9)
        self._read_exact(4)  # PreviousTagSize0
        self._header_done = True

    def events(self) -> Iterator[Event]:
        if not self._header_done:
            self._read_header()
        while True:
            tag_header = self._read_exact(11)
            if tag_header is None:
                return
            tag_type = tag_header[0] & 0x1F
            size = int.from_bytes(tag_header[1:4], "big")
            ts = int.from_bytes(tag_header[4:7], "big") | (tag_header[7] << 24)
            data = self._read_exact(size) if size else b""
            if data is None:
                raise FlvError("FLV truncado")
            self._read_exact(4)  # PreviousTagSize
            if tag_type == TAG_VIDEO and data:
                event = parse_video_tag(data, ts)
                if event is not None:
                    yield event


def parse_video_tag(data: bytes, ts: int) -> Event | None:
    b0 = data[0]
    if b0 & _EX_HEADER:
        packet_type = b0 & 0x0F
        frame_type = (b0 >> 4) & 0x07
        if packet_type == _PT_MULTITRACK:
            raise FlvError("FLV multipista no soportado")
        fourcc = data[1:5]
        body = data[5:]
        if fourcc not in (b"hvc1", b"avc1"):
            return None
        codec = "hevc" if fourcc == b"hvc1" else "h264"
        if packet_type == _PT_SEQUENCE_START:
            nal_length, sets = parse_hvcc(body) if codec == "hevc" else parse_avcc(body)
            return VideoConfig(codec, nal_length, sets, bytes(body))
        if packet_type == _PT_CODED_FRAMES:
            return VideoFrame(frame_type == 1, bytes(body[3:]), ts)
        if packet_type == _PT_CODED_FRAMES_X:
            return VideoFrame(frame_type == 1, bytes(body), ts)
        return None  # metadatos, fin de secuencia, etc.

    codec_id = b0 & 0x0F
    frame_type = b0 >> 4
    if codec_id != 7 or len(data) < 5:  # 7 = AVC
        return None
    avc_packet_type = data[1]
    body = data[5:]
    if avc_packet_type == 0:
        nal_length, sets = parse_avcc(body)
        return VideoConfig("h264", nal_length, sets, bytes(body))
    if avc_packet_type == 1:
        return VideoFrame(frame_type == 1, bytes(body), ts)
    return None


def length_prefixed_to_annexb(data: bytes, nal_length: int = 4) -> bytes:
    """Utilidad para pruebas: convierte NALs con prefijo de longitud a Annex B."""
    out = bytearray()
    pos = 0
    while pos + nal_length <= len(data):
        n = int.from_bytes(data[pos:pos + nal_length], "big")
        pos += nal_length
        out += b"\x00\x00\x00\x01" + data[pos:pos + n]
        pos += n
    return bytes(out)
