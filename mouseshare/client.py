"""Client: connects to the host, injects the received input, auto-reconnects."""
import logging
import socket
import struct
import threading
import time

from . import protocol as P
from . import winapi as w

log = logging.getLogger("mouseshare.client")


class Client:
    def __init__(self, cfg, injector=None, on_state=None):
        self.cfg = cfg
        self.psk = P.derive_psk(cfg["token"])
        if injector is None:
            from .injector import Injector
            injector = Injector()
        self.inj = injector
        self.on_state = on_state or (lambda s: None)
        self._run = threading.Event()
        self._sock = None
        self.connected = False

    def start(self):
        self._run.set()
        threading.Thread(target=self._loop, daemon=True, name="client").start()

    def stop(self):
        self._run.clear()
        try:
            self._sock and self._sock.close()
        except OSError:
            pass
        self.inj.leave()

    # ---- reconnect loop -------------------------------------------------
    def _loop(self):
        delay = 1.0
        while self._run.is_set():
            try:
                self.on_state("connecting")
                self._session()
                delay = 1.0
            except P.AuthError as e:
                log.error("Auth failed: %s", e)
                delay = 5.0
            except (OSError, ConnectionError, ValueError) as e:
                log.info("Connection lost: %s", e)
            finally:
                self.connected = False
                self.inj.leave()
                self.on_state("disconnected")
            if self._run.is_set():
                time.sleep(delay)
                delay = min(delay * 2, 5.0)

    def _session(self):
        host, port = self.cfg["server"], int(self.cfg["port"])
        sock = socket.create_connection((host, port), timeout=5)
        self._sock = sock
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        key = P.client_handshake(sock, self.psk, self.cfg["name"])
        stream = P.SecureStream(sock, key, False)
        sock.settimeout(6)                  # host pings every 1s
        welcome = stream.recv()
        if welcome.get("t") != "welcome":
            raise ConnectionError("unexpected reply: %s" % welcome)
        sid = welcome["sid"]
        l, t, wd, ht = w.virtual_rect()
        stream.send({"t": "info", "w": wd, "h": ht, "dpi": w.system_dpi()})
        self.connected = True
        self.on_state("connected")
        log.info("Connected to %s:%d", host, port)

        stop = threading.Event()
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.settimeout(0.5)
        threading.Thread(target=self._udp_rx, args=(udp, key, stream, stop), daemon=True).start()
        threading.Thread(target=self._ping, args=(udp, key, sid, (host, port), stream, stop), daemon=True).start()
        try:
            while self._run.is_set():
                self._on_msg(stream, stream.recv())
        finally:
            stop.set()
            udp.close()
            sock.close()

    def _ping(self, udp, key, sid, addr, stream, stop):
        seq = 0
        while not stop.wait(0.5):           # UDP ping registers our address + keeps NAT/firewall open
            seq += 1
            try:
                udp.sendto(P.udp_pack(key, b"UDPC", sid, seq, bytes([P.UDP_PING])), addr)
                if seq % 2 == 0:
                    stream.send({"t": "ping"})
            except OSError:
                return

    def _udp_rx(self, udp, key, stream, stop):
        last = -1
        while not stop.is_set():
            try:
                data, _ = udp.recvfrom(1024)
            except socket.timeout:
                continue
            except OSError:
                return
            res = P.udp_unpack(key, b"UDPH", data)
            if not res or res[0] <= last:
                continue                    # forged, replayed or late: ignore
            last = res[0]
            if len(res[1]) == 11 and res[1][0] == P.UDP_MOVE:
                _, ep, x, y = struct.unpack("<BHii", res[1])
                self._move(stream, ep, x, y)

    # ---- message handling -------------------------------------------------
    def _move(self, stream, ep, x, y):
        back = self.inj.apply_cum(ep, x, y)
        if back is not None:
            try:
                self._send_clip(stream)
                stream.send({"t": "back", "f": back})
            except OSError:
                pass

    def _send_clip(self, stream):
        if self.cfg.get("sync_clipboard", False):
            txt = w.get_clipboard_text()
            if txt:
                stream.send({"t": "clip", "d": txt})

    def _on_msg(self, stream, m):
        t = m.get("t")
        if t == "clip":
            if self.cfg.get("sync_clipboard", False):
                w.set_clipboard_text(str(m.get("d", "")))
        if t == "enter":
            self.inj.enter(m["ep"], m["e"], m["f"], m.get("sc", 1.0))
        elif t == "mv":
            self._move(stream, m["ep"], m["x"], m["y"])
        elif t == "btn":
            self._move(stream, m["ep"], m["x"], m["y"])
            self.inj.button(m["b"], m["d"])
        elif t == "wheel":
            self._move(stream, m["ep"], m["x"], m["y"])
            self.inj.wheel(m["v"], m["h"])
        elif t == "key":
            self.inj.key(m["vk"], m["sc"], m["ext"], m["up"])
        elif t == "leave":
            was = self.inj.active
            self.inj.leave()
            if was:
                self._send_clip(stream)
