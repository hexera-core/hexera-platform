"""SHMESH-182: region tools - the "hands" an AI fix loop calls to redo one area of a delivered shell mesh.

CONTRACT (what the caller passes and gets back; the fix loop codes against this and nothing else here)

Objects
- mesh: `meshpipeline.engines.shell_mesh.ShellMesh` - millimetres; `quads` (q, 4) and `trias` (r, 3) 0-based node
  indices; `wall`, `mid`, `part` per element. ELEMENT ID = 0-based index in "quads first, then trias" order: id e < q
  is quads[e], id e >= q is trias[e - q]. (The deck's 1-based EID is id + 1.) Ids are only valid for the mesh they
  were read from: every tool returns a NEW mesh with new ids - re-pick regions on `result.mesh`.
- cad: a `MidSurface` (below) - the mid-surface the mesh was made on; `project(P)` puts points on it. None is
  allowed: tools then keep new nodes where they are made and report `on_cad_gap_mm` None.
- Region: `Region(elements=frozenset[int])` - a set of element ids of one mesh. Make one with region_from_elements,
  region_from_box, grow, split_region.

Load a delivered run (a folder with shell.bdf + midsurface.brep, as the shell route writes it):
    mesh, cad = load_run("runs/r6b/lg_groove_mid")

Calls
- region_from_elements(ids) -> Region
- region_from_box(mesh, centre_xyz, u_dir, half_u_mm, half_v_mm) -> Region: a rectangle that follows the surface
  (walked element to element from the one nearest the centre; u_dir is laid onto the surface there)
- four_sided_area(mesh, cad, pick=None, seed_element=None, size_mm=None) -> FourSided | str: a rows-ready block
  grown whole element layers at a time from `seed_element` (default: the pick's middle element) inside that element's
  mid-surface face; each side stops at a feature line, the mesh edge, the pick's edge or when the block is `size_mm`
  across that way. Its sides stay straight and its opposite sides keep equal counts (or one pair differs). Unpacks as
  (region, corners): pass both to remesh_rows ({"region": region, "corners": corners}). Also .counts (elements on
  each side; side k runs corners[k] -> corners[k+1]), .stops (why each side stopped) and .left_out (picked triangles
  the block leaves out). A str is the plain reason no block could be laid out. Never raises.
- region_boundary(mesh, region) -> list[Loop]: each closed boundary loop's node indices in order, its corner positions
  (sharp turns, sharpest first) and whether it is the outer loop; a hole inside the region is an inner loop
- split_region(mesh, region, p0_xyz, p1_xyz) -> (Region, Region): cut along the surface line through p0 and p1
- apply_tool(mesh, cad, name, args) -> ToolResult. NEVER raises, never changes `mesh`. ToolResult fields:
  ok (bool: the tool did its job), mesh (the new mesh; the same object as the input when not ok), touched (element ids
  in the NEW mesh that the tool made or moved), frozen_ok (every node on the region's boundary is bit-identical before
  and after - checked here, never assumed; a tool whose result fails it returns not ok), on_cad_gap_mm (largest
  distance of a new or moved node to the mid-surface), note (plain words: what was done, or why not), and
  before/after counts {quads, trias}. limits_before / limits_after: the elements of the whole mesh past Nastran's own
  GEOMCHECK limits (the shell route's hard limits, shell_quality.NASTRAN_LIMITS: taper, skew, warp, min/max angle,
  or not valid), {"past": n, "by_check": {"Q4_TAPER": n, ...}}. A result with more past than before is refused
  (not ok, mesh unchanged, the counts in the note) unless the args hold allow_more_past=True. Every tool's new
  nodes get the route's own limit mend (shell_quality.relax_past) first; set_hole_rings widens its refill until the
  limits hold; template rows try more rows / 2:1 only / moved middle nodes until they hold.
- Time: every gmsh fill runs in a child process with a time limit scaled to the area; a stall returns not ok with
  the reason. A region of pieces that share no edge is redone piece by piece.
- REGION_TOOLS: name -> {"description": plain words, "args": {arg: {"type", "range"/"default", "about"}}} - show it to
  the model as the menu. Region arguments are passed as a Region or a list of element ids. Tools that work on a whole
  strip (strip_rows) also return the elements they took as result.regions[0].
- cross_features=True (remesh_rows, remesh_free, smooth): a region over several mid-surface faces is redone face part
  by face part; the feature line between them stays a mesh line (junction nodes put onto it), so rows on both sides
  meet at its nodes. Default False: the region is clipped to its main face, as before.
- remesh_rows: when one pair of opposite sides differ, all-quad 2:1 / 3:1 template rows take the change next to the
  finer side (a triangle only when the edge count is odd); may_resplit_side lets it change ONE side's count and relay
  the single row beyond it (listed in touched). set_hole_rings squeezes its rings where a feature line or another
  hole comes close (other holes stay holes) instead of refusing.
- Elements that run the other way round from their neighbours (mixed normals) are handled: tools work on a copy
  turned to run one way, and every element they keep comes back turned as it came in.

Example
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    mesh, cad = RT.load_run("/dev/shm/r6b/runs/r6b/lg_groove_mid")
    reg = RT.region_from_box(mesh, centre_xyz=(-2.3, -25.5, -10.7), u_dir=(0, 1, 0), half_u_mm=8, half_v_mm=8)
    print([(lp.outer, len(lp.nodes), lp.corners) for lp in RT.region_boundary(mesh, reg)])
    res = RT.apply_tool(mesh, cad, "remesh_rows", {"region": reg})
    if res.ok and res.frozen_ok:
        mesh = res.mesh                       # keep it; else keep the old mesh and read res.note
    res = RT.apply_tool(mesh, cad, "smooth", {"region": RT.grow(mesh, RT.region_from_elements(res.touched), 1),
                                              "iterations": 5})
    RT.save_bdf(mesh, "shell_fixed.bdf")      # the same deck format the route delivers (metres)
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from meshpipeline.engines.shell_mesh import ShellMesh


# ------------------------------------------------------------------------------------------------ objects
@dataclass(frozen=True)
class Region:
    elements: frozenset[int]


@dataclass
class Loop:
    nodes: list[int]               # node indices in order round the loop (not repeated at the end)
    corners: list[int]             # positions in `nodes` of its sharp turns, sharpest first
    outer: bool                    # the region's outer loop (the longest); else a hole inside the region


@dataclass
class ToolResult:
    ok: bool
    mesh: ShellMesh
    touched: list[int] = field(default_factory=list)
    frozen_ok: bool = True
    on_cad_gap_mm: float | None = None
    note: str = ""
    before: dict = field(default_factory=dict)
    after: dict = field(default_factory=dict)
    regions: list[Region] = field(default_factory=list)   # split_region: the two halves
    #: elements of the whole mesh past Nastran's own GEOMCHECK limits (the shell route's hard limits) before and
    #: after: {"past": n, "by_check": {"Q4_TAPER": n, ...}}
    limits_before: dict = field(default_factory=dict)
    limits_after: dict = field(default_factory=dict)
    #: the mark tools: how the area was laid ({"laid": "zone" | "grid" | "rows" | "free", ...})
    facts: dict = field(default_factory=dict)


class MidSurface:
    """The mid-surface a mesh was made on, from midsurface.brep (gmsh OCC, in its own gmsh model)."""

    def __init__(self, brep: str | Path):
        import gmsh
        if not gmsh.isInitialized():
            gmsh.initialize(["-noenv"], readConfigFiles=False)
            gmsh.option.setNumber("General.Terminal", 0)
        self._gmsh = gmsh
        prev = gmsh.model.getCurrent() if gmsh.model.list() else None
        self.model = f"region_cad_{id(self)}"
        gmsh.model.add(self.model)
        gmsh.model.occ.importShapes(str(brep))
        gmsh.model.occ.synchronize()
        self.faces = [int(t) for _d, t in gmsh.model.getEntities(2)]
        self.box = {t: np.asarray(gmsh.model.getBoundingBox(2, t), dtype=float) for t in self.faces}
        if prev:
            gmsh.model.setCurrent(prev)

    def project(self, P: np.ndarray) -> np.ndarray:
        """Each point's nearest point on the mid-surface (mm)."""
        return self.nearest(P)[0]

    def faces_at(self, P: np.ndarray) -> np.ndarray:
        """The mid-surface face (gmsh tag) nearest each point."""
        return self.nearest(P)[1]

    def to_line(self, P: np.ndarray, fa: int, fb: int) -> np.ndarray | None:
        """Each point's nearest point on the feature line between faces fa and fb (their shared edge curves; when
        they share none, the edge curves of either); None when there is no such curve."""
        gmsh = self._gmsh
        prev = gmsh.model.getCurrent() if gmsh.model.list() else None
        gmsh.model.setCurrent(self.model)
        try:
            ca = {abs(int(c)) for c in gmsh.model.getAdjacencies(2, int(fa))[1]}
            cb = {abs(int(c)) for c in gmsh.model.getAdjacencies(2, int(fb))[1]}
            curves = sorted(ca & cb) or sorted(ca | cb)
            if not curves:
                return None
            P = np.atleast_2d(np.asarray(P, dtype=float))
            out = P.copy()
            for i, p in enumerate(P):
                best = math.inf
                for c in curves:
                    q = np.asarray(gmsh.model.getClosestPoint(1, c, p.tolist())[0], dtype=float)
                    d = float(np.linalg.norm(q - p))
                    if d < best:
                        best, out[i] = d, q
            return out
        finally:
            if prev:
                gmsh.model.setCurrent(prev)

    def nearest(self, P: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Each point's nearest point on the mid-surface and that point's face."""
        gmsh = self._gmsh
        prev = gmsh.model.getCurrent() if gmsh.model.list() else None
        gmsh.model.setCurrent(self.model)
        try:
            P = np.atleast_2d(np.asarray(P, dtype=float))
            out = P.copy()
            face = np.zeros(len(P), dtype=np.int64)
            for i, p in enumerate(P):
                best, d_best = None, math.inf
                lo = [(t, float(np.linalg.norm(np.maximum(0, np.maximum(b[:3] - p, p - b[3:]))))) for t, b in
                      self.box.items()]
                for t, d_box in sorted(lo, key=lambda x: x[1]):
                    if d_box > d_best:
                        break
                    q = np.asarray(gmsh.model.getClosestPoint(2, t, p.tolist())[0], dtype=float)
                    d = float(np.linalg.norm(q - p))
                    if d < d_best:
                        best, d_best, face[i] = q, d, t
                if best is not None:
                    out[i] = best
            return out, face
        finally:
            if prev:
                gmsh.model.setCurrent(prev)


class PlaneSurface:
    """A flat mid-surface (tests, and flat parts): point `origin`, normal `normal`."""

    def __init__(self, origin, normal):
        self.o = np.asarray(origin, dtype=float)
        n = np.asarray(normal, dtype=float)
        self.n = n / np.linalg.norm(n)

    def project(self, P: np.ndarray) -> np.ndarray:
        P = np.atleast_2d(np.asarray(P, dtype=float))
        return P - np.outer((P - self.o) @ self.n, self.n)

    def faces_at(self, P: np.ndarray) -> np.ndarray:
        return np.zeros(len(np.atleast_2d(P)), dtype=np.int64)


# ------------------------------------------------------------------------------------------------ loading
def load_run(run: str | Path) -> tuple[ShellMesh, MidSurface | None]:
    """A delivered run folder -> (mesh in mm, its mid-surface or None when midsurface.brep is missing)."""
    from meshpipeline.engines import shell_writers as W
    run = Path(run)
    deck = run / "shell.bdf"
    if not deck.exists() and (run / "mesh.npz").exists():
        return _load_npz_run(run)
    rb = W.read_bdf(deck)
    head = deck.read_text(encoding="ascii", errors="replace")[:4000]
    scale = 1000.0 if re.search(r"UNITS: lengths and walls in metres", head) else 1.0
    ids = sorted(rb.nodes)
    index = {k: j for j, k in enumerate(ids)}
    xyz = np.asarray([rb.nodes[k] for k in ids], dtype=float).reshape(-1, 3) * scale
    eids = sorted(rb.elements)
    qe = [e for e in eids if len(rb.elements[e]) == 4]
    te = [e for e in eids if len(rb.elements[e]) == 3]
    part_of = {e: p for p, es in rb.parts.items() for e in es}
    order = qe + te
    mesh = ShellMesh(
        xyz=xyz,
        quads=np.asarray([[index[v] for v in rb.elements[e]] for e in qe], dtype=np.int64).reshape(-1, 4),
        trias=np.asarray([[index[v] for v in rb.elements[e]] for e in te], dtype=np.int64).reshape(-1, 3),
        wall=np.asarray([rb.walls.get(rb.prop[e], 0.0) * scale for e in order], dtype=float),
        mid=[rb.names.get(rb.prop[e], "Mid") for e in order],
        part=[part_of.get(e, "Part_1") for e in order])
    brep = run / "midsurface.brep"
    return mesh, (MidSurface(brep) if brep.exists() else None)


def _brep_of(run: Path) -> Path | None:
    for b in (run / "midsurface.brep", run / "_shell" / "midsurface.brep"):
        if b.exists():
            return b
    return None


def _load_npz_run(run: Path) -> tuple[ShellMesh, MidSurface | None]:
    """A run kept as mesh.npz (xyz, quads, trias, mid per element) with its mid-surface in _shell/ (the fix loop's
    lab runs): walls unknown (0), one part."""
    z = np.load(run / "mesh.npz", allow_pickle=False)
    xyz = np.asarray(z["xyz"], dtype=float)
    if np.abs(xyz).max() < 20.0:
        xyz = xyz * 1000.0
    Q = np.asarray(z["quads"], dtype=np.int64).reshape(-1, 4)
    T = np.asarray(z["trias"], dtype=np.int64).reshape(-1, 3)
    k = len(Q) + len(T)
    mid = [str(x) for x in z["mid"]] if "mid" in z.files else ["Mid"] * k
    mesh = ShellMesh(xyz=xyz, quads=Q, trias=T, wall=np.zeros(k), mid=mid, part=["Part_1"] * k)
    b = _brep_of(run)
    return mesh, (MidSurface(b) if b is not None else None)


def save_bdf(mesh: ShellMesh, path: str | Path, units: str = "m") -> dict:
    """The mesh written as the route writes it (Nastran bulk data)."""
    from meshpipeline.engines import shell_writers as W
    return W.write_bdf(path, W.prepare(mesh, units=units), units=units)


# ------------------------------------------------------------------------------------------------ basics
def _conn(mesh: ShellMesh) -> list[list[int]]:
    return [list(map(int, q)) for q in mesh.quads] + [list(map(int, t)) for t in mesh.trias]


def _counts(mesh: ShellMesh) -> dict:
    return {"quads": int(len(mesh.quads)), "trias": int(len(mesh.trias))}


def _normal(X: np.ndarray) -> np.ndarray:
    n = np.cross(X[2] - X[0], X[-1] - X[1]) if len(X) == 4 else np.cross(X[1] - X[0], X[2] - X[0])
    return n / max(float(np.linalg.norm(n)), 1e-300)


def _ids(region) -> frozenset[int]:
    if isinstance(region, Region):
        return region.elements
    return frozenset(int(e) for e in region)


def region_from_elements(ids) -> Region:
    return Region(frozenset(int(e) for e in ids))


def _node_elems(conn: list[list[int]]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for e, c in enumerate(conn):
        for v in c:
            out.setdefault(v, []).append(e)
    return out


def _edge_elems(conn: list[list[int]], only=None) -> dict[tuple[int, int], list[int]]:
    out: dict[tuple[int, int], list[int]] = {}
    for e, c in enumerate(conn):
        if only is not None and e not in only:
            continue
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            out.setdefault((min(a, b), max(a, b)), []).append(e)
    return out


def grow(mesh: ShellMesh, region, layers: int = 1) -> Region:
    conn = _conn(mesh)
    ne = _node_elems(conn)
    got = set(_ids(region))
    for _ in range(max(0, int(layers))):
        got |= {f for e in list(got) for v in conn[e] for f in ne[v]}
    return Region(frozenset(got))


def region_from_box(mesh: ShellMesh, centre_xyz, u_dir, half_u_mm: float, half_v_mm: float) -> Region:
    """Elements whose centres lie in a u-by-v rectangle measured ON the surface: walked from the element nearest the
    centre, each step's (u, v) added in the frame of the element it leaves (u laid onto each element's plane)."""
    conn = _conn(mesh)
    if not conn:
        return Region(frozenset())
    X = mesh.xyz
    C = np.asarray([X[c].mean(axis=0) for c in conn])
    N = np.asarray([_normal(X[c]) for c in conn])
    c0 = np.asarray(centre_xyz, dtype=float)
    e0 = int(np.argmin(np.linalg.norm(C - c0, axis=1)))
    nbr: dict[int, list[int]] = {}
    for _k, es in _edge_elems(conn).items():
        for a in es:
            nbr.setdefault(a, []).extend(b for b in es if b != a)

    def frame(e: int, u: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        u = u - (u @ N[e]) * N[e]
        u = u / max(float(np.linalg.norm(u)), 1e-300)
        return u, np.cross(N[e], u)

    u0, v0 = frame(e0, np.asarray(u_dir, dtype=float))
    d = C[e0] - c0
    st = {e0: (float(d @ u0), float(d @ v0), u0)}
    todo = [e0]
    got = set()
    while todo:
        e = todo.pop()
        s, t, u = st[e]
        if abs(s) > half_u_mm or abs(t) > half_v_mm:
            continue
        got.add(e)
        uu, vv = frame(e, u)
        for f in nbr.get(e, []):
            if f in st:
                continue
            step = C[f] - C[e]
            uf, _vf = frame(f, uu)
            st[f] = (s + float(step @ uu), t + float(step @ vv), uf)
            todo.append(f)
    return Region(frozenset(got))


def _loops(conn: list[list[int]], region: frozenset[int]) -> list[list[int]]:
    """The region's boundary edges (used once inside it) chained into closed loops, in the elements' own direction."""
    use = _edge_elems(conn, region)
    nxt: dict[int, list[int]] = {}
    for e in region:
        c = conn[e]
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            if len(use[(min(a, b), max(a, b))]) == 1:
                nxt.setdefault(a, []).append(b)
    loops, seen = [], set()
    for a0 in sorted(nxt):
        if a0 in seen:
            continue
        lp, a = [], a0
        while True:
            seen.add(a)
            lp.append(a)
            cand = [b for b in nxt.get(a, []) if b not in seen]
            if not cand:
                break
            a = cand[0]
        loops.append(lp)
    return loops


def region_boundary(mesh: ShellMesh, region) -> list[Loop]:
    return _region_boundary(_consistent(mesh), region)


def _region_boundary(mesh: ShellMesh, region) -> list[Loop]:
    conn = _conn(mesh)
    reg = _ids(region)
    X = mesh.xyz
    out = []
    loops = _loops(conn, reg)
    lens = [sum(float(np.linalg.norm(X[lp[(k + 1) % len(lp)]] - X[lp[k]])) for k in range(len(lp))) for lp in loops]
    ne = _node_elems(conn)
    for i, lp in enumerate(loops):
        turn = []
        for k, v in enumerate(lp):
            a, b = X[lp[k - 1]], X[lp[(k + 1) % len(lp)]]
            ns = [_normal(X[conn[e]]) for e in ne.get(v, []) if e in reg]
            n = np.mean(ns, axis=0) if ns else np.zeros(3)
            d1, d2 = X[v] - a, b - X[v]
            d1, d2 = d1 - (d1 @ n) * n, d2 - (d2 @ n) * n
            c = float(np.dot(d1, d2) / max(np.linalg.norm(d1) * np.linalg.norm(d2), 1e-300))
            turn.append(math.degrees(math.acos(max(-1.0, min(1.0, c)))))
        corners = [k for k in sorted(range(len(lp)), key=lambda k: -turn[k]) if turn[k] >= CORNER_TURN_DEG]
        out.append(Loop(nodes=lp, corners=corners, outer=bool(lens[i] == max(lens))))
    return out


#: a boundary node turning by at least this much (degrees, in the surface) is a corner
CORNER_TURN_DEG = 45.0
#: smoothing rounds tried on a refill that folded before it is refused
FOLD_SMOOTH_ROUNDS = 10
#: rows next to the longer side that take a count difference (refilled by gmsh with their edge nodes fixed)
TRANSITION_ROWS = 2
#: smoothing rounds a free refill gets before it is returned (evens the sizes; never past a fold)
FREE_SMOOTH_ROUNDS = 5
#: a ring that does not fit is tried once more this much narrower (then one ring fewer)
RING_NARROW = 0.6
#: a result whose elements stand off the mid-surface by more than this share of their size is refused
GAP_REFUSE = 0.2
#: ... and never further off than the old elements there stood (times GAP_KEEP), unless within GAP_SMALL of their size
GAP_KEEP = 1.25
GAP_SMALL = 0.02


def split_region(mesh: ShellMesh, region, p0_xyz, p1_xyz) -> tuple[Region, Region]:
    """The region cut along the surface line through p0 and p1: each element goes to the side its centre is on, the
    side measured across the line in the surface's mean plane there."""
    conn = _conn(mesh)
    reg = sorted(_ids(region))
    X = mesh.xyz
    if not reg:
        return Region(frozenset()), Region(frozenset())
    p0, p1 = np.asarray(p0_xyz, dtype=float), np.asarray(p1_xyz, dtype=float)
    n = np.mean([_normal(X[conn[e]]) for e in reg], axis=0)
    across = np.cross(n, p1 - p0)
    a, b = set(), set()
    for e in reg:
        (a if float((X[conn[e]].mean(axis=0) - p0) @ across) >= 0 else b).add(e)
    return Region(frozenset(a)), Region(frozenset(b))


# ------------------------------------------------------------------------------------------------ rebuilding
def _rebuild(mesh: ShellMesh, drop: frozenset[int], new_xyz: np.ndarray, quads: list, trias: list,
             moved: dict[int, np.ndarray] | None = None) -> tuple[ShellMesh, list[int], np.ndarray]:
    """A new mesh: `drop` elements removed, `quads`/`trias` (node indices; >= len(xyz) for new_xyz rows) added with
    the dropped elements' most common wall/mid/part, nodes no longer used removed. Returns (mesh, new element ids,
    old node index -> new index (-1 gone))."""
    n0 = len(mesh.xyz)
    xyz = np.vstack([mesh.xyz, np.asarray(new_xyz, dtype=float).reshape(-1, 3)])
    for v, p in (moved or {}).items():
        xyz[v] = p
    q0 = len(mesh.quads)
    keep_q = [e for e in range(q0) if e not in drop]
    keep_t = [e for e in range(len(mesh.trias)) if q0 + e not in drop]
    like = sorted(drop)[0] if drop else 0
    mq = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    mt = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    Q = np.vstack([mq[keep_q], np.asarray(quads, dtype=np.int64).reshape(-1, 4)])
    T = np.vstack([mt[keep_t], np.asarray(trias, dtype=np.int64).reshape(-1, 3)])
    old_order = keep_q + [None] * len(quads) + [q0 + e for e in keep_t] + [None] * len(trias)

    def pick(arr):
        return [arr[e] if e is not None else arr[like] for e in old_order]

    used = np.zeros(len(xyz), dtype=bool)
    used[Q.ravel()] = True
    used[T.ravel()] = True
    remap = -np.ones(len(xyz), dtype=np.int64)
    remap[used] = np.arange(int(used.sum()))
    groups = {}
    nq_new = len(Q)
    new_ids = list(range(len(keep_q), len(keep_q) + len(quads))) + list(
        range(nq_new + len(keep_t), nq_new + len(keep_t) + len(trias)))
    old_to_new = {e: i for i, e in enumerate(old_order) if e is not None}
    for g, es in mesh.groups.items():
        es = [int(x) for x in np.asarray(es).ravel()]
        got = [old_to_new[e] for e in es if e in old_to_new]
        if any(e in drop for e in es):
            got += new_ids
        groups[g] = np.asarray(sorted(got), dtype=np.int64)
    out = ShellMesh(
        xyz=xyz[used], quads=remap[Q], trias=remap[T],
        wall=np.asarray(pick(np.asarray(mesh.wall)), dtype=float),
        mid=pick(list(mesh.mid)), part=pick(list(mesh.part)), groups=groups,
        node_wall=(None if mesh.node_wall is None else np.concatenate(
            [mesh.node_wall, np.full(len(xyz) - n0, float(np.mean(mesh.node_wall)))])[used]),
        varies=(None if mesh.varies is None else np.asarray(
            [bool(mesh.varies[e]) if e is not None else False for e in old_order])),
        zoffs=(None if mesh.zoffs is None else np.asarray(
            [float(mesh.zoffs[e]) if e is not None else 0.0 for e in old_order])),
        notes=list(mesh.notes), part_names=dict(mesh.part_names))
    fl = getattr(mesh, "_flip", None)
    if fl is not None:
        out._flip = np.asarray([bool(fl[e]) if e is not None else False for e in old_order], dtype=bool)
    return out, new_ids, remap[:n0]


def _flip_set(conn: list[list[int]]) -> np.ndarray:
    """Elements to turn over so that each connected piece of the mesh runs one way round (neighbours cross their
    shared edge in opposite directions); the way most of a piece's elements already run is kept."""
    ee = _edge_elems(conn)
    flip = np.zeros(len(conn), dtype=bool)
    seen = np.zeros(len(conn), dtype=bool)
    for s in range(len(conn)):
        if seen[s]:
            continue
        comp, stack = [s], [s]
        seen[s] = True
        while stack:
            e = stack.pop()
            c = conn[e][::-1] if flip[e] else conn[e]
            for k in range(len(c)):
                a, b = c[k], c[(k + 1) % len(c)]
                es = ee[(min(a, b), max(a, b))]
                if len(es) != 2:
                    continue
                f = es[0] if es[1] == e else es[1]
                if seen[f]:
                    continue
                cf = conn[f]
                flip[f] = any(cf[j] == a and cf[(j + 1) % len(cf)] == b for j in range(len(cf)))
                seen[f] = True
                stack.append(f)
                comp.append(f)
        if 2 * int(flip[comp].sum()) > len(comp):
            flip[comp] = ~flip[comp]
    return flip


def _turned(mesh: ShellMesh, flip: np.ndarray) -> ShellMesh:
    """The mesh with the flagged elements turned over (node order reversed); `_flip` remembers which, so a tool's
    result can be turned back (_rebuild carries it)."""
    import dataclasses
    q = len(mesh.quads)
    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4).copy()
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3).copy()
    fq, ft = flip[:q], flip[q:]
    Q[fq] = Q[fq][:, [0, 3, 2, 1]]
    T[ft] = T[ft][:, [0, 2, 1]]
    out = dataclasses.replace(mesh, quads=Q, trias=T)
    out._flip = np.asarray(flip, dtype=bool).copy()
    return out


def _consistent(mesh: ShellMesh) -> ShellMesh:
    """The mesh itself when its elements already run one way round each piece; else a turned working copy."""
    flip = _flip_set(_conn(mesh))
    return _turned(mesh, flip) if flip.any() else mesh


def _turn_back(out: ShellMesh) -> ShellMesh:
    """A tool's result on a turned working copy with the kept elements turned back as they came in (new elements
    keep the way their neighbours ran in the copy: the way most of the piece ran)."""
    flip = getattr(out, "_flip", None)
    if flip is None:
        return out
    back = _turned(out, flip)
    del back._flip
    return back


def _limits(mesh: ShellMesh) -> dict:
    """The elements past Nastran's own GEOMCHECK limits (the shell route's hard limits, shell_quality) or not valid:
    {"past": how many, "by_check": {card: how many}}."""
    from meshpipeline.engines import shell_quality as SQ
    q = SQ.quad_measures(mesh.xyz, np.asarray(mesh.quads).reshape(-1, 4)) if len(mesh.quads) else {}
    t = SQ.tria_measures(mesh.xyz, np.asarray(mesh.trias).reshape(-1, 3)) if len(mesh.trias) else {}
    past = np.zeros(mesh.n_elements, dtype=bool)
    by: dict[str, int] = {}
    for shape, key, op, limit, card in SQ.NASTRAN_LIMITS:
        d, off = (q, 0) if shape == "quad" else (t, len(mesh.quads))
        if key in d:
            p = SQ.solver_past(np.asarray(d[key]), op, limit)
            by[card] = int(p.sum())
            past[off:off + len(p)] |= p
    for d, off in ((q, 0), (t, len(mesh.quads))):
        if "min_jacobian" in d:
            p = np.asarray(d["min_jacobian"]) <= 0
            by["not valid"] = by.get("not valid", 0) + int(p.sum())
            past[off:off + len(p)] |= p
    return {"past": int(past.sum()), "by_check": {k: v for k, v in by.items() if v}}


#: rounds the product's own limit mend (shell_quality.relax_past) gets on a tool's new nodes
MEND_ROUNDS = 10


def _mend(mesh: ShellMesh, cad, touched) -> ShellMesh:
    """The new elements' inside nodes moved by the product's limit mend (shell_quality.relax_past: a node moves to
    its neighbours' middle, on the surface, only when its elements come out with fewer past Nastran's limits); the
    edge of the redone area stays. The same mesh when nothing moved."""
    import dataclasses

    from meshpipeline.engines import shell_quality as SQ
    conn = _conn(mesh)
    reg = frozenset(int(e) for e in touched)
    if not reg:
        return mesh
    bnd = {v for lp in _loops(conn, reg) for v in lp}
    inner = sorted({v for e in reg for v in conn[e]} - bnd)
    if not inner:
        return mesh
    movable = np.zeros(len(mesh.xyz), dtype=bool)
    movable[inner] = True
    keep = getattr(mesh, "_keep", None)          # (nodes a tool laid on a CAD line: the mend leaves them there)
    if keep:
        movable[sorted(keep)] = False
    proj = (lambda _nodes, pts: cad.project(pts)) if cad is not None else None
    X2, n = SQ.relax_past(mesh.xyz, np.asarray(mesh.quads).reshape(-1, 4), np.asarray(mesh.trias).reshape(-1, 3),
                          movable, rounds=MEND_ROUNDS, project=proj)
    if not n:
        return mesh
    fl = getattr(mesh, "_flip", None)
    out = dataclasses.replace(mesh, xyz=np.asarray(X2, dtype=float))
    if fl is not None:
        out._flip = fl
    return out


def _keep_at(out: ShellMesh, new_ids, Pk: np.ndarray) -> ShellMesh:
    """Mark the new elements' nodes standing at Pk (a mesh line laid on a CAD line) for _mend to leave in place."""
    from scipy.spatial import cKDTree
    conn = _conn(out)
    vs = sorted({v for e in new_ids for v in conn[e]})
    if not vs or not len(Pk):
        return out
    d, i = cKDTree(out.xyz[vs]).query(np.asarray(Pk, dtype=float).reshape(-1, 3))
    scale = float(np.ptp(out.xyz[vs], axis=0).max()) or 1.0
    out._keep = {vs[int(j)] for dd, j in zip(d, i, strict=True) if dd <= 1e-6 * scale}
    return out


def _frozen_ok(mesh: ShellMesh, out: ShellMesh, nodes: set[int], remap: np.ndarray) -> bool:
    """Every frozen node kept, at bit-identical coordinates."""
    for v in nodes:
        w = int(remap[v])
        if w < 0 or not np.array_equal(mesh.xyz[v], out.xyz[w]):
            return False
    return True


def _orient(mesh: ShellMesh, reg: frozenset[int], elems: list[list[int]], X: np.ndarray) -> list[list[int]]:
    """New elements turned to the side of the elements they replace (nearest old element's normal)."""
    conn = _conn(mesh)
    C = np.asarray([mesh.xyz[conn[e]].mean(axis=0) for e in reg])
    N = np.asarray([_normal(mesh.xyz[conn[e]]) for e in reg])
    out = []
    for c in elems:
        P = X[c]
        k = int(np.argmin(np.linalg.norm(C - P.mean(axis=0), axis=1)))
        out.append(c if float(_normal(P) @ N[k]) >= 0 else c[::-1])
    return out


def _min_jac(P: np.ndarray, n: np.ndarray) -> float:
    """A quad's (or tria's) smallest corner cross product along n over its two edges' lengths (sin of the corner)."""
    m = len(P)
    out = 1.0
    for k in range(m):
        a, b = P[(k + 1) % m] - P[k], P[k - 1] - P[k]
        s = float(np.cross(a, b) @ n) / max(float(np.linalg.norm(a) * np.linalg.norm(b)), 1e-300)
        out = min(out, s)
    return out


# ------------------------------------------------------------------------------------------------ tools
def _remesh_rows(mesh, cad, args) -> ToolResult:
    reg = _ids(args["region"])
    loops = _region_boundary(mesh, reg)
    if len(loops) == 2 and _closes_round(mesh, reg, loops):
        # (a closed strip - a band round a tube or boss, its two loops kept: rows all the way round)
        return _band_rows(mesh, cad, reg, loops, args.get("n_v"))
    if len(loops) != 1:
        return ToolResult(False, mesh, note=f"the region has {len(loops)} boundary loops; rows need one loop "
                                            "with four corners (no hole inside), or two loops round a closed band")
    lp = loops[0]
    nodes = lp.nodes
    L = len(nodes)
    given = args.get("corners")
    if given is not None:
        given = [int(v) for v in given]
        if len(set(given)) != 4 or any(v not in nodes for v in given):
            return ToolResult(False, mesh, note="the four corners given are not four different nodes on the region's "
                                                "edge")
        ci = sorted(nodes.index(v) for v in given)
    elif len(lp.corners) == 3:
        ci = sorted(lp.corners)
        return _rows_tri(mesh, cad, reg, [[nodes[(ci[k] + j) % L] for j in range((ci[(k + 1) % 3] - ci[k]) % L + 1)]
                                          for k in range(3)], set(nodes))
    elif len(lp.corners) < 4:
        return ToolResult(False, mesh, note=f"the region's boundary has {len(lp.corners)} corners; rows need four "
                                            "(or three: a Y of three blocks)")
    else:
        ci = _four_corners(mesh, reg, lp)
    sides = [[nodes[(ci[k] + j) % L] for j in range((ci[(k + 1) % 4] - ci[k]) % L + 1)] for k in range(4)]
    m = [len(s) - 1 for s in sides]
    n_u, n_v = args.get("n_u"), args.get("n_v")
    if (n_u is not None and int(n_u) not in (m[0], m[2])) or (n_v is not None and int(n_v) not in (m[1], m[3])):
        return ToolResult(False, mesh, note=f"the frozen boundary has {m[0]}/{m[2]} and {m[1]}/{m[3]} elements on "
                                            "opposite sides; other counts would move boundary nodes")
    pre = ""
    which = args.get("may_resplit_side")
    if which is not None and which is not False:
        if given is not None:
            # (side k runs from the k-th corner given: put the sides in that order)
            k0 = [s[0] for s in sides].index(given[0])
            sides = sides[k0:] + sides[:k0]
            if sides[1][0] != given[1]:
                sides = [s[::-1] for s in sides[::-1]]
                k1 = [s[0] for s in sides].index(given[0])
                sides = sides[k1:] + sides[:k1]
        got = _rows_resplit(mesh, cad, reg, sides, which, args.get("relay_rows", 1))
        if isinstance(got, ToolResult):
            return got
        pre = f"no side resplit ({got}); "
    res = _rows_plain(mesh, cad, reg, sides, set(nodes))
    res.note = pre + res.note
    return res


def _rows_plain(mesh, cad, reg: frozenset[int], sides: list[list[int]], frozen: set[int]) -> ToolResult:
    """Rows in a four-sided area whose edge stays exactly as it is."""
    conn = _conn(mesh)
    m = [len(s) - 1 for s in sides]
    if m[0] != m[2] or m[1] != m[3]:
        return _rows_transition(mesh, cad, reg, sides, frozen)
    X = mesh.xyz
    B, R, T, Lf = (X[sides[0]], X[sides[1]], X[sides[2]][::-1], X[sides[3]][::-1])

    def arc(P):
        d = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))])
        return d / max(float(d[-1]), 1e-300)

    sb, st, sl, sr = arc(B), arc(T), arc(Lf), arc(R)
    nu, nv = m[0], m[1]
    G = -np.ones((nu + 1, nv + 1), dtype=np.int64)
    G[:, 0] = sides[0]
    G[nu, :] = sides[1]
    G[:, nv] = sides[2][::-1]
    G[0, :] = sides[3][::-1]
    new_pts, idx = [], len(X)
    for i in range(1, nu):
        for j in range(1, nv):
            u, v = sb[i], sl[j]
            for _ in range(4):
                u = (1 - v) * sb[i] + v * st[i]
                v = (1 - u) * sl[j] + u * sr[j]
            p = ((1 - v) * B[i] + v * T[i] + (1 - u) * Lf[j] + u * R[j]
                 - ((1 - u) * (1 - v) * B[0] + u * (1 - v) * B[-1] + u * v * T[-1] + (1 - u) * v * T[0]))
            new_pts.append(p)
            G[i, j] = idx
            idx += 1
    P = np.asarray(new_pts, dtype=float).reshape(-1, 3)
    if cad is not None and len(P):
        P = cad.project(P)
    allX = np.vstack([X, P])
    quads = [[int(G[i, j]), int(G[i + 1, j]), int(G[i + 1, j + 1]), int(G[i, j + 1])]
             for i in range(nu) for j in range(nv)]
    quads = _orient(mesh, reg, quads, allX)
    C = np.asarray([X[conn[e]].mean(axis=0) for e in reg])
    N = np.asarray([_normal(X[conn[e]]) for e in reg])
    for q in quads:
        Pq = allX[q]
        k = int(np.argmin(np.linalg.norm(C - Pq.mean(axis=0), axis=1)))
        if _min_jac(Pq, N[k]) <= 0.05:
            # (laid out in space a row folds: lay it out on the flattened area instead, folds smoothed there)
            return _rows_transition(mesh, cad, reg, sides, frozen)
    out, new_ids, remap = _rebuild(mesh, reg, P, quads, [])
    gap = _gap(cad, P)
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=gap, note=f"{len(reg)} elements replaced by {nu} x {nv} rows of quads")


def _four_corners(mesh: ShellMesh, reg: frozenset[int], lp: Loop) -> list[int]:
    """The loop's four corners for rows: of its sharp turns, the four whose flat-map quadrilateral is largest (a
    staircase edge's inner steps are passed over); positions in lp.nodes, in loop order."""
    import itertools
    cand = lp.corners[:10]
    if len(cand) <= 4:
        return sorted(cand)
    uv, _t = _flatten(mesh, reg)
    U = np.asarray([uv[v] for v in lp.nodes])

    def area(ix):
        P = U[list(ix)]
        return abs(0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])))

    return sorted(max(itertools.combinations(sorted(cand), 4), key=area))


# ------------------------------------------------------------------------------------------------ four-sided areas
#: four_sided_area: a side may bend this much at a node along it (degrees, in the surface) and still be one side
SIDE_TURN_DEG = 40.0
#: four_sided_area: each corner turns at least this much (else the area is three-sided there)
CORNER_MIN_DEG = 25.0
#: four_sided_area: the most elements an area grows to
FOUR_SIDED_MAX = 3000
#: four_sided_area: a layer that leaves a side bent may take up to this many more layers to straighten it
FOUR_SIDED_LOOKAHEAD = 2
#: rows: the longer of two unequal opposite sides has at most this many times the shorter's count per row across
ROW_RATIO_MAX = 3


class FourSided(tuple):
    """four_sided_area's answer. Unpacks as (region, corners); also .counts (elements along each side; side k runs
    corners[k] -> corners[k+1]), .stops (why each side stopped growing), .left_out (picked triangles outside it)."""

    def __new__(cls, region: Region, corners: list[int], counts: list[int], stops: list[str], left_out: int):
        t = super().__new__(cls, (region, corners))
        t.region, t.corners, t.counts, t.stops, t.left_out = region, corners, counts, stops, left_out
        return t


def _cycle(conn: list[list[int]], block, ee_all=None) -> list[int] | None:
    """The block's boundary as one simple closed loop of nodes (either direction), or None when it has a hole, is
    pinched at a node or is not one piece."""
    use: dict[tuple[int, int], int] = {}
    for e in block:
        c = conn[e]
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            key = (min(a, b), max(a, b))
            use[key] = use.get(key, 0) + 1
    adj: dict[int, list[int]] = {}
    for (a, b), n in use.items():
        if n == 1:
            adj.setdefault(a, []).append(b)
            adj.setdefault(b, []).append(a)
    if not adj or any(len(x) != 2 for x in adj.values()):
        return None
    a0 = min(adj)
    lp, prev, a = [a0], None, a0
    while True:
        nx = adj[a][0] if adj[a][0] != prev else adj[a][1]
        if nx == a0:
            break
        lp.append(nx)
        prev, a = a, nx
        if len(lp) > len(adj):
            return None
    return lp if len(lp) == len(adj) else None


def _turns(mesh: ShellMesh, conn, ne, reg, lp: list[int]) -> list[float]:
    """Each loop node's turn (degrees) measured in the surface (the mean plane of the region's elements there)."""
    X = mesh.xyz
    out = []
    for k, v in enumerate(lp):
        a, b = X[lp[k - 1]], X[lp[(k + 1) % len(lp)]]
        ns = [_normal(X[conn[e]]) for e in ne[v] if e in reg]
        n = np.mean(ns, axis=0) if ns else np.zeros(3)
        n = n / max(float(np.linalg.norm(n)), 1e-300)
        d1, d2 = X[v] - a, b - X[v]
        d1, d2 = d1 - (d1 @ n) * n, d2 - (d2 @ n) * n
        c = float(np.dot(d1, d2) / max(np.linalg.norm(d1) * np.linalg.norm(d2), 1e-300))
        out.append(math.degrees(math.acos(max(-1.0, min(1.0, c)))))
    return out


def _sides_of(lp: list[int], corners: list[int]) -> list[list[int]] | None:
    """The loop cut at the four corners into four node chains, side k from corners[k] to corners[k+1]; the loop is read
    in whichever direction puts the corners in order; None when they are not in loop order."""
    if len(set(corners)) != 4 or any(c not in lp for c in corners):
        return None
    for seq in (lp, lp[::-1]):
        L = len(seq)
        pos = [seq.index(c) for c in corners]
        n = [(pos[(k + 1) % 4] - pos[k]) % L for k in range(4)]
        if sum(n) == L and min(n) > 0:
            return [[seq[(pos[k] + j) % L] for j in range(n[k] + 1)] for k in range(4)]
    return None


def four_sided_area(mesh: ShellMesh, cad=None, pick=None, seed_element: int | None = None,
                    size_mm: float | None = None):
    """A block of whole element layers grown from one element until each side meets a feature line, the mesh edge,
    the pick's edge or `size_mm`, kept four-sided with straight sides (rows-ready). Returns FourSided (unpacks as
    (Region, corner node ids)) or a str saying why not. Never raises."""
    try:
        return _four_sided(_consistent(mesh), cad, pick, seed_element, size_mm)
    except Exception as exc:  # noqa: BLE001 - a bad spot is said, never raised
        return f"no four-sided area could be laid out here ({type(exc).__name__}: {str(exc)[:120]})"


#: four_sided_area: seeds tried when the one asked (or the pick's middle) does not start or grow far
FOUR_SIDED_SEEDS = 8


def _four_sided(mesh: ShellMesh, cad, pick, seed, size):
    conn = _conn(mesh)
    if not conn:
        return "the mesh is empty"
    X = mesh.xyz
    q = len(mesh.quads)
    pick_ids = _ids(pick) if pick is not None else None
    if seed is not None and not 0 <= int(seed) < len(conn):
        return f"there is no element {seed}"
    if seed is None and not pick_ids:
        return "give a pick (element ids) or a seed element"
    ee, ne = _edge_elems(conn), _node_elems(conn)
    face: dict[int, int] = {}
    use_faces = cad is not None and hasattr(cad, "faces_at")

    def faces(es):
        todo = [e for e in es if e not in face]
        if todo:
            F = (cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in todo])) if use_faces
                 else np.zeros(len(todo), dtype=np.int64))
            face.update(zip(todo, (int(f) for f in np.asarray(F).ravel()), strict=True))
        return [face[e] for e in es]

    # (seeds: the one asked first, then the pick's quads nearest its middle - a seed inside a triangle fan often
    # cannot start a four-sided block, a quad next to it can)
    seeds = [int(seed)] if seed is not None else []
    if pick_ids:
        ids = sorted(pick_ids)
        C = np.asarray([X[conn[e]].mean(axis=0) for e in ids])
        c0 = X[conn[int(seed)]].mean(axis=0) if seed is not None else C.mean(axis=0)
        order = [ids[i] for i in np.argsort(np.linalg.norm(C - c0, axis=1))]
        seeds += [e for e in order if e < q and e not in seeds][:FOUR_SIDED_SEEDS - len(seeds)]
        if seed is None:
            seeds = [order[0]] + [e for e in seeds if e != order[0]]
    elif len(conn[int(seed)]) == 3:
        near = sorted({f for v in conn[int(seed)] for f in ne[v] if f < q},
                      key=lambda f: float(np.linalg.norm(X[conn[f]].mean(axis=0) - X[conn[int(seed)]].mean(axis=0))))
        seeds += near[:FOUR_SIDED_SEEDS - 1]
    tri_pick = {e for e in (pick_ids or ()) if e >= q}

    best, why_first = None, ""
    for s in seeds:
        got = _grow_area(mesh, conn, ee, ne, faces, pick_ids, s, size)
        if isinstance(got, str):
            why_first = why_first or got
            continue
        blk = got[0][-1][0]
        score = (len(tri_pick & blk), len(blk))
        if best is None or score > best[0]:
            best = (score, got)
        if not tri_pick or score[0] == len(tri_pick):
            break
    if best is None:
        return f"no four-sided block starts here ({why_first})"
    history, stops = best[1]
    # (the largest block whose rows lay out without a fold: a bent surface can fold a row; step back then)
    blk, cs = history[0]
    for b_, c_ in history[::-1][:6]:
        if len(history) == 1 or _rows_lay_out(mesh, cad, b_, c_):
            blk, cs = b_, c_
            break
    sd = _sides_of(_cycle(conn, blk), cs)
    return FourSided(Region(frozenset(blk)), [int(v) for v in cs], [len(x) - 1 for x in sd],
                     [x or "still growing" for x in stops], len(tri_pick - blk))


def _grow_area(mesh: ShellMesh, conn, ee, ne, faces, pick_ids, seed: int, size):
    """four_sided_area from one seed: (history of rows-ready blocks [(block, corners)], why each side stopped), or
    why the seed does not start one."""
    X = mesh.xyz
    f0 = faces([seed])[0]

    def why_not(es) -> str:
        if pick_ids is not None and any(e not in pick_ids for e in es):
            return "the pick's edge"
        if any(f != f0 for f in faces(sorted(es))):
            return "a feature line"
        return ""

    # (the first block: the seed quad, or a triangle with its neighbour across its longest edge)
    c = conn[seed]
    if len(c) == 4:
        block, corners = {seed}, list(c)
    else:
        ed = sorted(((c[k], c[(k + 1) % 3]) for k in range(3)),
                    key=lambda ab: -float(np.linalg.norm(X[ab[0]] - X[ab[1]])))
        block = None
        for a, b in ed:
            oth = [f for f in ee[(min(a, b), max(a, b))] if f != seed and not why_not([f])]
            if oth:
                block = {seed, oth[0]}
                break
        if block is None:
            return "the seed triangle has no neighbour on its face to make a four-sided start"
        lp = _cycle(conn, block)
        if lp is None or len(lp) not in (4, 5):
            return "the seed and its neighbour do not make a four-sided start"
        if len(lp) == 5:
            t = _turns(mesh, conn, ne, block, lp)
            lp = [v for k, v in enumerate(lp) if k != int(np.argmin(t))]
        corners = list(lp)

    def shape(blk, cs) -> tuple[list[list[int]] | None, str]:
        """(sides, "") when the block is rows-ready, else (None or sides, why)."""
        lp_ = _cycle(conn, blk)
        if lp_ is None:
            return None, "it would wrap round a hole or pinch"
        sd = _sides_of(lp_, cs)
        if sd is None:
            return None, "its corners would fall out of order"
        t = dict(zip(lp_, _turns(mesh, conn, ne, blk, lp_), strict=True))
        if any(t[v] < CORNER_MIN_DEG for v in cs):
            return sd, "a corner would flatten out"
        if any(t[v] > SIDE_TURN_DEG for s in sd for v in s[1:-1]):
            return sd, "a side would bend"
        m = [len(s) - 1 for s in sd]
        if m[0] != m[2] and m[1] != m[3]:
            return sd, "both pairs of opposite sides would differ"
        for a, b, across in ((m[0], m[2], min(m[1], m[3])), (m[1], m[3], min(m[0], m[2]))):
            if max(a, b) > ROW_RATIO_MAX ** max(1, across) * min(a, b):
                return sd, "opposite sides would differ too much for rows"
        return sd, ""

    def layer(blk, cs, k) -> tuple[set[int], list[int]] | str:
        """The whole element layer beyond side k and the block's new corners, or why the side stops."""
        sd = _sides_of(_cycle(conn, blk) or [], cs)
        if sd is None:
            return "the block lost its shape"
        S = sd[k]
        lay: set[int] = set()
        for a, b in zip(S[:-1], S[1:], strict=True):
            out = [f for f in ee[(min(a, b), max(a, b))] if f not in blk]
            if not out:
                return "the mesh edge"
            lay |= set(out)
        lay |= {f for v in S[1:-1] for f in ne[v] if f not in blk}
        new_c = list(cs)
        blk_nodes = {v for e in blk for v in conn[e]}
        for end, nxt, prev, slot in ((S[0], S[1], sd[k - 1][-2], k), (S[-1], S[-2], sd[(k + 1) % 4][1], (k + 1) % 4)):
            # (round the corner from the element across side k towards the next side, up to the edge that best
            # carries the next side straight on: that edge's far node is the new corner)
            d = X[end] - X[prev]
            g = [f for f in ee[(min(end, nxt), max(end, nxt))] if f not in blk]
            fan, best, w_best, n_fan, came = [], -2.0, None, 0, nxt
            while len(g) == 1 and g[0] not in fan:
                fan.append(g[0])
                cg = conn[g[0]]
                i = cg.index(end)
                x = [y for y in (cg[i - 1], cg[(i + 1) % len(cg)]) if y != came]
                if len(x) != 1 or x[0] == prev or x[0] in blk_nodes:
                    break
                x = x[0]
                cos = float((X[x] - X[end]) @ d) / max(float(np.linalg.norm(X[x] - X[end]) * np.linalg.norm(d)),
                                                     1e-300)
                if cos > best:
                    best, w_best, n_fan = cos, x, len(fan)
                came = x
                g = [f for f in ee[(min(end, x), max(end, x))] if f not in blk and f not in fan]
            if w_best is None or best < math.cos(math.radians(80.0)):
                return "a corner"
            lay |= set(fan[:n_fan])
            new_c[slot] = w_best
        w = why_not(lay)
        if w:
            return w
        return lay, new_c

    sd, why = shape(block, corners)
    if sd is None or why:
        return f"the seed element does not start a four-sided area ({why})"
    history = [(frozenset(block), list(corners))]
    stops = [""] * 4
    soft = [0] * 4             # (block size when a side stopped for its shape: it is tried again once others grew)
    while len(block) < FOUR_SIDED_MAX:
        grew = False
        for k in range(4):
            if stops[k] and not (soft[k] and len(block) > soft[k]):
                continue
            stops[k], soft[k] = "", 0
            sd, _w = shape(block, corners)
            if size is not None:
                ext = 0.5 * sum(float(np.sum(np.linalg.norm(np.diff(X[sd[j]], axis=0), axis=1)))
                                for j in ((k + 1) % 4, (k + 3) % 4))
                if ext >= float(size):
                    stops[k] = "the size asked"
                    continue
            blk, cs, why, hard = set(block), list(corners), "", False
            for _ in range(1 + FOUR_SIDED_LOOKAHEAD):
                got = layer(blk, cs, k)
                if isinstance(got, str):
                    why, hard = got, True
                    break
                blk |= got[0]
                cs = got[1]
                sd2, why = shape(blk, cs)
                if sd2 is None:
                    hard = True
                    break
                if not why:
                    break
            if why or len(blk) > FOUR_SIDED_MAX:
                stops[k] = why or "the most elements an area takes"
                soft[k] = 0 if hard else len(block)
                continue
            block, corners, grew = blk, cs, True
            history.append((frozenset(block), list(corners)))
        if not grew:
            break
    return history, stops


def _rows_lay_out(mesh: ShellMesh, cad, blk: frozenset[int], cs: list[int]) -> bool:
    try:
        return bool(_remesh_rows(mesh, cad, {"region": Region(blk), "corners": cs}).ok)
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------------------------------------ rows with transitions
def _arc(P: np.ndarray) -> np.ndarray:
    d = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))])
    return d / max(float(d[-1]), 1e-300)


def _along(P: np.ndarray, sP: np.ndarray, s: float) -> np.ndarray:
    return np.asarray([np.interp(s, sP, P[:, j]) for j in range(P.shape[1])])


def _row_ok(f: int, g: int, limit: int) -> bool:
    """One all-quad row can take f elements on one side down to g on the other (a triangle when f - g is odd):
    2:1 cells pair up (4 -> 2), 3:1 cells (3 -> 1) only when limit is 3."""
    d = f - g
    if d < 0:
        return False
    p, n21 = divmod(d, 2)
    return (2 * p + n21 <= g) if limit == 2 else (p + n21 <= g)


def _row_counts(a: int, b: int, nv: int, t_min: int = 1, max_limit: int = 3) -> tuple[list[int], int] | None:
    """Element counts on each row line from the finer side (a) to the coarser (b) over nv rows - the change taken in
    the fewest rows next to the finer side (stacked template rows look wavy), 2:1 cells before 3:1 ones - and the
    ratio used; None when nv rows cannot take it."""
    if a == b:
        return [a] * (nv + 1), 1
    for t in range(min(t_min, nv), nv + 1):
        for limit in (2, 3)[:max_limit - 1]:
            if a > limit ** t * b:
                continue
            c = [a] + [0] * (t - 1) + [b]
            for j in range(t - 1, 0, -1):
                x = a * (b / a) ** (j / t)
                x = c[j + 1] + 2 * int(round((x - c[j + 1]) / 2))
                c[j] = max(c[j + 1], min(a, x))
            if t == 2 and a <= max_limit ** 2 * b:
                # (two rows: the middle count that keeps each row's cells most alike - a row all 3:1 or all plain
                # looks straight, a row mixing them waves)
                geo = a * (b / a) ** 0.5
                opts = [x for x in range(b + 1, a) if (x - b) % 2 == 0 and _row_ok(a, x, max_limit)
                        and _row_ok(x, b, max_limit)]
                if opts:
                    x = min(opts, key=lambda x: (_row_mix(a, x) + _row_mix(x, b), abs(x - geo)))
                    two = _row_ok(a, x, 2) and _row_ok(x, b, 2)
                    return [a, x, b] + [b] * (nv - 2), 2 if two else 3
            if all(c[j] != c[j + 1] and _row_ok(c[j], c[j + 1], limit) for j in range(t)):
                return c + [b] * (nv - t), limit
    return None


def _row_mix(f: int, g: int) -> int:
    """How mixed a transition row's cells are (template cells vs plain quads side by side): 0 for a row of one kind."""
    d = f - g
    p, n21 = divmod(d, 2)
    n3 = max(0, 2 * p + n21 - g)
    used = n3 + 2 * (p - n3) + n21
    return min(p + n21, g - used)


def _row_cells(F: np.ndarray, G: np.ndarray, limit: int) -> list[tuple[str, int, int]] | None:
    """One transition row's cells, fine side fractions F (f + 1) under coarse side fractions G (g + 1): each cell
    (kind, first fine node, first coarse node), kinds "11" (one quad), "42" (4 -> 2: six quads), "31" (3 -> 1: four
    quads), "21" (2 -> 1: two quads and the one triangle an odd difference forces). The cells line up with the two
    sides' nodes as closely as they can (least squares on the fractions, by dynamic programming)."""
    f, g = len(F) - 1, len(G) - 1
    d = f - g
    if d < 0:
        return None
    n21 = d % 2
    pen = {"11": 0.0, "42": 0.2 / f ** 2, "31": 0.5 / f ** 2, "21": 0.0}
    moves = [("11", 1, 1, 0), ("42", 2, 4, 0), ("21", 1, 2, 1)] + ([("31", 1, 3, 0)] if limit >= 3 else [])
    cost = np.full((g + 1, f + 1, 2), math.inf)
    cost[0, 0, 0] = 0.0
    back: dict[tuple[int, int, int], tuple[int, int, int, str]] = {}
    for k in range(g + 1):
        for i in range(f + 1):
            for t in (0, 1):
                c0 = cost[k, i, t]
                if c0 == math.inf:
                    continue
                for name, dk, di, dt in moves:
                    k2, i2, t2 = k + dk, i + di, t + dt
                    if k2 > g or i2 > f or t2 > n21:
                        continue
                    c = c0 + (F[i2] - G[k2]) ** 2 + pen[name]
                    if name == "42":
                        c += (F[i + 2] - G[k + 1]) ** 2
                    if c < cost[k2, i2, t2]:
                        cost[k2, i2, t2] = c
                        back[(k2, i2, t2)] = (k, i, t, name)
    if cost[g, f, n21] == math.inf:
        return None
    cells, s = [], (g, f, n21)
    while s != (0, 0, 0):
        k, i, t, name = back[s]
        cells.append((name, i, k))
        s = (k, i, t)
    return cells[::-1]


def _lay_rows(sides: list[list], at, pts: list, t_min: int = 1, max_limit: int = 3, mid: float = 0.5,
              spread: float = 0.0) -> tuple[list, list, dict] | str:
    """Rows in a flat four-sided area. sides: four chains of node keys in loop order (side k ends where k + 1
    starts); at(key) -> (u, v). One pair of opposite sides may differ: the rows next to the finer side take the
    change with all-quad 2:1 / 3:1 templates (one triangle only when the edge count is odd). New points are appended
    to pts (u, v) and keyed ("ring", i). Returns (quads, trias, info) in keys, or why not. t_min / max_limit: at
    least this many transition rows, at most this ratio a row; mid: where a template cell's middle nodes sit between
    its two lines (0 the finer, 1 the coarser); spread: how far (in fine elements) the outer middle nodes move out
    towards the cell's ends (a 3:1 cell's top quad, 3 against 1, sits at Nastran's taper limit of 0.5 unless its
    bottom is widened)."""
    m = [len(s) - 1 for s in sides]
    if m[1] != m[3]:
        if m[0] != m[2]:
            return f"both pairs of opposite sides differ ({m[0]}/{m[2]}, {m[1]}/{m[3]})"
        sides, m = sides[1:] + sides[:1], m[1:] + m[:1]
    if m[0] < m[2]:
        sides, m = sides[2:] + sides[:2], m[2:] + m[:2]
    a, b, nv = m[0], m[2], m[1]
    got = _row_counts(a, b, nv, t_min, max_limit)
    if got is None:
        return f"{nv} row(s) across cannot take {a} elements down to {b} (at most {max_limit}:1 a row)"
    counts, limit = got
    Bk, Rk, Tk, Lk = sides[0], sides[1], sides[2][::-1], sides[3][::-1]
    B, R, T, L = (np.asarray([at(k) for k in ks], dtype=float) for ks in (Bk, Rk, Tk, Lk))
    sb, sr, st, sl = _arc(B), _arc(R), _arc(T), _arc(L)

    def phi(s, r):
        return ((1 - r) * _along(B, sb, s) + r * _along(T, st, s) + (1 - s) * _along(L, sl, r) + s * _along(R, sr, r)
                - ((1 - s) * (1 - r) * B[0] + s * (1 - r) * B[-1] + s * r * T[-1] + (1 - s) * r * T[0]))

    def r_at(j2, s):          # j2: twice the line number (odd: halfway between two lines)
        j = j2 // 2
        r = (1 - s) * sl[j] + s * sr[j]
        return r if j2 % 2 == 0 else (1 - mid) * r + mid * ((1 - s) * sl[j + 1] + s * sr[j + 1])

    def new(s, j2):
        pts.append(phi(s, r_at(j2, s)))
        return ("ring", len(pts) - 1)

    # (the row lines' node fractions: transition lines follow the cells, plain rows blend to the far side's spacing)
    S: list = [None] * (nv + 1)
    S[0], S[nv] = sb, st
    cells: list = [None] * nv
    t = sum(1 for j in range(nv) if counts[j] != counts[j + 1])
    for j in range(t):
        f, g = counts[j], counts[j + 1]
        G = st if g == b else np.asarray([np.interp(k * f / g, np.arange(f + 1), S[j]) for k in range(g + 1)])
        cl = _row_cells(S[j], G, limit)
        if cl is None:
            return f"no template row takes {f} elements down to {g}"
        cells[j] = cl
        at_fine = {k: i for _n, i, k in cl}
        at_fine.update({k + 1: i + 2 for n_, i, k in cl if n_ == "42"})
        at_fine[g] = f
        if j + 1 < nv:
            S[j + 1] = np.asarray([S[j][at_fine[k]] for k in range(g + 1)])
    for j in range(t + 1, nv):
        w = (j - t) / (nv - t)
        S[j] = (1 - w) * S[t] + w * st
    K: list = [None] * (nv + 1)
    K[0], K[nv] = list(Bk), list(Tk)
    for j in range(1, nv):
        K[j] = [Lk[j]] + [new(float(s), 2 * j) for s in S[j][1:-1]] + [Rk[j]]
    quads, trias = [], []
    kinds = {"11": 0, "42": 0, "31": 0, "21": 0}
    for j in range(nv):
        lo, hi = K[j], K[j + 1]
        if cells[j] is None:
            quads += [[lo[k], lo[k + 1], hi[k + 1], hi[k]] for k in range(len(lo) - 1)]
            continue
        for name, i, k in cells[j]:
            kinds[name] += 1
            if name == "11":
                quads.append([lo[i], lo[i + 1], hi[k + 1], hi[k]])
                continue
            nm = {"42": 3, "31": 2, "21": 1}[name]
            off = [0.0] if nm == 1 else [-spread] + [0.0] * (nm - 2) + [spread]
            ax = np.arange(len(S[j]))
            mids = [new(float(np.interp(i + 1 + x + off[x], ax, S[j])), 2 * j + 1) for x in range(nm)]
            if name == "31":
                m1, m2 = mids
                quads += [[lo[i], lo[i + 1], m1, hi[k]], [lo[i + 1], lo[i + 2], m2, m1],
                          [lo[i + 2], lo[i + 3], hi[k + 1], m2], [hi[k], m1, m2, hi[k + 1]]]
            elif name == "42":
                m1, m2, m3 = mids
                quads += [[lo[i], lo[i + 1], m1, hi[k]], [lo[i + 1], lo[i + 2], m2, m1],
                          [lo[i + 2], lo[i + 3], m3, m2], [lo[i + 3], lo[i + 4], hi[k + 2], m3],
                          [hi[k], m1, m2, hi[k + 1]], [hi[k + 1], m2, m3, hi[k + 2]]]
            else:
                (m1,) = mids
                quads += [[lo[i], lo[i + 1], m1, hi[k]], [lo[i + 1], lo[i + 2], hi[k + 1], m1]]
                trias.append([hi[k], m1, hi[k + 1]])
    info = {"along": b, "across": nv, "fine": a, "transition_rows": t, "cells": kinds, "ratio": limit}
    return quads, trias, info


#: template-row layouts tried in turn (at least this many transition rows, at most this ratio a row, the middle
#: nodes' place between the lines) until the flat cells hold Nastran's limits; the first is the plainest
ROW_LAYOUTS = tuple((t, lim, mid, sp) for t, lim in ((1, 3), (1, 2), (2, 3), (2, 2), (3, 2))
                    for sp in (0.0, 0.25, 0.4) for mid in (0.5, 0.62, 0.38))


def _flat_past(pts_of, quads, trias) -> int:
    """How many of the flat cells (keys -> (u, v) by pts_of) are past Nastran's limits (or turned over)."""
    from meshpipeline.engines import shell_quality as SQ
    keys = sorted({k for c in quads + trias for k in c}, key=repr)
    ix = {k: i for i, k in enumerate(keys)}
    X = np.zeros((len(keys), 3))
    for k, i in ix.items():
        X[i, :2] = pts_of(k)
    n = 0
    if quads:
        Q = np.asarray([[ix[k] for k in c] for c in quads], dtype=np.int64)
        n += int(SQ._quad_past(SQ.quad_measures(X, Q)).sum())
    if trias:
        T = np.asarray([[ix[k] for k in c] for c in trias], dtype=np.int64)
        n += int(SQ._tria_past(SQ.tria_measures(X, T)).sum())
    return n


def _lay_best(sides, at, pts: list, split: bool = True, t_first: int = 1, quick: bool = False) -> tuple | str:
    """_lay_rows over ROW_LAYOUTS: the first layout whose cells (flat, at(key) -> (u, v)) hold Nastran's limits,
    else the one with the fewest past them. Its new points are appended to pts; returns its result or why none.
    When BOTH pairs of opposite sides differ, the area is cut in two across (_lay_split). t_first: layouts that
    spread the change over at least this many rows are tried first (a count change spread over 2-3 rows)."""
    m = [len(x) - 1 for x in sides]
    if split and m[0] != m[2] and m[1] != m[3]:
        return _lay_split(sides, at, pts)
    n0 = len(pts)
    best = None
    why = ""
    order = sorted(ROW_LAYOUTS, key=lambda L: L[0] < t_first) if t_first > 1 else ROW_LAYOUTS
    if quick:
        order = order[::QUICK_STEP]          # (a cut-across block: every few layouts only - the cut is tried many ways)
    for t_min, lim, mid, sp in order:
        del pts[n0:]
        got = _lay_rows(sides, at, pts, t_min, lim, mid, sp)
        if isinstance(got, str):
            why = why or got
            continue
        if not got[2]["transition_rows"]:
            return got
        n = _flat_past(at, got[0], got[1])
        if n == 0:
            return got
        if best is None or n < best[0]:
            best = (n, list(pts[n0:]), got)
    del pts[n0:]
    if best is None:
        return why
    pts.extend(best[1])
    return best[2]


#: rows cut across: the cut places tried each way round (nearest the middle first)
SPLIT_CUTS = 4
#: rows cut across: each block tries every QUICK_STEP-th of the ROW_LAYOUTS
QUICK_STEP = 3


def _lay_split(sides, at, pts: list) -> tuple | str:
    """Both pairs of opposite sides differ (say 48 / 4 and 18 / 92): a straight cut across from one side of a pair to
    the other, k elements in from a side of the other pair, splits the area into two blocks that each differ in one
    pair only - block A takes the change between that pair (the cut gets the far side's count), block B takes the
    rest. Both ways round and the SPLIT_CUTS cuts nearest the middle tried; the one with fewest cells past Nastran's limits, then fewest
    triangles, kept. The cut's nodes are new (appended to pts)."""
    n0 = len(pts)
    best = None
    why = "both pairs of opposite sides differ and no cut across splits them"
    for r in range(4):
        S = sides[r:] + sides[:r]
        m = [len(x) - 1 for x in S]
        lo = min(m[1], m[3])
        for k in sorted(range(1, lo), key=lambda k: abs(k - lo / 2))[:SPLIT_CUTS]:
            del pts[n0:]
            P, Q = S[1][k], S[3][m[3] - k]
            pu, qu = np.asarray(at(P), dtype=float), np.asarray(at(Q), dtype=float)
            base = len(pts)
            pts += [pu + (qu - pu) * i / m[2] for i in range(1, m[2])]
            cut = [P] + [("ring", base + i) for i in range(m[2] - 1)] + [Q]
            A = [S[0], S[1][:k + 1], cut, S[3][m[3] - k:]]
            B = [S[1][k:], S[2], S[3][:m[3] - k + 1], cut[::-1]]
            ga = _lay_best(A, at, pts, split=False, quick=True)
            if isinstance(ga, str):
                why = "the cut's first block: " + ga
                continue
            gb = _lay_best(B, at, pts, split=False, quick=True)
            if isinstance(gb, str):
                why = "the cut's second block: " + gb
                continue
            quads, trias = ga[0] + gb[0], ga[1] + gb[1]
            score = (_flat_past(at, quads, trias), len(trias), abs(k - lo / 2))
            if best is None or score < best[0]:
                info = {"along": ga[2]["along"], "across": ga[2]["across"] + gb[2]["across"],
                        "fine": ga[2]["fine"], "transition_rows": ga[2]["transition_rows"] + gb[2]["transition_rows"],
                        "cells": {c: ga[2]["cells"][c] + gb[2]["cells"][c] for c in ga[2]["cells"]},
                        "ratio": max(ga[2]["ratio"], gb[2]["ratio"]),
                        "split": (_rows_note(ga[2]), _rows_note(gb[2]), m)}
                best = (score, list(pts[n0:]), (quads, trias, info))
            if best[0][:2] == (0, 0):
                break
        if best is not None and best[0][:2] == (0, 0):
            break
    del pts[n0:]
    if best is None:
        return why
    pts.extend(best[1])
    return best[2]


def _lay_tri(sides, at, pts: list) -> tuple | str:
    """A three-sided area as three four-sided blocks meeting at a middle point (the Y layout of an all-quad
    triangle). Side k (corner k -> k+1, n_k elements) is cut c_k elements from its start; the block at corner k+1
    has side k's tail, side k+1's head and the two legs from the middle, so plain rows need c_k + c_(k+2) = n_k: with
    S = (n_0 + n_1 + n_2) / 2, c = (S - n_2, S - n_0, S - n_1), and leg k (middle -> cut k) carries c_(k+1). An odd
    total leaves one block a count apart (its one forced triangle). sides: three chains in loop order. Returns
    (quads, trias, info) or why not."""
    n = [len(x) - 1 for x in sides]
    best = None
    bumps = ((0, 0, 0),) if sum(n) % 2 == 0 else ((1, 0, 0), (0, 1, 0), (0, 0, 1), (-1, 0, 0), (0, -1, 0), (0, 0, -1))
    for bump in bumps:
        m = [n[k] + bump[k] for k in range(3)]
        S = sum(m) // 2
        cut = [S - m[2], S - m[0], S - m[1]]
        if any(not 0 < cut[k] < n[k] for k in range(3)):
            continue
        n0 = len(pts)
        Q = [np.asarray(at(sides[k][cut[k]]), dtype=float) for k in range(3)]
        C = np.mean(Q, axis=0)
        mid = ("ring", len(pts))
        pts.append(C)
        legs = []
        for k in range(3):
            c_ = cut[(k + 1) % 3]
            base = len(pts)
            pts.extend(C + (Q[k] - C) * i / c_ for i in range(1, c_))
            legs.append([mid] + [("ring", base + i) for i in range(c_ - 1)] + [sides[k][cut[k]]])
        quads, trias, ok = [], [], True
        for k in range(3):
            k1 = (k + 1) % 3
            got = _lay_best([sides[k][cut[k]:], sides[k1][:cut[k1] + 1], legs[k1][::-1], legs[k]], at, pts,
                            split=False)
            if isinstance(got, str):
                ok = False
                break
            quads += got[0]
            trias += got[1]
        if ok:
            score = (_flat_past(at, quads, trias), len(trias))
            if best is None or score < best[0]:
                best = (score, list(pts[n0:]), (quads, trias, {
                    "along": n[0], "across": 0, "fine": 0, "transition_rows": 0, "ratio": 1, "tri": n,
                    "cells": {"11": 0, "42": 0, "31": 0, "21": len(trias)}}))
        del pts[n0:]
        if best is not None and best[0] == (0, 0):
            break
    if best is None:
        return f"no Y layout fits a three-sided area with {n[0]}/{n[1]}/{n[2]} elements on its sides"
    pts.extend(best[1])
    return best[2]


def _rows_note(info: dict) -> str:
    if info.get("tri"):
        n = info["tri"]
        return (f"a three-sided area ({n[0]}/{n[1]}/{n[2]} elements) laid as three blocks of rows meeting at a middle "
                f"point" + (f" with {info['cells']['21']} forced triangle(s)" if info["cells"]["21"] else ", all quads"))
    if info.get("split"):
        a, b, m = info["split"]
        return (f"both pairs of sides differed ({m[0]}/{m[2]}, {m[1]}/{m[3]}): cut across into two blocks - {a}; "
                f"then {b}")
    if not info["transition_rows"]:
        return f"{info['along']} x {info['across']} rows of quads"
    c = info["cells"]
    parts = [f"{c[k]} {lab}" for k, lab in (("42", "2:1"), ("31", "3:1")) if c[k]]
    if c["21"]:
        parts.append("one 2:1 cell with the triangle the odd edge count forces")
    return (f"rows {info['along']} along, {info['across']} across; {info['transition_rows']} row(s) next to the "
            f"{info['fine']}-element side take the change with {', '.join(parts) or 'no'} template cell(s)")


def _rows_transition(mesh, cad, reg: frozenset[int], sides: list[list[int]], frozen: set[int]) -> ToolResult:
    """Rows when one pair of opposite sides differ (or the plain rows fold in space): laid out on the flattened area,
    all-quad 2:1 / 3:1 template rows next to the finer side; gmsh's fill of the transition rows when no template
    row fits."""
    uv, tris = _flatten(mesh, reg)
    pts: list = []
    got = _lay_best(sides, lambda k: pts[k[1]] if isinstance(k, tuple) else uv[k], pts)
    if isinstance(got, str):
        res = _rows_transition_gmsh(mesh, cad, reg, sides, frozen)
        res.note += f" (no template rows: {got})"
        return res
    quads, trias, info = got
    P = _lift(mesh, uv, tris, np.asarray(pts).reshape(-1, 2)) if pts else np.zeros((0, 3))
    if cad is not None and len(P):
        P = cad.project(P)
    n0 = len(mesh.xyz)

    def idx(key):
        return n0 + key[1] if isinstance(key, tuple) else int(key)

    fin, why = _finish(mesh, cad, reg, P, [[idx(k) for k in q] for q in quads], [[idx(k) for k in t] for t in trias])
    if fin is None:
        res = _rows_transition_gmsh(mesh, cad, reg, sides, frozen)
        res.note += f" (template rows: {why})"
        return res
    out, new_ids, remap, P = fin
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P), note=f"{len(reg)} elements replaced by {_rows_note(info)}")


def _rows_tri(mesh, cad, reg: frozenset[int], sides: list[list[int]], frozen: set[int]) -> ToolResult:
    """Rows in a three-sided area: the Y layout (_lay_tri) laid flat, its edge kept."""
    uv, tris = _flatten(mesh, reg)
    pts: list = []
    got = _lay_tri(sides, lambda k: pts[k[1]] if isinstance(k, tuple) else uv[k], pts)
    if isinstance(got, str):
        return ToolResult(False, mesh, note=got + "; nothing changed")
    quads, trias, info = got
    P = _lift(mesh, uv, tris, np.asarray(pts).reshape(-1, 2)) if pts else np.zeros((0, 3))
    if cad is not None and len(P):
        P = cad.project(P)
    n0 = len(mesh.xyz)

    def idx(key):
        return n0 + key[1] if isinstance(key, tuple) else int(key)

    fin, why = _finish(mesh, cad, reg, P, [[idx(k) for k in q] for q in quads], [[idx(k) for k in t] for t in trias])
    if fin is None:
        return ToolResult(False, mesh, note=f"three-sided rows: {why}; nothing changed")
    out, new_ids, remap, P = fin
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P), note=f"{len(reg)} elements replaced by {_rows_note(info)}")


def _row_cost(m: list[int]) -> float:
    """How far a four-sided area's counts are from plain rows (a triangle forced weighs most); inf when rows cannot
    be laid at all."""
    if m[0] != m[2] and m[1] != m[3]:
        return math.inf
    a, b = (m[0], m[2]) if m[0] != m[2] else (m[1], m[3])
    across = m[1] if m[0] != m[2] else m[0]
    if _row_counts(max(a, b), min(a, b), across) is None:
        return math.inf
    return 100.0 * (sum(m) % 2) + 10.0 * abs(a - b)


def _beyond(conn, ee, ne, reg: frozenset[int], side: list[int]):
    """The one element row on the far side of a region side: (elements, its four sides [near = side, end, far, end])
    in loop order; ([], None) when the side is the mesh's free edge; None when there is no clean single row there."""
    lay: set[int] = set()
    free = 0
    for a, b in zip(side[:-1], side[1:], strict=True):
        out = [f for f in ee[(min(a, b), max(a, b))] if f not in reg]
        free += not out
        lay |= set(out)
    if free == len(side) - 1:
        return [], None
    if free:
        return None
    lay |= {f for v in side[1:-1] for f in ne[v] if f not in reg}
    lp = _cycle(conn, lay)
    if lp is None:
        return None
    L = len(lp)
    for seq in (lp, lp[::-1]):
        i0 = seq.index(side[0])
        if all(seq[(i0 + j) % L] == side[j] for j in range(len(side))):
            rest = [seq[(i0 + len(side) - 1 + j) % L] for j in range(L - len(side) + 2)]   # c_end ... c_start
            if len(rest) < 4:
                return None
            far = rest[1:-1]
            return sorted(lay), [list(side), rest[:2], far, rest[-2:]]
    return None


#: may_resplit_side: the most element rows beyond the resplit side that may be relaid (relay_rows)
RELAY_ROWS_MAX = 3


def _beyond_rows(conn, ee, ne, reg: frozenset[int], side: list[int], rows: int):
    """_beyond taken `rows` rows deep (fewer where the mesh edge or an unclean row comes first): (elements, its four
    sides [near = side, end, far, end] in loop order, rows taken); ([], None, 0) at the mesh's free edge; None when
    not even one clean row lies there."""
    nb = _beyond(conn, ee, ne, reg, side)
    if nb is None or not nb[0]:
        return None if nb is None else ([], None, 0)
    lay, nsides = nb
    got = set(lay)
    far = nsides[2]
    taken = 1
    for _ in range(1, max(1, int(rows))):
        nx = _beyond(conn, ee, ne, frozenset(reg | got), far)
        if nx is None or not nx[0]:
            break
        blk = got | set(nx[0])
        lp = _cycle(conn, blk)
        if lp is None:
            break
        f2 = nx[1][2]
        sd = None
        for c3, c4 in ((f2[0], f2[-1]), (f2[-1], f2[0])):
            sd = _sides_of(lp, [side[0], side[-1], c3, c4])
            if sd is not None and sd[0] in (list(side), list(side)[::-1]) and len(sd[2]) == len(f2):
                break
            sd = None
        if sd is None:
            break
        if sd[0] != list(side):
            sd = [x[::-1] for x in sd[::-1]]
            k0 = [x[0] for x in sd].index(side[0])
            sd = sd[k0:] + sd[:k0]
        got, nsides, far, taken = blk, sd, nx[1][2], taken + 1
    return sorted(got), nsides, taken


def _rows_resplit(mesh, cad, reg: frozenset[int], sides: list[list[int]], which, relay: int = 1
                  ) -> ToolResult | str:
    """may_resplit_side: one side's node count changed so the rows come out plain (or one triangle fewer); the
    element rows beyond that side (`relay` of them, 1-3) are laid again so the mesh stays conforming - the count
    change taken there by template rows, spread over those rows. The area and the rows beyond are each laid flat on
    their own (a fold across a bend between them is avoided); the resplit side's new nodes are placed in 3D along the
    old side, on the surface. Returns the result, or why no side was resplit."""
    conn = _conn(mesh)
    X = mesh.xyz
    ee, ne = _edge_elems(conn), _node_elems(conn)
    m = [len(s) - 1 for s in sides]
    relay = max(1, min(RELAY_ROWS_MAX, int(relay or 1)))
    if isinstance(which, str) or which is True:
        cand = [0, 1, 2, 3]
        if isinstance(which, str) and which == "long":
            ln = [float(np.sum(np.linalg.norm(np.diff(X[s], axis=0), axis=1))) for s in sides]
            cand = [0, 2] if ln[0] + ln[2] >= ln[1] + ln[3] else [1, 3]
    elif isinstance(which, (int, np.integer)) and not isinstance(which, bool):
        if not 0 <= int(which) <= 3:
            return "may_resplit_side must be a side 0-3, a point, \"any\" or \"long\""
        cand = [int(which)]
    else:
        p = np.asarray(which, dtype=float).ravel()
        if p.shape != (3,):
            return "may_resplit_side must be a side 0-3, a point, \"any\" or \"long\""
        cand = [int(np.argmin([np.linalg.norm(X[s] - p, axis=1).min() for s in sides]))]
    base = _row_cost(m)
    opts = []
    for k in cand:
        nb = _beyond_rows(conn, ee, ne, reg, sides[k], relay)
        if nb is None:
            continue
        lay, nsides, taken = nb
        m_far = len(nsides[2]) - 1 if nsides else None
        hi = 3 * max(m[(k + 2) % 4], m[k], m_far or 0) + 2
        for n in range(1, hi + 1):
            if n == m[k]:
                continue
            m2 = list(m)
            m2[k] = n
            c = _row_cost(m2)
            if nsides:
                f_, g_ = max(n, m_far), min(n, m_far)
                if _row_counts(f_, g_, taken) is None:
                    continue
                c += 100.0 * ((n + m_far) % 2) + 3.0 * abs(n - m_far) / taken
            if c < base:
                opts.append((c, k, n, lay, nsides, taken))
    if not opts:
        return "no side change makes the rows plainer"
    opts.sort(key=lambda o: o[0])
    why = ""
    for _c, k, n, lay, nsides, taken in opts[:4]:
        got = _resplit_lay(mesh, cad, reg, sides, k, n, lay, nsides, taken)
        if isinstance(got, ToolResult):
            return got
        why = why or got
    return why


def _resplit_lay(mesh, cad, reg, sides, k, n, lay, nsides, taken) -> ToolResult | str:
    """One resplit tried: side k to n elements, the rows beyond (lay, nsides) relaid."""
    X = mesh.xyz
    S = sides[k]
    uv, tris = _flatten(mesh, reg)
    o = sides[(k + 2) % 4]
    if n == len(o) - 1:
        fr = 1.0 - _arc(np.asarray([uv[v] for v in o]))[::-1]   # (the opposite side's spacing: columns run straight)
    else:
        fr = np.linspace(0.0, 1.0, n + 1)
    S3 = X[S]
    Sp = np.asarray([_along(S3, _arc(S3), float(s)) for s in fr[1:-1]]).reshape(-1, 3)
    if cad is not None and len(Sp):
        Sp = cad.project(Sp)
    new_side = [S[0]] + [("S", i) for i in range(len(Sp))] + [S[-1]]
    maps = [(uv, tris, _unlift(mesh, uv, tris, Sp) if len(Sp) else np.zeros((0, 2)))]
    if nsides:
        uv2, tris2 = _flatten(mesh, frozenset(lay))
        maps.append((uv2, tris2, _unlift(mesh, uv2, tris2, Sp) if len(Sp) else np.zeros((0, 2))))
    blocks = [[new_side if j == k else sides[j] for j in range(4)]]
    if nsides:
        blocks.append([new_side] + nsides[1:])
    quads, trias, P_all, infos = [], [], [], []
    n0, nS = len(X), len(Sp)
    off = nS
    for bi, (sd, (uvb, trb, Suv)) in enumerate(zip(blocks, maps, strict=True)):
        pts: list = []

        def at(key, uvb=uvb, Suv=Suv, pts=pts):
            if isinstance(key, tuple):
                return Suv[key[1]] if key[0] == "S" else pts[key[1]]
            return uvb[key]

        got = _lay_best(sd, at, pts, t_first=taken if bi else 1)
        if isinstance(got, str):
            return ("the rows beyond: " if bi else "") + got
        P = _lift(mesh, uvb, trb, np.asarray(pts).reshape(-1, 2)) if pts else np.zeros((0, 3))
        if cad is not None and len(P):
            P = cad.project(P)

        def idx(key, base=off):
            if isinstance(key, tuple):
                return n0 + key[1] if key[0] == "S" else n0 + base + key[1]
            return int(key)
        quads += [[idx(x) for x in q] for q in got[0]]
        trias += [[idx(x) for x in t] for t in got[1]]
        P_all.append(P)
        off += len(P)
        infos.append(got[2])
    P = np.vstack([Sp.reshape(-1, 3)] + P_all)
    big = frozenset(reg | set(lay))
    fin, why = _finish(mesh, cad, big, P, quads, trias, n_fixed=nS)
    if fin is None:
        return why
    out, new_ids, remap, P = fin
    frozen = {v for j, s in enumerate(sides) if j != k for v in s} | {v for s in (nsides or [])[1:] for v in s}
    extra = ""
    if nsides:
        rows = "the row beyond it" if taken == 1 else f"the {taken} rows beyond it"
        tr = infos[1]["transition_rows"]
        extra = (f"; {rows} ({len(lay)} elements) relaid, {len(nsides[2]) - 1} -> {n} elements"
                 + ((" with a template" if taken == 1 else f" with templates spread over {tr} row(s)") if tr else ""))
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"{len(reg)} elements replaced by {_rows_note(infos[0])}; side {k} resplit {len(sides[k]) - 1} -> "
                           f"{n} elements" + (extra or " (it is the mesh's free edge)"))


# ------------------------------------------------------------------------------------------------ strips
#: strip_rows: the most elements a strip's face flood takes
STRIP_MAX = 1500
#: strip_rows: a closed band whose widest part is more than this many times its narrowest gets no rows round it
BAND_WIDTH_SPREAD = 2.5


def _face_flood(mesh: ShellMesh, cad, seeds: list[int], limit: int = STRIP_MAX) -> frozenset[int]:
    """The connected elements of the seeds' mid-surface face (the face most seeds lie on), walked edge to edge."""
    conn = _conn(mesh)
    X = mesh.xyz
    ee = _edge_elems(conn)
    if cad is None or not hasattr(cad, "faces_at"):
        return frozenset(seeds)
    F = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in seeds]))).ravel()
    vals, cnt = np.unique(F, return_counts=True)
    f0 = int(vals[int(np.argmax(cnt))])
    face = {e: int(f) for e, f in zip(seeds, F.tolist(), strict=True)}
    got: set[int] = set()
    todo = [e for e in seeds if face[e] == f0]
    while todo and len(got) < limit:
        batch = sorted({e for e in todo if e not in got and e not in face})
        if batch:
            Fb = cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in batch]))
            face.update(zip(batch, (int(f) for f in np.asarray(Fb).ravel()), strict=True))
        nxt = []
        for e in todo:
            if e in got or face[e] != f0:
                continue
            got.add(e)
            c = conn[e]
            for k in range(len(c)):
                a, b = c[k], c[(k + 1) % len(c)]
                nxt += [x for x in ee[(min(a, b), max(a, b))] if x not in got]
        todo = nxt
    return frozenset(got)


def _strip_corners(mesh: ShellMesh, reg: frozenset[int], lp: Loop) -> list[int]:
    """Four corners of a strip's one loop, two at each end: the ends are round the two edge nodes farthest apart on
    the flattened strip; at each, the strongest turn on either side within about a strip width (positions in
    lp.nodes, in loop order)."""
    conn = _conn(mesh)
    X = mesh.xyz
    nodes = lp.nodes
    L = len(nodes)
    uv, _t = _flatten(mesh, reg)
    U = np.asarray([uv[v] for v in nodes])
    i0 = int(np.argmax(np.linalg.norm(U - U.mean(axis=0), axis=1)))
    i0 = int(np.argmax(np.linalg.norm(U - U[i0], axis=1)))
    j0 = int(np.argmax(np.linalg.norm(U - U[i0], axis=1)))
    area = sum(0.5 * float(np.linalg.norm(np.cross(X[c][1] - X[c][0], X[c][-1] - X[c][0])))
               * (2.0 if len(c) == 4 else 1.0) for c in (conn[e] for e in reg))
    per = sum(float(np.linalg.norm(X[nodes[(k + 1) % L]] - X[nodes[k]])) for k in range(L))
    width = 2.0 * area / max(per, 1e-9)
    t = _turns(mesh, conn, _node_elems(conn), reg, nodes)
    out = []
    for c in (i0, j0):
        side = []
        for step in (-1, 1):
            cand, k = [], c
            for _ in range(L // 2):
                cand.append(k)
                k = (k + step) % L
                if np.linalg.norm(U[k] - U[c]) > 1.5 * width:
                    break
            side.append(cand)
        # (one corner on each side of the far point, the strongest pair of turns; a pointed end gives one of them)
        pairs = [(a, b) for a in side[0] for b in side[1] if a != b]
        if not pairs:
            return []
        out += list(max(pairs, key=lambda ab: t[ab[0]] + t[ab[1]]))
    if len(set(out)) != 4:
        return _four_corners(mesh, reg, lp) if len(lp.corners) >= 4 else []
    return sorted(out)


def _strip_rows(mesh, cad, args) -> ToolResult:
    conn = _conn(mesh)
    X = mesh.xyz
    q = len(mesh.quads)
    p = args.get("point_xyz")
    if p is not None:
        C = np.asarray([X[c].mean(axis=0) for c in conn])
        seeds = [int(np.argmin(np.linalg.norm(C - np.asarray(p, dtype=float), axis=1)))]
    else:
        reg0 = sorted(_ids(args.get("region") or []))
        if not reg0:
            return ToolResult(False, mesh, note="give the strip: a region on it or a point_xyz on it")
        tri = [e for e in reg0 if e >= q]
        seeds = tri or reg0
    strip = _face_flood(mesh, cad, seeds)
    if args.get("region") is not None and (cad is None or not hasattr(cad, "faces_at")):
        strip = _ids(args["region"])
    if len(strip) >= STRIP_MAX:
        return ToolResult(False, mesh, note=f"the face there has over {STRIP_MAX} elements; that is no strip",
                          regions=[Region(strip)])
    loops = _region_boundary(mesh, strip)
    rows = args.get("rows")
    if len(loops) == 2:
        return _band_rows(mesh, cad, strip, loops, rows)
    if len(loops) != 1:
        return ToolResult(False, mesh, regions=[Region(strip)],
                          note=f"the strip's face has {len(loops)} edge loops (holes in it); strip rows need one "
                               "four-sided loop or a closed band")
    lp = loops[0]
    nodes = lp.nodes
    L = len(nodes)
    ci = _strip_corners(mesh, strip, lp)
    if len(ci) < 4:
        return ToolResult(False, mesh, regions=[Region(strip)], note="the strip's edge has no four corners")
    sides = [[nodes[(ci[k] + j) % L] for j in range((ci[(k + 1) % 4] - ci[k]) % L + 1)] for k in range(4)]
    ln = [float(np.sum(np.linalg.norm(np.diff(X[s], axis=0), axis=1))) for s in sides]
    if ln[1] + ln[3] > ln[0] + ln[2]:
        sides = sides[1:] + sides[:1]
    m = [len(s) - 1 for s in sides]
    pre = ""
    if rows is not None and int(rows) not in (m[1], m[3]):
        pre = (f"the rows across follow the strip's frozen ends ({m[1]}/{m[3]} elements), not the {int(rows)} "
               "asked; ")
    which = args.get("may_resplit_side", "long")
    if which is not None and which is not False:
        if which == "long" and m[0] == m[2] and m[1] != m[3]:
            which = "any"
        got = _rows_resplit(mesh, cad, strip, sides, which, args.get("relay_rows", 1))
        if isinstance(got, ToolResult):
            got.note = pre + f"strip of {len(strip)} elements: " + got.note
            got.regions = [Region(strip)]
            return got
        pre += f"no side resplit ({got}); "
    res = _rows_plain(mesh, cad, strip, sides, set(nodes))
    res.note = pre + f"strip of {len(strip)} elements: " + res.note
    res.regions = [Region(strip)]
    return res


def _closes_round(mesh: ShellMesh, reg: frozenset[int], loops: list[Loop]) -> bool:
    """A region of two loops is a closed strip (a band round a tube, boss or hole) when it is about as wide all
    round (its widest part at most BAND_WIDTH_SPREAD times its narrowest) and narrow next to the loop it closes
    round (no wider than that loop's radius: a plate with a small hole is no band)."""
    X = mesh.xyz
    a, b = sorted((list(lp.nodes) for lp in loops), key=len, reverse=True)
    wd = np.asarray([np.linalg.norm(X[b] - X[v], axis=1).min() for v in a])
    short = min(sum(float(np.linalg.norm(X[c[(k + 1) % len(c)]] - X[c[k]])) for k in range(len(c))) for c in (a, b))
    return bool(len(wd) and float(np.percentile(wd, 95)) <= BAND_WIDTH_SPREAD * max(float(np.percentile(wd, 5)), 1e-9)
                and float(np.mean(wd)) <= short / (2 * math.pi))


def _band_rows(mesh, cad, band: frozenset[int], loops: list[Loop], rows) -> ToolResult:
    """Rows round a closed band (a face between two closed loops): the loops kept, rows laid from a seam."""
    X = mesh.xyz
    uv, tris = _flatten(mesh, band)
    lo = []
    for lp in loops:
        U = np.asarray([uv[v] for v in lp.nodes])
        area = 0.5 * float(np.sum(U[:, 0] * np.roll(U[:, 1], -1) - np.roll(U[:, 0], -1) * U[:, 1]))
        lo.append(list(lp.nodes) if area > 0 else list(lp.nodes)[::-1])
    fine, coarse = sorted(lo, key=len, reverse=True)
    h = float(np.mean([np.linalg.norm(X[lp[(k + 1) % len(lp)]] - X[lp[k]]) for lp in lo for k in range(len(lp))]))
    wd = np.asarray([np.linalg.norm(X[coarse] - X[v], axis=1).min() for v in fine])
    width = float(np.mean(wd))
    if float(np.percentile(wd, 95)) > BAND_WIDTH_SPREAD * max(float(np.percentile(wd, 5)), 1e-9):
        return ToolResult(False, mesh, regions=[Region(band)],
                          note=f"the face is a closed band {np.percentile(wd, 5):.1f} to {np.percentile(wd, 95):.1f} mm "
                               "wide: too uneven for rows round it (use four_sided_area / remesh_rows on parts)")
    nv = int(rows) if rows else max(1, int(round(width / max(h, 1e-9))))
    f0 = fine[0]
    k0 = int(np.argmin(np.linalg.norm(X[coarse] - X[f0], axis=1)))
    coarse = coarse[k0:] + coarse[:k0]
    pts: list = [uv[f0] + (uv[coarse[0]] - uv[f0]) * j / nv for j in range(1, nv)]
    seam = [f0] + [("ring", i) for i in range(len(pts))] + [coarse[0]]
    sides = [fine + [f0], seam, (coarse + [coarse[0]])[::-1], seam[::-1]]

    def at(key):
        return pts[key[1]] if isinstance(key, tuple) else uv[key]

    got = _lay_best(sides, at, pts)
    if isinstance(got, str):
        return ToolResult(False, mesh, regions=[Region(band)], note=f"band rows: {got}; nothing changed")
    quads, trias, info = got
    P = _lift(mesh, uv, tris, np.asarray(pts).reshape(-1, 2)) if pts else np.zeros((0, 3))
    if cad is not None and len(P):
        P = cad.project(P)
    n0 = len(X)

    def idx(key):
        return n0 + key[1] if isinstance(key, tuple) else int(key)

    fin, why = _finish(mesh, cad, band, P, [[idx(k) for k in qq] for qq in quads], [[idx(k) for k in t] for t in trias])
    if fin is None:
        return ToolResult(False, mesh, regions=[Region(band)], note=f"band rows: {why}; nothing changed")
    out, new_ids, remap, P = fin
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, set(fine) | set(coarse), remap),
                      on_cad_gap_mm=_gap(cad, P), regions=[Region(band)],
                      note=f"closed band of {len(band)} elements replaced by {_rows_note(info)} (round the band)")


def _rows_transition_gmsh(mesh, cad, reg: frozenset[int], sides: list[list[int]], frozen: set[int]) -> ToolResult:
    """Rows when one pair of opposite sides differ: rows laid from the shorter side, every node kept; the one row
    next to the longer side takes the difference (gmsh's quads with its nodes fixed: the fewest transition elements,
    all in that one row along the edge)."""
    m = [len(x) - 1 for x in sides]
    if m[0] == m[2]:
        sides, m = sides[1:] + sides[:1], m[1:] + m[:1]
    if m[1] != m[3]:
        return ToolResult(False, mesh, note=f"both pairs of opposite sides differ ({m[0]}/{m[2]}, {m[1]}/{m[3]}); "
                                            "split the area first")
    if m[0] < m[2]:
        sides, m = sides[2:] + sides[:2], m[2:] + m[:2]
    nu, nv = m[2], m[1]
    if nv < 2:
        return _remesh_free(mesh, cad, {"region": Region(reg)})
    uv, tris = _flatten(mesh, reg)
    Bf, R, T, Lf = (np.asarray([uv[v] for v in sides[0]]), np.asarray([uv[v] for v in sides[1]]),
                    np.asarray([uv[v] for v in sides[2][::-1]]), np.asarray([uv[v] for v in sides[3][::-1]]))

    def arc(P):
        d = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))])
        return d / max(float(d[-1]), 1e-300)

    sbf, st, sl, sr = arc(Bf), arc(T), arc(Lf), arc(R)
    B = np.asarray([[np.interp(f, sbf, Bf[:, 0]), np.interp(f, sbf, Bf[:, 1])] for f in st])
    key: dict[tuple[int, int], object] = {}
    for j in range(1, nv + 1):
        key[(0, j)], key[(nu, j)] = sides[3][::-1][j], sides[1][j]
    for i in range(nu + 1):
        key[(i, nv)] = sides[2][::-1][i]
    pts = []
    for j in range(1, nv):
        for i in range(1, nu):
            u, v = st[i], sl[j]
            v = (1 - u) * sl[j] + u * sr[j]
            p = ((1 - v) * B[i] + v * T[i] + (1 - u) * Lf[j] + u * R[j]
                 - ((1 - u) * (1 - v) * B[0] + u * (1 - v) * B[-1] + u * v * T[-1] + (1 - u) * v * T[0]))
            key[(i, j)] = ("ring", len(pts))
            pts.append(p)
    PU = np.asarray(pts).reshape(-1, 2)

    def at(k):
        return uv[k] if not isinstance(k, tuple) else PU[k[1]]

    tr = min(TRANSITION_ROWS, nv - 1)
    quads = [[key[(i, j)], key[(i + 1, j)], key[(i + 1, j + 1)], key[(i, j + 1)]]
             for j in range(tr, nv) for i in range(nu)]
    strip = ([(v, uv[v]) for v in sides[0]] + [(key[(nu, j)], at(key[(nu, j)])) for j in range(1, tr)]
             + [(key[(i, tr)], at(key[(i, tr)])) for i in range(nu, -1, -1)]
             + [(key[(0, j)], at(key[(0, j)])) for j in range(tr - 1, 0, -1)])
    used = {k for q in quads for k in q} | {k for k, _u in strip}
    keep_pts = sorted(k[1] for k in used if isinstance(k, tuple))
    if len(keep_pts) != len(PU):
        ren = {o: n_ for n_, o in enumerate(keep_pts)}
        PU = PU[keep_pts]
        quads = [[("ring", ren[k[1]]) if isinstance(k, tuple) else k for k in q] for q in quads]
        strip = [(("ring", ren[k[1]]) if isinstance(k, tuple) else k, u_) for k, u_ in strip]
    extra = _lift(mesh, uv, tris, PU) if len(PU) else np.zeros((0, 3))
    got, why = _fill(mesh, cad, reg, [strip], uv, tris, None, extra_xyz=extra, extra_elems=(quads, ()))
    if got is None:
        return ToolResult(False, mesh, note=why + "; nothing changed")
    out, new_ids, remap, P = got
    nq = sum(1 for e in new_ids if e < len(out.quads))
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"{len(reg)} elements replaced by rows: {nu} along, {nv} across, {tr} row(s) at the "
                           f"{m[0]}-element side taking the difference ({nq} quads, {len(new_ids) - nq} triangles)")


# ------------------------------------------------------------------------------------------------ junction rows
#: junction_rows: a new line node goes onto the CAD line when it lands within this share of the element size of it
LINE_SNAP_SHARE = 1.0
#: junction_rows: line counts tried, cheapest first, before the tool gives up
JUNCTION_TRIES = 6
#: junction_rows: combinations per line count built in full (the rest are ranked out on their flat layout)
JUNCTION_BUILDS = 2
#: junction_rows: how many edge nodes either side of where the old face boundary leaves the region the line's end
#: may slide to
JUNCTION_END_SLIDE = 2
#: junction_rows: once a result stands, no further line count is tried after this many seconds
JUNCTION_SECONDS = 90.0
#: junction_rows: no further line count is tried after this many seconds, result or not
JUNCTION_SECONDS_MAX = 240.0
#: junction_rows: a part's corner turns at least this much (degrees, laid flat); fewer than two: a three-sided part
JUNCTION_CORNER_DEG = 25.0


def _unlift(mesh: ShellMesh, uv: dict[int, np.ndarray], tris: list[list[int]], P: np.ndarray) -> np.ndarray:
    """3D points on (or near) a flattened area into its flat map: through the nearest of its triangles (the one the
    point lies over, else the closest), barycentric weights clamped to it."""
    from scipy.spatial import cKDTree
    X = mesh.xyz
    T = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    tree = cKDTree(X[T].mean(axis=1))
    out = np.zeros((len(np.atleast_2d(P)), 2))
    for i, p in enumerate(np.atleast_2d(P)):
        best, bw, bt = math.inf, None, None
        for t in np.atleast_1d(tree.query(p, k=min(16, len(T)))[1]).tolist():
            a, b, c = X[T[t]]
            e1, e2 = b - a, c - a
            M = np.array([[e1 @ e1, e1 @ e2], [e1 @ e2, e2 @ e2]])
            try:
                l1, l2 = np.linalg.solve(M, [float((p - a) @ e1), float((p - a) @ e2)])
            except np.linalg.LinAlgError:
                continue
            w = np.array([1 - l1 - l2, l1, l2])
            wc = np.clip(w, 0, None)
            wc = wc / max(float(wc.sum()), 1e-300)
            d = float(np.linalg.norm(wc @ X[T[t]] - p))
            if d < best - 1e-12:
                best, bw, bt = d, wc, t
        out[i] = bw @ np.asarray([uv[int(v)] for v in T[bt]])
    return out


def _line_poly(cad, fa: int, fb: int, P: np.ndarray, h: float) -> tuple[np.ndarray, bool]:
    """A staircase of mesh nodes along a feature line (in order) put onto the CAD line between faces fa and fb, kept
    only where each point moves on along the line: an ordered polyline on the line, and whether the CAD line was
    found (else the staircase itself, smoothed, on the surface)."""
    Q = cad.to_line(P, fa, fb) if hasattr(cad, "to_line") else None
    on_line = Q is not None
    if Q is None:
        Q = np.asarray(P, dtype=float)
        if len(Q) > 2:
            Q = np.vstack([Q[:1], (Q[:-2] + 2 * Q[1:-1] + Q[2:]) / 4, Q[-1:]])
        Q = cad.project(Q) if hasattr(cad, "project") else Q
    Q = np.asarray(Q, dtype=float)
    keep = [Q[0]]
    for i in range(1, len(Q) - 1):
        T = Q[min(len(Q) - 1, i + 2)] - Q[max(0, i - 2)]
        t = T / max(float(np.linalg.norm(T)), 1e-300)
        if float((Q[i] - keep[-1]) @ t) > 0.25 * h:
            keep.append(Q[i])
    if len(keep) > 1 and float(np.linalg.norm(Q[-1] - keep[-1])) < 0.25 * h:
        keep[-1] = Q[-1]
    else:
        keep.append(Q[-1])
    return np.asarray(keep), on_line


def _chain_corners(U: np.ndarray) -> tuple[int, int] | None:
    """Two inside corners of a boundary chain laid flat (U: its points, ends included) splitting it into three sides,
    the pair whose quadrilateral with the chain's ends is largest; None when it turns sharply fewer than two times
    (a three-sided part)."""
    import itertools
    n = len(U)
    turn = {}
    for k in range(1, n - 1):
        d1, d2 = U[k] - U[k - 1], U[k + 1] - U[k]
        c = float(d1 @ d2) / max(float(np.linalg.norm(d1) * np.linalg.norm(d2)), 1e-300)
        turn[k] = math.degrees(math.acos(max(-1.0, min(1.0, c))))
    cand = sorted((k for k in turn if turn[k] >= JUNCTION_CORNER_DEG), key=lambda k: -turn[k])[:10]
    if len(cand) < 2:
        return None

    def area(ij):
        P = U[[0, ij[0], ij[1], n - 1]]
        return abs(0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])))

    return max(itertools.combinations(sorted(cand), 2), key=area)


def _chain_corner(U: np.ndarray) -> int | None:
    """The one inside corner of a three-sided part's chain (its sharpest turn, laid flat), or None."""
    best, bk = JUNCTION_CORNER_DEG, None
    for k in range(1, len(U) - 1):
        d1, d2 = U[k] - U[k - 1], U[k + 1] - U[k]
        c = float(d1 @ d2) / max(float(np.linalg.norm(d1) * np.linalg.norm(d2)), 1e-300)
        t = math.degrees(math.acos(max(-1.0, min(1.0, c))))
        if t >= best:
            best, bk = t, k
    return bk


def _part_cost(m: list[int]) -> float:
    """_row_cost, with an area whose two pairs of sides both differ priced as a cut-across (it can still be laid)."""
    c = _row_cost(m)
    if c == math.inf and m[0] != m[2] and m[1] != m[3]:
        c = 50.0 + 10.0 * (abs(m[0] - m[2]) + abs(m[1] - m[3])) + 100.0 * (sum(m) % 2)
    return c


def _cells_in(info: dict) -> int:
    """Template cells (count changes) in a rows layout: the fewer inside a junction, the straighter it runs."""
    return sum(v for k, v in info.get("cells", {}).items() if k != "11")


def _past_of(mesh: ShellMesh, ids) -> int:
    """How many of these elements are past Nastran's limits (or not valid): _limits on them alone."""
    import dataclasses
    q = len(mesh.quads)
    qi = [e for e in ids if e < q]
    ti = [e - q for e in ids if e >= q]
    sub = dataclasses.replace(mesh, quads=np.asarray(mesh.quads)[qi].reshape(-1, 4),
                              trias=np.asarray(mesh.trias)[ti].reshape(-1, 3), wall=np.zeros(len(qi) + len(ti)),
                              mid=["M"] * (len(qi) + len(ti)), part=["P"] * (len(qi) + len(ti)), groups={})
    return _limits(sub)["past"]


def _junction_ring(mesh, cad, reg: frozenset[int], face: dict, fs: list[int], loops: list, adj: dict,
                   args) -> ToolResult:
    """A junction whose line closes on itself (a fillet ring round a tube or boss, the face beyond it round that):
    the region is a ring between two loops, the line a closed loop between them. The line is laid again as one
    closed mesh line on the CAD line with one count, and each side is laid as rows round its band (from a seam,
    the same count all round; a count change to the side's own loop taken by template rows)."""
    X = mesh.xyz
    conn = _conn(mesh)
    cyc, prev = [next(iter(adj))], None
    while True:
        nx = [w for w in adj[cyc[-1]] if w != prev]
        if not nx or nx[0] == cyc[0]:
            break
        prev = cyc[-1]
        cyc.append(nx[0])
    if len(cyc) != len(adj):
        return ToolResult(False, mesh, note="the line between the two faces is not one closed loop round the region; "
                                            "nothing changed")
    lps = [list(lp.nodes) for lp in loops]
    lset = [set(x) for x in lps]
    # (each loop must lie wholly on one side of the line: one face's elements along it)
    side_of = []
    for k in range(2):
        fk = {face[e] for e in reg if lset[k] & set(conn[e])}
        if len(fk) != 1:
            return ToolResult(False, mesh, note="the line between the two faces meets the region's edge; a ring "
                                                "junction needs it to close round between the two loops")
        side_of.append(fk.pop())
    if side_of[0] == side_of[1]:
        return ToolResult(False, mesh, note="both loops lie on one face; the line does not run between them")
    h = float(np.mean([np.linalg.norm(X[lp[(k + 1) % len(lp)]] - X[lp[k]]) for lp in lps for k in range(len(lp))]))
    poly, on_line = _line_poly(cad, fs[0], fs[1], X[cyc + [cyc[0]]], h)
    if np.linalg.norm(poly[-1] - poly[0]) > 1e-9:
        poly = np.vstack([poly, poly[:1]])
    s0 = _arc(poly)
    ln = float(np.sum(np.linalg.norm(np.diff(poly, axis=0), axis=1)))
    uv, tris = _flatten(mesh, reg)
    gap_was = _elem_gap(mesh, cad, sorted(reg))
    past_was = _past_of(mesh, sorted(reg))
    n_size = max(3.0, ln / max(h, 1e-9))
    widths = []
    for lp in lps:
        d = np.asarray([float(np.min(np.linalg.norm(poly - X[v], axis=1))) for v in lp])
        widths.append(float(np.mean(d)))
    nvs = [max(1, int(round(w / max(h, 1e-9)))) for w in widths]
    m = [len(lp) for lp in lps]
    cand = sorted({max(3, int(round(n_size)) + d) for d in (-1, 0, 1)} | {m[0], m[1]},
                  key=lambda n: 2 * abs(n - n_size) + sum(_row_cost([mk, nvs[k], n, nvs[k]]) for k, mk in enumerate(m)))
    best, tried = None, []
    for n in cand[:JUNCTION_TRIES]:
        # (the line's nodes: n even steps round the CAD line, starting next to the first loop's first node)
        a0 = lps[0][0]
        f0 = float(s0[int(np.argmin(np.linalg.norm(poly[:-1] - X[a0], axis=1)))])
        J3 = np.asarray([_along(poly, s0, (f0 + i / n) % 1.0) for i in range(n)])
        if cad is not None and on_line:
            J3 = cad.to_line(J3, fs[0], fs[1])
        Ju = _unlift(mesh, uv, tris, J3)
        pts: list = [np.asarray(u, dtype=float) for u in Ju]          # (J node i = ("ring", i))
        J = [("ring", i) for i in range(n)]
        quads, trias, notes, ok = [], [], [], True
        for k, lp in enumerate(lps):
            U = np.asarray([uv[v] for v in lp])
            area = 0.5 * float(np.sum(U[:, 0] * np.roll(U[:, 1], -1) - np.roll(U[:, 0], -1) * U[:, 1]))
            lo = lp if area > 0 else lp[::-1]
            ju = np.asarray(Ju)
            jarea = 0.5 * float(np.sum(ju[:, 0] * np.roll(ju[:, 1], -1) - np.roll(ju[:, 0], -1) * ju[:, 1]))
            jo = J if jarea > 0 else J[::-1]
            j_at = {key: pts[key[1]] for key in J}
            c0 = lo[0]
            i0 = int(np.argmin([np.linalg.norm(j_at[key] - uv[c0]) for key in jo]))
            jo = jo[i0:] + jo[:i0]
            nv = nvs[k]
            b0 = len(pts)
            pts.extend(uv[c0] + (pts[jo[0][1]] - uv[c0]) * t / nv for t in range(1, nv))
            seam = [c0] + [("ring", b0 + t) for t in range(nv - 1)] + [jo[0]]

            def at(key, pts=pts):
                return pts[key[1]] if isinstance(key, tuple) else uv[key]
            got = _lay_best([lo + [c0], seam, (jo + [jo[0]])[::-1], seam[::-1]], at, pts)
            if isinstance(got, str):
                ok = False
                tried.append(f"{n}: side {k + 1}: {got}")
                break
            quads += got[0]
            trias += got[1]
            notes.append(f"side {k + 1}: {_rows_note(got[2])}")
        if not ok:
            continue
        P2 = np.asarray(pts[n:]).reshape(-1, 2)
        P = np.vstack([J3.reshape(-1, 3), (_lift(mesh, uv, tris, P2) if len(P2) else np.zeros((0, 3)))])
        if cad is not None and len(P) > n:
            P[n:] = cad.project(P[n:])
        n0 = len(X)

        def idx(key, n0=n0):
            return n0 + key[1] if isinstance(key, tuple) else int(key)
        fin, why = _finish(mesh, cad, reg, P, [[idx(x) for x in q] for q in quads],
                           [[idx(x) for x in t] for t in trias], n_fixed=n)
        if fin is None:
            tried.append(f"{n}: {why}")
            continue
        _keep_at(fin[0], fin[1], P[:n])
        past = _past_of(fin[0], fin[1])
        if past > past_was:
            mended = _mend(fin[0], cad, fin[1])
            mended._keep = getattr(fin[0], "_keep", None)
            past_m = _past_of(mended, fin[1])
            if past_m < past:
                fin, past = (mended,) + tuple(fin[1:]), past_m
        Xo, co = fin[0].xyz, _conn(fin[0])
        hn = float(np.mean([np.linalg.norm(Xo[co[e][x]] - Xo[co[e][x - 1]]) for e in fin[1]
                            for x in range(len(co[e]))]))
        off = _elem_gap(fin[0], cad, fin[1]) > min(GAP_REFUSE * hn, max(GAP_KEEP * gap_was, GAP_SMALL * hn))
        score = (off, past > past_was, len(trias), past, abs(n - n_size))
        if best is None or score < best[0]:
            best = (score, n, fin, notes)
        if score[:3] == (False, False, 0):
            break
    if best is None:
        return ToolResult(False, mesh, note=f"ring junction: no count round the closed line could be laid (the line "
                                            f"{ln:.0f} mm round, about {n_size:.0f} elements; loops {m[0]}/{m[1]}; "
                                            "tried " + "; ".join(tried[:4]) + "); nothing changed")
    _s, n, fin, notes = best
    out, new_ids, remap, P = fin
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, set(lps[0]) | set(lps[1]), remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"{len(reg)} elements over two faces redone together round a closed line: the line laid as "
                           f"one closed mesh line of {n} elements on the CAD line (it had {len(cyc)} staircase edges); "
                           + "; ".join(notes) + " (round the band)")


def _junction_rows(mesh, cad, args) -> ToolResult:
    """Both faces of a junction redone together: the feature line between them laid again as ONE mesh line on the
    CAD line (its nodes resampled to one count that suits both sides), then rows on each side from that line out to
    the region's frozen edge, so the rows on both sides meet at the same nodes and run straight through."""
    reg = _ids(args["region"])
    if cad is None or not hasattr(cad, "faces_at"):
        return ToolResult(False, mesh, note="junction rows need the mid-surface (its faces and the line between them)")
    conn = _conn(mesh)
    X = mesh.xyz
    ids = sorted(reg)
    F = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in ids]))).ravel()
    face = {e: int(f) for e, f in zip(ids, F.tolist(), strict=True)}
    fs = sorted(set(face.values()))
    if len(fs) < 2:
        return ToolResult(False, mesh, note="the region lies on one mid-surface face (no line to keep); use "
                                            "remesh_rows or strip_rows")
    if len(fs) > 2:
        return ToolResult(False, mesh, note=f"the region lies on {len(fs)} mid-surface faces; junction rows take two "
                                            "faces and the one line between them (pick a smaller area)")
    loops = _region_boundary(mesh, reg)
    # (the line as the mesh has it: edges between the two faces' elements, one path from the edge to the edge)
    ee = _edge_elems(conn, reg)
    adj: dict[int, list[int]] = {}
    for (a, b), es in ee.items():
        if len(es) == 2 and face[es[0]] != face[es[1]]:
            adj.setdefault(a, []).append(b)
            adj.setdefault(b, []).append(a)
    if len(loops) == 2 and adj and all(len(w) == 2 for w in adj.values()):
        return _junction_ring(mesh, cad, reg, face, fs, loops, adj, args)
    holes_in: list[list[int]] = []
    if len(loops) != 1:
        # (holes inside: kept as they are - the side they lie on is filled free round them; the outer loop is the
        # one the line's two ends lie on)
        ends0 = {v for v, w in adj.items() if len(w) == 1}
        outer = [x for x in loops if ends0 & set(x.nodes)]
        if len(outer) != 1 or len(ends0) != 2 or not ends0 <= set(outer[0].nodes):
            return ToolResult(False, mesh, note=f"the region has {len(loops)} boundary loops; junction rows need one "
                                                "(holes inside are kept when the line runs from the outer edge to the "
                                                "outer edge), or two with the line closing round between them")
        holes_in = [list(x.nodes) for x in loops if x is not outer[0]]
        loops = outer
    lp = loops[0].nodes
    ends = sorted(v for v, w in adj.items() if len(w) == 1)
    bset = set(lp)
    if len(ends) != 2 or any(len(w) > 2 for w in adj.values()) or any(v not in bset for v in ends):
        return ToolResult(False, mesh, note=f"the line between the two faces is not one path across the region (it "
                                            f"meets the region's edge {sum(1 for v in ends if v in bset)} times, "
                                            f"{len(ends)} ends); pick an area the line crosses once")
    path, prev = [ends[0]], None
    while path[-1] != ends[1]:
        nx = [w for w in adj[path[-1]] if w != prev]
        if not nx:
            break
        prev = path[-1]
        path.append(nx[0])
    if path[-1] != ends[1] or len(path) != len(adj):
        return ToolResult(False, mesh, note="the line between the two faces is not one path across the region")
    L = len(lp)
    h = float(np.mean([np.linalg.norm(X[lp[(k + 1) % L]] - X[lp[k]]) for k in range(L)]))
    # (the line's two ends: the frozen edge nodes where it leaves the region - of the few nodes round where the old
    # face boundary met the edge, the one the CAD line passes nearest and that the edge crosses most squarely: a
    # slanting end leaves a flat corner cell there)
    poly0, on_line = _line_poly(cad, fs[0], fs[1], X[path], h)
    ln0 = float(np.sum(np.linalg.norm(np.diff(poly0, axis=0), axis=1)))
    s0 = _arc(poly0)

    def end_at(v_old, toward, avoid):
        i0 = lp.index(v_old)
        best_v, best_s = v_old, math.inf
        q_in = _along(poly0, s0, toward)
        for d in range(-JUNCTION_END_SLIDE, JUNCTION_END_SLIDE + 1):
            v = lp[(i0 + d) % L]
            if v == avoid:
                continue
            q = cad.to_line(X[v][None, :], fs[0], fs[1]) if on_line else None
            off = float(np.linalg.norm(q[0] - X[v])) if q is not None else (0.0 if d == 0 else h * abs(d))
            t = q_in - X[v]
            sc = 0.0
            for w in (lp[(lp.index(v) - 1) % L], lp[(lp.index(v) + 1) % L]):
                e = X[w] - X[v]
                c = float(t @ e) / max(float(np.linalg.norm(t) * np.linalg.norm(e)), 1e-300)
                sc = max(sc, abs(math.degrees(math.acos(max(-1.0, min(1.0, c)))) - 90.0))
            sc += 60.0 * off / max(h, 1e-9)
            if sc < best_s:
                best_v, best_s = v, sc
        return best_v

    f2 = min(0.5, 2.0 * h / max(ln0, 1e-9))
    A = end_at(path[0], f2, path[-1])
    B = end_at(path[-1], 1.0 - f2, A)
    path = [A] + [v for v in path[1:-1] if v not in (A, B)] + [B]
    ia, ib = lp.index(A), lp.index(B)
    chains = [[lp[(ia + j) % L] for j in range((ib - ia) % L + 1)],      # A -> B along the edge
              [lp[(ib + j) % L] for j in range((ia - ib) % L + 1)]]      # B -> A
    if min(len(c) for c in chains) < 3:
        return ToolResult(False, mesh, note="the line runs along the region's edge; nothing to join across")
    poly, on_line = _line_poly(cad, fs[0], fs[1], X[path], h)
    ln = float(np.sum(np.linalg.norm(np.diff(poly, axis=0), axis=1)))
    uv, tris = _flatten(mesh, reg)
    parts = []
    for ch in chains:
        U = np.asarray([uv[v] for v in ch])
        cc = _chain_corners(U)
        parts.append((ch, cc, U))
    # (which side each hole inside lies on: the face of the elements round it)
    side_holes: list[list[list[int]]] = [[], []]
    if holes_in:
        ne_h = _node_elems(conn)
        side_face = []
        for ch, _cc, _U in parts:
            fc = [face[e] for v in ch[1:-1] for e in ne_h.get(v, ()) if e in face]
            side_face.append(max(set(fc), key=fc.count) if fc else None)
        for hl in holes_in:
            fc = [face[e] for v in hl for e in ne_h.get(v, ()) if e in face]
            fh = max(set(fc), key=fc.count) if fc else None
            ks = [k for k in range(2) if side_face[k] == fh]
            if len(ks) != 1:
                return ToolResult(False, mesh, note="a hole inside the region lies on the line between the faces (or its "
                                                    "side is unclear); redo the hole first; nothing changed")
            side_holes[ks[0]].append(hl)
    n_size = max(1.0, ln / max(h, 1e-9))
    shape = f"the line {ln:.0f} mm long (about {n_size:.0f} elements at the edge's spacing); " + ", ".join(
        f"side {k + 1} " + ("three-sided" if cc is None else
                            f"edges {cc[0]}/{cc[1] - cc[0]}/{len(ch) - 1 - cc[1]} round from the line")
        for k, (ch, cc, _U) in enumerate(parts))

    # (a far side that does not match the line's count may be resplit to it, the rows beyond it relaid - the count
    # change then sits outside the junction and the rows run straight through)
    resplit = args.get("may_resplit_side", True) not in (None, False)
    relay = max(1, min(RELAY_ROWS_MAX, int(args.get("relay_rows", 1) or 1)))
    ee_all, ne_all = _edge_elems(conn), _node_elems(conn)
    beyond = []
    for ch, cc, _U in parts:
        nb = None
        if resplit and cc is not None:
            nb = _beyond_rows(conn, ee_all, ne_all, reg, ch[cc[0]:cc[1] + 1], relay)
            if nb is not None and nb[1] is None:
                nb = ([], None, 0)            # (the far side is the mesh's free edge: it may change freely)
        beyond.append(nb)

    def part_cost(k, n):
        ch, cc, _U = parts[k]
        if cc is None:
            return 40.0 + 100.0 * ((len(ch) - 1 + n) % 2)
        i, j = cc
        c = _part_cost([i, j - i, len(ch) - 1 - j, n])
        nb = beyond[k]
        if nb is not None and j - i != n:
            c2 = _part_cost([i, n, len(ch) - 1 - j, n]) + 3.0 * abs(j - i - n) / max(1, nb[2])
            if nb[1] is not None:
                mf = len(nb[1][2]) - 1
                if _row_counts(max(n, mf), min(n, mf), nb[2]) is None:
                    c2 = math.inf
                else:
                    c2 += 100.0 * ((n + mf) % 2)
            c = min(c, c2)
        return c

    def cost(n):
        return 2.0 * abs(n - n_size) + sum(part_cost(k, n) for k in range(len(parts)))

    base = {int(round(n_size))} | {cc[1] - cc[0] for _ch, cc, _U in parts if cc is not None}
    cand = sorted({n for b in base for n in range(b - 2, b + 3) if 1 <= n <= 3 * max(base) + 2},
                  key=lambda n: (cost(n), abs(n - n_size)))
    cand = [n for n in cand if cost(n) < math.inf][:JUNCTION_TRIES]
    if not cand:
        return ToolResult(False, mesh, note=f"no count along the line lets rows be laid on both sides ({shape})")
    best, tried = None, []
    gap_was = _elem_gap(mesh, cad, sorted(reg))
    past_was = _past_of(mesh, sorted(reg))
    lay_maps: dict = {}
    import time
    t0 = time.monotonic()
    for n in cand:
        if time.monotonic() - t0 > (JUNCTION_SECONDS if best is not None else JUNCTION_SECONDS_MAX):
            tried.append("further counts not tried (time)")
            break
        # (the line's nodes: where the far side matching this count has its nodes, so the columns run straight)
        fr = []
        for k, (_ch, cc, U) in enumerate(parts):
            if cc is not None and cc[1] - cc[0] == n:
                s_ = _arc(U[cc[0]:cc[1] + 1])
                fr.append(s_ if k == 0 else 1.0 - s_[::-1])
        frac = np.mean(fr, axis=0) if fr else np.linspace(0.0, 1.0, n + 1)
        Jp = np.asarray([_along(poly, _arc(poly), float(x)) for x in frac[1:-1]]).reshape(-1, 3)
        if len(Jp) and on_line:
            Q = np.asarray(cad.to_line(Jp, fs[0], fs[1]), dtype=float)
            near = np.linalg.norm(Q - Jp, axis=1) <= LINE_SNAP_SHARE * h
            Jp = np.where(near[:, None], Q, cad.project(Jp))
        elif len(Jp):
            Jp = cad.project(Jp)
        Juv = _unlift(mesh, uv, tris, Jp) if len(Jp) else np.zeros((0, 2))
        J = [A] + [("J", i) for i in range(len(Jp))] + [B]

        def at_j(key, Juv=Juv):
            return Juv[key[1]] if isinstance(key, tuple) else uv[key]

        def lifted(pts, uvm=uv, trm=tris):
            P = _lift(mesh, uvm, trm, np.asarray(pts).reshape(-1, 2)) if len(pts) else np.zeros((0, 3))
            return cad.project(P) if len(P) else P

        # (each side's options: rows from the line out; rows with its far side resplit to the line's count and the
        # rows beyond relaid; gmsh's quads with the line fixed. Each option: (rank, quads, trias, its new points
        # in 3D, note, elements beyond it dropped, nodes of its own fixed (key -> 3D), frozen nodes beyond)
        opts, bad = [], ""
        for k, (ch, cc, _U) in enumerate(parts):
            line = J[::-1] if k == 0 else J
            mine = []
            if cc is not None and not side_holes[k]:
                i, j = cc
                pts: list = []

                def at(key, pts=pts):
                    return pts[key[1]] if isinstance(key, tuple) and key[0] == "ring" else at_j(key)
                got = _lay_best([ch[:i + 1], ch[i:j + 1], ch[j:], line], at, pts)
                if not isinstance(got, str):
                    mine.append((0, got[0], got[1], lifted(pts), f"side {k + 1}: {_rows_note(got[2])}",
                                 set(), {}, set(), _flat_past(at, got[0], got[1]), _cells_in(got[2])))
                else:
                    bad = f"side {k + 1}: {got}"
                nb = beyond[k]
                if nb is not None and j - i != n:
                    lay, nsides, taken = nb
                    far = ch[i:j + 1]
                    ffr = frac if k == 0 else 1.0 - frac[::-1]
                    F3 = X[far]
                    Fp = np.asarray([_along(F3, _arc(F3), float(x)) for x in ffr[1:-1]]).reshape(-1, 3)
                    Fp = cad.project(Fp) if len(Fp) else Fp
                    Fuv = _unlift(mesh, uv, tris, Fp) if len(Fp) else np.zeros((0, 2))
                    nf = [far[0]] + [("F", k, x) for x in range(len(Fp))] + [far[-1]]
                    pts2: list = []

                    def at2(key, pts=pts2, Fuv=Fuv):
                        if isinstance(key, tuple) and key[0] == "F":
                            return Fuv[key[2]]
                        return pts[key[1]] if isinstance(key, tuple) and key[0] == "ring" else at_j(key)
                    g1 = _lay_best([ch[:i + 1], nf, ch[j:], line], at2, pts2)
                    g2 = None
                    if not isinstance(g1, str) and nsides is not None:
                        key_l = frozenset(lay)
                        if key_l not in lay_maps:
                            lay_maps[key_l] = _flatten(mesh, key_l)
                        uv2, tr2 = lay_maps[key_l]
                        Fuv2 = _unlift(mesh, uv2, tr2, Fp) if len(Fp) else np.zeros((0, 2))
                        pts3: list = []

                        def at3(key, pts=pts3, Fuv2=Fuv2, uv2=uv2):
                            if isinstance(key, tuple):
                                return Fuv2[key[2]] if key[0] == "F" else pts[key[1]]
                            return uv2[key]
                        g2 = _lay_best([nf] + nsides[1:], at3, pts3, t_first=taken)
                    if not isinstance(g1, str) and not isinstance(g2, str):
                        P1 = lifted(pts2)
                        quads_o, trias_o = list(g1[0]), list(g1[1])
                        Pl = P1
                        note = (f"side {k + 1}: far side resplit {j - i} -> {n}, " + _rows_note(g1[2]))
                        past_o = _flat_past(at2, g1[0], g1[1])
                        drop, fz = set(), set()
                        if g2 is not None:
                            P2 = lifted(pts3, uv2, tr2)
                            off = len(P1)

                            def rk3(x, off=off):
                                return ("ring", off + x[1]) if isinstance(x, tuple) and x[0] == "ring" else x
                            quads_o += [[rk3(x) for x in q] for q in g2[0]]
                            trias_o += [[rk3(x) for x in t] for t in g2[1]]
                            Pl = np.vstack([P1, P2])
                            drop = set(lay)
                            fz = {v for sd in nsides[1:] for v in sd}
                            rows = "the row beyond it" if taken == 1 else f"the {taken} rows beyond it"
                            note += f" ({rows} relaid, {len(nsides[2]) - 1} -> {n})"
                            past_o += _flat_past(at3, g2[0], g2[1])
                        else:
                            note += " (it is the mesh's free edge)"
                        mine.append((0, quads_o, trias_o, Pl, note, drop, {("F", k, x): Fp[x] for x in range(len(Fp))},
                                     fz, past_o, _cells_in(g1[2])))
            if cc is None and not side_holes[k]:
                c1 = _chain_corner(_U)
                if c1 is not None:
                    pts4: list = []

                    def at4(key, pts=pts4):
                        return pts[key[1]] if isinstance(key, tuple) and key[0] == "ring" else at_j(key)
                    got = _lay_tri([ch[:c1 + 1], ch[c1:], line], at4, pts4)
                    if not isinstance(got, str):
                        mine.append((0, got[0], got[1], lifted(pts4), f"side {k + 1}: {_rows_note(got[2])}",
                                     set(), {}, set(), _flat_past(at4, got[0], got[1]), 3))
            if cc is None or not mine or min(o[8] + 10 * len(o[2]) for o in mine) > 0:
                loop = list(ch) + line[1:-1]
                got = _gmsh_fill([[(x, at_j(x)) for x in loop]] + [[(v, at_j(v)) for v in hl] for hl in side_holes[k]],
                                 None)
                if got is not None:
                    new_uv, Qk, Tk = got

                    def rk(x):
                        return ("ring", x[1]) if isinstance(x, tuple) and x[0] == "new" else x
                    nuv = [np.asarray(u, dtype=float) for u in new_uv]

                    def at5(key, nuv=nuv):
                        return nuv[key[1]] if isinstance(key, tuple) and key[0] == "ring" else at_j(key)
                    Qr, Tr = [[rk(x) for x in q] for q in Qk], [[rk(x) for x in t] for t in Tk]
                    mine.append((1, Qr, Tr, lifted(nuv),
                                 f"side {k + 1}: " + ("three-sided, " if cc is None else "")
                                 + f"filled free with the line fixed ({len(Qk)} quads, {len(Tk)} triangles"
                                 + (f"; round {len(side_holes[k])} hole(s) kept as they are" if side_holes[k] else "")
                                 + ")",
                                 set(), {}, set(), _flat_past(at5, Qr, Tr), 0))
            if not mine:
                bad = bad or f"side {k + 1} could not be filled"
                break
            opts.append(mine)
        if len(opts) < len(parts):
            tried.append(f"{n}: {bad}")
            continue
        import itertools
        n0, nJ = len(X), len(Jp)
        combos = sorted(itertools.product(*opts), key=lambda cb: (sum(c[8] for c in cb) > past_was,
                                                                   sum(len(c[2]) for c in cb), sum(c[0] for c in cb),
                                                                   sum(c[9] for c in cb), sum(c[8] for c in cb)))
        for combo in combos[:JUNCTION_BUILDS]:
            quads, trias, P_all, notes, drop, fixed, fz = [], [], [], [], set(reg), {}, set()
            for _rank, _Q, _T, _P, _note, dr, fx, fzo, _past, _c in combo:
                fixed.update(fx)
                drop |= dr
                fz |= fzo
            fkeys = sorted(fixed)
            fpos = {key: nJ + x for x, key in enumerate(fkeys)}
            base_r = nJ + len(fkeys)
            for _rank, Qo, To, Po, note, _dr, _fx, _fz, _past, _c in combo:
                b0 = base_r + sum(len(p_) for p_ in P_all)

                def idx(x, b0=b0, n0=n0, fpos=fpos):
                    if isinstance(x, tuple):
                        if x[0] == "J":
                            return n0 + x[1]
                        if x[0] == "F":
                            return n0 + fpos[x]
                        return n0 + b0 + x[1]
                    return int(x)
                quads += [[idx(x) for x in q] for q in Qo]
                trias += [[idx(x) for x in t] for t in To]
                P_all.append(np.asarray(Po).reshape(-1, 3))
                notes.append(note)
            P = np.vstack([Jp.reshape(-1, 3), np.asarray([fixed[key] for key in fkeys]).reshape(-1, 3)] + P_all)
            fin, why_f = _finish(mesh, cad, frozenset(drop), P, quads, trias, n_fixed=base_r)
            if fin is None:
                tried.append(f"{n}: {why_f}")
                continue
            _keep_at(fin[0], fin[1], Jp.reshape(-1, 3))
            past = _past_of(fin[0], fin[1])
            if past > past_was and (best is None or len(trias) < best[0][2]):
                # (apply_tool mends the new elements' inside nodes before it judges the limits: judge as it will)
                mended = _mend(fin[0], cad, fin[1])
                mended._keep = getattr(fin[0], "_keep", None)
                past_m = _past_of(mended, fin[1])
                if past_m < past:
                    fin, past = (mended,) + tuple(fin[1:]), past_m
            # (a result standing further off the mid-surface than apply_tool's gap rule allows is ranked last)
            Xo, co = fin[0].xyz, _conn(fin[0])
            hn = float(np.mean([np.linalg.norm(Xo[co[e][x]] - Xo[co[e][x - 1]]) for e in fin[1]
                                for x in range(len(co[e]))]))
            off = _elem_gap(fin[0], cad, fin[1]) > min(GAP_REFUSE * hn, max(GAP_KEEP * gap_was, GAP_SMALL * hn))
            # (within the limits the old elements kept, fewest triangles first: quads as much as possible)
            score = (off, past > past_was, len(trias), sum(c[0] for c in combo), sum(c[9] for c in combo), past,
                     len(drop), abs(n - n_size))
            if best is None or score < best[0]:
                best = (score, n, fin, notes, drop, fz, combo)
        if best is not None and best[0][:5] == (False, False, 0, 0, 0):
            break
    if best is None:
        return ToolResult(False, mesh, note=f"junction rows: no count along the line could be laid ({shape}; tried "
                                            + "; ".join(tried[:5]) + "); nothing changed")
    _s, n, fin, notes, drop, fz, combo = best
    out, new_ids, remap, P = fin
    gone = set()
    for k, c in enumerate(combo):
        if "far side resplit" in c[4]:              # (a resplit far side: its inner nodes are gone)
            ch, cc, _U = parts[k]
            gone |= set(ch[cc[0] + 1:cc[1]])
    frozen = (set(lp) - gone) | fz | {v for hl in holes_in for v in hl}
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"{len(reg)} elements over two faces redone together: the line between them laid as one "
                           f"mesh line of {n} elements " + ("on the CAD line" if on_line else
                                                            "(no CAD line found: along the old face boundary)")
                           + f" (it had {len(path) - 1} staircase edges); " + "; ".join(notes))


def _gap(cad, P: np.ndarray) -> float | None:
    if cad is None:
        return None
    if not len(P):
        return 0.0
    return float(np.max(np.linalg.norm(cad.project(P) - P, axis=1)))


def _smooth(mesh, cad, args) -> ToolResult:
    reg = _ids(args["region"])
    it = int(args.get("iterations", 5))
    conn = _conn(mesh)
    loops = _region_boundary(mesh, reg)
    frozen = {v for lp in loops for v in lp.nodes}
    inner = sorted({v for e in reg for v in conn[e]} - frozen)
    if not inner:
        return ToolResult(False, mesh, note="no node inside the region to move")
    nb: dict[int, set[int]] = {v: set() for v in inner}
    for e in reg:
        c = conn[e]
        for k, v in enumerate(c):
            if v in nb:
                nb[v] |= {c[k - 1], c[(k + 1) % len(c)]}
    X = mesh.xyz.copy()
    N0 = {e: _normal(mesh.xyz[conn[e]]) for e in reg}
    for _ in range(max(1, it)):
        Y = X.copy()
        for v in inner:
            Y[v] = np.mean(X[sorted(nb[v])], axis=0)
        if cad is not None:
            Y[inner] = cad.project(Y[inner])
        if any(_min_jac(Y[conn[e]], N0[e]) <= 0.05 for e in reg):
            break
        X = Y
    moved = {v: X[v] for v in inner if not np.array_equal(X[v], mesh.xyz[v])}
    if not moved:
        return ToolResult(False, mesh, note="smoothing would fold an element; nothing changed")
    out, _ids_new, remap = _rebuild(mesh, frozenset(), np.zeros((0, 3)), [], [], moved=moved)
    touched = sorted(reg)
    return ToolResult(True, out, touched=touched, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, np.asarray(list(moved.values()))),
                      note=f"{len(moved)} inside nodes moved to their neighbours' middle, {it} rounds at most")


def _split(mesh, cad, args) -> ToolResult:
    a, b = split_region(mesh, args["region"], args["p0_xyz"], args["p1_xyz"])
    return ToolResult(bool(a.elements and b.elements), mesh, regions=[a, b],
                      note=f"split into {len(a.elements)} and {len(b.elements)} elements (mesh unchanged)")


# ------------------------------------------------------------------------------------------------ free refill
def _flatten(mesh: ShellMesh, reg: frozenset[int]) -> tuple[dict[int, np.ndarray], list[list[int]]]:
    """The region laid flat by a least-squares conformal map (angles kept, holes allowed): node -> (u, v) in mm, and
    the region's triangles (quads cut 0-2) it was made on."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import lsqr
    conn = _conn(mesh)
    X = mesh.xyz
    tris = []
    for e in reg:
        c = conn[e]
        tris += [[c[0], c[1], c[2]], [c[0], c[2], c[3]]] if len(c) == 4 else [list(c)]
    nodes = sorted({v for t in tris for v in t})
    k = {v: i for i, v in enumerate(nodes)}
    n = len(nodes)
    rows, cols, vals = [], [], []
    for r, (a, b, c) in enumerate(tris):
        P = X[[a, b, c]]
        e1 = P[1] - P[0]
        e1 = e1 / max(float(np.linalg.norm(e1)), 1e-300)
        nn = np.cross(P[1] - P[0], P[2] - P[0])
        area = 0.5 * float(np.linalg.norm(nn))
        if area <= 1e-14:
            continue
        e2 = np.cross(nn / (2 * area), e1)
        xy = [(float((p - P[0]) @ e1), float((p - P[0]) @ e2)) for p in P]
        s_ = 1.0 / math.sqrt(2 * area)
        for j, v in enumerate((a, b, c)):
            (x1, y1), (x2, y2) = xy[(j + 1) % 3], xy[(j + 2) % 3]
            wr, wi = (x2 - x1) * s_, (y2 - y1) * s_
            # (W U, W = wr + i wi, U = u + i v: real row r, imaginary row r + m)
            rows += [r, r, len(tris) + r, len(tris) + r]
            cols += [k[v], n + k[v], k[v], n + k[v]]
            vals += [wr, -wi, wi, wr]
    m = 2 * len(tris)
    A = coo_matrix((vals, (rows, cols)), shape=(m, 2 * n)).tocsc()
    # (two pins: the two boundary nodes farthest apart, at their true distance)
    loops = _loops(conn, reg)
    bd = [v for lp in loops for v in lp]
    P = X[bd]
    i0 = int(np.argmax(np.linalg.norm(P - P[0], axis=1)))
    i1 = int(np.argmax(np.linalg.norm(P - P[i0], axis=1)))
    p0, p1 = bd[i0], bd[i1]
    d = float(np.linalg.norm(X[p1] - X[p0]))
    fixed = {k[p0]: 0.0, n + k[p0]: 0.0, k[p1]: d, n + k[p1]: 0.0}
    free = [j for j in range(2 * n) if j not in fixed]
    xf = np.zeros(2 * n)
    for j, v in fixed.items():
        xf[j] = v
    rhs = -A @ xf
    sol = lsqr(A[:, free], rhs, atol=1e-12, btol=1e-12, iter_lim=20000)[0]
    xf[free] = sol
    uv = {v: np.asarray([xf[k[v]], xf[n + k[v]]]) for v in nodes}
    return uv, tris


def _lift(mesh: ShellMesh, uv: dict[int, np.ndarray], tris: list[list[int]], Q: np.ndarray) -> np.ndarray:
    """Flat points back to 3D through the flattened triangle each lies in (the nearest one, clamped, at an edge)."""
    from scipy.spatial import cKDTree
    X = mesh.xyz
    U = np.asarray([[uv[a], uv[b], uv[c]] for a, b, c in tris])
    tree = cKDTree(U.mean(axis=1))
    out = np.zeros((len(Q), 3))
    for i, q in enumerate(np.atleast_2d(Q)):
        best, bw, bt = -math.inf, None, None
        for t in tree.query(q, k=min(12, len(tris)))[1].ravel().tolist():
            a, b, c = U[t]
            M = np.array([b - a, c - a]).T
            try:
                l1, l2 = np.linalg.solve(M, q - a)
            except np.linalg.LinAlgError:
                continue
            w = np.array([1 - l1 - l2, l1, l2])
            if float(w.min()) > best:
                best, bw, bt = float(w.min()), w, t
        bw = np.clip(bw, 0, None)
        bw = bw / bw.sum()
        out[i] = bw @ X[tris[bt]]
    return out


#: a gmsh fill gets this many seconds, plus GMSH_SECONDS_PER_POINT per edge point, in a child process; on a stall
#: the child is stopped and the next algorithm tried (8: frontal for quads, then 6: frontal-Delaunay recombined)
GMSH_SECONDS = 15.0
GMSH_SECONDS_PER_POINT = 0.1
GMSH_ALGOS = (8, 6)


def _gmsh_fill(loops_uv: list[list[tuple[int, np.ndarray]]], size: float, quads: bool = True
               ) -> tuple[list[np.ndarray], list[list], list[list]] | None:
    """_gmsh_fill_here bounded in time: run in a child process (fork) with a limit scaled to the area's edge points;
    a stall stops the child and the next algorithm is tried. None when every try fails or stalls (the caller then
    returns the mesh unchanged with the reason)."""
    import multiprocessing as mp
    n = sum(len(lp) for lp in loops_uv)
    limit = GMSH_SECONDS + GMSH_SECONDS_PER_POINT * n
    try:
        ctx = mp.get_context("fork")
    except ValueError:
        return _gmsh_fill_here(loops_uv, size, quads, GMSH_ALGOS[0])
    global _LAST_FILL_STALLED
    _LAST_FILL_STALLED = False
    for algo in GMSH_ALGOS:
        rd, wr = ctx.Pipe(duplex=False)
        p = ctx.Process(target=_fill_child, args=(wr, loops_uv, size, quads, algo), daemon=True)
        p.start()
        wr.close()
        got = None
        if rd.poll(limit):
            try:
                got = rd.recv()
            except EOFError:
                got = None
        else:
            _LAST_FILL_STALLED = True
        p.kill() if p.is_alive() else None
        p.join(1.0)
        rd.close()
        if got is not None:
            return got
    return None


_LAST_FILL_STALLED = False


def _fill_child(conn_w, loops_uv, size, quads, algo) -> None:
    try:
        conn_w.send(_gmsh_fill_here(loops_uv, size, quads, algo))
    except Exception:  # noqa: BLE001 - the parent reads a None
        conn_w.send(None)
    finally:
        conn_w.close()


def _gmsh_fill_here(loops_uv: list[list[tuple[int, np.ndarray]]], size: float, quads: bool = True, algo: int = 8
                    ) -> tuple[list[np.ndarray], list[list], list[list]] | None:
    """A flat area meshed by gmsh with its boundary points fixed (no node added on a boundary edge). loops_uv: the
    outer loop first, then holes, each [(key, (u, v)), ...]. Returns (new interior points, quads, trias) with each
    corner a key of a boundary point or ("new", i) - or None when gmsh fails."""
    import gmsh
    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    prev = gmsh.model.getCurrent() if gmsh.model.list() else None
    name = f"region_fill_{id(loops_uv)}"
    gmsh.model.add(name)
    try:
        geo = gmsh.model.geo
        key_of: dict[int, object] = {}
        cls = []
        for lp in loops_uv:
            pts = []
            for i, (key, (u, v)) in enumerate(lp):
                a, b = np.asarray(lp[i - 1][1]), np.asarray(lp[(i + 1) % len(lp)][1])
                h = 0.5 * (float(np.linalg.norm(np.asarray((u, v)) - a)) + float(np.linalg.norm(b - np.asarray((u, v)))))
                t = geo.addPoint(float(u), float(v), 0.0, min(h, size) if size else h)
                key_of[t] = key
                pts.append(t)
            lines = [geo.addLine(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
            cls.append(geo.addCurveLoop(lines))
            for ln in lines:
                geo.mesh.setTransfiniteCurve(ln, 2)
        srf = geo.addPlaneSurface(cls)
        geo.synchronize()
        gmsh.option.setNumber("Mesh.Algorithm", int(algo) if quads else 6)
        gmsh.option.setNumber("Mesh.RecombineAll", 1 if quads else 0)
        gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 1)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        # (gmsh options are global: a size left by an earlier fill (a ring width) must not shrink this one - a long
        # panel filled at a ring's width is what stalled lg_groove_mid's R3)
        gmsh.option.setNumber("Mesh.MeshSizeMax", float(size) if size else 1e22)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.0)
        gmsh.model.mesh.generate(2)
        node_key: dict[int, object] = {}
        for t, key in key_of.items():
            nt = gmsh.model.mesh.getNodes(0, t)[0]
            node_key[int(nt[0])] = key
        nt, xyz, _p = gmsh.model.mesh.getNodes(2, srf, includeBoundary=False)
        new = []
        for j, tg in enumerate(np.asarray(nt, dtype=np.int64).tolist()):
            node_key[tg] = ("new", len(new))
            new.append(np.asarray(xyz[3 * j:3 * j + 2], dtype=float))
        Q, T = [], []
        types, _et, enodes = gmsh.model.mesh.getElements(2, srf)
        for ty, en in zip(types, enodes, strict=True):
            k = 4 if int(ty) == 3 else 3
            for c in np.asarray(en, dtype=np.int64).reshape(-1, k).tolist():
                if any(v not in node_key for v in c):
                    return None           # (a node on a boundary edge: gmsh split a fixed edge)
                (Q if k == 4 else T).append([node_key[v] for v in c])
        return new, Q, T
    except Exception:  # noqa: BLE001 - the caller says why
        return None
    finally:
        gmsh.model.remove()
        if prev:
            gmsh.model.setCurrent(prev)


def _flat_bad(loops_uv) -> str:
    """Why the flat loops cannot go to gmsh (a loop laid flat with no area, or edges crossing: gmsh can loop on such
    input for ever), or "" when they can."""
    L = [np.asarray([uv for _, uv in lp], dtype=float).reshape(-1, 2) for lp in loops_uv]
    for P in L:
        if len(P) < 3:
            return "the area's edge laid flat has fewer than 3 points"
        a = 0.5 * abs(float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])))
        ext = float(np.max(np.ptp(P, axis=0)))
        if not np.isfinite(a) or a <= 1e-6 * max(ext, 1e-9) ** 2:
            return "the area laid flat collapsed (no area left); nothing sent to gmsh"
    A = np.concatenate(L)
    D = np.concatenate([np.roll(P, -1, axis=0) for P in L]) - A
    if len(A) <= 2000:
        # (every pair of edges: proper crossings only, shared ends left out)
        R = A[None, :, :] - A[:, None, :]
        den = D[:, None, 0] * D[None, :, 1] - D[:, None, 1] * D[None, :, 0]
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (R[..., 0] * D[None, :, 1] - R[..., 1] * D[None, :, 0]) / den
            u = (R[..., 0] * D[:, None, 1] - R[..., 1] * D[:, None, 0]) / den
        eps = 1e-9
        hit = (np.abs(den) > 1e-15) & (t > eps) & (t < 1 - eps) & (u > eps) & (u < 1 - eps)
        if bool(np.any(np.triu(hit, 1))):
            return "the area's edge laid flat crosses itself; nothing sent to gmsh"
    return ""


def _fill(mesh, cad, reg: frozenset[int], loops_uv, uv, tris, size, extra_xyz=None, extra_elems=((), ())):
    """Mesh the flat loops, lift the new points, build the new mesh. Keys: an int is a mesh node; ("ring", i) an
    extra point given in extra_xyz (3D); ("new", i) a point gmsh made."""
    why = _flat_bad(loops_uv)
    if why:
        return None, why
    got = _gmsh_fill(loops_uv, size)
    if got is None:
        return None, ("gmsh stalled filling the area (stopped after its time limit, every algorithm tried)"
                      if _LAST_FILL_STALLED else "gmsh could not fill the area with its edge nodes fixed")
    new_uv, Qk, Tk = got
    P_new = _lift(mesh, uv, tris, np.asarray(new_uv).reshape(-1, 2)) if new_uv else np.zeros((0, 3))
    extra_xyz = np.zeros((0, 3)) if extra_xyz is None else np.asarray(extra_xyz, dtype=float).reshape(-1, 3)
    P = np.vstack([extra_xyz, P_new])
    if cad is not None and len(P):
        P = cad.project(P)
    n0 = len(mesh.xyz)

    def idx(key):
        if isinstance(key, tuple):
            return n0 + (key[1] if key[0] == "ring" else len(extra_xyz) + key[1])
        return int(key)

    quads = [[idx(k) for k in q] for q in list(extra_elems[0]) + Qk]
    trias = [[idx(k) for k in t] for t in list(extra_elems[1]) + Tk]
    return _finish(mesh, cad, reg, P, quads, trias, n_fixed=len(extra_xyz))


def _finish(mesh, cad, reg: frozenset[int], P: np.ndarray, quads: list, trias: list, n_fixed: int = 0):
    """New points P (already on the surface; mesh index len(xyz) + i) and elements (mesh indices): turned the old
    elements' way, a fold smoothed out (only new points from n_fixed on move), the new mesh built (`reg` dropped).
    Returns ((mesh, new element ids, old -> new node index, P), "") or (None, why)."""
    n0 = len(mesh.xyz)
    allX = np.vstack([mesh.xyz, P])
    quads = _orient(mesh, reg, quads, allX)
    trias = _orient(mesh, reg, trias, allX)
    conn = _conn(mesh)
    C = np.asarray([mesh.xyz[conn[e]].mean(axis=0) for e in reg])
    N = np.asarray([_normal(mesh.xyz[conn[e]]) for e in reg])
    elems = quads + trias
    ref = [N[int(np.argmin(np.linalg.norm(C - allX[c].mean(axis=0), axis=1)))] for c in elems]

    def folded(Y):
        return [i for i, c in enumerate(elems) if _min_jac(Y[c], ref[i]) <= 0.05]

    bad = folded(allX)
    if bad:
        # (a fold left by laying the area flat is smoothed out first: gmsh's own nodes moved to their neighbours'
        # middle on the surface, a few rounds; the edge and the rings stay)
        free = set(range(n0 + n_fixed, len(allX)))
        nb: dict[int, set[int]] = {v: set() for v in free}
        for c in elems:
            for k_, v in enumerate(c):
                if v in nb:
                    nb[v] |= {c[k_ - 1], c[(k_ + 1) % len(c)]}
        mv = sorted(free)
        for _ in range(FOLD_SMOOTH_ROUNDS if mv else 0):
            Y = allX.copy()
            for v in mv:
                Y[v] = np.mean(allX[sorted(nb[v])], axis=0)
            if cad is not None:
                Y[mv] = cad.project(Y[mv])
            allX = Y
            bad = folded(allX)
            if not bad:
                break
        if bad:
            return None, f"{len(bad)} element(s) would fold on the surface (the area bends too much to lay flat)"
        P = allX[n0:]
    out, new_ids, remap = _rebuild(mesh, reg, P, quads, trias)
    return (out, new_ids, remap, P), ""


def _remesh_free(mesh, cad, args) -> ToolResult:
    reg = _ids(args["region"])
    size = args.get("size_mm")
    size = float(size) if size else None
    loops = _region_boundary(mesh, reg)
    uv, tris = _flatten(mesh, reg)
    loops.sort(key=lambda lp: not lp.outer)
    loops_uv = [[(v, uv[v]) for v in lp.nodes] for lp in loops]
    got, why = _fill(mesh, cad, reg, loops_uv, uv, tris, size)
    if got is None:
        return ToolResult(False, mesh, note=why + "; nothing changed")
    out, new_ids, remap, P = got
    frozen = {v for lp in loops for v in lp.nodes}
    sm = _smooth(out, cad, {"region": new_ids, "iterations": FREE_SMOOTH_ROUNDS})
    if sm.ok:
        out = sm.mesh          # (the same elements and numbering: only inside nodes moved)
    nq = sum(1 for e in new_ids if e < len(out.quads))
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"{len(reg)} elements refilled: {nq} quads and {len(new_ids) - nq} triangles, the edge's "
                           f"{len(frozen)} nodes kept" + (" (an odd number: one triangle at least)" if len(frozen) % 2
                                                           else ""))


# ------------------------------------------------------------------------------------------------ hole rings
def _hole_loop(mesh: ShellMesh, hole) -> list[int] | None:
    """The mesh's free-edge loop through the given rim node(s)."""
    conn = _conn(mesh)
    allr = frozenset(range(len(conn)))
    want = {int(v) for v in hole}
    for lp in _loops(conn, allr):
        if want & set(lp):
            return lp
    return None


def _set_hole_rings(mesh, cad, args) -> ToolResult:
    rim = _hole_loop(mesh, args["hole"])
    if rim is None:
        return ToolResult(False, mesh, note="no hole rim (free edge) runs through those nodes")
    rings = int(args.get("rings", 2))
    if not 1 <= rings <= 6:
        return ToolResult(False, mesh, note="rings must be 1 to 6")
    X = mesh.xyz
    R = X[rim]
    spacing = float(np.mean(np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1)))
    w = float(args.get("ring_width_mm") or spacing)
    why = ""
    base = _limits(mesh)["past"]
    o_why = []
    zone_why = ""
    group_why = ""
    if args.get("o_grid", True) and not args.get("ring_width_mm") and args.get("zone", True) and args.get("group", True):
        # (holes close together first: one zone round them all, each in its own box of the panel's rows)
        others = _hole_group(mesh, rim)
        if others:
            got = _o_zone_group(mesh, cad, [rim] + others[:ZONE_GROUP_MAX - 1], rings, args)
            if isinstance(got, str):
                group_why = got
            elif not got.frozen_ok:
                group_why = "the group's zone moved a node of its loop"
            else:
                got.mesh = _mend(got.mesh, cad, got.touched)
                if _limits(got.mesh)["past"] <= base or args.get("allow_more_past", False):
                    return got
                group_why = "the group's zone left more elements past Nastran's limits"
            group_why = f" (the {len(others)} hole(s) close by not laid with it: {group_why})"
    if args.get("o_grid", True) and not args.get("ring_width_mm") and args.get("zone", True):
        # (first the hole zone laid structured: one O-grid from the rim out to a four-sided loop of the panel's own
        # mesh lines)
        got = _o_zone(mesh, cad, rim, rings, args)
        if isinstance(got, str):
            zone_why = got
        elif not got.frozen_ok:
            zone_why = "the hole zone moved a node of its loop"
        else:
            got.mesh = _mend(got.mesh, cad, got.touched)
            if _limits(got.mesh)["past"] <= base or args.get("allow_more_past", False):
                got.note += group_why
                return got
            zone_why = "the hole zone left more elements past Nastran's limits"
        if zone_why.startswith(ZONE_ALREADY):
            # (the mesh round the hole is already cleaner than any zone: the rougher routes below would only spoil it)
            return ToolResult(False, mesh, note=zone_why + "; nothing changed")
    # (then box-in-box: a geometric box round the hole, an all-quad O-grid block inside, the band outside filled
    # free - the box size and count with the fewest triangles and knots in the band; the free rings + refill only
    # when no box works)
    if args.get("o_grid", True) and not args.get("ring_width_mm"):
        best_o = None
        for pad, msh in [(p_, m_) for p_ in RING_PADS + (7.0,) for m_ in BOX_M_SHIFTS]:
            if best_o is not None and best_o[0][0] == 0:
                break                                  # (an all-quad zone with no knot found: no need to look further)
            got = _rings_try(mesh, cad, rim, rings, w, spacing, args, pad=pad, box=True, m_shift=msh)
            if isinstance(got, str):
                o_why.append(got)
                continue
            if not got.frozen_ok:
                o_why.append("the box moved an edge node")
                continue
            got.mesh = _mend(got.mesh, cad, got.touched)
            past = _limits(got.mesh)["past"]
            tri = len(got.mesh.trias) - len(mesh.trias)
            knots = _zone_knots(got.mesh, got.touched)
            if past > base:
                o_why.append(f"the box left {past - base} more element(s) past Nastran's limits")
            elif sum(1 for e in got.touched if e >= len(got.mesh.quads)) >= BOX_BAND_TRIAS:
                o_why.append("the box's band would be ringed by triangles")
            elif not _not_worse(mesh, got, rim):
                o_why.append("the box and its band would leave the area round the hole knottier than it is")
            elif best_o is None or (tri + knots, pad) < best_o[0]:
                best_o = ((tri + knots, pad), got)
        if best_o is not None:
            if zone_why:
                best_o[1].note += f" (no structured zone: {zone_why})"
            return best_o[1]
    best = None
    for k in range(rings, 0, -1):
        for wk in (w, RING_NARROW * w):
            # (the refill round the rings blends into the mesh outside over a wider area until Nastran's limits hold
            # there: no more elements past them than before)
            for pad in RING_PADS:
                got = _rings_try(mesh, cad, rim, k, wk, spacing, args, pad=pad)
                if not isinstance(got, ToolResult):
                    why = why or got
                    break
                got.mesh = _mend(got.mesh, cad, got.touched)
                past = _limits(got.mesh)["past"]
                if k < rings or wk < w:
                    got.note += f" ({k} of the {rings} rings asked fitted, {wk:.2f} mm wide, inside the hole's face)"
                if pad:
                    got.note += f" (the refill blended {pad:g} element spacings further out to hold the limits)"
                if not _not_worse(mesh, got, rim):
                    why = "the rings and refill would leave the area round the hole knottier than it is"
                    continue
                if past <= base:
                    got.note += (f" (no box-in-box: {o_why[0]})" if o_why else "") + (
                        f" (no structured zone: {zone_why})" if zone_why else "")
                    return got
                if best is None or past < best[0]:
                    best = (past, got)
    o_note = (f" (no box-in-box: {o_why[0]})" if o_why else "") + (
        f" (no structured zone: {zone_why})" if zone_why else "")
    if best is not None:
        best[1].note += o_note
        return best[1]
    return ToolResult(False, mesh, note=why + "; nothing changed" + o_note)


def _area_flaws(mesh: ShellMesh, c: np.ndarray, R: float) -> int:
    """Triangles and knots (nodes off a free edge without four elements round them) among the elements whose middles
    lie within R of c."""
    conn = _conn(mesh)
    X = mesh.xyz
    C = np.asarray([X[k].mean(axis=0) for k in conn])
    inside = np.nonzero(np.linalg.norm(C - c, axis=1) <= R)[0]
    nodes = {v for e in inside for v in conn[e]}
    ne = _node_elems(conn)
    n = sum(1 for e in inside if len(conn[e]) == 3)
    for v in nodes:
        if np.linalg.norm(X[v] - c) > R or len(ne[v]) == 4:
            continue
        ed: dict = {}
        for e in ne[v]:
            k = conn[e]
            i = list(k).index(v)
            for w in (k[i - 1], k[(i + 1) % len(k)]):
                ed[w] = ed.get(w, 0) + 1
        if all(x >= 2 for x in ed.values()):
            n += 1
    return n


def _not_worse(mesh: ShellMesh, got: ToolResult, rim: list[int]) -> bool:
    """A hole result is never kept when the area round the hole (out past every new element) ends up with more
    triangles and knots than it had: never a result that looks worse than what stood there."""
    c = mesh.xyz[rim].mean(axis=0)
    conn = _conn(got.mesh)
    tn = sorted({v for e in got.touched for v in conn[e]})
    if not tn:
        return True
    R = float(np.max(np.linalg.norm(got.mesh.xyz[tn] - c, axis=1))) * 1.05
    return _area_flaws(got.mesh, c, R) <= _area_flaws(mesh, c, R)


#: set_hole_rings: how much further out (in rim spacings) the refill round the rings may reach to hold the limits
RING_PADS = (0.0, 1.5, 3.0, 5.0)


#: rings squeezed by a feature line or another hole close by keep at least this share of their width (else fewer)
RING_MIN_SHARE = 0.3
#: rings take at most this share of the room between the rim and whatever stops them
RING_ROOM_SHARE = 0.8


def _ray_room(U: np.ndarray, D: np.ndarray, segs: np.ndarray) -> np.ndarray:
    """For each point U[i] going along D[i], the distance to the first segment (segs (m, 2, 2)) it meets (inf when
    none)."""
    out = np.full(len(U), np.inf)
    if not len(segs):
        return out
    A, B = segs[:, 0], segs[:, 1]
    E = B - A
    for i, (p, d) in enumerate(zip(U, D, strict=True)):
        den = d[0] * E[:, 1] - d[1] * E[:, 0]
        ok = np.abs(den) > 1e-12
        w = A - p
        t = np.where(ok, (w[:, 0] * E[:, 1] - w[:, 1] * E[:, 0]) / np.where(ok, den, 1.0), -1.0)
        s = np.where(ok, (w[:, 0] * d[1] - w[:, 1] * d[0]) / np.where(ok, den, 1.0), -1.0)
        hit = ok & (t > 1e-9) & (s >= -1e-9) & (s <= 1 + 1e-9)
        if hit.any():
            out[i] = float(t[hit].min())
    return out


def _rings_try(mesh, cad, rim: list[int], rings: int, w: float, spacing: float, args, pad: float = 0.0,
               box: bool = False, m_shift: int = 0) -> ToolResult | str:
    """set_hole_rings at one count and width: the result, or why not. Where a feature line (the face's edge) or
    another hole comes close, the rings are squeezed to follow it (a washer built up to it); other holes inside the
    area stay holes in the refill."""
    X = mesh.xyz
    R = X[rim]
    per3 = float(np.sum(np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1)))
    reach = rings * w + (1.5 + pad) * spacing
    if box:
        # (box-in-box: the block's box stands about a hole width out; its corners further)
        reach = 1.5 * max(rings * w, BOX_OUT * per3 / math.pi) + (2.0 + pad) * spacing
    got = _hole_area(mesh, cad, rim, reach, args)
    if isinstance(got, str):
        return got
    reg, loops, outer, inner = got
    uv, tris = _flatten(mesh, reg)
    U = np.asarray([uv[v] for v in rim])
    # (the rim turned counter-clockwise in the flat map: its right side, (t_v, -t_u), is away from the hole)
    area = 0.5 * float(np.sum(U[:, 0] * np.roll(U[:, 1], -1) - np.roll(U[:, 0], -1) * U[:, 1]))
    if area < 0:
        rim, U = rim[::-1], U[::-1]
    if box:
        return _box_block(mesh, cad, reg, loops, outer, inner, uv, tris, rim, U, rings, w, m_shift)
    return _rings_free(mesh, cad, reg, loops, outer, inner, uv, tris, rim, U, rings, w, args)


def _hole_area(mesh, cad, rim: list[int], reach: float, args):
    """The area round a hole: the elements whose centres lie within `reach` mm of the rim (and one layer more), kept
    to the faces the rim's own elements lie on (unless cross_features), one piece joined edge to edge to the rim.
    (reg, loops, outer loop, other holes' loops), or why not."""
    X = mesh.xyz
    R = X[rim]
    conn = _conn(mesh)
    C = np.asarray([X[c].mean(axis=0) for c in conn])
    from scipy.spatial import cKDTree
    d_rim = cKDTree(R).query(C)[0]
    reg = frozenset(int(e) for e in np.nonzero(d_rim <= reach)[0])
    reg = grow(mesh, reg, 1).elements
    rim_set = set(rim)
    on_rim = [e for e in reg if set(conn[e]) & rim_set]
    if not on_rim:
        return "no element of the area lies on the hole's rim"
    if cad is not None and hasattr(cad, "faces_at") and not args.get("cross_features", False):
        # (the area kept to the hole's own mid-surface face: the face of the elements on its rim)
        # (the faces the rim's own elements lie on: one for a hole inside a face; several when the hole sits where
        # faces meet - a boss ring, a counterbore - and then the area keeps them all, so the rim stays whole)
        F = np.asarray(cad.faces_at(np.asarray([C[e] for e in on_rim]))).ravel()
        own = {int(f) for f in F.tolist()}
        ids = sorted(reg)
        Fa = np.asarray(cad.faces_at(np.asarray([C[e] for e in ids]))).ravel()
        reg = frozenset(e for e, f in zip(ids, Fa.tolist(), strict=True) if int(f) in own) | frozenset(on_rim)
    # (one piece: the elements joined edge to edge to those on the rim)
    ee = _edge_elems(conn, reg)
    seen, todo = set(), [e for e in reg if set(conn[e]) & rim_set]
    while todo:
        e = todo.pop()
        if e in seen:
            continue
        seen.add(e)
        c = conn[e]
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            todo += [x for x in ee[(min(a, b), max(a, b))] if x not in seen]
    reg = frozenset(seen)
    loops = _region_boundary(mesh, reg)
    holes = [lp for lp in loops if set(lp.nodes) == rim_set]
    if not holes:
        return "the hole's rim is not a whole loop of the area round it"
    others = [lp for lp in loops if lp is not holes[0]]
    outer = max(others, key=lambda lp: len(lp.nodes)) if others else None
    if outer is None:
        return "the area round the hole has no outer edge"
    inner = [lp for lp in others if lp is not outer]
    return reg, loops, outer, inner


def _rings_free(mesh, cad, reg, loops, outer, inner, uv, tris, rim, U, rings: int, w: float, args
                ) -> ToolResult | str:
    """The old rings: `rings` rings offset from the rim, the rest of the area refilled free."""
    t_prev = U - np.roll(U, 1, axis=0)
    t_next = np.roll(U, -1, axis=0) - U
    nrm = []
    for a, b in zip(t_prev, t_next, strict=True):
        na = np.array([a[1], -a[0]]) / max(float(np.linalg.norm(a)), 1e-300)
        nb = np.array([b[1], -b[0]]) / max(float(np.linalg.norm(b)), 1e-300)
        m = na + nb
        m = m / max(float(np.linalg.norm(m)), 1e-300)
        nrm.append(m / max(float(m @ na), 0.5))
    nrm = np.asarray(nrm)
    n = len(rim)
    # (the room each rim node has along its ring direction before the face's edge or another hole)
    segs = []
    for lp in [outer] + inner:
        P = np.asarray([uv[v] for v in lp.nodes])
        segs += [(P[k], P[(k + 1) % len(P)]) for k in range(len(P))]
    room = _ray_room(U, nrm / np.linalg.norm(nrm, axis=1)[:, None], np.asarray(segs).reshape(-1, 2, 2))
    room = room / np.linalg.norm(nrm, axis=1)               # (in steps of nrm, which is longer at a corner)
    room = np.minimum.reduce([np.roll(room, s) for s in (-2, -1, 0, 1, 2)])   # (squeezes eased in, not one node)
    wi = np.minimum(w, RING_ROOM_SHARE * room / rings)
    if not np.isfinite(wi).all() or float(wi.min()) < RING_MIN_SHARE * w:
        return f"{rings} rings of {w:.2f} mm do not fit between the hole and the face's edge or a hole close by"
    ring_uv = [U + k * wi[:, None] * nrm for k in range(1, rings + 1)]
    from matplotlib.path import Path as MPath
    inside = MPath(np.asarray([uv[v] for v in outer.nodes]))
    if not all(inside.contains_points(Z).all() for Z in ring_uv):
        return f"{rings} rings of {w:.2f} mm do not fit inside the area round the hole"
    last = MPath(ring_uv[-1])
    for lp in inner:
        P = np.asarray([uv[v] for v in lp.nodes])
        if last.contains_points(P).any() or MPath(P).contains_points(ring_uv[-1]).any():
            return f"{rings} rings of {w:.2f} mm would run into another hole"
    extra_uv = np.vstack(ring_uv)
    extra_xyz = _lift(mesh, uv, tris, extra_uv)

    def key(k, i):
        return rim[i % n] if k == 0 else ("ring", (k - 1) * n + i % n)

    quads = [[key(k, i), key(k, i + 1), key(k + 1, i + 1), key(k + 1, i)] for k in range(rings) for i in range(n)]
    lastk = [(key(rings, i), ring_uv[-1][i]) for i in range(n)]
    loops_uv = [[(v, uv[v]) for v in outer.nodes], lastk[::-1]] + [[(v, uv[v]) for v in lp.nodes] for lp in inner]
    sp = float(args.get("ring_width_mm") or 0) or None
    got, why = _fill(mesh, cad, reg, loops_uv, uv, tris, sp, extra_xyz=extra_xyz, extra_elems=(quads, ()))
    if got is None:
        return why
    out, new_ids, remap, P = got
    frozen = {v for lp in loops for v in lp.nodes}
    nq = sum(1 for e in new_ids if e < len(out.quads))
    squeezed = int(np.sum(wi < 0.999 * w))
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"{rings} full rings of {n} quads round the hole ({w:.2f} mm each"
                           + (f", squeezed to {float(wi.min()):.2f} mm at {squeezed} rim nodes where the face's edge "
                              "or another hole is close" if squeezed else "")
                           + f"), the rest of the {len(reg)}-element area refilled"
                           + (f" round {len(inner)} other hole(s)" if inner else "")
                           + f": {nq} quads, {len(new_ids) - nq} triangles in all")


#: box-in-box: the block's box stands this share of the hole's width (perimeter / pi) out from the hole, at least the
#: rings asked; it shrinks (BOX_SHRINK a step, each way on its own) to fit inside the area and clear of other holes
BOX_OUT = 0.5
BOX_SHRINK = 0.8
#: ... squeezed one way (between two feature lines) down to this share of the rings' width
BOX_SQUEEZE = 0.35
#: ... and the band between the box and the frozen loop outside keeps at least this share of an element between them
BOX_BAND_ROOM = 0.6
#: ... and the rim's new divisions are never shorter than this share of the element size outside
BOX_RIM_FINE = 0.3
#: the band's triangles: the box edge count tried at M, M + 4, M - 4 (and the band grown, RING_PADS) - fewest kept
BOX_M_SHIFTS = (0, 4, -4)
#: ... a box whose free band has this many triangles or more is refused: a clean block ringed by triangles is no good
BOX_BAND_TRIAS = 4


def _box_block(mesh, cad, reg, loops, outer, inner, uv, tris, rim, U, rings: int, w: float, m_shift: int = 0
               ) -> ToolResult | str:
    """Box-in-box round one hole: (a) the BLOCK - a geometric four-sided box on the surface round the hole (its sides
    along the hole's own axes, or the area's for a round hole), new nodes on its edge, the rim laid again with the same
    M divisions (the rim's count rounded up to a multiple of 4), rows running straight from rim to box: all quads, an
    O-grid whose corner lines are its kite lines; (b) the BAND - between the box and the frozen loop of old nodes
    outside, filled free. Why not, when the box does not fit."""
    from matplotlib.path import Path as MPath
    n = len(rim)
    Rc = np.vstack([U, U[:1]])
    seg = np.linalg.norm(np.diff(Rc, axis=0), axis=1)
    per = float(seg.sum())
    if per <= 0:
        return "the rim laid flat has no length"
    c = U.mean(axis=0)
    _s, sv, vt = np.linalg.svd(U - c)
    e1 = vt[0]
    if sv[0] < 1.15 * sv[1]:
        # (a round or square hole: the box's sides along the mesh lines round it - the edges' mean direction modulo
        # a quarter turn, each weighed by its length)
        # (the mesh lines NEAR the hole weigh most: on a curved face, the box turns with the rows round it)
        z = 0j
        r0 = max(per / (2 * math.pi), 1e-9)
        cn = _conn(mesh)
        for e in reg:
            cc = cn[e]
            for k in range(len(cc)):
                if cc[k] not in uv or cc[k - 1] not in uv:
                    continue
                dv = uv[cc[k]] - uv[cc[k - 1]]
                ln = float(np.linalg.norm(dv))
                dist = float(np.linalg.norm(0.5 * (uv[cc[k]] + uv[cc[k - 1]]) - c))
                if ln > 0:
                    z += ln / (1.0 + (dist / (2 * r0)) ** 2) * np.exp(4j * math.atan2(float(dv[1]), float(dv[0])))
        th = float(np.angle(z)) / 4 if abs(z) > 0 else 0.0
        e1 = np.array([math.cos(th), math.sin(th)])
    e1 = e1 / np.linalg.norm(e1)
    e2 = np.array([-e1[1], e1[0]])
    hx = float(np.max(np.abs((U - c) @ e1)))
    hy = float(np.max(np.abs((U - c) @ e2)))
    Opoly = MPath(np.asarray([uv[v] for v in outer.nodes]))
    h_out = float(np.mean([np.linalg.norm(uv[a] - uv[b]) for a, b in
                           zip(outer.nodes, list(outer.nodes[1:]) + [outer.nodes[0]], strict=True)]))
    d = max(rings * w, BOX_OUT * per / math.pi)
    least = BOX_SQUEEZE * rings * w

    def fits(a, b):
        grown = [c + (a + BOX_BAND_ROOM * h_out) * sx * e1 + (b + BOX_BAND_ROOM * h_out) * sy * e2
                 for sx, sy in ((1, -1), (1, 1), (-1, 1), (-1, -1))]
        G = np.asarray([grown[k] + (grown[(k + 1) % 4] - grown[k]) * i / 16 for k in range(4) for i in range(16)])
        ok = bool(Opoly.contains_points(G).all())
        for lp in inner:
            P = np.asarray([uv[v] for v in lp.nodes])
            ok = ok and not MPath(G).contains_points(P).any()
        return ok
    # (the box as big as fits, each way on its own: by a narrow face it grows long and narrow, its rings squeezed
    # across between the two feature lines)
    fs = [BOX_SHRINK ** k for k in range(8)]
    sizes = sorted({(d * fx, d * fy) for fx in fs for fy in fs if min(d * fx, d * fy) >= least},
                   key=lambda t: (-(min(t) / max(t) >= 0.75), -(hx + t[0]) * (hy + t[1])))
    pick = next(((dx, dy) for dx, dy in sizes if fits(hx + dx, hy + dy)), None)
    if pick is None:
        return "no box of whole rings fits round the hole inside its face"
    dx, dy = pick
    a, b = hx + dx, hy + dy
    # (M: the rim's count, made up to the box edge's share of the size outside so the band outside steps gently; a
    # multiple of 4, the rim never finer than BOX_RIM_FINE of that size; each side's count by its length)
    want = min(4 * (a + b) / max(h_out, 1e-9), per / max(BOX_RIM_FINE * h_out, 1e-9))
    M = max(8, 4 * int(round(max(n, want) / 4)) + int(m_shift))
    q1 = max(1, int(round(M / 2 * b / (a + b))))
    q2 = max(1, M // 2 - q1)
    M = 2 * (q1 + q2)
    qs = [q1, q2, q1, q2]
    corners = [c + a * e1 - b * e2, c + a * e1 + b * e2, c - a * e1 + b * e2, c - a * e1 - b * e2]
    Bx = np.asarray([corners[k] + (corners[(k + 1) % 4] - corners[k]) * i / qs[k] for k in range(4)
                     for i in range(qs[k])])
    # (the rim's new nodes: M / 4 a side, evenly by length between the rim points facing the box's corners)
    dense = np.vstack([Rc[k] + (Rc[k + 1] - Rc[k]) * f for k in range(n) for f in np.linspace(0, 1, 40,
                                                                                               endpoint=False)])
    dl = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(np.vstack([dense, dense[:1]]), axis=0), axis=1))])
    ang = np.arctan2((dense - c) @ e2, (dense - c) @ e1)
    tc = []
    for k in range(4):
        cv = corners[k] - c
        th = math.atan2(float(cv @ e2), float(cv @ e1))
        tc.append(float(dl[int(np.argmin(np.abs(np.angle(np.exp(1j * (ang - th))))))]))
    L = float(dl[-1])

    def at_len(t):
        t = t % L
        k = min(int(np.searchsorted(dl, t, side="right") - 1), len(dense) - 1)
        nxt = dense[(k + 1) % len(dense)]
        f = (t - dl[k]) / max(dl[k + 1] - dl[k], 1e-300)
        return dense[k] + f * (nxt - dense[k])
    rim_new = []
    for k in range(4):
        t0, t1 = tc[k], tc[(k + 1) % 4]
        span = (t1 - t0) % L
        if span <= 0:
            return "the rim does not run round the box's corners in turn"
        rim_new += [at_len(t0 + span * i / qs[k]) for i in range(qs[k])]
    rim_new = np.asarray(rim_new)
    h_mean = 0.5 * (per / M + float(np.mean(np.linalg.norm(np.roll(Bx, -1, axis=0) - Bx, axis=1))))
    dist = float(np.mean(np.linalg.norm(Bx - rim_new, axis=1)))
    nr = int(min(6, max(rings, round(dist / max(h_mean, 1e-9)))))
    grid = [rim_new + (Bx - rim_new) * (j / nr) for j in range(nr + 1)]
    extra_uv = np.vstack(grid)
    extra_xyz = _lift(mesh, uv, tris, extra_uv)

    def key(j, i):
        return ("ring", j * M + i % M)
    quads = [[key(j, i), key(j, i + 1), key(j + 1, i + 1), key(j + 1, i)] for j in range(nr) for i in range(M)]
    lastk = [(key(nr, i), grid[-1][i]) for i in range(M)]
    loops_uv = [[(v, uv[v]) for v in outer.nodes], lastk[::-1]] + [[(v, uv[v]) for v in lp.nodes] for lp in inner]
    got, why = _fill(mesh, cad, reg, loops_uv, uv, tris, None, extra_xyz=extra_xyz, extra_elems=(quads, ()))
    if got is None:
        return why
    out, new_ids, remap, P = got
    frozen = {v for lp in loops for v in lp.nodes} - set(rim)
    nq = sum(1 for e in new_ids if e < len(out.quads))
    band = len(new_ids) - len(quads)
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"box-in-box round the hole: a block of {nr} rings x {M} quads (the rim laid again with {M} "
                           f"divisions, was {n}; the box {2 * a:.1f} x {2 * b:.1f} mm"
                           + (", squeezed between the lines beside it" if min(dx, dy) < 0.75 * max(dx, dy) else "")
                           + "), 0 triangles in "
                           f"the block; the band out to the old mesh ({band} elements"
                           + (f", round {len(inner)} other hole(s)" if inner else "") + ") filled free: "
                           + f"{nq - len(quads)} quads, {len(new_ids) - nq} triangles")


#: the hole zone (the surroundings laid structured): an O-grid from the rim out to a four-sided loop of OLD nodes
#: running along the panel's own mesh lines, so the rings blend into the panel's rows with only the four corner lines
#: irregular. The loop stands at most ZONE_REACH element sizes past the hole
ZONE_REACH = 6
#: ... a node along one of its sides turns at most this much (degrees, laid flat); its four corners turn between these
ZONE_SIDE_TURN = 40.0
ZONE_CORNER_DEG = (50.0, 135.0)
#: ... along one side the turns one way and back add up to at most ZONE_WIGGLE, and the side bends at most
#: ZONE_SIDE_BEND in all (degrees)
ZONE_WIGGLE = 40.0
ZONE_SIDE_BEND = 60.0
#: ... the loops tried: the best this many (by their flat look) are built on the surface and measured
ZONE_BUILT = 6
#: ... the loops ranked on their own (knots, shape, room); the best this many laid out
ZONE_LAID = 12
#: ... the rim is laid again with its count from the hole: its length over ZONE_RIM_SIZE of the panel's element size,
#: a multiple of 4, at least ZONE_RIM_MIN, never fewer than ZONE_RIM_KEEP of the rim's own (a hole keeps its shape)
ZONE_RIM_SIZE = 0.6
ZONE_RIM_MIN = 8
ZONE_RIM_KEEP = 0.75
#: ... the rings take at most this share of the room between the rim and the loop (with one row more)
ZONE_RING_ROOM = 0.8
#: ... each knot (on the loop, just outside it, or a template's inside) weighs this much against a zone's look
ZONE_KNOT_COST = 0.15
#: ... a zone with fewer knots and triangles than what stands there may have quads this much worse-shaped (the
#: _cells_look badness), no more
ZONE_LOOK_SLACK = 0.4
#: ... a knot of a transition template counts this much of a stray knot when the templates are tidy - ONE aligned row
#: of 2:1 cells next to the loop, at least two rows out from the rim, rows straight on both sides (normal practice: the
#: eye reads it as rows) - and ZONE_TEMPLATE_KNOT_ROUGH when they are stacked, 3:1, or touch the rings
ZONE_TEMPLATE_KNOT = 0.15
ZONE_TEMPLATE_KNOT_ROUGH = 1.0
#: ... a loop with at most this many times the hole's own rim count sets the rim's count itself (no count change)
ZONE_SAME_RATIO = 1.5
#: ... the rim's spacing never finer than this share of the panel's element size (a loop setting the rim's count)
ZONE_RIM_FINEST = 0.15
#: ... the rows outside the rings are also tried smoothed (this many plain Laplace sweeps)
ZONE_SMOOTH = 12
#: ... each 4 nodes the loop has more or fewer than the hole's rim count weighs this much against the loop
ZONE_CHANGE_COST = 0.3
#: ... rings narrower than the rim's spacing (past a fifth, log of how much) weigh this much
ZONE_SQUEEZE_COST = 3.0
#: ... the reason given when the mesh round the hole is already cleaner than any zone (no rougher route is tried)
ZONE_ALREADY = "the mesh standing round the hole"
#: ... a loop corner where the rows outside run straight on counts as this many knots
ZONE_FALSE_CORNER = 4


#: a list to collect the hole zone's refusals in (debugging only; None: nothing kept)
ZONE_TRACE: list | None = None


def _trace(*what) -> None:
    if ZONE_TRACE is not None:
        ZONE_TRACE.append(what)


def _zone_outer(conn, S, rim_set: set[int]) -> list[int] | None:
    """S's outer edge when S is a ring of elements round the rim (its edge exactly two simple loops, one the rim):
    that loop's nodes; else None."""
    use: dict[tuple[int, int], int] = {}
    for e in S:
        c = conn[e]
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            key = (a, b) if a < b else (b, a)
            use[key] = use.get(key, 0) + 1
    adj: dict[int, list[int]] = {}
    for (a, b), n in use.items():
        if n == 1:
            adj.setdefault(a, []).append(b)
            adj.setdefault(b, []).append(a)
    if any(len(x) != 2 for x in adj.values()):
        return None
    seen: set[int] = set()
    cyc = []
    for a0 in adj:
        if a0 in seen:
            continue
        lp, prev, a = [a0], None, a0
        seen.add(a0)
        while True:
            nx = adj[a][0] if adj[a][0] != prev else adj[a][1]
            if nx == a0:
                break
            if nx in seen:
                return None
            lp.append(nx)
            seen.add(nx)
            prev, a = a, nx
        cyc.append(lp)
        if len(cyc) > 2:
            return None
    if len(cyc) != 2:
        return None
    if set(cyc[0]) == rim_set:
        return cyc[1]
    return cyc[0] if set(cyc[1]) == rim_set else None


#: ... loops walked along the mesh lines: at most this many kept
ZONE_WALKS_MAX = 600


def _zone_walks(conn, reg, uv, rim: list[int], c: np.ndarray, r_h: float, h_out: float) -> list[list[int]]:
    """Closed loops round the hole along the mesh's own lines: from a node, straight on (the straightest edge on, in
    the flat map) for a while, a left turn near a right angle, and so four times until back at the start - each side
    past the hole. Nodes in turn; the hole inside."""
    from matplotlib.path import Path as MPath
    de: dict[tuple[int, int], int] = {}
    cnt: dict[int, int] = {}
    for e in reg:
        cc = conn[e]
        for k in range(len(cc)):
            de[(cc[k], cc[(k + 1) % len(cc)])] = e
            cnt[cc[k]] = cnt.get(cc[k], 0) + 1
    # (the flat map may mirror the elements' own way round: "left" read from their turn there)
    hand = 0.0
    for e in list(reg)[:50]:
        P = np.asarray([uv[v] for v in conn[e]])
        hand += float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1]))
    hand = 1.0 if hand >= 0 else -1.0

    def fan(u, v):
        """The nodes reached from v turning left from u -> v, one element at a time (up to the area's edge)."""
        out, a = [], u
        for _ in range(cnt.get(v, 0)):
            e = de.get((a, v))
            if e is None:
                break
            cc = conn[e]
            a = cc[(cc.index(v) + 1) % len(cc)]
            if a == u:
                break
            out.append(a)
        return out

    def turn_at(u, v, w):
        d1, d2 = uv[v] - uv[u], uv[w] - uv[v]
        return hand * math.degrees(math.atan2(float(d1[0] * d2[1] - d1[1] * d2[0]), float(d1 @ d2)))

    def straight(u, v):
        """The straightest way on from u -> v (whatever v's element count: a knot on the loop is mended, as the
        zone puts two elements at each node of its loop), or None when every way bends."""
        best, bt = None, ZONE_SIDE_TURN
        for w in fan(u, v):
            t = abs(turn_at(u, v, w))
            if t <= bt:
                best, bt = w, t
        return best

    def rot(u, v, _k):
        """The left turn at v nearest a right angle (a corner), or None."""
        best, bt = None, 1e9
        for w in fan(u, v):
            t = turn_at(u, v, w)
            if ZONE_CORNER_DEG[0] <= t <= ZONE_CORNER_DEG[1] and abs(t - 90) < bt:
                best, bt = w, abs(t - 90)
        return best

    smax = int(2 * r_h / max(h_out, 1e-9) + 2 * ZONE_REACH) + 1

    def run(u, v):
        out, seen = [v], {u, v}
        while len(out) < smax:
            w = straight(u, v)
            if w is None or w in seen:
                break
            out.append(w)
            seen.add(w)
            u, v = v, w
        return out

    def ahead(p, q, d):
        """q lies past the hole seen from p along d, the hole on the left of p -> q."""
        dn = d / max(float(np.linalg.norm(d)), 1e-300)
        s = uv[q] - uv[p]
        cv = c - uv[p]
        return (float(s @ dn) > float(cv @ dn) + r_h
                and hand * float(s[0] * cv[1] - s[1] * cv[0]) > r_h * float(np.linalg.norm(s)))

    rim_set = set(rim)
    lo, hi = r_h + 0.5 * h_out, 1.5 * (r_h + (ZONE_REACH + 1) * h_out)
    starts = [v for v in cnt if v not in rim_set and lo <= float(np.linalg.norm(uv[v] - c)) <= hi]
    loops: list[list[int]] = []
    outs: dict[int, list[int]] = {}
    for a_, b_ in de:
        outs.setdefault(a_, []).append(b_)
    for p0 in starts:
        for x in outs.get(p0, []):
            d0 = uv[x] - uv[p0]
            cv = c - uv[p0]
            if hand * float(d0[0] * cv[1] - d0[1] * cv[0]) <= 0 or float(cv @ d0) <= 0:
                continue
            r0 = run(p0, x)
            for i0, b0 in enumerate(r0):
                a0 = p0 if i0 == 0 else r0[i0 - 1]
                if b0 in rim_set or not ahead(p0, b0, d0):
                    continue
                y1 = rot(a0, b0, 1)
                if y1 is None:
                    continue
                r1 = run(b0, y1)
                d1 = uv[y1] - uv[b0]
                for i1, b1 in enumerate(r1):
                    a1 = b0 if i1 == 0 else r1[i1 - 1]
                    if b1 in rim_set or not ahead(b0, b1, d1):
                        continue
                    y2 = rot(a1, b1, 1)
                    if y2 is None:
                        continue
                    r2 = run(b1, y2)
                    d2 = uv[y2] - uv[b1]
                    for i2, b2 in enumerate(r2):
                        a2 = b1 if i2 == 0 else r2[i2 - 1]
                        if b2 in rim_set or not ahead(b1, b2, d2):
                            continue
                        y3 = rot(a2, b2, 1)
                        if y3 is None:
                            continue
                        r3 = run(b2, y3)
                        if p0 not in r3:
                            continue
                        i3 = r3.index(p0)
                        a3 = b2 if i3 == 0 else r3[i3 - 1]
                        if rot(a3, p0, 1) != x:
                            continue
                        lp = [p0] + r0[:i0 + 1] + r1[:i1 + 1] + r2[:i2 + 1] + r3[:i3]
                        if (len(set(lp)) == len(lp) and not set(lp) & rim_set
                                and MPath(np.asarray([uv[v] for v in lp])).contains_point(c)):
                            loops.append(lp)
                            if len(loops) >= ZONE_WALKS_MAX:
                                return loops
    return loops


def _zone_inside(conn, reg, rim: list[int], lp: list[int]) -> list[int] | None:
    """The elements between the rim and the loop lp (flooded from the rim, never across the loop), when they make a
    ring whose edge is exactly the rim and lp; else None."""
    cut = {(min(a, b), max(a, b)) for a, b in zip(lp, lp[1:] + lp[:1], strict=True)}
    ee = _edge_elems(conn, reg)
    rim_set = set(rim)
    todo = [e for e in reg if set(conn[e]) & rim_set]
    seen: set[int] = set()
    while todo:
        e = todo.pop()
        if e in seen:
            continue
        seen.add(e)
        cc = conn[e]
        for k in range(len(cc)):
            key = (min(cc[k], cc[k - 1]), max(cc[k], cc[k - 1]))
            if key not in cut:
                todo += [f for f in ee.get(key, ()) if f not in seen]
    S = sorted(seen)
    got = _zone_outer(conn, S, rim_set)
    return S if got is not None and set(got) == set(lp) else None


#: rough loops (no clean four-sided one round the hole) kept at most this many; their corners turn at least
#: ZONE_ROUGH_TURN and lie at least an eighth of the loop apart
ZONE_ROUGH_MAX = 1500
ZONE_ROUGH_TURN = 25.0


def _rough_corners(O: np.ndarray):
    """A rough loop's four corners (flat points O in turn): (O counter-clockwise, corner indices in turn, whether O
    was turned round) - the four sharpest left turns at least an eighth of the loop apart - or None."""
    rev = 0.5 * float(np.sum(O[:, 0] * np.roll(O[:, 1], -1) - np.roll(O[:, 0], -1) * O[:, 1])) < 0
    if rev:
        O = O[::-1]
    M = len(O)
    if M < ZONE_RIM_MIN:
        return None
    # (turns read over a node and its neighbours: a staircase's steps cancel, a real corner stays)
    tu = _flat_turns(O)
    sm = tu + 0.5 * (np.roll(tu, 1) + np.roll(tu, -1))
    gap = max(1, M // 8)
    ci: list[int] = []
    for i in np.argsort(-sm):
        if sm[i] < ZONE_ROUGH_TURN:
            break
        if all(min((i - k) % M, (k - i) % M) >= gap for k in ci):
            ci.append(int(i))
        if len(ci) == 4:
            break
    if len(ci) != 4:
        return None
    return O, sorted(ci), rev


def _flat_turns(P: np.ndarray) -> np.ndarray:
    """A closed flat polygon's turn at each point (degrees, + to the left)."""
    d1 = P - np.roll(P, 1, axis=0)
    d2 = np.roll(P, -1, axis=0) - P
    return np.degrees(np.arctan2(d1[:, 0] * d2[:, 1] - d1[:, 1] * d2[:, 0], np.sum(d1 * d2, axis=1)))


#: a rim node turning more than this (degrees, laid flat) is a corner of the hole's own shape (a slot's end, a
#: polygon's corner): the rim laid again keeps a node there
RIM_SHARP_DEG = 30.0


def _rim_cut(U: np.ndarray, c: np.ndarray, aims: list[np.ndarray], counts: list[int]) -> np.ndarray | None:
    """The rim (closed flat polygon U, counter-clockwise) laid again: its corners where the directions from c to the
    aims (in turn) meet it (a sharp corner of the hole's own close by taken instead), side k cut evenly by length into
    counts[k], each other sharp corner of the hole's taking the new node nearest it; None when those points do not
    run round in turn."""
    Rc = np.vstack([U, U[:1]])
    n = len(U)
    dense = np.vstack([Rc[k] + (Rc[k + 1] - Rc[k]) * f for k in range(n) for f in np.linspace(0, 1, 40,
                                                                                               endpoint=False)])
    dl = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(np.vstack([dense, dense[:1]]), axis=0), axis=1))])
    L = float(dl[-1])
    if L <= 0:
        return None
    ang = np.arctan2(dense[:, 1] - c[1], dense[:, 0] - c[0])
    tc = []
    for a in aims:
        th = math.atan2(float(a[1] - c[1]), float(a[0] - c[0]))
        tc.append(float(dl[int(np.argmin(np.abs(np.angle(np.exp(1j * (ang - th))))))]))
    sharp = [float(dl[40 * i]) for i in np.nonzero(np.abs(_flat_turns(U)) > RIM_SHARP_DEG)[0]]
    step = L / max(sum(counts), 1)
    for k in range(len(tc)):
        near = [s for s in sharp if abs(math.remainder(s - tc[k], L)) < 0.5 * step]
        if near:
            tc[k] = min(near, key=lambda s: abs(math.remainder(s - tc[k], L)))
    spans = [(tc[(k + 1) % len(tc)] - tc[k]) % L for k in range(len(tc))]
    if min(spans) <= 0 or abs(sum(spans) - L) > 1e-6 * L:
        return None

    def at_len(t):
        t = t % L
        k = min(int(np.searchsorted(dl, t, side="right") - 1), len(dense) - 1)
        nxt = dense[(k + 1) % len(dense)]
        f = (t - dl[k]) / max(dl[k + 1] - dl[k], 1e-300)
        return dense[k] + f * (nxt - dense[k])
    ts = np.asarray([(tc[k] + spans[k] * i / counts[k]) % L for k in range(len(tc)) for i in range(counts[k])])
    fixed = {sum(counts[:k]) for k in range(len(tc))}
    for s in sharp:
        # (each sharp corner of the hole's own keeps the new node nearest it, if no zone corner took it)
        d = np.abs(np.asarray([math.remainder(x - s, L) for x in ts]))
        i = int(np.argmin(d))
        if i not in fixed and d[i] > 1e-9:
            ts[i] = s
            fixed.add(i)
    gaps = [(ts[(i + 1) % len(ts)] - ts[i]) % L for i in range(len(ts))]
    if min(gaps) <= 1e-9 * L or abs(sum(gaps) - L) > 1e-6 * L:
        return None
    return np.asarray([at_len(t) for t in ts])


def _o_zone(mesh, cad, rim: list[int], rings: int, args) -> ToolResult | str:
    """The hole zone, structured: the rim laid again, `rings` rings round it, and rows on out to a four-sided loop of
    old nodes running along the panel's own mesh lines (or the face's edge, a feature line) - one O-grid, all quads,
    the four corner lines its only irregular lines; the loop's nodes stay. Of the loops round the hole whose elements
    can be cut out whole, the one giving the best-shaped quads (none more past Nastran's limits than the elements it
    replaces). Why not, when none fits."""
    from scipy.spatial import cKDTree
    X = mesh.xyz
    conn = _conn(mesh)
    R = X[rim]
    n = len(rim)
    per3 = float(np.sum(np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1)))
    spacing = per3 / max(n, 1)
    C = np.asarray([X[c].mean(axis=0) for c in conn])
    d_rim = cKDTree(R).query(C)[0]
    rim_set = set(rim)
    r_h = per3 / (2 * math.pi)
    near = [e for e in np.nonzero(d_rim < 2 * r_h + 4 * spacing)[0].tolist() if not set(conn[e]) & rim_set]
    if not near:
        return "no elements round the hole to blend into"
    h_out = float(np.median([np.linalg.norm(X[conn[e][k]] - X[conn[e][k - 1]]) for e in near
                             for k in range(len(conn[e]))]))
    width = float(np.max(np.linalg.norm(R - R.mean(axis=0), axis=1)))
    got = _hole_area(mesh, cad, rim, 1.5 * (width + ZONE_REACH * h_out), args)
    if isinstance(got, str):
        return got
    reg = got[0]
    uv, tris = _flatten(mesh, reg)
    U = np.asarray([uv[v] for v in rim])
    if 0.5 * float(np.sum(U[:, 0] * np.roll(U[:, 1], -1) - np.roll(U[:, 0], -1) * U[:, 1])) < 0:
        rim, U = rim[::-1], U[::-1]
    per = float(np.sum(np.linalg.norm(np.roll(U, -1, axis=0) - U, axis=1)))
    c = U.mean(axis=0)
    ids = sorted(reg)
    Cuv = np.asarray([np.mean([uv[v] for v in conn[e]], axis=0) for e in ids])
    must = np.asarray([bool(set(conn[e]) & rim_set) for e in ids])
    # (the directions tried: the mesh lines round the hole, those near weighing most, then those a little further out
    # (the panel's rows), and an oblong hole's own axis)
    thetas = []
    on_rim_e = set(np.asarray(ids)[must].tolist())
    for d0 in (0.0, r_h + 1.5 * h_out, r_h + 3.0 * h_out):
        z = 0j
        for e in ids:
            if e in on_rim_e:
                continue
            cc = conn[e]
            for k in range(len(cc)):
                dv = uv[cc[k]] - uv[cc[k - 1]]
                ln = float(np.linalg.norm(dv))
                dist = float(np.linalg.norm(0.5 * (uv[cc[k]] + uv[cc[k - 1]]) - c))
                wt = ln / (1.0 + (dist / (2 * r_h)) ** 2) if d0 == 0 else ln / (1.0 + ((dist - d0) / h_out) ** 2)
                z += wt * np.exp(4j * math.atan2(float(dv[1]), float(dv[0])))
        if abs(z) > 0:
            thetas.append(float(np.angle(z)) / 4)
    _s, sv, vt = np.linalg.svd(U - c)
    if sv[0] >= 1.15 * sv[1]:
        thetas.append(math.atan2(float(vt[0][1]), float(vt[0][0])))
    th_kept: list[float] = []
    for th in thetas:
        if all(abs(math.remainder(th - t, math.pi / 2)) > math.radians(4) for t in th_kept):
            th_kept.append(th)
    # (each loop tried: the elements whose middles lie in a box round the hole (sides along a direction, each side
    # stepped out on its own by half an element), those on the rim always; kept when they make a ring whose outer edge
    # has four corners and straight sides)
    step = 0.5 * h_out
    K = 2 * ZONE_REACH
    seen: set[int] = set()
    cands = []
    rough: dict = {}

    def keep(S, lp):
        O = np.asarray([uv[v] for v in lp])
        if 0.5 * float(np.sum(O[:, 0] * np.roll(O[:, 1], -1) - np.roll(O[:, 0], -1) * O[:, 1])) < 0:
            lp, O = lp[::-1], O[::-1]
        tu = _flat_turns(O)
        ci = [i for i in range(len(lp)) if tu[i] >= ZONE_CORNER_DEG[0]]
        if (len(ci) != 4 or any(tu[i] > ZONE_CORNER_DEG[1] for i in ci)
                or any(abs(tu[i]) > ZONE_SIDE_TURN for i in range(len(lp)) if i not in ci)):
            _trace("corners", len(lp), lp)
            if len(rough) < ZONE_ROUGH_MAX and frozenset(lp) not in rough:
                rough[frozenset(lp)] = (S, lp)
            return
        M = len(lp)
        for k in range(4):
            # (a side runs on as a mesh line: it may bend one way (a fan's rows), not zigzag across the rows)
            ts = [tu[i % M] for i in range(ci[k] + 1, ci[k] + 1 + (ci[(k + 1) % 4] - ci[k] - 1) % M)]
            if ts and (sum(abs(x) for x in ts) - abs(sum(ts)) > ZONE_WIGGLE or abs(sum(ts)) > ZONE_SIDE_BEND):
                _trace("wiggle", len(lp), lp)
                if len(rough) < ZONE_ROUGH_MAX and frozenset(lp) not in rough:
                    rough[frozenset(lp)] = (S, lp)
                return
        if M < ZONE_RIM_MIN:
            return
        cands.append((S, list(lp), O, ci))
    for th in th_kept:
        e1 = np.array([math.cos(th), math.sin(th)])
        e2 = np.array([-e1[1], e1[0]])
        s, t = (Cuv - c) @ e1, (Cuv - c) @ e2
        hx, hy = float(np.max(np.abs((U - c) @ e1))), float(np.max(np.abs((U - c) @ e2)))
        lo_s = [s > -(hx + q * step) for q in range(1, K + 1)]
        hi_s = [s < hx + q * step for q in range(1, K + 1)]
        lo_t = [t > -(hy + q * step) for q in range(1, K + 1)]
        hi_t = [t < hy + q * step for q in range(1, K + 1)]
        for a in lo_s:
            for b in hi_s:
                ab = a & b
                for c_ in lo_t:
                    abc = ab & c_
                    for d in hi_t:
                        msk = (abc & d) | must
                        key = hash(np.packbits(msk).tobytes())
                        if key in seen:
                            continue
                        seen.add(key)
                        S = [ids[i] for i in np.nonzero(msk)[0]]
                        lp = _zone_outer(conn, S, rim_set)
                        if lp is not None:
                            keep(S, lp)
                        else:
                            _trace("not a ring", len(S), None)
    # (and the loops walked along the mesh lines themselves - straight on through nodes with four elements, a left
    # turn at each of four corners - so a panel whose rows curve (a fan, a flange) gives its own loops)
    done = {frozenset(x[1]) for x in cands}
    for lp in _zone_walks(conn, reg, uv, rim, c, r_h, h_out):
        if frozenset(lp) in done:
            continue
        done.add(frozenset(lp))
        S = _zone_inside(conn, reg, rim, lp)
        if S is not None:
            keep(S, lp)
        else:
            _trace("walk not a ring", len(lp), lp)
    if not cands:
        # (no clean loop: a free-meshed area round the hole. The rough loops - the edges of whole rings of elements
        # round it - with their four sharpest turns, well apart, as corners: the grid's strips take their unevenness)
        for S, lp in rough.values():
            got = _rough_corners(np.asarray([uv[v] for v in lp]))
            if got is not None:
                O, ci, rev = got
                cands.append((S, list(lp[::-1]) if rev else list(lp), O, ci))
    if not cands:
        return ("no four-sided loop of the panel's mesh lines runs round the hole within "
                f"{ZONE_REACH} elements (with the hole's elements whole inside it)")
    # (each laid out flat: the rim cut to the loop's sides, ring and row counts tried; the best look first)
    looks: list[tuple] = []
    pre: list[tuple] = []
    ne_all = _node_elems(conn)
    ee_all = _edge_elems(conn)
    free_nodes = {v for (a, b), es in ee_all.items() if len(es) == 1 for v in (a, b)}
    # (the rim's count comes from the hole - its length over the size wanted at the rim, a multiple of 4, never fewer
    # than the rim had less a quarter - never from the loop's count; the rows next to the loop take the change. The
    # rings want about the rim's spacing each, and half a panel element more for a row out)
    m0 = max(ZONE_RIM_MIN, 4 * math.ceil(ZONE_RIM_KEEP * n / 4))
    mt = max(m0, 4 * int(round(per / (ZONE_RIM_SIZE * h_out) / 4)))
    cap = max(mt + 4, int(per / (ZONE_RIM_FINEST * h_out)))
    if args.get("rim_count"):
        # (a rim count asked - a mark's size at the hole: kept within a step of it)
        mt = max(ZONE_RIM_MIN, int(args["rim_count"]))
        m0, cap = max(ZONE_RIM_MIN, mt - 4), mt + 4
    need = rings * per / mt + 0.5 * h_out
    for S, lp, O, ci in cands:
        M = len(lp)
        # (knots the zone leaves on its loop: each loop node gets two zone elements, so a node keeps four round it
        # when two lie outside; a corner five)
        Sset = set(S)
        cset = {lp[i] for i in ci}
        # (a loop side lying on a free edge leaves no knot there: nothing stands outside it)
        lknots = sum(1 for v in lp if v not in free_nodes
                     and sum(1 for e in ne_all[v] if e not in Sset) + 2 != (5 if v in cset else 4))
        lk_on = lknots
        # (a corner where the rows outside run straight on - not a corner of the panel's own grid - makes a star:
        # weighs much more)
        lknots += ZONE_FALSE_CORNER * sum(1 for v in cset if sum(1 for e in ne_all[v] if e not in Sset) < 3
                                          and v not in free_nodes)
        # (and those left just outside it: a clean ring with a knotty band round it is no good)
        lpset = set(lp)
        nxt = {w for v in lp for e in ne_all[v] if e not in Sset for w in conn[e]} - lpset
        n_nxt = sum(1 for w in nxt if w not in free_nodes and len(ne_all[w]) != 4)
        lknots += n_nxt
        # (laid as a grid, each loop node gets two elements inside it, a corner one)
        lkg = sum(1 for v in lp if v not in free_nodes
                  and sum(1 for e in ne_all[v] if e not in Sset) + (1 if v in cset else 2) != 4)
        lp = lp[ci[0]:] + lp[:ci[0]]
        O = np.vstack([O[ci[0]:], O[:ci[0]]])
        cj = [(i - ci[0]) % M for i in ci]
        counts = [(cj[(k + 1) % 4] - cj[k]) % M for k in range(4)]
        # (and a loop lopsided round the hole - one side much longer than the one facing it - or with corners far
        # from square - a diamond round the hole makes a star)
        lop = abs(math.log(counts[0] / counts[2])) + abs(math.log(counts[1] / counts[3]))
        sq = float(np.sum(np.abs(_flat_turns(O)[cj] - 90.0))) / 90.0
        # (a long thin loop - squeezed against the hole on two sides - and room: the loop's nearest stretch to the
        # hole against the rings asked and a row more, at the panel's size)
        asp = abs(math.log((counts[0] + counts[2]) / (counts[1] + counts[3])))
        room = float(np.quantile(cKDTree(U).query(O)[0], 0.1))
        tight = max(0.0, need - room) / max(h_out, 1e-9)
        # (and the count change the rows must take: none when the loop sets the rim's count, one tidy 2:1 row nearly
        # free, a rougher change in full)
        change = ZONE_CHANGE_COST / 4 * min(w_ for _m, w_ in _zone_rims(counts, mt, m0, cap))
        _trace("cand", M, None, list(counts), lk_on)
        # (as a grid: the loop's count does not matter, nor where the hole sits in it; its corners and knots do)
        tight_g = max(0.0, rings * per / mt + 2.0 * h_out - room) / max(h_out, 1e-9)
        extra_g = 0.02 * len(S) / M + ZONE_KNOT_COST * (lkg + n_nxt) + 0.5 * sq + 0.3 * asp + tight_g
        pre.append((0.02 * len(S) / M + ZONE_KNOT_COST * lknots + 0.2 * lop + 0.5 * sq + 0.8 * asp + tight + change,
                    lk_on, S, lp, O, cj, counts, extra_g, lkg))
    # (the loops are ranked on their own first, the best few laid out - as an O-grid out to the loop, and as a grid
    # through it with the hole boxed in)
    pre.sort(key=lambda t: t[0])
    for _ex, _lk, S, lp, O, cj, counts, extra_g, lkg in sorted(pre, key=lambda t: t[7])[:ZONE_LAID]:
        old = _zone_old_look(conn, ne_all, S, lp, uv, free_nodes)
        for got in _zone_grid(U, c, O, cj, counts, lp, uv, rings, h_out, m0, cap, mt):
            looks.append((got[0] + extra_g, got[4]["flaws"] + lkg, old, S, lp, got))
    for extra, lk_on, S, lp, O, cj, counts, _eg, _lg in pre[:ZONE_LAID]:
        M = len(lp)
        # (rim counts tried: the loop's own when near the hole's - one O-grid, no count change - half the loop's -
        # one tidy 2:1 row next to it - and the hole's own and a step finer; the look decides)
        for ms, _w in _zone_rims(counts, mt, m0, cap):
            got = _zone_layout(U, c, O, cj, counts, lp, uv, rings, ms, h_out)
            if got is not None:
                old = _zone_old_look(conn, ne_all, S, lp, uv, free_nodes)
                # (its flaws: the template knots, triangles, those left on the loop, and its four corners)
                looks.append((got[0] + extra, got[4]["flaws"] + lk_on + 4, old, S, lp, got))
    if not looks:
        return "every loop round the hole folds a quad when the rings are laid to it"
    looks.sort(key=lambda t: t[0])
    return _zone_build(mesh, cad, uv, tris, looks, rings, n)


#: holes closer than this many element sizes (rim to rim) are laid in one zone: a group
ZONE_GROUP_GAP = 3.0
#: ... at most this many holes in one group
ZONE_GROUP_MAX = 3


def _hole_group(mesh: ShellMesh, rim: list[int]) -> list[list[int]]:
    """The other holes close to this one (rim to rim under ZONE_GROUP_GAP element sizes, each no bigger round than
    four times this one and the panel's elements): their rims, nearest first; [] when none."""
    from scipy.spatial import cKDTree
    conn = _conn(mesh)
    X = mesh.xyz
    R = X[rim]
    h = float(np.median([np.linalg.norm(X[conn[e][k]] - X[conn[e][k - 1]]) for e in range(min(len(conn), 3000))
                         for k in range(len(conn[e]))]))
    per = float(np.sum(np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1)))
    tree = cKDTree(R)
    out = []
    rs = set(rim)
    for lp in _loops(conn, frozenset(range(len(conn)))):
        if set(lp) & rs or len(lp) < 4:
            continue
        P = X[lp]
        p2 = float(np.sum(np.linalg.norm(np.roll(P, -1, axis=0) - P, axis=1)))
        if p2 > 4 * per + 8 * h:
            continue                                    # (a panel's own edge, not a hole)
        d = float(tree.query(P)[0].min())
        if d < ZONE_GROUP_GAP * h:
            out.append((d, list(lp)))
    return [lp for _d, lp in sorted(out, key=lambda t: t[0])]


def _zone_outer_multi(conn, S, rim_sets: list[set[int]]) -> list[int] | None:
    """S's outer edge when S is the area round several holes (its edge exactly the rims and one loop more): that
    loop's nodes; else None."""
    use: dict[tuple[int, int], int] = {}
    for e in S:
        c = conn[e]
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            key = (a, b) if a < b else (b, a)
            use[key] = use.get(key, 0) + 1
    adj: dict[int, list[int]] = {}
    for (a, b), n in use.items():
        if n == 1:
            adj.setdefault(a, []).append(b)
            adj.setdefault(b, []).append(a)
    if any(len(x) != 2 for x in adj.values()):
        return None
    seen: set[int] = set()
    cyc = []
    for a0 in adj:
        if a0 in seen:
            continue
        lp, prev, a = [a0], None, a0
        seen.add(a0)
        while True:
            nx = adj[a][0] if adj[a][0] != prev else adj[a][1]
            if nx == a0:
                break
            if nx in seen:
                return None
            lp.append(nx)
            seen.add(nx)
            prev, a = a, nx
        cyc.append(lp)
    if len(cyc) != len(rim_sets) + 1:
        return None
    rest = [cy for cy in cyc if set(cy) not in rim_sets]
    return rest[0] if len(rest) == 1 else None


def _strict_corners(O: np.ndarray):
    """A loop's four corners when it is four-sided along mesh lines (as the single-hole zone's test): (O
    counter-clockwise, corner indices, whether turned round) or None."""
    rev = 0.5 * float(np.sum(O[:, 0] * np.roll(O[:, 1], -1) - np.roll(O[:, 0], -1) * O[:, 1])) < 0
    if rev:
        O = O[::-1]
    tu = _flat_turns(O)
    M = len(O)
    ci = [i for i in range(M) if tu[i] >= ZONE_CORNER_DEG[0]]
    if (len(ci) != 4 or any(tu[i] > ZONE_CORNER_DEG[1] for i in ci)
            or any(abs(tu[i]) > ZONE_SIDE_TURN for i in range(M) if i not in ci)):
        return None
    for k in range(4):
        ts = [tu[i % M] for i in range(ci[k] + 1, ci[k] + 1 + (ci[(k + 1) % 4] - ci[k] - 1) % M)]
        if ts and (sum(abs(x) for x in ts) - abs(sum(ts)) > ZONE_WIGGLE or abs(sum(ts)) > ZONE_SIDE_BEND):
            return None
    return O, ci, rev


def _o_zone_group(mesh, cad, rims: list[list[int]], rings: int, args) -> ToolResult | str:
    """Holes close together laid in ONE zone: the panel's rows laid straight through a four-sided loop round them all
    (a grid, as the single hole's), each hole in its own box of it - side by side, a side shared when they are that
    close - with its own O-grid. Why not, when no loop round them all holds."""
    from scipy.spatial import cKDTree
    X = mesh.xyz
    conn = _conn(mesh)
    rim_sets = [set(r) for r in rims]
    allR = np.vstack([X[r] for r in rims])
    C = np.asarray([X[k].mean(axis=0) for k in conn])
    d_all = cKDTree(allR).query(C)[0]
    near = [e for e in np.nonzero(d_all < 6.0 * float(np.max(np.linalg.norm(allR - allR.mean(axis=0), axis=1))))[0]
            if not any(set(conn[e]) & rs for rs in rim_sets)]
    if not near:
        return "no elements round the holes to blend into"
    h_out = float(np.median([np.linalg.norm(X[conn[e][k]] - X[conn[e][k - 1]]) for e in near[:3000]
                             for k in range(len(conn[e]))]))
    width = float(np.max(np.linalg.norm(allR - X[rims[0]].mean(axis=0), axis=1)))
    got = _hole_area(mesh, cad, rims[0], width + ZONE_REACH * h_out, args)
    if isinstance(got, str):
        return got
    reg = got[0]
    bl = [set(lp.nodes) for lp in _region_boundary(mesh, reg)]
    if not all(rs in bl for rs in rim_sets):
        return "the holes close by are not whole inside the area round the hole"
    uv, tris = _flatten(mesh, reg)
    Us, cs, m0s, mts, pers = [], [], [], [], []
    for r in rims:
        U = np.asarray([uv[v] for v in r])
        if 0.5 * float(np.sum(U[:, 0] * np.roll(U[:, 1], -1) - np.roll(U[:, 0], -1) * U[:, 1])) < 0:
            U = U[::-1]
        per = float(np.sum(np.linalg.norm(np.roll(U, -1, axis=0) - U, axis=1)))
        m0 = max(ZONE_RIM_MIN, 4 * math.ceil(ZONE_RIM_KEEP * len(r) / 4))
        Us.append(U)
        cs.append(U.mean(axis=0))
        m0s.append(m0)
        mts.append(max(m0, 4 * int(round(per / (ZONE_RIM_SIZE * h_out) / 4))))
        pers.append(per)
    allU = np.vstack(Us)
    cg = allU.mean(axis=0)
    ids = sorted(reg)
    Cuv = np.asarray([np.mean([uv[v] for v in conn[e]], axis=0) for e in ids])
    must = np.asarray([any(set(conn[e]) & rs for rs in rim_sets) for e in ids])
    # (the directions tried: the line through the holes and the mesh lines round them)
    thetas = []
    if len(cs) > 1:
        dv = cs[1] - cs[0]
        thetas.append(math.atan2(float(dv[1]), float(dv[0])))
    z = 0j
    r_g = max(float(np.max(np.linalg.norm(allU - cg, axis=1))), 1e-9)
    for e, inside in zip(ids, must, strict=True):
        if inside:
            continue
        cc = conn[e]
        for k in range(len(cc)):
            dv = uv[cc[k]] - uv[cc[k - 1]]
            ln = float(np.linalg.norm(dv))
            dist = float(np.linalg.norm(0.5 * (uv[cc[k]] + uv[cc[k - 1]]) - cg))
            z += ln / (1.0 + (dist / (2 * r_g)) ** 2) * np.exp(4j * math.atan2(float(dv[1]), float(dv[0])))
    if abs(z) > 0:
        thetas.append(float(np.angle(z)) / 4)
    th_kept: list[float] = []
    for th in thetas:
        if all(abs(math.remainder(th - t, math.pi / 2)) > math.radians(4) for t in th_kept):
            th_kept.append(th)
    step = 0.5 * h_out
    K = 2 * ZONE_REACH
    seen: set[int] = set()
    cands = []
    for th in th_kept:
        e1 = np.array([math.cos(th), math.sin(th)])
        e2 = np.array([-e1[1], e1[0]])
        s_, t_ = (Cuv - cg) @ e1, (Cuv - cg) @ e2
        lo_x, hi_x = float(np.min((allU - cg) @ e1)), float(np.max((allU - cg) @ e1))
        lo_y, hi_y = float(np.min((allU - cg) @ e2)), float(np.max((allU - cg) @ e2))
        for qa in range(1, K + 1):
            for qb in range(1, K + 1):
                ab = (s_ > lo_x - qa * step) & (s_ < hi_x + qb * step)
                for qc in range(1, K + 1):
                    abc = ab & (t_ > lo_y - qc * step)
                    for qd in range(1, K + 1):
                        msk = (abc & (t_ < hi_y + qd * step)) | must
                        key = hash(np.packbits(msk).tobytes())
                        if key in seen:
                            continue
                        seen.add(key)
                        S = [ids[i] for i in np.nonzero(msk)[0]]
                        lp = _zone_outer_multi(conn, S, rim_sets)
                        if lp is None:
                            continue
                        got = _strict_corners(np.asarray([uv[v] for v in lp]))
                        if got is not None:
                            O, ci, rev = got
                            cands.append((S, list(lp[::-1]) if rev else list(lp), O, ci))
    if not cands:
        return ("no four-sided loop of the panel's mesh lines runs round the holes within "
                f"{ZONE_REACH} elements")
    ne_all = _node_elems(conn)
    ee_all = _edge_elems(conn)
    free_nodes = {v for (a, b), es in ee_all.items() if len(es) == 1 for v in (a, b)}
    pre = []
    for S, lp, O, ci in cands:
        M = len(lp)
        Sset = set(S)
        cset = {lp[i] for i in ci}
        lkg = sum(1 for v in lp if v not in free_nodes
                  and sum(1 for e in ne_all[v] if e not in Sset) + (1 if v in cset else 2) != 4)
        nxt = {w for v in lp for e in ne_all[v] if e not in Sset for w in conn[e]} - set(lp)
        n_nxt = sum(1 for w in nxt if w not in free_nodes and len(ne_all[w]) != 4)
        lp = lp[ci[0]:] + lp[:ci[0]]
        O = np.vstack([O[ci[0]:], O[:ci[0]]])
        cj = [(i - ci[0]) % M for i in ci]
        counts = [(cj[(k + 1) % 4] - cj[k]) % M for k in range(4)]
        sq = float(np.sum(np.abs(_flat_turns(O)[cj] - 90.0))) / 90.0
        asp = abs(math.log((counts[0] + counts[2]) / (counts[1] + counts[3])))
        room = float(np.quantile(cKDTree(allU).query(O)[0], 0.1))
        tight = max(0.0, rings * max(pers) / mts[0] + 2.0 * h_out - room) / max(h_out, 1e-9)
        pre.append((0.02 * len(S) / M + ZONE_KNOT_COST * (lkg + n_nxt) + 0.5 * sq + 0.3 * asp + tight, lkg, S, lp,
                    O, cj, counts))
    pre.sort(key=lambda t: t[0])
    looks = []
    for extra_g, lkg, S, lp, O, cj, counts in pre[:ZONE_LAID]:
        old = _zone_old_look(conn, ne_all, S, lp, uv, free_nodes)
        cap = max(mts[0] + 4, int(pers[0] / (ZONE_RIM_FINEST * h_out)))
        others = [(Us[k], cs[k], m0s[k], mts[k]) for k in range(1, len(rims))]
        for got in _zone_grid(Us[0], cs[0], O, cj, counts, lp, uv, rings, h_out, m0s[0], cap, mts[0], others=others):
            looks.append((got[0] + extra_g, got[4]["flaws"] + lkg, old, S, lp, got))
    if not looks:
        return "no grid round the holes holds their boxes"
    looks.sort(key=lambda t: t[0])
    return _zone_build(mesh, cad, uv, tris, looks, rings, len(rims[0]))


def _cells_look(P: np.ndarray) -> float:
    """Flat quads (k, 4, 2): their corners off square and their stretch (mean and worst), as one badness; inf when
    one folds or nearly so."""
    if not len(P):
        return 0.0
    nxt = np.roll(P, -1, axis=1) - P
    prv = np.roll(P, 1, axis=1) - P
    cr = nxt[..., 0] * prv[..., 1] - nxt[..., 1] * prv[..., 0]
    ln = np.linalg.norm(nxt, axis=-1)
    if float(ln.min()) <= 0:
        return math.inf
    sn = cr / np.maximum(ln * np.linalg.norm(prv, axis=-1), 1e-300)
    sn = sn * np.where(sn.sum(axis=-1) >= 0, 1.0, -1.0)[:, None]          # (each quad read its own way round)
    if float(sn.min()) <= 0.05:
        return math.inf
    dev = np.abs(np.degrees(np.arctan2(np.abs(cr), np.sum(nxt * prv, axis=-1))) - 90.0).max(axis=-1)
    st = np.log(ln.max(axis=-1) / ln.min(axis=-1))
    return float(dev.mean() / 90 + 0.5 * dev.max() / 90 + 0.3 * st.mean() + 0.1 * st.max())


def _rim_split(counts: list[int], Mr: int) -> list[int] | None:
    """The rim's count Mr shared out over the loop's four sides (by their counts), each share with the side's parity
    (so the rows next to the loop take the change with all-quad templates) and never more than the side."""
    M = sum(counts)
    out = []
    for nk in counts:
        raw = Mr * nk / M
        opts = [x for x in range(1, nk + 1) if (nk - x) % 2 == 0]
        if not opts:
            return None
        out.append(min(opts, key=lambda x: (abs(x - raw), x)))
    return out


def _zone_rims(counts: list[int], mt: int, m0: int, cap: int) -> list[tuple[list[int] | int, float]]:
    """The rim counts tried for a loop (its four sides' counts), each with the template knots it costs (tidy ones
    weighed low): the loop's own - one O-grid, no count change - when within ZONE_SAME_RATIO of the hole's count mt;
    about half the loop's a side - one tidy row of 2:1 cells next to the loop; and the hole's own (and a step finer)
    shared out, whatever change that leaves. Never under m0 nor over cap (the rim's finest)."""
    M = sum(counts)
    out: list[tuple[list[int] | int, float]] = []
    if m0 <= M <= min(cap, ZONE_SAME_RATIO * mt):
        out.append((list(counts), 0.0))
    half = []
    for nk in counts:
        x = (nk + 1) // 2
        half.append(x + (nk - x) % 2)
    if half != list(counts) and m0 <= sum(half) <= cap:
        out.append((half, ZONE_TEMPLATE_KNOT * (M - sum(half))))
    for x in (mt, mt + 4):
        if x <= M and x not in {sum(o[0]) for o in out if isinstance(o[0], list)}:
            out.append((x, ZONE_TEMPLATE_KNOT_ROUGH * (M - x)))
    if not out:
        out.append((mt, ZONE_TEMPLATE_KNOT_ROUGH * abs(M - mt)))
    return out


def _zone_layout(U, c, O, cj, counts, lp, uv, rings: int, Mr, h_out: float):
    """The zone laid flat round one loop: the rim cut into Mr (shared over the loop's sides), `rings` rings offset
    from it about as wide as the rim's spacing (near-square; narrower only where the loop is close), then four
    blocks from the last ring's sides out to the loop's sides between the corner lines, laid as rows whose rows next
    to the loop take the count change (2:1 / 3:1 templates). Of the row counts tried, the best look:
    (badness, pts (flat new points), quads, trias (keys: ("ring", i) a new point, an int a loop node), info) or None.
    Badness: the rings' squareness first, then the quads' look, knots, triangles, cells past Nastran's limits."""
    from scipy.spatial import cKDTree
    M = len(O)
    m = list(Mr) if isinstance(Mr, list | tuple) else _rim_split(counts, Mr)
    if m is None:
        return None
    A = _rim_cut(U, c, [O[i] for i in cj], m)
    if A is None:
        return None
    Mr = sum(m)
    tp, tn = A - np.roll(A, 1, axis=0), np.roll(A, -1, axis=0) - A
    na = np.stack([tp[:, 1], -tp[:, 0]], axis=1) / np.maximum(np.linalg.norm(tp, axis=1), 1e-300)[:, None]
    nb = np.stack([tn[:, 1], -tn[:, 0]], axis=1) / np.maximum(np.linalg.norm(tn, axis=1), 1e-300)[:, None]
    nm = na + nb
    nm = nm / np.maximum(np.linalg.norm(nm, axis=1), 1e-300)[:, None]
    nrm = nm / np.maximum(np.sum(nm * na, axis=1), 0.5)[:, None]
    w0 = float(np.mean(np.linalg.norm(tn, axis=1)))
    dense = np.vstack([O[k] + (O[(k + 1) % M] - O[k]) * f for k in range(M) for f in np.linspace(0, 1, 8,
                                                                                              endpoint=False)])
    room = cKDTree(dense).query(A)[0]
    # (the rings: as wide as the rim's spacing, squeezed only where the loop leaves less than room for them and one
    # row more)
    wi = np.minimum(w0, ZONE_RING_ROOM * room / (rings + 1))
    wi = np.minimum.reduce([np.roll(wi, s) for s in (-1, 0, 1)])
    pts = list(A)
    for j in range(1, rings + 1):
        pts += list(A + (j * wi)[:, None] * nrm)

    def rk(j, i):
        return ("ring", j * Mr + i % Mr)
    ring_q = [[rk(j, i), rk(j + 1, i), rk(j + 1, i + 1), rk(j, i + 1)] for j in range(rings) for i in range(Mr)]
    Wl = np.asarray(pts[rings * Mr:(rings + 1) * Mr])
    ic = [int(x) for x in np.concatenate([[0], np.cumsum(m)[:-1]])]

    def at(key):
        return pts[key[1]] if isinstance(key, tuple) else uv[key]
    n_fix = len(pts)
    depth = float(np.median([np.linalg.norm(O[cj[k]] - Wl[ic[k]]) for k in range(4)])) / math.sqrt(2)
    wl = float(np.mean(wi))
    # (rings squeezed well under the rim's spacing are thin slivers, not the near-square rings wanted: weighs much)
    squeeze = ZONE_SQUEEZE_COST * max(0.0, math.log(w0 / max(float(np.min(wi)), 1e-9)) - 0.2)
    base = max(1, int(round(depth / max(0.5 * (wl + h_out), 1e-9))))
    best = None
    for nr2 in sorted({max(1, base - 1), base, base + 1}):
        del pts[n_fix:]
        # (the corner lines: from the last ring's corner to the loop's, the rows growing by one ratio from the
        # rings' width towards the panel's size)
        q = (h_out / max(wl, 1e-9)) ** (1.0 / max(nr2 - 1, 1)) if nr2 > 1 else 1.0
        sz = q ** np.arange(nr2)
        f = np.concatenate([[0.0], np.cumsum(sz)]) / float(np.sum(sz))
        cl = []
        for k in range(4):
            a, b = Wl[ic[k]], O[cj[k]]
            keys = [rk(rings, ic[k])]
            for t in f[1:-1]:
                pts.append(a + (b - a) * t)
                keys.append(("ring", len(pts) - 1))
            cl.append(keys + [lp[cj[k]]])
        quads, trias = list(ring_q), []
        ok = True
        # (tidy templates: in each block at most ONE transition row, 2:1 cells only, next to the loop, at least two
        # rows out from the rim)
        tidy = True
        for k in range(4):
            inner = [rk(rings, ic[k] + t) for t in range(m[k] + 1)]
            outer = [lp[(cj[k] + t) % M] for t in range(counts[k] + 1)]
            got = _lay_best([inner, cl[(k + 1) % 4], outer[::-1], cl[k][::-1]], at, pts, split=False)
            if isinstance(got, str):
                ok = False
                break
            quads += got[0]
            trias += got[1]
            gi = got[2]
            if gi["transition_rows"] and (gi["transition_rows"] > 1 or gi["cells"]["31"] or gi["cells"]["21"]
                                          or m[k] > counts[k] or rings + nr2 - 1 < 2):
                tidy = False
        if not ok:
            continue
        kw = ZONE_TEMPLATE_KNOT if tidy else ZONE_TEMPLATE_KNOT_ROUGH
        # (knots inside the zone: new points without four cells round them)
        cnt: dict = {}
        for cc in quads + trias:
            for x in cc:
                cnt[x] = cnt.get(x, 0) + 1
        kn = sum(1 for x, v in cnt.items() if isinstance(x, tuple) and x[1] >= Mr and v != 4)
        # (laid as built, and with the rows outside the rings smoothed - the corner cells of an O-grid open up)
        for P in (list(pts), _zone_smooth(pts, quads + trias, n_fix, uv)):
            def at2(key, P=P):
                return P[key[1]] if isinstance(key, tuple) else uv[key]
            rl = _cells_look(np.asarray([[at2(x) for x in qq] for qq in ring_q]))
            al = _cells_look(np.asarray([[at2(x) for x in qq] for qq in quads]))
            if not math.isfinite(rl + al):
                continue
            past = _flat_past(at2, quads, trias)
            bad = (2.0 * rl + al + kw * kn + 1.0 * len(trias) + 1.0 * past + 0.02 * len(quads) / M
                   + squeeze)
            if best is None or bad < best[0]:
                best = (bad, P, quads, trias, {"rim": Mr, "rings": rings, "rows": nr2, "sides": m,
                                               "knots": kn, "ring_width": wl, "look": al, "tidy": tidy,
                                               "flaws": kw * kn + len(trias) + past})
    return best


#: the hole zone as a GRID (the reference look): the panel's rows run straight on through the loop as a mapped grid
#: (when the loop's opposite sides differ, one row along the loop takes the change with 2:1 cells first), the hole set
#: in a small box of that grid - at most ZONE_BOX_MAX cells a side - with an O-grid from the rim out to the box; only the
#: box's four corner lines turn. The best ZONE_BOXES boxes a loop laid
ZONE_BOX_MAX = 8
ZONE_BOXES = 4
#: ... (a group of holes in one zone: this many boxes a hole, every way of setting them side by side tried)
ZONE_GROUP_BOXES = 3
#: ... a box whose count (the rim's) is far from the hole's own weighs this much a factor e
ZONE_BOX_RIM_COST = 2.0
#: ... each strip (a row along a loop side taking its count change) weighs this much; its 2:1 cells crowded past this
#: share (two side by side: six elements round a node) much more
ZONE_STRIP_COST = 0.3
#: ... a box leaves the hole at least this share of (rings + 1) rim spacings of room (the rings squeezed to fit, as by
#: a feature line or a free edge the box's side lies on)
ZONE_BOX_ROOM = 0.3
ZONE_STRIP_CROWD = 0.6
#: ... and each triangle an odd change forces this much
ZONE_STRIP_TRIA = 3.0


def _strip_plan(a: list[int]) -> tuple[list[int], int, int] | None:
    """Which of a loop's four sides (counts a) get a strip - one row along the side taking its count change to the
    grid's - and the grid's counts (nb, nc): a side with no strip lends its nodes to the grid (less a node at each end
    where the side next to it has a strip). Fewest strips, their 2:1 cells least crowded; None when no plan fits."""
    import itertools
    best = None
    for e in itertools.product((0, 1), repeat=4):
        ns, crowd, ok, odd = [], 0.0, True, 0
        for p, q, o1, o2 in ((0, 2, 1, 3), (1, 3, 0, 2)):
            off = e[o1] + e[o2]
            fixed = {a[k] - off for k in (p, q) if not e[k]}
            strips = [a[k] for k in (p, q) if e[k]]
            if len(fixed) > 1:
                ok = False
                break
            opts = sorted(fixed) if fixed else range(2, 2 * min(strips) + 1)
            opts = [x for x in opts if x >= 2 and all(s_ <= 2 * x and x <= 2 * s_ for s_ in strips)]
            if not opts:
                ok = False
                break
            # (an odd change on a strip forces one triangle there: a free-meshed loop of odd count has no other way)
            x = min(opts, key=lambda x: (sum((s_ - x) % 2 for s_ in strips),
                                         max([abs(s_ - x) / min(s_, x) for s_ in strips] + [0.0])))
            ns.append(x)
            odd += sum((s_ - x) % 2 for s_ in strips)
            crowd = max([crowd] + [abs(s_ - x) / min(s_, x) for s_ in strips])
        if not ok:
            continue
        cost = (sum(e) * ZONE_STRIP_COST + crowd + (2.0 if crowd > ZONE_STRIP_CROWD else 0.0)
                + ZONE_STRIP_TRIA * odd)
        if best is None or cost < best[0]:
            best = (cost, list(e), ns[0], ns[1])
    return None if best is None else best[1:]


def _strip_count(p: int, q: int) -> int | None:
    """The count a pair of opposite loop sides (p, q elements) are both taken to in one row of 2:1 cells (each way: the
    finer side may be the loop's or the grid's), of the same parity as both: the one whose 2:1 cells lie least crowded
    on either side (two 2:1 cells side by side leave a node with six elements round it, its corners past Nastran's
    angle limits); None when there is none."""
    opts = [x for x in range(1, 2 * min(p, q) + 1)
            if (p - x) % 2 == 0 and (q - x) % 2 == 0 and 2 * x >= max(p, q)]
    if not opts:
        return None
    return min(opts, key=lambda x: (max(abs(p - x) / min(p, x), abs(q - x) / min(q, x)), abs(x - 0.5 * (p + q))))


def _quad_worst(P: np.ndarray) -> float:
    """Flat quads (k, 4, 2): the worst corner's distance from a right angle (degrees); 180 when one folds."""
    if not len(P):
        return 0.0
    nxt = np.roll(P, -1, axis=1) - P
    prv = np.roll(P, 1, axis=1) - P
    cr = nxt[..., 0] * prv[..., 1] - nxt[..., 1] * prv[..., 0]
    sg = np.where(cr.sum(axis=-1) >= 0, 1.0, -1.0)[:, None]
    if float((cr * sg).min()) <= 0:
        return 180.0
    return float(np.abs(np.degrees(np.arctan2(np.abs(cr), np.sum(nxt * prv, axis=-1))) - 90.0).max())


def _strip_lay(sides, at, pts: list):
    """The one row along a zone's loop (sides as _lay_rows, one row across): of the one-row 2:1 layouts, the one whose
    worst corner is nearest square (a template's corners sit close to Nastran's angle limits; the surface bends them
    further). Its new points appended to pts; (quads, trias, info) or None."""
    n0 = len(pts)
    best = None
    for t_min, lim, mid, sp in ROW_LAYOUTS:
        if t_min != 1:
            continue
        del pts[n0:]
        got = _lay_rows(sides, at, pts, t_min, lim, mid, sp)
        if isinstance(got, str):
            continue
        if not got[2]["transition_rows"]:
            return got

        def at2(k):
            return pts[k[1]] if isinstance(k, tuple) else at(k)
        w = _quad_worst(np.asarray([[at2(x) for x in q] for q in got[0]], dtype=float)) + 100.0 * len(got[1])
        if best is None or w < best[0]:
            best = (w, list(pts[n0:]), got)
    del pts[n0:]
    if best is None:
        return None
    pts.extend(best[1])
    return best[2]


def _zone_grid(U, c, O, cj, counts, lp, uv, rings: int, h_out: float, m0: int, cap: int, mt: int,
               others=()) -> list:
    """The zone laid as a grid round one loop (O flat, counter-clockwise, its corners at cj, sides counts): rows
    straight through, the hole in a box of the grid with an O-grid inside it (rim count = the box's), the loop's count
    change (if any) in one row along it. The best few boxes: [(badness, pts, quads, trias, info)] as _zone_layout."""
    from collections import ChainMap

    from matplotlib.path import Path as MPath
    M = len(O)
    six = [[(cj[k] + t) % M for t in range(counts[k] + 1)] for k in range(4)]
    a = list(counts)
    plan = _strip_plan(a)
    if plan is None:
        _trace("grid", "no plan", a)
        return []
    e, nb, nc = plan
    strip = any(e)
    B, R, T, L = O[six[0]], O[six[1]], O[six[2]][::-1], O[six[3]][::-1]
    sb, sr, st, sl = _arc(B), _arc(R), _arc(T), _arc(L)

    def phi(s, r):
        return ((1 - r) * _along(B, sb, s) + r * _along(T, st, s) + (1 - s) * _along(L, sl, r) + s * _along(R, sr, r)
                - ((1 - s) * (1 - r) * B[0] + s * (1 - r) * B[-1] + s * r * T[-1] + (1 - s) * r * T[0]))
    # (a side with a strip: the grid stands a row's width in from it, the row taking the side's count change)
    h_loc = float(np.mean(np.linalg.norm(np.roll(O, -1, axis=0) - O, axis=1)))
    lb = 0.5 * (float(np.sum(np.linalg.norm(np.diff(B, axis=0), axis=1)))
                + float(np.sum(np.linalg.norm(np.diff(T, axis=0), axis=1))))
    lr = 0.5 * (float(np.sum(np.linalg.norm(np.diff(L, axis=0), axis=1)))
                + float(np.sum(np.linalg.norm(np.diff(R, axis=0), axis=1))))
    ds, dr = min(0.3, h_loc / max(lb, 1e-9)), min(0.3, h_loc / max(lr, 1e-9))
    s_lo, s_hi, r_lo, r_hi = ds * e[3], 1 - ds * e[1], dr * e[0], 1 - dr * e[2]
    sB = sb[e[3]:e[3] + nb + 1] if not e[0] else s_lo + (s_hi - s_lo) * np.arange(nb + 1) / nb
    sT = st[e[3]:e[3] + nb + 1] if not e[2] else s_lo + (s_hi - s_lo) * np.arange(nb + 1) / nb
    rL = sl[e[0]:e[0] + nc + 1] if not e[3] else r_lo + (r_hi - r_lo) * np.arange(nc + 1) / nc
    rR = sr[e[0]:e[0] + nc + 1] if not e[1] else r_lo + (r_hi - r_lo) * np.arange(nc + 1) / nc
    gp: list = []
    G: dict[tuple[int, int], object] = {}
    for j in range(nc + 1):
        for i in range(nb + 1):
            if j == 0 and not e[0]:
                G[(i, j)] = lp[six[0][e[3] + i]]
            elif j == nc and not e[2]:
                G[(i, j)] = lp[six[2][e[1] + nb - i]]
            elif i == 0 and not e[3]:
                G[(i, j)] = lp[six[3][e[2] + nc - j]]
            elif i == nb and not e[1]:
                G[(i, j)] = lp[six[1][e[0] + j]]
            else:
                v = (j / nc)
                sv = float((1 - v) * sB[i] + v * sT[i])
                gp.append(phi(sv, float((1 - sv) * rL[j] + sv * rR[j])))
                G[(i, j)] = ("ring", len(gp) - 1)

    def gat(key):
        return gp[key[1]] if isinstance(key, tuple) else uv[key]
    cells_q: list = []
    cells_t: list = []
    tidy = True
    inner = [[G[(i, 0)] for i in range(nb + 1)], [G[(nb, j)] for j in range(nc + 1)],
             [G[(nb - i, nc)] for i in range(nb + 1)], [G[(0, nc - j)] for j in range(nc + 1)]]
    cl = [[inner[k][0], lp[cj[k]]] for k in range(4)]
    for k in range(4):
        if not e[k]:
            continue
        outer = [lp[x] for x in six[k]]
        got = _strip_lay([inner[k], cl[(k + 1) % 4], outer[::-1], cl[k][::-1]], gat, gp)
        if got is None:
            _trace("grid", "strip", a)
            return []
        cells_q += got[0]
        cells_t += got[1]
        gi = got[2]
        if gi["transition_rows"] > 1 or gi["cells"]["31"]:
            tidy = False
    # (the boxes each hole may sit in: round the hole and clear of the others, room for the rings, about the hole's own
    # count)
    from scipy.spatial import cKDTree
    holes = [(U, c, m0, mt)] + list(others)
    per_box: list[list] = []
    for hi, (Uh, ch, m0h, mth) in enumerate(holes):
        per = float(np.sum(np.linalg.norm(np.roll(Uh, -1, axis=0) - Uh, axis=1)))
        rest_U = [x[0] for k, x in enumerate(holes) if k != hi]
        boxes = []
        for i0 in range(nb):
            for i1 in range(i0 + 1, min(nb, i0 + ZONE_BOX_MAX) + 1):
                for j0 in range(nc):
                    for j1 in range(j0 + 1, min(nc, j0 + ZONE_BOX_MAX) + 1):
                        di, dj = i1 - i0, j1 - j0
                        cnt = 2 * (di + dj)
                        if not m0h <= cnt <= cap or (i0, j0, i1, j1) == (0, 0, nb, nc):
                            continue
                        if i0 < e[3] or j0 < e[0] or i1 > nb - e[1] or j1 > nc - e[2]:
                            continue                # (a grid row at least between the box and a strip's 2:1 cells)
                        keys = ([G[(i, j0)] for i in range(i0, i1)] + [G[(i1, j)] for j in range(j0, j1)]
                                + [G[(i, j1)] for i in range(i1, i0, -1)] + [G[(i0, j)] for j in range(j1, j0, -1)])
                        Pb = np.asarray([gat(k) for k in keys], dtype=float)
                        pb = MPath(Pb)
                        if not pb.contains_points(Uh).all() or any(pb.contains_points(Uo).any() for Uo in rest_U):
                            continue
                        seg = np.vstack([Pb[k] + (Pb[(k + 1) % len(Pb)] - Pb[k]) * f for k in range(len(Pb))
                                         for f in np.linspace(0, 1, 6, endpoint=False)])
                        room = float(cKDTree(seg).query(Uh)[0].min())
                        if room < ZONE_BOX_ROOM * (rings + 1) * per / cnt:
                            continue
                        off = float(np.linalg.norm(Pb.mean(axis=0) - ch)) / max(float(np.sqrt(abs(
                            0.5 * np.sum(Pb[:, 0] * np.roll(Pb[:, 1], -1) - np.roll(Pb[:, 0], -1) * Pb[:, 1])))),
                            1e-9)
                        boxes.append((abs(math.log(cnt / mth)) + 2.0 * off + 0.5 * abs(math.log(di / dj)),
                                      (i0, j0, i1, j1), keys, Pb))
        boxes.sort(key=lambda t: t[0])
        per_box.append(boxes[:ZONE_BOXES if len(holes) == 1 else ZONE_GROUP_BOXES])
    _trace("grid", f"boxes {[len(b) for b in per_box]}", a)
    import itertools
    lay_cache: dict = {}

    def lay(hi, bx):
        """Hole hi's O-grid out to its box bx (cached)."""
        k = (hi, bx[1])
        if k not in lay_cache:
            (i0, j0, i1, j1), keys, Pb = bx[1], bx[2], bx[3]
            di, dj = i1 - i0, j1 - j0
            # (the box's own grid nodes passed to the O-grid as stand-in old nodes (negative ids))
            stand = {-(1 + x[1]): gp[x[1]] for x in keys if isinstance(x, tuple)}
            lpb = [-(1 + x[1]) if isinstance(x, tuple) else x for x in keys]
            cjb = [0, di, di + dj, 2 * di + dj]
            cb = [di, dj, di, dj]
            z = _zone_layout(holes[hi][0], holes[hi][1], Pb, cjb, cb, lpb, ChainMap(stand, uv), rings, list(cb), h_out)
            lay_cache[k] = None if z is None else (z, lpb, cjb)
        return lay_cache[k]
    out = []
    for combo in itertools.product(*per_box):
        cells = [bx[1] for bx in combo]
        if any(a_[0] < b_[2] and b_[0] < a_[2] and a_[1] < b_[3] and b_[1] < a_[3]
               for a_, b_ in itertools.combinations(cells, 2)):
            continue                                # (two boxes overlap; sharing a side is fine)
        zs = [lay(hi, bx) for hi, bx in enumerate(combo)]
        if any(z is None for z in zs):
            continue
        # (the points: every hole's rim and rings first (kept when smoothing), then their rows, then the grid's)
        nfix = [z[0][4]["rim"] * (rings + 1) for z in zs]
        F = sum(nfix)
        free_off, fo = [], F
        for z, nf in zip(zs, nfix, strict=True):
            free_off.append(fo)
            fo += len(z[0][1]) - nf
        G_off = fo
        fix_off = [sum(nfix[:k]) for k in range(len(zs))]

        def rg(key, G_off=G_off):
            return ("ring", G_off + key[1]) if isinstance(key, tuple) else key
        P0: list = [None] * (G_off + len(gp))
        quads, trias, corners = [], [], set()
        for hi, ((_zb, zP, zq, zt, _zi), lpb, cjb) in enumerate(zs):
            nf, fx, fr = nfix[hi], fix_off[hi], free_off[hi]

            def rz(key, nf=nf, fx=fx, fr=fr, G_off=G_off):
                if isinstance(key, tuple):
                    return ("ring", fx + key[1] if key[1] < nf else fr + key[1] - nf)
                return ("ring", G_off + (-key - 1)) if key < 0 else key
            for i_, p_ in enumerate(zP):
                P0[rz(("ring", i_))[1]] = p_
            quads += [[rz(x) for x in q] for q in zq]
            trias += [[rz(x) for x in t] for t in zt]
            corners |= {rz(lpb[i_]) for i_ in cjb}
        for gi_, p_ in enumerate(gp):
            P0[G_off + gi_] = p_
        nzq = len(quads)
        quads += [[rg(x) for x in q] for q in cells_q]
        trias += [[rg(x) for x in t] for t in cells_t]
        quads += [[rg(G[(i, j)]), rg(G[(i + 1, j)]), rg(G[(i + 1, j + 1)]), rg(G[(i, j + 1)])]
                  for i in range(nb) for j in range(nc)
                  if not any(i0 <= i < i1 and j0 <= j < j1 for i0, j0, i1, j1 in cells)]
        zb_sum = sum(z[0][0] for z in zs) + ZONE_BOX_RIM_COST * sum(
            abs(math.log(2 * (c_[2] - c_[0] + c_[3] - c_[1]) / holes[hi][3])) for hi, c_ in enumerate(cells))
        zi = dict(zs[0][0][4], rims=[z[0][4]["rim"] for z in zs],
                  boxes=[(c_[2] - c_[0], c_[3] - c_[1]) for c_ in cells])
        # (as laid, and smoothed through: the grid, the strip's template nodes and the rows out to the boxes moved
        # together, the rims and rings kept)
        for P in (P0, _zone_smooth(P0, quads + trias, F, uv)):
            got = _zone_grid_score(P, quads, trias, nzq, zb_sum, cells_t, corners, F, zi, uv, tidy, nb, nc, strip)
            if got is not None:
                out.append(got)
    return out


def _zone_grid_score(P, quads, trias, nzq, zb, cells_t, corners, F, zi, uv, tidy, nb, nc, strip):
    """One grid zone's badness and info (as _zone_layout's), or None when a quad folds. The first nzq quads are the
    holes' own O-grids; points under F their rims and rings."""
    def at(key):
        return P[key[1]] if isinstance(key, tuple) else uv[key]
    cnt: dict = {}
    for cc in quads + trias:
        for x in cc:
            cnt[x] = cnt.get(x, 0) + 1
    kn = sum(1 for x, v in cnt.items() if isinstance(x, tuple) and x[1] >= F and v != 4 and x not in corners)
    kw = ZONE_TEMPLATE_KNOT if tidy else ZONE_TEMPLATE_KNOT_ROUGH
    rest = quads[nzq:]
    al = _cells_look(np.asarray([[at(x) for x in q] for q in quads]))
    ar = _cells_look(np.asarray([[at(x) for x in q] for q in rest])) if rest else 0.0
    if not math.isfinite(al + ar):
        return None
    past = _flat_past(at, quads, trias)
    st = trias[len(trias) - len(cells_t):]
    bad = zb + ar + kw * kn + 1.0 * len(st) + 1.0 * _flat_past(at, rest, st)
    di, dj = zi["boxes"][0]
    return (bad, P, quads, trias, dict(zi, knots=kn, look=al, tidy=tidy,
                                       flaws=kw * kn + len(trias) + past + 4 * len(zi["boxes"]),
                                       grid=(nb, nc, di, dj, strip)))


def _zone_smooth(pts: list, cells: list, n_ring: int, uv, sweeps: int = ZONE_SMOOTH) -> list:
    """The zone's new points past the rings (index n_ring on) moved towards their neighbours' middle (plain Laplace,
    `sweeps` times); the rim, the rings and the loop (old nodes, flat at uv) stay."""
    P = np.asarray(pts, dtype=float).copy()
    nb: dict[int, set] = {}
    for cc in cells:
        for i in range(len(cc)):
            a, b = cc[i], cc[(i + 1) % len(cc)]
            for x, y in ((a, b), (b, a)):
                if isinstance(x, tuple) and x[1] >= n_ring:
                    nb.setdefault(x[1], set()).add(y)
    for _ in range(sweeps):
        for i in sorted(nb):
            P[i] = np.mean([P[y[1]] if isinstance(y, tuple) else uv[y] for y in nb[i]], axis=0)
    return list(P)


def _zone_old_look(conn, ne_all, S, lp, uv, free_nodes) -> tuple[float, int]:
    """What stands in the zone now: its quads' look and its flaws (knots inside and on the loop, triangles) - the
    bar a new zone must beat."""
    Q = [conn[e] for e in S if len(conn[e]) == 4]
    nt = sum(1 for e in S if len(conn[e]) == 3)
    al = _cells_look(np.asarray([[uv[v] for v in q] for q in Q])) if Q else 0.0
    nodes = {v for e in S for v in conn[e]}
    kn = sum(1 for v in nodes if v not in free_nodes and len(ne_all[v]) != 4)
    return (al if math.isfinite(al) else 5.0), kn + nt


def _zone_beats(new_look: float, new_flaws: float, old: tuple[float, int]) -> bool:
    """A zone is laid only when it does not look worse than what stands there: no more flaws (knots, triangles; a
    transition template's knots, laid in one tidy row, count half) and quads not much worse-shaped (never a 'star')."""
    ol, of = old
    # (each flaw it takes away buys a little shape: a knotty triangle patch gives way to rings even though its few
    # quads were square)
    return new_flaws <= of and new_look <= ol + ZONE_LOOK_SLACK * (1 + 0.25 * (of - new_flaws))


def _zone_build(mesh, cad, uv, tris, looks, rings: int, n: int) -> ToolResult | str:
    """The best-looking few zones built on the surface, the product's limit mend run on each: the one with the
    fewest cells past Nastran's limits (never more than the elements it replaces), then the best look - and never
    one that looks worse than the elements standing there."""
    X = mesh.xyz
    best = None
    why = ""
    n_worse = 0
    for bad, flaws, old, S, lp, got in looks[:3 * ZONE_BUILT]:
        if not _zone_beats(got[4]["look"], flaws, old):
            n_worse += 1
            continue
        if best is not None and n_worse + 1 > ZONE_BUILT:
            break
        _b, pts, quads, trias, info = got
        P = _lift(mesh, uv, tris, np.asarray(pts))
        if cad is not None:
            P = cad.project(P)
        n0 = len(X)

        def idx(key, n0=n0):
            return n0 + key[1] if isinstance(key, tuple) else int(key)
        Qi = [[idx(x) for x in qq] for qq in quads]
        Ti = [[idx(x) for x in tt] for tt in trias]
        sub = np.zeros(mesh.n_elements, dtype=bool)
        sub[sorted(S)] = True
        was = _limits_of(mesh, sub)
        fin, why_ = _finish(mesh, cad, frozenset(S), P, Qi, Ti, n_fixed=len(P))
        if fin is None:
            why = why or why_
            continue
        out, new_ids, remap, P2 = fin
        out = _mend(out, cad, new_ids)
        nw = np.zeros(out.n_elements, dtype=bool)
        nw[new_ids] = True
        past = _limits_of(out, nw)
        if past > was:
            out = _zone_nudge(out, cad, new_ids)
            past = _limits_of(out, nw)
        if past > was:
            _trace("past", len(lp), lp, past, was, info["rim"])
            why = why or "the zone left more cells past Nastran's limits than the elements it replaces"
            continue
        if best is None or (past, bad) < best[0]:
            best = ((past, bad), S, lp, info, out, new_ids, remap, P2, len(trias))
    if best is None:
        if n_worse and not why:
            return ZONE_ALREADY + " already looks better than any zone laid there"
        return why or "no zone round the hole could be built"
    (past, _bad), S, lp, info, out, new_ids, remap, P, nt = best
    M = len(lp)
    if info.get("grid"):
        nb, nc, di, dj, strip = info["grid"]
        return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, set(lp), remap),
                          on_cad_gap_mm=_gap(cad, P),
                          note=f"hole zone: the panel's rows laid straight through a four-sided loop of its own mesh "
                               f"lines ({M} nodes, kept) as a {nb} x {nc} grid"
                               + ((", the loop's count change taken in one tidy 2:1 row along it" if info["tidy"] else
                                   ", the loop's count change taken in the row along it")
                                  + f" ({info['knots']} template knots)" if strip else "")
                               + (f"; the hole set in a {di} x {dj} box of it: the rim laid again with {info['rim']} "
                                  f"divisions (was {n}), {info['rings']} ring(s) round it {info['ring_width']:.2f} "
                                  f"mm wide, {info['rows']} row(s) out to the box" if len(info["boxes"]) == 1 else
                                  f"; {len(info['boxes'])} holes close together set in one zone, each in its own box "
                                  "of it (" + ", ".join(f"{a_} x {b_}" for a_, b_ in info["boxes"]) + "), their rims "
                                  "laid again with " + ", ".join(str(x) for x in info["rims"]) + f" divisions, "
                                  f"{info['rings']} ring(s) round each")
                               + f"; {len(S)} elements replaced, {nt} triangle(s)")
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, set(lp), remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"hole zone: the rim laid again with {info['rim']} divisions (was {n}), {info['rings']} "
                           f"ring(s) round it {info['ring_width']:.2f} mm wide, then {info['rows']} row(s) out to a "
                           f"four-sided loop of the panel's own mesh lines ({M} nodes, kept)"
                           + ((", the count change taken in one tidy 2:1 row next to the loop" if info["tidy"] else
                               ", the count change taken next to the loop")
                              + f" ({info['knots']} template knots)" if info["rim"] != M else ", one O-grid")
                           + f"; {len(S)} elements replaced, {nt} triangle(s)")


#: a zone with a few cells left past Nastran's limits: each of their inside nodes tried this far (shares of its
#: edges' length) in eight ways along the surface, the place with the fewest cells past and the squarest kept
ZONE_NUDGE = (0.1, 0.2, 0.35)
ZONE_NUDGE_ROUNDS = 4


def _zone_nudge(mesh: ShellMesh, cad, touched) -> ShellMesh:
    """The new elements' cells past Nastran's limits mended by moving their inside nodes a little (a local search on
    the surface; the edge of the redone area stays): a node moves only when its cells come out with fewer past the
    limits, or as many and squarer. The same mesh when nothing moved."""
    import dataclasses

    from meshpipeline.engines import shell_quality as SQ
    conn = _conn(mesh)
    reg = sorted(int(e) for e in touched)
    if not reg:
        return mesh
    bnd = {v for lp in _loops(conn, frozenset(reg)) for v in lp}
    ne = _node_elems(conn)
    X = np.asarray(mesh.xyz, dtype=float).copy()
    q = len(mesh.quads)

    def score(es):
        """(cells past, worst corner off square) of these elements at X."""
        Q = [conn[e] for e in es if e < q]
        T = [conn[e] for e in es if e >= q]
        past, worst = 0, 0.0
        if Q:
            mq = SQ.quad_measures(X, np.asarray(Q, dtype=np.int64))
            past += int(SQ._quad_past(mq).sum())
            worst = max(float(np.max(np.asarray(mq["max_angle_quad"]) - 90.0)),
                        float(np.max(90.0 - np.asarray(mq["min_angle_quad"]))))
        if T:
            past += int(SQ._tria_past(SQ.tria_measures(X, np.asarray(T, dtype=np.int64))).sum())
        return past, worst

    def past_cells():
        out = []
        Qe = [e for e in reg if e < q]
        Te = [e for e in reg if e >= q]
        if Qe:
            hit = SQ._quad_past(SQ.quad_measures(X, np.asarray([conn[e] for e in Qe], dtype=np.int64)))
            out += [e for e, h in zip(Qe, hit, strict=True) if h]
        if Te:
            hit = SQ._tria_past(SQ.tria_measures(X, np.asarray([conn[e] for e in Te], dtype=np.int64)))
            out += [e for e, h in zip(Te, hit, strict=True) if h]
        return out
    moved = False
    for _ in range(ZONE_NUDGE_ROUNDS):
        nodes = sorted({v for e in past_cells() for v in conn[e]} - bnd)
        if not nodes:
            break
        for v in nodes:
            es = ne[v]
            nb = {w for e in es for w in conn[e]} - {v}
            ln = float(np.mean([np.linalg.norm(X[w] - X[v]) for w in nb]))
            nrm = np.mean([_normal(X[conn[e]]) for e in es], axis=0)
            nrm = nrm / max(float(np.linalg.norm(nrm)), 1e-300)
            t1 = np.cross(nrm, [1.0, 0, 0] if abs(nrm[0]) < 0.9 else [0, 1.0, 0])
            t1 /= np.linalg.norm(t1)
            t2 = np.cross(nrm, t1)
            p0 = X[v].copy()
            best = (score(es), p0)
            for f in ZONE_NUDGE:
                for a in np.linspace(0, 2 * math.pi, 8, endpoint=False):
                    p = p0 + f * ln * (math.cos(a) * t1 + math.sin(a) * t2)
                    if cad is not None:
                        p = np.asarray(cad.project(p[None, :]), dtype=float).reshape(3)
                    X[v] = p
                    if any(_min_jac(X[conn[e]], nrm) <= 0 for e in es):
                        continue
                    sc = score(es)
                    if sc < best[0]:
                        best = (sc, p.copy())
            X[v] = best[1]
            moved = moved or best[1] is not p0
    if not moved:
        return mesh
    fl = getattr(mesh, "_flip", None)
    out = dataclasses.replace(mesh, xyz=X)
    if fl is not None:
        out._flip = fl
    return out


def _zone_knots(mesh: ShellMesh, touched) -> int:
    """Knots in a redone area: its inside nodes that do not have four elements round them."""
    conn = _conn(mesh)
    reg = frozenset(int(e) for e in touched)
    bnd = {v for lp in _loops(conn, reg) for v in lp}
    cnt: dict[int, int] = {}
    for e in reg:
        for v in conn[e]:
            cnt[v] = cnt.get(v, 0) + 1
    return sum(1 for v, k in cnt.items() if v not in bnd and k != 4)


def _limits_of(mesh: ShellMesh, which: np.ndarray) -> int:
    """How many of the chosen elements (a mask) are past Nastran's limits or not valid."""
    from meshpipeline.engines import shell_quality as SQ
    q = len(mesh.quads)
    out = 0
    if len(mesh.quads) and which[:q].any():
        Q = np.asarray(mesh.quads).reshape(-1, 4)[which[:q]]
        out += int(SQ._quad_past(SQ.quad_measures(mesh.xyz, Q)).sum())
    if len(mesh.trias) and which[q:].any():
        T = np.asarray(mesh.trias).reshape(-1, 3)[which[q:]]
        out += int(SQ._tria_past(SQ.tria_measures(mesh.xyz, T)).sum())
    return out


def _not_built(what: str):
    def f(mesh, cad, args) -> ToolResult:
        return ToolResult(False, mesh, note=f"{what} is not built yet; nothing changed")
    return f


_REGION = {"type": "Region | list[int]", "about": "the elements to redo (ids of the mesh passed in)"}
REGION_TOOLS: dict[str, dict] = {
    "remesh_rows": {
        "description": "Fill a four-sided area with straight rows of quads, its edge nodes kept where they are; when two opposite sides differ, the row along the longer one takes the difference.",
        "args": {"region": _REGION,
                 "n_u": {"type": "int | None", "default": None, "range": "1-200",
                         "about": "rows along the first side (default: what the frozen edge has)"},
                 "n_v": {"type": "int | None", "default": None, "range": "1-200",
                         "about": "rows across (default: what the frozen edge has)"},
                 "corners": {"type": "list[int] | None", "default": None,
                             "about": "the area's four corner nodes (four_sided_area gives them; default: its four "
                                      "sharpest turns)"},
                 "may_resplit_side": {"type": "int | [x, y, z] | \"any\" | \"long\" | None", "default": None,
                                      "about": "let the tool change the node count on ONE side (0-3: side k runs "
                                               "corners[k] -> corners[k+1]; a point: the side nearest it; \"any\": "
                                               "its choice; \"long\": one of the two long sides) and relay the one "
                                               "row beyond it, so the rows come out plain"},
                 "relay_rows": {"type": "int", "default": 1, "range": "1-3",
                                "about": "with may_resplit_side: how many element rows beyond the resplit side may be "
                                         "relaid, so the count change is spread over them (2-3: a gentler change)"},
                 "cross_features": {"type": "bool", "default": False,
                                    "about": "let the area run across a feature line (a face edge or fillet line)"}},
        "run": _remesh_rows},
    "strip_rows": {
        "description": "Re-mesh a whole narrow strip between two feature lines (one mid-surface face: a fillet, a flange "
                       "land, a band round a hole) as straight rows along its full length. When its two long sides "
                       "carry very different node counts, one long side is resplit and the single row beyond it "
                       "relaid so the strip gets plain rows and the count change sits outside it. A closed band "
                       "(a face between two closed loops) gets rows all the way round.",
        "args": {"region": {"type": "Region | list[int] | None", "default": None,
                            "about": "elements on the strip (its face is the one most of their triangles lie on)"},
                 "point_xyz": {"type": "[x, y, z] mm | None", "default": None,
                               "about": "or a point on the strip"},
                 "rows": {"type": "int | None", "default": None, "range": "1-20",
                          "about": "rows across (a closed band only; an open strip's frozen ends set it)"},
                 "may_resplit_side": {"type": "\"long\" | \"any\" | int | [x, y, z] | None", "default": "long",
                                      "about": "which side may change its node count (None: none)"},
                 "relay_rows": {"type": "int", "default": 1, "range": "1-3",
                                "about": "with may_resplit_side: how many element rows beyond the resplit side may be "
                                         "relaid, so the count change is spread over them (2-3: a gentler change)"}},
        "own_face": True,
        "run": _strip_rows},
    "junction_rows": {
        "description": "Redo an area over two mid-surface faces TOGETHER across the kept line between them: the line "
                       "is laid again as one mesh line on the CAD line, its nodes re-split to one count that suits "
                       "both sides, and rows are laid on both sides from it out to the area's edge, so they meet at "
                       "the same nodes and run straight through. A side that is not four-sided is filled free.",
        "args": {"region": _REGION,
                 "may_resplit_side": {"type": "bool", "default": True,
                                      "about": "a far side (opposite the line) whose count differs from the line's "
                                               "may be resplit to it and the rows beyond relaid, so the change sits "
                                               "outside the junction"},
                 "relay_rows": {"type": "int", "default": 1, "range": "1-3",
                                "about": "how many rows beyond a resplit far side may be relaid (the change spread "
                                         "over them)"}},
        "own_face": True,
        "run": _junction_rows},
    "remesh_free": {
        "description": "Refill any area with mostly quads, its edge nodes kept where they are.",
        "args": {"region": _REGION, "size_mm": {"type": "float | None", "default": None, "range": "> 0",
                                               "about": "element size (default: the edge's own spacing)"},
                 "cross_features": {"type": "bool", "default": False,
                                    "about": "let the area run across a feature line (a face edge or fillet line)"}},
        "run": _remesh_free},
    "set_hole_rings": {
        "description": "Rebuild the quad rings round one hole (any shape), blending into the mesh outside.",
        "args": {"hole": {"type": "list[int]", "about": "one or more node indices on the hole's rim"},
                 "rings": {"type": "int", "range": "1-4", "about": "full quad rings round the hole"},
                 "ring_width_mm": {"type": "float | None", "default": None, "range": "> 0",
                                   "about": "width of each ring (default: the rim's own spacing)"},
                 "o_grid": {"type": "bool", "default": True,
                            "about": "first try the structured hole zone (one O-grid from the rim out to a four-sided "
                                     "loop of the panel's own mesh lines), then box-in-box: a geometric box round the "
                                     "hole, an all-quad O-grid block from rim to box, the band outside filled free; "
                                     "else rings + refill"},
                 "zone": {"type": "bool", "default": True,
                          "about": "with o_grid: try the structured hole zone first (False: box-in-box first)"},
                 "cross_features": {"type": "bool", "default": False,
                                    "about": "let the area run across a feature line (a face edge or fillet line)"}},
        "run": _set_hole_rings},
    "split_region": {
        "description": "Cut an area in two along a line across the surface (to make rows on each side).",
        "args": {"region": _REGION, "p0_xyz": {"type": "[x, y, z] mm", "about": "a point on the cut line"},
                 "p1_xyz": {"type": "[x, y, z] mm", "about": "another point on the cut line"}},
        "run": _split},
    "smooth": {
        "description": "Even out the nodes inside an area (edge nodes kept), stopping before any element folds.",
        "args": {"region": _REGION, "iterations": {"type": "int", "default": 5, "range": "1-50",
                                                   "about": "smoothing rounds"},
                 "cross_features": {"type": "bool", "default": False,
                                    "about": "let the area run across a feature line (a face edge or fillet line)"}},
        "run": _smooth},
}


def _one_face(mesh: ShellMesh, cad, reg: frozenset[int]) -> frozenset[int]:
    """The region kept to one mid-surface face: the face most of its elements lie on, and of those elements the
    connected piece holding most of them."""
    conn = _conn(mesh)
    ids = sorted(reg)
    if not ids:
        return reg
    C = np.asarray([mesh.xyz[conn[e]].mean(axis=0) for e in ids])
    F = np.asarray(cad.faces_at(C))
    if len(set(F.tolist())) <= 1:
        return reg
    vals, cnt = np.unique(F, return_counts=True)
    on = {e for e, f in zip(ids, F.tolist(), strict=True) if f == int(vals[int(np.argmax(cnt))])}
    nb = _edge_elems(conn, on)
    adj: dict[int, set[int]] = {e: set() for e in on}
    for es in nb.values():
        for a in es:
            adj[a] |= set(es) - {a}
    best: set[int] = set()
    seen: set[int] = set()
    for e in on:
        if e in seen:
            continue
        comp, todo = set(), [e]
        while todo:
            x = todo.pop()
            if x in seen:
                continue
            seen.add(x)
            comp.add(x)
            todo += list(adj[x] - seen)
        if len(comp) > len(best):
            best = comp
    return frozenset(best)


#: cross_features: a junction node is put onto the feature line only when it is this close (share of its edge length)
SNAP_SHARE = 0.5
#: tools that redo a region face by face when it crosses a feature line (cross_features=True)
PER_FACE_TOOLS = ("remesh_rows", "remesh_free", "smooth")


def _per_face(mesh: ShellMesh, cad, name: str, args: dict, reg: frozenset[int], by_face: bool = True
              ) -> ToolResult | None:
    """cross_features=True on a region over several mid-surface faces: the feature line between them is kept as a
    mesh line (its nodes put onto it), and each face's part is redone on its own with that line frozen, so the rows
    on both sides meet at the same nodes. None when the region lies on one face.
    by_face=False: the parts are the region's pieces that do not share an edge (one flat map cannot hold two pieces
    apart: lg_groove_mid's R3, two pieces meeting at a node, laid flat as two points, stalled gmsh); None when the
    region is one piece."""
    import dataclasses
    conn = _conn(mesh)
    X = mesh.xyz
    ids = sorted(reg)
    jr_why = ""
    if by_face:
        F = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in ids]))).ravel()
        face = dict(zip(ids, (int(f) for f in F), strict=True))
        if len(set(face.values())) < 2:
            return None
        if name == "remesh_rows" and len(set(face.values())) == 2:
            # (two faces: both sides together across one re-laid line first; face part by face part only if not)
            jr = _junction_rows(mesh, cad, {"region": Region(reg)})
            if jr.ok and jr.frozen_ok:
                return jr
            jr_why = f" (both faces together first: {jr.note})"
    else:
        face = dict.fromkeys(ids, 0)
    # (the parts: per face, each piece joined edge to edge)
    ee = _edge_elems(conn, reg)
    parts, seen = [], set()
    for e in ids:
        if e in seen:
            continue
        comp, todo = set(), [e]
        while todo:
            x = todo.pop()
            if x in seen:
                continue
            seen.add(x)
            comp.add(x)
            c = conn[x]
            for k in range(len(c)):
                a, b = c[k], c[(k + 1) % len(c)]
                todo += [y for y in ee[(min(a, b), max(a, b))] if y not in seen and face[y] == face[e]]
        parts.append(comp)
    parts.sort(key=len, reverse=True)
    if not by_face and len(parts) < 2:
        return None
    outer = {v for lp in _region_boundary(mesh, reg) for v in lp.nodes}
    # (the junction: nodes inside the region where two faces' parts meet, put onto the feature line between them)
    moved: dict[int, np.ndarray] = {}
    snapped = 0
    if by_face and name != "smooth" and hasattr(cad, "to_line"):
        ne = _node_elems(conn)
        for v in sorted({v for e in ids for v in conn[e]} - outer):
            fs = sorted({face[e] for e in ne[v] if e in reg})
            if len(fs) != 2:
                continue
            q = cad.to_line(X[v], fs[0], fs[1])
            if q is None:
                continue
            h = float(np.mean([np.linalg.norm(X[w] - X[v]) for e in ne[v] for w in conn[e] if w != v]))
            if 1e-12 < float(np.linalg.norm(q[0] - X[v])) <= SNAP_SHARE * h:
                moved[v] = q[0]
    cur = mesh
    if moved:
        cur, _n, _r = _rebuild(mesh, frozenset(), np.zeros((0, 3)), [], [], moved=moved)
        snapped = len(moved)
    groups = dict(cur.groups)
    for i, p in enumerate(parts):
        groups[f"__part{i}__"] = np.asarray(sorted(p), dtype=np.int64)
    groups["__new__"] = np.zeros(0, dtype=np.int64)
    flip = getattr(cur, "_flip", None)
    cur = dataclasses.replace(cur, groups=groups)
    if flip is not None:
        cur._flip = flip
    spec = REGION_TOOLS[name]
    notes, done = [], 0
    what = "face part" if by_face else "piece"
    for i in range(len(parts)):
        part = frozenset(int(e) for e in cur.groups[f"__part{i}__"])
        a = {k: v for k, v in args.items() if k not in ("corners", "cross_features")}
        a["region"] = Region(part)
        res = spec["run"](cur, cad, a)
        if res.ok and res.frozen_ok:
            g = dict(res.mesh.groups)
            g["__new__"] = np.asarray(sorted({int(x) for x in g["__new__"]} | set(res.touched)), dtype=np.int64)
            fl = getattr(res.mesh, "_flip", None)
            cur = dataclasses.replace(res.mesh, groups=g)
            if fl is not None:
                cur._flip = fl
            done += 1
            notes.append(f"{what} {i + 1} ({len(part)} el): {res.note}")
        else:
            notes.append(f"{what} {i + 1} ({len(part)} el) left as it was: {res.note}")
    if not done:
        return ToolResult(False, mesh, note=f"no {what} could be redone: " + " | ".join(notes) + jr_why)
    touched = sorted(int(x) for x in cur.groups["__new__"])
    g = {k: v for k, v in cur.groups.items() if not (k.startswith("__part") or k == "__new__")}
    fl = getattr(cur, "_flip", None)
    out = dataclasses.replace(cur, groups=g)
    if fl is not None:
        out._flip = fl
    keys = {out.xyz[i].tobytes() for i in range(len(out.xyz))}
    frozen_ok = all(X[v].tobytes() in keys for v in outer)
    head = (f"across {len(parts)} face parts, the feature line between them kept as a mesh line"
            + (f" ({snapped} junction nodes put onto it)" if snapped else "") if by_face else
            f"the region is {len(parts)} pieces that share no edge; each redone on its own")
    return ToolResult(True, out, touched=touched, frozen_ok=frozen_ok, note=head + ": " + " | ".join(notes) + jr_why)


def _gap_was(mesh: ShellMesh, cad, out: ShellMesh, touched, h: float) -> float:
    """How far off the mid-surface the INPUT mesh's elements stood where the new ones lie (their centres within one
    element size of a new element's centre): the gap a result is held to."""
    from scipy.spatial import cKDTree
    co, ci = _conn(out), _conn(mesh)
    Cn = np.asarray([out.xyz[co[e]].mean(axis=0) for e in touched])
    Ci = np.asarray([mesh.xyz[c].mean(axis=0) for c in ci])
    near = sorted({j for js in cKDTree(Ci).query_ball_point(Cn, r=h) for j in js})
    return _elem_gap(mesh, cad, near) if near else 0.0


def _elem_gap(mesh: ShellMesh, cad, ids) -> float:
    """SHMESH-182: the largest distance to the mid-surface at the new elements' centres and edge middles (the
    nodes are on it by construction; what lies between them is the check)."""
    conn = _conn(mesh)
    P = []
    for e in ids:
        c = conn[int(e)]
        X = mesh.xyz[c]
        P.append(X.mean(axis=0))
        P += [(X[k] + X[(k + 1) % len(c)]) / 2 for k in range(len(c))]
    P = np.asarray(P, dtype=float)
    return float(np.max(np.linalg.norm(cad.project(P) - P, axis=1))) if len(P) else 0.0


def apply_tool(mesh: ShellMesh, cad, name: str, args: dict) -> ToolResult:
    """Run one region tool. Never raises; never changes `mesh`; a result that moved a frozen node is refused."""
    before = _counts(mesh)
    try:
        spec = REGION_TOOLS.get(str(name)) or MARK_TOOLS.get(str(name))
        if spec is None:
            return ToolResult(False, mesh, note=f"no tool named {name!r}; tools: {', '.join(REGION_TOOLS)}",
                              before=before, after=before)
        args = dict(args or {})
        if ("region" in spec["args"] and not _ids(args.get("region") or [])
                and not (spec.get("own_face") and args.get("point_xyz") is not None)):
            return ToolResult(False, mesh, note="the region is empty", before=before, after=before)
        kept_note = ""
        if ("region" in spec["args"] and cad is not None and hasattr(cad, "faces_at")
                and not args.get("cross_features", False) and not spec.get("own_face")):
            reg0 = _ids(args["region"])
            reg1 = _one_face(mesh, cad, reg0)
            if reg1 != reg0:
                kept_note = (f" (kept to one mid-surface face: {len(reg0) - len(reg1)} of the {len(reg0)} picked "
                             "elements lie across a feature line and were left alone)")
                args["region"] = Region(reg1)
        # (the tools work on a copy whose elements all run one way round; the elements kept are turned back after)
        work = _consistent(mesh)
        res = None
        if (args.get("cross_features", False) and name in PER_FACE_TOOLS and cad is not None
                and hasattr(cad, "faces_at")):
            res = _per_face(work, cad, name, args, _ids(args["region"]))
        if res is None and name in PER_FACE_TOOLS and "region" in spec["args"]:
            res = _per_face(work, cad, name, args, _ids(args["region"]), by_face=False)
        if res is None:
            res = spec["run"](work, cad, args)
        res.note += kept_note
        if res.mesh is work:
            res.mesh = mesh
        elif res.ok:
            if res.touched:
                # (the product's own limit mend on the new elements' inside nodes, as the shell route delivers)
                res.mesh = _mend(res.mesh, cad, res.touched)
            res.mesh = _turn_back(res.mesh)
        if res.ok and cad is not None and res.touched:
            res.on_cad_gap_mm = _elem_gap(res.mesh, cad, res.touched)
            conn_n = _conn(res.mesh)
            h = float(np.mean([np.linalg.norm(res.mesh.xyz[conn_n[e][k]] - res.mesh.xyz[conn_n[e][k - 1]])
                               for e in res.touched for k in range(len(conn_n[e]))]))
            was = _gap_was(mesh, cad, res.mesh, res.touched, h)
            allowed = min(GAP_REFUSE * h, max(GAP_KEEP * was, GAP_SMALL * h))
            if res.on_cad_gap_mm > allowed:
                return ToolResult(False, mesh, on_cad_gap_mm=res.on_cad_gap_mm, before=before, after=before,
                                  note=f"the new elements stand {res.on_cad_gap_mm:.2f} mm off the mid-surface between "
                                       f"their nodes, where the old ones stood {was:.2f} mm off (allowed "
                                       f"{allowed:.2f} mm, their size {h:.2f} mm); refused, nothing changed")
        lb = _limits(mesh)
        la = _limits(res.mesh) if res.ok and res.mesh is not mesh else lb
        res.limits_before, res.limits_after = lb, la
        if res.ok and la["past"] > lb["past"] and not args.get("allow_more_past", False):
            worse = {k: v - lb["by_check"].get(k, 0) for k, v in la["by_check"].items()
                     if v > lb["by_check"].get(k, 0)}
            return ToolResult(False, mesh, before=before, after=before, limits_before=lb, limits_after=la,
                              note=f"the result would leave {la['past'] - lb['past']} more element(s) past Nastran's "
                                   f"own limits ({', '.join(f'{k} +{v}' for k, v in worse.items())}); refused, nothing "
                                   f"changed (it was: {res.note})")
    except Exception as exc:  # noqa: BLE001 - a tool that fails leaves the mesh as it was
        return ToolResult(False, mesh, note=f"the tool stopped ({type(exc).__name__}: {str(exc)[:120]}); nothing "
                                            "changed", before=before, after=before)
    if res.ok and not res.frozen_ok:
        return ToolResult(False, mesh, frozen_ok=False, note="the result moved a node on the region's edge; refused, "
                          "nothing changed (" + res.note + ")", before=before, after=before)
    res.before, res.after = before, _counts(res.mesh)
    return res


# ------------------------------------------------------------------------------------------------ mark tools
# VER-shmark3 (engines/shell_mark): what a mark on a finished shell asks THERE - a new size in a spot or a face part, or
# a hole's rim count - redone with everything outside the area frozen. Kept off the AI loop's menu (MARK_TOOLS, reached
# through apply_tool by name, with every guard apply_tool holds every tool to).

#: the most one element row may grow over the next across a mark's transition (the founder's bar: about 1.5)
MARK_GROWTH = 1.4
#: a loop's edge is graded in pieces of at most this many segments, each piece from its own spacing
MARK_PIECE = 10
#: fewest elements round a hole, whatever was asked (a hole keeps its shape)
MARK_HOLE_MIN = 8
#: gmsh's smoothing rounds and quad recombination algorithm for a mark's refill
MARK_SMOOTH = 10
MARK_RECOMB = 1


def _pieces_uv(loops_uv) -> list[tuple[int, list[int], float]]:
    """Each loop cut into pieces of at most MARK_PIECE segments: (the loop, the piece's point positions in it, its mean
    spacing)."""
    out = []
    for li, lp in enumerate(loops_uv):
        U = [np.asarray(uv, dtype=float) for _k, uv in lp]
        n = len(U)
        for s in range(0, n, MARK_PIECE):
            idx = [(s + j) % n for j in range(min(MARK_PIECE, n - s) + 1)]
            seg = [float(np.linalg.norm(U[idx[j + 1]] - U[idx[j]])) for j in range(len(idx) - 1)]
            if seg:
                out.append((li, idx, float(np.mean(seg))))
    return out


def graded_size_expr(target: float, pieces: list[tuple[str, float]], growth: float) -> str:
    """The size field of a graded refill, as a gmsh MathEval expression: `target` away from the area's edge, each edge
    piece's own spacing at it (`pieces`: (its distance field's name, e.g. "F3", its spacing)), changing by at most
    (growth - 1) per unit of distance either way - the size is the target held between what every piece lets it shrink
    to and grow to: Min(min_i(s_i + k d_i), Max(target, max_i(s_i - k d_i)))."""
    k = max(float(growth) - 1.0, 1e-3)

    def fold(op: str, terms: list[str]) -> str:
        e = terms[0]
        for t in terms[1:]:
            e = f"{op}({e}, {t})"
        return e

    grow = fold("Min", [f"({s:.6g} + {k:.6g}*{f})" for f, s in pieces])
    shrink = fold("Max", [f"{float(target):.6g}"] + [f"({s:.6g} - {k:.6g}*{f})" for f, s in pieces])
    return f"Min({grow}, {shrink})"


def _graded_fill_here(loops_uv, target: float, growth: float, algo: int = 8):
    """_gmsh_fill_here with a graded size (graded_size_expr) instead of one size: the edge points keep their spacing,
    the inside takes `target`, the change between them at most `growth` a row. Same return."""
    import gmsh
    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    prev = gmsh.model.getCurrent() if gmsh.model.list() else None
    name = f"region_graded_{id(loops_uv)}"
    gmsh.model.add(name)
    try:
        geo = gmsh.model.geo
        key_of: dict[int, object] = {}
        cls = []
        loop_tags: list[list[int]] = []
        for lp in loops_uv:
            pts = []
            for i, (key, (u, v)) in enumerate(lp):
                a, b = np.asarray(lp[i - 1][1]), np.asarray(lp[(i + 1) % len(lp)][1])
                h = 0.5 * (float(np.linalg.norm(np.asarray((u, v)) - a)) + float(np.linalg.norm(b - np.asarray((u, v)))))
                t = geo.addPoint(float(u), float(v), 0.0, h)
                key_of[t] = key
                pts.append(t)
            loop_tags.append(pts)
            lines = [geo.addLine(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
            cls.append(geo.addCurveLoop(lines))
            for ln in lines:
                geo.mesh.setTransfiniteCurve(ln, 2)
        srf = geo.addPlaneSurface(cls)
        geo.synchronize()
        # (each edge piece a distance field of its own, on its own points: the size grades from each piece's spacing)
        fields = []
        for li, idx, s in _pieces_uv(loops_uv):
            fd = gmsh.model.mesh.field.add("Distance")
            gmsh.model.mesh.field.setNumbers(fd, "PointsList", [loop_tags[li][i] for i in idx])
            fields.append((f"F{fd}", s))
        fm = gmsh.model.mesh.field.add("MathEval")
        gmsh.model.mesh.field.setString(fm, "F", graded_size_expr(target, fields, growth))
        gmsh.model.mesh.field.setAsBackgroundMesh(fm)
        smax = max([float(target)] + [s for _f, s in fields])
        gmsh.option.setNumber("Mesh.Algorithm", int(algo))
        gmsh.option.setNumber("Mesh.RecombineAll", 1)
        gmsh.option.setNumber("Mesh.RecombinationAlgorithm", MARK_RECOMB)
        gmsh.option.setNumber("Mesh.Smoothing", MARK_SMOOTH)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0 * smax)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.0)
        gmsh.model.mesh.generate(2)
        node_key: dict[int, object] = {}
        for t, key in key_of.items():
            nt = gmsh.model.mesh.getNodes(0, t)[0]
            node_key[int(nt[0])] = key
        nt, xyz, _p = gmsh.model.mesh.getNodes(2, srf, includeBoundary=False)
        new = []
        for j, tg in enumerate(np.asarray(nt, dtype=np.int64).tolist()):
            node_key[tg] = ("new", len(new))
            new.append(np.asarray(xyz[3 * j:3 * j + 2], dtype=float))
        Q, T = [], []
        types, _et, enodes = gmsh.model.mesh.getElements(2, srf)
        for ty, en in zip(types, enodes, strict=True):
            k = 4 if int(ty) == 3 else 3
            for c in np.asarray(en, dtype=np.int64).reshape(-1, k).tolist():
                if any(v not in node_key for v in c):
                    return None
                (Q if k == 4 else T).append([node_key[v] for v in c])
        return new, Q, T
    except Exception:  # noqa: BLE001 - the caller says why
        return None
    finally:
        gmsh.model.remove()
        if prev:
            gmsh.model.setCurrent(prev)


def _graded_child(conn_w, loops_uv, target, growth, algo) -> None:
    try:
        conn_w.send(_graded_fill_here(loops_uv, target, growth, algo))
    except Exception:  # noqa: BLE001 - the parent reads a None
        conn_w.send(None)
    finally:
        conn_w.close()


#: the fills a mark tool tries in turn: quads (frontal for quads, then Delaunay recombined), then a blossom-free pass
MARK_ALGOS = (8, 6, 5)


def _graded_fill(loops_uv, target: float, growth: float, algos: tuple[int, ...] = MARK_ALGOS):
    """_graded_fill_here bounded in time (a child process per algorithm, as _gmsh_fill): each algorithm's fill in
    turn, the next asked for only when the caller cannot use the one before (a generator)."""
    import multiprocessing as mp
    n = sum(len(lp) for lp in loops_uv)
    limit = min(GMSH_SECONDS + GMSH_SECONDS_PER_POINT * n + 0.02 * n * n / max(len(loops_uv), 1), 300.0)
    try:
        ctx = mp.get_context("fork")
    except ValueError:
        ctx = None
    for algo in algos:
        if ctx is None:
            got = _graded_fill_here(loops_uv, target, growth, algo)
        else:
            rd, wr = ctx.Pipe(duplex=False)
            p = ctx.Process(target=_graded_child, args=(wr, loops_uv, target, growth, algo), daemon=True)
            p.start()
            wr.close()
            got = None
            if rd.poll(limit):
                try:
                    got = rd.recv()
                except EOFError:
                    got = None
            p.kill() if p.is_alive() else None
            p.join(1.0)
            rd.close()
        if got is not None:
            yield got


def _built(mesh, cad, reg, uv, tris, got, extra_xyz=None):
    """A flat fill (new points, quads, trias with keys as _fill) lifted and built into a new mesh (_finish)."""
    new_uv, Qk, Tk = got
    P_new = _lift(mesh, uv, tris, np.asarray(new_uv).reshape(-1, 2)) if new_uv else np.zeros((0, 3))
    extra = np.zeros((0, 3)) if extra_xyz is None else np.asarray(extra_xyz, dtype=float).reshape(-1, 3)
    P = np.vstack([extra, P_new])
    if cad is not None and len(P):
        P = cad.project(P)
    n0 = len(mesh.xyz)

    def idx(key):
        if isinstance(key, tuple):
            return n0 + (key[1] if key[0] == "ring" else len(extra) + key[1])
        return int(key)

    return _finish(mesh, cad, reg, P, [[idx(k) for k in q] for q in Qk], [[idx(k) for k in t] for t in Tk],
                   n_fixed=len(extra))


def _loop_spacing(X: np.ndarray, nodes: list[int]) -> float:
    P = X[nodes]
    return float(np.mean(np.linalg.norm(np.roll(P, -1, axis=0) - P, axis=1)))


def _remesh_sized(mesh, cad, args) -> ToolResult:
    """remesh_sized: refill an area at `size_mm` inside, graded from its frozen edge's own spacing at most `growth` a
    row (finer or coarser than what stood there). First the spot laid as a grid with 2:1 rows (_spot_grid); the free
    graded fill (_remesh_sized_free) only when no grid fits."""
    h = float(args["size_mm"])
    g = float(args.get("growth") or MARK_GROWTH)
    if not h > 0:
        return ToolResult(False, mesh, note="the size must be above zero")
    grid_why = ""
    if args.get("grid", True):
        got = _spot_grid(mesh, cad, args, h, g)
        if isinstance(got, ToolResult):
            return got
        grid_why = got
    res = _remesh_sized_free(mesh, cad, args, h, g)
    res.facts = {"laid": "free"}
    if grid_why:
        res.note += f" (no grid: {grid_why})"
    return res


def _spot_grid(mesh, cad, args, h: float, g: float) -> ToolResult | str:
    """A spot laid as a grid: a four-sided block of the kept mesh round the spot, grown along the panel's own mesh
    lines (four_sided_area, kept inside the region given); its loop kept, a grid at `h` inside it standing a band of
    rows in from each side, and the rows of each band - their widths growing at most about `g` a row from `h` to the
    loop's spacing - taking the count change in 2:1 all-quad cells (coarser: the change by the loop, fewer rows
    inside). The result, or why not."""
    reg = _ids(args["region"])
    conn = _conn(mesh)
    X = mesh.xyz
    ids = sorted(reg)
    C = np.asarray([X[conn[e]].mean(axis=0) for e in ids])
    c = np.asarray(args["centre_mm"], dtype=float) if args.get("centre_mm") is not None else C.mean(axis=0)
    near = [ids[i] for i in np.argsort(np.linalg.norm(C - c, axis=1))]
    q0 = len(mesh.quads)
    seed = next((e for e in near[:12] if e < q0), near[0])
    H0 = float(np.mean([np.linalg.norm(X[conn[seed][k]] - X[conn[seed][k - 1]]) for k in range(len(conn[seed]))]))
    core = max(float(args.get("core_mm") or 0.0), grid_core(h, H0) * h)
    D0 = sum(_band_widths(h, H0, g))
    fs = four_sided_area(mesh, cad, pick=Region(frozenset(reg)), seed_element=seed, size_mm=2.0 * (core + D0) + H0)
    if isinstance(fs, str):
        return fs
    blk = frozenset(fs.region.elements)
    lp = _cycle(conn, blk)
    sides = _sides_of(lp, list(fs.corners)) if lp is not None else None
    if sides is None:
        return "the block round the spot has no four clean sides"
    uv, tris = _flatten(mesh, blk)
    c_uv = np.mean([uv[v] for v in conn[seed]], axis=0)
    off_mark = one_way = False
    Bk, Rk, Tk, Lk = sides[0], sides[1], sides[2][::-1], sides[3][::-1]
    B, R_, T, L = (np.asarray([uv[v] for v in ks], dtype=float) for ks in (Bk, Rk, Tk, Lk))
    sb, sr, st, sl = _arc(B), _arc(R_), _arc(T), _arc(L)

    def phi(s_, r_):
        return ((1 - r_) * _along(B, sb, s_) + r_ * _along(T, st, s_) + (1 - s_) * _along(L, sl, r_)
                + s_ * _along(R_, sr, r_)
                - ((1 - s_) * (1 - r_) * B[0] + s_ * (1 - r_) * B[-1] + s_ * r_ * T[-1] + (1 - s_) * r_ * T[0]))

    def length(P):
        return float(np.sum(np.linalg.norm(np.diff(P, axis=0), axis=1)))
    Ls, Lr = 0.5 * (length(B) + length(T)), 0.5 * (length(L) + length(R_))
    k = [len(x) - 1 for x in sides]
    H = (Ls + Lr) / max(0.5 * sum(k), 1)
    looks = []
    for grow, wid, t, Ds, Dr in _band_depths(_band_options(h, H, g, min(Ls, Lr)), h, H, Ls, Lr):
        D = float(np.sum(wid))
        s0, s1, r0, r1 = Ds / Ls, 1 - Ds / Ls, Dr / Lr, 1 - Dr / Lr
        if s1 - s0 < 0.5 * h / Ls or r1 - r0 < 0.5 * h / Lr:
            continue
        if not _covers(c_uv, [phi(s0, r0), phi(s1, r0), phi(s1, r1), phi(s0, r1)], MARK_CENTRE_MARGIN * h):
            # (VER-shmark6: the grid is round the mark, never beside it)
            off_mark = True
            continue
        f = np.cumsum(wid) / D
        way = 1 if h < H else -1
        for ns in _grid_counts(Ls * (s1 - s0) / h, k[0], k[2], t, way):
            for nr in _grid_counts(Lr * (r1 - r0) / h, k[1], k[3], t, way):
                # (the grid's cells against the size asked: a count held to one 2:1 row leaves them a little off -
                # but always clearly the way asked, never the other: the band takes room from the grid)
                cs, cr = Ls * (s1 - s0) / ns, Lr * (r1 - r0) / nr
                if (way > 0 and max(cs, cr) > H / MARK_MIN_CHANGE) or (way < 0 and min(cs, cr) < H * MARK_MIN_CHANGE):
                    continue
                # (VER-shmark6: changed both ways - a way whose count stays as the block's sides' only when the kept
                # spacing that way is already about the size asked; never a grid squeezed inside a fan of rows)
                if any(n_ == max(a_, b_) and (span_ / n_ / h) ** way > MARK_ASKED_SLACK
                       for n_, a_, b_, span_ in ((ns, k[0], k[2], Ls), (nr, k[1], k[3], Lr))):
                    one_way = True
                    continue
                if max(cs, cr) > MARK_GRID_ASPECT * min(cs, cr):
                    # (VER-shmark6: the grid's cells near square, never strips finer one way than the other)
                    one_way = True
                    continue
                off = abs(math.log(cs / h)) + abs(math.log(cr / h))
                pts: list = []
                G = {}
                for j in range(nr + 1):
                    for i in range(ns + 1):
                        pts.append(phi(s0 + (s1 - s0) * i / ns, r0 + (r1 - r0) * j / nr))
                        G[(i, j)] = ("ring", len(pts) - 1)
                n_fix = len(pts)
                quads = [[G[(i, j)], G[(i + 1, j)], G[(i + 1, j + 1)], G[(i, j + 1)]]
                         for j in range(nr) for i in range(ns)]
                inner = [[G[(i, 0)] for i in range(ns + 1)], [G[(ns, j)] for j in range(nr + 1)],
                         [G[(ns - i, nr)] for i in range(ns + 1)], [G[(0, nr - j)] for j in range(nr + 1)]]
                cl = []
                for kk in range(4):
                    a_, b_ = np.asarray(pts[inner[kk][0][1]]), np.asarray(uv[sides[kk][0]])
                    keys = [inner[kk][0]]
                    for t in f[:-1]:
                        pts.append(a_ + (b_ - a_) * t)
                        keys.append(("ring", len(pts) - 1))
                    cl.append(keys + [sides[kk][0]])

                def at(key, pts=pts):
                    return pts[key[1]] if isinstance(key, tuple) else uv[key]
                trias: list = []
                ok = True
                for kk in range(4):
                    got = _lay_2to1([inner[kk], cl[(kk + 1) % 4], sides[kk][::-1], cl[kk][::-1]], at, pts)
                    if isinstance(got, str):
                        ok = False
                        break
                    quads += got[0]
                    trias += got[1]
                if not ok:
                    continue
                for P in (pts, _zone_smooth(pts, quads + trias, n_fix, uv)):
                    def at2(key, P=P):
                        return P[key[1]] if isinstance(key, tuple) else uv[key]
                    al = _cells_look(np.asarray([[at2(x) for x in q] for q in quads]))
                    if not math.isfinite(al):
                        continue
                    past = _flat_past(at2, quads, trias)
                    looks.append(((len(trias), al + max(0.0, grow - MARK_STEP) + 0.5 * past + MARK_OFF_COST * off), list(P), quads,
                                  trias, n_fix, (ns, nr, len(wid))))
    if not looks:
        if one_way:
            return "the block round the spot has room to change its elements evenly one way only"
        if off_mark:
            return "the block of rows there does not lie round the spot"
        return "no grid with rows out to the block's edge lays out without a fold"
    looks.sort(key=lambda t: t[0])
    why = ""
    for _sc, P, quads, trias, n_fix, (ns, nr, rows) in looks[:MARK_BUILT]:
        got = _build_flat(mesh, cad, blk, uv, tris, P, quads, trias, set(lp), n_fix)
        if isinstance(got, str):
            why = why or got
            continue
        out, new_ids, P2 = got
        skewed = skew_rise(mesh, sorted(blk), out, new_ids)
        if skewed:
            why = why or skewed
            continue
        res = ToolResult(True, out, touched=new_ids, frozen_ok=True, on_cad_gap_mm=_gap(cad, P2),
                         note=f"a four-sided block of {len(blk)} elements round the spot ({k[0]} x {k[1]} along its "
                              f"sides, its edge kept) laid again: a {ns} x {nr} grid at about {h:.3g} mm inside, {rows} "
                              f"row(s) out to the edge each side, the count change in 2:1 rows; {len(trias)} "
                              "triangle(s)")
        res.facts = {"laid": "grid", "grid": [ns, nr], "rows": rows}
        return res
    return why or "no grid round the spot could be built"


def _band_options(h: float, H: float, g: float, span: float) -> list[tuple[float, list[float], int]]:
    """Bands for a grid at h inside a kept edge at H: [(its largest size step, row widths inside out, transition
    rows)]. Up to about 2:1, ONE transition row (a 2:1 row as high as about the two sizes' mean, next to the finer
    side), alone or with one plain row; further, rows growing at most g a row and a 2:1 row for each doubling. Never so
    deep the grid inside has no room (span: the block's shorter side)."""
    lo, hi = min(h, H), max(h, H)
    out: list[tuple[float, list[float], int]] = []
    if hi / lo <= MARK_ONE_ROW:
        tw = MARK_TEMPLATE_ROW * (h + H)
        out += [(1.0, [tw], 1), (1.0, [tw, H] if h < H else [h, tw], 1)]
        if h > H:
            # (coarser: two rows, each may take a 2:1 step - the grid's count free down to a quarter of the kept
            # side's, so a small block still reaches the size asked)
            out.append((1.0, _band_widths(h, H, g, 2), 2))
    else:
        t = int(math.ceil(math.log2(hi / lo) - 1e-9))
        base = len(_band_widths(h, H, g))
        for rows in sorted({max(t, base - 1), max(t, base), max(t, base + 1)}):
            wid = _band_widths(h, H, g, rows)
            q = (H / h) ** (1.0 / max(rows - 1, 1))
            out.append((max(q, 1 / q), wid, t))
    return [o for o in out if 2 * sum(o[1]) < span - 0.5 * h]


def _band_depths(options, h: float, H: float, Ls: float, Lr: float) -> list:
    """Each band option (grow, widths, t) with the depth its rows take across the block each way (Ds: the bands on the
    block's two sides along r, taking room from the s span; Dr the other two) - the depth of the widths both ways, and
    for a coarser grid also the rows across the block's shorter span laid about the kept spacing deep (their shape as
    the widths', so the corner lines stay straight): the grid inside gets the room to reach the size asked."""
    out = []
    for grow, wid, t in options:
        D = float(np.sum(wid))
        out.append((grow, wid, t, D, D))
        thin = len(wid) * H / D
        if h > H and thin < MARK_THIN_BAND * 1.0:
            ds, dr = (thin * D, D) if Ls <= Lr else (D, thin * D)
            out.append((grow, wid, t, ds, dr))
    return out


#: a coarser grid's rows across the block's shorter span are laid about the kept spacing deep when that is less than
#: this share of the band's own depth
MARK_THIN_BAND = 0.85
#: VER-shmark6: a spot's grid reaches at least this many of its own cells (h) past the mark's middle every way
MARK_CENTRE_MARGIN = 0.5
#: VER-shmark6: a way of the grid may keep the block's count only when its cells are within this factor of the size
#: asked already
MARK_ASKED_SLACK = 1.25
#: VER-shmark6: a spot's grid cells are at most this much longer one way than the other
MARK_GRID_ASPECT = 1.35
#: VER-shmark6: the skew (90 less Nastran's skew angle, degrees) most of a change's new quads (its 80th percentile) may
#: reach - clean 2:1 rows stand at 15-30 (their corner cells skew alone); more is a band of skewed cells, unless the
#: area replaced was as skewed
MARK_SKEW_P80 = 33.0
#: ... and its worst new quad may reach the mesh's own worst, or this when the mesh is cleaner (a 2:1 cell's own skew
#: with room for the surface's bend)
MARK_SKEW_WORST = 52.0


def _covers(p: np.ndarray, poly: list, margin: float) -> bool:
    """Whether the flat point p lies inside the four-sided polygon (any turning) at least `margin` from each side."""
    P = [np.asarray(x, dtype=float) for x in poly]
    turn = 0.0
    for i in range(4):
        a, b = P[i], P[(i + 1) % 4]
        turn += (b[0] - a[0]) * (b[1] + a[1])
    sgn = -1.0 if turn > 0 else 1.0       # counter-clockwise polygons: the inside is on each side's left
    for i in range(4):
        a, b = P[i], P[(i + 1) % 4]
        e = b - a
        L = float(np.hypot(*e))
        if L < 1e-12 or sgn * float(e[0] * (p[1] - a[1]) - e[1] * (p[0] - a[0])) / L < margin:
            return False
    return True


def _skews(mesh: ShellMesh, ids=None) -> np.ndarray:
    """The quads' skew off ideal (90 less Nastran's skew angle, degrees; 0 is square) - all, or those among ids."""
    from meshpipeline.engines import shell_quality as SQ
    Q = np.asarray(mesh.quads).reshape(-1, 4)
    if ids is not None:
        Q = Q[[int(e) for e in ids if int(e) < len(Q)]]
    if not len(Q):
        return np.zeros(0)
    return 90.0 - np.asarray(SQ.quad_measures(mesh.xyz, Q)["skew_deg"], dtype=float)


def skew_rise(before: ShellMesh, gone, after: ShellMesh, new_ids) -> str:
    """VER-shmark6: why a change laid in rows leaves cells more skewed than the mesh allows - its worst new quad more
    skewed than the mesh's own worst (or MARK_SKEW_WORST in a cleaner mesh), or many of its new quads (the 80th
    percentile) past MARK_SKEW_P80 and past the area replaced; "" when it does not."""
    new = _skews(after, new_ids)
    if not len(new):
        return ""
    old_all, old = _skews(before), _skews(before, gone)
    worst_ok = max(float(old_all.max()) if len(old_all) else 0.0, MARK_SKEW_WORST)
    p80, p80_old = float(np.percentile(new, 80)), float(np.percentile(old, 80)) if len(old) else 0.0
    if float(new.max()) > worst_ok + 0.5:
        return (f"the new elements would be more skewed ({new.max():.0f} deg off square) than any the mesh had "
                f"({worst_ok:.0f} deg)")
    if p80 > max(MARK_SKEW_P80, p80_old):
        return f"many of the new elements would be skewed ({p80:.0f} deg off square, the area had {p80_old:.0f})"
    return ""


def _grid_counts(n_raw: float, a: int, b: int, t: int = 1, way: int = 0) -> list[int]:
    """Counts along a grid side about n_raw long (in elements) that meet the two block sides facing it (a, b elements)
    in t rows of 2:1 cells, all quads: the same parity as both (a 2:1 cell changes a count by two), within 2^t of each,
    and never the other way than asked (way 1: finer - at least the sides' counts; -1: coarser - at most); the
    nearest two."""
    opts = [n for n in range(1, 4 * max(a, b) + 3)
            if all((n - x) % 2 == 0 and max(n, x) <= 2 ** t * min(n, x) and (n - x) * way >= 0 for x in (a, b))]
    return sorted(opts, key=lambda n: abs(n - n_raw))[:2]


#: a spot's grid reaches at least this many of its own cells from the spot's middle (a coarser grid needs a wider
#: block: its one 2:1 row takes half the block's count)
MARK_GRID_CORE = 3.0
#: VER-shmark6: ... a coarser grid this many: its one 2:1 row halves the count at the block's edge, so the block must be
#: wide for the cells inside to come near the size asked (the block still stops at feature lines and holes)
MARK_GRID_CORE_COARSER = 6.0


def grid_core(h: float, H: float | None) -> float:
    """How many of its own cells a spot's grid reaches from the mark's middle: wider for a coarser grid."""
    return MARK_GRID_CORE_COARSER if H and h > H else MARK_GRID_CORE


#: a spot's grid cells are at least this many times finer (or coarser) than the kept mesh, as asked
MARK_MIN_CHANGE = 1.15
#: a grid's cells off the size asked weigh this much a factor e against its look
MARK_OFF_COST = 2.0
#: a size change up to this ratio is taken in ONE transition row (2:1 cells)
MARK_ONE_ROW = 2.2
#: ... that row about this share of the two sizes' sum high (its cells near square on both sides)
MARK_TEMPLATE_ROW = 0.6


def _remesh_sized_free(mesh, cad, args, h: float, g: float) -> ToolResult:
    """The free route for remesh_sized: the area refilled by gmsh at h inside, graded to its frozen edge."""
    reg = _ids(args["region"])
    loops = _region_boundary(mesh, reg)
    loops.sort(key=lambda lp: not lp.outer)
    uv, tris = _flatten(mesh, reg)
    loops_uv = [[(v, uv[v]) for v in lp.nodes] for lp in loops]
    why = _flat_bad(loops_uv)
    if why:
        return ToolResult(False, mesh, note=why + "; nothing changed")
    frozen = {v for lp in loops for v in lp.nodes}
    base_past = _limits(mesh)["past"]
    best = None
    why = "gmsh could not fill the area at that size with its edge kept"
    for got in _graded_fill(loops_uv, h, g):
        built, why_b = _built(mesh, cad, reg, uv, tris, got)
        if built is None:
            why = why_b
            continue
        out, new_ids, remap, P = built
        if not _frozen_ok(mesh, out, frozen, remap):
            why = "the fill moved a node of the kept mesh"
            continue
        out = _mend(out, cad, new_ids)
        sm = _smooth(out, cad, {"region": new_ids, "iterations": FREE_SMOOTH_ROUNDS})
        if sm.ok:
            out = sm.mesh
        out, new_ids = _split_past(out, new_ids)
        score = (max(0, _limits(out)["past"] - base_past), _flaws_of(out, new_ids))
        if best is None or score < best[0]:
            best = (score, out, new_ids, P)
    if best is None:
        return ToolResult(False, mesh, note=why + "; nothing changed")
    _score, out, new_ids, P = best
    nq = sum(1 for e in new_ids if e < len(out.quads))
    return ToolResult(True, out, touched=new_ids, frozen_ok=True, on_cad_gap_mm=_gap(cad, P),
                      note=f"{len(reg)} elements refilled at about {h:.3g} mm, graded to the edge: {nq} quads and "
                           f"{len(new_ids) - nq} triangles, the edge's {len(frozen)} nodes kept")


def _rim_points(X: np.ndarray, rim: list[int], n: int, cad) -> np.ndarray:
    """`n` points round a hole's rim, in the rim's own order and starting at its first node: on the circle when the rim
    is round, else spread evenly along it and put back on the hole's edge."""
    P = X[rim]
    c = P.mean(axis=0)
    _u, _s, vt = np.linalg.svd(P - c)
    e1, e2 = vt[0], vt[1]
    xy = np.c_[(P - c) @ e1, (P - c) @ e2]
    # (a circle fit: centre and radius by least squares)
    A = np.c_[2 * xy, np.ones(len(xy))]
    b = (xy ** 2).sum(axis=1)
    sol = np.linalg.lstsq(A, b, rcond=None)[0]
    cc = sol[:2]
    r = math.sqrt(max(float(sol[2] + cc @ cc), 0.0))
    d = np.linalg.norm(xy - cc, axis=1)
    ang = np.unwrap(np.arctan2(xy[:, 1] - cc[1], xy[:, 0] - cc[0]))
    turn = 1.0 if ang[-1] > ang[0] else -1.0
    if r > 0 and float(np.max(np.abs(d - r))) <= 0.02 * r:
        t = ang[0] + turn * 2 * math.pi * np.arange(n) / n
        pts = c + (cc[0] + r * np.cos(t))[:, None] * e1 + (cc[1] + r * np.sin(t))[:, None] * e2
        return pts
    # (not round: even steps along the rim, then onto the hole's edge curve)
    Q = np.vstack([P, P[:1]])
    s = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(Q, axis=0), axis=1))]
    want = np.arange(n) * s[-1] / n
    pts = np.c_[[np.interp(want, s, Q[:, j]) for j in range(3)]].T
    if cad is not None and hasattr(cad, "to_line") and hasattr(cad, "faces_at"):
        f = int(np.asarray(cad.faces_at(P[:1])).ravel()[0])
        on = cad.to_line(pts, f, f)
        if on is not None and float(np.max(np.linalg.norm(on - pts, axis=1))) < 0.5 * s[-1] / n:
            pts = on
    return pts


def rim_count_for(per: float, size_mm: float) -> int:
    """VER-shmark8: the elements round a hole's rim `per` mm long for a size asked there - a multiple of 4 (the rows
    out to the panel stay quads), the one whose spacing is nearest the size asked in ratio (c11, 11 Dec: 3 mm on a
    9.53 mm hole rounded down to 8 round, 3.7 mm each and a 3:1 row to the panel, where 12 gives 2.5 mm and a 2:1 row)."""
    n = float(per) / max(float(size_mm), 1e-9)
    lo = max(4, 4 * int(n // 4))
    hi = lo + 4
    return lo if abs(math.log(n / lo)) <= abs(math.log(hi / n)) else hi


def _hole_size(mesh, cad, args) -> ToolResult:
    """hole_size: a hole's rim laid again with as many elements round as `size_mm` gives. First the hole zone (the
    rim at that count, near-square rings round it, rows out to a four-sided loop of the panel's own mesh lines, the
    count change in tidy 2:1 rows by the loop); only when no zone fits, the free graded band (_hole_size_free)."""
    rim = _hole_loop(mesh, args["hole"])
    if rim is None:
        return ToolResult(False, mesh, note="no hole rim (free edge) runs through those nodes")
    R = mesh.xyz[rim]
    per = float(np.sum(np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1)))
    want = max(MARK_HOLE_MIN, rim_count_for(per, float(args["size_mm"])))
    why = ""
    if args.get("zone", True):
        got = _hole_size_rows(mesh, cad, rim, want, int(args.get("rings", 2)), args)
        if isinstance(got, ToolResult):
            return got
        why = got
    res = _hole_size_free(mesh, cad, args)
    res.facts = {"laid": "free"}
    if why:
        res.note += f" (no structured zone: {why})"
    return res


def _hole_size_rows(mesh, cad, rim: list[int], want: int, rings: int, args) -> ToolResult | str:
    """The two structured ways for a hole asked a new size: the hole zone (_hole_zone_sized) and the ring band
    (_hole_band); the one with the fewest triangles, then the fewest knots, kept. Why not when neither fits."""
    got, whys = [], []
    for f in (_hole_zone_sized, _hole_band):
        r = f(mesh, cad, rim, want, rings, args)
        if isinstance(r, str):
            whys.append(r)
            continue
        new, _gone = changed_elements(mesh, r.mesh)
        got.append(((sum(1 for e in new if e >= len(r.mesh.quads)), _flaws_of(r.mesh, new)), r))
    if not got:
        return "; ".join(whys)
    return min(got, key=lambda t: t[0])[1]


def _area2(P: np.ndarray) -> float:
    """Twice the signed area of a flat closed polygon (counter-clockwise: above zero)."""
    return float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1]))


#: a mark's ring band: its outer loop stands at most this many element layers out from the hole
MARK_BAND_LAYERS = 6


def _hole_layers(mesh: ShellMesh, cad, rim: list[int]) -> list[tuple[frozenset[int], list[int]]]:
    """The element layers round a hole, one ring of elements at a time: (the elements of the first k layers, their
    outer loop) for each k whose outer loop is one simple loop round the hole, the layers kept to the faces the rim's
    own elements lie on."""
    conn = _conn(mesh)
    ne = _node_elems(conn)
    X = mesh.xyz
    own = None
    use_faces = cad is not None and hasattr(cad, "faces_at")
    if use_faces:
        on = sorted({e for v in rim for e in ne[v]})
        own = {int(f) for f in np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in on]))).ravel()}
    out: list[tuple[frozenset[int], list[int]]] = []
    taken: set[int] = set()
    front, rim_set = set(rim), set(rim)
    for _k in range(MARK_BAND_LAYERS):
        layer = sorted({e for v in front for e in ne[v]} - taken)
        if not layer:
            break
        if own is not None:
            F = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in layer]))).ravel()
            if any(int(f) not in own for f in F.tolist()):
                break
        taken |= set(layer)
        loops = _region_boundary(mesh, frozenset(taken))
        outer = [lp for lp in loops if set(lp.nodes) != rim_set]
        if len(loops) != 2 or len(outer) != 1 or len(set(outer[0].nodes)) != len(outer[0].nodes):
            break
        out.append((frozenset(taken), list(outer[0].nodes)))
        front = set(outer[0].nodes)
    return out


def _lay_2to1(sides, at, pts: list) -> tuple | str:
    """Rows in a four-sided flat area (as _lay_rows) with the count change in 2:1 all-quad cells when they fit (the
    layouts at most 2:1 a row tried first), else any template; the layout with no cell past Nastran's limits first,
    else the fewest past. Its new points appended to pts; (quads, trias, info) or why not."""
    n0 = len(pts)
    best, why = None, ""
    for group in ([x for x in ROW_LAYOUTS if x[1] == 2], [x for x in ROW_LAYOUTS if x[1] != 2]):
        for t_min, lim, mid, sp in group:
            del pts[n0:]
            got = _lay_rows(sides, at, pts, t_min, lim, mid, sp)
            if isinstance(got, str):
                why = why or got
                continue
            n = _flat_past(lambda k: pts[k[1]] if isinstance(k, tuple) else at(k), got[0], got[1])
            if n == 0:
                return got
            if best is None or n < best[0]:
                best = (n, list(pts[n0:]), got)
        if best is not None:
            break
    del pts[n0:]
    if best is None:
        return why or "no rows fit"
    pts.extend(best[1])
    return best[2]


def _band_widths(w_in: float, w_out: float, g: float, rows: int | None = None) -> list[float]:
    """Row widths from w_in (next to the inside) to w_out (next to the kept mesh), each at most g times the one before
    (geometric): `rows` of them, or the fewest that hold g (at least two)."""
    r = max(w_in, w_out) / max(min(w_in, w_out), 1e-12)
    if rows is None:
        rows = max(2, int(math.ceil(math.log(r) / math.log(max(g, 1.01)) - 1e-9)) + 1)
    if rows == 1:
        return [0.5 * (w_in + w_out)]
    q = (w_out / w_in) ** (1.0 / (rows - 1))
    return [w_in * q ** j for j in range(rows)]


def _fill_widths(w_in: float, depth: float, w_out: float, most: int = 10) -> list[tuple[float, list[float]]]:
    """Row widths filling `depth`, growing by one ratio a row from w_in, for each row count up to `most`: [(the
    largest size step - a row over the one before, or the last row against w_out beyond it -, widths)], gentlest
    first."""
    out = []
    for r in range(1, most + 1):
        if r == 1:
            out.append((max(depth / w_in, w_in / depth, depth / w_out, w_out / depth), [depth]))
            continue
        lo, hi = 0.2, 5.0
        for _ in range(60):
            q = 0.5 * (lo + hi)
            tot = w_in * r if abs(q - 1) < 1e-9 else w_in * (q ** r - 1) / (q - 1)
            lo, hi = (q, hi) if tot < depth else (lo, q)
        wid = [w_in * q ** j for j in range(r)]
        step = max(q, 1 / q, wid[-1] / max(w_out, 1e-12), w_out / max(wid[-1], 1e-12))
        out.append((step, wid))
    out.sort(key=lambda t: t[0])
    return out


def _build_flat(mesh, cad, S: frozenset[int], uv, tris, pts: list, quads: list, trias: list, frozen: set[int],
                n_fixed: int, fixed_xyz: dict | None = None):
    """A flat layout (new points pts keyed ("ring", i), old nodes by id) lifted onto the surface and built in place of
    the elements S (whose edge nodes `frozen` stay): (mesh, new ids, new points) or why not. fixed_xyz: new points
    placed exactly (index -> xyz, e.g. a rim on the hole's edge)."""
    P = _lift(mesh, uv, tris, np.asarray(pts, dtype=float))
    if cad is not None:
        P = cad.project(P)
    for i, x in (fixed_xyz or {}).items():
        P[i] = x
    n0 = len(mesh.xyz)

    def idx(key):
        return n0 + key[1] if isinstance(key, tuple) else int(key)
    sub = np.zeros(mesh.n_elements, dtype=bool)
    sub[sorted(S)] = True
    was = _limits_of(mesh, sub)
    fin, why = _finish(mesh, cad, frozenset(S), P, [[idx(x) for x in q] for q in quads],
                       [[idx(x) for x in t] for t in trias], n_fixed=n_fixed)
    if fin is None:
        return why
    out, new_ids, remap, P2 = fin
    if not _frozen_ok(mesh, out, frozen, remap):
        return "the layout moved a node of the kept mesh"
    out = _mend(out, cad, new_ids)
    nw = np.zeros(out.n_elements, dtype=bool)
    nw[new_ids] = True
    if _limits_of(out, nw) > was:
        out = _zone_nudge(out, cad, new_ids)
        if _limits_of(out, nw) > was:
            return "the layout left more cells past Nastran's limits than the elements it replaces"
    return out, list(new_ids), P2


def _hole_band(mesh, cad, rim: list[int], want: int, rings: int, args) -> ToolResult | str:
    """The ring band: the rim laid again with `want` elements round (one more or less, so the band is all quads),
    `rings` near-square rings at that spacing, then rows out to an existing loop of the mesh round the hole (the edge
    of the first few element layers, kept), the count change taken in tidy 2:1 rows, each row at most MARK_GROWTH
    wider than the one before. The best-looking few layouts built; the result or why not."""
    from scipy.spatial import cKDTree
    X = mesh.xyz
    layers = _hole_layers(mesh, cad, rim)
    if not layers:
        return "no clean ring of elements runs round the hole"
    looks = []
    for S, lp0 in layers:
        uv, tris = _flatten(mesh, S)
        rim_o = list(rim)
        U = np.asarray([uv[v] for v in rim_o])
        if _area2(U) < 0:
            rim_o, U = rim_o[::-1], U[::-1]
        lp = list(lp0)
        O = np.asarray([uv[v] for v in lp])
        if _area2(O) < 0:
            lp, O = lp[::-1], O[::-1]
        M = len(lp)
        H = float(np.mean(np.linalg.norm(np.roll(O, -1, axis=0) - O, axis=1)))
        n = want if (want - M) % 2 == 0 else want + (1 if want > len(rim) else -1)
        n = max(MARK_HOLE_MIN, n)
        xyz_r = _rim_points(X, rim_o, n, cad)
        Rx = X[rim_o]
        c0 = Rx.mean(axis=0)
        _u, _s, vt = np.linalg.svd(Rx - c0)
        Bm = np.c_[(Rx - c0) @ vt[0], (Rx - c0) @ vt[1], np.ones(len(Rx))]
        Mx = np.linalg.lstsq(Bm, U, rcond=None)[0]
        A = np.c_[(xyz_r - c0) @ vt[0], (xyz_r - c0) @ vt[1], np.ones(n)] @ Mx
        if _area2(A) <= 0:
            continue
        tp, tn = A - np.roll(A, 1, axis=0), np.roll(A, -1, axis=0) - A
        na = np.stack([tp[:, 1], -tp[:, 0]], axis=1) / np.maximum(np.linalg.norm(tp, axis=1), 1e-300)[:, None]
        nb = np.stack([tn[:, 1], -tn[:, 0]], axis=1) / np.maximum(np.linalg.norm(tn, axis=1), 1e-300)[:, None]
        nm = na + nb
        nm = nm / np.maximum(np.linalg.norm(nm, axis=1), 1e-300)[:, None]
        nrm = nm / np.maximum(np.sum(nm * na, axis=1), 0.5)[:, None]
        w0 = float(np.mean(np.linalg.norm(tn, axis=1)))
        dense = np.vstack([O[k] + (O[(k + 1) % M] - O[k]) * f for k in range(M)
                           for f in np.linspace(0, 1, 8, endpoint=False)])
        room_i = cKDTree(dense).query(A)[0]
        room = float(np.quantile(room_i, 0.1))
        k_r = max(1, rings)
        while k_r > 1 and k_r * w0 > 0.5 * room:
            k_r -= 1
        # (rings as wide as the rim's spacing - near square -, squeezed only where the loop leaves less than room for
        # them and a row more, as a washer pressed by a feature line)
        wi = np.minimum(w0, ZONE_RING_ROOM * room_i / (k_r + 1))
        wi = np.minimum.reduce([np.roll(wi, s_) for s_ in (-1, 0, 1)])
        if float(np.min(wi)) < RING_MIN_SHARE * w0:
            continue
        base = list(A)
        for j in range(1, k_r + 1):
            base += list(A + (j * wi)[:, None] * nrm)

        def rk(j, i, n=n):
            return ("ring", j * n + i % n)
        ring_q = [[rk(j, i), rk(j + 1, i), rk(j + 1, i + 1), rk(j, i + 1)] for j in range(k_r) for i in range(n)]
        Wl = np.asarray(base[k_r * n:(k_r + 1) * n])
        p0 = int(np.argmin(np.linalg.norm(O - Wl[0], axis=1)))
        lpr, Or = lp[p0:] + lp[:p0], np.vstack([O[p0:], O[:p0]])
        depth = float(np.median(cKDTree(dense).query(Wl)[0]))
        n_fix = len(base)
        # (rows filling the depth with widths growing by one ratio from the rings' width, the last meeting the loop's
        # spacing: the two row counts with the gentlest size change kept)
        for grow, wid in _fill_widths(float(np.mean(wi)), depth, H)[:2]:
            rows = len(wid)
            f = np.cumsum(wid) / float(np.sum(wid))
            pts = list(base)
            a, b = Wl[0], Or[0]
            cut = [rk(k_r, 0)]
            for t in f[:-1]:
                pts.append(a + (b - a) * t)
                cut.append(("ring", len(pts) - 1))
            cut.append(lpr[0])
            inner = [rk(k_r, i) for i in range(n + 1)]
            outer = lpr + [lpr[0]]

            def at(key, pts=pts, uv=uv):
                return pts[key[1]] if isinstance(key, tuple) else uv[key]
            got = _lay_2to1([inner, cut, outer[::-1], cut[::-1]], at, pts)
            if isinstance(got, str):
                continue
            quads, trias = ring_q + got[0], list(got[1])
            for P in (pts, _zone_smooth(pts, quads + trias, n_fix, uv)):
                def at2(key, P=P, uv=uv):
                    return P[key[1]] if isinstance(key, tuple) else uv[key]
                al = _cells_look(np.asarray([[at2(x) for x in q] for q in quads]))
                if not math.isfinite(al):
                    continue
                past = _flat_past(at2, quads, trias)
                # (rings squeezed well under the rim's spacing weigh as in the hole zone)
                sq = ZONE_SQUEEZE_COST * max(0.0, math.log(w0 / max(float(np.min(wi)), 1e-9)) - 0.2)
                # (and each ring asked that did not fit)
                sq += MARK_RING_SHORT * (max(1, rings) - k_r)
                _trace("band build", len(S), rows, k_r, (past, len(trias), round(al, 3), round(sq, 3), round(grow, 3)))
                looks.append(((len(trias), al + sq + max(0.0, grow - MARK_STEP) + 0.5 * past + 0.01 * len(S) / n), S, lp,
                              uv, tris, list(P), quads, trias, n_fix, xyz_r, k_r, rows, H))
    if not looks:
        return "no band of rows round the hole lays out without a fold"
    looks.sort(key=lambda t: t[0])
    why = ""
    for _sc, S, lp, uv, tris, P, quads, trias, n_fix, xyz_r, k_r, rows, H in looks[:MARK_BUILT]:
        got = _build_flat(mesh, cad, S, uv, tris, P, quads, trias, set(lp), n_fix,
                          {i: xyz_r[i] for i in range(len(xyz_r))})
        _trace("band build", len(S), rows, k_r, _sc, got if isinstance(got, str) else "ok")
        if isinstance(got, str):
            why = why or got
            continue
        out, new_ids, P2 = got
        res = ToolResult(True, out, touched=new_ids, frozen_ok=True, on_cad_gap_mm=_gap(cad, P2),
                         note=f"ring band: the rim laid again with {len(xyz_r)} divisions (was {len(rim)}), {k_r} "
                              f"ring(s) round it, {rows} row(s) out to the loop {len(lp)} nodes round (kept, "
                              f"{H:.2f} mm spacing); {len(S)} elements replaced, {len(trias)} triangle(s)")
        res.facts = {"laid": "rings", "rim": [len(rim), len(xyz_r)]}
        return res
    return why or "no band round the hole could be built"


#: the mark tools build this many of their best flat layouts on the surface, the first that holds kept
MARK_BUILT = 4
#: a hole's rim may come out this share off the count its asked size gives (a zone's loop shares the count out); a
#: mark asking only "finer" / "coarser" passes a wider share (count_slack)
MARK_COUNT_SLACK = 0.1
#: a ring band with a ring fewer than asked (no room) weighs this much against its look
MARK_RING_SHORT = 1.5
#: a band's rows growing more than this a row (or its last row against the kept loop) weigh the excess against its look
#: (a 2:1 row doubles its cells along the rim by itself)
MARK_STEP = 1.5


def _hole_zone_sized(mesh, cad, rim: list[int], want: int, rings: int, args) -> ToolResult | str:
    """The hole zone (_o_zone) with the rim's count asked: the result, or why not. Refused when the rim came out
    more than a step from the count asked, or not the way asked (finer / coarser than it was)."""
    n = len(rim)
    if want == n:
        return f"the hole already has {n} elements round"
    got = _o_zone(mesh, cad, rim, max(1, rings), dict(args, rim_count=want))
    if isinstance(got, str):
        return got
    if not got.frozen_ok:
        return "the hole zone moved a node of its loop"
    got.mesh = _mend(got.mesh, cad, got.touched)
    R = mesh.xyz[rim]
    now = _rim_count_at(got.mesh, R.mean(axis=0), float(np.sum(np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1))))
    if now is None:
        return "the hole's rim could not be found again after the zone"
    if abs(now - want) > max(2.0, float(args.get("count_slack") or MARK_COUNT_SLACK) * want) or (now - n) * (want - n) <= 0:
        return f"the zone laid the rim with {now} divisions where {want} were asked (it had {n})"
    got.facts = {"laid": "zone", "rim": [n, now]}
    got.note = f"asked {want} round the hole: " + got.note
    return got


def _rim_count_at(mesh: ShellMesh, c: np.ndarray, per: float) -> int | None:
    """How many elements round the hole (free-edge loop) nearest c whose length is about per."""
    conn = _conn(mesh)
    best = None
    for lp in _loops(conn, frozenset(range(len(conn)))):
        P = mesh.xyz[lp]
        p = float(np.sum(np.linalg.norm(np.roll(P, -1, axis=0) - P, axis=1)))
        if abs(p - per) > 0.25 * per:
            continue
        d = float(np.linalg.norm(P.mean(axis=0) - c))
        if best is None or d < best[0]:
            best = (d, len(lp))
    return None if best is None else best[1]


def _hole_size_free(mesh, cad, args) -> ToolResult:
    """The free route for hole_size: a hole's rim laid again with as many elements round as `size_mm` gives (even; at
    least MARK_HOLE_MIN), round rings of near-square quads from it, the band out to the frozen mesh filled graded."""
    rim = _hole_loop(mesh, args["hole"])
    if rim is None:
        return ToolResult(False, mesh, note="no hole rim (free edge) runs through those nodes")
    h = float(args["size_mm"])
    g = float(args.get("growth") or MARK_GROWTH)
    rings = int(args.get("rings", 2))
    X = mesh.xyz
    R = X[rim]
    per = float(np.sum(np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1)))
    n = max(MARK_HOLE_MIN, int(math.ceil(per / h - 1e-9)))
    n += n % 2
    if n == len(rim):
        return ToolResult(False, mesh, note=f"the hole already has {n} elements round; nothing changed")
    old = per / len(rim)
    # (room for the rings and a transition at most `growth` a row out to the mesh round it, found in two steps)
    reach = rings * h + 3.0 * old
    for _ in range(5):
        got = _hole_area(mesh, cad, rim, reach, args)
        if isinstance(got, str):
            return ToolResult(False, mesh, note=got + "; nothing changed")
        reg, loops, outer, _inner = got
        edge = _loop_spacing(X, list(outer.nodes)) if outer is not None else old
        need = rings * h + abs(edge - h) / (g - 1.0) + 0.5 * edge
        if reach >= need:
            break
        reach = need
    loops_all = _region_boundary(mesh, reg)
    loops_all.sort(key=lambda lp: not lp.outer)
    uv, tris = _flatten(mesh, reg)
    rim_set = set(rim)
    new_xyz = _rim_points(X, rim, n, cad)
    # (the new rim laid flat by the affine map the old rim's own nodes give, plane -> flat)
    c0 = R.mean(axis=0)
    _u, _s, vt = np.linalg.svd(R - c0)
    B = np.c_[(R - c0) @ vt[0], (R - c0) @ vt[1], np.ones(len(R))]
    U = np.asarray([uv[v] for v in rim])
    M = np.linalg.lstsq(B, U, rcond=None)[0]
    new_uv = np.c_[(new_xyz - c0) @ vt[0], (new_xyz - c0) @ vt[1], np.ones(n)] @ M
    loops_uv = []
    for lp in loops_all:
        if set(lp.nodes) & rim_set:
            # (the rim's loop as the region walks it: the new points in the same turn)
            k0 = lp.nodes.index(rim[0])
            same = lp.nodes[(k0 + 1) % len(lp.nodes)] == rim[1 % len(rim)]
            order = list(range(n)) if same else [0] + list(range(n - 1, 0, -1))
            rim_at = (len(loops_uv), order)
            loops_uv.append([(("ring", i), new_uv[i]) for i in order])
        else:
            loops_uv.append([(v, uv[v]) for v in lp.nodes])
    why = _flat_bad(loops_uv)
    if why:
        return ToolResult(False, mesh, note=why + "; nothing changed")
    # (round rings of near-square quads laid out from the new rim, then the band out to the kept mesh filled graded)
    others = [np.asarray([q for _k, q in lp]) for j, lp in enumerate(loops_uv) if j != rim_at[0]]
    ring_uv = _ring_offsets(new_uv, edge, g, others, rings)
    K = len(ring_uv)
    ring_xyz = [_lift(mesh, uv, tris, r_) for r_ in ring_uv]
    if cad is not None:
        ring_xyz = [cad.project(r_) for r_ in ring_xyz]
    extra = np.vstack([new_xyz, *ring_xyz]) if K else new_xyz
    band_uv = list(loops_uv)
    order = rim_at[1]
    if K:
        band_uv[rim_at[0]] = [(("ring", K * n + i), ring_uv[-1][i]) for i in order]
    ring_q = [[("ring", k * n + i), ("ring", k * n + (i + 1) % n), ("ring", (k + 1) * n + (i + 1) % n),
               ("ring", (k + 1) * n + i)] for k in range(K) for i in range(n)]
    why = _flat_bad(band_uv)
    if why:
        return ToolResult(False, mesh, note=why + "; nothing changed")
    frozen = {v for lp in loops_all for v in lp.nodes} - rim_set
    base_past = _limits(mesh)["past"]
    best = None
    why = "gmsh could not fill the area round the hole"
    for got in _graded_fill(band_uv, max(edge, h), g):
        new_pts, Qk, Tk = got
        built, why_b = _built(mesh, cad, reg, uv, tris, (new_pts, ring_q + list(Qk), list(Tk)), extra_xyz=extra)
        if built is None:
            why = why_b
            continue
        out, new_ids, remap, P = built
        if not _frozen_ok(mesh, out, frozen, remap):
            why = "the fill moved a node of the kept mesh"
            continue
        # (the band alone tidied: the rings and the rim stay as laid)
        fixed = _nearest_nodes(out, extra)
        conn = _conn(out)
        band = [e for e in new_ids if not set(conn[e]) <= fixed]
        out = _mend(out, cad, band)
        sm = _smooth(out, cad, {"region": band, "iterations": FREE_SMOOTH_ROUNDS})
        if sm.ok:
            out = sm.mesh
        out, new_ids = _split_past(out, new_ids)
        score = (max(0, _limits(out)["past"] - base_past), _flaws_of(out, new_ids))
        if best is None or score < best[0]:
            best = (score, out, new_ids, P)
    if best is None:
        return ToolResult(False, mesh, note=why + "; nothing changed")
    _score, out, new_ids, P = best
    nq = sum(1 for e in new_ids if e < len(out.quads))
    note = (f"the hole laid again with {n} elements round (it had {len(rim)}), {K} round ring"
            f"{'' if K == 1 else 's'} of quads round it, the area out to the kept mesh graded")
    return ToolResult(True, out, touched=new_ids, frozen_ok=True, on_cad_gap_mm=_gap(cad, P),
                      note=note + f": {nq} quads and {len(new_ids) - nq} triangles made")


#: the most round rings a mark's hole is given
MARK_RINGS_MAX = 6


def _ring_offsets(rim_uv: np.ndarray, edge: float, growth: float, others: list[np.ndarray], rings: int) -> list:
    """Rings laid out from a hole's new rim (flat): each offset out along the rim's normals by its own spacing (so the
    quads come out near square), `rings` of them at least, more (up to MARK_RINGS_MAX) while the spacing is still under
    the kept mesh's `edge` / growth; a ring that would come within about two of its own spacings of another edge of the
    area is not laid. The rings' flat points, innermost first."""
    rim_uv = np.asarray(rim_uv, dtype=float)
    n = len(rim_uv)
    c = rim_uv.mean(axis=0)
    out: list[np.ndarray] = []
    cur = rim_uv
    walls = np.vstack(others) if others else np.zeros((0, 2))
    for k in range(MARK_RINGS_MAX):
        sp = float(np.mean(np.linalg.norm(np.roll(cur, -1, axis=0) - cur, axis=1)))
        if k >= rings and sp * growth >= edge:
            break
        tang = np.roll(cur, -1, axis=0) - np.roll(cur, 1, axis=0)
        nrm = np.c_[tang[:, 1], -tang[:, 0]]
        nrm /= np.maximum(np.linalg.norm(nrm, axis=1)[:, None], 1e-12)
        flip = np.sign(np.sum(nrm * (cur - c), axis=1))
        nrm *= np.where(flip == 0, 1.0, flip)[:, None]
        step = min(sp, edge)
        nxt = cur + nrm * step
        if len(walls):
            d = np.min(np.linalg.norm(nxt[:, None, :] - walls[None, :, :], axis=2), axis=1)
            if float(d.min()) < 1.5 * max(step, min(edge, step * growth)):
                break
        out.append(nxt)
        cur = nxt
        if n < 3:
            break
    return out


def _flaws_of(mesh: ShellMesh, ids) -> int:
    """Triangles among the new elements, and their inside nodes without four elements round them (knots)."""
    conn = _conn(mesh)
    ids = [int(e) for e in ids]
    trias = sum(1 for e in ids if e >= len(mesh.quads))
    deg: dict[int, int] = {}
    for c in conn:
        for v in c:
            deg[v] = deg.get(v, 0) + 1
    edge_n: dict[tuple[int, int], int] = {}
    for c in conn:
        for a, b in zip(c, [*c[1:], c[0]], strict=True):
            k = (min(a, b), max(a, b))
            edge_n[k] = edge_n.get(k, 0) + 1
    free = {v for k, n in edge_n.items() if n == 1 for v in k}
    nodes = {v for e in ids for v in conn[e]} - free
    return trias + sum(1 for v in nodes if deg.get(v, 0) != 4)


def _nearest_nodes(mesh: ShellMesh, P: np.ndarray) -> set[int]:
    """The mesh's nodes at the points P (the nearest to each)."""
    from scipy.spatial import cKDTree
    _d, i = cKDTree(mesh.xyz).query(np.asarray(P, dtype=float).reshape(-1, 3))
    return {int(v) for v in np.atleast_1d(i)}


def _split_past(mesh: ShellMesh, ids) -> tuple[ShellMesh, list[int]]:
    """Each new quad past Nastran's limits cut into the two triangles (along its better diagonal) when neither is past:
    a triangle only where the quad cannot hold. (the mesh, the new elements' ids in it)."""
    from meshpipeline.engines import shell_quality as SQ
    q0 = len(mesh.quads)
    ids = sorted(int(e) for e in ids)
    qs = [e for e in ids if e < q0]
    if not qs:
        return mesh, ids
    Q = np.asarray(mesh.quads).reshape(-1, 4)[qs]
    past = SQ._quad_past(SQ.quad_measures(mesh.xyz, Q))
    drop, trias = [], []
    for e, quad, bad in zip(qs, Q.tolist(), np.asarray(past).tolist(), strict=True):
        if not bad:
            continue
        best = None
        for t1, t2 in (([quad[0], quad[1], quad[2]], [quad[0], quad[2], quad[3]]),
                       ([quad[0], quad[1], quad[3]], [quad[1], quad[2], quad[3]])):
            T = np.asarray([t1, t2])
            if bool(np.any(SQ._tria_past(SQ.tria_measures(mesh.xyz, T)))):
                continue
            m = SQ.tria_measures(mesh.xyz, T)
            worst = float(np.min(m["min_angle_tria"])) if "min_angle_tria" in m else 0.0
            if best is None or worst > best[0]:
                best = (worst, [t1, t2])
        if best is not None:
            drop.append(e)
            trias += best[1]
    if not drop:
        return mesh, ids
    keep_ids = [e for e in ids if e not in set(drop)]
    before = _elem_keys(mesh)
    keep_keys = {k for k, e in before.items() if e not in set(keep_ids)}
    out, _new, _remap = _rebuild(mesh, frozenset(drop), np.zeros((0, 3)), [], trias)
    after = _elem_keys(out)
    return out, sorted(e for k, e in after.items() if k not in keep_keys)


def _elem_keys(mesh: ShellMesh) -> dict[tuple, int]:
    """Each element by its corners' coordinates (rounded to a micrometre): element id."""
    conn = _conn(mesh)
    return {tuple(sorted(tuple(np.round(mesh.xyz[v], 3)) for v in c)): e for e, c in enumerate(conn)}


def changed_elements(before: ShellMesh, after: ShellMesh) -> tuple[list[int], list[int]]:
    """(elements of `after` not in `before`, elements of `before` not in `after`), each element known by its corners'
    coordinates - what a change really touched, whatever it says."""
    kb, ka = _elem_keys(before), _elem_keys(after)
    return sorted(e for k, e in ka.items() if k not in kb), sorted(e for k, e in kb.items() if k not in ka)


MARK_TOOLS: dict[str, dict] = {
    "remesh_sized": {
        "description": "Redo an area at a given element size inside, finer or coarser than what stood there: a "
                       "four-sided block laid as a grid with rows of 2:1 cells out to its frozen edge; a graded free "
                       "refill only when no block fits.",
        "args": {"region": _REGION, "size_mm": {"type": "float", "range": "> 0", "about": "element size inside"},
                 "growth": {"type": "float", "default": MARK_GROWTH, "about": "most growth a row in the transition"},
                 "centre_mm": {"type": "[x, y, z] | None", "default": None,
                               "about": "the spot's middle (default: the region's)"},
                 "core_mm": {"type": "float | None", "default": None,
                             "about": "how far from the middle the new size must reach"},
                 "grid": {"type": "bool", "default": True,
                          "about": "first lay a four-sided block round the spot as a grid with 2:1 rows"}},
        "run": _remesh_sized},
    "hole_size": {
        "description": "Lay a hole's rim again at a given element size (its count round follows), with quad rings "
                       "round it and rows out to a loop of the frozen mesh, the count change in 2:1 cells (the hole "
                       "zone or a ring band); a graded free band only when neither fits.",
        "args": {"hole": {"type": "list[int]", "about": "a node on the hole's rim"},
                 "size_mm": {"type": "float", "range": "> 0", "about": "element size along the rim"},
                 "rings": {"type": "int", "default": 2, "range": "0-4", "about": "quad rings round the hole"},
                 "growth": {"type": "float", "default": MARK_GROWTH, "about": "most growth a row in the transition"},
                 "zone": {"type": "bool", "default": True,
                          "about": "first the structured layouts (hole zone, ring band); False: the free band only"},
                 "count_slack": {"type": "float", "default": MARK_COUNT_SLACK,
                                 "about": "share the rim's count may come out off the count the size gives"}},
        "run": _hole_size},
}
