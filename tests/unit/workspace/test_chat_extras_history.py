# Responsibility: Verify the chat history keeps what a reply carries (workspace-v1 8.8): each Opus message keeps its
#   turn's steps, cards and answered question; each user message its context; cards shown outside a turn stay where
#   they began; Stop between Opus calls ends only the turn it was asked for; the context reaches the turn's input.
# Boundaries: the in-memory object store; the real seam with the in-memory ledger (test_chat_fakes); no model.
from __future__ import annotations

import pytest
from tests.unit.workspace.test_chat_fakes import Session, install

SID = "6b0f3c55-1a2b-4c3d-8e9f-000000000201"


@pytest.fixture
def CX():
    from meshpipeline.application import chat_extras
    yield chat_extras
    chat_extras._turns.clear()


def _owe(key, status="thinking"):
    from meshpipeline.application import engineer_chat as EC
    EC._write_owed(SID, {"key": key, "status": status, "since": 0})


def _card(n, kind="build"):
    return {"kind": kind, "ref": n, "title": f"Build #{n} · Passed", "rows": [["Cells", "3.4 M"]], "more": 0,
            "buttons": ["show_in_viewer"]}


def test_the_history_keeps_each_turns_steps_cards_and_answered_question(CX):
    CX.begin_turn(SID, "k1", {"build": 14, "step": "Volume & layers"})
    for words in ["Reading your message…", "Looking at the part…", "Looking at the part…", "Reading the plan…",
                  "Checking the answer…", "Setting up the mesh…"]:
        CX.add_step(SID, "k1", words)
    CX.keep_card(SID, _card(14))
    CX.set_asked(SID, "Aim for fewest cells or best shape?", ["Fewest cells", "Best shape"])
    CX.end_turn(SID, "k1")
    _owe("k1", "done")
    assert CX.keep_answer(SID, "k1", "Best shape")
    assert not CX.keep_answer(SID, "k1", "a later message")        # answered once
    msgs = [{"role": "user", "content": "show me 14"},
            {"role": "assistant", "content": "Here it is.", "reply_key": "k1", "by": "mesh_engineer"}]
    got = CX.decorate(SID, msgs)
    assert got[1]["steps"] == ["Read your message", "Looked at the part", "Read the plan", "Set up the mesh"]
    assert got[1]["cards"] == [_card(14)]
    assert got[1]["answered"] == {"question": "Aim for fewest cells or best shape?",
                                  "choices": ["Fewest cells", "Best shape"], "answer": "Best shape"}
    assert got[1]["content"] == "Here it is." and got[0] == msgs[0]


def test_every_opus_message_has_the_fields_and_an_empty_history_is_empty(CX):
    assert CX.decorate(SID, []) == []
    got = CX.decorate(SID, [{"role": "assistant", "content": "Which purpose?"}])
    assert got == [{"role": "assistant", "content": "Which purpose?", "steps": [], "cards": [], "answered": None}]


def test_a_question_not_yet_answered_keeps_its_choices_and_no_answer(CX):
    CX.begin_turn(SID, "k1")
    CX.set_asked(SID, "Thin walls as shells?", ["Shells", "Solid"])
    CX.end_turn(SID, "k1")
    assert CX.for_reply(SID, "k1")["answered"] == {"question": "Thin walls as shells?",
                                                   "choices": ["Shells", "Solid"], "answer": None}


def test_the_context_stays_with_its_user_message(CX):
    CX.keep_context(SID, 2, {"build": 14, "input": "growth", "junk": "x", "step": ""})
    msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
            {"role": "user", "content": "why so slow?"}]
    got = CX.decorate(SID, msgs)
    assert "context" not in got[0]
    assert got[2]["context"] == {"build": 14, "input": "growth"}


def test_cards_outside_a_turn_stay_where_they_began(CX):
    _owe("k1", "thinking")                                   # a study card while turn k1 runs elsewhere
    CX.keep_card(SID, _card(5, "study"))
    _owe("k1", "done")                                       # after its reply
    CX.keep_card(SID, _card(6))
    CX.keep_card(SID, _card(7))
    _owe("k9", "done")                                       # a reply never kept: last, in order
    CX.keep_card(SID, _card(8))
    msgs = [{"role": "user", "content": "go"}, {"role": "assistant", "content": "On it.", "reply_key": "k1"},
            {"role": "user", "content": "next"}]
    got = CX.decorate(SID, msgs)
    shape = [(m["role"], m["cards"][0]["ref"] if m.get("by") == "card" else m["content"]) for m in got]
    assert shape == [("user", "go"), ("assistant", 5), ("assistant", "On it."), ("assistant", 6), ("assistant", 7),
                     ("user", "next"), ("assistant", 8)]


def test_a_thing_that_is_not_a_card_is_not_kept(CX):
    CX.begin_turn(SID, "k1")
    CX.keep_card(SID, {"kind": "poster", "title": "x"})
    CX.keep_card(SID, {"kind": "build", "title": ""})
    CX.keep_card(SID, {**_card(3), "secret": "dropped"})
    CX.end_turn(SID, "k1")
    assert CX.for_reply(SID, "k1")["cards"] == [_card(3)]


def test_stop_ends_only_the_turn_it_was_asked_for_between_opus_calls(CX, monkeypatch):
    reg, _, mod = install(monkeypatch)
    hook = reg.hooks["between_calls"][0]
    assert not CX.request_stop(SID)                         # nothing running: nothing to stop
    _owe("k1")
    CX.begin_turn(SID, "k1")
    s = Session(SID)
    assert hook(s) is False                                 # before the stop: the turn goes on
    assert CX.request_stop(SID)
    assert hook(s) is True and hook(s) is True              # every later call: stopped
    CX.end_turn(SID, "k1")
    assert CX.turn_record(SID, "k1")["stopped"] is True     # the record stays valid, and says so
    _owe("k2")
    CX.begin_turn(SID, "k2")                                 # the next message's turn is not stopped by k1's Stop
    assert hook(s) is False


def test_the_context_reaches_the_turns_input(CX, monkeypatch):
    reg, _, _ = install(monkeypatch)
    hook = reg.hooks["turn_context"][0]
    CX.begin_turn(SID, "k1")
    assert hook(Session(SID)) is None                         # no context: nothing added
    CX.begin_turn(SID, "k2", {"build": 14, "step": "Volume & layers", "input": "growth"})
    text = hook(Session(SID))
    assert "build #14" in text and '"Volume & layers"' in text and '"growth"' in text


def test_the_turn_end_hook_keeps_the_question_the_turn_ended_on(CX, monkeypatch):
    reg, _, _ = install(monkeypatch)
    CX.begin_turn(SID, "k1")
    reg.hooks["turn_end"][0](Session(SID, t={"question": "Shells or solid?", "readings": ["Shells", "Solid"]}), None)
    CX.end_turn(SID, "k1")
    assert CX.turn_record(SID, "k1")["asked"] == {"question": "Shells or solid?", "choices": ["Shells", "Solid"]}


def test_any_packages_card_lands_in_the_history_through_the_hook(CX, monkeypatch):
    reg, _, _ = install(monkeypatch)
    CX.begin_turn(SID, "k1")
    reg.emit_card(SID, _card(4, "version"))                   # package 06's card, through the seam
    CX.end_turn(SID, "k1")
    assert CX.for_reply(SID, "k1")["cards"] == [_card(4, "version")]


def test_a_swarm_cards_round_and_a_compare_cards_pictures_stay_in_the_history(CX, fixtures_dir):
    import json
    swarm = json.loads((fixtures_dir / "push_card_round.json").read_text())["card"]
    compare = json.loads((fixtures_dir / "push_card_compare.json").read_text())["card"]
    CX.begin_turn(SID, "k1")
    CX.keep_card(SID, swarm)
    CX.keep_card(SID, compare)
    CX.keep_card(SID, {"kind": "build", "ref": 3, "title": "Build #3", "rows": [["Cells", 12]]})   # not the contract's
    CX.end_turn(SID, "k1")
    kept = CX.for_reply(SID, "k1")["cards"]
    assert kept[0]["round"] == 2 and "pictures" not in kept[0]
    assert kept[1]["pictures"] == compare["pictures"] and "round" not in kept[1]
    assert len(kept) == 2


def test_what_opus_showed_stays_with_its_reply_for_the_viewer_card(CX, fixtures_dir):
    import json
    show = json.loads((fixtures_dir / "push_view.json").read_text())["show"]
    CX.keep_view(SID, show)                                      # no turn running: not kept
    CX.begin_turn(SID, "k1")
    CX.keep_view(SID, show)
    CX.keep_view(SID, {"window": "nowhere", "builds": [3]})      # not the contract's: dropped
    CX.keep_view(SID, {**show, "secret": "dropped"})            # a field the contract lacks: the field goes
    CX.end_turn(SID, "k1")
    views = CX.for_reply(SID, "k1")["views"]
    assert views == [{"window": "viewer", "builds": [14], "colour_by": "y_plus_est", "range": [0, 1.5],
                      "parts": ["Wing"]}] * 2
    CX.begin_turn(SID, "k2")
    CX.end_turn(SID, "k2")
    assert "views" not in CX.for_reply(SID, "k2")                # a turn that showed nothing carries no list
