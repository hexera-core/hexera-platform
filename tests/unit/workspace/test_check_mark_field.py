# Responsibility: Verify the history names which app mark it took off a message (`check_mark`, contracts/user_notes
# for_browser): the browser gets no mark in the text (19 Dec), and still knows a confirmed check's declaration, so the
# chat draws it as its short card on a reload.
# Boundaries: pure functions; no database.
from __future__ import annotations

from meshpipeline.application.geometry_confirmation import CONFIRMED_MARK
from meshpipeline.application.geometry_hold import DRAWING_MARK
from meshpipeline.contracts.user_notes import check_mark, for_browser


def test_a_confirmed_declaration_comes_without_its_mark_and_says_it_was_one():
    m = {"role": "assistant", "content": f"{CONFIRMED_MARK} a solid part for structural analysis (FEA) (Bracket)"}
    shown = for_browser(m)
    assert shown["content"] == "A solid part for structural analysis (FEA) (Bracket)"
    assert shown["check_mark"] == "confirmed"
    assert m["content"].startswith(CONFIRMED_MARK)          # (the stored copy keeps it: the intake reads it)


def test_a_drawing_line_says_drawing_and_a_plain_reply_carries_no_field():
    assert for_browser({"role": "assistant", "content": f"{DRAWING_MARK} checking your part."})["check_mark"] == "drawing"
    plain = {"role": "assistant", "content": "Finer at the holes."}
    assert "check_mark" not in for_browser(plain)
    assert check_mark("  " + CONFIRMED_MARK + " x") == "confirmed" and check_mark("hello") == "" and check_mark(None) == ""
