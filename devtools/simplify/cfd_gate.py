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
from pathlib import Path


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
    """The product's case for `stl` at `budget`, rendered as the CFD simplification check renders every case
    (engines/snappy/cfd_check_case: the standard box along +x, two lengths up and across, five down). `feature_offset`
    > 0 is the mesh-level simplification. No flow is written: the gate counts cells."""
    from meshpipeline.engines.snappy.cfd_check_case import render_check_case
    ws = Path(f"{out}__{budget}" + (f"__f{feature_offset}" if feature_offset else ""))
    rendered = render_check_case(metres(stl), ws, budget=budget, flow=(1.0, 0.0, 0.0),
                                 feature_offset=feature_offset, solve=False)
    record = {"stl": str(stl), "budget": budget, **rendered}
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
        print(json.dumps({"case": f"{a.out}__{b}", "surface_level": r.get("surface_level"),
                          "feature_level": r.get("feature_level"), "planned_cells": r.get("planned_cells")}))


if __name__ == "__main__":
    main()
