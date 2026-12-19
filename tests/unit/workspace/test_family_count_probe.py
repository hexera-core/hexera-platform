# Responsibility: ROUND 1 OF A MESH FAMILY HITS ITS RATIO (integration, 19 Dec): two test meshes of the plan's own
#   commands before the first round give how the part's count grows, and each level is sized from that fit, so the
#   spare builds go on fixes, not on evening out steps. A test mesh that fails leaves today's plan, said.
# Boundaries: no mesher: a fake count law stands for the part (a volume term and a surface term, as a real part's
#   count grows slower than size^-3).
from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import pytest

from meshpipeline.application import family_probe as FP
from meshpipeline.application import study_service as SS
from meshpipeline.application import study_workers as SW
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
PLAN = [{"op": "size", "where": ["all"], "size_mm": 4.0}, {"op": "growth", "rate": 1.2}]


def part_cells(h: float, vol: float = 120_000.0, area: float = 30_000.0) -> float:
    """A part whose count grows slower than h^-3: tetrahedra filling the volume plus a surface layer."""
    return 6.0 * vol / h ** 3 + 3.0 * area / h ** 2


def size_of(commands: list[dict]) -> float:
    return next(float(c["size_mm"]) for c in commands if c.get("op") == "size")


def steps(cells: list[float]) -> list[float]:
    return [round((b / a) ** (1 / 3), 4) for a, b in zip(cells, cells[1:])]


@pytest.fixture
def env(monkeypatch, fake_ledger):
    e = S.install(monkeypatch, fake_ledger)
    SS.reset()
    e.study_store = SS.use_memory()
    SS.configure(pusher=lambda *a: None, hooks=lambda *a: None, starter=lambda **k: None,
                 owner=lambda sid: ("u1", None), history=lambda *a: None)
    monkeypatch.setattr(VS, "_studies", lambda: SS)
    monkeypatch.setattr(SW, "_store", lambda: e.objects)
    e.built = []

    def probe(session_id, scaled, *, ratio, guess, engine, at=None, levels=3):
        def build(commands):
            e.built.append(commands)
            return int(round(part_cells(size_of(commands))))
        return FP.run(build, scaled, ratio, guess, at)
    old = VS.use_count_probe(probe)
    yield e
    VS.use_count_probe(old)
    SS.reset()


def _round_one(env, study) -> list[float]:
    workers = env.study_store.rounds(study)[0]["workers"]
    by_role = {w["brief"]["note"].split(":")[0].split(", ")[1]: w for w in workers}
    return [part_cells(size_of(by_role[r]["brief"]["commands"])) for r in VS.ROLES]


# ---------------------------------------------------------------------------------------------------------- the fit
def test_the_fit_finds_the_volume_and_surface_terms_and_the_levels_step_by_the_ratio():
    pts = [(k, part_cells(4.0 * k)) for k in (1 / 1.3, 1.3)]
    fit = FP.fit(pts)
    assert fit["a"] == pytest.approx(6.0 * 120_000 / 64) and fit["b"] == pytest.approx(3.0 * 30_000 / 16)
    assert 2.0 < FP.exponent(fit, 1.0) < 3.0
    plan = FP.level_plan(fit, 1.3, VS.ROLES, 1)
    assert [m["role"] for m in plan] == list(VS.ROLES) and plan[1]["scale"] == 1.0
    real = [part_cells(4.0 * m["scale"]) for m in plan]
    assert steps(real) == [pytest.approx(1.3, abs=1e-3)] * 2
    # sizes stepped by the ratio alone fall short on such a part: the 19 Dec block's 1.23 / 1.18
    plain = [part_cells(4.0 * k) for k in (1.3, 1.0, 1 / 1.3)]
    assert all(s < 1.27 for s in steps(plain))


def test_a_count_steeper_than_size_cubed_fits_a_power_law_and_one_that_does_not_step_fails():
    fit = FP.fit([(1.0, 10_000.0), (1.69, 10_000.0 * 1.69 ** -3.4)])
    assert set(fit) == {"c", "d"} and fit["d"] == pytest.approx(3.4)
    with pytest.raises(FP.ProbeFailed, match="did not step"):
        FP.fit([(1.0, 5_000.0), (1.69, 5_000.0)])
    with pytest.raises(FP.ProbeFailed, match="outside what a volume mesh does"):
        FP.fit([(1.0, 5_000.0), (1.69, 4_900.0)])


def test_the_test_meshes_are_the_fine_and_coarse_levels_on_a_small_part_and_grown_on_a_big_one():
    seen = []

    def build(commands):
        seen.append(commands[0])
        return int(part_cells(4.0 * commands[0]))
    FP.run(build, lambda k: [k], 1.3, 8_000)
    assert seen == [pytest.approx(1 / 1.3), pytest.approx(1.3)]
    seen.clear()
    # a part estimated at 2 M cells: the test meshes are a few thousand to 20,000, never the levels themselves
    FP.run(lambda c: seen.append(c[0]) or int(2_000_000 * c[0] ** -3), lambda k: [k], 1.3, 2_000_000)
    assert seen[0] == pytest.approx((2_000_000 / FP.PROBE_CELLS) ** (1 / 3))
    assert 2_000_000 * seen[0] ** -3 == pytest.approx(FP.PROBE_CELLS) and seen[1] == pytest.approx(seen[0] * 1.69)


def test_a_test_mesh_far_over_its_aim_is_built_once_more_at_the_size_its_count_says():
    seen = []

    def build(commands):                      # the estimate said 2 M; the part has ten times that
        seen.append(commands[0])
        return int(20_000_000 * commands[0] ** -3)
    pts = FP.run(build, lambda k: [k], 1.3, 2_000_000)
    assert len(seen) == 3 and pts[0][1] == pytest.approx(FP.PROBE_CELLS, rel=0.01)


# ----------------------------------------------------------------------------------------------------- the family
async def test_round_one_of_a_family_steps_by_the_ratio_and_the_card_shows_the_probed_sizes(env):
    got = await VS.propose_family(SID, ratio=1.3, commands=PLAN, name="Block", cells=8_000)
    assert len(env.built) == 2 and [size_of(c) for c in env.built] == [pytest.approx(4 / 1.3), pytest.approx(5.2)]
    assert "Count test: two test meshes" in got["count_test"] and "grows as size^-2.67" in got["count_test"]
    pay = (await VS._family_of(SID, got["study"]))["payload"]
    assert pay["count_fit"]["points"] and pay["base_cells"] == round(part_cells(4.0))
    rows = dict(got["card"]["rows"])
    coarse = next(m for m in pay["plan"] if m["role"] == "coarse")
    assert rows["Coarse"].startswith(f"{4.0 * coarse['scale']:.3g} mm") and coarse["scale"] > 1.3
    await VS.start_family(SID, got["study"])
    assert steps(_round_one(env, got["study"])) == [pytest.approx(1.3, abs=0.005)] * 2


async def test_a_count_test_that_fails_keeps_the_ratio_plan_and_says_so(env):
    def broken(session_id, scaled, *, ratio, guess, engine, at=None, levels=3):
        raise FP.ProbeFailed("the first test mesh did not build")
    VS.use_count_probe(broken)
    got = await VS.propose_family(SID, ratio=1.3, commands=PLAN, name="Block", cells=8_000)
    assert any("count test did not work (the first test mesh did not build)" in w for w in got["warnings"])
    assert "count_test" not in got
    pay = (await VS._family_of(SID, got["study"]))["payload"]
    assert [m["scale"] for m in pay["plan"]] == [pytest.approx(1.3), 1.0, pytest.approx(1 / 1.3)]
    assert pay["count_fit"] is None


async def test_no_count_test_for_a_shell_family(env):
    await VS.propose_family(SID, ratio=1.3, commands=PLAN, name="Plate", cells=8_000, shell=True)
    assert env.built == []


def test_a_fix_round_resizes_a_level_by_the_parts_own_growth():
    fit = FP.fit([(k, part_cells(4.0 * k)) for k in (1 / 1.3, 1.3)])
    d = VS._growth({"count_fit": fit}, 1.0, 3)
    assert d == pytest.approx(FP.exponent(fit, 1.0)) and 2.0 < d < 3.0
    assert VS._growth({}, 1.0, 3) == 3.0 and VS._growth({"count_fit": fit}, 1.0, 2) == 2.0
    # a level 10 % over its count: resized by the fit it lands on the count, by size^-3 it stays over
    want = part_cells(4.0)
    over_k = FP.scale_for(fit, want * 1.10)
    by_fit = over_k * (1.10) ** (1 / FP.exponent(fit, over_k))
    by_cube = over_k * (1.10) ** (1 / 3)
    assert abs(part_cells(4.0 * by_fit) / want - 1) < abs(part_cells(4.0 * by_cube) / want - 1)
    assert math.isclose(part_cells(4.0 * by_fit), want, rel_tol=0.01)


# ------------------------------------------------------------------------------------------------- the fix round
def law(commands: list[dict]) -> float:
    """The part with its fix: a local size on F12 adds a band of small elements that grows as that size shrinks."""
    local = [float(c["size_mm"]) for c in commands if c.get("op") == "size" and c.get("where") == ["F12"]]
    return part_cells(size_of(commands)) + (3_000.0 / local[-1] ** 2 if local else 0.0)


def _deliver(env, study, build, extra=(), *, under=0):
    brief = SS.worker_brief(study, build)["brief"]
    done = [*brief["commands"], *extra]
    SW.keep_commands({"id": study}, build, brief["commands"], done)
    env.build(build, facts={**S.CAR_FACTS, "cells": int(law(done)), "under_floor": under, "worst_shape": 0.2},
              files=S.CAR_FILES)


async def test_the_rebuild_with_the_shared_fix_is_sized_by_a_count_test_with_that_fix(env, monkeypatch):
    """19 Dec lab shaft: the same-fix rebuild resized from round-1 counts (each level fixed its own way) stepped
    1.34 / 1.23. The count test with the shared fix sizes the rebuilt levels so they step by the ratio."""
    def probe(session_id, scaled, *, ratio, guess, engine, at=None, levels=3):
        def build(commands):
            env.built.append(commands)
            return int(round(law(commands)))
        return FP.run(build, scaled, ratio, guess, at)
    VS.use_count_probe(probe)
    got = await VS.propose_family(SID, ratio=1.3, commands=PLAN, name="Shaft", cells=8_000)
    b = (await VS.start_family(SID, got["study"]))["builds"]
    # only the medium's worker fixed its bad spot, with a local size: its count rose, the others' did not
    _deliver(env, got["study"], b["coarse"], under=2)
    _deliver(env, got["study"], b["medium"], [{"op": "size", "where": ["F12"], "size_mm": 1.0}])
    _deliver(env, got["study"], b["fine"], under=3)
    env.built.clear()
    ks = sorted(m["scale"] for m in (await VS._family_of(SID, got["study"]))["payload"]["plan"])
    test_notes: list[str] = []
    briefs, roles = await VS.family_fix_briefs(SID, got["study"], ["coarse", "medium", "fine"], notes=test_notes)
    assert len(env.built) == 2 and all(any(c.get("where") == ["F12"] for c in x) for x in env.built)
    # the coarser test mesh is at the coarsest level's scale, the finer one at or past the finest level's (as near as a
    # test may cost), so the levels are read between them
    k1, k2 = (size_of(c) / 4.0 for c in env.built)
    assert k2 == pytest.approx(ks[-1]) and ks[0] - 1e-6 <= k1 < ks[-1]
    assert law(env.built[0]) <= FP.PROBE_CELLS * 1.05
    assert "with the shared fix, so the rebuilt levels are sized" in test_notes[0]
    real = [law(x["commands"]) for x in briefs]
    assert steps(real) == [pytest.approx(1.3, abs=0.005)] * 2
    # resized from the round-1 counts alone, the same rebuild misses the ratio
    VS.use_count_probe(None)
    pay = (await VS._family_of(SID, got["study"]))["payload"]
    pay["count_fit"] = None
    p = await VS._family_of(SID, got["study"])
    await VS.store().update_proposal(p["id"], payload=pay, updated_at=VS._now())
    plain, _ = await VS.family_fix_briefs(SID, got["study"], ["coarse", "medium", "fine"])
    assert any(abs(s - 1.3) > 0.02 for s in steps([law(x["commands"]) for x in plain]))


async def test_a_failed_count_test_in_a_fix_round_resizes_from_the_real_counts_and_says_so(env):
    got = await VS.propose_family(SID, ratio=1.3, commands=PLAN, name="Block", cells=8_000)
    b = (await VS.start_family(SID, got["study"]))["builds"]
    for role in VS.ROLES:
        _deliver(env, got["study"], b[role], under=1)

    def broken(session_id, scaled, *, ratio, guess, engine, at=None, levels=3):
        raise FP.ProbeFailed("the second test mesh did not build")
    VS.use_count_probe(broken)
    test_notes: list[str] = []
    briefs, _ = await VS.family_fix_briefs(SID, got["study"], ["coarse", "medium", "fine"], notes=test_notes)
    assert len(briefs) == 3 and "did not work (the second test mesh did not build)" in test_notes[0]
    assert "resized from their real counts" in test_notes[0]


# ------------------------------------------------------------------------------------- a level keeps to its count
def _level_keeper(planned):
    from types import SimpleNamespace

    from meshpipeline.engineer.session import EngineerSession as E
    lines = [{"id": "A3", "says": "grading", "kind": "needed", "measure": {"what": "growth", "stat": "max"}},
             {"id": "V", "says": "volume within 2 %", "kind": "needed", "measure": {"what": "volume_error"}}]
    first = {"numbers": {"elements": 1_498, "quality": {"under_limit": 0}}, "health": {"inverted": 0.0}}
    band = {"family_cells": planned, "family_band": VS.level_band(1.3)} if planned else {}
    k = SimpleNamespace(role="worker", brief={"mode": "fix", **band},
                        s={"builds": {"b1": first}}, t={"best": "b1", "lines": lines,
                                                         "best_scores": {"A3": 0.0, "V": 0.4}})
    k._nearer_plan = lambda scores, measured: False
    k._worker_fix_gains = lambda rec, scores: E._worker_fix_gains(k, rec, scores)
    k._off_family_step = lambda rec: E._off_family_step(k, rec)
    return k, lambda rec, scores: E._keep_or_undo(k, "b2", rec, scores, {})


@pytest.mark.parametrize(("planned", "cells", "kept"), [
    (1_441, 3_680, False),      # the lab shaft's coarse level: a chamfer size, 2.5 times its planned count
    (1_441, 1_500, True),       # a fix inside the band is kept as before
    (1_441, 1_560, False),      # 8 % over: past the band (5.8 % at 1.3), and further off than the first try (4 %)
    (1_441, 1_524, True),       # 5.8 % over: inside the band the ratio's tolerance gives
    (1_441, 1_585, False),      # +10 %: alone it moves its step 0.042, but its neighbour may move 0.042 the other way
    (1_300, 1_480, True),       # the first try is 15 % off already: a try nearer the plan is kept
    (1_300, 1_580, False),      # ... and one further off is not
    (None, 3_680, True),        # not a family level: the band is not there
])
def test_a_family_levels_try_far_off_its_planned_count_is_not_kept(planned, cells, kept):
    k, keep = _level_keeper(planned)
    rec = {"numbers": {"elements": cells, "quality": {"under_limit": 0}}, "health": {"inverted": 0.0}}
    assert keep(rec, {"A3": 0.0, "V": 0.0}) is kept
    if not kept:
        assert f"off this family level's planned {planned:,}" in rec["not_kept"]["worse_on"][0]


async def test_each_family_levels_brief_carries_its_planned_count_and_the_band(env):
    got = await VS.propose_family(SID, ratio=1.3, commands=PLAN, name="Shaft", cells=8_000)
    await VS.start_family(SID, got["study"])
    pay = (await VS._family_of(SID, got["study"]))["payload"]
    planned = {m["role"]: m["cells"] for m in pay["plan"]}
    for w in env.study_store.rounds(got["study"])[0]["workers"]:
        role = w["brief"]["note"].split(":")[0].split(", ")[1]
        assert w["brief"]["family_cells"] == planned[role]
        assert w["brief"]["family_band"] == pytest.approx(VS.level_band(1.3), abs=1e-4)
        assert "keep it within 5.8%" in w["brief"]["note"]


def test_a_fix_rounds_test_mesh_that_fails_at_the_levels_scales_is_tried_at_the_default():
    seen = []

    def build(commands):
        seen.append(commands[0])
        if commands[0] > 1.5:                 # the merge crashes the mesher at the coarse level's size
            raise FP.ProbeFailed("a test mesh did not build: gmsh crashed")
        return int(part_cells(4.0 * commands[0]))
    pts = FP.run(build, lambda k: [k], 1.3, 8_000, at=(0.75, 1.66))
    assert seen[:2] == [0.75, 1.66] and [k for k, _n in pts] == [pytest.approx(1 / 1.3), pytest.approx(1.3)]


def test_the_probe_reads_the_part_as_a_worker_does_from_the_real_session_info(monkeypatch, tmp_path):
    """The session info is (upload, purpose, named faces, flow): the probe read two of four and raised on every real
    part, so every count test fell back to the plain plan (the lab stood in a two-value session info)."""
    from types import SimpleNamespace

    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.application import engineer_part as EP
    from meshpipeline.application import study_workers as SW
    from meshpipeline.engineer import record as REC
    seen = {}
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path))
    monkeypatch.setattr(SW, "_session_info", lambda sid: ({"key": "part.step"}, "fea", [], {"inlet": "F1"}))
    monkeypatch.setattr(REC, "restore", lambda sid, here: None)
    monkeypatch.setattr(SW, "as_worker_record", lambda here, brief, purpose: None)

    def talk(here, sid, source, purpose, **kw):
        seen.update(source=source, purpose=purpose, **kw)
        return SimpleNamespace(route=SimpleNamespace(), name="gmsh")
    monkeypatch.setattr(EP, "talk_part", talk)
    build, done = FP.part_builder("s1", "gmsh")
    done()
    assert seen == {"source": {"key": "part.step"}, "purpose": "fea", "flow": {"inlet": "F1"}}
