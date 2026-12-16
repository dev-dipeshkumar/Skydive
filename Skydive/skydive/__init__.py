"""Skydive Clone — an API-swappable, live-screen computer-use agent.

Modules:
  config     - settings (speeds, guardrails, provider keys)
  capture    - continuous screen stream + delta/change-triggered frames
  audio      - microphone streaming + VAD + transcript plumbing (voice mode)
  overlay    - transparent click-through annotation window (Guide Mode)
  providers  - unified model router (OpenAI / OpenRouter / Gemini-ish / local)
  safety     - risk probes + confirmation gate (two-tier idea from Skydive docs)
  input_ctrl - normalized coordinate injection + pacing + user-override yield
  agent      - the perceive->decide->act loop with interruption & steering
  app        - CLI entrypoint wiring everything together
"""

__version__ = "0.1.0"
