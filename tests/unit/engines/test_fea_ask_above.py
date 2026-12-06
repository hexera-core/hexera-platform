# Responsibility: Pin RUN-18 on the FEA route (engines/fea_driver.ask_above): the part decides up to the size built without asking; past it the next-best plan under it is made and said; when even the coarsest valid plan is past it the run asks before meshing (never a silent huge run); a count or sizes the user typed, or the full-accuracy mesh picked on the stage, win over it.
# Boundaries: a small part built in the test (tests/fea_fixtures.py), the size built without asking set small by monkeypatch so the suite stays quick; the drive test never starts a mesher.
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("OCP.BRepPrimAPI")
gmsh = pytest.importorskip("gmsh")

from tests import fea_fixtures as fx  # noqa: E402

from meshpipeline.contracts import failure_cause as FC  # noqa: E402
from meshpipeline.engines import fea_driver as FD  # noqa: E402
from meshpipeline.engines import fea_plan_options as PO  # noqa: E402


def _stage(shape, ws: Path) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    src = fx.write_step(shape, ws / "upload.step")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCScaling", 0.001)
        gmsh.model.occ.importShapes(str(src))
        gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
    finally:
        gmsh.finalize()
    return ws


@pytest.fixture(scope="module")
def plate(tmp_path_factory):
    ws = _stage(fx.plate_with_hole(), tmp_path_factory.mktemp("ask_plate"))
    record, surface, diag = FD.measure_staged(ws)
    return ws, record, surface, diag


def test_the_size_built_without_asking_is_the_one_every_route_shares():
    from meshpipeline.engines.cell_need import build_without_asking
    assert FD.ask_above() == build_without_asking() == 20_000_000


def test_a_plan_under_it_is_unchanged(plate, monkeypatch):
    _ws, record, surface, diag = plate
    rules = FD.choose_plan(record, surface, diag, guard=False)
    monkeypatch.setattr(FD, "ask_above", lambda: 10 * int(rules["estimate"]["elements"]))
    plan = FD.choose_plan(record, surface, diag)
    assert not plan.get("held") and not plan.get("ask") and not plan.get("coarsened")
    assert plan["estimate"]["elements"] == rules["estimate"]["elements"]


def test_past_it_the_next_best_plan_under_it_is_made_and_said(plate, monkeypatch):
    _ws, record, surface, diag = plate
    rules = FD.choose_plan(record, surface, diag, guard=False)
    n = int(rules["estimate"]["elements"])
    monkeypatch.setattr(FD, "ask_above", lambda: n // 3)
    plan = FD.choose_plan(record, surface, diag)
    assert plan["held"]["limit"] == n // 3 and plan["held"]["needed"] >= n * 0.9
    assert plan["estimate"]["elements"] <= n // 3
    assert plan["coarsened"] and not plan.get("ask")
    assert plan["held"]["words"] in plan["words"] and "built without asking" in plan["held"]["words"]
    assert "type an element count" in plan["held"]["words"]


def test_past_it_even_at_the_coarsest_valid_sizes_the_run_is_asked(plate, monkeypatch):
    _ws, record, surface, diag = plate
    monkeypatch.setattr(FD, "ask_above", lambda: 20)
    plan = FD.choose_plan(record, surface, diag)
    assert plan["ask"]["limit"] == 20 and plan["ask"]["elements"] > 20
    assert "nothing was meshed" in plan["ask"]["words"] and plan["ask"]["words"] in plan["words"]


def test_the_full_mesh_picked_on_the_stage_is_not_held(plate, monkeypatch):
    _ws, record, surface, diag = plate
    monkeypatch.setattr(FD, "ask_above", lambda: 20)
    plan = FD.choose_plan(record, surface, diag, guard=False)
    assert not plan.get("held") and not plan.get("ask")
    assert plan["limit"]["elements"] == FD.memory_elements(FD._ceiling_gib())


def test_a_count_the_user_typed_wins_over_it(plate, monkeypatch):
    _ws, record, surface, diag = plate
    rules = FD.choose_plan(record, surface, diag, guard=False)
    n = int(rules["estimate"]["elements"])
    monkeypatch.setattr(FD, "ask_above", lambda: n // 4)
    target = {"elements": n, "mode": "about", "source": "notes", "quote": f"about {n} elements"}
    plan = FD.choose_plan(record, surface, diag, target=target)
    assert not plan.get("held") and not plan.get("ask")
    assert plan["estimate"]["elements"] > n // 4


def test_size_choice_holds_an_unpicked_plan_and_not_a_picked_full_one(plate, monkeypatch):
    _ws, record, surface, diag = plate
    seen: list = []
    real = FD.choose_plan

    def spy(*a, **kw):
        seen.append(kw.get("guard", True))
        return real(*a, **kw)

    monkeypatch.setattr(FD, "choose_plan", spy)
    monkeypatch.setattr(FD, "ask_above", lambda: 10**12)
    FD.size_choice({"fea_plan_choice": "full"}, record, surface, diag, levers=[], ceiling_s=None, ai=None, kept=None,
                   key="")
    assert seen == [False]
    seen.clear()
    FD.size_choice({}, record, surface, diag, levers=[], ceiling_s=None, ai=None, kept=None, key="")
    assert seen and seen[0] is True


def test_a_kept_stage_plan_past_it_is_planned_again_under_it(plate, monkeypatch):
    _ws, record, surface, diag = plate
    full = FD.choose_plan(record, surface, diag, guard=False)
    n = int(full["estimate"]["elements"])
    monkeypatch.setattr(FD, "ask_above", lambda: n // 3)
    monkeypatch.setattr(PO, "kept_plan", lambda kept, key, which: full if which == PO.FULL else None)
    plan, _said = FD.size_choice({}, record, surface, diag, levers=[], ceiling_s=None, ai=None, kept={"x": 1}, key="k")
    assert plan["estimate"]["elements"] <= n // 3 and plan.get("held")


class _Run:
    async def fence(self, _why):
        return None

    def note_authoring(self):
        pass

    def note_native_run(self, produced_usable_mesh):
        pass

    def outcome(self, produced_deliverable, failure_marker="", exhausted=False):
        return SimpleNamespace(produced_deliverable=produced_deliverable, terminal_value=failure_marker)


def test_the_run_asks_before_meshing_and_never_starts_the_mesher(tmp_path, monkeypatch):
    from meshpipeline.engines import runtime
    from meshpipeline.engines.preflight import read_refusal

    ws = _stage(fx.plate_with_hole(), tmp_path / "asked")
    monkeypatch.setattr(FD, "ask_above", lambda: 20)

    def no_mesher(_n):
        raise AssertionError("the mesher was started")

    monkeypatch.setattr(runtime, "get_engine", no_mesher)
    ok, marker, _o = asyncio.run(FD.drive(ws, {}, job_id="t-ask", publish=None, run=_Run()))
    assert not ok and marker == FD.BUILD_FAILED
    ref = read_refusal(ws)
    assert ref is not None and ref.cause == FC.FailureCause.NOT_BUILT.value
    what, nxt = FC.describe(ref.cause, ref.facts)
    assert "nothing was meshed" in what and "type an element count" in what
    assert "stop the same way" in nxt


def test_typed_sizes_past_it_are_said_before_the_run():
    big = FD.ask_above() + 1
    assert "press Proceed to build it" in PO.over_ask_words(big)
    assert PO.over_ask_words(FD.ask_above()) == ""
