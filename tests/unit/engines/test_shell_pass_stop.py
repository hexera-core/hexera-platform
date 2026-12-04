"""SHMESH-100b: the extra quality passes stop after passes that leave every line's worst figure as the run shows it."""
from __future__ import annotations

from meshpipeline.engines.gmsh import shell_quality_passes as QP


def _summ(*worst_n):
    return [{"past": True, "n": n, "worst": w} for w, n in worst_n]


def test_a_pass_that_changes_no_shown_figure_is_the_same():
    a = _summ((30.31, 213), (146.77, 40))
    b = _summ((30.27, 209), (146.81, 38))            # (fewer past, the worst the same to a tenth)
    assert QP._shown(a) == QP._shown(b)
    assert QP._shown(a) != QP._shown(_summ((30.1, 209), (146.81, 38)))
    assert QP.SAME_RUN == 2 and QP.SAME_DIGITS == 1
