"""Voice input: microphone streaming + VAD, plus a text-input fallback.

Real-time steering means the user can talk OR type while the agent acts.
This module streams mic frames through WebRTC VAD; when speech ends it hands
the utterance to a pluggable STT backend (faster-whisper / OpenAI whisper API)
and pushes transcripts into a queue the agent loop drains mid-task.

Everything degrades gracefully: no mic / no deps => voice disabled, text works.
"""

from __future__ import annotations

import queue
import threading
from typing import Callable, Optional


class WakeWordGate:
    """Hands-free activation: only forward transcripts that start with a wake
    phrase (default 'hey skydive'). Lets the mic run continuously so you never
    touch the mouse to start/steer a task. Case/punctuation insensitive."""

    def __init__(self, phrase: str = "hey skydive"):
        self.phrase = phrase.lower().strip()

    def check(self, text: str) -> Optional[str]:
        """Return the command (wake phrase stripped) if it was addressed to us."""
        norm = " ".join(text.lower().replace(",", " ").replace(".", " ").split())

        def squash(s: str) -> str:
            return s.replace(" ", "")

        if norm.startswith(self.phrase):
            rest = norm[len(self.phrase):].strip()
            return rest if rest else ""      # bare wake word => await command
        # tolerate STT mangling (e.g. 'skydive' -> 'sky dive')
        tokens = norm.split()
        if squash(norm).startswith(squash(self.phrase)) and len(norm) > len(self.phrase):
            n = len(squash(self.phrase))          # chars of wake phrase, spaces removed
            acc = 0
            for i, tok in enumerate(tokens):
                if acc + len(tok) > n:            # this token is past the wake phrase
                    return " ".join(tokens[i:]).strip()
                acc += len(tok)
            return ""
        return None



class VoiceInput:
    def __init__(self, stt_fn: Optional[Callable[[bytes], str]] = None,
                 sample_rate: int = 16000):
        self.stt_fn = stt_fn                  # bytes(int16 mono) -> text
        self.sample_rate = sample_rate
        self.transcripts: "queue.Queue[str]" = queue.Queue()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.enabled = False

    def start(self) -> bool:
        try:
            import sounddevice as sd  # noqa
            self._sd = sd
        except Exception:
            return False
        self.enabled = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def drain(self) -> list[str]:
        out = []
        while True:
            try:
                out.append(self.transcripts.get_nowait())
            except queue.Empty:
                break
        return out

    # ---------------------------------------------------------------- inner --
    def _loop(self) -> None:
        import array
        sd = self._sd
        frame_ms = 30
        block = int(self.sample_rate * frame_ms / 1000)
        try:
            from webrtcvad import Vad
            vad = Vad(2)
        except Exception:
            vad = None

        buf = array.array("h")
        in_speech = False
        silence_blocks = 0

        def cb(indata, frames, t, status):
            nonlocal buf, in_speech, silence_blocks
            if status:
                return
            samples = array.array("h", indata.tobytes())
            if vad is not None:
                try:
                    voiced = vad.is_speech(samples.tobytes(), self.sample_rate)
                except Exception:
                    voiced = True
            else:
                rms = sum(s * s for s in samples[:len(samples):8]) ** 0.5
                voiced = rms > 500
            if voiced:
                in_speech, silence_blocks = True, 0
                buf.extend(samples)
            elif in_speech:
                buf.extend(samples)
                silence_blocks += 1
                if silence_blocks >= 30:          # ~900 ms of trailing silence
                    utter = bytes(buf)
                    buf = array.array("h")
                    in_speech, silence_blocks = False, 0
                    if len(utter) > self.sample_rate // 4 and self.stt_fn:
                        try:
                            text = self.stt_fn(utter).strip()
                            if text:
                                self.transcripts.put(text)
                        except Exception as e:
                            print(f"[voice] stt failed: {e}")

        with sd.InputStream(samplerate=self.sample_rate, channels=1,
                            dtype="int16", blocksize=block, callback=cb):
            while not self._stop.is_set():
                self._stop.wait(0.1)
