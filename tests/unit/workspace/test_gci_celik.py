# Responsibility: Verify compute_gci against the worked example of Celik et al. (2008), J. Fluids Eng. 130, 078001,
#   Table 1, and its refusals in plain words.
from __future__ import annotations

import pytest

from meshpipeline.application.gci import GciError, cell_size, compute_gci, relative_sizes

# Celik et al. (2008) Table 1, first column: the dimensionless reattachment length of a 2D backward-facing step on
# 18,000 / 8,000 / 4,500 cells (so h = (A / N)^(1/2) and r21 = 1.5, r32 = 1.333).
CELLS = (18_000, 8_000, 4_500)
PHI = (6.063, 5.972, 5.863)


def _sig(x: float, n: int = 3) -> float:
    return float(f"{x:.{n}g}")


def test_the_worked_example_matches_to_three_digits():
    g = compute_gci(PHI, relative_sizes(CELLS, dims=2))
    assert _sig(g.r21) == 1.5 and _sig(g.r32) == 1.33
    assert _sig(g.order) == 1.53                      # p
    assert _sig(g.extrapolated, 5) == 6.1685          # phi_ext^21 (the paper gives 6.1685)
    assert _sig(100 * g.approx_error_21, 2) == 1.5    # e_a^21 = 1.5 %
    assert _sig(100 * g.extrap_error_21, 2) == 1.7    # e_ext^21 = 1.7 %
    assert _sig(100 * g.gci_fine, 2) == 2.2           # GCI_fine^21 = 2.2 %
    assert not g.oscillating and g.notes == []


def test_the_order_of_the_meshes_given_does_not_matter():
    h = relative_sizes(CELLS, dims=2)
    a = compute_gci(PHI, h)
    b = compute_gci(tuple(reversed(PHI)), tuple(reversed(h)))
    assert a.order == pytest.approx(b.order) and a.gci_fine == pytest.approx(b.gci_fine)


def test_h_from_a_measured_volume_gives_the_same_answer_as_relative_sizes():
    h = [cell_size(cells=n, area=1.8e6, dims=2) for n in CELLS]
    assert compute_gci(PHI, h).order == pytest.approx(compute_gci(PHI, relative_sizes(CELLS, dims=2)).order)


def test_oscillating_numbers_are_said_to_be_only_indicative():
    g = compute_gci((6.0042, 5.9624, 6.0909), relative_sizes(CELLS, dims=2))
    assert g.oscillating
    assert any("oscillatory" in n for n in g.notes)


def test_a_ratio_below_1_3_is_said():
    g = compute_gci((1.00, 0.98, 0.95), [1.0, 1.1, 1.21])
    assert any("below 1.3" in n for n in g.notes)


@pytest.mark.parametrize(("values", "h", "words"), [
    ((1.0, 2.0), (1.0, 2.0), "exactly three meshes"),
    ((1.0, 1.0, 2.0), (1.0, 1.5, 2.0), "same number"),
    ((1.0, 2.0, 3.0), (1.0, 1.0, 2.0), "three different sizes"),
    ((1.0, 2.0, 3.0), (1.0, 2.0), "one solver number for each mesh"),
])
def test_numbers_that_cannot_give_a_gci_are_refused_in_words(values, h, words):
    with pytest.raises(GciError, match=words):
        compute_gci(values, h)


def test_no_volume_means_no_cell_size():
    assert cell_size(cells=1000, volume=None) is None
    assert cell_size(cells=1000, volume=8000.0) == pytest.approx(2.0)
