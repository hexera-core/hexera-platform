# Responsibility: Mesh a plate-like solid body read as a prism stack (engines/plate_prism.py) two ways from ONE
# quad mesh of its arrangement: SWEPT into layers of 8-node bricks (CHEXA; a 6-node wedge CPENTA under each
# triangle the quad mesher left), or PROJECTED as a plate shell (CQUAD4 / CTRIA3 on the plate's mid-plane, each
# element as thick as its column of material and offset to its middle). The quad mesh is the shell mesher's own
# (engines/gmsh/shell_adapter.mesh_run: its washers round holes and its rows), run on the arrangement's cells as a
# mid-surface of its own.
# Boundaries: runs gmsh in this process through the shell mesher; writes only into the work folder it is given.
# Collaborates with: engines/plate_prism.py, engines/gmsh/shell_adapter.py, engines/model_deck.py (the model the
# blocks go into), engines/plate_fallback.py (the tetrahedra where a slab is not a prism).
"""SWEEP AND PROJECT A PLATE.

Layers: each slab gets round(height / size) layers, at least 1, and every column at least MIN_LAYERS in all (the
thickest slab of a column that would have fewer is given more). A layer count is per slab, so columns side by side
share their side faces: the mesh is conformal through every slab and across them.

The plate shell: nodes on the plate's middle level; element thickness = the cell's occupied height (so the shell's
mass is the swept body's, exactly), ZOFFS = the middle of that material less the middle level, signed along the
element's own normal (Nastran ZOFFS; the CalculiX / Abaqus *SHELL SECTION OFFSET is the same in thicknesses).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from meshpipeline.engines import plate_prism as pp
from meshpipeline.engines import plate_ring_grid as _rg

#: at least this many element layers through every column of the sweep
MIN_LAYERS = 2
#: the rule the user's count through the thickness keeps (docs/RULES.md)
RULE_LAYERS = "NOTE-spec14"


@dataclass
class Flat:
    """The arrangement's quad mesh: nodes (on the level it was meshed at), quads, triangles, each element's cell."""
    xyz: np.ndarray
    quads: np.ndarray
    trias: np.ndarray
    cell: np.ndarray           # (q + r,) cell index of each element
    level: float               # the level (from the prism's origin, along its axis) the nodes lie on
    notes: list[str] = field(default_factory=list)
    applied: dict = field(default_factory=dict)


@dataclass
class Swept:
    """A swept solid block, millimetres, its own node numbering (0-based)."""
    xyz: np.ndarray
    hexa: np.ndarray           # (h, 8) CHEXA order: the lower face's 4 corners, then the upper face's
    penta: np.ndarray          # (p, 6)
    layers: list[int]
    notes: list[str] = field(default_factory=list)

    @property
    def hex_share(self) -> float:
        n = len(self.hexa) + len(self.penta)
        return len(self.hexa) / n if n else 0.0


@dataclass
class PlateShell:
    xyz: np.ndarray
    quads: np.ndarray
    trias: np.ndarray
    thickness: np.ndarray      # (q + r,)
    zoffs: np.ndarray          # (q + r,) along each element's own normal
    level: float
    notes: list[str] = field(default_factory=list)


def _record(pr: pp.Prism, size_mm: float, part: str) -> dict:
    """The record the shell mesher reads for the cells (cad/midsurface's shell.json, its keys the mesher reads):
    one mid-face per cell, its wall the cell's occupied height, all of one sheet as wide as the plate."""
    lo = np.array([np.dot(p, pr.e1) for p in pr.cell_points])
    span = float(max(np.sqrt(pr.cell_areas.sum()), np.ptp(lo) if len(lo) else 0.0, size_mm))
    mids, pairs = [], []
    for k in range(len(pr.cells)):
        t, _ = pr.column(k)
        mid, pair = f"Mid_{k + 1}", f"P{k + 1}"
        mids.append({"id": mid, "pair": pair, "body": part, "faces": [], "thickness_mm": float(size_mm), "shell": True,
                     "area_mm2": round(float(pr.cell_areas[k]), 4), "kind": "plane", "extended": []})
        pairs.append({"id": pair, "faces": [], "thickness_mm": float(size_mm), "spread": 0.0, "rays": 0, "even": True,
                      "why": "", "sheet": "S1", "size_mm": span, "width_mm": round(t, 6), "ratio": span / max(t, 1e-9),
                      "shell": True, "mids": [mid]})
    # keep_faces: every cell stays its own face in the shell mesher (it joins faces on one surface, SHMESH-150 - all
    # of a section's cells lie on one plane; each has its own heights in the sweep)
    return {"mids": mids, "pairs": pairs, "surface_faces": [m["id"] for m in mids], "source": part, "keep_faces": True,
            "bodies": [{"body": part, "verdict": "shell", "why": "a plate read as a prism stack"}]}


#: the shell mesher's requirements for the arrangement: the size, and quads held strictly (SHMESH-87c), since every
#: triangle left becomes a wedge in the sweep
QUADS = {"shell": "quads", "tria_percent_max": 0.0}


def laid_in_rows(flat: Flat) -> bool:
    """Whether this section is our own rows and rings (PLAN-hex6), also when it was made earlier and reused (a
    reused section keeps its notes, not its `applied`)."""
    return bool((flat.applied or {}).get("rows_and_rings")) or any(
        "laid out directly" in n and f"({RULE_ROWS})" in n for n in flat.notes)


def mesh_flat(pr: pp.Prism, work: Path | str, *, size_mm: float, level: float | None = None,
              part: str = "Part_1", quads: bool = True, washers: list | None = None) -> Flat:
    """The shell mesher's quad mesh of the arrangement's cells, laid on `level` (the first level when None)."""
    from meshpipeline.engines.gmsh import shell_adapter as sa

    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    lev = pr.levels[0] if level is None else float(level)
    key = (f"{size_mm:.6g}|{lev:.9g}|{len(pr.cells)}|{float(pr.cell_areas.sum()):.6f}|{quads}|{len(washers or [])}"
           f"|{RULE_ROWS}|{RULE_STEPS}|{RULE_HELD}|{_rg.RULE_COUNT}")   # (a section kept from before a rule is made again)
    kept = work / "flat.npz"
    if kept.exists():
        try:
            z = np.load(kept, allow_pickle=False)
            if str(z["key"]) == key and len(z["quads"]) + len(z["trias"]):       # (PLAN-hex5: never an empty one)
                return Flat(xyz=z["xyz"], quads=z["quads"], trias=z["trias"], cell=z["cell"], level=lev,
                            notes=[str(x) for x in z["notes"]] + ["the plate's quad mesh made earlier is reused"])
        except Exception:  # noqa: BLE001 - made again
            pass
    pp.write_cells(pr, work / "cells.brep", level=lev)
    rec = _record(pr, size_mm, part)
    (work / "cells.json").write_text(json.dumps(rec, indent=1))
    req: dict = {"sizes": {"global_mm": float(size_mm)}}
    if quads:
        req["kind"] = dict(QUADS)
    flat: Flat | None = None
    if quads and not washers:
        # PLAN-hex6: a rectangle with round holes is laid out directly - straight rows, one ring round each hole
        try:
            rows = _flat_rows(pr, work, size_mm, lev)
            _cells_by_point(pr, rows)
            if not (rows.cell < 0).any():                # (every element in a cell; a cell cut in pieces of the same
                flat = rows                              # heights may hold none - its neighbour's elements are its)
        except Exception:  # noqa: BLE001 - not a section this layout fits: the section's quad mesher below
            flat = None
    try:
        if flat is not None:
            raise _Laid
        with sa.repeatable():           # (SHMESH-new2: one input, one mesh - no choice reads the clock)
            mesh, applied = sa.mesh_run(work, mm_per_unit=1.0, requirements=req,
                                        surface=work / "cells.brep", record=rec)
        ids = {m["id"]: k for k, m in enumerate(rec["mids"])}
        cell = np.array([ids.get(m, -1) for m in mesh.mid], dtype=int)
        flat = Flat(xyz=np.asarray(mesh.xyz, float), quads=np.asarray(mesh.quads, int).reshape(-1, 4),
                    trias=np.asarray(mesh.trias, int).reshape(-1, 3), cell=cell, level=lev,
                    notes=list(mesh.notes), applied=applied if isinstance(applied, dict) else {})
        why = ("" if len(flat.quads) + len(flat.trias) else "it gave no element") or cells_lost(pr, flat)
    except _Laid:
        why = ""
    except Exception as exc:  # noqa: BLE001 - the section is meshed the plain way below
        why = f"{type(exc).__name__}: {str(exc)[:120]}"
    if why:
        # PLAN-hex5: the section is never empty, and never one that lost a cell - meshed with free quads, said
        flat = _flat_plain(pr, work, size_mm, lev, quads)
        flat.notes.append(f"The section's quad mesher made no mesh of this section's cells ({why}): it is meshed "
                          f"with free quads instead ({RULE_PLAIN}).")
        flat.applied = {"plain_section": {"rule": RULE_PLAIN, "why": why}}
    assert flat is not None
    _cells_by_point(pr, flat)
    if washers:
        # the washers' discs, left out of the mesher's plate, filled with rings of quads (engines/plate_cells)
        from meshpipeline.engines import plate_cells as pc

        pc.fill(pr, flat, list(washers))
    paired = pair_triangles(flat)
    if paired:
        flat.notes.append(f"{paired} pair(s) of triangles side by side in one cell joined into quads (each a hexahedron "
                          f"in the sweep, not two wedges)")
    np.savez(kept, key=key, xyz=flat.xyz, quads=flat.quads, trias=flat.trias, cell=flat.cell,
             notes=np.array(flat.notes, dtype=str))
    return flat


class _Laid(Exception):
    """The section is already laid out (PLAN-hex6): the quad mesher is not run."""


#: PLAN-hex6, ROWS AND ONE RING (11 Dec, Areen on the hex plates' end faces: "this still looks bad" - free quads
#: knotted between the holes' rings and the rows, and the shell mesher's washers cut off by the section's edges). A
#: section that is a rectangle with round holes / round inner faces (a blind bore's floor) is not handed to a mesher:
#: engines/plate_ring_grid lays it out - straight rows, and at each circle ONE ring of quads set into the rows, its
#: nodes on the same radial lines as the hole's, the rows bending gently to meet it; no triangle. Any other section
#: (or a circle with no room) goes on to the section's quad mesher as before.
RULE_ROWS = "PLAN-hex6"
#: PLAN-hex7, STEPS AND L SECTIONS (11 Dec, the second and third shape class: a stepped block and an L, each with
#: nothing but flat faces, came out of the free-quad mesher with knots where a plain grid belongs). The direct layout
#: takes any section whose straight edges all run along two directions at right angles: the lines between cells of
#: different heights (a step) are lines of the grid, kept straight, and a rectangle of the grid that is no part of
#: the section (the notch of an L or a T) holds no quad. Rings as PLAN-hex6, each inside its own panel.
RULE_STEPS = "PLAN-hex7"
#: a ring run out to an edge or a step line is squared off toward its block (engines/plate_ring_grid)
RULE_HELD = "PLAN-hex9"


def _is_circle(gmsh, c: int) -> bool:
    """A curve that is a circle or an arc of one: named so, or (PLAN-hex8: an edge a cut left as a trimmed curve)
    seven of its points lie at one distance from the centre its first three give."""
    ty = gmsh.model.getType(1, c)
    if ty == "Circle":
        return True
    if ty == "Line" or _is_straight(gmsh, c):
        return False
    lo, hi = gmsh.model.getParametrizationBounds(1, c)
    p = np.array([gmsh.model.getValue(1, c, [float(lo[0] + k * (hi[0] - lo[0]) / 6.0)]) for k in range(7)], float)
    u, v = p[2] - p[0], p[4] - p[0]
    n = np.cross(u, v)
    nn = float(n @ n)
    if nn < 1e-18:
        return False
    mid = p[0] + (np.cross(n, u) * float(v @ v) - np.cross(n, v) * float(u @ u)) / (2.0 * nn)
    r = np.linalg.norm(p - mid, axis=1)
    return bool(np.ptp(r) < 1e-7 * float(r.mean()) and np.abs((p - mid) @ n).max() < 1e-7 * float(r.mean()) * nn ** 0.5)


def _is_straight(gmsh, c: int) -> bool:
    """A curve that is a straight line: named so, or (PLAN-hex8: an edge a cut left as a trimmed curve) five of its
    points lie on the line through its two ends."""
    if gmsh.model.getType(1, c) == "Line":
        return True
    lo, hi = gmsh.model.getParametrizationBounds(1, c)
    p = np.array([gmsh.model.getValue(1, c, [float(lo[0] + k * (hi[0] - lo[0]) / 4.0)]) for k in range(5)], float)
    d = p[-1] - p[0]
    ln = float(np.linalg.norm(d))
    if ln < 1e-12:
        return False
    off = (p - p[0]) - np.outer((p - p[0]) @ d / ln, d / ln)
    return bool(np.abs(off).max() < 1e-7 * ln)


def _whole_circles(gmsh) -> tuple[list[tuple[np.ndarray, float, list[int]]], list[int]]:
    """Every circle of the model's curves, whole or in arcs (a CAD file often keeps a circle as two or four arcs):
    its centre from three points of each curve, the arcs of one circle added up. Returns the whole circles (centre,
    radius, their curves) and the circle curves that make up no whole circle."""
    occ = gmsh.model.occ
    circles: dict[tuple, list] = {}
    rest: list[int] = []
    for _d, c in gmsh.model.getEntities(1):
        if not _is_circle(gmsh, c):
            continue
        lo, hi = gmsh.model.getParametrizationBounds(1, c)
        p0, p1, p2 = (np.asarray(gmsh.model.getValue(1, c, [float(lo[0] + k * (hi[0] - lo[0]))]), float)
                      for k in (0.0, 1.0 / 3.0, 2.0 / 3.0))
        u, v = p1 - p0, p2 - p0
        n = np.cross(u, v)
        nn = float(n @ n)
        if nn < 1e-18:
            rest.append(int(c))
            continue
        mid = p0 + (np.cross(n, u) * float(v @ v) - np.cross(n, v) * float(u @ u)) / (2.0 * nn)
        r = float(np.linalg.norm(p0 - mid))
        got = circles.setdefault((*np.round(mid, 5), round(r, 5)), [mid, r, 0.0, []])
        got[2] += float(occ.getMass(1, c))
        got[3].append(int(c))
    whole = []
    for _k, (mid, r, ln, cs) in sorted(circles.items(), key=lambda kv: kv[0]):
        if abs(ln - 2 * np.pi * r) < 1e-4 * r:
            whole.append((mid, r, cs))
        else:
            rest.extend(cs)
    return whole, rest


def _flat_rows(pr: pp.Prism, work: Path, size_mm: float, level: float, *, meet: dict | None = None) -> Flat:
    """PLAN-hex6 / PLAN-hex7: the cells (work/cells.brep) as rows and rings when their straight edges all run along
    two directions at right angles (a rectangle, a stepped rectangle, an L, a T ...) with round holes / round inner
    faces. Raises plate_ring_grid.NoLayout when they are not.
    PLAN-hex8, `meet` (a block that meets other blocks, engines/plate_blocks), all in the model's own coordinates:
    "hard": [(direction, w)] - the line of points X with X . direction = w is a line of the grid; "lines": [(direction,
    [w, ...])] - every grid line across `direction`, given; "frozen": [(lo, hi)] - the nodes inside the box lo..hi
    stay where the grid puts them. A direction that runs along neither of the section's two is no layout."""
    import math

    meet = meet or {}

    def across(direction) -> tuple[int, float]:
        """(0, sign) when `direction` runs along the section's a, (1, sign) along its b."""
        dv = np.asarray(direction, float)
        dv = dv / np.linalg.norm(dv)
        for k, e in enumerate((a, b)):
            c = float(dv @ e)
            if abs(abs(c) - 1.0) < 1e-6:
                return k, 1.0 if c > 0 else -1.0
        raise rg.NoLayout("the block beside this one does not run along the section's rows")

    from meshpipeline.engines import plate_fallback as pf
    from meshpipeline.engines import plate_ring_grid as rg

    gmsh = pf._gmsh_start("section")
    try:
        gmsh.model.occ.importShapes(str(work / "cells.brep"))
        gmsh.model.occ.synchronize()
        whole, rest = _whole_circles(gmsh)
        if rest:
            raise rg.NoLayout("the section has an arc that is no whole circle")
        # each face's heights in the sweep (its cell's slabs): an edge between two faces of the same heights is no
        # edge of the layout - the elements either side are swept alike (a CAD face cut in quarters, say)
        shift = pr.axis * (level - pr.levels[0])
        tags = [int(s) for _d, s in gmsh.model.getEntities(2)]
        heights: dict[int, tuple] = {}
        inside, taken = pr.cell_points, pr.occupied
        if inside is None or taken is None:
            raise rg.NoLayout("the prism has no cells")
        for k in range(len(pr.cells)):
            p = [float(inside[k][i] + shift[i]) for i in range(3)]
            for s in tags:
                if s not in heights and gmsh.model.isInside(2, s, p):
                    heights[s] = tuple(bool(x) for x in taken[k])
                    break
        if len(heights) != len(tags):
            raise rg.NoLayout("a face of the section is no cell of the prism")
        group = {s: s for s in tags}

        def top(s: int) -> int:
            while group[s] != s:
                s = group[s]
            return s

        ends = []
        round_ = {int(c) for _m, _r, cs in whole for c in cs}
        for _d, c in gmsh.model.getEntities(1):
            ty = gmsh.model.getType(1, c)
            if ty == "Circle" or int(c) in round_:
                continue
            beside = [int(s) for s in gmsh.model.getAdjacencies(1, c)[0]]
            if len(beside) == 2 and heights[beside[0]] == heights[beside[1]]:
                group[top(beside[0])] = top(beside[1])
                continue
            if not _is_straight(gmsh, c):
                raise rg.NoLayout(f"the section has a curved edge that is no circle ({ty})")
            lo, hi = gmsh.model.getParametrizationBounds(1, c)
            ends.append([gmsh.model.getValue(1, c, [float(lo[0])]), gmsh.model.getValue(1, c, [float(hi[0])])])
        discs = [len({top(int(s)) for c in cs for s in gmsh.model.getAdjacencies(1, c)[0]}) > 1 for _m, _r, cs in whole]
        no = "the section's straight edges do not all run along two directions at right angles"
        if len(ends) < 4:
            raise rg.NoLayout(no)
        seg = np.asarray(ends, float)
        d = seg[:, 1] - seg[:, 0]
        ln = np.linalg.norm(d, axis=1)
        a = d[int(np.argmax(ln))]
        a = a - pr.axis * float(a @ pr.axis)
        a = a / np.linalg.norm(a)
        b = np.cross(pr.axis, a)
        p0 = seg[0, 0].copy()
        su, sv = (seg - p0) @ a, (seg - p0) @ b
        u0, u1, v0, v1 = float(su.min()), float(su.max()), float(sv.min()), float(sv.max())
        tol = 1e-6 * max(u1 - u0, v1 - v0) + 1e-9
        at_u: list[float] = []
        at_v: list[float] = []
        for k in range(len(seg)):
            if abs(sv[k, 0] - sv[k, 1]) < tol:
                at_v.append(float(sv[k, 0]))             # (it runs along u: a line v = const)
            elif abs(su[k, 0] - su[k, 1]) < tol:
                at_u.append(float(su[k, 0]))
            else:
                raise rg.NoLayout(no)

        def steps(vals: list[float], lo: float, hi: float) -> list[float]:
            out: list[float] = []
            for x in sorted(vals):
                if x - lo < tol or hi - x < tol or (out and x - out[-1] < tol):
                    continue
                out.append(x)
            return out

        must: tuple[list[float], list[float]] = ([], [])
        for direction, w in meet.get("hard") or []:
            k, sg = across(direction)
            ref = float(p0 @ (a, b)[k])
            must[k].append(sg * float(w) - ref)                   # (X . (sg e) = w  ->  X . e - p0 . e)
        hard_u, hard_v = steps(at_u, u0, u1), steps(at_v, v0, v1)
        must_u, must_v = steps(must[0], u0, u1), steps(must[1], v0, v1)
        # PLAN-hex7: which rectangles between the step lines are the section (an L's notch is not)
        us, vs = [u0, *hard_u, u1], [v0, *hard_v, v1]
        panels = np.zeros((len(us) - 1, len(vs) - 1), bool)
        for i in range(len(us) - 1):
            for j in range(len(vs) - 1):
                probes = [p0 + (us[i] + fu * (us[i + 1] - us[i])) * a + (vs[j] + fv * (vs[j + 1] - vs[j])) * b
                          for fu in (0.5, 0.2, 0.8) for fv in (0.5, 0.2, 0.8)]
                panels[i, j] = any(gmsh.model.isInside(2, s, [float(x) for x in p]) for p in probes for s in tags)
        area = float(sum(gmsh.model.occ.getMass(2, s) for s in tags))
    finally:
        if gmsh.isInitialized():
            gmsh.clear()
    holes = sum(math.pi * float(r) ** 2 for (_m, r, _cs), dk in zip(whole, discs, strict=True) if not dk)
    laid = float(sum((us[i + 1] - us[i]) * (vs[j + 1] - vs[j]) for i in range(len(us) - 1)
                     for j in range(len(vs) - 1) if panels[i, j])) - holes
    if abs(laid - area) > 1e-4 * max(area, 1e-12):
        raise rg.NoLayout("the section is no set of rectangles with round holes")
    circles = [rg.Circle(float((m - p0) @ a), float((m - p0) @ b), float(r), bool(dk))
               for (m, r, _cs), dk in zip(whole, discs, strict=True)]
    # PLAN-hex13: a hole in the middle of a round face (two circles on one centre) is that face's own bore
    bored: set[int] = set()
    for i, big in enumerate(circles):
        for j, small in enumerate(circles):
            if (i != j and big.disc and not small.disc and not big.bore and j not in bored and small.r < big.r
                    and np.hypot(big.u - small.u, big.v - small.v) < 1e-6 * big.r + 1e-9):
                circles[i] = big = rg.Circle(big.u, big.v, big.r, True, float(small.r))
                bored.add(j)
    circles = [c for j, c in enumerate(circles) if j not in bored]
    for i in range(len(circles)):
        for j in range(i + 1, len(circles)):
            if np.hypot(circles[i].u - circles[j].u, circles[i].v - circles[j].v) < circles[i].r + circles[j].r:
                raise rg.NoLayout("one round face of the section lies in another")
    given: list = [None, None]
    for direction, ws in meet.get("lines") or []:
        k, sg = across(direction)
        ref = float(p0 @ (a, b)[k])
        given[k] = [sg * float(w) - ref for w in ws]
    frozen = []
    for lo3, hi3 in meet.get("frozen") or []:
        cs = np.array([[x, y, z] for x in (lo3[0], hi3[0]) for y in (lo3[1], hi3[1]) for z in (lo3[2], hi3[2])], float)
        fu, fv = (cs - p0) @ a, (cs - p0) @ b
        frozen.append((float(fu.min()), float(fu.max()), float(fv.min()), float(fv.max())))
    uv, q, rec = rg.mesh((u0, u1, v0, v1), circles, float(size_mm), hard_u=tuple(hard_u), hard_v=tuple(hard_v),
                         panels=panels, lines_u=given[0], lines_v=given[1], frozen=tuple(frozen),
                         must_u=tuple(must_u), must_v=tuple(must_v), high=_tallest(pr, float(size_mm)))
    rec["frame"] = {"p0": [float(x) for x in p0], "a": [float(x) for x in a], "b": [float(x) for x in b]}
    xyz = p0 + uv[:, :1] * a + uv[:, 1:] * b
    notes = [f"The section is laid out directly: straight rows, and one ring of quads round each of its "
             f"{len(circles)} round hole(s), {', '.join(str(r['cells_round']) for r in rec['rings'])} elements round "
             f"({RULE_ROWS})." if circles else f"The section is laid out directly in straight rows ({RULE_ROWS})."]
    if hard_u or hard_v or not panels.all():
        notes.append(f"The rows run straight along the section's {len(hard_u) + len(hard_v)} step line(s): every "
                     f"hexahedron is on one side of every step ({RULE_STEPS}).")
    return Flat(xyz=xyz, quads=q, trias=np.zeros((0, 3), int), cell=-np.ones(len(q), int), level=level, notes=notes,
                applied={"rows_and_rings": rec})


#: PLAN-hex5, THE SWEPT SECTION IS NEVER EMPTY (11 Dec). The section's quad mesher (the shell mesher) gave no element
#: for a 100 x 20 section with two dia 14.3 bores and for the real plate's 143 x 31 section with two, at 2-4 mm; the
#: sweep was then empty and the body fell to bricks and tetrahedra (20% bricks on the real plate, whose blind bores
#: that mesh cannot sweep past). Now a section that comes back empty, or whose mesher raises, is meshed with free
#: quads (gmsh, the same cells) and swept as it is: every element a brick or a wedge. Said in the section's notes.
RULE_PLAIN = "PLAN-hex5"


def _section_rings(gmsh, pr: pp.Prism, size_mm: float) -> int:
    """PLAN-hex3 on the section: a ring of quads round every full circle of the cells that has room (a bore's rim,
    or the edge of a blind bore's floor). Returns the rings made."""
    from meshpipeline.engines import plate_fallback as pf

    occ = gmsh.model.occ
    e1, e2, origin = pr.e1, pr.e2, pr.origin
    faces = [s for _d, s in gmsh.model.getEntities(2)]
    whole = [(mid, r) for mid, r, _cs in _whole_circles(gmsh)[0]]
    plan = []
    for centre, r in whole:

        def face_at(rho: float, centre=centre) -> int:
            """The one face every point of the circle of radius rho round `centre` lies in; 0: none, or several."""
            seen = set()
            for a in np.linspace(0.0, 2 * np.pi, pf.RING_SAMPLES, endpoint=False):
                p = centre + (e1 * np.cos(a) + e2 * np.sin(a)) * rho
                hit = [s for s in faces if gmsh.model.isInside(2, s, [float(v) for v in p])]
                if len(hit) != 1:
                    return 0
                seen.add(hit[0])
            return seen.pop() if len(seen) == 1 else 0

        for k in pf.RING_WIDTHS:
            w = k * size_mm
            s = face_at(r + 0.3 * w)
            if s and face_at(r + w) == s and face_at(r + w + pf.RING_ROOM * size_mm) == s:
                plan.append((centre, r, r + w))
                break
    if not plan:
        return 0
    tools = []
    for centre, r, big in plan:
        tools.append((1, occ.addCircle(float(centre[0]), float(centre[1]), float(centre[2]), big,
                                       zAxis=[float(v) for v in pr.axis], xAxis=[float(v) for v in e1])))
        for a in pf.RING_CUTS:
            u = e1 * np.cos(np.radians(a)) + e2 * np.sin(np.radians(a))
            tools.append((1, occ.addLine(occ.addPoint(*[float(v) for v in centre + u * r]),
                                         occ.addPoint(*[float(v) for v in centre + u * big]))))
    occ.fragment([(2, s) for s in faces], tools)
    occ.synchronize()
    loose = [(1, c) for _d, c in gmsh.model.getEntities(1) if not gmsh.model.getAdjacencies(1, c)[0].size]
    if loose:
        gmsh.model.removeEntities(loose, recursive=True)
    made = 0
    for centre, r, big in plan:
        cuv = np.array([(centre - origin) @ e1, (centre - origin) @ e2])
        rows = 0
        for _d, s in gmsh.model.getEntities(2):
            b = np.array(gmsh.model.getBoundingBox(2, s))
            bc = np.array([[x, y, z] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])])
            puv = np.c_[(bc - origin) @ e1, (bc - origin) @ e2]
            if np.abs(puv - cuv).max() > big * (1 + 1e-4) + 1e-6:
                continue
            four = pf._ring_rows(gmsh, s, origin, e1, e2, cuv, r, big, size_mm)
            if four:
                gmsh.model.mesh.setTransfiniteSurface(s, cornerTags=four)
                rows += 1
        made += bool(rows)
    return made


def _flat_plain(pr: pp.Prism, work: Path, size_mm: float, level: float, quads: bool = True) -> Flat:
    """The cells (work/cells.brep) meshed with free quads by gmsh, a ring of quads round each round hole with room
    (PLAN-hex3); each element's cell is found by its middle."""
    from meshpipeline.engines import plate_fallback as pf

    gmsh = pf._gmsh_start("section")
    rings = 0
    try:
        gmsh.model.occ.importShapes(str(work / "cells.brep"))
        gmsh.model.occ.synchronize()
        try:
            rings = _section_rings(gmsh, pr, size_mm) if quads else 0
        except Exception:  # noqa: BLE001 - no rings: the cells as they are
            gmsh.clear()
            gmsh.model.add("section")
            gmsh.model.occ.importShapes(str(work / "cells.brep"))
            gmsh.model.occ.synchronize()
            rings = 0
        gmsh.option.setNumber("Mesh.MeshSizeMax", float(size_mm))
        gmsh.option.setNumber("Mesh.MeshSizeMin", float(size_mm) / 10)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 12)
        gmsh.option.setNumber("Mesh.Algorithm", 8 if quads else 6)
        gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 1)
        if quads:
            for _d, s in gmsh.model.getEntities(2):
                gmsh.model.mesh.setRecombine(2, s)
        gmsh.model.mesh.generate(2)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        index = {int(tg): i for i, tg in enumerate(tags)}
        xyz = np.asarray(coords, float).reshape(-1, 3)
        got: dict[int, list] = {2: [], 3: []}
        for _d, s in gmsh.model.getEntities(2):
            types, _et, en = gmsh.model.mesh.getElements(2, s)
            for ty, nodes in zip(types, en, strict=True):
                if int(ty) in got:
                    got[int(ty)].append(np.array([index[int(n)] for n in nodes], int).reshape(-1, int(ty) + 1))
    except Exception:
        pf._gmsh_reset()
        raise
    finally:
        if gmsh.isInitialized():
            gmsh.clear()
    q = np.vstack(got[3]) if got[3] else np.zeros((0, 4), int)
    tr = np.vstack(got[2]) if got[2] else np.zeros((0, 3), int)
    if not len(q) + len(tr):
        pf._gmsh_reset()
        raise ValueError("the section could not be meshed: no element was made")
    used = np.unique(np.concatenate([q.ravel(), tr.ravel()]))
    new = -np.ones(len(xyz), int)
    new[used] = np.arange(len(used))
    notes = [f"{rings} round hole(s) of the section have a ring of quads round them ({pf.RULE_RING})."] if rings else []
    return Flat(xyz=xyz[used], quads=new[q], trias=new[tr], cell=-np.ones(len(q) + len(tr), int), level=level,
                notes=notes)


#: two triangles are joined into a quad only when every corner of it turns between these angles (degrees)
PAIR_ANGLES = (45.0, 135.0)


def _angles(p: np.ndarray) -> np.ndarray:
    """The four corner angles (degrees) of a quad's corners p (4, 3), and NaN when it folds."""
    n = np.cross(p[2] - p[0], p[3] - p[1])
    out = []
    for i in range(4):
        a, b, c = p[i - 1], p[i], p[(i + 1) % 4]
        u, v = c - b, a - b
        if np.dot(np.cross(u, v), n) <= 0:
            return np.full(4, np.nan)
        out.append(np.degrees(np.arccos(np.clip(u @ v / (np.linalg.norm(u) * np.linalg.norm(v)), -1, 1))))
    return np.array(out)


def pair_triangles(flat: Flat) -> int:
    """Join triangles that share an edge inside one cell into quads where the quad's corners all stay inside
    PAIR_ANGLES, best-shaped pairs first. Returns how many pairs were joined."""
    nt = len(flat.trias)
    if nt < 2:
        return 0
    nq = len(flat.quads)
    tcell = flat.cell[nq:]
    edges: dict[tuple[int, int], list[int]] = {}
    for t, (a, b, c) in enumerate(flat.trias):
        for e in ((a, b), (b, c), (c, a)):
            edges.setdefault((min(e), max(e)), []).append(t)
    cands = []
    for (a, b), ts in edges.items():
        if len(ts) != 2 or tcell[ts[0]] != tcell[ts[1]] or tcell[ts[0]] < 0:
            continue
        t1, t2 = ts
        tri1 = list(flat.trias[t1])
        k = next(i for i in range(3) if {tri1[i], tri1[(i + 1) % 3]} == {a, b})
        p, q, r = tri1[k], tri1[(k + 1) % 3], tri1[(k + 2) % 3]
        s = next(int(x) for x in flat.trias[t2] if x not in (a, b))
        quad = [p, s, q, r]
        ang = _angles(flat.xyz[quad])
        if np.isnan(ang).any() or ang.min() < PAIR_ANGLES[0] or ang.max() > PAIR_ANGLES[1]:
            continue
        cands.append((float(np.abs(ang - 90).max()), t1, t2, quad))
    cands.sort(key=lambda c: c[0])
    used = np.zeros(nt, bool)
    new_q, new_c = [], []
    for _score, t1, t2, quad in cands:
        if used[t1] or used[t2]:
            continue
        used[t1] = used[t2] = True
        new_q.append(quad)
        new_c.append(int(tcell[t1]))
    if not new_q:
        return 0
    keep = ~used
    flat.quads = np.vstack([flat.quads, np.array(new_q, int)])
    flat.cell = np.concatenate([flat.cell[:nq], np.array(new_c, int), tcell[keep]])
    flat.trias = flat.trias[keep]
    return len(new_q)


#: PLAN-hex5: a section's mesh keeps the cells when every cell has an element and no more than this share of the
#: elements have their middle outside the cell they are said to be in
CELLS_OFF_SHARE = 0.02


def cells_lost(pr: pp.Prism, flat: Flat) -> str:
    """PLAN-hex5: why a section's mesh does not keep the prism's cells ("" when it does). The sweep gives every
    element its cell's own heights, so a mesh that runs across a cell's edge - a blind bore's floor meshed as part of
    the plate round it - sweeps the bore full of material. Each cell must hold an element, and each element's middle
    must lie in its cell."""
    n = len(flat.quads) + len(flat.trias)
    if not n or len(pr.cells) < 2:
        return ""
    have = np.bincount(flat.cell[flat.cell >= 0], minlength=len(pr.cells))
    empty = [k + 1 for k in range(len(pr.cells)) if not have[k]]
    if empty:
        return f"{len(empty)} of the section's {len(pr.cells)} cells got no element"
    elems = [flat.quads[i] for i in range(len(flat.quads))] + [flat.trias[i] for i in range(len(flat.trias))]
    shift = -pr.axis * (flat.level - pr.levels[0])
    tol = 1e-6 * max(pr.height, 1.0)
    off = sum(1 for e in range(n) if flat.cell[e] >= 0
              and not pp.inside(pr.cells[int(flat.cell[e])], flat.xyz[elems[e]].mean(axis=0) + shift, tol))
    if off > CELLS_OFF_SHARE * n:
        return f"{off} of its {n} elements lie across the edge of their cell"
    return ""


def _cells_by_point(pr: pp.Prism, flat: Flat) -> None:
    """Any element whose mid-face did not come back as a cell is placed by its middle point."""
    bad = np.flatnonzero(flat.cell < 0)
    if not len(bad):
        return
    elems = [flat.quads[i] for i in range(len(flat.quads))] + [flat.trias[i] for i in range(len(flat.trias))]
    shift = -pr.axis * (flat.level - pr.levels[0])
    tol = 1e-6 * max(pr.height, 1.0)
    for e in bad:
        p = flat.xyz[elems[e]].mean(axis=0) + shift
        for c, f in enumerate(pr.cells):
            if pp.inside(f, p, tol):
                flat.cell[e] = c
                break
    left = int((flat.cell < 0).sum())
    if left:
        flat.notes.append(f"{left} element(s) of the plate's quad mesh lie in no cell: left out of the sweep")


def layer_counts(pr: pp.Prism, size_mm: float, flat: Flat | None = None, min_layers: int = MIN_LAYERS) -> list[int]:
    """Layers per slab: round(height / size), at least 1; every column at least `min_layers` in all (MIN_LAYERS, or
    the elements through the thickness the user asked, NOTE-spec14 - the user's count wins over ours either way)."""
    hs = [s.hi - s.lo for s in pr.slabs]
    n = [max(1, _rg.whole(h / size_mm)) if s.prismatic else 0 for h, s in zip(hs, pr.slabs, strict=True)]
    cols = {tuple(np.flatnonzero(r)) for r in pr.occupied} if pr.occupied is not None else set()
    for _ in range(4):
        changed = False
        for col in sorted(cols):
            if col and sum(n[s] for s in col) < min_layers:
                s = max(col, key=lambda j: hs[j])
                n[s] += min_layers - sum(n[j] for j in col)
                changed = True
        if not changed:
            break
    return n


def _tallest(pr: pp.Prism, size_mm: float) -> float:
    """The tallest layer the section is swept in at this size (PLAN-hex29: a ring's cells are counted long against
    it); 0.0 when it cannot be read."""
    try:
        counts = layer_counts(pr, size_mm)
        return max((float(s.hi - s.lo) / k for s, k in zip(pr.slabs, counts, strict=True) if k > 0), default=0.0)
    except Exception:  # noqa: BLE001 - a count for a check, never the mesh
        return 0.0


def layers_through(pr: pp.Prism, size_mm: float, flat: Flat | None, min_layers: int, through: list[float],
                   near: float = 0.0) -> list[float]:
    """PLAN-hex23: every layer position of the sweep (for `sweep(layers_at=...)`) with a layer line at each height of
    `through` that lies inside a slab: the slab is cut there and each piece takes its own count (its height over the
    size, at least one), never fewer in all than the slab had (`layer_counts`: the size, and the elements through
    the thickness asked). PLAN-hex28, `near`: a height nearer than that to one of the slab's own two levels is left
    out."""
    counts = layer_counts(pr, size_mm, flat, min_layers)
    tol = 1e-7 * max(pr.height, 1.0)
    out: list[float] = []
    for s, k in zip(pr.slabs, counts, strict=True):
        marks = [s.lo, *sorted(float(g) for g in through if s.lo + 100.0 * tol < float(g) < s.hi - 100.0 * tol), s.hi]
        marks = [m for i, m in enumerate(marks) if i == 0 or m - marks[i - 1] > 100.0 * tol]
        if near > 0.0:
            # PLAN-hex28: a line nearer than `near` to a level of the slab makes no layer of its own (the layer line
            # already there is brought onto it where it is needed)
            marks = [m for i, m in enumerate(marks)
                     if i in (0, len(marks) - 1) or (m - s.lo >= near - tol and s.hi - m >= near - tol)]
        n = [max(1, _rg.whole((b - a) / size_mm)) for a, b in zip(marks, marks[1:], strict=False)]
        while sum(n) < k:
            j = max(range(len(n)), key=lambda i: (marks[i + 1] - marks[i]) / n[i])
            n[j] += 1
        for a, b, c in zip(marks, marks[1:], n, strict=False):
            out += [a + (b - a) * i / c for i in range(c)]
        out.append(s.hi)
    kept: list[float] = []
    for v in sorted(out):
        if not kept or v - kept[-1] > tol:
            kept.append(v)
    return kept


def _normals(xyz: np.ndarray, quads: np.ndarray, trias: np.ndarray) -> np.ndarray:
    nq = np.cross(xyz[quads[:, 2]] - xyz[quads[:, 0]], xyz[quads[:, 3]] - xyz[quads[:, 1]]) if len(quads) else \
        np.zeros((0, 3))
    nt = np.cross(xyz[trias[:, 1]] - xyz[trias[:, 0]], xyz[trias[:, 2]] - xyz[trias[:, 0]]) if len(trias) else \
        np.zeros((0, 3))
    return np.vstack([nq, nt])


def sweep(pr: pp.Prism, flat: Flat, size_mm: float, min_layers: int = MIN_LAYERS, *,
          layers_at: list[float] | None = None) -> Swept:
    """The swept bricks (and wedges) of every prismatic slab of every cell; at least `min_layers` through each column.
    PLAN-hex8, `layers_at`: where the layers lie (from the prism's origin, along its axis), given by the block this
    one meets - every slab's two levels among them; a slab they do not fit raises ValueError."""
    n = layer_counts(pr, size_mm, flat, min_layers)
    per: list[list[float]] = []
    if layers_at is not None:
        tol = 1e-7 * max(pr.height, 1.0)
        n = []
        for s in pr.slabs:
            pts = sorted(float(g) for g in layers_at if s.lo - tol <= float(g) <= s.hi + tol)
            if len(pts) < 2 or abs(pts[0] - s.lo) > tol or abs(pts[-1] - s.hi) > tol:
                raise ValueError("the layers given by the block beside it do not fit a slab")
            pts[0], pts[-1] = s.lo, s.hi
            per.append(pts)
            n.append(len(pts) - 1 if s.prismatic else 0)
    grid: list[float] = []
    start: list[int] = []
    for idx, (s, k) in enumerate(zip(pr.slabs, n, strict=True)):
        if not grid:
            grid.append(s.lo)
        if abs(grid[-1] - s.lo) > 1e-9:
            grid.append(s.lo)
        start.append(len(grid) - 1)
        for i in range(1, k + 1):
            grid.append(per[idx][i] if per else s.lo + (s.hi - s.lo) * i / max(k, 1))
    nq = len(flat.quads)
    up = _normals(flat.xyz, flat.quads, flat.trias) @ pr.axis
    node_id: dict[tuple[int, int], int] = {}
    xyz: list[np.ndarray] = []

    def nid(i: int, j: int) -> int:
        key = (i, j)
        got = node_id.get(key)
        if got is None:
            got = len(xyz)
            node_id[key] = got
            xyz.append(flat.xyz[i] + pr.axis * (grid[j] - flat.level))
        return got

    hexa, penta = [], []
    elems = [(flat.quads[i], i) for i in range(nq)] + [(flat.trias[i], nq + i) for i in range(len(flat.trias))]
    for conn, e in elems:
        c = int(flat.cell[e])
        if c < 0:
            continue
        conn = list(conn) if up[e] > 0 else list(conn)[::-1]
        for s, slab in enumerate(pr.slabs):
            if not (slab.prismatic and pr.occupied[c, s]):
                continue
            for layer in range(n[s]):
                j = start[s] + layer
                lower = [nid(i, j) for i in conn]
                upper = [nid(i, j + 1) for i in conn]
                (hexa if len(conn) == 4 else penta).append(lower + upper)
    sw = Swept(xyz=np.array(xyz, float).reshape(-1, 3), hexa=np.array(hexa, int).reshape(-1, 8),
               penta=np.array(penta, int).reshape(-1, 6), layers=n)
    sw.notes.append(f"swept {len(sw.hexa)} hexahedra and {len(sw.penta)} wedges in {sum(n)} layer(s) over "
                    f"{len(pr.slabs)} slab(s) (layers per slab {n})")
    return sw


#: PLAN-hex2, A SWEEP THAT IS NOT THE BODY IS NEVER DELIVERED (11 Dec). The section mesher gave an empty mesh for a
#: 100 x 20 section with two dia 14.3 bores at 2-4 mm and the build wrote "swept hexahedra" with 0 elements. A sweep
#: is kept only when it has elements and their volume is the body's within SWEEP_VOLUME_TOL (3%: the real plate's two
#: lost bores were 4.0%; a coarse 5 mm section's facets round two bores are 1.9%); otherwise the route's
#: bricks-and-tetrahedra mesh is made (engines/plate_fallback) and the record says why.
RULE_KEPT = "PLAN-hex2"
SWEEP_VOLUME_TOL = 0.03

_HEX_TETS = ((0, 1, 3, 4), (1, 2, 3, 6), (1, 4, 5, 6), (3, 4, 6, 7), (1, 3, 4, 6))
_PENTA_TETS = ((0, 1, 2, 3), (1, 2, 3, 4), (2, 3, 4, 5))


def volume(sw: Swept) -> float:
    """The swept elements' volume (each brick as five tetrahedra, each wedge as three)."""
    v = 0.0
    for conn, tets in ((sw.hexa, _HEX_TETS), (sw.penta, _PENTA_TETS)):
        if not len(conn):
            continue
        p = sw.xyz[np.asarray(conn, int)]
        for i, j, k, m in tets:
            v += float(np.abs(np.einsum("ij,ij->i", np.cross(p[:, j] - p[:, i], p[:, k] - p[:, i]),
                                        p[:, m] - p[:, i])).sum()) / 6.0
    return v


def not_the_body(pr: pp.Prism, sw: Swept) -> str:
    """Why this sweep is not delivered ("" when it is the body, PLAN-hex2)."""
    if not len(sw.hexa) and not len(sw.penta):
        return "the section's mesh came back empty"
    want = float(pr.volume_mm3) + float(pr.filled_mm3)
    if want <= 0:
        return ""
    off = volume(sw) / want - 1.0
    if abs(off) > SWEEP_VOLUME_TOL:
        return f"the swept elements' volume is {100 * off:+.1f}% off the body's"
    return ""


def plate_shell(pr: pp.Prism, flat: Flat) -> PlateShell:
    """The projected plate shell on `flat` (meshed on the plate's middle level)."""
    nq = len(flat.quads)
    ne = nq + len(flat.trias)
    nrm = _normals(flat.xyz, flat.quads, flat.trias)
    sign = np.sign(nrm @ pr.axis)
    t = np.zeros(ne)
    z = np.zeros(ne)
    cols = {c: pr.column(c) for c in {int(c) for c in flat.cell if c >= 0}}
    for e in range(ne):
        c = int(flat.cell[e])
        if c >= 0:
            t[e], z[e] = cols[c]
    zoffs = (z - flat.level) * sign
    zoffs[t <= 0] = 0.0
    return PlateShell(xyz=flat.xyz.copy(), quads=flat.quads.copy(), trias=flat.trias.copy(), thickness=t,
                      zoffs=zoffs, level=flat.level)


__all__ = ["Flat", "MIN_LAYERS", "PlateShell", "Swept", "layer_counts", "mesh_flat", "plate_shell", "sweep"]
