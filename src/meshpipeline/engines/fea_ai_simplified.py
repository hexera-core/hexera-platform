# Responsibility: Give a simplified part the AI step's judgement on the part before simplification (AI-fea-10): ask
#                 the AI about the original - the same brief an unticked run would send, so the same decision cache
#                 answer - and carry each zone choice onto the simplified part's zone with the same faces.
# Boundaries: it decides nothing itself and sizes nothing; engines/fea_ai checks the carried answer on the simplified
#             part's own brief exactly as it checks the plan step's (NOTE-26). Anything missing - no original on this
#             worker, an assembly, a measure that fails, no AI answer - is None, and the run asks its AI step as before.
# Collaborates with: engines/fea_driver.py (the one call, before the AI step), engines/fea_ai.py (decide, the brief),
#                    pipeline/simplify_promote.py (simplify_lineage.replaced_geometry), cad/face_map.py (face places).
"""ONE JUDGEMENT FOR THE PART, SIMPLIFIED OR NOT (AI-fea-10).

The AI step is one sampled model answer per brief, replayed from the decision cache. A simplified part has a
different brief (fewer zones, renumbered), so it got a draw of its own: on tee_dn50_8b (30 Nov) the part as
uploaded drew "refine nothing" (371k planned) and the simplified one "refine every hot spot" (834k) - ticking
"Simplify for faster solves" doubled the mesh by changing the coin, not the geometry. With the same decision on both,
the planner gives simplification -12.5% there and pays on all 11 corpus parts that simplify (DEVLOG, 30 Nov night).

So a simplified run asks about the ORIGINAL: staged, measured (the measure cache usually has it - the stage card
measured it) and briefed exactly as an unticked run is. Its choices are carried to the simplified part's zones by
their faces: a face is the same face when its kind matches and its area and centre agree (cad/face_map's
SAME_AREA_SHARE, SAME_CENTRE_SHARE); a zone is carried when every one of its faces is, onto a zone of the same kind
with exactly those faces. A choice on a removed feature, or on a face a removal changed, drops - that zone is planned
by the rules as standard.
"""
from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE = "AI-fea-10"
#: the geometry the simplification replaced: the part as uploaded, or as repaired when a repair came first
SOURCE = "the part before simplification"
#: the most the upload's staging and measuring may hold the run up. The stage card measured the same file, so this
#: is normally a cache read; past it the run asks its own AI step, as before. The measure runs in a child process
#: that is killed at the bound, so a slow one never goes on beside the run's own measuring and meshing.
MEASURE_ORIGINAL_S = 60.0
#: the child the upload is measured in (cad/midsurface.run_bounded: a new interpreter, JSON in and out)
MEASURE_ENTRY = "meshpipeline.engines.fea_ai_simplified:measure_original_child"


# #
# pure: faces, zones, the answer
# #

def face_places(record: Mapping, surface) -> dict[str, tuple[str, float, np.ndarray]]:
    """name -> (kind, area in m2, centre in m) for every face of a measured part (its labelled surface in mm)."""
    from meshpipeline.cad.face_map import from_surface

    fm = from_surface(surface, scale_to_m=1.0)
    rows = record.get("faces") or {}
    out: dict[str, tuple[str, float, np.ndarray]] = {}
    for k, name in enumerate(fm.names):
        row = rows.get(name) if isinstance(rows, Mapping) else None
        out[name] = (str((row or {}).get("kind") or ""), float(fm.area_m2[k]), np.asarray(fm.centroid_m[k], float))
    return out


def match_faces(orig: Mapping[str, tuple[str, float, np.ndarray]], simp: Mapping[str, tuple[str, float, np.ndarray]],
                *, diag_m: float) -> dict[str, str]:
    """Original face name -> simplified face name, for the faces that are still there: the same kind, the area within
    SAME_AREA_SHARE, the centre within SAME_CENTRE_SHARE of the diagonal, the nearest such face, and no simplified face
    taken twice (a tie of two originals onto one face maps neither)."""
    from meshpipeline.cad.face_map import SAME_AREA_SHARE, SAME_CENTRE_SHARE

    if not simp or diag_m <= 0:
        return {}
    names = list(simp)
    kinds = np.array([simp[n][0] for n in names])
    areas = np.array([simp[n][1] for n in names])
    centres = np.stack([simp[n][2] for n in names])
    pick: dict[str, str] = {}
    taken: dict[str, int] = {}
    for name, (kind, area, centre) in orig.items():
        ok = (kinds == kind) & (np.abs(areas - area) <= SAME_AREA_SHARE * max(area, 1e-300))
        d = np.linalg.norm(centres - centre, axis=1)
        ok &= d <= SAME_CENTRE_SHARE * diag_m
        if not ok.any():
            continue
        best = names[int(np.argmin(np.where(ok, d, np.inf)))]
        pick[name] = best
        taken[best] = taken.get(best, 0) + 1
    return {o: s for o, s in pick.items() if taken[s] == 1}


def _keyed(rows: list[dict]) -> dict[tuple[str, frozenset], str]:
    """(kind, faces) -> id over zones or micro details; a key two of them share names neither."""
    seen: dict[tuple[str, frozenset], list[str]] = {}
    for r in rows:
        faces = frozenset(str(f) for f in r.get("faces") or [])
        if faces:
            seen.setdefault((str(r.get("kind") or ""), faces), []).append(str(r["id"]))
    return {k: v[0] for k, v in seen.items() if len(v) == 1}


def id_map(orig_rows: list[dict], simp_rows: list[dict], faces: Mapping[str, str]) -> dict[str, str]:
    """Original zone (or micro detail) id -> the simplified one with the same kind and exactly the matched faces."""
    simp = _keyed(simp_rows)
    out: dict[str, str] = {}
    for (kind, fs), oid in _keyed(orig_rows).items():
        mapped = [faces.get(f) for f in fs]
        if all(mapped):
            sid = simp.get((kind, frozenset(str(m) for m in mapped)))
            if sid:
                out[oid] = sid
    return out


def micro_rows(record: Mapping) -> list[dict]:
    """The micro details as the brief numbers them (engines/fea_ai.brief: M1.. in record order, the first MAX_MICRO)."""
    from meshpipeline.engines.fea_ai import MAX_MICRO

    return [{"id": f"M{i}", "kind": m.get("kind"), "faces": list(m.get("faces") or [])}
            for i, m in enumerate(list(record.get("micro") or [])[:MAX_MICRO], start=1)]


def carry(args: str, ids: Mapping[str, str], known: Iterable[str] = ()) -> tuple[str | None, dict]:
    """The AI's answer as given, its zone and feature ids moved to the simplified part's (`ids`), choices on ids that
    did not carry dropped. `known`: every id the upload's brief showed (its zones and micro details) - one its words
    name that does not keep its own name on the simplified part is stale too, row or no row. (None, ...) when the
    answer is not a JSON object."""
    try:
        raw = json.loads(args or "")
    except ValueError:
        return None, {}
    if not isinstance(raw, dict):
        return None, {}
    carried, dropped = 0, []
    for key in ("zones", "features"):
        rows = raw.get(key)
        if not isinstance(rows, list):
            continue
        kept = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            oid = str(r.get("id") or "")
            if oid in ids:
                kept.append({**r, "id": ids[oid]})
                carried += 1
            else:
                dropped.append(oid)
        raw[key] = kept
    # THE ANSWER'S OWN WORDS name ids too ("refine Z7 and M3"), shown in the plan: a sentence naming an id that moved
    # or did not carry would name another zone, or a removed hole, on the simplified part - it is left out, never
    # carried with the old numbering
    stale = ({o for o, n in ids.items() if o != n} | {d for d in dropped if d}
             | {str(k) for k in known if k and ids.get(str(k)) != str(k)})
    unsaid = 0
    if stale:
        import re
        names = re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(map(re.escape, sorted(stale))) + r")(?![A-Za-z0-9_])")
        if isinstance(raw.get("words"), list):
            kept_words = [w for w in raw["words"] if not names.findall(str(w))]
            unsaid += len(raw["words"]) - len(kept_words)
            raw["words"] = kept_words
        if isinstance(raw.get("matters"), str) and names.findall(raw["matters"]):
            raw["matters"] = ""
            unsaid += 1
    return json.dumps(raw, sort_keys=True), {"carried": carried, "dropped": dropped, "unsaid": unsaid}


# #
# the run's one call
# #

def _measure_original(state: Mapping) -> tuple[dict, Any, float] | None:
    """The geometry the simplification replaced, staged and measured as the run stages and measures its own (the
    measure cache keyed on the staged file: the stage card measured this same file). None when it is not on this
    worker or is an assembly."""
    from meshpipeline.cad.staging import staged_surface
    from meshpipeline.contracts.geometry_source import MaterializedGeometry
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan_options as PO

    lineage = (state or {}).get("simplify_lineage") or {}
    orig = MaterializedGeometry.from_state(lineage.get("replaced_geometry"))
    if orig is None or not Path(orig.path).is_file():
        return None
    with tempfile.TemporaryDirectory(prefix="fea_ai_original_") as tmp:
        ws = Path(tmp)
        # the factor the run stages at (cad/staging): the reader has already applied the file's own unit, so an
        # inch file is read in millimetres and takes 0.001 - its interpretation's 0.0254 would stage it 25.4x too
        # large, a different brief and no face to match (nist_ctc_05 live, 1 Dec)
        to_metres = staged_surface(orig, ws / "unused.stl").consumed.to_metres
        PO.stage_file(Path(orig.path), ws, to_metres=float(to_metres))
        FD.solids_from_shells(ws)
        try:
            record, surface, diag_m = FD.measure_staged(ws, suspects=False)
        finally:
            FD._PENDING.pop(str(ws), None)  # its defect checks are never asked for: nothing waits on them
    if int(record.get("bodies") or 1) > 1:
        return None
    return record, surface, diag_m


def measure_original_child(lineage: dict) -> dict | None:
    """_measure_original in a child process: what decision() needs of the upload, as plain JSON - its record, each
    face's place (face_places: kind, area in m2, centre in m) and its diagonal in m. None when it cannot be measured
    here (not on this worker, an assembly)."""
    measured = _measure_original({"simplify_lineage": lineage})
    if measured is None:
        return None
    record, surface, diag_m = measured
    places = {name: [kind, area, [float(v) for v in centre]]
              for name, (kind, area, centre) in face_places(record, surface).items()}
    out = {"record": record, "places": places, "diag": float(diag_m)}
    return json.loads(json.dumps(out, default=lambda o: o.tolist() if hasattr(o, "tolist") else str(o)))


def _measure_bounded(state: Mapping, timeout_s: float) -> tuple[dict, dict, float] | None:
    """(the upload's record, its face places, its diagonal), measured in a child process stopped at `timeout_s`;
    None when it cannot be measured; TimeoutError past the bound (the child and all it started are killed)."""
    from meshpipeline.cad.midsurface import run_bounded

    lineage = dict((state or {}).get("simplify_lineage") or {})
    status, got = run_bounded(MEASURE_ENTRY, {"lineage": lineage}, timeout_s)
    if status == "timeout":
        raise TimeoutError
    if status != "ok":
        raise RuntimeError(str(got))
    if not isinstance(got, dict):
        return None
    places = {str(n): (str(k), float(a), np.asarray(c, dtype=float)) for n, (k, a, c) in (got.get("places") or {}).items()}
    return dict(got.get("record") or {}), places, float(got.get("diag") or 0.0)


async def decision(state: Mapping, record: Mapping, surface, *, diag_m: float, asked: Mapping | None, job_id: str,
                   run=None, clock: dict | None = None) -> dict | None:
    """AI-fea-10: {"args": the original's answer carried to this part, "carried", "dropped", "key"} for a run whose
    geometry is a simplified one; None when the run is not simplified or any step is missing (the run then asks its
    AI step on its own part, as before). Raises only when the worker is fenced, as the run's own AI step does.

    `clock`: the run's ONE AI clock, shared with the AI step it falls back to (engines/fea_driver), so a slow model is
    waited for once on a simplified run, never once here and again there. It starts ({"until": time.monotonic()}) when
    a model may first be asked - after the upload is measured, which has its own bound (MEASURE_ORIGINAL_S): staging
    and measuring are not the model, and spent on the AI's clock they left the fallback no time where an unticked run
    of the same part has its whole wait."""
    if not (state or {}).get("simplify_lineage") or int(record.get("bodies") or 1) > 1:
        return None
    from meshpipeline.engines import fea_ai as FA
    from meshpipeline.engines import fea_driver as FD
    from meshpipeline.engines import fea_plan as P
    if not FA.FEA_AI:
        # no AI step to carry: staging and measuring the upload again would be spent for an answer decide() refuses
        return None

    import time

    from meshpipeline.contracts.event_stream import StaleExecutionPublish
    from meshpipeline.contracts.execution_guard import StaleWorkerFenced

    clock = {} if clock is None else clock

    def _left() -> float:
        until = clock.get("until")
        return FD.ai_wait_s(run) if until is None else max(0.0, min(FD.ai_wait_s(run), until - time.monotonic()))

    try:
        if _left() <= 0.0:
            return None  # no time for the AI step at all: the run's own path says so
        wait = MEASURE_ORIGINAL_S
        try:
            measured = await asyncio.to_thread(_measure_bounded, state, wait)
        except TimeoutError:
            logger.warning("fea ai: the part as uploaded was not measured within %.0f s - job_id=%s", wait, job_id)
            return None
        if measured is None:
            return None
        clock.setdefault("until", time.monotonic() + FD.ai_wait_s(run))   # a model may be asked from here
        o_record, o_places, o_diag = measured
        o_zones = P.zones(o_record)
        told: dict = {}
        ai = await FA.decide(o_record, FA.with_rules_asks(dict(state or {}), asked), o_zones, diag_m=o_diag,
                             limit=FD.element_limit(o_record)[0], job_id=job_id, run=run, wait_s=_left(),
                             kept=FD.plan_step_ai(state), told=told)
        if ai.get("status") != "used" or not told.get("args"):
            return None
        clock["answered"] = True       # the upload had an answer to carry (fea_driver says "not carried" only then)
        faces = match_faces(o_places, face_places(record, surface), diag_m=max(diag_m, o_diag))
        ids = {**id_map(o_zones, P.zones(record), faces), **id_map(micro_rows(o_record), micro_rows(record), faces)}
        known = [str(r.get("id") or "") for r in [*o_zones, *micro_rows(o_record)]]
        args, info = carry(str(told["args"]), ids, known)
        if args is None:
            return None
        return {"args": args, "key": ai.get("key", ""), "faces_matched": len(faces), **info}
    except (StaleExecutionPublish, StaleWorkerFenced):
        raise  # a newer generation owns the run: this worker stops, it does not fall back
    except Exception as exc:  # noqa: BLE001 - the run asks its own AI step, as before
        logger.warning("fea ai: the part as uploaded could not be asked about (%s) - job_id=%s",
                       type(exc).__name__, job_id)
        return None


def cite(got: Mapping) -> dict:
    """The decision record entry for a carried judgement."""
    dropped = list(got.get("dropped") or [])
    return {"stage": "fea_plan", "decided": "AI judgement", "rule": RULE, "value": SOURCE,
            "inputs": {"key": got.get("key"), "carried": got.get("carried"), "dropped": dropped,
                       "faces_matched": got.get("faces_matched")},
            "words": ("The AI's choices were made on the part before it was simplified and kept for the simplified part"
                      + (f" ({len(dropped)} on removed or changed features left at the standard size)." if dropped
                         else "."))}


__all__ = ["RULE", "SOURCE", "carry", "cite", "decision", "face_places", "id_map", "match_faces", "micro_rows"]
