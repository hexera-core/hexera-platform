# Responsibility: CRS v5's GAP CLOSING rule for the close_faces class (owner decisions GAP CLOSING 2026-11-26 and
#                 CLOSE AIR GAPS 2026-11-30): which close pairs are air gaps to close and which are material walls to
#                 leave to the check's thin-wall sizing, the cause kind that picks the class's row, the rows themselves,
#                 and how far a closure may move. Pure: no OCCT.
# Owns: `kind_of`, `ROWS`, `CLOSING_OPS`, `JOINING_OPS`, `OPENING_OPS`, `THICKENING_OPS`, `thicken_params`, `move_limit_mm`, `glue_limit_mm`,
#       `glue_params`, `clearance_mm`, `open_params`, `sag_bridges`, `closed_any`, `opened_any`, `thickened_any`.
# Boundaries: NOT AN OP (ONE ENGINE, owner 2026-11-30): the ops are the registry's - `fill_gap` and its other
#             direction `open_gap` (`repair_v4/ops/gap_close.py`, one kernel fn), `conformalise` (fragment, fuzzy: the
#             glue), `tweak` and `fuse` (the last resort of a two-body contact, after the fill);
#             this module is the close_faces class's menu rows and the numbers that aim them. The class rule is
#             diagnose.py (it stores `kind_of`'s answer as the cause kind), the parameters seq.params_for, the review
#             flag result.py. Nothing here tunes a mesher or decides a keep.
"""Close an air gap; leave a material wall to the check.

A close pair is one of two things, and the repair for each is different:

* a MATERIAL WALL - two faces of one body with the body's material between them (a tube's wall, a thin rib). That is
  valid geometry: the check's meshers size it (`verdict.thin_sizing`, fix M) as the product mesher does, so no repair
  should move it. Its row keeps the splits and defeature, never a closure or a body move.
* an AIR GAP - two bodies apart, or two faces of one body with air between them (a slot, a groove, a clearance). The
  owner decided (CLOSE AIR GAPS, 2026-11-30) that v5 closes these, of ANY size, when that makes the part meshable;
  each closure goes to review and the least change still wins. Its row is the closures first: glue (`conformalise`
  fragment at a fuzzy value over the gap - two bodies a slip apart), fill (`fill_gap`, any size, one body or two),
  tweak (two bodies a slip apart, parallel faces - never coaxial, where a translation makes a line contact, not a
  closure).

THE SPLITS ENTER AN AIR GAP'S ROW ONLY WHEN THE FACET SAG CAN BRIDGE THE GAP (`sag_bridges`). A split subdivides faces
so their facets sag less; it cannot close a gap. Wave snap-nrm-202611290944 (7c00602ed): splits left close_faces
"still there" 106 times, every one on a pair whose gap the facets at h could not bridge or on a flat pair (no sag).
WHERE THE SAG DOES BRIDGE THE GAP, THE SPLITS LEAD and the closures follow: a split moves no surface, so it is the least
change (C23: split_aligned took f9501251fb30's shaft-in-bore to a mesh), and on a part over the tournament's
large-part size the first survivor in row order wins.

`between` is measured by `diagnose_kernel.v5_pair_facts` (the closest points' midpoint against the pair's solid):
"material", "air", or None (unknown - only edge solutions, their midpoint on the boundary). An UNSURE pair of one
body gets the fill first (fill_gap measures many midpoints itself and declines a wall, `material_between`, cheaply)
and then the wall's splits: on fa51b0777's subset run fill_gap found only material between the pairs of 7918be4052b3,
b102922dbd8e and cbe8c3abc11c, and an air-gap row would have left those walls no split to try.
"""

from __future__ import annotations

import math
from typing import Any

from meshpipeline.cad.repair_v4 import limits

#: the op that closes a gap of any size: a delivered state that used it is flagged for review (`result.from_v5`). The
#: slip glue (`conformalise`) moves at most the slip size, under the review line, as the conformal pass always did
CLOSING_OPS = frozenset({"fill_gap"})
#: the op that OPENS a contact to a set clearance (contact repair option b, 2026-11-30): its delivered part is flagged
#: for review too (`result.GAP_OPENED`), whatever layer 3 measures
OPENING_OPS = frozenset({"open_gap"})
#: the op that THICKENS a material wall too thin to facet (owner 2026-12-04): its delivered part is flagged for review
#: (`result.WALL_THICKENED`); past the same-part limits the verifier decides
THICKENING_OPS = frozenset({"thicken_wall"})
#: the ops after which a close pair TOUCHES (a fill, or a shared face): the close_faces predictor does not judge them
JOINING_OPS = CLOSING_OPS | {"conformalise", "fuse"}
#: the glue's fuzzy value is this x the measured gap (= conformal.FUZZY_MARGIN), capped at the slip size
GLUE_MARGIN = 1.1
#: a closure may move a boundary at most this times the measured gap: fill_gap's slab reaches half a gap past the
#: patch on its far side (= ops.gap_close.REACH_SHARE), so its new boundary can lie 1.5 gaps from the old surface,
#: plus the sampling's slack (measured on f3878a48db8c's 0.016 mm slot: 1.5 x gap, declined at 1.1 x)
MOVE_MARGIN = 1.6
#: = diagnose.MIN_CIRCLE_SEGMENTS (gmsh's Mesh.MinimumCirclePoints)
MIN_CIRCLE_SEGMENTS = 7
CONTACT_MM = 1e-7

#: the cause kinds' parts
WALL, UNSURE, GAP_ONE, GAP_TWO = "wall", "unsure", "gap_one", "gap_two"


def slip_mm(diagonal_mm: float | None) -> float:
    """The slip size: `limits.coincidence_tolerance` (the one definition), its absolute cap with no diagonal."""
    return limits.coincidence_tolerance(float(diagonal_mm)) if diagonal_mm else limits.COINCIDENCE_ABS_MM


def move_limit_mm(gap_mm: float) -> float:
    """How far a closure of a `gap_mm` gap may move a boundary: the gap and a margin, never less than contact."""
    return max(MOVE_MARGIN * float(gap_mm), float(gap_mm) + CONTACT_MM)


def glue_limit_mm(diagonal_mm: float | None) -> float:
    """The largest gap the glue (`conformalise`, fuzzy) closes: the slip size. A fuzzy value of millimetres snaps every
    feature within it."""
    return slip_mm(diagonal_mm)


def glue_params(cause: dict, diagonal_mm: float | None) -> dict | None:
    """`conformalise`'s parameters to glue a close pair's two bodies, or None when the pair is not two bodies a slip
    apart (a fuzzy value of millimetres would snap every feature within it; a larger gap is filled)."""
    gap = cause.get("gap_mm")
    if gap is None or float(gap) <= CONTACT_MM or _bodies(cause) != 2:
        return None
    slip = glue_limit_mm(diagonal_mm)
    if float(gap) > slip:
        return None
    return {"mode": "fragment", "fuzzy_mm": min(slip, max(GLUE_MARGIN * float(gap), float(gap) + CONTACT_MM))}


def clearance_mm(cause: dict, h_mm: float | None) -> float | None:
    """The clearance `open_gap` opens a close pair to: the facet sag of both faces at the element size `h_mm` (what a
    mesher's chords can bridge) times `limits.OPEN_GAP_SAG_MARGIN`, and at least `limits.OPEN_GAP_MIN_GAPS` x the
    measured gap (a flat pair has no sag: its gap is widened by that share). None without a measured gap."""
    gap = cause.get("gap_mm")
    if gap is None or float(gap) <= CONTACT_MM:
        return None
    h = float(h_mm or cause.get("h_mm") or 0.0)
    sag = 0.0
    for r in _radii(cause):
        if h > 0:
            n = max(MIN_CIRCLE_SEGMENTS, math.ceil(2 * math.pi * r / h))
            sag += r * (1.0 - math.cos(math.pi / n))
    return max(limits.OPEN_GAP_MIN_GAPS * float(gap), limits.OPEN_GAP_SAG_MARGIN * sag)


def open_params(cause: dict, h_mm: float | None) -> dict | None:
    """`open_gap`'s parameters for a close pair: the clearance, and the most the cut may move a boundary (the
    clearance less the gap, with the closure's own margin). None when nothing was measured to size it."""
    clearance = clearance_mm(cause, h_mm)
    if clearance is None:
        return None
    return {"clearance_mm": clearance, "max_mm": move_limit_mm(clearance - float(cause["gap_mm"]))}


def thicken_params(cause: dict, h_mm: float | None) -> dict:
    """`thicken_wall`'s parameters for a wall pair: the thickness its facets cannot cross - the clearance an opening
    would need (`clearance_mm`), and at least `limits.THICKEN_WALL_MIN_GAPS` x the measured wall (a flat or
    free-form wall has no circle sag to size it) - and the most the boundary may move (the thickening, with the
    closure's margin). Raises ValueError without a measured wall."""
    gap = cause.get("gap_mm")
    if gap is None or float(gap) <= CONTACT_MM:
        raise ValueError("no measured wall thickness")
    thickness = max(clearance_mm(cause, h_mm) or 0.0, limits.THICKEN_WALL_MIN_GAPS * float(gap))
    return {"thickness_mm": thickness, "max_mm": move_limit_mm(thickness - float(gap))}


def _radii(p: dict) -> list[float]:
    return [float(r) for r in (p.get("radius_a_mm"), p.get("radius_b_mm"), p.get("radius_mm")) if r]


def sag_bridges(p: dict, h_mm: float) -> bool:
    """Can the facets of the pair's curved faces at element size `h_mm` sag across its gap (each face's chord sag at
    the segments a mesher puts round its circle, summed)? A flat pair has no sag: False."""
    gap = p.get("gap_mm")
    if gap is None or h_mm <= 0:
        return False
    sag = 0.0
    for r in _radii(p):
        n = max(MIN_CIRCLE_SEGMENTS, math.ceil(2 * math.pi * r / h_mm))
        sag += r * (1.0 - math.cos(math.pi / n))
    return sag >= float(gap)


def _bodies(p: dict) -> int:
    a, b = p.get("body_a") or p.get("solid_a"), p.get("body_b") or p.get("solid_b")
    return 1 if a is not None and a == b else 2


def kind_of(p: dict, *, h_mm: float, diagonal_mm: float | None, coaxial: bool) -> str | None:
    """The close_faces cause kind for the defect's best pair: `wall[_coaxial]` (one body, material between),
    `unsure[_coaxial]` (one body, nothing measured between) or `gap_one|gap_two[_coaxial][_slip][_sag]`. None for a
    pair at contact (no gap to close)."""
    gap = p.get("gap_mm")
    if gap is None or float(gap) <= CONTACT_MM:
        return None
    one = _bodies(p) == 1
    if one and p.get("between") == "material":
        return WALL + ("_coaxial" if coaxial else "")
    if one and p.get("between") is None:
        return UNSURE + ("_coaxial" if coaxial else "")
    kind = GAP_ONE if one else GAP_TWO
    if coaxial:
        kind += "_coaxial"
    if not one and float(gap) <= glue_limit_mm(diagonal_mm):
        kind += "_slip"
    if sag_bridges(p, h_mm):
        kind += "_sag"
    return kind


def _row(kind: str) -> tuple[tuple[str, ...], ...]:
    if kind.startswith(WALL):
        # valid geometry: the check sizes it; the splits and defeature stay (never tweak - one body - nor a closure)
        # ... and, owner 2026-12-04, the wall grown to a thickness its facets cannot cross (reviewed; the splits
        # move nothing, so they lead and the least change still wins)
        if kind.endswith("_coaxial"):
            return (("split_aligned",), ("split_by_proximity",), ("split_angle",), ("thicken_wall",), ("defeature",))
        return (("split_by_proximity",), ("split_angle",), ("split_aligned",), ("thicken_wall",), ("defeature",))
    if kind.startswith(UNSURE):
        # air or material: the fill (it declines a wall itself), then the wall's row
        return (("fill_gap",), *_row(WALL + kind.removeprefix(UNSURE)))
    two, coaxial = kind.startswith(GAP_TWO), "_coaxial" in kind
    row: list[tuple[str, ...]] = []
    if "_sag" in kind:
        # the facets can bridge the gap: the splits (no surface moves) lead, the closures follow
        row += [("split_aligned",), ("split_by_proximity",)] if coaxial else [("split_by_proximity",), ("split_angle",)]
    slip = two and "_slip" in kind
    if slip:
        row.append(("conformalise",))
    # CONTACT REPAIR (2026-11-30): the three answers to a contact the meshers' facets bridge, all in the tournament
    # (least change wins, a change over 0.1 mm goes to review). (a) Make it conformal: the fill closes the gap onto
    # the partner and fragments the pair so the face is SHARED (two bodies stay two). (b) Open a clearance the
    # facets cannot bridge (`open_gap`). (c) Fuse the two bodies, last resort, after the fill (the body count
    # changes: `result.BODIES_MERGED` sends it to review).
    row.append(("fill_gap",))
    if slip and not coaxial:
        # a whole-body move, a slip at most (its schema's bound, which search_ai's proposer sees too); a larger
        # two-body gap is filled, which moves only the gap's own region
        row.append(("tweak",))
    row.append(("open_gap",))
    if two:
        row.append(("fill_gap", "fuse"))
    else:
        row.append(("defeature",))    # one body: removing the feature that makes the gap closes it too
    # the tournament's cap (tournament.MAX_ENTRANTS): on a slip-apart non-coaxial pair the glue, the fill and the
    # tweak already close it, and the fuse is the entrant left out
    return tuple(row[:6])


def _kinds() -> list[str]:
    out = [WALL, f"{WALL}_coaxial", UNSURE, f"{UNSURE}_coaxial"]
    for base in (GAP_ONE, GAP_TWO):
        for coax in ("", "_coaxial"):
            for slip in (("", "_slip") if base == GAP_TWO else ("",)):
                for sag in ("", "_sag"):
                    out.append(base + coax + slip + sag)
    return out


#: every cause kind's row (`loop.CLASS_REPAIRS` registers them as `close_faces:<kind>`); the first is the rule seed
ROWS: dict[str, tuple[tuple[str, ...], ...]] = {k: _row(k) for k in _kinds()}


def _ops(history: Any) -> set[str]:
    return {str(h.get("op") if isinstance(h, dict) else getattr(h, "op", None)) for h in history or ()}


def closed_any(history: Any) -> bool:
    """Did a gap closure (`CLOSING_OPS`) make the state this history leads to? Entries are history records
    (dicts or objects with an `op`)."""
    return bool(_ops(history) & CLOSING_OPS)


def opened_any(history: Any) -> bool:
    """Did a contact opening (`OPENING_OPS`) make the state this history leads to?"""
    return bool(_ops(history) & OPENING_OPS)


def thickened_any(history: Any) -> bool:
    """Did a wall thickening (`THICKENING_OPS`) make the state this history leads to?"""
    return bool(_ops(history) & THICKENING_OPS)
