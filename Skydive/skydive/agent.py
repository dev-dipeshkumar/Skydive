"""The perceive -> decide -> act loop with real-time interruption & steering.

Key Skydive behaviors implemented here:
  * Live stream, not static snapshots: after each step we wait for the NEXT
    changed frame before asking the model what to do next.
  * Steering: user transcripts/typed notes are drained between every action;
    new instructions replace the current goal mid-flight.
  * Interruption: double-Esc (hotkey listener) or human mouse movement pauses
    the agent immediately; Stop resumes control to the human.
  * Guide vs Act: guide mode renders annotations instead of touching input.
  * Guardrails: safety gate intercepts risky actions for confirmation.
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass, field

from .audio import VoiceInput, WakeWordGate
from .capture import ScreenStream
from .config import Settings
from .input_ctrl import InputController
from .overlay import Overlay
from .providers import ModelRouter
from .safety import ConfirmationGate, assess


@dataclass
class Hotkeys:
    """Global listeners: Ctrl+Space open/pause, Cmd/Ctrl+D voice toggle,
    Esc-Esc within 1s => hard stop. pynput is optional (headless-safe)."""
    on_pause: callable = field(default=lambda: None)
    on_voice: callable = field(default=lambda: None)
    on_stop: callable = field(default=lambda: None)
    _last_esc: float = 0.0
    _esc_window: float = 1.0
    _listener: object = None

    def start(self) -> bool:
        try:
            from pynput import keyboard
        except Exception:
            return False

        mods = {keyboard.Key.cmd, keyboard.Key.cmd_r,
                keyboard.Key.ctrl_l, keyboard.Key.ctrl_r}
        held: set = set()

        def on_press(key):
            try:
                if key in mods:
                    held.add(key)
                if key == keyboard.Key.esc:
                    now = time.time()
                    if now - self._last_esc <= self._esc_window:
                        self.on_stop()          # Esc-Esc within 1s => hard stop
                    self._last_esc = now
                elif key == keyboard.Key.space and held & mods:
                    self.on_pause()             # Control/Cmd + Space
                elif key == keyboard.Key.d and held & mods:
                    self.on_voice()             # Command/Ctrl + D voice toggle
            except Exception:
                pass

        def on_release(key):
            held.discard(key)

        self._listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        self._listener.daemon = True
        self._listener.start()
        return True


class Agent:
    INTERACTION_TYPES = {"move", "click", "drag", "scroll", "type", "key"}

    def __init__(self, settings: Settings, overlay: Overlay,
                 voice: VoiceInput | None = None):
        self.s = settings
        self.stream = ScreenStream(fps=settings.fps,
                                   delta_threshold=settings.delta_threshold,
                                   max_side=settings.max_side,
                                   jpeg_quality=settings.jpeg_quality)
        self.router = ModelRouter(settings)
        self.overlay = overlay
        self.voice = voice or VoiceInput()
        self.wake_gate = WakeWordGate(settings.wake_phrase)
        self.inputs: InputController | None = None   # built once screen size known
        self.gate = ConfirmationGate(settings.require_confirmation,
                                     settings.confirmation_timeout_s)
        self.history: list[str] = []
        self.goal: str = ""
        self.steer: "queue.Queue[str]" = __import__("queue").Queue()
        self.paused = threading.Event()
        self.stopped = threading.Event()
        self.mode = settings.mode

    # ------------------------------------------------------------- lifecycle --
    def run_forever(self) -> None:
        self.stream.start()
        first = self.stream.latest(wait_change_s=3.0)
        if first is None:
            raise RuntimeError("no frames captured")
        self.inputs = InputController(self.s.action_delays(), (first.width, first.height))
        hk = Hotkeys(on_stop=self.halt, on_pause=self.toggle_pause,
                     on_voice=self.toggle_voice)
        hk._esc_window = self.s.double_esc_window_s
        hk.start()
        self.start_yield_watcher()
        print(f"Skydive clone ready — {first.width}x{first.height}, "
              f"mode={self.mode}, action_speed={self.s.action_speed}, "
              f"provider={self.s.provider}/{self.router._model}")
        print("Esc Esc = stop | Ctrl/Cmd+Space = pause | Ctrl/Cmd+D = voice | "
              "mouse-slam corner = failsafe kill")
        try:
            while not self.stopped.is_set():
                cmd = self._await_goal()
                if cmd is None:
                    break
                self.goal = cmd
                self._run_task()
        finally:
            self.stream.stop()
            self.voice.stop()

    def halt(self) -> None:
        self.stopped.set()
        if self.inputs:
            self.inputs.halt()
        print("\n⏹ stopped — control yielded to you")

    def start_yield_watcher(self) -> None:
        """User input always overrides agent input: a real mouse move that we
        did NOT synthesize pauses the agent mid-task (resume with Ctrl/Cmd+Space)."""
        if not self.s.yield_on_user_input:
            return

        def loop():
            last = None
            while not self.stopped.is_set():
                try:
                    import pyautogui
                    pos = pyautogui.position()
                except Exception:
                    return
                if (last is not None and pos != last
                        and not self.inputs.injecting and not self.paused.is_set()):
                    self.paused.set()
                    print("🖐 human input detected — pausing; "
                          "Ctrl/Cmd+Space to resume or re-issue instruction")
                last = pos
                time.sleep(0.08)

        threading.Thread(target=loop, daemon=True).start()

    def toggle_pause(self) -> None:
        if self.paused.is_set():
            self.paused.clear()
            print("▶ resumed")
        else:
            self.paused.set()
            print("⏸ paused (Ctrl/Cmd+Space again to resume)")

    def toggle_voice(self) -> None:
        if self.voice.enabled:
            self.voice.stop()
            print("🎤 voice off")
        elif self.voice.start():
            print("🎤 voice on — speak to steer")
        else:
            print("🎤 no microphone backend available")

    # ----------------------------------------------------------------- task --
    def _await_goal(self) -> str | None:
        """Get the next goal WITHOUT requiring mouse/keyboard: if hands-free
        voice is on, block until a wake phrase ('hey skydive ...') arrives;
        typed stdin still works as a fallback."""
        if self.voice.enabled or self.s.hands_free_voice:
            if not self.voice.enabled:
                self.voice.start()
            print('🎤 listening — say "hey skydive <instruction>" '
                  '(or type below)')
            return self._listen_for_goal()
        return self._prompt_for_goal()

    def _listen_for_goal(self) -> str | None:
        gate = self.wake_gate
        while not self.stopped.is_set():
            cmd = self._prompt_for_goal(block=False)
            if cmd is not None:
                return cmd
            for t in self.voice.drain():
                hit = gate.check(t)
                if hit is not None:
                    if hit == "":
                        print("🎤 yes — what should I do?")
                        continue
                    print(f"🗣  goal from voice: {hit}")
                    return hit
                # carry unmatched speech; wake phrase may arrive glued to the
                # END of an utterance ("...thanks. hey skydive open safari")
                self._wake_carry = ((getattr(self, "_wake_carry", "") + " " + t).strip())[-200:]
            pending = getattr(self, "_wake_carry", "")
            if pending:
                hit2 = gate.check(pending)
                if hit2:
                    print(f"🗣  goal from voice: {hit2}")
                    self._wake_carry = ""
                    return hit2
            time.sleep(0.15)
        return None

    def _prompt_for_goal(self, block: bool = True) -> str | None:
        if block:
            try:
                txt = input("\n🪂 you> ").strip()
            except (EOFError, KeyboardInterrupt):
                return None
        else:  # non-blocking stdin poll so voice can remain the primary path
            import select, os
            try:
                fd = sys.stdin.fileno()
                if not os.isatty(fd):
                    return None          # piped/redirected stdin: don't consume it here
                if not select.select([sys.stdin], [], [], 0)[0]:
                    return ""            # nothing typed; keep waiting on voice
                txt = sys.stdin.readline().strip()
                if not txt:              # EOF (Ctrl-D)
                    return None
            except Exception:
                return ""                # no usable stdin -> voice-only mode
        if not txt:
            return ""
        if txt.lower() in ("quit", "exit"):
            return None
        if txt.lower() in ("stop",):
            self.halt(); return ""
        if txt.startswith("/mode "):
            self.mode = txt.split(None, 1)[1].strip().lower()
            self.s.mode = self.mode
            print(f"mode -> {self.mode}"); return ""
        if txt.startswith("/speed "):
            self.s.action_speed = txt.split(None, 1)[1].strip().lower()
            if self.inputs:
                self.inputs.delays = self.s.action_delays()
            print(f"action speed -> {self.s.action_speed}"); return ""
        if txt.lower() == "/clear":
            self.overlay.clear(); return ""
        if txt.lower() == "/reset":
            self.history.clear(); self.s.reset_memory()
            print("memory reset"); return ""
        if txt.startswith("/instructions "):
            self.s.persistent_instructions = txt.split(None, 1)[1]
            self.s.save(); print("persistent instructions saved"); return ""
        return txt

    def _run_task(self) -> None:
        assert self.inputs is not None
        steps = 0
        while steps < 60 and not self.stopped.is_set():
            self._wait_unpaused()
            # ---- steering: fold in anything the user said/typed meanwhile ----
            new = self.voice.drain()
            if self.s.hands_free_voice:
                # wake phrase during a task = priority update / override
                hits = [gate for gate in (self.wake_gate.check(t) for t in list(new))
                        if gate is not None]
                if hits:
                    new = [h for h in hits if h] or new
            while not self.steer.empty():
                new.append(self.steer.get_nowait())
            for n in new:
                print(f"   ↳ steering: {n}")
                self.goal += f"\n(user update) {n}"

            frames = self.stream.recent(3)
            if not frames:
                time.sleep(0.2); continue
            dec = self.router.decide(frames, self.goal, self.mode, self.history)
            if dec.error:
                print(f"model error: {dec.error}")
                self.overlay.add("label", 500, 80, text="model error — see console")
                return
            if dec.thought:
                print(f"🧠 {dec.thought}")
            done = False
            for action in dec.actions:
                if self.stopped.is_set() or self.paused.is_set():
                    break
                if not self._exec(action):
                    return                       # halted / denied fatally
                if action["type"] == "done":
                    done = True
            self.history.append(f"step {steps}: {dec.thought or 'actions'} -> "
                                f"{[a['type'] for a in dec.actions]}")
            steps += 1
            if done:
                print("✅ task complete")
                return
            # live-stream semantics: get a FRESH changed frame before next decision
            self.stream.latest(wait_change_s=1.5)

    def _wait_unpaused(self) -> None:
        while self.paused.is_set() and not self.stopped.is_set():
            time.sleep(0.1)

    # -------------------------------------------------------------- executor --
    def _exec(self, a: dict) -> bool:
        t = a.get("type")
        inp = self.inputs
        assert inp is not None

        if t in self.INTERACTION_TYPES and self.mode == "guide":
            print(f"   (guide mode: skipped interaction '{t}' — annotating instead)")
            self.overlay.add("arrow", a.get("x", 500), a.get("y", 500),
                             text=f"you do: {t}")
            return True

        # Tier-1 probe -> tier-2 confirmation for risky steps
        risk = assess(a, self.goal)
        if risk.risky and t in self.INTERACTION_TYPES | {"ask_confirmation"}:
            reason = risk.summary()
            print(f"🛡 guardrail hit — {reason}")
            if not self.gate.approve(a, reason):
                print("   user denied; skipping")
                self.history.append(f"skipped risky action ({reason})")
                return True

        if t == "move":
            return inp.move(a["x"], a["y"])
        if t == "click":
            return inp.click(a["x"], a["y"], a.get("button", "left"), a.get("double", False))
        if t == "drag":
            return inp.drag((a["x1"], a["y1"]), (a["x2"], a["y2"]))
        if t == "scroll":
            return inp.scroll(int(a.get("amount", 1)))
        if t == "type":
            return inp.type_text(str(a.get("text", "")))
        if t == "key":
            return inp.key(a.get("keys", a.get("key", "enter")))
        if t == "wait":
            return inp.wait(float(a.get("seconds", 0.5)))
        if t == "annotate":
            self.overlay.add(a.get("shape", "label"), a.get("x", 500), a.get("y", 500),
                             a.get("w", 60), a.get("h", 40), a.get("text", ""))
            return True
        if t == "clear_annotations":
            self.overlay.clear()
            return True
        if t == "say":
            print(f"💬 {a.get('text', '')}")
            self.overlay.add("label", 500, 60, text=str(a.get("text", ""))[:80])
            return True
        if t == "ask_confirmation":
            inner = a.get("action") or {}
            ok = self.gate.approve(inner, a.get("reason", "agent requests approval"))
            if ok and inner:
                return self._exec(inner)
            self.history.append(f"confirmation {'granted' if ok else 'denied'}: "
                                f"{a.get('reason', '')}")
            return True
        if t == "done":
            print(f"✔ {a.get('summary', 'done')}")
            return True
        print(f"   unknown action '{t}' ignored")
        return True
