# Responsibility: Verify LAD-cfd-tmp18 - a wrapped skin gets the file's sharp edges and the lines where its parts meet
# back as rows of edges lying on them, closed and uncrossed.
# Boundaries: cad/alpha_wrap/features (and the projection before it) on synthetic skins; no mesher runs.
from __future__ import annotations

import itertools

import numpy as np
import pytest


def _box(lo, hi):
    V = np.array(list(itertools.product(*zip(lo, hi))), float)
    return V[np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6],
                       [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])]


def _sphere(level: int):
    pv = pytest.importorskip("pyvista")
    s = pv.Icosphere(radius=1.0, nsub=level)
    return np.asarray(s.points, float), np.asarray(s.faces).reshape(-1, 4)[:, 1:].astype(np.int64)


def _closed(F) -> bool:
    e = np.sort(np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1)
    _u, c = np.unique(e, axis=0, return_counts=True)
    return bool((c == 2).all())


def _to_skin(points, V, F) -> np.ndarray:
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    return SurfaceDistance(V[F], 0.01).query(points)[0]


def _edge_samples(lo, hi, n=40, trim=0.15):
    """Points along the 12 edges of the box lo..hi, away from its corners."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    out = []
    t = np.linspace(trim, 1 - trim, n)
    for ax in range(3):
        o = [i for i in range(3) if i != ax]
        for a, b in itertools.product((lo[o[0]], hi[o[0]]), (lo[o[1]], hi[o[1]])):
            P = np.zeros((n, 3))
            P[:, ax] = lo[ax] + t * (hi[ax] - lo[ax])
            P[:, o[0]], P[:, o[1]] = a, b
            out.append(P)
    return np.concatenate(out)


def test_the_patches_split_at_sharp_edges_and_between_parts_whichever_way_a_part_is_wound():
    from meshpipeline.cad.alpha_wrap import features as FE
    T = np.concatenate([_box((0, 0, 0), (1, 1, 1)), _box((2, 0, 0), (3, 1, 1))[:, ::-1]])
    lab = FE.cad_patches(T)
    assert len(np.unique(lab)) == 12                       # six faces each, wound either way
    assert all(len(np.unique(lab[2 * k:2 * k + 2])) == 1 for k in range(12))


def test_a_rounded_wrap_of_a_cube_gets_its_twelve_edges_back():
    from meshpipeline.cad.alpha_wrap import features as FE
    from meshpipeline.cad.alpha_wrap.project import project_back
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    V, F = _sphere(5)
    # the wrap of the cube -1..1: a rounded box standing 0.02 off its faces, its edges rounded by about 0.15
    p = 10.0
    V = 1.02 * V / (np.abs(V) ** p).sum(axis=1, keepdims=True) ** (1.0 / p)
    T = _box((-1, -1, -1), (1, 1, 1))
    wet = np.ones(len(T), bool)
    Vp, _rec = project_back(V, F, T, wet, 0.02)
    E = _edge_samples((-1, -1, -1), (1, 1, 1))
    before = _to_skin(E, Vp, F)
    V2, F2, parent, rec = FE.recover(Vp, F, T, wet, reach=0.3)
    after = _to_skin(E, V2, F2)
    assert np.percentile(before, 50) > 0.03, (before.max(), after.max(), rec)  # the rounded edges
    assert np.percentile(after, 90) < 0.01 and rec["edge_points"] > 0 and rec["rule"] == FE.RULE
    assert _closed(F2) and len(parent) == len(F2) and not len(wall_crossings(V2, F2))
    # every skin point still on (or very near) the cube
    from meshpipeline.cad.surface_wrap import SurfaceDistance
    assert np.percentile(SurfaceDistance(T, 0.05).query(V2)[0], 99) < 0.03


def test_a_fin_through_a_plate_gets_a_clean_junction_line():
    pv = pytest.importorskip("pyvista")
    from meshpipeline.cad.alpha_wrap import features as FE
    from meshpipeline.cad.alpha_wrap.project import project_back
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    # two separate parts: a plate and a fin standing through it; the skin is the union's level set, a little outside
    plate, fin = ((-1.0, -1.0, -0.3), (1.0, 1.0, 0.0)), ((-0.1, -0.5, -0.2), (0.1, 0.5, 0.8))

    def sd_box(P, lo, hi):
        c, h = 0.5 * (np.asarray(lo) + hi), 0.5 * (np.asarray(hi) - lo)
        q = np.abs(P - c) - h
        return np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0)
    g = pv.ImageData(dimensions=(91, 91, 61), spacing=(0.025, 0.025, 0.025), origin=(-1.125, -1.125, -0.45))
    P = np.asarray(g.points)
    g.point_data["d"] = np.minimum(sd_box(P, *plate), sd_box(P, *fin)) - 0.015
    s = g.contour([0.0], scalars="d").triangulate().clean()
    V, F = np.asarray(s.points, float), np.asarray(s.faces).reshape(-1, 4)[:, 1:].astype(np.int64)
    T = np.concatenate([_box(*plate), _box(*fin)])
    C = T.mean(axis=1)
    # the faces inside the other part are not wetted
    wet = ~((sd_box(C, *plate) < -1e-9) | (sd_box(C, *fin) < -1e-9))
    Vp, _rec = project_back(V, F, T, wet, 0.015)
    y = np.linspace(-0.4, 0.4, 30)
    J = np.concatenate([np.column_stack([np.full(30, x), y, np.zeros(30)]) for x in (-0.1, 0.1)])
    before = _to_skin(J, Vp, F)
    V2, F2, _parent, rec = FE.recover(Vp, F, T, wet, reach=0.1)
    after = _to_skin(J, V2, F2)
    assert np.percentile(after, 90) < 0.004 < np.percentile(before, 90), (before.max(), after.max(), rec)
    assert _closed(F2) and not len(wall_crossings(V2, F2))


def test_a_step_narrower_than_the_skin_gets_its_rim_and_its_foot_back():
    from meshpipeline.cad.alpha_wrap import features as FE
    # WALL-tmp15: the file - a low face (z = 0, x < 0), a 1 mm step face at x = 0, a high face (z = 1, x > 0); the
    # skin's edges are 3 mm long, so no skin point lies on the step: its edges run from the low face to the high one,
    # two faces that are parallel and never meet
    def quad(a, b, c, d):
        return [[a, b, c], [a, c, d]]
    T = np.array(quad((-10, -10, 0), (0, -10, 0), (0, 10, 0), (-10, 10, 0))
                 + quad((0, -10, 0), (0, -10, 1), (0, 10, 1), (0, 10, 0))
                 + quad((0, -10, 1), (10, -10, 1), (10, 10, 1), (0, 10, 1)), float)
    xs = np.array([-7.5, -4.5, -1.5, 1.5, 4.5, 7.5])
    ys = np.arange(-7.5, 7.6, 3.0)
    V = np.array([(x, y, 0.0 if x < 0 else 1.0) for x in xs for y in ys])
    n = len(ys)
    F = []
    for i in range(len(xs) - 1):
        for j in range(n - 1):
            a, b, c, d = i * n + j, (i + 1) * n + j, (i + 1) * n + j + 1, i * n + j + 1
            F += [[a, b, c], [a, c, d]]
    F = np.array(F)
    V2, F2, parent, rec = FE.recover(V, F, T, np.ones(len(T), bool), reach=2.0)
    assert rec["skipped_faces"]["rule"] == "WALL-tmp15" and rec["skipped_faces"]["edges_split"] >= len(ys)
    assert len(parent) == len(F2) and parent.max() < len(F)
    # rows of skin points on the step's rim (x = 0, z = 1) and on its foot - the inside corner (x = 0, z = 0)
    inner = np.abs(V2[:, 1]) < 6.0
    rim = inner & (np.abs(V2[:, 0]) < 0.05) & (np.abs(V2[:, 2] - 1.0) < 0.05)
    foot = inner & (np.abs(V2[:, 0]) < 0.05) & (np.abs(V2[:, 2]) < 0.05)
    assert rim.sum() >= 4 and foot.sum() >= 4
    # ...and without the step face the parallel faces still give nothing (no third face to split on)
    _V3, _F3, _p3, rec3 = FE.recover(V, F, T[np.r_[0:2, 4:6]], np.ones(4, bool), reach=2.0)
    assert "skipped_faces" not in rec3 and not rec3.get("edge_points")


def test_a_skin_with_no_sharp_edge_near_is_left_as_it_is():
    from meshpipeline.cad.alpha_wrap import features as FE
    V, F = _sphere(3)
    pv = pytest.importorskip("pyvista")
    ball = pv.Icosphere(radius=1.0, nsub=4)
    T = np.asarray(ball.points)[np.asarray(ball.faces).reshape(-1, 4)[:, 1:]]
    V2, F2, parent, rec = FE.recover(V, F, T, np.ones(len(T), bool), reach=0.1)
    assert len(F2) == len(F) and np.array_equal(parent, np.arange(len(F))) and rec.get("edge_points", 0) == 0


def _crossing_stage(tmp_path, monkeypatch, crossing_walls: int, remesh_fails: int = 0):
    """The stage end to end with the wrap and the remesh stood in for; the first `crossing_walls` walls the gate sees
    cross themselves (12 triangles at the sphere's top)."""
    from meshpipeline.cad.alpha_wrap import features as FE
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    V, F = _sphere(3)
    V = 50.0 * V
    write_stl(tmp_path / "input.stl", V / 1000.0, F)

    def fake_wrap(soup, workdir, diag, *, timeout, exe=None, first_max_s=0.0, **_k):
        alpha, offset = WR.sizes(diag)
        return WR.Wrapped(V * (1.0 + offset / 50.0), F.copy(), alpha, offset, {"rule": WR.RULE})

    def fake_gap(soup_stl, workdir, held, **_kw):
        return held

    remeshed: list = []
    seen_pins: list = []
    laid_pins: list = []

    def fake_remesh(Vr, Fr, workdir, *, hmax, patch=None, **_kw):
        remeshed.append(len(Fr))
        if len(remeshed) <= remesh_fails:
            raise RuntimeError("the surface remesh failed (mmgs exit 1)")
        return np.asarray(Vr, float), np.asarray(Fr, np.int64), {"hausdorff_mm": [hmax / 20.0]}

    def fake_recover(Vp, Fp, T, wet, *, pinned=None, **_kw):
        # (WALL-tmp36: the tracing runs again on the made wall, after the re-mesh - with snap_share - kept apart)
        (laid_pins if _kw.get("snap_share") else seen_pins).append(
            None if pinned is None else np.asarray(pinned, bool).copy())
        return Vp, Fp, np.arange(len(Fp)), {"rule": FE.RULE, "edge_points": 7}
    real_checks = G.checks

    def checks(W, WF, **kw):
        out = real_checks(W, WF, **kw)
        if len(remeshed) <= crossing_walls:
            out.update(crossing_triangles=12, passes=False)
        return out
    monkeypatch.setattr(WR, "wrap_outside", fake_wrap)
    monkeypatch.setattr(WR, "smallest_gap", fake_gap)
    monkeypatch.setattr(RM, "remesh", fake_remesh)
    monkeypatch.setattr(FE, "recover", fake_recover)
    monkeypatch.setattr(G, "checks", checks)
    monkeypatch.setattr(G, "crossing_spots", lambda W, WF, most=0: [[0.0, 0.0, float(np.max(W[:, 2]))]])
    out = ST.run_wrap_wall(tmp_path / "input.stl", tmp_path / "wrap", hmax_mm=8.0, hmin_mm=0.5, timeout_s=600,
                           log=lambda _s: None)
    return out, remeshed, seen_pins, laid_pins


def test_a_wall_that_crosses_itself_with_the_recovered_edges_is_made_again_with_them_left_off_there(tmp_path,
                                                                                                    monkeypatch):
    from meshpipeline.cad.alpha_wrap import stage as ST
    monkeypatch.setattr(ST, "FEATURE_RETRIES", 2)
    out, remeshed, pinned, laid = _crossing_stage(tmp_path, monkeypatch, crossing_walls=1)
    assert len(remeshed) == 2 and "refused" not in out and out["gate"]["checks"]["passes"]
    held = pinned[1]
    assert pinned[0] is None and held is not None and 0 < held.sum() < len(held)     # only round the crossing
    # WALL-tmp36: the tracing on the made wall leaves them off there too
    assert len(laid) == 2 and laid[0] is None and laid[1] is not None and 0 < laid[1].sum() < len(laid[1])
    assert out["features"]["held_round_crossings"][0]["where_mm"]
    assert out["features"]["held_round_crossings"][0]["spots"] == 1 and "dropped" not in out["features"]


def test_a_wall_that_still_crosses_itself_is_made_without_the_recovered_edges_and_said(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import stage as ST
    monkeypatch.setattr(ST, "FEATURE_RETRIES", 2)
    out, remeshed, pins, laid = _crossing_stage(tmp_path, monkeypatch, crossing_walls=1 + ST.FEATURE_RETRIES)
    assert len(remeshed) == 2 + ST.FEATURE_RETRIES and "refused" not in out and out["gate"]["checks"]["passes"]
    assert len(out["features"]["held_round_crossings"]) == ST.FEATURE_RETRIES
    assert (pins[-1] >= pins[1]).all()                                       # every round's spots stay held
    assert "12 crossing triangles" in out["features"]["dropped"]
    assert len(laid) == 1 + ST.FEATURE_RETRIES     # (the wall made without its edges is not traced again: WALL-tmp22)
    assert (tmp_path / "wrap" / "wall.stl").is_file() or any((tmp_path / "wrap").glob("*.stl"))


def test_by_default_a_wall_that_crosses_itself_with_the_edges_is_made_once_more_without_them(tmp_path, monkeypatch):
    out, remeshed, _pins, laid = _crossing_stage(tmp_path, monkeypatch, crossing_walls=1)
    assert len(remeshed) == 2 and "12 crossing triangles" in out["features"]["dropped"]
    assert len(laid) == 1 and "rule_after_remesh" not in out["corners"]          # WALL-tmp22's step there
    assert "held_round_crossings" not in out["features"]


def test_a_skin_with_edges_the_remesh_will_not_take_is_made_again_without_them(tmp_path, monkeypatch):
    # LAD-cfd-tmp18: one bad triangle where an edge was laid never ends the run - the plain skin is re-meshed, and said
    # (WALL-tmp18: the edged skin is first tried once more at the plain panel bound - two failed re-meshes with the
    # edges, then the plain skin's)
    out, remeshed, _pins, _laid = _crossing_stage(tmp_path, monkeypatch, crossing_walls=0, remesh_fails=2)
    assert len(remeshed) == 3 and not out.get("refused")
    assert "remesh failed" in out["features"]["dropped"]
    assert "remesh_failed" not in out


def test_a_plain_skin_the_remesh_will_not_take_is_the_wall_itself(tmp_path, monkeypatch):
    # WALL-tmp6 (the wall helper's last rung): the projected skin itself is the wall, said - never a refusal
    # (WALL-tmp18: each skin is tried at the looser and then the plain panel bound - edged twice, plain twice)
    out, remeshed, _pins, _laid = _crossing_stage(tmp_path, monkeypatch, crossing_walls=0, remesh_fails=4)
    assert len(remeshed) == 4 and not out.get("refused")
    assert out["remesh"].get("raw_skin")
    assert out["panel_tight_retry"]["remesh_failed"]
