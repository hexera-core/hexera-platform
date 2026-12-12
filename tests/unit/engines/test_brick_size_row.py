"""NOTE-spec24: a size asked on the analysis model is judged on the delivered mesh, with a row of its own.

Dev, 11 Dec, job 0207a014 ("solid FEA, make the mesh hexahedral, 2 mm elements"): 69,504 bricks at 2 mm, and the
result said "Of the 1 thing you asked for" - the 2 mm had no row.
"""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import promises as PK


def _rec(**made) -> dict:
    body = {"treatment": "solid_hex", "mesh": "swept hexahedra", "hexa": 7775, "size_mm": 2.0,
            "size_from": "your notes", "built_mm": {"across": 2.05, "through": 2.0}, **made}
    return {"made": True, "model_route": True, "bodies_made": {"Part_1": body}}


def _promise(pid: str, where: dict, value: float, **extra) -> dict:
    return {"id": pid, "kind": "size", "where": where, "value": value, "quote": "", "told_as": f"{value:g} mm", **extra}


SPEC = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}


def test_a_size_typed_for_the_whole_mesh_is_met_when_the_bricks_measure_it():
    kept = {"promises": [_promise("P1", {"whole": True}, 2.0)]}
    (row,) = PK.model_size_rows(SPEC, _rec(), kept)
    assert row["met"] is True and row["measured"] == 2.05 and row["delivered"] == "hexahedra are about 2.05 mm"
    assert row["rule"] == "NOTE-spec24" and row["promise"] == "P1" and row["field"] == "promise:size"
    assert MR.line(row) == "2 mm elements on the whole mesh: met - hexahedra are about 2.05 mm."


def test_the_row_of_the_notes_reading_keeps_its_own_words_and_id():
    req = {"rows": [{"id": "r1", "field": "global", "asked": "global element size 2 mm", "from": "notes",
                     "quote": "2 mm elements"}], "sizes": {"global_mm": 2.0}}
    kept = PK.with_typed_size({"promises": [], "results": []}, req)
    assert [p["kind"] for p in kept["promises"]] == ["size"] and kept["results"][0]["outcome"] == PK.AFTER
    (row,) = PK.model_size_rows(SPEC, _rec(), kept, req)
    assert row["id"] == "r1" and row["field"] == "global" and row["asked"] == "global element size 2 mm"
    assert row["met"] is True


def test_the_same_size_read_into_the_part_and_typed_for_the_whole_mesh_is_one_ask():
    """The model read "2 mm elements" into the part's own size (the model card's "Use 2 mm elements") and the notes'
    reading holds it for the whole mesh: one ask, one row."""
    req = {"rows": [{"id": "r1", "field": "global", "asked": "global element size 2 mm"}], "sizes": {"global_mm": 2.0}}
    kept = PK.with_typed_size({"promises": [_promise("P1", {"bodies": ["Part_1"]}, 2.0)], "results": []}, req)
    assert len(kept["promises"]) == 1
    (row,) = PK.model_size_rows(SPEC, _rec(size_from="your model"), kept, req)
    assert row["asked"] == "2 mm elements on part 1" and row["met"] is True
    # a different size for the whole mesh is an ask of its own: the part's own size is used, said
    other = {"rows": [{"id": "r1", "field": "global", "asked": "global element size 4 mm"}], "sizes": {"global_mm": 4.0}}
    kept = PK.with_typed_size({"promises": [_promise("P1", {"bodies": ["Part_1"]}, 2.0)], "results": []}, other)
    rows = PK.model_size_rows(SPEC, _rec(size_from="your model"), kept, other)
    assert [MR.bucket(r) for r in rows] == [PK.MET, PK.DIFFERENTLY]
    assert rows[1]["delivered"].endswith("the 2 mm set for that part in your model is used")


def test_a_size_on_a_picked_face_used_for_the_whole_brick_part_is_met_differently():
    whole = {"rule": "NOTE-spec22", "asked_mm": 2.0, "was_mm": 4.0, "built_mm": 2.0, "capped": False}
    kept = {"promises": [_promise("P1", {"faces": ["Part_1_Face_3"]}, 2.0), _promise("P2", {"whole": True}, 4.0)]}
    face, typed = PK.model_size_rows(SPEC, _rec(local_as_whole=whole), kept)
    assert face["asked"] == "2 mm on the face you picked" and MR.bucket(face) == PK.DIFFERENTLY
    assert face["delivered"].startswith("used for the whole part (hexahedra are about 2.05 mm)")
    assert MR.bucket(typed) == PK.DIFFERENTLY and "you set in one place is used for the whole part" in typed["delivered"]
    # held at 3 million bricks: said
    capped = {**whole, "asked_mm": 0.05, "built_mm": 0.4, "capped": True}
    (row,) = PK.model_size_rows(SPEC, _rec(local_as_whole=capped, built_mm={"across": 0.4}),
                                {"promises": [_promise("P1", {"faces": ["Part_1_Face_3"]}, 0.05)]})
    assert MR.bucket(row) == PK.DIFFERENTLY and "would pass 3 million hexahedra" in row["delivered"]


def test_a_face_of_a_one_part_file_has_its_row_too():
    """dev job ae02afd5 (11 Dec): "hex mesh, 4 mm on the whole part", one face picked, "2 mm here". A one-part file
    names the face "Face_9" - no part before it - and the face ask had no row: "Of the 2 things you asked for"."""
    made = {"local_as_whole": {"asked_mm": 2.0, "built_mm": 2.0, "capped": False, "was_mm": 4.0}}
    kept = {"promises": [_promise("P1", {"faces": ["Face_9"]}, 2.0), _promise("P2", {"whole": True}, 4.0)]}
    face, whole = PK.model_size_rows(SPEC, _rec(**made), kept)
    assert MR.bucket(face) == MR.DIFFERENTLY and face["delivered"].startswith("used for the whole part")
    assert face["asked"] == "2 mm on the face you picked" and face["body"] == "Part_1"
    assert MR.bucket(whole) == MR.DIFFERENTLY
    # two parts: a face with no part in its id is nobody's - no row is made up for it
    two = {"model_route": True, "made": True, "bodies_made": {
        k: {"built_mm": {"across": 2.0, "through": 2.0}, "mesh": "swept hexahedra"} for k in ("Part_1", "Part_2")}}
    assert PK.model_size_rows(SPEC, two, {"promises": [_promise("P1", {"faces": ["Face_9"]}, 2.0)]}) == []


def test_a_coarser_face_size_and_a_size_not_built_say_so():
    kept = {"promises": [_promise("P1", {"faces": ["Part_1_Face_3"]}, 5.0)]}
    (row,) = PK.model_size_rows(SPEC, _rec(), kept)                # the part is finer than the place asked
    assert MR.bucket(row) == PK.DIFFERENTLY and row["delivered"].startswith("the whole part is already that fine")
    (row,) = PK.model_size_rows(SPEC, _rec(), {"promises": [_promise("P1", {"faces": ["Part_1_Face_3"]}, 1.0)]})
    assert row["met"] is False and row["delivered"].startswith("not applied (hexahedra are about 2.05 mm)")
    (row,) = PK.model_size_rows(SPEC, _rec(), {"promises": [_promise("P1", {"whole": True}, 1.0)]})
    assert row["met"] is False                                     # coarser than asked: not met, with the size built
    (row,) = PK.model_size_rows(SPEC, _rec(), {"promises": [_promise("P1", {"whole": True}, 4.0)]})
    assert row["met"] is None and row["finer_than_asked"] and "finer than the 4 mm asked" in row["delivered"]


def test_layers_thinner_than_the_rows_are_said_beside_the_size():
    (row,) = PK.model_size_rows(SPEC, _rec(built_mm={"across": 5.0, "through": 4.0}),
                                {"promises": [_promise("P1", {"whole": True}, 5.0)]})
    assert row["met"] is True and row["delivered"] == "hexahedra are about 5 mm across and 4 mm along the stack"


def test_no_row_off_the_model_route_or_for_a_body_with_no_solid_element():
    kept = {"promises": [_promise("P1", {"whole": True}, 2.0)]}
    assert PK.model_size_rows(SPEC, {**_rec(), "model_route": False}, kept) == []
    assert PK.model_size_rows(SPEC, {**_rec(), "made": False}, kept) == []
    shell = {"made": True, "model_route": True, "bodies_made": {"Part_1": {"treatment": "shell", "quads": 10}}}
    assert PK.model_size_rows(SPEC, shell, kept) == []


def test_the_size_built_is_measured_on_the_mesh():
    """A plate built at 2 mm measures 2 mm across its bricks (the model route's own measure)."""
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from tests.fea_fixtures import _box, _cut, _cyl

    from meshpipeline.engines import model_build as MB
    from meshpipeline.engines import model_route as MRT
    from meshpipeline.engines import plate_prism as pp

    shape = _cut(_box(0, 0, 0, 80, 50, 10), _cyl(40, 25, 0, 5.0, 10.0))
    with TemporaryDirectory() as tmp:
        m, _rec_ = MB.build(None, Path(tmp), names=["Part_1"], spec_raw=SPEC, solids=[pp.solids_of(shape)[0]],
                            whole_size_mm=2.0)
    got = MRT.built_sizes(m)["Part_1"]
    assert MR.global_met(2.0, got["across"]) and abs(got["through"] - 2.0) < 1e-6
    # every edge of every brick was read: the same median by hand
    bl = next(b for b in m.blocks if b.kind == "CHEXA")
    x, c = np.asarray(m.nodes, float), np.asarray(bl.conn, int) - 1
    by_hand = np.median(np.concatenate([np.linalg.norm(x[c[:, i]] - x[c[:, j]], axis=1)
                                        for i, j in ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4))]))
    assert abs(by_hand - got["across"]) < 1e-3
