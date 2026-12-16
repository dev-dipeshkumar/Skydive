"""Safety gate — the two-tier idea from the Skydive safety architecture.

Tier 1: fast lexical/risk probes classify each proposed action
        (send/delete/purchase/shell/admin => risky).
Tier 2: risky steps escalate to a confirmation pause (analog of escalating
        to a slower reasoning check before execution). High-risk categories
        always require explicit user approval; everything else runs free.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# First-tier probe patterns over action payloads + recent instruction text
RISK_PATTERNS: dict[str, list[str]] = {
    "send_external": [r"\bsend\b", r"\bpost\b", r"\bpublish\b", r"\breply\b",
                      r"\bemail\b", r"\bupload\b", r"\btweet\b", r"\bsubmit\b"],
    "delete":        [r"\bdelete\b", r"\bremove\b", r"\berase\b", r"\btrash\b",
                      r"\bempty (trash|bin)\b", r"\brm -rf?\b", r"\bformat\b"],
    "purchase":      [r"\bbuy\b", r"\bpurchase\b", r"\border\b", r"\bcheckout\b",
                      r"\bpay\b", r"\bsubscribe\b"],
    "shell_admin":   [r"\bterminal\b", r"\bshell\b", r"\bsudo\b", r"\badmin\b",
                      r"\binstall\b", r"\buninstall\b", r"\bregistry\b"],
    "credentials":   [r"\bpassword\b", r"\bapi key\b", r"\btoken\b", r"\b2fa\b",
                      r"\bcaptcha\b"],
}

# Actions that touch the outside world / are hard to undo even without keywords
INHERENTLY_RISKY_TYPES = {"purchase_like"}


@dataclass
class RiskAssessment:
    risky: bool
    categories: list[str]
    reason: str

    def summary(self) -> str:
        return f"{'+'.join(self.categories)}: {self.reason}" if self.risky else "low risk"


def assess(action: dict, context_text: str = "") -> RiskAssessment:
    hay = (json_dump(action) + " " + context_text).lower()
    hits = [cat for cat, pats in RISK_PATTERNS.items()
            if any(re.search(p, hay) for p in pats)]
    # typing into the machine itself is only risky via content; clicks alone rarely are
    if action.get("type") == "type" and not hits:
        return RiskAssessment(False, [], "plain text entry")
    if hits:
        return RiskAssessment(True, hits, context_text.strip()[:120] or json_dump(action)[:120])
    return RiskAssessment(False, [], "no risk signals")


def json_dump(a: dict) -> str:
    import json
    try:
        return json.dumps(a, ensure_ascii=False)
    except Exception:
        return str(a)


class ConfirmationGate:
    """Blocks risky actions until the user approves (CLI prompt or callback)."""

    def __init__(self, enabled: bool = True, timeout_s: float = 60.0,
                 prompt_fn=None):
        self.enabled = enabled
        self.timeout_s = timeout_s
        self.prompt_fn = prompt_fn or self._cli_prompt

    @staticmethod
    def _cli_prompt(reason: str) -> bool:
        import select
        import sys
        print(f"\n⚠️  CONFIRM REQUIRED — {reason}\n   Type 'y' to allow, anything else to skip: ",
              end="", flush=True)
        ready, _, _ = select.select([sys.stdin], [], [], 60)
        if not ready:
            print("(timed out -> denied)")
            return False
        return sys.stdin.readline().strip().lower() in ("y", "yes")

    def approve(self, action: dict, reason: str) -> bool:
        if not self.enabled:
            return True
        return bool(self.prompt_fn(reason))
