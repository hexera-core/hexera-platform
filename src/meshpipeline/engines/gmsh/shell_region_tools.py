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
- grow(mesh, region, layers) -> Region: plus every element sharing a node, `layers` times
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
        gmsh = self._gmsh
        prev = gmsh.model.getCurrent() if gmsh.model.list() else None
        gmsh.model.setCurrent(self.model)
        try:
            P = np.atleast_2d(np.asarray(P, dtype=float))
            out = P.copy()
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
                        best, d_best = q, d
                if best is not None:
                    out[i] = best
            return out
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


# ------------------------------------------------------------------------------------------------ loading
def load_run(run: str | Path) -> tuple[ShellMesh, MidSurface | None]:
    """A delivered run folder -> (mesh in mm, its mid-surface or None when midsurface.brep is missing)."""
    from meshpipeline.engines import shell_writers as W
    run = Path(run)
    deck = run / "shell.bdf"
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
    if len(lp.corners) < 4:
        return ToolResult(False, mesh, note=f"the region's boundary has {len(lp.corners)} corners; rows need four")
    ci = sorted(lp.corners[:4])
    nodes = lp.nodes
    L = len(nodes)
    sides = [[nodes[(ci[k] + j) % L] for j in range((ci[(k + 1) % 4] - ci[k]) % L + 1)] for k in range(4)]
    m = [len(s) - 1 for s in sides]
    n_u, n_v = args.get("n_u"), args.get("n_v")
    if (n_u is not None and int(n_u) not in (m[0], m[2])) or (n_v is not None and int(n_v) not in (m[1], m[3])):
        return ToolResult(False, mesh, note=f"the frozen boundary has {m[0]}/{m[2]} and {m[1]}/{m[3]} elements on "
                                            "opposite sides; other counts would move boundary nodes")
    if m[0] != m[2] or m[1] != m[3]:
        return ToolResult(False, mesh, note=f"opposite sides have {m[0]} and {m[2]}, {m[1]} and {m[3]} elements; "
                                            "rows with transition quads are not built yet")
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


def _not_built(what: str):
    def f(mesh, cad, args) -> ToolResult:
        return ToolResult(False, mesh, note=f"{what} is not built yet; nothing changed")
    return f


_REGION = {"type": "Region | list[int]", "about": "the elements to redo (ids of the mesh passed in)"}
REGION_TOOLS: dict[str, dict] = {
    "remesh_rows": {
        "description": "Fill a four-sided area with straight rows of quads, its edge nodes kept where they are.",
        "args": {"region": _REGION,
                 "n_u": {"type": "int | None", "default": None, "range": "1-200",
                         "about": "rows along the first side (default: what the frozen edge has)"},
                 "n_v": {"type": "int | None", "default": None, "range": "1-200",
                         "about": "rows across (default: what the frozen edge has)"}},
        "run": _remesh_rows},
    "remesh_free": {
        "description": "Refill any area with mostly quads, its edge nodes kept where they are.",
        "args": {"region": _REGION, "size_mm": {"type": "float | None", "default": None, "range": "> 0",
                                               "about": "element size (default: the edge's own spacing)"}},
        "run": _not_built("remesh_free")},
    "set_hole_rings": {
        "description": "Rebuild the quad rings round one hole (any shape), blending into the mesh outside.",
        "args": {"hole": {"type": "list[int]", "about": "the hole's rim node indices, in order"},
                 "rings": {"type": "int", "range": "1-4", "about": "full quad rings round the hole"},
                 "ring_width_mm": {"type": "float | None", "default": None, "range": "> 0",
                                   "about": "width of each ring (default: the rim's own spacing)"}},
        "run": _not_built("set_hole_rings")},
    "split_region": {
        "description": "Cut an area in two along a line across the surface (to make rows on each side).",
        "args": {"region": _REGION, "p0_xyz": {"type": "[x, y, z] mm", "about": "a point on the cut line"},
                 "p1_xyz": {"type": "[x, y, z] mm", "about": "another point on the cut line"}},
        "run": _split},
    "smooth": {
        "description": "Even out the nodes inside an area (edge nodes kept), stopping before any element folds.",
        "args": {"region": _REGION, "iterations": {"type": "int", "default": 5, "range": "1-50",
                                                   "about": "smoothing rounds"}},
        "run": _smooth},
}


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
        res = spec["run"](mesh, cad, args)
    except Exception as exc:  # noqa: BLE001 - a tool that fails leaves the mesh as it was
        return ToolResult(False, mesh, note=f"the tool stopped ({type(exc).__name__}: {str(exc)[:120]}); nothing "
                                            "changed", before=before, after=before)
    if res.ok and not res.frozen_ok:
        return ToolResult(False, mesh, frozen_ok=False, note="the result moved a node on the region's edge; refused, "
                          "nothing changed (" + res.note + ")", before=before, after=before)
    res.before, res.after = before, _counts(res.mesh)
    return res
