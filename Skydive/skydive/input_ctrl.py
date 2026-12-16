"""Input injection with coordinate normalization, pacing & user-override.

  * Model coords are 0-1000 normalized -> mapped to real display pixels.
  * Pacing honors the SEPARATE action-speed preset (Deliberate/Balanced/Fast).
  * User input always overrides: a stop flag set by the hotkey listener or a
    detected human mouse-move aborts in-flight motion between steps.
"""

from __future__ import annotations

import threading
import time
from typing import Optional

try:
    import pyautogui
    pyautogui.FAILSAFE = True          # slam mouse to corner = hardware kill
    pyautogui.PAUSE = 0.0
    _HAS_GUI = True
except Exception:                      # headless box / no display
    _HAS_GUI = False


class InputController:
    def __init__(self, delays: dict[str, float], screen_size: tuple[int, int]):
        self.delays = delays
        self.screen_w, self.screen_h = screen_size
        self.stop = threading.Event()
        self._injecting = False        # ignore our own synthetic events

    # ------------------------------------------------------ normalization ----
    def to_pixels(self, x: float, y: float) -> tuple[int, int]:
        return int(round(x / 1000.0 * self.screen_w)), int(round(y / 1000.0 * self.screen_h))

    # ------------------------------------------------------------ actions ----
    def move(self, nx: float, ny: float, duration: Optional[float] = None) -> bool:
        if self.stop.is_set():
            return False
        px, py = self.to_pixels(nx, ny)
        if not _HAS_GUI:
            print(f"[stub] move -> ({px},{py})")
            return True
        dur = duration if duration is not None else max(0.05, self._dist(px, py) / 2500)
        if self.delays["move_step"] == 0.0:      # Fast: warp
            self._guard(pyautogui.moveTo, px, py)
            return True
        # Deliberate/Balanced: stepped motion so stop/yield can interrupt mid-glide
        steps = max(4, int(dur / max(self.delays["move_step"], 0.005)))
        sx, sy = pyautogui.position()
        for i in range(1, steps + 1):
            if self.stop.is_set():
                return False
            t = i / steps
            self._guard(pyautogui.moveTo, sx + (px - sx) * t, sy + (py - sy) * t)
            time.sleep(self.delays["move_step"])
        return True

    def click(self, nx: float, ny: float, button: str = "left", double: bool = False) -> bool:
        if not self.move(nx, ny):
            return False
        time.sleep(self.delays["click_settle"])
        if self.stop.is_set():
            return False
        if _HAS_GUI:
            self._guard(pyautogui.click, button=button, clicks=2 if double else 1)
        else:
            print(f"[stub] {button}{' double' if double else ''} click")
        return True

    def drag(self, a: tuple[float, float], b: tuple[float, float]) -> bool:
        if not self.move(*a):
            return False
        if _HAS_GUI:
            self._guard(pyautogui.mouseDown)
            self.move(*b, duration=0.4)
            self._guard(pyautogui.mouseUp)
        else:
            print("[stub] drag")
        return True

    def scroll(self, amount: int) -> bool:
        if self.stop.is_set():
            return False
        if _HAS_GUI:
            self._guard(pyautogui.scroll, amount * 100)
        return True

    def type_text(self, text: str) -> bool:
        if self.stop.is_set():
            return False
        if _HAS_GUI:
            # pause typing instantly if the human grabs the keyboard
            chunk = 8
            for i in range(0, len(text), chunk):
                if self.stop.is_set():
                    return False
                self._guard(pyautogui.typewrite, text[i:i + chunk], interval=0.01)
        else:
            print(f"[stub] type: {text[:60]}")
        return True

    def key(self, keys: list[str] | str) -> bool:
        if self.stop.is_set():
            return False
        if _HAS_GUI:
            if isinstance(keys, str):
                self._guard(pyautogui.press, keys)
            else:
                self._guard(pyautogui.hotkey, *keys)
        else:
            print(f"[stub] key: {keys}")
        return True

    def wait(self, seconds: float) -> bool:
        end = time.time() + min(seconds, 10)
        while time.time() < end and not self.stop.is_set():
            time.sleep(0.05)
        return not self.stop.is_set()

    # ------------------------------------------------------------- plumbing --
    def _guard(self, fn, *a, **k):
        """Mark synthetic-input window so the yield watcher ignores it."""
        self._injecting = True
        try:
            fn(*a, **k)
        finally:
            threading.Timer(0.08, lambda: setattr(self, "_injecting", False)).start()

    def _dist(self, x, y) -> float:
        cx, cy = pyautogui.position() if _HAS_GUI else (0, 0)
        return ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5

    def halt(self) -> None:
        """Emergency kill-switch: stop now, leave cursor where it is."""
        self.stop.set()

    def resume(self) -> None:
        self.stop.clear()

    @property
    def injecting(self) -> bool:
        return self._injecting
