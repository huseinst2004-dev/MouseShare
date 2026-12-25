"""MouseShare entry point.

  python main.py                  GUI
  python main.py --autostart      GUI, starts the saved mode immediately (used by the scheduled task)
  python main.py host             headless host from saved config
  python main.py client --server 192.168.1.20
"""
import argparse
import logging
import time

from mouseshare import config as C
from mouseshare import winapi


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", choices=["host", "client"])
    ap.add_argument("--server")
    ap.add_argument("--token")
    ap.add_argument("--autostart", action="store_true")
    a = ap.parse_args()
    winapi.set_dpi_aware()
    cfg = C.load()

    if a.mode is None:
        from mouseshare.ui import App
        App(cfg, autostart=a.autostart).run()
        return

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cfg["mode"] = a.mode
    if a.server:
        cfg["server"] = a.server
    if a.token:
        cfg["token"] = a.token
    if len(cfg["token"]) < 8:
        raise SystemExit("Set a pairing token (>= 8 chars) with --token or in the GUI first.")
    if a.mode == "host":
        from mouseshare.host import Host
        engine = Host(cfg)
    else:
        from mouseshare.client import Client
        engine = Client(cfg)
    engine.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        engine.stop()


if __name__ == "__main__":
    main()
