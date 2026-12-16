# Skydive Clone 🪂

An API-swappable clone of OpenAI's **Skydive** live-screen agent, rebuilt from the
public blueprint in OpenAI's announcement, help guide, GPT‑6.1 Terra system card
appendix, and Skydive documentation — using *your own* model provider keys.

## What it replicates

| Skydive feature | Where it lives here |
|---|---|
| Continuous live screen stream (5–15 FPS, delta/change-triggered) | `skydive/capture.py` |
| Voice streaming + VAD steering | `skydive/audio.py` |
| Guide Mode (pointers / circles / callouts, closable ✕, clear command) | `skydive/overlay.py` |
| Act Mode (move / click / drag / scroll / type / hotkeys) | `skydive/input_ctrl.py` |
| Real-time interruption: Esc-Esc ≤1s stop, user input overrides, failsafe corner | `skydive/agent.py` |
| Separate Action speed vs Model speed (Deliberate / Balanced / Fast) | `skydive/config.py` |
| Persistent custom instructions + memory reset (`/instructions`, `/reset`) | `skydive/config.py`, CLI slash commands |
| Two-tier safety probes → confirmation pause on risky steps (send/delete/purchase/shell/credentials) | `skydive/safety.py` |
| Bring-any-key model router returning structured JSON actions, 0–1000 normalized coords | `skydive/providers.py` |
| Credit-metering analog (`credits_per_minute`: 50 default / 500 fast tier) | `skydive/config.py` |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Pick your brain — any OpenAI-compatible multimodal endpoint works:
export OPENAI_API_KEY=sk-...                      # OpenAI (gpt-4o)
# or
export OPENROUTER_API_KEY=sk-or-... && python -m skydive --provider openrouter --model anthropic/claude-sonnet-4.5
# or Gemini via its OpenAI-compat endpoint:
python -m skydive --provider gemini --model gemini-2.5-flash   # + GOOGLE_API_KEY
# or NVIDIA NIM:
python -m skydive --provider nvidia               # + NVIDIA_API_KEY
# or fully local (Ollama / vLLM):
python -m skydive --provider ollama --model llama3.2-vision

python -m skydive --mode act --action-speed balanced --fps 8
```

Slash commands at the prompt:

```
/mode guide|act        switch operating mode live
/speed deliberate|balanced|fast    action (mouse) pacing, separate from model speed
/instructions <text>   persistent custom instructions (saved to ~/.skydive_clone/config.json)
/reset                 memory reset (keeps instructions, like Skydive's Reset chat)
/clear                 dismiss all annotations
stop / quit
```

Controls (global, via pynput): **Ctrl/Cmd+Space** pause/resume · **Cmd/Ctrl+D** voice
toggle · **Esc Esc** within 1 s hard-stop · mouse slammed to top-left corner =
pyautogui FAILSAFE hardware kill. Any human mouse movement pauses the agent
(user input always overrides agent input).

## Architecture

```
 ┌──────────┐  frames@FPS   ┌─────────────┐  (frames,goal,mode)  ┌──────────────┐
 │ capture  │ ────────────► │   agent     │ ───────────────────► │   providers  │
 │ (mss)    │               │ perceive→   │ ◄─────────────────── │ BYOK router  │
 ├──────────┤  transcripts  │ decide→act  │   JSON actions       │ OpenAI/OR/…  │
 │ audio    │ ────────────► │ + steering  │                      └──────┬───────┘
 │ (VAD/STT)│               └─────┬───────┘                             │
 └──────────┘                     │ risk probe (tier 1)                 │
                        ┌─────────▼─────────┐      confirm (tier 2)     │
                        │ safety gate       │◄──────────────────────────┘
                        └─────────┬─────────┘
              guide ┌─────────────┴─────────────┐ act
             ┌──────▼──────┐             ┌──────▼───────┐  hotkeys/yield watcher
             │ overlay     │             │ input_ctrl   │◄── Esc-Esc, Ctrl+Space,
             │ (Tk, ✕ per  │             │ 0-1000→px,   │    human-move override
             │  annotation)│             │ Delib/Bal/Fast│
             └─────────────┘             └──────────────┘
```

## Headless behavior

On machines without a display/mic (CI, containers), capture falls back to a stub
stream, input actions log as `[stub]`, and overlay degrades to console — so the
decision loop, safety gate, normalization, and provider wiring remain testable.

## Notes & honest gaps vs real Skydive

- No public Skydive API exists; this is a behavioral clone, not a client.
- True click-through overlays need platform APIs (`setIgnoreMouseEvents` on macOS,
  `WS_EX_TRANSPARENT` on Windows) — hooks are marked in `overlay.py`.
- The system-card recall figures (90.3% Bio / 90.2% Cyber / 82.1% Misalignment /
  95.2% Auto-review) describe OpenAI's internal probes; ours are lexical tier‑1
  probes escalating to a confirmation pause — swap in a cheap classifier model for
  closer parity.
- macOS 26+ / weekly caps / credit metering are ChatGPT-platform policies; we ship
  the *analog* (`credits_per_minute`, `weekly_credit_cap`) rather than enforce them.
