# Responsibility: Turn a measured coolant surface into the Plan the body-fitted chain is built from - the axes, the fine box, the depth bands and the along pitch.
# Owns: which axis is across, which is depth and which is along, read off the part; the commensurate domain; and the two-pass sizing that makes the domain divide onto the cell.
# Boundaries: it composes a plan and refuses one. It renders no dict (engines/bodyfit/dicts.py), runs no stage (native.py) and measures no delivered mesh (measure.py).
"""Where every number in a body-fitted plan comes from, and the two it used to be told.

THIS MODULE EXISTS BECAUSE THE PLAN WAS HAND-MEASURED. `plan.plan_for_passages` takes
`across_axis`, `depth_axis`, `across_passage_m`, `depth_m`, `along_pitch_m` and `depth_planes`, and
on every run of this route so far those came off a command line a person had typed after reading
the part themselves. That is a route, not a product: a customer who uploads a plate with its
channels running the other way gets a mesh sized across the length of the channel.

HOW EACH ONE IS READ, and why it is that measurement and not another.

  THE DEPTH AXIS is the axis the fine field is THINNEST on. A cold plate's channel layer is the
  one dimension the part cannot grow in - the Corintis fin field is 1.4998 mm through against
  57.7 mm and 25 mm the other two ways - and it is the axis the chip interface, the channel floor
  and the channel ceiling are all planes of. Read off the fine field's own box, not the whole
  coolant's: the plenums above the fins are 24 times taller than the thing being meshed.

  THE ACROSS AXIS is whichever of the remaining two the part has MORE WALLS NORMAL TO. A channel
  is bounded by a wall every pitch along its narrow direction and by almost nothing along its
  length, and the gap between those two counts is not close: measured on the real coolant surface
  in its own fin band, 1,184 planes normal to x against 12 normal to z. The modal spacing of those
  planes is then checked against the narrowest passage the extraction measured, and a part whose
  two numbers disagree is REFUSED with both of them rather than meshed across its length.

  THE ALONG PITCH is the remaining axis's own fitted lattice, when it has one
  (`measure.surface_lattice`). On the plate that is 100.000001 um at a 2.9 nm residual, and the
  mesh that was sized from the channel WIDTH instead got 100.603622 um - a beat of +0.603622 um
  per 100 um that walks half a cell in 8.33 mm and puts a worst wall face 49.698342 um out. When
  the axis has no lattice the plan falls back to `plan.ALONG_CELLS_PER_WIDTH`, and the fallback is
  recorded as a fact rather than left to look like a measurement.

  THE DEPTH PLANES are the depth axis's own plane set over the WHOLE coolant, kept where a plane
  carries real area. `dicts.block_mesh` writes one block per band between them, which is what
  keeps a coarse axis landing on a geometric plane: a single block that left the coolant floor
  88.5 NANOMETRES off still cost 3.1 um of wall error, because the snap drags the misalignment
  sideways into the sidewall faces rather than keeping it on the axis that was off.

  THE DOMAIN is the part's own box made COMMENSURATE with the background cell
  (`plan.commensurate_domain`), and it takes two passes because the two depend on each other: the
  axes are sized from the passage, the domain is then grown onto those axes' background cells,
  and the plan is composed again on the moved domain so every number it reports is the number the
  mesh will be built with. Commensurability sets the width BIAS and the part sets the spread.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from meshpipeline.engines.bodyfit import plan as PL

logger = logging.getLogger(__name__)

#: How far the modal plane spacing on the across axis may sit from the narrowest passage the
#: extraction measured before the two are treated as different facts about different axes.
#:
#: WHY 0.35 AND NOT TIGHTER. The two quantities are not the same measurement: `narrowest_m` is the
#: smallest inscribed width anywhere in the coolant (`cad/fluid_volume`), and this is the modal gap
#: between consecutive wall planes on one axis inside the fine band. On the real plate they are
#: 100.4 um and 100.63 um, 0.2% apart. On a part whose channels alternate wide and narrow, or whose
#: fin is thicker than its channel, the modal gap is the FIN and the narrowest is the CHANNEL, and
#: those can differ by a third without either being wrong. Wider than this and the two are not
#: describing one axis at all, which is the case worth refusing.
SPACING_AGREEMENT = 0.35

#: The least area share of an axis a depth plane must carry to become a block boundary. A band
#: boundary costs a whole row of cells across the domain, so a plane that is a chamfer's worth of
#: triangles is not worth one. Measured on the plate: the coolant floor, its ceiling and the chip
#: interface each carry over a tenth of the y-normal area; the next candidate down carries 0.4%.
DEPTH_PLANE_AREA_SHARE = 0.02

#: How close two depth planes may be before they are one. Shares `measure.CLUSTER_TOL_M`'s value
#: and its reasoning; named here because a block band thinner than this is not a band.
DEPTH_PLANE_MERGE_M = 2.0e-6

#: The name every composed domain box carries, so a log line names the same thing twice over.
DOMAIN_NAME = "domain"
FINE_NAME = "fine"


class GeometryUnreadable(RuntimeError):
    """The part's own geometry does not say what this route needs to know.

    Raised rather than returned, and never swallowed into a default: every alternative here is a
    plan sized across the wrong axis, which builds for hours and delivers a mesh of a part nobody
    sent. See `SPACING_AGREEMENT` for the one case that is a disagreement rather than an absence.
    """


@dataclass(frozen=True)
class Composed:
    """A plan, and every measurement that chose a number in it."""

    plan: PL.Plan
    across_axis: int
    depth_axis: int
    along_axis: int
    across_passage_m: float
    depth_m: float
    along_pitch_m: float | None
    depth_planes: tuple[float, ...]
    facts: dict
    #: THE BOX THE PLAN WAS SIZED FROM, as measured off the CAD by `fine_field` - the fine scale's
    #: own box on a part with two scales, the whole coolant on a part with one. Carried separately
    #: from `plan.fine` because the two are not the same thing on a castellated plan, where
    #: `plan_castellated` sets `fine = domain` and a coverage reading off it compares the domain
    #: with itself. `preflight.check_plan` refuses a domain that is not on THIS box, so it has to
    #: survive the choice of recipe.
    fine_field: PL.Box = None  # type: ignore[assignment]

    @property
    def axis_names(self) -> tuple[str, str, str]:
        n = ("x", "y", "z")
        return n[self.across_axis], n[self.depth_axis], n[self.along_axis]


def fine_field(rec: dict, fluid_stl) -> tuple[PL.Box, float, dict]:
    """The box the fine cell has to cover, the passage width across it, and how both were read.

    A part with TWO SCALES has its thin side measured and written out already
    (`cad/scales.scales_of_field`), and that box is the one to refine: the Corintis plate's slots
    are 35.9% of the wetted area inside 6.0% of the volume, and banding all 60,526 mm2 of it at a
    slot-sized cell prices about three billion cells. A part with ONE scale refines the whole
    coolant, which is what every other part in the corpus is.
    """
    scales = rec.get("scales") if isinstance(rec, dict) else None
    fine = (scales or {}).get("fine") if isinstance(scales, dict) else None
    if isinstance(fine, dict) and fine.get("lo") and fine.get("hi") and fine.get("width_m"):
        lo = tuple(float(v) for v in fine["lo"])
        hi = tuple(float(v) for v in fine["hi"])
        return (PL.Box(FINE_NAME, lo, hi), float(fine["width_m"]),
                {"fine_from": "the part's own measured thin scale (cad/scales)",
                 "fine_width_m": float(fine["width_m"]),
                 "broad_width_m": float((scales.get("broad") or {}).get("width_m") or 0.0) or None,
                 "fine_share_of_block": (scales.get("fine") or {}).get("share_of_block")})
    from meshpipeline.engines.bodyfit.measure import surface_bounds

    lo, hi = surface_bounds(fluid_stl)
    narrowest = float(rec.get("narrowest_m") or 0.0)
    if narrowest <= 0:
        raise GeometryUnreadable(
            "the coolant extraction did not measure a narrowest passage, so there is no width to "
            "size a cell across. Without it this route cannot choose a cell at all")
    return (PL.Box(FINE_NAME, lo, hi), narrowest,
            {"fine_from": "the whole coolant - this part has one scale of passage",
             "fine_width_m": narrowest})


def _axis_planes(fluid_stl, axis: int, *, band, depth_axis: int) -> dict:
    from meshpipeline.engines.bodyfit.measure import surface_lattice

    return surface_lattice(fluid_stl, axis, band=band, depth_axis=depth_axis, scan=False)


def _modal_gap(planes) -> float | None:
    """The most common gap between consecutive planes, to the clustering tolerance."""
    pos = sorted(float(p) for p, _w in planes)
    gaps = [b - a for a, b in zip(pos, pos[1:]) if b - a > DEPTH_PLANE_MERGE_M]
    if not gaps:
        return None
    best, most = None, 0
    for g in gaps:
        n = sum(1 for h in gaps if abs(h - g) <= max(DEPTH_PLANE_MERGE_M, 0.02 * g))
        if n > most:
            best, most = g, n
    return best


def choose_axes(fluid_stl, fine: PL.Box, across_passage_m: float) -> tuple[int, int, int, dict]:
    """Which axis is across the passage, which is through it, and which runs along it."""
    ext = fine.extent()
    depth_axis = min(range(3), key=lambda i: ext[i])
    band = (fine.lo[depth_axis], fine.hi[depth_axis])
    others = [i for i in range(3) if i != depth_axis]
    rows = {i: _axis_planes(fluid_stl, i, band=band, depth_axis=depth_axis) for i in others}
    counts = {i: int(rows[i].get("n_planes") or 0) for i in others}
    across_axis = max(others, key=lambda i: counts[i])
    along_axis = next(i for i in others if i != across_axis)
    names = ("x", "y", "z")
    facts = {
        "depth_axis_from": (f"the fine field is thinnest on {names[depth_axis]} at "
                            f"{ext[depth_axis] * 1e6:.1f} um against "
                            f"{', '.join(f'{names[i]} {ext[i] * 1e6:.1f} um' for i in others)}"),
        "plane_counts": {names[i]: counts[i] for i in others},
        "axis_area_share": {names[i]: rows[i].get("axis_area_share") for i in others},
        "band_m": [float(band[0]), float(band[1])],
    }
    if counts[across_axis] == counts[along_axis]:
        raise GeometryUnreadable(
            f"the coolant has the same number of wall planes normal to {names[across_axis]} and "
            f"{names[along_axis]} ({counts[across_axis]} each, measured in the fine band "
            f"{band[0] * 1e3:.4f} to {band[1] * 1e3:.4f} mm), so nothing in the part says which "
            f"way its passages run. A plan sized across the length of a channel builds for hours "
            f"and delivers a mesh of a part nobody sent, so this is refused rather than guessed")
    gap = _modal_gap(rows[across_axis].get("planes") or [])
    facts["across_modal_gap_m"] = gap
    if gap is None:
        raise GeometryUnreadable(
            f"axis {names[across_axis]} has {counts[across_axis]} wall plane(s) and no gap between "
            f"them wider than the {DEPTH_PLANE_MERGE_M * 1e6:.1f} um they are clustered at, so "
            f"there is no measured spacing to check the narrowest passage against")
    off = abs(gap - across_passage_m) / across_passage_m
    facts["across_agreement"] = round(off, 6)
    if off > SPACING_AGREEMENT:
        raise GeometryUnreadable(
            f"the narrowest passage measures {across_passage_m * 1e6:.4f} um but the walls normal "
            f"to {names[across_axis]} - the axis this part has most walls normal to "
            f"({counts[across_axis]} of them) - sit {gap * 1e6:.4f} um apart, which is "
            f"{off * 100:.1f}% away. Those are not two readings of one axis, so this route cannot "
            f"tell which direction to put its cells across")
    return across_axis, depth_axis, along_axis, facts


def along_pitch(fluid_stl, along_axis: int, *, fine: PL.Box, depth_axis: int,
                domain: PL.Box | None = None) -> tuple[float | None, dict]:
    """The part's own feature pitch along the passage, or None with the reason it has none."""
    band = (fine.lo[depth_axis], fine.hi[depth_axis])
    cull = None
    if domain is not None:
        cull = (tuple(domain.lo), tuple(domain.hi))
    row = _axis_planes_culled(fluid_stl, along_axis, band=band, depth_axis=depth_axis,
                              cull_box=cull)
    pitch = row.get("pitch_m")
    facts = {"along_planes": row.get("n_planes"), "along_pitch_m": pitch,
             "along_residual_m": row.get("residual_m"),
             "along_area_share": row.get("area_share"),
             "along_why": row.get("why") or ""}
    if pitch is None:
        logger.info("bodyfit: the along axis has no lattice to land on (%s) - the plan falls back "
                    "to %s cell(s) per passage width", row.get("why") or "no reason given",
                    PL.ALONG_CELLS_PER_WIDTH)
        return None, facts
    return float(pitch), facts


def _axis_planes_culled(fluid_stl, axis: int, *, band, depth_axis: int, cull_box) -> dict:
    from meshpipeline.engines.bodyfit.measure import surface_lattice

    return surface_lattice(fluid_stl, axis, band=band, depth_axis=depth_axis,
                           cull_box=cull_box, scan=False)


def depth_planes(fluid_stl, *, depth_axis: int, domain: PL.Box,
                 share: float = DEPTH_PLANE_AREA_SHARE) -> tuple[tuple[float, ...], dict]:
    """The depth axis's own planes worth a block band, inside the domain, lowest first."""
    row = _axis_planes(fluid_stl, depth_axis, band=None, depth_axis=depth_axis)
    planes = [(float(p), float(w)) for p, w in (row.get("planes") or [])]
    total = sum(w for _p, w in planes) or 1.0
    lo, hi = domain.lo[depth_axis], domain.hi[depth_axis]
    kept: list[float] = []
    for p, w in sorted(planes):
        if w / total < share:
            continue
        if not lo + DEPTH_PLANE_MERGE_M < p < hi - DEPTH_PLANE_MERGE_M:
            # a plane ON a domain face is already a block face; one outside it cannot be one
            continue
        if kept and p - kept[-1] <= DEPTH_PLANE_MERGE_M:
            continue
        kept.append(p)
    facts = {"depth_plane_candidates": len(planes),
             "depth_planes_kept": len(kept),
             "depth_plane_share_floor": share,
             "depth_plane_m": [round(p, 12) for p in kept]}
    return tuple(kept), facts


def part_box(rec: dict, fallback: tuple | None = None) -> PL.Box:
    """The part's own bounding box in metres: the extraction's domain record, else the skin."""
    dom = (rec or {}).get("domain") if isinstance(rec, dict) else None
    for src in (dom, rec):
        if isinstance(src, dict) and src.get("bbox_min_m") and src.get("bbox_max_m"):
            return PL.Box(DOMAIN_NAME, tuple(float(v) for v in src["bbox_min_m"]),
                          tuple(float(v) for v in src["bbox_max_m"]))
    if fallback:
        lo, hi = fallback
        return PL.Box(DOMAIN_NAME, tuple(float(v) for v in lo), tuple(float(v) for v in hi))
    raise GeometryUnreadable(
        "neither the coolant extraction nor the staged skin gave a bounding box for the part, so "
        "there is no domain to mesh inside")


def compose(rec: dict, fluid_stl, *, cells_across: int = PL.TARGET_CELLS_ACROSS,
            depth_cells: int = PL.DEPTH_CELLS, skin_bounds: tuple | None = None,
            surface_levels: int = 0, baffled: bool = False,
            extra: tuple = ()) -> Composed:
    """The plan this part earns, with every number in it read off the part.

    TWO PASSES, and the second is not a refinement of the first - it is the only one whose numbers
    the mesh will be built with. `commensurate_domain` moves the domain onto the background cell,
    and the background cell is chosen by the axes, so the domain cannot be made commensurate until
    the axes exist and the axes cannot be reported until the domain is final. The first plan is
    therefore a sizing pass whose only output is `plan.axes`; the second is the plan.

    `surface_levels > 0` BUILDS A CASTELLATED PLAN AND IT USED TO RAISE. Handing a level to
    `plan_for_passages` asks for snappy's castellation AND a `refineMesh` ladder on the same mesh,
    which `Plan.__post_init__` refuses outright ("castellation and the ladder cannot both run"), so
    the one argument that was supposed to reach the body-fitted recipe could not be used at all:
    every value above 0 was a ValueError and 0 was a staircase. The levels now route to
    `plan.plan_castellated` instead, whose background is the WALL CELL times `2 ** levels` so that
    hexRef8's isotropic level lands on this part's anisotropic target - measured on the real
    customer surface at 13.0000 cells across the 98.2422 um passage with no ladder at all.

    THE WALL CELL IS THE LADDER'S OWN ASKED CELL, per axis, not a new number. `plan_for_passages`
    reads it off the part (passage / cells_across, depth / depth_cells, the fitted along pitch) and
    it does not depend on the domain, so the castellated plan targets exactly the resolution the
    shipped recipe targets and differs only in HOW it gets there. The sizing pass is therefore run
    on the recipe that will be built, because the commensurate domain has to land on the background
    that will be used: the ladder's background is `wall * 2 ** halvings` and a castellated one is
    `wall * 2 ** levels`, and on the plate's depth axis those differ by 16x.

    AND IT IS PRICED BY WETTED AREA. `Plan.castellated_cells` needs
    `measure.wetted_area_by_band`'s rows or it prices a castellated plan at its background alone -
    on the real plate at level 4, the 601,216-cell block stack it is without the area against the
    345,840,914 the area gives (`plan.CASTELLATED_PLATE_PRICE`, which is the one table this tree
    quotes and which is derived through THIS function). THAT FIGURE IS ARITHMETIC, not a
    measurement: a wetted area measured off
    the customer's surface times a shell factor measured on four window meshes, with nothing at
    plate scale ever built (the "measured 205 million" that stood here is not reachable from this
    code at any level). The area is read here, off the same surface the axes were read off, because
    this is the only pass that has the CAD.

    THE FIGURES THAT USED TO STAND HERE CAME OFF THE SIZING PASS, which is the wrong domain: the
    "515,328-cell background" matches no level of either pass, and the sizing pass on the raw
    non-commensurate domain prices level 4 at 257,664 cells where the plan that gets built is
    345,840,914. Everything quoted anywhere now comes from `CASTELLATED_PLATE_PRICE`.

    AND THE DEPTH AXIS IS WHY `castellated_cells` HAD TO BE FIXED PER AXIS. `choose_axes` above
    takes `depth_axis` from the fine field's thinnest extent, so it is the CAD's choice; the pricer
    used to assume it was y.
    """
    fluid_stl = Path(fluid_stl)
    fine, across_passage_m, facts = fine_field(rec, fluid_stl)
    across_axis, depth_axis, along_axis, axis_facts = choose_axes(fluid_stl, fine,
                                                                  across_passage_m)
    facts.update(axis_facts)
    depth_m = fine.extent()[depth_axis]
    raw_domain = part_box(rec, skin_bounds)
    pitch, pitch_facts = along_pitch(fluid_stl, along_axis, fine=fine, depth_axis=depth_axis,
                                     domain=raw_domain)
    facts.update(pitch_facts)
    levels = int(surface_levels or 0)
    # TWO MECHANISMS, ONE AT A TIME, and the refusal is here because this is where the choice is
    # made. `Plan.__post_init__` refuses the pair as well - castellation builds the interface
    # faceZone itself as it cuts, so a zone filled beforehand is one hexRef8 renumbers - but a
    # caller that asked for both deserves to be told before a two-pass CAD read.
    if levels > 0 and baffled:
        raise ValueError(
            f"compose was asked for surface level {levels} AND the pre-snap faceZone. Each one "
            f"body-fits this part on its own: the baffles on the ladder's own lattice at no extra "
            f"cells, castellation at 4.151x the cells and no ladder. Ask for one")

    def _ladder(domain: PL.Box, planes: tuple[float, ...]) -> PL.Plan:
        return PL.plan_for_passages(
            domain, fine, across_passage_m, depth_m,
            across_axis=across_axis, depth_axis=depth_axis,
            cells_across=cells_across, depth_cells=depth_cells,
            along_pitch_m=pitch, extra=tuple(extra), baffled=bool(baffled),
            depth_planes=planes)

    #: The cell the ladder ASKS FOR, per axis - domain-independent, read off the part.
    wall_cell_m = _ladder(raw_domain, ()).target_m

    def _plan(domain: PL.Box, planes: tuple[float, ...],
              area: tuple = ()) -> PL.Plan:
        if levels <= 0:
            return _ladder(domain, planes)
        return PL.plan_castellated(
            domain, wall_cell_m=wall_cell_m, levels=levels,
            across_axis=across_axis, depth_axis=depth_axis,
            wetted_area_by_band_m2=area, depth_planes=planes)

    sizing = _plan(raw_domain, ())
    domain = PL.commensurate_domain(raw_domain, sizing.axes)
    planes, plane_facts = depth_planes(fluid_stl, depth_axis=depth_axis, domain=domain)
    facts.update(plane_facts)
    facts["domain_grown_m"] = [round(domain.hi[i] - raw_domain.hi[i], 12) for i in range(3)]
    facts["domain_lo_m"] = [round(v, 12) for v in domain.lo]
    facts["domain_hi_m"] = [round(v, 12) for v in domain.hi]
    plan = _plan(domain, planes)
    if levels > 0:
        # THE PRICE, which no box in `plan` can see - see `Plan.castellated_cells`. The bands come
        # off the plan that was just built, so the area is resolved onto the depth cell each band
        # actually gets (62.5 to 792.6 um at level 4 on the real plate) and not onto one average.
        from meshpipeline.engines.bodyfit.measure import _stl_triangles, wetted_area_by_band

        area = wetted_area_by_band(_stl_triangles(fluid_stl), domain_lo=domain.lo,
                                   domain_hi=domain.hi, bands=plan.bands(),
                                   depth_axis=depth_axis)
        plan = _plan(domain, planes, area)
        facts["surface_levels"] = levels
        facts["wall_cell_m"] = [round(v, 12) for v in plan.wall_cell_m]
        facts["castellated_cells"] = plan.castellated_cells()
        facts["wetted_area_rows"] = len(area)
    # WHERE THE DOMAIN SITS RELATIVE TO WHAT IT IS MESHING, read on every run - see `Plan.coverage`
    # and `plan.window_inside`. Read against the MEASURED fine field as well as the plan's own
    # boxes, because those two differ on a castellated plan and only the first can be refused on:
    # `preflight.check_plan` takes `fine_field` below and `plan.refuse_for_domain_placement`.
    facts["coverage"] = plan.coverage()
    facts["coverage_fine_field"] = {
        "window_inside": {k: round(v, 6) for k, v in PL.window_inside(
            plan.domain, {FINE_NAME: (fine.lo, fine.hi)}).items()},
        "surface_held": {k: round(v, 6) for k, v in PL.surface_held(
            plan.domain, {FINE_NAME: (fine.lo, fine.hi)}).items()}}
    facts["cells"] = plan.total_cells()
    facts["delivered_cell_m"] = [round(v, 12) for v in plan.delivered_m]
    facts["background_cell_m"] = [round(v, 12) for v in plan.background_m]
    facts["divisions"] = list(plan.divisions())
    facts["cells_across"] = round(plan.cells_across(across_passage_m), 4)
    return Composed(plan=plan, across_axis=across_axis, depth_axis=depth_axis,
                    along_axis=along_axis, across_passage_m=across_passage_m, depth_m=depth_m,
                    along_pitch_m=pitch, depth_planes=planes, facts=facts, fine_field=fine)


__all__ = ["Composed", "GeometryUnreadable", "choose_axes", "compose", "depth_planes",
           "fine_field", "part_box"]
