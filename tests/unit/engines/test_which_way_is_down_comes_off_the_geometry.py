# Responsibility: The gravity vector in a conjugate case is read off the part's geometry, not hard-coded, and the dictionary names the axis it chose.
# Owns: solver_case.down_from_extent and the g dictionary it writes.
# Boundaries: the axis only. Every other number in the case stays blank, which test_the_case_is_wired_and_the_physics_is_blank holds.
"""The writer hard-coded `(0 0 -9.81)` and the first real customer's plate lies in the x-z plane.

Measured, from `clean_block.stl`: **177.500 x 41.836 x 101.000 mm**. So the plate's thickness is
**y**, 41.836 mm, and -z put buoyancy along its 101 mm WIDTH instead of through its thickness. The
writer's own comment invited the fix: "Turn it if the part stands another way."

THE THINNEST AXIS OF A PLATE IS THE ONE NORMAL TO IT, and a cold plate lies flat, so that is the
axis gravity acts along. It is an INFERENCE and it is stated as one: a vertically mounted plate
breaks it, which is why the written dictionary names the axis it chose and says it is turnable, and
why the derivation is a separate named function rather than a line inside the writer.

The default stays -z, so every case written before this is unchanged unless the axis is passed.
"""
from __future__ import annotations

from meshpipeline.engines.cfmesh_conjugate.solver_case import (
    DOWN_MINUS_Z,
    down_from_extent,
    write_solver_case,
)

MM = 1e-3
FLUID_TO_SOLID = "fluid_to_solid"
SOLID_TO_FLUID = "solid_to_fluid"
PATCHES = ({FLUID_TO_SOLID: 10, "inlet": 4, "outlet": 4}, {SOLID_TO_FLUID: 10, "wall_outer": 20})

#: The real plate, measured.
CORINTIS_EXTENT = (177.500 * MM, 41.836 * MM, 101.000 * MM)


def _g(tmp_path, **kw) -> str:
    write_solver_case(tmp_path, fluid_patches=PATCHES[0], solid_patches=PATCHES[1], **kw)
    return (tmp_path / "constant" / "g").read_text()


def test_the_real_plate_puts_down_through_its_thickness():
    axis, sign = down_from_extent(CORINTIS_EXTENT)
    assert (axis, sign) == (1, -1.0), (
        "the plate is 177.5 x 41.836 x 101.0 mm, so its thinnest axis is y and down is -y")


def test_a_plate_lying_the_other_way_gets_the_other_axis():
    assert down_from_extent((41.8 * MM, 177.5 * MM, 101.0 * MM))[0] == 0
    assert down_from_extent((177.5 * MM, 101.0 * MM, 41.8 * MM))[0] == 2


def test_the_default_is_still_minus_z_so_nothing_already_written_moves(tmp_path):
    assert DOWN_MINUS_Z == (2, -1.0)
    g = _g(tmp_path)
    assert "(0 0 -9.81)" in g
    assert "-z" in g


def test_the_real_plates_case_says_minus_y_and_says_it_is_turnable(tmp_path):
    g = _g(tmp_path, down=down_from_extent(CORINTIS_EXTENT))
    assert "(0 -9.81 0)" in g, g
    assert "-y is what the stage took as down" in g
    assert "Turn it if the part stands another way" in g, (
        "the inference must say it is one, because a vertically mounted plate breaks it")


def test_the_magnitude_is_untouched_whichever_axis_it_is(tmp_path):
    for extent in (CORINTIS_EXTENT, (41.8 * MM, 177.5 * MM, 101.0 * MM),
                   (177.5 * MM, 101.0 * MM, 41.8 * MM)):
        g = _g(tmp_path, down=down_from_extent(extent))
        assert g.count("9.81") == 1
        assert "-9.81" in g
        assert "dimensions      [0 1 -2 0 0 0 0]" in g


def test_a_cube_picks_an_axis_rather_than_raising(tmp_path):
    """A part with no thinnest axis is not an error - it is a part gravity cannot be inferred for,
    and the dictionary still names what it chose so a reader can turn it."""
    axis, sign = down_from_extent((10 * MM, 10 * MM, 10 * MM))
    assert axis in (0, 1, 2) and sign == -1.0
    g = _g(tmp_path, down=(axis, sign))
    assert "Turn it if the part stands another way" in g
