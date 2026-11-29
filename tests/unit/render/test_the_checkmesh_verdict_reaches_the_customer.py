# Responsibility: checkMesh's verdict on the delivered mesh is published to the panel payload.
# Boundaries: `render/mesh_facts.quality` only; no browser and no engine run.
# Collaborates with: nothing - this is the seam between the stored manifest and the reader.
"""The delivered Corintis plate shipped with `mesh_ok: false` and nobody could see it.

checkMesh printed `Failed 5 mesh checks.` on BOTH regions - face tets 2 and 8, small determinant
71,529 and 16,464, concave cells 1,339,130 and 401, small interpolation weight 82,041 and 6, small
volume ratio 3 and 11 - and `finalize` wrote `mesh_ok: false` into the manifest, where it has sat on
every delivery. No gate read it, no criterion read it, and `mesh_facts.quality` did not forward it,
because `mesh_ok` was not in `_FLAG_METRICS` and `fatal` was not in `_LINE_METRICS`. So the only
summary figures the customer's "Delivered mesh" panel could draw were twelve layer percentages and a
97% hexahedra bar.

Verified against the real stored manifest at /home/rehaan/rv/cba7ac69/mesh_manifest.json: the
payload went from 38 keys to 40, and the verdict row now reads "Did not pass".

THE TRAP THIS FILE EXISTS FOR is that the answer here is `False` and `[]`. Both are readings - "no,
it did not pass" and "no fatal topology defect was named" - and any truthiness filter on the way to
the reader deletes exactly the two answers that matter, leaving the key absent, which this payload's
own rule says means "nobody looked".
"""
from __future__ import annotations

from meshpipeline.render import mesh_facts


def _man(**quality) -> dict:
    # `mesh_units`, which is the key `contracts/mesh_units.MESH_UNITS_KEY` actually requires and
    # the key the stored manifests carry. Spelling it anything else makes `quality()` raise in the
    # units check before it reaches a single assertion here, which is how I first wrote it.
    return {"quality": dict(quality), "mesh_mode": "cfmesh_conjugate", "mesh_units": "m"}


# ---------------------------------------------------------------------------- the delivered plate

def test_a_mesh_checkmesh_did_not_pass_says_so():
    """THE REGRESSION. This key was dropped, and the panel implied a pass."""
    out = mesh_facts.quality(_man(mesh_ok=False, cells=279_281_786))
    assert out["mesh_ok"] is False, (
        "False is the answer, not an absence; dropping it is what hid a failed mesh")


def test_a_mesh_that_passed_also_says_so():
    assert mesh_facts.quality(_man(mesh_ok=True, cells=1000))["mesh_ok"] is True


def test_a_mesh_nobody_checked_claims_nothing():
    """An absent key means nobody looked, and must never be filled in as a pass."""
    assert "mesh_ok" not in mesh_facts.quality(_man(cells=1000))


# ------------------------------------------------------------------- the fatal defects, and their []

def test_no_fatal_defect_found_is_a_reading_not_an_absence():
    out = mesh_facts.quality(_man(mesh_ok=False, fatal=[], cells=1000))
    assert out["fatal"] == [], (
        "an empty finding list is 'none was named'; an absent key is 'nobody looked', and the "
        "panel draws those two differently")


def test_a_fatal_defect_is_carried_by_name():
    out = mesh_facts.quality(_man(mesh_ok=False, cells=1000,
                                  fatal=["negative volume cells", "open cells"]))
    assert out["fatal"] == ["negative volume cells", "open cells"]


def test_fatal_is_absent_when_the_engine_said_nothing_about_it():
    assert "fatal" not in mesh_facts.quality(_man(mesh_ok=True, cells=1000))


# ----------------------------------------------------------- the whole shape, as the plate ships it

def test_the_delivered_plate_shape_publishes_a_failed_verdict_beside_its_counts():
    """The figures are the real ones from the delivered 279,281,786-cell plate."""
    out = mesh_facts.quality(_man(
        mesh_ok=False, fatal=[], cells=279_281_786,
        low_quality_tet_faces=8, concave_cells=1_340_586,
        small_determinant_cells=87_993, max_non_ortho=70.8361))

    assert out["mesh_ok"] is False
    assert out["fatal"] == []
    # and the counts a reader needs to see WHY are all beside it
    assert out["low_quality_tet_faces"] == 8
    assert out["concave_cells"] == 1_340_586
    assert out["small_determinant_cells"] == 87_993
    assert out["max_non_ortho"] == 70.8361


def test_the_verdict_and_the_fatal_list_are_both_folded_in_the_viewer():
    """Published and not folded means the catch-all draws it RAW as well, under its own key name -
    the drift tests/layer_keys.py was written after. Read the served viewer, not the stale copy."""
    import pathlib

    src = pathlib.Path("ui/js/viewer/viewer.js")
    if not src.is_file():                       # pragma: no cover - layout guard, not a behaviour
        import pytest
        pytest.skip("served viewer not on this path")
    text = src.read_text(encoding="utf-8")
    folded = text.split("const FOLDED=[", 1)[1].split("];", 1)[0]
    for key in ("'mesh_ok'", "'fatal'"):
        assert key in folded, f"{key} is published but not folded, so it draws twice"
