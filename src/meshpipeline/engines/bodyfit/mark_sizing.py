# Responsibility: FINER, COARSER OR A SIZE ON A FACE PICKED ON THE FINISHED MESH, ON THE HEX-CORE / BODY-FITTED ENGINE (docs/RULES.md VER-mark7): the picked place carried in the plan (plan_marks), the wall's own CAD faces that lie on it found on the first wall mesh (match), and the wall meshed again with the size there - finer or a size by a size that grows back to the wall's own cells at the wall's rate, coarser by a size that grows from the neighbours' cells to the size asked inside the face (sizer) - every other face as it was.
# Boundaries: pure numpy beside gmsh's own calls; it reads the picked places cfd_picked resolved (picked_<n>.stl, metres) and the plan; it chooses no engine and tells nothing itself - the driver's ask lines say what was planned and cfd_requirements' report measures what was built there (CFDREQ-35).
# Collaborates with: engines/bodyfit/driver.py and internal.py (plan_marks), engines/bodyfit/bodyfit_mesh.surface and internal_mesh.surface (match + sizer), engines/cfd_picked (resolve / framed / measure).
"""A SIZE ON A PICKED FACE, ON THE BODY-FITTED ENGINE (VER-mark7).

The engine meshes the wall on the CAD's own faces (gmsh). A face picked on the finished mesh is found among them by
where it lies: the first wall mesh's triangles on a gmsh face are tested against points spread over the picked
triangles; a face whose triangles mostly lie on them is the picked face. The wall is then meshed again with a size
callback on top of the engine's own sizes:

- finer / a size under the face's cells: min(engine size, target + rate x distance to the picked place) - the target on
  the face, growing back to the engine's cells at the wall's own rate (no jump at the face's edge);
- coarser / a size over them: on the picked faces only, max(engine size, min(target, edge size + rate x distance to
  the face's rim)) - the neighbours' cells at the rim, growing to the target inside; MeshSizeMax raised to it.

A relative ask (finer, coarser) is a factor on the cells the face had on the first wall mesh (its median edge), so
"finer" is always finer than it was there and "coarser" always coarser, whatever the curvature had made them.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Mapping

import numpy as np

logger = logging.getLogger(__name__)

RULE = "VER-mark7"
#: the plan's key
PLAN_KEY = "marks"
#: a mark that asks its faces meshed as one surface (gmsh compound), not a size
AS_ONE = "as_one"
#: the most points one picked place is carried by in the plan
MAX_POINTS = 20_000
#: a gmsh face is the picked face when at least this share of its triangles' centres lie on the picked place
COVER_SHARE = 0.6
#: ...within this share of the wall cell of it (the CAD tessellation and the wall mesh differ by their chords)
NEAR_SHARE = 0.25
#: finer / coarser with no factor read
FINER, COARSER = 0.5, 2.0
#: VER-mark13: a wall triangle in a spot's ball is on the picked faces within this many of the picked points' spacing
SPOT_SPACINGS = 3.0


def _mm(m: float) -> str:
    return f"{m * 1000:.3g} mm"


def plan_marks(ask, ws, box_m, wall_m: float) -> list[dict]:
    """VER-mark7 on the plan: every place entry with picked faces resolved (cfd_picked.framed in the staged surface's
    frame) as {id, what, mm, factor, file, pts_m}; each said on the ask's lines (planned; cfd_requirements.report
    measures it on the built mesh). A place not found is told (not_here), never put elsewhere."""
    from meshpipeline.engines import cfd_picked as CP

    out: list[dict] = []
    entries = [e for e in getattr(ask, "local", None) or () if e.get("faces")]
    if not entries:
        return out
    got = CP.framed(ws, box_m)
    for e in entries:
        r = got.get(str(e["id"])) or {}
        where = str(e.get("where") or "the faces you picked")
        t = CP.triangles(ws, r["file"]) if r.get("file") else None
        if t is None or not len(t):
            ask.not_here(e["id"], r.get("gone") or f"{where} could not be found on this model")
            continue
        area = float(r.get("area_m2") or 0.0) or float(
            0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum())
        h = max(math.sqrt(max(area, 1e-30) / MAX_POINTS) * 1.5, float(wall_m) / 8.0)
        pts = CP._samples(t, h)
        while len(pts) > MAX_POINTS:
            h *= 1.5
            pts = CP._samples(t, h)
        what = str(e.get("what") or "finer")
        mm = float(e["mm"]) if what == "size" and e.get("mm") else None
        factor = float(e.get("factor") or (FINER if what == "finer" else COARSER)) if mm is None else None
        out.append({"id": str(e["id"]), "what": what, "mm": mm, "factor": factor, "file": r["file"],
                    "pts_m": np.round(pts, 9).tolist(),
                    # VER-mark13: a spot marked by a click is sized in its ball on the face, not on the whole face
                    **({"spot_m": [float(v) for v in e["spot_m"]]} if e.get("spot_m") else {})})
        if e.get("spot_m"):
            where = f"the spot you marked ({where})" if "spot" not in where else where
        if mm is not None:
            said = f"cells of {mm:g} mm on {where}, growing back to the wall's {_mm(wall_m)} cells around it"
            ask.done(e["id"], said, built_m=mm * 1e-3, picked=r["file"], rule=RULE)
        else:
            said = (f"{what} cells on {where}: {factor:g} times the cells it had, "
                    f"{'growing back to' if what == 'finer' else 'grown from'} the cells around it")
            ask.done(e["id"], said, built_m=factor * float(wall_m), picked=r["file"], rule=RULE,
                     before_m=float(wall_m))
    return out


def layer_marks(ws, first_m) -> list[dict]:
    """VER-mark10 built: the marks (engines/mark_rework's asks of this run) that ask a thinner first layer, as the wall
    stage's layer_marks - {id, ordinal, centre_m, radius_m, factor (of the plan's first layer)}; [] with none (never
    raises: an ask not planned here is still met or told after the mesher)."""
    try:
        from meshpipeline.application.mark_asks import asks_of
        from meshpipeline.engines import mark_rework as MRW
        out = []
        for mk in MRW.read_asks(ws):
            r = float(mk.get("radius_m") or 0.0)
            if r <= 0 or not mk.get("center_m"):
                continue
            for a in asks_of(mk.get("ask")):
                if a.get("kind") != "layers":
                    continue
                f = (float(a["first_factor"]) if a.get("first_factor") else
                     float(a["first_mm"]) * 1e-3 / float(first_m) if a.get("first_mm") and first_m else None)
                if f is not None and 0.0 < f < 1.0:
                    out.append({"id": str(mk.get("local_id") or f"mark_{mk.get('ordinal')}"),
                                "ordinal": mk.get("ordinal"), "centre_m": [float(x) for x in mk["center_m"]],
                                "radius_m": r, "factor": f})
        return out
    except Exception:  # noqa: BLE001
        logger.warning("layer marks not planned", exc_info=True)
        return []


def _tree(pts: np.ndarray):
    try:
        from scipy.spatial import cKDTree
        return cKDTree(pts)
    except ImportError:  # pragma: no cover - scipy is in the image
        return None


def _nearest(tree, pts: np.ndarray, q: np.ndarray) -> np.ndarray:
    if tree is not None:
        return tree.query(q, k=1)[0]
    out = np.empty(len(q))
    for i in range(0, len(q), 2048):
        d = np.linalg.norm(q[i:i + 2048, None, :] - pts[None, :, :], axis=2)
        out[i:i + 2048] = d.min(axis=1)
    return out


def _edges(X: np.ndarray, T: np.ndarray) -> np.ndarray:
    return np.concatenate([np.linalg.norm(X[T[:, a]] - X[T[:, b]], axis=1) for a, b in ((0, 1), (1, 2), (2, 0))])


def match(marks: list[dict], per: Mapping[int, np.ndarray], X: np.ndarray, h_mm: float, *,
          surfaces: set[int] | None = None) -> list[dict]:
    """The gmsh faces each picked place lies on, from the first wall mesh: `per` {surface: triangles (node tags)},
    `X` node coordinates by tag (mm). Returns per mark {id, surfaces, before_mm (median edge on them), target_mm,
    kind ("finer" | "coarser")} - kind from the target against the cells it had. `surfaces`: only these may match
    (the internal route's wall faces)."""
    out: list[dict] = []
    for m in marks or ():
        pts = np.asarray(m.get("pts_m") or [], float).reshape(-1, 3) * 1000.0
        rec = {"id": m.get("id"), "surfaces": [], "what": m.get("what")}
        if not len(pts):
            out.append(rec)
            continue
        tree = _tree(pts)
        tol = max(NEAR_SHARE * float(h_mm), 1e-9)
        if m.get("spot_m"):
            got = _spot_on_wall(m, rec, pts, tree, per, X, tol, surfaces)
            if got is not None:
                out.append(got)
                continue
        hit = []
        for s, T in per.items():
            if surfaces is not None and s not in surfaces:
                continue
            if not len(T):
                continue
            c = X[T].mean(axis=1)
            if float((_nearest(tree, pts, c) <= tol).mean()) >= COVER_SHARE:
                hit.append(int(s))
        rec["surfaces"] = hit
        if hit and m.get("what") == AS_ONE:
            out.append(rec)       # faces meshed as one: the surfaces found are all it needs (compound)
            continue
        if hit:
            T = np.vstack([per[s] for s in hit])
            before = float(np.median(_edges(X, T)))
            rec["before_mm"] = before
            if m.get("mm"):
                target = float(m["mm"])
            else:
                target = float(m.get("factor") or (FINER if m.get("what") == "finer" else COARSER)) * before
            rec["target_mm"] = target
            rec["kind"] = "finer" if target < before else "coarser"
            rec["pts_mm"] = pts
            if m.get("line_m"):
                # A SIZE ALONG AN EDGE: matched on the faces either side, held along the edge's own points only - a
                # band that grows back to the faces' cells at the wall's rate (a coarser ask along an edge leaves it)
                line = np.asarray(m["line_m"], float).reshape(-1, 3) * 1000.0
                rec["pts_mm"] = line
                line_T = np.vstack([per[s] for s in hit])
                near_line = _nearest(_tree(line), line, X[line_T].mean(axis=1)) <= max(2.0 * target, tol)
                if near_line.any():
                    rec["before_mm"] = float(np.median(_edges(X, line_T[near_line])))
                # the size asked along the edge is held there whatever the engine had: finer than the wall's cell it is
                # a band (grown back at the wall's rate); coarser than the edge's own cells, the engine's sharp-edge
                # sizing on that curve stands down (curves_on_lines) - the user's size wins
                rec["kind"] = "finer" if target < float(h_mm) else "kept"
                rec["replaces_edge"] = bool(target > rec["before_mm"])
                out.append(rec)
                continue
            spot = m.get("spot_m")
            if spot:
                # VER-mark13: only the spot - the face's points inside its ball (its centre when none is), and the
                # ball for a coarser ask
                c, r = np.asarray(spot[:3], float) * 1000.0, float(spot[3]) * 1000.0
                inside = pts[np.linalg.norm(pts - c, axis=1) <= r]
                rec["pts_mm"] = inside if len(inside) else c[None, :]
                rec["ball_mm"] = [*c.tolist(), r]
            rim = []
            for s in hit:
                tt = per[s]
                e = np.sort(np.vstack([tt[:, [0, 1]], tt[:, [1, 2]], tt[:, [2, 0]]]), axis=1)
                u, cnt = np.unique(e, axis=0, return_counts=True)
                rim.append(X[np.unique(u[cnt == 1])])
            rec["rim_mm"] = np.vstack(rim) if rim else np.zeros((0, 3))
        out.append(rec)
    return out


def _spacing(pts: np.ndarray, tree) -> float:
    """The picked points' typical spacing (median distance to the nearest other point, on a sample)."""
    if len(pts) < 2 or tree is None:
        return 0.0
    q = pts[:: max(1, len(pts) // 2000)]
    return float(np.median(tree.query(q, k=2)[0][:, 1]))


def _spot_on_wall(m: Mapping, rec: dict, pts: np.ndarray, tree, per: Mapping[int, np.ndarray], X: np.ndarray,
                  tol: float, surfaces: set[int] | None) -> dict | None:
    """VER-mark13 on the wall as meshed: a spot is the wall's own triangles inside its ball that lie on the picked faces
    (within a few of the picked points' spacing), whatever gmsh face they are on. The internal route's wall is one gmsh
    face over many CAD faces, so no gmsh face was "covered" by the picked one and the face test found nothing (the bent
    pipe's spot, 10 Dec). None when no wall triangle is there (the caller then tries the picked faces as a whole)."""
    spot = m["spot_m"]
    c, r = np.asarray(spot[:3], float) * 1000.0, float(spot[3]) * 1000.0
    reach = max(tol, SPOT_SPACINGS * _spacing(pts, tree))
    hit, cents, tris = [], [], []
    for s, T in per.items():
        if (surfaces is not None and s not in surfaces) or not len(T):
            continue
        cen = X[T].mean(axis=1)
        inb = np.linalg.norm(cen - c, axis=1) <= r
        if not inb.any():
            continue
        on = np.zeros(len(T), bool)
        on[inb] = _nearest(tree, pts, cen[inb]) <= reach
        if on.any():
            hit.append(int(s))
            cents.append(cen[on])
            tris.append(T[on])
    if not hit:
        return None
    tt = np.vstack(tris)
    before = float(np.median(_edges(X, tt)))
    target = float(m["mm"]) if m.get("mm") else float(
        m.get("factor") or (FINER if m.get("what") == "finer" else COARSER)) * before
    return {**rec, "surfaces": hit, "before_mm": before, "target_mm": target,
            "kind": "finer" if target < before else "coarser",
            # the spot's own wall triangles, corners and centres: the size is the target on them, grown from them
            "pts_mm": np.vstack([*cents, X[np.unique(tt)]]), "ball_mm": [*c.tolist(), r],
            "rim_mm": np.zeros((0, 3)), "spot": True}


class Sizer:
    """VER-mark7's size callback on top of the engine's own size `lc` (gmsh.model.mesh.setSizeCallback): see the module.
    `inner` - the engine's own callback (the internal route's size law), applied first."""

    def __init__(self, matched: list[dict], rate: float, inner=None):
        self.rate = max(float(rate), 0.05)
        self.inner = inner
        self.fine = [(m["target_mm"], m["pts_mm"], _tree(m["pts_mm"])) for m in matched
                     if m.get("surfaces") and m.get("kind") == "finer"]
        self.coarse: dict[int, tuple[float, np.ndarray, object]] = {}
        #: VER-mark13: a coarser spot - per surface, (target, ball centre, radius): coarser inside the ball only
        self.coarse_ball: dict[int, list[tuple[float, np.ndarray, float]]] = {}
        for m in matched:
            if m.get("surfaces") and m.get("kind") == "coarser" and m.get("ball_mm"):
                b = m["ball_mm"]
                for s in m["surfaces"]:
                    self.coarse_ball.setdefault(int(s), []).append((float(m["target_mm"]), np.asarray(b[:3], float),
                                                                    float(b[3])))
                continue
            if m.get("surfaces") and m.get("kind") == "coarser" and len(m.get("rim_mm", ())):
                rim = np.asarray(m["rim_mm"], float)
                for s in m["surfaces"]:
                    self.coarse[int(s)] = (float(m["target_mm"]), rim, _tree(rim))

        self.all_balls = [b for bs in self.coarse_ball.values() for b in bs]

    @property
    def active(self) -> bool:
        return bool(self.fine or self.coarse or self.coarse_ball)

    def largest(self) -> float:
        return max([t for t, _r, _k in self.coarse.values()]
                   + [t for bs in self.coarse_ball.values() for t, _c, _r in bs], default=0.0)

    def __call__(self, dim, tag, x, y, z, lc):
        lc = float(lc)
        if self.inner is not None:
            lc = float(self.inner(dim, tag, x, y, z, lc))
        q = np.array([[x, y, z]], float)
        for target, pts, tree in self.fine:
            d = float(_nearest(tree, pts, q)[0])
            lc = min(lc, target + self.rate * d)
        if dim == 2 and int(tag) in self.coarse:
            target, rim, tree = self.coarse[int(tag)]
            d = float(_nearest(tree, rim, q)[0])
            lc = max(lc, min(target, lc + self.rate * d))
        # a coarser spot: on its wall faces in the ball, and on the curves in the ball - the wall's triangles are held to
        # the sizes of their curves, so a spot at a rim stayed as fine as its rim (the bent pipe's inlet, 10 Dec)
        balls = self.coarse_ball.get(int(tag), ()) if dim == 2 else self.all_balls if dim < 2 else ()
        for target, c, r in balls:
            inside = r - float(np.linalg.norm(q[0] - c))
            if inside > 0:
                lc = max(lc, min(target, lc + self.rate * inside))
        return lc


def nodes(gmsh) -> np.ndarray:
    """The model's mesh node coordinates by tag (gmsh's units)."""
    ntag, ncoord, _ = gmsh.model.mesh.getNodes()
    X = np.zeros((int(ntag.max()) + 1, 3))
    X[np.asarray(ntag, np.int64)] = np.asarray(ncoord, float).reshape(-1, 3)
    return X


def triangles_of(gmsh, surfaces) -> dict[int, np.ndarray]:
    """{surface: its triangles (node tags)} as meshed."""
    per = {}
    for s in surfaces:
        et, _t, en = gmsh.model.mesh.getElements(2, int(s))
        tt = [np.asarray(en[i], np.int64).reshape(-1, 3) for i, t in enumerate(et) if t == 2]
        per[int(s)] = np.vstack(tt) if tt else np.zeros((0, 3), np.int64)
    return per


def apply(gmsh, spec: Mapping, per: Mapping[int, np.ndarray], h_mm: float, rec: dict, *,
          surfaces: set[int] | None = None, inner=None) -> list[dict]:
    """VER-mark7 in a wall stage: the picked places (spec["marks"]) found on the wall as meshed (`per`), and their sizes
    put on the wall as gmsh's size callback (Sizer, on top of `inner`, the stage's own callback) - MeshSizeMax raised
    to a coarser size asked. Returns the matched places ([] when none lies on the wall's faces: the record says so,
    the wall stays as it was). The caller meshes the wall again."""
    from meshpipeline.engines.bodyfit import edge_sizing as ES
    try:
        X = nodes(gmsh)
        matched = match([m for m in spec.get(PLAN_KEY) or [] if m.get("what") != AS_ONE], per, X, h_mm,
                        surfaces=surfaces)
        sizer = Sizer(matched, ES.EDGE_RATE, inner=inner)
    except Exception as exc:  # noqa: BLE001 - a place not sized keeps the wall as it was, said in the record
        logger.warning("marked faces not sized", exc_info=True)
        rec["marks_why"] = f"the marked faces were not sized ({type(exc).__name__})"
        return []
    rec["marks_found"] = [{"id": m.get("id"), "surfaces": m.get("surfaces"), "before_mm": m.get("before_mm"),
                           "target_mm": m.get("target_mm")} for m in matched]
    if not sizer.active:
        ACTIVE[0] = None
        return []
    if sizer.largest() > 0:
        gmsh.option.setNumber("Mesh.MeshSizeMax", max(float(gmsh.option.getNumber("Mesh.MeshSizeMax")),
                                                      sizer.largest()))
    gmsh.model.mesh.setSizeCallback(sizer)
    ACTIVE[0] = sizer
    return matched


def finest_mm(spec: Mapping, floor: float) -> float:
    """The wall's smallest cell with the engineer's sizes in: the engine's floor, or a size asked finer than it (the
    user's typed size wins over the engine's own minimum)."""
    asked = [float(m["mm"]) for m in spec.get(PLAN_KEY) or [] if m.get("what") == "size" and m.get("mm")]
    return float(min([float(floor), *[a for a in asked if a > 0.0]]))


#: the surfaces whose triangles gmsh put on another member of their compound (this process's wall stage), and the
#: surfaces the model had when the compounds were set (gmsh adds an empty helper surface per compound; never bare)
JOINED: set[int] = set()
BEFORE: set[int] = set()


def compound(gmsh, spec: Mapping, per: Mapping[int, np.ndarray], h_mm: float, rec: dict, *,
             surfaces: set[int] | None = None) -> list[dict]:
    """FACES MESHED AS ONE on the wall (the engineer's mesh_faces_as_one): each AS_ONE mark's gmsh faces found on the
    first wall mesh and set as one compound surface (gmsh.model.mesh.setCompound), so a sliver between them no longer
    forces tiny cells along its curves. Returns the groups set ([] when none has two faces found: the record says so,
    the wall stays as it was). The caller meshes the wall again."""
    asks = [m for m in spec.get(PLAN_KEY) or [] if m.get("what") == AS_ONE]
    if not asks:
        return []
    try:
        found = match(asks, per, nodes(gmsh), h_mm, surfaces=surfaces)
    except Exception as exc:  # noqa: BLE001 - faces not joined keep the wall as it was, said in the record
        logger.warning("faces not set as one", exc_info=True)
        rec["as_one_why"] = f"the faces were not found to mesh as one ({type(exc).__name__})"
        return []
    done = []
    BEFORE.update(int(s) for _d, s in gmsh.model.getEntities(2))
    for g in found:
        tags = sorted({int(s) for s in g.get("surfaces") or []})
        if len(tags) < 2:
            continue
        try:
            gmsh.model.mesh.setCompound(2, tags)
        except Exception:  # noqa: BLE001 - one group gmsh refuses is left as drawn
            logger.warning("compound refused for %s", tags, exc_info=True)
            continue
        done.append({"id": g.get("id"), "surfaces": tags})
        # gmsh puts a compound's triangles on its first surface: the others are covered, never "bare"
        JOINED.update(tags[1:])
    rec["as_one"] = done + [{"id": g.get("id"), "surfaces": list(g.get("surfaces") or []), "not_set": True}
                            for g in found if g.get("id") not in {d["id"] for d in done}]
    return done


def curves_on_lines(gmsh, matched: list[dict]) -> set[int]:
    """The model's curves lying along an edge whose asked size is coarser than its own cells (a band with
    replaces_edge): most of a curve's mesh nodes within half the asked size of the edge's points. The engine's
    sharp-edge size on these stands down, so the band's size holds there."""
    out: set[int] = set()
    lines = [(np.asarray(m["pts_mm"], float), float(m["target_mm"])) for m in matched
             if m.get("replaces_edge") and m.get("kind") == "finer" and len(m.get("pts_mm", ()))]
    if not lines:
        return out
    for _d, c in gmsh.model.getEntities(1):
        try:
            _tags, xyz, _p = gmsh.model.mesh.getNodes(1, c, includeBoundary=True)
        except Exception:  # noqa: BLE001, S112 - a curve with no nodes is left as it is
            continue
        P = np.asarray(xyz, float).reshape(-1, 3)
        if not len(P):
            continue
        for pts, target in lines:
            if float((_nearest(_tree(pts), pts, P) <= 0.5 * target).mean()) >= COVER_SHARE:
                out.add(int(c))
                break
    return out


#: the stage's sizer once set (one stage per process): a stage that sets its own callback again (the internal wall's
#: gate pass) keeps the marked sizes on top of it (over)
ACTIVE: list = [None]


def over(cb):
    """`cb` with the stage's marked sizes on top (cb itself when none were set)."""
    s = ACTIVE[0]
    if s is None:
        return cb
    import copy
    t = copy.copy(s)
    t.inner = cb
    return t


def built(matched: list[dict], per: Mapping[int, np.ndarray], X: np.ndarray) -> list[dict]:
    """The record of each picked place on the wall meshed again: its faces, the cells before and the cells built
    there (median edge, mm) - the stage's own measure, beside the report's on the finished mesh."""
    out = []
    for m in matched:
        r = {k: m.get(k) for k in ("id", "what", "surfaces", "before_mm", "target_mm", "kind")}
        hit = [s for s in m.get("surfaces") or () if s in per and len(per[s])]
        if hit:
            T = np.vstack([per[s] for s in hit])
            if m.get("line_m") and len(m.get("pts_mm", ())) and m.get("target_mm"):
                # a band along an edge is measured along the edge: the triangles within its own size of the line
                pts = np.asarray(m["pts_mm"], float)
                near = _nearest(_tree(pts), pts, X[T].mean(axis=1)) <= float(m["target_mm"])
                T = T[near] if near.any() else T
            r["built_mm"] = float(np.median(_edges(X, T)))
        else:
            r["why"] = "the place was not found on the wall's faces"
        out.append(r)
    return out


__all__ = ["COVER_SHARE", "FINER", "COARSER", "MAX_POINTS", "NEAR_SHARE", "PLAN_KEY", "RULE", "Sizer", "built",
           "match", "plan_marks"]
