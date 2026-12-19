# Responsibility: THE COUNT PROBE A MESH FAMILY RUNS BEFORE ITS FIRST ROUND (integration, 19 Dec: round 1 must hit the
#   ratio, so the spare builds go on fixes). Two quick volume meshes of the part's own commands, ratio^2 apart in size
#   and at most PROBE_CELLS cells (on a small part the fine and the coarse level themselves), give how this part's count
#   grows as its sizes shrink; each level's size is then set so the cell count steps by ratio^3, the step the family's
#   check reads ((cells ratio)^(1/3)).
# Why: on a real part the count grows slower than size^-3 at a few thousand to a few hundred thousand cells - a 30 mm
#   block 1.27-1.28 per 1.3 step, a 5 mm plate 1.17-1.29 (two or three elements through its wall), ~1.21 with a refined
#   hole - so sizes stepped by the ratio give round-1 steps near 1.2, and the spare builds went on the ratio.
# Owns: the probe (the part read and built as a study worker reads and builds it, its two sizes picked from the
#   family's own count estimate, rescaled once when the first probe misses its aim), the fit (a volume term and a
#   surface term, else a power law), and each level's size from the fit.
# Boundaries: no time limit (Areen: stop only on a stall, engineer/routes/base.STALL_S); cheap by its size. A probe that
#   fails returns the plain reason and the family keeps today's plan, said. Volume meshes only.
# Collaborates with: application/version_service (propose_family runs it, family_fix_briefs reads the fit),
#   application/engineer_part (the part read), application/study_workers (the part's upload and purpose).
from __future__ import annotations

import logging
import math
import json
import shutil
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: THE ONE NUMBER THE PROBE KEEPS - what a test mesh may cost: the most cells the finer test aims at (the fine level
#: itself when it is no bigger, else every size grown until the estimate comes to this). It cannot come from the part:
#: it is the price of the test, not a fact of the part. Too few and a thin wall has one element through it, so the
#: count follows the wall, not the part's law (19 Dec lab plate, 5 mm: steps 1.17-1.29 below ~2,000 cells); too many
#: and the test costs a level. 20,000 built in 1-5 s on the lab block, plate and stepped shaft, and the round-1 steps
#: from it landed 1.27-1.33 for 1.3 on all three.
PROBE_CELLS = 20_000

Builder = Callable[[list[dict[str, Any]]], int]


class ProbeFailed(Exception):
    """The probe could not give two counts; its message is the plain reason the family says."""


# ------------------------------------------------------------------------------------------------------------ the fit
def fit(points: list[tuple[float, float]]) -> dict[str, float]:
    """The count against the size scale k (k = 1 the reference level), from two probes (k, cells): N = a k^-3 + b k^-2
    (the volume and the surfaces and features of a part that does not grow with it) when both terms come out
    non-negative, else N = c k^-d. Raises ProbeFailed when neither fits."""
    if len(points) != 2:
        raise ProbeFailed("two test meshes are needed")
    (k1, n1), (k2, n2) = sorted((float(k), float(n)) for k, n in points)
    if not (k1 > 0 and k2 > k1 * 1.01 and n1 > n2 > 0):
        raise ProbeFailed(f"the test meshes did not step: {int(n1):,} cells at x{k1:.3g}, {int(n2):,} at x{k2:.3g}")
    det = k1 ** -3 * k2 ** -2 - k1 ** -2 * k2 ** -3
    a = (n1 * k2 ** -2 - n2 * k1 ** -2) / det
    b = (k1 ** -3 * n2 - k2 ** -3 * n1) / det
    if a >= 0 and b >= 0:
        return {"a": a, "b": b}
    d = math.log(n1 / n2) / math.log(k2 / k1)
    if not 1.0 <= d <= 4.0:
        raise ProbeFailed(f"the count grew as size^-{d:.2f}, outside what a volume mesh does")
    return {"c": n1 * k1 ** d, "d": d}


def calibrated(model: Mapping[str, float], factor: float) -> dict[str, float]:
    """The fit with every count times `factor` (a real build of the part sets it), its growth unchanged."""
    keys = ("a", "b") if "a" in model else ("c",)
    return {**{k: float(v) for k, v in model.items() if k in ("a", "b", "c", "d")},
            **{k: float(model[k]) * float(factor) for k in keys}}


def count(model: Mapping[str, float], k: float) -> float:
    if "a" in model:
        return model["a"] * k ** -3 + model["b"] * k ** -2
    return model["c"] * k ** -model["d"]


def exponent(model: Mapping[str, float], k: float) -> float:
    """How fast the count grows at scale k: -dlnN/dlnk (3 for a pure volume, 2 for a pure surface)."""
    if "a" in model:
        v, s = model["a"] * k ** -3, model["b"] * k ** -2
        return (3 * v + 2 * s) / (v + s) if v + s > 0 else 3.0
    return model["d"]


def scale_for(model: Mapping[str, float], cells: float) -> float:
    """The size scale that gives `cells` (the count falls as k grows)."""
    if not cells > 0:
        raise ProbeFailed("no cell count to size for")
    lo, hi = 0.0, 0.0                                  # (log scales) widened until they hold the count asked
    while count(model, math.exp(lo)) < cells:
        lo -= 1.0
        if lo < -50:
            raise ProbeFailed(f"{int(cells):,} cells is outside what these sizes can give")
    while count(model, math.exp(hi)) > cells:
        hi += 1.0
        if hi > 50:
            raise ProbeFailed(f"{int(cells):,} cells is outside what these sizes can give")
    for _ in range(80):
        mid = (lo + hi) / 2
        if count(model, math.exp(mid)) > cells:
            lo = mid
        else:
            hi = mid
    return math.exp((lo + hi) / 2)


def level_plan(model: Mapping[str, float], ratio: float, roles: tuple[str, ...], at: int,
               cells_at: float | None = None) -> list[dict[str, Any]]:
    """Each level's size scale and cells: the reference (`roles[at]`, scale 1) at its fitted count, the others so the
    count steps by ratio^3 per level."""
    ref = float(cells_at) if cells_at else count(model, 1.0)
    out = []
    for i, role in enumerate(roles):
        want = ref * ratio ** (3 * (i - at))
        k = 1.0 if i == at else scale_for(model, want)
        out.append({"role": role, "scale": k, "cells": int(round(want))})
    return out


# ---------------------------------------------------------------------------------------------------------- the probe
def probe_scale(guess: float | None, ratio: float) -> float:
    """The finer test mesh's size scale: the fine level's (1 / ratio) when the estimate gives it no more than
    PROBE_CELLS, else every size grown until the estimate does. `guess` is the estimated cells at scale 1."""
    g = float(guess or 0.0)
    return max(1.0 / ratio, (g / PROBE_CELLS) ** (1.0 / 3.0)) if g > 0 else 1.0


def run(build: Builder, scaled: Callable[[float], list[dict[str, Any]]], ratio: float,
        guess: float | None, at: tuple[float, float] | None = None, levels: int = 3) -> list[tuple[float, float]]:
    """The two test meshes: (scale, cells) at the finer one's scale and as much coarser as the family's levels span
    (ratio^(levels - 1)). A finer one that lands nearer another level's count than its own aim (more than ratio^3 off:
    the estimate was off) is built once more at the size its own count says. `at` (a fix round: the finest and coarsest
    scale the levels are at now) puts the coarser test at the coarsest level and the finer at the finest level, or as
    near it as a test may cost (PROBE_CELLS), so the levels are read between the tests, not past them (19 Dec lab
    block: a coarse level read at 1.66 from tests at 0.77 and 1.3 came out 18 % over)."""
    if at is not None:
        lo, hi = sorted(float(x) for x in at)
        g = float(guess or 0)
        lo = max(lo, (g / PROBE_CELLS) ** (1.0 / 3.0)) if g > 0 else lo
        hi = max(hi, lo * ratio)
        if lo > 0:
            try:
                n1, n2 = build(scaled(lo)), build(scaled(hi))
                if n1 > 0 and n2 > 0:
                    return [(lo, float(n1)), (hi, float(n2))]
            except ProbeFailed:
                logger.info("family probe: a test mesh at the levels' scales did not build; testing at the default")
    k1 = probe_scale(guess, ratio)
    n1 = build(scaled(k1))
    if n1 <= 0:
        raise ProbeFailed("the first test mesh did not build")
    aim = min(PROBE_CELLS, float(guess or 0) * k1 ** -3) or PROBE_CELLS
    off = ratio ** 3                                   # one level's step in count
    if n1 > aim * off or (n1 * off < aim and k1 > 1.0 / ratio + 1e-9):
        k1 = max(1.0 / ratio, k1 * (n1 / aim) ** (1.0 / 3.0))
        n1 = build(scaled(k1))
        if n1 <= 0:
            raise ProbeFailed("the first test mesh did not build")
    k2 = k1 * ratio ** max(1, int(levels) - 1)
    n2 = build(scaled(k2))
    if n2 <= 0:
        raise ProbeFailed("the second test mesh did not build")
    return [(k1, float(n1)), (k2, float(n2))]


def part_builder(session_id: str, engine: str | None) -> tuple[Builder, Callable[[], None]]:
    """A builder on this part, read as a study worker reads it (its record, its scene, its route), and the cleanup."""
    import meshpipeline.settings.runtime as rtcfg
    from meshpipeline.application.engineer_part import talk_part
    from meshpipeline.application.study_workers import _session_info, as_worker_record
    from meshpipeline.engineer import record as REC

    here = Path(rtcfg.JOBS_DIR) / str(session_id) / "family_probe" / uuid.uuid4().hex[:10]
    here.mkdir(parents=True, exist_ok=True)

    def done() -> None:
        shutil.rmtree(here, ignore_errors=True)
    try:
        # (read as study_workers.engineer_runner reads it: the upload, the purpose, the named faces, a CFD flow)
        info = _session_info(str(session_id))
        source, purpose = info[0], info[1]
        flow = info[3] if len(info) > 3 else None
        REC.restore(str(session_id), here)
        as_worker_record(here, {"commands": []}, purpose)
        part = talk_part(here, str(session_id), source, purpose, flow=flow)
    except Exception as exc:  # noqa: BLE001 - the plain reason, said
        done()
        raise ProbeFailed(f"the part could not be read for the test meshes ({type(exc).__name__})") from exc
    if part.route is None:
        done()
        raise ProbeFailed("this part has no mesher to run the test meshes on")
    if str(part.name) != "gmsh" or (engine and str(engine) != "gmsh"):
        done()
        raise ProbeFailed("the count test runs on the tetrahedral FEA mesher only")
    n = {"i": 0}

    def build(controls: list[dict[str, Any]]) -> int:
        n["i"] += 1
        bid = f"probe{n['i']}"
        ctl = [dict(c, id=f"C{i + 1}") for i, c in enumerate(x for x in controls if x.get("op") != "engine")]
        res = part.route.build(here, bid, ctl)
        if not res.ok:
            logger.info("family probe: %s did not build - %s", bid, str(res.error)[:300])
            raise ProbeFailed(f"a test mesh did not build: {str(res.error or 'no mesh').strip()[:160]}")
        n_el = int(res.elements or 0) or _elements_of(res)
        logger.info("family probe: %s built %d cells in %.1f s", bid, n_el, float(res.seconds or 0))
        return n_el
    return build, done


def _elements_of(res: Any) -> int:
    try:
        facts = json.loads(Path(res.facts_path).read_text(encoding="utf-8"))
        return int(facts.get("elements") or 0)
    except Exception:  # noqa: BLE001
        return 0


def probe(session_id: str, scaled: Callable[[float], list[dict[str, Any]]], *, ratio: float, guess: float | None,
          engine: str | None, at: tuple[float, float] | None = None, levels: int = 3) -> list[tuple[float, float]]:
    """THE PROBE ON THE PART: two counts (scale, cells), or ProbeFailed with the plain reason. `levels`: how many
    levels the family has (version_service.ROLES), so the tests span them."""
    build, done = part_builder(session_id, engine)
    try:
        return run(build, scaled, ratio, guess, at, levels)
    finally:
        done()


__all__ = ["PROBE_CELLS", "ProbeFailed", "calibrated", "count", "exponent", "fit", "level_plan", "probe",
           "probe_scale", "run", "scale_for"]
