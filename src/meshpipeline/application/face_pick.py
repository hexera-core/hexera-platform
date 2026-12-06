"""NOTE-17: PICKING A FACE ON THE MODEL. The geometry check keeps a face map of every upload (cad/face_map, stored as
`faces.npz` beside the check); a click on the settled stage is resolved here to the face under it, named the way the
engines name it (Face_k, Part_k_Face_j, Region_k), with its plain label for the chip and its triangles for the
highlight. On send, the picked faces are verified against the same map (an unknown or changed face is dropped, never
guessed)."""
from __future__ import annotations

import base64
import logging
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

logger = logging.getLogger(__name__)

#: The check's facts key that says a face map is kept: {"token", "faces", "triangles", "basis"}.
FACT_KEY = "face_map"
OBJECT_NAME = "faces.npz"
#: THE MAP IN FORCE BEFORE, kept beside it (keep moves it here before storing a new one): a re-check that stored its map
#: and then failed - or was overtaken by an older check's record - leaves the record naming the map before, which
#: must still load, never a session whose faces cannot be picked until it is checked again. One deep, a fixed name
#: (the erasure deletes it by name: application/privacy_service)
PREVIOUS_NAME = "faces.prev.npz"
#: Picks allowed on one message or note.
MAX_PICKS = 20
#: the stored map carries its token as one more array of the .npz, so a token loads only its own map (_load): the object
#: is one per session, and a check that kept a new map but had not yet recorded its token would otherwise pair the two.
#: Inside the archive, not in front of it: a reader that predates it (cad/face_map.from_bytes) reads the arrays it
#: knows and ignores this one, so an API and a worker on different images both still read every map
MAP_ID_ARRAY = "map_id"
_CACHE_SIZE = 4
_cache: OrderedDict = OrderedDict()
#: (session, token) pairs whose map has loaded, until when: what token_of (GET /check, polled every few seconds) asks,
#: answered without the map - the map cache holds 4, so with more stages open every poll would fetch and unpack a map
#: again. For a while only: another process may have kept a newer map under the object (a re-check), which a fresh
#: read finds - then the poll says the marks are lost, never offers marks every confirmation refuses for ever
_SEEN_SIZE = 512
_SEEN_S = 60.0
_seen: OrderedDict = OrderedDict()
#: ...and those whose map is not there (gone, or a newer map under the object - a store error raises and is not kept),
#: until when: a recorded token's map does not come back (keep uploads before the token is recorded), so a poll waits
#: this long to read again
_MISSED_S = 30.0
_missed: OrderedDict = OrderedDict()
_lock = threading.Lock()


def object_key(session_id: str, name: str = OBJECT_NAME) -> str:
    from meshpipeline.application.geometry_check import check_object_key
    return check_object_key(str(session_id), name)


def keep(session_id: str, fm) -> dict | None:
    """Store a face map for the session's check; what the facts keep (FACT_KEY), or None. Never raises."""
    try:
        from meshpipeline.cad import face_map as FM
        from meshpipeline.contracts.object_storage import get_object_store

        token = uuid.uuid4().hex
        store = get_object_store()
        with tempfile.TemporaryDirectory(prefix="face_map_") as tmp:
            _keep_previous(store, session_id, Path(tmp) / PREVIOUS_NAME)
            path = Path(tmp) / OBJECT_NAME
            path.write_bytes(_sealed(FM.to_bytes(fm), token))
            store.upload_file(local_path=path, object_key=object_key(session_id))
        return {"token": token, "faces": len(fm.names), "triangles": int(len(fm.tris)), "basis": fm.basis}
    except Exception as exc:  # noqa: BLE001 - no face pick, never a failed check
        logger.warning("face pick: the face map was not kept (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def _keep_previous(store, session_id: str, path: Path) -> None:
    """The map in force, moved to PREVIOUS_NAME before a new one replaces it - only when it IS the map in force (the
    record's token): a map a failed re-check stored and never recorded is an orphan, and moving it would push out the
    very map the record still names. Best effort: without it a failed re-check leaves the faces unpickable until the
    next check, as before there was one."""
    from meshpipeline.application.geometry_check import read_check
    from meshpipeline.contracts.object_storage import ObjectNotFound
    try:
        kept = ((read_check(str(session_id)) or {}).get("facts") or {}).get(FACT_KEY)
        recorded = str(kept.get("token") or "") if isinstance(kept, dict) else ""
        if not recorded:
            # NO RECORD NAMES A MAP (a session's first check, or one from before the token): the map before is read
            # only under a recorded token (_load), so there is nothing to keep - and nothing is downloaded to find out
            return
        data = store.get_bytes(object_key=object_key(session_id))
        sealed = _seal_of(data)
        if sealed is not None and sealed != recorded:
            logger.info("face pick: the stored map is not the recorded one - the map before stays")
            return
        if sealed is None:
            # A MAP WITH NO SEAL is the recorded one only as far as its counts agree with the record's (as _load reads
            # one): sealed with the recorded token without that, another check's map (an older image during a
            # rollout) would be read as the recorded one ever after - and marks checked against faces numbered anew
            from meshpipeline.cad import face_map as FM
            if _counts_differ(FM.from_bytes(data), kept):
                logger.info("face pick: the stored map has no seal and is not the recorded one - the map before stays")
                return
        # a map kept before the seal is sealed now with the token its record names: the map before is read only under
        # its own token (_load), and an unsealed one would never be
        path.write_bytes(_sealed(data, recorded) if sealed is None else data)
        store.upload_file(local_path=path, object_key=object_key(session_id, PREVIOUS_NAME))
    except ObjectNotFound:
        return
    except Exception as exc:  # noqa: BLE001 - the new map is still kept
        logger.info("face pick: the map before was not kept (%s)", type(exc).__name__)


def _counts_differ(fm, kept) -> bool:
    """Whether a map's face and triangle counts differ from those its record kept (FACT_KEY) - a map with no seal is
    the recorded one only as far as they agree."""
    if not isinstance(kept, dict):
        return False
    have = {"faces": len(fm.names), "triangles": int(len(fm.tris))}
    for k, n in have.items():
        want = kept.get(k)
        try:
            if want is not None and int(want) != n:
                return True
        except (TypeError, ValueError):
            continue                     # a count the record did not keep as a number says nothing either way
    return False


def _load(session_id: str, token: str, kept=None):
    """The face map stored for the session, read under `token` (its seal), else the map before when that is its. A map
    with NO seal (kept before the seal - main's, or by a check on an older image during a rollout) is read under any
    token only while its face and triangle counts agree with the record's (`kept`): a map another check stored would
    number its faces anew, and marks checked against it would name other faces."""
    from meshpipeline.cad import face_map as FM
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    key = (str(session_id), token)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    try:
        data = get_object_store().get_bytes(object_key=object_key(session_id))
    except ObjectNotFound:
        # NO MAP IN FORCE (a re-check kept the map before, then failed to store its own): the map before, when the
        # token is its - never "no map" while the one the record names is still stored
        try:
            data = get_object_store().get_bytes(object_key=object_key(session_id, PREVIOUS_NAME))
        except ObjectNotFound:
            data = b""
        if not data or _seal_of(data) != token:
            with _lock:                     # no map: never remembered as loaded (token_of answers from what it remembers)
                _seen.pop(key, None)
                _cache.pop(key, None)
            return None
    sealed = _seal_of(data)
    if sealed is not None and sealed != token:
        # the map before, when the token is its: the record still names it (a re-check stored its map and failed, or
        # an older check's record landed last)
        try:
            before = get_object_store().get_bytes(object_key=object_key(session_id, PREVIOUS_NAME))
        except ObjectNotFound:
            before = b""
        if before and _seal_of(before) == token:
            data, sealed = before, token
    if sealed is not None and sealed != token:
        # ANOTHER MAP stands where this token's was, and the map before is not it either (two checks since): never read
        # under a token that is not its own - the marks it would check name faces of another
        # numbering. Not cached: the token in force will load it. (A map kept before the seal has none: read as the
        # session's one map, as it always was.) Nor remembered as loaded any more: token_of answers from what it
        # remembers, and must not keep offering marks this process can no longer confirm
        with _lock:
            _seen.pop(key, None)
            _cache.pop(key, None)
        return None
    try:
        fm = FM.from_bytes(data)
    except Exception as exc:  # noqa: BLE001 - a map that will not parse is no map: never a store that failed
        # READ BUT NOT PARSED (truncated, corrupt): the same answer every time, so it is no map - marks are not shown
        # again and a confirmation carrying them is told to mark again (MARKS_NO_MAP), never "confirm again" (503)
        # forever. A store that fails still raises, above
        logger.warning("face pick: the stored face map could not be read (%s) - no map", type(exc).__name__)
        with _lock:
            _seen.pop(key, None)
            _cache.pop(key, None)
        return None
    if sealed is None and _counts_differ(fm, kept):
        logger.warning("face pick: the stored map has no seal and is not the one its record kept - no map")
        with _lock:
            _seen.pop(key, None)
            _cache.pop(key, None)
        return None
    with _lock:
        _cache[key] = fm
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
        _seen[key] = time.monotonic() + _SEEN_S
        while len(_seen) > _SEEN_SIZE:
            _seen.popitem(last=False)
    return fm


def _sealed(npz: bytes, token: str) -> bytes:
    """`npz` (cad/face_map.to_bytes) with MAP_ID_ARRAY added."""
    import io

    import numpy as np
    with np.load(io.BytesIO(npz), allow_pickle=False) as z:
        arrays = {k: z[k] for k in z.files}
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays, **{MAP_ID_ARRAY: np.array(token)})
    return buf.getvalue()


def _seal_of(data: bytes) -> str | None:
    """The token a stored map was sealed with, or None for a map kept before the seal (or not an archive)."""
    import io

    import numpy as np
    try:
        with np.load(io.BytesIO(data), allow_pickle=False) as z:
            return str(z[MAP_ID_ARRAY]) if MAP_ID_ARRAY in z.files else None
    except Exception:  # noqa: BLE001 - from_bytes says what is wrong with it
        return None


def snapshot(session_id: str):
    """(the session's face map, the skin's unit over the map's, the map's token) from ONE read of the check record, or
    (None, 1.0, "") when the check kept none or its map will not load. The token is new for every map the check keeps
    (keep), so marks checked against this map and stored with its token name its faces. The object is one per session
    but carries its own token (_load): read under any other token - the check kept a new map and has not recorded its
    token yet - it is no map at all, never the new map under the old token."""
    from meshpipeline.application.geometry_check import read_check

    stored = read_check(str(session_id)) or {}
    facts = stored.get("facts") or {}
    kept = facts.get(FACT_KEY)
    if not isinstance(kept, dict) or not kept.get("token"):
        return None, 1.0, ""
    fm = _load(str(session_id), str(kept["token"]), kept)
    if fm is None:
        return None, 1.0, ""
    now = float(facts.get("scale_to_m") or fm.scale_to_m or 1.0)
    return fm, (now / fm.scale_to_m if fm.scale_to_m > 0 else 1.0), str(kept["token"])


def token_of(session_id: str, facts) -> str:
    """The token of the session's face map, from a check record's facts the caller already read (GET /check, polled): the map's token when
    its map loads - remembered per token, so a poll reads the store once a _SEEN_S for a map that loaded and once a
    _MISSED_S for one that did not - else ""."""
    kept = (facts or {}).get(FACT_KEY) if isinstance(facts, dict) else None
    if not isinstance(kept, dict) or not kept.get("token"):
        return ""
    key = (str(session_id), str(kept["token"]))
    with _lock:
        now = time.monotonic()
        if _seen.get(key, 0.0) > now:
            _seen.move_to_end(key)
            return key[1]
        # not remembered now (its while over, or pushed out of the 512): read the store afresh, not the map cache -
        # which would answer for the same map for as long as it holds it
        _seen.pop(key, None)
        _cache.pop(key, None)
        if _missed.get(key, 0.0) > now:
            return ""
    if _load(*key, kept) is not None:
        return key[1]
    with _lock:
        _missed[key] = time.monotonic() + _MISSED_S
        while len(_missed) > _SEEN_SIZE:
            _missed.popitem(last=False)
    return ""


def current(session_id: str):
    """(the session's face map, the skin's unit over the map's) or (None, 1.0) when the check kept none."""
    fm, scale, _ = snapshot(session_id)
    return fm, scale


def _b64(arr) -> str:
    return base64.b64encode(arr.tobytes()).decode("ascii")


def face_at(session_id: str, point_m, normal=None) -> dict | None:
    """The face under a click: {id, label, sig, map, highlight: {points_b64 (float32 x3, metres), tris_b64 (uint32
    x3)}}, or {"id": None} when the click is on no face. None when the session has no face map. `map` is the token of
    the map the face was read on: a mark sent back with it is refused on any other map (a check run again may number
    the faces anew, so the same id there can be another face)."""
    from meshpipeline.cad import face_map as FM

    fm, scale, token = snapshot(session_id)
    if fm is None:
        return None
    k = FM.face_at(fm, point_m, normal, scale=scale)
    if k is None:
        return {"id": None}
    return _face(fm, k, scale, token)


def face_by_id(session_id: str, face_id: str) -> dict | None:
    """face_at's answer for a face named by its id (a mark confirmed before, drawn again): {"id": None} when the map
    has no such face. None when the session has no face map."""
    fm, scale, token = snapshot(session_id)
    if fm is None:
        return None
    if str(face_id) not in fm.names:
        return {"id": None}
    return _face(fm, fm.names.index(str(face_id)), scale, token)


def _face(fm, k: int, scale: float, token: str) -> dict:
    from meshpipeline.cad import face_map as FM

    pts, tris = FM.highlight(fm, k, scale=scale)
    return {"id": fm.names[k], "label": FM.label(fm, k), "sig": FM.signature(fm, k, scale=scale), "map": token,
            "highlight": {"points_b64": _b64(pts), "tris_b64": _b64(tris), "units": "m"}}


def verify(session_id: str, faces: list) -> tuple[list[dict], list[str]]:
    """The picked faces sent with a message or note, re-read against the session's face map: (kept, dropped labels).
    Kept faces carry the map's own label and signature (the client's words are never trusted for either)."""
    fm, scale = current(session_id)
    return verify_on(fm, scale, faces)


def verify_on(fm, scale: float, faces: list) -> tuple[list[dict], list[str]]:
    """verify against a map already read (snapshot), so several checks of one request share one map."""
    from meshpipeline.cad import face_map as FM

    kept: list[dict] = []
    dropped: list[str] = []
    seen: set[str] = set()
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
        kept.append({"id": fid, "label": FM.label(fm, k), "sig": FM.signature(fm, k, scale=scale)})
    return kept, dropped


def diag_on(fm, scale: float) -> float:
    """The part's diagonal in metres, from a face map already read in the unit in force (as signature reads it); 0.0
    without a map. What lets a pick be matched to the part a run reads in another unit."""
    import numpy as np

    if fm is None or not len(fm.xyz):
        return 0.0
    return float(np.linalg.norm(fm.xyz.max(axis=0) - fm.xyz.min(axis=0))) * float(scale)


def _unit_ratios() -> tuple[float, ...]:
    """Every ratio between two units a part can be read in (contracts/geometry_units.SCALE_TO_METRES), 1.0 first: a
    note's face was signed in the unit in force when it was sent, and may be matched under another one now. Built from
    the units themselves, so no pair is missed (a hand-listed set once left out m/cm and m/in)."""
    from meshpipeline.contracts.geometry_units import SCALE_TO_METRES
    scales = list(SCALE_TO_METRES.values())
    others = sorted({a / b for a in scales for b in scales if a != b})
    return (1.0, *others)


#: the ratios between the units a part can be read in, the one in force first (_unit_ratios)
_UNIT_RATIOS = _unit_ratios()


def _still_there(fm, fid: str, sig, scale: float, taken: frozenset) -> str | None:
    """The face of `fm` that is the one picked as `fid` with `sig`. Under the unit in force: face_map.find_face (the
    same id with that area and centre, else the ONE face that has them - a check run again may number the faces anew).
    Under another unit (one confirmed after the note): only the same id with that area and centre - a unit changed
    numbers no face anew, and a search of the whole map at every ratio could fit an unrelated face, protecting it in
    place of the one picked. None when no face fits, never guessed."""
    from meshpipeline.cad import face_map as FM

    if not isinstance(sig, dict):
        return None
    found = FM.find_face(fm, fid, sig, scale=scale, taken=taken)
    if found is not None:
        return found
    for r in _UNIT_RATIOS[1:]:
        if FM.same_face(fm, fid, sig, scale=scale * r):
            return str(fid)
    return None


def noted_faces(session_id: str, notes) -> tuple[list[dict], float, int]:
    """The faces picked on the model with the user's own notes (NOTE-17: a size or refinement for THOSE faces), as
    {id, sig}, and the part's diagonal in metres they are measured against - both read now from the session's face
    map in the unit in force, so a unit changed after the note cannot move them. Each face is the one the note picked,
    checked against the signature the note stored (_still_there), never whatever face now has its id; one no longer on
    the map is left out and logged. The simplification keeps every feature on or next to them
    (cad/simplify/simplify.pick_boxes): a face asked to be meshed finely is never removed first. Each once, in the
    order picked, with how many picks could NOT be placed (no map: every one) - the caller refuses the simplification
    over any, rather than run with a picked face unprotected. ([], 0.0, 0) with none picked."""
    import json

    from meshpipeline.cad import face_map as FM
    from meshpipeline.contracts.user_notes import own_notes

    picked: list[tuple[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for n in own_notes(notes):
        for f in n.get("faces") or ():
            fid = str(f.get("id") or "") if isinstance(f, dict) else ""
            # ONCE PER FACE PICKED, by its id AND what was stored of it: two notes either side of a re-check can name
            # two faces by the same id (the map numbered anew) - each is placed, never the later one dropped unseen
            key = (fid, json.dumps(f.get("sig"), sort_keys=True, default=str)) if fid else None
            if key and key not in seen:
                seen.add(key)
                picked.append((fid, f.get("sig")))
    if not picked:
        return [], 0.0, 0
    fm, scale = current(session_id)
    if fm is None or not len(fm.xyz):
        logger.warning("face pick: %d face(s) picked with notes have no face map to be placed on", len(picked))
        return [], 0.0, len(picked)
    # ONLY THE READ ABOVE MAY RAISE (the caller reads a failed store again, then says the picks could not be read): a
    # map read but not placed through (its arrays out of step) gives the same answer every time, so every pick is
    # counted as not placed - never read again for nothing, nor said as a store that failed
    try:
        faces: list[dict] = []
        lost = 0
        # THE PICKS STILL ON THEIR OWN NUMBERS FIRST (as part_words.with_picks places them): a renumbered pick that is
        # searched for while one of them is not yet placed would fit both its own new face and that one - two fits,
        # never guessed between, and a pick still on the part counted lost (the simplification then refused)
        exact = frozenset(fid for fid, sig in picked
                          if isinstance(sig, dict) and FM.same_face(fm, fid, sig, scale=scale))

        def _where(sig) -> str:
            # what was stored of a picked face: two picks that stored the same are ONE face picked twice (under two
            # numbers, either side of a re-check) - never told apart by elimination onto a neighbour that also fits
            return json.dumps({"a": (sig or {}).get("area_m2"), "c": (sig or {}).get("centroid_m")}, sort_keys=True,
                              default=str) if isinstance(sig, dict) else ""
        exact_where = {_where(sig) for fid, sig in picked if fid in exact}
        placed_where: set[str] = set()
        for fid, sig in picked:
            here = _where(sig)
            if fid not in exact and here and (here in exact_where or here in placed_where):
                continue        # the same face as a pick already placed (or still on its own number): kept once
            placed = frozenset(f["id"] for f in faces)
            now = _still_there(fm, fid, sig, scale, placed | (exact - {fid}))
            if now is None:
                again = _still_there(fm, fid, sig, scale, frozenset())
                if again is not None and again in exact:
                    continue        # the same face another pick still is on its own number: one face, kept once
                lost += 1
                continue
            taken = placed
            if now in taken:
                # an earlier pick, renumbered, already is this face (find_face's own-id match does not look at `taken`)
                continue
            faces.append({"id": now, "sig": FM.signature(fm, fm.names.index(now), scale=scale)})
            if here:
                placed_where.add(here)
        diag = diag_on(fm, scale)
    except Exception as exc:  # noqa: BLE001 - every pick unplaced: the simplification refuses, as for a lost face
        logger.warning("face pick: the %d face(s) picked with notes could not be placed on the face map (%s)",
                       len(picked), type(exc).__name__)
        return [], 0.0, len(picked)
    if lost:
        logger.warning("face pick: %d face(s) picked with notes are no longer on the model", lost)
    return faces, diag, lost


def refused(dropped: list[str]) -> str:
    """The one plain line a message or note is refused with when a face picked with it is not on the model."""
    names = [str(d) for d in dropped if str(d)] or ["A picked face"]
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    if len(names) == 1:
        return f"{shown} is not on the model. Click the face on the model again, then send."
    return f"{shown} are not on the model. Click the faces on the model again, then send."
