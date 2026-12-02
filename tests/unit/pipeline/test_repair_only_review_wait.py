# Responsibility: Lock the path a repair-only run takes when its repair waits for a person: the review items the
#                 engine's result mints are rows the database accepts, the run parks (pending_review) rather than
#                 failing, its closing says what approving and keeping the original each give, and a change nobody
#                 applied is never offered as a repaired STEP.
# Boundaries: pure over dicts and the declared schema; the database write itself is the integration tier's.
"""Repair-only runs that waited for review ended FAILED (slug runs of 0057_00578564, after #558 sent every change
over 0.1 mm to review). The cause: the engine's waiting changes are review items with origin 'change_review', which
the repair_review_items CHECK constraint did not list. terminal_finalize writes the park in a savepoint and falls
back to a plain failure when the write fails, so the job read "Repair failed", the closing said "Download the
repaired STEP" for a file that was never kept, and no review screen opened."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

from meshpipeline.application import repair_review_park as park
from meshpipeline.application.final_result import render_change_review, render_standalone
from meshpipeline.persistence.models import REVIEW_ITEM_ORIGINS, JobStatus, RepairReviewItem
from meshpipeline.pipeline import repair_result as RR

VERSIONS = Path(__file__).resolve().parents[3] / "alembic" / "versions"


def _migration():
    spec = importlib.util.spec_from_file_location("_rev_0026", VERSIONS / "0026_review_item_change_origin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _waiting_result(**over) -> dict:
    """The engine's result on the prod file: every problem fixed by a broader repair that moved a face 0.921 mm,
    over the 0.1 mm auto-accept threshold."""
    base = {"engine": "v5", "outcome": "repaired", "allowed_change_mm": 0.1, "max_change_mm": 0.921,
            "needs_review": True, "auto_accepted": False,
            "problems": [{"id": f"p{n}", "type": "close_faces", "status": "fixed", "change_mm": None}
                         for n in range(1, 5)]}
    return {**base, **over}


@pytest.fixture
def review_on(monkeypatch):
    import meshpipeline.settings.cad_repair as rcfg
    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", True)


# ------------------------------------------------------------------- the rows the database accepts

def _allowed_by_model() -> set[str]:
    check = next(c for c in RepairReviewItem.__table__.constraints
                 if getattr(c, "name", "") == "ck_repair_review_items_origin")
    return set(re.findall(r"'([^']+)'", str(check.sqltext)))


def test_every_origin_the_repair_mints_is_one_the_database_accepts():
    items = RR.review_items(_waiting_result())
    assert items, "a waiting result must leave something to approve"
    allowed = _allowed_by_model()
    assert {i["origin"] for i in items} <= allowed
    assert RR.REVIEW_ORIGIN in allowed
    # the column is 16 characters wide: an origin longer than that is refused like an unknown one
    width = RepairReviewItem.__table__.c.origin.type.length
    assert all(len(o) <= width for o in REVIEW_ITEM_ORIGINS)


def test_the_migration_and_the_model_list_the_same_origins():
    rev = _migration()
    assert rev.down_revision == "0025_repair_bypass_reconcile"
    assert tuple(rev.ORIGINS) == tuple(REVIEW_ITEM_ORIGINS)
    assert set(rev.ORIGINS) == _allowed_by_model()


def test_the_migration_rewrites_only_the_origin_check(monkeypatch):
    rev = _migration()
    calls: list[tuple] = []

    class _Op:
        def drop_constraint(self, name, table, type_=None):
            calls.append(("drop", name, table, type_))

        def create_check_constraint(self, name, table, condition):
            calls.append(("create", name, table, condition))

    monkeypatch.setattr(rev, "op", _Op())
    rev.upgrade()
    assert calls[0] == ("drop", "ck_repair_review_items_origin", "repair_review_items", "check")
    assert calls[1][:3] == ("create", "ck_repair_review_items_origin", "repair_review_items")
    assert "'change_review'" in calls[1][3]
    calls.clear()
    rev.downgrade()
    assert "'change_review'" not in calls[1][3] and "'survivor'" in calls[1][3]


# ------------------------------------------------------------------------------- the run parks

def test_a_repair_only_run_waiting_for_review_parks_with_the_engines_items(review_on):
    state = {"repair_goal": {"goal": "standalone"}, "repair_review_wait": True,
             "repair_review_candidates": RR.review_items(_waiting_result()), "session_id": "s-1"}
    plan = park.plan_review(state, status=JobStatus.failed)
    assert plan is not None and plan.park and plan.geometry_session_id == "s-1"
    assert [i["origin"] for i in plan.items] == [RR.REVIEW_ORIGIN]


def test_bypass_skips_the_park_as_before(review_on):
    state = {"repair_goal": {"goal": "standalone", "auto_accept_repairs": True},
             "repair_review_candidates": RR.review_items(_waiting_result())}
    plan = park.plan_review(state, status=JobStatus.failed)
    assert plan is not None and not plan.park


# ---------------------------------------------------------------------------- what the run says

def _section(record: dict, result: dict | None = None) -> dict:
    state = {"repair_goal": {"goal": "standalone"},
             "repair_attempt": {"attempted": True, "result": {**record, "engine_result": result or _waiting_result()}}}
    return RR.section(state, choice="standalone")


def test_a_parked_repair_only_run_closes_with_the_review_never_a_download(review_on):
    from meshpipeline.application import final_result as fr

    sec = _section({"needs_review": True, "waiting_for_review": True, "applied": False})
    assert sec["waiting_for_review"] and sec["applied"] is False
    result = fr.with_repair(fr.with_review_parked(fr.build_final_result(
        job_id="00000000-0000-4000-8000-000000000001", owner_id="o", status=fr.TerminalStatus.failed,
        engine="gmsh", purpose="structural", dimensionality="3D", requested_mesh_fidelity="",
        effective_mesh_fidelity="", mesh_fidelity_source="", fidelity_policy_version="",
        approved_snapshot_id="", executor_success=False, reviewer_verdict="", failed_gate="",
        api_failure="", attempts=0, attempts_max=1, attempts_made=0, required_ready=False,
        delivered_types=[], optional_warnings=[]), 1), sec)
    text = fr.render_message(result)
    assert "waiting for your review" in text and "0.921 mm" in text and "0.1 mm" in text
    assert "Approve them and we'll give you the repaired STEP, or keep your original file." in text
    assert "Download" not in text


def test_a_change_nobody_applied_is_never_offered_as_a_repaired_step():
    waiting = render_standalone(_section({"needs_review": True, "waiting_for_review": True, "applied": False}))
    kept = render_standalone(_section({"needs_review": True, "applied": False, "declined_by_person": True}))
    off = render_standalone(_section({"needs_review": True, "applied": False}))
    for text in (waiting, kept, off):
        assert "Download the repaired STEP" not in text and "unchanged" in text
    assert "You kept your original CAD" in kept
    # reaching render_standalone while waiting means the park was NOT saved: no review is promised
    assert "could not set up the review" in waiting and "Approve" not in waiting
    # an approved, applied repair still hands the file back
    approved = render_standalone(_section({"needs_review": True, "applied": True, "accepted_by_person": True}))
    assert "Download the repaired STEP" in approved


def test_the_section_says_the_person_kept_their_original():
    assert _section({"applied": False, "declined_by_person": True})["declined_by_person"] is True
    assert _section({"applied": True})["declined_by_person"] is False


def test_the_review_words_are_plain():
    from meshpipeline.contracts.repair_plain import leaks
    for text in (render_change_review({"choice": "standalone", "max_change_mm": 0.921, "review_threshold_mm": 0.1}),
                 render_change_review({"choice": "meshing"}),
                 *(i["message"] for i in RR.review_items(_waiting_result()))):
        assert not leaks(text), text
    # the threshold is where review starts, not a cap: the item never calls it "allowed"
    assert all("allowed" not in i["message"] for i in RR.review_items(_waiting_result(problems=[
        {"id": "p1", "type": "close_faces", "status": "fixed", "change_mm": 0.5}])))


def test_a_park_that_could_not_be_saved_closes_as_a_failure_not_a_review(review_on):
    """terminal_finalize builds two closings for a park: the saved one, and the plain failure it records when the
    review rows cannot be written. Only the saved one may ask the person to approve anything."""
    import dataclasses

    from meshpipeline.application.terminal_finalize import TerminalAssembly, build_terminal_result
    from meshpipeline.persistence.models import FailedReason

    sec = _section({"needs_review": True, "waiting_for_review": True, "applied": False})
    plan = park.plan_review({"repair_goal": {"goal": "standalone"}, "repair_review_wait": True,
                             "repair_review_candidates": RR.review_items(_waiting_result()),
                             "session_id": "s-1"}, status=JobStatus.failed)
    parked = TerminalAssembly(job_id="00000000-0000-4000-8000-000000000002", owner_id="o",
                              status=JobStatus.pending_review, failed_reason=None, repair=sec,
                              review_plan=plan)
    saved = build_terminal_result(parked, delivered_types=[]).closing_message
    assert "waiting for your review" in saved and "Approve them" in saved

    plain = build_terminal_result(
        dataclasses.replace(parked, status=JobStatus.failed, review_plan=None,
                            failed_reason=next(iter(FailedReason))),
        delivered_types=[]).closing_message
    assert "could not set up the review" in plain and "unchanged" in plain
    assert "Approve" not in plain and "Download the repaired STEP" not in plain
