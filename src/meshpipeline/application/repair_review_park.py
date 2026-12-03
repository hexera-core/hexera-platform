# Responsibility: Decide whether a finished repair run parks for review, and persist what it left for a person.
# Owns: the park rule, the kept operations a park carries, and the park + item writes.
# Boundaries: it decides and writes inside the caller's transaction; the status transition and the
#             commit belong to terminal_finalize, so the park lands with the status or not at all.
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from meshpipeline.persistence.models import JobStatus
from meshpipeline.settings import cad_repair as rcfg

logger = logging.getLogger(__name__)


class OpenParkExists(Exception):
    """The job already has an open park - a defect: the run route closes it before a re-run."""


@dataclass(frozen=True)
class ReviewPlan:
    """What a finished run owes the review: its items, and a park when the run is waiting on them."""

    items: list = field(default_factory=list)
    park: bool = False
    kept_operations: list = field(default_factory=list)
    source_sha256: str = ""
    geometry_session_id: str = ""
    #: `[{item_id, outcome, reason}]` for directives that ran this time, written back onto their items.
    outcomes: list = field(default_factory=list)
    #: how many items the mint cap dropped (state `repair_review_truncated`); 0 when none were
    truncated: int = 0


def kept_operations(state: dict) -> list[dict]:
    """The operations the repair settled (status == kept) - what a resumed run starts from."""
    attempt = state.get("repair_attempt") or {}
    return [dict(op) for op in (attempt.get("operations") or [])
            if isinstance(op, dict) and op.get("status") == "kept"]


def source_sha256(state: dict) -> str:
    """The upload's digest: what a promoted repair names as the upload (a repair after a simplification replaced the
    simplified file, so its `original` is not the upload), else what it replaced, else what a promoted simplification
    replaced, else the geometry's. Never the repaired or simplified bytes the run went on to mesh."""
    rep = state.get("repair_lineage") or {}
    for known in (rep.get("upload"), rep.get("original"), (state.get("simplify_lineage") or {}).get("original")):
        if isinstance(known, dict) and known.get("sha256"):
            return str(known["sha256"])
    return str(((state.get("geometry") or {}).get("ref") or {}).get("sha256") or "")


def is_system_failure(*, api_failure: bool, timed_out: bool, delivery=None) -> bool:
    """Whether a run's ending is OUR failure, which never parks for a person's geometry review.

    A model API outage, the pipeline deadline, and an artifact delivery that did not succeed: the
    last turns a built mesh into a failed run (final_result.apply_delivery), and parking that would
    ask a customer to change geometry when storage was the problem.
    """
    delivered_badly = delivery is not None and not bool(getattr(delivery, "succeeded", True))
    return bool(api_failure) or bool(timed_out) or delivered_badly


def plan_review(state: dict, *, status: JobStatus,
                system_failure: bool = False) -> ReviewPlan | None:
    """None when review is off or the run left nothing for a person.

    A SYSTEM failure or a timeout never parks (and persists no items): it is not about the file, a
    person's decisions cannot cure it, and its blameless note must be the message.

    A failed run with candidates parks; a succeeded one keeps its status and only records the
    items. Any other status (a crash, a cancel) is not this module's to decide.
    """
    if not rcfg.CAD_REPAIR_REVIEW_ENABLED:
        return None
    items = list(state.get("repair_review_candidates") or [])
    outcomes = list(state.get("repair_directive_outcomes") or [])
    if status == JobStatus.failed and system_failure:
        return None
    if (not items and not outcomes) or status not in (JobStatus.failed, JobStatus.succeeded):
        return None
    truncated = max(int(state.get("repair_review_truncated") or 0), 0)
    # "AUTO-ACCEPT REPAIRS (SKIP REVIEW)" (CRS v5 beta): the customer, allowed by their
    # organisation, told this run not to stop for a review - its items are recorded, never parked
    from meshpipeline.pipeline.repair_goal import bypass_review
    if status == JobStatus.succeeded or not items or bypass_review(state):
        return ReviewPlan(items=items, outcomes=outcomes, truncated=truncated)
    return ReviewPlan(items=items, outcomes=outcomes, park=True, truncated=truncated,
                      kept_operations=kept_operations(state),
                      source_sha256=source_sha256(state),
                      # THE CHAT SESSION id: the same id the console's
                      # GET /geometry/{session_id}/check/skin route (api/v1/geometry.py) serves
                      # the part's skin under, because the job's `session_id` is the session the
                      # upload created (api/v1/upload.py create_session).
                      geometry_session_id=str(state.get("session_id") or ""))


def with_held(plan: ReviewPlan | None, ref: dict | None) -> ReviewPlan | None:
    """The park with the HELD REPAIR's reference on each waiting change's proposal
    (application/repair_held.py), so the answer resumes the run with the repair the person reviewed.
    Only a park's change-review items carry it; with no reference the plan is unchanged, and
    approving it then says plainly the repair is gone (api/v1/repair_review.run_review)."""
    if plan is None or not plan.park or not ref:
        return plan
    from dataclasses import replace

    from meshpipeline.pipeline.repair_result import REVIEW_ORIGIN

    def _held(item: dict) -> dict:
        if item.get("origin") != REVIEW_ORIGIN or not isinstance(item.get("proposal"), dict):
            return item
        return {**item, "proposal": {**item["proposal"], "candidate": dict(ref)}}

    return replace(plan, items=[_held(dict(i)) for i in plan.items])


async def with_proposals(plan: ReviewPlan | None, job_id: str,
                         stopped_because: str = "") -> ReviewPlan | None:
    """The plan with the LLM's proposals filled in for items the rules had nothing for.

    Runs BEFORE persistence, so the items are written once, already proposed. Bounded by the
    proposer's call and timeout caps; fail-open: any failure returns the plan unchanged.
    """
    if plan is None or not plan.park or not plan.items:
        return plan  # only a park has somebody waiting on proposals
    try:
        from dataclasses import replace

        from meshpipeline.agents.repair_review.proposer import propose_for_groups
        return replace(plan, items=await propose_for_groups(
            list(plan.items), job_id=job_id, stopped_because=stopped_because))
    except Exception as exc:  # noqa: BLE001 - proposals are a convenience, never a reason to lose a park
        logger.warning("repair review proposals skipped for job %s: %s", job_id, type(exc).__name__)
        return plan


async def settle_left(plan: ReviewPlan | None, session_factory, job_id: str,
                      repo=None) -> tuple[ReviewPlan | None, dict]:
    """`(plan, left)`: a park never re-asks what the engineer already answered "leave it".

    "Leave it" is an answer: this defect is fine, mesh the part with it. A re-run that fails again
    and mints the same defects would otherwise park on the same questions forever. So an item whose
    fingerprint's LATEST decision on this job was `left` is not put to the engineer again. When
    nothing else is left to ask, the park is withdrawn and the run fails as an ordinary failure;
    `left` (`{"count", "codes"}`) is what its message says was left. Items the engineer did not
    answer (`unreviewed`), or whose fix could not be done safely, are asked again as before.

    Only a park is touched: a delivered run's offered items are recorded as they are. FAIL-OPEN:
    a history that cannot be read leaves the plan as it was.
    """
    if plan is None or not plan.park or not plan.items:
        return plan, {}
    try:
        from meshpipeline.persistence.repositories.repair_review_repository import (
            RepairReviewRepository,
        )
        async with session_factory() as db:
            rows = await (repo or RepairReviewRepository()).decided_items(db, uuid.UUID(job_id))
    except Exception as exc:  # noqa: BLE001 - a park that re-asks beats a run that loses its park
        logger.warning("repair review: decision history unreadable for job %s (%s) - parking on "
                       "every item", job_id, type(exc).__name__)
        return plan, {}
    # PER (ENTITY, PROBLEM), the mint's own key: one face can carry two items, and "leave it" on
    # one code must not retire the other, unanswered, code on the same face.
    latest: dict[tuple[str, str], str] = {}
    for row in rows:                       # oldest decision first: the last one written wins
        if row.fingerprint:
            latest[(row.fingerprint, str(getattr(row, "defect_code", "") or ""))] = row.state
    left = [i for i in plan.items
            if latest.get((i.get("fingerprint") or "", str(i.get("defect_code") or ""))) == "left"]
    if not left:
        return plan, {}
    fresh = [i for i in plan.items if i not in left]
    from dataclasses import replace
    if fresh:
        return replace(plan, items=fresh), {}
    codes: dict[str, int] = {}
    for item in left:
        code = str(item.get("defect_code") or "defect")
        codes[code] = codes.get(code, 0) + 1
    ended = (ReviewPlan(outcomes=list(plan.outcomes)) if plan.outcomes else None)
    return ended, {"count": len(left), "codes": codes}


async def open_park_exists(db, job_id: uuid.UUID, repo=None) -> bool:
    from meshpipeline.persistence.repositories.repair_review_repository import (
        RepairReviewRepository,
    )
    return (await (repo or RepairReviewRepository()).open_park(db, job_id)) is not None


async def write_review(db, job_id: uuid.UUID, plan: ReviewPlan, repo=None) -> uuid.UUID | None:
    """Persist the plan in the caller's transaction; returns the new park's id, or None."""
    from meshpipeline.persistence.repositories.repair_review_repository import (
        RepairReviewRepository,
    )
    repo = repo or RepairReviewRepository()
    park_id = None
    if plan.park:
        if await open_park_exists(db, job_id, repo):
            raise OpenParkExists(str(job_id))
        park = await repo.create_park(db, job_id, plan.kept_operations, plan.source_sha256,
                                      plan.geometry_session_id)
        park_id = park.id
    items = await _close_the_loop(db, job_id, plan, repo)
    await repo.add_items(db, job_id, park_id, items)
    return park_id


async def _close_the_loop(db, job_id: uuid.UUID, plan: ReviewPlan, repo) -> list[dict]:
    """Record what became of the last review's directives, and give re-minted items their history.

    FAIL-OPEN, in its own savepoint: the park matters more than its history, and a failed
    statement must not poison the caller's transaction.
    """
    if not (plan.outcomes or plan.items):
        return plan.items
    from meshpipeline.application.repair_review_minting import attach_history
    sp = None
    try:
        sp = await db.begin_nested()
        for outcome in plan.outcomes:
            try:
                item_id = uuid.UUID(str(outcome["item_id"]))
            except (KeyError, ValueError):
                continue
            await repo.record_outcome(db, item_id, outcome)
        prior: dict[tuple[str, str], list[dict]] = {}
        for row in await repo.decided_items(db, job_id):
            if row.fingerprint:
                key = (row.fingerprint, str(getattr(row, "defect_code", "") or ""))
                prior.setdefault(key, []).append(
                    {**dict(row.decision or {}), "state": row.state,
                     "decided_at": row.decided_at.isoformat() if row.decided_at else None})
        items = attach_history(plan.items, prior)
        await sp.commit()
        return items
    except Exception as exc:  # noqa: BLE001
        logger.warning("repair review: outcomes/history skipped for job %s: %s", job_id,
                       type(exc).__name__)
        if sp is not None:
            try:
                await sp.rollback()
            except Exception:  # noqa: BLE001
                pass
        return plan.items
