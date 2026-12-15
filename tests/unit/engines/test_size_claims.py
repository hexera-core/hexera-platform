# Responsibility: A size bound the engineer says about a built mesh is true of its measured sizes, and no build id
# reaches the user (live run 2, 15 Dec: "less than 1.5 mm everywhere" with a 2.32 mm largest element; "sizes only
# reach about 2-3 mm" with a 4.96 mm one; "b6" and "b9" in a reply).
# Boundaries: engines/size_claims and the engineer session's reply and report checks, with a hand-made record.
from __future__ import annotations

import asyncio

from meshpipeline.engineer import session as S
from meshpipeline.engines import size_claims as B


def test_whole_mesh_bounds_are_held_to_the_measured_sizes():
    said = "That is less than 1.5 mm everywhere, as I had said; I set the plate to 1.4 mm."
    assert B.misses(said, size_min=0.36, size_max=2.32) == ["'less than 1.5 mm': the largest element measures 2.32 mm"]
    said = "Growing smoothly, sizes only reach about 2–3 mm in that room, nowhere near the 12 mm target."
    assert B.misses(said, size_min=0.36, size_max=4.96)
    assert not B.misses(said, size_min=0.36, size_max=3.05)                      # rounding is not a lie
    assert not B.misses("Every element is at least 0.3 mm everywhere.", size_min=0.358, size_max=4.96)
    assert B.misses("Every element is at least 0.5 mm everywhere.", size_min=0.358, size_max=4.96)


def test_a_part_of_the_mesh_a_typical_size_or_a_plan_is_not_held_to_the_whole():
    for said in ("On my first try the median only reached 2.37 mm, with 2 elements through the 4 mm thickness.",
                 "Nearly all elements are now 1.82 mm or smaller.", "I will keep sizes under 2 mm everywhere.",
                 "The holes are under 0.6 mm everywhere.", "Plate: capped at 1.5 mm everywhere."):
        assert not B.misses(said, size_min=0.36, size_max=4.96), said


def test_build_ids_are_named():
    assert B.build_ids("It looks like b6, not b9 (b6 again)") == ["b6", "b9"]
    assert B.without_build_ids("like b6") == "like mesh 6" and not B.build_ids("a b-spline face, 6 bolts")


def _session(tmp_path):
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    s.s["builds"]["b6"] = {"controls": [], "mesh_path": "", "numbers": {"size_mm": {"min": 0.358, "max": 2.32}}}
    s.s["delivered"] = "b6"
    s.t = {"mode": "talk", "words": "", "phase": "talk", "messages": [], "number_refusals": 0}
    s._allowed_numbers = lambda *a, **k: {1.5, 2.32}
    return s


def test_the_reply_is_sent_back_until_its_bound_is_true(tmp_path):
    s = _session(tmp_path)
    got = s._t_reply({"message": "It is less than 1.5 mm everywhere."}, S.TurnOutcome())
    assert "largest element measures 2.32 mm" in got["refused"]
    got = s._t_reply({"message": "The largest element is 2.32 mm."}, S.TurnOutcome())
    assert got[0] == {"said": True} and s.t["reply"] == "The largest element is 2.32 mm."


def test_a_build_id_is_sent_back_then_said_as_a_mesh(tmp_path):
    s = _session(tmp_path)
    got = s._t_reply({"message": "It looks like b6."}, S.TurnOutcome())
    assert "build ids (b6)" in got["refused"]
    s.t["number_refusals"] = S.NUMBER_REFUSALS
    s._t_reply({"message": "It looks like b6."}, S.TurnOutcome())
    assert s.t["reply"] == "It looks like mesh 1."           # the 1st mesh the user was given (live run 3)


def test_the_report_is_held_to_the_delivered_meshs_sizes(tmp_path):
    s = _session(tmp_path)
    s.t.update(mode="turn", phase="must_report", best="b6")
    s._allowed_numbers = lambda *a, **k: {1.5}
    s._delivering = lambda bid: {}
    got = asyncio.run(s._t_report({"message": "Sizes are under 1.5 mm everywhere."}, S.TurnOutcome()))
    assert "largest element measures 2.32 mm" in got["refused"]
