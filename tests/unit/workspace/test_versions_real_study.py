# Responsibility: Verify the mesh family against package 04's real study engine (application/study_service on its
#   memory store), not a stand-in: the study is made waiting for Proceed, the round reserves three "as set" builds
#   that keep the base build's engine, no member's count is held below what the card showed, and the finished set is
#   saved as three versions of one family.
# Boundaries: the study engine's workers are not started (its starter is a no-op); the builds are finished by hand on
#   the seam's fake ledger. Public parts only: the numbers are made up for tests.
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from meshpipeline.application import study_service as SS
from meshpipeline.application import version_service as VS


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
BASE = [{"op": "size", "mm": 4.0}, {"op": "layers", "count": 8, "first_mm": 0.012},
        {"op": "count_target", "elements": 3_000_000}]


@pytest.fixture
def env(monkeypatch, fake_ledger):
    e = S.install(monkeypatch, fake_ledger)
    SS.reset()
    e.study_store = SS.use_memory()
    SS.configure(pusher=lambda *a: None, hooks=lambda *a: None, starter=lambda **k: None,
                 owner=lambda sid: ("u1", None), history=lambda *a: None)
    monkeypatch.setattr(VS, "_studies", lambda: SS)
    yield e
    SS.reset()


async def test_a_family_runs_on_the_real_study_engine(env):
    # a fine member past the 20 M build-without-asking count: the card shows it, so Proceed is the ask
    facts = {**S.CAR_FACTS, "cells": 10_000_000}
    env.build(14, facts=facts, files=S.CAR_FILES, engine="hexcore")
    got = await VS.propose_family(SID, base_build=14, ratio=1.3, commands=BASE, name="Wing")
    st = SS.get_study(got["study"])
    assert st.kind == "family" and st.status == "waiting_proceed"
    assert SS.study_record(got["study"])["session_id"] == SID

    started = await VS.start_family(SID, got["study"])
    workers = env.study_store.rounds(got["study"])[0]["workers"]
    assert len(workers) == 3 and {w["brief"]["mode"] for w in workers} == {"as_set"}
    assert all(w["brief"]["held"] == [] for w in workers)
    assert [w["brief"]["commands"][-1]["elements"] for w in workers] == \
        [round(10_000_000 / 1.3 ** 3), 10_000_000, round(10_000_000 * 1.3 ** 3)]
    assert {env.ledger.get_build(SID, w["build"]).engine for w in workers} == {"hexcore"}
    assert sorted(started["builds"].values()) == sorted(w["build"] for w in workers)

    for role, cells in (("coarse", 4_550_000), ("medium", 10_000_000), ("fine", 21_970_000)):
        env.build(started["builds"][role], facts={**facts, "cells": cells}, files=S.CAR_FILES)
    sent = await VS.study_ended(got["study"])
    assert len(sent) == 1 and sent[0][1]["kind"] == "family"
    vs = await VS.list_versions(SID)
    assert sorted(v["family"]["role"] for v in vs) == ["coarse", "fine", "medium"]
    assert {v["family"]["set"] for v in vs} == {"Wing family v1"}
