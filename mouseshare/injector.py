"""Client side: turns received events into real cursor/button/wheel/key input."""
import threading

from . import winapi as w
from .config import OPPOSITE  # noqa: F401  (re-exported for convenience)

ENTRY_MARGIN = 8   # px inside the screen where the cursor appears


class Injector:
    def __init__(self):
        self.lock = threading.RLock()
        self.active = False
        self.epoch = -1
        self.edge = "left"
        self.scale = 1.0
        self.x = self.y = 0.0
        self._last = (0, 0)
        self._btn = set()
        self._keys = {}

    # -- session --------------------------------------------------------
    def enter(self, epoch, edge, frac, scale):
        with self.lock:
            self.release_all()
            self.epoch, self.edge, self.scale = epoch, edge, scale
            l, t, wd, ht = w.virtual_rect()
            fx, fy = l + frac * (wd - 1), t + frac * (ht - 1)
            m = ENTRY_MARGIN
            self.x, self.y = {
                "left": (l + m, fy), "right": (l + wd - 1 - m, fy),
                "top": (fx, t + m), "bottom": (fx, t + ht - 1 - m),
            }[edge]
            self._last = (0, 0)
            self.active = True
            self._put_cursor()

    def leave(self):
        with self.lock:
            self.active = False
            self.release_all()

    def apply_cum(self, epoch, cx, cy):
        """Apply cumulative host deltas. Returns the fraction along the edge if the
        cursor pushed back through the entry edge (=> give control back), else None."""
        with self.lock:
            if not self.active or epoch != self.epoch:
                return None
            dx = (cx - self._last[0]) * self.scale
            dy = (cy - self._last[1]) * self.scale
            self._last = (cx, cy)
            l, t, wd, ht = w.virtual_rect()
            nx, ny = self.x + dx, self.y + dy
            back = None
            if self.edge == "left" and nx <= l:
                back = (ny - t) / max(1, ht - 1)
            elif self.edge == "right" and nx >= l + wd - 1:
                back = (ny - t) / max(1, ht - 1)
            elif self.edge == "top" and ny <= t:
                back = (nx - l) / max(1, wd - 1)
            elif self.edge == "bottom" and ny >= t + ht - 1:
                back = (nx - l) / max(1, wd - 1)
            self.x = min(max(nx, l), l + wd - 1)
            self.y = min(max(ny, t), t + ht - 1)
            self._put_cursor()
            if back is not None:
                self.active = False
                self.release_all()
                return min(1.0, max(0.0, back))
            return None

    def _put_cursor(self):
        rx, ry = round(self.x), round(self.y)
        w.set_cursor_pos(rx, ry)
        ax, ay = w.get_cursor_pos()
        if (ax, ay) != (rx, ry):          # landed in a monitor gap: resync
            self.x, self.y = float(ax), float(ay)

    # -- buttons / wheel / keys ----------------------------------------
    def button(self, name, down):
        if name not in w.BUTTON_FLAGS:
            return
        d, u, data = w.BUTTON_FLAGS[name]
        with self.lock:
            if not self.active:
                return
            w.send_mouse(d if down else u, data)
            (self._btn.add if down else self._btn.discard)(name)

    def wheel(self, delta, horizontal):
        with self.lock:
            if self.active:
                w.send_mouse(w.MOUSEEVENTF_HWHEEL if horizontal else w.MOUSEEVENTF_WHEEL, int(delta))

    def key(self, vk, scan, ext, up):
        with self.lock:
            if not self.active:
                return
            w.send_key(vk, scan, ext, up)
            if up:
                self._keys.pop(vk, None)
            else:
                self._keys[vk] = (scan, ext)

    def release_all(self):
        """Never leave a button/key stuck down after control moves away."""
        with self.lock:
            for name in list(self._btn):
                w.send_mouse(w.BUTTON_FLAGS[name][1], w.BUTTON_FLAGS[name][2])
            self._btn.clear()
            for vk, (scan, ext) in list(self._keys.items()):
                w.send_key(vk, scan, ext, True)
            self._keys.clear()
