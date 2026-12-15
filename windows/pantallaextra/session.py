"""Una conexión con el iPad: saludo, pantalla, video y entrada táctil."""

from __future__ import annotations

import base64
import json
import socket
import threading
import time
from typing import Callable

from . import protocol as P
from .backends import DisplayError, DisplayHolder, DisplayInfo, InputSink
from .config import Settings
from .encoder import Encoder, EncoderError, Pipeline, StreamParams
from .flv import VideoConfig, VideoFrame

LogFn = Callable[[str], None]
UpdateFn = Callable[[str, str, dict], None]   # (estado, texto, detalles)
InputFactory = Callable[[Callable[[], "DisplayInfo | None"]], InputSink]


class Session:
    SOCKET_TIMEOUT = 10.0

    def __init__(
        self,
        sock: socket.socket,
        transport: str,                      # "USB" o "Wi-Fi"
        settings: Settings,
        displays: DisplayHolder,
        input_factory: InputFactory,
        ffmpeg: str,
        log: LogFn,
        on_update: UpdateFn,
        preferred_pipeline: Pipeline | None = None,
    ):
        self.sock = sock
        self.transport = transport
        self.settings = settings
        self.displays = displays
        self.input_factory = input_factory
        self.ffmpeg = ffmpeg
        self.log = log
        self.on_update = on_update
        self.pipeline: Pipeline | None = preferred_pipeline
        self.writer = P.MessageWriter(sock)
        self.hello: dict = {}
        self._stop = threading.Event()
        self._keyframe_request = threading.Event()
        self._last_keyframe_restart = 0.0
        self._encoder: Encoder | None = None
        self._sink: InputSink | None = None
        self._display: DisplayInfo | None = None
        self.thread = threading.Thread(target=self.run, daemon=True, name=f"session-{transport}")

    # ------------------------------------------------------------------ ciclo de vida

    def start(self) -> None:
        self.thread.start()

    @property
    def alive(self) -> bool:
        return self.thread.is_alive()

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        enc = self._encoder
        if enc:
            enc.stop()

    def run(self) -> None:
        try:
            self._run()
            if not self._stop.is_set():
                self.on_update("ended", "El iPad se desconectó", {})
        except (ConnectionError, OSError, P.ProtocolError) as e:
            if not self._stop.is_set():
                self.log(f"Conexión perdida: {e}")
            self.on_update("ended", "El iPad se desconectó", {})
        except (DisplayError, EncoderError) as e:
            self.log(f"Error: {e}")
            self._send_status(f"Error en la PC: {e}")
            self.on_update("error", str(e), {})
        except Exception as e:  # noqa: BLE001
            self.log(f"Error inesperado: {e!r}")
            self.on_update("error", f"Error inesperado: {e}", {})
        finally:
            self.stop()
            try:
                self.sock.close()
            except OSError:
                pass
            if self._sink:
                try:
                    self._sink.release_all()
                except Exception:  # noqa: BLE001
                    pass
            self.displays.release_later()

    # ------------------------------------------------------------------ flujo

    def _run(self) -> None:
        P.set_low_latency(self.sock, sndbuf=512 * 1024)
        self.sock.settimeout(self.SOCKET_TIMEOUT)
        msg_type, payload = P.read_message(self.sock)
        if msg_type != P.MSG_HELLO:
            raise P.ProtocolError("el iPad no envió el saludo")
        self.hello = json.loads(payload.decode("utf-8"))
        width = int(self.hello.get("width", 0))
        height = int(self.hello.get("height", 0))
        if not (320 <= width <= 8192 and 240 <= height <= 8192):
            raise P.ProtocolError(f"resolución inválida {width}x{height}")
        max_fps = int(self.hello.get("maxFps", 60) or 60)
        fps = 120 if (self.settings.fps >= 120 and max_fps >= 120) else 60
        codecs = tuple(c for c in self.hello.get("codecs", ["h264"]) if c in ("h264", "hevc")) or ("h264",)
        name = str(self.hello.get("name", "iPad"))
        self.log(f"{name} conectado por {self.transport}: {width}x{height}, hasta {max_fps} Hz, códecs {codecs}")

        threading.Thread(target=self._reader, daemon=True, name="session-reader").start()

        self.on_update("preparing", "Preparando la pantalla…", {"transport": self.transport})
        self._send_status("Preparando la pantalla en la PC…")
        info = self.displays.acquire(width, height, fps)
        self._display = info
        self._sink = self.input_factory(self._current_display)
        self.log(f"Pantalla lista: {info.label} {info.width}x{info.height} @ {info.refresh} Hz "
                 f"en ({info.x}, {info.y})")

        mbps = self.settings.bitrate_usb_mbps if self.transport == "USB" else self.settings.bitrate_wifi_mbps
        if fps >= 120:
            mbps = int(mbps * 1.4)
        failures = 0
        while not self._stop.is_set():
            params = StreamParams(info.width, info.height, fps, mbps * 1000,
                                  codec_pref=self.settings.codec, ipad_codecs=codecs)
            self._send_status("Iniciando el video…")
            enc = Encoder(self.ffmpeg, info.capture, params, self.log, preferred=self.pipeline)
            self._encoder = enc
            started_at = time.monotonic()
            try:
                config = enc.start()
                self.pipeline = enc.pipeline
                self._send_config(config, params)
                self.on_update("streaming", f"Transmitiendo por {self.transport}", self._details(params, 0, 0))
                self._pump(enc, params)
            except EncoderError as e:
                if self._stop.is_set():
                    break
                if self._keyframe_request.is_set():
                    pass
                else:
                    failures = 0 if time.monotonic() - started_at > 15 else failures + 1
                    self.log(f"El video se detuvo: {e}")
                    if failures >= 4:
                        raise
                    self._send_status("Reconectando el video…")
                    time.sleep(min(failures, 3))
                    info = self.displays.refresh() or info
            finally:
                enc.stop()
                self._encoder = None
            if self._keyframe_request.is_set():
                self._keyframe_request.clear()
                self.log("El iPad pidió una imagen completa: reiniciando el codificador")

    def _pump(self, enc: Encoder, params: StreamParams) -> None:
        frames = 0
        nbytes = 0
        window_start = time.monotonic()
        for ev in enc.frames():
            if self._stop.is_set() or self._keyframe_request.is_set():
                return
            if isinstance(ev, VideoConfig):
                self._send_config(ev, params)
                continue
            assert isinstance(ev, VideoFrame)
            self.writer.send_frame(ev.keyframe, ev.data)
            frames += 1
            nbytes += len(ev.data)
            now = time.monotonic()
            if now - window_start >= 1.0:
                dt = now - window_start
                self.on_update("streaming", f"Transmitiendo por {self.transport}",
                               self._details(params, frames / dt, nbytes * 8 / dt / 1e6))
                frames = 0
                nbytes = 0
                window_start = now

    def _details(self, params: StreamParams, fps: float, mbps: float) -> dict:
        return {
            "transport": self.transport,
            "width": params.width,
            "height": params.height,
            "fps_target": params.fps,
            "fps": round(fps, 1),
            "mbps": round(mbps, 1),
            "encoder": self.pipeline.describe() if self.pipeline else "",
            "ipad": str(self.hello.get("name", "iPad")),
        }

    def _send_config(self, config: VideoConfig, params: StreamParams) -> None:
        self.writer.send_json(P.MSG_CONFIG, {
            "codec": config.codec,
            "width": params.width,
            "height": params.height,
            "fps": params.fps,
            "nalLength": config.nal_length,
            "parameterSets": [base64.b64encode(s).decode("ascii") for s in config.parameter_sets],
        })

    def _send_status(self, text: str) -> None:
        try:
            self.writer.send_json(P.MSG_STATUS, {"text": text})
        except OSError:
            pass

    def _current_display(self) -> DisplayInfo | None:
        return self.displays.refresh() or self._display

    def _request_keyframe(self) -> None:
        now = time.monotonic()
        if now - self._last_keyframe_restart < 2.0:
            return
        self._last_keyframe_restart = now
        self._keyframe_request.set()
        enc = self._encoder
        if enc:
            enc.stop()

    # ------------------------------------------------------------------ entrada del iPad

    def _reader(self) -> None:
        try:
            while not self._stop.is_set():
                msg_type, payload = P.read_message(self.sock)
                sink = self._sink
                if msg_type == P.MSG_PING:
                    self.writer.send(P.MSG_PONG, payload)
                elif msg_type == P.MSG_MOUSE and sink and len(payload) == P.MOUSE.size:
                    sink.mouse(*P.MOUSE.unpack(payload))
                elif msg_type == P.MSG_SCROLL and sink and len(payload) == P.SCROLL.size:
                    sink.scroll(*P.SCROLL.unpack(payload))
                elif msg_type == P.MSG_PEN and sink and len(payload) == P.PEN.size:
                    sink.pen(*P.PEN.unpack(payload))
                elif msg_type == P.MSG_KEYFRAME:
                    self._request_keyframe()
        except (ConnectionError, OSError, P.ProtocolError, ValueError):
            pass
        except Exception as e:  # noqa: BLE001
            self.log(f"Error procesando la entrada: {e!r}")
        finally:
            self.stop()
