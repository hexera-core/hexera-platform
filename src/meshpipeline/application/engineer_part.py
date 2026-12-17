# Responsibility: The part a chat turn's engineer reads (17 Dec, Areen: "it needs to work for every file"): the session's upload, the geometry check's facts and stored skin, and what the check's pictures showed, gathered for engineer/part_input.ensure_scene - and the route for the job's purpose made from what it reads.
# Owns: TalkPart (the route, its name, the final check and the upload) and the check's skin written back as an STL.
# Boundaries: gathers and hands over; the reading ladder and its plain lines are engineer/part_input's. Never raises: a part that cannot be read leaves the turn answering from the check's facts.
# Read at upload: preread (the worker's step queued when the check finishes: queue_preread) reads the part into a scene kept beside the record; a talk turn takes it (take_preread), waiting on one still reading while the chat says "Looking at the part…".
# Collaborates with: application/engineer_chat._talk (its one caller), application/geometry_check (queue_preread), application/geometry_check (read_check), application/geometry_materializer (session_upload_path), application/part_seen (load).
from __future__ import annotations

import base64
import json
import logging
import re
import shutil
import tarfile
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: THE PART READ AT UPLOAD (17 Dec, first answer on a 255-face IGES took 102 s, nearly all of it the part's first
#: reading): a talk turn waits this long at most for the reading started when the check finished, then reads itself
PREREAD_WAIT_S = 300.0
PREREAD_POLL_S = 2.0
#: the chat's status line while the part is read (never silence)
LOOKING = "Looking at the part…"
_SCENE_MEMBER = re.compile(r"^scene/[A-Za-z0-9_.-]+\.(json|npz)$")


@dataclass
class TalkPart:
    route: Any
    name: str
    check: Any
    upload: str


def talk_part(here: Path, session_id: str, source: dict | None, purpose: str = "fea",
              doing: Callable[[str], None] | None = None, *, fresh: bool = False) -> TalkPart:
    """The route a talk turn uses, the part's scene read into `here` the best way that works (part_input.ensure_scene:
    the check's canonical file, else the next best reading, at last the check's facts alone) - or taken from the
    reading made when the check finished (take_preread; `fresh`: that reading itself, which never waits on its own
    mark). `doing` gets the status line while the part is read. Never raises."""
    from meshpipeline.engineer import part_input as PI

    if not fresh and take_preread(Path(here), session_id, source, doing):
        logger.info("engineer part: the reading made when the check finished is used - session=%s", session_id)
    elif doing is not None and not (Path(here) / "scene" / "scene.json").exists():
        doing(LOOKING)

    upload = _upload(session_id, source)
    stored = _stored_check(session_id)
    facts = dict(stored.get("facts") or {}) if stored else {}
    # (the check's unit guess for a file that states none rides with its facts: part_input.unit_reading)
    guess = ((stored or {}).get("proposal") or {}).get("unit_inference")
    if guess and "unit_inference" not in facts:
        facts["unit_inference"] = guess
    # THE UNIT IN FORCE NOW: the one bound to the session (the user's, once set in the chat), never only the check's
    facts = PI.in_unit(facts, bound_unit(session_id))
    if purpose == "cfd":
        # (the talk builds nothing: the run plans each hex core case from the run's staged body and state)
        from meshpipeline.engineer.routes.hexcore import HexCore
        from meshpipeline.engines import cfd_engineer as CE
        cls: Any = HexCore
        name, check = "bodyfit", CE.final_check
    else:
        from meshpipeline.engineer.routes.gmsh_fea import GmshFea
        from meshpipeline.engines import fea_engineer as FE
        cls, name, check = GmshFea, "gmsh", FE.final_check

    def make_route(part: PI.PartInput) -> Any:
        route = cls(part.path, part.unit_to_mm)
        route.part = part.job()
        # (set_unit: the user's unit, recorded where the check, the scene, a proposed run and the run all read it)
        route.unit_change = unit_changer(Path(here), session_id, source, purpose)
        return route

    def check_skin(folder: Path) -> Path | None:
        return _check_skin(stored, folder)
    route, _part = PI.ensure_scene(here, upload, facts, make_route, check_skin=check_skin,
                                   understanding=_understanding(session_id))
    return TalkPart(route=route, name=name, check=check, upload=upload)


# ------------------------------------------------------------------------------------------ the unit in force
#: the most a talk turn waits on the database for the session's unit
UNIT_DB_S = 20.0


def _in_own_loop(make: Callable[[], Any], timeout: float = UNIT_DB_S) -> Any:
    """Run a coroutine on an event loop of its own, in a thread of its own (a talk turn's reading runs in a thread;
    the pre-read in a worker): the database engine is made and closed on that loop."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=1) as pool:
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


def unit_changer(here: Path, session_id: str, source: dict | None, purpose: str) -> Callable[[str], dict[str, Any]]:
    """What the engineer's set_unit calls: the unit recorded as the user's (_change_unit), then the part read again in
    it into `here` - the result says what changed and carries the new route as "route". Never raises."""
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
            got["route"] = talk_part(Path(here), session_id, source, purpose, fresh=True).route
            logger.info("engineer part: the unit changed %s -> %s and the part was read again - session=%s",
                        got.get("from"), got.get("to"), session_id)
        return got
    return change


# ------------------------------------------------------------------------------------------ read at upload
def _preread_keys(session_id: str) -> tuple[str, str]:
    from meshpipeline.artifact_keys import engineer_chat_key
    return engineer_chat_key(str(session_id), "preread.json"), engineer_chat_key(str(session_id), "preread.tar.gz")


def _sha(source: dict | None) -> str:
    try:
        from meshpipeline.contracts.geometry_source import GeometrySourceRef
        return str(GeometrySourceRef.from_payload(source).sha256) if source else ""
    except Exception:  # noqa: BLE001 - no file to tie a reading to
        return ""


def _put_marker(store: Any, session_id: str, marker: dict) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "preread.json"
        p.write_text(json.dumps(marker), encoding="utf-8")
        store.upload_file(local_path=p, object_key=_preread_keys(session_id)[0], content_type="application/json")


def _marker(store: Any, session_id: str) -> dict | None:
    key = _preread_keys(session_id)[0]
    if not store.exists(object_key=key):
        return None
    got = json.loads(store.get_bytes(object_key=key))
    return got if isinstance(got, dict) else None


def queue_preread(session_id: str, owner_id: str, source: dict | None) -> bool:
    """THE PART READ AT UPLOAD: called when the check has stored its result - the engineer's reading of the part
    queued on the worker now, so a question asked after the check is answered without the first reading. Marked
    beside the record first (a talk turn that comes meanwhile waits on it). False when not queued. Never raises."""
    sha = _sha(source)
    if not sha:
        return False
    try:
        from meshpipeline.contracts.geometry_check import enqueue_engineer_preread
        from meshpipeline.contracts.object_storage import get_object_store

        store = get_object_store()
        _put_marker(store, session_id, {"sha": sha, "state": "queued", "since": time.time()})
        if enqueue_engineer_preread(session_id=str(session_id), owner_id=str(owner_id or ""), source=source,
                                    sha=sha):
            return True
        _put_marker(store, session_id, {"sha": sha, "state": "off", "since": time.time()})
    except Exception:  # noqa: BLE001 - the first talk turn reads the part, as before
        logger.warning("engineer part: the part's reading was not queued - session=%s", session_id, exc_info=True)
    return False


def preread(*, session_id: str, owner_id: str = "", source: dict | None = None, sha: str = "") -> dict:
    """THE WORKER'S STEP queued when the check finishes: the part read the way a talk turn reads it (talk_part) and
    its scene kept beside the record, marked done (or failed: the talk turn then reads it itself). Never raises."""
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.contracts.object_storage import get_object_store

    sha = sha or _sha(source)
    started, state = time.time(), "failed"
    root = Path(rtcfg.JOBS_DIR) / str(session_id)
    here: Path | None = None
    try:
        store = get_object_store()
        _put_marker(store, session_id, {"sha": sha, "state": "reading", "since": started})
        root.mkdir(parents=True, exist_ok=True)
        here = Path(tempfile.mkdtemp(prefix="engineer-preread-", dir=root))
        talk_part(here, str(session_id), source, "fea", fresh=True)
        scene = here / "scene"
        if (scene / "scene.json").exists():
            tgz = here / "preread.tar.gz"
            with tarfile.open(tgz, "w:gz") as tar:
                for p in sorted(scene.iterdir()):
                    if p.is_file() and p.suffix in (".json", ".npz"):
                        tar.add(p, arcname=f"scene/{p.name}")
            store.upload_file(local_path=tgz, object_key=_preread_keys(session_id)[1], content_type="application/gzip")
            state = "done"
        _put_marker(store, session_id, {"sha": sha, "state": state, "since": started,
                                        "seconds": round(time.time() - started, 1)})
    except Exception:  # noqa: BLE001 - the first talk turn reads the part itself
        logger.warning("engineer part: the part was not read at upload - session=%s", session_id, exc_info=True)
        try:
            _put_marker(get_object_store(), session_id, {"sha": sha, "state": "failed", "since": started})
        except Exception:  # noqa: BLE001 - a stale mark is waited on at most PREREAD_WAIT_S
            logger.info("engineer part: the failed reading was not marked - session=%s", session_id, exc_info=True)
    finally:
        if here is not None:
            shutil.rmtree(here, ignore_errors=True)
    logger.info("engineer part: read at upload %s in %.1fs - session=%s", state, time.time() - started, session_id)
    return {"state": state}


def take_preread(here: Path, session_id: str, source: dict | None,
                 doing: Callable[[str], None] | None = None) -> bool:
    """The scene read when the check finished, put into `here`/scene - waited on (saying LOOKING) while it is still
    queued or reading, PREREAD_WAIT_S at most. False when `here` has a scene already, there is none for this upload,
    or it failed: the turn reads the part itself. Never raises."""
    if (Path(here) / "scene" / "scene.json").exists():
        return False
    sha = _sha(source)
    if not sha:
        return False
    try:
        from meshpipeline.contracts.object_storage import get_object_store

        store = get_object_store()
        said = False
        while True:
            m = _marker(store, session_id)
            if not m or m.get("sha") != sha:
                return False
            if m.get("state") == "done":
                break
            if m.get("state") not in ("queued", "reading") or time.time() - float(m.get("since") or 0) > PREREAD_WAIT_S:
                return False
            if doing is not None and not said:
                doing(LOOKING)
                said = True
            time.sleep(PREREAD_POLL_S)
        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "preread.tar.gz"
            store.download_file(object_key=_preread_keys(session_id)[1], destination=tgz)
            with tarfile.open(tgz, "r:gz") as tar:
                members = [mem for mem in tar.getmembers() if mem.isfile() and _SCENE_MEMBER.match(mem.name)]
                (Path(here) / "scene").mkdir(parents=True, exist_ok=True)
                for mem in members:
                    data = tar.extractfile(mem)
                    if data is not None:
                        (Path(here) / mem.name).write_bytes(data.read())
        return (Path(here) / "scene" / "scene.json").exists()
    except Exception:  # noqa: BLE001 - the turn reads the part itself
        logger.warning("engineer part: the reading made at upload was not taken - session=%s", session_id,
                       exc_info=True)
        shutil.rmtree(Path(here) / "scene", ignore_errors=True)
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


__all__ = ["LOOKING", "TalkPart", "bound_unit", "preread", "queue_preread", "take_preread", "talk_part",
           "unit_changer"]
