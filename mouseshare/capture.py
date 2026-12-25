"""Host side: low-level mouse (and optional keyboard) hooks.

While the cursor is local we only watch for the screen edge. After crossing, `remote`
is True: every event is swallowed, the real cursor is re-centred, and motion is
accumulated into cum_x/cum_y (cumulative deltas => lost/late UDP packets self-heal).
The hook callbacks must stay tiny (Windows kills slow hooks), so they only update
counters and push items onto a queue consumed by the host's sender thread.
"""
import ctypes
import logging
import threading
import time
from ctypes import wintypes as wt

from . import winapi as w

log = logging.getLogger("mouseshare.capture")

_BTN = {
    w.WM_LBUTTONDOWN: ("l", 1), w.WM_LBUTTONUP: ("l", 0),
    w.WM_RBUTTONDOWN: ("r", 1), w.WM_RBUTTONUP: ("r", 0),
    w.WM_MBUTTONDOWN: ("m", 1), w.WM_MBUTTONUP: ("m", 0),
}
_CTRL, _ALT = {0xA2, 0xA3, 0x11}, {0xA4, 0xA5, 0x12}


class InputCapture:
    def __init__(self, emit, wake, on_failsafe, share_keyboard=False):
        self.emit, self.wake, self.on_failsafe = emit, wake, on_failsafe
        self.share_keyboard = share_keyboard
        self.sides = set()          # sides that currently have a connected client
        self.remote = False
        self.cum_x = self.cum_y = 0
        self.target_side = None
        self.exit_pos = (0, 0)
        self._cx, self._cy = 0, 0
        self._rect, self._rect_t = (0, 0, 1, 1), 0.0
        self._ctrl = self._alt = False
        self._local_down = set()
        self._tid = None
        self._ready = threading.Event()
        self._thread = None
        self._mproc = w.HOOKPROC(self._mouse_proc)   # keep refs alive
        self._kproc = w.HOOKPROC(self._kbd_proc)

    # ---- control -------------------------------------------------------
    def start(self):
        self._cx, self._cy = w.primary_center()
        self._thread = threading.Thread(target=self._run, daemon=True, name="hooks")
        self._thread.start()
        if not self._ready.wait(5):
            raise RuntimeError("could not install input hooks")

    def stop(self):
        if self._tid:
            w.user32.PostThreadMessageW(self._tid, w.WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(2)

    def leave_remote(self, x, y):
        """Give the real cursor back to this PC at (x, y)."""
        self.remote = False
        w.set_cursor_pos(x, y)

    # ---- hook thread ---------------------------------------------------
    def _run(self):
        self._tid = w.kernel32.GetCurrentThreadId()
        hmod = w.kernel32.GetModuleHandleW(None)
        mh = w.user32.SetWindowsHookExW(w.WH_MOUSE_LL, self._mproc, hmod, 0)
        kh = None
        if self.share_keyboard:
            kh = w.user32.SetWindowsHookExW(w.WH_KEYBOARD_LL, self._kproc, hmod, 0)
        if not mh:
            log.error("SetWindowsHookEx(mouse) failed: %s", ctypes.get_last_error())
        # Fail-safe hotkeys (work even if the mouse is captured).
        w.user32.RegisterHotKey(None, 1, w.MOD_CONTROL | w.MOD_ALT | w.MOD_NOREPEAT, w.VK_ESCAPE)
        w.user32.RegisterHotKey(None, 2, w.MOD_NOREPEAT, w.VK_SCROLL)
        self._ready.set()
        msg = wt.MSG()
        while w.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == w.WM_HOTKEY:
                self._failsafe()
        w.user32.UnregisterHotKey(None, 1)
        w.user32.UnregisterHotKey(None, 2)
        if mh:
            w.user32.UnhookWindowsHookEx(mh)
        if kh:
            w.user32.UnhookWindowsHookEx(kh)

    def _failsafe(self):
        if self.remote:
            log.warning("FAIL-SAFE hotkey: control returned to this PC")
        self.on_failsafe()

    def _refresh_rect(self):
        now = time.time()
        if now - self._rect_t > 2:
            self._rect, self._rect_t = w.virtual_rect(), now
            self._cx, self._cy = w.primary_center()

    # ---- mouse ---------------------------------------------------------
    def _mouse_proc(self, nCode, wParam, lParam):
        if nCode == 0:
            try:
                ms = ctypes.cast(lParam, ctypes.POINTER(w.MSLLHOOKSTRUCT)).contents
                if not (ms.flags & 1) and self._handle_mouse(wParam, ms):
                    return 1
            except Exception:
                log.exception("mouse hook error")
        return w.user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _handle_mouse(self, msg, ms) -> bool:
        if not self.remote:
            if msg == w.WM_MOUSEMOVE and self.sides:
                self._check_edge(ms.pt.x, ms.pt.y)
            return self.remote
        # ---- remote: swallow everything and forward ----
        if msg == w.WM_MOUSEMOVE:
            dx, dy = ms.pt.x - self._cx, ms.pt.y - self._cy
            if dx or dy:
                self.cum_x += dx
                self.cum_y += dy
                w.set_cursor_pos(self._cx, self._cy)
                self.wake.set()
        elif msg in _BTN:
            name, down = _BTN[msg]
            self.emit(("btn", name, down, self.cum_x, self.cum_y))
        elif msg in (w.WM_XBUTTONDOWN, w.WM_XBUTTONUP):
            name = "x1" if (ms.mouseData >> 16) == 1 else "x2"
            self.emit(("btn", name, int(msg == w.WM_XBUTTONDOWN), self.cum_x, self.cum_y))
        elif msg in (w.WM_MOUSEWHEEL, w.WM_MOUSEHWHEEL):
            delta = ctypes.c_short(ms.mouseData >> 16).value
            self.emit(("wheel", delta, msg == w.WM_MOUSEHWHEEL, self.cum_x, self.cum_y))
        return True

    def _check_edge(self, x, y):
        self._refresh_rect()
        l, t, wd, ht = self._rect
        r, b = l + wd - 1, t + ht - 1
        side = frac = None
        if x >= r and "right" in self.sides:
            side, frac = "right", (y - t) / max(1, ht - 1)
        elif x <= l and "left" in self.sides:
            side, frac = "left", (y - t) / max(1, ht - 1)
        elif y <= t and "top" in self.sides:
            side, frac = "top", (x - l) / max(1, wd - 1)
        elif y >= b and "bottom" in self.sides:
            side, frac = "bottom", (x - l) / max(1, wd - 1)
        if side is None:
            return
        # Don't hijack a drag in progress.
        if w.user32.GetAsyncKeyState(w.VK_LBUTTON) & 0x8000 or \
           w.user32.GetAsyncKeyState(w.VK_RBUTTON) & 0x8000:
            return
        self.exit_pos = (x, y)
        self.target_side = side
        self.cum_x = self.cum_y = 0
        self.remote = True
        w.set_cursor_pos(self._cx, self._cy)
        self.emit(("edge", side, min(1.0, max(0.0, frac))))

    # ---- keyboard (optional) ------------------------------------------
    def _kbd_proc(self, nCode, wParam, lParam):
        if nCode == 0:
            try:
                kb = ctypes.cast(lParam, ctypes.POINTER(w.KBDLLHOOKSTRUCT)).contents
                if not (kb.flags & 0x10) and self._handle_key(wParam, kb):
                    return 1
            except Exception:
                log.exception("keyboard hook error")
        return w.user32.CallNextHookEx(None, nCode, wParam, lParam)

    def _handle_key(self, msg, kb) -> bool:
        vk = kb.vkCode
        down = msg in (w.WM_KEYDOWN, w.WM_SYSKEYDOWN)
        if vk in _CTRL:
            self._ctrl = down
        elif vk in _ALT:
            self._alt = down
        if not self.remote:
            (self._local_down.add if down else self._local_down.discard)(vk)
            return False
        # The hotkey API never sees swallowed keys, so detect the fail-safe here too.
        if down and ((vk == w.VK_ESCAPE and self._ctrl and self._alt) or vk == w.VK_SCROLL):
            self._failsafe()
            return True
        if not down and vk in self._local_down:   # key pressed before we took over
            self._local_down.discard(vk)
            return False                          # let the host see the release
        self.emit(("key", vk, kb.scanCode, bool(kb.flags & 1), not down))
        return True
