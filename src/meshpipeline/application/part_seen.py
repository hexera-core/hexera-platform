# Responsibility: THE PART, AS SEEN (CHAT-llm9) - at upload, the moment the scout's pictures exist, one vision call
#       looks at a few views of the part with the scout's measured facts and stores a short understanding of it
#       (what it looks like it is, its main features, what such a part is usually simulated for), so the chat can
#       talk about the part as someone who has looked at it.
# Owns: part_understanding.json beside the check's scout.json, its per-owner cache by the upload's sha256, the
#       choice of views, the call and the sanitising of its answer, and the views as data URLs for the chat.
# Boundaries: it decides nothing about the part, the route or the mesh - the stored text is context for the chat
#       only (application/part_understanding is the opening roles' "what is this"; this is not that). Never blocks or
#       fails the upload or the check: no pictures, no vision, a failed or slow call -> no understanding, and the chat
#       works from the numbers. The pictures go to the route the naming step's pictures already go to (the
#       reviewer's), so nothing new leaves.
# Collaborates with: application/geometry_check (calls `after_scout` once the scout is stored; check_object_key),
#       contracts/model_inference (call_reviewer_with_tools), agents/intake/reply_writer (reads `load`, `view_urls`).
"""THE PART, AS SEEN (CHAT-llm9).

Areen, 11 Dec: "the system should also be able to see the geometry you uploaded and understand it intelligently,
like computer vision: take snapshots and know what it is before you tell it."

The scout already pictures every part it reads (render/scout_snapshots: overview, iso, top, front, side). Right after
the scout's record is stored - so the stage never waits on it - up to MAX_VIEWS of those pictures (iso first, then the
front, side and top views; the translucent overview with names only when fewer are there) go with the scout's measured
facts to the vision model the naming step already uses, as one call with one tool (`describe_part`). Its answer is
stored as

    sessions/<id>/geometry_check/part_understanding.json
    {"summary", "features": [...], "likely_use": [...], "confidence", "views_used": [...], "from": "pictures",
     "version", "seconds"}

and under the owner's digest index, so the same bytes uploaded again by the same person reuse it with no call.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RULE = "CHAT-llm9"
FILE = "part_understanding.json"
#: bumped when what a stored understanding means changes: an older cache entry is then not reused
VERSION = 1
#: the views looked at, in the order they are preferred (the plain numbered views before the translucent named one)
VIEWS = ("iso", "front", "side", "top", "overview")
MAX_VIEWS = 4
#: what the understanding is said to come from - the chat is told so, and may say "looks like"
FROM = "pictures"

TOOL = {
    "type": "function",
    "function": {
        "name": "describe_part",
        "description": "Say what the pictured part looks like it is, its main features, and what it is usually "
                       "simulated for.",
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "What the part looks like it is, in one sentence "
                                                            "(e.g. a 90-degree pipe elbow with a bolted flange at "
                                                            "each end)."},
                "features": {"type": "array", "items": {"type": "string"},
                             "description": "Its main features as seen: holes, flanges, ribs, thin walls, passages, "
                                            "bosses, fillets, how many bodies."},
                "likely_use": {"type": "array", "items": {"type": "string"},
                               "description": "The kinds of simulation a part like this is usually meshed for."},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1,
                               "description": "How sure you are of the summary from these pictures."},
            },
            "required": ["summary", "features", "likely_use", "confidence"],
        },
    },
}

SYSTEM = ("You are looking at pictures of a CAD part an engineer has just uploaded to a meshing app, with the sizes "
          "its measuring step read. Say what the part looks like it is, its main features, and what such a part is "
          "usually simulated for (FEA or CFD, and which kind). Use the measured numbers for sizes; the pictures are "
          "renders of its surface. If the pictures do not settle what it is, say what it could be and give a low "
          "confidence. Answer by calling describe_part.")


def _check_key(session_id: str) -> str:
    from meshpipeline.application.geometry_check import check_object_key
    return check_object_key(str(session_id), FILE)


def cache_key(owner_id: str, sha256: str) -> str:
    """Per owner, as the scout's own reuse (application/geometry_reuse): never another person's understanding."""
    owner = hashlib.sha256(str(owner_id).encode()).hexdigest()[:32]
    return f"geometry_index/{owner}/{sha256}.understanding.v{VERSION}.json"


def _store():
    from meshpipeline.contracts.object_storage import get_object_store
    return get_object_store()


def _read_json(key: str) -> dict | None:
    try:
        got = json.loads(_store().get_bytes(object_key=key))
    except Exception:  # noqa: BLE001 - not there (or unreadable): none
        return None
    return got if isinstance(got, dict) else None


def _write_json(key: str, value: Mapping) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
        json.dump(dict(value), fh)
        tmp = Path(fh.name)
    try:
        _store().upload_file(local_path=tmp, object_key=key, content_type="application/json")
    finally:
        tmp.unlink(missing_ok=True)


def pick_views(snapshots: Sequence[Mapping] | None, limit: int = MAX_VIEWS) -> list[dict]:
    """The views looked at: iso, then front / side / top, then the overview - at most `limit`. Pure."""
    by_name = {str(s.get("name")): dict(s) for s in snapshots or () if isinstance(s, Mapping) and s.get("object_key")}
    return [by_name[n] for n in VIEWS if n in by_name][:limit]


def facts_text(facts: Mapping, bodies: Sequence[Mapping] = ()) -> str:
    """The scout's measured facts, said for the vision call. Pure."""
    lines = []
    size = facts.get("size_mm")
    if isinstance(size, (list, tuple)) and len(size) == 3:
        try:
            lines.append("Overall size: " + " x ".join(f"{float(v):.4g}" for v in size)
                         + " mm (in the unit the file declares; sometimes that unit is wrong).")
        except (TypeError, ValueError):
            pass
    if facts.get("read_as") == "mesh":
        lines.append("The file is a triangle mesh, so the measurements are close, not exact.")
    rows = [b for b in bodies or () if isinstance(b, Mapping)]
    if rows:
        lines.append(f"Bodies: {len(rows)}.")
        for b in rows[:6]:
            bits = [str(b.get("name") or "a body")]
            try:
                if b.get("size_mm"):
                    bits.append("size " + " x ".join(f"{float(v):.4g}" for v in b["size_mm"]) + " mm")
                for h in list(b.get("holes") or ())[:4]:
                    if isinstance(h, Mapping) and h.get("diameter_mm"):
                        bits.append(f"{h.get('count') or 1} hole(s) of {float(h['diameter_mm']):.3g} mm")
            except (TypeError, ValueError):
                pass
            lines.append("  - " + ", ".join(bits))
    openings = [o for o in facts.get("openings") or () if isinstance(o, Mapping)]
    if openings:
        lines.append(f"The measuring step found {len(openings)} opening(s) (numbered stickers in the pictures).")
    if facts.get("part_name"):
        lines.append(f"The file names the part: {str(facts['part_name'])[:80]}.")
    lines.append("Axis marker in every picture: red +X, green +Y, blue +Z.")
    return "\n".join(lines)


def sanitized(answer: Any) -> dict | None:
    """The model's answer, kept only in the stored shape. None when it holds no summary. Pure."""
    if not isinstance(answer, Mapping):
        return None
    summary = str(answer.get("summary") or "").strip()
    if not summary:
        return None

    def _list(v: Any, n: int) -> list[str]:
        return [str(x).strip()[:160] for x in (v if isinstance(v, (list, tuple)) else ()) if str(x).strip()][:n]
    try:
        conf = min(1.0, max(0.0, float(answer.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        conf = 0.0
    return {"summary": summary[:300], "features": _list(answer.get("features"), 12),
            "likely_use": _list(answer.get("likely_use"), 6), "confidence": round(conf, 2)}


async def _ask_model(messages: list[dict], *, session_id: str, owner_id: str) -> Any:
    # the naming step's own route (the reviewer's): the pictures go nowhere new
    from meshpipeline.contracts import model_inference as llm_router
    result = await llm_router.call_reviewer_with_tools(messages, [TOOL], job_id=f"part-understanding-{session_id}",
                                                       user_id=owner_id)
    for call in getattr(result, "tool_calls", None) or ():
        if getattr(call, "name", "") == "describe_part":
            try:
                return json.loads(call.arguments)
            except (TypeError, ValueError):
                return None
    return None


#: the model call (tests replace it: no live model there)
_ask = _ask_model


def _image_part(path: Path) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64,"
                                                      + base64.b64encode(path.read_bytes()).decode()}}


def _bodies(session_id: str) -> list[dict]:
    try:
        from meshpipeline.application import model_spec
        return [dict(b) for b in (model_spec._facts(str(session_id)) or {}).get("bodies") or ()
                if isinstance(b, Mapping)]
    except Exception:  # noqa: BLE001 - the box alone
        return []


def after_scout(session_id: str, owner_id: str, record: Mapping, *, ask_fn: Callable | None = None,
                timeout_s: float | None = None) -> dict | None:
    """CHAT-llm9: the part's understanding for a stored, full scout - from the owner's cache when the same bytes were
    seen before (no call), else from one vision call on its pictures - stored beside the check and returned. None when
    there is none (the setting off, no pictures, no answer). Run in the scout task after its record is stored, so the
    stage never waits on it. Never raises."""
    started = time.time()
    try:
        from meshpipeline.settings import geometry_check as gcfg
        if not gcfg.PART_UNDERSTANDING_ENABLED or record.get("preview"):
            return None
        sha = str((record.get("source") or {}).get("sha256") or "")
        if sha and owner_id:
            cached = _read_json(cache_key(owner_id, sha))
            if cached and cached.get("version") == VERSION and cached.get("summary"):
                out = {**cached, "reused": True}
                _write_json(_check_key(session_id), out)
                logger.info("part understanding: the same file was seen before - reused, no call (%s) - session=%s",
                            RULE, session_id)
                return out
        views = pick_views(record.get("snapshots"))
        if not views:
            logger.info("part understanding: no pictures, none made (%s) - session=%s", RULE, session_id)
            return None
        facts = record.get("facts") if isinstance(record.get("facts"), Mapping) else {}
        with tempfile.TemporaryDirectory(prefix="part_understanding_") as tmp:
            parts, used = [], []
            for v in views:
                dest = Path(tmp) / f"{v['name']}.png"
                try:
                    _store().download_file(object_key=v["object_key"], destination=dest)
                except Exception as exc:  # noqa: BLE001 - a missing picture costs one view
                    logger.info("part understanding: view %s unavailable (%s)", v["name"], type(exc).__name__)
                    continue
                parts.append(_image_part(dest))
                used.append(str(v["name"]))
            if not parts:
                return None
            text = facts_text(dict(facts or {}), _bodies(session_id)) + "\nPictures, in order: " + ", ".join(used) + "."
            messages: list[dict] = [{"role": "system", "content": SYSTEM},
                        {"role": "user", "content": [{"type": "text", "text": text}, *parts]}]
            cap = float(timeout_s if timeout_s is not None else gcfg.PART_UNDERSTANDING_TIMEOUT_S)
            raw = asyncio.run(asyncio.wait_for((ask_fn or _ask)(messages, session_id=str(session_id),
                                                                owner_id=str(owner_id)), timeout=cap))
        got = sanitized(raw)
        if got is None:
            logger.info("part understanding: the model gave no description (%s) - session=%s", RULE, session_id)
            return None
        out = {**got, "views_used": used, "from": FROM, "version": VERSION, "seconds": round(time.time() - started, 1)}
        _write_json(_check_key(session_id), out)
        if sha and owner_id:
            _write_json(cache_key(owner_id, sha), out)
        logger.info("part understanding: stored in %.1fs from %d views (%s) - session=%s", out["seconds"], len(used),
                    RULE, session_id)
        return out
    except Exception as exc:  # noqa: BLE001 - never the upload's or the check's failure: the chat has the numbers
        logger.warning("part understanding: none made (%s: %s) - session=%s", type(exc).__name__, str(exc)[:200],
                       session_id)
        return None


_LOOK_GUARD = threading.Lock()
_LOOK_LOCKS: dict[str, threading.Lock] = {}


def look_now(session_id: str, owner_id: str, *, timeout_s: float | None = None,
             ask_fn: Callable | None = None) -> dict | None:
    """CHAT-llm12: THE LOOK, TAKEN WHEN THE CHAT ASKS FOR IT. Asked about the part 25 s after the upload, the chat had
    no look yet (the scout's own look comes after the part is fully measured) and could not see the pictures itself
    (dev, 11 Dec). This takes the same look (`after_scout`: the owner's cache by the file's bytes first, else one vision
    call) on the pictures the record holds as it stands - the part's first drawing included - and stores it as the
    scout's would be. The stored look when there is one; one look at a time per session in this process. Blocking.
    Never raises."""
    with _LOOK_GUARD:
        lock = _LOOK_LOCKS.setdefault(str(session_id), threading.Lock())
    try:
        with lock:
            got = load(session_id)
            if got:
                return got
            from meshpipeline.application.geometry_check import read_check
            record = dict(read_check(str(session_id)) or {})
            if not pick_views(record.get("snapshots")):
                return None
            return after_scout(session_id, owner_id, {**record, "preview": False}, ask_fn=ask_fn,
                               timeout_s=timeout_s)
    except Exception as exc:  # noqa: BLE001 - no look: the chat has the numbers
        logger.info("part understanding: no look for the chat (%s) - session=%s", type(exc).__name__, session_id)
        return None


def load(session_id: str) -> dict | None:
    """The stored understanding of the session's part, or None. Never raises."""
    if not session_id:
        return None
    got = _read_json(_check_key(session_id))
    return got if got and got.get("summary") else None


def for_chat(understanding: Mapping | None) -> dict | None:
    """What the chat is told: the understanding, marked as read from pictures (so it may say "looks like"). Pure."""
    if not understanding or not understanding.get("summary"):
        return None
    out = {k: understanding[k] for k in ("summary", "features", "likely_use", "confidence") if k in understanding}
    out["how_it_was_got"] = ("looked at from renders of the uploaded part (views: "
                             + ", ".join(understanding.get("views_used") or ()) + ") with its measured sizes - "
                             "an impression from pictures, not read from the CAD")
    return out


def view_urls(session_id: str, limit: int = MAX_VIEWS) -> list[str]:
    """The part's views as data URLs, for a chat turn that looks at the part itself. [] when there are none. Never
    raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        views = pick_views((read_check(str(session_id)) or {}).get("snapshots"), limit)
        out = []
        with tempfile.TemporaryDirectory(prefix="part_views_") as tmp:
            for v in views:
                dest = Path(tmp) / f"{v['name']}.png"
                try:
                    _store().download_file(object_key=v["object_key"], destination=dest)
                except Exception as exc:  # noqa: BLE001 - one view fewer
                    logger.info("part understanding: view %s unavailable (%s)", v["name"], type(exc).__name__)
                    continue
                out.append(_image_part(dest)["image_url"]["url"])
        return out
    except Exception as exc:  # noqa: BLE001 - no views: the words alone
        logger.info("part understanding: the views could not be read (%s) - session=%s", type(exc).__name__,
                    session_id)
        return []


__all__ = ["FILE", "FROM", "MAX_VIEWS", "RULE", "SYSTEM", "TOOL", "VERSION", "VIEWS", "after_scout", "cache_key",
           "look_now",
           "facts_text", "for_chat", "load", "pick_views", "sanitized", "view_urls"]
