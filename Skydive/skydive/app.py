"""Entrypoint: python -m skydive [--mode guide|act] [--provider ...] ..."""

from __future__ import annotations

import argparse
import sys

from .agent import Agent
from .config import Settings
from .overlay import Overlay


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="skydive",
                                description="API-swappable Skydive-style live-screen agent")
    p.add_argument("--mode", choices=["guide", "act"], default=None)
    p.add_argument("--provider", default=None,
                   help="openai | openrouter | gemini | nvidia | ollama | local")
    p.add_argument("--model", default=None)
    p.add_argument("--base-url", default=None)
    p.add_argument("--action-speed", choices=["deliberate", "balanced", "fast"], default=None)
    p.add_argument("--fps", type=float, default=None)
    p.add_argument("--no-confirm", action="store_true", help="disable guardrail prompts")
    p.add_argument("--voice", action="store_true", help="enable mic steering at startup")
    p.add_argument("--hands-free", action="store_true",
                   help="voice-only: mic always on, wake phrase starts tasks, no mouse needed")
    p.add_argument("--wake-phrase", default=None,
                   help="activation phrase (default 'hey skydive')")
    p.add_argument("--stt", default=None,
                   help="STT backend for voice: 'faster-whisper' or OpenAI whisper model name")
    args = p.parse_args(argv)

    s = Settings.load()
    if args.mode: s.mode = args.mode
    if args.provider: s.provider = args.provider
    if args.model: s.model = args.model
    if args.base_url: s.base_url = args.base_url
    if args.action_speed: s.action_speed = args.action_speed
    if args.fps: s.fps = args.fps
    if args.no_confirm: s.require_confirmation = False
    if args.wake_phrase: s.wake_phrase = args.wake_phrase
    if args.hands_free:
        s.hands_free_voice = True
        args.voice = True
        # hands-free means the human never touches input devices: don't let
        # stray events pause the agent; Esc-Esc / corner-slam remain the kill switches
        s.yield_on_user_input = False

    if not s.api_key() and s.provider not in ("ollama", "local"):
        print(f"No API key found (env: {s.api_key_env}/OPENAI_API_KEY). "
              "Set one, or use --provider ollama/local.", file=sys.stderr)

    # Optional STT wiring
    stt_fn = None
    if args.voice:
        if args.stt and args.stt.startswith("whisper"):
            from openai import OpenAI
            cli = OpenAI(api_key=s.api_key() or "EMPTY", base_url=s.base_url)
            def stt_fn(audio_bytes, _cli=cli, _m=args.stt):
                import io
                r = _cli.audio.transcriptions.create(model=_m,
                        file=("u.wav", audio_bytes))
                return r.text
        else:
            try:
                from faster_whisper import WhisperModel
                wm = WhisperModel("base.en")
                def stt_fn(audio_bytes, _wm=wm):
                    import array, io, wave
                    # wrap raw pcm16 into wav in-memory
                    buf = io.BytesIO()
                    with wave.open(buf, "wb") as w:
                        w.setnchannels(1); w.setsampwidth(2)
                        w.setframerate(16000); w.writeframes(audio_bytes)
                    segs, _ = _wm.transcribe(io.BytesIO(buf.getvalue()))
                    return " ".join(x.text for x in segs)
            except Exception:
                print("voice requested but no STT backend available; text-only mode")

    from .audio import VoiceInput
    overlay = Overlay(screen_w=1920, screen_h=1080)
    have_gui = overlay.start()          # must be main thread BEFORE agent runs
    if not have_gui:
        print("(no display: running headless — annotations print to console)")

    agent = Agent(s, overlay, VoiceInput(stt_fn=stt_fn))
    if have_gui:
        overlay.spin_once()             # pump Tk events while agent blocks on input()
    if args.voice:
        agent.toggle_voice()
    try:
        agent.run_forever()
    except KeyboardInterrupt:
        agent.halt()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
