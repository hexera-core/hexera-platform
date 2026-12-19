"""THE SETTINGS CONFORMANCE GATE, fast half (tests/settings_conformance.py is the table).

The rule: what the user asks for - typed in the notes or saved as the team's meshing setting - is applied; when it
cannot be, the next best is built and the user is told plainly; when nothing is asked, nothing changes.

Every row of the table goes through the product's own reader checks (the model's reading stood in, as the reader's
prompt asks for it), the saved-setting merge, the plan-step lines, and - for the flow route - the body-fitted hex
core's plan on a box. The slow half (real meshes on public parts, measured independently) is the lab runner; see
the table's docstring. A known miss is an xfail(strict=True): it fails the gate the day it is fixed until the mark
is lifted, so the gate only ever ratchets.
"""
from __future__ import annotations

import asyncio
import json
import re
import struct
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from tests import settings_conformance as T

from meshpipeline.contracts import flow_conditions as FC
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import meshing_standard as MS

RECORDED = [c for c in T.ALL if c.records]
SAVED = [c for c in RECORDED if c.saved]
UNSUPPORTED = [c for c in T.ALL if not c.supported]


def _notes(words: str) -> str:
    return f"[n1] (typed in the notes box)\n<<<\n{words}\n>>>"


def _close(got, want) -> bool:
    if isinstance(want, float) and isinstance(got, (int, float)):
        return abs(float(got) - want) <= 1e-6 * max(1.0, abs(want))
    return got == want


# #
# RECORDED: the ask lands in the requirement set, typed and saved
# #

@pytest.mark.parametrize("case", RECORDED, ids=lambda c: c.id)
def test_typed_ask_is_recorded(case):
    req, _dropped, _na = MR.check(case.arguments(), _notes(case.words), T.READER_ROUTE[case.route])
    for path, want in case.records:
        assert _close(T.get(req, path), want), f"{case.id}: {path} = {T.get(req, path)!r}, want {want!r}"


@pytest.mark.parametrize("case", SAVED, ids=lambda c: c.id)
def test_saved_ask_is_recorded(case):
    route = T.READER_ROUTE[case.route]
    s = MS.checked(case.arguments(), case.words, route=route, key="k", source="model")
    merged = MS.merge(s, MR.section("none"), route=route)
    req = MR.requirements_of(merged) or {}
    for path, want in case.records:
        assert _close(T.get(req, path), want), f"{case.id} saved: {path} = {T.get(req, path)!r}, want {want!r}"
    assert MR.words(merged), f"{case.id} saved: nothing said at the plan step"


@pytest.mark.parametrize("case", UNSUPPORTED, ids=lambda c: c.id)
def test_unsupported_ask_is_said_plainly(case):
    """No setting of ours for it yet: one plain "Not applied" line quoting the user - never silence."""
    req, dropped, na = MR.check(case.arguments(), _notes(case.words), T.READER_ROUTE[case.route])
    lines = MR.live_words(MR.section("used", requirements=req, dropped=dropped, not_applied=na))
    quote = case.words[:20]
    assert any(ln.startswith("Not applied") and quote in ln for ln in lines), lines


def test_nothing_asked_nothing_said():
    assert MR.words(MR.section("none")) == []
    assert MR.live_words(MR.section("none")) == []


# #
# THE FLOW ROUTE: the hex core's plan on a box, with each ask read as a run reads it
# #

def _box_stl(path: Path, lx=1.0, ly=0.3, lz=0.25) -> None:
    v = np.array([[x, y, z] for x in (0, lx) for y in (0, ly) for z in (0, lz)], float)
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = np.array([[v[a], v[b], v[c]] for q in quads for a, b, c in ((q[0], q[1], q[2]), (q[0], q[2], q[3]))])
    with open(path, "wb") as fh:
        fh.write(b"box".ljust(80, b" "))
        fh.write(struct.pack("<I", len(tris)))
        for t in tris:
            n = np.cross(t[1] - t[0], t[2] - t[0])
            n = n / (np.linalg.norm(n) or 1.0)
            fh.write(struct.pack("<12fH", *n, *t.reshape(-1), 0))


@pytest.fixture
def stand_in(monkeypatch):
    """The reader answered with the table's reading for the words it is shown; every other model call refused."""
    from meshpipeline.contracts import decision_cache, execution_guard
    from meshpipeline.contracts import model_inference as mi
    by_words = sorted(((c.words, c.args) for c in (*T.ALL, *T.STANDARDS)), key=lambda x: -len(x[0]))

    async def fake(messages, tools=None, tool_choice="auto", job_id="", user_id="", **_kw):
        name = next(((t.get("function") or {}).get("name") for t in tools or []), "")
        if name != "mesh_requirements":
            raise RuntimeError("no model in this test")
        # the user's message only: the reader's own prompt quotes example asks
        text = " ".join(str(m.get("content")) for m in messages or []
                        if isinstance(m, dict) and m.get("role") != "system")
        hit = next((a for w, a in by_words if w in text), None)
        got = hit if hit is not None else T.reading()
        return SimpleNamespace(tool_calls=[SimpleNamespace(name=name, arguments=json.dumps(got))],
                               failure_marker="", content="")

    async def owner(_where):
        return None
    monkeypatch.setattr(mi, "call_builder_model", fake)
    monkeypatch.setattr(decision_cache, "recorded_answer", lambda *a, **k: None)
    monkeypatch.setattr(execution_guard, "assert_still_owner", owner)


def _bodyfit(tmp_path: Path, case: T.Case | None, mode: str = "typed") -> tuple[dict, dict, str]:
    """(the plan, its rows by status, the lines said) for one ask on a 1 m box."""
    from meshpipeline.contracts.user_notes import SOURCE_CONSOLE, make
    from meshpipeline.engines import cfd_requirements as CR
    from meshpipeline.engines.bodyfit import driver as BD
    _box_stl(tmp_path / "input.stl")
    state: dict = {"purpose": "external_aero", "flow_topology": "external"}
    if case is not None and mode == "typed":
        state["user_notes"] = [{"id": "n1", **make(case.words, source=SOURCE_CONSOLE)}]
    elif case is not None:
        state["meshing_standard"] = MS.snapshot(case.words, None)
    asyncio.run(CR.read_for_attempt(tmp_path, state, job_id="conform", engine="bodyfit"))
    plan = BD.plan_case(tmp_path, state) or {}
    rows_f = tmp_path / CR.PLAN_FILE
    rows = (json.loads(rows_f.read_text()).get("rows") or {}) if rows_f.exists() else {}
    rem = tmp_path / "user_notes_remarks.json"
    said = " ".join(str(r.get("text") or "") for r in (json.loads(rem.read_text()) if rem.exists() else []))
    return plan, rows, said


#: what the hex core's plan must carry for each flow ask it has a lever for (the lab's planned stage)
_FLOW_PLAN = {
    "cfd.surface": ("wall_m", 0.002), "cfd.base": ("wall_m", 0.02), "cfd.min": ("min_m", 0.001),
    "cfd.layers": ("layers", 8), "cfd.nolayers": ("layers", 0), "cfd.first": ("first_m", 0.0001),
    "cfd.lgrowth": ("layer_growth", 1.2), "cfd.first_layers": ("first_m", 0.00005),
}


@pytest.mark.parametrize("cid", sorted(_FLOW_PLAN))
def test_hex_core_plans_the_flow_ask(stand_in, tmp_path, cid):
    plan, rows, _said = _bodyfit(tmp_path, T.BY_ID[cid])
    key, want = _FLOW_PLAN[cid]
    assert _close(plan.get(key), float(want) if isinstance(want, float) else want), (key, plan.get(key), rows)


def test_hex_core_a_typed_layer_count_reaches_the_wrapped_run_as_typed(stand_in, tmp_path):
    # WALL-tmp35: the wrapped run lowers layers only by count or the plan machine's memory - never a typed count
    from meshpipeline.engines.bodyfit import plan as P
    for cid, typed in (("cfd.layers", True), ("cfd.first", False), (None, False)):
        ws = tmp_path / str(cid)
        ws.mkdir()
        plan, _rows, _said = _bodyfit(ws, T.BY_ID[cid] if cid else None)
        assert plan["layers_typed"] is typed and P.read_spec(ws).get("layers_typed") is typed, cid


def test_far_field_cap_holds(stand_in, tmp_path):
    plan, _rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.farfield"])
    assert plan["far_m"] <= 0.1 * 1.0001


def test_hex_core_y_plus_built_is_told_applied(stand_in, tmp_path):
    plan, rows, said = _bodyfit(tmp_path, T.BY_ID["cfd.yplus"])
    assert plan.get("first_m") and "not possible as asked" not in said, said
    assert plan["layer_treatment"] == "functions" and [r["status"] for r in rows.values()] == ["applied"], rows


def test_hex_core_total_layer_thickness(stand_in, tmp_path):
    plan, _rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.ltotal"])
    g, n, f = float(plan["layer_growth"]), int(plan["layers"]), float(plan["first_m"])
    total = f * (g ** n - 1) / (g - 1) if g > 1 else f * n
    assert abs(total - 0.001) <= 0.05 * 0.001, total
    assert [r["status"] for r in _rows.values()] == ["applied"], _rows


def test_hex_core_volume_growth(stand_in, tmp_path):
    plan, rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.growth"])
    assert _close(plan.get("growth_rate"), 0.2), plan.get("growth_rate")
    assert [r["status"] for r in rows.values()] == ["applied"], rows


def test_hex_core_wake_size(stand_in, tmp_path):
    plan, rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.wake"])
    assert _close(plan.get("wake_m"), 0.005), plan.get("wake_m")
    assert [r["status"] for r in rows.values()] == ["applied"], rows


# #
# NOTHING ASKED: our defaults, and a saved standard written for another kind of mesh changes nothing
# #

def test_flow_nothing_asked_changes_nothing(stand_in, tmp_path):
    plan, rows, said = _bodyfit(tmp_path, None)
    assert rows == {} and said == ""
    assert plan["layers"] == 5 and plan["layer_treatment"] == "ours"


@pytest.mark.parametrize("sid", ["std.shell", "std.solid"])
def test_flow_ignores_a_standard_for_another_mesh(stand_in, tmp_path, sid):
    base, _r, _s = _bodyfit(tmp_path / "a", None) if (tmp_path / "a").mkdir() is None else ({}, {}, "")
    plan, rows, said = _bodyfit(tmp_path / "b", T.BY_ID[sid], mode="saved") \
        if (tmp_path / "b").mkdir() is None else ({}, {}, "")
    for k in ("wall_m", "layers", "first_m", "far_m", "growth_rate"):
        assert plan.get(k) == base.get(k), k
    assert "was not applied to this flow mesh" in said, said


def _fea_read(sid: str, mesh_as: str) -> dict:
    state = {"purpose": "fea", "meshing_standard": MS.snapshot(T.BY_ID[sid].words, None)}
    if mesh_as != "solid":
        state["fea_mesh_as"] = mesh_as
    return asyncio.run(MS.decide(state, route="fea", job_id="conform"))


@pytest.mark.parametrize("sid,mesh_as,applied", [
    ("std.shell", "solid", False), ("std.solid", "shell", False),
    ("std.shell", "shell", True), ("std.solid", "solid", True),
    ("std.any", "solid", True), ("std.any", "shell", True),
    ("std.shell", "mixed", True), ("std.solid", "mixed", True),
])
def test_fea_standard_only_for_its_kind_of_mesh(stand_in, sid, mesh_as, applied):
    """A shell team standard never sizes a solid run, nor a solid one a shell run; a mixed run takes both."""
    sec = _fea_read(sid, mesh_as)
    sizes = (MR.requirements_of(sec) or {}).get("sizes") or []
    said = " ".join([str(sec.get("standard_not_applied") or ""), *MR.words(sec)])
    assert bool(sizes) == applied, (sid, mesh_as, sizes, said)
    if not applied:
        assert f"not applied to this {mesh_as} mesh" in said, said


# #
# THE PLAN STEP: an ask this kind of mesh never takes is said so before meshing, with the result's own reason
# #

def _plan_lines(cid: str, mesh_as: str, mode: str = "typed") -> list[str]:
    from meshpipeline.engines import fea_driver as FD
    case = T.BY_ID[cid]
    if mode == "typed":
        req, dropped, na = MR.check(case.arguments(), _notes(case.words), T.READER_ROUTE[case.route])
        read = MR.section("used", requirements=req, dropped=dropped, not_applied=na)
    else:
        s = MS.checked(case.arguments(), case.words, route="fea", key="k", source="model")
        read = MS.merge(s, MR.section("none"), route="fea", here=mesh_as)
    state = {"fea_mesh_as": mesh_as} if mesh_as != "solid" else {}
    return MR.live_words(FD.requirements_section(read, state))


@pytest.mark.parametrize("mode", ["typed", "saved"])
@pytest.mark.parametrize("cid,mesh_as,why", [
    ("solid.skew", "solid", "not a measure of tetrahedra"),
    ("shell.thickness", "shell", "measured from your CAD"),
])
def test_never_built_here_is_said_before_meshing(cid, mesh_as, why, mode):
    lines = _plan_lines(cid, mesh_as, mode)
    hit = [ln for ln in lines if ln.startswith(MR.NOT_HERE_LEAD)]
    assert hit and why in hit[0], lines
    assert not any(ln.startswith("From your") and T.BY_ID[cid].words[:12] in ln for ln in lines), lines


@pytest.mark.parametrize("cid,mesh_as", [("solid.global", "solid"), ("solid.quadratic", "solid"),
                                         ("shell.global", "shell"), ("shell.quads", "shell")])
def test_built_here_is_said_as_applied(cid, mesh_as):
    lines = _plan_lines(cid, mesh_as)
    assert lines and all(ln.startswith("From your notes: ") for ln in lines), lines


def _asked(cid: str, mode: str, mesh_as: str = "solid") -> dict | None:
    """The requirement set a run applies for one row, typed in the notes or saved as the team's setting."""
    case = T.BY_ID[cid]
    if mode == "typed":
        req, _d, _n = MR.check(case.arguments(), _notes(case.words), T.READER_ROUTE.get(case.route, "fea"))
        return MR.requirements_of(MR.section("used", requirements=req))
    s = MS.checked(case.arguments(), case.words, route="fea", key="k", source="model")
    return MR.requirements_of(MS.merge(s, MR.section("none"), route="fea", here=mesh_as))


@pytest.mark.parametrize("mode", ["typed", "saved"])
@pytest.mark.parametrize("cid", ["solid.linear", "solid.combo"])
def test_linear_tets_are_built_and_said_as_applied(cid, mode):
    """FEAW-new1: linear typed or saved on a solid sets the plan's order to 1, and is said as applied."""
    from meshpipeline.engines import fea_plan as P
    if mode == "saved" and not T.BY_ID[cid].saved:
        pytest.skip("a typed-only row")
    plan = P.with_order({"element": {"family": "tetrahedra", "order": 2, "solid_only": True}}, _asked(cid, mode))
    assert plan["element"]["order"] == 1, plan
    lines = _plan_lines(cid, "solid", mode)
    assert lines and not any(ln.startswith(MR.NOT_HERE_LEAD) for ln in lines), lines


@pytest.mark.parametrize("mode", ["typed", "saved"])
def test_the_run_restates_its_plan_with_the_order_asked(mode):
    """The driver's one seam every pass goes through (fea_driver._restate) sets the order from the run's reading."""
    from meshpipeline.engines import fea_driver as FD
    case = T.BY_ID["solid.linear"]
    if mode == "typed":
        req, dropped, na = MR.check(case.arguments(), _notes(case.words), "fea")
        read = MR.section("used", requirements=req, dropped=dropped, not_applied=na)
    else:
        s = MS.checked(case.arguments(), case.words, route="fea", key="k", source="model")
        read = MS.merge(s, MR.section("none"), route="fea", here="solid")

    def plan(**extra) -> dict:
        return {"zones": [], "estimate": {"elements": 1000}, "base_size_m": 0.01, "limit": {"elements": 10 ** 7},
                "growth": 1.3,
                "element": {"family": "tetrahedra", "order": 2, "solid_only": True}, **extra}
    got = FD._restate({}, plan(requirements=read))
    assert got["element"]["order"] == 1 and any(w.startswith("4-node tetrahedra (linear)") for w in got["words"])
    assert FD._restate({}, plan())["element"]["order"] == 2


@pytest.mark.parametrize("cid", ["solid.quadratic", "solid.global", "std.solid"])
def test_no_linear_ask_keeps_the_plan_quadratic(cid):
    from meshpipeline.engines import fea_plan as P
    plan = {"element": {"family": "tetrahedra", "order": 2, "solid_only": True}}
    before = json.dumps(plan, sort_keys=True)
    for mode in ("typed", "saved"):
        assert json.dumps(P.with_order(plan, _asked(cid, mode)), sort_keys=True) == before
    assert P.with_order(plan, None) is plan


def test_linear_row_on_the_delivered_mesh():
    """FEAW-new1: met only when every delivered element has 4 nodes; named, and warned once."""
    from meshpipeline.engines import fea_requirements as FR
    from meshpipeline.engines.gmsh.abaqus_deck import SolidMesh
    req = _asked("solid.linear", "typed")
    xyz = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float) * 1e-3
    mesh = SolidMesh(np.arange(1, 5), xyz, np.array([[1, 2, 3, 4]]), np.ones(1))
    row = FR.report(mesh, req, order=1)["rows"][0]
    assert row["met"] is True and "4-node tets (C3D4, CTETRA, SOLID285)" in row["delivered"]
    assert row["delivered"].endswith(FR.LINEAR_WARNING)
    assert MR.line(row).startswith("Linear elements: met - 4-node tets (C3D4"), MR.line(row)


def test_design_row_says_whose_once(tmp_path):
    from meshpipeline.contracts import mesh_design as md
    from meshpipeline.contracts.user_notes import record_remark
    record_remark(tmp_path, "From your settings: Element size 6 mm.", by="t1")
    record_remark(tmp_path, "Mesh made finer near the holes.", by="t2")
    got = list(md._notes_rows(tmp_path))
    text = " | ".join(str(r) for r in got)
    assert "From your notes: From your" not in text, text
    assert "From your notes: Mesh made finer" in text, text


# #
# A SIZE FOR THE WHOLE MESH: met within 10% either way (FEAREQ-new2); quoted as asked; the limit named only near it
# #

@pytest.mark.parametrize("typical,met", [(4.0, True), (3.6, True), (4.4, True), (3.5, False), (4.5, False),
                                         (2.7, False), (2.19, False), (6.0, False)])
def test_global_size_met_band(typical, met):
    assert MR.global_met(4.0, typical) is met


def test_far_finer_than_asked_is_told_finer():
    got = MR.finer_global({"strictness": "flexible"}, 4.0, 2.19, 100.0)
    assert got and got.get("finer_than_asked") and "2.19 mm" in got["delivered"], got


def test_whole_size_is_quoted_as_asked():
    from meshpipeline.engines import fea_requirements as FR
    req = {"sizes": {"global_mm": 4.0}, "rows": []}
    got = FR.whole_sizes({}, req, ["Part_1"], base_m=0.01)
    assert got["Part_1"]["asked"] == "4 mm elements", got


@pytest.mark.parametrize("estimate,limit,named", [(21_619, 145_582_663, False), (900_000, 1_000_000, True),
                                                   (400_000, 1_000_000, False), (600_000, 1_000_000, True)])
def test_limit_named_only_near_it(estimate, limit, named):
    from meshpipeline.engines import fea_plan as FP
    assert FP.limit_named(estimate, limit) is named
    assert FP.limit_named(estimate, limit, coarsened=True)


# #
# NOTHING ASKED ON AN INTERNAL FLOW: the rules size the mesh, the same every time; the model explains
# #

def test_internal_first_plan_numbers_are_the_rules():
    from meshpipeline.engines.snappy import planner as PL
    said = {"approach": "a bend", "cells_across_diameter": 32, "surface_level": 3, "feature_level": 4,
            "n_layers": 5, "last_layer_rel": 0.25, "max_cells": 6_000_000, "quality": "strict", "focus": "the bend"}
    got, aside = PL.rules_decide(said, flow_regime="internal", revision=False)
    assert got == {"approach": "a bend", "focus": "the bend"}
    assert set(aside) == set(PL.INTERNAL_RULE_KNOBS)
    assert PL.rules_decide(said, flow_regime="internal", revision=True)[0] == said      # a revision may move them
    assert PL.rules_decide(said, flow_regime="external", revision=False)[0] == said


def test_internal_plan_is_the_same_whatever_the_model_picks(tmp_path, monkeypatch):
    """Three plans of one part, the model answering differently each time: the plan the driver sizes from is one."""
    from meshpipeline.contracts import execution_guard
    from meshpipeline.contracts import model_inference as mi
    from meshpipeline.engines.snappy import planner as PL
    _box_stl(tmp_path / "input.stl", 0.4, 0.05, 0.05)
    picks = iter([(24, 2, 3, 0.3), (32, 3, 5, 0.25), (40, 1, 6, 0.4)])

    async def fake(messages, tools=None, tool_choice="none", job_id="", **_kw):
        ca, lv, nl, rel = next(picks)
        text = json.dumps({"approach": "straight duct", "cells_across_diameter": ca, "surface_level": lv,
                           "feature_level": lv + 1, "n_layers": nl, "last_layer_rel": rel, "quality": "balanced",
                           "max_cells": 3_000_000, "focus": "walls", "risks": "none"})
        return SimpleNamespace(assistant_text=text, failure_marker="", input_tokens=0, output_tokens=0,
                               tool_calls=(), content=text)

    async def owner(_where):
        return None
    monkeypatch.setattr(mi, "call_planner_model", fake)
    monkeypatch.setattr(PL.llm_router, "call_planner_model", fake)
    monkeypatch.setattr(execution_guard, "assert_still_owner", owner)
    monkeypatch.setattr(PL, "_log_plan_event", lambda *a, **k: None)
    # the part's measured facts, as the staged surface gives them (the same three times)
    from meshpipeline.cad import analysis, prepared_surface
    monkeypatch.setattr(prepared_surface, "require_metre_surface", lambda *a, **k: object())
    monkeypatch.setattr(analysis, "analyze_surface", lambda _s: {"diag": 0.41, "extent": [0.4, 0.05, 0.05],
                                                                  "surface_area": 0.085, "min_feature": 0.05})
    monkeypatch.setattr(analysis, "recommend_refinement", lambda *_a, **_k: {"surface_level": 2, "feature_level": 3})
    plans = [asyncio.run(PL.plan_with_accounting(workspace=tmp_path, job_id="conform", request_txt="internal flow",
                                                  flow_regime="internal")).plan for _ in range(3)]
    assert plans[0] and plans[0] == plans[1] == plans[2], plans
    assert not set(PL.INTERNAL_RULE_KNOBS) & set(plans[0])


def test_internal_sizes_said_once_in_plain_words():
    from meshpipeline.engines.snappy import drivers as D
    words = D.internal_sizes_words(bore_D=0.05, cells_across=24, n_layers=3, last_rel=0.3, ruled=True)
    assert words == ("Wall cells 2.08 mm: 24 across the 50 mm bore; 3 boundary layers, the last 0.3 of the wall cell "
                     "thick - our rules for an internal flow.")
    assert D._internal_by_rules(24, 2, 3, 0.3, None, 1) and not D._internal_by_rules(32, 2, 3, 0.3, None, 1)


# ---------------------------------------------------------------- the shell's design as built (SHMESH-new1) ----
def _grid_shell(nx: int = 10, ny: int = 10, h: float = 5.0, tri: bool = False, wall: float = 2.0):
    import numpy as np

    from meshpipeline.engines.shell_mesh import ShellMesh

    xyz = np.array([[i * h, j * h, 0.0] for j in range(ny + 1) for i in range(nx + 1)], dtype=float)
    at = lambda i, j: j * (nx + 1) + i  # noqa: E731
    quads = np.array([[at(i, j), at(i + 1, j), at(i + 1, j + 1), at(i, j + 1)] for j in range(ny) for i in range(nx)])
    trias = np.zeros((0, 3), dtype=np.int64)
    if tri:
        trias = np.concatenate([quads[:, [0, 1, 2]], quads[:, [0, 2, 3]]])
        quads = np.zeros((0, 4), dtype=np.int64)
    n = len(quads) + len(trias)
    return ShellMesh(xyz=xyz, quads=quads, trias=trias, wall=np.full(n, wall), mid=["Mid_1"] * n, part=["Part_1"] * n)


def test_shell_design_says_size_holes_element_and_wall():
    from meshpipeline.engines import shell_delivery as SD

    applied = {"quality": {"structure": {"holes": 3, "washers": 3, "around": {"12": 2, "16": 1}}}}
    rows = {d["decided"]: d for d in SD.design(_grid_shell(), applied, None, tria="")}
    assert rows["element size"]["value"] == 5.0, rows
    assert "Elements about 5 mm on the flat areas" in rows["element size"]["words"]
    assert "at least 4 across every face" in rows["element size"]["words"]
    assert rows["holes"]["words"] == "Rings round all 3 holes: 12 to 16 elements round each."
    assert "4-node quads (S4, CQUAD4" in rows["elements"]["words"]
    assert rows["wall thickness"]["words"].startswith("Wall thickness 2 mm")
    asked = {d["decided"]: d for d in SD.design(_grid_shell(), {}, {"sizes": {"global_mm": 5.0}})}
    assert asked["element size"]["words"].endswith("for the 5 mm you asked."), asked


def test_typed_triangles_are_three_node_in_every_file(tmp_path):
    from meshpipeline.engines import shell_delivery as SD
    from meshpipeline.engines import shell_writers as SW

    assert SD.calculix_s6({"kind": {"shell": "triangles"}}) is False
    assert SD.calculix_s6({"kind": {"shell": "triangles", "order": "quadratic"}}) is True
    assert SD.calculix_s6({"kind": {"order": "linear"}}) is False
    assert SD.calculix_s6(None) is None                                    # nothing typed: SHWRITE-2 as before
    m = _grid_shell(tri=True)
    typed = SW.write_all(tmp_path, m, s6=SD.calculix_s6({"kind": {"shell": "triangles"}}))
    assert typed["calculix"]["triangle"] == "S3"
    assert "TYPE=S3" in (tmp_path / "shell.inp").read_text() and "TYPE=S6" not in (tmp_path / "shell.inp").read_text()
    rows = {d["decided"]: d for d in SD.design(m, {}, {"kind": {"shell": "triangles"}}, tria="S3")}
    assert "3-node triangles (S3, CTRIA3" in rows["elements"]["words"] and "quadratic" in rows["elements"]["words"]
    untyped = SW.write_all(tmp_path, m)
    assert untyped["calculix"]["triangle"] == "S6"
    rows = {d["decided"]: d for d in SD.design(m, {}, None, tria="S6")}
    assert "6-node S6 in the CalculiX file" in rows["elements"]["words"]


# ---------------------------------------------------------------- the result's one line: elements and size (NOTE-new5) ----
def test_result_says_the_element_and_the_size_the_verdict_uses(tmp_path):
    import numpy as np

    from meshpipeline.engines import fea_requirements as FR
    from meshpipeline.engines import fea_results as FRS
    from meshpipeline.engines import shell_delivery as SD

    (tmp_path / "fea_plan.json").write_text(json.dumps({"zones": []}))
    for order, words in ((2, "10-node tets"), (1, "4-node tets")):
        (tmp_path / "quality.json").write_text(json.dumps({"cells": 10, "element_order": order,
                                                           "fea": {"plan": True, "typical_size_mm": 2.52}}))
        got = FRS.results(tmp_path)
        assert got["element_words"] == words and got["typical_size_mm"] == 2.52, got
    # the size the panel shows is the number the global-size row is judged on
    m = {"min_edge": np.array([1.0, 2.0, 3.0]), "max_edge": np.array([2.0, 3.0, 4.0])}
    assert FR.typical_size(None, mm_per_unit=1.0, measures=m) == 2.5
    assert SD.element_words(100, 0) == "4-node quads"
    assert SD.element_words(0, 10) == "3-node triangles"
    assert SD.element_words(98, 2) == "4-node quads, 98% quads"
    assert SD.element_words(9999, 1) == "4-node quads, 99% quads"        # never "100% quads" with a triangle in it
    shell = _grid_shell()
    flat = next(d for d in SD.design(shell, {}, None) if d["decided"] == "element size")["value"]
    row = SR_report_global(shell, 5.0)
    assert row["measured"] == flat, (row, flat)


# ---------------------------------------------------------------- a typed Jacobian is the verdict's Jacobian (VER-new1) ----
def test_a_typed_jacobian_is_judged_by_the_verdicts_own_figure():
    from meshpipeline.engines import shell_quality as SQ
    from meshpipeline.engines import shell_requirements as SR

    case = T.BY_ID["shell.jacobian"]
    req, _dropped, _na = MR.check(case.arguments(), _notes(case.words), T.READER_ROUTE[case.route])
    lim = next(x for x in req["limits"] if x["measure"] == "jacobian")
    assert SR.figures_of(lim) == {"quad": SQ.JACOBIAN}
    assert SQ.JACOBIAN in {k for k, *_ in SQ.LIMITS}


def SR_report_global(mesh, asked_mm: float) -> dict:  # noqa: N802 - reads as the shell report's global row
    from meshpipeline.engines import shell_requirements as SR

    req = {"rows": [{"id": "r1", "field": "global", "asked": f"{asked_mm:g} mm elements"}],
           "sizes": {"global_mm": asked_mm}, "limits": []}
    return SR._size_row(req["rows"][0], "global", mesh, {}, req)


# ---------------------------------------------------------------- a typed longest edge is a hard cap (FEAREQ-new1..3) ----
def _combo_req() -> dict:
    """The solid.combo row ("2 mm elements, linear tets, nothing bigger than 3 mm") as the run reads it."""
    case = T.BY_ID["solid.combo"]
    req, _dropped, _na = MR.check(case.arguments(), _notes(case.words), T.READER_ROUTE[case.route])
    return req


def test_typed_max_is_handed_to_the_mesher_as_a_cap():
    from meshpipeline.engines import fea_plan as FP
    from meshpipeline.engines import fea_requirements as FR

    case = T.BY_ID["solid.combo"]
    cap_mm = case.extra["max_edge_mm"]
    sizes = FR.whole_sizes({}, _combo_req(), ["Part_1"], base_m=0.018)
    e = sizes["Part_1"]
    assert e["cap_m"] == pytest.approx(cap_mm * 1e-3 / FR.CAP_RATIO, rel=1e-5)
    # the size typed is set to build at 2 mm, but never over what keeps every edge under 3 mm
    assert e["set_m"] == pytest.approx(min(2e-3 * FR.SET_PER_BUILT, e["cap_m"]), rel=1e-5)
    assert FP.user_base(sizes) == pytest.approx(e["set_m"])
    # every size of the plan - the base gmsh reads as Mesh.MeshSizeMax, and each zone - at or under the cap
    zones = [{"id": "W1", "kind": "wall", "faces": ["Face_1"], "size_m": 0.004}, {"id": "H1", "kind": "hole",
                                                                                 "faces": ["Face_2"], "size_m": 0.001}]
    got, base = FR.capped(zones, 0.002, FR.plan_cap_m(sizes))
    assert base == pytest.approx(e["cap_m"]) and max(z["size_m"] for z in got) <= e["cap_m"] * (1 + 1e-9)
    assert got[1]["size_m"] == 0.001                                            # finer zones keep their size
    # nothing typed: nothing capped, the same plan
    assert FR.capped(zones, 0.002, FR.plan_cap_m({})) == (zones, 0.002)
    assert FR.cap_set_m(None) is None and FR.cap_set_m({"sizes": {"global_mm": 2.0}}) is None


def test_a_pass_over_the_cap_is_rebuilt_once_finer_and_ranked_after():
    from meshpipeline.engines import fea_ladder as L
    from meshpipeline.engines import fea_requirements as FR

    sizes = FR.whole_sizes({}, _combo_req(), ["Part_1"], base_m=0.018)
    e = sizes["Part_1"]
    assert e["cap_mm"] == 3.0
    # the cast bracket's real pass: the longest edge 3.23 mm over a 3 mm cap - every cap size cut by the overshoot
    got = FR.refit_cap(sizes, 3.233)["Part_1"]
    k = 3.0 / 3.233 * FR.CAP_REFIT_MARGIN
    assert got["cap_m"] == pytest.approx(e["cap_m"] * k, rel=1e-5) and got["set_m"] <= got["cap_m"]
    assert got["cap_mm"] == 3.0                                     # the words keep the number typed
    assert FR.refit_cap(sizes, 2.9) is None and FR.refit_cap({}, 3.5) is None and FR.refit_cap(sizes, None) is None
    # the ladder reads the miss off the built mesh's own row ...
    q = {"min_sicn": 0.3, "cells": 100, "requirements": {"rows": [
        {"field": "max_edge", "met": False, "outside": 35, "worst": 3.233}]}}
    f = L.pass_facts(1, 0, q, {"limit": {"elements": 1000}})
    assert (f["over_cap"], f["longest_mm"]) == (35, 3.233)
    ok = L.pass_facts(2, 0, {**q, "requirements": {"rows": [{"field": "max_edge", "met": True, "worst": 2.9}]}},
                      {"limit": {"elements": 1000}})
    assert "over_cap" not in ok
    # ... and delivers the pass with no edge over the cap first, whatever its order
    assert L.best_pass([f, ok]) == (2, "no edge over the longest asked")
    # nothing typed: no new facts, the ranking as before
    plain = L.pass_facts(1, 0, {"min_sicn": 0.3, "cells": 100}, {"limit": {"elements": 1000}})
    assert "over_cap" not in plain and "longest_mm" not in plain


def test_typed_max_said_flexible_is_a_target_not_a_cap():
    from meshpipeline.engines import fea_requirements as FR

    req = {"sizes": {"global_mm": 2.0, "max_edge_mm": 3.0},
           "rows": [{"id": "r2", "field": "max_edge", "strictness": "flexible"}]}
    assert FR.cap_set_m(req) is None


def test_the_real_plan_holds_every_size_under_the_cap(tmp_path):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx
    from tests.unit.engines.test_fea_driver import _stage

    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan as FP
    from meshpipeline.engines import fea_requirements as FR

    ws = _stage(fx.plate_with_hole(), tmp_path / "plate")
    record, surface, diag = FD.measure_staged(ws)
    sizes = FR.whole_sizes({}, _combo_req(), FR.part_ids(FP.zones(record)), base_m=FP.base_size(diag))
    plan = FD.choose_plan(record, surface, diag, sizes=sizes)
    cap = 3e-3 / FR.CAP_RATIO
    assert plan["base_size_m"] <= cap * (1 + 1e-6)
    assert all(float(z["size_m"]) <= cap * (1 + 1e-6) for z in plan["zones"])
    said = " ".join(plan["words"])
    # (NOTE-xx words: the size and the edges as typed)
    assert "You asked for 2 mm elements and a longest edge of 3 mm on the whole mesh" in said, said
    assert "so no edge is over 3 mm" in said and "1-3 mm" not in said, said


REG = [(0, 0, 0), (10, 0, 0), (5, 8.660254, 0), (5, 2.886751, 8.164966)]       # every edge 10 mm
LONG = [(0, 0, 0), (60, 0, 0), (5, 8.660254, 0), (5, 2.886751, 8.164966)]      # one edge 60 mm


def _tets(shapes, faces=None):
    from meshpipeline.engines.gmsh.abaqus_deck import SolidMesh

    pts, els = [], []
    for s in shapes:
        els.append([len(pts) + k + 1 for k in range(4)])
        pts += list(s)
    return SolidMesh(node_ids=np.arange(1, len(pts) + 1), xyz=np.array(pts, dtype=float) * 1e-3,
                     elements=np.array(els, dtype=np.int64), element_volume=np.ones(len(els), dtype=np.int64),
                     faces=faces or {})


def _max_req(limit: float, **extra) -> dict:
    return {"sizes": {"max_edge_mm": limit}, "limits": [],
            "rows": [{"id": "r2", "field": "max_edge", "asked": f"nothing bigger than {limit:g} mm", **extra}]}


def test_typed_max_met_only_with_no_element_over_it():
    from meshpipeline.engines import fea_requirements as FR
    from meshpipeline.engines.verdict_limits import fea_limits

    over = FR.report(_tets([REG] * 9 + [LONG]), _max_req(15.0), order=1)["rows"][0]
    assert (over["met"], over["outside"]) == (False, 1) and not over.get("target")
    assert MR.line(over) == ("Nothing bigger than 15 mm: not fully met - 1 of 10 elements have an edge over 15 mm; "
                             "the longest is 60 mm.")
    under = FR.report(_tets([REG] * 3), _max_req(15.0), order=1)["rows"][0]
    assert under["met"] is True and MR.line(under) == "Nothing bigger than 15 mm: met - the longest edge is 10 mm."
    # a miss is a verdict's limit (the outcome is concerns, never "pass")
    rows = fea_limits({"fea": {"plan": True}, "element_order": 1,
                       "requirements": FR.report(_tets([REG] * 9 + [LONG]), _max_req(15.0), order=1)})
    mine = [r for r in rows if r["key"] == "asked_r2"]
    assert mine and mine[0]["measured"] == 1 and mine[0]["limit"] == 0
    # said flexible, it is a target again (NOTE-14)
    flex = FR.report(_tets([REG] * 9 + [LONG]), _max_req(15.0, strictness="flexible"), order=1)["rows"][0]
    assert flex["met"] is None and flex.get("flexible")


def test_shell_typed_max_met_only_with_no_element_over_it():
    from meshpipeline.engines import shell_requirements as SR

    shell = _grid_shell(h=5.0)
    over = SR._size_row({"field": "max_edge"}, "max_edge", shell, {}, _max_req(4.0))
    assert over["met"] is False and over["outside"] == 100 and "100 of 100 elements have an edge over 4 mm" in \
        over["delivered"]
    assert SR._size_row({"field": "max_edge"}, "max_edge", shell, {}, _max_req(6.0))["met"] is True
    # a shortest edge stays a target: CAD edges shorter than it are the part's own
    lo = SR._size_row({"field": "min_edge"}, "min_edge", shell, {},
                      {"sizes": {"min_edge_mm": 6.0}, "rows": [], "limits": []})
    assert lo["met"] is None and lo["target"] is True


def test_shell_typed_max_caps_the_face_sizes():
    from meshpipeline.engines import shell_requirements as SR

    rows = [{"size_mm": 5.0, "wall_mm": 2.0, "rule": "SHMESH-1"}]
    req = {"sizes": {"global_mm": 4.0, "max_edge_mm": 4.4}, "rows": [], "limits": []}
    SR.size_plan(rows, req, [1000.0], planned_max=10**9)
    assert rows[0]["size_mm"] == pytest.approx(4.4 / SR.MAX_MARGIN, rel=1e-3)
    rows = [{"size_mm": 5.0, "wall_mm": 2.0, "rule": "SHMESH-1"}]
    SR.size_plan(rows, {"sizes": {"global_mm": 4.0}, "rows": [], "limits": []}, [1000.0], planned_max=10**9)
    # no longest edge typed: the size typed, handed over SET_OVER_TYPED times so the flats build at it (FEAREQ-new2)
    assert rows[0]["size_mm"] == pytest.approx(4.0 * SR.SET_OVER_TYPED)


def test_shell_size_on_narrow_flats_is_told_finer_than_asked_with_the_width():
    """FEAREQ-new2 (shell): flats narrower than FLAT_NARROW times the size take a whole number of elements across:
    built finer than the band for the part's own reason - told with the width, never "not met"; wide flats missed
    stay not met."""
    from meshpipeline.engines import shell_requirements as SR

    req = {"sizes": {"global_mm": 4.0}, "rows": [], "limits": []}
    # a strip 120 x 12 mm in 3 mm squares, asked 4 mm: the flat is only 2 A / P = 10.9 mm across
    strip = _grid_shell(nx=40, ny=4, h=3.0)
    assert SR.flat_width(strip) == pytest.approx(2 * 120 * 12 / (2 * 120 + 2 * 12), rel=1e-6)
    got = SR._size_row({"field": "global"}, "global", strip, {}, req)
    assert got["met"] is None and got["finer_than_asked"], got
    assert got["delivered"] == ("elements are about 3 mm, finer than the 4 mm asked: the flat areas are only about "
                                "10.9 mm across, and a whole number of elements has to fit across each")
    # the same squares on a plate 120 mm across: the flats are wide, so 3 mm for 4 mm is a miss of ours - not met
    wide = SR._size_row({"field": "global"}, "global", _grid_shell(nx=40, ny=40, h=3.0), {}, req)
    assert wide["met"] is False and not wide.get("finer_than_asked")


def test_size_is_measured_away_from_the_refined_zones():
    """A hole refined at 5 mm beside 10 mm elements far from it: the size is the 10 mm, read away from the hole."""
    from meshpipeline.engines import fea_requirements as FR

    near = [[(x + 5 * i, y, z) for x, y, z in [(0, 0, 0), (5, 0, 0), (2.5, 4.33, 0), (2.5, 1.44, 4.08)]]
            for i in range(4)]
    far = [[(1000 + x + 10 * i, y, z) for x, y, z in REG] for i in range(3)]
    mesh = _tets(near + far, faces={1: np.array([[1, 2, 3]])})
    plan = {"base_size_m": 0.010, "growth": 1.3,
            "zones": [{"id": "H1", "kind": "hole", "faces": ["Face_1"], "size_m": 0.005, "reach_m": 0.001}]}
    assert FR.typical_size(mesh, plan=plan) == pytest.approx(10.0, rel=1e-6)
    assert FR.typical_size(mesh) == pytest.approx(5.0, rel=1e-3)               # over every element: the hole's
    away = FR.away_from_refined(mesh, plan)
    assert away.tolist() == [False] * 4 + [True] * 3
    # under a quarter away (a thin-walled part, every wall refined): every element, as before
    assert FR.typical_size(_tets(near + far[:1], faces={1: np.array([[1, 2, 3]])}), plan=plan) == pytest.approx(5.0, rel=1e-3)


def test_cap_beats_the_size_and_is_said_with_both_numbers():
    from meshpipeline.engines import fea_requirements as FR

    req = {"sizes": {"global_mm": 10.0, "max_edge_mm": 15.0}, "limits": [],
           "rows": [{"id": "r1", "field": "global", "asked": "10 mm elements"},
                    {"id": "r2", "field": "max_edge", "asked": "nothing bigger than 15 mm"}]}
    rows = {r["field"]: r for r in FR.report(_tets([[(x * 0.65, y * 0.65, z * 0.65) for x, y, z in REG]] * 3), req,
                                             order=1)["rows"]}
    g = rows["global"]
    assert g["met"] is None and g.get("nearest"), g
    assert "finer than the 10 mm asked so that no edge is over 15 mm" in g["delivered"], g


def test_plan_words_quote_the_ask_never_the_band():
    from meshpipeline.engines import fea_plan as FP

    said = FP.user_words({"user_sizes": {"Part_1": {"min_m": 0.001, "max_m": 0.003, "quote": "2 mm elements"}},
                          "zones": []})
    assert said[0].startswith('You asked for "2 mm elements" on your part'), said
    assert "1-3 mm" not in said[0]


def test_verdict_headline_names_the_miss():
    from meshpipeline.engines.verdict_limits import missed_headline

    rows = [{"key": "asked_r2", "label": "You asked: nothing bigger than 3 mm"}]
    assert missed_headline(rows) == "Delivered with 1 limit not met (nothing bigger than 3 mm)"
    more = rows + [{"key": "x", "label": "Elements under the quality note floor (SICN 0.1)"},
                   {"key": "asked_r5", "label": "Your settings ask: aspect ratio under 4"}]
    assert missed_headline(more) == ("Delivered with 3 limits not met (nothing bigger than 3 mm; Elements under the "
                                     "quality note floor (SICN 0.1); and 1 more)")
    assert missed_headline([]) == ""


def test_result_block_never_says_passed_over_a_missed_cap(tmp_path):
    from meshpipeline.engines import fea_requirements as FR
    from meshpipeline.engines import fea_results as FRS

    rep = FR.report(_tets([REG] * 9 + [LONG]), _max_req(15.0), order=1)
    (tmp_path / "fea_plan.json").write_text(json.dumps({"zones": []}))
    (tmp_path / "quality.json").write_text(json.dumps({
        "cells": 10, "element_order": 1, "fea_inverted": 0, "elements_under_floor": 0,
        "fea": {"plan": True, "through_wall_min": 3.0}, "requirements": rep}))
    check = FRS.results(tmp_path)["check"]
    assert check["outcome"] == "concerns"
    assert check["words"].startswith("Delivered with 1 limit not met (nothing bigger than 15 mm)"), check["words"]
    assert "Passed" not in check["words"]


# #
# NOTE-new6: ONE COUNT RULE ON EVERY ROUTE - "about N" met within the band, "at most N" a cap, "at least N" a floor;
# a miss says "not met" with the count built and why; how strict the user said it is never turns a miss into met
# #

def test_the_count_band_is_one_number_everywhere():
    from meshpipeline.engines import shell_plan as SP
    assert MR.COUNT_BAND == SP.COUNT_SHARE == T.COUNT_TOL == 0.15


@pytest.mark.parametrize("built,asked,what,met", [
    (204_012, 500_000, "target", False), (261_598, 84_560, "target", False),       # the two real misses (3 Dec)
    (425_000, 500_000, "target", True), (575_000, 500_000, "target", True),
    (424_999, 500_000, "target", False), (575_001, 500_000, "target", False),
    (1_000_000, 1_000_000, "cells:ceiling", True), (1_000_001, 1_000_000, "cells:ceiling", False),
    (50_000, 1_000_000, "ceiling", True), (99_999, 100_000, "floor", False), (900_000, 100_000, "floor", True),
])
def test_count_met_band(built, asked, what, met):
    assert MR.count_met(built, asked, what) is met


@pytest.mark.parametrize("quote,band", [
    ("around 500k cells", 0.15), ("500k cells", 0.15), ("exactly 500k cells", 0.02),
    ("500k cells +/- 5%", 0.05), ("500,000 elements within 8 percent", 0.08), ("500k ± 3 %", 0.03),
])
def test_count_tolerance_from_the_users_words(quote, band):
    assert MR.count_tolerance("solid", quote) == pytest.approx(band) == MR.count_tolerance("shell", quote)
    assert MR.COUNT_TOLERANCE == MR.COUNT_BAND


def test_exactly_is_held_tight_on_the_result():
    req = {"cells": {"target": 500_000.0},
           "rows": [{"id": "r1", "field": "cells:target", "quote": "exactly 500k elements"}]}
    assert MR.elements_row("cells:target", req, 520_000, "solid")["met"] is False
    assert MR.elements_row("cells:target", req, 505_000, "solid")["met"] is True


def test_fea_re_aims_a_missed_cap():
    from meshpipeline.engines import fea_driver as FD
    plan = {"target": {"asked": 100_000, "mode": "at_most"}, "estimate": {"elements": 95_000}}
    assert FD.reaim_factor(plan, {"cells": 105_000, "valid": True}) is not None      # 5% over a cap: missed
    assert FD.reaim_factor(plan, {"cells": 99_000, "valid": True}) is None


def test_count_row_says_not_met_with_the_number_and_why():
    row = MR.count_row("cells:target", 500_000, 204_012, why="the mesher made fewer")
    assert row["met"] is False and row["measured"] == 204_012
    assert row["delivered"] == "204,012 cells of the 500,000 asked: the mesher made fewer"
    line = MR.line({"field": "cells:target", "asked": "about 500,000 cells", **row})
    assert line.startswith("About 500,000 cells: not met - 204,012 cells") and "fully" not in line
    over = MR.count_row("cells:ceiling", 1_000_000, 1_200_000)
    assert over["met"] is False and over["delivered"] == "1,200,000 cells, over your limit of 1,000,000"
    assert MR.count_row("cells:target", 500_000, 480_000)["met"] is True
    assert MR.count_row("cells:target", 500_000, 0)["met"] is None             # not measured: never met


@pytest.mark.parametrize("kind", ["solid", "shell"])
def test_solid_and_shell_counts_are_judged_by_the_band(kind):
    """A target count on a solid or a shell was never judged (met None): it is now met or not met by the band."""
    req = {"cells": {"target": 300_000.0}}
    assert MR.elements_row("cells:target", req, 330_000, kind)["met"] is True
    miss = MR.elements_row("cells:target", req, 200_000, kind, why="the plan got as close as it could")
    assert miss["met"] is False and miss["delivered"].startswith("200,000 elements of the 300,000 asked: the plan")


def test_shell_count_met_and_why():
    from meshpipeline.engines import shell_plan as SP
    t = {"elements": 5000, "asked": 5000, "mode": "about"}
    assert SP.count_met(5600, t) and not SP.count_met(5800, t) and not SP.count_met(4200, t)
    assert SP.count_met(5100, {**t, "mode": "at_most"}) is False and SP.count_met(4000, {**t, "mode": "at_most"})
    assert SP.count_why(t, 5300) == ""
    assert "cannot go coarser" in SP.count_why(t, 9000)
    assert SP.count_why({**t, "reaimed": True}, 3000) == "the sizes were aimed at it twice, and the mesher made fewer"


def test_fea_count_reached_and_why():
    from meshpipeline.engines import fea_plan as FP
    t = {"asked": 300_000, "mode": "about"}
    assert FP.count_reached(t, 340_000) and not FP.count_reached(t, 350_000)
    assert FP.count_reached({"mode": "range", "low": 100_000, "high": 200_000}, 150_000)
    assert FP.count_reached({**t, "mode": "at_most"}, 300_000) and not FP.count_reached({**t, "mode": "at_most"}, 300_001)
    assert FP.count_why(t, 300_000, 310_000) == ""
    assert FP.count_why(t, 300_000, 200_000) == "the sizes were planned for about 300k, and the mesher made fewer"
    assert "lowest" in FP.count_why({**t, "lowest": True}, 500_000, 500_000)
    # the plan's line: inside the band it ends there; outside it says so (the old line's 1.1 slack is gone)
    assert FP.count_line(t, 300_000, 330_000).endswith("built 330,000.")
    assert FP.count_line(t, 300_000, 360_000).endswith("built 360,000 - not reached: more than asked.")
    kept = {**t, "kept_rules": True}
    assert FP.count_line(kept, 300_000, 200_000).endswith("not reached: fewer than asked.")


def _the_real_run_read():
    case = T.BY_ID["cfd.count_layers"]
    return MR.check(case.arguments(), _notes(case.words), "flow")


def test_three_asks_in_one_line_are_three_rows():
    """FIX 3: "around 500k cells, 5 boundary layers, first layer 0.05 mm" read as the model reads it (with "around"
    as a flexible count) keeps all three asks - our parsing loses none of them."""
    req, dropped, na = _the_real_run_read()
    assert dropped == [] and na == []
    assert [r["field"] for r in req["rows"]] == ["cells:target", "layers:count", "layers:first_height"]
    assert req["cells"]["target"] == 500_000 and req["layers"]["count"] == 5 and req["layers"]["first_mm"] == 0.05
    # "around" is the count's own band: never said as a flexible limit before meshing
    assert not any("flexible" in w for w in MR.strictness_words(req)), MR.strictness_words(req)


def test_a_flexible_count_missed_is_not_met_on_the_result(tmp_path):
    """The real run: 204,012 cells for "around 500k cells" was told "met - flexible". It is "not met", with why."""
    from meshpipeline.engines import cfd_requirements as CR
    req, dropped, na = _the_real_run_read()
    MR.write(tmp_path, MR.section("used", requirements=req, dropped=dropped, not_applied=na))
    rep = CR.report(tmp_path, {"cells": 204_012}, "bodyfit")
    row = next(r for r in rep["rows"] if r["field"] == "cells:target")
    assert row["met"] is False and "204,012 cells of the 500,000 asked" in row["delivered"], row
    assert "flexible" not in MR.ask_said(row) and not MR.ask_said(row).startswith("met"), MR.ask_said(row)
    assert "not met" in MR.line(row)
    # and inside the band it is met, flexible said or not
    rep = CR.report(tmp_path, {"cells": 452_369}, "bodyfit")
    assert next(r for r in rep["rows"] if r["field"] == "cells:target")["met"] is True


def test_the_count_row_says_why_from_the_plan():
    from meshpipeline.engines import cfd_requirements as CR
    req = {"cells": {"target": 500_000.0}}
    slip = CR._count_row("cells:target", req, 204_012, {"estimate": 500_000})
    assert slip["delivered"].endswith("the cells were sized for about 500,000, and the mesher made fewer")
    short = CR._count_row("cells:target", req, 204_012, {"estimate": 210_000, "why": "your wall cell size (5 mm) "
                                                         "makes about 210,000 cells, so it was kept"})
    assert short["delivered"].endswith("so it was kept") and short["met"] is False


# #
# CFDREQ-new4: THE PLANNERS SIZE TO THE COUNT - finer than the rules too, not only coarser
# #

def _pipe(n=2000, r=0.01, length=0.2):
    import math
    k, m = 40, n // 40
    t = np.linspace(0, 2 * math.pi, k, endpoint=False)
    z = np.linspace(0, length, m)
    P = np.array([[r * math.cos(a), r * math.sin(a), zz] for zz in z for a in t])
    F = [[j * k + i, j * k + (i + 1) % k, j * k + i + k] for j in range(m - 1) for i in range(k)]
    F += [[j * k + (i + 1) % k, j * k + (i + 1) % k + k, j * k + i + k] for j in range(m - 1) for i in range(k)]
    kw = {"points": P, "faces": np.array(F), "radius": np.full(len(P), r), "port_diameters": [2 * r, 2 * r],
          "volume_m3": math.pi * r * r * length, "wall_area_m2": 2 * math.pi * r * length, "layers": 5,
          "cell_limit": 50_000_000}
    return kw


@pytest.mark.parametrize("factor", [2.0, 3.5, 0.5])
def test_hex_core_internal_plan_sizes_to_the_count(factor):
    from meshpipeline.engines.bodyfit import internal_plan as IP
    kw = _pipe()
    base = IP.make_sizes(**kw)
    target = int(factor * base["estimated_cells"])
    got = IP.make_sizes(**kw, soft_budget=target, target=target)
    if factor < 1:
        # coarser stops at the 12 across the resolution gate holds - said, with the count it keeps
        assert got["cells_across"] == IP.CELLS_ACROSS_MIN and got["estimated_cells"] < base["estimated_cells"]
        assert "fewer cells would leave under 12 across" in got["count_why"], got.get("count_why")
        return
    assert MR.count_met(got["estimated_cells"], target), (got["estimated_cells"], target)
    if factor > 1:
        assert got["cells_across"] > base["cells_across"] and "times finer than our rules" in got["notes"][-1]
        assert "count_why" not in got
    # nothing asked: the plan is the rules' own, byte for byte
    again = IP.make_sizes(**kw)
    assert np.array_equal(again["sizes"], base["sizes"]) and again["estimated_cells"] == base["estimated_cells"]


def test_hex_core_internal_count_short_is_said():
    from meshpipeline.engines.bodyfit import internal_plan as IP
    kw = _pipe()
    base = IP.make_sizes(**kw)
    got = IP.make_sizes(**kw, target=int(base["estimated_cells"] * 3), min_m=float(base["h_min_m"]))
    assert "your smallest cell" in got.get("count_why", ""), got.get("count_why")
    kept = IP.make_sizes(**kw, target=int(base["estimated_cells"] * 3), wall_m=0.004)
    assert "your wall cell size" in kept.get("count_why", "")


def test_aim_wall_reaches_the_count_and_stops_at_the_floor():
    from meshpipeline.engines.bodyfit import plan as P

    def est(h: float) -> int:
        return int(1000.0 / h ** 2.5)
    h, e, words, why = P.aim_wall(wall_m=1.0, target=100_000, estimate=est)
    assert MR.count_met(e, 100_000) and h < 1.0 and "times finer" in words and why == ""
    h, e, _w, why = P.aim_wall(wall_m=1.0, target=100_000, estimate=est, h_min=0.5)
    assert h == pytest.approx(0.5) and "smallest cell allowed" in why
    assert P.aim_wall(wall_m=1.0, target=500, estimate=est)[:2] == (1.0, 1000)       # over the count: fit_budget's


@pytest.mark.parametrize("cid", ["cfd.count", "cfd.count_layers"])
def test_hex_core_external_plans_the_count(stand_in, tmp_path, cid):
    case = T.BY_ID[cid]
    plan, rows, _said = _bodyfit(tmp_path, case)
    asked = float(case.records[0][1])
    assert MR.count_met(int(plan["estimated_cells"]), asked), (plan["estimated_cells"], asked)
    row = next(r for r in rows.values() if "estimate" in r)
    assert row["estimate"] == int(plan["estimated_cells"])


def test_hex_core_external_cap_holds(stand_in, tmp_path):
    plan, _rows, _said = _bodyfit(tmp_path, T.BY_ID["cfd.max"])
    assert int(plan["estimated_cells"]) <= 1_000_000


def test_snappy_internal_cells_across_sized_to_the_count(tmp_path):
    import math

    from meshpipeline.engines.snappy import drivers as SD
    r, length = 0.048, 1.0
    n = 200
    area = np.full(n, 2 * math.pi * r * length / n)
    field = (None, np.full(n, r), area)
    t = {"bbox_min": [-r, -r, 0.0], "bbox_max": [r, r, length]}
    rules = SD.INTERNAL_CELLS_ACROSS
    got = {}
    for target in (200_000, 3_000_000):
        a = _ask_with_target(target)
        got[target] = SD.count_cells_across(a, bore_D=2 * r, cells_across=rules, n_layers=5, field=field,
                                            wall_stl=tmp_path / "none.stl", t=t)
        planned = next(v["estimate"] for v in a.rows.values() if "estimate" in v)
        assert MR.count_met(planned, target), (planned, target, got)
    assert got[200_000] < rules < got[3_000_000], got
    # no count typed: the rules' cells across, untouched
    assert SD.count_cells_across(_ask_with_target(None), bore_D=2 * r, cells_across=rules, n_layers=5, field=field,
                                 wall_stl=tmp_path / "none.stl", t=t) == rules


def _ask_with_target(target):
    from meshpipeline.engines import cfd_requirements as CR
    counts = [{"what": "target", "value": target, "quote": f"about {target} cells"}] if target else []
    req, _d, _n = MR.check(json.dumps(T.reading(counts=counts, applies_to={"whole": ["any"], "lines": []})),
                           _notes(f"about {target} cells"), "flow")
    a = CR.Ask(req, "snappy")
    a.budget(4_000_000)                    # the driver's _ask_budget decides the count row first
    return a
# ---------------------------------------------------------------- the CFD wall, as built (CFDREQ-new11..15) ----
def _layered_polymesh(pm: Path, *, first: float, growth: float = 1.2, n: int = 5, core: float = 1e-3,
                      cells: int = 4, width: float = 1e-3, core_cells: int = 3, jitter: float = 0.0) -> None:
    """A box of hexahedra on a wall (z = 0, patch "wall"): `n` layers from `first` growing `growth`, then
    `core_cells` cells `core` high; every other face is "farfield". `jitter` tilts the layer heights along x by up to that
    share either way, so the first layer has a spread. ASCII OpenFOAM, owner-outward faces."""
    zs = [0.0]
    for k in range(n):
        zs.append(zs[-1] + first * growth ** k)
    for _ in range(core_cells):
        zs.append(zs[-1] + core)
    nx = ny = cells
    nz = len(zs) - 1

    def pid(i, j, k):
        return i + (nx + 1) * (j + (ny + 1) * k)
    pts = []
    for k in range(nz + 1):
        for j in range(ny + 1):
            for i in range(nx + 1):
                f = 1.0 + (jitter * (2.0 * i / nx - 1.0) if 0 < k <= n else 0.0)
                pts.append((i * width, j * width, zs[k] * f if k <= n else zs[k]))

    def cid(i, j, k):
        return i + nx * (j + ny * k)
    faces: dict = {}
    for k in range(nz):
        for j in range(ny):
            for i in range(nx):
                c = {(a, b, d): pid(i + a, j + b, k + d) for a in (0, 1) for b in (0, 1) for d in (0, 1)}
                for quad in (((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)),
                             ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)), ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)),
                             ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))):
                    vs = tuple(c[q] for q in quad)
                    faces.setdefault(tuple(sorted(vs)), []).append((cid(i, j, k), vs))
    internal = sorted((v[0][0], v[1][0], v[0][1]) for v in faces.values() if len(v) == 2)
    bnd = [(v[0][0], v[0][1]) for v in faces.values() if len(v) == 1]
    wall = [b for b in bnd if all(pts[p][2] == 0.0 for p in b[1])]
    far = [b for b in bnd if b not in wall]
    order = [(o, vs) for o, _nb, vs in internal] + wall + far
    pm.mkdir(parents=True, exist_ok=True)

    def write(name, cls, items):
        head = (f"FoamFile\n{{\n    version 2.0;\n    format ascii;\n    class {cls};\n    object {name};\n}}\n")
        (pm / name).write_text(head + f"{len(items)}\n(\n" + "\n".join(items) + "\n)\n")
    write("points", "vectorField", [f"({x:.9g} {y:.9g} {z:.9g})" for x, y, z in pts])
    write("faces", "faceList", [f"4({' '.join(str(v) for v in vs)})" for _o, vs in order])
    write("owner", "labelList", [str(o) for o, _vs in order])
    write("neighbour", "labelList", [str(nb) for _o, nb, _vs in internal])
    n_in = len(internal)
    (pm / "boundary").write_text(
        "FoamFile\n{\n    version 2.0;\n    format ascii;\n    class polyBoundaryMesh;\n    object boundary;\n}\n2\n(\n"
        f"wall\n{{\n    type wall;\n    nFaces {len(wall)};\n    startFace {n_in};\n}}\n"
        f"farfield\n{{\n    type patch;\n    nFaces {len(far)};\n    startFace {n_in + len(wall)};\n}}\n)\n")


def _first_req(first_mm: float = 0.05, count: int | None = 5) -> dict:
    rows = [{"id": "r2", "field": "layers:first_height", "asked": f"first layer {first_mm:g} mm"}]
    lay: dict = {"first_mm": first_mm}
    if count is not None:
        rows.insert(0, {"id": "r1", "field": "layers:count", "asked": f"{count} boundary layers"})
        lay["count"] = count
    return {"rows": rows, "layers": lay, "physics": {}}


def test_census_measures_the_first_layer_median_and_spread(tmp_path):
    """A1: the first layer as built over the whole wall - median and spread, and the share of the wall with one."""
    from meshpipeline.engines import layer_census as LC
    _layered_polymesh(tmp_path / "pm", first=5e-5)
    per, why = LC.census(tmp_path / "pm", 5, ["wall"], planned_first_m=5e-5)
    got = LC.first_layer_quality(per)
    assert not why and got["layer_first_layer_area_pct"] == 100.0, (why, got)
    assert got["layer_first_layer_m"] == pytest.approx(5e-5, rel=1e-6)
    assert got["layer_first_layer_p10_m"] == pytest.approx(5e-5, rel=1e-6) == got["layer_first_layer_p90_m"]
    assert LC.height_quality(per)["layer_first_layer_m"] == pytest.approx(5e-5, rel=1e-6)
    _layered_polymesh(tmp_path / "pj", first=5e-5, jitter=0.2)
    spread = LC.first_layer_quality(LC.census(tmp_path / "pj", 5, ["wall"])[0])
    assert spread["layer_first_layer_p10_m"] < 5e-5 < spread["layer_first_layer_p90_m"], spread


def _report_first(tmp_path, monkeypatch, *, built_first: float, engine: str = "bodyfit") -> dict:
    """The typed first-layer row of a hex core run whose mesh has its first layer `built_first` high (walked here)."""
    from meshpipeline.engines import cfd_requirements as CR
    from meshpipeline.engines import workspace_facts as WF
    _layered_polymesh(tmp_path / "constant" / "polyMesh", first=built_first)
    monkeypatch.setattr(WF, "contract_body_walls", lambda _ws: ["wall"])
    p = {"status": "applied", "built": "a first layer 0.05 mm high"}
    assert CR._measures_typed_first(tmp_path, engine)
    return CR._typed_first_row(tmp_path, _first_req(), {}, p, p["built"])


def test_typed_first_layer_met_only_by_its_built_height(tmp_path, monkeypatch):
    """A1: met by the median built height within 10% of the typed one, said with the median and the spread; a layer
    built 1.6 times the ask is not met - never "applied (a setting)"."""
    ok = _report_first(tmp_path / "a", monkeypatch, built_first=5.2e-5)
    assert ok["met"] is True and ok["measured"] == pytest.approx(5.2e-5, rel=1e-3), ok
    assert "measured on the built mesh, the first layer is 0.052 mm (median)" in ok["delivered"], ok
    assert "within 10% of the 0.05 mm asked" in ok["delivered"] and "a setting" not in ok["delivered"]
    bad = _report_first(tmp_path / "b", monkeypatch, built_first=8e-5)
    assert bad["met"] is False and "1.6 times the 0.05 mm asked (met means within 10% of it)" in bad["delivered"]


def test_typed_first_layer_from_the_mesher_s_own_measure():
    """A1: the figures the mesher's machine measured (the hex core's census) are read without a walk here."""
    from meshpipeline.engines import cfd_requirements as CR
    q = {"layer_first_layer_m": 4.4e-5, "layer_first_layer_p10_m": 4e-5, "layer_first_layer_p90_m": 6e-5,
         "layer_first_layer_area_pct": 62.0}
    got = CR._typed_first_row(Path("/nonexistent"), _first_req(), q, {"status": "applied"}, "x")
    assert got["met"] is False and "0.04 mm to 0.06 mm over most of the wall" in got["delivered"], got
    assert "0.88 times" in got["delivered"] and "only 62% of the wall has a layer" in got["delivered"], got


def test_layer_count_row_says_where_measured_once_and_the_jump():
    """A2: '5 boundary layers: met - counted on the built mesh, ... 100% of the wall', the plan's count not again;
    5 layers from 0.05 mm under 3.3 mm cells: the jump said with its numbers and the layers that close it."""
    from meshpipeline.engines import cfd_requirements as CR
    from meshpipeline.engines.bodyfit import plan as P
    jump = P.jump_words(5e-5, 1.2, 5, 3.3e-3)
    # LAD-cfd-tmp5: the jump the result measures (the cell just above the last layer, by its height), foreseen
    assert "about 0.104 mm high and the cells just above it about 1.65 mm" in jump, jump
    assert "a jump of about 16 times its height" in jump, jump
    assert "about 14 layers growing 1.2 would close it" in jump
    assert P.jump_words(5e-4, 1.2, 5, 3.3e-3) == ""                           # reaches the core: nothing said
    got = CR._layers_row(_first_req(), {"layer_coverage_pct": 100.0, "layers_requested": 5, "layers_mean": 5.0},
                         "5 prism layers on the body", {"jump": jump})
    assert got["met"] is True and got["delivered"].startswith("counted on the built mesh, the layers stand on 100%")
    assert "prism layers on the body" not in got["delivered"] and jump in got["delivered"], got
    line = MR.line({**got, "asked": "5 boundary layers"})
    # the count said once: a bare 5, not the 5 that ends a size such as 1.65
    assert len(re.findall(r"(?<![\d.])5 ", line)) == 1 and "a jump of about 16 times" in line, line


def test_hex_core_plan_says_the_jump_where_the_count_is_set():
    from meshpipeline.engines import cfd_requirements as CR
    from meshpipeline.engines.bodyfit import plan as P
    ask = CR.Ask(_first_req(), "bodyfit")
    lay = P.layer_plan(ask, 3.3e-3, 0.05, "the inlet's hydraulic diameter", cap_rel=0.44)
    assert lay["layers"] == 5 and lay["first_m"] == pytest.approx(5e-5)
    row = ask.rows["r1"]
    assert row["status"] == "applied" and "a jump of about 16 times" in row["built"] and row["jump"], row


_WATER_PIPE = ("Internal flow through the pipe, confirmed by the user on the geometry stage. "
               + FC.sentence("water at 20 °C", "1 m/s", "functions", internal=True, wall_said=False)
               + f" Openings: inlet (inlet, 50 mm across). {FC.ACCEPTED_LEAD} the fluid, its speed, the wall treatment.")
_PIPE_PORTS = [{"name": "inlet", "type": "inlet", "diameter_mm": 50.0}, {"name": "outlet", "type": "outlet"}]


def _with_pipe_conditions(case_id: str) -> dict:
    from meshpipeline.engines import cfd_requirements as CR
    case = T.BY_ID[case_id]
    req, dropped, na = MR.check(case.arguments(), _notes(case.words), "flow")
    sec = MR.section("used", requirements=req, dropped=dropped, not_applied=na)
    return CR.with_conditions(sec, {"request_txt": _WATER_PIPE, "intake_patches": _PIPE_PORTS,
                                    "purpose": "internal_cfd"})


def test_typed_first_layer_in_another_regime_is_said_and_built_as_that(tmp_path):
    """A3: 0.05 mm in water at 1 m/s through a 50 mm pipe is y+ about 3 - a resolved wall, not the wall functions the
    conditions state: said plainly with the number, the plan's treatment and the result's are the resolved wall."""
    from meshpipeline.engines import cfd_requirements as CR
    from meshpipeline.engines import verdict_limits as VL
    from meshpipeline.engines.bodyfit import plan as P
    ask = CR.Ask(MR.requirements_of(_with_pipe_conditions("cfd.first_layers")), "bodyfit")
    assert ask.stated == "functions"
    lay = P.layer_plan(ask, 3.3e-3, 0.05, "the inlet's hydraulic diameter", cap_rel=0.44)
    assert ask.regime["treatment"] == "resolved" and 2.0 <= ask.regime["y_plus"] <= 3.0, ask.regime
    assert lay["treatment"] == "resolved" and lay["first_m"] == pytest.approx(5e-5)
    ask.write(tmp_path)
    fid = ask.rid("layers:first_height")
    words = ("your 0.05 mm first layer gives a y+ estimate of about 3: that suits a resolved-wall (low-Re) model, not wall "
             "functions; set your solver's wall treatment to match")
    assert words in ask.rows[fid]["built"] and ask.rows[fid]["regime"] == "resolved", ask.rows[fid]
    assert any(words in ln for ln in ask.lines())
    q = {"layer_first_layer_m": 5e-5, "layer_first_layer_p10_m": 5e-5, "layer_first_layer_p90_m": 5e-5,
         "layer_first_layer_area_pct": 100.0}
    row = CR._typed_first_row(tmp_path, ask.req, q, ask.rows[fid], ask.rows[fid]["built"])
    assert row["met"] is True and words in row["delivered"] and row["treatment"] == "resolved", row
    assert VL.wall_treatment({"requirements": {"rows": [{"field": "layers:first_height", **row}]}}) == "resolved"


def test_typed_y_plus_in_another_regime_is_said_at_the_plan():
    """A3: a typed y+ of 1 under wall-function conditions: the plan line says it suits a resolved wall."""
    said = " ".join(MR.words(_with_pipe_conditions("cfd.yplus1")))
    assert ("Your y+ target of 1 suits a resolved-wall (low-Re) model, not wall functions; set your solver's wall "
            "treatment to match.") in said, said


def test_nothing_typed_states_no_regime():
    """A3 never speaks for a wall nothing was typed for: the conditions alone add no regime line."""
    from meshpipeline.engines import cfd_requirements as CR
    sec = CR.with_conditions(MR.section("none"), {"request_txt": _WATER_PIPE, "intake_patches": _PIPE_PORTS,
                                                  "purpose": "internal_cfd"})
    assert "suits" not in " ".join(MR.words(sec)) and "stated_treatment" not in MR.requirements_of(sec)["layers"]


def test_wrap_cut_layers_are_the_nearest_never_met():
    """B: 8 asked, the wrapped surface's cells hold 1: told '1 layer of the 8 asked' with the reason, the nearest
    there is - never '8 prism layers ... 99.99%'."""
    from meshpipeline.engines import cfd_requirements as CR
    q = {"layer_coverage_pct": 99.99, "layers_requested": 1, "layers_mean": 1.0,
         "wrap": {"wrapped": True, "layers": {"asked": 8, "used": 1, "rule": "CFDREQ-56"}}}
    req = {"rows": [{"id": "r1", "field": "layers:count", "asked": "8 boundary layers"}], "layers": {"count": 8}}
    got = CR._layers_row(req, q, "8 prism layers on the body")
    assert got["met"] is None and got["nearest"] and got["layers_built"] == 1, got
    assert got["delivered"].startswith("nearest there is - 1 layer of the 8 asked: the wrapped surface's cells "
                                       "are too small for more"), got
    assert "99.99" not in got["delivered"] and MR.told_status(got)[1] == "Nearest there is"
    # the census counted against fewer than asked, with no wrap: the count built, the nearest there is
    fewer = CR._layers_row(req, {"layer_coverage_pct": 100.0, "layers_requested": 5, "layers_mean": 5.0}, "")
    assert fewer["met"] is None and "5 layers of the 8 asked" in fewer["delivered"], fewer


def test_hex_core_plan_says_a_wrap_may_cut_the_count():
    """B: the plan step knows the file will be wrapped (an STL in external flow) and says so where the count is set."""
    from meshpipeline.engines import cfd_requirements as CR
    from meshpipeline.engines.bodyfit import plan as P
    req = {"rows": [{"id": "r1", "field": "layers:count", "asked": "8 boundary layers"}], "layers": {"count": 8}}
    ask = CR.Ask(req, "bodyfit")
    P.layer_plan(ask, 0.01, 1.0, "the body's length", wrapped=True)
    assert P.WRAP_LAYERS_WORDS in ask.rows["r1"]["built"]
    plain = CR.Ask(req, "bodyfit")
    P.layer_plan(plain, 0.01, 1.0, "the body's length")
    assert P.WRAP_LAYERS_WORDS not in plain.rows["r1"]["built"]


def test_nearest_row_has_one_status():
    """C: a y+ row the plan built as the nearest there is, with nothing to judge it by, reads "Nearest there is" -
    never "applied (a setting) - not possible as asked"."""
    from meshpipeline.engines import cfd_requirements as CR
    row = CR._as_nearest({"applied": True, "met": None,
                          "delivered": "not possible as asked - a resolved wall: first cell 0.02 mm"})
    said = MR.ask_said({**row, "asked": "y+ around 30"})
    assert MR.told_status(row)[1] == "Nearest there is", row
    assert said == "Y+ around 30: nearest there is - a resolved wall: first cell 0.02 mm.", said
    assert "applied (a setting)" not in said.lower() and "not possible as asked" not in said


def test_assumed_conditions_are_never_called_accepted():
    """D: silence is not acceptance - the conditions row says the conditions are ours (assumed, our default), with the
    fluid and speed. (One wording with the s07/s09 fix: "From the flow conditions we assumed", the row `proposed`.)"""
    from meshpipeline.engines import cfd_requirements as CR
    sec = CR.with_conditions(MR.section("none"), {"request_txt": _WATER_PIPE, "intake_patches": _PIPE_PORTS,
                                                  "purpose": "internal_cfd"})
    row = MR.requirements_of(sec)["rows"][0]
    assert f"(wall functions, y+ 30-300, {FC.DEFAULT_WORDS})" in row["asked"], row["asked"]
    assert row["asked"].endswith("for water at 20 °C at 1 m/s") and row["proposed"] is True, row
    assert "accepted" not in " ".join(MR.words(sec))
    assert MR.words(sec)[0].startswith("From the flow conditions we assumed:"), MR.words(sec)[0]
