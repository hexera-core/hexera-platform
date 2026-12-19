# Responsibility: THE CARD'S PROCEED (Areen, 18 Dec: "The chat will never go on to mesh unless u click the
#   approve/proceed button"): the live card as the page draws it, what it still lacks before it can be approved, and
#   the one press that starts exactly what it says - a single mesh, a family, a study, a version, a change to a delivered
#   mesh.
# Owns: keeping the plan card in step with the plan on every route, the reasons a card cannot be approved yet, the press
#   (one revision, once, under the session's row lock) and what is said of it in the chat.
# Boundaries: it starts nothing by itself: each kind goes through its own service (agents/intake/approval for a plan,
#   study_lead for a study, version_service for a family or a version, the change path for a change), inside
#   contracts/start_gate's grant, which nothing else opens for a card. No HTTP here (api/v1/chat_card.py), and no reading
#   of words.
# Collaborates with: application/card_rule.py (the record), contracts/start_gate.py, agents/intake/message.py (the
#   plan armed for the press; the conversation), api/v1/chat_card.py and api/v1/chat.py.
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from meshpipeline.application import card_rule as CR
from meshpipeline.contracts import start_gate as GATE

logger = logging.getLogger(__name__)

#: WHAT A CARD STILL LACKS, in the page's words (one at a time)
RUN_GOING = "This part's mesh is still being made. Proceed opens when it ends."
STUDY_GOING = "The study “{name}” is still building. Proceed opens when it ends."
OPUS_ANSWERING = "Opus is still reading your last message. The card may change."
#: flow through a part before the plan step: the run needs the openings (and what the file is) the user confirmed
OPENINGS_FIRST = "Mark where the flow goes in and out on the part first. Proceed opens when the openings are confirmed."
UNIT_FIRST = "Say what unit the file is in first (mm, cm, m or inches)."
#: why a press was refused, in plain words; the card as it is now goes with each
OLD_CARD = "The card has changed since. This is the plan now: check it, then press Proceed."
NO_CARD = "There is no plan to start yet. Say what you want to mesh and Opus will put it on a card."
STILL_STARTING = "It is starting. Give it a moment."
NOT_STARTED = "It did not start: {why}. Nothing is running. Press Proceed to try again."
#: Proceed is off while the part is still being read
READING_FIRST = "The part is still being read. Proceed opens when it is done."
#: why the repair choice was not changed, in plain words
REPAIR_FIXED = "This card's repair can't be changed: {why}"
#: THE PART CHECK'S FINDINGS THAT SUGGEST REPAIRING FIRST (the clean check's error codes, cad/edge_health), in words
_REPAIR_HINTS = (({"open_shell", "open_boundary"}, "open edges"), ({"loose_tolerance"}, "gaps"),
                 ({"bodies_overlap", "self_intersection"}, "overlapping bodies"))
#: how long a second press waits for the first one's start
BUSY_WAIT_S = 30.0
#: how long a press waits for a requirement typed at the plan step to be read before it starts (the run reads them too)
NOTES_WAIT_S = 12.0


class Refused(Exception):
    """The press started nothing, with the plain reason the user reads."""


@dataclass(frozen=True)
class Pressed:
    """What a press came to: `ok` with what it started, else the reason and the card as it is now."""
    ok: bool
    card: dict[str, Any] | None
    reply: str = ""
    job_id: str | None = None
    study_id: str | None = None
    change_of: str | None = None
    found: bool = True


@dataclass(frozen=True)
class _Ask:
    session_id: uuid.UUID
    owner_id: str
    organization_id: str
    plan: str
    session_repo: Any
    db_factory: Callable[[], Any]
    send_change: Callable[..., Awaitable[Any]] | None


# ------------------------------------------------------------------------------------------------ the card as it is
def _engineer(session: Any) -> bool:
    from meshpipeline.application import engineer_chat as EC
    try:
        return bool(EC.applies(session))
    except Exception:  # noqa: BLE001 - unknown is the older route
        return False


def _plan_rows(session: Any) -> list[list[str]]:
    """The older routes' plan in a few rows (the shell route): the brief's own fields."""
    from meshpipeline.agents.intake import approval as ap
    from meshpipeline.contracts.engine_text import without_tool_names
    brief = ap.approved_card(session) or {}
    rows = [["Mesh", brief.get("mesh_as") or brief.get("label")], ["For", brief.get("purpose")],
            ["Mesher", brief.get("engine")], ["Detail", brief.get("mesh_fidelity")]]
    return [[k, without_tool_names(str(v)).replace("_", " ")] for k, v in rows if v]


def sync_plan(session: Any) -> None:
    """THE OLDER ROUTES' PLAN CARD FOLLOWS THEIR PLAN: the submission waiting for its approval is the card; a plan
    withdrawn takes its card back. (The engineer's own plan is put up as Opus writes it: engineer_chat.) Never raises."""
    from meshpipeline.agents.intake import approval as ap
    sid = str(session.id)
    try:
        a = (getattr(session, "intake_gate", None) or {}).get("approval") or {}
        row = CR.front(sid)
        if row is not None and row.get("state") == CR.STARTING \
                and time.time() - float(row.get("pressed_at") or 0.0) < CR.STARTING_S:
            return
        if not a.get("payload") or a.get("status") != ap.AWAITING or a.get(ap.PART_REOPENED):
            if row is not None and row.get("kind") == "plan" and row.get("state") in (CR.WAITING, CR.STARTING):
                CR.withdraw(sid)
            return
        notes = [str(n.get("text") or "") for n in getattr(session, "user_notes", None) or [] if isinstance(n, dict)]
        what = CR.finger(a.get("payload"), notes)
        if row is not None and row.get("last_plan") == what and (row.get("kind") != "plan"
                                                                  or row.get("state") == CR.APPROVED):
            return              # (that plan was replaced by the card in front, or its Proceed started it already)
        CR.put_up(sid, "plan", None, CR.title("plan"), rows=_plan_rows(session), what=what)
    except Exception:  # noqa: BLE001 - the card stays as it was
        logger.warning("card press: the plan's card was not brought up to date - session=%s", sid, exc_info=True)


async def _run_going(session: Any, db_factory: Callable[[], Any]) -> bool:
    if not getattr(session, "job_id", None):
        return False
    from meshpipeline.persistence.job_state import is_active
    from meshpipeline.persistence.repositories.job_repository import JobRepository
    async with db_factory() as db:
        job = await JobRepository().get_internal(db, session.job_id)
    raw = getattr(job, "status", None) if job is not None else None
    return bool(raw) and is_active(str(getattr(raw, "value", raw)))


def _openings_due(session: Any) -> bool:
    """Flow through a part on Opus's early route (engineer_chat.early_through) that the part check has not confirmed
    yet (engineer_chat.through_confirmed)."""
    from meshpipeline.application import engineer_chat as EC
    try:
        return EC.early_route(session) == EC.EARLY_CFD and EC.early_through(session) \
            and not EC.through_confirmed(session)
    except Exception:  # noqa: BLE001 - unknown holds nothing back (the press checks again)
        return False


def _opus_answering(session_id: str) -> bool:
    from meshpipeline.application import engineer_chat as EC
    row = EC.owed(session_id) or {}
    return row.get("status") == "thinking" and not EC.overdue(row)


async def missing(session: Any, row: dict[str, Any] | None, *, db_factory: Callable[[], Any]) -> str:
    """THE ONE THING THE CARD STILL LACKS before its Proceed can start it, "" when nothing. Unknown facts hold
    nothing back: the press checks again under its lock."""
    if row is None or row.get("state") == CR.APPROVED:
        return ""
    sid, kind = str(session.id), row.get("kind")
    try:
        if await asyncio.to_thread(_engineer, session) and await asyncio.to_thread(_opus_answering, sid):
            return OPUS_ANSWERING       # (what he typed last may change what is on the card, whatever its kind)
        if kind in ("plan", "study", "family"):
            # (the part is read from the upload on: what the card builds needs it read - 18 Dec)
            reading = await asyncio.to_thread(part_reading, sid)
            if reading is not None and reading["state"] == "running":
                return READING_FIRST
            if await asyncio.to_thread(_openings_due, session):
                return OPENINGS_FIRST
        if kind not in ("plan", "change"):
            return ""
        if await _run_going(session, db_factory):
            return RUN_GOING
        from meshpipeline.application import study_lead as LEAD
        going = await asyncio.to_thread(LEAD.running_study, sid)
        if going:
            return STUDY_GOING.format(name=going)
        if kind == "plan":
            from meshpipeline.agents.intake import unit_clarification as uc
            if uc.needs_confirmation(session):
                return UNIT_FIRST
    except Exception:  # noqa: BLE001
        logger.warning("card press: what the card lacks was not read - session=%s", sid, exc_info=True)
    return ""


def repair_hint(session_id: str) -> tuple[bool, str]:
    """WHETHER THE PART CHECK SUGGESTS REPAIRING FIRST: it found open edges, gaps or overlapping bodies. (False, "") when
    it found none or cannot be read. Never raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        stored = read_check(str(session_id)) or {}
        validity = ((stored.get("facts") or {}) if isinstance(stored, dict) else {}).get("validity") or {}
        codes = {str(r.get("code")) for r in validity.get("reasons") or []
                 if isinstance(r, dict) and str(r.get("severity") or "error") == "error"}
    except Exception:  # noqa: BLE001 - no suggestion
        logger.info("card press: the part check's findings were not read - session=%s", session_id, exc_info=True)
        return False, ""
    found = [words for keys, words in _REPAIR_HINTS if codes & keys]
    if not found:
        return False, ""
    said = found[0] if len(found) == 1 else ", ".join(found[:-1]) + " and " + found[-1]
    return True, f"The part check found {said}."


#: the reading marker's states (application/engineer_part, preread.json) as the page is told them
_READING_STATE = {"queued": "running", "reading": "running", "waits_check": "running", "lost": "running",
                  "done": "done", "failed": "failed"}


def _reading_marker(session_id: str) -> dict[str, Any] | None:
    """The marker the part's one reading keeps beside it (application/engineer_part: preread.json), as stored."""
    import json

    from meshpipeline.artifact_keys import engineer_chat_key
    from meshpipeline.contracts.object_storage import get_object_store
    store, key = get_object_store(), engineer_chat_key(str(session_id), "preread.json")
    if not store.exists(object_key=key):
        return None
    got = json.loads(store.get_bytes(object_key=key))
    return got if isinstance(got, dict) else None


#: how long after the reading ended the page waits for the turn it woke before it is told there is none
WAKE_WAIT_S = 30.0


def _store_json(key: str) -> dict[str, Any] | None:
    import json

    from meshpipeline.contracts.object_storage import get_object_store
    store = get_object_store()
    if not store.exists(object_key=key):
        return None
    got = json.loads(store.get_bytes(object_key=key))
    return got if isinstance(got, dict) else None


def _woken(session_id: str, m: dict[str, Any], now: float) -> tuple[bool, str | None]:
    """THE TURN THE READING'S END WOKE (engineer_part._wake_if_asked -> engineer_chat.wake_reading): (known, its key).
    Not known yet while the part was asked about during this reading and no turn is kept since it ended - for at most
    WAKE_WAIT_S; known with None when nobody asked or none came."""
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.artifact_keys import engineer_chat_key
    since = float(m.get("since") or 0.0)
    wake = _store_json(engineer_chat_key(session_id, EC.WAKE)) or {}
    if wake and float(wake.get("at") or 0.0) >= since:
        return True, (str(wake["key"]) if wake.get("key") else None)
    asked = _store_json(engineer_chat_key(session_id, "preread-asked.json")) or {}
    if not asked or asked.get("sha") != m.get("sha"):
        return True, None
    ended = since + float(m.get("seconds") or 0.0)
    return now - ended > WAKE_WAIT_S, None


def part_reading(session_id: str, *, now: float | None = None) -> dict[str, Any] | None:
    """WHERE THE PART'S READING STANDS, for the page (GET /chat/card): {"state": "running" | "done" | "failed", "why",
    "seconds", "reply_key"} - seconds since it began while it runs, how long it took once done; reply_key: the
    engineer_reply key of the turn its end woke, given in the same answer that first says done or failed and kept
    after (it stays "running" the moment until that turn is known), None with no such turn. None when no reading was
    begun (no upload yet, or nobody else can read it). Never raises."""
    try:
        m = _reading_marker(str(session_id))
    except Exception:  # noqa: BLE001 - not known now; the page asks again
        logger.info("card press: the part's reading was not looked up - session=%s", session_id, exc_info=True)
        return None
    state = _READING_STATE.get(str((m or {}).get("state") or ""))
    if state is None:
        return None
    since = float(m.get("since") or 0.0)
    now = now if now is not None else time.time()
    key = None
    if state != "running":
        try:
            known, key = _woken(str(session_id), m, now)
        except Exception:  # noqa: BLE001 - the reply shows after a reload
            logger.info("card press: the wake turn was not looked up - session=%s", session_id, exc_info=True)
            known, key = True, None
        if not known:
            state = "running"
    if state == "running":
        seconds = round(max(0.0, now - since), 1) if since else None
    else:
        seconds = round(float(m["seconds"]), 1) if isinstance(m.get("seconds"), (int, float)) else None
    return {"state": state, "why": str(m.get("why") or "") if state == "failed" else "", "seconds": seconds,
            "reply_key": key}


async def _row(session: Any) -> dict[str, Any] | None:
    if not await asyncio.to_thread(_engineer, session):
        await asyncio.to_thread(sync_plan, session)
    return await asyncio.to_thread(CR.front, str(session.id))


async def current(session: Any, *, db_factory: Callable[[], Any]) -> dict[str, Any] | None:
    """THE PART'S LIVE CARD as the page draws it at any moment (contracts/workspace.LiveCard), None with none."""
    if session is None or not getattr(session, "id", None):
        return None
    row = await _row(session)
    hint = await asyncio.to_thread(repair_hint, str(session.id)) if row is not None else (False, "")
    if row is not None and row.get("kind") == "plan":
        row = {**row, "rows": [*(row.get("rows") or []), *await asyncio.to_thread(said_rows, session, row.get("rows"))]}
    return CR.shown(row, missing=await missing(session, row, db_factory=db_factory), suggest=hint)


#: the part's unit, in words
_UNIT_WORDS = {"mm": "millimetres", "cm": "centimetres", "m": "metres", "in": "inches"}


def _norm(text: Any) -> str:
    return " ".join(str(text or "").lower().split())


def said_rows(session: Any, rows: list) -> list[list[str]]:
    """WHAT THE USER GAVE THAT THE PLAN CARD SHOWS AS WELL (18 Dec: the card is the only place the list shows): each note
    they typed, under the faces it was picked with, and the part's unit - the rows the card does not have already (a
    row of Opus's that quotes a note's words is that note). Never raises."""
    out: list[list[str]] = []
    try:
        from meshpipeline.contracts import user_notes as un
        have = [_norm(v) for _k, v in rows or [] if v]
        for n in un.clean(getattr(session, "user_notes", None) or []):
            text = str(n.get("text") or "").strip()
            if not text or n.get("source") not in (un.SOURCE_CHAT, un.SOURCE_CONSOLE) or un.system_written(text):
                continue
            if any(h and (h in _norm(text) or _norm(text) in h) for h in have):
                continue
            faces = [str(f.get("label") or f.get("name") or "") for f in n.get("faces") or [] if isinstance(f, dict)]
            label = ", ".join(dict.fromkeys(f for f in faces if f)) or "Your note"
            out.append([label[:1].upper() + label[1:], text[:200]])
        from meshpipeline.application.engineer_part import bound_unit
        unit = (bound_unit(str(session.id)) or {}).get("unit") if getattr(session, "geometry_interpretation_id", None) \
            else None
        if unit and not any(str(k).lower() == "unit" for k, _v in rows or []):
            out.append(["Unit", _UNIT_WORDS.get(str(unit), str(unit))])
    except Exception:  # noqa: BLE001 - the card's own rows stand
        logger.info("card press: the user's notes were not read for the card - session=%s", getattr(session, "id", ""),
                    exc_info=True)
    return out


async def choose_repair(session_id: uuid.UUID, owner_id: str, card_id: str, revision: int, choice: str, *,
                        organization_id: str = "", session_repo: Any, db_factory: Callable[[], Any]) -> Pressed:
    """THE CARD'S REPAIR CHOICE, from its own control: taken at once as the card's next revision (no Opus turn), on the
    revision the user saw. An older revision, a card that started, or one whose repair is text only, is refused in
    plain words with the card as it is now."""
    async def held() -> Any:
        async with db_factory() as db:
            return await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)

    session = await held()
    if session is None:
        return Pressed(False, None, found=False)
    await _row(session)
    from meshpipeline.agents.intake import message as msg
    got, row = await msg.under_session_lock(
        session_id, lambda: CR.set_repair(str(session_id), str(card_id), int(revision), str(choice)),
        session_repo=session_repo, db_factory=db_factory)
    card = await current(await held(), db_factory=db_factory)
    if got == CR.OK:
        return Pressed(True, card)
    why = {CR.NONE: NO_CARD, CR.OLD: OLD_CARD, CR.BUSY: STILL_STARTING}.get(
        got, REPAIR_FIXED.format(why=CR.REPAIR_LOCKED.get(str((row or {}).get("kind")), "").rstrip(".").lower()))
    return Pressed(False, card, reply=why)


# ------------------------------------------------------------------------------------------------------ the press
def _is(row: dict[str, Any] | None, card_id: str, revision: int) -> bool:
    return row is not None and str(row.get("id")) == str(card_id) and int(row.get("revision") or 0) == int(revision)


async def press(session_id: uuid.UUID, owner_id: str, card_id: str, revision: int, *, organization_id: str = "",
                plan: str = "", session_repo: Any, db_factory: Callable[[], Any],
                send_change: Callable[..., Awaitable[Any]] | None = None) -> Pressed:
    """THE USER PRESSED PROCEED on this card, at this revision. What the card says is started, once. An older revision
    starts nothing: the reason and the card as it is now come back. The same press again answers what it started."""
    ask = _Ask(session_id, str(owner_id), str(organization_id or ""), plan, session_repo, db_factory, send_change)

    async def held() -> Any:
        async with db_factory() as db:
            return await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)

    async def refused(why: str) -> Pressed:
        return Pressed(False, await current(await held(), db_factory=db_factory), reply=why)

    session = await held()
    if session is None:
        return Pressed(False, None, found=False)
    row = await _row(session)
    if _is(row, card_id, revision):
        lacks = await missing(session, row, db_factory=db_factory)
        if lacks:
            return await refused(lacks)
    from meshpipeline.agents.intake import message as msg
    got, row = await msg.under_session_lock(session_id, lambda: CR.claim(str(session_id), str(card_id), int(revision)),
                                            session_repo=session_repo, db_factory=db_factory)
    t0 = time.monotonic()
    while got == CR.BUSY and time.monotonic() - t0 < BUSY_WAIT_S:
        await asyncio.sleep(0.5)
        row = await asyncio.to_thread(CR.front, str(session_id))
        if row is None or row.get("state") != CR.STARTING:
            got = CR.AGAIN if _is(row, card_id, revision) and (row or {}).get("state") == CR.APPROVED else CR.OLD
    if got == CR.AGAIN:
        return _answer(row or {}, (row or {}).get("started") or {})
    if got != CR.OK or row is None:
        return await refused({CR.NONE: NO_CARD, CR.OLD: OLD_CARD}.get(got, STILL_STARTING))
    try:
        with GATE.pressed(GATE.CARD, session_id=str(session_id), card_id=str(card_id), revision=int(revision),
                          kind=str(row.get("kind")), ref=str(row.get("ref") or "")):
            what = await _STARTS[str(row.get("kind"))](ask, session, row)
    except Refused as exc:
        await asyncio.to_thread(CR.not_started, str(session_id), str(card_id))
        logger.info("card press: not started (%s) - session=%s", exc, session_id)
        return await refused(str(exc))
    except Exception as exc:  # noqa: BLE001 - said plainly: nothing runs, the card waits again
        await asyncio.to_thread(CR.not_started, str(session_id), str(card_id))
        logger.exception("card press: card %s revision %s did not start - session=%s", card_id, revision, session_id)
        # (a service's own plain refusal carries its words: the credits, the limits, a mesh no longer kept)
        why = str(getattr(exc, "detail", "") or "") or f"something went wrong on our side ({type(exc).__name__})"
        return await refused(NOT_STARTED.format(why=why.rstrip(".")))
    row = await asyncio.to_thread(CR.started, str(session_id), str(card_id), what) or row
    logger.info("card press: card %s revision %s (%s) started %s - session=%s", card_id, revision, row.get("kind"),
                {k: v for k, v in what.items() if k != "reply"}, session_id)
    return _answer(row, what)


def _answer(row: dict[str, Any], what: dict[str, Any]) -> Pressed:
    return Pressed(True, CR.shown(row), reply=str(what.get("reply") or ""), job_id=what.get("job_id"),
                   study_id=what.get("study_id"), change_of=what.get("change_of"))


async def _say(ask: _Ask, line: str, *, job_id: str = "", also: dict[str, Any] | None = None) -> None:
    """The press and what it started, kept in the conversation. What has started stands whatever happens here."""
    from meshpipeline.agents.intake import message as msg
    try:
        await msg.keep_change_request(ask.session_id, ask.owner_id, said=CR.BUTTON, reply=line, job_id=job_id, also=also,
                                      session_repo=ask.session_repo, db_factory=ask.db_factory)
    except Exception:  # noqa: BLE001
        logger.warning("card press: the press was not kept in the chat - session=%s", ask.session_id, exc_info=True)


# ------------------------------------------------------------------------------------------- what each kind starts
async def _read_notes_first(session: Any, owner_id: str) -> None:
    """A requirement typed at the plan step is read for the plan before its run starts, a few seconds at most (the run
    reads every word itself as well). Never raises."""
    from meshpipeline.agents.intake import message as msg
    from meshpipeline.application import model_spec as SPEC
    from meshpipeline.application import part_matches as PM
    try:
        if msg.typed_at_plan(session) \
                and await asyncio.to_thread(lambda: PM.before_run(session, owner_id=owner_id)) == "read":
            t0 = time.monotonic()
            while time.monotonic() - t0 < NOTES_WAIT_S:
                view = await asyncio.to_thread(lambda: PM.view(session, owner_id=owner_id))
                if not isinstance(view, dict) or view.get("status") != "reading":
                    break
                await asyncio.sleep(0.25)
    except Exception:  # noqa: BLE001 - the run reads the notes itself
        logger.warning("card press: the notes were not read first - session=%s", session.id, exc_info=True)
    # NOTE-spec2: the user's words kept for the run, which reads them into the model at its start
    got = await asyncio.to_thread(SPEC.mark_for_run, session, owner_id=owner_id)
    logger.info("card press: words for the run %s - session=%s", got or "none to read", session.id)


async def _start_plan(ask: _Ask, session: Any, row: dict[str, Any]) -> dict[str, Any]:
    from meshpipeline.agents.intake import approval as ap
    from meshpipeline.agents.intake import message as msg
    why, held = await msg.arm_for_press(ask.session_id, ask.owner_id, organization_id=ask.organization_id,
                                        session_repo=ask.session_repo, db_factory=ask.db_factory)
    if why or held is None:
        raise Refused(why or NO_CARD)
    if not await asyncio.to_thread(_engineer, held):
        # (an engineer session's words are Opus's: it read every one of them in the conversation)
        await _read_notes_first(held, ask.owner_id)
    # PROCEED SENDS WHAT THE CARD SHOWS (18 Dec): its repair choice is the run's; the form's older choice never wins
    chosen = CR.REPAIR_GOAL[CR.repair_of(row)["choice"]]
    try:
        got = await ap.confirm_pending_approval(held, ask.session_repo, ask.owner_id, ask.session_id, logger=logger,
                                                organization_id=ask.organization_id, card_repair=chosen)
    except ap.ApprovalTransactionError as exc:
        got = exc.outcome
        if got.status is ap.ConfirmStatus.dispatch_failed and got.job_id:
            logger.exception("card press: the run did not start - session=%s job=%s", ask.session_id, got.job_id)
            raise Refused(await msg.offer_again_after_failed_start(
                ask.session_id, ask.owner_id, session_repo=ask.session_repo, db_factory=ask.db_factory)) from exc
    if not got.ok or not got.job_id:
        raise Refused(got.message)
    # A CHANGE TO THE DELIVERED MESH (19 Dec: change_of came back null): the run it changes is the one the session held
    # before this press - the page holds that mesh as "being changed"
    of = str(getattr(session, "job_id", None) or "")
    changes = bool((row.get("data") or {}).get(CR.OF_DELIVERED)) and of and of != str(got.job_id)
    return {"reply": got.message, "job_id": str(got.job_id), **({"change_of": of} if changes else {})}


async def _start_study(ask: _Ask, session: Any, row: dict[str, Any]) -> dict[str, Any]:
    from meshpipeline.application import study_lead as LEAD
    try:
        got = await asyncio.to_thread(LEAD.start_first_round, str(ask.session_id), str(row.get("ref") or ""))
    except LEAD.Refused as exc:
        raise Refused(NOT_STARTED.format(why=str(exc).rstrip("."))) from exc
    n = len(got.get("builds") or [])
    line = f"The study has started: {n} build{'' if n == 1 else 's'} at once. I'll write when this round is done."
    await _say(ask, line)
    return {"reply": line, "study_id": str(row.get("ref"))}


async def _start_family(ask: _Ask, session: Any, row: dict[str, Any]) -> dict[str, Any]:
    from meshpipeline.application import version_service as VS
    try:
        got = await VS.start_family(str(ask.session_id), str(row.get("ref") or ""))
    except VS.VersionError as exc:
        raise Refused(NOT_STARTED.format(why=str(exc).rstrip("."))) from exc
    n = len(got["started"])
    line = (f"The mesh family has started: {n} meshes at once. I'll show them side by side when they are done."
            if not got.get("added") else
            f"Building {n} more mesh{'es' if n > 1 else ''} in the family. I'll show {'them' if n > 1 else 'it'} "
            "with the others when done.")
    await _say(ask, line)
    return {"reply": line, "study_id": str(row.get("ref"))}


async def _start_version(ask: _Ask, session: Any, row: dict[str, Any]) -> dict[str, Any]:
    from meshpipeline.application import version_service as VS
    try:
        v = await VS.make(str(ask.session_id), str(row.get("ref") or ""))
    except VS.VersionError as exc:
        raise Refused(f"It was not saved: {str(exc).rstrip('.')}. Press Proceed to try again.") from exc
    line = f"Saved {v['name']} v{v['number']}. It is in the Versions window."
    await _say(ask, line)
    return {"reply": line}


async def _start_change(ask: _Ask, session: Any, row: dict[str, Any]) -> dict[str, Any]:
    """A change to a delivered mesh: marks and words sent on it (the change path's own), or what was sent while its run
    was going (engineer_followup)."""
    data = dict(row.get("data") or {})
    of_job = str(data.get("of_job") or "")
    if data.get("body") is not None:
        if ask.send_change is None:
            raise Refused(NO_CARD)
        out = await ask.send_change(uuid.UUID(of_job), data["body"], owner_id=ask.owner_id, plan=ask.plan,
                                    organization_id=ask.organization_id)
        return {"reply": out.reply, "job_id": str(out.job_id) if out.job_id else None, "change_of": of_job}
    from meshpipeline.application import engineer_followup as FU
    notes = list(data.get("notes") or [])
    try:
        async with ask.db_factory() as db:
            job = await FU._job(db, of_job)
            if job is None or str(job.owner_id) != ask.owner_id:
                raise ValueError("the mesh it changes is no longer kept")
            new = await FU.start_change(db, job, notes)
    except ValueError as exc:
        raise Refused(NOT_STARTED.format(why=str(exc).rstrip("."))) from exc
    line = FU.CHANGING + FU.quoted(notes) + "."
    await _say(ask, line, job_id=new, also={"change_of": of_job})
    return {"reply": line, "job_id": new, "change_of": of_job}


_STARTS: dict[str, Callable[[_Ask, Any, dict[str, Any]], Awaitable[dict[str, Any]]]] = {
    "plan": _start_plan, "study": _start_study, "family": _start_family, "version": _start_version,
    "change": _start_change}

__all__ = ["NO_CARD", "OLD_CARD", "OPENINGS_FIRST", "READING_FIRST", "Pressed", "REPAIR_FIXED", "Refused", "choose_repair", "current", "missing", "press",
           "part_reading", "repair_hint", "said_rows", "sync_plan"]
