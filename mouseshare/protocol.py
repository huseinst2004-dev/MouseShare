"""Wire protocol: token-based mutual auth, AES-256-GCM TCP stream, AES-GCM UDP datagrams.

Handshake (TCP, plaintext but authenticated with HMAC keyed by the pairing token):
  C -> H : "MSH1" | nc(16) | len(name) | name
  H -> C : nh(16) | HMAC(psk, "H"|nc|nh|name)
  C -> H : HMAC(psk, "C"|nc|nh|name)
Session key = HMAC(psk, "K"|nc|nh). The token itself never crosses the wire.
After that every TCP frame is  len(4) | AESGCM(nonce = dir(4)|counter(8)).
UDP datagram: sid(4) | seq(8) | AESGCM(nonce = dir(4)|seq(8), aad = sid|seq).
"""
import hashlib
import hmac
import json
import os
import socket
import struct
import threading

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"MSH1"
MAX_FRAME = 1 << 16


class AuthError(Exception):
    pass


def derive_psk(token: str) -> bytes:
    return hashlib.scrypt(token.strip().upper().encode(), salt=b"mouseshare-v1",
                          n=2 ** 14, r=8, p=1, dklen=32)


def _mac(psk: bytes, *parts: bytes) -> bytes:
    return hmac.new(psk, b"".join(parts), hashlib.sha256).digest()


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed")
        buf += chunk
    return bytes(buf)


class SecureStream:
    """Encrypted, ordered JSON-message channel over a connected TCP socket."""

    def __init__(self, sock: socket.socket, key: bytes, is_host: bool):
        self.sock = sock
        self.key = key
        self._aes = AESGCM(key)
        self._tx_tag = b"TCPH" if is_host else b"TCPC"
        self._rx_tag = b"TCPC" if is_host else b"TCPH"
        self._tx = 0
        self._rx = 0
        self._lock = threading.Lock()

    def send(self, obj: dict) -> None:
        data = json.dumps(obj, separators=(",", ":")).encode()
        with self._lock:
            nonce = self._tx_tag + struct.pack("<Q", self._tx)
            self._tx += 1
            ct = self._aes.encrypt(nonce, data, None)
            self.sock.sendall(struct.pack("<I", len(ct)) + ct)

    def recv(self) -> dict:
        (n,) = struct.unpack("<I", recv_exact(self.sock, 4))
        if n > MAX_FRAME:
            raise ConnectionError("frame too large")
        ct = recv_exact(self.sock, n)
        nonce = self._rx_tag + struct.pack("<Q", self._rx)
        self._rx += 1
        try:
            return json.loads(self._aes.decrypt(nonce, ct, None))
        except InvalidTag:
            raise ConnectionError("bad frame (tampered, replayed or wrong key)")


def client_handshake(sock: socket.socket, psk: bytes, name: str) -> bytes:
    nb = name.encode()[:64]
    nc = os.urandom(16)
    sock.sendall(MAGIC + nc + bytes([len(nb)]) + nb)
    try:
        reply = recv_exact(sock, 16 + 32)
    except ConnectionError:
        raise AuthError("host closed the connection (wrong token or name not in layout?)")
    nh, proof_h = reply[:16], reply[16:]
    if not hmac.compare_digest(proof_h, _mac(psk, b"H", nc, nh, nb)):
        raise AuthError("host failed authentication (token mismatch)")
    sock.sendall(_mac(psk, b"C", nc, nh, nb))
    return _mac(psk, b"K", nc, nh)


def host_handshake(sock: socket.socket, psk: bytes) -> tuple:
    """Returns (client_name, session_key). Raises AuthError on any failure."""
    head = recv_exact(sock, 4 + 16 + 1)
    if head[:4] != MAGIC:
        raise AuthError("not a MouseShare client")
    nc, ln = head[4:20], head[20]
    nb = recv_exact(sock, ln)
    nh = os.urandom(16)
    sock.sendall(nh + _mac(psk, b"H", nc, nh, nb))
    proof_c = recv_exact(sock, 32)
    if not hmac.compare_digest(proof_c, _mac(psk, b"C", nc, nh, nb)):
        raise AuthError("bad pairing token")
    return nb.decode(errors="replace"), _mac(psk, b"K", nc, nh)


# ---------------------------------------------------------------- UDP

UDP_MOVE = 1   # <B H i i> type, epoch, cum_x, cum_y   (host -> client)
UDP_PING = 2   # <B>       keep-alive / address registration (client -> host)


def udp_pack(key: bytes, tag: bytes, sid: int, seq: int, payload: bytes) -> bytes:
    hdr = struct.pack("<IQ", sid, seq)
    return hdr + AESGCM(key).encrypt(tag + struct.pack("<Q", seq), payload, hdr)


def udp_sid(data: bytes):
    return struct.unpack_from("<I", data)[0] if len(data) >= 12 + 16 else None


def udp_unpack(key: bytes, tag: bytes, data: bytes):
    """Returns (seq, payload) or None if forged/corrupt."""
    if len(data) < 12 + 16:
        return None
    hdr = data[:12]
    _, seq = struct.unpack("<IQ", hdr)
    try:
        return seq, AESGCM(key).decrypt(tag + struct.pack("<Q", seq), data[12:], hdr)
    except InvalidTag:
        return None
