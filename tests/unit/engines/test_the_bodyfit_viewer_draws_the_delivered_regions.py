"""The body-fitted viewer hook draws the DELIVERED regions, and something executes it.

`bodyfit_viewer` is what a customer looks at after a body-fitted delivery. Nothing ran it. The
registry test next door asserts only `get_spec(name).viewer_surface is not None` - a presence check
on the loader's return value - and `test_review_adapters.py` keyed every one of its ~52
parametrized behaviours on a three-engine tuple that did not include this one.

MEASURED: with `bodyfit_viewer` replaced by `return None` and `BodyfitReviewRenderer.open` replaced
by a raise, 731 tests passed. The first mutation means every customer sees the input skin instead
of the mesh they paid for, and the presence check still passes because the hook object is still
there. The second means every review of a body-fitted mesh dies at session open.

`VISUAL` in test_review_adapters.py now carries this engine, which kills the `open` mutation. This
file kills the viewer one, which a parametrize entry could not: it needs a drawable mesh.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # noqa: E402  tests/ for the fixture

from foam_fixtures import write_row_of_hexes  # noqa: E402
from meshpipeline.engines.bodyfit.viewer import bodyfit_viewer  # noqa: E402

#: What the chain delivers: one polyMesh per region under `constant/<region>/`.
REGIONS = ("fluid", "solid")

#: `write_row_of_hexes` writes three unit hexes in a row along x, so each region's boundary is
#: inlet (x=0, one face), outlet (x=3, one face) and wall (the twelve side faces).
EXPECTED_FACES = {"fluid/inlet": 1, "fluid/outlet": 1, "fluid/wall": 12,
                  "solid/inlet": 1, "solid/outlet": 1, "solid/wall": 12}


def _delivered(tmp_path: Path, regions=REGIONS) -> Path:
    for r in regions:
        write_row_of_hexes(tmp_path / "constant" / r / "polyMesh")
    return tmp_path


def test_a_delivered_two_region_mesh_is_drawn(tmp_path):
    out = bodyfit_viewer(_delivered(tmp_path), roles={}, units="m")
    assert out, (
        "the viewer answered nothing for a delivered two-region mesh, so the customer is shown "
        "the input skin instead of the mesh they paid for")
    assert out.get("kind") == "polymesh", out.get("kind")
    assert sorted(out.get("regions") or []) == sorted(REGIONS), out.get("regions")
    assert out.get("mesh_units") == "m", out.get("mesh_units")


def test_every_patch_is_region_prefixed_and_carries_its_faces(tmp_path):
    """Region-prefixed because two regions each have an `inlet`, and a payload that merged them
    would draw one patch over the other."""
    out = bodyfit_viewer(_delivered(tmp_path), roles={}, units="m")
    got = {p["name"]: p for p in out.get("patches") or []}
    assert set(got) == set(EXPECTED_FACES), sorted(got)
    for name, faces in EXPECTED_FACES.items():
        assert got[name]["face_count"] == faces, (name, got[name]["face_count"])
        assert got[name]["area_m2"] > 0.0, name


def test_every_drawn_patch_actually_carries_geometry(tmp_path):
    """A payload that names patches and draws nothing is the failure a face count cannot see."""
    out = bodyfit_viewer(_delivered(tmp_path), roles={}, units="m")
    for p in out.get("patches") or []:
        assert p.get("points_b64"), f"{p['name']} carries no points"
        assert p.get("polys_b64"), f"{p['name']} carries no polygons"


def test_one_side_of_the_coupled_interface_is_skipped(tmp_path):
    """The two mapped sides are the same surface. Drawing both paints one over the other, and the
    one that is skipped has to be NAMED so a reader knows it was not lost."""
    out = bodyfit_viewer(_delivered(tmp_path), roles={}, units="m")
    skipped = list(out.get("interface_sides_skipped") or [])
    assert len(skipped) == 1, skipped
    assert "_to_" in skipped[0], skipped


def test_the_wall_is_typed_as_a_wall_and_the_ports_are_not(tmp_path):
    out = bodyfit_viewer(_delivered(tmp_path), roles={}, units="m")
    got = {p["name"]: p["type"] for p in out.get("patches") or []}
    assert got["fluid/wall"] == "wall", got
    assert got["fluid/inlet"] != "wall", got


def test_a_workspace_with_no_split_mesh_draws_nothing(tmp_path):
    """The one case where None is the right answer, so the test above is about the mesh and not
    about the fixture."""
    assert bodyfit_viewer(tmp_path, roles={}, units="m") is None
    (tmp_path / "constant").mkdir()
    assert bodyfit_viewer(tmp_path, roles={}, units="m") is None


def test_a_single_region_delivery_still_draws_and_skips_nothing(tmp_path):
    out = bodyfit_viewer(_delivered(tmp_path, regions=("fluid",)), roles={}, units="m")
    assert out and out.get("kind") == "polymesh"
    assert list(out.get("regions") or []) == ["fluid"]
    assert not (out.get("interface_sides_skipped") or []), (
        "a side was skipped with only one region delivered, so a patch was dropped for nothing")
