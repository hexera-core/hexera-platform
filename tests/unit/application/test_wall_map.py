# Responsibility: Verify VIEW-3 - every face's wall on the Thickness view is the one the FEA plan reads from the
# check's stored measurement (never a second measure), a face with no wall measured is said as not measured and given
# no value, the thin spots are marked, and a part with no wall measured gets no view. One real measurement of a
# made-up pocketed block, and made-up records.
# Boundaries: OpenCASCADE builds the block; nothing is stored or read.
from __future__ import annotations

import base64

import numpy as np
import pytest

from meshpipeline.application import wall_map as WM
from meshpipeline.engines.fea_plan import _face_wall


def _block_with_pocket():
    """A 60 x 40 x 10 mm block with a 40 x 20 mm pocket 9 mm deep from the top: the pocket's floor is a 1 mm wall."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    block = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 60, 40, 10).Shape()
    pocket = BRepPrimAPI_MakeBox(gp_Pnt(10, 10, 1), 40, 20, 10).Shape()
    return BRepAlgoAPI_Cut(block, pocket).Shape()


def test_a_real_measurement_is_painted_face_by_face_as_the_plan_reads_it():
    pytest.importorskip("OCP")
    from meshpipeline.cad import face_map as FM
    from meshpipeline.cad.fea_measure import measure_cad
    shape = _block_with_pocket()
    record = measure_cad(shape, mm_per_unit=1.0)
    fm = FM.from_cad(shape, mm_per_unit=1.0, scale_to_m=0.001)
    got = WM.build(record, fm)
    assert got is not None and [f["id"] for f in got["faces"]] == fm.names
    for f in got["faces"]:
        want = _face_wall(record["faces"].get(f["id"]) or {})
        assert f.get("wall_mm") == (round(want, 4) if want else None), f
    walls = {f["id"]: f.get("wall_mm") for f in got["faces"]}
    measured = [w for w in walls.values() if w is not None]
    assert got["min_mm"] == min(measured) and got["max_mm"] == max(measured)
    # the pocket's floor reads its 1 mm wall
    floor = [f for f in got["faces"] if f.get("wall_mm") and abs(f["wall_mm"] - 1.0) < 0.05]
    assert floor and floor[0]["line"].startswith("{mm:1} wall"), got["faces"]
    assert got["measured_faces"] + got["unmeasured_faces"] == len(fm.names)
    # every triangle names its face; places are in metres
    face = np.frombuffer(base64.b64decode(got["face_b64"]), dtype=np.uint32)
    pts = np.frombuffer(base64.b64decode(got["points_b64"]), dtype=np.float32).reshape(-1, 3)
    assert len(face) == got["triangles"] and face.max() < len(fm.names)
    assert pts.max() <= 0.0601


def _fm(names):
    from meshpipeline.cad.face_map import FaceMap
    xyz, tris, label = [], [], []
    for k, _ in enumerate(names):
        o = len(xyz)
        xyz += [(k, 0, 0), (k + 1, 0, 0), (k + 1, 1, 0)]
        tris.append((o, o + 1, o + 2))
        label.append(k)
    f = len(names)
    return FaceMap(xyz=np.asarray(xyz, np.float32), tris=np.asarray(tris, np.int32), label=np.asarray(label, np.int32),
                   names=list(names), kind=["plane"] * f, radius_mm=np.full(f, np.nan), area_m2=np.ones(f),
                   centroid_m=np.zeros((f, 3)), normal=np.zeros((f, 3)), extent_mm=np.ones((f, 2)),
                   flat=np.ones(f, bool), scale_to_m=1.0, basis="cad")


def _record():
    return {"faces": {
        "Face_1": {"thickness_min_mm": 3.0, "thickness_median_mm": 3.0},
        "Face_2": {"thickness_min_mm": 1.52, "thickness_wall_mm": 4.0,
                   "thin_spots": [{"at_mm": [10.0, 20.0, 0.0], "radius_mm": 2.0, "thickness_mm": 1.52}]},
        "Face_3": {"kind": "plane"},                                     # no ray read a wall here
        "Face_4": {"thickness_min_mm": 0.3, "relief": True}},            # lettering: not the part's wall
        "thickness": {"min_mm": 1.52, "face": "Face_2", "at_mm": [10.0, 20.0, 0.0]}}


def test_a_face_with_no_wall_is_said_as_not_measured_never_given_a_value():
    got = WM.build(_record(), _fm(["Face_1", "Face_2", "Face_3", "Face_4"]))
    rows = {f["id"]: f for f in got["faces"]}
    assert rows["Face_1"]["line"] == "{mm:3} wall" and rows["Face_1"]["wall_mm"] == 3.0
    assert rows["Face_2"]["line"] == "{mm:4} wall, {mm:1.52} at its thinnest spot" and rows["Face_2"]["wall_mm"] == 4.0
    for k in ("Face_3", "Face_4"):
        assert "wall_mm" not in rows[k] and rows[k]["line"] == "Wall not measured here"
    assert got["unmeasured_faces"] == 2 and got["measured_faces"] == 2
    assert got["min_mm"] == 3.0 and got["max_mm"] == 4.0
    # the thin spot is marked once (it is also the part's thinnest wall), in metres
    assert got["marks"] == [{"at_m": [0.01, 0.02, 0.0], "words": "{mm:1.52} thin spot", "mm": 1.52}]


def test_no_wall_measured_no_view():
    assert WM.build({"faces": {"Face_1": {"kind": "plane"}}}, _fm(["Face_1"])) is None
    assert WM.build({}, _fm(["Face_1"])) is None
    assert WM.build(_record(), None) is None
