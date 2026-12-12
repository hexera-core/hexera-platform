# Responsibility: "Is it still the same part?" - the metric half of CRS rule 3 (owner, 2026-12-01 / 2026-12-02).
# Owns: SamePartResult / MetricResult / SiteDetail (the interface the verifier agent consumes), `same_part` (the full
#       form, at delivery) and `same_part_cheap` (the op-record form, during the search).
# Boundaries: PURE. No OCCT, no pool, no model. It reads a layer-3 `FaithfulReport`, a `loss.LossReport` and the
#             workspace's op history (`Workspace.history`, a list of `Diff`); anything it cannot read is UNRELIABLE,
#             never a pass. The verifier agent (repair_v4 verifier, PR D2) decides on top of this and wins.
"""Still the same part? Five metrics, each `pass`, `fail` or `unreliable`, each with its reasons.

Plan: docs/superpowers/specs/2026-12-02-crs-v5-lenient-rules-plan.md, section 3. AGENTS.md "CRS rules", rule 3.

THE METRICS

1. `body_count` - bodies after = bodies before + the net body change of the INTENDED joins (`JOIN_OPS`: fuse,
   boolean_by_volume, resolve_cluster, conformalise, fill_gap, drop_duplicate_body) and drops (`DROP_OPS`:
   drop_solid, fragment_drop_small), counted from the op history's body ids (`B<k>`). A mismatch that an UNINTENDED
   body change explains (a split that made sliver bodies: 80c009cb7456 went 23 -> 81) is unreliable, not a fail.
2. `bbox` - each REAL axis of the input box (at least `AXIS_MIN_SHARE` of its diagonal) within +-`BBOX_TOLERANCE`
   of the input's extent, or within `BBOX_ABS_MM`. Without per-axis extents (older reports) the diagonal stands in,
   and the metric says so in its reasons.
3. `union_volume` - |out/in - 1| <= `UNION_VOLUME_TOLERANCE`, overlaps counted once: the union of each side
   (`loss.check_loss(union=True)`, `detail["union_volume_ratio"]`, measured at delivery). UNRELIABLE when either side
   is solidless or unmeasured (782680a42964 reads 0.8% on broken input faces). Without the union measurement, a
   history with no overlap join uses the plain ratio; after an overlap join the plain ratio divides by the SUMMED
   input volume, so only the removal is bounded (`loss.part_kept`, the common volume, fails it under 70%) and the
   metric is otherwise unreliable.
4. `removed_features` - every removed feature group, and every dropped body, has a bbox diagonal
   <= max(`FEATURE_ABS_MM`, `FEATURE_DIAG_SHARE` x the part diagonal). Sizes come from the op record
   (`Diff.params["removed_sizes"]`, see `REMOVED_SIZES`); a removal op that recorded none makes the metric
   unreliable. The summed removed area is reported (`removed_area_mm2`): many small removals add up.
5. `destroyed_part` - the old catastrophic-loss guard (`loss.LossReport.reason`: under 10% of the volume, 25% of the
   area or 10% of the bbox kept). A STRONG fail signal, and no longer a refusal on its own.

THE VERDICT. Any fail -> `fail`; else any unreliable -> `unreliable`; else `pass`. The verifier agent sees every
metric with its reasons and may rescue a fail or veto a pass. The only hard floor it cannot override is a
mesh-invalid output, which is not judged here (layer 1 / the delivery gate).

THE INTERFACE (stable; the verifier, PR D2, and the search's cheap check, PR E, build against it):

    same_part(faithful, loss, history, *, part_diag_mm=None, history_known=True) -> SamePartResult
        The full form, at delivery. `faithful`: a `FaithfulReport` (or anything with its attributes, or None);
        `loss`: a `LossReport` or None (None = not measured; an unchanged output passes `history=()`);
        `history`: `Workspace.history` (Diff objects or their dict form). `part_diag_mm` defaults to the faithful
        report's input diagonal. `history_known=False` (a report re-scoring an old row that kept no history): what
        only the history can say is unreliable instead of read from an empty history.

    same_part_cheap(history, *, part_diag_mm, bodies_before=None, bodies_after=None, volume_ratio=None,
                    part_kept=None) -> SamePartResult
        The cheap form, during the search: the op record only, no kernel call and no model. Metrics it cannot read
        are `unreliable` ("not measured in the cheap form"), so ONLY `result.clearly_fails` should drop a candidate;
        an unreliable candidate is left for the verifier. `bodies_*` can come from `body_count_of(ws)`.

    SamePartResult: verdict ("pass" | "fail" | "unreliable"), metrics (MetricResult per metric, in the order above),
        sites (SiteDetail per removed group / dropped body), removed_area_mm2, form ("full" | "cheap"), version.
        `.metric(name)`, `.reasons`, `.failed`, `.unreliable`, `.clearly_fails`, `.row()` (JSON) and
        `SamePartResult.from_row(row)`.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

Status = Literal["pass", "fail", "unreliable"]
PASS: Status = "pass"  # noqa: S105 - a verdict, not a password
FAIL: Status = "fail"
UNRELIABLE: Status = "unreliable"

#: bump when a metric's rule changes, so cached verdicts keyed on it are not reused across a rule change
VERSION = "same_part/1"

#: rule 2: a real axis may change by this share of its input extent ...
BBOX_TOLERANCE = 0.20
#: ... or by this much in absolute terms, whichever is larger
BBOX_ABS_MM = 2.0
#: an input axis shorter than this share of the input diagonal is not a real extent (a sheet's thickness)
AXIS_MIN_SHARE = 0.01
#: rule 3: |union volume out / in - 1| up to this passes (owner decision 7, 2026-12-02)
UNION_VOLUME_TOLERANCE = 0.30
#: rule 4: a removed feature's bbox diagonal may be up to max(FEATURE_ABS_MM, FEATURE_DIAG_SHARE x part diagonal)
FEATURE_ABS_MM = 2.0
FEATURE_DIAG_SHARE = 0.01

#: ops whose body-count change is INTENDED: joins ...
JOIN_OPS = frozenset({"fuse", "boolean_by_volume", "resolve_cluster", "conformalise", "fill_gap",
                      "drop_duplicate_body"})
#: ... and drops (rule 4 sizes them)
DROP_OPS = frozenset({"drop_solid", "fragment_drop_small"})
#: ops that remove a feature (a connected group of faces); rule 4 sizes them
FEATURE_REMOVAL_OPS = frozenset({"defeature", "remove_small", "cut_knife", "merge_sliver", "collapse_edge"})
#: joins that can merge OVERLAPPING bodies, after which a plain volume ratio double-counts the input's overlaps
OVERLAP_JOIN_OPS = frozenset({"fuse", "boolean_by_volume", "resolve_cluster", "conformalise", "drop_duplicate_body",
                              "fragment_drop_small"})

#: the op-record key rule 4 reads: `Diff.params[REMOVED_SIZES]` = [{"id": str, "diag_mm": float,
#: "area_mm2": float | None, "kind": "feature" | "body"}], one per removed group or dropped body, measured on the
#: state BEFORE the op (an empty list: the op removed nothing). Written by `ws_kernel.history_record` for every op in
#: `ws_kernel.SIZED_OPS` from the op's own history, or by the op itself (defeature, fragment_drop_small). An op may instead put a single site's size in `params["measured"]` under one of
#: `SIZE_KEYS` (and `area_mm2`).
REMOVED_SIZES = "removed_sizes"
SIZE_KEYS = ("diag_mm", "diagonal_mm", "size_mm", "span_mm")

METRICS = ("body_count", "bbox", "union_volume", "removed_features", "destroyed_part")


@dataclass(frozen=True)
class MetricResult:
    """One metric's answer. `value` holds the numbers it read (JSON-safe), for the verifier and the run log."""

    name: str
    status: Status
    reasons: tuple[str, ...] = ()
    value: Mapping[str, Any] = field(default_factory=dict)

    def row(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status, "reasons": list(self.reasons), "value": dict(self.value)}


@dataclass(frozen=True)
class SiteDetail:
    """One removed feature group or dropped body (rule 4): where it came from in the history and how big it was."""

    op: str
    #: index of the op in the history (0-based), so the verifier can match it to the op's parameters
    step: int
    id: str
    kind: Literal["feature", "body"]
    diag_mm: float | None
    area_mm2: float | None
    limit_mm: float | None
    status: Status
    reason: str = ""

    def row(self) -> dict[str, Any]:
        return {"op": self.op, "step": self.step, "id": self.id, "kind": self.kind, "diag_mm": self.diag_mm,
                "area_mm2": self.area_mm2, "limit_mm": self.limit_mm, "status": self.status, "reason": self.reason}


@dataclass(frozen=True)
class SamePartResult:
    """The metric verdict on "still the same part". The verifier agent consumes this; see the module docstring."""

    verdict: Status
    metrics: tuple[MetricResult, ...]
    sites: tuple[SiteDetail, ...] = ()
    #: the summed area of every sized removal (mm2); None when no removal recorded an area
    removed_area_mm2: float | None = None
    form: Literal["full", "cheap"] = "full"
    version: str = VERSION

    def metric(self, name: str) -> MetricResult | None:
        return next((m for m in self.metrics if m.name == name), None)

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(m.name for m in self.metrics if m.status == FAIL)

    @property
    def unreliable(self) -> tuple[str, ...]:
        return tuple(m.name for m in self.metrics if m.status == UNRELIABLE)

    @property
    def reasons(self) -> tuple[str, ...]:
        """Every non-pass metric's reasons, prefixed with its name (`bbox: z -25.0% ...`)."""
        return tuple(f"{m.name}: {r}" for m in self.metrics if m.status != PASS for r in m.reasons)

    @property
    def clearly_fails(self) -> bool:
        """A measured fail: the only answer that may drop a candidate during the search (plan section 5.3)."""
        return self.verdict == FAIL

    @property
    def destroyed(self) -> bool:
        """The destroyed-part signal fired (the old loss guard's thresholds)."""
        m = self.metric("destroyed_part")
        return m is not None and m.status == FAIL

    def row(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "form": self.form, "version": self.version,
                "failed": list(self.failed), "unreliable": list(self.unreliable),
                "metrics": [m.row() for m in self.metrics], "sites": [s.row() for s in self.sites],
                "removed_area_mm2": self.removed_area_mm2}

    @classmethod
    def from_row(cls, row: Mapping[str, Any]) -> SamePartResult:
        metrics = tuple(MetricResult(name=str(m["name"]), status=m["status"], reasons=tuple(m.get("reasons") or ()),
                                     value=dict(m.get("value") or {})) for m in row.get("metrics") or ())
        sites = tuple(SiteDetail(op=str(s["op"]), step=int(s["step"]), id=str(s["id"]), kind=s["kind"],
                                 diag_mm=s.get("diag_mm"), area_mm2=s.get("area_mm2"), limit_mm=s.get("limit_mm"),
                                 status=s["status"], reason=str(s.get("reason") or ""))
                      for s in row.get("sites") or ())
        return cls(verdict=row["verdict"], metrics=metrics, sites=sites, removed_area_mm2=row.get("removed_area_mm2"),
                   form=row.get("form") or "full", version=str(row.get("version") or VERSION))


# --------------------------------------------------------------------------- reading the inputs


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _num(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _op(diff: Any) -> str:
    return str(_get(diff, "op", "") or "")


def _params(diff: Any) -> Mapping[str, Any]:
    p = _get(diff, "params", None)
    return p if isinstance(p, Mapping) else {}


def body_delta(diff: Any) -> int | None:
    """The op's net change in body count, from its body ids (`B<k>`): new bodies minus bodies gone. None when the
    record names no body at all (the op left every body as it was, or the record predates body ids)."""
    removed = [s for s in (_get(diff, "removed", ()) or ()) if str(s).startswith("B")]
    modified = _get(diff, "modified", {}) or {}
    generated = _get(diff, "generated", {}) or {}
    gone = set(removed) | {k for k in modified if str(k).startswith("B")}
    new = {c for kids in (*modified.values(), *generated.values()) for c in (kids or ()) if str(c).startswith("B")}
    if not gone and not new:
        return None
    return len(new) - len(gone)


def body_count_of(ws: Any) -> int:
    """Live bodies in a workspace (`ws.ids` keys `B<k>`): the cheap form's body count."""
    return sum(1 for sid in (_get(ws, "ids", {}) or {}) if str(sid).startswith("B"))


def _part_diag(faithful: Any) -> float | None:
    """The input's diagonal: its optimal box (true extent) when layer 3 reported it, else layer 3's plain box."""
    ext = _get(faithful, "extent_before_mm")
    if ext is not None and len(ext) == 3:
        d = math.sqrt(sum(float(e) ** 2 for e in ext))
        if d > 0.0:
            return d
    return _num(_get(faithful, "diag_mm"))


def _limit_mm(part_diag_mm: float | None) -> float | None:
    return None if part_diag_mm is None else max(FEATURE_ABS_MM, FEATURE_DIAG_SHARE * part_diag_mm)


# --------------------------------------------------------------------------- the metrics


def body_count_metric(history: Sequence[Any], before: int | None, after: int | None) -> MetricResult:
    if before is None or after is None:
        return MetricResult("body_count", UNRELIABLE, ("body counts not measured",))
    intended = unintended = 0
    unintended_ops: list[str] = []
    body_ids = False
    for diff in history:
        d = body_delta(diff)
        if d is None:
            continue
        body_ids = True
        if _op(diff) in JOIN_OPS or _op(diff) in DROP_OPS:
            intended += d
        elif d:
            unintended += d
            unintended_ops.append(f"{_op(diff)} {d:+d}")
    expected = before + intended
    value = {"before": before, "after": after, "expected": expected, "intended_delta": intended,
             "unintended_delta": unintended}
    if after == expected:
        return MetricResult("body_count", PASS, (), value)
    if unintended and after == expected + unintended:
        return MetricResult("body_count", UNRELIABLE,
                            (f"bodies {before} -> {after}: ops outside the intended joins and drops changed the count "
                             f"({', '.join(unintended_ops)}); split slivers inflate it",), value)
    if not body_ids and any(_op(d) in JOIN_OPS or _op(d) in DROP_OPS for d in history):
        return MetricResult("body_count", UNRELIABLE,
                            (f"bodies {before} -> {after}: the history joins or drops bodies but records no body ids",),
                            value)
    return MetricResult("body_count", FAIL,
                        (f"bodies {before} -> {after}, expected {expected} after the intended joins and drops",), value)


def bbox_metric(faithful: Any, loss: Any = None) -> MetricResult:
    ext_in = _get(faithful, "extent_before_mm")
    ext_out = _get(faithful, "extent_after_mm")
    if ext_in is not None and ext_out is not None and len(ext_in) == 3 and len(ext_out) == 3:
        e_in = [float(v) for v in ext_in]
        e_out = [float(v) for v in ext_out]
        diag = math.sqrt(sum(e * e for e in e_in))
        if diag <= 0.0:
            return MetricResult("bbox", UNRELIABLE, ("the input has no extent",))
        reasons: list[str] = []
        axes: dict[str, Any] = {}
        for name, a, b in zip("xyz", e_in, e_out, strict=True):
            if a < AXIS_MIN_SHARE * diag:
                continue
            change = (b - a) / a
            axes[name] = round(change, 6)
            if abs(b - a) > max(BBOX_TOLERANCE * a, BBOX_ABS_MM):
                reasons.append(f"{name} {change:+.1%} ({a:.4g} -> {b:.4g} mm), over +-{BBOX_TOLERANCE:.0%} "
                               f"and {BBOX_ABS_MM:g} mm")
        value = {"extent_before_mm": e_in, "extent_after_mm": e_out, "axis_change": axes}
        return MetricResult("bbox", FAIL if reasons else PASS, tuple(reasons), value)
    # no per-axis extents: the diagonal (layer 3), else the loss guard's surface fallback, stands in
    ratio = _num(_get(faithful, "bbox_ratio"))
    diag_in = _num(_get(faithful, "diag_mm"))
    source = "faithful.bbox_ratio"
    if ratio is None and loss is not None:
        ratio, source = _num(_get(loss, "bbox_kept")), "loss.bbox_kept"
        axis_min = _num(_get(loss, "axis_kept_min"))
        if axis_min is not None and axis_min < 1.0 - BBOX_TOLERANCE:
            return MetricResult("bbox", FAIL, (f"an axis kept {axis_min:.1%} of its extent (loss.axis_kept_min)",),
                                {"axis_kept_min": axis_min, "source": "loss.axis_kept_min"})
    if ratio is None:
        return MetricResult("bbox", UNRELIABLE, ("bounding box not measured",))
    abs_ok = diag_in is not None and abs(ratio - 1.0) * diag_in <= BBOX_ABS_MM
    diag_value: dict[str, Any] = {"diag_ratio": ratio, "source": source}
    if abs(ratio - 1.0) <= BBOX_TOLERANCE or abs_ok:
        return MetricResult("bbox", PASS, ("diagonal only (per-axis extents not measured)",), diag_value)
    return MetricResult("bbox", FAIL, (f"diagonal {ratio - 1.0:+.1%} ({source}), over +-{BBOX_TOLERANCE:.0%}",), diag_value)


def union_volume_metric(faithful: Any, loss: Any, history: Sequence[Any]) -> MetricResult:
    if loss is not None and _get(loss, "solidless"):
        return MetricResult("union_volume", UNRELIABLE, ("the input has no solids (solidless read): no volume",))
    detail = _get(loss, "detail", {}) or {}
    union = _num(detail.get("union_volume_ratio")) if isinstance(detail, Mapping) else None
    if union is None:
        union = _num(_get(loss, "union_volume_ratio"))       # a `LossReport.row()` carries it at the top level
    if union is not None:
        return _volume_verdict(union, union, "loss.union_volume_ratio")
    loss_measured = loss is not None and bool(_get(loss, "measured"))
    plain = _num(_get(loss, "volume_ratio")) if loss is not None else None
    source = "loss.volume_ratio"
    if plain is None:
        plain, source = _num(_get(faithful, "volume_ratio")), "faithful.volume_ratio"
    if plain is None:
        why = _get(loss, "unmeasured_why") if loss is not None else None
        return MetricResult("union_volume", UNRELIABLE,
                            (f"volume not measured on one side{f' ({why})' if why else ''}",))
    if plain <= 0.0:
        return MetricResult("union_volume", UNRELIABLE, (f"volume ratio {plain:.3g}: the output measured no volume",),
                            {"plain_ratio": plain})
    joined = [_op(d) for d in history if _op(d) in OVERLAP_JOIN_OPS]
    if not joined:
        return _volume_verdict(plain, plain, source)
    kept = _num(_get(loss, "part_kept")) if loss_measured else None
    if kept is None:
        return MetricResult("union_volume", UNRELIABLE,
                            (f"bodies were joined ({', '.join(sorted(set(joined)))}): the plain ratio {plain:.3g} "
                             "counts the input's overlaps twice and the common volume was not measured",),
                            {"plain_ratio": plain})
    # Without the union measurement only the REMOVAL is bounded: the output still occupies `part_kept` of the input.
    # Growth is not: the plain ratio divides by the SUMMED input volume, which exceeds the occupied (union) volume by
    # the overlaps, so a real growth can read as a shrink (summed 200, occupied 100, output 150: plain 0.75 for +50%).
    source = "loss.part_kept (bodies joined; union volume not measured)"
    if 1.0 - kept > UNION_VOLUME_TOLERANCE:
        return _volume_verdict(kept, 1.0, source)
    return MetricResult("union_volume", UNRELIABLE,
                        (f"bodies were joined ({', '.join(sorted(set(joined)))}) and the union volume was not "
                         f"measured: removal is bounded (kept {kept:.3g}) but growth is not",),
                        {"part_kept": kept, "plain_ratio": plain, "source": source})


def _volume_verdict(low: float, high: float, source: str) -> MetricResult:
    value = {"low": round(low, 6), "high": round(high, 6), "source": source}
    reasons: list[str] = []
    if 1.0 - low > UNION_VOLUME_TOLERANCE:
        reasons.append(f"union volume {low - 1.0:+.1%} ({source}), over {UNION_VOLUME_TOLERANCE:.0%}")
    if high - 1.0 > UNION_VOLUME_TOLERANCE:
        reasons.append(f"union volume {high - 1.0:+.1%} ({source}), over {UNION_VOLUME_TOLERANCE:.0%}")
    return MetricResult("union_volume", FAIL if reasons else PASS, tuple(reasons), value)


def removed_sites(history: Sequence[Any], part_diag_mm: float | None) -> tuple[list[SiteDetail], list[str]]:
    """Every sized removal in the history (rule 4), and the removal ops that recorded no size."""
    limit = _limit_mm(part_diag_mm)
    sites: list[SiteDetail] = []
    unsized: list[str] = []
    for step, diff in enumerate(history):
        op = _op(diff)
        if op not in FEATURE_REMOVAL_OPS and op not in DROP_OPS:
            continue
        kind: Literal["feature", "body"] = "body" if op in DROP_OPS else "feature"
        params = _params(diff)
        recorded = params.get(REMOVED_SIZES)
        rows: list[Mapping[str, Any]] = [r for r in (recorded or ()) if isinstance(r, Mapping)]
        if isinstance(recorded, (list, tuple)) and not recorded:
            continue                    # the op recorded its removals, and there were none (a merge, say)
        if not rows:
            raw = params.get("measured")
            measured: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
            size = next((_num(measured.get(k)) for k in SIZE_KEYS if _num(measured.get(k)) is not None), None)
            if size is not None:
                rows = [{"id": f"{op}#{step}", "diag_mm": size, "area_mm2": measured.get("area_mm2"), "kind": kind}]
        if not rows:
            unsized.append(f"{op}#{step}")
            continue
        for n, r in enumerate(rows):
            diag = _num(r.get("diag_mm"))
            row_kind: Literal["feature", "body"] = "body" if r.get("kind") == "body" else (
                "feature" if r.get("kind") == "feature" else kind)
            if diag is None:
                unsized.append(f"{op}#{step}")
                continue
            if limit is None:
                status, why = UNRELIABLE, "part diagonal not known"
            elif diag <= limit:
                status, why = PASS, ""
            else:
                status, why = FAIL, f"{diag:.4g} mm over the {limit:.4g} mm limit"
            sites.append(SiteDetail(op=op, step=step, id=str(r.get("id") or f"{op}#{step}.{n}"), kind=row_kind,
                                    diag_mm=diag, area_mm2=_num(r.get("area_mm2")), limit_mm=limit, status=status,
                                    reason=why))
    return sites, unsized


def removed_features_metric(sites: Sequence[SiteDetail], unsized: Sequence[str],
                            part_diag_mm: float | None) -> tuple[MetricResult, float | None]:
    areas = [s.area_mm2 for s in sites if s.area_mm2 is not None]
    total = float(sum(areas)) if areas else None
    value: dict[str, Any] = {"limit_mm": _limit_mm(part_diag_mm), "sites": len(sites), "removed_area_mm2": total,
                             "largest_mm": max((s.diag_mm for s in sites if s.diag_mm is not None), default=None)}
    failed = [s for s in sites if s.status == FAIL]
    if failed:
        return MetricResult("removed_features", FAIL,
                            tuple(f"{s.kind} {s.id} ({s.op}): {s.reason}" for s in failed), value), total
    reasons = [f"{u} recorded no removed-feature size" for u in unsized]
    reasons += [f"{s.id} ({s.op}): {s.reason}" for s in sites if s.status == UNRELIABLE]
    if reasons:
        return MetricResult("removed_features", UNRELIABLE, tuple(reasons), value), total
    return MetricResult("removed_features", PASS, (), value), total


def destroyed_metric(loss: Any, history: Sequence[Any]) -> MetricResult:
    if loss is None:
        if not history:
            return MetricResult("destroyed_part", PASS, ("the output is the input",))
        return MetricResult("destroyed_part", UNRELIABLE, ("loss not measured",))
    reason = _get(loss, "reason")
    value = {k: _get(loss, k) for k in ("part_kept", "area_kept", "bbox_kept", "axis_kept_min", "measured")}
    value["lost_bodies"] = list(_get(loss, "lost_bodies", ()) or ())
    if reason:
        return MetricResult("destroyed_part", FAIL, (f"destroyed-part signal: {reason}",), value)
    if not _get(loss, "measured") and _get(loss, "area_kept") is None:
        return MetricResult("destroyed_part", UNRELIABLE,
                            (f"loss not measured ({_get(loss, 'unmeasured_why') or 'unknown'})",), value)
    return MetricResult("destroyed_part", PASS, (), value)


# --------------------------------------------------------------------------- the two forms


def _verdict(metrics: Iterable[MetricResult]) -> Status:
    statuses = [m.status for m in metrics]
    if FAIL in statuses:
        return FAIL
    return UNRELIABLE if UNRELIABLE in statuses else PASS


def same_part(faithful: Any, loss: Any, history: Sequence[Any] | None, *,
              part_diag_mm: float | None = None, history_known: bool = True) -> SamePartResult:
    """The full metric verdict at delivery (see the module docstring). Never raises on missing data: what it cannot
    read is `unreliable`."""
    history = list(history or ())
    diag = part_diag_mm if part_diag_mm is not None else _part_diag(faithful)
    sites, unsized = removed_sites(history, diag)
    removed, area = removed_features_metric(sites, unsized, diag)
    before, after = _get(faithful, "bodies_before"), _get(faithful, "bodies_after")
    bodies = body_count_metric(history, before if isinstance(before, int) else None,
                               after if isinstance(after, int) else None)
    destroyed = destroyed_metric(loss, history)
    if not history_known:
        unknown = "the op history was not recorded"
        if bodies.status == FAIL:
            bodies = MetricResult("body_count", UNRELIABLE, (*bodies.reasons, unknown), bodies.value)
        removed = MetricResult("removed_features", UNRELIABLE, (unknown,), removed.value)
        if loss is None:
            destroyed = MetricResult("destroyed_part", UNRELIABLE, ("loss not measured",))
    metrics = (
        bodies,
        bbox_metric(faithful, loss),
        union_volume_metric(faithful, loss, history),
        removed,
        destroyed,
    )
    return SamePartResult(verdict=_verdict(metrics), metrics=metrics, sites=tuple(sites), removed_area_mm2=area,
                          form="full")


CHEAP_UNMEASURED = "not measured in the cheap form"


def same_part_cheap(history: Sequence[Any] | None, *, part_diag_mm: float | None,
                    bodies_before: int | None = None, bodies_after: int | None = None,
                    volume_ratio: float | None = None, part_kept: float | None = None) -> SamePartResult:
    """The cheap metric check during the search: the op record only (removed-group spans, body count from the
    history, the union-volume delta when the caller has one). Drop a candidate only on `clearly_fails`."""
    history = list(history or ())
    sites, unsized = removed_sites(history, part_diag_mm)
    removed, area = removed_features_metric(sites, unsized, part_diag_mm)
    if volume_ratio is None and part_kept is None:
        volume = MetricResult("union_volume", UNRELIABLE, (CHEAP_UNMEASURED,))
    else:
        stand_in = {"measured": part_kept is not None, "volume_ratio": volume_ratio, "part_kept": part_kept}
        volume = union_volume_metric(None, stand_in, history)
    metrics = (
        body_count_metric(history, bodies_before, bodies_after),
        MetricResult("bbox", UNRELIABLE, (CHEAP_UNMEASURED,)),
        volume,
        removed,
        MetricResult("destroyed_part", UNRELIABLE, (CHEAP_UNMEASURED,)),
    )
    return SamePartResult(verdict=_verdict(metrics), metrics=metrics, sites=tuple(sites), removed_area_mm2=area,
                          form="cheap")


__all__ = ["AXIS_MIN_SHARE", "BBOX_ABS_MM", "BBOX_TOLERANCE", "DROP_OPS", "FAIL", "FEATURE_ABS_MM",
           "FEATURE_DIAG_SHARE", "FEATURE_REMOVAL_OPS", "JOIN_OPS", "METRICS", "PASS", "REMOVED_SIZES",
           "UNION_VOLUME_TOLERANCE", "UNRELIABLE", "VERSION", "MetricResult", "SamePartResult", "SiteDetail",
           "Status", "body_count_of", "body_delta", "same_part", "same_part_cheap"]
