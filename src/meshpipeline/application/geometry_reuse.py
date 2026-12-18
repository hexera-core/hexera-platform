# Responsibility: Never check the same bytes twice for the same person - an upload whose digest an earlier
# check of theirs already read is answered from that check (its scout, its FEA measurement), copied into
# the new session.
# Boundaries: keyed on the upload's sha256 and the owner, plus whatever else the reading depends on (the
# confirmed unit, the clean verdict, the measurement's version). It stores small pointers and copies
# objects through the object store; it decides nothing about the geometry and never fails a check - a
# pointer it cannot follow is a miss, and the check runs as it always did.
# Collaborates with: application/geometry_check.py (asks before it measures, remembers after),
# application/engineer_part.py (the engineer's reading of the part, the same way), contracts/object_storage.py.
"""THE DIGEST INDEX.

Shared dev, 1 Nov: the same IGES landing gear was checked twice back to back (geometry-check-05a8aeee and
-c3282eaf, the same 279.95 x 689.75 x 380 mm box), ten minutes each. The bytes were identical, so every
reading was too. Now a check that lands records where its result lives, under

    geometry_index/<owner digest>/<upload sha256>.json   {"scout": {<unit key>: session}, "fea": {<key>: session},
                                                          "scene": {<scene key>: session}}

and the next check of the same bytes by the same owner copies it (its skin and pictures re-stored under the
new session) instead of reading the file again. Per owner on purpose: a check is never answered from
somebody else's session. The pointer names a session; when that session's objects are gone (it was
deleted), the pointer is a miss.
"""
from __future__ import annotations

import hashlib
import json
import logging
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

#: Bumped when what a stored scout means changes, so an older record is never reused under a new rule.
SCOUT_REUSE_VERSION = 2
#: 2 (6 Nov): checks now keep the parts and the areas inside them for the parts checklist (NOTE-5/6); every
#: check stored before is measured again rather than reused without them.
#: docs/RULES.md: a stored check is reused only under the rulebook it was made by (unit_key)
REUSE_RULE = "INS-45"
#: Where a landed scout keeps its own record (beside the check, so it lives and goes with the session).
SCOUTED_COPY = "scouted.json"
FEA_COPY = "fea_measure.json"


#: NOTE-17b: whether the scout kept the upload's face map beside the check (application/face_pick.early_name) - True
#: or False once it tried. A remembered scout from before the map was kept has no such key and is not reused: the
#: scout runs once more and keeps one, so a re-uploaded part picks faces before the first word too.
EARLY_FACES = "early_faces"
#: LOOSE-2b (dev, 11 Dec, the yacht as external CFD, session bf9ec240 reused ff8c4899's scout): whether the scout
#: counted the faces in no solid (geometry_check._note_loose_faces) - True once it did, whatever it found. A CAD scout
#: remembered from before the count has no such key and is not reused: the scout runs once more and counts them, so
#: a model of loose surfaces is never shown as "solid body" from an older reading.
LOOSE_COUNTED = "loose_faces_counted"


def _owner(owner_id: str) -> str:
    return hashlib.sha256(str(owner_id).encode()).hexdigest()[:32]


def index_key(owner_id: str, sha256: str) -> str:
    return f"geometry_index/{_owner(owner_id)}/{sha256}.json"


def _check_key(session_id: str, name: str) -> str:
    return f"sessions/{session_id}/geometry_check/{name}"


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:24]


def unit_key(interpretation: dict | None) -> str:
    """What a scout's reading depends on besides the bytes: the unit it was told, if any."""
    scale = (interpretation or {}).get("scale_to_metres") if isinstance(interpretation, dict) else None
    # ... and the rules its kept parts and areas were read by (cad/part_features.VERSION): a check answered from an
    # earlier one never hands the parts reader areas an older rule made (m483 round 13, 6b and 6c)
    # ... and the rulebook it was read under (INS-45): a check made before a rule changed what it decides is
    # read again, never reused (dev-areen, 28 Nov: a fitting already checked kept its old "fluid volume" reading
    # after INS-41, while a byte-different copy of it was read right). The same file under the same rulebook is
    # still answered from its earlier check: the same file gets the same reading.
    from meshpipeline.cad.part_features import VERSION as AREAS
    from meshpipeline.contracts.decision_record import RULES_VERSION
    return (f"v{SCOUT_REUSE_VERSION}-a{AREAS}-r{RULES_VERSION}-"
            + ("file" if scale is None else f"{float(scale):.12g}"))


def fea_key(sha256: str, interpretation: dict | None, scale_to_m: float, validity) -> str:
    """What an FEA measurement depends on: the bytes, the unit, the clean verdict (its suspects read it)
    and the measurement's own version."""
    from meshpipeline.cad.fea_measure import VERSION

    reasons = (validity or {}).get("reasons") if isinstance(validity, dict) else None
    return f"v{VERSION}-{_digest([sha256, unit_key(interpretation), float(scale_to_m), reasons])}"


def _store():
    from meshpipeline.contracts.object_storage import get_object_store
    return get_object_store()


def _read_json(key: str) -> dict | None:
    from meshpipeline.contracts.object_storage import ObjectNotFound

    try:
        got = json.loads(_store().get_bytes(object_key=key))
    except ObjectNotFound:
        return None
    return got if isinstance(got, dict) else None


def _write_json(key: str, value: dict) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(value, fh)
        tmp = Path(fh.name)
    try:
        _store().upload_file(local_path=tmp, object_key=key, content_type="application/json")
    finally:
        tmp.unlink(missing_ok=True)


def _point(owner_id: str, sha256: str, kind: str, key: str, session_id: str) -> None:
    ikey = index_key(owner_id, sha256)
    index = _read_json(ikey) or {}
    index.setdefault(kind, {})[key] = session_id
    _write_json(ikey, index)


def _pointed(owner_id: str, sha256: str, kind: str, key: str) -> str | None:
    index = _read_json(index_key(owner_id, sha256)) or {}
    got = (index.get(kind) or {}).get(key)
    return str(got) if got else None


# ------------------------------------------------------------------------------ the scout ----
def remember_scout(session_id: str, owner_id: str, record: dict, interpretation: dict | None) -> None:
    """A landed, full scout (not a preview, not one that failed): keep its record beside it and point the
    digest at it. Never raises."""
    try:
        sha = str((record.get("source") or {}).get("sha256") or "")
        if not sha or not owner_id or record.get("status") not in (None, "scouted") or record.get("preview"):
            return
        _write_json(_check_key(session_id, SCOUTED_COPY), {"unit_key": unit_key(interpretation), "record": record})
        _point(owner_id, sha, "scout", unit_key(interpretation), session_id)
    except Exception as exc:  # noqa: BLE001 - a courtesy for the next upload of the same bytes
        logger.info("geometry reuse: the scout was not indexed (%s)", type(exc).__name__)


def reuse_scout(session_id: str, owner_id: str, source: dict, interpretation: dict | None) -> dict | None:
    """The scout of an earlier check of the same bytes by the same owner, under the same unit, re-stored for
    `session_id` (its skin and pictures copied under the new session's keys) - or None, and the scout runs.
    Never raises."""
    try:
        sha = str((source or {}).get("sha256") or "")
        if not sha or not owner_id:
            return None
        uk = unit_key(interpretation)
        earlier = _pointed(owner_id, sha, "scout", uk)
        if not earlier or earlier == session_id:
            return None
        kept = _read_json(_check_key(earlier, SCOUTED_COPY)) or {}
        record = kept.get("record")
        if kept.get("unit_key") != uk or not isinstance(record, dict) \
                or (record.get("source") or {}).get("sha256") != sha:
            return None
        if EARLY_FACES not in record:
            return None
        if not counted_loose(record):
            return None
        return _copied(record, earlier, session_id, source)
    except Exception as exc:  # noqa: BLE001 - a miss: the scout runs
        logger.info("geometry reuse: no earlier scout used (%s)", type(exc).__name__)
        return None


def counted_loose(record: dict) -> bool:
    """LOOSE-2b: whether a remembered scout may stand for this upload's loose-face count - a CAD reading counted it;
    a surface mesh or a thermal model has none to count. Pure."""
    facts = record.get("facts") if isinstance(record.get("facts"), dict) else {}
    return facts.get("read_as") != "cad" or bool(facts.get(LOOSE_COUNTED))


def _copied(record: dict, earlier: str, session_id: str, source: dict) -> dict | None:
    """`record` with every object it names copied from `earlier`'s folder to `session_id`'s. None when one
    of them is gone."""
    from meshpipeline.contracts.object_storage import ObjectNotFound

    out = {k: v for k, v in json.loads(json.dumps(record)).items()
           if k not in ("status", "written_at", "seconds", "session_id", "preview", "preview_reason")}
    old, new = f"sessions/{earlier}/geometry_check/", f"sessions/{session_id}/geometry_check/"
    keys: list[str] = []
    if out.get("skin_key"):
        keys.append(out["skin_key"])
    keys += [s["object_key"] for s in out.get("snapshots") or [] if s.get("object_key")]
    if isinstance(out.get("upright_sheet"), dict) and out["upright_sheet"].get("object_key"):
        keys.append(out["upright_sheet"]["object_key"])
    thermal = (out.get("facts") or {}).get("thermal_model")
    if isinstance(thermal, dict) and thermal.get("object_key"):
        keys.append(thermal["object_key"])
    # VIEW-1: the edges' classes go with the skin they were read from
    health = (out.get("facts") or {}).get("edge_health")
    if isinstance(health, dict) and health.get("object_key"):
        keys.append(health["object_key"])
    store = _store()
    with tempfile.TemporaryDirectory(prefix="geometry_reuse_") as tmp:
        for k, key in enumerate(keys):
            if not key.startswith(old):
                return None
            local = Path(tmp) / f"o{k}"
            try:
                store.download_file(object_key=key, destination=local)
            except ObjectNotFound:
                return None
            store.upload_file(local_path=local, object_key=new + key[len(old):])
        if out.get(EARLY_FACES):
            # NOTE-17b: the face map goes with the scout (the same bytes, the same map)
            from meshpipeline.application.face_pick import early_name

            name = early_name(str((record.get("source") or {}).get("sha256") or ""))
            try:
                if name:
                    store.download_file(object_key=old + name, destination=Path(tmp) / "faces")
                    store.upload_file(local_path=Path(tmp) / "faces", object_key=new + name)
            except ObjectNotFound:
                return None
    text = json.dumps(out).replace(json.dumps(old)[1:-1], json.dumps(new)[1:-1])
    out = json.loads(text)
    # the new upload's own record of where its bytes are (the same digest, another source row)
    out["source"] = dict(source)
    out["reused_from"] = {"session_id": earlier}
    return out


# ------------------------------------------------------------------------ the FEA measurement ----
def remember_fea(owner_id: str, sha256: str, key: str, record: dict, *, session_id: str = "") -> None:
    try:
        if not owner_id or not sha256 or not session_id or not record.get("measured"):
            return
        sid = session_id
        _write_json(_check_key(sid, FEA_COPY), {"key": key, "record": record})
        _point(owner_id, sha256, "fea", key, sid)
    except Exception as exc:  # noqa: BLE001 - a courtesy
        logger.info("geometry reuse: the FEA measurement was not indexed (%s)", type(exc).__name__)


def known_fea(owner_id: str, sha256: str, key: str) -> dict | None:
    try:
        sid = _pointed(owner_id, sha256, "fea", key)
        if not sid:
            return None
        kept = _read_json(_check_key(sid, FEA_COPY)) or {}
        record = kept.get("record")
        return record if kept.get("key") == key and isinstance(record, dict) else None
    except Exception as exc:  # noqa: BLE001 - a miss
        logger.info("geometry reuse: no earlier FEA measurement used (%s)", type(exc).__name__)
        return None


# ------------------------------------------------------------------------ the engineer's scene ----
#: Bumped when what the engineer's scene of a part holds changes (engineer/gmsh_facts.scene_facts), so an older one
#: is never reused.
SCENE_REUSE_VERSION = 1


def scene_key(scale_to_m) -> str:
    """What the engineer's scene depends on besides the bytes: the unit the part was read in, and the rules the
    check's facts in it were made by (as unit_key)."""
    from meshpipeline.contracts.decision_record import RULES_VERSION
    return f"v{SCENE_REUSE_VERSION}-r{RULES_VERSION}-" + (f"{float(scale_to_m):.12g}" if scale_to_m else "file")


def remember_scene(owner_id: str, sha256: str, session_id: str, scene: dict) -> None:
    """The engineer's reading of the part kept by `session_id` (application/engineer_part.preread) answers the next
    upload of the same bytes by the same owner. Not one whose unit the user gave: that is said of their own
    conversation. Never raises."""
    try:
        loaded = scene.get("loaded") or {}
        if owner_id and sha256 and not (loaded.get("unit") or {}).get("set_by_user"):
            _point(owner_id, sha256, "scene", scene_key(loaded.get("scale_to_m")), session_id)
    except Exception as exc:  # noqa: BLE001 - a courtesy
        logger.info("geometry reuse: the engineer's reading was not indexed (%s)", type(exc).__name__)


def known_scene(owner_id: str, sha256: str, scale_to_m) -> str | None:
    """The session of this owner that holds the engineer's reading of the same bytes in the same unit, or None.
    Never raises."""
    try:
        return _pointed(owner_id, sha256, "scene", scene_key(scale_to_m)) if owner_id and sha256 else None
    except Exception as exc:  # noqa: BLE001 - a miss
        logger.info("geometry reuse: no earlier reading used (%s)", type(exc).__name__)
        return None


__all__ = ["fea_key", "index_key", "known_fea", "known_scene", "remember_fea", "remember_scene", "remember_scout",
           "reuse_scout", "scene_key", "unit_key"]
