# Responsibility: LAD-cfd-tmp14 on the engine's side - the box round a wrapped body standing on the ground: the floor
# with the wall's contact cut out of it, the far field, the inlet and the outlet, written as the CAD path's grounded
# surface stage writes them (bodyfit_mesh.BOX_FILE), so the fill and the stitch read a wrapped body on the ground as
# they read a drawn one.
# Owns: the box's faces round the cut wall, their sizes from the contact out, the floor's area guard.
# Boundaries: millimetres; reads the wall surface the wrap stage left (open along the contact) and the plan; writes
# BOX_FILE only. gmsh triangulates the flat faces; nothing here moves the wall.
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (wrap(), BOX_FILE, box_patch, _box_entities),
# cad/alpha_wrap/floor_cut.py (the cut wall), engines/bodyfit/hexcore_band.py (the rim loops).
"""LAD-cfd-tmp14: THE BOX ROUND A WRAPPED BODY ON THE GROUND.

The wrap stage hands on the wall open along its contact with the floor, every rim point in the floor. The box's floor
is the box's face under the body less the footprint: the wall's contact loops are holes in it (and a loop inside a
hole - the floor inside a ring - is floor again, by the even-odd rule), each contact segment one floor edge, each
contact point the wall's own (to the last digit of the STL). The floor's cells start at the contact row's size and grow
at the plan's growth rate to the far-field size; the box's other faces are the far field (inlet and outlet apart when
the intake split them). Every face faces into the fluid. The guard is LAD-cfd-27's: the floor as meshed is the box's
floor less the footprint, no more and no less.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

RULE = "LAD-cfd-tmp14"
#: the floor as meshed against the box's floor less the footprint, as a share of the box's floor (LAD-cfd-27's)
AREA_TOL = 1e-6


def _f32(x) -> np.ndarray:
    return np.asarray(x, np.float32).astype(float)


def box_round_wall(ws: Path, spec: dict, rec: dict) -> int:
    """BOX_FILE for the wrapped wall on the ground (SURFACE_STL, open along the contact). 0, or bodyfit_mesh.FAILED with
    rec["why"]."""
    import gmsh
    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit.hexcore_band import boundary_edges, chain_loops, nest_loops
    fl = BM.floor_mm(spec)
    if fl is None:
        return 0
    ax, at, up = fl
    V, T = BM._read_wall(ws)
    lo = _f32([v * BM.MM for v in spec["domain_min"]])
    hi = _f32([v * BM.MM for v in spec["domain_max"]])
    at32 = float(_f32(at))
    span = float((hi - lo).max())
    tol = 1e-6 * span
    side = 0 if up > 0 else 1
    if abs((lo if side == 0 else hi)[ax] - at32) > tol:
        rec["why"] = "the box's floor is not where the plan laid the ground"
        return BM.FAILED
    try:
        loops = chain_loops(boundary_edges(T))
    except ValueError:
        rec["why"] = "the wrapped wall's contact with the floor is not a set of simple loops"
        return BM.FAILED
    out: dict = {"rule": RULE, "contact_loops": len(loops)}
    rec["box"] = out
    if loops:
        rim = np.unique(np.concatenate(loops))
        if (np.abs(V[rim, ax] - at32) > tol).any():
            rec["why"] = "the wrapped wall's open rim does not lie in the floor"
            return BM.FAILED
        oth = [d for d in range(3) if d != ax]
        inside = ((V[rim][:, oth] > lo[oth] + tol) & (V[rim][:, oth] < hi[oth] - tol)).all()
        if not inside:
            rec["why"] = "the wrapped wall's contact with the floor reaches the box's sides"
            return BM.FAILED
    h = float(spec["wall_m"]) * BM.MM
    hfar = float(spec["far_m"]) * BM.MM
    hmin = float(spec["min_m"]) * BM.MM
    g_rate = float(spec["growth_rate"])
    BM._start(gmsh, 1)
    try:
        gmsh.model.add("wrap_box")
        g = gmsh.model.geo
        corner = {}
        for i in range(2):
            for j in range(2):
                for k in range(2):
                    corner[i, j, k] = g.addPoint(float((lo, hi)[i][0]), float((lo, hi)[j][1]), float((lo, hi)[k][2]),
                                                 hfar)
        line_of: dict[tuple[int, int], int] = {}

        def line(a: int, b: int) -> int:
            if (b, a) in line_of:
                return -line_of[b, a]
            if (a, b) not in line_of:
                line_of[a, b] = g.addLine(a, b)
            return line_of[a, b]

        def corners(d: int, s: int) -> list[int]:
            u, v = [x for x in range(3) if x != d]
            out_ = []
            for a, b in ((0, 0), (1, 0), (1, 1), (0, 1)):
                idx = [0, 0, 0]
                idx[d], idx[u], idx[v] = s, a, b
                out_.append(corner[(idx[0], idx[1], idx[2])])
            return out_

        rim_pt: dict[int, int] = {}
        hole_loops: list[int] = []
        rim_lines: list[int] = []
        for lp in loops:
            seg = np.linalg.norm(V[lp] - V[np.roll(lp, -1)], axis=1)
            near = 0.5 * (seg + np.roll(seg, 1))
            for tag, hh in zip(lp.tolist(), near.tolist(), strict=True):
                if tag not in rim_pt:
                    rim_pt[tag] = g.addPoint(*V[tag].tolist(), min(hh, hfar))
            ls = [g.addLine(rim_pt[a], rim_pt[b]) for a, b in zip(lp.tolist(), np.roll(lp, -1).tolist(), strict=True)]
            rim_lines += ls
            hole_loops.append(g.addCurveLoop(ls))
        faces: dict[int, tuple[int, int]] = {}
        for d in range(3):
            for s in range(2):
                c = corners(d, s)
                outer = g.addCurveLoop([line(a, b) for a, b in zip(c, c[1:] + c[:1], strict=True)])
                if d == ax and s == side and loops:
                    oth = [x for x in range(3) if x != ax]
                    rect = np.array([[lo[oth[0]], lo[oth[1]]], [hi[oth[0]], lo[oth[1]]], [hi[oth[0]], hi[oth[1]]],
                                     [lo[oth[0]], hi[oth[1]]]])
                    polys = [rect] + [V[lp][:, oth] for lp in loops]
                    curve = [outer, *hole_loops]
                    for o_, holes in nest_loops(polys):
                        faces[g.addPlaneSurface([curve[o_]] + [curve[q] for q in holes])] = (d, s)
                else:
                    faces[g.addPlaneSurface([outer])] = (d, s)
        g.synchronize()
        for ln in rim_lines:
            gmsh.model.mesh.setTransfiniteCurve(ln, 2)
        field = gmsh.model.mesh.field
        fields = []
        if rim_pt:
            f1 = field.add("Distance")
            field.setNumbers(f1, "PointsList", list(rim_pt.values()))
            f2 = field.add("MathEval")
            field.setString(f2, "F", f"min({hfar:.9g}, {h:.9g} + {g_rate:.9g}*F{f1})")
            fields.append(f2)
        if spec.get("wake_min") and spec.get("wake_max"):
            wl = [v * BM.MM for v in spec["wake_min"]]
            wh = [v * BM.MM for v in spec["wake_max"]]
            fb = field.add("Box")
            field.setNumber(fb, "VIn", float(spec["wake_m"]) * BM.MM)
            field.setNumber(fb, "VOut", hfar)
            for key, v in zip(("XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax"), [*wl, *wh], strict=True):
                field.setNumber(fb, key, v)
            field.setNumber(fb, "Thickness", 0.5 * (wh[spec["flow_axis"]] - wl[spec["flow_axis"]]))
            fields.append(fb)
        if fields:
            fm = field.add("Min")
            field.setNumbers(fm, "FieldsList", fields)
            field.setAsBackgroundMesh(fm)
        gmsh.option.setNumber("Mesh.MeshSizeMax", hfar)
        gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 1)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.model.mesh.generate(2)
        ntag, ncoord, _p = gmsh.model.mesh.getNodes()
        X = np.zeros((int(ntag.max()) + 1, 3))
        X[ntag.astype(np.int64)] = ncoord.reshape(-1, 3)
        per: dict[int, np.ndarray] = {}
        for s_tag in faces:
            et, _e, en = gmsh.model.mesh.getElements(2, s_tag)
            tt = [en[i].reshape(-1, 3) for i, t in enumerate(et) if t == 2]
            per[s_tag] = np.vstack(tt).astype(np.int64) if tt else np.zeros((0, 3), np.int64)
    finally:
        gmsh.finalize()
    # the contact's nodes are the wall's own points (by position), every other node rounded as the STL rounds
    X32 = _f32(X)
    if loops:
        rim = np.unique(np.concatenate(loops))
        d_, k_ = cKDTree(V[rim]).query(X32, k=1)
        hit = d_ <= 1e-9 * span
        X32[hit] = V[rim][k_[hit]]
    patch_tris: dict[str, list[np.ndarray]] = {p: [] for p in BM.BOX_PATCHES}
    for s_tag, (d, s) in faces.items():
        t = per[s_tag]
        if not len(t):
            continue
        # every face into the fluid: the box's faces point inward
        n = np.cross(X32[t[:, 1]] - X32[t[:, 0]], X32[t[:, 2]] - X32[t[:, 0]])
        inward = n[:, d] * (1.0 if s == 0 else -1.0) > 0
        t = np.where(inward[:, None], t, t[:, ::-1])
        patch_tris[BM.box_patch(spec, d, s)].append(t)
    Tb = np.vstack([np.vstack(v) for v in patch_tris.values() if v])
    code = np.concatenate([np.full(sum(len(x) for x in v), q) for q, v in enumerate(patch_tris.values()) if v])
    used, Tl = np.unique(Tb, return_inverse=True)
    np.savez(ws / BM.BOX_FILE, points=X32[used], tris=Tl.reshape(-1, 3).astype(np.int64), patch=code.astype(np.int64))
    # LAD-cfd-27's guard: the floor as meshed is the box's floor less the footprint (no sheet under the body, no gap)
    oth = [d for d in range(3) if d != ax]
    area_rect = float((hi[oth[0]] - lo[oth[0]]) * (hi[oth[1]] - lo[oth[1]]))
    Xs = V[T]
    nw = 0.5 * np.cross(Xs[:, 1] - Xs[:, 0], Xs[:, 2] - Xs[:, 0])
    foot = float(nw[:, ax].sum()) * float(up)
    Xg = X32[np.vstack(patch_tris["ground"])] if patch_tris["ground"] else np.zeros((0, 3, 3))
    floor_area = float(0.5 * np.linalg.norm(np.cross(Xg[:, 1] - Xg[:, 0], Xg[:, 2] - Xg[:, 0]), axis=1).sum())
    contact_nodes = int(len(np.unique(np.concatenate(loops)))) if loops else 0
    out.update(floor_mm2=round(floor_area, 6), box_floor_mm2=round(area_rect, 6), footprint_mm2=round(foot, 6),
               ground_triangles=int((code == 0).sum()), box_triangles=int(len(Tb)), contact_nodes=contact_nodes)
    rec["contact_nodes"] = contact_nodes
    if abs(floor_area + foot - area_rect) > AREA_TOL * area_rect:
        rec["why"] = ("the floor round the wrapped body could not be laid to the body's footprint (the floor as meshed "
                      f"is {floor_area:.6g} mm2 against {area_rect - foot:.6g} mm2)")
        return BM.FAILED
    return 0


__all__ = ["AREA_TOL", "RULE", "box_round_wall"]
