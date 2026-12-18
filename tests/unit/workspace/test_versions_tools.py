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


async def test_make_version_without_proceed_saves_nothing(env):
    pid = await _propose(env)
    for ctx in ({}, {"version": "vp_someone_else"}, {"study": pid}, {"build": 14}):
        got = await env.T.make_version(env.session(context=ctx), {"proposal": pid})
        assert "has not pressed Proceed" in got["error"]
    assert env.records.versions == {} and env.label(14) is None


async def test_make_version_after_proceed_saves_it(env):
    pid = await _propose(env)
    got = await env.T.make_version(env.session(context={"version": pid}), {"proposal": pid})
    assert got["saved"] == "Wing v1.2" and got["version"]["latest"]
    assert len(env.records.versions) == 1 and env.label(14) == "Wing v1.2"


async def test_a_refusal_is_words_not_an_exception(env):
    got = await env.T.propose_version(env.session(), {"name": "Wing", "build": 99, "number": "1.0", "bundle": ["all"]})
    assert got == {"error": "there is no build #99 on this part"}
    got = await env.T.propose_version(env.session(), {"name": "Wing", "build": 14, "number": "one", "bundle": ["all"]})
    assert "major.minor" in got["error"]


async def test_start_family_needs_proceed_on_that_family(env):
    got = await env.T.propose_family(env.session(), {"base_build": 14, "ratio": 1.3, "name": "Wing",
                                                   "commands": [{"op": "size", "mm": 4.0}]})
    study = got["study"]
    assert env.cards[-1][1]["kind"] == "family"
    refused = await env.T.start_family(env.session(context={"version": study}), {"study": study})
    assert "has not pressed Proceed" in refused["error"] and env.studies.rounds == {}
    ok = await env.T.start_family(env.session(context={"study": study}), {"study": study})
    assert set(ok["started"]) == {"coarse", "medium", "fine"}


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
    names = {"propose_version", "make_version", "propose_family", "start_family", "compute_gci"}
    reg = env.T.R
    assert all(reg.registered(n) is not None for n in names)
    assert all(reg.registered(n).roles == frozenset({"lead"}) for n in names)
    assert names <= {spec["function"]["name"] for spec in reg.tools("lead")}
    assert not names & {spec["function"]["name"] for spec in reg.tools("worker")}
    hooked = {name: [getattr(fn, "__module__", "") for fn in reg._ordered(name)] for name in ("study_ended", "turn_end")}
    assert all(env.T.__name__ in mods for mods in hooked.values())
    assert "Versions." in reg.prompt_text("lead") and "Versions." not in reg.prompt_text("worker")
