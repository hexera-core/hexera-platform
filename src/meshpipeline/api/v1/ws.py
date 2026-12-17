# Responsibility: Stream a job's events to the browser, and issue the ticket that authorises the socket.
# Owns: ticket issue, socket authorisation, backlog replay and the close codes.
# Boundaries: transport: it publishes nothing and decides no event's content.
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

import meshpipeline.events as E
import meshpipeline.settings.runtime as rtcfg
from meshpipeline.api.security import org_dep, owner_dep
from meshpipeline.contracts.event_stream import subscription
from meshpipeline.trace.policy import project as _trace_project

router = APIRouter()
logger = logging.getLogger(__name__)

_UUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$',
    re.IGNORECASE,
)


class _TicketIn(BaseModel):
    job_id: str


class _TicketOut(BaseModel):
    ticket: str
    expires_in_seconds: int


@router.post("/ticket", response_model=_TicketOut)
async def issue_ws_ticket(body: _TicketIn, owner_id: str = Depends(owner_dep),
                          organization_id: str = Depends(org_dep)):
    if not _UUID_RE.match(body.job_id):
        raise HTTPException(status_code=422, detail="Invalid job_id format")

    from meshpipeline.persistence.repositories.job_repository import JobRepository
    from meshpipeline.persistence.session import get_db
    async with get_db() as db:
        job = await JobRepository().get_for_owner(db, uuid.UUID(body.job_id), owner_id,
                                                   organization_id=organization_id)
    # A ticket may only ever be minted for a job the caller owns - this is where "wrong user"
    # is stopped: another user cannot obtain a ticket scoped to someone else's job.
    if not job:
        raise HTTPException(status_code=404, detail="Job not found or access denied")

    from meshpipeline.contracts.ws_ticket import WS_TICKET_TTL_SECONDS, issue_ticket
    try:
        ticket = await issue_ticket(owner_id, body.job_id)
    except Exception as exc:  # noqa: BLE001 - the ticket STORE (Redis) is down, not the caller's fault
        # A deliberate, actionable 503 - not an unexplained 500. Log the failure TYPE only:
        # never the caller's credentials, and there is no ticket yet to leak.
        logger.warning("ws-ticket issuance failed - ticket store unavailable: %s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Live updates are temporarily unavailable - please retry shortly.") from exc
    return _TicketOut(ticket=ticket, expires_in_seconds=WS_TICKET_TTL_SECONDS)


def terminal_closing_text(job) -> str:
    """The closing line for a job that is already terminal when a socket connects and whose
    event log carries no closing (crash-dropped, then reaped; or the log has expired).

    The durable application-rendered verdict when there is one - a reaped job now carries a
    `worker_lost` or `never_started` record, so it renders what happened and "run it again".
    Without a
    record the line still says what is true and what to do, never the bare "Job already failed."
    that read as a shrug."""
    _frd = getattr(job, "final_result", None) if job is not None else None
    if _frd:
        try:
            from meshpipeline.application.final_result import FinalResult, render_message
            return render_message(FinalResult.from_dict(_frd))
        except Exception:  # noqa: BLE001 - an unreadable record must not break the close
            pass
    _status = getattr(job, "status", None) if job is not None else None
    _value = getattr(_status, "value", _status)
    if _value == "failed":
        return ("This run was marked failed before a result record was written. To try again, "
                "say \"run it again\" in this chat to start a new run.")
    if _value == "cancelled":
        from meshpipeline.application.final_result import CANCELLED_MESSAGE
        return (f"{CANCELLED_MESSAGE} No mesh was delivered. When you are ready, say "
                "\"run it again\" in this chat.")
    if _value == "succeeded":
        return "This run already succeeded; the result and its downloads are on the job record."
    return "This run has ended; what happened is on the job record."


async def _authenticate_ws(websocket: WebSocket, job_id: str) -> str | None:
    ticket = websocket.query_params.get("ticket", "")
    if ticket:
        from meshpipeline.contracts.ws_ticket import consume_ticket
        try:
            redeemed = await consume_ticket(ticket)
        except Exception as exc:  # noqa: BLE001 - the ticket STORE is down: fail closed, but SAY so
            # 1013 = Try Again Later (a temporary condition), distinct from the 1008 policy close
            # used for a genuinely invalid ticket. Log the failure TYPE only, never the ticket.
            logger.warning("ws-ticket redemption failed - ticket store unavailable: %s", type(exc).__name__)
            await websocket.close(code=1013, reason="live updates temporarily unavailable")
            return None
        if redeemed is None:
            await websocket.close(code=1008, reason="Invalid or expired ticket")
            return None
        owner_id, ticket_job = redeemed
        if ticket_job != job_id:            # a ticket is bound to ONE job - reject cross-job use
            await websocket.close(code=1008, reason="Ticket not valid for this job")
            return None
        return owner_id

    from meshpipeline.api.security import verify_identity
    try:
        return verify_identity(
            websocket.headers.get("x-api-key", ""),
            websocket.headers.get("x-user-id", "").strip(),
            websocket.headers.get("x-user-sig", "").strip(),
        )
    except HTTPException:
        await websocket.close(code=1008, reason="Unauthorized")
        return None


class _ChatTicketIn(BaseModel):
    session_id: str


#: what a chat ticket is scoped to: one conversation, never a job
def _chat_scope(session_id: str) -> str:
    return f"chat:{session_id}"


@router.post("/chat-ticket", response_model=_TicketOut)
async def issue_chat_ticket(body: _ChatTicketIn, owner_id: str = Depends(owner_dep),
                            organization_id: str = Depends(org_dep)):
    """A ticket for one conversation's chat pushes (contracts/chat_push), for its owner only."""
    if not _UUID_RE.match(body.session_id):
        raise HTTPException(status_code=422, detail="Invalid session_id format")
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    from meshpipeline.persistence.session import get_db
    async with get_db() as db:
        session = await SessionRepository().get_for_owner(db, uuid.UUID(body.session_id), owner_id,
                                                          organization_id=organization_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found or access denied")
    from meshpipeline.contracts import chat_push
    if chat_push.listener(body.session_id) is None:
        raise HTTPException(status_code=503, detail="Live updates are not available here.")
    from meshpipeline.contracts.ws_ticket import WS_TICKET_TTL_SECONDS, issue_ticket
    try:
        ticket = await issue_ticket(owner_id, _chat_scope(body.session_id))
    except Exception as exc:  # noqa: BLE001 - the ticket store is down: the page polls
        logger.warning("chat ticket issuance failed - ticket store unavailable: %s", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Live updates are temporarily unavailable.") from exc
    return _TicketOut(ticket=ticket, expires_in_seconds=WS_TICKET_TTL_SECONDS)


@router.websocket("/chat/{session_id}/stream")
async def chat_stream(websocket: WebSocket, session_id: str):
    """ONE CONVERSATION'S CHAT PUSHES, live (contracts/chat_push): {key, status, doing}, and while a talk reply is
    written {key, status: live, text, plan, lines, thought_s}. Ticket only; nothing is replayed (the page's poll
    catches up whatever it missed, and the checked reply always replaces what streamed)."""
    if not _UUID_RE.match(session_id):
        await websocket.close(code=1008, reason="Invalid session_id format")
        return
    ticket = websocket.query_params.get("ticket", "")
    from meshpipeline.contracts.ws_ticket import consume_ticket
    try:
        redeemed = await consume_ticket(ticket) if ticket else None
    except Exception as exc:  # noqa: BLE001 - the ticket store is down
        logger.warning("chat ticket redemption failed - ticket store unavailable: %s", type(exc).__name__)
        await websocket.close(code=1013, reason="live updates temporarily unavailable")
        return
    if redeemed is None or redeemed[1] != _chat_scope(session_id):
        await websocket.close(code=1008, reason="Invalid or expired ticket")
        return
    from meshpipeline.contracts import chat_push
    listen = chat_push.listener(session_id)
    if listen is None:
        await websocket.close(code=1013, reason="live updates not available")
        return
    await websocket.accept()
    deadline = time.monotonic() + rtcfg.WS_MAX_SESSION_SECONDS
    try:
        await listen.open()
        while time.monotonic() < deadline:
            got = await listen.next(timeout=5.0)
            if got is None:
                continue
            try:
                data = json.loads(got)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(data, dict) and set(data) <= chat_push.FIELDS:
                await websocket.send_text(json.dumps(data))
        await websocket.close(code=1012, reason="resume")
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - the page falls back to its poll
        logger.info("chat socket ended - session=%s", session_id, exc_info=True)
    finally:
        await listen.close()
        try:
            await websocket.close()
        except Exception:  # noqa: BLE001
            pass


@router.websocket("/{job_id}/stream")
async def stream_logs(websocket: WebSocket, job_id: str):
    if not _UUID_RE.match(job_id):
        await websocket.close(code=1008, reason="Invalid job_id format")
        return

    owner_id = await _authenticate_ws(websocket, job_id)
    if owner_id is None:
        return   # _authenticate_ws already closed the socket with a reason

    from meshpipeline.persistence.repositories.job_repository import JobRepository
    from meshpipeline.persistence.session import get_db
    _repo = JobRepository()
    async with get_db() as db:
        job = await _repo.get_for_owner(db, uuid.UUID(job_id), owner_id)

    if not job:
        await websocket.close(code=1008, reason="Job not found or access denied")
        return

    await websocket.accept()
    logger.info("WebSocket client connected for job %s", job_id)

    stream = subscription(job_id)

    # If the job is ALREADY terminal when the client connects (or becomes
    # terminal without a closing log - e.g. crash-dropped then reaped), there is no
    # future pub/sub message, so a plain `listen()` would hang forever. Poll the DB
    # status between messages and close on a terminal state.
    from meshpipeline.persistence.job_state import TERMINAL_STATES as _TERMINAL
    from meshpipeline.persistence.models import JobStatus

    async def _is_terminal() -> JobStatus | None:
        try:
            async with get_db() as _db:
                _j = await _repo.get_for_owner(_db, uuid.UUID(job_id), owner_id)
            if _j is not None and _j.status in _TERMINAL:
                return _j.status
        except Exception:
            pass
        return None

    async def _terminal_closing(status: JobStatus) -> str:
        _j = None
        try:
            async with get_db() as _db:
                _j = await _repo.get_for_owner(_db, uuid.UUID(job_id), owner_id)
        except Exception:  # noqa: BLE001 - the status we already read is the fallback
            pass
        return terminal_closing_text(_j if _j is not None else SimpleNamespace(status=status))

    # WHERE THIS CLIENT GOT TO. A browser that reconnects after a dropped socket sends
    # the last `seq` it rendered; we replay everything after it. Without this, a
    # disconnect on a multi-hour job loses that slice of the timeline permanently -
    # pub/sub does not keep what nobody was listening for.
    try:
        since = int(websocket.query_params.get("since", "0") or 0)
    except ValueError:
        since = 0

    _sent = since          # the highest seq this socket has delivered
    _deadline = time.monotonic() + rtcfg.WS_MAX_SESSION_SECONDS

    async def _send(data: dict, raw: str | None = None) -> bool:
        nonlocal _sent
        if data.get("type") not in E.EVENT_TYPES:
            logger.warning("dropping non-event payload for job %s: %.80s", job_id, raw or data)
            return True
        seq = int(data.get("seq") or 0)
        if seq and seq <= _sent:
            return True                       # already delivered (replay/live overlap)
        # THE SECOND GATE. Publication already projected this event for the mode that
        # was live when it was WRITTEN - but the backlog outlives the process. A
        # deployment restarted raw -> safe would otherwise replay reasoning text, tool
        # arguments and inspection images that its current mode forbids, simply because
        # they were already in Redis under their TTL. So the projection runs again at
        # the door, against the mode running NOW. It is idempotent, so an event written
        # in safe mode passes through unchanged.
        projected = _trace_project(data)
        if projected is None:
            if seq:
                _sent = seq                   # suppressed, but the cursor still advances
            return True
        if seq:
            _sent = seq
        # the raw string is only reusable when the projection changed nothing
        body = raw if (raw is not None and projected == data) else json.dumps(projected)
        await websocket.send_text(body)
        return projected["type"] != E.CLOSING

    try:
        # SUBSCRIBE FIRST, THEN REPLAY. The other order leaves a window in which an
        # event is published after the backlog is read and before we are listening -
        # it would be lost, and lost silently.
        await stream.open()

        _backlog = await stream.backlog()
        # A RUN THAT PARKED FOR REVIEW AND WAS RE-RUN has two closings in one log: the park's, and
        # the re-run's after it. Only the LAST closing ends the history - stopping at the first
        # replayed the park's "waiting for your review" over a delivered repair (slug crsv5rv).
        _parsed = []
        for raw in _backlog:
            try:
                _parsed.append((json.loads(raw), raw))
            except (json.JSONDecodeError, TypeError):
                continue
        _last_closing = max((i for i, (d, _r) in enumerate(_parsed)
                             if isinstance(d, dict) and d.get("type") == E.CLOSING), default=-1)
        for i, (data, raw) in enumerate(_parsed):
            if not await _send(data, raw) and i >= _last_closing:
                return                        # the run already closed - history is all
        _term = await _is_terminal()
        if _term is not None:
            # Terminal, and the log had no closing event (crash-dropped, then reaped). Show the
            # durable application-rendered verdict, not a generic note.
            await websocket.send_text(json.dumps(E.closing(await _terminal_closing(_term)).wire()))
            return

        while True:
            if time.monotonic() > _deadline:
                # HAND OVER before the platform severs us at its own 60-minute cap. The
                # client reconnects with its cursor and misses nothing; a socket the
                # platform kills mid-frame looks like a crash instead.
                logger.info("WS session cap reached for job %s - client will resume "
                            "from seq=%d", job_id, _sent)
                await websocket.close(code=1012, reason="resume")
                return
            live = await stream.next_event(timeout=5.0)
            if live is None:
                # Silence is NORMAL: meshing can run for an hour without a single event.
                # Re-check terminal so a crashed/reaped job still ends the stream.
                _t2 = await _is_terminal()
                if _t2 is not None:
                    await websocket.send_text(json.dumps(E.closing(await _terminal_closing(_t2)).wire()))
                    return
                continue
            try:
                data = json.loads(live)
            except (json.JSONDecodeError, TypeError):
                continue
            if not await _send(data, live):
                return
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected for job %s", job_id)
    except Exception as exc:
        logger.exception("WebSocket error for job %s: %s", job_id, exc)
    finally:
        await stream.close()
        try:
            await websocket.close()
        except Exception:
            pass
