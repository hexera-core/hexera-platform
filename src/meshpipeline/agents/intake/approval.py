# Responsibility: Own the approval gate: propose requirements, read the user's answer, and record the transition.
# Owns: intent classification, the durable approval snapshot, deferral, invalidation, and the confirm transaction.
# Boundaries: one live approval at a time.
from __future__ import annotations

import enum
import re
import time
import uuid

from meshpipeline.agents.intake import consent as _consent

APPROVAL_TTL_S = 1800   # a snapshot the user never answers goes stale

AWAITING = "awaiting_confirmation"
APPROVED = "approved"
INVALIDATED = "invalidated"
DISPATCHED = "dispatched"

# Deterministic confirmation grammar. Deliberately WHOLE-MESSAGE: "yes" approves, but
# "yes, but make the far-field 50 chords" does NOT - it is agreement WITH A CHANGE, and the old
# keyword consent classifier dispatched exactly that kind of message with the stale requirements.
# Anything that is not a bare approval or a bare hedge goes back to intake as a correction. The
# vocabulary is the intake's ONE consent reader (agents/intake/consent.py), shared with the engine
# question and the unit proposal, so "looks good", "go for it" or "yes go ahaed" is a yes here
# exactly as it is there - a yes that was read as a change threw the summary away and showed the
# user another one.
APPROVE_INTENT = "approve"
HEDGE_INTENT = "ambiguous"
CORRECTION_INTENT = "correction"
#: A QUESTION ABOUT THE SUMMARY ("which mesher will you use?"), which changes nothing. It used to be
#: read as a correction: the summary was thrown away, the model answered without submitting a new
#: one, and the user's "Yes, go ahead." that followed had no summary to land on - so it was asked
#: to confirm the same requirements again, and only a second yes started the run (dev-areen
#: set_top_box, 2026-10-11). A question keeps the summary standing, one turn further on, while the
#: intake answers it.
QUESTION_INTENT = "question"

#: Words that make a question a request for a change ("can you make it finer?", "could we use
#: cfMesh instead?"): such a message is a correction, as before, and the summary is redone.
_CHANGE_WORDS = frozenset({
    "make", "change", "set", "switch", "increase", "decrease", "raise", "lower", "add",
    "remove", "drop", "refine", "finer", "coarser", "instead", "rather", "replace", "move",
    "rename", "turn", "enable", "disable", "include", "exclude", "more", "less", "fewer",
    "bigger", "smaller", "larger", "different", "another", "other", "try", "redo", "edit",
})


#: A QUESTION ABOUT WHAT THE USER THEMSELVES SHOULD DO in their own tool ("which parts should I set
#: as bonded contacts in my solver?", "do I need to add a load case?"): its change word is the user's
#: own action, never a change to the summary. The demo dry run of 2 Nov read the stud punch's "Which
#: tool parts should I set as bonded contacts?" as a change: the summary was thrown away, and the
#: "Yes, go ahead." after it was asked to confirm the same summary again. "Can I ...?" is not here -
#: "can I add more layers?" is a request.
_SELF_DIRECTED = re.compile(r"\b(?:should|do|does|must)\s+i\b|\bi\s+(?:need|have)\s+to\b")
#: Change words that are a change only in some phrases: "turn" in "how did the mesh turn out?"
#: asks, "turn the layers off" changes.
_PHRASED_CHANGE = {"turn": re.compile(r"\bturn(?:s|ed)?\s+(?:\w+\s+){0,2}(?:on|off|up|down)\b")}


def is_question(message: str, engine: str = "") -> bool:
    """Whether the answer to a summary only ASKS something about it: it has a question mark, no
    word that asks for something to be different, and names no engine but the summary's own
    ("which mesher will you use?" asks; "could we use cfMesh?" changes). A question about what the
    user should do in their own solver asks, whatever verb it uses."""
    from meshpipeline.agents.intake import vocabulary as _vocab

    text = str(message or "")
    if "?" not in text:
        return False
    low = text.casefold()
    words = re.findall(r"[a-z]+", low)
    if not words or _vocab.engines_named_in(text, (engine or "").strip().lower()):
        return False
    if _SELF_DIRECTED.search(low):
        return True
    for w in words:
        if w in _CHANGE_WORDS:
            phrased = _PHRASED_CHANGE.get(w)
            if phrased is None or phrased.search(low):
                return False
    return True


def classify(message: str, engine: str = "") -> str:
    """The user's answer to a summary. `engine` is the summary's own engine: naming it ("yes, go
    ahead with snappyHexMesh") adds nothing to a yes, while naming another is a change."""
    named: tuple[str, ...] = ()
    if engine:
        from meshpipeline.agents.intake import vocabulary as _vocab
        # WORD-tmp9: every spelling of it - the key, what the user reads, the tool's own name they may type
        spellings = (engine, *_vocab.engine_spellings(engine))
        # ...and with the article a sentence puts before it ("go ahead with the snapped cube mesh")
        named = (*(f"{art} {s}" for s in spellings for art in ("the", "an", "a")), *spellings)
    reading = _consent.reading(message, named=named)
    if reading == _consent.APPROVE:
        return APPROVE_INTENT
    if reading == _consent.HEDGE:
        # consent diluted by a hedge ("maybe. proceed"), a bare hedge, a yes asked back ("ok?"),
        # or nothing at all: ask
        return HEDGE_INTENT
    if is_question(message, engine):
        return QUESTION_INTENT
    return CORRECTION_INTENT


#: THE PLAN STEP'S ONE LINE (agents/intake/flow PLAN): the plan card stands with the notes box and
#: its Proceed button, and this is all the chat says. Every way back to the plan - an answer to a
#: question about it, a hedge, a turn that settled nothing - says exactly this, so the step reads the
#: same every time. Only the card's Proceed button starts it; a typed yes never does. No "above" or
#: "below": a plan redone in place is drawn above the line, a new one under it.
PROCEED_ASK = "Here's the plan. Tell me any mesh requirements here, then press Proceed on the card."
#: ...and for "Repair CAD only", which makes no mesh: the same step, never asking for mesh requirements.
#: Which one a conversation gets is flow.plan_line's call (flow.repair_only).
REPAIR_PROCEED_ASK = "Here's the repair plan. Press Proceed on the card to start it."
#: (the last two are how the line read before 18 Dec: conversations kept with it still show their plan under it)
PROCEED_ASKS = (PROCEED_ASK, REPAIR_PROCEED_ASK,
                "Here's the plan. Tell me any mesh requirements here, then say go or press Proceed.",
                "Here's the repair plan. Say go or press Proceed.")


def ends_with_proceed_ask(text: object) -> bool:
    """Whether a message ends with either plan line."""
    t = str(text or "").rstrip()
    return any(t.endswith(line) for line in PROCEED_ASKS)
#: Said above the line when the user's last message was read as a change and changed nothing -
#: a chatty yes ("ha, we're going in circles - yes, go ahead!") is not a bare yes, and without this
#: the user saw the same plan again with no idea why.
NOTHING_CHANGED = "Nothing in the setup changed with your last message."

#: A hedge to the plan ("maybe?"): the plan's own line again - one step, one wording.
CLARIFICATION = PROCEED_ASK


def create(*, owner_id: str, session_id: str, selection_id: str, token_id: str,
           canonical: dict, fingerprint: str, payload: dict, summary: str,
           proposal_revision: str, proposal_msg_count: int,
           intent_canonical: dict | None = None, intent_fingerprint: str = "") -> dict:
    now = time.time()
    return {
        "id": uuid.uuid4().hex,
        "owner": owner_id,
        "session": session_id,
        "selection_id": selection_id,
        "token_id": token_id,
        "canonical": canonical,
        "fingerprint": fingerprint,
        "intent_canonical": intent_canonical or {},
        "intent_fingerprint": intent_fingerprint,
        "payload": payload,
        "summary": summary,
        "proposal_revision": proposal_revision,
        "proposal_msg_count": int(proposal_msg_count),
        # The ONE message this approval is answerable by.
        "expected_confirmation_msg_count": int(proposal_msg_count) + 1,
        "created_at": now,
        "expires_at": now + APPROVAL_TTL_S,
        "status": AWAITING,
    }


#: (18 Dec) what a plan made by Opus before the intake's plan step runs as: the engineer's own route. The run builds the
#: plan Opus told (engines/fea_engineer, engines/cfd_engineer); these only route it there.
ENGINEER_REQUEST = ("The mesh the AI mesh engineer planned with the user in the chat, as on the card the user pressed "
                    "Proceed on. The engineer builds that plan from its own record of the conversation.")
ENGINEER_BRIEF = ("Acceptance: a valid mesh of the uploaded part as planned, the engineer's own checks passed, no "
                  "fatal defects.")


def engineer_payload(route: str, *, domain: str = "", patches: list | None = None, through: bool = False,
                     input_kind: str = "") -> dict:
    """THE PAYLOAD OF A PLAN MADE BEFORE THE INTAKE'S PLAN STEP: the FEA solid ("fea") or CFD ("cfd": round a body,
    or `through` a part with the openings and the input kind the part check confirmed - never assumed: a through
    payload without them raises) - the engineer's route, with the platform's defaults."""
    base = {"domain": str(domain or "the uploaded part")[:120], "request_txt": ENGINEER_REQUEST,
            "review_brief_txt": ENGINEER_BRIEF, "dimensionality": "3D", "mesh_fidelity": "standard",
            "engine_source": "suggested_confirmed"}
    if route == "cfd" and through:
        if not str(input_kind or "").strip():
            raise ValueError("flow through a part needs the input kind the part check confirmed")
        return {**base, "purpose": "internal_cfd", "input_kind": str(input_kind),
                "mesh_engine": "bodyfit", "engine_params": {}, "patches": list(patches or []),
                "requirements_strict": False}
    if route == "cfd":
        return {**base, "purpose": "external_cfd", "input_kind": "body-surface", "mesh_engine": "bodyfit",
                "engine_params": {}, "patches": list(patches or []), "requirements_strict": False}
    return {**base, "purpose": "structural", "input_kind": "solid-body", "mesh_engine": "gmsh",
            "engine_params": {"element_order": "2"}, "patches": []}


def create_for_engineer(*, owner_id: str, session_id: str, payload: dict, source_ref, revision: str,
                        proposal_msg_count: int) -> tuple[dict, dict]:
    """The approval record and its confirmed engine selection for `payload` (engineer_payload), made exactly as the
    intake's submit_requirements makes them, so the approval authority verifies and dispatches it unchanged."""
    from meshpipeline.agents.intake import admission_token as at
    from meshpipeline.agents.intake import engine_selection as es
    sel = es.select_from_structured_input(payload["mesh_engine"], session_id=str(session_id), owner_id=str(owner_id),
                                          revision=str(revision))
    canon = at.canonical_payload(payload["mesh_engine"], payload["purpose"], payload["input_kind"],
                                 payload["dimensionality"], payload["patches"], payload["engine_params"])
    intent = at.approved_intent_canonical(
        engine=payload["mesh_engine"], purpose=payload["purpose"], input_kind=payload["input_kind"],
        dimensionality=payload["dimensionality"], patches=payload["patches"], engine_params=payload["engine_params"],
        requested_mesh_fidelity=payload["mesh_fidelity"], requested_extents=payload.get("requested_extents"),
        reference_length_m=payload.get("reference_length_m"), flow_axis=payload.get("flow_axis"),
        requirements_strict=bool(payload.get("requirements_strict") or False),
        request_txt=payload["request_txt"], source_ref=source_ref)
    snap = create(owner_id=str(owner_id), session_id=str(session_id), selection_id=sel["id"], token_id="engineer",  # noqa: S106 - a label, not a secret
                  canonical=canon, fingerprint=at.fingerprint(canon), intent_canonical=intent,
                  intent_fingerprint=at.fingerprint(intent), payload=dict(payload), summary=at.CONFIRM_REQUIREMENTS_ASK,
                  proposal_revision=str(revision), proposal_msg_count=int(proposal_msg_count))
    return snap, sel


def is_live(approval: dict | None) -> bool:
    if not approval:
        return False
    return approval.get("status") == AWAITING and time.time() <= approval.get("expires_at", 0)


def verify(approval: dict | None, *, owner_id: str, session_id: str, selection: dict | None,
           user_msg_count: int) -> tuple[bool, str]:
    from meshpipeline.agents.intake import engine_selection as es

    if not approval:
        return False, "there is nothing awaiting your approval"
    if approval.get("status") == DISPATCHED:
        return False, "that configuration has already been dispatched"
    if approval.get("status") != AWAITING:
        return False, "that configuration is no longer awaiting approval"
    if approval.get("owner") != owner_id or approval.get("session") != session_id:
        return False, "that configuration belongs to a different session or owner"
    if time.time() > approval.get("expires_at", 0):
        return False, "that summary has expired - I will re-check and show you a fresh one"
    if es.state_of(selection) != es.CONFIRMED or not selection:
        return False, "the engine selection behind that summary is no longer confirmed"
    if approval.get("selection_id") != selection.get("id"):
        return False, "the engine changed after that summary was shown"
    # The approval survives EXACTLY the expected confirmation message and nothing later.
    if int(user_msg_count) != int(approval.get("expected_confirmation_msg_count", -1)):
        return False, ("that summary is stale - you have said something else since, so I will "
                       "re-check and show you a fresh one")
    return True, ""


def defer(approval: dict | None) -> dict | None:
    if not approval:
        return None
    return {**approval,
            "expected_confirmation_msg_count": int(approval.get("expected_confirmation_msg_count", 0)) + 1,
            "deferred_count": int(approval.get("deferred_count", 0)) + 1}


def invalidate(approval: dict | None, reason: str) -> dict | None:
    if not approval:
        return None
    return {**approval, "status": INVALIDATED, "invalidated_reason": reason,
            "invalidated_at": time.time()}


#: THE PART CHECK WAS OPENED AGAIN AFTER THIS PLAN (another analysis, or the openings marked again): the plan is kept as
#: the record of what was approved, and nothing offers it, starts it or answers from it again. The next plan is a new
#: snapshot (create) without the mark.
PART_REOPENED = "part_reopened"


def part_reopened(approval: dict | None) -> dict | None:
    return {**approval, PART_REOPENED: True} if (approval or {}).get("payload") else approval


#: The reason message.py writes when the user's answer to a summary was read as a change.
_ANSWERED_WITH = "user replied with a "


def revivable(approval: dict | None, *, user_msg_count: int) -> bool:
    """Whether the summary THIS turn's message withdrew may stand again: it was withdrawn because
    the user's answer read as a change (not because a gate refused it, or it expired), and that
    answer was exactly the message the summary waited for. The caller decides only when the turn
    then changed nothing (agents/intake/agent.py: no new submission)."""
    if not approval or approval.get("status") != INVALIDATED:
        return False
    if not str(approval.get("invalidated_reason") or "").startswith(_ANSWERED_WITH):
        return False
    if time.time() > float(approval.get("expires_at", 0) or 0):
        return False
    return int(approval.get("expected_confirmation_msg_count", -1)) == int(user_msg_count)


def revive(approval: dict, *, user_msg_count: int) -> dict:
    """A WITHDRAWN SUMMARY STANDS AGAIN when the message that withdrew it changed nothing: the
    intake answered a question and submitted nothing new, so the summary on the card is still the
    one the user is looking at, and their next message - a plain yes - lands on it. Without this,
    a question the classifier read as a change cost the summary, and the user's yes was answered
    with the same summary and the same question a second time (dry run, 2 Nov, the stud punch)."""
    out = {k: v for k, v in approval.items() if k not in ("invalidated_reason", "invalidated_at")}
    out.update(status=AWAITING, expected_confirmation_msg_count=int(user_msg_count) + 1,
               revived_count=int(approval.get("revived_count", 0) or 0) + 1)
    return out


def rearm(approval: dict, *, user_msg_count: int) -> dict:
    """THE PLAN OFFERED AGAIN, as it stands: a fresh awaiting snapshot of the same approved submission - a new id, a
    new expiry, answerable by the user's next message - with no trace of a run (a snapshot that dispatched a run
    that never started, or that expired unanswered). The approval authority verifies it like any other."""
    now = time.time()
    out = {k: v for k, v in approval.items()
           if k not in ("job_id", "invalidated_reason", "invalidated_at", "dispatched_at", "approved_at")}
    out.update(id=uuid.uuid4().hex, status=AWAITING, created_at=now, expires_at=now + APPROVAL_TTL_S,
               expected_confirmation_msg_count=int(user_msg_count) + 1,
               rearmed_count=int(approval.get("rearmed_count", 0) or 0) + 1)
    return out


#: The fields a summary's change is read from, in the words a user knows them by.
_CHANGE_LABELS = (("mesh_engine", "engine"), ("purpose", "purpose"), ("input_kind", "input"),
                  ("dimensionality", "dimensions"), ("mesh_fidelity", "detail level"),
                  ("requested_extents", "domain size"), ("reference_length_m", "reference length"),
                  ("flow_axis", "flow direction"))


def _shown(value) -> str:
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, (list, tuple)):
        return ", ".join(_shown(v) for v in value) or "none"
    if isinstance(value, dict):
        return ", ".join(f"{k.replace('_', ' ')} {_shown(v)}" for k, v in sorted(value.items())) or "none"
    return "none" if value in (None, "") else str(value)


def _patch_roles(payload: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in payload.get("patches") or ():
        if isinstance(p, dict) and str(p.get("name") or "").strip():
            out[str(p["name"]).strip()] = str(p.get("role") or p.get("type") or "").strip()
    return out


def changes_between(before: dict | None, after: dict | None, *, limit: int = 6) -> list[str]:
    """WHAT A NEW SUMMARY CHANGED against the one it replaces, in plain words ("layers: 3 -> 5",
    "outlet added"), so a summary redone after the user's correction says what it took from their
    words - not the same lines again with no sign anything was heard (dry run, 2 Nov: the exhaust
    header's "No, use 5 layers; only 63 mm outlet" was answered with the identical text). The
    request's own wording is counted only when nothing else changed. [] when nothing did."""
    a, b = dict(before or {}), dict(after or {})
    out: list[str] = []
    pa, pb = dict(a.get("engine_params") or {}), dict(b.get("engine_params") or {})
    switched = a.get("mesh_engine") != b.get("mesh_engine")
    for key in sorted(set(pa) | set(pb)):
        if switched and key not in pb:
            # a setting only the old engine has is not "turned off" by a switch ("wall layers: on -> none" when
            # VMTK's own wall_layers switch went with VMTK; the new engine's layers are its own - round 4)
            continue
        if pa.get(key) != pb.get(key):
            out.append(f"{key.replace('_', ' ')}: {_shown(pa.get(key))} -> {_shown(pb.get(key))}")
    for key, label in _CHANGE_LABELS:
        if a.get(key) != b.get(key) and (a.get(key) or b.get(key)):
            out.append(f"{label}: {_shown(a.get(key))} -> {_shown(b.get(key))}")
    ra, rb = _patch_roles(a), _patch_roles(b)
    out.extend(f"{n} added" + (f" ({rb[n]})" if rb[n] else "") for n in rb if n not in ra)
    out.extend(f"{n} removed" for n in ra if n not in rb)
    out.extend(f"{n}: {ra[n] or 'no role'} -> {rb[n] or 'no role'}" for n in ra
               if n in rb and ra[n] != rb[n])
    if not out and (str(a.get("request_txt") or "").strip() != str(b.get("request_txt") or "").strip()):
        out.append("the written requirements")
    return out[:limit] + ([f"and {len(out) - limit} more"] if len(out) > limit else [])


def changed_line(changes: list[str], *, since_run: bool = False) -> str:
    """The one line above the question on a redone summary: what changed, or '' for none."""
    if not changes:
        return ""
    return f"Changed from the {'last run' if since_run else 'last summary'}: {'; '.join(changes)}."


def builder_payload(approval: dict) -> dict:
    return dict(approval.get("payload") or {})


# #
# THE APPROVAL TRANSACTION - turning a live approval snapshot into a dispatched run.
# Extracted from api/v1/chat.py::_confirm_pending_approval, where ~263 lines of application
# transaction sat inside an HTTP route: the row lock, the compare-and-set on the approval snapshot,
# quota admission, job creation, source and unit resolution, the retention check, the state
# transition, the builder handoff and two fingerprint bindings.
# This module already owned the approval LIFECYCLE (classify/create/verify/defer/invalidate); it now
# owns the transaction that lifecycle exists to gate. There is deliberately no application/approval.py:
# a second approval authority is what the audit refused.
# NOTHING HERE IMPORTS FASTAPI. Outcomes are typed values; mapping them to status codes and response
# bodies is the route's job and only the route's.
# ORDERING, unchanged and load-bearing:
#   lock the session row -> CAS the snapshot -> quotas -> create the job -> resolve source + unit ->
#   REFUSE A PURGED SOURCE -> link -> mark dispatched -> disarm consent -> COMMIT -> bind -> dispatch
# The purge check precedes every object-store read and the whole dispatch, so no run is created for
# bytes that no longer exist.
# #

from dataclasses import dataclass  # noqa: E402


class ConfirmStatus(str, enum.Enum):

    dispatched = "dispatched"              # a new run was created and handed off
    already_running = "already_running"    # idempotent: this session already has a job
    already_dispatched = "already_dispatched"
    refused = "refused"                    # the snapshot no longer verifies (user-recoverable)
    no_geometry = "no_geometry"
    no_confirmed_unit = "no_confirmed_unit"
    source_expired = "source_expired"      # retention purge - the bytes are gone
    quota_exceeded = "quota_exceeded"
    inconsistent = "inconsistent"          # payload/approval binding failed - internal defect
    dispatch_failed = "dispatch_failed"    # the job exists but nothing is running


@dataclass(frozen=True)
class ConfirmOutcome:

    status: ConfirmStatus
    message: str = ""
    job_id: uuid.UUID | None = None
    filename: str = ""
    #: True only when this call is what created and dispatched the run.
    dispatched: bool = False

    @property
    def ok(self) -> bool:
        return self.status in (ConfirmStatus.dispatched, ConfirmStatus.already_running,
                               ConfirmStatus.already_dispatched)


class ApprovalTransactionError(RuntimeError):

    def __init__(self, outcome: ConfirmOutcome) -> None:
        super().__init__(outcome.message or outcome.status.value)
        self.outcome = outcome


def _already_running(job_id) -> ConfirmOutcome:
    return ConfirmOutcome(
        ConfirmStatus.already_running,
        f"Mesh generation is already running for this session. Job ID: {job_id}",
        job_id=job_id)


#: the dispatched approval's key for the plan card as approved
APPROVED_CARD = "card"
#: what the approved plan card keeps of the brief: what it draws, never the requirements' prose or the notes' reading
_CARD_DROPS =("requirements_text", "review_brief_text", "part_matches", "user_notes", "proceed_ask")


def approved_card(session) -> dict | None:
    """THE PLAN CARD AS IT WAS APPROVED, kept with the dispatched approval: the session's own card cannot be built once
    the run starts (request_txt is cleared below), and a reopened run still shows it in the conversation, under the plan
    line, where it stood (owner, 2026-12-01: "everything that was in the chat must stay in the chat"). None when no card
    can be built; never fails an approval."""
    try:
        from meshpipeline.application.intake_brief import build_brief
        brief = build_brief(session)
    except Exception:  # noqa: BLE001 - a card is a picture of the plan; the run never waits on it
        return None
    if not brief:
        return None
    card = {k: v for k, v in brief.items() if k not in _CARD_DROPS}
    from meshpipeline.agents.intake import flow as _flow
    card["plan_line"] = _flow.plan_line(getattr(session, "messages", None) or (),
                                        {"repair_goal": card.get("repair_goal") or ""})
    return card


def dispatched_card(gate) -> dict | None:
    """The plan card the session's last run was approved with, naming that run (`job_id`); None when there is none."""
    approval = gate.get("approval") if isinstance(gate, dict) else None
    if not isinstance(approval, dict) or approval.get("status") != DISPATCHED:
        return None
    card = approval.get(APPROVED_CARD)
    return {**card, "job_id": str(approval.get("job_id") or "")} if isinstance(card, dict) and card else None


async def _open_transaction(db, *, session, session_repo, owner_id: str, session_id,
                            source_ref_for_session, interpretation_ref_for_session,
                            source_repo, job_service, job_repo, logger,
                            organization_id: str = "", card: dict | None = None):
    # Lock the session row for the whole create+link transaction. A concurrent consent
    # blocks here until we commit (with job_id set), then sees the link and returns the
    # no-re-dispatch outcome - so two rapid "yes" messages cannot both create a paid job.
    locked = await session_repo.get_for_update(db, session_id)
    if locked is not None and locked.job_id:
        await db.commit()
        logger.info("approval: session %s already linked to job %s (locked check) - idempotent "
                    "no-op", session_id, locked.job_id)
        raise ApprovalTransactionError(_already_running(locked.job_id))

    # COMPARE-AND-SET, under the lock: only a snapshot still `awaiting_confirmation`, still bound to
    # this owner/session/selection, unexpired, and answered by exactly the expected message may
    # proceed. The loser of a race arrives here after the winner committed a linked job.
    gate = dict(getattr(locked, "intake_gate", None) or {})
    snapshot_in, selection = gate.get("approval"), gate.get("selection")
    if (snapshot_in or {}).get("status") == DISPATCHED:
        await db.commit()
        raise ApprovalTransactionError(ConfirmOutcome(
            ConfirmStatus.already_dispatched, "That configuration has already been dispatched.",
            job_id=(snapshot_in or {}).get("job_id")))

    user_msgs = len([m for m in (getattr(locked, "messages", None) or [])
                     if isinstance(m, dict) and m.get("role") == "user"])
    ok, why = verify(snapshot_in, owner_id=owner_id, session_id=str(session_id),
                     selection=selection, user_msg_count=user_msgs)
    if not ok:
        gate["approval"] = invalidate(snapshot_in, why)
        await session_repo.set_intake_gate(db, session_id, gate)
        refusal = (f"I did not start anything: {why}. Tell me what you would like to do and I "
                   "will re-check it and show you a fresh summary.")
        # The refusal is a turn of the conversation. Only the response carried it before, so the
        # history read served the user's "yes" with nothing after it, and the next turn's model
        # saw a "yes" it had never answered.
        await session_repo.append_message(db, session_id, "assistant", refusal)
        await db.commit()
        logger.warning("approval: refused - %s - session=%s", why, session_id)
        raise ApprovalTransactionError(ConfirmOutcome(ConfirmStatus.refused, refusal))

    snapshot: dict = dict(snapshot_in or {})          # verified live above
    try:
        # WHAT THE TENANT CAN PAY FOR, then how many it may run. The gate answers with the plan the
        # organisation is billed on, and that plan is what the quota counts against - a console
        # caller's credential names no plan of its own, so without this a subscriber was held to
        # the free limits they paid to leave. An OutOfCredits is a ValueError and lands in the
        # same `quota_exceeded` answer, in the conversation, before anything is created.
        from meshpipeline.application import spend_gate
        plan = await spend_gate.admit(db, owner_id=owner_id, organization_id=organization_id)
        await job_service.check_quotas(db, owner_id, plan=plan)
    except ValueError as exc:
        # THE USER SAID YES AND NOTHING CAN RUN. Their "yes" is already in the transcript, so the
        # summary must expect the NEXT message: without this, the same "yes" after the quota
        # frees (or credits are added) was refused as stale, forever. And the reason is a turn
        # of the conversation - only the response carried it before, so the history showed the
        # "yes" answered by nothing.
        await _refuse_in_the_conversation(
            db, session_repo, session_id, gate, snapshot, ConfirmStatus.quota_exceeded, str(exc),
            logger=logger, cause=exc)

    # THE SESSION'S GEOMETRY, before anything is created. The job inherits the SESSION's source,
    # resolved inside this transaction and scoped to the owner, so a session naming another
    # tenant's upload never links. No directory is renamed: the durable copy is the stored object.
    source_ref = await source_ref_for_session(db, session, owner_id)
    if source_ref is None:
        await _refuse_in_the_conversation(
            db, session_repo, session_id, gate, snapshot, ConfirmStatus.no_geometry,
            "No geometry is associated with this session. Upload a file first.", logger=logger)
    # The scale travels with the bytes, resolved in the SAME transaction and scoped to the same
    # owner. A source whose unit was never confirmed cannot be meshed at all - the size would have
    # to be assumed - so it is refused here, in the conversation, not as an opaque failure later.
    interp_ref = await interpretation_ref_for_session(db, session, owner_id)
    if interp_ref is None:
        await _refuse_in_the_conversation(
            db, session_repo, session_id, gate, snapshot, ConfirmStatus.no_confirmed_unit,
            "This geometry has no confirmed unit yet, so its physical size is unknown. Confirm "
            "what the file's units represent, then try again.", logger=logger)
    # RETENTION EXPIRY is answered HERE, before any object-store read and before dispatch: the user
    # is in the conversation right now and can act on it, and no job should run for bytes that no
    # longer exist.
    row = await source_repo.get_for_owner(db, uuid.UUID(source_ref.source_id), owner_id)
    if row is not None and getattr(row, "purged_at", None) is not None:
        await _refuse_in_the_conversation(
            db, session_repo, session_id, gate, snapshot, ConfirmStatus.source_expired,
            "This geometry was removed after its retention period. Upload the file again to "
            "start a new run.", logger=logger)

    # STAMPED WITH BOTH. The organisation is not optional decoration here: every later read of
    # this job - status polling, the WS ticket, dispute, /surface - scopes on organization_id for
    # any principal that has one, and `NULL = <uuid>` is NULL. A job created without it is
    # invisible to the very person who just approved it, forever.
    job = await job_repo.create(db, owner_id=owner_id, organization_id=organization_id)

    job.geometry_source_id = uuid.UUID(source_ref.source_id)
    job.geometry_interpretation_id = uuid.UUID(interp_ref.interpretation_id)
    await session_repo.link_job(db, session_id, job.id)
    # awaiting_confirmation -> dispatched, in the SAME transaction as the job link, so the two can
    # never disagree and no second confirmation can re-enter this path.
    gate["approval"] = {**snapshot, "status": DISPATCHED,
                        "job_id": str(job.id), "dispatched_at": time.time(),
                        **({APPROVED_CARD: card} if card else {})}
    await session_repo.set_intake_gate(db, session_id, gate)
    # Disarm consent: clear request_txt so a later affirmative message is not re-classified as
    # consent for an already-started job.
    await session_repo.set_request_txt(db, session_id, "")
    await db.commit()
    return job.id, snapshot, source_ref, interp_ref


#: The dispatched record of who chose the approved engine (pipeline/state_factory.engine_provenance
#: reads it). It rides the intake events because that channel already reaches every run, old or
#: new worker alike, and it holds no user content: an engine key and one of two provenance words.
ENGINE_PROVENANCE_EVENT = "engine_provenance"


def engine_provenance_event(approved: dict) -> dict:
    return {"type": ENGINE_PROVENANCE_EVENT,
            "payload": {"mesh_engine": str(approved.get("mesh_engine") or "").strip().lower(),
                        "engine_source": str(approved.get("engine_source") or "").strip().lower()}}


def _build_dispatch_payload(*, job_id, owner_id: str, session_id, session, snapshot: dict,
                            source_ref, interp_ref, meshing_standard: dict | None = None,
                            repair_goal: dict | None = None) -> dict:
    from meshpipeline.application.approved_patch_contract import ApprovedPatchContract
    from meshpipeline.application.dispatch_contract import build as build_dispatch
    from meshpipeline.contracts.user_notes import merge as _merge_notes

    approved = builder_payload(snapshot)
    intent = snapshot.get("intent_canonical", {}) or {}
    # THE USER'S OWN NOTES, verbatim: the ones captured with the approved submission and every one
    # on the session since (the console's notes box under the summary). Carried only when there
    # are some, so a run without notes dispatches exactly the payload it always did.
    notes = _merge_notes(approved.get("user_notes"), getattr(session, "user_notes", None))
    # THE TEAM'S MESHING STANDARD (engines/meshing_standard), as it stands at approval. Carried only when the
    # organisation has one, so a run without it dispatches exactly the payload it always did (STD-3).
    extra = {**({"user_notes": notes} if notes else {}),
             **({"meshing_standard": dict(meshing_standard)} if meshing_standard else {}),
             # THE CUSTOMER'S REPAIR CHOICE (CRS v5 beta, Decision 1): carried only when it is not
             # the default "Repair + mesh" or carries the review bypass, so a run without one
             # dispatches exactly the payload it always did
             **({"repair_goal": dict(repair_goal)} if repair_goal else {})}
    return build_dispatch(**extra, **{
        "job_id": str(job_id),
        "geometry_source": source_ref.to_payload(),
        "geometry_interpretation": interp_ref.to_payload(),
        "owner_id": owner_id,
        "session_id": str(session_id),
        "request_txt": approved.get("request_txt", ""),
        "review_brief_txt": approved.get("review_brief_txt", ""),
        "intake_patches": list(approved.get("patches") or []),
        "dimensionality": approved.get("dimensionality", ""),
        "purpose": approved.get("purpose", ""),
        "input_kind": approved.get("input_kind", ""),
        # The mesh-detail preference EXACTLY as approved - replayed from the approval record, never
        # re-derived from prose and never read off a session column a later turn may have moved.
        "requested_mesh_fidelity": intent.get("requested_mesh_fidelity"),
        "effective_mesh_fidelity": intent.get("effective_mesh_fidelity", ""),
        "mesh_fidelity_source": intent.get("mesh_fidelity_source", ""),
        "fidelity_policy_version": intent.get("fidelity_policy_version", ""),
        "mesh_engine": approved.get("mesh_engine", ""),
        "domain": approved.get("domain", ""),
        "engine_params": dict(approved.get("engine_params") or {}),
        # the buffered intake records, then WHO CHOSE THE ENGINE, from the approval itself: the
        # run's fallback ladder may move only an engine the user did not name, and the training
        # records above are not buffered at all when data collection is off
        "intake_events": list(session.llm_metadata or []) + [engine_provenance_event(approved)],
        "approved_snapshot_id": str(snapshot.get("id")),
        # THE typed, fingerprinted approved patch contract - built ONCE from the approved snapshot's
        # own declared patches, so the EXACT boundary set is verifiable at reconstruction and at
        # graph admission, before the builder.
        "approved_patch_contract": ApprovedPatchContract.build(
            approved.get("patches") or []).to_dict(),
        # the COMPLETE approved-intent fingerprint from the DURABLE approval record.
        "approved_intent_fingerprint": snapshot.get("intent_fingerprint") or "",
        # THE TYPED DOMAIN REQUEST the gate measures against. A pre-v5 approval carries no
        # strictness bit and predates near-miss delivery entirely - it executes as STRICT, so
        # a later default can never relax an approval's blocking contract.
        "requested_extents": approved.get("requested_extents"),
        "reference_length_m": approved.get("reference_length_m"),
        "flow_axis": approved.get("flow_axis"),
        "requirements_strict": (
            bool(approved.get("requirements_strict"))
            if int((intent or {}).get("schema_version") or 0) >= 5 else True),
    })


_INCONSISTENT = ("Internal consistency error: the approved configuration and the run payload do "
                 "not match. Nothing was started.")


def assert_payload_matches_approval(payload: dict, snapshot: dict, source_ref, *, logger) -> None:
    from meshpipeline.agents.intake import admission_token as at

    snapshot_id = str(snapshot.get("id"))
    builder_canonical = at.canonical_payload(
        payload["mesh_engine"], payload["purpose"], payload["input_kind"],
        payload["dimensionality"], payload["intake_patches"], payload["engine_params"])
    if at.fingerprint(builder_canonical) != snapshot.get("fingerprint"):
        logger.error("approval: builder payload does not match the approved snapshot %s - "
                     "refusing to dispatch", snapshot_id)
        raise ApprovalTransactionError(ConfirmOutcome(ConfirmStatus.inconsistent, _INCONSISTENT))

    stored_intent = snapshot.get("intent_canonical") or {}
    stored_fp = snapshot.get("intent_fingerprint") or ""
    if not stored_fp:
        logger.error("approval: approval snapshot %s carries no complete approved-intent "
                     "fingerprint - refusing to dispatch", snapshot_id)
        raise ApprovalTransactionError(ConfirmOutcome(
            ConfirmStatus.inconsistent,
            "Internal consistency error: the approved configuration is incomplete. Nothing was "
            "started."))
    run_intent = at.approved_intent_canonical(
        engine=payload["mesh_engine"], purpose=payload["purpose"],
        input_kind=payload["input_kind"], dimensionality=payload["dimensionality"],
        patches=payload["intake_patches"], engine_params=payload["engine_params"],
        requested_mesh_fidelity=payload["requested_mesh_fidelity"],
        effective_mesh_fidelity=payload["effective_mesh_fidelity"],
        mesh_fidelity_source=payload["mesh_fidelity_source"],
        fidelity_policy_version=payload["fidelity_policy_version"],
        requested_extents=payload.get("requested_extents"),
        reference_length_m=payload.get("reference_length_m"),
        flow_axis=payload.get("flow_axis"),
        requirements_strict=bool(payload.get("requirements_strict") or False),
        request_txt=payload["request_txt"], source_ref=source_ref)
    if at.fingerprint(run_intent) != stored_fp:
        drifted = sorted(k for k in set(run_intent) | set(stored_intent)
                         if run_intent.get(k) != stored_intent.get(k))
        logger.error("approval: the run's complete approved intent does not match the DURABLE "
                     "approval record %s - drifted field(s): %s - refusing to dispatch",
                     snapshot_id, drifted)
        raise ApprovalTransactionError(ConfirmOutcome(ConfirmStatus.inconsistent, _INCONSISTENT))


async def _refuse_in_the_conversation(db, session_repo, session_id, gate: dict, snapshot: dict,
                                      status: ConfirmStatus, reason: str, *, logger,
                                      cause: BaseException | None = None) -> None:
    """A refusal BEFORE any job exists, answered as a turn of the conversation.

    The user's "yes" is already in the transcript (accept() committed it), so the snapshot must
    expect the NEXT message: without the deferral the same "yes" after the cause was fixed - a
    quota that freed, credits added, a unit confirmed, a file re-uploaded - was refused as
    "stale", forever. And the reason is written as the assistant's line: the response alone
    carried it before, so the history showed the "yes" answered by nothing. Nothing else in the
    transaction has been written yet, so committing here commits only the gate and the line.
    """
    gate["approval"] = defer(snapshot)
    await session_repo.set_intake_gate(db, session_id, gate)
    await session_repo.append_message(db, session_id, "assistant", reason)
    await db.commit()
    # the session id is logged by the message path that led here; only the reason class goes out
    logger.warning("approval: refused before dispatch (%s)", status.value)
    raise ApprovalTransactionError(ConfirmOutcome(status, reason)) from cause


async def _meshing_standard(sessions, organization_id: str, *, logger) -> dict | None:
    """The organisation's meshing standard as the run is dispatched with it (engines/meshing_standard.snapshot),
    or None: no organisation, no standard, or one that could not be read (logged; the run goes as it would
    without one - the approval never fails over a setting)."""
    if not organization_id:
        return None
    try:
        from meshpipeline.application import meshing_standard_service

        async with sessions() as db:
            return await meshing_standard_service.for_dispatch(db, organization_id=organization_id)
    except Exception as exc:  # noqa: BLE001 - a setting never fails an approval
        logger.warning("approval: the meshing standard could not be read (%s) - dispatched without it",
                       type(exc).__name__)
        return None


def repair_goal_for(approved: dict, confirmed: dict, *, bypass_allowed: bool, chosen: str | None = None) -> dict:
    """The repair choice a run is dispatched with, or {} for the default ("Repair + mesh").

    THE CHAT HAS THE LAST WORD ON THE CHOICE: the intake carries the form's choice into its
    submission, and a later "just fix my STEP" / "mesh only" in the conversation changes it there
    (`repair_goal` on the approved payload). THE CARD HAS THE VERY LAST WORD: `chosen`, the repair choice its
    Proceed sent ("off" or "meshing"), wins over both. The review BYPASS is the form's only - a permission is
    never inferred from prose - and it is carried only when the organisation allows it."""
    from meshpipeline.pipeline.repair_goal import CHOICE_MESHING, CHOICE_OFF, CHOICE_STANDALONE, CHOICES, DEFAULT_CHOICE
    said = str(approved.get("repair_goal") or "").strip().lower()
    goal = said if said in CHOICES else str(confirmed.get("goal") or DEFAULT_CHOICE)
    if chosen in CHOICES:
        # THE CARD HAS THE LAST WORD (18 Dec): its Proceed sends the repair choice it shows ("off" or "meshing"), and
        # neither the form's older choice nor the plan's overrides it - except a "repair the CAD only" asked in the
        # chat, which the card's "repair" keeps
        goal = said if chosen == CHOICE_MESHING and said == CHOICE_STANDALONE else str(chosen)
    bypass = bool(confirmed.get("auto_accept_repairs")) and bypass_allowed and goal != CHOICE_OFF
    if goal == DEFAULT_CHOICE and not bypass:
        return {}
    return {"goal": goal, **({"auto_accept_repairs": True} if bypass else {})}


async def _repair_goal(sessions, organization_id: str, session_id, approved: dict, *,
                       logger, chosen: str | None = None) -> dict:
    """The run's repair choice (`repair_goal_for`), with the organisation's bypass permission read
    now. Never fails the approval: an unreadable confirmation or setting is the default choice
    without a bypass (review required)."""
    import asyncio

    from meshpipeline.application.geometry_confirmation import confirmed_repair_goal
    try:
        confirmed = await asyncio.to_thread(confirmed_repair_goal, str(session_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("approval: the confirmed repair choice could not be read (%s)",
                       type(exc).__name__)
        confirmed = {}
    allowed = False
    if confirmed.get("auto_accept_repairs") and organization_id:
        try:
            from meshpipeline.application import repair_settings
            async with sessions() as db:
                allowed = await repair_settings.bypass_allowed(db, organization_id=organization_id)
        except Exception as exc:  # noqa: BLE001 - a setting never fails an approval
            logger.warning("approval: the repair settings could not be read (%s) - review "
                           "required", type(exc).__name__)
    return repair_goal_for(approved, confirmed, bypass_allowed=allowed, chosen=chosen)


async def confirm_pending_approval(session, session_repo, owner_id: str, session_id, *,
                                   logger, organization_id: str = "", sessions=None,
                                   job_service=None, job_repo=None,
                                   source_repo=None, dispatch=None, card_repair: str | None = None) -> ConfirmOutcome:
    from meshpipeline.application.geometry_materializer import (
        interpretation_ref_for_session,
        source_ref_for_session,
    )
    from meshpipeline.application.job_service import JobService
    from meshpipeline.application.pipeline_run import dispatch as dispatch_pipeline
    from meshpipeline.persistence.repositories.geometry_source_repository import (
        GeometrySourceRepository,
    )
    from meshpipeline.persistence.repositories.job_repository import JobRepository
    from meshpipeline.persistence.session import get_db

    sessions = sessions or get_db
    job_service = job_service or JobService()
    job_repo = job_repo or JobRepository()
    source_repo = source_repo or GeometrySourceRepository()
    dispatch = dispatch or dispatch_pipeline

    # Fast path only; the AUTHORITATIVE check is under the row lock.
    if session.job_id:
        logger.info("approval: session %s already linked to job %s - no re-dispatch",
                    session_id, session.job_id)
        return _already_running(session.job_id)
    if not getattr(session, "geometry_source_id", None):
        return ConfirmOutcome(ConfirmStatus.no_geometry,
                              "No geometry is associated with this session. Upload a file first.")

    # the card as the user sees it now, read before the row is locked (it may read the stored check)
    card = approved_card(session)
    try:
        async with sessions() as db:
            job_id, snapshot, source_ref, interp_ref = await _open_transaction(
                db, session=session, session_repo=session_repo, owner_id=owner_id,
                session_id=session_id,
                source_ref_for_session=source_ref_for_session,
                interpretation_ref_for_session=interpretation_ref_for_session,
                source_repo=source_repo, job_service=job_service, job_repo=job_repo, logger=logger,
                organization_id=organization_id, card=card)
    except ApprovalTransactionError:
        raise
    except Exception as exc:
        logger.error("approval: failed to create job: %s", exc)
        raise ApprovalTransactionError(ConfirmOutcome(
            ConfirmStatus.dispatch_failed, "Failed to create simulation job")) from exc

    try:
        standard = await _meshing_standard(sessions, organization_id, logger=logger)
        repair_goal = await _repair_goal(sessions, organization_id, session_id,
                                         builder_payload(snapshot), logger=logger, chosen=card_repair)
        payload = _build_dispatch_payload(
            job_id=job_id, owner_id=owner_id, session_id=session_id, session=session,
            snapshot=snapshot, source_ref=source_ref, interp_ref=interp_ref,
            meshing_standard=standard, repair_goal=repair_goal)
        assert_payload_matches_approval(payload, snapshot, source_ref, logger=logger)
        # Persist the run snapshot on the job record, then launch the configured backend
        # (celery locally; a one-shot hosted pipeline job). Reconstructable from the job id alone.
        async with sessions() as db:
            await dispatch(db, str(job_id), payload)
        logger.info("approval: dispatched job_id=%s snapshot=%s intake_events=%d",
                    job_id, snapshot.get("id"), len(session.llm_metadata or []))
    except ApprovalTransactionError:
        raise
    except Exception as exc:
        # The job row already exists, so silence would leave it looking launched forever. Record the
        # launch failure durably (compare-and-set, so a terminal result is never overwritten) and
        # tell the user the truth: nothing is running.
        logger.error("approval: failed to enqueue task: %s", exc)
        try:
            async with sessions() as db2:
                await job_repo.mark_launch_failed(db2, job_id, f"{type(exc).__name__}: {exc}"[:2000])
        except Exception as rec_exc:               # noqa: BLE001 - never mask the original failure
            logger.error("approval: could not record launch failure: %s", rec_exc)
        raise ApprovalTransactionError(ConfirmOutcome(
            ConfirmStatus.dispatch_failed,
            "Could not start mesh generation - the run was not launched and nothing is running. "
            "Your approved configuration was kept: say \"run it again\" in this chat and I will "
            "set it up for a fresh approval.", job_id=job_id)) from exc

    # ACCEPTED FOR ASYNCHRONOUS LAUNCH - not "started by the worker", which this request cannot
    # know. The distinction matters: the old wording claimed execution had begun even when the
    # worker later refused the payload.
    return ConfirmOutcome(
        ConfirmStatus.dispatched, accepted_line(source_ref.original_filename, job_id, repair_goal),
        job_id=job_id, filename=source_ref.original_filename, dispatched=True)


#: What a "Repair CAD only" run says when it is accepted (CRS v5 beta, plain words): what we will do
#: and what the customer gets - never "mesh generation", which this run does not do.
REPAIR_ONLY_ACCEPTED = "We'll repair your CAD and give you a fixed STEP file."


def accepted_line(filename: str, job_id, repair_goal: dict | None) -> str:
    """The line a dispatched run is answered with, in plain words: the repair's own for "Repair CAD only", else the
    mesh's. No job id (19 Dec: "accepted and queued ... Job ID: 0aa9..." is the machine talking) - the run's id rides
    on the answer's job_id field, and the run's box names the run."""
    if (repair_goal or {}).get("goal") == "standalone":
        return f"{REPAIR_ONLY_ACCEPTED} File: {filename}."
    return f"Started the mesh of {filename}."
