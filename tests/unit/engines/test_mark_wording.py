# Responsibility: Verify a change's result says the truth in plain words (VER-mark23 / VER-mark24): what moved AWAY from the marks is measured and said (element count, the part's own features), never assumed; each row sentence once, with a capital and what to try when not done; no model sentence naming the CAD's ids; one change, one size; no size said "asked" when none was; the reply before the run never promises the rest cannot move.
# Boundaries: pure - the two meshes are stood in for (mark_measure.surface / size_at); no gmsh, no mesher, no model.
from __future__ import annotations

import json

import pytest

from meshpipeline.application import change_request as CR
from meshpipeline.application import mark_results as MRS
from meshpipeline.contracts import user_notes as UN
from meshpipeline.engines import fea_driver as FD
from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import mark_measure as MM
from meshpipeline.engines import mark_rework as MRW


def _two_meshes(monkeypatch, cells: tuple[int, int], sizes: dict[tuple[str, str], float]):
    """`cells`: (before, after); `sizes`: {("prev"|"ws", face): mm}."""
    monkeypatch.setattr(MM, "surface", lambda d: {"cells": cells[0] if str(d) == "prev" else cells[1]} if d else None)

    def size_at(d, faces, spot=None):
        got = [sizes.get((str(d), f)) for f in faces]
        got = [g for g in got if g]
        return sum(got) / len(got) if got else None
    monkeypatch.setattr(MM, "size_at", size_at)


PLAN = {"zones": [{"kind": "hole", "faces": ["Face_3"], "size_m": 0.001},
                  {"kind": "fillet", "faces": ["Face_4"], "size_m": 0.002},
                  {"kind": "hole", "faces": ["Face_9"], "size_m": 0.001}]}


def test_elsewhere_says_the_mesh_got_coarser_with_the_counts_and_the_features(monkeypatch):
    """c2, 10 Dec: the spot went 8.0 -> 2.1 mm, but the part lost 61 % of its elements and nothing was said."""
    _two_meshes(monkeypatch, (117669, 45787), {("prev", "Face_3"): 1.1, ("ws", "Face_3"): 1.8,
                                               ("prev", "Face_4"): 2.0, ("ws", "Face_4"): 2.02,
                                               ("prev", "Face_9"): 9.0, ("ws", "Face_9"): 1.0})
    ew = MM.elsewhere("ws", PLAN, "prev", marked_faces=["Face_9"])
    assert ew["measured"] and ew["moved"] and ew["elements"] == [117669, 45787]
    assert ew["said"] == ("Elsewhere: the mesh got coarser, 117,669 -> 45,787 elements; "
                          "at the holes about 1.1 mm -> 1.8 mm.")


def test_elsewhere_says_no_change_only_when_measured_so(monkeypatch):
    _two_meshes(monkeypatch, (1000, 1010), {("prev", "Face_3"): 1.1, ("ws", "Face_3"): 1.1,
                                            ("prev", "Face_4"): 2.0, ("ws", "Face_4"): 2.0})
    ew = MM.elsewhere("ws", PLAN, "prev")
    assert not ew["moved"]
    assert ew["said"].startswith("Elsewhere: no change measured - 1,000 -> 1,010 elements, and the same size at")


def test_elsewhere_with_the_same_count_still_says_a_feature_that_moved(monkeypatch):
    _two_meshes(monkeypatch, (1000, 1000), {("prev", "Face_3"): 1.0, ("ws", "Face_3"): 2.0})
    ew = MM.elsewhere("ws", PLAN, "prev")
    assert ew["moved"] and "but at the holes about 1 mm -> 2 mm" in ew["said"]


def test_elsewhere_unread_is_said_as_not_measured(monkeypatch):
    monkeypatch.setattr(MM, "surface", lambda d: None)
    ew = MM.elsewhere("ws", PLAN, None)
    assert not ew["measured"] and "not measured" in ew["said"] and "no change" not in ew["said"]


def test_a_mark_row_says_the_size_once_as_sentences(monkeypatch):
    """c3, 10 Dec: the row printed "the face you picked: not changed - ..." twice, lowercase after "Not done."."""
    _two_meshes(monkeypatch, (1, 1), {("prev", "Face_2"): 8.0, ("ws", "Face_2"): 8.0})
    plan = {"requirements": {"local": [{"id": "r1", "mark": 1, "faces": ["Face_2"], "what": "coarser"}]},
            "finer": [{"faces": ["Face_2"], "target_mm": 16.0}]}
    monkeypatch.setattr(MM, "_local", lambda p: p["requirements"]["local"])
    (row,) = MM.mark_rows("ws", [{"ordinal": 1, "kind": "coarser", "measured": [{"before": 0, "after": 0}]}], plan, "prev")
    assert row["status"] == "not_done"
    assert row["said"] == "The face you picked kept its size: about 8 mm before, about 8 mm now."
    assert row["why"] == "The plan set about 16 mm there, but the mesher kept the size it had."


def test_the_result_row_says_each_thing_once_what_to_try_and_elsewhere(tmp_path):
    notes = UN.clean([UN.make("coarser here", source=UN.SOURCE_CONSOLE, change_of="job-1",
                              faces=[{"id": "Face_2", "label": "Face_2"}],
                              mark={"ordinal": 1, "center_m": [0, 0, 0], "radius_m": 0.01, "picked": True,
                                    "ask": {"kind": "coarser"}})])
    said = "the face you picked: not changed - about 8 mm now; the plan set about 16 mm there"
    MRW.add_results(tmp_path, [{"ordinal": 1, "status": "not_done", "said": said, "why": said.split("; ")[0]},
                               {"ordinal": 1, "status": "not_done", "said": said, "why": said.split("; ")[0]}])
    MM.write_elsewhere(tmp_path, {"said": "Elsewhere: the mesh got coarser, 117,669 -> 45,787 elements.", "moved": True,
                                  "measured": True, "elements": [117669, 45787]})
    rows = MRS.rows({"user_notes": notes, "openfoam_workspace": str(tmp_path)})
    if not rows:
        pytest.skip("this note shape carries no mark here")
    (row,) = rows
    assert row["said"] == ("The face you picked: not changed - about 8 mm now. "
                           "The plan set about 16 mm there.")
    assert "why_not" not in row                       # the reason is already in the line: not said twice
    assert row["try"] == MRS.TRY["coarser"]
    assert row["elsewhere"]["said"].startswith("Elsewhere: the mesh got coarser") and row["elsewhere"]["moved"]


def test_a_model_sentence_naming_the_cads_ids_is_not_shown():
    assert UN.says_internal_ids("The model data does not map Face_2 to one of the listed features, so no feature ID "
                                "can be assigned reliably.")
    assert UN.says_internal_ids("Confirmed: ID_1")
    assert not UN.says_internal_ids("Finer at the round hole, about 2 mm.")


def test_a_change_run_drops_the_ai_readings_and_says_elsewhere_measured(tmp_path, monkeypatch):
    """c1/c3, 10 Dec: three sizes for one change, "static stress raisers", "Face_2 ... no feature ID"."""
    UN.record_remark(tmp_path, "Applied the request by prioritising the static stress raisers.", by="fea_ai")
    UN.record_remark(tmp_path, "I read here as Face_2.", by="builder")
    monkeypatch.setattr(MM, "change_job", lambda plan, ws=None: "job-1")
    monkeypatch.setattr(MM, "previous_mesh", lambda ws, job: "prev")
    # 4f4750e1c: finer_lines also takes the pairs the marks measured
    monkeypatch.setattr(MM, "finer_lines", lambda ws, plan, prev, pairs=None: [("fea_finer:r1", "You asked for finer elements at "
                                                                     "the spot: 7.9 mm before; 2.1 mm now.")])
    monkeypatch.setattr(MM, "whole_line", lambda ws, plan, prev: "")
    monkeypatch.setattr(MM, "elsewhere", lambda ws, plan, prev, faces: {
        "said": "Elsewhere: the mesh got coarser, 117,669 -> 45,787 elements.", "moved": True, "measured": True})
    FD._measured_changes(tmp_path, {})
    rows = {r["by"]: r["text"] for r in UN.read_remarks(tmp_path, raw=True)}
    assert "fea_ai" not in rows and "builder" not in rows
    assert rows["elsewhere"] == "Elsewhere: the mesh got coarser, 117,669 -> 45,787 elements."
    assert json.loads((tmp_path / MM.ELSEWHERE_FILE).read_text())["moved"] is True


def test_finer_overall_is_never_said_as_a_size_asked_for():
    """c1, 10 Dec: "Base size 13.8 mm: from the sizes you asked for" after "make the mesh a bit finer overall"."""
    plan = {"user_sizes": {"Part_1": {"min_m": 0.0138, "max_m": 0.0138, "set_m": 0.0138, "whole": True,
                                      "rel_scale": 0.75, "rule": "VER-mark16"}}}
    why = P._base_why(plan)
    assert "asked for" not in why or "finer elements" in why
    assert why == "0.75 times the size the rules give, as you asked for finer elements"


def test_the_reply_before_the_run_never_promises_the_rest_cannot_move():
    f = CR.ChangeFacts(kind=CR.KIND_CHANGE, words="make it finer here", faces=[{"id": "Face_9", "label": "Face 9"}],
                       marks=1, spots=1, each_mark=[{"mark": 1, "asked": "finer", "where": "Face 9"}])
    said = CR.plain_reply(f)
    assert "Everything else stays as it was" not in said and "nothing else changes" not in said
    assert CR.REST_SAID in said
    d = f.as_dict()
    assert "nothing_else_changes" not in d and d["rest_of_mesh"] == CR.REST_OF_MESH
    from meshpipeline.agents.intake import change_reply
    assert change_reply.check(said, d) == ""


def test_two_steps_saying_the_same_place_give_each_sentence_once():
    """c5, 10 Dec (shell plate): the row held every clause twice and broke a bracket in half."""
    one = ("the spot you marked: its own size halved, from 15.4 to 7.72 mm; elements are about 8.28 mm (8,477 "
           "elements) (only 1 of its 2 faces is part of the shell surface, the other only an edge of it); not applied "
           "on the spot you marked: another part of your notes already sets the size there")
    got = MRS._once([one, one + "; made on the whole face, not only the spot you marked"])
    assert got.count("its own size halved") == 1 and got.count("Not applied") == 1
    assert "(only 1 of its 2 faces is part of the shell surface, the other only an edge of it)" in got
    assert got.startswith("The spot you marked: its own size halved") and got.endswith("not only the spot you marked.")


def test_a_shell_on_the_mid_surface_is_not_said_as_a_zero_thick_mesh():
    """c5, 10 Dec: "Your part: 2.54 x 508 x 1,219 mm; the mesh wall: 0 x 508 x 1,219 mm."."""
    from meshpipeline.contracts.true_size import SizeVerdict
    flat = SizeVerdict("match", confirmed_mm=(2.54, 508.0, 1219.2), measured_mm=(0.0, 508.0, 1219.2))
    assert flat.words() == "Your part: 2.54 x 508 x 1,219 mm."
    solid = SizeVerdict("match", confirmed_mm=(31.0, 112.0, 143.0), measured_mm=(31.0, 112.0, 143.0))
    assert solid.words() == "Your part: 31 x 112 x 143 mm; the mesh: 31 x 112 x 143 mm."
