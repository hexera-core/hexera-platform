# Responsibility: THE ONE KEY THAT STARTS WORK (Areen, 18 Dec: "The chat will never go on to mesh unless u click the
#   approve/proceed button"): every place that creates a job, starts a study or saves a version asks here first, and
#   only the request of a button the user pressed opens it (docs/RULES.md CHAT-card1).
# Owns: the grant a pressed button holds while its own request runs (what it may start, and how many), and the refusal.
# Boundaries: no storage, no words, no model: it never reads what the user typed. A grant lives in the context of one
#   request (a ContextVar) and ends with it, so no chat message, engineer tool, worker or unasked turn can hold one.
# Collaborates with: application/card_press.py (the card's Proceed), application/pipeline_run.py (dispatch),
#   application/study_service.py (a study's first round), application/version_service.py (make),
#   api/v1/repair_review.py and api/v1/admin_repair.py (their own buttons).
"""NOTHING STARTS WITHOUT A PRESS.

Work that was approved goes on without a new press: a worker taking a queued job, the reaper launching an approved job
again (both use the launcher, not dispatch), a study's later rounds inside its approved budget.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

#: who may open the gate: the card's Proceed, the repair review's "run it", the operator's re-run
CARD, REPAIR_REVIEW, OPERATOR = "card", "repair_review", "operator"
#: the kinds of card whose press creates a job, starts a study, saves a version
JOB_KINDS = ("plan", "change")
STUDY_KINDS = ("study", "family")


class NotPressed(RuntimeError):
    """Work asked for without the button's own request. Nothing was started."""


@dataclass
class Grant:
    by: str
    session_id: str = ""
    card_id: str = ""
    revision: int = 0
    kind: str = ""
    ref: str = ""
    #: what this press has started so far (one press starts one job, or one study)
    used: list[str] = field(default_factory=list)


_grant: ContextVar[Grant | None] = ContextVar("start_grant", default=None)


@contextmanager
def pressed(by: str, **what) -> Iterator[Grant]:
    """The request of a button the user pressed: what it may start, for as long as this request runs."""
    g = Grant(by=by, **what)
    token = _grant.set(g)
    try:
        yield g
    finally:
        _grant.reset(token)


def card_pressed() -> str:
    """The id of the card whose Proceed this request is, "" when it is none."""
    g = _grant.get()
    return g.card_id if g is not None and g.by == CARD else ""


def _refuse(what: str) -> NotPressed:
    return NotPressed(f"{what} was not started: nothing starts without the user's Proceed on its card")


def require_job(session_id: str, job_id: str) -> None:
    """A new job of this part may be launched now, or NotPressed. One press launches one job."""
    g = _grant.get()
    if g is None:
        raise _refuse("the mesh")
    if g.by != CARD:
        return
    if g.kind not in JOB_KINDS or (g.session_id and session_id and g.session_id != str(session_id)):
        raise _refuse("the mesh")
    if g.used and g.used != [str(job_id)]:
        raise _refuse("a second mesh")
    g.used = [str(job_id)]


def require_study(session_id: str, study_id: str) -> None:
    """This study or mesh family may start (its first round), or NotPressed."""
    g = _grant.get()
    if g is None or g.by != CARD or g.kind not in STUDY_KINDS or g.ref != str(study_id) \
            or (g.session_id and g.session_id != str(session_id)):
        raise _refuse("the study")
    g.used = [str(study_id)]


def require_version(proposal_id: str) -> None:
    """This version may be saved, or NotPressed."""
    g = _grant.get()
    if g is None or g.by != CARD or g.kind != "version" or g.ref != str(proposal_id):
        raise NotPressed("the version was not saved: it is saved only on the user's Proceed on its card")
    g.used = [str(proposal_id)]


__all__ = ["CARD", "Grant", "JOB_KINDS", "NotPressed", "OPERATOR", "REPAIR_REVIEW", "STUDY_KINDS", "card_pressed", "pressed",
           "require_job", "require_study", "require_version"]
