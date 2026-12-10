"""VER-mark17: a mark asking coarser makes the hex core's cubes coarser there - its wall triangles take the body's
distance levels a step lower, the rest of the wall keeps its own."""
from __future__ import annotations

import numpy as np

from meshpipeline.engines.bodyfit import hexcore as HX
from meshpipeline.engines.bodyfit import hexcore_block as HB


def _plate(n: int = 10, h: float = 0.01) -> np.ndarray:
    tris = []
    for i in range(n):
        for j in range(n):
            a, b, c, d = ([i * h, j * h, 0.0], [(i + 1) * h, j * h, 0.0], [(i + 1) * h, (j + 1) * h, 0.0],
                          [i * h, (j + 1) * h, 0.0])
            tris += [[a, b, c], [a, c, d]]
    return np.asarray(tris, float)


def _spec(marks):
    return {"wall_m": 0.01, "far_m": 0.08, "domain_min": [-0.1, -0.1, -0.1], "domain_max": [0.2, 0.2, 0.1],
            "growth_rate": 0.2, "flow_axis": 0, "flow_sign": 1, "wall_name": "body",
            "far_name": "farfield", "marks": marks}


def test_only_a_coarser_spot_drops_levels_and_only_its_triangles():
    t = _plate()
    spot = {"id": "p1", "what": "coarser", "factor": 2.0, "spot_m": [0.02, 0.02, 0.0, 0.015]}
    finer = {"id": "p2", "what": "finer", "factor": 0.5, "spot_m": [0.08, 0.08, 0.0, 0.015]}
    small = {"id": "p3", "what": "size", "mm": 12.0, "spot_m": [0.08, 0.02, 0.0, 0.015]}      # 1.2x: no cube moves
    got = HB.coarse_marks(_spec([spot, finer, small]), t)
    assert [c["id"] for c in got] == ["p1"] and got[0]["drop"] == 1
    cen = t.mean(axis=1)
    assert np.array_equal(got[0]["tri"], np.linalg.norm(cen - [0.02, 0.02, 0.0], axis=1) <= 0.015)
    four = HB.coarse_marks(_spec([{**spot, "factor": 4.0}]), t)
    assert four[0]["drop"] == 2


def test_the_castellation_cuts_the_rest_of_the_wall_as_before_and_the_mark_a_level_lower(tmp_path):
    t = _plate()
    spec = _spec([{"id": "p1", "what": "coarser", "factor": 2.0, "spot_m": [0.02, 0.02, 0.0, 0.015]}])
    core = HX.plan_core(spec)
    k = int(core["levels"])
    core["_tri_class"], core["fine_classes"] = np.zeros(len(t), int), {}
    core["coarse_marks"] = HB.coarse_marks(spec, t)
    d = HB.castellate_dict(spec, core)
    full = " ".join(f"({r:.9g} {lv})" for r, lv in core["distance_levels"])
    low = " ".join(f"({r:.9g} {max(lv - 1, 0)})" for r, lv in core["distance_levels"])
    assert f"{HX.BODY_PATCH} {{ mode distance; levels ({full}); }}" in d
    assert f"{HB.COARSE_PREFIX}0 {{ mode distance; levels ({low}); }}" in d
    assert (f"refinementSurfaces {{ {HX.BODY_PATCH} {{ level ({k} {k}); }} {HB.COARSE_PREFIX}0 "
            f"{{ level ({k - 1} {k - 1}); }} }}") in d
    HB._write_case(tmp_path, spec, core, t)
    surf = tmp_path / "constant" / "triSurface"
    n_mark = int(core["coarse_marks"][0]["tri"].sum())
    assert (surf / f"{HB.COARSE_PREFIX}0.stl").read_text().count("facet normal") == n_mark
    assert (surf / f"{HX.BODY_PATCH}.stl").read_text().count("facet normal") == len(t) - n_mark


def _boundary(pm, rows):
    pm.mkdir(parents=True, exist_ok=True)
    HB.write_boundary(pm, [{"name": n, "nFaces": nf, "startFace": sf,
                            "body": f" type {ty}; inGroups List<word> 1({ty}); nFaces {nf}; startFace {sf}; "}
                           for n, ty, nf, sf in rows])


def test_the_marks_faces_go_back_to_the_body_patch_only_when_they_follow_it(tmp_path):
    pm = tmp_path / "a"
    _boundary(pm, [("box", "patch", 10, 100), (HX.BODY_PATCH, "wall", 50, 110), (f"{HB.COARSE_PREFIX}0", "wall", 7, 160)])
    assert HB.merge_coarse(pm, 1)
    got = HB.read_boundary(pm)
    assert [(p["name"], p["nFaces"], p["startFace"]) for p in got] == [("box", 10, 100), (HX.BODY_PATCH, 57, 110)]
    pm = tmp_path / "b"
    _boundary(pm, [(HX.BODY_PATCH, "wall", 50, 110), ("box", "patch", 10, 160), (f"{HB.COARSE_PREFIX}0", "wall", 7, 170)])
    before = (pm / "boundary").read_text()
    assert not HB.merge_coarse(pm, 1) and (pm / "boundary").read_text() == before


def test_with_no_coarser_mark_the_castellation_is_as_before():
    t = _plate()
    spec = _spec([])
    core = HX.plan_core(spec)
    core["_tri_class"], core["fine_classes"] = np.zeros(len(t), int), {}
    assert HB.coarse_marks(spec, t) == []
    d = HB.castellate_dict(spec, core)
    assert f"{HX.BODY_PATCH} {{ mode distance" in d and HB.COARSE_PREFIX not in d
