# Responsibility: AILOOP-1 - find the ugly places of a delivered shell mesh, the way a person scanning it would: triangles, knots, bad corners, size jumps, holes without clean rings, rows that bend.
# Owns: the per-element badness, the per-node valence, the clusters that become regions (worst first, each with a surface rectangle and plain-word facts), the hole list with ring state, the row bends and the whole-mesh summary.
# Boundaries: pure and deterministic over a ShellMesh (millimetres); changes nothing. The element figures are shell_quality's own (quad_measures, tria_measures, nastran_past); the region edge is shell_region_tools.region_boundary.
# Collaborates with: engines/shell_ai_loop (calls find() before every decision), engines/shell_ai_pictures (frames each region), engines/shell_ai_decide (puts the facts in the prompt).
"""AILOOP-1: THE FINDER.

    F = find(mesh)
    F.regions[0]          the worst area: elements, score, rectangle (centre, normal, u_dir, half_u, half_v), facts
    F.holes               every hole: rim nodes, size, rings (full / broken / none), triangles near it
    F.bends               every place rows bend (a regular node whose opposite edges turn)
    F.summary             triangle share, knots, holes without rings, Nastran past, regions flagged

Everything here is decided by measured figures and fixed thresholds; the same mesh gives the same findings, in the
same order, byte for byte.
"""
from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from meshpipeline.engines import shell_ai_look as LK
from meshpipeline.engines.shell_mesh import ShellMesh

RULE = "AILOOP-1"

#: an element at or above this badness is flagged (a triangle is 1.0; one knot node adds KNOT_WEIGHT)
FLAG_AT = 0.6
#: each irregular inside node (not 4 quads round it) adds this to every element round it
KNOT_WEIGHT = 0.25
#: a regular node whose opposite edges turn by more than this (degrees, in the surface) is a row bend
BEND_DEG = 30.0
#: a bend adds at most this to the quads round it
BEND_WEIGHT = 0.3
#: neighbouring element sizes (square root of area) jumping by more than this ratio count against both
SIZE_JUMP = 1.8
#: the most regions one find() reports (worst first)
MAX_REGIONS = 12
#: the rings counted round a hole at most
MAX_RINGS = 3
#: the region handed to a tool is the flagged cluster plus this many layers round it
REGION_PAD = 1


# ------------------------------------------------------------------------------------------------ objects
@dataclass
class Hole:
    label: str
    nodes: list[int]                 # rim node indices, in order round the hole
    centre: tuple[float, float, float]
    across_mm: float                 # largest distance across the rim
    rings: int                       # full quad rings round it (0..MAX_RINGS)
    state: str                       # "full" (>= 1 ring), "broken" (ring 1 nearly whole), "none"
    trias_near: int                  # triangles within two layers of the rim
    knots_near: int                  # irregular inside nodes within two layers of the rim
    kind: str = "hole"               # "hole", or "slit": a long thin free-edge loop - a tear where the mesh is not joined
    fill: float = 1.0                # 4 pi area / perimeter^2 of the rim (1 round, 0.79 square, near 0 a slit)
    look: list[str] = field(default_factory=list)    # AILOOP-12 washer flags: see shell_ai_look.WasherLook.flags
    look_words: list[str] = field(default_factory=list)


@dataclass
class Bend:
    centre: tuple[float, float, float]
    nodes: list[int]
    worst_deg: float


@dataclass
class Region:
    label: str
    elements: tuple[int, ...]        # the flagged cluster grown by REGION_PAD (what a tool would redo)
    core: tuple[int, ...]            # the flagged elements themselves
    score: float
    centre: tuple[float, float, float]
    normal: tuple[float, float, float]
    u_dir: tuple[float, float, float]
    half_u_mm: float
    half_v_mm: float
    measures: dict = field(default_factory=dict)
    facts: list[str] = field(default_factory=list)
    holes: list[str] = field(default_factory=list)
    four_sided: bool = False
    sides: list[int] = field(default_factory=list)
    signature: str = ""
    patch: int = -1                  # the patch the region mostly lies on
    kind: str = "box"                # hole | slit | strip | panel | box | junction | panel_rows (a whole face part)
    faces: list[str] = field(default_factory=list)   # the CAD faces it lies on (two for a junction)
    hole: str = ""                   # kind hole / slit: the label of the hole it is round
    tints: dict = field(default_factory=dict)        # AILOOP-12 flag -> elements tinted in its colour in a close-up


@dataclass
class Findings:
    regions: list[Region]
    holes: list[Hole]
    bends: list[Bend]
    summary: dict
    badness: np.ndarray              # (elements,) the per-element badness
    irregular: np.ndarray            # (nodes,) bool: irregular inside node
    patch: np.ndarray | None = None  # (elements,) patch id (one CAD face, no feature line inside)
    labels: list[str] | None = None  # (elements,) the CAD face each element lies on
    shape: dict | None = None        # patch id -> (area mm2, perimeter mm)
    washers: dict = field(default_factory=dict)      # AILOOP-12: hole label -> shell_ai_look.WasherLook
    panels: list = field(default_factory=list)       # AILOOP-12: every face part judged as a panel (PanelLook)


# ------------------------------------------------------------------------------------------------ basics
def conn_of(mesh: ShellMesh) -> list[list[int]]:
    """Element connectivity, quads first then triangles (the ids shell_region_tools uses)."""
    return [list(map(int, q)) for q in np.asarray(mesh.quads).reshape(-1, 4)] + \
           [list(map(int, t)) for t in np.asarray(mesh.trias).reshape(-1, 3)]


def _unit(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(n, 1e-300)


def element_geometry(mesh: ShellMesh, conn: list[list[int]]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(centres, unit normals, areas) of every element."""
    X = np.asarray(mesh.xyz, dtype=float)
    C = np.zeros((len(conn), 3))
    N = np.zeros((len(conn), 3))
    A = np.zeros(len(conn))
    for e, c in enumerate(conn):
        P = X[c]
        C[e] = P.mean(axis=0)
        n = np.cross(P[2] - P[0], P[-1] - P[1]) if len(c) == 4 else np.cross(P[1] - P[0], P[2] - P[0])
        a = float(np.linalg.norm(n))
        A[e] = 0.5 * a
        N[e] = n / max(a, 1e-300)
    return C, N, A


def _edges(conn: list[list[int]]) -> dict[tuple[int, int], list[int]]:
    out: dict[tuple[int, int], list[int]] = {}
    for e, c in enumerate(conn):
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            out.setdefault((min(a, b), max(a, b)), []).append(e)
    return out


def _node_elems(conn: list[list[int]], n: int) -> list[list[int]]:
    out: list[list[int]] = [[] for _ in range(n)]
    for e, c in enumerate(conn):
        for v in c:
            out[v].append(e)
    return out


def _free_loops(edges: dict[tuple[int, int], list[int]]) -> list[list[int]]:
    """Edges used by one element, chained into loops (deterministic: from the smallest node)."""
    adj: dict[int, list[int]] = {}
    for (a, b), es in edges.items():
        if len(es) == 1:
            adj.setdefault(a, []).append(b)
            adj.setdefault(b, []).append(a)
    for v in adj:
        adj[v].sort()
    used: set[tuple[int, int]] = set()
    loops = []
    for a0 in sorted(adj):
        for b0 in adj[a0]:
            if (min(a0, b0), max(a0, b0)) in used:
                continue
            lp = [a0]
            prev, cur = a0, b0
            used.add((min(a0, b0), max(a0, b0)))
            while cur != a0:
                lp.append(cur)
                nxt = [w for w in adj[cur] if (min(cur, w), max(cur, w)) not in used]
                if not nxt:
                    break
                w = nxt[0]
                used.add((min(cur, w), max(cur, w)))
                prev, cur = cur, w
            del prev
            if len(lp) >= 3:
                loops.append(lp)
    return loops


def _components(conn: list[list[int]], n: int) -> np.ndarray:
    parent = list(range(n))

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for c in conn:
        r0 = root(c[0])
        for v in c[1:]:
            r = root(v)
            if r != r0:
                parent[max(r, r0)] = min(r, r0)
                r0 = min(r, r0)
    return np.asarray([root(v) for v in range(n)])


def _fmt(p) -> str:
    return "(" + ", ".join(f"{float(x):.1f}" for x in p) + ")"


# ------------------------------------------------------------------------------------------------ measures
def element_badness(mesh: ShellMesh, conn: list[list[int]], node_el: list[list[int]],
                    edges: dict[tuple[int, int], list[int]], interior: np.ndarray, areas: np.ndarray
                    ) -> tuple[np.ndarray, np.ndarray, dict]:
    """(badness per element, irregular inside node mask, raw figures)."""
    from meshpipeline.engines import shell_quality as SQ
    X = np.asarray(mesh.xyz, dtype=float)
    nq = len(mesh.quads)
    ne = len(conn)
    bad = np.zeros(ne)
    figs: dict = {}
    past = SQ.nastran_past(mesh) if ne else np.zeros(0, dtype=bool)
    if nq:
        q = SQ.quad_measures(X, np.asarray(mesh.quads), extra=True)
        figs["quad"] = q
        b = np.zeros(nq)
        b += np.clip((45.0 - q["min_angle_quad"]) / 15.0, 0, 1)
        b += np.clip((q["max_angle_quad"] - 135.0) / 15.0, 0, 1)
        b += np.clip((q["aspect"] - 4.0) / 4.0, 0, 1)
        b += np.clip((q["warp_deg"] - 10.0) / 10.0, 0, 1)
        b += np.clip((0.6 - q["jacobian"]) / 0.3, 0, 1)
        bad[:nq] += b
    if ne - nq:
        t = SQ.tria_measures(X, np.asarray(mesh.trias))
        figs["tria"] = t
        bad[nq:] += 1.0 + 0.5 * (t["min_angle_tria"] < 30.0)
    bad += past.astype(float)
    # size jumps across shared edges
    size = np.sqrt(np.maximum(areas, 1e-300))
    jump = np.ones(ne)
    for es in edges.values():
        if len(es) == 2:
            a, b2 = es
            r = max(size[a], size[b2]) / max(min(size[a], size[b2]), 1e-300)
            jump[a] = max(jump[a], r)
            jump[b2] = max(jump[b2], r)
    figs["jump"] = jump
    bad += np.clip((jump - SIZE_JUMP) / 1.2, 0, 1)
    # knots: inside nodes without exactly four quads round them
    irregular = np.zeros(len(X), dtype=bool)
    for v in np.flatnonzero(interior):
        els = node_el[v]
        nt = sum(1 for e in els if e >= nq)
        if nt or len(els) != 4:
            irregular[v] = True
    for v in np.flatnonzero(irregular):
        for e in node_el[v]:
            bad[e] += KNOT_WEIGHT
    figs["past"] = past
    return bad, irregular, figs


def row_bends(mesh: ShellMesh, conn: list[list[int]], node_el: list[list[int]], interior: np.ndarray,
              irregular: np.ndarray, normals: np.ndarray) -> dict[int, float]:
    """node -> bend (degrees): at a regular inside node, how far each pair of opposite edges is from straight,
    measured in the surface's tangent plane there (so a row running round a fillet is not a bend)."""
    X = np.asarray(mesh.xyz, dtype=float)
    out: dict[int, float] = {}
    for v in np.flatnonzero(interior & ~irregular):
        els = node_el[v]
        nbr_pairs = []
        for e in els:
            c = conn[e]
            k = c.index(v)
            nbr_pairs.append((c[k - 1], c[(k + 1) % 4]))
        nbrs = sorted({w for p in nbr_pairs for w in p})
        if len(nbrs) != 4:
            continue
        n = _unit(np.sum(normals[els], axis=0))
        worst = 0.0
        for a in nbrs:
            share = {w for p in nbr_pairs if a in p for w in p if w != a}
            opp = [w for w in nbrs if w != a and w not in share]
            if len(opp) != 1:
                continue
            d1 = X[a] - X[v]
            d2 = X[opp[0]] - X[v]
            d1 = d1 - (d1 @ n) * n
            d2 = d2 - (d2 @ n) * n
            c = float(d1 @ d2) / max(float(np.linalg.norm(d1) * np.linalg.norm(d2)), 1e-300)
            worst = max(worst, 180.0 - math.degrees(math.acos(max(-1.0, min(1.0, c)))))
        if worst > BEND_DEG:
            out[int(v)] = worst
    return out


# ------------------------------------------------------------------------------------------------ holes
def hole_rings(conn: list[list[int]], node_el: list[list[int]], nq: int, rim: list[int]) -> tuple[int, str]:
    """(full rings, state). Ring k is full when the elements touching loop k (and not an inner ring) are all quads,
    one per loop edge, two at every loop node, and their far side is again a loop of the same length."""
    loop = set(rim)
    seen_el: set[int] = set()
    seen_nodes = set(rim)
    rings = 0
    first_quads = 0.0
    for k in range(MAX_RINGS):
        E = sorted({e for v in loop for e in node_el[v]} - seen_el)
        if not E:
            break
        quads = [e for e in E if e < nq]
        if k == 0:
            first_quads = len(quads) / max(len(E), 1)
        per_node = {v: sum(1 for e in E if v in conn[e]) for v in loop}
        far = {w for e in E for w in conn[e]} - seen_nodes
        full = (len(quads) == len(E) and len(E) == len(loop) and all(c == 2 for c in per_node.values())
                and len(far) == len(loop))
        if not full:
            break
        rings += 1
        seen_el |= set(E)
        seen_nodes |= far
        loop = far
    if rings:
        return rings, "full"
    return 0, ("broken" if first_quads >= 0.75 else "none")


def find_holes(mesh: ShellMesh, conn: list[list[int]], node_el: list[list[int]], edges, irregular: np.ndarray
               ) -> list[Hole]:
    X = np.asarray(mesh.xyz, dtype=float)
    nq = len(mesh.quads)
    loops = _free_loops(edges)
    comp = _components(conn, len(X))
    by_comp: dict[int, list[list[int]]] = {}
    for lp in loops:
        by_comp.setdefault(int(comp[lp[0]]), []).append(lp)
    holes = []
    for _c, lps in sorted(by_comp.items()):
        ext = [float(np.linalg.norm(X[lp].max(axis=0) - X[lp].min(axis=0))) for lp in lps]
        outer = int(np.argmax(ext))
        for i, lp in enumerate(lps):
            if i == outer:
                continue
            P = X[lp]
            across = float(max(np.linalg.norm(P - p, axis=1).max() for p in P))
            rings, state = hole_rings(conn, node_el, nq, lp)
            near_el = {e for v in lp for e in node_el[v]}
            near_el |= {f for e in list(near_el) for w in conn[e] for f in node_el[w]}
            near_nodes = {w for e in near_el for w in conn[e]}
            fill = _fill(P)
            holes.append(Hole(label="", nodes=list(lp), centre=tuple(float(x) for x in P.mean(axis=0)),
                              across_mm=across, rings=rings, state=state,
                              trias_near=sum(1 for e in near_el if e >= nq),
                              knots_near=int(sum(1 for w in near_nodes if irregular[w])),
                              kind="slit" if fill < SLIT_FILL else "hole", fill=round(fill, 4)))
    holes.sort(key=lambda h: (h.kind, round(h.centre[0], 3), round(h.centre[1], 3), round(h.centre[2], 3)))
    n = {"hole": 0, "slit": 0}
    for h in holes:
        n[h.kind] += 1
        h.label = f"{'H' if h.kind == 'hole' else 'S'}{n[h.kind]}"
    return holes


#: a free-edge loop inside the part filling less than this of a circle of its perimeter is a slit (a tear)
SLIT_FILL = 0.15


def _fill(P: np.ndarray) -> float:
    """4 pi A / L^2 of a closed loop, its area taken in its own best-fit plane."""
    c = P.mean(axis=0)
    _u, _s, vt = np.linalg.svd(P - c, full_matrices=False)
    Q = (P - c) @ vt[:2].T
    area = 0.5 * abs(float(np.dot(Q[:, 0], np.roll(Q[:, 1], -1)) - np.dot(Q[:, 1], np.roll(Q[:, 0], -1))))
    per = float(np.linalg.norm(np.diff(np.vstack([P, P[:1]]), axis=0), axis=1).sum())
    return 4.0 * math.pi * area / max(per * per, 1e-300)


# ------------------------------------------------------------------------------------------------ patches
#: two elements sharing an edge are on different patches when their normals turn by more than this (degrees)
FEATURE_DEG = 30.0
#: mid names are face names unless one of them holds more than this share of the mesh (then it is a thickness
#: group, and the mid-surface's faces are used)
MID_NAME_SHARE = 0.8
#: element centre (to 1e-5 mm) -> its face, per mid-surface (untouched elements are not looked up again)
_FACE_CACHE: dict[str, dict[tuple, str]] = {}


def face_labels(mesh: ShellMesh, cad, C: np.ndarray) -> list[str]:
    """Which CAD face each element lies on: the mesh's own mid-face names when they tell faces apart, else the
    mid-surface face nearest each element's centre, else one label for all."""
    mids = [str(m) for m in (mesh.mid or [])]
    faces = getattr(cad, "faces", None)
    has_faces = cad is not None and bool(faces) and len(faces) >= 2
    if len(mids) == len(C) and len(set(mids)) > 1:
        # (mid names that put most of the mesh under one name - a thickness group, not a face - do not tell the
        # faces apart: with a mid-surface, its faces do)
        top = max(np.unique(np.asarray(mids), return_counts=True)[1]) if mids else 0
        if not has_faces or top <= MID_NAME_SHARE * len(mids):
            return mids
    if not has_faces:
        return ["all"] * len(C)
    try:
        import gmsh
        prev = gmsh.model.getCurrent() if gmsh.model.list() else None
        gmsh.model.setCurrent(cad.model)
        cache = _FACE_CACHE.setdefault(str(getattr(cad, "model", id(cad))), {})
        if len(_FACE_CACHE) > 4:
            _FACE_CACHE.pop(next(iter(_FACE_CACHE)))
        try:
            boxes = {t: np.asarray(gmsh.model.getBoundingBox(2, t), dtype=float) for t in faces}
            out = []
            for p in C:
                key = tuple(round(float(x), 5) for x in p)
                if key in cache:
                    out.append(cache[key])
                    continue
                best, d_best = "all", math.inf
                lo = sorted(((float(np.linalg.norm(np.maximum(0, np.maximum(b[:3] - p, p - b[3:])))), t)
                             for t, b in boxes.items()))
                for d_box, t in lo:
                    if d_box > d_best:
                        break
                    q = np.asarray(gmsh.model.getClosestPoint(2, t, p.tolist())[0], dtype=float)
                    d = float(np.linalg.norm(q - p))
                    if d < d_best:
                        best, d_best = f"face{t}", d
                cache[key] = best
                out.append(best)
            return out
        finally:
            if prev:
                gmsh.model.setCurrent(prev)
    except Exception:  # noqa: BLE001 - without faces, only the feature lines cut regions
        return ["all"] * len(C)


def patches(conn: list[list[int]], edges, N: np.ndarray, labels: list[str]) -> np.ndarray:
    """(elements,) patch id: elements joined across shared edges on the same CAD face whose normals turn by less
    than FEATURE_DEG. A region never crosses a patch edge (the tools would smear a refill across it)."""
    ne = len(conn)
    parent = list(range(ne))

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    cos_lim = math.cos(math.radians(FEATURE_DEG))
    for es in edges.values():
        if len(es) != 2:
            continue
        a, b = es
        if labels[a] != labels[b] or abs(float(N[a] @ N[b])) < cos_lim:
            continue
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    return np.asarray([root(e) for e in range(ne)], dtype=np.int64)


# ------------------------------------------------------------------------------------------------ regions
def _clusters(flag: np.ndarray, conn: list[list[int]], node_el: list[list[int]],
              patch: np.ndarray | None = None) -> list[list[int]]:
    """Flagged elements joined when they share a node or are one element apart, on the same patch."""
    ne = len(conn)
    if patch is not None:
        out = []
        for p in sorted({int(x) for x in patch[np.flatnonzero(flag)]}):
            out.extend(_clusters(flag & (patch == p), conn, node_el))
        return out
    parent = list(range(ne))

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def join(es: list[int]) -> None:
        es = [e for e in es if flag[e]]
        if len(es) < 2:
            return
        r0 = root(es[0])
        for e in es[1:]:
            r = root(e)
            if r != r0:
                parent[max(r, r0)] = min(r, r0)
                r0 = min(r, r0)
    for e in range(ne):
        join(sorted({f for v in conn[e] for f in node_el[v]}))
    groups: dict[int, list[int]] = {}
    for e in np.flatnonzero(flag):
        groups.setdefault(root(int(e)), []).append(int(e))
    return [sorted(g) for g in groups.values()]


def _split_big(cl: list[int], X, C, N, A, conn, node_el, med: float) -> list[list[int]]:
    """A cluster wider than BOX_CELLS element sizes is cut into boxes of that size on its own surface frame (the
    way a person boxes off one manageable rectangle at a time), each box's pieces kept apart when they do not
    touch. Small clusters come back as they are."""
    side = BOX_CELLS * med
    nodes = {v for e in cl for v in conn[e]}
    centre, n, u, hu, hv = frame(X, C, N, A, cl, nodes)
    if max(hu, hv) * 2 <= side * 1.5:
        return [cl]
    v = np.cross(n, u)
    cells: dict[tuple[int, int], list[int]] = {}
    for e in cl:
        d = C[e] - centre
        cells.setdefault((int(math.floor(float(d @ u) / side)), int(math.floor(float(d @ v) / side))), []).append(e)
    out = []
    for key in sorted(cells):
        es = cells[key]
        inside = set(es)
        left = set(es)
        for e0 in es:
            if e0 not in left:
                continue
            grp, todo = [], [e0]
            left.discard(e0)
            while todo:
                e = todo.pop()
                grp.append(e)
                for w in conn[e]:
                    for f in node_el[w]:
                        if f in left and f in inside:
                            left.discard(f)
                            todo.append(f)
            out.append(sorted(grp))
    return out


#: a flagged cluster wider than this many median element sizes is boxed into pieces this size
BOX_CELLS = 10.0


def frame(X: np.ndarray, C: np.ndarray, N: np.ndarray, A: np.ndarray, elements, nodes) -> tuple:
    """(centre, normal, u_dir, half_u, half_v) of a set of elements: area-weighted centre and normal, u along the
    longest spread of the centres in the tangent plane, halves from the nodes' extent."""
    els = sorted(elements)
    w = A[els]
    centre = (C[els] * w[:, None]).sum(axis=0) / max(float(w.sum()), 1e-300)
    n = (N[els] * w[:, None]).sum(axis=0)
    if float(np.linalg.norm(n)) < 1e-9 * max(float(w.sum()), 1e-300):
        n = N[els[int(np.argmax(w))]]
    n = n / max(float(np.linalg.norm(n)), 1e-300)
    k = int(np.argmax(np.abs(n)))
    if n[k] < 0:
        n = -n
    P = X[sorted(nodes)] - centre
    T = P - np.outer(P @ n, n)
    cov = T.T @ T
    vals, vecs = np.linalg.eigh(cov)
    u = vecs[:, int(np.argmax(vals))]
    u = u - (u @ n) * n
    if float(np.linalg.norm(u)) < 1e-9:
        u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
    u = u / max(float(np.linalg.norm(u)), 1e-300)
    k = int(np.argmax(np.abs(u)))
    if u[k] < 0:
        u = -u
    v = np.cross(n, u)
    half_u = float(np.abs(T @ u).max()) if len(T) else 1.0
    half_v = float(np.abs(T @ v).max()) if len(T) else 1.0
    return centre, n, u, max(half_u, 1e-3), max(half_v, 1e-3)


def signature(X: np.ndarray, conn: list[list[int]], elements) -> str:
    """Where the region is, independent of element numbering: the hash of its elements' corner coordinates
    (rounded to a micrometre), sorted. The same area of the same mesh gives the same signature in every run."""
    rows = sorted(tuple(sorted(tuple(np.round(X[v], 3).tolist()) for v in conn[e])) for e in elements)
    return hashlib.sha256(repr(rows).encode()).hexdigest()[:16]


def _region_edge(mesh: ShellMesh, elements) -> tuple[bool, list[int]]:
    """(four-sided, element counts along its sides) from shell_region_tools.region_boundary."""
    try:
        from meshpipeline.engines.gmsh import shell_region_tools as RT
        loops = RT.region_boundary(mesh, RT.region_from_elements(elements))
    except Exception:  # noqa: BLE001 - a fact we cannot read is left out
        return False, []
    if len(loops) != 1 or len(loops[0].corners) < 4:
        return False, []
    lp = loops[0]
    ci = sorted(lp.corners[:4])
    L = len(lp.nodes)
    sides = [(ci[(k + 1) % 4] - ci[k]) % L for k in range(4)]
    return True, sides


#: a hole's region: the elements within this many layers of its rim (room for the rings and the step out)
HOLE_LAYERS = 3
#: a patch narrower than this many element sizes (area over half its perimeter) is a strip: one region, whole
STRIP_ELEMS = 4.0
#: ... when it has at most this many elements
STRIP_MAX = 600
#: a patch with at most this many elements is taken whole (it is bounded by feature lines all round)
PANEL_MAX = 120
#: a box is widened, one element size at a time, until it ends on clean mesh, at most this many times
BOX_GROW = 4
#: two regions on neighbouring faces that share at least this many nodes, both flagged along the shared line,
#: are one junction region
JUNCTION_NODES = 3
#: a junction region is not grown past this many elements
JUNCTION_MAX = 400


def _layers(conn, node_el, seed, k: int, allowed=None) -> set[int]:
    got = set(seed)
    for _ in range(k):
        got |= {f for e in list(got) for v in conn[e] for f in node_el[v] if allowed is None or f in allowed}
    return got


def _connected(conn, node_el, els: set[int], seed: set[int]) -> set[int]:
    out, todo = set(seed & els), list(seed & els)
    while todo:
        e = todo.pop()
        for v in conn[e]:
            for f in node_el[v]:
                if f in els and f not in out:
                    out.add(f)
                    todo.append(f)
    return out


def _patch_shape(conn, edges, patch, X, A) -> dict[int, tuple[float, float]]:
    """patch -> (area mm2, perimeter mm): the perimeter is every edge with no neighbour on the same patch."""
    area: dict[int, float] = {}
    for e, p in enumerate(patch.tolist()):
        area[p] = area.get(p, 0.0) + float(A[e])
    per: dict[int, float] = {}
    for (a, b), es in edges.items():
        ps = {int(patch[e]) for e in es}
        if len(es) == 1 or len(ps) > 1:
            L = float(np.linalg.norm(X[a] - X[b]))
            for p in ps:
                per[p] = per.get(p, 0.0) + L
    return {p: (area[p], per.get(p, 0.0)) for p in area}


def _box(core: list[int], members: np.ndarray, flag, X, C, N, A, conn, node_el, med: float) -> set[int]:
    """The way a person drags a box: a rectangle on the core's own surface frame, over the patch's elements,
    widened one element size at a time while the ring just outside it still holds flagged elements."""
    nodes = {v for e in core for v in conn[e]}
    centre, n, u, hu, hv = frame(X, C, N, A, core, nodes)
    v_ = np.cross(n, u)
    D = C[members] - centre
    du, dv, dn = np.abs(D @ u), np.abs(D @ v_), np.abs(D @ n)
    allowed = {int(e) for e in members}
    sel: set[int] = set(core)
    for k in range(1, BOX_GROW + 1):
        m = k * med
        inside = members[(du <= hu + m) & (dv <= hv + m) & (dn <= max(hu, hv) + m)]
        sel = _connected(conn, node_el, {int(e) for e in inside} | set(core), set(core))
        ring = _layers(conn, node_el, sel, 1, allowed) - sel
        if not any(flag[e] for e in ring):
            break
    return _tidy(sel, set(core), allowed, conn)


def _tidy(sel: set[int], keep: set[int], allowed: set[int], conn) -> set[int]:
    """A box's outline made clean, the way a person's box ends on mesh lines: notches filled (an element sharing two
    or more edges with the box joins it) and spikes cut (an element sharing at most one edge leaves it, unless
    flagged), a few rounds."""
    edges_of = {e: {tuple(sorted((c[k], c[(k + 1) % len(c)]))) for k in range(len(c))}
                for e in allowed for c in [conn[e]]}
    for _ in range(3):
        box_edges: dict[tuple, int] = {}
        for e in sel:
            for ed in edges_of[e]:
                box_edges[ed] = box_edges.get(ed, 0) + 1
        near = {e for e in allowed if e not in sel and sum(1 for ed in edges_of[e] if ed in box_edges) >= 2}
        spikes = {e for e in sel - keep if sum(1 for ed in edges_of[e] if box_edges.get(ed, 0) > 1) <= 1}
        if not near and not spikes:
            break
        sel = (sel | near) - spikes
    return sel


def build_regions(*, flag, bad, conn, node_el, edges, X, C, N, A, patch, labels, holes, med: float,
                  washers: dict | None = None) -> list[dict]:
    """AILOOP-1 region shapes, the way a person boxes off an area: one region per hole (its rim and the layers
    round it), one per slit, a narrow strip or a small panel between feature lines whole, otherwise a box on the
    flagged elements' own face widened until it ends on clean mesh. Two regions on neighbouring faces flagged
    along the line between them become one junction region (that line is to stay a mesh line)."""
    ne = len(conn)
    taken = np.zeros(ne, dtype=bool)
    out: list[dict] = []
    for h in holes:
        rim_el = {f for v in h.nodes for f in node_el[v]}
        pats = {int(patch[e]) for e in rim_el}
        allowed = {e for e in range(ne) if int(patch[e]) in pats} if h.kind == "hole" else None
        els = _layers(conn, node_el, rim_el, HOLE_LAYERS if h.kind == "hole" else 1, allowed)
        core = sorted(e for e in els if flag[e])
        w = (washers or {}).get(h.label)
        if w is not None and w.flags:
            # (AILOOP-12: a washer that fails the founder's look is an area even with nothing else flagged: its
            # rings and the rows round them, whole)
            els = set(els) | {e for L in w.ring_elements for e in L} | set(w.band)
            core = sorted(set(core) | {e for es in LK.washer_tints(w, conn, node_el).values() for e in es})
        if h.kind == "hole" and h.state == "full" and not core:
            continue
        if h.kind == "slit" or core or h.state != "full":
            out.append({"kind": h.kind, "els": els, "core": core or sorted(rim_el), "hole": h.label})
            taken[list(els)] = True
    shape = _patch_shape(conn, edges, patch, X, A)
    left = flag & ~taken
    by_patch: dict[int, np.ndarray] = {}
    for p in sorted({int(x) for x in patch[np.flatnonzero(left)]}):
        by_patch[p] = np.flatnonzero(patch == p)
    for p, members in by_patch.items():
        area, per = shape[p]
        width = area / max(per / 2.0, 1e-300)
        core_p = [int(e) for e in members if left[e]]
        if len(members) <= PANEL_MAX or (width <= STRIP_ELEMS * med and len(members) <= STRIP_MAX):
            kind = "panel" if len(members) <= PANEL_MAX else "strip"
            els = {int(e) for e in members} - {e for e in members if taken[e] and not left[e]}
            out.append({"kind": kind, "els": els, "core": core_p, "width_mm": width, "length_mm": per / 2.0})
            continue
        for cl in _clusters(left & (patch == p), conn, node_el):
            for piece in _split_big(cl, X, C, N, A, conn, node_el, med):
                sel = _box(piece, members, flag, X, C, N, A, conn, node_el, med)
                out.append({"kind": "box", "els": sel, "core": sorted(e for e in sel if left[e])})
    # junctions: two regions on neighbouring faces, both flagged along the line they share, become one (in pairs,
    # strongest shared line first, each region in one junction at most: a junction is one line between two faces)
    node_sets = [{v for e in r["els"] for v in conn[e]} for r in out]
    flag_nodes = [{v for e in r["core"] for v in conn[e]} for r in out]
    pairs = []
    for i in range(len(out)):
        if out[i]["kind"] in ("hole", "slit"):
            continue
        for j in range(i + 1, len(out)):
            if out[j]["kind"] in ("hole", "slit"):
                continue
            if {int(patch[e]) for e in out[i]["els"]} == {int(patch[e]) for e in out[j]["els"]}:
                continue
            shared = len(node_sets[i] & node_sets[j] & flag_nodes[i] & flag_nodes[j])
            if shared >= JUNCTION_NODES and len(out[i]["els"]) + len(out[j]["els"]) <= JUNCTION_MAX:
                pairs.append((-shared, i, j))
    used: set[int] = set()
    merged = []
    for _neg, i, j in sorted(pairs):
        if i in used or j in used:
            continue
        used |= {i, j}
        merged.append({"kind": "junction", "els": out[i]["els"] | out[j]["els"],
                       "core": sorted(set(out[i]["core"]) | set(out[j]["core"]))})
    merged += [r for k, r in enumerate(out) if k not in used]
    for r in merged:
        r["els"] = sorted(r["els"])
        r["faces"] = sorted({labels[e] for e in r["els"]})
        r["patch"] = int(np.bincount(patch[r["els"]]).argmax()) if len(r["els"]) else -1
        r["score"] = float(bad[r["core"]].sum()) if r["core"] else 0.0
    return [r for r in merged if r["core"]]


def find(mesh: ShellMesh, *, cad=None, max_regions: int = MAX_REGIONS, labels: list[str] | None = None,
         asked_rings: int | None = None, panel_areas: bool = True,
         panels_given_up: Sequence[tuple[str, tuple[float, float, float], float]] = ()) -> Findings:
    """AILOOP-1: the regions to look at (worst first), the holes, the row bends and the summary. Regions stay on
    one patch (one CAD face, no feature line inside); `cad` (the mid-surface) or `labels` name the faces.
    AILOOP-12: every washer and every face part is looked at the founder's way too (shell_ai_look); a face part not
    laid as rows is one area, whole, with its holes (`asked_rings`: the rings the user asked for, else one;
    `panel_areas` False: panels are judged but not made areas).
    AILOOP-16: `panels_given_up` - (face, centre, radius) of whole panels no tool could better as a whole: such a
    panel is not made one area again, so the hole and box areas on it come back one by one."""
    X = np.asarray(mesh.xyz, dtype=float)
    conn = conn_of(mesh)
    nq = len(mesh.quads)
    ne = len(conn)
    node_el = _node_elems(conn, len(X))
    edges = _edges(conn)
    on_edge = np.zeros(len(X), dtype=bool)
    for (a, b), es in edges.items():
        if len(es) == 1:
            on_edge[a] = on_edge[b] = True
    used = np.zeros(len(X), dtype=bool)
    for c in conn:
        used[c] = True
    interior = used & ~on_edge
    C, N, A = element_geometry(mesh, conn)
    bad, irregular, figs = element_badness(mesh, conn, node_el, edges, interior, A)
    bends = row_bends(mesh, conn, node_el, interior, irregular, N)
    for v, deg in bends.items():
        add = min(BEND_WEIGHT, BEND_WEIGHT * (deg - BEND_DEG) / 30.0 + 0.1)
        for e in node_el[v]:
            bad[e] += add
    holes = find_holes(mesh, conn, node_el, edges, irregular)
    rim_of = {v: h.label for h in holes for v in h.nodes}

    flag = bad >= FLAG_AT
    labs = labels if labels is not None and len(labels) == ne else face_labels(mesh, cad, C)
    patch = patches(conn, edges, N, labs)
    med = float(np.median(np.sqrt(np.maximum(A, 1e-300)))) if ne else 1.0
    # AILOOP-12: the founder's eye - washers and panels (their badness is added after `flag`, so the clusters stay
    # as they were and an edit that clears these measures better)
    size = np.sqrt(np.maximum(A, 1e-300))
    aspect = np.full(ne, np.nan)
    if nq:
        aspect[:nq] = figs["quad"]["aspect"]
    shape = _patch_shape(conn, edges, patch, X, A)
    washers = LK.washer_looks(X, N, conn, node_el, nq, holes, patch, interior, irregular, size, asked=asked_rings)
    panels = LK.panel_looks(X, N, conn, node_el, nq, patch, labs, interior, irregular, size, aspect, edges, holes,
                            washers, med, shape)
    # the few odd nodes forced right next to a washer (three or five quads) are no knot, not dotted, no badness
    for v in sorted({v for w in washers.values() for v in w.corners}):
        if irregular[v]:
            irregular[v] = False
            for e in node_el[v]:
                bad[e] -= KNOT_WEIGHT
    flag = bad >= FLAG_AT
    tints_of: dict[str, dict[str, list[int]]] = {}
    for h in holes:
        w = washers.get(h.label)
        if w is not None:
            h.rings = min(h.rings, w.rings) if w.box_layer else h.rings     # (a box's own layer is no ring)
        if w is not None and w.flags:
            h.look, h.look_words = list(w.flags), w.words()
            t = tints_of[h.label] = LK.washer_tints(w, conn, node_el)
            for k, es in t.items():
                bad[es] += LOOK_WEIGHT.get(k, 0.0)
    for pl in panels:
        if pl.flagged:
            for k, es in pl.tints.items():
                if k in ("stretched", "size_jump", "bent_rows"):
                    bad[es] += LOOK_WEIGHT.get(k, 0.0)
    raw = build_regions(flag=flag, bad=bad, conn=conn, node_el=node_el, edges=edges, X=X, C=C, N=N, A=A,
                        patch=patch, labels=labs, holes=holes, med=med, washers=washers)
    if panel_areas:
        def given_up(pl) -> bool:
            c = C[list(pl.elements)].mean(axis=0) if len(pl.elements) else np.zeros(3)
            return any((pl.face or "") == face and float(np.linalg.norm(c - np.asarray(c0, dtype=float))) <= rad
                       for face, c0, rad in panels_given_up)
        raw = _panel_regions(raw, [pl for pl in panels if not given_up(pl)], bad, conn, holes, tints_of)
    raw.sort(key=lambda r: (-round(r["score"], 9), tuple(round(float(x), 3) for x in C[r["els"]].min(axis=0))))
    regions: list[Region] = []
    jump = figs["jump"]
    # every hole, slit and panel area is kept whatever its score: a hole without rings may hold few flagged
    # elements, and panels and holes are worked on first (a relaid panel or a fixed hole changes its neighbours)
    picked = raw[:max_regions] + [r for r in raw[max_regions:] if r["kind"] in ("hole", "slit", "panel_rows")]
    for i, r in enumerate(picked):
        core, els = list(r["core"]), list(r["els"])
        p0 = r["patch"]
        nodes = {v for e in els for v in conn[e]}
        centre, n, u, hu, hv = frame(X, C, N, A, els, nodes)
        core_nodes = {v for e in core for v in conn[e]}
        n_tri = sum(1 for e in core if e >= nq)
        knots = sorted(v for v in core_nodes if irregular[v])
        valences = sorted({len(node_el[v]) for v in knots})
        q_core = [e for e in core if e < nq]
        worst_min = float(figs["quad"]["min_angle_quad"][q_core].min()) if q_core else None
        worst_max = float(figs["quad"]["max_angle_quad"][q_core].max()) if q_core else None
        worst_jump = float(jump[core].max()) if core else 0.0
        n_past = int(figs["past"][core].sum())
        near_holes = sorted({rim_of[v] for v in nodes if v in rim_of}, key=lambda s: (s[0], int(s[1:])))
        bend_here = [bends[v] for v in core_nodes if v in bends]
        four, sides = _region_edge(mesh, els)
        meas = {"elements": len(els), "flagged": len(core), "trias": n_tri, "quads": len(core) - n_tri,
                "knots": len(knots), "worst_min_angle": worst_min, "worst_max_angle": worst_max,
                "worst_size_jump": round(worst_jump, 3), "nastran_past": n_past,
                "bends": len(bend_here), "badness": round(float(bad[core].sum()), 4)}
        kind = r["kind"]
        what = {"hole": f"The area round hole {r.get('hole')}", "slit": f"The area along slit {r.get('hole')}",
                "strip": "A narrow strip between two feature lines, taken whole along its length",
                "panel": "A small panel bounded by feature lines all round, taken whole",
                "box": "A box laid over the flagged elements on one face, widened until it ends on clean mesh",
                "junction": "A junction",
                "panel_rows": "A WHOLE PANEL (one face part between feature lines, with its holes), taken whole"}[kind]
        facts = [f"{what}: {len(els)} elements, about {2 * hu:.0f} x {2 * hv:.0f} mm around {_fmt(centre)} mm; "
                 f"{len(core)} of them flagged ({n_tri} triangles, {len(core) - n_tri} quads)."]
        if kind == "panel_rows":
            facts += r["panel"].words()
        if kind == "strip":
            facts.append(f"The strip is about {r['width_mm']:.1f} mm wide ({r['width_mm'] / med:.1f} elements "
                         f"across) and {r['length_mm']:.0f} mm long.")
        if kind == "junction" or len(r["faces"]) > 1:
            fs = r["faces"]
            facts.append(f"Spans faces {', '.join(fs[:-1])} and {fs[-1]} across a kept line: the line between "
                         "them is a feature of the part and must stay a mesh line (a tool that clips to one face "
                         "redoes only one side).")
            if len(fs) > 2:
                facts.append(f"It lies on {len(fs)} faces: junction_rows takes exactly two faces and the one line "
                             "between them, so for it give a box over just those two.")
        if knots:
            facts.append(f"{len(knots)} knot nodes (inside nodes where "
                         f"{' or '.join(str(x) for x in valences)} elements meet, or a triangle touches).")
        if worst_min is not None and (worst_min < 45 or (worst_max or 0) > 135):
            facts.append(f"Worst quad corners {worst_min:.0f} and {worst_max:.0f} degrees (aim 45 to 135).")
        if worst_jump > SIZE_JUMP:
            facts.append(f"Element size jumps {worst_jump:.1f}x between neighbours.")
        if n_past:
            facts.append(f"{n_past} elements are past Nastran's own GEOMCHECK limits.")
        if bend_here:
            facts.append(f"Rows bend here by up to {max(bend_here):.0f} degrees.")
        for lab in near_holes:
            h = next(x for x in holes if x.label == lab)
            if h.kind == "slit":
                facts.append(f"Touches slit {lab}: a {h.across_mm:.1f} mm tear where the mesh is not joined (free "
                             "edges inside the part). That is a mid-surface defect: region tools keep its edges and "
                             "cannot close it.")
                continue
            facts.append(f"Touches hole {lab} ({h.across_mm:.1f} mm across): "
                         + (f"{h.rings} full quad ring{'s' if h.rings != 1 else ''}" if h.rings else
                            f"rings {h.state}") + f", {h.trias_near} triangles near it"
                         + ("; " + "; ".join(h.look_words) if h.look_words else
                            ("; one concentric washer ring, the rows round it settled" if h.rings == 1 else "")) + ".")
        if four:
            eq = sides[0] == sides[2] and sides[1] == sides[3]
            facts.append(f"Its edge is four-sided: sides of {sides[0]}, {sides[1]}, {sides[2]}, {sides[3]} elements"
                         + (" (opposite sides equal: straight rows fit)." if eq else
                            " (opposite sides differ: plain rows do not fit without moving the edge)."))
        else:
            facts.append("Its edge is not four-sided (or has a hole inside).")
        rt = _region_tints(r, near_holes, tints_of)
        if rt:
            facts.append("Close-up colours: " + "; ".join(LK.FLAG_WORDS[k] for k in LK.FLAG_RGB if k in rt) + ".")
        regions.append(Region(
            label=f"R{i + 1}", elements=tuple(els), core=tuple(core), score=round(float(bad[core].sum()), 6),
            centre=tuple(float(x) for x in centre), normal=tuple(float(x) for x in n),
            u_dir=tuple(float(x) for x in u), half_u_mm=float(hu), half_v_mm=float(hv),
            measures=meas, facts=facts, holes=near_holes, four_sided=four, sides=sides,
            signature=signature(X, conn, els), patch=p0, kind=kind, faces=list(r["faces"]),
            hole=str(r.get("hole", "")), tints=rt))
    clusters = raw

    # bends as their own list (clustered by shared edges)
    bend_list: list[Bend] = []
    left = set(bends)
    nb: dict[int, set[int]] = {}
    for (a, b) in edges:
        if a in bends and b in bends:
            nb.setdefault(a, set()).add(b)
            nb.setdefault(b, set()).add(a)
    for v0 in sorted(bends):
        if v0 not in left:
            continue
        grp, todo = [], [v0]
        left.discard(v0)
        while todo:
            v = todo.pop()
            grp.append(v)
            for w in sorted(nb.get(v, ())):
                if w in left:
                    left.discard(w)
                    todo.append(w)
        grp.sort()
        bend_list.append(Bend(centre=tuple(float(x) for x in X[grp].mean(axis=0)), nodes=grp,
                              worst_deg=float(max(bends[v] for v in grp))))

    # knots: groups of adjacent irregular nodes (two or more)
    kn: dict[int, set[int]] = {}
    for (a, b) in edges:
        if irregular[a] and irregular[b]:
            kn.setdefault(a, set()).add(b)
            kn.setdefault(b, set()).add(a)
    seen: set[int] = set()
    knots = 0
    for v in sorted(kn):
        if v in seen:
            continue
        knots += 1
        todo = [v]
        seen.add(v)
        while todo:
            w = todo.pop()
            for x in kn[w]:
                if x not in seen:
                    seen.add(x)
                    todo.append(x)
    n_int = int(interior.sum())
    summary = {
        "elements": ne, "quads": nq, "trias": ne - nq,
        "tria_pct": round(100.0 * (ne - nq) / ne, 2) if ne else 0.0,
        "irregular_inside_nodes": int(irregular.sum()),
        "irregular_per_100_inside_nodes": round(100.0 * float(irregular.sum()) / n_int, 2) if n_int else 0.0,
        "knots": knots,
        "holes": sum(1 for h in holes if h.kind == "hole"),
        "holes_full_rings": sum(1 for h in holes if h.kind == "hole" and h.state == "full"),
        "holes_without_rings": [h.label for h in holes if h.kind == "hole" and h.state != "full"],
        "slits": [h.label for h in holes if h.kind == "slit"],
        "nastran_past": int(figs["past"].sum()),
        "row_bends": len(bend_list),
        "regions_flagged": len(clusters),
        "badness_total": round(float(bad.sum()), 4),
        # AILOOP-12
        "holes_too_many_rings": [h.label for h in holes if "extra_rings" in h.look],
        "holes_washer_out_of_proportion": [h.label for h in holes if "washer" in h.look],
        "holes_not_concentric": [h.label for h in holes if "not_concentric" in h.look],
        "holes_fanned_box": [h.label for h in holes if "fanned_box" in h.look],
        "holes_rows_not_settled": [h.label for h in holes if "unsettled" in h.look],
        "holes_transition_rows": [h.label for h in holes if "transition" in h.look],
        "panels": len(panels),
        "panels_not_rows": [f"{pl.face or 'face'}#{pl.patch}" for pl in panels if pl.flagged],
        "ring_counts": {"@" + ",".join(f"{c:.2f}" for c in h.centre): w.rings
                        for h in holes for w in [washers.get(h.label)] if w is not None},
        "washer_transition_cells": int(sum(len(w.transition) for w in washers.values())),
        "panel_regular": _panel_regular(panels),
    }
    return Findings(regions=regions, holes=holes, bends=bend_list, summary=summary, badness=bad,
                    irregular=irregular, patch=patch, labels=list(labs), shape=shape, washers=washers,
                    panels=panels)


#: AILOOP-12: badness added to the elements of each founder's-eye flag (so clearing it measures better)
LOOK_WEIGHT = {"extra_rings": 0.5, "washer": 0.3, "transition": 0.3, "not_concentric": 0.3, "fanned_box": 0.3,
               "unsettled": 0.0, "stretched": 0.15,
               "size_jump": 0.15, "bent_rows": 0.1}
#: AILOOP-12: an area mostly (this share of its elements) on a panel not laid as rows is folded into that panel
FOLD_SHARE = 0.8


def _panel_regular(panels) -> dict[str, float]:
    """face label -> the lowest regular-node share of its panels (the loop refuses an edit that lowers it)."""
    out: dict[str, float] = {}
    for pl in panels:
        k = pl.face or f"#{pl.patch}"
        out[k] = min(out.get(k, 1.0), float(pl.regular_share))
    return out


def _panel_regions(raw: list[dict], panels, bad, conn, holes, tints_of) -> list[dict]:
    """AILOOP-12: every panel not laid as rows becomes ONE area, the whole face part with its holes; the hole, box
    and small-panel areas lying on it are folded in (the panel is relaid as a grid, a concentric washer round each hole, so they
    are worked on with it, not one by one). Slits, strips and junctions stay their own; a narrow strip (a fillet, a
    land) is never a panel area - it is a strip area, taken whole already, for strip_rows."""
    out = list(raw)
    for pl in panels:
        if not pl.flagged or pl.strip:
            continue
        members = set(pl.elements)
        keep, folded = [], []
        for r in out:
            if r["kind"] in ("hole", "box", "panel") and r["els"] and \
                    sum(1 for e in r["els"] if e in members) >= FOLD_SHARE * len(r["els"]):
                folded.append(r)
            else:
                keep.append(r)
        core = set()
        for es in pl.tints.values():
            core |= set(es)
        for r in folded:
            core |= set(r["core"])
        for lab in pl.holes:
            for es in tints_of.get(lab, {}).values():
                core |= {e for e in es if e in members}
        core = core & members or members
        keep.append({"kind": "panel_rows", "els": sorted(members), "core": sorted(core), "panel": pl,
                     "faces": [pl.face] if pl.face else [], "patch": pl.patch,
                     "score": float(bad[sorted(core)].sum()), "folded": [r.get("hole") or r["kind"] for r in folded]})
        out = keep
    return out


def _region_tints(r: dict, near_holes: list[str], tints_of: dict) -> dict[str, list[int]]:
    """AILOOP-12: flag -> elements, for the close-up: a panel's own flags and its holes', a hole area's washer."""
    t: dict[str, set[int]] = {}
    if r["kind"] == "panel_rows":
        for k, es in r["panel"].tints.items():
            t.setdefault(k, set()).update(es)
    if r["kind"] in ("panel_rows", "hole"):
        for lab in near_holes:
            for k, es in tints_of.get(lab, {}).items():
                t.setdefault(k, set()).update(es)
    return {k: sorted(v) for k, v in sorted(t.items())}


def summary_words(s: dict) -> str:
    """The whole-mesh summary in one plain paragraph."""
    bad_holes = s.get("holes_without_rings") or []
    slits = s.get("slits") or []
    parts = [f"{s['elements']} elements, {s['trias']} triangles ({s['tria_pct']:.1f}%, aim under 3%)",
             f"{s['irregular_inside_nodes']} knot nodes in {s['knots']} knots",
             f"{s.get('holes', 0)} holes ({len(bad_holes)} without a full quad ring"
             + (f": {', '.join(bad_holes)}" if bad_holes else "") + ")"]
    if slits:
        parts.append(f"{len(slits)} slits (tears where the mesh is not joined: {', '.join(slits)})")
    for key, words in (("holes_too_many_rings", "with more than one ring (a stack)"),
                       ("holes_washer_out_of_proportion", "with a washer out of proportion"),
                       ("holes_not_concentric", "whose washer ring is not concentric"),
                       ("holes_fanned_box", "whose ring is fanned out to a square box"),
                       ("holes_rows_not_settled", "whose rows do not settle to a straight grid round the washer"),
                       ("holes_transition_rows", "with 2:1 transition rows next to the washer")):
        if s.get(key):
            parts.append(f"{len(s[key])} holes {words} ({', '.join(s[key])})")
    if s.get("panels_not_rows"):
        parts.append(f"{len(s['panels_not_rows'])} of {s.get('panels', 0)} panels not laid as rows (paved, "
                     "stretched, uneven or wandering)")
    parts += [f"{s['nastran_past']} elements past Nastran's limits", f"{s['row_bends']} places where rows bend",
              f"{s['regions_flagged']} areas flagged"]
    return ", ".join(parts) + "."
