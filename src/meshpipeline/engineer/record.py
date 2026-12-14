# Responsibility: The job record kept for a whole conversation: the engineer's folder (session.json with every message, build, checklist, decision and verdict; the part's scene; every mesh's measured numbers; the pictures) packed into the object store under the chat session, and brought back on any worker - before Proceed, in the run, and for every change after it.
# Owns: the record's object key (artifact_keys.engineer_record_key) and what goes into it (small files only: the meshes themselves stay with their jobs).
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


def save(folder: Path, session_id: str, *, store: Any = None) -> bool:
    """The record of this conversation, stored. False (logged) when it could not be."""
    if not session_id or not (Path(folder) / "session.json").exists():
        return False
    try:
        from meshpipeline.artifact_keys import engineer_record_key
        if store is None:
            from meshpipeline.contracts.object_storage import get_object_store
            store = get_object_store()
        with tempfile.TemporaryDirectory() as tmp:
            tgz = pack(Path(folder), Path(tmp) / "record.tar.gz")
            store.upload_file(local_path=tgz, object_key=engineer_record_key(str(session_id)),
                              content_type="application/gzip")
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
        if store is None:
            from meshpipeline.contracts.object_storage import get_object_store
            store = get_object_store()
        key = engineer_record_key(str(session_id))
        if not store.exists(object_key=key):
            return False
        from dataclasses import replace

        from meshpipeline.sandbox.safe_extract import default_limits, safe_extract_tar
        with tempfile.TemporaryDirectory() as tmp:
            tgz = Path(tmp) / "record.tar.gz"
            store.download_file(object_key=key, destination=tgz)
            limits = replace(default_limits(), max_archive_bytes=max(tgz.stat().st_size + 1, 1),
                             max_total_uncompressed_bytes=2 * MAX_BYTES, max_file_bytes=MAX_BYTES)
            out = Path(tmp) / "out"
            safe_extract_tar(path=tgz, dest=out, limits=limits)
            dest = Path(dest)
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copytree(out, dest, dirs_exist_ok=True)
        repoint(dest)
        return (dest / "session.json").exists()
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
