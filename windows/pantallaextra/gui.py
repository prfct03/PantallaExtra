"""Ventana de PantallaExtra para Windows (tkinter)."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

from .app import Logger, build_manager
from .config import APP_NAME, APP_VERSION, Settings

APPLE_DEVICES_URL = "ms-windows-store://pdp/?productid=9NP83LWLPZ9K"
APPLE_DEVICES_WEB = "https://apps.microsoft.com/detail/9NP83LWLPZ9K"

BG = "#f4f5f7"
CARD = "#ffffff"
TEXT = "#1d1d1f"
MUTED = "#6e6e73"
ACCENT = "#0a84ff"
GREEN = "#30a46c"
ORANGE = "#e5900b"
RED = "#e5484d"
GRAY = "#a1a1a6"

CODEC_LABELS = {"auto": "Automático (recomendado)", "hevc": "HEVC / H.265", "h264": "H.264"}


class App:
    def __init__(self, root: tk.Tk, settings: Settings):
        self.root = root
        self.settings = settings
        self.events: queue.Queue = queue.Queue()
        self.log = Logger()
        self.log.add_listener(lambda line: self.events.put(("log", line, {})))
        self.manager = None
        self.monitor_choices: dict[str, str] = {}
        self._log_visible = False

        root.title(f"{APP_NAME}")
        root.configure(bg=BG)
        root.minsize(500, 600)
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
        self._style()
        self._build()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self._poll)
        threading.Thread(target=self._start_manager, daemon=True).start()
        threading.Thread(target=self._check_driver, daemon=True).start()

    # ------------------------------------------------------------------ interfaz

    def px(self, v: float) -> int:
        return int(v * self.scale)

    def _style(self) -> None:
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure(".", background=CARD, foreground=TEXT, font=("Segoe UI", 10))
        st.configure("Bg.TFrame", background=BG)
        st.configure("Card.TFrame", background=CARD)
        st.configure("Title.TLabel", background=BG, foreground=TEXT, font=("Segoe UI Semibold", 18))
        st.configure("Sub.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 10))
        st.configure("H.TLabel", background=CARD, foreground=TEXT, font=("Segoe UI Semibold", 11))
        st.configure("Status.TLabel", background=CARD, foreground=TEXT, font=("Segoe UI Semibold", 14))
        st.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=("Segoe UI", 9))
        st.configure("TLabel", background=CARD)
        st.configure("TRadiobutton", background=CARD)
        st.configure("TCheckbutton", background=CARD)
        st.configure("Link.TLabel", background=CARD, foreground=ACCENT, font=("Segoe UI", 9, "underline"))
        st.configure("Accent.TButton", font=("Segoe UI Semibold", 10))

    def _card(self, parent: tk.Widget) -> ttk.Frame:
        outer = tk.Frame(parent, bg="#e3e4e8", padx=1, pady=1)
        outer.pack(fill="x", padx=self.px(16), pady=(0, self.px(12)))
        inner = ttk.Frame(outer, style="Card.TFrame", padding=self.px(14))
        inner.pack(fill="both", expand=True)
        return inner

    def _build(self) -> None:
        main = ttk.Frame(self.root, style="Bg.TFrame")
        main.pack(fill="both", expand=True)

        head = ttk.Frame(main, style="Bg.TFrame", padding=(self.px(16), self.px(16), self.px(16), self.px(10)))
        head.pack(fill="x")
        ttk.Label(head, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
        ttk.Label(head, text="Usa tu iPad como segundo monitor · USB‑C o Wi‑Fi", style="Sub.TLabel").pack(anchor="w")

        # Estado
        card = self._card(main)
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x")
        self.dot = tk.Canvas(row, width=self.px(14), height=self.px(14), bg=CARD, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, self.px(8)))
        self._dot_item = self.dot.create_oval(1, 1, self.px(13), self.px(13), fill=GRAY, outline="")
        self.status_var = tk.StringVar(value="Iniciando…")
        ttk.Label(row, textvariable=self.status_var, style="Status.TLabel").pack(side="left")
        self.details_var = tk.StringVar(value="")
        ttk.Label(card, textvariable=self.details_var, style="Muted.TLabel").pack(anchor="w", pady=(self.px(6), 0))
        self.hint_var = tk.StringVar(value="Abre la app PantallaExtra en el iPad y conecta el cable USB‑C.")
        ttk.Label(card, textvariable=self.hint_var, style="Muted.TLabel", wraplength=self.px(440),
                  justify="left").pack(anchor="w", pady=(self.px(4), 0))
        btns = ttk.Frame(card, style="Card.TFrame")
        btns.pack(fill="x", pady=(self.px(10), 0))
        self.toggle_btn = ttk.Button(btns, text="Desconectar", command=self.on_toggle)
        self.toggle_btn.pack(side="left")
        ttk.Button(btns, text="Ver registro", command=self.on_toggle_log).pack(side="left", padx=(self.px(8), 0))

        # Requisitos
        card = self._card(main)
        ttk.Label(card, text="Requisitos", style="H.TLabel").pack(anchor="w", pady=(0, self.px(6)))
        self.req_driver = self._req_row(card, "Pantalla virtual (controlador Parsec VDD)", "Descargar",
                                        self._open_driver)
        self.req_usb = self._req_row(card, "Conexión USB (app Dispositivos Apple)", "Abrir Microsoft Store",
                                     self._open_apple_devices)
        self.req_encoder = self._req_row(card, "Codificador de video", None, None)
        self._set_req(self.req_encoder, None, "se detecta al conectar")

        # Ajustes
        card = self._card(main)
        ttk.Label(card, text="Ajustes", style="H.TLabel").grid(row=0, column=0, columnspan=3, sticky="w",
                                                              pady=(0, self.px(6)))
        card.columnconfigure(1, weight=1)

        ttk.Label(card, text="Fluidez").grid(row=1, column=0, sticky="w", pady=self.px(3))
        self.fps_var = tk.IntVar(value=self.settings.fps)
        f = ttk.Frame(card, style="Card.TFrame")
        f.grid(row=1, column=1, columnspan=2, sticky="w")
        ttk.Radiobutton(f, text="60 Hz", value=60, variable=self.fps_var, command=self._save).pack(side="left")
        ttk.Radiobutton(f, text="120 Hz (ProMotion)", value=120, variable=self.fps_var,
                        command=self._save).pack(side="left", padx=(self.px(12), 0))

        ttk.Label(card, text="Códec").grid(row=2, column=0, sticky="w", pady=self.px(3))
        self.codec_var = tk.StringVar(value=CODEC_LABELS.get(self.settings.codec, CODEC_LABELS["auto"]))
        cb = ttk.Combobox(card, textvariable=self.codec_var, values=list(CODEC_LABELS.values()), state="readonly",
                          width=28)
        cb.grid(row=2, column=1, columnspan=2, sticky="w")
        cb.bind("<<ComboboxSelected>>", lambda e: self._save())

        self.usb_var = tk.IntVar(value=self.settings.bitrate_usb_mbps)
        self.wifi_var = tk.IntVar(value=self.settings.bitrate_wifi_mbps)
        self._slider(card, 3, "Calidad USB", self.usb_var, 10, 120)
        self._slider(card, 4, "Calidad Wi‑Fi", self.wifi_var, 5, 60)

        ttk.Label(card, text="Pantalla").grid(row=5, column=0, sticky="w", pady=self.px(3))
        self.display_var = tk.StringVar()
        self.display_cb = ttk.Combobox(card, textvariable=self.display_var, state="readonly", width=40)
        self.display_cb.grid(row=5, column=1, columnspan=2, sticky="we")
        self.display_cb.bind("<<ComboboxSelected>>", lambda e: self._save())
        self.display_cb.bind("<Button-1>", lambda e: self._refresh_monitors())
        self._refresh_monitors()

        self.allow_wifi_var = tk.BooleanVar(value=self.settings.allow_wifi)
        ttk.Checkbutton(card, text="Buscar el iPad por Wi‑Fi (misma red)", variable=self.allow_wifi_var,
                        command=self._save).grid(row=6, column=0, columnspan=3, sticky="w", pady=(self.px(6), 0))
        ttk.Label(card, text="IP del iPad").grid(row=7, column=0, sticky="w", pady=self.px(3))
        self.ip_var = tk.StringVar(value=self.settings.manual_ip)
        ttk.Entry(card, textvariable=self.ip_var, width=18).grid(row=7, column=1, sticky="w")
        ttk.Button(card, text="Conectar", command=self.on_connect_ip).grid(row=7, column=2, sticky="e")
        ttk.Label(card, text="Los cambios se aplican en la siguiente conexión.", style="Muted.TLabel").grid(
            row=8, column=0, columnspan=3, sticky="w", pady=(self.px(6), 0))

        # Registro (oculto al inicio)
        self.log_frame = ttk.Frame(main, style="Bg.TFrame", padding=(self.px(16), 0, self.px(16), self.px(12)))
        self.log_text = tk.Text(self.log_frame, height=10, font=("Consolas", 9), bg="#111214", fg="#d7d7db",
                                relief="flat", wrap="word")
        self.log_text.pack(fill="both", expand=True)

        ttk.Label(main, text=f"v{APP_VERSION}", style="Sub.TLabel").pack(side="bottom", anchor="e",
                                                                         padx=self.px(16), pady=self.px(6))

    def _req_row(self, parent: tk.Widget, text: str, link: str | None, command) -> dict:  # noqa: ANN001
        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill="x", pady=self.px(2))
        icon = ttk.Label(row, text="•", width=2, font=("Segoe UI Semibold", 11), foreground=GRAY)
        icon.pack(side="left")
        ttk.Label(row, text=text).pack(side="left")
        note = ttk.Label(row, text="", style="Muted.TLabel")
        note.pack(side="left", padx=(self.px(6), 0))
        link_lbl = None
        if link:
            link_lbl = ttk.Label(row, text=link, style="Link.TLabel", cursor="hand2")
            link_lbl.bind("<Button-1>", lambda e: command())
        return {"icon": icon, "note": note, "link": link_lbl}

    def _set_req(self, req: dict, ok: bool | None, note: str = "") -> None:
        if ok is True:
            req["icon"].configure(text="✓", foreground=GREEN)
        elif ok is False:
            req["icon"].configure(text="✗", foreground=RED)
        else:
            req["icon"].configure(text="•", foreground=GRAY)
        req["note"].configure(text=note)
        if req["link"] is not None:
            if ok is False:
                req["link"].pack(side="right")
            else:
                req["link"].pack_forget()

    def _slider(self, parent: tk.Widget, row: int, label: str, var: tk.IntVar, lo: int, hi: int) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=self.px(3))
        value_lbl = ttk.Label(parent, text=f"{var.get()} Mbps", width=9)
        value_lbl.grid(row=row, column=2, sticky="e")

        def on_move(v: str) -> None:
            var.set(int(float(v)))
            value_lbl.configure(text=f"{var.get()} Mbps")

        s = ttk.Scale(parent, from_=lo, to=hi, value=var.get(), command=on_move)
        s.grid(row=row, column=1, sticky="we", padx=(0, self.px(8)))
        s.bind("<ButtonRelease-1>", lambda e: self._save())

    def _set_status(self, text: str, color: str, details: str = "", hint: str | None = None) -> None:
        self.status_var.set(text)
        self.dot.itemconfigure(self._dot_item, fill=color)
        self.details_var.set(details)
        if hint is not None:
            self.hint_var.set(hint)

    # ------------------------------------------------------------------ lógica

    def _refresh_monitors(self) -> None:
        choices = {"Nueva pantalla virtual (recomendado)": "virtual"}
        try:
            from .win import displays

            for m in displays.list_monitors():
                if not m.is_parsec:
                    choices[f"Usar {m.label()}"] = m.name
        except Exception:  # noqa: BLE001
            pass
        self.monitor_choices = choices
        self.display_cb.configure(values=list(choices))
        current = next((k for k, v in choices.items() if v == self.settings.display), None)
        self.display_var.set(current or next(iter(choices)))

    def _save(self) -> None:
        s = self.settings
        s.fps = int(self.fps_var.get())
        s.codec = next((k for k, v in CODEC_LABELS.items() if v == self.codec_var.get()), "auto")
        s.bitrate_usb_mbps = int(self.usb_var.get())
        s.bitrate_wifi_mbps = int(self.wifi_var.get())
        s.display = self.monitor_choices.get(self.display_var.get(), "virtual")
        s.allow_wifi = bool(self.allow_wifi_var.get())
        s.manual_ip = self.ip_var.get().strip()
        try:
            s.save()
        except OSError as e:
            self.log(f"No se pudieron guardar los ajustes: {e}")

    def _start_manager(self) -> None:
        try:
            self.manager = build_manager(self.settings, self.log, self._on_event)
            self.manager.start()
            self.events.put(("session", "idle", {}))
        except Exception as e:  # noqa: BLE001
            self.events.put(("fatal", str(e), {}))

    def _check_driver(self) -> None:
        try:
            from .win.vdd import driver_installed

            ok = driver_installed()
        except Exception:  # noqa: BLE001
            ok = False
        self.events.put(("driver", "ok" if ok else "missing", {}))

    def _on_event(self, kind: str, state: str, details: dict) -> None:
        self.events.put((kind, state, details))

    def _poll(self) -> None:
        try:
            while True:
                kind, state, details = self.events.get_nowait()
                self._handle(kind, state, details)
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _handle(self, kind: str, state: str, d: dict) -> None:
        if kind == "log":
            if self._log_visible:
                self.log_text.insert("end", state + "\n")
                self.log_text.see("end")
        elif kind == "fatal":
            self._set_status("No se pudo iniciar", RED, state)
            messagebox.showerror(APP_NAME, state)
        elif kind == "driver":
            self._set_req(self.req_driver, state == "ok", "" if state == "ok" else "no instalado")
        elif kind == "usb":
            ok = state == "ok"
            self._set_req(self.req_usb, ok, "" if ok else "no instalada (puedes usar Wi‑Fi)")
        elif kind == "status":
            self.hint_var.set(state)
        elif kind == "manual-failed":
            messagebox.showwarning(APP_NAME, state + "\n\nRevisa que la app esté abierta en el iPad y que ambos "
                                   "estén en la misma red Wi‑Fi.")
        elif kind == "session":
            self._handle_session(state, d)

    def _handle_session(self, state: str, d: dict) -> None:
        paused = bool(self.manager and self.manager.paused)
        self.toggle_btn.configure(text="Conectar" if paused else "Desconectar")
        if state in ("idle", "ended"):
            if paused:
                self._set_status("En pausa", GRAY, "", "Pulsa «Conectar» para volver a buscar el iPad.")
            else:
                self._set_status("Esperando al iPad…", GRAY, "",
                                 "Abre la app PantallaExtra en el iPad y conecta el cable USB‑C "
                                 "(o usa la misma red Wi‑Fi).")
        elif state == "preparing":
            self._set_status("Preparando…", ORANGE, d.get("text", ""))
        elif state == "streaming":
            transport = "USB‑C" if d.get("transport") == "USB" else "Wi‑Fi"
            details = f"{d.get('width')}×{d.get('height')} · {d.get('fps_target')} Hz"
            if d.get("fps"):
                details += f" · {d.get('fps'):.0f} fps · {d.get('mbps'):.0f} Mbps"
            self._set_status(f"Conectado por {transport}", GREEN, details,
                             "Arrastra ventanas hacia la pantalla del iPad. Puedes acomodarla en Configuración "
                             "de Windows > Pantalla.")
            if d.get("encoder"):
                self._set_req(self.req_encoder, True, d["encoder"])
        elif state == "error":
            self._set_status("Error", RED, d.get("text", ""), "Revisa el registro para más detalles. "
                             "Se volverá a intentar en unos segundos.")

    def on_toggle(self) -> None:
        if not self.manager:
            return
        if self.manager.paused:
            self.manager.resume()
            self._handle_session("idle", {})
        else:
            self.manager.disconnect(pause=True)
            self._handle_session("idle", {})

    def on_connect_ip(self) -> None:
        self._save()
        ip = self.ip_var.get().strip()
        if not ip:
            messagebox.showinfo(APP_NAME, "Escribe la IP que aparece en la pantalla del iPad.")
            return
        if self.manager:
            self.manager.connect_ip(ip)

    def on_toggle_log(self) -> None:
        self._log_visible = not self._log_visible
        if self._log_visible:
            self.log_text.delete("1.0", "end")
            self.log_text.insert("end", "\n".join(self.log.lines) + "\n")
            self.log_text.see("end")
            self.log_frame.pack(fill="both", expand=True)
        else:
            self.log_frame.pack_forget()

    def _open_driver(self) -> None:
        from .win.vdd import DRIVER_URL

        webbrowser.open(DRIVER_URL)

    def _open_apple_devices(self) -> None:
        try:
            webbrowser.open(APPLE_DEVICES_URL)
        except Exception:  # noqa: BLE001
            webbrowser.open(APPLE_DEVICES_WEB)

    def on_close(self) -> None:
        self._set_status("Cerrando…", GRAY)
        self.root.update_idletasks()
        if self.manager:
            try:
                self.manager.shutdown()
            except Exception:  # noqa: BLE001
                pass
        self.root.destroy()


def _icon_path() -> str:
    import sys
    from pathlib import Path

    bases = [Path(getattr(sys, "_MEIPASS", "")), Path(sys.executable).parent, Path(__file__).resolve().parents[1]]
    for b in bases:
        if (b / "icon.ico").is_file():
            return str(b / "icon.ico")
    return ""


def run_gui(settings: Settings, minimized: bool = False) -> int:
    root = tk.Tk()
    try:
        root.iconbitmap(default=_icon_path())
    except tk.TclError:
        pass
    App(root, settings)
    if minimized:
        root.iconify()  # arranca en la barra de tareas; el programa funciona igual
    root.mainloop()
    return 0
