# Responsibility: The job record kept for a whole conversation: the engineer's folder (session.json with every message, build, checklist, decision and verdict; the part's scene; every mesh's measured numbers; the pictures) packed into the object store under the chat session, and brought back on any worker - before Proceed, in the run, and for every change after it.
# Owns: the record's object key (artifact_keys.engineer_record_key) and what goes into it (small files only: the meshes themselves stay with their jobs); the messages sent during a run, one slot each beside it (engineer_midrun_key), until the run, a save or a restore takes them in; the claim that gives one message its own build once.
# Boundaries: storage and paths only; it reads nothing for meaning. A record that cannot be saved or brought back never ends a turn (the caller carries on, and says so in its log).
# Collaborates with: engineer/session.py (the folder it writes), engines/fea_engineer.py (the run), application/engineer_chat.py (the talk before Proceed).
from __future__ import annotations

import json
import logging
import shutil
import tarfile
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: the files of a build that the record keeps (its measured numbers and arrays, what was asked and what came back)
BUILD_FILES = ("mesh_facts.json", "mesh_facts.npz", "result.json", "job.json")
#: the most a record may hold, so a run with very many builds never stores a huge object
MAX_BYTES = 400 * 1024 ** 2


def _members(folder: Path) -> list[Path]:
    keep: list[Path] = []
    for p in sorted(folder.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(folder)
        top = rel.parts[0]
        if rel.as_posix() in ("session.json", "card.json", "timings.jsonl"):
            keep.append(p)
        elif top == "scene" and p.suffix in (".json", ".npz"):
            keep.append(p)
        elif top == "builds" and p.name in BUILD_FILES:
            keep.append(p)
        elif top == "pictures" and p.suffix in (".png", ".jpg", ".webp"):
            keep.append(p)
        elif top == "said_pictures" and p.suffix == ".url":
            keep.append(p)        # the pictures of the kept conversation (session.SAID_PICTURES)
    return keep


def pack(folder: Path, dest: Path) -> Path:
    total = 0
    with tarfile.open(dest, "w:gz") as tar:
        for p in _members(folder):
            total += p.stat().st_size
            if total > MAX_BYTES and p.suffix in (".png", ".npz"):
                continue              # pictures and arrays go first when a record grows too big; the numbers stay
            tar.add(p, arcname=p.relative_to(folder).as_posix())
    return dest


def repoint(folder: Path) -> None:
    """Every path in the record's builds pointed at this folder (the record was written on another worker)."""
    path = folder / "session.json"
    if not path.exists():
        return
    s = json.loads(path.read_text(encoding="utf-8"))
    for b in (s.get("builds") or {}).values():
        for k in ("mesh_path", "facts_path", "arrays_path"):
            v = str(b.get(k) or "").replace("\\", "/")
            at = v.rfind("/builds/")
            if at < 0:
                continue
            moved = folder / v[at + 1:]
            b[k] = str(moved) if moved.exists() else ""       # a file the record left out: not measured again
    path.write_text(json.dumps(s, indent=1, default=str), encoding="utf-8")


def _store(store: Any) -> Any:
    if store is None:
        from meshpipeline.contracts.object_storage import get_object_store
        store = get_object_store()
    return store


def _fetch(store: Any, key: str, dest: Path) -> bool:
    """One stored tar.gz unpacked into dest (made). False when there is none."""
    if not store.exists(object_key=key):
        return False
    from dataclasses import replace

    from meshpipeline.sandbox.safe_extract import default_limits, safe_extract_tar
    with tempfile.TemporaryDirectory() as tmp:
        tgz = Path(tmp) / "in.tar.gz"
        store.download_file(object_key=key, destination=tgz)
        limits = replace(default_limits(), max_archive_bytes=max(tgz.stat().st_size + 1, 1),
                         max_total_uncompressed_bytes=2 * MAX_BYTES, max_file_bytes=MAX_BYTES)
        out = Path(tmp) / "out"
        safe_extract_tar(path=tgz, dest=out, limits=limits)
        Path(dest).mkdir(parents=True, exist_ok=True)
        shutil.copytree(out, dest, dirs_exist_ok=True)
    return True


# ------------------------------------------------------------------------------- messages sent during a run
# ONE SLOT PER MESSAGE (review 3): a message is never read, changed and written back with another, so two sent close
# together, or one sent while the record is saved, are both kept. Slot n is written only if nothing is there (the
# store's create-if-absent, read back to be sure); slots are never removed, so the first empty slot is always the
# end; a slot the stored record holds is overwritten by a short "taken" stub and its pictures removed. A message
# that gets its own build is claimed once (claim_midrun), so two workers never build it twice.

#: the most slots one conversation ever holds (a backstop for a store that answers wrongly, never reached)
MAX_SLOTS = 100_000


def _slot_key(session_id: str, n: int) -> str:
    from meshpipeline.artifact_keys import engineer_midrun_key
    return engineer_midrun_key(str(session_id), f"slot/{n:06d}.json")


def _picture_key(session_id: str, note_id: str, name: str) -> str:
    from meshpipeline.artifact_keys import engineer_midrun_key
    return engineer_midrun_key(str(session_id), f"pictures/{note_id}/{Path(str(name)).name}")


def _create(store: Any, local: Path, key: str) -> bool:
    """Write `local` as `key` only if nothing is there: True if this call wrote it. Only by the store's own atomic
    create: never a check then a write, which lets two writers both win (a message lost, or built twice) - a store
    without one is refused, and said at the process's start (contracts/object_storage.say_if_no_atomic_create)."""
    from meshpipeline.contracts.object_storage import NO_ATOMIC_CREATE, StorageError, can_create_atomically
    if not can_create_atomically(store):
        raise StorageError(NO_ATOMIC_CREATE)
    return bool(store.create_object_if_absent(local_path=local, object_key=key, content_type="application/json"))


def _get_json(store: Any, key: str) -> Any:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "o.json"
        store.download_file(object_key=key, destination=p)
        return json.loads(p.read_text(encoding="utf-8"))


def _put_json(store: Any, key: str, data: Any) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "o.json"
        p.write_text(json.dumps(data, default=str), encoding="utf-8")
        store.upload_file(local_path=p, object_key=key, content_type="application/json")


def _hint(folder: Path | None) -> int:
    """The first slot the record in `folder` has not read (every slot below it exists)."""
    try:
        s = json.loads((Path(folder) / "session.json").read_text(encoding="utf-8")) if folder else {}
        return max(0, int(s.get("midrun_slot_next") or 0))
    except (OSError, ValueError, TypeError):
        return 0


def _answer_key(session_id: str, note_id: str) -> str:
    from meshpipeline.artifact_keys import engineer_midrun_key
    return engineer_midrun_key(str(session_id), f"answer/{note_id}.json")


def _with_answer(store: Any, session_id: str, note: Any) -> Any:
    """A note kept the moment it was sent, with the answer the engineer gave it once that is kept (add_answer)."""
    if not isinstance(note, dict) or note.get("taken") or note.get("answer") or not note.get("id"):
        return note
    key = _answer_key(session_id, str(note["id"]))
    try:
        if not store.exists(object_key=key):
            return note
        got = _get_json(store, key)
    except Exception:  # noqa: BLE001 - the words are what count; the answer is the chat's
        return note
    if not isinstance(got, dict):
        return note
    pictures = list(note.get("pictures") or [])
    pictures += [p for p in got.get("pictures") or [] if p not in pictures]
    return {**note, "answer": str(got.get("answer") or ""), "chat": got.get("chat") or note.get("chat") or [],
            "pictures": pictures, "about": str(got.get("about") or "")}


def _slots(store: Any, session_id: str, start: int):
    """(n, the slot's note) for every slot from `start` up to the first empty one."""
    for n in range(start, MAX_SLOTS):
        key = _slot_key(session_id, n)
        if not store.exists(object_key=key):
            return
        yield n, _with_answer(store, session_id, _get_json(store, key))


def add_answer(folder: Path, session_id: str, note_id: str, answer: str, chat: list[dict[str, Any]],
               pictures: list[str] | None = None, *, about: str = "", store: Any = None) -> bool:
    """The engineer's answer to a message kept the moment it was sent (live run 4, 16 Dec: a message kept only after
    the 13-20 s answer missed a first build that started 6 s after Proceed): beside its slot, read with it - with
    the pictures the answer's turn drew (the picked faces), copied from folder/pictures - and `about`, what the engineer
    read the message as: "fits_plan", "changes_plan" or "question" (engineer/tools.ABOUT_RUN)."""
    try:
        store = _store(store)
        kept = []
        for name in pictures or []:
            src = Path(folder) / "pictures" / Path(str(name)).name
            if src.is_file():
                store.upload_file(local_path=src, object_key=_picture_key(str(session_id), str(note_id), src.name))
                kept.append(src.name)
        _put_json(store, _answer_key(session_id, note_id),
                  {"id": note_id, "answer": answer, "chat": chat, "pictures": kept, "about": about})
        return True
    except Exception:  # noqa: BLE001 - the message itself is kept; only the answer's copy is not
        logger.warning("engineer record: the answer to a message sent during the run was not kept", exc_info=True)
        return False


def mark_building(session_id: str, job_id: str, *, store: Any = None) -> None:
    """This run is about to start its first build: a message kept from now on goes into the next run, unless this
    run's last look claims it first (decide_midrun)."""
    from meshpipeline.artifact_keys import engineer_midrun_key
    _put_json(_store(store), engineer_midrun_key(str(session_id), f"building/{job_id}.json"), {"job": job_id})


def building(session_id: str, job_id: str, *, store: Any = None) -> bool:
    from meshpipeline.artifact_keys import engineer_midrun_key
    return bool(job_id) and _store(store).exists(object_key=engineer_midrun_key(str(session_id),
                                                                                f"building/{job_id}.json"))


def decide_midrun(session_id: str, note_id: str, into: str, job_id: str, *, store: Any = None) -> str:
    """WHERE A MESSAGE SENT DURING A RUN GOES, decided once: "this" (the run takes it into its mesh, before its first
    build) or "next" (the mesh is handed over first, then a change run builds it). The first to write wins - the run
    as it takes the message in, or the talk that kept it after the run marked its first build - and both read back
    the decision in force, so what the user is told and what the run does never differ."""
    from meshpipeline.artifact_keys import engineer_midrun_key
    store = _store(store)
    key = engineer_midrun_key(str(session_id), f"into/{note_id}.json")
    with tempfile.TemporaryDirectory() as tmp:
        body = Path(tmp) / "into.json"
        body.write_text(json.dumps({"id": note_id, "into": into, "job": job_id}), encoding="utf-8")
        _create(store, body, key)
    return str((_get_json(store, key) or {}).get("into") or into)


def add_midrun(folder: Path, session_id: str, note: dict[str, Any], *, store: Any = None,
               why: list[str] | None = None) -> bool:
    """A message sent while a run was going (engineer.session.midrun_note: the user's words, picks and pictures and
    the engineer's answer) kept in its own slot beside the record: the run owns the record while it goes, so the run
    (read_midrun) or the record's next save or restore takes it in. False (logged) when it could not be kept; `why`,
    when given, gets the reason in plain words (kept beside the reply: engineer_chat.run_talk)."""
    why = why if why is not None else []
    if not session_id or not note.get("id"):
        why.append("no session or no message id")
        return False
    try:
        store, sid, nid = _store(store), str(session_id), str(note["id"])
        for name in note.get("pictures") or []:
            src = Path(folder) / "pictures" / str(name)
            if src.is_file():
                store.upload_file(local_path=src, object_key=_picture_key(sid, nid, src.name))
        with tempfile.TemporaryDirectory() as tmp:
            body = Path(tmp) / "note.json"
            body.write_text(json.dumps(note, default=str), encoding="utf-8")
            for n in range(_hint(folder), MAX_SLOTS):
                key = _slot_key(sid, n)
                # (read back: a store that let a second writer in would show the other note here - then the next slot)
                if _create(store, body, key) and str((_get_json(store, key) or {}).get("id")) == nid:
                    return True
        why.append(f"no free slot from {_hint(folder)}")
        return False
    except Exception as exc:  # noqa: BLE001 - the answer was given; only its keeping failed, said in the log
        logger.warning("engineer record: a message sent during the run was not kept for session %s", session_id,
                       exc_info=True)
        why.append(f"{type(exc).__name__}: {exc}"[:500])
        return False


def _pictures_in(store: Any, session_id: str, note: dict[str, Any], folder: Path) -> None:
    for name in note.get("pictures") or []:
        key = _picture_key(session_id, str(note.get("id")), str(name))
        if store.exists(object_key=key):
            (Path(folder) / "pictures").mkdir(parents=True, exist_ok=True)
            store.download_file(object_key=key, destination=Path(folder) / "pictures" / Path(str(name)).name)


def read_midrun(session_id: str, folder: Path, skip: Any = (), *, store: Any = None) -> list[dict[str, Any]]:
    """The messages sent during this run that `skip` does not hold yet, for the run itself to take up (engineer.session
    take_in); their pictures are copied into folder/pictures. [] when there are none or they cannot be read."""
    if not session_id:
        return []
    store, seen, out = _store(store), set(skip or ()), []
    for _n, note in _slots(store, str(session_id), _hint(folder)):
        if note.get("taken") or note.get("id") in seen:
            continue
        _pictures_in(store, str(session_id), note, folder)
        out.append(note)
    return out


def _take_midrun(folder: Path, session_id: str, store: Any) -> list[tuple[int, str]]:
    """The messages in the slots taken into the record, each once (by its id): its chat entries in time order, the
    user's words, the note itself (for the next turn to take up) and its pictures. Returns (slot, id) of every slot
    read - all of them now in the record."""
    path = Path(folder) / "session.json"
    if not path.exists():
        return []
    s = json.loads(path.read_text(encoding="utf-8"))
    done = set(s.get("midrun_merged") or [])
    read: list[tuple[int, str]] = []
    # from the first slot not yet emptied (a slot this record read may still hold its note: emptied at this save)
    nxt = int(s.get("midrun_slot_clean") or 0)
    clean = None
    for n, note in _slots(store, str(session_id), nxt):
        nxt = n + 1
        if note.get("taken"):
            continue
        clean = n if clean is None else clean
        read.append((n, str(note.get("id"))))
        if note.get("id") in done:
            continue
        s.setdefault("chat", []).extend(note.get("chat") or [])
        s.setdefault("said", []).append(str(note.get("words") or ""))
        s.setdefault("midrun", []).append({k: note.get(k) for k in ("id", "time", "words", "picks", "pictures",
                                                                     "answer", "about")})
        _pictures_in(store, str(session_id), note, Path(folder))
        done.add(note.get("id"))
    s["chat"] = sorted(s.get("chat") or [], key=lambda e: float(e.get("time") or 0))
    s["midrun_merged"] = sorted(str(i) for i in done if i)
    s["midrun_slot_next"] = max(nxt, int(s.get("midrun_slot_next") or 0))
    s["midrun_slot_clean"] = nxt if clean is None else clean
    path.write_text(json.dumps(s, indent=1, default=str), encoding="utf-8")
    return read


def _drop_midrun(session_id: str, taken: list[tuple[int, str]], store: Any) -> None:
    """The slots the stored record now holds, emptied to a "taken" stub (the slot stays: the end stays findable)
    and their pictures removed. Only those: a message sent since sits in a later slot, untouched."""
    for n, nid in taken:
        key = _slot_key(session_id, n)
        note = _get_json(store, key) if store.exists(object_key=key) else None
        if not note or str(note.get("id")) != nid or note.get("taken"):
            continue
        for name in note.get("pictures") or []:
            pkey = _picture_key(session_id, nid, str(name))
            if store.exists(object_key=pkey):
                store.delete_object(object_key=pkey)
        akey = _answer_key(session_id, nid)
        if store.exists(object_key=akey):
            store.delete_object(object_key=akey)
        _put_json(store, key, {"id": nid, "taken": True})


def claim_midrun(session_id: str, note_id: str, by: str, *, delivered: bool = False, store: Any = None) -> bool:
    """True for the one caller that may build this message (the run's end, or a talk that found the run over):
    the claim is written only if nothing is there, so the same message is never built twice. `delivered`: whether
    the run `by` delivered a mesh (the change run started for the message starts from it, or says it cannot)."""
    from meshpipeline.artifact_keys import engineer_midrun_key
    store = _store(store)
    with tempfile.TemporaryDirectory() as tmp:
        body = Path(tmp) / "claim.json"
        body.write_text(json.dumps({"id": note_id, "by": by, "delivered": bool(delivered)}), encoding="utf-8")
        key = engineer_midrun_key(str(session_id), f"claim/{note_id}.json")
        return _create(store, body, key) and str((_get_json(store, key) or {}).get("by")) == by


def claimer(session_id: str, note_id: str, *, store: Any = None) -> dict[str, Any] | None:
    """Who claimed this message ({"by": job, "delivered": bool}), None when nobody has."""
    from meshpipeline.artifact_keys import engineer_midrun_key
    store = _store(store)
    key = engineer_midrun_key(str(session_id), f"claim/{note_id}.json")
    try:
        if not store.exists(object_key=key):
            return None
        got = _get_json(store, key)
    except Exception:  # noqa: BLE001 - unread: treated as unclaimed (the message then goes into the next build)
        return None
    return got if isinstance(got, dict) else None


def mark_settled(session_id: str, job_id: str, *, store: Any = None) -> None:
    """The job's end has dealt with what was sent during it (a change run started, or the user told why not): the
    console stops waiting for its line."""
    from meshpipeline.artifact_keys import engineer_midrun_key
    _put_json(_store(store), engineer_midrun_key(str(session_id), f"settled/{job_id}.json"), {"job": job_id})


def settled(session_id: str, job_id: str, *, store: Any = None) -> bool:
    from meshpipeline.artifact_keys import engineer_midrun_key
    return bool(job_id) and _store(store).exists(object_key=engineer_midrun_key(str(session_id),
                                                                                f"settled/{job_id}.json"))


def mark_run_over(session_id: str, job_id: str, *, store: Any = None) -> None:
    """This run's engineer is done with it: a message sent from now on is not read by it (the talk that keeps one
    looks here, and starts its build itself)."""
    from meshpipeline.artifact_keys import engineer_midrun_key
    _put_json(_store(store), engineer_midrun_key(str(session_id), f"over/{job_id}.json"), {"job": job_id})


def run_over(session_id: str, job_id: str, *, store: Any = None) -> bool:
    from meshpipeline.artifact_keys import engineer_midrun_key
    return bool(job_id) and _store(store).exists(object_key=engineer_midrun_key(str(session_id),
                                                                                f"over/{job_id}.json"))


def leftovers(session_id: str, *, store: Any = None) -> list[dict[str, Any]]:
    """The messages of this conversation no run or turn has taken up yet: the stored record's untaken notes and
    every slot it has not read. Read-only (the record is not stored again)."""
    if not session_id:
        return []
    store = _store(store)
    with tempfile.TemporaryDirectory() as tmp:
        here = Path(tmp) / "rec"
        if restore(str(session_id), here, store=store):
            s = json.loads((here / "session.json").read_text(encoding="utf-8"))
            return [n for n in s.get("midrun") or [] if not n.get("taken")]
        return [n for _n, n in _slots(store, str(session_id), 0) if not n.get("taken")]


def save(folder: Path, session_id: str, *, store: Any = None) -> bool:
    """The record of this conversation, stored - with the messages sent during a run taken in first. False (logged)
    when it could not be."""
    if not session_id or not (Path(folder) / "session.json").exists():
        return False
    try:
        from meshpipeline.artifact_keys import engineer_record_key
        store = _store(store)
        taken: list[tuple[int, str]] = []
        try:
            taken = _take_midrun(Path(folder), str(session_id), store)
        except Exception:  # noqa: BLE001 - they stay beside the record for the next save or restore
            logger.warning("engineer record: the messages sent during the run were not taken in", exc_info=True)
        with tempfile.TemporaryDirectory() as tmp:
            tgz = pack(Path(folder), Path(tmp) / "record.tar.gz")
            store.upload_file(local_path=tgz, object_key=engineer_record_key(str(session_id)),
                              content_type="application/gzip")
        timings = Path(folder) / "timings.jsonl"
        if timings.exists():
            # (beside the record, as plain lines: where the time went, read with no shell on the worker)
            from meshpipeline.artifact_keys import engineer_timings_key
            try:
                store.upload_file(local_path=timings, object_key=engineer_timings_key(str(session_id)),
                                  content_type="application/x-ndjson")
            except Exception:  # noqa: BLE001 - the record holds them too
                logger.info("engineer record: the timing lines were not stored beside it", exc_info=True)
        if taken:
            try:
                _drop_midrun(str(session_id), taken, store)
            except Exception:  # noqa: BLE001 - taken in again next time is harmless (by id)
                logger.info("engineer record: the slots taken in were not emptied", exc_info=True)
        return True
    except Exception:  # noqa: BLE001 - the turn stands; the next one starts from what this worker has
        logger.warning("engineer record: not saved for session %s", session_id, exc_info=True)
        return False


def restore(session_id: str, dest: Path, *, store: Any = None) -> bool:
    """The conversation's record brought into dest (an empty or missing folder). False when there is none."""
    if not session_id:
        return False
    try:
        from meshpipeline.artifact_keys import engineer_record_key
        store = _store(store)
        if not _fetch(store, engineer_record_key(str(session_id)), Path(dest)):
            return False
        repoint(Path(dest))
        try:
            # messages sent during a run that has not saved the record since: taken in now (emptied at the next save)
            _take_midrun(Path(dest), str(session_id), store)
        except Exception:  # noqa: BLE001
            logger.warning("engineer record: the messages sent during the run were not taken in", exc_info=True)
        return (Path(dest) / "session.json").exists()
    except Exception:  # noqa: BLE001 - no record: a fresh one, said in the log
        logger.warning("engineer record: not restored for session %s", session_id, exc_info=True)
        return False


# --------------------------------------------------------------------------------------- the part read again
def _signature(row: dict[str, Any]) -> tuple:
    size = row.get("area_mm2") if row.get("area_mm2") is not None else row.get("length_mm")
    return str(row.get("kind")), round(float(size or 0.0), 2)


def match_ids(old: dict[str, Any], new: dict[str, Any]) -> dict[str, str]:
    """Old part / face / edge id -> the same entity's id in a scene read again from another copy of the part
    (matched by kind, size and position; an id with no match is left out)."""
    out: dict[str, str] = {}
    tol = 1e-3 * float(new.get("diag_mm") or old.get("diag_mm") or 1.0)
    for key, where in (("parts", "centre_mm"), ("faces", "centre_mm"), ("edges", "middle_mm")):
        pool = list(new.get(key) or [])
        for row in old.get(key) or []:
            at = row.get(where) or [0, 0, 0]
            best, gap = None, None
            for cand in pool:
                if key != "parts" and _signature(cand)[0] != _signature(row)[0]:
                    continue
                c = cand.get(where) or [0, 0, 0]
                d = sum((float(x) - float(y)) ** 2 for x, y in zip(c, at, strict=True)) ** 0.5
                if gap is None or d < gap:
                    best, gap = cand, d
            if best is not None and gap is not None and gap <= max(tol, 1e-6):
                out[str(row["id"])] = str(best["id"])
    return out


def rename(obj: Any, ids: dict[str, str]) -> Any:
    """A command or checklist line with its part / face / edge ids renamed (an id with no match stays as it was)."""
    if isinstance(obj, str):
        return ids.get(obj, obj)
    if isinstance(obj, list):
        return [rename(v, ids) for v in obj]
    if isinstance(obj, dict):
        return {k: rename(v, ids) for k, v in obj.items()}
    return obj
