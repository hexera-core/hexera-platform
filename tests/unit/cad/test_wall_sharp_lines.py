# Responsibility: WALL-tmp36 - every sharp line of the file (an inside corner, two parts set into each other, a thin
# edge) comes out on the made wall as one chain of wall edges on the true line, each side on its own face, nothing
# under the surface, nothing folded, the same twice.
"""Sharp lines on the made wall (cad/alpha_wrap/features.recover after the re-mesh, WALL-tmp36), on synthetic shapes:
each a sharp file and a made wall rounded across its lines (as the wrap rounds them), meshed with no regard to them."""
from __future__ import annotations

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")


def _surf(gmsh, h):
    gmsh.option.setNumber("Mesh.MeshSizeMin", h)
    gmsh.option.setNumber("Mesh.MeshSizeMax", h)
    gmsh.option.setNumber("Mesh.Algorithm", 6)
    gmsh.model.mesh.generate(2)
    nt, xyz, _ = gmsh.model.mesh.getNodes()
    V = xyz.reshape(-1, 3)
    idx = {int(t): i for i, t in enumerate(nt)}
    T = []
    for _d, tag in gmsh.model.getEntities(2):
        types, _e, nodes = gmsh.model.mesh.getElements(2, tag)
        for ty, nd in zip(types, nodes):
            if ty == 2:
                T.append(np.array([idx[int(x)] for x in nd]).reshape(-1, 3))
    F = np.vstack(T)
    used = np.unique(F)
    remap = -np.ones(len(V), int)
    remap[used] = np.arange(len(used))
    V, F = V[used], remap[F]
    from meshpipeline.cad.alpha_wrap.mesh_ops import volumes
    if volumes(V, F).sum() < 0:
        F = F[:, ::-1].copy()
    return V, F


def shape(kind, h=0.5, r=0.8):
    """(CAD triangles (n,3,3) mm, wall V, wall F, lines [(p0, p1)], solid signed distance fn)."""
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    occ = gmsh.model.occ
    try:
        if kind == "fin":
            # a cylinder r 5 along x 0..40, a fin plate x 10..20, y -1..1, z 2..12 set into it (two pieces)
            gmsh.model.add("cad")
            occ.addCylinder(0, 0, 0, 40, 0, 0, 5)
            occ.synchronize()
            Vc, Fc = _surf(gmsh, 1.0)
            gmsh.model.remove()
            gmsh.model.add("cad2")
            occ.addBox(10, -1, 2, 10, 2, 10)
            occ.synchronize()
            Vb, Fb = _surf(gmsh, 1.0)
            cad = np.vstack([Vc[Fc], Vb[Fb]])
            gmsh.model.remove()
            gmsh.model.add("wall")
            c = occ.addCylinder(0, 0, 0, 40, 0, 0, 5)
            b = occ.addBox(10, -1, 2, 10, 2, 10)
            out, _m = occ.fuse([(3, c)], [(3, b)])
            occ.synchronize()
            zc = np.sqrt(25 - 1)
            curves = [t for _d, t in occ.getEntitiesInBoundingBox(9.9, -1.1, zc - 0.5, 20.1, 1.1, zc + 0.2, 1)]
            occ.fillet([out[0][1]], curves, [r])
            occ.synchronize()
            V, F = _surf(gmsh, h)
            lines = [((10.0, 1.0, zc), (20.0, 1.0, zc)), ((10.0, -1.0, zc), (20.0, -1.0, zc))]

            def sdf(P):
                dc = np.maximum(np.hypot(P[:, 1], P[:, 2]) - 5, np.maximum(-P[:, 0], P[:, 0] - 40))
                q = np.abs(P - np.array([15, 0, 7])) - np.array([5, 1, 5])
                db = np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0)
                return np.minimum(dc, db)
        elif kind == "step":
            # an L-step: a slab 30 x 20 x 4 with a block 15 x 20 x 6 on it (one piece): inside corner at x 15, z 4
            gmsh.model.add("cad")
            a = occ.addBox(0, 0, 0, 30, 20, 4)
            b = occ.addBox(0, 0, 4, 15, 20, 6)
            occ.fuse([(3, a)], [(3, b)])
            occ.synchronize()
            Vc, Fc = _surf(gmsh, 1.5)
            cad = Vc[Fc]
            gmsh.model.remove()
            gmsh.model.add("wall")
            a = occ.addBox(0, 0, 0, 30, 20, 4)
            b = occ.addBox(0, 0, 4, 15, 20, 6)
            out, _m = occ.fuse([(3, a)], [(3, b)])
            occ.synchronize()
            curves = [t for _d, t in occ.getEntitiesInBoundingBox(14.9, -0.1, 3.9, 15.1, 20.1, 4.1, 1)]
            occ.fillet([out[0][1]], curves, [r])
            occ.synchronize()
            V, F = _surf(gmsh, h)
            lines = [((15.0, 0.0, 4.0), (15.0, 20.0, 4.0))]

            def sdf(P):
                def box(lo, hi):
                    c, e = (np.array(lo) + hi) / 2, (np.array(hi) - lo) / 2
                    q = np.abs(P - c) - e
                    return np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0)
                return np.minimum(box([0, 0, 0], [30, 20, 4]), box([0, 0, 4], [15, 20, 10]))
        else:
            # a thin blade: a wedge 30 long (x), chord 20 (y 0..20), 2 thick at y 0 to a sharp edge at y 20 (5.7 deg)
            gmsh.model.add("cad")

            def wedge(th, tip):
                p = [occ.addPoint(0, 0, -th / 2), occ.addPoint(0, tip, 0), occ.addPoint(0, 0, th / 2)]
                ls = [occ.addLine(p[0], p[1]), occ.addLine(p[1], p[2]), occ.addLine(p[2], p[0])]
                s = occ.addPlaneSurface([occ.addCurveLoop(ls)])
                return occ.extrude([(2, s)], 30, 0, 0)
            wedge(2.0, 20.0)
            occ.synchronize()
            Vc, Fc = _surf(gmsh, 1.5)
            cad = Vc[Fc]
            gmsh.model.remove()
            gmsh.model.add("wall")
            # the wall: the wedge grown by about the wrap's offset (0.2) all round, its sharp edge rounded
            ext = wedge(2.8, 21.0)
            vol = [t for d, t in ext if d == 3][0]
            occ.synchronize()
            curves = [t for _d, t in occ.getEntitiesInBoundingBox(-0.1, 20.9, -0.1, 30.1, 21.1, 0.1, 1)]
            occ.fillet([vol], curves, [0.05])
            occ.synchronize()
            V, F = _surf(gmsh, h)
            lines = [((0.0, 20.0, 0.0), (30.0, 20.0, 0.0))]

            def sdf(P):
                # inside the wedge: |z| < (1 - y/20) * 1, 0<y<20, 0<x<30 (approximate distance)
                lim = 1.0 * (1 - P[:, 1] / 20.0)
                return np.maximum.reduce([np.abs(P[:, 2]) - lim, -P[:, 1], P[:, 1] - 20, -P[:, 0], P[:, 0] - 30])
    finally:
        gmsh.finalize()
    return cad, V, F, lines, sdf


def coverage(V, F, lines, h, share=0.1):
    """The share of the lines' length carried by wall edges whose two ends lie within share x h of the line."""
    E = np.unique(np.sort(np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]]), axis=1), axis=0)
    tot = got = 0.0
    for p0, p1 in lines:
        p0, p1 = np.array(p0, float), np.array(p1, float)
        L = float(np.linalg.norm(p1 - p0))
        u = (p1 - p0) / L

        def off(X):
            t = (X - p0) @ u
            return np.linalg.norm(X - p0 - np.outer(t, u), axis=1), t
        oa, ta = off(V[E[:, 0]])
        ob, tb = off(V[E[:, 1]])
        on = (oa <= share * h) & (ob <= share * h)
        s = np.linspace(0, L, 400)[1:-1]
        cov = np.zeros(len(s), bool)
        for lo, hi in zip(np.minimum(ta[on], tb[on]), np.maximum(ta[on], tb[on])):
            cov |= (s >= lo) & (s <= hi)
        tot += L
        got += L * cov.mean()
    return got / tot


def _lay(kind):
    from meshpipeline.cad.alpha_wrap import features as FE
    from meshpipeline.cad.alpha_wrap import gate as G
    h = 0.5
    cad, V, F, lines, sdf = shape(kind, h=h)
    W1, F1, _p, rec = FE.recover(V, F, cad, np.ones(len(cad), bool), reach=2.0, snap_share=FE.LAY_SNAP_SHARE)
    Wg, Fg, grec = G.gate(W1, F1, tol=0.05, target=None, several=True)
    return h, (V, F), (W1, F1), (Wg, Fg), grec, lines, sdf


@pytest.mark.parametrize("kind,least", [("fin", 0.95), ("step", 0.85), ("blade", 0.5)])
def test_each_line_is_one_chain_on_the_true_line_nothing_under_or_folded(kind, least):
    """A fin plate set into a cylinder (two pieces, no shared edge: the line is where their faces cut), an L-step's
    inside corner (one piece) and a thin blade's sharp edge: before, no wall edge lay on the line."""
    from meshpipeline.cad.alpha_wrap import folds as FO
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    h, (V, F), _laid, (W, WF), grec, lines, sdf = _lay(kind)
    assert coverage(V, F, lines, h) == 0.0
    assert coverage(W, WF, lines, h) >= least
    assert grec["checks"]["passes"]
    assert (sdf(W) >= -0.05).all()                          # (the file's own facets lie up to 0.03 mm in)
    c = FO.census(W, WF)
    assert c["flat_folds"] == 0 and c["needles"] == 0 and not len(wall_crossings(W, WF))


def test_the_same_wall_twice():
    _h, _b, (W1, F1), (Wg, Fg), _g, _l, _s = _lay("fin")
    _h, _b, (W2, F2), (Wh, Fh), _g, _l, _s = _lay("fin")
    assert np.array_equal(W1, W2) and np.array_equal(F1, F2) and np.array_equal(Wg, Wh) and np.array_equal(Fg, Fh)


def test_the_stage_lays_the_lines_after_the_re_mesh_and_the_old_corner_move_is_behind_its_switch():
    from meshpipeline.cad.alpha_wrap import features as FE
    assert FE.LAY_AFTER_REMESH == [True] and FE.LAY_RULE == "WALL-tmp36" and 0 < FE.LAY_SNAP_SHARE < 0.5
