# Responsibility: BEST BY AIM (spec 6.2, F10): of a study's builds, the ones that pass every check, ranked by the study's
#   aim, as facts for the lead Opus - and, when none passes, the closest build and what it misses by.
# Owns: what "passes every check" means for a study (the build's own checks and the study's limits on its facts), the
#   ranking by the aim, and the closest build when nothing passes.
# Boundaries: facts only. Opus picks the best; nothing here ends a study or writes a word the user reads. A number that
#   is not in the build's record is never made up: a fact that was not measured stays absent and is said so.
# Collaborates with: application/study_lead.py (the lead's tools and wake turn read these facts),
#   application/study_service.py (package 04: round_results gives the builds).
from __future__ import annotations

from typing import Any

#: the build statuses that delivered a mesh (contract 8.2): only these can pass
DELIVERED = ("passed", "notes")

_OPS = {
    "<=": lambda v, lim: v <= lim,
    ">=": lambda v, lim: v >= lim,
    "<": lambda v, lim: v < lim,
    ">": lambda v, lim: v > lim,
    "==": lambda v, lim: v == lim,
}


def as_dict(obj: Any) -> dict[str, Any]:
    """A contract model (pydantic, by its aliases) or a mapping, as a plain dict."""
    if obj is None:
        return {}
    if hasattr(obj, "model_dump"):
        return obj.model_dump(by_alias=True)
    return dict(obj)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def meets(value: Any, op: str, limit: Any) -> bool | None:
    """Whether a measured value meets a limit; None when either is not a number or the op is not known."""
    v, lim = _num(value), _num(limit)
    if v is None or lim is None or op not in _OPS:
        return None
    return bool(_OPS[op](v, lim))


def miss(value: Any, op: str, limit: Any) -> float:
    """How far a value is past its limit, relative to the limit (0 when it meets it, 1 when not measured)."""
    v, lim = _num(value), _num(limit)
    if v is None or lim is None:
        return 1.0
    if meets(v, op, lim):
        return 0.0
    return abs(v - lim) / max(abs(lim), 1e-9)


def judge(build: Any, limits: list[Any] | None = None) -> dict[str, Any]:
    """One build against its own checks and the study's limits: {build, status, passes, failed, not_measured, miss}.
    `failed` and `not_measured` name the checks (the check's name, else the limit's field)."""
    b = as_dict(build)
    facts = dict(b.get("facts") or {})
    failed: list[str] = []
    unmeasured: list[str] = []
    total = 0.0
    seen: set[tuple[str, str]] = set()
    for c in b.get("checks") or []:
        c = as_dict(c)
        name = str(c.get("name") or c.get("field") or "")
        seen.add((str(c.get("field") or ""), str(c.get("op") or "")))
        result = str(c.get("result") or "")
        if result == "failed":
            failed.append(name)
            total += miss(c.get("value"), str(c.get("op") or ""), c.get("limit"))
        elif result != "passed":
            unmeasured.append(name)
            total += 1.0
    for lim in limits or []:
        lim = as_dict(lim)
        field, op = str(lim.get("field") or ""), str(lim.get("op") or "")
        if not field or (field, op) in seen:
            continue      # the build's own check of this limit already said it
        if field not in facts:
            unmeasured.append(field)
            total += 1.0
            continue
        ok = meets(facts[field], op, lim.get("value"))
        if ok is None:
            unmeasured.append(field)
            total += 1.0
        elif not ok:
            failed.append(field)
            total += miss(facts[field], op, lim.get("value"))
    status = str(b.get("status") or "")
    delivered = status in DELIVERED
    return {"build": b.get("number"), "status": status, "delivered": delivered,
            "passes": delivered and not failed and not unmeasured,
            "failed": failed, "not_measured": unmeasured, "miss": round(total, 6)}


def _aim_value(b: dict[str, Any], aim: dict[str, Any]) -> float | None:
    return _num((b.get("facts") or {}).get(str(aim.get("field") or "")))


def tie_order(value: float, cells: float | None, build: int | None, better_high: bool = True) -> tuple:
    """THE ORDER OF PASSING BUILDS, the one rule every view of a study's best uses (the lead's facts, the study's best,
    the plot card's "Best" point): the better aim value first; on an EQUAL aim value, fewer cells first (a build with
    no cell count measured after those with one); then the newer build (the higher build number) first."""
    return (-value if better_high else value, cells if cells is not None else float("inf"), -(build or 0))


def best_by_aim(builds: list[Any], aim: Any, limits: list[Any] | None = None,
                numbers: list[str] | None = None) -> dict[str, Any]:
    """THE FACTS THE LEAD PICKS FROM. Of `builds`:
    - `ranked`: the builds that pass every check, best aim value first ({build, value, numbers});
    - `near_best`: the ranked builds whose aim value is within the aim's tolerance of the best one;
    - `closest`: when none passes, the delivered build that misses least ({build, failed, not_measured, value,
      numbers}), else None;
    - `aim_not_measured`: passing builds whose aim fact is absent (not ranked);
    - `not_delivered`: builds with no mesh ({build, status, why}); `building`: build numbers still going.
    `numbers`: the fact keys to copy for each build (the study's card numbers), only those measured."""
    a = as_dict(aim)
    better_high = str(a.get("better") or "high") == "high"
    keys = list(numbers or [])
    ranked: list[dict[str, Any]] = []
    no_aim: list[int] = []
    failing: list[tuple[dict[str, Any], dict[str, Any]]] = []
    not_delivered: list[dict[str, Any]] = []
    building: list[int] = []
    for raw in builds or []:
        b = as_dict(raw)
        facts = dict(b.get("facts") or {})
        shown = {k: facts[k] for k in keys if k in facts}
        j = judge(b, limits)
        if j["status"] == "building":
            building.append(b.get("number"))
            continue
        if not j["delivered"]:
            not_delivered.append({"build": b.get("number"), "status": j["status"],
                                  **({"why": b["summary"]} if b.get("summary") else {})})
            continue
        value = _aim_value(b, a) if a else None
        if j["passes"]:
            if a and value is None:
                no_aim.append(b.get("number"))
                continue
            ranked.append({"build": b.get("number"), **({"value": value} if value is not None else {}),
                           "numbers": shown, "_cells": _num(facts.get("cells"))})
        else:
            failing.append((b, {"build": b.get("number"), "failed": j["failed"], "not_measured": j["not_measured"],
                                **({"value": value} if value is not None else {}), "numbers": shown,
                                "_miss": j["miss"]}))
    if a:
        ranked.sort(key=lambda r: tie_order(r["value"], r["_cells"], r["build"], better_high))
    for r in ranked:
        r.pop("_cells", None)
    out: dict[str, Any] = {"ranked": ranked, "near_best": [], "closest": None, "aim_not_measured": no_aim,
                           "not_delivered": not_delivered, "building": building}
    tol = _num(a.get("tolerance")) if a else None
    if ranked and tol is not None and "value" in ranked[0]:
        top = ranked[0]["value"]
        out["near_best"] = [r["build"] for r in ranked[1:] if "value" in r and abs(r["value"] - top) <= tol]
    if not ranked and failing:
        def worse(item: tuple[dict[str, Any], dict[str, Any]]) -> tuple:
            _b, row = item
            v = row.get("value")
            aim_key = (-v if better_high else v) if v is not None else float("inf")
            return (len(row["failed"]) + len(row["not_measured"]), row["_miss"], aim_key, row["build"] or 0)
        best = dict(min(failing, key=worse)[1])
        best.pop("_miss", None)
        out["closest"] = best
    return out


__all__ = ["DELIVERED", "as_dict", "best_by_aim", "judge", "meets", "miss", "tie_order"]
