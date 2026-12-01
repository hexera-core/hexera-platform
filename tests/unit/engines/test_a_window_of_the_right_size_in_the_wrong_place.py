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


def test_how_much_of_each_thing_each_window_holds():
    typed = P.surface_coverage(TYPED, {"coolant": FIN, "chip": CHIP})
    meas = P.surface_coverage(MEASURED, {"coolant": FIN, "chip": CHIP})
    assert typed["coolant"] == pytest.approx(0.2081, abs=5e-4)
    assert meas["coolant"] == pytest.approx(1.0, abs=1e-6)
    # The die reaches past the fin field on both axes - x -7.83 to 62.17 against the field's
    # -5.93 to 51.77, and z 2.60 to 81.22 against 16.91 to 66.91 - so even the right window holds
    # only half of it. That is the part, not a mistake: the die extends past the cooled area.
    assert meas["chip"] == pytest.approx(0.5243, abs=5e-4)
    assert typed["chip"] < 0.25


def test_coverage_ignores_depth_on_purpose():
    # Every proven run on this route cuts the chip in y - the die is 3.549 mm thick and the domain
    # is 3.428 mm tall. A volume fraction would report every correct window as a failure.
    tall = P.Box("window", (-5.9275e-3, 0.0, 16.9096e-3), (51.7744e-3, 1.0, 66.9096e-3))
    flat = P.Box("window", (-5.9275e-3, 19.6e-3, 16.9096e-3), (51.7744e-3, 19.7e-3, 66.9096e-3))
    assert (P.surface_coverage(tall, {"coolant": FIN})["coolant"]
            == P.surface_coverage(flat, {"coolant": FIN})["coolant"])


def test_a_window_that_misses_entirely_is_refused_rather_than_dividing_by_zero():
    away = P.Box("window", (0.2, 19.6817e-3, 0.2), (0.3, 23.11e-3, 0.3))
    cov = P.surface_coverage(away, {"coolant": FIN})
    assert cov["coolant"] == 0.0
    assert "0.00%" in P.refuse_for_surface_coverage(away, {"coolant": FIN})


def _window_holding(fraction):
    """A window holding exactly `fraction` of the fin field in x and all of it in z."""
    span = FIN[1][0] - FIN[0][0]
    return P.Box("window", (FIN[1][0] - fraction * span, 19.6817e-3, 16.9096e-3),
                 (FIN[1][0], 23.11e-3, 66.9096e-3))


def test_a_window_is_allowed_to_be_a_window_and_the_floor_is_half():
    # The floor is a floor, not a demand for the whole part: every proven run on this route is a
    # window. So the boundary is pinned from both sides rather than asserted once, because a
    # strict comparison on a computed fraction refuses the exact-half case for a floating point
    # reason that has nothing to do with the mesh.
    assert P.MIN_SURFACE_HELD == 0.50
    for frac, refused in ((0.70, False), (0.5001, False), (0.50, False),
                          (0.4999, True), (0.30, True)):
        w = _window_holding(frac)
        cov = P.surface_coverage(w, {"coolant": FIN})
        assert cov["coolant"] == pytest.approx(frac, abs=1e-6), frac
        why = P.refuse_for_surface_coverage(w, {"coolant": FIN})
        assert bool(why) is refused, (frac, cov["coolant"], why[:80])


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
