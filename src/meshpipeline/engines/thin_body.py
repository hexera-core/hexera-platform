# Responsibility: An external body's THIN PARTS get cells of their own size (docs/RULES.md CFDREQ-43, CFDREQ-44): find, on the staged wall, the regions thinner than a few wall cells (a wing, a fin, a blade, a strut, a trailing edge), give each its own refinement - about CELLS_ACROSS cells across its own local thickness - and, when the one-job cell limit binds, give up cells where the part is thickest first.
# Owns: the regions, their levels, what they cost, how they are held to the cell limit and the plain words said about it; the plan's record beside the case (FILE).
# Boundaries: measurement and planning only - each engine writes its own refinement from the plan (snappyHexMesh: searchableBox refinementRegions; cfMesh: objectRefinements boxes). It reads the shared thickness probe (cad/thin_features); it knows no part names and no part classes. A size the user typed wins (the caller does not ask for a plan then).
# Collaborates with: engines/snappy/snappy_runner.render_snappy_case, engines/cfmesh/cfmesh_runner.render_cfmesh_case (the callers), cad/thin_features (measure_from_triangles, real_thickness, _cluster_boxes).
"""THIN PARTS OF AN EXTERNAL BODY, MESHED AT THEIR OWN SIZE.

The wall cell of an external body is chosen from its area, its length and the cell budget. None of
those sees a wing a few millimetres thick: a 1.3 m flying wing came out with 36 mm wall cells, about
25 along the body, the wings stair-stepped and up to 63 mm off the CAD. Making the WHOLE wall as fine
as the thinnest part needs spends the budget on the thick parts too, so the refinement is local:

  * the probe (cad/thin_features) reads every wall triangle's local thickness: the distance to the
    facing surface across it, made real (both faces agree; faces lying on each other are no thickness);
  * the triangles thinner than CELLS_ACROSS wall cells are grouped into compact regions (the same
    clusters the internal plan's thin boxes use), and each region is sized from ITS OWN thickness - the
    area-weighted REGION_PERCENTILE of its readings - for about CELLS_ACROSS cells across it;
  * a knife edge (a trailing edge closing to nothing) never sizes a region: its own reading goes to zero,
    and it lies under the region's percentile, so the region is sized on the wedge it closes and the edge
    is meshed at that region's cells, inside its box (CFDREQ-44); no region goes past MAX_LEVEL_BUMP;
  * the regions are priced (their boxes at their cells, and the wall faces' layers in them) and held to
    the cells left under the one-job limit: a level is given up where the part is THICKEST first, the
    thinnest last; a region that gets not even one level is dropped, the thickest first.
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

RULE_REGIONS = "CFDREQ-43"
RULE_EDGES = "CFDREQ-44"
#: cells a thin region gets across its own local thickness
CELLS_ACROSS = 4.0
#: the reading a region is sized on: this area-weighted percentile of its faces' thickness (a wedge thins to
#: its edge - its thinnest reading is the edge, not the part)
REGION_PERCENTILE = 25.0
#: the most levels a region is refined past the wall (each halves the cell: 16 times finer at 4)
MAX_LEVEL_BUMP = 4
#: each box reaches this share of a wall cell past its faces
PAD_FRAC = 0.6
#: grouping grid: this many wall cells (cad/thin_features._cluster_boxes, as the internal plan groups them)
BIN_CELLS = 3.0
#: the most regions (boxes) one plan writes
MAX_REGIONS = 64
#: the plan's record beside the case
FILE = "thin_regions.json"


@dataclass
class Region:
    lo: list
    hi: list
    thickness_m: float
    need: int                 # levels past the wall for CELLS_ACROSS across
    bump: int                 # levels given (0 = dropped)
    area_m2: float
    volume_m3: float

    def cell_m(self, wall_cell: float) -> float:
        return wall_cell / 2.0 ** self.bump

    def cost(self, wall_cell: float, n_layers: int, bump: int | None = None) -> float:
        b = self.bump if bump is None else bump
        if b <= 0:
            return 0.0
        h = wall_cell / 2.0 ** b
        return self.volume_m3 / h ** 3 + max(0, int(n_layers)) * self.area_m2 / h ** 2


@dataclass
class ThinPlan:
    wall_cell: float
    regions: list[Region] = field(default_factory=list)
    budget: float = 0.0
    n_layers: int = 0
    knife_triangles: int = 0

    @property
    def kept(self) -> list[Region]:
        return [r for r in self.regions if r.bump > 0]

    @property
    def cells(self) -> float:
        return sum(r.cost(self.wall_cell, self.n_layers) for r in self.regions)

    @property
    def full_cells(self) -> float:
        return sum(r.cost(self.wall_cell, self.n_layers, r.need) for r in self.regions)

    @property
    def held(self) -> bool:
        return any(r.bump < r.need for r in self.regions)

    def thinnest(self) -> Region | None:
        return min(self.regions, key=lambda r: r.thickness_m) if self.regions else None

    def across_at_thinnest(self) -> float | None:
        r = self.thinnest()
        return None if r is None else r.thickness_m / (self.wall_cell / 2.0 ** max(0, r.bump))

    def note(self, *, base_cells: float | None = None, limit: float | None = None) -> str:
        """The plain line: what the thin parts got, and - when the cell limit held them - what the full rule needs."""
        r = self.thinnest()
        if r is None:
            return ""
        got = self.across_at_thinnest() or 0.0
        head = (f"the thin parts of your model (down to about {r.thickness_m * 1e3:.3g} mm thick) are meshed with "
                f"finer cells of their own, about {got:.1f} cells across the thinnest")
        if not self.held:
            return head
        full = self.full_cells + float(base_cells or 0.0)
        lim = f" one job builds ({limit / 1e6:.3g} M)" if limit else " one job builds"
        return (f"{head}, not the {CELLS_ACROSS:.0f} we aim for: that would need about {full / 1e6:.3g} M cells, "
                f"more than{lim}; the thickest of them gave up cells first")

    def record(self) -> dict:
        return {"rule": RULE_REGIONS, "edges_rule": RULE_EDGES, "wall_cell_m": self.wall_cell,
                "cells_across_asked": CELLS_ACROSS, "regions": len(self.regions), "kept": len(self.kept),
                "held": self.held, "cells": int(self.cells), "full_cells": int(self.full_cells),
                "budget": int(self.budget), "knife_triangles": int(self.knife_triangles),
                "thinnest_mm": round(min(r.thickness_m for r in self.regions) * 1e3, 4) if self.regions else None,
                "across_at_thinnest": round(self.across_at_thinnest() or 0.0, 2) if self.regions else None,
                "levels": sorted({r.bump for r in self.regions})}

    def write(self, workspace, **extra) -> None:
        try:
            (Path(workspace) / FILE).write_text(json.dumps({**self.record(), **extra}, indent=1, default=str))
        except OSError:
            logger.warning("thin regions: the record could not be written", exc_info=True)


def sizes_typed(ask) -> bool:
    """A cell size the user typed (overall, smallest, largest, at the walls, in a place, on a part): theirs wins."""
    if ask is None:
        return False
    return bool(getattr(ask, "global_m", None) or getattr(ask, "min_m", None) or getattr(ask, "max_m", None)
                or getattr(ask, "wall_m", None) or getattr(ask, "local", None)
                or getattr(ask, "region_levels", None))


_PROBE: dict = {}


def _probe(T: np.ndarray, key):
    """(real thickness, knife edge) per triangle; kept per surface for the passes of one run."""
    if key is not None and key in _PROBE:
        return _PROBE[key]
    from meshpipeline.cad.thin_features import measure_from_triangles, real_thickness
    f = measure_from_triangles(T)
    if not f.measured:
        out = None
    else:
        t, coincident = real_thickness(T, f)
        t = np.where(coincident, np.inf, t)
        out = (t, np.asarray(f.sharp, dtype=bool))
    if key is not None:
        _PROBE.clear()
        _PROBE[key] = out
    return out


def _key(path) -> tuple | None:
    try:
        st = Path(path).stat()
        return (str(path), st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def plan(tris, *, wall_cell: float, budget_cells: float, n_layers: int = 0, key=None) -> ThinPlan | None:
    """The thin regions of the wall `tris` (metres) for a wall meshed at `wall_cell`, held to `budget_cells`
    (the cells left under the one-job limit). None when no part of the wall is thinner than CELLS_ACROSS wall
    cells, or the probe could not run: the plan is then exactly what it was."""
    try:
        wall_cell = float(wall_cell)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(wall_cell) and wall_cell > 0.0):
        return None
    T = np.asarray(tris, dtype=float)
    if T.ndim != 3 or len(T) < 4:
        return None
    probe = _probe(T, key)
    if probe is None:
        return None
    t, sharp = probe
    area = 0.5 * np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1)
    thin = np.isfinite(t) & (t < CELLS_ACROSS * wall_cell)
    # every thin face takes part: the probe's "sharp" also marks both faces of a plate thinner than its own
    # facets are wide, so it cannot be left out. A knife edge is held by the region's percentile instead - its
    # zero reading lies under it - and by the level cap
    sizing = thin
    if not bool(sizing.any()):
        return None
    from meshpipeline.cad.thin_features import _cluster_boxes
    idx_thin = np.flatnonzero(thin)
    # at most MAX_REGIONS boxes: every refinement region is tested against every cell the mesher refines, so a long
    # trailing edge in thousands of small boxes would cost more time than its cells; the grouping grid is made
    # coarser until the regions are few enough (each box then holds a little more of the space round the part)
    bin_m = BIN_CELLS * wall_cell
    groups = _cluster_boxes(T[idx_thin], bin_m)
    while len(groups) > MAX_REGIONS:
        bin_m *= 1.5
        groups = _cluster_boxes(T[idx_thin], bin_m)
    pad = PAD_FRAC * wall_cell
    regions: list[Region] = []
    for g in groups:
        ids = idx_thin[g]
        s = ids[sizing[ids]]
        if not len(s):
            continue                         # a knife edge alone: it closes a region, it sizes none
        tt, aa = t[s], area[s]
        o = np.argsort(tt)
        cum = np.cumsum(aa[o])
        tk = float(tt[o][min(int(np.searchsorted(cum, REGION_PERCENTILE / 100.0 * cum[-1])), len(o) - 1)])
        if not tk > 0.0:
            continue
        need = int(math.ceil(math.log2(max(wall_cell * CELLS_ACROSS / tk, 1.0)) - 1e-9))
        need = max(1, min(MAX_LEVEL_BUMP, need))
        v = T[ids].reshape(-1, 3)
        lo, hi = v.min(axis=0) - pad, v.max(axis=0) + pad
        regions.append(Region(lo=lo.tolist(), hi=hi.tolist(), thickness_m=tk, need=need, bump=need,
                              area_m2=float(area[ids].sum()), volume_m3=float(np.prod(np.maximum(hi - lo, 0.0)))))
    if not regions:
        return None
    p = ThinPlan(wall_cell=wall_cell, regions=regions, budget=max(0.0, float(budget_cells)),
                 n_layers=int(n_layers), knife_triangles=int((thin & sharp).sum()))
    _hold(p)
    logger.info("thin regions (%s): %d region(s), thinnest %.4g m, levels %s, about %d cells (full rule %d, "
                "budget %d)", RULE_REGIONS, len(regions), min(r.thickness_m for r in regions), sorted({r.bump for r in regions}),
                int(p.cells), int(p.full_cells), int(p.budget))
    return p


def _hold(p: ThinPlan) -> None:
    """Held to the budget: one level at a time off the THICKEST region still refined (a region at no level is
    dropped), until the plan fits or nothing is left."""
    total = p.cells
    while total > p.budget:
        live = [r for r in p.regions if r.bump > 0]
        if not live:
            break
        r = max(live, key=lambda x: (x.thickness_m, x.cost(p.wall_cell, p.n_layers)))
        before = r.cost(p.wall_cell, p.n_layers)
        r.bump -= 1
        total += r.cost(p.wall_cell, p.n_layers) - before


def snappy_regions(p: ThinPlan, *, wall_level: int, max_level: int, prefix: str) -> tuple[str, str]:
    """snappyHexMesh's geometry and refinementRegions entries for the kept regions (searchableBox, mode inside)."""
    def vf(x) -> str:
        return f"({float(x[0]):.6g} {float(x[1]):.6g} {float(x[2]):.6g})"
    geom = refine = ""
    for k, r in enumerate(p.kept):
        lvl = min(int(max_level), int(wall_level) + int(r.bump))
        geom += f" {prefix}{k} {{ type searchableBox; min {vf(r.lo)}; max {vf(r.hi)}; }}"
        refine += f" {prefix}{k} {{ mode inside; levels ((1e15 {lvl})); }}"
    return geom, refine


def cfmesh_boxes(p: ThinPlan, *, max_cell: float) -> list[dict]:
    """cfMesh objectRefinements boxes for the kept regions, each cell nudged up onto its octree level (cfMesh
    refines a cell while it is larger than the size asked: an exact max_cell / 2^n would go one level finer)."""
    from meshpipeline.engines.cfmesh.cfmesh_runner import octree_cell
    out = []
    for k, r in enumerate(p.kept):
        cs = octree_cell(max_cell, r.cell_m(p.wall_cell)) * 1.001
        out.append({"name": f"thin{k}", "type": "box", "cellSize": cs,
                    "centre": [0.5 * (r.lo[i] + r.hi[i]) for i in range(3)],
                    "lengthX": r.hi[0] - r.lo[0], "lengthY": r.hi[1] - r.lo[1], "lengthZ": r.hi[2] - r.lo[2]})
    return out


def for_stl(path, *, wall_cell: float, budget_cells: float, n_layers: int = 0) -> ThinPlan | None:
    """plan() on a staged STL (degenerate facets dropped, as the probe's other readers stage it). Never raises."""
    try:
        from meshpipeline.cad.thin_features import staged_triangles
        return plan(staged_triangles(path), wall_cell=wall_cell, budget_cells=budget_cells, n_layers=n_layers,
                    key=_key(path))
    except Exception:  # noqa: BLE001 - a measurement is an improvement, never a failure
        logger.warning("thin regions: not planned", exc_info=True)
        return None


def typed_words(ask, wall_cell: float, path) -> str:
    """A size the user typed wins: when it leaves thin parts with under CELLS_ACROSS cells across, said once."""
    p = for_stl(path, wall_cell=wall_cell, budget_cells=float("inf"))
    if p is None:
        return ""
    r = p.thinnest()
    if r is None:
        return ""
    return (f"with the cell sizes you gave, the thin parts of your model (down to about {r.thickness_m * 1e3:.3g} mm "
            f"thick) get about {r.thickness_m / wall_cell:.1f} cells across; give a smaller size there if you want "
            "them followed more closely")


__all__ = ["CELLS_ACROSS", "FILE", "RULE_EDGES", "RULE_REGIONS", "Region", "ThinPlan", "cfmesh_boxes", "for_stl",
           "plan", "sizes_typed", "snappy_regions", "typed_words"]
