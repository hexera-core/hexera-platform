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
    """The region's boundary edges (used once inside it) chained into closed loops, in the elements' own direction.

    AILOOP-16: every boundary edge is walked exactly once, and each loop is a run of real edges whose last node is
    joined to its first - also where
      - the outline touches itself at a node (two holes sharing a node, a hole whose rim meets the outer edge, a
        face pinched to a point): a walk that comes back to a node it already holds closes a loop there, so such an
        outline comes out as simple loops that share the node;
      - the elements are not all turned one way (a mesh earlier edits left with a few elements flipped): an edge is
        followed in its element's own direction where it can be, and against it where that is the only way on; the
        finished loop runs the way most of its elements do.
    (Before, both cases gave open runs, and a caller's 'closing edge' was then no edge of the mesh: a KeyError.)
    A region whose elements are turned one way and whose outline never touches itself gets the loops it always got."""
    use = _edge_elems(conn, region)
    nxt: dict[int, list[int]] = {}
    und: dict[int, list[int]] = {}
    for e in region:
        c = conn[e]
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            if len(use[(min(a, b), max(a, b))]) == 1:
                nxt.setdefault(a, []).append(b)
                und.setdefault(a, []).append(b)
                und.setdefault(b, []).append(a)
    done: set[tuple[int, int]] = set()

    def take(a: int) -> int | None:
        for group in (nxt.get(a, ()), und.get(a, ())):
            for b in group:
                if (min(a, b), max(a, b)) not in done:
                    return b
        return None

    def own_way(lp: list[int]) -> list[int]:
        with_it = sum(1 for a, b in zip(lp, lp[1:] + lp[:1], strict=True) if b in nxt.get(a, ()))
        return lp if 2 * with_it >= len(lp) else [lp[0], *lp[:0:-1]]

    loops: list[list[int]] = []
    for a0 in sorted(und):
        while (to := take(a0)) is not None:
            path, at, here = [a0], {a0: 0}, a0
            while to is not None:
                done.add((min(here, to), max(here, to)))
                back = at.get(to)
                if back is None:
                    at[to] = len(path)
                    path.append(to)
                else:                                  # back at a node of this walk: the run since then is a loop
                    loops.append(own_way(path[back:]))
                    for v in path[back + 1:]:
                        del at[v]
                    del path[back + 1:]
                here = to
                to = take(here)
            if len(path) > 1:                          # (an edge that ends nowhere - three elements on one edge)
                loops.append(path)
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

    # (dropped elements of more than one kind - two faces laid as one panel -: each new element like the dropped one
    # nearest it, so each side keeps its own thickness, mid-surface and part)
    likes = None
    dl = sorted(drop)
    if len({(float(mesh.wall[e]), mesh.mid[e], mesh.part[e]) for e in dl}) > 1:
        conn0 = _conn(mesh)
        oc = np.asarray([mesh.xyz[conn0[e]].mean(axis=0) for e in dl])
        nc = np.asarray([xyz[list(c)].mean(axis=0) for c in list(quads) + list(trias)]).reshape(-1, 3)
        likes = [dl[int(np.argmin(np.linalg.norm(oc - p, axis=1)))] for p in nc]
    order_new = [None] * len(old_order)
    k_ = 0
    for i, e in enumerate(old_order):
        if e is None:
            order_new[i] = like if likes is None else likes[k_]
            k_ += 1

    def pick(arr):
        return [arr[e] if e is not None else arr[order_new[i]] for i, e in enumerate(old_order)]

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
    cad = _fast(cad)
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
    else:
        # (a long thin area - a strip with a notch, a fillet run along a groove - takes its corners at its two far
        # ends, two each, whatever turns its long sides have; any other area takes the four turns that are sharp and
        # leave opposite sides of like length. The other way is the fallback when the first will not lay.)
        asp = _strip_shape(mesh, reg, lp)[0] if L >= 6 else 0.0
        if asp <= STRIP_ASPECT and len(lp.corners) == 3:
            ci = sorted(lp.corners)
            return _rows_tri(mesh, cad, reg, [[nodes[(ci[k] + j) % L] for j in range((ci[(k + 1) % 3] - ci[k]) % L + 1)]
                                              for k in range(3)], set(nodes))
        ways = []
        if asp > STRIP_ASPECT:
            ways.append(("at the strip's two far ends", _strip_corners(mesh, reg, lp)))
        if len(lp.corners) >= 4:
            ways.append(("at its sharpest turns", _four_corners(mesh, reg, lp)))
        if asp <= STRIP_ASPECT and len(lp.corners) >= 4:
            ways.append(("at the area's two far ends", _strip_corners(mesh, reg, lp)))
        ways = [(w, sorted(c)) for w, c in ways if len(set(c)) == 4]
        if not ways:
            return ToolResult(False, mesh, note=f"the region's boundary has {len(lp.corners)} corners and is no long "
                                                f"strip (length {asp:.1f} times its width); rows need four corners "
                                                "(or three: a Y of three blocks)")
        first = None
        for k, (why, ci) in enumerate(ways):
            if any(ci == c for _w, c in ways[:k]):
                continue
            res = _rows_at(mesh, cad, reg, lp, ci, args, None)
            if res.ok:
                res.note += f" (corners {why}" + (f"; {ways[0][0]}: {first.note[:300]})" if first else ")")
                return res
            first = first or res
        return first
    return _rows_at(mesh, cad, reg, lp, ci, args, given)


def _rows_at(mesh, cad, reg: frozenset[int], lp: Loop, ci: list[int], args: dict, given) -> ToolResult:
    """remesh_rows with its four corners (positions in lp.nodes, in loop order) chosen."""
    nodes = lp.nodes
    L = len(nodes)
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
    cand = list(lp.corners)
    if len(cand) <= 4:
        return sorted(cand)
    uv, _t = _flatten(mesh, reg)
    U = np.asarray([uv[v] for v in lp.nodes])
    if len(cand) > CORNER_CANDIDATES:
        # (the sharpest turns laid flat, wherever they sit round the loop - not the first ones met)
        n_ = len(U)

        def turn(i):
            d1, d2 = U[i] - U[(i - 1) % n_], U[(i + 1) % n_] - U[i]
            c = float(d1 @ d2) / max(float(np.linalg.norm(d1) * np.linalg.norm(d2)), 1e-300)
            return math.acos(max(-1.0, min(1.0, c)))
        cand = sorted(cand, key=turn, reverse=True)[:CORNER_CANDIDATES]

    conn = _conn(mesh)
    t = _turns(mesh, conn, _node_elems(conn), reg, lp.nodes)
    X = mesh.xyz
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(X[np.roll(lp.nodes, -1)] - X[lp.nodes], axis=1))])
    per = float(s[-1])

    def score(ix):
        # (the flat-map quadrilateral's area, times how alike opposite sides are in length and how near a right
        # angle each corner turns: a staircase's inner steps and four turns bunched at one end both lose)
        P = U[list(ix)]
        area = abs(0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])))
        ln = [float(s[ix[(k + 1) % 4]] - s[ix[k]]) % per for k in range(4)]
        bal = (min(ln[0], ln[2]) / max(ln[0], ln[2], 1e-12)) * (min(ln[1], ln[3]) / max(ln[1], ln[3], 1e-12))
        turn = float(np.mean([0.5 + 0.5 * min(1.0, t[i] / 90.0) for i in ix]))
        return area * math.sqrt(bal) * turn

    return sorted(max(itertools.combinations(sorted(cand), 4), key=score))


# ------------------------------------------------------------------------------------------------ four-sided areas
#: four_sided_area: a side may bend this much at a node along it (degrees, in the surface) and still be one side
SIDE_TURN_DEG = 40.0
#: four_sided_area: each corner turns at least this much (else the area is three-sided there)
CORNER_MIN_DEG = 25.0
#: four_sided_area: the most elements an area grows to
FOUR_SIDED_MAX = 3000
#: four_sided_area: a layer that leaves a side bent may take up to this many more layers to straighten it
FOUR_SIDED_LOOKAHEAD = 2
#: rows: the region's four corners are picked from this many of its sharpest turns
CORNER_CANDIDATES = 12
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


# ------------------------------------------------------------------------------------------------ rows laid in space
#: rows laid in space: passes of smoothing along the surface after the new nodes are put on it (each pass kept only
#: when it leaves no more folds and no more cells past Nastran's limits)
SURF_SMOOTH_ROUNDS = 4
#: rows laid in space: a point goes onto the old elements' surface through the nearest this many of their triangles
SURF_NEAR_TRIS = 8
#: where rows are laid, in turn: in space first; on the flat map when that folds
LAY_MODES = ("3d", "flat")
#: a rows layout with more than this share of its elements folded is given up without the fold smoothing
FOLD_GIVE_UP = 0.15
_LAY_SAY = {"3d": "laid in space", "flat": "laid flat"}


def _lay_said(mode: str, whys: list[str]) -> str:
    """The note's tail on where the rows were laid (and why not the first way)."""
    if mode == "3d":
        return " (laid in space on the surface)"
    return " (laid flat" + (f"; {'; '.join(whys)}" if whys else "") + ")"


class _XYZ:
    """node -> its xyz (the layout coordinates of rows laid in space)."""

    def __init__(self, X: np.ndarray):
        self.X = X

    def __getitem__(self, v) -> np.ndarray:
        return self.X[int(v)]


def _tri_closest(P: np.ndarray, A: np.ndarray, B: np.ndarray, C: np.ndarray) -> np.ndarray:
    """Each point's closest point on its triangle (row by row: P, A, B, C all (n, 3))."""
    def seg(a, b):
        d = b - a
        t = np.clip(np.einsum("ij,ij->i", P - a, d) / np.maximum(np.einsum("ij,ij->i", d, d), 1e-300), 0.0, 1.0)
        return a + t[:, None] * d
    E = [seg(A, B), seg(B, C), seg(C, A)]
    D = np.stack([np.linalg.norm(e - P, axis=1) for e in E], axis=1)
    k = np.argmin(D, axis=1)
    edge = np.choose(k[:, None], E)
    n = np.cross(B - A, C - A)
    nn = np.einsum("ij,ij->i", n, n)
    ok = nn > 1e-300
    t = np.where(ok, np.einsum("ij,ij->i", P - A, n) / np.where(ok, nn, 1.0), 0.0)
    Q = P - t[:, None] * n
    # (inside the triangle: every edge sees Q on its inner side)
    inside = ok.copy()
    for a, b in ((A, B), (B, C), (C, A)):
        inside &= np.einsum("ij,ij->i", np.cross(b - a, Q - a), n) >= 0
    return np.where(inside[:, None], Q, edge)


def _onto_tris(X: np.ndarray, T: np.ndarray, P: np.ndarray) -> np.ndarray:
    """Points put on a triangle surface (X nodes, T triangles): each to its closest point on the nearest triangles."""
    from scipy.spatial import cKDTree
    P = np.asarray(P, dtype=float).reshape(-1, 3)
    if not len(P) or not len(T):
        return P.copy()
    _d, idx = cKDTree(X[T].mean(axis=1)).query(P, k=min(SURF_NEAR_TRIS, len(T)))
    idx = np.asarray(idx).reshape(len(P), -1)
    out, best = P.copy(), np.full(len(P), math.inf)
    for j in range(idx.shape[1]):
        tri = T[idx[:, j]]
        Q = _tri_closest(P, X[tri[:, 0]], X[tri[:, 1]], X[tri[:, 2]])
        d = np.linalg.norm(Q - P, axis=1)
        w = d < best
        out[w], best[w] = Q[w], d[w]
    return out


def _proj(cad, P: np.ndarray, faces=None) -> np.ndarray:
    """cad.project, for the mid-surface one gmsh call per face for all the points (not one per point), and only onto
    `faces` when given (the faces the region lies on: a point inside a narrow groove never lands on the far wall)."""
    P = np.asarray(P, dtype=float).reshape(-1, 3)
    if cad is None or not len(P):
        return P.copy()
    if not isinstance(cad, MidSurface):
        return np.asarray(cad.project(P), dtype=float).reshape(-1, 3)
    return _mid_nearest(cad, P, faces)[0]


def _proj_faces(cad, P: np.ndarray) -> np.ndarray:
    """cad.faces_at, batched as _proj for the mid-surface."""
    P = np.asarray(P, dtype=float).reshape(-1, 3)
    if not isinstance(cad, MidSurface):
        return np.asarray(cad.faces_at(P))
    return _mid_nearest(cad, P, None)[1]


def _mid_nearest(cad, P: np.ndarray, faces=None) -> tuple[np.ndarray, np.ndarray]:
    """MidSurface.nearest with one gmsh call per face for all the points it may be nearest to (same answer)."""
    g = cad._gmsh
    prev = g.model.getCurrent() if g.model.list() else None
    g.model.setCurrent(cad.model)
    try:
        tags = [t for t in cad.faces if faces is None or t in faces] or list(cad.faces)
        Bx = np.asarray([cad.box[t] for t in tags])
        D = np.linalg.norm(np.maximum(0, np.maximum(Bx[None, :, :3] - P[:, None, :], P[:, None, :] - Bx[None, :, 3:])),
                           axis=2)
        order = np.argsort(D, axis=1)
        out, best = P.copy(), np.full(len(P), math.inf)
        face = np.zeros(len(P), dtype=np.int64)
        rows = np.arange(len(P))
        for r in range(len(tags)):
            col = order[:, r]
            live = D[rows, col] < best
            if not live.any():
                break
            for j in np.unique(col[live]).tolist():
                sel = np.flatnonzero(live & (col == j))
                q = np.asarray(g.model.getClosestPoint(2, tags[j], P[sel].ravel().tolist())[0], dtype=float)
                q = q.reshape(-1, 3)
                d = np.linalg.norm(q - P[sel], axis=1)
                w = d < best[sel]
                out[sel[w]], best[sel[w]], face[sel[w]] = q[w], d[w], tags[j]
        return out, face
    finally:
        if prev:
            g.model.setCurrent(prev)


class _FastCad(MidSurface):
    """The same mid-surface (its gmsh model shared), its nearest points found with one gmsh call per face for all the
    points (_mid_nearest) instead of one call per point: what every project / faces_at of the rows tools runs on."""

    def __init__(self, cad: MidSurface):  # noqa: D107 - (no new model: the old one's fields)
        self.__dict__.update(cad.__dict__)

    def nearest(self, P: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        return _mid_nearest(self, np.atleast_2d(np.asarray(P, dtype=float)).reshape(-1, 3), None)


def _fast(cad):
    """cad as a _FastCad when it is the mid-surface (else as it is)."""
    return _FastCad(cad) if type(cad) is MidSurface else cad


class _Lay:
    """Where a rows layout is drawn. mode "3d": in space on the nodes' own xyz (a Coons patch from the four sides in
    3D); its new points go onto the old elements' surface, then onto the mid-surface faces the region lies on, then
    a few passes of smoothing along the surface - no flat map, so a strongly curved area cannot fold from being laid
    flat. mode "flat": on the region's flat map (_flatten), lifted back through it."""

    def __init__(self, mesh: ShellMesh, cad, reg: frozenset[int], mode: str = "3d"):
        self.mesh, self.cad, self.reg, self.mode = mesh, cad, frozenset(reg), mode
        self._faces = None
        if mode == "flat":
            self.uv, self.tris = _flatten(mesh, self.reg)
        else:
            self.uv, self.tris = _XYZ(mesh.xyz), None
            conn = _conn(mesh)
            T = []
            for e in sorted(self.reg):
                c = conn[e]
                T += [[c[0], c[1], c[2]], [c[0], c[2], c[3]]] if len(c) == 4 else [list(c)]
            self.T = np.asarray(T, dtype=np.int64).reshape(-1, 3)

    def faces(self):
        if self._faces is None and isinstance(self.cad, MidSurface):
            conn = _conn(self.mesh)
            C = np.asarray([self.mesh.xyz[conn[e]].mean(axis=0) for e in sorted(self.reg)])
            self._faces = {int(f) for f in np.asarray(_proj_faces(self.cad, C)).ravel()}
        return self._faces

    def onto(self, P: np.ndarray, cad: bool = True) -> np.ndarray:
        """Points near the region put on the surface (3d mode): on the old elements, then (cad) on the mid-surface."""
        P = _onto_tris(self.mesh.xyz, self.T, P)
        return _proj(self.cad, P, self.faces()) if cad and self.cad is not None else P

    def lift(self, pts) -> np.ndarray:
        """Layout points -> 3D points on the surface."""
        if not len(pts):
            return np.zeros((0, 3))
        if self.mode == "flat":
            P = _lift(self.mesh, self.uv, self.tris, np.asarray(pts, dtype=float).reshape(-1, 2))
            return _proj(self.cad, P) if self.cad is not None else P
        return self.onto(np.asarray(pts, dtype=float).reshape(-1, 3))

    def unlift(self, P: np.ndarray) -> np.ndarray:
        """3D points on the surface -> layout points."""
        P = np.asarray(P, dtype=float)
        if self.mode == "flat":
            return _unlift(self.mesh, self.uv, self.tris, P) if len(P) else np.zeros((0, 2))
        return P.reshape(-1, 3).copy()


class _FlatLay(_Lay):
    """A flat _Lay on a flat map already made."""

    def __init__(self, mesh: ShellMesh, cad, reg: frozenset[int], uv, tris):
        self.mesh, self.cad, self.reg, self.mode = mesh, cad, frozenset(reg), "flat"
        self._faces = None
        self.uv, self.tris = uv, tris


def _relax_on_surface(lay: _Lay, reg: frozenset[int], P: np.ndarray, quads: list, trias: list, n_fixed: int = 0
                      ) -> np.ndarray:
    """New points of a layout laid in space (P, already on the surface; mesh index len(xyz) + i; the first n_fixed
    stay) smoothed along the surface: each pass moves them to their edge neighbours' middle and back onto the surface;
    a pass is kept only when it leaves no more folds, no more cells past Nastran's limits and no smaller corner."""
    from meshpipeline.engines import shell_quality as SQ
    mesh = lay.mesh
    n0 = len(mesh.xyz)
    mv = list(range(n0 + n_fixed, n0 + len(P)))
    if not mv or not SURF_SMOOTH_ROUNDS:
        return P
    allX = np.vstack([mesh.xyz, P])
    conn = _conn(mesh)
    C = np.asarray([mesh.xyz[conn[e]].mean(axis=0) for e in reg])
    N = np.asarray([_normal(mesh.xyz[conn[e]]) for e in reg])
    elems = [list(c) for c in quads + trias]
    ref = []
    for c in elems:
        n_ = N[int(np.argmin(np.linalg.norm(C - allX[c].mean(axis=0), axis=1)))]
        ref.append(n_ if float(_normal(allX[c]) @ n_) >= 0 else -n_)
    nb: dict[int, set[int]] = {v: set() for v in mv}
    for c in elems:
        for k, v in enumerate(c):
            if v in nb:
                nb[v] |= {c[k - 1], c[(k + 1) % len(c)]}
    NB = [sorted(nb[v]) for v in mv]
    Q = np.asarray([c for c in elems if len(c) == 4], dtype=np.int64).reshape(-1, 4)
    T = np.asarray([c for c in elems if len(c) == 3], dtype=np.int64).reshape(-1, 3)

    def score(Y):
        jac = [_min_jac(Y[c], ref[i]) for i, c in enumerate(elems)]
        past = 0
        if len(Q):
            past += int(SQ._quad_past(SQ.quad_measures(Y, Q)).sum())
        if len(T):
            past += int(SQ._tria_past(SQ.tria_measures(Y, T)).sum())
        return (sum(1 for j in jac if j <= 0.05), past, -round(min(jac), 3))

    s0 = score(allX)
    moved = False
    for _ in range(SURF_SMOOTH_ROUNDS):
        # (between passes the nodes go onto the old elements only - cheap; onto the mid-surface once at the end)
        Y = allX.copy()
        Y[mv] = np.asarray([allX[w].mean(axis=0) for w in NB])
        Y[mv] = lay.onto(Y[mv], cad=False)
        s = score(Y)
        if s > s0:
            break
        allX, s0, moved = Y, s, True
    if moved and lay.cad is not None:
        Y = allX.copy()
        Y[mv] = lay.onto(allX[mv])
        if score(Y) <= score(np.vstack([mesh.xyz, P])):
            return Y[n0:]
        return P
    return allX[n0:]


def _finish_rows(lay: _Lay, reg: frozenset[int], P: np.ndarray, quads: list, trias: list, n_fixed: int = 0):
    """_finish for a rows layout: laid in space, its new points are first smoothed along the surface. A layout with
    more than FOLD_GIVE_UP of its elements folded is given up at once (smoothing mends a few folds, not a layout
    whose corners are wrong - and each round costs a closest-point call per node)."""
    if lay.mode != "flat":
        P = _relax_on_surface(lay, reg, P, quads, trias, n_fixed)
    mesh = lay.mesh
    allX = np.vstack([mesh.xyz, P])
    conn = _conn(mesh)
    C = np.asarray([mesh.xyz[conn[e]].mean(axis=0) for e in reg])
    N = np.asarray([_normal(mesh.xyz[conn[e]]) for e in reg])
    elems = _orient(mesh, reg, [list(c) for c in quads + trias], allX)
    bad = sum(1 for c in elems if _min_jac(allX[c], N[int(np.argmin(np.linalg.norm(C - allX[c].mean(axis=0), axis=1)))])
              <= 0.05)
    if elems and bad > FOLD_GIVE_UP * len(elems):
        return None, (f"{bad} of {len(elems)} element(s) would fold on the surface (the layout does not suit the "
                      "area: its corners or counts)")
    cad = _OnFaces(lay.cad, lay.faces()) if isinstance(lay.cad, MidSurface) else lay.cad
    return _finish(mesh, cad, reg, P, quads, trias, n_fixed=n_fixed)


class _OnFaces:
    """The mid-surface's project kept to the faces the region lies on (the fold smoothing's projections: a point
    near the region never needs the whole part searched, and a point in a narrow groove never lands on its far wall)."""

    def __init__(self, cad, faces):
        self.cad, self.on = cad, faces

    def project(self, P: np.ndarray) -> np.ndarray:
        return _proj(self.cad, P, self.on)


# ------------------------------------------------------------------------------------------------ rows with transitions
def _arc(P: np.ndarray) -> np.ndarray:
    d = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))])
    return d / max(float(d[-1]), 1e-300)


def _along(P: np.ndarray, sP: np.ndarray, s: float) -> np.ndarray:
    """The point a share s of the way along polyline P (sP: its nodes' shares, rising), clamped to its ends."""
    n = len(sP)
    if s <= sP[0]:
        return P[0].astype(float)
    if s >= sP[-1]:
        return P[n - 1].astype(float)
    i = min(int(np.searchsorted(sP, s, side="right")), n - 1)
    d = sP[i] - sP[i - 1]
    w = (s - sP[i - 1]) / d if d > 0 else 0.0
    return (1.0 - w) * P[i - 1] + w * P[i]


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
    """How many of the layout's cells (keys -> (u, v) flat, or xyz laid in space, by pts_of) are past Nastran's
    limits (or turned over)."""
    from meshpipeline.engines import shell_quality as SQ
    keys = sorted({k for c in quads + trias for k in c}, key=repr)
    ix = {k: i for i, k in enumerate(keys)}
    X = np.zeros((len(keys), 3))
    for k, i in ix.items():
        p = np.asarray(pts_of(k), dtype=float).ravel()
        X[i, :len(p)] = p
    n = 0
    if quads:
        Q = np.asarray([[ix[k] for k in c] for c in quads], dtype=np.int64)
        n += int(SQ._quad_past(SQ.quad_measures(X, Q)).sum())
    if trias:
        T = np.asarray([[ix[k] for k in c] for c in trias], dtype=np.int64)
        n += int(SQ._tria_past(SQ.tria_measures(X, T)).sum())
    return n


def _lay_best(sides, at, pts: list, split: bool = True, t_first: int = 1, quick: bool = False, flat=None
              ) -> tuple | str:
    """_lay_rows over ROW_LAYOUTS: the first layout whose cells (flat, at(key) -> (u, v)) hold Nastran's limits,
    else the one with the fewest past them. Its new points are appended to pts; returns its result or why none.
    When BOTH pairs of opposite sides differ, the area is cut in two across (_lay_split). t_first: layouts that
    spread the change over at least this many rows are tried first (a count change spread over 2-3 rows)."""
    if flat is not None and split:
        # (a strip whose long sides step in at notches: cut across at the steps into blocks, rows on through them)
        got = _lay_strip(sides, at, flat, pts)
        if not isinstance(got, str):
            return got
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


#: rows in a strip: an inward step of a long side (a notch) turning at least this much is cut across from there
STRIP_STEP_DEG = 40.0


def _pick4(F: np.ndarray, must: list[int], min_turn: float = 25.0) -> list[int] | None:
    """Four corner positions of a closed loop laid flat (F: its points in order): of its sharpest turns and the
    positions in must, the four whose quadrilateral is largest times how alike opposite sides are times how near a
    right angle they turn."""
    import itertools
    n = len(F)
    if n < 4:
        return None
    d1 = F - np.roll(F, 1, axis=0)
    d2 = np.roll(F, -1, axis=0) - F
    c = np.sum(d1 * d2, axis=1) / np.maximum(np.linalg.norm(d1, axis=1) * np.linalg.norm(d2, axis=1), 1e-300)
    t = np.degrees(np.arccos(np.clip(c, -1.0, 1.0)))
    cand = sorted(set(must) | {int(k) for k in np.argsort(-t)[:CORNER_CANDIDATES - len(set(must))] if t[k] >= min_turn})
    if len(cand) < 4:
        cand = sorted(set(cand) | {int(k) for k in np.argsort(-t)[:4]})
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(np.vstack([F, F[:1]]), axis=0), axis=1))])
    per = float(s[-1])

    def score(ix):
        P = F[list(ix)]
        area = abs(0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])))
        ln = [float(s[ix[(k + 1) % 4]] - s[ix[k]]) % per for k in range(4)]
        bal = (min(ln[0], ln[2]) / max(ln[0], ln[2], 1e-12)) * (min(ln[1], ln[3]) / max(ln[1], ln[3], 1e-12))
        return area * math.sqrt(bal) * float(np.mean([0.5 + 0.5 * min(1.0, t[i] / 90.0) for i in ix]))

    return sorted(max(itertools.combinations(cand, 4), key=score))


def _lay_strip(sides, at, flat: dict, pts: list) -> tuple | str:
    """A strip whose long sides step inward at notches: cut straight across from each inward step to the other long
    side, so the strip becomes a row of four-sided blocks, each laid by _lay_best (rows along, a count change by
    template rows, a block whose both pairs differ cut again). The cuts are shared, so the rows run on through them and
    each notch is a step in the row count between two blocks, never a corner of the whole. flat: mesh node -> (u, v)
    on the region's flat map (where the steps are). sides: four chains in loop order. Returns (quads, trias, info),
    or why not (no step, or a block that will not lay)."""
    ln = [sum(float(np.linalg.norm(np.asarray(at(b), dtype=float) - np.asarray(at(a), dtype=float)))
              for a, b in zip(s[:-1], s[1:], strict=True)) for s in sides]
    if max(ln[0] + ln[2], ln[1] + ln[3]) <= STRIP_ASPECT * min(ln[0] + ln[2], ln[1] + ln[3]):
        return "no inward step: the area is no long strip"
    if ln[1] + ln[3] > ln[0] + ln[2]:
        sides = sides[1:] + sides[:1]
    A, E1, B, E0 = sides
    loop = A + E1[1:] + B[1:] + E0[1:-1]
    F = np.asarray([flat[k] for k in loop], dtype=float)
    sgn = 1.0 if float(np.sum(F[:, 0] * np.roll(F[:, 1], -1) - np.roll(F[:, 0], -1) * F[:, 1])) > 0 else -1.0

    def inward(ch, i):
        p0, p1, p2 = (np.asarray(flat[ch[i + d]], dtype=float) for d in (-1, 0, 1))
        d1, d2 = p1 - p0, p2 - p1
        cr = float(d1[0] * d2[1] - d1[1] * d2[0])
        c = float(d1 @ d2) / max(float(np.linalg.norm(d1) * np.linalg.norm(d2)), 1e-300)
        return cr * sgn < 0 and math.degrees(math.acos(max(-1.0, min(1.0, c)))) >= STRIP_STEP_DEG

    FA = np.asarray([flat[k] for k in A], dtype=float)
    FB = np.asarray([flat[k] for k in B], dtype=float)
    cuts = set()
    for i in range(1, len(A) - 1):
        if inward(A, i):
            j = 1 + int(np.argmin(np.linalg.norm(FB[1:-1] - FA[i], axis=1)))
            cuts.add((i, j))
    for j in range(1, len(B) - 1):
        if inward(B, j):
            i = 1 + int(np.argmin(np.linalg.norm(FA[1:-1] - FB[j], axis=1)))
            cuts.add((i, j))
    # (in order along the strip: A runs one way, B the other; a cut that would cross or touch the last one is dropped)
    keep: list[tuple[int, int]] = []
    for i, j in sorted(cuts):
        if not keep or (i > keep[-1][0] and j < keep[-1][1]):
            keep.append((i, j))
    if not keep:
        return "no inward step on the strip's long sides"
    if len(keep) > STRIP_BLOCKS_MAX - 1:
        return f"{len(keep) + 1} blocks; the strip's sides step too often to cut it across at each step"
    n0 = len(pts)
    ring_flat: dict = {}

    def h_at(ch, i):
        P = [np.asarray(at(ch[k]), dtype=float) for k in (max(0, i - 1), i, min(len(ch) - 1, i + 1))]
        return 0.5 * (float(np.linalg.norm(P[1] - P[0])) + float(np.linalg.norm(P[2] - P[1])))

    # (each cut's count: its length over the spacing there, nudged by one so the block before it has an even edge
    # count - all quads - where that is the nearer way)
    cut_keys = []
    prev = (0, len(B) - 1)                 # (the strip's first end: A[0] and B[-1] meet E0)
    first_edge = len(E0) - 1
    for i, j in keep:
        pa, pb = np.asarray(at(A[i]), dtype=float), np.asarray(at(B[j]), dtype=float)
        L = float(np.linalg.norm(pb - pa))
        x = L / max(0.5 * (h_at(A, i) + h_at(B, j)), 1e-9)
        tot = (i - prev[0]) + (prev[1] - j) + first_edge
        n = max(1, int(round(x)))
        if (tot + n) % 2:
            n = min((m for m in (n - 1, n + 1) if m >= 1), key=lambda m: abs(m - x))
        fa, fb = np.asarray(flat[A[i]], dtype=float), np.asarray(flat[B[j]], dtype=float)
        keys = [A[i]]
        for k in range(1, n):
            pts.append(pa + (pb - pa) * k / n)
            keys.append(("ring", len(pts) - 1))
            ring_flat[len(pts) - 1] = fa + (fb - fa) * k / n
        keys.append(B[j])
        cut_keys.append(keys)
        prev, first_edge = (i, j), n

    def fl(k):
        return ring_flat[k[1]] if isinstance(k, tuple) and k[0] == "ring" and k[1] in ring_flat else flat[k]

    blocks = []
    bounds = [(0, len(B) - 1, None)] + [(i, j, c) for (i, j), c in zip(keep, cut_keys, strict=True)] + \
        [(len(A) - 1, 0, None)]
    for b in range(len(bounds) - 1):
        (i0, j0, c0), (i1, j1, c1) = bounds[b], bounds[b + 1]
        chains = [A[i0:i1 + 1], E1 if c1 is None else c1, B[j1:j0 + 1], E0 if c0 is None else c0[::-1]]
        lk = chains[0] + chains[1][1:] + chains[2][1:] + chains[3][1:-1]
        joints = [0, len(chains[0]) - 1, len(chains[0]) + len(chains[1]) - 2,
                  len(chains[0]) + len(chains[1]) + len(chains[2]) - 3]
        ci = _pick4(np.asarray([fl(k) for k in lk], dtype=float), joints, STRIP_STEP_DEG)
        if ci is None:
            del pts[n0:]
            return f"block {b + 1} of the cut strip has too few edges"
        Lk = len(lk)
        bs = [[lk[(ci[k] + q) % Lk] for q in range((ci[(k + 1) % 4] - ci[k]) % Lk + 1)] for k in range(4)]
        got = _lay_best(bs, at, pts, quick=True)
        if isinstance(got, str):
            del pts[n0:]
            return f"block {b + 1} of {len(bounds) - 1} of the cut strip: {got}"
        blocks.append(got)
    quads = [q for g in blocks for q in g[0]]
    trias = [t for g in blocks for t in g[1]]
    cells = {c: sum(g[2]["cells"].get(c, 0) for g in blocks) for c in ("11", "42", "31", "21")}
    info = {"along": len(A) - 1, "across": max(len(E0), len(E1)) - 1, "fine": 0,
            "transition_rows": sum(g[2]["transition_rows"] for g in blocks), "cells": cells,
            "ratio": max(g[2]["ratio"] for g in blocks), "strip": (len(blocks), len(quads), len(trias))}
    return quads, trias, info


#: rows in a strip cut at its steps: at most this many blocks
STRIP_BLOCKS_MAX = 12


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
    if info.get("strip"):
        nb, nq, nt = info["strip"]
        return (f"a strip cut across at its {nb - 1} notch step(s) into {nb} blocks of rows ({nq} quads"
                + (f", {nt} triangle(s))" if nt else ")")
                + (f", {info['transition_rows']} template row(s) take the count changes" if info["transition_rows"]
                   else ""))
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
    row fits. Laid in space first (_Lay "3d"), on the flat map only if that folds."""
    n0 = len(mesh.xyz)

    def idx(key):
        return n0 + key[1] if isinstance(key, tuple) else int(key)

    whys = []
    # (a strip whose long sides step in at notches: cut across at the steps into blocks, rows on through them)
    X = mesh.xyz
    ln = [float(np.sum(np.linalg.norm(np.diff(X[s], axis=0), axis=1))) for s in sides]
    strip_flat = None
    if max(ln[0] + ln[2], ln[1] + ln[3]) > STRIP_ASPECT * min(ln[0] + ln[2], ln[1] + ln[3]):
        strip_flat = _flatten(mesh, reg)[0]
    for mode in LAY_MODES:
        lay = _Lay(mesh, cad, reg, mode)
        pts: list = []

        def at(k, lay=lay, pts=pts):
            return pts[k[1]] if isinstance(k, tuple) else lay.uv[k]
        got = _lay_best(sides, at, pts, flat=strip_flat)
        if isinstance(got, str):
            res = _rows_transition_gmsh(mesh, cad, reg, sides, frozen)
            res.note += f" (no template rows: {got})"
            return res
        quads, trias, info = got
        fin, why = _finish_rows(lay, reg, lay.lift(pts), [[idx(k) for k in q] for q in quads],
                                [[idx(k) for k in t] for t in trias])
        if fin is None:
            whys.append(f"{_LAY_SAY[mode]}: {why}")
            continue
        out, new_ids, remap, P = fin
        return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                          on_cad_gap_mm=_gap(cad, P),
                          note=f"{len(reg)} elements replaced by {_rows_note(info)}" + _lay_said(mode, whys))
    res = _rows_transition_gmsh(mesh, cad, reg, sides, frozen)
    res.note += f" (template rows: {'; '.join(whys)})"
    return res


def _rows_tri(mesh, cad, reg: frozenset[int], sides: list[list[int]], frozen: set[int]) -> ToolResult:
    """Rows in a three-sided area: the Y layout (_lay_tri), laid in space first (flat if that folds), its edge kept."""
    n0 = len(mesh.xyz)

    def idx(key):
        return n0 + key[1] if isinstance(key, tuple) else int(key)

    whys = []
    for mode in LAY_MODES:
        lay = _Lay(mesh, cad, reg, mode)
        pts: list = []
        got = _lay_tri(sides, lambda k, lay=lay, pts=pts: pts[k[1]] if isinstance(k, tuple) else lay.uv[k], pts)
        if isinstance(got, str):
            return ToolResult(False, mesh, note=got + "; nothing changed")
        quads, trias, info = got
        fin, why = _finish_rows(lay, reg, lay.lift(pts), [[idx(k) for k in q] for q in quads],
                                [[idx(k) for k in t] for t in trias])
        if fin is None:
            whys.append(f"{_LAY_SAY[mode]}: {why}")
            continue
        out, new_ids, remap, P = fin
        return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                          on_cad_gap_mm=_gap(cad, P),
                          note=f"{len(reg)} elements replaced by {_rows_note(info)}" + _lay_said(mode, whys))
    return ToolResult(False, mesh, note=f"three-sided rows: {'; '.join(whys)}; nothing changed")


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
#: may_resplit_side: a side whose longest edge is more than this many times its shortest may be spaced again evenly
SIDE_UNEVEN = 2.5
#: may_resplit_side: side changes built and judged (after the mend) before the best is taken
RESPLIT_TRIES = 4


def _spacing_ratio(P: np.ndarray) -> float:
    """A chain's longest edge over its shortest (1 for even spacing)."""
    d = np.linalg.norm(np.diff(np.asarray(P, dtype=float), axis=0), axis=1)
    return float(d.max() / max(float(d.min()), 1e-12)) if len(d) else 1.0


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
        # (a side whose spacing is very uneven may also keep its count and be spaced again evenly: rows would
        # inherit the unevenness and go past the taper / angle limits)
        uneven = _spacing_ratio(X[sides[k]]) > SIDE_UNEVEN
        for n in range(1, hi + 1):
            if n == m[k] and not uneven:
                continue
            m2 = list(m)
            m2[k] = n
            c = _row_cost(m2)
            if nsides:
                f_, g_ = max(n, m_far), min(n, m_far)
                if _row_counts(f_, g_, taken) is None:
                    continue
                c += 100.0 * ((n + m_far) % 2) + 3.0 * abs(n - m_far) / taken
            if c < base or n == m[k]:
                opts.append((c + (0.5 if n == m[k] else 0.0), k, n, lay, nsides, taken))
    if not opts:
        return "no side change makes the rows plainer"
    opts.sort(key=lambda o: o[0])
    # (a very unevenly spaced side spaced again evenly to its opposite side's count - plain columns - is always
    # among those tried)
    tries = opts[:RESPLIT_TRIES]
    tries += [o for o in opts[RESPLIT_TRIES:] if o[2] == m[(o[1] + 2) % 4]
              and _spacing_ratio(X[sides[o[1]]]) > SIDE_UNEVEN][:1]
    why, best, misses = "", None, []
    past_was = _past_of(mesh, sorted(reg))
    for _c, k, n, lay, nsides, taken in tries:
        got = _resplit_lay(mesh, cad, reg, sides, k, n, lay, nsides, taken)
        if not isinstance(got, ToolResult):
            why = why or got
            continue
        # (judged as apply_tool will: the new elements after the mend, against the old ones they replace)
        was = past_was + (_past_of(mesh, lay) if lay else 0)
        now = _past_of(_mend(got.mesh, cad, got.touched), got.touched)
        if now <= was:
            return got
        misses.append((now - was, k, n))
        if best is None or now - was < best[0]:
            best = (now - was, got, k, n)
    # (the two nearest misses' count changes spread over more rows beyond: a template cell squeezed into one row is
    # what usually stands past the taper / angle limits)
    for _d, k, n in sorted(misses)[:2] if relay < RELAY_ROWS_MAX else ():
        if best is not None and best[0] <= 0:
            break
        for r in range(relay + 1, RELAY_ROWS_MAX + 1):
            nb = _beyond_rows(conn, ee, ne, reg, sides[k], r)
            if nb is None or not nb[1]:
                break
            lay, nsides, taken = nb
            if _row_counts(max(n, len(nsides[2]) - 1), min(n, len(nsides[2]) - 1), taken) is None:
                continue
            got = _resplit_lay(mesh, cad, reg, sides, k, n, lay, nsides, taken)
            if not isinstance(got, ToolResult):
                continue
            was = past_was + _past_of(mesh, lay)
            now = _past_of(_mend(got.mesh, cad, got.touched), got.touched)
            if now - was < best[0]:
                best = (now - was, got, k, n)
            if now <= was:
                break
    if best is not None:
        return best[1]
    return why


def _even_keep_steps(P: np.ndarray, n: int) -> np.ndarray:
    """n even elements along polyline P (shares of its length, 0..1), except that its sharp turns (a notch's steps,
    STRIP_STEP_DEG or more) stay nodes: each piece between them gets its share of the n, at least one."""
    s = _arc(P)
    K = []
    for i in range(1, len(P) - 1):
        d1, d2 = P[i] - P[i - 1], P[i + 1] - P[i]
        c = float(d1 @ d2) / max(float(np.linalg.norm(d1) * np.linalg.norm(d2)), 1e-300)
        if math.degrees(math.acos(max(-1.0, min(1.0, c)))) >= STRIP_STEP_DEG:
            K.append(i)
    if not K or n < len(K) + 1:
        return np.linspace(0.0, 1.0, n + 1)
    b = [0] + K + [len(P) - 1]
    ln = np.asarray([s[b[k + 1]] - s[b[k]] for k in range(len(b) - 1)])
    want = ln / max(float(ln.sum()), 1e-300) * n
    c = np.maximum(1, np.floor(want)).astype(int)
    while c.sum() < n:
        c[int(np.argmax(want - c))] += 1
    while c.sum() > n:
        j = int(np.argmax(np.where(c > 1, c - want, -np.inf)))
        c[j] -= 1
    out = [0.0]
    for k in range(len(b) - 1):
        out += list(np.linspace(s[b[k]], s[b[k + 1]], c[k] + 1)[1:])
    return np.asarray(out)


def _resplit_lay(mesh, cad, reg, sides, k, n, lay, nsides, taken) -> ToolResult | str:
    """One resplit tried: side k to n elements, the rows beyond (lay, nsides) relaid. Laid in space first (the area
    and the rows beyond as one); flat if that folds (each laid flat on its own: a fold across a bend between them is
    avoided)."""
    X = mesh.xyz
    S = sides[k]
    o = sides[(k + 2) % 4]
    if n == len(o) - 1 and _spacing_ratio(X[o]) <= SIDE_UNEVEN:
        fr = 1.0 - _arc(X[o])[::-1]                          # (the opposite side's spacing: columns run straight)
    else:
        fr = _even_keep_steps(X[S], n)
    S3 = X[S]
    Sp = np.asarray([_along(S3, _arc(S3), float(s)) for s in fr[1:-1]]).reshape(-1, 3)
    if cad is not None and len(Sp):
        Sp = _proj(cad, Sp)
    new_side = [S[0]] + [("S", i) for i in range(len(Sp))] + [S[-1]]
    blocks = [[new_side if j == k else sides[j] for j in range(4)]]
    if nsides:
        blocks.append([new_side] + nsides[1:])
    big = frozenset(reg | set(lay))
    n0, nS = len(X), len(Sp)
    whys, fin, mode = [], None, None
    # (a strip: its flat map, the resplit side's new nodes put along the old side's there, so notch steps are found)
    ln = [float(np.sum(np.linalg.norm(np.diff(X[s], axis=0), axis=1))) for s in sides]
    sflat = None
    if max(ln[0] + ln[2], ln[1] + ln[3]) > STRIP_ASPECT * min(ln[0] + ln[2], ln[1] + ln[3]):
        uv0 = _flatten(mesh, reg)[0]
        Us = np.asarray([uv0[v] for v in S], dtype=float)
        sflat = dict(uv0)
        sflat.update({("S", i): _along(Us, _arc(S3), float(s)) for i, s in enumerate(fr[1:-1])})
    for mode in LAY_MODES:
        if mode == "flat":
            maps = [_Lay(mesh, cad, reg, "flat")] + ([_Lay(mesh, cad, frozenset(lay), "flat")] if nsides else [])
        else:
            maps = [_Lay(mesh, cad, big, "3d")] * len(blocks)
        quads, trias, P_all, infos = [], [], [], []
        off = nS
        for bi, (sd, lb) in enumerate(zip(blocks, maps, strict=True)):
            pts: list = []
            Suv = lb.unlift(Sp)

            def at(key, lb=lb, Suv=Suv, pts=pts):
                if isinstance(key, tuple):
                    return Suv[key[1]] if key[0] == "S" else pts[key[1]]
                return lb.uv[key]

            got = _lay_best(sd, at, pts, t_first=taken if bi else 1, flat=None if bi else sflat)
            if isinstance(got, str):
                return ("the rows beyond: " if bi else "") + got
            P = lb.lift(pts)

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
        fin, why = _finish_rows(maps[0], big, P, quads, trias, n_fixed=nS)
        if fin is not None:
            break
        whys.append(f"{_LAY_SAY[mode]}: {why}")
    if fin is None:
        return "; ".join(whys)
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
                      note=f"{len(reg)} elements replaced by {_rows_note(infos[0])}; side {k} "
                           + (f"spaced again evenly ({n} elements; its edges ran {_spacing_ratio(X[S]):.1f} to 1)"
                              if n == len(S) - 1 else f"resplit {len(S) - 1} -> {n} elements")
                           + (extra or " (it is the mesh's free edge)") + _lay_said(mode, whys))


# ------------------------------------------------------------------------------------------------ strips
#: strip_rows: the most elements a strip's face flood takes
STRIP_MAX = 1500
#: strip_rows: a closed band whose widest part is more than this many times its narrowest gets no rows round it
BAND_WIDTH_SPREAD = 2.5


def _face_flood(mesh: ShellMesh, cad, seeds: list[int], limit: int = STRIP_MAX, all_faces: bool = False,
                face_out: dict | None = None) -> frozenset[int]:
    """The connected elements of the seeds' mid-surface face (the face most seeds lie on - or, all_faces, of every face
    a seed lies on), walked edge to edge; face_out, when given, gets each element's face."""
    conn = _conn(mesh)
    X = mesh.xyz
    ee = _edge_elems(conn)
    if cad is None or not hasattr(cad, "faces_at"):
        return frozenset(seeds)
    F = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in seeds]))).ravel()
    vals, cnt = np.unique(F, return_counts=True)
    f0 = int(vals[int(np.argmax(cnt))])
    fs = {int(v) for v in vals} if all_faces else {f0}
    face = {e: int(f) for e, f in zip(seeds, F.tolist(), strict=True)} if face_out is None else face_out
    face.update({e: int(f) for e, f in zip(seeds, F.tolist(), strict=True)})
    got: set[int] = set()
    todo = [e for e in seeds if face[e] in fs]
    while todo and len(got) < limit:
        batch = sorted({e for e in todo if e not in got and e not in face})
        if batch:
            Fb = cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in batch]))
            face.update(zip(batch, (int(f) for f in np.asarray(Fb).ravel()), strict=True))
        nxt = []
        for e in todo:
            if e in got or face[e] not in fs:
                continue
            got.add(e)
            c = conn[e]
            for k in range(len(c)):
                a, b = c[k], c[(k + 1) % len(c)]
                nxt += [x for x in ee[(min(a, b), max(a, b))] if x not in got]
        todo = nxt
    return frozenset(got)


def _geo_from(mesh: ShellMesh, reg: frozenset[int], seeds) -> dict[int, float]:
    """Distance (mm) from the seed nodes to every node of the region, walked along its element edges (Dijkstra): the
    length measured in the surface, however it bends."""
    import heapq
    conn = _conn(mesh)
    X = mesh.xyz
    adj: dict[int, set[int]] = {}
    for e in reg:
        c = conn[e]
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
    D = {int(s): 0.0 for s in seeds}
    todo = [(0.0, int(s)) for s in seeds]
    heapq.heapify(todo)
    while todo:
        d, a = heapq.heappop(todo)
        if d > D.get(a, math.inf):
            continue
        for b in adj.get(a, ()):
            nd = d + float(np.linalg.norm(X[b] - X[a]))
            if nd < D.get(b, math.inf):
                D[b] = nd
                heapq.heappush(todo, (nd, b))
    return D


def _strip_shape(mesh: ShellMesh, reg: frozenset[int], lp: Loop) -> tuple[float, int, int, float, dict]:
    """How long and thin the region is, measured in the surface: (length over width, the two end positions in
    lp.nodes, the width, distances from the first end). The ends are the two edge nodes farthest apart walking
    inside the region (the ends of its middle line, whatever notches its sides have); width = area / length."""
    conn = _conn(mesh)
    X = mesh.xyz
    nodes = lp.nodes
    D0 = _geo_from(mesh, reg, [nodes[0]])
    i0 = max(range(len(nodes)), key=lambda k: D0.get(nodes[k], -1.0))
    D1 = _geo_from(mesh, reg, [nodes[i0]])
    j0 = max(range(len(nodes)), key=lambda k: D1.get(nodes[k], -1.0))
    length = D1.get(nodes[j0], 0.0)
    area = sum(0.5 * float(np.linalg.norm(np.cross(X[c][1] - X[c][0], X[c][-1] - X[c][0])))
               * (2.0 if len(c) == 4 else 1.0) for c in (conn[e] for e in reg))
    # (width: the area over the length, or twice the farthest any node sits from the edge when that is more - a
    # triangle or a blob is wide in the middle, a strip is not)
    Db = _geo_from(mesh, reg, nodes)
    width = max(area / max(length, 1e-9), 2.0 * max(Db.values(), default=0.0))
    return length / max(width, 1e-9), i0, j0, width, D1


#: a region whose length (along its middle, in the surface) is over this many times its width is a strip: its four
#: corners sit two at each far end, whatever notches or steps its long sides have
STRIP_ASPECT = 4.0


def _strip_corners(mesh: ShellMesh, reg: frozenset[int], lp: Loop) -> list[int]:
    """Four corners of a strip's one loop, two at each end: the ends are the two edge nodes farthest apart walking in
    the surface; at each, the strongest pair of turns, one either side, within about 1.5 strip widths of it
    (positions in lp.nodes, in loop order). A pointed end gives its tip as one of the two."""
    conn = _conn(mesh)
    nodes = lp.nodes
    L = len(nodes)
    if L < 6:
        return []
    _asp, i0, j0, width, D1 = _strip_shape(mesh, reg, lp)
    t = _turns(mesh, conn, _node_elems(conn), reg, nodes)
    out = []
    Dj = _geo_from(mesh, reg, [nodes[j0]])
    for c, D in ((i0, D1), (j0, Dj)):
        side = []
        for step in (-1, 1):
            cand, k = [], c
            for _ in range(L // 2 - 1):
                cand.append(k)
                k = (k + step) % L
                if D.get(nodes[k], math.inf) > 1.5 * width:
                    break
            side.append(cand)
        # (one corner on each side of the far point, the strongest pair of turns; ties go to the pair nearer the end)
        pairs = [(a, b) for a in side[0] for b in side[1] if a != b]
        if not pairs:
            return []
        a, b = max(pairs, key=lambda ab: (round(t[ab[0]] + t[ab[1]], 1),
                                          -D.get(nodes[ab[0]], 0.0) - D.get(nodes[ab[1]], 0.0)))
        if max(t[a], t[b]) < CORNER_TURN_DEG:
            # (a rounded end, no corner on it: its end side gets as many elements as the strip is across, centred on
            # the far point - the rows then run round the end's curve)
            h = float(np.mean([np.linalg.norm(mesh.xyz[nodes[(c + d + 1) % L]] - mesh.xyz[nodes[(c + d) % L]])
                               for d in range(-3, 3)]))
            n = max(2, min(len(side[0]) + len(side[1]) - 2, int(round(width / max(h, 1e-9)))))
            # (the window of about that count, round the far point, whose two ends sit evenly off the strip's middle
            # line: as far from the other end, as sharply turned)
            Dfar = Dj if c == i0 else D1
            wins = [((c + s) % L, (c + s + m) % L, m) for m in (n - 1, n, n + 1) if m >= 2 for s in range(-m, 1)]
            a, b, _m = min(wins, key=lambda w: (abs(Dfar.get(nodes[w[0]], 0.0) - Dfar.get(nodes[w[1]], 0.0))
                                                + 0.5 * h * abs(w[2] - n) - 0.01 * h * (t[w[0]] + t[w[1]])))
        out += [a, b]
    if len(set(out)) != 4:
        return _four_corners(mesh, reg, lp) if len(lp.corners) >= 4 else []
    return sorted(out)


def _strip_rows(mesh, cad, args) -> ToolResult:
    cad = _fast(cad)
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
    n0 = len(X)

    def idx(key):
        return n0 + key[1] if isinstance(key, tuple) else int(key)

    whys = []
    for mode in LAY_MODES:
        lay = _Lay(mesh, cad, band, mode) if mode != "flat" else _FlatLay(mesh, cad, band, uv, tris)
        cu = lay.uv
        pts: list = [cu[f0] + (cu[coarse[0]] - cu[f0]) * j / nv for j in range(1, nv)]
        seam = [f0] + [("ring", i) for i in range(len(pts))] + [coarse[0]]
        sides = [fine + [f0], seam, (coarse + [coarse[0]])[::-1], seam[::-1]]

        def at(key, pts=pts, cu=cu):
            return pts[key[1]] if isinstance(key, tuple) else cu[key]

        got = _lay_best(sides, at, pts)
        if isinstance(got, str):
            return ToolResult(False, mesh, regions=[Region(band)], note=f"band rows: {got}; nothing changed")
        quads, trias, info = got
        fin, why = _finish_rows(lay, band, lay.lift(pts), [[idx(k) for k in qq] for qq in quads],
                                [[idx(k) for k in t] for t in trias])
        if fin is None:
            whys.append(f"{_LAY_SAY[mode]}: {why}")
            continue
        out, new_ids, remap, P = fin
        return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, set(fine) | set(coarse), remap),
                          on_cad_gap_mm=_gap(cad, P), regions=[Region(band)],
                          note=f"closed band of {len(band)} elements replaced by {_rows_note(info)} (round the band)"
                               + _lay_said(mode, whys))
    return ToolResult(False, mesh, regions=[Region(band)], note=f"band rows: {'; '.join(whys)}; nothing changed")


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
JUNCTION_SECONDS_MAX = 120.0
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
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(U, axis=0), axis=1))])
    chord = float(np.linalg.norm(U[-1] - U[0]))
    if n > 4 and s[-1] > 2.0 * STRIP_ASPECT * chord:
        # (a strip running off from the line: its far end's sharpest turns are candidates too, whatever their turn)
        far = 1 + int(np.argmax(np.linalg.norm(U[1:-1] - 0.5 * (U[0] + U[-1]), axis=1)))
        near = [k for k in turn if np.linalg.norm(U[k] - U[far]) <= 1.5 * chord]
        cand = sorted(set(cand) | {far} | set(sorted(near, key=lambda k: -turn[k])[:4]))

    def score(ij):
        # (the quadrilateral's area with the chain's ends, times how alike opposite sides are: the line against the
        # far side, the two sides off the line against each other)
        P = U[[0, ij[0], ij[1], n - 1]]
        area = abs(0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1])))
        a, f, b = float(s[ij[0]]), float(s[ij[1]] - s[ij[0]]), float(s[-1] - s[ij[1]])
        bal = (min(a, b) / max(a, b, 1e-12)) * (min(f, chord) / max(f, chord, 1e-12))
        return area * math.sqrt(bal)

    return max(itertools.combinations(sorted(cand), 2), key=score)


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
    lays = {"flat": _FlatLay(mesh, cad, reg, uv, tris)}
    for mode, n in [(md, n) for md in LAY_MODES for n in cand[:JUNCTION_TRIES]]:
        if mode != LAY_MODES[0] and best is not None:
            break
        if mode not in lays:
            lays[mode] = _Lay(mesh, cad, reg, mode)
        lay = lays[mode]
        cu = lay.uv
        # (the line's nodes: n even steps round the CAD line, starting next to the first loop's first node)
        a0 = lps[0][0]
        f0 = float(s0[int(np.argmin(np.linalg.norm(poly[:-1] - X[a0], axis=1)))])
        J3 = np.asarray([_along(poly, s0, (f0 + i / n) % 1.0) for i in range(n)])
        if cad is not None and on_line:
            J3 = cad.to_line(J3, fs[0], fs[1])
        Ju = _unlift(mesh, uv, tris, J3)                               # (flat: which way round each loop runs)
        pts: list = [np.asarray(u, dtype=float) for u in lay.unlift(J3)]          # (J node i = ("ring", i))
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
            i0 = int(np.argmin([np.linalg.norm(j_at[key] - cu[c0]) for key in jo]))
            jo = jo[i0:] + jo[:i0]
            nv = nvs[k]
            b0 = len(pts)
            pts.extend(cu[c0] + (pts[jo[0][1]] - cu[c0]) * t / nv for t in range(1, nv))
            seam = [c0] + [("ring", b0 + t) for t in range(nv - 1)] + [jo[0]]

            def at(key, pts=pts, cu=cu):
                return pts[key[1]] if isinstance(key, tuple) else cu[key]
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
        P = np.vstack([J3.reshape(-1, 3), lay.lift(pts[n:])])
        n0 = len(X)

        def idx(key, n0=n0):
            return n0 + key[1] if isinstance(key, tuple) else int(key)
        fin, why = _finish_rows(lay, reg, P, [[idx(x) for x in q] for q in quads],
                                [[idx(x) for x in t] for t in trias], n_fixed=n)
        if fin is not None and mode == "3d":
            notes = notes + ["laid in space on the surface"]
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
    cad = _fast(cad)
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
    best, tried, best_mode = None, [], None
    gap_was = _elem_gap(mesh, cad, sorted(reg))
    past_was = _past_of(mesh, sorted(reg))
    lay_maps: dict = {}
    import time
    t0 = time.monotonic()
    lays = {"flat": _FlatLay(mesh, cad, reg, uv, tris)}
    for mode, n in [(md, n) for md in LAY_MODES for n in cand]:
        if mode != LAY_MODES[0] and best is not None:
            break
        if time.monotonic() - t0 > (JUNCTION_SECONDS if best is not None else JUNCTION_SECONDS_MAX):
            tried.append("further counts not tried (time)")
            break
        if mode not in lays:
            lays[mode] = _Lay(mesh, cad, reg, mode)
        sp = lays[mode]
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
        Jc = Juv if sp.mode == "flat" else sp.unlift(Jp)
        J = [A] + [("J", i) for i in range(len(Jp))] + [B]

        def at_j(key, Juv=Juv):                 # (flat: gmsh's free fill)
            return Juv[key[1]] if isinstance(key, tuple) else uv[key]

        def at_c(key, Jc=Jc, cu=sp.uv):         # (where the rows are laid)
            return Jc[key[1]] if isinstance(key, tuple) else cu[key]

        def lifted_flat(pts):
            P = _lift(mesh, uv, tris, np.asarray(pts).reshape(-1, 2)) if len(pts) else np.zeros((0, 3))
            return _proj(cad, P) if len(P) else P

        def lifted(pts, sp=sp):
            return sp.lift(pts)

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
                    return pts[key[1]] if isinstance(key, tuple) and key[0] == "ring" else at_c(key)
                got = _lay_best([ch[:i + 1], ch[i:j + 1], ch[j:], line], at, pts)
                if not isinstance(got, str):
                    mine.append((0, got[0], got[1], lifted(pts), f"side {k + 1}: {_rows_note(got[2])}",
                                 set(), {}, set(), _flat_past(at, got[0], got[1]), _cells_in(got[2])))
                else:
                    bad = f"side {k + 1}: {got}"
                nb = beyond[k]
                if nb is not None and (j - i != n or _spacing_ratio(X[ch[i:j + 1]]) > SIDE_UNEVEN):
                    # (a far side of another count, or of very uneven spacing, laid again at the line's spacing)
                    lay, nsides, taken = nb
                    far = ch[i:j + 1]
                    ffr = frac if k == 0 else 1.0 - frac[::-1]
                    F3 = X[far]
                    Fp = np.asarray([_along(F3, _arc(F3), float(x)) for x in ffr[1:-1]]).reshape(-1, 3)
                    Fp = _proj(cad, Fp) if len(Fp) else Fp
                    Fuv = sp.unlift(Fp) if len(Fp) else np.zeros((0, 2))
                    nf = [far[0]] + [("F", k, x) for x in range(len(Fp))] + [far[-1]]
                    pts2: list = []

                    def at2(key, pts=pts2, Fuv=Fuv):
                        if isinstance(key, tuple) and key[0] == "F":
                            return Fuv[key[2]]
                        return pts[key[1]] if isinstance(key, tuple) and key[0] == "ring" else at_c(key)
                    g1 = _lay_best([ch[:i + 1], nf, ch[j:], line], at2, pts2)
                    g2 = None
                    if not isinstance(g1, str) and nsides is not None:
                        key_l = (sp.mode, frozenset(lay))
                        if key_l not in lay_maps:
                            lay_maps[key_l] = _Lay(mesh, cad, key_l[1], sp.mode)
                        sp2 = lay_maps[key_l]
                        Fuv2 = sp2.unlift(Fp) if len(Fp) else np.zeros((0, 2))
                        pts3: list = []

                        def at3(key, pts=pts3, Fuv2=Fuv2, uv2=sp2.uv):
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
                            P2 = sp2.lift(pts3)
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
                        return pts[key[1]] if isinstance(key, tuple) and key[0] == "ring" else at_c(key)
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
                    mine.append((1, Qr, Tr, lifted_flat(nuv),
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
            fdrop = frozenset(drop)
            if sp.mode != "flat" and fdrop != reg:
                if ("all", fdrop) not in lay_maps:
                    lay_maps[("all", fdrop)] = _Lay(mesh, cad, fdrop, sp.mode)
                fl = lay_maps[("all", fdrop)]
            else:
                fl = sp
            fin, why_f = _finish_rows(fl, fdrop, P, quads, trias, n_fixed=base_r)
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
                best_mode = sp.mode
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
                           + f" (it had {len(path) - 1} staircase edges); " + "; ".join(notes)
                           + (" (rows laid in space on the surface)" if best_mode == "3d" else ""))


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


def _layers_asked(args, lp=None) -> int:
    """washer_layers asked: an int (every hole), or a dict {a hole's rim node id - any node of its rim in the mesh
    passed in, as int or str: 1 or 2, "default": 1 or 2 (else 1)}. With lp (a rim's nodes): that hole's, capped at
    the try's _layers_cap; without: the most any hole asks."""
    wl = args.get("washer_layers", 1)
    if not isinstance(wl, dict):
        n = int(wl)
    elif lp is None:
        n = max([int(wl.get("default", 1))] + [int(v) for v in wl.values()])
    else:
        n = next((int(wl[k]) for v in lp for k in (v, str(v)) if k in wl), int(wl.get("default", 1)))
    return min(n, int(args.get("_layers_cap", 2)))


def _set_hole_rings(mesh, cad, args) -> ToolResult:
    rim = _hole_loop(mesh, args["hole"])
    if rim is None:
        return ToolResult(False, mesh, note="no hole rim (free edge) runs through those nodes")
    # (one ring - the washer - unless more are asked for)
    rings = int(args.get("rings", 1))
    if not 1 <= rings <= 6:
        return ToolResult(False, mesh, note="rings must be 1 to 6")
    wl = args.get("washer_layers", 1)
    if any(v not in (1, 2) for v in (wl.values() if isinstance(wl, dict) else [wl])):
        return ToolResult(False, mesh, note="washer_layers must be 1 or 2 (or a dict of them by rim node id)")
    panel_why = ""
    if (rings == 1 and args.get("o_grid", True) and args.get("zone", True)
            and args.get("panel", True) and cad is not None and hasattr(cad, "faces_at")):
        # (first the whole panel as one grid, every hole of it with one concentric ring - the washer, as wide as the
        # user asks if they do: each hole's count by the rule first, then the box that passes best; two layers if
        # asked, else - or where they do not fit - one, told; a washer's outer edge a rounded square, else - where
        # that folds or passes worse, holes close together - round)
        layers = _layers_asked(args)
        tries = [(layers, True), (layers, False)] + ([(1, True), (1, False)] if layers == 2 else [])
        tries = [(lay, cf, sq) for lay, cf in tries for sq in (WASHER_SQUARE, 2.0)]
        past0 = _limits(mesh)["past"]
        for lay, cf, sq in tries:
            if sq == 2.0 and WASHER_SQUARE == 2.0:
                continue
            got = _panel_grid(mesh, cad, rim, dict(args, _layers_cap=lay, _count_first=cf, _square=sq))
            _trace("panel try", lay, cf, sq, got if isinstance(got, str) else _limits(got.mesh)["past"])
            if isinstance(got, str):
                panel_why = got
            elif not got.frozen_ok:
                panel_why = "the panel's grid moved a node of the panel's edge"
            elif _limits(got.mesh)["past"] <= past0 or args.get("allow_more_past", False):
                if sq == 2.0:
                    got.note += " (the washers' outer edges round: a rounded square did not fit here)"
                if lay < layers:
                    got.note += (" (one washer layer, not the two asked: two did not fit here - "
                                 f"{panel_why or 'their cells would be thinner than 1:3'})")
                return got
            else:
                panel_why = "the panel's grid left more elements past Nastran's limits"
        if args.get("sub_panel", True) and not args.get("ring_width_mm"):
            # (then the hole's own four-sided area of the panel, bounded by the panel's mesh lines: the same grid and
            # washer, the rest of the panel left as it is)
            got = _sub_panel(mesh, cad, rim, args, tries, past0)
            if isinstance(got, ToolResult):
                got.note += f" (the whole panel could not be laid as one grid: {panel_why})"
                return got
            panel_why += f"; nor the hole's own area of it: {got}"
        if args.get("keep_ring", True) and not args.get("ring_width_mm"):
            # (then the ring the hole has kept as it stands, the knots and triangles beside it boxed off and each
            # box laid in plain rows)
            got = _rows_beside(mesh, cad, rim, args)
            if isinstance(got, ToolResult):
                got.note += f" (the whole panel could not be laid as one grid: {panel_why})"
                return got
            panel_why += f"; nor the mesh beside the hole's ring in rows: {got}"
            if not got.startswith("the hole has no full ring"):
                # (a ring that stands is never laid again rougher: the rings-and-refill below would lay it again)
                return ToolResult(False, mesh, note="the hole's ring is left as it stands - no washer could be laid "
                                                    "cleanly round it: " + panel_why)
    if args.get("panel_only", False):
        return ToolResult(False, mesh, note="the panel's grid was refused: " + (panel_why or "it was not tried"))
    res = _hole_rings_local(mesh, cad, rim, rings, dict(args, _no_square=True) if panel_why else args)
    if panel_why:
        res.note += f" (the small zone only - the whole panel could not be laid as one grid: {panel_why})"
    return res


def _hole_rings_local(mesh, cad, rim: list[int], rings: int, args) -> ToolResult:
    """The hole's rings laid in a zone round it only (the whole panel's grid did not fit)."""
    X = mesh.xyz
    R = X[rim]
    spacing = float(np.mean(np.linalg.norm(np.roll(R, -1, axis=0) - R, axis=1)))
    w = float(args.get("ring_width_mm") or spacing)
    why = ""
    base = _limits(mesh)["past"]
    # (a hole with no full ring yet is judged on triangles, limits, the gap and shape - not on its knots: a ring's
    # own structured knots never keep it ringless)
    ringless = not _full_rings(mesh, rim)
    o_why = []
    zone_why = ""
    group_why = ""
    sector_why = ""
    if args.get("o_grid", True) and not args.get("ring_width_mm") and args.get("zone", True):
        # (a hole with a full ring or more whose rings meet the mesh outside with triangles or knots: the rings
        # stay, the band past them is laid again with one all-quad count-change row)
        got = _ring_band(mesh, cad, rim, args)
        if isinstance(got, ToolResult) and got.frozen_ok:
            got.mesh = _mend(got.mesh, cad, got.touched)
            if _limits(got.mesh)["past"] <= base or args.get("allow_more_past", False):
                return got
    if args.get("o_grid", True) and not args.get("ring_width_mm") and args.get("zone", True):
        # (a rim crossed by face lines - a hole on a bead - first: one O-grid sector per face, the rings running on
        # across the lines)
        got = _sector_zone(mesh, cad, rim, rings, args)
        if isinstance(got, str):
            sector_why = got
        elif not got.frozen_ok:
            sector_why = "the sectored zone moved a node of its edge"
        else:
            got.mesh = _mend(got.mesh, cad, got.touched)
            if _limits(got.mesh)["past"] <= base or args.get("allow_more_past", False):
                return got
            sector_why = "the sectored zone left more elements past Nastran's limits"
    # (_no_square - the washer route was tried first and refused: the routes that set the hole in a square of rows,
    # a ring fanned out to a box, are not laid in its place; the concentric rings and refill below still are)
    square = not args.get("_no_square", False)
    if (square and args.get("o_grid", True) and not args.get("ring_width_mm") and args.get("zone", True)
            and args.get("group", True)):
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
    if square and args.get("o_grid", True) and not args.get("ring_width_mm") and args.get("zone", True):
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
        if zone_why.startswith(ZONE_ALREADY) and not ringless:
            # (the mesh round the hole is already cleaner than any zone: the rougher routes below would only spoil it)
            return ToolResult(False, mesh, note=zone_why + "; nothing changed")
    # (then box-in-box: a geometric box round the hole, an all-quad O-grid block inside, the band outside filled
    # free - the box size and count with the fewest triangles and knots in the band; the free rings + refill only
    # when no box works)
    if square and args.get("o_grid", True) and not args.get("ring_width_mm"):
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
            elif not _not_worse(mesh, got, rim, ringless):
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
                if not _not_worse(mesh, got, rim, ringless):
                    why = "the rings and refill would leave the area round the hole knottier than it is"
                    continue
                if past <= base:
                    got.note += (f" (no box-in-box: {o_why[0]})" if o_why else "") + (
                        f" (no structured zone: {zone_why})" if zone_why else "")
                    return got
                if best is None or past < best[0]:
                    best = (past, got)
    o_note = (f" (no box-in-box: {o_why[0]})" if o_why else "") + (
        f" (no structured zone: {zone_why})" if zone_why else "") + (
        f" (no sectored zone: {sector_why})" if sector_why and not sector_why.startswith(("no face", "fewer than"))
        else "")
    if best is not None:
        best[1].note += o_note
        return best[1]
    return ToolResult(False, mesh, note=why + "; nothing changed" + o_note)


# ------------------------------------------------------------------------------------------------ whole-panel grid
#: the whole-panel grid (the reference layout): the hole's panel - its face part out to the feature lines or free
#: edges round it - of fewer than PANEL_MAX elements is laid again whole as one grid
PANEL_MAX = 4000
#: ... a node of the panel's outer loop turning at least this much (degrees, flat; over up to three edges each way, so
#: a rounded corner counts) is one of its four corners
PANEL_CORNER_DEG = 50.0
#: ... a fifth turn this sharp, or a turn inwards this sharp, and the panel is not four-sided
PANEL_FIFTH_DEG = 60.0
#: ... a hole's box leaves at least this share of a cell between the hole and each of its sides (else a cell bigger)
PANEL_BOX_ROOM = 0.35
#: ... or this share, for a box centred on the hole within a quarter cell (a small hole in a box of two)
PANEL_BOX_TIGHT = 0.15
#: ... first tried: a box leaving the washer at least this share of a cell deep at each side's middle (where the
#: panel and the holes round it leave room)
PANEL_BOX_DEEP = 0.6
#: ... and at most this deep (a deeper washer's spokes grow long and thin: the smaller box then)
PANEL_BOX_DEEP_MAX = 1.3


def _flat_area(P: np.ndarray) -> float:
    return 0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1]))


def _panel_corners(O: np.ndarray) -> list[int] | None:
    """A flat closed loop's (counter-clockwise) four corners for a grid: its sharpest left turns (each measured over
    one to three edges each way, so a rounded corner counts), at least PANEL_CORNER_DEG and four nodes apart;
    positions in loop order. None when it has fewer, a fifth of PANEL_FIFTH_DEG or a turn inwards that sharp."""
    n = len(O)
    if n < 8:
        return None
    turn = np.full(n, -360.0)
    for w in (1, 2, 3):
        a = O - np.roll(O, w, axis=0)
        b = np.roll(O, -w, axis=0) - O
        t = np.degrees(np.arctan2(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0], np.sum(a * b, axis=1)))
        if w == 1 and float(-t.min()) >= PANEL_FIFTH_DEG:
            return None
        turn = np.maximum(turn, t)
    chosen: list[int] = []
    for k in np.argsort(-turn, kind="stable").tolist():
        if turn[k] < PANEL_CORNER_DEG:
            break
        if all(min(abs(k - j), n - abs(k - j)) > 3 for j in chosen):
            chosen.append(k)
    if len(chosen) < 4 or (len(chosen) > 4 and turn[chosen[4]] >= PANEL_FIFTH_DEG):
        return None
    return sorted(chosen[:4])


def _grid_locate(G: np.ndarray, Q: np.ndarray) -> np.ndarray | None:
    """Points Q (flat) as fractional grid indices (i + s, j + t) of the grid G (nu + 1, nv + 1, 2), through the cell
    (two triangles) each lies in; None when one lies in none."""
    from scipy.spatial import cKDTree
    nv = G.shape[1] - 1
    C = 0.25 * (G[:-1, :-1] + G[1:, :-1] + G[1:, 1:] + G[:-1, 1:]).reshape(-1, 2)
    tree = cKDTree(C)
    out = np.zeros((len(Q), 2))
    for q_i, q in enumerate(Q):
        found = None
        for c in np.atleast_1d(tree.query(q, k=min(12, len(C)))[1]).tolist():
            i, j = divmod(int(c), nv)
            p00, p10, p11, p01 = G[i, j], G[i + 1, j], G[i + 1, j + 1], G[i, j + 1]
            for (a, b, cc), conv in (((p00, p10, p11), 0), ((p00, p11, p01), 1)):
                M = np.array([b - a, cc - a]).T
                try:
                    l1, l2 = np.linalg.solve(M, q - a)
                except np.linalg.LinAlgError:
                    continue
                if min(l1, l2, 1 - l1 - l2) >= -1e-9:
                    found = (i + l1 + l2, j + l2) if conv == 0 else (i + l1, j + l1 + l2)
                    break
            if found:
                break
        if found is None:
            return None
        out[q_i] = found
    return out


#: a washer's rim nodes slid along the rim (shares of the rim's spacing tried each way, a few rounds) until its cells are
#: as far inside Nastran's limits as they go - the box and the grid never move
WASHER_SLIDES = (0.3, 0.15, 0.06)
WASHER_SLIDE_ROUNDS = 4


def _washer_tune(P: np.ndarray, Rp: np.ndarray, Bx: np.ndarray) -> tuple[np.ndarray, int]:
    """One washer laid flat: rim P (closed, counter-clockwise), its new rim nodes Rp facing the box nodes Bx in turn.
    Each rim node (but those on a sharp corner of the hole) slid along the rim, keeping their order, while that
    brings fewer cells past Nastran's limits, then less taper and fewer narrow corners. (rim nodes, cells past)."""
    from meshpipeline.engines import shell_quality as SQ
    n = len(Rp)
    Pc = np.vstack([P, P[:1]])
    seg = np.linalg.norm(np.diff(Pc, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    L = float(cum[-1])
    if L <= 0 or n < 3:
        return Rp, 0

    def at(t):
        t = t % L
        k = min(int(np.searchsorted(cum, t, side="right") - 1), len(P) - 1)
        return Pc[k] + (t - cum[k]) / max(seg[k], 1e-300) * (Pc[k + 1] - Pc[k])

    def t_of(p):
        best = (math.inf, 0.0)
        for k in range(len(P)):
            d = Pc[k + 1] - Pc[k]
            f = float(np.clip((p - Pc[k]) @ d / max(float(d @ d), 1e-300), 0, 1))
            q = Pc[k] + f * d
            dist = float(np.linalg.norm(p - q))
            if dist < best[0]:
                best = (dist, cum[k] + f * seg[k])
        return best[1]
    T = np.asarray([t_of(p) for p in Rp])
    # (a corner of the hole's own: turning sharply, and far more than a coarse round rim's every node does)
    sharp = set(np.nonzero(np.abs(_flat_turns(P)) > max(RIM_SHARP_DEG, 720.0 / len(P)))[0].tolist())
    pinned = {i for i in range(n) if any(min(abs(T[i] - cum[k]), L - abs(T[i] - cum[k])) < 1e-6 * L for k in sharp)}
    X3 = np.zeros((2 * n, 3))
    X3[n:, :2] = Bx
    Q = np.asarray([[n + i, n + (i + 1) % n, (i + 1) % n, i] for i in range(n)], dtype=np.int64)

    def score(Tv, cells):
        for i in cells:
            X3[i, :2] = at(Tv[i])
        m = SQ.quad_measures(X3, Q[sorted({c for i in cells for c in ((i - 1) % n, i)})])
        past = int(SQ._quad_past(m).sum())
        return (past, float(np.sum(m["taper"]) + np.sum(np.maximum(0.0, 45.0 - m["min_angle_quad"])) / 45.0))
    for i in range(n):
        X3[i, :2] = at(T[i])
    sp = L / n
    for _r in range(WASHER_SLIDE_ROUNDS):
        moved = False
        for i in range(n):
            if i in pinned:
                continue
            lo_, hi_ = T[(i - 1) % n], T[(i + 1) % n]
            base = score(T, [i])
            for f in WASHER_SLIDES:
                for sgn in (1.0, -1.0):
                    t2 = T[i] + sgn * f * sp
                    # (order kept: the node stays strictly between its neighbours along the rim)
                    if not (0.1 * sp < (t2 - lo_) % L < (hi_ - lo_) % L - 0.1 * sp):
                        continue
                    T2 = T.copy()
                    T2[i] = t2
                    sc = score(T2, [i])
                    if sc < base:
                        T, base, moved = T2, sc, True
                    else:
                        X3[i, :2] = at(T[i])
            X3[i, :2] = at(T[i])
        if not moved:
            break
    for i in range(n):
        X3[i, :2] = at(T[i])
    past = int(SQ._quad_past(SQ.quad_measures(X3, Q)).sum())
    return np.asarray([at(t) for t in T]), past


def _panel_hub(O: np.ndarray, inner: list[list[int]], uv) -> list[int] | None:
    """The inner loop a panel with no four corners runs round (a flange's or a boss's middle hole): the largest inner
    loop, holding the outer loop's middle, the outer loop turning nowhere sharply; None when there is none."""
    from matplotlib.path import Path as MP
    if not inner:
        return None
    a = O - np.roll(O, 1, axis=0)
    b = np.roll(O, -1, axis=0) - O
    t = np.degrees(np.arctan2(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0], np.sum(a * b, axis=1)))
    if float(np.abs(t).max()) >= PANEL_CORNER_DEG:
        return None
    best = max(inner, key=lambda lp: abs(_flat_area(np.asarray([uv[v] for v in lp]))))
    if not MP(np.asarray([uv[v] for v in best])).contains_point(O.mean(axis=0)):
        return None
    return best


def _polar_grid(O: np.ndarray, outer: list[int], hub: list[int], uv, holes, ee_all):
    """A ring panel's grid: radial lines straight from the middle hole's rim out to each outer node - the seam (the
    first line) where it is furthest from every other hole - and rows at even shares along them, about as deep as the
    cells are wide; the middle hole's rim laid again facing the outer nodes (or kept, when it is no free edge and has
    their count). Columns run clockwise, so the grid turns as a four-sided one does. (G (Nu + 1, Nv + 1, 2) - its last
    column the first again -, Nu, Nv, outer nodes in column order, the middle loop's kept nodes or None) or why not."""
    H = np.asarray([uv[v] for v in hub])
    hub_l = list(hub)
    if _flat_area(H) < 0:
        H, hub_l = H[::-1], hub_l[::-1]
    c = H.mean(axis=0)
    Nu = len(outer)
    ang = np.arctan2(O[:, 1] - c[1], O[:, 0] - c[0])
    s0 = 0
    if holes:
        ha = [math.atan2(float(P.mean(axis=0)[1] - c[1]), float(P.mean(axis=0)[0] - c[0])) for _lp, P, _f in holes]
        s0 = int(np.argmax([min(abs(math.remainder(float(a_) - h_, 2 * math.pi)) for h_ in ha) for a_ in ang]))
    ring_o = outer[s0:] + outer[:s0]
    Or = np.vstack([O[s0:], O[:s0]])
    free = all(len(ee_all[(min(a, b), max(a, b))]) == 1 for a, b in zip(hub_l, hub_l[1:] + hub_l[:1], strict=True))

    def cw(x):
        return x[:1] + x[1:][::-1] if isinstance(x, list) else np.vstack([x[:1], x[1:][::-1]])

    def facing(Q, nodes_xy):
        # (on the closed polygon Q, the point each node faces from the middle - the same direction from c)
        dense = np.vstack([Q[k] + (Q[(k + 1) % len(Q)] - Q[k]) * f for k in range(len(Q))
                           for f in np.linspace(0, 1, 16, endpoint=False)])
        da = np.arctan2(dense[:, 1] - c[1], dense[:, 0] - c[0])
        return np.asarray([dense[int(np.argmin(np.abs(np.angle(np.exp(1j * (da - math.atan2(y - c[1], x - c[0])))))))]
                           for x, y in nodes_xy])
    hub_keep = None
    strip = None
    if free or len(hub_l) == Nu:
        if free:
            Hn = _rim_cut(H, c, list(Or), [1] * Nu)
            if Hn is None:
                Hn = _rim_cut(H, c, [Or[0]], [Nu])
            if Hn is None:
                return "the middle hole's rim could not be laid again facing the panel's edge"
        else:
            o = min(range(Nu), key=lambda o_: float(np.sum(np.linalg.norm(np.roll(H, -o_, axis=0) - Or, axis=1))))
            hub_keep = [hub_l[(t + o) % Nu] for t in range(Nu)]
            Hn = np.asarray([uv[v] for v in hub_keep])
        ring_o, Or, Hn = cw(ring_o), cw(Or), cw(Hn)
        hub_keep = cw(hub_keep) if hub_keep is not None else None
        inner_pts, outer_pts, n_tot, far = Hn, Or, None, None
    else:
        # (the middle loop kept with its own count: the grid's columns from the side nearer the holes, the count
        # change in one all-quad row along the other, the one furthest from them)
        allH = np.vstack([P for _lp, P, _f in holes]) if holes else c[None]
        d_h = float(np.min(np.linalg.norm(allH[:, None] - H[None], axis=2)))
        d_o = float(np.min(np.linalg.norm(allH[:, None] - Or[None], axis=2)))
        far = "out" if d_o >= d_h else "hub"
        if far == "out":
            o = int(np.argmin(np.linalg.norm(H - Or[0], axis=1)))
            near_l = hub_l[o:] + hub_l[:o]
            Np = np.vstack([H[o:], H[:o]])
            far_l, Fp = ring_o, Or
        else:
            near_l, Np = ring_o, Or
            o = int(np.argmin(np.linalg.norm(H - Or[0], axis=1)))
            far_l, Fp = hub_l[o:] + hub_l[:o], np.vstack([H[o:], H[:o]])
        Nu = len(near_l)
        Fn = facing(Fp, Np)
        near_l, Np, Fn, far_l = cw(near_l), cw(Np), cw(Fn), cw(far_l)
        if far == "out":
            hub_keep, ring_o, inner_pts, outer_pts = near_l, None, Np, Fn
        else:
            ring_o, inner_pts, outer_pts = near_l, Fn, Np
        strip = (far, far_l)
        n_tot = None
    d = np.linalg.norm(outer_pts - inner_pts, axis=1)
    h = 0.5 * (float(np.mean(np.linalg.norm(np.roll(outer_pts, -1, axis=0) - outer_pts, axis=1)))
               + float(np.mean(np.linalg.norm(np.roll(inner_pts, -1, axis=0) - inner_pts, axis=1))))
    n_tot = max(1 if strip is None else 2, int(round(float(np.median(d)) / max(h, 1e-9))))
    Nv = n_tot - (1 if strip else 0)
    j0 = 1 if strip and strip[0] == "hub" else 0
    G = np.zeros((Nu + 1, Nv + 1, 2))
    for i in range(Nu + 1):
        for j in range(Nv + 1):
            G[i, j] = inner_pts[i % Nu] + ((j + j0) / n_tot) * (outer_pts[i % Nu] - inner_pts[i % Nu])
    return G, Nu, Nv, ring_o, hub_keep, strip


#: the washer on the panel's grid: the grid's nodes up to this many cells out from the washer's box bend to meet its
#: circle (the collar); beyond them the grid stays straight and unsmoothed
COLLAR_CELLS = 3
#: a ring panel's count change spread over at most this many rows of its grid when one row is not enough
POLAR_CHANGE_ROWS = 3
#: ... this many of the best-proportioned boxes of each hole are laid and looked at
WASHER_TRIES = 20
#: ... the washer's width, in the panel's element size, when the user gives none (a hand-made washer's: about one
#: element, its cells near square)
WASHER_AIM = 0.85


def _box_loop(i0: int, j0: int, ku: int, kv: int) -> list[tuple[int, int]]:
    """The grid nodes round a ku x kv box of cells from (i0, j0), counter-clockwise from that corner."""
    return ([(i, j0) for i in range(i0, i0 + ku)] + [(i0 + ku, j) for j in range(j0, j0 + kv)]
            + [(i, j0 + kv) for i in range(i0 + ku, i0, -1)] + [(i0, j) for j in range(j0 + kv, j0, -1)])


def _flat_centroid(P: np.ndarray) -> np.ndarray:
    """The area centroid of a closed flat polygon."""
    x, y = P[:, 0], P[:, 1]
    x1, y1 = np.roll(x, -1), np.roll(y, -1)
    cr = x * y1 - x1 * y
    a = float(cr.sum()) / 2.0
    if abs(a) < 1e-12:
        return P.mean(axis=0)
    return np.array([float(((x + x1) * cr).sum()), float(((y + y1) * cr).sum())]) / (6.0 * a)


def _rim_dense(P: np.ndarray, per: int = 24) -> tuple[np.ndarray, np.ndarray]:
    """A closed flat polygon densely: its points and their lengths along it from P[0] (one more: the whole)."""
    Rc = np.vstack([P, P[:1]])
    f = np.linspace(0, 1, per, endpoint=False)
    D = (Rc[:-1, None, :] + (Rc[1:] - Rc[:-1])[:, None, :] * f[None, :, None]).reshape(-1, 2)
    dl = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.roll(D, -1, axis=0) - D, axis=1))])
    return D, dl


def _dense_at(D: np.ndarray, dl: np.ndarray, s) -> np.ndarray:
    """Points at lengths s along a dense closed polygon (_rim_dense)."""
    s = np.asarray(s, dtype=float) % dl[-1]
    k = np.clip(np.searchsorted(dl, s, side="right") - 1, 0, len(D) - 1)
    f = (s - dl[k]) / np.maximum(dl[k + 1] - dl[k], 1e-300)
    return D[k] + f[:, None] * (D[(k + 1) % len(D)] - D[k])


#: ... the first row of the collar kept at least this share of its cell off the washer's circle
COLLAR_FIRST_ROW = 0.6


def _collar_relax(G: np.ndarray, targets: dict, removed: set, Nu: int, Nv: int, fixed, wrap: bool,
                  reach: int = COLLAR_CELLS) -> dict:
    """The collar round the washers: each grid node within reach cells of a washer's box moved by a displacement
    that runs smoothly (Laplace, over the grid's own lines) from the box's nodes - set on their washer's outer
    circle - down to nothing reach + 1 cells out, so the rows bend gently to meet the circle and run on straight
    beyond; where that leaves a node of the first row closer to the circle than COLLAR_FIRST_ROW of its cell (a
    box node pushed far while its neighbours are drawn in), the node is held that far out and the rest laid again.
    Two washers' collars are laid as one where they meet. The panel's edge nodes and other fixed nodes stay.
    targets {(i, j): (u, v)} -> {(i, j): (u, v)}."""
    def key(i, j):
        return (i % Nu, j) if wrap else (i, j)
    band = set()
    for i, j in targets:
        for di in range(-reach, reach + 1):
            for dj in range(-reach, reach + 1):
                ii, jj = i + di, j + dj
                if not 0 <= jj <= Nv or (not wrap and not 0 <= ii <= Nu):
                    continue
                k = key(ii, jj)
                if k not in targets and k not in removed and not fixed(*k):
                    band.add(k)
    if not band:
        return {}
    U = {k: np.asarray(p, dtype=float) - G[k] for k, p in targets.items()}
    nb = {k: [key(k[0] + a, k[1] + b) for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))] for k in band}
    u = {k: np.zeros(2) for k in band}
    zero = np.zeros(2)

    def solve(free):
        for _ in range(400):
            moved = 0.0
            for k in free:
                acc = zero.copy()
                for kk in nb[k]:
                    acc += U[kk] if kk in U else u.get(kk, zero)
                new = acc / 4.0
                moved = max(moved, float(np.abs(new - u[k]).max()))
                u[k] = new
            if moved < 1e-7:
                break
    order = sorted(band)
    solve(order)
    held = set()
    for k in order:
        for t in nb[k]:
            if t in targets:
                p, q = G[k] + u[k], np.asarray(targets[t], dtype=float)
                hc = float(np.linalg.norm(G[k] - G[t]))
                d = p - q
                if float(np.linalg.norm(d)) < COLLAR_FIRST_ROW * hc:
                    dn = d / max(float(np.linalg.norm(d)), 1e-12) if float(d @ (G[k] - G[t])) > 0 else \
                        (G[k] - G[t]) / max(hc, 1e-12)
                    U[k] = q + COLLAR_FIRST_ROW * hc * dn - G[k]
                    held.add(k)
    if held:
        solve([k for k in order if k not in held])
    return {k: G[k] + (U[k] if k in held else u[k]) for k in order}




#: the washer's count by the hole's size (the floors read off a commercial mesher's real deck): pi x its diameter
#: over the panel's cell size, rounded up to even, never under WASHER_BOLT_COUNT round a bolt hole - under
#: WASHER_BOLT_MM across - nor WASHER_BIG_MIN round a bigger one
WASHER_BOLT_MM = 25.0
WASHER_BOLT_COUNT = 10
WASHER_BIG_MIN = 18
#: ... a bolt hole's washer (all its layers) this share of the hole's diameter wide (its outer diameter about 1.5 x
#: the hole's); a bigger hole's each layer one panel cell; never under WASHER_WIDTH[0] cells all told
WASHER_BOLT_WIDTH = 0.25
#: ... a washer in two layers only where each layer's cells are no thinner than 1 : this (else one layer, told)
WASHER_LAYER_THIN = 3.0
#: ... a round hole's washer: its outer edge a rounded square (superellipse of this exponent; 2: a circle) squared to
#: the grid's lines - the washer as wide as asked where the section lines leave it, a little wider at the diagonals -
#: so the grid has less to bend to meet it
WASHER_SQUARE = 2.6
#: ... the rows left between a washer and the panel's edge (or another fixed line) a row or two off: each at least
#: this share of a cell (the washer narrowed on that side to leave them)
WASHER_ROW_MIN = 0.6
#: ... a washer whose cells or collar keep an edge shorter than this share of a cell: taken only when no other fits
WASHER_THIN_EDGE = 0.3


def _washer_count(d: float, h: float) -> int:
    """The washer's count round a hole d across in a panel of cells h: pi d / h rounded up to even - the rim's cells
    about the panel's size - and never under 10 round a bolt hole (under 25 mm across) nor 18 round a bigger one."""
    if h <= 0:
        return WASHER_BOLT_COUNT
    return max(WASHER_BOLT_COUNT if d < WASHER_BOLT_MM else WASHER_BIG_MIN, 2 * int(math.ceil(math.pi * d / h / 2.0)))


def _washer_width(d: float, h: float, layers: int = 1) -> float:
    """The washer's whole width: one ring a quarter of a bolt hole's diameter, a cell round a bigger hole, within
    WASHER_WIDTH cells; two even layers one to one and a half cells all told (each at least half a cell)."""
    w = WASHER_BOLT_WIDTH * d if d < WASHER_BOLT_MM else layers * h
    if layers > 1:
        # (two layers: each at least half a cell, the two about one to one and a half cells - never thin layers
        # next to big cells)
        return min(max(w, 1.0 * h), 1.5 * h)
    return min(max(w, WASHER_WIDTH[0] * h), WASHER_WIDTH[1] * h)


def _washer_options(G: np.ndarray, P: np.ndarray, Nu: int, Nv: int, fixed, wrap: bool, w_user=None, n_user=None,
                    layers: int = 1, square: float = WASHER_SQUARE) -> list:
    """A free hole's washer on the panel's grid G: ONE concentric ring - the rim laid again with n nodes, each with
    its outer node w further out on the same radial line (a round hole's outer nodes on a circle, another shape's on
    its rim's offset) - whose outer nodes ARE the nodes round a ku x kv box of the grid (n = 2 (ku + kv): always
    even), the grid's nodes inside the box dropped and the grid round it bent to meet the circle (_collar_relax).
    The box whose nodes lie nearest the washer's outer circle - its perimeter about the circle's, its middle on the
    hole's, so the grid bends least - and whose washer cells are nearest square; w is the user's, else within
    WASHER_WIDTH of the panel's cell size, as near the box as that allows. The count: the user's, else _washer_count
    (a box two off it only when none fits). layers: the washer in that many even concentric layers. Best first:
    [((cells past Nastran's limits, cost), (ku, kv), (i0, j0), rim nodes, outer nodes, w, [middle rows])]."""
    c = _flat_centroid(P)
    cf = _grid_locate(G, c[None, :])
    F = _grid_locate(G, P)
    if cf is None or F is None:
        return []
    cu, cv = float(cf[0][0]), float(cf[0][1])
    ext = F.max(axis=0) - F.min(axis=0)
    D, dl = _rim_dense(P)
    L = float(dl[-1])
    if L <= 0:
        return []
    rad = np.linalg.norm(D - c, axis=1)
    rnd = float(rad.min()) > 0 and float(rad.max()) <= 1.25 * float(rad.min())
    ang = np.arctan2(D[:, 1] - c[1], D[:, 0] - c[0])
    sharp = [] if rnd else [float(dl[24 * i]) for i in np.nonzero(np.abs(_flat_turns(P)) > RIM_SHARP_DEG)[0]]
    i_, j_ = min(max(int(cu), 0), Nu - 1), min(max(int(cv), 0), Nv - 1)
    h0 = 0.5 * float(np.linalg.norm(G[i_ + 1, j_] - G[i_, j_]) + np.linalg.norm(G[i_, j_ + 1] - G[i_, j_]))
    d = L / math.pi
    # (the grid's own directions at the hole, for a round washer's rounded square)
    ax_u = G[i_ + 1, j_] - G[i_, j_]
    ax_u = ax_u / max(float(np.linalg.norm(ax_u)), 1e-300)
    ax_v = np.array([-ax_u[1], ax_u[0]])
    n_rule = max(4, 2 * int(round(float(n_user) / 2))) if n_user else _washer_count(d, h0)
    # (a count up to the washer's outer circle over the panel's cell size where the rule's own folds the grid - a
    # big hole in small cells)
    n_fit = 2 * int(math.ceil(math.pi * (d / 2 + (float(w_user) if w_user else _washer_width(d, h0, layers)))
                              / max(h0, 1e-9)))
    cands = []
    for ku in range(2, int(math.ceil(ext[0])) + 6):
        for kv in range(2, int(math.ceil(ext[1])) + 6):
            for i0 in sorted({int(math.floor(cu - ku / 2)), int(math.ceil(cu - ku / 2))}):
                for j0 in sorted({int(math.floor(cv - kv / 2)), int(math.ceil(cv - kv / 2))}):
                    if j0 < 0 or j0 + kv > Nv or i0 < 0 or i0 + ku > Nu:
                        continue
                    ring = _box_loop(i0, j0, ku, kv)
                    # (a hole by the panel's edge: the washer's nodes on that edge stay where they are, its cells
                    # there running from the rim to the edge - the section line to that edge nil)
                    fx = np.asarray([bool(fixed(i % Nu if wrap else i, j)) for i, j in ring])
                    if fx.all():
                        continue
                    B = np.asarray([G[i, j] for i, j in ring])
                    n = len(ring)
                    if n < n_rule - 2 or n > max(n_rule + 2, n_fit):
                        continue
                    Lb = float(np.sum(np.linalg.norm(B - np.roll(B, -1, axis=0), axis=1)))
                    h = Lb / n
                    w = float(w_user) if w_user else _washer_width(d, h0, layers)
                    # (the rim cut evenly by length, started where its nodes best face the box's)
                    th = np.arctan2(B[:, 1] - c[1], B[:, 0] - c[0])
                    S0 = np.linspace(0, L, 16 * n, endpoint=False)
                    s = (S0[:, None] + np.arange(n)[None, :] * (L / n)) % L
                    k = np.clip(np.searchsorted(dl, s, side="right") - 1, 0, len(D) - 1)
                    err = np.angle(np.exp(1j * (ang[k] - th[None, :])))
                    st = s[int(np.argmin(np.sum(err ** 2, axis=1)))].copy()
                    for sc in sharp:
                        dd = np.abs(np.remainder(st - sc + L / 2, L) - L / 2)
                        t = int(np.argmin(dd))
                        if dd[t] < 0.5 * L / n:
                            st[t] = sc
                    Rp = _dense_at(D, dl, st)
                    if rnd:
                        nrm = Rp - c
                        if square != 2.0:
                            # (each outer node on its radial line, out to the rounded square |x|^p + |y|^p = R^p in
                            # the grid's own directions)
                            R0 = float(np.mean(np.linalg.norm(nrm, axis=1))) + w
                            q_ = nrm / np.maximum(np.linalg.norm(nrm, axis=1), 1e-300)[:, None]
                            cu_, cv_ = np.abs(q_ @ ax_u), np.abs(q_ @ ax_v)
                            sq = (cu_ ** square + cv_ ** square) ** (-1.0 / square)
                            Wsq = c + q_ * (R0 * sq)[:, None]
                    else:
                        tg = _dense_at(D, dl, st + 0.25 * L / n) - _dense_at(D, dl, st - 0.25 * L / n)
                        nrm = np.column_stack([tg[:, 1], -tg[:, 0]])
                    nrm = nrm / np.maximum(np.linalg.norm(nrm, axis=1), 1e-300)[:, None]
                    Wo = Rp + w * nrm
                    if rnd and square != 2.0:
                        Wo = Wsq
                    # (a washer side facing the panel's edge a row or two off: narrowed there so each row left
                    # between keeps WASHER_ROW_MIN of a cell - never a thin row along the edge)
                    for t, (i, j) in enumerate(ring):
                        if fx[t]:
                            continue
                        i = (i % Nu) if wrap else i
                        for di, dj in ((0, -1) if j == j0 else (0, 0), (0, 1) if j == j0 + kv else (0, 0),
                                       (-1, 0) if i == i0 and not wrap else (0, 0),
                                       (1, 0) if i == i0 + ku and not wrap else (0, 0)):
                            if di == dj == 0:
                                continue
                            k_, ii, jj = 0, i, j
                            while 0 <= ii + di <= Nu and 0 <= jj + dj <= Nv and k_ < 3:
                                ii, jj, k_ = ii + di, jj + dj, k_ + 1
                                if fixed(ii, jj):
                                    break
                            else:
                                continue
                            need = k_ * WASHER_ROW_MIN * h0
                            Fp = G[ii, jj]
                            if float(np.linalg.norm(Wo[t] - Fp)) < need:
                                # (the outer node slid in along its radial line, no closer to the rim than half the
                                # washer's width)
                                ts = np.linspace(1.0, 0.5, 26)
                                cand_ = Rp[t] + ts[:, None] * (Wo[t] - Rp[t])
                                ok_ = np.nonzero(np.linalg.norm(cand_ - Fp, axis=1) >= need)[0]
                                Wo[t] = cand_[ok_[0]] if len(ok_) else cand_[-1]
                    Wo[fx] = B[fx]
                    # (how far the box's nodes are from a plain scaling of the washer's outer nodes about the hole's
                    # middle: an even swell of the grid round the hole reads clean, a lop-sided pull does not)
                    Bc, Wc = B - c, Wo - c
                    sc_ = max(float(np.sum(Bc * Wc)) / max(float(np.sum(Bc * Bc)), 1e-300), 1e-6)
                    dev = np.linalg.norm(Wc - sc_ * Bc, axis=1) / h
                    Lo = float(np.sum(np.linalg.norm(Wo - np.roll(Wo, -1, axis=0), axis=1)))
                    cost = (float(dev.mean()) + 0.5 * float(dev.max()) + abs(math.log((L + Lo) / (2 * n) / w))
                            + (1.0 if fx.any() else 0.0)
                            + 0.3 * abs(math.log(sc_))
                            + 0.75 * min(abs(n - n_rule), 2))
                    Ms = [Rp + (k / layers) * (Wo - Rp) for k in range(1, layers)]
                    if layers > 1:
                        rw = [Rp, *Ms, Wo]
                        sp = [float(np.mean(np.linalg.norm(np.roll(r_, -1, axis=0) - r_, axis=1))) for r_ in rw]
                        if max(0.5 * (sp[k] + sp[k + 1]) for k in range(layers)) > WASHER_LAYER_THIN * w / layers:
                            continue
                    cands.append((cost, (ku, kv), (i0, j0), Rp, Wo, w, Ms))
    cands.sort(key=lambda x: x[0])
    out = []
    for cost, kk, (i0, j0), Rp, Wo, w, Ms in cands[:WASHER_TRIES]:
        ku, kv = kk
        ring = [((i % Nu) if wrap else i, j) for i, j in _box_loop(i0, j0, ku, kv)]
        tg = dict(zip(ring, Wo, strict=True))
        rem = {((i % Nu) if wrap else i, j) for i in range(i0 + 1, i0 + ku) for j in range(j0 + 1, j0 + kv)}
        mv = _collar_relax(G, tg, rem, Nu, Nv, fixed, wrap)
        n = len(ring)

        rows = [Rp, *Ms]

        def pos(x, tg=tg, mv=mv, rows=rows):
            if isinstance(x[0], str):
                return rows[x[1]][x[2]]
            x = ((x[0] % Nu) if wrap else x[0], x[1])
            return tg[x] if x in tg else (mv[x] if x in mv else G[x])
        r_ = COLLAR_CELLS + 1
        cells = [[(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)]
                 for i in range(i0 - r_, i0 + ku + r_) for j in range(max(0, j0 - r_), min(Nv, j0 + kv + r_))
                 if (wrap or 0 <= i < Nu) and not (i0 <= i < i0 + ku and j0 <= j < j0 + kv)]
        keys = [[("r", k, t) for t in range(n)] for k in range(layers)] + [ring]
        cells += [[keys[k + 1][t], keys[k + 1][(t + 1) % n], keys[k][(t + 1) % n], keys[k][t]]
                  for k in range(layers) for t in range(n)]
        past = _flat_past(pos, cells, [])
        look = _cells_look(np.asarray([[pos(x) for x in q] for q in cells], dtype=float))
        if not math.isfinite(look):
            continue                                   # (a cell folds, or all but)
        # (how sharply the grid's lines bend through the collar - the eye's first read: rms turn, in degrees)
        turns = []
        for x in mv:
            for a, b in ((1, 0), (0, 1)):
                p0, p1, p2 = pos((x[0] - a, x[1] - b)), pos(x), pos((x[0] + a, x[1] + b))
                d1, d2 = p1 - p0, p2 - p1
                turns.append(math.atan2(d1[0] * d2[1] - d1[1] * d2[0], float(d1 @ d2)))
        bend = math.degrees(math.sqrt(float(np.mean(np.square(turns))))) if turns else 0.0
        Cq = np.asarray([[pos(x) for x in q] for q in cells], dtype=float)
        thin = int(float(np.linalg.norm(Cq - np.roll(Cq, -1, axis=1), axis=2).min()) < WASHER_THIN_EDGE * h0)
        _trace("washer try", kk, (i0, j0), round(w, 2), past, round(look, 3), round(bend, 2), round(cost, 3))
        out.append(((thin + past, abs(n - n_rule), look + bend / 10.0 + cost), kk, (i0, j0), Rp, Wo, w, Ms))
    out.sort(key=lambda x: x[0])
    return out


def _washers_lay(G: np.ndarray, boxes: list, inside: set, Nu: int, Nv: int, fixed, wrap: bool, past_alone=None):
    """All the panel's washers laid together: (outer-node targets, collar nodes moved, the holes to try again - the
    closest pair of washers whose collars, laid together, fold - or pass Nastran's limits worse than past_alone, the
    cells each had alone, unless that is negative - or None)."""
    def key(i, j):
        return ((i % Nu) if wrap else i, j)
    targets: dict = {}
    for _lp, _P, free, i0, j0, ku, kv, _Rp, Wo, _w, _Ms in boxes:
        if free:
            targets |= {key(i, j): p for (i, j), p in zip(_box_loop(i0, j0, ku, kv), Wo, strict=True)
                        if not fixed(*key(i, j))}
    if not targets:
        return targets, {}, None
    fb = [(b[3], b[4], b[5], b[6], h) for h, b in enumerate(boxes) if b[2]]
    pairs = sorted((max(a[0] - b[0] - b[2], b[0] - a[0] - a[2], a[1] - b[1] - b[3], b[1] - a[1] - a[3]), (a[4], b[4]))
                   for x_, a in enumerate(fb) for b in fb[:x_])
    moved = _collar_relax(G, targets, inside, Nu, Nv, fixed, wrap)
    if past_alone is None or len(fb) < 2:
        return targets, moved, None

    def pos(x):
        if isinstance(x[0], str):
            b = boxes[x[1]]
            return [b[7], *b[10]][x[2]][x[3]]
        x = key(*x)
        return targets[x] if x in targets else (moved[x] if x in moved else G[x])
    in_box = {(i, j) for b in boxes for i in range(b[3], b[3] + b[5]) for j in range(b[4], b[4] + b[6])}
    near = {key(i, j) for (i, j) in list(moved) + list(targets)}
    cells = [[(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)] for i in range(Nu) for j in range(Nv)
             if (i, j) not in in_box and {key(i, j), key(i + 1, j), key(i + 1, j + 1), key(i, j + 1)} & near]
    for h, b in enumerate(boxes):
        if b[2]:
            ring, n, rows = _box_loop(b[3], b[4], b[5], b[6]), b[5] * 2 + b[6] * 2, 1 + len(b[10])
            keys = [[("w", h, k, t) for t in range(n)] for k in range(rows)] + [ring]
            cells += [[keys[k + 1][t], keys[k + 1][(t + 1) % n], keys[k][(t + 1) % n], keys[k][t]]
                      for k in range(rows) for t in range(n)]
    P_ = np.asarray([[pos(x) for x in q] for q in cells], dtype=float)
    _fw = [q for q, Pq in zip(cells, P_, strict=True) if _quad_worst(Pq[None]) >= 180.0]
    if _fw:
        _trace("washers fold", len(_fw), _fw[:2], [np.round(np.asarray([pos(x) for x in q]), 1).tolist() for q in _fw[:2]])
    if _quad_worst(P_) < 180.0 and (past_alone < 0 or _flat_past(pos, cells, []) <= past_alone):
        return targets, moved, None
    return targets, moved, min(pairs)[1]


#: a panel is a tube's wall when its nodes lie this close (share of the radius) to one cylinder
TUBE_FIT = 0.03


def _tube_uv(X: np.ndarray, conn, reg: frozenset[int], loops) -> dict | None:
    """A tube's wall (a panel whose two biggest loops both run right round one cylinder its nodes lie on): its flat
    map as the ring those ends bound - each node at angle theta round the axis and radius exp(z / R) along it, a
    conformal map, so a round hole stays round - or None when the panel is not a tube."""
    if len(loops) < 2:
        return None
    nodes = sorted({v for e in reg for v in conn[e]})
    P = X[nodes]
    nr = []
    for e in reg:
        c_ = X[conn[e]]
        n_ = np.cross(c_[2] - c_[0], c_[-1] - c_[1])
        ln = float(np.linalg.norm(n_))
        if ln > 0:
            nr.append(n_ / ln)
    if len(nr) < 8:
        return None
    N = np.asarray(nr)
    w_, V_ = np.linalg.eigh(N.T @ N)
    ax = V_[:, 0]                                  # (the axis: square to every normal)
    if w_[0] > 0.02 * w_[2]:
        return None
    e1 = V_[:, 2]
    e2 = np.cross(ax, e1)
    Q = np.column_stack([(P - P.mean(axis=0)) @ e1, (P - P.mean(axis=0)) @ e2])
    # (the axis's foot: the circle best through the nodes in the plane square to it)
    A = np.column_stack([2 * Q, np.ones(len(Q))])
    sol, *_r = np.linalg.lstsq(A, (Q ** 2).sum(axis=1), rcond=None)
    c2 = sol[:2]
    rad = np.linalg.norm(Q - c2, axis=1)
    R = float(rad.mean())
    if R <= 0 or float(rad.std()) > TUBE_FIT * R:
        return None
    th = np.arctan2(Q[:, 1] - c2[1], Q[:, 0] - c2[0])
    z = (P - P.mean(axis=0)) @ ax
    at = dict(zip(nodes, range(len(nodes)), strict=True))
    big = sorted(loops, key=len)[-2:]
    for lp in big:
        t_ = np.unwrap(th[[at[v] for v in lp] + [at[lp[0]]]])
        if abs(abs(t_[-1] - t_[0]) - 2 * math.pi) > 0.1:
            return None                            # (an end that does not run right round the axis)
    rr = np.exp((z - z.min()) / R)
    return {v: np.array([rr[k] * math.cos(th[k]), rr[k] * math.sin(th[k])]) * R for v, k in at.items()}


#: a panel that is not four-sided (nor a ring round one hole) is cut into four-sided pieces as a person would: its
#: corners where its edge turns at least PIECE_CORNER_DEG (over up to four edges each way, so a rounded corner counts),
#: a cut from each concave corner turning PIECE_CONCAVE_DEG or more inwards, at most PIECES_MAX pieces; a piece with
#: fewer than four corners takes one more on its longest side (its sharpest bend there, else its middle)
PIECE_CORNER_DEG = 40.0
PIECE_CONCAVE_DEG = 40.0
PIECES_MAX = 6
#: ... a cut keeps this many cells clear of every hole's rim (cutting through a washer's box is never done)
PIECE_HOLE_ROOM = 0.75
#: ... a cut's new nodes live in the flat map under ids from here until the panel is built (then new nodes)
CUT0 = 1 << 40
#: ... a cut ending on a corner of the piece costs as much as this many cells more cut
PIECE_ON_CORNER = 20.0
#: ... a turn in and back out within this many nodes is a jog of the edge (a bend of its side)
PIECE_JOG = 4
#: ... a cut meeting the loop at less than this angle (degrees) on either side leaves a sliver; a piece whose width
#: (twice its area over its perimeter) is under PIECE_THIN cells is a sliver too: such a cut costs PIECE_LAST more
PIECE_SLIVER_DEG = 30.0
PIECE_THIN = 2.0
PIECE_LAST = 100.0
#: ... a three-cornered piece's middle point (its three cuts meet there) under ids from here while it is cut up
CEN0 = 1 << 39


def _loop_turn(P: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A closed counter-clockwise flat loop's turn at each node (degrees, left positive): over one edge each way, and
    the strongest over one to four edges each way (a rounded corner's whole turn)."""
    m = len(P)
    t1 = np.zeros(m)
    best = np.zeros(m)
    for w in range(1, max(1, min(4, m // 4)) + 1):
        a = P - np.roll(P, w, axis=0)
        b = np.roll(P, -w, axis=0) - P
        t = np.degrees(np.arctan2(a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0], np.sum(a * b, axis=1)))
        if w == 1:
            t1 = t
        best = np.where(np.abs(t) > np.abs(best), t, best)
    return t1, best


def _turn_peaks(T: np.ndarray, t1: np.ndarray, ok: np.ndarray, thr: float, sign: int) -> list[int]:
    # (nodes turning at least thr this way, strongest first, each more than three nodes from a stronger one)
    m = len(T)
    order = sorted((k for k in range(m) if ok[k] and sign * T[k] >= thr), key=lambda k: (-sign * T[k], -sign * t1[k]))
    got: list[int] = []
    for k in order:
        if all(min(abs(k - j), m - abs(k - j)) > 3 for j in got):
            got.append(k)
    return got


def _piece_corners(P: np.ndarray, ok: np.ndarray, three: bool = True) -> list[int] | int | tuple:
    """A closed counter-clockwise flat loop's four corners (positions, loop order; only where ok), or - an int - the
    position of the concave corner to cut it at (-1: no room for four corners), or ("three", its three corners) - a
    three-cornered piece, to be cut in three (unless not three)."""
    from itertools import combinations
    m = len(P)
    t1, T = _loop_turn(P)
    conc = _turn_peaks(T, t1, ok, PIECE_CONCAVE_DEG, -1)
    conv = _turn_peaks(T, t1, ok, PIECE_CORNER_DEG, 1)
    # (a jog - a turn in and a turn back out within PIECE_JOG nodes, a step of a cell or two in the edge - is a bend
    # of its side, neither a corner nor a place to cut)
    jog = {x for c in conc for v in conv if min(abs(c - v), m - abs(c - v)) <= PIECE_JOG for x in (c, v)}
    conc = [c for c in conc if c not in jog]
    if conc:
        return conc[0]
    conv = [v for v in conv if v not in jog][:7]
    if len(conv) > 4:
        # (more than four: the four whose opposite sides' counts match best, near square, the others left as bends)
        def cost(sub):
            s_ = sorted(sub)
            n_ = [(s_[(k + 1) % 4] - s_[k]) % m for k in range(4)]
            return (sum(abs(n_[x] - n_[x + 2]) / max(n_[x], n_[x + 2], 1) for x in (0, 1))
                    + sum(abs(90.0 - T[k]) / 90.0 for k in sub) + sum(T[k] / 90.0 for k in conv if k not in sub))
        conv = list(min(combinations(conv, 4), key=cost))
    if len(conv) == 3 and three:
        return ("three", sorted(conv))
    seg = np.linalg.norm(np.roll(P, -1, axis=0) - P, axis=1)
    if not conv:
        okk = np.nonzero(ok)[0]
        if not len(okk):
            return -1
        conv = [int(okk[int(np.argmax(T[okk]))])]
    while len(conv) < 4:
        cs = sorted(conv)
        spans = [(a, (b - a - 1) % m + 1) for a, b in zip(cs, cs[1:] + cs[:1], strict=True)]
        # (on the longest side with a node of the panel's own to take it - a cut's new nodes never)
        inner = []
        for a, ne_ in sorted(spans, key=lambda s: -float(sum(seg[(s[0] + t) % m] for t in range(s[1])))):
            inner = [(a + t) % m for t in range(2, ne_ - 1) if ok[(a + t) % m]]
            if inner:
                break
        if not inner:
            return -1
        bend = max(inner, key=lambda k: t1[k])
        if t1[bend] < 10.0:
            cum = np.cumsum([seg[(a + t) % m] for t in range(ne_)])
            bend = min(inner, key=lambda k: abs(float(cum[(k - a) % m - 1]) - 0.5 * float(cum[-1])))
        conv.append(bend)
    return sorted(conv)


def _loop_corners(T: np.ndarray, t1: np.ndarray, thr: float) -> list[int]:
    """A closed flat loop's convex corners turning at least thr (_loop_turn's T, t1), a jog - a turn in and back out
    within PIECE_JOG nodes, a step of a cell or two in the edge - never one."""
    m = len(T)
    ok = np.ones(m, dtype=bool)
    conv = _turn_peaks(T, t1, ok, thr, 1)
    conc = _turn_peaks(T, t1, ok, PIECE_CONCAVE_DEG, -1)
    return [v for v in conv if all(min(abs(c - v), m - abs(c - v)) > PIECE_JOG for c in conc)]


def _crosses(p: np.ndarray, q: np.ndarray, a: np.ndarray, b: np.ndarray) -> bool:
    def o(u, v, w):
        return (v[0] - u[0]) * (w[1] - u[1]) - (v[1] - u[1]) * (w[0] - u[0])
    return o(p, q, a) * o(p, q, b) < 0 and o(a, b, p) * o(a, b, q) < 0


def _seg_dist(c: np.ndarray, p: np.ndarray, q: np.ndarray) -> float:
    d = q - p
    t = min(max(float((c - p) @ d) / max(float(d @ d), 1e-300), 0.0), 1.0)
    return float(np.linalg.norm(c - (p + t * d)))


def _piece_cut(P: np.ndarray, k: int, ok: np.ndarray, avoid: list, h: float) -> int | None:
    """The cut from the concave corner k: straight on along either edge it ends, or halving its turn, to the loop's
    node (ok) nearest where that line meets the loop - of those, the short cut meeting the loop nearest square that
    keeps clear of every hole; its position, or None."""
    from matplotlib.path import Path as MP
    m = len(P)
    e_in = P[k] - P[k - 1]
    e_out = P[k] - P[(k + 1) % m]
    e_in, e_out = e_in / max(float(np.linalg.norm(e_in)), 1e-300), e_out / max(float(np.linalg.norm(e_out)), 1e-300)
    bis = e_in + e_out
    dirs = [(e_in, 0.0), (e_out, 0.0)]
    if float(np.linalg.norm(bis)) > 1e-6:
        dirs.append((bis / float(np.linalg.norm(bis)), 0.5))
    poly = MP(P)
    _t1, T = _loop_turn(P)
    best = None
    for d, pen in dirs:
        hit = None
        for e in range(m):
            if e in (k, (k - 1) % m):
                continue
            a, b = P[e], P[(e + 1) % m]
            M = np.array([d, a - b]).T
            try:
                s, r = np.linalg.solve(M, a - P[k])
            except np.linalg.LinAlgError:
                continue
            if s > 1e-9 and -1e-9 <= r <= 1 + 1e-9 and (hit is None or s < hit[0]):
                hit = (s, e, r)
        if hit is None:
            continue
        _s, e, r = hit
        for q in (e, (e + 1) % m) if r < 0.5 else ((e + 1) % m, e):
            if not ok[q] or min(abs(q - k), m - abs(q - k)) < 2:
                continue
            Q = P[q]
            if any(_crosses(P[k], Q, P[x], P[(x + 1) % m]) for x in range(m)
                   if k not in (x, (x + 1) % m) and q not in (x, (x + 1) % m)):
                continue
            if not poly.contains_point(0.5 * (P[k] + Q)):
                continue
            if any(_seg_dist(c, P[k], Q) < rad + PIECE_HOLE_ROOM * h for c, rad in avoid):
                continue
            tg = P[(q + 1) % m] - P[q - 1]
            cu = Q - P[k]
            ang = math.degrees(math.acos(min(1.0, abs(float(tg @ cu)) / max(float(np.linalg.norm(tg) * np.linalg.norm(cu)),
                                                                           1e-300))))
            # (a cut ending on a corner of the loop leaves its pieces a corner short: taken only when no other is)
            score = (float(np.linalg.norm(cu)) / h + abs(90.0 - ang) / 30.0 + pen
                     + (PIECE_ON_CORNER if T[q] >= PIECE_CORNER_DEG else 0.0))
            # (a cut meeting the edge at a sliver's angle, or leaving a piece thinner than PIECE_THIN cells: taken
            # only when no other cut is)
            back = P[k] - Q
            for s_ in (2, -2):
                e_ = P[(q + s_) % m] - Q
                a_ = math.degrees(math.acos(min(1.0, max(-1.0, float(back @ e_) / max(
                    float(np.linalg.norm(back) * np.linalg.norm(e_)), 1e-300)))))
                if a_ < PIECE_SLIVER_DEG:
                    score += PIECE_LAST
            for part in ([(k + t) % m for t in range((q - k) % m + 1)], [(q + t) % m for t in range((k - q) % m + 1)]):
                Pp = P[part]
                per = float(np.sum(np.linalg.norm(np.roll(Pp, -1, axis=0) - Pp, axis=1)))
                if 2.0 * abs(_flat_area(Pp)) / max(per, 1e-300) < PIECE_THIN * h:
                    score += PIECE_LAST
            if best is None or score < best[0]:
                best = (score, q)
    return None if best is None else best[1]


def _three_cut(P: np.ndarray, ok: np.ndarray, cs: list[int], avoid: list, h: float):
    """A three-cornered piece cut in three as a person would: a line from a node of each side to one middle point,
    each side's node placed so all three pieces' opposite sides can match (the counts then fixed by the sides'),
    else at the side's middle. (the three nodes' positions, the middle point, the three cuts' counts) or None when a
    line would leave the piece or pass by a hole."""
    from matplotlib.path import Path as MP
    m = len(P)
    a, b, c = cs
    n = [(b - a) % m, (c - b) % m, (a - c) % m]                   # (edges: a to b, b to c, c to a)
    half = sum(n) // 2
    x = [half - n[0], half - n[1], half - n[2]]                  # (cuts from the middles of ab, bc, ca)
    want = [x[2], x[0], x[1]]                                    # (each side's node: this many edges from its start)
    mids = []
    for (s0, ns), w in zip(((a, n[0]), (b, n[1]), (c, n[2])), want, strict=True):
        w = w if 1 <= w <= ns - 1 else ns // 2
        opts = [t for t in sorted(range(1, ns), key=lambda t: abs(t - w)) if ok[(s0 + t) % m]]
        if not opts:
            return None
        mids.append((s0 + opts[0]) % m)
    c0 = np.mean([P[k] for k in mids], axis=0)
    poly = MP(P)

    def clear(centre):
        if not poly.contains_point(centre):
            return False
        for k in mids:
            if any(_crosses(P[k], centre, P[e], P[(e + 1) % m]) for e in range(m) if k not in (e, (e + 1) % m)):
                return False
            if any(_seg_dist(cc, P[k], centre) < rad + PIECE_HOLE_ROOM * h for cc, rad in avoid):
                return False
        return True
    # (the middle point: the side nodes' middle, else - a hole there - the nearest point to it, a little way off,
    # that leaves the hole whole in one piece; a hole right in the middle: not cut so - a junction drawn far aside
    # reads worse than the panel left to the zone route)
    centre = c0 if clear(c0) else None
    if centre is None:
        lo, hi = P.min(axis=0), P.max(axis=0)
        grid = [np.array([x_, y_]) for x_ in np.linspace(lo[0], hi[0], 17)[1:-1] for y_ in np.linspace(lo[1], hi[1], 17)[1:-1]]
        reach = 0.25 * float(np.mean([np.linalg.norm(P[k] - c0) for k in mids]))
        centre = next((q for q in sorted(grid, key=lambda q: float(np.linalg.norm(q - c0)))
                       if float(np.linalg.norm(q - c0)) <= reach and clear(q)), None)
    if centre is None:
        return None
    cnt = [max(1, int(round(float(np.linalg.norm(P[k] - centre)) / h))) for k in mids]
    if min(x) >= 1:
        cnt = [x[0], x[1], x[2]]
    return mids, centre, cnt


#: a ring panel: an inner loop at least this share of the outer loop's size (equivalent radii) is its bore - the panel
#: is cut from it out to the outer loop like an O-grid, never boxed as a hole ...
PIECE_BORE_SHARE = 0.3
#: ... in 2 to 4 pieces, each cut from the bore straight out to a corner of the outer loop or between its holes
PIECE_BORE_CUTS = (2, 3, 4)
#: ... a cut leaving the bore at most this far off square (degrees) - to clear a hole in the way
PIECE_BORE_SLANT = 50.0


def _bore_cuts(O: np.ndarray, Pb: np.ndarray, avoid: list, h: float) -> list[tuple[int, int]] | str:
    """A ring panel's cuts as a person makes an O-grid: from the bore (Pb, counter-clockwise) straight out to the outer
    loop (O, counter-clockwise) - at its corners, or where the bore faces between its holes -, each clear of every hole
    and of the loops, so each piece is four-sided: its outer arc, a cut, its bore arc, a cut. Of the sets of 2-4 cuts,
    the one whose pieces have fewest corners inside their outer arcs, outer and bore arcs nearest in count, cuts nearest
    square to the bore and alike in length. [(outer position, bore position)] counter-clockwise, or why not."""
    from itertools import combinations

    from matplotlib.path import Path as MP
    m, mb = len(O), len(Pb)
    c = _flat_centroid(Pb)
    t1, T = _loop_turn(O)
    corners = _loop_corners(T, t1, PIECE_CORNER_DEG)
    ang = np.arctan2(O[:, 1] - c[1], O[:, 0] - c[0])
    cand = list(corners)
    for th in np.linspace(-math.pi, math.pi, 12, endpoint=False):
        q = int(np.argmin(np.abs(np.angle(np.exp(1j * (ang - th))))))
        if all(min(abs(q - x), m - abs(q - x)) > 3 for x in cand):
            cand.append(q)
    po, pb = MP(O), MP(Pb)
    valid = {}
    for q in cand:
        # (from the bore's node facing it - or, a hole in the way, the nearest bore node whose cut clears every hole,
        # the cut leaving the bore at most PIECE_BORE_SLANT off square)
        Bq = O[q]
        for b in np.argsort(np.linalg.norm(Pb - Bq, axis=1)):
            b = int(b)
            A = Pb[b]
            ln = float(np.linalg.norm(Bq - A))
            nb = Pb[(b + 1) % mb] - Pb[b - 1]
            out_n = np.array([nb[1], -nb[0]]) / max(float(np.linalg.norm(nb)), 1e-300)  # (out of the bore: its right)
            dev = math.degrees(math.acos(min(1.0, max(-1.0, float(out_n @ (Bq - A)) / max(ln, 1e-300)))))
            if dev > PIECE_BORE_SLANT:
                continue
            if ln < 1.0 * h:
                break
            mid = 0.5 * (A + Bq)
            if not po.contains_point(mid) or pb.contains_point(mid):
                continue
            if any(_seg_dist(cc, A, Bq) < rad + PIECE_HOLE_ROOM * h for cc, rad in avoid):
                continue
            if any(_crosses(A, Bq, O[e], O[(e + 1) % m]) for e in range(m) if q not in (e, (e + 1) % m)):
                continue
            if any(_crosses(A, Bq, Pb[e], Pb[(e + 1) % mb]) for e in range(mb) if b not in (e, (e + 1) % mb)):
                continue
            valid[q] = (b, ln / h, dev)
            break
    _trace("bore cuts", sorted(cand), {q: (v[0], round(v[1], 1), round(v[2])) for q, v in valid.items()})
    qs = sorted(valid)
    d_ob = np.min(np.linalg.norm(O[:, None, :] - Pb[None, :, :], axis=2), axis=1) / h     # (edge to bore, cells)
    best = None
    for K_ in PIECE_BORE_CUTS:
        for sub in combinations(qs, K_):
            bs = [valid[q][0] for q in sub]
            # (the bore ends in the same turn as the outer ends, each piece's bore arc at least a cell)
            rot = int(np.argmin(bs))
            if any((bs[(rot + k + 1) % K_] - bs[(rot + k) % K_]) % mb < 1 for k in range(K_ - 1)) or \
                    sorted(bs) != bs[rot:] + bs[:rot] or len(set(bs)) < K_:
                continue
            cost = 1.5 * K_
            for k in range(K_):
                qa, qb = sub[k], sub[(k + 1) % K_]
                ba, bb = bs[k], bs[(k + 1) % K_]
                n_o, n_b = (qb - qa) % m or m, (bb - ba) % mb or mb
                r = max(n_o, n_b) / max(min(n_o, n_b), 1)
                if r > 2 ** (PANEL_CHANGE_ROWS + 1) or min(n_o, n_b) < 2:
                    cost = math.inf
                    break
                inside = [x for x in corners if 0 < (x - qa) % m < (qb - qa) % m]
                la, lb = valid[qa][1], valid[qb][1]
                cost += (sum(T[x] / 45.0 + (30.0 if T[x] >= PANEL_CORNER_DEG else 0.0) for x in inside)
                         + (10.0 if n_b > 0.45 * mb else 0.0)
                         + 2.0 * (r - 1.0) + (2.0 if r > 2.0 else 0.0)
                         + (max(la, lb) / min(la, lb) - 1.0) + (5.0 if min(la, lb) < 2.0 else 0.0))
                # (a waist - the edge coming much nearer the bore between the cuts than at them: the rows across
                # squeezed there - is cut at instead)
                waist = float(min(d_ob[(qa + t) % m] for t in range((qb - qa) % m or m)))
                cost += 3.0 * max(0.0, min(la, lb) / max(waist, 0.5) - 2.0)
            if math.isfinite(cost):
                cost += sum(valid[q][2] / 45.0 for q in sub)
                if best is None or cost < best[0]:
                    best = (cost, [(q, valid[q][0]) for q in sub])
    if best is None:
        return "the ring panel round its bore has no set of clear cuts from the bore out to its edge"
    _trace("bore best", round(best[0], 2), best[1])
    return best[1]


def _panel_pieces(outer: list[int], uv: dict, holes: list, h: float):
    """A panel that is not four-sided cut into four-sided pieces (_piece_corners, _piece_cut, again on each piece),
    each cut's count chosen so each piece's opposite sides match where they can (a count change - one all-quad row
    in that piece - where they cannot), every node of the panel's edge kept. ([(4 sides of node ids - a cut's new
    nodes under CUT0 + k -, the holes in it)], [the cuts' new flat points, k in order]) or why not."""
    from itertools import product

    from matplotlib.path import Path as MP
    avoid = [(_flat_centroid(P), float(np.max(np.linalg.norm(P - _flat_centroid(P), axis=1)))) for _lp, P, _f in holes]
    cuts: list[tuple[int, int]] = []
    prov: list[int] = []
    uv = dict(uv)
    centres: list = []

    def expand(toks, counts):
        ids, Pl, ok = [], [], []
        for tk in toks:
            if isinstance(tk, tuple):
                _c, ci, fwd = tk
                A, Bp = uv[cuts[ci][0]], uv[cuts[ci][1]]
                n = counts[ci]
                ts = list(range(1, n)) if fwd else list(range(n - 1, 0, -1))
                for t in ts:
                    ids.append(("c", ci, t))
                    Pl.append(A + (t / n) * (Bp - A))
                    ok.append(False)
            else:
                ids.append(tk)
                Pl.append(uv[tk])
                ok.append(True)
        return ids, np.asarray(Pl, dtype=float), np.asarray(ok)
    work = [list(outer)]
    done = []
    # (a ring panel - one inner loop near the panel's own size, its bore -: cut from the bore out to the edge first,
    # an O-grid, each piece its outer arc, a cut, its bore arc, a cut; a piece with a corner left in its arc is cut on)
    O = np.asarray([uv[v] for v in outer])
    r_eq = [math.sqrt(abs(_flat_area(P)) / math.pi) for _lp, P, _f in holes]
    if holes and max(r_eq) >= PIECE_BORE_SHARE * math.sqrt(abs(_flat_area(O)) / math.pi):
        ib = int(np.argmax(r_eq))
        bore, Pb = holes[ib][0], holes[ib][1]
        others = [x for i, x in enumerate(avoid) if i != ib]
        got = _bore_cuts(O, Pb, others, h)
        if isinstance(got, str):
            return got
        avoid, holes = others, [x for i, x in enumerate(holes) if i != ib]
        mo, mb = len(outer), len(bore)
        cis = []
        for q, b in got:
            cis.append(len(cuts))
            cuts.append((outer[q], bore[b]))
            prov.append(max(1, int(round(float(np.linalg.norm(O[q] - Pb[b])) / h))))
        t1, T = _loop_turn(O)
        strong = set(_loop_corners(T, t1, PANEL_CORNER_DEG))
        work = []
        for k in range(len(got)):
            (qa, ba), (qb, bb) = got[k], got[(k + 1) % len(got)]
            arc = [outer[(qa + t) % mo] for t in range((qb - qa) % mo or mo)] + [outer[qb]]
            back = [bore[(bb - t) % mb] for t in range((bb - ba) % mb or mb)] + [bore[ba]]
            toks = arc + [("c", cis[(k + 1) % len(got)], True)] + back + [("c", cis[k], False)]
            if any(0 < (x - qa) % mo < (qb - qa) % mo for x in strong):
                work.append(toks)
            else:
                done.append((toks, [outer[qa], outer[qb], bore[bb], bore[ba]]))
    while work:
        toks = work.pop()
        ids, P, ok = expand(toks, prov)
        r = _piece_corners(P, ok, three=len(done) + len(work) + 3 <= PIECES_MAX)
        if isinstance(r, tuple):
            got3 = _three_cut(P, ok, r[1], avoid, h)
            if got3 is None:
                r = _piece_corners(P, ok, three=False)
            else:
                mids, centre, xs_ = got3
                kc = CEN0 + len(centres)
                centres.append(centre)
                uv[kc] = centre
                mid_ids = [ids[k] for k in mids]
                cis = []
                for k_, mi in enumerate(mid_ids):
                    cis.append(len(cuts))
                    cuts.append((mi, kc))
                    prov.append(xs_[k_])
                for k_ in range(3):
                    # (the piece round the corner between two of the side nodes)
                    ix = toks.index(mid_ids[k_ - 1])
                    seq = toks[ix:] + toks[:ix]
                    work.append(seq[:seq.index(mid_ids[k_]) + 1] + [("c", cis[k_], True), kc, ("c", cis[k_ - 1], False)])
                continue
        if isinstance(r, list):
            done.append((toks, [ids[k] for k in r]))
            continue
        if r < 0:
            return "a piece of the panel has no room for four corners"
        q = _piece_cut(P, r, ok, avoid, h)
        if q is None:
            return "a concave corner of the panel has no clear cut (it would pass through a hole)"
        if len(done) + len(work) + 2 > PIECES_MAX:
            return f"the panel would take more than {PIECES_MAX} four-sided pieces"
        ka, kb = ids[r], ids[q]
        ci = len(cuts)
        cuts.append((ka, kb))
        prov.append(max(1, int(round(float(np.linalg.norm(uv[ka] - uv[kb])) / h))))
        ia = toks.index(ka)
        seq = toks[ia:] + toks[:ia]
        jb = seq.index(kb)
        work.append(seq[:jb + 1] + [("c", ci, False)])
        work.append(seq[jb:] + [ka, ("c", ci, True)])
    # (each piece's sides: a fixed count plus its cuts' counts; the counts that match most opposite sides, nearest
    # each cut's own length over the cell size)
    eqs = []
    for toks, cids in done:
        m = len(toks)
        pos = [toks.index(c) for c in cids]
        sides = []
        for a, b in zip(pos, pos[1:] + pos[:1], strict=True):
            run = [toks[(a + t) % m] for t in range((b - a) % m + 1)]
            cs_ = [tk[1] for tk in run if isinstance(tk, tuple)]
            sides.append((sum(1 for tk in run if not isinstance(tk, tuple)) - 1 - len(cs_), cs_))
        eqs.append(sides)
    n_c = len(cuts)
    span = 4 if n_c <= 3 else (2 if n_c <= 5 else 1)
    best = None
    for cnt in product(*[range(max(1, p - span), p + span + 1) for p in prov]):
        cost = 0.5 * sum(abs(c - p) for c, p in zip(cnt, prov, strict=True))
        for sides in eqs:
            ln = [k + sum(cnt[c] for c in cl) for k, cl in sides]
            if min(ln) < 1:
                cost = math.inf
                break
            for x, y in ((0, 2), (1, 3)):
                if ln[x] != ln[y]:
                    cost += 4.0 + abs(ln[x] - ln[y]) + (20.0 if max(ln[x], ln[y]) > 3 * min(ln[x], ln[y]) else 0.0)
        if best is None or cost < best[0]:
            best = (cost, list(cnt))
    if best is None or not math.isfinite(best[0]):
        return "the panel's pieces' counts do not fit"
    counts = best[1]
    pid, cut_pts = {}, []
    for k, cp in enumerate(centres):
        pid[CEN0 + k] = CUT0 + len(cut_pts)
        cut_pts.append(cp)
    for ci, (a, b) in enumerate(cuts):
        for t in range(1, counts[ci]):
            pid[("c", ci, t)] = CUT0 + len(cut_pts)
            cut_pts.append(uv[a] + (t / counts[ci]) * (uv[b] - uv[a]))
    pieces = []
    for toks, cids in done:
        ids, P, _ok = expand(toks, counts)
        ids = [pid.get(x, x) for x in ids]
        m = len(ids)
        pos = [ids.index(pid.get(c, c)) for c in cids]
        sides = [[ids[(a + t) % m] for t in range((b - a) % m + 1)] for a, b in zip(pos, pos[1:] + pos[:1], strict=True)]
        poly = MP(P)
        pieces.append((sides, [hl for hl, (c, _r) in zip(holes, avoid, strict=True) if poly.contains_point(c)]))
    if sum(len(x[1]) for x in pieces) != len(holes):
        return "a hole lies on a cut between the panel's pieces"
    return pieces, cut_pts


def _tfi_grid(b: np.ndarray, t: np.ndarray, l_: np.ndarray, r: np.ndarray) -> np.ndarray:
    """The grid (len(b), len(l_), 2) of a four-sided flat area by transfinite interpolation from its four sides (b, t
    running the same way, l_, r from b's ends to t's): rows follow the sides' bends, each side's own spacing kept."""
    def frac(Q):
        d = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(Q, axis=0), axis=1))])
        return d / max(float(d[-1]), 1e-300)
    ub, ut, vl, vr = frac(b), frac(t), frac(l_), frac(r)
    P00, P10, P01, P11 = b[0], b[-1], t[0], t[-1]
    G = np.zeros((len(b), len(l_), 2))
    for i in range(len(b)):
        for j in range(len(l_)):
            v0 = 0.5 * (vl[j] + vr[j])
            u = (1 - v0) * ub[i] + v0 * ut[i]
            v = (1 - u) * vl[j] + u * vr[j]
            G[i, j] = ((1 - v) * b[i] + v * t[i] + (1 - u) * l_[j] + u * r[j]
                       - ((1 - u) * (1 - v) * P00 + u * (1 - v) * P10 + (1 - u) * v * P01 + u * v * P11))
    return G


#: a panel's count change between two opposite sides: one row along the side, or spread over up to this many of the
#: grid's nearest rows too (never through a washer's box) ...
PANEL_CHANGE_ROWS = 3
#: ... spread wider when one row would put a 2:1 cell on more than this share of its cells (a ring of knots)
PANEL_CHANGE_CROWD = 0.5


def _flat_folds(at, quads) -> int:
    """How many flat quads (keys -> (u, v) by at) are turned over or folded (a corner turning the wrong way)."""
    if not quads:
        return 0
    P = np.asarray([[at(x) for x in q] for q in quads], dtype=float)
    nxt = np.roll(P, -1, axis=1) - P
    prv = np.roll(P, 1, axis=1) - P
    cr = nxt[..., 0] * prv[..., 1] - nxt[..., 1] * prv[..., 0]
    sg = 1.0 if float(cr.sum()) >= 0 else -1.0                  # (the band's own turn: a quad turned over counts)
    return int(np.sum((cr * sg).min(axis=1) <= 0))


def _change_rows(kind,K, Nu, Nv, B, Rr, T, L, a, c, d, tr_lr, tr_tb, boxes, quads, at, pts):
    """A four-sided grid's count change along its right ("lr") or top ("tb") side: the one all-quad row between the
    grid and that side, or - where one row cannot take the change, leaves cells past Nastran's limits or crowds its
    2:1 cells into a ring of knots - that row and up to PANEL_CHANGE_ROWS of the grid's nearest rows laid again as one
    band, the change spread over them. (all quads - the grid's dropped ones gone -, new trias) or None."""
    N_ = Nu if kind == "lr" else Nv
    busy = {x for b in boxes for x in (range(b[3], b[3] + b[5] + 1) if kind == "lr" else range(b[4], b[4] + b[6] + 1))}
    n0 = len(pts)
    best = None
    # (both sides changing: the top band runs over the right one's corner node, so it stays one row)
    k_max = 0 if (kind == "tb" and tr_lr) else PANEL_CHANGE_ROWS
    for k in range(k_max + 1):
        if k >= N_ or (k and any(x in busy for x in range(N_ - k, N_))):
            break
        if kind == "lr":
            ct = c - 1 if tr_tb else c
            sides = [list(B[Nu - k:a + 1]), list(Rr[:ct + 1]), [Rr[ct]] + [K[i, Nv] for i in range(Nu, Nu - k - 1, -1)],
                     [K[Nu - k, j] for j in range(Nv, -1, -1)]]
            drop = {(K[i, j], K[i + 1, j], K[i + 1, j + 1], K[i, j + 1]) for i in range(Nu - k, Nu) for j in range(Nv)}
        elif tr_lr:
            sides = [[K[i, Nv] for i in range(Nu + 1)] + [Rr[c - 1]], [Rr[c - 1], Rr[c]], T[::-1], [L[d], L[d - 1]]]
            drop = set()
        else:
            sides = [[K[i, Nv - k] for i in range(Nu + 1)], list(Rr[Nv - k:c + 1]), T[::-1],
                     [L[j] for j in range(d, Nv - k - 1, -1)]]
            drop = {(K[i, j], K[i + 1, j], K[i + 1, j + 1], K[i, j + 1]) for i in range(Nu) for j in range(Nv - k, Nv)}
        n_a, n_b = max(len(sides[0]), len(sides[2])) - 1, min(len(sides[0]), len(sides[2])) - 1
        tries = [None] if k == 0 else [(lim, mid, sp) for lim in (2, 3)
                                       for mid, sp in dict.fromkeys((m_, s_) for _t, _l, m_, s_ in ROW_LAYOUTS)]
        for tr in tries:
            del pts[n0:]
            if tr is None:
                got = _strip_lay(sides, at, pts)
            else:
                # (every row of the band takes a share of the change)
                got = _lay_rows(sides, at, pts, k + 1, tr[0], tr[1], tr[2])
                got = None if isinstance(got, str) else got
            if got is None:
                continue
            # (crowded: a row whose 2:1 cells stand on more than PANEL_CHANGE_CROWD of its cells, or a 3:1 cell)
            rc = _row_counts(n_a, n_b, k + 1, k + 1, 2)
            crowd = bool(got[2]["cells"].get("31", 0)) or rc is None or any(
                (rc[0][j] - rc[0][j + 1]) > PANEL_CHANGE_CROWD * rc[0][j + 1] for j in range(len(rc[0]) - 1))
            score = (_flat_folds(at, got[0]), crowd, _flat_past(at, got[0], got[1]), k)
            _trace("change rows", kind, k, tr, score)
            if best is None or score < best[0]:
                best = (score, got, list(pts[n0:]), drop)
            if score[:3] == (0, False, 0):
                break
        if best is not None and best[0][:3] == (0, False, 0):
            break
    del pts[n0:]
    if best is None:
        return None
    _s, got, new_pts, drop = best
    pts.extend(new_pts)
    return [q for q in quads if tuple(q) not in drop] + list(got[0]), list(got[1]), best[0][-1] + 1


#: a face line inside a panel is smooth when the elements either side of it turn at most this much (degrees)
PANEL_SMOOTH_DEG = 20.0


def _faces_smooth(mesh: ShellMesh, conn, reg: frozenset[int], face: dict, ee_all) -> str:
    """'' when every face line inside the region is smooth - the elements either side turning at most
    PANEL_SMOOTH_DEG, alike in thickness, mid-surface and part -, else why not; also why when it holds one face."""
    X = mesh.xyz
    if len({face.get(e) for e in reg}) < 2:
        return "the faces round it could not be told apart"

    def nrm(e):
        P = X[conn[e]]
        n = np.cross(P[2] - P[0], P[-1] - P[1] if len(P) == 4 else P[1] - P[0])
        return n / max(float(np.linalg.norm(n)), 1e-300)
    worst = 0.0
    within = []
    for (_a, _b), es in ee_all.items():
        if len(es) != 2 or es[0] not in reg or es[1] not in reg:
            continue
        e1, e2 = es
        if face.get(e1) == face.get(e2):
            within.append(math.degrees(math.acos(min(1.0, abs(float(nrm(e1) @ nrm(e2)))))))
            continue
        # (each new element takes the kind of the old one nearest it: only the thickness must match across the line)
        if abs(float(mesh.wall[e1]) - float(mesh.wall[e2])) > 0.02 * max(abs(float(mesh.wall[e1])), 1e-9):
            return "the faces either side of the line differ in thickness"
        worst = max(worst, math.degrees(math.acos(min(1.0, abs(float(nrm(e1) @ nrm(e2)))))))
    # (a tangent line on a curved face turns as much as the face's own cells do across it)
    curv = float(np.percentile(within, 95)) if within else 0.0
    if worst > max(PANEL_SMOOTH_DEG, 1.25 * curv):
        return f"the line is a bend of {worst:.0f} deg (the faces' own cells turn {curv:.0f}), kept as it is"
    return ""


#: a four-sided area whose facing sides differ in count by at most this many cells each way: the difference is taken
#: at the hole itself - its washer's box that much wider on the side with more, the extra grid lines ending on the
#: washer - so no count-change row (and none of its knots) is laid ...
SPLIT_MAX = 2
#: ... the boxes tried, best first, at most this many
SPLIT_TRIES = 6


def _line_x(p0: np.ndarray, p1: np.ndarray, q0: np.ndarray, q1: np.ndarray) -> np.ndarray:
    """Where the flat lines p0-p1 and q0-q1 cross (p's middle when they run alike)."""
    try:
        s_, _t = np.linalg.solve(np.array([p1 - p0, q0 - q1]).T, q0 - p0)
    except np.linalg.LinAlgError:
        s_ = 0.5
    return p0 + s_ * (p1 - p0)


def _split_grid(sides, hole, uv, args, pts: list):
    """A four-sided area with one round free hole whose facing sides differ a little in count (SPLIT_MAX), laid as a
    person would: the grid's lines straight from each kept edge node to the one facing it - counted from the left
    and bottom up to the hole, from the right and top beyond it - so the lines the longer sides have more of end on
    the hole's washer: its box ku cells wide below, ku + the difference above (and so for its rows). No count-change
    row. The washer ONE concentric ring (or two even layers when asked) of evenly spaced cells, its outer nodes -
    the box's - on a circle, the rows within COLLAR_CELLS cells bent gently to meet it. Of the boxes: nearest the
    washer's circle, the count nearest the rule's, centred on the hole; the first that folds nowhere, fewest cells
    past Nastran's limits. New points are appended to pts. (quads, the hole's box entry, its note entry) or None."""
    B, R, T, L = list(sides[0]), list(sides[1]), list(sides[2][::-1]), list(sides[3][::-1])
    a, c, b, d = len(B) - 1, len(R) - 1, len(T) - 1, len(L) - 1
    du, dv = b - a, c - d
    lp, P, free = hole
    if not free or (du == 0 and dv == 0) or abs(du) > SPLIT_MAX or abs(dv) > SPLIT_MAX:
        return None
    c0 = _flat_centroid(P)
    rad = np.linalg.norm(P - c0, axis=1)
    if float(rad.min()) <= 0 or float(rad.max()) > 1.25 * float(rad.min()):
        return None
    D, dl = _rim_dense(P)
    r = float(dl[-1]) / (2 * math.pi)
    UB, UR, UT, UL = (np.asarray([uv[v] for v in s], dtype=float) for s in (B, R, T, L))
    h = float(np.mean(np.concatenate([np.linalg.norm(np.diff(U_, axis=0), axis=1) for U_ in (UB, UR, UT, UL)])))
    layers = _layers_asked(args, lp)
    w_user = args.get("ring_width_mm")
    w0 = float(w_user) * layers if w_user else _washer_width(2 * r, h, layers)
    want = int(args.get("rim_count") or _washer_count(2 * r, h))

    def off(p, q):
        # (the hole's middle this far to the left of the line p -> q)
        e_ = q - p
        return float(e_[0] * (c0[1] - p[1]) - e_[1] * (c0[0] - p[0])) / max(float(np.linalg.norm(e_)), 1e-300)
    lo_, hi_ = 0.3 * r, r + w0 + 1.5 * h
    lefts = [i for i in range(1, a) if i <= b - 1 and lo_ <= -off(UB[i], UT[i]) <= hi_]
    rights = [e for e in range(1, a) if 1 <= e + du <= b - 1 and lo_ <= off(UB[e], UT[e + du]) <= hi_]
    bots = [j for j in range(1, d) if j <= c - 1 and lo_ <= off(UL[j], UR[j]) <= hi_]
    tops = [f for f in range(1, d) if 1 <= f + dv <= c - 1 and lo_ <= -off(UL[f], UR[f + dv]) <= hi_]
    cands = []
    for i0 in lefts:
        for e in rights:
            ku_b, ku_t = e - i0, e - i0 + du
            if ku_b < 1 or ku_t < 1:
                continue
            for j0 in bots:
                for f in tops:
                    kv_l, kv_r = f - j0, f - j0 + dv
                    if kv_l < 1 or kv_r < 1:
                        continue
                    nb = ku_b + ku_t + kv_l + kv_r
                    c00 = _line_x(UB[i0], UT[i0], UL[j0], UR[j0])
                    c10 = _line_x(UB[e], UT[e + du], UL[j0], UR[j0])
                    c11 = _line_x(UB[e], UT[e + du], UL[f], UR[f + dv])
                    c01 = _line_x(UB[i0], UT[i0], UL[f], UR[f + dv])
                    box = np.vstack([p0 + (p1 - p0) * t / n_ for p0, p1, n_ in (
                        (c00, c10, ku_b), (c10, c11, kv_r), (c11, c01, ku_t), (c01, c00, kv_l)) for t in range(n_)])
                    rho = np.linalg.norm(box - c0, axis=1)
                    w = w0 if w_user else min(max(float(rho.mean()) - r, 0.8 * w0), 1.25 * w0)
                    cen = float(np.linalg.norm(np.mean([c00, c10, c11, c01], axis=0) - c0)) / h
                    if float(rho.min()) < r + 0.3 * w or cen > 0.75:
                        continue
                    sqr = abs(math.log(max(2 * math.pi * (r + 0.5 * w) / nb, 1e-9) / max(w / layers, 1e-9)))
                    cands.append((float(np.mean(np.abs(rho - (r + w)))) / h + 0.4 * abs(nb - want) + cen + 0.5 * sqr,
                                  i0, e, j0, f, w))
    cands.sort()
    _trace("split cands", want, [(round(x[0], 2), x[2] - x[1], x[2] - x[1] + du, x[4] - x[3], x[4] - x[3] + dv)
                                 for x in cands[:8]])
    if not cands:
        _trace("split none", (a, c, b, d), len(lefts), len(rights), len(bots), len(tops), round(r / h, 2),
               round(w0 / h, 2))
    n_base = len(pts)

    def at(key):
        return pts[key[1]] if isinstance(key, tuple) else uv[key]

    def new(p):
        pts.append(np.asarray(p, dtype=float).copy())
        return ("ring", len(pts) - 1)
    angD = np.arctan2(D[:, 1] - c0[1], D[:, 0] - c0[0])
    best = None
    for _cost, i0, e, j0, f, w in cands[:SPLIT_TRIES]:
        del pts[n_base:]
        ku_b, ku_t, kv_l, kv_r = e - i0, e - i0 + du, f - j0, f - j0 + dv
        # (the lines running right through: columns (bottom node, top node), rows (left node, right node))
        cols = [(i, i) for i in range(i0 + 1)] + [(e + t, e + du + t) for t in range(a - e + 1)]
        rows = [(j, j) for j in range(j0 + 1)] + [(f + t, f + dv + t) for t in range(d - f + 1)]
        nL, nB, nc, nr = i0 + 1, j0 + 1, len(cols), len(rows)
        X: dict = {}
        for p_, (ib, it) in enumerate(cols):
            for q_, (jl, jr) in enumerate(rows):
                if q_ == 0:
                    X[p_, q_] = B[ib]
                elif q_ == nr - 1:
                    X[p_, q_] = T[it]
                elif p_ == 0:
                    X[p_, q_] = L[jl]
                elif p_ == nc - 1:
                    X[p_, q_] = R[jr]
                else:
                    X[p_, q_] = new(_line_x(UB[ib], UT[it], UL[jl], UR[jr]))
        c00, c10, c11, c01 = X[nL - 1, nB - 1], X[nL, nB - 1], X[nL, nB], X[nL - 1, nB]

        def seg(k0, k1, n_):
            p0, p1 = at(k0), at(k1)
            return [new(p0 + (p1 - p0) * t / n_) for t in range(1, n_)]
        bs, rs, ts, ls = seg(c00, c10, ku_b), seg(c10, c11, kv_r), seg(c01, c11, ku_t), seg(c00, c01, kv_l)
        quads = [[X[p_, q_], X[p_ + 1, q_], X[p_ + 1, q_ + 1], X[p_, q_ + 1]]
                 for p_ in range(nc - 1) for q_ in range(nr - 1) if p_ != nL - 1 and q_ != nB - 1]

        def blk(bot, top, lef, rig, quads=quads):
            # (a block between the box and the area's edge: rows between its four sides - transfinite)
            nu_, nv_ = len(bot) - 1, len(lef) - 1
            Gt = _tfi_grid(*(np.asarray([at(k) for k in s]) for s in (bot, top, lef, rig)))
            Kb = {}
            for i in range(nu_ + 1):
                for j in range(nv_ + 1):
                    Kb[i, j] = (bot[i] if j == 0 else top[i] if j == nv_ else lef[j] if i == 0
                                else rig[j] if i == nu_ else new(Gt[i, j]))
            quads += [[Kb[i, j], Kb[i + 1, j], Kb[i + 1, j + 1], Kb[i, j + 1]] for i in range(nu_) for j in range(nv_)]
        blk(B[i0:e + 1], [c00] + bs + [c10], [X[nL - 1, q_] for q_ in range(nB)], [X[nL, q_] for q_ in range(nB)])
        blk([c01] + ts + [c11], T[i0:e + du + 1], [X[nL - 1, q_] for q_ in range(nB, nr)],
            [X[nL, q_] for q_ in range(nB, nr)])
        blk([X[p_, nB - 1] for p_ in range(nL)], [X[p_, nB] for p_ in range(nL)], L[j0:f + 1], [c00] + ls + [c01])
        blk([X[p_, nB - 1] for p_ in range(nL, nc)], [X[p_, nB] for p_ in range(nL, nc)], [c10] + rs + [c11],
            R[j0:f + dv + 1])
        # (the box's nodes onto the washer's circle, evenly spaced - turned to move them least -, and the rows
        # within COLLAR_CELLS cells bent to follow: each node moved as the mean of its neighbours is)
        loop = [c00] + bs + [c10] + rs + [c11] + ts[::-1] + [c01] + ls[::-1]
        nb = len(loop)
        LP = np.asarray([at(k) for k in loop])
        phi = np.arctan2(LP[:, 1] - c0[1], LP[:, 0] - c0[0])
        step = 2 * math.pi * np.arange(nb) / nb
        th = float(np.angle(np.sum(np.exp(1j * (phi - step))))) + step
        tgt = c0 + (r + w) * np.stack([np.cos(th), np.sin(th)], axis=1)
        nbr: dict = {}
        for q4 in quads:
            for x_, y_ in zip(q4, q4[1:] + q4[:1], strict=True):
                nbr.setdefault(x_, set()).add(y_)
                nbr.setdefault(y_, set()).add(x_)
        disp = {k: tgt[t] - LP[t] for t, k in enumerate(loop)}
        seen, front, mov = set(loop), list(loop), []
        for _s in range(COLLAR_CELLS):
            nxt = [y_ for k in front for y_ in nbr.get(k, ()) if y_ not in seen and not seen.add(y_)]
            mov += [k for k in nxt if isinstance(k, tuple)]
            front = nxt
        zero = np.zeros(2)
        for k in mov:
            disp[k] = zero
        for _s in range(80):
            for k in mov:
                disp[k] = np.mean([disp.get(y_, zero) for y_ in nbr[k]], axis=0)
        for k, dv_ in disp.items():
            pts[k[1]] = pts[k[1]] + dv_
        # (the washer: the rim laid again, each node on its outer node's radial line; its even layers)
        rows_k = [[new(D[int(np.argmin(np.abs(np.angle(np.exp(1j * (angD - t_))))))]) for t_ in th]]
        for m_ in range(1, layers):
            rows_k.append([new(at(rows_k[0][t]) + (tgt[t] - at(rows_k[0][t])) * m_ / layers) for t in range(nb)])
        rows_k.append(loop)
        for a_, b_ in zip(rows_k[:-1], rows_k[1:], strict=True):
            quads += [[b_[t], b_[(t + 1) % nb], a_[(t + 1) % nb], a_[t]] for t in range(nb)]
        if _flat_folds(at, quads) or _quad_worst(np.asarray([[at(x) for x in q4] for q4 in quads],
                                                            dtype=float)) >= 180.0:
            _trace("split fold", (ku_b, ku_t, kv_l, kv_r))
            continue
        past = _flat_past(at, quads, [])
        _trace("split", (ku_b, ku_t, kv_l, kv_r), nb, round(w, 2), past)
        if best is None or past < best[0]:
            best = (past, list(pts[n_base:]), quads, (ku_b, ku_t, kv_l, kv_r, nb, w))
        if past == 0:
            break
    del pts[n_base:]
    if best is None:
        return None
    _past, new_pts, quads, (ku_b, ku_t, kv_l, kv_r, nb, w) = best
    pts.extend(new_pts)
    return quads, (lp, P, True), (len(lp), nb, f"{ku_b}/{ku_t}", f"{kv_l}/{kv_r}", True, w, layers)


def _panel_grid(mesh, cad, rim: list[int], args) -> ToolResult | str:
    """The WHOLE-PANEL grid (the founder's layout): the hole's panel - its face part, out to its feature lines or free
    edges - laid again as one grid whose rows run straight across it; every hole of the panel set in a box of that
    grid (k x k of its cells) with ONE ring, the washer, from the rim (laid again with 4k divisions; 2 (k_u + k_v) for
    an oblong hole) out to the box's nodes - so each box's sides run on as grid lines to the panel's edges, cutting it
    into the hole's cell, strips and rectangles. The panel's edge nodes stay; where its opposite sides have different
    counts the change is taken in one all-quad row along the side furthest from the holes. Why not, when the panel is
    not four-sided or the grid does not fit."""
    X = mesh.xyz
    conn = _conn(mesh)
    ne = _node_elems(conn)
    ee_all = _edge_elems(conn)
    seeds = sorted({e for v in rim for e in ne.get(v, [])})
    # (own: a four-sided area of the panel round the hole, its corners given - _sub_panel - laid the same way)
    own = args.get("_reg")
    if own is not None:
        reg = frozenset(own)
    else:
        reg = _face_flood(mesh, cad, seeds, limit=PANEL_MAX)
        if len(reg) >= PANEL_MAX:
            return f"the panel is larger than {PANEL_MAX} elements"
    loops = _loops(conn, reg)
    rim_set = set(rim)
    uv, tris = _flatten(mesh, reg)
    tube = _tube_uv(X, conn, reg, loops) if own is None else None
    if tube is not None:
        # (a tube's wall: laid flat as the ring its two ends bound - a map that keeps its holes round)
        uv = tube
    Ls = [np.asarray([uv[v] for v in lp]) for lp in loops]
    areas = [_flat_area(P) for P in Ls]
    io = int(np.argmax(np.abs(areas)))
    if areas[io] < 0:                                  # (the outer loop counter-clockwise in the flat map)
        uv = {v: np.asarray([p[0], -p[1]]) for v, p in uv.items()}
    outer = loops[io]
    inner = [lp for i, lp in enumerate(loops) if i != io]
    if own is not None and not any(set(lp) == rim_set for lp in inner):
        return "the hole's rim is not wholly inside the area round it"
    if not any(set(lp) == rim_set for lp in inner):
        # (a face line crossing the rim: where it is smooth - the faces meeting tangent, alike in thickness - the faces
        # round the rim are taken as one panel, one washer across the line, as a person releases a tangent edge)
        fo: dict = {}
        reg2 = _face_flood(mesh, cad, seeds, limit=PANEL_MAX, all_faces=True, face_out=fo)
        why = _faces_smooth(mesh, conn, reg2, fo, ee_all)
        if why:
            return ("the hole's rim is not wholly inside one panel (a face line crosses it or it meets the panel's "
                    f"edge; {why})")
        if len(reg2) >= PANEL_MAX:
            return f"the panel is larger than {PANEL_MAX} elements"
        reg = reg2
        loops = _loops(conn, reg)
        uv, tris = _flatten(mesh, reg)
        tube = _tube_uv(X, conn, reg, loops)
        if tube is not None:
            uv = tube
        Ls = [np.asarray([uv[v] for v in lp]) for lp in loops]
        areas = [_flat_area(P) for P in Ls]
        io = int(np.argmax(np.abs(areas)))
        if areas[io] < 0:
            uv = {v: np.asarray([p[0], -p[1]]) for v, p in uv.items()}
        outer = loops[io]
        inner = [lp for i, lp in enumerate(loops) if i != io]
        if not any(set(lp) == rim_set for lp in inner):
            return "the hole's rim is not wholly inside one panel (it meets the panel's edge)"
    O = np.asarray([uv[v] for v in outer])
    if _flat_area(O) < 0:
        outer, O = outer[::-1], O[::-1]
    hub = None
    if own is not None:
        at_ = {v: k for k, v in enumerate(outer)}
        cs = sorted(at_[v] for v in args.get("_corners", ()) if v in at_)
        if len(cs) != 4:
            return "the area round the hole is not four-sided"
    else:
        cs = _panel_corners(O)
    if cs is None:
        # (a panel with no four corners running round one hole - a flange, a boss: a ring of radial lines)
        hub = _panel_hub(O, inner, uv)
    # (each hole counter-clockwise; one whose rim is all free edges is laid again, any other inner loop keeps its nodes)
    holes = []
    for lp in inner:
        if hub is not None and lp is hub:
            continue
        P = np.asarray([uv[v] for v in lp])
        if _flat_area(P) < 0:
            lp, P = lp[::-1], P[::-1]
        free = all(len(ee_all[(min(a, b), max(a, b))]) == 1 for a, b in zip(lp, lp[1:] + lp[:1], strict=True))
        holes.append((lp, P, free))
    cut_pts: list = []
    if hub is not None:
        pieces = [(None, holes)]
    elif cs is not None:
        n_o = len(outer)
        pieces = [([[outer[(cs[k] + t) % n_o] for t in range((cs[(k + 1) % 4] - cs[k]) % n_o + 1)] for k in range(4)],
                   holes)]
    else:
        # (not four-sided: cut into four-sided pieces as a person would, each laid as its own grid - the hole's with
        # its washer -, the cuts' nodes shared so the counts match across each cut, the panel's edge nodes kept)
        h_e = float(np.mean(np.linalg.norm(O - np.roll(O, 1, axis=0), axis=1)))
        got = _panel_pieces(outer, uv, holes, h_e)
        if isinstance(got, str):
            return "the panel is not four-sided (nor a ring round one hole), and " + got
        pieces, cut_pts = got
        uv = dict(uv)
        for k, p_ in enumerate(cut_pts):
            uv[CUT0 + k] = np.asarray(p_, dtype=float)
    pts: list = [np.asarray(p_, dtype=float) for p_ in cut_pts]
    quads_all, trias_all, boxes_all, rims_all, strips_all = [], [], [], [], 0
    split_note = ""
    for sides_pc, holes in pieces:
        wrap = hub is not None
        if own is not None and hub is None and len(holes) == 1 and args.get("split", True):
            # (the hole's own area with facing sides a little different in count: the difference taken at the
            # washer - no count-change row)
            got_s = _split_grid(sides_pc, holes[0], uv, args, pts)
            if got_s is not None:
                quads_all += got_s[0]
                boxes_all.append(got_s[1])
                rims_all.append(got_s[2])
                Nu, Nv = (max(len(sides_pc[k]), len(sides_pc[k + 2])) - 1 for k in (0, 1))
                hub_keep = None
                split_note = ("; its facing sides differ in count: the lines the longer sides have more of end on "
                              "the washer, no count-change row laid")
                continue
        tr_tb = tr_lr = False
        hub_keep = None
        polar_strip = None
        if hub is None:
            sides = sides_pc
            allH = (np.vstack([P for _lp, P, _f in holes]) if holes
                    else np.mean([uv[v] for s_ in sides for v in s_], axis=0)[None])
            room = [float(np.min(np.linalg.norm(allH[:, None, :] - np.asarray([uv[v] for v in s])[None], axis=2)))
                    for s in sides]
            m = [len(s) - 1 for s in sides]
            f02 = 0 if room[0] > room[2] else 2
            f13 = 1 if room[1] > room[3] else 3
            want = set()
            if m[0] != m[2]:
                want.add(f02)
            if m[1] != m[3]:
                want.add(f13)
            # (turned so the sides taking a count change, the ones furthest from the holes, are the top and the right)
            r = next(r_ for r_ in range(4) if want <= {(1 + r_) % 4, (2 + r_) % 4})
            S = [sides[(j + r) % 4] for j in range(4)]
            a, c, b, d = (len(s) - 1 for s in S)
            tr_tb, tr_lr = a != b, c != d
            B, Rr, T, L = S[0], S[1], S[2][::-1], S[3][::-1]
            Nu, Nv = a - int(tr_lr), d - int(tr_tb)
            if Nu < 1 or Nv < 1:
                return "the panel is too narrow for a grid"
            UB, UR, UT, UL = (np.asarray([uv[v] for v in s]) for s in (B, Rr, T, L))
            sb, sr, st, sl = _arc(UB), _arc(UR), _arc(UT), _arc(UL)
            # (the grid's lines dead straight, each from a kept edge node to the one facing it - taking the edge's own
            # spacing; a line ending on the side across a count change ends where its node's share of the side falls)
            cols = [(UB[i], UT[i] if not tr_tb else _along(UT, st, sb[i])) for i in range(Nu + 1)]
            rows = [(UL[j], UR[j] if not tr_lr else _along(UR, sr, sl[j])) for j in range(Nv + 1)]

            def phi(i, j, cols=cols, rows=rows, sl=sl):
                (p0, p1), (q0, q1) = cols[i], rows[j]
                try:
                    s_, _t = np.linalg.solve(np.array([p1 - p0, q0 - q1]).T, q0 - p0)
                except np.linalg.LinAlgError:
                    s_ = sl[j]
                return p0 + s_ * (p1 - p0)

            def frozen_at(i, j, B=B, L=L, T=T, Rr=Rr, tr_tb=tr_tb, tr_lr=tr_lr, Nu=Nu, Nv=Nv):
                if j == 0:
                    return B[i]
                if i == 0:
                    return L[j]
                if not tr_tb and j == Nv:
                    return T[i]
                if not tr_lr and i == Nu:
                    return Rr[j]
                return None
            G = np.zeros((Nu + 1, Nv + 1, 2))
            for i in range(Nu + 1):
                for j in range(Nv + 1):
                    fz = frozen_at(i, j)
                    G[i, j] = uv[fz] if fz is not None else phi(i, j)
            if cs is None:
                # (a piece of a panel cut up: its rows follow its sides' bends - transfinite - between its kept nodes)
                # (over the whole piece - a side taking a count change met at the other side's shares -, the grid
                # its all but last row / column: the change row then follows that side's bends - a bore's arc -
                # never a chord cutting across it)
                Tf = UT if not tr_tb else np.asarray([_along(UT, st, s_) for s_ in sb])
                Rf = UR if not tr_lr else np.asarray([_along(UR, sr, s_) for s_ in sl])
                Gt = _tfi_grid(UB, Tf, UL, Rf)
                for i in range(Nu + 1):
                    for j in range(Nv + 1):
                        if frozen_at(i, j) is None:
                            G[i, j] = Gt[i, j]
        else:
            got = _polar_grid(O, outer, hub, uv, holes, ee_all)
            if isinstance(got, str):
                return got
            G, Nu, Nv, ring_o, hub_keep, polar_strip = got

            def frozen_at(i, j, ring_o=ring_o, hub_keep=hub_keep, Nu=Nu, Nv=Nv):
                if j == Nv and ring_o is not None:
                    return ring_o[i % Nu]
                if j == 0 and hub_keep is not None:
                    return hub_keep[i % Nu]
                return None
        def fixed_at(i, j, frozen_at=frozen_at, Nu=Nu, Nv=Nv, wrap=wrap):
            # (a node the washers' collars may not move: the panel's edge nodes, the grid's first and last lines)
            return frozen_at(i, j) is not None or j in (0, Nv) or (not wrap and i in (0, Nu))
        w_one = args.get("ring_width_mm")
        square = float(args.get("_square", WASHER_SQUARE))
        # (each free hole's washer: one concentric ring whose outer nodes are a box of the grid's nodes; a kept loop's
        # box: its extent in grid cells, the box k_u x k_v cells round it with room on every side)
        choices = []
        for lp, P, free in holes:
            F = _grid_locate(G, P)
            if F is None:
                return "a hole lies outside the panel's grid"
            lo, hi = F.min(axis=0), F.max(axis=0)
            ext = hi - lo
            def fits(ax, k, deep=False, lo=lo, hi=hi, free=free, Nu=Nu, Nv=Nv):
                # (the box of k cells on this axis best centred on the hole: its first line, or None when the hole's
                # nearest side leaves too little room - PANEL_BOX_ROOM, or PANEL_BOX_TIGHT for a box centred on it;
                # deep: PANEL_BOX_DEEP, a washer about a cell deep)
                n_ax = (Nu, Nv)[ax]
                best_ = None
                for k0 in range(int(math.floor(lo[ax])) - k, int(math.ceil(hi[ax])) + 1):
                    if k0 < 0 or k0 + k > n_ax:
                        continue
                    gap = min(lo[ax] - k0, k0 + k - hi[ax])
                    off = abs((lo[ax] + hi[ax]) / 2 - (k0 + k / 2))
                    need = PANEL_BOX_DEEP if deep else (PANEL_BOX_TIGHT if off <= 0.25 else PANEL_BOX_ROOM)
                    if gap <= 0 or (free and gap < need) or (deep and gap > PANEL_BOX_DEEP_MAX):
                        continue
                    if best_ is None or off < best_[0]:
                        best_ = (off, k0)
                return None if best_ is None else best_[1]

            if free:
                layers = _layers_asked(args, lp)
                w_user = w_one * layers if w_one else None
                opts = _washer_options(G, P, Nu, Nv, fixed_at, wrap, w_user, args.get("rim_count"), layers, square)
                if args.get("_count_first", True):
                    # (of the boxes whose flat cells all pass, the count nearest the rule's first)
                    opts.sort(key=lambda o: (o[0][0] > 0, o[0][1], o[0][0], o[0][2]))
                _trace("panel washer", [(o[0], o[1], o[2]) for o in opts[:3]])
                if not opts:
                    return "no washer box fits round a hole in the panel's grid"
            else:
                half = len(lp) // 2
                if len(lp) % 2:
                    return "a loop inside the panel kept as it is has an odd count"
                ku = int(round(half * float(ext[0]) / max(float(ext.sum()), 1e-9)))
                kg = [min(max(1, ku), half - 1), 0]
                kg[1] = half - kg[0]
                place = [fits(0, kg[0]), fits(1, kg[1])]
                if None in place:
                    return "a hole's box does not fit in the panel's grid"
                opts = [((0, 0.0), kg, place, None, None, 0.0, [])]
            choices.append((lp, P, free, opts))
        # (each hole its best box; two boxes that overlap or touch - no cell of collar between them - fall back to
        # their next ones)
        sel = [0] * len(choices)
        while True:
            boxes = [(lp, P, free, o[sel[h]][2][0], o[sel[h]][2][1], o[sel[h]][1][0], o[sel[h]][1][1], o[sel[h]][3],
                      o[sel[h]][4], o[sel[h]][5], o[sel[h]][6]) for h, (lp, P, free, o) in enumerate(choices)]
            clash = next(((x, y) for x in range(len(boxes)) for y in range(x)
                          if boxes[x][3] < boxes[y][3] + boxes[y][5] + 1 and boxes[y][3] < boxes[x][3] + boxes[x][5] + 1
                          and boxes[x][4] < boxes[y][4] + boxes[y][6] + 1
                          and boxes[y][4] < boxes[x][4] + boxes[x][6] + 1), None)
            if clash is None:
                # (the washers laid together: two whose collars meet and fold or pass worse than each alone try their
                # next boxes)
                ins_ = {(i, j) for b in boxes for i in range(b[3] + 1, b[3] + b[5]) for j in range(b[4] + 1, b[4] + b[6])}
                clash = _washers_lay(G, boxes, ins_, Nu, Nv, fixed_at, wrap,
                                     -1)[2]
                if clash is None:
                    break
                _trace("washers clash", clash, sel)
            moved = [h for h in clash if sel[h] + 1 < len(choices[h][3])]
            if not moved:
                return "two holes of the panel are too close for a washer each"
            # (one hole at a time - the one nearer its own first choice - so each stays as near its best as it can)
            sel[min(moved, key=lambda h: (sel[h], h))] += 1
        # (the nodes: the panel's edge nodes kept; the grid's own new points; no node inside a box)
        inside = set()
        for _lp, _P, _f, i0, j0, ku, kv, *_r in boxes:
            inside |= {(i, j) for i in range(i0 + 1, i0 + ku) for j in range(j0 + 1, j0 + kv)}
        K: dict = {}
        for i in range(Nu + 1):
            for j in range(Nv + 1):
                if (i, j) in inside:
                    continue
                if wrap and i == Nu:                   # (a ring panel's last column is its first)
                    K[i, j] = K[0, j]
                    continue
                fz = frozen_at(i, j)
                if fz is not None:
                    K[i, j] = int(fz)
                else:
                    pts.append(G[i, j].copy())
                    K[i, j] = ("ring", len(pts) - 1)
        in_box = set()
        for _lp, _P, _f, i0, j0, ku, kv, *_r in boxes:
            in_box |= {(i, j) for i in range(i0, i0 + ku) for j in range(j0, j0 + kv)}
        quads = [[K[i, j], K[i + 1, j], K[i + 1, j + 1], K[i, j + 1]] for i in range(Nu) for j in range(Nv)
                 if (i, j) not in in_box]
        # (each washer's outer nodes - its box's nodes - on its circle, the collar round it bent to meet them)
        targets, moved, _bad = _washers_lay(G, boxes, inside, Nu, Nv, fixed_at, wrap)
        even = args.get("_even_max")
        if even is not None and targets:
            # (the hole's own area: the washer concentric - as wide all the way round - or not laid)
            for _lp, P_, _f, i0, j0, ku, kv, *_r in boxes:
                D_ = _rim_dense(np.asarray(P_, dtype=float))[0]
                ws = [float(np.linalg.norm(D_ - np.asarray(targets[x], dtype=float), axis=1).min())
                      for x in _box_loop(i0, j0, ku, kv) if x in targets]
                if ws and max(ws) - min(ws) > even * (sum(ws) / len(ws)):
                    return (f"the washer would not be concentric here ({min(ws):.2f} to {max(ws):.2f} mm wide round "
                            "the hole)")
        if targets:
            for x, p in list(targets.items()) + list(moved.items()):
                if not isinstance(K[x], tuple):
                    return "a washer's collar would move a node of the panel's edge"
                pts[K[x][1]] = np.asarray(p, dtype=float)
        rims_note = []
        for lp, P, free, i0, j0, ku, kv, Rp, _Wo, w_, Ms in boxes:
            loop_ij = _box_loop(i0, j0, ku, kv)
            bk = [K[x] for x in loop_ij]
            nb = len(bk)
            if free:
                if Rp is None or len(Rp) != nb:
                    return "a hole's rim could not be laid again to its box"
                rk = []
                for p in Rp:
                    pts.append(np.asarray(p, dtype=float))
                    rk.append(("ring", len(pts) - 1))
            else:
                BP = np.asarray([G[x] for x in loop_ij])
                o = min(range(nb), key=lambda o_: float(np.sum(np.linalg.norm(np.roll(P, -o_, axis=0) - BP, axis=1))))
                rk = [lp[(t + o) % nb] for t in range(nb)]
            # (the washer's even layers, rim out to its box's nodes)
            rows_k = [rk]
            for M in (Ms if free else []):
                rows_k.append([])
                for p in M:
                    pts.append(np.asarray(p, dtype=float))
                    rows_k[-1].append(("ring", len(pts) - 1))
            rows_k.append(bk)
            for a_, b_ in zip(rows_k[:-1], rows_k[1:], strict=True):
                quads += [[b_[t], b_[(t + 1) % nb], a_[(t + 1) % nb], a_[t]] for t in range(nb)]
            rims_note.append((len(lp), nb, ku, kv, free, w_, len(Ms or []) + 1))
        # (no smoothing: outside the boxes the grid stays a pure straight grid between the panel's edge nodes)

        def at(key):
            return pts[key[1]] if isinstance(key, tuple) else uv[key]
        if _quad_worst(np.asarray([[at(x) for x in q] for q in quads], dtype=float)) >= 180.0:
            _trace("panel fold", Nu, Nv, [np.round(np.mean([at(x) for x in q], axis=0), 1).tolist() for q in quads
                                          if _quad_worst(np.asarray([[at(x) for x in q]], dtype=float)) >= 180.0][:6])
            return "the panel's grid folds round a hole"
        trias: list = []
        strips = 0
        if polar_strip is not None:
            # (a ring panel's count change: the ring of cells between the grid and the far loop, cut open at the seam,
            # laid as one all-quad row - or, where one row leaves cells past Nastran's limits, spread over the grid's
            # nearest rows too, up to POLAR_CHANGE_ROWS, never through a washer's box)
            far, far_l = polar_strip
            box_rows = {j for b in boxes for j in range(b[4], b[4] + b[6] + 1)}
            n0_ = len(pts)
            best_s = None
            for k in range(1, POLAR_CHANGE_ROWS + 1):
                if k > Nv:
                    break
                jr = Nv - (k - 1) if far == "out" else k - 1
                gone = range(jr, Nv) if far == "out" else range(0, jr)
                if any(j in box_rows for j in list(gone) + [jr]) and k > 1:
                    break
                ring_k = [K[i, jr] for i in range(Nu + 1)]
                if far == "out":
                    seam = [K[0, j] for j in range(jr, Nv + 1)] + [far_l[0]]
                    sides_ = [ring_k, seam, list(reversed(far_l + [far_l[0]])), seam[::-1]]
                else:
                    seam = [far_l[0]] + [K[0, j] for j in range(0, jr + 1)]
                    sides_ = [far_l + [far_l[0]], seam, ring_k[::-1], seam[::-1]]
                del pts[n0_:]
                if k == 1:
                    got = _strip_lay(sides_, at, pts)
                else:
                    got = _lay_best(sides_, at, pts, split=False)
                    got = None if isinstance(got, str) else got
                if got is None:
                    continue
                n_p = _flat_past(at, got[0], got[1])
                if best_s is None or n_p < best_s[0]:
                    best_s = (n_p, got, list(pts[n0_:]), set(gone))
                if n_p == 0:
                    break
            del pts[n0_:]
            if best_s is None:
                return "the ring panel's count change does not fit in one row"
            _n, got, new_pts, gone = best_s
            pts.extend(new_pts)
            if gone:
                drop_ = {(K[i, j], K[i + 1, j], K[i + 1, j + 1], K[i, j + 1]) for i in range(Nu) for j in gone}
                quads = [q for q in quads if tuple(q) not in drop_]
            quads += got[0]
            trias += got[1]
            strips += 1
        for kind in ("lr", "tb"):
            if not (tr_lr if kind == "lr" else tr_tb):
                continue
            got = _change_rows(kind, K, Nu, Nv, B, Rr, T, L, a, c, d, tr_lr, tr_tb, boxes, quads, at, pts)
            if got is None:
                return "the count change between two sides of the panel does not fit in the rows along it"
            clear = args.get("_change_clear")
            if clear is not None and boxes:
                # (the hole's own area: the count-change rows kept clear of the washer - never knots beside it)
                room_ = ((Nu if kind == "lr" else Nv) - (got[2] - 1)
                         - max((b_[3] + b_[5]) if kind == "lr" else (b_[4] + b_[6]) for b_ in boxes))
                if room_ < clear:
                    return (f"the count-change row would lie {max(room_, 0)} cell(s) from the washer "
                            f"(at least {clear} are kept clear)")
            quads = got[0]
            trias += got[1]
            strips += got[2]
        quads_all += quads
        trias_all += trias
        boxes_all += boxes
        rims_all += rims_note
        strips_all += strips
    quads, trias, boxes, rims_note, strips = quads_all, trias_all, boxes_all, rims_all, strips_all
    # (built on the surface, mended, held to Nastran's limits and the gap rule like any zone)
    Pf = _lift(mesh, uv, tris, np.asarray(pts, dtype=float))
    if cad is not None:
        Pf = cad.project(Pf)
    n0 = len(X)

    def idx(key):
        return n0 + key[1] if isinstance(key, tuple) else (int(key) if int(key) < CUT0 else n0 + int(key) - CUT0)
    Qi = [[idx(x) for x in q] for q in quads]
    Ti = [[idx(x) for x in t] for t in trias]
    sub = np.zeros(mesh.n_elements, dtype=bool)
    sub[sorted(reg)] = True
    was = _limits_of(mesh, sub)
    fin, why = _finish(mesh, cad, frozenset(reg), Pf, Qi, Ti, n_fixed=len(Pf))
    if fin is None:
        return why
    out, new_ids, remap, P2 = fin
    out = _mend(out, cad, new_ids)
    nw = np.zeros(out.n_elements, dtype=bool)
    nw[new_ids] = True
    past = _limits_of(out, nw)
    if past > was:
        out = _zone_nudge(out, cad, new_ids)
        past = _limits_of(out, nw)
    if past > was:
        return f"the panel's grid leaves {past} cells past Nastran's limits (the panel had {was})"
    if cad is not None and not _gap_ok(mesh, cad, out, new_ids):
        return "the panel's grid would stand further off the mid-surface than the gap rule allows"
    keep = set(outer) | set(hub_keep or []) | {v for lp, _P, free, *_r in boxes if not free for v in lp}
    hs = "; ".join(f"{'the hole' if set(lp) == rim_set else 'a hole'}: "
                   + (f"a washer of {nb} cells, {w_:.2f} mm wide in {nl} even layer(s), its outer nodes on a "
                      f"circle (rim laid again, was "
                      f"{n_} nodes; the grid's lines meet it from a {ku} x {kv} box's nodes)" if fr
                      else f"in a {ku} x {kv} box, its rim kept ({n_} nodes)")
                   for (lp, *_x), (n_, nb, ku, kv, fr, w_, nl) in zip(boxes, rims_note, strict=True))
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, keep, remap),
                      on_cad_gap_mm=_gap(cad, P2),
                      note=("the hole's own four-sided area of the panel, bounded by the panel's mesh lines "
                            if own is not None else "the whole panel ") + f"({len(reg)} elements, "
                           + (("four-sided" if len(pieces) == 1 else f"not four-sided: cut into {len(pieces)} four-sided pieces, "
                                 "each laid as its own grid, the counts matched across each cut")
                                if not wrap else "a ring round its middle hole") + f", its {len(outer)} "
                           "edge nodes kept) laid again as "
                           + (f"one {Nu} x {Nv} grid" if len(pieces) == 1 else "grids") + ", its lines running straight on to "
                           "the panel's edges" + (f" (the middle hole's rim laid again with {Nu} divisions, was "
                                                  f"{len(hub)}, each facing an edge node)"
                                                  if wrap and hub_keep is None else "") + "; "
                           f"{len(boxes)} hole(s) each with one ring (the washer) round the rim, the rows bent "
                           f"gently to meet it within {COLLAR_CELLS} cells: {hs}"
                           + (f"; the edges' count change(s) taken in {strips} all-quad row(s) along the panel's "
                              "far edge(s)" if strips else "")
                           + f"; {len(trias)} triangle(s)" + split_note)


#: the sub-panel grid: where the whole panel cannot be laid as one grid, the hole's own four-sided area of it - a loop
#: of the panel's mesh lines round the hole, its nodes kept - is laid the same way; the loops tried best first, at
#: most this many ...
SUB_PANEL_TRIES = 12
#: ... a loop wants this many of the panel's cells between the hole and each of its sides (the washer, and the rows
#: bent to meet it) ...
SUB_PANEL_ROOM = 3.0
#: ... and is ranked on the knots it leaves on its nodes, its facing sides' difference in count (taken at the washer
#: up to SPLIT_MAX each way; a loop differing by more would need a count-change row of knots next to the washer, and
#: is not laid), the room it lacks and its size: these weights
SUB_PANEL_COST = (1.0, 0.3, 1.5, 0.01)
#: ... a loop whose sides differ by more than the washer can take is laid with a count-change row along its far
#: side - kept COLLAR_CELLS cells clear of the washer, all quads - and costs this much more
SUB_PANEL_FAR = 3.0
#: ... the loops looked for within this many elements of the hole (a wider search than the old zone's ZONE_REACH: a
#: count-change row needs the room)
SUB_PANEL_REACH = 9
#: ... the washer of a hole's own area concentric: its width round the hole within this share of its mean width (a
#: washer squared to the grid's lines - WASHER_SQUARE - is within about a quarter), else that loop is not laid
SUB_PANEL_EVEN = 0.4


def _sub_panel(mesh, cad, rim: list[int], args, tries, past0: int) -> ToolResult | str:
    """The hole's own four-sided area of its panel - a loop of the panel's mesh lines round the hole, within
    ZONE_REACH elements of it - laid as the whole panel would be (_panel_grid): one grid between the loop's kept
    nodes, the hole with its one washer; the rest of the panel stays. The loops ranked (SUB_PANEL_COST): no knot left
    on the loop, facing sides alike in count (no count-change row), room for the washer and its collar, small; the
    first that lays within Nastran's limits is kept. A loop over a face line only where the line is smooth. Why not,
    when none lays."""
    from scipy.spatial import cKDTree
    got = _o_zone(mesh, cad, rim, 1, args, cands_only=True, reach=SUB_PANEL_REACH)
    if isinstance(got, str):
        return got
    cands, U, h_out = got
    if not cands:
        return "no four-sided loop of the panel's mesh lines runs round the hole"
    X = mesh.xyz
    conn = _conn(mesh)
    ne_all = _node_elems(conn)
    ee_all = _edge_elems(conn)
    free_nodes = {v for (_a, _b), es in ee_all.items() if len(es) == 1 for v in (_a, _b)}
    tree = cKDTree(U)
    w_k, w_m, w_r, w_s = SUB_PANEL_COST
    ranked = []
    for S, lp, O, ci in cands:
        M = len(lp)
        Sset = set(S)
        cset = {lp[i] for i in ci}
        counts = [(ci[(k + 1) % 4] - ci[k]) % M for k in range(4)]
        mism = abs(counts[0] - counts[2]) + abs(counts[1] - counts[3])
        # (a difference the washer cannot take needs a count-change row: its knots weigh, and it must lie clear)
        far = max(abs(counts[0] - counts[2]), abs(counts[1] - counts[3])) > SPLIT_MAX
        # (laid as a grid each loop node gets two elements inside, a corner one: a node left without four is a knot)
        knots = sum(1 for v in lp if v not in free_nodes
                    and sum(1 for e in ne_all[v] if e not in Sset) + (1 if v in cset else 2) != 4)
        d = tree.query(O)[0] / max(h_out, 1e-9)
        short = sum(max(0.0, SUB_PANEL_ROOM - float(min(d[(ci[k] + t) % M] for t in range(counts[k] + 1))))
                    for k in range(4))
        ranked.append((w_k * knots + w_m * mism + SUB_PANEL_FAR * far + w_r * short + w_s * len(S), S, lp, ci,
                       (counts, knots, round(short, 1))))
    ranked.sort(key=lambda t: t[0])
    layers = _layers_asked(args)
    why = ""
    # (only a clean area is laid: all quads, concentric, any count-change row clear of the washer, no more knots than
    # stood there; else the hole's ring stays and the mesh beside it is boxed off and laid in rows - _rows_beside)
    for cost, S, lp, ci, info in ranked[:SUB_PANEL_TRIES]:
        _trace("sub panel", round(cost, 2), len(S), *info)
        if cad is not None and hasattr(cad, "faces_at"):
            Fs = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in S]))).ravel().tolist()
            if len(set(Fs)) > 1:
                bend = _faces_smooth(mesh, conn, frozenset(S), dict(zip(S, Fs, strict=True)), ee_all)
                if bend:
                    why = why or f"a face line crosses the area ({bend})"
                    continue
        for lay, cf, sq in tries:
            if sq == 2.0 and WASHER_SQUARE == 2.0:
                continue
            got = _panel_grid(mesh, cad, rim, dict(args, _layers_cap=lay, _count_first=cf, _square=sq,
                                                   _reg=frozenset(S), _corners=[lp[i] for i in ci],
                                                   _change_clear=COLLAR_CELLS, _even_max=SUB_PANEL_EVEN))
            _trace("sub panel try", lay, cf, sq, got if isinstance(got, str) else _limits(got.mesh)["past"])
            if isinstance(got, str):
                why = why or got
            elif not got.frozen_ok:
                why = why or "the area's grid moved a node of its loop"
            elif any(e >= len(got.mesh.quads) for e in got.touched):
                # (a triangle in the hole's own area is no cleaner than what stands: all quads or not laid)
                why = why or "the hole's own area would need a triangle (an odd count on its loop)"
            elif _zone_knots(got.mesh, got.touched) > max(4, _zone_knots(mesh, S)):
                # (a washer's own four corner nodes always; past them, never more knots than stood there)
                why = why or "the area's grid would leave more knots round the hole than stand there"
            elif _limits(got.mesh)["past"] <= past0 or args.get("allow_more_past", False):
                if sq == 2.0 and "no count-change row" not in got.note:
                    got.note += " (the washer's outer edge round: a rounded square did not fit here)"
                if lay < layers:
                    got.note += " (one washer layer, not the two asked: two did not fit here)"
                return got
            else:
                why = why or "the area's grid left more elements past Nastran's limits"
    return why or "no loop of the panel's mesh lines round the hole could be laid as a grid"


#: the mesh beside a hole's ring boxed off and laid in rows (_rows_beside): knots and triangles looked for within this
#: many cells of the ring
PATCH_REACH = 6
#: ... a box of at most this many elements
PATCH_MAX = 140
#: ... grown from the knots by at most this many layers on a side, this many boxes looked at for one cluster
PATCH_DEPTH = 4
PATCH_STATES = 150
#: ... a box whose facing sides are this far apart in count, both ways together, is laid too (rows with the count
#: change), kept only when it leaves fewer knots and triangles; this many boxes laid and looked at each round
PATCH_MISMATCH = 3
PATCH_TRIES = 30
#: ... at most this many boxes laid round one hole
PATCH_ROUNDS = 10


def _patch_fill(conn, ne, free: set[int], S0, allowed: set[int]):
    """A set of elements filled out to a box: every notch in its edge filled (a node of the edge with fewer elements
    outside than a straight edge leaves), every node of its edge with too many elements outside taken in. Returns
    (elements, its one edge loop, the positions of the loop's corners - the nodes that would keep four elements with
    one of the box's own) or why not (two loops, a notch that cannot be filled, too big)."""
    S = set(S0)
    for _ in range(80):
        lps = _loops(conn, frozenset(S))
        if len(lps) != 1 or len(set(lps[0])) != len(lps[0]):
            return f"{len(lps)} loops"
        add: set[int] = set()
        for v in lps[0]:
            out = [e for e in ne[v] if e not in S]
            d = len(out) - (0 if v in free else 2)
            if d < 0 or d >= 2:
                ok = [e for e in out if e in allowed]
                if d < 0 and len(ok) < len(out):
                    return "a notch that cannot be filled"
                add |= set(ok)
        if not add:
            lp = lps[0]
            cs = [i for i, v in enumerate(lp)
                  if sum(1 for e in ne[v] if e not in S) - (0 if v in free else 2) == 1]
            odd = [v for v in lp if sum(1 for e in ne[v] if e not in S) - (0 if v in free else 2) not in (0, 1)]
            return (S, lp, cs) if not odd else f"{len(odd)} edge node(s) that would stay knots"
        S |= add
        if len(S) > PATCH_MAX:
            return "too big"
    return "too big"


def _patch_find(conn, ne, ee, free: set[int], seeds, allowed: set[int]):
    """The four-sided boxes of elements round the seeds whose every edge node keeps four elements once the box is
    laid as rows (a side node two of the box's, a corner one): the seeds filled out (_patch_fill), then grown a layer
    at a time along one side or another; a box whose facing sides count the same ends the search at its depth, one
    whose sides are up to PATCH_MISMATCH apart in all is kept too. [(elements, its four corner nodes in loop order,
    how far apart its facing sides are in count)]."""
    start = frozenset(seeds)
    todo, seen, best, n = [(start, 0)], {start}, None, 0
    out = []
    while todo and n < PATCH_STATES:
        S0, depth = todo.pop(0)
        n += 1
        if best is not None and depth > best:
            break
        got = _patch_fill(conn, ne, free, S0, allowed)
        if isinstance(got, str):
            _trace("patch", depth, len(S0), got)
            continue
        S, lp, cs = got
        L = len(lp)
        _trace("patch", depth, len(S0), len(S), [(cs[(k + 1) % len(cs)] - cs[k]) % L for k in range(len(cs))])
        if len(cs) == 4:
            m = [(cs[(k + 1) % 4] - cs[k]) % L for k in range(4)]
            mis = abs(m[0] - m[2]) + abs(m[1] - m[3])
            if mis <= PATCH_MISMATCH:
                out.append((frozenset(S), [lp[i] for i in cs], mis))
            if mis == 0:
                best = depth
                continue
        if depth >= PATCH_DEPTH:
            continue
        cuts = cs if cs else [0]
        for k in range(len(cuts)):
            a, b = cuts[k], cuts[(k + 1) % len(cuts)]
            seg = [lp[(a + j) % L] for j in range(((b - a) % L or L) + 1)]
            add = {e for u, w in zip(seg, seg[1:], strict=False) for e in ee[(min(u, w), max(u, w))]
                   if e not in S and e in allowed}
            S2 = frozenset(S | add)
            if add and len(S2) <= PATCH_MAX and S2 not in seen:
                seen.add(S2)
                todo.append((S2, depth + 1))
    return out


def _rows_beside(mesh, cad, rim: list[int], args) -> ToolResult | str:
    """The hole's ring kept as it stands; the knots and triangles of the mesh beside it - within PATCH_REACH cells -
    boxed off, cluster by cluster, each in the smallest four-sided box of the mesh's own lines whose facing sides
    count the same (_patch_find; never an element of the ring, never across a face line), and each box laid again as
    plain rows between its kept edge nodes (remesh_rows): no knot or triangle left in it. Nearest the hole first; a
    box is kept only when it leaves fewer knots and triangles and no more elements past Nastran's limits. Why not,
    when the hole has no full ring or no box could be laid."""
    X0 = mesh.xyz[rim[0]].copy()
    cur, done, why = mesh, [], ""
    f0 = f1 = None
    past = _limits(mesh)["past"]
    n_ring = 0
    for rnd in range(PATCH_ROUNDS):
        conn = _conn(cur)
        ne = _node_elems(conn)
        ee = _edge_elems(conn)
        X = cur.xyz
        rim_c = rim if rnd == 0 else _hole_loop(cur, [int(np.argmin(np.linalg.norm(X - X0, axis=1)))])
        if rim_c is None:
            break
        ring, outer, k = _ring_walk(conn, ne, rim_c)
        if k < 1:
            if rnd == 0:
                return "the hole has no full ring of quads round it to keep"
            break
        n_ring = len(rim_c)
        free = {v for (a, b), xs in ee.items() if len(xs) == 1 for v in (a, b)}
        c = X[rim_c].mean(axis=0)
        hs =[float(np.linalg.norm(X[a] - X[b])) for v in outer for e in ne[v] if e not in ring
              for a, b in zip(conn[e], conn[e][1:] + conn[e][:1], strict=True)]
        h = float(np.median(hs)) if hs else float(np.linalg.norm(X[outer[0]] - X[outer[1]]))
        R = float(np.linalg.norm(X[outer] - c, axis=1).max()) + PATCH_REACH * h
        C = np.asarray([X[k_].mean(axis=0) for k_ in conn])
        near = [int(e) for e in np.nonzero(np.linalg.norm(C - c, axis=1) <= R)[0] if int(e) not in ring]
        face: dict[int, int] = {}
        if cad is not None and hasattr(cad, "faces_at") and near:
            face = dict(zip(near, (int(f) for f in np.asarray(cad.faces_at(C[near])).ravel()), strict=True))
        q = len(cur.quads)
        knots = {v for e in near for v in conn[e] if v not in free and len(ne[v]) != 4}
        bad = [e for e in near if e >= q or any(v in knots for v in conn[e])]
        flaws = len(knots) + sum(1 for e in near if e >= q)
        if rnd == 0:
            f0 = flaws
        f1 = flaws
        if not bad:
            break
        # (the clusters: bad elements that share a node; nearest the hole first)
        comp: dict[int, int] = {}
        bset = set(bad)
        for e in bad:
            if e in comp:
                continue
            comp[e] = e
            todo = [e]
            while todo:
                x = todo.pop()
                for v in conn[x]:
                    for y in ne[v]:
                        if y in bset and y not in comp:
                            comp[y] = e
                            todo.append(y)
        groups: dict[int, list[int]] = {}
        for e, g in comp.items():
            groups.setdefault(g, []).append(e)
        # (a box from each knot and each triangle on its own first - the knots round a ring often stand all the way
        # round it, and no one box holds them -, then from each cluster)
        near_set = set(near)
        singles = [[e for e in ne[v] if e in near_set] for v in knots] + [[e] for e in near if e >= q]
        order = (sorted((g for g in singles if g), key=lambda g: float(np.linalg.norm(C[g].mean(axis=0) - c)))
                 + sorted(groups.values(), key=lambda g: float(np.linalg.norm(C[g].mean(axis=0) - c))))
        tried: set[frozenset[int]] = set()
        boxes: dict[frozenset[int], tuple] = {}
        for g in order:
            if frozenset(g) in tried:
                continue
            tried.add(frozenset(g))
            fs = [face[e] for e in g if e in face]
            f = max(set(fs), key=fs.count) if fs else None
            allowed = {e for e in near if face.get(e, f) == f}
            seeds = [e for e in g if e in allowed]
            if not seeds:
                continue
            for S, cor, mis in _patch_find(conn, ne, ee, free, seeds, allowed):
                boxes.setdefault(S, (cor, mis))
        if not boxes:
            why = why or "no four-sided box of the mesh's own lines holds a knot or triangle beside the ring"
            break
        # (each box laid - facing sides alike: plain rows; a little apart: rows with the count change - and the one
        # that takes most knots and triangles away kept, if it leaves no more elements past Nastran's limits)
        Rf = R + 3 * h
        was_f = _disc_flaws(cur, c, Rf)
        T1 = [tuple(p) for p in np.round(X, 6).tolist()]
        ring_keys = {tuple(sorted(T1[v] for v in conn[e])) for e in ring}
        ranked = []
        for S, (cor, mis) in sorted(boxes.items(), key=lambda t: (t[1][1], len(t[0])))[:PATCH_TRIES]:
            # (facing sides apart: also with one side of the box split again - the count change handed on outwards)
            for more in ([{}] if not mis else [{}, {"may_resplit_side": "any"}]):
                got = _remesh_rows(cur, cad, dict({"region": sorted(S), "corners": cor}, **more))
                if not got.ok or not got.frozen_ok:
                    why = why or f"a box could not be laid in rows ({got.note[:80]})"
                    continue
                now_f = _disc_flaws(got.mesh, c, Rf)
                _trace("rows beside box", rnd, len(S), mis, bool(more), was_f, now_f)
                if now_f < was_f:
                    ranked.append((was_f - now_f, -len(S), len(ranked), got, S))
                else:
                    why = why or "a box laid in rows would hold as many knots and triangles as stand there now"
        laid = False
        for gain, _n, _i, got, S in sorted(ranked, reverse=True):
            T2 = [tuple(p) for p in np.round(got.mesh.xyz, 6).tolist()]
            if not ring_keys <= {tuple(sorted(T2[v] for v in k_)) for k_ in _conn(got.mesh)}:
                continue
            p1 = _limits(got.mesh)["past"]
            if p1 > past and not args.get("allow_more_past", False):
                why = why or "a box's rows would leave more elements past Nastran's limits"
                continue
            _trace("rows beside", rnd, len(S), gain, got.note[:60])
            cur, past, laid = got.mesh, p1, True
            done.append(len(S))
            break
        if not laid:
            break
    if not done:
        return why or "no knot or triangle stands beside the hole's ring"
    # (what was laid: the elements of the result that did not stand in the mesh passed in)
    T0 = [tuple(p) for p in np.round(mesh.xyz, 6).tolist()]
    T1 = [tuple(p) for p in np.round(cur.xyz, 6).tolist()]
    was = {tuple(sorted(T0[v] for v in k_)) for k_ in _conn(mesh)}
    conn = _conn(cur)
    touched = [e for e, k_ in enumerate(conn) if tuple(sorted(T1[v] for v in k_)) not in was]
    ne = _node_elems(conn)
    rim_c = _hole_loop(cur, [int(np.argmin(np.linalg.norm(cur.xyz - X0, axis=1)))])
    if rim_c is not None:
        # (the count once more, on the mesh as it ends)
        got = _rows_flaws(cur, conn, ne, rim_c)
        f1 = got if got is not None else f1
    return ToolResult(True, cur, touched=touched, frozen_ok=True,
                      note=(f"the hole's ring kept as it stands ({n_ring} cells); {len(done)} box(es) of the mesh "
                            f"beside it ({' + '.join(str(n) for n in done)} elements) cut out along the mesh's own "
                            f"lines and laid again as plain rows, their edge nodes kept; knots and triangles within "
                            f"{PATCH_REACH} cells of the ring {f0} -> {f1}"
                            + (f" (what is left: {why})" if why and f1 else "")))


def _disc_flaws(mesh: ShellMesh, c: np.ndarray, R: float) -> int:
    """Knots (nodes off a free edge without four elements round them) and triangles within R of c."""
    X = mesh.xyz
    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    val = np.bincount(np.concatenate([Q.ravel(), T.ravel()]), minlength=len(X))
    E = np.vstack([np.sort(np.stack([Q[:, i], Q[:, (i + 1) % 4]], axis=1), axis=1) for i in range(4)]
                  + [np.sort(np.stack([T[:, i], T[:, (i + 1) % 3]], axis=1), axis=1) for i in range(3)])
    u, cnt = np.unique(E, axis=0, return_counts=True)
    free = np.zeros(len(X), dtype=bool)
    free[u[cnt == 1].ravel()] = True
    near = np.linalg.norm(X - c, axis=1) <= R
    tri = int((np.linalg.norm(X[T].mean(axis=1) - c, axis=1) <= R).sum()) if len(T) else 0
    return int((near & (val > 0) & ~free & (val != 4)).sum()) + tri


def _rows_flaws(mesh: ShellMesh, conn, ne, rim: list[int]) -> int | None:
    """Knots and triangles within PATCH_REACH cells of a hole's ring (the ring's own elements apart)."""
    ring, outer, k = _ring_walk(conn, ne, rim)
    if k < 1:
        return None
    X = mesh.xyz
    ee = _edge_elems(conn)
    free = {v for (a, b), xs in ee.items() if len(xs) == 1 for v in (a, b)}
    c = X[rim].mean(axis=0)
    hs = [float(np.linalg.norm(X[a] - X[b])) for v in outer for e in ne[v] if e not in ring
          for a, b in zip(conn[e], conn[e][1:] + conn[e][:1], strict=True)]
    h = float(np.median(hs)) if hs else float(np.linalg.norm(X[outer[0]] - X[outer[1]]))
    R = float(np.linalg.norm(X[outer] - c, axis=1).max()) + PATCH_REACH * h
    C = np.asarray([X[k_].mean(axis=0) for k_ in conn])
    near = [int(e) for e in np.nonzero(np.linalg.norm(C - c, axis=1) <= R)[0] if int(e) not in ring]
    q = len(mesh.quads)
    knots = {v for e in near for v in conn[e] if v not in free and len(ne[v]) != 4}
    return len(knots) + sum(1 for e in near if e >= q)


def _area_flaws(mesh: ShellMesh, c: np.ndarray, R: float) -> int:
    """Triangles and knots (nodes off a free edge without four elements round them) among the elements whose middles
    lie within R of c."""
    return sum(_area_tris_knots(mesh, c, R))


def _area_tris_knots(mesh: ShellMesh, c: np.ndarray, R: float) -> tuple[int, int]:
    """(triangles, knots) among the elements whose middles lie within R of c (as _area_flaws)."""
    conn = _conn(mesh)
    X = mesh.xyz
    C = np.asarray([X[k].mean(axis=0) for k in conn])
    inside = np.nonzero(np.linalg.norm(C - c, axis=1) <= R)[0]
    nodes = {v for e in inside for v in conn[e]}
    ne = _node_elems(conn)
    nt = sum(1 for e in inside if len(conn[e]) == 3)
    n = 0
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
    return nt, n


def _full_rings(mesh: ShellMesh, rim: list[int]) -> bool:
    """The hole already has a full ring: every element touching its rim a quad, and every node of the first row out
    (off a free edge) with four elements round it."""
    conn = _conn(mesh)
    ne = _node_elems(conn)
    rs = set(rim)
    es = {e for v in rim for e in ne[v]}
    if not es or any(len(conn[e]) != 4 for e in es):
        return False
    free = {v for (a, b), xs in _edge_elems(conn).items() if len(xs) == 1 for v in (a, b)}
    row = {v for e in es for v in conn[e]} - rs
    return all(len(ne[v]) == 4 for v in row if v not in free)


def _not_worse(mesh: ShellMesh, got: ToolResult, rim: list[int], ringless: bool = False) -> bool:
    """A hole result is never kept when the area round the hole (out past every new element) ends up with more
    triangles and knots than it had: never a result that looks worse than what stood there. A hole with no full
    ring yet: never more triangles, and its knots may grow only by the structured ones a ring brings (its box's four
    corners)."""
    if ringless:
        c = mesh.xyz[rim].mean(axis=0)
        conn = _conn(got.mesh)
        tn = sorted({v for e in got.touched for v in conn[e]})
        if not tn:
            return True
        R = float(np.max(np.linalg.norm(got.mesh.xyz[tn] - c, axis=1))) * 1.05
        nt_new, kn_new = _area_tris_knots(got.mesh, c, R)
        nt_old, kn_old = _area_tris_knots(mesh, c, R)
        return nt_new <= nt_old and kn_new <= kn_old + 4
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
#: the washer (the one ring round a hole) in proportion: its cells this wide (shares of the panel's element size) ...
WASHER_WIDTH = (0.6, 1.2)
#: ... its rim spacing at least this share of the panel's element size (a big hole's rim is finer than its box)
WASHER_RIM_MIN = 0.6
#: ... a washer out of proportion costs this much a unit of log-ratio past those bands (zone and sector scores)
WASHER_PROP_COST = 2.0


def _box_cells(d: float, h: float) -> int:
    """The hole's box, in the panel's own cells: a hole d across in a panel of element size h sits in a k x k box
    (the rim then gets 4k divisions, its spokes running out to the box's 4k nodes): the k whose washer is nearest
    square and nearest the panel's size - about one element wide where the box is nearest the rim, never under a
    sixth of one (the grid smoothed round it opens the washer up to about the rows' width): the rim's spacing near
    the panel's size weighs most, as a hand-made washer's (a hole 1.3 elements across: 8 on the rim, a 2 x 2 box)."""
    if h <= 0 or d <= 0:
        return 1
    best = None
    for k in range(max(1, int(d / h)), int(math.ceil(d / h)) + 4):
        w = (k * h - d) / (2 * h)                   # (the washer's width at a box side's middle, in elements)
        if w < 0.15:
            continue
        rim = math.pi * d / (4 * k * h)             # (its rim spacing, in elements)
        cost = abs(math.log(rim / 0.8)) + 0.3 * abs(math.log(w / 0.7))
        if best is None or cost < best[0]:
            best = (cost, k)
    return best[1] if best else max(1, int(math.ceil(d / h)) + 1)


def _washer_prop(rim_sp: float, width: float, h: float) -> float:
    """How far a washer (rim spacing, width; flat mm) is out of proportion with the panel's elements (size h): the
    log-ratios past WASHER_WIDTH and WASHER_RIM_MIN, and past a 1.5 aspect, times WASHER_PROP_COST."""
    if h <= 0 or rim_sp <= 0 or width <= 0:
        return WASHER_PROP_COST
    lo, hi = WASHER_WIDTH
    out = max(0.0, math.log(lo * h / width), math.log(width / (hi * h)))
    out += max(0.0, math.log(WASHER_RIM_MIN * h / rim_sp), math.log(rim_sp / (hi * h)))
    out += max(0.0, abs(math.log(width / rim_sp)) - math.log(1.5))
    return WASHER_PROP_COST * out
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
#: ... a loop with at most this many times the hole's own rim count sets the rim's count itself (no count change; a
#: hole on a narrow floor between feature lines takes its small loop's count, the rings squeezed, not a template)
ZONE_SAME_RATIO = 2.0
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


def _o_zone(mesh, cad, rim: list[int], rings: int, args, cands_only: bool = False,
            reach: int = ZONE_REACH) -> ToolResult | str | tuple:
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
    got = _hole_area(mesh, cad, rim, 1.5 * (width + reach * h_out), args)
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
    if cands_only:
        # (the loops themselves - each (its elements, its nodes in turn, their flat points, its four corners'
        # positions) -, the rim's flat points and the panel's size there: for _sub_panel)
        return cands, U, h_out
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
    # (the rim's count from the PANEL: the hole in a k x k box of the panel's own cells, 4k on the rim)
    mt = 4 * _box_cells(per / math.pi, h_out)
    m0, cap = max(4, mt - 4), mt + 4
    if args.get("rim_count"):                     # (the user's own count for this rim, e.g. "finer at this hole")
        mt = int(args["rim_count"])
        m0, cap = max(4, mt - 4), mt + 4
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
    return _zone_build(mesh, cad, uv, tris, looks, rings, n, ringless=not _full_rings(mesh, rim))


#: a hole whose rim is crossed by face lines (a bead hole): the zone is this many element layers round the rim, the
#: tries in turn
ZONE_SECTOR_LAYERS = (2, 3, 1)


def _face_lines(conn, reg: frozenset[int], face: dict[int, int]) -> dict[int, set[int]]:
    """The face lines inside an area: node -> its neighbours across edges whose two elements lie on different faces."""
    out: dict[int, set[int]] = {}
    for (a, b), es in _edge_elems(conn, reg).items():
        if len(es) == 2 and face[es[0]] != face[es[1]]:
            out.setdefault(a, set()).add(b)
            out.setdefault(b, set()).add(a)
    return out


#: a zone's edge made smoother this many rounds: notches filled, spikes cut
ZONE_TIDY_ROUNDS = 4


def _zone_tidy(conn, reg: frozenset[int], keep: frozenset[int], face: dict[int, int], ee) -> frozenset[int]:
    """A zone's edge smoothed: an element just outside it sharing two or more edges with it (a notch; on the face
    of a neighbour inside, within the area `ee` covers) joins it; one inside sharing one edge or none with the rest
    (a spike) leaves it, unless in `keep`. A notch or spike makes a squeezed cell where the rows meet the edge."""
    reg = set(reg)
    for _ in range(ZONE_TIDY_ROUNDS):
        changed = False
        shared: dict[int, list[int]] = {}
        for e in reg:
            c = conn[e]
            for k in range(len(c)):
                a, b = c[k], c[(k + 1) % len(c)]
                for x in ee.get((min(a, b), max(a, b)), ()):
                    if x != e:
                        shared.setdefault(x, []).append(e)
        for x, by in shared.items():
            if x not in reg and len(by) >= 2 and any(face.get(x) == face[e] for e in by):
                reg.add(x)
                changed = True
        for e in list(reg):
            if e not in keep and sum(1 for y in shared.get(e, ()) if y in reg) <= 1:
                reg.discard(e)
                changed = True
        if not changed:
            break
    return frozenset(reg)


def _poly_at(P: np.ndarray, s: float) -> np.ndarray:
    """The point at arc length s along a polyline P (clamped to its ends)."""
    d = np.linalg.norm(np.diff(P, axis=0), axis=1)
    cum = np.concatenate([[0.0], np.cumsum(d)])
    s = min(max(s, 0.0), float(cum[-1]))
    k = min(int(np.searchsorted(cum, s, side="right")) - 1, len(d) - 1)
    return P[k] + (P[k + 1] - P[k]) * ((s - cum[k]) / max(float(d[k]), 1e-300))


def _sector_zone(mesh, cad, rim: list[int], rings: int, args) -> ToolResult | str:
    """The hole zone round a rim crossed by face lines (a hole on a bead, where its fillets run through it): the zone -
    a few element layers round the rim, on every face - split into sectors at the face lines, one O-grid sector per
    face. The crossing rim nodes stay; each sector's rim is laid again by its arc length; the rings run on across
    the faces with a node on each face line, and each line runs on out as a row line of the zone (its old nodes kept,
    so the faces' edges stay exact); outside the rings each sector's rows run to the zone's edge (old nodes, kept),
    one row taking a count change. Why not, when it does not fit."""
    if cad is None or not hasattr(cad, "faces_at"):
        return "no faces to read"
    X = mesh.xyz
    conn = _conn(mesh)
    ne = _node_elems(conn)
    rim_set = set(rim)
    on_rim = frozenset(e for v in rim for e in ne[v])
    n = len(rim)
    why = "no face line crosses the hole's rim"
    looks: list[tuple] = []
    free_nodes = None
    for L in ZONE_SECTOR_LAYERS:
        reg = frozenset(grow(mesh, on_rim, L).elements)
        ids = sorted(reg)
        Fa = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in ids]))).ravel()
        face = {e: int(f) for e, f in zip(ids, Fa.tolist(), strict=True)}
        # (the zone: the elements reached from the rim's own without crossing onto another face - one sector per
        # face on the rim; a face line passing by without touching the rim bounds the zone, it is not cut)
        ee = _edge_elems(conn, reg)
        seen, todo = set(), list(on_rim)
        while todo:
            e = todo.pop()
            if e in seen:
                continue
            seen.add(e)
            c_ = conn[e]
            for k_ in range(len(c_)):
                a_, b_ = c_[k_], c_[(k_ + 1) % len(c_)]
                todo += [x for x in ee[(min(a_, b_), max(a_, b_))] if x not in seen and face[x] == face[e]]
        reg = _zone_tidy(conn, frozenset(seen), on_rim, face, ee)
        lps = _loops(conn, reg)
        others = [lp for lp in lps if set(lp) != rim_set]
        if len(others) != 1 or len(others) == len(lps):
            _trace("sector", L, None, "loops", len(lps))
            why = "the area round the hole meets another hole or the panel's edge"
            continue
        fl = _face_lines(conn, reg, face)
        rl = [v for v in rim if fl.get(v, set()) - rim_set]
        if len(rl) < 2:
            why = "fewer than two face lines cross the hole's rim"
            if L == ZONE_SECTOR_LAYERS[0]:
                return why
            continue
        uv, tris = _flatten(mesh, reg)

        def ccw(lp, uv=uv):
            P = np.asarray([uv[v] for v in lp])
            a2 = float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1]))
            return (list(lp), P) if a2 > 0 else (list(lp)[::-1], P[::-1])
        rim_l, U = ccw(rim)
        out_l, O = ccw(others[0])
        M = len(out_l)
        oi = {v: k for k, v in enumerate(out_l)}
        cross = [i for i, v in enumerate(rim_l) if fl.get(v, set()) - rim_set]
        # (each line followed from the rim out to the zone's edge: it must run on alone - no fork, no end inside)
        paths, used, ok = [], set(), True
        for i in cross:
            v = rim_l[i]
            nx = sorted(fl[v] - rim_set)
            if len(nx) != 1:
                _trace("sector", L, None, "rim node lines", len(nx))
                ok = False
                break
            path, prev, cur = [v], v, nx[0]
            while ok:
                path.append(cur)
                if cur in oi:
                    break
                nxt = sorted(fl.get(cur, set()) - {prev})
                if len(nxt) != 1 or len(path) > 4 * L + 8:
                    _trace("sector", L, None, "line stops", len(path), len(nxt))
                    ok = False
                    break
                prev, cur = cur, nxt[0]
            if not ok:
                break
            paths.append(path)
            used |= {frozenset(p) for p in zip(path, path[1:], strict=False)}
        if not ok:
            why = "a face line forks or ends inside the zone round the hole"
            continue
        if {frozenset((a, b)) for a, bs in fl.items() for b in bs} - used:
            why = "a face line runs through the zone without crossing the rim"
            continue
        _trace("sector_paths", L, None, paths)
        ends = [oi[p[-1]] for p in paths]
        nc = len(paths)
        steps = [(ends[(k + 1) % nc] - ends[k]) % M for k in range(nc)]
        if len(set(ends)) != nc or sum(steps) != M:
            why = "the face lines reach the zone's edge out of turn"
            continue
        if free_nodes is None:
            free_nodes = {v for (a, b), es in _edge_elems(conn).items() if len(es) == 1 for v in (a, b)}
        Pp = [np.asarray([uv[v] for v in p]) for p in paths]
        plen = [float(np.sum(np.linalg.norm(np.diff(P, axis=0), axis=1))) for P in Pp]
        segl = np.linalg.norm(np.roll(U, -1, axis=0) - U, axis=1)
        per = float(np.sum(segl))
        arcs = []
        for k in range(nc):
            i0, i1 = cross[k], cross[(k + 1) % nc]
            idx = [(i0 + t) % n for t in range((i1 - i0) % n + 1)]
            arcs.append((idx, float(np.sum(segl[idx[:-1]]))))
        near = [e for e in reg if not set(conn[e]) & rim_set]
        h_out = float(np.median([np.linalg.norm(uv[conn[e][k]] - uv[conn[e][k - 1]]) for e in near
                                 for k in range(len(conn[e]))])) if near else per / n
        dense = np.vstack([O[k] + (O[(k + 1) % M] - O[k]) * f for k in range(M)
                           for f in np.linspace(0, 1, 8, endpoint=False)])
        from scipy.spatial import cKDTree
        room = float(np.quantile(cKDTree(dense).query(U)[0], 0.1))
        S = sorted(reg)
        old = _zone_old_look(conn, ne, S, out_l, uv, free_nodes)
        mt = max(nc, 4 * _box_cells(per / math.pi, h_out))
        m0 = max(nc, mt - 4)
        if args.get("rim_count"):
            mt = m0 = int(args["rim_count"])
        # (the rim's counts tried: shared by arc length for the hole's own count (and between), and each sector's
        # outer edge count - its rows then run straight out with no count change - and half of it, one tidy 2:1 row)
        tries: list = [[max(1, int(round(Mt * la / per))) for _i, la in arcs] for Mt in sorted({m0, mt, (m0 + mt) // 2})]
        if not args.get("rim_count"):
            for f in (1, 2):
                mk = [max(1, (x + f - 1) // f) for x in steps]
                if m0 <= sum(mk) <= mt + 4 and mk not in tries:
                    tries.append(mk)
        for mk in tries:
            got = _sector_layout(U, uv, rim_l, arcs, paths, Pp, plen, out_l, ends, rings, mk, per, room, h_out)
            if got is None:
                continue
            looks.append((got[0], got[4]["flaws"], old, S, out_l, got))
        if not looks:
            why = "every sector of the zone folds a quad when the rings are laid"
            continue
        looks.sort(key=lambda t: t[0])
        got = _zone_build(mesh, cad, uv, tris, looks, rings, n, ringless=not _full_rings(mesh, rim))
        if isinstance(got, ToolResult):
            return got
        why, looks = got, []
    return why


def _sector_layout(U, uv, rim_l, arcs, paths, Pp, plen, out_l, ends, rings: int, m: list[int], per: float,
                   room: float, h_out: float):
    """The sectored zone laid flat for the rim counts m (one a sector): (badness, pts, quads, trias, info) as
    _zone_layout's, or None when a quad folds."""
    nc = len(paths)
    M = len(out_l)
    Mt = sum(m)
    w_rim = per / max(sum(m), 1)
    # (the washer about as wide as the panel's elements, near square)
    w = min(min(max(0.9 * h_out, w_rim), 1.5 * w_rim), ZONE_RING_ROOM * room / (rings + 1),
            0.8 * min(plen) / (rings + 1))
    if w <= 0:
        return None
    pts: list = []

    def new(p):
        pts.append(np.asarray(p, dtype=float))
        return ("ring", len(pts) - 1)
    # (the rings' nodes on each face line: at j ring widths along it)
    on_line = [[paths[k][0]] + [new(_poly_at(Pp[k], j * w)) for j in range(1, rings + 1)] for k in range(nc)]
    quads: list = []
    rows: list = []
    for k in range(nc):
        idx, la = arcs[k]
        A = U[idx]
        mk = m[k]
        # (the sector's rim: its arc cut by length, the crossing nodes kept)
        rimk = [rim_l[idx[0]]] + [new(_poly_at(A, la * t / mk)) for t in range(1, mk)] + [rim_l[idx[-1]]]
        lev = [rimk]
        ts = [la * t / mk for t in range(mk + 1)]
        for j in range(1, rings + 1):
            row = [on_line[k][j]]
            a0 = _poly_at(A, 0.0)
            a1 = _poly_at(A, la)
            for t in range(1, mk):
                s = ts[t]
                p = _poly_at(A, s)
                tg = _poly_at(A, min(la, s + 0.05 * la)) - _poly_at(A, max(0.0, s - 0.05 * la))
                nrm = np.array([tg[1], -tg[0]]) / max(float(np.linalg.norm(tg)), 1e-300)
                f = s / la
                # (offset out from the rim, bent so its ends land on the two face lines' ring nodes)
                e0 = pts[on_line[k][j][1]] - a0
                e1 = pts[on_line[(k + 1) % nc][j][1]] - a1
                row.append(new(p + j * w * nrm + (1 - f) * (e0 - j * w * _out_dir(A, 0.0, la))
                               + f * (e1 - j * w * _out_dir(A, la, la))))
            row.append(on_line[(k + 1) % nc][j])
            lev.append(row)
        for j in range(rings):
            for t in range(mk):
                quads.append([lev[j][t], lev[j + 1][t], lev[j + 1][t + 1], lev[j][t + 1]])
        rows.append(lev[-1])
    n_ring = len(pts)

    def at(key):
        return pts[key[1]] if isinstance(key, tuple) else uv[key]
    trias: list = []
    tidy = True
    far = rings * w + 0.4 * h_out
    for k in range(nc):
        k1 = (k + 1) % nc

        def side(q):
            P = Pp[q]
            d = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(P, axis=0), axis=1))])
            return [on_line[q][rings]] + [paths[q][i] for i in range(1, len(paths[q])) if d[i] > far
                                          or i == len(paths[q]) - 1]
        outer = [out_l[(ends[k] + t) % M] for t in range((ends[k1] - ends[k]) % M + 1)]
        got = _lay_best([rows[k], side(k1), outer[::-1], side(k)[::-1]], at, pts)
        if isinstance(got, str):
            _trace("sector_lay", Mt, None, k, got, list(pts), list(quads), [rows[k], side(k1), outer[::-1], side(k)])
            return None
        quads += got[0]
        trias += got[1]
        gi = got[2]
        if gi["transition_rows"] and (gi["transition_rows"] > 1 or gi["cells"]["31"] or gi["cells"]["21"]):
            tidy = False
    best = None
    for P in (list(pts), _zone_smooth(pts, quads + trias, n_ring, uv)):
        def at2(key, P=P):
            return P[key[1]] if isinstance(key, tuple) else uv[key]
        al = _cells_look(np.asarray([[at2(x) for x in qq] for qq in quads]))
        if not math.isfinite(al):
            _trace("sector_lay", Mt, None, -1, "fold", list(P), list(quads) + list(trias), None)
            continue
        past = _flat_past(at2, quads, trias)
        cnt: dict = {}
        for cc in quads + trias:
            for x in cc:
                cnt[x] = cnt.get(x, 0) + 1
        kn = sum(1 for x, v in cnt.items() if isinstance(x, tuple) and x[1] >= n_ring and v != 4)
        kw = ZONE_TEMPLATE_KNOT if tidy else ZONE_TEMPLATE_KNOT_ROUGH
        bad = al + kw * kn + 1.0 * len(trias) + 1.0 * past + _washer_prop(w_rim, w, h_out)
        if best is None or bad < best[0]:
            best = (bad, P, quads, trias, {"rim": sum(m) + 0, "rings": rings, "rows": 0, "sides": m, "knots": kn,
                                           "ring_width": w, "look": al, "tidy": tidy, "sectors": nc,
                                           "flaws": kw * kn + len(trias) + past})
    return best


def _out_dir(A: np.ndarray, s: float, la: float) -> np.ndarray:
    """The outward normal (rim counter-clockwise: to its right) of the rim arc A at arc length s."""
    tg = _poly_at(A, min(la, s + 0.05 * la)) - _poly_at(A, max(0.0, s - 0.05 * la))
    return np.array([tg[1], -tg[0]]) / max(float(np.linalg.norm(tg)), 1e-300)


#: a ringed hole whose rings meet the mesh outside with triangles or knots: the band out from its last full ring is
#: this many element layers thick, the tries in turn
RING_BAND_LAYERS = (1, 2)
#: rings walked out at most
RING_BAND_RINGS = 6


def _ring_walk(conn, ne, rim: list[int]) -> tuple[set[int], list[int], int]:
    """The full rings round a hole, walked out from its rim: (their elements, the last ring's outer loop, how many).
    A full ring: as many quads as its inner loop has nodes, each on one of its edges, all its loop's nodes inside
    with four elements round them."""
    inner, used, k = list(rim), set(), 0
    while k < RING_BAND_RINGS:
        es = {e for v in inner for e in ne[v]} - used
        iset = set(inner)
        if (len(es) != len(inner) or any(len(conn[e]) != 4 for e in es)
                or any(sum(1 for v in conn[e] if v in iset) != 2 for e in es)):
            break
        lps = [lp for lp in _loops(conn, frozenset(used | es)) if not set(lp) <= set(rim) | iset]
        if len(lps) != 1 or len(lps[0]) != len(inner):
            break
        used |= es
        inner = lps[0]
        k += 1
    return used, inner, k


def _ring_band(mesh, cad, rim: list[int], args) -> ToolResult | str:
    """A hole that has full rings, where they meet the mesh outside with triangles or knots (a count jump done
    with triangles): the rings stay; the band out from the last ring (one or two layers, on the rings' own faces) is
    laid again as rows from the ring's loop to the band's outer loop (both kept), the count change taken in one row
    of all-quad 2:1 cells spread round it. Why not, when it does not fit or is not needed."""
    conn = _conn(mesh)
    ne = _node_elems(conn)
    used, ring, k = _ring_walk(conn, ne, rim)
    if k == 0:
        return "the hole has no full ring"
    X = mesh.xyz
    own = None
    if cad is not None and hasattr(cad, "faces_at"):
        own = {int(f) for f in np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in used]))).ravel()}
    ee_all = _edge_elems(conn)
    free_nodes = {v for (a, b), es in ee_all.items() if len(es) == 1 for v in (a, b)}
    why = "the band round the rings is already all quads with no knot"
    for L in RING_BAND_LAYERS:
        band = frozenset(grow(mesh, frozenset({e for v in ring for e in ne[v]} - used), L - 1).elements) - used
        if own is not None:
            ids = sorted(band)
            Fa = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in ids]))).ravel()
            band = frozenset(e for e, f in zip(ids, Fa.tolist(), strict=True) if int(f) in own)
        nodes = {v for e in band for v in conn[e]}
        nt = sum(1 for e in band if len(conn[e]) == 3)
        kn = sum(1 for v in nodes if v not in free_nodes and v not in ring and len(ne[v]) != 4)
        if L == RING_BAND_LAYERS[0] and nt == 0 and kn == 0:
            return why
        lps = _loops(conn, band)
        rs = set(ring)
        outs = [lp for lp in lps if set(lp) != rs]
        if len(lps) != 2 or len(outs) != 1:
            why = "the band round the rings is not one ring of elements (another hole, an edge, a face line)"
            continue
        uv, tris = _flatten(mesh, band)

        def ccw(lp, uv=uv):
            P = np.asarray([uv[v] for v in lp])
            a2 = float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1]))
            return (list(lp), P) if a2 > 0 else (list(lp)[::-1], P[::-1])
        inn, Pi = ccw(ring)
        out, Po = ccw(outs[0])
        n, M = len(inn), len(out)
        looks = []
        old = _zone_old_look(conn, ne, sorted(band), out + inn, uv, free_nodes)
        for s0 in range(n):
            # (the band cut open along one straight line from an inner node to the outer node facing it - each tried,
            # the rows' look decides)
            j0 = int(np.argmin(np.linalg.norm(Po - Pi[s0], axis=1)))
            pts: list = []
            cut = [inn[s0]]
            for t in range(1, L):
                pts.append(Pi[s0] + (Po[j0] - Pi[s0]) * t / L)
                cut.append(("ring", len(pts) - 1))
            cut.append(out[j0])
            inner = [inn[(s0 + t) % n] for t in range(n + 1)]
            outer = [out[(j0 + t) % M] for t in range(M + 1)]

            def at(key, pts=pts, uv=uv):
                return pts[key[1]] if isinstance(key, tuple) else uv[key]
            got = _lay_best([inner, cut, outer[::-1], cut[::-1]], at, pts, split=False)
            if isinstance(got, str):
                continue
            quads, trias, gi = got
            al = _cells_look(np.asarray([[at(x) for x in q] for q in quads])) if quads else math.inf
            if not math.isfinite(al):
                continue
            cnt: dict = {}
            for cc in quads + trias:
                for x in cc:
                    cnt[x] = cnt.get(x, 0) + 1
            knots = sum(1 for x, v in cnt.items() if isinstance(x, tuple) and v != 4)
            tidy = not (gi["transition_rows"] > 1 or gi["cells"]["31"])
            kw = ZONE_TEMPLATE_KNOT if tidy else ZONE_TEMPLATE_KNOT_ROUGH
            past = _flat_past(at, quads, trias)
            bad = al + kw * knots + len(trias) + past
            looks.append((bad, kw * knots + len(trias) + past, old, sorted(band), out + inn,
                          (bad, list(pts), quads, trias, {"band": L, "rings_kept": k, "inner": n, "outer": M,
                                                          "knots": knots, "look": al, "tidy": tidy, "rim": n,
                                                          "flaws": kw * knots + len(trias) + past})))
        if not looks:
            why = "the band round the rings folds a quad when laid as rows"
            continue
        looks.sort(key=lambda t: t[0])
        got = _zone_build(mesh, cad, uv, tris, looks[:ZONE_LAID], 0, len(rim))
        if isinstance(got, ToolResult):
            return got
        why = got
    return why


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
        mt = 4 * _box_cells(per / math.pi, h_out)
        Us.append(U)
        cs.append(U.mean(axis=0))
        m0s.append(max(4, mt - 4))
        mts.append(mt)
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
    rough: dict = {}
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
                        elif len(rough) < ZONE_ROUGH_MAX:
                            rough.setdefault(frozenset(lp), (S, lp))
    if not cands:
        # (a free-meshed area round the holes: the rough loops round them all, their four sharpest turns as corners,
        # as for one hole)
        for S, lp in rough.values():
            got = _rough_corners(np.asarray([uv[v] for v in lp]))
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
    return _zone_build(mesh, cad, uv, tris, looks, rings, len(rims[0]),
                       ringless=not all(_full_rings(mesh, r_) for r_ in rims))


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
    w_rim = w0
    # (the washer about as wide as the panel's elements - never a thin ring of slivers - and near square)
    w0 = min(max(0.9 * h_out, w0), 1.5 * w0) if h_out > 0 else w0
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
                   + squeeze + _washer_prop(w_rim, wl, h_out))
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
        why_b: dict = {}
        bmax = max(ZONE_BOX_MAX, m0h // 2)         # (a big hole: its box as big as its own count asks)
        for i0 in range(nb):
            for i1 in range(i0 + 1, min(nb, i0 + bmax) + 1):
                for j0 in range(nc):
                    for j1 in range(j0 + 1, min(nc, j0 + bmax) + 1):
                        di, dj = i1 - i0, j1 - j0
                        cnt = 2 * (di + dj)
                        if not m0h <= cnt <= cap or (i0, j0, i1, j1) == (0, 0, nb, nc):
                            why_b["count"] = why_b.get("count", 0) + 1
                            continue
                        if i0 < e[3] or j0 < e[0] or i1 > nb - e[1] or j1 > nc - e[2]:
                            why_b["strip"] = why_b.get("strip", 0) + 1
                            continue                # (a grid row at least between the box and a strip's 2:1 cells)
                        keys = ([G[(i, j0)] for i in range(i0, i1)] + [G[(i1, j)] for j in range(j0, j1)]
                                + [G[(i, j1)] for i in range(i1, i0, -1)] + [G[(i0, j)] for j in range(j1, j0, -1)])
                        Pb = np.asarray([gat(k) for k in keys], dtype=float)
                        pb = MPath(Pb)
                        if not pb.contains_points(Uh).all() or any(pb.contains_points(Uo).any() for Uo in rest_U):
                            why_b["contain"] = why_b.get("contain", 0) + 1
                            continue
                        seg = np.vstack([Pb[k] + (Pb[(k + 1) % len(Pb)] - Pb[k]) * f for k in range(len(Pb))
                                         for f in np.linspace(0, 1, 6, endpoint=False)])
                        room = float(cKDTree(seg).query(Uh)[0].min())
                        if room < ZONE_BOX_ROOM * (rings + 1) * per / cnt:
                            why_b["room"] = why_b.get("room", 0) + 1
                            continue
                        off = float(np.linalg.norm(Pb.mean(axis=0) - ch)) / max(float(np.sqrt(abs(
                            0.5 * np.sum(Pb[:, 0] * np.roll(Pb[:, 1], -1) - np.roll(Pb[:, 0], -1) * Pb[:, 1])))),
                            1e-9)
                        boxes.append((abs(math.log(cnt / mth)) + 2.0 * off + 0.5 * abs(math.log(di / dj)),
                                      (i0, j0, i1, j1), keys, Pb))
        boxes.sort(key=lambda t: t[0])
        per_box.append(boxes[:ZONE_BOXES if len(holes) == 1 else ZONE_GROUP_BOXES])
    _trace("grid", f"boxes {[len(b) for b in per_box]} {why_b} m0 {m0} cap {cap} grid {nb}x{nc}", a)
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


def _worst_corner(mesh: ShellMesh, ids) -> float:
    """The given elements' worst quad corner off square, in degrees, on the surface (0 for no quads)."""
    from meshpipeline.engines import shell_quality as SQ
    q = len(mesh.quads)
    Q = [_conn(mesh)[e] for e in ids if e < q]
    if not Q:
        return 0.0
    mq = SQ.quad_measures(mesh.xyz, np.asarray(Q, dtype=np.int64))
    return max(float(np.max(np.asarray(mq["max_angle_quad"]) - 90.0)),
               float(np.max(90.0 - np.asarray(mq["min_angle_quad"]))))


#: a hole with no full ring yet: a zone's worst corner may be this far off square (degrees) even when the elements
#: standing there were squarer - rings are worth a little shape, and an O-grid's corner cells stand 45-57 off ...
ZONE_RINGLESS_WORST = 60.0
#: ... or this much worse than the worst corner of the elements it replaces
ZONE_RINGLESS_SLACK = 15.0


def _zone_ringless_ok(conn, S, got, old) -> bool:
    """A zone round a hole with no full ring yet is judged only on: no more triangles than the elements it replaces,
    its worst corner (checked once built: _ringless_shape_ok), the limits and the gap rule. Its knots are the
    structured ones a ring brings (loop corners, tidy 2:1 cells), not counted - but a rough count change (more than
    one transition row, 3:1 cells) is free-fill-like: its knots may not outnumber the flaws standing there (old)."""
    info = got[4]
    if not info.get("tidy", True) and info.get("knots", 0) > old[1]:
        return False
    return len(got[3]) <= sum(1 for e in S if len(conn[e]) == 3)


def _ringless_shape_ok(mesh: ShellMesh, S, out: ShellMesh, new_ids) -> bool:
    """A built zone round a ringless hole: its worst corner no worse than the replaced elements' by more than
    ZONE_RINGLESS_SLACK, or within ZONE_RINGLESS_WORST."""
    return _worst_corner(out, new_ids) <= max(_worst_corner(mesh, S) + ZONE_RINGLESS_SLACK, ZONE_RINGLESS_WORST)


def _zone_build(mesh, cad, uv, tris, looks, rings: int, n: int, ringless: bool = False) -> ToolResult | str:
    """The best-looking few zones built on the surface, the product's limit mend run on each: the one with the
    fewest cells past Nastran's limits (never more than the elements it replaces), then the best look - and never
    one that looks worse than the elements standing there (a hole with no full ring yet: _zone_ringless_ok)."""
    X = mesh.xyz
    best = None
    why = ""
    n_worse = 0
    conn0 = _conn(mesh) if ringless else None
    for bad, flaws, old, S, lp, got in looks[:3 * ZONE_BUILT]:
        if not (_zone_ringless_ok(conn0, S, got, old) if ringless else _zone_beats(got[4]["look"], flaws, old)):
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
        if cad is not None and not _gap_ok(mesh, cad, out, new_ids):
            _trace("gap", len(lp), lp)
            why = why or "every zone would stand further off the mid-surface than the gap rule allows"
            continue
        if ringless and not _ringless_shape_ok(mesh, S, out, new_ids):
            _trace("shape", len(lp), lp, _worst_corner(out, new_ids), _worst_corner(mesh, S))
            why = why or "every zone's worst corner came out much further off square than the elements it replaces"
            continue
        if best is None or (past, bad) < best[0]:
            best = ((past, bad), S, lp, info, out, new_ids, remap, P2, len(trias))
    if best is None:
        if n_worse and not why:
            return ZONE_ALREADY + " already looks better than any zone laid there"
        return why or "no zone round the hole could be built"
    (past, _bad), S, lp, info, out, new_ids, remap, P, nt = best
    M = len(lp)
    if info.get("band"):
        return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, set(lp), remap),
                          on_cad_gap_mm=_gap(cad, P),
                          note=f"the hole's {info['rings_kept']} full ring(s) kept; the band past them "
                               f"({info['band']} element layer(s), {len(S)} elements, {sum(1 for e in S if e >= len(mesh.quads))} "
                               f"triangle(s)) laid again as rows from the last ring ({info['inner']} nodes) to the band's "
                               f"edge ({info['outer']} nodes, both kept)"
                               + (f", the count change in one row of all-quad 2:1 cells ({info['knots']} template knots)"
                                  if info["knots"] else "") + f"; {nt} triangle(s)")
    if info.get("sectors"):
        return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, set(lp), remap),
                          on_cad_gap_mm=_gap(cad, P),
                          note=f"hole zone in {info['sectors']} sectors, one per face crossing the rim: the rim laid "
                               f"again with {info['rim']} divisions (was {n}; " + ", ".join(str(x) for x in info["sides"])
                               + f" a sector, by arc length), {info['rings']} ring(s) round it {info['ring_width']:.2f} "
                               f"mm wide running on across the face lines, each line running on out as a row line to "
                               f"the zone's edge ({M} nodes, kept)"
                               + (f", the count changes taken in tidy 2:1 rows ({info['knots']} template knots)"
                                  if info["tidy"] and info["knots"] else
                                  f", the count changes taken in rows next to the edge ({info['knots']} knots)"
                                  if info["knots"] else "")
                               + f"; {len(S)} elements replaced, {nt} triangle(s)")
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
def _rebuild_face(mesh, cad, args) -> ToolResult:
    """A whole face (flat or gently curved, with or without holes) built again directly in sections
    (shell_plate_build): its shared edge nodes kept, everything inside laid anew. Whoever asked judges the look; the
    plate's own check is the floor."""
    from meshpipeline.engines.gmsh import shell_plate_build as SPB
    conn = _conn(mesh)
    seeds: list[int] = []
    if args.get("hole"):
        rim = _hole_loop(mesh, args["hole"])
        if rim is None:
            return ToolResult(False, mesh, note="no hole rim (free edge) runs through those nodes")
        ne = _node_elems(conn)
        seeds = sorted({e for v in rim for e in ne[v]})
    elif args.get("region") is not None:
        seeds = sorted(_ids(args["region"]))
    if not seeds:
        return ToolResult(False, mesh, note="name one hole of the face (its label), or give the area on it")
    face = _face_flood(mesh, cad, seeds, limit=SPB.PLATE_MAX + 1)
    got = SPB.build_one(mesh.xyz, conn, sorted(face), _edge_elems(conn), judge_triangles=False, judge_size=False,
                        need_hole=False, flat_only=False)
    if isinstance(got, str):
        return ToolResult(False, mesh, note=f"the face keeps its cells: {got}")
    pts = got["new_pts"]
    if got.get("curved") and cad is not None and hasattr(cad, "project") and len(pts):
        # (PLATE-9: lifted onto the first mesh's cells, then put on the mid-surface itself)
        pts = np.asarray(_fast(cad).project(pts), dtype=float).reshape(-1, 3)
    new, ids, _old = _rebuild(mesh, frozenset(face), pts, got["quads"], got["trias"])
    st = got["stats"]
    return ToolResult(True, new, touched=ids,
                      note=f"the whole {'curved ' if got.get('curved') else ''}face built in sections: {st['cells']} cells "
                           f"({got['cells_before']} before), "
                           f"{st['triangles']} triangles ({got['triangles_before']} before), {got['holes']} hole(s) each "
                           f"in one ring, quad angles {st['quad_angles_deg'][0]}-{st['quad_angles_deg'][1]} deg, "
                           f"{got['shared_loops']} shared edge loop(s) kept node for node"
                           + (f"; {got['off_size_pct']:g} % of its edges are outside half to one and a half times the "
                              f"face's cell size ({got['h']:.1f} mm): the cells are graded out from a shared edge "
                              "with its own spacing - judge by the picture" if got["off_size_pct"] else ""))


REGION_TOOLS: dict[str, dict] = {
    "rebuild_face": {
        "description": "Build a whole face again from nothing but its outline, its holes and its cell size - flat or "
                       "gently curved (one that unrolls flat: a wall, a bend, a cone), with or without holes: a "
                       "straight grid from each square corner, rows round a big hole, every hole (round or slot) in "
                       "ONE ring inside a box of the rows it lies in, the row along a slanted edge zipped up as quads. "
                       "The nodes it shares with neighbouring faces stay where they are. Refused (with the reason) "
                       "when the face is curved two ways (it cannot unroll) or the plate it builds fails its own check.",
        "args": {"region": _REGION,
                 "hole": {"type": "list[int] | None", "default": None,
                          "about": "one or more node indices on the rim of any one hole of the face (none: the face "
                                   "the region lies on)"}},
        "whole_panel": True,
        "own_face": True,
        "run": _rebuild_face},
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
                                   "about": "width of each ring (default: the rim's own spacing; a washer: a quarter "
                                            "of a bolt hole's diameter, a cell per layer round a bigger hole)"},
                 "panel_only": {"type": "bool", "default": False,
                                "about": "only the whole panel's grid with its washers - or, where the whole panel "
                                         "cannot be laid, the hole's own four-sided area of it laid the same way - "
                                         "why not, when both are refused (no fallback to a rougher zone)"},
                 "sub_panel": {"type": "bool", "default": True,
                               "about": "where the whole panel cannot be laid as one grid, lay the hole's own "
                                        "four-sided area of it (bounded by the panel's mesh lines, kept) the same "
                                        "way: one washer, a small count difference between its facing sides taken "
                                        "at the washer"},
                 "keep_ring": {"type": "bool", "default": True,
                               "about": "where neither lays and the hole already has a full ring of quads: keep that "
                                        "ring, cut the knots and triangles beside it out in four-sided boxes along "
                                        "the mesh's own lines and lay each box again as plain rows"},
                 "washer_layers": {"type": "int | dict", "default": 1, "range": "1-2",
                                   "about": "the washer (one ring, rings=1) in this many even concentric layers: one "
                                            "int for every hole the call lays, or per hole a dict {any rim node id "
                                            "of that hole in the mesh passed in (int or str): 1 or 2, \"default\": "
                                            "1 or 2 (else 1)}"},
                 "rim_count": {"type": "int | None", "default": None,
                               "about": "nodes round the rim (default: 10 round a bolt hole, pi x diameter / cell "
                                        "size, even and at least 18, round a hole 25 mm or more across)"},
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
def _clean_tool(name: str):
    """CLEAN-1: a tool of shell_clean_tools, loaded when it is first run (that module builds on this one)."""
    def run(mesh: ShellMesh, cad, args: dict) -> ToolResult:
        from meshpipeline.engines.gmsh import shell_clean_tools as CT

        return getattr(CT, name)(mesh, cad, args)
    return run


_LAY_ARGS = {"rows": {"type": "int", "default": 3, "range": "0-4",
                      "about": "rows of cells laid along the outer edge before the lattice starts (a hole always "
                               "gets one ring)"},
             "lattice": {"type": "bool", "default": True,
                         "about": "true: square lattice cells in the middle; false: the middle paved"},
             "slot_rings": {"type": "bool", "default": False,
                            "about": "true: a slot or other smooth cut-out gets ONE ring of even width (each rim node "
                                     "pushed straight out) in place of a plain row from its edge. Try it when the "
                                     "cells round a slot come out skewed; on big windows the plain row is better"}}
#: CLEAN-1: the clean layout on the menu - for the face that is not four-sided, where the grid tools refuse
REGION_TOOLS.update({
    "face_rows_lattice": {
        "description": "Relay a WHOLE flat or gently curved face, whatever its outline (windows, slots, notches, "
                       "many sides): rows of cells along every edge, ONE ring round each hole, a square lattice of "
                       "cells in the middle turned the way most of the face's edges run, and only the thin band "
                       "between rows and lattice paved. The nodes shared with neighbouring faces stay where they are. "
                       "Refused (with the reason) when the face is too curved to lay flat or a cell would fold.",
        "args": {"region": _REGION,
                 "hole": {"type": "list[int] | None", "default": None,
                          "about": "node indices on the rim of any one hole of the face (none: the face the region "
                                   "lies on)"}, **_LAY_ARGS},
        "whole_panel": True,
        "own_face": True,
        # AILOOP-16: it redoes a whole face, so the keep step judges the face as a whole - a washer that came out
        # worse is named to the second look, not a refusal on its own
        "judged_whole": True,
        "run": _clean_tool("face_rows_lattice")},
    "area_rows_lattice": {
        "description": "Relay the picked area only (its edge nodes kept): rows of cells along its edge, one ring "
                       "round each hole in it, a square lattice in the middle, the thin band between paved.",
        "args": {"region": _REGION, **_LAY_ARGS},
        "run": _clean_tool("area_rows_lattice")},
    "join_triangle_pairs": {
        "description": "Join the triangles of the area in pairs into quads: two triangles a few cells apart are "
                       "joined by turning the quads between them (each takes a new diagonal). No node moves, the "
                       "area's edge stays. Refused when no pair can be joined without a badly shaped quad.",
        "args": {"region": _REGION,
                 "reach": {"type": "int", "default": 8, "range": "1-12",
                           "about": "how many cells apart two triangles may be"}},
        "run": _clean_tool("join_triangle_pairs")},
})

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
    cad = _fast(cad)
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
        if res.ok and res.frozen_ok and res.touched and not args.get("allow_more_past"):
            # (a part whose new elements stand past the limits more than its old ones did - judged after the mend
            # apply_tool gives them - is left as it was, so one part cannot sink the others)
            was, now = _past_of(cur, sorted(part)), _past_of(_mend(res.mesh, cad, res.touched), res.touched)
            if now > was:
                res = ToolResult(False, cur, note=f"its new elements would stand {now - was} more past Nastran's "
                                                  f"limits ({res.note})")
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


def _gap_ok(mesh: ShellMesh, cad, out: ShellMesh, ids) -> bool:
    """The gap rule apply_tool holds a result to, checked on one candidate (so a zone that would be refused for it
    gives way to the next)."""
    ids = list(ids)
    if not ids:
        return True
    conn = _conn(out)
    h = float(np.mean([np.linalg.norm(out.xyz[conn[e][k]] - out.xyz[conn[e][k - 1]]) for e in ids
                       for k in range(len(conn[e]))]))
    allowed = min(GAP_REFUSE * h, max(GAP_KEEP * _gap_was(mesh, cad, out, ids, h), GAP_SMALL * h))
    return _elem_gap(out, cad, ids, skip=_kept_edges(mesh, out, ids)) <= allowed


def _kept_edges(mesh: ShellMesh, out: ShellMesh, ids) -> set:
    """The edges of the given elements of `out` that stood in `mesh` already, both nodes where they were: (a, b)
    pairs of out's node ids, both ways."""
    conn_o, conn_m = _conn(out), _conn(mesh)
    where = {}
    for e in ids:
        for v in conn_o[int(e)]:
            where.setdefault(out.xyz[v].tobytes(), set()).add(v)
    old = {}
    for i, k in enumerate(mesh.xyz):
        vs = where.get(k.tobytes())
        if vs:
            for v in vs:
                old[v] = i
    if not old:
        return set()
    m_edges = {(min(a, b), max(a, b)) for (a, b) in _edge_elems(conn_m)}
    kept = set()
    for e in ids:
        c = conn_o[int(e)]
        for k in range(len(c)):
            a, b = c[k], c[(k + 1) % len(c)]
            if a in old and b in old and (min(old[a], old[b]), max(old[a], old[b])) in m_edges:
                kept |= {(a, b), (b, a)}
    return kept


def _elem_gap(mesh: ShellMesh, cad, ids, skip=None) -> float:
    """SHMESH-182: the largest distance to the mid-surface at the new elements' centres and edge middles (the
    nodes are on it by construction; what lies between them is the check). skip: edges (a, b) not measured."""
    conn = _conn(mesh)
    P = []
    for e in ids:
        c = conn[int(e)]
        X = mesh.xyz[c]
        P.append(X.mean(axis=0))
        P += [(X[k] + X[(k + 1) % len(c)]) / 2 for k in range(len(c)) if not skip
              or (c[k], c[(k + 1) % len(c)]) not in skip]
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
                and not (spec.get("own_face") and (args.get("point_xyz") is not None or args.get("hole")))):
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
            # (an edge the result keeps as it stood - both nodes where they were, an edge before too - is not the
            # tool's: only what it made is held to the gap)
            res.on_cad_gap_mm = _elem_gap(res.mesh, cad, res.touched, skip=_kept_edges(mesh, res.mesh, res.touched))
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
