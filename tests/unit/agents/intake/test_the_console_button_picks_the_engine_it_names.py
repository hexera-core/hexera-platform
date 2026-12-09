"""Every engine's own console button has to read as a pick of that engine.

`measured_choice.choice_payload` draws one button per listed engine whose click text is
`f"Use {engine_label(engine)}"`, and `ui/js/render/stage.js` sends exactly that string as the
user's message. `choose_listed` and `user_chose` both decide through `_chooses_in`, which
tokenises with `keep_breaks=True`.

THE TOKENISER READ THE LABEL'S OWN PUNCTUATION AS CLAUSE BREAKS. `_CLAUSE_BREAK` is `[,;:!?()]`
and friends, and it was substituted BEFORE the engine's own spellings were. bodyfit's label is
"Conjugate, body-fitted walls (coolant + metal)", so its comma and parentheses became break words
and the name never survived as one contiguous token. No `xengine`, so `_chooses_in` was False,
`choose_listed` and `user_chose` both answered None, the click fell through to the model, and
`executor._do_propose_engine_selection` replaced the user's pick with the measured recommendation
because `chosen_by_user` was False.

THREE of the eight engines have punctuated labels - bodyfit, cfmesh_conjugate and snapgrid - so
the console could not pick any of the three, in either direction, while the five with clean labels
were confirmed on the spot. Measured: a customer who clicked
"Use Conjugate, body-fitted walls (coolant + metal)" was answered "the measured recommendation for
this geometry is Conjugate (coolant + metal), so that is the engine proposed", and shown that its
walls are staircased. Nothing caught it because the parametrised cases used only snappy, gmsh and
cfmesh, whose labels have no punctuation - which is why the cases below are built from
`engine_label()` rather than typed out.
"""
from __future__ import annotations

import re

import pytest

from meshpipeline.agents.intake.engine_selection import (
    _BREAK_WORD,
    _chooses_in,
    _ENGINE_WORD,
    _tokens,
    user_chose,
)
from meshpipeline.engines.registry import engine_label
from meshpipeline.engines.registry import engine_names

#: What the console actually sends, from the one place that builds it.
def _click(engine: str) -> str:
    return f"Use {engine_label(engine)}"


def test_the_punctuated_labels_are_the_whole_point():
    """So the parametrised case below is known to be exercising the path that was broken."""
    punctuated = sorted(n for n in engine_names() if re.search(r"[,;:!?()]", engine_label(n)))
    assert punctuated, (
        "no engine label carries punctuation any more, so the cases below prove nothing - "
        "the defect was that a label's own comma and parentheses were read as clause breaks")


@pytest.mark.parametrize("engine", sorted(engine_names()))
def test_the_console_button_for_an_engine_reads_as_a_pick_of_it(engine):
    click = _click(engine)
    assert _chooses_in(engine, click), (
        f"the console's own button for {engine} ({click!r}) does not read as a pick of it, so the "
        "click falls through to the model and the measured recommendation overrides the user")


@pytest.mark.parametrize("engine", sorted(engine_names()))
def test_the_same_button_is_the_users_own_choice(engine):
    click = _click(engine)
    assert user_chose(engine, [click]) is True, (
        f"{engine} is not read as chosen by the user from {click!r}, so `chosen_by_user` stays "
        "False and the executor replaces the pick")


def test_the_two_conjugate_buttons_do_not_pick_each_other():
    """The exact confusion the labels invite: one label's words are a subset of the other's."""
    bf, cc = _click("bodyfit"), _click("cfmesh_conjugate")
    assert _chooses_in("bodyfit", bf) and not _chooses_in("cfmesh_conjugate", bf), (
        f"{bf!r} does not pick bodyfit alone")
    assert _chooses_in("cfmesh_conjugate", cc) and not _chooses_in("bodyfit", cc), (
        f"{cc!r} does not pick cfmesh_conjugate alone")


def test_a_labels_own_punctuation_is_no_longer_a_clause_break():
    """The label becomes ONE token, in the same clause as the choice verb.

    A label's own TRAILING bracket is still read as a break and that is harmless: the match runs
    from the first of the label's words to the last, so "Conjugate, body-fitted walls (coolant +
    metal)" leaves the closing bracket behind and it becomes a break AFTER the engine word. What
    matters - and what was broken - is that no break falls INSIDE the name, because `_chooses_in`
    needs the verb and the engine in one clause.
    """
    toks = _tokens("bodyfit", _click("bodyfit"), keep_engine=True, keep_breaks=True)
    assert _ENGINE_WORD in toks, toks
    assert toks[:2] == ["use", _ENGINE_WORD], toks
    first_break = toks.index(_BREAK_WORD) if _BREAK_WORD in toks else len(toks)
    assert toks.index(_ENGINE_WORD) < first_break, (
        f"a break still falls inside the label, so the verb and the engine are in different "
        f"clauses: {toks}")


def test_a_real_clause_break_still_breaks():
    """The guard on the fix: the punctuation that is not part of a name must still be read."""
    toks = _tokens("snappy", "not snappyHexMesh, use gmsh", keep_engine=True, keep_breaks=True)
    assert _BREAK_WORD in toks, toks
    assert _ENGINE_WORD in toks, toks


def test_a_question_is_still_a_question_and_not_a_pick():
    for engine in ("bodyfit", "cfmesh_conjugate", "snappy"):
        asked = f"What does {engine_label(engine)} do?"
        assert not _chooses_in(engine, asked), (
            f"{asked!r} reads as a pick of {engine}")


def test_a_mention_is_still_not_a_choice():
    for engine in ("bodyfit", "snapgrid"):
        said = f"I used {engine_label(engine)} last time"
        assert user_chose(engine, [said]) is False, (
            f"{said!r} reads as choosing {engine}")
