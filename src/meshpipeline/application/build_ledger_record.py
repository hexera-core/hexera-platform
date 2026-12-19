# Responsibility: THE BUILD LEDGER'S RULES FROM THE RECORD (workspace A1, spec F3): a build's status from its job, the job it
#   was made from, the study it belongs to, the flat facts (every setting Opus used plus every measured number), the five
#   steps with their seconds, Opus's own tries inside it and the one-line summary - all made by code from the record.
# Owns: the status words, the facts keys (application/build_ledger_data.FIELDS lists them for plots), the step names.
# Boundaries: pure functions of the rows and files they are handed. A key that was not measured is absent, never null or
#   0; a step the run did not time has seconds None. No word reading; nothing is decided here.
# Collaborates with: application/build_ledger_db.py (writes rows with these), engines/fea_engineer.keep_for_ledger (writes
#   ENGINEER_FILE), contracts/narration.STAGES and engines/fea_times (the run's step keys).
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from meshpipeline.contracts.workspace import ENGINEER_FILE

RULE = "WS-A1"

#: the contract's status words (contracts/workspace.BuildStatus)
STATUS_WORDS = {"building": "Building", "passed": "Passed", "notes": "Passed with notes",
                "not_delivered": "Not delivered", "stopped": "Stopped"}
#: the five steps of "Creating the mesh" (ui/js/core/run_format.BUILD_STEPS), in order; "Boundary layers" only on flow
STEP_NAMES = (("ready", "Getting the machine ready"), ("surface", "Meshing the surface"),
              ("volume", "Filling the volume"), ("layers", "Boundary layers"), ("improve", "Improving the elements"))
#: which step a narration kind is part of (the same table as ui/js/core/run_format.KIND_STEP)
KIND_STEP = {"machine": "ready", "read": "surface", "measure": "surface", "refine": "surface", "fill": "volume",
             "layer": "layers", "check": "improve", "export": "improve"}
#: the FEA run's own step keys (engines/fea_times.NAMES) that narration.STAGES does not name, by their step
_FEA_STEP = {"measuring": "surface", "planning": "surface", "quality_pass": "improve", "comparison": "volume",
             "refill": "volume", "delivering": "improve"}


# ------------------------------------------------------------------------------------------------------------ status
def status_of(job_status: Any, final_result: Mapping | None) -> str:
    """The contract's status of a build from its job: building while it runs (or waits on a person), passed, passed
    with notes (delivered with a measured caveat), not delivered, or stopped (the owner cancelled it)."""
    s = str(getattr(job_status, "value", job_status) or "")
    if s == "succeeded":
        fr = final_result if isinstance(final_result, Mapping) else {}
        size = fr.get("mesh_size") if isinstance(fr.get("mesh_size"), Mapping) else {}
        noted = bool(fr.get("requirement_caveats")) or bool(size.get("held")) or bool(fr.get("lead"))
        return "notes" if noted else "passed"
    if s == "failed":
        return "not_delivered"
    if s == "cancelled":
        return "stopped"
    return "building"


def parent_job_of(payload: Mapping | None, own_id: str = "") -> str | None:
    """The job this build was made from: a second look's rebuild (its dispute's of_job_id, mode "rebuild") or a change
    (application/change_request.changed_from) - the result screen's "changed from" rule. None for a first mesh."""
    p = payload if isinstance(payload, Mapping) else {}
    d = p.get("user_dispute")
    if isinstance(d, Mapping):
        if d.get("mode", "rebuild") != "rebuild":
            return None
        of = d.get("of_job_id")
        return str(of) if isinstance(of, str) and of and of != str(own_id) else None
    from meshpipeline.application.change_request import changed_from
    of = changed_from(dict(p), str(own_id))
    return str(of) if of else None


def study_of(payload: Mapping | None) -> dict[str, Any]:
    """The study a build is a point of, from its dispatch payload's `study` stamp ({id, round, worker_mode, build}; {}
    for none). Package 04 stamps it; `build` is the number it reserved (reserve_build) for this job."""
    p = payload if isinstance(payload, Mapping) else {}
    st = p.get("study")
    if not isinstance(st, Mapping) or not st.get("id"):
        return {}
    out: dict[str, Any] = {"id": str(st["id"])[:64]}
    for k in ("round", "build"):
        if isinstance(st.get(k), int) and not isinstance(st.get(k), bool):
            out[k] = int(st[k])
    if st.get("worker_mode") in ("as_set", "fix", "free"):
        out["worker_mode"] = str(st["worker_mode"])
    return out


def number_new(existing: Iterable[int], count: int) -> list[int]:
    """The numbers the next `count` builds of a part get: after the highest ever given."""
    top = max([int(n) for n in existing] or [0])
    return list(range(top + 1, top + 1 + max(0, int(count))))


# ------------------------------------------------------------------------------------------------------------- facts
def num(v: Any) -> float | int | None:
    """A measured number, or None for anything that is not one (a bool, NaN, infinity, a word)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _put(out: dict, key: str, v: Any) -> None:
    n = num(v)
    if n is not None:
        out[key] = n


def _all_place(where: Any) -> bool:
    places = where if isinstance(where, list) else [where]
    return any(isinstance(w, str) and w.strip().lower() == "all" for w in places)


def settings_of(controls: Sequence[Mapping] | None) -> dict[str, Any]:
    """Every setting Opus used, flat, for plots: the base size (a size on 'all'), growth, layers (count, first layer,
    their growth and total height), the count aimed at, the element kind and order, the volume mesher, and how many
    local sizes there were. A later command on the same thing wins, as in the mesher."""
    out: dict[str, Any] = {}
    local = 0
    for c in controls or ():
        if not isinstance(c, Mapping):
            continue
        op = str(c.get("op") or "")
        if op == "size":
            if _all_place(c.get("where")):
                _put(out, "base_size_mm", c.get("size_mm"))
            else:
                local += 1
        elif op in ("graded_size", "expression_size"):
            local += 1
        elif op == "growth":
            _put(out, "growth", c.get("rate"))
        elif op == "layers":
            _put(out, "layers", c.get("count"))
            _put(out, "first_layer_mm", c.get("first_mm"))
            _put(out, "layer_growth", c.get("growth"))
            _put(out, "layer_total_mm", c.get("total_mm"))
        elif op == "count_target":
            _put(out, "count_target", c.get("count") if c.get("count") is not None else c.get("elements"))
        elif op == "elements":
            if isinstance(c.get("kind"), str) and c["kind"]:
                out["element_kind"] = str(c["kind"])
            _put(out, "element_order", c.get("order"))
        elif op == "volume_mesher" and isinstance(c.get("algorithm"), str):
            out["volume_mesher"] = str(c["algorithm"])
    if local:
        out["local_sizes"] = local
    return out


def measured_of(numbers: Mapping | None, summary: Mapping | None = None) -> dict[str, Any]:
    """The measured numbers of the delivered build, flat: cells, nodes, worst shape and how many are under the floor,
    the inverted ones, the sizes everywhere (min / median / max), the largest growth, the layers built and their cover,
    the y+ estimate's range, the fewest elements across a wall. Absent when not measured."""
    n = numbers if isinstance(numbers, Mapping) else {}
    s = summary if isinstance(summary, Mapping) else {}
    out: dict[str, Any] = {}
    _put(out, "cells", n.get("elements") if n.get("elements") is not None else s.get("elements"))
    _put(out, "nodes", n.get("nodes") if n.get("nodes") is not None else s.get("nodes"))
    q = n.get("quality") if isinstance(n.get("quality"), Mapping) else (
        s.get("quality") if isinstance(s.get("quality"), Mapping) else {})
    _put(out, "worst_shape", q.get("min"))
    _put(out, "inverted", q.get("inverted"))
    _put(out, "under_floor", n.get("under_floor") if n.get("under_floor") is not None else q.get("under_limit"))
    size = n.get("size_mm") if isinstance(n.get("size_mm"), Mapping) else (
        s.get("size_everywhere_mm") if isinstance(s.get("size_everywhere_mm"), Mapping) else {})
    _put(out, "size_min_mm", size.get("min"))
    _put(out, "size_median_mm", size.get("median"))
    _put(out, "size_max_mm", size.get("max"))
    g = n.get("growth") if isinstance(n.get("growth"), Mapping) else {}
    _put(out, "growth_max", g.get("max"))
    lay = s.get("layers") if isinstance(s.get("layers"), Mapping) else {}
    _put(out, "layers_built", lay.get("all"))
    cfd = s.get("cfd") if isinstance(s.get("cfd"), Mapping) else {}
    for src, key in (("coverage_pct", "layer_cover_pct"), ("layer_cover_pct", "layer_cover_pct"),
                     ("y_plus_max", "y_plus_est_max"), ("y_plus_min", "y_plus_est_min"),
                     ("first_layer_mm", "first_layer_built_mm")):
        if key not in out:
            _put(out, key, cfd.get(src))
    walls = s.get("through_wall")
    if isinstance(walls, list):
        across = [num(w.get("min") if w.get("min") is not None else w.get("cells")) for w in walls
                  if isinstance(w, Mapping)]
        across = [a for a in across if a is not None]
        if across:
            out["cells_across_min"] = min(across)
    elif isinstance(walls, Mapping):
        # {"min": ...}, or a tetrahedral FEA mesh's own form: each thin face's count (engineer/gmsh_facts.through_wall)
        across = [num(walls["min"])] if "min" in walls else [num(v) for v in walls.values()]
        across = [a for a in across if a is not None]
        if across:
            out["cells_across_min"] = min(across)
    return out


def facts_of(*, engineer: Mapping | None = None, final_result: Mapping | None = None,
             quality: Mapping | None = None, seconds: float | None = None) -> dict[str, Any]:
    """THE FLAT RECORD FOR PLOTS (F3): every setting Opus used (the engineer's commands) plus the measured numbers -
    the engineer's own numbers of the delivered build first, then the run's record (the delivered cells, the mesh's
    declared quality, the distance to the CAD), then the build time. A key that was not measured is absent."""
    e = engineer if isinstance(engineer, Mapping) else {}
    fr = final_result if isinstance(final_result, Mapping) else {}
    q = quality if isinstance(quality, Mapping) else {}
    out: dict[str, Any] = {}
    out.update(settings_of(e.get("controls")))
    out.update(measured_of(e.get("numbers"), e.get("summary")))
    size = fr.get("mesh_size") if isinstance(fr.get("mesh_size"), Mapping) else {}
    if "cells" not in out:
        _put(out, "cells", size.get("cells"))
    for src in ("max_non_ortho", "max_skewness"):
        _put(out, src, q.get(src))
    if "cells" not in out:
        _put(out, "cells", q.get("cells"))
    cf = fr.get("cad_fidelity") if isinstance(fr.get("cad_fidelity"), Mapping) else {}
    for src in ("mesh_to_cad_max_mm", "max_mm", "distance_max_mm"):
        if "cad_gap_max_mm" not in out:
            _put(out, "cad_gap_max_mm", cf.get(src))
    if num(seconds) is not None and seconds >= 0:
        out["seconds"] = round(float(seconds), 1)
    return out


def clean_facts(facts: Mapping | None) -> dict[str, Any]:
    """Facts as the ledger keeps them: a number or a word per key; None, NaN and the like left out (never null)."""
    out: dict[str, Any] = {}
    for k, v in (facts or {}).items():
        if isinstance(v, str) and v:
            out[str(k)] = v
        elif num(v) is not None:
            out[str(k)] = v
    return out


# ------------------------------------------------------------------------------------------------------------- steps
def _step_of(key: str) -> str:
    from meshpipeline.contracts.narration import STAGES
    if key in _FEA_STEP:
        return _FEA_STEP[key]
    kind = (STAGES.get(key) or ("", ""))[0]
    return KIND_STEP.get(kind, "")


def steps_of(stages: Sequence[Mapping] | None, *, flow: bool = False, reused: Iterable[str] = ()) -> list[dict]:
    """The five steps of "Creating the mesh" with their seconds, summed from the run's own step times ([{key, seconds}],
    engines/fea_times). A step the run did not time has seconds None (never 0); "Boundary layers" is listed only on a
    flow mesh; a step a build took from an earlier one is "reused"."""
    total: dict[str, float] = {}
    for st in stages or ():
        if not isinstance(st, Mapping):
            continue
        step = _step_of(str(st.get("key") or ""))
        sec = num(st.get("seconds"))
        if step and sec is not None and sec >= 0:
            total[step] = total.get(step, 0.0) + float(sec)
    again = set(reused)
    out = []
    for key, name in STEP_NAMES:
        if key == "layers" and not flow:
            continue
        out.append({"name": name, "seconds": round(total[key], 1) if key in total else None,
                    "reused": key in again})
    return out


def tries_of(engineer: Mapping | None) -> list[dict]:
    """Opus's own tries inside this build ("Opus tried 3, kept the 2nd"): each try's id, whether it is the one kept,
    and why it was not kept when the record says."""
    e = engineer if isinstance(engineer, Mapping) else {}
    kept = str(e.get("delivered") or "")
    out = []
    for t in e.get("tries") or ():
        if not isinstance(t, Mapping) or not t.get("id"):
            continue
        tid = str(t["id"])
        why = str(t.get("why") or "")
        if not why and tid == kept:
            why = "kept"
        out.append({"id": tid, "kept": tid == kept, "why": why[:200]})
    return out


# ----------------------------------------------------------------------------------------------------------- summary
def count_words(n: Any) -> str:
    """A count as the cards say it: 3.4 M, 820 k, 9,412."""
    v = num(n)
    if v is None:
        return ""
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f} M"
    if v >= 10_000:
        return f"{v / 1000:.0f} k"
    return f"{int(round(v)):,}"


def summary_of(status: str, facts: Mapping, final_result: Mapping | None = None) -> str:
    """One line from the record, written by code: "Passed at 3.4 M cells; worst shape 0.23." / "Not delivered: <the
    run's own reason>." Never a number that is not in the record."""
    fr = final_result if isinstance(final_result, Mapping) else {}
    if status == "not_delivered":
        why = " ".join(str(fr.get("failure_detail") or "").split())
        return ("Not delivered: " + why[:240]) if why else "Not delivered."
    if status == "stopped":
        return "Stopped before it finished."
    if status == "building":
        return ""
    line = STATUS_WORDS.get(status, status)
    cells = count_words(facts.get("cells"))
    if cells:
        line += f" at {cells} cells"
    if num(facts.get("worst_shape")) is not None:
        line += f"; worst shape {float(facts['worst_shape']):.2f}"
    return line + "."


__all__ = ["ENGINEER_FILE", "RULE", "STATUS_WORDS", "STEP_NAMES", "clean_facts", "count_words", "facts_of",
           "measured_of", "num", "number_new", "parent_job_of", "settings_of", "status_of", "steps_of", "study_of",
           "summary_of", "tries_of"]
