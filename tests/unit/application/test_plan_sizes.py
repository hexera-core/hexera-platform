# Responsibility: Verify VIEW-2 - the Sizes view's per-face size is planned_at's for the same face (one reading of
# the plan, never a second calculation), the words say why in plain words with no zone ids, a whole-part size the user
# typed shows as held, the plan's thinnest walls and smallest holes are marked on their faces, a big face map is merged
# with every triangle keeping its face, and a part with no plan gets no view.
# Boundaries: made-up plans and face maps; nothing is stored or read.
from __future__ import annotations

import base64

import numpy as np

from meshpipeline.application import mesh_lookup as ML
from meshpipeline.application import plan_sizes as PS
from meshpipeline.cad.face_map import FaceMap


def _plan(**extra) -> dict:
    return {"base_size_m": 0.004, "zones": [
        {"id": "Z1", "kind": "wall", "faces": ["Face_1", "Face_2"], "size_m": 0.0015, "thickness_m": 0.003,
         "rule": "PLAN-fea-1", "why": "wall on Face_1"},
        {"id": "Z2", "kind": "hole", "faces": ["Face_2"], "size_m": 0.00118, "radius_m": 0.00225, "rule": "PLAN-fea-2"},
        {"id": "Z3", "kind": "fillet", "faces": ["Part_2_Face_4"], "size_m": 0.002, "radius_m": 0.005},
        {"id": "Z4", "kind": "wall_spot", "faces": ["Face_12"], "size_m": 0.0009, "thickness_m": 0.0018},
        {"id": "Z5", "kind": "corner", "faces": ["Face_3"], "size_m": 0.0},           # no size: the base holds
        {"id": "Z6", "kind": "hole", "faces": ["Face_9"], "size_m": 0.003, "radius_m": 0.004}],
        **extra}


def _face_map(names: list[str]) -> FaceMap:
    """One unit square per face, side by side along x, two triangles each."""
    xyz, tris, label = [], [], []
    for k, _ in enumerate(names):
        o = len(xyz)
        xyz += [(k, 0, 0), (k + 1, 0, 0), (k + 1, 1, 0), (k, 1, 0)]
        tris += [(o, o + 1, o + 2), (o, o + 2, o + 3)]
        label += [k, k]
    f = len(names)
    return FaceMap(xyz=np.asarray(xyz, np.float32), tris=np.asarray(tris, np.int32), label=np.asarray(label, np.int32),
                   names=list(names), kind=["plane"] * f, radius_mm=np.full(f, np.nan), area_m2=np.ones(f),
                   centroid_m=np.asarray([(k + 0.5, 0.5, 0.0) for k in range(f)]), normal=np.tile([0.0, 0, 1], (f, 1)),
                   extent_mm=np.ones((f, 2)), flat=np.ones(f, bool), scale_to_m=1.0, basis="cad")


NAMES = ["Face_1", "Face_2", "Face_3", "Face_12", "Part_2_Face_1", "Part_2_Face_4", "Face_9", "Face_40"]


def test_every_faces_size_is_planned_at_for_that_face():
    plan = _plan()
    got = PS.face_sizes(plan, NAMES)
    for name in NAMES:
        one = ML.planned_at(plan, [{"id": name}])["faces"][name]
        # the face's ONE size and what sets it (CHAT-N5): the same zone here as there
        assert got[name]["size_mm"] == one["planned_size_mm"], name
        if got[name]["zone"] is None:
            assert "planned_from" in one, name
        else:
            assert got[name]["zone"]["kind"] == one["set_by"]["kind"], name
            # and it is the finest of every zone reaching the face, when all of them are asked for
            every = ML.planned_at(plan, [{"id": name}], all_zones=True)["faces"][name]["plan_zones"]
            assert every[0]["kind"] == got[name]["zone"]["kind"] and every[0]["size_mm"] == got[name]["size_mm"], name
    # the payload the stage gets carries the same numbers, face by face
    built = PS.build(plan, _face_map(NAMES))
    assert {f["id"]: f["size_mm"] for f in built["faces"]} == {
        n: ML.planned_at(plan, [{"id": n}])["faces"][n]["planned_size_mm"] for n in NAMES}
    assert built["min_mm"] == 0.9 and built["max_mm"] == 4.0


def test_the_line_says_the_size_and_why_in_plain_words():
    plan = _plan()
    built = {f["id"]: f["line"] for f in PS.build(plan, _face_map(NAMES))["faces"]}
    assert built["Face_2"] == "{mm:1.18} - set by the {mm:4.5} hole"
    assert built["Face_1"] == "{mm:1.5} - set by the {mm:3} wall"
    assert built["Face_12"] == "{mm:0.9} - set by a {mm:1.8} thin spot"
    assert built["Part_2_Face_4"] == "{mm:2} - set by the {mm:5} fillet"
    assert built["Face_40"] == "{mm:4} - the part's overall size"
    assert built["Face_3"] == "{mm:4} - the part's overall size"
    for text in built.values():
        assert "Z" not in text and "PLAN" not in text and "Face" not in text


def test_a_size_typed_for_the_whole_part_shows_as_held():
    plan = _plan(with_your_notes=True, whole_mm=[5.0, 5.0], base_size_m=0.005)
    built = PS.build(plan, _face_map(NAMES))
    lines = {f["id"]: f["line"] for f in built["faces"]}
    assert lines["Face_40"] == "{mm:5} - the size you typed for the whole part"
    assert built["held"] == "Held at your {mm:5}"
    assert "held" not in PS.build(_plan(), _face_map(NAMES))


def test_the_thinnest_walls_and_smallest_holes_are_marked_on_their_faces():
    marks = PS.build(_plan(), _face_map(NAMES))["marks"]
    walls = [m for m in marks if m["kind"] == "wall"]
    holes = [m for m in marks if m["kind"] == "hole"]
    assert [m["words"] for m in walls] == ["{mm:1.8} wall", "{mm:3} wall"]
    assert [m["words"] for m in holes] == ["{mm:4.5} hole", "{mm:8} hole"]
    # on the face itself: the 1.8 mm spot is on Face_12, the fourth square (x 3..4)
    assert 3.0 < walls[0]["at_m"][0] < 4.0 and 0.0 < walls[0]["at_m"][1] < 1.0       # inside it, not at a corner
    assert walls[0]["at_m"][2] == 0.0


def test_the_triangles_carry_their_face_and_a_big_map_keeps_every_face():
    fm = _face_map(NAMES)
    built = PS.build(_plan(), fm)
    face = np.frombuffer(base64.b64decode(built["face_b64"]), dtype=np.uint32)
    assert built["triangles"] == len(face) == 2 * len(NAMES)
    assert [built["faces"][i]["id"] for i in face[::2]] == NAMES
    # a dense map over the budget is merged; the faces it keeps are still told apart
    n = 60
    xs, ys = np.meshgrid(np.linspace(0, 1, n), np.linspace(0, 1, n))
    xyz = np.c_[xs.ravel(), ys.ravel(), np.zeros(n * n)]
    tris = []
    for j in range(n - 1):
        for i in range(n - 1):
            a = j * n + i
            tris += [(a, a + 1, a + n + 1), (a, a + n + 1, a + n)]
    tris = np.asarray(tris)
    label = (xyz[tris[:, 0], 0] >= 0.5).astype(np.int64)
    pts, t, lab = PS.merged(xyz, tris, label, max_triangles=800)
    assert len(t) <= 800 and set(lab.tolist()) == {0, 1}
    left = pts[t[lab == 0]].reshape(-1, 3)[:, 0]
    assert left.max() <= 0.6


def test_no_plan_no_face_map_no_view():
    assert PS.build({}, _face_map(NAMES)) is None
    assert PS.build(_plan(), None) is None
    assert PS.build({"zones": [{"kind": "hole", "faces": ["Face_99"], "size_m": 0.001}]}, _face_map(["Face_1"])) is None


def test_the_index_reads_a_part_name_as_planned_at_does():
    zones = [{"faces": ["Part_1_Face_3"]}, {"faces": ["Face_1"]}, {"faces": ["Face_10"]}]
    got = PS.zones_by_face(zones, ["Part_1", "Part_1_Face_3", "Face_1", "Face_10", "Part"])
    assert got == {"Part_1": [0], "Part_1_Face_3": [0], "Face_1": [1], "Face_10": [2], "Part": [0]}


def _served(monkeypatch, plan):
    """next_payload with the next run's plan and the face map stubbed; returns (payload, how the plan was asked)."""
    import asyncio

    from meshpipeline.application import face_pick
    asked = {}

    async def next_plan(sid, *, session=None, wait_s=None):
        asked.update(sid=sid, session=session, wait_s=wait_s)
        return plan

    monkeypatch.setattr(ML, "next_run_plan", next_plan)
    monkeypatch.setattr(face_pick, "current", lambda sid: (_face_map(NAMES), 1.0))
    return asyncio.run(PS.next_payload("S1", session="the session")), asked


def test_the_stage_is_served_the_plan_the_next_run_will_mesh(monkeypatch):
    # "2 mm on the whole part": every zone held to the typed 2 mm, one hole finer where it must be to build valid
    held = {"base_size_m": 0.002, "with_your_notes": True, "whole_mm": [2.0, 2.0], "zones": [
        {"id": "Z1", "kind": "wall", "faces": ["Face_1"], "size_m": 0.002, "thickness_m": 0.003},
        {"id": "Z2", "kind": "hole", "faces": ["Face_2"], "size_m": 0.00118, "radius_m": 0.00225}]}
    got, asked = _served(monkeypatch, held)
    # asked with the session (the notes as typed) and never waited for inside the request
    assert asked == {"sid": "S1", "session": "the session", "wait_s": 0.0}
    sizes = {f["id"]: f["size_mm"] for f in got["faces"]}
    assert sizes["Face_2"] == 1.18 and {v for k, v in sizes.items() if k != "Face_2"} == {2.0}
    assert got["min_mm"] == 1.18 and got["max_mm"] == 2.0 and got["held"] == "Held at your {mm:2}"
    assert got["with_your_notes"] is True and "before_your_notes" not in got


def test_a_typed_size_is_said_as_the_users_and_a_finer_valid_size_says_why():
    # as engines/fea_plan marks them: a wall the typed 2 mm holds coarser than the rules' 0.76 mm, a hole held at the
    # coarsest valid size (finer than the 2 mm), a fillet the typed range left as the rules sized it
    plan = {"base_size_m": 0.002, "with_your_notes": True, "whole_mm": [2.0, 2.0], "zones": [
        {"kind": "wall", "faces": ["Face_1"], "size_m": 0.002, "rule_size_m": 0.00076, "user": "Part_1",
         "thickness_m": 0.0015, "crossed": "PLAN-fea-3"},
        {"kind": "hole", "faces": ["Face_2"], "size_m": 0.00118, "rule_size_m": 0.00044, "user": "Part_1",
         "radius_m": 0.00225, "valid_held": "curve"},
        {"kind": "fillet", "faces": ["Face_3"], "size_m": 0.002, "rule_size_m": 0.002, "user": "Part_1",
         "radius_m": 0.005}]}
    lines = {f["id"]: f["line"] for f in PS.build(plan, _face_map(NAMES))["faces"]}
    assert lines["Face_1"] == "{mm:2} - the size you typed for the whole part"
    assert lines["Face_2"] == "{mm:1.18} - finer than your {mm:2}: the {mm:4.5} hole needs it to mesh validly"
    assert lines["Face_3"] == "{mm:2} - set by the {mm:5} fillet"
    assert lines["Face_40"] == "{mm:2} - the size you typed for the whole part"
    # a size asked on one place only (no size for the whole part): said as asked there
    spot = {"base_size_m": 0.004, "zones": [{"kind": "wall", "faces": ["Face_1"], "size_m": 0.0005,
                                             "rule_size_m": 0.0015, "user": "area_1", "thickness_m": 0.003}]}
    assert PS.build(spot, _face_map(NAMES))["faces"][0]["line"] == "{mm:0.5} - the size you asked for here"
    for text in lines.values():
        assert "PLAN" not in text and "Face" not in text and "Part_" not in text


def test_a_plan_still_worked_out_with_the_notes_is_pending_never_the_earlier_plan(monkeypatch):
    got, _ = _served(monkeypatch, {"pending": "pending"})
    # CHAT-N8: `pending` is what the stage reads; why, and the words it shows meanwhile, beside it
    assert got == {"pending": True, "pending_why": "pending", "words": PS.PENDING_WORKING}


def test_nothing_typed_paints_the_plan_the_card_counts_not_the_checks_own(monkeypatch):
    # dev 14 Dec (bracket, nothing typed): the legend said up to 13 mm from the check's own sizing; the run planned
    # "Base size 11.2 mm" with the team's standard and the AI step (plan_cost.stand) - the view paints the run's
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.application import plan_cost as PC
    stand = {"base_size_m": 0.0112, "zones": [{"id": "Z2", "kind": "hole", "faces": ["Face_2"], "size_m": 0.00105,
                                               "radius_m": 0.00225}]}
    monkeypatch.setattr(GC, "read_check", lambda sid: {"facts": {"sized": "yes"}})
    seen = []
    monkeypatch.setattr(PC, "stand_plan", lambda sid, facts: seen.append((sid, facts)) or stand)
    got, _ = _served(monkeypatch, {**_plan(), "no_notes": True})
    assert seen == [("S1", {"sized": "yes"})]
    assert got["min_mm"] == 1.05 and got["max_mm"] == 11.2 and "before_your_notes" not in got
    # none kept for this sizing: the check's own, as before
    monkeypatch.setattr(PC, "stand_plan", lambda sid, facts: None)
    got, _ = _served(monkeypatch, {**_plan(), "no_notes": True})
    assert got["min_mm"] == 0.9
    # notes typed: never the stand (their own plan)
    monkeypatch.setattr(PC, "stand_plan", lambda sid, facts: stand)
    got, _ = _served(monkeypatch, {**_plan(), "with_your_notes": True})
    assert got["min_mm"] == 0.9


def test_the_checks_plan_is_marked_only_when_notes_are_not_in_it(monkeypatch):
    nothing_typed, _ = _served(monkeypatch, {**_plan(), "no_notes": True})
    assert "before_your_notes" not in nothing_typed and nothing_typed["min_mm"] == 0.9
    not_costed, _ = _served(monkeypatch, _plan())
    assert not_costed["before_your_notes"] is True
    none, _ = _served(monkeypatch, {})
    assert none is None
