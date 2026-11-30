# Responsibility: Verify CFDREQ-48's split mode: the thin bands become patches of the body surface of their own (folded back into the wall after meshing), the plain wall keeps its stack in metres, and each band patch gets a stack in metres sized on its own cells; the global first layer every reader takes stays the plain wall's.
# Boundaries: engines/thin_body and cfd_requirements over dictionary text and files on disk; snappy's render on a thin plate (no mesher runs).
from __future__ import annotations

import re

import pytest

from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines import thin_body as TB
from meshpipeline.engines.layer_census import planned_first_of

SHM = ("addLayersControls { relativeSizes false; layers { body { nSurfaceLayers 3; } body_band1 { nSurfaceLayers 3; } "
       "body_band2 { nSurfaceLayers 3; } } firstLayerThickness 0.002; expansionRatio 1.2; minThickness 0.0002; "
       "nGrow 0; }\nmeshQualityControls { minVol 1e-13; }\n")


def _ask():
    from meshpipeline.contracts import flow_conditions as FC
    from meshpipeline.engines import mesh_requirements as MR
    req = ("External flow around the car, confirmed by the user on the geometry stage. "
           + FC.sentence("air at 20 °C", "10 m/s", "functions", internal=False, wall_said=False)
           + f" The flow travels along +x. {FC.ACCEPTED_LEAD} the fluid, its speed, the wall treatment.")
    sec = CR.with_conditions(MR.section("none"), {"request_txt": req, "intake_patches": [], "purpose": "external_cfd"})
    ask = CR.Ask(MR.requirements_of(sec), "snappy")
    ask.length_m, ask.length_from = 1.3, "the body's length"
    return ask


def test_a_wall_function_ask_gets_no_band_patches_stack():
    # CFDREQ-48 amended: split, the lab's wall-function parts had their first cell at the ask on 2-43% of the wall
    assert CR.fit_band_patches(_ask(), SHM, wall_cell_m=0.006, band_cells={"body_band1": 0.003}, wall_area_m2=1.0) == SHM


def test_band_patches_get_a_stack_on_their_own_cells_and_the_plain_wall_keeps_its_own(tmp_path, monkeypatch):
    monkeypatch.setattr(CR, "band_fit_off", lambda _a: False)
    out = CR.fit_band_patches(_ask(), SHM, wall_cell_m=0.006, band_cells={"body_band1": 0.003, "body_band2": 0.0015},
                              wall_area_m2=1.0, band_areas={"body_band1": 0.2, "body_band2": 0.1})
    # band 1's 3 mm cells cannot hold the 2 mm layer (over 0.6 of them): 1.5 mm; band 2: 0.75 mm
    assert re.search(r"body_band1 \{ nSurfaceLayers 3; firstLayerThickness 0.0015; minThickness 0.00015;", out)
    assert re.search(r"body_band2 \{ nSurfaceLayers 3; firstLayerThickness 0.00075;", out)
    assert re.search(r"\bbody \{ nSurfaceLayers 3; \}", out), "the plain wall keeps the stack as planned"
    # the global keys come before the layers block: every reader still takes the plain wall's first layer
    (tmp_path / "system").mkdir()
    (tmp_path / "system" / "snappyHexMeshDict").write_text(out)
    assert planned_first_of(tmp_path) == pytest.approx(0.002)
    assert out.count("{") == out.count("}") and "relativeSizes false;" in out


def test_bands_that_hold_the_layer_keep_the_stack_as_planned():
    assert CR.fit_band_patches(_ask(), SHM, wall_cell_m=0.012, band_cells={"body_band1": 0.006},
                               wall_area_m2=1.0) == SHM


def test_snappy_splits_the_wall_into_band_patches_and_folds_them_back(tmp_path, monkeypatch):
    # class_regions False: the drivers' value whenever the layer policy did not split the wall (the usual case)
    import json

    import pyvista as pv

    from meshpipeline.cad.stl_io import read_stl_solids
    from meshpipeline.engines.snappy import snappy_runner as R
    monkeypatch.setattr(CR, "BAND_FIT_MODE", "split")
    ws = tmp_path / "attempt_1"
    (ws / "system").mkdir(parents=True)
    (ws / "constant" / "triSurface").mkdir(parents=True)
    lo, hi = (0.0, -0.3, 0.0), (0.1, 0.3, 0.003)
    pv.Box(bounds=(lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]), level=10).triangulate().save(
        str(ws / "constant" / "triSurface" / "body.stl"))
    (ws / "system" / "surfaceFeatureExtractDict").write_text(R._feature_extract_dict("body.stl", 150.0))
    ext = [h - a for a, h in zip(lo, hi, strict=True)]
    analysis = {"bbox_min": list(lo), "bbox_max": list(hi), "L": max(ext), "extent": ext,
                "surface_area": 2.0 * (ext[0] * ext[1] + ext[1] * ext[2] + ext[0] * ext[2])}
    rec = {"base_cell": 0.02, "surface_level": [3, 3], "feature_level": 4, "afford_level": 5,
           "distance_bands": [(0.04, 3), (0.12, 2)], "resolve_feature_angle": 30.0}
    R.render_snappy_case(ws, surface_name="body", feature_file="body.eMesh", analysis=analysis, recommendation=rec,
                         domain_min=[-1.0, -2.0, -2.0], domain_max=[2.0, 2.0, 2.0],
                         strategy={"n_layers": 3, "max_cells": 4_000_000}, class_regions=False)
    rec_thin = json.loads((ws / TB.FILE).read_text())
    assert rec_thin["kept"] >= 1
    solids = read_stl_solids(ws / "constant" / "triSurface" / "body.stl")
    bands = [n for n in solids if n.startswith("body_band")]
    assert "body" in solids and bands
    shm = (ws / "system" / "snappyHexMeshDict").read_text()
    for n in bands:
        assert f"{n} {{ name {n}; }}" in shm and f"{n} {{ nSurfaceLayers" in shm
    cp = (ws / "system" / "createPatchDict").read_text()
    assert "constructFrom patches" in cp and all(n in cp for n in bands)
    assert "geometricTestOnly yes" in (ws / "system" / "surfaceFeatureExtractDict").read_text()
