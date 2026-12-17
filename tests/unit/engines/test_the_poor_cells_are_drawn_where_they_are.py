"""The poor cells are drawn, at full resolution, on a mesh too big to colour.

Corintis asked for a "highlight of poor-quality cells" (2026-10-29). The engine could already
count them - 28,132 on their plate, 27,932 of those in the metal - which tells a customer they
have a problem without telling them where. Both mechanisms that could have shown where stop before
the mesh they asked about:

  * the per-face heatmap is dropped once cells are merged for drawing, because a colour on a
    merged face was measured on none of the faces it stands for, and that plate's coolant side is
    13,022,400 faces against render.polymesh_budget.DRAWN_MAX_TRIANGLES of 800,000;
  * the measurement behind it refuses a mesh past face_quality.MAX_FACES_FOR_FIELDS, 40 M faces,
    against this plate's 200 M.

checkMesh's own sets hold at any size. Measured in the mesh image, 2026-10-29, on a 1 x 1 x 0.0002
m slab in 2x2x1 cells:

    ***High aspect ratio cells found, Max aspect ratio: 2500, number of cells 4
      <<Writing 4 cells with high aspect ratio to set highAspectRatioCells
    postProcessing/constant/highAspectRatioCells/highAspectRatioCells.vtp
    <Piece NumberOfPoints='18' NumberOfPolys='16'>

One file per failed check, already a surface, written by OpenFOAM in the container on the mesh
itself. A few thousand faces draw exactly, whatever the rest of the mesh had to give up.
"""
from __future__ import annotations

import inspect
import struct

from meshpipeline.engines.cfmesh_conjugate import viewer as V

#: The measured shape of a real set file, from the slab above.
SLAB_POINTS, SLAB_POLYS = 18, 16


def _set_file(ws, region, name, *, points=SLAB_POINTS, polys=SLAB_POLYS):
    """A poor-cell set where collect_poor_sets leaves one, as a readable .vtp."""
    import numpy as np
    import pyvista as pv

    d = ws / "poor_cells" / region
    d.mkdir(parents=True, exist_ok=True)
    # a strip of triangles: `polys` faces over `points` points, which is the shape of a set
    pts = np.array([[i * 0.001, (i % 2) * 0.001, 0.0] for i in range(points)], dtype=float)
    tri = np.hstack([[3, i, i + 1, i + 2] for i in range(min(polys, points - 2))])
    pv.PolyData(pts, tri).save(d / f"{name}.vtp")
    return d / f"{name}.vtp"


def test_a_good_mesh_has_nothing_to_highlight(tmp_path):
    """The common case, and not a defect: a set holds the cells that FAILED a check, so a mesh
    that passes writes no files. The coupon's own report says "poor_sets": []."""
    assert V._poor_surfaces(tmp_path) == []


def test_each_set_is_its_own_drawable_surface(tmp_path):
    _set_file(tmp_path, "solid", "highAspectRatioCells")
    _set_file(tmp_path, "fluid", "skewFaces")
    got = V._poor_surfaces(tmp_path)
    assert {d["name"] for d in got} == {"solid/highAspectRatioCells", "fluid/skewFaces"}
    assert {d["type"] for d in got} == {V.POOR_TYPE}
    for d in got:
        assert d["face_count"] > 0
        assert len(d["points"]) % 12 == 0, "float32 xyz"
        assert len(d["polys"]) % 4 == 0, "uint32"


def test_the_region_comes_from_where_the_set_was_kept(tmp_path):
    """foam_exec moves them under poor_cells/<region>/ so a later region's run cannot pick them up
    again; the directory is therefore the only place the region is recorded."""
    _set_file(tmp_path, "solid", "nonOrthoFaces")
    got = V._poor_surfaces(tmp_path)
    assert got[0]["name"].startswith("solid/")


def test_the_points_and_polys_are_the_format_the_viewer_unpacks(tmp_path):
    """float32 xyz and [n, i0..i(n-1)] uint32 per face - the same two buffers
    polymesh_surface.boundary_surface writes, because polymesh_response base64s them unchanged."""
    _set_file(tmp_path, "fluid", "warpedFaces", points=6, polys=4)
    got = V._poor_surfaces(tmp_path)[0]
    n_pts = len(got["points"]) // 12
    polys = struct.unpack(f"<{len(got['polys']) // 4}I", got["polys"])
    assert n_pts == 6
    i = 0
    seen = 0
    while i < len(polys):
        k = polys[i]
        assert 3 <= k <= 4, f"a face of {k} corners"
        assert all(v < n_pts for v in polys[i + 1:i + 1 + k]), "an index past the points"
        i += k + 1
        seen += 1
    assert seen == got["face_count"]


def test_an_unreadable_set_costs_the_view_nothing(tmp_path):
    """A highlight is an addition to a mesh the user already has."""
    d = tmp_path / "poor_cells" / "fluid"
    d.mkdir(parents=True)
    (d / "skewFaces.vtp").write_text("not a vtp")
    _set_file(tmp_path, "solid", "concaveCells")
    got = V._poor_surfaces(tmp_path)
    assert [d["name"] for d in got] == ["solid/concaveCells"]


def test_a_set_too_big_to_draw_is_left_out_and_said_so(tmp_path, caplog):
    """A set past the budget is a mesh with nothing worth highlighting, because the highlight
    would be the mesh."""
    assert V.POOR_MAX_TRIANGLES == 400_000
    src = inspect.getsource(V._poor_surfaces)
    assert "POOR_MAX_TRIANGLES" in src
    assert "not drawn" in src


def test_they_go_in_after_the_budget_so_they_are_never_merged():
    """The whole point. Merged, the highlight would be a blur in roughly the right place."""
    src = inspect.getsource(V.conjugate_viewer)
    at_budget = src.index("fit_to_budget(raw)")
    at_poor = src.index("_poor_surfaces(ws")
    assert at_poor > at_budget, "a merged highlight is not a highlight"


def test_a_poor_set_is_not_handed_to_the_heatmap():
    """It wears a region prefix so the two regions' sets stay apart, but the polyMesh has never
    heard of it and there is nothing to colour: it already IS the highlight."""
    src = inspect.getsource(V._paint)
    assert "POOR_TYPE" in src


# ---------------------------------------------------------------------------------------------
# AND THE SET THAT CANNOT BE DRAWN AT ALL.
#
# Job 79e1a3e4, the two-region cold plate, measured 2026-12-16 in the worker image: thirteen sets
# were written and twelve reached the payload. The thirteenth is the coolant's concave cells -
# 1,339,131 of them, more than six times every other set on the plate put together - and its own
# surface is 6,834,655 polygons over 6,937,667 points in a 293,946,010-byte file. Nothing draws
# that: 17.1x this module's budget, 3.6x the whole-page polygon figure that was browser-verified
# in settings/viewer_limits, 628.8 MB of VRAM at the 92 B a polygon measured there.
#
# So it is not drawn, and that is the right answer. What was NOT right is that the panel said
# nothing: twelve sets listed and no sign that a thirteenth existed. A reader counting their
# mesh's problems off that panel counted the small ones.
# ---------------------------------------------------------------------------------------------

#: The first lines of the real set, byte for byte, from job 79e1a3e4's workspace. OpenFOAM's own
#: writer: single quotes, and the two counts side by side.
REAL_HEADER = (
    b"<?xml version='1.0'?>\n<!-- concaveCells -->\n"
    b"<VTKFile type='PolyData' version='0.1' byte_order='LittleEndian' header_type='UInt64'>\n"
    b"  <PolyData>\n    <Piece NumberOfPoints='6937667' NumberOfPolys='6834655'>\n")


def _manifest(tmp_path, region="fluid", **counts):
    """A delivered manifest saying how many members each of a region's sets has."""
    import json

    (tmp_path / "mesh_manifest.json").write_text(json.dumps(
        {"quality": {"regions": [{"name": region, "cells": 87_199_253, **counts}]}}))


def test_how_big_a_set_is_comes_out_of_both_writers_headers(tmp_path):
    """Read off the Piece tag, and the two writers that produce these files do not agree on its
    shape: OpenFOAM puts the two counts side by side in single quotes, VTK puts three other
    counts between them in double quotes. A pattern written against either one alone reads every
    file from the other as unreadable - and every file any test makes is VTK's."""
    real = tmp_path / "concaveCells.vtp"
    real.write_bytes(REAL_HEADER)
    assert V._header_polys(real) == 6_834_655, "OpenFOAM's own header"
    assert V._header_polys(_set_file(tmp_path, "fluid", "skewFaces")) == SLAB_POLYS, "VTK's"
    assert V._header_polys(tmp_path / "absent.vtp") is None
    (tmp_path / "legacy.vtk").write_text("# vtk DataFile Version 2.0\n")
    assert V._header_polys(tmp_path / "legacy.vtk") is None, (
        "a file that cannot say how big it is must say so, not say small")


def test_a_set_too_big_to_draw_is_named_with_its_true_size(tmp_path, monkeypatch):
    """The defect, in one assertion: the record that lets the roster list the thirteenth set."""
    monkeypatch.setattr(V, "POOR_MAX_TRIANGLES", SLAB_POLYS - 1)
    _set_file(tmp_path, "fluid", "concaveCells")
    _manifest(tmp_path, concave_cells=1_339_131)
    drawable, omitted = V._poor_rows(tmp_path)
    assert drawable == [], "a set over the budget is not drawn"
    assert [r["name"] for r in omitted] == ["fluid/concaveCells"]
    rec = omitted[0]
    assert (rec["counts"], rec["members"]) == ("cells", 1_339_131)
    assert rec["surface_faces"] == SLAB_POLYS
    assert rec["bytes"] > 0
    assert "1,339,131 cells" in rec["reason"]
    assert "not drawn" in rec["reason"]
    assert V._poor_surfaces(tmp_path) == [], "and it is still not handed to the renderer"


def test_the_true_size_is_the_members_and_not_the_surface(tmp_path, monkeypatch):
    """THE TRAP THIS PROJECT HAS ALREADY PAID FOR ONCE. A set's file is the BOUNDARY of the cells
    that failed, so its polygon count is not how many of them there are - on the real plate
    1,339,131 cells came out as 6,834,655 faces. The number beside an undrawn set has to be the
    member count, and only the manifest holds it."""
    monkeypatch.setattr(V, "POOR_MAX_TRIANGLES", SLAB_POLYS - 1)
    _set_file(tmp_path, "fluid", "concaveCells")
    _manifest(tmp_path, concave_cells=7)
    rec = V._poor_rows(tmp_path)[1][0]
    assert rec["members"] == 7, "the manifest's count, not the file's"
    assert rec["surface_faces"] == SLAB_POLYS != rec["members"]
    assert "7 cells" in rec["reason"]


def test_a_set_whose_count_nothing_published_says_so_rather_than_inventing_one(tmp_path,
                                                                              monkeypatch):
    """`nonOrthoFaces` has no per-region count in the manifest - nothing writes one, which was
    grepped: foam_exec's `_REGION` patterns and both manifest producers carry `max_non_ortho` and
    `avg_non_ortho` and no count of the faces. A set of those that could not be drawn is still
    listed, with no member count, and says as much.

    AND IT MAY NOT SAY IT WAS COUNTED. Both halves of this sentence used to end "so this set is
    counted and not drawn". On the plate's concave cells that is true. On this one nothing counted
    anything: there is no `members` key, so the roster chip beside the row is blank, and a row
    that claims a count while showing none is a sentence that is honest on one job and false on
    the next. 10 of foam_exec.POOR_SETS' 16 reach here, `nonOrthoFaces` among them - the set most
    likely to BE the one over the budget on a mesh that failed the non-orthogonality check."""
    monkeypatch.setattr(V, "POOR_MAX_TRIANGLES", SLAB_POLYS - 1)
    _set_file(tmp_path, "solid", "nonOrthoFaces")
    _manifest(tmp_path, region="solid", concave_cells=4)
    rec = V._poor_rows(tmp_path)[1][0]
    assert "members" not in rec and "counts" not in rec
    assert "publishes no count of its members" in rec["reason"], rec["reason"]
    assert "counted" not in rec["reason"], (
        f"nothing counted this set and the row shows no number: {rec['reason']!r}")
    assert rec["surface_faces"] == SLAB_POLYS


def test_the_rank_prefix_does_not_hide_the_count(tmp_path, monkeypatch):
    """A parallel checkMesh writes one file per rank and collect_poor_sets keeps the rank in the
    name, so the count is looked up by the set's own name and not by the file's."""
    monkeypatch.setattr(V, "POOR_MAX_TRIANGLES", SLAB_POLYS - 1)
    _set_file(tmp_path, "fluid", "processor3_concaveCells")
    _manifest(tmp_path, concave_cells=1_339_131)
    rec = V._poor_rows(tmp_path)[1][0]
    assert rec["set"] == "concaveCells"
    assert rec["members"] == 1_339_131


def test_the_size_is_decided_before_the_file_is_ever_opened(tmp_path, monkeypatch):
    """WHAT THIS SAVES, measured in the worker image on the real 293,946,010-byte set: 1.29 s and
    219 MB of resident memory for `pyvista.read`, and 210.2 MB of numpy copies on top of it, all
    of it thrown away. The decision used to be made after every byte of that."""
    import pyvista as pv

    monkeypatch.setattr(V, "POOR_MAX_TRIANGLES", SLAB_POLYS - 1)
    _set_file(tmp_path, "fluid", "concaveCells")
    _manifest(tmp_path, concave_cells=1_339_131)

    def _never(*a, **k):
        raise AssertionError("the set was parsed to find out how big it is")

    monkeypatch.setattr(pv, "read", _never)
    assert V._poor_rows(tmp_path)[1][0]["surface_faces"] == SLAB_POLYS


def test_a_file_whose_header_cannot_be_read_is_still_said_out_loud(tmp_path, monkeypatch):
    """The backstop. A set whose size the header does not state is measured on the parsed mesh,
    and if THAT is over the budget it is dropped - but named, with the one number there is. Said
    under `surface_faces`, because the surface is all that was counted and it is not the set's
    member count."""
    monkeypatch.setattr(V, "POOR_MAX_TRIANGLES", SLAB_POLYS - 1)
    f = _set_file(tmp_path, "fluid", "concaveCells")
    monkeypatch.setattr(V, "_header_polys", lambda p: None)
    drawable, omitted = V._poor_rows(tmp_path)
    assert [r["name"] for r in drawable] == ["concaveCells"] and omitted == []
    assert V._poor_surfaces(tmp_path, rows=drawable, omitted=omitted) == []
    assert [r["name"] for r in omitted] == ["fluid/concaveCells"], (
        "a set dropped by the backstop is a set the roster never mentions")
    assert omitted[0]["surface_faces"] == SLAB_POLYS
    assert "members" not in omitted[0]
    assert f.exists()
