# Responsibility: Verify the job API's `simplification` section: nothing claimed for a run that did not ask, a plain
# reason for one that asked and was declined, and for one that simplified - what was removed, in the customer's words,
# with the estimated change against the budget; and that the section survives the final result's round trip.
# Boundaries: pure functions over state dicts; nothing is simplified here.
from __future__ import annotations

import pytest

from meshpipeline.api.v1.simulation import simplification_section_of
from meshpipeline.application import final_result as fr_mod
from meshpipeline.pipeline.simplify_result import OUTCOME_WORDS, section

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
    assert s["said"] == OUTCOME_WORDS["refused"] and "internal words" not in s["said"]
    assert "change the result too much" not in s["said"]          # nothing was measured: no verdict claimed
    unknown = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "new_thing"}})
    assert unknown["said"] == "The part was meshed as uploaded."
    assert section({"simplify_requested": True})["outcome"] == "not_reached"


#: the refusal the deployed worker gave lbracket_a: two bolt holes measured far over budget, the rest held or loaded
REFUSED_LBRACKET = {
    "attempted": False, "outcome": "refused", "status": "refused", "reason": "the simplification was refused: x",
    "detail": {"measurements": {
        "budget": 0.001,
        "operations": [
            {"feature": "hole4", "kind": "hole", "status": "rejected", "reason": "cut_mismatch", "estimate": -0.02376},
            {"feature": "hole6", "kind": "hole", "status": "rejected", "reason": "cut_mismatch", "estimate": -0.02368},
            *({"feature": f, "status": "skipped", "reason": "near_boundary_condition"}
              for f in ("hole0", "hole1", "hole2", "hole3", "hole5", "hole7", "blend8")),
        ],
        "verification": {"accepted": [], "budget": 0.001}}},
}


def test_a_refusal_says_what_was_checked_and_by_how_much():
    s = section({"simplify_requested": True, "simplify_attempt": REFUSED_LBRACKET})
    assert s["ran"] is False and s["outcome"] == "refused"
    assert [r["feature"] for r in s["checked"]] == ["hole4", "hole6"]
    assert (s["checked_count"], s["held_count"], s["budget_pct"]) == (2, 7, 0.1)
    # both estimates are ones the check called too small to judge (`cut_mismatch`): shown in the rows, never claimed
    # as the size removing them would change stiffness by
    assert s["said"] == ("Checked 2 holes with a local simulation; none could be shown to change stiffness clearly less "
                         "than 0.10%. 7 other features sit where the check holds or loads the part, so they were left "
                         "alone. The part was meshed as uploaded.")
    assert "cut_mismatch" not in str(s) and "near_boundary" not in str(s)


def test_a_refusal_it_could_not_judge_does_not_claim_a_size():
    one = {**REFUSED_LBRACKET, "detail": {"measurements": {"budget": 0.001, "operations": [
        {"feature": "blend2", "kind": "blend", "status": "rejected", "reason": "cut_mismatch", "estimate": -0.0004}]}}}
    s = section({"simplify_requested": True, "simplify_attempt": one})
    assert s["said"] == ("Checked 1 fillet with a local simulation; none could be shown to change stiffness clearly less "
                         "than 0.10%. The part was meshed as uploaded.")
    bare = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused"}})
    assert "change the result too much" not in bare["said"] and bare["checked_count"] == 0


def test_a_size_is_claimed_only_of_estimates_the_check_could_judge():
    over = {**REFUSED_LBRACKET, "detail": {"measurements": {"budget": 0.001, "operations": [
        {"feature": "hole4", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": -0.02376},
        {"feature": "hole6", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": -0.02368}]}}}
    s = section({"simplify_requested": True, "simplify_attempt": over})
    assert s["said"].startswith("Checked 2 holes with a local simulation: removing any of them would change stiffness "
                                "by at least 2.37% (limit 0.10%).")
    # one of them too small to judge: "any of them" would claim it too
    rows = over["detail"]["measurements"]["operations"]
    mixed = {**over, "detail": {"measurements": {"budget": 0.001,
                                                 "operations": [rows[0], {**rows[1], "reason": "cut_mismatch"}]}}}
    said = section({"simplify_requested": True, "simplify_attempt": mixed})["said"]
    assert "would change stiffness" not in said and "none could be shown" in said


def test_a_refusal_that_measured_nothing_never_says_the_features_matter():
    # every solve failed for a reason that is not the clock (the mesher, a solver that died): no estimate at all
    m = {"budget": 0.001, "operations": [
        {"feature": "hole1", "kind": "hole", "status": "not_verified", "reason": "not_verified"},
        {"feature": "blend2", "kind": "blend", "status": "rejected", "reason": "not_verified", "estimate": None}],
        "verification": {"accepted": [], "budget": 0.001}}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                    "detail": {"measurements": m}}})
    from meshpipeline.pipeline.simplify_result import UNMEASURED_WORDS
    assert s["said"] == UNMEASURED_WORDS and s["checked_count"] == 0
    assert "change the result too much" not in s["said"]


def test_a_failure_of_ours_is_never_blamed_on_the_features():
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "failed"}})
    assert s["said"] == "Simplification ran into a problem on our side, so the part was meshed as uploaded."


def test_a_check_that_abstained_never_says_the_features_matter():
    # what the deployed worker gave NIST D2MI 906: the part needs ~927k tets, the check solves 200k
    abstained = {"attempted": False, "outcome": "refused", "detail": {"measurements": {
        "budget": 0.001,
        "operations": [{"feature": "blend10", "kind": "blend", "status": "rejected", "reason": "not_verified"},
                       {"feature": "hole0", "status": "skipped", "reason": "near_boundary_condition"}],
        "verification": {"accepted": [], "budget": 0.001,
                         "abstained": "the part needs about 927005 tets at 0.586 (half its thinnest wall), more "
                                      "than this check solves (200000)"}}}}
    s = section({"simplify_requested": True, "simplify_attempt": abstained})
    assert s["abstained"] is True and s["checked_count"] == 0
    assert s["said"] == "The part is too large for the simplification check to measure within its limits, so it was meshed as uploaded."
    assert "too much" not in s["said"] and "tets" not in s["said"]


def test_a_check_its_clock_stopped_says_so_and_claims_nothing_about_the_features():
    # what the deployed worker gave nist_ctc_05 under the 120 s clock (2 Dec): no time for a piece after the reserve
    stopped = {"attempted": False, "outcome": "refused", "detail": {"measurements": {
        "budget": 0.001, "check_s": 120.0, "check_out_of_time": 2,
        "operations": [{"feature": "hole2", "kind": "hole", "status": "rejected", "reason": "not_verified"},
                       {"feature": "hole3", "kind": "hole", "status": "rejected", "reason": "not_verified"}],
        "verification": {"accepted": [], "budget": 0.001, "abstained": ""}}}}
    s = section({"simplify_requested": True, "simplify_attempt": stopped})
    assert s["said"] == ("The simplification check could not finish within its 120 s limit, so the part was meshed as "
                         "uploaded.")
    # stopped in the driver solve, it is not "too large" either
    driver = {**stopped, "detail": {"measurements": {**stopped["detail"]["measurements"], "check_stopped": "driver",
                                                     "verification": {
        "accepted": [], "budget": 0.001, "abstained": "the driver solve failed: out of time before the driver solve"}}}}
    assert section({"simplify_requested": True, "simplify_attempt": driver})["said"] == s["said"]


def test_a_refusal_with_features_the_clock_did_not_reach_counts_them_apart():
    m = {"budget": 0.001, "check_s": 120.0, "check_out_of_time": 2, "operations": [
        {"feature": "hole4", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": -0.02}]}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                 "detail": {"measurements": m}}})
    assert s["said"] == ("Checked 1 hole with a local simulation: removing it would change stiffness by 2.00% (limit "
                         "0.10%). 2 other features could not be checked within its 120 s limit, so they were left "
                         "alone. The part was meshed as uploaded.")


def test_a_simplified_run_lists_what_was_removed_against_the_budget():
    s = section({"simplify_requested": True, "simplify_attempt": SIMPLIFIED})
    assert s["ran"] is True and s["outcome"] == "simplified"
    assert [r["feature"] for r in s["removed"]] == ["hole0", "hole1", "blend3"]
    assert [r["kind"] for r in s["removed"]] == ["hole", "hole", "fillet"]
    assert s["removed"][0]["estimated_change_pct"] == 0.02
    assert (s["removed_count"], s["holes"], s["fillets"]) == (3, 2, 1)
    assert s["estimated_change_pct"] == 0.031 and s["budget_pct"] == 0.1
    assert s["volume_change_pct"] == 0.12
    assert s["said"] == ("Removed 2 holes and 1 fillet to make the mesh smaller and the solve faster. Under a "
                         "standard test load a local simulation estimates the stiffness changes by 0.031% (limit "
                         "0.10%); loads on or next to a removed feature can move your result more.")


def test_removed_chamfers_are_counted_and_said_by_name():
    from meshpipeline.pipeline.simplify_result import _what
    rows = [*SIMPLIFIED["operations"], {"feature": "chamfer7", "kind": "chamfer", "status": "kept", "estimate": 0.0001}]
    s = section({"simplify_requested": True, "simplify_attempt": {**SIMPLIFIED, "operations": rows}})
    assert s["removed"][-1]["kind"] == "chamfer"
    assert (s["removed_count"], s["holes"], s["fillets"], s["chamfers"]) == (4, 2, 1, 1)
    assert s["said"].startswith("Removed 2 holes, 1 fillet and 1 chamfer to make the mesh smaller")
    assert _what(3, {"hole": 0, "fillet": 0, "chamfer": 3}) == "3 chamfers"
    assert _what(4, {"hole": 1, "fillet": 0, "chamfer": 2}) == "1 hole, 2 chamfers and 1 other feature"
    assert _what(2, {"hole": 0, "fillet": 0, "chamfer": 0}) == "2 features"


def test_a_change_that_rounds_to_nothing_is_said_as_less_than_a_thousandth():
    # live (63c3e5de, the heat sink under its marked load): "changes by 0.000%" read as a missing number
    from meshpipeline.pipeline.simplify_result import _amount
    assert _amount(0.0002) == "less than 0.001%" and _amount(-0.0004) == "less than 0.001%"
    assert _amount(0.0005) == "0.001%" and _amount(0.031) == "0.031%"
    tiny = {**SIMPLIFIED, "verification": {**SIMPLIFIED["verification"], "estimated_change": 2e-6}}
    assert "changes by less than 0.001% (limit 0.10%)" in section({"simplify_requested": True,
                                                                    "simplify_attempt": tiny})["said"]


def test_a_small_budget_is_said_to_the_decimals_it_needs_never_as_nothing():
    # CAD_SIMPLIFY_BUDGET = 0.00002 is a 0.002% limit: said "0.00%", it reads as broken beside a 0.001% estimate
    from meshpipeline.pipeline.simplify_result import _limit
    assert _limit(0.1) == "0.10%" and _limit(0.002) == "0.002%" and _limit(0.0125) == "0.0125%"
    small = {**SIMPLIFIED, "verification": {**SIMPLIFIED["verification"], "budget": 0.00002, "estimated_change": 1e-5}}
    said = section({"simplify_requested": True, "simplify_attempt": small})["said"]
    assert "(limit 0.002%)" in said and "0.00%" not in said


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



def test_a_run_checked_under_the_customers_marked_loads_says_so_without_the_standard_load_caveat():
    s = section({"simplify_requested": True, "simplify_attempt": {**SIMPLIFIED, "load_source": "user"}})
    assert s["load_source"] == "user"
    assert "Under the supports and loads you marked" in s["said"] and "standard" not in s["said"]
    lost = section({"simplify_requested": True,
                    "simplify_attempt": {**SIMPLIFIED, "load_source": "standard", "load_note": "1 of the marked"}})
    assert lost["load_source"] == "standard" and "could not all be matched" in lost["said"]
    plain = section({"simplify_requested": True, "simplify_attempt": SIMPLIFIED})
    assert plain["load_source"] == "standard" and "could not all be matched" not in plain["said"]


def test_an_assembly_checked_solid_by_solid_says_the_figure_is_its_most_changed_solid_s():
    by_solid = {**SIMPLIFIED, "verification": {**SIMPLIFIED["verification"],
                                               "driver": {"by_solid": True, "solids": [{}, {}]}}}
    s = section({"simplify_requested": True, "simplify_attempt": by_solid})
    assert "Each of the part's separate solids was checked under its own standard test load" in s["said"]
    assert "the one that changes most" in s["said"] and "for each solid" in s["said"]
    plain = section({"simplify_requested": True, "simplify_attempt": SIMPLIFIED})
    assert "separate solids" not in plain["said"] and "Under a standard test load" in plain["said"]


def test_a_package_check_the_clock_stopped_claims_nothing_about_the_features_it_had_judged():
    m = {"budget": 0.001, "check_s": 120.0, "check_stopped": "package", "operations": [
        {"feature": "hole2", "kind": "hole", "status": "rejected", "reason": "package_not_verified", "estimate": -1e-5}]}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                 "detail": {"measurements": m}}})
    assert s["said"] == ("The simplification check could not finish within its 120 s limit, so the part was meshed as "
                         "uploaded.")


def test_a_removal_its_clock_stopped_says_so():
    m = {"budget": 0.001, "remove_out_of_time": 3, "remove_s": 60.0, "operations": [
        {"feature": "blend31", "kind": "blend", "status": "not_removed", "reason": "not tried: the removal reached its time limit"}]}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                 "detail": {"measurements": m}}})
    assert s["said"] == "The features could not be removed within the 60 s removal limit, so the part was meshed as uploaded."


def test_corners_that_forced_a_redo_past_the_clock_are_said_as_the_cause():
    # a removal would leave an inside corner, so the others were removed again - past the removal clock: the corners
    # are the cause (simplify_step_file says so), never a removal that merely ran out of time
    m = {"budget": 0.001, "refusal": "inside_corner", "remove_out_of_time": 2, "remove_s": 60.0, "operations": [
        {"feature": "blend3", "kind": "blend", "status": "not_removed", "reason": "it would leave a sharp inside corner"},
        {"feature": "blend4", "kind": "blend", "status": "not_removed",
         "reason": "not tried: the removal reached its time limit"}]}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                 "detail": {"measurements": m}}})
    assert s["said"] == ("Removing some of the features would leave sharp inside corners, which spoil stress results, "
                         "and the rest could not be removed again within the 60 s removal limit, so the part was meshed as "
                         "uploaded.")
    assert s["refusal"] == "inside_corner"


def test_the_section_says_where_the_attempts_time_went():
    attempt = {"attempted": True, "outcome": "simplified", "operations": [],
               "verification": {"budget": 0.001, "estimated_change": -1e-5,
                                "driver": {"elements": 118336, "mesh_s": 3.61, "solve_s": 21.64}},
               "seconds": {"remove": 1.2, "check": 44.6, "simplify": 47.0, "promote": 9.3}}
    s = section({"simplify_requested": True, "simplify_attempt": attempt})
    assert s["seconds"] == {"remove": 1.2, "check": 44.6, "simplify": 47.0, "promote": 9.3,
                            "driver": {"tets": 118336, "mesh": 3.6, "solve": 21.6}}
    refused = {"attempted": False, "outcome": "refused", "detail": {"measurements": {
        "budget": 0.001, "operations": [], "seconds": {"remove": 80.1, "simplify": 80.6}}}}
    assert section({"simplify_requested": True, "simplify_attempt": refused})["seconds"] == {
        "remove": 80.1, "simplify": 80.6}
    assert "seconds" not in section({"simplify_requested": True,
                                     "simplify_attempt": {"attempted": False, "outcome": "refused"}})


def test_the_section_times_the_original_and_says_whether_it_solved_beside_the_driver():
    driver = {"elements": 118336, "mesh_s": 10.04, "solve_s": 30.46,
              "original": {"elements": 167458, "mesh_s": 11.6, "solve_s": 18.94, "side_by_side": True, "threads": 2}}
    attempt = {"attempted": True, "outcome": "simplified", "operations": [],
               "verification": {"budget": 0.001, "estimated_change": -1e-5, "driver": driver}, "seconds": {"check": 57.4}}
    s = section({"simplify_requested": True, "simplify_attempt": attempt})
    assert s["seconds"]["original"] == {"tets": 167458, "mesh": 11.6, "solve": 18.9, "beside_driver": True}
    alone = {**driver, "original": {"seconds": 31.0, "side_by_side": False}}
    attempt = {**attempt, "verification": {**attempt["verification"], "driver": alone}}
    assert "original" not in section({"simplify_requested": True, "simplify_attempt": attempt})["seconds"]


def test_the_section_times_each_re_measurement_of_a_package_read_against_its_sign():
    package = {"ok": True, "change": -7e-07, "first_change": 0.001076,
               "remeasured": [{"scale": 1.02, "seconds": 20.14, "ok": True, "change": -7e-07},
                              {"scale": 0.98, "seconds": 22.0, "ok": True, "change": -4.1e-07}]}
    attempt = {"attempted": True, "outcome": "simplified", "operations": [], "seconds": {"check": 97.0},
               "verification": {"budget": 0.001, "estimated_change": -7e-07, "package": package,
                                "driver": {"elements": 1, "mesh_s": 1.0, "solve_s": 2.0}}}
    s = section({"simplify_requested": True, "simplify_attempt": attempt})
    assert [r["scale"] for r in s["seconds"]["remeasure"]] == [1.02, 0.98]
    assert s["seconds"]["remeasure"][0]["seconds"] == 20.14


def _refused_together(reason, package):
    rows = [{"feature": f"hole{i}", "kind": "hole", "status": "rejected", "reason": reason, "estimate": e}
            for i, e in ((2, 2.65e-05), (3, -3.18e-05))]
    m = {"budget": 0.001, "operations": rows, "check_s": 120, "check_out_of_time": 18,
         "verification": {"budget": 0.001, "package": package}}
    return section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                    "detail": {"measurements": m}}})


def test_features_that_passed_alone_but_not_together_say_which_way_the_package_failed():
    s = _refused_together("package_not_verified", {"ok": False, "noise": True, "change": 0.001076})
    assert s["said"].startswith("Checked 2 holes with a local simulation. Each changes stiffness by less than 0.10% "
                                "on its own (largest 0.0032%), but the whole-part check of them removed together is "
                                "not precise enough on this part to confirm it.")
    assert "18 other features could not be checked within its 120 s limit" in s["said"]
    assert s["together_again"] == 0
    again = [{"scale": 1.02, "seconds": 20.1, "ok": True, "change": -1e-05},
             {"scale": 0.98, "seconds": 21.3, "ok": True, "change": -9e-04}]
    s = _refused_together("package_not_verified", {"ok": False, "noise": True, "change": 0.001076, "remeasured": again})
    assert "not precise enough on this part to confirm it, even measured again at two other mesh sizes." in s["said"]
    assert s["together_again"] == 2
    s = _refused_together("package_over_budget", {"ok": True, "change": 0.0012})
    assert "but removed together they changed stiffness by 0.1200% (limit 0.10%)." in s["said"]
    s = _refused_together("package_not_verified", {"ok": False, "why": "the package did not solve"})
    assert "removed together they could not be measured." in s["said"]
    # measured over, its size not recorded: said as over, never as not measured
    s = _refused_together("package_over_budget", {"ok": True})
    assert "but removed together they changed stiffness by more than 0.10%." in s["said"]
    assert "could not be measured" not in s["said"]


def test_a_package_over_the_limit_beside_a_feature_over_it_alone_names_those_that_were_under():
    # one hole over the limit on its own (never in the package), four under it whose package went over: the card says
    # the four were under and together went over - never "none could be shown" under the limit
    rows = [{"feature": "hole0", "kind": "hole", "status": "rejected", "reason": "over_budget", "estimate": 0.003}]
    rows += [{"feature": f"hole{i}", "kind": "hole", "status": "rejected", "reason": "package_over_budget",
              "estimate": 1e-4} for i in range(1, 5)]
    m = {"budget": 0.001, "operations": rows, "verification": {"budget": 0.001, "package": {"ok": True, "change": 0.0012}}}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                 "detail": {"measurements": m}}})
    assert s["said"].startswith("Checked 5 holes with a local simulation. 4 of them change stiffness by less than "
                                "0.10% each on their own (largest 0.0100%), but removed together they changed "
                                "stiffness by 0.1200% (limit 0.10%)."), s["said"]
    assert "none could be shown" not in s["said"]


def test_a_simplification_the_customer_skipped_by_meshing_as_uploaded_says_so():
    # "Mesh my file as uploaded" routes past repair and simplification alike: the run names the choice
    s = section({"simplify_requested": True, "repair_goal": {"goal": "off"}})
    assert s["outcome"] == "as_uploaded" and s["said"] == "Not simplified: you chose to mesh your file as uploaded."
    # not the choice, and no attempt recorded: the run stopped before simplification, and was never meshed
    assert section({"simplify_requested": True})["said"] == "Not simplified: the run stopped before simplification."
    assert section({"simplify_requested": True, "repair_goal": {"goal": "meshing"}})["outcome"] == "not_reached"


def test_a_run_that_stopped_before_simplification_never_says_it_was_meshed():
    # a standalone repair, a lost approved repair, a failure before the simplify nodes (a run parked for a review is
    # not stopped: test_a_run_parked_for_a_repair_review_claims_nothing_of_its_simplification_yet)
    for state in ({"repair_attempt": {"outcome": "candidate_lost"}}, {}):
        s = section({"simplify_requested": True, **state})
        assert s["outcome"] == "not_reached" and "meshed" not in s["said"]
    # even after a repair was promoted (the repaired-part rewording finds nothing to change)
    s = section({"simplify_requested": True, "repair_lineage": {"original": {}}, "repair_review_wait": True})
    assert "meshed" not in s["said"]
    # a dispute re-reviews a mesh delivered before: nothing is said of it here
    assert section({"simplify_requested": True, "user_dispute": "x"})["said"] == ""


def test_why_the_marked_faces_were_not_the_load_is_said_for_each_reason():
    from meshpipeline.pipeline.simplify_result import MARKS_FELL_BACK
    base = {"attempted": True, "outcome": "simplified", "operations": [
        {"feature": "hole1", "kind": "hole", "status": "kept", "mutated": True}],
        "verification": {"budget": 0.001, "estimated_change": -1e-5}, "load_source": "standard"}
    for kind in ("picks_lost", "one_role", "load_case_invalid"):
        s = section({"simplify_requested": True, "simplify_attempt": {**base, "load_note": "x", "load_note_kind": kind}})
        assert s["said"].endswith(MARKS_FELL_BACK[kind].strip()), kind
    old = section({"simplify_requested": True, "simplify_attempt": {**base, "load_note": "2 lost"}})
    assert old["said"].endswith(MARKS_FELL_BACK["picks_lost"].strip())          # a run from before the codes
    assert "marked" not in section({"simplify_requested": True, "simplify_attempt": base})["said"]


def test_features_kept_beside_marked_faces_are_counted_in_a_refusal():
    rows = [{"feature": "hole1", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": 0.004},
            {"feature": "hole2", "kind": "hole", "status": "skipped", "reason": "on_marked_face"},
            {"feature": "hole3", "kind": "hole", "status": "skipped", "reason": "on_marked_face"}]
    m = {"budget": 0.001, "operations": rows, "verification": {"budget": 0.001}}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                    "detail": {"measurements": m}}})
    assert s["marked_count"] == 2
    assert "2 other features sit on or next to a face you marked or picked, so they were left alone." in s["said"]


def test_a_repaired_part_is_said_to_be_meshed_without_simplification_not_as_uploaded():
    state = {"simplify_requested": True, "repair_lineage": {"original": {}},
             "simplify_attempt": {"attempted": False, "outcome": "timeout"}}
    s = section(state)
    assert s["said"] == "Simplification ran past its time limit, so the repaired part was meshed without simplification."
    assert "as uploaded" in section({**state, "repair_lineage": None})["said"]


def test_every_refusal_sentence_ends_as_the_repaired_and_unmeshed_rewrites_read_it():
    # _as_meshed (a promoted repair) and _unmeshed (no mesh delivered) rewrite only these endings: a sentence ending
    # any other way would tell the customer the upload was meshed when the repair was, or when nothing was
    from meshpipeline.pipeline import simplify_result as R
    endings = ("so the part was meshed as uploaded.", "so it was meshed as uploaded.", "The part was meshed as uploaded.")
    for kind, said in R.REFUSAL_WORDS.items():
        assert said.endswith(endings), kind
        assert "as uploaded" not in R._as_meshed(said, {"repair_lineage": {"original": {}}}), kind
        assert "as uploaded" not in R._unmeshed(said), kind


def test_a_late_refusal_with_no_count_still_names_the_removal_s_clock():
    # the trim's clock can run out before any feature was tried (cad/simplify/simplify.py): no out-of-time count, and
    # never the generic "could not be removed safely"
    m = {"budget": 0.001, "refusal": "late", "remove_out_of_time": 0, "remove_s": 60.0, "operations": []}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                    "detail": {"measurements": m}}})
    assert s["said"] == "The features could not be removed within the 60 s removal limit, so the part was meshed as uploaded."
    assert s["refusal"] == "late"


def test_a_refusal_made_before_anything_was_measured_says_why_and_claims_no_estimate():
    from meshpipeline.pipeline.simplify_result import REFUSAL_WORDS
    for kind in REFUSAL_WORDS:
        m = {"budget": 0.001, "operations": [], "refusal": kind}
        s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                        "detail": {"measurements": m}}})
        assert s["said"] == REFUSAL_WORDS[kind] and s["refusal"] == kind
        assert "change the result too much" not in s["said"]
    # without a code it can be said by, and nothing measured: no stiffness verdict is claimed
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                    "detail": {"measurements": {"operations": []}}}})
    assert s["said"] == "The features could not be removed safely, so the part was meshed as uploaded."


def test_a_fallback_with_its_own_cause_also_says_marks_were_lost():
    from meshpipeline.pipeline.simplify_result import MARKS_ALSO_LOST, MARKS_FELL_BACK, _said
    v = {"estimated_change": -1e-5, "budget": 1e-3}
    said = _said(1, {"hole": 1, "fillet": 0}, v, "standard", "one_role", marks_lost=True)
    assert MARKS_FELL_BACK["one_role"].strip() in said and said.endswith(MARKS_ALSO_LOST.strip())
    assert "could not all be matched" not in said
    assert not _said(1, {"hole": 1, "fillet": 0}, v, "standard", "one_role").endswith(MARKS_ALSO_LOST.strip())


def test_an_inconclusive_inspection_is_said_as_such_in_the_section():
    out = section({"simplify_requested": True,
                   "simplify_attempt": {"attempted": False, "outcome": "inspection_inconclusive",
                                        "status": "inconclusive", "reason": "x"}})
    assert out["said"].startswith("The part could not be inspected") and "No small holes" not in out["said"]


@pytest.mark.parametrize("why, words", [
    ("the standard test load could not be placed: the part has no faces at its trimmed ends", "standard test load"),
    ("the driver solve failed: gmsh: no elements", "own simulation of the part failed"),
    ("the driver solve failed: the load does not strain the part (strain energy -3.74e-11, about -8e-16 of its "
     "scale): the held and moved faces are not joined through material", "not joined through material"),
    ("the part needs about 927005 tets at 0.586, more than this check solves (200000)", "too large"),
    # the check's own words for an unjoined part and for features the load does not reach (cad/simplify/verify)
    ("the driver solve failed: the held and moved faces are not joined through material", "not joined through material"),
    ("the test load does not reach it: its solid is not joined to both the held and the moved end",
     "does not reach any of the features found"),
    # an assembly whose solids the removal changed (cad/simplify/verify.SOLIDS_CHANGED)
    ("the removal changed the part's solids, so each could not be checked on its own", "judge each solid on its own"),
])
def test_an_abstention_says_its_own_reason_never_size_for_all(why, words):
    a = {"attempted": False, "outcome": "refused", "detail": {"measurements": {
        "budget": 0.001, "operations": [{"feature": "hole0", "kind": "hole", "status": "rejected",
                                         "reason": "not_verified"}],
        "verification": {"accepted": [], "budget": 0.001, "abstained": why}}}}
    said = section({"simplify_requested": True, "simplify_attempt": a})["said"]
    assert words in said and said.endswith(("meshed as uploaded.", "your load instead."))
    if words != "too large":
        assert "too large" not in said


@pytest.mark.parametrize("refusal, words", [
    ("inside_corner", "would leave a sharp inside corner"),
    ("overlap", "push one of the part's solids into another"),
    ("late", "could not be removed again within the 60 s removal limit"),
    ("removal_failed", "could not be removed again on their own"),
    ("volume", "volume"),
])
def test_a_refusal_after_the_check_passed_features_names_the_refusal_not_the_check(refusal, words):
    # the rebuild of only the accepted features refused: the check's estimates are all there, but they are not why
    m = {"budget": 0.001, "check_s": 120.0, "remove_s": 60.0, "refusal": refusal, "operations": [
        {"feature": "hole0", "kind": "hole", "status": "accepted", "reason": "accepted", "estimate": -1e-5},
        {"feature": "hole1", "kind": "hole", "status": "accepted", "reason": "accepted", "estimate": -2e-5},
        {"feature": "hole2", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": -0.02}],
        "verification": {"accepted": ["hole0", "hole1"], "budget": 0.001, "abstained": ""}}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                 "detail": {"measurements": m}}})
    assert s["said"].startswith("The simulation check passed 2 features, but ") and words in s["said"]
    assert "none could be shown" not in s["said"] and s["said"].endswith("meshed as uploaded.")


def test_a_run_parked_for_a_repair_review_claims_nothing_of_its_simplification_yet():
    # it resumes through simplification once the repair is reviewed: "stopped before simplification" would be wrong
    s = section({"simplify_requested": True, "repair_review_wait": True})
    assert s["outcome"] == "waiting_for_review" and s["said"] == "" and s["ran"] is False


def test_features_under_the_limit_but_past_the_screen_are_never_said_to_be_over_it():
    # budget 0.1%, margin 0.5: each estimates 0.07% - under the limit, not clearly enough to be removed
    m = {"budget": 0.001, "operations": [
        {"feature": "hole0", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": -0.0007},
        {"feature": "hole1", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": 0.0006}],
        "verification": {"accepted": [], "budget": 0.001, "abstained": ""}}
    s = section({"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused",
                                                                 "detail": {"measurements": m}}})
    assert s["said"] == ("Checked 2 holes with a local simulation. Each changes stiffness by less than 0.10% (largest "
                         "0.0700%), but not clearly enough under that limit to be removed. The part was meshed as "
                         "uploaded.")


def test_on_a_repaired_run_an_abstention_never_says_meshed_as_uploaded():
    a = {"attempted": False, "outcome": "refused", "detail": {"measurements": {
        "budget": 0.001, "verification": {"accepted": [], "budget": 0.001,
                                          "abstained": "the standard test load could not be placed: no end faces"}}}}
    s = section({"simplify_requested": True, "simplify_attempt": a, "repair_lineage": {"original": {"sha256": "u"}}})
    assert "meshed as uploaded" not in s["said"] and "the repaired part was meshed without simplification" in s["said"]


def test_a_section_that_could_not_be_built_never_says_a_simplified_run_was_meshed_as_uploaded(monkeypatch):
    from meshpipeline.pipeline import simplify_result as sr

    def broken(_state):
        raise ValueError("a malformed record")
    monkeypatch.setattr(sr, "_section", broken)
    lineage = {"original": {"sha256": "a"}, "simplified": {"sha256": "b"}}
    ran = section({"simplify_requested": True, "simplify_lineage": lineage})
    assert ran == {"asked": True, "ran": True, "said": sr.FALLBACK_SAID}
    # a run that did not simplify says nothing rather than a reason it cannot vouch for (the card then shows nothing)
    assert section({"simplify_requested": True}) == {"asked": True, "ran": False, "said": ""}
    assert section({"simplify_requested": True, "simplify_lineage": "garbled"})["ran"] is False



def test_a_tick_the_customer_overrode_with_repair_cad_only_says_so():
    # the box was ticked on the form, then "Repair CAD only" chosen in the chat: nothing is meshed, and that was their
    # choice - never "the run stopped before simplification"
    s = section({"simplify_requested": True, "repair_goal": {"goal": "standalone"}})
    assert s["outcome"] == "repair_only" and s["said"] == OUTCOME_WORDS["repair_only"]
    assert "stopped" not in s["said"]
    # a run that reached the attempt says what the attempt says, whatever the goal
    ran = section({"simplify_requested": True, "repair_goal": {"goal": "standalone"},
                   "simplify_attempt": {"attempted": False, "outcome": "refused"}})
    assert ran["outcome"] == "refused"


def test_a_disputes_rebuild_says_it_meshed_the_part_as_uploaded():
    # the rebuild passes no simplification: a customer who asked for it is told, and told the removed features are back
    parent = {"features": ["hole1"], "estimated_change": -1e-5}
    rebuilt = section({"simplify_requested": True, "retry_count": 1,
                       "user_dispute": {"of_job_id": "job-a", "parent_simplify_lineage": parent}})
    assert rebuilt["outcome"] == "rebuilt_after_removal" and "back in it" in rebuilt["said"] and rebuilt["ran"] is False
    plain = section({"simplify_requested": True, "retry_count": 1, "user_dispute": {"of_job_id": "job-a"}})
    assert plain["outcome"] == "rebuilt" and plain["said"] == OUTCOME_WORDS["rebuilt"]
    # the rebuild itself failed: never "this mesh was rebuilt" of a mesh the run did not deliver
    failed = section({"simplify_requested": True, "retry_count": 1,
                      "user_dispute": {"of_job_id": "job-a", "parent_simplify_lineage": parent}}, delivered=False)
    assert failed["outcome"] == "rebuilt_after_removal" and "this mesh" not in failed["said"]
    assert failed["said"].endswith("without a signed-off mesh.")
    # the re-review that delivered the parent's mesh again still says nothing of it here
    assert section({"simplify_requested": True, "retry_count": 0,
                    "user_dispute": {"of_job_id": "job-a", "parent_simplify_lineage": parent}})["said"] == ""


def test_a_run_that_delivered_no_mesh_never_says_its_part_was_meshed_as_uploaded():
    refused = {"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "refused"}}
    assert section(refused)["said"].endswith("so the part was meshed as uploaded.")
    failed = section(refused, delivered=False)["said"]
    assert "meshed" not in failed and failed.endswith("so the part was not simplified.")
    unknown = {"simplify_requested": True, "simplify_attempt": {"attempted": False, "outcome": "new_thing"}}
    assert section(unknown, delivered=False)["said"] == "The part was not simplified."


def test_a_simplified_run_that_delivered_no_mesh_claims_no_faster_solve():
    state = {"simplify_requested": True, "simplify_attempt": SIMPLIFIED}
    assert "solve faster" in section(state)["said"]
    failed = section(state, delivered=False)["said"]
    assert "solve faster" not in failed and "before meshing, but the run ended without a signed-off mesh." in failed


def test_a_choice_that_could_not_be_read_is_said_never_silent():
    # the stored choice could not be read at approval nor at run start (application/pipeline_run._read_simplify_choice)
    state = {"simplify_requested": False, "simplify_faces": {"choice_unread": True}}
    s = section(state)
    assert s["outcome"] == "choice_unread" and s["asked"] is False
    assert s["said"].startswith("Whether you asked to simplify this part could not be read")
    assert "as uploaded" not in section({**state, "repair_lineage": {"original": {}}})["said"]   # the repaired part
    assert "as uploaded" not in section(state, delivered=False)["said"]                          # nothing meshed
    assert "outcome" not in section({"simplify_requested": False, "simplify_faces": {}})        # not asked: nothing


def test_an_estimate_just_over_the_limit_is_never_said_as_the_limit():
    # 0.1003% beside a 0.10% limit was said "0.10% (limit 0.10%)": a pass refused anyway, as read
    just = {**REFUSED_LBRACKET, "detail": {"measurements": {"budget": 0.001, "operations": [
        {"feature": "hole4", "kind": "hole", "status": "rejected", "reason": "over_screen", "estimate": -0.001003}]}}}
    s = section({"simplify_requested": True, "simplify_attempt": just})
    assert "would change stiffness by 0.1003% (limit 0.10%)" in s["said"]
    near = {**just, "detail": {"measurements": {"budget": 0.001, "operations": [
        {**just["detail"]["measurements"]["operations"][0], "estimate": -0.00103}]}}}
    assert "by 0.103% (limit 0.10%)" in section({"simplify_requested": True, "simplify_attempt": near})["said"]


def test_a_change_that_is_no_number_claims_no_size():
    from meshpipeline.pipeline import simplify_result as sr
    from meshpipeline.pipeline.simplify_attempt import _estimate
    assert sr._pct(float("nan")) is None and sr._pct(float("inf")) is None and sr._pct(-0.0012) == 0.12
    assert _estimate(float("nan")) is None and _estimate("inf") is None and _estimate(-1e-5) == -1e-5


def test_the_check_s_reasons_for_a_load_that_reaches_nothing_are_the_words_this_reads():
    from meshpipeline.cad.simplify import verify as V
    from meshpipeline.pipeline.simplify_result import _abstained_said
    assert "not joined through material" in _abstained_said(f"the driver solve failed: {V.NOT_JOINED}")
    assert "does not reach any of the features" in _abstained_said(V.UNREACHED)
    assert "judge each solid on its own" in _abstained_said(V.SOLIDS_CHANGED)


def _with_seats(attempt: dict, *reasons: str) -> dict:
    rows = [{"name": "remove_feature", "feature": f"s{i}", "status": "skipped", "reason": r}
            for i, r in enumerate(reasons)]
    if "measurements" in (attempt.get("detail") or {}):
        detail = dict(attempt["detail"])
        detail["measurements"] = {**detail["measurements"],
                                  "operations": list(detail["measurements"].get("operations") or []) + rows}
        return {**attempt, "detail": detail}
    return {**attempt, "operations": list(attempt["operations"]) + rows}


def test_a_simplified_run_says_which_features_it_kept_because_the_part_is_fastened_there():
    # owner, 13 Dec: fastener holes are kept; the customer is told so, never left to wonder why a bolt hole stayed
    s = section({"simplify_requested": True,
                 "simplify_attempt": _with_seats(SIMPLIFIED, "fastener_seat", "occupied", "fastener_seat")})
    assert s["seats_count"] == 3
    assert s["said"].endswith(" 3 other features are where the part is fastened (a hole a screw, bolt or pin goes "
                              "through, a counterbore or countersink, or the round at such a hole's mouth), so they "
                              "were left alone.")
    assert "seats_count" not in section({"simplify_requested": True, "simplify_attempt": SIMPLIFIED})


def test_a_refusal_counts_the_fastened_features_apart_and_says_so_once():
    s = section({"simplify_requested": True, "simplify_attempt": _with_seats(REFUSED_LBRACKET, "fastener_seat")})
    assert s["seats_count"] == 1
    assert (" 1 other feature is where the part is fastened (a hole a screw, bolt or pin goes through, a counterbore or "
            "countersink, or the round at such a hole's mouth), so it was left alone. The part was meshed as "
            "uploaded.") in s["said"]
    assert s["said"].count("fastened") == 1
