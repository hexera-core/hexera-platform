# Responsibility: Verify BODY BY BODY AT THE BUDGET'S END (cad/midsurface OUT_OF_TIME_WHY): on a part of several
# bodies, a body still joining when the work budget runs out is given back unshelled and said in plain words; every
# body joined by then keeps its shell. And the plain words of a part the extraction's deadline stopped whole.
# Boundaries: parts built in the test (tests/shell_fixtures.py); the real extraction, one body's join held up.
from __future__ import annotations

import time

import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from tests import shell_fixtures as sf  # noqa: E402

from meshpipeline.cad import midsurface as ms  # noqa: E402
from meshpipeline.engines import shell_run  # noqa: E402


def test_a_body_still_joining_at_the_budgets_end_is_given_back_and_the_others_keep_their_shells(monkeypatch):
    real = ms._join_straight

    def slow_for_part_2(mine, solid, fuzzy, notes, body):
        if body == "Part_2":
            time.sleep(600)            # (stopped with its worker at the budget's end)
        return real(mine, solid, fuzzy, notes, body)

    monkeypatch.setattr(ms, "_join_straight", slow_for_part_2)
    started = time.monotonic()
    rec, surface = ms.extract(sf.two_plates_assembly(), mm_per_unit=1.0, budget_s=20.0)
    assert time.monotonic() - started < 120.0
    by = {b["body"]: b for b in rec["bodies"]}
    assert by["Part_1"]["verdict"] == "shell"
    assert by["Part_2"]["verdict"] == "solid" and by["Part_2"].get("out_of_time")
    assert "ran out of time" in by["Part_2"]["why"]
    assert any(n.startswith("Part_2 ran out of time for the mid-surface") and "the other body is a shell" in n
               for n in rec["notes"])
    assert rec["surface_faces"] and ms._faces(surface)          # Part_1's shell is kept

    run: dict = {}
    shell_run._again(run, rec)
    assert run["out_of_time"]["bodies"] == ["Part_2"]
    assert "Part_2 ran out of time for the mid-surface" in run["out_of_time"]["words"]
    assert "is not in this shell mesh" in run["out_of_time"]["words"]


def test_the_words_of_a_whole_part_stopped_by_the_deadline_say_the_solid():
    why = ms.whole_part_out_of_time(1800.0)
    assert why == "the mid-surface ran out of time (30 min); meshing the part as solid instead"
    said = shell_run.words({"made": False, "why": why})
    assert said == f"No shell mesh was made: {why}."


def test_out_of_time_words_name_the_bodies_plainly():
    assert ms.out_of_time_words(["Plate_3", "Plate_7"], 8, 25.0) == (
        "Plate_3 and Plate_7 ran out of time for the mid-surface (25 min) and are not shelled; the other 8 are shells.")
