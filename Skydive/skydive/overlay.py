"""Transparent always-on-top overlay for Guide Mode annotations.

Tkinter canvas with a stippled (transparent) background: arrows, circles,
boxes and text callouts at normalized 0-1000 coords, plus an X badge per
annotation so the user can clear individual callouts by clicking them —
mirroring Skydive's closable annotations & clear command.

Note: true click-through isn't portable from Tk; we keep the window
borderless/topmost and small-redrawn instead of grabbing input. On macOS you
can extend this with Quartz `setIgnoreMouseEvents` (hook left in place).
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Annotation:
    id: str
    shape: str                 # arrow | circle | box | label
    x: float; y: float         # normalized 0-1000
    w: float = 60; h: float = 40
    text: str = ""


@dataclass
class Overlay:
    """Queue-based overlay; renders on the main thread via tkinter if present."""
    screen_w: int
    screen_h: int
    _queue: list = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _root: Optional[object] = field(default=None, repr=False)
    _canvas: Optional[object] = field(default=None, repr=False)
    _items: dict = field(default_factory=dict, repr=False)
    available: bool = field(default=True, repr=False)

    # ------------------------------------------------------- public API ------
    def add(self, shape, x, y, w=60, h=40, text="") -> str:
        a = Annotation(uuid.uuid4().hex[:8], shape, x, y, w, h, text)
        with self._lock:
            self._queue.append(("add", a))
        self._flush()
        return a.id

    def remove(self, ann_id: str) -> None:
        with self._lock:
            self._queue.append(("remove", ann_id))
        self._flush()

    def clear(self) -> None:
        with self._lock:
            self._queue.append(("clear", None))
        self._flush()

    # ------------------------------------------------------------- render ----
    def start(self) -> bool:
        """Must be called from the main thread. Returns False when headless."""
        try:
            import tkinter as tk
        except Exception:
            self.available = False
            return False
        try:
            root = tk.Tk()
            root.title("skydive-overlay")
            root.attributes("-fullscreen", True)
            root.attributes("-topmost", True)
            root.attributes("-alpha", 0.95)
            root.config(bg="black")
            try:  # transparency key so black areas show desktop through
                root.attributes("-transparentcolor", "black")
                bg = "black"
            except Exception:
                bg = "#111118"   # fallback: near-black but opaque
            canvas = tk.Canvas(root, bg=bg, highlightthickness=0, bd=0)
            canvas.pack(fill="both", expand=True)
            canvas.bind("<Button-1>", self._on_click)
            self._root, self._canvas = root, canvas
            root.overrideredirect(False)
            threading.Thread(target=self._poll_loop, daemon=True).start()
            return True
        except Exception:
            self.available = False
            return False

    def spin_once(self, ms: int = 50) -> None:
        if self._root is not None:
            self._root.after(ms, lambda: (self._root.update(), self.spin_once(ms)))

    def _poll_loop(self) -> None:
        pass  # flushing happens via after() scheduling from _flush

    def _flush(self) -> None:
        if self._root is None:
            self._drain(render=False)
            return
        self._root.after(0, lambda: self._drain(render=True))

    def _drain(self, render: bool) -> None:
        with self._lock:
            ops, self._queue = self._queue, []
        for op, payload in ops:
            if op == "clear":
                if render and self._canvas:
                    self._canvas.delete("all")
                self._items.clear()
            elif op == "remove" and render and self._canvas:
                for cid in self._items.pop(payload, []):
                    self._canvas.delete(cid)
            elif op == "add" and render and self._canvas:
                self._draw(payload)

    def _px(self, nx: float, ny: float) -> tuple[int, int]:
        return int(nx / 1000 * self.screen_w), int(ny / 1000 * self.screen_h)

    def _draw(self, a: Annotation) -> None:
        c = self._canvas
        x, y = self._px(a.x, a.y)
        w = max(20, int(a.w / 1000 * self.screen_w))
        h = max(20, int(a.h / 1000 * self.screen_h))
        ids: list[int] = []
        color, width = "#ff3b30", 3
        if a.shape == "circle":
            ids.append(c.create_oval(x - w, y - h, x + w, y + h, outline=color, width=width))
        elif a.shape == "box":
            ids.append(c.create_rectangle(x, y, x + w, y + h, outline=color, width=width))
        elif a.shape == "arrow":
            ids.append(c.create_line(x + 140, y + 140, x + 12, y + 12, fill=color, width=width,
                                     arrow="last", arrowshape=(18, 24, 8)))
        else:  # label dot
            ids.append(c.create_oval(x - 8, y - 8, x + 8, y + 8, fill=color, outline="white"))
        if a.text:
            ids.append(c.create_rectangle(x + 14, y - 34, x + 14 + 7 * len(a.text) + 16, y - 6,
                                          fill="#1c1c1e", outline=color))
            ids.append(c.create_text(x + 14 + (7 * len(a.text) + 16) // 2, y - 20,
                                     text=a.text, fill="white", font=("Helvetica", 12, "bold")))
        # close (X) badge
        bx, by = x + w + 18, y - 18
        ids.append(c.create_oval(bx - 11, by - 11, bx + 11, by + 11, fill="#1c1c1e", outline=color))
        ids.append(c.create_text(bx, by, text="✕", fill="white", font=("Helvetica", 11, "bold")))
        for i in ids:
            c.tag_bind(i, "<Button-1>", lambda _e, aid=a.id: self.remove(aid))
        self._items[a.id] = ids

    def _on_click(self, event) -> None:
        pass  # item-level binds handle removal
