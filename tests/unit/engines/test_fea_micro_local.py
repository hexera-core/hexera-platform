# Responsibility: Verify PLAN-fea-12's micro filter reads the element size planned AT a detail (engines/fea_plan.size_at), never the finest element anywhere on the part: a 0.013 mm strip under coarse elements stays a micro detail (named, its spoiled elements set aside) though a fine zone elsewhere asks for 0.1 mm; a detail inside a fine zone that resolves it is not one.
# Boundaries: records written by hand for the plan rules; no CAD, no mesh.
from __future__ import annotations

import pytest

from meshpipeline.engines import fea_plan as P
from meshpipeline.engines.fea_size_field import Histogram

STRIP = {"kind": "face", "size_mm": 0.0129, "faces": ["Face_82"],
         "points_mm": [[0.0, 0.0, 0.0], [6.8, 0.0, 0.0], [13.7, 0.0, 0.0]]}


def _record(micro, hole_mm=0.25):
    """A 250 mm part, a 20 mm wall, a small hole far from the strip (Face_4: its zone is the finest on the part)."""
    return {
        "bodies": 1, "diag_mm": 250.0,
        "thickness": {"min_mm": 20.0, "face": "Face_1"},
        "faces": {"Face_1": {"kind": "plane", "thickness_min_mm": 20.0},
                  "Face_4": {"kind": "cylinder", "thickness_min_mm": 20.0, "radius_mm": hole_mm, "concave": True},
                  "Face_82": {"kind": "plane", "thickness_min_mm": 20.0}},
        "hot_spots": [{"id": "H1", "type": "hole", "shape": "hole", "faces": ["Face_4"], "radius_mm": hole_mm,
                       "local_thickness_mm": 20.0}],
        "micro": micro,
    }


def _plan(rec):
    return P.finish(rec, P.zones(rec), Histogram(rows=[(1e-3, 1e-6), (float("inf"), 1e-3)]), diag_m=0.25,
                    limit=8_000_000)


def test_the_size_at_a_detail_is_the_finest_zone_naming_it_else_the_base():
    zones = [{"size_m": 0.0001, "faces": ["Face_3"]}, {"size_m": 0.0004, "faces": ["Face_82", "Face_86"]}]
    assert P.size_at(["Face_82"], zones, 0.025) == pytest.approx(0.0004)
    assert P.size_at(["Face_9"], zones, 0.025) == pytest.approx(0.025)
    assert P.size_at([], zones, 0.025) == pytest.approx(0.025)


def test_a_strip_far_narrower_than_the_elements_at_it_is_a_micro_detail_though_a_hole_elsewhere_is_fine():
    rec = _record([STRIP])
    zones = P.zones(rec)
    finest = min(float(z["size_m"]) for z in zones) * 1000.0
    # the old filter: 0.0129 mm is not under 5% of the finest element anywhere - the strip was dropped
    assert not 0.0129 < P.MICRO_KEEP * finest
    plan = _plan(rec)
    assert [m["faces"] for m in plan["micro"]] == [["Face_82"]]
    assert plan["micro"][0]["points_m"][1] == pytest.approx([0.0068, 0.0, 0.0])
    assert any(w.startswith("Micro details: 1") for w in plan["words"])


def test_a_detail_the_zone_on_it_resolves_is_not_one():
    rec = _record([{**STRIP, "faces": ["Face_4"]}], hole_mm=0.05)
    zone = min(float(z["size_m"]) for z in P.zones(rec) if "Face_4" in z["faces"])
    assert 0.0129 >= P.MICRO_KEEP * zone * 1000.0          # the hole's own elements follow it
    assert _plan(rec).get("micro") in (None, [])
