# Responsibility: RUN-18 - the cells a flow mesh is built to without asking, and the plain words for what a part needs.
# Owns: the one-job limit snappyHexMesh and cfMesh plan to (the user's typed count, else the build-without-asking size,
#       held to the largest machine), the rough time a count takes, and the "this part needs about N M cells" lines.
# Boundaries: plans nothing itself - the runners price the part (base, thin parts, gaps, layers) and hold their plans to
#             job_limit(); machines are picked by contracts/mesh_machine (RUN-9). FEA and the other flow engines keep
#             settings/policy.CELL_HARD_LIMIT.
"""WHAT A PART NEEDS, BUILT WITHOUT ASKING UP TO A SET SIZE (docs/RULES.md RUN-18).

The one-job cell limit was a fixed 8 M - the standard machine's size - and every plan was held to it: the 1.3 m
aircraft of 30 Nov needed about 12 M cells for its thin parts at 2 cells across with its layers standing, and was
built at 4.9 M with the thin parts at 0.7 across. Now the plan works out what the part needs and builds it up to
settings/policy.CELL_BUILD_WITHOUT_ASKING (20 M) with no question, on a machine that holds it (RUN-9 routes by
size). Past it the mesh is built to that size and the run says, in one line, what the part needs, roughly how long
that takes, what this run left short, and what to type. A cell count the user typed wins over all of it.
"""
from __future__ import annotations

import math
from contextlib import contextmanager
from contextvars import ContextVar

RULE = "RUN-18"
#: ROUGH meshing speed for the time said with a count: the aircraft of 30 Nov, 12.1 M cells in 2 h 19 (about 1,450
#: cells a second end to end on snappyHexMesh); the lab's 3-3.5 M-cell bodies took 25-35 minutes (1,700-2,300)
ROUGH_CELLS_PER_S = 1500.0


def build_without_asking() -> int:
    """settings/policy.CELL_BUILD_WITHOUT_ASKING: the cells a flow mesh is built to with no question."""
    import meshpipeline.settings.policy as polcfg
    return int(polcfg.CELL_BUILD_WITHOUT_ASKING)


def user_count(ask) -> int | None:
    """The cell count the user typed (their ceiling, else their target), or None."""
    if ask is None:
        return None
    want = getattr(ask, "ceiling", None)
    if want is None:
        want = getattr(ask, "target", None)
    return int(want) if want is not None else None


def job_limit(ask=None) -> int:
    """The most cells one flow job's plan may grow to (snappyHexMesh, cfMesh): the user's typed count (a floor alone
    raises ours), else build_without_asking() - held to what the largest machine carries, and to what fits this
    attempt's share of the run's time (time_fit, TIME-tmp1) while an attempt is planned inside fit_to_share."""
    from meshpipeline.contracts import mesh_machine as MM
    ours = build_without_asking()
    theirs = user_count(ask)
    if theirs is not None:
        lim = theirs
    else:
        lim = max(ours, int(getattr(ask, "floor", None) or 0)) if ask is not None else ours
    lim = int(min(int(lim), MM.ceiling_cells()))
    fit = time_fit()
    return lim if fit is None else min(lim, fit)


# -- TIME-tmp1: THE SHARE IS A DEADLINE THE PLAN FITS ------------------------------------------------------------------
#: the plan's cells at its engine's usual rate (contracts/work_limits.USUAL_FILL_RATES: the whole native run, the measure
#: and the exports in it) may fill all of what is left of the attempt's share: a plan is cut only when it really does
#: not fit - a stop on the share then still hands back the snapped mesh (the kept pass). Measured twice (4 Dec): at 0.8
#: of the share at the rough rate, the hull's snapped mesh was cut from 4.0 M to 2.76 M cells and used 10 of its 40
#: minutes; before any fit (fb8) it planned 13.8 M cells, 2.6 hours, inside a 39-minute share
FIT_SHARE = 1.0
#: a plan is never fitted under this many cells, whatever the share (a mesh at all comes first)
FIT_FLOOR_CELLS = 300_000
RULE_FIT = "TIME-tmp1"

_FIT_WS: ContextVar[str | None] = ContextVar("cell_need_fit_workspace", default=None)


@contextmanager
def fit_to_share(workspace):
    """Every plan made inside is held to what fits the attempt's share of the run's time (time_fit) - the attempt's
    deadline, told before it plans. Outside a flow run's clock nothing changes."""
    token = _FIT_WS.set(str(workspace) if workspace else None)
    try:
        yield
    finally:
        _FIT_WS.reset(token)


def time_fit() -> int | None:
    """The cells that fit what is left of the attempt's share now (FIT_SHARE of it at the attempt's engine's usual rate,
    contracts/run_clock.build_rate, on this machine), or None when no attempt is planned inside fit_to_share or no clock
    runs for it."""
    ws = _FIT_WS.get()
    if not ws:
        return None
    try:
        from meshpipeline.contracts import mesh_machine, run_clock
        cap = run_clock.share_cap(ws)
        if cap is None:
            return None
        per_cell = run_clock.planned_seconds(1_000_000, mesh_machine.read(ws),
                                             engine=run_clock.attempt_engine(ws)) / 1_000_000
    except Exception:  # noqa: BLE001 - a deadline not read leaves the plan as it was
        return None
    if per_cell <= 0:
        return None
    return int(max(FIT_FLOOR_CELLS, FIT_SHARE * float(cap) / per_cell))


def held_by_time(limit: float) -> bool:
    """The plan's limit is the one the run's time set (time_fit), not the size built without asking or the user's."""
    fit = time_fit()
    # (the limit IS the fit - job_limit took the smaller - never merely under it: a 4 M plan in a 6.4 M fit was read as
    # held by time, test of 4 Dec)
    return fit is not None and float(limit) >= fit - 1.0


#: the phrase every plan line held by the run's time carries
TIME_WORDS = "coarser than planned to fit this run's time"


#: the engines RUN-18 covers; the others keep the standard machine's CELL_HARD_LIMIT for now (snapgrid,
#: snappy_multiregion, netgen, vmtk, gmsh's fill guard - other routes and branches are moving there)
ENGINES = ("snappy", "cfmesh")


def engine_limit(engine: str, ask=None) -> int:
    """job_limit() for an engine RUN-18 covers, else the standard machine's CELL_HARD_LIMIT."""
    if str(engine or "").lower() in ENGINES:
        return job_limit(ask)
    import meshpipeline.settings.policy as polcfg
    return int(polcfg.CELL_HARD_LIMIT)


def hours(cells: float) -> float:
    return max(0.0, float(cells)) / ROUGH_CELLS_PER_S / 3600.0


def time_words(cells: float) -> str:
    """Roughly how long a mesh of `cells` takes, in plain words."""
    h = hours(cells)
    if h < 0.75:
        return f"roughly {max(5, int(round(h * 60 / 5.0)) * 5)} minutes"
    if h < 1.5:
        return "roughly an hour"
    return f"roughly {int(round(h))} hours"


def millions(cells: float) -> str:
    m = float(cells) / 1e6
    return f"{m:.2g} million" if m < 10 else f"{int(round(m))} million"


def need_words(cells: float) -> str:
    """'this part needs about 12 million cells' - said on every plan the rule sized."""
    return f"this part needs about {millions(cells)} cells for a good mesh"


def typed_example(cells: float) -> str:
    """The count to type for `cells`, rounded up to a whole million."""
    m = float(cells) / 1e6
    return f"{int(math.ceil(m))} million"


def over_words(need: float, built: float, *, theirs: bool, short: str) -> str:
    """RUN-18, past the size built without asking (or the user's own count): what the part needs and roughly how
    long, what this run was built to, what is short (`short`: e.g. "the thin parts (down to 1.4 mm) got about 1.2
    cells across, not the 2 we aim for"), and what to type. The product's rule: the next best, and told."""
    by_time = held_by_time(built)
    lim = (f"{millions(built)} cells, {TIME_WORDS}" if by_time else
           f"the {millions(built)} cells you set" if theirs else
           f"{millions(built)} cells, the size we build without asking")
    out = (f"A good mesh of this part needs about {millions(need)} cells ({time_words(need)}). This run was built to "
           f"{lim}")
    out += f": {short}." if short else "."
    if not by_time:
        out += f" To build it fully, type a cell count in your notes, for example {typed_example(need)}."
    return out


#: the plan's record beside the case (read into the quality record as `cell_need` at finalize)
FILE = "cell_need.json"


def write_need(workspace, *, base_cells: float, thin, limit: float, theirs: bool) -> str:
    """RUN-18: the plan's cell need beside the case - the base (CFDREQ-51) and the thin parts at their full rule
    (engines/thin_body) - and the plain line said with the plan: 'this part needs about N million cells for a good
    mesh' with the thin parts' line, or, when the plan was held under the need (past `limit`), over_words. With no thin
    plan (`thin` None) the need is the base alone, recorded for the delivery (RUN-19) and "" returned - no live line."""
    import json
    from pathlib import Path

    from meshpipeline.engines.thin_body import CELLS_ACROSS, across_words
    base = max(0.0, float(base_cells or 0.0))
    if thin is None:
        # RUN-19: every plan RUN-18 sized carries its need into the delivered record, thin parts or not
        if base > 0.0:
            over = base > float(limit) * (1.0 + 1e-6)
            try:
                (Path(workspace) / FILE).write_text(json.dumps({
                    "rule": RULE, "need": int(base), "limit": int(limit), "planned": int(min(base, float(limit))),
                    "held": over, "by_time": bool(over and held_by_time(limit)),
                    "words": (over_words(base, float(limit), theirs=theirs, short="") if over else need_words(base))}))
            except OSError:
                pass
        return ""
    need = base + float(thin.full_cells)
    held = bool(thin.held) or need > float(limit) * (1.0 + 1e-6)
    note = thin.note(base_cells=base, limit=limit)
    if held:
        thin_m = thin.thinnest_m()
        short = (f"the thin parts (down to about {thin_m * 1e3:.3g} mm thick) got "
                 f"{across_words(thin.across_at_thinnest() or 0.0)} the thinnest, not the {CELLS_ACROSS:.0f} we aim "
                 "for" if thin_m is not None else "")
        words = over_words(need, float(limit), theirs=theirs, short=short)
        live = words
    else:
        words = need_words(need)
        live = f"{words}; {note}" if note else words
    try:
        (Path(workspace) / FILE).write_text(json.dumps({
            "rule": RULE, "need": int(need), "limit": int(limit), "planned": int(base + float(thin.cells)),
            "held": held, "by_time": bool(held and held_by_time(limit)), "words": words}))
    except OSError:
        pass
    return live


def read_need(workspace) -> dict:
    """The plan's record (write_need), {} without one."""
    import json
    from pathlib import Path
    try:
        got = json.loads((Path(workspace) / FILE).read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


__all__ = ["FILE", "FIT_FLOOR_CELLS", "FIT_SHARE", "RULE_FIT", "TIME_WORDS", "read_need", "write_need", "ENGINES", "RULE",
           "ROUGH_CELLS_PER_S", "build_without_asking", "engine_limit", "fit_to_share", "held_by_time", "hours",
           "job_limit", "millions", "need_words", "over_words", "time_fit", "time_words", "typed_example", "user_count"]
