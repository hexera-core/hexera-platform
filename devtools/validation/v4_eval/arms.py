# Responsibility: Run ONE file through ONE evaluation arm (input_only, staged, search_det, search_ai) and say, in the
#                 row, whether the file was MEASURED.
# Owns: the per-file arm dispatch, the arm -> generators wiring (`search.arm_generators`), the row each arm writes,
#       and `Engine`, the seam to the entry/exit and staged lanes.
# Boundaries: no OCCT here: every kernel call goes through the WorkerPool handed in. It makes no model call itself;
#             the AI arm's only way to a model is `AIProposer`, which asks the WaveLedger before every call, and the
#             ledger is HANDED IN (a model arm with no ledger is refused, never built without one). Infrastructure
#             (a dead checker, a timeout, an unreadable file) is returned as an `Excluded` entry, never a row, so a
#             file that was not measured cannot read as one that failed.
"""One file, one arm.

    run_file("search_ai", entry, source, pool=pool, engine=engine, ledger=ledger, ...) -> ArmOutcome

`ArmOutcome.row` is a dict of `report.ArmRow` fields (or None) and `ArmOutcome.excluded` the reason the file produced
no row (or None); exactly one is set. A search that ended `no_verdict` writes a row with `inconclusive=True` and
SearchResult's own `reason`/`verdict_candidates`/`inconclusive_candidates`/`infrastructure_failed`, which the report
checks against the engine's own rule (`repair_v4.measurement.file_unmeasured`).
"""
from __future__ import annotations

import dataclasses
import json
import os
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

#: `--h-mm auto`: derive the element size from each part (`search.h_mm_for`) instead of one size for every file.
H_MM_AUTO = float("inf")


class Engine(Protocol):
    """What the arms need from the lanes that do not belong to this module. `RealEngine` is the production one;
    tests fake it (22a owns `open_workspace`, 22b owns `run_staged` and `judge`)."""

    def open_workspace(self, pool: Any, source: str, workdir: str) -> Any: ...

    def judge(self, h_mm: float | None) -> Any: ...

    def run_staged(self, pool: Any, ws: Any) -> Any: ...


class RealEngine:
    """The shipped functions, composed the way the contract's call order says (spec 04)."""

    def open_workspace(self, pool: Any, source: str, workdir: str) -> Any:
        from meshpipeline.cad.repair_v4.workspace import Workspace

        Path(workdir).mkdir(parents=True, exist_ok=True)
        read = pool.call("read_step_xcaf", {"path": source, "brep_out": os.path.join(workdir, "input.brep")},
                         timeout_s=300)
        if not read.ok or read.value is None:
            raise EngineUnavailable(f"read_step_xcaf failed: {read.status}: {read.error}")
        return Workspace.from_brep(pool, read.value["brep"], read.value.get("labels") or {})

    def judge(self, h_mm: float | None) -> Any:
        import dataclasses

        from meshpipeline.cad.repair_v4.search import default_judge

        if h_mm is not None:
            return default_judge(h_mm=h_mm)

        def no_sites(pool: Any, ws: Any, verdict: Any) -> list:
            raise ValueError("this judge was built without --h-mm: site finding has no default scale")

        # input_only and staged only ask for verdicts; a search arm without h_mm is refused at the command line
        return dataclasses.replace(default_judge(h_mm=float("nan")), sites=no_sites)

    def run_staged(self, pool: Any, ws: Any, cheap_members: Any = None, budget_s: float | None = None) -> Any:
        from meshpipeline.cad.repair_v4.stages import run_staged

        return run_staged(pool, ws, cheap_members=cheap_members, budget_s=budget_s)


class EngineUnavailable(RuntimeError):
    """A lane's work could not be done here (pool died, STEP unreadable). Infrastructure, never a verdict."""


class ModelArmWithoutLedger(RuntimeError):
    """A model arm was dispatched with no WaveLedger: a cap nothing consults is not a cap."""


@dataclass
class ArmOutcome:
    row: dict | None = None
    excluded: str | None = None
    #: CRS v5 step 4: how an EXCLUDED file ended (`finish`, `finish_cause`), merged into its EXCLUDED entry
    info: dict = field(default_factory=dict)


# ------------------------------------------------------------------ CRS v5 step 4: every file finishes
#
# How a file ended, on every row and every EXCLUDED entry, so a wave can be read the way step 1 read v4's:
#   finished         the arm ran to its own end (clean or not)
#   stopped_on_wall  the search's anytime stop on its (size-scaled) search wall; the row still counts (B18)
#   checker_failed   the checker could not measure (a dead pool, or - finish_cause `wall` - a panel NOT started because
#                    the file wall could not give its members the floor); never a verdict on the part
#   file_wall        the harness's alarm killed the file: the overrun step 4 exists to remove. Should be ~0.
FINISHED, STOPPED_ON_WALL, CHECKER_FAILED, FILE_WALL = "finished", "stopped_on_wall", "checker_failed", "file_wall"
#: seconds of the file wall held back from the in-process deadline (`verdict.wall`), so a panel clipped to the
#: deadline ends - and the row is written - before the harness's alarm would kill the file unmeasured. At most 10%.
DEADLINE_MARGIN_S = 60.0


def part_size(ws: Any) -> tuple[int | None, int | None]:
    """(faces, solids) of `ws` as `Workspace.from_brep` already indexed them - no kernel pass of its own. (None,
    None) for a workspace that carries no index (the unit tier's fakes)."""
    ids = getattr(ws, "ids", None)
    if not ids:
        return None, None
    names = [str(sid) for sid in ids]
    return sum(1 for n in names if n.startswith("F")), sum(1 for n in names if n.startswith("B"))


@dataclass
class FileBudget:
    """ONE file's size-scaled budget (owner decision 2026-11-24: large parts get more time). Built by the shard
    BEFORE the file starts (so `started` is the alarm's own start); `apply` runs once the part is read, scales the
    file wall (re-arming the harness alarm), sets the in-process deadline every panel clips to, and sets the
    per-member timeout scale. `close` clears what `apply` set, so the next file inherits nothing."""

    base_wall_s: float = 0.0          # the harness's file wall; 0 = none (a direct caller): no deadline is set
    wall_clock: Any = None            # reprobe._WallClock, re-armed at the scaled wall
    started: float = field(default_factory=time.monotonic)
    faces: int | None = None
    solids: int | None = None
    scale: float = 1.0
    _set: bool = False

    @property
    def wall_s(self) -> float:
        return self.base_wall_s * self.scale

    def apply(self, ws: Any) -> float:
        from meshpipeline.cad.repair_v4.limits import budget_scale
        from meshpipeline.cad.repair_v4.verdict import wall

        self.faces, self.solids = part_size(ws)
        self.scale = budget_scale(self.faces, self.solids)
        if self.base_wall_s > 0:
            if self.wall_clock is not None and self.scale != 1.0:
                self.wall_clock.rescale(self.wall_s)
            wall.set_file_deadline(self.started + self.wall_s - min(DEADLINE_MARGIN_S, 0.1 * self.wall_s))
        wall.set_member_scale(self.scale)
        self._set = True
        return self.scale

    def close(self) -> None:
        if not self._set:
            return
        from meshpipeline.cad.repair_v4.verdict import wall

        if self.base_wall_s > 0:
            wall.set_file_deadline(None)   # clears the member scale too
        else:
            wall.set_member_scale(None)
        self._set = False

    def fields(self) -> dict[str, Any]:
        return {"part_faces": self.faces, "part_solids": self.solids, "budget_scale": self.scale,
                "file_wall_s": round(self.wall_s, 1) if self.base_wall_s > 0 else None}


def scaled_budget(budget: Any, scale: float) -> Any:
    """`budget` with its search wall multiplied by `scale` (ops and model money unchanged)."""
    if scale == 1.0 or not dataclasses.is_dataclass(budget):
        return budget
    return dataclasses.replace(budget, wall_s=float(budget.wall_s) * scale)


def finish_of(fields: dict) -> str:
    """How a file that produced a ROW ended, from the arm's own fields."""
    if fields.get("stopped_on_wall"):
        return STOPPED_ON_WALL
    if fields.get("infrastructure_failed") or fields.get("_checker_failed"):
        return CHECKER_FAILED
    return FINISHED


def _same_part_row(out_v: Any, loss: Any, delivered: Any) -> dict | None:
    """CRS rule 3: the delivered state's `verdict.same_part` row (report.py scores the new rule from it), or None when
    the input was shipped."""
    if delivered is None:
        return None
    from meshpipeline.cad.repair_v4.verdict.same_part import same_part

    return same_part(getattr(out_v, "faithful", None), loss, getattr(delivered, "history", ()),
                     part_diag_mm=getattr(delivered, "part_diag_mm", None)).row()


def _layers(v: Any, prefix: str) -> dict:
    faithful_ok = bool(v.faithful is not None and v.faithful.ok)
    f = v.faithful
    fields: dict[str, Any] = {f"{prefix}_valid": bool(v.valid.ok), f"{prefix}_faithful_ok": faithful_ok,
                              f"{prefix}_panel_passes": sum(1 for r in v.panel if r.status == "pass"),
                              f"{prefix}_clean": bool(v.clean),
                              f"{prefix}_panel": _per_member(v.panel)}
    if prefix == "out":
        # layer 3 gates nothing since the owner's 2026-11-24 decision, so the ROW carries what it measured and
        # report.py flags a clean output that moved the part (`gaming_flags`). None = not measured, never a 1.0.
        fields.update({"out_volume_ratio": None if f is None else _opt_float(f.volume_ratio),
                       "out_area_ratio": None if f is None else _opt_float(f.area_ratio),
                       "out_bbox_ratio": None if f is None else _opt_float(getattr(f, "bbox_ratio", None)),
                       "out_max_dev_mm": None if f is None else _opt_float(f.max_dev_mm),
                       "out_bodies_before": None if f is None else f.bodies_before,
                       "out_bodies_after": None if f is None else f.bodies_after})
    return fields


def _per_member(panel: Any) -> dict[str, str]:
    """`{member: "pass" | "<status>/<error_kind>"}`: each mesher's own verdict, so a score can be cut per mesher."""
    return {str(r.name): _status(r) for r in panel}


def _opt_float(x: Any) -> float | None:
    return None if x is None else float(x)


#: the four-mesher panel (`assemble._portable_panel`): "all 4 panel members pass" is read over these names
PANEL4 = ("gmsh_prod", "gmsh_default", "gmsh_alt", "netgen_occ")


def _status(r: Any) -> str:
    return str(r.status) + (f"/{r.error_kind}" if r.status != "pass" and getattr(r, "error_kind", None) else "")


def panel4_pass(v: Any) -> bool | None:
    """THE SECONDARY COLUMN (owner decision 2026-12-05): valid AND every member of the four-mesher panel passes, read
    over `panel` + `diagnostics` (in `portable` mode `panel` alone holds all four). None when the four were not all
    measured - a `product` run without CRS_PANEL_DIAGNOSTICS, or a diagnostic member the pool lost."""
    seen = {str(r.name): r for r in [*getattr(v, "panel", ()), *(getattr(v, "diagnostics", None) or ())]}
    if not all(name in seen for name in PANEL4):
        return None
    return bool(v.valid.ok) and all(seen[name].status == "pass" for name in PANEL4)


def _target_fields(v: Any, prefix: str) -> dict:
    """The TARGET verdict (owner decision 2026-12-05): Hexera's own mesh pass, the answer that decides `clean` on a
    FINAL verdict in `product` mode, and the four-mesher panel kept beside it as secondary columns."""
    target = getattr(v, "target", None)
    meshes = getattr(v, "meshes_with_hexera", None)
    if meshes is None and not getattr(v, "inconclusive", False):   # a verdict without the property (a test's)
        meshes = bool(v.clean)
    return {f"{prefix}_target": None if target is None else _status(target),
            f"{prefix}_meshes_with_hexera": meshes,
            f"{prefix}_diagnostics": _per_member(getattr(v, "diagnostics", None) or ()) or None,
            f"{prefix}_panel4_pass": panel4_pass(v)}


def _target_mode() -> str | None:
    try:
        from meshpipeline.cad.repair_v4.verdict.assemble import target_mode

        return target_mode()
    except Exception:  # noqa: BLE001 - a bad setting is the engine's to refuse; the row just does not name the mode
        return None


def _verdict_fields(v_in: Any, v_out: Any) -> dict:
    out = _layers(v_out, "out")
    layers_in = _layers(v_in, "in")
    fields = {"in_clean": bool(v_in.clean), "in_panel_passes": layers_in["in_panel_passes"],
              "in_panel": layers_in["in_panel"],
              "in_valid": bool(v_in.valid.ok), "in_faithful_ok": bool(v_in.faithful is not None and v_in.faithful.ok),
              "panel_size": len(v_out.panel), "out_tier": v_out.tier, **out,
              # 2026-12-05: `in_clean` / `out_clean` are decided by the target when there is one (`clean_of`); these
              # name it, and keep the four-mesher panel as the secondary column
              "target_mode": _target_mode(), **_target_fields(v_in, "in"), **_target_fields(v_out, "out")}
    return fields


def _usable(v: Any, what: str) -> str | None:
    """None if `v` can be a row's verdict, else why it cannot (it says nothing about the file)."""
    if not v.counts_for_scoreboard:
        return f"inconclusive: {what} had a panel member fail for pool reasons"
    if v.out_of_scope:  # measured and outside the definition: the splits keep these out, so a wave never reaches here
        return f"out_of_scope: {what} is unbounded (layer 1 unbounded_geometry); it is not a failure and not unmeasured"
    if not v.panel:
        return f"empty_panel: {what} produced no member result"
    return None


def _run_staged(engine: Any, pool: Any, ws: Any, v_in: Any, budget_s: float | None = None) -> Any:
    """The staged healer as the engine runs it: its transactions' cheap tier also meshes every member the input
    fails (`assemble.adaptive_cheap_members`). A test engine without that parameter is called as before.
    `budget_s` (CRS v5 r2h, the v5 arm only): the healer's size-scaled share of the file wall (`loop.HEAL_SHARE`)."""
    if isinstance(engine, RealEngine):
        from meshpipeline.cad.repair_v4.verdict.assemble import adaptive_cheap_members

        return engine.run_staged(pool, ws, cheap_members=adaptive_cheap_members(v_in), budget_s=budget_s)
    return engine.run_staged(pool, ws)


def confirm_staged(pool: Any, ws: Any, staged: Any, *, full: Any, input_verdict: Any) -> Any:
    from meshpipeline.cad.repair_v4.stages import confirm_staged as _confirm

    return _confirm(pool, ws, staged, full=full, input_verdict=input_verdict)


def _events() -> Any:
    """`repair_v5.events`, imported late like every engine module here."""
    from meshpipeline.cad.repair_v5 import events

    return events


#: the event log's names for the harness phases (the rest keep their own)
EVENT_PHASE = {"open_workspace": "read", "staged_healer": "heal", "confirm_staged": "heal_confirm"}


class _Phases:
    """Per-file phase timings. Each phase's START and END goes to stderr (the unit log) the moment it happens, so a
    file the wall kills still shows which phase was running and what the finished ones cost; the totals also go in
    the row's `triage.phases`. `full_panels` counts full-panel verdicts per phase (confirm_staged's fallbacks)."""

    def __init__(self, tag: str, clock: Any) -> None:
        self.tag, self.clock, self.t0 = tag, clock, clock()
        self.seconds: dict[str, float] = {}
        self.full_panels: dict[str, int] = {}
        self.current = "setup"

    def _say(self, what: str) -> None:
        import sys

        print(f"PHASE {self.tag} t={self.clock() - self.t0:.1f} {what}", file=sys.stderr, flush=True)

    def run(self, name: str, fn: Any, *a: Any, **kw: Any) -> Any:
        prev, self.current = self.current, name
        self._say(f"start {name}")
        _events().enter(EVENT_PHASE.get(name, name))
        t = self.clock()
        try:
            return fn(*a, **kw)
        finally:
            dt = self.clock() - t
            self.seconds[name] = round(self.seconds.get(name, 0.0) + dt, 3)
            self._say(f"end {name} {dt:.1f}s full_panels={self.full_panels.get(name, 0)}")
            self.current = prev

    def counted(self, full: Any) -> Any:
        """`full` wrapped to count and log each full-panel verdict against the running phase."""
        def wrapped(*a: Any, **kw: Any) -> Any:
            t = self.clock()
            try:
                return full(*a, **kw)
            finally:
                self.full_panels[self.current] = self.full_panels.get(self.current, 0) + 1
                self._say(f"full_panel in {self.current} {self.clock() - t:.1f}s")
        return wrapped

    def summary(self) -> dict[str, Any]:
        return {"seconds": dict(self.seconds), "full_panels": dict(self.full_panels)}


def run_file(arm_name: str, entry: Any, source: str, *, pool: Any, engine: Engine, ledger: Any | None,
             arm: Any, budget: Any, h_mm: float | None, route: str | None, max_turns: int, job_id: str,
             workdir: str, workers: int = 1, clock: Any = time.monotonic, throttle: Any = None,
             recipes: Any = None, file_budget: FileBudget | None = None) -> ArmOutcome:
    """Run one file through one arm. `arm` is the `evalspec.Arm`, `budget` the arm's `evalspec.Budget`. `throttle`
    is the shard's `model_throttle.WaveThrottle`, handed to the AI proposer (None: unthrottled). `recipes` is the
    shard's `recipes.RecipeMemory` (CAD_REPAIR_V4_RECIPES; None: off): the search arms read it, and a clean file of
    the dev split writes to it. `file_budget` (CRS v5 step 4) is the shard's per-file budget: once the part is read
    its size scales the file wall, the search wall and the per-mesher timeout (None: scaled all the same, with no
    file wall of its own)."""
    fb = file_budget if file_budget is not None else FileBudget()
    ev = _events()
    ev.file_start(entry.sha256, entry.name, arm=arm_name, source=getattr(entry, "source", None), job_id=job_id)
    try:
        outcome = _run_file(arm_name, entry, source, pool=pool, engine=engine, ledger=ledger, arm=arm,
                            budget=budget, h_mm=h_mm, route=route, max_turns=max_turns, job_id=job_id,
                            workdir=workdir, workers=workers, clock=clock, throttle=throttle, recipes=recipes, fb=fb)
    except BaseException as exc:
        # the FILE's end when something escapes it: the wall's FileTimeout, a crash, Ctrl-C - with where it was
        timeout = getattr(exc, "FILE_WALL", False)
        ev.failure("file_failed", exc, severity="WARNING" if timeout else "ERROR")
        ev.file_end("file_timeout" if timeout else "error", reason=failure_reason(exc),
                    severity="WARNING" if timeout else "ERROR", **fb.fields())
        raise
    finally:
        fb.close()
    row = outcome.row or {}
    ev.file_end("row" if outcome.row is not None else "excluded", reason=outcome.excluded or "",
                severity="INFO" if outcome.row is not None else "WARNING", finish=row.get("finish"),
                in_clean=row.get("in_clean"), out_clean=row.get("out_clean"), out_valid=row.get("out_valid"),
                out_panel_passes=row.get("out_panel_passes"), stopped_on_wall=row.get("stopped_on_wall"),
                inconclusive=row.get("inconclusive"), info=outcome.info, **fb.fields())
    return outcome


def _run_file(arm_name: str, entry: Any, source: str, *, pool: Any, engine: Engine, ledger: Any | None,
              arm: Any, budget: Any, h_mm: float | None, route: str | None, max_turns: int, job_id: str,
              workdir: str, workers: int, clock: Any, throttle: Any, recipes: Any, fb: FileBudget) -> ArmOutcome:
    from meshpipeline.cad.repair_v4.verdict.assemble import InconclusiveVerdict, PanelWallExhausted
    from meshpipeline.cad.repair_v4.verdict.valid import CheckerUnavailable

    if arm.uses_model and ledger is None:
        raise ModelArmWithoutLedger(f"arm {arm_name!r} makes model calls and needs the shard's WaveLedger")
    t0 = clock()
    base = {"name": entry.name, "sha256": entry.sha256, "source": entry.source, "arm": arm_name}

    def excluded(why: str, finish: str = CHECKER_FAILED, cause: str = "checker") -> ArmOutcome:
        return ArmOutcome(excluded=why, info={"finish": finish, "finish_cause": cause})

    ph = _Phases(f"{entry.sha256[:12]} {arm_name}", clock)
    from meshpipeline.cad.repair_v4.verdict.assemble import set_evidence_order

    set_evidence_order(None)   # lane C22: a new file starts in DOOM_ORDER; its input verdict sets the evidence order

    try:
        ws = ph.run("open_workspace", engine.open_workspace, pool, source, workdir)
        # CRS v5 step 4: the part's size is known now (the workspace indexed every face and solid), so the file wall,
        # the in-process deadline every panel clips to and the per-member timeout take its scale; the search wall below
        budget = scaled_budget(budget, fb.apply(ws))
        _events().set_context(part_faces=fb.faces, part_solids=fb.solids, budget_scale=fb.scale)
        if h_mm is not None and h_mm == H_MM_AUTO:
            from meshpipeline.cad.repair_v4.search import h_mm_for

            h_mm = ph.run("h_mm_for", h_mm_for, pool, ws)  # CheckerUnavailable (unmeasurable part) is caught below: infrastructure
        judge = engine.judge(h_mm)
        full = ph.counted(judge.full)
        # 2026-12-05: the input's and the delivered output's verdicts are FINAL verdicts (`search.final_of`): in
        # `product` mode Hexera's own mesh pass decides them (`Verdict.target`), plus the diagnostics; every verdict
        # inside the healer and the search stays `judge.full` (the proxy), as the engine runs it
        from meshpipeline.cad.repair_v4.search import final_of

        final = ph.counted(final_of(judge))
        v_in = ph.run("input_verdict", final, pool, ws, source)
        bad = _usable(v_in, "the input")
        if bad:
            return excluded(bad, *((CHECKER_FAILED, "checker") if bad.startswith("inconclusive") else
                                   (FINISHED, "out_of_scope_or_empty")))
        set_evidence_order(v_in)   # every later panel of this file: input failures first, input hangs last
        try:
            overlap = ph.run("overlap_triage", overlap_triage, pool, ws, v_in)
        except Exception as exc:  # noqa: BLE001 - a measurement for the report never loses the row
            overlap = {"max_depth_mm": None, "error": f"{type(exc).__name__}: {exc}"[:200]}
        out_v, usd = v_in, 0.0
        extra: dict[str, Any] = {}
        staged: Any = None
        if arm_name == "input_only":
            keep_delivered(ws.brep_path, workdir, is_input=True)
        elif arm_name == "staged":
            staged = ph.run("staged_healer", _run_staged, engine, pool, ws, v_in)
            out_v = ph.run("confirm_staged", _confirmed_or_input, pool, ws, staged, source, full=full, v_in=v_in,
                           workdir=workdir, final=final)
            extra["_triage"] = {"stages": stages_triage(staged)}
        elif arm_name in ("search_det", "search_ai"):
            # the seam contract's call order (spec 04; `repair_v4._find_best`): the search starts from the staged
            # healer's output, never the raw input, or the arm would measure a pipeline the engine does not ship
            if getattr(v_in, "out_of_scope", False):
                # as `repair_v4._find_best` (lane C9): an unbounded input skips the staged healer, whose re-export runs
                # check_valid to its wall. Dormant today - `_usable` excludes an out_of_scope input above - and kept so
                # engine and eval stay one pipeline if the owner moves the unbounded stratum into scope.
                start = ws
            else:
                staged = ph.run("staged_healer", _run_staged, engine, pool, ws, v_in)
                ph.run("confirm_staged", confirm_staged, pool, ws, staged, full=lambda w: full(pool, w, source),
                       input_verdict=v_in)
                start = staged.ws
            out_v, extra, usd = _search_arm(arm_name, pool=pool, ws=ws, start=start, source=source, judge=judge,
                                            v_in=v_in, ledger=ledger, arm=arm, budget=budget, h_mm=h_mm, route=route,
                                            max_turns=max_turns, job_id=job_id, entry=entry, workers=workers,
                                            clock=clock, full=full, throttle=throttle, recipes=recipes,
                                            workdir=workdir, phases=ph, final=final)
        elif arm_name in ("search_seq", "search_seq_ai"):
            # B24: the SAME start as the search arms (the staged healer's confirmed output), so the comparison is
            # of method - frontier against one-defect-at-a-time - and not of where the two began. The phases are
            # A14's, named as the other arms name them, so one table compares the arms phase by phase.
            staged = ph.run("staged_healer", _run_staged, engine, pool, ws, v_in)
            ph.run("confirm_staged", confirm_staged, pool, ws, staged, full=lambda w: full(pool, w, source),
                   input_verdict=v_in)
            out_v, extra, usd = ph.run("search", _seq_arm, arm_name, pool=pool, ws=ws, start=staged.ws,
                                       source=source, judge=judge, v_in=v_in, budget=budget, clock=clock,
                                       full=full, workdir=workdir, ledger=ledger, route=route, entry=entry,
                                       job_id=job_id, throttle=throttle, final=final)
        elif arm_name == "v5":
            # CRS v5 (2026-11-24): the same start as every search arm, then the class loop and the search_ai fallback.
            # r2h: the healer gets a size-scaled share of the file wall (the wall is already scaled by part size)
            from meshpipeline.cad.repair_v5.loop import HEAL_SHARE

            heal_s = HEAL_SHARE * fb.wall_s if fb.base_wall_s > 0 else None
            staged = ph.run("staged_healer", _run_staged, engine, pool, ws, v_in, heal_s)
            ph.run("confirm_staged", confirm_staged, pool, ws, staged, full=lambda w: full(pool, w, source),
                   input_verdict=v_in)
            out_v, extra, usd = ph.run("search", _v5_arm, pool=pool, ws=ws, start=staged.ws, source=source,
                                       judge=judge, v_in=v_in, budget=budget, clock=clock, full=full,
                                       workdir=workdir, ledger=ledger, route=route, entry=entry, job_id=job_id,
                                       throttle=throttle, h_mm=h_mm, workers=workers, max_turns=max_turns, arm=arm,
                                       reserve_s=_deliver_reserve(ph, fb.scale), final=final)
        else:
            raise ValueError(f"arm {arm_name!r} is not dispatchable here")
    except (CheckerUnavailable, InconclusiveVerdict, EngineUnavailable) as exc:
        # a panel NOT started because the wall could not give its members the floor is the file stopping AT its wall
        return excluded(f"checker_unavailable: {type(exc).__name__}: {exc}", CHECKER_FAILED,
                        "wall" if isinstance(exc, PanelWallExhausted) else "checker")
    wall = round(clock() - t0, 3)
    unmeasured = bool(extra.get("_unmeasured"))
    base = {**base, **fb.fields(), "finish": finish_of(extra)}
    triage = {k: v for k, v in (extra.get("_triage") or {}).items() if v is not None}
    if staged is not None and "stages" not in triage:  # every arm that ran the healer says what it did (C18 P1)
        triage["stages"] = stages_triage(staged)
    triage["phases"] = ph.summary()
    extra = {k: v for k, v in extra.items() if k not in ("_unmeasured", "_triage", "_checker_failed")}
    if unmeasured:
        return ArmOutcome(row={**base, "inconclusive": True, "model_usd": usd, "wall_s": wall, **extra,
                               "triage": {**triage, "overlap": overlap}})
    bad = _usable(out_v, "the output")
    if bad:
        return excluded(bad, *((CHECKER_FAILED, "checker") if bad.startswith("inconclusive") else
                               (FINISHED, "out_of_scope_or_empty")))
    return ArmOutcome(row={**base, "inconclusive": False, "model_usd": usd, "wall_s": wall,
                           **_verdict_fields(v_in, out_v), **extra,
                           "triage": {**verdict_triage(out_v), **triage, "overlap": overlap}})


def _search_arm(arm_name: str, *, pool: Any, ws: Any, start: Any, source: str, judge: Any, v_in: Any, ledger: Any,
                arm: Any, budget: Any, h_mm: float | None, route: str | None, max_turns: int, job_id: str, entry: Any,
                workers: int, clock: Any, full: Any, throttle: Any = None,
                recipes: Any = None, workdir: str | None = None, phases: Any = None,
                final: Any = None) -> tuple[Any, dict, float]:
    """(output verdict, the SearchResult's own measured-ness fields, model USD) for a search arm. `final` judges the
    delivered output (the FINAL verdict; None: `full`, for a caller without one)."""
    from meshpipeline.cad.repair_v4 import search as S
    from meshpipeline.cad.repair_v4.proposer import MODEL_UNAVAILABLE
    from meshpipeline.cad.repair_v4.verdict.assemble import reset_verdict_phases, verdict_phases

    ai_kwargs: dict[str, Any] = {}
    if arm_name == "search_ai":
        if not route:
            raise ValueError("search_ai needs a route (provider:model)")
        ai_kwargs = {"route": route, "ledger": ledger, "max_turns": max_turns, "usd_ceiling": arm.budget.model_usd,
                     "file_id": entry.sha256, "job_id": job_id, "throttle": throttle}
    generators, proposer = S.arm_generators(arm_name, recipes=recipes.book if recipes is not None else None,
                                            **ai_kwargs)
    sbudget = S.Budget(wall_s=budget.wall_s, ops=budget.ops, model_calls=max_turns if proposer else 0,
                       model_usd=budget.model_usd)
    run = phases.run if phases is not None else (lambda _name, fn, *a, **kw: fn(*a, **kw))
    # B23: the verdict's own phases (layer 1, the panel, cache hits, layer 3) for THIS search. Reset here, read
    # the moment it returns, so the delivery verdict that follows is not counted into it. The totals are a sum of
    # concurrent work across the search's threads, never a wall-clock breakdown: `wall_s` is the wall.
    # NOTE: kept under its own name - `phases` is the PHASE RECORDER parameter (the per-file PHASE lines), and
    # B23 reassigning it would have silenced every phase line after the search.
    reset_verdict_phases()
    result = run("search", S.search, pool, start, source, generators, sbudget, workers=workers, judge=judge,
                 h_mm=h_mm, clock=clock)
    vphases = verdict_phases()
    usd = float(proposer.result()["spent_usd"]) if proposer is not None else 0.0
    if workdir is not None:
        write_trace(result.trace, workdir)
    # A search_ai file whose model could not be reached ran deterministic-only: its outcome measures search_det, not
    # the AI arm. It is INCONCLUSIVE for search_ai (never a failed repair, never a success credited to the AI), so an
    # outage that takes the model away from many files makes the arm NOT MEASURED instead of quietly search_det.
    # `model_unavailable` also covers a file whose every model round failed but whose search ended before the third
    # failure could stop the AI: the model was never there, whatever the stop rule had time to record.
    ai_unavailable = proposer is not None and proposer.model_unavailable
    fields = {"reason": result.reason, "verdict_candidates": result.verdict_candidates,
              "inconclusive_candidates": result.inconclusive_candidates,
              "infrastructure_failed": result.infrastructure_failed,
              # B18 (owner ruling 2026-11-24): a wall stop no longer deletes the row, so the row has to SAY it was
              # wall-stopped - a reader keeping those out of a clean-rate denominator needs to see which they are.
              "stopped_on_wall": bool(getattr(result, "stopped_on_wall", False)),
              "_unmeasured": bool(result.unmeasured or ai_unavailable),
              "cheap_full": cheap_full_cells(result.trace.of_kind("confirm")),
              # B22 (owner ruling 2026-11-24): what the DELIVERED state kept of the input part, and how many
              # states the search refused as best for keeping too little. A refusal is reported, never silent.
              "loss": (result.best_loss.row() if getattr(result, "best_loss", None) is not None else None),
              "refused_catastrophic": int(getattr(result, "refused_catastrophic", 0) or 0),
              "_triage": {"search": {**search_triage(result, generators), "verdict_phases": vphases}}}
    if proposer is not None:
        fields["ai_stop_reason"] = MODEL_UNAVAILABLE if ai_unavailable else result.ai_stop_reason
    # `result.changed` says whether anything beat the search's START, which is the staged output, not the input: a
    # file the healer improved and the search could not improve further must still ship the healer's state. The
    # engine has this bug today (`_find_best`; strict xfail in test_engine_arms.py); the eval applies the rule as the
    # delivery gate states it - against the INPUT - rather than measuring the bug.
    delivered = S.deliverable(dataclasses.replace(result, changed=result.changed or start.brep_path != ws.brep_path), v_in)
    out_v = v_in if delivered is None else run("output_verdict", final or full, pool, delivered, source)
    if workdir is not None:
        keep_delivered(ws.brep_path if delivered is None else delivered.brep_path, workdir, is_input=delivered is None)
    if recipes is not None and bool(getattr(out_v, "clean", False)) and not fields["_unmeasured"]:
        recipes.learn(result, file_sha256=entry.sha256, diagonal_mm=_diagonal_or_none(pool, start))
    return out_v, fields, usd


def _seq_arm(arm_name: str = "search_seq", *, pool: Any, ws: Any, start: Any, source: str, judge: Any, v_in: Any,
             budget: Any, clock: Any, full: Any, workdir: str | None = None, ledger: Any = None,
             route: str | None = None, entry: Any = None, job_id: str = "", throttle: Any = None,
             final: Any = None) -> tuple[Any, dict, float]:
    """(output verdict, the row's own fields, model USD) for `search_seq` and `search_seq_ai` (B24, B25).

    The arm's claim is a RATIO - local checks against full panels - so the row carries both, and the headline
    number is `full_checks`. The delivery gate is the one every arm meets, B22's catastrophic-loss refusal
    included; a state that keeps under a tenth of the part is refused here exactly as it is in the search arms.
    """
    from types import SimpleNamespace

    from meshpipeline.cad.repair_v4 import seq as Q
    from meshpipeline.cad.repair_v4.loss import check_loss
    from meshpipeline.cad.repair_v4.search import deliverable
    from meshpipeline.cad.repair_v4.trace import Trace

    trace = Trace()
    trace.record("start", arm=arm_name)
    # B25: the AI arm hands `seq` a PICKER. `seq.pick_repair` calls it only where the table cannot decide, and it
    # chooses an index among the candidates the arm built - it can neither name an op nor set a parameter.
    picker = None
    if arm_name == "search_seq_ai":
        from meshpipeline.cad.repair_v4.seq_ai import SeqPicker
        if not route:
            raise ValueError("search_seq_ai needs a route (provider:model)")
        picker = SeqPicker(route, ledger=ledger, usd_ceiling=budget.model_usd,
                           file_id=getattr(entry, "sha256", "") or "", job_id=job_id, throttle=throttle)
    outcome = Q.repair_sequentially(pool, start, source, judge=judge, sites_of=judge.sites,
                                    run_stage=Q.stage_runner(), wall_s=budget.wall_s, clock=clock, trace=trace,
                                    ai_pick=picker)
    if workdir is not None:
        write_trace(trace, workdir)
    # the delivery gate, as the staged arm meets it: `changed` is measured against the INPUT, not against the
    # arm's own start, so a healer-only gain is still delivered (the same rule `_search_arm` applies)
    stand_in: Any = SimpleNamespace(changed=outcome.best.brep_path != ws.brep_path, best=outcome.best,
                                    best_verdict=outcome.verdict)
    loss = (check_loss(pool, ws.brep_path, outcome.best.brep_path, union=True)
            if outcome.best.brep_path != ws.brep_path else None)
    delivered = deliverable(stand_in, v_in, loss=loss)
    out_v = v_in if delivered is None else (final or full)(pool, delivered, source)
    if workdir is not None:
        keep_delivered(ws.brep_path if delivered is None else delivered.brep_path, workdir,
                       is_input=delivered is None)
    fields: dict[str, Any] = {
        **outcome.counters.row(),
        "loss": (loss.row() if loss is not None else None),
        "same_part": _same_part_row(out_v, loss, delivered),
        **({"ai_stop_reason": picker.stop_reason} if picker is not None and picker.stop_reason else {}),
        # the owner's readable trace, one line per step and one per round, on the row as it is written
        "_triage": {"seq": {"lines": outcome.rounds and outcome.lines() or [],
                            "rounds": [{"index": r.index, "kept": r.kept, "full_check": r.full_check,
                                        "steps": r.steps} for r in outcome.rounds]}},
    }
    if picker is not None:
        fields["_triage"]["seq"]["ai"] = picker.result()
    return out_v, fields, (picker.spent_usd if picker is not None else 0.0)


#: CRS v5 step 12 switches, read per file (default on). `CRS_V5_AGENT=0`: no agent tier (the paired agent-off run);
#: `CRS_V5_FALLBACK=0`: no search_ai fallback (class-level runs that measure the tournament alone).
V5_AGENT_ENV = "CRS_V5_AGENT"
V5_FALLBACK_ENV = "CRS_V5_FALLBACK"


def _switch(name: str) -> bool:
    return os.environ.get(name, "1").strip() not in ("0", "false", "off", "")


def _v5_describe_cls() -> Any:
    """`repair_v5.describe_ai.FileDescriber` (it moved into the engine so the product path shares it), imported late."""
    from meshpipeline.cad.repair_v5.describe_ai import FileDescriber

    return FileDescriber


def __getattr__(name: str) -> Any:
    if name == "_V5Describe":   # the old name, kept for the tests and any caller that still reaches for it
        return _v5_describe_cls()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _deliver_reserve(ph: Any, scale: float = 1.0) -> float:
    """What the v5 arm keeps on the file wall for the delivery (its loss check and full panel): `limits.py`'s
    `deliver_reserve_s` from the input verdict's own seconds and the part's budget scale - never less than the floor,
    timed or not (hard phase limits, 2026-11-30)."""
    from meshpipeline.cad.repair_v5.loop import deliver_reserve_s

    took = (getattr(ph, "seconds", None) or {}).get("input_verdict")
    return deliver_reserve_s(took, scale)


def _file_spent_or_none(ledger: Any, file_id: str) -> float | None:
    """The file's settled spend on `ledger`, or None for a ledger that cannot say (none, or a test double)."""
    fn = getattr(ledger, "file_spent_usd", None)
    if fn is None:
        return None
    try:
        return float(fn(file_id))
    except Exception:  # noqa: BLE001 - the row falls back to summing the spenders' own counts
        return None


def _v5_spend(*, ledger_usd: float | None, fallback_seen: float, agent: float, describe: float,
              verifier: float) -> tuple[float, float]:
    """(the v5 row's total model USD, the fallback's share). The search proposer's `spent_usd` is the LEDGER's spend
    for the whole file, so it already holds whatever the agent and describe spent before it: adding their own counts
    on top double-counted them (standing run 2026-12-03: two shards died on a $1.16 and a $1.06 row against a $1
    ceiling, every row of the shard lost). The ledger's own delta over the arm is the truth when there is one."""
    parts = agent + describe + verifier
    if ledger_usd is not None:
        total = ledger_usd
    else:   # no ledger to ask: the proposer's figure counts at most the fallback's own share plus earlier spenders
        total = max(fallback_seen, 0.0) + parts
    return float(total), max(float(total) - parts, 0.0)


def _v5_arm(*, pool: Any, ws: Any, start: Any, source: str, judge: Any, v_in: Any, budget: Any, clock: Any,
            full: Any, workdir: str | None, ledger: Any, route: str | None, entry: Any, job_id: str, throttle: Any,
            h_mm: float | None, workers: int, max_turns: int, arm: Any,
            reserve_s: float | None = None, final: Any = None) -> tuple[Any, dict, float]:
    """(output verdict, the row's own fields, model USD) for `v5`: `repair_v5.loop.repair_v5` with v4's search_ai
    as the fallback, through the same delivery gate and catastrophic-loss guard as every other arm."""
    from types import SimpleNamespace

    from meshpipeline.cad.repair_v4 import search as S
    from meshpipeline.cad.repair_v4.loss import check_loss
    from meshpipeline.cad.repair_v4.proposer import MODEL_UNAVAILABLE
    from meshpipeline.cad.repair_v4.trace import Trace
    from meshpipeline.cad.repair_v5.loop import repair_v5

    if h_mm is None or not h_mm > 0:
        raise ValueError("v5 diagnoses at the mesh size: it needs --h-mm > 0 (or auto)")
    from meshpipeline.cad.repair_v4.verdict import same_part as SP
    from meshpipeline.cad.repair_v5 import verifier as V

    trace = Trace()
    trace.record("start", arm="v5")
    # THE FILE'S MODEL BUDGET, as the product sizes it (owner, 2026-12-02: $2-5 by part complexity, in product and
    # eval alike): the search spends all of it but the verifier's reserve. Never above the arm's declared per-file
    # ceiling (`evalspec.ARMS["v5"]`, which an operator's `--file-usd-cap` lowers), so the report never refuses a row.
    faces, bodies = V.part_counts(ws)
    file_budget = V.file_budget_usd(bodies=bodies or None, faces=faces or None, defects=V.defect_count(v_in),
                                    ceiling_usd=arm.budget.model_usd)
    search_cap = V.search_cap_usd(file_budget)
    spent: dict[str, Any] = {"usd": 0.0, "ai_unavailable": False, "unmeasured": False, "triage": None}
    ledger_before = _file_spent_or_none(ledger, entry.sha256)

    def fallback(best: Any, start_verdict: Any, left_s: float) -> Any:
        if not route:
            raise ValueError("v5's fallback is search_ai, which needs a route (provider:model)")
        generators, proposer = S.arm_generators(
            "search_ai", route=route, ledger=ledger, max_turns=max_turns, usd_ceiling=search_cap,
            file_id=entry.sha256, job_id=job_id, throttle=throttle)
        sbudget = S.Budget(wall_s=left_s, ops=budget.ops, model_calls=max_turns, model_usd=search_cap)
        # lane F: the start's verdict the loop already has, as the product's engine hands it in (no second panel)
        result = S.search(pool, best, source, generators, sbudget, workers=workers, judge=judge, h_mm=h_mm,
                          clock=clock, start_verdict=start_verdict)
        # CRS v5 r2 fix I: the fallback may search from TWO starts (`loop.fallback_starts`): spend and flags add up,
        # the first search's triage stays `search` and the second's is `search_second`. The proposer's `spent_usd` is
        # the LEDGER's spend for the whole file (cumulative, one $1 ceiling for both searches): assigned, never added
        first = spent["triage"] is None
        if proposer is not None:
            spent["usd"] = float(proposer.result()["spent_usd"])
        spent["ai_unavailable"] = bool(spent["ai_unavailable"] or (proposer is not None and proposer.model_unavailable))
        spent["unmeasured"] = bool(spent["unmeasured"] or result.unmeasured)
        spent["stopped_on_wall"] = bool(spent.get("stopped_on_wall") or getattr(result, "stopped_on_wall", False))
        spent["infrastructure_failed"] = bool(spent.get("infrastructure_failed")
                                              or getattr(result, "infrastructure_failed", False))
        if first:
            spent["ai_stop_reason"] = MODEL_UNAVAILABLE if spent["ai_unavailable"] else result.ai_stop_reason
        spent["triage" if first else "triage_second"] = search_triage(result, generators)
        return result

    # CRS v5 step 12: the AGENT entrant tier and describe_ai, both on the file's ledger under the same $1 as the
    # fallback (one file id, one ceiling: `metered_call` admits against what the file already spent)
    from meshpipeline.cad.repair_v5 import tournament as T
    from meshpipeline.cad.repair_v5.agent_entrants import AgentSource

    agent = (AgentSource(pool=pool, ledger=ledger, file_id=entry.sha256, route=route, job_id=job_id,
                         file_cap_usd=search_cap, trace=trace)
             if route and _switch(V5_AGENT_ENV) else None)
    describe = _v5_describe_cls()(ledger, entry.sha256, route, search_cap) if route else None
    from meshpipeline.cad.repair_v4.verdict import wall
    from meshpipeline.cad.repair_v4.verdict.assemble import bound_score

    wall.set_file_reserve(reserve_s)    # lane F: a full-limit re-run of a clipped member never takes the delivery's
    try:
        outcome = repair_v5(pool, start, source, judge=judge, sites_of=judge.sites, h_mm=h_mm, wall_s=budget.wall_s,
                            fallback=fallback if route and _switch(V5_FALLBACK_ENV) else None, clock=clock,
                            trace=trace, sources=(*T.DEFAULT_SOURCES, *((agent,) if agent is not None else ())),
                            ai_describe=describe, reserve_s=reserve_s)
    finally:
        wall.set_file_reserve(None)
    if workdir is not None:
        write_trace(trace, workdir)
    changed = outcome.best.brep_path != ws.brep_path
    _events().enter("deliver", changed=changed, **_events().NO_DEFECT)
    stand_in: Any = SimpleNamespace(changed=changed, best=outcome.best, best_verdict=outcome.verdict)
    loss = check_loss(pool, ws.brep_path, outcome.best.brep_path, union=True) if changed else None
    # lane F: a kept state whose last verdict was inconclusive is ranked by what it measured; delivery re-judges it
    delivered = S.deliverable(stand_in, v_in, loss=loss, score_fn=bound_score)
    out_v = v_in if delivered is None else (final or full)(pool, delivered, source)
    # THE VERIFIER, once, on the final delivered output (plan 2026-12-02 section 4); its verdict wins over the
    # metrics and goes in the row (`verifier`) for the report's rescues and vetoes
    sp_row = _same_part_row(out_v, loss, delivered)
    judgment = (V.judge_delivery(input_path=source, output_path=delivered.brep_path, delivered=delivered, out_v=out_v,
                                 loss=loss, matches=outcome.matches.records, history=outcome.seq.counters.history,
                                 ledger=ledger, file_id=entry.sha256, budget_usd=file_budget, route=route,
                                 job_id=job_id,
                                 same_part_result=SP.SamePartResult.from_row(sp_row) if sp_row else None)
                if delivered is not None else None)
    verifier_usd = (judgment.verdict.cost_usd if judgment is not None and judgment.verdict is not None
                    and not judgment.cached else 0.0)
    agent_usd = agent.spent_usd if agent else 0.0
    describe_usd = describe.spent_usd if describe else 0.0
    ledger_after = _file_spent_or_none(ledger, entry.sha256)
    spent["usd"], fallback_usd = _v5_spend(
        ledger_usd=(ledger_after - ledger_before if ledger_after is not None and ledger_before is not None else None),
        fallback_seen=float(spent["usd"]), agent=agent_usd, describe=describe_usd, verifier=verifier_usd)
    if workdir is not None:
        keep_delivered(ws.brep_path if delivered is None else delivered.brep_path, workdir,
                       is_input=delivered is None)
    fields: dict[str, Any] = {
        **outcome.seq.counters.row(),
        "loss": (loss.row() if loss is not None else None),
        "same_part": sp_row,
        # the verifier's verdict, when it decided (report.py's rescue and veto lists read it); a run where it could not
        # decide leaves the metrics to decide and keeps its record in the triage only
        "verifier": judgment.row() if judgment is not None and judgment.decided_by == V.BY_VERIFIER else None,
        "fallback_ran": outcome.fallback is not None,
        "fallback_improved": bool(outcome.fallback is not None and outcome.fallback_improved),
        "clean_before_fallback": bool(getattr(outcome.seq.verdict, "clean", False)),
        # a fallback whose model was never reached measured v5 without its AI: inconclusive, as for search_ai.
        # A fallback that MEASURED nothing (no verdict on any candidate, or cut at its hard phase end) does not unmeasure
        # the file: the delivered state gets its own full verdict below, and the row is that measurement (hard phase
        # limits, 2026-11-30: fa37bbd5673b's row was lost this way while its delivery verdict was conclusive)
        "_unmeasured": bool(spent["ai_unavailable"]),
        "fallback_unmeasured": bool(spent["unmeasured"]),
        # CRS v5 step 4: the class loop's own wall stop (if it reports one) or the fallback's; a fallback that could
        # measure nothing is the checker failing, not the file
        "stopped_on_wall": bool(getattr(outcome, "stopped_on_wall", False) or spent.get("stopped_on_wall")),
        # lane F: `checker_failed` means the checker could not judge the INPUT or the FINAL OUTPUT. A fallback search
        # that measured nothing mid-way did neither - the delivered state has its own full verdict (`out_v`) - so it is
        # recorded for triage (`fallback_infrastructure_failed`), never the file's finish
        "_checker_failed": bool(getattr(out_v, "inconclusive", False)),
        "fallback_infrastructure_failed": bool(spent.get("infrastructure_failed")),
        **({"ai_stop_reason": spent["ai_stop_reason"]} if outcome.fallback is not None else {}),
        "v5_model_usd": {"fallback": round(fallback_usd, 5),
                         "verifier": round(verifier_usd, 5),
                         "budget": file_budget, "search_cap": search_cap,
                         "agent": round(agent.spent_usd, 5) if agent else None,
                         "describe": round(describe.spent_usd, 5) if describe else None},
        # the verifier's full internal record, whoever decided (`verifier.Judgment.row()`). Not under the key
        # "verifier": report.py reads that one as the verifier's verdict, and a metrics-decided record is not one
        "_triage": {"v5": {"lines": outcome.lines(), "fallback": outcome.fallback_why,
                           "verifier_record": judgment.row() if judgment is not None else None,
                           "agent": agent.summary() if agent is not None else None,
                           "describe": describe.summary() if describe is not None else None,
                           "matches": outcome.matches.counts(),
                           "rounds": [{"index": r.index, "kept": r.kept, "full_check": r.full_check,
                                       "steps": r.steps} for r in outcome.seq.rounds]},
                    **({"search": spent["triage"]} if spent["triage"] is not None else {}),
                    **({"search_second": spent["triage_second"]} if spent.get("triage_second") is not None else {})},
    }
    return out_v, fields, float(spent["usd"])


def _diagonal_or_none(pool: Any, ws: Any) -> float | None:
    from meshpipeline.cad.repair_v4.stages import diagonal_mm
    try:
        return float(diagonal_mm(pool, ws))
    except Exception:  # noqa: BLE001 - the recipe falls back to the sites' own diagonal, or keeps raw mm
        return None


#: The four cells of the cheap-vs-full table, named as the re-probe's `reprobe.agreement` names them.
CHEAP_FULL_CELLS = ("cheap_pass_full_pass", "cheap_pass_full_fail", "cheap_fail_full_pass", "cheap_fail_full_fail")


def cheap_full_cells(confirms: list[dict]) -> dict[str, int]:
    """Cheap tier vs full panel over the states this search CONFIRMED (the search's `confirm` trace events carry the
    state's cheap score and the full verdict's `clean`). Since the re-probe runs the full verdict only (plan amendment
    2026-11-23 19:15), this is where the cheap tier's agreement is measured: the tier now exists only to rank search
    states. A cheap PASS is `score[0] == 1` (layer 1 VALID since the owner's 2026-11-24 decision; it was "valid AND
    faithful") and `score[1]` = EVERY cheap member passing (the cheap panel is
    `verdict.assemble.default_members("cheap")`); a full pass is `clean`. The code reads key 0 rather than the
    layers, so it followed the definition without a change - only this sentence was stale.

    `product` mode (2026-12-05): both tiers are the proxy `gmsh_prod` alone, so `n_cheap` is 1 and a cheap pass is
    "valid + the proxy passes"; the confirm event's `clean` is the search's own full verdict (the proxy too, never the
    target), so the table measures the cheap proxy against the full-tier proxy - agreement between the tiers of one
    member, not between the search and Hexera's own mesh pass (that is the row's `out_target`)."""
    from meshpipeline.cad.repair_v4.verdict.assemble import default_members

    n_cheap = len(default_members("cheap"))
    cells = dict.fromkeys(CHEAP_FULL_CELLS, 0)
    for e in confirms:
        cheap = e.get("cheap_score")
        if not cheap or len(cheap) < 2 or e.get("clean") is None:
            continue
        cheap_pass = int(cheap[0]) == 1 and int(cheap[1]) >= n_cheap
        cells[f"cheap_{'pass' if cheap_pass else 'fail'}_full_{'pass' if e['clean'] else 'fail'}"] += 1
    return cells


# ------------------------------------------------------------------ failure triage (read by triage.py)
#
# Every row carries `triage`: WHY its output is what it is, in a compact, bounded form a wave-level report can
# aggregate. From the OUTPUT verdict (every arm): the panel members still failing and their error kinds, the deviation
# budget used, the hard layer-1 findings. From the search (search arms): the stop reason, the open site kinds at the
# stop, each op's fate (proposed by det/ai, evaluated, declined / failed / invalid with their reasons), what the
# deterministic sweep declined to propose, and the proposer's turns, tool errors and dollars. From the staged healer
# (staged arm): which stages were kept and which rolled back.

#: reasons are free text; each is cut to this and each fate keeps only its most common few, so a row stays small
TRIAGE_REASON_CHARS = 120
TRIAGE_TOP_REASONS = 5
#: evaluated candidates whose (parent score -> cheap score) is kept, in proposal order; the total is kept beside it
TRIAGE_MAX_DELTAS = 8
_REJECTED_AS = {"validate": "invalid", "declined": "declined", "failed": "failed", "error": "failed"}
_COUNTED = ("evaluated", "duplicate", "inconclusive", "skipped_budget")


def _short(text: Any) -> str:
    return " ".join(str(text).split())[:TRIAGE_REASON_CHARS]


def _top(counter: Any) -> dict[str, int]:
    """The most common reasons; the rest folded into `(other)` so the count still adds up."""
    items = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    top = dict(items[:TRIAGE_TOP_REASONS])
    rest = sum(n for _, n in items[TRIAGE_TOP_REASONS:])
    if rest:
        top["(other)"] = rest
    return top


#: located entries kept per failing member in a row (a mesher can name hundreds of faces; the total is kept beside them)
LOCATED_CAP = 20


def _located(m: Any) -> dict[str, Any]:
    """Where the member said it went wrong (`panel.Located`): the face fingerprint, the point in mm and the mesher's own
    tag, the first LOCATED_CAP of them, and how many there were."""
    loc = list(getattr(m, "located", None) or [])
    return {"located": [{"entity": getattr(x, "entity", None),
                         "xyz": None if getattr(x, "xyz", None) is None else [float(c) for c in x.xyz],
                         "mesher_tag": getattr(x, "mesher_tag", None)} for x in loc[:LOCATED_CAP]],
            "located_total": len(loc)}


def verdict_triage(v: Any) -> dict[str, Any]:
    f = v.faithful
    deviation = None if f is None else {
        "ok": bool(f.ok), "max_dev_mm": f.max_dev_mm, "bound_mm": f.bound_mm,
        "used": (f.max_dev_mm / f.bound_mm) if f.bound_mm else None, "reasons": list(getattr(f, "reasons", []))}
    return {"panel_failing": [{"name": m.name, "status": m.status, "error_kind": getattr(m, "error_kind", None),
                               "cause": getattr(m, "cause", None),  # report.py counts repeated timeouts by cause
                               **_located(m)}                        # the face / point the mesher named (C5)
                              for m in v.panel if m.status != "pass"],
            "deviation": deviation,
            "valid": {"ok": bool(v.valid.ok), "hard": [x.code for x in v.valid.hard]}}


def stages_triage(staged: Any) -> dict[str, Any] | None:
    kept, rolled = getattr(staged, "kept", None), getattr(staged, "rolled_back", None)
    conf = getattr(staged, "confirmation", None)
    if kept is None and rolled is None and conf is None:
        return None
    out: dict[str, Any] = {"kept": list(kept or []), "rolled_back": list(rolled or [])}
    # C18 P1: of the stages JUDGED after a change, those whose layer-1 report was reused because no solid, face
    # count or free shell changed (the measured companion of C18's 73% per-op upper bound)
    judged, reused = getattr(staged, "judged", None), getattr(staged, "layer1_reused", None)
    if judged is not None:
        out["layer1"] = {"judged": len(judged), "reused": len(reused or []), "reused_stages": list(reused or [])}
    if conf is not None:      # what the FULL panel undid of what the cheap tier kept
        out["full_panel"] = {"fell_back_to": conf.fell_back_to, "dropped": list(conf.dropped)}
    return out


def _confirmed_or_input(pool: Any, ws: Any, staged: Any, source: str, *, full: Any, v_in: Any,
                        workdir: str | None = None, final: Any = None) -> Any:
    """The staged arm's output verdict, measured as the ENGINE ships it (`repair_v4._verdict_only` + `deliverable`):
    the healer's result confirmed by the full panel, falling back stage by stage (`stages.confirm_staged`), and then
    the delivery gate - a clean input is never replaced, and nothing that passes fewer members is delivered. The
    shipped state is then judged by `final` (the FINAL verdict, 2026-12-05) when one is given: the confirmation ran
    the search's own `full` verdict, which in `product` mode is the proxy alone."""
    from types import SimpleNamespace

    from meshpipeline.cad.repair_v4.loss import check_loss
    from meshpipeline.cad.repair_v4.search import deliverable

    conf = confirm_staged(pool, ws, staged, full=lambda w: full(pool, w, source), input_verdict=v_in)
    out_v = conf.verdict if conf.verdict is not None else v_in
    # `deliverable` reads only these three fields of a result; a SearchResult cannot be built here (there was no
    # search), so the stand-in is deliberate
    stand_in: Any = SimpleNamespace(changed=staged.ws.brep_path != ws.brep_path, best=staged.ws, best_verdict=out_v)
    # B22: the staged arm meets the same catastrophic-loss gate as the search arms, measured against the INPUT
    loss = check_loss(pool, ws.brep_path, staged.ws.brep_path) if staged.ws.brep_path != ws.brep_path else None
    shipped = deliverable(stand_in, v_in, loss=loss)
    if workdir is not None:
        keep_delivered(ws.brep_path if shipped is None else shipped.brep_path, workdir, is_input=shipped is None)
    if shipped is None:
        return v_in
    return final(pool, shipped, source) if final is not None else out_v


TRACE_NAME = "search-trace.json"
DELIVERED_BREP = "delivered.brep"
DELIVERED_JSON = "delivered.json"


def keep_delivered(source_brep: str | None, workdir: str, *, is_input: bool) -> None:
    """Which state this (file, arm) SHIPPED, beside its work states: `delivered.json` always, and a copy of a non-input
    output as `delivered.brep` (the input is already `input.brep` there), so a repaired output can be measured after
    the wave. A failed copy is recorded in the json and never costs the row."""
    import shutil

    rec: dict[str, Any] = {"is_input": is_input, "source_brep": source_brep, "kept": None}
    try:
        Path(workdir).mkdir(parents=True, exist_ok=True)
        if not is_input and source_brep:
            shutil.copyfile(source_brep, Path(workdir) / DELIVERED_BREP)
            rec["kept"] = True
    except Exception as exc:  # noqa: BLE001 - evidence lost, not a failed measurement
        rec.update(kept=False, error=f"{type(exc).__name__}: {exc}"[:300])
    try:
        (Path(workdir) / DELIVERED_JSON).write_text(json.dumps(rec))
    except OSError:
        pass


def write_trace(trace: Any, workdir: str) -> None:
    """The WHOLE search trace beside the file's work states (`<workdir>/search-trace.json`): the row keeps a summary,
    triage needs every candidate (kept vs abandoned, each op's mode, every verdict delta, a row's origin). A failed
    write is recorded in place of the trace and never costs the row."""
    path = Path(workdir) / TRACE_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        trace.write(path)
    except Exception as exc:  # noqa: BLE001 - a lost trace is evidence lost, not a failed measurement
        try:
            path.write_text(json.dumps({"events": [], "write_error": f"{type(exc).__name__}: {exc}"[:300]}))
        except OSError:
            pass


def search_triage(result: Any, generators: Any) -> dict[str, Any]:
    from collections import Counter

    trace = result.trace
    stops = trace.of_kind("stop")
    stop = stops[-1] if stops else {}
    expands = trace.of_kind("expand")
    at = next((e for e in reversed(expands) if e.get("state") == stop.get("best")), None)
    where = "best" if at is not None else ("last_expanded" if expands else None)
    at = at if at is not None else (expands[-1] if expands else {"sites": []})
    ops: dict[str, dict[str, Any]] = {}
    for e in trace.of_kind("candidate"):
        op = str(e.get("op"))
        if op == "run_stage":
            op = f"run_stage:{(e.get('params') or {}).get('stage')}"
        d = ops.setdefault(op, {"det": 0, "ai": 0, "ops_applied": 0, **dict.fromkeys(_COUNTED, 0),
                                "declined": Counter(), "failed": Counter(), "invalid": Counter()})
        d[e.get("source") if e.get("source") in ("det", "ai") else "det"] += 1
        # what this op cost the op budget, not how many candidates named it: a `run_stage` macro applies a
        # CHAIN, and since Task 53 the budget is charged per applied op (search records `ops_applied`).
        d["ops_applied"] += int(e.get("ops_applied") or 0)
        outcome = e.get("outcome")
        if outcome in _COUNTED:
            d[outcome] += 1
        elif outcome == "rejected":
            errors = e.get("errors") or ["(no reason recorded)"]
            d[_REJECTED_AS.get(e.get("stage"), "failed")][_short(errors[0])] += 1
    for d in ops.values():
        for k in ("declined", "failed", "invalid"):
            d[k] = _top(d[k])
    skipped: Counter = Counter()
    for g in generators or ():
        skipped.update(getattr(g, "skipped", None) or {})
    ai = None
    if result.ai:
        keys = ("turns", "tool_errors", "candidate_errors", "declared_unfixable", "truncated_rounds", "spent_usd")
        ai = {k: sum(float(r.get(k) or 0) if k == "spent_usd" else int(r.get(k) or 0) for r in result.ai) for k in keys}
        ai.update(stop_reason=result.ai_stop_reason, ai_capped=bool(result.ai_capped))
    evaluated = [e for e in trace.of_kind("candidate") if e.get("outcome") == "evaluated"]
    deltas = [{"op": e.get("op"), "source": e.get("source"), "parent": e.get("parent_score"), "score": e.get("score")}
              for e in evaluated[:TRIAGE_MAX_DELTAS]]
    return {"pruned": dict(getattr(result, "pruned", {}) or {}),
            "verdicts_saved": int(getattr(result, "verdicts_saved", 0) or 0),
            "stop": {"reason": stop.get("reason"), "ended_by": stop.get("ended_by"), "spent": stop.get("spent"),
                     # D9: how often the model was asked again on an empty frontier (0 for search_det, always)
                     "reprompts": len(trace.of_kind("reprompt")),
                     # A16: how far past its wall the file actually ran, and how many candidates were not started
                     # because the wall passed mid-expansion. INSIDE `triage`, which ArmRow declares as one dict,
                     # rather than as new top-level row fields: report.load builds ArmRow(**row), so an undeclared
                     # field refuses the WHOLE row after the repair work is paid for (LEAD-3's standing rule, and
                     # the two waves it cost). Nesting needs no ArmRow change and cannot refuse a row.
                     "overrun_s": stop.get("overrun_s"),
                     "wall_skipped_candidates": stop.get("wall_skipped_candidates"),
                     # A18: the early stop's two numbers, and they read 0 with CRS_V4_EARLY_STOP off (the
                     # default). `early_stopped` is how much work the stop skipped; `early_stop_failed_full` is
                     # THE COST OF THE TRADE - how often the candidate that ended its expansion was then refused
                     # by the full panel, so the siblings never evaluated were given up for nothing. Nested in
                     # `triage` rather than promoted to row fields, per the ArmRow rule.
                     "early_stopped": stop.get("early_stopped_candidates"),
                     "early_stop_failed_full": stop.get("early_stop_failed_full")},
            "open_sites": dict(Counter(str(s.get("kind")) for s in at.get("sites") or [])), "open_sites_at": where,
            "ops": ops, "not_proposed": _top(skipped), "ai": ai, "deltas": deltas, "deltas_total": len(evaluated),
            "sites_by_placement": _placement(at.get("sites") or [])}


#: body pairs whose overlap is measured per input, at most (each pair is two `_cut_depth` calls on the kernel)
MAX_OVERLAP_PAIRS = 10
OVERLAP_TIMEOUT_S = 240.0


def overlap_triage(pool: Any, ws: Any, v_in: Any) -> dict | None:
    """The INPUT's body overlap as the owner's ruling needs it ("reported both ways": with and without a stratum for
    overlaps beyond fidelity), so either cut is computed from rows without a rerun. Per overlapping body pair (layer 1's
    `body_overlap` findings), both cuts measured by the kernel's own `body_kernel._cut_depth` (the measure `cut_by`
    declines on), with its method; per pair the cheaper cut is what a repair would need, and the FILE needs every pair,
    so `max_depth_mm` is the worst pair's cheaper cut, `within_bound` compares it with the fidelity bound. None when the
    input has no overlap. A failed measurement is recorded, never a reason to lose the row."""
    pairs: list[list[int]] = []
    for finding in getattr(v_in.valid, "hard", []) or []:
        if finding.code != "body_overlap" or len(finding.entities) < 2:
            continue
        try:
            pair = sorted(int(str(e)[1:]) for e in finding.entities[:2])
        except ValueError:
            continue
        if pair not in pairs and len(pairs) < MAX_OVERLAP_PAIRS:
            pairs.append(pair)
    if not pairs:
        return None
    result = pool.call("v4_overlap_depths", {"brep_path": ws.brep_path, "pairs": pairs}, timeout_s=OVERLAP_TIMEOUT_S)
    if not result.ok or result.value is None:
        return {"max_depth_mm": None, "method": None, "bound_mm": None, "within_bound": None, "pairs": [],
                "error": f"{result.status}: {result.error}"[:200]}
    rec = result.value
    out_pairs, worst = [], None
    for p in rec.get("pairs") or []:
        cuts = [c for c in (p.get("a_by_b"), p.get("b_by_a")) if c and c.get("depth_mm") is not None]
        need = min(cuts, key=lambda c: c["depth_mm"]) if cuts else None
        out_pairs.append({**p, "required_mm": None if need is None else need["depth_mm"],
                          "required_method": None if need is None else need["method"]})
        if need is not None and (worst is None or need["depth_mm"] > worst["depth_mm"]):
            worst = need
    bound = rec.get("bound_mm")
    return {"max_depth_mm": None if worst is None else worst["depth_mm"],
            "method": None if worst is None else worst["method"], "bound_mm": bound,
            "within_bound": None if worst is None or bound is None else worst["depth_mm"] <= bound,
            "diag_mm": rec.get("diag_mm"), "pairs": out_pairs, "measured_on": "input"}


def _placement(sites: list[dict]) -> dict[str, int]:
    """located = names an entity and is not coarse; coarse = the whole part (`sites._coarse_site`, or a finding that
    names only a body); unlocated = names nothing at all (an `unlocated` site, or a whole-part one with no entity)."""
    out = {"located": 0, "coarse": 0, "unlocated": 0}
    for s in sites:
        if s.get("coarse"):
            out["coarse"] += 1
        elif s.get("entities") and s.get("kind") != "unlocated":
            out["located"] += 1
        else:
            out["unlocated"] += 1
    return out


def failure_reason(exc: BaseException) -> str:
    return f"error: {type(exc).__name__}: {''.join(traceback.format_exception_only(type(exc), exc)).strip()[-300:]}"
