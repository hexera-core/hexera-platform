# Responsibility: The FEA route's tools beyond sizes, on real gmsh builds of synthetic parts: quadratic by default, the solvers' shape measures and elements through a wall, the volume meshers, the shape passes, structured faces and parts, small-feature clean-up, and an area of a built mesh reworked with the rest kept.
# Boundaries: real gmsh builds in a child process; no model, no session.
# Collaborates with: meshpipeline.engineer.routes.gmsh_fea, meshpipeline.engineer.acceptance, meshpipeline.engineer.controls, tests/unit/engineer/synthetic_parts.py.
from __future__ import annotations

import json

import pytest

pytest.importorskip("gmsh")

from tests.unit.engineer import synthetic_parts as SP  # noqa: E402

from meshpipeline.engineer import acceptance as ACC  # noqa: E402
from meshpipeline.engineer import controls as CTL  # noqa: E402
from meshpipeline.engineer.mesh_facts import MeshFacts  # noqa: E402
from meshpipeline.engineer.routes.gmsh_fea import GmshFea  # noqa: E402

SIZE = {"id": "C1", "op": "size", "where": ["all"], "size_mm": 4.0,
        "sources": {"size_mm": {"from": "derived", "how": "test"}}}


def _build(tmp_path, part, controls, bid="b1"):
    route = GmshFea(str(part), 1.0, threads=1)
    if not (tmp_path / "scene" / "scene.json").exists():
        route.scene(tmp_path)
    res = route.build(tmp_path, bid, controls)
    assert res.ok, res.error
    rows = {r.get("id"): r for r in res.applied}
    return res, rows, json.loads((tmp_path / "builds" / bid / "mesh_facts.json").read_text())


def _row(res, cid):
    return [r for r in res.applied if r.get("id") == cid]


def test_quadratic_by_default_with_the_solvers_shape_measures_and_walls(tmp_path):
    res, _rows, facts = _build(tmp_path, SP.plate_with_holes(tmp_path), [SIZE])
    assert facts["order"] == 2
    shape = facts["shape"]
    assert shape["max_aspect"] >= 1.0 and 0 < shape["min_dihedral"] < shape["max_dihedral"] < 180.0
    assert shape["max_jacobian_ratio"] >= 1.0 and shape["folded"] == 0
    assert facts["through_wall"] and min(facts["through_wall"].values()) > 0
    mesh = MeshFacts(res.facts_path, res.arrays_path)
    line = {"id": "A1", "measure": {"what": "through_wall"}, "at_least": 1}
    assert ACC.measure(line, mesh, "gmsh") == min(facts["through_wall"].values())
    assert ACC.measure({"measure": {"what": "max_aspect"}}, mesh, "gmsh") == shape["max_aspect"]


def test_volume_mesher_and_the_products_shape_passes(tmp_path):
    part = SP.plate_with_holes(tmp_path)
    res, rows, facts = _build(tmp_path, part, [SIZE, {"id": "C2", "op": "volume_mesher", "algorithm": "hxt"},
                                               {"id": "C3", "op": "optimise", "method": "mend"},
                                               {"id": "C4", "op": "elements", "kind": "tetrahedra", "order": 1}])
    assert rows["C2"]["done"] and "HXT" in rows["C2"]["note"]
    assert rows["C3"]["done"] and "worst shape" in rows["C3"]["note"]
    assert facts["order"] == 1
    # a mesher the route has no longer (fTetWild left the route, clean-out E10) is said; MMG where this machine has
    # it, or a row that says it is not here - and a mesh either way
    res, rows, _f = _build(tmp_path, part, [SIZE, {"id": "C2", "op": "volume_mesher", "algorithm": "ftetwild"},
                                            {"id": "C3", "op": "optimise", "method": "mmg"}], bid="b2")
    assert res.elements > 0 and "C3" in rows
    assert not rows["C2"]["done"] and "not a volume mesher here" in rows["C2"]["note"]


def test_structured_parts_and_faces_only_where_they_can_be(tmp_path):
    part = SP.two_blocks(tmp_path)
    res, rows, facts = _build(tmp_path, part, [SIZE, {"id": "C2", "op": "structured", "parts": ["P1"]}])
    assert rows["C2"]["done"] and "P1" in rows["C2"]["note"]
    assert facts["kinds"].get("hexahedra", 0) > 0 and facts["kinds"].get("tetrahedra", 0) > 0
    # a rework on that mixed mesh: the region tools take tetrahedra only, so the build fails with the reason and
    # nothing is meshed again behind Opus's back (clean-out E5): Opus chooses a full rebuild or another base
    rework = {"id": "C9", "op": "rework", "base": "b1", "tool": "remesh_size", "where": {"faces": ["F1"]},
              "args": {"size_mm": 2.0, "typed": True}}
    res = GmshFea(str(part), 1.0, threads=1).build(tmp_path, "b2", [SIZE, {"id": "C2", "op": "structured",
                                                                          "parts": ["P1"]}, rework])
    assert not res.ok and "could not run" in res.error and "tetrahedra only" in res.error
    assert not res.mesh_path and not (tmp_path / "builds" / "b2" / "mesh.msh").exists()
    rows = {r.get("id"): r for r in res.applied}
    assert not rows["C9"]["done"] and "tetrahedra only" in rows["C9"]["note"]
    plate = tmp_path / "plate"
    plate.mkdir()
    res, _rows, facts = _build(plate, SP.plate_with_holes(plate), [SIZE, {"id": "C2", "op": "structured",
                                                                           "parts": ["P1"]}])
    said = _row(res, "C2")
    assert said and not said[0]["done"] and "P1" in said[0]["note"]
    assert set(facts["kinds"]) == {"tetrahedra"}          # nothing it was not asked for became quadrilaterals


def test_small_features_are_read_against_the_part_size(tmp_path):
    res, rows, _f = _build(tmp_path, SP.bracket_with_holes(tmp_path),
                           [SIZE, {"id": "C2", "op": "small_features", "merge": True, "size": True}])
    note = rows["C2"]["note"]
    assert "tiny face" in note and "short edge" in note
    # done only when it changed the build (clean-out E1); a bracket with nothing that small says so
    assert rows["C2"]["done"] is (not note.startswith("not applied"))


def test_a_reworked_area_changes_and_the_rest_is_kept(tmp_path):
    part = SP.plate_with_holes(tmp_path)
    _res, _rows, base = _build(tmp_path, part, [SIZE])
    hole = min((f for f in base["through_wall"]), key=lambda f: base["faces"][f]["median"])
    rework = {"id": "C9", "op": "rework", "base": "b1", "tool": "remesh_size", "where": {"faces": [hole]},
              "args": {"size_mm": 0.8, "typed": True}}
    res, rows, got = _build(tmp_path, part, [SIZE, rework], bid="b2")
    assert rows["C9"]["done"], rows["C9"]["note"]
    assert got["faces"][hole]["median"] < 0.6 * base["faces"][hole]["median"]
    holes = [f for f in base["faces"] if f != hole and base["faces"][f] == base["faces"][hole]]
    assert sum(got["faces"][f] == base["faces"][f] for f in holes) >= 2      # the holes away from it, unchanged
    # a command changed since the base: the build fails with the reason, nothing meshed again behind Opus's back
    res = GmshFea(str(part), 1.0, threads=1).build(tmp_path, "b3", [{**SIZE, "size_mm": 5.0}, rework])
    assert not res.ok and "commands changed since b1" in res.error and "Nothing was built" in res.error


def test_the_new_commands_are_checked():
    chk = CTL.Checker(lambda r: r in ("F1", "P1"), 100.0, [], set(), {})
    def problems(c):
        return chk.review(c)[0]
    bad = [problems({"op": "volume_mesher", "algorithm": "octree"}),
           problems({"op": "rework", "base": "b1", "tool": "explode", "where": {"faces": ["F1"]}}),
           problems({"op": "rework", "base": "b1", "tool": "remesh_size", "where": {}}),
           problems({"op": "structured"})]
    assert all(bad)
    assert not problems({"op": "structured", "faces": ["F1"]})
    assert not problems({"op": "rework", "base": "b1", "tool": "improve_quality",
                         "where": {"point": [0, 0, 0], "radius_mm": 5}})


def test_every_command_gets_a_row_and_the_quality_limits_are_measured(tmp_path):
    # clean-out E2: set_quality_limits, set_domain and set_ground were set and never heard of on the FEA route
    controls = [SIZE, {"id": "C2", "op": "quality_limits", "min_quality": 0.99, "max_aspect_ratio": 1000.0,
                       "max_non_ortho": 70.0},
                {"id": "C3", "op": "domain", "sources": {}, "unit": "mm", "upstream": 100.0},
                {"id": "C4", "op": "ground", "up": "+z", "on": True},
                {"id": "C5", "op": "engine", "engine": "gmsh"}]
    res, rows, facts = _build(tmp_path, SP.plate_with_holes(tmp_path), controls)
    lim = rows["C2"]
    assert lim["measured"]["min_quality"] == facts["quality"]["min"] < 0.99
    assert lim["measured"]["max_aspect_ratio"] == facts["shape"]["max_aspect"] <= 1000.0
    assert not lim["done"] and "not met" in lim["note"] and "met" in lim["note"] and "CFD" in lim["note"]
    assert not rows["C3"]["done"] and "external CFD" in rows["C3"]["note"]
    assert not rows["C4"]["done"] and "external CFD" in rows["C4"]["note"]
    assert "C5" not in rows


def test_faces_meshed_as_one_only_when_they_touch():
    # clean-out E4: gmsh took faces with no edge in common without a word, and the row said "meshed as one"
    import gmsh

    from meshpipeline.engineer.routes import gmsh_fea as R
    gmsh.initialize(["-noenv"])
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, 10, 10, 10)
        gmsh.model.occ.synchronize()
        side = {t: {abs(e) for _d, e in gmsh.model.getBoundary([(2, t)], oriented=False)} for _d, t in
                gmsh.model.getEntities(2)}
        a = 1
        touching = next(t for t in side if t != a and side[t] & side[a])
        opposite = next(t for t in side if t != a and not side[t] & side[a])
        assert R._apart(gmsh, [a, touching]) == ""
        assert "share no edge" in R._apart(gmsh, [a, opposite])
        assert "no face F99" in R._apart(gmsh, [a, 99])
        result = {"applied": []}
        R._compounds(gmsh, [{"id": "C7", "op": "mesh_faces_as_one", "faces": [f"F{a}", f"F{opposite}"]},
                            {"id": "C8", "op": "mesh_faces_as_one", "faces": [f"F{a}", f"F{touching}"]}], result)
        rows = {r["id"]: r for r in result["applied"]}
        assert not rows["C7"]["done"] and rows["C7"]["note"].startswith("not applied")
        assert rows["C8"]["done"]
    finally:
        gmsh.finalize()


def test_small_features_that_change_nothing_are_not_done_and_say_why(tmp_path):
    # clean-out E1 (live job 0402ab09): "0 tiny face(s) meshed with a neighbour" came back done: True
    res, rows, _f = _build(tmp_path, SP.plate_with_holes(tmp_path),
                           [SIZE, {"id": "C2", "op": "small_features", "merge": True, "size": False}])
    note = rows["C2"]["note"]
    assert not rows["C2"]["done"] and note.startswith("not applied")
    assert "the narrowest face, F" in note and "0.5% of the element size" in note
    assert "set_mesh_faces_as_one" in note and "width_mm" in note
