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
    # a fine member past the 20 M build-without-asking count: the card shows it, so Proceed is the ask. Build #14 is
    # the medium one as it is: only the other two are built (Areen, 18 Dec)
    facts = {**S.CAR_FACTS, "cells": 10_000_000}
    env.build(14, facts=facts, files=S.CAR_FILES, engine="hexcore")
    got = await VS.propose_family(SID, base_build=14, ratio=1.3, commands=BASE, name="Wing")
    st = SS.get_study(got["study"])
    assert st.kind == "family" and st.status == "waiting_proceed"
    assert SS.study_record(got["study"])["session_id"] == SID

    started = await VS.start_family(SID, got["study"])
    workers = env.study_store.rounds(got["study"])[0]["workers"]
    assert len(workers) == 2 and {w["brief"]["mode"] for w in workers} == {"fix"}
    assert all(w["brief"]["held"] == [] for w in workers)
    assert [w["brief"]["commands"][-1]["elements"] for w in workers] == \
        [round(10_000_000 / 1.3 ** 3), round(10_000_000 * 1.3 ** 3)]
    assert {env.ledger.get_build(SID, w["build"]).engine for w in workers} == {"hexcore"}
    assert started["builds"]["medium"] == 14 and sorted(started["started"]) == sorted(w["build"] for w in workers)

    for role, cells in (("coarse", 4_550_000), ("fine", 21_970_000)):
        env.build(started["builds"][role], facts={**facts, "cells": cells}, files=S.CAR_FILES)
    sent = await VS.study_ended(got["study"])
    assert len(sent) == 1 and sent[0][1]["kind"] == "family"
    vs = await VS.list_versions(SID)
    assert sorted(v["family"]["role"] for v in vs) == ["coarse", "fine", "medium"]
    assert {v["family"]["set"] for v in vs} == {"Wing family v1"}


async def test_a_family_on_a_fresh_part_builds_three_at_once_and_is_put_right_inside_itself(env):
    """Areen, 18 Dec: "give me a coarse, medium and fine mesh" on a part with no mesh. The same settings for all three
    but the size scale; counts are "about" on the card; real counts that miss the ratio are put right in the same
    family, within the builds the card said."""
    plan = [{"op": "size", "where": ["all"], "size_mm": 4.0}, BASE[1]]                # (as Opus's size tool keeps it)
    got = await VS.propose_family(SID, ratio=1.4, commands=plan, name="Bracket", cells=1_000_000)
    rows = {r[0]: r[1] for r in got["card"]["rows"]}
    assert rows["Coarse"] == "5.6 mm \u00b7 about 364 k cells"
    assert rows["Medium"].startswith("4 mm \u00b7 about 1") and rows["Fine"].startswith("2.86 mm \u00b7 about 2.7")
    assert rows["Builds"] == ("3 meshes at once, each looked at and its bad spots fixed, plus up to 3 more builds "
                              "(one per level) to put the same fix on every level or even out a step")
    assert rows["Bad spots"] == "Each mesh looked at and fixed, the same fix on every level"
    assert SS.get_study(got["study"]).budget.builds == 6

    started = await VS.start_family(SID, got["study"])
    workers = env.study_store.rounds(got["study"])[0]["workers"]
    assert len(workers) == 3 and len(env.study_store.rounds(got["study"])) == 1
    sizes = [next(c["size_mm"] for c in w["brief"]["commands"] if c["op"] == "size") for w in workers]
    assert sizes == pytest.approx([4 * 1.4, 4.0, 4 / 1.4], rel=1e-3)
    layers = [next(c for c in w["brief"]["commands"] if c["op"] == "layers") for w in workers]
    assert all((x["count"], x["first_mm"]) == (8, 0.012) for x in layers), "only the size scale differs"

    facts = {**S.CAR_FACTS}
    for role, cells in (("coarse", 380_000), ("medium", 1_040_000), ("fine", 1_900_000)):      # the fine one fell short
        env.build(started["builds"][role], facts={**facts, "cells": cells}, files=S.CAR_FILES)
    said = await VS.family_facts(got["study"])
    assert "medium to fine: 1.22 per direction (misses the wanted ratio)" in said and "fix_family" in said
    assert "coarse to medium: 1.40 per direction" in said and "Never ask the user to start over" in said

    briefs, roles = await VS.family_fix_briefs(SID, got["study"], ["fine"])
    assert roles == ["fine"] and len(briefs) == 1
    size = next(c["size_mm"] for c in briefs[0]["commands"] if c["op"] == "size")
    assert size == pytest.approx((4 / 1.4) * (1_900_000 / (1_040_000 * 1.4 ** 3)) ** (1 / 3), rel=1e-3)
    rnd = SS.start_round(got["study"], why="The fine mesh again.", briefs=briefs)       # (within the approved budget)
    new = [w.build for w in rnd.workers]
    await VS.family_fix_started(SID, got["study"], roles, new)
    env.build(new[0], facts={**facts, "cells": 2_860_000}, files=S.CAR_FILES)
    assert "The ratio is met" in await VS.family_facts(got["study"])
    sent = await VS.study_ended(got["study"])
    done = {r[0]: r[1] for r in sent[0][1]["rows"]}
    assert done["Fine"].startswith(f"#{new[0]} \u00b7 2.9 M cells") and "about" not in str(done)
    assert done["Saved as"] == "Bracket family v1"


async def test_a_fresh_family_needs_a_size_and_an_estimate_never_a_base_mesh(env):
    with pytest.raises(VS.VersionError, match="about how many cells"):
        await VS.propose_family(SID, ratio=1.4, commands=BASE[:1])
    with pytest.raises(VS.VersionError, match="set no size"):
        await VS.propose_family(SID, ratio=1.4, commands=BASE[1:2], cells=1_000_000)
