# Responsibility: Verify NOTE-xx at the open "What will you analyze?" question: a go typed there ("Proceed", "go",
#       "ok", "default") takes static stress in the conversation's state AND says so - never a reply that claims an
#       analysis while the question is asked again (3 Dec: "Proceed" three times, each answered "I'll set this up for
#       static stress ..." and the question again).
# Boundaries: pure over messages; no model.
from __future__ import annotations

import pytest

from meshpipeline.agents.intake import flow
from meshpipeline.agents.intake import step_ack as SA


def _asked_then(*users):
    msgs = [{"role": "assistant", "content": "Geometry received. What are you meshing this for?"},
            {"role": "user", "content": "FEA"},
            {"role": "user", "content": flow._stage_continue()},
            {"role": "assistant", "content": "What will you analyze?"}]
    return msgs + [{"role": "user", "content": u} for u in users]


@pytest.mark.parametrize("go", ["Proceed", "proceed", "go", "ok", "default", "use the defaults"])
def test_a_go_at_the_analysis_question_takes_static_stress_and_says_so(go):
    msgs = _asked_then(go)
    assert flow.analysis_defaulted(msgs) and flow.analysis_said(msgs) == "static"
    f = SA.analysis_facts(msgs, {"request_txt": "The user will run a static stress analysis."})
    assert f and f["plain_version_that_is_exactly_right"] == (
        "No analysis picked, so I've taken static stress, the usual one.")
    assert SA.check(f["plain_version_that_is_exactly_right"], f) == ""


def test_the_stages_own_proceed_is_no_answer_and_a_named_analysis_wins():
    before = _asked_then()
    assert not flow.analysis_defaulted(before) and flow.analysis_said(before) == ""
    assert flow.analysis_said(_asked_then("Proceed", "make it modal")) == "modal"
    assert flow.analysis_said(_asked_then("buckling")) == "buckling"
    # a question is still a question: nothing taken
    assert flow.analysis_said(_asked_then("what's the difference?")) == ""
