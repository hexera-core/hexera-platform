# Responsibility: The part a chat turn's engineer reads (17 Dec, Areen: "it needs to work for every file"): the session's upload, the geometry check's facts and stored skin, and what the check's pictures showed, gathered for engineer/part_input.ensure_scene - and the route for the job's purpose made from what it reads.
# Owns: TalkPart (the route, its name, the final check and the upload) and the check's skin written back as an STL.
# Boundaries: gathers and hands over; the reading ladder and its plain lines are engineer/part_input's. Never raises: a part that cannot be read, or is not read yet, leaves the turn answering from the facts there are.
# Read at upload: queue_preread (the upload, and the check's end) and preread (the worker's step) read the part into a scene kept beside the record; a talk turn takes it (chat_part, take_reading) or answers from the facts so far - it never waits.
# Collaborates with: application/engineer_chat (_talk, wake_reading), application/study_workers (talk_part), application/geometry_check (start_scout and the scout's end queue the reading; read_check), application/geometry_reuse (the same file again), application/geometry_materializer (session_upload_path), application/part_seen (load).
from __future__ import annotations

import base64
import contextlib
import json
import logging
import re
import shutil
import tarfile
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: the chat's status line while the part is read (never silence)
LOOKING = "Looking at the part…"
_SCENE_MEMBER = re.compile(r"^scene/[A-Za-z0-9_.-]+\.(json|npz)$")


@dataclass
class TalkPart:
    route: Any
    name: str
    check: Any
    upload: str
    #: where the part's reading stands: {"state": "done" | "running" | "failed", "why"}
    reading: dict[str, Any] = field(default_factory=lambda: {"state": "done"})


def _facts_now(session_id: str) -> tuple[dict | None, dict[str, Any]]:
    """The stored check, and its facts read in the unit in force now ({} while it has none)."""
    from meshpipeline.engineer import part_input as PI

    stored = _stored_check(session_id)
    facts = dict(stored.get("facts") or {}) if stored else {}
    # (the check's unit guess for a file that states none rides with its facts: part_input.unit_reading)
    guess = ((stored or {}).get("proposal") or {}).get("unit_inference")
    if guess and "unit_inference" not in facts:
        facts["unit_inference"] = guess
    # THE UNIT IN FORCE NOW: the one bound to the session (the user's, once set in the chat), never only the check's
    return stored, PI.in_unit(facts, bound_unit(session_id))


def _route_for(here: Path, session_id: str, owner_id: str, source: dict | None, purpose: str,
               flow: dict | None = None) -> tuple[Any, str, Any]:
    """(the maker of the purpose's route from a PartInput, the route's name, its final check). `flow`: a CFD session's
    flow through a part (engineer_chat.flow_of) - the hex core inside a part, with the openings the user approved."""
    kw: dict[str, Any] = {}
    if purpose == "cfd":
        # (the talk builds nothing: the run plans each hex core case from the run's staged body and state)
        from meshpipeline.engines import cfd_engineer as CE
        if CE.internal_flow(flow):
            from meshpipeline.engineer.routes.hexcore_internal import HexCoreInternal
            cls: Any = HexCoreInternal
            kw = {"state": dict(flow or {})}
        else:
            from meshpipeline.engineer.routes.hexcore import HexCore
            cls = HexCore
        name, check = "bodyfit", CE.final_check
    else:
        from meshpipeline.engineer.routes.gmsh_fea import GmshFea
        from meshpipeline.engines import fea_engineer as FE
        cls, name, check = GmshFea, "gmsh", FE.final_check

    def make_route(part: Any) -> Any:
        route = cls(part.path, part.unit_to_mm, **kw)
        route.part = part.job()
        # (set_unit: the user's unit, recorded where the check, the scene, a proposed run and the run all read it)
        route.unit_change = unit_changer(Path(here), session_id, source, purpose, owner_id=owner_id, flow=flow)
        return route
    return make_route, name, check


def talk_part(here: Path, session_id: str, source: dict | None, purpose: str = "fea",
              doing: Callable[[str], None] | None = None, *, fresh: bool = False, owner_id: str = "",
              flow: dict | None = None) -> TalkPart:
    """THE PART READ HERE AND NOW (the reading at upload, a study worker's build - never a chat turn, which uses
    chat_part): its scene read into `here` the best way that works (part_input.ensure_scene: the check's canonical
    file, else the next best reading, at last the check's facts alone), or taken from the finished reading of the
    upload unless `fresh`. `doing` gets the status line while the part is read. Never raises."""
    from meshpipeline.engineer import part_input as PI

    scene = Path(here) / "scene" / "scene.json"
    if fresh:
        shutil.rmtree(scene.parent, ignore_errors=True)
    upload = _upload(session_id, source)
    stored, facts = _facts_now(session_id)
    if not fresh and not scene.exists():
        if take_done(Path(here), session_id, source, facts.get("scale_to_m")):
            PI.with_check(scene, facts)
        elif doing is not None:
            doing(LOOKING)
    make_route, name, check = _route_for(here, session_id, owner_id, source, purpose, flow)
    route, _part = PI.ensure_scene(here, upload, facts, make_route,
                                   check_skin=lambda folder: _check_skin(stored, folder),
                                   understanding=_understanding(session_id))
    return TalkPart(route=route, name=name, check=check, upload=upload)


def chat_part(here: Path, session_id: str, owner_id: str, source: dict | None, purpose: str = "fea",
              doing: Callable[[str], None] | None = None, *, flow: dict | None = None) -> TalkPart:
    """THE PART A CHAT TURN ANSWERS FROM, AT ONCE (18 Dec, Areen: "until its read, the agent answers whatever it can"):
    the conversation's own scene, else the reading made since the upload (take_reading). While that reading runs, or
    when it failed, a scene of the facts there are so far: the file, the check's measurements, what the pictures showed
    - `reading` says which. The turn never reads the part and never waits for it; only when nobody else can (no
    worker is configured to) is it read here. Never raises."""
    from meshpipeline.engineer import part_input as PI

    here = Path(here)
    scene = here / "scene" / "scene.json"
    _stored, facts = _facts_now(session_id)
    kept = _loaded(scene)
    if kept.get("read_as") == "facts" or _other_unit(kept.get("scale_to_m"), facts.get("scale_to_m")):
        # (a stand-in, or the part in a unit that is no longer the file's)
        shutil.rmtree(here / "scene", ignore_errors=True)
    reading: dict[str, Any] = {"state": "done"}
    if not scene.exists():
        reading = take_reading(here, session_id, owner_id, source, facts.get("scale_to_m"))
        if reading["state"] == "here":
            return talk_part(here, session_id, source, purpose, doing, owner_id=owner_id, flow=flow)
    make_route, name, check = _route_for(here, session_id, owner_id, source, purpose, flow)
    if reading["state"] == "done":
        PI.with_check(scene, facts)
        upload = _upload(session_id, source)
        route, _part = PI.ensure_scene(here, upload, facts, make_route)
        return TalkPart(route=route, name=name, check=check, upload=upload)
    PI.facts_scene(here, facts, str(reading.get("why") or "still being read"), understanding=_understanding(session_id),
                   file=_file_facts(source, facts), still_reading=reading["state"] == "running")
    route = make_route(PI.PartInput("", PI.FACTS, 1.0, check_box_mm=PI.check_box_mm(facts)))
    return TalkPart(route=route, name=name, check=check, upload="", reading=reading)


def _file_facts(source: dict | None, facts: dict[str, Any]) -> dict[str, Any]:
    """What the upload itself says of the file: its name, its size, and its unit once one is in force."""
    src, out = dict(source or {}), {}
    if src.get("original_filename"):
        out["name"] = str(src["original_filename"])
    if src.get("size_bytes"):
        out["size_kb"] = round(int(src["size_bytes"]) / 1024.0, 1)
    if facts.get("scale_to_m"):
        from meshpipeline.contracts.geometry_units import SCALE_TO_METRES
        scale = float(facts["scale_to_m"])
        out["unit"] = min(SCALE_TO_METRES, key=lambda u: abs(SCALE_TO_METRES[u] / scale - 1.0)).value
    return out


def _loaded(scene: Path) -> dict[str, Any]:
    try:
        return dict(json.loads(Path(scene).read_text(encoding="utf-8")).get("loaded") or {})
    except (OSError, ValueError):
        return {}


def _other_unit(then: Any, now: Any) -> bool:
    """Whether a reading made at `then` metres per file unit (none: millimetres, the readers' own assumption) is not the
    one in force `now` (none: nobody has said)."""
    return bool(now) and abs(float(now) / (float(then) if then else 1e-3) - 1.0) > 1e-9


# ------------------------------------------------------------------------------------------ the unit in force
#: the most a talk turn waits on the database for the session's unit
UNIT_DB_S = 20.0


#: each opens a database connection of its own for one short question, and a chat worker runs a hundred turns at once
_DB_AT_ONCE = threading.BoundedSemaphore(8)


def _in_own_loop(make: Callable[[], Any], timeout: float = UNIT_DB_S) -> Any:
    """Run a coroutine on an event loop of its own, in a thread of its own (a talk turn's reading runs in a thread;
    the pre-read in a worker): the database engine is made and closed on that loop, a few at a time (_DB_AT_ONCE)."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    with _DB_AT_ONCE, ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(make())).result(timeout=timeout)


def bound_unit(session_id: str) -> dict | None:
    """The unit the session's file is read in now, as the run reads it - {unit, scale_to_metres, basis} of the
    interpretation bound to the session (the user's once confirmed or changed: application/unit_change) - or None when
    none is bound or it cannot be read (logged: the check's own unit stands)."""
    async def read() -> dict | None:
        from meshpipeline.application.engineer_followup import _own_db
        from meshpipeline.persistence.repositories.geometry_interpretation_repository import (
            GeometryInterpretationRepository,
        )
        from meshpipeline.persistence.repositories.session_repository import SessionRepository

        async with _own_db() as db:
            row = await SessionRepository().get_internal(db, uuid.UUID(str(session_id)))
            iid = getattr(row, "geometry_interpretation_id", None) if row is not None else None
            if row is None or not iid:
                return None
            org = getattr(row, "organization_id", None)
            got = await GeometryInterpretationRepository().get_for_owner(
                db, iid, str(row.owner_id), organization_id=str(org) if org else "")
            if got is None:
                return None
            return {"unit": getattr(got.unit, "value", str(got.unit)), "scale_to_metres": float(got.scale_to_metres),
                    "basis": getattr(got.basis, "value", str(got.basis))}
    try:
        return _in_own_loop(read)
    except Exception:  # noqa: BLE001 - the check's unit stands
        logger.info("engineer part: the session's unit was not read - the check's stands - session=%s", session_id,
                    exc_info=True)
        return None


async def _change_unit(session_id: str, unit: Any) -> dict[str, Any]:
    """Record `unit` as the user's for the session's file: the intake authority's own unit change
    (agents/intake/message.engineer_unit_change - the session's row lock, application/unit_change.change_unit, a run
    proposed in the old unit withdrawn), on a database engine of this loop's own. What happened, for Opus to say."""
    from meshpipeline.agents.intake.message import engineer_unit_change
    from meshpipeline.application.engineer_followup import _own_db
    from meshpipeline.persistence.repositories.session_repository import SessionRepository

    got = await engineer_unit_change(uuid.UUID(str(session_id)), unit, session_repo=SessionRepository(),
                                     db_factory=_own_db)
    if "refused" in got:
        return got
    change = got.get("change")
    if change is None:
        return {"changed": False, "unit": unit.value,
                "says": f"the file was read in {unit.value} already; it is now recorded as the user's unit"}
    out: dict[str, Any] = {"changed": True, "from": change.old_unit, "to": change.new_unit, "says": change.reply()}
    if change.longest_new_m:
        out["longest_now_mm"] = round(change.longest_new_m * 1000.0, 4)
    if change.approval_withdrawn:
        out["proposed_run_withdrawn"] = True
    return out


def unit_changer(here: Path, session_id: str, source: dict | None, purpose: str, *,
                 owner_id: str = "", flow: dict | None = None) -> Callable[[str], dict[str, Any]]:
    """What the engineer's set_unit calls: the unit recorded as the user's (_change_unit), then the part as it stands in
    the new unit (chat_part: it is read again in the background) - the result says what changed and carries the new
    route as "route" and where the reading stands as "part_reading". Never raises."""
    def change(unit: str) -> dict[str, Any]:
        from meshpipeline.contracts.geometry_units import LengthUnit
        try:
            want = LengthUnit(str(unit or "").strip())
        except ValueError:
            return {"refused": f"'{unit}' is not a unit the file can be read in (mm, cm, m or in)"}
        try:
            got = _in_own_loop(lambda: _change_unit(session_id, want))
        except Exception as exc:  # noqa: BLE001 - nothing changed; said
            logger.warning("engineer part: the unit was not changed - session=%s", session_id, exc_info=True)
            return {"refused": f"the unit could not be recorded just now ({type(exc).__name__}): nothing changed"}
        if got.get("changed"):
            shutil.rmtree(Path(here) / "scene", ignore_errors=True)
            part = chat_part(Path(here), session_id, owner_id, source, purpose, flow=flow)
            got["route"], got["part_reading"] = part.route, part.reading
            logger.info("engineer part: the unit changed %s -> %s, the part's reading in it: %s - session=%s",
                        got.get("from"), got.get("to"), part.reading["state"], session_id)
        return got
    return change


# ------------------------------------------------------------------------------------------ read at upload
# THE MARKER beside the record (preread.json: the file's sha, the state, when it began, its beat, the unit it was read
# in) says where the one reading of an upload stands: queued -> reading -> done | failed, or waits_check (nothing could
# be read yet and the check, whose stored skin is the next best reading, has not finished).
#: a reading says it is alive this often; one silent this long (its worker went away) is started again
BEAT_S = 20.0
BEAT_LOST_S = 90.0
#: one waiting in the queue this long was lost with its broker or worker, and is queued again
QUEUED_LOST_S = 900.0


def _preread_keys(session_id: str) -> tuple[str, str]:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), "preread.json"), engineer_chat_key(str(session_id), "preread.tar.gz")


def _asked_key(session_id: str) -> str:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), "preread-asked.json")


def _sha(source: dict | None) -> str:
    try:
        from meshpipeline.contracts.geometry_source import GeometrySourceRef
        return str(GeometrySourceRef.from_payload(source).sha256) if source else ""
    except Exception:  # noqa: BLE001 - no file to tie a reading to
        return ""


def _put_json(store: Any, key: str, data: dict) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "x.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        store.upload_file(local_path=p, object_key=key, content_type="application/json")


def _get_json(store: Any, key: str) -> dict | None:
    if not store.exists(object_key=key):
        return None
    got = json.loads(store.get_bytes(object_key=key))
    return got if isinstance(got, dict) else None


def _put_marker(store: Any, session_id: str, marker: dict) -> None:
    _put_json(store, _preread_keys(session_id)[0], marker)


def _marker(store: Any, session_id: str) -> dict | None:
    return _get_json(store, _preread_keys(session_id)[0])


def _going(m: dict) -> bool:
    """Whether the marked reading is on its way: in the queue, waiting for the check, or being read by a live worker."""
    now, since = time.time(), float(m.get("since") or 0.0)
    if m.get("state") == "reading":
        return now - float(m.get("beat") or since) < BEAT_LOST_S
    return m.get("state") in ("queued", "waits_check") and now - since < QUEUED_LOST_S


def _right(m: dict, scale: float | None) -> bool:
    """Whether the marked reading is finished, in the unit in force."""
    return m.get("state") == "done" and not _other_unit(m.get("scale_to_m"), scale)


def _scale_now(session_id: str) -> float | None:
    """Metres per file unit in force now: the session's bound unit, else the check's, None while nobody has said."""
    scale = (bound_unit(session_id) or {}).get("scale_to_metres")
    return scale or ((_stored_check(session_id) or {}).get("facts") or {}).get("scale_to_m")


def _reused_scene(store: Any, session_id: str, owner_id: str, sha: str, scale: float | None) -> bool:
    """THE SAME FILE AGAIN (18 Dec: a re-uploaded file paid its first reading, two minutes, inside the first chat
    turn): the scene an earlier session of the SAME OWNER read from the same bytes in the same unit
    (geometry_reuse.known_scene), copied beside this record and marked done. False when there is none."""
    from meshpipeline.application import geometry_reuse as GR

    earlier = GR.known_scene(owner_id, sha, scale)
    if not earlier or earlier == str(session_id):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        tgz = Path(tmp) / "preread.tar.gz"
        try:
            store.download_file(object_key=_preread_keys(earlier)[1], destination=tgz)
        except Exception as exc:  # noqa: BLE001 - that session is gone: read afresh
            logger.info("engineer part: the earlier reading is gone (%s) - session=%s", type(exc).__name__, session_id)
            return False
        store.upload_file(local_path=tgz, object_key=_preread_keys(session_id)[1], content_type="application/gzip")
    _put_marker(store, session_id, {"sha": sha, "state": "done", "since": time.time(), "scale_to_m": scale,
                                    "reused_from": earlier})
    logger.info("engineer part: the reading of the same file is used again - session=%s from=%s", session_id, earlier)
    return True


def queue_preread(session_id: str, owner_id: str, source: dict | None, scale: float | None = None) -> bool:
    """THE PART READ FROM THE UPLOAD ON (Areen, 18 Dec: "when u upload the file should automatically be in the process
    of getting read"): called the moment the upload lands, beside the check, and again when the check ends - this
    owner's earlier reading of the same file taken over, else the reading queued on the worker. One that is done in
    the unit in force, or on its way, is left alone. `scale`: metres per file unit, when the caller knows it. False
    when nobody will read the part. Never raises."""
    sha = _sha(source)
    if not sha:
        return False
    try:
        from meshpipeline.contracts.geometry_check import enqueue_engineer_preread
        from meshpipeline.contracts.object_storage import get_object_store

        store = get_object_store()
        scale = scale or _scale_now(session_id)
        m = _marker(store, session_id) or {}
        m = m if m.get("sha") == sha else {}
        if _right(m, scale):
            return True
        if m.get("state") == "reading" and _going(m):
            return True                    # (its end reads the unit in force again)
        if _reused_scene(store, session_id, owner_id, sha, scale):
            _wake_if_asked(store, session_id, sha, "done")
            return True
        if m.get("state") == "queued" and _going(m):
            return True
        _put_marker(store, session_id, {"sha": sha, "state": "queued", "since": time.time()})
        if enqueue_engineer_preread(session_id=str(session_id), owner_id=str(owner_id or ""), source=source,
                                    sha=sha):
            return True
        _put_marker(store, session_id, {"sha": sha, "state": "off", "since": time.time()})
    except Exception:  # noqa: BLE001 - the first talk turn asks again
        logger.warning("engineer part: the part's reading was not queued - session=%s", session_id, exc_info=True)
    return False


def preread(*, session_id: str, owner_id: str = "", source: dict | None = None, sha: str = "") -> dict:
    """THE WORKER'S STEP queued at the upload: the part read (talk_part) in the unit in force, again if that changed
    while it was read, and its scene kept beside the record, marked done - or failed, said to whoever asked meanwhile.
    Then a chat that was answered without it goes on by itself (_wake_if_asked). Never raises."""
    from meshpipeline.contracts.object_storage import get_object_store

    sha = sha or _sha(source)
    started, end = time.time(), {"state": "failed", "why": "the reading stopped"}
    waited = 0.0
    loaded: dict[str, Any] = {}
    over = threading.Event()
    beat: threading.Thread | None = None
    try:
        store = get_object_store()
        was = _marker(store, session_id) or {}
        if was.get("sha") == sha and _right(was, _scale_now(session_id)):
            return {"state": "done"}       # (an earlier upload's reading was taken over while this waited)
        if was.get("state") == "queued":
            waited = round(started - float(was.get("since") or started), 1)

        def say_alive() -> None:
            while not over.wait(BEAT_S):
                with contextlib.suppress(Exception):       # (said again at the next beat)
                    _put_marker(store, session_id, {"sha": sha, "state": "reading", "since": started,
                                                    "beat": time.time()})
        _put_marker(store, session_id, {"sha": sha, "state": "reading", "since": started, "beat": started})
        beat = threading.Thread(target=say_alive, name="engineer-preread-beat", daemon=True)
        beat.start()
        end, loaded = _read_and_keep(store, session_id, owner_id, source)
    except Exception as exc:  # noqa: BLE001 - said to the chat as a part that could not be read
        logger.warning("engineer part: the part was not read at upload - session=%s", session_id, exc_info=True)
        end = {"state": "failed", "why": type(exc).__name__}
    finally:
        over.set()
        if beat is not None:
            beat.join(timeout=30)
    try:
        store = get_object_store()
        _put_marker(store, session_id, {"sha": sha, "since": started, "queued_s": waited,
                                        "seconds": round(time.time() - started, 1), **end})
        if end["state"] == "done":
            from meshpipeline.application.geometry_reuse import remember_scene
            remember_scene(owner_id, sha, str(session_id), {"loaded": loaded})
        if end["state"] == "waits_check":
            if not _check_running(session_id):      # (it ended while this was being marked: its skin is there now)
                queue_preread(session_id, owner_id, source)
        else:
            _wake_if_asked(store, session_id, sha, end["state"])
    except Exception:  # noqa: BLE001 - a mark with no beat is taken as lost and the part read again
        logger.warning("engineer part: the reading's end was not marked - session=%s", session_id, exc_info=True)
    logger.info("engineer part: read at upload %s in %.1fs - session=%s", end["state"], time.time() - started, session_id)
    return {"state": end["state"]}


def _read_and_keep(store: Any, session_id: str, owner_id: str, source: dict | None) -> tuple[dict, dict]:
    """(how the reading ended, what it read): the part read in a folder of its own and its scene put beside the record."""
    import meshpipeline.settings.runtime as rtcfg

    root = Path(rtcfg.JOBS_DIR) / str(session_id)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="engineer-preread-", dir=root, ignore_cleanup_errors=True) as tmp:
        here = Path(tmp)
        scene = here / "scene"
        for _ in range(3):
            talk_part(here, str(session_id), source, "fea", fresh=True, owner_id=owner_id)
            loaded = _loaded(scene / "scene.json")
            if not _other_unit(loaded.get("scale_to_m"), _scale_now(session_id)):
                break                      # (else the check, or the user, gave another unit meanwhile)
        if loaded.get("read_as") == "facts":
            # (no reading worked: the check's own skin may yet, once it is there)
            return ({"state": "waits_check"} if _check_running(session_id)
                    else {"state": "failed", "why": str(loaded.get("why") or "")}), loaded
        if not (scene / "scene.json").exists():
            return {"state": "failed", "why": "nothing was read"}, loaded
        tgz = here / "preread.tar.gz"
        with tarfile.open(tgz, "w:gz") as tar:
            for p in sorted(scene.iterdir()):
                if p.is_file() and p.suffix in (".json", ".npz"):
                    tar.add(p, arcname=f"scene/{p.name}")
        store.upload_file(local_path=tgz, object_key=_preread_keys(session_id)[1], content_type="application/gzip")
        return {"state": "done", "scale_to_m": loaded.get("scale_to_m")}, loaded


def _check_running(session_id: str) -> bool:
    try:
        from meshpipeline.application.geometry_check import scout_still_running
        return scout_still_running(str(session_id))
    except Exception:  # noqa: BLE001 - not known: nothing to wait for
        return False


def _wake_if_asked(store: Any, session_id: str, sha: str, state: str) -> None:
    """THE CHAT GOES ON BY ITSELF: a message was answered while the part was being read, so Opus is given the part now
    (engineer_chat.wake_reading), once. The asked mark is written before a turn last looks at the reading, and read here
    after the reading's end is marked, so one of the two always sees the other. Never raises."""
    try:
        asked = _get_json(store, _asked_key(session_id)) or {}
        if asked.get("sha") != sha or asked.get("woken"):
            return
        _put_json(store, _asked_key(session_id), {**asked, "woken": time.time()})
        from meshpipeline.application.engineer_chat import wake_reading
        wake_reading(session_id, state)
    except Exception:  # noqa: BLE001 - the next message finds the part read
        logger.warning("engineer part: the chat was not woken for the part - session=%s", session_id, exc_info=True)


def take_reading(here: Path, session_id: str, owner_id: str, source: dict | None, scale: float | None = None) -> dict:
    """WHERE THE PART'S READING STANDS, for a chat turn: {"state": "done"} with its scene put into `here`/scene,
    "running" (begun now when nobody had), "failed" with "why", or "here" when nobody else can read it. Looks and goes
    on: it never waits. Never raises."""
    sha = _sha(source)
    if not sha:
        return {"state": "here"}
    try:
        from meshpipeline.contracts.object_storage import get_object_store

        store = get_object_store()

        def mine() -> dict:
            got = _marker(store, session_id) or {}
            return got if got.get("sha") == sha else {}
        m = mine()
        if not (m.get("state") == "failed" or _going(m) or _right(m, scale)):
            if not queue_preread(session_id, owner_id, source, scale):
                return {"state": "here"}
            m = mine()
        if not _right(m, scale) and m.get("state") != "failed":
            # (marked before the last look: a reading that ends from here on wakes the chat - _wake_if_asked)
            _put_json(store, _asked_key(session_id), {"sha": sha, "at": time.time()})
            m = mine()
        if m.get("state") == "failed":
            return {"state": "failed", "why": str(m.get("why") or "")}
        if not _right(m, scale):
            return {"state": "running"}
        if _fetch_scene(store, session_id, Path(here)):
            # (how long it took a worker, after how long in its queue, or whose reading was used again: the timings say)
            return {"state": "done", **{k: m[k] for k in ("seconds", "queued_s", "reused_from") if k in m}}
        _put_marker(store, session_id, {"sha": sha, "state": "lost", "since": time.time()})
        _put_json(store, _asked_key(session_id), {"sha": sha, "at": time.time()})
        return {"state": "running" if queue_preread(session_id, owner_id, source, scale) else "here"}
    except Exception:  # noqa: BLE001 - the store is out: this turn reads what it can
        logger.warning("engineer part: the part's reading was not looked up - session=%s", session_id, exc_info=True)
        return {"state": "here"}


def take_done(here: Path, session_id: str, source: dict | None, scale: float | None = None) -> bool:
    """The finished reading of this upload, in the unit in force, put into `here`/scene - False when there is none."""
    sha = _sha(source)
    if not sha:
        return False
    try:
        from meshpipeline.contracts.object_storage import get_object_store

        store = get_object_store()
        m = _marker(store, session_id) or {}
        return m.get("sha") == sha and _right(m, scale) and _fetch_scene(store, session_id, Path(here))
    except Exception:  # noqa: BLE001 - the part is read instead
        logger.info("engineer part: no finished reading was looked up - session=%s", session_id, exc_info=True)
        return False


def _fetch_scene(store: Any, session_id: str, here: Path) -> bool:
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "preread.tar.gz"
            store.download_file(object_key=_preread_keys(session_id)[1], destination=tgz)
            with tarfile.open(tgz, "r:gz") as tar:
                members = [mem for mem in tar.getmembers() if mem.isfile() and _SCENE_MEMBER.match(mem.name)]
                (here / "scene").mkdir(parents=True, exist_ok=True)
                for mem in members:
                    data = tar.extractfile(mem)
                    if data is not None:
                        (here / mem.name).write_bytes(data.read())
        return (here / "scene" / "scene.json").exists()
    except Exception:  # noqa: BLE001 - read again
        logger.warning("engineer part: the kept reading was not taken - session=%s", session_id, exc_info=True)
        shutil.rmtree(here / "scene", ignore_errors=True)
        return False


def _upload(session_id: str, source: dict | None) -> str:
    if not source:
        return ""
    try:
        from meshpipeline.application.geometry_materializer import session_upload_path
        from meshpipeline.contracts.geometry_source import GeometrySourceRef
        return str(session_upload_path(session_id, GeometrySourceRef.from_payload(source)) or "")
    except Exception:  # noqa: BLE001 - no file: the check's own reading stands in
        logger.warning("engineer part: the upload was not fetched - session=%s", session_id, exc_info=True)
        return ""


def _stored_check(session_id: str) -> dict | None:
    try:
        from meshpipeline.application.geometry_check import read_check
        got = read_check(str(session_id))
        return got if isinstance(got, dict) else None
    except Exception:  # noqa: BLE001 - no check facts: the part's own reading stands
        logger.info("engineer part: the check was not read - session=%s", session_id, exc_info=True)
        return None


def _understanding(session_id: str) -> dict | None:
    try:
        from meshpipeline.application import part_seen
        return part_seen.load(str(session_id))
    except Exception:  # noqa: BLE001
        return None


def _check_skin(stored: dict | None, folder: Path) -> Path | None:
    """The check's stored skin of the part (skin.json, metres: render/skin_mesh.skin_payload) as a binary STL in
    `folder`, or None when the check stored none."""
    key = str((stored or {}).get("skin_key") or "")
    if not key:
        return None
    from meshpipeline.cad.stl_io import write_stl_binary
    from meshpipeline.contracts.object_storage import get_object_store

    payload = json.loads(get_object_store().get_bytes(object_key=key))
    tris = []
    for patch in payload.get("patches") or []:
        pts = np.frombuffer(base64.b64decode(patch["points_b64"]), dtype=np.float32).reshape(-1, 3).astype(float)
        polys = np.frombuffer(base64.b64decode(patch["polys_b64"]), dtype=np.uint32).reshape(-1, 4)
        if len(polys) and np.all(polys[:, 0] == 3):
            tris.append(pts[polys[:, 1:].astype(np.int64)])
    if not tris:
        return None
    out = Path(folder) / "check_skin.stl"
    write_stl_binary(out, np.concatenate(tris))
    return out


__all__ = ["LOOKING", "TalkPart", "bound_unit", "chat_part", "preread", "queue_preread", "take_done", "take_reading",
           "talk_part", "unit_changer"]
