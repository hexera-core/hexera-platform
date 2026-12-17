# Responsibility: Verify the part roster lists a poor-cell set that could not be drawn, with its
# TRUE member count and the reason there is no picture of it.
# Boundaries: the roster and the payload that carries it; no mesh is opened here.
"""The biggest defect set in a delivered mesh was the one with no picture AND no row.

Job 79e1a3e4, the two-region cold plate, measured 2026-12-16: checkMesh wrote thirteen poor-cell
sets and the viewer served twelve. The one left out is the coolant's concave cells - 1,339,131 of
them against 82,041 low-weight faces and 71,529 under-determined cells, the two largest that DID
draw - because its own surface is 6,834,655 polygons in a 293,946,010-byte file, past every
budget this product has measured (settings/viewer_limits: ~92 B of VRAM per drawn polygon, 1.9 M
polygons verified on one page in a real browser; this set alone would want 628.8 MB).

NOT DRAWING IT IS THE RIGHT ANSWER. Decimating it is not: the set's whole content is WHERE the
bad cells are, and its points span 132.7 x 37.1 x 78.9 mm of a 177.5 x 41.8 x 101.0 mm domain,
with 3.88% of a 50x50x50 grid over its own box occupied (measured on the file). It is the
staircase over three quarters of the part, not a spot on it, and a cluster that fit the budget
would merge 17 cells into each drawn polygon and show a shroud.

What was wrong is the silence. A panel that lists twelve sets and drops the thirteenth tells a
reader their mesh has twelve problems. So the set is listed, un-renderable, with the one number
that is true of it - its MEMBER count, from the manifest, never the size of the surface that
could not be drawn, which on this plate are 1,339,131 and 6,834,655 and are not the same number.
"""
from __future__ import annotations

from pathlib import Path

from meshpipeline.application.viewer_payload import _attach_facts
from meshpipeline.render import mesh_facts as MF

REPO = Path(__file__).parents[3]
UI_JS = REPO / "ui" / "js" / "viewer" / "viewer.js"
CONSOLE_JS = REPO / "apps" / "console" / "public" / "static" / "js" / "viewer" / "viewer.js"

#: What the engine hands over for the set it could not draw, as `cfmesh_conjugate.viewer._poor_rows`
#: builds it on the real plate.
OMITTED = {
    "name": "fluid/concaveCells", "region": "fluid", "set": "concaveCells",
    "counts": "cells", "members": 1_339_131,
    "surface_faces": 6_834_655, "bytes": 293_946_010,
    "reason": ("1,339,131 cells: their surface is 6,834,655 polygons, past the 400,000 a "
               "highlight may draw, so this set is counted and not drawn"),
}

MANIFEST = {
    "mesh_mode": "cfmesh_conjugate",
    # a delivered mesh has to state its unit or nothing may show it at all
    "mesh_units": "m",
    "cell_count": 279_286_964,
    "patch_types": {"inlet": "patch"},
    "quality": {"cells": 279_286_964, "regions": [
        {"name": "fluid", "cells": 87_199_253, "concave_cells": 1_339_131},
        {"name": "solid", "cells": 192_087_711, "concave_cells": 401}]},
}


def _roster(**kw):
    return MF.parts(MANIFEST, rendered=("fluid/lowWeightFaces", "fluid/fluid_to_solid"),
                    poor=("fluid/lowWeightFaces",), list_drawn=True, **kw)


def test_the_set_with_no_picture_is_a_part_the_reader_can_find():
    by_id = {p["id"]: p for p in _roster(poor_omitted=(OMITTED,))}
    assert "poorCells:fluid/concaveCells" in by_id, (
        "the largest quality finding in the mesh is not in the roster at all")
    p = by_id["poorCells:fluid/concaveCells"]
    assert p["kind"] == MF.POOR_CELLS, "it belongs with the twelve sets that did draw"
    assert p["renderable"] is False, "there is no geometry to turn on"
    assert p["metadata"]["not_drawn"] == OMITTED["reason"], "and it says why"


def test_the_number_beside_it_is_its_members_and_not_its_drawn_surface():
    """A crinkle clip and a plain clip do not publish the same cells, and a count off a reduced
    surface is not a count of the set. The roster prints `faces` or `cells`, so the member count
    goes there and the surface's size goes under a key nothing prints as a member count."""
    p = {q["id"]: q for q in _roster(poor_omitted=(OMITTED,))}["poorCells:fluid/concaveCells"]
    assert p["metadata"]["cells"] == 1_339_131
    assert p["metadata"].get("faces") is None, (
        "6,834,655 is the size of a surface, and under this key a reader reads it as bad cells")
    assert p["metadata"]["surface_faces"] == 6_834_655
    assert p["metadata"]["bytes"] == 293_946_010


def test_a_set_with_no_published_count_is_listed_with_no_count():
    """Saying nothing about the size is the truthful answer when nothing measured it; saying zero
    or saying the surface's size is not."""
    rec = {k: v for k, v in OMITTED.items() if k not in ("counts", "members")}
    rec["name"] = "solid/nonOrthoFaces"
    p = {q["id"]: q for q in _roster(poor_omitted=(rec,))}["poorCells:solid/nonOrthoFaces"]
    assert "cells" not in p["metadata"] and "faces" not in p["metadata"]
    assert p["metadata"]["surface_faces"] == 6_834_655
    assert p["metadata"]["not_drawn"]


def test_the_sets_that_drew_are_untouched():
    """The twelve are the honest part of this panel and nothing here moves them."""
    plain = {p["id"] for p in _roster()}
    with_it = {p["id"] for p in _roster(poor_omitted=(OMITTED,))}
    assert with_it - plain == {"poorCells:fluid/concaveCells"}
    drew = {p["id"]: p for p in _roster(poor_omitted=(OMITTED,))}["poorCells:fluid/lowWeightFaces"]
    assert drew["renderable"] is True and "not_drawn" not in drew["metadata"]


def test_a_payload_that_could_not_draw_a_set_still_lists_it():
    """End to end over the seam: the engine states it on the response, the payload turns it into a
    row and does not leave a second copy of it on the wire."""
    resp = {"kind": "polymesh", "is_mesh": True,
            "patches": [{"name": "fluid/lowWeightFaces", "type": "poorQuality"},
                        {"name": "fluid/fluid_to_solid", "type": "wall"}],
            "poor_omitted": [dict(OMITTED)]}
    _attach_facts(resp, MANIFEST)
    assert "poor_omitted" not in resp, "the records are rows for the roster, not payload keys"
    by_id = {p["id"]: p for p in resp["parts"]}
    assert "poorCells:fluid/concaveCells" in by_id
    assert by_id["poorCells:fluid/concaveCells"]["metadata"]["cells"] == 1_339_131


def test_an_engine_that_draws_every_set_changes_nothing():
    resp = {"kind": "polymesh", "is_mesh": True,
            "patches": [{"name": "fluid/lowWeightFaces", "type": "poorQuality"}]}
    _attach_facts(resp, MANIFEST)
    assert [p["id"] for p in resp["parts"] if p["kind"] == MF.POOR_CELLS] == [
        "poorCells:fluid/lowWeightFaces"]


def test_both_viewer_copies_say_why_instead_of_the_wrong_sentence():
    """A part can be un-renderable for two unrelated reasons and the panel had one sentence for
    both: "ships no surface geometry in the viewer payload". That is true of a declared boundary
    the payload has nothing for, and false of a set whose geometry exists and is too big to draw.

    BOTH COPIES, because both are served - ui/ is mounted at /ui and apps/console/public/ is
    COPYed into the console image - and they have drifted before, far enough to show a customer a
    claim this engine's own mesh refutes."""
    for js in (UI_JS, CONSOLE_JS):
        src = js.read_text()
        assert "p.meta.not_drawn" in src, f"{js.name} cannot say why a part is not drawn"
        assert "k!=='not_drawn'" in src, (
            f"{js.name} prints the reason as a table row as well as a sentence")
        assert "why?esc(why)" in src, f"{js.name} still prints the one sentence for both reasons"
