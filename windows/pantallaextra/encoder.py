"""Captura de pantalla y codificación de video con ffmpeg.

Captura: filtro `ddagrab` (Desktop Duplication API). Las imágenes se quedan en
la GPU y van directo al codificador por hardware (NVIDIA NVENC, AMD AMF o
Intel Quick Sync); si nada de eso funciona, se usa x264 en la CPU.
Salida: FLV por stdout (ver flv.py).

Se prueban varias combinaciones en orden y se queda la primera que arranca.
"""

from __future__ import annotations

import collections
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from .flv import FlvError, FlvReader, VideoConfig, VideoFrame

LogFn = Callable[[str], None]

FAMILY_LABEL = {
    "nvenc": "NVIDIA NVENC",
    "amf": "AMD AMF",
    "qsv": "Intel Quick Sync",
    "x264": "CPU (x264)",
    "x265": "CPU (x265)",
}

ENCODER_NAMES = {
    ("nvenc", "hevc"): "hevc_nvenc",
    ("nvenc", "h264"): "h264_nvenc",
    ("amf", "hevc"): "hevc_amf",
    ("amf", "h264"): "h264_amf",
    ("qsv", "hevc"): "hevc_qsv",
    ("qsv", "h264"): "h264_qsv",
    ("x264", "h264"): "libx264",
    ("x265", "hevc"): "libx265",
}

HARDWARE_FAMILIES = ("nvenc", "amf", "qsv")


@dataclass
class StreamParams:
    width: int
    height: int
    fps: int
    bitrate_kbps: int
    codec_pref: str = "auto"                # "auto" | "hevc" | "h264"
    ipad_codecs: tuple[str, ...] = ("hevc", "h264")


@dataclass
class CaptureSource:
    kind: str = "ddagrab"                   # "ddagrab" (Windows) | "test" (patrón de prueba)
    adapter_index: int = 0
    output_index: int = 0
    # Rectángulo de la pantalla en el escritorio (x, y, ancho, alto). Permite el plan B
    # (captura GDI) si Desktop Duplication no arranca en esta PC.
    rect: tuple[int, int, int, int] | None = None


@dataclass(frozen=True)
class Pipeline:
    family: str
    codec: str
    gpu_path: bool = True                   # False = las imágenes pasan por la CPU
    grabber: str = "ddagrab"                # "ddagrab" | "gdigrab" (plan B, más lento)

    @property
    def encoder(self) -> str:
        return ENCODER_NAMES[(self.family, self.codec)]

    def describe(self) -> str:
        extra = " · captura GDI" if self.grabber == "gdigrab" else ""
        return f"{self.codec.upper()} · {FAMILY_LABEL[self.family]}{extra}"


class EncoderError(Exception):
    pass


# --------------------------------------------------------------------------- ffmpeg


def find_ffmpeg() -> str | None:
    candidates: list[Path] = []
    env = os.environ.get("PANTALLAEXTRA_FFMPEG")
    if env:
        candidates.append(Path(env))
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    bases = [Path(sys.executable).resolve().parent, Path(__file__).resolve().parent.parent]
    if getattr(sys, "_MEIPASS", None):
        bases.insert(0, Path(sys._MEIPASS))  # type: ignore[attr-defined]
    for base in bases:
        candidates += [base / exe_name, base / "ffmpeg" / exe_name, base / "ffmpeg" / "bin" / exe_name]
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("ffmpeg")


def _popen_flags() -> int:
    if sys.platform != "win32":
        return 0
    CREATE_NO_WINDOW = 0x08000000
    ABOVE_NORMAL_PRIORITY_CLASS = 0x00008000
    return CREATE_NO_WINDOW | ABOVE_NORMAL_PRIORITY_CLASS


_probe_cache: dict[str, set[str]] = {}


def probe_encoders(ffmpeg: str, log: LogFn | None = None) -> set[str]:
    """Devuelve los codificadores que realmente funcionan en esta PC."""
    if ffmpeg in _probe_cache:
        return _probe_cache[ffmpeg]
    working: set[str] = set()
    for name in dict.fromkeys(ENCODER_NAMES.values()):
        cmd = [
            ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=1280x720:r=30",
            "-frames:v", "3", "-vf", "format=nv12", "-c:v", name, "-f", "null", "-",
        ]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=20, creationflags=_popen_flags())
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if ok:
            working.add(name)
        if log:
            log(f"Codificador {name}: {'disponible' if ok else 'no disponible'}")
    _probe_cache[ffmpeg] = working
    return working


def candidate_pipelines(params: StreamParams, available: set[str], source: CaptureSource) -> list[Pipeline]:
    if params.codec_pref in ("hevc", "h264"):
        codecs = [params.codec_pref]
    else:
        codecs = ["hevc", "h264"]
    codecs = [c for c in codecs if c in params.ipad_codecs] or ["h264"]

    result: list[Pipeline] = []
    families = list(HARDWARE_FAMILIES) + ["x264"]
    if source.kind == "test":
        families = ["x265", "x264"]
    for family in families:
        for codec in codecs:
            key = (family, codec)
            if key not in ENCODER_NAMES or ENCODER_NAMES[key] not in available:
                continue
            if source.kind == "ddagrab" and family in HARDWARE_FAMILIES:
                result.append(Pipeline(family, codec, gpu_path=True))
                result.append(Pipeline(family, codec, gpu_path=False))
            else:
                result.append(Pipeline(family, codec, gpu_path=False))
    if not result and "libx264" in available:
        result.append(Pipeline("x264", "h264", gpu_path=False))
    if source.kind == "ddagrab" and source.rect:
        # Plan B: captura GDI (sin Desktop Duplication). Más lenta, pero arranca
        # en PCs donde Direct3D no está disponible (sin controlador de video, etc.).
        result += [Pipeline(p.family, p.codec, gpu_path=False, grabber="gdigrab")
                   for p in result if not p.gpu_path]
    return result


def _encoder_options(p: Pipeline, params: StreamParams) -> list[str]:
    fps = params.fps
    kbps = params.bitrate_kbps
    br = f"{kbps}k"
    # Búfer de ~6 fotogramas: deja crecer un poco los fotogramas con mucho cambio
    # (scroll, ventanas nuevas) sin acumular retraso.
    buf = f"{max(kbps * 6 // max(fps, 1), 1000)}k"
    gop = str(fps * 60)  # imagen completa cada minuto (TCP no pierde datos)
    rate = ["-b:v", br, "-maxrate", br, "-bufsize", buf, "-g", gop, "-bf", "0"]

    if p.family == "nvenc":
        profile = ["-profile:v", "high"] if p.codec == "h264" else ["-profile:v", "main"]
        return ["-c:v", p.encoder, "-preset", "p3", "-tune", "ull", "-rc", "cbr",
                "-zerolatency", "1", "-delay", "0", *profile, *rate]
    if p.family == "amf":
        return ["-c:v", p.encoder, "-usage", "ultralowlatency", "-quality", "speed",
                "-rc", "cbr", *rate]
    if p.family == "qsv":
        return ["-c:v", p.encoder, "-preset", "veryfast", "-async_depth", "1", *rate]
    if p.family == "x264":
        return ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-profile:v", "high", "-pix_fmt", "yuv420p", *rate]
    if p.family == "x265":
        return ["-c:v", "libx265", "-preset", "ultrafast", "-tune", "zerolatency",
                "-pix_fmt", "yuv420p", "-x265-params", "log-level=error", *rate]
    raise EncoderError(f"familia desconocida {p.family}")


def build_command(ffmpeg: str, source: CaptureSource, params: StreamParams, p: Pipeline) -> list[str]:
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "warning"]
    if source.kind == "ddagrab" and p.grabber == "gdigrab":
        if not source.rect:
            raise EncoderError("falta el rectángulo de la pantalla para la captura GDI")
        x, y, w, h = source.rect
        cmd += [
            "-f", "gdigrab", "-framerate", str(params.fps), "-draw_mouse", "1",
            "-offset_x", str(x), "-offset_y", str(y), "-video_size", f"{w - w % 2}x{h - h % 2}",
            "-i", "desktop",
        ]
        if p.family in HARDWARE_FAMILIES:
            cmd += ["-vf", "format=nv12"]
    elif source.kind == "ddagrab":
        grab = f"ddagrab=output_idx={source.output_index}:framerate={params.fps}:draw_mouse=1"
        if p.gpu_path:
            if p.family == "qsv":
                grab += ",hwmap=derive_device=qsv,format=qsv"
            # nvenc y amf aceptan directamente las texturas D3D11 de ddagrab
        else:
            grab += ",hwdownload,format=bgra,format=nv12"
        cmd += [
            "-init_hw_device", f"d3d11va=pe:{source.adapter_index}",
            "-filter_hw_device", "pe",
            "-filter_complex", f"{grab}[v]", "-map", "[v]",
        ]
    elif source.kind == "test":
        cmd += [
            "-re", "-f", "lavfi",
            "-i", f"testsrc2=size={params.width}x{params.height}:rate={params.fps}",
        ]
        if p.family in HARDWARE_FAMILIES:
            cmd += ["-vf", "format=nv12"]
    else:
        raise EncoderError(f"fuente desconocida {source.kind}")
    cmd += _encoder_options(p, params)
    cmd += ["-an", "-f", "flv", "-flvflags", "no_duration_filesize", "-flush_packets", "1", "pipe:1"]
    return cmd


# --------------------------------------------------------------------------- proceso


class EncoderProcess:
    """Un proceso de ffmpeg en marcha. Los eventos FLV se leen en un hilo aparte."""

    def __init__(self, cmd: list[str], log: LogFn):
        self.cmd = cmd
        self._log = log
        self.stderr_tail: collections.deque[str] = collections.deque(maxlen=40)
        self.events: queue.Queue = queue.Queue()
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=_popen_flags(),
        )
        threading.Thread(target=self._read_stdout, daemon=True, name="ffmpeg-stdout").start()
        threading.Thread(target=self._read_stderr, daemon=True, name="ffmpeg-stderr").start()

    def _read_stdout(self) -> None:
        try:
            reader = FlvReader(self.proc.stdout)  # type: ignore[arg-type]
            for event in reader.events():
                self.events.put(event)
        except (FlvError, OSError, ValueError) as e:
            self.events.put(EncoderError(str(e)))
        finally:
            self.events.put(None)

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw in iter(self.proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                self.stderr_tail.append(line)
                self._log(f"ffmpeg: {line}")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass

    def last_error(self) -> str:
        return " | ".join(list(self.stderr_tail)[-3:]) or f"ffmpeg terminó (código {self.proc.poll()})"


class Encoder:
    """Elige una combinación que funcione y entrega los fotogramas."""

    STARTUP_TIMEOUT = 10.0

    def __init__(self, ffmpeg: str, source: CaptureSource, params: StreamParams, log: LogFn,
                 preferred: Pipeline | None = None):
        self.ffmpeg = ffmpeg
        self.source = source
        self.params = params
        self._log = log
        self.preferred = preferred
        self.pipeline: Pipeline | None = None
        self.config: VideoConfig | None = None
        self._proc: EncoderProcess | None = None
        self._pending: list[VideoFrame] = []
        self._stopped = False

    def start(self) -> VideoConfig:
        available = probe_encoders(self.ffmpeg, self._log)
        candidates = candidate_pipelines(self.params, available, self.source)
        if self.preferred in candidates:
            candidates.remove(self.preferred)
            candidates.insert(0, self.preferred)
        if not candidates:
            raise EncoderError("No hay ningún codificador de video disponible en ffmpeg")
        errors = []
        for p in candidates:
            if self._stopped:
                raise EncoderError("detenido")
            self._log(f"Probando {p.describe()}{'' if p.gpu_path else ' (copia por CPU)'}…")
            try:
                return self._start_pipeline(p)
            except EncoderError as e:
                errors.append(f"{p.encoder}: {e}")
                self._log(f"  falló: {e}")
        raise EncoderError("Ningún codificador arrancó. " + " / ".join(errors[-3:]))

    def _start_pipeline(self, p: Pipeline) -> VideoConfig:
        cmd = build_command(self.ffmpeg, self.source, self.params, p)
        proc = EncoderProcess(cmd, self._log)
        deadline = time.monotonic() + self.STARTUP_TIMEOUT
        config: VideoConfig | None = None
        pending: list[VideoFrame] = []
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise EncoderError("no respondió a tiempo")
                try:
                    ev = proc.events.get(timeout=remaining)
                except queue.Empty:
                    raise EncoderError("no respondió a tiempo") from None
                if ev is None:
                    raise EncoderError(proc.last_error())
                if isinstance(ev, EncoderError):
                    raise ev
                if isinstance(ev, VideoConfig):
                    config = ev
                elif isinstance(ev, VideoFrame) and config is not None:
                    pending.append(ev)
                    break
        except EncoderError:
            proc.stop()
            raise
        self._proc = proc
        self.pipeline = p
        self.config = config
        self._pending = pending
        return config

    def frames(self) -> Iterator[VideoFrame | VideoConfig]:
        """Fotogramas en orden. Puede entregar un VideoConfig nuevo a mitad del flujo."""
        while self._pending:
            yield self._pending.pop(0)
        proc = self._proc
        if proc is None:
            return
        while True:
            ev = proc.events.get()
            if ev is None:
                if not self._stopped:
                    raise EncoderError(proc.last_error())
                return
            if isinstance(ev, EncoderError):
                raise ev
            if isinstance(ev, VideoConfig):
                self.config = ev
            yield ev

    def stop(self) -> None:
        self._stopped = True
        if self._proc:
            self._proc.stop()
