"""Small Tkinter control panel (all networking lives in host.py / client.py)."""
import logging
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from . import config as C
from .discovery import discover


class QueueHandler(logging.Handler):
    def __init__(self, q):
        super().__init__()
        self.q = q

    def emit(self, record):
        self.q.put(self.format(record))


class App:
    def __init__(self, cfg, autostart=False):
        from . import winapi
        self.cfg, self.engine = cfg, None
        self.logq = queue.Queue()
        h = QueueHandler(self.logq)
        h.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        logging.getLogger("mouseshare").addHandler(h)
        logging.getLogger("mouseshare").setLevel(logging.INFO)

        self.root = tk.Tk()
        self.root.title("MouseShare")
        self.root.geometry("640x600")
        self.root.protocol("WM_DELETE_WINDOW", self._quit)
        self.v = {k: tk.StringVar(value=str(cfg.get(k, ""))) for k in ("mode", "name", "port", "token", "server")}
        self.kb = tk.BooleanVar(value=bool(cfg.get("share_keyboard")))
        pad = {"padx": 8, "pady": 3}

        top = ttk.LabelFrame(self.root, text="This PC")
        top.pack(fill="x", **pad)
        ttk.Radiobutton(top, text="Host (owns mouse)", variable=self.v["mode"], value="host",
                        command=self._mode).grid(row=0, column=0, sticky="w", **pad)
        ttk.Radiobutton(top, text="Client (receives mouse)", variable=self.v["mode"], value="client",
                        command=self._mode).grid(row=0, column=1, sticky="w", **pad)
        for r, (lbl, key) in enumerate((("Name", "name"), ("Port", "port"), ("Pairing token", "token")), 1):
            ttk.Label(top, text=lbl).grid(row=r, column=0, sticky="w", **pad)
            ttk.Entry(top, textvariable=self.v[key], width=34).grid(row=r, column=1, sticky="w", **pad)
        ttk.Button(top, text="Generate", command=lambda: self.v["token"].set(C.generate_token())).grid(row=3, column=2)

        self.host_box = ttk.LabelFrame(self.root, text="Host: screen layout (client name -> side of THIS screen)")
        self.layout = tk.Listbox(self.host_box, height=5)
        self.layout.pack(side="left", fill="both", expand=True, **pad)
        ctl = ttk.Frame(self.host_box)
        ctl.pack(side="left", **pad)
        self.new_name, self.new_side = tk.StringVar(), tk.StringVar(value="right")
        ttk.Entry(ctl, textvariable=self.new_name, width=18).pack(pady=2)
        ttk.Combobox(ctl, textvariable=self.new_side, values=C.SIDES, width=16, state="readonly").pack(pady=2)
        ttk.Button(ctl, text="Add / update", command=self._add).pack(fill="x", pady=2)
        ttk.Button(ctl, text="Remove", command=self._remove).pack(fill="x", pady=2)
        ttk.Checkbutton(ctl, text="Share keyboard too", variable=self.kb).pack(pady=4)

        self.client_box = ttk.LabelFrame(self.root, text="Client: host address")
        ttk.Entry(self.client_box, textvariable=self.v["server"], width=22).grid(row=0, column=0, **pad)
        ttk.Button(self.client_box, text="Discover on LAN", command=self._discover).grid(row=0, column=1, **pad)
        self.found = ttk.Combobox(self.client_box, state="readonly", width=34)
        self.found.grid(row=0, column=2, **pad)
        self.found.bind("<<ComboboxSelected>>", self._pick)
        self._found = []

        bar = ttk.Frame(self.root)
        bar.pack(fill="x", **pad)
        self.btn = ttk.Button(bar, text="Start", command=self._toggle)
        self.btn.pack(side="left")
        self.status = ttk.Label(bar, text="Stopped")
        self.status.pack(side="left", padx=12)
        ttk.Label(self.root, text="Fail-safe: Ctrl+Alt+Esc or Scroll Lock returns the mouse to the host.",
                  foreground="#a00").pack(anchor="w", padx=10)

        self.log = tk.Text(self.root, height=14, state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True, **pad)
        for n, s in cfg.get("layout", {}).items():
            self.layout.insert("end", f"{n} -> {s}")
        self._mode()
        self.root.after(250, self._tick)
        if not winapi.is_admin():
            self._say("Note: not running as Administrator - cannot control elevated windows/UAC (see README).")
        if autostart and cfg.get("token"):
            self.root.after(500, self._toggle)

    # ---- helpers ----------------------------------------------------------
    def _mode(self):
        host = self.v["mode"].get() == "host"
        (self.host_box if host else self.client_box).pack(fill="x", padx=8, pady=3, after=self.root.winfo_children()[0])
        (self.client_box if host else self.host_box).pack_forget()

    def _add(self):
        n = self.new_name.get().strip()
        if not n:
            return
        self._remove(n)
        self.layout.insert("end", f"{n} -> {self.new_side.get()}")

    def _remove(self, name=None):
        sel = [name] if isinstance(name, str) else [self.layout.get(i).split(" -> ")[0] for i in self.layout.curselection()]
        for i in reversed(range(self.layout.size())):
            if self.layout.get(i).split(" -> ")[0] in sel:
                self.layout.delete(i)

    def _discover(self):
        def work():
            res = discover()
            self.root.after(0, lambda: self._show_found(res))
        threading.Thread(target=work, daemon=True).start()
        self._say("Searching LAN for hosts...")

    def _show_found(self, res):
        self._found = res
        self.found["values"] = [f"{h['name']}  ({h['ip']}:{h['port']})" for h in res]
        self._say(f"Found {len(res)} host(s)")
        if res:
            self.found.current(0)
            self._pick()

    def _pick(self, _e=None):
        i = self.found.current()
        if i >= 0:
            self.v["server"].set(self._found[i]["ip"])
            self.v["port"].set(str(self._found[i]["port"]))

    def _say(self, s):
        self.log.config(state="normal")
        self.log.insert("end", s + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def _tick(self):
        try:
            while True:
                self._say(self.logq.get_nowait())
        except queue.Empty:
            pass
        if self.engine and self.v["mode"].get() == "host":
            names = ", ".join(self.engine.sessions) or "none"
            self.status.config(text=f"Hosting - connected: {names}")
        self.root.after(250, self._tick)

    def _collect(self):
        cfg = dict(self.cfg)
        for k in ("mode", "name", "token", "server"):
            cfg[k] = self.v[k].get().strip()
        cfg["port"] = int(self.v["port"].get())
        cfg["share_keyboard"] = self.kb.get()
        cfg["layout"] = dict(self.layout.get(i).split(" -> ") for i in range(self.layout.size()))
        return cfg

    def _toggle(self):
        if self.engine:
            self.engine.stop()
            self.engine = None
            self.btn.config(text="Start")
            self.status.config(text="Stopped")
            return
        try:
            cfg = self._collect()
            if len(cfg["token"]) < 8:
                raise ValueError("Pairing token must be at least 8 characters (use Generate).")
            C.save(cfg)
            self.cfg = cfg
            from .host import Host
            from .client import Client
            if cfg["mode"] == "host":
                self.engine = Host(cfg)
            else:
                if not cfg["server"]:
                    raise ValueError("Enter the host address or press Discover.")
                self.engine = Client(cfg, on_state=lambda s: self.root.after(0, lambda: self.status.config(text=f"Client: {s}")))
            self.engine.start()
            self.btn.config(text="Stop")
        except Exception as e:      # noqa: BLE001 - show any startup error to the user
            self.engine = None
            messagebox.showerror("MouseShare", str(e))

    def _quit(self):
        if self.engine:
            self.engine.stop()
        self.root.destroy()

    def run(self):
        self.root.mainloop()
