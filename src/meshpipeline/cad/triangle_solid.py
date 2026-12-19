# Responsibility: FEA FROM A TRIANGLE FILE (STL, OBJ, GLB, PLY, a 3DM of meshes): the staged triangle surface
# (input.stl, in metres) checked for closing, made to close when it does not (small holes filled, else the surface
# wrapped), and built into the OpenCASCADE solid it bounds - faceted, one solid per body, a sealed cavity kept as a
# void, flat triangles merged into the faces they lie on - written as geometry.brep, the staged solid every FEA path
# reads (engines/fea_plan.STAGED_SOLIDS). What was found and done is kept in RECORD_FILE, with the sentences said.
# Boundaries: geometry only, deterministic, no model call. It never touches a workspace that already holds a staged
# CAD solid, and it writes only geometry.brep, RECORD_FILE and (when the surface was made to close) input.stl, the
# upload's own surface kept as UPLOADED_STL.
# Collaborates with: engines/fea_engineer.py (the engineer reads the triangle surface itself, as the chat did), engines/
# fea_driver.drive (the shell routes read the solid), cad/surface_wrap.py (the wrap), cad/stl_io.py (the reading).
"""A CLOSED TRIANGLE FILE IS A SOLID.

Before this a structural run refused every triangle file ("export a STEP or IGES"): gmsh, the only FEA mesher, took a
CAD solid only. A clean triangle file encloses a solid as surely as a STEP does; it only has no exact faces. So:

* CLOSED: every edge, its corners welded, is shared by exactly two triangles.
* NOT CLOSED: a hole whose rim lies flat is filled in its plane, whatever its size; a small rim that is not flat
  (at most MEND_SHARE of the part across) gets a fan from its centre. A surface with bigger holes, or edges shared
  by more than two triangles, is wrapped (cad/surface_wrap) at a distance that reaches across its widest rim - said
  in plain words with how far the wrap lies off the upload. Never a refusal: only a wrap that holds less than the
  triangles show stops the run, with that reason.
* THE SOLID: each closed piece's triangles become one OpenCASCADE shell, built straight from the mesh; a piece inside another is a sealed
  cavity of it (an island in that cavity a body again); coplanar triangles are merged into the faces they lie on.
  Its volume must equal the triangles' own within VOLUME_AGREE, or no solid is written (the engineer still reads the
  triangles). Past MAX_SOLID_TRIANGLES no solid is built either: it would hold the run for minutes.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: what was found and done, beside the staged surface
RECORD_FILE = "triangle_solid.json"
#: the upload's own surface, kept when the staged one was made to close
UPLOADED_STL = "input_as_uploaded.stl"
#: the staged surface (metres), as cad/staging.prepare_surface writes it
SURFACE_FILE = "input.stl"
#: the staged solid written here (engines/fea_plan.STAGED_SOLIDS reads it first)
SOLID_FILE = "geometry.brep"
VERSION = 1
#: the solid's volume and the triangles' own must agree to this share
VOLUME_AGREE = 1e-3
#: past this many triangles no OpenCASCADE solid is built (210k triangles take about a minute)
MAX_SOLID_TRIANGLES = 250_000
#: a hole is filled when its rim spans at most this share of the part's diagonal ...
MEND_SHARE = 0.02
#: ... and when there are no more than this many of them
MAX_MEND_HOLES = 64
#: corners closer than this share of the diagonal are one corner
WELD_SHARE = 1e-7


# ------------------------------------------------------------------------------------------------ reading ----
def read_triangles(path: Path) -> np.ndarray:
    """An STL's triangles (n, 3, 3), binary or ASCII."""
    from meshpipeline.cad.stl_io import is_ascii_stl, read_binary_corners, read_stl_triangles

    path = Path(path)
    if is_ascii_stl(path):
        return np.asarray(read_stl_triangles(path), dtype=float).reshape(-1, 3, 3)
    return np.asarray(read_binary_corners(path), dtype=float).reshape(-1, 3, 3)


def weld(tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Corners welded (closer than WELD_SHARE of the diagonal) and degenerate triangles dropped: (xyz, faces)."""
    pts = np.asarray(tris, dtype=float).reshape(-1, 3)
    if not len(pts):
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64)
    span = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) or 1.0
    _u, first, inverse = np.unique(np.round(pts / (WELD_SHARE * span)).astype(np.int64), axis=0,
                                   return_index=True, return_inverse=True)
    f = np.asarray(inverse, dtype=np.int64).reshape(-1, 3)
    f = f[(f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])]
    return pts[first], f


def _edge_keys(f: np.ndarray) -> np.ndarray:
    e = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    return np.sort(e, axis=1)


def edge_use(f: np.ndarray) -> tuple[int, int]:
    """(open edges: used by one triangle, over-used edges: by more than two)."""
    if not len(f):
        return 0, 0
    _e, counts = np.unique(_edge_keys(f), axis=0, return_counts=True)
    return int(np.count_nonzero(counts == 1)), int(np.count_nonzero(counts > 2))


def pieces(xyz: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Each triangle's closed piece, each piece's signed volume (as wound) and how deep it is nested (0 an outer skin,
    1 a sealed cavity's wall, 2 an island in that cavity)."""
    from meshpipeline.cad import fea_features as ff

    key = _edge_keys(f)
    tri = np.tile(np.arange(len(f)), 3)
    order = np.lexsort((key[:, 1], key[:, 0]))
    k, t = key[order], tri[order]
    same = np.all(k[1:] == k[:-1], axis=1)
    comp = ff.components(len(f), t[:-1][same], t[1:][same])
    a, b, c = (xyz[f[:, i]] for i in range(3))
    vol = np.bincount(comp, weights=np.einsum("ij,ij->i", a, np.cross(b, c)) / 6.0)
    depth = ff.nesting_depth(xyz, f, comp)
    return comp, vol, depth


#: A TRIANGLE FILE WOUND THE WRONG WAY IS TURNED, NEVER REFUSED (19 Dec lab, a box duct drawn with its inner faces
#: pointing into the metal: the fluid's point read as inside the metal and the run stepped aside "seed in metal").
#: Each closed piece is wound one way across its shared edges, then outward: a positive volume on an outer skin, a
#: negative one on a cavity's wall (pieces' nesting depth). A piece that is open, over-used or cannot be wound one way
#: stays as drawn.
RULE_OUTWARD = "INT-tmp48"


def outward(tris: np.ndarray) -> tuple[np.ndarray, dict]:
    """The triangles (n, 3, 3) wound outward, piece by piece (RULE_OUTWARD), and what was turned:
    {"turned": triangles turned, "pieces": closed pieces wound outward, "left": pieces left as drawn}."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import breadth_first_order, connected_components

    T = np.asarray(tris, dtype=float).reshape(-1, 3, 3)
    facts = {"rule": RULE_OUTWARD, "turned": 0, "pieces": 0, "left": 0}
    if not len(T):
        return T, facts
    pts = T.reshape(-1, 3)
    span = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) or 1.0
    _u, inverse = np.unique(np.round(pts / (WELD_SHARE * span)).astype(np.int64), axis=0, return_inverse=True)
    f = np.asarray(inverse, dtype=np.int64).reshape(-1, 3)
    ok = (f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])
    idx = np.flatnonzero(ok)
    g = f[ok]
    m = len(g)
    if not m:
        return T, facts
    directed = np.concatenate([g[:, [0, 1]], g[:, [1, 2]], g[:, [2, 0]]])
    tri = np.tile(np.arange(m), 3)
    key = np.sort(directed, axis=1)
    fwd = directed[:, 0] < directed[:, 1]
    _k, eid, counts = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    eid = np.asarray(eid).reshape(-1)
    order = np.argsort(eid, kind="stable")
    e_s, t_s, f_s = eid[order], tri[order], fwd[order]
    pair = (counts[e_s[:-1]] == 2) & (e_s[1:] == e_s[:-1])
    a, b = t_s[:-1][pair], t_s[1:][pair]
    flip_rel = (f_s[:-1][pair] == f_s[1:][pair]).astype(np.int8)   # same direction on a shared edge: one must turn
    graph = coo_matrix((np.ones(len(a)), (a, b)), shape=(m, m)).tocsr()
    n_comp, comp = connected_components(graph, directed=False)
    rel = {}
    for x, y, r in zip(a.tolist(), b.tolist(), flip_rel.tolist()):
        rel[(x, y)] = r
        rel[(y, x)] = r
    flip = np.zeros(m, dtype=np.int8)
    bad = np.zeros(n_comp, dtype=bool)
    over = np.zeros(n_comp, dtype=bool)
    edge_comp = comp[tri]
    np.logical_or.at(over, edge_comp, counts[eid] != 2)
    for c in range(n_comp):
        members = np.flatnonzero(comp == c)
        seq, pred = breadth_first_order(graph, int(members[0]), directed=False, return_predecessors=True)
        for v in seq[1:]:
            flip[v] = flip[pred[v]] ^ rel[(int(pred[v]), int(v))]
    # every shared edge must agree once turned; a piece where one does not cannot be wound one way
    disagree = (flip[a] ^ flip[b]) != flip_rel
    np.logical_or.at(bad, comp[a], disagree)
    keep = over | bad
    g2 = g.copy()
    turn_now = (flip == 1) & ~keep[comp]
    g2[turn_now] = g2[turn_now][:, [0, 2, 1]]
    first = np.zeros(int(inverse.max()) + 1, dtype=np.int64)
    first[np.asarray(inverse).reshape(-1)[::-1]] = np.arange(len(pts))[::-1]
    xyz = pts[first]
    closed = np.flatnonzero(~keep)
    if len(closed):
        sel = ~keep[comp]
        sub_comp = np.searchsorted(closed, comp[sel])
        a3, b3, c3 = (xyz[g2[sel][:, i]] for i in range(3))
        vol = np.bincount(sub_comp, weights=np.einsum("ij,ij->i", a3, np.cross(b3, c3)) / 6.0,
                          minlength=len(closed))
        from meshpipeline.cad import fea_features as ff
        depth = ff.nesting_depth(xyz, g2[sel], sub_comp)
        wrong = np.where(depth % 2 == 0, vol < 0.0, vol > 0.0)
        whole = np.zeros(n_comp, dtype=bool)
        whole[closed[wrong]] = True
        g2[whole[comp]] = g2[whole[comp]][:, [0, 2, 1]]
    turned = np.any(g2 != g, axis=1)
    out = T.copy()
    out[idx[turned]] = out[idx[turned]][:, [0, 2, 1]]
    facts.update(turned=int(np.count_nonzero(turned)), pieces=int(len(closed)), left=int(np.count_nonzero(keep)))
    return out, facts


def enclosed_volume(xyz: np.ndarray, f: np.ndarray) -> tuple[float, int, int]:
    """The volume the closed surface encloses (cavities taken out), its bodies and its cavities."""
    _comp, vol, depth = pieces(xyz, f)
    sign = np.where(depth % 2 == 0, 1.0, -1.0)
    return float(np.sum(sign * np.abs(vol))), int(np.count_nonzero(depth % 2 == 0)), int(np.count_nonzero(depth % 2))


# ----------------------------------------------------------------------------------------- making it close ----
def _rims(f: np.ndarray) -> list[list[int]] | None:
    """The open rims as loops of corners, each walked along its triangles' own edges; None when a rim is not a simple
    loop (a corner with two open edges leaving it)."""
    directed = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    key = np.sort(directed, axis=1)
    _u, inv, counts = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    open_ = directed[counts[np.asarray(inv).reshape(-1)] == 1]
    nxt: dict[int, int] = {}
    for a, b in open_.tolist():
        if a in nxt:
            return None
        nxt[a] = b
    loops, seen = [], set()
    for start in list(nxt):
        if start in seen:
            continue
        loop, v = [], start
        while v not in seen:
            seen.add(v)
            loop.append(v)
            if v not in nxt:
                return None
            v = nxt[v]
        if v != start:
            return None
        loops.append(loop)
    return loops


#: a rim is flat when no corner lies farther than this share of its span off its best plane: such a hole is a face
#: the file left out, filled exactly whatever its size
FLAT_RIM_SHARE = 0.01


def _plane(p: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """The best plane through points: (centre, a (3, 2) frame in it, the farthest point's distance off it)."""
    c = p.mean(axis=0)
    _u, _s, vt = np.linalg.svd(p - c, full_matrices=False)
    return c, vt[:2].T, float(np.abs((p - c) @ vt[2]).max())


def _ear_clip(q: np.ndarray) -> list[tuple[int, int, int]] | None:
    """A simple polygon (k, 2), as listed, cut into triangles wound as it runs; None when it is not simple enough."""
    k = len(q)
    area2 = float(np.sum(q[:, 0] * np.roll(q[:, 1], -1) - np.roll(q[:, 0], -1) * q[:, 1]))
    s = 1.0 if area2 > 0 else -1.0
    idx = list(range(k))
    out: list[tuple[int, int, int]] = []

    def cross(a, b, c) -> float:
        return float((q[b, 0] - q[a, 0]) * (q[c, 1] - q[a, 1]) - (q[b, 1] - q[a, 1]) * (q[c, 0] - q[a, 0]))

    guard = 0
    while len(idx) > 3:
        guard += 1
        if guard > 4 * k * k:
            return None
        n = len(idx)
        for i in range(n):
            a, b, c = idx[(i - 1) % n], idx[i], idx[(i + 1) % n]
            if s * cross(a, b, c) <= 0:
                continue                                   # a reflex corner: not an ear
            others = [j for j in idx if j not in (a, b, c)]
            if others:
                o = np.asarray(others)
                d1 = s * ((q[b, 0] - q[a, 0]) * (q[o, 1] - q[a, 1]) - (q[b, 1] - q[a, 1]) * (q[o, 0] - q[a, 0]))
                d2 = s * ((q[c, 0] - q[b, 0]) * (q[o, 1] - q[b, 1]) - (q[c, 1] - q[b, 1]) * (q[o, 0] - q[b, 0]))
                d3 = s * ((q[a, 0] - q[c, 0]) * (q[o, 1] - q[c, 1]) - (q[a, 1] - q[c, 1]) * (q[o, 0] - q[c, 0]))
                if np.any((d1 >= 0) & (d2 >= 0) & (d3 >= 0)):
                    continue                               # another corner inside: not an ear
            out.append((a, b, c))
            idx.pop(i)
            break
        else:
            return None
    out.append((idx[0], idx[1], idx[2]))
    return out


def mend_holes(xyz: np.ndarray, f: np.ndarray, *, diag: float) -> tuple[np.ndarray, np.ndarray, dict] | None:
    """Holes filled, each wound against the triangles round it: a FLAT rim (a face the file left out) of any size cut
    into triangles in its own plane; a small one (at most MEND_SHARE of the diagonal) that is not flat closed by a fan
    from its centre. None when a rim is not a simple loop, there are too many, or one is neither."""
    loops = _rims(f)
    if not loops or len(loops) > MAX_MEND_HOLES:
        return None
    pts, new, spans, flat = [xyz], [], [], 0
    n = len(xyz)
    for lp in loops:
        p = xyz[lp]
        span = float(np.linalg.norm(p.max(axis=0) - p.min(axis=0)))
        spans.append(span)
        c, frame, off = _plane(p)
        tris = _ear_clip((p - c) @ frame) if off <= FLAT_RIM_SHARE * span else None
        if tris is not None:
            flat += 1
            # the rim runs a -> b in a triangle beside it, so the filling runs the other way round
            new += [(lp[z], lp[y], lp[x]) for x, y, z in tris]
            continue
        if span > MEND_SHARE * diag:
            return None
        pts.append(c[None, :])
        new += [(lp[(i + 1) % len(lp)], lp[i], n) for i in range(len(lp))]
        n += 1
    return np.vstack(pts), np.vstack([f, np.asarray(new, dtype=np.int64)]), {
        "holes": len(loops), "flat": flat, "largest_mm": round(max(spans) * 1000.0, 3)}


#: the wrap reaches across a hole when its distance is at least this share of the hole's width
WRAP_ACROSS = 0.6


#: a wrap holds the part: less than this share of the volume the open triangles show means the outside reached in
#: through a hole and the wrap is a skin round them
WRAP_HOLDS = 0.98


def _signed_volume(xyz: np.ndarray, f: np.ndarray) -> float:
    a, b, c = (xyz[f[:, i]] for i in range(3))
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def wrap_closed(xyz: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray, dict]:
    """The surface wrapped from outside (cad/surface_wrap) at a distance that reaches across its widest open rim (the
    CFD wrap's own distance, LAD-cfd-6, when that is wider): always closed, said with how far it lies off."""
    from meshpipeline.cad.surface_wrap import wrap_distance, wrap_surface

    diag = float(np.linalg.norm(xyz.max(axis=0) - xyz.min(axis=0)))
    loops = _rims(f) or []
    widest = max((float(np.linalg.norm(xyz[lp].max(axis=0) - xyz[lp].min(axis=0))) for lp in loops), default=0.0)
    r = max(wrap_distance(diag), WRAP_ACROSS * widest)
    T = xyz[f]
    w = wrap_surface(T, np.full(len(T), "wall", dtype=object), flow="external", distance=r)
    return (np.asarray(w.verts, dtype=float), np.asarray(w.faces, dtype=np.int64),
            {"offset_mm": round(r * 1000.0, 3), "widest_rim_mm": round(widest * 1000.0, 3)})


# --------------------------------------------------------------------------------------------- the solid ----
def _count(shape, kind) -> int:
    from OCP.TopExp import TopExp_Explorer

    e, n = TopExp_Explorer(shape, kind), 0
    while e.More():
        n += 1
        e.Next()
    return n


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    p = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, p)
    return float(p.Mass())


def _inside(solid, point) -> bool:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    c = BRepClass3d_SolidClassifier(solid, gp_Pnt(*map(float, point)), 1e-9)
    return c.State() == TopAbs_IN


def _a_corner(shape) -> tuple[float, float, float]:
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(TopExp_Explorer(shape, TopAbs_VERTEX).Current()))
    return p.X(), p.Y(), p.Z()


def _shell(xyz: np.ndarray, f: np.ndarray):
    """One closed piece of welded triangles as an OpenCASCADE shell of planar faces sharing their edges, built straight
    from the mesh (BRepBuilderAPI_MakeShapeOnMesh): linear in the triangles, where sewing them is not."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeShapeOnMesh
    from OCP.gp import gp_Pnt
    from OCP.Poly import Poly_Triangle, Poly_Triangulation
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Shell

    used, local = np.unique(f, return_inverse=True)
    mesh = Poly_Triangulation(len(used), len(f), False)
    for i, p in enumerate(xyz[used].tolist(), start=1):
        mesh.SetNode(i, gp_Pnt(*p))
    for i, (a, b, c) in enumerate((local.reshape(f.shape) + 1).tolist(), start=1):
        mesh.SetTriangle(i, Poly_Triangle(a, b, c))
    mk = BRepBuilderAPI_MakeShapeOnMesh(mesh)
    mk.Build()
    if not mk.IsDone():
        raise RuntimeError("OpenCASCADE could not build faces from the triangles")
    shell, b = TopoDS_Shell(), BRep_Builder()
    b.MakeShell(shell)
    e = TopExp_Explorer(mk.Shape(), TopAbs_FACE)
    while e.More():
        b.Add(shell, e.Current())
        e.Next()
    shell.Closed(True)
    return shell


def build_solid(xyz: np.ndarray, f: np.ndarray, out: Path) -> dict:
    """The OpenCASCADE solid the closed surface bounds, written to `out`: {"bodies", "cavities", "faces",
    "volume_m3", "seconds"}. Raises when no sound solid comes of it."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepTools import BRepTools
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS_Compound

    started = time.time()
    comp = pieces(xyz, f)[0]
    shells = [_shell(xyz, f[comp == k]) for k in np.unique(comp)]
    # each shell alone as the solid it bounds, outward
    alone = []
    for sh in shells:
        sol = ShapeFix_Solid().SolidFromShell(sh)
        alone.append((sol, abs(_volume(sol))))
    order = sorted(range(len(alone)), key=lambda i: -alone[i][1])
    # how deep each shell sits: the bigger solids that hold one of its corners (the last one is the closest)
    holder: dict[int, int | None] = {}
    depth: dict[int, int] = {}
    for rank, i in enumerate(order):
        p = _a_corner(alone[i][0])
        inside = [j for j in order[:rank] if _inside(alone[j][0], p)]
        depth[i] = len(inside)
        holder[i] = inside[-1] if inside else None
    bodies = [i for i in order if depth[i] % 2 == 0]
    cavities = {i: [j for j in order if depth[j] % 2 == 1 and holder[j] == i] for i in bodies}
    solids = []
    for i in bodies:
        if cavities[i]:
            ms = BRepBuilderAPI_MakeSolid(shells[i])
            for j in cavities[i]:
                ms.Add(shells[j])
            fx = ShapeFix_Solid(ms.Solid())
            fx.Perform()
            sol = fx.Solid()
        else:
            sol = alone[i][0]
        u = ShapeUpgrade_UnifySameDomain(sol, True, True, False)
        u.Build()
        solids.append(u.Shape())
    if len(solids) == 1:
        shape = solids[0]
    else:
        comp = TopoDS_Compound()
        b = BRep_Builder()
        b.MakeCompound(comp)
        for s in solids:
            b.Add(comp, s)
        shape = comp
    if not BRepCheck_Analyzer(shape).IsValid():
        raise RuntimeError("the solid made from the triangles is not valid")
    vol = _volume(shape)
    if not BRepTools.Write_s(shape, str(out)):
        raise RuntimeError("the solid could not be written")
    return {"bodies": len(bodies), "cavities": sum(len(c) for c in cavities.values()),
            "faces": _count(shape, TopAbs_FACE), "volume_m3": vol, "seconds": round(time.time() - started, 2)}


# ---------------------------------------------------------------------------------------------- staging ----
def _mm3(v: float) -> str:
    return f"{v * 1e9:,.0f} mm3"


def stage(ws: Path | str) -> dict | None:
    """Stage the workspace's triangle surface as the FEA solid (see the module). None when there is nothing to do: a
    CAD solid is already staged, or there is no staged surface. A workspace staged before returns its record. The
    record: {"version", "triangles", "closed", "as_uploaded": {"open_edges", "overused_edges"}, "mended" | None,
    "wrapped" | None, "bodies", "cavities", "volume_m3", "solid": {...} | None, "solid_note", "words": [...]}.
    Never raises: a surface that cannot be read is recorded with closed False and the reason."""
    from meshpipeline.engines.fea_plan import STAGED_SOLIDS

    ws = Path(ws)
    rec_path = ws / RECORD_FILE
    if rec_path.exists():
        try:
            return json.loads(rec_path.read_text())
        except (OSError, ValueError):
            pass
    if any((ws / n).exists() for n in STAGED_SOLIDS) or not (ws / SURFACE_FILE).exists():
        return None
    rec: dict[str, Any] = {"version": VERSION, "mended": None, "wrapped": None, "solid": None, "solid_note": "",
                           "words": []}
    try:
        _stage(ws, rec)
    except Exception as exc:  # noqa: BLE001 - recorded: the run says it and goes on as far as it can
        logger.warning("triangle solid: the surface was not staged (%s)", exc, exc_info=True)
        rec["closed"] = False
        rec["error"] = f"{type(exc).__name__}: {exc}"[:300]
    try:
        rec_path.write_text(json.dumps(rec, indent=1))
    except OSError:
        logger.warning("triangle solid: the record was not written", exc_info=True)
    return rec


def _stage(ws: Path, rec: dict[str, Any]) -> None:
    from meshpipeline.cad.stl_io import write_stl_binary

    surf = ws / SURFACE_FILE
    xyz, f = weld(read_triangles(surf))
    if len(f) < 4:
        raise ValueError("the surface holds too few triangles to enclose anything")
    diag = float(np.linalg.norm(xyz.max(axis=0) - xyz.min(axis=0)))
    open_edges, over = edge_use(f)
    rec.update(triangles=int(len(f)), as_uploaded={"open_edges": open_edges, "overused_edges": over})
    words = rec["words"]
    if open_edges or over:
        mended = mend_holes(xyz, f, diag=diag) if not over else None
        if mended is not None and edge_use(mended[1]) == (0, 0):
            xyz, f, rec["mended"] = mended
            words.append(f"Your triangle file had {mended[2]['holes']} hole(s) in its surface (the largest "
                         f"{mended[2]['largest_mm']:g} mm across). I filled them so the part closes"
                         + (", each flat in the plane of its edge." if mended[2]["flat"] == mended[2]["holes"] else "."))
        else:
            own = abs(_signed_volume(xyz, f))
            xyz, f, rec["wrapped"] = wrap_closed(xyz, f)
            got = enclosed_volume(xyz, f)[0]
            rec["wrapped"]["volume_mm3"] = round(got * 1e9, 1)
            if got < WRAP_HOLDS * own:
                # the outside reached in: the wrap is a skin round the triangles, not the part they show
                raise ValueError(f"the wrap holds {_mm3(got)}, less than the {_mm3(own)} the triangles show: the "
                                 "surface is too open to wrap into the part")
            off = rec["wrapped"]["offset_mm"]
            why = " and ".join(w for w in (f"{open_edges} open edge(s)" if open_edges else "",
                                           f"{over} edge(s) shared by more than two triangles" if over else "") if w)
            words.append(f"Your triangle file does not close ({why}), so I wrapped it into a closed skin lying up to "
                         f"{off:g} mm outside the triangles. The mesh fills that skin. For the exact shape, upload a "
                         "closed file.")
        if not (ws / UPLOADED_STL).exists():
            surf.replace(ws / UPLOADED_STL)
        write_stl_binary(surf, xyz[f])
        rec["triangles"] = int(len(f))
    rec["closed"] = edge_use(f) == (0, 0)
    vol, bodies, cavities = enclosed_volume(xyz, f)
    rec.update(volume_m3=vol, bodies=bodies, cavities=cavities)
    if len(f) > MAX_SOLID_TRIANGLES:
        rec["solid_note"] = (f"{len(f):,} triangles: past {MAX_SOLID_TRIANGLES:,} no OpenCASCADE solid is built; the "
                             "mesher reads the triangles")
        return
    if not rec["closed"]:
        rec["solid_note"] = "the surface still does not close"
        return
    tmp = ws / (SOLID_FILE + ".part")
    try:
        solid = build_solid(xyz, f, tmp)
        if abs(solid["volume_m3"] - vol) > VOLUME_AGREE * abs(vol):
            raise RuntimeError(f"its volume {_mm3(solid['volume_m3'])} is not the triangles' {_mm3(vol)}")
        tmp.replace(ws / SOLID_FILE)
        rec["solid"] = solid
    except Exception as exc:  # noqa: BLE001 - the engineer reads the triangles themselves
        tmp.unlink(missing_ok=True)
        rec["solid_note"] = f"no solid was built: {exc}"[:300]
        logger.warning("triangle solid: %s", rec["solid_note"])


def reads_triangles(ws: Path | str) -> bool:
    """Whether this workspace's FEA part is a closed triangle surface staged here (the engineer reads input.stl)."""
    try:
        rec = json.loads((Path(ws) / RECORD_FILE).read_text())
    except (OSError, ValueError):
        return False
    return bool(rec.get("closed")) and (Path(ws) / SURFACE_FILE).exists()


__all__ = ["MAX_SOLID_TRIANGLES", "MEND_SHARE", "RECORD_FILE", "SOLID_FILE", "UPLOADED_STL", "VOLUME_AGREE",
           "build_solid", "edge_use", "enclosed_volume", "mend_holes", "reads_triangles", "stage", "weld"]
