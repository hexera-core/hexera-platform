# Responsibility: The job record kept for a whole conversation: the engineer's folder (session.json with every message, build, checklist, decision and verdict; the part's scene; every mesh's measured numbers; the pictures) packed into the object store under the chat session, and brought back on any worker - before Proceed, in the run, and for every change after it.
# Owns: the record's object key (artifact_keys.engineer_record_key) and what goes into it (small files only: the meshes themselves stay with their jobs); the messages sent during a run, kept beside it (engineer_midrun_key) until a save or restore takes them in.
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
        if rel.as_posix() in ("session.json", "card.json"):
            keep.append(p)
        elif top == "scene" and p.suffix in (".json", ".npz"):
            keep.append(p)
        elif top == "builds" and p.name in BUILD_FILES:
            keep.append(p)
        elif top == "pictures" and p.suffix in (".png", ".jpg", ".webp"):
            keep.append(p)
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
def add_midrun(folder: Path, session_id: str, note: dict[str, Any], *, store: Any = None) -> bool:
    """A message sent while a run was going (engineer.session.midrun_note: the user's words, picks and pictures and
    the engineer's answer) kept beside the record: the run owns the record while it goes, so the record takes these
    in at its next save or restore. False (logged) when it could not be kept."""
    if not session_id:
        return False
    try:
        from meshpipeline.artifact_keys import engineer_midrun_key
        store, key = _store(store), engineer_midrun_key(str(session_id))
        with tempfile.TemporaryDirectory() as tmp:
            side = Path(tmp) / "side"
            _fetch(store, key, side)
            side.mkdir(parents=True, exist_ok=True)
            path = side / "notes.json"
            notes = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
            notes.append(note)
            path.write_text(json.dumps(notes, indent=1, default=str), encoding="utf-8")
            for name in note.get("pictures") or []:
                src = Path(folder) / "pictures" / str(name)
                if src.is_file():
                    (side / "pictures").mkdir(exist_ok=True)
                    shutil.copy2(src, side / "pictures" / src.name)
            tgz = Path(tmp) / "midrun.tar.gz"
            with tarfile.open(tgz, "w:gz") as tar:
                for p in sorted(side.rglob("*")):
                    if p.is_file():
                        tar.add(p, arcname=p.relative_to(side).as_posix())
            store.upload_file(local_path=tgz, object_key=key, content_type="application/gzip")
        return True
    except Exception:  # noqa: BLE001 - the answer was given; only its keeping failed, said in the log
        logger.warning("engineer record: a message sent during the run was not kept for session %s", session_id,
                       exc_info=True)
        return False


def read_midrun(session_id: str, folder: Path, skip: Any = (), *, store: Any = None) -> list[dict[str, Any]]:
    """The messages sent during this run that `skip` does not hold yet, for the run itself to take up (engineer.session
    take_in); their pictures are copied into folder/pictures. [] when there are none or they cannot be read."""
    if not session_id:
        return []
    from meshpipeline.artifact_keys import engineer_midrun_key
    store = _store(store)
    with tempfile.TemporaryDirectory() as tmp:
        side = Path(tmp) / "side"
        if not _fetch(store, engineer_midrun_key(str(session_id)), side) or not (side / "notes.json").exists():
            return []
        seen = set(skip or ())
        notes = [n for n in json.loads((side / "notes.json").read_text(encoding="utf-8")) if n.get("id") not in seen]
        for n in notes:
            for name in n.get("pictures") or []:
                src = side / "pictures" / str(name)
                if src.is_file():
                    (Path(folder) / "pictures").mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, Path(folder) / "pictures" / src.name)
        return notes


def _take_midrun(folder: Path, session_id: str, store: Any) -> list[str]:
    """The messages kept beside the record taken into it, each once (by its id): its chat entries in time order,
    the user's words, the note itself (for the next turn to take up) and its pictures. Returns every id the side
    object holds (all of them now in the record)."""
    from meshpipeline.artifact_keys import engineer_midrun_key
    path = Path(folder) / "session.json"
    if not path.exists():
        return []
    with tempfile.TemporaryDirectory() as tmp:
        side = Path(tmp) / "side"
        if not _fetch(store, engineer_midrun_key(str(session_id)), side):
            return []
        notes = json.loads((side / "notes.json").read_text(encoding="utf-8")) if (side / "notes.json").exists() else []
        s = json.loads(path.read_text(encoding="utf-8"))
        done = set(s.get("midrun_merged") or [])
        for n in notes:
            if n.get("id") in done:
                continue
            s.setdefault("chat", []).extend(n.get("chat") or [])
            s.setdefault("said", []).append(str(n.get("words") or ""))
            s.setdefault("midrun", []).append({k: n.get(k) for k in ("id", "time", "words", "picks", "pictures",
                                                                      "answer")})
            for name in n.get("pictures") or []:
                src = side / "pictures" / str(name)
                if src.is_file():
                    (Path(folder) / "pictures").mkdir(exist_ok=True)
                    shutil.copy2(src, Path(folder) / "pictures" / src.name)
            done.add(n.get("id"))
        s["chat"] = sorted(s.get("chat") or [], key=lambda e: float(e.get("time") or 0))
        s["midrun_merged"] = sorted(str(i) for i in done if i)
        path.write_text(json.dumps(s, indent=1, default=str), encoding="utf-8")
        return [str(n.get("id")) for n in notes if n.get("id")]


def _drop_midrun(session_id: str, taken: list[str], store: Any) -> None:
    """The side object removed once the stored record holds every message in it (one sent since stays)."""
    from meshpipeline.artifact_keys import engineer_midrun_key
    key = engineer_midrun_key(str(session_id))
    with tempfile.TemporaryDirectory() as tmp:
        side = Path(tmp) / "side"
        if not _fetch(store, key, side):
            return
        path = side / "notes.json"
        now = [str(n.get("id")) for n in json.loads(path.read_text(encoding="utf-8"))] if path.exists() else []
        if set(now) <= set(taken):
            store.delete_object(object_key=key)


def save(folder: Path, session_id: str, *, store: Any = None) -> bool:
    """The record of this conversation, stored - with the messages sent during a run taken in first. False (logged)
    when it could not be."""
    if not session_id or not (Path(folder) / "session.json").exists():
        return False
    try:
        from meshpipeline.artifact_keys import engineer_record_key
        store = _store(store)
        taken: list[str] = []
        try:
            taken = _take_midrun(Path(folder), str(session_id), store)
        except Exception:  # noqa: BLE001 - they stay beside the record for the next save or restore
            logger.warning("engineer record: the messages sent during the run were not taken in", exc_info=True)
        with tempfile.TemporaryDirectory() as tmp:
            tgz = pack(Path(folder), Path(tmp) / "record.tar.gz")
            store.upload_file(local_path=tgz, object_key=engineer_record_key(str(session_id)),
                              content_type="application/gzip")
        if taken:
            try:
                _drop_midrun(str(session_id), taken, store)
            except Exception:  # noqa: BLE001 - taken in again next time is harmless (by id)
                logger.info("engineer record: the side object was not removed", exc_info=True)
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
            # messages sent during a run that has not saved the record since: taken in now (removed at the next save)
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
