# Responsibility: AILOOP-5..7 - the AI-governed fix loop for a delivered shell mesh: worst region first, the model chooses a region tool, the tool redoes that area only, the edit is kept only if it measures AND looks better, else undone; repeat until clean, out of time or nothing improves; deliver the best mesh seen, with a record of what the AI did.
# Owns: the apply-and-judge checks (tool result, frozen edge, own on-CAD gap at element centres, validity, Nastran limits, feature lines, local and whole-mesh badness, the second look), the loop control, the per-region history handed to the next attempt, the run log in the decision-record form.
# Boundaries: never edits a mesher; reaches the region tools only through the ToolBox interface (default: engines/gmsh/shell_region_tools) and the model only through engines/shell_ai_decide (the visual reviewer route and its decision cache). Never raises for one bad region: every failure is an undo with a reason.
# Collaborates with: engines/shell_ai_find, engines/shell_ai_pictures, engines/shell_ai_decide, contracts/decision_record (the entry form and cite), engines/shell_quality (validity and Nastran limits).
"""AILOOP-5..7: THE FIX LOOP.

    result = await run(mesh, cad, geometry=<hash of the delivered files>, notes=<the user's words>,
                       settings=LoopSettings(budget_s=...), out_dir=<folder for pictures and the log>)
    result.mesh        the best mesh seen (the input when nothing was kept)
    result.log         every region, picture, decision, check, second look, keep or undo - and why

AILOOP-5 KEEP OR UNDO. An edit is kept only when all of these hold: the tool did its job; every node on the area's
edge is where it was (frozen_ok); the new elements' centres are on the mid-surface (measured here, not taken from the
tool); no element became invalid and none more is past Nastran's own limits; no feature line was laid inside the
redone area; the area's badness (the redone elements and the ring round them) went down and the whole mesh's did
too; and a second look by the vision model at before|after says better or the same. Anything else is undone, and
the next attempt on that area is told what was tried and why it was undone.

AILOOP-6 THE LOOP. Worst region first; the finder runs again after every kept edit (element ids change); an area
that was judged fine, or whose attempts are spent, is not offered again (by its signature, which does not depend
on element numbering). It stops when nothing is flagged, when the time budget is spent, or when a full pass kept
nothing. Every kept edit lowers the whole mesh's badness, so the loop cannot cycle.

AILOOP-9 THE PLAN. Before any local decision, one look at the whole part (three labelled views and the summary): the
big problems and the order to work on the areas; each local decision is given that plan.

AILOOP-10 SET ASIDE, SAID. An area the model calls a mid-surface defect is listed for the mid-surface stage and costs
no tool call; an area that needs a tool we lack is listed with the action wanted.

AILOOP-7 THE RECORD. One log per run: the summaries before and after, and per attempt the region, its pictures,
the decision (and whether the model, the record or the code made it), the tool's own words, every check with its
numbers, the second look, and keep or undo. The decisions are also written as decision-record entries (rule,
source ai-lever or rule, inputs, one plain sentence), and cited on the job's record when a job id is given.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from meshpipeline.engines import shell_ai_decide as D
from meshpipeline.engines import shell_ai_find as F
from meshpipeline.engines import shell_ai_pictures as P
from meshpipeline.engines.shell_mesh import ShellMesh

logger = logging.getLogger(__name__)

RULE_KEEP = "AILOOP-5"
RULE_LOOP = "AILOOP-6"
RULE_RECORD = "AILOOP-7"
RULE_PLAN = "AILOOP-9"
RULE_ASIDE = "AILOOP-10"
RULE_PRODUCT = "AILOOP-11"

#: AILOOP-11: why the loop stopped early (engines/shell_ai_fix.STOP_WORDS says each in plain words)
STOP_TIME = "time budget spent"
STOP_CALLS = "model call limit reached"
STOP_OUTAGE = "the AI could not answer"
STOP_ERROR = "stopped by an error"


class _OutOfTime(BaseException):
    """The loop's own time is spent (BaseException: no `except Exception` on the way swallows it)."""


class _Outage(BaseException):
    """A model round could not be answered (down, refused, no router) while settings.stop_on_outage."""


@dataclass
class LoopSettings:
    budget_s: float = 600.0          # wall-clock seconds the loop may spend (time left under the shell limit)
    max_attempts: int = 3            # attempts per area before it is set aside
    max_edits: int = 500             # kept edits at most (a guard; the badness falls with every one)
    max_regions: int = 12            # areas the finder ranks each time (exhausted ones are added on top)
    gap_mm: float = 0.05             # new element centres may sit this far off the mid-surface ...
    gap_share: float = 0.05          # ... or this share of the median element size, whichever is larger
    feature_deg: float = F.FEATURE_DEG   # a turn between neighbours above this inside the redone area is a crease
    second_look: bool = True         # ask the vision model before|after (off: the measures alone decide)
    overview: bool = True            # AILOOP-9: one look at the whole part first, for the plan and the order
    examples: bool = True            # show the model the reference sheets (labelled good and bad examples)
    stall_s: float = 60.0            # a tool call still running after this long, plus stall_per_element_s for each
    stall_per_element_s: float = 0.5  # element of its area, has stalled (a local redo takes about a second); 0: off
    keep_pictures: bool = True       # write the pictures next to the log
    max_calls: int = 0               # AILOOP-11: model calls at most (answers replayed from the record are free); 0: any
    stop_on_outage: bool = False     # AILOOP-11: a round the model could not answer stops the loop (the product);
    #                                  False: the code's own choice stands in for it (the lab)


# ------------------------------------------------------------------------------------------------ the hands
class ToolBox(Protocol):
    """What the loop needs from the region tools (engines/gmsh/shell_region_tools has exactly this)."""

    menu: dict

    def apply(self, mesh: ShellMesh, cad: Any, name: str, args: dict) -> Any: ...

    def region_from_elements(self, ids) -> Any: ...

    def region_from_box(self, mesh: ShellMesh, centre_xyz, u_dir, half_u_mm: float, half_v_mm: float) -> Any: ...


#: tool arguments the code sets and the model is not offered: `corners` (from four_sided_area)
HIDDEN_ARGS = ("corners",)

#: one line per tool and per choice-making argument: when a skilled person reaches for it (the tools' own words say
#: what it does; these say when)
USE_WHEN: dict[str, str] = {
    "remesh_rows": "a four-sided patch whose rows wander or hold triangles; opposite sides that differ by a few nodes "
                   "are fine (it lays all-quad 2:1 / 3:1 steps)",
    "strip_rows": "a narrow band between two feature lines (fillet, flange land, band round a hole) with triangles "
                  "or bent rows: the whole band as plain rows along its length, in one go",
    "remesh_free": "an area with no four sides and no strip shape, as the last resort",
    "set_hole_rings": "a hole whose quad rings are broken, missing or hold triangles",
    "split_region": "an area holding two things that each want their own treatment (two holes, a hole and a strip), "
                    "so each half is worked on next",
    "smooth": "rows that are right in count but wobbly or skewed",
}
ARG_USE_WHEN: dict[str, str] = {
    "may_resplit_side": "when the side counts do not match and that is what forces the triangles or knots: name the "
                        "side whose count may change (a point on it, or \"long\"); the change goes to the one row "
                        "beyond it",
    "cross_features": "true for a spot on a junction (the area spans faces across a kept line): the tool redoes it "
                      "face part by face part and keeps the line as a mesh line, so both sides are fixed together",
}


def menu_of(tools: dict) -> dict:
    """The model's menu from REGION_TOOLS: no runner, no code-set argument, and a line on when each is used."""
    out = {}
    for k, v in tools.items():
        spec = {kk: vv for kk, vv in v.items() if kk != "run"}
        if k in USE_WHEN:
            spec["use_when"] = USE_WHEN[k]
        if isinstance(spec.get("args"), dict):
            spec["args"] = {a: ({**x, "use_when": ARG_USE_WHEN[a]} if a in ARG_USE_WHEN and isinstance(x, dict)
                                else x)
                            for a, x in spec["args"].items() if a not in HIDDEN_ARGS}
        out[k] = spec
    return out


class RegionToolBox:
    """The real hands: engines/gmsh/shell_region_tools."""

    def __init__(self) -> None:
        from meshpipeline.engines.gmsh import shell_region_tools as RT
        self._rt = RT
        self.menu = menu_of(RT.REGION_TOOLS)

    def four_sided(self, mesh, cad, ids):
        """(region, corners, note) of the clean four-sided area the tools helper finds round `ids`; (None, None,
        reason) when there is none."""
        fn = getattr(self._rt, "four_sided_area", None)
        if fn is None:
            return None, None, "no four-sided-area helper"
        try:
            got = fn(mesh, cad, pick=self._rt.region_from_elements(ids))
        except Exception as exc:  # noqa: BLE001
            return None, None, f"the four-sided-area helper raised {type(exc).__name__}"
        if isinstance(got, str):
            return None, None, got
        region, corners = got
        return region, list(corners), str(getattr(got, "left_out", "") or "")

    def apply(self, mesh, cad, name, args):
        return self._rt.apply_tool(mesh, cad, name, args)

    def region_from_elements(self, ids):
        return self._rt.region_from_elements(ids)

    def region_from_box(self, mesh, centre_xyz, u_dir, half_u_mm, half_v_mm):
        return self._rt.region_from_box(mesh, centre_xyz, u_dir, half_u_mm, half_v_mm)


@dataclass
class Stalled:
    seconds: float


def _child(conn, tb, mesh, cad, name, args) -> None:
    import os
    try:
        os.setpgid(0, 0)            # its own process group: a stop takes the tool's own children (gmsh) with it
    except OSError:
        pass
    try:
        conn.send(tb.apply(mesh, cad, name, args))
    except BaseException as exc:  # noqa: BLE001 - whatever happens, the parent hears of it
        try:
            conn.send(exc)
        except Exception:  # noqa: BLE001
            pass
    finally:
        conn.close()


def guarded_apply(tb, mesh, cad, name: str, args: dict, limit_s: float):
    """The tool call, in a forked child when `limit_s` > 0: its result, or Stalled when it gives no answer within
    `limit_s` (the child and anything it started are stopped). One stalled tool never stalls the loop. Without fork,
    a plain call. The child is not a daemon: the tools run their own timed children."""
    import multiprocessing as mp
    import os
    if limit_s <= 0 or not hasattr(os, "fork"):
        return tb.apply(mesh, cad, name, args)
    ctx = mp.get_context("fork")
    rx, tx = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(tx, tb, mesh, cad, name, args), daemon=False)
    proc.start()
    tx.close()
    stalled = False
    try:
        if not rx.poll(limit_s):
            stalled = True
            return Stalled(limit_s)
        got = rx.recv()
    except EOFError:
        got = RuntimeError("the tool's process ended with no answer")
    finally:
        if not stalled:
            proc.join(timeout=5)
        if proc.is_alive():
            import signal
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.join(timeout=5)
        rx.close()
    if isinstance(got, BaseException):
        raise got
    return got


def _ids(region) -> list[int]:
    els = getattr(region, "elements", region)
    return sorted(int(e) for e in els)


# ------------------------------------------------------------------------------------------------ measures
def _ring(mesh: ShellMesh, elements) -> list[int]:
    conn = F.conn_of(mesh)
    node_el = F._node_elems(conn, len(mesh.xyz))
    got = {int(e) for e in elements}
    return sorted(got | {f for e in got for v in conn[e] for f in node_el[v]})


def _gap(cad, mesh: ShellMesh, elements) -> float | None:
    """Largest distance of the elements' centres to the mid-surface (mm); None without a mid-surface."""
    if cad is None or not hasattr(cad, "project") or not len(elements):
        return None
    conn = F.conn_of(mesh)
    X = np.asarray(mesh.xyz, dtype=float)
    C = np.asarray([X[conn[e]].mean(axis=0) for e in elements])
    try:
        return float(np.max(np.linalg.norm(np.asarray(cad.project(C)) - C, axis=1)))
    except Exception:  # noqa: BLE001
        logger.warning("shell AI loop: the on-CAD gap could not be measured", exc_info=True)
        return None


def _crease(mesh: ShellMesh, elements) -> float:
    """The sharpest turn (degrees) between two neighbouring elements both inside `elements`."""
    conn = F.conn_of(mesh)
    _C, N, _A = F.element_geometry(mesh, conn)
    inside = {int(e) for e in elements}
    worst = 0.0
    for es in F._edges([conn[e] if e in inside else [] for e in range(len(conn))]).values():
        if len(es) == 2:
            c = float(np.clip(abs(float(N[es[0]] @ N[es[1]])), 0.0, 1.0))
            worst = max(worst, math.degrees(math.acos(c)))
    return worst


def _validity(mesh: ShellMesh) -> tuple[int, int]:
    """(invalid elements, elements past Nastran's own limits) - shell_quality's own counts."""
    from meshpipeline.engines import shell_quality as SQ
    m = SQ.measure(mesh)
    return int(m.get("invalid", 0)), int(sum((m.get("nastran_past") or {}).values()))


def free_edges(mesh: ShellMesh) -> int:
    """Edges of one element only: the part's open edges (outer edges and holes' rims) - and any tear."""
    conn = F.conn_of(mesh)
    return int(sum(1 for es in F._edges(conn).values() if len(es) == 1))


def hard_checks(mesh: ShellMesh) -> tuple[int, int, int]:
    """AILOOP-11: what the shell route holds every delivered mesh to - (invalid elements, elements past Nastran's own
    limits, open edges)."""
    inv, past = _validity(mesh)
    return inv, past, free_edges(mesh)


def _figures(f: F.Findings, mesh: ShellMesh, elements) -> dict:
    els = list(elements)
    nq = len(mesh.quads)
    conn = F.conn_of(mesh)
    nodes = {v for e in els for v in conn[e]}
    return {"elements": len(els), "triangles": sum(1 for e in els if e >= nq),
            "knot_nodes": int(sum(1 for v in nodes if f.irregular[v])),
            "badness": round(float(f.badness[els].sum()), 4)}


@dataclass
class Checks:
    ok: bool
    why: str
    numbers: dict = field(default_factory=dict)


def check_edit(*, old: ShellMesh, new: ShellMesh, cad, res, f_old: F.Findings, f_new: F.Findings,
               area_old: list[int], settings: LoopSettings, median_size: float,
               validity_old: tuple[int, int]) -> Checks:
    """AILOOP-5, the measured half: everything but the second look."""
    if not getattr(res, "ok", False):
        return Checks(False, "the tool did not act: " + str(getattr(res, "note", "")))
    if not getattr(res, "frozen_ok", True):
        return Checks(False, "the tool moved a node on the area's edge")
    touched = sorted(int(e) for e in (getattr(res, "touched", None) or []))
    if not touched:
        return Checks(False, "the tool reported no element made or moved")
    ring_new = _ring(new, touched)
    nums: dict = {}
    limit = max(settings.gap_mm, settings.gap_share * median_size)
    g_old = _gap(cad, old, area_old)
    g_new = _gap(cad, new, touched)
    nums.update(gap_before_mm=None if g_old is None else round(g_old, 4),
                gap_after_mm=None if g_new is None else round(g_new, 4), gap_limit_mm=round(limit, 4))
    if g_new is not None and g_new > max(limit, 1.25 * (g_old or 0.0)):
        return Checks(False, f"new elements sit {g_new:.3f} mm off the mid-surface (limit "
                             f"{max(limit, 1.25 * (g_old or 0.0)):.3f} mm)", nums)
    inv_old, past_old = validity_old
    inv_new, past_new = _validity(new)
    nums.update(invalid_before=inv_old, invalid_after=inv_new, nastran_past_before=past_old,
                nastran_past_after=past_new)
    if inv_new > inv_old:
        return Checks(False, f"{inv_new - inv_old} elements became invalid", nums)
    if past_new > past_old:
        return Checks(False, f"{past_new - past_old} more elements past Nastran's own limits", nums)
    # AILOOP-11: the part's open edges (its holes' rims, its outer edges) are the same in number: an edit never
    # closes a hole or tears the mesh
    fe_old, fe_new = free_edges(old), free_edges(new)
    nums.update(free_edges_before=fe_old, free_edges_after=fe_new)
    if fe_new != fe_old:
        return Checks(False, f"the open edges changed ({fe_old} -> {fe_new}): a hole closed or the mesh tore", nums)
    cr_old, cr_new = _crease(old, area_old), _crease(new, ring_new)
    nums.update(crease_before_deg=round(cr_old, 2), crease_after_deg=round(cr_new, 2))
    if cr_new > max(settings.feature_deg, cr_old + 5.0):
        return Checks(False, f"the redone area folds across a feature line ({cr_new:.0f} degrees between "
                             "neighbours)", nums)
    before = _figures(f_old, old, _ring(old, area_old))
    after = _figures(f_new, new, ring_new)
    nums.update(area_before=before, area_after=after,
                whole_before=f_old.summary["badness_total"], whole_after=f_new.summary["badness_total"])
    if not after["badness"] < before["badness"] - 1e-6:
        return Checks(False, f"the area did not measure better (badness {before['badness']} -> "
                             f"{after['badness']})", nums)
    if not f_new.summary["badness_total"] < f_old.summary["badness_total"] - 1e-6:
        return Checks(False, f"the whole mesh did not measure better (badness {f_old.summary['badness_total']} "
                             f"-> {f_new.summary['badness_total']})", nums)
    return Checks(True, "measures better", nums)


# ------------------------------------------------------------------------------------------------ the run
@dataclass
class LoopResult:
    mesh: ShellMesh
    log: dict
    kept: int
    stop: str
    usage: D.Usage


def _write(path: Path | None, data: bytes) -> str:
    if path is None or not data:
        return ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def _entry(*, rule: str, decided: str, value: Any, inputs: dict, source: str, words: str) -> dict:
    from meshpipeline.contracts import decision_record as DR
    return DR.Entry(stage="shell_ai_loop", decided=decided, value=value, rule=rule, inputs=inputs,
                    source=source, words=words).as_dict()


def _tool_args(dec: D.Decision, toolbox: ToolBox, region_obj, holes: list) -> dict:
    spec = (toolbox.menu.get(dec.tool) or {}).get("args") or {}
    args = {k: v for k, v in dec.args.items() if k != "hole"}
    if "region" in spec:
        args["region"] = region_obj
    if "hole" in spec:
        lab = dec.args.get("hole")
        h = next((x for x in holes if x.label == lab), None)
        if h is not None:
            args["hole"] = list(h.nodes)
    if dec.tool == "split_region" and ("p0_xyz" not in args or "p1_xyz" not in args):
        args.pop("p0_xyz", None)
        args.pop("p1_xyz", None)
    return args


def _area(mesh: ShellMesh, f: F.Findings, region: F.Region, dec: D.Decision, toolbox: ToolBox
          ) -> tuple[list[int], str]:
    """The elements to redo: the flagged area, or the model's box kept on the area's own patch."""
    if not dec.box:
        return list(region.elements), ""
    try:
        b = dec.box
        got = _ids(toolbox.region_from_box(mesh, b["centre_xyz"], b["u_dir"], b["half_u_mm"], b["half_v_mm"]))
    except Exception:  # noqa: BLE001
        return list(region.elements), "the box could not be laid on the surface; the flagged area was used"
    if f.patch is not None and region.patch >= 0:
        on = [e for e in got if int(f.patch[e]) == region.patch]
        if len(on) < len(got):
            note = f"the box was trimmed to the area's own face ({len(got) - len(on)} elements across a face edge)"
            got = on
        else:
            note = ""
    else:
        note = ""
    if not got:
        return list(region.elements), "the box held no element on the area's face; the flagged area was used"
    return got, note


async def run(mesh: ShellMesh, cad, *, geometry: str, notes: str = "", settings: LoopSettings | None = None,
              toolbox: ToolBox | None = None, call: D.Call | None = None, job_id: str = "", user_id: str = "",
              out_dir: str | Path | None = None, cad_display: P.CadDisplay | None = None,
              clock: Callable[[], float] = time.monotonic, labels_of: Callable[[ShellMesh], list[str]] | None = None,
              tell: Callable[[str], None] | None = None) -> LoopResult:
    """AILOOP-6: the loop. Never raises for a region; returns the best mesh seen and the record. AILOOP-11: inside
    its time (settings.budget_s, every model round and tool call bounded by what is left) and its model calls
    (settings.max_calls); with settings.stop_on_outage a round the model could not answer stops it; any error stops
    it - each time with the mesh as it stood after the last kept edit. `tell`: the run's live line, one plain line
    per area ("Area 4 of 12: rings round a hole")."""
    s = settings or LoopSettings()
    tb = toolbox or RegionToolBox()
    out = Path(out_dir) if out_dir else None
    usage = D.Usage()
    t0 = clock()

    done: dict[str, str] = {}                 # signature -> why it is not offered again

    def find(m: ShellMesh) -> F.Findings:
        # areas set aside are ranked too, so they never hide the next ones
        return F.find(m, cad=cad, max_regions=s.max_regions + len(done),
                      labels=labels_of(m) if labels_of else None)

    disp = cad_display if cad_display is not None else P.cad_display(cad)
    f = find(mesh)
    first_summary = dict(f.summary)
    validity = _validity(mesh)
    best = (f.summary["badness_total"], mesh)
    history: dict[str, list[dict]] = {}
    events: list[dict] = []
    entries: list[dict] = []
    kept = 0
    stop = ""
    n_attempt = 0
    send_back: list[dict] = []                # AILOOP-10: model defects, for the mid-surface stage
    wanted: list[dict] = []                   # AILOOP-10: actions the model wanted and no tool can do
    plan = D.Plan([], [], "", "off")
    order: dict[str, int] = {}

    def _extra() -> dict:
        return {"plan": plan.as_dict(), "send_back": send_back, "wanted_tools": wanted}

    # AILOOP-11: the budgets, and a word on the run's live line
    def time_left() -> float:
        return s.budget_s - (clock() - t0)

    def calls_left() -> float:
        return math.inf if s.max_calls <= 0 else s.max_calls - (usage.asked + usage.failed)

    async def asked(coro):
        """A model round inside the time left; past it the loop stops (the round is cancelled)."""
        left = time_left()
        if left <= 0:
            coro.close()
            raise _OutOfTime
        failed = usage.failed
        try:
            got = await asyncio.wait_for(coro, timeout=left)
        except TimeoutError:
            raise _OutOfTime from None
        if s.stop_on_outage and usage.failed > failed:
            raise _Outage
        return got

    def say(words: str) -> None:
        if tell is not None:
            try:
                tell(words)
            except Exception:  # noqa: BLE001 - a line not said
                pass

    seen: list[str] = []                      # the areas looked at, in order (for "Area k of n")
    say(f"Looking at {len(f.regions)} area{'' if len(f.regions) == 1 else 's'}" if f.regions
        else "Nothing needs tidying")
    try:
        if s.overview and f.regions and calls_left() >= 1:
            views = P.overview_pictures(mesh, f)
            for k, v in enumerate(views):
                _write(out / f"overview_{k + 1}.png" if (out and s.keep_pictures) else None, v)
            plan = await asked(D.plan(views=views, summary_words=F.summary_words(f.summary), regions=f.regions,
                                      holes=f.holes, notes=notes, geometry=geometry, menu=tb.menu, usage=usage,
                                      job_id=job_id, user_id=user_id, call=call))
            by_label = {r.label: r.signature for r in f.regions}
            order = {by_label[lab]: i for i, lab in enumerate(plan.order) if lab in by_label}
            entries.append(_entry(rule=RULE_PLAN, decided="plan", value=plan.order, source=_src_of(plan.source),
                                  inputs={"problems": plan.problems}, words=f"The plan for the part: {plan.summary}"))
        plan_words = plan.words()

        while True:
            if time_left() <= 0:
                stop = STOP_TIME
                break
            if calls_left() < (2 if s.second_look else 1):
                stop = STOP_CALLS
                break
            if kept >= s.max_edits:
                stop = f"{s.max_edits} edits kept (the guard)"
                break
            if not f.regions:
                stop = "nothing is flagged"
                break
            cands = [r for r in f.regions if r.signature not in done]
            if not cands:
                stop = "every flagged area was tried; nothing more could be kept"
                break
            # the plan's order first (areas it named, as long as they are still there), then worst first
            region = min(cands, key=lambda r: (order.get(r.signature, len(order)), -r.score))
            sig = region.signature
            hist = history.setdefault(sig, [])
            median = float(np.median(np.sqrt(np.maximum(F.element_geometry(mesh, F.conn_of(mesh))[2], 1e-300))))
            pics = P.region_pictures(mesh, region, cad=disp, knots=np.flatnonzero(f.irregular), label=region.label)
            rdir = out / "regions" / f"{len(events):03d}_{region.label}_{sig[:8]}" if (out and s.keep_pictures) else None
            ev: dict = {"n": len(events) + 1, "region": region.label, "signature": sig, "score": region.score,
                        "facts": region.facts, "attempt": len(hist) + 1,
                        "pictures": {"close": _write(rdir / "close.png" if rdir else None, pics.close),
                                     "where": _write(rdir / "where.png" if rdir else None, pics.context)}}
            n_attempt += 1
            dec = await asked(D.decide(region=region, summary_words=F.summary_words(f.summary), holes=f.holes,
                                       notes=notes, history=hist, close_png=pics.close, context_png=pics.context,
                                       menu=tb.menu, geometry=geometry, usage=usage, job_id=job_id, user_id=user_id,
                                       call=call, plan=plan_words, examples=s.examples))
            ev["decision"] = dec.as_dict()
            if sig not in seen:
                seen.append(sig)
            if dec.verdict == "fix":
                from meshpipeline.engines.shell_ai_fix import progress_area
                n_all = len(set(seen) | {r.signature for r in f.regions if r.signature not in done})
                say(progress_area(seen.index(sig) + 1, n_all, dec.tool, len(hist) + 1, s.max_attempts,
                                  hist[-1]["why"] if hist else ""))
            src = D.RULE_DECIDE
            if dec.verdict in ("model_defect", "need_tool"):
                item = {"region": region.label, "signature": sig, "kind": region.kind, "faces": region.faces,
                        "centre_mm": [round(x, 2) for x in region.centre], "reason": dec.reason, "source": dec.source}
                if dec.verdict == "model_defect":
                    send_back.append({**item, "defect": dec.defect})
                    done[sig] = "a mid-surface defect, sent back"
                    ev.update(outcome="sent back to the mid-surface stage", why=dec.defect or dec.reason)
                    words = f"Area {region.label} is a mid-surface defect, sent back: {dec.defect or dec.reason}"
                else:
                    wanted.append({**item, "wanted": dec.wanted})
                    done[sig] = "needs a tool we lack"
                    ev.update(outcome="needs a tool we lack", why=dec.wanted)
                    words = f"Area {region.label} needs a tool we lack: {dec.wanted}"
                events.append(ev)
                entries.append(_entry(rule=RULE_ASIDE, decided="region", value=dec.verdict, source=_src(dec),
                                      inputs={"region": sig, "facts": region.facts}, words=words))
                continue
            if dec.verdict == "ok":
                done[sig] = "judged fine as it is"
                ev.update(outcome="left as it is", why=dec.reason)
                events.append(ev)
                entries.append(_entry(rule=src, decided="region", value="ok", source=_src(dec),
                                      inputs={"region": sig, "facts": region.facts},
                                      words=f"Area {region.label} was left as it is: {dec.reason}"))
                continue
            area, area_note = _area(mesh, f, region, dec, tb)
            if area_note:
                ev["area_note"] = area_note
            region_obj = tb.region_from_elements(area)
            extra_args: dict = {}
            if dec.tool == "remesh_rows" and hasattr(tb, "four_sided") and not dec.args.get("cross_features"):
                # rows need a clean four-sided area: the tools helper finds it round the chosen one, with its corners
                fs_region, corners, fs_note = tb.four_sided(mesh, cad, area)
                if fs_region is not None:
                    region_obj, extra_args = fs_region, {"corners": corners}
                    area = _ids(fs_region)
                    ev["four_sided"] = {"elements": len(area), "note": fs_note}
                else:
                    ev["four_sided"] = {"none": fs_note}
            try:
                limit = (s.stall_s + s.stall_per_element_s * len(area)) if s.stall_s > 0 else 0.0
                if limit > 0:
                    # AILOOP-11: a tool call never runs past the loop's own time
                    if time_left() <= 1.0:
                        raise _OutOfTime
                    limit = min(limit, time_left())
                res = guarded_apply(tb, mesh, cad, dec.tool, {**_tool_args(dec, tb, region_obj, f.holes), **extra_args},
                                    limit)
                if isinstance(res, Stalled):
                    ev["stalled"] = {"seconds": round(limit, 1), "elements": area}
                    logger.warning("shell AI loop: %s stalled on area %s (%d elements, over %.0f s)", dec.tool,
                                   region.label, len(area), limit)
                    res = type("R", (), {"ok": False, "note": f"the tool stalled (no answer after {limit:.0f} s on "
                                                              f"{len(area)} elements) and was stopped"})()
            except Exception as exc:  # noqa: BLE001 - the hands never raise by contract; a broken one is an undo
                res = None
                ev["tool"] = {"ok": False, "note": f"the tool raised {type(exc).__name__}"}
            if res is not None:
                ev["tool"] = {"name": dec.tool, "ok": bool(getattr(res, "ok", False)), "note": str(getattr(res, "note", "")),
                              "frozen_ok": bool(getattr(res, "frozen_ok", True)),
                              "on_cad_gap_mm": getattr(res, "on_cad_gap_mm", None),
                              "before": getattr(res, "before", {}), "after": getattr(res, "after", {})}
            # split_region changes nothing: its halves are worked on next, as areas of their own
            if res is not None and dec.tool == "split_region" and getattr(res, "ok", False):
                halves = [h for h in (getattr(res, "regions", None) or []) if _ids(h)]
                done[sig] = "split in two"
                ev.update(outcome="split", why=dec.reason, halves=[len(_ids(h)) for h in halves])
                events.append(ev)
                entries.append(_entry(rule=src, decided="region", value="split", source=_src(dec),
                                      inputs={"region": sig}, words=f"Area {region.label} was split in two: {dec.reason}"))
                f = _with_halves(mesh, f, region, halves)
                continue
            new = getattr(res, "mesh", mesh) if res is not None else mesh
            f_new = find(new) if (res is not None and getattr(res, "ok", False)) else f
            checks = (check_edit(old=mesh, new=new, cad=cad, res=res, f_old=f, f_new=f_new, area_old=area,
                                 settings=s, median_size=median, validity_old=validity)
                      if res is not None else Checks(False, ev["tool"]["note"]))
            ev["checks"] = {"ok": checks.ok, "why": checks.why, **checks.numbers}
            verdict = None
            if checks.ok and s.second_look:
                touched = sorted(int(e) for e in res.touched)
                ba = P.before_after(mesh, new, pics.camera, before_tint=area, after_tint=touched, cad=disp,
                                    knots_before=np.flatnonzero(f.irregular), knots_after=np.flatnonzero(f_new.irregular))
                ev["pictures"]["before_after"] = _write(rdir / f"a{len(hist) + 1}_before_after.png" if rdir else None, ba)
                # (AILOOP-11: a second look that could not be had stops the product's loop with this edit undone)
                verdict = await asked(D.judge(before_after_png=ba, figures_before=checks.numbers.get("area_before", {}),
                                              figures_after=checks.numbers.get("area_after", {}), notes=notes,
                                              region_sig=sig, geometry=geometry, menu=tb.menu, usage=usage,
                                              tool=dec.tool, job_id=job_id, user_id=user_id, call=call,
                                              examples=s.examples))
                ev["second_look"] = {"verdict": verdict.verdict, "reason": verdict.reason, "source": verdict.source}
            # a second look that could not be had (the model is down) leaves the decision to the measures: one
            # outage never stops the loop, and the record says the look was missing
            keep = checks.ok and (verdict is None or verdict.verdict in ("better", "same") or verdict.source == "failed")
            if keep:
                mesh, f = new, f_new
                validity = _validity(mesh)
                kept += 1
                look = ("" if verdict is None else "; no second look could be had" if verdict.source == "failed"
                        else f"; looks {verdict.verdict}: {verdict.reason}")
                ev.update(outcome="kept", why=checks.why + look)
                if f.summary["badness_total"] < best[0]:
                    best = (f.summary["badness_total"], mesh)
                # a kept edit makes a new mesh: areas set aside stay aside (same signature), the rest is offered again
            else:
                why = checks.why if not checks.ok else f"it looked {verdict.verdict if verdict else 'worse'}: " \
                                                       f"{verdict.reason if verdict else ''}"
                hist.append({"tool": dec.tool, "args": dec.args, "box": dec.box, "why": why})
                ev.update(outcome="undone", why=why)
                if len(hist) >= s.max_attempts:
                    done[sig] = f"{s.max_attempts} attempts undone"
            events.append(ev)
            entries.append(_entry(rule=RULE_KEEP, decided="region_edit", value=ev["outcome"], source=_src(dec),
                                  inputs={"region": sig, "tool": dec.tool, "args": dec.args, "box": dec.box,
                                          "checks": ev.get("checks"), "second_look": ev.get("second_look")},
                                  words=f"Area {region.label}: {dec.tool} {ev['outcome']} - {ev['why']}"))
            if out is not None:
                _save_log(out, _log(first_summary, f, events, entries, usage, kept, "running", s, clock() - t0,
                                    _extra()))

    except _OutOfTime:
        stop = STOP_TIME
    except _Outage:
        stop = STOP_OUTAGE
    except Exception as exc:  # noqa: BLE001 - AILOOP-11: the mesh as it stands, never a lost run
        logger.warning("shell AI loop: stopped by an error (%s: %s)", type(exc).__name__, str(exc)[:300])
        stop = STOP_ERROR

    final = best[1]
    try:
        f_final = f if final is mesh else find(final)
    except Exception:  # noqa: BLE001 - the record then shows the last findings made
        f_final = f
    log = _log(first_summary, f_final, events, entries, usage, kept, stop, s, clock() - t0, _extra())
    entries.append(_entry(rule=RULE_LOOP, decided="loop_end", value=stop, source="rule",
                          inputs={"kept": kept, "attempts": n_attempt, "before": first_summary,
                                  "after": f_final.summary},
                          words=f"The AI fix loop kept {kept} edits in {n_attempt} attempts and stopped: {stop}."))
    log["decisions"] = entries
    if job_id:
        _cite(job_id, entries)
    if out is not None:
        _save_log(out, log)
    return LoopResult(mesh=final, log=log, kept=kept, stop=stop, usage=usage)


def _src(dec: D.Decision) -> str:
    return _src_of(dec.source)


def _src_of(source: str) -> str:
    return "ai-lever" if source in ("model", "record") else "rule"


def _with_halves(mesh: ShellMesh, f: F.Findings, region: F.Region, halves: list) -> F.Findings:
    """The findings with `region` replaced by its halves (each framed and signed like any region), first."""
    X = np.asarray(mesh.xyz, dtype=float)
    conn = F.conn_of(mesh)
    C, N, A = F.element_geometry(mesh, conn)
    new = []
    for k, h in enumerate(halves):
        els = _ids(h)
        nodes = {v for e in els for v in conn[e]}
        centre, n, u, hu, hv = F.frame(X, C, N, A, els, nodes)
        four, sides = F._region_edge(mesh, els)
        new.append(F.Region(label=f"{region.label}{'ab'[k] if k < 2 else k}", elements=tuple(els),
                            core=tuple(e for e in region.core if e in set(els)) or tuple(els),
                            score=round(float(f.badness[els].sum()), 6), centre=tuple(map(float, centre)),
                            normal=tuple(map(float, n)), u_dir=tuple(map(float, u)), half_u_mm=float(hu),
                            half_v_mm=float(hv), measures=dict(region.measures),
                            facts=[f"One half of area {region.label}, split by the model.", *region.facts[1:]],
                            holes=list(region.holes), four_sided=four, sides=sides,
                            signature=F.signature(X, conn, els), patch=region.patch))
    rest = [r for r in f.regions if r.signature != region.signature]
    return F.Findings(regions=new + rest, holes=f.holes, bends=f.bends, summary=f.summary, badness=f.badness,
                      irregular=f.irregular, patch=f.patch)


def _log(first: dict, f: F.Findings, events: list, entries: list, usage: D.Usage, kept: int, stop: str,
         s: LoopSettings, secs: float, extra: dict) -> dict:
    return {"rule": RULE_RECORD, "before": first, "after": f.summary,
            "before_words": F.summary_words(first), "after_words": F.summary_words(f.summary),
            "kept": kept, "stop": stop, "seconds": round(secs, 1), "settings": dict(s.__dict__),
            "model": usage.as_dict(), **extra, "events": events, "decisions": list(entries)}


def _save_log(out: Path, log: dict) -> None:
    try:
        out.mkdir(parents=True, exist_ok=True)
        (out / "ai_loop_log.json").write_text(json.dumps(log, indent=1, default=str))
    except OSError:
        logger.warning("shell AI loop: the log could not be written", exc_info=True)


def _cite(job_id: str, entries: list[dict]) -> None:
    from meshpipeline.contracts import decision_record as DR
    for e in entries:
        DR.cite(job_id, stage=e["stage"], decided=e["decided"], value=e["value"], rule=e["rule"],
                inputs=e["inputs"], source=e["source"], words=e["words"])


# ------------------------------------------------------------------------------------------------ the hook
#: AILOOP-8 / AILOOP-11: THE HOOK POINT. engines/shell_run.run calls after_mesh() on the finished shell, before any
#: file is written. On only with SHELL_AI_FIX=on (engines/shell_ai_settings); off, it returns the mesh untouched and
#: does nothing else. HOOK_ON: a test's override (None: the setting decides).
HOOK_ON: bool | None = None
RULE_HOOK = "AILOOP-8"
#: what the user reads when the loop could not run at all
NOT_RUN_WORDS = {
    "reach": "The mesh was not tidied: the AI could not be reached, so it is as first made.",
    "time": "The mesh was not tidied: no time was left for it, so it is as first made.",
    "error": "The mesh was not tidied: something went wrong, so it is as first made.",
}
UNDONE_WORDS = "Its changes were not kept: the tidied mesh did not pass every check, so the mesh is as first made."


def hook_on() -> bool:
    if HOOK_ON is not None:
        return bool(HOOK_ON)
    from meshpipeline.engines import shell_ai_settings as S
    return S.enabled()


def model_ready() -> str:
    """"" when a round of the loop's model route can be asked from this process, else why not (for the record)."""
    from meshpipeline.engines import shell_ai_fix as SAF
    if SAF.NOT_INSTALLED[0]:
        return SAF.NOT_INSTALLED[0]
    from meshpipeline.contracts import model_inference as mi
    if not mi.router_installed():
        return "no model router in this process"
    import meshpipeline.settings.providers as provcfg
    from meshpipeline.engines import shell_ai_settings as S
    prov = S.SHELL_FIXER_ROUTE.primary.provider
    env = provcfg.LLM_PROVIDER_KEY_ENV.get(prov)
    if env and not getattr(provcfg, env, ""):
        return f"no key for the {prov} provider"
    return ""


def refresh_quality(applied: dict | None, mesh: ShellMesh, requirements: dict | None) -> None:
    """AILOOP-11: the run's quality record measured again on the tidied mesh (its figures, validity, per-face rows and
    the user's asks), so the result never reads the mesh before the tidy. Never raises."""
    if not isinstance(applied, dict):
        return
    from meshpipeline.engines import shell_quality as SQ
    from meshpipeline.engines import shell_requirements as SR
    q = applied.setdefault("quality", {})
    lim = None
    try:
        lim = SR.limits_in_force(requirements)
        q.update(SQ.measure(mesh, aims=bool(lim.aims)))
        q["ai_tidied"] = True
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the quality record was not measured again (%s)", type(exc).__name__)
    try:
        if "per_face" in q:
            sizing = applied.get("sizing") or {}
            q["per_face"] = SQ.per_face(mesh, sizing.get("low_mm"), sizing.get("high_mm"),
                                        aims=lim.aims if lim is not None else ())
        q.pop("face_trias", None)          # (by sewn face; the tidied elements carry no sewn face)
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the per-face rows were not measured again (%s)", type(exc).__name__)
    try:
        asked = SR.report(mesh, requirements, applied.get("sizing"), places=applied.get("places"))
        if asked is not None:
            applied["requirements"] = asked
    except Exception as exc:  # noqa: BLE001
        logger.warning("shell AI loop: the asks were not checked again (%s)", type(exc).__name__)


def after_mesh(mesh: ShellMesh, out: Path, requirements: dict | None, rec: dict, *, owner: str = "",
               job_id: str = "", notes: str = "", applied: dict | None = None) -> ShellMesh:
    """AILOOP-8 / AILOOP-11: the AI fix loop on a finished shell mesh, when SHELL_AI_FIX is on. Never raises and never
    costs the run: with no model, no time, or on any failure the mesh comes back as it stood after the last kept edit
    (as made when none was), and the run record says so under "ai_loop" (its "words": one or two plain lines for the
    result). The tidied mesh must pass the route's hard checks (hard_checks: no more invalid elements, none more past
    Nastran's own limits, the same open edges) or it is not delivered. The job and its owner come from the worker's
    hand-over (engines/shell_ai_fix) when not given, so the decision cache keeps and replays every round."""
    if not hook_on():
        return mesh
    from meshpipeline.engines import shell_ai_fix as SAF
    from meshpipeline.engines import shell_ai_settings as S
    from meshpipeline.engines import shell_progress as PROG
    ws = Path(out).parent
    trias_before = int(len(mesh.trias))
    if not SAF.ENTERED[0]:
        # a shell made inside a run not started for the loop (the mixed route, the bodies): left as made, unsaid
        rec["ai_loop"] = {"ran": False, "why": "this run was not started for the AI fix"}
        return mesh
    try:
        why = model_ready()
        if why:
            logger.warning("shell AI loop: not run (%s)", why)
            rec["ai_loop"] = {"ran": False, "why": why, "words": [NOT_RUN_WORDS["reach"]]}
            return mesh
        hand = SAF.read(ws)
        owner = owner or str(hand.get("owner") or "")
        job_id = job_id or str(hand.get("job_id") or "")
        budget = SAF.budget_s(ws)
        if budget <= 0:
            rec["ai_loop"] = {"ran": False, "why": "no time left before the run's end",
                              "words": [NOT_RUN_WORDS["time"]]}
            return mesh
        # the run's outer stop follows the loop (its own time, counted apart from the shell mesh's)
        SAF.keep_run_open(out, budget + SAF.WRITE_S)
        PROG.step("shell_tidy")
        import hashlib
        brep = Path(out) / "midsurface.brep"
        cad = None
        h = hashlib.sha256(np.ascontiguousarray(mesh.xyz).tobytes() + np.ascontiguousarray(mesh.quads).tobytes()
                           + np.ascontiguousarray(mesh.trias).tobytes())
        if brep.exists():
            from meshpipeline.engines.gmsh.shell_region_tools import MidSurface
            cad = MidSurface(brep)
            h.update(brep.read_bytes())
        settings = LoopSettings(budget_s=budget, max_calls=S.max_calls(), stop_on_outage=True)
        res = asyncio.run(run(mesh, cad, geometry=h.hexdigest()[:24], notes=notes, settings=settings,
                              job_id=job_id, user_id=owner, out_dir=Path(out) / "ai_loop",
                              tell=lambda words: PROG.step("shell_tidy", words)))
        final, undone = res.mesh, ""
        checks: dict = {}
        if final is not mesh:
            before, after = hard_checks(mesh), hard_checks(final)
            checks = {"before": list(before), "after": list(after)}
            if after[0] > before[0] or after[1] > before[1] or after[2] != before[2]:
                logger.warning("shell AI loop: the tidied mesh failed the hard checks %s -> %s; not delivered",
                               before, after)
                final, undone = mesh, UNDONE_WORDS
        if final is not mesh:
            refresh_quality(applied, final, requirements)
        words = SAF.result_lines(res.log, trias_before, int(len(final.trias)), undone_all=undone)
        rec["ai_loop"] = {"ran": True, "kept": res.kept if final is not mesh else 0, "stop": res.stop,
                          "before": res.log.get("before_words"), "after": res.log.get("after_words"),
                          "model": res.usage.as_dict(), "seconds": res.log.get("seconds"),
                          "hard_checks": checks, "words": words}
        return final
    except Exception as exc:  # noqa: BLE001 - the loop never costs the delivered shell
        logger.warning("shell AI loop: the hook did not run (%s: %s)", type(exc).__name__, str(exc)[:300])
        rec["ai_loop"] = {"ran": False, "why": f"{type(exc).__name__}", "words": [NOT_RUN_WORDS["error"]]}
        return mesh
