"""LAD-fea-19, MEND, NEVER REDO: a mesh that is valid but for a few flat or inside-out tetrahedra is mended
where they are, never thrown away for a whole new pass. LAD-fea-20 (mend_shapes, further down): a valid but
STRETCHED element (past the aspect or dihedral limits) is reshaped where it is the same way - nodes inside moved,
nodes on the surface slid along their CAD face or curve, the few elements round it filled again - and one the CAD
itself forces (standing on a CAD face far narrower than the elements there) is set aside and named instead.

A pass (gmsh's or fTetWild's) can come back with a handful of elements of no volume (SICN under the record's
floor, DEGENERATE_SICN) among a million good ones - fTetWild's flat slivers inside a thin rib, gmsh's flat tets in
a thin pane. The quality record reads such an element as 0.0 and the ladder called the whole pass invalid, so the
next pass started from nothing (an orthogrid part, Dec 2026: fTetWild's pass 1 ran all its sizing rounds, wrote a
mesh, and pass 2 began again from scratch). Here those elements are mended in place:

1. SMOOTHING - each free node of a bad element (a node inside the part: a node on the surface never moves, so the
   surface stays the CAD's) is moved toward the point that would make its elements regular, as far as that makes
   its worst element better;
2. LOCAL RE-MESH - a bad element left after that is cut out with the elements around it (one ring, then two,
   then three), and that small cavity is filled again by gmsh's Delaunay from its own boundary triangles: the
   cavity's boundary, the part's surface on it included, is kept exactly, so the mesh around stays conformal.

Every change is kept only when every element it makes is valid and the worst one is better than before. Where
the bad elements are many (more than MEND_MAX_SHARE of the mesh, or MEND_MAX_ELEMENTS), the failure is not local
and nothing is mended: a new pass is the way. Pure numpy plus gmsh (for the cavity fill); no file is written.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

RULE = "LAD-fea-19"
#: an element under this SICN is mended (the gmsh adapter's DEGENERATE_SICN: the record reads it as 0.0)
FLOOR = 5e-5
#: a mended element is aimed at least this good; a mend that only reaches the FLOOR is still kept
AIM = 0.05
#: the failure is LOCAL - and mended - only while the bad elements are at most this share of the mesh ...
MEND_MAX_SHARE = 0.002
#: ... and at most this many (past either, a new pass is the way: the failure is everywhere)
MEND_MAX_ELEMENTS = 20_000
#: the cavity grows by at most this many rings of elements round a bad one before it is left
RINGS = 3
#: smoothing sweeps over a cluster's free nodes
SWEEPS = 4
#: steps tried toward a node's ideal point (a share of the way)
STEPS = (1.0, 0.5, 0.25, 0.1)
#: at most this many places are named in the record
PLACES = 12

_W_INV = np.linalg.inv(np.array([[1.0, 0.5, 0.5], [0.0, math.sqrt(3) / 2, math.sqrt(3) / 6],
                                 [0.0, 0.0, math.sqrt(2.0 / 3.0)]]))
_FACES = np.array([[1, 2, 3], [0, 3, 2], [0, 1, 3], [0, 2, 1]])


def sicn(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    """Each straight tetrahedron's signed inverse condition number (gmsh's minSICN for a straight tet): 1 for a
    regular one, 0 for a flat one, below 0 inside out."""
    t = np.asarray(tets, dtype=np.int64)
    if not len(t):
        return np.zeros(0)
    a = xyz[t[:, 0]]
    j = np.stack([xyz[t[:, 1]] - a, xyz[t[:, 2]] - a, xyz[t[:, 3]] - a], axis=2)     # columns: edges from node 0
    m = j @ _W_INV
    det = np.linalg.det(m)
    fro = np.sqrt(np.einsum("eij,eij->e", m, m))
    # the adjugate's norm: |A^-1| |det A|
    c0, c1, c2 = m[:, :, 0], m[:, :, 1], m[:, :, 2]
    adj = np.sqrt((np.cross(c1, c2) ** 2).sum(1) + (np.cross(c2, c0) ** 2).sum(1) + (np.cross(c0, c1) ** 2).sum(1))
    with np.errstate(divide="ignore", invalid="ignore"):
        q = 3.0 * det / (fro * adj)
    return np.nan_to_num(q, nan=0.0, posinf=0.0, neginf=0.0)


def _node_tets(tets: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """CSR: for each node, the elements holding it."""
    flat = tets.ravel()
    order = np.argsort(flat, kind="stable")
    start = np.zeros(n + 1, dtype=np.int64)
    np.add.at(start, flat + 1, 1)
    return np.cumsum(start), order // 4


def _star(ptr, owner, v: int) -> np.ndarray:
    return owner[ptr[v]:ptr[v + 1]]


def _ideal(xyz: np.ndarray, tet: np.ndarray, v: int) -> np.ndarray:
    """The point that makes `tet` regular with its other three nodes where they are (the face's centre, a
    regular tet's height off it, on the side the node is meant to be)."""
    k = int(np.flatnonzero(tet == v)[0])
    f = tet[_FACES[k]]
    a, b, c = xyz[f[0]], xyz[f[1]], xyz[f[2]]
    n = np.cross(b - a, c - a)
    area2 = float(np.linalg.norm(n))
    if area2 <= 0.0:
        return xyz[v]
    # the face is ordered so that its normal points AWAY from the node in a positive tet: the node goes behind it
    n = -n / area2
    side = math.sqrt((np.linalg.norm(b - a) ** 2 + np.linalg.norm(c - b) ** 2 + np.linalg.norm(a - c) ** 2) / 3.0)
    return (a + b + c) / 3.0 + n * side * math.sqrt(2.0 / 3.0)


def _smooth(xyz: np.ndarray, tets: np.ndarray, q: np.ndarray, ptr, owner, nodes: list[int],
            locked: np.ndarray) -> int:
    """Moves each free node toward its ideal point while its star's worst element gets better. Changes xyz and q
    in place; returns how many moves were kept."""
    moved = 0
    for _ in range(SWEEPS):
        any_move = False
        for v in nodes:
            if locked[v]:
                continue
            star = _star(ptr, owner, v)
            worst = float(q[star].min())
            if worst >= AIM:
                continue
            target = np.mean([_ideal(xyz, tets[e], v) for e in star], axis=0)
            here = xyz[v].copy()
            best = (worst, None, None)
            for s in STEPS:
                xyz[v] = here + s * (target - here)
                qs = sicn(xyz, tets[star])
                if float(qs.min()) > best[0]:
                    best = (float(qs.min()), xyz[v].copy(), qs)
            if best[1] is not None:
                xyz[v] = best[1]
                q[star] = best[2]
                moved += 1
                any_move = True
            else:
                xyz[v] = here
        if not any_move:
            break
    return moved


def _fill(gmsh, pts: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """gmsh's Delaunay fill of the closed triangle surface (pts, tris), its triangles kept as they are: (the new
    nodes inside, the tets over [pts; new nodes]) or None when it could not be filled."""
    prev = gmsh.model.getCurrent()
    if not prev:
        # the fill works in a model of its own and comes back to the caller's BY NAME: an unnamed model could not be
        # told from gmsh's own empty one, so it is never left (smoothing alone mends there)
        return None
    saved ={k: gmsh.option.getNumber(k) for k in ("Mesh.Algorithm3D", "Mesh.Optimize", "Mesh.OptimizeNetgen",
                                                   "General.Terminal", "Mesh.MeshSizeExtendFromBoundary",
                                                   "Mesh.MeshSizeMax", "Mesh.MeshSizeMin", "Mesh.ElementOrder",
                                                   "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature")}
    name = "_lad_fea_19_mend"
    gmsh.model.add(name)
    try:
        for k, v in (("Mesh.Algorithm3D", 1), ("Mesh.Optimize", 1), ("Mesh.OptimizeNetgen", 0), ("General.Terminal", 0),
                     ("Mesh.MeshSizeExtendFromBoundary", 1), ("Mesh.MeshSizeMax", 1e22), ("Mesh.MeshSizeMin", 0.0),
                     ("Mesh.ElementOrder", 1), ("Mesh.MeshSizeFromPoints", 1), ("Mesh.MeshSizeFromCurvature", 0)):
            gmsh.option.setNumber(k, v)
        s = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addNodes(2, s, list(range(1, len(pts) + 1)), np.asarray(pts, dtype=float).ravel().tolist())
        gmsh.model.mesh.addElementsByType(s, 2, [], (np.asarray(tris, dtype=np.int64) + 1).ravel().tolist())
        # a volume bounded by the discrete surface (a discrete volume is not filled): its triangles used as they are
        loop = gmsh.model.geo.addSurfaceLoop([s])
        gmsh.model.geo.addVolume([loop])
        gmsh.model.geo.synchronize()
        gmsh.model.mesh.generate(3)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        coords = np.asarray(coords, dtype=float).reshape(-1, 3)
        _et, enodes = gmsh.model.mesh.getElementsByType(4)
        if not len(enodes):
            return None
        tags = np.asarray(tags, dtype=np.int64)
        old = tags <= len(pts)
        index = np.zeros(int(tags.max()) + 1, dtype=np.int64)
        index[tags[old]] = tags[old] - 1
        new_tags = tags[~old]
        index[new_tags] = len(pts) + np.arange(len(new_tags))
        return coords[~old], index[np.asarray(enodes, dtype=np.int64).reshape(-1, 4)]
    except Exception:  # noqa: BLE001 - a cavity gmsh cannot fill is grown, or left
        return None
    finally:
        try:
            gmsh.model.remove()
        except Exception:  # noqa: BLE001
            pass
        gmsh.model.setCurrent(prev)
        for k, v in saved.items():
            gmsh.option.setNumber(k, v)


def _volumes(xyz: np.ndarray, tets: np.ndarray) -> np.ndarray:
    a, b, c, d = (xyz[tets[:, i]] for i in range(4))
    return np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a) / 6.0


def _boundary_faces(tets: np.ndarray) -> np.ndarray:
    """The faces of `tets` held by one of them only, each ordered with its normal out of the cavity."""
    f = tets[:, _FACES].reshape(-1, 3)
    key = np.sort(f, axis=1)
    _u, inv, count = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    return f[count[inv.ravel()] == 1]


def _remesh(gmsh, xyz: np.ndarray, tets: np.ndarray, cavity: np.ndarray, worst: float):
    """The cavity's elements filled again from its boundary. (new nodes, new tets in global numbering) when every
    new element is valid, better than `worst`, and the cavity's volume is kept; else None."""
    sub = tets[cavity]
    faces = _boundary_faces(sub)
    used = np.unique(faces)
    local = np.full(len(xyz), -1, dtype=np.int64)
    local[used] = np.arange(len(used))
    # gmsh's discrete surface: outward normals as the tets have them
    got = _fill(gmsh, xyz[used], local[faces])
    if got is None:
        return None
    new_pts, new_tets = got
    allp = np.vstack([xyz[used], new_pts])
    vol_new = _volumes(allp, new_tets)
    if (vol_new < 0).sum() > len(vol_new) // 2:
        new_tets = new_tets[:, [0, 2, 1, 3]]
        vol_new = -vol_new
    q_new = sicn(allp, new_tets)
    # the volume the cavity's boundary encloses: the old elements' SIGNED sum (an inside-out one counts against)
    vol_old = float(_volumes(xyz, sub).sum())
    if (not len(q_new) or float(q_new.min()) <= max(worst, FLOOR)
            or abs(float(vol_new.sum()) - vol_old) > 1e-6 * max(vol_old, 1e-300)):
        return None
    # the cavity's boundary kept: every boundary face of the fill is one of the cavity's
    out_faces = np.sort(_boundary_faces(new_tets), axis=1)
    old_faces = np.sort(local[faces], axis=1)
    if len(out_faces) != len(old_faces) or not np.array_equal(np.unique(out_faces, axis=0), np.unique(old_faces, axis=0)):
        return None
    glob = np.concatenate([used, len(xyz) + np.arange(len(new_pts))])
    return new_pts, glob[new_tets], float(q_new.min())


def mend(xyz: np.ndarray, tets: np.ndarray, *, locked: np.ndarray | None = None, gmsh=None,
         floor: float = FLOOR, names_at=None) -> tuple[np.ndarray, np.ndarray, dict]:
    """LAD-fea-19 on one straight tet mesh (`tets` positively oriented, 0-based into `xyz`). `locked`: the nodes
    that never move (the part's surface; by default every node on the mesh's boundary). `gmsh` (initialised): the
    local re-mesh; without it only smoothing is tried. `names_at(points) -> list[str]`: where a place is, in the
    CAD's words. Returns (xyz, tets, record); the record is {} when nothing was under the floor."""
    xyz = np.array(xyz, dtype=float)
    tets = np.array(tets, dtype=np.int64)
    q = sicn(xyz, tets)
    bad = np.flatnonzero(q <= floor)
    if not len(bad):
        return xyz, tets, {}
    rec: dict[str, Any] = {"rule": RULE, "elements": int(len(bad)), "of": int(len(tets)),
                           "worst_before": float(f"{float(q.min()):.3g}")}
    centres0 = xyz[tets[bad]].mean(axis=1)
    if len(bad) > MEND_MAX_ELEMENTS or len(bad) > MEND_MAX_SHARE * len(tets):
        rec.update(mended=0, left=int(len(bad)), widespread=True,
                   why=(f"{len(bad):,} flat or inside-out elements of {len(tets):,}: more than a local mend "
                        f"({MEND_MAX_SHARE:.1%} or {MEND_MAX_ELEMENTS:,}) - spread through the mesh"))
        return xyz, tets, rec
    if locked is None:
        locked = np.zeros(len(xyz), dtype=bool)
        locked[np.unique(_boundary_faces(tets))] = True
    else:
        locked = np.asarray(locked, dtype=bool).copy()
    places: list[dict] = []
    ptr, owner = _node_tets(tets, len(xyz))
    remeshed = 0

    def remesh_sweeps() -> None:
        """LOCAL RE-MESH: each bad element's cavity grown ring by ring and filled again; cavities that do not touch
        are re-made in one sweep, then the mesh is renumbered and the next sweep takes what is left."""
        nonlocal xyz, tets, locked, ptr, owner, q, remeshed
        tried: set[tuple] = set()
        for _sweep in range(SWEEPS + 1):
            todo = np.flatnonzero(q <= floor)
            if gmsh is None or not len(todo):
                return
            alive = np.ones(len(tets), dtype=bool)
            add_pts: list[np.ndarray] = []
            add_tets: list[np.ndarray] = []
            n_pts = len(xyz)
            for e in todo.tolist():
                if not alive[e]:
                    continue
                cav = np.array([e])
                for ring in range(RINGS):
                    ring_nodes = np.unique(tets[cav].ravel())
                    cav = np.unique(np.concatenate([_star(ptr, owner, int(v)) for v in ring_nodes]))
                    if not alive[cav].all():
                        break                    # beside a cavity re-made this sweep: the next sweep takes it
                    key = (ring, len(cav), tuple(np.sort(tets[cav], axis=None)[:64].tolist()))
                    if key in tried:
                        continue
                    tried.add(key)
                    got = _remesh(gmsh, xyz, tets, cav, float(q[cav].min()))
                    if got is None:
                        continue
                    new_pts, new_tets, _q_min = got
                    # this cavity's new nodes are numbered after every node added this sweep
                    new_tets = np.where(new_tets >= len(xyz), new_tets + (n_pts - len(xyz)), new_tets)
                    n_pts += len(new_pts)
                    add_pts.append(new_pts)
                    add_tets.append(new_tets)
                    alive[cav] = False
                    remeshed += 1
                    break
            if not add_tets:
                return
            xyz = np.vstack([xyz] + add_pts)
            tets = np.vstack([tets[alive]] + add_tets)
            locked = np.concatenate([locked, np.zeros(len(xyz) - len(locked), dtype=bool)])
            ptr, owner = _node_tets(tets, len(xyz))
            q = sicn(xyz, tets)

    # 1. LOCAL RE-MESH first (it makes the best elements), 2. SMOOTHING of what it could not re-make (the free
    # nodes of the bad elements left), 3. the re-mesh again on what smoothing improved but did not lift
    remesh_sweeps()
    nodes = sorted(set(tets[np.flatnonzero(q <= floor)].ravel().tolist()))
    smoothed = _smooth(xyz, tets, q, ptr, owner, nodes, locked) if nodes else 0
    if smoothed:
        remesh_sweeps()
    q2 = sicn(xyz, tets)
    still = np.flatnonzero(q2 <= floor)
    centres = xyz[tets[still]].mean(axis=1) if len(still) else np.zeros((0, 3))
    # WHERE: the bad elements gathered into places, in mm, and (when the caller can say it) the CAD face beside each
    where = _clusters(xyz, centres0)
    names = names_at(np.asarray([w["at_m"] for w in where])) if names_at is not None and where else [None] * len(where)
    for w, nm in zip(where[:PLACES], names[:PLACES], strict=False):
        places.append({"at_mm": [round(v * 1000.0, 3) for v in w["at_m"]], "elements": w["elements"],
                       **({"face": nm} if nm else {})})
    rec.update(mended=int(len(bad) - len(still)), left=int(len(still)), smoothed_nodes=int(smoothed),
               remeshed_cavities=int(remeshed), worst_after=float(f"{float(q2.min()):.3g}"), places=places,
               **({"left_at_mm": [[round(v * 1000.0, 3) for v in c] for c in centres[:PLACES]]} if len(still) else {}))
    return xyz, tets, rec


def _clusters(xyz, src_centres: np.ndarray) -> list[dict]:
    """The bad elements' centres gathered into places (within 3x their spread of each other)."""
    if not len(src_centres):
        return []
    from scipy.cluster.hierarchy import fcluster, linkage

    if len(src_centres) == 1:
        return [{"at_m": src_centres[0].tolist(), "elements": 1}]
    span = float(np.linalg.norm(np.ptp(xyz, axis=0))) or 1.0
    lab = fcluster(linkage(src_centres, "single"), t=0.01 * span, criterion="distance")
    out = [{"at_m": src_centres[lab == k].mean(axis=0).tolist(), "elements": int((lab == k).sum())}
           for k in np.unique(lab)]
    return sorted(out, key=lambda w: -w["elements"])


def mend_model(gmsh, volumes, *, names_of=None, scale: float = 1.0) -> list[dict]:
    """LAD-fea-19 on gmsh's own straight mesh, volume by volume (before the elements are curved): each volume
    holding a flat or inside-out tetrahedron is mended (mend), its nodes on the surface, curves and corners never
    moved, and written back - its inside nodes and tetrahedra replaced, the surface mesh untouched. `names_of(points)
    -> list[str]`: the CAD face nearest each place. Returns one record per volume that held one ([] for none)."""
    out: list[dict] = []
    for v in sorted({int(x) for x in volumes}):
        etags, enodes = gmsh.model.mesh.getElementsByType(4, v)
        if not len(etags):
            continue
        # gmsh's own measure first (fast): most volumes hold no such element and are left as they are
        if float(np.min(gmsh.model.mesh.getElementQualities(list(etags), "minSICN"))) > FLOOR:
            continue
        ntags, coords, _ = gmsh.model.mesh.getNodes(-1, -1)
        # every node of the model by tag (the volume's elements use its surface's nodes too)
        ntags = np.asarray(ntags, dtype=np.int64)
        index = np.full(int(ntags.max()) + 1, -1, dtype=np.int64)
        index[ntags] = np.arange(len(ntags))
        xyz_all = np.asarray(coords, dtype=float).reshape(-1, 3)
        conn = np.asarray(enodes, dtype=np.int64).reshape(-1, 4)
        used = np.unique(conn)
        xyz = xyz_all[index[used]]
        local = np.zeros(int(used.max()) + 1, dtype=np.int64)
        local[used] = np.arange(len(used))
        tets = local[conn]
        if not (sicn(xyz, tets) <= FLOOR).any():
            continue
        inner, _c, _p = gmsh.model.mesh.getNodes(3, v, includeBoundary=False)
        locked = ~np.isin(used, np.asarray(inner, dtype=np.int64))
        # a volume's elements inside out as gmsh numbers them all are turned before the measure (never expected)
        new_xyz, new_tets, rec = mend(xyz, tets, locked=locked, gmsh=gmsh, names_at=names_of)
        if not rec:
            continue
        if scale != 1.0:
            # the model is built `scale` times its metres (MESH-4): the places back in millimetres
            for p in rec.get("places") or []:
                p["at_mm"] = [round(x / scale, 3) for x in p["at_mm"]]
            if rec.get("left_at_mm"):
                rec["left_at_mm"] = [[round(x / scale, 3) for x in c] for c in rec["left_at_mm"]]
        rec = {"volume": v, **rec}
        out.append(rec)
        if not rec.get("mended"):
            continue
        # WRITTEN BACK: the volume's own (inside) nodes and its elements cleared and added again - kept nodes keep
        # their tags (moved ones at their new place), the new ones numbered after the model's last
        n_old = len(used)
        keep_inner = np.flatnonzero(~locked)
        live = np.zeros(len(new_xyz), dtype=bool)
        live[np.unique(new_tets)] = True
        tag_of = np.zeros(len(new_xyz), dtype=np.int64)
        tag_of[:n_old] = used
        fresh = np.flatnonzero(live[n_old:]) + n_old
        first = int(gmsh.model.mesh.getMaxNodeTag()) + 1
        tag_of[fresh] = first + np.arange(len(fresh))
        add = np.concatenate([keep_inner[live[keep_inner]], fresh])
        gmsh.model.mesh.clear([(3, v)])
        if len(add):
            gmsh.model.mesh.addNodes(3, v, tag_of[add].tolist(), new_xyz[add].ravel().tolist())
        gmsh.model.mesh.addElementsByType(v, 4, [], tag_of[new_tets].ravel().tolist())
    return out


# #
# LAD-fea-20: STRETCHED ELEMENTS MENDED IN PLACE
# #
SHAPE_RULE = "LAD-fea-20"
#: up to this many stretched elements are always a local mend, whatever share of a small mesh they are (past it, the
#: share and count of LAD-fea-19 decide: MEND_MAX_SHARE, MEND_MAX_ELEMENTS)
SHAPE_ALWAYS_LOCAL = 50
#: steps tried toward a candidate point (a share of the way)
SHAPE_STEPS = (1.0, 0.6, 0.35, 0.15, 0.05)
#: sweeps over the nodes round the stretched elements
SHAPE_SWEEPS = 4
#: a node on a CAD face or curve is moved along it only while the surface it makes stays this close to the plane it
#: had (cosine between a moved boundary triangle's normal and its old one): the surface keeps its shape
SLIDE_MIN_COS = 0.98


def shape_limits() -> dict[str, float]:
    """The verdict's own shape limits (VER-2, engines/fea_quality.LIMITS) on a straight element."""
    from meshpipeline.engines.fea_quality import LIMITS

    lim = {k: float(v) for k, _lab, _op, v, _src in LIMITS}
    return {"aspect": lim["fea_max_aspect_ratio"], "min_dihedral": lim["fea_min_dihedral_deg"],
            "max_dihedral": lim["fea_max_dihedral_deg"]}


def shape_score(xyz: np.ndarray, tets: np.ndarray, targets=None, limits: dict | None = None) -> np.ndarray:
    """Per element, how far inside the shape limits it is: 1 exactly at the nearest limit, above 1 inside them all,
    under 1 past one (aspect, smallest and largest dihedral; and the user's own limits, `targets` as
    engines/fea_mmg.targets_of gives them). An element inside out or of no volume reads 0."""
    t = np.asarray(tets, dtype=np.int64)
    if not len(t):
        return np.zeros(0)
    return shape_parts(xyz, t, targets, limits).min(axis=0)


def shape_parts(xyz: np.ndarray, tets: np.ndarray, targets=None, limits: dict | None = None) -> np.ndarray:
    """shape_score figure by figure: (figures, elements) - aspect, smallest dihedral, largest dihedral, then each of
    the user's limits - each 1 exactly at its limit. An element inside out or of no volume reads 0 on every one."""
    from meshpipeline.engines.fea_quality import element_measures

    t = np.asarray(tets, dtype=np.int64)
    lim = limits or shape_limits()
    m = element_measures(xyz[t])
    with np.errstate(divide="ignore", invalid="ignore"):
        parts = [lim["aspect"] / m["aspect"], m["min_dihedral"] / lim["min_dihedral"],
                 (180.0 - m["max_dihedral"]) / (180.0 - lim["max_dihedral"])]
        for tg in targets or ():
            f = m.get(tg["figure"])
            if f is not None:
                parts.append((f / tg["target"]) if tg["op"] == ">=" else (tg["target"] / f))
    p = np.nan_to_num(np.stack(parts), nan=0.0, posinf=0.0, neginf=0.0)
    return np.where(_volumes(xyz, t) > 0.0, p, 0.0)


def _tri_normals(xyz: np.ndarray, tris: np.ndarray) -> np.ndarray:
    n = np.cross(xyz[tris[:, 1]] - xyz[tris[:, 0]], xyz[tris[:, 2]] - xyz[tris[:, 0]])
    return n / np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]


def _star_better(before: np.ndarray, after: np.ndarray, tol: float = 1e-9) -> bool:
    """`before`, `after`: shape_parts of the same elements' place. Kept only when the worst element is better, no
    worst figure (aspect, smallest or largest dihedral, a user's limit) is worse, and no more elements are past a
    limit."""
    b, a = before.min(axis=0), after.min(axis=0)
    return (float(a.min()) > float(b.min()) + tol
            and bool((after.min(axis=1) >= before.min(axis=1) - tol).all())
            and int(np.count_nonzero(a < 1.0)) <= int(np.count_nonzero(b < 1.0)))


def _shape_smooth(xyz, tets, s, ptr, owner, nodes, locked, slide, bnd_tris, node_tris, targets) -> tuple[int, int]:
    """Each node round a stretched element moved where its elements are better shaped: a node inside the part
    anywhere, a node on a CAD face or curve only along it (`slide(v, point)` puts the point back on the node's own
    CAD face or curve, or says None: the node stays). Changes xyz and s in place; (inside moves, moves on the
    surface) kept."""
    inner = on_cad = 0
    for _ in range(SHAPE_SWEEPS):
        any_move = False
        for v in nodes:
            free = not locked[v]
            if not free and slide is None:
                continue
            star = _star(ptr, owner, v)
            if float(s[star].min()) >= 1.0:
                continue
            old = shape_parts(xyz, tets[star], targets)
            here = xyz[v].copy()
            nbrs = np.unique(tets[star].ravel())
            nbrs = nbrs[nbrs != v]
            cands = [np.mean([_ideal(xyz, tets[e], v) for e in star], axis=0), xyz[nbrs].mean(axis=0)]
            cands += [_ideal(xyz, tets[e], v) for e in star[np.argsort(old.min(axis=0))[:3]]]
            tris = node_tris.get(int(v)) if not free else None
            n0 = _tri_normals(xyz, bnd_tris[tris]) if tris is not None and len(tris) else None
            best = (old, None)
            for c in cands:
                for st in SHAPE_STEPS:
                    p = here + st * (c - here)
                    if not free:
                        p = slide(int(v), p)
                        if p is None:
                            continue
                    xyz[v] = p
                    if n0 is not None:
                        n1 = _tri_normals(xyz, bnd_tris[tris])
                        if float(np.einsum("ij,ij->i", n0, n1).min()) < SLIDE_MIN_COS:
                            continue
                    new = shape_parts(xyz, tets[star], targets)
                    if _star_better(best[0], new):
                        best = (new, np.array(p, dtype=float))
            xyz[v] = here
            if best[1] is not None:
                xyz[v] = best[1]
                s[star] = best[0].min(axis=0)
                any_move = True
                if free:
                    inner += 1
                else:
                    on_cad += 1
        if not any_move:
            break
    return inner, on_cad


def _remesh_shape(gmsh, xyz, tets, cavity, targets):
    """The cavity filled again from its boundary (as _remesh), kept when its worst element is better shaped and no
    more of them are past a limit: (new nodes, new tets in global numbering) or None."""
    sub = tets[cavity]
    faces = _boundary_faces(sub)
    used = np.unique(faces)
    local = np.full(len(xyz), -1, dtype=np.int64)
    local[used] = np.arange(len(used))
    got = _fill(gmsh, xyz[used], local[faces])
    if got is None:
        return None
    new_pts, new_tets = got
    allp = np.vstack([xyz[used], new_pts])
    vol_new = _volumes(allp, new_tets)
    if (vol_new < 0).sum() > len(vol_new) // 2:
        new_tets = new_tets[:, [0, 2, 1, 3]]
        vol_new = -vol_new
    vol_old = float(_volumes(xyz, sub).sum())
    if not len(new_tets) or abs(float(vol_new.sum()) - vol_old) > 1e-6 * max(vol_old, 1e-300):
        return None
    if not _star_better(shape_parts(xyz, sub, targets), shape_parts(allp, new_tets, targets)):
        return None
    out_faces = np.sort(_boundary_faces(new_tets), axis=1)
    old_faces = np.sort(local[faces], axis=1)
    if len(out_faces) != len(old_faces) or not np.array_equal(np.unique(out_faces, axis=0), np.unique(old_faces, axis=0)):
        return None
    glob = np.concatenate([used, len(xyz) + np.arange(len(new_pts))])
    return new_pts, glob[new_tets]


def mend_shapes(xyz: np.ndarray, tets: np.ndarray, *, locked: np.ndarray | None = None, slide=None, gmsh=None,
                keep_out: np.ndarray | None = None, targets=None, names_at=None) -> tuple[np.ndarray, np.ndarray, dict]:
    """LAD-fea-20 on one straight, valid tet mesh: the elements past the shape limits (shape_score under 1) that are
    not set aside (`keep_out`, per element: at a needle point or a micro detail of the CAD, PLAN-fea-10/12) are
    mended where they are - first by moving the nodes round them (`locked` nodes only along their CAD face or curve
    through `slide`, never when `slide` is None), then by filling the elements round each again (gmsh, when given).
    Every change is kept only when the worst element it touches is better and no more elements are past a limit.
    Returns (xyz, tets, record); the record is {} when no element was past a limit."""
    xyz = np.array(xyz, dtype=float)
    tets = np.array(tets, dtype=np.int64)
    s = _scores_chunked(xyz, tets, targets)
    out = np.zeros(len(tets), dtype=bool) if keep_out is None else np.asarray(keep_out, dtype=bool)
    bad = np.flatnonzero((s < 1.0) & ~out)
    if not len(bad):
        return xyz, tets, {}
    rec: dict[str, Any] = {"rule": SHAPE_RULE, "elements": int(len(bad)), "of": int(len(tets)),
                           "worst_before": _figures(xyz, tets[~out] if out.any() else tets)}
    centres0 = xyz[tets[bad]].mean(axis=1)
    if len(bad) > SHAPE_ALWAYS_LOCAL and (len(bad) > MEND_MAX_ELEMENTS or len(bad) > MEND_MAX_SHARE * len(tets)):
        rec.update(mended=0, left=int(len(bad)), widespread=True, _left=bad,
                   why=(f"{len(bad):,} stretched elements of {len(tets):,}: more than a local mend "
                        f"({MEND_MAX_SHARE:.1%} or {MEND_MAX_ELEMENTS:,}) - spread through the mesh"))
        return xyz, tets, rec
    if locked is None:
        locked = np.zeros(len(xyz), dtype=bool)
        locked[np.unique(_boundary_faces(tets))] = True
    locked = np.asarray(locked, dtype=bool).copy()
    bnd_tris = _boundary_faces(tets)
    ptr, owner = _node_tets(tets, len(xyz))
    # 1. THE NODES ROUND THEM moved (inside freely, on the surface along the CAD)
    nodes = sorted(set(tets[bad].ravel().tolist()))
    want = np.zeros(len(xyz), dtype=bool)
    want[nodes] = True
    node_tris: dict[int, np.ndarray] = {}
    hit = np.flatnonzero(want[bnd_tris].any(axis=1))
    for k in hit.tolist():
        for v in bnd_tris[k].tolist():
            if want[v]:
                node_tris.setdefault(int(v), []).append(k)
    node_tris = {k: np.asarray(v, dtype=np.int64) for k, v in node_tris.items()}
    moved_in, moved_cad = _shape_smooth(xyz, tets, s, ptr, owner, nodes, locked, slide, bnd_tris, node_tris, targets)
    # 2. THE ELEMENTS ROUND THEM made again (the cavity's boundary - the surface on it included - kept exactly)
    remeshed = 0
    if gmsh is not None:
        tried: set[tuple] = set()
        for _sweep in range(SWEEPS):
            todo = np.flatnonzero((s < 1.0) & ~out)
            if not len(todo):
                break
            alive = np.ones(len(tets), dtype=bool)
            add_pts: list[np.ndarray] = []
            add_tets: list[np.ndarray] = []
            n_pts = len(xyz)
            for e in todo[np.argsort(s[todo])].tolist():
                if not alive[e]:
                    continue
                cav = np.array([e])
                for ring in range(RINGS):
                    ring_nodes = np.unique(tets[cav].ravel())
                    cav = np.unique(np.concatenate([_star(ptr, owner, int(v)) for v in ring_nodes]))
                    if not alive[cav].all() or out[cav].any():
                        break
                    key = (ring, len(cav), tuple(np.sort(tets[cav], axis=None)[:64].tolist()))
                    if key in tried:
                        continue
                    tried.add(key)
                    got = _remesh_shape(gmsh, xyz, tets, cav, targets)
                    if got is None:
                        continue
                    new_pts, new_tets = got
                    new_tets = np.where(new_tets >= len(xyz), new_tets + (n_pts - len(xyz)), new_tets)
                    n_pts += len(new_pts)
                    add_pts.append(new_pts)
                    add_tets.append(new_tets)
                    alive[cav] = False
                    remeshed += 1
                    break
            if not add_tets:
                break
            xyz = np.vstack([xyz] + add_pts)
            n_new = sum(len(t) for t in add_tets)
            tets = np.vstack([tets[alive]] + add_tets)
            out = np.concatenate([out[alive], np.zeros(n_new, dtype=bool)])
            locked = np.concatenate([locked, np.zeros(len(xyz) - len(locked), dtype=bool)])
            ptr, owner = _node_tets(tets, len(xyz))
            s = _scores_chunked(xyz, tets, targets)
    still = np.flatnonzero((s < 1.0) & ~out)
    rec["_left"] = still
    where = _clusters(xyz, centres0)
    names = names_at(np.asarray([w["at_m"] for w in where])) if names_at is not None and where else [None] * len(where)
    left_where = _clusters(xyz, xyz[tets[still]].mean(axis=1)) if len(still) else []
    left_names = (names_at(np.asarray([w["at_m"] for w in left_where])) if names_at is not None and left_where
                  else [None] * len(left_where))
    rec.update(mended=int(max(len(bad) - len(still), 0)), left=int(len(still)), moved_inside=int(moved_in),
               moved_on_cad=int(moved_cad), remeshed_cavities=int(remeshed),
               worst_after=_figures(xyz, tets[~out] if out.any() else tets),
               places=[{"at_mm": [round(v * 1000.0, 3) for v in w["at_m"]], "elements": w["elements"],
                        **({"face": nm} if nm else {})} for w, nm in zip(where[:PLACES], names[:PLACES], strict=False)],
               **({"left_places": [{"at_mm": [round(v * 1000.0, 3) for v in w["at_m"]], "elements": w["elements"],
                                    **({"face": nm} if nm else {})}
                                   for w, nm in zip(left_where[:PLACES], left_names[:PLACES], strict=False)]}
                  if len(still) else {}))
    return xyz, tets, rec


def _scores_chunked(xyz: np.ndarray, tets: np.ndarray, targets=None, chunk: int = 200_000) -> np.ndarray:
    return np.concatenate([shape_score(xyz, tets[i:i + chunk], targets) for i in range(0, len(tets), chunk)] or
                          [np.zeros(0)])


def _keep_out(xyz: np.ndarray, tets: np.ndarray, cand: np.ndarray, cusps: np.ndarray, micro: np.ndarray) -> np.ndarray:
    """Per element of `cand` (indices): at a needle point of the CAD (a corner within fea_settle.CUSP_REACH of its own
    longest edges of a cusp) or at a micro detail (MICRO_REACH): what PLAN-fea-10/12 set aside, never mended here."""
    from meshpipeline.engines.gmsh.fea_settle import CUSP_REACH, MICRO_REACH

    out = np.zeros(len(cand), dtype=bool)
    if not len(cand) or (not len(cusps) and not len(micro)):
        return out
    P = xyz[tets[cand]]
    h = np.max(np.stack([np.linalg.norm(P[:, a] - P[:, b], axis=1) for a in range(4) for b in range(a + 1, 4)]), axis=0)
    for pts, reach in ((cusps, CUSP_REACH), (micro, MICRO_REACH)):
        if len(pts):
            from scipy.spatial import cKDTree

            d, _i = cKDTree(pts).query(P.reshape(-1, 3))
            out |= d.reshape(-1, 4).min(axis=1) < reach * h
    return out


def tri_aspect(P: np.ndarray) -> np.ndarray:
    """Per triangle (T, 3, 3): its longest edge over its shortest height, scaled as the tetrahedron's aspect is (a
    regular tetrahedron reads 1). A tetrahedron standing on the triangle can read no better: its longest edge is at
    least the triangle's, and the height from the triangle's far corner to the tetrahedron's opposite face at most
    the triangle's own height there."""
    e = np.stack([np.linalg.norm(P[:, 1] - P[:, 0], axis=1), np.linalg.norm(P[:, 2] - P[:, 1], axis=1),
                  np.linalg.norm(P[:, 0] - P[:, 2], axis=1)])
    area2 = np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1)
    longest = e.max(axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(area2 > 0, longest ** 2 / area2 / _PERFECT_ASPECT, np.inf)


_PERFECT_ASPECT = 1.0 / math.sqrt(2.0 / 3.0)


def narrow_face_forced(xyz: np.ndarray, tets: np.ndarray, left: np.ndarray, face_nodes: dict, face_width: dict,
                       aspect_limit: float) -> dict[int, list[int]]:
    """The elements left past a limit that THE CAD FORCES: three corners of each lie on one CAD face (inside it or on
    its edges: `face_nodes[face]`, the set of such nodes) so narrow (its width, `face_width[face]`: twice its area over
    its outline) that no triangle across it at the element's size can meet the aspect limit - and the triangle those
    three corners make already misses it (tri_aspect: three points in a strip are never wider apart than the strip).
    Those nodes stay on that face's edges whatever moves, so no reshaping helps. Returns {face: [element indices]}."""
    out: dict[int, list[int]] = {}
    for e in np.asarray(left, dtype=np.int64).tolist():
        t = tets[e]
        found = False
        for face, nodes in face_nodes.items():
            if face not in face_width:
                continue
            for f in _FACES:
                tri = [int(x) for x in t[f]]
                if not all(x in nodes for x in tri):
                    continue
                P = xyz[tri][None]
                longest = float(max(np.linalg.norm(P[0, a] - P[0, b]) for a, b in ((0, 1), (1, 2), (2, 0))))
                if (float(tri_aspect(P)[0]) > aspect_limit
                        and float(face_width[face]) * aspect_limit * _PERFECT_ASPECT < longest):
                    out.setdefault(int(face), []).append(int(e))
                    found = True
                    break
            if found:
                break
    # an element left across such a strip (two of its corners on it: an edge from one side to the other, the strip's
    # width long) is the strip's too - PLAN-fea-12 sets aside the spoiled elements round a micro detail the same way
    held = {e for els in out.values() for e in els}
    for e in np.asarray(left, dtype=np.int64).tolist():
        if e in held:
            continue
        for face in sorted(out):
            if sum(int(x) in face_nodes[face] for x in tets[e]) >= 2:
                out[face].append(int(e))
                break
    return out


def _forced_places(gmsh, xyz, tets, left, used, v, scale, face_name) -> tuple[list[dict], set[int]]:
    """narrow_face_forced on a gmsh volume: the places, in the CAD's words, and the elements they hold."""
    if not len(left):
        return [], set()
    want = np.zeros(len(xyz), dtype=bool)
    want[np.unique(tets[left])] = True
    local = {int(t): i for i, t in enumerate(used.tolist()) if i < len(want) and want[i]}
    tags = np.fromiter(local.keys(), dtype=np.int64)
    face_nodes: dict[int, set] = {}
    width: dict[int, float] = {}
    length: dict[int, float] = {}
    for _d, f in gmsh.model.getBoundary([(3, v)], oriented=False, combined=False):
        f = abs(int(f))
        nt, _c, _p = gmsh.model.mesh.getNodes(2, f, includeBoundary=True)
        nt = np.asarray(nt, dtype=np.int64)
        hit = nt[np.isin(nt, tags)]
        if len(hit) < 3:
            continue
        face_nodes[f] = {local[int(x)] for x in hit.tolist()}
        try:
            area = float(gmsh.model.occ.getMass(2, f))
            per = sum(float(gmsh.model.occ.getMass(1, abs(int(c))))
                      for _dc, c in gmsh.model.getBoundary([(2, f)], oriented=False, combined=False))
        except Exception:  # noqa: BLE001, S112 - a face the kernel cannot measure is never called narrow
            continue
        if per > 0:
            width[f] = 2.0 * area / per
            length[f] = per / 2.0
    forced = narrow_face_forced(xyz, tets, left, face_nodes, width, shape_limits()["aspect"])
    places, held = [], set()
    for f, els in sorted(forced.items()):
        cen = xyz[tets[els]].mean(axis=1)
        held |= set(els)
        places.append({"face": face_name(f) if face_name else f"Face_{f}", "elements": len(els),
                       "width_mm": round(width[f] / scale * 1000.0, 4), "length_mm": round(length[f] / scale * 1000.0, 2),
                       "at_mm": [round(float(x) / scale * 1000.0, 2) for x in cen.mean(axis=0)],
                       "points_m": [[float(x) / scale for x in c] for c in cen]})
    return places, held


def mend_shapes_model(gmsh, volumes, *, cusps_m=(), micro=(), targets=None, names_of=None, face_name=None,
                      scale: float = 1.0) -> list[dict]:
    """LAD-fea-20 on gmsh's own straight mesh, volume by volume (after the quality pass, before the elements are
    curved). A node on a CAD face or curve moves only along it (gmsh puts it back on the CAD and gives its place in
    the face's own coordinates), and only when that face or curve bounds this volume alone - a face shared with
    another part, an embedded one or a CAD corner never moves. `cusps_m`, `micro`: the plan's needle points and
    micro details (metres), whose elements PLAN-fea-10/12 set aside and are left to it. Returns one record per volume
    that held an element past a limit ([] for none)."""
    out: list[dict] = []
    cusps = np.asarray([list(c) for c in cusps_m or ()], dtype=float).reshape(-1, 3) * scale
    mpts = np.asarray([p for m in micro or () for p in (m.get("points_m") or [])], dtype=float).reshape(-1, 3) * scale
    all_tags = all_xyz = index = None
    for v in sorted({int(x) for x in volumes}):
        etags, enodes = gmsh.model.mesh.getElementsByType(4, v)
        if not len(etags):
            continue
        if all_tags is None:
            ntags, coords, _ = gmsh.model.mesh.getNodes(-1, -1)
            all_tags = np.asarray(ntags, dtype=np.int64)
            index = np.full(int(all_tags.max()) + 1, -1, dtype=np.int64)
            index[all_tags] = np.arange(len(all_tags))
            all_xyz = np.asarray(coords, dtype=float).reshape(-1, 3)
        conn = np.asarray(enodes, dtype=np.int64).reshape(-1, 4)
        used = np.unique(conn)
        xyz = all_xyz[index[used]]
        local = np.zeros(int(used.max()) + 1, dtype=np.int64)
        local[used] = np.arange(len(used))
        tets = local[conn]
        s = _scores_chunked(xyz, tets, targets)
        cand = np.flatnonzero(s < 1.0)
        if not len(cand):
            continue
        keep_out = np.zeros(len(tets), dtype=bool)
        keep_out[cand] = _keep_out(xyz, tets, cand, cusps, mpts)
        if not (~keep_out[cand]).any():
            continue
        inner, _c, _p = gmsh.model.mesh.getNodes(3, v, includeBoundary=False)
        locked = ~np.isin(used, np.asarray(inner, dtype=np.int64))
        # THE NODES THAT MAY SLIDE: on a CAD face (or a curve of such faces only) that bounds this volume alone
        on: dict[int, tuple[int, int]] = {}
        own_faces: set[int] = set()
        for _d, f in gmsh.model.getBoundary([(3, v)], oriented=False, combined=False):
            up, _down = gmsh.model.getAdjacencies(2, abs(f))
            if len(up) == 1 and "Discrete" not in gmsh.model.getType(2, abs(f)):
                own_faces.add(abs(f))
        emb = {int(t) for _d, t in gmsh.model.mesh.getEmbedded(3, v)} if hasattr(gmsh.model.mesh, "getEmbedded") else set()
        want = np.zeros(len(used), dtype=bool)
        want[np.unique(tets[cand[~keep_out[cand]]])] = True
        for f in sorted(own_faces - emb):
            nt, _c, _p = gmsh.model.mesh.getNodes(2, f, includeBoundary=False)
            for t in np.asarray(nt, dtype=np.int64).tolist():
                if t <= used.max() and want[local[t]] and used[local[t]] == t:
                    on[int(local[t])] = (2, f)
            for _d, c in gmsh.model.getBoundary([(2, f)], oriented=False, combined=False):
                c = abs(c)
                upc, _dn = gmsh.model.getAdjacencies(1, c)
                if all(int(g) in own_faces for g in upc) and "Discrete" not in gmsh.model.getType(1, c):
                    nt, _c, _p = gmsh.model.mesh.getNodes(1, c, includeBoundary=False)
                    for t in np.asarray(nt, dtype=np.int64).tolist():
                        if t <= used.max() and want[local[t]] and used[local[t]] == t:
                            on[int(local[t])] = (1, c)

        def slide(k: int, p, on=on):
            ent = on.get(k)
            if ent is None:
                return None
            try:
                q, _par = gmsh.model.getClosestPoint(ent[0], ent[1], [float(x) for x in p])
            except Exception:  # noqa: BLE001 - a face gmsh cannot project on keeps its nodes
                return None
            return np.asarray(q, dtype=float)

        x0 = xyz.copy()
        new_xyz, new_tets, rec = mend_shapes(xyz, tets, locked=locked, slide=slide if on else None, gmsh=gmsh,
                                             keep_out=keep_out, targets=targets, names_at=names_of)
        if not rec:
            continue
        left = np.asarray(rec.pop("_left", ()), dtype=np.int64)
        if scale != 1.0:
            for key in ("places", "left_places"):
                for p in rec.get(key) or []:
                    p["at_mm"] = [round(x / scale, 3) for x in p["at_mm"]]
        # WHAT THE CAD FORCES: an element left standing on a CAD face far narrower than the elements there (a strip a
        # few microns wide) cannot be shaped better while that face is in the CAD - it is set aside as a micro detail
        # (PLAN-fea-12), named, never counted as a mesh the mend could have made better
        try:
            forced, held = _forced_places(gmsh, new_xyz, new_tets, left, used, v, scale, face_name)
        except Exception:  # noqa: BLE001 - unmeasured: the elements stay counted
            forced, held = [], set()
        if forced:
            rec["forced"] = forced
            rest = np.asarray([e for e in left.tolist() if e not in held], dtype=np.int64)
            rec["left"] = int(len(rest))
            rec["mended"] = int(max(rec["elements"] - len(left), 0))
            rec.pop("left_places", None)
            if len(rest):
                lw = _clusters(new_xyz, new_xyz[new_tets[rest]].mean(axis=1))
                nm = names_of(np.asarray([w["at_m"] for w in lw])) if names_of is not None else [None] * len(lw)
                rec["left_places"] = [{"at_mm": [round(x / scale * 1000.0, 3) for x in w["at_m"]],
                                       "elements": w["elements"], **({"face": n} if n else {})}
                                      for w, n in zip(lw[:PLACES], nm[:PLACES], strict=False)]
        rec = {"volume": v, **rec}
        out.append(rec)
        if not rec.get("mended") and not rec.get("moved_inside") and not rec.get("moved_on_cad"):
            continue
        n_old = len(used)
        # the nodes on the CAD that moved: set where they are now, with their place on their face or curve
        slid = np.flatnonzero(locked & np.any(new_xyz[:n_old] != x0, axis=1))
        for k in slid.tolist():
            d, t = on[int(k)]
            q, par = gmsh.model.getClosestPoint(d, t, new_xyz[k].tolist())
            gmsh.model.mesh.setNode(int(used[k]), list(q), list(par))
            all_xyz[index[used[k]]] = q
        keep_inner = np.flatnonzero(~locked)
        live = np.zeros(len(new_xyz), dtype=bool)
        live[np.unique(new_tets)] = True
        tag_of = np.zeros(len(new_xyz), dtype=np.int64)
        tag_of[:n_old] = used
        fresh = np.flatnonzero(live[n_old:]) + n_old
        first = int(gmsh.model.mesh.getMaxNodeTag()) + 1
        tag_of[fresh] = first + np.arange(len(fresh))
        add = np.concatenate([keep_inner[live[keep_inner]], fresh])
        gmsh.model.mesh.clear([(3, v)])
        if len(add):
            gmsh.model.mesh.addNodes(3, v, tag_of[add].tolist(), new_xyz[add].ravel().tolist())
        gmsh.model.mesh.addElementsByType(v, 4, [], tag_of[new_tets].ravel().tolist())
        # the next volume reads the model's nodes again (this one's changed)
        all_tags = None
    return out


def shape_words(rec: dict) -> str:
    """LAD-fea-20 in plain words ('' when nothing was mended and nothing is left to say)."""
    if not rec or rec.get("widespread"):
        return ""
    said = "; ".join((f"{p['elements']} near {p['face']}" if p.get("face") else f"{p['elements']} at "
                      + ", ".join(f"{v:g}" for v in p["at_mm"]) + " mm") for p in (rec.get("places") or [])[:4])
    parts = []
    if rec.get("mended"):
        parts.append(f"{rec['mended']} stretched element(s) were reshaped where they were ({said}): nodes inside "
                     "the part moved, nodes on the surface slid along the CAD face, or the few elements round them "
                     "made again")
    if rec.get("left"):
        lp = rec.get("left_places") or []
        at = "; ".join((f"{p['elements']} near {p['face']}" if p.get("face") else f"{p['elements']} at "
                        + ", ".join(f"{v:g}" for v in p["at_mm"]) + " mm") for p in lp[:4])
        parts.append(f"{rec['left']} could not be reshaped in place and are delivered as they are ({at})")
    for p in rec.get("forced") or []:
        parts.append(f"{p['elements']} stand on {p['face']}, a CAD face only {p['width_mm']:g} mm wide "
                     f"({p['length_mm']:g} mm long), far narrower than the elements there: no element on it can be "
                     "better shaped while that strip is in the CAD, so they are set aside like a micro detail (stress "
                     "right at it is not resolved) - merge the strip into its neighbour in CAD for a clean mesh")
    return "; ".join(parts) + "." if parts else ""


def _figures(xyz: np.ndarray, tets: np.ndarray) -> dict:
    from meshpipeline.engines.fea_quality import element_measures

    if not len(tets):
        return {}
    a, lo, hi = 0.0, 180.0, 0.0
    for i in range(0, len(tets), 200_000):
        m = element_measures(xyz[tets[i:i + 200_000]])
        a, lo, hi = (max(a, float(m["aspect"].max())), min(lo, float(m["min_dihedral"].min())),
                     max(hi, float(m["max_dihedral"].max())))
    return {"aspect": round(a, 2), "min_dihedral": round(lo, 2), "max_dihedral": round(hi, 2)}


def words(rec: dict) -> str:
    """The mend in plain words ('' when nothing was mended)."""
    if not rec:
        return ""
    if rec.get("widespread"):
        return ""
    where = rec.get("places") or []
    said = "; ".join((f"{p['elements']} near {p['face']}" if p.get("face") else f"{p['elements']} at "
                      + ", ".join(f"{v:g}" for v in p["at_mm"]) + " mm") for p in where[:4])
    more = f" and {len(where) - 4} more places" if len(where) > 4 else ""
    if not rec.get("mended"):
        return ""
    return (f"{rec['mended']} flat element(s) were mended where they were ({said}{more}): the nodes inside the part "
            "were moved, or the few elements round them made again; the surface was not touched.")


__all__ = ["AIM", "FLOOR", "MEND_MAX_ELEMENTS", "MEND_MAX_SHARE", "RINGS", "RULE", "SHAPE_ALWAYS_LOCAL", "SHAPE_RULE",
           "mend", "mend_shapes", "mend_shapes_model", "narrow_face_forced", "shape_score", "shape_words", "sicn",
           "tri_aspect", "words"]
