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
  before/after counts {quads, trias}.
- REGION_TOOLS: name -> {"description": plain words, "args": {arg: {"type", "range"/"default", "about"}}} - show it to
  the model as the menu. Region arguments are passed as a Region or a list of element ids.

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
            n = np.mean([_normal(X[conn[e]]) for e in ne[v] if e in reg], axis=0)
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
    return out, new_ids, remap[:n0]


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
    conn = _conn(mesh)
    loops = region_boundary(mesh, reg)
    if len(loops) != 1:
        return ToolResult(False, mesh, note=f"the region has {len(loops)} boundary loops; rows need one loop "
                                            "with four corners (no hole inside)")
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
    elif len(lp.corners) < 4:
        return ToolResult(False, mesh, note=f"the region's boundary has {len(lp.corners)} corners; rows need four")
    else:
        ci = _four_corners(mesh, reg, lp)
    sides = [[nodes[(ci[k] + j) % L] for j in range((ci[(k + 1) % 4] - ci[k]) % L + 1)] for k in range(4)]
    m = [len(s) - 1 for s in sides]
    n_u, n_v = args.get("n_u"), args.get("n_v")
    if (n_u is not None and int(n_u) not in (m[0], m[2])) or (n_v is not None and int(n_v) not in (m[1], m[3])):
        return ToolResult(False, mesh, note=f"the frozen boundary has {m[0]}/{m[2]} and {m[1]}/{m[3]} elements on "
                                            "opposite sides; other counts would move boundary nodes")
    if m[0] != m[2] or m[1] != m[3]:
        return _rows_transition(mesh, cad, reg, sides, set(nodes))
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
            return ToolResult(False, mesh, note="a row quad would fold (the region is not four-sided enough on the "
                                                "surface); nothing changed")
    out, new_ids, remap = _rebuild(mesh, reg, P, quads, [])
    gap = _gap(cad, P)
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, set(nodes), remap),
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
        return _four_sided(mesh, cad, pick, seed_element, size_mm)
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


def _rows_transition(mesh, cad, reg: frozenset[int], sides: list[list[int]], frozen: set[int]) -> ToolResult:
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
    loops = region_boundary(mesh, reg)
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


def _gmsh_fill(loops_uv: list[list[tuple[int, np.ndarray]]], size: float, quads: bool = True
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
        gmsh.option.setNumber("Mesh.Algorithm", 8 if quads else 6)
        gmsh.option.setNumber("Mesh.RecombineAll", 1 if quads else 0)
        gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 1)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        if size:
            gmsh.option.setNumber("Mesh.MeshSizeMax", float(size))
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


def _fill(mesh, cad, reg: frozenset[int], loops_uv, uv, tris, size, extra_xyz=None, extra_elems=((), ())):
    """Mesh the flat loops, lift the new points, build the new mesh. Keys: an int is a mesh node; ("ring", i) an
    extra point given in extra_xyz (3D); ("new", i) a point gmsh made."""
    got = _gmsh_fill(loops_uv, size)
    if got is None:
        return None, "gmsh could not fill the area with its edge nodes fixed"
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
        free = set(range(n0 + len(extra_xyz), len(allX)))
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
    loops = region_boundary(mesh, reg)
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
    for k in range(rings, 0, -1):
        for wk in (w, RING_NARROW * w):
            got = _rings_try(mesh, cad, rim, k, wk, spacing, args)
            if isinstance(got, ToolResult):
                if k < rings or wk < w:
                    got.note += f" ({k} of the {rings} rings asked fitted, {wk:.2f} mm wide, inside the hole's face)"
                return got
            why = why or got
    return ToolResult(False, mesh, note=why + "; nothing changed")


def _rings_try(mesh, cad, rim: list[int], rings: int, w: float, spacing: float, args) -> ToolResult | str:
    """set_hole_rings at one count and width: the result, or why not."""
    X = mesh.xyz
    R = X[rim]
    conn = _conn(mesh)
    C = np.asarray([X[c].mean(axis=0) for c in conn])
    from scipy.spatial import cKDTree
    d_rim = cKDTree(R).query(C)[0]
    reg = frozenset(int(e) for e in np.nonzero(d_rim <= rings * w + 1.5 * spacing)[0])
    reg = grow(mesh, reg, 1).elements
    if cad is not None and hasattr(cad, "faces_at") and not args.get("cross_features", False):
        # (the area kept to the hole's own mid-surface face: the face of the elements on its rim)
        conn_ = _conn(mesh)
        on_rim = [e for e in reg if set(conn_[e]) & set(rim)]
        F = np.asarray(cad.faces_at(np.asarray([X[conn_[e]].mean(axis=0) for e in on_rim])))
        f0 = int(np.bincount(F - F.min()).argmax() + F.min())
        ids = sorted(reg)
        Fa = np.asarray(cad.faces_at(np.asarray([X[conn_[e]].mean(axis=0) for e in ids])))
        reg = frozenset(e for e, f in zip(ids, Fa.tolist(), strict=True) if f == f0)
    loops = region_boundary(mesh, reg)
    holes = [lp for lp in loops if not lp.outer]
    if len(loops) != 2 or not any(set(lp.nodes) == set(rim) for lp in holes):
        return (f"the area round the hole meets {len(loops) - 1} other edges, feature lines or holes; use fewer "
                "or narrower rings")
    outer = next(lp for lp in loops if lp.outer)
    uv, tris = _flatten(mesh, reg)
    U = np.asarray([uv[v] for v in rim])
    # (the rim turned counter-clockwise in the flat map: its right side, (t_v, -t_u), is away from the hole)
    area = 0.5 * float(np.sum(U[:, 0] * np.roll(U[:, 1], -1) - np.roll(U[:, 0], -1) * U[:, 1]))
    if area < 0:
        rim, U = rim[::-1], U[::-1]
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
    O = np.asarray([uv[v] for v in outer.nodes])
    from matplotlib.path import Path as MPath
    inside = MPath(O)
    ring_uv = [U + k * w * nrm for k in range(1, rings + 1)]
    if not all(inside.contains_points(Z).all() for Z in ring_uv):
        return f"{rings} rings of {w:.2f} mm do not fit inside the area round the hole"
    n = len(rim)
    extra_uv = np.vstack(ring_uv)
    extra_xyz = _lift(mesh, uv, tris, extra_uv)

    def key(k, i):
        return rim[i % n] if k == 0 else ("ring", (k - 1) * n + i % n)

    quads = [[key(k, i), key(k, i + 1), key(k + 1, i + 1), key(k + 1, i)] for k in range(rings) for i in range(n)]
    last = [(key(rings, i), ring_uv[-1][i]) for i in range(n)]
    loops_uv = [[(v, uv[v]) for v in outer.nodes], last[::-1]]
    sp = float(args.get("ring_width_mm") or 0) or None
    got, why = _fill(mesh, cad, reg, loops_uv, uv, tris, sp, extra_xyz=extra_xyz, extra_elems=(quads, ()))
    if got is None:
        return why
    out, new_ids, remap, P = got
    frozen = set(outer.nodes) | set(rim)
    nq = sum(1 for e in new_ids if e < len(out.quads))
    return ToolResult(True, out, touched=new_ids, frozen_ok=_frozen_ok(mesh, out, frozen, remap),
                      on_cad_gap_mm=_gap(cad, P),
                      note=f"{rings} full rings of {n} quads round the hole ({w:.2f} mm each), the rest of the "
                           f"{len(reg)}-element area refilled: {nq} quads, {len(new_ids) - nq} triangles in all")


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
                 "cross_features": {"type": "bool", "default": False,
                                    "about": "let the area run across a feature line (a face edge or fillet line)"}},
        "run": _remesh_rows},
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
        spec = REGION_TOOLS.get(str(name))
        if spec is None:
            return ToolResult(False, mesh, note=f"no tool named {name!r}; tools: {', '.join(REGION_TOOLS)}",
                              before=before, after=before)
        args = dict(args or {})
        if "region" in spec["args"] and not _ids(args.get("region") or []):
            return ToolResult(False, mesh, note="the region is empty", before=before, after=before)
        kept_note = ""
        if ("region" in spec["args"] and cad is not None and hasattr(cad, "faces_at")
                and not args.get("cross_features", False)):
            reg0 = _ids(args["region"])
            reg1 = _one_face(mesh, cad, reg0)
            if reg1 != reg0:
                kept_note = (f" (kept to one mid-surface face: {len(reg0) - len(reg1)} of the {len(reg0)} picked "
                             "elements lie across a feature line and were left alone)")
                args["region"] = Region(reg1)
        res = spec["run"](mesh, cad, args)
        res.note += kept_note
        if res.ok and cad is not None and res.touched:
            res.on_cad_gap_mm = _elem_gap(res.mesh, cad, res.touched)
            conn_n = _conn(res.mesh)
            h = float(np.mean([np.linalg.norm(res.mesh.xyz[conn_n[e][k]] - res.mesh.xyz[conn_n[e][k - 1]])
                               for e in res.touched for k in range(len(conn_n[e]))]))
            if res.on_cad_gap_mm > GAP_REFUSE * h:
                return ToolResult(False, mesh, on_cad_gap_mm=res.on_cad_gap_mm, before=before, after=before,
                                  note=f"the new elements stand {res.on_cad_gap_mm:.2f} mm off the mid-surface between "
                                       f"their nodes (over {GAP_REFUSE:.0%} of their {h:.2f} mm size); refused, "
                                       "nothing changed")
    except Exception as exc:  # noqa: BLE001 - a tool that fails leaves the mesh as it was
        return ToolResult(False, mesh, note=f"the tool stopped ({type(exc).__name__}: {str(exc)[:120]}); nothing "
                                            "changed", before=before, after=before)
    if res.ok and not res.frozen_ok:
        return ToolResult(False, mesh, frozen_ok=False, note="the result moved a node on the region's edge; refused, "
                          "nothing changed (" + res.note + ")", before=before, after=before)
    res.before, res.after = before, _counts(res.mesh)
    return res
