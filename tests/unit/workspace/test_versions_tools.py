# Responsibility: Verify engineer/ws_tools/versions: no version is saved and no family started without the user's
#   Proceed on that card (fake Opus calls), the cards go out through the registry, compute_gci answers from the user's
#   numbers, and the study_ended / turn_end hooks send the family table and the winner's offer.
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest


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


@pytest.fixture
def env(monkeypatch, fake_ledger, fake_session):
    e = S.install(monkeypatch, fake_ledger)
    e.session = lambda context=None, role="lead": fake_session(role=role, session_id=SID,
                                                               t=S.turn(context))
    e.T = S.tools_module(monkeypatch, e)
    e.build(14, facts=S.CAR_FACTS, files=S.CAR_FILES)
    return e


async def _propose(env):
    got = await env.T.propose_version(env.session(), {"name": "Wing", "build": 14, "number": "1.2", "note": "Base 4 mm.",
                                                    "bundle": ["all"], "key_numbers": ["cells", "worst_shape"]})
    assert "error" not in got, got
    return got["proposal"]


async def test_propose_sends_the_version_card_and_saves_nothing(env):
    pid = await _propose(env)
    assert [c["kind"] for _s, c in env.cards] == ["version"]
    assert env.cards[0][1]["ref"] == pid and env.cards[0][1]["buttons"] == ["proceed"]
    assert env.records.versions == {}


async def test_the_card_holds_the_version_and_only_its_press_saves_it(env):
    from meshpipeline.application import card_rule as CR
    from meshpipeline.application import version_service as VS
    from meshpipeline.contracts import start_gate
    pid = await _propose(env)
    row = CR.front(SID)
    assert (row["kind"], row["ref"], row["state"]) == ("version", pid, CR.WAITING)
    with start_gate.pressed(start_gate.CARD, session_id=SID, card_id=row["id"], revision=1, kind="version", ref=pid):
        v = await VS.make(SID, pid)
    assert v["latest"] and len(env.records.versions) == 1 and env.label(14) == "Wing v1.2"


async def test_a_refusal_is_words_not_an_exception(env):
    got = await env.T.propose_version(env.session(), {"name": "Wing", "build": 99, "number": "1.0", "bundle": ["all"]})
    assert got == {"error": "there is no build #99 on this part"}
    got = await env.T.propose_version(env.session(), {"name": "Wing", "build": 14, "number": "one", "bundle": ["all"]})
    assert "major.minor" in got["error"]


async def test_a_family_goes_on_the_card_and_starts_nothing(env):
    from meshpipeline.application import card_rule as CR
    got = await env.T.propose_family(env.session(), {"base_build": 14, "ratio": 1.3, "name": "Wing",
                                                   "commands": [{"op": "size", "mm": 4.0}]})
    assert env.cards[-1][1]["kind"] == "family" and env.studies.rounds == {}
    assert CR.front(SID)["ref"] == got["study"] and "Proceed" in got["next"]
    # on a fresh part too: Opus's own plan, no base build asked for (Areen, 18 Dec)
    fresh = await env.T.propose_family(env.session(), {"ratio": 1.4, "name": "Bracket", "cells": 900_000,
                                                     "commands": [{"op": "size", "mm": 4.0}]})
    assert [r[0] for r in fresh["rows"]][:4] == ["Coarse", "Medium", "Fine", "Ratio"] and env.studies.rounds == {}


async def test_fix_family_builds_nothing_before_the_press(env):
    got = await env.T.propose_family(env.session(), {"ratio": 1.4, "name": "Bracket", "cells": 900_000,
                                                   "commands": [{"op": "size", "mm": 4.0}]})
    no = await env.T.fix_family(env.session(), {"study": got["study"], "roles": ["fine"], "why": "x"})
    assert "error" in no and env.studies.rounds == {}


def test_compute_gci_from_the_users_numbers_and_cell_counts(env):
    got = env.T.compute_gci(env.session(), {"values": [812, 826, 831], "cells": [1_100_000, 2_500_000, 5_600_000]})
    assert got["order"] > 0 and got["gci_fine_pct"] > 0
    assert got["values_fine_to_coarse"] == [831.0, 826.0, 812.0]
    assert "error" in env.T.compute_gci(env.session(), {"values": [1, 2, 3]})
    assert "exactly three" in env.T.compute_gci(env.session(), {"values": [1, 2], "h": [1, 2]})["error"]


def test_study_ended_from_sync_code_runs_to_its_end_and_turn_end_sends_the_offer(env):
    """The study engine calls study_ended through the sync run_hooks with no loop running; the session awaits
    turn_end."""
    st = env.studies.create_study(SID, kind="study", name="Best shape", aim=None, limits=[], vary=[],
                                  worker_mode="fix", plan="", budget_builds=6, card_numbers=["cells"])
    env.studies.end(st["id"], best={"build": 14, "why": "Best shape."}, status="ended")
    assert env.T.on_study_ended(st["id"]) is None
    assert env.cards == []                                  # waits for the lead's turn to end
    asyncio.run(env.T.on_turn_end(env.session(role="worker"), "done"))   # a worker's turn sends nothing
    assert env.cards == []
    asyncio.run(env.T.on_turn_end(env.session(), "done"))
    assert [c["kind"] for _s, c in env.cards] == ["version"]


async def test_study_ended_inside_a_running_loop_runs_on_its_own_thread(env):
    st = env.studies.create_study(SID, kind="study", name="Best shape", aim=None, limits=[], vary=[],
                                  worker_mode="fix", plan="", budget_builds=6, card_numbers=["cells"])
    env.studies.end(st["id"], best={"build": 14, "why": "Best shape."}, status="stopped")
    th = env.T.on_study_ended(st["id"])
    assert th is not None
    await asyncio.to_thread(th.join, 30)
    assert [c["kind"] for _s, c in env.cards] == ["version"]


def test_the_tools_and_hooks_are_registered(env):
    names = {"propose_version", "propose_family", "fix_family", "compute_gci"}
    reg = env.T.R
    # nothing Opus holds saves a version or starts a family: only the card's press does
    assert not {"make_version", "start_family"} & {spec["function"]["name"] for spec in reg.tools("lead")}
    assert all(reg.registered(n) is not None for n in names)
    assert all(reg.registered(n).roles == frozenset({"lead"}) for n in names)
    assert names <= {spec["function"]["name"] for spec in reg.tools("lead")}
    assert not names & {spec["function"]["name"] for spec in reg.tools("worker")}
    hooked = {name: [getattr(fn, "__module__", "") for fn in reg._ordered(name)] for name in ("study_ended", "turn_end")}
    assert all(env.T.__name__ in mods for mods in hooked.values())
    assert "Versions." in reg.prompt_text("lead") and "Versions." not in reg.prompt_text("worker")
