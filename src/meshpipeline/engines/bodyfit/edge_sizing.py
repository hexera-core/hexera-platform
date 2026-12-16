# Responsibility: PLAN-cfd-10 - the hex core wall finer at the body's sharp edges: which CAD curves are sharp (the two faces
# beside them turn by more than SHARP_DEG), the wall cell each one asks for, and the gmsh fields that hold it there and
# grow back to the wall cell; the same edge test and size on a triangle skin (a wrapped wall), and the cell estimate's
# share of it.
# Owns: the edge rule's numbers (EDGE_DIV, EDGE_FLOOR_DIV, SHARP_DEG) and its record (`edges`).
# Boundaries: geometry only, deterministic - the CAD's own curves and faces, or the triangles; it meshes nothing and
# reads no file. gmsh is handed in by the caller (engines/bodyfit/bodyfit_mesh.py, internal_mesh.py).
# Collaborates with: engines/bodyfit/plan.py (the wall cell, the growth rate, the estimate), cad/alpha_wrap/remesh.py
# (the wrapped wall's size field), engines/gmsh/fea_adapter.size_fields (the FEA route's same Distance + Threshold).
"""PLAN-cfd-10: THE WALL IS FINER AT THE BODY'S SHARP EDGES.

A SHARP EDGE is a CAD curve between two wall faces whose outward normals turn by more than SHARP_DEG (the median of
SAMPLES points along it): trailing edges, tips, corners, fin roots. Curves touching anything but the wall (an opening,
the floor, the far-field box) are left out.

ITS SIZE: h_e = min(h / EDGE_DIV, t / 2), where h is the wall cell there and t the local thickness at the edge - the
narrower of its two faces' widths, read as 2 x area / perimeter (a blunt trailing edge's strip of thickness t reads
t, so it gets two cells across). Never under max(the plan's smallest cell, h / EDGE_FLOOR_DIV) - a knife edge cannot
ask for absurd cells - never over h.

THE FIELD: the curves of one size share a Distance field (sampled every half edge cell) and a Threshold on it: h_e out
to one h_e from the edge, then growing by EDGE_RATE (or the plan's growth rate when steeper) per unit distance back to
h ((h - h_e) / rate away: 2.5 wall cells for h / 4 at 0.3) - the wrapped wall's own grading (alpha_wrap.remesh.HGRAD,
1.3 a cell), so both walls grade the band alike. Rulebook 146: at the plan's 0.15 the band was 5 wall cells each side
and on small parts it was the whole wall (the flying car's panel cells 1.19 -> 0.35 mm beside 0.31 mm edge cells, 6x
the wall triangles, its faces past 70 90 -> 414 at the same 0.7-0.9% of the triangles). The smallest of the fields is
the background mesh size; gmsh's curvature sizing and the plan's caps stand beside it.

THE COST, for the estimate: each metre of sharp edge adds 2 (h - h_e)^2 / (TRI_AREA h^2 h_e rate) wall triangles over
a wall of h (both sides' graded bands, against the same bands at h). The edge length is measured on the staged
triangles (sharp_length).
"""
from __future__ import annotations

import logging
import math

import numpy as np

logger = logging.getLogger(__name__)

RULE = "PLAN-cfd-10"
#: the turn of the outward normals across a curve over which it is a sharp edge (degrees)
SHARP_DEG = 30.0
#: the edge cell against the wall cell, and the finest it may be made for a thin edge
EDGE_DIV = 4.0
#: rulebook 146: 16, not 8 - the wall cell is now 4x the narrowest width (PLAN-cfd-9, was 2x), and an eighth of it
#: made a thin trailing edge coarser with it (the NACA 0020's 1.11 -> 1.95 mm); a sixteenth keeps the edge where it was
EDGE_FLOOR_DIV = 16.0
#: points along each curve where the turn is read
SAMPLES = 5
#: the Distance field samples each curve at most this many times (a curve longer than that is sampled coarser)
SAMPLING_MAX = 4000
#: a wall triangle of size h covers this times h^2 (plan.TRI_AREA_PER_H2)
TRI_AREA = 0.433
#: the band's growth per unit distance from the edge cell back to the wall cell, at least (alpha_wrap.remesh.HGRAD - 1)
EDGE_RATE = 0.3


def switched(rows: list[dict], spec) -> list[dict]:
    """The sharp curves as the plan switches them: none when the sharp-edge refinement is off (spec sharp_edges
    False), each without its local thickness when the thin-edge refinement is off (thin_edges False: the edge cell
    is then h / EDGE_DIV, never half the thickness)."""
    if spec.get("sharp_edges") is False:
        return []
    if spec.get("thin_edges") is False:
        return [{**r, "width": None} for r in rows]
    return rows


def edge_size(h: float, width: float | None, floor: float, scale: float = 1.0) -> float:
    """PLAN-cfd-10: the wall cell at a sharp edge - h / EDGE_DIV, or half the local thickness `width` when that is
    smaller, never under max(floor, h / EDGE_FLOOR_DIV), never over h. ENG-tmp2: `scale` (an edge ask, under 1) makes
    the edge cell and its h / EDGE_FLOOR_DIV stop that share of what they were."""
    h = float(h)
    k = min(1.0, max(float(scale), 1e-3))
    s = k * h / EDGE_DIV
    if width is not None and math.isfinite(width) and width > 0.0:
        s = min(s, 0.5 * float(width))
    lo = max(float(floor), k * h / EDGE_FLOOR_DIV)
    return float(min(h, max(lo, s)))


def extra_triangles(edge_len: float, h: float, rate: float, *, h_e: float | None = None) -> float:
    """PLAN-cfd-10: the wall triangles `edge_len` of sharp edge adds over a wall of h (both sides' bands, graded from
    h_e at `rate` per unit distance back to h, against the same bands at h). Same length unit as h."""
    h = float(h)
    he = float(h_e) if h_e is not None else h / EDGE_DIV
    rate = max(float(rate), EDGE_RATE)
    if edge_len <= 0.0 or h <= 0.0 or he >= h:
        return 0.0
    return float(2.0 * edge_len * (h - he) ** 2 / (TRI_AREA * float(rate) * h * h * he))


def _consistent_normals(V: np.ndarray, F: np.ndarray):
    """(edges (k, 2) shared by exactly two triangles, their two triangles, the turn between their normals in degrees),
    each pair's normals made consistent locally (two triangles of one oriented sheet run their shared edge opposite
    ways; when they run it the same way one normal is turned), so the skin's global orientation does not matter."""
    F = np.asarray(F, np.int64)
    E = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    fid = np.tile(np.arange(len(F)), 3)
    fwd = E[:, 0] < E[:, 1]
    Es = np.sort(E, axis=1)
    o = np.lexsort((Es[:, 1], Es[:, 0]))
    Es, fs, fw = Es[o], fid[o], fwd[o]
    same = np.all(Es[1:] == Es[:-1], axis=1)
    # only edges shared by exactly two triangles
    start = np.flatnonzero(np.r_[True, ~same])
    count = np.diff(np.r_[start, len(Es)])
    two = start[count == 2]
    a, b = fs[two], fs[two + 1]
    n = np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]])
    n = n / np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    flip = np.where(fw[two] == fw[two + 1], -1.0, 1.0)
    c = np.einsum("ij,ij->i", n[a], n[b]) * flip
    ang = np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))
    return Es[two], np.stack([a, b], axis=1), ang


def sharp_length(tris: np.ndarray, *, deg: float = SHARP_DEG) -> float:
    """PLAN-cfd-10: the total length of the sharp edges of a triangle set (k, 3, 3) - its edges where the two triangles'
    normals turn by more than `deg` - in its own unit. On a coarse tessellation a tightly curved strip (a leading edge
    over few facets) reads as edges too: the estimate counts it with them."""
    t = np.asarray(tris, float).reshape(-1, 3, 3)
    if not len(t):
        return 0.0
    from meshpipeline.cad.alpha_wrap.mesh_ops import weld
    diag = float(np.linalg.norm(np.ptp(t.reshape(-1, 3), axis=0)))
    V, F = weld(t, tol=1e-9 * max(diag, 1e-300))
    if not len(F):
        return 0.0
    E, _pairs, ang = _consistent_normals(V, F)
    k = ang > float(deg)
    return float(np.linalg.norm(V[E[k, 0]] - V[E[k, 1]], axis=1).sum())


#: PLAN-cfd-902 (placeholder id), THE ESTIMATE COUNTS THE CURVED FACES' CELLS. The plan priced a wall of plain wall
#: cells plus the sharp edges' bands; the curved faces' finer cells (CURVATURE_POINTS a turn, down to curve_floor) and
#: their grading were left out - the Windsor body planned 0.36-0.42 M cells and built 1.45-1.56 M (dev and lab, 2 Dec).
#: Read on the staged triangles: each smooth edge's turn over the distance between its two triangles' centres is the
#: curvature there; a triangle's cell is 2 pi / (points x curvature) between the floor and h, then no cell is more than
#: `rate` per unit distance coarser than its neighbour's (the grading field, PLAN-cfd-901).
def curve_sizes(tris: np.ndarray, *, points: float = 48.0, deg: float = SHARP_DEG) -> dict:
    """PLAN-cfd-902: per staged triangle its area and the cell its curvature asks (inf on flat ones), with the
    neighbour pairs and their centres' distances - the part of the count that does not depend on the wall cell."""
    t = np.asarray(tris, float).reshape(-1, 3, 3)
    if not len(t):
        return {"area": np.zeros(0), "size": np.zeros(0), "tris": np.zeros((0, 3, 3))}
    from meshpipeline.cad.alpha_wrap.mesh_ops import weld
    diag = float(np.linalg.norm(np.ptp(t.reshape(-1, 3), axis=0)))
    V, F = weld(t, tol=1e-9 * max(diag, 1e-300))
    area = 0.5 * np.linalg.norm(np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]), axis=1)
    if not len(F):
        return {"area": area, "size": np.full(len(area), np.inf), "tris": np.zeros((0, 3, 3))}
    E, pairs, ang = _consistent_normals(V, F)
    # the turn's run: half of each triangle's width across the shared edge (2 x area / edge), summed - a facet strip's
    # own width on a cylinder or a fillet, whose long facets' centres stand anywhere along it
    el = np.linalg.norm(V[E[:, 1]] - V[E[:, 0]], axis=1)
    dist = (area[pairs[:, 0]] + area[pairs[:, 1]]) / np.maximum(el, 1e-300)
    smooth = (ang <= float(deg)) & (ang > 0.25) & (dist > 0)
    kap = np.zeros(len(F))
    k_e = np.radians(ang[smooth]) / dist[smooth]
    for j in (0, 1):
        np.maximum.at(kap, pairs[smooth, j], k_e)
    size = np.where(kap > 0, 2.0 * math.pi / (float(points) * np.maximum(kap, 1e-300)), np.inf)
    return {"area": area, "size": size, "tris": V[F]}


#: PLAN-cfd-902: the staged triangles are split until no edge is over this share of the wall cell before the grading is
#: read (a staged facet is often many wall cells long, and its centre alone misses the graded band beside a fillet),
#: at most this many pieces; each piece is graded against its nearest GRADE_NEIGHBOURS pieces
SPLIT_SHARE = 0.5
SPLIT_MAX = 1_500_000
GRADE_NEIGHBOURS = 10


def _split_until(t: np.ndarray, size: np.ndarray, edge: float) -> tuple[np.ndarray, np.ndarray]:
    """Triangles (k, 3, 3) split at their edge midpoints into four until no edge is longer than `edge` (or SPLIT_MAX
    pieces), each piece keeping its parent's size."""
    for _ in range(12):
        L = np.max(np.linalg.norm(t - np.roll(t, 1, axis=1), axis=2), axis=1)
        big = L > edge
        if not big.any() or len(t) + 3 * int(big.sum()) > SPLIT_MAX:
            break
        a, b, c = t[big, 0], t[big, 1], t[big, 2]
        ab, bc, ca = 0.5 * (a + b), 0.5 * (b + c), 0.5 * (c + a)
        kids = np.concatenate([np.stack(x, axis=1) for x in ((a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca))])
        t = np.concatenate([t[~big], kids])
        size = np.concatenate([size[~big], np.tile(size[big], 4)])
    return t, size


def curve_extra_triangles(cs: dict, h: float, floor: float, *, rate: float = EDGE_RATE, passes: int = 400) -> float:
    """PLAN-cfd-902: the wall triangles the curved faces and their grading add over a wall of plain h cells (the
    staged triangles' unit). `cs` from curve_sizes."""
    area = cs["area"]
    if not len(area) or h <= 0:
        return 0.0
    from scipy.spatial import cKDTree
    t, s = _split_until(cs["tris"], np.clip(cs["size"], curve_floor(h, floor), float(h)), SPLIT_SHARE * float(h))
    a = 0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1)
    c = t.mean(axis=1)
    k = min(GRADE_NEIGHBOURS + 1, len(c))
    d, nb = cKDTree(c).query(c, k=k)
    d, nb = np.atleast_2d(d)[:, 1:], np.atleast_2d(nb)[:, 1:]
    r = max(float(rate), 1e-9)
    if not (s < float(h)).any():
        return 0.0
    if nb.size:
        for _ in range(int(passes)):
            new = np.minimum(s, (s[nb] + r * d).min(axis=1))
            if np.allclose(new, s, rtol=1e-6, atol=0.0):
                break
            s = new
    return float(max(0.0, (a / (TRI_AREA * s * s)).sum() - a.sum() / (TRI_AREA * float(h) ** 2)))


def skin_edges(V: np.ndarray, F: np.ndarray, *, deg: float = SHARP_DEG) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """PLAN-cfd-10 on a triangle skin (a wrapped wall): (the sharp edges (k, 2), their two triangles (k, 2), the turn
    in degrees), the same test as the CAD's curves."""
    E, pairs, ang = _consistent_normals(np.asarray(V, float), F)
    k = ang > float(deg)
    return E[k], pairs[k], ang[k]


def _face_width(gmsh, s: int, cache: dict) -> float:
    """A CAD face's width: 2 x its area / its perimeter (a strip of width t and any length reads about t)."""
    if s not in cache:
        area = float(gmsh.model.occ.getMass(2, s))
        per = sum(float(gmsh.model.occ.getMass(1, abs(int(c))))
                  for _d, c in gmsh.model.getBoundary([(2, s)], combined=False, oriented=False))
        cache[s] = 2.0 * area / per if per > 0 else math.inf
    return cache[s]


def sharp_curves(gmsh, wall: set[int] | None = None, *, deg: float = SHARP_DEG) -> list[dict]:
    """PLAN-cfd-10: the model's sharp curves - [{curve, deg (the median turn), length, width (the local thickness: the
    narrower adjacent face's width)}], in curve order. `wall`: the wall's surface tags (None = every surface); a curve
    touching any other surface is left out, as is one with other than two surfaces beside it."""
    out: list[dict] = []
    widths: dict[int, float] = {}
    xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(-1, -1)
    diag = math.dist((xmin, ymin, zmin), (xmax, ymax, zmax))
    for _d, c in gmsh.model.getEntities(1):
        up = [int(s) for s in gmsh.model.getAdjacencies(1, c)[0]]
        if len(up) != 2 or up[0] == up[1] or (wall is not None and not set(up) <= wall):
            continue
        try:
            length = float(gmsh.model.occ.getMass(1, c))
        except Exception:  # noqa: BLE001 - a curve the kernel cannot measure is not sized
            logger.debug("edge_sizing: curve %s not measured", c, exc_info=True)
            continue
        if not length > 1e-9 * diag:
            continue
        lo, hi = gmsh.model.getParametrizationBounds(1, c)
        turns = []
        for u in np.linspace(float(lo[0]), float(hi[0]), SAMPLES + 2)[1:-1]:
            p = gmsh.model.getValue(1, c, [float(u)])
            try:
                n = [np.asarray(gmsh.model.getNormal(s, gmsh.model.getParametrization(2, s, p)), float)[:3]
                     for s in up]
            except Exception:  # noqa: BLE001 - a point the faces cannot be read at is not counted
                logger.debug("edge_sizing: curve %s not read at %s", c, u, exc_info=True)
                continue
            m = np.linalg.norm(n[0]) * np.linalg.norm(n[1])
            if m > 0:
                cos = float(np.dot(n[0], n[1])) / float(m)
                turns.append(math.degrees(math.acos(max(-1.0, min(1.0, cos)))))
        if not turns:
            continue
        turn = float(np.median(turns))
        if turn > float(deg):
            out.append({"curve": int(c), "deg": round(turn, 2), "length": length,
                        "width": min(_face_width(gmsh, s, widths) for s in up)})
    return out


def short_curve_rows(gmsh, *, h: float, floor: float, wall: set[int] | None = None) -> list[dict]:
    """The curves shorter than the wall cell `h` (touching the wall when `wall` is given), each with the size it
    holds: half its length, never under `floor` - [{curve, size, length}]. With MeshSizeExtendFromBoundary off (the
    edge cells stay at the edges), these fields keep what that extension did for small details."""
    out: list[dict] = []
    for _d, c in gmsh.model.getEntities(1):
        if wall is not None and not {int(s) for s in gmsh.model.getAdjacencies(1, c)[0]} & wall:
            continue
        try:
            length = float(gmsh.model.occ.getMass(1, c))
        except Exception:  # noqa: BLE001 - a curve the kernel cannot measure is not sized
            logger.debug("edge_sizing: short curve %s not measured", c, exc_info=True)
            continue
        if 0.0 < length < float(h):
            out.append({"curve": int(c), "size": max(float(floor), 0.5 * length), "length": length})
    return out


def short_fields(gmsh, rows: list[dict], *, h: float, rate: float) -> tuple[list[int], dict]:
    """The short curves' fields: one Distance + Threshold per half-octave of size (rounded down to 2^(k/2)), the
    size out to one size, growing at `rate` to `h`, nothing past it."""
    groups: dict[float, list[int]] = {}
    for r in rows:
        k = math.floor(2.0 * math.log2(float(r["size"])))
        groups.setdefault(2.0 ** (k / 2.0), []).append(int(r["curve"]))
    ids: list[int] = []
    field = gmsh.model.mesh.field
    for s, cs in sorted(groups.items()):
        if s >= float(h) * 0.999:
            continue
        dist = field.add("Distance")
        field.setNumbers(dist, "CurvesList", sorted(cs))
        field.setNumber(dist, "Sampling", 20)
        ids.append(_threshold(gmsh, dist, s, float(h), rate))
    return ids, {"short_curves": len(rows), "short_groups": len(ids)}


def _threshold(gmsh, dist: int, size: float, h: float, rate: float) -> int:
    """`size` out to one size from the Distance field `dist`, growing by `rate` per unit distance to `h`, and no
    value at all past that (StopAtDistMax: a far-field box or floor keeps its own sizes)."""
    field = gmsh.model.mesh.field
    th = field.add("Threshold")
    field.setNumber(th, "InField", dist)
    field.setNumber(th, "SizeMin", float(size))
    field.setNumber(th, "SizeMax", float(h))
    field.setNumber(th, "DistMin", float(size))
    field.setNumber(th, "DistMax", float(size) + (float(h) - float(size)) / max(float(rate), 1e-6))
    field.setNumber(th, "StopAtDistMax", 1)
    return th


#: LAD-cfd-tmp7, THE EDGE CELLS IN STEPS: the edge cells are rounded down to steps of 2^(1/EDGE_BINS_PER_OCTAVE)
#: (at most 16% finer, never under the floor), so the curves share a handful of fields. Every size gmsh asks walks
#: every field: a 3,061-curve vehicle with fins, a propeller and its screws had 210 edge sizes (one per thickness, to
#: four figures) - 436 fields - and its wall took 38 minutes, the curves alone over 10 (lab: 8 s with no fields, 53 s
#: without the edge fields)
RULE_BINS = "LAD-cfd-tmp7"
EDGE_BINS_PER_OCTAVE = 4
#: LAD-cfd-tmp19: a size this little under a step is that step. An edge cell of 0.999 (a wall cell over a divisor, to
#: rounding) is 1.0, not the 0.84 under it: on the external proof set a tee pipe went from 145 k to 234 k cells on
#: that rounding alone
RULE_STEP_SLACK = "LAD-cfd-tmp19"
STEP_SLACK = 0.02


def size_step(size: float, lo: float) -> float:
    """LAD-cfd-tmp7: `size` rounded down to its step (2^(k / EDGE_BINS_PER_OCTAVE)), never under `lo`; a size within
    STEP_SLACK under a step keeps that step (LAD-cfd-tmp19)."""
    s = float(size)
    if s <= 0.0:
        return s
    k = math.floor(EDGE_BINS_PER_OCTAVE * math.log2(s * (1.0 + STEP_SLACK)) + 1e-9)
    return float(max(float(lo), 2.0 ** (k / EDGE_BINS_PER_OCTAVE)))


def edge_fields(gmsh, rows: list[dict], *, h: float, floor: float, rate: float,
                local=None, scale: float = 1.0) -> tuple[list[int], dict]:
    """PLAN-cfd-10: the gmsh fields for the sharp curves `rows` (sharp_curves): curves of one edge size share a
    Distance field and a Threshold (the size out to one edge cell, then growing by `rate` per unit distance to the
    wall cell). `local(curve) -> h` gives the wall cell at a curve (the internal size law), else `h` everywhere.
    `scale`: ENG-tmp2's edge ask (edge_size). The edge cells come in steps (size_step, LAD-cfd-tmp7). Returns (the
    Threshold fields, the record)."""
    rate = max(float(rate), EDGE_RATE)
    groups: dict[tuple[float, float], list[dict]] = {}
    for r in rows:
        hc = float(local(r["curve"])) if local is not None else float(h)
        he = edge_size(hc, r.get("width"), floor, scale)
        if he >= hc * 0.999:
            continue
        # LAD-cfd-tmp7: one field per step of size (repeatable: the same curves give the same fields)
        he = size_step(he, max(float(floor), hc / EDGE_FLOOR_DIV))
        key = (float(f"{he:.4g}"), float(f"{hc:.4g}"))
        groups.setdefault(key, []).append(r)
    ids: list[int] = []
    rec: dict = {"rule": RULE, "sharp_deg": SHARP_DEG, "curves": len(rows), "band_rate": rate, "ask_scale": float(scale),
                 "sized_curves": sum(len(v) for v in groups.values()),
                 "length": round(sum(float(r["length"]) for v in groups.values() for r in v), 6), "groups": []}
    field = gmsh.model.mesh.field
    for (he, hc), rs in sorted(groups.items()):
        longest = max(float(r["length"]) for r in rs)
        n = int(min(SAMPLING_MAX, max(20, math.ceil(longest / (0.5 * he)))))
        dist = field.add("Distance")
        field.setNumbers(dist, "CurvesList", sorted(int(r["curve"]) for r in rs))
        field.setNumber(dist, "Sampling", n)
        ids.append(_threshold(gmsh, dist, he, hc, rate))
        rec["groups"].append({"edge_cell": he, "wall_cell": hc, "curves": len(rs), "sampling": n,
                              "length": round(sum(float(r["length"]) for r in rs), 6)})
    return ids, rec


#: rulebook 146: the edge cells never cost a wall. A wall meshed with them whose triangle edges are shared by more than
#: two triangles (a thin blade's two edges converging: both its faces close the last sliver with the same chord) is
#: meshed again without the edge cells on the curves those edges touch, and - still shared - once with none, as the
#: wall was before PLAN-cfd-10. The lab 7-blade propeller: 7 such chords between its blades' two edges near the tips,
#: hex core stepped aside to a wrapped wall (84 min against 26); without the edge cells there, none.
SHARED_RETRIES = 2


def shared_edge_curves(gmsh, T: np.ndarray) -> tuple[int, set[int]]:
    """(triangle edges of `T` (gmsh node tags) shared by more than two triangles, the curves their points lie on)."""
    T = np.asarray(T, np.int64)
    if not len(T):
        return 0, set()
    e = np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    u, c = np.unique(e, axis=0, return_counts=True)
    bad = u[c > 2]
    curves: set[int] = set()
    for n in np.unique(bad.ravel()):
        _x, _p, dim, tag = gmsh.model.mesh.getNode(int(n))
        if dim == 1:
            curves.add(int(tag))
        elif dim == 0:
            up, _down = gmsh.model.getAdjacencies(0, int(tag))
            curves |= {int(x) for x in up}
    return int(len(bad)), curves


def retry_rows(used: list[dict], curves: set[int], tries: int) -> list[dict] | None:
    """The edge rows for the next wall try after one with shared edges (SHARED_RETRIES), or None for no retry: first
    without the curves the shared edges touch, then with none."""
    if tries >= SHARED_RETRIES or not used:
        return None
    hit = curves & {int(r["curve"]) for r in used}
    if hit and tries < SHARED_RETRIES - 1:
        return [r for r in used if int(r["curve"]) not in hit]
    return []


def clear_fields(gmsh) -> None:
    """Every mesh size field and the mesh itself removed, for a wall meshed again."""
    gmsh.model.mesh.clear()
    for f in list(gmsh.model.mesh.field.list()):
        gmsh.model.mesh.field.remove(int(f))


#: PLAN-cfd-901 (placeholder id), THE WALL GRADES SMOOTHLY AND ITS CURVES STOP AT A SIXTEENTH. (1) gmsh's curvature
#: sizing asks 48 cells a turn on every curved face, down to the plan's smallest cell (the body's size / 4000): the
#: Windsor body's 1 mm fillets at its pins took 0.26 mm cells - 128,148 of its 209,388 wall triangles under 0.5 mm,
#: the wall 12x finer than planned, its cells 4.3x the plan (dev, 2 Dec). The curved faces' cells now stop where the
#: sharp edges' do (EDGE_FLOOR_DIV: a sixteenth of the wall cell). (2) Each face's cells now grow from its curves'
#: cells at EDGE_RATE per unit distance (gmsh's Extend field) instead of jumping: with no spreading across faces
#: (PLAN-cfd-10) a fillet's fine curve cells met the flat face's wall cells head on, a 7.7x jump across one edge and a
#: band of slivers along every smooth face boundary (lab, Windsor: neighbour size jump p99 2.68 -> 1.38, max 7.68 ->
#: 2.22; smallest triangle angle p01 9.2 -> 36.7 deg; 209,392 -> 109,072 triangles).
RULE_SMOOTH = "PLAN-cfd-901"
RULE_ESTIMATE = "PLAN-cfd-902"
CURVE_FLOOR_DIV = EDGE_FLOOR_DIV


def curve_floor(h: float, floor: float, scale: float = 1.0) -> float:
    """PLAN-cfd-901: the smallest wall cell the curvature sizing may ask - max(the plan's floor, h / CURVE_FLOOR_DIV);
    ENG-tmp2: an edge ask's `scale` (under 1) lowers the h / CURVE_FLOOR_DIV stop by that share."""
    k = min(1.0, max(float(scale), 1e-3))
    return float(min(float(h), max(float(floor), k * float(h) / CURVE_FLOOR_DIV)))


def grade_field(gmsh, *, h: float, floor: float, surfaces: list[int] | None = None, rate: float = EDGE_RATE) -> int:
    """PLAN-cfd-901: a field growing each surface's cells from its curves' cells to `h` at `rate` per unit distance
    (gmsh Extend, linear). `surfaces`: only these (others get no bound from it); None = every surface."""
    field = gmsh.model.mesh.field
    if surfaces is None:
        curves = [c for _d, c in gmsh.model.getEntities(1)]
    else:
        cs: set[int] = set()
        for s in surfaces:
            cs.update(int(abs(c)) for c in gmsh.model.getAdjacencies(2, int(s))[1])
        curves = sorted(cs)
    f = field.add("Extend")
    field.setNumbers(f, "CurvesList", curves)
    field.setNumber(f, "DistMax", max(float(h) - float(floor), 0.0) / max(float(rate), 1e-9))
    field.setNumber(f, "SizeMax", float(h))
    field.setNumber(f, "Power", 1.0)
    if surfaces is None:
        return f
    r = field.add("Restrict")
    field.setNumber(r, "InField", f)
    field.setNumbers(r, "SurfacesList", [int(s) for s in surfaces])
    field.setNumbers(r, "CurvesList", curves)
    return r


def set_background(gmsh, ids: list[int]) -> int | None:
    """The smallest of `ids` as gmsh's background mesh size (None when there is none)."""
    if not ids:
        return None
    f = ids[0]
    if len(ids) > 1:
        f = gmsh.model.mesh.field.add("Min")
        gmsh.model.mesh.field.setNumbers(f, "FieldsList", ids)
    gmsh.model.mesh.field.setAsBackgroundMesh(f)
    return f


def edge_cells_on(gmsh, rows: list[dict], *, probe: int = 64) -> dict:
    """The record of what was built along the sharp curves: per curve the mean wall segment length along it (its 1D
    mesh) - summed as the smallest, median and largest over the sharp curves (model units)."""
    seg = []
    for r in rows[:probe]:
        _t, nodes = gmsh.model.mesh.getElementsByType(1, int(r["curve"]))
        k = len(nodes) // 2
        if k:
            seg.append(float(r["length"]) / k)
    if not seg:
        return {}
    return {"edge_segment_min": round(min(seg), 6), "edge_segment_median": round(float(np.median(seg)), 6),
            "edge_segment_max": round(max(seg), 6)}


def finest_edge(rec: dict | None) -> float | None:
    """The smallest edge cell the record's fields ask (None when no edge was sized)."""
    g = [float(x["edge_cell"]) for x in ((rec or {}).get("groups") or [])]
    return min(g) if g else None


__all__ = ["SHARED_RETRIES", "clear_fields", "retry_rows", "shared_edge_curves", "finest_edge", "short_curve_rows", "short_fields", "EDGE_DIV", "EDGE_RATE", "EDGE_FLOOR_DIV", "RULE", "SHARP_DEG", "edge_cells_on", "edge_fields", "edge_size",
           "extra_triangles", "set_background", "sharp_curves", "sharp_length", "skin_edges"]
