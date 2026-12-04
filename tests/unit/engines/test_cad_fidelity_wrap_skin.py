# Responsibility: Verify LAD-cfd-tmp13 - a wrapped external wall is held to the outer skin the far field reaches through
# the gaps the wrap left open, and what the wrap sealed is counted and said once.
# Boundaries: engines/cad_fidelity.wrap_sealed and its helpers on synthetic surfaces; no mesher runs.
from __future__ import annotations

import numpy as np
import pytest

# #
# LAD-cfd-tmp13: a wrapped external wall is held to the outer skin
# #

def test_the_closing_gap_is_read_only_off_a_wrapped_delivery():
    from meshpipeline.engines import cad_fidelity as F
    assert F.wrap_closing_gap_m({"quality": {"wrap": {"wrapped": True, "sealed_gap_mm": 3.38}}}) == pytest.approx(
        0.00338)
    assert F.wrap_closing_gap_m({"quality": {"wrap": {"sealed_gap_mm": 3.38}}}) == 0.0
    assert F.wrap_closing_gap_m({"quality": {}}) == 0.0 and F.wrap_closing_gap_m(None) == 0.0


def test_the_sealed_gaps_are_told_once_in_plain_words():
    from meshpipeline.engines import cad_fidelity as F
    said = F.sealed_words({"places": 3, "closed_off_share": 0.162, "widest_gap_mm": 3.1})
    assert "closed 3 gaps" in said and "about 3.1 mm" in said and "closed off" in said and "16.2%" in said
    assert F.sealed_words({"places": 0, "closed_off_share": 0.0}) == ""
    q = {"wrap": {"words": "Built on a wrapped surface."}}
    rec = {"wrap_sealed": {"words": said}}
    F.tell_wrap_sealed(q, rec)
    F.tell_wrap_sealed(q, rec)
    assert q["wrap"]["words"].count(said) == 1 and q["wrap"]["words"].startswith("Built on a wrapped surface.")


def _hollow_box_with_a_slit_under_its_lid(slit: float):
    """A hollow box of six slabs 0.1 thick (1 across), its lid raised `slit` over the walls: the inside is reached
    only through that slit all round."""
    pv = pytest.importorskip("pyvista")
    from meshpipeline.engines import cad_fidelity as F
    top = 0.9 + slit
    slabs = [(0, 1, 0, 1, 0, 0.1), (0, 0.1, 0, 1, 0.1, 0.9), (0.9, 1, 0, 1, 0.1, 0.9), (0.1, 0.9, 0, 0.1, 0.1, 0.9),
             (0.1, 0.9, 0.9, 1, 0.1, 0.9), (0, 1, 0, 1, top, top + 0.1)]
    m = pv.Box(bounds=slabs[0], level=3).triangulate()
    for b in slabs[1:]:
        m = m.merge(pv.Box(bounds=b, level=3).triangulate())
    m = m.extract_surface().triangulate()
    return F.Surface(np.asarray(m.points, dtype=float), np.asarray(m.faces).reshape(-1, 4)[:, 1:])


def test_a_gap_narrower_than_the_wrap_s_is_closed_off_and_counted_as_one_place():
    from meshpipeline.engines import cad_fidelity as F
    cad = _hollow_box_with_a_slit_under_its_lid(0.1)
    cell = 0.04                                            # the far field gets in through the slit at this grid...
    wet, rec = F.wrap_sealed(cad, cell, 0.3)               # ...and not once gaps under 0.3 are closed
    assert wet is not None, rec
    inside = np.array([[0.5, 0.5, 0.1], [0.1, 0.5, 0.5], [0.5, 0.5, 1.0]])
    outside = np.array([[0.5, 0.5, 0.0], [0.0, 0.5, 0.5], [0.5, 0.5, 1.1]])
    assert not np.asarray(wet(inside)).any()
    assert np.asarray(wet(outside)).all()
    assert rec["places"] == 1 and 0.2 < rec["closed_off_share"] < 0.7
    assert 0.0 < rec["widest_gap_mm"] <= 300.0 and rec["widest_gap_from_mm"] < rec["widest_gap_mm"]
    assert "closed 1 gap" in rec["words"] and rec["rule"] == F.RULE_WRAP_SKIN


def test_a_gap_wider_than_the_wrap_s_stays_open():
    from meshpipeline.engines import cad_fidelity as F
    cad = _hollow_box_with_a_slit_under_its_lid(0.4)
    wet, rec = F.wrap_sealed(cad, 0.04, 0.2)
    assert wet is not None and np.asarray(wet(np.array([[0.5, 0.5, 0.1]]))).all()
    assert rec["places"] == 0 and rec["closed_off_share"] == 0.0 and not rec["words"]


# #
# LAD-cfd-tmp17: a long thin CAD triangle is drawn by its length and its height
# #

def test_a_sliver_is_drawn_by_its_length_and_height_not_its_length_squared():
    from meshpipeline.engines import cad_fidelity as F
    sliver = np.array([[[0.0, 0.0, 0.0], [475.0, 0.0, 0.0], [200.0, 3.0, 0.0]]])
    A, al, ac, foot, n_al, n_ac, total = F._raster_rows(sliver, 1.0)
    P = F._raster_points(A, al, ac, foot, n_al, n_ac)
    assert len(P) <= total < 10_000                        # the old even split: about 452,000 points
    # every point of the triangle lies within about h/2 of a drawn point, and every drawn point on the triangle
    from scipy.spatial import cKDTree
    rng = np.random.default_rng(1)
    u = rng.random((5000, 2))
    u[u.sum(axis=1) > 1] = 1 - u[u.sum(axis=1) > 1]
    S = sliver[0, 0] + u[:, :1] * (sliver[0, 1] - sliver[0, 0]) + u[:, 1:] * (sliver[0, 2] - sliver[0, 0])
    assert cKDTree(P).query(S)[0].max() <= 0.6
    assert np.abs(P[:, 2]).max() == 0.0 and P[:, 1].min() >= -1e-9 and P[:, 1].max() <= 3.0 + 1e-9


def test_a_hollow_part_drawn_from_long_slivers_keeps_its_inside_skin_out_of_the_far_field():
    from meshpipeline.engines import cad_fidelity as F

    def box(lo, hi, inward=False):
        import itertools
        V = np.array(list(itertools.product(*zip(lo, hi))), float)
        T = V[np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6],
                        [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])]
        return T[:, ::-1] if inward else T
    # a 1 m long hull 0.1 m across, its skin 3 mm thick: every face a long sliver
    T = np.concatenate([box((0, 0, 0), (1.0, 0.1, 0.1)), box((0.003, 0.003, 0.003), (0.997, 0.097, 0.097), True)])
    cad = F.Surface(T.reshape(-1, 3), np.arange(3 * len(T)).reshape(-1, 3))
    drawn = F._drawn(cad, 0.0005)
    assert drawn is not None and drawn[2] < 0.0015      # millimetre voxels, not the old budget-coarsened grid
    skin = F.outer_skin(cad, 0.0005)
    on = np.asarray(skin(cad.centroids()))
    assert on[:12].all() and not on[12:].any()
