# Responsibility: Verify the CAD-fitted run on a wrapped wall (LAD-cfd-30/31, CFDREQ-56, WRAP-6): when the wrapped path
# runs, the bare-column rounds through a real argument, the local layer plan, the first cells said against the ask, and
# the wrap's sentence in the delivered record and message.
# Boundaries: pure parts and the round loop with the stage and route handed in as fakes; no mesher, no native program.
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import prism_layers as PL
from meshpipeline.engines.bodyfit import wrapped_run as WRP


def _box(n: int = 6, size: float = 10.0) -> tuple[np.ndarray, np.ndarray]:
    from meshpipeline.cad.alpha_wrap.mesh_ops import weld
    T = []
    g = np.linspace(0.0, size, n + 1)
    for ax in range(3):
        u, v = [a for a in range(3) if a != ax]
        for side in (0.0, size):
            for i in range(n):
                for j in range(n):
                    q = []
                    for di, dj in ((0, 0), (1, 0), (1, 1), (0, 1)):
                        p = np.zeros(3)
                        p[ax], p[u], p[v] = side, g[i + di], g[j + dj]
                        q.append(p)
                    T += [(q[0], q[1], q[2]), (q[0], q[2], q[3])]
    V, F = weld(np.array(T), tol=1e-9)
    nrm = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    inward = np.einsum("ij,ij->i", nrm, V[F].mean(axis=1) - size / 2) < 0
    F[inward] = F[inward][:, [0, 2, 1]]
    return V, F


@pytest.mark.parametrize("spec,rc,want", [
    ({"wrap": {"allowed": True}}, BM.NOT_CLOSED, True),
    ({"wrap": {"allowed": True}}, BM.FOLDED, True),
    ({"wrap": {"allowed": True, "reason": "stl"}}, None, True),
    ({"wrap": {"allowed": True}}, 0, False),                                  # the file's own surface is sound
    ({"wrap": {"allowed": False}}, BM.NOT_CLOSED, False),                     # the plan does not allow it
    ({}, BM.NOT_CLOSED, False),
    ({"wrap": {"allowed": True}, "flow": "internal"}, BM.NOT_CLOSED, False),  # internal flow: another build
    # LAD-cfd-tmp14: a body on the ground is wrapped too (its wrapped wall cut at the floor)
    ({"wrap": {"allowed": True}, "ground": {"name": "ground"}}, BM.NOT_CLOSED, True),
])
def test_the_wrapped_path_runs_only_where_the_file_needs_it_and_the_plan_allows_it(spec, rc, want):
    go, why = WRP.wanted(spec, rc)
    assert go is want
    assert bool(why) is (not want)


def test_the_reason_names_what_was_wrong_with_the_file():
    assert WRP.reason_of({"wrap": {"reason": "stl"}}, None, {}) == "stl"
    assert WRP.reason_of({}, BM.FOLDED, {"crossing_triangles": 4}) == "crossing"
    assert WRP.reason_of({}, BM.FOLDED, {"folded_edges": 2}) == "folded"
    assert WRP.reason_of({}, BM.NOT_CLOSED, {}) == "not_closed"


@pytest.mark.parametrize("rc", [BM.FAILED, -11, 1])
def test_a_wall_stage_that_stopped_on_the_file_is_wrapped_not_a_dead_end(rc):
    """LAD-cfd-tmp6: gmsh raising on a face, or the process dying, sends the file to the wrap (a 30-solid hull read
    "it stopped before it finished the mesh" 43 s in), told as faces that would not mesh as drawn."""
    go, why = WRP.wanted({"wrap": {"allowed": True}}, rc)
    assert go and not why
    # WALL-tmp1: a step that died is told as such, not as faces the mesher stopped on
    assert WRP.reason_of({}, rc, {}) == (WRP.REASON_WALL_DIED if rc < 0 else BM.WRAP_FACES)
    assert not WRP.wanted({"wrap": {"allowed": True}}, BM.WRAP_REFUSED)[0]


def test_the_wrap_says_why_the_solids_or_faces_were_not_meshed_as_drawn():
    from meshpipeline.cad.alpha_wrap.words import why_wrapped
    assert WRP.reason_of({}, BM.NOT_CLOSED, {"wrap_reason": BM.WRAP_JOIN}) == "join"
    assert WRP.reason_of({}, BM.NOT_CLOSED, {"wrap_reason": BM.WRAP_FACES}) == "faces"
    assert "could not be joined into one body" in why_wrapped("join")
    assert "faces could not be meshed as drawn" in why_wrapped("faces")


def _extent(lo, hi, largest, volume, solids=1):
    return {"lo": list(lo), "hi": list(hi), "largest": largest, "volume": volume, "solids": solids, "faces": 10}


def test_a_join_that_lost_the_part_is_not_kept():
    """LAD-cfd-tmp6: the join keeps the part when its body spans the solids' box and holds the largest solid."""
    ref = _extent((-63, -44, -852), (63, 86.5, 3.7), 178622.0, 1.14139e6, solids=30)
    kept = _extent((-63, -44, -852), (63, 86.5, 3.7), 1.14112e6, 1.14112e6)
    assert BM.join_lost(ref, kept) == ""
    screw = _extent((-52.3, 1.8, -134.5), (-46.3, 4.8, -128.5), 63.0, 63.0)    # the plain join of the lab hull
    assert "no longer spans the part" in BM.join_lost(ref, screw)
    hollow = _extent((-63, -44, -852), (63, 86.5, 3.7), 2086.0, 2086.0)       # the box kept, the volume gone
    assert "less than the part's largest solid" in BM.join_lost(ref, hollow)
    # overlapping solids join into less than their sum, and that is no loss
    assert BM.join_lost(ref, _extent(ref["lo"], ref["hi"], 9e5, 9e5)) == ""


def test_the_join_is_tried_again_fuzzy_and_kept_only_when_it_keeps_the_part(tmp_path):
    """LAD-cfd-tmp6 on real solids: two touching boxes and one apart join and keep the part (the plain join kept)."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("t")
        occ = gmsh.model.occ
        occ.addBox(0, 0, 0, 10, 10, 10)
        occ.addBox(10, 0, 0, 10, 10, 10)
        occ.addBox(5, 5, 5, 2, 2, 2)                    # inside the first: absorbed by the join
        occ.synchronize()
        rec: dict = {}
        assert BM.join_solids(gmsh, tmp_path, {}, rec)
        j = rec["join"]
        assert j["rule"] == BM.RULE_JOIN and j["kept"] == 0 and j["solids"] == 3
        assert j["tries"][0]["solids"] == 1 and abs(j["tries"][0]["volume_mm3"] - 2000.0) < 1e-6
    finally:
        gmsh.finalize()


def test_pieces_a_hair_apart_are_joined_and_said_and_pieces_far_apart_are_left(tmp_path):
    """WALL-tmp25: two boxes 0.01 mm apart (closer than the join's closeness) are joined into one body, said; a third
    box 3 mm away stays its own."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("t")
        occ = gmsh.model.occ
        occ.addBox(0, 0, 0, 10, 10, 10)
        occ.addBox(10.01, 0, 0, 10, 10, 10)
        occ.addBox(23, 0, 0, 5, 5, 5)
        occ.synchronize()
        rec: dict = {}
        assert BM.join_solids(gmsh, tmp_path, {}, rec, close_mm=0.05)
        jc = rec["join"]["joined_close"]
        assert jc["rule"] == "WALL-tmp25" and jc["kept"] and jc["solids_before"] == 3 and jc["solids_after"] == 2
        assert len(gmsh.model.getEntities(3)) == 2
        assert "2 pieces of the part less than 0.05 mm apart were joined" in rec["join"]["words"]
        # without the closeness the join leaves them as drawn
        gmsh.clear()
        gmsh.model.add("t2")
        occ.addBox(0, 0, 0, 10, 10, 10)
        occ.addBox(10.01, 0, 0, 10, 10, 10)
        occ.synchronize()
        rec = {}
        assert BM.join_solids(gmsh, tmp_path, {}, rec) and "joined_close" not in rec["join"]
        assert len(gmsh.model.getEntities(3)) == 2
    finally:
        gmsh.finalize()


def test_pieces_touching_along_a_line_are_found_on_the_cad_before_any_wall_is_meshed():
    """LAD-cfd-tmp6: two cubes meeting only along one edge stay two solids after the join, and that edge borders four
    faces: the wall stage wraps the file without meshing it (no wall on it can be filled)."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("t")
        occ = gmsh.model.occ
        occ.addBox(0, 0, 0, 1, 1, 1)
        occ.addBox(1, 1, 0, 1, 1, 1)
        occ.fuse([(3, 1)], [(3, 2)])
        occ.removeAllDuplicates()
        occ.synchronize()
        assert len(BM.brep_shared_curves(gmsh)) == 1
        gmsh.clear()
        occ.addBox(0, 0, 0, 1, 1, 1)
        occ.addCylinder(3, 0, 0, 0, 0, 1, 0.5)                                  # a seam: one face on both sides
        occ.synchronize()
        assert BM.brep_shared_curves(gmsh) == []
    finally:
        gmsh.finalize()


def test_a_fill_stuck_on_a_crossing_nothing_could_change_is_not_tried_again():
    # LAD-cfd-tmp8: the point named, no column lowered there - the other filler meets the same surface
    stuck = {"filler_hxt_retries": [{"points_mm": [[1.0, 2.0, 3.0]], "columns_lowered": 0, "why": "HXT 3D mesh failed"}]}
    assert WRP.stuck_crossing(stuck)
    assert not WRP.stuck_crossing({"filler_hxt_retries": [{"points_mm": [[1.0, 2.0, 3.0]], "columns_lowered": 4}]})
    assert not WRP.stuck_crossing({"filler_hxt_retries": [{"points_mm": [], "columns_lowered": 0}]})
    assert not WRP.stuck_crossing({"why": "gmsh stopped"})


def test_bare_points_reach_the_builder_through_a_file_not_a_patch(tmp_path):
    V, F = _box()
    np.save(tmp_path / BM.BARE_FILE, V[:5])
    m = BM.bare_mask(tmp_path, V)
    assert m is not None and m.sum() == 5 and m[:5].all()
    (tmp_path / BM.BARE_FILE).unlink()
    assert BM.bare_mask(tmp_path, V) is None


def test_the_local_plan_follows_the_wall_size_and_is_graded():
    V, F = _box(n=10, size=10.0)              # 1 mm wall cells
    sp = PL.local_plan_scale(V, F, first=0.05, growth=1.2, n=5)
    assert sp.shape == (len(V),) and (sp > 0).all() and (sp <= 1.0).all()
    # a 5-layer stack from 0.5 mm: its top layer (0.5 x 1.2^4 = 1.04 mm) is past FLAT_TOP of a 1 mm cell -> cut
    sp2 = PL.local_plan_scale(V, F, first=0.5, growth=1.2, n=5)
    assert sp2.max() < 1.0
    E = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    assert (sp2[E[:, 0]] <= PL.LOCAL_PLAN_GRADE * sp2[E[:, 1]] + 1e-12).all()


def test_the_plan_scale_caps_the_stack_and_the_first_cells_say_it():
    V, F = _box(n=10, size=10.0)
    V = V - 5.0
    Fo = F[:, [0, 2, 1]]                       # the wall faces into the fluid: outward of the box is the air
    full = PL.build(V, Fo, first=0.02, growth=1.2, n=3, rec={})
    half = PL.build(V, Fo, first=0.02, growth=1.2, n=3, rec={}, plan_scale=np.full(len(V), 0.5))
    assert half.s.max() <= 0.5 + 1e-12 and full.s.max() > 0.5
    fc = PL.first_cells(half, 0.02)
    assert fc["rule"] == "CFDREQ-56" and fc["asked_mm"] == 0.02
    assert fc["area_at_ask_share"] == 0.0 and fc["area_half_ask_share"] > 0.0
    # CFDREQ-904: a column lowered to half keeps more of its first layer than half (its growth gives first)
    assert 0.01 - 1e-12 <= fc["first_p50_mm"] < 0.02


def test_the_first_cell_sentence_says_asked_against_reached():
    s = WRP.first_cell_words({"asked_mm": 0.3, "area_at_ask_share": 0.19, "area_half_ask_share": 0.72,
                              "first_p50_mm": 0.2})
    assert "0.3 mm" in s and "19%" in s and "72%" in s and "0.2 mm" in s
    assert "as asked" in WRP.first_cell_words({"asked_mm": 0.3, "area_at_ask_share": 1.0, "area_half_ask_share": 1.0})
    assert WRP.first_cell_words(None) == ""


def _wrap_record() -> dict:
    return {"wrap": {"reason": "not_closed", "alpha_mm": 1.3, "sealed_gap_mm": 2.6, "wall_triangles": 146080,
                     "bare_spots": 9, "bare_area_share": 0.00016, "rounds": [{}, {}], "chosen_round": 1,
                     "first_cells": {"asked_mm": 0.313, "area_at_ask_share": 0.19, "area_half_ask_share": 0.72,
                                     "first_p50_mm": 0.2},
                     "distances": {"wall_to_file_p95_mm": 0.0634, "wall_to_file_max_mm": 0.493,
                                   "file_to_wall_p95_mm": 0.0626, "file_to_wall_max_mm": 3.99,
                                   "sharp_edges_p95_mm": 0.8, "sharp_edges_max_mm": 3.1}}}


def test_a_delivered_wrapped_mesh_carries_its_own_numbers():
    d = WRP.delivered(_wrap_record())
    assert d["wrapped"] and d["rule"] == "LAD-cfd-30" and d["bare_spots"] == 9
    for part in ("wrapped surface", "0.063 mm", "0.49 mm", "2.6 mm", "0.8 mm", "9 small spots", "repair the CAD"):
        assert part in d["words"], part
    assert "0.31 mm" in d["first_cell_words"]


def test_the_job_record_and_the_message_say_the_wrap(tmp_path):
    from meshpipeline.application import final_result as FR
    from meshpipeline.application.final_result import RunOutcome
    q = {"cells": 1_106_300, "wrap": WRP.delivered(_wrap_record())}
    outcome = RunOutcome(executor_success=True, quality=q)
    rec = FR.mesh_size_record(outcome, str(tmp_path))
    assert rec["wrap"]["sealed_gap_mm"] == 2.6 and "wrapped surface" in rec["wrap"]["words"]
    fr = FR.FinalResult(schema_version=FR.FINAL_RESULT_SCHEMA_VERSION, job_id="j", owner_id="o",
                        status=FR.TerminalStatus.succeeded, engine="bodyfit", purpose="external_cfd",
                        executor_success=True)
    fr = FR.with_mesh_size(fr, rec)
    line = FR._mesh_size_line(fr)
    assert line.startswith("Size: ") and "wrapped surface" in line and "first wall cell" in line
    assert "wrapped surface" in FR.render_message(fr)


def test_a_refusal_is_said_in_plain_words():
    r = WRP.refused_output({"wrap": {"refused": "this file is open surfaces, not a closed body"}})
    assert "open surfaces" in r and "Repair the CAD" in r


def test_the_rounds_take_the_layers_off_the_bad_spots_and_keep_the_best(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    V, F = _box()
    write_stl(tmp_path / BM.SURFACE_STL, V, F)
    (tmp_path / "constant").mkdir()
    spec = {"wrap": {"allowed": True, "reason": "not_closed"}, "layers": 3, "first_m": 1e-4, "layer_growth": 1.2,
            "time_budget_s": 3600}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    results = iter([{"mesh_ok": False, "fatal": [], "failed_checks": 1, "cells": 100},
                    {"mesh_ok": False, "fatal": [], "failed_checks": 1, "cells": 101},
                    {"mesh_ok": True, "fatal": [], "failed_checks": 0, "cells": 102, "layer_area_full_pct": 80.0,
                     "first_cells": {"asked_mm": 0.1, "area_at_ask_share": 0.5, "area_half_ask_share": 0.9}}])
    seen_bare: list[int] = []

    def route(ws, name, spec_, **kw):
        p = ws / BM.BARE_FILE
        seen_bare.append(len(np.load(p)) if p.exists() else 0)
        return {"route": name, **next(results)}

    def stage(ws, name, **kw):
        assert name == "wrap"
        return 0, {"wrap": {"wall_triangles": len(F), "alpha_mm": 0.017, "reason": "not_closed"}, "seconds": 1.0}
    calls = iter([V[:3], V[3:6]])
    monkeypatch.setattr(WRP, "_next_bare", lambda ws, spec_, **kw: (next(calls), {"bad_places": 3}))
    kept: list[str] = []
    record: dict = {"routes": []}
    import time
    best = WRP.run(tmp_path, spec, record, stage=stage, route=route, keep=lambda ws, r: kept.append(r),
                   restore=lambda ws, r: None, prepare=lambda: None, bashrc="", deadline=time.monotonic() + 3600,
                   threads=1, log_lines=[])
    assert best is not None and best["cells"] == 102 and best["bare_round"] == 2
    assert seen_bare == [0, 3, 6]                       # each round bares the spots of the one before, cumulatively
    assert record["wrap"]["chosen_round"] == 2 and len(record["wrap"]["rounds"]) == 3
    assert record["wrap"]["bare_spots"] >= 1
    assert spec["wrapped"] is True


def test_a_refused_wrap_builds_nothing_and_keeps_the_words(tmp_path):
    spec = {"wrap": {"allowed": True}, "layers": 3, "time_budget_s": 600}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    record: dict = {"routes": []}
    import time
    best = WRP.run(tmp_path, spec, record,
                   stage=lambda ws, name, **kw: (BM.WRAP_REFUSED, {"wrap": {"refused": "open surfaces",
                                                                            "words": "The file could not be wrapped"}}),
                   route=lambda *a, **k: pytest.fail("no route on a refused wrap"), keep=lambda *a: None,
                   restore=lambda *a: None, prepare=lambda: pytest.fail("no core on a refused wrap"), bashrc="",
                   deadline=time.monotonic() + 600, threads=1, log_lines=[])
    assert best is None and record["wrap"]["refused"] == "open surfaces"
    assert WRP.refused_output(record) == "The file could not be wrapped"


def test_the_layer_count_fits_the_wrapped_walls_cells():
    V, F = _box(n=10, size=10.0)                         # 1 mm cells: face width ~0.71 mm, room ~0.29 mm
    assert WRP.wall_layer_count(V, F, first=0.065, growth=1.2, n=15) == 9
    assert WRP.wall_layer_count(V, F, first=0.001, growth=1.2, n=5) == 5      # a small stack keeps every layer
    assert WRP.wall_layer_count(V, F, first=1.0, growth=1.2, n=5) == 1        # never fewer than one
    s = WRP.first_cell_words({"asked_mm": 0.065, "area_at_ask_share": 0.8, "area_half_ask_share": 0.95},
                             {"asked": 15, "used": 9})
    assert "15 wall layers were asked" in s and "hold 9" in s


def test_the_count_bounds_the_top_layer_over_the_walls_area_not_its_triangle_count():
    # the coordinator's numbers: from 0.065 mm at growth 1.2 the layers are 0.065, 0.078, 0.094, 0.112, 0.135, 0.162,
    # 0.194 ...; a wall whose cells leave the top layer 0.17 mm of room holds 6 of them
    V, F = _box(n=10, size=0.17 / (0.9 * 0.45) * 10 * 2 ** 0.5)
    assert WRP.wall_layer_count(V, F, first=0.065, growth=1.2, n=15) == 6
    # a coarse body with a small, finely meshed part: most TRIANGLES are tiny, most AREA is coarse - the count follows
    # the area (the fine part's nodes are scaled down there by the local plan)
    Vc, Fc = _box(n=10, size=100.0)
    Vf, Ff = _box(n=40, size=1.0)
    V2 = np.vstack([Vc, Vf + 200.0])
    F2 = np.vstack([Fc, Ff + len(Vc)])
    assert len(Ff) > 10 * len(Fc)
    assert WRP.wall_layer_count(V2, F2, first=0.065, growth=1.2, n=15) == 15


def test_the_attempt_never_starts_layers_without_a_plan_that_fits_its_share():
    # measured rates: a 2.2 M-triangle wall needs about an hour after the wall; a 1.2 M one about half an hour
    assert WRP.plan_rounds(2_200_000, 54.0 - WRP.wrap_stage_minutes(2_200_000)) is None
    assert WRP.plan_rounds(1_200_000, 54.0) is not None
    assert WRP.plan_rounds(500_000, 600.0) == WRP.BARE_ROUNDS
    k = WRP.plan_rounds(800_000, WRP.predict_minutes(800_000, 1) + 0.1)
    assert k == 1                                       # fewer bare rounds when the share is short
    assert WRP.predict_minutes(800_000, 2) > WRP.predict_minutes(800_000, 1) > WRP.predict_minutes(800_000, 0)


def test_a_wall_past_the_share_still_gets_all_its_layers(tmp_path):
    # WATCH-1: a wall whose predicted minutes are far past the job's share is never refused nor cut for them - round 0
    # runs with every layer asked, the child's watch alone may stop it; the prediction stays as information
    spec = {"wrap": {"allowed": True}, "layers": 3, "first_m": 1e-4, "layer_growth": 1.2, "time_budget_s": 1800}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    V, F = _box()
    write_stl(tmp_path / BM.SURFACE_STL, V, F)
    record: dict = {"routes": []}
    seen: list = []
    import time

    def route(ws, name, sp, **kw):
        seen.append((name, int(sp.get("layers") or 0), kw["deadline"]))
        return {"route": name, "mesh_ok": True, "failed_checks": 0, "cells": 100}
    deadline = time.monotonic() + 1800
    best = WRP.run(tmp_path, spec, record,
                   stage=lambda ws, name, **kw: (0, {"wrap": {"wall_triangles": 3_000_000, "alpha_mm": 5.0}}),
                   route=route, keep=lambda *a: None, restore=lambda *a: None, prepare=lambda: None,
                   bashrc="", deadline=deadline, share_by=time.monotonic() + 600, threads=1, log_lines=[])
    assert best is not None and "refused" not in record["wrap"]
    assert seen and seen[0][1] == 3 and seen[0][2] == deadline     # every layer; the job's own end, no share
    clock = record["wrap"]["clock"]
    assert clock["rule"] == "WATCH-1" and clock["bare_rounds_allowed"] == WRP.BARE_ROUNDS
    assert clock["predicted_min"] > 0.6 * 30
    # ...and no check after the wrap's first pass refuses the layers for their predicted minutes
    assert BM._early_check({"attempt_min": 1.0, "cap_min": 60.0}) is None


def test_a_wall_over_the_target_is_remeshed_coarser_and_says_so(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import words as WD
    V, F = _box(n=8)
    calls: list = []

    def fake_mmgs(exe, workdir, V_, F_, ref, sv, bounds, *, hmin, hmax, timeout):
        calls.append((float(np.median(sv)), float(bounds[0]), hmax))
        return (V, F) if len(calls) > 1 else _box(n=20)   # the first pass overshoots the target
    monkeypatch.setattr(RM, "_mmgs", fake_mmgs)
    monkeypatch.setattr(RM, "smooth_crossings", lambda W, G: (W, {"rounds": [0]}))
    W, G, rec = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs", target=1000)
    lim = rec["budget_limited"]
    assert len(calls) == 2 and lim["first_triangles"] == 4800 and lim["triangles"] == len(F)
    assert calls[1][0] > calls[0][0] and calls[1][1] > calls[0][1] and calls[1][2] > calls[0][2]
    assert lim["scale"] == pytest.approx((4800 / 1000) ** 0.5, rel=1e-3)
    s = WD.delivered_words({"reason": "stl", "remesh": rec})
    assert "detail was limited to keep the run to a sensible time" in s and "4,800" in s
    calls.clear()
    _W, _G, rec2 = RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs", target=None)
    assert len(calls) == 1 and "budget_limited" not in rec2   # asked-for detail: not held to the target


def _clocked_run(tmp_path, monkeypatch, *, stage_min: float, round_min: float, budget_s: float = 3600):
    """A wrapped run on a fake clock: the stage takes `stage_min`, each route `round_min` (minutes)."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    V, F = _box()
    tmp_path.mkdir(parents=True, exist_ok=True)
    write_stl(tmp_path / BM.SURFACE_STL, V, F)
    (tmp_path / "constant").mkdir(exist_ok=True)
    spec = {"wrap": {"allowed": True, "reason": "stl"}, "layers": 3, "first_m": 1e-4, "layer_growth": 1.2,
            "time_budget_s": budget_s}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    now = [1000.0]
    monkeypatch.setattr(WRP.time, "monotonic", lambda: now[0])

    def stage(ws, name, **kw):
        now[0] += 60.0 * stage_min
        return 0, {"wrap": {"wall_triangles": len(F), "alpha_mm": 0.017, "reason": "stl"}, "seconds": 60.0 * stage_min}

    def route(ws, name, spec_, **kw):
        now[0] += 60.0 * round_min
        return {"route": name, "mesh_ok": False, "fatal": [], "failed_checks": 1, "cells": 100}
    monkeypatch.setattr(WRP, "_next_bare", lambda ws, spec_, **kw: (V[:3], {"bad_places": 3}))
    record: dict = {"routes": []}
    best = WRP.run(tmp_path, spec, record, stage=stage, route=route, keep=lambda *a: None, restore=lambda *a: None,
                   prepare=lambda: None, bashrc="", deadline=now[0] + budget_s,
                   threads=1, log_lines=[])
    return best, record


def test_the_rounds_are_planned_from_sizes_never_from_the_time_the_wrap_took(tmp_path, monkeypatch):
    # the same wall in the same job plans the same rounds whether the wrap stage took 1 minute or 20 (a busy machine)
    _b1, r1 = _clocked_run(tmp_path / "a", monkeypatch, stage_min=1.0, round_min=0.5)
    _b2, r2 = _clocked_run(tmp_path / "b", monkeypatch, stage_min=20.0, round_min=0.5)
    assert r1["wrap"]["clock"] == r2["wrap"]["clock"]
    assert r1["wrap"]["clock"]["bare_rounds_allowed"] == WRP.BARE_ROUNDS
    assert len(r1["wrap"]["rounds"]) == len(r2["wrap"]["rounds"]) == WRP.BARE_ROUNDS + 1
    assert "clock_cuts" not in r1["wrap"] and "clock_cuts" not in r2["wrap"]
    # the job's stated time, not the minutes spent before the attempt
    assert WRP.job_minutes(5400 - 150) == WRP.job_minutes(5400) == 90.0
    assert WRP.layer_minutes(800_000, 5400 - 150) == WRP.layer_minutes(800_000, 5400)


def test_slow_rounds_are_never_cut_by_a_clock(tmp_path, monkeypatch):
    # WATCH-1: rounds far slower than predicted (past the old 60% share after round 1) all run; no clock cut is said
    best, rec = _clocked_run(tmp_path, monkeypatch, stage_min=1.0, round_min=20.0)
    assert best is not None and len(rec["wrap"]["rounds"]) == WRP.BARE_ROUNDS + 1
    assert "clock_cuts" not in rec["wrap"]


def test_a_refusal_by_a_time_limit_says_so():
    from meshpipeline.cad.alpha_wrap.words import CLOCK_REFUSED, refused_words
    assert CLOCK_REFUSED in refused_words("the wrap did not finish within 20 minutes", by_clock=True)
    assert CLOCK_REFUSED not in refused_words("this file is open surfaces")


def test_the_wrapped_attempt_keeps_to_the_cap_unless_the_user_lifts_it():
    six_hours = 6 * 3600.0
    capped = {"attempt_max_s": 3600}
    # a 6-hour job: the 60% share is 216 minutes, the cap holds it to 60
    assert WRP.attempt_minutes(six_hours, capped) == (60.0, 60.0)
    # a 90-minute job: its share (54) is under the cap, the share holds
    assert WRP.attempt_minutes(5400, capped) == (54.0, None)
    # lifted (a typed size, a finer detail preference, words asking to wait): the share alone
    assert WRP.attempt_minutes(six_hours, {**capped, "attempt_lifted": "your words"}) == (216.0, None)
    # the plan under the cap: a 1 M wall gets fewer rounds than with the cap lifted; a Camaro-size wall steps aside
    one_m = WRP.plan_rounds(1_000_000, WRP.layer_minutes(1_000_000, six_hours, capped))
    lifted = WRP.plan_rounds(1_000_000, WRP.layer_minutes(1_000_000, six_hours, {**capped, "attempt_lifted": "x"}))
    assert one_m is not None and lifted == WRP.BARE_ROUNDS and one_m < lifted
    assert WRP.plan_rounds(1_580_000, WRP.layer_minutes(1_580_000, six_hours, capped)) is None
    # the setting is what the driver hands on
    import meshpipeline.settings.policy as polcfg
    assert polcfg.BODYFIT_WRAPPED_ATTEMPT_MAX_S == 3600


def test_words_asking_to_wait_lift_the_cap():
    assert WRP.says_to_wait("Hex core mesh please, even if it takes longer.") == "takes longer"
    assert WRP.says_to_wait("I don\u2019t mind waiting for a good mesh") == "don't mind waiting"
    assert WRP.says_to_wait("External flow at 40 m/s, standard mesh.") == ""


def test_a_capped_wall_keeps_all_its_layers(tmp_path, monkeypatch):
    # WATCH-1: a wall made under the setting's cap is layered in full whatever minutes are left - no layer count is
    # cut for time (WALL-tmp8 retired) and nothing steps aside for it
    spec = {"wrap": {"allowed": True, "attempt_max_s": 3600}, "layers": 3, "first_m": 1e-4, "layer_growth": 1.2,
            "time_budget_s": 6 * 3600}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    V, F = _box()
    write_stl(tmp_path / BM.SURFACE_STL, V, F)
    import time
    record: dict = {"routes": []}
    ran: list = []
    best = WRP.run(tmp_path, spec, record,
                   stage=lambda ws, name, **kw: (0, {"wrap": {"wall_triangles": 1_600_000, "alpha_mm": 5.0}}),
                   route=lambda ws, name, spec_, **k: ran.append((name, spec_["layers"])) or {
                       "route": name, "mesh_ok": True, "fatal": [], "failed_checks": 0, "cells": 9_000_000},
                   keep=lambda *a: None, restore=lambda *a: None, prepare=lambda: None, bashrc="",
                   deadline=time.monotonic() + 1.0, share_by=time.monotonic() + 1.0, threads=1, log_lines=[])
    assert best is not None and ran == [("P", 3)]
    assert "over_share" not in record["wrap"]["clock"] and "refused" not in record["wrap"]


def test_a_lifted_attempt_says_its_expected_minutes():
    rec = {"wrap": {"reason": "stl", "wall_triangles": 1_000_000,
                    "clock": {"attempt_lifted": "your words \"takes longer\"", "cap_min": None,
                              "wrap_stage_predicted_min": 26.0, "predicted_min": 40.0}}}
    words = WRP.delivered(rec)["words"]
    assert "not held to the usual 60 minutes" in words and "about 66 minutes" in words


def test_a_round_past_the_cell_ceiling_never_replaces_a_sound_round(tmp_path, monkeypatch):
    # the glider: round 1's cube fill stopped, the tetrahedra filled from the fine wall - 46 M cells against 3 M
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    V, F = _box()
    write_stl(tmp_path / BM.SURFACE_STL, V, F)
    (tmp_path / "constant").mkdir()
    spec = {"wrap": {"allowed": True, "reason": "stl", "cell_ceiling": 20_000_000}, "layers": 3, "first_m": 1e-4,
            "layer_growth": 1.2, "time_budget_s": 6 * 3600}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    results = iter([{"mesh_ok": False, "fatal": [], "failed_checks": 1, "cells": 3_018_188, "filler": "cubes"},
                    {"mesh_ok": True, "fatal": [], "failed_checks": 0, "cells": 46_270_773, "filler": "tets"}])
    monkeypatch.setattr(WRP, "_next_bare", lambda ws, spec_, **kw: (V[:3], {"bad_places": 3}))
    restored: list[str] = []
    record: dict = {"routes": []}
    import time
    best = WRP.run(tmp_path, spec, record,
                   stage=lambda ws, name, **kw: (0, {"wrap": {"wall_triangles": len(F), "alpha_mm": 0.017}}),
                   route=lambda ws, name, spec_, **kw: {"route": name, **next(results)}, keep=lambda *a: None,
                   restore=lambda ws, r: restored.append(r), prepare=lambda: None, bashrc="",
                   deadline=time.monotonic() + 6 * 3600, threads=1, log_lines=[])
    assert best is not None and best["cells"] == 3_018_188 and record["wrap"]["chosen_round"] == 0
    assert record["wrap"]["over_ceiling"]["cells"] == 46_270_773 and restored == ["P"]
    words = WRP.delivered(record)["words"]
    assert "46,270,773 cells, past the 20,000,000 built without asking" in words


def test_after_the_first_pass_a_wall_the_attempt_cannot_finish_steps_aside_there(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import remesh as RM
    V, F = _box(n=8)
    calls: list = []

    def fake_mmgs(exe, workdir, V_, F_, ref, sv, bounds, *, hmin, hmax, timeout):
        calls.append(1)
        return _box(n=20)                                 # 4,800 triangles: over the target of 1,000
    monkeypatch.setattr(RM, "_mmgs", fake_mmgs)
    seen: list = []

    def early(n_pred, first_n):
        seen.append((n_pred, first_n))
        return "too big for the time"
    with pytest.raises(RM.StepAside) as exc:
        RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs", target=1000,
                  early=early)
    assert len(calls) == 1                                # no second pass
    assert seen == [(1300, 4800)] and exc.value.record["predicted_wall"] == 1300
    # a prediction that fits changes nothing: the second pass runs as before
    calls.clear()
    monkeypatch.setattr(RM, "smooth_crossings", lambda W, G: (W, {"rounds": [0]}))
    RM.remesh(V, F, tmp_path, hmax=2.0, hmin=0.01, thin_floor=0.01, timeout=60, exe="mmgs", target=1000,
              early=lambda n, f: "")
    assert len(calls) == 2


def test_the_first_pass_check_uses_the_plans_numbers():
    six_hours, ninety = 6 * 3600.0, 5400.0
    camaro_first = 2_288_296
    n_pred = int(1.3 * 1_200_000)
    lab = WRP.early_check({"attempt_min": WRP.attempt_minutes(ninety, {"attempt_max_s": 3600})[0], "cap_min": None})
    site = WRP.early_check({"attempt_min": 60.0, "cap_min": 60.0})
    lifted = WRP.early_check({"attempt_min": WRP.attempt_minutes(six_hours, {"attempt_lifted": "x"})[0],
                              "cap_min": None})
    assert "about 1,560,000 triangles (its first pass made 2,288,296)" in lab(n_pred, camaro_first)
    assert "keeps to 60 minutes" in site(n_pred, camaro_first)
    assert lifted(n_pred, camaro_first) == ""
    assert WRP.early_check({})(n_pred, camaro_first) == ""


def _run_after_core(tmp_path, *, wall: int, hexcore: dict, routes: list, budget_s: float = 6 * 3600,
                    ceiling: int = 20_000_000):
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    V, F = _box()
    tmp_path.mkdir(parents=True, exist_ok=True)
    write_stl(tmp_path / BM.SURFACE_STL, V, F)
    (tmp_path / "constant").mkdir(exist_ok=True)
    spec = {"wrap": {"allowed": True, "reason": "not_closed", "attempt_max_s": 3600, "cell_ceiling": ceiling},
            "layers": 3, "first_m": 1e-4, "layer_growth": 1.2, "time_budget_s": budget_s}
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps(spec))
    record: dict = {"routes": []}
    it = iter(routes)

    def prepare():
        record["hexcore"] = hexcore
    import time
    best = WRP.run(tmp_path, spec, record,
                   stage=lambda ws, name, **kw: (0, {"wrap": {"wall_triangles": wall, "alpha_mm": 7.3}}),
                   route=lambda ws, name, spec_, **kw: {"route": name, **next(it)}, keep=lambda *a: None,
                   restore=lambda *a: None, prepare=prepare, bashrc="", deadline=time.monotonic() + budget_s,
                   threads=1, log_lines=[])
    return best, record


def test_no_cube_fill_on_a_big_wall_steps_aside_before_the_tetrahedra(tmp_path, monkeypatch):
    # no cube fill: the graded tetrahedra are priced per wall triangle; past the ceiling they are never started
    # (the old step aside, kept behind LAD-cfd-tmp82's switch)
    monkeypatch.setattr(WRP, "TETS_PAST_CEILING_ASKS", [False])
    best, rec = _run_after_core(tmp_path, wall=400_000, routes=[], ceiling=5_000_000,
                                hexcore={"ok": False, "why": "the cut stayed pinched after 30 rounds (8 faces)"})
    assert best is None
    why = rec["wrap"]["refused"]
    assert "the cube fill could not be built on the wrapped wall (the cut stayed pinched" in why
    assert "about 6,000,000 cells, past the 5,000,000 built without asking" in why


def test_no_cube_fill_past_the_ceiling_asks_the_user(tmp_path):
    # LAD-cfd-tmp82: past the cells built without asking the product asks, in plain words with the numbers
    best, rec = _run_after_core(tmp_path, wall=400_000, routes=[], ceiling=5_000_000,
                                hexcore={"ok": False, "why": "the cut stayed pinched after 30 rounds (8 faces)"})
    assert best is None
    w = rec["wrap"]
    assert w["ask_user"] is True and w["ask_rule"] == WRP.RULE_TETS_ASK and w["ask_cells"] == 6_000_000
    assert "about 6,000,000 cells, past the 5,000,000 built without asking" in w["words"]
    assert "Say if it should be built" in w["words"] and "pinched" not in w["words"]


def test_no_cube_fill_goes_on_with_tetrahedra_whatever_their_minutes(tmp_path):
    # WATCH-1: 1.2 M wall, the tetrahedra's predicted 39 minutes are past the old attempt's 29 left - they run all the
    # same (only the cell ceiling sends them aside); the prediction stays as information
    sound = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "cells": 9_000_000}
    best, rec = _run_after_core(tmp_path, wall=1_200_000, routes=[sound],
                                hexcore={"ok": False, "why": "the pinch repair gave up 9000 cubes (6.0% of the core)"})
    assert best is not None and "refused" not in rec["wrap"]
    assert rec["wrap"]["clock"]["tets_cells_predicted"] == 18_000_000
    assert round(rec["wrap"]["clock"]["tets_predicted_min"]) == 39


def test_the_refit_rates_price_every_measured_row_with_room():
    # the proof rows after both fill fixes (testlab-1, 1 Dec): wall triangles, hex core minutes; the graded
    # tetrahedra's cells and minutes for one round. The plan's prices are at or above every one of them.
    for tris, core_min in ((557_572, 2.64), (651_938, 2.42), (863_702, 2.24)):
        assert WRP.HEXCORE_MIN * tris / 1e6 >= 1.5 * core_min
    for tris, cells, minutes in ((651_938, 6_296_895, 7.0), (849_606, 8_356_373, 10.6)):
        assert WRP.TETS_CELLS_PER_WALL_TRIANGLE * tris >= 1.4 * cells
        assert WRP.TETS_ROUND_MIN * tris / 1e6 >= 1.4 * minutes
    # the founder's aircraft (site job 0828d46c): 1,252,232 wall triangles after mmgs's first pass
    assert round(WRP.predict_minutes(1_252_232, 0)) == 29
    assert round(WRP.predict_minutes(1.3 * 1_200_000, 0)) == 37       # the first-pass check's predicted wall


def test_no_sound_round_after_a_clock_cut_is_a_told_step_aside(tmp_path):
    # (WALL-tmp9: made once more a wrap size coarser first - that stopped by the clock too)
    stop = {"why": "stopped at its time limit (1239 s)", "stopped": "time"}
    best, rec = _run_after_core(tmp_path, wall=50_000, hexcore={"ok": True}, routes=[stop, dict(stop)])
    assert best is None and rec["wrap"]["by_clock"]
    assert rec["wrap"]["retry_coarser"]["tried"] and not rec["wrap"]["retry_coarser"]["delivered"]
    assert "stopped at route P round 0 (no sign of progress, or the job's own end)" in rec["wrap"]["refused"]
    said = WRP.refused_output(rec)
    # (WALL-tmp21: never a CAD repair, never another machine, for a run that was slower than planned)
    assert "this run was slower than planned" in said and "machine" not in said and "Repair the CAD" not in said


def test_no_sound_round_after_a_stalled_route_is_a_told_step_aside(tmp_path):
    # INT-tmp48: a route stops only on a stall or a crawl - said as no sign of progress, never as a time limit
    best, rec = _run_after_core(tmp_path, wall=50_000, hexcore={"ok": True},
                                routes=[{"why": "The layer route made no progress for 40 minutes", "stopped": "stall"},
                                        {"why": "The layer route made no progress for 40 minutes", "stopped": "stall"}])
    # (LAD-cfd-tmp78, joined 4: a stuck round is said as stuck - never by the clock)
    assert best is None and not rec["wrap"]["by_clock"]
    assert "route P round 0 stopped making progress" in rec["wrap"]["refused"]
    assert "time limit" not in rec["wrap"]["refused"]


def test_a_round_zero_past_the_ceiling_is_not_delivered(tmp_path):
    over = {"mesh_ok": True, "fatal": [], "failed_checks": 0, "cells": 46_000_000}
    best, rec = _run_after_core(tmp_path, wall=50_000, hexcore={"ok": True}, routes=[over, dict(over)])
    assert best is None
    assert "its mesh came out at 46,000,000 cells, past the 20,000,000 built without asking" in rec["wrap"]["refused"]
    # WALL-tmp9: the wall a wrap size coarser fits the ceiling - that mesh is delivered, said
    best, rec = _run_after_core(tmp_path / "b", wall=50_000, hexcore={"ok": True},
                                routes=[over, {"mesh_ok": True, "fatal": [], "failed_checks": 0, "cells": 12_000_000}])
    assert best is not None and best["cells"] == 12_000_000 and rec["wrap"]["retry_coarser"]["delivered"]
    assert "the wrap was made one size coarser" in WRP.delivered(rec)["words"]


def test_route_b_is_not_started_past_twice_a_sound_mesh():
    # LAD-cfd-tmp10: a sound cube mesh of 2.68 M cells; B's tetrahedra from 970,762 wall triangles about 14.6 M
    from meshpipeline.engines.bodyfit import runner as R
    sound = {"mesh_ok": True, "cells": 2_680_000, "fatal": []}
    why = R.b_oversized((sound, None, {"why": "gmsh stopped"}), 970_762)
    assert "2,680,000" in why and "14,561,430" in why
    assert R.b_oversized((sound,), 100_000) == ""                                   # 1.5 M: B may run
    assert R.b_oversized(({"why": "no mesh"}, None), 970_762) == ""                 # nothing sound: B may run
    assert R.b_oversized(({"mesh_ok": True, "cells": 2_680_000, "fatal": ["negative-volume cells"]},), 970_762) == ""


def test_a_round_stopped_as_stuck_is_never_said_as_the_time_limit(tmp_path):
    # LAD-cfd-tmp78: under the progress watch a route P round stops only when it is stuck, and is said so
    stop = {"why": "stopped: no progress for 600 s", "stopped": "stall"}
    best, rec = _run_after_core(tmp_path, wall=50_000, hexcore={"ok": True}, routes=[stop, dict(stop)])
    assert best is None and not rec["wrap"]["by_clock"] and "clock_cuts" not in rec["wrap"]
    assert rec["wrap"]["stall_stops"][0] == "route P round 0"
    assert "time limit" not in rec["wrap"]["refused"] and "stopped making progress" in rec["wrap"]["refused"]
