# Responsibility: Serve the intake conversation over HTTP.
# Boundaries: transport for the intake application seam; it holds no conversation logic.
from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile

from meshpipeline.agents.intake import approval as ap
from meshpipeline.agents.intake import message as msg
from meshpipeline.agents.intake.agent import _extract_reply
from meshpipeline.api import pagination
from meshpipeline.api.schemas import listing
from meshpipeline.api.schemas.chat import AttachmentOut, ChatMessageIn, ChatNoteIn, ChatResponse
from meshpipeline.api.security import org_dep, owner_dep, plan_dep
from meshpipeline.application.intake_brief import build_brief
from meshpipeline.application.job_service import JobService
from meshpipeline.errors import classify_api_failure, user_message_for
from meshpipeline.persistence.session import get_db
from meshpipeline.trace.sink import project_all

logger = logging.getLogger(__name__)
router = APIRouter()
svc = JobService()


class ChatMessageWithContext(ChatMessageIn):
    """A chat message as the workspace sends it (contract workspace-v1 8.3): what the "About #N" chip said it is
    about rides along, every field optional. Kept beside the message and read into Opus's turn as a fact."""
    context: dict | None = None


def _fea(purpose) -> bool:
    from meshpipeline.engines import fea_review
    return bool(purpose) and bool(fea_review.is_fea(purpose))


async def _study_holds(session_id) -> str | None:
    """WHAT HOLDS THE PART'S PROCEED (application/card_rule.holds_plan): while another kind of card is in front (a
    study, a family or a version, waiting or started after it replaced the plan) or a study runs, the old mesh plan's
    Proceed is withdrawn - no awaiting_confirmation and no "press Proceed" from it - so neither a card's Proceed nor a
    typed one can start a stray mesh job (dev, 18 Dec; one card waits, Areen 18 Dec)."""
    import asyncio

    from meshpipeline.application import card_rule as CR
    try:
        return (await asyncio.to_thread(CR.holds_plan, str(session_id))) or None
    except Exception:  # noqa: BLE001 - unknown: the plan's own path stands
        logger.warning("chat: the part's open study was not read - session=%s", session_id, exc_info=True)
        return None


async def _no_card_yet(session) -> bool:
    """NO PROCEED BEFORE A CARD IS UP (dev, 18 Dec, session 518ad6c4): the plan was made from the part check, Opus is
    still on its first answer, and nothing it would build has been shown. Only on the engineer's session, only for a
    plan not yet run. Never raises: unknown keeps the plan's own path."""
    import asyncio

    from meshpipeline.application import engineer_chat as EC
    try:
        if session is None or not ap.is_live((getattr(session, "intake_gate", None) or {}).get("approval")) \
                or not await asyncio.to_thread(EC.applies, session):
            return False
        return await asyncio.to_thread(EC.no_card_yet, str(session.id))
    except Exception:  # noqa: BLE001
        logger.warning("chat: whether a card is up was not read", exc_info=True)
        return False


def _users_words(session) -> str:
    """Every word the user said so far, verbatim, for the engineer's first turn (a turn the app sent in their name is
    none of them)."""
    from meshpipeline.contracts.user_notes import system_written
    return "\n".join(str(m.get("content") or "") for m in getattr(session, "messages", None) or []
                     if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content") or "").strip()
                     and not system_written(m.get("content")))


async def _send_waiting(session_id, repo, owner_id: str, organization_id: str = "") -> None:
    """A MESSAGE SENT WHILE OPUS WAS STILL ON ITS FIRST ANSWER goes to Opus now that the answer is in: the answer is
    kept in the conversation and its plan put up first, so Opus reads the message with the card it wrote. Once, whoever
    asks (the page's poll of either message, a reload, the next message). Never raises: it waits for the next read."""
    import asyncio

    from meshpipeline.application import engineer_chat as EC
    sid = str(session_id)
    try:
        ready = await asyncio.to_thread(EC.waiting_ready, sid)
        if ready is None:
            return
        after = str(ready.get("after") or "")
        got = await EC.collect(session_id, after, session_repo=repo, db_factory=get_db)
        done = await _after_reply(session_id, after, repo, owner_id, organization_id) \
            if got.get("status") == "done" else {}
        row = await msg.take_waiting_message(session_id, session_repo=repo, db_factory=get_db)
        if row is None:
            return
        async with get_db() as db:
            held = await repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
        if done.get("restage") or held is None or not await asyncio.to_thread(EC.applies, held):
            await asyncio.to_thread(EC.drop_waiting, sid)      # (the part check is open again: that comes first)
            return
        rows = list(row.get("rows") or [])
        job = str(getattr(held, "job_id", None) or "")
        # the first turn failed: Opus has read nothing yet, so it gets every word said so far
        text = _users_words(held) if got.get("status") == "failed" else "\n".join(str(r.get("text") or "") for r in rows)
        context = next((r["context"] for r in reversed(rows) if r.get("context")), None)
        await asyncio.to_thread(EC.ask, held, owner_id=owner_id, text=text, key=str(row["key"]),
                                early=bool(row.get("early")) or got.get("status") == "failed",
                                faces=[f for r in rows for f in r.get("faces") or []],
                                images=[i for r in rows for i in r.get("images") or []],
                                **({"context": context} if context else {}),
                                **({"running": True, "job_id": job} if job else {}))
    except Exception:  # noqa: BLE001
        logger.warning("chat: the message that waited was not sent on - session=%s", session_id, exc_info=True)


async def _plan_put_up(session_id, repo) -> None:
    """PROCEED BUILDS WHAT OPUS LAST OFFERED (clean-out F18, 18 Dec): the plan is offered again for the user's next
    message only when Opus's answered reply left a plan to build (engineer_chat.proceed_offered) - never re-armed
    when a message is sent, whatever Opus then says. Its new plan is the card in front when the card in front went up
    before this turn began (application/card_rule.plan_after_turn: the older card shows Replaced); a card put up
    during this turn is the newer one and stays, and so does any other card waiting in front."""
    import asyncio

    from meshpipeline.application import card_rule as CR
    from meshpipeline.application import engineer_chat as EC
    try:
        if not await asyncio.to_thread(EC.proceed_offered, str(session_id)):
            return
        owed = await asyncio.to_thread(EC.owed, str(session_id)) or {}
        if await asyncio.to_thread(CR.part_reopened, str(session_id), str(owed.get("key") or "")):
            return              # (that turn opened the part check again: the plan it knew is withdrawn)
        since = owed.get("since")
        if await asyncio.to_thread(CR.plan_after_turn, str(session_id), since) \
                or not await asyncio.to_thread(CR.holds_plan, str(session_id)):
            await msg.offer_plan_again(session_id, session_repo=repo, db_factory=get_db, again=False)
    except Exception:  # noqa: BLE001 - the reply stands; the card in front is unchanged
        logger.warning("chat: the engineer's new plan was not put up - session=%s", session_id, exc_info=True)


async def _part_again(session_id, key: str, repo, owner_id: str, organization_id: str = "") -> dict | None:
    """OPUS OPENED THE PART CHECK AGAIN ("actually it is CFD", "I marked the wrong face as the inlet"; its
    reopen_part_check: code found the words in the user's message of turn `key`). Done here, once that turn's reply is
    collected, through the message authority's one restage. {"restage": True, "then": the stage line} for the console,
    which opens the stage - the same answer on every poll of that reply; None when that turn asked for no such thing
    or it could not be done (said in the chat with the way on; the plan stands)."""
    import asyncio

    from meshpipeline.application import card_rule as CR
    from meshpipeline.application import engineer_chat as EC
    row = await asyncio.to_thread(CR.part_again, str(session_id), str(key))
    if row is None or row.get("state") == CR.FAILED:
        return None
    if row.get("state") != CR.DONE:
        if str((await asyncio.to_thread(EC.owed, str(session_id)) or {}).get("key") or "") != str(key):
            logger.info("chat: the part check is not opened again - the user has sent another message since - "
                        "session=%s", session_id)
            return None
        try:
            state, line = await msg.reopen_part_check(
                session_id, owner_id, said=str(row.get("said") or ""), analysis=str(row.get("analysis") or ""),
                why=str(row.get("why") or ""), organization_id=organization_id, session_repo=repo, db_factory=get_db)
        except Exception:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: said with the way on
            logger.exception("chat: the part check could not be opened again - session=%s", session_id)
            state, line = msg.PART_NOT_REOPENED, msg.REOPEN_FAILED
        if state == msg.PART_NOT_REOPENED:
            await asyncio.to_thread(CR.part_again_settled, str(session_id), row, CR.FAILED, line)
            async with get_db() as db:
                await repo.append_message(db, session_id, "assistant", line)
                await db.commit()
            return {"then": {"reply": line, "choices": []}}
        await asyncio.to_thread(CR.withdraw, str(session_id))
        row = {**row, "reply": line}
        await asyncio.to_thread(CR.part_again_settled, str(session_id), row, CR.DONE, line)
    return {"restage": True, **({"then": {"reply": row["reply"], "choices": []}} if row.get("reply") else {})}


async def _after_reply(session_id, key: str, repo, owner_id: str, organization_id: str = "") -> dict:
    """WHAT OPUS'S REPLY SET GOING, done once its reply is collected (by the console's poll, or by the history when no
    page polled): the part check opened again - then nothing of the old plan is offered or started - else the plan it
    left offered, and the run it started on the user's words. What the poll's answer says of it."""
    again = await _part_again(session_id, key, repo, owner_id, organization_id)
    if again is not None and again.get("restage"):
        return again
    await _plan_put_up(session_id, repo)
    # (Opus judged the message a clear yes to its plan: the run starts now, as the plan's Proceed would start it)
    started = await _plan_go(session_id, key, repo, owner_id, organization_id)
    return {**(again or {}), **({"job_id": started, "done": True} if started else {})}


async def _stage_open_again(session_id, messages) -> bool:
    """Whether the part check Opus opened again still waits: a reload opens its stage, after a finished run too."""
    import asyncio

    from meshpipeline.agents.intake import flow
    from meshpipeline.application import card_rule as CR
    try:
        row = await asyncio.to_thread(CR.part_again, str(session_id))
        return bool(row) and row.get("state") == CR.DONE and not flow.latest_declaration(messages)
    except Exception:  # noqa: BLE001 - unknown: the page watches the check as it always did
        logger.warning("chat history: the reopened part check was not read - session=%s", session_id, exc_info=True)
        return False


async def _plan_go(session_id, key: str, repo, owner_id: str, organization_id: str = "") -> str | None:
    """OPUS STARTED THE SINGLE MESH PLAN ON A CLEAR YES IN WORDS (its start_plan: code found the words in the user's
    message of turn `key`). Started here, once that turn's reply is collected - the turn's record saved, the run reads
    it - through the approval authority, exactly as the plan's Proceed would be: the plan offered for the message
    Opus answered, then verified and dispatched. The run's id; None when that turn asked for no start or it could not
    start (said in the chat, the plan offered again)."""
    import asyncio

    from meshpipeline.application import card_rule as CR
    from meshpipeline.application import engineer_chat as EC
    said = await asyncio.to_thread(CR.take_plan_go, str(session_id), str(key))
    if not said:
        return None
    if str((await asyncio.to_thread(EC.owed, str(session_id)) or {}).get("key") or "") != str(key):
        logger.info("chat: Opus's start is dropped - the user has sent another message since - session=%s", session_id)
        return None
    why = ""
    try:
        if not await msg.offer_plan_again(session_id, session_repo=repo, db_factory=get_db, this_message=True):
            why = "there is no plan to build"
        else:
            async with get_db() as db:
                held = await repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
            got = await _confirm_pending_approval(held, repo, owner_id, session_id,
                                                  organization_id=organization_id)
            if got.job_id:
                await asyncio.to_thread(CR.started, str(session_id), "plan", None)
                logger.info("chat: Opus started the plan on the user's words %r -> run %s - session=%s", said,
                            got.job_id, session_id)
                return str(got.job_id)
            why = str(got.reply or "it did not start")
    except HTTPException as exc:
        why = str(exc.detail or "it did not start")
    except Exception as exc:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: said, and the plan offered again
        logger.exception("chat: Opus's start failed - session=%s", session_id)
        why = f"it could not start just now ({type(exc).__name__})"
    line = f"The build did not start: {why.rstrip('.')}. Press Proceed to try again."
    try:
        await msg.offer_plan_again(session_id, session_repo=repo, db_factory=get_db)
        async with get_db() as db:
            await repo.append_message(db, session_id, "assistant", line)
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("chat: the failed start was not said - session=%s", session_id, exc_info=True)
    return None


def _card_of(context) -> str:
    """The card a message's context names ("study" or "version"), else ""."""
    from meshpipeline.agents.intake.message import CARD_KEYS
    ctx = context if isinstance(context, dict) else {}
    return next((k for k in CARD_KEYS if str(ctx.get(k) or "").strip()), "")


async def _brief(session, owner_id: str):
    """The request card, with the parts checklist read off the event loop (store reads only: drawing the card never
    starts a reading - Finalize notes does)."""
    import asyncio

    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.application import part_matches as PM
    if session is None:
        return None
    engineer = await asyncio.to_thread(EC.applies, session)
    if not getattr(session, "request_txt", None) and not engineer:
        return build_brief(session)
    pm = await asyncio.to_thread(lambda: PM.view(session, owner_id=owner_id))
    stage_plan = None
    if getattr(session, "id", None) and _fea(getattr(session, "purpose", None)):
        # the stage's own sizing, for the plan card's numbers until a typed ask is costed (NOTE-xx)
        from meshpipeline.application import fea_check
        from meshpipeline.application import plan_cost as PC
        stage_plan = await asyncio.to_thread(fea_check.planned_sizes, str(session.id))
        # ...and a shell's own count with nothing typed, by the function the check card and the shell mesh use
        shell = await asyncio.to_thread(PC.shell_planned, str(session.id))
        if shell:
            stage_plan = {**stage_plan, "shell": shell}
    if engineer:
        # AN FEA SOLID IS THE AI MESH ENGINEER'S (addendum 1): no planner estimate on its card - the engineer's own
        # plan, as targets, once it has told one
        stage_plan = None
    brief = build_brief(session, part_matches=pm, stage_plan=stage_plan)
    if engineer:
        # THE ENGINEER'S CARD NEEDS NO REQUEST TEXT (live run 2, 15 Dec: no Proceed after any change plan): a dispatch
        # clears request_txt, so build_brief has nothing after the first run - the engineer's plan and its Proceed
        # stand on their own
        plan = await asyncio.to_thread(EC.plan_of, str(session.id))
        from meshpipeline.application import card_rule as CR
        # ONE CARD WAITS (Areen, 18 Dec): once another card replaced the plan card, it shows Replaced, greyed, with
        # no button, until Opus puts a plan up again (its title, "Single mesh", is the brief's own: below)
        mesh_plan = {"engineer": True, "plan": plan}
        if await asyncio.to_thread(CR.plan_replaced, str(session.id)):
            mesh_plan["state"] = "replaced"
        brief = {**(brief or {}), "mesh_plan": mesh_plan}
        brief.pop("part_matches", None)
    # the approval question the console says again once the notes are finalized and their parts shown - and, on the AI
    # mesh engineer's session, while its plan is the request not yet run, or once its reply left a change plan to build
    # (live runs 1 and 2, 15 Dec: "Press Proceed to build" with no Proceed on screen)
    if engineer:
        offered = bool(str(getattr(session, "request_txt", None) or "").strip()) or (
            await asyncio.to_thread(EC.proceed_offered, str(session.id)))
        if offered and (await _study_holds(session.id) or await _no_card_yet(session)):
            # (a study holds the part's Proceed: the plan's is withdrawn while it is open. And no Proceed before Opus
            # has put its plan up: there is nothing the user could have seen to say yes to)
            offered = False
    else:
        offered = getattr(session, "job_id", None) is None
    if brief is not None and offered \
            and ap.is_live((getattr(session, "intake_gate", None) or {}).get("approval")):
        # (the line the chat said: a "Repair CAD only" plan's asks for no mesh requirements - flow.plan_line)
        brief["proceed_ask"] = (ap.REPAIR_PROCEED_ASK if brief.get("repair_goal") == "standalone"
                                else ap.PROCEED_ASK)
    if brief is not None:
        # ONE CARD WAITS (Areen, 18 Dec): the plan card's title starts with its kind on every route, the intake's
        # older plan card (internal CFD's included) as well as the engineer's
        from meshpipeline.application import card_rule as CR
        brief.setdefault("title", CR.title("plan"))
    return brief


@router.get("")
async def list_sessions(limit: int = pagination.DEFAULT_LIMIT, cursor: str | None = None,
                        owner_id: str = Depends(owner_dep),
                        organization_id: str = Depends(org_dep)) -> dict:
    # DECLARED BEFORE `/history/{session_id}`. FastAPI matches in declaration order, so a
    # collection route placed after that one would never be reached.
    bounded = pagination.clamp_limit(limit)
    async with get_db() as db:
        # ONE MORE ROW THAN THE PAGE - see listing.look_ahead.
        rows = await svc.list_conversations(db, owner_id, organization_id=organization_id,
                                            limit=listing.look_ahead(bounded),
                                            before=pagination.decode_cursor(cursor))
    return listing.page(
        rows, limit=bounded,
        item=lambda row: {
        "id": str(row.id),
        # The JSON key is "task_label" though the column is `ChatSession.domain`: `domain` is
        # documented on the model as "DESCRIPTIVE task label from intake ('elbow internal
        # flow')" - it IS the task label, under the name the schema actually gives it. Task 1's
        # `job_repository.list_for_owner` reads the same column for the same reason.
        "task_label": row.domain,
        "job_id": str(row.job_id) if row.job_id else None,
        "message_count": len(row.messages or []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        },
        key=lambda row: (row.created_at, row.id))


@router.get("/history/{session_id}")
async def get_chat_history(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                           organization_id: str = Depends(org_dep)):
    from meshpipeline.persistence.repositories.session_repository import SessionRepository

    # CONSTRUCTED HERE, not held at module scope. The import is function-local because
    # test_no_api_module_imports_a_persistence_repository_at_module_scope forbids the other
    # shape: an API module is transport over an application service, and the only repository a
    # route may touch is one it reaches for inside the request it is serving.
    session_repo = SessionRepository()
    async with get_db() as db:
        session = await session_repo.get_for_owner(db, session_id, owner_id,
                                                   organization_id=organization_id)
        if not session:
            raise HTTPException(404, "Session not found")
    kept = await _keep_unasked(session_id, session_repo, session.messages)
    # A TYPED MESSAGE'S REPLY THE PAGE NEVER FETCHED (dev, 18 Dec, session 4605dd21: the page stopped polling after a
    # reload, so the answer was never kept and the message looked unanswered): kept now; while Opus still works, its key
    # goes back so the page polls it again
    owed_key, kept_owed = await _keep_owed(session_id, session_repo, owner_id, organization_id)
    if kept or kept_owed:
        # (a reply that ended while no page watched is in the conversation now)
        async with get_db() as db:
            session = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    from meshpipeline.agents.intake.measured_choice import choice_payload
    from meshpipeline.contracts.user_notes import for_browser, system_written
    return {
        "session_id": str(session_id),
        # a turn the APPLICATION sent in the user's name (the stage's Proceed handing back to the
        # intake) is never shown as the user's words: the "Confirmed" card already says it. An attached
        # file's read text stays on the server (the file opens from its own route).
        # (each Opus message with its turn's steps, cards and answered question, each user message with the context it
        # was sent with, the cards shown outside a turn where they began: application/chat_extras, contract 8.8)
        "messages": [for_browser(m) for m in await _decorated(session_id, session.messages)
                     if not (isinstance(m, dict) and m.get("role") == "user"
                             and system_written(m.get("content")))],
        # the open engine question's choice, so a reload draws it again
        "engine_choice": choice_payload(getattr(session, "intake_gate", None)),
        # the buttons under the last reply when it is an application question, so a reload draws them
        "choices": _last_choices(session.messages),
        # THE PLAN CARD and the file, so a reload in the middle of the questionnaire draws what the page showed; once a
        # run started, the card it was approved with (naming that run), so a reopened run keeps it in the conversation
        "brief": await _history_brief(session, owner_id),
        "geometry_filename": str(getattr(getattr(session, "geometry_source", None), "original_filename", "") or ""),
        # Awaiting confirmation only when intake is complete AND no job has
        # been dispatched yet (request_txt is cleared on dispatch, but be explicit).
        "awaiting_confirmation": bool(session.request_txt) and session.job_id is None
        and not await _study_holds(session.id) and not await _no_card_yet(session),
        "job_id": str(session.job_id) if session.job_id else None,
        # THE CONVERSATION'S LATEST RUN, linked or not: job_id is released at the first message after a run ends (the
        # session moves on), so a page that asks "is this run the conversation's latest?" reads this one (dev, 18 Dec)
        "last_job_id": _last_job_id(session),
        # the reply Opus is still writing to the user's last message, for the page to poll (None when nothing is owed)
        "engineer_reply": owed_key,
        # THE PART CHECK IS OPEN AGAIN (another analysis, or the openings marked again): the page opens its stage
        "restage": await _stage_open_again(session_id, session.messages),
    }


def _last_job_id(session) -> str | None:
    """The conversation's newest run: the one it is linked to, else the newest the conversation marks, else the one the
    plan's approval dispatched. None before any run."""
    from meshpipeline.agents.intake import message as msg
    if getattr(session, "job_id", None):
        return str(session.job_id)
    marked = msg._marked_runs(getattr(session, "messages", None) or [])
    if marked:
        return marked[-1]
    got = msg._dispatched_job_id(dict(getattr(session, "intake_gate", None) or {}))
    return str(got) if got else None


async def _keep_owed(session_id, session_repo, owner_id: str = "",
                     organization_id: str = "") -> tuple[str | None, bool]:
    """(the key still being answered or None, whether a finished reply was kept now). The engineer's reply to the
    user's last message is kept in the conversation by collect, once; a page that stopped polling never collected it.
    What the reply's poll does next is done here too: the plan it left offered, and the run Opus started on the
    user's words. Never an error: the reply then waits for the next read."""
    import asyncio

    from meshpipeline.application import engineer_chat as EC
    try:
        if owner_id:
            await _send_waiting(session_id, session_repo, owner_id, organization_id)
        got = await asyncio.to_thread(EC.owed, str(session_id)) or {}
        key = str(got.get("key") or "")
        if not key:
            return None, False
        res = await EC.collect(session_id, key, session_repo=session_repo, db_factory=get_db)
        status = str(res.get("status") or "")
        if status == "done" and owner_id:
            await _after_reply(session_id, key, session_repo, owner_id, organization_id)
        return (key if status == "thinking" else None), status in ("done", "failed")
    except Exception:  # noqa: BLE001
        logger.warning("chat: the owed reply was not kept - session=%s", session_id, exc_info=True)
        return None, False



async def _keep_unasked(session_id, session_repo, messages) -> int:
    """The replies of turns nobody typed that ended, kept in the conversation now (never an error: they wait)."""
    from meshpipeline.application import engineer_chat as EC
    try:
        return await EC.keep_unasked(session_id, session_repo=session_repo, db_factory=get_db, messages=messages)
    except Exception:  # noqa: BLE001
        logger.warning("chat: the unasked replies were not kept - session=%s", session_id, exc_info=True)
        return 0


async def _keep_unasked_before(session_id, session_repo, owner_id: str, organization_id) -> None:
    from meshpipeline.application import chat_extras as CX
    try:
        import asyncio
        if not await asyncio.to_thread(CX.unasked_done, str(session_id)):
            return
        async with get_db() as db:
            mine = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
        if mine is not None:
            await _keep_unasked(session_id, session_repo, mine.messages)
    except Exception:  # noqa: BLE001 - the message goes all the same
        logger.warning("chat: the unasked replies were not kept - session=%s", session_id, exc_info=True)


async def _decorated(session_id, messages) -> list:
    """The stored conversation with the workspace's extras; as stored when they cannot be read (never an error)."""
    import asyncio

    from meshpipeline.application import chat_extras as CX
    try:
        return await asyncio.to_thread(CX.decorate, str(session_id), list(messages or []))
    except Exception:  # noqa: BLE001 - the words are what matter
        logger.warning("chat history: the extras were not read - session=%s", session_id, exc_info=True)
        return list(messages or [])


def _last_choices(messages) -> list[dict]:
    """The buttons under the conversation's last message, when it is an application question."""
    from meshpipeline.application.purpose_map import choices_for

    last = list(messages or [])[-1:]
    if not last or not isinstance(last[0], dict) or last[0].get("role") != "assistant":
        return []
    return choices_for(str(last[0].get("content") or ""))


async def _picked_faces(session_id, faces, owner_id: str, organization_id) -> list[dict]:
    """NOTE-17: the faces picked with a message or note, re-read against the session's face map (application/
    face_pick.verify) - the map's own label and signature are what is kept. A face not on the map refuses the send
    in one plain line; it is never guessed. Only the owner's session is read."""
    if not faces:
        return []
    import asyncio

    from meshpipeline.application import face_pick
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    async with get_db() as db:
        owned = await SessionRepository().get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    if owned is None:
        raise HTTPException(404, "Session not found")
    kept, dropped = await asyncio.to_thread(face_pick.verify, str(session_id), [f.model_dump() for f in faces])
    if dropped:
        raise HTTPException(422, face_pick.refused(dropped))
    return kept


#: how long the send waits for a requirement's reading before it answers without the reply (the reply then comes
#: with the card's poll of the reading, GET .../check/parts): with the model's TIMEOUT_S, no send is held past ~20 s
REQUIREMENT_READ_WAIT_S = 12.0
#: how often the send looks for the landed reading (a landed reading waited up to this long for nothing)
REQUIREMENT_POLL_S = 0.25


async def _read_kept_notes(session, owner_id: str, organization_id) -> None:
    """NOTE-50: THE PLAN CARD COSTS WHAT WAS TYPED BEFORE IT. Asks kept as notes when the plan was made - the first
    message's "5mm elements overall" (NOTE-45), a size in the route's answer - were read for the checklist and costed
    only at Proceed, so the card showed "our default" beside them to the end (dev, 11 Dec, F01). Once the plan stands
    with the user's own notes unread, their reading starts now (what a requirement typed at the plan step starts).
    Never fails the turn."""
    import asyncio

    from meshpipeline.application import part_matches as PM
    try:
        if session is None or not getattr(session, "request_txt", None) or getattr(session, "job_id", None) is not None \
                or not getattr(session, "user_notes", None):
            return
        view = await asyncio.to_thread(lambda: PM.view(session, owner_id=owner_id))
        # CHAT-N13: still measuring the part ("waiting"): kept, and read the moment it is measured (PM.read_kept)
        if not isinstance(view, dict) or view.get("status") not in ("ready", "waiting"):
            return
        from meshpipeline.application import meshing_standard_service as MSS
        standard = await MSS.for_reading(get_db, organization_id=organization_id)
        await asyncio.to_thread(lambda: PM.read_kept(session, owner_id=owner_id, standard=standard, shown=view))
    except Exception as exc:  # noqa: BLE001 - the yes reads them as before
        import logging
        logging.getLogger(__name__).warning("chat: the kept notes were not read for the plan (%s)",
                                            type(exc).__name__)


async def _requirement_reply(outcome, session_repo, owner_id: str, session_id, organization_id) -> ChatResponse:
    """NOTE-18: a requirement typed at the plan step - kept as a note by the authority - is read for the checklist
    now (what Finalize notes did), and answered with what the checklist took from it - written by the intake's model
    from those facts under a guard (agents/intake/plan_reply, NOTE-19) - kept in the conversation. A reading that
    takes longer than REQUIREMENT_READ_WAIT_S is not waited on: the send answers with `reply_later` and the reply comes
    with the card's poll. The plan stands: the answer carries the card as it now is."""
    import asyncio
    import time

    from meshpipeline.agents.intake import plan_reply as PR
    from meshpipeline.application import part_matches as PM

    async with get_db() as db:
        held = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    held = _require_session(held, session_id)
    from meshpipeline.application import meshing_standard_service as MSS
    # NOTE-26: the reading costs what was typed with the team's standard the run will be dispatched with
    standard = await MSS.for_reading(get_db, organization_id=organization_id)
    view = await asyncio.to_thread(lambda: PM.finalize(held, owner_id=owner_id, **PM.with_standard(standard)))
    from meshpipeline.agents.intake import plan_talk as PT
    note = PR.owed_note(held)
    quick = PT.plain_face_rows(note) if note is not None else None
    if quick and view is not None and view.get("status") == "reading" and not view.get("failed"):
        # THE SHORT WAY: faces picked and one plain size - where and what are known now, so the reply is written at
        # once while the reading (started above) fills the card's list
        reply = await PR.answer_owed(held, {"status": "done", "rows": quick, "unsure": []}, owner_id=owner_id,
                                     session_repo=session_repo, db_factory=get_db, organization_id=organization_id)
        if reply:
            return ChatResponse(session_id=session_id, reply=reply, awaiting_confirmation=True,
                                brief=await _brief(held, owner_id))
    t0 = time.monotonic()
    while view and view.get("status") == "reading" and time.monotonic() - t0 < REQUIREMENT_READ_WAIT_S:
        await asyncio.sleep(REQUIREMENT_POLL_S)
        view = await asyncio.to_thread(lambda: PM.view(held, owner_id=owner_id))
    if view and view.get("status") == "reading":
        return ChatResponse(session_id=session_id, reply="", reply_later=True, awaiting_confirmation=True,
                            brief=await _brief(held, owner_id))
    reply = await PR.answer_owed(held, view, owner_id=owner_id, session_repo=session_repo, db_factory=get_db,
                                 organization_id=organization_id)
    # NOTE-26: the count line is its own message after the reply - here when the cost has already landed, else with
    # the card's poll once it does (the reply never waits for it)
    count = await PR.count_owed(held, owner_id=owner_id, session_repo=session_repo, db_factory=get_db,
                                organization_id=organization_id) if reply else ""
    return ChatResponse(session_id=session_id, reply=reply, reply_later=not reply, awaiting_confirmation=True,
                        brief=await _brief(held, owner_id), then={"reply": count} if count else None)


async def _question_reply(session_repo, owner_id: str, session_id, organization_id, *, text: str = "",
                          faces=(), chat: bool = False) -> ChatResponse:
    """NOTE-20: a question about the mesh at the plan step - nothing kept - answered from the numbers the product
    already holds before the run: the check's planned sizes (application/fea_check.planned_sizes) and the checklist's
    rows (its reading started, and waited on as a requirement's is, so what the user just set is in it). The plan
    stands: the answer carries the card as it now is."""
    import asyncio
    import time

    from meshpipeline.agents.intake import plan_reply as PR
    from meshpipeline.application import fea_check
    from meshpipeline.application import part_matches as PM

    async with get_db() as db:
        held = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    held = _require_session(held, session_id)
    if chat:
        # CHAT-llm2: small talk or an off-topic message reads nothing: the card's list as it stands
        view = await asyncio.to_thread(lambda: PM.view(held, owner_id=owner_id))
    else:
        from meshpipeline.application import meshing_standard_service as MSS
        standard = await MSS.for_reading(get_db, organization_id=organization_id)
        view = await asyncio.to_thread(lambda: PM.finalize(held, owner_id=owner_id, **PM.with_standard(standard)))
        t0 = time.monotonic()
        while view and view.get("status") == "reading" and time.monotonic() - t0 < REQUIREMENT_READ_WAIT_S:
            await asyncio.sleep(REQUIREMENT_POLL_S)
            view = await asyncio.to_thread(lambda: PM.view(held, owner_id=owner_id))
    plan = await asyncio.to_thread(fea_check.planned_sizes, str(session_id))
    reply = await PR.answer_question(held, view, plan, owner_id=owner_id, session_repo=session_repo,
                                     db_factory=get_db, organization_id=organization_id, text=text, faces=faces,
                                     chat=chat)
    return ChatResponse(session_id=session_id, reply=reply, awaiting_confirmation=True,
                        brief=await _brief(held, owner_id))


async def _history_brief(session, owner_id: str) -> dict | None:
    """The plan card a reload draws: the live one before a run, else the card the last run was approved with - never
    on the AI mesh engineer's session, whose plan is its own chat message (live run 2, 15 Dec: the old "Mesh plan" card,
    "Engine: tetrahedral or shell mesh", "Case UNIDENTIFIED_PRODUCT", drew on every reopened run)."""
    import asyncio

    from meshpipeline.application import engineer_chat as EC
    brief = await _brief(session, owner_id) if session.job_id is None else None
    if brief is not None or await asyncio.to_thread(EC.applies, session):
        return brief
    return ap.dispatched_card(getattr(session, "intake_gate", None))


async def _engineer_reply(session_repo, owner_id: str, session_id, organization_id, *, text: str, faces=(),
                          session=None, first: bool = False, attachments=(), job_id=None,
                          context: dict | None = None) -> ChatResponse | None:
    """ADDENDUM 1: an FEA solid's message at the plan step or after a run goes to the AI mesh engineer, who answers
    from the job record on the geometry worker; the send answers at once with the key the console polls. The plan is
    NOT offered again here: only once Opus's reply leaves a plan to build (_plan_put_up, when the reply is collected),
    so a Proceed builds what Opus last offered (clean-out F18). None when this is not the engineer's session (or,
    with `first`, when the engineer has already spoken in it)."""
    import asyncio

    from meshpipeline.application import engineer_chat as EC
    if session is None:
        async with get_db() as db:
            session = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    if session is None or not await asyncio.to_thread(EC.applies, session):
        return None
    if first:
        spoken = await asyncio.to_thread(EC.owed, str(session_id))
        if spoken is not None:
            # (the plan after the part check was opened again is a first plan: the new route's is Opus's to give too)
            from meshpipeline.application import card_rule as CR
            if not await asyncio.to_thread(CR.part_reopened, str(session_id), str(spoken.get("key") or "")):
                return None
        # the engineer's first turn reads every word the user said while the job was set up, verbatim
        text = _users_words(session)
    running = job_id is not None
    # a card's message, or any while a study holds the part's Proceed: the old plan is not offered again
    held_by = _card_of(context) or (await _study_holds(session_id) if not running else None)
    early, wait = False, False
    if not first and not running:
        await _send_waiting(session_id, session_repo, owner_id, organization_id)
        if await _no_card_yet(session):
            # NOTHING OF OPUS'S HAS BEEN SEEN YET (session 518ad6c4): while it is on its first answer the message waits
            # for it; after a first turn that failed (or never started) this message is the first turn again
            state = await asyncio.to_thread(EC.card_state, str(session_id))
            wait = state == EC.THINKING
            if state in (EC.FAILED, EC.NOT_ASKED):
                text = _users_words(session) or text
            # (its words come before any card, so they approve none - unless another kind of card is up: that one is
            # theirs to approve)
            early = not held_by
    from meshpipeline.application import chat_attachments as ca
    images = [r for r in ca.resolve(session, attachments or ()) if r.get("kind") == "image"]
    if wait:
        key = await asyncio.to_thread(EC.hold, str(session_id), text=text, faces=list(faces or ()), images=images,
                                      context=context)
    else:
        key = await asyncio.to_thread(EC.ask, session, owner_id=owner_id, text=text, faces=list(faces or ()),
                                  images=images, running=running,
                                  **({"first": True} if first else {}), **({"early": True} if early else {}),
                                  **({"context": context} if context and not first else {}),
                                  **({"job_id": str(job_id)} if running else {}))
    async with get_db() as db:
        failed = EC.NO_PLAN_YET if not running and await _no_card_yet(session) else EC.NO_ANSWER
        if not key:
            await session_repo.append_message(db, session_id, "assistant", failed)
            await db.commit()
        held = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    if context and not first and held is not None:
        # THE CONTEXT STAYS WITH ITS MESSAGE (8.3): this message is the conversation's latest user message
        from meshpipeline.application import chat_extras as CX
        users = sum(1 for m in getattr(held, "messages", None) or [] if isinstance(m, dict) and m.get("role") == "user")
        await asyncio.to_thread(CX.keep_context, str(session_id), users, context)
    # (no Proceed until Opus has put a card up)
    offered = not held_by and not await _no_card_yet(held)
    if running:
        # a run is going: the engineer answers from the record as it stands; the run's own box is untouched
        return ChatResponse(session_id=session_id, reply="" if key else EC.NO_ANSWER, reply_later=bool(key),
                            engineer_reply=key or None, done=True, job_id=job_id)
    if not key:
        return ChatResponse(session_id=session_id, reply=failed, awaiting_confirmation=offered,
                            brief=await _brief(held, owner_id))
    return ChatResponse(session_id=session_id, reply="", reply_later=True, engineer_reply=key,
                        awaiting_confirmation=offered, brief=await _brief(held, owner_id))


async def _next_reply(session_id, key: str) -> str | None:
    """The key of the message that waited for the reply `key` and is being answered now, else None."""
    import asyncio

    from meshpipeline.application import engineer_chat as EC
    got = await asyncio.to_thread(EC.waiting, str(session_id)) or {}
    return str(got["key"]) if got.get("after") == key and got.get("sent") and not got.get("dropped") else None


@router.post("/engineer/{session_id}/stop")
async def engineer_stop(session_id: uuid.UUID, owner_id: str = Depends(owner_dep),
                        organization_id: str = Depends(org_dep)) -> dict:
    """STOP (spec F2): the talk turn running now ends before Opus's next call, cleanly ("Stopped."), its record
    valid. {"ok": true} also when no turn was running (nothing to stop)."""
    import asyncio

    from meshpipeline.application import chat_extras as CX
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    async with get_db() as db:
        owned = await SessionRepository().get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    if owned is None:
        raise HTTPException(404, "Session not found")
    try:
        stopping = await asyncio.to_thread(CX.request_stop, str(session_id))
    except Exception:  # noqa: BLE001 - said plainly: the turn goes on
        logger.warning("engineer stop: not asked - session=%s", session_id, exc_info=True)
        raise HTTPException(503, "Opus could not be stopped just now. Please try Stop again.") from None
    return {"ok": True, "stopping": bool(stopping)}


@router.get("/engineer/{session_id}/{key}")
async def engineer_reply(session_id: uuid.UUID, key: str, owner_id: str = Depends(owner_dep),
                         organization_id: str = Depends(org_dep)) -> dict:
    """The AI mesh engineer's answer to one message: {"status": "thinking"} while it works; then the reply (kept in
    the conversation once), the plan card as it now stands and whether the plan awaits Proceed."""
    from meshpipeline.application import engineer_chat as EC
    from meshpipeline.persistence.repositories.session_repository import SessionRepository
    repo = SessionRepository()
    async with get_db() as db:
        owned = await repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
    if owned is None:
        raise HTTPException(404, "Session not found")
    await _send_waiting(session_id, repo, owner_id, organization_id)
    got = await EC.collect(session_id, str(key), session_repo=repo, db_factory=get_db)
    if got.get("status") == "done":
        got = {**got, **await _after_reply(session_id, str(key), repo, owner_id, organization_id)}
    if got.get("status") in ("done", "failed"):
        async with get_db() as db:
            held = await repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
        from meshpipeline.contracts.engine_text import without_tool_names
        brief = await _brief(held, owner_id)
        got = {**got, "reply": without_tool_names(got.get("reply") or ""), "brief": brief,
               "awaiting_confirmation": bool(held is not None and not got.get("restage") and (held.job_id is None
                                                                  or (brief or {}).get("proceed_ask"))
                                             and not await _study_holds(session_id) and not await _no_card_yet(held)),
               # (a message that waited for this answer is with Opus now: a reloaded page waits for its reply too)
               "next_reply": await _next_reply(session_id, str(key)),
               "followup": await EC.followup(session_id, str(key), db_factory=get_db,
                                             messages=getattr(held, "messages", None) or [])}
    return got


async def _while_running_reply(session_repo, owner_id: str, session_id, organization_id, *, text: str,
                               fallback: str, job_id=None) -> str:
    """CHAT-llm5: a message sent while the run is going is answered by the reply writer - what they said first, then
    that nothing can change in this run now and what they can do - never a fixed line with the run's id. Not kept in
    the conversation (as before). The fallback is the authority's own line."""
    from meshpipeline.agents.intake import reply_writer as RW
    held, run = None, {}
    try:
        async with get_db() as db:
            held = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
            if job_id is not None:
                from meshpipeline.persistence.repositories.job_repository import JobRepository
                run = RW.run_facts(await JobRepository().get_internal(db, job_id))
    except Exception:  # noqa: BLE001 - answered without the conversation or the run's state
        pass
    return await RW.while_running(list(getattr(held, "messages", None) or []), text, fallback=fallback,
                                  session_id=str(session_id), user_id=owner_id, run=run)


async def _while_checking_reply(session_repo, owner_id: str, session_id, organization_id, *, text: str,
                                fallback: str) -> str:
    """CHAT-llm5: words sent while the part check is drawn, answered by the reply writer and kept in the conversation
    (as the hold's line was), starting with the drawing mark the console holds the chat box on."""
    from meshpipeline.agents.intake import reply_writer as RW
    messages: list = []
    try:
        async with get_db() as db:
            held = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
        messages = list(getattr(held, "messages", None) or [])
    except Exception:  # noqa: BLE001 - answered without the conversation
        pass
    reply = await RW.while_checking(messages, text, fallback=fallback, session_id=str(session_id), user_id=owner_id)
    # CHAT-N11: THE CHECK MAY HAVE MOVED ON WHILE THE REPLY WAS WRITTEN (dev, 12 Dec, the yacht: asked as the check
    # finished, answered "the part check is still being drawn" and "a snapped cube mesh" under the confirmed check and
    # the plan card's "Engine: hex core") - then it is answered again as things stand, with the card's facts
    again = await _after_the_check(session_repo, owner_id, session_id, organization_id, text=text)
    reply = again or reply
    try:
        async with get_db() as db:
            await session_repo.append_message(db, session_id, "assistant", reply)
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - said, not kept: the next message is answered all the same
        logger.warning("chat: the part-check reply was not kept (%s) - session=%s", type(exc).__name__, session_id)
    return reply


#: CHAT-N11: how long a message the check moved on from waits for the plan the confirm is making (the confirm's own turn)
MOVED_ON_PLAN_WAIT_S = 30.0
MOVED_ON_POLL_S = 1.0


async def _after_the_check(session_repo, owner_id: str, session_id, organization_id, *, text: str) -> str:
    """CHAT-N11: the reply to a message sent while the part was drawn, written again when the check has moved on since
    (done, or confirmed) - from the plan step's facts: the plan card as it is on screen and the check's true state; a
    plan being made by the confirm is waited for, bounded. "" when the check is still being drawn (the first reply
    stands) or nothing could be written. Never raises."""
    import asyncio
    import time

    from meshpipeline.agents.intake import plan_reply as PR
    from meshpipeline.agents.intake import reply_writer as RW
    sid = str(session_id)
    try:
        if not await asyncio.to_thread(RW.check_moved_on, sid):
            return ""
        t0 = time.monotonic()
        while True:
            async with get_db() as db:
                held = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
            if held is None:
                return ""
            planned = bool(getattr(held, "request_txt", None))
            msgs = list(getattr(held, "messages", None) or [])
            if planned or not RW.check_confirmed(sid, msgs) or time.monotonic() - t0 >= MOVED_ON_PLAN_WAIT_S:
                break
            await asyncio.sleep(MOVED_ON_POLL_S)
        card = await asyncio.to_thread(RW.plan_card_said, held)
        state = await asyncio.to_thread(RW.check_state, sid, msgs, planned=planned)
        got = await PR.say(held, words=text, did=[RW.item(text, RW.NOTHING)], plain=RW.moved_on_plain(card, state),
                           owner_id=owner_id, where="checking_moved_on", stage=RW.MOVED_ON_STAGE)
        logger.info("chat: the check moved on while the reply was written - answered again (%s, %s) - session=%s",
                    RW.RULE_CARD_SAID, got.get("source"), sid)
        return str(got.get("text") or "")
    except Exception as exc:  # noqa: BLE001 - the first reply stands
        logger.info("chat: no reply after the check moved on (%s) - session=%s", type(exc).__name__, sid)
        return ""


async def _before_route_reply(session_repo, owner_id: str, session_id, organization_id, *, text: str,
                             faces=(), unit: str = "") -> str:
    """CHAT-llm12: words before any route, answered by the reply writer and kept in the conversation. `unit`: the unit
    question, when the part check waits for nothing but its answer."""
    from meshpipeline.agents.intake import reply_writer as RW
    messages: list = []
    try:
        async with get_db() as db:
            held = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
        messages = list(getattr(held, "messages", None) or [])
    except Exception:  # noqa: BLE001 - answered without the conversation
        pass
    reply = await RW.unit_holds(messages, text, question=unit, session_id=str(session_id), user_id=owner_id) if unit \
        else await RW.before_route(messages, text, session_id=str(session_id), user_id=owner_id, faces=faces)
    try:
        async with get_db() as db:
            await session_repo.append_message(db, session_id, "assistant", reply)
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - said, not kept: the next message is answered all the same
        logger.warning("chat: the before-route reply was not kept (%s) - session=%s", type(exc).__name__, session_id)
    return reply


async def _send_back(change: dict, faces: list, *, session_id, owner_id: str, organization_id, plan: str, words: str,
                     session_repo) -> ChatResponse:
    """CHAT-llm13: A CHANGE ASKED IN THE CHAT ON THE DELIVERED MESH, sent the send-back way - the same new run, reply and
    kept conversation as the Changes box's Send (api/v1/simulation.send_change), one mark per face the message carries.
    The console then runs it as a change (`change_of`). Never fatal: a change that could not be sent is said in the
    model's words, from what stopped it, and kept; nothing starts."""
    import meshpipeline.settings.policy as polcfg
    from meshpipeline.api.schemas.job import DisputeFlag, DisputeIn
    from meshpipeline.api.v1 import simulation as SIM
    from meshpipeline.application import change_request as CR

    of_job = str(change.get("of_job") or "")
    flags = CR.flags_of_picked(faces or change.get("faces") or (), span_factor=polcfg.VIEWER_FLAG_SPAN_FACTOR,
                               limit=polcfg.DISPUTE_MAX_FLAGS)
    why = ""
    try:
        out = await SIM.send_change(uuid.UUID(of_job), DisputeIn(flags=[DisputeFlag(**f) for f in flags],
                                                                 comment=str(words or "")[:2000]),
                                    owner_id=owner_id, plan=plan, organization_id=organization_id, from_chat=True)
    except HTTPException as exc:
        why = str(exc.detail or "")
    except Exception as exc:  # noqa: BLE001 - never fatal: said, nothing started
        logger.exception("chat: the change on run %s could not be sent - session=%s", of_job, session_id)
        why = f"it could not be sent just now ({type(exc).__name__})"
    if not why:
        logger.info("chat: a change on run %s sent from the chat -> %s (%d face(s)) - session=%s", of_job,
                    out.job_id or "nothing started", len(flags), session_id)
        return ChatResponse(session_id=session_id, reply=out.reply, job_id=out.job_id,
                            change_of=out.dispute_of if out.job_id else None,
                            change_faces=[f.id for f in out.faces] if out.job_id else [])
    from meshpipeline.agents.intake import reply_writer as RW
    plain = f"I couldn't start that change: {why.rstrip('.')}. Your mesh stays as it is."
    b = RW.brief(words=str(words or ""), stage="a finished mesh: they asked for a change on it",
                 did=[RW.item("no new run", RW.NOT_POSSIBLE, why=why)], faces=list(faces or ()),
                 next_step=RW.AFTER_RUN_NEXT, plain=plain)
    got = await RW.write(b, fallback=plain, where="change_not_sent", session_id=str(session_id), user_id=owner_id)
    reply = got["text"] or plain
    try:
        async with get_db() as db:
            await session_repo.append_message(db, session_id, "assistant", reply)
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - said, not kept
        logger.warning("chat: the change-not-sent reply was not kept (%s) - session=%s", type(exc).__name__, session_id)
    return ChatResponse(session_id=session_id, reply=reply)


def _require_session(session, session_id):
    if session is None:
        raise HTTPException(
            500, "The chat session became unavailable while handling this message.")
    return session


@router.post("/message", response_model=ChatResponse,
             description="Hand the message to the intake authority and render what "
                         "it decided; this function owns no gate.")
async def chat_message(body: ChatMessageWithContext, owner_id: str = Depends(owner_dep),
                       organization_id: str = Depends(org_dep), plan: str = Depends(plan_dep)):
    """One chat turn, start to finish: the message is accepted, the authority settles what it can
    without a model (the units question, a deferred approval, the geometry check's hold while
    the part is drawn), else the intake answers. The geometry confirm runs a turn through here
    too, calling it directly."""
    from meshpipeline.agents.intake.agent import node_intake
    from meshpipeline.agents.intake.measured_choice import choice_payload
    from meshpipeline.persistence.repositories.session_repository import SessionRepository

    session_repo = SessionRepository()
    session_id = body.session_id
    import time

    from meshpipeline.agents.intake import reply_writer as RW
    RW.MESSAGE_AT.set(time.time())       # (how long it has waited is then a fact the reply can give)
    # (a reply of a turn nobody typed that ended goes in before these words: the conversation stays in time order)
    await _keep_unasked_before(session_id, session_repo, owner_id, organization_id)
    faces = await _picked_faces(session_id, getattr(body, "faces", None), owner_id, organization_id)
    inbound = msg.InboundMessage(session_id=session_id, owner_id=owner_id,
                                 content=body.content, organization_id=organization_id,
                                 attachments=tuple({"id": a} for a in getattr(body, "attachments", None) or ()),
                                 faces=tuple(faces),
                                 context=getattr(body, "context", None) or None)
    outcome = await msg.accept(inbound, session_repo=session_repo, db_factory=get_db,
                               logger=logger)

    if outcome.status is msg.MessageStatus.not_found:
        raise HTTPException(404, "Session not found")
    if outcome.status is msg.MessageStatus.approve:
        import asyncio

        from meshpipeline.application import engineer_chat as EC
        if not await asyncio.to_thread(EC.applies, outcome.session):
            # (an FEA solid's words are the engineer's: it read every one of them in the conversation)
            await _model_read_before_run(outcome.session, owner_id)
        return await _confirm_pending_approval(outcome.session, session_repo, owner_id,
                                               session_id,
                                               organization_id=organization_id)
    if outcome.status in (msg.MessageStatus.requirement, msg.MessageStatus.plan_question):
        # ADDENDUM 1: an FEA solid's words at the plan step are the AI mesh engineer's to answer
        mine = await _engineer_reply(session_repo, owner_id, session_id, organization_id, text=body.content,
                                     faces=faces, session=outcome.session, attachments=getattr(body, "attachments", None) or (),
                                     context=getattr(body, "context", None))
        if mine is not None:
            return mine
    if outcome.status is msg.MessageStatus.requirement:
        return await _requirement_reply(outcome, session_repo, owner_id, session_id, organization_id)
    if outcome.status is msg.MessageStatus.plan_question:
        return await _question_reply(session_repo, owner_id, session_id, organization_id, text=body.content,
                                     faces=faces, chat=bool(getattr(outcome, "chat", False)))
    if outcome.status is msg.MessageStatus.already_dispatched:
        # ONE VOICE: on an FEA solid the engineer answers while its run is going, from the record as it stands
        mine = await _engineer_reply(session_repo, owner_id, session_id, organization_id, text=body.content,
                                     faces=faces, session=outcome.session, attachments=getattr(body, "attachments", None) or (),
                                     job_id=outcome.job_id, context=getattr(body, "context", None))
        if mine is not None:
            return mine
        reply = await _while_running_reply(session_repo, owner_id, session_id, organization_id,
                                           text=body.content, fallback=outcome.reply, job_id=outcome.job_id)
        return ChatResponse(session_id=session_id, reply=reply, done=True,
                            job_id=outcome.job_id)
    if getattr(outcome, "write_reply", "") == msg.STAGE_CHECKING:
        # CHAT-llm5: words while the part is drawn: the writer answers them, after the authority's lock was let go
        return ChatResponse(session_id=session_id, awaiting_confirmation=outcome.awaiting_confirmation,
                            reply=await _while_checking_reply(session_repo, owner_id, session_id, organization_id,
                                                              text=body.content, fallback=outcome.reply))
    if getattr(outcome, "write_reply", "") == msg.STAGE_UNIT:
        # the part check waits for the file's unit: their words answered, then the question itself
        return ChatResponse(session_id=session_id, awaiting_confirmation=False,
                            reply=await _before_route_reply(session_repo, owner_id, session_id, organization_id,
                                                            text=body.content, faces=faces, unit=outcome.reply))
    if getattr(outcome, "write_reply", "") == msg.STAGE_BEFORE_ROUTE:
        # CHAT-llm12: words before any route that choose none: the writer answers them as a person would
        return ChatResponse(session_id=session_id, awaiting_confirmation=outcome.awaiting_confirmation,
                            reply=await _before_route_reply(session_repo, owner_id, session_id, organization_id,
                                                            text=body.content, faces=faces))
    if outcome.answered:
        # A turn the authority settled with no model call: the deferral question, or the units
        # question. The reply is the authority's; the route only carries it.
        from meshpipeline.application.purpose_map import choices_for
        brief, again = None, False
        if outcome.status is msg.MessageStatus.reading_first:
            # the yes waits for the notes: the card shows the reading, and the console sends the yes again
            async with get_db() as db:
                held = await session_repo.get_for_owner(db, session_id, owner_id, organization_id=organization_id)
            brief, again = await _brief(held, owner_id), True
        return ChatResponse(session_id=session_id, reply=outcome.reply,
                            awaiting_confirmation=outcome.awaiting_confirmation,
                            choices=choices_for(outcome.reply), brief=brief, yes_after_reading=again,
                            restage=outcome.restage, stage_flow=outcome.stage_flow)

    session = _require_session(outcome.session, session_id)
    # ADDENDUM 1: after a run (or at the plan step), an FEA solid's words go to the AI mesh engineer - never the old
    # intake's change replies
    mine = await _engineer_reply(session_repo, owner_id, session_id, organization_id, text=body.content, faces=faces,
                                 session=session, attachments=getattr(body, "attachments", None) or (),
                                 context=getattr(body, "context", None))
    if mine is not None:
        return mine
    previous_run = outcome.previous_run
    if previous_run is not None and previous_run.status == "succeeded":
        # what the run delivered, measured: the chat answers "how big is it?" from this
        import dataclasses

        from meshpipeline.application.run_facts import read_delivered_size
        previous_run = dataclasses.replace(
            previous_run, cells=await read_delivered_size(previous_run.job_id))
    state = _build_intake_state(session, owner_id, previous_run=previous_run)
    # The turn after submit_requirements: the user is answering "shall I proceed?".
    state["awaiting_confirmation"] = bool(session.request_txt)
    result = await node_intake(state)

    await msg.persist_turn(inbound, result, session_repo=session_repo, db_factory=get_db)
    if result.get("send_back_change"):
        # CHAT-llm13: the model read a change on the delivered mesh at the faces this message carries: sent the
        # send-back way, the reply is that path's own
        return await _send_back(result["send_back_change"], faces, session_id=session_id, owner_id=owner_id,
                                organization_id=organization_id, plan=plan if isinstance(plan, str) else "",
                                words=body.content, session_repo=session_repo)

    # A PROVIDER FAILURE IS A SYSTEM FAILURE, NOT A TURN. The authority classified it and returned
    # a marker with no assistant message, so composing a ChatResponse from it answered 200 with an
    # empty reply and the page rendered a blank bubble. errors.py owns both the class and the
    # blameless wording; the route only chooses the transport, exactly as _APPROVAL_STATUS below
    # does for the approval outcomes.
    if result.get("api_failure"):
        raise HTTPException(
            503, user_message_for(classify_api_failure(result["api_failure"])))

    # request_txt on the session (not just this turn's result) - a confirmation turn that
    # asks a clarifying question submits nothing new, yet is still awaiting confirmation.
    #
    # NOTE: the turn above already ran through msg.accept, whose own session lookup
    # (agents/intake/message.py) is still owner_id-only - see this task's report. Scoping this
    # re-read on the organisation cannot widen who reaches this line; it only keeps this read
    # consistent with the same rule everywhere else.
    async with get_db() as db:
        _sess = await session_repo.get_for_owner(db, session_id, owner_id,
                                                  organization_id=organization_id)
    await _read_kept_notes(_sess, owner_id, organization_id)
    from meshpipeline.application.purpose_map import choices_for
    _reply = _extract_reply(result)
    _then = str(result.get("then_ask") or "") if _reply.strip() else ""
    if _sess is not None and _sess.job_id is None:
        # ADDENDUM 1: THE TURN THAT MADE AN FEA SOLID'S PLAN is answered by the engineer alone: its own plan, as
        # targets, from the record. The old intake's reply (and its planner numbers) is taken back, never shown.
        first = await _engineer_reply(session_repo, owner_id, session_id, organization_id, text="", session=_sess,
                                      first=True, faces=faces, attachments=getattr(body, "attachments", None) or ())
        if first is not None:
            await msg.take_back_turn_reply(session_id, (_reply, result.get("then_ask")), session_repo=session_repo,
                                           db_factory=get_db)
            return ChatResponse(session_id=session_id, reply="", reply_later=True,
                                engineer_reply=first.engineer_reply,
                                awaiting_confirmation=first.awaiting_confirmation, brief=first.brief,
                                trace=project_all(result.get("_public_trace", [])))
    return ChatResponse(
        session_id=session_id,
        reply=_reply,
        # the buttons under the application's own question (a purpose question; never a cell count)
        choices=choices_for(_reply),
        # the conditions the plan assumed, asked under its card (CFDREQ-37)
        then={"reply": _then, "choices": choices_for(_then)} if _then else None,
        awaiting_confirmation=bool(_sess.request_txt) and _sess.job_id is None,
        brief=await _brief(_sess, owner_id),
        # re-projected for the mode running NOW: a session written under raw must
        # not be served raw by a server that has since restarted safe
        trace=project_all(result.get("_public_trace", [])),
        engine_choice=choice_payload(getattr(_sess, "intake_gate", None)),
    )


@router.post("/notes",
             description="Keep the user's own notes from the console's box, word for word, beside "
                         "the session's other notes; answers with the brief as it now stands.")
async def chat_notes(body: ChatNoteIn, owner_id: str = Depends(owner_dep),
                     organization_id: str = Depends(org_dep)) -> dict:
    from meshpipeline.persistence.repositories.session_repository import SessionRepository

    faces = await _picked_faces(body.session_id, body.faces, owner_id, organization_id)
    status, session = await msg.add_console_note(
        body.session_id, owner_id, body.text, session_repo=SessionRepository(),
        db_factory=get_db, organization_id=organization_id,
        attachments=[{"id": a} for a in body.attachments], faces=faces)
    if status is msg.NoteStatus.not_found:
        raise HTTPException(404, "Session not found")
    if status is msg.NoteStatus.empty:
        raise HTTPException(422, "The note is empty.")
    if status is msg.NoteStatus.running:
        raise HTTPException(409, "The run has already started, so a new note cannot reach it. "
                                 "Add it before you approve the next run.")
    # THE NOTES AS STORED, always: the brief exists only once requirements are submitted, so a note
    # added before that answered with no brief - and no notes - though it was kept (dry run, 2 Nov)
    from meshpipeline.contracts.user_notes import clean as _clean_notes
    from meshpipeline.contracts.user_notes import shown as _shown
    notes = [{"id": n["id"], "text": n["text"], "source": n["source"], **_shown(n)}
             for n in _clean_notes(getattr(session, "user_notes", None))]
    out = {"session_id": str(body.session_id), "brief": await _brief(session, owner_id), "user_notes": notes}
    # "use cfMesh" IN THE NOTES chooses the engine as it does in the chat: the console says it in the
    # chat for the user, and the intake takes it from there (engine_selection.switch_by_words)
    from meshpipeline.agents.intake.engine_selection import note_chooses_engine
    gate = getattr(session, "intake_gate", None) or {}
    current = str((gate.get("selection") or {}).get("engine") or getattr(session, "mesh_engine", "") or "")
    say = note_chooses_engine(body.text, current)
    if say:
        out["say"] = say
    return out


@router.delete("/notes/{session_id}/{note_id}",
               description="Take one of the user's own notes back before the run (the stage's Undo of an offer to "
                           "mesh over small features): that note goes, every other stays word for word; answers "
                           "with the notes and the brief as they now stand.")
async def chat_note_remove(session_id: uuid.UUID, note_id: str, owner_id: str = Depends(owner_dep),
                           organization_id: str = Depends(org_dep)) -> dict:
    from meshpipeline.contracts.user_notes import clean as _clean_notes
    from meshpipeline.contracts.user_notes import shown as _shown
    from meshpipeline.persistence.repositories.session_repository import SessionRepository

    status, session = await msg.remove_console_note(session_id, owner_id, note_id, session_repo=SessionRepository(),
                                                    db_factory=get_db, organization_id=organization_id)
    if status is msg.NoteStatus.not_found:
        raise HTTPException(404, "Session not found")
    if status is msg.NoteStatus.running:
        raise HTTPException(409, "The run has already started with this note.")
    if status is msg.NoteStatus.gone:
        raise HTTPException(404, "That note is no longer there.")
    notes = [{"id": n["id"], "text": n["text"], "source": n["source"], **_shown(n)}
             for n in _clean_notes(getattr(session, "user_notes", None))]
    return {"session_id": str(session_id), "brief": await _brief(session, owner_id), "user_notes": notes}


@router.post("/attachments", response_model=AttachmentOut,
             description="Keep one picture or text file the user attached in the chat or notes box (checked by its "
                         "bytes; pictures re-encoded, a PDF's text read); answers with the row a message or note "
                         "then carries by its id.")
async def chat_attachment(session_id: uuid.UUID = Form(...), file: UploadFile = File(...),
                          owner_id: str = Depends(owner_dep), organization_id: str = Depends(org_dep)):
    from meshpipeline.application import chat_attachments as ca
    from meshpipeline.persistence.repositories.session_repository import SessionRepository

    data = await file.read(ca.TEXT_MAX_BYTES + 1)
    try:
        return await ca.accept(session_id, owner_id, name=file.filename, data=data,
                               session_repo=SessionRepository(), db_factory=get_db,
                               organization_id=organization_id)
    except LookupError:
        raise HTTPException(404, "Session not found") from None
    except ca.Refused as refused:
        raise HTTPException(refused.status, refused.line) from None


@router.get("/attachments/{session_id}/{attachment_id}",
            description="One attached file as kept (a picture's re-encoding, a text file or PDF as sent), for its "
                        "owner only; never run, never sniffed.")
async def chat_attachment_file(session_id: uuid.UUID, attachment_id: str, owner_id: str = Depends(owner_dep),
                               organization_id: str = Depends(org_dep)) -> Response:
    from meshpipeline.application import chat_attachments as ca
    from meshpipeline.persistence.repositories.session_repository import SessionRepository

    got = await ca.open_for_owner(session_id, attachment_id, owner_id, session_repo=SessionRepository(),
                                  db_factory=get_db, organization_id=organization_id)
    if got is None:
        raise HTTPException(404, "Attachment not found")
    data, entry = got
    return Response(content=data, media_type=ca.served_type(entry), headers=ca.served_headers(entry))



#: Typed approval outcome -> HTTP status. The route owns this table and nothing else about
#: approval: every status below is decided by agents/intake/approval, which knows no HTTP.
_APPROVAL_STATUS: dict[ap.ConfirmStatus, int] = {
    ap.ConfirmStatus.no_geometry:       400,
    ap.ConfirmStatus.no_confirmed_unit: 400,
    ap.ConfirmStatus.source_expired:    410,   # retention purge - the bytes are gone
    ap.ConfirmStatus.quota_exceeded:    429,
    ap.ConfirmStatus.inconsistent:      500,
    ap.ConfirmStatus.dispatch_failed:   500,
}


async def _model_read_before_run(session, owner_id: str) -> None:
    """NOTE-spec2, NOTE-spec10: the user's model read from every word said before the run starts - a word said just
    before "go" is in it (unchanged words are not read again). The words are kept for the run here and read at its
    start, waited for there with no clock and said on its progress (a 90 s wait here once let a big part's run go on
    without them, unsaid). A flow job's words too (NOTE-spec9)."""
    import asyncio

    from meshpipeline.application import model_spec as SPEC
    got = await asyncio.to_thread(SPEC.mark_for_run, session, owner_id=owner_id)
    logger.info("model spec: words for the run %s - session=%s", got or "none to read", getattr(session, "id", ""))


async def _confirm_pending_approval(session, session_repo, owner_id: str,
                                    session_id: uuid.UUID,
                                    organization_id: str = "") -> ChatResponse:
    cause: Exception | None = None
    try:
        outcome = await ap.confirm_pending_approval(
            session, session_repo, owner_id, session_id, logger=logger,
            organization_id=organization_id)
    except ap.ApprovalTransactionError as exc:
        outcome, cause = exc.outcome, exc

    if outcome.status is ap.ConfirmStatus.dispatch_failed and outcome.job_id:
        # A RUN THAT DID NOT START (the job row exists, nothing runs): told now, in our words, with the plan offered
        # again so Proceed works - never a 500 the console shows as "Could not send that: ..."
        logger.error("approval: the run did not start - session=%s job=%s: %s", session_id, outcome.job_id, cause)
        reply = await msg.offer_again_after_failed_start(session_id, owner_id, session_repo=session_repo)
        return ChatResponse(session_id=session_id, reply=reply, awaiting_confirmation=True)
    status = _APPROVAL_STATUS.get(outcome.status)
    if status is not None:
        raise HTTPException(status_code=status, detail=outcome.message) from cause
    if outcome.ok:
        # dispatched, or an idempotent repeat of a run that already exists
        return ChatResponse(session_id=session_id, reply=outcome.message, done=True,
                            job_id=outcome.job_id)
    # A refusal the user can act on is a normal conversational reply, not an HTTP error.
    return ChatResponse(session_id=session_id, reply=outcome.message,
                        awaiting_confirmation=False)


def _session_geometry_state(session):
    row = getattr(session, "geometry_source", None)
    if row is None:
        return None
    from meshpipeline.contracts.geometry_source import GeometrySourceRef
    return {"ref": GeometrySourceRef.from_row(row).to_payload()}


def _build_intake_state(session, owner_id: str, *, previous_run=None) -> dict:
    from meshpipeline.pipeline.state_factory import make_pipeline_state
    state = make_pipeline_state(
        job_id=str(session.id),
        user_id=owner_id,
        session_id=str(session.id),
        messages=session.messages or [],
        geometry=_session_geometry_state(session),
        request_txt=session.request_txt or "",
        review_brief_txt=session.review_brief_txt or "",
        domain=session.domain or "",
        engine=session.mesh_engine or "",
        engine_params=session.engine_params or {},
        intake_gate=getattr(session, "intake_gate", None) or {},
        intake_patches=session.intake_patches or [],
        dimensionality=session.dimensionality or "",
        purpose=session.purpose or "",
        input_kind=session.input_kind or "",
        requested_mesh_fidelity=getattr(session, "requested_mesh_fidelity", None) or None,
        # the user's own notes, word for word: the chat answers with what they asked for in them
        user_notes=list(getattr(session, "user_notes", None) or []),
    )
    if previous_run is not None:
        # An intake-only working key, like `awaiting_confirmation` above: this conversation
        # already ran once and that run is over, so the turn is the start of another run on the
        # same geometry. The authority decided that (agents/intake/message.py); the route only
        # carries it.
        state["previous_run"] = previous_run.as_state()
    return state




