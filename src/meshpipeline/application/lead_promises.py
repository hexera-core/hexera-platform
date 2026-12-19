# Responsibility: THE LEAD'S OWN REPLY, READ FOR PROMISES AND THE BUDGET'S NUMBER (Areen, 19 Dec: "I'll come back to
#   those" with no build left and nothing to wake it; a budget of 5 never said in words).
# Owns: the promise patterns and the plain number check, on Opus's reply only (never the user's words: the model reads
#   those), as size_claims and started_claims read the reply's sizes and "started" claims.
# Boundaries: text in, text out; no state, no store, nothing started or stopped. The engineer's reply_check hook
#   (engineer/ws_tools/lead_promises.py) decides what is sent back.
# Collaborates with: engineer/ws_tools/lead_promises.py.
from __future__ import annotations

import re

#: A LATER ACTION OF THE LEAD'S OWN: coming back to something, fixing or looking at it later. Each pattern is a whole
#: promise ("I'll come back to those"), never a word alone ("later" in "a later build")
_ME = r"(?:i\s*['’]?\s*ll|i\s+will|i\s+am\s+going\s+to|i\s*['’]?m\s+going\s+to|we\s*['’]?\s*ll|we\s+will|let\s+me)"
_LATER = r"(?:later|afterwards|after\s+that|next\s+time|in\s+a\s+bit|once\s+[^.!?]{0,60}?(?:done|finished|built))"
_PROMISES = [
    re.compile(r"\b" + _ME + r"\s+(?:\w+\s+){0,2}?(?:come|get|circle)\s+back\b", re.I),
    re.compile(r"\b" + _ME + r"\s+(?:\w+\s+){0,2}?(?:revisit|return\s+to|follow\s+up)\b", re.I),
    re.compile(r"\b" + _ME + r"\s+(?:\w+\s+){0,3}?(?:fix|rebuild|redo|re-?mesh|deal\s+with|address|sort\s+out|"
               r"look\s+at|handle|clean\s+up|tidy|improve)\b[^.!?]{0,80}?\b" + _LATER, re.I),
]
#: of those, the ones that need a build: true only with builds left
_NEEDS_A_BUILD = re.compile(r"\b(?:come\s+back|get\s+back|circle\s+back|revisit|return\s+to|fix|rebuild|redo|"
                            r"re-?mesh|deal\s+with|address|sort\s+out|handle|clean\s+up|tidy|improve)\b", re.I)

_NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine",
                 10: "ten", 11: "eleven", 12: "twelve"}


def promises(reply: str) -> list[str]:
    """The sentences of the reply that promise a later action of the lead's own."""
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", str(reply or "")):
        if any(p.search(sentence) for p in _PROMISES):
            out.append(sentence.strip())
    return [s for s in out if s]


def need_a_build(sentences: list[str]) -> bool:
    """Whether any of those promises needs a build (coming back, fixing) rather than only a look."""
    return any(_NEEDS_A_BUILD.search(s) for s in sentences)


def without(reply: str, sentences: list[str]) -> str:
    """The reply with those sentences taken out."""
    out = str(reply or "")
    for s in sentences:
        out = out.replace(s, "")
    return re.sub(r"[ \t]{2,}", " ", re.sub(r"\n{3,}", "\n\n", out)).strip()


def says_number(reply: str, n: int) -> bool:
    """Whether the reply says the number n, in figures or as a word."""
    text = str(reply or "").casefold()
    if re.search(rf"(?<![\d.]){int(n)}(?![\d.])", text):
        return True
    word = _NUMBER_WORDS.get(int(n))
    return bool(word and re.search(rf"\b{word}\b", text))


__all__ = ["need_a_build", "promises", "says_number", "without"]
