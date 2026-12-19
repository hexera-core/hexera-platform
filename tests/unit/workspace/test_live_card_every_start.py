# Responsibility: Verify from the source itself that nothing starts without the button (Areen, 18 Dec): every place that
#   creates a job, launches a new run, starts a study's round or saves a version is listed here with the gate it passes,
#   and a new caller fails this test until it is gated and listed; the gate stands at the three points every start goes
#   through; and only the card's press, the repair review's answer and the operator's re-run open it.
# Boundaries: reads the source files; the behaviour is proven by test_live_card_rule and test_live_card_older_routes.
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "src" / "meshpipeline"


def _callers(pattern: str) -> dict[str, int]:
    """file -> how many lines call it (comments and the definition left out)."""
    out: dict[str, int] = {}
    for f in SRC.rglob("*.py"):
        if f.parts[len(SRC.parts)] == "sandbox":           # (its dispatch is a picture's thread, not a job)
            continue
        n = sum(1 for line in f.read_text(encoding="utf-8").splitlines()
                if re.search(pattern, line.split("#")[0]) and not re.match(r"\s*(async )?def |\s*from |\s*import ", line))
        if n:
            out[f.relative_to(SRC).as_posix()] = n
    return out


def _body(path: str, name: str) -> str:
    src = (SRC / path).read_text(encoding="utf-8")
    at = re.search(rf"^(async )?def {name}\(", src, re.M)
    assert at, f"{path} has no {name}"
    end = re.compile(r"^(?:async def |def |class |@|[A-Z_a-z]+ ?[:=])", re.M).search(src, at.end())
    return src[at.start(): end.start() if end else len(src)]


def test_the_gate_stands_where_every_start_goes_through():
    assert "start_gate.require_job(" in _body("application/pipeline_run.py", "dispatch")
    assert "start_gate.require_study(" in _body("application/study_service.py", "start_round")
    assert "start_gate.require_version(" in _body("application/version_service.py", "make")


def test_every_new_run_is_dispatched_from_a_listed_place():
    assert _callers(r"\bawait (?:dispatch|dispatch_pipeline|pipeline_run\.dispatch)\(") == {
        "agents/intake/approval.py": 1,                    # a plan's press (card_press -> confirm_pending_approval)
        "application/dispute_operation.py": 1,             # a change's press (send_change(pressed=True))
        "application/engineer_followup.py": 1,             # the press of a change sent during a run (start_change)
        "api/v1/repair_review.py": 1,                      # "run it" on a repair review: its own button
        "api/v1/admin_repair.py": 1,                       # the operator's re-run
    }


def test_only_those_buttons_open_the_gate():
    assert set(_callers(r"\b(?:start_gate|GATE)\.pressed\(")) == {
        "application/card_press.py", "api/v1/repair_review.py", "api/v1/admin_repair.py"}


def test_a_launch_that_is_not_a_dispatch_only_carries_an_approved_run_on():
    assert set(_callers(r"get_pipeline_launcher\(\)\.launch\(")) <= {
        "application/pipeline_run.py",                     # dispatch itself, behind the gate
        "application/worker_handoff.py",                   # a worker that went away: the same job goes on
        "maintenance/cleanup.py", "maintenance/unclaimed_requeue.py", "application/unclaimed_requeue.py"}


def test_a_change_run_and_a_first_round_have_one_caller_each_the_press():
    assert _callers(r"\bstart_change\(") == {"application/card_press.py": 1}
    assert _callers(r"\b(?:LEAD\.)?start_first_round\b") == {"application/card_press.py": 1, "application/study_lead.py": 3}   # (a doc, a doc and its name)
    assert _callers(r"\bstart_family\(") == {"application/card_press.py": 1}
    assert _callers(r"\bVS\.make\(") == {"application/card_press.py": 1}


def test_a_change_is_started_only_where_the_press_says_so():
    """send_change has three callers: the route and the chat send it unpressed (a card), the card's press pressed."""
    assert set(_callers(r"\bsend_change\(")) == {"api/v1/simulation.py", "api/v1/chat.py", "api/v1/chat_card.py",
                                                 "application/card_press.py"}
    for path in ("api/v1/simulation.py", "api/v1/chat.py"):
        assert "pressed=True" not in (SRC / path).read_text(encoding="utf-8"), path
    for name in ("_change_request", "_second_look"):
        body = _body("api/v1/simulation.py", name)
        assert body.index("pressed") < body.index("JobRepository()"), name


def test_no_chat_message_route_starts_anything():
    """The chat's route module and the message authority name no start at all."""
    for path in ("api/v1/chat.py", "agents/intake/message.py", "application/engineer_chat.py"):
        src = (SRC / path).read_text(encoding="utf-8")
        code = "\n".join(line.split("#")[0] for line in src.splitlines())
        for start in (r"confirm_pending_approval\(", r"\bdispatch\(", r"start_round\(", r"start_family\(", r"start_change\("):
            assert not re.search(start, code), f"{path}: {start}"
