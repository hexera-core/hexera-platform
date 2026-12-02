# Responsibility: the DESTROYED-PART SIGNAL (lane B22's catastrophic-loss measurement; a signal since CRS rule 3).
# Owns: LossReport, the thresholds, and `check_loss` (the parent side of the `v4_volume_loss` kernel call).
# Boundaries: no OCCT here; the measurement is the kernel call (loss_kernel). `verdict.same_part` turns
#             `LossReport.destroyed` into a strong FAIL signal; the search ranks a destroyed state below every intact
#             one; NOTHING refuses on it alone any more.
"""Did the repair still deliver the customer's part, or a fragment of it?

A SIGNAL, NOT A REFUSAL (owner, CRS rules 2026-12-01 / 2026-12-02, rule 3; plan 2026-12-02 section 3). Until then
the rules below REFUSED a delivery on their own. Now `destroyed` (the same thresholds, unchanged) is metric 5 of
`verdict.same_part`: a strong fail signal the verifier agent sees and may overrule. The search still prefers any
intact state to a destroyed one (`search.py`, `tournament.py`), and a destroyed output that is delivered is flagged
for review. The only hard floor left at delivery is a mesh-invalid output. Everything below that says "refuses"
describes when the signal FIRES.

Everything else layer 3 measures (deviation, area, volume and bbox ratios, the 25%/10% gaming limits) is
REPORTED and gates nothing. This one refuses, because the states it describes are not repairs: v4's
`search_ai` delivered sha 3e7c2a1197c3 at 0.00069x the input's volume - 0.07% of the part, valid and
meshable, and worthless.

THE RULE, against the ORIGINAL INPUT and never against the parent state (a chain of individually mild
losses is the way a part disappears):

1. the part: the output may not keep under `KEEP_FRACTION` of the input's volume;
2. a body: no input body may have under `KEEP_FRACTION` of ITS OWN volume left.

ORIENTATION IS NOT GEOMETRY, and getting that wrong was this rule's one real hole (lane C20, B26): a solid
whose faces point inward encloses the same points, `GProp` calls its volume negative, and OCCT's `Common`
against it returns its COMPLEMENT - so everything OUTSIDE it counted as KEPT. On 0051_00510567 this rule read
`part_kept` 0.697 for a delivery holding 0.07% of the part, and refused the file only because four other bodies
happened to fall outside it; an inverted solid covering the rest would have made the rule DELIVER a destroyed
fragment. Every Boolean now runs on positively oriented solids, and an output solid that cannot be oriented
positive makes the whole report UNMEASURED rather than a measured complement.

A SELF-INTERSECTING INPUT BODY IS MEASURED BY TESSELLATION (owner decision A, 2026-11-25; the rule is unchanged,
only its measurement). OCCT's Common on a self-interfering argument returns ~0 (b25999e0f8be read "kept 0.0" on a
1e-5 volume change), so for a body layer 1's own rule calls self-intersecting the kernel samples interior points of
the body's triangulation and counts how many the output's triangulation still contains (`repair_v5.tess_kernel`).
The same measurement decides whenever Common CONTRADICTS the plain volumes - it calls a body lost while the part's
volume barely moved (step 7: a pure split of a valid body read "kept 0.85%" at a 5e-14 volume change). Being a real
measurement, it cannot let a real loss through: a deleted body's interior points are not in the output.

"KEPT" IS COMMON VOLUME, NOT A VOLUME RATIO. The measure is `volume(Common(input body, output))`, how much
of that body the output still occupies, for two reasons. A plain ratio counts volume the output has
anywhere, so a "repair" that deleted a wing and doubled a boss could pass; and the overlap repairs this
engine exists for legitimately REDUCE total volume, because two interpenetrating bodies count their shared
volume twice before the fuse and once after.

WHICH IS WHY A FUSE IS NOT A LOSS, and why the rule is not written on the body COUNT: fusing 8 touching
bodies into 4 leaves every input body's volume exactly where it was, so every body keeps ~1.0 and nothing
is refused. A body is lost when its volume is GONE, not when its identity was merged into a neighbour.

A solid-less input (loose faces, a shell) has no volume to keep and cannot trip the VOLUME rule: a correct
heal that makes it a solid must never be refused for it (the same exemption `faithful_kernel` makes).

THE SURFACE FALLBACK (CRS v5 round 2, item loss). That exemption was a hole: a rule with nothing to measure refused
nothing, whatever the output kept. So WHEN THE VOLUME RULE CANNOT SPEAK - a solid-less input, or a volume
measurement that produced nothing (a failed call, every body's Boolean failed, an output solid that cannot be
oriented) - two cruder measurements of the same question stand in, against the same ORIGINAL input:

3. the surface: the output may not keep under `AREA_KEEP_FRACTION` (25%) of the input's total face area;
4. the extent: the output's bounding box may not collapse - its diagonal, or any axis that is a real extent of the
   input (at least `AXIS_MIN_SHARE` of its diagonal), under `BBOX_KEEP_FRACTION` (10%) of the input's - unless the
   output still keeps `DEBRIS_AREA_FRACTION` (90%) of the input's area.

They cannot refuse a legitimate repair, which is why the thresholds are where they are:
- a heal that turns loose faces or a shell into a solid KEEPS its faces (sewing, closing and orienting move no
  material) and ADDS the hole fills: area kept >= ~1.0 (3e727f1145e0, solid-less and repaired: 1.41), box the same;
- sliver, small-face and small-feature removals remove a few percent of the area at most;
- the largest legitimate area drops are de-duplication: an input that stores every face twice (two coincident
  copies of a shell or of a body), or a fuse of two coincident bodies when the volume call failed, keeps 0.5 of its
  area, and three coincident copies keep 0.33. 25% is under every one of those; 782680a42964's ~0.11 is under it;
- a box collapses legitimately only when stray DEBRIS far from the part is removed, and debris is by definition a
  small share of the surface: the 90% exemption keeps that repair, and an extent rule that also took 10% of the
  area would already be refusing a part that lost most of its box. Axes the input barely has (a flat sheet's
  thickness, under 1% of the diagonal) are not compared: their ratio is noise.
- ONE FACE THAT OUTWEIGHS ALL THE OTHERS TOGETHER (over half a shape's area) is left out of that shape's area and
  box, on both sides (`loss_kernel._area_box`). The case that prompted this fallback, 782680a42964, was reported as
  "delivered keeping 0.8% of the volume, 11% of the area", but its output BREP keeps every face (area 1.0): the
  numbers compare the delivered STEP against the input as READ, whose offset face F590 is a broken surface of
  649,000 mm2 (90% of the read area, a mesh spanning 2.8 m on a 0.17 m part) that the STEP writer re-encodes sanely.
  Counted, that one face would make a repair that FIXED it read "kept 11%" and a collapsed box, and be refused.
  Left out, such a fix reads ~1.0, while a fragment that keeps only a dominant face still reads ~0 (its own
  dominant face is left out too). A single face that is truly most of a part (a sphere, a one-face sheet) leaves
  nothing to compare and fails open; the volume rule still covers every input that has a volume.
These rules only run where the volume rule cannot: a measured volume decides on its own, exactly as before.

FAIL-OPEN, DELIBERATELY. Anything that stops the measurement - a failed Boolean, a timeout, a dead pool,
more bodies than the cap - leaves `measured` False and refuses NOTHING unless the surface fallback measured a
loss. A refusal is a claim about the part, so it is made only on evidence; a state neither measurement could
read is delivered exactly as it was before this rule existed, and the row says the measurement did not happen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: The floor. An output keeping under this fraction of the input part's volume, or of any one input body's
#: volume, is not a repair of that part. 10% is the owner's ruling of 2026-11-24.
KEEP_FRACTION = 0.10
#: Input bodies whose kept fraction is measured, largest by volume first. A part with more bodies than this
#: is measured as far as the cap and reports `bodies_measured`; the part-level number still covers them all.
MAX_BODIES = 64
#: One measurement's wall. It is a bounded number of Booleans (one per body, plus the part), but on a big
#: assembly each is seconds, and a timeout must never cost the search its state - it only stops the claim.
#: raised 3x by owner rule 2026-12-02 (was 300.0)
CALL_TIMEOUT_S = 900.0
#: The surface fallback's floors (the module docstring justifies each): output face area over input face area;
#: output box diagonal / real axis extent over the input's; the area share that marks what was removed as debris.
AREA_KEEP_FRACTION = 0.25
BBOX_KEEP_FRACTION = 0.10
DEBRIS_AREA_FRACTION = 0.90
#: an input axis shorter than this share of the input's box diagonal is not a real extent (a sheet's thickness)
AXIS_MIN_SHARE = 0.01
#: the stand-alone surface call's wall (a parent whose volume call failed asks only for areas and boxes)
#: raised 3x by owner rule 2026-12-02 (was 60.0)
SURFACE_TIMEOUT_S = 180.0
#: CRS rule 3: the union-volume call's wall (`check_loss(union=True)`, at delivery only). A per-call hang limit: a
#: timeout leaves the union unmeasured and costs nothing else
UNION_TIMEOUT_S = 180.0


@dataclass(frozen=True)
class LossReport:
    """What the output kept of the input. `measured` False means nothing here may refuse anything."""

    measured: bool
    #: common volume with the input, over the input's volume: 1.0 keeps the part, 0.0 keeps none of it.
    #: None when not measured.
    part_kept: float | None = None
    #: the plain volume ratio (output over input), REPORTED only - it is not what the rule reads. A fuse of
    #: overlapping bodies drops it below 1.0 without losing anything.
    volume_ratio: float | None = None
    #: input bodies (`S<k>`, 1-based solid indices of the input) keeping under `KEEP_FRACTION` of their own volume
    lost_bodies: tuple[str, ...] = ()
    #: the smallest kept fraction over the measured bodies (None when none were measured)
    kept_min: float | None = None
    bodies_total: int = 0
    bodies_measured: int = 0
    #: the input has no solids, so it has no volume and no body to keep: this rule does not apply to it
    solidless: bool = False
    #: why it was not measured, when it was not (`error: ...`, `timeout`, `too_many_bodies`)
    unmeasured_why: str | None = None
    #: per-body kept fractions, for the row and the trace, and what had to be re-oriented (`inverted`)
    detail: dict[str, Any] = field(default_factory=dict)
    #: THE SURFACE FALLBACK (rules 3 and 4), measured only where the volume rule cannot speak. None = not measured.
    #: output face area over input face area
    area_kept: float | None = None
    #: output box diagonal over input box diagonal
    bbox_kept: float | None = None
    #: the smallest output/input extent over the input's real axes (`AXIS_MIN_SHARE`)
    axis_kept_min: float | None = None

    @property
    def volume_applies(self) -> bool:
        """The volume rule (1, 2) speaks: it measured, and the input has volume. Otherwise the surface fallback does."""
        return self.measured and not self.solidless

    @property
    def destroyed(self) -> bool:
        """The destroyed-part SIGNAL: True only on MEASURED evidence that a rule was broken (1 or 2 when the volume was
        measured, else 3 or 4). A strong fail signal for `verdict.same_part`, never a refusal on its own."""
        return self.reason is not None

    @property
    def catastrophic(self) -> bool:
        """The old name of `destroyed`, kept for rows and readers written before CRS rule 3. Refuses nothing."""
        return self.destroyed

    @property
    def reason(self) -> str | None:
        """Which rule refused: `part_volume_lost`, `body_lost`, `part_area_lost`, `bbox_collapsed`, or None."""
        if self.volume_applies:
            if self.part_kept is not None and self.part_kept < KEEP_FRACTION:
                return "part_volume_lost"
            return "body_lost" if self.lost_bodies else None
        if self.area_kept is None:
            return None                       # nothing measured at all: fail open, as before
        if self.area_kept < AREA_KEEP_FRACTION:
            return "part_area_lost"
        collapsed = any(k is not None and k < BBOX_KEEP_FRACTION for k in (self.bbox_kept, self.axis_kept_min))
        if collapsed and self.area_kept < DEBRIS_AREA_FRACTION:
            return "bbox_collapsed"
        return None

    def row(self) -> dict[str, Any]:
        """The fields a row carries, so `report.py` can count refusals and show what was kept."""
        # `catastrophic` stays in the row for older readers; since CRS rule 3 it means `destroyed` (a signal) and the
        # delivery gate no longer refuses on it
        return {"measured": self.measured, "destroyed": self.destroyed, "catastrophic": self.destroyed,
                "reason": self.reason,
                "part_kept": self.part_kept, "volume_ratio": self.volume_ratio,
                "lost_bodies": list(self.lost_bodies), "kept_min": self.kept_min,
                "bodies_total": self.bodies_total, "bodies_measured": self.bodies_measured,
                "solidless": self.solidless, "unmeasured_why": self.unmeasured_why,
                "area_kept": self.area_kept, "bbox_kept": self.bbox_kept, "axis_kept_min": self.axis_kept_min,
                "union_volume_ratio": self.detail.get("union_volume_ratio")}


UNMEASURED = LossReport(measured=False, unmeasured_why="not_measured")


def _unmeasured(why: str) -> LossReport:
    return LossReport(measured=False, unmeasured_why=why)


def check_loss(pool: Any, original_brep: str, repaired_brep: str, *,
               timeout_s: float = CALL_TIMEOUT_S, keep_fraction: float = KEEP_FRACTION,
               union: bool = False) -> LossReport:
    """How much of the input BREP the output BREP still keeps (`v4_volume_loss`). NEVER raises: every failure
    comes back as an unmeasured report, which refuses nothing. `union` (at delivery, CRS rule 3) also measures both
    sides' union volume, overlaps counted once (`v4_union_volume`), into `detail["union_volume_ratio"]` for
    `verdict.same_part`; a failed union call leaves it out and changes nothing else."""
    import time

    from meshpipeline.cad.repair_v5 import events as EV

    t0 = time.monotonic()
    report = _check_loss(pool, original_brep, repaired_brep, timeout_s=timeout_s, keep_fraction=keep_fraction)
    if (not report.volume_applies and report.area_kept is None and report.detail.get("surface") is None
            and not str(report.unmeasured_why or "").startswith("timeout")):
        # the volume rule cannot speak and the payload brought no surface numbers (the call itself failed): ask for
        # only those, so a failed volume measurement is not by itself a pass. Not after a TIMEOUT: that call ran out
        # of its phase's time (every unmeasured row of the round-1 wave was "deadline has passed" / "cut at its
        # phase's deadline"), and a second call would only spend more of a deadline already gone.
        report = with_surface(report, _surface_call(pool, original_brep, repaired_brep,
                                                    timeout_s=min(SURFACE_TIMEOUT_S, timeout_s)))
    if union and not report.solidless:
        report = with_union(report, _union_call(pool, original_brep, repaired_brep,
                                                timeout_s=min(UNION_TIMEOUT_S, timeout_s)))
    EV.emit("loss_check", severity="WARNING" if report.catastrophic else "INFO", original=str(original_brep),
            repaired=str(repaired_brep), keep_fraction=keep_fraction, **report.row(),
            inverted=report.detail.get("inverted"), seconds=round(time.monotonic() - t0, 3),
            screened=len(report.detail.get("screened") or ()), bodies=report.detail.get("bodies"),
            surface=report.detail.get("surface"))
    return report


def _surface_call(pool: Any, original_brep: str, repaired_brep: str, *, timeout_s: float) -> dict:
    """`v4_volume_loss` with `surface_only`: the surface fallback's raw numbers, or `{"error": ...}` (which refuses
    nothing)."""
    try:
        got = pool.call("v4_volume_loss", {"original": str(original_brep), "repaired": str(repaired_brep),
                                           "surface_only": True}, timeout_s=timeout_s)
    except Exception as exc:  # noqa: BLE001 - unmeasured, as before this fallback existed
        return {"error": f"{type(exc).__name__}: {exc}"}
    if not got.ok or got.value is None:
        return {"error": f"{got.status}: {got.error}"}
    return dict(got.value.get("surface") or {"error": "no surface in the reply"})


def _union_call(pool: Any, original_brep: str, repaired_brep: str, *, timeout_s: float) -> dict:
    """`v4_union_volume`: both sides' union volume, or `{"error": ...}`."""
    try:
        got = pool.call("v4_union_volume", {"original": str(original_brep), "repaired": str(repaired_brep)},
                        timeout_s=timeout_s)
    except Exception as exc:  # noqa: BLE001 - unmeasured
        return {"error": f"{type(exc).__name__}: {exc}"}
    if not got.ok or got.value is None:
        return {"error": f"{got.status}: {got.error}"}
    return dict(got.value)


def with_union(report: LossReport, union: dict) -> LossReport:
    """`report` with the union measurement in `detail["union"]`, and its ratio in `detail["union_volume_ratio"]`
    when both sides were measured."""
    from dataclasses import replace

    detail = {**report.detail, "union": union}
    ratio = union.get("union_volume_ratio")
    if isinstance(ratio, (int, float)) and ratio > 0.0:
        detail["union_volume_ratio"] = float(ratio)
    return replace(report, detail=detail)


def surface_kept(surface: dict | None) -> dict[str, float | None]:
    """`area_kept`, `bbox_kept`, `axis_kept_min` from the kernel's surface numbers (`loss_kernel._surface`). Pure.
    Anything missing, non-positive on the input side or errored is None: UNMEASURED, never a zero."""
    none: dict[str, float | None] = {"area_kept": None, "bbox_kept": None, "axis_kept_min": None}
    if not surface or surface.get("error"):
        return none
    try:
        area_in, area_out = float(surface["area_in"]), float(surface["area_out"])
        box_in, box_out = [float(v) for v in surface.get("box_in") or ()], [float(v) for v in surface.get("box_out") or ()]
    except (KeyError, TypeError, ValueError):
        return none
    if area_in <= 0.0:
        return none
    out: dict[str, float | None] = {**none, "area_kept": max(0.0, area_out) / area_in}
    if int(surface.get("dominant_in") or 0) != int(surface.get("dominant_out") or 0):
        # the SET of left-out dominant faces changed between the sides (review, PR #589): a face merge can make an
        # output face dominant (an open sheet of two equal faces unified into one leaves nothing to measure), and a
        # broken dominant face can be repaired away. The filtered numbers then compare different things, so a
        # refusal needs the RAW areas to agree that the area went, and the box (filtered) is unmeasured.
        try:
            raw_in, raw_out = float(surface["raw_area_in"]), float(surface["raw_area_out"])
        except (KeyError, TypeError, ValueError):
            return none
        if raw_in <= 0.0:
            return none
        out["area_kept"] = max(float(out["area_kept"] or 0.0), max(0.0, raw_out) / raw_in)
        return out
    if len(box_in) != 6:
        return out
    ext_in = [box_in[k + 3] - box_in[k] for k in range(3)]
    diag_in = sum(e * e for e in ext_in) ** 0.5
    if diag_in <= 0.0:
        return out
    if len(box_out) != 6:
        # the output has no extent at all (an empty shape): its box kept nothing
        return {**out, "bbox_kept": 0.0, "axis_kept_min": 0.0}
    ext_out = [max(0.0, box_out[k + 3] - box_out[k]) for k in range(3)]
    out["bbox_kept"] = sum(e * e for e in ext_out) ** 0.5 / diag_in
    axes = [eo / ei for ei, eo in zip(ext_in, ext_out, strict=True) if ei >= AXIS_MIN_SHARE * diag_in]
    out["axis_kept_min"] = min(axes) if axes else None
    return out


def with_surface(report: LossReport, surface: dict | None) -> LossReport:
    """`report` with the surface fallback's numbers (and the raw ones in `detail["surface"]`) filled in."""
    from dataclasses import replace

    got = surface_kept(surface)
    return replace(report, area_kept=got["area_kept"], bbox_kept=got["bbox_kept"], axis_kept_min=got["axis_kept_min"],
                   detail={**report.detail, "surface": surface})


def _check_loss(pool: Any, original_brep: str, repaired_brep: str, *, timeout_s: float,
                keep_fraction: float) -> LossReport:
    payload = {"original": str(original_brep), "repaired": str(repaired_brep), "max_bodies": MAX_BODIES,
               "keep_fraction": keep_fraction, "defer_over": INLINE_BODIES}
    try:
        got = pool.call("v4_volume_loss", payload, timeout_s=timeout_s)
    except Exception as exc:  # noqa: BLE001 - an unmeasured state is delivered as it was before this rule existed
        return _unmeasured(f"error: {type(exc).__name__}: {exc}")
    if not got.ok or got.value is None:
        return _unmeasured(f"{got.status}: {got.error}")
    value = got.value
    if value.get("deferred"):
        value = _measure_deferred(pool, payload, value, timeout_s=timeout_s)
    return from_kernel(value, keep_fraction=keep_fraction)


#: CRS v5 r2h: a candidate that changed at most this many input bodies is measured in the screening call itself;
#: more, and they are measured in up to `PARALLEL_CALLS` kernel calls at once (the pool queues what it cannot run).
#: Not 1: each extra call re-reads both BREPs and waits for a worker, and the tournament's parallel heats keep the pool
#: busy (r2h VM run, 5accc12fa47d: 2-3 changed bodies fanned out took 131-168 s in place; the same candidates measured
#: in one call, alone, with the input side cached, took 8-11 s)
INLINE_BODIES = 4
PARALLEL_CALLS = 3


def _measure_deferred(pool: Any, payload: dict, first: dict, *, timeout_s: float) -> dict:
    """`first` (the screening call: the unchanged bodies kept, the changed ones `deferred`) completed by measuring the
    deferred bodies in parallel calls, merged into one payload. A chunk that fails leaves ITS bodies unmeasured
    (None), exactly as a body whose Boolean failed inside one call always was."""
    from concurrent.futures import ThreadPoolExecutor

    names = list(first["deferred"])
    width = max(1, min(PARALLEL_CALLS, len(names)))
    chunks = [names[k::width] for k in range(width)]

    def one(chunk: list[str]) -> dict | None:
        try:
            got = pool.call("v4_volume_loss", {**payload, "bodies": chunk, "defer_over": None}, timeout_s=timeout_s)
        except Exception:  # noqa: BLE001 - this chunk's bodies are unmeasured; the rest still stand
            return None
        return got.value if got.ok and got.value is not None else None

    with ThreadPoolExecutor(max_workers=width) as ex:
        parts = list(ex.map(one, chunks))
    merged = {**first, "bodies": dict(first.get("bodies") or {}), "tessellated": dict(first.get("tessellated") or {}),
              "self_intersecting": list(first.get("self_intersecting") or []), "deferred": []}
    kept_sum, vol_sum = float(first.get("kept_sum") or 0.0), float(first.get("vol_sum") or 0.0)
    for chunk, part in zip(chunks, parts, strict=True):
        if part is None:
            merged["bodies"].update(dict.fromkeys(chunk))
            continue
        merged["bodies"].update(part.get("bodies") or {})
        merged["tessellated"].update(part.get("tessellated") or {})
        merged["self_intersecting"] += list(part.get("self_intersecting") or [])
        kept_sum += float(part.get("kept_sum") or 0.0)
        vol_sum += float(part.get("vol_sum") or 0.0)
        merged["seconds"] = max(float(merged.get("seconds") or 0.0), float(part.get("seconds") or 0.0))
    merged["kept_sum"], merged["vol_sum"] = kept_sum, vol_sum
    merged["part_kept"] = None if vol_sum <= 0.0 else kept_sum / vol_sum
    merged["self_intersecting"] = sorted(set(merged["self_intersecting"]), key=_body_index)
    return merged


def from_kernel(value: dict, *, keep_fraction: float = KEEP_FRACTION) -> LossReport:
    """A `v4_volume_loss` payload as a `LossReport`. The THRESHOLD IS APPLIED HERE, not in the worker: the
    kernel measures and this file decides, so the rule lives in one place."""
    report = _from_kernel(value, keep_fraction=keep_fraction)
    surface = value.get("surface")
    return report if surface is None else with_surface(report, surface)


def _from_kernel(value: dict, *, keep_fraction: float) -> LossReport:
    if value.get("solidless"):
        return LossReport(measured=True, solidless=True, bodies_total=int(value.get("bodies_total") or 0),
                          volume_ratio=value.get("volume_ratio"), detail={"bodies": {}})
    bodies: dict[str, Any] = dict(value.get("bodies") or {})
    kept = {k: float(v) for k, v in bodies.items() if v is not None}
    if value.get("unmeasured_why") and value.get("part_kept") is None:
        # the kernel measured nothing it would stand behind (an output solid it could not orient positive):
        # the rule claims nothing, and layer 1 reports the negative solid on its own account
        return LossReport(measured=False, unmeasured_why=str(value["unmeasured_why"]),
                          volume_ratio=value.get("volume_ratio"), bodies_total=int(value.get("bodies_total") or 0),
                          detail={"inverted": value.get("inverted") or {}})
    if not kept and value.get("part_kept") is None:
        # a payload that measured nothing claims nothing: `measured` True with no number in it would be a report
        # that refuses nothing while LOOKING like evidence, and the next rule written on top of it would be wrong
        return _unmeasured("nothing_measured")
    lost = tuple(sorted((k for k, v in kept.items() if v < keep_fraction), key=_body_index))
    part_kept = value.get("part_kept")
    return LossReport(
        measured=True,
        part_kept=None if part_kept is None else float(part_kept),
        volume_ratio=value.get("volume_ratio"),
        lost_bodies=lost,
        kept_min=min(kept.values()) if kept else None,
        bodies_total=int(value.get("bodies_total") or 0),
        bodies_measured=len(kept),
        unmeasured_why=value.get("unmeasured_why"),
        detail={"bodies": bodies, "unmeasured_bodies": [k for k, v in bodies.items() if v is None],
                "inverted": value.get("inverted") or {},
                # v5 step 8: bodies layer 1 says self-intersect are measured by tessellation, not by Common
                "self_intersecting": list(value.get("self_intersecting") or []),
                "tessellated": dict(value.get("tessellated") or {}),
                # CRS v5 r2h: the bodies the exact screen kept unchanged, with no Boolean
                "screened": list(value.get("screened") or []),
                "shape_screened": list(value.get("shape_screened") or [])},
    )


def _body_index(name: str) -> tuple[int, str]:
    try:
        return int(name[1:]), name
    except ValueError:
        return 1 << 30, name


__all__ = ["AREA_KEEP_FRACTION", "BBOX_KEEP_FRACTION", "CALL_TIMEOUT_S", "DEBRIS_AREA_FRACTION", "KEEP_FRACTION",
           "MAX_BODIES", "UNION_TIMEOUT_S", "LossReport", "check_loss", "from_kernel", "surface_kept", "with_surface",
           "with_union"]
