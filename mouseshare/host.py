"""Host: accepts clients, owns the layout, decides who has the cursor."""
import logging
import queue
import random
import socket
import struct
import threading
import time

from . import protocol as P
from . import winapi as w
from .config import OPPOSITE
from .discovery import Beacon

log = logging.getLogger("mouseshare.host")
EXIT_MARGIN = 12


class Session:
    def __init__(self, name, sock, stream, sid):
        self.name, self.sock, self.stream, self.sid = name, sock, stream, sid
        self.key = stream.key
        self.udp_addr = None
        self.udp_last_seq = -1
        self.udp_tx = 0
        self.info = {}
        self.last_ping = 0.0


class Host:
    def __init__(self, cfg, capture_factory=None):
        self.cfg = cfg
        self.psk = P.derive_psk(cfg["token"])
        self.sessions = {}                  # name -> Session
        self.by_sid = {}
        self.lock = threading.RLock()
        self.q = queue.Queue()
        self.wake = threading.Event()
        self.active = None                  # Session that currently owns the cursor
        self.epoch = 0
        self._resend = 0
        self._last_sent = None
        self._run = threading.Event()
        self._srv = self._udp = self._beacon = None
        factory = capture_factory or self._default_capture
        self.capture = factory(self.q.put, self.wake, self._failsafe)

    def _default_capture(self, emit, wake, failsafe):
        from .capture import InputCapture
        return InputCapture(emit, wake, failsafe, self.cfg.get("share_keyboard", False))

    # ---- lifecycle -----------------------------------------------------
    def start(self):
        port = int(self.cfg["port"])
        self._run.set()
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("0.0.0.0", port))
        self._srv.listen(8)
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp.bind(("0.0.0.0", port))
        self._beacon = Beacon(self.cfg["name"], port)
        self._beacon.start()
        for fn in (self._accept_loop, self._udp_loop, self._sender_loop):
            threading.Thread(target=fn, daemon=True).start()
        self.capture.start()
        log.info("Host '%s' listening on port %d (TCP+UDP). Fail-safe: Ctrl+Alt+Esc or Scroll Lock",
                 self.cfg["name"], port)

    def stop(self):
        self._run.clear()
        self.wake.set()
        if self.capture.remote:
            self.capture.leave_remote(*self.capture.exit_pos)
        self.capture.stop()
        if self._beacon:
            self._beacon.stop()
        for s in (self._srv, self._udp):
            try:
                s.close()
            except OSError:
                pass
        with self.lock:
            for sess in list(self.sessions.values()):
                self._close(sess)
        log.info("Host stopped")

    # ---- connections ---------------------------------------------------
    def _accept_loop(self):
        while self._run.is_set():
            try:
                sock, addr = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock, addr), daemon=True).start()

    def _serve(self, sock, addr):
        sess = None
        try:
            sock.settimeout(5)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            try:
                name, key = P.host_handshake(sock, self.psk)
            except (P.AuthError, ConnectionError, socket.timeout, OSError) as e:
                log.warning("Rejected %s: %s", addr[0], e)
                time.sleep(0.5)             # slow down token guessing
                return
            if name not in self.cfg["layout"]:
                log.warning("Client '%s' (%s) authenticated but is not in the layout", name, addr[0])
                return
            stream = P.SecureStream(sock, key, True)
            sid = random.getrandbits(32)
            while sid in self.by_sid:
                sid = random.getrandbits(32)
            l, t, wd, ht = w.virtual_rect()
            stream.send({"t": "welcome", "sid": sid, "w": wd, "h": ht, "dpi": w.system_dpi()})
            info = stream.recv()
            sess = Session(name, sock, stream, sid)
            sess.info = info
            sock.settimeout(6)              # heartbeat timeout
            with self.lock:
                old = self.sessions.get(name)
                if old:
                    self._close(old)
                self.sessions[name] = sess
                self.by_sid[sid] = sess
                self._update_sides()
            log.info("Client '%s' connected from %s (%s of this PC)", name, addr[0], self.cfg["layout"][name])
            while self._run.is_set():
                msg = stream.recv()
                t = msg.get("t")
                if t == "back":
                    self.q.put(("back", sess, float(msg.get("f", 0.5))))
                    self.wake.set()
                elif t == "clip" and self.cfg.get("sync_clipboard", False):
                    w.set_clipboard_text(str(msg.get("d", "")))
        except (ConnectionError, socket.timeout, OSError, ValueError) as e:
            if sess:
                log.info("Client '%s' disconnected (%s)", sess.name, e)
        finally:
            if sess:
                with self.lock:
                    if self.sessions.get(sess.name) is sess:
                        del self.sessions[sess.name]
                        self.by_sid.pop(sess.sid, None)
                        self._update_sides()
                if self.active is sess:
                    self.active = None
                    self.capture.leave_remote(*self.capture.exit_pos)
            try:
                sock.close()
            except OSError:
                pass

    def _close(self, sess):
        try:
            sess.sock.close()
        except OSError:
            pass

    def _update_sides(self):
        self.capture.sides = {self.cfg["layout"][n] for n in self.sessions if n in self.cfg["layout"]}

    def _by_side(self, side):
        with self.lock:
            for n, s in self.sessions.items():
                if self.cfg["layout"].get(n) == side:
                    return s
        return None

    # ---- UDP -----------------------------------------------------------
    def _udp_loop(self):
        while self._run.is_set():
            try:
                data, addr = self._udp.recvfrom(1024)
            except OSError:
                return
            sid = P.udp_sid(data)
            sess = self.by_sid.get(sid)
            if not sess:
                continue
            res = P.udp_unpack(sess.key, b"UDPC", data)
            if res and res[0] > sess.udp_last_seq:      # drop late/replayed packets
                sess.udp_last_seq = res[0]
                sess.udp_addr = addr

    # ---- sender (single thread => ordered, coalesced) -------------------
    def _sender_loop(self):
        while self._run.is_set():
            self.wake.wait(0.03 if self._resend else 0.25)
            self.wake.clear()
            try:
                while True:
                    self._handle(self.q.get_nowait())
            except queue.Empty:
                pass
            except Exception:
                log.exception("sender error")
            try:
                self._pump()
            except Exception:
                log.exception("pump error")

    def _tcp(self, sess, obj):
        try:
            sess.stream.send(obj)
            return True
        except (OSError, ConnectionError):
            self._close(sess)
            return False

    def _handle(self, item):
        kind = item[0]
        if kind == "edge":
            _, side, frac = item
            sess = self._by_side(side)
            if not sess:
                self.capture.leave_remote(*self.capture.exit_pos)
                return
            self.epoch = (self.epoch + 1) & 0xFFFF
            ratio = (sess.info.get("dpi", 96) / 96.0) / (w.system_dpi() / 96.0) * float(self.cfg.get("sensitivity", 1.0))
            ok = self._tcp(sess, {"t": "enter", "ep": self.epoch, "e": OPPOSITE[side], "f": frac, "sc": ratio})
            if ok:
                self.active, self._last_sent, self._resend = sess, None, 0
                if self.cfg.get("sync_clipboard", False):
                    txt = w.get_clipboard_text()
                    if txt:
                        self._tcp(sess, {"t": "clip", "d": txt})
            else:
                self.capture.leave_remote(*self.capture.exit_pos)
        elif kind == "back":
            _, sess, frac = item
            if self.active is sess:
                self._return(frac)
        elif kind == "leave":
            if item[1]:
                self._tcp(item[1], {"t": "leave"})
        elif self.active:
            a, cx, cy = self.active, self.capture.cum_x, self.capture.cum_y
            if kind == "btn":
                self._tcp(a, {"t": "btn", "ep": self.epoch, "b": item[1], "d": item[2], "x": item[3], "y": item[4]})
            elif kind == "wheel":
                self._tcp(a, {"t": "wheel", "ep": self.epoch, "v": item[1], "h": item[2], "x": item[3], "y": item[4]})
            elif kind == "key":
                self._tcp(a, {"t": "key", "vk": item[1], "sc": item[2], "ext": item[3], "up": item[4]})

    def _pump(self):
        now = time.time()
        with self.lock:
            sessions = list(self.sessions.values())
        for s in sessions:                  # heartbeat
            if now - s.last_ping > 1.0:
                s.last_ping = now
                self._tcp(s, {"t": "ping"})
        a = self.active
        if a and self.capture.remote:
            cur = (self.capture.cum_x, self.capture.cum_y)
            if cur != self._last_sent:
                self._last_sent, self._resend = cur, 3     # re-send a few times: UDP loss insurance
            if self._resend > 0:
                self._resend -= 1
                self._send_move(a, *cur)

    def _send_move(self, sess, x, y):
        if sess.udp_addr:
            sess.udp_tx += 1
            pkt = P.udp_pack(sess.key, b"UDPH", sess.sid, sess.udp_tx, struct.pack("<BHii", P.UDP_MOVE, self.epoch, x, y))
            try:
                self._udp.sendto(pkt, sess.udp_addr)
                return
            except OSError:
                pass
        self._tcp(sess, {"t": "mv", "ep": self.epoch, "x": x, "y": y})   # fallback if UDP unavailable

    # ---- returning control ---------------------------------------------
    def _return(self, frac):
        l, t, wd, ht = w.virtual_rect()
        side, m = self.capture.target_side, EXIT_MARGIN
        if side == "right":
            pos = (l + wd - 1 - m, t + frac * (ht - 1))
        elif side == "left":
            pos = (l + m, t + frac * (ht - 1))
        elif side == "top":
            pos = (l + frac * (wd - 1), t + m)
        else:
            pos = (l + frac * (wd - 1), t + ht - 1 - m)
        self.active = None
        self.capture.leave_remote(int(pos[0]), int(pos[1]))

    def _failsafe(self):
        """Called straight from the hook/hotkey thread: must never touch the network."""
        sess, self.active = self.active, None
        if self.capture.remote:
            self.capture.leave_remote(*self.capture.exit_pos)
        self.q.put(("leave", sess))
        self.wake.set()
