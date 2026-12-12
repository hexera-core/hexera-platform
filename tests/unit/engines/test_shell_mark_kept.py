"""VER-shmark7 (c05 / c11, 10 Dec): a shell spot beside a hole goes to the local route by default, snaps to the hole
when it lists the hole's wall, lays the washer again with one ring, and a mark that cannot be made leaves the finished
mesh as it was there (said once, in plain words) - never the whole plate meshed again."""
import numpy as np
from tests.unit.engines.test_shell_region_tools import _round_hole_plate

from meshpipeline.contracts import user_notes as un
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import shell_mark as SM
from meshpipeline.engines.gmsh import shell_region_tools as RT


def _plate():
    mesh, _n0 = _round_hole_plate()
    return RT._consistent(mesh)


def _spot(centre, r_mm, kind="finer", faces=(), **ask):
    return {"ordinal": 1, "ask": {"kind": kind, **ask}, "center_m": [c / 1000.0 for c in centre],
            "radius_m": r_mm / 1000.0, "picked": False, "faces": list(faces), "change_of": "J1", "words": ""}


def test_the_local_route_is_on_unless_switched_off(monkeypatch):
    monkeypatch.delenv("SHELL_LOCAL_REWORK", raising=False)
    assert SM.mode() == "on"
    monkeypatch.setenv("SHELL_LOCAL_REWORK", "off")
    assert SM.mode() == "off"
    monkeypatch.setenv("SHELL_LOCAL_REWORK", "anything")
    assert SM.mode() == "on"


def test_a_spot_beside_a_hole_lays_the_washer_again_with_one_ring_and_nothing_far_moves():
    mesh = _plate()
    h = SM.hole_at(mesh, (6.0, 6.0, 0.0), 2.0)
    rim = float(np.max(np.linalg.norm(mesh.xyz[h["nodes"]][:, :2] - (6, 6), axis=1)))
    new, info = SM.local(mesh, None, {"marks": [_spot((6.0 + rim + 0.3, 6.0, 0.0), 1.0)]})
    assert info["route"] == "local" and info["marks"][0]["where"] == "hole", info
    assert SM.hole_at(new, (6.0, 6.0, 0.0), 2.0)["count"] > h["count"]
    C = SM.centres(mesh)
    assert all(np.linalg.norm(C[e][:2] - (6, 6)) < 6.0 for e in info["region"])


def test_a_spot_listing_the_holes_wall_snaps_to_it_from_further_out(monkeypatch):
    mesh = _plate()
    h = SM.hole_at(mesh, (6.0, 6.0, 0.0), 2.0)
    rim = float(np.max(np.linalg.norm(mesh.xyz[h["nodes"]][:, :2] - (6, 6), axis=1)))
    centre = (6.0 + rim + 2.0, 6.0, 0.0)
    here = SM.size_at(mesh, centre, 1.0) or 0.0
    centre = (6.0 + rim + 2.0 * max(1.0, 0.5 * here), 6.0, 0.0)
    mids = {"M1": ["Face_1"]}
    seen = []
    monkeypatch.setattr(SM, "_apply", lambda m, _c, name, args, limit_s=240.0: (
        seen.append(name), RT.ToolResult(False, m, note="x"))[1])
    _m, info = SM._one_mark(mesh, None, _spot(centre, 1.0, faces=["Face_1"]), mids)
    assert info.get("where") != "hole"                                   # the panel alone: not the hole
    _m, info = SM._one_mark(mesh, None, _spot(centre, 1.0, faces=["Face_1", "Face_7"]), mids)
    assert info.get("where") == "hole" and seen[-1] == "hole_size"       # Face_7: the hole's wall, no mid-face


def test_a_mark_that_cannot_be_made_keeps_the_mesh_there_and_says_so_once(monkeypatch):
    mesh = _plate()
    monkeypatch.setattr(SM, "_one_mark", lambda cur, _cad, m, _mids: (cur, {"ok": False, "kind": "finer",
                                                                            "ordinal": 1, "note": "skewed rows"}))
    new, info = SM.local(mesh, None, {"marks": [_spot((1.0, 1.0, 0.0), 1.0)]})
    assert new is mesh and info["route"] == "local" and info["region"] == []
    done = info["marks"][0]
    assert done["kept"] and done["note"] == SM.KEPT_WORDS and "skewed" not in done["note"]
    fx = {"marks": [{"ordinal": 1, "kind": "finer", "size_mm": [1.7, 1.7]}], "marks_done": [done]}
    (row,) = SM.rows_with_facts([{"ordinal": 1, "kind": "finer"}], fx)
    assert row["status"] == "not_done" and row["said"] == SM.KEPT_WORDS


def test_a_requirement_row_said_twice_is_told_once():
    r = {"asked": "finer elements at the place you marked", "delivered": "about 1.5 mm there now", "met": False}
    rep = MR.finish_report([dict(r), dict(r), {**r, "asked": "a size"}], 100, "")
    assert len(rep["rows"]) == 2 and rep["missed"] == 2


def test_the_notes_line_is_plain_words():
    for engines in ([], ["tetrahedral or shell mesh"]):
        said = un.given_remark(engines)
        assert "every step" not in said and "no step reported" not in said
