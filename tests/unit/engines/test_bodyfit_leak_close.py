"""INT-tmp13: a leak through an unmarked hole in the hex core's internal staging - a hole no wider than the wall cell
there is closed for the run, staged again once and told as a problem to fix; a wider one stops with its one-click way
forward (INT-tmp45) and the two stage stickers it proposes.
INT-tmp12 for the wrap's way out (b001_075's seed in a wall cube). Synthetic pipes only (millimetres)."""
from __future__ import annotations

import asyncio
import json
import math
import sys
import types

import numpy as np
import pytest

from meshpipeline.cad.inside_space import leak_test
from meshpipeline.cad.internal_surface import InternalSurfaceError
from meshpipeline.engines.bodyfit import leak_close as LC

R, L, N, DZ = 50.0, 400.0, 64, 2.5
PATCHES = [{"name": "in", "type": "inlet", "diameter_mm": 100.0, "near_mm": [0, 0, 0]},
           {"name": "out", "type": "outlet", "diameter_mm": 100.0, "near_mm": [0, 0, L]},
           {"name": "wall", "type": "wall"}]


def _pipe(hole_segments: int, hole_rings: int):
    """A pipe (radius 50, 400 long, along z) capped at both ends, with a hole of `hole_segments` x `hole_rings` cells
    cut in its side at mid-length, facing +x."""
    M = int(L / DZ)
    ang = 2 * math.pi * (np.arange(N) + 0.5 - hole_segments / 2.0) / N
    ring = lambda k: np.stack([R * np.cos(ang), R * np.sin(ang), np.full(N, k * DZ)], axis=1)  # noqa: E731
    T = []
    mid = M // 2 - hole_rings // 2
    for k in range(M):
        a, b = ring(k), ring(k + 1)
        for j in range(N):
            if j < hole_segments and mid <= k < mid + hole_rings:
                continue
            j2 = (j + 1) % N
            T += [[a[j], a[j2], b[j2]], [a[j], b[j2], b[j]]]
    lids = np.zeros(len(T) + 2 * N, bool)
    lids[len(T):] = True
    for z in (0.0, L):
        r = ring(int(z / DZ))
        c = np.array([0, 0, z])
        T += [[c, r[j], r[(j + 1) % N]] for j in range(N)]
    tri = np.asarray(T, float)
    V, inv = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
    return V, inv.reshape(-1, 3), lids


def _stop_of(hole_segments: int, hole_rings: int) -> InternalSurfaceError:
    """The surface staging's stop for that pipe, as cad/internal_surface raises it (the leak test's own reading)."""
    V, F, lids = _pipe(hole_segments, hole_rings)
    leak, _f = leak_test(V, F, np.array([0.0, 0.0, L / 2]), cells=2_000_000, lids=lids)
    assert leak is not None
    err = InternalSurfaceError("the closed fluid boundary leaks")
    err.leak = {"at_mm": [float(v) for v in leak.point], "width_mm": float(leak.width),  # type: ignore[attr-defined]
                "passage_mm": float(leak.passage)}
    return err


def _fake_problems(monkeypatch) -> list:
    import meshpipeline.contracts as contracts
    rows: list = []
    fake = types.ModuleType("meshpipeline.contracts.problems_to_fix")
    fake.add = lambda ws, words, label="", where="": rows.append((words, label, where))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "meshpipeline.contracts.problems_to_fix", fake)
    monkeypatch.setattr(contracts, "problems_to_fix", fake, raising=False)
    return rows


def _run(ws, outcomes: list):
    """LC.staged over a staging that gives `outcomes` in turn (an exception is raised, anything else returned)."""
    calls = []

    def again():
        calls.append(1)
        o = outcomes[len(calls) - 1]
        if isinstance(o, BaseException):
            raise o
        return o
    return asyncio.run(LC.staged(ws, {"intake_patches": PATCHES}, None, again)), calls


def test_small_side_hole_is_closed_staged_again_and_told_as_a_problem(tmp_path, monkeypatch):
    stop = _stop_of(1, 2)                                            # about 5 x 5 mm
    assert stop.leak["width_mm"] < 7.0 and abs(stop.leak["at_mm"][0] - R) < 5.0
    rows = _fake_problems(monkeypatch)
    rec, calls = _run(tmp_path, [stop, {"staged": True}])
    assert rec == {"staged": True} and len(calls) == 2              # staged again once
    holes = json.loads((tmp_path / "closed_holes.json").read_text())
    assert holes[-1]["rule"] == LC.RULE and abs(holes[-1]["near_mm"][0] - R) < 5.0
    assert json.loads((tmp_path / "leak_closing.json").read_text())["close_up_to_m"] > 0
    words = LC.closed_words({"width_mm": stop.leak["width_mm"], "at_mm": stop.leak["at_mm"]})
    assert rows == [(words, "a hole was closed", LC._at(stop.leak["at_mm"]))]
    assert words.startswith("A hole of ") and words.endswith("mark it as an opening if flow should pass.")
    done = json.loads((tmp_path / LC.CLOSED_FILE).read_text())
    assert done["as_problem"] is True and done["wall_cell_mm"] >= stop.leak["width_mm"]


def test_without_the_problems_record_the_closed_hole_is_a_told_note(tmp_path, monkeypatch):
    import builtins
    real = builtins.__import__

    def no_module(name, *a, **k):
        if name == "meshpipeline.contracts" and a and a[2] and "problems_to_fix" in a[2]:
            raise ImportError("no problems_to_fix")
        return real(name, *a, **k)
    stop = InternalSurfaceError("the closed fluid boundary leaks")
    stop.leak = {"at_mm": [50.0, 0.0, 200.0], "width_mm": 4.0, "passage_mm": 50.0}
    monkeypatch.setattr(builtins, "__import__", no_module)
    rec, _c = _run(tmp_path, [stop, {"staged": True}])
    monkeypatch.setattr(builtins, "__import__", real)
    from meshpipeline.contracts.user_notes import read_remarks
    assert rec == {"staged": True}
    assert any("A hole of 4 mm at (50.0, 0.0, 200.0) mm was closed" in str(r) for r in read_remarks(tmp_path))
    assert json.loads((tmp_path / LC.CLOSED_FILE).read_text())["as_problem"] is False


def test_big_side_hole_stops_with_its_one_click_way_forward(tmp_path):
    stop = _stop_of(6, 12)                                           # about 29 x 30 mm
    assert stop.leak["width_mm"] > 15.0
    with pytest.raises(LC.LeakAsked) as got:
        _run(tmp_path, [stop])
    words = str(got.value)
    assert "not marked as an opening" in words
    # INT-tmp45: what it found, then ONE sentence with its one click, in the product's click record
    assert words.endswith(LC.LEAK_WAY["words"]) and 'reply "mark the openings again"' in words.lower()
    choice = json.loads((tmp_path / LC.CHOICE_FILE).read_text())
    assert choice["choices"] == [{"label": "Mark the openings again", "send": "mark the openings again"}]
    assert choice["way_forward"] == LC.LEAK_WAY
    assert [s["role"] for s in choice["stickers"]] == ["outlet", "not_an_opening"]   # proposed on the stage
    assert choice["wall_cell_mm"] < choice["width_mm"]
    pre = json.loads((tmp_path / "preflight_refusal.json").read_text()) \
        if (tmp_path / "preflight_refusal.json").exists() else None
    from meshpipeline.engines.preflight import read_refusal
    ref = read_refusal(tmp_path)
    assert ref is not None and ref.gate == "staging" and ref.facts["leak_choice"]["choices"]
    assert ref.facts["way_forward"] == LC.LEAK_WAY                    # the ladder's one offer reads it there
    assert ref.facts["reason"] == choice["words"]                    # the finding, without the way
    assert pre is None or pre["facts"]["leak_choice"]["width_mm"] == choice["width_mm"]
    assert not (tmp_path / "closed_holes.json").exists()            # nothing closed on its own


def test_a_small_hole_that_still_leaks_after_closing_stops_with_the_choices(tmp_path, monkeypatch):
    _fake_problems(monkeypatch)
    stop = InternalSurfaceError("the closed fluid boundary leaks")
    stop.leak = {"at_mm": [50.0, 0.0, 200.0], "width_mm": 4.0, "passage_mm": 50.0}
    with pytest.raises(LC.LeakAsked) as got:
        _run(tmp_path, [stop, stop])
    assert "closed for this run, but the fluid still got out" in str(got.value)


def test_any_other_stop_is_raised_as_it_came(tmp_path):
    other = InternalSurfaceError("the surface passes through itself")
    with pytest.raises(InternalSurfaceError) as got:
        _run(tmp_path, [other])
    assert got.value is other and not isinstance(got.value, LC.LeakAsked)


def test_wall_cell_is_the_plans_law_on_the_passage_beside_the_hole():
    from meshpipeline.engines.bodyfit import internal_plan as IP
    cell, _why = LC.wall_cell_mm(50.0, PATCHES)
    assert cell == pytest.approx(2 * 50.0 / IP.CELLS_ACROSS)
    assert LC.wall_cell_mm(5000.0, PATCHES)[0] == pytest.approx(100.0 / IP.CEILING_DIVISIONS)
    assert LC.wall_cell_mm(None, PATCHES)[0] == pytest.approx(100.0 / IP.FLOOR_DIVISIONS)
    assert LC.wall_cell_mm(50.0, [{"name": "wall", "type": "wall"}])[0] is None


def test_the_wraps_leak_refusal_is_read_from_its_report(tmp_path):
    words = "The fluid inside your part gets out through a hole that is not marked as an opening."
    (tmp_path / "inside_wrap_report.json").write_text(json.dumps(
        {"refused": "leak", "users": True, "words": words,
         "record": {"refusal": {"at": [1.0, 2.0, 3.0], "width_mm": 6.0, "lid": None}}}))
    got = LC.leak_of(tmp_path, InternalSurfaceError(words))
    assert got is not None and got["from"] == "wrap" and got["width_mm"] == 6.0 and got["at_mm"] == [1.0, 2.0, 3.0]
    assert LC.leak_of(tmp_path, InternalSurfaceError("something else entirely")) is None
    (tmp_path / "inside_wrap_report.json").write_text(json.dumps(
        {"refused": "leak", "users": True, "words": words,
         "record": {"refusal": {"at": [1.0, 2.0, 3.0], "width_mm": 6.0, "lid": "out"}}}))
    assert LC.leak_of(tmp_path, InternalSurfaceError(words)) is None   # past an opening's own lid: not a hole


def test_wrap_leak_is_closed_by_a_marked_hole_only(tmp_path):
    (tmp_path / "inside_wrap_report.json").write_text("{}")
    done = LC.close_for_run(tmp_path, {"at_mm": [50.0, 0.0, 200.0], "width_mm": 5.0, "from": "wrap"})
    assert "close_up_to_mm" not in done and not (tmp_path / "leak_closing.json").exists()
    assert (tmp_path / LC.WRAP_REPORT_BEFORE).exists() and not (tmp_path / "inside_wrap_report.json").exists()


def _wrap_left_no_place(tmp_path, hole_segments: int, hole_rings: int, *, lid_at_hole: bool = False):
    """The inside wrap's leak refusal with no place (its coarser wraps and its grid gave none), its soup and seeds in
    its work folder as the wrap leaves them."""
    from meshpipeline.cad.alpha_wrap.inside_stage import WORK_DIR
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    V, F, lids = _pipe(hole_segments, hole_rings)
    wd = tmp_path / WORK_DIR
    wd.mkdir()
    write_stl(wd / "inside_soup.stl", V, F)
    np.savetxt(wd / "inside_seeds.xyz", np.array([[0.0, 0.0, 5.0], [0.0, 0.0, L - 5.0]]))
    (wd / "inside_wrap_record.json").write_text(json.dumps({"part_triangles": int((~lids).sum())}))
    ops = {"in": {"centre_mm": [0, 0, 0], "normal": [0, 0, -1], "half_mm": 50.0, "lid_radius_mm": 75.0},
           "out": {"centre_mm": [0, 0, L], "normal": [0, 0, 1], "half_mm": 50.0, "lid_radius_mm": 75.0}}
    if lid_at_hole:          # a third opening marked right on the hole: the way out is past its lid
        ops["side"] = {"centre_mm": [R, 0, L / 2], "normal": [1, 0, 0], "half_mm": 15.0, "lid_radius_mm": 22.5}
    words = "The fluid inside your part gets out through a hole that is not marked as an opening."
    (tmp_path / "inside_wrap_report.json").write_text(json.dumps(
        {"refused": "leak", "users": True, "words": words,
         "record": {"alpha_mm": 1.0, "openings": ops,
                    "refusal": {"from_opening": "in", "lid": None, "at": None, "width_mm": None}}}))
    return InternalSurfaceError(words)


def test_a_way_out_the_wrap_could_not_place_is_placed_by_the_flood_on_its_own_soup(tmp_path):
    """INT-tmp32: the wrap's leak refusal carried no place, so INT-tmp13 let it stand as a run-ending stop with no
    place for the user to mark. The flood leak test on the wrap's own soup places it; INT-tmp13 then settles it."""
    got = LC.leak_of(tmp_path, _wrap_left_no_place(tmp_path, 6, 12))
    assert got is not None and got["from"] == "wrap" and got["placed_by"] == LC.RULE_PLACED == "INT-tmp32"
    assert abs(got["at_mm"][0] - R) < 10.0 and abs(got["at_mm"][2] - L / 2) < 20.0
    assert 10.0 < got["width_mm"] < 45.0 and got["passage_mm"] is not None


def test_a_placed_wrap_way_out_is_settled_by_int_tmp13(tmp_path, monkeypatch):
    stop = _wrap_left_no_place(tmp_path, 6, 12)
    with pytest.raises(LC.LeakAsked):                                # wider than the wall cell: the stop and its way
        _run(tmp_path, [stop])
    choice = json.loads((tmp_path / LC.CHOICE_FILE).read_text())
    assert choice["from"] == "wrap" and abs(choice["at_mm"][0] - R) < 10.0
    assert [s["role"] for s in choice["stickers"]] == ["outlet", "not_an_opening"]


def test_an_unplaced_way_out_found_at_an_openings_own_lid_is_not_a_hole(tmp_path):
    assert LC.leak_of(tmp_path, _wrap_left_no_place(tmp_path, 6, 12, lid_at_hole=True)) is None
    assert LC.past_a_lid([R, 0.0, L / 2 + 3.0], {"alpha_mm": 1.0, "openings": {
        "side": {"centre_mm": [R, 0, L / 2], "normal": [1, 0, 0], "half_mm": 15.0, "lid_radius_mm": 22.5}}})
    assert not LC.past_a_lid([R, 0.0, L / 2], {"alpha_mm": 1.0, "openings": {}})


def test_a_sealed_soup_leaves_the_unplaced_stop_as_it_came(tmp_path):
    assert LC.leak_of(tmp_path, _wrap_left_no_place(tmp_path, 0, 0)) is None


@pytest.mark.parametrize("inside_mm", [0.05, 2.0])
def test_the_wraps_way_out_has_a_place_from_a_seed_beside_its_lid(inside_mm):
    """b001_075: the wrap's seeds stand just inside their lids. leak_neck searched only clearances up to the seed's own,
    so a hole wider than twice that gave no place at all (and a seed in a wall cube gave none either) - now it starts
    on the seed's own side and climbs to the passage's middle first."""
    from meshpipeline.cad.alpha_wrap.inside import leak_neck
    V, F, _l = _pipe(6, 12)
    got = leak_neck(V[F], np.array([0.0, 0.0, inside_mm]), cells=2_000_000)
    assert got is not None
    at, width = got
    assert abs(float(at[0]) - R) < 10.0 and abs(float(at[2]) - L / 2) < 15.0
    assert 10.0 < width < 45.0
