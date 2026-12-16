"""Unified model router: bring-your-own-key, API-swappable vision calls.

One wrapper -> (recent_frames, instruction/transcript, screen_size, mode)
            <- structured JSON actions the agent can execute.

Supported backends (all via OpenAI-compatible chat/completions):
  * openai       - api.openai.com (gpt-4o / o-series computer-use)
  * openrouter   - openrouter.ai/api/v1 (any multimodal model)
  * nvidia       - integrate.api.nvidia.com (NIM endpoints)
  * ollama/local - localhost:11434 or any local vLLM/llama.cpp server
Gemini is handled through its OpenAI-compatible endpoint too
(https://generativelanguage.googleapis.com/v1beta/openai).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from .capture import Frame
from .config import Settings

SYSTEM_PROMPT = """\
You are Skydive, a live-screen computer-use agent watching a continuous desktop
video stream. You help in two modes:

- guide mode: DO NOT control the computer. Teach by returning `annotate`
  actions (pointer/circle/label at 0-1000 normalized coords) and `say` text.
- act mode: operate the computer on the user's behalf with atomic actions.

Respond ONLY with a JSON object of this exact shape:
{
  "thought": "<one short sentence about what you see and plan>",
  "actions": [
    {"type": "move",     "x": 0-1000, "y": 0-1000},
    {"type": "click",    "x": 0-1000, "y": 0-1000, "button": "left|right", "double": false},
    {"type": "drag",     "x1":..,"y1":..,"x2":..,"y2":..},
    {"type": "scroll",   "amount": -3..3},
    {"type": "type",     "text": "..."},
    {"type": "key",      "keys": ["command","space"] | "enter"},
    {"type": "wait",     "seconds": 0.5},
    {"type": "annotate", "shape": "arrow|circle|box|label", "x":.., "y":..,
                          "w":.., "h":.., "text": "callout"},
    {"type": "clear_annotations"},
    {"type": "say",      "text": "message shown to the user"},
    {"type": "ask_confirmation", "reason": "sending email", "action": {...}},
    {"type": "done",     "summary": "..."}
  ]
}

Rules:
- All coordinates are normalized 0-1000 across the FULL screen width/height.
- Emit AT MOST one interaction per response in act mode unless trivially safe;
  you will receive a fresh frame after each step (live stream, not static shot).
- In guide mode never emit move/click/type/key/drag/scroll.
- If an action sends data out (send/post/publish), deletes, purchases, or runs
  a shell command, wrap it in ask_confirmation first.
- If the request is ambiguous or blocked, use say/ask_confirmation instead of guessing.
- If the user just interrupted or changed their mind, adapt immediately.
"""


@dataclass
class Decision:
    thought: str = ""
    actions: list[dict[str, Any]] = field(default_factory=list)
    raw: str = ""
    error: Optional[str] = None


def _frame_content(f: Frame, label: str) -> list[dict]:
    return [
        {"type": "text", "text": f"[{label}] t={f.ts:.1f}s change={f.change_ratio:.2%}"},
        {"type": "image_url",
         "image_url": {"url": f"data:image/jpeg;base64,{f.jpeg_b64}"}},
    ]


class ModelRouter:
    def __init__(self, settings: Settings):
        self.s = settings
        self._client = None
        self._model = self._default_model(settings.provider)

    def _default_model(self, provider: str) -> str:
        if self.s.model and self.s.model != "gpt-4o":
            return self.s.model
        return {
            "openai": "gpt-4o",
            "openrouter": "openai/gpt-4o",
            "nvidia": "moonshotai/kimi-k2.5",   # swap for any VLM NIM
            "gemini": "gemini-2.5-flash",
            "ollama": "llama3.2-vision",
            "local": self.s.model or "qwen2.5-vl",
        }.get(provider, self.s.model)

    def client(self):
        if self._client is None:
            from openai import OpenAI
            base_urls = {
                "openrouter": "https://openrouter.ai/api/v1",
                "nvidia": "https://integrate.api.nvidia.com/v1",
                "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
                "ollama": "http://localhost:11434/v1",
                "local": "http://localhost:8000/v1",
            }
            self._client = OpenAI(
                api_key=self.s.api_key() or "EMPTY",
                base_url=self.s.base_url or base_urls.get(self.s.provider),
            )
        return self._client

    # ------------------------------------------------------------------ core --
    def decide(self, frames: list[Frame], instruction: str, mode: str,
               history: list[str] | None = None) -> Decision:
        content: list[dict] = []
        if history:
            content.append({"type": "text",
                            "text": "Recent steps:\n" + "\n".join(history[-8:])})
        if self.s.persistent_instructions:
            content.append({"type": "text",
                            "text": "User persistent instructions: " + self.s.persistent_instructions})
        # Stream context: oldest->newest frames, newest labeled CURRENT
        for i, f in enumerate(frames):
            label = "CURRENT FRAME" if i == len(frames) - 1 else f"PAST FRAME {i + 1}"
            content.extend(_frame_content(f, label))
        w, h = (frames[-1].width, frames[-1].height) if frames else (0, 0)
        content.append({"type": "text", "text":
                        f"Screen {w}x{h}. Mode: {mode}. User says: {instruction}"})

        try:
            resp = self.client().chat.completions.create(
                model=self._model,
                temperature=self.s.temperature,
                max_tokens=self.s.max_tokens,
                messages=[{"role": "system", "content": SYSTEM_PROMPT},
                          {"role": "user", "content": content}],
            )
            return self._parse(resp.choices[0].message.content or "")
        except Exception as e:  # network/quota/model errors surface as decisions
            return Decision(error=f"{type(e).__name__}: {e}")

    @staticmethod
    def _parse(text: str) -> Decision:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return Decision(thought=text.strip()[:200],
                            actions=[{"type": "say", "text": text.strip()}])
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError as e:
            return Decision(raw=text, error=f"bad json: {e}")
        return Decision(thought=obj.get("thought", ""),
                        actions=obj.get("actions", []), raw=text)
