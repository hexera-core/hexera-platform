"""SHMESH-100b: the extra quality passes stop after passes that leave every line as the run's line would say it, and a
pass that changed a figure is said with that figure."""
from __future__ import annotations

from meshpipeline.engines import shell_progress as PROG
from meshpipeline.engines.gmsh import shell_quality_passes as QP

LINES = [{"name": "worst warpage", "bound": 15.0, "deg": True, "kind": "ours", "id": "warp_deg"},
         {"name": "worst quad angle", "bound": 135.0, "deg": True, "kind": "ours", "id": "max_angle_quad"},
         {"name": "worst skew", "bound": 45.0, "deg": True, "kind": "ours", "id": "skew_deg"}]


def _summ(*worst_n):
    return [{"past": True, "n": n, "worst": w} for w, n in worst_n]


def test_a_pass_that_changes_nothing_shown_is_the_same():
    a = _summ((30.31, 213), (146.77, 40), (52.0, 300))
    b = _summ((30.27, 212), (146.81, 40), (52.0, 299))   # (one fewer past of 10,000, the worst the same to a tenth)
    assert QP._shown(a, LINES, 10_000) == QP._shown(b, LINES, 10_000)
    assert QP._shown(a, LINES, 10_000) != QP._shown(_summ((30.1, 212), (146.81, 40), (52.0, 299)), LINES, 10_000)
    # (a line further down that changed as read is a change too)
    assert QP._shown(a, LINES, 10_000) != QP._shown(_summ((30.31, 213), (146.77, 40), (49.5, 180)), LINES, 10_000)
    assert QP.SAME_RUN == 2


def test_a_pass_is_said_with_the_figure_it_changed():
    before = _summ((30.31, 213), (146.77, 40), (52.0, 300))
    after = _summ((30.31, 213), (146.77, 40), (49.5, 180))
    assert PROG.pass_line(LINES, after, before, 10_000) == 2
    assert PROG.pass_line(LINES, after, after, 10_000) == 0             # (nothing changed: the first still past)
    assert PROG.pass_line(LINES, after, None, 10_000) == 0
    inside = [{"past": False, "n": 0, "worst": 10.0}] * 3
    assert PROG.pass_line(LINES, inside, before, 10_000) is None
