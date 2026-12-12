# Responsibility: Verify NOTE-54 (cad/bolt_places, cad/part_features, cad/part_words): the holes a bolt would use and the flanges are found by the part's own geometry on generated shape classes - a pipe flange with a bolt circle, a rectangular mounting flange, a flanged elbow, a plain plate with holes (no flange) - and words naming "the bolt holes" or "the flanges" bind to them, said so.
# Boundaries: generated OCC shapes measured here; no CAD file, no model, no mesh.
from __future__ import annotations

import json
import math

import pytest

pytest.importorskip("OCP")

from tests import fea_fixtures as fx  # noqa: E402

from meshpipeline.cad import bolt_places as BP  # noqa: E402
from meshpipeline.cad import part_features as PF  # noqa: E402
from meshpipeline.cad import part_words as PW  # noqa: E402
from meshpipeline.cad.fea_measure import measure_cad_surface  # noqa: E402


def _ring(body, z0, n, ring_d, hole_d, h, axis=(0, 0, 1), start=0.0):
    for k in range(n):
        a = start + 2 * math.pi * k / n
        u, v = 0.5 * ring_d * math.cos(a), 0.5 * ring_d * math.sin(a)
        cyl = (fx._cyl(u, v, z0, hole_d / 2, h) if axis == (0, 0, 1)
               else fx._cyl(z0, u, v, hole_d / 2, h, axis=(1, 0, 0)))
        body = fx._cut(body, cyl)
    return body


def pipe_flange():
    body = fx._fuse(fx._cyl(0, 0, 0, 50, 10), fx._cyl(0, 0, 10, 20, 60))
    body = fx._cut(body, fx._cyl(0, 0, -1, 15, 80))
    return fx._unify(_ring(body, -1, 6, 76, 9, 12))


def rect_flange():
    body = fx._fuse(fx._box(-50, -40, 0, 100, 80, 8), fx._box(-20, -20, 8, 40, 40, 50))
    for x, y in ((-40, -30), (40, -30), (-40, 30), (40, 30)):
        body = fx._cut(body, fx._cyl(x, y, -1, 4.5, 10))
    return fx._unify(body)


def flanged_elbow():
    body = fx._fuse(fx._cyl(0, 0, 0, 20, 80, axis=(1, 0, 0)), fx._cyl(0, 0, 0, 20, 80))
    body = fx._fuse(body, fx._box(-20, -20, -20, 40, 40, 40))
    body = fx._fuse(body, fx._cyl(72, 0, 0, 45, 8, axis=(1, 0, 0)))
    body = fx._fuse(body, fx._cyl(0, 0, 72, 45, 8))
    body = fx._cut(body, fx._cyl(-1, 0, 0, 14, 90, axis=(1, 0, 0)))
    body = fx._cut(body, fx._cyl(0, 0, -1, 14, 90))
    body = _ring(body, 71, 4, 66, 9, 10, axis=(1, 0, 0), start=math.pi / 4)
    return fx._unify(_ring(body, 71, 4, 66, 9, 10, start=math.pi / 4))


def plain_plate():
    body = fx._box(-50, -40, 0, 100, 80, 8)
    for x, y in ((-40, -30), (40, -30), (-40, 30), (40, 30)):
        body = fx._cut(body, fx._cyl(x, y, -1, 4.5, 10))
    return fx._unify(body)


def _rows(shape):
    rec, surf = measure_cad_surface(shape, mm_per_unit=1.0)
    rows, _faces = PF.features(rec, surf)
    holes = [r for r in rows if r["kind"] in PW.HOLE_KINDS]
    return rows, holes, [r for r in rows if r["kind"] == "flange"]


def _bolt_count(holes):
    return sum(int(r.get("count") or 1) for r in holes if r.get("bolt"))


def test_a_pipe_flange_has_its_bolt_circle_and_one_flange():
    _rows_, holes, flanges = _rows(pipe_flange())
    assert _bolt_count(holes) == 6
    assert len(flanges) == 1 and flanges[0]["thickness_mm"] == pytest.approx(10, abs=0.5)
    assert flanges[0]["ring_diameter_mm"] == pytest.approx(76, abs=1)
    assert not any(r.get("bolt") for r in holes if r["kind"] == "bore")     # the pipe's bore is no bolt hole


def test_a_rectangular_mounting_flange_has_four_bolt_holes_and_no_circle():
    _rows_, holes, flanges = _rows(rect_flange())
    assert _bolt_count(holes) == 4
    assert len(flanges) == 1 and flanges[0]["thickness_mm"] == pytest.approx(8, abs=0.5)
    assert not flanges[0].get("ring_diameter_mm")


def test_a_flanged_elbow_has_two_flanges_on_their_circles():
    _rows_, holes, flanges = _rows(flanged_elbow())
    assert _bolt_count(holes) == 8
    assert len(flanges) == 2
    assert all(f["ring_diameter_mm"] == pytest.approx(66, abs=1) for f in flanges)


def test_a_plain_plate_with_holes_is_no_flange_but_its_alike_holes_take_bolts():
    _rows_, holes, flanges = _rows(plain_plate())
    assert flanges == []
    assert _bolt_count(holes) == 4


def test_a_ring_is_read_only_when_evenly_spaced():
    even = [(38 * math.cos(a), 38 * math.sin(a), 0.0) for a in (2 * math.pi * k / 6 for k in range(6))]
    assert BP.ring_diameter(even) == pytest.approx(76, abs=0.5)
    square = [(-40, -30, 0), (40, -30, 0), (-40, 30, 0), (40, 30, 0)]
    assert BP.ring_diameter(square) is None


TABLE = [{"id": "Part_1", "name": ""},
         {"id": "Feature_1", "feature": True, "kind": "hole group", "name": "2 holes, 4.5 mm across", "bolt": True,
          "count": 2, "diameter_mm": 4.5},
         {"id": "Feature_2", "feature": True, "kind": "hole group", "name": "3 holes, 11 mm across", "count": 3,
          "diameter_mm": 11},
         {"id": "Feature_3", "feature": True, "kind": "flange", "name": "a flange, 5 mm thick, with 4 holes"}]
PHRASE = {"everything_else": False, "ask": "size", "unit": "mm", "piece": False, "why": "unsure", "confidence": 0.3}


def test_the_bolt_holes_bind_to_the_holes_a_bolt_would_use_and_say_so():
    words = "make it finer around the bolt holes, 1 mm"
    args = json.dumps({"phrases": [{**PHRASE, "parts": [], "min": 1, "max": 1, "quote": words}], "words": []})
    entries, dropped, _w = PW.check(args, TABLE, words)
    assert dropped == [] and [e["parts"] for e in entries] == [["Feature_1"]]
    assert entries[0]["rule"] == PW.BOLT_RULE == BP.RULE
    assert "4.5 mm" in entries[0]["chosen"]


def test_the_flanges_bind_to_the_flanges_found():
    words = "2 mm on the flanges"
    args = json.dumps({"phrases": [{**PHRASE, "parts": [], "min": 2, "max": 2, "quote": words}], "words": []})
    entries, dropped, _w = PW.check(args, TABLE, words)
    assert dropped == [] and [e["parts"] for e in entries] == [["Feature_3"]]


def test_plain_holes_words_take_every_hole():
    words = "1 mm on the holes"
    args = json.dumps({"phrases": [{**PHRASE, "parts": [], "min": 1, "max": 1, "quote": words}], "words": []})
    entries, _d, _w = PW.check(args, TABLE, words)
    assert sorted(entries[0]["parts"]) == ["Feature_1", "Feature_2"]


def test_the_words_name_the_holes_taken_and_the_holes_left_out():
    words = "make it finer around the bolt holes"
    args = json.dumps({"phrases": [{**PHRASE, "ask": "refine", "parts": [], "quote": words}], "words": []})
    entries, _d, _w = PW.check(args, TABLE, words)
    assert entries[0]["chosen"] == "the two 4.5 mm holes" and entries[0]["left"] == "the three 11 mm holes"
    from meshpipeline.engines.fea_part_sizes import finer_words
    said = finer_words({"name": "2 holes", "change": True, "there_mm": 1.2, "there_low_mm": 1.2, "target_mm": 0.6,
                        "chosen": entries[0]["chosen"], "left": entries[0]["left"]})
    assert "the last mesh had about 1.2 mm there; this one has about 0.6 mm" in said
    assert "We took the two 4.5 mm holes as the holes a bolt would use; the three 11 mm holes are as they were" in said


def test_half_the_size_there_is_finer_against_the_delivered_mesh_never_a_size_of_half_a_millimetre():
    from meshpipeline.engines import mesh_requirements as MR
    words = "make it finer around the bolt holes, about half the size there"
    answer = {"stated_unit": "none", "sizes": [], "element_kind": [], "limits": [], "other": [],
              "local": [{"where": "the bolt holes", "what": "size", "value": 0.5, "unit": "mm", "quote": words}]}
    req, _dropped, _n = MR.check(json.dumps(answer), words)
    assert [(e["what"], e["mm"]) for e in req["local"]] == [("finer", None)]
    answer["local"][0].update(quote="1.5 mm around the bolt holes, half the size", value=1.5)
    req, _dropped, _n = MR.check(json.dumps(answer), "1.5 mm around the bolt holes, half the size")
    assert [(e["what"], e["mm"]) for e in req["local"]] == [("size", 1.5)]


def test_an_area_asked_finer_after_delivery_is_asked_against_that_mesh():
    got = {"status": "used", "features": {"Feature_1": ["Face_3"]},
           "entries": [{"ask": "refine", "parts": ["Feature_1"], "quote": "make it finer around the bolt holes"}]}
    state = {"user_notes": [{"text": "make it finer around the bolt holes, about half the size there",
                             "change_of": "4bf3e81c"}]}
    assert PW.with_change_of(got, state)["entries"][0]["change_of"] == "4bf3e81c"
    plain = {"status": "used", "features": {"Feature_1": ["Face_3"]},
             "entries": [{"ask": "refine", "parts": ["Feature_1"], "quote": "finer at the holes"}]}
    assert "change_of" not in PW.with_change_of(plain, {"user_notes": [{"text": "finer at the holes"}]})["entries"][0]
