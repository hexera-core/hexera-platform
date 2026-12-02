# Responsibility: Decide whether a body-fitted mesh may be delivered - body-fitted walls, the across-channel count, and a conformal interface.
# Owns: the four gate decisions and the bars they use, each bar carrying the measurement that set it.
# Boundaries: decisions only. Measuring is engines/bodyfit/measure.py; sizing and its refusals are plan.py.
"""Four gates, the fifth one that was proposed and is refuted, and the three ways a gate lies.

THE GATE THAT DOES NOT WORK, stated first so nobody builds it again. "How much of the wall area
points along an axis" is inverted on this part:

    delivered cut-cell wall, fin band   100.0000%   within half a degree of an axis
    the CAD itself, same band            90.1651%

So a perfect body-fitted mesh scores about 90 and a pure staircase scores 100. The metric would
PASS the mesh it exists to reject, and it has 9.8 points of range on a 100-point scale. The
published 92.84% figure reproduces on no sidecar and nothing in the repo computes it.

WHAT WORKS IS POSITION. A cut-cell mesh can only put a wall on a lattice line, so it quantises the
wall and splits one channel population into several. On the delivered mesh, measured over 619 gaps
in the fin field: 92.57% at 100.6 um, 5.17% at 125.8 and 2.26% at 75.4, which is one 25.16 um cell
either side of nominal, where the CAD is unimodal at CV 0.89%. Slot flow goes as width cubed, so
two channels the CAD made identical came out 4.64x apart in conductance.

(The 88.014 / 110.017 / 132.021 um triple this file used to quote is the BEFORE column of a fix the
repo already recorded: that mesh was built at 22.0035 um and the delivered one is 25.1578 um. It is
not the delivered distribution and must not be quoted as one.)

AND THE ANGLE GATE IS KEPT, re-pointed at the CAD. It catches the one thing position alone can
miss: a mesh that gets the axis-parallel walls right and flattens the angled segments. 9.83% of
this band's wall area sits at 22 to 26 degrees, so the test is "did the mesh keep the angled wall
the CAD has HERE", with N/A when the CAD here has none. On the reference window the CAD is 0.0000%
off-axis and the gate correctly declines to judge.

ITS PUBLISHED PROOF WAS TWO DIFFERENT WINDOWS, which is the correction that matters here. The pair
"on an angled window the CAD is 12.51% and the mesh measured 97.71%" put a measurement of the WHOLE
fin band (12.51%, where most of the wall is axis-parallel) next to a measurement of the WINDOW
(97.71%), and called the ratio 781% retention - which the gate then PASSED, because it had a floor
and no ceiling. Re-measured with one instrument inside one box (`bf/ang_aniso`, patch `coolant`,
1,542 faces against 34 CAD triangles):

    axis tolerance   mesh off-axis   CAD off-axis   kept
       0.5 deg          91.44%          78.08%      117.1%
       1.0 deg          89.31%          78.08%      114.4%
       5.0 deg          85.71%          76.47%      112.1%
      10.0 deg          84.15%          76.47%      110.0%
      15.0 deg          78.57%          75.52%      104.0%

So the snap IS following the angled wall - 110% at the tolerance this gate uses - and the finding
is stable across every tolerance from half a degree to fifteen. The tolerance is a second-order
effect; the first-order error was the window. Both shares now come from `measure.offaxis_share`
with the tolerance recorded in the verdict, and the ratio is bounded above as well as below.

THE THREE WAYS A GATE HERE LIED, all measured, all now closed:

  1. IT PASSED ON A NUMBER THAT WAS NOT A NUMBER. `awm > BAR` is False for NaN, so one non-finite
     distance anywhere in the array turned a mesh that fails by 16.8 um into a PASS. A gate that
     cannot read its input refuses it.
  2. IT COUNTED CELLS WITHOUT READING A CELL. The across arm divided a measured width by a cell
     size the PLAN chose, so "13.00 cells across" was a width check wearing a cell-count name and
     could only ever answer 13. It now takes the pitch measured off the mesh's own points.
  3. IT REPORTED N/A AND WAS READ AS A PASS. `judge` returned True for a roster of nothing but
     N/A, and for an empty roster, and the CLI printed ROSTER PASS and exited 0. A mesh so wrong
     that every gate declined to judge it scored the same as a good one.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

#: The wall must sit within this of the CAD, AREA-WEIGHTED, and at the 99th percentile. Area, not
#: the raw maximum: what a conjugate case feels is the wetted area and the hydraulic diameter and
#: both are area integrals, and gating on the max would have failed a mesh whose wall sits on the
#: CAD to a few nanometres over a handful of slivers.
POSITION_BAR_M = 1.0e-6

#: AND THE TAIL IS GATED TOO, which the area-weighted mean and the p99 between them do not do.
#: Measured: a mesh with 1.9% of its wall area sitting 50 um off the CAD passed both, because 1.9%
#: of the area moves the mean by under a micron and the p99 sits below the 98th percentile of a
#: distribution with a 2% tail. Real 46 um faces hid inside a passing mesh. So no more than
#: `POSITION_TAIL_SHARE` of the area may sit beyond `POSITION_TAIL_BAR_M`.
POSITION_TAIL_BAR_M = 5.0e-6
POSITION_TAIL_SHARE = 0.001

#: The channel width distribution must be this tight. The CAD's own tessellation measures 0.89%, so
#: twice that leaves room for the snap without admitting a second population.
WIDTH_CV_BAR = 0.02

#: A width distribution with more than this many populations is quantised, whatever its CV.
MAX_WIDTH_MODES = 1

#: The customer's range, and the product's own `passage.PASSAGE_CELLS_ACROSS` of 13 sits inside it.
ACROSS_FLOOR = 12
ACROSS_CEILING = 15

#: How much the measured count may miss the range by before it is a miss, RELATIVE.
#:
#: The count is a measured width over a measured cell, and the cell comes from
#: `measure.cell_pitch` counting internal face planes - whose own scan moves by one plane in 96
#: across its plateau, which is 1.05%. So a count of 11.9984 is a mesh with twelve cells across
#: each channel, measured to within the instrument, and failing it on 0.0016 would be reporting
#: the instrument's resolution as the mesh's shortfall.
#:
#: It is deliberately NOT half a cell. Half a cell of slack on a floor of 12 admits a mesh at
#: 11.5, which is a real cell short. 1% is the measurement's own uncertainty and nothing more.
ACROSS_TOL = 0.0105

#: Keep at least this share of the angled wall area the CAD has in the same window. A staircase
#: keeps 0%.
ANGLE_RETENTION = 0.8

#: AND NO MORE THAN THIS, which the retention floor alone does not bound. Measured: a mesh with
#: 5.8x the CAD's angled-wall area PASSED and the verdict printed "kept 580.9%". Five times the
#: angled area the CAD has is not a better snap, it is a different window, a wrong band or a wall
#: the snap has rotated; either way the comparison is void and a PASS is a lie.
ANGLE_CEILING = 1.5

#: Below this the CAD here has no angled wall worth judging and the angle gate is N/A rather than
#: passed-by-default.
ANGLE_MEANINGFUL_PCT = 1.0

#: The axis tolerance BOTH shares must be measured at, which is `measure.AXIS_TOL_DEG`. Named here
#: as well because this gate is the only thing that compares them, and it refuses a pair measured
#: at a tighter one: at 1 degree the mesh's own snap noise on an axis-parallel wall counts as
#: angled wall, which is how a mesh reading 97.71% against a CAD reading 12.51% came to be
#: recorded as a PASS at 781% retention.
ANGLE_AXIS_TOL_DEG = 10.0

#: Interface areas must agree to this, relative. Measured surviving a layer pass at 2.5e-9, and a
#: real two-region split agrees to 1.2e-15.
AREA_REL_BAR = 2.5e-9


@dataclass(frozen=True)
class Verdict:
    name: str
    passed: bool | None          # None means N/A: there was nothing here to judge
    why: str

    def line(self) -> str:
        state = "N/A " if self.passed is None else ("PASS" if self.passed else "FAIL")
        return f"{state}  {self.name}: {self.why}"


def _unreadable(name: str, **values) -> Verdict | None:
    """FAIL when any measurement handed to a gate is not a finite number.

    NOT N/A and not a pass. Every comparison in this module is `>` or `<`, and both are False for
    NaN, so a non-finite input silently clears every bar it is tested against. Measured: one NaN in
    a distance array turned a mesh failing by 16.8 um into a PASS.
    """
    bad = [f"{k}={v!r}" for k, v in values.items()
           if v is None or not isinstance(v, (int, float)) or not math.isfinite(float(v))]
    if not bad:
        return None
    return Verdict(name, False,
                   f"refused: {', '.join(bad)} is not a finite measurement, and every bar in this "
                   f"module is a comparison that a non-finite value clears silently")


def gate_position(error: dict) -> Verdict:
    """Is the wall where the CAD says it is.

    `error` is `measure.wall_position_error`'s report.
    """
    if not error.get("faces"):
        return Verdict("wall position", None, error.get("why") or "no faces to measure")
    awm = error.get("area_weighted_mean_m")
    p99 = error.get("p99_m")
    mx = error.get("max_m")
    refused = _unreadable("wall position", area_weighted_mean_m=awm, p99_m=p99, max_m=mx)
    if refused is not None:
        return refused

    tail = (error.get("area_share_over") or {}).get(POSITION_TAIL_BAR_M)
    bad = []
    if awm > POSITION_BAR_M:
        bad.append(f"area-weighted {awm * 1e6:.4f} um is over the {POSITION_BAR_M * 1e6:.1f} um bar")
    if p99 > POSITION_BAR_M:
        bad.append(f"p99 {p99 * 1e6:.4f} um is over the {POSITION_BAR_M * 1e6:.1f} um bar")
    if tail is None:
        bad.append(f"the report carries no area share beyond {POSITION_TAIL_BAR_M * 1e6:.1f} um, "
                   f"so the tail is unmeasured and cannot be cleared")
    elif tail > POSITION_TAIL_SHARE:
        bad.append(f"{tail * 100:.3f}% of the wall area sits beyond "
                   f"{POSITION_TAIL_BAR_M * 1e6:.1f} um, over the "
                   f"{POSITION_TAIL_SHARE * 100:.3f}% tail allowance")

    why = (f"area-weighted {awm * 1e6:.4f} um and p99 {p99 * 1e6:.4f} um against a "
           f"{POSITION_BAR_M * 1e6:.1f} um bar, over {error['faces']:,} faces; worst single face "
           f"{mx * 1e6:.4f} um, which is reported and not gated"
           + ("" if tail is None else
              f"; {tail * 100:.3f}% of the area beyond {POSITION_TAIL_BAR_M * 1e6:.1f} um"))

    # WHICH WALLS WERE MEASURED, in words. A patch whose depth-axis share is zero does not contain
    # the channel floor or ceiling, because a block running exactly from floor to ceiling puts both
    # on the domain boundary. Three headline numbers were quoted off such patches before this said
    # so, and any mesh a customer receives contains the floor.
    share = error.get("area_share")
    axis = int(error.get("depth_axis", 1))
    if share is not None and share[axis] <= 0.0:
        why += (f"; THIS PATCH HAS NO FACES NORMAL TO {'xyz'[axis]}, so the channel floor and "
                f"ceiling are not in this measurement and this is a SIDEWALL error. A block whose "
                f"{'xyz'[axis]} runs from floor to ceiling puts both on the domain boundary")
    elif share is not None:
        why += (f"; {100 * share[axis]:.2f}% of the area is normal to {'xyz'[axis]}, so the floor "
                f"and ceiling ARE in this measurement")
    return Verdict("wall position", not bad, why + ("; " + "; ".join(bad) if bad else ""))


def gate_across(across: dict, across_cell_m: float) -> Verdict:
    """Does the mesh span the passage the number of times the customer asked for.

    `across` is `measure.cells_across`'s report and `across_cell_m` MUST be the pitch measured off
    the mesh's own points - `measure.cell_pitch`. Handing it a cell size the plan chose makes this
    a channel-WIDTH check wearing a cell-count name: it answered 13.00 on a mesh that delivers
    12.00 because it divided by the cell that had been asked for, and no arrangement of the mesh
    could have made it answer anything else.
    """
    refused = _unreadable("cells across", across_cell_m=across_cell_m)
    if refused is not None:
        return refused
    if across_cell_m <= 0:
        return Verdict("cells across", False,
                       f"the across cell is {across_cell_m!r}, which is not a length")

    # A MESH WHOSE EVERY GAP IS WRONG USED TO ESCAPE TO N/A. `measure.cells_across` filters gaps to
    # +-30% of the declared passage before it reports anything, so a mesh that fused most of its
    # channels into metal had no gap left in the window and came back with median_m None - which
    # read as "nothing here to judge" and scored the same as a good mesh. That is a FAIL: the
    # passages were measured, and none of them is the passage.
    if across.get("all_gaps_off"):
        return Verdict("cells across", False,
                       (across.get("why") or "no gap is near the declared passage")
                       + ". Every gap was measured and none is the passage, so this is a mesh "
                         "whose channels are wrong and not a window with nothing in it")
    if across.get("median_m") is None:
        return Verdict("cells across", None, across.get("why") or "no passage measured")

    med = across["median_m"]
    cv = across.get("cv")
    refused = _unreadable("cells across", median_m=med, cv=cv)
    if refused is not None:
        return refused

    n = med / across_cell_m
    bad = []
    lo = ACROSS_FLOOR * (1.0 - ACROSS_TOL)
    hi = ACROSS_CEILING * (1.0 + ACROSS_TOL)
    if not (lo <= n <= hi):
        bad.append(f"{n:.4f} across is outside {ACROSS_FLOOR} to {ACROSS_CEILING} "
                   f"(the bars are {lo:.4f} and {hi:.4f}, which carry the "
                   f"{ACROSS_TOL * 100:.2f}% the plane-count instrument is good to)")
    if cv > WIDTH_CV_BAR:
        bad.append(f"width CV {cv * 100:.2f}% is over {WIDTH_CV_BAR * 100:.0f}% "
                   f"(the CAD's own is 0.89%)")
    # A MISSING `modes` KEY USED TO BE A SILENT PASS: `len(across.get("modes") or [])` is 0, which
    # is never over the ceiling, so the quantisation arm switched itself off on any report that did
    # not carry the key - including every report built by hand or by an older measure.
    if "modes" not in across or across["modes"] is None:
        bad.append("the report carries no width populations, so the quantisation arm has nothing "
                   "to judge and cannot be cleared")
    else:
        modes = len(across["modes"])
        if modes > MAX_WIDTH_MODES:
            bad.append(f"{modes} width populations, so the wall is quantised; the delivered "
                       f"cut-cell mesh was 92.57% at 100.6 um with 5.17% at 125.8 and 2.26% at "
                       f"75.4, one 25.16 um cell either side")

    modes_n = len(across["modes"]) if across.get("modes") else 0
    why = (f"{n:.4f} cells across a median {med * 1e6:.4f} um passage at a measured "
           f"{across_cell_m * 1e6:.4f} um cell, CV {cv * 100:.2f}%, {modes_n} population(s)")
    # A GRID-QUANTISED MESH HAS AN INTEGER ANSWER. `castellate false` makes every channel a whole
    # number of cells, so when the widths are one population the honest reading is that integer,
    # and the fractional part is the instrument. Said out loud so nobody reads 11.9984 as a mesh
    # that fell short of twelve.
    if modes_n == 1 and abs(n - round(n)) <= ACROSS_TOL * max(1.0, n):
        why += (f"; the widths are one population and this is a grid, so the mesh has "
                f"{round(n)} cells across every channel and the {abs(n - round(n)):.4f} is the "
                f"instrument")
    return Verdict("cells across", not bad, why + ("; " + "; ".join(bad) if bad else ""))


def gate_angle(mesh_offaxis_pct: float, cad_offaxis_pct: float, *,
               axis_tol_deg: float = ANGLE_AXIS_TOL_DEG) -> Verdict:
    """Did the mesh keep the angled wall the CAD has in the same window.

    Referenced to the CAD here and not to the axes, because the axes answer the wrong question on
    this part. N/A when the CAD here is essentially axis-parallel: a window with nothing angled in
    it cannot test whether a mesh flattens angles, and saying PASS there would be a lie of
    omission.

    BOUNDED ON BOTH SIDES. Too little angled wall is a staircase; far too much is not a better
    snap but a mismatched window, and a mesh at 5.8x the CAD PASSED while printing "kept 580.9%".
    """
    refused = _unreadable("angled wall", mesh_offaxis_pct=mesh_offaxis_pct,
                          cad_offaxis_pct=cad_offaxis_pct, axis_tol_deg=axis_tol_deg)
    if refused is not None:
        return refused
    # THE TOLERANCE IS RECORDED IN THE VERDICT because both shares must come from the same
    # instrument in the same box - see the module docstring. Re-measured across 0.5 to 15 degrees
    # the ratio moves 117% to 104%, so the tolerance is second order; the window is not.
    if cad_offaxis_pct < ANGLE_MEANINGFUL_PCT:
        return Verdict("angled wall", None,
                       f"the CAD here is {cad_offaxis_pct:.4f}% off-axis, so there is no angled "
                       f"wall to flatten and this window cannot judge it")
    floor = ANGLE_RETENTION * cad_offaxis_pct
    ceiling = ANGLE_CEILING * cad_offaxis_pct
    kept = mesh_offaxis_pct / cad_offaxis_pct
    why = (f"the mesh is {mesh_offaxis_pct:.4f}% off-axis against the CAD's {cad_offaxis_pct:.4f}% "
           f"here, both measured {axis_tol_deg:g} degrees off axis, so it kept {kept * 100:.1f}% "
           f"of the angled wall; the band is {floor:.4f}% to {ceiling:.4f}%. A staircase keeps 0%")
    if mesh_offaxis_pct > ceiling:
        why += (f". {kept * 100:.1f}% is more angled wall than the CAD has, which is a mismatched "
                f"window or a rotated wall and not a better snap")
    return Verdict("angled wall", floor <= mesh_offaxis_pct <= ceiling, why)


def gate_conformal(conf: dict) -> Verdict:
    """Do the two regions SHARE their interface faces.

    `conf` is `measure.conformality`'s report. Equal face counts are necessary and not sufficient:
    they stay equal while the geometry drifts, which is why the nearest-neighbour DISTANCE between
    the two face-centre sets is the test that decides. Matching two separately built meshes
    afterwards was measured on this part at +34% / -40% local flux error over 21,708,529 faces and
    refused.
    """
    if conf.get("why"):
        return Verdict("conformal interface", False, conf["why"])
    na, nb = conf["faces"]
    # AN INTERFACE WITH NO FACES IS A FAIL AND NOT AN ERROR. `measure.conformality` used to raise
    # an unhandled ValueError on a zero-face patch, so this gate was never reached at all on
    # exactly the split that had gone wrong.
    if not na or not nb:
        return Verdict("conformal interface", False,
                       f"the interface has {na:,} faces on one side and {nb:,} on the other, so "
                       f"the two regions do not meet. A split that produced no shared face is a "
                       f"failed split, not an unmeasurable one")
    refused = _unreadable("conformal interface", area_rel_diff=conf.get("area_rel_diff"),
                          worst_centre_distance_m=conf.get("worst_centre_distance_m"))
    if refused is not None:
        return refused
    bad = []
    if not conf["count_match"]:
        bad.append(f"{na:,} faces against {nb:,}")
    if conf["area_rel_diff"] > AREA_REL_BAR:
        bad.append(f"areas differ by {conf['area_rel_diff']:.3e}, over the {AREA_REL_BAR:.1e} bar")
    if not conf["position_match"]:
        bad.append(f"a face centre sits {conf['worst_centre_distance_m']:.3e} m from its nearest "
                   f"neighbour on the other side, over a {conf['tol_m']:.3e} m tolerance, so the "
                   f"faces are matched rather than shared - equal counts do not prove otherwise")
    why = (f"{na:,} faces each side, areas equal to {conf['area_rel_diff']:.3e} relative, worst "
           f"face-centre distance {conf['worst_centre_distance_m']:.3e} m against a "
           f"{conf['tol_m']:.3e} m tolerance")
    return Verdict("conformal interface", not bad, why + ("; " + "; ".join(bad) if bad else ""))


def gate_check_mesh(region: str, text: str | None) -> Verdict:
    """checkMesh's own verdict on one region, put into the roster.

    MEASURED: a log carrying `Number of regions: 59`, `***Max non-orthogonality 89.9 > 70`,
    `Max skewness = 18.2 FAILED` and `Failed 5 mesh checks.` was printed in full by the engine and
    then scored ROSTER PASS with exit 0, because it was never appended to the roster.

    A MISSING LOG IS NOT A PASS and neither is the wrong mesh. `-allRegions` reads
    constant/regionProperties, which this chain never writes, so checkMesh warned once and checked
    the PRE-SPLIT root mesh - every `Mesh OK` the chain reported before that was fixed was about a
    different mesh than the one being delivered. That shows up as `No regionProperties` in the log
    and it is a FAIL, not a note.
    """
    name = f"checkMesh {region}"
    if text is None:
        return Verdict(name, False,
                       f"there is no log.checkMesh.{region}, so this region has not been checked. "
                       f"An unchecked region is not a clean one")
    if "No regionProperties" in text:
        return Verdict(name, False,
                       "checkMesh fell back to the default region, so it checked the PRE-SPLIT "
                       "root mesh and not this region. Its verdict is about a different mesh")
    failed = [ln.strip() for ln in text.splitlines()
              if "Failed" in ln and "mesh check" in ln]
    if failed:
        bad = [ln.strip() for ln in text.splitlines()
               if ln.strip().startswith("***") or "FAILED" in ln][:4]
        return Verdict(name, False,
                       f"{failed[-1]} " + (" | ".join(bad) if bad else ""))
    if "Mesh OK" not in text:
        return Verdict(name, False,
                       "the log carries neither `Mesh OK` nor a `Failed N mesh checks` line, so "
                       "checkMesh did not reach a verdict on this region")
    keep = [ln.strip() for ln in text.splitlines()
            if any(w in ln for w in ("cells:", "Number of regions", "Max aspect",
                                     "non-orthogonality", "Max skewness"))][:5]
    return Verdict(name, True, "Mesh OK: " + " | ".join(keep))


def gate_regions(found, expected) -> Verdict:
    """Every region the deliverable is made of has to be on the mesh.

    MEASURED: a case with `regions 1: fluid` ran ZERO conformal gates - the loop that pairs regions
    silently skips a pair whose region is absent - and the two gates that did run carried it to
    ROSTER PASS with exit 0. The chip was never mentioned again. A three-region deliverable that
    arrives with one region is not a pass; it is a mesh that lost two regions.
    """
    have = sorted(str(r) for r in found)
    want = sorted(str(r) for r in expected)
    missing = [r for r in want if r not in have]
    if missing:
        return Verdict("regions", False,
                       f"{missing} missing from the mesh, which carries {have}. Every gate that "
                       f"needs a missing region is silently not run, so a roster without it is "
                       f"shorter rather than worse")
    extra = [r for r in have if r not in want]
    return Verdict("regions", True,
                   f"all of {want} present" + (f", and also {extra}" if extra else ""))


def gate_snap(v: dict) -> Verdict:
    """snappyHexMesh's own illegal-face count, put into the roster.

    MEASURED: `snap finished=True illegal=7431` scored ROSTER PASS and exit 0, and so did
    `finished=False illegal=None`, which is a stage that DIED rather than one that passed.
    `native.snappy_verdict` already draws that distinction in words - "A missing verdict is not a
    clean one" - and the roster threw it away.
    """
    if not v.get("finished"):
        return Verdict("snap", False, v.get("why") or "the snap did not reach a verdict")
    illegal = v.get("illegal")
    if illegal is None:
        return Verdict("snap", False,
                       "the snap reports no illegal-face count, so it did not reach a verdict")
    if illegal > 0:
        return Verdict("snap", False,
                       f"the snap finished with {illegal:,} illegal face(s), which it reports "
                       f"itself and which no later stage removes")
    cells = v.get("snapped_cells")
    return Verdict("snap", True,
                   "finished with no illegal faces"
                   + (f", {cells:,} cells" if isinstance(cells, int) else ""))


def gate_block_mesh(text: str | None) -> Verdict:
    """blockMesh either built the background or it did not.

    MEASURED: `blockMesh FATAL: the blocks do not fill the domain` scored ROSTER PASS and exit 0.
    A missing log is N/A rather than a FAIL, because a case can legitimately be measured after
    being built by another path; a log that says FATAL is not open to interpretation.
    """
    if text is None:
        return Verdict("blockMesh", None, "no log.blockMesh, so this stage is not being judged")
    if "FOAM FATAL" in text or "FATAL" in text:
        after = ""
        for i, ln in enumerate(text.splitlines()):
            if "FATAL" in ln:
                after = " ".join(x.strip() for x in text.splitlines()[i + 1:i + 3] if x.strip())
                break
        return Verdict("blockMesh", False, f"FATAL: {after[:200]}")
    return Verdict("blockMesh", True, "no FATAL in the log")


def gate_split(v: dict, expected: int) -> Verdict:
    """splitMeshRegions has to have produced the regions the deliverable needs.

    MEASURED: a split log with no `Number of regions:` line at all scored ROSTER PASS and exit 0,
    and so did one reporting a single region - which `native.split_verdict` describes as the split
    having "found one region and did nothing, so the zones were not formed".
    """
    n = v.get("regions")
    if n is None:
        return Verdict("split", False, v.get("why") or "the split log carries no region count")
    if n < expected:
        return Verdict("split", False,
                       f"the split produced {n} region(s) and the deliverable needs {expected}"
                       + (f": {v['why']}" if v.get("why") else ""))
    return Verdict("split", True, f"{n} region(s), which is the {expected} needed or more")


def gate_layers(zone: str, added: bool, why: str, *, requested: bool) -> Verdict:
    """A layer pass that was asked for and added nothing is a failure, not a note.

    MEASURED: `layers fluid: NONE. the log has no 'Layer mesh : cells:' line` scored ROSTER PASS
    and exit 0. `native.layers_only_verdict` is explicit that a missing line is not a pass.
    """
    name = f"layers {zone}"
    if not requested:
        return Verdict(name, None, "no layer pass was asked for on this run")
    if not added:
        return Verdict(name, False, why or "the layer pass added nothing")
    return Verdict(name, True, why or "layers added")


def judge(*verdicts: Verdict) -> tuple[bool, list[str]]:
    """The whole roster. An N/A does not fail, and IT DOES NOT PASS EITHER.

    Measured: this returned True for a roster of nothing but N/A, and for an EMPTY roster, and the
    CLI printed `ROSTER PASS` and exited 0 either way. A mesh so wrong that every gate declined to
    judge it scored exactly what a good mesh scores. So the roster passes only when at least one
    gate actually reached a PASS and none reached a FAIL, and the reason is in the lines.
    """
    lines = [v.line() for v in verdicts]
    if not verdicts:
        return False, ["FAIL  roster: no gate was run at all, which is not a pass"]
    passed = [v for v in verdicts if v.passed is True]
    failed = [v for v in verdicts if v.passed is False]
    if failed:
        return False, lines
    if not passed:
        return False, lines + [
            f"FAIL  roster: all {len(verdicts)} gate(s) answered N/A, so nothing was judged. "
            f"An unjudged mesh is not a cleared one"]
    return True, lines
