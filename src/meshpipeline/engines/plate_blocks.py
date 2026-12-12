# Responsibility: PLAN-hex8 - a body that no single sweep can make of bricks, cut into SWEPT BLOCKS THAT SHARE A FACE
# NODE FOR NODE: an L-bracket drilled in both legs, a U-channel, a block with a drilled boss on its side. One block
# (the base) is swept along its own direction; every other block meets the base on one flat face and is swept along a
# direction that lies in that face. The base's grid on the shared face IS the other block's layers and section
# lines, so the two meshes meet node for node and the whole body is bricks.
# Boundaries: millimetres; the sections are laid out by engines/plate_sweep._flat_rows (rows and rings), the bricks
# by engines/plate_sweep.sweep. Returns None whenever any step does not fit - the caller's own next mesh is made
# (engines/model_build: bricks where it sweeps and tetrahedra round the rest, said). Never raises.
"""How it is done (docs/RULES.md PLAN-hex8).

1. THE CUT. The body is cut on the plane of one of its own flat faces (and, when one piece still does not sweep,
   that piece once more). A cut is kept when every piece is a prism stack along some direction (engines/plate_prism).
   The BASE is a piece that meets every other piece (a SIDE BLOCK) on a cut plane.
2. THE SHARED GRID. A side block's sweep direction t lies in its shared face; s is the face's other direction. The
   base is laid out first with a grid line on the side block's extent along t and s and on each of its levels (a
   step line of the base's section, or a layer of the base's sweep), its nodes on the shared face held where the
   grid puts them. The base's grid planes across t are the side block's layers; those across s are its section
   lines. The side block's nodes on the shared face are held too.
3. THE CHECK. The blocks' nodes are joined where they coincide. The mesh is kept only when no face of a brick lying
   on a cut plane is left open inside the body (a crack), and the bricks' volume is the body's.
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from meshpipeline.engines import plate_prism as pp
from meshpipeline.engines import plate_ring_grid as _rg
from meshpipeline.engines import plate_sweep as ps

logger = logging.getLogger(__name__)

RULE = "PLAN-hex8"
#: the bricks' volume is the body's within this share (round holes are facets: 0.5% on a coarse 5 mm T plate)
VOLUME_TOL = 0.015
#: planes tried for a cut (largest faces first), cuts in a row, blocks, and whole cuts laid out, at most
PLANE_TRIES = 10
CUT_DEPTH = 2
MAX_BLOCKS = 8
LAYOUT_TRIES = 4


#: PLAN-hex11 (dev, 11 Dec, job 583b58ed, bosses on two sides at "hex mesh, 5 mm"): THE SIZE THE BLOCKS FIT AT. The
#: rings and rows are laid out in whole elements, so a coarse size can leave no room for a ring beside an edge or a
#: step ("a hole stands in a corner of the section") while a size a step finer fits - and the part was given a mesh of
#: bricks, tetrahedra and pyramids with 7 shape limits past instead of the all-brick mesh it has at 4 mm. A layout
#: refused FOR ITS SIZE is tried again at these shares of the size asked (never a finer one than the caller's floor);
#: the caller says the size built. A body refused for its shape is not tried again.
RULE_FITTED = "PLAN-hex11"
FITTED_STEPS = (0.8, 0.65, 0.5)
FITTED_WORDS = "at {asked:g} mm its rows and rings do not fit round the part's holes and steps"


class _No(Exception):
    """This body is not cut into blocks this way (why in the message)."""


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


def _extent(shape) -> tuple[np.ndarray, np.ndarray]:
    """The shape's own extent, from its vertices: its bounding box is padded by the shape's tolerance (1e-4 mm on a
    part staged in metres and scaled back - enough to read one edge as two lines of the grid)."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    pts = []
    ex = TopExp_Explorer(shape, TopAbs_VERTEX)
    while ex.More():
        p = BRep_Tool.Pnt_s(TopoDS.Vertex_s(ex.Current()))
        pts.append([p.X(), p.Y(), p.Z()])
        ex.Next()
    if len(pts) < 2:
        return pp.bbox(shape)
    arr = np.array(pts, float)
    return arr.min(axis=0), arr.max(axis=0)


def _corners(shape) -> np.ndarray:
    lo, hi = _extent(shape)
    return np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])], float)


def _planes(solid, tol: float) -> list[tuple[np.ndarray, float]]:
    """The planes of the body's flat faces that pass through it (not its outermost ones), largest face first."""
    c = _corners(solid)
    out: list[tuple[np.ndarray, float]] = []
    for _a, pl in sorted(((pp.area(f), pp._plane(f)) for f in pp.faces_of(solid)), key=lambda t: -t[0]):
        if pl is None:
            continue
        n = _unit(pl[1])
        if n[int(np.argmax(np.abs(n)))] < 0:
            n = -n
        w = float(np.asarray(pl[0], float) @ n)
        along = c @ n
        if w - along.min() < 10 * tol or along.max() - w < 10 * tol:
            continue
        if any(abs(float(n @ m)) > 1 - 1e-9 and abs(w - v) < tol for m, v in out):
            continue
        out.append((n, w))
        if len(out) >= PLANE_TRIES:
            break
    return out


def _split(solid, n: np.ndarray, w: float) -> list:
    """The solid pieces of the body on the two sides of the plane X . n = w."""
    e1, e2 = pp._axis_frame(n)
    c = _corners(solid)
    uv = np.c_[c @ e1, c @ e2]
    along = c @ n
    m = 0.1 * float(np.linalg.norm(c.max(axis=0) - c.min(axis=0))) + 1.0
    out = []
    for lo, hi in ((float(along.min()) - m, w), (w, float(along.max()) + m)):
        got = pp._common(solid, pp._box(np.zeros(3), n, e1, uv.min(axis=0) - m, uv.max(axis=0) + m, lo, hi))
        if got is not None:
            out += [s for s in pp.solids_of(got) if pp.volume(s) > 1e-9]
    return out


def _sweeps(piece) -> bool:
    try:
        return bool(pp.read(piece, fill_cross_holes=False).sweepable)
    except Exception:  # noqa: BLE001 - no reading: it does not sweep
        return False


def _cut_sets(solid, tol: float, depth: int = CUT_DEPTH):
    """Yields (pieces, planes): cuts of the body on its own faces' planes after which every piece sweeps."""
    whole = pp.volume(solid)
    for n, w in _planes(solid, tol):
        try:
            parts = _split(solid, n, w)
        except Exception:  # noqa: BLE001, S112 - this plane does not cut it: the next
            continue
        if len(parts) < 2 or len(parts) > MAX_BLOCKS:
            continue
        if abs(sum(pp.volume(p) for p in parts) - whole) > 1e-6 * whole:
            continue
        ok = [_sweeps(p) for p in parts]
        if all(ok):
            yield parts, [(n, w)]
        elif depth > 1 and ok.count(False) == 1:
            bad = parts[ok.index(False)]
            rest = [p for p, good in zip(parts, ok, strict=True) if good]
            for more, planes in _cut_sets(bad, tol, depth - 1):
                if len(rest) + len(more) <= MAX_BLOCKS:
                    yield rest + more, [(n, w), *planes]


def _shared(base, side, planes, tol: float) -> tuple[np.ndarray, float]:
    """The cut plane the side block meets the base on; raises _No."""
    cb, cs = _corners(base), _corners(side)
    for n, w in planes:
        b, s = cb @ n, cs @ n
        above = abs(s.min() - w) < tol and abs(b.max() - w) < tol
        below = abs(s.max() - w) < tol and abs(b.min() - w) < tol
        if not (above or below):
            continue
        e1, e2 = pp._axis_frame(n)
        if all(float((cs @ e).min()) < float((cb @ e).max()) - tol
               and float((cb @ e).min()) < float((cs @ e).max()) - tol for e in (e1, e2)):
            return n, w
    raise _No("a block does not meet the base on a cut plane")


def _laid(pr: pp.Prism, work: Path, size_mm: float, meet: dict) -> ps.Flat:
    work.mkdir(parents=True, exist_ok=True)
    lev = pr.levels[0]
    pp.write_cells(pr, work / "cells.brep", level=lev)
    flat = ps._flat_rows(pr, work, size_mm, lev, meet=meet)
    ps._cells_by_point(pr, flat)
    if (flat.cell < 0).any():
        raise _No("an element of a block's section lies in no cell")
    return flat


def _section_lines(flat: ps.Flat, direction: np.ndarray) -> np.ndarray:
    """The section's grid lines across `direction`, as X . direction."""
    rec = flat.applied["rows_and_rings"]
    p0, a, b = (np.array(rec["frame"][k], float) for k in ("p0", "a", "b"))
    for e, lines in ((a, rec["lines"][0]), (b, rec["lines"][1])):
        c = float(direction @ e)
        if abs(abs(c) - 1.0) < 1e-6:
            return np.sort(c * (float(p0 @ e) + np.asarray(lines, float)))
    raise _No("a side block does not run along the base's rows")


def _layers(pr: pp.Prism, size_mm: float, min_layers: int, hard: list[float], tol: float) -> list[float]:
    """Where the base's layers lie (from its origin, along its axis): a layer on every level in `hard`."""
    n = ps.layer_counts(pr, size_mm, None, min_layers)
    out: list[float] = []
    for s, k in zip(pr.slabs, n, strict=True):
        cuts = [s.lo]
        for h in sorted(hard):
            if s.lo + tol < h < s.hi - tol and h - cuts[-1] > tol:
                cuts.append(float(h))
        cuts.append(s.hi)
        if len(cuts) == 2:
            pts = np.linspace(s.lo, s.hi, max(k, 1) + 1)
        else:
            pts = np.concatenate([np.linspace(a, b, max(1, _rg.whole((b - a) / size_mm)) + 1)[:-1]
                                  for a, b in zip(cuts[:-1], cuts[1:], strict=True)] + [np.array([s.hi])])
        for x in pts:
            if not out or x - out[-1] > tol:
                out.append(float(x))
    return out


def _joined(blocks: list[ps.Swept], tol: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    """The blocks as one mesh: nodes nearer than `tol` are one. Returns (xyz, hexa, penta, nodes joined)."""
    from scipy.spatial import cKDTree

    xyz = np.zeros((0, 3))
    hexa, penta = [], []
    joined = 0
    for sw in blocks:
        ids = np.arange(len(xyz), len(xyz) + len(sw.xyz))
        new = np.ones(len(sw.xyz), bool)
        if len(xyz):
            dist, at = cKDTree(xyz).query(sw.xyz, distance_upper_bound=tol)
            hit = np.isfinite(dist)
            ids[hit] = at[hit]
            new = ~hit
            joined += int(hit.sum())
        ids[new] = len(xyz) + np.arange(int(new.sum()))
        xyz = np.vstack([xyz, sw.xyz[new]])
        if len(sw.hexa):
            hexa.append(ids[sw.hexa])
        if len(sw.penta):
            penta.append(ids[sw.penta])
    return (xyz, np.vstack(hexa) if hexa else np.zeros((0, 8), int),
            np.vstack(penta) if penta else np.zeros((0, 6), int), joined)


def _cracks(solid, xyz: np.ndarray, hexa: np.ndarray, penta: np.ndarray, planes, tol: float) -> int:
    """The open brick faces that lie on a cut plane INSIDE the body: each one is a crack between two blocks."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN

    from meshpipeline.engines.plate_fallback import free_faces

    kinds = {k: v for k, v in (("CHEXA", hexa), ("CPENTA", penta)) if len(v)}
    n_open = 0
    for f in free_faces(kinds):
        p = xyz[list(f)]
        if not any(np.all(np.abs(p @ n - w) < tol) for n, w in planes):
            continue
        mid = p.mean(axis=0)
        if BRepClass3d_SolidClassifier(solid, gp_Pnt(*[float(x) for x in mid]), tol).State() == TopAbs_IN:
            n_open += 1
    return n_open


def _side_axis(side, n: np.ndarray, frame: list[np.ndarray]) -> pp.Prism:
    """The side block's reading along a direction that lies in its shared face; raises _No."""
    first = pp.read(side, fill_cross_holes=False)
    if first.sweepable and abs(float(first.axis @ n)) < 1e-6:
        return first
    for t in frame:
        if abs(float(t @ n)) > 1e-6:
            continue
        got = pp.read(side, fill_cross_holes=False, axis=t)
        if got.sweepable:
            return got
    raise _No("a side block is swept along no direction of its shared face")


def _build(solid, base, sides: list, planes, work: Path, size_mm: float, min_layers: int) -> tuple[ps.Swept, dict]:
    pr_a = pp.read(base, fill_cross_holes=False)
    if not pr_a.sweepable:
        raise _No("the base does not sweep")
    d = pr_a.axis
    lo, hi = _extent(solid)
    diag = float(np.linalg.norm(hi - lo))
    tol = 1e-6 * diag + 1e-9
    off_a = float(pr_a.origin @ d)
    plans = []
    hard: list[tuple[np.ndarray, float]] = []
    levels: list[float] = []
    frozen: list[tuple[np.ndarray, np.ndarray]] = []
    for side in sides:
        n, w = _shared(base, side, planes, 1e-5 * diag)
        pr_b = _side_axis(side, n, [d, pr_a.e1, pr_a.e2])
        t = pr_b.axis
        s = _unit(np.cross(n, t))
        c = _corners(side)
        for x, own in ((t, [float(pr_b.origin @ t) + float(z) for z in pr_b.levels]), (s, [])):
            vals = [float((c @ x).min()), float((c @ x).max()), *own]
            along = float(x @ d)
            if abs(abs(along) - 1.0) < 1e-6:
                levels += [float(np.sign(along)) * v - off_a for v in vals]
            elif abs(along) < 1e-6:
                hard += [(x, v) for v in vals]
            else:
                raise _No("a side block runs slanted to the base")
        blo, bhi = _extent(side)
        frozen.append((blo - tol, bhi + tol))
        face = c - np.outer(c @ n - w, n)                 # the side block's box, flattened onto the shared plane
        plans.append({"side": side, "pr": pr_b, "t": t, "s": s,
                      "face": (face.min(axis=0) - tol, face.max(axis=0) + tol)})
    lay_a = _layers(pr_a, size_mm, min_layers, levels, tol)
    flat_a = _laid(pr_a, work / "base", size_mm, {"hard": hard, "frozen": frozen})
    blocks = [ps.sweep(pr_a, flat_a, size_mm, min_layers, layers_at=lay_a)]
    axes = [[round(float(x), 6) for x in d]]

    def grid_across(x: np.ndarray) -> np.ndarray:
        """The base's grid planes across x, as X . x."""
        along = float(x @ d)
        if abs(abs(along) - 1.0) < 1e-6:
            return np.sort(float(np.sign(along)) * (off_a + np.asarray(lay_a, float)))
        return _section_lines(flat_a, x)

    for k, p in enumerate(plans):
        pr_b, t, s = p["pr"], p["t"], p["s"]
        layers = grid_across(t) - float(pr_b.origin @ t)
        flat = _laid(pr_b, work / f"side_{k + 1}", size_mm,
                     {"lines": [(s, [float(x) for x in grid_across(s)])], "frozen": [p["face"]]})
        sw = ps.sweep(pr_b, flat, size_mm, 1, layers_at=[float(x) for x in layers])
        if not len(sw.hexa) + len(sw.penta):
            raise _No(f"side block {k + 1} has no hexahedron")
        want = pp.volume(p["side"])
        if abs(ps.volume(sw) / want - 1.0) > 2 * VOLUME_TOL:
            raise _No(f"side block {k + 1}: its hexahedra are {100 * (ps.volume(sw) / want - 1.0):+.1f}% off its volume")
        blocks.append(sw)
        axes.append([round(float(x), 6) for x in pr_b.axis])
    xyz, hexa, penta, joined = _joined(blocks, 1e-5 * diag)
    whole = ps.Swept(xyz=xyz, hexa=hexa, penta=penta, layers=[n for b in blocks for n in b.layers])
    vol, cad = ps.volume(whole), pp.volume(solid)
    if abs(vol / cad - 1.0) > VOLUME_TOL:
        raise _No(f"the hexahedra are {100 * (vol / cad - 1.0):+.2f}% off the body's volume")
    open_ = _cracks(solid, xyz, hexa, penta, planes, 1e-5 * diag)
    if open_:
        raise _No(f"{open_} hexahedron face(s) between two blocks are not shared")
    rec = {"rule": RULE, "blocks": len(blocks), "axes": axes, "nodes_joined": int(joined),
           "mesh_volume_mm3": round(float(vol), 3), "cad_volume_mm3": round(float(cad), 3),
           "bricks_per_block": [int(len(b.hexa) + len(b.penta)) for b in blocks],
           "cut_planes": [[*(round(float(x), 6) for x in n), round(float(w), 6)] for n, w in planes]}
    whole.notes.append(f"The body is cut into {len(blocks)} swept blocks that share their faces node for node "
                       f"({joined} nodes joined): {len(hexa)} hexahedra and {len(penta)} wedges ({RULE}).")
    return whole, rec


def mesh(solid, work: Path | str, *, size_mm: float, min_layers: int = ps.MIN_LAYERS) -> tuple[ps.Swept, dict] | None:
    """The body as swept blocks sharing their faces; None when it is not cut this way (why in `mesh.last_why` and
    the log). Never raises."""
    work = Path(work)
    why: list[str] = []
    mesh.last_why = why                 # type: ignore[attr-defined]  # (for the record)
    try:
        lo, hi = _extent(solid)
        tol = 1e-6 * float(np.linalg.norm(hi - lo)) + 1e-9
        tried = 0
        for pieces, planes in _cut_sets(solid, tol):
            if tried >= LAYOUT_TRIES:
                break
            tried += 1
            order = sorted(range(len(pieces)), key=lambda i: -pp.volume(pieces[i]))
            for b in order[:2]:
                sides = [p for i, p in enumerate(pieces) if i != b]
                try:
                    return _build(solid, pieces[b], sides, planes, work / f"cut_{tried}_{b}", float(size_mm),
                                  int(min_layers))
                except Exception as exc:  # noqa: BLE001 - not this way: the next base, the next cut
                    why.append(f"cut {tried}, base {b + 1} of {len(pieces)}: {type(exc).__name__}: {str(exc)[:140]}")
        if not tried:
            why.append("no cut on one of the body's own flat faces leaves pieces that each sweep")
    except Exception as exc:  # noqa: BLE001 - never raises: the caller's own mesh is made
        why.append(f"{type(exc).__name__}: {str(exc)[:160]}")
    logger.info("plate blocks: not cut into swept blocks (%s)", "; ".join(why))
    return None


def size_refused(why) -> bool:
    """PLAN-hex11: whether a body was refused for the layout at this element size (plate_ring_grid.NoLayout: a finer
    size may fit) and not only for its shape."""
    return any("NoLayout" in str(w) for w in why or ())


def mesh_fitted(solid, work: Path | str, *, size_mm: float, min_layers: int = ps.MIN_LAYERS,
                floor_mm: float = 0.0) -> tuple[ps.Swept, dict, float] | None:
    """PLAN-hex11: `mesh` at the size asked, else - when it was refused for its size - at the first of FITTED_STEPS
    that fits and is not under `floor_mm`. Returns (the bricks, the record, the size built); the record of a finer
    build holds "size_fitted" {rule, asked_mm, built_mm, why (plain words)}. None when no
    size fits (why in `mesh.last_why`: the first try's). Never raises."""
    work = Path(work)
    got = mesh(solid, work, size_mm=size_mm, min_layers=min_layers)
    if got is not None:
        return got[0], got[1], float(size_mm)
    first = list(getattr(mesh, "last_why", []) or [])
    try:
        if size_refused(first):
            for share in FITTED_STEPS:
                size = float(size_mm) * share
                if size < float(floor_mm) - 1e-9:
                    break
                got = mesh(solid, work / f"fitted_{int(round(100 * share))}", size_mm=size, min_layers=min_layers)
                if got is not None:
                    # (our own reasons go to the log: the record is read by the user)
                    logger.warning("plate blocks: cut into swept blocks at %.3g mm, not the %.3g mm asked (%s): %s",
                                   size, float(size_mm), RULE_FITTED, "; ".join(first[:4]))
                    got[1]["size_fitted"] = {"rule": RULE_FITTED, "asked_mm": float(size_mm),
                                             "built_mm": round(size, 4),
                                             "why": FITTED_WORDS.format(asked=float(size_mm))}
                    return got[0], got[1], size
    except Exception as exc:  # noqa: BLE001 - never raises: the caller's own mesh is made
        logger.warning("plate blocks: no finer size tried (%s)", type(exc).__name__)
    mesh.last_why = first                 # type: ignore[attr-defined]
    return None


__all__ = ["FITTED_STEPS", "RULE", "RULE_FITTED", "mesh", "mesh_fitted", "size_refused"]
