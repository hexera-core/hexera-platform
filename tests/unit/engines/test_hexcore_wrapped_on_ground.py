# Responsibility: Verify LAD-cfd-tmp14 - a wrapped body standing on the ground: its skin cut cleanly at the floor plane,
# the footprint capped flat through the remesh and the gate, the contact row sized by the angle the wall meets the floor
# at, pockets of air the body and the floor close off left out, and the box's floor laid round the cut wall so the wall
# and the box close on each other exactly.
# Boundaries: synthetic shapes made with gmsh (a box, a wheel lying on its side, an upturned cup); the wrap and the
# remesh are stood in for (no native program); no mesher run.
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import floor_cut as FC
from meshpipeline.cad.alpha_wrap.mesh_ops import open_and_shared, pieces, volumes, weld
from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import wrap_floor as WF
from meshpipeline.engines.bodyfit import wrapped_run as WRP
from meshpipeline.engines.ground_contact import GRAZING, MIN_CONTACT_ANGLE_DEG, measure_contact


def _occ(build, h: float) -> tuple[np.ndarray, np.ndarray]:
    """The closed outward surface of the solids `build(occ)` makes, meshed at size h (mm)."""
    import gmsh
    gmsh.initialize(interruptible=False)
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.add("t")
        build(gmsh.model.occ)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", h)
        gmsh.option.setNumber("Mesh.MeshSizeMin", h / 4)
        gmsh.model.mesh.generate(2)
        ntag, xyz, _p = gmsh.model.mesh.getNodes()
        X = np.zeros((int(ntag.max()) + 1, 3))
        X[ntag.astype(np.int64)] = xyz.reshape(-1, 3)
        tris = []
        for _d, s in gmsh.model.getEntities(2):
            et, _e, en = gmsh.model.mesh.getElements(2, s)
            tris.append(np.vstack([en[i].reshape(-1, 3) for i, k in enumerate(et) if k == 2]).astype(np.int64))
    finally:
        gmsh.finalize()
    V, F = weld(X[np.vstack(tris)], tol=1e-9)
    F = _consistent(F)
    lab = pieces(F, len(V))
    vol = volumes(V, F, lab)
    F[vol[lab] < 0] = F[vol[lab] < 0][:, ::-1]
    assert (volumes(V, F) > 0).all()
    return V, F


def _consistent(F: np.ndarray) -> np.ndarray:
    """Every face turned to agree with its neighbours across each edge (gmsh's faces each keep their own sense)."""
    from collections import deque
    edges: dict[tuple[int, int], list[tuple[int, bool]]] = {}
    for f, t in enumerate(F.tolist()):
        for k in range(3):
            a, b = t[k], t[(k + 1) % 3]
            edges.setdefault((min(a, b), max(a, b)), []).append((f, a < b))
    nbr: list[list[tuple[int, bool]]] = [[] for _ in range(len(F))]
    for lst in edges.values():
        if len(lst) == 2:
            (f0, d0), (f1, d1) = lst
            nbr[f0].append((f1, d0 == d1))
            nbr[f1].append((f0, d0 == d1))
    flip = np.zeros(len(F), bool)
    seen = np.zeros(len(F), bool)
    for s0 in range(len(F)):
        if seen[s0]:
            continue
        seen[s0] = True
        q = deque([s0])
        while q:
            f = q.popleft()
            for g, same in nbr[f]:
                if not seen[g]:
                    seen[g] = True
                    flip[g] = bool(flip[f] ^ same)
                    q.append(g)
    F = F.copy()
    F[flip] = F[flip][:, ::-1]
    return F


def _box_on_ground(sink: float = 0.05) -> tuple[np.ndarray, np.ndarray]:
    # a box whose skin reaches a little under the floor, as a wrap's offset skin does under a seated body
    return _occ(lambda o: o.addBox(0, 0, -sink, 50, 30, 20 + sink), 5.0)


def _wheel() -> tuple[np.ndarray, np.ndarray]:
    # a wheel on its side (axis along y), standing on z = 0
    return _occ(lambda o: o.addCylinder(0, -10, 30, 0, 20, 0, 30), 2.0)


def _upturned_cup_with_a_post() -> tuple[np.ndarray, np.ndarray]:
    def build(o):
        outer = o.addBox(0, 0, -0.05, 40, 40, 30.05)
        inner = o.addBox(8, 8, -1, 24, 24, 23)
        o.cut([(3, outer)], [(3, inner)])
        o.addBox(18, 18, -0.05, 4, 4, 5.05)          # a post standing inside the cup
    return _occ(build, 3.0)


FLOOR = FC.Floor(2, 0.0, 1)


def _closed_with_cap(V, F, floor=FLOOR, h=5.0):
    Vk, Fk, _par = FC.cut(V, F, floor, tol=1e-9)
    Vk, Fk, pockets = FC.drop_pockets(Vk, Fk, floor)
    Vc, Fc, lab, rec = FC.cap(Vk, Fk, floor, h=h)
    return Vk, Fk, Vc, Fc, lab, rec, pockets


def test_a_box_on_the_ground_is_cut_cleanly_at_the_floor_and_capped_shut():
    V, F = _box_on_ground()
    Vk, Fk, Vc, Fc, lab, rec, pockets = _closed_with_cap(V, F)
    # cut: nothing under the floor, the open rim one loop lying in it
    assert FLOOR.height(Vk).min() >= 0.0
    loops = FC.rim_loops(Fk)
    assert len(loops) == 1 and rec["contact_loops"] == 1 and not pockets
    assert np.all(Vk[np.concatenate(loops), 2] == 0.0)
    # capped: closed, one piece, outward, the cap flat in the floor facing into the ground, its area the footprint
    assert open_and_shared(Fc) == (0, 0)
    assert volumes(Vc, Fc).sum() > 0
    cap = Fc[lab == FC.CAP]
    assert np.all(Vc[cap][:, :, 2] == 0.0)
    n = np.cross(Vc[cap[:, 1]] - Vc[cap[:, 0]], Vc[cap[:, 2]] - Vc[cap[:, 0]])
    assert (n[:, 2] < 0).all()
    assert rec["footprint_mm2"] == pytest.approx(50 * 30, rel=1e-9)
    # the wall stands straight up from the floor: the contact row is the wall cell itself
    E, L, ang = FC.contact_angles(Vk, Fk, FLOOR)
    assert np.allclose(ang, 90.0, atol=1e-6) and L.sum() == pytest.approx(2 * (50 + 30), rel=1e-9)
    pts, size = FC.contact_sizes(Vk, Fk, FLOOR, hmax=4.0, hmin=0.1)
    assert len(pts) == len(np.unique(E)) and np.allclose(size, 4.0)


def test_a_wheel_is_cut_where_the_plan_lays_the_floor_and_its_wedge_row_is_finer():
    V, F = _wheel()
    c = measure_contact(V[F] / 1000.0)
    assert c.kind == GRAZING and c.penetration_m > 0
    floor = FC.Floor(2, float(c.floor_z) * 1000.0, 1)
    Vk, Fk, Vc, Fc, lab, rec, _p = _closed_with_cap(V, F, floor, h=2.0)
    assert rec["contact_loops"] == 1 and open_and_shared(Fc) == (0, 0)
    s = FC.summary(Vk, Fk, floor, hmax=2.0)
    # the contact patch: the wheel crosses the raised floor at the plan's own angle (not the zero-angle wedge of a wheel
    # touching it; a lone wheel is all height, so the plan's raise stops at its cap short of 25 degrees, and says so)
    assert s["angle_shallowest_deg"] == pytest.approx(c.contact_angle_deg, abs=3.0)
    assert s["angle_shallowest_deg"] > 15.0
    pts, size = FC.contact_sizes(Vk, Fk, floor, hmax=4.0, hmin=0.1)
    _E, _L, ang = FC.contact_angles(Vk, Fk, floor)
    # the wedge's row: the wall cell x sin(angle) - well under the wall cell along the tyre, the wall cell at the ends
    assert size.min() < 0.5 * 4.0 and size.max() == pytest.approx(4.0)
    assert size.min() == pytest.approx(4.0 * np.sin(np.radians(ang.min())), rel=1e-6)
    words = FC.words({"contact": s, "pockets": []})
    assert "cut along the floor" in words and "degrees" in words
    if c.contact_angle_deg < MIN_CONTACT_ANGLE_DEG:
        assert s["under_min_angle_mm"] > 0 and "thin wedge of air" in words


def test_an_upturned_cup_on_the_ground_leaves_its_pocket_of_air_out_with_what_stands_in_it():
    V, F = _upturned_cup_with_a_post()
    Vk, Fk, _par = FC.cut(V, F, FLOOR, tol=1e-9)
    assert len(FC.rim_loops(Fk)) == 3                       # the cup's outside, its inside, the post
    Vd, Fd, pockets = FC.drop_pockets(Vk, Fk, FLOOR)
    assert len(pockets) == 1
    p = pockets[0]
    assert p["volume_mm3"] == pytest.approx(24 * 24 * 22, rel=1e-3)
    assert p["at_mm"][0] == pytest.approx(20.0, abs=0.5) and p["at_mm"][1] == pytest.approx(20.0, abs=0.5)
    # the cup's outside alone is left: one contact loop, its footprint the whole cup's
    assert len(FC.rim_loops(Fd)) == 1
    _Vc, _Fc, _lab, rec = FC.cap(Vd, Fd, FLOOR, h=3.0)
    assert rec["footprint_mm2"] == pytest.approx(40 * 40, rel=1e-9)
    words = FC.words({"contact": {"contact_mm": 160.0, "angle_shallowest_deg": 90.0}, "pockets": pockets})
    assert "A pocket of air under the part" in words and "left out" in words


def _spec(at_mm: float, lo, hi) -> dict:
    return {"domain_min": [v / 1000.0 for v in lo], "domain_max": [v / 1000.0 for v in hi],
            "ground": {"name": "ground", "axis": 2, "side": "min", "at_m": at_mm / 1000.0},
            "wall_m": 0.004, "far_m": 0.03, "min_m": 0.0002, "growth_rate": 0.2, "flow_axis": 0, "flow_sign": 1,
            "wall_name": "wall", "far_name": "farfield"}


def _union_edges(ws, spec):
    Vw, Tw = BM._read_wall(ws)
    Xb, Tb, code = BM.read_box(ws)
    P = np.vstack([Vw, Xb])
    T = np.vstack([Tw, Tb + len(Vw)])
    _u, inv = np.unique(P.astype(np.float32), axis=0, return_inverse=True)
    T = inv.ravel()[T]
    return open_and_shared(T), code, Xb, Tb


@pytest.mark.parametrize("shape", ["box", "wheel"])
def test_the_box_floor_is_laid_round_the_cut_wall_and_closes_on_it_exactly(tmp_path, shape):
    V, F = _box_on_ground() if shape == "box" else _wheel()
    at = 0.0 if shape == "box" else float(measure_contact(V[F] / 1000.0).floor_z) * 1000.0
    floor = FC.Floor(2, at, 1)
    Vk, Fk, _par = FC.cut(V, F, floor, tol=1e-9)
    BM._write_stl(tmp_path / BM.SURFACE_STL, Vk[Fk])
    spec = _spec(at, [-150.0, -100.0, at], [250.0, 130.0, 120.0])
    rec: dict = {}
    assert WF.box_round_wall(tmp_path, spec, rec) == 0, rec.get("why")
    (op, sh), code, Xb, Tb = _union_edges(tmp_path, spec)
    # the wall and the box are one closed surface: every contact edge is the floor's edge too, nothing twice
    assert (op, sh) == (0, 0)
    b = rec["box"]
    assert b["floor_mm2"] + b["footprint_mm2"] == pytest.approx(b["box_floor_mm2"], rel=1e-6)
    assert rec["contact_nodes"] > 0 and set(np.unique(code).tolist()) == {0, 1}      # ground and far field
    # every box face faces into the fluid (the box's inside)
    c = Xb[Tb].mean(axis=1)
    n = np.cross(Xb[Tb[:, 1]] - Xb[Tb[:, 0]], Xb[Tb[:, 2]] - Xb[Tb[:, 0]])
    mid = 0.5 * (np.array([-150.0, -100.0, at]) + np.array([250.0, 130.0, 120.0]))
    assert (np.einsum("ij,ij->i", n, mid - c) > 0).all()


def test_a_wrapped_body_on_the_ground_goes_to_the_wrap_and_the_delivered_line_says_where_it_meets_the_floor():
    go, why = WRP.wanted({"wrap": {"allowed": True}, "ground": {"name": "ground"}}, BM.NOT_CLOSED)
    assert go and not why
    rec = {"wrap": {"reason": "not_closed", "distances": {}, "floor_cut": {
        "rule": FC.RULE, "words": FC.words({"contact": {"contact_mm": 160.0, "angle_shallowest_deg": 88.0}}),
        "contact": {"contact_mm": 160.0}, "pockets": []}}}
    out = WRP.delivered(rec)
    assert "cut along the floor" in out["words"] and out["floor_cut"]["rule"] == FC.RULE


def test_the_gate_never_moves_the_points_it_is_told_to_keep():
    """The cap and its rim stay exactly in the floor through the wall gate (its kept points), so nothing is snapped
    back afterwards (a snap after the gate made slivers and crossings at the contact in the lab)."""
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap.mesh_ops import quality
    V, F = _box_on_ground(sink=0.0)
    # slivers: a point put just off the middle of one edge of every fifth triangle, the triangle split round it -
    # on the floor and off it
    V, F = V.copy(), [tuple(t) for t in F.tolist()]
    out, Vl = [], list(V)
    for i, (a, b, c) in enumerate(F):
        if i % 5:
            out.append((a, b, c))
            continue
        m = 0.5 * (V[a] + V[b])
        Vl.append(m + 0.01 * (V[c] - m))
        p = len(Vl) - 1
        out += [(a, p, c), (p, b, c), (a, b, p)]
    V, F = np.asarray(Vl), np.asarray(out, np.int64)
    assert (quality(V, F) < G.QBAD).sum() > 20
    on_floor = np.flatnonzero(np.abs(V[:, 2]) <= 1e-9)
    W, _WF, rec = G.gate(V, F, tol=0.5, seconds=60, keep=on_floor)
    assert sum(r["ops"] for r in rec["rounds"]) > 0
    # every kept point is still a point of the wall, exactly where it was
    d = np.linalg.norm(W[:, None, :] - V[on_floor][None, :, :], axis=2).min(axis=0)
    assert d.max() == 0.0 and rec["checks"]["open_edges"] == 0
    # ...where without them some of the floor's points are moved or merged away
    W2, _F2, _r = G.gate(V, F, tol=0.5, seconds=60)
    assert (np.linalg.norm(W2[:, None, :] - V[on_floor][None, :, :], axis=2).min(axis=0) > 0).any()


def test_the_wrap_stage_cuts_a_grounded_wall_and_writes_it_open_along_the_floor(tmp_path, monkeypatch):
    """The stage end to end with the wrap and the remesh stood in for: the skin of a box on the ground (reaching under
    the floor by the wrap's offset) cut, capped through the remesh and the gate, and written open along the contact."""
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.cad.alpha_wrap.mesh_ops import read_wall, write_stl
    V, F = _box_on_ground(sink=0.0)
    write_stl(tmp_path / "input.stl", V / 1000.0, F)

    def fake_wrap(soup, workdir, diag, *, timeout, exe=None, first_max_s=0.0, **_k):
        alpha, offset = WR.sizes(diag)
        c = np.array([25.0, 15.0, 10.0])
        Vw = c + (V - c) * (1.0 + offset / 10.0)             # the skin a wrap's offset outside the box
        return WR.Wrapped(Vw, F.copy(), alpha, offset, {"rule": WR.RULE})

    def fake_remesh(Vr, Fr, workdir, *, hmax, patch=None, **_kw):
        r = {"hausdorff_mm": [hmax / 20.0], "triangles": int(len(Fr))}
        if patch is not None:
            r["patch_labels"] = np.asarray(patch)
        return np.asarray(Vr, float), np.asarray(Fr, np.int64), r
    monkeypatch.setattr(WR, "wrap_outside", fake_wrap)
    monkeypatch.setattr(RM, "remesh", fake_remesh)
    out = ST.run_wrap_wall(tmp_path / "input.stl", tmp_path / "wrap", hmax_mm=4.0, hmin_mm=0.2, timeout_s=600,
                           floor=(2, 0.0, 1), log=lambda _s: None)
    fc = out["floor_cut"]
    assert fc["rule"] == FC.RULE and fc["contact_loops"] == 1 and fc["contact"]["contact_mm"] > 150.0
    assert "cut along the floor" in fc["words"]
    W, WFc = read_wall(tmp_path / "wrap" / ST.WALL_FILE)
    assert W[:, 2].min() == 0.0
    op, sh = open_and_shared(WFc)
    loops = FC.rim_loops(WFc)
    assert sh == 0 and op > 0 and len(loops) == 1 and np.all(W[loops[0], 2] == 0.0)
    # off the contact every wall point stands clear of the floor's tolerance
    rim = np.zeros(len(W), bool)
    rim[loops[0]] = True
    assert W[~rim, 2].min() > FC.ON_FLOOR_SHARE * float(np.ptp(W, axis=0).max())
    json.dumps(out, default=float)
