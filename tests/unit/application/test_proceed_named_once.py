"""WORD-tmp4: the button the chat tells the user to press is the button on screen.

The chat (stored in conversations, so never renamed) says "press Proceed" (geometry_hold.HOLD_REPLY,
approval.PROCEED_ASK, plan_talk.KEPT_LINE); the stage, the card and the FEA panel once said "Looks right, proceed" and
"Yes, proceed" (S06-08, A10). Every confirm button, and every reset of it after a failed confirm, reads "Proceed"."""
from __future__ import annotations

import re
from pathlib import Path

from meshpipeline.agents.intake.approval import PROCEED_ASK
from meshpipeline.agents.intake.plan_talk import KEPT_LINE
from meshpipeline.application.geometry_hold import HOLD_REPLY
from meshpipeline.contracts.workspace import LiveCard

UI = Path(__file__).resolve().parents[3] / "ui" / "js"


def _proceed_words() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for f in UI.rglob("*.js"):
        s = f.read_text(encoding="utf-8")
        said = re.findall(r'class="gc-proceed[^"]*"[^>]*>([^<]+)</button>', s)
        # THE ONE LIVE CARD (18 Dec): its button says what the card sends, and "Proceed" when it sends none
        # (the button may lead with the shared working spinner while it sends - press.css - before its word)
        if 'class="lc-go"' in s:
            said += re.findall(r'\$\{esc\(card\.button \|\| "([^"]+)"\)\}</button>', s)
        # the text a button gets back after "Confirming…" when the confirm failed
        said += [m for m in re.findall(r"""btn\.textContent\s*=\s*["']([^"']+)["']""", s) if "proceed" in m.lower()]
        if said:
            out[str(f.relative_to(UI))] = said
    return out


def test_every_confirm_button_reads_proceed():
    words = _proceed_words()
    assert words, "no confirm button found"
    wrong = {f: w for f, w in words.items() if any(x != "Proceed" for x in w)}
    assert not wrong, wrong
    # THE ONE LIVE CARD (18 Dec): the one Proceed is the card's, in the slot above the chat box - no panel and no
    # plan bar holds one; the card's own button word is "Proceed" too
    assert set(words) == {"workspace/chat/live_card.js"}, words
    assert LiveCard.model_fields["button"].default == "Proceed"


def test_the_chat_names_the_same_button():
    for said in (PROCEED_ASK, KEPT_LINE):
        assert re.search(r"\b[Pp]ress Proceed\b", said), said
    # D6: the check's own line is said while a screen that goes on by itself is up - its Proceed hidden - so it
    # names no button at all
    assert "Proceed" not in HOLD_REPLY and "goes on by itself" in HOLD_REPLY
