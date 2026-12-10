# Responsibility: Seed a plate's arrangement (engines/plate_prism.py: its cells on the first level) for a structured
# quad mesh before the shell mesher meshes it (engines/plate_sweep.mesh_flat): every rounded-rectangle POCKET FLOOR is
# cut into an O-grid (an inner rectangle and four bands, each four-sided, so the mesher maps them: rows along the
# pocket walls, rings round the corner fillets, a clean grid in the middle); every bolt landing in a shell's EDGE (a
# tapped hole across the plate) gets a HALF-WASHER, every bolt through the plate a WASHER: the washer's disc (to the
# washer radius) is taken out before the quad mesher meshes the plate, so it meshes round a round hole (or notch) - its
# own washer rings round it where they fit - and the disc is then filled here with rings of quads on the mesher's own
# nodes round it: rows at radii growing evenly in proportion, spokes at those nodes, the hole's rim the inner ring. The
# bolt's spider takes only that rim. A ring that would be a sliver (no room) is not made: the spider takes the rim.
# Boundaries: OpenCASCADE only; changes the Prism's cells in place (each piece keeps its cell's column); never raises
# (a cell that cannot be cut is left as it was, and said).
# Collaborates with: engines/plate_prism.py (the cells), engines/plate_sweep.py (meshes them),
# engines/model_build.py (asks for it, and picks the spider's nodes from the washers).
"""SEED THE PLATE'S CELLS: O-GRID POCKETS AND HALF-WASHERS AT EDGE BOLTS."""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import numpy as np

from meshpipeline.engines import plate_prism as pp

logger = logging.getLogger(__name__)

#: a washer's radius: this many hole diameters (the outer ring), at most this share of the room to the cell's other edges
WASHER_DIAMETERS = 1.5
WASHER_ROOM = 0.9
#: a ring no narrower than this share of the element size (a narrower one is a sliver: no washer there)
WASHER_MIN_WIDTH = 0.4
#: the filled ring: at most this many rows
WASHER_ROWS = 6
#: an O-grid's band: this many element sizes wide (at least the fillet's radius x BAND_MIN_R), at most this share of
#: the pocket's narrower side
BAND_SIZES = 1.0
BAND_MIN_R = 1.2
BAND_SHARE = 0.25


@dataclass
class EdgeWasher:
    """A washer at a bolt: its centre on the first level, the hole's and the ring's radii; `edge`: a half-washer at a
    bolt in the plate's edge (the hole's half-disc taken out), else a whole ring round a hole through the plate. `t`,
    `d_in`: the ring's frame (along the edge, into the plate); `occupied`: its cell's column."""
    centre: np.ndarray
    r_in: float
    r_out: float
    bolt: int = 0
    edge: bool = True
    t: np.ndarray | None = None
    d_in: np.ndarray | None = None
    occupied: np.ndarray | None = None
    made: dict | None = None


def _pnt(p):
    from OCP.gp import gp_Pnt

    return gp_Pnt(*map(float, p))


def _circle(c: np.ndarray, n: np.ndarray, r: float):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir

    return BRepBuilderAPI_MakeEdge(gp_Circ(gp_Ax2(_pnt(c), gp_Dir(*map(float, n))), float(r))).Edge()


def _segment(a: np.ndarray, b: np.ndarray):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge

    return BRepBuilderAPI_MakeEdge(_pnt(a), _pnt(b)).Edge()


def _edges(face) -> list:
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    out = []
    ex = TopExp_Explorer(face, TopAbs_EDGE)
    while ex.More():
        out.append(TopoDS.Edge_s(ex.Current()))
        ex.Next()
    return out


def _wires(face) -> int:
    from OCP.TopAbs import TopAbs_WIRE
    from OCP.TopExp import TopExp_Explorer

    n, ex = 0, TopExp_Explorer(face, TopAbs_WIRE)
    while ex.More():
        n += 1
        ex.Next()
    return n


def _point_on(e, t: float) -> np.ndarray:
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    a = BRepAdaptor_Curve(e)
    p = a.Value(a.FirstParameter() + t * (a.LastParameter() - a.FirstParameter()))
    return np.array([p.X(), p.Y(), p.Z()])


def _distance(shape_a, shape_b) -> float:
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    d = BRepExtrema_DistShapeShape(shape_a, shape_b)
    return float(d.Value()) if d.IsDone() else math.inf


def _vertex(p: np.ndarray):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex

    return BRepBuilderAPI_MakeVertex(_pnt(p)).Vertex()


# --------------------------------------------------------------------------------------------------------- pockets

def _rounded_rect(face) -> list[tuple[np.ndarray, float, np.ndarray]] | None:
    """A face of one wire of four lines and four fillet arcs in turn: each arc's (centre, radius, midpoint), in order
    round the wire; None for any other face."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line

    if _wires(face) != 1:
        return None
    es = _edges(face)
    if len(es) != 8:
        return None
    kinds, arcs = [], []
    for e in es:
        a = BRepAdaptor_Curve(e)
        if a.GetType() == GeomAbs_Line:
            kinds.append("L")
        elif a.GetType() == GeomAbs_Circle:
            c = a.Circle()
            lc = c.Location()
            kinds.append("C")
            arcs.append((np.array([lc.X(), lc.Y(), lc.Z()]), float(c.Radius()), _point_on(e, 0.5)))
        else:
            return None
    if kinds.count("L") != 4 or kinds.count("C") != 4:
        return None
    if any(kinds[i] == kinds[(i + 1) % 8] for i in range(8)):
        return None
    # a fillet of the pocket (its centre inside the floor), not a round the floor goes round
    if not all(pp.inside(face, c, 1e-6) for c, _r, _m in arcs):
        return None
    # in order round the pocket (by angle about its middle)
    mid = np.mean([c for c, _r, _m in arcs], axis=0)
    n = np.cross(arcs[1][0] - arcs[0][0], arcs[2][0] - arcs[0][0])
    if np.linalg.norm(n) < 1e-9:
        return None
    n /= np.linalg.norm(n)
    u = arcs[0][0] - mid
    u /= max(np.linalg.norm(u), 1e-12)
    v = np.cross(n, u)
    return sorted(arcs, key=lambda a: math.atan2(float((a[0] - mid) @ v), float((a[0] - mid) @ u)))


def _ogrid(face, size_mm: float) -> list | None:
    """The cuts that make a rounded-rectangle pocket floor an O-grid: the inner rectangle's four sides and a cut from
    each of its corners to its fillet's middle."""
    arcs = _rounded_rect(face)
    if arcs is None:
        return None
    r = max(a[1] for a in arcs)
    cs = np.array([a[0] for a in arcs])
    side = min(float(np.linalg.norm(cs[(k + 1) % 4] - cs[k])) for k in range(4)) + 2 * r
    w = max(BAND_MIN_R * r, BAND_SIZES * size_mm)
    w = min(w, BAND_SHARE * side)
    if w <= r * 1.01:
        w = r * 1.05
    if 2 * w >= 0.8 * side:
        return None
    q = []
    for c, rr, m in arcs:
        u = (m - c) / max(np.linalg.norm(m - c), 1e-12)
        q.append(c - u * math.sqrt(2.0) * (w - rr))
    cuts = [_segment(q[k], q[(k + 1) % 4]) for k in range(4)]
    cuts += [_segment(q[k], arcs[k][2]) for k in range(4)]
    return cuts


# ---------------------------------------------------------------------------------------------------- edge washers

def _nearest_dir(v, edges: list, c: np.ndarray, n: np.ndarray) -> np.ndarray:
    """The in-plane direction from c to the nearest of the edges."""
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    best, d_best = None, math.inf
    for e in edges:
        d = BRepExtrema_DistShapeShape(v, e)
        if d.IsDone() and d.Value() < d_best:
            q = d.PointOnShape2(1)
            best, d_best = np.array([q.X(), q.Y(), q.Z()]), d.Value()
    if best is None:
        return np.array([1.0, 0.0, 0.0]) - n * n[0]
    u = best - c
    u -= (u @ n) * n
    return u / max(np.linalg.norm(u), 1e-12)


def edge_washers(pr: pp.Prism, bolts: list, size_mm: float = 10.0) -> tuple[list[EdgeWasher], list]:
    """Each bolt (its number, its point, the hole's radius, "edge" | "through") as a washer on the first level: a
    half-washer where it lands on the cells' outer edge, a whole ring (in two halves) round a hole through the plate -
    the ring at WASHER_DIAMETERS hole diameters, closer where the cell's other edges are nearer. (the washers, the
    cuts)."""
    n = pr.axis / np.linalg.norm(pr.axis)
    z0 = pr.levels[0]
    out, cuts = [], []
    for k, p, r, kind in bolts:
        c = np.asarray(p, float) - n * (float((np.asarray(p, float) - pr.origin) @ n) - z0)
        v = _vertex(c)
        edge = kind == "edge"
        tol = max(0.05 * r, 1e-3)
        on = [i for i, f in enumerate(pr.cells) if _distance(v, f) < (max(1e-3 * r, 1e-4) if edge else 1.05 * r)]
        if not on:
            continue
        # the room: to every edge of those cells but the one the bolt is on (edge) or the hole's own rim (through)
        room, others = math.inf, []
        for i in on:
            for e in _edges(pr.cells[i]):
                d = _distance(v, e)
                if (edge and d > tol) or (not edge and d > r + tol):
                    room = min(room, d)
                    others.append(e)
        r_out = min(WASHER_DIAMETERS * 2 * r, WASHER_ROOM * room)
        if r_out - r < WASHER_MIN_WIDTH * size_mm or r_out < 1.3 * r:
            continue
        if any(np.linalg.norm(c - w.centre) < w.r_out + r_out for w in out):
            continue
        # the ring's frame: t along the edge (or the nearest edge), d_in across it (into the plate at an edge bolt)
        if edge:
            # into the plate: the middle of the directions round the bolt that lie in the plate
            e1 = np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0])
            e1 /= np.linalg.norm(e1)
            e2 = np.cross(n, e1)
            dirs = [math.cos(a) * e1 + math.sin(a) * e2 for a in np.linspace(0, 2 * math.pi, 72, endpoint=False)]
            ins = [u for u in dirs if any(pp.inside(pr.cells[i], c + 0.5 * (r + r_out) * u, 1e-6) for i in on)]
            # a straight edge: the plate on one side only (half the directions)
            if not ins or len(ins) > 40:
                continue
            d_in = np.sum(ins, axis=0)
            d_in /= max(np.linalg.norm(d_in), 1e-12)
            t = np.cross(n, d_in)
        else:
            t = np.cross(n, _nearest_dir(v, others, c, n))
            d_in = np.cross(n, t)
        out.append(EdgeWasher(centre=c, r_in=float(r), r_out=float(r_out), bolt=int(k), edge=edge, t=t, d_in=d_in,
                              occupied=np.array(pr.occupied[on[0]])))
        cuts.append(_circle(c, n, r_out))
    return out, cuts


# ------------------------------------------------------------------------------------------------------- the split

def _split(pr: pp.Prism, cuts: list, drops: list[tuple[np.ndarray, float]]) -> int:
    """Every cell cut by the cuts at once (shared edges stay shared); the pieces inside a drop disc taken out. Each
    piece keeps its cell's column. Returns the number of cells after."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.TopTools import TopTools_ListOfShape

    from meshpipeline.cad import midsurface as ms

    sp = BRepAlgoAPI_Splitter()
    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(ms._compound(pr.cells))
    for c in cuts:
        tools.Append(c)
    sp.SetArguments(args)
    sp.SetTools(tools)
    sp.SetNonDestructive(True)
    sp.Build()
    if not sp.IsDone():
        raise ValueError("the cells could not be cut")
    pieces = pp.faces_of(sp.Shape())
    pts = [pp.interior_point(f) for f in pieces]
    parent = []
    for p in pts:
        k = next((i for i, f in enumerate(pr.cells) if pp.inside(f, p, 1e-6)), None)
        if k is None:
            k = int(np.argmin([_distance(_vertex(p), f) for f in pr.cells]))
        parent.append(k)
    n = pr.axis / np.linalg.norm(pr.axis)
    keep = []
    for f, p, k in zip(pieces, pts, parent, strict=True):
        gone = False
        for c, r in drops:
            d = p - c
            d = d - (d @ n) * n
            if np.linalg.norm(d) < r * 0.999:
                # the whole piece in the disc (its edges' points no further than the radius)
                far = max(float(np.linalg.norm((q - c) - ((q - c) @ n) * n)) for e in _edges(f)
                          for q in (_point_on(e, a) for a in (0.0, 0.25, 0.5, 0.75, 1.0)))
                gone = far <= r * (1 + 1e-6) + 1e-6
        if not gone:
            keep.append((f, p, k))
    pr.cells = [f for f, _p, _k in keep]
    pr.cell_points = np.array([p for _f, p, _k in keep])
    pr.cell_areas = np.array([pp.area(f) for f, _p, _k in keep])
    pr.occupied = np.array([pr.occupied[k] for _f, _p, k in keep])
    return len(pr.cells)


def seed(pr: pp.Prism, *, size_mm: float, bolts: list[tuple[int, np.ndarray, float]] = ()) -> dict:
    """Seed the cells (module docstring): pockets as O-grids, half-washers at the edge bolts. Returns what was done:
    {"pockets", "washers": [EdgeWasher], "cells_before", "cells", "notes"}. Never raises."""
    got: dict = {"pockets": 0, "washers": [], "cells_before": len(pr.cells), "cells": len(pr.cells), "notes": []}
    if not pr.cells or pr.occupied is None:
        return got
    cuts: list = []
    for f in list(pr.cells):
        try:
            c = _ogrid(f, size_mm)
        except Exception:  # noqa: BLE001 - that pocket stays as it was
            c = None
        if c:
            cuts += c
            got["pockets"] += 1
    try:
        washers, wc = edge_washers(pr, list(bolts), size_mm)
    except Exception as exc:  # noqa: BLE001 - no half-washers: the spiders take the old reach
        logger.info("plate cells: no edge washers (%s)", exc)
        washers, wc = [], []
    cuts += wc
    if not cuts:
        return got
    before = ([*pr.cells], pr.cell_points, pr.cell_areas, pr.occupied)
    try:
        got["cells"] = _split(pr, cuts, [(w.centre, w.r_out) for w in washers])
        got["washers"] = washers
    except Exception as exc:  # noqa: BLE001 - the cells as they were
        pr.cells, pr.cell_points, pr.cell_areas, pr.occupied = before
        got.update(pockets=0, notes=[f"the cells could not be seeded ({type(exc).__name__}): meshed as they were"])
        return got
    if got["pockets"]:
        got["notes"].append(f"{got['pockets']} pocket floor(s) cut into an O-grid: rows along the walls, rings at the "
                            f"corner fillets")
    half = sum(w.edge for w in washers)
    if half:
        got["notes"].append(f"{half} half-washer(s) at bolts in the plate's edge")
    if len(washers) - half:
        got["notes"].append(f"{len(washers) - half} washer ring(s) round bolt holes through the plate")
    return got


# -------------------------------------------------------------------------------------------------------- the fill

def fill(pr: pp.Prism, flat, washers: list[EdgeWasher]) -> int:
    """Each washer's disc, left out of the quad mesh, filled with rings of quads on the mesher's own nodes round it
    (plate_sweep.Flat, in place): the outer ring is those nodes, the inner ring the hole's rim at the same angles, the
    rows between at radii growing in proportion (near-square quads). Each quad is of the cell beside the washer.
    Returns the washers filled; a washer whose outer ring is not found is left as the mesher left it (a hole the
    size of the washer would be wrong: it is said in flat.notes)."""
    if not washers:
        return 0
    n = pr.axis / np.linalg.norm(pr.axis)
    shift = n * (flat.level - pr.levels[0])
    x = flat.xyz
    nrm = np.cross(x[flat.quads[:, 2]] - x[flat.quads[:, 0]], x[flat.quads[:, 3]] - x[flat.quads[:, 1]]) \
        if len(flat.quads) else np.zeros((0, 3))
    up = 1.0 if (nrm @ n).sum() >= 0 else -1.0
    cell_of = {tuple(np.asarray(r, bool)): k for k, r in enumerate(pr.occupied)}
    cells, nodes = [], list(map(np.asarray, x))
    added, made = [], 0
    for w in washers:
        c = w.centre + shift
        d = x - c
        d -= np.outer(d @ n, n)
        rho = np.linalg.norm(d, axis=1)
        on = np.flatnonzero(np.abs(rho - w.r_out) < max(2e-3 * w.r_out, 1e-4))
        ang = np.arctan2(d[on] @ w.d_in, d[on] @ w.t)
        if w.edge:
            keep = ang > -1e-6
            on, ang = on[keep], np.clip(ang[keep], 0.0, math.pi)
        order = np.argsort(ang)
        on, ang = on[order], ang[order]
        if len(on) < 3:
            flat.notes.append(f"the washer at bolt {w.bolt} found no ring of the mesh round it: left open")
            continue
        span = (ang[-1] - ang[0]) if w.edge else 2 * math.pi
        dth = span / max(len(on) - (1 if w.edge else 0), 1)
        rows = int(np.clip(math.ceil(math.log(w.r_out / w.r_in) / max(dth, 1e-6) - 0.25), 1, WASHER_ROWS))
        radii = [w.r_in * (w.r_out / w.r_in) ** (j / rows) for j in range(rows)]
        ring = [list(on)]
        for rr in reversed(radii):
            row = []
            for a in ang:
                nodes.append(c + rr * (math.cos(a) * w.t + math.sin(a) * w.d_in))
                row.append(len(nodes) - 1)
            ring.append(row)
        ring = ring[::-1]                     # inner (the rim) first
        cell = cell_of.get(tuple(np.asarray(w.occupied, bool)), -1)
        m = len(on)
        for j in range(rows):
            a_, b_ = ring[j], ring[j + 1]
            for i in range(m - 1 if w.edge else m):
                i2 = (i + 1) % m
                q = [a_[i], a_[i2], b_[i2], b_[i]]
                p = np.array([nodes[v] for v in q])
                if float(np.cross(p[2] - p[0], p[3] - p[1]) @ n) * up < 0:
                    q = q[::-1]
                added.append(q)
                cells.append(cell)
        w.made = {"spokes": int(m), "rows": rows, "quads": rows * (m - 1 if w.edge else m), "rim": ring[0]}
        made += 1
    if added:
        flat.xyz = np.array(nodes, float)
        nq = len(flat.quads)
        flat.quads = np.vstack([flat.quads, np.array(added, int)])
        flat.cell = np.concatenate([flat.cell[:nq], np.array(cells, int), flat.cell[nq:]])
        flat.notes.append(f"{made} washer(s) filled with rings of quads ({len(added)} quads) on the mesh's own nodes "
                          f"round them")
    return made


__all__ = ["EdgeWasher", "edge_washers", "fill", "seed"]
