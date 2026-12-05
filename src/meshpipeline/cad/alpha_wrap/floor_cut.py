# Responsibility: LAD-cfd-tmp14 - a wrapped body standing on the ground: its closed skin cut at the floor plane, the
# footprint closed by a flat cap through the remesh and the gate, the contact row sized, and the wall handed on open
# along the contact with its rim exactly in the floor.
# Owns: the plane cut, the pockets of air the body and the floor close off, the footprint caps, the contact row's size,
# the split after the gate, and the record and the told line.
# Boundaries: millimetres; triangles only (gmsh only to triangulate flat regions); it lays no box and picks no engine.
# Collaborates with: cad/alpha_wrap/stage.py (run_wrap_wall(floor=...)), engines/bodyfit/wrap_floor.py (the box round
# the cut wall), engines/ground_contact.py (where the floor goes and the angle rule), engines/bodyfit/hexcore_band.py
# (the rim loops).
"""LAD-cfd-tmp14: THE FLOOR CUT ON A WRAPPED BODY.

The plan lays the floor where engines/ground_contact puts it: at the lowest point of a body whose sides rise steeply
from the ground, a little into one that curls down onto it (a wheel), so the body crosses the floor at a real angle
(MIN_CONTACT_ANGLE_DEG) and the thin wedge of air at a contact becomes a small flat contact patch. The wrap knows no
floor: it wraps the whole body. Its closed skin is cut at that plane (the triangles across it split along it, the part
under it dropped), and the footprint the cut opens is closed by a flat cap lying in the floor (patch CAP). The capped
skin goes through the projection (the cap and the contact held), the sized remesh (mmgs keeps the edge between the
patches, so the contact stays a line of mesh edges) and the gate as any closed wall; then the cap is taken off and the
wall is handed on open along the contact, every rim point exactly in the floor - where the layers end and the floor's
own triangles join it.

THE CONTACT ROW: the wall's cells along the contact are the wall cell times the sine of the angle the wall meets the
floor at (90 degrees and over: the wall cell; a 25-degree wedge of air: 0.42 of it - a cell in the wedge keeps its
height to its width), never finer than the plan's sharp-edge floor, and graded away from the contact as the rest of the
wall is.

A POCKET (LAD-cfd-28 on the wrap): a piece of the cut skin that closes, with the floor, a space facing into itself (an
upturned cup standing on the ground) holds air no flow reaches: it is left out, with anything standing inside it, and
said with its volume and place.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

RULE = "LAD-cfd-tmp14"
#: the cap's patch number through the remesh (0 is the wall)
CAP = 1
#: points within this share of the skin's size of the floor are put on it before the cut (no sliver of the wrap's own
#: faceting along the contact)
SNAP_SHARE = 1e-7
#: engines/bodyfit/prism_layers._on_floor's tolerance (a node this near the floor, against the wall's size, is on it):
#: every wall point off the contact is kept at least LIFT_TOLS of them above the floor
ON_FLOOR_SHARE = 1e-6
LIFT_TOLS = 4.0
#: the projection back onto the file may at most halve a point's height over the floor (a point by the contact never
#: goes through it)
KEEP_HEIGHT_SHARE = 0.5
#: the contact row's angle is read past this length of its shallowest stretch (the tessellation's own noise), as a
#: share of the wall cell
ANGLE_NOISE_CELLS = 1.0
#: the cap's cells grow away from its rim by this much per mm (a smooth grading from the rim's segments to the cell)
FILL_GROWTH = 0.3
#: WALL-tmp26, A MESSY CONTACT IS MENDED, NEVER A STOP: when the skin cut at the floor touches itself along it (its rim
#: is not simple loops - two feet meeting at a point, a face lying in the floor), it is cut again this much higher (shares
#: of the wall cell, in turn) - a plane just over the floor crosses the closed skin in simple loops - and the cut rim is
#: put back down onto the floor at the end, so the wall still stands on it; said with the height. A wall whose rim
#: touches itself after its clean-up has each touching point split, one point per piece of wall meeting there, each
#: moved PINCH_NUDGE of the way towards its own rim neighbours in the floor; counted and said. Lab: a batch-001 rocket
#: on the ground, its coarser retry stopped on "the contact with the floor is not simple loops" (5 Dec)
RULE_CONTACT = "WALL-tmp26"
LIFT_CELLS = (0.01, 0.03, 0.1)
PINCH_NUDGE = 0.25


class FloorCutRefused(ValueError):
    """The wrapped wall could not be cut cleanly at the floor; `words` say why."""

    def __init__(self, words: str, record: dict | None = None) -> None:
        super().__init__(words)
        self.words = words
        self.record = record or {}


@dataclass(frozen=True)
class Floor:
    """The floor plane: the axis across it, its place (mm) and +1 when the air is on its + side."""
    axis: int
    at: float
    up: int

    @classmethod
    def of(cls, f) -> Floor | None:
        """From engines/bodyfit/bodyfit_mesh.floor_mm's (axis, place mm, up) - None stays None."""
        if f is None:
            return None
        return cls(int(f[0]), float(f[1]), 1 if int(f[2]) >= 0 else -1)

    def height(self, P) -> np.ndarray:
        """How far each point lies above the floor (negative under it)."""
        return (np.asarray(P, float)[..., self.axis] - self.at) * self.up

    def up_vec(self) -> np.ndarray:
        v = np.zeros(3)
        v[self.axis] = float(self.up)
        return v

    def put_on(self, V: np.ndarray, idx) -> None:
        V[idx, self.axis] = self.at


def cut(V: np.ndarray, F: np.ndarray, floor: Floor, *, tol: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(points, triangles, the input triangle each came from): the part of the surface (V, F) on the air's side of the
    floor. A triangle across the floor is cut along it, the point on each crossed edge shared by the two triangles
    there (a closed surface stays closed but for its rim in the floor); one lying in the floor is dropped. Points within
    `tol` of the plane are put on it first."""
    V = np.asarray(V, float).copy()
    F = np.asarray(F, np.int64).reshape(-1, 3)
    d = floor.height(V)
    on = np.abs(d) <= tol
    d[on] = 0.0
    floor.put_on(V, on)
    s = np.sign(d).astype(np.int64)
    sf = s[F]
    whole = (sf >= 0).all(axis=1) & (sf > 0).any(axis=1)
    across = (sf > 0).any(axis=1) & (sf < 0).any(axis=1)
    n0 = len(V)
    key: dict[tuple[int, int], int] = {}
    new: list[np.ndarray] = []

    def point(a: int, b: int) -> int:
        k = (a, b) if a < b else (b, a)
        i = key.get(k)
        if i is None:
            t = d[a] / (d[a] - d[b])
            p = V[a] + t * (V[b] - V[a])
            p[floor.axis] = floor.at
            i = n0 + len(new)
            new.append(p)
            key[k] = i
        return i
    tris: list[tuple[int, int, int]] = []
    par: list[int] = []
    for fi in np.flatnonzero(across).tolist():
        f = F[fi].tolist()
        poly: list[int] = []
        for j in range(3):
            a, b = f[j], f[(j + 1) % 3]
            if s[a] >= 0:
                poly.append(a)
            if s[a] * s[b] < 0:
                poly.append(point(a, b))
        for j in range(1, len(poly) - 1):
            tris.append((poly[0], poly[j], poly[j + 1]))
            par.append(fi)
    Vn = np.vstack([V, np.asarray(new, float).reshape(-1, 3)])
    Fn = np.vstack([F[whole], np.asarray(tris, np.int64).reshape(-1, 3)])
    parent = np.concatenate([np.flatnonzero(whole), np.asarray(par, np.int64)])
    # a fan over a cut polygon whose points meet has no area
    a2 = np.linalg.norm(np.cross(Vn[Fn[:, 1]] - Vn[Fn[:, 0]], Vn[Fn[:, 2]] - Vn[Fn[:, 0]]), axis=1)
    ok = a2 > 0.0
    Fn, parent = Fn[ok], parent[ok]
    used, inv = np.unique(Fn, return_inverse=True)
    return Vn[used], inv.reshape(-1, 3).astype(np.int64), parent


def _ray_inside(p: np.ndarray, tri: np.ndarray) -> bool:
    from meshpipeline.engines.bodyfit.bodyfit_mesh import _ray_parity
    return _ray_parity(np.asarray(p, float), np.asarray(tri, float))


def drop_pockets(V: np.ndarray, F: np.ndarray, floor: Floor) -> tuple[np.ndarray, np.ndarray, list[dict]]:
    """(points, triangles, the pockets left out): the pieces of the cut skin that close, with the floor, a space facing
    into itself - signed volume against a point in the floor, negative (an upturned cup's inside, cut free of its
    outside at the rim) - and any piece standing inside one. Each pocket: its volume (mm3) and its middle (mm)."""
    from meshpipeline.cad.alpha_wrap.mesh_ops import pieces
    if not len(F):
        return V, F, []
    lab = pieces(F, len(V))
    o = V.mean(axis=0)
    o[floor.axis] = floor.at
    X = V - o
    v6 = np.einsum("ij,ij->i", X[F[:, 0]], np.cross(X[F[:, 1]], X[F[:, 2]]))
    k = int(lab.max()) + 1
    vol = np.bincount(lab, weights=v6, minlength=k) / 6.0
    voids = [c for c in range(k) if (lab == c).any() and vol[c] < 0]
    if not voids:
        return V, F, []
    drop = set(voids)
    # the pocket closed by its mirror in the floor: a point above the floor inside it is inside the pair
    mirror = np.diag([1.0, 1.0, 1.0])
    mirror[floor.axis, floor.axis] = -1.0
    shells = {}
    for c in voids:
        t = X[F[lab == c]]
        shells[c] = np.vstack([t, (t @ mirror)[:, ::-1]])
    for c in range(k):
        if c in drop or not (lab == c).any():
            continue
        p = X[F[lab == c][0, 0]]
        if any(_ray_inside(p, shells[v]) for v in voids):
            drop.add(c)
    pockets = []
    for c in voids:
        sel = lab == c
        w = v6[sel]
        cen = (X[F[sel]].sum(axis=1) / 4.0 * w[:, None]).sum(axis=0) / float(w.sum()) + o
        pockets.append({"volume_mm3": round(float(-vol[c]), 3), "at_mm": [round(float(x), 3) for x in cen]})
    keep = ~np.isin(lab, list(drop))
    Fk = F[keep]
    used, inv = np.unique(Fk, return_inverse=True)
    return V[used], inv.reshape(-1, 3).astype(np.int64), pockets


def rim_loops(F: np.ndarray) -> list[np.ndarray]:
    """The closed loops of point ids along the open rim of F (ValueError on a rim that is not simple loops)."""
    from meshpipeline.engines.bodyfit.hexcore_band import boundary_edges, chain_loops
    E = boundary_edges(F)
    return chain_loops(E) if len(E) else []


def plane_fill(X: np.ndarray, loops: list[np.ndarray], regions: list[tuple[int, list[int]]], *,
               h: float) -> tuple[np.ndarray, np.ndarray]:
    """The flat regions bounded by `loops` (point ids into X, all in one plane; `regions` [(outer loop, [hole loops])])
    triangulated by gmsh with no new point on any loop - each loop segment one mesh edge, each loop point X's own -
    and cells growing from the loops' segments to `h` inside. Returns (the new points (m, 3), triangles into X followed
    by the new points)."""
    import gmsh
    from scipy.spatial import cKDTree
    started = not gmsh.isInitialized()
    saved: dict[str, float] = {}
    opts = ("Mesh.MeshSizeMax", "Mesh.MeshSizeMin", "Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints",
            "Mesh.MeshSizeFromCurvature", "Mesh.Algorithm")
    if started:
        gmsh.initialize(interruptible=False)
        gmsh.option.setNumber("General.Terminal", 0)
        cur = ""
    else:
        cur = gmsh.model.getCurrent()
        saved = {o: gmsh.option.getNumber(o) for o in opts}
    rim = np.unique(np.concatenate(loops))
    span = float(np.ptp(X[rim], axis=0).max()) or 1.0
    gmsh.model.add("plane_fill")
    try:
        g = gmsh.model.geo
        pt_of: dict[int, int] = {}
        for lp in loops:
            seg = np.linalg.norm(X[lp] - X[np.roll(lp, -1)], axis=1)
            near = 0.5 * (seg + np.roll(seg, 1))
            for tag, hh in zip(lp.tolist(), near.tolist(), strict=True):
                if tag not in pt_of:
                    pt_of[tag] = g.addPoint(*X[tag].tolist(), min(hh, h))
        curve_loops, lines = [], []
        for lp in loops:
            ls = [g.addLine(pt_of[a], pt_of[b]) for a, b in zip(lp.tolist(), np.roll(lp, -1).tolist(), strict=True)]
            lines += ls
            curve_loops.append(g.addCurveLoop(ls))
        for outer, holes in regions:
            g.addPlaneSurface([curve_loops[outer]] + [curve_loops[q] for q in holes])
        g.synchronize()
        for ln in lines:
            gmsh.model.mesh.setTransfiniteCurve(ln, 2)
        # the cells grow from the rim's own segments at FILL_GROWTH per mm of distance up to h: never the rim's size
        # carried over the whole region (a wrap's rim is a fraction of a millimetre: millions of cap triangles)
        segs = np.concatenate([np.linalg.norm(X[lp] - X[np.roll(lp, -1)], axis=1) for lp in loops])
        s0 = float(np.median(segs)) if len(segs) else float(h)
        fd = gmsh.model.mesh.field.add("Distance")
        gmsh.model.mesh.field.setNumbers(fd, "CurvesList", lines)
        gmsh.model.mesh.field.setNumber(fd, "Sampling", 2)
        fm = gmsh.model.mesh.field.add("MathEval")
        gmsh.model.mesh.field.setString(fm, "F", f"Min({float(h):.9g}, {s0:.9g} + {FILL_GROWTH:g} * F{fd})")
        gmsh.model.mesh.field.setAsBackgroundMesh(fm)
        gmsh.option.setNumber("Mesh.MeshSizeMax", float(h))
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.0)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.model.mesh.generate(2)
        ft, fx, _p = gmsh.model.mesh.getNodes()
        T = []
        for _dim, sf in gmsh.model.getEntities(2):
            et, _e, en = gmsh.model.mesh.getElements(2, sf)
            T += [c.astype(np.int64).reshape(-1, 3) for k, c in zip(et, en, strict=True) if int(k) == 2]
    finally:
        gmsh.model.remove()
        if started:
            gmsh.finalize()
        else:
            for o, v in saved.items():
                gmsh.option.setNumber(o, v)
            if cur:
                gmsh.model.setCurrent(cur)
    fx = np.asarray(fx, float).reshape(-1, 3)
    ft = np.asarray(ft, np.int64)
    Tm = np.vstack(T) if T else np.zeros((0, 3), np.int64)
    d, k = cKDTree(X[rim]).query(fx, k=1)
    on_rim = d <= 1e-9 * span
    idx = np.empty(len(ft), np.int64)
    idx[on_rim] = rim[k[on_rim]]
    idx[~on_rim] = len(X) + np.arange(int((~on_rim).sum()))
    of_tag = np.full(int(ft.max()) + 1 if len(ft) else 1, -1, np.int64)
    of_tag[ft] = idx
    return fx[~on_rim], of_tag[Tm]


def cap(V: np.ndarray, F: np.ndarray, floor: Floor, *, h: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict]:
    """(points, triangles, patch per triangle (0 the wall, CAP the cap), record): the cut skin closed by flat caps over
    its footprint in the floor (the regions its contact loops bound on the body's side, by the even-odd rule), facing
    out of the body (into the ground)."""
    from meshpipeline.engines.bodyfit.hexcore_band import nest_loops
    try:
        loops = rim_loops(F)
    except ValueError as exc:
        raise FloorCutRefused("the wrapped surface's contact with the floor is not a set of simple loops "
                              "(it touches itself along the floor)", {"rule": RULE, "why": str(exc)}) from exc
    rec: dict = {"contact_loops": len(loops)}
    if not loops:
        return V, F, np.zeros(len(F), np.int64), rec
    rim = np.unique(np.concatenate(loops))
    if np.abs(floor.height(V[rim])).max() > 0.0:
        raise FloorCutRefused("the wrapped surface's open rim does not lie in the floor", {"rule": RULE})
    keep = [d for d in range(3) if d != floor.axis]
    regions = nest_loops([V[lp][:, keep] for lp in loops])
    Xn, T = plane_fill(V, loops, regions, h=h)
    V2 = np.vstack([V, Xn])
    floor.put_on(V2, np.arange(len(V), len(V2)))
    n = np.cross(V2[T[:, 1]] - V2[T[:, 0]], V2[T[:, 2]] - V2[T[:, 0]])
    up = n @ floor.up_vec() > 0
    T[up] = T[up][:, ::-1]
    rec.update(cap_triangles=int(len(T)), footprint_mm2=round(float(0.5 * np.linalg.norm(n, axis=1).sum()), 4))
    return V2, np.vstack([F, T]), np.concatenate([np.zeros(len(F), np.int64), np.full(len(T), CAP, np.int64)]), rec


def lifted(floor: Floor, mm: float) -> Floor:
    """WALL-tmp26: the floor plane moved `mm` up into the air."""
    return Floor(floor.axis, floor.at + floor.up * float(mm), floor.up)


def cut_and_cap(Vc: np.ndarray, Fc: np.ndarray, Ws: np.ndarray, WsF: np.ndarray, floor: Floor, *, h: float,
                tol: float) -> tuple[Floor, tuple, tuple, list[dict], dict]:
    """LAD-cfd-tmp14's cut and cap with WALL-tmp26's mend: (the floor the cut was made at, the file's faces cut (V, F,
    parent), the capped skin (V, F, patch), the pockets, the record). The cut at the floor first; when its rim is not
    simple loops, again at each LIFT_CELLS share of the wall cell `h` higher (the record's "lifted_mm"). Raises
    FloorCutRefused only when no height gives simple loops."""
    tries: list[dict] = []
    last: FloorCutRefused | None = None
    for share in (0.0, *LIFT_CELLS):
        fl = lifted(floor, share * float(h)) if share else floor
        Vk, Fk, _par = cut(Ws, WsF, fl, tol=tol)
        Vk, Fk, pockets = drop_pockets(Vk, Fk, fl)
        try:
            Wc, WcF, lab, crec = cap(Vk, Fk, fl, h=h)
        except FloorCutRefused as exc:
            last = exc
            tries.append({"lift_mm": round(share * float(h), 6), "why": exc.words})
            continue
        Vs, Fs, par = cut(Vc, Fc, fl, tol=tol)
        if share:
            crec = {**crec, "lifted_mm": round(share * float(h), 6), "contact_rule": RULE_CONTACT, "lift_tries": tries}
        return fl, (Vs, Fs, par), (Wc, WcF, lab), pockets, crec
    assert last is not None
    raise FloorCutRefused(last.words, {**last.record, "lift_tries": tries})


def put_down(W: np.ndarray, WF: np.ndarray, cut_at: Floor, floor: Floor) -> np.ndarray:
    """WALL-tmp26: the open wall cut at the lifted plane `cut_at` with its rim put back down onto `floor` (the rim's
    points only; every other point is already above the lifted plane)."""
    from meshpipeline.engines.bodyfit.hexcore_band import boundary_edges
    W = np.asarray(W, float).copy()
    E = boundary_edges(np.asarray(WF, np.int64))
    if len(E):
        floor.put_on(W, np.unique(np.asarray(E).ravel()))
    return W


def _root(parent: dict[int, int], x: int) -> int:
    while parent[x] != x:
        parent[x] = parent[parent[x]]
        x = parent[x]
    return x


def split_pinches(W: np.ndarray, WF: np.ndarray, floor: Floor) -> tuple[np.ndarray, np.ndarray, int]:
    """WALL-tmp26: (points, triangles, points split) - every rim point of the open wall where more than one piece of
    wall meets (more than two rim edges) split into one point per piece, each moved PINCH_NUDGE of the way in the floor
    towards the middle of its own two rim neighbours, so the rim runs in simple loops."""
    from meshpipeline.engines.bodyfit.hexcore_band import boundary_edges
    W = np.asarray(W, float).copy()
    F = np.asarray(WF, np.int64).copy()
    E = np.asarray(boundary_edges(F), np.int64).reshape(-1, 2)
    if not len(E):
        return W, F, 0
    deg = np.bincount(E.ravel(), minlength=len(W))
    pinch = np.flatnonzero(deg > 2)
    rim_set = {(int(min(a, b)), int(max(a, b))) for a, b in E.tolist()}
    new_pts: list[np.ndarray] = []
    split = 0
    for v in pinch.tolist():
        tris = np.flatnonzero((F == v).any(axis=1))
        # the pieces of wall at v: its triangles joined across their shared edges from v that are not rim edges
        parent = {int(t): int(t) for t in tris}
        by_other: dict[int, list[int]] = {}
        for t in tris.tolist():
            for w in F[t].tolist():
                if w != v:
                    by_other.setdefault(int(w), []).append(int(t))
        for w, ts in by_other.items():
            if len(ts) == 2 and (min(v, w), max(v, w)) not in rim_set:
                parent[_root(parent, ts[0])] = _root(parent, ts[1])
        fans: dict[int, list[int]] = {}
        for t in tris.tolist():
            fans.setdefault(_root(parent, int(t)), []).append(int(t))
        if len(fans) < 2:
            continue
        split += 1
        for k, ts in enumerate(sorted(fans.values(), key=min)):
            nb = [w for w, tw in by_other.items() if (min(v, w), max(v, w)) in rim_set and set(tw) & set(ts)]
            to = W[nb].mean(axis=0) if nb else W[v]
            p = W[v] + PINCH_NUDGE * (to - W[v])
            p[floor.axis] = floor.at
            if k == 0:
                W[v] = p
                continue
            i = len(W) + len(new_pts)
            new_pts.append(p)
            for t in ts:
                F[t][F[t] == v] = i
    if new_pts:
        W = np.vstack([W, np.asarray(new_pts, float)])
    return W, F, split


def contact_angles(V: np.ndarray, F: np.ndarray, floor: Floor) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Along the open rim of the wall (V, F): (the rim edges (k, 2), their lengths, the angle in degrees the wall meets
    the floor at across each, measured in the air - 90 for a wall standing straight up, near 0 for one curling down
    onto the floor, over 90 where the body widens towards it; engines/ground_contact's measure)."""
    F = np.asarray(F, np.int64)
    if not len(F):
        return np.zeros((0, 2), np.int64), np.zeros(0), np.zeros(0)
    e = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    fid = np.tile(np.arange(len(F)), 3)
    k = np.sort(e, axis=1)
    _u, inv, cnt = np.unique(k, axis=0, return_inverse=True, return_counts=True)
    one = cnt[inv.ravel()] == 1
    E, owner = e[one], fid[one]
    n = np.cross(V[F[owner, 1]] - V[F[owner, 0]], V[F[owner, 2]] - V[F[owner, 0]])
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    ang = np.degrees(np.arccos(np.clip(-(n @ floor.up_vec()), -1.0, 1.0)))
    return E, np.linalg.norm(V[E[:, 1]] - V[E[:, 0]], axis=1), ang


def contact_sizes(V: np.ndarray, F: np.ndarray, floor: Floor, *, hmax: float, hmin: float) -> tuple[np.ndarray, np.ndarray]:
    """(the rim points of the wall (V, F), the contact row's size at each): the wall cell times the sine of the angle
    the wall meets the floor at there (the shallowest of its two rim edges; 90 and over read as 90), never under the
    sharp-edge floor hmax / EDGE_FLOOR_DIV (nor hmin)."""
    from meshpipeline.engines.bodyfit.edge_sizing import EDGE_FLOOR_DIV
    E, _L, ang = contact_angles(V, F, floor)
    if not len(E):
        return np.zeros(0, np.int64), np.zeros(0)
    a = np.full(len(V), 90.0)
    np.minimum.at(a, E[:, 0], ang)
    np.minimum.at(a, E[:, 1], ang)
    pts = np.unique(E.ravel())
    s = hmax * np.sin(np.radians(np.clip(a[pts], 0.0, 90.0)))
    return pts, np.clip(s, max(hmin, hmax / EDGE_FLOOR_DIV), hmax)


def wall_sizes(V: np.ndarray, F: np.ndarray, lab: np.ndarray, floor: Floor, *, hmax: float, hmin: float,
               thin_floor: float, budget: int) -> tuple[np.ndarray, dict]:
    """(size per point, record) for the capped skin: the wall's own measured field (WRAP-4's, read on the wall alone -
    the cap is no edge and no thickness of the body), the contact row (contact_sizes) at the rim, the cap's inside at
    the wall cell, all graded as WRAP-4 grades."""
    from meshpipeline.cad.alpha_wrap import remesh as RM
    wall = np.asarray(lab) == 0
    Fw = F[wall]
    used, inv = np.unique(Fw, return_inverse=True)
    Fw_l = inv.reshape(-1, 3)
    sv_w, _lim, srec = RM.size_field(V[used], Fw_l, hmax=hmax, hmin=hmin, thin_floor=thin_floor, budget=budget)
    sv = np.full(len(V), float(hmax))
    sv[used] = sv_w
    pts, sc = contact_sizes(V[used], Fw_l, floor, hmax=hmax, hmin=hmin)
    if len(pts):
        g = used[pts]
        sv[g] = np.minimum(sv[g], sc)
    sv = RM.grade_sizes(V, F, sv)
    rec = {"rule": RULE, "contact_points": int(len(pts)),
           "contact_size_p5_p50_mm": ([round(float(np.percentile(sc, q)), 5) for q in (5, 50)] if len(pts) else None),
           "wall_field": {k: srec.get(k) for k in ("area_by_reason", "estimate_after_budget", "size_p1_p50_p99_mm")}}
    return np.clip(sv, hmin, hmax), rec


def relabel(V0: np.ndarray, F0: np.ndarray, L0: np.ndarray, V1: np.ndarray, F1: np.ndarray, floor: Floor, *,
            tol: float) -> np.ndarray:
    """The patch of each face of the gated skin (V1, F1): the nearest face's before the gate (by centre), then by the
    floor itself - a face lying in it (every corner within `tol`) facing out of the body is the cap, a face reaching
    off it is the wall."""
    from scipy.spatial import cKDTree
    if len(F0) == len(F1) and np.array_equal(F0, F1):
        L = np.asarray(L0).copy()
    else:
        _d, j = cKDTree(V0[F0].mean(axis=1)).query(V1[F1].mean(axis=1))
        L = np.asarray(L0)[j].copy()
    h = np.abs(floor.height(V1[F1])).max(axis=1)
    n = np.cross(V1[F1[:, 1]] - V1[F1[:, 0]], V1[F1[:, 2]] - V1[F1[:, 0]])
    flat_down = (h <= tol) & (n @ floor.up_vec() < 0)
    L[flat_down] = CAP
    L[h > tol] = 0
    return L


def _floor_tol(V: np.ndarray) -> float:
    return ON_FLOOR_SHARE * max(float(np.ptp(V, axis=0).max()), float(np.abs(V).max()), 1e-30)


def settle(V: np.ndarray, F: np.ndarray, lab: np.ndarray, floor: Floor) -> tuple[np.ndarray, dict]:
    """(points, record) of the capped skin after the remesh or the gate: the cap's points put exactly in the floor,
    every other point kept at least LIFT_TOLS of prism_layers' floor tolerance above it (a wall point there would
    read as on the floor)."""
    V = np.asarray(V, float).copy()
    F = np.asarray(F, np.int64)
    on = np.zeros(len(V), bool)
    on[F[np.asarray(lab) == CAP].ravel()] = True
    tol = _floor_tol(V)
    snap = np.abs(floor.height(V[on]))
    floor.put_on(V, on)
    hv = floor.height(V)
    low = ~on & (hv < LIFT_TOLS * tol)
    rec: dict = {"cap_points_snapped_max_mm": round(float(snap.max()) if len(snap) else 0.0, 9),
                 "points_lifted": int(low.sum())}
    if low.any():
        rec["lift_max_mm"] = round(float((LIFT_TOLS * tol - hv[low]).max()), 9)
        V[low, floor.axis] = floor.at + floor.up * LIFT_TOLS * tol
    return V, rec


def open_wall(V: np.ndarray, F: np.ndarray, lab: np.ndarray, floor: Floor) -> tuple[np.ndarray, np.ndarray, dict]:
    """(the wall's points, its triangles, record): the cap taken off the settled skin, and the wall checked - its open
    rim lies in the floor and runs in simple loops, no wall triangle lies in the floor. Raises FloorCutRefused (with
    words) when it does not."""
    F = np.asarray(F, np.int64)
    Fw = F[np.asarray(lab) != CAP]
    used, inv = np.unique(Fw, return_inverse=True)
    W, WF = np.asarray(V, float)[used], inv.reshape(-1, 3).astype(np.int64)
    tol = _floor_tol(W)
    rec: dict = {"rule": RULE}
    flat = (np.abs(floor.height(W[WF])) <= tol).all(axis=1)
    if flat.any():
        raise FloorCutRefused(f"{int(flat.sum())} faces of the wrapped wall lie flat on the floor after its clean-up",
                              {**rec, "flat_wall_faces": int(flat.sum())})
    try:
        loops = rim_loops(WF)
    except ValueError:
        # WALL-tmp26: the points where pieces of the wall touch along the floor split, one per piece
        W, WF, n = split_pinches(W, WF, floor)
        rec.update(contact_rule=RULE_CONTACT, pinches_split=n)
        try:
            loops = rim_loops(WF)
        except ValueError as exc:
            raise FloorCutRefused("the wrapped wall's contact with the floor is not a set of simple loops after its "
                                  "clean-up", {**rec, "why": str(exc)}) from exc
    if loops:
        rim = np.unique(np.concatenate(loops))
        off = np.abs(floor.height(W[rim])) > tol
        if off.any():
            raise FloorCutRefused("the wrapped wall's open rim does not lie in the floor", {**rec, "off_floor": int(off.sum())})
    rec["contact_loops"] = len(loops)
    return W, WF, rec


def summary(V: np.ndarray, F: np.ndarray, floor: Floor, *, hmax: float) -> dict:
    """The contact as built (the wall after the split): its length, loops, the shallowest angle the wall meets the floor
    at past the noise (ANGLE_NOISE_CELLS wall cells of the shallowest stretch), and how much of it is under
    engines/ground_contact's MIN_CONTACT_ANGLE_DEG."""
    from meshpipeline.engines.ground_contact import MIN_CONTACT_ANGLE_DEG
    E, L, ang = contact_angles(V, F, floor)
    if not len(E):
        return {"contact_mm": 0.0}
    o = np.argsort(ang)
    k = int(np.searchsorted(np.cumsum(L[o]), ANGLE_NOISE_CELLS * hmax, side="right"))
    shallow = float(ang[o][min(k, len(o) - 1)])
    return {"contact_mm": round(float(L.sum()), 3), "contact_edges": int(len(E)),
            "angle_shallowest_deg": round(shallow, 2),
            "angle_p50_deg": round(float(np.percentile(ang, 50)), 2),
            "under_min_angle_mm": round(float(L[ang < MIN_CONTACT_ANGLE_DEG].sum()), 3),
            "min_angle_deg": MIN_CONTACT_ANGLE_DEG}


def words(rec: dict) -> str:
    """The told line: the mesh's wall cut along the floor, the contact it meets the ground along, how steeply, and any
    pocket of air left out (said the same for a wrapped wall and a clean file's own, LAD-cfd-tmp15)."""
    from meshpipeline.cad.alpha_wrap.words import _mm
    c = rec.get("contact") or {}
    if not float(c.get("contact_mm") or 0.0):
        return ("The part stands on the ground, but the mesh's wall does not reach the floor, so it stands free of the "
                "ground.")
    s = (f"The part stands on the ground: the mesh's wall was cut along the floor, and it meets the ground "
         f"along {_mm(c['contact_mm'])} of contact")
    if c.get("angle_shallowest_deg") is not None:
        s += f", at {float(c['angle_shallowest_deg']):.0f} degrees where it meets it most shallowly"
    s += "."
    under = float(c.get("under_min_angle_mm") or 0.0)
    if under > 0.0:
        s += (f" Along {_mm(under)} of it the wall meets the floor at under {float(c['min_angle_deg']):.0f} degrees; "
              "the cells there are made smaller to fit the thin wedge of air.")
    if float(rec.get("lifted_mm") or 0.0) > 0.0:
        s += (f" Its contact with the floor touched itself, so the wall was cut {_mm(rec['lifted_mm'])} above the floor "
              "and set down on it.")
    if int(rec.get("pinches_split") or 0):
        n = int(rec["pinches_split"])
        s += (f" At {n:,} point{'s' if n != 1 else ''} where pieces of the wall met on the floor, each piece was given "
              "its own point.")
    pk = rec.get("pockets") or []
    if pk:
        each = "; ".join(f"{p['volume_mm3']:,.0f} mm3 at ({p['at_mm'][0]:.1f}, {p['at_mm'][1]:.1f}, "
                         f"{p['at_mm'][2]:.1f})" for p in pk[:3])
        s += (f" {'A pocket' if len(pk) == 1 else f'{len(pk)} pockets'} of air under the part, closed off by it and the "
              f"ground, {'was' if len(pk) == 1 else 'were'} left out: {each}.")
    return s


__all__ = ["CAP", "RULE", "RULE_CONTACT", "Floor", "FloorCutRefused", "cap", "contact_angles", "contact_sizes", "cut",
           "cut_and_cap", "drop_pockets", "lifted", "open_wall", "plane_fill", "put_down", "relabel", "rim_loops",
           "settle", "split_pinches", "summary", "wall_sizes", "words"]
