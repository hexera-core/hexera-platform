# Responsibility: Words start nothing (Areen, 18 Dec): a reply of Opus's that says a run starts or has started, when
#   only the card's Proceed starts one, is held to the card - the sentence comes out and the reply ends on the press line.
# Boundaries: it reads OPUS'S reply only, never the user's words (the model reads meaning: engineer rules); it starts
#   and stops nothing.
# Collaborates with: application/engineer_chat (each reply of a turn with no run going).
from __future__ import annotations

import re

#: what a reply that said a run had started says instead: only the card's Proceed starts one
PRESS_LINE = "Nothing has started yet: press Proceed on the card to build it."
_DOES = (r"(?:start(?:ing|ed|s)?|kick(?:ing|ed)?\s+off|launch(?:ing|ed)?|re-?mesh(?:ing|ed)?|mesh(?:ing)?|"
         r"build(?:ing)?|run(?:ning)?)")
_WHAT = r"(?:(?:the|a|your|this|that)\s+)?(?:new\s+|finer\s+|refined\s+)?(?:build|mesh|run|re-?mesh|meshing|it|job)\b"
_STARTED = re.compile(
    rf"\b(?:i'?m|i\s+am|i'?ll|i\s+will|i'?ve|i\s+have|we'?re|i)\s+(?:now\s+)?{_DOES}\s+{_WHAT}"
    rf"|(?:^|[.!?]\s*)\s*{_DOES}\s+(?:{_WHAT}\s*)?now\b"
    r"|\b(?:build|run|mesh|re-?mesh|job)\s+(?:has|is)\s+(?:started|starting|under\s?way|queued|running)\b",
    re.IGNORECASE)


def held_to_the_card(reply: str) -> str:
    """WORDS START NOTHING (18 Dec, Areen on dev: Opus said "I'm starting the build now" after a typed yes, and nothing
    had): a sentence of the reply that says a run starts or has started, and does not send the user to Proceed, comes
    out, and the reply ends on the press line. Any other reply is kept as it is."""
    text = str(reply or "")
    parts = re.split(r"(?<=[.!?])\s+", text)
    kept = [p for p in parts if not (_STARTED.search(p) and "proceed" not in p.lower())]
    if len(kept) == len(parts):
        return text
    return " ".join([*[p for p in kept if p.strip()], PRESS_LINE])


__all__ = ["PRESS_LINE", "held_to_the_card"]
