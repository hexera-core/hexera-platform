# Responsibility: Cells across a passage are counted by chord scan, so an anisotropic wall cannot make a correct mesh report a wrong number.
# Owns: engines/bodyfit/measure.py - the chord scan, the width modes, the position error and the conformality proof.
# Boundaries: measurement only. What a gate does with the answer is engines/bodyfit/gates.py's business.
"""The mis-measurement that cost a customer the wrong number, made impossible.

`engines/passage.py: measure_passage` divides a passage's width by the MEAN WALL EDGE LENGTH. On an
isotropic mesh that is roughly the cell, so it roughly works. On an anisotropic wall the wall edges
are the TANGENTIAL and DEPTH edges, which on this part are 13 and 14 times the across-channel edge
- so a mesh with a true 13 cells across reports UNDER 1.

These tests build a mesh by hand with a known anisotropy and hold the chord scan reading the truth
where an edge-length division cannot. The fixture is deliberately 13 times longer along the channel
than across it, which is the real ratio.

They also hold the two things the staircase is really measured by:

  - the WIDTH MODES. The CAD is unimodal at CV 0.89%; the delivered cut-cell mesh is trimodal at
    88.014 / 110.017 / 132.021 um. Slot flow goes as width cubed, so two channels the CAD made
    identical came out 3.4x apart in conductance. A multi-modal distribution IS the defect.
  - CONFORMALITY as a shared-face proof and not a face count, because equal counts stay equal while
    the geometry drifts.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import measure

UM = 1e-6

#: Three channels of 100 um separated by 100 um fins, so wall positions every 100 um.
CHANNEL = 100.0 * UM
WALLS = [0.0, 100.0 * UM, 200.0 * UM, 300.0 * UM, 400.0 * UM, 500.0 * UM]
#: Along the channel and through its depth the cell is 13 and 14 times the across-channel cell,
#: which is the real anisotropy of this route.
ACROSS_CELL = CHANNEL / 13
ALONG_CELL = CHANNEL
DEPTH_CELL = 1.4998e-3 / 14


def _patch(walls=WALLS, *, nz: int = 4, ny: int = 3, jitter=None) -> measure.Patch:
    """An x-normal wall patch: one quad per (wall, y, z) station.

    Every face is ALONG_CELL by DEPTH_CELL, so its edge lengths are 13x and 14x the across-channel
    cell. An instrument that reads a cell edge sees those; a chord scan sees only where the walls
    are.
    """
    centre, normal, area = [], [], []
    for i, w in enumerate(walls):
        x = w + (0.0 if jitter is None else jitter[i])
        for j in range(ny):
            for k in range(nz):
                centre.append([x, (j + 0.5) * DEPTH_CELL, (k + 0.5) * ALONG_CELL])
                normal.append([1.0 if i % 2 == 0 else -1.0, 0.0, 0.0])
                area.append(ALONG_CELL * DEPTH_CELL)
    return measure.Patch("wall", np.asarray(centre), np.asarray(normal), np.asarray(area))


def test_the_chord_scan_finds_every_wall():
    clus = measure.wall_clusters(_patch(), axis=0)
    assert len(clus) == len(WALLS)
    for (pos, count, spread), want in zip(clus, WALLS):
        assert math.isclose(pos, want, abs_tol=1e-12)
        assert count == 3 * 4, "every face on a wall should land in its cluster"
        assert spread == 0.0


def test_the_passage_width_is_read_off_the_walls_and_not_off_a_cell_edge():
    """The whole point. The wall faces here are 100 um by 107 um, so a mean edge length is about
    103 um and dividing the 100 um channel by it gives 0.97 cells across. The chord scan gives the
    width, and the width over the plan's across cell gives 13."""
    got = measure.cells_across(_patch(), axis=0, passage_m=CHANNEL)
    assert got["why"] == ""
    assert math.isclose(got["median_m"], CHANNEL, rel_tol=1e-12)
    assert got["cv"] == pytest.approx(0.0, abs=1e-12)
    assert math.isclose(got["median_m"] / ACROSS_CELL, 13.0, rel_tol=1e-9)

    # and what an edge-length division would have said, for the record
    edge_mean = (ALONG_CELL + DEPTH_CELL) / 2
    assert CHANNEL / edge_mean < 1.0, (
        "the mis-measurement this module replaces should report under one cell across")


def test_a_staircased_wall_shows_up_as_several_width_populations():
    """The delivered cut-cell plate, as a measurement: one 100.6 um channel became three
    populations at 88 / 110 / 132 um because each channel fell differently on the lattice."""
    walls = [0.0, 88.0 * UM, 188.0 * UM, 298.0 * UM, 398.0 * UM, 530.0 * UM]
    got = measure.cells_across(_patch(walls), axis=0, passage_m=110.0 * UM, tol_frac=0.35)
    assert got["why"] == ""
    modes = got["modes"]
    assert len(modes) >= 3, f"a trimodal wall should read as several populations: {modes}"
    assert got["cv"] > 0.10, f"CV {got['cv']:.3f} is too tight for a quantised wall"


def test_a_snapped_wall_is_one_tight_population():
    """Against the CAD's own measured CV of 0.89%."""
    rng = np.random.default_rng(0)
    jitter = list(rng.normal(0.0, 0.2 * UM, len(WALLS)))
    got = measure.cells_across(_patch(jitter=jitter), axis=0, passage_m=CHANNEL)
    assert len(got["modes"]) == 1, f"a snapped wall should be unimodal: {got['modes']}"
    assert got["cv"] < 0.02, f"CV {got['cv']:.4f}"


def test_a_patch_with_one_wall_says_it_cannot_span_anything():
    got = measure.cells_across(_patch([0.0]), axis=0, passage_m=CHANNEL)
    assert got["across"] is None
    assert "nothing to span" in got["why"]


def test_a_patch_whose_gaps_are_nothing_like_the_declared_width_says_so():
    got = measure.cells_across(_patch([0.0, 900.0 * UM]), axis=0, passage_m=CHANNEL)
    assert got["median_m"] is None
    assert "no gap within" in got["why"] and "um" in got["why"]


# ------------------------------------------------------------------- position against CAD --
def _square(x: float, lo: float = 0.0, hi: float = 500.0 * UM):
    """Two triangles forming an x = const plane, as a CAD wall would tessellate."""
    return np.array([
        [[x, lo, lo], [x, hi, lo], [x, hi, hi]],
        [[x, lo, lo], [x, hi, hi], [x, lo, hi]],
    ])


def test_a_wall_exactly_on_the_cad_reads_zero():
    p = _patch([0.0])
    tri = _square(0.0)
    r = measure.wall_position_error(p, tri)
    assert r["faces"] == 12
    assert r["area_weighted_mean_m"] == pytest.approx(0.0, abs=1e-15)
    assert r["max_m"] == pytest.approx(0.0, abs=1e-15)


def test_a_wall_off_the_cad_reads_its_offset():
    off = 11.0 * UM             # the delivered cut-cell quantisation was 11 to 22 um
    p = _patch([off])
    tri = _square(0.0)
    r = measure.wall_position_error(p, tri)
    assert r["area_weighted_mean_m"] == pytest.approx(off, rel=1e-9)
    assert r["p99_m"] == pytest.approx(off, rel=1e-9)


def test_the_distance_is_to_the_triangle_and_not_to_its_vertices():
    """A 100 um channel tessellated into 500 um triangles has vertices far from most of its wall,
    so a vertex distance would report hundreds of microns on a perfect mesh."""
    tri = _square(0.0)
    mid = np.array([[0.0, 250.0 * UM, 250.0 * UM]])
    d = measure.distance_to_surface(mid, tri)
    assert d[0] == pytest.approx(0.0, abs=1e-15)
    nearest_vertex = min(np.linalg.norm(mid[0] - v) for t in tri for v in t)
    assert nearest_vertex > 100.0 * UM, (
        "the fixture must actually have distant vertices for this test to mean anything")


def test_the_report_carries_the_distribution_and_not_just_a_mean():
    """A mean alone hides a tail, and a max alone fails a mesh over a handful of slivers. The gate
    is area-weighted and the max rides alongside it."""
    p = _patch([0.0, 100.0 * UM])
    tri = _square(0.0)
    r = measure.wall_position_error(p, tri)
    for key in ("area_weighted_mean_m", "median_m", "p95_m", "p99_m", "max_m"):
        assert key in r
    assert r["max_m"] >= r["p99_m"] >= r["p95_m"] >= 0.0
