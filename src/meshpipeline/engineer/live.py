# Responsibility: Turn a talk turn's streaming model output into what the chat shows while the AI mesh engineer works - its own thinking lines, then its reply word by word - and keep the turn's clock by phase.
# Owns: reading the thinking summary into short lines (only numbers already in the record pass), taking the reply's text from the reply tool's input as it streams, pacing the pushes, and the per-call phase clock.
# Boundaries: no transport (the push callable is handed in: application/engineer_chat.py -> contracts/chat_push.py), no provider types (contracts/live_reply hands plain pieces), never decides what is said - the reply still goes through the numbers check, and the page is told when the checked one differs.
# Collaborates with: contracts/live_reply.py (feeds it), engineer/session.py (watches its talk turns), engineer/numbers.py (the number gate).
"""THE CHAT, LIVE (Areen, 17 Dec: it should feel like Claude).

While a talk turn's model call streams, the page gets:
  - the engineer's OWN thinking, as short lines read from its thinking summary (never lines the code writes). A line
    that holds a number not already in the record is left out (the record's numbers: the user's words, the part's
    sizes, the settings and the tools' results so far);
  - then its reply, from the reply tool's `message` as it is written, and the plan line.
The reply the record keeps is still the checked one; when it differs from what streamed, the page replaces the bubble
and says it was corrected.

Each model call's clock is kept in phases: waiting for the first output, thinking (first output to the first word of
the reply or the first tool's input), writing (to the end of the call).
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from typing import Any

from meshpipeline.engineer import numbers as NUM

#: the tools whose text the user reads as it is written, and the fields: (text, plan)
STREAMED = {"reply": ("message", "plan")}
#: at most this often a push of text that grew (a new thinking line always goes at once)
PACE_S = 0.25
#: thinking lines kept for the page (the newest), and the length of one
MAX_LINES = 12
LINE_CHARS = 140


def _paragraphs(text: str) -> list[str]:
    """Opus's own text in paragraphs: runs of lines between blank ones."""
    out: list[str] = []
    cur: list[str] = []
    for line in text.split("\n"):
        if line.strip():
            cur.append(line)
        elif cur:
            out.append("\n".join(cur).strip())
            cur = []
    if cur:
        out.append("\n".join(cur).strip())
    return out


def _heading(p: str) -> str | None:
    """The bold heading a paragraph opens with ("**Reading the question**"), or None."""
    if not p.startswith("**"):
        return None
    end = p.find("**", 3)
    return p[2:end] if end > 0 and "\n" not in p[2:end] else None


def _first_sentence(p: str) -> str:
    """Up to the first full stop, question or exclamation mark followed by a space; else the whole paragraph."""
    flat = p.replace("\n", " ")
    for i, ch in enumerate(flat[:-1]):
        if ch in ".!?" and flat[i + 1].isspace():
            return flat[:i + 1]
    return flat


def thinking_lines(summary: str) -> list[str]:
    """The thinking summary as short lines, as the model wrote them: each bold heading (it stands for the paragraph
    under it), or else each paragraph's first sentence. A paragraph still being written (no blank line after it yet)
    is not a line until it ends."""
    text = str(summary or "").replace("\r", "")
    paras = _paragraphs(text)
    if paras and not text.endswith("\n\n"):
        paras = paras[:-1]
    out: list[str] = []
    headed = False
    for p in paras:
        if not p:
            continue
        head = _heading(p)
        if head is None and headed:
            headed = False                  # the paragraph its heading already said
            continue
        headed = head is not None
        line = head if head is not None else _first_sentence(p)
        line = " ".join(line.replace("*", "").split()).strip(" :")
        if line:
            out.append(line if len(line) <= LINE_CHARS else line[:LINE_CHARS - 1].rstrip() + "…")
    return out


class LiveReply:
    """The watcher for one talk turn (contracts/live_reply.Watcher). `push(payload)` gets {text, plan, lines,
    thought_s}; `allowed()` the numbers a line may hold (read once per model call)."""

    def __init__(self, push: Callable[[dict[str, Any]], None], allowed: Callable[[], Iterable[float]],
                 *, clock: Callable[[], float] = time.monotonic):
        self.push = push
        self.allowed = allowed
        self.clock = clock
        self.t0 = clock()
        self.lines: list[str] = []          # the turn's thinking lines, earlier calls' first
        self._call_lines: list[str] = []    # this call's
        self._pool: list[float] = []
        self.text = ""
        self.plan = ""
        #: the reply text each earlier call streamed (a reply sent back for a number, then written again)
        self.streamed: list[str] = []
        self.thought_s: float | None = None
        self._sent_at = -1e9
        self._sent: dict[str, Any] = {}
        self.calls: list[dict[str, float | None]] = []
        self._asked: float | None = None

    # ------------------------------------------------------------------------------------------- the watcher
    def asked(self) -> None:
        """The session asks the model now: from here to `started` is the way there (phases' open_s)."""
        self._asked = self.clock()

    def started(self) -> None:
        """A model call (or its retry) began: its own lines and clock start afresh; the turn's earlier lines stay."""
        if self.calls and self.calls[-1].get("first") is None:
            self.calls.pop()               # a retried attempt that produced nothing
        self.lines += self._call_lines
        self._call_lines = []
        if self.text and (not self.streamed or self.streamed[-1] != self.text):
            self.streamed.append(self.text)
        try:
            self._pool = [float(v) for v in self.allowed()]
        except Exception:      # noqa: BLE001 - no pool: no line with a number passes
            self._pool = []
        now = self.clock()
        self.calls.append({"asked": now if self._asked is None else self._asked,
                           "start": now, "first": None, "words": None, "end": None})

    def ended(self) -> None:
        """The model call returned (the session says so): its clock stops, and the last of its text is sent."""
        if self.calls and self.calls[-1]["end"] is None:
            self.calls[-1]["end"] = self.clock()
        self.flush()

    def _first(self) -> None:
        if self.calls and self.calls[-1]["first"] is None:
            self.calls[-1]["first"] = self.clock()

    def thinking(self, so_far: str) -> None:
        self._first()
        got = [ln for ln in thinking_lines(so_far) if not NUM.unknown(ln, self._pool)]
        if got != self._call_lines:
            self._call_lines = got
            self._send(force=True)

    def tool_input(self, name: str, so_far: dict[str, Any]) -> None:
        self._first()
        if self.calls and self.calls[-1]["words"] is None:
            self.calls[-1]["words"] = self.clock()
        fields = STREAMED.get(name)
        if not fields:
            return
        text, plan = (so_far.get(f) for f in fields)
        if isinstance(text, str) and text:
            if self.thought_s is None:
                self.thought_s = round(self.clock() - self.t0, 1)
            self.text = text
        if isinstance(plan, str):
            self.plan = plan
        self._send()

    def text(self, so_far: str) -> None:      # noqa: D401 - plain text outside a tool is not shown (the tools speak)
        self._first()

    # ------------------------------------------------------------------------------------------- the pushes
    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {"lines": (self.lines + self._call_lines)[-MAX_LINES:]}
        if self.text:
            out["text"] = self.text
        if self.plan:
            out["plan"] = self.plan
        if self.thought_s is not None:
            out["thought_s"] = self.thought_s
        return out

    def _send(self, force: bool = False) -> None:
        now = self.clock()
        if not force and now - self._sent_at < PACE_S:
            return
        p = self.payload()
        if p == self._sent:
            return
        self._sent_at, self._sent = now, p
        self.push(p)

    def flush(self) -> None:
        """The last of what streamed, sent even inside the pace (the call ended)."""
        self._send(force=True)

    def differs(self, kept: str) -> bool:
        """Whether the page was shown reply words that are not the words kept (any call's): then it is told the reply
        was corrected. Spacing alone never counts."""
        same = " ".join(str(kept or "").split())
        shown = [*self.streamed, *([self.text] if self.text else [])]
        return any(" ".join(s.split()) != same for s in shown)

    # ------------------------------------------------------------------------------------------- the clock
    def phases(self) -> list[dict[str, float]]:
        """Each model call's seconds by phase: open (from the asking to the model's stream: the place in the model's
        pool, the connection, any failed try with its pause), wait (to its first output), think (to the first word of a tool's
        input), write (to the call's end), then tools (to the next call's start: the tools it asked for ran)."""
        out = []
        for i, c in enumerate(self.calls):
            stop = c["end"] if c["end"] is not None else self.clock()
            first, words = c["first"], c["words"]
            row = {"open_s": round(c["start"] - c["asked"], 2),
                   "wait_s": round((first or stop) - c["start"], 2),
                   "think_s": round(((words or stop) - first) if first else 0.0, 2),
                   "write_s": round((stop - words) if words else 0.0, 2)}
            if i + 1 < len(self.calls):
                row["tools_s"] = round(self.calls[i + 1]["start"] - stop, 2)
            out.append(row)
        return out


__all__ = ["LiveReply", "STREAMED", "thinking_lines"]
