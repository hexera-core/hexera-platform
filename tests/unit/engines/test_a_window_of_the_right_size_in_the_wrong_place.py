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

AND THE REFUSAL BELONGS TO THE OPERATOR'S HARNESS AND NOT TO THE PRODUCT, which is what this file
now also pins. `refuse_for_surface_coverage` has a caller:
`devtools/semiconductor/bodyfit_engine_three.py`, whose `--window` / `--plate` box is the typed one
this whole file is about. It has no caller in `src/` and it cannot be given one - measured against
the DELIVERED Corintis plate's own plan, the product's domain (the part's own bounding box) scores
18.80% against that 0.50 floor, so wiring it into the pre-flight would refuse the mesh the customer
was shipped. The product reads the same two numbers through `Plan.coverage` and only REPORTS them.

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
# the 0.50 floor that used to refuse on this number, and the delivered mesh that refutes it
# #
#: The DELIVERED Corintis plate's own plan, from its `bodyfit_plan.json` of 10 Dec 2026 - the
#: domain the product builds (the part's own commensurate bounding box) and the fine box the
#: route refines inside.
DELIVERED_DOMAIN = P.Box("domain", (-0.05958134681, 0.021610178053, -0.006591216661),
                         (0.11066485295861539, 0.05880903452642857, 0.09060851477051443))
DELIVERED_FINE = P.Box("fine", (-0.007076315116, 0.021610178053, 0.015974188223),
                       (0.05291871354, 0.03344617784, 0.067824631929))


def test_the_half_floor_would_refuse_the_mesh_the_customer_was_shipped():
    """Why this refusal stays in the operator's harness and does NOT move into `preflight`.

    The product never chooses a window: `geometry.part_box` makes the domain the part's own
    bounding box. Measured on the plate that WAS delivered, that domain holds all of the fin field
    and is 18.80% inside it - under the 0.50 floor. Wiring the floor into the pre-flight would
    refuse the deliverable, so the product reads the number and reports it instead.
    """
    bounds = {"coolant": (DELIVERED_FINE.lo, DELIVERED_FINE.hi)}
    inside = P.window_inside(DELIVERED_DOMAIN, bounds)
    held = P.surface_held(DELIVERED_DOMAIN, bounds)
    assert inside["coolant"] == pytest.approx(0.1880, abs=5e-4)
    assert held["coolant"] == pytest.approx(1.0, abs=1e-6)
    assert P.refuse_for_surface_coverage(DELIVERED_DOMAIN, bounds), (
        "the floor passes the delivered plate's own domain, so this file's reason for keeping the "
        "refusal out of the pre-flight no longer holds and should be re-measured")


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
