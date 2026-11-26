# Responsibility: Verify the job API's `simplification` section: nothing claimed for a run that did not ask, a plain
# reason for one that asked and was declined, and for one that simplified - what was removed, in the customer's words,
# with the estimated change against the budget; and that the section survives the final result's round trip.
# Boundaries: pure functions over state dicts; nothing is simplified here.
from __future__ import annotations

from meshpipeline.api.v1.simulation import simplification_section_of
from meshpipeline.application import final_result as fr_mod
from meshpipeline.pipeline.simplify_result import section

SIMPLIFIED = {
    "attempted": True, "status": "simplified", "outcome": "simplified",
    "operations": [
        {"name": "remove_feature", "feature": "hole0", "kind": "hole", "status": "kept", "estimate": -0.0002},
        {"name": "remove_feature", "feature": "hole1", "kind": "hole", "status": "kept", "estimate": 0.0001},
        {"name": "remove_feature", "feature": "blend3", "kind": "blend", "status": "kept", "estimate": -0.00005},
        {"name": "remove_feature", "feature": "blend4", "kind": "blend", "status": "rejected", "estimate": -0.004},
        {"name": "remove_feature", "feature": "slot1", "status": "skipped", "reason": "slot ends never"},
    ],
    "verification": {"accepted": ["hole0", "hole1", "blend3"], "budget": 0.001, "spent": 0.00035,
                     "estimated_change": -0.00031},
    "t0": {"volume_change": 0.0012},
}


def test_a_run_that_did_not_ask_claims_nothing():
    assert section({}) == {"asked": False, "ran": False}
    assert section({"simplify_requested": False, "simplify_attempt": SIMPLIFIED}) == {"asked": False, "ran": False}


def test_asked_but_declined_says_why_in_plain_words():
    s = section({"simplify_requested": True,
                 "simplify_attempt": {"attempted": False, "outcome": "refused", "reason": "internal words"}})
    assert s["asked"] is True and s["ran"] is False and s["outcome"] == "refused"
    assert "change the result too much" in s["said"] and "internal words" not in s["said"]
    unknown = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "new_thing"}})
    assert unknown["said"] == "The part was meshed as uploaded."
    assert section({"simplify_requested": True})["outcome"] == "not_run"


def test_a_simplified_run_lists_what_was_removed_against_the_budget():
    s = section({"simplify_requested": True, "simplify_attempt": SIMPLIFIED})
    assert s["ran"] is True and s["outcome"] == "simplified"
    assert [r["feature"] for r in s["removed"]] == ["hole0", "hole1", "blend3"]
    assert [r["kind"] for r in s["removed"]] == ["hole", "hole", "fillet"]
    assert s["removed"][0]["estimated_change_pct"] == 0.02
    assert (s["removed_count"], s["holes"], s["fillets"]) == (3, 2, 1)
    assert s["estimated_change_pct"] == 0.031 and s["budget_pct"] == 0.1
    assert s["volume_change_pct"] == 0.12
    assert s["said"] == ("Removed 2 holes and 1 fillet to make the mesh smaller and the solve faster. A local "
                         "simulation estimates the stiffness changes by 0.031% (limit 0.10%).")


def test_a_broken_record_gives_a_smaller_section_never_an_error():
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": True, "operations": "junk",
                                                                  "verification": {"estimated_change": "x"}}})
    assert s["ran"] is True and s["removed"] == [] and s["estimated_change_pct"] is None


def test_the_section_survives_the_final_result_and_is_served():
    sec = section({"simplify_requested": True, "simplify_attempt": SIMPLIFIED})
    fr = fr_mod.with_simplification(fr_mod.FinalResult(
        schema_version=max(fr_mod._READABLE_SCHEMA_VERSIONS), job_id="j", owner_id="o",
        status=fr_mod.TerminalStatus.succeeded, engine="gmsh"), sec)
    again = fr_mod.FinalResult.from_dict(fr.to_dict())
    assert again.simplification == sec
    assert simplification_section_of(again.to_dict()) == sec
    assert simplification_section_of({}) is None and simplification_section_of(None) is None

