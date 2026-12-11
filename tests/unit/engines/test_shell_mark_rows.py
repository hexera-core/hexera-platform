"""VER-shmark8 (c05 / c11, 11 Dec, real path): a spot beside a hole made on the finished shell by the local route was
told "not applied - a size in one named place is not applied on this shell yet" (the shell's places step never ran on
that route) while the hole was made finer and the rest kept. Each mark's row now says what was made there, measured."""
import numpy as np
from tests.unit.engines.test_shell_region_tools import _round_hole_plate

from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import shell_mark as SM
from meshpipeline.engines.gmsh import shell_region_tools as RT

NOT_APPLIED = MR.elements_row("local", {}, 100, "shell")["delivered"]


def _rep(asked="finer elements at the place you marked"):
    return {"rows": [{"id": "mark_1", "field": "local", "mark": 1, "spot": True, "asked": asked, "applied": False,
                      "met": None, "delivered": NOT_APPLIED, "excess": 0}], "met": 0, "missed": 0}


def _fx(kind="finer", after=0.9839, hole_after=(48, 0.6216), done=None):
    return {"route": "local", "elements": [5568, 5664], "changed": [24, 120], "changed_outside": 0, "rest_kept": True,
            "marks": [{"ordinal": 1, "kind": kind, "size_mm": [1.8998, after], "hole_round": [24, hole_after[0]],
                       "hole_mm": [1.2433, hole_after[1]]}],
            "marks_done": [done or {"ok": True, "ordinal": 1, "kind": kind, "where": "hole", "rings": 1,
                                    "size_mm": 0.6216, "source": "measured", "measured_mm": 1.2433}]}


def _result(rep, fx):
    (row,) = SM.rows_with_facts(MR.mark_rows(rep, spot_kinds=("finer", "coarser", "size")), fx)
    return row


def test_a_hole_made_finer_on_the_finished_shell_is_told_made_with_its_numbers():
    rep, fx = _rep(), _fx()
    assert SM.local_rows({"requirements": rep}, fx) == 1
    r = rep["rows"][0]
    assert r["applied"] is True and r["met"] is True and rep["met"] == 1 and rep["missed"] == 0
    said = r["delivered"]
    assert "not applied" not in said
    assert "1.9 mm -> 0.98 mm" in said and "48 elements round it (was 24)" in said and "0.62 mm each" in said
    assert "one ring" in said and "kept exactly as it was (5,544 elements)" in said
    row = _result(rep, fx)
    assert row["status"] == "done" and row["said"] == said
    assert "met - made finer there only" in MR.line(r)


def test_a_typed_size_at_a_hole_is_judged_on_the_spacing_along_its_edge():
    done = {"ok": True, "ordinal": 1, "kind": "size", "where": "hole", "rings": 1, "size_mm": 3.0, "source": "typed"}
    rep, fx = _rep("3 mm at the place you marked"), _fx("size", 2.1, (12, 2.49), done)
    SM.local_rows({"requirements": rep}, fx)
    r = rep["rows"][0]
    assert r["met"] is True and "(3 mm asked)" in r["delivered"] and "12 elements round it" in r["delivered"]
    assert _result(rep, fx)["status"] == "done"
    # (laid far off the size typed: never told done)
    rep, fx = _rep("3 mm at the place you marked"), _fx("size", 5.0, (4, 7.5), done)
    SM.local_rows({"requirements": rep}, fx)
    assert rep["rows"][0]["met"] is False and rep["missed"] == 1
    assert _result(rep, fx)["status"] == "partly"


def test_a_mark_kept_as_it_was_says_so_and_a_rebuild_keeps_its_own_rows():
    done = {"ok": True, "kept": True, "unchanged": True, "ordinal": 1, "kind": "finer", "note": SM.KEPT_WORDS}
    rep, fx = _rep(), _fx(after=1.8998, done=done)
    SM.local_rows({"requirements": rep}, fx)
    assert rep["rows"][0]["delivered"] == SM.KEPT_WORDS and rep["rows"][0]["applied"] is False
    rep = _rep()
    assert SM.local_rows({"requirements": rep}, {**_fx(), "route": "rebuild"}) == 0
    assert rep["rows"][0]["delivered"] == NOT_APPLIED
    assert SM.local_rows(None, _fx()) == 0 and SM.local_rows({"requirements": rep}, None) == 0


def test_finish_on_the_local_route_tells_the_marks_row_from_the_mesh_it_made():
    mesh = RT._consistent(_round_hole_plate()[0])
    h = SM.hole_at(mesh, (6.0, 6.0, 0.0), 2.0)
    rim = float(np.max(np.linalg.norm(mesh.xyz[h["nodes"]][:, :2] - (6, 6), axis=1)))
    spot = {"ordinal": 1, "ask": {"kind": "finer"}, "center_m": [(6.0 + rim + 0.3) / 1000.0, 0.006, 0.0],
            "radius_m": 0.001, "picked": False, "faces": [], "change_of": "J1", "words": "make it finer here"}
    change = {"job": "J1", "marks": [spot], "other_notes": 0}
    new, info = SM.local(mesh, None, change)
    assert info["route"] == "local" and new is not None
    applied, rec = {"requirements": _rep()}, {}
    SM.finish(rec, {"change": change, "parent": mesh, "mesh": new, "local": info}, new, applied)
    r = applied["requirements"]["rows"][0]
    assert rec["mark_change"]["rest_kept"] and r["applied"] is True and "not applied" not in r["delivered"]
    assert f"elements round it (was {h['count']})" in r["delivered"]


def test_a_holes_rim_count_is_the_multiple_of_four_nearest_the_size_asked():
    per = np.pi * 9.53
    assert RT.rim_count_for(per, 3.0) == 12            # 2.5 mm each, not 8 at 3.7 mm
    assert RT.rim_count_for(per, 0.6216) == 48
    assert RT.rim_count_for(per, 1.2433) == 24
    assert RT.rim_count_for(per, 50.0) == 4
    for size in (0.3, 0.9, 1.7, 2.2, 4.1, 6.0):
        n = RT.rim_count_for(per, size)
        assert n % 4 == 0 and all(abs(np.log(per / n / size)) <= abs(np.log(per / k / size)) + 1e-12
                                  for k in (n - 4, n + 4) if k >= 4)
