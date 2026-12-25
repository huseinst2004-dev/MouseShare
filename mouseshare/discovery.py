"""LAN auto-discovery: hosts broadcast a small beacon; clients listen for it.
The beacon carries no secret (name + port only); authentication is the token handshake."""
import json
import socket
import threading
import time

from .config import DISCOVERY_PORT

TAG = b"MSH1B"


class Beacon(threading.Thread):
    def __init__(self, name: str, port: int):
        super().__init__(daemon=True)
        self.payload = TAG + json.dumps({"name": name, "port": port}).encode()
        self._halt = threading.Event()

    def run(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        while not self._halt.is_set():
            try:
                s.sendto(self.payload, ("255.255.255.255", DISCOVERY_PORT))
            except OSError:
                pass
            self._halt.wait(2.0)
        s.close()

    def stop(self):
        self._halt.set()


def discover(timeout: float = 3.5) -> list:
    """Listen for beacons; returns [{'name','ip','port'}, ...]."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", DISCOVERY_PORT))
    found = {}
    end = time.time() + timeout
    while time.time() < end:
        s.settimeout(max(0.1, end - time.time()))
        try:
            data, addr = s.recvfrom(512)
        except (socket.timeout, OSError):
            break
        if data.startswith(TAG):
            try:
                info = json.loads(data[len(TAG):])
                found[addr[0]] = {"name": str(info["name"]), "ip": addr[0], "port": int(info["port"])}
            except (ValueError, KeyError):
                pass
    s.close()
    return list(found.values())
