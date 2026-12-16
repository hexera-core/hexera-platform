# Responsibility: Render one case of the CFD simplification check with the product's own snappy dictionaries: a part's prepared surface in the standard test box laid along the flow, at the check's cell budget, its feature refinement relaxed when the candidate is mesh-level, and the standard test flow written on it.
# Boundaries: writes a case directory; meshes and solves nothing (engines/snappy/cfd_check_job runs it in the mesh image). The box and the flow are the check's own standard, never the run's.
# Collaborates with: cad/analysis.py (analyze_surface, recommend_refinement), engines/snappy/snappy_runner.py (prepare_surface, render_snappy_case), engines/snappy/flow_check.py (the flow setup), devtools/simplify/cfd_gate.py (the bench, which renders through this).
"""ONE CASE OF THE CHECK.

The original part and each candidate are rendered the same way, so that what differs between their meshes is the
candidate and nothing else:

- the product's own refinement (`recommend_refinement` at the check's budget, `render_snappy_case`), so the cells the
  check counts are the cells a run of that budget would make (CFD-NOTES 14 Dec: a 2M pair reads the 8M saving to
  within a point; a 0.5M pair its sign and ranking);
- the standard test box, laid along the flow: two part lengths upstream and across, five downstream - the same for
  every case of one check, fixed by the ORIGINAL part's box (a package is a little smaller; its box must not be);
- a MESH-LEVEL candidate is the original surface with the run's strategy asking for a feature level `feature_offset`
  below the recommended one (render_snappy_case honours it downwards, never under the surface level);
- the test flow (flow_check) over it: the standard laminar one, or a turbulent one at the run's Reynolds number."""
from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path

from meshpipeline.engines.snappy.flow_check import STANDARD_RE, TestFlow, write_flow_setup

#: the standard box, in part lengths: upstream and across, and downstream
UPSTREAM_L = 2.0
DOWNSTREAM_L = 5.0


def standard_box(bbox_min: Sequence[float], bbox_max: Sequence[float], length: float,
             flow: Sequence[float]) -> tuple[list[float], list[float]]:
    """The standard box around a part's box, laid along the flow: on each axis two lengths each side, and three more
    on the side the flow leaves by, in proportion to how much of the flow runs along that axis."""
    lo, hi = [], []
    for i in range(3):
        f = float(flow[i])
        lo.append(float(bbox_min[i]) - length * (UPSTREAM_L + (DOWNSTREAM_L - UPSTREAM_L) * max(0.0, -f)))
        hi.append(float(bbox_max[i]) + length * (UPSTREAM_L + (DOWNSTREAM_L - UPSTREAM_L) * max(0.0, f)))
    return lo, hi


def placed_box(box: tuple[Sequence[float], Sequence[float]], analysis: dict, budget: int,
               fraction: float) -> tuple[list[float], list[float]]:
    """`box` moved by `fraction` of a background cell along every axis: the same case with its cells falling elsewhere
    on the part, for what the mesh's placement does to the flow read from it (flow_check.verdict). The cell is the one
    the ORIGINAL part's case is rendered with, so every case of a placement is moved by the same length."""
    from meshpipeline.cad.analysis import recommend_refinement
    from meshpipeline.engines.snappy.snappy_runner import background_grid
    lo, hi = [float(v) for v in box[0]], [float(v) for v in box[1]]
    ext = [hi[i] - lo[i] for i in range(3)]
    div, _ = background_grid(ext, recommend_refinement(analysis, max_cells=int(budget))["base_cell"])
    step = [fraction * ext[i] / div[i] for i in range(3)]
    return [lo[i] + step[i] for i in range(3)], [hi[i] + step[i] for i in range(3)]


def run_level_cells(analysis: dict, run_cells: int, least: int) -> int:
    """THE CHECK IS AS FINE ON THE PART AS THE RUN: the fewest cells, from `least` up, whose plan gives the part the
    same background cell, surface level and feature level as the run's own plan of `run_cells`. What a budget buys stops
    at a few million cells on most parts, so this is `least` itself or a few times it. A coarser check is no stand-in: a
    level relaxed moves the heat sink's turbulent drag 4.2% at the 1M plan and 1.7% at the 4M one its run has
    (CFD-NOTES, 16 Dec)."""
    from meshpipeline.cad.analysis import recommend_refinement

    def levels(cells: int) -> tuple:
        rec = recommend_refinement(analysis, max_cells=cells)
        return rec["base_cell"], tuple(rec["surface_level"]), rec["feature_level"]

    own, cells = levels(int(run_cells)), int(least)
    while cells < run_cells and levels(cells) != own:
        cells *= 2
    return min(cells, int(run_cells))


def longest_axis(bbox_min: Sequence[float], bbox_max: Sequence[float]) -> tuple[float, float, float]:
    """The flow for a part whose run named none: along its longest extent."""
    ext = [float(bbox_max[i]) - float(bbox_min[i]) for i in range(3)]
    k = max(range(3), key=lambda i: ext[i])
    return tuple(1.0 if i == k else 0.0 for i in range(3))  # type: ignore[return-value]


def render_check_case(surface, workspace: Path | str, *, budget: int, flow: Sequence[float],
                      box: tuple[Sequence[float], Sequence[float]] | None = None, length_m: float | None = None,
                      feature_offset: int = 0, solve: bool = True, re: float = STANDARD_RE) -> dict:
    """Render the case for the prepared surface `surface` (a metres PreparedSurface) in `workspace`: the product's
    dictionaries at `budget`, in `box` (the check's, from its original part; the surface's own when None), and the
    test flow along `flow` at Reynolds `re` on a part of `length_m` when `solve`. Returns what was rendered: the levels, the
    box, the plan's cells."""
    from meshpipeline.cad.analysis import analyze_surface, recommend_refinement
    from meshpipeline.engines.snappy import snappy_runner as R

    ws = Path(workspace)
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)
    shutil.copy(surface.path, ws / "input.stl")
    analysis = analyze_surface(surface)
    rec = recommend_refinement(analysis, max_cells=int(budget))
    length = float(length_m if length_m is not None else analysis["L"])
    dmin, dmax = box if box is not None else standard_box(analysis["bbox_min"], analysis["bbox_max"], length, flow)
    prep = R.prepare_surface(ws, geometry_file="input.stl", domain_min=list(dmin), domain_max=list(dmax),
                             wall_patch="body", farfield_patch="farfield", feature_angle=150)
    strategy: dict = {"max_cells": int(budget)}
    if feature_offset:
        strategy["feature_level"] = max(0, int(rec["feature_level"]) - int(feature_offset))
    summary = R.render_snappy_case(ws, surface_name=prep["surface_name"], feature_file=prep["feature_file"],
                                   analysis=analysis, recommendation=rec, domain_min=list(dmin),
                                   domain_max=list(dmax), strategy=strategy)
    if solve:
        write_flow_setup(ws, TestFlow(flow=tuple(float(v) for v in flow), length_m=length, re=float(re)))  # type: ignore[arg-type]
    return {"feature_level": summary.get("feature_level"), "surface_level": rec.get("surface_level"),
            "planned_cells": summary.get("max_cells"), "box": [list(dmin), list(dmax)], "length_m": length,
            "feature_offset": int(feature_offset), "bbox": [list(analysis["bbox_min"]), list(analysis["bbox_max"])]}


__all__ = ["DOWNSTREAM_L", "UPSTREAM_L", "longest_axis", "placed_box", "render_check_case",
           "run_level_cells", "standard_box"]
