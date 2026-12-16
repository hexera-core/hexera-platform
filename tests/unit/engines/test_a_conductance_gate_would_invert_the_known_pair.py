# Responsibility: Prove the interface-conductance measure cannot gate, and hold the claims that say so.
# Boundaries: pure arithmetic over `skew_accuracy.conductance_forms` plus the measured numbers it is
# pinned to; it builds no mesh, solves nothing and sets no bar.
"""THE MEASURE THAT RANKS THE DAMAGE, AND THE ONE PAIR IT STILL GETS WRONG.

`gates.INTERFACE_SKEW_BAR` refuses q10 - four faces of 35,541 at 4.09397225225 - and PASSES
`pass_dy20`, which is `Mesh OK` on all three regions and moves peak chip temperature 160.082 mK
against q10's 9.786 mK. The replacement candidate was the interface's discrete wall conductance
`sum(A_f/d_n_f)` as a relative change against the lattice, and on the 12,240-cell control's arms it
is a far better predictor than skewness: R2 0.9537 against 0.6111 through the origin, 0.9607 against
0.7841 with an intercept, damage per unit spanning 2.20x against skewness's 54.59x, and its
through-origin fit on the eight arms predicts the out-of-sample pass_dy20 at 160.197 mK against a
measured 160.082 mK.

IT STILL CANNOT GATE, and these tests are what stops it being wired as if it could. Four of the five
forms put q10 79x to 983x FURTHER from its own lattice than pass_dy20, because the body-fitted wall
is 2.83822% smaller in area than the staircase it replaced and sits 8.873 um from the CAD against
17.811 um (`measure.wall_position_error`, area-weighted mean over the whole `fluid_to_solid` patch;
the "0.068 um against 3.057 um" this used to quote is reproducible on no population of that patch,
and its median favours the staircase) - the lattice and the deliverable discretise DIFFERENT
DOMAINS, which is the one confound
the reference experiment was built to exclude. The fifth ranks the pair right by 1.54x and misorders
q10 against three arms. A SIXTH, the same quantity taken with its sign rather than as a magnitude,
separates every point there is and is refused here anyway, because 9 of 9 solved points moved the
conductance UP and the half-line it admits q10 on was never measured.

NOTHING HERE RELAXES A BAR. `INTERFACE_SKEW_BAR == CHECKMESH_SKEW_BAR` is still asserted in
`test_a_two_region_skewness_says_which_side_read_it.py`; what these tests add is that neither
constant may claim a bound, and that the measure that would have replaced one is on record as
refuted rather than as untried.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import gates

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "devtools" / "semiconductor"))
import skew_accuracy as sa  # noqa: E402

#: MEASURED, by `skew_accuracy.forms_table`, on the real meshes:
#:   skew_accuracy.py --forms /home/rehaan/cust/pA        /home/rehaan/cust/q10
#:   skew_accuracy.py --forms /home/rehaan/cust/acc/g0    /home/rehaan/cust/acc/pass_dy20
#: q10 is the arm the bar REFUSES (9.786 mK at its own governing ratio); pass_dy20 is the best arm
#: the bar PASSES (160.082 mK, Mesh OK on all three regions). Percentages, as the harness prints
#: them. The same figures are in `conductance_forms`' docstring and a test below holds them equal.
MEASURED = {
    "q10": {
        "solid": {"midcell_pct": +12.45866, "conductance_pct": -3.52385,
                  "per_area_pct": -0.70565, "standoff_at_built_areas_pct": +1.42091,
                  "mean_standoff_pct": +0.06328, "area_pct": -2.83822},
        "fluid": {"midcell_pct": +15.30495, "conductance_pct": -8.61254,
                  "per_area_pct": -5.94299, "standoff_at_built_areas_pct": -4.41302,
                  "mean_standoff_pct": -2.94350, "area_pct": -2.83822},
    },
    "pass_dy20": {
        "solid": {"midcell_pct": +0.01557, "conductance_pct": +0.05563,
                  "per_area_pct": +0.05563, "standoff_at_built_areas_pct": +0.05563,
                  "mean_standoff_pct": -4.52166, "area_pct": 0.0},
        "fluid": {"midcell_pct": 0.0, "conductance_pct": 0.0, "per_area_pct": 0.0,
                  "standoff_at_built_areas_pct": 0.0, "mean_standoff_pct": 0.0, "area_pct": 0.0},
    },
}

#: The area-weighted mean standoff against the measured accuracy cost, for every case that has one.
#: q10's 9.786 mK is lateral_4p1's measured cost mapped across by its governing L/d_n ratio - q10
#: has no inlet or outlet and cannot itself be solved - and that is exactly why it is named here
#: rather than quoted as a measurement of q10.
MEAN_STANDOFF_AGAINST_COST = [
    ("lateral_4p1", 0.26196, 9.786),
    ("lateral_5", 0.63288, 22.817),
    ("lateral_6p27441", 1.56196, 39.892),
    ("q10 (worse side, surrogate cost)", 2.94350, 9.786),
    ("pass_dy20", 4.52166, 160.082),
    ("normal_4p1", 5.25624, 205.849),
    ("normal_13p5", 16.42150, 1531.426),
]


#: The conductance change against the cost, for every point that HAS a cost: the eight arms as
#: `fit.json` measured them, pass_dy20 as the out-of-sample refuter solved it, and q10's two sides
#: carrying lateral_4p1's cost across by its governing L/d_n. SIGNS KEPT, because the sign is the
#: whole of the test below - every solved point moved the conductance UP and only q10, whose
#: reference is a different domain, moved it down.
CONDUCTANCE_AGAINST_COST = [
    ("lateral_4p1", +0.0029197475648112814, 9.786),
    ("lateral_5", +0.007746698658150919, 22.817),
    ("lateral_6p27441", +0.023595487939664928, 39.892),
    ("normal_4p1", +0.06698309716806072, 205.849),
    ("normal_5", +0.12466672304936033, 451.631),
    ("normal_6p27441", +0.20087974997324842, 748.517),
    ("normal_8", +0.2982218862011665, 1042.431),
    ("normal_13p5", +0.5910120987852929, 1531.426),
    ("pass_dy20", +0.05563, 160.082),
    ("q10 solid", -3.52385, 9.786),
    ("q10 fluid", -8.61254, 9.786),
]

#: The through-origin slope of the cost against the conductance change, fitted on the eight ARMS
#: alone, in mK per percent. MEASURED, and the sign is OpenFOAM's: a higher wall conductance takes
#: more heat out, so the peak falls.
ARM_FIT_SLOPE_MK_PER_PCT = -2879.5221


def _spread(n: int, v) -> np.ndarray:
    return np.full(n, float(v)) if np.isscalar(v) else np.asarray(v, dtype=float)


def _patch(n: int, area, dn, h, *, shift: float = 0.0) -> dict:
    """A synthetic coupled patch: n faces laid along x, with the geometry handed in."""
    return {"area": _spread(n, area), "dn": _spread(n, dn), "h": _spread(n, h),
            "centre": np.column_stack([np.arange(n, dtype=float) * 1e-4 + shift,
                                       np.zeros(n), np.zeros(n)]),
            "faces": n}


# ---------------------------------------------- the arithmetic, where the answer is known ------
def test_the_mid_cell_reference_reads_exactly_zero_on_a_lattice_and_rises_when_the_wall_cell_thins():
    """`d_n == h/2` is the lattice's defining property at the wall, so the one form that needs no
    second mesh must read zero there - and a 0.5 in the wrong place would not. Both real lattices
    do: pA reads +0.00000% and g0 +0.00000% through this same function."""
    lattice = _patch(8, 1.0e-6, 5.0e-6, 1.0e-5)
    assert sa.conductance_forms(None, lattice)["midcell_pct"] == pytest.approx(0.0, abs=1e-12)
    assert sa.conductance_forms(None, lattice)["r_area_mean"] == pytest.approx(1.0, abs=1e-12)
    # the same cells with the owner centroid pushed to 4 um of a 10 um cell: 1/4 against 1/5
    thinned = _patch(8, 1.0e-6, 4.0e-6, 1.0e-5)
    assert sa.conductance_forms(None, thinned)["midcell_pct"] == pytest.approx(25.0, rel=1e-12)


def test_each_lattice_relative_form_is_the_ratio_it_says_it_is():
    """One mesh, one perturbation, five answers that are each arithmetic and not a fit. The wall
    cell thins from 5 um to 4 um at constant area: the conductance rises 25%, the area-weighted mean
    standoff falls 20%, and the area does not move."""
    lattice = _patch(8, 1.0e-6, 5.0e-6, 1.0e-5)
    built = _patch(8, 1.0e-6, 4.0e-6, 1.0e-5)
    f = sa.conductance_forms(lattice, built)
    assert f["conductance_pct"] == pytest.approx(25.0, rel=1e-12)
    assert f["per_area_pct"] == pytest.approx(25.0, rel=1e-12)
    assert f["standoff_at_built_areas_pct"] == pytest.approx(25.0, rel=1e-12)
    assert f["mean_standoff_pct"] == pytest.approx(-20.0, rel=1e-12)
    assert f["area_pct"] == pytest.approx(0.0, abs=1e-12)
    # and a wall that MOVED, at the lattice's own standoffs, is an area change and nothing else
    moved = _patch(8, 0.5e-6, 5.0e-6, 1.0e-5)
    g = sa.conductance_forms(lattice, moved)
    assert g["area_pct"] == pytest.approx(-50.0, rel=1e-12)
    assert g["conductance_pct"] == pytest.approx(-50.0, rel=1e-12)
    assert g["per_area_pct"] == pytest.approx(0.0, abs=1e-9)
    assert g["standoff_at_built_areas_pct"] == pytest.approx(0.0, abs=1e-9)


def test_the_two_sides_are_paired_by_face_centre_and_not_by_the_order_they_were_written_in():
    """`splitMeshRegions` writes each region's boundary file in its own order, so a measure that
    rests on index order is a claim about that writer. Shuffling the built patch must not move a
    single form.

    THE AREAS AND THE STANDOFFS BOTH VARY ON PURPOSE. With one area for every face, `sum(A/d_n)` is
    permutation-invariant and so is every form built from it, so a patch of equal faces cannot tell
    a paired measure from an unpaired one - the first version of this test could not, and passed
    with the pairing replaced by `arange`. Only `standoff_at_built_areas_pct` reads the far mesh
    face by face, and only a patch whose faces differ makes that reading observable."""
    area = np.linspace(1.0e-6, 2.0e-6, 12)
    dn = np.linspace(4.0e-6, 6.0e-6, 12)
    lattice = _patch(12, area, dn, 1.0e-5)
    built = _patch(12, area, 0.8 * dn, 1.0e-5)
    straight = sa.conductance_forms(lattice, built)
    assert straight["standoff_at_built_areas_pct"] == pytest.approx(25.0, rel=1e-12), (
        "every wall cell 20% thinner at the lattice's own wall is 1/0.8 of its conductance")
    order = np.array([7, 0, 11, 3, 5, 9, 1, 10, 2, 8, 4, 6])
    shuffled = {"area": built["area"][order], "dn": built["dn"][order], "h": built["h"][order],
                "centre": built["centre"][order], "faces": 12}
    got = sa.conductance_forms(lattice, shuffled)
    for key in sa.LATTICE_RELATIVE_FORMS:
        assert got[key] == pytest.approx(straight[key], rel=1e-12), key


def test_two_patches_with_different_face_counts_are_refused_and_not_averaged():
    """Two tilings of one surface are not two readings of one patch, and a count mismatch is a
    failed split rather than a small error."""
    with pytest.raises(sa.AccuracyError, match="not two tilings of one patch"):
        sa.conductance_forms(_patch(8, 1e-6, 5e-6, 1e-5), _patch(9, 1e-6, 5e-6, 1e-5))


# ------------------------------------------- the property that matters: the known pair ---------
def test_three_of_the_four_lattice_relative_forms_invert_q10_against_pass_dy20():
    """THE ACCEPTANCE TEST FOR THE WHOLE MEASURE, and it fails. A gate has to ADMIT q10 (9.786 mK)
    and REFUSE pass_dy20 (160.082 mK). Taken on the worse of a mesh's two sides - which is how every
    other interface gate in this module reads a two-sided surface - three of the four lattice
    relative forms put q10 further from its reference than pass_dy20, so any bar that admits q10
    admits pass_dy20 too."""
    inverted = {}
    for key in sa.LATTICE_RELATIVE_FORMS:
        q = max(abs(MEASURED["q10"][s][key]) for s in ("solid", "fluid"))
        d = max(abs(MEASURED["pass_dy20"][s][key]) for s in ("solid", "fluid"))
        inverted[key] = q / d
    # THE RATIOS ARE ASSERTED RELATIVELY because the table above is the harness's printed output,
    # rounded to five decimals, and a ratio of two rounded percentages is not the ratio of the two
    # full-precision ones. 1e-3 is wider than that rounding and far tighter than the finding.
    assert inverted["conductance_pct"] == pytest.approx(154.81, rel=1e-3)
    assert inverted["per_area_pct"] == pytest.approx(106.83, rel=1e-3)
    assert inverted["standoff_at_built_areas_pct"] == pytest.approx(79.32, rel=1e-3)
    over = {k: v for k, v in inverted.items() if v > 1.0}
    assert set(over) == {"conductance_pct", "per_area_pct", "standoff_at_built_areas_pct"}, (
        "a new lattice-relative form has to be ranked against the known pair before it can be "
        f"reported, and this one was not: {inverted}")
    # the self-referenced form needs no lattice at all and inverts the pair hardest of the five
    q = max(abs(MEASURED["q10"][s]["midcell_pct"]) for s in ("solid", "fluid"))
    d = max(abs(MEASURED["pass_dy20"][s]["midcell_pct"]) for s in ("solid", "fluid"))
    assert q / d == pytest.approx(983.19, rel=1e-3)


def test_the_one_form_that_ranks_the_pair_right_misorders_q10_against_three_arms():
    """The area-weighted mean standoff is the only form that puts q10 under pass_dy20, and it does
    pass the acceptance test - a bar in the gap admits q10, refuses pass_dy20 and sorts the other
    eight arms by cost. It was still not shipped: 1.54x of separation against 3.65x of scatter, a
    reading of q10 WORSE than three arms that cost 9.786, 22.817 and 39.892 mK, and a pre-snap
    reference that `snappyHexMesh -overwrite` destroys on a route that never meshes locally. This
    test holds BOTH halves of that, because a file that recorded only the failure would read as if
    nothing had come close."""
    q = next(v for n, v, _ in MEAN_STANDOFF_AGAINST_COST if n.startswith("q10"))
    d = next(v for n, v, _ in MEAN_STANDOFF_AGAINST_COST if n == "pass_dy20")
    assert q < d, "the one form that ranks the pair right"
    assert d / q == pytest.approx(1.536, abs=0.002), "and by how little"
    # a bar in the gap does separate all ten cases by cost, which is the half that must not be
    # dropped: q10 and the three cheap arms admitted, pass_dy20 and the four normal arms refused
    bar = 0.5 * (q + d)
    admitted = sorted(c for _, v, c in MEAN_STANDOFF_AGAINST_COST if v < bar)
    refused = sorted(c for _, v, c in MEAN_STANDOFF_AGAINST_COST if v >= bar)
    assert max(admitted) < min(refused), (admitted, refused)
    assert admitted == [9.786, 9.786, 22.817, 39.892]
    worse_but_cheaper = [(n, v, c) for n, v, c in MEAN_STANDOFF_AGAINST_COST
                         if v < q and c >= 9.786 and not n.startswith("q10")]
    assert len(worse_but_cheaper) == 3, worse_but_cheaper
    assert [n for n, _, _ in worse_but_cheaper] == ["lateral_4p1", "lateral_5", "lateral_6p27441"]
    # damage per unit of this form spans 3.65x over the eight arms, so 1.54x is inside the scatter
    arms = [(v, c) for n, v, c in MEAN_STANDOFF_AGAINST_COST if not n.startswith("q10")
            and n != "pass_dy20"]
    per = [c / v for v, c in arms]
    assert max(per) / min(per) > 3.0, per


def test_a_one_sided_conductance_bar_ranks_every_point_and_is_still_not_shippable():
    """THE ESCAPE HATCH, CLOSED. Every form above is a magnitude, and the obvious next move is to
    keep the SIGN: refuse a conductance INCREASE above a bar and admit any decrease. It passes the
    acceptance test better than anything that does ship - a bar at +0.05% admits q10 and the three
    cheap arms and refuses pass_dy20 and all five normal arms, 39.892 mK against 160.082 mK with no
    overlap - so the only thing that stops it being wired is this test and the paragraph it pins.

    IT PASSES FOR A REASON THAT IS NOT ABOUT q10. 9 of 9 SOLVED points moved the conductance up, so
    the admit side was never measured; the arms' own fit, which predicts pass_dy20 to 0.07%, prices
    q10's conductance change at 1,037x and 2,534x its cost with the sign reversed; and 80.3% of
    q10's solid-side change is the staircase's excess wetted area being removed. A bar on the sign
    admits a mesh whose wall conductance collapsed by half on exactly the same reasoning."""
    BAR = 0.05
    admitted = [(n, c) for n, _, c in CONDUCTANCE_AGAINST_COST
                if _dcond(n) < BAR]
    refused = [(n, c) for n, _, c in CONDUCTANCE_AGAINST_COST if _dcond(n) >= BAR]
    # it really does separate the pair, and every other point with it
    assert "q10 solid" in dict(admitted) and "q10 fluid" in dict(admitted)
    assert "pass_dy20" in dict(refused)
    assert max(c for _, c in admitted) < min(c for _, c in refused)
    assert min(c for _, c in refused) / max(c for _, c in admitted) == pytest.approx(4.01, abs=0.01)

    # 1. and the admit side carries no measurement at all
    solved = [(n, d) for n, d, _ in CONDUCTANCE_AGAINST_COST if not n.startswith("q10")]
    assert len(solved) == 9
    assert all(d > 0 for _, d in solved), (
        "a solved point with a conductance DECREASE would be the first measurement on the half-line "
        f"this bar admits, and it belongs in this table before the bar can be defended: {solved}")
    assert min(d for _, d in solved) == pytest.approx(0.002920, abs=1e-6)
    assert max(d for _, d in solved) == pytest.approx(0.591012, abs=1e-6)

    # 2. the arms' own fit, which nails pass_dy20, misprices q10 by three orders with the sign flipped
    assert ARM_FIT_SLOPE_MK_PER_PCT * 0.05563 == pytest.approx(-160.188, abs=0.01)
    assert abs(-160.188 / -160.082 - 1.0) < 0.001, "0.07% out of sample"
    for side, out in (("q10 solid", 1037.0), ("q10 fluid", 2534.0)):
        predicted = ARM_FIT_SLOPE_MK_PER_PCT * _dcond(side)
        assert predicted > 0.0, "the fit says this mesh gets HOTTER, which is the sign reversal"
        assert predicted / 9.786 == pytest.approx(out, rel=0.01)

    # 3. and most of q10's change is the staircase's excess area, not a distortion
    area = MEASURED["q10"]["solid"]["area_pct"]
    cond = MEASURED["q10"]["solid"]["conductance_pct"]
    share = math.log1p(area / 100.0) / math.log1p(cond / 100.0)
    assert share == pytest.approx(0.803, abs=0.002)

    # AND THE HARNESS SAYS SO WHERE THE NEXT READER LOOKS. Arithmetic in a test file does not stop
    # anybody wiring this; the paragraph beside the five magnitude forms does, so it is pinned here
    # with the numbers it rests on.
    doc = sa.conductance_forms.__doc__ or ""
    assert "SIXTH WAY ROUND IT" in doc
    assert "9 of 9 solved" in doc  # wrapped in the source, so the line-safe span
    assert "+10,147 mK" in doc and "1,037x" in doc
    assert "80.3%" in doc


def _dcond(name: str) -> float:
    return next(d for n, d, _ in CONDUCTANCE_AGAINST_COST if n == name)


def test_the_pinned_numbers_and_the_claim_in_the_shipped_docstring_cannot_drift_apart():
    """The table above is the evidence and `conductance_forms`' docstring is the claim. A re-measure
    that moves one and not the other leaves product-adjacent code asserting a number nothing
    measured, which is the defect this whole file exists downstream of."""
    doc = sa.conductance_forms.__doc__ or ""
    forms = ("midcell_pct",) + sa.LATTICE_RELATIVE_FORMS
    for case, sides in MEASURED.items():
        for side, values in sides.items():
            for key in forms:
                value = values[key]
                if value == 0.0:
                    continue
                assert f"{value:+.5f}".lstrip("+") in doc, (
                    f"{case}/{side}/{key} = {value} is pinned here and absent from the docstring")
    # the area change is the REASON the forms invert, so the docstring carries it as prose rather
    # than as a table cell; its magnitude still has to be the measured one
    assert f"{abs(MEASURED['q10']['solid']['area_pct']):.5f}" in doc
    assert "0.9537" in doc and "0.6111" in doc, "both R2 conventions, or neither is a result"
    assert "0.9607" in doc and "0.7841" in doc


# ----------------------------------------------- the two sentences that were false -------------
def test_the_harness_no_longer_says_it_could_not_show_the_bar_fails_to_be_conservative():
    """`pass_dy20` refutes it: Mesh OK on all three regions, 160.082 mK, 16.4x the arm the bar
    refuses. The hedge was in product-adjacent code and it was false.

    THE SENTENCE MAY STILL APPEAR, QUOTED. A correction that deletes the claim leaves a reader no
    way to tell this file was ever wrong, so the refuted text is kept where this module says what it
    used to say - and nowhere else. That is what this test draws the line at, not the characters."""
    src = Path(sa.__file__).read_text()
    # ONE LINE, because the prose is wrapped at 100 columns and "used to say" lands across the
    # break. Searching the file as written makes this test a test of where the wrapping fell.
    flat = " ".join(src.split())
    for dead in ("It does not show the bar is un-conservative", "not a proof that none exists"):
        for at in [i for i in range(len(flat)) if flat.startswith(dead, i)]:
            assert "used to say" in flat[max(0, at - 300):at], (
                f"{dead!r} is asserted rather than quoted, at character {at}")
    head = src[:src.index('"""', src.index('"""') + 3)]
    assert "THE BAR IS NOT CONSERVATIVE" in head
    assert "160.082 mK" in head and "pass_dy20" in head
    assert "REFUTED" in head


def test_the_interface_bar_no_longer_claims_a_solve_it_is_waiting_on():
    """The run the constant was named for HAS been taken. Until this change the constant said it
    "was not run here" and the customer-facing refusal pointed at "the solve this bar is waiting
    on", which by then had been run and had refuted it."""
    src = Path(gates.__file__).read_text()
    doc = src[src.index("CHECKMESH_SKEW_BAR = 4.0"):src.index("INTERFACE_SKEW_BAR = 4.0")]
    assert "It was not run here" not in doc
    assert "the solve this bar is waiting on" not in doc
    assert "nothing here\n#: measured that" not in doc, (
        "the paragraph above the note said the same thing and has to move with it")
    assert "HAS NOW BEEN TAKEN" in doc
    assert "9.786 mK" in doc and "205.849 mK" in doc and "160.082 mK" in doc
    assert "REPORTED DIAGNOSTIC AND NOT A BOUND" in doc
    # and the reason it is not simply raised instead
    assert "INVERTS THE ONE PAIR" in doc


def test_the_refusal_a_customer_reads_says_what_it_measures_and_claims_no_bound():
    """`gate_interface_skew`'s refusal used to end "the solve this bar is waiting on". A refusal
    that points at an unrun measurement reads as "a bound we have not written down yet"; there is
    no bound, and the message now says which two numbers prove it."""
    split = {"max_skew": 4.093972, "internal": 0, "boundary": 4, "interface": 4,
             "by_patch": {"fluid_to_solid": 4}, "n_skew": 4, "n_internal_faces": 419955,
             "unplaced": 0, "interface_faces": 35541, "n_reported": 4,
             "interface_patch_faces": {"fluid_to_solid": 35541}}
    v = gates.gate_interface_skew("fluid", split)
    assert v.passed is False, "nothing here admits a mesh checkMesh refused"
    assert "waiting on" not in v.why, v.why
    assert "NOT A BOUND" in v.why, v.why
    assert "9.786 mK" in v.why and "205.849 mK" in v.why and "160.082 mK" in v.why, v.why
    assert "3.930852" in v.why, "the mesh that passed the bar and cost more"


def test_the_bar_admits_pass_dy20_at_every_level_it_could_be_set_to():
    """THE JUSTIFICATION THAT WAS FALSE, AND IS NOW A TEST. `INTERFACE_SKEW_BAR` and the docstring
    of `test_the_interface_bar_is_not_one_notch_looser_...` both used to end "moving it with nothing
    in its place would admit the 160.082 mK mesh as well". IT WOULD NOT, and that sentence was
    reasoning backwards from a conclusion. pass_dy20 reads 3.930852 and is `Mesh OK` on all three
    regions with ZERO failing checks, so checkMesh never put a face in `sets/skewFaces` and this
    gate reaches its `not n_bnd` arm, where the bar is not consulted at all. The level is therefore
    irrelevant to this mesh: it is admitted at 1.0 as surely as at 20. What keeping 4.0 buys is
    CONFORMANCE - the route never ships a mesh the tool the customer runs calls bad - and that is
    now all it claims."""
    passing = {"max_skew": 3.930852, "internal": 0, "boundary": 0, "interface": 0,
               "by_patch": {}, "n_skew": 0, "n_internal_faces": 11_040, "unplaced": 0,
               "interface_faces": 1168, "n_reported": 0,
               "interface_patch_faces": {"solid_to_fluid": 1168}}
    for level in (1.0, 4.0, 20.0):
        v = _at_bar(level, "solid", passing)
        assert v.passed is True, f"at a bar of {level} pass_dy20 is still admitted: {v.why}"
    # AND THE SENTENCE THAT SAID OTHERWISE SURVIVES ONLY AS A RETRACTION. It is quoted in
    # `INTERFACE_SKEW_BAR` so a reader knows what was corrected, so this is not "the words are
    # gone" - it is that every place they appear is the retraction and not the claim.
    doc = Path(gates.__file__).read_text()
    phrase = "with nothing in its place"
    assert doc.count(phrase) == 1, "the retraction quotes it once; a second one is a claim again"
    # the two halves sit either side of a comment wrap, so the marker is asserted and not the span
    assert 'used to end "relaxing it' in doc
    assert "IT WOULD NOT." in doc
    assert "CONFORMANCE CHECK AND NOT AN ACCURACY BOUND" in doc
    sibling = (Path(__file__).parent
               / "test_a_two_region_skewness_says_which_side_read_it.py").read_text()
    assert phrase not in sibling, "the sibling docstring asserted it outright and has to drop it"
    assert "admitted at 4.0 and at 20 alike" in sibling


def _at_bar(level: float, region: str, split: dict):
    """`gate_interface_skew` with the bar moved, restored however the call ends."""
    was = gates.INTERFACE_SKEW_BAR
    try:
        gates.INTERFACE_SKEW_BAR = level
        return gates.gate_interface_skew(region, split)
    finally:
        gates.INTERFACE_SKEW_BAR = was


# ----------------------------------------- the field that could not vary -----------------------
def test_the_arm_report_no_longer_carries_a_field_that_could_not_vary():
    """`over4_area_over_median` read 0.07827687 in all NINE arms, min == median == max, because the
    over-4 faces are always this control's one smallest-area population and `self.area` is frozen at
    offset 0. It was measuring the patch's own area spread under a name that claims to describe the
    arm. It is reported once now, and named for what it is."""
    src = Path(sa.__file__).read_text()
    assert "over4_area_over_median" not in src.replace(
        "a per-arm `over4_area_over_median` triple", "")
    assert "base_interface_area_over_median" in src
    assert "self.area_over_median = area_population_report" in src


def test_the_area_populations_are_clustered_so_the_last_bit_is_not_a_second_population():
    """The control's interface has TWO face-area populations and the smaller is 0.07827687 of the
    median - which is the number the dead field was printing. Rounding to nine decimals splits the
    median population into 1.000000000 and 1.000000001 and reports three; nominally equal faces are
    summed from the same vertices in opposite winding, so they differ in the last bits."""
    med = 7.5e-9
    areas = np.concatenate([
        np.full(96, med * 0.078276872),
        np.full(536, med),
        np.full(536, med * (1.0 + 7.5e-10)),
    ])
    pops = sa.area_populations(areas)
    assert len(pops) == 2, pops
    assert pops[0] == pytest.approx(0.078276872, rel=1e-8)
    assert pops[1] == pytest.approx(1.0, rel=1e-8)
    # a real second population is still two
    assert len(sa.area_populations(np.concatenate([np.full(10, med), np.full(10, 4 * med)]))) == 2


def test_a_snapped_interface_is_summarised_rather_than_listed_face_by_face():
    """A LATTICE interface has a handful of area populations - this control 2, the delivered
    staircase 12 - and a SNAPPED one has nearly as many as it has faces: q10's 35,541 carry 22,667.
    A per-arm field holding 22,667 numbers replaces one unreadable field with another, and the two
    shapes carry DIFFERENT KEYS so neither can be read as the other."""
    small = sa.area_population_report(np.concatenate([np.full(10, 1.0), np.full(10, 4.0)]))
    assert small == {"populations": 2, "over_median": pytest.approx([0.4, 1.6])}
    many = sa.area_population_report(np.linspace(1.0, 2.0, 400))
    assert many["populations"] == 400
    assert "over_median" not in many, "a 400-element list must not wear the short field's name"
    assert len(many["over_median_min_median_max"]) == 3
    assert sa.AREA_POPULATION_LIST_MAX < 22_667


def test_a_patch_with_no_usable_area_is_refused_rather_than_divided_by():
    with pytest.raises(sa.AccuracyError, match="median face area"):
        sa.area_populations(np.zeros(4))
