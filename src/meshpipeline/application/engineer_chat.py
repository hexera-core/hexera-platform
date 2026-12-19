# Responsibility: The AI mesh engineer owns an FEA solid conversation (addendum 1, sections 2 and 4): every message at
#   the plan step and after a run is answered by the engineer itself, from the job record, in a talk turn on the
#   geometry worker - the plan as targets, questions from the record, a change's before -> target numbers. The
#   plan stays offered after each answer; only the card's Proceed builds it - words never start a mesh.
# Owns: which sessions the engineer answers (applies), the reply owed to one message (owed.json under the session),
#   and the talk turn itself (run_talk, the worker's step).
# Boundaries: no word reading here - the words go to the engineer verbatim; the record is engineer/record.py's. The
#   API only queues the turn and hands the reply back (api/v1/chat.py); the worker never touches the database.
# Collaborates with: engineer/session.py (talk), engineer/record.py, engines/fea_engineer.py (the run's side),
#   agents/intake/approval.py (the plan offered again), runtime/composition.py (the queue).
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

OWED = "owed.json"
#: how long the console waits for a talk turn before it says so (the engineer looks and plans with tools)
TALK_LIMIT_S = 600
#: A TURN'S OWN CLOCK: the chat's worker runs its turns as threads (runtime/celery_worker), which a task's time limit
#: cannot stop. Past it the user is told, as for any turn that fails.
TURN_STOP_S = 900
#: THE PART HAS BEEN READ (18 Dec, Areen: the card is made by itself, without him having to type again): the kind and the
#: words of the turn nobody typed that gives Opus the part, when a message was answered before it was read
PART_READ_KIND = "part read"
PART_READ_TEXT = ("[Nobody typed this. The part has now been read; the user was answered without it. If they asked for a "
                  "mesh, make the plan now, or bring the one you gave up to date, and show it. If something they asked "
                  "about the part is still open, answer it. One or two short sentences; repeat nothing they were told.]")
PART_NOT_READ_TEXT = ("[Nobody typed this. The part could not be read; the user was told it was being read. Tell them in one "
                      "plain sentence, and say what you can still do from the geometry check's facts, or what file would "
                      "work.]")
#: said when a talk turn could not be answered (the plan still stands; the user may send again or Proceed)
NO_ANSWER = "I couldn't answer that just now. Please send it again, or press Proceed to build the plan as it stands."
#: the same before any plan was given: there is nothing to press Proceed on
NO_PLAN_YET = "I couldn't finish that just now, so there is no plan yet. Send me any message and I'll try again."
#: the engineer's first turn at the plan step, when the conversation has no talk yet (its words are the user's own)
FIRST_ASK = "[The user just set up this job. Their words so far are above. Reply with your plan, as targets.]"


# --------------------------------------------------------------------------------------------------- which session
def applies(session) -> bool:
    """An FEA solid session at the plan step or after a run: structural, a 3D solid (the stage's settled choice, not a
    shell or shell + solid), faces named with a role or not - the sessions engines/fea_engineer meshes. And every CFD
    session at the same steps - round a body or through a part, CAD or a triangle file (engines/cfd_engineer)."""
    if not (solid_path(session) or cfd_path(session)):
        return False
    approval = (getattr(session, "intake_gate", None) or {}).get("approval") or {}
    # no plan yet: the intake's questions still run. The same once the part check was opened again after the plan (the
    # analysis or the openings changed): the old plan's route is over, and the part check speaks until the new plan
    return bool(approval.get("payload")) and not approval.get("part_reopened")


def solid_path(session) -> bool:
    """The AI mesh engineer's FEA solid from the part check on, the plan step not yet reached included: structural, a
    3D solid as things stand (not a shell or shell + solid), with the faces the user named with a role or without
    (Opus places them: engines/fea_engineer.named_said). What the panel and the stage
    say on this path is the engineer's to say - no rule estimate or rule verdict beside it (live run 1, 15 Dec)."""
    if session is None or not getattr(session, "id", None):
        return False
    from meshpipeline.engines import fea_driver as FD
    state = {"purpose": getattr(session, "purpose", None) or "",
             "dimensionality": getattr(session, "dimensionality", None) or "",
             "intake_patches": list(getattr(session, "intake_patches", None) or [])}
    if not FD.applies(state):
        return False
    try:
        from meshpipeline.application import shell_check
        mesh_as, _ = shell_check.confirmed_choice(str(session.id), notes=list(getattr(session, "user_notes", None)
                                                                              or []))
    except Exception:  # noqa: BLE001 - unknown is the solid path, as the run reads it
        mesh_as = "solid"
    return mesh_as not in ("shell", "mixed")


def cfd_path(session) -> bool:
    """The AI mesh engineer's CFD: flow round a body or through a part, from CAD or from a triangle file (STL, OBJ,
    GLB, 3DM) - the sessions engines/cfd_engineer meshes. An ECXML thermal model keeps its own pipeline."""
    if session is None or not getattr(session, "id", None):
        return False
    from meshpipeline.engines import cfd_engineer as CE
    return CE.applies({"purpose": getattr(session, "purpose", None) or ""}) \
        and CE.engineer_upload(getattr(session, "geometry_source", None))


def flow_of(session) -> dict:
    """What the talk's route needs of a CFD session's flow: through a part, its kind and the openings the user
    approved (the run's intake_patches); {} round a body or for anything else."""
    from meshpipeline.engines import cfd_engineer as CE
    if session is None or not (CE.internal_flow({"purpose": getattr(session, "purpose", None) or ""})
                               or early_through(session)):
        return {}
    patches = [dict(p) for p in getattr(session, "intake_patches", None) or [] if isinstance(p, dict)]
    return {"flow_topology": "internal", "intake_patches": patches}


def early_through(session) -> bool:
    """Before the plan step, with no purpose written yet: the words say the flow goes through the part (the early
    route's internal CFD). Never raises."""
    if session is None or str(getattr(session, "purpose", "") or "").strip():
        return False
    try:
        from meshpipeline.application import purpose_map as pm
        reading = pm.reading_for(list(getattr(session, "messages", None) or []))
        return reading.route == pm.ROUTE_FLOW and reading.topology == "internal"
    except Exception:  # noqa: BLE001 - unknown: round a body, as before
        return False


def through_confirmed(session) -> bool:
    """Through a part: the part check confirmed what the run needs - an inlet and an outlet among the openings
    (intake_patches) and what the file is (input_kind) - nothing assumed in their place."""
    kinds = {str(p.get("type") or "") for p in getattr(session, "intake_patches", None) or [] if isinstance(p, dict)}
    return {"inlet", "outlet"} <= kinds and bool(str(getattr(session, "input_kind", "") or "").strip())


def purpose_of(session) -> str:
    """The engineer's job on this session: "cfd" on a CFD session (or, before the plan step, when the words say
    a flow), else "fea"."""
    try:
        early = early_route(session)
    except Exception:  # noqa: BLE001 - unknown: the session's own route, as before
        early = None
    if early is not None:
        return "cfd" if early == EARLY_CFD else "fea"
    return "cfd" if cfd_path(session) else "fea"


# --------------------------------------------------------------------------------- Opus from the upload on (18 Dec)
#: what the words of a session before its plan step say the mesh is for: an FEA solid, flow round a CAD body, or
#: nothing yet (Opus then says what the part is and asks what the mesh is for)
EARLY_FEA, EARLY_CFD, EARLY_UNSAID = "fea", "cfd", ""
#: beside the record: the route the last turn was asked on, read by the turn itself (engineer/ws_tools/early_turn)
EARLY = "early.json"
#: what Opus is told while the user has not said what the mesh is for
UNSAID_LINE = ("\nTHE USER HAS NOT SAID WHAT THE MESH IS FOR YET. Answer what they said; say in a line or two what the "
               "part is, from what is known; and ask what the mesh is for: structural FEA, or a flow (through the part "
               "or around it). Make no plan and put nothing on the card until they say.")


def _generic_upload(ref: Any) -> bool:
    """The upload is read by the generic part check (CAD or a triangle file): not a whole thermal model, nor a drawing."""
    from pathlib import PurePath

    from meshpipeline.contracts.intake_formats import INTAKE_FORMATS
    suffix = (str(getattr(ref, "suffix_hint", "") or "")
              or PurePath(str(getattr(ref, "original_filename", "") or "")).suffix).lower()
    if not suffix:
        return True
    fmt = next((f for f in INTAKE_FORMATS if suffix in tuple(s.lower() for s in f.suffixes)), None)
    return fmt is None or not str(getattr(fmt, "check_mode", "") or "")


def _stage_says_solid(session) -> bool:
    """The part check's stage left the part a solid (not a shell, nor shell + solid); unknown is a solid."""
    try:
        from meshpipeline.application import shell_check
        mesh_as, _ = shell_check.confirmed_choice(str(session.id), notes=list(getattr(session, "user_notes", None)
                                                                              or []))
    except Exception:  # noqa: BLE001 - unknown is the solid, as the run reads it
        return True
    return mesh_as not in ("shell", "mixed")


def early_route(session) -> str | None:
    """OPUS FROM THE UPLOAD ON (Areen, 18 Dec): a session before its plan step whose every message Opus answers at once
    - EARLY_FEA (an FEA solid), EARLY_CFD (flow round a body or through a part, from CAD or a triangle file - 19 Dec)
    or EARLY_UNSAID (nothing said yet). None when it is not Opus's this way: the plan step reached (applies), a run
    going, no upload yet, a whole thermal model or a drawing, a shell, electronics cooling. (Through a part the intake
    still asks for the openings on the part check - its stage turns are its own - and Proceed waits for them:
    card_press.OPENINGS_FIRST.)"""
    if session is None or not getattr(session, "id", None) or getattr(session, "job_id", None):
        return None
    ref = getattr(session, "geometry_source", None)
    if ref is None or not _generic_upload(ref) or applies(session):
        return None
    from meshpipeline.application import purpose_map as pm
    from meshpipeline.engines import cfd_engineer as CE
    messages = list(getattr(session, "messages", None) or [])
    # (THE LATEST WORD ON THE ANALYSIS WINS, as the part check reads it: a session whose analysis changed after its
    # check carries the old one in its purpose until the new plan is pressed)
    reading = pm.reading_for(messages)
    if not reading.route and str(getattr(session, "purpose", "") or ""):
        return EARLY_CFD if cfd_path(session) else EARLY_FEA if solid_path(session) else None
    if reading.route == pm.ROUTE_FEA:
        return EARLY_FEA if pm.solid_fea(reading, messages) and _stage_says_solid(session) else None
    if reading.route == pm.ROUTE_FLOW:
        if not CE.engineer_upload(ref):
            return None
        return EARLY_CFD if reading.topology in ("external", "internal") else EARLY_UNSAID
    return None if reading.route else EARLY_UNSAID


def mark_early(session_id: str, route: str | None) -> None:
    """The route this turn is asked on, kept for the turn (None: the plan step or after it). Never raises."""
    from meshpipeline.artifact_keys import engineer_chat_key
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / EARLY
            p.write_text(json.dumps({"route": "plan" if route is None else str(route), "at": time.time()}),
                         encoding="utf-8")
            get_object_store().upload_file(local_path=p, object_key=engineer_chat_key(str(session_id), EARLY),
                                           content_type="application/json")
    except Exception:  # noqa: BLE001 - the turn then plans as before
        logger.warning("engineer chat: the early route was not kept - session=%s", session_id, exc_info=True)


def purpose_unsaid(session_id: str) -> bool:
    """Whether this part's last turn was asked before the user said what the mesh is for: no plan, no card."""
    from meshpipeline.artifact_keys import engineer_chat_key
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        got = json.loads(get_object_store().get_bytes(object_key=engineer_chat_key(str(session_id), EARLY)))
    except Exception:  # noqa: BLE001 - none kept: as before
        return False
    return isinstance(got, dict) and got.get("route") == EARLY_UNSAID


# ------------------------------------------------------------------------------------------------------- the owed
def _key(session_id: str) -> str:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), OWED)


def owed(session_id: str) -> dict | None:
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        got = json.loads(get_object_store().get_bytes(object_key=_key(session_id)))
    except Exception:  # noqa: BLE001 - nothing owed
        return None
    return got if isinstance(got, dict) else None


#: what the engineer is doing now, beside the reply slot (never in it: a status line can never overwrite a newer
#: message's slot)
DOING = "doing.json"


def _doing_key(session_id: str) -> str:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), DOING)


def doing_now(session_id: str, key: str) -> str:
    """The status line of message `key`'s turn ('' when none, or it is another message's)."""
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        got = json.loads(get_object_store().get_bytes(object_key=_doing_key(session_id)))
    except Exception:  # noqa: BLE001 - nothing said yet
        return ""
    return str(got.get("doing") or "") if isinstance(got, dict) and got.get("key") == key else ""


def _write_doing(session_id: str, key: str, words: str) -> None:
    from meshpipeline.contracts.object_storage import get_object_store
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / DOING
        p.write_text(json.dumps({"key": key, "doing": words}), encoding="utf-8")
        get_object_store().upload_file(local_path=p, object_key=_doing_key(session_id),
                                       content_type="application/json")


def _write_owed(session_id: str, row: dict) -> None:
    from meshpipeline.contracts.object_storage import get_object_store
    store = get_object_store()
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / OWED
        p.write_text(json.dumps(row), encoding="utf-8")
        store.upload_file(local_path=p, object_key=_key(session_id), content_type="application/json")


def plan_of(session_id: str) -> str:
    """The engineer's own plan for the card (its last reply's plan), '' when it has given none."""
    got = owed(session_id) or {}
    return str(got.get("plan") or "")


#: WHETHER THE USER HAS SEEN A PLAN OF OPUS'S (dev, 18 Dec, session 518ad6c4: "Proceed" typed while Opus was still on
#: its first answer started a plain mesh nobody had been shown). card_state's values:
UP = "up"                  # a plan was given: Proceed has something to build
THINKING = "thinking"      # Opus is working and no plan has been given yet
FAILED = "failed"          # its turn failed (or is stuck past its limit) and no plan has been given yet
ANSWERED = "answered"      # it answered without a plan (a question of its own, or another kind of card)
NOT_ASKED = "not_asked"    # it was never asked in this conversation
UNKNOWN = "unknown"        # the record cannot be read: the caller keeps the old behaviour


def _has_card(row: dict) -> bool:
    return bool(row.get("card") or row.get("plan") or (row.get("status") == "done" and row.get("proceed")))


def overdue(row: dict) -> bool:
    return time.time() - float(row.get("since") or 0.0) > TALK_LIMIT_S + 120


def card_state(session_id: str) -> str:
    """Where Opus's first plan stands in this conversation (the values above). Never raises."""
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store
    try:
        row = json.loads(get_object_store().get_bytes(object_key=_key(session_id)))
    except ObjectNotFound:
        return NOT_ASKED
    except Exception:  # noqa: BLE001 - unreadable
        return UNKNOWN
    if not isinstance(row, dict):
        return UNKNOWN
    if _has_card(row):
        return UP
    status = str(row.get("status") or "")
    if status == "thinking":
        return FAILED if overdue(row) else THINKING
    return FAILED if status == "failed" else ANSWERED


def answering(session_id: str) -> bool:
    """Whether Opus is on a turn's answer now (its reply slot thinking, not overdue). A message sent meanwhile waits for
    it (hold): asked at once it took the slot, and the answer before it was lost - its poll said "gone" (live walk, 19
    Dec: three messages in 11 s on a delivered mesh). Never raises."""
    try:
        now = owed(str(session_id)) or {}
        return now.get("status") == "thinking" and not overdue(now)
    except Exception:  # noqa: BLE001 - unknown: the message is asked at once, as before
        return False


def no_card_yet(session_id: str) -> bool:
    """True when no plan of Opus's has ever been up here: no Proceed is shown and none is taken."""
    return card_state(session_id) not in (UP, UNKNOWN)


# ------------------------------------------------------------------------------ a message sent before the first answer
#: THE MESSAGE THAT WAITS (one object beside the reply slot): sent while Opus was still on its first answer. It goes to
#: Opus once that answer is in the conversation, with whatever card it put up; the first answer is never dropped for it.
WAITING = "waiting.json"
#: the status line of a message that waits
WAITING_WORDS = "Finishing my answer to your last message, then I'll read this…"
#: how long a message taken out of the wait may be on its way to the queue before it counts as lost
HANDED_S = 60.0


def waiting(session_id: str) -> dict | None:
    from meshpipeline.artifact_keys import engineer_chat_key
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        got = json.loads(get_object_store().get_bytes(object_key=engineer_chat_key(str(session_id), WAITING)))
    except Exception:  # noqa: BLE001 - nothing waits
        return None
    return got if isinstance(got, dict) and got.get("key") else None


def _write_waiting(session_id: str, row: dict) -> None:
    from meshpipeline.artifact_keys import engineer_chat_key
    from meshpipeline.contracts.object_storage import get_object_store
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / WAITING
        p.write_text(json.dumps(row), encoding="utf-8")
        get_object_store().upload_file(local_path=p, object_key=engineer_chat_key(str(session_id), WAITING),
                                       content_type="application/json")


def _image_rows(images) -> list[dict]:
    return [{k: r.get(k) for k in ("id", "kind", "mime", "name")} for r in images or ()
            if isinstance(r, dict) and r.get("kind") == "image"]


def hold(session_id: str, *, text: str, faces=(), images=(), context: dict | None = None) -> str:
    """Keep this message until Opus's answer in progress is in; the key the console polls. More than one goes to Opus
    together, in order. '' when it could not be kept."""
    from meshpipeline.application import chat_extras as CX
    sid = str(session_id)
    row = {"text": str(text or ""), "faces": [dict(f) for f in faces or ()], "images": _image_rows(images),
           "context": CX.clean_context(context)}
    before = waiting(sid)
    going = str((owed(sid) or {}).get("key") or "")
    rows = [*(before["rows"] if before and not before.get("sent") and before.get("after") == going else []), row]
    key = uuid.uuid4().hex
    try:
        _write_waiting(sid, {"key": key, "after": going, "rows": rows, "at": time.time()})
    except Exception:  # noqa: BLE001 - the caller answers plainly
        logger.warning("engineer chat: a message sent before the first answer was not kept - session=%s", sid,
                       exc_info=True)
        return ""
    logger.info("engineer chat: the message waits for Opus's first answer - session=%s", sid)
    return key


def waiting_ready(session_id: str) -> dict | None:
    """The waiting message whose turn it is: the answer it waited for has ended. None otherwise."""
    got = waiting(session_id)
    if got is None or got.get("sent"):
        return None
    now = owed(session_id) or {}
    if now.get("key") == got.get("after") and now.get("status") == "thinking" and not overdue(now):
        return None
    return got


def take_waiting(session_id: str) -> dict | None:
    """The waiting message, handed over once (the caller holds the session's lock). The answer it waited for is kept
    beside it, so a page that has not fetched that answer yet still gets it."""
    got = waiting_ready(session_id)
    if got is None:
        return None
    before = owed(session_id) or {}
    _write_waiting(session_id, {**got, "sent": time.time(), "answer": before})
    return got


def waited_for_answer(session_id: str, key: str) -> bool:
    """Whether message `key` was sent while Opus was still on the answer before it."""
    got = waiting(session_id) or {}
    return bool(key) and got.get("key") == key and bool(got.get("sent"))


def drop_waiting(session_id: str) -> None:
    """The waiting message is not sent to Opus (the part check was opened again by the answer it waited for)."""
    got = waiting(session_id)
    if got is not None:
        _write_waiting(session_id, {**got, "dropped": True})


# --------------------------------------------------------------------------------------------------- the API side
def ask(session, *, owner_id: str, text: str, faces: list | tuple = (), images: list | tuple = (),
        running: bool = False, job_id: str = "", context: dict | None = None, kind: str | None = None,
        first: bool = False, key: str = "") -> str:
    """Queue one talk turn for this message; the key the console polls. '' when it could not be queued. `faces`:
    the faces picked with it (the face map's id, label and signature); `images`: the pictures pasted or attached
    with it (the session's attachment rows - the worker reads their bytes); `running`: a run is going - the engineer
    answers from the record as it stands and the record is not written (the run owns it). `context`: what the
    workspace's chip said the message is about (contract 8.3); the turn reads it through the turn_context hook.
    `kind`: a turn nobody typed (package 05's "study round": the lead Opus woken after a round). Its words are never
    shown as the user's, it never touches the reply slot of the user's own messages, and its reply is kept in the
    conversation by itself (keep_unasked), with its steps and cards, whether or not a page is watching.
    `first`: the plan's first turn - nothing of an earlier plan is carried. `key`: the key the console polls already (a
    message that waited)."""
    from meshpipeline.application import chat_extras as CX
    from meshpipeline.contracts.geometry_check import enqueue_engineer_talk
    from meshpipeline.contracts.geometry_source import GeometrySourceRef

    row = getattr(session, "geometry_source", None)
    source = GeometrySourceRef.from_row(row).to_payload() if row is not None else None
    waited, key = bool(key), key or uuid.uuid4().hex
    before = {} if first else owed(str(session.id)) or {}
    ctx = CX.clean_context(context)
    if kind:
        return _ask_unasked(session, owner_id=owner_id, text=text, kind=str(kind), key=key, ctx=ctx)
    if before.get("key") and before.get("status") in ("done", "failed") and not waited:
        # THE ANSWER KEEPS ITS QUESTION (8.8): when the last turn ended on a question, these words answer it
        try:
            CX.keep_answer(str(session.id), str(before["key"]), str(text or ""))
        except Exception:  # noqa: BLE001 - the message still goes
            logger.info("engineer chat: the answer was not kept - session=%s", session.id, exc_info=True)
    try:
        _write_owed(str(session.id), {"key": key, "status": "thinking", "since": time.time(),
                                      "plan": before.get("plan") or "", **({"card": True} if _has_card(before) else {}),
                                      **({"context": ctx} if ctx else {}),
                                      **({"job_id": str(job_id)} if running and job_id else {})})
        purpose, flow = purpose_of(session), flow_of(session)
        named = _named_of(session)
        ok = enqueue_engineer_talk(session_id=str(session.id), owner_id=str(owner_id), key=key, text=str(text or ""),
                                   faces=[dict(f) for f in faces or ()], source=source,
                                   **({"purpose": purpose} if purpose != "fea" else {}),
                                   **({"named": named} if named else {}),
                                   **({"flow": flow} if flow else {}),
                                   images=_image_rows(images),
                                   **({"running": True, "job_id": str(job_id or "")} if running else {}))
    except Exception:  # noqa: BLE001 - not queued: the caller answers plainly
        logger.warning("engineer chat: the talk turn was not queued - session=%s", session.id, exc_info=True)
        ok = False
    if not ok:
        _not_queued(str(session.id), key)
        return ""
    return key


def _named_of(session) -> list[dict]:
    """The faces the user named with a role on an FEA session (the intake's patches), for Opus to place: [] on any
    other session, or with none."""
    if purpose_of(session) == "cfd":
        return []
    from meshpipeline.engines.fea_engineer import named_roles
    return named_roles({"intake_patches": list(getattr(session, "intake_patches", None) or [])})


def _not_queued(session_id: str, key: str) -> None:
    """No worker has this turn: its slot says failed now, never "thinking" until the limit."""
    try:
        got = owed(session_id) or {}
        if got.get("key") == key and got.get("status") == "thinking":
            _write_owed(session_id, {**got, "status": "failed", "reply": NO_ANSWER})
    except Exception:  # noqa: BLE001 - the caller has answered plainly
        logger.warning("engineer chat: the turn not queued was not marked - session=%s", session_id, exc_info=True)


def _ask_unasked(session, *, owner_id: str, text: str, kind: str, key: str, ctx: dict | None) -> str:
    """A turn nobody typed, queued beside the user's own (its kind kept under its key, never in the reply slot)."""
    from meshpipeline.application import chat_extras as CX
    from meshpipeline.contracts.geometry_check import enqueue_engineer_talk
    from meshpipeline.contracts.geometry_source import GeometrySourceRef
    row = getattr(session, "geometry_source", None)
    source = GeometrySourceRef.from_row(row).to_payload() if row is not None else None
    try:
        CX.mark_unasked(str(session.id), key, kind, context=ctx)
        purpose, flow = purpose_of(session), flow_of(session)
        named = _named_of(session)
        ok = enqueue_engineer_talk(session_id=str(session.id), owner_id=str(owner_id), key=key, text=str(text or ""),
                                   faces=[], source=source, images=[],
                                   **({"purpose": purpose} if purpose != "fea" else {}),
                                   **({"named": named} if named else {}),
                                   **({"flow": flow} if flow else {}))
    except Exception:  # noqa: BLE001 - not queued: the caller is told
        logger.warning("engineer chat: an unasked turn was not queued - session=%s", session.id, exc_info=True)
        return ""
    return key if ok else ""


#: the turn the part's reading woke, beside the record: {"key": the engineer_reply key or None, "at"} (card_press.part_reading
#: gives the page the key with the reading's end, GET /chat/card part_reading.reply_key)
WAKE = "wake.json"


def keep_wake(session_id: str, key: str) -> None:
    """The wake turn's key (None when none was started), kept for the page, and the page told. Never raises."""
    try:
        import tempfile as _tf

        from meshpipeline.application import card_rule as CR
        from meshpipeline.artifact_keys import engineer_chat_key
        from meshpipeline.contracts.object_storage import get_object_store
        with _tf.TemporaryDirectory() as tmp:
            p = Path(tmp) / WAKE
            p.write_text(json.dumps({"key": key or None, "at": time.time()}), encoding="utf-8")
            get_object_store().upload_file(local_path=p, object_key=engineer_chat_key(str(session_id), WAKE),
                                           content_type="application/json")
        CR.push_changed(str(session_id))
    except Exception:  # noqa: BLE001 - the page shows the reply after a reload
        logger.warning("engineer chat: the wake turn's key was not kept - session=%s", session_id, exc_info=True)


def _went_on(row) -> str:
    """The check confirmed by the server once the part was read (application/check_by_itself), when nothing holds it;
    the key of the turn that followed it ("" when it was not confirmed now, or its turn gave no key)."""
    from meshpipeline.application import check_by_itself as CB
    from meshpipeline.application.engineer_part import _in_own_loop
    org = getattr(row, "organization_id", None)
    try:
        got = _in_own_loop(lambda: CB.confirm_if_free(row.id, str(row.owner_id), str(org) if org else "",
                                                      go_on=True), timeout=CONFIRM_WAIT_S)
        nxt = got.get("next") if isinstance(got, dict) else None
        return str(nxt.get("engineer_reply") or "") if isinstance(nxt, dict) else ""
    except Exception:  # noqa: BLE001 - not confirmed now: Opus is told the part, as before
        logger.warning("engineer chat: the check did not go on by itself - session=%s", getattr(row, "id", ""),
                       exc_info=True)
        return ""


#: the most a confirmation by the server waits (the route waits up to ten seconds for a full reading, then its turn)
CONFIRM_WAIT_S = 120.0


def wake_reading(session_id: str, state: str) -> bool:
    """One turn nobody typed, now the part's reading has ended (application/engineer_part._wake_if_asked): Opus makes or
    updates the plan, or says the part could not be read. Not while a run is going (the run owns the record, and read
    the part itself) nor once the conversation is no longer the engineer's. False when not started."""
    from meshpipeline.application.engineer_part import _in_own_loop

    async def load():
        from meshpipeline.application.engineer_followup import _job, _own_db
        from meshpipeline.persistence.job_state import TERMINAL_STATES
        from meshpipeline.persistence.repositories.session_repository import SessionRepository
        async with _own_db() as db:
            row = await SessionRepository().get_internal(db, uuid.UUID(str(session_id)))
            job = await _job(db, str(row.job_id)) if row is not None and getattr(row, "job_id", None) else None
            return row, job is not None and job.status not in TERMINAL_STATES
    key = ""
    try:
        row, going = _in_own_loop(load)
        # (before the plan step too: Opus answers from the upload on, and the part read is its to tell - 18 Dec)
        if row is not None and not going and (applies(row) or early_route(row) is not None):
            # THE PART CHECK GOES ON BY ITSELF (19 Dec): read, and nothing holding it, the check is confirmed as the
            # page would - its own turn is Opus's answer now (application/check_by_itself), else Opus is told the part
            key = _went_on(row) if state == "done" else ""
            key = key or str(ask(row, owner_id=str(row.owner_id), kind=PART_READ_KIND,
                                 text=PART_READ_TEXT if state == "done" else PART_NOT_READ_TEXT) or "")
    finally:
        keep_wake(session_id, key)          # (with no turn too: the page stops waiting for one)
    return bool(key)


async def keep_unasked(session_id, *, session_repo, db_factory, messages=None) -> int:
    """THE REPLIES OF TURNS NOBODY TYPED, kept in the conversation (by the history read and before a new message):
    each finished one not yet kept, in the order they ended. How many were kept now."""
    from meshpipeline.agents.intake import message as msg
    from meshpipeline.application import chat_extras as CX
    done = await asyncio.to_thread(CX.unasked_done, str(session_id))
    if not done:
        return 0
    have = {str(m.get("reply_key")) for m in messages or [] if isinstance(m, dict) and m.get("reply_key")}
    kept = 0
    for row in done:
        if row["key"] in have or not row.get("reply"):
            continue
        if await msg.keep_reply_once(session_id, str(row["reply"]), key=row["key"], by="mesh_engineer",
                                     session_repo=session_repo, db_factory=db_factory):
            kept += 1
    return kept


#: a message sent during a run that could not be kept beside it (the store refused it)
NOT_KEPT = ("Your message could not be kept for this run, so it will not be built. Please send it again once the run "
            "has ended.")
#: how long after its run ended a message's follow-up is waited for when the run's end never said it was dealt with
#: (a worker killed outright): the console then stops asking; the message stays for the next run
FOLLOWUP_GIVE_UP_S = 15 * 60


async def followup(session_id, key: str, *, messages, db_factory) -> dict | str | None:
    """What became of the run a message was sent during (review 4: the console asks on the reply's own poll until it
    is settled, never a separate timer): "waiting" while the run goes, is parked on a question, or its end has not
    dealt with the message yet; the line the end said about it ({"line", "job_id", "change_of"}) once it has; None
    when there is nothing to wait for (not a mid-run message, nothing kept, or the message went into the run's own
    mesh)."""
    got = await asyncio.to_thread(owed, str(session_id)) or {}
    if got.get("key") != key or not got.get("job_id"):
        return None
    if str(got.get("status") or "") == "thinking":
        return "waiting"
    note, job = str(got.get("note") or ""), str(got.get("job_id"))
    if not note:
        return None
    for m in reversed(list(messages or [])):
        if (isinstance(m, dict) and m.get("role") == "assistant" and str(m.get("followup_of") or "") == job
                and note in [str(i) for i in m.get("followup") or []]):
            return {"line": str(m.get("content") or ""), "job_id": m.get("job_id") or None,
                    "change_of": m.get("change_of") or None}
    from meshpipeline.engineer import record as REC
    if await asyncio.to_thread(REC.settled, str(session_id), job):
        return None
    from meshpipeline.persistence.job_state import TERMINAL_STATES
    from meshpipeline.persistence.models import SimulationJob
    async with db_factory() as db:
        row = await db.get(SimulationJob, uuid.UUID(job))
    if row is None:
        return None
    ended = getattr(row.status, "value", row.status) in {s.value for s in TERMINAL_STATES}
    at = getattr(row, "updated_at", None)
    if ended and at is not None and time.time() - at.timestamp() > FOLLOWUP_GIVE_UP_S:
        return None
    return "waiting"


async def collect(session_id, key: str, *, session_repo, db_factory) -> dict:
    """The reply owed to message `key`: {"status": "thinking"} while the engineer works; once done, the reply is kept
    in the conversation (once) and handed back with the plan."""
    got = await asyncio.to_thread(owed, str(session_id)) or {}
    if got.get("key") != key:
        from meshpipeline.application import chat_extras as CX
        held = await asyncio.to_thread(waiting, str(session_id)) or {}
        if held.get("key") == key and (not held.get("sent") or time.time() - float(held["sent"]) < HANDED_S) \
                and not held.get("dropped"):
            return {"status": "thinking", "doing": WAITING_WORDS}
        answered = held.get("answer") or {}
        mine = bool(held.get("sent")) and answered.get("key") == key
        un = answered if mine else await asyncio.to_thread(CX.unasked, str(session_id), key)
        if un is None:
            return {"status": "gone"}
        if not un.get("reply"):
            # (a turn nobody typed, still working: its status line as for any other)
            words = await asyncio.to_thread(doing_now, str(session_id), key)
            return {"status": "thinking", **({"doing": words} if words else {})}
        got = {**un, "key": key, "plan": "", "card": _has_card(un) or not mine}
    status = str(got.get("status") or "")
    if status == "thinking":
        if overdue(got):
            status, got = "failed", {**got, "reply": NO_ANSWER}
        else:
            # (with what it is doing now, in the tool's own plain words: the page's status line)
            words = await asyncio.to_thread(doing_now, str(session_id), key)
            return {"status": "thinking", **({"doing": words} if words else {})}
    reply = str(got.get("reply") or "") or NO_ANSWER
    if reply == NO_ANSWER and not _has_card(got):
        reply = NO_PLAN_YET
    from meshpipeline.agents.intake import message as msg
    await msg.keep_reply_once(session_id, reply, key=key, by="mesh_engineer", session_repo=session_repo,
                              db_factory=db_factory)
    from meshpipeline.application import chat_extras as CX
    extras = await asyncio.to_thread(CX.for_reply, str(session_id), key)
    return {"status": "done" if status == "done" else "failed", "reply": reply, "plan": str(got.get("plan") or ""),
            # (the turn's steps, cards and answered question: the page draws them now, as a reload would)
            **extras,
            # (the words that streamed were not the words kept: the page replaces the bubble and says so)
            **({"corrected": True} if got.get("corrected") else {})}


# ------------------------------------------------------------------------------------------------ the worker side
def _picks(faces: list, text: str) -> list[dict]:
    """The picked faces as the engineer's scene takes them: matched to its own faces by area and centre (the face
    map's signature), the console's id only when no signature came."""
    from meshpipeline.engines.fea_engineer import _face_id
    out = []
    for f in faces or []:
        if not isinstance(f, dict) or not str(f.get("id") or ""):
            continue
        row = {"label": str(f.get("label") or ""), "picked_as": str(f["id"]), "said_with": text}
        if isinstance(f.get("sig"), dict):
            row["sig"] = f["sig"]
        else:
            row["face"] = _face_id(f.get("id"))
        out.append(row)
    return out


def _pictures(session_id: str, images: list) -> list[dict]:
    """The bytes of the pictures sent with a message (the object store), [{name, mime, data}]; one that cannot be
    read now is left out - the words still go."""
    from meshpipeline.contracts.object_storage import get_object_store
    from meshpipeline.contracts.user_pictures import MIMES, attachment_key
    out = []
    for r in images or []:
        mime = str((r or {}).get("mime") or "")
        if mime not in MIMES or not str((r or {}).get("id") or ""):
            continue
        try:
            data = get_object_store().get_bytes(object_key=attachment_key(session_id, str(r["id"]), "file"))
        except Exception:  # noqa: BLE001 - said without it
            logger.warning("engineer chat: picture %s could not be read", r.get("id"))
            continue
        out.append({"name": str(r.get("name") or ""), "mime": mime, "data": data})
    return out


class _Said(Exception):
    """The turn's reply is already set (a message during a run the store refused): nothing more is run."""


def _early_note(here: Path, text: str, faces: list, pictures: list[dict]) -> dict:
    """A message sent during a run as the run reads it, before any answer: its words, its picks (matched to the
    part's faces the way the talk matches them) and its pasted pictures, written into here/pictures for the slot."""
    nid = f"m{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
    picks = _picks(faces, text)
    try:
        from meshpipeline.engineer.scene import Scene
        scene = here / "scene" / "scene.json"
        if picks and scene.exists():
            sc = Scene(scene)
            picks = [sc.describe_pick(p) for p in picks]
    except Exception:  # noqa: BLE001 - the picks go as the console named them
        logger.info("engineer chat: the picks were not matched before the answer", exc_info=True)
    names = []
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
    for i, im in enumerate(pictures or [], 1):
        if im.get("mime") in ext and isinstance(im.get("data"), bytes | bytearray):
            (here / "pictures").mkdir(parents=True, exist_ok=True)
            name = f"user_{nid}_{i}.{ext[im['mime']]}"
            (here / "pictures" / name).write_bytes(bytes(im["data"]))
            names.append(name)
    now = round(time.time(), 3)
    user = {"role": "user", "text": text, "time": now, "mode": "talk",
            **({"picks": picks} if picks else {}), **({"pictures": names} if names else {})}
    return {"id": nid, "time": now, "words": text, "picks": picks, "pictures": names, "answer": "", "chat": [user]}


def _where_it_goes(session_id: str, note_id: str, job_id: str) -> str:
    """Where a message kept during run `job_id` goes, as the user is told: "this" mesh (its first build has not
    started: the run reads it before that build) or the "next" run (the first build had started, or the run is
    over) - settled once with the run (record.decide_midrun). "" when it cannot be told."""
    from meshpipeline.engineer import record as REC
    if not job_id:
        return ""
    try:
        if REC.run_over(session_id, job_id):
            return "next"
        if REC.building(session_id, job_id):
            return REC.decide_midrun(session_id, note_id, "next", job_id)
        return "this"
    except Exception:  # noqa: BLE001 - said without the promise
        logger.info("engineer chat: where a message goes was not read", exc_info=True)
        return ""


def run_talk(*, session_id: str, owner_id: str, key: str, text: str, faces: list | None = None,
             source: dict | None = None, images: list | None = None, running: bool = False,
             job_id: str = "", purpose: str = "fea", behind_own_s: float = 0.0, named: list | None = None,
             flow: dict | None = None) -> dict:
    """THE WORKER'S STEP: the record brought back, the part read (once per conversation), one talk turn, the record
    stored again and the reply owed written. `behind_own_s`: how long it waited for this chat's own earlier message
    (kept with the timings). Never raises: a turn that fails owes the plain NO_ANSWER line."""
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.engineer import record as REC

    root = Path(rtcfg.JOBS_DIR) / str(session_id)
    root.mkdir(parents=True, exist_ok=True)
    here = Path(tempfile.mkdtemp(prefix="engineer-talk-", dir=root))
    row = {"key": key, "status": "failed", "reply": NO_ANSWER, "since": time.time(),
           **({"job_id": str(job_id)} if running and job_id else {})}
    from meshpipeline.contracts import chat_push
    said = {"doing": "", "at": 0.0}

    from meshpipeline.application import chat_extras as CX

    def doing(words: str) -> None:
        # THE STATUS LINE while it works (Areen, 15 Dec): the tool's own plain words, pushed at once and kept beside
        # the reply slot (never in it) for a page that polls - at most one write a second
        if words:
            # (and kept as the turn's step line, said done: the history shows it after the turn, spec F2)
            CX.add_step(str(session_id), key, words)
        if not words or words == said["doing"]:
            return
        said["doing"] = words
        chat_push.publish(str(session_id), key, chat_push.THINKING, words)
        if time.time() - said["at"] < 1.0:
            return
        said["at"] = time.time()
        try:
            _write_doing(str(session_id), key, words)
        except Exception:  # noqa: BLE001 - a status line never stops the turn
            logger.info("engineer chat: a status line was not kept - session=%s", session_id, exc_info=True)

    # HOW LONG THE MESSAGE WAITED before this worker took it (live run 3, 15 Dec: the engineer's first call came 38.9 s
    # after Send - the intake's own turn and the queue, none of it in the record): kept as a timing line with the
    # record's restore, beside the model calls
    started = time.time()
    queued = owed(str(session_id)) or {}
    waited = started - float(queued["since"]) if queued.get("key") == key and queued.get("since") else None
    # A TURN NOBODY TYPED (package 05's study round): kept in its own slot, never the user's reply slot
    unasked = CX.unasked(str(session_id), key)
    context = (unasked or {}).get("context") if unasked is not None else (
        queued.get("context") if queued.get("key") == key else None)
    # THIS TURN'S EXTRAS (spec F2): its steps and cards kept beside the reply, the message's context read into the turn
    CX.begin_turn(str(session_id), key, context)
    try:
        REC.restore(str(session_id), here)
        pictures = _pictures(str(session_id), list(images or []))
        kept, into = None, ""
        if running:
            # STORED THE MOMENT IT IS SENT (live run 4, 16 Dec: kept only after the 13-20 s answer, a message sent 6 s
            # after Proceed missed a first build that had not started): the words, picks and pasted pictures go into
            # their slot now, where the run reads them before its first build; the answer is kept beside it after
            kept = _early_note(here, text, list(faces or []), pictures)
            why: list[str] = []
            if not REC.add_midrun(here, str(session_id), kept, why=why):
                # NOT KEPT (the store refused it): said now and alone, with no answer that would promise it a build
                row.update(status="done", reply=NOT_KEPT, not_kept_why="; ".join(why) or "unknown")
                raise _Said
            into = _where_it_goes(str(session_id), str(kept["id"]), str(job_id or ""))
            # (the console waits on this message's run: engineer_chat.followup)
            row["note"] = str(kept["id"])

        def shown(reply: str, plan: str, proceed: bool, corrected: bool = False) -> None:
            # THE CHECKED REPLY AT ONCE (live run 4, 16 Dec): written and pushed the moment the engineer's reply passed
            # its checks - the record is stored after, and the turn's end writes the same row again
            if not reply:
                return
            row.update(status="done", reply=reply, plan=plan if not running else "",
                       proceed=bool(proceed) and not running)
            if corrected:
                row["corrected"] = True
            if unasked is not None:
                return             # (its own slot is written once, at the turn's end)
            current = owed(str(session_id)) or {}
            if current.get("key") in (None, key):
                _write_owed(str(session_id), {**row, "plan": row.get("plan") or current.get("plan") or "",
                                              **({"card": True} if current.get("card") else {})})
                chat_push.publish(str(session_id), key, chat_push.DONE)
        # (pushed only: the first tool's own line is the one a polling page keeps)
        chat_push.publish(str(session_id), key, chat_push.THINKING, "Reading your message…")
        try:
            from meshpipeline.engineer.ports import TIMINGS, keep_row
            keep_row({"role": "before_engineer", "key": key,
                      "queue_wait_s": round(waited - behind_own_s, 2) if waited is not None else None,
                      "behind_own_message_s": behind_own_s,
                      "restore_s": round(time.time() - started, 2)}, here / TIMINGS)
        except Exception:  # noqa: BLE001 - a timing line never stops the turn
            logger.info("engineer chat: the wait was not kept - session=%s", session_id, exc_info=True)
        turn = _talk(here, session_id=str(session_id), owner_id=owner_id, text=text,
                     faces=list(faces or []), source=source, images=pictures,
                     running=running, on_tool=doing, into=into, on_reply=shown,
                     on_live=lambda p: chat_push.publish_live(str(session_id), key, p),
                     purpose=purpose, context=context, named=list(named or []), flow=flow)
        reply, plan, note, proceed = asyncio.run(asyncio.wait_for(turn, timeout=TURN_STOP_S))
        if reply:
            row.update(status="done", reply=reply, plan=plan if not running else "",
                       proceed=bool(proceed) and not running)
        if running and kept is not None:
            # while a run is going the run owns the record: the message was kept beside it before the answer; the
            # answer (and the picked faces' picture) now joins it, and the record takes both in when the run ends
            if note:
                REC.add_answer(here, str(session_id), str(kept["id"]), str(note.get("answer") or ""),
                               list(note.get("chat") or []), list(note.get("pictures") or []),
                               about=str(note.get("about") or ""))
            note = kept
            # the run's engineer was already done when this was kept (the job was saving or uploading): its end has
            # looked for messages already, so this message's change is put on the card here (claimed once)
            if note and job_id and REC.run_over(str(session_id), str(job_id)):
                from meshpipeline.application.engineer_followup import after_run
                asyncio.run(after_run(str(job_id)))
        elif not running:
            REC.save(here, str(session_id))
        if not running and purpose == "fea":
            # (a part checked before it was FEA gets its walls measured for the panel: CAD work, for the geometry worker)
            from meshpipeline.application import geometry_check as GC
            from meshpipeline.contracts.geometry_check import enqueue_wall_measure
            if GC.walls_missing(str(session_id)):
                enqueue_wall_measure(session_id=str(session_id), owner_id=owner_id)
    except _Said:
        pass
    except Exception:  # noqa: BLE001 - said plainly; the plan stands
        logger.warning("engineer chat: the talk turn failed - session=%s", session_id, exc_info=True)
    finally:
        shutil.rmtree(here, ignore_errors=True)
        CX.end_turn(str(session_id), key)
    if unasked is not None:
        # its reply in its own slot, then the push: a page watching fetches it; one that is not finds it in the history
        try:
            CX.unasked_said(str(session_id), key, {k: row[k] for k in ("status", "reply") if k in row})
        except Exception:  # noqa: BLE001 - said in the log; the history then lacks this reply
            logger.warning("engineer chat: an unasked reply was not kept - session=%s", session_id, exc_info=True)
        last = owed(str(session_id)) or {}
        if unasked.get("kind") == PART_READ_KIND and row.get("plan") and last.get("status") == "done":
            # (the plan made once the part was read is the plan the chat holds, as if the last message had got it; a
            # newer message still being answered gives its own)
            _write_owed(str(session_id), {**last, "plan": row["plan"], "proceed": bool(row.get("proceed"))})
        chat_push.publish(str(session_id), key, row["status"])
        return {"status": row["status"]}
    current = owed(str(session_id)) or {}
    if current.get("key") in (None, key):
        # (a newer message's turn owns the slot: this answer is dropped, as the user has moved on)
        row.setdefault("plan", current.get("plan") or "")
        if current.get("card"):
            row["card"] = True
        _write_owed(str(session_id), row)
        # the checked reply is ready: the page fetches it now rather than at its next poll
        chat_push.publish(str(session_id), key, row["status"])
    return {"status": row["status"]}


#: what a command sets, as a card row's label when it applies to no place
_OP_WORDS = {"count_target": "Cell limit", "quality_limits": "Quality limits", "growth": "Growth", "elements": "Elements",
             "exports": "Export", "joints": "Joints", "flow": "Flow", "domain": "Domain", "engine": "Mesher",
             "layers": "Layers", "auto_refinement": "Refinement", "optimise": "Shape pass", "ground": "Ground"}


def _user_quotes(command: dict) -> list[str]:
    """The user's own words a command's numbers came from (its sources that quote the user)."""
    src = command.get("sources")
    found = [src] if isinstance(src, dict) and "from" in src else list((src or {}).values()) if isinstance(src, dict) \
        else []
    return list(dict.fromkeys(str(s.get("quote")).strip() for s in found
                              if isinstance(s, dict) and s.get("from") == "user" and str(s.get("quote") or "").strip()))


def _place(where: Any, names: dict[str, str]) -> str:
    """Where a command applies, in the user's terms: a named group, the whole part, or what it was called."""
    items = where if isinstance(where, (list, tuple)) else [where] if where else []
    said = []
    for w in items:
        w = w.get("name") or w.get("label") or "" if isinstance(w, dict) else str(w)
        word = "the whole part" if w == "all" else names.get(w, w)
        if word and word not in said:
            said.append(word)
    text = ", ".join(said)
    return text[:1].upper() + text[1:]


def requirement_rows(controls: list[dict] | None) -> list[list[str]]:
    """EVERY REQUIREMENT THE USER GAVE, A ROW EACH IN THEIR OWN WORDS (18 Dec: the card is the only place the list
    shows): each command whose numbers came from the user's words, labelled by the place it applies to (a named group,
    the whole part) or by what it sets ("Cell limit"). A later command on the same place and kind replaces the earlier."""
    controls = [c for c in controls or [] if isinstance(c, dict)]
    names: dict[str, str] = {}
    for c in controls:
        if c.get("op") == "group" and c.get("name"):
            for f in [*(c.get("faces") or []), *(c.get("parts") or [])]:
                names[str(f)] = str(c["name"])
    rows: dict[str, list[str]] = {}
    for c in controls:
        quotes = _user_quotes(c)
        if c.get("op") == "group" or not quotes:
            continue
        where = c.get("where") or c.get("faces") or c.get("parts")
        label = _place(where, names) or _OP_WORDS.get(str(c.get("op")), str(c.get("op") or "").replace("_", " ").capitalize())
        rows[json.dumps([c.get("op"), where], sort_keys=True, default=str)] = [label, "; ".join(quotes)[:200]]
    return list(rows.values())


def _plan_card(session_id: str, session, began: float) -> None:
    """OPUS'S PLAN IS THE CARD (Areen, 18 Dec: one live card, started only by its Proceed): what the record would build
    now - the plan told, the commands set, the mesher - changes the card in front in place; the same again leaves it as
    it is. A study, family or version card put up during this very turn is the newer one and stays, and so does one in
    front of a plan nothing has been said about since. A plan taken back takes its card back. Never raises."""
    from meshpipeline.application import card_rule as CR
    from meshpipeline.contracts.engine_text import without_tool_names
    from meshpipeline.engineer.session import _effective
    sid = str(session_id)
    try:
        s = session.s
        row = CR.front(sid)
        if not s.get("plan_to_build"):
            if row is not None and row.get("kind") == "plan" and row.get("state") == CR.WAITING:
                CR.withdraw(sid)
            return
        plan = str(s.get("card_plan") or "").strip()
        what = CR.finger(plan, sorted(_effective(s.get("controls") or [])), s.get("engine"), s.get("delivered"))
        if row is not None and row.get("kind") != "plan":
            if float(row.get("at") or 0.0) >= began:
                return
            if not session.t.get("plan_given") and row.get("last_plan") == what:
                return
        expect = s.get("expect_elements") or ()
        rows = [["Plan", without_tool_names(plan or str(session.t.get("reply") or "") or "The changes set in this chat")]]
        rows += requirement_rows(s.get("controls"))
        if len(expect) == 2:
            rows.append(["Expected cells", f"about {int(expect[0]):,} to {int(expect[1]):,}"])
        # (with a mesh delivered, Opus's next plan is a change to it: the card says so)
        title = CR.title("change", "the delivered mesh") if s.get("delivered") else CR.title("plan")
        # (its press names the run it changes, so the page holds that mesh as "being changed": card_press._start_plan)
        CR.put_up(sid, "plan", None, title, rows=rows, what=what,
                  **({"data": {CR.OF_DELIVERED: True}} if s.get("delivered") else {}))
    except Exception:  # noqa: BLE001 - the reply stands; the card in front is unchanged
        logger.warning("engineer chat: the plan's card was not brought up to date - session=%s", sid, exc_info=True)


async def _talk(here: Path, *, session_id: str, owner_id: str, text: str, faces: list,
                source: dict | None, images: list | None = None,
                running: bool = False, on_tool=None, into: str = "",
                on_reply=None, purpose: str = "fea", on_live=None,
                context: dict | None = None, named: list | None = None,
                flow: dict | None = None) -> tuple[str, str, dict | None, bool]:
    from meshpipeline.application.build_ledger import read_builds
    from meshpipeline.application.engineer_part import chat_part
    from meshpipeline.engineer.ports import TIMINGS, keep_row, router_checker, router_engineer
    from meshpipeline.engineer.session import EngineerSession
    from meshpipeline.engines import fea_engineer as FE

    # THE PART, AS FAR AS IT HAS BEEN READ (18 Dec): its reading began at the upload; until it lands, or when it failed,
    # the turn answers now from the facts there are, and says so - it never waits (application/engineer_part)
    began = time.time()
    part = await asyncio.to_thread(chat_part, here, session_id, owner_id, source, purpose, on_tool,
                                   **({"flow": flow} if flow else {}))
    keep_row({"role": "part", "seconds": round(time.time() - began, 2), **part.reading}, here / TIMINGS)
    route, name, check, step = part.route, part.name, part.check, part.upload
    session = EngineerSession(here, purpose=purpose, routes={name: route},
                              engineer=router_engineer(session_id, owner_id),
                              checker=router_checker(session_id, owner_id), final_check=check,
                              # (the workspace's tools and hooks know whose chat this is: engineer/ws_registry)
                              session_id=session_id)
    session.part_reading = part.reading
    session.on_tool = on_tool
    session.on_live = on_live
    # THE PART'S BUILDS (workspace A1): look_builds / look_build read the ledger's copy beside the record
    session.builds_of = lambda: read_builds(session_id)
    # ...and its looks read any build of the part by its number, a family's or a study's too (19 Dec)
    from meshpipeline.application.study_workers import ledger_entry
    session.ledger_build = lambda n: ledger_entry(session_id, n, here / "part_builds")
    # (nothing said yet of what the mesh is for: no plan, so no card - 18 Dec)
    unsaid = await asyncio.to_thread(purpose_unsaid, session_id)
    if on_reply is not None:
        # (the reply with what the plan card shows, as the turn's end would write it - the card first, so a page that
        # fetches the reply finds the card it speaks of)
        def said(text: str) -> None:
            if not running and not unsaid:
                _plan_card(session_id, session, began)
                from meshpipeline.application.started_claims import held_to_the_card
                text = held_to_the_card(text)
            from meshpipeline.contracts.user_notes import without_lead
            on_reply(without_lead(text), str(session.s.get("card_plan") or ""), bool(session.s.get("plan_to_build")),
                     bool(session.t.get("corrected")))
        session.on_reply = said
    read_before = str(session.s.get("part_reading") or "done")      # (where the last turn left it)
    if not session.s.get("scene_from") and step:
        session.s["scene_from"] = {"file": "upload", "sha256": FE._sha256(step)}
    from meshpipeline.contracts.user_notes import without_lead
    words = without_lead(text).strip() or FIRST_ASK     # (the app's own marks are never the user's words to Opus)
    if named and session.s.get("named_told") != list(named):
        # THE FACES THE USER NAMED WITH A ROLE (19 Dec): told once, and again when they change; Opus places them
        words += FE.named_said(list(named))
        session.s["named_told"] = list(named)
    # (the message's context: what the workspace's chip said it is about, kept in the turn as session.t["context"])
    ctx = {"context": context} if context else {}
    out = await session.talk(words, picks=_picks(faces, text), images=images, running=running, into=into, **ctx)
    session.save()
    if not running and not unsaid:
        _plan_card(session_id, session, began)       # (a turn that ended on a question has changed the plan too)
    if str(part.reading.get("state") or "done") != read_before:
        # (the reading moved on since the last turn: the page reads the card and the reading again - GET /chat/card)
        from meshpipeline.application import card_rule as CR
        CR.push_changed(session_id)
    if session.part_reading.get("state") != "done":
        shutil.rmtree(here / "scene", ignore_errors=True)      # (a stand-in is never kept as the conversation's part)
    reply = without_lead("\n\n".join(m for m in out.messages if m.strip()))
    if not running:
        from meshpipeline.application.started_claims import held_to_the_card
        reply = held_to_the_card(reply)
    return (reply, str(session.s.get("card_plan") or ""), (session.midrun_note() if running else None),
            bool(session.s.get("plan_to_build")))


__all__ = ["EARLY_CFD", "EARLY_FEA", "EARLY_UNSAID", "FIRST_ASK", "NO_ANSWER", "OWED", "PART_READ_KIND",
           "TALK_LIMIT_S", "UNSAID_LINE", "WAKE", "applies", "ask", "collect", "early_route", "keep_unasked", "mark_early", "owed",
           "plan_of", "purpose_unsaid", "requirement_rows", "run_talk", "solid_path", "wake_reading"]
