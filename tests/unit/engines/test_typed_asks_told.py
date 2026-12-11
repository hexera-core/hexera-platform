# Responsibility: Verify NOTE-xx's words from the 3 Dec console walks: every typed ask is told as it stands - the plan
#       step says the plan as it would be handed to the mesher (element, sizes, the size at the edges) and, before
#       Proceed, what it cannot hold; the result names what was not applied, says "nothing changed" (one size) where a
#       place was already finer, quotes the user's own sizes, gives the base size's real reason, and the review line
#       never says the brief passes over asks that were not met.
# Boundaries: pure over data (plans, readings and reports as dicts); no model, no mesher.
from __future__ import annotations

from meshpipeline.agents.intake import plan_talk as PT
from meshpipeline.agents.reviewer.review_policy import measurements_from
from meshpipeline.application import plan_cost as PC
from meshpipeline.contracts import narration as N
from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import fea_requirements as FR
from meshpipeline.engines import mesh_requirements as MR


def _plan(**kw):
    zones = [{"id": "W1", "kind": "wall", "size_m": 0.00125, "faces": ["Face_1"]},
             {"id": "E1", "kind": "edge", "size_m": 0.0004, "faces": ["Face_1", "Face_2"], "relative": True}]
    return {"zones": zones, "base_size_m": 0.018, "element": {"order": 2}, "estimate": {"elements": 213_000}, **kw}


def test_the_plan_step_says_the_plan_as_handed_to_the_mesher():
    f = PC.plan_facts(_plan())
    assert f["element"] == "10-node (quadratic) tetrahedra" and f["base_mm"] == 18.0 and f["finest_mm"] == 1.25
    assert f["edges_mm"] == [0.4, 0.4] and f["from_you"] == ["edges"] and f["elements"] == 213_000
    line = PT.plan_facts_line(f)
    assert line.startswith("That is 10-node (quadratic) tetrahedra, about 18 mm in the body of the part")
    assert "down to 1.25 mm at the walls" in line and "0.4 mm at the edges" in line


def test_what_the_plan_cannot_hold_is_said_before_proceed_never_kept_in_mind():
    """A shell run, 3 Dec: "5 mm quads, two rows of elements around every hole" was answered "I'll keep ... two rows
    around every hole in mind", then "Not applied: ... no mesh setting of ours matches it yet" in the run box."""
    from meshpipeline.application import part_matches as PM
    words = "5 mm quads, two rows of elements around every hole"
    asked = MR.section("used", requirements=MR.empty(), not_applied=["two rows of elements around every hole"])
    # CHAT-new1: said ONCE, in the reply to the message itself, never as a later line after the count
    asks = PM.reader_asks(asked, route="fea")
    reply = PT.reply_for({"text": words}, {"status": "done", "rows": [], "unsure": [], "lines": [], "asks": asks})
    assert ("I can't set “two rows of elements around every hole”: no mesh setting of ours matches it, so the mesh is "
            "built without it.") in reply and "in mind" not in reply
    f = PC.plan_facts(_plan(), asked)
    assert "two rows" not in PT.plan_facts_line(f)
    cost = {"before": {"elements": 213_000}, "after": {"elements": 213_000, "plan": f}}
    # no count line of its own for it: the reply said it
    assert PT.cost_mine({"cost": cost}, []) is None
    assert "in mind" not in PT.cost_line(cost)


def test_another_element_than_asked_is_said_not_applied():
    """3 Dec: "2 mm elements, linear tets" was "kept in mind", then built quadratic and told "linear elements" as from
    the notes."""
    req = {**MR.empty(), "rows": [{"id": "k1", "field": "linear", "asked": "linear elements", "from": "notes"}]}
    f = PC.plan_facts(_plan(), MR.section("used", requirements=req))
    assert f["element_asked"] == "linear" and "element" not in f["from_you"]
    assert ("You asked for linear elements; the plan has 10-node (quadratic) tetrahedra, so that is not applied."
            in PT.plan_facts_line(f))
    assert "element" in PC.plan_facts(_plan(element={"order": 1}), MR.section("used", requirements=req))["from_you"]


def test_the_result_names_what_was_not_applied():
    said = MR.summary(None, kind="shell", not_applied=[
        'Not applied: "two rows of elements around every hole" - no mesh setting of ours matches it yet.'])
    assert said == ('1 thing your notes say about the mesh could not be applied: "two rows of elements around every '
                    'hole" - no mesh setting of ours matches it yet.')
    assert "listed with the result" not in said


def test_the_users_own_sizes_are_quoted_never_the_band():
    """3 Dec: "2 mm elements, nothing bigger than 3 mm" was told back as "You asked for 1-3 mm elements"."""
    req = {"sizes": {"global_mm": 2.0, "max_edge_mm": 3.0}, "rows": []}
    got = FR.whole_sizes(None, req, ["Part_1"], base_m=0.018)["Part_1"]
    assert got["asked"] == "2 mm elements and a longest edge of 3 mm"


def test_the_base_size_row_gives_its_real_reason():
    """3 Dec: "Base size 7.62 mm: a tenth of the part" where the user's "finer" had halved it."""
    # WORD-tmp8 (S01-2): a tenth of the DIAGONAL, said with it (18 mm on a 111 x 90 x 110 mm part read as a side)
    assert P._base_why(_plan()) == "a tenth of the part's diagonal (180 mm)"
    assert P._base_why({**_plan(), "base_size_m": None}) == "a tenth of the part's diagonal"
    # a big part's diagonal in plain digits, never "1.24e+03 mm"
    assert P._base_why(_plan(base_size_m=0.124)) == "a tenth of the part's diagonal (1,240 mm)"
    assert P._base_why(_plan(target={"asked": 500_000}, scale=0.45)) == "sized to the element count you asked for"
    assert P._base_why(_plan(user_sizes={"Part_1": {"min_m": 0.001, "max_m": 0.003}})) == "from the sizes you asked for"
    # 10 Dec: "finer overall" with no number asked no size - the base says what it is, never "the sizes you asked for"
    finer = {"Part_1": {"min_m": 0.00691, "max_m": 0.00691, "scale": 0.5, "rule_m": 0.0138}}
    assert P._base_why(_plan(user_sizes=finer)) == "half the size the rules give, as you asked for finer elements"
    coarser = {"Part_1": {"min_m": 0.02, "max_m": 0.02, "scale": 2.0}}
    assert P._base_why(_plan(user_sizes=coarser)) == "twice the size the rules give, as you asked for coarser elements"


def test_a_one_part_model_is_never_called_part_1_nor_told_of_parts_it_does_not_have():
    """10 Dec (real console, cs_00005044): "You asked for finer elements on Part_1" and "Where a part you sized meets
    another" on a model of one part."""
    finer = {"Part_1": {"min_m": 0.00691, "max_m": 0.00691, "scale": 0.5, "rule_m": 0.0138}}
    words = " ".join(P.user_words(_plan(user_sizes=finer)))
    assert "You asked for finer elements on your part: its own size is halved" in words
    assert "Part_1" not in words and "meets another" not in words
    # an assembly keeps both: each part by its own name (unnamed, "part 2" as the Parts list numbers it - never the
    # id, NOTE-52) and the blend where parts meet
    two = {"Part_1": {"min_m": 0.002, "max_m": 0.002, "name": "bracket"}, "Part_2": {"min_m": 0.004, "max_m": 0.004}}
    words = " ".join(P.user_words({**_plan(), "user_sizes": two}))
    assert "on bracket" in words and "on part 2" in words and "meets another" in words
    assert "Part_2" not in words


def test_the_review_never_says_the_brief_passes_over_missed_asks():
    """3 Dec: "The review checked the mesh against your brief, and it passes." beside "Of the 2 things you asked for:
    0 met"."""
    q = {"requirements": {"rows": [{"id": "r1", "met": False}, {"id": "r2", "met": None}, {"id": "r3", "met": True}]}}
    m = measurements_from({"quality": q}, {})
    assert m["asks_total"] == 3 and m["asks_missed"] == 1
    line = N.review_line(passed=True, asks_missed=m["asks_missed"], asks_total=m["asks_total"])
    assert line == "The review found the mesh sound, but 1 of the 3 things you asked for was not met; the result says which."
    assert "passes" not in line
    assert N.review_line(passed=True) == "The review checked the mesh against your brief, and it passes."


# NOTE-xx: rows nobody typed (`proposed` - our own defaults, set by the flow and part-check readers) are never "you
# asked for"; the code works with or without the flag

_OURS = [{"id": "d1", "field": "flow:inlet", "asked": "inlet velocity 2 m/s", "met": None, "applied": True,
          "proposed": True},
         {"id": "d2", "field": "flow:outlet", "asked": "outlet pressure 0 Pa", "met": None, "applied": True,
          "proposed": True}]


def test_nothing_typed_says_no_you_asked_for_count_at_all():
    said = MR.summary({"rows": _OURS}, kind="flow")
    assert "you asked for" not in said and "Of the" not in said
    assert said == "Our defaults, not typed by you: inlet velocity 2 m/s; outlet pressure 0 Pa."
    assert MR.asks_said({"rows": _OURS}) == ""
    assert MR.summary({"rows": []}) == ""


def test_our_defaults_are_listed_apart_from_what_was_typed():
    typed = {"id": "r1", "field": "max_edge", "asked": "elements under 4 mm", "met": True, "from": "notes"}
    said = MR.summary({"rows": [typed, *_OURS[:1]]}, kind="flow")
    assert said == "Of the 1 thing you asked for: 1 met. Our default, not typed by you: inlet velocity 2 m/s."
    # the same rows without the flag (a build whose readers do not set it) are counted as before
    plain = [{k: v for k, v in r.items() if k != "proposed"} for r in [typed, *_OURS[:1]]]
    assert MR.summary({"rows": plain}, kind="flow").startswith("Of the 2 things you asked for: 1 met")


def test_our_defaults_are_never_labelled_you_asked_nor_counted_by_the_review():
    q = {"requirements": {"rows": [*_OURS, {"id": "r1", "asked": "elements under 4 mm", "met": False}]}}
    labels = [r["label"] for r in MR.asked_rows(q, told=True)]
    assert labels[:2] == ["Our default: inlet velocity 2 m/s", "Our default: outlet pressure 0 Pa"]
    m = measurements_from({"quality": q}, {})
    assert m["asks_total"] == 1 and m["asks_missed"] == 1
    assert "asks_total" not in measurements_from({"quality": {"requirements": {"rows": _OURS}}}, {})
    from meshpipeline.contracts.user_notes import result_lines
    assert result_lines(["Our defaults, not typed by you: inlet velocity 2 m/s."]) == [
        "Our defaults, not typed by you: inlet velocity 2 m/s."]
