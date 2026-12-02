"""`span / (planes + 1)` answered 6.78 cells across a channel whose true count is 13.

MEASURED by an audit lane on a five-channel fluid region built at the plate's own lattice:

    cell_pitch(fluid region) -> planes 60, span 905.4617 um, pitch_m 14.843635 um, plateau 6 of 8,
                                why ""

and 100.6069 / 14.843635 = 6.7778 cells across. Nothing in the result said anything was wrong: the
tolerance plateau was satisfied 6 of 8 and `why`, the one field a caller checks, came back empty.

`internal_faces` finds cell boundaries and in a region mesh they stop at every wall, so the 60
planes are the 12 internal planes of each of 5 channels, while `span` comes from `read_points` and
covers the whole region including the fins. It is correct on the ROOT mesh, where the planes run the
full width, which is exactly why nobody caught it: the function is right for the mesh it was written
against and silently wrong for the smaller one you reach for when the root mesh will not fit in
memory. That is the mesh someone WILL reach for, because reading the root costs about 99 GB.
"""
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

CHANNEL = 100.6069e-6        # the plate's own passage, measured
CELL = 7.738989e-6           # the plate's own delivered x cell
FIN = 100.6068e-6


def feed(monkeypatch, planes, lo, hi, *, axis=0):
    """Make cell_pitch see exactly these plane positions over exactly this span."""
    planes = np.asarray(planes, dtype=float)
    cent = np.zeros((len(planes), 3))
    cent[:, axis] = planes
    unit = np.zeros((len(planes), 3))
    unit[:, axis] = 1.0
    pts = np.zeros((2, 3))
    pts[0, axis], pts[1, axis] = lo, hi
    monkeypatch.setattr(M, "internal_faces", lambda _p: (cent, unit, None))
    monkeypatch.setattr(M, "read_points", lambda _p: pts)


def uniform(n, lo, hi):
    """n planes that genuinely tile [lo, hi]: the root-mesh case."""
    pitch = (hi - lo) / (n + 1)
    return [lo + (i + 1) * pitch for i in range(n)]


def region_planes():
    """Five channels of 13 cells with fins between them: the region-mesh case, as measured."""
    out = []
    for k in range(5):
        start = k * (CHANNEL + FIN)
        out += [start + (j + 1) * CELL for j in range(12)]
    return out, 0.0, 5 * CHANNEL + 4 * FIN


# #
# the case that works must keep working
# #
def test_planes_that_tile_the_span_still_give_a_pitch(monkeypatch):
    lo, hi = 0.0, 805.1473e-6
    feed(monkeypatch, uniform(96, lo, hi), lo, hi)
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    assert r["why"] == "", r["why"]
    assert r["planes"] == 96
    assert r["pitch_m"] == pytest.approx((hi - lo) / 97)
    assert r["gap_over_pitch"] == pytest.approx(1.0, abs=1e-9)


def test_the_snaps_one_percent_wobble_does_not_trip_it(monkeypatch):
    # MEASURED on the engine's probe case: modal plane spacing 8.4724 um against a pitch of
    # 8.3869, 1% out, because the snap moves the planes without removing any. A check that refused
    # that would refuse every real mesh.
    lo, hi = 0.0, 805.1473e-6
    rng = np.random.default_rng(3)
    p = np.asarray(uniform(96, lo, hi))
    p = p + rng.normal(0.0, 0.01 * (hi - lo) / 97, size=p.shape)
    feed(monkeypatch, np.sort(p), lo, hi)
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    assert r["why"] == "", r["why"]
    assert r["pitch_m"] is not None
    assert r["gap_over_pitch"] < M.PLANE_TILE_MAX


# #
# the case that lied
# #
def test_a_region_mesh_is_refused_instead_of_answering_six_point_eight(monkeypatch):
    planes, lo, hi = region_planes()
    feed(monkeypatch, planes, lo, hi)
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    assert r["planes"] == 60, r["planes"]
    assert r["pitch_m"] is None, (
        f"a region mesh still answered {r['pitch_m']!r}, which is "
        f"{CHANNEL / r['pitch_m']:.4f} cells across a channel whose true count is 13")
    assert "do not tile" in r["why"]


def test_the_refusal_says_what_it_would_have_answered(monkeypatch):
    # So that a reader can tell this from a mesh that is merely unreadable, and can recognise the
    # number if they have already quoted it somewhere.
    planes, lo, hi = region_planes()
    feed(monkeypatch, planes, lo, hi)
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    span = hi - lo
    would = span / 61
    assert f"{would:.6g}" in r["why"], r["why"]
    assert pytest.approx(14.8436e-6, rel=1e-3) == would
    assert "interface patch" in r["why"], "the refusal does not say what to use instead"


def test_the_refusal_carries_the_measured_ratio(monkeypatch):
    planes, lo, hi = region_planes()
    feed(monkeypatch, planes, lo, hi)
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    assert r["gap_over_pitch"] > M.PLANE_TILE_MAX
    assert r["widest_gap_m"] > 0
    # the widest gap is the one that crosses a fin
    assert r["widest_gap_m"] == pytest.approx(FIN + CELL + CELL, rel=1e-6)
    assert f"{r['gap_over_pitch']:.4g}" in r["why"]


def test_one_wide_margin_at_the_end_is_enough_to_refuse(monkeypatch):
    # The planes can be perfectly even and still not tile the span, if they all sit at one end.
    lo, hi = 0.0, 1000e-6
    p = uniform(20, 0.0, 300e-6)
    feed(monkeypatch, p, lo, hi)
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    assert r["pitch_m"] is None
    assert "span's ends" in r["why"] or "do not tile" in r["why"]


# #
# the limit itself
# #
def test_just_inside_the_limit_is_accepted_and_just_outside_is_not(monkeypatch):
    lo, hi = 0.0, 1.0e-3
    n = 99
    pitch = (hi - lo) / (n + 1)
    for mult, expect_pitch in ((M.PLANE_TILE_MAX * 0.98, True),
                               (M.PLANE_TILE_MAX * 1.02, False)):
        # one gap widened to mult x pitch, the rest shrunk to keep the span
        gap = pitch * mult
        rest = (hi - lo - gap) / n
        p = [lo + rest]
        for i in range(1, n):
            p.append(p[-1] + (gap if i == n // 2 else rest))
        feed(monkeypatch, p, lo, hi)
        r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
        got = r["pitch_m"] is not None
        assert got is expect_pitch, (
            f"gap {mult:.3f}x pitch: expected pitch_m "
            f"{'set' if expect_pitch else 'None'}, ratio was {r['gap_over_pitch']:.4f}")


def test_the_two_fields_are_always_reported_even_on_a_refusal(monkeypatch):
    planes, lo, hi = region_planes()
    feed(monkeypatch, planes, lo, hi)
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    for k in ("widest_gap_m", "gap_over_pitch", "planes", "cells", "span_m", "scan", "plateau"):
        assert k in r, f"{k} is missing from a refusal, so the caller cannot see why"


# #
# ordering: the older refusal still comes first
# #
def test_a_count_that_never_settles_is_still_refused_for_that_reason(monkeypatch):
    # The plateau check must stay ahead of the tiling check, or the message names the wrong cause.
    rng = np.random.default_rng(7)
    lo, hi = 0.0, 1.0e-3
    p = np.sort(rng.uniform(lo, hi, 400))
    feed(monkeypatch, p, lo, hi)
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    assert r["pitch_m"] is None
    assert "never settled" in r["why"], r["why"]


def test_no_internal_faces_is_still_its_own_refusal(monkeypatch):
    monkeypatch.setattr(M, "internal_faces", lambda _p: (np.zeros((0, 3)), np.zeros((0, 3)), None))
    monkeypatch.setattr(M, "read_points", lambda _p: np.zeros((2, 3)))
    r = M.cell_pitch(Path("x"), 0, passage_m=CHANNEL)
    assert r["pitch_m"] is None
    assert "no internal faces" in r["why"]


def test_the_constant_records_why_it_is_two(monkeypatch):
    src = (ROOT / "src" / "meshpipeline" / "engines" / "bodyfit" / "measure.py").read_text(
        encoding="utf-8")
    i = src.index("PLANE_TILE_MAX")
    doc = src[max(0, i - 1400):i]
    assert "14.843635" in doc, "the measured wrong answer is not recorded next to the limit"
    assert "6.7778" in doc or "6.78" in doc
    assert "8.4724" in doc, "the 1% snap wobble that sets the floor is not recorded"
