"""NOTE-17: PICKING A FACE ON THE MODEL. The geometry check keeps a face map of every upload (cad/face_map, stored as
`faces.npz` beside the check by the naming, and - NOTE-17b, render first - as `faces_<digest>.npz` by the scout the
moment the part is measured, before anything is said); a click on the settled stage is resolved here to the face under it, named the way the
engines name it (Face_k, Part_k_Face_j, Region_k), with its plain label for the chip and its triangles for the
highlight. On send, the picked faces are verified against the same map (an unknown or changed face is dropped, never
guessed)."""
from __future__ import annotations

import base64
import logging
import tempfile
import threading
import uuid
from collections import OrderedDict
from pathlib import Path

logger = logging.getLogger(__name__)

#: The check's facts key that says a face map is kept: {"token", "faces", "triangles", "basis"}.
FACT_KEY = "face_map"
OBJECT_NAME = "faces.npz"
#: Picks allowed on one message or note.
MAX_PICKS = 20
_CACHE_SIZE = 4
_cache: OrderedDict = OrderedDict()
_lock = threading.Lock()


def object_key(session_id: str, name: str = OBJECT_NAME) -> str:
    from meshpipeline.application.geometry_check import check_object_key
    return check_object_key(str(session_id), name)


def early_name(sha256: str) -> str:
    """NOTE-17b (render first, 11 Dec): the file the scout keeps the face map of an upload under, before any naming -
    named by the upload's own digest, so a map is only ever read for the bytes it was built from. "" with no digest."""
    sha = str(sha256 or "")
    return f"faces_{sha[:16]}.npz" if len(sha) >= 16 else ""


def erasure_keys(session_id: str, scout: dict | None) -> list[str]:
    """The early face map's object key for an erased session (its name follows the upload's digest, read from the
    stored check): what application/privacy_service deletes beside the fixed records."""
    source = (scout or {}).get("source") if isinstance(scout, dict) else None
    name = early_name(str((source or {}).get("sha256") or "")) if isinstance(source, dict) else ""
    return [object_key(session_id, name)] if name else []


def keep(session_id: str, fm, name: str = OBJECT_NAME) -> dict | None:
    """Store a face map for the session's check; what the facts keep (FACT_KEY), or None. Never raises."""
    try:
        from meshpipeline.cad import face_map as FM
        from meshpipeline.contracts.object_storage import get_object_store

        with tempfile.TemporaryDirectory(prefix="face_map_") as tmp:
            path = Path(tmp) / OBJECT_NAME
            path.write_bytes(FM.to_bytes(fm))
            get_object_store().upload_file(local_path=path, object_key=object_key(session_id, name))
        return {"token": uuid.uuid4().hex, "faces": len(fm.names), "triangles": int(len(fm.tris)),
                "basis": fm.basis}
    except Exception as exc:  # noqa: BLE001 - no face pick, never a failed check
        logger.warning("face pick: the face map was not kept (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def _load(session_id: str, token: str, name: str = OBJECT_NAME):
    from meshpipeline.cad import face_map as FM
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    key = (str(session_id), token)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    try:
        fm = FM.from_bytes(get_object_store().get_bytes(object_key=object_key(session_id, name)))
    except ObjectNotFound:
        return None
    with _lock:
        _cache[key] = fm
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return fm


def current(session_id: str):
    """(the session's face map, the skin's unit over the map's) or (None, 1.0) when the check kept none."""
    from meshpipeline.application.geometry_check import read_check

    stored = read_check(str(session_id)) or {}
    facts = stored.get("facts") or {}
    kept = facts.get(FACT_KEY)
    if isinstance(kept, dict) and kept.get("token"):
        fm = _load(str(session_id), str(kept["token"]))
    else:
        # NOTE-17b (render first): no naming yet - the part is on screen and nothing was said. The scout kept the
        # upload's face map by itself, so a click picks a face before the first word
        name = early_name(str((stored.get("source") or {}).get("sha256") or "")) \
            if isinstance(stored.get("source"), dict) else ""
        fm = _load(str(session_id), name, name) if name else None
    if fm is None:
        return None, 1.0
    now = float(facts.get("scale_to_m") or fm.scale_to_m or 1.0)
    return fm, (now / fm.scale_to_m if fm.scale_to_m > 0 else 1.0)


def part_names(session_id: str) -> dict[str, str]:
    """NOTE-52: the parts' own names as the Parts list shows them (id -> name; {} when not measured), so a face chip
    says "Block face 6", not "Part 2 face 6". Never raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        from meshpipeline.application.part_matches import parts_seen
        from meshpipeline.contracts.body_names import of_rows
        seen = parts_seen(read_check(str(session_id)))
        return of_rows([r for r in (seen or {}).get("table") or [] if not r.get("feature")])
    except Exception:  # noqa: BLE001 - the chip says the part's number
        return {}


def _b64(arr) -> str:
    return base64.b64encode(arr.tobytes()).decode("ascii")


def face_at(session_id: str, point_m, normal=None) -> dict | None:
    """The face under a click: {id, label, sig, highlight: {points_b64 (float32 x3, metres), tris_b64 (uint32 x3)}},
    or {"id": None} when the click is on no face. None when the session has no face map."""
    from meshpipeline.cad import face_map as FM

    fm, scale = current(session_id)
    if fm is None:
        return None
    k = FM.face_at(fm, point_m, normal, scale=scale)
    if k is None:
        return {"id": None}
    pts, tris = FM.highlight(fm, k, scale=scale)
    names = part_names(session_id) if "_Face_" in fm.names[k] else {}
    return {"id": fm.names[k], "label": FM.label(fm, k, names), "sig": FM.signature(fm, k, scale=scale),
            "highlight": {"points_b64": _b64(pts), "tris_b64": _b64(tris), "units": "m"}}


def face_among(session_id: str, point_m, names) -> dict | None:
    """CHAT-llm13: the face under a click on a DRAWN patch that stands for known CAD faces (a shell's mid-surface Mid_k,
    shell.json's pairs): of those faces, the one nearest the click - with no distance limit, since a mid-surface lies
    half a plate's thickness from its faces. The same answer as face_at; {"id": None} when none of the names is on the
    map; None when the session has no face map."""
    import numpy as np

    from meshpipeline.cad import face_map as FM

    fm, scale = current(session_id)
    if fm is None:
        return None
    ks = [fm.names.index(str(n)) for n in names or () if str(n) in fm.names]
    try:
        p = np.asarray(point_m, dtype=float).reshape(3) / float(scale)
    except (TypeError, ValueError):
        return {"id": None}
    if not ks or not np.all(np.isfinite(p)):
        return {"id": None}
    xyz = fm.xyz.astype(float)
    best, best_d = None, float("inf")
    for k in ks:
        tris = fm.tris[fm.label == k]
        if not len(tris):
            continue
        q = FM._closest_on_triangles(p, xyz[tris[:, 0]], xyz[tris[:, 1]], xyz[tris[:, 2]])
        d = float(np.min(np.linalg.norm(q - p, axis=1)))
        if d < best_d:
            best, best_d = k, d
    if best is None:
        return {"id": None}
    pts, tris = FM.highlight(fm, best, scale=scale)
    return {"id": fm.names[best], "label": FM.label(fm, best), "sig": FM.signature(fm, best, scale=scale),
            "highlight": {"points_b64": _b64(pts), "tris_b64": _b64(tris), "units": "m"}}


def verify(session_id: str, faces: list) -> tuple[list[dict], list[str]]:
    """The picked faces sent with a message or note, re-read against the session's face map: (kept, dropped labels).
    Kept faces carry the map's own label and signature (the client's words are never trusted for either)."""
    from meshpipeline.cad import face_map as FM

    fm, scale = current(session_id)
    kept: list[dict] = []
    dropped: list[str] = []
    seen: set[str] = set()
    names = part_names(session_id) if fm is not None and any("_Face_" in n for n in fm.names[:1]) else {}
    for f in list(faces or [])[:MAX_PICKS]:
        fid = str((f or {}).get("id") or "") if isinstance(f, dict) else str(getattr(f, "id", "") or "")
        said = str((f or {}).get("label") or fid) if isinstance(f, dict) else str(getattr(f, "label", "") or fid)
        if not fid or fid in seen:
            continue
        seen.add(fid)
        if fm is None or fid not in fm.names:
            dropped.append(said)
            continue
        k = fm.names.index(fid)
        kept.append({"id": fid, "label": FM.label(fm, k, names), "sig": FM.signature(fm, k, scale=scale)})
    return kept, dropped


def refused(dropped: list[str]) -> str:
    """The one plain line a message or note is refused with when a face picked with it is not on the model."""
    names = [str(d) for d in dropped if str(d)] or ["A picked face"]
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    if len(names) == 1:
        return f"{shown} is not on the model. Click the face on the model again, then send."
    return f"{shown} are not on the model. Click the faces on the model again, then send."
