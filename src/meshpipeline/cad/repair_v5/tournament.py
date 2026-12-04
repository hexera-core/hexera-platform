# Responsibility: CRS v5's ONE per-defect repair: a TOURNAMENT. The class menu's entrants each run on their own
#                 copy through heats (apply + safety guards -> local validity -> local mesh), the survivors are
#                 ranked, the winner is kept. Every candidate's outcome is a MATCH record: applied, or why not.
# Owns: `Entrant`, the entrant sources (`rule_seed`, `class_menu`, `DEFAULT_SOURCES`), parameter `variants`, the
#       part-size `Budget`, `Match`/`MatchLog`, `loss_guard`, `Tournament` (seq's `repair_defect` hook).
# Boundaries: the loop (order, relocation, rounds, panel) is `repair_v4.seq.repair_sequentially`; applying a repair
#             and deriving its parameters is `seq.apply_repair`/`seq.params_for`; aimability is `seq.aim_reason`;
#             local checks are `local_verify.verify_local`; the catastrophic-loss rule is `loss.check_loss`. This
#             module runs and ranks them, and keeps the log. It adds no op, no check and no guard of its own.
"""One tournament per defect (owner decision 2026-11-24, "TOURNAMENT FOR EVERY DEFECT").

ENTRANTS come from a list of SOURCES, in tier order. Step 3 has two: the RULE SEED (the class's rule repair, with
parameters from the measured cause - it always enters and wins ties, so v5 is never worse than its rule) and the
CLASS MENU (the class's other repairs, then parameter variants one step either side of the measured value). A
later source (retrieval, an agent) is one more function appended to the list. A source with `paid = True` (step 12's
AGENT, `agent_entrants.AgentSource`) is consulted only AFTER the free tiers' heats, with what they did in its brief
(`Brief.tried`, `Brief.solved`); it decides itself whether to enter (owner: only when no free entrant won, plus a
small exploration share of the solved ones) and its survivors are ranked with the free ones, so the seed still wins
ties. An entrant a source REJECTS (an agent proposal off the class menu) is logged as `rejected`, never run.

HEATS, per candidate, on its own copy (ops never mutate the state they are given):
  (a) apply: dropped when it does not apply (the op's or the parameter rule's reason) or a safety guard trips
      (`loss_guard`: catastrophic loss against the ORIGINAL input, or an output that is inside out);
  (a2) the CHEAP SAME-PART CHECK from the op record (`edit_check`, lenient-rules plan section 5): dropped only when
      it clearly FAILS; an "unreliable" answer keeps the candidate (the verifier judges the delivered file);
  (b) local validity on the touched bodies: dropped when the defect's code remains or a new hard code appears;
  (c) local mesh with the failing member on the touched bodies (mesher defects; `verify_local` does b and c).
RANK: defect gone > no new failures > same-part check (pass before unreliable) > least geometric deviation > least
volume change > rule seed > cheapest.
MOVED (CRS v5 fix #2): a candidate whose local check says the failure only MOVED (`loop.moving`: the worst element
left with a better min SICN, the member still failing) is kept as progress only when nothing repaired the defect
(best SICN first): the round's full check keeps or reverts it, the next round re-diagnoses the element where it went,
and the defect is never `fixed` for it.
Every entrant runs (no early stop on a surviving seed, owner 2026-11-29: the least change wins), except on the largest
parts (`budget_for`: sequential, first survivor) where the budget forbids it.

NOTHING IS FILTERED SILENTLY. v4 lost 52 of 72 prototype steps to filtering it never reported. Here a repair the
defect cannot be aimed at is an `unaimable` match with its reason, an entrant over the part's cap is `not_entered`,
one an early stop skipped is `not_run`, and each says why.
"""

from __future__ import annotations

import collections
import dataclasses
import math
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any

from meshpipeline.cad.repair_v4 import seq as Q
from meshpipeline.cad.repair_v4.local_verify import Defect, LocalResult
from meshpipeline.cad.repair_v4.ops import REGISTRY, OpFailed
from meshpipeline.cad.repair_v4.types import StableId
from meshpipeline.cad.repair_v4.verdict import wall
from meshpipeline.cad.repair_v4.verdict.assemble import PanelWallExhausted, same_part_rank
from meshpipeline.cad.repair_v4.workspace import Workspace
from meshpipeline.cad.repair_v5 import edit_check as EC
from meshpipeline.cad.repair_v5 import events as EV
from meshpipeline.cad.repair_v5 import mirror as MR

Repair = Q.Repair
Pair = tuple[StableId, StableId]

#: the owner's cap: at most this many entrants in one tournament
#: raised by owner rule 2026-12-02 (was 6)
MAX_ENTRANTS = 12
# --- PART-SIZE BUDGET. PROVISIONAL: placeholders pending step 1's paired-baseline data (wall and memory vs face
# count). They exist because v4's VMs were OOM-killed: every parallel copy holds its own shape in a worker. ---------
#: up to this many faces: all entrants, in parallel copies
SMALL_PART_MAX_FACES = 1_000
#: up to this many faces: fewer entrants, fewer at once
LARGE_PART_MAX_FACES = 10_000
LARGE_PART_MAX_ENTRANTS = 3
LARGE_PART_PARALLEL = 2
# above LARGE_PART_MAX_FACES: entrants one at a time in tier order, stopping at the first that survives every heat


@dataclass(frozen=True)
class Budget:
    entrants: int
    parallel: int
    early_stop: bool
    why: str


def budget_for(n_faces: int) -> Budget:
    if n_faces <= SMALL_PART_MAX_FACES:
        return Budget(MAX_ENTRANTS, MAX_ENTRANTS, False, f"{n_faces} faces: parallel")
    if n_faces <= LARGE_PART_MAX_FACES:
        return Budget(LARGE_PART_MAX_ENTRANTS, LARGE_PART_PARALLEL, False, f"{n_faces} faces: large, fewer entrants")
    return Budget(MAX_ENTRANTS, 1, True, f"{n_faces} faces: largest, sequential with early stop")


def face_count(ws: Any) -> int:
    return sum(1 for sid in (getattr(ws, "ids", None) or {}) if str(sid)[:1] == "F")


# --- entrants -------------------------------------------------------------------------------------------------

RULE_SEED = "rule_seed"
CLASS_MENU = "class_menu"
#: step 12: the model's entrants (`agent_entrants.AgentSource`)
AGENT = "agent"


@dataclass(frozen=True)
class Entrant:
    repair: Repair
    tier: str
    #: per step, merged over `params_for`'s derived parameters (a parameter VARIANT); () = as derived
    overrides: tuple[dict, ...] = ()
    note: str = ""
    #: why the source refused this proposal (off the class menu, a parameter out of range...): logged, never run
    rejected: str = ""

    @property
    def seed(self) -> bool:
        return self.tier == RULE_SEED

    @property
    def key(self) -> tuple:
        return (self.repair, tuple(tuple(sorted(o.items())) for o in self.overrides))


@dataclass(frozen=True)
class Brief:
    """What a source is told: the defect (re-located onto `ws`), its class menu (rule repair first), the pair."""

    defect: Defect
    menu: tuple[Repair, ...]
    ws: Workspace
    pair: Pair | None = None
    #: for a PAID source only: every candidate the free tiers ran on this defect, and whether one of them won
    tried: tuple[Match, ...] = ()
    solved: bool = False


#: a source of entrants. Step 12 appends an agent source (`paid = True`) to `DEFAULT_SOURCES`.
EntrantSource = Callable[[Brief], list[Entrant]]


def is_paid(source: EntrantSource) -> bool:
    return bool(getattr(source, "paid", False))


def rule_seed(brief: Brief) -> list[Entrant]:
    return [Entrant(brief.menu[0], RULE_SEED, note="the class's rule repair")] if brief.menu else []


def class_menu(brief: Brief) -> list[Entrant]:
    """The menu's other repairs, then the parameter variants of every repair on it (the seed's first)."""
    out = [Entrant(r, CLASS_MENU, note="class menu") for r in brief.menu[1:]]
    for r in brief.menu:
        out.extend(Entrant(r, CLASS_MENU, (v,), note=f"variant of the measured {next(iter(v))}")
                   for v in variants(r, brief))
    return out


DEFAULT_SOURCES: tuple[EntrantSource, ...] = (rule_seed, class_menu)

#: op -> (the parameter a variant moves, the ordered values it steps along). A variant is ONE step either side of the
#: value `params_for` derived, plus the op's own default: around the measurement, never a sweep.
_SPLIT_ANGLES = (45, 60, 90)           # = ops.shells._SPLIT_ANGLES, the staged/det angles
_TRIM_PADS = (0.01, 0.05)              # = search._TRIM_PADS (not imported: search is the v4 driver)
VARIANT_STEPS: dict[str, tuple[str, tuple[float, ...]]] = {
    "split_aligned": ("segments", ()),           # () = the op's own schema enum
    "split_angle": ("max_deg", _SPLIT_ANGLES),
    # round 2 fix G: the fine angular split, one step either side of the measured angle
    "split_turn": ("max_deg", (5, 10, 15, 22.5, 30, 45, 90)),     # divisors of 90 (`facet_local.snap_turn`)
    # lane G: the mirror break's cut share, one step either side (0.3 cleared 985's gmsh_alt locally, 0.37 left 0.0095)
    "split_mirror": ("at", (0.25, 0.3, 0.37)),
    "tighten_tolerances": ("target_rel", (1e-6, 1e-5, 1e-4)),
    "trim_unbounded": ("pad_fraction", _TRIM_PADS),
    # v5 step 8: the sliver threshold, a decade either side of the default share of the part's volume
    "fragment_drop_small": ("max_fraction", (1e-4, 1e-3, 1e-2)),
    # step 11: the ladder is the MEASURED gap levels (`cause["sew_ladder_mm"]`, open_shell): "sew at the next gap"
    "sew_gap": ("tol_mm", ()),
}
#: op -> the cause key holding a MEASURED ladder, used before the op's schema enum
CAUSE_LADDERS = {"sew_gap": "sew_ladder_mm"}


def _ladder(op: str, key: str, given: tuple[float, ...]) -> tuple[float, ...]:
    if given:
        return given
    schema = getattr(REGISTRY.get(op), "params_schema", {}) or {}
    return tuple(sorted((schema.get("properties", {}).get(key) or {}).get("enum") or ()))


def variants(repair: Repair, brief: Brief) -> list[dict]:
    """Override dicts for the one-op `repair`'s variants on this defect; [] when it has none or no derivable value."""
    if len(repair) != 1 or repair[0] not in VARIANT_STEPS:
        return []
    op = repair[0]
    key, given = VARIANT_STEPS[op]
    measured = (brief.defect.cause or {}).get(CAUSE_LADDERS.get(op, ""))
    ladder = tuple(sorted(float(v) for v in measured if v and v > 0)) if measured else _ladder(op, key, given)
    live = set(brief.ws.ids) if getattr(brief.ws, "ids", None) else None
    try:
        value = Q.params_for(op, brief.defect, pair=brief.pair, live=live)[1].get(key)
    except Q.NoParameters:
        return []
    if not ladder or not isinstance(value, (int, float)) or value <= 0:
        return []
    at = min(range(len(ladder)), key=lambda i: abs(math.log(ladder[i]) - math.log(value)))
    picks = [ladder[i] for i in (at - 1, at + 1) if 0 <= i < len(ladder)]
    default = Q.DEFAULT_PARAMS.get(op, {}).get(key)
    if default is not None:
        picks.append(default)
    return [{key: v} for v in dict.fromkeys(picks) if v != value]


# --- the guards (heat a): the existing rules, not new ones ------------------------------------------------------


@dataclass(frozen=True)
class Guarded:
    refused: str | None
    #: |1 - output volume / input volume| against the ORIGINAL input (None when not measured)
    volume_change: float | None = None
    #: CRS rule 3: the destroyed-part SIGNAL (`loss.LossReport.reason`), never a refusal. A destroyed candidate ranks
    #: below every intact one in its heat (`_rank`); None = intact or not measured
    destroyed: str | None = None
    #: the plain output / input volume ratio and the common volume's share of the input (`loss.LossReport`), for the
    #: cheap same-part check (`edit_check`); None when not measured
    volume_ratio: float | None = None
    part_kept: float | None = None


Guard = Callable[[Any, Workspace, Workspace], Guarded]


def loss_guard(pool: Any, before: Workspace, after: Workspace) -> Guarded:
    """`loss.check_loss` against the lineage's ORIGINAL input: refuses an output with more inside-out (or
    unorientable) solids than the input had. A destroyed part (B22's thresholds: <10% of the part or of any body) is a
    SIGNAL since CRS rule 3 (`Guarded.destroyed`): the candidate plays on and ranks below every intact one. A
    degenerate Boolean is the op's own refusal (`cut_degenerate`) and arrives as not-applied. Unmeasured refuses
    nothing."""
    from meshpipeline.cad.repair_v4.loss import check_loss

    report = check_loss(pool, after.original, after.brep_path)
    change = abs(1.0 - float(report.volume_ratio)) if report.volume_ratio is not None else None
    ratio, kept = report.volume_ratio, report.part_kept
    destroyed = (f"{report.reason} (part kept {report.part_kept}, lost bodies {list(report.lost_bodies)})"
                 if report.destroyed else None)
    inv = report.detail.get("inverted") or {}
    worse = int(inv.get("output") or 0) > int(inv.get("input") or 0) or int(inv.get("unorientable_output") or 0) > len(
        inv.get("unorientable_input") or ())
    if worse:
        return Guarded(f"inside_out: the output has more inverted solids than the input ({inv})", change, destroyed,
                       ratio, kept)
    return Guarded(None, change, destroyed, ratio, kept)


#: keys under `Diff.params["measured"]` that are a geometric deviation in mm (faces.py `_two_way`, rebuild_face's
#: boundary shift, fill_loop's fit, tweak's moved distance). The split/imprint ops are exact and measure none.
DEVIATION_KEYS = ("old_to_new", "new_to_old", "boundary_shift", "fill_to_surroundings", "moved_mm")


def deviation_of(diffs: Sequence[Any]) -> float | None:
    got = [float(v) for d in diffs for k, v in ((getattr(d, "params", None) or {}).get("measured") or {}).items()
           if k in DEVIATION_KEYS and isinstance(v, (int, float)) and math.isfinite(v)]
    return max(got) if got else None


# --- the match log --------------------------------------------------------------------------------------------

#: the reason key of a candidate stopped by the FILE wall (`PanelWallExhausted`): a wall stop, never a failed repair
WALL = "wall"

#: results that mean the candidate never reached heat (a)
NOT_TRIED = ("unaimable", "not_entered", "not_run", "rejected")


@dataclass
class Match:
    """One candidate of one tournament."""

    defect_id: str
    defect_class: str
    cause: str
    tier: str
    op: str
    params: list[dict]
    applied: bool
    #: the counts' key for why (e.g. `OpDeclined`, `NoParameters`, `unaimable`, `catastrophic_loss`), and in words
    reason_key: str
    reason: str
    #: the furthest heat reached: aim, apply, guard, validity, mesh
    heat: str
    #: unaimable | not_entered | not_run | rejected | not_applied | guard_refused | not_checked | still_there |
    #: new_defect | survived | won
    result: str
    pair: str | None = None
    deviation_mm: float | None = None
    volume_change: float | None = None
    #: CRS rule 3: the destroyed-part signal the guard read (`Guarded.destroyed`), None = intact or not measured
    destroyed: str | None = None
    wall_s: float = 0.0
    #: close_faces (step 7): predicted crossings per member before and after this candidate, and the local mesh's
    #: answer (`member: status/kind`) - the face-by-face instrument
    predicted_before: dict | None = None
    predicted_after: dict | None = None
    mesh_result: str | None = None
    #: which tournament of the run this candidate was in (1, 2, ...; 0 = not a tournament, e.g. the conformal pass)
    tournament: int = 0
    #: the cheap same-part check's answer (`edit_check`: pass / fail / unreliable; None: not reached)
    same_part: str | None = None

    def line(self) -> str:
        params = "; ".join(", ".join(f"{k}={Q._short(v)}" for k, v in sorted(p.items())) for p in self.params if p)
        extra = "" if self.result in NOT_TRIED else (
            f" (dev {_num(self.deviation_mm)}, vol {_num(self.volume_change)}, {self.wall_s:.1f} s)")
        why = f": {self.reason}" if self.reason else ""
        if self.destroyed:
            why += f" [destroyed-part signal: {self.destroyed}]"
        return f"  match [{self.tier}] {self.op}{{{params}}} -> {self.result} at {self.heat}{why}{extra}"

    def row(self) -> dict[str, Any]:
        return asdict(self)


def _num(v: float | None) -> str:
    return "-" if v is None else f"{v:.3g}"


@dataclass
class MatchLog:
    records: list[Match] = field(default_factory=list)

    def counts(self) -> dict[str, Any]:
        """Per run: attempts (candidates that reached heat a), applied, not_applied by reason, unaimable, and the
        rest of the outcomes by name."""
        tried = [r for r in self.records if r.result not in NOT_TRIED]
        return {"attempts": len(tried), "applied": sum(r.applied for r in tried),
                "not_applied": dict(collections.Counter(r.reason_key for r in tried if not r.applied)),
                "unaimable": sum(r.result == "unaimable" for r in self.records),
                "results": dict(collections.Counter(r.result for r in self.records)),
                "won_by_tier": dict(collections.Counter(r.tier for r in self.records if r.result == "won")),
                "by_class": self.by_class()}

    def by_class(self) -> dict[str, Any]:
        """Per defect class: tournaments, tournaments won, and per SOURCE (tier) its win rate - tournaments it won
        over tournaments it had a candidate reach heat (a) in (owner: a source that does not beat the rule in a class
        is switched off, so this is the number that decides it)."""
        games: dict[int, list[Match]] = collections.defaultdict(list)
        for r in self.records:
            if r.tournament:
                games[r.tournament].append(r)
        out: dict[str, Any] = {}
        for rows in games.values():
            row = out.setdefault(rows[0].defect_class, {"tournaments": 0, "won": 0, "tiers": {}})
            row["tournaments"] += 1
            row["won"] += any(r.result == "won" for r in rows)
            for tier in dict.fromkeys(r.tier for r in rows if r.result not in NOT_TRIED):
                t = row["tiers"].setdefault(tier, {"entered": 0, "won": 0})
                t["entered"] += 1
                t["won"] += any(r.tier == tier and r.result == "won" for r in rows)
        for row in out.values():
            for t in row["tiers"].values():
                t["rate"] = round(t["won"] / t["entered"], 3)
        return out


# --- the tournament -------------------------------------------------------------------------------------------

#: ties: deviations within this (mm) and volume changes within this (fraction) are equal, so the seed wins them
DEVIATION_TIE_MM = 1e-4
VOLUME_TIE = 1e-4

# --- CRS v5 r2: every defect gets a turn. MEASURED on the step-13 wave (4a263b160, 95 dev rows): 45 files had 222
# defects never tried, because ONE tournament could take the class loop's whole share (b25999e0f8be: 680 s on its
# first defect, six cheap ones never reached; e357818b22f8 1000 s; 7e626274654e 992 s). Each tournament now gets a
# SLICE of what the loop has left: its fair share among the defects still to try, never under `MIN_SLICE_S`; an op's
# timeout is the slice, no entrant starts after it, and a defect its slice cut short gets a second turn at the
# round's end (`seq`) with what the others left. Per-class tournament wall on the same wave (median / p90 s):
# overlap 8/79, invalid_brep 11/165, low_quality 17/120, close_faces 63/329.
#: the shortest slice a tournament is given (a slice shorter than this could not apply the cheapest repair menu)
MIN_SLICE_S = 30.0
#: an applied candidate whose local check would get less than this before the loop's deadline is not checked (a
#: SLICE stop: the check cannot finish, and the loop's wall is a hard cap)
MIN_LOCAL_S = 5.0
#: no entrant (nor the paid tier) is started with less than this left of its tournament's slice: an op given 1-3 s is
#: killed before it can apply anything (fix 5, measured on fa37bbd5673b: conformalise took ~8 s where it applied)
MIN_START_S = 10.0
#: why an entrant was stopped by its tournament's slice (`Match.reason_key`); the defect may get a second turn
SLICE = Q.SLICE
#: CRS v5 r2 fix I: an overlap cluster plays at most this many pair tournaments per round (the most any cluster of
#: the round-2 wave played with an entrant actually run was 9), and none with under `MIN_PAIR_S` of the loop left
#: raised 3x by owner rule 2026-12-02 (was 16)
MAX_CLUSTER_PAIRS = 48
MIN_PAIR_S = 1.0
#: why a cluster's pair was not played: the cluster's per-round cap (`MAX_CLUSTER_PAIRS`)
CLUSTER_CAP = "cluster_cap"
#: CRS v5 overlap throughput (wave snap-nrm-202611290944: 17 of the 23 invalid files with overlaps never got to play
#: their pairs): a cluster of this many pairs or more is first played WHOLE, under this cause kind (its menu row)
MIN_WHOLE_PAIRS = 2
WHOLE_CLUSTER = "whole_cluster"


#: CRS v5 fix #2: a low_quality candidate that moved the worst element away (better min SICN) while the member still
#: fails. Kept as PROGRESS when nothing repaired the defect - the round's full check keeps or reverts it and the next
#: round re-diagnoses the element where it went - but never counted as a repair (`Match.result`, `skipped_why`)
MOVED = "moved"


# --- SIBLINGS (CRS v5 blocker round 2, shaft): the same feature elsewhere in the body ---------------------------------
# A mesher stops at its FIRST failure, so a body with two copies of one bad feature (a mirrored fillet pair) names one
# per round, and a repair of that one reads "still there": the body's local mesh fails at the copy. Measured on
# f9501251fb30 / 37b6afa4cf69 (lab, 2026-12-01): the housing B7 alone fails gmsh_default at the 4.6 mm fillet pair
# F370-F376; defeature and split_turn cleared that pair (the predictor read 0 crossings on it) and the local mesh still
# failed, at its mirror image (y -46.3 -> +46.3, same cylinders, same areas). The 2D predictor over the whole body
# sees BOTH pairs crossing. So: a facet_crossing_local defect a body fails ALONE is first played WIDENED to every other
# local crossing pair of that body with the same SIGNATURE (relation, cause kind, surface types, areas within
# `SIBLING_AREA_TOL`) at the same member; each entrant then repairs every copy at once, and is verified like any
# other (the predictor on every watched pair, the local mesh of the body). When nothing survives the widened
# tournament, the defect is played as diagnosed, so a bad sibling application costs time, never a repair.

#: two crossing pairs are copies of one feature when their faces' areas agree within this share
SIBLING_AREA_TOL = 0.1
#: at most this many sibling pairs join one defect
MAX_SIBLINGS = 4
SIBLING_RELATIONS = ("same_face", "adjacent", "touching")


def _area(facts: dict | None) -> float | None:
    v = (facts or {}).get("area_mm2")
    return float(v) if isinstance(v, (int, float)) and v > 0 else None


def signature(row: dict, faces: dict, h_mm: float) -> tuple | None:
    """(relation, cause kind, surface types, areas) of one measured crossing pair, or None when it cannot be told
    (a face unmeasured). Pure."""
    from meshpipeline.cad.repair_v5 import facet_local as FL

    pair = list(dict.fromkeys((row["a"], row["b"])))
    facts = [faces.get(f) for f in pair]
    areas = [_area(f) for f in facts]
    if any(a is None for a in areas):
        return None
    kind, _about = FL.cause_kind(row, faces, h_mm)
    order = sorted(range(len(pair)), key=lambda i: (str((facts[i] or {}).get("type")), areas[i]))
    return (row.get("relation"), kind, tuple(str((facts[i] or {}).get("type")) for i in order),
            tuple(areas[i] for i in order))


def same_signature(a: tuple | None, b: tuple | None, tol: float = SIBLING_AREA_TOL) -> bool:
    """Two signatures of one feature: relation, kind and types equal, each area within `tol`. Pure."""
    if a is None or b is None or a[:3] != b[:3] or len(a[3]) != len(b[3]):
        return False
    return all(abs(x - y) <= tol * max(x, y) for x, y in zip(a[3], b[3], strict=True))


def siblings(cause: dict, rows: list[dict], faces: dict, *, member: str | None) -> list[dict]:
    """The crossing `rows` (stable ids, one body's) that are COPIES of the cause's own pair: local, crossing at
    `member`, sharing no face with what the cause already watches, with the cause pair's signature. Pure."""
    from meshpipeline.cad.repair_v5 import facet_local as FL

    h = float(cause.get("h_mm") or 0.0)
    pair = cause.get("pair") or []
    if len(pair) != 2 or h <= 0:
        return []
    own = next((r for r in rows if {r["a"], r["b"]} == set(pair)), None)
    known = {**(cause.get("faces") or {}), **faces}
    mine = signature(own or {"a": pair[0], "b": pair[1], "relation": cause.get("relation"),
                             "edge_angle_deg": cause.get("edge_angle_deg")}, known, h)
    if mine is None or mine[1] != cause.get("kind"):
        return []
    watched = set(cause.get("watch") or ()) | set(pair) | set(cause.get("aim") or ())
    out: list[dict] = []
    for r in sorted(rows, key=lambda r: -FL._member_count(r, member)):
        if r.get("relation") not in SIBLING_RELATIONS or not FL._member_count(r, member):
            continue
        if {r["a"], r["b"]} & watched:
            continue
        if same_signature(mine, signature(r, known, h)):
            out.append(r)
            watched |= {r["a"], r["b"]}
        if len(out) >= MAX_SIBLINGS:
            break
    return out


def widen(defect: Defect, sibs: list[dict], faces: dict) -> Defect:
    """`defect` aimed at its own pair AND its sibling pairs: every face list of the cause extended with theirs (the
    ops read their targets off it: aim, turn_faces, ends, op_targets) and its sizes the largest of all. Pure."""
    from meshpipeline.cad.repair_v5 import facet_local as FL

    cause = dict(defect.cause or {})
    h = float(cause.get("h_mm") or 0.0)

    def extend(key: str, more: list) -> None:
        cause[key] = list(dict.fromkeys([*(cause.get(key) or []), *more]))

    for r in sibs:
        _kind, about = FL.cause_kind(r, faces, h)
        extend("aim", list(about))
        extend("watch", [r["a"], r["b"]])
        extend("turn_faces", FL.turn_faces([r], faces))
        if cause.get("kind") == "sliver":
            sized = FL.sliver_sizes([(faces.get(f) or {}).get("sliver") or {} for f in about])
            extend("ends", list(sized.get("ends") or []))
            for k in ("max_dev_mm", "max_width_mm", "refit_tol_mm", "max_length_mm"):
                if k in sized:
                    cause[k] = max(float(cause.get(k) or 0.0), float(sized[k]))
        targets = dict(cause.get("op_targets") or {})
        if "split_turn" in targets:
            targets["split_turn"] = list(dict.fromkeys([*targets["split_turn"], *FL.turn_faces([r], faces)]))
        cause["op_targets"] = targets
        for f in (r["a"], r["b"]):
            if faces.get(f) and str(f) not in (cause.get("faces") or {}):
                cause["faces"] = {**(cause.get("faces") or {}), str(f): faces[f]}
    params = dict(cause.get("op_params") or {})
    turns = [FL.turn_deg(faces.get(f) or {}) for r in sibs for f in FL.turn_faces([r], faces)]
    if "split_turn" in params and any(t for t in turns):
        params["split_turn"] = {**params["split_turn"],
                                "max_deg": min([float(params["split_turn"]["max_deg"]), *(t for t in turns if t)])}
    cause["op_params"] = params
    cause["siblings"] = [[r["a"], r["b"]] for r in sibs]
    named = ", ".join(f"{r['a']}-{r['b']}" for r in sibs)
    return dataclasses.replace(defect, cause=cause,
                               rule=f"{defect.rule}; + {len(sibs)} sibling pair(s) of the same signature: {named}")


#: the ops a WIDENED defect is played with: the pure splits (exact, nothing moves - the same split on every copy).
#: Measured on f9501251fb30 (lab, 2026-12-01): with the whole sliver ladder on both fillet pairs merge_sliver and
#: defeature each ran into their 242 s op timeout and the split the copies needed was left unchecked at the loop's
#: wall; split_turn alone on both pairs took 5 s and cleared gmsh_default's overlapping facets on the whole part
SIBLING_OPS = frozenset({"split_turn", "split_angle", "split_closed", "split_aligned", "split_continuity"})


def sibling_menu(defect: Defect, menu: Sequence[Repair]) -> tuple[Repair, ...]:
    """`menu` for a defect widened to its siblings: its pure splits only (`SIBLING_OPS`), in order; any other
    defect's menu unchanged. Pure."""
    if not (defect.cause or {}).get("siblings"):
        return tuple(menu)
    return tuple(r for r in menu if all(op in SIBLING_OPS for op in r))


#: the member failures that are a QUALITY defect of their own (low_quality's), not a crossing
QUALITY_KINDS = frozenset({"low_quality", "inverted_elements"})


def crossing_cleared(defect: Defect, detail: dict) -> bool:
    """A facet_crossing_local candidate whose local check says the CROSSING is gone while the member still fails -
    on quality: the predictor reads no crossing at the member, and the member's mesh fails with a quality kind, not
    the defect's code. Measured on f9501251fb30 (lab, 2026-12-01): split_turn on the housing's two fillet pairs
    took gmsh_default on the body from overlapping_facets to low_quality (the housing's other defect, its tiny
    edges), and the tournament threw it away as "still there". Pure."""
    from meshpipeline.cad.repair_v5 import facet_local as FL

    if defect.cls != FL.CLASS or defect.kind != "mesher" or defect.code in QUALITY_KINDS:
        return False
    if detail.get("member_status") != "fail" or detail.get("member_error_kind") not in QUALITY_KINDS:
        return False
    after = detail.get("predicted_after")
    if not isinstance(after, dict) or not after:
        return False
    at = after.get(defect.member) if defect.member in after else sum(int(v or 0) for v in after.values())
    return at == 0


def wants_siblings(defect: Defect) -> bool:
    """A facet_crossing_local defect a BODY fails alone, with a measured pair: the body's other copies are looked
    for. Pure."""
    from meshpipeline.cad.repair_v5 import facet_local as FL

    alone = (defect.measurement or {}).get("alone") or {}
    cause = defect.cause or {}
    return (defect.cls == FL.CLASS and alone.get("what") == "body" and len(alone.get("bodies") or ()) == 1
            and len(cause.get("pair") or ()) == 2 and not cause.get("siblings"))


#: the share of a defect's slice its sibling and tiny-edge searches may use, together (the rest is for its repairs)
SEARCH_SHARE = 0.25


def find_siblings(pool: Any, ws: Workspace, defect: Defect) -> Defect | None:
    """`defect` widened to its body's sibling pairs (`widen`), or None (none found, or nothing measured). Two kernel
    calls: the body's faces, and the 2D predictor over them (`facet_local`'s own, cached by state and faces)."""
    import tempfile

    from meshpipeline.cad.repair_v4.sites import _call, _reverse
    from meshpipeline.cad.repair_v5 import facet_local as FL

    body = ((defect.measurement or {}).get("alone") or {}).get("bodies", [None])[0]
    h = float((defect.cause or {}).get("h_mm") or 0.0)
    if body not in ws.indices or h <= 0:
        return None
    got = _call(pool, "v5_body_parts", {"brep_path": ws.brep_path, "out_dir": tempfile.mkdtemp(prefix="siblings_"),
                                        "solids": [ws.indices[body]], "budget_s": 30.0})
    faces_idx = [int(f) for b in (got or {}).get("bodies") or [] for f in b.get("faces") or []]
    if not faces_idx or len(faces_idx) > FL.MAX_WHOLE_FACES:
        return None
    answer = FL._call_local(pool, ws, faces_idx, h_mm=h)
    rows, facts = FL.translate(answer, _reverse(ws), h_mm=h)
    sibs = siblings(defect.cause or {}, rows, facts, member=defect.member)
    return widen(defect, sibs, facts) if sibs else None


# --- TINY EDGES (CRS v5 blocker round 2, shaft): why collapse_edge never fired on the housing -------------------------
# A low_quality defect is aimed at what lies NEAREST the mesher's worst elements (`narrow.region_of`). At the part's
# element size (e = 4.37 mm on f9501251fb30) nearly every face of the housing B7 is a "sliver", so the nearest thing
# was a 3.99 mm-wide face 4.65 mm away, the cause kind became `sliver`, and its ends were that face's own short edges
# (none): collapse_edge was "unaimable: aims at edges; the defect carries faces" in every round. The body's four
# edges of 0.067 and 0.199 mm (two mirrored pairs, 1/65 and 1/22 of e) were never aimed. Lab 2026-12-01: collapsing
# them (0.2 mm moved) took gmsh_prod on the WHOLE part from SICN 0.0051 to a pass (panel 1/4 -> 2/4).
# So: a low_quality mesher defect a body fails alone, whose menu has collapse_edge, gets the body's edges under
# `TINY_EDGE_OF_E` x e as collapse_edge's ends. Only collapse_edge reads them; its candidate is verified like every
# other.
# CRS v5 lane B (e63710eae340 and its six ABC copies of that part, standing set 2026-12-03): the gate used to be
# "nothing else to aim at", and in that run the cause ALWAYS had something: the gmsh_prod site was a sliver region whose
# 4.1 mm face carried its own short ends (collapse_edge: no_fit on every one), the gmsh_default site a small_edge region
# that aimed one 0.067 mm edge with 1.1 mm riders (moved the part 1.24 mm, "moved"). The tiny edges, 14 mm from the
# gmsh_prod worst element (past the narrow detector's 3 e reach), were never collapsed, and every low_quality
# tournament on the housing came back unrepaired. Measured (local, 2026-12-04): the round-1 state of that run with the
# housing's tiny edges collapsed (6 of 8; two 0.086 mm edges on a seam declined) took gmsh_prod 0.0051 -> pass and
# gmsh_default 0.0026 -> pass on the WHOLE part. So the body's tiny edges now JOIN whatever the cause already aims
# (`aim_tiny_edges`): the ends keep theirs, the size is the larger, and collapse_edge leaves any edge it cannot remove.

#: an edge this many times under e (the defect's own) is tiny: a mesher cannot resolve it at that element size
TINY_EDGE_OF_E = 0.05
#: at most this many tiny edges are aimed at once
MAX_TINY_EDGES = 8


def wants_tiny_edges(defect: Defect, menu: Sequence[Repair]) -> bool:
    """A low_quality MESHER defect a body fails alone, with collapse_edge on its menu, whose body's tiny edges were
    not looked for yet. Pure."""
    from meshpipeline.cad.repair_v5 import quality as QL

    alone = (defect.measurement or {}).get("alone") or {}
    cause = defect.cause or {}
    return (defect.cls == QL.LOW_QUALITY and defect.kind == "mesher" and alone.get("what") == "body"
            and len(alone.get("bodies") or ()) == 1 and ("collapse_edge",) in tuple(menu)
            and not cause.get("tiny_edges"))


def tiny_edges(faults: list, faces: set, e_mm: float) -> list:
    """The small_edge faults on `faces` (the body's) under `TINY_EDGE_OF_E` x `e_mm`, shortest first, at most
    `MAX_TINY_EDGES`. Pure."""
    out = [f for f in faults if f.kind == "small_edge" and set(f.faces) & faces
           and float(f.measured.get("length_mm") or 0.0) < TINY_EDGE_OF_E * e_mm]
    return sorted(out, key=lambda f: float(f.measured["length_mm"]))[:MAX_TINY_EDGES]


def aim_tiny_edges(defect: Defect, edges: list) -> Defect:
    """`defect` with `edges` (small_edge faults, its body's tiny edges) JOINED to collapse_edge's ends, first: the
    ends it already had stay, and the size is the larger of its own and the tiny edges' (each collapse moves the part
    no more than its own edge is long; the size only refuses a longer one). Pure."""
    from meshpipeline.cad.repair_v5 import quality as QL

    old = dict(defect.cause or {})
    longest = max(float(f.measured["length_mm"]) for f in edges)
    tiny = [f.entity for f in edges]
    size = max(QL.SIZE_MARGIN * longest, float(old.get("max_length_mm") or 0.0))
    cause = {**old, "ends": list(dict.fromkeys([*tiny, *(old.get("ends") or [])])), "max_length_mm": size,
             "tiny_edges": tiny}
    return dataclasses.replace(defect, cause=cause,
                               rule=f"{defect.rule}; + {len(edges)} tiny edge(s) of its body for collapse_edge "
                                    f"(<= {longest:.3g} mm)")


def find_tiny_edges(pool: Any, ws: Workspace, defect: Defect) -> Defect | None:
    """`defect` with collapse_edge aimed at its body's tiny edges, or None (none, or nothing measured). Two kernel
    calls: the body's faces, and the low_quality detector over them (`quality.measure`)."""
    import tempfile

    from meshpipeline.cad.repair_v4.sites import _call, _reverse
    from meshpipeline.cad.repair_v5 import quality as QL

    body = ((defect.measurement or {}).get("alone") or {}).get("bodies", [None])[0]
    h = QL.h_of(defect) or float(((defect.measurement or {}).get("alone") or {}).get("h_mm") or 0.0)
    if body not in ws.indices or not h:
        return None
    got = _call(pool, "v5_body_parts", {"brep_path": ws.brep_path, "out_dir": tempfile.mkdtemp(prefix="tiny_"),
                                        "solids": [ws.indices[body]], "budget_s": 30.0})
    idx = [int(f) for b in (got or {}).get("bodies") or [] for f in b.get("faces") or []]
    if not idx:
        return None
    facts = QL.measure(pool, ws, h_mm=h, faces=idx)
    if not facts:
        return None
    reverse = _reverse(ws)
    faces = {reverse[("F", i)] for i in idx if ("F", i) in reverse}
    edges = tiny_edges(QL.faults_of(facts, reverse, h_mm=h), faces, QL.e_of(h))
    return aim_tiny_edges(defect, edges) if edges else None


@dataclass
class _Run:
    entrant: Entrant
    match: Match
    ws: Workspace | None = None          # the candidate's state when it survived (or moved: `partial`)
    gone: bool = False
    new_hard: bool = False
    checked: bool = False                # a local check was had (for the counters)
    local_s: float = 0.0
    partial: bool = False                # fix #2: moved, not repaired
    cleared: bool = False                # moved because the crossing is gone (`crossing_cleared`): carry-on progress
    sicn: float | None = None            # the member's min SICN on the region after it (a moved candidate's rank)
    same_part: str | None = None         # the cheap same-part check's answer (`edit_check`)


def _take(run: _Run, done: _Run) -> None:
    """Copy a finished heat (run on a private copy) back onto the run the tournament logs."""
    run.match, run.ws, run.gone, run.new_hard = done.match, done.ws, done.gone, done.new_hard
    run.checked, run.local_s, run.partial, run.sicn = done.checked, done.local_s, done.partial, done.sicn
    run.cleared, run.same_part = done.cleared, done.same_part


def pairs_by_volume(defect: Defect) -> list[Pair]:
    """A cluster's pairs, LARGEST measured overlap first (round 2: the owner's order; `overlap.attach_overlap_facts`
    puts `pair_common_mm3` on the cause), unmeasured pairs after them in their own order. Each pair is still
    re-located on the state the previous pair left (`play`), so the order is the only thing this changes. Pure."""
    volumes = (defect.cause or {}).get("pair_common_mm3") or {}

    def key(item: tuple[int, Pair]) -> tuple[int, float, int]:
        k, (a, b) = item
        v = volumes.get(f"{a}|{b}" if a <= b else f"{b}|{a}")
        return (0, -float(v), k) if v is not None else (1, 0.0, k)

    return [p for _, p in sorted(enumerate(defect.pairs), key=key)]


@dataclass
class Tournament:
    """`seq.repair_sequentially`'s `repair_defect`: one tournament per defect (per pair, for an overlap cluster)."""

    menu_of: Callable[[Defect], tuple[Repair, ...]]
    verify: Callable[..., LocalResult]
    guard: Guard = loss_guard
    run_stage: Any = None
    log: MatchLog = field(default_factory=MatchLog)
    sources: Sequence[EntrantSource] = DEFAULT_SOURCES
    budget: Callable[[int], Budget] = budget_for
    op_timeout_s: float = 300.0
    local_timeout_s: float = 600.0
    clock: Callable[[], float] = time.monotonic
    #: a `clock()` instant after which no further entrant starts (the class loop's share of the wall)
    deadline: float | None = None
    trace: Any = None
    #: tournaments played so far (each candidate's `Match.tournament`)
    _games: int = 0
    #: CRS v5 r2: the `clock()` instant the current tournament's slice ends (None: no class-loop deadline given)
    _slice_end: float | None = None
    #: CRS v5 r2h: the full checks' own share (s): the seconds the loop spent in full checks (`counters.full_s`), up to
    #: this, move `deadline` later - a full check is not paid for out of the defects' slices
    panel_credit_s: float = 0.0
    _credit: float = 0.0
    #: the last `play`'s MOVED winner moved because its crossing is gone (`crossing_cleared`): carry-on progress
    last_cleared: bool = False
    #: (pool, state, defect) -> the defect widened to its body's sibling pairs, or None (`find_siblings`)
    sibling_finder: Callable[[Any, Workspace, Defect], Defect | None] = find_siblings
    #: (pool, state, defect) -> the defect with collapse_edge aimed at its body's tiny edges, or None
    tiny_edge_finder: Callable[[Any, Workspace, Defect], Defect | None] = find_tiny_edges
    #: (pool, state, defect) -> the defect with split_mirror aimed at its bodies' mirror pairs, or None (`mirror`)
    mirror_finder: Callable[[Any, Workspace, Defect], Defect | None] = MR.find_mirror
    #: the CHEAP SAME-PART CHECK each heat runs from the op record (lenient-rules plan section 5); None: not run
    same_part: EC.CheapSamePart | None = EC.cheap_check

    def _deadline(self) -> float | None:
        return None if self.deadline is None else self.deadline + self._credit

    def __call__(self, pool: Any, ws: Workspace, defect: Defect, *, counters: Q.SeqCounters,
                 step: Callable[[str], None]) -> Workspace:
        self._credit = min(float(getattr(counters, "full_s", 0.0) or 0.0), self.panel_credit_s)
        if defect.code == "body_overlap" and defect.pairs:
            return self._cluster(pool, ws, defect, counters=counters, step=step)
        won, why = self._with_siblings(pool, ws, defect, counters=counters, step=step)
        if won is None:
            counters.tally("skipped", defect)
            counters.skipped_why[why] += 1
            counters.sliced = why == SLICE      # the loop may give it a second turn (and then un-counts this skip)
            return ws
        if why == MOVED:
            # fix #2: progress, not a repair - the state is kept for the round's full check, the defect stays unrepaired
            counters.tally("skipped", defect)
            counters.skipped_why[MOVED] += 1
            counters.kept_in_round += 1
            if self.last_cleared:
                # verified crossing progress: the round may carry on from it (`seq`, review of PR #589)
                counters.crossings_cleared += 1
            return won
        counters.tally("fixed", defect)
        counters.kept_in_round += 1
        return won

    def _with_siblings(self, pool: Any, ws: Workspace, defect: Defect, *, counters: Q.SeqCounters,
                       step: Callable[[str], None]) -> tuple[Workspace | None, str]:
        """`play`, first on the defect WIDENED to its body's sibling pairs (`find_siblings`) when it has any; when
        nothing survives that, on the defect as diagnosed - unless the slice or the walls stopped it.

        The two searches are paid out of THIS defect's slice, never the loop's (review, PR #589): together they get
        at most `SEARCH_SHARE` of the slice `play` would give it, through a pool clipped to that, so they cannot spend
        the time other defects are waiting for. A search cut short leaves the defect as diagnosed."""
        end = self._slice(counters)
        search = pool
        if end is not None:
            now = self.clock()
            search = Q.DeadlinePool(pool, now + SEARCH_SHARE * max(0.0, end - now), self.clock, {},
                                    why="not started: the sibling / tiny-edge share of the slice is spent")
        if wants_tiny_edges(defect, self.menu_of(defect)) and self._loop_left() > MIN_SLICE_S:
            try:
                aimed = self.tiny_edge_finder(search, ws, defect)
            except Exception as failed:  # noqa: BLE001 - a measurement that failed leaves the defect as diagnosed
                step(f"{Q.defect_line(defect)} -> tiny edges not measured: {type(failed).__name__}: {failed}")
                aimed = None
            if aimed is not None:
                step(f"{Q.defect_line(defect)} -> collapse_edge aimed at the body's tiny edges: "
                     f"{aimed.cause['tiny_edges']}")
                defect = aimed
        if MR.wants_mirror(defect) and self._loop_left() > MIN_SLICE_S:
            try:
                mirrored = self.mirror_finder(search, ws, defect)
            except Exception as failed:  # noqa: BLE001 - a measurement that failed leaves the defect as diagnosed
                step(f"{Q.defect_line(defect)} -> mirror pairs not measured: {type(failed).__name__}: {failed}")
                mirrored = None
            if mirrored is not None:
                step(f"{Q.defect_line(defect)} -> split_mirror aimed at {len(mirrored.cause['mirror_faces'])} "
                     f"mirror pair(s) of its bodies: {mirrored.cause['mirror_faces']}")
                defect = mirrored
        wide = None
        if wants_siblings(defect) and self._loop_left() > MIN_SLICE_S:
            try:
                wide = self.sibling_finder(search, ws, defect)
            except Exception as failed:  # noqa: BLE001 - a measurement that failed leaves the defect as diagnosed
                step(f"{Q.defect_line(defect)} -> siblings not measured: {type(failed).__name__}: {failed}")
                wide = None
        if wide is None:
            return self.play(pool, ws, defect, counters=counters, step=step)
        step(f"{Q.defect_line(defect)} -> played with {len(wide.cause['siblings'])} sibling pair(s) of the same "
             f"signature in its body: {wide.cause['siblings']}")
        won, why = self.play(pool, ws, wide, counters=counters, step=step)
        if won is not None or why in (SLICE, WALL, "unrepairable") or self._loop_left() <= MIN_SLICE_S:
            return won, why
        step(f"{Q.defect_line(defect)} -> no candidate survived with its siblings ({why}): played as diagnosed")
        return self.play(pool, ws, defect, counters=counters, step=step)

    def _loop_left(self) -> float:
        deadline = self._deadline()
        return float("inf") if deadline is None else deadline - self.clock()

    def _cluster(self, pool: Any, ws: Workspace, defect: Defect, *, counters: Q.SeqCounters,
                 step: Callable[[str], None]) -> Workspace:
        """A body_overlap cluster, one tournament PER PAIR (owner note 1): one bad pair never blocks the rest. At most
        `MAX_CLUSTER_PAIRS` pair tournaments per round, and none started without wall to run an entrant in: the
        pairs not played are counted and said in ONE line (the next round re-diagnoses what is left)."""
        whole = self._whole(pool, ws, defect, counters=counters, step=step)
        if whole is not None:
            counters.pairs_fixed += len(defect.pairs)
            counters.kept_in_round += 1
            counters.tally("fixed", defect)
            return whole
        current, gone, played = ws, 0, 0
        pairs = pairs_by_volume(defect)
        for k, pair in enumerate(pairs):
            stop = self._cluster_stop(played)
            if stop is not None:
                key, reason = stop
                rest = len(pairs) - k
                counters.pairs_skipped += rest
                counters.skipped_why[key] += rest
                step(f"{Q.defect_line(defect)} -> {rest} of {len(pairs)} pairs not played: {reason}")
                break
            games = self._games
            won, why = self.play(pool, current, defect, pair=pair, counters=counters, step=step)
            played += self._games - games
            if won is None or why == MOVED:
                counters.pairs_skipped += 1
                counters.skipped_why[why] += 1
                continue
            current, gone = won, gone + 1
            counters.pairs_fixed += 1
            counters.kept_in_round += 1
        if gone == len(defect.pairs):
            counters.tally("fixed", defect)
        else:
            counters.tally("skipped", defect)
            step(f"{Q.defect_line(defect)} -> cluster partly repaired: {gone} of {len(defect.pairs)} pairs")
        return current

    def _whole(self, pool: Any, ws: Workspace, defect: Defect, *, counters: Q.SeqCounters,
               step: Callable[[str], None]) -> Workspace | None:
        """CRS v5 overlap throughput: a cluster of `MIN_WHOLE_PAIRS` or more pairs first gets ONE tournament over the
        WHOLE cluster (its row `overlap_self_intersection:whole_cluster`: one General Fuse, one guard, one local
        check). Its winner's state, or None - and then the pairs are played one by one, as before."""
        if len(defect.pairs) < MIN_WHOLE_PAIRS or self._cluster_stop(0) is not None:
            return None
        whole = dataclasses.replace(defect, cause={**(defect.cause or {}), "kind": WHOLE_CLUSTER})
        won, why = self.play(pool, ws, whole, counters=counters, step=step)
        if won is None:
            step(f"{Q.defect_line(defect)} -> the whole cluster at once: {why}; pair by pair")
        return won

    def _cluster_stop(self, played: int) -> tuple[str, str] | None:
        """(reason key, why) the cluster's NEXT pair is not played, or None. Measured on the round-2 wave (df39e5e29):
        overlap_self_intersection opened 809 tournaments for 51 found defects, 739 of them with no entrant run - every
        pair of a 151-326-pair cluster still opened one after the class loop's wall had ended ("the tournament's
        slice of the wall ended before this entrant could start")."""
        if self._file_wall_spent():
            return WALL, "the file's wall"
        if self.deadline is not None and self.deadline - self.clock() < MIN_PAIR_S:
            return SLICE, "the class loop's wall has ended"
        if played >= MAX_CLUSTER_PAIRS:
            return CLUSTER_CAP, (f"the cluster's cap of {MAX_CLUSTER_PAIRS} pair tournaments per round "
                                 f"(the next round re-diagnoses what is left)")
        return None

    # -- one tournament --

    def play(self, pool: Any, ws: Workspace, defect: Defect, *, counters: Q.SeqCounters,
             step: Callable[[str], None], pair: Pair | None = None) -> tuple[Workspace | None, str]:
        """(the winner's state, "") or (None, why nothing won). Every candidate is logged. `last_cleared` says
        whether a MOVED winner moved because its crossing is gone (`crossing_cleared`)."""
        self.last_cleared = False
        brief = Brief(defect, MR.mirror_menu(defect, sibling_menu(defect, self.menu_of(defect))), ws, pair)
        head = Q.defect_line(defect, pair=pair)
        unrepairable = (defect.cause or {}).get("unrepairable")
        if unrepairable:
            # a detector's measured verdict that no repair applies by design (step 11: a genuine sheet body, a missing
            # face over the fill cap): recorded, never played, so it burns no wall
            step(f"{head} -> unrepairable: {unrepairable}")
            return None, "unrepairable"
        seen: set[tuple] = set()
        entrants = self._entrants(brief, [s for s in self.sources if not is_paid(s)], seen)
        if not entrants:
            step(f"{head} -> no entrant [no class menu row for this defect]")
            return None, "no_entrant"
        self._games += 1
        budget = self.budget(face_count(ws))
        self._slice_end = self._slice(counters)
        runs, aimable, entered = self._enter(defect, pair, entrants, budget)
        self._heats(pool, ws, defect, pair, entered, budget)
        paid = [s for s in self.sources if is_paid(s)]
        # the paid tier keeps the owner's exploration share on solved defects; only the slice gates it (CRS v5 r2)
        if paid and not self._in_slice():
            step(f"{head} -> the tournament's slice of the wall is spent: the paid tier is not consulted")
        if paid and self._in_slice() and not any(r.match.reason_key == WALL for r in entered):
            # the PAID tier (the agent), after the free heats and told what they did; it decides whether to enter.
            # Its own cap (<= 3) is the source's; the part-size budget still bounds how many run and how.
            solved = any(r.ws is not None and not r.partial for r in entered)
            extra = self._entrants(dataclasses.replace(brief, tried=tuple(r.match for r in runs), solved=solved),
                                   paid, seen)
            if extra:
                more, more_aimable, more_entered = self._enter(defect, pair, extra, budget)
                self._heats(pool, ws, defect, pair, more_entered, budget)
                entrants, runs = [*entrants, *extra], [*runs, *more]
                aimable, entered = [*aimable, *more_aimable], [*entered, *more_entered]
        for run in entered:
            if run.checked:
                counters.local_checks += 1
                counters.local_s += run.local_s
        survivors = [r for r in entered if r.ws is not None]
        winner = min(survivors, key=lambda r: self._rank(r, entrants.index(r.entrant)), default=None)
        for r in survivors:
            # fix #2: a moved candidate is `moved` whether it ranks first or not - only a pass is ever "won"
            r.match.result = MOVED if r.partial else "won" if r is winner else "survived"
            if r is not winner:
                r.match.reason = f"ranked below the winner; {r.match.reason}" if r.partial else "ranked below the winner"
        verdict = ("unrepaired: no candidate survived the heats" if winner is None
                   else f"not repaired, improved: [{winner.entrant.tier}] {winner.match.op} moved the worst element "
                        f"(the member still fails; the round's full check keeps or reverts it)" if winner.partial
                   else f"won by [{winner.entrant.tier}] {winner.match.op}")
        step(f"{head} -> tournament of {len(entered)} ({budget.why}): {verdict}")
        for run in runs:
            run.match.tournament = self._games
            self.log.records.append(run.match)
            step(run.match.line())
            if self.trace is not None:
                self.trace.record("v5_match", **run.match.row())
        walled = next((r.match.reason for r in entered if r.match.reason_key == WALL), "")
        if walled:
            counters.wall_stop = walled       # the loop stops on the FILE wall; a winner already had is still kept
        if winner is None:
            sliced = any(r.match.reason_key == SLICE for r in entered)
            return None, WALL if walled else SLICE if sliced else "no_survivor" if aimable else "unaimable"
        self.last_cleared = bool(winner.partial and winner.cleared)
        return winner.ws, MOVED if winner.partial else ""

    # -- CRS v5 r2: the tournament's slice of the class loop's wall --

    def _slice(self, counters: Q.SeqCounters) -> float | None:
        """The `clock()` instant this tournament's slice ends: its fair share of what the class loop has left among
        the defects still to try (`counters.defects_left`, this one included), at least `MIN_SLICE_S`, never past the
        loop's deadline. Unused slice time is not lost: the next tournament divides whatever is left."""
        deadline = self._deadline()
        if deadline is None:
            return None
        now = self.clock()
        left = max(0.0, deadline - now)
        share = left / max(1, int(getattr(counters, "defects_left", 0) or 1))
        return now + min(left, max(MIN_SLICE_S, share))

    def _in_slice(self) -> bool:
        """Is there slice left to START something in? At least `MIN_START_S` (CRS v5 fast loop, fix 5: the paid tier's
        entrants started with 1 s of slice left, so each op ran under a 1-3 s timeout and was killed - conformalise
        "exceeded 1.0s" three times on fa37bbd5673b; such an entrant is now `not_run` on the slice, and the defect
        keeps its second turn)."""
        return self._slice_end is None or self.clock() < self._slice_end - MIN_START_S

    @staticmethod
    def _entrants(brief: Brief, sources: Sequence[EntrantSource], seen: set[tuple]) -> list[Entrant]:
        out: list[Entrant] = []
        for source in sources:
            for e in source(brief):
                if e.rejected:
                    out.append(e)                 # logged as rejected, whatever it repeats
                elif e.key in seen and is_paid(source):
                    # a paid proposal that repeats a free entrant is logged, not silently dropped
                    out.append(dataclasses.replace(e, rejected="already entered by an earlier tier with these "
                                                               "parameters"))
                elif e.key not in seen:
                    seen.add(e.key)
                    out.append(e)
        return out

    def _enter(self, defect: Defect, pair: Pair | None, entrants: list[Entrant],
               budget: Budget) -> tuple[list[_Run], list[_Run], list[_Run]]:
        """(every run, the aimable ones, the ones entered under `budget`); the rest are logged with why not."""
        runs = [_Run(e, self._match(defect, e, pair)) for e in entrants]
        aimable = []
        for run in runs:
            if run.entrant.rejected:
                self._set(run, applied=False, key="rejected", reason=f"rejected: {run.entrant.rejected}",
                          heat="aim", result="rejected")
                continue
            reason = self._unaimable(run.entrant.repair, defect)
            if reason:
                self._set(run, applied=False, key="unaimable", reason=reason, heat="aim", result="unaimable")
            else:
                aimable.append(run)
        entered = aimable[:budget.entrants]
        for run in aimable[budget.entrants:]:
            self._set(run, applied=False, key="not_entered", heat="aim", result="not_entered",
                      reason=f"over the {budget.entrants}-entrant cap ({budget.why})")
        return runs, aimable, entered

    @staticmethod
    def _unaimable(repair: Repair, defect: Defect) -> str | None:
        for op in repair:
            if not op.startswith("run_stage:") and op not in REGISTRY:
                return f"{op} is not a registered op"
            reason = Q.aim_reason(op, defect)
            if reason:
                return reason
        return None

    @staticmethod
    def _match(defect: Defect, e: Entrant, pair: Pair | None) -> Match:
        return Match(defect_id=defect.id, defect_class=defect.cls or "unknown",
                     cause=(defect.rule or defect.code)[:160], tier=e.tier, op="+".join(e.repair),
                     params=[dict(o) for o in e.overrides], applied=False, reason_key="", reason="", heat="aim",
                     result="", pair="+".join(pair) if pair else None)

    @staticmethod
    def _set(run: _Run, *, applied: bool, key: str, reason: str, heat: str, result: str) -> None:
        m = run.match
        m.applied, m.reason_key, m.reason, m.heat, m.result = applied, key, reason, heat, result

    def _heats(self, pool: Any, ws: Workspace, defect: Defect, pair: Pair | None, entered: list[_Run],
               budget: Budget) -> None:
        def one(run: _Run) -> _Run:
            # on a PRIVATE copy: after a file-wall kill a straggler thread may still finish, and must not rewrite a
            # run the log already holds (`_take` copies a finished heat back)
            mine = dataclasses.replace(run, match=dataclasses.replace(run.match))
            if not self._in_slice():
                # a queued heat whose turn came after the tournament's slice ended (CRS v5 r2)
                self._set(mine, applied=False, key=SLICE, heat="aim", result="not_run",
                          reason="the tournament's slice of the wall ended before this entrant could start")
                return mine
            return EV.heat_done(self._heat(pool, ws, defect, pair, mine), defect)

        if budget.parallel > 1 and len(entered) > 1:
            if self._file_wall_spent():
                for run in entered:
                    self._walled(run, "the file's wall: nothing left to start a heat with")
                return
            width = min(budget.parallel, len(entered))
            ex = ThreadPoolExecutor(max_workers=width)
            futures = [(ex.submit(one, run), run) for run in entered]
            try:
                # NO SEED EARLY STOP (owner, 2026-11-29: no rigid movement limit, prefer the smallest change): a
                # surviving rule seed no longer cancels the entrants queued behind it, because one of them may repair
                # the defect with LESS deviation and `_rank` puts deviation before the seed. The seed still wins ties.
                for fut, run in futures:
                    _take(run, fut.result())
            except BaseException as why:
                if not wall.is_file_wall(why):
                    ex.shutdown(wait=True)
                    raise
                # CRS v5 step 7: the harness's file-wall kill (SIGALRM, raised HERE in the main thread while it waits
                # on the pool) used to escape and lose the whole file. It is a WALL STOP: the heats that finished keep
                # their results (a survivor can still win), the rest are walled, and the loop stops on the wall.
                EV.wall_stop("tournament_heats", why, defect)
                for fut, run in futures:
                    if fut.done() and not fut.cancelled() and fut.exception() is None:
                        _take(run, fut.result())
                    else:
                        self._walled(run, f"the file's wall: {type(why).__name__}: {why}")
                ex.shutdown(wait=False, cancel_futures=True)
                return
            ex.shutdown(wait=True)
            return
        stop = ""
        for run in entered:
            if not stop and self.deadline is not None and self.clock() >= (self._deadline() or self.deadline):
                stop = "the class loop's wall"
            if not stop and self._file_wall_spent():
                stop = "the file's wall"
            if not stop and not self._in_slice():
                stop = "the tournament's slice of the wall"
            if stop:
                key = {"the file's wall": WALL, "the tournament's slice of the wall": SLICE}.get(stop, "not_run")
                self._set(run, applied=False, key=key, heat="aim", result="not_run", reason=stop)
                continue
            try:
                _take(run, one(run))
            except BaseException as why:
                if not wall.is_file_wall(why):
                    raise
                EV.wall_stop("tournament_heat", why, defect)
                self._walled(run, f"the file's wall: {type(why).__name__}: {why}")
                stop = "the file's wall"
                continue
            if run.match.reason_key == WALL:
                stop = "the file's wall"
            elif budget.early_stop and run.ws is not None and not run.partial:
                # the LARGEST parts only (> LARGE_PART_MAX_FACES): one entrant at a time is a memory/wall budget, and
                # here the first survivor wins. Everywhere else every entrant runs and the least change wins.
                stop = "an earlier entrant survived every heat (sequential early stop)"
            elif run.match.result == "not_checked":
                stop = "the local check is unavailable: nothing would check this entrant either"

    def _walled(self, run: _Run, reason: str) -> None:
        self._set(run, applied=False, key=WALL, heat="aim", result="not_run", reason=reason)

    @staticmethod
    def _file_wall_spent() -> bool:
        left = wall.remaining_s()
        return left is not None and left <= 0.0

    def _op_timeout(self) -> float:
        """The op's timeout, clipped to the FILE wall left (step 7): an op that could outrun it is what fired the
        harness's alarm inside the pool. Never under a second (an op given no time fails as a timeout, not a hang)."""
        left = wall.remaining_s()
        out = self.op_timeout_s if left is None else max(1.0, min(self.op_timeout_s, left))
        if self._slice_end is not None:
            # CRS v5 r2: and to the tournament's slice, so one slow op cannot eat the other defects' turns
            out = max(1.0, min(out, self._slice_end - self.clock()))
        return out

    def _local_timeout(self) -> float:
        """The local check's timeout: its own, clipped to what the class loop has left (not to the slice: an applied
        candidate is worth checking, and what the check overruns the next slices pay) - but never past the loop's
        deadline, which is a HARD cap (coordinator, CRS v5 r2): the fallback's wall starts there."""
        deadline = self._deadline()
        if deadline is None:
            return self.local_timeout_s
        return max(1.0, min(self.local_timeout_s, deadline - self.clock()))

    def _heat(self, pool: Any, ws: Workspace, defect: Defect, pair: Pair | None, run: _Run) -> _Run:
        e, m = run.entrant, run.match
        t0 = self.clock()
        timeout = self._op_timeout()
        try:
            kw: dict[str, Any] = {"overrides": e.overrides} if e.overrides else {}
            applied = Q.apply_repair(pool, ws, e.repair, defect, timeout_s=timeout, pair=pair,
                                     run_stage=self.run_stage, **kw)
        except (*Q.APPLY_FAILED, *Q.UNAVAILABLE) as why:
            EV.failure("heat_apply_failed", why, severity="WARNING", op=m.op, tier=m.tier, **EV.defect_fields(defect))
            key = (WALL if isinstance(why, PanelWallExhausted) else
                   SLICE if (isinstance(why, OpFailed) and why.status == "timeout" and timeout < self.op_timeout_s)
                   else Q.apply_failure_reason(why) if isinstance(why, Q.APPLY_FAILED) else "checker_unavailable")
            self._set(run, applied=False, key=key, reason=f"{type(why).__name__}: {why}", heat="apply",
                      result="not_applied")
            m.wall_s = round(self.clock() - t0, 3)
            return run
        m.params = list(applied.params)
        m.deviation_mm = deviation_of(applied.diffs)
        guarded = self.guard(pool, ws, applied.ws)
        m.volume_change = guarded.volume_change
        m.destroyed = getattr(guarded, "destroyed", None)
        if guarded.refused:
            self._set(run, applied=True, key=guarded.refused.split(":", 1)[0], reason=guarded.refused,
                      heat="guard", result="guard_refused")
            m.wall_s = round(self.clock() - t0, 3)
            return run
        if self.same_part is not None:
            same = self.same_part(ws, applied.ws, list(applied.diffs),
                                  volume_ratio=getattr(guarded, "volume_ratio", None),
                                  part_kept=getattr(guarded, "part_kept", None))
            # a clear fail is NOT dropped (#593: the verifier, not the cheap check, has the last word on same-part):
            # it plays on and `_rank` puts it below every pass and unreliable candidate, so it wins only when
            # nothing better survives
            m.same_part = run.same_part = EC.rank_verdict(same)
        local_timeout = self._local_timeout()
        if local_timeout < min(MIN_LOCAL_S, self.local_timeout_s):
            self._set(run, applied=True, key=SLICE, heat="validity", result="not_checked",
                      reason=f"the class loop's wall (a hard cap) leaves {local_timeout:.0f} s: no local check")
            m.wall_s = round(self.clock() - t0, 3)
            return run
        try:
            kw = {"pair": pair} if pair is not None else {}
            local = self.verify(pool, ws, applied.ws, defect, list(applied.touched), timeout_s=local_timeout, **kw)
        except Q.UNAVAILABLE as why:
            EV.failure("heat_check_unavailable", why, severity="WARNING", op=m.op, tier=m.tier, **EV.defect_fields(defect))
            cut = local_timeout < self.local_timeout_s and not isinstance(why, PanelWallExhausted)
            key = WALL if isinstance(why, PanelWallExhausted) else SLICE if cut else "local_check_unavailable"
            self._set(run, applied=True, key=key, reason=f"{type(why).__name__}: {why}", heat="validity",
                      result="not_checked")
            m.wall_s = round(self.clock() - t0, 3)
            return run
        run.checked, run.local_s = True, float(local.seconds or 0.0)
        run.gone, run.new_hard = bool(local.gone), bool(local.new_hard)
        detail = local.detail or {}
        m.predicted_before, m.predicted_after = detail.get("predicted_before"), detail.get("predicted_after")
        if detail.get("member_status"):
            m.mesh_result = f"{detail.get('member')}: {detail['member_status']}" + (
                f"/{detail['member_error_kind']}" if detail.get("member_error_kind") else "")
        elif detail.get("fast_check"):
            m.mesh_result = f"not meshed: {detail['fast_check']}"
        mesh = defect.kind == Q.MESHER and bool(defect.member)
        if local.new_hard:
            self._set(run, applied=True, key="new_defect", reason=local.line(), heat="validity", result="new_defect")
        elif not local.gone and crossing_cleared(defect, detail):
            # the crossing is gone (the predictor reads none, the member's mesh no longer fails on it) and the member
            # now fails on QUALITY - a defect of its own, played after it: progress, never a repair (as `moved`)
            self._set(run, applied=True, key=MOVED, heat="mesh", result=MOVED,
                      reason=f"{local.line()} [the crossing is gone; {detail.get('member')} now fails on "
                             f"{detail.get('member_error_kind')}, a defect of its own]")
            run.ws, run.partial, run.cleared = applied.ws, True, True
            sicn = detail.get("member_min_sicn")
            run.sicn = float(sicn) if sicn is not None else None
        elif not local.gone and detail.get("moved"):
            # fix #2: the worst element moved away and the member still fails: progress, never a repair
            self._set(run, applied=True, key=MOVED, reason=local.line(), heat="mesh", result=MOVED)
            run.ws, run.partial = applied.ws, True
            sicn = detail.get("member_min_sicn")
            run.sicn = float(sicn) if sicn is not None else None
        elif not local.gone:
            self._set(run, applied=True, key="still_there", reason=local.line(), heat="mesh" if mesh else "validity",
                      result="still_there")
        else:
            self._set(run, applied=True, key="", reason=local.line(), heat="mesh" if mesh else "validity",
                      result="survived")
            run.ws = applied.ws
        m.wall_s = round(self.clock() - t0, 3)
        return run

    @staticmethod
    def _rank(run: _Run, index: int) -> tuple:
        """Gone first; then (fix #2) a moved candidate by its member's min SICN, best first; then the cheap same-part
        check (a pass before an unreliable answer, a clear fail last - ranked, never dropped); then least change."""
        m = run.match
        sicn = -(getattr(run, "sicn", None) or 0.0) if getattr(run, "partial", False) else 0.0
        # CRS rule 3: a destroyed part (`Guarded.destroyed`) is a strong fail signal - it wins a heat only when no
        # intact candidate that ALSO repairs the defect is left (it used to be refused outright). CHANGE AND REPORT
        # (owner, 2026-12-04): a repair that removes the defect beats one that does not, destroyed or not; the
        # signal is reported on the delivered part, never a reason to keep the defect
        destroyed = getattr(m, "destroyed", None) is not None
        return (not run.gone, destroyed, run.new_hard, sicn, -same_part_rank(getattr(run, "same_part", None)),
                round((m.deviation_mm or 0.0) / DEVIATION_TIE_MM),
                round((m.volume_change or 0.0) / VOLUME_TIE), not run.entrant.seed, len(run.entrant.repair), index)
