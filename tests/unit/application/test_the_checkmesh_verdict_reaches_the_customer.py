"""checkMesh's verdict on a delivered mesh reaches the customer's record and the parcel.

WHY THIS EXISTS. Job 79e1a3e4 (2026-12-16) delivered the real Corintis cold plate at 279,286,964
cells. Both of its checkMesh logs end "Failed 5 mesh checks." - 1,339,131 concave cells, 71,529 of
small determinant and 82,041 faces of small interpolation weight in the coolant; 401 concave and
16,464 of small determinant in the metal - and its own mesh_manifest.json carries
`checkmesh_verdict: "failed"` and `mesh_ok: false`.

NOTHING TOLD THE CUSTOMER. No shipped gate or declared criterion reads `checkmesh_verdict`,
`mesh_ok`, `checkmesh_failed_names` or a concave count; `quality_floor`'s only hard bar is
FATAL_TOPOLOGY and `fatal` is `[]` in both regions. The stored final_result carried
`requirement_caveats: []` and `optional_warnings: []` (read back from simulation_jobs), the
delivery parcel copies those, and the customer's prose said nothing about mesh quality at all.

THIS IS REPORTING AND NOT A BAR. Nobody has measured a mesh-quality production limit for this
engine and a threshold invented to fit this part would refuse meshes already delivered, so the
mesh is still delivered - every gate passed, it is sound - and the verdict rides with it. These
tests check that it does, that it is not overstated, and that nothing about the verdict machinery
moved.
"""
from __future__ import annotations

import pytest

from meshpipeline.application.delivery_manifest import build as build_parcel
from meshpipeline.application.delivery_manifest import mesh_quality
from meshpipeline.application.final_result import (
    MESH_QUALITY_SHORT,
    RunOutcome,
    build_final_result,
    mesh_quality_caveat,
    render_message,
)
from meshpipeline.persistence.models import JobStatus

#: job 79e1a3e4's own quality block, the keys this file reads
PLATE_QUALITY: dict = {
    "cells": 279286964, "fatal": [], "mesh_ok": False, "checkmesh_verdict": "failed",
    "checkmesh_failed_names": [
        "fluid:***Error in face tets: 2 faces with low quality or negative volume "
        "decomposition tets.",
        "fluid:***Cells with small determinant (< 0.001) found, number of cells: 71529",
        "fluid:***Concave cells (using face planes) found, number of cells: 1339131",
        "fluid:***Faces with small interpolation weight (< 0.05) found, number of faces: 82041",
        "fluid:***Faces with small volume ratio (< 0.01) found, number of faces: 3",
        "solid:***Error in face tets: 8 faces with low quality or negative volume "
        "decomposition tets.",
        "solid:***Cells with small determinant (< 0.001) found, number of cells: 16464",
        "solid:***Concave cells (using face planes) found, number of cells: 401",
        "solid:***Faces with small interpolation weight (< 0.05) found, number of faces: 6",
        "solid:***Faces with small volume ratio (< 0.01) found, number of faces: 11",
    ],
}


def _plate(quality: dict | None = None, **over) -> RunOutcome:
    """The delivered plate, judged on the quality block given - the real one by default. The
    override REPLACES the block rather than merging into it: a test about an absent verdict key
    cannot be written against a dict that keeps putting it back."""
    q = dict(PLATE_QUALITY if quality is None else quality)
    return RunOutcome(executor_success=True, reviewer_verdict="PASS",
                      engine="cfmesh_conjugate", quality=q, manifest={"quality": q}, **over)


def _delivered(caveats: list) -> object:
    return build_final_result(
        job_id="79e1a3e4", owner_id="o", status=JobStatus.succeeded, engine="cfmesh_conjugate",
        purpose="", dimensionality="3d", approved_snapshot_id="s", executor_success=True,
        reviewer_verdict="PASS", failed_gate="", api_failure="", attempts=1, attempts_max=4,
        required_ready=True, delivered_types=["mesh_bundle"], optional_warnings=[],
        requirement_caveats=caveats)


# #
# (1) the caveat itself
# #
def test_the_plate_gets_a_caveat_naming_the_failed_checks():
    c = mesh_quality_caveat(_plate())
    assert c is not None
    assert c["kind"] == MESH_QUALITY_SHORT and c["verdict"] == "failed"
    assert c["failed_total"] == 10
    assert [(r["region"], r["words"], r["failed"]) for r in c["regions"]] == [
        ("fluid", "coolant", 5), ("solid", "metal", 5)]
    # checkMesh's own words, quoted: these are classes this pipeline does not measure itself
    assert any("1339131" in n for n in c["regions"][0]["names"]), c["regions"][0]["names"]


#: the plate's quality block with checkMesh's own two keys taken out of it
_UNJUDGED = {k: v for k, v in PLATE_QUALITY.items()
             if k not in ("checkmesh_verdict", "checkmesh_failed_names")}


@pytest.mark.parametrize("quality, why", [
    ({**_UNJUDGED, "checkmesh_verdict": "ok", "checkmesh_failed_names": []},
     "checkMesh passed, so there is nothing to caveat"),
    ({**_UNJUDGED, "checkmesh_verdict": "passed", "checkmesh_failed_names": []},
     "bodyfit spells a pass 'passed'; one reader, one spelling table"),
    (dict(_UNJUDGED),
     "no verdict published is a different defect, and quality_floor's own tick says it"),
    ({**_UNJUDGED, "checkmesh_verdict": ""},
     "an empty verdict is an absent one, never a pass and never a failure"),
])
def test_no_caveat_when_checkmesh_held_nothing_against_the_mesh(quality, why):
    assert mesh_quality_caveat(_plate(quality=quality)) is None, why


def test_a_mesh_that_never_passed_its_gates_is_not_caveated_but_refused():
    """A caveat is for a DELIVERED mesh. A refused one is told as a refusal."""
    assert mesh_quality_caveat(_plate(failed_gate="patch_contract")) is None
    assert mesh_quality_caveat(RunOutcome(executor_success=False,
                                          quality=dict(PLATE_QUALITY))) is None
    # ...and a record that carries no quality block at all claims nothing either way
    assert mesh_quality_caveat(RunOutcome(executor_success=True, quality=None)) is None


# #
# (2) what the customer reads
# #
def test_the_customer_prose_says_which_checks_failed_and_where():
    msg = render_message(_delivered([mesh_quality_caveat(_plate())]))
    assert "Delivered with what checkMesh said about it:" in msg
    assert "5 of its own checks on the coolant and 5 on the metal" in msg
    assert "Concave cells (using face planes) found, number of cells: 1339131" in msg
    assert "a stated deviation of an unrecognized kind" not in msg


def test_the_prose_never_claims_every_mesh_quality_check_passed():
    """The closings this delivery would otherwise reach each say some form of it."""
    msg = render_message(_delivered([mesh_quality_caveat(_plate())]))
    assert "Every mesh-quality check passed" not in msg
    assert "clear this engine's quality bars" not in msg


#: A caveat of every other kind this assembly can author beside the checkMesh note
#: (application/pipeline_run._run_async: the margin caveats come off the graph state, the rest are
#: built in the same block). Each one pulls the message onto a different closing.
_BESIDE = [
    ({"direction": "upstream", "requested": 5.0, "measured": 3.2, "ruler_m": 0.01},
     "a domain-margin caveat"),
    ({"kind": "review_inconclusive", "reason": "api_failure", "attempts": 1},
     "a review-inconclusive caveat"),
    ({"kind": "review_concerns", "concerns": [{"axis": "mesh_quality", "finding": "x"}]},
     "a reviewer-concerns caveat"),
]


@pytest.mark.parametrize("other, what", [(o, w) for o, w in _BESIDE], ids=[w for _, w in _BESIDE])
def test_no_closing_claims_the_quality_checks_passed_whatever_else_is_caveated(other, what):
    """A SECOND CAVEAT MUST NOT RESTORE THE SENTENCE THIS NOTE CONTRADICTS. Keeping the kind out of
    the closing's `core` set stops it reaching a closing ALONE and nothing more: with any other
    caveat beside it the message named five failed checks per region and then closed "Every
    mesh-quality check passed" (margin) or "its cells clear this engine's quality bars" (review).
    Both are ordinary deliveries - every one of these caveats is authored in the same block."""
    msg = render_message(_delivered([other, mesh_quality_caveat(_plate())]))
    assert "checkMesh" in msg, what
    for overclaim in ("Every mesh-quality check passed",
                      "Every automatic check on the mesh passed",
                      "clear this engine's quality bars",
                      "passes all structural quality gates"):
        assert overclaim not in msg, f"{what}: {overclaim!r}"
    # ...and what is true is still said: the gates did pass and the mesh is delivered
    assert "Every gate this engine requires passed" in msg, what
    assert "Mesh generation completed successfully" in msg, what


def test_the_prose_does_not_call_a_sound_mesh_broken():
    """IT IS A SOUND GEOMETRIC DELIVERABLE AND THE WORDING HAS TO SAY SO. Every gate passed and
    neither region has a fatal topology defect; what is not trustworthy is near-wall quantities."""
    msg = render_message(_delivered([mesh_quality_caveat(_plate())]))
    assert "sound geometric deliverable" in msg
    assert "no cell is open, inverted or of negative volume" in msg
    assert "near-wall" in msg and "nothing measured here bounds that error" in msg
    # and it must not pretend to bound what nobody measured
    for overclaim in ("within tolerance", "negligible", "acceptable"):
        assert overclaim not in msg.lower(), overclaim


def test_the_caveat_is_told_before_any_success_language():
    msg = render_message(_delivered([mesh_quality_caveat(_plate())]))
    assert msg.index("checkMesh") < msg.index("Mesh generation completed successfully")


# #
# (3) the parcel on the shelf
# #
def test_the_parcel_carries_the_verdict_without_the_openfoam_logs():
    fr = _delivered([mesh_quality_caveat(_plate())]).to_dict()
    parcel = build_parcel(job_id="79e1a3e4", artifacts=[], final_result=fr)
    mq = parcel["mesh_quality"]
    assert mq["checkmesh_verdict"] == "failed"
    assert mq["failed_checks_total"] == 10
    assert [(r["words"], r["failed"]) for r in mq["regions"]] == [("coolant", 5), ("metal", 5)]
    # and the caveat is still in the caveat list, where every other reader looks for it
    assert any(c.get("kind") == MESH_QUALITY_SHORT
               for c in parcel["requirement_caveats"])


def test_a_parcel_with_nothing_against_its_mesh_says_so_as_an_empty_block():
    parcel = build_parcel(job_id="j", artifacts=[], final_result=_delivered([]).to_dict())
    assert parcel["mesh_quality"] == {}
    assert mesh_quality(None) == {} and mesh_quality({}) == {}


# #
# (4) nothing about the verdict machinery moved
# #
def test_the_caveat_is_not_a_requirement_near_miss_and_cannot_move_the_verdict():
    """VERDICT_BY_LIMITS is not flipped and `requirement_near_misses` is not borrowed: that limit
    counts the executor's measured requirement checks, which are the graph's own caveats. This one
    is authored at terminal assembly and never enters the graph state."""
    from meshpipeline.application.final_result import _near_misses
    c = mesh_quality_caveat(_plate())
    # the delivered record carries it...
    assert c in _delivered([c]).requirement_caveats
    # ...and the verdict's near-miss count reads the GRAPH's caveats, which never hold it
    assert _near_misses(_plate().requirement_caveats) == 0
    assert _plate().requirement_caveats == ()


def test_the_mesh_is_still_delivered():
    """NOT A REFUSAL. The status a mesh with this caveat gets is the status it got before."""
    fr = _delivered([mesh_quality_caveat(_plate())])
    assert fr.status is JobStatus.succeeded
    assert fr.required_ready is True
    assert fr.outcome_code == "success"
