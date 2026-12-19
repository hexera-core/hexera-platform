# Responsibility: Verify that one more mesh in a family the part already has goes on ONE card that adds to that same
#   family (Areen's stack, 19 Dec: "add one more build to the family, finer, at 1.8 mm" got "a fourth, extra-fine
#   mesh is on the card" and no card, then a new one-build study): the same study runs again for its next round, its
#   budget raised by the meshes added, the new mesh at the size asked, saved in the same set with nothing saved twice;
#   and that Opus never says a card waits when none does.
# Boundaries: package 04's real study engine on its memory store, with no workers started; builds finished by hand on
#   the fake ledger. Opus is not called: the reply check is driven directly. Public parts only: made-up numbers.
from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from meshpipeline.application import card_press as CP
from meshpipeline.application import study_lead as LEAD
from meshpipeline.application import study_service as SS
from meshpipeline.application import version_service as VS
from meshpipeline.engineer import session as ES
from meshpipeline.engineer.ws_tools import versions as VT


def _support():
    name = "_hexera_versions_support"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("test_versions_support.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


S = _support()
SID = S.SID
PLAN = [{"op": "size", "where": ["all"], "size_mm": 4.0}, {"op": "layers", "count": 8, "first_mm": 0.012}]


class _Store:
    def __init__(self):
        self.data = {}

    def exists(self, *, object_key):
        return object_key in self.data

    def get_bytes(self, *, object_key):
        return self.data[object_key]

    def put_json(self, key, data):
        self.data[key] = json.dumps(data).encode()


@pytest.fixture
def env(monkeypatch, fake_ledger):
    e = S.install(monkeypatch, fake_ledger)
    SS.reset()
    e.study_store = SS.use_memory()
    SS.configure(pusher=lambda *a: None, hooks=lambda *a: None, starter=lambda **k: None,
                 owner=lambda sid: ("u1", None), history=lambda *a: None)
    monkeypatch.setattr(VS, "_studies", lambda: SS)
    LEAD.set_ports(store=_Store())
    yield e
    LEAD.set_ports(store=None)
    SS.reset()


async def _finished_family(env):
    """Bracket: coarse 5.6, medium 4, fine 2.86 mm; built, ended by the lead, its set saved."""
    got = await VS.propose_family(SID, ratio=1.4, commands=PLAN, name="Bracket", cells=1_000_000)
    LEAD.adopt(SID, got["study"], "family")
    started = await VS.start_family(SID, got["study"])
    for role, cells in (("coarse", 364_000), ("medium", 1_000_000), ("fine", 2_740_000)):
        env.build(started["builds"][role], facts={**S.CAR_FACTS, "cells": cells}, files=S.CAR_FILES)
    SS.end_study(got["study"], best=None)
    sent = await VS.study_ended(got["study"])
    assert sent and len(await VS.list_versions(SID)) == 3
    meta = LEAD.study_meta(got["study"])
    LEAD._save_meta(got["study"], {**meta, "closed": True})            # (the lead ended it: end_study closes it)
    return got["study"], started


async def test_one_more_mesh_goes_on_one_card_that_adds_to_the_same_family(env):
    study, started = await _finished_family(env)
    budget = SS.get_study(study).budget.builds
    assert SS.get_study(study).status == "ended" and budget == 3 + VS.FAMILY_FIXES

    got = await VS.propose_extension(SID, study, members=[{"size_mm": 1.8}])
    card = got["card"]
    rows = {r[0]: r[1] for r in card["rows"]}
    assert card["kind"] == "family" and card["ref"] == study and card["buttons"] == ["proceed"]
    assert list(rows)[:4] == ["Coarse", "Medium", "Fine", "Finer"], "in size order, the new one last"
    assert rows["Fine"] == f"build #{started['builds']['fine']}, as it is \u00b7 2.7 M cells"
    about = round(2_740_000 * ((4 / 1.4) / 1.8) ** 3)                    # (from the fine mesh's real count)
    assert rows["Finer"] == f"1.8 mm \u00b7 about {VS.count_words(about)} cells \u00b7 new"
    assert rows["Builds"] == "1 more, in this family" and rows["Saved as"] == "Bracket family v1"
    assert SS.get_study(study).status == "ended", "nothing runs before the card's Proceed"

    pressed = await VS.start_family(SID, study)
    st = SS.get_study(study)
    assert st.status == "running" and st.budget.builds == budget + 1, "the same study, its budget raised by one"
    rounds = env.study_store.rounds(study)
    assert len(rounds) == 2 and len(rounds[1]["workers"]) == 1, "its next round, one build"
    brief = rounds[1]["workers"][0]["brief"]
    assert [c["size_mm"] for c in brief["commands"] if c["op"] == "size"] == [pytest.approx(1.8)]
    assert not any(c["op"] == "count_target" for c in brief["commands"])
    assert next(c for c in brief["commands"] if c["op"] == "layers")["count"] == 8, "nothing else changed"
    assert brief["held"] == [], "the count the card showed is not held below"
    assert pressed["added"] == ["finer"] and pressed["builds"]["finer"] == rounds[1]["workers"][0]["build"]
    assert LEAD.study_meta(study)["closed"] is False, "its round wakes the lead again"

    env.build(pressed["builds"]["finer"], facts={**S.CAR_FACTS, "cells": 7_900_000}, files=S.CAR_FILES)
    said = await VS.family_facts(study)
    assert "finer: #" in said and "fine to finer: " in said and "not held to the ratio" in said
    assert "The ratio is met" in said, "an added mesh never asks for fix_family"

    SS.end_study(study, best=None)
    sent = await VS.study_ended(study)
    done = {r[0]: r[1] for r in sent[0][1]["rows"]}
    assert done["Finer"].startswith(f"#{pressed['builds']['finer']} \u00b7 7.9 M cells")
    assert done["Saved as"] == "Bracket family v1"
    vs = await VS.list_versions(SID)
    assert sorted(v["family"]["role"] for v in vs) == ["coarse", "fine", "finer", "medium"], "nothing saved twice"
    assert {v["family"]["set"] for v in vs} == {"Bracket family v1"}


async def test_a_scale_and_a_role_name_and_a_running_family(env):
    got = await VS.propose_family(SID, ratio=1.4, commands=PLAN, name="Bracket", cells=1_000_000)
    started = await VS.start_family(SID, got["study"])
    env.build(started["builds"]["coarse"], facts={**S.CAR_FACTS, "cells": 364_000}, files=S.CAR_FILES)
    budget = SS.get_study(got["study"]).budget.builds
    out = await VS.propose_extension(SID, got["study"], members=[{"scale": 1 / 1.4 ** 2, "role": "Extra fine"}])
    assert [r[0] for r in out["card"]["rows"]][3] == "Extra fine"
    pressed = await VS.start_family(SID, got["study"])
    assert SS.get_study(got["study"]).budget.builds == budget + 1 and pressed["added"] == ["extra fine"]
    brief = env.study_store.rounds(got["study"])[1]["workers"][0]["brief"]
    assert next(c["size_mm"] for c in brief["commands"] if c["op"] == "size") == pytest.approx(4 / 1.4 ** 2, rel=1e-4)


async def test_what_cannot_be_added_is_said(env):
    got = await VS.propose_family(SID, ratio=1.4, commands=PLAN, name="Bracket", cells=1_000_000)
    with pytest.raises(VS.VersionError, match="has not started"):
        await VS.propose_extension(SID, got["study"], members=[{"size_mm": 1.8}])
    await VS.start_family(SID, got["study"])
    with pytest.raises(VS.VersionError, match="size_mm"):
        await VS.propose_extension(SID, got["study"], members=[{}])
    counted = [{"op": "count_target", "elements": 500_000}, PLAN[1]]
    got2 = await VS.propose_family(SID, ratio=1.4, commands=counted, name="Shaft", cells=500_000)
    await VS.start_family(SID, got2["study"])
    with pytest.raises(VS.VersionError, match="give its scale"):
        await VS.propose_extension(SID, got2["study"], members=[{"size_mm": 1.8}])


def test_a_study_takes_more_builds_only_once_it_has_started(env):
    st = SS.create_study(SID, kind="family", name="F", aim=None, limits=[], vary=[], worker_mode="as_set", plan="p",
                         budget_builds=3, card_numbers=[])
    with pytest.raises(SS.StudyError, match="has not started"):
        SS.reopen_study(st.id, more_builds=1)
    env.study_store.update(st.id, lambda r: r.update(status="ended", ended_hook=True, ended_at="x", used_builds=3))
    again = SS.reopen_study(st.id, more_builds=2, user_cells=9_000_000)
    rec = SS.study_record(st.id)
    assert again.status == "running" and again.budget.builds == 5
    assert rec["ended_hook"] is False and rec["ended_at"] is None and rec["user_cells"] == 9_000_000


async def test_the_tool_puts_up_the_card_on_the_newest_family(env, monkeypatch):
    study, _ = await _finished_family(env)
    put = []
    monkeypatch.setattr(VT, "_card_up", lambda sid, kind, ref, card: put.append((kind, ref, card["rows"])))
    who = SimpleNamespace(session_id=SID, role="lead")
    out = await VT.extend_family(who, {"members": [{"size_mm": 1.8}]})
    assert out["study"] == study and put and put[0][:2] == ("family", study) and "Proceed" in out["next"]
    monkeypatch.setattr(LEAD, "latest_family", lambda sid: None)
    assert "no mesh family" in (await VT.extend_family(who, {"members": [{"size_mm": 1.8}]}))["error"]


async def test_the_press_says_it_adds_to_the_family(monkeypatch):
    async def started(sid, ref):
        return {"round": 2, "builds": {}, "started": [9], "added": ["finer"]}
    said = []

    async def say(ask, line, **k):
        said.append(line)
    monkeypatch.setattr(VS, "start_family", started)
    monkeypatch.setattr(CP, "_say", say)
    ask = SimpleNamespace(session_id=uuid.UUID(SID))
    out = await CP._start_family(ask, None, {"ref": "st_1"})
    assert out["reply"] == "Building 1 more mesh in the family. I'll show it with the others when done." == said[0]


# ------------------------------------------------------------------------------------- no "on the card" without one
def _talk(*, waits=False, delivered=None, change=False):
    return SimpleNamespace(s={"delivered": delivered}, t={}, _card_waits=lambda: waits, _change_waits=lambda: change)


def test_a_card_said_with_none_waiting_goes_back_to_opus():
    words = "Good idea. A fourth, extra-fine mesh at 1.8 mm is on the card. Press Proceed to build it."
    refused, sent = ES.EngineerSession._card_said(_talk(), words, "")
    assert refused and "no card is up" in refused["refused"] and "extend_family" in refused["refused"] and sent == ""


def test_a_card_that_waits_or_comes_with_the_reply_lets_it_through():
    words = "It's on the card: press Proceed to build it."
    assert ES.EngineerSession._card_said(_talk(waits=True), words, "") == (None, words)
    assert ES.EngineerSession._card_said(_talk(), words, "one mesh at 2 mm") == (None, words)
    assert ES.EngineerSession._card_said(_talk(delivered="b1", change=True), words, "") == (None, words)
    plain = "The fine mesh came to 2.7 M cells."
    assert ES.EngineerSession._card_said(_talk(), plain, "") == (None, plain)


def test_out_of_refusals_the_card_sentences_go():
    ns = _talk()
    words = "Sure. A fourth, extra-fine mesh is on the card. It should be about 7.9 M cells."
    for _ in range(ES.CARD_REFUSALS):
        assert ES.EngineerSession._card_said(ns, words, "")[0]
    refused, sent = ES.EngineerSession._card_said(ns, words, "")
    assert refused is None and sent == "Sure. It should be about 7.9 M cells."
    ns2 = _talk()
    ns2.t["card_refusals"] = ES.CARD_REFUSALS
    assert ES.EngineerSession._card_said(ns2, "Press Proceed to build it.", "") == (None, ES.NO_CARD_YET)
    assert ES._card_claims("It\u2019s on the card now") and not ES._card_claims("The card shows the real counts.")
