# Responsibility: Verify NOTE-37, THE CARD SAYS WHAT THE RUN DOES: a row of the model's brief some of whose places or
# settings were dropped is never "applied" (the next best, with why - set on the rest); a shell run of words that
# kept no body a shell keeps a body the user said to leave out (only the reading's "solid" gives way).
# Boundaries: plain data; no model, no run.
from __future__ import annotations

from meshpipeline.agents.intake import brief_reader as BR
from meshpipeline.application import model_spec as SPEC
from meshpipeline.contracts import model_spec as MS

SAID = "on these two, mesh at 0.5mm"
FACES = [{"id": f, "label": f"{f} · flat 10 × 10 mm", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0, 0]}}
         for f in ("Face_3", "Face_4")]
FACTS = {"bodies": [{"id": "Part_1", "name": "bracket"}]}


def test_a_row_only_some_of_whose_places_were_matched_is_the_next_best_with_why():
    raw = [{"about": {"kind": "face", "ids": ["Face_3", "Face_999"], "name": "two faces"}, "point": "0.5 mm there.",
            "weight": "stated", "quote": SAID, "status": "applied",
            "set": [{"path": "faces.Face_3.size_mm", "value": 0.5}, {"path": "faces.Face_999.size_mm", "value": 0.5}]}]
    rows, counts = BR.checked_rows(raw, [{"text": SAID, "faces": FACES[:1]}], FACTS)
    (row,) = rows
    assert counts["dropped_sets"] == 1 and row["status"] == "next_best" and row["why"] == BR.PART_PLACED_WHY
    assert [s["path"] for s in row["set"]] == ["faces.Face_3.size_mm"]
    # every place matched: applied, as before
    raw[0]["about"]["ids"], raw[0]["set"] = ["Face_3"], raw[0]["set"][:1]
    (row,), _ = BR.checked_rows(raw, [{"text": SAID, "faces": FACES[:1]}], FACTS)
    assert row["status"] == "applied"


def test_a_brief_row_with_a_setting_the_model_does_not_take_is_not_applied_whole():
    raw = [{"about": {"kind": "model"}, "point": "5 mm and a mystery knob.", "quote": "5 mm, knob 3",
            "status": "applied", "set": [{"path": "options.global_size_mm", "value": 5},
                                         {"path": "options.no_such_knob", "value": 3}]}]
    (row,) = MS.brief_rows(raw)
    assert row["status"] == "next_best" and row["why"] == MS.PART_SET_WHY and len(row["set"]) == 1


def test_a_shell_run_keeps_a_body_the_user_said_to_leave_out():
    spec = {"bodies": {"Part_1": {"treatment": "solid"}, "Part_2": {"treatment": "leave_out"}}}
    out = SPEC.for_shell_run(spec)
    assert "treatment" not in out["bodies"]["Part_1"] and out["bodies"]["Part_2"]["treatment"] == "leave_out"
