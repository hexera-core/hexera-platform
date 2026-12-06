# Responsibility: The one checker. Verdict assembles the three layers; `score` orders states by it.
# Owns: Declared, Verdict, `verdict`, `cheap_verdict`, `final_verdict`, `score`, and WHICH mesher decides clean
#       (`target_mode`, `default_members`, `final_members`, `clean_of`).
# Boundaries: no OCCT. Layer 1 is valid.py, layer 2 is the panel (panel.py, Tasks 3/4), layer 3 is
#             faithful.py. Nothing here meshes: members are injected or come from gmsh_members.
"""`verdict` is the search's reward, the delivery gate and the benchmark scoreboard at once.

THE TARGET MESHER (owner decision 2026-12-05, `settings.cad_repair.crs_target_mesher`). In `product` mode (the
default) a repair is judged against HEXERA'S OWN FEA mesh pass, the `product_fea` member (`product_member`): the
customer who repairs and meshes with Hexera needs "meshes with Hexera", and a failure of some other mesher is not
their problem. That pass costs up to tens of minutes, so it judges only the FINAL verdicts - the input (is it already
fine?) and the delivered output (`final_verdict`) - and rides on `Verdict.target`, never in `Verdict.panel`. The
search and the staged healer rank with `gmsh_prod` alone (`default_members`), the cheap proxy closest to the product
(Hexera's production FEA settings, without the product's sizing of every wall, retries or refill); it is the only
member in `Verdict.panel`, so everything that reads the panel - score, sites, defects, the customer's problems - sees
the proxy and never a mesher that does not decide. The other panel members (gmsh defaults, gmsh alt, Netgen) run on a
final verdict only as DIAGNOSTICS (`Verdict.diagnostics`, `settings.cad_repair.crs_panel_diagnostics`): reported, and
they decide nothing. In `portable` mode every one of the four panel members must pass, as before 2026-12-05.

An infrastructure failure is NOT a verdict. `CheckerUnavailable` (layer 1 or 3 could not be
measured) propagates out of `verdict` rather than becoming an unclean Verdict, so a flaky worker is
never scored as broken CAD. Panel results with status timeout/crashed ride in `panel` and count as
non-passes; they are never cached.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

from meshpipeline.cad.repair_v4.verdict.cache import VerdictCache, file_sha256, mesher_versions, panel_config_hash
from meshpipeline.cad.repair_v4.verdict.faithful import DeclaredIdError, FaithfulReport, check_faithful_steps
from meshpipeline.cad.repair_v4.verdict.valid import CheckerUnavailable, ValidReport, check_valid
from meshpipeline.cad.repair_v4.verdict.wall import (  # noqa: F401
    TooLateToStart,
    beyond_phase,
    clip_member_timeout,
    full_limit_room_s,
    member_scale,
    panel_worst_case_s,
    phase_deadline,
    remaining_s,
)
from meshpipeline.cad.repair_v4.worker_pool import WorkerPool

logger = logging.getLogger(__name__)
#: the member whose answer is the customer's question in `product` mode (`product_member.NAME`)
TARGET_MEMBER = "product_fea"
#: the cheap member the search ranks with in `product` mode: Hexera's production FEA settings in gmsh
PROXY_MEMBER = "gmsh_prod"
PRODUCT, PORTABLE = "product", "portable"
#: raised 3x by owner rule 2026-12-02 (was 300.0)
MEMBER_TIMEOUT_S = 900.0
#: lane C16: the doomed cap of BOTH tiers (`panel.run_panel`). Once a member fails the file cannot be clean, so the rest
#: get this budget and no retry. The slowest PASS on any of v4's 150 all-pass (clean) panels was 68.5 s (netgen), and
#: an all-pass panel is never doomed, so this changes no clean verdict; it bounds what a doomed panel can spend.
DOOMED_CAP_S = 60.0
UNMEASURED_SICN = -1.0  # a mesher that produced no mesh has no SICN; it ranks below any real one


#: B23: VERDICT-LEVEL PHASE TIMING, so "the verdict is the cost" can be read per LAYER rather than per file.
#: Seconds and call counts per phase, accumulated process-wide (the search judges states on several threads, so
#: the totals are a sum of concurrent work and are NOT a wall-clock breakdown; `wall_s` on the row is the wall).
#: Diagnostic only: nothing reads these to decide anything.
_PHASES = ("valid", "panel", "panel_cache_hit", "faithful", "faithful_skipped", "key")
_phase_lock = threading.Lock()
_phase_totals: dict[str, float] = {}


def _phase(name: str, seconds: float = 0.0) -> None:
    with _phase_lock:
        _phase_totals[f"{name}_s"] = _phase_totals.get(f"{name}_s", 0.0) + seconds
        _phase_totals[f"{name}_n"] = _phase_totals.get(f"{name}_n", 0.0) + 1


def verdict_phases() -> dict[str, float]:
    """The phase totals so far: `<phase>_s` seconds and `<phase>_n` calls, for `<phase>` in `_PHASES`."""
    with _phase_lock:
        return {k: (round(v, 3) if k.endswith("_s") else int(v)) for k, v in sorted(_phase_totals.items())}


def reset_verdict_phases() -> None:
    """Zero the totals. The eval calls this per (file, arm) so a row's phases are that row's own."""
    with _phase_lock:
        _phase_totals.clear()


class MemberResultLike(Protocol):
    """The part of Task 3's `MemberResult` this module reads."""

    @property
    def name(self) -> str: ...
    @property
    def status(self) -> str: ...
    @property
    def min_sicn(self) -> float | None: ...


class PanelMemberLike(Protocol):
    @property
    def name(self) -> str: ...
    def run(self, pool: WorkerPool, step_path: str, *, timeout_s: float) -> MemberResultLike: ...



def is_infrastructure_failure(result: Any) -> bool:
    """A timeout/crash the POOL caused (worker replaced, OOM, infrastructure kill), as the panel
    marks it with `error_kind == "infrastructure"`. A mesher that overran its limit or segfaulted
    on the geometry is the file failing the definition ("meshes within the normal time limit"), not
    this.

    The marker is `panel.INFRASTRUCTURE_KIND`, read at call time: importing this module is what
    `verdict/__init__` does first, so a name bound here at import would be bound before anything can
    follow a change to the constant (`test_panel`'s patch-then-import guard)."""
    kind = _panel_module().INFRASTRUCTURE_KIND
    return result.status in ("timeout", "crashed") and getattr(result, "error_kind", None) == kind


class InconclusiveVerdict(RuntimeError):
    """`score` was asked to rank a verdict that says nothing about the file."""


class PanelWallExhausted(CheckerUnavailable):
    """CRS v5 step 4: a panel was NOT started because the file's wall could not give its members the floor
    (`wall.TooLateToStart`). A `CheckerUnavailable` - every caller already treats it as "not measured", never as a
    bad part - and its own type so a row can say the file stopped on the WALL (`finish: checker_failed`, cause
    `wall`) rather than on a dead checker."""


PanelRunner = Callable[..., Sequence[Any]]


@dataclass(frozen=True)
class Declared:
    """Edits the repair claims, as face indices `F<k>`: `added` index the repaired shape, `removed`
    the original (see faithful.py)."""

    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Verdict:
    valid: ValidReport
    panel: list[Any]
    faithful: FaithfulReport | None
    clean: bool
    tier: Literal["cheap", "full"]
    # True when a panel member failed for pool reasons: the verdict says nothing about the file.
    # Not clean, not unclean: the scoreboard must exclude it and `score` refuses it.
    inconclusive: bool = False
    #: `product` mode, FINAL verdicts only (`final_verdict`): the `product_fea` member's result - the ONE answer that
    #: decides `clean` (`clean_of`). None on every search/cheap verdict and in `portable` mode.
    target: Any = None
    #: panel members that were meshed and DECIDE NOTHING (`product` mode, `crs_panel_diagnostics`): reported for
    #: triage and the eval's secondary columns; no score, site, defect or customer text reads them.
    diagnostics: list[Any] = field(default_factory=list)

    @property
    def counts_for_scoreboard(self) -> bool:
        return not self.inconclusive

    @property
    def meshes_with_hexera(self) -> bool | None:
        """What the customer reads (`RepairResultV5.meshes_with_hexera`): None when the verdict says nothing about
        the file (inconclusive), else `clean` - which in `product` mode IS "valid and Hexera's own mesh pass accepts
        it" on a final verdict (`clean_of`)."""
        return None if self.inconclusive else bool(self.clean)

    @property
    def out_of_scope(self) -> bool:
        """The input has infinite extent (layer 1 `unbounded_geometry`): MEASURED, and not a failure.

        Not clean (nothing certified it), not inconclusive (the checker measured it, so `counts_for_scoreboard` is
        True and the unmeasured rate does not move), and not a repair failure (no mesh was attempted and no repair
        could ever apply). The scoreboard reads this as its own stratum: such a file is kept out of the failing set
        and out of every arm's denominator, the way `no_solids` is, and is counted separately."""
        return bool(self.valid.unbounded)


def _panel_module() -> Any:
    return importlib.import_module("meshpipeline.cad.repair_v4.verdict.panel")


def target_mode() -> str:
    """`product` (Hexera's own mesh pass decides clean) or `portable` (all four panel members must pass):
    `settings.cad_repair.crs_target_mesher`, read at call time."""
    from meshpipeline.settings.cad_repair import crs_target_mesher

    return crs_target_mesher()


def final_members() -> list[Any]:
    """The members of a FINAL verdict (the input's and the delivered output's, `final_verdict`). `product` mode: the
    target (`ProductFEA`) and the proxy (`GmshProd`, so the input can still start a search ranked by it). `portable`
    mode: the full panel, exactly as `verdict`."""
    if target_mode() != PRODUCT:
        return default_members("full")
    product = importlib.import_module("meshpipeline.cad.repair_v4.verdict.product_member")
    members = importlib.import_module("meshpipeline.cad.repair_v4.verdict.gmsh_members")
    return [product.ProductFEA(), members.GmshProd()]


def diagnostic_members() -> list[Any]:
    """The panel members a FINAL verdict also meshes as diagnostics: in `product` mode with
    `crs_panel_diagnostics` on, every member of the four-mesher panel but the proxy; otherwise none."""
    from meshpipeline.settings.cad_repair import crs_panel_diagnostics

    if target_mode() != PRODUCT or not crs_panel_diagnostics():
        return []
    return [m for m in _portable_panel() if m.name != PROXY_MEMBER]


def _portable_panel() -> list[Any]:
    members = importlib.import_module("meshpipeline.cad.repair_v4.verdict.gmsh_members")
    netgen = importlib.import_module("meshpipeline.cad.repair_v4.verdict.netgen_member")
    return [members.GmshProd(), members.GmshDefault(), members.GmshAlt(), netgen.NetgenOCC()]


def member_named(name: str) -> Any:
    """The panel member called `name` - any of the four, whatever the mode - for a local re-run of the member a defect
    names (`local_verify`, `per_body`). The target (`product_fea`) is never one: it opens no defect."""
    for member in _portable_panel():
        if member.name == name:
            return member
    raise ValueError(f"no panel member named {name!r}")


def default_members(tier: Literal["cheap", "full"]) -> list[Any]:
    """THE SEARCH'S MEMBERS. `product` mode (the default, owner decision 2026-12-05): `GmshProd` alone on both tiers -
    the cheap proxy for Hexera's own mesh pass, which judges only final verdicts (`final_members`). A full search
    verdict is then "valid + the proxy passes": it tells the search when to stop and what to deliver, and the final
    verdict on the delivered output says whether Hexera meshes it.

    `portable` mode, as before 2026-12-05 - cheap: GmshDefault and GmshProd. Full: the four-mesher panel - gmsh prod
    FEA, gmsh defaults, gmsh alt and Netgen-via-OCC. Netgen is the only non-gmsh member.

    WHY GmshProd IS IN THE CHEAP TIER (lane B8). The cheap tier ranks search states and judges each staged-healer
    transaction. With GmshDefault alone it was blind to the member that failed most: in snapshot v1, 11 of 11 search
    states it passed failed the full panel, every one on gmsh_prod alone (low_quality at min SICN < 0.01, or HXT 3D
    failing outright). Re-judged natively, layer 1 + GmshDefault agreed with the full panel on 6 of 22 states, and
    with GmshProd added on 21 of 22; on v1's 38 inputs, 35 of 38 against 38 of 38. Neither Netgen nor GmshAlt
    would have caught one of them, and no GmshDefault SICN threshold separates them (GmshProd fails where
    GmshDefault reads 0.178 and passes where it reads 0.021). Cost: GmshProd's own meshing, ~1.1 s mean and 2.8 s
    worst on those states, against ~0.3 s for GmshDefault and ~4.7 s for the four members of a full verdict.
    The members are the FULL panel's own, configured identically, so a cheap failure is always a full failure."""
    members = importlib.import_module("meshpipeline.cad.repair_v4.verdict.gmsh_members")
    if target_mode() == PRODUCT:
        return [members.GmshProd()]
    if tier == "cheap":
        return [members.GmshDefault(), members.GmshProd()]
    return _portable_panel()


def adaptive_cheap_members(start: Any) -> list[Any]:
    """The cheap tier for a search or staged run that starts from a state with FULL verdict `start`: the static cheap
    members, plus every full-panel member `start` does not pass. A cheap verdict then sees every member already
    failing at the start (lane D7: v1's cheap passes were vacuous - gmsh_default passed at the start, so the cheap
    tier passed before any op acted), and still sees gmsh_prod on a start that passes everything (a stage can
    break it: B5). Members are the full panel's own, configured identically; a name the full panel does not have is
    ignored. `start` None gives the static cheap tier."""
    chosen = list(default_members("cheap"))
    failing = {str(r.name) for r in getattr(start, "panel", None) or () if str(r.status) != "pass"}
    have = {m.name for m in chosen}
    chosen += [m for m in default_members("full") if m.name in failing and m.name not in have]
    return chosen


def clean_of(
    *, tier: str, inconclusive: bool, valid: Any, panel: Sequence[Any], faithful: FaithfulReport | None,
    target: Any = None,
) -> bool:
    """The ONE rule for `Verdict.clean`: layer 1 VALID and layer 2, and nothing else.

    LAYER 2 IS THE TARGET WHEN THERE IS ONE (owner decision 2026-12-05). A final verdict in `product` mode carries the
    `product_fea` result as `target`: clean = valid + Hexera's own mesh pass accepts it, whatever the proxy in `panel`
    said. Without a target (every search verdict; `portable` mode) clean = valid + every member in `panel` passes -
    the proxy alone in `product` mode, the four-mesher panel in `portable` mode.

    OWNER DECISION 2026-11-24 (supersedes design section 7 items 1-3): clean = valid + panel. Layer 3 (faithful)
    is still measured and reported on every row - deviation, area and volume ratios, bbox ratio, body counts - and
    it NEVER gates clean and never refuses an edit. `faithful` stays in this signature so every caller keeps
    handing it over and nothing silently stops reporting it; the rule ignores it.

    A cheap verdict ran a partial panel, so it can never certify a file clean; an inconclusive one is neither
    clean nor unclean. A clean output that moved the part a long way is flagged for the owner by report.py
    (`gaming_flags`), not refused here."""
    if tier != "full" or inconclusive or not bool(valid.ok):
        return False
    if target is not None:
        return str(getattr(target, "status", "")) == "pass"
    return bool(panel) and all(r.status == "pass" for r in panel)


def _assemble(
    pool: WorkerPool,
    step: str,
    original: str,
    declared: Declared,
    tier: Literal["cheap", "full"],
    members: Sequence[Any] | None,
    cache: VerdictCache | None,
    run_panel: PanelRunner | None,
    original_units: str | None,
    valid_report: ValidReport | None = None,
    panel_threads: int | None = None,
    diagnostics: Sequence[Any] | None = None,
) -> Verdict:
    t = time.monotonic()
    if valid_report is not None:  # C18 P1: the caller PROVED layer 1's answer is the standing state's (`stages`)
        valid = valid_report
        _phase("valid_reused", time.monotonic() - t)
    else:
        valid = check_valid(pool, step, original_units=original_units)
        _phase("valid", time.monotonic() - t)
    if valid.unbounded:  # outside the definition, decided before anything meshes it: no panel, no layer 3, no cache
        return Verdict(valid, [], None, False, tier, False)

    chosen = list(members) if members is not None else default_members(tier)
    runner = run_panel or _panel_module().run_panel
    # the TARGET is never doomed-capped: once any other member failed, the cap would cut the one answer that decides
    # (`clean_of`) to 60 s. A panel without the target (every search verdict, `portable` mode) is capped as before.
    has_target = any(getattr(m, "name", None) == TARGET_MEMBER for m in chosen)
    results, clipped, rerun = _mesh_members(pool, step, chosen, tier, cache, runner, panel_threads,
                                            allow_cap=not has_target, rerun_clipped=not has_target)
    diag = _mesh_diagnostics(pool, step, diagnostics or (), tier, cache, runner, panel_threads)

    # Layer 3 is REPORTED, never a gate (`clean_of`), so it is measured on every row it can be measured on -
    # including one that failed layer 1, where the fidelity numbers still say what the repair did to the part.
    # It can also be unmeasurable (an unreadable or extent-less shape); that is not an error and not a verdict.
    #
    # B23, THE ONE EXCEPTION, and it changes no decision: on the CHEAP tier - the search's inner loop, hundreds
    # of candidates per file - an INVALID state's layer 3 is read by nobody. `score` zeroes keys 3 and 4 while
    # layer 1 fails (see its docstring: that zeroing is lane A's frontier fix), `clean_of` is already False, and
    # no row ever carries a cheap verdict's fidelity numbers - a row carries the delivered state's FULL verdict.
    # So the measurement is computed and discarded. It is skipped here and counted as skipped.
    faithful: FaithfulReport | None = None
    if tier == "cheap" and not valid.ok:
        _phase("faithful_skipped")
    else:
        t = time.monotonic()
        try:
            faithful = check_faithful_steps(
                pool, original, step, declared_added=declared.added, declared_removed=declared.removed
            )
        except (CheckerUnavailable, DeclaredIdError, ValueError) as why:
            logger.info("layer 3 not measured for %s (reported as unmeasured, it gates nothing): %s", step, why)
        _phase("faithful", time.monotonic() - t)

    target = next((r for r in results if getattr(r, "name", None) == TARGET_MEMBER), None)
    panel = [r for r in results if getattr(r, "name", None) != TARGET_MEMBER]
    # what DECIDES is what can make the verdict inconclusive: the target when there is one, else the panel. A proxy
    # or diagnostic that the pool lost says nothing about a file the target measured.
    deciding = [target] if target is not None else panel
    inconclusive = any(is_infrastructure_failure(r) for r in deciding)
    if clipped and target is None:
        # A TARGET'S TIMEOUT IS NEVER INCONCLUSIVE, clipped or not (`product_member`: "didn't mesh with Hexera yet";
        # standing eval 202612061804-3d9f excluded 5 of 19 files when a wall-clipped OUTPUT pass was read as
        # unmeasured). What follows is the four-member panel's rule (`portable`, and every panel without the target).
        #
        # ONLY A MEMBER THE CLIPPED CLOCK ITSELF STOPPED is inconclusive. The first version of this made a clipped
        # panel inconclusive on ANY non-pass member, which was both wrong and catastrophic:
        #   * WRONG, against this module's own rule four functions up - "a mesher that overran its limit or
        #     segfaulted on the geometry is the FILE failing the definition, not this" - so a member that FINISHED
        #     inside its clipped slot and reported a geometric failure is a fail, not an absence of a verdict.
        #   * CATASTROPHIC, because on the fast loop's own walls every input panel is clipped: 1200 s of file wall
        #     against a (4 + 2) x 300 s = 1800 s worst case. The dev population is SELECTED for failing members,
        #     so every dev file's input verdict became inconclusive, which raises InconclusiveVerdict, which
        #     `_run_search` turns into SearchUnavailable - no verdict at all, on every file. Measured on two dev
        #     parts that had run all day: 2 of 2 "the file was never measured".
        # A timeout under a clipped limit is still not the part's fault, which is the original concern and all that
        # survives of it: the clock I shortened is what stopped that member.
        #
        # WHAT WAS AND WAS NOT AFFECTED, measured by LEAD-3 on the live wave rather than inferred: NO WAVE WAS
        # AFFECTED AND NO PUBLISHED RESULT NEEDS RE-READING. Only `repair_v4`'s own entry point sets the file
        # deadline (`__init__.py`); `devtools/validation/v4_eval/arms.py` dispatches `search` /
        # `repair_sequentially` directly and sets none, so the wall module is INERT in the eval harness by design -
        # nothing clips there and this clause could not fire. Wave 202611242110 was checked live while the blanket
        # version was on the tip: 6 rows, inconclusive false on all 6, zero "ran CLIPPED" and zero
        # SearchUnavailable in any dev log. The blast radius was the ENGINE ENTRY POINT - the held-out run and
        # production-shaped callers - which is worse than a wave in one way (it cannot be re-run) and better in
        # another (today's numbers stand).
        # Lane F: a member re-run at its full limit is judged by the unclipped rule above, like any unclipped member.
        inconclusive = inconclusive or any(getattr(r, "status", "pass") == "timeout"
                                           and getattr(r, "name", None) not in rerun for r in deciding)

    clean = clean_of(tier=tier, inconclusive=inconclusive, valid=valid, panel=panel, faithful=faithful, target=target)
    return Verdict(valid, panel, faithful, clean, tier, inconclusive, target, diag)


def _mesh_members(pool: WorkerPool, step: str, chosen: Sequence[Any], tier: Literal["cheap", "full"],
                  cache: VerdictCache | None, runner: PanelRunner, panel_threads: int | None, *,
                  allow_cap: bool = True, rerun_clipped: bool = True) -> tuple[list[Any], bool, set[str]]:
    """(results in `chosen`'s order, was the per-member clock clipped, the members re-run at the full limit): the
    panel meshing of `_assemble` - doomed cap, parallel members, the wall's clip, the verdict cache and lane F's
    full-limit re-run. `allow_cap` False runs no doomed cap (a panel holding the target); `rerun_clipped` False runs
    no lane F re-run (a panel holding the target, whose timeout is already an answer, and the diagnostics, which
    decide nothing)."""
    sha = config = None
    panel: list[Any] | None = None
    # the doomed cap (lane C16), BOTH tiers, for a runner that takes it; a substituted runner (tests) runs as before.
    # The cheap tier too: the staged healer and the search judge with every member the start fails (adaptive), and
    # without the cap one hanging member cost 300 s + its 600 s retry on EVERY stage of a panel already doomed in
    # seconds (695d74ca7fa6: 2,575 of 2,636 staged s). On the stored cheap-only panels the cap loses 0 passes.
    takes_cap = allow_cap and "doomed_cap_s" in inspect.signature(runner).parameters
    cap: dict[str, Any] = {"doomed_cap_s": DOOMED_CAP_S} if takes_cap else {}
    # lane C22: once the file's INPUT has been judged, later panels run in the input's EVIDENCE order (fast
    # failures first, input hangs last), so the doomed cap lands on the hang. It changes who is capped, so it is in
    # the key with the cap. The input verdict itself (no order set yet) keeps DOOM_ORDER.
    order = _EVIDENCE_ORDER.get("order")
    if order and takes_cap and "order" in inspect.signature(runner).parameters:
        cap = {**cap, "order": list(order)}
    # D23.2: P (parallel panel members) is PER CALL: a full verdict (input, confirm, output) meshes its members at
    # once, up to CRS_V4_PANEL_THREADS; a cheap verdict (the search's inner loop, where candidates already run in
    # parallel) stays serial. P changes only WHEN members run, so it is NOT part of the cache key (`cap` is).
    # D25: a CHEAP call may ask for P too (the staged healer: no candidate workers to protect); the search's cheap
    # calls do not ask, so they stay serial
    want = full_panel_threads() if tier == "full" else (panel_threads or 1)
    threads = {"panel_threads": want} if (
        want > 1 and "panel_threads" in inspect.signature(runner).parameters) else {}
    # CRS v5 step 4: the per-member timeout scales with the part (`limits.budget_scale`, set per file through
    # `wall.set_member_scale`). Scale 1.0 is exactly MEMBER_TIMEOUT_S, so an unscaled file's cache key is unchanged;
    # a scaled one is keyed by the timeout it actually ran at.
    base_timeout = MEMBER_TIMEOUT_S * member_scale()
    # A16: WHAT MAY THIS PANEL ASK FOR? `run_panel`'s worst case is (members + 2) x timeout_s, and a call longer
    # than the wall's remainder cannot be stopped by a check that happens after it (measured: one 929.95 s panel
    # against a 900 s search wall). So the per-member timeout comes from what is LEFT, and a panel with no useful
    # time left raises `TooLateToStart` rather than guaranteeing an overrun.
    try:
        # the worst case of the path that will actually run: parallel members span ceil(n / P) + 2 slots, not n + 2
        member_timeout, clipped = clip_member_timeout(len(chosen), base_timeout,
                                                      threads=int(threads.get("panel_threads", 1)))
    except TooLateToStart as why:
        # Translated to the exception every caller ALREADY treats as infrastructure rather than a verdict: the
        # search records the candidate inconclusive and stops on its wall, the healer's transaction rolls back,
        # and `repair_v4` reports a file it did not measure. A part must never be called bad because a clock ran
        # out. (Translated here, not raised as CheckerUnavailable from `wall`, so `wall` stays import-free.)
        raise PanelWallExhausted(f"not starting a panel on {step!r}: {why}") from why
    if cache is not None and not clipped:
        t = time.monotonic()
        try:
            sha = file_sha256(step)
        except OSError as exc:  # a STEP that is not there is a broken export, not a file that failed
            raise CheckerUnavailable(f"cannot read {step!r} to key the verdict cache: {exc}") from exc
        config = panel_config_hash(chosen, base_timeout, mesher_versions(pool),  # fails closed, loudly
                                   extra=cap or None)
        _phase("key", time.monotonic() - t)
        # D23: ONE unit of a wave meshes a given STEP under a given panel; concurrent arms wait for its panel
        # (VerdictCache.single_flight), bounded by the panel's own worst case
        meshed: list[bool] = []

        def mesh() -> list[Any]:
            meshed.append(True)
            t_mesh = time.monotonic()
            try:
                return list(runner(pool, step, chosen, timeout_s=member_timeout, **cap, **threads))
            finally:
                _phase("panel", time.monotonic() - t_mesh)

        try:
            panel = cache.single_flight(sha, config, mesh, lease_s=lease_seconds(len(chosen), base_timeout))
        except Exception as exc:  # noqa: BLE001 - a STORE failure is a miss, never a verdict and never a crash
            if meshed:
                raise  # the meshing itself failed: once, as without a cache - never meshed a second time
            logger.warning("verdict cache unusable, meshing instead: %s: %s", type(exc).__name__, exc)
            cache.note_error()
            panel = None
        else:
            # B23: a panel the cache (or another unit's single flight) supplied, so this unit meshed nothing
            if not meshed:
                _phase("panel_cache_hit")
    if panel is None:
        # A CLIPPED PANEL IS NEVER STORED (LEAD-3's cache rule). It is a weaker measurement than the key promises:
        # `panel_config_hash` carries MEMBER_TIMEOUT_S, so storing a 40 s-per-member panel under the 300 s key would
        # hand every later reader a fail that is about the clock. Clipped panels therefore skip the cache entirely -
        # no read, no single-flight claim, no store - and the key keeps meaning exactly what it says.
        t_mesh = time.monotonic()
        panel = list(runner(pool, step, chosen, timeout_s=member_timeout, **cap, **threads))
        _phase("panel", time.monotonic() - t_mesh)
        if clipped:
            logger.info("panel on %s ran CLIPPED at %.1f s per member (%.1f s of wall left) and is NOT cached",
                        step, member_timeout, remaining_s() or -1.0)
    # LANE F: a member the CLIPPED clock stopped is re-run once at its FULL limit before the verdict is decided, when
    # the file's wall (less the delivery's reserve) has room for it; only when it has not does it stay inconclusive.
    rerun: set[str] = set()
    if clipped and tier == "full" and rerun_clipped:
        panel, rerun = _rerun_at_full_limit(pool, step, chosen, panel, runner, base_timeout,
                                            int(threads.get("panel_threads", 1)))

    return panel, clipped, rerun


def _mesh_diagnostics(pool: WorkerPool, step: str, members: Sequence[Any], tier: Literal["cheap", "full"],
                      cache: VerdictCache | None, runner: PanelRunner, panel_threads: int | None) -> list[Any]:
    """The diagnostic members' results (`Verdict.diagnostics`), doomed-capped like any panel without the target.
    They decide nothing, so anything that stops them - the wall, a dead checker - costs only the diagnostics."""
    if not members:
        return []
    try:
        return _mesh_members(pool, step, members, tier, cache, runner, panel_threads, rerun_clipped=False)[0]
    except CheckerUnavailable as why:
        logger.info("diagnostic members not measured on %s (they decide nothing): %s", step, why)
        return []


def _rerun_at_full_limit(pool: WorkerPool, step: str, chosen: Sequence[Any], panel: list[Any],
                         runner: PanelRunner, full_timeout: float, threads: int) -> tuple[list[Any], set[str]]:
    """(the panel, the names re-run) after re-running, ONCE and at `full_timeout` (the product limit), every member of
    a CLIPPED panel that timed out (lane F).

    MEASURED (lane B, PR #610, run subset-lane_b_cluster-202612040923-d067): a round reached 3 of 4 members passing,
    gmsh_alt timed out under the clipped limit, the verdict was inconclusive, the round's state was dropped and two
    files delivered 1 of 4. A timeout under a limit I shortened says nothing about the part; the measurement the
    product would make is the member at its own limit, so that is made when it fits.

    WITHIN THE FILE'S WALL: the re-run runs past the current phase (`wall.beyond_phase`) but its whole worst case must
    fit what is left of the FILE wall less the delivery's reserve (`wall.full_limit_room_s`). With room for the
    product's retry (T then 2T) it gets it, so a member that hangs at its full limit twice is the file's, exactly as
    in an unclipped panel; with room only for T it runs once without a retry; with less it is not re-run and stays
    inconclusive. Results replace the clipped ones by name, in the panel's order."""
    late = [r for r in panel if getattr(r, "status", "pass") == "timeout"]
    if not late:
        return panel, set()
    names = {getattr(r, "name", None) for r in late}
    members = [m for m in chosen if getattr(m, "name", None) in names]
    if not members:
        return panel, set()
    room = full_limit_room_s()
    p = max(1, min(threads, len(members)))
    retries = None
    for k in (1, 0):
        if room is None or panel_worst_case_s(len(members), full_timeout, threads=p,
                                              retry_slots=2 * k) <= room:
            retries = k
            break
    if retries is None:
        logger.info("clipped timeout(s) %s on %s NOT re-run at the full %.0f s limit: %.0f s of file wall left",
                    sorted(n for n in names if n), step, full_timeout, room or 0.0)
        return panel, set()
    params = inspect.signature(runner).parameters
    kw: dict[str, Any] = {}
    if "retries" in params:
        kw["retries"] = retries
    if p > 1 and "panel_threads" in params:
        kw["panel_threads"] = p
    t = time.monotonic()
    with beyond_phase():
        again = list(runner(pool, step, members, timeout_s=full_timeout, **kw))
    _phase("panel_full_limit_rerun", time.monotonic() - t)
    logger.info("re-ran clipped timeout(s) on %s at the full %.0f s limit (retries %d): %s", step, full_timeout,
                retries, ", ".join(f"{getattr(r, 'name', '?')}={getattr(r, 'status', '?')}" for r in again))
    by_name = {getattr(r, "name", None): r for r in again}
    return [by_name.get(getattr(r, "name", None), r) for r in panel], {str(n) for n in by_name if n in names}


#: lane C22: the current file's evidence order (`panel.evidence_order` of its INPUT verdict), set by the caller that
#: judged the input (the eval arms, the engine) and cleared when the file is done. Per PROCESS on purpose: the search's
#: candidate threads do not inherit context variables, and a process works on one file at a time.
_EVIDENCE_ORDER: dict[str, tuple[str, ...] | None] = {"order": None}


def set_evidence_order(input_verdict: Any | None) -> None:
    """Order this file's later panels by its INPUT's evidence; None clears it (DOOM_ORDER again)."""
    from meshpipeline.cad.repair_v4.verdict.panel import evidence_order

    _EVIDENCE_ORDER["order"] = None if input_verdict is None else evidence_order(input_verdict)


#: CRS v5 step 4 ("every file finishes", owner decision 2026-11-24): a FULL panel meshes its members in PARALLEL by
#: default - one thread per member of the four-mesher panel. Results are reduced in the caller's member order
#: (`panel._run_parallel`), so an all-pass panel is the serial panel result for result, and no verdict's `clean`
#: depends on the path. CRS_V4_PANEL_THREADS=1 restores the serial panel. The wave's pool is sized from this same
#: function (run_arm.pool_size), so the default and the pool cannot disagree.
DEFAULT_PANEL_THREADS = 4
PANEL_THREADS_ENV = "CRS_V4_PANEL_THREADS"


def full_panel_threads() -> int:
    """CRS_V4_PANEL_THREADS if set (1 = the serial panel), else DEFAULT_PANEL_THREADS."""
    from meshpipeline.settings.env import optional_env

    try:
        return max(1, int(optional_env("CRS_V4_PANEL_THREADS", "") or str(DEFAULT_PANEL_THREADS)))
    except ValueError:
        return DEFAULT_PANEL_THREADS


def lease_seconds(n_members: int, timeout_s: float = MEMBER_TIMEOUT_S) -> float:
    """How long a single-flight lease lives (D23): the panel's worst case run serially - every member to its
    timeout and its one retry at twice the budget - plus slack. A claimer that dies frees the file after this."""
    return n_members * timeout_s * 3 + 120.0


def _cache_get(cache: VerdictCache, sha: str, config: str) -> list[Any] | None:
    """A cache that cannot answer (a store outage) is a miss, never a verdict and never a crash."""
    try:
        return cache.get(sha, config)
    except Exception as exc:  # noqa: BLE001 - any store failure
        logger.warning("verdict cache unreadable, meshing instead: %s: %s", type(exc).__name__, exc)
        cache.note_error()
        return None


def _cache_put(cache: VerdictCache, sha: str, config: str, panel: Sequence[Any]) -> None:
    try:
        cache.put(sha, config, panel)
    except Exception as exc:  # noqa: BLE001 - the measurement stands; only its memo is lost
        logger.warning("verdict cache write failed: %s: %s", type(exc).__name__, exc)
        cache.note_error()


def verdict(
    pool: WorkerPool,
    step: str,
    original: str,
    *,
    declared: Declared | None = None,
    members: Sequence[Any] | None = None,
    cache: VerdictCache | None = None,
    run_panel: PanelRunner | None = None,
    original_units: str | None = None,
) -> Verdict:
    """The full verdict on `step`, repaired from `original` (the STEP the product was handed; for an
    injected benchmark file the DAMAGED input, never the clean source)."""
    return _phase_cut(lambda: _assemble(pool, step, original, declared or Declared(), "full", members, cache,
                                        run_panel, original_units))


def final_verdict(
    pool: WorkerPool,
    step: str,
    original: str,
    *,
    declared: Declared | None = None,
    members: Sequence[Any] | None = None,
    cache: VerdictCache | None = None,
    run_panel: PanelRunner | None = None,
    original_units: str | None = None,
    diagnostics: Sequence[Any] | None = None,
) -> Verdict:
    """The verdict that DECIDES for the customer: on the input (already fine? then it passes through untouched) and on
    the delivered output. `product` mode: `final_members` - Hexera's own mesh pass as `Verdict.target`, which decides
    `clean`, and the proxy in `panel` - plus `diagnostic_members` when they are switched on. `portable` mode: exactly
    `verdict`. Never in the search's inner loop: the product pass costs up to tens of minutes."""
    chosen = list(members) if members is not None else final_members()
    extra = list(diagnostics) if diagnostics is not None else diagnostic_members()
    return _phase_cut(lambda: _assemble(pool, step, original, declared or Declared(), "full", chosen, cache,
                                        run_panel, original_units, diagnostics=extra))


def _phase_cut(measure: Callable[[], Verdict]) -> Verdict:
    """`measure()`, with a checker call cut by its PHASE's end (`wall.phase`: the worker pool kills a call still
    running there, or does not start one) raised as `PanelWallExhausted` - the wall, which every caller already
    handles as "not measured, stop on the wall" - rather than as a dead checker."""
    try:
        return measure()
    except PanelWallExhausted:
        raise
    except (CheckerUnavailable, InconclusiveVerdict) as exc:
        end = phase_deadline()
        if end is not None and time.monotonic() >= end:
            raise PanelWallExhausted(f"cut at its phase's deadline: {type(exc).__name__}: {exc}") from exc
        raise


def cheap_verdict(
    pool: WorkerPool,
    step: str,
    original: str,
    *,
    declared: Declared | None = None,
    members: Sequence[Any] | None = None,
    cache: VerdictCache | None = None,
    run_panel: PanelRunner | None = None,
    original_units: str | None = None,
    valid_report: ValidReport | None = None,
    panel_threads: int | None = None,
) -> Verdict:
    """Layer 1, the cheap members (`GmshDefault`, `GmshProd`; `default_members("cheap")`) and layer 3. For the
    search's inner loop and the staged healer's transactions; never `clean`.

    `valid_report` (C18 P1): a layer-1 report the caller has PROVED is this file's - the staged healer's standing
    state, when `layer1_gate` says no solid, face count or free shell changed. Layer 1 is then not re-run; the panel
    and layer 3 still are, on THIS file. Only `stages._judge` passes it; the full tier never takes one.

    `panel_threads` (D25): cheap members meshed AT ONCE; None = 1 (the search, whose candidates already run in
    parallel). The two are independent: when P1 reuses layer 1, the panel still runs and still takes P."""
    return _phase_cut(lambda: _assemble(pool, step, original, declared or Declared(), "cheap", members, cache,
                                        run_panel, original_units, valid_report, panel_threads=panel_threads))


def with_brep_orientation(pool: Any, brep_path: str, v: Verdict) -> Verdict:
    """`v` made INVALID when the BREP it judged holds a solid of negative signed volume (lane C15). Layer 1 judges the
    STEP re-export, whose round trip re-orients an inside-out solid (dev 0051_00510567: -13.46 mm3 read back as
    +13.46), so the finding has to be made on the BREP, before the export hides it. Same code as layer 1's own:
    `non_positive_volume`, with `seen_on: brep`, and layer 1's own threshold (<= 0). A check that could not run (pool
    failure, the 120 s timeout) leaves validity as it was but is NOT silent: soft `orientation_unchecked` with why."""
    from meshpipeline.cad.repair_v4.verdict.valid import Finding

    def unchecked(why: str) -> Verdict:
        return replace(v, valid=replace(v.valid, soft=[*v.valid.soft, Finding("orientation_unchecked", [],
                                                                              {"reason": why[:200]})]))

    try:
        got = pool.call("valid_signed_volumes", {"brep_path": brep_path}, timeout_s=120.0)
    except Exception as exc:  # noqa: BLE001 - a pool that cannot answer says nothing about the part
        return unchecked(f"{type(exc).__name__}: {exc}")
    if not got.ok or got.value is None:
        return unchecked(f"{got.status}: {got.error}")
    neg = [(i, float(x)) for i, x in enumerate(got.value.get("volumes") or [], start=1) if float(x) <= 0.0]
    if not neg:
        return v
    found = [Finding("non_positive_volume", [f"S{i}"], {"volume": x, "seen_on": "brep (before the STEP export)"})
             for i, x in neg]
    return replace(v, valid=replace(v.valid, ok=False, hard=[*v.valid.hard, *found]), clean=False)


def least_change(v: Any) -> tuple[float, float, float]:
    """How far a state moved the part, SMALLER IS BETTER: (max deviation mm, |volume ratio - 1|, |bbox ratio - 1|).

    NO RIGID MOVEMENT LIMIT (owner, 2026-11-29): no deviation refuses a state, so among states that reach the SAME
    verdict level the one that changed the part least must win (`delivery_rank`). A quantity layer 3 did not measure
    is +inf: an unmeasured change never beats a measured one."""
    import math

    f = getattr(v, "faithful", None)

    def num(x: Any, base: float = 0.0) -> float:
        try:
            out = abs(float(x) - base)
        except (TypeError, ValueError):
            return math.inf
        return out if math.isfinite(out) else math.inf

    if f is None:
        return (math.inf, math.inf, math.inf)
    return (num(getattr(f, "max_dev_mm", None)), num(getattr(f, "volume_ratio", None), 1.0),
            num(getattr(f, "bbox_ratio", None), 1.0))


#: the cheap same-part check's answers (`repair_v5.edit_check`) as a rank, larger is better. None (not checked) ranks
#: with "unreliable": an unchecked state is neither preferred nor penalised against a checked one that could not tell
SAME_PART_RANK = {"pass": 2, "unreliable": 1, None: 1, "fail": 0}


def same_part_rank(verdict: str | None) -> int:
    """`SAME_PART_RANK` of a cheap same-part answer (an unknown answer ranks as unreliable)."""
    return SAME_PART_RANK.get(verdict, 1)


def delivery_rank(v: Any, s: Sequence[Any] | None, same_part: str | None = None) -> tuple:
    """The order a DELIVERY is chosen by, larger is better (CRS v5 lenient rules, plan section 5): VALID first, then
    PANEL PASSES, then the CHEAP SAME-PART CHECK (`same_part`: pass > unreliable or unchecked > fail), then LEAST
    CHANGE. A clean state (valid, every member passing) beats every unclean one; between two clean states the
    same-part answer decides, then `least_change`, then the rest of `score`; between two unclean states valid and
    panel passes (`score` keys 0 and 1), then the same-part answer, then the rest of `score`. `s` is `score(v)`
    (None when it could not be had: ranks below any score).

    Used by the search's best-state rule and v5's choice between the class repairs and the fallback, so neither
    delivers the FIRST clean result when a clean result that moved the part less was in hand (owner, 2026-11-29),
    nor a clean state the cheap check failed when one it passed was in hand."""
    clean = bool(getattr(v, "clean", False))
    change = tuple(-c for c in least_change(v)) if clean else ()
    head, tail = (tuple(s[:2]), tuple(s[2:])) if s is not None else ((), ())
    return (clean, s is not None, head, same_part_rank(same_part), change, tail)


def score(v: Verdict) -> tuple[int, int, float, float, int]:
    """(valid, panel passes, min SICN over members, -max deviation mm, -topology churn), compared
    lexicographically.

    KEY 0 IS LAYER 1 ALONE (owner decision 2026-11-24). It used to be "valid AND faithful", which made the
    search refuse an edit that moved the part: an unfaithful state tied with an invalid one. Layer 3 now only
    breaks ties - among states that are equally valid, equally meshable and equally good in SICN, the one that
    moved the part least still wins (keys 3 and 4) - so fidelity is preferred, never required.

    LAYER 3 RANKS ONLY VALID STATES (keys 3 and 4 are 0 while layer 1 fails). It is a TIE-BREAK, and an invalid
    state has nothing to tie: on the cheap tier an unfinished repair scores (0, 0, UNMEASURED) whatever it did, so
    deviation was the only key left and became the whole order - and because every op moves the part, it ranked
    the state that repaired LESS above the state that repaired more. Measured: the three-hole part (14 ops to
    clean, `test_native_repair_v4_waste`) stopped reaching clean at all, because filling the third hole deviates
    1.5 mm against 1.42 mm for leaving it open, so the frontier never expanded the filled state and `make_volume`
    was never proposed. Zeroing both keys while invalid restores the only honest order between unfinished states
    (the order they were proposed in) and keeps fidelity deciding where it has meaning: among finished, valid,
    equally meshable candidates. It also stops layer 3 refusing a staged edit through `stages` keep/rollback,
    which compares the same tuple - the decision says fidelity never refuses an edit.

    Raises `InconclusiveVerdict` for an inconclusive verdict: it must be re-run or dropped, never
    ranked (and never ranked as bad). Check `Verdict.counts_for_scoreboard` first.
    """
    if v.inconclusive:
        raise InconclusiveVerdict("a panel member failed for pool reasons; the verdict says nothing about the file")
    sicns = [r.min_sicn if r.min_sicn is not None else UNMEASURED_SICN for r in v.panel]
    dev = v.faithful.max_dev_mm if v.faithful is not None else 0.0
    churn = len(v.faithful.declared_added) + len(v.faithful.declared_removed) if v.faithful is not None else 0
    valid_ok = int(bool(v.valid.ok))
    return (
        valid_ok,
        sum(1 for r in v.panel if r.status == "pass"),
        min(sicns) if sicns else UNMEASURED_SICN,
        -dev if valid_ok else 0.0,
        -churn if valid_ok else 0,
    )


def bound_score(v: Any) -> tuple[int, int, float, float, int]:
    """`score`, and for an INCONCLUSIVE verdict its LOWER BOUND (lane F): every member that did not finish counted as
    not passing (`score` already counts a timeout or crash as a non-pass; only its refusal is lifted). A state ranked
    by it is never ranked above what it measured. Used where a state that is strictly better on the members that
    DID finish must not be thrown away (the class loop's best, the delivery gate), never to certify anything: an
    inconclusive verdict is still not clean."""
    if not getattr(v, "inconclusive", False):
        return score(v)
    return score(replace(v, inconclusive=False))


def _finished(r: Any) -> bool:
    """Did this member reach an answer about the file? A timeout or a pool failure did not."""
    return getattr(r, "status", "pass") != "timeout" and not is_infrastructure_failure(r)


def better_on_finished(old: Any, new: Any) -> bool:
    """Is `new` STRICTLY better than `old` on the members `new` finished (lane F): layer 1 no worse, no member that
    passed on `old` newly failing (a member that did not finish on `new` is not counted against it), and more
    members passing than `old` passed. Pure. True means the state must not be thrown away for its verdict being
    inconclusive; it does not make the verdict conclusive."""
    if old is None or new is None:
        return False
    if int(bool(getattr(getattr(new, "valid", None), "ok", False))) < int(
            bool(getattr(getattr(old, "valid", None), "ok", False))):
        return False
    before = {getattr(r, "name", None): getattr(r, "status", None) for r in getattr(old, "panel", None) or ()}
    passes = 0
    for r in getattr(new, "panel", None) or ():
        if not _finished(r):
            continue
        if r.status == "pass":
            passes += 1
        elif before.get(getattr(r, "name", None)) == "pass":
            return False                     # a member that passed before newly fails
    return passes > sum(1 for s in before.values() if s == "pass")
