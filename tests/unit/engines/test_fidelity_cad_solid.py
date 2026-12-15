# Responsibility: VER-new7 - a solid part's mesh is held to its CAD solid, never to the staging's coarse picture of it
# (Areen's live run 2, 15 Dec: a propeller mesh on the CAD to 0.0003 mm read "12.1% larger than your CAD" and "5.6% of
# the surface more than one element away" against a 4,030-triangle picture that lost 12.1% of the blade's volume). A
# CAD surface that does not hold the solid's own volume is never judged against, and a volume reading that disagrees
# with the engineer's own is not told.
# Boundaries: a synthetic thin disc meshed with gmsh in a temporary workspace (metres, as the product stages it).
from __future__ import annotations

import json

import pytest

gmsh = pytest.importorskip("gmsh")
pytest.importorskip("OCP")

from meshpipeline.engines import cad_fidelity as CF  # noqa: E402

R, H = 0.03, 0.002


def _case(ws):
    """A thin disc: geometry.brep and .step (the staged solid), a coarse input.stl (the staging's picture: 8 chords
    round, so it holds about 10% less than the disc) and a fine quadratic mesh.msh on it."""
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("disc")
        gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, H, R)
        gmsh.model.occ.synchronize()
        gmsh.write(str(ws / "geometry.step"))
        gmsh.write(str(ws / "geometry.brep"))
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.025)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.025)
        gmsh.model.mesh.generate(2)
        gmsh.write(str(ws / "input.stl"))
        gmsh.model.mesh.clear()
        for _d, t in gmsh.model.getEntities(2):
            gmsh.model.addPhysicalGroup(2, [t], t, name=f"Face_{t}")
        gmsh.model.addPhysicalGroup(3, [1], 1)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.001)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 0.001)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.model.mesh.generate(3)
        gmsh.write(str(ws / "mesh.msh"))
    finally:
        gmsh.finalize()
    (ws / "fea_plan.json").write_text("{}")
    picture = CF.enclosed_volume(CF.read_stl(ws / "input.stl"))
    exact = CF.brep_volume(ws / "geometry.brep")
    assert picture < 0.95 * exact, (picture, exact)      # the picture itself cuts the part, as the propeller's did
    return ws


def test_a_solid_is_held_to_its_cad_solid_not_the_picture(tmp_path):
    rec = CF.measure(_case(tmp_path), intake_patches=[], manifest={})
    assert rec["cad_source"] == CF.BREP_SOURCE
    assert abs(rec["volume"]["error"]) < 0.005, rec["volume"]
    assert rec["volume"]["what"] == "solid"
    assert rec["surface"]["mesh_to_cad"]["wall_off_share"] == 0.0, rec["surface"]["mesh_to_cad"]
    assert rec["verdict"] == CF.PASS and CF.concerns(rec) == [], CF.concerns(rec)


def test_without_its_solid_the_picture_misreads_the_same_mesh(tmp_path):
    # what the product said before VER-new7: the same mesh, held to the picture, "larger than your CAD"
    ws = _case(tmp_path)
    for name in ("geometry.brep", "geometry.step"):
        (ws / name).unlink()
    rec = CF.measure(ws, intake_patches=[], manifest={})
    assert rec["cad_source"] == "the uploaded geometry (metres)"
    assert any("larger than your CAD" in s for s in CF.concerns(rec)), CF.concerns(rec)


def test_a_cad_surface_that_does_not_hold_the_solids_volume_is_not_judged_against(tmp_path, monkeypatch):
    # the solid could not be drawn (the picture is read), but its exact volume can be read: the picture is caught
    ws = _case(tmp_path)
    monkeypatch.setattr(CF, "brep_reference", lambda *_a, **_k: None)
    rec = CF.measure(ws, intake_patches=[], manifest={})
    assert rec["verdict"] == CF.UNMEASURED and rec["rule"] == CF.BREP_RULE, rec
    assert CF.concerns(rec) == []


def test_a_volume_the_engineer_read_otherwise_is_not_told(tmp_path):
    ws = _case(tmp_path)
    (ws / "quality.json").write_text(json.dumps({"fea": {"made_by": "engineer"},
                                                 "engineer": {"panel": {"volume": {"off_pct": 4.0}}}}))
    rec = CF.measure(ws, intake_patches=[], manifest={})
    assert "volume" not in rec["verdicts"] and rec["volume"]["engineer_off_pct"] == 4.0, rec["volume"]
    assert not any("volume" in s for s in CF.concerns(rec))
    # agreeing readings stand as measured
    (ws / "quality.json").write_text(json.dumps({"engineer": {"panel": {"volume": {"off_pct": 0.1}}}}))
    assert CF.measure(ws, intake_patches=[], manifest={})["verdicts"]["volume"] == CF.PASS
