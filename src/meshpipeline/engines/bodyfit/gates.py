# Responsibility: Decide whether a body-fitted mesh may be delivered - body-fitted walls, the across-channel count, and a conformal interface.
# Owns: the three gate decisions and the bars they use, each bar carrying the measurement that set it.
# Boundaries: decisions only. Measuring is engines/bodyfit/measure.py; sizing and its refusals are plan.py.
"""Three gates, and the fourth one that was proposed and is refuted.

THE GATE THAT DOES NOT WORK, stated first so nobody builds it again. "How much of the wall area
points along an axis" is inverted on this part:

    delivered cut-cell wall, fin band   100.0000%   within half a degree of an axis
    the CAD itself, same band            90.17%

So a perfect body-fitted mesh scores about 90 and a pure staircase scores 100. The metric would
PASS the mesh it exists to reject, and it has 9.8 points of range on a 100-point scale. The
published 92.84% figure reproduces on no sidecar and nothing in the repo computes it.

WHAT WORKS IS POSITION. A cut-cell mesh can only put a wall on a lattice line, so it quantises the
wall and splits one channel population into several: 88.014 um (36.1%), 110.017 um (52.7%) and
132.021 um (6.4%) where the CAD is unimodal at CV 0.89%. Slot flow goes as width cubed, so two
channels the CAD made identical came out 3.4x apart in conductance.

AND THE ANGLE GATE IS KEPT, re-pointed at the CAD. It catches the one thing position alone can
miss: a mesh that gets the axis-parallel walls right and flattens the angled segments. 9.83% of
this band's wall area sits at 22 to 26 degrees, so the test is "did the mesh keep the angled wall
the CAD has HERE", with N/A when the CAD here has none. On the reference window the CAD is 0.0000%
off-axis and the gate correctly declines to judge; on an angled window the CAD is 12.51% and the
mesh measured 97.71%, so the snap is following the wall rather than staircasing it.
"""
from __future__ import annotations

from dataclasses import dataclass

#: The wall must sit within this of the CAD, AREA-WEIGHTED, and at the 99th percentile. Area, not
#: the raw maximum: what a conjugate case feels is the wetted area and the hydraulic diameter and
#: both are area integrals, and gating on the max would have failed a mesh whose wall sits on the
#: CAD to 59 nanometres over a handful of slivers. The raw max is reported, never gated.
POSITION_BAR_M = 1.0e-6

#: The channel width distribution must be this tight. The CAD's own tessellation measures 0.89%, so
#: twice that leaves room for the snap without admitting a second population.
WIDTH_CV_BAR = 0.02

#: A width distribution with more than this many populations is quantised, whatever its CV.
MAX_WIDTH_MODES = 1

#: The customer's range, and the product's own `passage.PASSAGE_CELLS_ACROSS` of 13 sits inside it.
ACROSS_FLOOR = 12
ACROSS_CEILING = 15

#: Keep at least this share of the angled wall area the CAD has in the same window. A staircase
#: keeps 0%.
ANGLE_RETENTION = 0.8

#: Below this the CAD here has no angled wall worth judging and the angle gate is N/A rather than
#: passed-by-default.
ANGLE_MEANINGFUL_PCT = 1.0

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


def gate_position(error: dict) -> Verdict:
    """Is the wall where the CAD says it is.

    `error` is `measure.wall_position_error`'s report.
    """
    if not error.get("faces"):
        return Verdict("wall position", None, error.get("why") or "no faces to measure")
    awm = error["area_weighted_mean_m"]
    p99 = error["p99_m"]
    mx = error["max_m"]
    over = awm > POSITION_BAR_M or p99 > POSITION_BAR_M
    why = (f"area-weighted {awm * 1e6:.4f} um and p99 {p99 * 1e6:.4f} um against a "
           f"{POSITION_BAR_M * 1e6:.1f} um bar, over {error['faces']:,} faces; worst single face "
           f"{mx * 1e6:.4f} um, which is reported and not gated")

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
    return Verdict("wall position", not over, why)


def gate_across(across: dict, across_cell_m: float) -> Verdict:
    """Does the mesh span the passage the number of times the customer asked for.

    `across` is `measure.cells_across`'s report. The count is the measured width over the mesh's
    own across-channel cell, which is a chord scan at both ends: nothing here divides a width by an
    edge length.
    """
    if across.get("median_m") is None:
        return Verdict("cells across", None, across.get("why") or "no passage measured")
    n = across["median_m"] / across_cell_m
    cv = across["cv"]
    modes = len(across.get("modes") or [])
    bad = []
    if not (ACROSS_FLOOR <= n <= ACROSS_CEILING):
        bad.append(f"{n:.2f} across is outside {ACROSS_FLOOR} to {ACROSS_CEILING}")
    if cv > WIDTH_CV_BAR:
        bad.append(f"width CV {cv * 100:.2f}% is over {WIDTH_CV_BAR * 100:.0f}% "
                   f"(the CAD's own is 0.89%)")
    if modes > MAX_WIDTH_MODES:
        bad.append(f"{modes} width populations, so the wall is quantised; the delivered cut-cell "
                   f"mesh was trimodal at 88 / 110 / 132 um")
    why = (f"{n:.2f} cells across a median {across['median_m'] * 1e6:.4f} um passage, "
           f"CV {cv * 100:.2f}%, {modes} population(s)")
    return Verdict("cells across", not bad, why + ("; " + "; ".join(bad) if bad else ""))


def gate_angle(mesh_offaxis_pct: float, cad_offaxis_pct: float) -> Verdict:
    """Did the mesh keep the angled wall the CAD has in the same window.

    Referenced to the CAD here and not to the axes, because the axes answer the wrong question on
    this part. N/A when the CAD here is essentially axis-parallel: a window with nothing angled in
    it cannot test whether a mesh flattens angles, and saying PASS there would be a lie of
    omission.
    """
    if cad_offaxis_pct < ANGLE_MEANINGFUL_PCT:
        return Verdict("angled wall", None,
                       f"the CAD here is {cad_offaxis_pct:.4f}% off-axis, so there is no angled "
                       f"wall to flatten and this window cannot judge it")
    bar = ANGLE_RETENTION * cad_offaxis_pct
    kept = mesh_offaxis_pct / cad_offaxis_pct
    why = (f"the mesh is {mesh_offaxis_pct:.4f}% off-axis against the CAD's {cad_offaxis_pct:.4f}% "
           f"here, so it kept {kept * 100:.1f}% of the angled wall; bar is {bar:.4f}%. "
           f"A staircase keeps 0%")
    return Verdict("angled wall", mesh_offaxis_pct >= bar, why)


def gate_conformal(conf: dict) -> Verdict:
    """Do the two regions SHARE their interface faces.

    `conf` is `measure.conformality`'s report. Equal face counts are necessary and not sufficient:
    they stay equal while the geometry drifts, which is why the coordinate hash is the test that
    decides. Matching two separately built meshes afterwards was measured on this part at
    +34% / -40% local flux error over 21,708,529 faces and refused.
    """
    na, nb = conf["faces"]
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


def judge(*verdicts: Verdict) -> tuple[bool, list[str]]:
    """The whole roster. An N/A does not fail, and it does not pass either: it is reported as what
    it is, so a run cannot be read as having cleared a gate it never reached."""
    lines = [v.line() for v in verdicts]
    return all(v.passed is not False for v in verdicts), lines
