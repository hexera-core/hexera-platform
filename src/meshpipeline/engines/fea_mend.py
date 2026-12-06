"""LAD-fea-19, MEND, NEVER REDO: a mesh that is valid but for a few flat or inside-out tetrahedra is mended
where they are, never thrown away for a whole new pass.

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


__all__ = ["AIM", "FLOOR", "MEND_MAX_ELEMENTS", "MEND_MAX_SHARE", "RINGS", "RULE", "mend", "sicn", "words"]
