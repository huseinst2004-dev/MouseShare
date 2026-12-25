"""Configuration load/save. Stored in %APPDATA%\\MouseShare\\config.json."""
import json
import os
import secrets
import socket
from pathlib import Path

DEFAULT_PORT = 24801
DISCOVERY_PORT = 24802
SIDES = ("left", "right", "top", "bottom")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}

DEFAULTS = {
    "mode": "host",              # host | client
    "name": socket.gethostname(),
    "port": DEFAULT_PORT,
    "token": "",                 # pairing token (shared secret)
    "server": "",                # client: host IP / name
    "layout": {},                # host: {client_name: side}
    "share_keyboard": False,     # host: forward keyboard too
    "sync_clipboard": True,      # text clipboard follows the cursor
    "sensitivity": 1.0,          # client: extra speed multiplier
}


def config_path() -> Path:
    base = Path(os.environ.get("APPDATA", "."))
    return base / "MouseShare" / "config.json"


def load() -> dict:
    cfg = dict(DEFAULTS)
    p = config_path()
    if p.exists():
        try:
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return cfg


def save(cfg: dict) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def generate_token() -> str:
    """12 chars from a 32-letter alphabet (~60 bits), grouped for easy typing."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    raw = "".join(secrets.choice(alphabet) for _ in range(12))
    return "-".join(raw[i:i + 4] for i in range(0, 12, 4))
