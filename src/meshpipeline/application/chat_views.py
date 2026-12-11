# Responsibility: THE DELIVERED MESH, AS THE CHAT SEES IT (CHAT-llm10) - a few pictures of a finished mesh kept for the
#       chat, and read back for a turn after delivery. The pictures are the AI reviewer's own (its CAD-against-mesh
#       views and the first and last screens of its look at the mesh): nothing is rendered a second time.
# Owns: which of the review's pictures are kept (`pick`), their keys (jobs/<job>/chat_views/...), their index with a
#       caption each, and reading them back as data URLs (`view_urls`).
# Boundaries: kept at delivery by application/artifact_uploader (optional entries: a picture that cannot be kept never
#       costs the user their mesh); read by the chat. Decides nothing about the mesh.
from __future__ import annotations

import base64
import json
import logging
from collections.abc import Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

RULE = "CHAT-llm10"
MAX_VIEWS = 4
#: the reviewer's CAD-against-mesh views (agents/reviewer/cad_views), in the order they are kept, with what each shows
CAD_VIEWS = (("cad_compare_body", "the whole delivered mesh against the CAD"),
             ("cad_compare_thin", "the delivered mesh at its thinnest place, against the CAD"),
             ("cad_compare_edge", "the delivered mesh at a sharp edge, against the CAD"))
INDEX = "index.json"


def prefix(job_id: str) -> str:
    return f"jobs/{job_id}/chat_views/"


def _latest_review(workspace: Path) -> Path | None:
    dirs = [d for d in Path(workspace).glob("review_*") if d.is_dir()]
    return max(dirs, key=lambda d: d.stat().st_mtime) if dirs else None


def pick(workspace) -> list[tuple[Path, str]]:
    """The pictures kept for the chat: the reviewer's CAD comparisons first, then the first and the last screen of its
    look at the mesh - at most MAX_VIEWS, each with a caption. [] when the review left none. Never raises."""
    try:
        review = _latest_review(Path(workspace))
        if review is None:
            return []
        out: list[tuple[Path, str]] = []
        for name, caption in CAD_VIEWS:
            found = next(iter(sorted(review.rglob(f"{name}.png"))), None)
            if found is not None:
                out.append((found, caption))
        shots = sorted(p for p in review.glob("[0-9][0-9][0-9].png"))
        if shots:
            out.append((shots[0], "the reviewer's first view of the delivered mesh"))
            if len(shots) > 1:
                out.append((shots[-1], "the reviewer's last view of the delivered mesh (where it looked last)"))
        return out[:MAX_VIEWS]
    except Exception as exc:  # noqa: BLE001 - no pictures: the chat has the numbers
        logger.info("chat views: none picked (%s)", type(exc).__name__)
        return []


def planned(job_id: str, workspace, scratch: list[Path]) -> list[tuple[str, str, str, Path]]:
    """(logical key, object key, content type, local path) for each kept picture and their index - what the
    uploader adds as optional entries. [] when there is nothing to keep. Never raises."""
    try:
        got = pick(workspace)
        if not got:
            return []
        out, index = [], []
        for i, (path, caption) in enumerate(got):
            key = f"{prefix(job_id)}{i}.png"
            out.append((f"chat_view_{i}", key, "image/png", path))
            index.append({"key": key, "caption": caption})
        idx = Path(workspace) / f".chat_views_{job_id}.json"
        idx.write_text(json.dumps({"views": index}))
        scratch.append(idx)
        out.append(("chat_views_index", prefix(job_id) + INDEX, "application/json", idx))
        return out
    except Exception as exc:  # noqa: BLE001 - the mesh ships without them
        logger.info("chat views: none kept (%s)", type(exc).__name__)
        return []


def view_urls(job_id: str, limit: int = MAX_VIEWS) -> list[tuple[str, str]]:
    """(caption, data URL) of the pictures kept for a delivered job. [] when none were kept. Never raises."""
    try:
        from meshpipeline.contracts.object_storage import get_object_store
        store = get_object_store()
        index = json.loads(store.get_bytes(object_key=prefix(str(job_id)) + INDEX))
        out = []
        for v in (index.get("views") or [])[:limit]:
            if not isinstance(v, Mapping) or not str(v.get("key") or "").startswith(prefix(str(job_id))):
                continue
            raw = store.get_bytes(object_key=str(v["key"]))
            out.append((str(v.get("caption") or ""), "data:image/png;base64," + base64.b64encode(raw).decode()))
        return out
    except Exception as exc:  # noqa: BLE001 - none: the numbers alone
        logger.info("chat views: none read for %s (%s)", job_id, type(exc).__name__)
        return []


__all__ = ["CAD_VIEWS", "INDEX", "MAX_VIEWS", "RULE", "pick", "planned", "prefix", "view_urls"]
