# Responsibility: Verify VIEW-health1 - every CAD edge is classed by how many face sides use it (open: one, shared: two,
# branching: three or more), the faces in no solid are counted and tinted, the drawing payload holds only the problem
# edges with one class byte each, the clean check's own places ride on it, and the counts reach the facts and the chat
# in plain words. Made-up shapes only.
# Boundaries: OpenCASCADE builds the shapes; nothing is stored but through a stand-in.
from __future__ import annotations

import base64

import numpy as np
import pytest

pytest.importorskip("OCP")

from meshpipeline.cad import edge_health as EH  # noqa: E402


def _mesh(shape):
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    BRepMesh_IncrementalMesh(shape, 0.05, False, 0.5, True)
    return shape


def _compound(*shapes):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    c = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(c)
    for s in shapes:
        b.Add(c, s)
    return c


def _faces(shape) -> list:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    out, e = [], TopExp_Explorer(shape, TopAbs_FACE)
    while e.More():
        out.append(e.Current())
        e.Next()
    return out


def _box(x=0.0, y=0.0, z=0.0, d=1.0):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), d, d, d).Shape()


def _sheet(x0: float):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    return BRepBuilderAPI_MakeFace(gp_Pln(gp_Pnt(x0, 0, 0), gp_Dir(0, 0, 1)), 0, 1, 0, 1).Face()


def _classes(payload: dict) -> list[int]:
    return list(np.frombuffer(base64.b64decode(payload["edges"]["class_b64"]), dtype=np.uint8))


def _cells(payload: dict) -> list[list[int]]:
    """The polylines of the drawn edges, each its point ids."""
    flat = np.frombuffer(base64.b64decode(payload["edges"]["lines_b64"]), dtype=np.uint32)
    out, i = [], 0
    while i < len(flat):
        n = int(flat[i])
        out.append([int(v) for v in flat[i + 1:i + 1 + n]])
        i += n + 1
    return out


def test_a_closed_box_has_every_edge_shared_and_draws_nothing_extra():
    p = EH.read_cad_health(_mesh(_box()))
    assert p["counts"] == {"open": 0, "shared": 12, "branching": 0, "loose_faces": 0, "faces": 6, "solids": 1}
    assert "edges" not in p and "loose" not in p
    assert EH.words(p["counts"]) == "all edges closed, nothing loose"


def test_a_cylinder_seam_is_shared_not_open():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    p = EH.read_cad_health(_mesh(BRepPrimAPI_MakeCylinder(1.0, 2.0).Shape()))
    assert p["counts"]["open"] == 0 and p["counts"]["branching"] == 0 and p["counts"]["shared"] == 3


def test_a_box_with_one_face_removed_has_four_open_edges_drawn_as_open():
    p = EH.read_cad_health(_mesh(_compound(*_faces(_box())[:5])))
    assert p["counts"]["open"] == 4 and p["counts"]["shared"] == 8 and p["counts"]["branching"] == 0
    assert p["edges"]["count"] == 4 and _classes(p) == [EH.OPEN] * 4
    pts = np.frombuffer(base64.b64decode(p["edges"]["points_b64"]), dtype=np.float32).reshape(-1, 3)
    cells = _cells(p)
    assert all(len(c) == 2 for c in cells)                 # straight edges: their two ends
    # the four drawn edges are the rim of the missing face: each lies in one plane of the box's sides
    rim = [pts[c] for c in cells]
    plane = [k for k in range(3) if all(np.allclose(r[:, k], rim[0][0, k]) for r in rim)]
    assert len(plane) == 1, rim
    assert "4 open edges" in EH.words(p["counts"])


def test_two_boxes_sharing_a_face_have_branching_edges():
    from OCP.BOPAlgo import BOPAlgo_Builder
    b = BOPAlgo_Builder()
    b.AddArgument(_box())
    b.AddArgument(_box(x=1.0))
    b.Perform()
    p = EH.read_cad_health(_mesh(b.Shape()))
    # the shared face's four edges are each used by it and by one side face of each box
    assert p["counts"]["branching"] == 4 and p["counts"]["open"] == 0 and p["counts"]["solids"] == 2
    assert _classes(p) == [EH.BRANCHING] * 4
    assert "4 edges where more than two faces meet" in EH.words(p["counts"])


def test_a_loose_sheet_beside_a_solid_is_counted_and_tinted():
    p = EH.read_cad_health(_mesh(_compound(_box(), _sheet(3.0))))
    assert p["counts"]["loose_faces"] == 1 and p["counts"]["open"] == 4 and p["counts"]["solids"] == 1
    tint = p["loose"]
    pts = np.frombuffer(base64.b64decode(tint["points_b64"]), dtype=np.float32).reshape(-1, 3)
    assert tint["count"] >= 2 and pts[:, 0].min() >= 3.0 - 1e-6       # the sheet's triangles, not the box's
    assert np.allclose(pts[:, 2], 0.0)
    assert "1 loose face" in EH.words(p["counts"])


def test_the_budget_keeps_every_edge_drawn_with_fewer_points():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    open_tube = _compound(*_faces(BRepPrimAPI_MakeCylinder(1.0, 2.0).Shape())[:1])   # its side only
    full = EH.read_cad_health(_mesh(open_tube))
    tight = EH.read_cad_health(_mesh(open_tube), max_points=4)
    assert full["counts"] == tight["counts"] and full["counts"]["open"] == 2      # the two rims
    assert full["edges"]["count"] == tight["edges"]["count"] == 2
    assert all(len(c) > 2 for c in _cells(full)) and all(len(c) == 2 for c in _cells(tight))


def test_a_triangle_file_counts_open_rims_and_branching_runs():
    from meshpipeline.cad.stl_io import _box_triangles
    box = np.asarray(_box_triangles((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)), dtype=float).reshape(-1, 3, 3)
    shut = EH.read_triangle_health(box)
    assert shut["counts"]["open"] == 0 and shut["counts"]["branching"] == 0 and "edges" not in shut
    lidless = box[np.abs(box[:, :, 2] - 1.0).max(axis=1) > 1e-9]          # the top's two triangles gone
    p = EH.read_triangle_health(lidless)
    assert p["counts"]["open"] == 1                                       # one open rim, four segments
    assert set(_classes(p)) == {EH.OPEN} and p["edges"]["count"] == 4
    fin = np.array([[[0, 0, 0], [1, 0, 0], [0.5, 1, 0]], [[0, 0, 0], [1, 0, 0], [0.5, -1, 0]],
                    [[0, 0, 0], [1, 0, 0], [0.5, 0, 1]]], dtype=float)
    assert EH.read_triangle_health(fin)["counts"]["branching"] == 1        # three triangles on one edge


def test_the_clean_checks_places_ride_on_the_payload_in_metres():
    validity = {"clean": False, "reasons": [
        {"code": "open_shell", "places": [{"at": [1, 2, 3]}]},                      # drawn as the open edges
        {"code": "self_intersection", "places": [{"at": [100.0, 0.0, 50.0]}, {"at": [1.0, 2.0]}]},
        {"code": "bodies_overlap", "places": [{"at": [0.0, 10.0, 0.0], "loose_face": True}]}]}
    p = EH.with_check_places({"counts": {"open": 1}, "place_scale": 0.001}, validity)
    assert p["spots"] == [{"at_m": [0.1, 0.0, 0.05], "words": "the surface passes through itself"}]
    assert p["counts"]["check_spots"] == 1
    assert "1 other place the clean check flagged" in EH.words(p["counts"])


def test_the_scout_stores_the_payload_and_keeps_only_the_counts(monkeypatch):
    from meshpipeline.application import geometry_check as GC
    stored = {}
    monkeypatch.setattr(GC, "_store_json", lambda key, payload: stored.update({key: payload}))
    facts: dict = {"validity": {"reasons": []}}
    GC._read_edge_health(facts, _mesh(_compound(*_faces(_box())[:5])), place_scale=1.0)
    assert EH.PAYLOAD_KEY in facts and facts[EH.FACT_KEY]["open"] == 4
    GC._keep_edge_health("sess-health", facts)
    assert EH.PAYLOAD_KEY not in facts                                   # never kept on the facts
    key = facts[EH.FACT_KEY]["object_key"]
    assert key.endswith("/geometry_check/" + EH.OBJECT_NAME) and stored[key]["counts"]["open"] == 4
    assert stored[key]["spots"] == [] and stored[key]["edges"]["count"] == 4
