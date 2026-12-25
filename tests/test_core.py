"""Loopback end-to-end test: real Host + Client over real sockets, fake hooks/injection.
Run:  python -m unittest discover -s tests -v   (from the MouseShare folder)"""
import os
import queue
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mouseshare import protocol as P
from mouseshare.host import Host
from mouseshare.client import Client

PORT, TOKEN = 24911, "TEST-TOKEN-1234"


class FakeCapture:
    def __init__(self, emit, wake, failsafe):
        self.emit, self.wake, self.failsafe = emit, wake, failsafe
        self.sides, self.remote = set(), False
        self.cum_x = self.cum_y = 0
        self.exit_pos, self.target_side, self.left_at = (100, 100), None, None

    def start(self): pass
    def stop(self): pass

    def leave_remote(self, x, y):
        self.remote, self.left_at = False, (x, y)


class FakeInjector:
    def __init__(self):
        self.calls = queue.Queue()
        self.active, self.epoch = False, -1
        self.back_after = None

    def enter(self, ep, edge, f, sc):
        self.active, self.epoch = True, ep
        self.calls.put(("enter", edge, round(f, 2)))

    def leave(self):
        self.active = False

    def apply_cum(self, ep, x, y):
        if not self.active or ep != self.epoch:
            return None
        self.calls.put(("move", x, y))
        return self.back_after

    def button(self, b, d): self.calls.put(("btn", b, d))
    def wheel(self, v, h): self.calls.put(("wheel", v, h))
    def key(self, *a): self.calls.put(("key",) + a)


class Tests(unittest.TestCase):
    def test_crypto_roundtrip_and_tamper(self):
        key = os.urandom(32)
        pkt = P.udp_pack(key, b"UDPH", 7, 5, b"hello-payload")
        self.assertEqual(P.udp_unpack(key, b"UDPH", pkt), (5, b"hello-payload"))
        bad = bytearray(pkt); bad[-1] ^= 1
        self.assertIsNone(P.udp_unpack(key, b"UDPH", bytes(bad)))
        self.assertIsNone(P.udp_unpack(os.urandom(32), b"UDPH", pkt))

    def _get(self, inj, kind, timeout=3):
        end = time.time() + timeout
        while time.time() < end:
            try:
                c = inj.calls.get(timeout=0.2)
            except queue.Empty:
                continue
            if c[0] == kind:
                return c
        self.fail("timeout waiting for " + kind)

    def test_end_to_end(self):
        hcfg = {"name": "H", "port": PORT, "token": TOKEN, "layout": {"C1": "right"}}
        host = Host(hcfg, capture_factory=FakeCapture)
        host.start()
        inj = FakeInjector()
        cl = Client({"name": "C1", "port": PORT, "token": TOKEN, "server": "127.0.0.1"}, injector=inj)
        cl.start()
        try:
            for _ in range(50):
                if "right" in host.capture.sides:
                    break
                time.sleep(0.1)
            self.assertIn("right", host.capture.sides, "client never connected")

            for _ in range(30):                   # wait for the client's first UDP ping
                if next(iter(host.sessions.values())).udp_addr:
                    break
                time.sleep(0.1)

            # cursor hits the right edge at 50% height
            cap = host.capture
            cap.remote, cap.target_side = True, "right"
            cap.emit(("edge", "right", 0.5)); cap.wake.set()
            self.assertEqual(self._get(inj, "enter"), ("enter", "left", 0.5))

            cap.cum_x, cap.cum_y = 40, -7
            cap.wake.set()
            for _ in range(20):                                       # via UDP; skip the initial (0,0)
                if self._get(inj, "move")[1:] == (40, -7):
                    break
            else:
                self.fail("move (40,-7) never arrived")
            self.assertIsNotNone(next(iter(host.sessions.values())).udp_addr, "UDP path not registered")

            cap.emit(("btn", "l", 1, 40, -7)); cap.wake.set()
            self.assertEqual(self._get(inj, "btn"), ("btn", "l", 1))
            cap.emit(("wheel", -120, False, 40, -7)); cap.wake.set()
            self.assertEqual(self._get(inj, "wheel"), ("wheel", -120, False))

            # client pushes back through its left edge
            inj.back_after = 0.25
            cap.cum_x = 10; cap.wake.set()
            for _ in range(30):
                if cap.left_at:
                    break
                time.sleep(0.1)
            self.assertIsNotNone(cap.left_at, "host did not take control back")
            self.assertFalse(cap.remote)

            # fail-safe path
            cap.left_at, cap.remote = None, True
            host.active = next(iter(host.sessions.values()))
            host._failsafe()
            self.assertIsNotNone(cap.left_at)
        finally:
            cl.stop(); host.stop()

    def test_wrong_token_rejected(self):
        host = Host({"name": "H", "port": PORT + 1, "token": TOKEN, "layout": {"C1": "right"}},
                    capture_factory=FakeCapture)
        host.start()
        cl = Client({"name": "C1", "port": PORT + 1, "token": "WRONG-TOKEN-9999", "server": "127.0.0.1"},
                    injector=FakeInjector())
        cl.start()
        try:
            time.sleep(2)
            self.assertFalse(cl.connected)
            self.assertEqual(host.sessions, {})
        finally:
            cl.stop(); host.stop()


if __name__ == "__main__":
    unittest.main()
