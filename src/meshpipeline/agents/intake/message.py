# Responsibility: Accept one inbound user message and settle its consequence for the gate.
# Owns: the inbound shape, the message outcome, the gate transition, and the durable turn.
# Boundaries: the message and its gate consequence are committed together.
from __future__ import annotations

import asyncio
import enum
import re
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import meshpipeline.settings.policy as polcfg
from meshpipeline.agents.intake import approval as ap
from meshpipeline.agents.intake import unit_clarification as uc


@dataclass(frozen=True)
class InboundMessage:

    session_id: uuid.UUID
    owner_id: str
    content: str
    #: The TENANT the durable consequences of this message are stamped with. Carried on the
    #: inbound message rather than passed alongside it because every write this turn can reach -
    #: the geometry interpretation below, and the job the approval authority creates - belongs to
    #: the same tenant as the message itself. Empty for a principal that names no organisation,
    #: which stamps owner_id alone; see persistence/repositories/tenant_scope.
    organization_id: str = ""
    #: WHAT THE MESSAGE CARRIES BESIDE ITS WORDS (contracts/user_notes.carried): the files the user attached, as
    #: their stored rows, and the faces they picked on the model. Kept on the user's turn; empty for most messages.
    attachments: tuple[dict, ...] = ()
    faces: tuple[dict, ...] = ()
    #: THE CARD THE MESSAGE ANSWERS (contract 8.3 context: {"study": id} or {"version": id} from the card's Proceed).
    #: None for a message typed with no card.
    context: Mapping | None = None

    def carried(self) -> dict:
        from meshpipeline.contracts.user_notes import carried
        return carried({"attachments": list(self.attachments), "faces": list(self.faces)})


class MessageStatus(str, enum.Enum):

    #: nothing gate-related happened - run the intake turn
    proceed = "proceed"
    #: the session's run is still in flight; the message was recorded and nothing else happens.
    #: Once that run ends the same session takes the next message as the start of another run.
    already_dispatched = "already_dispatched"
    #: an unambiguous approval - the route hands off to the approval authority
    approve = "approve"
    #: an ambiguous reply to a standing approval; asked once, deterministically
    approval_deferred = "approval_deferred"
    #: a correction or rejection; the snapshot can never dispatch again - then run the turn
    approval_invalidated = "approval_invalidated"
    #: the physical scale is unsettled; the question (or the refusal) is the whole reply
    unit_question = "unit_question"
    #: the user named a unit; it is durably bound - then run the turn
    unit_recorded = "unit_recorded"
    #: the user said the file is in another unit than the one settled: it is recorded, every size
    #: derived under the old one is re-read, and the reply says so - no model turn
    unit_changed = "unit_changed"
    #: the geometry check is drawing the part: the turn is answered with a holding line
    geometry_hold = "geometry_hold"
    #: the words did not say what the mesh is for (CFD, FEA, cooling, heat in a solid), or an FEA
    #: part's analysis type is still open: the application's one short question, with buttons, is
    #: the whole reply (application/purpose_map)
    purpose_question = "purpose_question"
    #: a yes before the notes were finalized: they are read first, and the same yes then starts the
    #: run (NOTE-5)
    reading_first = "reading_first"
    #: a bare yes with no plan awaiting it: never the model's - our fixed line with the true state, and the plan
    #: offered again when there is one (a run that did not start, a plan that expired)
    yes_nothing_pending = "yes_nothing_pending"
    #: CHAT-llm12: words before any route that do not choose one - answered by the route's reply writer as a person
    #: would answer them (write_reply = STAGE_BEFORE_ROUTE), never with the questionnaire's next question
    before_route_talk = "before_route_talk"
    #: THE PLAN STEP'S CONVERSATION (NOTE-18): a mesh requirement typed in the chat while the plan stands - kept as a
    #: note; the route reads it for the checklist and answers with what was taken in (agents/intake/plan_talk)
    requirement = "requirement"
    #: a question about the mesh at the plan step (NOTE-20): nothing kept; the route answers it from the plan's numbers
    plan_question = "plan_question"
    #: the session does not exist for this owner
    not_found = "not_found"


class GateChange(str, enum.Enum):

    none = "none"
    approval_deferred = "approval_deferred"
    approval_invalidated = "approval_invalidated"
    unit_asked = "unit_asked"
    unit_answered = "unit_answered"
    unit_changed = "unit_changed"


@dataclass(frozen=True)
class GateTransition:

    change: GateChange = GateChange.none
    revision: str = ""
    approval_status: str = ""
    reason: str = ""

    @property
    def invalidated_approval(self) -> bool:
        return self.change is GateChange.approval_invalidated


@dataclass(frozen=True)
class PreviousRun:
    """The run this conversation already made, now over. Carried to the intake turn so the
    model can propose 'the same again' from what that run was approved with and say how it
    ended; it records nothing - every value is a proposal until the user confirms it and the
    approval authority takes a FRESH approval for the new run."""

    job_id: str
    #: the job's status value ("succeeded", "failed", ...); empty when the row is gone
    status: str = ""
    #: the verdict the user was shown for that run, as application code rendered it
    outcome: str = ""
    #: WHAT IT DELIVERED, measured (application/run_facts) - facts of the result, never requirements:
    #: the mesh's cell or element count (None when not delivered or not readable), the engine that
    #: built it, and what it was for. The chat answers "how big is it?" from these, not a guess.
    cells: int | None = None
    engine: str = ""
    purpose: str = ""
    #: CHAT-F1: the run this one was made after in the conversation (the delivered mesh a change was asked on), "" for
    #: a session's first run - so "what changed there?" is answered from both meshes
    earlier_job_id: str = ""

    def as_state(self) -> dict:
        out: dict = {"job_id": self.job_id, "status": self.status, "outcome": self.outcome}
        out.update({k: v for k, v in (("cells", self.cells), ("engine", self.engine),
                                      ("purpose", self.purpose), ("earlier_job_id", self.earlier_job_id)) if v})
        return out


@dataclass(frozen=True)
class MessageOutcome:

    status: MessageStatus
    transition: GateTransition = field(default_factory=GateTransition)
    #: the refreshed session, for the caller that goes on to run the intake turn
    session: Any = None
    #: this turn handed the user's words to the geometry naming (so a failed commit withdraws it)
    queued_naming: bool = False
    #: a deterministic reply, when the authority answered without the model
    reply: str = ""
    job_id: Any = None
    awaiting_confirmation: bool = False
    #: set when this conversation has already run once and that run is over: the intake turn
    #: that follows is the start of another run on the same geometry
    previous_run: PreviousRun | None = None
    #: THE STAGE OPENS AGAIN: the user changed the analysis after the stage (FEA <-> CFD), so the part is
    #: checked again on the new route's stage - the console watches the check again
    restage: bool = False
    #: THE STAGE'S FORM, SET FROM THE CHAT: a flow the user stated while the stage waits on Proceed (the
    #: flow-kind question's buttons, FLOW-1) - {"flow", "input_kind"} for "The fluid flows" and "The file is"
    stage_flow: dict | None = None
    #: the note a requirement message was kept as (NOTE-18): its words, files and faces
    note: dict | None = None
    #: CHAT-llm2: a plan_question that is small talk or off topic - answered like a person, nothing read or kept
    chat: bool = False
    #: CHAT-llm5: the stage the route's reply writer answers this message at ("" = `reply` is the answer, already
    #: kept); `reply` is then the fallback, kept by the route with whatever it says
    write_reply: str = ""

    @property
    def answered(self) -> bool:
        return self.status in (MessageStatus.approval_deferred, MessageStatus.unit_question,
                               MessageStatus.already_dispatched, MessageStatus.geometry_hold,
                               MessageStatus.unit_changed, MessageStatus.purpose_question,
                               MessageStatus.reading_first, MessageStatus.yes_nothing_pending,
                               MessageStatus.before_route_talk)

    @property
    def continues_to_intake(self) -> bool:
        return self.status in (MessageStatus.proceed, MessageStatus.approval_invalidated,
                               MessageStatus.unit_recorded)


#: CHAT-llm5: the part check is being drawn (MessageOutcome.write_reply)
STAGE_CHECKING = "checking"
#: CHAT-llm12: the part is on screen and no route is chosen (MessageOutcome.write_reply)
STAGE_BEFORE_ROUTE = "before_route"
#: the part check waits for nothing but the file's unit: their words answered, the unit question after them
STAGE_UNIT = "unit"


def _words_owed_an_answer(text: str) -> bool:
    """CHAT-llm5: a message with words of its own - not a button's text, not a bare "ok" - gets the model's answer
    while the part is drawn."""
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.application.geometry_hold import CONTINUE_TEXT
    t = str(text or "").strip()
    words = PT.words_of(t).split()
    return bool(words) and t != CONTINUE_TEXT and not (len(words) <= 2 and set(words) <= _ACKS)


_ACKS = frozenset({"ok", "okay", "k", "yes", "yep", "sure", "fine", "cool", "go", "proceed", "continue", "next"})


def _revision(messages) -> str:
    from meshpipeline.agents.intake import admission_token as at
    return at.revision_of(messages)


#: The answer while this session's run is still in flight. It says what the user CAN do; the
#: line it replaces ("already running") named nothing, and stood forever - it was the answer to
#: every message for the rest of the session's life, hours after the run had ended.
#: (CHAT-llm5: no job id in it - the route has the model write the reply to the message, this is its fallback)
STILL_RUNNING_REPLY = (
    "The mesh is still being made. You can watch it here. "
    "Once it finishes, tell me in this chat whether to run the same requirements again or what "
    "to change, and I will set up the next run. To mesh a different file, start a new session.")


@dataclass(frozen=True)
class _LastRun:
    """The run this session's last approval created, read under the row lock."""

    job_id: uuid.UUID
    status: str
    outcome: str
    engine: str = ""
    purpose: str = ""
    #: whether it ever started (a run refused at dispatch ends failed without starting)
    started: bool = True
    #: CHAT-F1: the run before it in the conversation (a change run's delivered mesh it changed), else ""
    earlier_job_id: str = ""

    @property
    def live(self) -> bool:
        from meshpipeline.persistence.job_state import is_active
        return is_active(self.status)

    @property
    def previous(self) -> PreviousRun:
        return PreviousRun(job_id=str(self.job_id), status=self.status, outcome=self.outcome,
                           engine=self.engine, purpose=self.purpose, earlier_job_id=self.earlier_job_id)


def _dispatched_job_id(gate: dict) -> uuid.UUID | None:
    """The job the gate's approval snapshot dispatched, if it ever did. Only the approval
    transaction writes `job_id` onto a snapshot (agents/intake/approval.py), and a later
    invalidation keeps it, so its presence - not the status - is the record that a run was made.
    A fresh snapshot from a new submission carries none."""
    raw = (gate.get("approval") or {}).get("job_id")
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None


def _outcome_of(job) -> str:
    """What the user was told when that run ended, from its durable final result."""
    stored = getattr(job, "final_result", None) if job is not None else None
    if not stored:
        return ""
    try:
        from meshpipeline.application.final_result import FinalResult, render_message
        return render_message(FinalResult.from_dict(dict(stored)))[:1500]
    except Exception:                                # noqa: BLE001 - context, never a gate
        return str(stored.get("outcome_code") or "")


def _marked_runs(messages: Sequence[Any]) -> list[str]:
    """The runs the conversation marks, in the order they started (a run's id rides on the message it started after:
    the approval's link, and a change run's kept reply - keep_change_request). Pure."""
    out: list[str] = []
    for m in messages or ():
        raw = m.get("job_id") if isinstance(m, dict) else None
        if raw and str(raw) not in out:
            out.append(str(raw))
    return out


def _run_chain(base: Any, messages: Sequence[Any]) -> tuple[Any, str]:
    """CHAT-F1 (dev, 11 Dec, session 4ada626d): the newest run of the chain that starts at `base` - a change run asked
    on its delivered mesh (from the Changes box or the chat) is marked after it in the conversation and is newer - and
    the run marked before the newest ("" for the conversation's first run). `base` is returned as it came when the
    conversation marks nothing after it. Pure."""
    marked = _marked_runs(messages)
    key = str(base)
    if key not in marked:
        return base, ""
    at = marked.index(key)
    if marked[-1] == key:
        return base, (marked[at - 1] if at else "")
    try:
        return uuid.UUID(marked[-1]), marked[-2]
    except ValueError:
        return base, ""


async def _last_run(db, *, locked, gate: dict, job_repo) -> _LastRun | None:
    """The session's last run: the one it is linked to while it holds a link, else the one its
    dispatched snapshot records (the link is released once that run has ended; see `accept`) -
    and then the newest change run made on it since (CHAT-F1: those are marked in the
    conversation; the chat read the first run's mesh after a change run had delivered).
    Read by id, unscoped: the id comes off a session row already proven to be this owner's, and
    a job is only ever linked to the session that approved it - the link IS the scoping."""
    job_id = getattr(locked, "job_id", None) or _dispatched_job_id(gate)
    if not job_id:
        return None
    job_id, earlier = _run_chain(job_id, list(getattr(locked, "messages", None) or []))
    if job_repo is None:
        from meshpipeline.persistence.repositories.job_repository import JobRepository
        job_repo = JobRepository()
    job = await job_repo.get_internal(db, job_id)
    raw_status = getattr(job, "status", None) if job is not None else None
    status = str(getattr(raw_status, "value", raw_status) or "")
    from meshpipeline.application.run_facts import of_final_result
    made = of_final_result(getattr(job, "final_result", None) if job is not None else None)
    return _LastRun(job_id=job_id, status=status, outcome=_outcome_of(job), **made,
                    started=job is None or getattr(job, "started_at", None) is not None, earlier_job_id=earlier)


async def accept(inbound: InboundMessage, *, session_repo, db_factory, logger,
                 job_repo=None) -> MessageOutcome:
    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, inbound.session_id)
        if locked is None or locked.owner_id != inbound.owner_id:
            # No write, no lock held for long, and deliberately indistinguishable from "no such
            # session": a caller must not learn that someone else's session exists.
            return MessageOutcome(status=MessageStatus.not_found)

        # Snapshot the transcript BEFORE the append. `append_message` re-reads the same row
        # through the identity map, so it mutates `locked.messages` in place - reading it
        # afterwards and appending again would count this message twice and produce a revision
        # that matches no conversation that ever existed.
        messages = list(getattr(locked, "messages", None) or [])
        # only the files THIS session holds are carried, as their kept rows (application/chat_attachments)
        extra = await _with_text(locked, _carried_here(locked, inbound.attachments, inbound.faces))
        if extra:
            await session_repo.append_message(db, inbound.session_id, "user", inbound.content, extra=extra)
        else:
            await session_repo.append_message(db, inbound.session_id, "user", inbound.content)
        messages.append({"role": "user", "content": inbound.content, **extra})
        revision = _revision(messages)

        gate = dict(getattr(locked, "intake_gate", None) or {})
        # A SESSION WITH A RUN. While that run is in flight the session is closed to everything
        # but this answer: the message is still recorded - the user said it, so the transcript
        # shows it - but nothing else happens, and above all nothing can dispatch. Once the run
        # has ended the session moves on: the link to it is released, under this same lock and in
        # this same transaction, so the approval authority later sees a session with no run -
        # exactly what it saw before the first approval - and the next run needs a fresh
        # submission and a fresh approval like any other. The ended run is carried to the intake
        # turn as context, not as state: the model proposes from it and records nothing.
        previous: PreviousRun | None = None
        run = await _last_run(db, locked=locked, gate=gate, job_repo=job_repo)
        if run is not None and run.live:
            await db.commit()
            return MessageOutcome(
                status=MessageStatus.already_dispatched, job_id=run.job_id,
                transition=GateTransition(revision=revision),
                reply=STILL_RUNNING_REPLY.format(job_id=run.job_id))
        if run is not None:
            previous = run.previous
            if getattr(locked, "job_id", None):
                await session_repo.release_job(db, inbound.session_id)
                logger.info("intake message: run %s has ended (%s) - session %s moves on to "
                            "another run", run.job_id, run.status or "record gone",
                            inbound.session_id)

        # A CARD'S MESSAGE (the study's or a version's Proceed, or any word while a study holds the part's Proceed) is
        # Opus's to read: never the mesh plan's approval, never the "nothing is waiting" reply (dev, 18 Dec)
        card = await card_turn(inbound, locked)
        # NO WORD RULE BEFORE OPUS (clean-out rule 3): on the engineer's session a typed message is Opus's to read -
        # "yes" after a delivered run included (it answers Opus's own question there)
        opus = await opus_reads(inbound, locked, gate=gate, messages=messages)
        nothing = None if (card or opus) else yes_with_nothing_pending(inbound.content, gate, run, messages)
        if nothing is not None:
            # A BARE YES WITH NO PLAN AWAITING IT never reaches the model: after a run refused at dispatch it wrote
            # "The run is submitted. The application handles mesh generation..." and no run was (m483 round 10)
            reply, gate_after = nothing
            if gate_after is not None:
                await session_repo.set_intake_gate(db, inbound.session_id, gate_after)
            await session_repo.append_message(db, inbound.session_id, "assistant", reply)
            await db.commit()
            logger.info("intake message: a yes with nothing pending - %s - session=%s",
                        "the plan offered again" if gate_after is not None else "no plan yet", inbound.session_id)
            return MessageOutcome(status=MessageStatus.yes_nothing_pending, reply=reply,
                                  awaiting_confirmation=gate_after is not None,
                                  transition=GateTransition(revision=revision), previous_run=previous)

        outcome = await _settle(inbound, db, gate=gate, locked=locked, messages=messages,
                                revision=revision, session_repo=session_repo, logger=logger, card=card,
                                opus=opus)
        try:
            await db.commit()
        except Exception:
            if outcome.queued_naming:
                # the naming was queued for a turn that will not exist: let the next one hold.
                # A wait-only turn queued nothing, and must not withdraw an earlier turn's request.
                from meshpipeline.application import geometry_hold as gh
                gh.withdraw_naming(str(inbound.session_id))
            raise

    if outcome.status is MessageStatus.approve:
        # Dispatch is the approval authority's, and it takes the lock itself. Hand back the
        # session it must operate on, read after this transaction committed.
        async with db_factory() as db:
            fresh = await session_repo.get_for_owner(db, inbound.session_id, inbound.owner_id)
        return MessageOutcome(status=MessageStatus.approve, session=fresh,
                              transition=outcome.transition, previous_run=previous)

    if outcome.continues_to_intake:
        async with db_factory() as db:
            fresh = await session_repo.get_for_owner(db, inbound.session_id, inbound.owner_id)
        if fresh is None:
            return MessageOutcome(status=MessageStatus.not_found)
        return MessageOutcome(status=outcome.status, session=fresh,
                              transition=outcome.transition, previous_run=previous)
    return outcome


def _engineer_session(locked) -> bool:
    """An FEA solid's plan step or after a run: the AI mesh engineer answers every message there (addendum 1:
    one voice) - this authority still decides only whether the run starts."""
    try:
        from meshpipeline.application import engineer_chat as EC
        return bool(EC.applies(locked))
    except Exception:  # noqa: BLE001 - unknown is the old path
        return False


#: the context keys that name a card waiting for the user's Proceed (contract 8.3)
CARD_KEYS = ("study", "version")


async def card_turn(inbound: InboundMessage, locked) -> str:
    """WHY THIS MESSAGE IS A CARD'S AND NOT THE MESH PLAN'S, in a few words for the log; "" when it is not.
    - It carries a card's context ({"study": id} or {"version": id}): the Proceed on that card.
    - Or, on the engineer's session, another kind of card is in front (a study, family or version: one card waits,
      Areen 18 Dec) or a study runs: the old plan's Proceed is withdrawn, so a bare "Proceed", "looks good" or "go" is
      Opus's to read (application/card_rule.holds_plan).
    Dev, 18 Dec: Proceed on the study card was taken as the plan's approval and started a plain mesh job; the study
    stayed waiting and Opus never saw the turn."""
    ctx = inbound.context or {}
    for k in CARD_KEYS:
        if str(ctx.get(k) or "").strip():
            return f"context.{k}"
    if not _engineer_session(locked):
        return ""
    import asyncio
    try:
        from meshpipeline.application import card_rule as CR
        return await asyncio.to_thread(CR.holds_plan, str(inbound.session_id))
    except Exception:  # noqa: BLE001 - unknown: the plan's own path stands
        return ""


#: the words the plan card's Proceed button sends (ui/js/main.js proceedPlan)
PROCEED_BUTTON = "Proceed"
#: how long a failed Opus turn counts as "Opus not reachable" for this chat: the word rules answer meanwhile
OPUS_DOWN_S = 15 * 60


def _opus_reachable(session_id: str) -> bool:
    """WHETHER OPUS ANSWERS THIS CHAT NOW: no turn of the last OPUS_DOWN_S failed (the model or the worker did not
    answer), and none is stuck past its limit. Unknown counts as reachable: the message then goes to Opus, and a turn
    that cannot be queued says so (engineer_chat.NO_ANSWER: send it again, or press Proceed)."""
    try:
        from meshpipeline.application import engineer_chat as EC
        got = EC.owed(str(session_id)) or {}
    except Exception:  # noqa: BLE001
        return True
    since = float(got.get("since") or 0.0)
    status = str(got.get("status") or "")
    if status == "failed" and time.time() - since < OPUS_DOWN_S:
        return False
    return not (status == "thinking" and time.time() - since > EC.TALK_LIMIT_S + 120)


def _proceed_armed(inbound: InboundMessage, gate: dict, messages: list) -> bool:
    """The plan card's own Proceed, answering exactly the plan offered for this message (the approval authority's
    verify would take it): our button, not words to read."""
    if inbound.content.strip() != PROCEED_BUTTON or inbound.attachments or inbound.faces:
        return False
    approval = gate.get("approval")
    if not ap.is_live(approval):
        return False
    users = sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "user")
    return int((approval or {}).get("expected_confirmation_msg_count", -1)) == users


async def opus_reads(inbound: InboundMessage, locked, *, gate: dict, messages: list) -> str:
    """RULE 3 OF THE CLEAN-OUT (integration, 18 Dec): NO WORD RULE OVERRIDES OPUS WHILE IT IS REACHABLE. On the
    engineer's session every message is Opus's to read - a "yes" after a delivered run, a unit, the other analysis
    named, "ok" to the conditions, "go ahead" or "looks good" to the plan - except our own buttons: the plan card's
    Proceed answering the plan offered for it, and a click on a choice we offered (_ours). Opus starts the plan on a
    clear yes in words itself (start_plan: code checks the words are this message's). The word rules stay for the
    other routes, and answer here only while Opus is not reachable. The reason in a few words for the log; ""
    when the word rules read it."""
    if not _engineer_session(locked):
        return ""
    import asyncio
    if ap.is_live(gate.get("approval")) and await asyncio.to_thread(_no_card_yet, str(inbound.session_id)):
        # NOTHING STARTS THAT NOBODY HAS SEEN (dev, 18 Dec, session 518ad6c4: "Proceed" typed while Opus was still on
        # its first answer was read as a plain go, by code): no button and no word rule before a card of Opus's is up
        return "engineer session: no card is up yet"
    if _proceed_armed(inbound, gate, messages) or _ours(inbound.content, messages):
        return ""
    if not await asyncio.to_thread(_opus_reachable, str(inbound.session_id)):
        return ""
    return "engineer session: Opus reads every typed message"


def _no_card_yet(session_id: str) -> bool:
    try:
        from meshpipeline.application import engineer_chat as EC
        return EC.no_card_yet(session_id)
    except Exception:  # noqa: BLE001 - unknown: the plan's own path stands
        return False


def _to_engineer(revision: str) -> MessageOutcome:
    """The plan stands, nothing starts, nothing is said here: the engineer answers the message."""
    return MessageOutcome(status=MessageStatus.plan_question, awaiting_confirmation=True,
                          transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                                    approval_status=ap.AWAITING))


async def _settle(inbound: InboundMessage, db, *, gate: dict, locked, messages: list,
                  revision: str, session_repo, logger, card: str = "", opus: str = "") -> MessageOutcome:
    if opus:
        # RULE 3: the unit, the other analysis, "ok" to the conditions, a go in words - none is read here while Opus
        # answers this chat: the plan stands untouched and Opus reads the message (its set_unit, its start_plan)
        logger.info("intake message: Opus reads it (%s) - no word rule - session=%s", opus, inbound.session_id)
        return _to_engineer(revision)
    changed = await _settle_unit_change(inbound, db, locked=locked, messages=messages,
                                        revision=revision, session_repo=session_repo, logger=logger,
                                        gate=gate)
    if changed is not None:
        return changed
    rerouted = await _settle_route_change(inbound, db, locked=locked, messages=messages, revision=revision,
                                          session_repo=session_repo, logger=logger, gate=gate)
    if rerouted is not None:
        return rerouted
    # INT-tmp46: the one click back to the openings ("mark the openings again") opens the stage again
    remarked = await _settle_remark(inbound, db, locked=locked, messages=messages, revision=revision,
                                    session_repo=session_repo, logger=logger, gate=gate)
    if remarked is not None:
        return remarked
    approval = gate.get("approval")
    if ap.is_live(approval) and card:
        # A CARD'S PROCEED IS NOT THE PLAN'S: the plan stands untouched, nothing starts, Opus reads the message (and,
        # for a study's Proceed, records it and starts the round itself)
        logger.info("intake message: a card's message (%s) - the plan's approval is not taken - session=%s", card,
                    inbound.session_id)
        return _to_engineer(revision)
    if ap.is_live(approval):
        # the summary's own engine, named in the answer, is part of the yes, not a change
        engine = str(((approval or {}).get("payload") or {}).get("mesh_engine") or "")
        intent = ap.classify(inbound.content, engine=engine)
        # THE PLAN STEP IS A CONVERSATION (NOTE-18): a plain "go" in any words starts the run; a requirement is kept
        # and answered with what the checklist took; a go asked back is asked once; the rest is the intake's
        from meshpipeline.agents.intake import consent as _consent
        from meshpipeline.agents.intake import plan_go as PG
        from meshpipeline.agents.intake import plan_talk as PT
        # NOTE-22: A CLICK SENT ALONE ANSWERS THE ONE-PLACE ASK THAT WAITS ("which hole?"): faces with no words or only
        # pointing words take the waiting words; words of the user's own win and drop it; anything else keeps it one
        # more turn at most (every write of the gate below stores what is left)
        answers, still = PT.after_turn(gate.pop(PT.WAITING, None), text=inbound.content, faces=bool(inbound.faces))
        if still:
            gate[PT.WAITING] = still
        from meshpipeline.agents.intake import flow as _flow
        if not (inbound.attachments or inbound.faces) and _flow.conditions_kept_at_plan(inbound.content, messages):
            # CFDREQ-37 (rulebook 122): "OK" TO THE CONDITIONS THE PLAN ASSUMED keeps them and starts nothing - the
            # plan stands, one turn further on (Proceed or a go starts it). The plan line already stands above the
            # question, so the answer is one short line of its own, never that line again
            gate["approval"] = {**(ap.defer(approval) or {}), "expires_at": time.time() + ap.APPROVAL_TTL_S}
            await session_repo.set_intake_gate(db, inbound.session_id, gate)
            await session_repo.append_message(db, inbound.session_id, "assistant", PT.KEPT_LINE)
            logger.info("intake message: OK to the assumed flow conditions - kept (CFDREQ-37) - session=%s",
                        inbound.session_id)
            return MessageOutcome(
                status=MessageStatus.approval_deferred, reply=PT.KEPT_LINE, awaiting_confirmation=True,
                transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                          approval_status=ap.AWAITING))
        if not (inbound.attachments or inbound.faces) and _flow.conditions_changed_at_plan(inbound.content, messages):
            # CFDREQ-37: FLOW CONDITIONS TYPED AT THE PLAN CARD ("make it 50 m/s", the "Resolve the wall" button)
            # redo the plan with them - the card, the plan's conditions sentence and the run then carry what was
            # typed, and the new plan's message says it back - never a note kept beside the old sentence
            talk, intent = PT.INTAKE, ap.CORRECTION_INTENT
            logger.info("intake message: flow conditions at the plan step - the plan is redone with them (CFDREQ-37) "
                        "- session=%s", inbound.session_id)
        elif _ours(inbound.content, messages):
            talk = PT.INTAKE
        else:
            # "GO" READ ROBUSTLY: code decides the safe cases; the intake's model is asked one small question for
            # the rest (3 s at most), the phrase reading standing in when it does not answer
            last_line = next((str(m.get("content") or "") for m in reversed(messages[:-1])
                              if isinstance(m, dict) and m.get("role") == "assistant"), "")
            from meshpipeline.agents.intake import flow as _flow
            got = await PG.read(
                inbound.content, carries=bool(inbound.attachments or inbound.faces),
                asked=PT.asked_last(messages[:-1]),
                consent=_consent.reading(inbound.content, named=(engine,) if engine else ()), engine=engine,
                last_line=last_line, user_id=inbound.owner_id, session_id=str(inbound.session_id),
                analysis=_flow.analysis_said(messages[:-1]), recent=list(messages[:-1])[-6:])
            talk = got.reading
            logger.info("intake message: plan step read as %s (%s, by %s: %s) - session=%s", talk, PT.RULE, got.by,
                        got.why, inbound.session_id)
            if got.by == PG.BY_MODEL:
                # NOTE-53: the model's reading of the message is the one every later reader of it takes (the spec)
                from meshpipeline.contracts import said_kind as SK
                SK.remember(inbound.content, {"requirement": SK.ASK, "question": SK.QUESTION,
                                              PG.CHAT: SK.CHAT}.get(PG.label_of(got.raw), ""))
            if got.by == PG.BY_MODEL and talk != PT.GO and intent == ap.APPROVE_INTENT:
                # the model read it as no start: the yes-words reader may not start it either
                intent = ap.QUESTION_INTENT
            if talk == PT.INTAKE and intent == ap.CORRECTION_INTENT and (
                    PG.label_of(got.raw) in ("question", PG.CHAT)
                    or (PG.asks_advice(inbound.content) and PG.label_of(got.raw) not in ("requirement", "go"))):
                # CHAT-llm2: a question ("why did you pick that engine", "what if I used hexes?") never withdraws the
                # plan as a correction would - with the model's reading, or with none: the plan stands and the
                # intake answers it. A change asked for ("use cfMesh instead") still remakes the plan.
                intent = ap.QUESTION_INTENT
        if talk in (PT.NOTE, PT.BOTH) and uc.stated_unit(inbound.content) is not None:
            # A UNIT NAMED BESIDE A REQUEST ("the file is in metres, and make the mesh finer"): the turn answers
            # both, as it did before the plan step became a conversation - a requirement's reply says only what
            # the checklist took, and would pass over the unit
            talk = PT.INTAKE
        if talk == PT.GO:
            intent = ap.APPROVE_INTENT
        if talk == PT.BOTH:
            # "use cfMesh at 2 mm": the size is kept as the user's requirement now, and the turn goes on to the
            # intake, which switches the plan as it always did (the note is not kept twice: capture keys it alike)
            await _keep_requirement(inbound, db, locked=locked, messages=messages, session_repo=session_repo)
            logger.info("intake message: a requirement with a plan change - kept, and the plan changes (%s) - "
                        "session=%s", PT.RULE, inbound.session_id)
        if uc.needs_confirmation(locked):
            # THE UNIT BEFORE THE RUN. A run cannot start on a file whose scale nobody has named
            # (application/dispatch_contract refuses the pair), so an approval given while the
            # question is open is held one turn on it: an answer in the same breath ("ok" to the
            # proposal) settles it and the approval stands; anything else is asked the question,
            # with the proposal, and the approval's expected turn moves along with it. A unit
            # named without a yes is recorded, and the approval waits one more turn for the yes.
            unit = await _settle_unit(inbound, db, gate=gate, locked=locked, revision=revision,
                                      session_repo=session_repo, logger=logger,
                                      insist=intent == ap.APPROVE_INTENT)
            if unit is not None and unit.status is MessageStatus.unit_question:
                return unit
            if unit is not None and intent != ap.APPROVE_INTENT:
                answered_gate = uc.answered(gate)
                answered_gate["approval"] = ap.defer(approval)
                await session_repo.set_intake_gate(db, inbound.session_id, answered_gate)
                named = uc.classify(inbound.content, uc.proposed(gate))
                ask = _plan_line(messages, approval)
                reply = f"{uc.noted(named)} {ask}" if named else ask
                await session_repo.append_message(db, inbound.session_id, "assistant", reply)
                return MessageOutcome(
                    status=MessageStatus.approval_deferred, reply=reply, awaiting_confirmation=True,
                    transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                              approval_status=ap.AWAITING))
        if talk in (PT.NOTE, PT.ASK, PT.HOLD, PT.QUESTION, PG.CHAT):
            # the plan stands, one turn further on, and stays fresh while the user talks it through
            gate["approval"] = {**(ap.defer(approval) or {}), "expires_at": time.time() + ap.APPROVAL_TTL_S}
            if talk == PG.CHAT:
                # CHAT-llm2: small talk or an off-topic message - nothing kept, nothing started; the route answers it
                # like a person would and steers back (agents/intake/plan_reply.answer_question, chat=True)
                await session_repo.set_intake_gate(db, inbound.session_id, gate)
                logger.info("intake message: small talk or off topic at the plan step (%s) - session=%s",
                            PG.CHAT_RULE, inbound.session_id)
                return MessageOutcome(
                    status=MessageStatus.plan_question, awaiting_confirmation=True, chat=True,
                    transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                              approval_status=ap.AWAITING))
            if talk == PT.QUESTION:
                # NOTE-20: a question about the mesh - nothing kept, nothing started; the route answers it from the
                # numbers the product holds before the run (agents/intake/plan_reply.answer_question)
                await session_repo.set_intake_gate(db, inbound.session_id, gate)
                logger.info("intake message: a question about the mesh at the plan step (%s) - session=%s",
                            PT.QUESTION_RULE, inbound.session_id)
                return MessageOutcome(
                    status=MessageStatus.plan_question, awaiting_confirmation=True,
                    transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                              approval_status=ap.AWAITING))
            if talk in (PT.ASK, PT.HOLD) and _engineer_session(locked):
                # ONE VOICE: whether to start, or "wait" - nothing starts and nothing is kept; the engineer answers
                await session_repo.set_intake_gate(db, inbound.session_id, gate)
                logger.info("intake message: %s at the plan step - the engineer answers - session=%s", talk,
                            inbound.session_id)
                return _to_engineer(revision)
            if talk in (PT.ASK, PT.HOLD):
                # asked once whether to start; or "wait": nothing starts, nothing is kept, and we say so
                line = PT.ASK_LINE if talk == PT.ASK else PT.HOLD_LINE
                await session_repo.set_intake_gate(db, inbound.session_id, gate)
                await session_repo.append_message(db, inbound.session_id, "assistant", line)
                return MessageOutcome(
                    status=MessageStatus.approval_deferred, reply=line, awaiting_confirmation=True,
                    transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                              approval_status=ap.AWAITING))
            note = await _keep_requirement(inbound, db, locked=locked, messages=messages, session_repo=session_repo,
                                           answers=answers)
            await session_repo.set_intake_gate(db, inbound.session_id, gate)
            logger.info("intake message: a requirement at the plan step, kept as a note (%s%s) - session=%s",
                        PT.RULE, f", a click answering the waiting ask: {PT.CLICK_RULE}" if answers else "",
                        inbound.session_id)
            return MessageOutcome(
                status=MessageStatus.requirement, awaiting_confirmation=True, note=note,
                transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                          approval_status=ap.AWAITING))
        if intent == ap.APPROVE_INTENT:
            # NOTE-53: WORDS ASKED AFTER THE LAST RUN REACH THIS ONE - "make it finer around the bolt holes" typed
            # after a delivery, answered with a question and then "go", was in no note, and the run made the same
            # mesh again in silence (dev, 11 Dec, fault 8)
            await keep_asks_since_run(inbound, db, locked=locked, messages=messages, session_repo=session_repo,
                                      logger=logger)
        if intent == ap.APPROVE_INTENT and not (approval or {}).get("notes_read_first") \
                and not _engineer_session(locked) and await notes_unread(inbound, locked):
            # A YES BEFORE THE NOTES WERE FINALIZED (NOTE-5): the words are read now - the card shows
            # "Reading your notes…" and then the parts they name - and the same yes starts the run once
            # they land (the console sends it again; a minute at most). Held once: the next yes runs.
            gate["approval"] = {**(ap.defer(approval) or {}), "notes_read_first": True}
            await session_repo.set_intake_gate(db, inbound.session_id, gate)
            await session_repo.append_message(db, inbound.session_id, "assistant", READING_FIRST_REPLY)
            logger.info("intake message: a yes before the notes were read - read first - session=%s",
                        inbound.session_id)
            return MessageOutcome(
                status=MessageStatus.reading_first, reply=READING_FIRST_REPLY, awaiting_confirmation=True,
                transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                          approval_status=ap.AWAITING))
        if intent == ap.APPROVE_INTENT:
            logger.info("intake message: application-owned approval - session=%s snapshot=%s",
                        inbound.session_id, (approval or {}).get("id"))
            return MessageOutcome(status=MessageStatus.approve,
                                  transition=GateTransition(revision=revision,
                                                            approval_status=ap.AWAITING))
        if intent == ap.QUESTION_INTENT:
            # A question about the summary changes nothing: the summary stands, one turn further
            # on, and the intake answers. The user's next clear yes lands on it; a change after
            # the answer goes through the intake as always and replaces it.
            gate["approval"] = ap.defer(approval)
            await session_repo.set_intake_gate(db, inbound.session_id, gate)
            logger.info("intake message: a question about the summary - it stands - session=%s",
                        inbound.session_id)
            return MessageOutcome(
                status=MessageStatus.proceed,
                transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                          approval_status=ap.AWAITING))
        if intent == ap.HEDGE_INTENT:
            # Ambiguous: never dispatch, never silently invalidate - ask once, deterministically,
            # and move the snapshot's expected confirmation turn along with the question so the
            # user's next clear answer still lands on it.
            gate["approval"] = ap.defer(approval)
            await session_repo.set_intake_gate(db, inbound.session_id, gate)
            if _engineer_session(locked):
                # ONE VOICE: the engineer asks what they meant (nothing starts)
                return _to_engineer(revision)
            ask = _plan_line(messages, approval)
            await session_repo.append_message(db, inbound.session_id, "assistant", ask)
            return MessageOutcome(
                status=MessageStatus.approval_deferred, reply=ask,
                awaiting_confirmation=True,
                transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                          approval_status=ap.AWAITING))
        # A correction or rejection: the stored snapshot can never dispatch again. Keep it as
        # audit evidence, marked invalidated, and hand the turn back to intake for a fresh
        # proposal -> preview -> summary -> approval cycle.
        reason = f"user replied with a {intent}"
        gate["approval"] = ap.invalidate(approval, reason)
        await session_repo.set_intake_gate(db, inbound.session_id, gate)
        logger.info("intake message: pending approval invalidated by a %s - session=%s",
                    intent, inbound.session_id)
        settled = GateTransition(change=GateChange.approval_invalidated, revision=revision,
                                 approval_status=ap.INVALIDATED, reason=reason)
        unit = await _settle_unit(inbound, db, gate=gate, locked=locked, revision=revision,
                                  session_repo=session_repo, logger=logger)
        if unit is not None:
            return unit
        return MessageOutcome(status=MessageStatus.approval_invalidated, transition=settled)

    # AN FEA PART'S UNIT IS SETTLED ON THE FEA STAGE, never by a chat question: the stage shows the
    # part's size in the file's numbers with the unit box ("the file does not say - check the
    # size") and the size-based suggestion, and its Proceed records the unit. A triangle file (STL,
    # OBJ, PLY, 3MF, GLB) states no unit, and the chat used to ask it before any stage - and so
    # never held for the check: the model asked again in its own words ("the STEP coordinates" of
    # an STL), then the engine and the analysis while the part was still being drawn (Areen's
    # Camaro STL, 2026-10-23). A unit the user names unasked is still recorded.
    held = await _settle_unit_that_holds(inbound, db, gate=gate, locked=locked, revision=revision,
                                         session_repo=session_repo, logger=logger)
    if held is not None:
        return held
    fea_unit_on_stage = (fea_words(messages) and not uc.already_asked(gate)
                         and uc.stated_unit(inbound.content) is None)
    # THE UNIT LEFT TO US BEFORE THE PART IS MEASURED goes to the stage too. "Not sure - use your
    # best guess" to the unit question of a part the check has not measured yet had no answer: the
    # proposal needs the size, the size needs the check, and the check (the naming) waited for
    # the unit - so the question came back every turn and the run never started (an Ahmed body
    # STL, real path 2026-10-28). The stage shows the part's length with a unit proposed from it,
    # and its Proceed records the unit. Measured already, the deferral takes the proposal below.
    unit_to_stage = (not fea_unit_on_stage and uc.needs_confirmation(locked)
                     and _unit_left_unmeasured(inbound, gate))
    # A FLOW PART'S UNIT IS SETTLED ON ITS STAGE TOO (Areen, 2026-11-13): the chat asked "I'll take
    # inches - say ok, or name the unit" while the stage stood beside it with its own unit box, and
    # the two fought. While a geometry check will show the part, the stage's unit box and Proceed
    # settle it; the chat asks only when there is no stage (the check off, failed or finished).
    flow_unit_on_stage = (not fea_unit_on_stage and not unit_to_stage and uc.needs_confirmation(locked)
                          and not uc.already_asked(gate) and uc.stated_unit(inbound.content) is None
                          and _stage_settles_unit(str(inbound.session_id)))
    on_stage = fea_unit_on_stage or unit_to_stage or flow_unit_on_stage
    unit = None if on_stage else await _settle_unit(
        inbound, db, gate=gate, locked=locked, revision=revision, session_repo=session_repo,
        logger=logger)
    if unit is not None:
        if unit.status is MessageStatus.unit_recorded:
            # the unit answer may be the first answer the geometry check waits for
            hold = await _settle_geometry_hold(inbound, db, locked=locked, messages=messages,
                                               revision=revision, session_repo=session_repo,
                                               logger=logger)
            if hold is not None:
                return hold
        return unit
    if uc.needs_confirmation(locked) and not on_stage:
        # THE NAMING WAITS FOR THE UNIT. The user's words go to the model only once the file's
        # scale is known: the naming re-reads every measurement in that unit, and the stage
        # confirms nothing without it. Until then the intake answers as it always did.
        return MessageOutcome(status=MessageStatus.proceed,
                              transition=GateTransition(revision=revision))
    asked = await _settle_fea_analysis(inbound, db, messages=messages, revision=revision,
                                       session_repo=session_repo, logger=logger)
    if asked is not None:
        return asked
    asked = await _settle_cfd_conditions(inbound, db, messages=messages, revision=revision,
                                         session_repo=session_repo, logger=logger)
    if asked is not None:
        return asked
    stated = await _settle_stated_flow(inbound, db, messages=messages, revision=revision,
                                       session_repo=session_repo, logger=logger)
    if stated is not None:
        return stated
    hold = await _settle_geometry_hold(inbound, db, locked=locked, messages=messages,
                                       revision=revision, session_repo=session_repo, logger=logger,
                                       note=uc.ON_STAGE if unit_to_stage else "")
    if hold is not None:
        if unit_to_stage:
            logger.info("intake message: the user left the unit to us before the part was measured - "
                        "the stage proposes it - session=%s", inbound.session_id)
        return hold
    return MessageOutcome(status=MessageStatus.proceed,
                          transition=GateTransition(revision=revision))


def _stage_settles_unit(session_id: str) -> bool:
    """Whether a geometry stage will settle the unit (application/geometry_hold.stage_settles_unit)."""
    from meshpipeline.application import geometry_hold as gh

    return gh.stage_settles_unit(session_id)


def _unit_left_unmeasured(inbound: InboundMessage, gate: dict) -> bool:
    """Whether this reply leaves the open unit question to us while the part has not been
    measured yet - the case only the stage can settle (see `_settle`)."""
    if not uc.already_asked(gate) or not uc.leaves_unit_to_us(inbound.content):
        return False
    from meshpipeline.application import geometry_hold as gh

    return gh.measured_size_mm(str(inbound.session_id)) is None


#: A BARE YES WITH NOTHING PENDING (yes_with_nothing_pending): our words for the true state
DID_NOT_START_REPLY = "That run did not start: {why}. Press Proceed to try again."
#: the plain reason a run refused at dispatch is told by (its own error is the application's, not the user's)
DID_NOT_START_WHY = "the plan could not be handed to the mesher"
NO_PLAN_REPLY = "There is no plan to start yet. Tell me what you are meshing, and I'll show the plan."
#: how many words a reply may have and still be a bare yes ("Proceed", "yes", "go", "ok please")
_BARE_YES_WORDS = 3


def yes_with_nothing_pending(content: str, gate: dict, run, messages: list) -> tuple[str, dict | None] | None:
    """A bare yes ("Proceed", "yes", "go", "ok") arriving when no plan awaits it: (our reply, the gate with the plan
    offered again - None when there is no plan), or None when this is no such message. A run that did not start (it
    was refused at dispatch) is said so and its plan offered again; any other last plan is offered again as it
    stands; no plan at all is said plainly. A running run never gets here (already_dispatched answers it)."""
    text = str(content or "").strip()
    approval = (gate or {}).get("approval")
    if ap.is_live(approval) or not text or len(text.split()) > _BARE_YES_WORDS or ap.classify(text) != ap.APPROVE_INTENT:
        return None
    if not approval:
        # no plan was ever made: a yes here answers the questions before it (the conditions' OK, the unit's ok) - the
        # questionnaire's, never ours to stop. Only a yes with the last word ours, the plan line, is said to be early
        last = next((str(m.get("content") or "") for m in reversed(messages or ())
                     if isinstance(m, dict) and m.get("role") == "assistant"), "")
        return (NO_PLAN_REPLY, None) if ap.ends_with_proceed_ask(last.strip()) else None
    expired = approval.get("status") == ap.AWAITING and time.time() > float(approval.get("expires_at", 0) or 0)
    if not approval.get("payload") or approval.get(ap.PART_REOPENED) \
            or not (approval.get("status") == ap.DISPATCHED or expired):
        # (a plan withdrawn by a correction is the turn's to remake, with the questions it asks; so is one the part
        # check was opened again after)
        return None
    users = sum(1 for m in messages or () if isinstance(m, dict) and m.get("role") == "user")
    again = {**gate, "approval": ap.rearm(approval, user_msg_count=users)}
    if run is not None and run.status == "failed" and not run.started:
        return DID_NOT_START_REPLY.format(why=DID_NOT_START_WHY), again
    return _plan_line(messages, approval), again


def _plan_line(messages, approval=None) -> str:
    """The plan step's line for this plan (flow.plan_line: a repair-only one asks for no mesh requirements)."""
    from meshpipeline.agents.intake import flow as _flow
    return _flow.plan_line(messages or (), (approval or {}).get("payload") if isinstance(approval, dict) else None)


#: said while a yes waits for a requirement typed at the plan step to be read (the run starts the moment it is)
READING_FIRST_REPLY = "Reading your last requirement first; the run starts as soon as it's read."
#: CHAT-new5: a yes waits only for requirements typed at the plan step - never for the first answer alone (3 Dec:
#: "Reading your notes first" on runs with no notes, and a second Proceed in the conversation)
READ_FIRST_RULE = "CHAT-new5"


def typed_at_plan(locked) -> bool:
    """CHAT-new5: whether the user typed a requirement once the plan stood - a note from the notes box, or a chat
    note of a turn after the plan was proposed (its approval's `proposal_msg_count`). The first answer and the
    answers before the plan are not: the run reads them itself, and a yes on them starts the run at once."""
    from meshpipeline.contracts.user_notes import SOURCE_CHAT, SOURCE_CONSOLE, own_notes, system_written
    approval = (getattr(locked, "intake_gate", None) or {}).get("approval") or {}
    try:
        users_then = int(approval.get("proposal_msg_count") or 0)
    except (TypeError, ValueError):
        users_then = 0
    # a note's turn counts the user's OWN messages (contracts/user_notes); the proposal counted every user message
    planned_at, seen = 0, 0
    for m in getattr(locked, "messages", None) or []:
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        seen += 1
        if seen > users_then:
            break
        if not m.get("_synthetic") and not system_written(m.get("content")):
            planned_at += 1
    for n in own_notes(getattr(locked, "user_notes", None) or []):
        if n.get("source") == SOURCE_CONSOLE:
            return True
        turn = n.get("turn")
        if n.get("source") == SOURCE_CHAT and isinstance(turn, int) and turn > planned_at:
            return True
    return False


async def notes_unread(inbound: InboundMessage, locked) -> bool:
    """Whether a requirement the user typed at the plan step (typed_at_plan) is not read yet for the words as they
    stand - in which case the reading is started now. The first answer alone never holds a yes (CHAT-new5). Never
    raises: False when unsure."""
    if not typed_at_plan(locked):
        return False
    try:
        import asyncio

        from meshpipeline.application import part_matches as PM
        got = await asyncio.to_thread(lambda: PM.before_run(locked, owner_id=inbound.owner_id))
    except Exception:  # noqa: BLE001 - the run reads the notes itself
        return False
    return got == "read"


def fea_words(messages: list) -> bool:
    """Whether the user's words so far take the job to the FEA path (application/purpose_map)."""
    from meshpipeline.application import purpose_map as pm

    return pm.reading_for(messages).route == pm.ROUTE_FEA


def analysis_question_due(messages: list) -> bool:
    """Whether an FEA part's one required question is due: the user confirmed an FEA part on the
    stage, the question was never asked, and nothing the user said names the analysis already
    ("modal analysis" does; "FEA" does not). The words a purpose-question button sent are about
    the path, not the analysis, and are not read for it.

    RENDER FIRST (Areen, 10 Dec): never due - the analysis is static unless the user's words say another
    (flow.analysis_said), so the plan follows the confirmation with no question between."""
    from meshpipeline.agents.intake import flow as _flow
    if _flow.analysis_said(messages):
        return False
    from meshpipeline.application import purpose_map as pm
    from meshpipeline.application.geometry_confirmation import fea_declared

    if not fea_declared(messages):
        return False
    from meshpipeline.agents.intake import flow
    if flow.repair_only(messages):
        return False            # "Repair CAD only" meshes nothing: there is no analysis to ask about
    if any(isinstance(m, dict) and m.get("role") == "assistant"
           and (str(m.get("content") or "").strip() == pm.ANALYSIS_QUESTION
                or str(m.get("content") or "").strip().endswith("\n\n" + pm.ANALYSIS_QUESTION))
           for m in messages):
        return False
    buttons = {send for _l, send in pm.DOMAIN_CHOICES + pm.THERMAL_CHOICES}   # presses from before render first
    said = [str(m.get("content") or "") for m in messages
            if isinstance(m, dict) and m.get("role") == "user"
            and str(m.get("content") or "").strip() not in buttons]
    return not pm.analysis_of("\n".join(said))


#: RENDER FIRST: a go - "go", "mesh it", "start", "proceed" - and nothing else in the message
_GO_NOW = re.compile(r"^\s*(?:(?:ok(?:ay)?|yes|right|great|cool|fine)[,.!]?\s+)?(?:please\s+)?(?:go|go ahead|go on|proceed|"
                     r"start|start it|run|run it|mesh|mesh it|mesh this|mesh this part|do it|let'?s go|continue|carry on|"
                     r"make the mesh|make it)(?:\s+(?:now|please))?\s*[.!]*\s*$", re.I)


def go_without_route(content: str) -> bool:
    """RENDER FIRST: the user asked to start - the one moment the route, still unsaid, is truly missing."""
    return bool(_GO_NOW.match(str(content or "")))


def typed_purpose_answer(content: str, messages: list) -> bool:
    """CFDREQ-37: the message is a typed answer to the purpose question - the upload's "What are you meshing this
    for?" or the one two-button question - never a click on its buttons, the stage's own turn, or a question."""
    from meshpipeline.agents.intake import flow
    from meshpipeline.application import purpose_map as pm
    from meshpipeline.application.geometry_hold import CONTINUE_TEXT

    t = str(content or "").strip()
    # (a press on the old two buttons - no longer drawn, render first - still reads as the press it was)
    if not t or t == CONTINUE_TEXT or flow.asks_something(t) or t in {
            send for _l, send in pm.DOMAIN_CHOICES + pm.THERMAL_CHOICES}:
        return False
    asked = next((str(m.get("content") or "").strip() for m in reversed(messages[:-1])
                  if isinstance(m, dict) and m.get("role") == "assistant"), "")
    return asked.endswith("What are you meshing this for?") or flow.is_upload_greeting(asked) or any(
        asked == q or asked.endswith("\n\n" + q) for q in pm.QUESTIONS.values())


async def _settle_fea_analysis(inbound: InboundMessage, db, *, messages: list, revision: str,
                               session_repo, logger) -> MessageOutcome | None:
    """THE FEA PATH'S ONE REQUIRED QUESTION, asked by the application with its buttons once the
    part is confirmed on the stage (design 3.2): "What will you analyze?" - static stress,
    vibration, buckling, and the "coming soon" kinds, which are meshed as for static stress.
    Supports, loads and materials are never asked: every face is named for the user's solver."""
    if not analysis_question_due(messages):
        return None
    from meshpipeline.application import purpose_map as pm

    reply = pm.ANALYSIS_QUESTION
    await session_repo.append_message(db, inbound.session_id, "assistant", reply)
    logger.info("intake message: an FEA part - the analysis type asked - session=%s", inbound.session_id)
    return MessageOutcome(status=MessageStatus.purpose_question, reply=reply,
                          transition=GateTransition(revision=revision))


async def _settle_route_change(inbound: InboundMessage, db, *, locked, messages: list, revision: str,
                               session_repo, logger, gate: dict) -> MessageOutcome | None:
    """FEA <-> CFD AFTER THE STAGE. The stage owns the part's configuration, so a user who names the
    other analysis once the part was confirmed ("actually it is CFD, air flowing through it", "now a
    static stress analysis of it") gets the part checked again on the new route's stage - the old
    confirmation and any plan made on it withdrawn - and is never asked about openings or a far field in
    the chat. None when the message names no other analysis, or no check can show the part again."""
    from meshpipeline.agents.intake import flow
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.application import purpose_map as pm
    from meshpipeline.application.geometry_confirmation import fea_declared, thermal_declared

    if not flow.latest_declaration(messages) or thermal_declared(messages):
        return None
    named = pm.named_analysis(inbound.content)
    was = pm.ROUTE_FEA if fea_declared(messages) else pm.ROUTE_FLOW
    if named.route not in (pm.ROUTE_FEA, pm.ROUTE_FLOW) or named.route == was:
        return None
    if not gh.stage_can_reopen(str(inbound.session_id)):
        return None
    reply = await _restage(inbound, db, locked=locked, messages=messages, session_repo=session_repo, gate=gate,
                           why="the analysis changed after the stage")
    if reply is None:
        return None
    logger.info("intake message: the analysis changed after the stage (%s -> %s) - the stage opens again - "
                "session=%s", was, named.route, inbound.session_id)
    return MessageOutcome(status=MessageStatus.geometry_hold, reply=reply, queued_naming=True, restage=True,
                          transition=GateTransition(revision=revision))


async def _restage(inbound: InboundMessage, db, *, locked, messages: list, session_repo, gate: dict,
                   why: str, analysis: str = "") -> str | None:
    """THE STAGE OPENS AGAIN on the part the check already read: the confirmation and its naming withdrawn and the
    naming queued again (application/geometry_hold.reopen_stage, queue_naming), the stage's declarations and openings
    taken off the session, the plan withdrawn (`why`; its request text too, so no reload draws its card), and the stage
    line stored as the reply. `analysis` (purpose_map.SET_ANALYSES): the analysis Opus read in the user's words, kept
    on their message, so the route is that one whatever the words. Returns that reply; None when the naming could not
    be queued (nothing else changed)."""
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.application import purpose_map as pm
    from meshpipeline.application.geometry_confirmation import _is_declaration

    kept = pm.with_analysis([m for m in messages if not _is_declaration(m)], analysis)
    interpretation = await gh.interpretation_payload(db, locked, inbound.owner_id, inbound.organization_id)
    gh.reopen_stage(str(inbound.session_id))
    if not gh.queue_naming(str(inbound.session_id), inbound.owner_id, gh.purpose_from(kept), interpretation):
        return None
    await session_repo.set_messages(db, inbound.session_id, pm.with_analysis(
        [m for m in (getattr(locked, "messages", None) or []) if not _is_declaration(m)], analysis))
    await session_repo.set_intake_patches(db, inbound.session_id, [])
    if gate.get("approval"):
        approval = gate.get("approval")
        if ap.is_live(approval):
            approval = ap.invalidate(approval, why)
        gate = {**gate, "approval": ap.part_reopened(approval)}
        await session_repo.set_intake_gate(db, inbound.session_id, gate)
    if getattr(locked, "request_txt", None):
        await session_repo.set_request_txt(db, inbound.session_id, "")
    _reading = pm.reading_for(kept)
    reply = gh.hold_reply(False, "", _reading, solid=pm.solid_fea(_reading, kept))
    await session_repo.append_message(db, inbound.session_id, "assistant", reply)
    return reply


#: what opening the part check again came to: it is open again, it was open already, or it could not be opened
PART_REOPENED, PART_OPEN, PART_NOT_REOPENED = "reopened", "open", "failed"
#: said when Opus read another analysis in the user's words and the part check could not be opened again for it
REOPEN_FAILED = ("I couldn't open the part check again here, so what the mesh is for can't be changed in this chat. "
                 "Upload the part again and say what it is for - the upload box is below the chat.")


def _declared_analysis(messages: list) -> str:
    """The analysis the part was confirmed for (a purpose_map.SET_ANALYSES key), from the stage's own declaration."""
    from meshpipeline.agents.intake import flow
    from meshpipeline.application.geometry_confirmation import fea_declared
    if fea_declared(messages):
        return "fea"
    said = flow.latest_declaration(messages)
    return ("external_cfd" if "the fluid flows around it" in said else
            "internal_cfd" if "the fluid flows through it" in said else "cfd")


async def reopen_part_check(session_id, owner_id: str, *, said: str, analysis: str = "", why: str = "",
                            organization_id: str = "", session_repo, db_factory) -> tuple[str, str]:
    """OPUS OPENED THE PART CHECK AGAIN (its reopen_part_check: code found `said` in the user's message): on another
    analysis (`analysis`, FEA to CFD or back) or on the same one to mark the openings again ("" - the confirmed
    analysis stands). The same restage as the word rules' (_restage), under the session's lock. (PART_REOPENED, the
    stage line kept in the conversation); (PART_OPEN, "") when the check is open already; (PART_NOT_REOPENED, our line
    with the way on), with nothing changed, when no check can show the part again."""
    from meshpipeline.agents.intake import flow
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.application.geometry_confirmation import thermal_declared

    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None or str(locked.owner_id) != str(owner_id):
            return PART_NOT_REOPENED, REOPEN_FAILED
        if getattr(locked, "job_id", None):
            return PART_NOT_REOPENED, ("A run of this part is going, so the part check can't open again now. Stop the "
                                       "run or wait for it to end, then tell me again.")
        messages = list(getattr(locked, "messages", None) or [])
        if not flow.latest_declaration(messages):
            return PART_OPEN, ""
        was = _declared_analysis(messages)
        to = analysis or was
        if to == "cfd" and was != "fea":
            to = was                        # (still CFD, through or around not said again: as it was confirmed)
        line = REOPEN_FAILED if to != was else REMARK_NO_STAGE
        if thermal_declared(messages) or not gh.stage_can_reopen(str(session_id)):
            return PART_NOT_REOPENED, line
        inbound = InboundMessage(session_id=session_id, owner_id=str(owner_id), content=str(said or ""),
                                 organization_id=organization_id)
        reply = await _restage(inbound, db, locked=locked, messages=messages, session_repo=session_repo,
                               gate=dict(getattr(locked, "intake_gate", None) or {}),
                               why=why or "the part check was opened again", analysis=to)
        if reply is None:
            return PART_NOT_REOPENED, line
        try:
            await db.commit()
        except Exception:
            gh.withdraw_naming(str(session_id))          # (queued for a change that does not exist)
            raise
    import logging
    logging.getLogger(__name__).info("intake message: Opus opened the part check again on the user's words %r "
                                     "(%s -> %s) - session=%s", str(said or "")[:120], was, to, session_id)
    return PART_REOPENED, reply


#: INT-tmp46: said when a "mark the openings again" click finds no part check to show the part again from
REMARK_NO_STAGE = ("I can't show this part again here, so its openings can't be marked again in this chat. Upload "
                   "the part again and mark its openings on the picture - the upload box is below the chat.")
REMARK_RULE = "INT-tmp46"


async def _settle_remark(inbound: InboundMessage, db, *, locked, messages: list, revision: str,
                         session_repo, logger, gate: dict) -> MessageOutcome | None:
    """INT-tmp46: THE CLICK BACK TO THE OPENINGS. A run that ended on, or delivered with, a problem the openings settle
    offers one click (contracts/one_click, INT-tmp45) that sends "mark the openings again". Its answer is the stage
    opening again on this part, exactly as a change of analysis reopens it (_restage): the confirmed openings are
    withdrawn and the part is shown to mark them again, on the same route. With no part check to show it from, the
    reply says so and what to do instead. None for any other message."""
    from meshpipeline.agents.intake import flow
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.contracts.one_click import answered_send

    send = answered_send(inbound.content)
    if not send:
        return None
    reply = None
    if flow.latest_declaration(messages) and gh.stage_can_reopen(str(inbound.session_id)):
        reply = await _restage(inbound, db, locked=locked, messages=messages, session_repo=session_repo, gate=gate,
                               why="the openings are being marked again")
    if reply is None:
        await session_repo.append_message(db, inbound.session_id, "assistant", REMARK_NO_STAGE)
        logger.info("intake message (%s): %r - no part check to show the part again from - session=%s",
                    REMARK_RULE, send, inbound.session_id)
        return MessageOutcome(status=MessageStatus.geometry_hold, reply=REMARK_NO_STAGE,
                              transition=GateTransition(revision=revision))
    logger.info("intake message (%s): %r - the stage opens again - session=%s", REMARK_RULE, send, inbound.session_id)
    return MessageOutcome(status=MessageStatus.geometry_hold, reply=reply, queued_naming=True, restage=True,
                          transition=GateTransition(revision=revision))


async def _settle_cfd_conditions(inbound: InboundMessage, db, *, messages: list, revision: str,
                                 session_repo, logger) -> MessageOutcome | None:
    """THE CFD ROUTE'S ONE QUESTION (agents/intake/flow FLOW_QUESTION), asked by the application in
    fixed words once a flow part is confirmed on the stage: what flows and how fast, with the wall
    treatment, as one proposal with its buttons. Skipped when the user already named a fluid and its
    speed; asked once."""
    from meshpipeline.agents.intake import flow

    if not flow.conditions_due(messages):
        return None
    reply = flow.conditions_question(messages)
    await session_repo.append_message(db, inbound.session_id, "assistant", reply)
    logger.info("intake message: a flow part - the conditions asked - session=%s", inbound.session_id)
    return MessageOutcome(status=MessageStatus.purpose_question, reply=reply,
                          transition=GateTransition(revision=revision))


async def _settle_stated_flow(inbound: InboundMessage, db, *, messages: list, revision: str,
                              session_repo, logger) -> MessageOutcome | None:
    """THROUGH OR AROUND, SAID WHILE THE STAGE WAITS ON PROCEED (FLOW-1, FLOW-4): the answer to the
    flow-kind question (its two buttons), or a flow the user states in their own words, decides the flow
    kind again over the facts the naming wrote (application/flow_kind.answer), and the stage's form takes
    it - "The fluid flows" and "The file is" - before Proceed. The stage line follows: the panel is where
    the part is confirmed. Nothing here before the naming has landed (the naming reads these words
    itself), or once the part is confirmed."""
    from meshpipeline.agents.intake import flow
    from meshpipeline.application import flow_kind as fk
    from meshpipeline.application import geometry_hold as gh
    from meshpipeline.application import purpose_map as pm

    said = [{"role": "user", "content": inbound.content}]
    # RENDER FIRST (10 Dec): the question is a plain sentence, so its answer may be as short as "through it" or
    # "around" - read beside the question, and handed on as the full words it stands for
    asked = next((str(m.get("content") or "") for m in reversed(messages[:-1])
                  if isinstance(m, dict) and m.get("role") == "assistant"), "")
    short = fk.answer_reading(inbound.content) if any(q in asked for q in flow.FLOW_KIND_ASKED) else None
    if fk.words_reading(inbound.content).tier != "said":
        if short is None or short.tier != "said":
            return None
        said = [{"role": "user", "content": flow.FLOW_KIND_CHOICES[0 if short.kind == fk.INTERNAL else 1][1]}]
    reading = pm.reading_for(messages)
    if flow.latest_declaration(messages) or reading.route not in (pm.ROUTE_FLOW, pm.ROUTE_ELECTRONICS):
        return None
    facts = flow.geometry_flow_facts(str(inbound.session_id))
    record = flow.stated_flow_kind(facts, said) if facts else None
    if record is None:
        return None
    reply = gh.hold_reply(False, "", reading)
    if inbound.content.strip() not in {send for _l, send in flow.FLOW_KIND_CHOICES}:
        # CFDREQ-37: A TYPED ANSWER IS SAID BACK - the flow the stage's form takes, in one short sentence the model
        # writes under a guard (the plain one when it cannot); a click on one of the two buttons adds nothing
        from meshpipeline.agents.intake import step_ack as SA
        ack = await SA.sentence(SA.facts(SA.FLOW_KIND, words=inbound.content, flow=str(record.get("flow") or "")),
                                session_id=str(inbound.session_id), user_id=inbound.owner_id)
        reply = SA.before_stage_line(reply, ack)
    await session_repo.append_message(db, inbound.session_id, "assistant", reply)
    logger.info("intake message: the user said the flow goes %s it (%s) - the stage's form takes it - session=%s",
                "through" if record.get("flow") == "internal" else "around", record.get("rule"), inbound.session_id)
    return MessageOutcome(status=MessageStatus.geometry_hold, reply=reply, stage_flow=flow.stage_flow(record),
                          transition=GateTransition(revision=revision))


async def ask_flow_kind(session_id: uuid.UUID, owner_id: str, *, facts: dict, session_repo, db_factory,
                        logger) -> str:
    """THE FLOW-KIND QUESTION, ASKED ONCE THE NAMING HAS LANDED (FLOW-4; the stage's read of the check calls
    it, api/v1/geometry.get_check): when the record the naming wrote - with the user's first words and the
    pictures, and any flow the user stated since - is still "undecided" and no words of the user's decided
    it, the application's one fixed question, with its two buttons, joins the conversation once, under the
    session's row lock. Returns the question when this call asked it, else "". The answer is read by
    `_settle_stated_flow`."""
    from meshpipeline.agents.intake import flow

    if not isinstance((facts or {}).get("flow_kind"), dict):
        return ""
    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None or locked.owner_id != owner_id or getattr(locked, "job_id", None):
            return ""
        messages = list(getattr(locked, "messages", None) or [])
        if not flow.flow_kind_question_due(messages, flow.geometry_flow_kind(facts, messages)):
            return ""
        await session_repo.append_message(db, session_id, "assistant", flow.FLOW_KIND_QUESTION)
        await db.commit()
    logger.info("intake: the flow kind is undecided after the naming - the one question asked - session=%s",
                session_id)
    return flow.FLOW_KIND_QUESTION


async def _settle_geometry_hold(inbound: InboundMessage, db, *, locked, messages: list,
                                revision: str, session_repo, logger, note: str = "") -> MessageOutcome | None:
    """THE GEOMETRY CHECK'S TURN, taken here because it must be decided under the same row lock
    as every other turn: two answers sent at once must not both find 'nobody asked the model
    yet' and queue two namings with two holding lines. The first answer that reaches the intake
    hands the user's words to the naming step; the conversation holds while the part is drawn,
    and the intake resumes when the user proceeds on the stage."""
    from meshpipeline.application import geometry_hold as gh

    session_id = str(inbound.session_id)
    decision = gh.hold_applies(session_id)
    if not decision:
        return None
    if decision == "failed":
        # THE PART CHECK DID NOT FINISH. A worker that went away runs it again by itself, once; "Check again"
        # runs it again; anything else after the line below goes on without it (gh.carried_on) - and the engine
        # is then ranked on what is known, never the model's guess (agents/intake/agent._measured_recommendation)
        if gh.carried_on(messages):
            return None
        step = gh.rerun_due_now(session_id)
        auto = step is not None
        if step is None and gh.asks_check_again(inbound.content):
            step = gh.retry_step_now(session_id)
        if step is not None and await gh.run_check_again(db, locked, session_id, inbound.owner_id,
                                                         inbound.organization_id, step, auto=auto):
            reply = gh.hold_reply(gh.stored_thermal(session_id)[0])
            logger.info("intake message: the part check runs again (%s) - session=%s", step, inbound.session_id)
        else:
            reply = gh.CHECK_FAILED_LINE
            logger.info("intake message: the part check did not finish - said, with Check again - session=%s",
                        inbound.session_id)
        if note:
            reply = f"{note} {reply}"
        await session_repo.append_message(db, inbound.session_id, "assistant", reply)
        return MessageOutcome(status=MessageStatus.geometry_hold, reply=reply,
                              transition=GateTransition(revision=revision))
    # A WHOLE THERMAL MODEL (ECXML) is held in its own words: no openings to check, and its own
    # headline once the check has read the file. Known from the stored check, or - while the
    # check is still reading - from the upload's format.
    thermal, headline = gh.stored_thermal(session_id)
    if not thermal:
        from meshpipeline.contracts.intake_formats import THERMAL_CHECK

        thermal = await gh.upload_check_mode(db, locked, inbound.owner_id,
                                             inbound.organization_id) == THERMAL_CHECK
    if decision == "wait":
        # THE NAMING IS ALREADY RUNNING: a message sent meanwhile is answered with the wait line
        # and nothing else, so the intake cannot ask past the stage. Bounded by WAIT_GRACE_S.
        from meshpipeline.application import purpose_map as pm

        # in the words the part is being checked under: the ones before this message
        _reading = None if thermal else pm.reading_for(messages[:-1])
        reply = gh.wait_reply(thermal, _reading, solid=pm.solid_fea(_reading, messages))
        if note:
            reply = f"{note} {reply}"           # a note this turn owes (UNIT-6) is never swallowed by the hold
        if not note and _words_owed_an_answer(inbound.content):
            # CHAT-llm5: words while the part is drawn get a real answer - written by the route after this lock is
            # let go (the model is never called under it), with this line as its fallback
            logger.info("intake message: held for the geometry check, answer owed (CHAT-llm5) - session=%s",
                        inbound.session_id)
            return MessageOutcome(status=MessageStatus.geometry_hold, reply=reply, write_reply=STAGE_CHECKING,
                                  transition=GateTransition(revision=revision))
        await session_repo.append_message(db, inbound.session_id, "assistant", reply)
        logger.info("intake message: still held for the geometry check - session=%s", inbound.session_id)
        return MessageOutcome(status=MessageStatus.geometry_hold, reply=reply,
                              transition=GateTransition(revision=revision))
    # WHAT THE MESH IS FOR decides which check the part gets (application/purpose_map): CFD, FEA
    # or electronics cooling. Words that do not say get ONE short question with two buttons, and
    # the part is checked once it is answered. A thermal model's file says it all by itself.
    reading = None
    if not thermal:
        from meshpipeline.application import purpose_map as pm

        reading = pm.reading_for(messages)
        question = pm.question_for(reading, messages)
        if question and not go_without_route(inbound.content):
            # RENDER FIRST (Areen, 10 Dec): words that do not say CFD or FEA are never met with a question. The part
            # stays on screen, the words are kept for the model (application/model_spec), and the ONE question waits
            # for a go that cannot start without it. CHAT-llm12: they are answered by the reply writer as a person
            # would answer them - not by the intake's questionnaire, which met "lol" with a route guess and ended
            # every reply on the use question. A note this turn owes, a unit named or files sent go to the intake.
            if not note and not inbound.attachments and uc.stated_unit(inbound.content) is None:
                logger.info("intake message: before a route, answered by the reply writer (CHAT-llm12) - session=%s",
                            inbound.session_id)
                return MessageOutcome(status=MessageStatus.before_route_talk, write_reply=STAGE_BEFORE_ROUTE,
                                      transition=GateTransition(revision=revision))
            return None
        # (THROUGH OR AROUND is never asked here, before the naming: the naming decides it again with these
        # words and the pictures, and the question follows only what is still undecided then - ask_flow_kind)
        if question:
            if note:
                question = f"{note} {question}"
            await session_repo.append_message(db, inbound.session_id, "assistant", question)
            logger.info("intake message: the purpose is unclear (%s) - asked once - session=%s",
                        reading.why, inbound.session_id)
            return MessageOutcome(status=MessageStatus.purpose_question, reply=question,
                                  transition=GateTransition(revision=revision))
    interpretation = await gh.interpretation_payload(db, locked, inbound.owner_id,
                                                     inbound.organization_id)
    if not gh.queue_naming(session_id, inbound.owner_id, gh.purpose_from(messages), interpretation):
        return None
    from meshpipeline.application import purpose_map as _pm
    solid = not thermal and _pm.solid_fea(reading, messages)
    reply = gh.hold_reply(thermal, headline, reading, solid=solid)
    if note:
        reply = f"{reply} {note}"
    if reading is not None and typed_purpose_answer(inbound.content, messages):
        # CFDREQ-37: A TYPED ANSWER TO "WHAT ARE YOU MESHING THIS FOR?" IS SAID BACK - what the stage is opened
        # under (the route, and the flow or the analysis when the words gave it), before the stage line, in one
        # short sentence the model writes under a guard; the naming is already queued, so the stage never waits on it
        import asyncio as _asyncio

        from meshpipeline.agents.intake import step_ack as SA
        from meshpipeline.application import purpose_map as pm
        said = await SA.sentence(SA.facts(
            SA.PURPOSE, words=inbound.content, route=reading.route, flow=reading.topology,
            analysis=reading.analysis, analysis_label=pm.ANALYSIS_LABELS.get(reading.analysis, ""),
            the_file=await _asyncio.to_thread(_file_fact, session_id, messages)),
            session_id=session_id, user_id=inbound.owner_id)
        # ON THE ENGINEER'S FEA SOLID the model's sentence is the whole line (with any note owed): no stage words after it
        plain_hold = solid and pm.fea_hold_text(reading, solid=True) == pm.FEA_SOLID_HOLD
        reply = (f"{gh.DRAWING_MARK} {said}" + (f" {note}" if note else "")) if plain_hold and said \
            else SA.before_stage_line(reply, said)
    try:
        await session_repo.append_message(db, inbound.session_id, "assistant", reply)
    except Exception:
        # the turn will not be stored: withdraw the marker so the next turn can hold again
        gh.withdraw_naming(session_id)
        raise
    logger.info("intake message: held for the geometry check - session=%s", inbound.session_id)
    return MessageOutcome(status=MessageStatus.geometry_hold, reply=reply, queued_naming=True,
                          transition=GateTransition(revision=revision))


def _file_fact(session_id: str, messages) -> dict | None:
    """SURF-20: the part check's reading of a file with no closed solid (application/surface_check.chat_fact), from the
    check as it stands (the scout's record is there before the naming). None for any other file. Never raises."""
    try:
        from meshpipeline.application import surface_check
        from meshpipeline.application.fea_check import check_live
        from meshpipeline.application.geometry_check import read_check
        check = read_check(str(session_id)) or {}
        return surface_check.chat_fact(check.get("facts") or {}, messages, live=check_live(check))
    except Exception:  # noqa: BLE001 - said without it
        return None


async def withdraw_proposal_for_unit_change(db, session, *, session_repo=None) -> bool:
    """A run proposed with sizes read in another unit can never dispatch. Called in the caller's
    transaction when the unit changes somewhere other than the chat (the geometry stage), so the
    withdrawal lands with the change or not at all - never left to a later turn that may fail.
    The gate is this authority's to write. True when a live proposal was withdrawn."""
    from meshpipeline.application.unit_change import withdraw_live_approval

    gate, withdrawn = withdraw_live_approval(getattr(session, "intake_gate", None))
    if not withdrawn:
        return False
    if session_repo is None:
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        session_repo = SessionRepository()
    await session_repo.set_intake_gate(db, session.id, gate)
    return True


#: What the chat says when a unit change could not be made safely: nothing was changed.
UNIT_CHANGE_FAILED = ("I couldn't switch the file to {unit} just now: the sizes you confirmed on the picture "
                      "could not be read, so I changed nothing. Please say it again in a moment.")


async def _settle_unit_change(inbound: InboundMessage, db, *, locked, messages: list, revision: str,
                              session_repo, logger, gate: dict | None = None) -> MessageOutcome | None:
    """A UNIT CHANGED AFTER IT WAS SETTLED. "The file is in metres", said once the sizes were
    confirmed as millimetres, is recorded as the user's unit and every length derived under the
    old one is re-read by the application - the declaration the intake reads, the declared
    patches - and a run proposed with the old sizes is withdrawn. Nothing is left to the model
    to convert, which is where a unit named in the chat used to spiral: the model relabelled
    the numbers itself while the geometry kept the old scale. None when the message states no
    unit, or the one already held."""
    if uc.needs_confirmation(locked) or not getattr(locked, "geometry_source_id", None):
        return None
    unit = uc.stated_unit(inbound.content)
    if unit is None:
        return None
    from meshpipeline.application.unit_change import FileUnitKept, UnitChangeError, UnitFixed, change_unit

    try:
        change = await change_unit(db, locked, owner_id=inbound.owner_id,
                                   organization_id=inbound.organization_id, unit=unit,
                                   session_repo=session_repo, where="chat", message=inbound.content)
    except FileUnitKept as kept:
        # UNIT-6: THE FILE STATES ITS UNIT, and the typed one is the unit the person works in - nothing is re-read.
        # The one sentence with both sizes is said on this very turn: as the geometry hold's note when the part is
        # being checked (the hold used to swallow the unit reply whole), alone when the message only states the
        # unit, and before the rest of the turn otherwise.
        said = kept.reply()
        await session_repo.set_intake_gate(db, inbound.session_id,
                                           kept.gate(gate if gate is not None else getattr(locked, "intake_gate", None)))
        logger.info("intake message: %s typed, the file states %s - kept the file's (%s) - session=%s",
                    kept.said_unit.value, kept.file_unit.value, kept.args[0], inbound.session_id)
        hold = await _settle_geometry_hold(inbound, db, locked=locked, messages=messages, revision=revision,
                                           session_repo=session_repo, logger=logger, note=said)
        if hold is not None:
            return hold
        await session_repo.append_message(db, inbound.session_id, "assistant", said)
        if uc.only_states_unit(inbound.content):
            return MessageOutcome(status=MessageStatus.unit_changed, reply=said,
                                  transition=GateTransition(revision=revision))
        return None
    except UnitFixed as fixed:
        # THE CONVERTER FIXED THE UNIT: "metres" is true of an ECXML model's source, never of the
        # millimetre geometry it was converted into. Nothing changes, and the user is told why.
        logger.info("intake message: %s named, but the unit is fixed at %s - session=%s",
                    unit.value, fixed.unit.value, inbound.session_id)
        if not uc.only_states_unit(inbound.content):
            # THE MESSAGE ASKS FOR MORE ("... and make the mesh finer"): nothing changed about the
            # unit, and the rest goes on through the turn as any other request does - a proposed
            # run included, which the request then corrects
            return None
        reply = fixed.reply()
        # A RUN ALREADY PROPOSED STANDS - nothing it was set up with changed - so it waits one
        # turn: the "go on" the reply invites is the yes it is still waiting for.
        current = dict(gate if gate is not None else (getattr(locked, "intake_gate", None) or {}))
        deferred = ap.is_live(current.get("approval"))
        if deferred:
            current["approval"] = ap.defer(current.get("approval"))
            await session_repo.set_intake_gate(db, inbound.session_id, current)
        await session_repo.append_message(db, inbound.session_id, "assistant", reply)
        if deferred:
            return MessageOutcome(
                status=MessageStatus.unit_changed, reply=reply, awaiting_confirmation=True,
                transition=GateTransition(change=GateChange.approval_deferred, revision=revision,
                                          approval_status=ap.AWAITING))
        return MessageOutcome(status=MessageStatus.unit_changed, reply=reply,
                              transition=GateTransition(revision=revision))
    except UnitChangeError as exc:
        # NOTHING WAS CHANGED: the confirmed sizes could not be re-read, and a unit bound over
        # them would be the very mismatch this turn exists to prevent. Said, not guessed.
        logger.warning("intake message: the unit change to %s was not made (%s) - session=%s",
                       unit.value, exc, inbound.session_id)
        reply = UNIT_CHANGE_FAILED.format(unit=uc.UNIT_WORDS[unit])
        await session_repo.append_message(db, inbound.session_id, "assistant", reply)
        return MessageOutcome(status=MessageStatus.unit_changed, reply=reply,
                              transition=GateTransition(revision=revision))
    if change is None:
        return None
    if change.gate is not None:
        # the proposal made with the old sizes can never dispatch; the gate is this authority's
        await session_repo.set_intake_gate(db, inbound.session_id, change.gate)
    logger.info("intake message: the file's unit changed %s -> %s - session=%s",
                change.old_unit, change.new_unit, inbound.session_id)
    if not change.reread:
        # nothing was confirmed on the picture yet: the geometry check may be waiting for this
        # very answer, and the naming now reads the part in the unit just named
        # UNIT-6: the new length is said on this turn too - the hold used to swallow the unit reply whole
        hold = await _settle_geometry_hold(inbound, db, locked=locked, messages=messages,
                                           revision=revision, session_repo=session_repo, logger=logger,
                                           note=change.reply().rsplit(" Say go on", 1)[0])
        if hold is not None:
            return hold
    reply = change.reply()
    await session_repo.append_message(db, inbound.session_id, "assistant", reply)
    return MessageOutcome(
        status=MessageStatus.unit_changed, reply=reply,
        transition=GateTransition(
            change=GateChange.approval_invalidated if change.approval_withdrawn else GateChange.unit_changed,
            revision=revision,
            approval_status=ap.INVALIDATED if change.approval_withdrawn else "",
            reason="the file's unit changed" if change.approval_withdrawn else ""))


async def take_waiting_message(session_id, *, session_repo, db_factory) -> dict | None:
    """The message that waited for Opus's first answer, taken once under the session's row lock: two polls at the same
    moment hand it over once (engineer_chat.take_waiting). None when there is nothing to hand over."""
    from meshpipeline.application import engineer_chat as EC
    async with db_factory() as db:
        if await session_repo.get_for_update(db, session_id) is None:
            return None
        return await asyncio.to_thread(EC.take_waiting, str(session_id))


def _unit_that_holds(session_id: str, messages) -> tuple[str, Any]:
    """(the question, the unit it proposes) when the unit is all the part check waits for."""
    from meshpipeline.application import geometry_hold as gh

    size = gh.measured_size_mm(session_id)
    words = gh.purpose_from(messages)
    inference = gh.measured_unit_inference(session_id, words) if size else None
    proposal = uc.proposal_for(size, words, inference) if size else None
    return uc.holding(size, proposal, inference), proposal


async def ask_unit_that_holds(session_id, owner_id: str, *, session_repo, db_factory, logger) -> str:
    """THE CONFIRM WAS REFUSED BECAUSE NOBODY NAMED THE FILE'S UNIT (session f7da0adf, a BREP, which states none): the
    question goes into the conversation, once, under the session's row lock - the refusal's own words were shown on the
    page at most, and "Proceed" after them was answered "I'm still drawing your part". Returns the question."""
    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None or locked.owner_id != owner_id:
            return ""
        messages = list(getattr(locked, "messages", None) or [])
        question, proposal = _unit_that_holds(str(session_id), messages)
        gate = getattr(locked, "intake_gate", None)
        if not uc.holds_check(gate):
            await session_repo.set_intake_gate(db, session_id, uc.asked(gate, proposal, holds=True))
            await session_repo.append_message(db, session_id, "assistant", question)
            await db.commit()
            logger.info("intake: the part check waits for the file's unit - asked in the chat - session=%s", session_id)
    return question


async def _settle_unit_that_holds(inbound: InboundMessage, db, *, gate: dict, locked, revision: str, session_repo,
                                  logger) -> MessageOutcome | None:
    """A MESSAGE WHILE THE PART CHECK WAITS FOR NOTHING BUT THE FILE'S UNIT: a unit (or an ok to the one proposed) is
    recorded and said; a go is answered with the question, never with "still drawing"; other words are answered by the
    reply writer, the question after them. None when the unit is not what holds things up."""
    from meshpipeline.application import geometry_hold as gh

    sid = str(inbound.session_id)
    if not uc.needs_confirmation(locked):
        return None
    go = inbound.content.strip() == PROCEED_BUTTON or ap.classify(inbound.content) == ap.APPROVE_INTENT
    waiting = uc.holds_check(gate)
    if not waiting and not (go and gh.check_ready(sid)):
        return None
    if waiting:
        got = await _settle_unit(inbound, db, gate=gate, locked=locked, revision=revision, session_repo=session_repo,
                                 logger=logger)
        if got is not None:
            unit = uc.classify(inbound.content, uc.proposed(gate))
            if unit is None or not (uc.only_states_unit(inbound.content) or go):
                return got          # (more was said with the unit: the turn goes on with the rest)
            reply = f"{uc.noted(unit)} That was the only thing I was waiting for, so the part check can go on."
            await session_repo.append_message(db, inbound.session_id, "assistant", reply)
            return MessageOutcome(status=MessageStatus.geometry_hold, reply=reply, transition=got.transition)
    question, proposal = _unit_that_holds(sid, getattr(locked, "messages", None))
    if not waiting:
        await session_repo.set_intake_gate(db, inbound.session_id, uc.asked(gate, proposal, holds=True))
    logger.info("intake message: the file's unit is what the part check waits for - asked - session=%s",
                inbound.session_id)
    if not go and waiting and not inbound.attachments:
        return MessageOutcome(status=MessageStatus.before_route_talk, reply=question, write_reply=STAGE_UNIT,
                              transition=GateTransition(revision=revision))
    await session_repo.append_message(db, inbound.session_id, "assistant", question)
    return MessageOutcome(status=MessageStatus.unit_question, reply=question,
                          transition=GateTransition(change=GateChange.unit_asked, revision=revision))


async def _settle_unit(inbound: InboundMessage, db, *, gate: dict, locked, revision: str,
                       session_repo, logger, insist: bool = False) -> MessageOutcome | None:
    """The unit turn. `insist` is the approval's: the run cannot start without the unit, so a
    reply that names none is asked the question again rather than let through."""
    if not uc.needs_confirmation(locked):
        return None

    # A UNIT THE CONVERTER FIXED IS NEVER ASKED: an ECXML model's geometry is millimetres by
    # construction. Asked, the truthful "metres" (the source's SI) was taken for the converted
    # geometry and the part became a thousand times too long. Recorded as the file's, silently.
    from meshpipeline.application import geometry_hold as _gh

    if await _gh.ensure_fixed_unit(db, locked, inbound.owner_id, inbound.organization_id) is not None:
        await session_repo.set_intake_gate(db, inbound.session_id, uc.answered(gate))
        logger.info("intake message: the converted geometry's unit is fixed - recorded, not asked - "
                    "session=%s", inbound.session_id)
        return MessageOutcome(
            status=MessageStatus.unit_recorded,
            transition=GateTransition(change=GateChange.unit_answered, revision=revision))

    asked_already = uc.already_asked(gate)
    proposal = uc.proposed(gate) if asked_already else None
    unit = uc.classify(inbound.content, proposal) if asked_already else None
    if unit is None and not asked_already:
        # THE UNIT SAID BEFORE IT WAS ASKED. "Air over the Ahmed body, the file is in metres" names
        # the scale in the very message that would otherwise be answered with the unit question -
        # asking it then is a question the user has just answered. Taken when the part is
        # believable in it at its measured size; a unit that would make it absurd (a 1 mm car) is
        # still asked, with the sizes beside every candidate, so the user sees the doubt.
        from meshpipeline.application import geometry_hold as gh

        unit = uc.stated_unit(inbound.content)
        if unit is not None and not uc.believable(
                gh.measured_size_mm(str(inbound.session_id)), unit,
                f"{gh.purpose_from(getattr(locked, 'messages', None))} {inbound.content}"):
            logger.info("intake message: %s said unasked but the part is not believable in it - "
                        "asking - session=%s", unit.value, inbound.session_id)
            unit = None
    if unit is None and asked_already and not insist:
        # THE USER LEAVES IT TO US. "No idea, whatever the file uses" to the unit question is an
        # answer once the part is measured: the unit the question proposes (millimetres unless the
        # size makes that absurd), which the stage then shows beside the part's length for the user
        # to change. Asked again instead, it was the same question every turn and the geometry
        # check waited on it for good.
        from meshpipeline.application import geometry_hold as gh

        # only a PURE deferral: "you pick, but not metres" rules a unit out, and is asked again
        pure = uc.leaves_unit_to_us(inbound.content)
        size = gh.measured_size_mm(str(inbound.session_id)) if pure else None
        if size:
            _words = gh.purpose_from(getattr(locked, "messages", None))
            unit = proposal or uc.proposal_for(
                size, _words, gh.measured_unit_inference(str(inbound.session_id), _words))
            logger.info("intake message: the user left the unit to us - taking the proposed %s - "
                        "session=%s", unit.value, inbound.session_id)
    if unit is not None:
        # STAMPED WITH BOTH, exactly as api/v1/upload.py stamps the interpretation it writes for a
        # file-declared unit. The two paths write the same table for the same reason; an
        # interpretation recorded here without its organisation is invisible to the org-scoped
        # read that the dispute route makes of it later.
        recorded = await uc.record(db, owner_id=inbound.owner_id,
                                   geometry_source_id=locked.geometry_source_id, unit=unit,
                                   organization_id=inbound.organization_id)
        await session_repo.bind_geometry_interpretation(
            db, inbound.session_id, uuid.UUID(recorded.interpretation_id))
        await session_repo.set_intake_gate(db, inbound.session_id, uc.answered(gate))
        logger.info("intake message: geometry scale confirmed as %s - session=%s",
                    unit.value, inbound.session_id)
        return MessageOutcome(
            status=MessageStatus.unit_recorded,
            transition=GateTransition(change=GateChange.unit_answered, revision=revision))

    if asked_already and not insist:
        # A REPLY THAT NAMES NO UNIT IS AN ORDINARY TURN - a question about the question, "not
        # sure", anything else - and the intake answers it; asking again trapped the
        # conversation. The question stays open on the gate: the next reply that names a unit
        # settles it, and an approval given before then is held on the question (see _settle),
        # because the run cannot start without it.
        return None

    # THE QUESTION PROPOSES when the part has been measured: the unit the check reads it in
    # from what the part is - its shape and flow, its name, the user's words ("This reads as a
    # car-like body on the ground, 4.7 m long - metres?") - with the part's size in every
    # candidate unit beside it, so the user can see which one is theirs and "ok" is an answer.
    # Without a measurement it is the plain question, and nothing is proposed that the user
    # could not check.
    from meshpipeline.application import geometry_hold as gh

    size = gh.measured_size_mm(str(inbound.session_id))
    inference = None
    if size:
        # the check's reading, else millimetres unless the part would then be implausible - by
        # its size, or by what the user has said it is (a 1.04-unit car, a 229-unit city block)
        _words = gh.purpose_from(getattr(locked, "messages", None))
        inference = gh.measured_unit_inference(str(inbound.session_id), _words)
        proposal = uc.proposal_for(size, _words, inference)
    reply = (uc.before_run(size, proposal, inference) if insist
             else uc.question_for(size, proposal, inference))
    if insist and ap.is_live(gate.get("approval")):
        # the approval waits one turn on the question: the next clear yes still lands on it
        gate = dict(gate, approval=ap.defer(gate.get("approval")))
    await session_repo.set_intake_gate(db, inbound.session_id, uc.asked(gate, proposal))
    await session_repo.append_message(db, inbound.session_id, "assistant", reply)
    return MessageOutcome(
        status=MessageStatus.unit_question, reply=reply, awaiting_confirmation=True,
        transition=GateTransition(change=GateChange.unit_asked, revision=revision))


#: The turn's durable requirements: result key -> repository setter. A table rather than eleven
#: near-identical `if` blocks, so adding a requirement cannot silently skip its write.
_REQUIREMENT_WRITES: tuple[tuple[str, str], ...] = (
    ("request_txt", "set_request_txt"),
    ("review_brief_txt", "set_review_brief_txt"),
    ("intake_patches", "set_intake_patches"),
    ("dimensionality", "set_dimensionality"),
    ("requested_mesh_fidelity", "set_requested_mesh_fidelity"),
    ("purpose", "set_purpose"),
    ("input_kind", "set_input_kind"),
    ("mesh_engine", "set_mesh_engine"),
    ("domain", "set_task_label"),
    ("engine_params", "set_engine_params"),
    ("user_notes", "set_user_notes"),
)

#: Event channels the turn can produce, in the order they must be appended.
_EVENT_KEYS = ("_intake_training_event", "_intake_agent_run_event")


async def offer_plan_again(session_id, *, session_repo, db_factory, again: bool = True,
                           this_message: bool = False) -> bool:
    """ADDENDUM 1 (an FEA solid, application/engineer_chat): the AI mesh engineer's answered reply left a plan to
    build, so the plan is offered - a fresh awaiting snapshot of the same approved submission, answerable by the
    user's next message (the plan card's Proceed builds what the engineer told them). `again` False: kept as it is
    when it is already offered for the next message (a reply collected twice). `this_message`: offered for the user's
    LAST message instead - the one Opus judged a clear yes (its start_plan), which the authority then dispatches.
    False when there is no plan to offer."""
    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None:
            return False
        gate = dict(getattr(locked, "intake_gate", None) or {})
        approval = gate.get("approval")
        if not approval or not approval.get("payload") or approval.get(ap.PART_REOPENED):
            return False
        if getattr(locked, "job_id", None):
            # (the plan is this run's: offered again it would lose the run it started - a reload while it goes)
            return False
        users = sum(1 for m in getattr(locked, "messages", None) or [] if isinstance(m, dict)
                    and m.get("role") == "user")
        if not again and not this_message and ap.is_live(approval) \
                and int(approval.get("expected_confirmation_msg_count", -1)) == users + 1:
            await db.rollback()
            return True
        gate["approval"] = ap.rearm(approval, user_msg_count=users - 1 if this_message else users)
        await session_repo.set_intake_gate(db, session_id, gate)
        await db.commit()
    return True


async def engineer_unit_change(session_id, unit, *, session_repo, db_factory) -> dict:
    """THE UNIT THE USER GAVE THE AI MESH ENGINEER (its set_unit, application/engineer_part): recorded through
    application/unit_change.change_unit under the session's lock, as a typed "it's in inches" is here
    (_settle_unit_change) - the confirmed sizes re-read, a run proposed in the old unit withdrawn by this authority.
    {"change": UnitChange or None} when recorded; {"refused": words} when nothing changed (the file states its own
    unit, the converter fixed it, or the confirmed sizes could not be re-read)."""
    from meshpipeline.application.unit_change import FileUnitKept, UnitChangeError, UnitFixed, change_unit

    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None:
            return {"refused": "the session was not found: nothing changed"}
        org = getattr(locked, "organization_id", None)
        try:
            change = await change_unit(db, locked, owner_id=str(locked.owner_id),
                                       organization_id=str(org) if org else "", unit=unit,
                                       session_repo=session_repo, where="chat")
        except FileUnitKept as kept:
            await db.rollback()
            return {"refused": "the file states its own unit, so its sizes stay: " + kept.reply()}
        except UnitFixed as fixed:
            await db.rollback()
            return {"refused": fixed.reply()}
        except UnitChangeError as exc:
            await db.rollback()
            return {"refused": f"nothing changed: {exc}"}
        if change is not None and change.gate is not None:
            await session_repo.set_intake_gate(db, session_id, change.gate)
        await db.commit()
    return {"change": change}


async def take_back_turn_reply(session_id, texts, *, session_repo, db_factory) -> int:
    """ADDENDUM 1 (an FEA solid): the turn that made the plan is answered by the AI mesh engineer alone, so the old
    intake's reply this turn stored (and its one follow-up) comes out of the conversation again. Only assistant
    messages after the user's last message, with exactly these texts. Returns how many were taken back."""
    want = {str(t) for t in texts or () if str(t or "").strip()}
    if not want:
        return 0
    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None:
            return 0
        kept = list(getattr(locked, "messages", None) or [])
        last_user = max((i for i, m in enumerate(kept) if isinstance(m, dict) and m.get("role") == "user"),
                        default=-1)
        out = [m for i, m in enumerate(kept) if not (i > last_user and isinstance(m, dict)
               and m.get("role") == "assistant" and str(m.get("content") or "") in want)]
        gone = len(kept) - len(out)
        if gone:
            await session_repo.set_messages(db, session_id, out)
            await db.commit()
    return gone


async def keep_reply_once(session_id, reply: str, *, key: str, by: str, session_repo, db_factory) -> bool:
    """A reply that came later (the AI mesh engineer's, application/engineer_chat) kept in the conversation exactly once,
    under the session's lock - however many times the console asks for it. True when it was kept now."""
    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None or any(isinstance(m, dict) and m.get("reply_key") == key
                                 for m in getattr(locked, "messages", None) or []):
            return False
        await session_repo.append_message(db, session_id, "assistant", reply, extra={"reply_key": key, "by": by})
        await db.commit()
    return True


async def offer_again_after_failed_start(session_id, owner_id: str, *, session_repo, db_factory=None) -> str:
    """A RUN REFUSED AT DISPATCH is told at that moment, in our words, and its plan offered again - never an HTTP
    error the console shows as "Could not send that: ..." (a fingerprint mismatch, m483 round 10). Returns the line;
    the plan stands again, so the user's next Proceed starts it. Its transaction is opened here, as the approval
    authority opens its own - never by the route, which stays transport only."""
    if db_factory is None:
        from meshpipeline.persistence.session import get_db
        db_factory = get_db
    reply = DID_NOT_START_REPLY.format(why=DID_NOT_START_WHY)
    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None or locked.owner_id != owner_id:
            return reply
        gate = dict(getattr(locked, "intake_gate", None) or {})
        approval = gate.get("approval")
        if approval and approval.get("payload"):
            users = sum(1 for m in getattr(locked, "messages", None) or [] if isinstance(m, dict)
                        and m.get("role") == "user")
            gate["approval"] = ap.rearm(approval, user_msg_count=users)
            await session_repo.set_intake_gate(db, session_id, gate)
        if getattr(locked, "job_id", None):
            await session_repo.release_job(db, session_id)
        await session_repo.append_message(db, session_id, "assistant", reply)
        await db.commit()
    return reply


async def persist_turn(inbound: InboundMessage, result: dict, *, session_repo,
                       db_factory) -> None:
    async with db_factory() as db:
        # A FAILED TURN SAID NOTHING, so it leaves no assistant message. The authority returns a
        # classified marker and no reply, and appending one anyway stored a blank turn that the
        # history read served back and that the next attempt handed to the model as conversation.
        # Every other assistant append here carries real text, and an approval system failure
        # appends nothing at all. The user's own message stays either way - `accept` committed it
        # before the turn ran, deliberately, because they said it.
        # ... and a turn with NO TEXT is not a turn either. The agent now composes a sentence
        # for an exhausted or empty turn (turn.unsettled_reply); this is the durable guarantee
        # behind it: whatever produced the result, an empty string is never stored as a reply.
        _reply = _reply_of(result) if not result.get("api_failure") else ""
        if _reply.strip():
            await session_repo.append_message(db, inbound.session_id, "assistant", _reply)
            _then = str(result.get("then_ask") or "").strip()
            if _then:
                # CFDREQ-37: the conditions the plan assumed, asked as one more message under the plan's
                await session_repo.append_message(db, inbound.session_id, "assistant", _then)
        for key, setter in _REQUIREMENT_WRITES:
            value = result.get(key)
            if value:
                await getattr(session_repo, setter)(db, inbound.session_id, value)
        if "intake_gate" in result:
            # Empty/None clears consumed or invalidated authorization; a dict stores the current
            # engine selection and admission preview token.
            await session_repo.set_intake_gate(db, inbound.session_id, result.get("intake_gate"))
        # Training material, not run state: the approval snapshot carries everything dispatch
        # and resume need, so a deployment that collects nothing stores nothing here.
        if polcfg.MODES.data_collection_enabled:
            for key in _EVENT_KEYS:
                event = result.get(key)
                if event and event.get("payload"):
                    await session_repo.append_intake_event(db, inbound.session_id, event)
        # THE TURN'S PUBLIC TRACE. Already projected for this deployment's mode, so a safe-mode
        # server never writes reasoning text onto a session in the first place. Stored on the same
        # channel as Intake's other records - no second storage path, and it is re-projected on
        # the way out (see project_all).
        for event in result.get("_public_trace", []) or []:
            await session_repo.append_intake_event(db, inbound.session_id, event)
        for event in result.get("_intake_search_events", []) or []:
            # web_search runs during intake happen before a job exists; they ride the same channel
            # as intake events and land in events.jsonl at dispatch.
            event.setdefault("payload", {})["phase"] = "intake"
            await session_repo.append_intake_event(db, inbound.session_id, event)
        await db.commit()


async def keep_change_request(session_id: uuid.UUID, owner_id: str, *, said: str, reply: str, job_id: str = "",
                              session_repo, db_factory, also: dict | None = None) -> bool:
    """A change request sent from the result view, kept in the conversation like any turn, so a reload draws it:
    the person's words with their marks as the user's turn, carrying the new run's id when one started (the same
    mark the plan step's "go" turn gets when its run is linked, so the run's box attaches after it), then the
    reply as the assistant's. Nothing without a reply. `said` empty (a change asked in the chat, CHAT-llm13): the
    person's message is kept already, so the reply alone is kept, carrying the run's id.

    ONE TRANSACTION UNDER THE SESSION'S ROW LOCK, the lock a message and a confirmation take: two requests sent
    close together each append their pair whole, one after the other, never interleaved and never one lost to
    the other's read-modify-write of the message list. A repeat of a request already kept (the same new run)
    adds nothing. Returns whether the pair was written. `also`: more marks the reply carries (a change run the engineer
    started for messages sent during a run: the run it follows, application/engineer_followup)."""
    reply = (reply or "").strip()
    marks = {**({"job_id": job_id} if job_id else {}), **dict(also or {})}
    if not reply:
        return False
    async with db_factory() as db:
        locked = await session_repo.get_for_update(db, session_id)
        if locked is None or locked.owner_id != owner_id:
            return False
        if job_id and any(isinstance(m, dict) and m.get("job_id") == job_id
                          for m in getattr(locked, "messages", None) or []):
            return False
        if said:
            await session_repo.append_message(db, session_id, "user", said,
                                              extra={"job_id": job_id} if job_id else None)
            await session_repo.append_message(db, session_id, "assistant", reply,
                                              extra={k: v for k, v in marks.items() if k != "job_id"} or None)
        else:
            # CHAT-llm13: asked in the chat, whose message is kept already - the reply alone, carrying the run's id so a
            # reload draws the run's box after it, where it was drawn live
            await session_repo.append_message(db, session_id, "assistant", reply, extra=marks or None)
        if job_id:
            # CHAT-F1: THE CHANGE RUN IS THE SESSION'S RUN NOW, as an approved run is: the session points at it (GET
            # session's job moves to it; it stayed on the first run), and the chat reads its mesh once it has delivered
            try:
                locked.job_id = uuid.UUID(str(job_id))
            except ValueError:
                pass
        await db.commit()
    return True


class NoteStatus(str, enum.Enum):

    added = "added"
    not_found = "not_found"
    empty = "empty"
    running = "running"          # the run has started: a note can no longer reach it
    removed = "removed"          # PLAN-fea-46: the note was taken back
    gone = "gone"                # no such note (taken back already, or another one now)


async def remove_console_note(session_id: uuid.UUID, owner_id: str, note_id: str, *, session_repo, db_factory,
                              organization_id: str = "", text: str = "") -> tuple[NoteStatus, Any]:
    """PLAN-fea-46: THE USER TAKES A NOTE BACK before the run (the stage's Undo of an offer they pressed): that note
    goes, every other stays word for word, and the notes are read again as for any change of them (the card's
    reading is keyed by the notes). Not while a run is linked - it already has them."""
    async with db_factory() as db:
        session = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
        if session is None:
            return NoteStatus.not_found, None
        if getattr(session, "job_id", None):
            return NoteStatus.running, session
        if not await session_repo.remove_user_note(db, session_id, str(note_id), text):
            return NoteStatus.gone, session
        await db.commit()
        fresh = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    return NoteStatus.removed, fresh


async def add_console_note(session_id: uuid.UUID, owner_id: str, text: str, *, session_repo,
                           db_factory, organization_id: str = "", attachments: Sequence[dict] = (),
                           faces: Sequence[dict] = ()) -> tuple[NoteStatus, Any]:
    """THE CONSOLE'S NOTES BOX (contracts/user_notes, NOTE-1): the user's text kept exactly as
    typed beside the session's other notes, with the files they attached and the faces they picked (a note of a
    picture alone has no words). Returns (status, the session as it now stands). Not
    while a run is linked - the note could no longer reach it."""
    from meshpipeline.contracts.user_notes import SOURCE_CONSOLE, make
    if not str(text or "").strip() and not attachments and not faces:
        return NoteStatus.empty, None
    async with db_factory() as db:
        session = await session_repo.get_for_owner(db, session_id, owner_id,
                                                   organization_id=organization_id)
        if session is None:
            return NoteStatus.not_found, None
        if getattr(session, "job_id", None):
            return NoteStatus.running, session
        extra = await _with_text(session, _carried_here(session, attachments, faces))
        if not str(text or "").strip() and not extra:
            return NoteStatus.empty, None
        await session_repo.set_user_notes(db, session_id, [make(text, source=SOURCE_CONSOLE, **extra)])
        await db.commit()
        fresh = await session_repo.get_for_owner(db, session_id, owner_id,
                                                 organization_id=organization_id)
    return NoteStatus.added, fresh


def _ours(content: str, messages: list) -> bool:
    """A turn the application wrote in the user's name (the stage's Proceed), or a click on a button we offered under
    our last message: never a requirement of the user's (contracts/user_notes.capture leaves both out too)."""
    from meshpipeline.application.purpose_map import choices_for
    from meshpipeline.contracts.user_notes import clicked, system_written
    if system_written(content):
        return True
    asked = next((str(m.get("content") or "") for m in reversed(messages[:-1])
                  if isinstance(m, dict) and m.get("role") == "assistant"), "")
    return clicked(content, asked, choices_for)


async def _keep_requirement(inbound: InboundMessage, db, *, locked, messages: list, session_repo,
                            answers: str = "") -> dict:
    """NOTE-18: a requirement typed in the chat at the plan step, kept as the user's note exactly as typed, with the
    files and faces the turn carries - the chat note of that turn (contracts/user_notes.capture keys it the same way,
    so a later capture of the same turn is not kept twice). `answers` (NOTE-22): the earlier words its click sent
    alone answers, kept beside its own. Returns the note."""
    from meshpipeline.contracts.user_notes import SOURCE_CHAT, make, system_written
    turn = sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "user" and not m.get("_synthetic")
               and not system_written(m.get("content")))
    last = messages[-1] if messages and isinstance(messages[-1], dict) else {}
    faces = list(last.get("faces") or ())
    if not faces and str(inbound.content or "").strip():
        # PLAN-fea-46: A YES IN WORDS TO AN OFFER TO MESH OVER SMALL FEATURES ("yes, coarsen the small fillets") is the
        # ask the stage's button sends - the offer's faces, its words what this message answers (NOTE-22) - so the
        # notes path reads it as typed with those faces picked. Which offer (or none) is the intake model's reading.
        import asyncio

        from meshpipeline.agents.intake import offer_yes as OY
        said_last = next((str(m.get("content") or "") for m in reversed(messages[:-1])
                          if isinstance(m, dict) and m.get("role") == "assistant"), "")
        offer = await OY.taken(inbound.content, said_last, str(inbound.session_id), user_id=str(getattr(inbound, "owner_id", "") or ""),
                               notes=getattr(locked, "user_notes", None))
        picked = await asyncio.to_thread(OY.faces_of, str(inbound.session_id), offer) if offer else []
        if picked:
            faces, answers = picked, f"{answers} {offer['ask']}".strip()
    note = make(inbound.content, source=SOURCE_CHAT, turn=turn, attachments=list(last.get("attachments") or ()),
                faces=faces, answers=answers)
    await session_repo.set_user_notes(db, inbound.session_id, [note])
    return note


def asks_since_run(messages: list) -> list[tuple[int, dict]]:
    """NOTE-53: the user's messages after the last run started (the turn that carries its job id), less the turn being
    answered now, a turn the application wrote, a click on a button we offered and a plain go - as (the note's turn,
    the message). [] when no run started in this conversation."""
    from meshpipeline.agents.intake import plan_go as PG
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.contracts.user_notes import system_written
    own = [m for m in messages if isinstance(m, dict) and not m.get("_synthetic")]
    marks = [i for i, m in enumerate(own) if m.get("role") == "user" and m.get("job_id")]
    if not marks:
        return []
    out, turn = [], 0
    for i, m in enumerate(own[:-1]):
        if m.get("role") != "user" or system_written(m.get("content")):
            continue
        turn += 1
        text = str(m.get("content") or "")
        if i <= marks[-1] or not (text.strip() or m.get("faces") or m.get("attachments")):
            continue
        if _ours(text, own[:i + 1]) or PG._PLAIN_GO.match(PT.words_of(text)):
            continue
        out.append((turn, m))
    return out


async def keep_asks_since_run(inbound: InboundMessage, db, *, locked, messages: list, session_repo, logger) -> list:
    """NOTE-53: AT A GO, every ask said since the last run started that is no note yet is kept as one now, so the run
    that starts reads it (questions and small talk are not: contracts/said_kind). Returns the notes kept. Never
    raises: nothing kept when unsure."""
    try:
        from meshpipeline.contracts import said_kind as SK
        from meshpipeline.contracts.user_notes import SOURCE_CHAT, make, own_notes
        since = asks_since_run(messages)
        if not since:
            return []
        kept = {n.get("turn") for n in own_notes(getattr(locked, "user_notes", None) or [])
                if n.get("source") == SOURCE_CHAT}
        todo = [(t, m) for t, m in since if t not in kept]
        if not todo:
            return []
        items = []
        for _t, m in todo:
            at = next(i for i, x in enumerate(messages) if x is m)
            last = next((str(x.get("content") or "") for x in reversed(messages[:at])
                         if isinstance(x, dict) and x.get("role") == "assistant"), "")
            items.append({"text": str(m.get("content") or ""), "before": last})
        kinds = await SK.read(items, session_id=str(inbound.session_id), user_id=str(inbound.owner_id or ""))
        notes = [make(str(m.get("content") or ""), source=SOURCE_CHAT, turn=t,
                      attachments=list(m.get("attachments") or ()), faces=list(m.get("faces") or ()))
                 for (t, m), k in zip(todo, kinds, strict=True) if k == SK.ASK]
        if notes:
            await session_repo.set_user_notes(db, inbound.session_id, notes)
            logger.info("intake message: %d ask(s) said since the last run kept for this one (%s) - session=%s",
                        len(notes), SK.RULE, inbound.session_id)
        return notes
    except Exception as exc:  # noqa: BLE001 - the run goes on the notes it has
        logger.warning("intake message: the asks since the last run were not kept (%s: %s) - session=%s",
                       type(exc).__name__, str(exc)[:200], inbound.session_id)
        return []


async def keep_one_place_ask(db, session: Any, waiting: dict, *, session_repo) -> None:
    """NOTE-22: the one-place ask a reply has just said ("which hole?") waits with the plan-step state - the session's
    intake gate, written here as every gate change is - so a click sent alone next answers it (and a page reload
    keeps it). Called with the reply's own transaction (agents/intake/plan_reply.answer_owed)."""
    from meshpipeline.agents.intake import plan_talk as PT
    gate = dict(getattr(session, "intake_gate", None) or {})
    gate[PT.WAITING] = dict(waiting)
    await session_repo.set_intake_gate(db, session.id, gate)


def _carried_here(session: Any, attachments: Sequence[Any], faces: Sequence[Any]) -> dict:
    """What a message or note carries, kept: the attachment ids the session holds, as their public rows (an id it
    does not hold is dropped), and the faces as sent (contracts/user_notes.carried)."""
    from meshpipeline.application.chat_attachments import resolve
    from meshpipeline.contracts.user_notes import carried
    rows = resolve(session, attachments) if attachments else []
    return carried({"attachments": rows, "faces": list(faces or ())})


async def _with_text(session: Any, extra: dict) -> dict:
    """An attached text file's read text on its row (NOTE-16): the readers take it as the user's own words. Read
    from the store in a thread; a file whose text cannot be read now keeps its row without it."""
    if not extra.get("attachments"):
        return extra
    import asyncio

    from meshpipeline.application.chat_attachments import with_text
    return {**extra, "attachments": await asyncio.to_thread(with_text, session, extra["attachments"])}


def _reply_of(result: dict) -> str:
    from meshpipeline.agents.intake.agent import _extract_reply
    return _extract_reply(result)


__all__ = ["STILL_RUNNING_REPLY", "GateChange", "GateTransition", "InboundMessage", "NoteStatus",
           "add_console_note", "ask_flow_kind", "keep_one_place_ask",
           "MessageOutcome", "MessageStatus", "PreviousRun", "accept", "keep_reply_once", "offer_plan_again",
           "persist_turn", "take_back_turn_reply"]
