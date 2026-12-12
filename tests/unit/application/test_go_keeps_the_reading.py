# Responsibility: Verify NOTE-48's one reading at "go": a message that only starts the run ("Proceed", "go", "yes do it")
#       adds no ask, so the card, the cost and the run keep the model reading of the last message that said something.
#       Dev, 11 Dec, build 46e485737, job 19ec1c38 (boss_two_sides, "hex mesh, 5 mm"): the typed "Proceed" moved the
#       words on from the reading's key, the card read for it held no model (model_kinds [], engine "tetrahedral or
#       shell mesh / Tetrahedra, 10-node") and the run then went the brick route.
# Boundaries: the real card read (application/card_read.read_shared) and model spec (application/model_spec) over an
#       in-memory store; the part's facts, the route and the model's reading are faked. No model, no mesh.
from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from meshpipeline.application import card_read as CR
from meshpipeline.application import model_spec as SPEC
from meshpipeline.contracts import model_spec as MS


def _spec(treatments: dict[str, str]) -> dict:
    s = MS.empty()
    s["bodies"] = {k: {"treatment": v} for k, v in treatments.items()}
    return s


class _World:
    """The store, the part and the model's reader: each reading answers the treatments the last real ask said."""

    def __init__(self, monkeypatch, bodies: list[str], reading: dict[str, str]):
        self.store: dict = {}
        self.reads: list[list[str]] = []
        self.reading = reading
        facts = {"bodies": [{"id": b, "name": n} for b, n in zip(bodies, ("Block", "Y_Panel", "mY_Panel"),
                                                                 strict=False)]}
        from meshpipeline.agents.intake import model_spec_reader as R
        from meshpipeline.application import geometry_check as GC
        monkeypatch.setattr(GC, "read_check", lambda sid: {})
        monkeypatch.setattr(SPEC, "_route", lambda session, check: SPEC.ROUTE_FEA)
        monkeypatch.setattr(SPEC, "_facts", lambda sid: copy.deepcopy(facts))
        monkeypatch.setattr(SPEC, "load", lambda sid: copy.deepcopy(self.store.get(sid) or {}))
        monkeypatch.setattr(SPEC, "save", lambda sid, rec: self.store.__setitem__(sid, copy.deepcopy(dict(rec))))
        monkeypatch.setattr(CR, "_mark", lambda sid: {})
        monkeypatch.setattr(CR, "_set_mark", lambda sid, key, done: None)

        def read_sync(words, facts, **kw):
            self.reads.append([str(w.get("text")) for w in words])
            return _spec(self.reading)
        monkeypatch.setattr(R, "read_sync", read_sync)


def _session(*texts: str) -> SimpleNamespace:
    return SimpleNamespace(id="s1", owner_id="u1", messages=[{"role": "user", "content": t} for t in texts],
                           user_notes=[], job_id=None, intake_gate={})


@pytest.mark.parametrize("go", ["Proceed", "go", "yes do it", "ok, let's go"])
def test_a_go_keeps_the_hex_reading_for_the_card_and_the_run(monkeypatch, go):
    w = _World(monkeypatch, ["Part_1"], {"Part_1": "solid_hex"})
    first = _session("FEA", "hex mesh, 5 mm")
    CR.read_shared(first)
    assert len(w.reads) == 1 and SPEC.plan_kinds(first) == ["solid_hex"]
    then = _session("FEA", "hex mesh, 5 mm", go)
    got = CR.read_shared(then)
    assert len(w.reads) == 1, w.reads                         # the go is not read again: nothing new was asked
    assert got["status"] == "ready"
    assert SPEC.plan_kinds(then) == ["solid_hex"]             # the card's model kinds: hex, never []
    assert SPEC.plan_engine_words(SPEC.plan_kinds(then)) == SPEC.PLAN_HEX_ENGINE
    assert MS.treatments(SPEC.for_run("s1")) == {"Part_1": "solid_hex"}       # the run obeys the same reading


def test_a_go_keeps_the_shell_and_solid_reading(monkeypatch):
    bodies = ["Part_1", "Part_2", "Part_3"]
    w = _World(monkeypatch, bodies, {"Part_1": "solid", "Part_2": "shell", "Part_3": "shell"})
    first = _session("FEA", "I want this to be solid, everything else a shell")
    CR.read_shared(first)
    mix = SPEC.plan_mix(first)
    assert mix and SPEC.plan_kinds(first) == ["shell", "solid"]
    then = _session("FEA", "I want this to be solid, everything else a shell", "Proceed")
    CR.read_shared(then)
    assert len(w.reads) == 1
    assert SPEC.plan_kinds(then) == ["shell", "solid"] and SPEC.plan_mix(then) == mix
    assert SPEC.plan_engine_words(SPEC.plan_kinds(then)) == "shell and solid mesh"


@pytest.mark.parametrize("words", ["go with 2 mm", "proceed but finer at the holes", "go?", "don't go yet",
                                   "make it solid"])
def test_words_that_ask_something_are_read(monkeypatch, words):
    w = _World(monkeypatch, ["Part_1"], {"Part_1": "solid_hex"})
    CR.read_shared(_session("FEA", "hex mesh, 5 mm"))
    CR.read_shared(_session("FEA", "hex mesh, 5 mm", words))
    assert len(w.reads) == 2 and w.reads[-1][-1] == words


def test_only_starts_the_run():
    for t in ("Proceed", "proceed", "go", "go ahead", "yes do it", "ok let's go", "start"):
        assert SPEC.only_starts_the_run(t), t
    for t in ("", "go with 2 mm", "proceed?", "hex mesh", "not yet", "go, but finer at the fillets", "thanks"):
        assert not SPEC.only_starts_the_run(t), t
