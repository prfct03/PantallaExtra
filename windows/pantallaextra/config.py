"""Ajustes del usuario, guardados en %APPDATA%\\PantallaExtra\\settings.json."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path

APP_NAME = "PantallaExtra"
APP_VERSION = "1.1.0"


def data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Settings:
    fps: int = 60                    # 60 o 120 (ProMotion)
    codec: str = "auto"              # "auto" | "hevc" | "h264"
    bitrate_usb_mbps: int = 50
    bitrate_wifi_mbps: int = 20
    display: str = "virtual"         # "virtual" o el nombre de una pantalla existente (\\.\DISPLAY2)
    allow_wifi: bool = True
    manual_ip: str = ""
    keep_display_seconds: int = 10   # al desconectar, la pantalla virtual espera esto antes de quitarse

    @classmethod
    def load(cls) -> "Settings":
        path = data_dir() / "settings.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        s = cls(**{k: v for k, v in raw.items() if k in known})
        s.fps = 120 if int(s.fps) >= 120 else 60
        if s.codec not in ("auto", "hevc", "h264"):
            s.codec = "auto"
        s.bitrate_usb_mbps = max(5, min(150, int(s.bitrate_usb_mbps)))
        s.bitrate_wifi_mbps = max(3, min(80, int(s.bitrate_wifi_mbps)))
        return s

    def save(self) -> None:
        path = data_dir() / "settings.json"
        path.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
