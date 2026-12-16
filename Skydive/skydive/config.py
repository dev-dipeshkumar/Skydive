"""Central configuration for the Skydive clone.

Mirrors the tunables described in OpenAI's Skydive docs:
  * Action (mouse) speed and Model speed are configured SEPARATELY
    -> Deliberate / Balanced / Fast
  * Persistent custom instructions + resettable memory
  * Guardrails: pause before high-risk actions (sending, deleting, purchasing)
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Literal

SpeedPreset = Literal["deliberate", "balanced", "fast"]

# Per-action pacing delays in seconds (move->click gaps, between-action pauses)
ACTION_SPEED_DELAYS: dict[SpeedPreset, dict[str, float]] = {
    # Slow, human-like, easy to interrupt mid-motion
    "deliberate": {"move_step": 0.020, "between_actions": 1.20, "click_settle": 0.35},
    "balanced":   {"move_step": 0.010, "between_actions": 0.55, "click_settle": 0.18},
    # Fastest: near-instant warps (Skydive's "Fastest" credit tier analog)
    "fast":       {"move_step": 0.000, "between_actions": 0.12, "click_settle": 0.05},
}

CONFIG_PATH = Path(os.environ.get("SKYDIVE_CONFIG", Path.home() / ".skydive_clone" / "config.json"))


@dataclass
class Settings:
    # ---- Capture stream -----------------------------------------------------
    fps: float = 5.0                    # steady capture rate (5-15 FPS per blueprint)
    delta_threshold: float = 0.012      # fraction of changed pixels that marks a "new" frame
    max_side: int = 1280                # downscale longest edge before sending to model
    jpeg_quality: int = 70              # wire size control

    # ---- Speeds (kept separate, like Skydive) --------------------------------
    action_speed: SpeedPreset = "balanced"   # mouse/keyboard execution pacing
    model_speed: SpeedPreset = "balanced"    # maps to provider/model choice & sampling cadence

    # ---- Modes & guardrails ---------------------------------------------------
    mode: Literal["guide", "act"] = "guide"
    require_confirmation: bool = True        # pause on sensitive/destructive actions
    confirmation_timeout_s: float = 60.0     # auto-deny if user walks away
    persistent_instructions: str = ""        # always-in-context user preferences
    weekly_credit_cap: float | None = None   # optional metering analog (arbitrary units)
    credits_per_minute: dict[str, float] = field(
        default_factory=lambda: {"deliberate": 50, "balanced": 50, "fast": 500}
    )

    # ---- Interruption ---------------------------------------------------------
    double_esc_window_s: float = 1.0         # Esc-Esc within 1s => hard stop
    yield_on_user_input: bool = True         # real mouse move / keypress pauses agent

    # ---- Hands-free voice -------------------------------------------------------
    hands_free_voice: bool = False           # mic always on; wake phrase starts tasks
    wake_phrase: str = "hey skydive"         # e.g. 'okay skydive'; STT-tolerant match

    # ---- Model router ------------------------------------------------------------
    provider: str = "openai"                 # openai | openrouter | local | ollama | nvidia
    model: str = "gpt-4o"                    # override per provider below via env
    api_key_env: str = "OPENAI_API_KEY"      # which env var holds the key
    base_url: str | None = None              # e.g. https://openrouter.ai/api/v1
    temperature: float = 0.2
    max_tokens: int = 1024

    # ------------------------------------------------------------------ helpers --
    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        if CONFIG_PATH.exists():
            try:
                data = json.loads(CONFIG_PATH.read_text())
                for k, v in data.items():
                    if hasattr(s, k):
                        setattr(s, k, v)
            except Exception:
                pass  # corrupt config shouldn't brick the app
        # env overrides
        if os.environ.get("SKYDIVE_PROVIDER"):
            s.provider = os.environ["SKYDIVE_PROVIDER"]
        if os.environ.get("SKYDIVE_MODEL"):
            s.model = os.environ["SKYDIVE_MODEL"]
        if os.environ.get("SKYDIVE_BASE_URL"):
            s.base_url = os.environ["SKYDIVE_BASE_URL"]
        if os.environ.get("SKYDIVE_API_KEY_ENV"):
            s.api_key_env = os.environ["SKYDIVE_API_KEY_ENV"]
        return s

    def save(self) -> None:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(asdict(self), indent=2))

    def api_key(self) -> str | None:
        # provider convenience: fall back to well-known env names
        candidates = [self.api_key_env,
                      f"{self.provider.upper()}_API_KEY",
                      "OPENAI_API_KEY", "OPENROUTER_API_KEY"]
        for c in candidates:
            v = os.environ.get(c or "")
            if v:
                return v
        return None

    def action_delays(self) -> dict[str, float]:
        return ACTION_SPEED_DELAYS[self.action_speed]

    def reset_memory(self) -> None:
        """Skydive 'Reset chat' analog: wipe learned context, keep instructions."""
        self.persistent_instructions = self.persistent_instructions  # kept by design
        mem = CONFIG_PATH.with_name("memory.json")
        if mem.exists():
            mem.unlink()
