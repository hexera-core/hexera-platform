"""MESH-24 (Dec 2026): a narrow face is held against the size planned ALONG it, not the finest zone whose box
comes near. A 0.01 mm chamfer strip on a 20 mm block: a fine hole zone at the far corner of the top face put the
top face's box floor at the hole's size, so the strip was never sized; measured along the strip it is far
narrower than its elements and is sized at its own width. The same hole beside the strip keeps it unsized."""
from __future__ import annotations

import gmsh
import pytest

from meshpipeline.engines.gmsh import fea_short as SHORT

MM = 1e-3


def _block(hole_xy: tuple[float, float]) -> tuple[int, int]:
    """A 20 x 20 x 10 mm block, its top front edge chamfered 0.007 mm, a 1 mm hole through the top at hole_xy:
    (the strip's face, the hole's face)."""
    gmsh.model.add("along")
    occ = gmsh.model.occ
    # the cross-section in y-z, its top front corner bevelled 0.007 mm each way, drawn along x
    yz = [(0, 0), (20, 0), (20, 10), (0.007, 10), (0, 9.993)]
    pts = [occ.addPoint(0, y * MM, z * MM) for y, z in yz]
    lines = [occ.addLine(pts[k], pts[(k + 1) % len(pts)]) for k in range(len(pts))]
    face = occ.addPlaneSurface([occ.addCurveLoop(lines)])
    body = [dt for dt in occ.extrude([(2, face)], 20 * MM, 0, 0) if dt[0] == 3]
    hole = occ.addCylinder(hole_xy[0] * MM, hole_xy[1] * MM, -1 * MM, 0, 0, 12 * MM, 0.5 * MM)
    occ.cut(body, [(3, hole)])
    gmsh.model.occ.synchronize()
    strip = [s for _d, s in gmsh.model.getEntities(2) if 0 < SHORT._width(gmsh, s)[0] < 0.05 * MM]
    cyl = [s for _d, s in gmsh.model.getEntities(2) if gmsh.model.getType(2, s) == "Cylinder"]
    assert len(strip) == 1 and len(cyl) == 1
    return strip[0], cyl[0]


def _plan(hole_face: int) -> dict:
    return {"base_size_m": 2 * MM, "growth": 1.3, "per_h3": 4.5, "estimate": {"elements": 2_000_000},
            "zones": [{"size_m": 0.05 * MM, "reach_m": 0.0, "kind": "face", "faces": [f"Face_{hole_face}"]}]}


@pytest.fixture
def model():
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        yield
    finally:
        gmsh.finalize()


def _sized(plan: dict) -> set[int]:
    return {int(r["tag"]) for r in SHORT.plan_short(gmsh, plan)["edges"] if int(r["dim"]) == 2}


def test_a_strip_far_from_the_fine_zone_is_sized_at_its_own_width(model, monkeypatch):
    strip, hole = _block((18.0, 18.0))
    plan = _plan(hole)
    monkeypatch.setenv("FEA_SHORT_ALONG", "off")
    assert strip not in _sized(plan)            # the box floor: the hole's size on the whole top face
    monkeypatch.setenv("FEA_SHORT_ALONG", "on")
    rows = [r for r in SHORT.plan_short(gmsh, plan)["edges"] if int(r["dim"]) == 2]
    assert [int(r["tag"]) for r in rows] == [strip]           # (with its end edges: one unit)
    assert rows[0]["local_m"] > 10 * rows[0]["feature_m"]
    assert rows[0]["size_m"] == pytest.approx(SHORT.SIZE_PER_LENGTH * rows[0]["feature_m"])


def test_a_strip_that_runs_to_a_cusp_is_left_to_the_cusp_set_aside(model, monkeypatch):
    strip, hole = _block((18.0, 18.0))
    plan = {**_plan(hole), "cusps": [{"at_m": [20 * MM, 0.007 * MM, 10 * MM]}]}
    monkeypatch.setenv("FEA_SHORT_ALONG", "on")
    assert strip not in _sized(plan)
    assert strip in _sized({**plan, "cusps": [{"at_m": [10 * MM, 10 * MM, 0.0]}]})     # a cusp elsewhere


def test_a_strip_under_a_fine_zone_along_it_is_left_as_drawn(model, monkeypatch):
    strip, _hole = _block((18.0, 18.0))
    top = [s for _d, s in gmsh.model.getEntities(2)
           if gmsh.model.getType(2, s) == "Plane" and all(abs(v - 10 * MM) < 1e-6
                                                            for v in gmsh.model.getBoundingBox(2, s)[2::3])]
    assert len(top) == 1
    plan = _plan(top[0])                        # the strip's own neighbour finely sized all along it
    monkeypatch.setenv("FEA_SHORT_ALONG", "on")
    assert SHORT.planned_along(gmsh, plan, strip, lambda n: [int(str(n).rsplit("_", 1)[-1])]) \
        == pytest.approx(0.05 * MM, rel=0.05)
    assert strip not in _sized(plan)


def test_the_same_plan_gives_the_same_choice(model, monkeypatch):
    strip, hole = _block((18.0, 18.0))
    monkeypatch.setenv("FEA_SHORT_ALONG", "on")
    assert SHORT.plan_short(gmsh, _plan(hole)) == SHORT.plan_short(gmsh, _plan(hole))


def test_the_record_and_the_review_name_the_narrow_faces():
    short = {"edges": [{"dim": 2, "tag": 82, "feature_m": 1.29e-5, "local_m": 5.1e-4, "size_m": 1.9e-5, "added": 1e5},
                       {"dim": 1, "tag": 7, "feature_m": 2e-5, "local_m": 5e-4, "size_m": 3e-5, "added": 10}],
             "left": 0, "added": 100010}
    rec = SHORT.record(short, 1.0, lambda t: f"Face_{t}")
    assert rec["narrow_faces"] == [{"face": "Face_82", "width_mm": 0.0129, "beside_mm": 0.51}]
    said = SHORT.words(rec)
    assert "Face_82 (0.0129 mm wide, 0.51 mm elements beside it)" in said
    assert SHORT.words({**rec, "kept": "as drawn"}) == ""
    assert "narrow_faces" not in SHORT.record(short, 1.0)          # unnamed: the record as before
