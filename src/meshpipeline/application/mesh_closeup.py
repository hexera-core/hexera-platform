# Responsibility: CHAT-llm13 2b - the chat's look at the delivered mesh at a place: where the place is (a picked face,
# a point, the region or wall a lookup found), the close-up picture of the stored surface there (render/mesh_closeup)
# against the part's own sharp edges, one vision call on it with the numbers measured there, and the words it gives back
# put beside those numbers - marked as an impression from a picture.
# Owns: the place's point and window, the look's tool and system text, its cache per session and place.
# Boundaries: taken only when the chat model asks for it (look_up_mesh's close_up); it decides nothing and changes
# nothing. The picture goes to the route the part's own look already uses (the reviewer's, application/part_seen): no
# new place leaves. Never fails the turn: no surface, no picture, no vision, a failed call -> said, and the numbers stand.
# Collaborates with: application/mesh_lookup (the numbers), application/run_context._read (the stored payload),
# application/geometry_check (the part's skin), agents/intake/executor (look_up_mesh).
"""THE MESH AT A PLACE, LOOKED AT.

look_up_mesh gives the numbers at a place. When the model asks for `close_up` too, the place is pictured from the stored
viewer surface (render/mesh_closeup: the close-up and the same view further out, the CAD's sharp edges over it) and one
vision call reads it with the numbers beside it, answering by `describe_mesh_here`: what the mesh looks like there (rows,
rings, grading, shapes), how it follows the CAD's edges, anything that looks wrong. That answer is what the chat is
given, marked as read from a picture; sizes and counts stay the measured numbers'.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from typing import Any

logger = logging.getLogger(__name__)

RULE = "CHAT-llm13"
VERSION = 2          # CHAT-N6: hidden CAD edges left out, no edge claims without a measure
#: the window round a place with no size of its own: this many times the element size there, within the bounds below
WINDOW_ELEMENTS = 10.0
MIN_HALF_MM, MAX_HALF_FRACTION = 0.2, 0.5
#: how long one look may take before the turn goes on without it
LOOK_TIMEOUT_S = 60.0

TOOL = {
    "type": "function",
    "function": {
        "name": "describe_mesh_here",
        "description": "Say what the mesh looks like at the ringed place in the picture.",
        "parameters": {
            "type": "object",
            "properties": {
                "looks": {"type": "string", "description": "One to three sentences: what the mesh looks like there - "
                          "rows, rings, how the size grades, element shapes, how it sits on the feature."},
                "against_cad": {"type": "string", "description": "Only when the numbers give a measured gap between "
                                "the mesh and the CAD's edges: that gap, from the number. Otherwise 'not measured'."},
                "problems": {"type": "array", "items": {"type": "string"}, "description": "What looks wrong there, "
                             "each in a few words; empty when nothing does."},
                "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
            },
            "required": ["looks", "problems", "confidence"],
        },
    },
}

SYSTEM = ("You are an expert FEA and CFD meshing engineer looking at a close-up render of a delivered mesh at the place "
          "an engineer asked about. Left: the close-up, the place ringed in red; right: the same view further out, "
          "showing where on the part it is. Dark lines are element edges; dark red lines are the CAD's sharp edges "
          "when drawn, to show where the part's features are. The numbers measured there come with the picture and are "
          "the truth for sizes and counts: never contradict them and never invent a number. Describe only what the "
          "picture and the numbers show. A flat picture cannot tell how closely the mesh follows the CAD: never say "
          "element edges cross, miss, cut or fail to trace a CAD edge unless the numbers give a measured gap there. "
          "Answer by calling describe_mesh_here.")

HOW = ("looked at a close-up render of the delivered mesh at that place (one picture, with the numbers measured there) - "
       "an impression from a picture: sizes and counts are the measured numbers'")


def _r(x: float) -> float:
    return float(f"{float(x):.4g}")


def place_of(index: Mapping | None, where: Mapping, found: Mapping, picks: Sequence[Any] = ()) -> dict | None:
    """Where to look, in the delivered mesh's frame (mm): {"at_mm", "half_mm", "size_mm", "normal"} - from a point
    asked, else a picked face's own signature, else the first face or region the lookup found, else the thinnest wall
    of the overview. None when the place has no position."""
    faces = (index or {}).get("faces") or {}

    def size_at(row: Mapping | None) -> float:
        for key in ("edge_mm", "face_width_mm"):
            v = (row or {}).get(key)
            if isinstance(v, Sequence) and len(v) >= 2 and isinstance(v[1], (int, float)) and v[1] > 0:
                return float(v[1])
        v = (row or {}).get("measured_size_mm")
        return float(v) if isinstance(v, (int, float)) and v > 0 else 0.0

    def box_half(row: Mapping | None) -> float:
        b = (row or {}).get("box_mm")
        if isinstance(b, Sequence) and len(b) == 2:
            return 0.5 * max(float(hi) - float(lo) for lo, hi in zip(b[0], b[1], strict=False))
        return 0.0

    at, half, size, normal, row = None, 0.0, 0.0, None, None
    if where.get("point_mm"):
        at = [float(x) for x in list(where["point_mm"])[:3]]
        half = float(where.get("radius_mm") or 0.0)
    if at is None:
        for p in picks:
            sig = p.get("sig") if isinstance(p, Mapping) else None
            try:
                at = [float(x) * 1e3 for x in sig["centroid_m"]][:3]  # type: ignore[index]
                normal = [float(x) for x in (sig.get("normal") or ())][:3] or None  # type: ignore[union-attr]
                half = math.sqrt(max(float(sig.get("area_m2") or 0.0), 0.0)) * 1e3 * 0.6  # type: ignore[union-attr]
                break
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
    if at is None:
        names = []
        for key in ("at_faces", "by_kind"):
            got = (found.get(key) or {}).get("faces") if isinstance(found.get(key), Mapping) else None
            names += list(got or ())
        for name in names:
            got_row = ((found.get("at_faces") or {}).get("faces") or {}).get(name) or {}
            region = (got_row.get("matched") or {}).get("region") if isinstance(got_row, Mapping) else None
            row = faces.get(region or name)
            if isinstance(row, Mapping) and row.get("centre_mm"):
                at, half = [float(x) for x in row["centre_mm"]], box_half(row)
                break
    if at is None:
        ov = found.get("overview") or {}
        thin = (ov.get("thinnest_walls") or [None])[0] if isinstance(ov, Mapping) else None
        if isinstance(thin, Mapping) and thin.get("at_mm"):
            at = [float(x) for x in thin["at_mm"]]
            size = float(thin.get("size_mm") or 0.0)
    if at is None or len(at) != 3:
        return None
    if row is None and faces:
        row = min(faces.values(), key=lambda f: sum((float(a) - float(b)) ** 2 for a, b in
                                                     zip(at, f.get("centre_mm") or [math.inf] * 3, strict=False)))
    size = size or size_at(row)
    span = 0.0
    boxes = [f.get("box_mm") for f in faces.values() if len(f.get("box_mm") or ()) == 2]
    if boxes:
        span = max(max(float(b[1][i]) for b in boxes) - min(float(b[0][i]) for b in boxes) for i in range(3))
    want = max(WINDOW_ELEMENTS * size, MIN_HALF_MM)
    if span > 0:                                  # never wider than half the part, so the close-up stays close
        want = min(want, MAX_HALF_FRACTION * span)
    want = max(want, half * 1.4)                  # a big place (a whole face) is seen whole
    return {"at_mm": [_r(x) for x in at], "half_mm": _r(want), "size_mm": _r(size) if size else None,
            "normal": normal}


def _key(session_id: str, job_id: str, place: Mapping) -> str:
    from meshpipeline.application.geometry_check import check_object_key
    h = hashlib.sha256(json.dumps([job_id, place.get("at_mm"), place.get("half_mm"), VERSION]).encode()).hexdigest()
    return check_object_key(str(session_id), f"closeups/{h[:20]}.json")


def _skin_in_frame(skin: Mapping | None, surface_faces) -> Mapping | None:
    """The part's skin when its sharp edges lie in the mesh's frame (their box within 5 % of the mesh's), else None:
    edges drawn in another frame would mislead."""
    import numpy as np

    from meshpipeline.render.mesh_closeup import _cad_segments, _scale
    if not skin or surface_faces is None:
        return None
    segs = _cad_segments(skin, _scale(str(skin.get("mesh_units") or "m")))
    if not len(segs):
        return None
    pts, cen = segs.reshape(-1, 3), surface_faces[0]
    a_lo, a_hi, b_lo, b_hi = pts.min(axis=0), pts.max(axis=0), cen.min(axis=0), cen.max(axis=0)
    diag = float(np.linalg.norm(b_hi - b_lo)) or 1.0
    return skin if max(np.abs(a_lo - b_lo).max(), np.abs(a_hi - b_hi).max()) <= 0.05 * diag else None


def _put_json(store: Any, key: str, value: Mapping) -> None:
    import tempfile
    from pathlib import Path
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(dict(value), fh)
        tmp = Path(fh.name)
    try:
        store.upload_file(local_path=tmp, object_key=key, content_type="application/json")
    finally:
        tmp.unlink(missing_ok=True)


async def _ask_model(messages: list[dict], *, session_id: str, owner_id: str) -> Any:
    # the part's own look's route (the reviewer's, application/part_seen): the picture goes nowhere new
    from meshpipeline.contracts import model_inference as llm_router
    result = await llm_router.call_reviewer_with_tools(messages, [TOOL], job_id=f"mesh-closeup-{session_id}",
                                                       user_id=owner_id)
    for call in getattr(result, "tool_calls", None) or ():
        if getattr(call, "name", "") == "describe_mesh_here":
            try:
                return json.loads(call.arguments)
            except (TypeError, ValueError):
                return None
    return None


#: the vision call (tests replace it: no live model there)
_ask = _ask_model


def _clean(answer: Any) -> dict | None:
    if not isinstance(answer, Mapping) or not str(answer.get("looks") or "").strip():
        return None
    out = {"looks": " ".join(str(answer["looks"]).split())[:600],
           "problems": [" ".join(str(p).split())[:160] for p in (answer.get("problems") or ()) if str(p).strip()][:6],
           "confidence": str(answer.get("confidence") or "low")}
    if str(answer.get("against_cad") or "").strip():
        out["against_cad"] = " ".join(str(answer["against_cad"]).split())[:300]
    return out


async def look(job_id: str, session_id: str, owner_id: str, index: Mapping | None, where: Mapping, found: Mapping, *,
               picks: Sequence[Any] = (), reader: Callable | None = None, skin_reader: Callable | None = None,
               ask_fn: Callable | None = None, store: Any = None) -> dict:
    """The look at the place a lookup found (see the module): {"looks", "problems", "confidence", "against_cad"?,
    "at_mm", "window_mm", "how_it_was_got"} or {"not_held": why}. Never raises."""
    try:
        place = place_of(index, where, found, picks)
        if place is None:
            return {"not_held": "this place has no position to picture: name a face, a point or a kind of place"}
        key = _key(session_id, job_id, place) if session_id else ""
        st = store
        if st is None:
            from meshpipeline.contracts.object_storage import get_object_store
            st = get_object_store()
        if key:
            try:
                held = json.loads(st.get_bytes(object_key=key))
                if isinstance(held, Mapping) and held.get("looks"):
                    return dict(held)
            except Exception:  # noqa: BLE001 - not looked at yet
                pass
        if reader is None:
            from meshpipeline.application.run_context import _read as reader
        _job, viewer = await reader(str(job_id))
        surface = (viewer or {}).get("surface") if isinstance(viewer, Mapping) else None
        if not isinstance(surface, Mapping):
            return {"not_held": "the delivered mesh's surface could not be read for a picture"}
        skin = None
        try:
            if skin_reader is not None:
                skin = await skin_reader(session_id)
            elif session_id:
                from meshpipeline.application.geometry_check import check_object_key
                raw = await asyncio.to_thread(lambda: st.get_bytes(object_key=check_object_key(session_id,
                                                                                               "skin.json")))
                skin = json.loads(raw)
        except Exception:  # noqa: BLE001 - no CAD edges: the mesh alone
            skin = None
        from meshpipeline.render import mesh_closeup as MC
        faces = await asyncio.to_thread(MC.faces_mm, surface)
        skin = _skin_in_frame(skin, faces)
        got = await asyncio.to_thread(MC.picture, surface, place["at_mm"], float(place["half_mm"]), skin=skin,
                                      normal_hint=place.get("normal"), ring_mm=float(place.get("size_mm") or 0) * 2,
                                      faces=faces)
        if not got:
            return {"not_held": "no element of the delivered mesh lies at that place to picture"}
        png, drawn = got
        facts = json.dumps({"at_mm": place["at_mm"], "numbers_there": found}, ensure_ascii=False, default=str)[:6000]
        messages = [{"role": "system", "content": SYSTEM},
                    {"role": "user", "content": [
                        {"type": "text", "text": "Measured at this place on the delivered mesh:\n" + facts},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,"
                                                                  + base64.b64encode(png).decode()}}]}]
        ask = ask_fn or _ask
        try:
            answer = await asyncio.wait_for(ask(messages, session_id=session_id, owner_id=owner_id),
                                            timeout=LOOK_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - no look: the numbers stand
            logger.info("mesh close-up: no look (%s) - session=%s", type(exc).__name__, session_id)
            return {"not_held": "the close-up could not be looked at just now: answer from the numbers"}
        seen = _clean(answer)
        if not seen:
            return {"not_held": "the close-up gave no reading: answer from the numbers"}
        out = {**seen, "at_mm": place["at_mm"], "window_mm": drawn["window_mm"],
               "cad_edges_drawn": drawn["cad_edges_drawn"], "how_it_was_got": HOW}
        if key:
            try:
                await asyncio.to_thread(_put_json, st, key, out)
            except Exception:  # noqa: BLE001 - looked at again next time
                pass
        logger.info("mesh close-up: looked at %s (window %s mm) - session=%s", place["at_mm"], drawn["window_mm"],
                    session_id)
        return out
    except Exception as exc:  # noqa: BLE001 - the numbers stand alone
        logger.info("mesh close-up: failed (%s: %s)", type(exc).__name__, str(exc)[:160])
        return {"not_held": "the close-up could not be made: answer from the numbers"}


__all__ = ["HOW", "RULE", "TOOL", "look", "place_of"]
