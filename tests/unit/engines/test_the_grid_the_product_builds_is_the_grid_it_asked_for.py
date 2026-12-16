# Responsibility: The cell a body-fitted plan reports is the cell blockMesh builds, and what holds that true in `src/` is construction and not a refusal.
# Owns: the guard that replaces `plan.refuse_for_grid_fit` - `geometry.compose`'s commensurate pass, driven over a real surface.
# Boundaries: the grid fit only. What each axis's error COSTS is recorded at `plan.commensurate_domain`; the price tables are the castellated-price test's business.
"""`plan.refuse_for_grid_fit` had no caller anywhere in `src/`, and the state it refused is
unreachable through the product's own path. This is what replaces it.

THE RULE: the cell a plan reports must be the cell the mesh has. `blockMesh` takes an INTEGER
division count and divides the DOMAIN by it, so a domain that is not a whole number of background
cells delivers a cell nobody asked for - which is how `13.00 cells across` came to be published for
a mesh that delivers 12.00.

WHAT ENFORCES IT, measured through `geometry.compose` on 16 Dec 2026 rather than argued:

    plan built through compose            x error      y error      z error
    the ladder (surface_levels=0)              0            0            0
    castellated (surface_levels=4)             0            0            0

Zero to seventeen significant digits, not "within a bar". It cannot be otherwise: the background a
plan is built on does not depend on its domain (`plan_for_passages` reads the target off the part
and sizes the background from `metal_cell_m`; `plan_castellated` takes `wall_cell * 2 ** levels`),
and `compose` grows the domain onto exactly `n * background` before building the plan it returns.

AND THE SAME CALL IS WHAT MAKES THE TEST FALSIFIABLE. With `commensurate_domain` neutered to the
identity, the same part through the same `compose` comes back at

    the ladder        x +8.3333%   y -27.0833%   z +0.0000%   and 12.0000 cells across, asked 13
    castellated       x +0.0000%   y +45.8333%   z -25.0000%

so the assertions below are not vacuous and they name the one call they rest on. If that call ever
leaves `compose`, these fail with the figures above and a refusal has to come back with it.
"""
from __future__ import annotations

import struct
from pathlib import Path

import pytest

from meshpipeline.engines.bodyfit import driver as D
from meshpipeline.engines.bodyfit import geometry as GEO
from meshpipeline.engines.bodyfit import plan as PL

# #
# a surface the product really reads: channel walls normal to x, a floor and a ceiling normal to y
# #
PITCH = 100e-6
N_WALLS = 12
X1 = N_WALLS * PITCH
Y1 = 300e-6
Z1 = 2.0e-3


def _quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def _surface(path: Path) -> None:
    tris: list = []
    for k in range(N_WALLS + 1):
        x = k * PITCH
        tris += _quad((x, 0.0, 0.0), (x, Y1, 0.0), (x, Y1, Z1), (x, 0.0, Z1))
    for y in (0.0, Y1):
        tris += _quad((0.0, y, 0.0), (X1, y, 0.0), (X1, y, Z1), (0.0, y, Z1))
    out = bytearray(b"\0" * 80) + struct.pack("<I", len(tris))
    for t in tris:
        # NULL FACET NORMALS, as the customer's own fluid.stl stores all 52,334 of its normals.
        out += struct.pack("<3f", 0.0, 0.0, 0.0)
        for v in t:
            out += struct.pack("<3f", *v)
        out += b"\0\0"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


#: The coolant extraction record `driver.drive` hands straight to `compose`.
REC = {"narrowest_m": PITCH, "volume_m3": X1 * Y1 * Z1, "passages": N_WALLS,
       "wetted_area_m2": 0.0,
       "scales": {"fine": {"lo": [0.0, 0.0, 0.0], "hi": [X1, Y1, Z1], "width_m": PITCH}},
       "domain": {"bbox_min_m": [-200e-6, -100e-6, -200e-6],
                  "bbox_max_m": [X1 + 200e-6, Y1 + 100e-6, Z1 + 200e-6]}}


def _composed(tmp_path: Path, *, levels: int = 0):
    stl = tmp_path / "fluid.stl"
    _surface(stl)
    return GEO.compose(REC, stl, cells_across=D.cells_across_for(D.DEFAULT_FIDELITY),
                       surface_levels=levels)


# ------------------------------------------------- the product's own path, driven at both recipes
@pytest.mark.parametrize("levels", [0, 4], ids=["the-ladder", "castellated"])
def test_a_plan_the_product_builds_delivers_exactly_the_cell_it_asked_for(tmp_path, levels):
    """THE HEADLINE, and the reason the refusal is deleted rather than wired: there is no error
    left for it to judge. Every axis, both recipes, to the last bit."""
    composed = _composed(tmp_path, levels=levels)
    for name, asked, got, err in composed.plan.grid_fit():
        # 0.0 on this part, and the bound is one float ulp rather than a bar: a real miss is
        # 1e-4 at best (the plate's y is -0.39%) and the clamp arm below is -12.5%.
        assert abs(err) <= 2.3e-16, (
            f"axis {name} asked {asked * 1e6:.6f} um and gets {got * 1e6:.6f} um ({err:+.17g}) - "
            f"the domain no longer divides onto this background, so the plan is quoting a cell "
            f"the mesh does not have")
    # and the count the customer is quoted is the one the mesh delivers, which is what the error
    # above used to spoil
    assert composed.plan.cells_across(composed.across_passage_m) == pytest.approx(
        D.cells_across_for(D.DEFAULT_FIDELITY), abs=1e-9)


def test_the_commensurate_pass_is_what_holds_it_and_nothing_else(tmp_path, monkeypatch):
    """FALSIFIABILITY, driven. Neuter `commensurate_domain` and the same part through the same
    `compose` quotes a cell it does not have - x +8.3333% and y -27.0833% on the ladder, y +45.8333%
    and z -25.0000% castellated - and reports 13 cells across a passage the mesh gives 12.0000.

    This is the test's own refutation: if the commensurate pass ever leaves `compose`, the test
    above fails and this one says what was holding it up.
    """
    monkeypatch.setattr(PL, "commensurate_domain", lambda domain, axes, **kw: domain)
    ladder = _composed(tmp_path, levels=0)
    worst = max(abs(e) for _n, _a, _g, e in ladder.plan.grid_fit())
    assert worst > 0.01, (
        "with the commensurate pass gone the plan still delivers its asked cell, so this part no "
        "longer exercises the pass and the guard above proves nothing")
    assert ladder.plan.cells_across(ladder.across_passage_m) == pytest.approx(12.0, abs=0.01), (
        "12.00 across where 13 was asked - the published-versus-delivered defect itself")


def test_a_domain_thinner_than_one_background_cell_is_still_exact():
    """THE CLAMP ARM, which is the one way a castellated plan could still miss. `plan_castellated`
    takes ONE blockMesh row where `wall_cell * 2 ** levels` does not fit the domain, and says so in
    its notes: the delivered plate's own 845.4286 um depth cell at 4 levels asks for a 13526.9 um
    background in an 11.836 mm window, which is -12.5000% on that axis.

    `commensurate_domain` closes that too, because `n` floors at ONE and the domain grows to
    exactly one background cell: 11.836 -> 13.526857 mm of y and 3.200 -> 4.799987 mm of z, and the
    fit comes back exact. So no plan `compose` builds can reach the clamp with an error on it.
    """
    wall = (7.557093390578391e-06, 0.0008454285560209881, 9.999972375227909e-05)
    window = PL.Box("window", (0.0, 0.0, 0.0), (0.003869, 0.011836, 0.0032))
    raw = PL.plan_castellated(window, wall_cell_m=wall, levels=4)
    assert any(abs(e) > 0.1 for _n, _a, _g, e in raw.grid_fit()), (
        "the raw window is supposed to be clamped on its depth axis")
    assert any("blockMesh takes ONE row" in n for n in raw.notes)

    moved = PL.commensurate_domain(window, raw.axes)
    held = PL.plan_castellated(moved, wall_cell_m=wall, levels=4)
    for name, asked, got, err in held.grid_fit():
        assert abs(err) < 1e-15, f"axis {name}: {asked!r} -> {got!r} ({err:+.17g})"
    assert held.divisions()[1] == 1, "one row of background through the depth, as the note says"
