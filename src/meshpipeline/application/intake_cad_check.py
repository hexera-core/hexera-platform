# Responsibility: The geometry check's CAD check - what is wrong with the upload - answered by the CAD repair's own
#                 inspection (cad/repair/inspect.inspect_geometry), the very call the build's repair step makes
#                 (pipeline/repair_inspect.node_repair_inspect), so the check panel and the repair can never disagree
#                 about what is wrong with a file.
# Owns: FACT_KEY (the check's record of that answer), running it beside the scout (cad/beside), and the answer in
#       the panel's plain words - the repair's own problem names (contracts/repair_plain.PROBLEM_TYPES).
# Boundaries: calls cad/repair and never edits or re-judges it - the status, the problems, their counts and where
#             they are are the inspection's. It refuses nothing: a file with problems still goes on.
# Collaborates with: application/geometry_check.py (starts it, stores it), application/fea_check.py (the FEA panel's
#                    clean line), cad/repair/inspect.py (the inspection), contracts/repair_plain.py (the words).
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: Where the check's facts keep the answer.
FACT_KEY = "cad_check"

#: Each inspection code in the repair's own problem classes (cad/repair_v5/diagnose.BY_CODE spells the same mapping
#: for its layer-1 codes; contracts/repair_plain.PROBLEM_TYPES gives each class its plain words).
CODE_CLASS = {
    "invalid_brep": "invalid_brep_tolerance",
    "curve_inconsistency": "invalid_brep_tolerance",
    "tolerance_outlier": "invalid_brep_tolerance",
    "open_shell": "open_shell_volume",
    "wire_gap": "open_shell_volume",
    "non_manifold_surface": "open_shell_volume",
    "bad_orientation": "open_shell_volume",
    "mesh_open_loop": "open_shell_volume",
    "mesh_no_volume": "open_shell_volume",
    "small_edge": "low_quality",
    "small_face": "low_quality",
    "degenerate_edge": "low_quality",
    "self_intersection": "overlap_self_intersection",
    "duplicate_surface_data": "surface_crossing",
    "mesh_overlapping_facets": "surface_crossing",
    "mesh_edge_through_face": "surface_crossing",
    "mesh_periodic_surface": "closed_periodic_face",
}
#: The severities that make a file not clean (cad/repair/contracts.status_from_defects): the problems the panel counts.
PROBLEM_SEVERITIES = ("error", "fatal")
#: What the panel says, in one line each.
CLEAN_LINE = "nothing to fix"
CLEAN_SUMMARY = "The geometry is clean."
UNCHECKED_SUMMARY = "Not checked: the CAD check did not run on this file. The mesh goes ahead."
UNREADABLE_WORDS = "the file could not be read for the check"


def task_for(ref, path: Path, interpretation: dict | None) -> dict:
    """What a child needs to make the repair's inspection of `path` (cad/beside): the upload's identity and the
    unit it was read in, exactly as the build hands them to the repair step."""
    return {"path": str(path), "source_id": ref.source_id, "owner_id": ref.owner_id, "sha256": ref.sha256,
            "size_bytes": int(ref.size_bytes), "filename": ref.original_filename, "suffix": ref.suffix_hint,
            "interpretation": dict(interpretation) if interpretation else None}


def _materialized(task: dict):
    """The upload as the build's repair step sees it (contracts/geometry_source.MaterializedGeometry). Before the
    unit is confirmed the check reads in millimetres (geometry_check._prepared_coordinates); the unit is carried
    only into the report's input record - the inspection itself reads the file."""
    from meshpipeline.contracts.geometry_source import (
        GeometryInterpretationRef,
        GeometrySourceRef,
        MaterializedGeometry,
    )

    ref = GeometrySourceRef(source_id=task["source_id"], owner_id=task["owner_id"], object_key="geometry-check",
                            sha256=task["sha256"], size_bytes=int(task["size_bytes"]),
                            original_filename=task["filename"], suffix_hint=task["suffix"])
    given = task.get("interpretation")
    if given:
        interp = GeometryInterpretationRef.from_payload(given)
    else:
        interp = GeometryInterpretationRef(interpretation_id="geometry-check", geometry_source_id=ref.source_id,
                                           unit="mm", scale_to_metres=0.001, basis="file_declared")
    return MaterializedGeometry(ref=ref, interpretation=interp, local_path=Path(task["path"]))


def inspect(task: dict) -> dict:
    """THE REPAIR STEP'S OWN INSPECTION of the upload (pipeline/repair_inspect: conservative profile, meshing
    target), as JSON: its status and every defect it reports. A file over the repair's size bound is not inspected,
    as the repair step does not inspect it. Raises what the inspection raises."""
    import meshpipeline.settings.cad_repair as rcfg
    from meshpipeline.cad.repair.contracts import RepairProfile, RepairTarget
    from meshpipeline.cad.repair.inspect import inspect_geometry

    size = Path(task["path"]).stat().st_size
    if size > rcfg.CAD_INSPECT_MAX_BYTES:
        return {"status": "inconclusive", "defects": [], "not_inspected": "too_large"}
    result = inspect_geometry(_materialized(task), profile=RepairProfile.conservative,
                              target=RepairTarget.meshing)
    return {"status": result.status.value,
            "defects": [{"code": d.code.value, "severity": d.severity.value, "count": int(d.count or 1),
                         "entities": list((d.details or {}).get("entities") or [])[:50]}
                        for d in result.report.defects]}


def _where(entities: list) -> str:
    """'faces 3, 7 and 12' from the inspection's entities ('face:3'), at most five named."""
    by: dict[str, list[str]] = {}
    for e in entities or []:
        kind, _, idx = str(e).partition(":")
        if idx.isdigit():
            by.setdefault(kind.lower(), []).append(idx)
    said = []
    for kind, idxs in by.items():
        shown = idxs[:5]
        more = f" and {len(idxs) - 5} more" if len(idxs) > 5 else ""
        nums = ", ".join(shown[:-1]) + f" and {shown[-1]}" if len(shown) > 1 and not more else ", ".join(shown)
        said.append(f"{kind}{'s' if len(idxs) > 1 else ''} {nums}{more}")
    return "; ".join(said)


def view(answer: dict | None, seconds: float | None = None) -> dict:
    """The inspection's answer as the panel says it: `clean` (True / False / None when it did not run or could not
    say), the status, one line, a sentence, and each problem (the repair's class, its plain words, how many, where)."""
    from meshpipeline.contracts.repair_plain import type_words

    a = answer if isinstance(answer, dict) else {}
    status = str(a.get("status") or "")
    out: dict = {"status": status or "unchecked", "rule": "the repair's own inspection"}
    if seconds is not None:
        out["seconds"] = round(float(seconds), 2)
    if status not in ("clean", "repairable", "unrepairable"):
        out.update(clean=None, count=0, problems=[], line="not checked", summary=UNCHECKED_SUMMARY)
        return out
    problems = []
    for d in a.get("defects") or []:
        if str(d.get("severity")) not in PROBLEM_SEVERITIES:
            continue
        code = str(d.get("code") or "")
        words = (UNREADABLE_WORDS if code == "engine_staging_failure"
                 else type_words(CODE_CLASS.get(code, "unknown")))
        problems.append({"code": code, "class": CODE_CLASS.get(code, "unknown"), "words": words,
                         "count": int(d.get("count") or 1), "where": _where(d.get("entities") or [])})
    count = sum(p["count"] for p in problems)
    if status == "clean" or not problems:
        # only small details found (a tiny edge, a sliver face): said in the repair step's own words
        # (pipeline/repair_words.clean_with_details: "nothing to fix; 4 sliver faces, meshed as they are")
        from meshpipeline.pipeline.repair_words import clean_with_details

        details = clean_with_details({"repair_status": status}, a).removeprefix("The repair check found ")
        out.update(clean=status == "clean", count=0, problems=[], line=details or CLEAN_LINE, summary=CLEAN_SUMMARY)
        if status != "clean":
            out.update(line="not clean", summary="The CAD check says the geometry is not clean. The mesh goes ahead.")
        return out
    # the same kind said once, its counts added: "hole or open surface (3), damaged geometry (1)"
    kinds: dict[str, int] = {}
    for p in problems:
        kinds[p["words"]] = kinds.get(p["words"], 0) + p["count"]
    listed = ", ".join(f"{w} ({n})" if n > 1 else w for w, n in kinds.items())
    out.update(clean=False, count=count, problems=problems,
               line=f"{count} problem{'s' if count != 1 else ''}: {listed}",
               summary=(f"The CAD check found {count} problem{'s' if count != 1 else ''}: {listed}. "
                        + ("The repair cannot fix this file automatically." if status == "unrepairable"
                           else "Repair + mesh fixes them first.")))
    return out


def problem_lines(facts: dict | None) -> list[str]:
    """Each problem in one plain line, with where it is ("Hole or open surface at faces 3 and 7.")."""
    v = (facts or {}).get(FACT_KEY) or {}
    out = []
    for p in v.get("problems") or []:
        n = int(p.get("count") or 1)
        head = f"{n} x {p.get('words')}" if n > 1 else str(p.get("words") or "")
        where = str(p.get("where") or "")
        out.append(f"{head[:1].upper()}{head[1:]}{f' at {where}' if where else ''}.")
    return out


def run(task: dict) -> dict:
    """The panel's view of the inspection, made here (in-process): never raises - an inspection that falls over is
    our failure, said as not checked, as the repair step says it (inconclusive)."""
    import time

    t0 = time.perf_counter()
    try:
        return view(inspect(task), time.perf_counter() - t0)
    except Exception as exc:  # noqa: BLE001 - the check is evidence; the scout must still land
        logger.warning("geometry check: the CAD check could not run (%s: %s)", type(exc).__name__, str(exc)[:200])
        return view(None, time.perf_counter() - t0)


def start(task: dict, work: Path):
    """The inspection started in a child process beside the scout (cad/beside), with no time limit of its own;
    None when it cannot be (the scout then runs it in-process)."""
    try:
        from meshpipeline.cad.beside import Beside

        handle = Beside("meshpipeline.application.intake_cad_check", task, work / "cad_check", name="cad_check",
                        timeout_s=None)
        return handle if handle.proc is not None else None
    except Exception as exc:  # noqa: BLE001 - run in-process instead
        logger.info("geometry check: the CAD check could not start beside the scout (%s)", type(exc).__name__)
        return None


def collect(started, task: dict) -> dict:
    """The answer of the inspection `start` began; one begun there that gave none (its child crashed or was
    stopped) is said as not checked and never run again here, where a kernel crash would take the scout with it.
    Only an inspection that could not be started beside the scout is run here."""
    if started is not None:
        answer = started.result()
        if isinstance(answer, dict) and "status" in answer and "error" not in answer:
            return answer
        logger.warning("geometry check: the CAD check stopped without an answer - said as not checked")
        return view(None)
    return run(task)


if __name__ == "__main__":  # pragma: no cover - the child process (cad/beside)
    import sys

    from meshpipeline.cad.beside import child_main

    raise SystemExit(child_main(sys.argv[1:], run))
