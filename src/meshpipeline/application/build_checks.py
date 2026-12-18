# Responsibility: One check list per build (spec F7, contract workspace-v1 Check): each check the part's list names
#   (Opus's `set_checks`, else Hexera's own default limits that apply to the route), its value read from the build's
#   facts and marked passed, failed or not measured.
# Owns: the check evaluation, the field words of the checks, Hexera's default limits as facts, and writing a build's
#   list into the ledger (build_ledger.set_checks).
# Boundaries: it reads facts; it measures nothing and decides nothing. Which checks apply is Opus's choice
#   (set_checks); code only measures and marks. A value that is not in the build's facts is `not_measured`, never
#   `passed`. The shape limits stay `set_quality_limits`' (the route keeps them); a check on a shape measure only reads
#   the build's figure.
# Collaborates with: application/build_ledger.py (part_checks, set_checks, get_build), engineer/ws_tools/
#   checks_compare.py (the tool and the build-end hook), contracts/workspace.py (Check).
from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Mapping
from typing import Any

logger = logging.getLogger(__name__)

OPS = ("<=", ">=", "<", ">", "==")
#: a value this close to its limit (relative) is AT the limit: inside it, as every Hexera limit reads it
AT_LIMIT = 1e-9

#: the facts a check can read, in the words a user reads: key -> (name, unit, viewer measure that shows it or None).
#: Facts another package adds (A1's) are accepted too when a build carries them; these are the ones with words.
FIELDS: dict[str, tuple[str, str, str | None]] = {
    "cells": ("Cells", "", None),
    "nodes": ("Nodes", "", None),
    "worst_shape": ("Worst shape", "", None),
    "under_floor": ("Cells under the shape floor", "", None),
    "base_size_mm": ("Base size", "mm", "size"),
    "growth": ("Growth", "", None),
    "layers": ("Layers", "", "layers"),
    "first_layer_mm": ("First layer", "mm", "first_layer_mm"),
    "size_min_mm": ("Smallest cell", "mm", "size"),
    "size_median_mm": ("Median cell", "mm", "size"),
    "size_max_mm": ("Largest cell", "mm", "size"),
    "layer_cover_pct": ("Layer cover on walls", "%", "layers"),
    "y_plus_est_max": ("Highest y+ estimate", "", "y_plus_est"),
    "cad_gap_max_mm": ("Distance to CAD", "mm", "cad_gap_mm"),
    "cells_across_min": ("Cells across the narrowest passage", "", None),
    "seconds": ("Build time", "s", None),
}

#: HEXERA'S OWN LIMITS, given to Opus as facts (it decides which apply) and used as a build's list only while the
#: part has none: (field, op, limit, which routes, where the number comes from)
DEFAULT_LIMITS: tuple[tuple[str, str, float, str, str], ...] = (
    ("cells", "<=", 20_000_000, "cfd",
     "a flow mesh is built up to 20 M cells without asking the user (Areen's ceiling, 2026-10)"),
)

#: the engines whose builds are flow meshes (the rest are FEA or shell)
FEA_ENGINES = ("gmsh", "fea", "shell", "netgen_fea", "tetwild")


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def route_of(engine: str | None) -> str:
    e = str(engine or "").lower()
    if not e:
        return ""
    return "fea" if any(e.startswith(f) for f in FEA_ENGINES) else "cfd"


def defaults_for(engine: str | None) -> list[dict]:
    """Hexera's own limits that apply to a build of this engine, as check specs."""
    r = route_of(engine)
    return [{"name": FIELDS.get(f, (f,))[0], "field": f, "op": op, "limit": lim,
             "measure": FIELDS.get(f, (None, None, None))[2]}
            for f, op, lim, routes, _why in DEFAULT_LIMITS if r and r in routes.split(",")]


def default_facts() -> list[dict]:
    """Hexera's own limits in words, for Opus (it decides which apply)."""
    return [{"field": f, "op": op, "limit": lim, "routes": routes, "why": why}
            for f, op, lim, routes, why in DEFAULT_LIMITS]


def _passes(value: float, op: str, limit: float) -> bool:
    at = abs(value - limit) <= AT_LIMIT * max(1.0, abs(limit))
    if op == "<=":
        return value <= limit or at
    if op == ">=":
        return value >= limit or at
    if op == "<":
        return value < limit and not at
    if op == ">":
        return value > limit and not at
    return at


def evaluate(specs: Iterable[Mapping], facts: Mapping | None) -> list[dict]:
    """Each check spec ({name, field, op, limit, measure?}) against the build's facts: {name, field, op, limit, value,
    result, measure}. A fact the build does not carry as a number gives value None and `not_measured`."""
    facts = facts or {}
    out = []
    for s in specs:
        field = str(s.get("field") or "")
        op = str(s.get("op") or "")
        limit = _num(s.get("limit"))
        if not field or op not in OPS or limit is None:
            continue
        value = _num(facts.get(field))
        result = "not_measured" if value is None else ("passed" if _passes(value, op, limit) else "failed")
        lim = int(limit) if float(limit).is_integer() and abs(limit) < 2**53 else limit
        val = None if value is None else (int(value) if float(value).is_integer() and abs(value) < 2**53 else value)
        out.append({"name": str(s.get("name") or FIELDS.get(field, (field,))[0]), "field": field, "op": op,
                    "limit": lim, "value": val, "result": result,
                    "measure": s.get("measure") if s.get("measure") is not None else FIELDS.get(field, (0, 0, None))[2]})
    return out


def fails(checks: Iterable[Mapping]) -> int:
    return sum(1 for c in checks if c.get("result") == "failed")


def clean_specs(raw: Any, known: Iterable[str] = ()) -> tuple[list[dict], list[str]]:
    """Opus's check list made into specs: (the specs kept, a plain sentence for each one refused). A field must be
    one a build can carry (FIELDS, or `known`: the facts the part's builds have)."""
    ok_fields = set(FIELDS) | {str(k) for k in known}
    kept, said = [], []
    for i, c in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(c, Mapping):
            said.append(f"check {i + 1} is not a check")
            continue
        field, op, limit = str(c.get("field") or ""), str(c.get("op") or ""), _num(c.get("limit"))
        if field not in ok_fields:
            said.append(f"no build carries '{field}': use one of {', '.join(sorted(ok_fields))}")
            continue
        if op not in OPS:
            said.append(f"'{op}' is not a comparison: use one of {' '.join(OPS)}")
            continue
        if limit is None:
            said.append(f"the check on {field} has no number for its limit")
            continue
        name = str(c.get("name") or "").strip() or FIELDS.get(field, (field,))[0]
        spec = {"name": name[:80], "field": field, "op": op, "limit": limit}
        meas = c.get("measure") if isinstance(c.get("measure"), str) and c.get("measure") else FIELDS.get(
            field, (0, 0, None))[2]
        spec["measure"] = meas
        kept.append(spec)
    return kept, said


def _as_checks(rows: list[dict]) -> list:
    """The contract's Check models when the contract is there, else the dicts (same fields)."""
    try:
        from meshpipeline.contracts.workspace import Check
        return [Check(**r) for r in rows]
    except Exception:  # noqa: BLE001 - before A1's contract lands the dicts are the same shape
        return rows


def specs_for(session_id: str, engine: str | None) -> list[dict]:
    """The part's own list (Opus's set_checks), else Hexera's defaults for the build's route."""
    from meshpipeline.application import build_ledger as L
    try:
        own = list(L.part_checks(session_id) or [])
    except Exception:  # noqa: BLE001 - no list read is no list
        logger.warning("part checks not read - session=%s", session_id, exc_info=True)
        own = []
    return own if own else defaults_for(engine)


#: the name a study's own limit carries as a check (application/study_workers.check_study_build, package 04)
STUDY_LIMIT = " (study limit)"


def _study_specs(build: Any, rows: list[dict]) -> list[dict]:
    """The build's study-limit checks as specs, so a re-check judges them again on the build's facts instead of
    dropping them (the part's list does not hold them). One the part's list now checks the same way is not repeated."""
    have = {(r.get("field"), r.get("op"), float(r["limit"])) for r in rows
            if isinstance(r.get("limit"), (int, float)) and not isinstance(r.get("limit"), bool)}
    out: list[dict] = []
    for c in _get(build, "checks") or []:
        name, field, op, limit = (_get(c, k) for k in ("name", "field", "op", "limit"))
        if not (str(name or "").endswith(STUDY_LIMIT) and field and op in OPS
                and isinstance(limit, (int, float)) and not isinstance(limit, bool)):
            continue
        if (field, op, float(limit)) in have:
            continue
        have.add((field, op, float(limit)))
        out.append({"name": str(name), "field": str(field), "op": str(op), "limit": limit,
                    "measure": _get(c, "measure")})
    return out


def check_build(session_id: str, number: int) -> list[dict] | None:
    """Work out build `number`'s check list from its facts and write it into the ledger: the part's list, then the
    build's own study-limit checks judged again. None when the build is not there. Never raises (a check list is never
    worth a build): failures are logged and None comes back."""
    from meshpipeline.application import build_ledger as L
    try:
        b = L.get_build(session_id, int(number))
        if b is None:
            return None
        facts = _get(b, "facts") or {}
        rows = evaluate(specs_for(session_id, _get(b, "engine")), facts)
        rows += evaluate(_study_specs(b, rows), facts)
        L.set_checks(session_id, int(number), _as_checks(rows))
        return rows
    except Exception:  # noqa: BLE001
        logger.warning("checks not written - session=%s build=%s", session_id, number, exc_info=True)
        return None


def recheck_part(session_id: str) -> int:
    """Every build of the part checked again against its list (after Opus changes it). The count re-checked."""
    from meshpipeline.application import build_ledger as L
    n = 0
    try:
        for b in L.list_builds(session_id) or []:
            if _get(b, "status") == "building":
                continue
            if check_build(session_id, int(_get(b, "number"))) is not None:
                n += 1
    except Exception:  # noqa: BLE001
        logger.warning("part not re-checked - session=%s", session_id, exc_info=True)
    return n


__all__ = ["DEFAULT_LIMITS", "FIELDS", "OPS", "STUDY_LIMIT", "check_build", "clean_specs", "default_facts", "defaults_for",
           "evaluate", "fails", "recheck_part", "route_of", "specs_for"]
