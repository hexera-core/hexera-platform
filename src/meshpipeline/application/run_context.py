# Responsibility: THE DELIVERED MESH, FOR THE CHAT (CHAT-llm10) - what a finished run actually delivered, gathered into
#       one bounded block the chat model gets on every turn after delivery: the numbers the run measured, what the
#       user asked and what each ask became, the AI reviewer's own notes, a revision's before and after, and the runs
#       before it in this session, summarised. Every part says where it came from.
# Owns: the block's shape and its budget, and the session's short log of its runs (sessions/<id>/chat_runs.json).
# Boundaries: reads the job's durable records only (the viewer payload jobs/<job>/viewer_data.json, the job row's
#       final_result); decides nothing, invents nothing - a missing piece is simply absent. Never raises.
# Collaborates with: agents/intake/agent.py (the turn after a run), agents/intake/change_reply.py (a mark + words),
#       application/chat_views.py (the pictures), application/run_facts.py (the same viewer payload).
from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# CHAT-llm13: what a pick or a mark on a mesh with no place index is said as
from meshpipeline.application.mesh_lookup import NO_INDEX

logger = logging.getLogger(__name__)

RULE = "CHAT-llm10"
#: the budget: list items kept per list, characters per string, levels kept, earlier runs kept
LIST_MAX, TEXT_MAX, DEPTH_MAX, EARLIER_MAX = 8, 240, 4, 4
RUNS_LOG = "chat_runs.json"

FROM_MEASURED = "measured on the delivered mesh"
FROM_ASKS = "what the user asked, and what the run measured for each"
FROM_REVIEWER = "Opus's own review notes on this mesh"
#: CHAT-N3 (dev, 12 Dec): "what changed on that face?" got "Before: about 1.77 mm, After: about 0.90 mm, Delivered
#: measured size: about 0.91 mm" - three sizes for two meshes, the first a different measure than the 1.85 mm the same
#: chat had said for that face. One measure (the median surface edge on the face), one before and one after.
FROM_REVISION = ("measured before and after, at the places the user marked: the median surface edge there, the same "
                 "measure as measured_size_mm at a picked place - say ONE before and ONE after for a place, never a "
                 "third size beside them (the plan's target, or the same mesh's size again)")
FROM_TOLD = "what the user was told when the run ended"
FROM_LOG = "a summary kept from each earlier run in this conversation"


#: what the budget cut (left out of the block; an ask's None - "met differently" - is kept)
_CUT = object()


def _empty(v: Any) -> bool:
    return v is _CUT or (isinstance(v, (str, list, dict)) and not v)


def compact(value: Any, depth: int = 0) -> Any:
    """`value` within the budget: lists cut to LIST_MAX, strings to TEXT_MAX, no deeper than DEPTH_MAX, numbers
    rounded, big arrays (a heat map's values) left out. Pure."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value if len(value) <= TEXT_MAX else value[:TEXT_MAX - 1] + "…"
    if depth >= DEPTH_MAX:
        return _CUT
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            if isinstance(v, (list, tuple)) and len(v) > 64 and all(isinstance(x, (int, float)) for x in v[:64]):
                continue                          # per-face arrays: the pictures and the summaries say it
            got = compact(v, depth + 1)
            if not _empty(got):
                out[str(k)] = got
        return out
    if isinstance(value, (list, tuple)):
        items = [compact(v, depth + 1) for v in list(value)[:LIST_MAX]]
        items = [v for v in items if not _empty(v) and v is not None]
        if len(value) > LIST_MAX:
            items.append(f"(and {len(value) - LIST_MAX} more)")
        return items
    return compact(str(value), depth)


def _map(v: Any) -> dict:
    return dict(v) if isinstance(v, Mapping) else {}


def _get(m: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(m, Mapping):
            return None
        m = m.get(p)
    return m


#: what is kept of each quality measure: its name, unit, limit, worst value, how many elements are past the limit
WORST_KEYS = ("label", "unit", "limit", "min", "max", "low", "n_over", "n_faces", "from")
#: the worst elements kept (the worst first, at most this many in all)
WORST_MAX = 8
_TO_MM = {"m": 1000.0, "mm": 1.0, "cm": 10.0, "in": 25.4}


def worst_places(spots: Any, units: Any = None) -> list[dict]:
    """CHAT-llm12: the worst elements the delivered mesh's quality fields list - each measure, its value and the
    element's centre in mm (from the mesh's own unit; as the mesh holds it when that is not known) - at most WORST_MAX, in the order the fields hold them (the worst
    of each measure first). [] when there are none. Pure."""
    if not isinstance(spots, (list, tuple)):
        return []
    k = _TO_MM.get(str(units).lower()) if units else None     # an unknown unit: the place as the mesh holds it
    out = []
    for h in spots:
        if not isinstance(h, Mapping) or h.get("metric") is None:
            continue
        row: dict[str, Any] = {"measure": str(h["metric"]), "value": h.get("value")}
        xyz = [h.get(c) for c in ("x", "y", "z")]
        nums = [float(c) for c in xyz if isinstance(c, (int, float))]
        if len(nums) == 3:
            row["at_mm" if k else "at"] = [round(c * (k or 1.0), 2) for c in nums]
        if h.get("patch"):
            row["on"] = str(h["patch"])
        out.append(row)
        if len(out) >= WORST_MAX:
            break
    return out


#: the faces kept for each measure's worst (the worst first)
WORST_FACES = 3


def _values(b64: Any) -> list[float]:
    import array
    import base64
    import math
    try:
        a = array.array("f")
        a.frombytes(base64.b64decode(str(b64)))
        if array.array("f").itemsize != 4:
            return []
        import sys
        if sys.byteorder != "little":
            a.byteswap()
        return [float(v) for v in a if math.isfinite(v)]
    except Exception:  # noqa: BLE001 - no values: no face for it
        return []


def worst_faces(fields: Mapping | None) -> list[dict]:
    """CHAT-llm12: WHERE EACH MEASURE IS WORST, BY FACE. The quality fields hold each CAD face's elements' values
    (`patches`: face -> "<measure>_b64", the element behind each surface triangle); the worst of each measure is on the
    face holding its worst value - so "where is the mesh worst?" has a place even when no element is past its limit
    (no hot spots: dev job 4bf3e81c, 11 Dec). Each measure: its name, the worst value, and the faces with the worst
    values (the worst first, at most WORST_FACES). [] when the fields hold no per-face values. Pure."""
    f = dict(fields or {})
    metrics = _map(f.get("metrics"))
    patches = _map(f.get("patches"))
    out = []
    for key, m in metrics.items():
        if not isinstance(m, Mapping):
            continue
        low = bool(m.get("low"))
        per_face = []
        for face, arrays in patches.items():
            vals = _values(_map(arrays).get(f"{key}_b64"))
            if vals:
                per_face.append((min(vals) if low else max(vals), str(face)))
        if not per_face:
            continue
        per_face.sort(key=lambda fv: fv[0], reverse=not low)
        top = per_face[:WORST_FACES]
        out.append({"measure": str(m.get("label") or key), "worst": round(top[0][0], 4),
                    "limit": m.get("limit"), "past_the_limit": m.get("n_over"),
                    # (flat words: the context budget keeps no deeper)
                    "worst_on_faces": [f"{face.replace('_', ' ')}: {round(v, 4):g}" for v, face in top]})
    return out


def measured_of(viewer: Mapping | None) -> dict:
    """What the delivered mesh measured, from its viewer payload. Pure."""
    v = dict(viewer or {})
    out: dict[str, Any] = {}
    q = _map(v.get("quality"))
    if q.get("cell_count"):
        out["elements_or_cells"] = q["cell_count"]
    if isinstance(q.get("criteria"), (list, tuple)) or isinstance(q.get("rows"), (list, tuple)):
        out["quality_checks"] = q.get("criteria") or q.get("rows")
    surface = _map(v.get("surface"))
    if isinstance(surface.get("quality"), Mapping):
        out["element_types"] = surface["quality"]
    fea = _map(surface.get("fea"))
    for src, dst in (("check", "checks"), ("through_wall", "through_the_wall"), ("hot_spots", "hot_spots"),
                     ("target", "sizes_aimed_at"), ("part_sizes", "sizes_by_part"), ("merged_faces", "merged_faces"),
                     ("skins_left_out", "skins_left_out")):
        if fea.get(src) not in (None, "", [], {}):
            out[dst] = fea[src]
    if isinstance(out.get("checks"), Mapping) and isinstance(out["checks"].get("rows"), (list, tuple)):
        # (a row's places are the screen's, for its jump to them; the chat has the worst elements below)
        out["checks"] = {**out["checks"], "rows": [{k: x for k, x in r.items() if k != "places"}
                                                    if isinstance(r, Mapping) else r for r in out["checks"]["rows"]]}
    fields = _map(surface.get("quality_fields"))
    # CHAT-llm12: THE WORST OF THE MESH, AND WHERE. The quality fields hold each measure under "metrics" (its worst value,
    # its limit, how many elements are past it) and the worst elements themselves under "hotspots" (the measure, the
    # value and the element's centre) - the measures were read one level too high, so "where is the mesh worst?" had
    # nothing to answer from (dev, 11 Dec)
    metrics = {k: {kk: vv for kk, vv in m.items() if kk in WORST_KEYS}
               for k, m in _map(fields.get("metrics")).items() if isinstance(m, Mapping)}
    if any(metrics.values()):
        out["worst_by_measure"] = {k: m for k, m in metrics.items() if m}
    # RESULT-4: the same counts the result screen's histograms show - within and past each limit, of how many
    from meshpipeline.render.quality_spread import counts_for_chat
    spread = counts_for_chat(fields)
    if spread:
        out["spread_by_measure"] = spread
    worst = worst_places(fields.get("hotspots"), _map(v.get("quality")).get("mesh_units")
                         or surface.get("mesh_units"))
    if worst:
        out["worst_elements"] = worst
    faces = worst_faces(fields)
    if faces:
        out["worst_by_face"] = faces
    # RESULT-9: the wall layers as the result panel says them - the run's figure in its own words, and the wall faces
    # counted with none and with fewer than asked, out of how many
    lay = _map(fields.get("layers"))
    f = _map(lay.get("faces"))
    if f:
        out["wall_layers"] = compact({"said": lay.get("coverage_words"), "asked": lay.get("asked"),
                                      "wall_faces": int(sum(int(f.get(k) or 0) for k in ("none", "fewer", "all"))),
                                      "with_none": int(f.get("none") or 0), "with_fewer": int(f.get("fewer") or 0)})
    for key in ("layers", "layer_coverage_pct", "per_patch_layers", "wrap"):
        if v.get(key) not in (None, "", [], {}):
            out[key] = v[key]
    return compact(out)


def asks_of(viewer: Mapping | None) -> list:
    """What the user asked and what each became (met / met differently / not met, with the measured value). Pure."""
    rows = _get(viewer, "asked", "rows") or _get(viewer, "surface", "fea", "check", "rows") or []
    keep = ("asked", "delivered", "met", "applied", "from", "flexible", "measured", "target_mm", "label", "words",
            "where", "limit", "ok")
    return compact([{k: r[k] for k in keep if k in r} for r in rows if isinstance(r, Mapping)])


def reviewer_of(viewer: Mapping | None, final_result: Mapping | None) -> dict:
    """The AI reviewer's own verdict and notes on this mesh. Pure."""
    out: dict[str, Any] = {}
    review = _get(viewer, "review")
    if isinstance(review, Mapping):
        for k in ("verdict", "reasoning", "patch_checks", "axis_findings"):
            if review.get(k) not in (None, "", [], {}):
                out[k] = review[k]
    try:
        from meshpipeline.application import final_result as FR
        fr = dict(final_result or {})
        for name, fn in (("notes", "review_notes_of"), ("concerns", "review_concerns_of")):
            got = getattr(FR, fn, None)
            said = got(fr) if callable(got) else None
            if said:
                out[name] = said
    except Exception as exc:  # noqa: BLE001 - the viewer's copy alone
        logger.info("run context: no reviewer notes from the result (%s)", type(exc).__name__)
    return compact(out)


def revision_of(final_result: Mapping | None) -> list:
    """A revision's measured before and after at the marked places (final_result.mark_results). Pure."""
    return compact([r for r in (dict(final_result or {}).get("mark_results") or []) if isinstance(r, Mapping)])


def summary_of(block: Mapping) -> dict:
    """The one-line summary kept for a run, for the turns after a later one. Pure."""
    m = block.get("measured") or {}
    asks = block.get("asks") or []
    met = [a for a in asks if isinstance(a, Mapping) and a.get("met") is True]
    out = {"status": block.get("status"), "engine": block.get("engine"),
           "elements_or_cells": m.get("elements_or_cells"), "sizes_aimed_at": m.get("sizes_aimed_at"),
           "asks_met": f"{len(met)} of {len([a for a in asks if isinstance(a, Mapping)])}" if asks else None,
           "hot_spots": len(m.get("hot_spots") or []) or None, "ended_at": block.get("ended_at")}
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def _runs_key(session_id: str) -> str:
    return f"sessions/{session_id}/{RUNS_LOG}"


def _log_runs(session_id: str, job_id: str, summary: Mapping) -> list[dict]:
    """Keep this run's summary in the session's log, and return the EARLIER runs (oldest first, at most EARLIER_MAX).
    Never raises."""
    try:
        from meshpipeline.contracts.object_storage import get_object_store
        store = get_object_store()
        try:
            log = json.loads(store.get_bytes(object_key=_runs_key(session_id)))
        except Exception:  # noqa: BLE001 - the first run of the session
            log = {}
        runs = [r for r in (log.get("runs") or []) if isinstance(r, Mapping)]
        earlier = [dict(r) for r in runs if r.get("job_id") != job_id]
        if not any(r.get("job_id") == job_id for r in runs):
            runs.append({"job_id": job_id, **summary})
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
                json.dump({"runs": runs[-12:]}, fh)
                tmp = Path(fh.name)
            try:
                store.upload_file(local_path=tmp, object_key=_runs_key(session_id), content_type="application/json")
            finally:
                tmp.unlink(missing_ok=True)
        for r in earlier:
            r.pop("job_id", None)                 # no ids in what the chat is told
        return earlier[-EARLIER_MAX:]
    except Exception as exc:  # noqa: BLE001 - no history: this run alone
        logger.info("run context: the runs log was not kept (%s)", type(exc).__name__)
        return []


#: LOOSE-1: where the left-out fact comes from, as the chat is told it
FROM_LEFT_OUT = ("the result record: the part check counted the faces in no solid beside the solids and their share "
                 "of the model's surface area; the solid mesh was built from the solids only, so those faces are not in "
                 "it - never say they were meshed, refined or kept")


def left_out_of(final_result: Mapping | None) -> dict:
    """LOOSE-1: what the delivered solid mesh left out of the model (application/loose_surface.left_out_caveat), as
    facts for the chat: the faces in no solid, their share of the model's surface area, the solids meshed, and the
    way out. {} when nothing was left out."""
    for c in (final_result or {}).get("requirement_caveats") or ():
        if isinstance(c, Mapping) and c.get("rule") == "LOOSE-1":
            share = c.get("area_share")
            return {"faces_in_no_solid": c.get("loose_faces"), "solids_meshed": c.get("solids"),
                    "share_of_surface_area_left_out": (f"{100.0 * float(share):.1f}%"
                                                       if isinstance(share, (int, float)) else None),
                    "passed": c.get("kind") != "gate_concern", "said_on_the_result": c.get("words")}
    return {}


def build(*, status: str, engine: str, viewer: Mapping | None, final_result: Mapping | None,
          told: str = "") -> dict:
    """The block for one delivered run, each part with where it came from. Pure."""
    out: dict[str, Any] = {"status": status, "engine": engine}
    measured = measured_of(viewer)
    if measured:
        out["measured"] = measured
    asks = asks_of(viewer)
    if asks:
        out["asks"] = asks
    reviewer = reviewer_of(viewer, final_result)
    if reviewer:
        out["reviewer"] = reviewer
    revision = revision_of(final_result)
    if revision:
        out["revision_before_after"] = revision
    if told:
        out["told_when_it_ended"] = compact(told)
    left = left_out_of(final_result)
    if left:
        out["left_out_of_the_mesh"] = left
    out["where_each_part_came_from"] = {k: v for k, v in (
        ("measured", FROM_MEASURED), ("asks", FROM_ASKS), ("reviewer", FROM_REVIEWER),
        ("revision_before_after", FROM_REVISION), ("told_when_it_ended", FROM_TOLD),
        ("left_out_of_the_mesh", FROM_LEFT_OUT), ("earlier_runs", FROM_LOG)) if k in out or k == "earlier_runs"}
    return out


async def _read(job_id: str) -> tuple[Any, Mapping | None]:
    """(the job, its viewer payload). A family's or study's build has no job: its ref is its place
    (build_mesh.BuildMesh.label, "study:<id>:b<n>") and its payload is read from there, with no job."""
    from meshpipeline.application import build_mesh as BM
    m = BM.of_label(str(job_id))
    if m is not None:
        return None, await BM.aviewer_payload(m)
    from meshpipeline.application.viewer_payload import VIEWER_LOGICAL_KEY
    from meshpipeline.contracts.object_storage import get_object_store
    from meshpipeline.persistence.repositories.artifact_repository import ArtifactRepository
    from meshpipeline.persistence.repositories.job_repository import JobRepository
    from meshpipeline.persistence.session import get_db
    async with get_db() as db:
        job = await JobRepository().get_internal(db, uuid.UUID(str(job_id)))
        row = await ArtifactRepository().get_by_logical_key(db, uuid.UUID(str(job_id)), VIEWER_LOGICAL_KEY)
    viewer = None
    if row is not None:
        raw = await asyncio.to_thread(lambda: get_object_store().get_bytes(object_key=row.storage_key))
        viewer = json.loads(raw)
    return job, viewer


FROM_NOTES = ("what the user asked in their own words before this run started (their notes) - compare it with "
              "asks, the run's own list of what it took: an ask here that asks does not hold was not in this run")


def asked_before(notes: Any, started: Any) -> list[str]:
    """CHAT-llm12: the user's own asks (contracts/user_notes, their words as typed) from before the run started -
    so the chat sees plainly an ask it acknowledged that the run never had ("2 mm on the whole part" said set, read
    after the run had started - dev, 11 Dec). All of them when the start is not known. Pure."""
    out = []
    when = str(started or "")[:19].replace(" ", "T")
    for n in notes or ():
        if not isinstance(n, Mapping) or not str(n.get("text") or "").strip():
            continue
        at = str(n.get("at") or "")[:19].replace(" ", "T")
        if when and at and at > when:
            continue
        out.append(" ".join(str(n["text"]).split())[:TEXT_MAX])
    return out[-LIST_MAX:]


async def for_chat(job_id: str, session_id: str = "", *, told: str = "", reader=None,
                   notes: Any = None, picked: Any = None, mark: Any = None, this_turn: bool = False,
                   earlier_job_id: str = "") -> dict:
    """CHAT-llm10: the delivered run's block for the chat, with the session's earlier runs summarised. {} when the job
    cannot be read. Never raises. `reader` (tests): async job_id -> (job, viewer payload). CHAT-llm13: `picked` (the
    faces or bodies on the user's message) adds that place's measured numbers from the mesh's place index; with or
    without a pick, the thinnest walls and worst faces place by place; `mark` (a mark on the delivered mesh the
    newest message was made at, VER-mark1) the faces at that mark with their numbers. `this_turn`: `picked` and
    `mark` are the newest message's own (the intake loop) - a message with neither is said to carry no place."""
    if not job_id:
        return {}
    try:
        job, viewer = await (reader or _read)(str(job_id))
        if job is None:
            return {}
        raw = getattr(job, "status", None)
        status = str(getattr(raw, "value", raw) or "")
        fr = getattr(job, "final_result", None) or {}
        from meshpipeline.application.run_facts import of_final_result
        engine = of_final_result(fr).get("engine", "")
        block = build(status=status, engine=engine, viewer=viewer, final_result=fr, told=told)
        before = asked_before(notes, getattr(job, "created_at", None)) if notes else []
        if before:
            block["asked_before_the_run"] = before
            block["where_each_part_came_from"] = {**(block.get("where_each_part_came_from") or {}),
                                                  "asked_before_the_run": FROM_NOTES}
        from meshpipeline.application import mesh_lookup
        index = mesh_lookup.index_of(viewer)
        has_mark = isinstance(mark, Mapping) and bool(mark.get("center_m"))
        if index:
            at = mesh_lookup.built_at(index, picked)
            if at:
                block["at_the_place_they_picked"] = at
                # CHAT-F1: "what changed there?" - the same place in the mesh the run before delivered (a change
                # run's: the mesh the change was asked on), so before and after are both measured, never guessed
                before = await _earlier_at(earlier_job_id, picked, reader)
                if before:
                    block["at_the_place_they_picked_in_the_run_before"] = before
            there = mesh_lookup.at_mark(index, mark)
            if there:
                block["at_the_mark_they_made"] = there
            seen = mesh_lookup.overview(index)
            if seen:
                block["place_by_place"] = seen
                place_wall_figures(block, seen)
        else:
            # NO INDEX (an older run, or a kind not indexed): the place asked about is named and the model told
            # plainly it holds no numbers for it - never the whole mesh's figures passed off as that place's
            if mesh_lookup.pick_ids(picked):
                block["at_the_place_they_picked"] = {"picked": mesh_lookup.picked_named(picked),
                                                     "not_held": NO_INDEX}
            if has_mark:
                block["at_the_mark_they_made"] = {"not_held": NO_INDEX}
            block["place_by_place"] = {"not_held": NO_INDEX}
        if this_turn and not mesh_lookup.pick_ids(picked) and not has_mark:
            # a turn with no pick says so: "here" with nothing picked has no place on the server
            block["place_on_this_message"] = mesh_lookup.NO_PLACE
        ended = getattr(job, "completed_at", None) or getattr(job, "updated_at", None)
        if ended is not None:
            block["ended_at"] = str(ended)[:16]
        if session_id:
            earlier = await asyncio.to_thread(_log_runs, str(session_id), str(job_id), summary_of(block))
            if earlier:
                block["earlier_runs"] = earlier
        return block
    except Exception as exc:  # noqa: BLE001 - context for the chat, never a gate
        logger.info("run context: none for %s (%s)", job_id, type(exc).__name__)
        return {}


#: CHAT-F2: the thinnest-wall place, as the chat is told it beside every copy of the figure
WALL_PLACE_NOTE = ("every figure for elements through the thinnest wall in this block (the checks' row, the result's "
                   "caveat, the message when it ended) is THIS place: say the figure with its face and the wall's own "
                   "thickness there, never as a figure with no place")
#: the copies of the thinnest-wall figure, by their label
_WALL_LABEL = "through the thinnest wall"


def place_wall_figures(block: dict, seen: Mapping) -> None:
    """CHAT-F2 (dev, 11 Dec, job afad3050, exercise_jion at 2 mm): the reply said "0.86 elements through the thinnest
    wall, versus 2 planned; target at least 1.8" - the checks' row and the result's caveat - with no place and no
    thickness, though the overview placed it (the 1.68 mm thin spot on Face_7). Those copies carry no place of their
    own, so the overview's place is put on each of them, and the payload's "Not measured on this mesh." beside a
    measured figure is dropped. Nothing when the overview did not place it. In place; never raises."""
    try:
        whole = seen.get("through_wall_whole_mesh") if isinstance(seen, Mapping) else None
        if not isinstance(whole, Mapping) or not (whole.get("face") or whole.get("faces")):
            return
        placed = {k: whole[k] for k in ("where", "face", "faces", "wall_mm", "size_mm", "at_mm", "min",
                                        "your_size_held")
                  if whole.get(k) not in (None, "", [], ())}
        block["thinnest_wall_is_at"] = {**placed, "what_this_is": WALL_PLACE_NOTE}
        for row in block.get("asks") or ():
            if isinstance(row, dict) and _WALL_LABEL in str(row.get("label") or row.get("words") or "").lower():
                row["where"] = placed["where"]
                row["wall_mm_there"] = placed.get("wall_mm")
                if placed.get("your_size_held"):
                    row["your_size_held"] = placed["your_size_held"]
        measured = block.get("measured") if isinstance(block.get("measured"), dict) else {}
        tw = measured.get("through_the_wall")
        if isinstance(tw, dict):
            if isinstance(tw.get("min"), (int, float)) and "not measured" in str(tw.get("words") or "").lower():
                tw.pop("words", None)
            tw["where"] = placed["where"]
            tw["wall_mm_there"] = placed.get("wall_mm")
            if placed.get("your_size_held"):
                # CHAT-N6: the plan's figure under `held` is said as planned; this run's is `min`
                tw["your_size_held"] = placed["your_size_held"]
                tw.pop("held", None)
    except Exception as exc:  # noqa: BLE001 - the overview's own row stands
        logger.info("run context: the thin wall was not placed on its copies (%s)", type(exc).__name__)


#: CHAT-F1: how the run before's numbers at a pick are told
FROM_RUN_BEFORE = ("the same picked place measured in the mesh the run before this one delivered (for a change run: the "
                   "mesh the change was asked on) - BEFORE; at_the_place_they_picked is this run's mesh - AFTER. Both "
                   "are the median surface edge (measured_size_mm): say one before and one after, never a third size")


async def _earlier_at(job_id: str, picked: Any, reader=None) -> dict:
    """The picked place in the run before's delivered mesh, labelled as before. {} with none. Never raises."""
    from meshpipeline.application import mesh_lookup
    if not job_id or not mesh_lookup.pick_ids(picked):
        return {}
    try:
        at = mesh_lookup.built_at(await mesh_lookup.delivered_index(job_id, reader=reader or _read), picked)
    except Exception:  # noqa: BLE001 - no before: this run alone
        return {}
    return {**at, "what_this_is": FROM_RUN_BEFORE} if at else {}


def block_text(block: Mapping) -> str:
    """The block as the intake loop's system text. "" when empty. Pure."""
    if not block:
        return ""
    return ("\n\n## THE DELIVERED MESH - what the last run actually delivered, as measured and as the reviewer saw it, "
            "with the runs before it (each part says where it came from; nothing here is a guess):\n"
            + json.dumps(dict(block), ensure_ascii=False, default=str) + "\n")


__all__ = ["EARLIER_MAX", "FROM_ASKS", "FROM_LOG", "FROM_MEASURED", "FROM_REVIEWER", "FROM_REVISION", "RULE",
           "asks_of", "block_text", "build", "compact", "for_chat", "measured_of", "reviewer_of", "revision_of",
           "summary_of"]
