# Responsibility: Verify the CAD check cannot be passed by coarseness (VER-20): a mesh farther from a thin part than the part is thick, or whose wall stands off the CAD by more than half a percent of the body's size, is a concern said in one plain sentence, though every cell-relative measure passes; a mesh on the CAD still passes.
# Boundaries: engines/cad_fidelity.py on synthetic external workspaces (a metre CAD, a boundary written as foamToVTK writes one); no mesher runs.
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

pv = pytest.importorskip("pyvista")

from meshpipeline.engines import cad_fidelity as F  # noqa: E402

ROLES = [{"name": "body", "type": "wall"}, {"name": "farfield", "type": "farfield"}]


def _ws(tmp_path: Path, cad_bounds, mesh_bounds, *, level=2) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    pv.Box(bounds=cad_bounds, level=8).triangulate().save(str(ws / "input.stl"))
    body = pv.Box(bounds=mesh_bounds, level=level, quads=True).compute_normals(
        cell_normals=True, point_normals=False, auto_orient_normals=True).flip_faces()
    far = pv.Box(bounds=(-5, 6, -5, 5.5, -5, 5.5), level=2, quads=True).extract_surface(algorithm="dataset_surface")
    d = ws / "VTK" / "case_0" / "boundary"
    d.mkdir(parents=True)
    body.extract_surface(algorithm="dataset_surface").save(str(d / "body.vtp"))
    far.save(str(d / "farfield.vtp"))
    (ws / "mesh_manifest.json").write_text(json.dumps(
        {"flow_topology": "external", "patch_types": {"body": "wall", "farfield": "patch"}, "quality": {}}))
    return ws


def test_a_coarse_mesh_that_misses_a_thin_part_is_a_concern_in_plain_words(tmp_path):
    # a 10 mm plate meshed as a 60 mm slab of 0.25 m cells: 25 mm off - a tenth of a cell, so every cell measure
    # passes, but the mesh is farther from the CAD than the part is thick
    ws = _ws(tmp_path, (0, 1, 0, 0.5, 0, 0.01), (0, 1, 0, 0.5, -0.025, 0.035))
    rec = F.measure(ws, intake_patches=ROLES, flow="external")
    assert rec["verdicts"]["mesh_to_cad"] == F.PASS and rec["verdicts"]["cad_to_mesh"] == F.PASS
    body = rec["surface"]["body"]
    assert body["rule"] == F.BODY_RULE
    assert body["cad_to_mesh"]["thin_missed_share"] > 0.5
    assert body["thin_worst_m"] == pytest.approx(0.025, rel=0.05)
    assert body["thin_worst_thickness_m"] == pytest.approx(0.01, rel=0.05)
    # VER-21: where it is, and the wall cell against the thinnest 5% of the CAD - for the reviewer
    assert len(body["thin_worst_at"]) == 3 and -0.03 < body["thin_worst_at"][2] < 0.04
    assert body["wall_cell_m"] > 0.05 and body["cad_thin5_m"] == pytest.approx(0.01, rel=0.05)
    assert rec["verdicts"]["follows_body"] == F.CONCERN
    said = F.concerns(rec)
    assert "The mesh does not follow thin parts of your CAD: up to 25 mm away where the part is about 10 mm thick." \
        in said


def test_a_wall_standing_off_a_chunky_body_by_more_than_half_a_percent_of_it_is_a_concern(tmp_path):
    # a 1 m block meshed 12 mm proud on every side with 0.25 m cells: under a cell, but 1% of the body's diagonal
    ws = _ws(tmp_path, (0, 1, 0, 0.5, 0, 0.5), (-0.012, 1.012, -0.012, 0.512, -0.012, 0.512))
    rec = F.measure(ws, intake_patches=ROLES, flow="external")
    assert rec["verdicts"]["mesh_to_cad"] == F.PASS and rec["verdicts"]["cad_to_mesh"] == F.PASS
    body = rec["surface"]["body"]
    assert body["mesh_to_cad"]["size_missed_share"] > 0.9
    assert body["cad_to_mesh"]["thin_missed_share"] == 0
    assert rec["verdicts"]["follows_body"] == F.CONCERN
    said = " ".join(F.concerns(rec))
    assert "does not follow your CAD closely" in said and "half a percent of your part's size" in said


def test_a_mesh_on_a_thin_part_passes(tmp_path):
    ws = _ws(tmp_path, (0, 1, 0, 0.5, 0, 0.01), (0, 1, 0, 0.5, 0, 0.01))
    rec = F.measure(ws, intake_patches=ROLES, flow="external")
    assert rec["verdicts"]["follows_body"] == F.PASS
    assert rec["surface"]["body"]["cad_to_mesh"]["body_missed_share"] == 0
    assert np.isfinite(rec["surface"]["body"]["size_limit_m"])
    assert rec["verdict"] == F.PASS, rec
