# Responsibility: Render the PRODUCT's own external snappyHexMesh case for a surface at a chosen cell budget, so a part and its simplified package can be meshed exactly as a run would - the measurement behind the CFD cost gate (docs/simplification/CFD-NOTES.md).
# Boundaries: devtools only; renders dictionaries with the product's functions and runs nothing itself (the case runs in the mesh image: run_case.sh). Nothing in src imports it.
# Collaborates with: cad/analysis.py (analyze_surface, recommend_refinement), engines/snappy/snappy_runner.py (prepare_surface, render_snappy_case).
"""THE COST GATE'S QUESTION: does a package's relative cell change, meshed small with the product's level structure,
predict the change at the run's real budget? If it does, the gate is two small meshes; if not, it is two full ones.

    python devtools/simplify/cfd_gate.py --stl part__orig.stl --out cases/part__orig --budgets 500000,2000000,8000000

Each budget gets its own case directory (`<out>__<budget>`) with the product's blockMeshDict, snappyHexMeshDict and
surfaceFeatureExtractDict, and `gate.json`: the surface analysis, the refinement the product recommends at that budget
and the render's own cell estimates. The external box is fixed by the part's bounding box (upstream 2 L, downstream
5 L, 2 L across), the same for every budget and for the original and its package."""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path


def box(analysis: dict) -> tuple[list[float], list[float]]:
    lo, hi = list(analysis["bbox_min"]), list(analysis["bbox_max"])
    L = float(analysis["L"])
    dmin = [lo[0] - 2 * L, lo[1] - 2 * L, lo[2] - 2 * L]
    dmax = [hi[0] + 5 * L, hi[1] + 2 * L, hi[2] + 2 * L]
    return dmin, dmax


def metres(path: Path):
    """The surface as the product's analysis takes it: a PreparedSurface that states its coordinates are metres (the
    cost-gate STLs are written in metres: cfd_harness --scale 1e-3)."""
    import uuid

    from meshpipeline.cad.prepared_surface import PreparedSurface
    from meshpipeline.contracts.coordinate_state import from_source_file
    from meshpipeline.contracts.geometry_units import (
        GeometryInterpretation,
        LengthUnit,
        ResolutionBasis,
        scale_to_metres,
    )
    interp = GeometryInterpretation(interpretation_id=str(uuid.uuid4()), owner_id="cfd-gate",
                                    geometry_source_id=str(uuid.uuid4()), unit=LengthUnit.metre,
                                    scale_to_metres=scale_to_metres(LengthUnit.metre),
                                    basis=ResolutionBasis.user_confirmed)
    return PreparedSurface(path=Path(path), source_id=interp.geometry_source_id,
                           interpretation_id=interp.interpretation_id, consumed=from_source_file(interp))


def render(stl: Path, out: Path, budget: int, *, feature_offset: int = 0) -> dict:
    """The product's case for `stl` at `budget`. `feature_offset` > 0 is the MESH-LEVEL simplification: the run's
    strategy asks for a feature level that many below the one the product recommends (render_snappy_case honours a
    strategy's feature_level downwards, never under the surface level) - the geometry untouched."""
    from meshpipeline.cad.analysis import analyze_surface, recommend_refinement
    from meshpipeline.engines.snappy import snappy_runner as R
    ws = Path(f"{out}__{budget}" + (f"__f{feature_offset}" if feature_offset else ""))
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)
    shutil.copy(stl, ws / "input.stl")
    analysis = analyze_surface(metres(ws / "input.stl"))
    rec = recommend_refinement(analysis, max_cells=budget)
    dmin, dmax = box(analysis)
    prep = R.prepare_surface(ws, geometry_file="input.stl", domain_min=dmin, domain_max=dmax, wall_patch="body",
                             farfield_patch="farfield", feature_angle=150)
    strategy: dict = {"max_cells": budget}
    if feature_offset:
        strategy["feature_level"] = max(0, int(rec["feature_level"]) - int(feature_offset))
    summary = R.render_snappy_case(ws, surface_name=prep["surface_name"], feature_file=prep["feature_file"],
                                   analysis=analysis, recommendation=rec, domain_min=dmin, domain_max=dmax,
                                   strategy=strategy)
    keep = ("diag", "L", "surface_area", "min_feature", "bbox_min", "bbox_max")
    record = {"stl": str(stl), "budget": budget, "feature_offset": feature_offset,
              "analysis": {k: analysis.get(k) for k in keep},
              "recommendation": rec, "summary": {k: v for k, v in summary.items() if isinstance(v, (int, float, str))}}
    (ws / "gate.json").write_text(json.dumps(record, indent=1, default=str))
    return record


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--stl", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--budgets", default="500000,2000000,8000000")
    ap.add_argument("--feature-offset", type=int, default=0, help="mesh-level simplification: feature level - N")
    a = ap.parse_args()
    for b in (int(x) for x in a.budgets.split(",")):
        r = render(a.stl, a.out, b, feature_offset=a.feature_offset)
        rec = r["recommendation"]
        print(json.dumps({"case": f"{a.out}__{b}", "surface_level": rec.get("surface_level"),
                          "feature_level": rec.get("feature_level"), "base_cell": rec.get("base_cell"),
                          "est": r["summary"].get("final_estimate") or r["summary"].get("castellated_estimate")}))


if __name__ == "__main__":
    main()
