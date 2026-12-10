"""VER-mark13 / VER-mark12 / VER-mark14: a spot marked by a click is sized in the spot (where the route can), its ask is
reported once - in the mark's own row - and the reply names faces in plain words."""
from __future__ import annotations

import json

import numpy as np

from meshpipeline.application import change_request as CR
from meshpipeline.application import mark_asks as MA
from meshpipeline.cad.face_map import plain_label
from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines.bodyfit import mark_sizing as MKS
from meshpipeline.engines.fea_size_field import group_zones


def _face(fid, label):
    return {"id": fid, "label": label, "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}


def _reading():
    return json.dumps({"stated_unit": "none", "sizes": [], "counts": [], "layers": [], "local": [], "physics": [],
                       "element_kind": [], "limits": [], "other": [], "controls": [], "strictness": [],
                       "applies_to": {"whole": [], "lines": []}})


def _spot_notes(picked=False):
    flags = [{"x": 0.01, "y": 0.0, "z": 0.0, "span": 0.004, "note": "finer here",
              **({"faces": [{"id": "Face_27"}]} if picked else {})}]
    marks = [CR.MarkFaces(1, (_face("Face_27", "Face 27 · round Ø6.35 mm"),), 0.0)]
    notes = CR.mark_notes(flags, marks, MA.for_flags(flags, ""), of_job_id="j", span_factor=2.5)
    if picked:
        notes[0]["mark"]["picked"] = True
    return notes


def test_a_spot_carries_its_ball_and_a_picked_face_does_not():
    req, _d, _n = MR.check(_reading(), "finer here", "solid")
    req = MR.bind_picks(req, _spot_notes(), cells=False)
    e = next(x for x in req["local"] if x.get("mark") == 1)
    assert e["spot_m"][:3] == [0.01, 0.0, 0.0] and e["spot_m"][3] > 0 and e["faces"] == ["Face_27"]
    row = next(r for r in req["rows"] if r.get("id") == e["id"])
    assert row["mark"] == 1 and row["spot"] is True
    req2, _d, _n = MR.check(_reading(), "finer here", "solid")
    req2 = MR.bind_picks(req2, _spot_notes(picked=True), cells=False)
    assert "spot_m" not in next(x for x in req2["local"] if x.get("mark") == 1)


def test_a_finer_spot_on_a_solid_is_a_ball_on_its_face_and_the_face_keeps_its_size():
    zones = [{"id": "W27", "kind": "wall", "faces": ["Face_27"], "size_m": 0.0012, "reach_m": 0.003}]
    sizes = {"Pick_1": {"min_m": 0.0006, "max_m": 0.0006, "scale": 0.5, "faces": ["Face_27"], "change_of": "j",
                        "spot_m": [0.01, 0.0, 0.0, 0.002]}}
    out = P.user_sized(zones, sizes)
    wall = next(z for z in out if z["id"] == "W27")
    assert wall["size_m"] == 0.0012                                # the face round the spot keeps its size
    spot = next(z for z in out if z["kind"] == "mark_spot")
    assert spot["size_m"] == 0.0006 and spot["at_m"] == [0.01, 0.0, 0.0] and spot["radius_m"] == 0.002
    g = next(g for g in group_zones(out) if g.get("balls"))
    assert g["balls"] == [[0.01, 0.0, 0.0, 0.002]] and g["faces"] == ["Face_27"]
    # coarser cannot be held in a ball: it stays a face ask (said as the whole face)
    sizes["Pick_1"]["scale"] = 2.0
    assert not any(z["kind"] == "mark_spot" for z in P.user_sized(zones, sizes))


def test_the_hex_core_sizes_only_the_spot():
    xs = np.mgrid[0:10:0.1, 0:10:0.1].reshape(2, -1).T
    pts_m = (np.c_[xs, np.zeros(len(xs))] / 1000.0).tolist()
    P1 = np.array([[x, y, 0.0] for y in np.linspace(0, 10, 11) for x in np.linspace(0, 10, 11)])
    T = np.array([[j * 11 + i, j * 11 + i + 1, j * 11 + i + 12] for j in range(10) for i in range(10)]
                 + [[j * 11 + i, j * 11 + i + 12, j * 11 + i + 11] for j in range(10) for i in range(10)])
    X = np.vstack([np.zeros((1, 3)), P1])
    got = MKS.match([{"id": "a", "what": "finer", "factor": 0.5, "pts_m": pts_m,
                      "spot_m": [0.002, 0.002, 0.0, 0.001]}], {1: T + 1}, X, 1.0)
    s = MKS.Sizer(got, 0.3)
    assert abs(s(2, 1, 2, 2, 0, 1.0) - got[0]["target_mm"]) < 1e-9     # in the spot: the target
    assert s(2, 1, 8, 8, 0, 1.0) == 1.0                                # elsewhere on the same face: as it was
    got = MKS.match([{"id": "b", "what": "coarser", "factor": 2.0, "pts_m": pts_m,
                      "spot_m": [0.005, 0.005, 0.0, 0.002]}], {1: T + 1}, X, 1.0)
    s = MKS.Sizer(got, 0.3)
    assert s(2, 1, 5, 5, 0, 1.0) > 1.0 and s(2, 1, 9, 9, 0, 1.0) == 1.0


def test_a_marks_ask_is_reported_once_in_its_own_row():
    rep = {"rows": [
        {"id": "mark_1", "field": "local", "asked": "finer at the spot", "applied": True, "met": None,
         "measured": 0.62, "target_mm": 0.6, "before_mm": 1.2, "at_spot": True, "mark": 1, "spot": True,
         "delivered": "made about 0.6 mm at the spot you marked, half the 1.2 mm the last mesh had there"},
        {"id": "g", "field": "global", "asked": "elements about 2 mm", "applied": True, "met": True,
         "measured": 2.0, "delivered": "elements are about 2 mm"}]}
    assert MR.summary(rep, kind="solid").startswith("Of the 1 thing you asked for: 1 met")
    assert "spot you marked" not in MR.asks_said(rep)
    rows = MR.mark_rows(rep, spot_kinds=("size",))
    assert rows[0]["status"] == "done" and rows[0]["measured"][0]["before"] == 1.2
    # a spot a route made on the whole face: partly, and said
    rep["rows"][0].pop("at_spot")
    rows = MR.mark_rows(rep)
    assert rows[0]["status"] == "partly" and "whole face, not only the spot" in rows[0]["said"]
    # built well short of the aim: partly, with the aim
    rep["rows"][0].update(at_spot=True, measured=1.1)
    assert MR.mark_rows(rep, spot_kinds=("size",))[0]["status"] == "partly"


def test_faces_are_named_in_plain_words():
    assert plain_label("Face 27 · round Ø6.35 mm") == "the round face, Ø6.35 mm"
    assert plain_label("Part 2 face 5 · flat 40 × 25 mm") == "the flat face, 40 × 25 mm"
    assert plain_label("Face 3 · rounded edge R3 mm") == "the rounded edge, R3 mm"
    assert plain_label("the shank") == "the shank"


def test_the_reply_says_when_a_spot_is_changed_as_its_whole_face():
    flags = [{"x": 0.0, "y": 0.0, "z": 0.0, "note": "finer here"}]
    marks = [CR.MarkFaces(1, (_face("Face_27", "Face 27 · round Ø6.35 mm"),), 0.0)]
    asks = MA.for_flags(flags, "")
    from meshpipeline.engines.fea_review import FEA_PURPOSE
    assert CR.spot_whole_face(flags, marks, asks, payload={"purpose": FEA_PURPOSE}) == []
    shell = CR.spot_whole_face(flags, marks, asks, payload={"purpose": FEA_PURPOSE, "mesh_as": "shell"})
    assert shell == ["the round face, Ø6.35 mm"]
    assert CR.spot_whole_face(flags, marks, asks, payload={"mesh_engine": "snappy"}) == shell
    assert CR.spot_whole_face(flags, marks, asks, payload={"mesh_engine": "bodyfit"}) == []
    f = CR.ChangeFacts(kind=CR.KIND_CHANGE, words="finer here", faces=[marks[0].faces[0]], marks=1, untied=[],
                       spots=1, whole_face_only=shell, last_run_minutes=14)
    said = CR.plain_reply(f)
    assert "the round face, Ø6.35 mm will be changed as a whole, not only your spot" in said
    assert "Face 27" not in said and "took 14 min" in said
