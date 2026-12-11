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
#: CHAT-llm12: a picture the chat is shown must show the mesh's lines. Measured as the share of the drawn pixels where
#: the brightness jumps (an element edge) - a flat fill with no lines is about 1% (its outline only), a meshed view
#: 12% and up (the reviewer's own screens and the solid skin of a swept-brick body, measured 11 Dec). Below this the
#: picture is a flat fill: the reviewer's whole-body CAD comparison draws the mesh without its lines on purpose
#: (agents/reviewer/cad_views.render), and a model-route review came back as flat blue fills (job 7e97c3eb).
MIN_LINE_SHARE = 0.04
#: brightness steps (0-255) that count as a line, and the fewest drawn pixels a picture needs at all
LINE_STEP = 20
MIN_DRAWN = 500


def prefix(job_id: str) -> str:
    return f"jobs/{job_id}/chat_views/"


def _latest_review(workspace: Path) -> Path | None:
    dirs = [d for d in Path(workspace).glob("review_*") if d.is_dir()]
    return max(dirs, key=lambda d: d.stat().st_mtime) if dirs else None


def line_share(path) -> float:
    """The share of a picture's drawn pixels (those unlike its corner, the background) where the brightness jumps by
    more than LINE_STEP to the next pixel - how much of it is element edges. 0.0 when nothing is drawn or it cannot be
    read. Never raises."""
    try:
        import numpy as np
        from PIL import Image
        with Image.open(path) as im:
            img = np.asarray(im.convert("RGB")).astype(np.int32)
        drawn = np.any(np.abs(img - img[0, 0]) > 24, axis=2)
        n = int(drawn.sum())
        if n < MIN_DRAWN:
            return 0.0
        lum = img @ np.array([0.299, 0.587, 0.114])
        jump = np.zeros(drawn.shape, dtype=bool)
        jump[:, :-1] |= np.abs(np.diff(lum, axis=1)) > LINE_STEP
        jump[:-1, :] |= np.abs(np.diff(lum, axis=0)) > LINE_STEP
        return float((jump & drawn).sum()) / n
    except Exception as exc:  # noqa: BLE001 - unread: not shown
        logger.info("chat views: a picture was not measured (%s)", type(exc).__name__)
        return 0.0


def shows_lines(path) -> bool:
    """Whether a picture shows the mesh's lines (MIN_LINE_SHARE) - a flat fill tells the chat nothing about the mesh."""
    return line_share(path) >= MIN_LINE_SHARE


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
        kept = [(p, c) for p, c in out if shows_lines(p)]
        if len(kept) < len(out):
            logger.info("chat views: %d of %d pictures left out - no mesh lines in them (CHAT-llm12)",
                        len(out) - len(kept), len(out))
        if len(kept) < MAX_VIEWS and len(shots) > 2:
            # the reviewer's other screens, from the last back, stand in for pictures left out
            for shot in reversed(shots[1:-1]):
                if len(kept) >= MAX_VIEWS:
                    break
                if shows_lines(shot):
                    kept.append((shot, "another of the reviewer's views of the delivered mesh"))
        return kept[:MAX_VIEWS]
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


__all__ = ["CAD_VIEWS", "INDEX", "MAX_VIEWS", "MIN_LINE_SHARE", "RULE", "line_share", "pick", "planned", "prefix",
           "shows_lines", "view_urls"]
