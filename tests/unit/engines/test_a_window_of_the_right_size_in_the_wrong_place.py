"""A window of the right size in the wrong place, and the check that catches it.

THE RUN THIS FILE EXISTS BECAUSE OF. `--plate` is x 36.1 to 93.8, z 28.6 to 78.6 mm. Measured off
the coolant STL in the fin band, the fin field is x -5.9275 to 51.7744, z 16.9096 to 66.9096. The
spans agree to 2 um - 57.7019 against 57.700, and 50.0000 against 50.000 - so the size was measured
and the origin was typed.

That window passed the resolution check, the grid fit, the zone rule, the depth-plane check and the
memory check, because not one of them compares the domain's POSITION with the geometry's. It then
meshed for five hours and fifty minutes on a 32-core box and produced a correct three-region
59,058,510 cell mesh: three regions, every checkMesh OK, 100% hexahedra in the fluid, both
interfaces conformal. Correct, and of 20.81% of the part.

AND THE DIRECTION OF THE READING MATTERS. The first version of it measured how much OF THE SURFACE
a domain held. That catches the plate window, and it also condemns the 0.8 mm reference probe this
whole route was developed on, which holds 0.02% of the fin field and is a perfectly good window
wholly inside it. The failure was never that too little of the part was in the window; it was that
too much of the window was outside the part. So the number that says something is the fraction of
the WINDOW inside each surface.

AND THE PRODUCT REFUSES ON THE PAIR, which is what this file now pins and what it used to deny.
`refuse_for_surface_coverage`, the ONE-SIDED floor, stays in the operator's harness
(`devtools/semiconductor/bodyfit_engine_three.py`), whose `--window` / `--plate` box is the typed
one this whole file is about. This file used to conclude from one measurement that NO refusal could
be wired into the product: the delivered plate's own domain scores 18.80% on `window_inside`, under
the 0.50 floor, so that floor alone would refuse the deliverable. The measurement is right and the
conclusion is wrong - at 20.81% against 18.80% the one-sided floor REFUSES THE MESH THAT WAS SHIPPED
AND ADMITS THE ONE THAT WASTED THE DAY. What separates them is the second number:

    case                                          inside   holds   placement verdict
    the DELIVERED plate, 10 Dec (its plan json)   18.80%  100.00%  accepted
    the 5 h 50 m `--plate` window                 20.81%   20.81%  REFUSED
    the 0.8 mm reference probe                   100.00%    0.02%  accepted
    a 1 mm window inside the die, no coolant       0.00%    0.00%  REFUSED

So `plan.refuse_for_domain_placement` refuses a surface only when BOTH readings are under the floor,
and `preflight.check_plan` asks it FIRST on every job - ahead of the resolution check, the memory
check and any mesher.

AND IT IS NOT 14 DECEMBER THAT THIS CATCHES. There is no separate 14 December plan: the only two
`bodyfit_plan.json` files on the machine are both the delivered 10 December one, and 14 December's
defect was a brief that required a body-fitted wall and got the staircase - which is
`driver.surface_levels_for`'s business and not this reading's. The job this catches is the 5 h 50 m
window, whose plan is the one below.

Every number in here is measured off the real files, not invented.
"""
import struct

import pytest

from meshpipeline.engines.bodyfit import plan as P

#: The fin field, from surface_bounds on the real coolant STL restricted to the fin band.
FIN = ((-5.9275e-3, 21.610178e-3, 16.9096e-3), (51.7744e-3, 23.1102e-3, 66.9096e-3))

#: The die, from surface_bounds on the real registered chip STL.
CHIP = ((-7.8265e-3, 16.5612e-3, 2.6019e-3), (62.1735e-3, 20.1102e-3, 81.2173e-3))

#: The two windows, both 57.70 x 50.00 mm, differing only in where they start.
TYPED = P.Box("window", (36.1e-3, 19.6817e-3, 28.6e-3), (93.8e-3, 23.11e-3, 78.6e-3))
MEASURED = P.Box("window", (-5.9275e-3, 19.6817e-3, 16.9096e-3),
                 (51.7744e-3, 23.11e-3, 66.9096e-3))

#: The 0.8 mm window the route was developed on, inside the fin field. It holds 0.02% of the fin
#: field and it is not a mistake.
PROBE = P.Box("window", (0.01995333, 19.6817e-3, 0.040400),
              (0.020758368, 23.11e-3, 0.041205038))

#: The 1 mm window that produced 20,400 cells in ONE region: fluid 0, chip 0, solid 20,400. It is
#: inside the chip STL's bounds and there is no coolant within 8 mm of it.
EMPTY = P.Box("window", (0.060, 19.6817e-3, 0.050), (0.061, 23.11e-3, 0.051))


def test_the_two_windows_really_are_the_same_size(self=None):
    # If they were not, the finding would be "the window is too small", which is a different and
    # much more obvious bug. They are the same size, which is why nobody saw it.
    a, b = TYPED.extent(), MEASURED.extent()
    for i in range(3):
        assert abs(a[i] - b[i]) < 3e-6, (i, a, b)


def test_the_typed_window_is_refused():
    why = P.refuse_for_surface_coverage(TYPED, {"coolant": FIN, "chip": CHIP})
    assert why
    assert "20.81%" in why
    assert "floor of 50%" in why
    # the message has to say where both things are, or it cannot be acted on
    assert "36.1000" in why and "93.8000" in why
    assert "-5.9275" in why or "5.9275" in why


def test_the_measured_window_is_accepted():
    assert P.refuse_for_surface_coverage(MEASURED, {"coolant": FIN, "chip": CHIP}) == ""


def test_the_typed_window_reads_as_mostly_outside_the_part():
    # The reading under the refusal. The two windows are the same SIZE, so every size-based check
    # agrees about them; only this one separates them.
    typed = P.window_inside(TYPED, {"coolant": FIN, "chip": CHIP})
    meas = P.window_inside(MEASURED, {"coolant": FIN, "chip": CHIP})
    assert typed["coolant"] == pytest.approx(0.2081, abs=5e-4)
    assert meas["coolant"] == pytest.approx(1.0, abs=1e-6)
    assert min(typed.values()) < min(meas.values())


def test_the_small_probe_the_route_was_built_on_reads_as_wholly_inside():
    # It holds 0.02% of the fin field and it is wholly inside it. A reading taken the other way
    # round would condemn every probe this route has ever used.
    assert P.surface_held(PROBE, {"coolant": FIN})["coolant"] < 0.001
    assert P.window_inside(PROBE, {"coolant": FIN})["coolant"] == pytest.approx(1.0)
    assert P.refuse_for_surface_coverage(PROBE, {"coolant": FIN, "chip": CHIP}) == ""


def test_a_window_inside_one_surface_and_nowhere_near_another_reads_as_zero_on_that_one():
    # Measured: this one meshed 20,400 cells into ONE region, fluid 0 and chip 0, because there is
    # no coolant within 8 mm of it - even though it sits inside the chip STL's bounds. The WORST
    # surface is what says so; the best one says nothing.
    inside = P.window_inside(EMPTY, {"coolant": FIN, "chip": CHIP})
    assert inside["coolant"] == 0.0
    assert inside["chip"] == pytest.approx(1.0)
    assert min(inside.values()) == 0.0
    why = P.refuse_for_surface_coverage(EMPTY, {"coolant": FIN, "chip": CHIP})
    assert why and "coolant" in why


def test_how_much_of_each_thing_each_window_holds():
    typed = P.surface_held(TYPED, {"coolant": FIN, "chip": CHIP})
    meas = P.surface_held(MEASURED, {"coolant": FIN, "chip": CHIP})
    assert typed["coolant"] == pytest.approx(0.2081, abs=5e-4)
    assert meas["coolant"] == pytest.approx(1.0, abs=1e-6)
    # The die reaches past the fin field on both axes - x -7.83 to 62.17 against the field's
    # -5.93 to 51.77, and z 2.60 to 81.22 against 16.91 to 66.91 - so even the right window holds
    # only half of it. That is the part, not a mistake: the die extends past the cooled area.
    assert meas["chip"] == pytest.approx(0.5243, abs=5e-4)
    assert typed["chip"] < 0.25


def test_coverage_ignores_depth_on_purpose():
    # Every proven run on this route cuts the chip in y - the die is 3.549 mm thick and the domain
    # is 3.428 mm tall. A depth term would report every correct window as a failure.
    tall = P.Box("window", (-5.9275e-3, 0.0, 16.9096e-3), (51.7744e-3, 1.0, 66.9096e-3))
    flat = P.Box("window", (-5.9275e-3, 19.6e-3, 16.9096e-3), (51.7744e-3, 19.7e-3, 66.9096e-3))
    for f in (P.surface_held, P.window_inside):
        assert f(tall, {"coolant": FIN})["coolant"] == f(flat, {"coolant": FIN})["coolant"]


def test_a_window_that_misses_entirely_reads_zero_rather_than_dividing_by_zero():
    away = P.Box("window", (0.2, 19.6817e-3, 0.2), (0.3, 23.11e-3, 0.3))
    assert P.surface_held(away, {"coolant": FIN})["coolant"] == 0.0
    assert P.window_inside(away, {"coolant": FIN})["coolant"] == 0.0
    assert "0.00%" in P.refuse_for_surface_coverage(away, {"coolant": FIN})


def _window_with_fraction_inside(fraction):
    """A window of which exactly `fraction` lies inside the fin field in x, all of it in z.

    Built by hanging the window off the fin field's high-x end, so the part inside is
    `fraction` of the window and the rest is past the end of the coolant.
    """
    span = 0.010
    inside = fraction * span
    x1 = FIN[1][0] + (span - inside)
    return P.Box("window", (x1 - span, 19.6817e-3, 16.9096e-3), (x1, 23.11e-3, 66.9096e-3))


def test_a_window_is_allowed_a_margin_and_the_floor_is_half():
    # The floor is a floor, not a demand that the window be exactly the part: the solid is a
    # region of the mesh in its own right and a margin of metal around the coolant is wanted. The
    # boundary is pinned from both sides because a strict comparison on a computed fraction
    # refuses the exact-half case for a floating point reason, not a mesh one.
    assert P.MIN_WINDOW_INSIDE == 0.50
    for frac, refused in ((0.90, False), (0.5001, False), (0.50, False),
                          (0.4999, True), (0.20, True)):
        w = _window_with_fraction_inside(frac)
        ins = P.window_inside(w, {"coolant": FIN})
        assert ins["coolant"] == pytest.approx(frac, abs=1e-6), frac
        why = P.refuse_for_surface_coverage(w, {"coolant": FIN})
        assert bool(why) is refused, (frac, ins["coolant"], why[:80])


# #
# the one-sided floor, the delivered mesh, and the pair that tells them apart
# #
#: The DELIVERED Corintis plate's own plan, from its `bodyfit_plan.json` of 10 Dec 2026 - the
#: domain the product builds (the part's own commensurate bounding box) and the fine box the
#: route refines inside.
DELIVERED_DOMAIN = P.Box("domain", (-0.05958134681, 0.021610178053, -0.006591216661),
                         (0.11066485295861539, 0.05880903452642857, 0.09060851477051443))
DELIVERED_FINE = P.Box("fine", (-0.007076315116, 0.021610178053, 0.015974188223),
                       (0.05291871354, 0.03344617784, 0.067824631929))


def test_the_one_sided_floor_refuses_the_mesh_the_customer_was_shipped():
    """Why the ONE-SIDED floor stays in the operator's harness and does not move into `preflight`.

    The product never chooses a window: `geometry.part_box` makes the domain the part's own bounding
    box, so it is mostly metal by construction. Measured on the plate that WAS delivered, that
    domain holds all of the fin field and is 18.7986% inside it - under the 0.50 floor. This is the
    measurement the module docstring used to draw the wrong conclusion from.
    """
    bounds = {"coolant": (DELIVERED_FINE.lo, DELIVERED_FINE.hi)}
    inside = P.window_inside(DELIVERED_DOMAIN, bounds)
    held = P.surface_held(DELIVERED_DOMAIN, bounds)
    assert inside["coolant"] == pytest.approx(0.187986, abs=1e-6)
    assert held["coolant"] == pytest.approx(1.0, abs=1e-6)
    assert P.refuse_for_surface_coverage(DELIVERED_DOMAIN, bounds)


def test_the_one_sided_floor_has_it_exactly_backwards():
    """The whole case for reading two numbers, in one comparison.

    The typed window that wasted five hours and fifty minutes scores HIGHER on `window_inside` than
    the plate that was delivered - 20.81% against 18.80%. Any floor on that number alone either
    admits both or refuses both, and the ordering means the one that refuses the delivered mesh
    admits the wasted one.
    """
    delivered = P.window_inside(DELIVERED_DOMAIN,
                                {"coolant": (DELIVERED_FINE.lo, DELIVERED_FINE.hi)})["coolant"]
    wasted = P.window_inside(TYPED, {"coolant": FIN})["coolant"]
    assert wasted > delivered, (wasted, delivered)
    assert delivered == pytest.approx(0.187986, abs=1e-6)
    assert wasted == pytest.approx(0.2081, abs=5e-4)


def test_the_delivered_plate_passes_the_placement_refusal():
    """THE DELIVERED 10 DECEMBER PLAN IS NOT REFUSED, which is the whole constraint on this check.

    Its domain is 18.80% inside the fin field and holds 100.00% of it, and a margin of metal around
    the passages is a region of the mesh in its own right. One reading under the floor is not a
    misplaced domain.
    """
    bounds = {"coolant": (DELIVERED_FINE.lo, DELIVERED_FINE.hi)}
    assert P.refuse_for_domain_placement(DELIVERED_DOMAIN, bounds) == ""


def test_the_five_hour_fifty_window_is_refused_by_the_placement_refusal():
    """AND THE JOB THAT MESHED BLANK METAL IS, which is the other half.

    Same size as the fin field, origin 42.03 mm along x from it: neither on the part nor holding
    it. The refusal has to say the measured percentage and what it means, because it is what the
    customer reads.
    """
    why = P.refuse_for_domain_placement(TYPED, {"coolant": FIN, "chip": CHIP})
    assert why
    assert "20.81%" in why
    assert "floor of 50%" in why
    assert "coolant" in why
    # where both things are, or it cannot be acted on
    assert "36.1000" in why and "93.8000" in why
    assert "-5.9275" in why or "5.9275" in why
    # ...and it says what the pair means, not just that a number was low
    assert "mostly metal is fine" in why


def test_the_probe_and_the_measured_window_both_pass_the_placement_refusal():
    """The two shapes a one-sided floor in either direction would have refused."""
    assert P.refuse_for_domain_placement(PROBE, {"coolant": FIN, "chip": CHIP}) == "", (
        "a small probe wholly inside the fins is a good window and holds almost none of them")
    assert P.refuse_for_domain_placement(MEASURED, {"coolant": FIN, "chip": CHIP}) == ""


def test_a_window_with_no_coolant_near_it_is_refused_on_the_coolant_alone():
    """Measured: 20,400 cells in ONE region, fluid 0 and chip 0. It is inside the die's bounds, so
    the chip reads 1.0 and only the worst surface says anything."""
    why = P.refuse_for_domain_placement(EMPTY, {"coolant": FIN, "chip": CHIP})
    assert why and "coolant" in why
    assert "chip" not in why, "the die is fully inside this box, so it is not what is wrong"


def test_the_placement_refusal_is_what_the_preflight_asks_first():
    """Wired in, and asked BEFORE the two refusals that pass on a box of the right size.

    The resolution check and the memory check are both about the mesh and both passed on the 5 h
    50 m window. A plan that is misplaced AND too coarse has to be told about the placement, because
    making it finer cannot move it onto the part.
    """
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.bodyfit.preflight import check_plan

    plan = P.Plan(domain=TYPED,
                  axes=(P.Axis("x", 7.5570933846153844e-06, 6),
                        P.Axis("y", 0.0008454285562142857, 0),
                        P.Axis("z", 9.99997236949737e-05, 2)),
                  fine=P.Box("fine", TYPED.lo, TYPED.hi))
    bounds = {"coolant": FIN}
    r = check_plan(plan, passage_m=98.242214e-6, available_bytes=1e15, surface_bounds=bounds)
    assert r is not None, "a domain 42 mm off the part must not reach a mesher"
    assert r.cause == FailureCause.GEOMETRY_REJECTED.value, (
        f"a misplaced box is a statement about the file and the box read off it, not about a "
        f"machine we did not provision: {r.cause}")
    assert r.facts["ladder_exhausted"] is True, "the same file gives the same box again"
    assert r.facts["window_inside"]["coolant"] == pytest.approx(0.2081, abs=5e-4)
    assert r.facts["surface_held"]["coolant"] == pytest.approx(0.2081, abs=5e-4)
    # and the same plan, too coarse as well, is still told about the PLACEMENT first
    coarse = check_plan(plan, passage_m=98.242214e-6 / 20, available_bytes=1e15,
                        surface_bounds=bounds)
    assert coarse is not None and coarse.cause == FailureCause.GEOMETRY_REJECTED.value


def test_the_delivered_plan_reaches_no_refusal_at_all_through_the_preflight():
    """The 10 December plan, through the same door, on a machine that can hold it."""
    from meshpipeline.engines.bodyfit.preflight import check_plan

    plan = P.Plan(domain=DELIVERED_DOMAIN,
                  axes=(P.Axis("x", 7.5570933846153844e-06, 6),
                        P.Axis("y", 0.0008454285562142857, 0),
                        P.Axis("z", 9.99997236949737e-05, 2)),
                  fine=DELIVERED_FINE)
    r = check_plan(plan, passage_m=98.242214e-6, available_bytes=1e15,
                   surface_bounds={"coolant": (DELIVERED_FINE.lo, DELIVERED_FINE.hi)})
    assert r is None, f"the delivered plate must still be buildable: {r and r.builder_text}"


def test_the_driver_passes_the_bounds_the_placement_refusal_needs():
    """Read off the source, because the whole finding was a check with no caller.

    `surface_bounds` has no default in `check_plan`, so a caller cannot omit it by accident - but it
    could still be handed an empty dict, which reads the same as no check. This pins the driver's
    own call to the measured fine field.
    """
    import ast
    import inspect

    from meshpipeline.engines.bodyfit import driver as DRV

    call = next((n for n in ast.walk(ast.parse(inspect.getsource(DRV)))
                 if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("check_plan")), None)
    assert call is not None, "driver no longer calls check_plan"
    kw = {k.arg: ast.unparse(k.value) for k in call.keywords}
    assert "surface_bounds" in kw, "the placement refusal would never fire"
    assert "fine_field" in kw["surface_bounds"], (
        f"the bounds must be the MEASURED fine field - a castellated plan's own `fine` box IS its "
        f"domain and reads 100% against itself: {kw['surface_bounds']}")


def test_the_reading_is_taken_on_every_run_off_the_plan_s_own_boxes():
    """`Plan.coverage` is the live caller these two functions never had.

    It takes no argument, so there is no way for a driver to forget it, and the boxes are the
    plan's own - the fine box and every extra box, which is where this route's local refinement
    goes.
    """
    plan = P.Plan(domain=DELIVERED_DOMAIN,
                  axes=(P.Axis("x", 7.5570933846153844e-06, 6),
                        P.Axis("y", 0.0008454285562142857, 0),
                        P.Axis("z", 9.99997236949737e-05, 2)),
                  fine=DELIVERED_FINE)
    cov = plan.coverage()
    assert cov["window_inside"]["fine"] == pytest.approx(0.1880, abs=5e-4)
    assert cov["surface_held"]["fine"] == pytest.approx(1.0, abs=1e-6)


# #
# and the bounds it compares against have to come off the surface, in the right band
# #
def _binary_stl(tris):
    out = bytearray(b"\0" * 80)
    out += struct.pack("<I", len(tris))
    for t in tris:
        out += struct.pack("<3f", 0.0, 0.0, 0.0)
        for v in t:
            out += struct.pack("<3f", *v)
        out += b"\0\0"
    return bytes(out)


def _ascii_stl(tris):
    out = ["solid t"]
    for t in tris:
        out.append(" facet normal 0 0 0\n  outer loop")
        out += [f"   vertex {v[0]} {v[1]} {v[2]}" for v in t]
        out.append("  endloop\n endfacet")
    out.append("endsolid t")
    return "\n".join(out)


#: A manifold like the real coolant: a thin field at the bottom and a tall riser above it, where
#: the riser reaches much further in x than the field does.
FIELD = [((0.0, 0.0216, 0.0), (0.010, 0.0216, 0.0), (0.0, 0.0231, 0.010))]
RISER = [((0.050, 0.030, 0.050), (0.060, 0.030, 0.060), (0.050, 0.058, 0.050))]


def test_the_band_is_what_makes_the_bounds_mean_anything(tmp_path):
    from meshpipeline.engines.bodyfit import measure as M
    p = tmp_path / "manifold.stl"
    p.write_bytes(_binary_stl(FIELD + RISER))
    whole_lo, whole_hi = M.surface_bounds(p)
    band_lo, band_hi = M.surface_bounds(p, band=(0.021610178, 0.023110000))
    # whole surface: the riser drags x out to 60 mm and y to 58
    assert whole_hi[0] == pytest.approx(0.060)
    assert whole_hi[1] == pytest.approx(0.058)
    # in the band: only the field, which is what is being meshed
    assert band_hi[0] == pytest.approx(0.010)
    assert band_hi[1] == pytest.approx(0.0231)


def test_a_triangle_spanning_the_band_counts_as_in_it(tmp_path):
    from meshpipeline.engines.bodyfit import measure as M
    # A channel sidewall spans the band's full height, so BOTH its vertices are at the edges and
    # neither is strictly inside. A test for "wholly inside" loses every wall there is.
    p = tmp_path / "wall.stl"
    tall = [((0.0, 0.0200, 0.0), (0.010, 0.0200, 0.0), (0.0, 0.0250, 0.0))]
    p.write_bytes(_binary_stl(tall))
    lo, hi = M.surface_bounds(p, band=(0.021610178, 0.023110000))
    assert hi[0] == pytest.approx(0.010)


def test_ascii_and_binary_give_the_same_bounds(tmp_path):
    from meshpipeline.engines.bodyfit import measure as M
    b = tmp_path / "b.stl"
    a = tmp_path / "a.stl"
    b.write_bytes(_binary_stl(FIELD))
    a.write_text(_ascii_stl(FIELD))
    assert M.surface_bounds(b)[0] == pytest.approx(M.surface_bounds(a)[0])
    assert M.surface_bounds(b)[1] == pytest.approx(M.surface_bounds(a)[1])


def test_a_band_with_no_geometry_in_it_is_an_error_and_not_an_empty_box(tmp_path):
    from meshpipeline.engines.bodyfit import measure as M
    p = tmp_path / "riser.stl"
    p.write_bytes(_binary_stl(RISER))
    with pytest.raises(ValueError) as e:
        M.surface_bounds(p, band=(0.021610178, 0.023110000))
    assert "nothing there to mesh" in str(e.value)
