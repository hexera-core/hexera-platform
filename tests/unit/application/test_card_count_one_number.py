# Responsibility: Verify NOTE-61 - one number for the mesh (dev, 11 Dec, the yacht: the card said "about 632,262
# elements" - the count for nothing typed - while the run planned about 422k for the 400k he typed). With a count in
# the notes the card shows the count the run plans with them: the cost of their reading when it has landed (the run's
# own estimate), else the count the notes state, "as you asked", without the other count's time.
# Boundaries: pure over the stored plan fact and a session stand-in; the stored reading is faked.
from __future__ import annotations

from types import SimpleNamespace

from meshpipeline.application import fea_check as FC
from meshpipeline.application import part_matches as PM
from meshpipeline.contracts import user_notes as U

#: the yacht's stage sizing: one mesh, about 632,262 elements on a faster machine
SIZED = {"sized": True, "choice": False, "recommended": "full",
         "full": {"elements": 632262, "standard": False, "cores": 16, "minutes": 9, "usual_minutes": 5}}


def _facts(stand: dict | None) -> dict:
    got = dict(SIZED)
    if stand is not None:
        got["stand"] = stand
    return {FC.PLAN_FACT_KEY: got}


def test_the_card_says_the_count_he_asked_for():
    view = FC.plan_view(_facts({"elements": 400000, "mode": "about", "source": "asked"}))
    assert view["words"].startswith("About 400,000 elements, as you asked")
    assert "minutes" not in view["words"] and "632,262" not in view["words"]
    capped = FC.plan_view(_facts({"elements": 1500000, "mode": "at_most", "source": "asked"}))
    assert capped["words"].startswith("At most 1.5 million elements, as you asked")
    # the run's own estimate with the notes, once costed: said as the count, with no "as you asked"
    costed = FC.plan_view(_facts({"elements": 422000, "standard": False, "cores": 16, "source": "cost"}))
    assert costed["words"].startswith("About 422,000 elements") and "as you asked" not in costed["words"]
    # nothing typed: the sizing's own count, as before
    assert FC.plan_view(_facts(None))["words"].startswith("About 632,262 elements")


def test_the_count_now_is_the_cost_else_the_typed_count(monkeypatch):
    from meshpipeline.application import geometry_check

    notes = [U.make("400k cells", source="chat", turn=2)]
    session = SimpleNamespace(id="s1", user_notes=notes, request_txt="")
    monkeypatch.setattr(geometry_check, "read_check", lambda sid: {})
    monkeypatch.setattr(PM, "parts_seen", lambda check: {"table": []})
    stored: dict = {}
    monkeypatch.setattr(PM, "_read", lambda sid, name: stored or None)
    assert PM.count_now(session) == {"elements": 400000, "mode": "about", "source": "asked"}
    key = PM.key_of(PM.notes_of(notes, ""), [])
    stored.update(status="done", key=key, cost={"after": {"elements": 422000, "standard": False}})
    got = PM.count_now(session)
    assert got["elements"] == 422000 and got["source"] == "cost"
    # a cost of other notes is not this count; no notes, no count
    stored["key"] = "other"
    assert PM.count_now(session)["source"] == "asked"
    assert PM.count_now(SimpleNamespace(id="s1", user_notes=[], request_txt="")) is None
