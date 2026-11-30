# Responsibility: Verify CFDREQ-45: on an external body the cfMesh builder's own wall cell and background cell may be finer than the product's rule, never more than EXTERNAL_SIZE_FLOOR_MULTIPLE times coarser; a size or a count the user typed wins; one plain sentence is said when the floor acts.
# Boundaries: cfmesh_runner.external_size_floor on plain numbers; configure_mesh on a staged cube (no mesher runs).
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from meshpipeline.engines.cfmesh import cfmesh_runner as R


def test_a_builder_wall_far_coarser_than_the_rule_is_held_to_the_floor():
    # the site's aircraft: the builder asked 35 mm wall cells where the rule gives about 1.6 mm
    out, said = R.external_size_floor(None, {"wall_cell": 0.035}, rule_wall=0.0016, largest_extent=13.0)
    assert out["wall_cell"] == pytest.approx(R.EXTERNAL_SIZE_FLOOR_MULTIPLE * 0.0016)
    assert said == ("The cells on your model are 6.4 mm, not the 35 mm first planned: that is the coarsest our "
                    "sizing rule allows for a model this size")


def test_a_builder_wall_finer_than_the_floor_stands_and_nothing_is_said():
    for w in (0.0005, 0.0016, 0.006):
        out, said = R.external_size_floor(None, {"wall_cell": w}, rule_wall=0.0016, largest_extent=13.0)
        assert out["wall_cell"] == w and said == ""
    out, said = R.external_size_floor(None, {"n_layers": 3}, rule_wall=0.0016, largest_extent=13.0)
    assert out == {"n_layers": 3} and said == ""


def test_a_coarse_background_is_held_to_the_floor_too():
    out, said = R.external_size_floor(None, {"max_cell_factor": 4}, rule_wall=0.0016, largest_extent=13.0)
    assert out["max_cell_factor"] == pytest.approx(R.BACKGROUND_FACTOR / R.EXTERNAL_SIZE_FLOOR_MULTIPLE)
    assert said == ("The cells far from it are 1.3 m, not 3.25 m: that is the coarsest our sizing rule allows for a "
                    "model this size")
    out, said = R.external_size_floor(None, {"max_cell_factor": 60}, rule_wall=0.0016, largest_extent=13.0)
    assert out["max_cell_factor"] == 60 and said == ""


def test_a_size_or_a_count_the_user_typed_wins():
    typed = SimpleNamespace(global_m=None, min_m=None, max_m=None, wall_m=0.04, local=None, region_levels=None,
                            user_budget=lambda: False)
    counted = SimpleNamespace(global_m=None, min_m=None, max_m=None, wall_m=None, local=None, region_levels=None,
                              user_budget=lambda: True)
    for ask in (typed, counted):
        s = {"wall_cell": 0.04, "max_cell_factor": 4}
        out, said = R.external_size_floor(ask, s, rule_wall=0.0016, largest_extent=13.0)
        assert out == s and said == ""


def test_configure_holds_the_builder_and_tells_the_user(tmp_path, monkeypatch):
    pytest.importorskip("OCP.STEPControl")
    from tests._geometry_support import materialized
    from tests.unit.cad.test_surface_family_metres import _cube_stl

    from meshpipeline.cad.staging import prepare_surface
    from meshpipeline.contracts.geometry_units import LengthUnit

    monkeypatch.setattr(R, "_to_fms", lambda ws, angle, bashrc: "geom.fms")
    geom = materialized(tmp_path / "stl", unit=LengthUnit.metre, filename="body.stl")
    _cube_stl(Path(geom.local_path), 1.0)
    ws = tmp_path / "cf"
    surface = prepare_surface(geom, ws / "input.stl", engine="cfmesh")
    out = R.configure_mesh(ws, geometry_file="input.stl", surface=surface, strategy={"wall_cell": 0.5},
                           wall_patch="body", contract_patches=[{"name": "body", "type": "wall"}],
                           args={}, cell_budget=8_000_000)
    assert out.get("success"), out
    rule = R.external_wall_cell(6.0, 8_000_000, 0, 1.0)
    assert out["wall_cell_size"] <= R.EXTERNAL_SIZE_FLOOR_MULTIPLE * rule * 1.0001
    assert "Tell the user, in these words: The cells on your model are" in out["next"]
    assert out["size_floor_note"].endswith("the coarsest our sizing rule allows for a model this size")
