"""Continuous live screen stream.

Unlike static-screenshot computer-use agents, we grab frames at a steady FPS
and only surface *changed* frames (delta/change-triggered), matching the
Skydive blueprint of a continuous video feed rather than per-step snapshots.
"""

from __future__ import annotations

import base64
import io
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

try:
    from mss import mss
    _HAS_MSS = True
except Exception:  # headless/dev fallback
    _HAS_MSS = False

from PIL import Image


@dataclass
class Frame:
    ts: float
    width: int          # native pixel dims (for 0-1000 coord normalization)
    height: int
    jpeg_b64: str       # downscaled JPEG, base64 (model wire format)
    change_ratio: float # fraction of pixels that moved vs previous frame
    index: int = 0

    def size(self) -> tuple[int, int]:
        return self.width, self.height


@dataclass
class ScreenStream:
    """Background thread capturing monitor 1 into a small ring buffer."""
    fps: float = 5.0
    delta_threshold: float = 0.012
    max_side: int = 1280
    jpeg_quality: int = 70
    monitor: int = 1
    history: int = 6               # frames kept for multi-frame context
    _latest: Optional[Frame] = field(default=None, repr=False)
    _recent: list = field(default_factory=list, repr=False)
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)
    _thread: Optional[threading.Thread] = field(default=None, repr=False)
    _seq: int = field(default=0, repr=False)

    # ------------------------------------------------------------- lifecycle --
    def start(self) -> None:
        if _HAS_MSS:
            self._thread = threading.Thread(target=self._loop_mss, daemon=True)
        else:
            self._thread = threading.Thread(target=self._loop_stub, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # --------------------------------------------------------------- capture --
    def _encode(self, img: Image.Image, change: float) -> Frame:
        w, h = img.size
        scale = min(1.0, self.max_side / max(w, h))
        out = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS) if scale < 1 else img
        buf = io.BytesIO()
        out.convert("RGB").save(buf, "JPEG", quality=self.jpeg_quality)
        self._seq += 1
        f = Frame(ts=time.time(), width=w, height=h,
                  jpeg_b64=base64.b64encode(buf.getvalue()).decode(),
                  change_ratio=change, index=self._seq)
        self._latest = f
        self._recent.append(f)
        if len(self._recent) > self.history:
            self._recent.pop(0)
        return f

    def _loop_mss(self) -> None:
        prev: Optional[np.ndarray] = None
        with mss() as sct:
            mon = sct.monitors[self.monitor]
            while not self._stop.is_set():
                t0 = time.time()
                shot = sct.grab(mon)
                arr = np.asarray(shot.rgb, dtype=np.uint8)
                if prev is None:
                    change = 1.0
                else:
                    diff = np.abs(arr.astype(np.int16) - prev.astype(np.int16)).sum(axis=2)
                    change = float((diff > 24).mean())
                prev = arr
                if change >= self.delta_threshold:
                    self._encode(Image.fromarray(arr), change)
                time.sleep(max(0.0, 1.0 / self.fps - (time.time() - t0)))

    def _loop_stub(self) -> None:
        """Headless fallback so the rest of the stack is testable anywhere."""
        img = Image.new("RGB", (1920, 1080), (24, 24, 32))
        while not self._stop.is_set():
            self._encode(img, 1.0)
            time.sleep(1.0 / self.fps)

    # ---------------------------------------------------------------- query --
    def latest(self, wait_change_s: float = 0.0) -> Optional[Frame]:
        """Return newest frame; optionally wait until the screen actually changes."""
        base = self._latest.index if self._latest else -1
        deadline = time.time() + wait_change_s
        while time.time() <= deadline:
            f = self._latest
            if f and f.index > base:
                return f
            time.sleep(0.05)
        return self._latest

    def recent(self, n: int = 3) -> list[Frame]:
        return self._recent[-n:]
