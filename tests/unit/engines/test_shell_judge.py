"""SHMESH-176: the finished meshes are judged by what the eye sees (triangles, knots, irregular nodes), the hard gates
first - never by a proxy before the quality passes."""
from types import SimpleNamespace

import numpy as np

from meshpipeline.engines.gmsh import shell_adapter as SA
from meshpipeline.engines.gmsh import shell_features as SF


def _grid(n: int = 6, trias_at: tuple = ()) -> SimpleNamespace:
    """An n x n grid of unit quads; the quads at `trias_at` (cell indices) each cut into two triangles."""
    xyz = np.array([[i, j, 0.0] for j in range(n + 1) for i in range(n + 1)], dtype=float)
    Q, T = [], []
    for j in range(n):
        for i in range(n):
            a, b = j * (n + 1) + i, j * (n + 1) + i + 1
            c, d = b + n + 1, a + n + 1
            if j * n + i in trias_at:
                T += [[a, b, c], [a, c, d]]
            else:
                Q.append([a, b, c, d])
    return SimpleNamespace(xyz=xyz, quads=np.array(Q, dtype=np.int64).reshape(-1, 4),
                           trias=np.array(T, dtype=np.int64).reshape(-1, 3), n_elements=len(Q) + len(T))


def _fig(**kw) -> dict:
    base = {"invalid": 0, "solver_past": 0, "outer_past": 0, "elements": 1000, "trias": 10, "knots": 0,
            "irregular_per100": 3.0}
    return {**base, **kw}


def test_look_figures_counts_knots_not_lone_triangles():
    lone = SF.look_figures(_grid(8, trias_at=(0, 63)), 1.0)             # two pairs far apart: no knot
    assert lone["trias"] == 4 and lone["knots"] == 0
    knot = SF.look_figures(_grid(8, trias_at=(27, 28)), 1.0)            # two cut cells side by side: one knot of 4
    assert knot["trias"] == 4 and knot["knots"] == 4
    clean = SF.look_figures(_grid(8), 1.0)
    assert clean == {"elements": 64, "trias": 0, "knots": 0, "irregular_per100": 0.0}


def test_gates_come_before_the_look():
    assert SA._judge_better(_fig(trias=50), _fig(trias=0, invalid=1)) == "a valid mesh, every hole on its CAD line"
    assert SA._judge_better(_fig(trias=50), _fig(trias=0, solver_past=1)).startswith("fewer elements past the solver")
    assert SA._judge_better(_fig(trias=50), _fig(trias=0, outer_past=1)) == "nothing past your outer limits"
    # (both past an outer limit: the look decides)
    assert SA._judge_better(_fig(trias=5, outer_past=3), _fig(trias=40, outer_past=1)) == "fewer triangles"


def test_triangles_then_knots_then_irregular_nodes():
    assert SA._judge_better(_fig(trias=9), _fig(trias=30)) == "fewer triangles"
    assert SA._judge_better(_fig(trias=30), _fig(trias=9)) is None
    # (within the tie: knots, then irregular nodes, then the plain triangle count)
    assert SA._judge_better(_fig(trias=11, knots=0), _fig(trias=10, knots=5)) == "fewer triangles in knots"
    assert SA._judge_better(_fig(trias=11, irregular_per100=2.0), _fig(trias=10)) == "fewer irregular nodes"
    assert SA._judge_better(_fig(trias=9), _fig(trias=10)) == "fewer triangles"
    assert SA._judge_better(_fig(), _fig()) is None


def _sliver_lim():
    from meshpipeline.engines import shell_quality as SQ

    return SQ.InForce(hard=SQ.NASTRAN_LIMITS, aims=(("tria", "min_angle_tria", ">=", 30.0, 20.0, 0.05),))


def test_a_sliver_beside_a_quad_is_cut_again_where_it_lies():
    from meshpipeline.engines import shell_repair as REP

    # (a hole rim's sliver A-C-B, 15 degrees at A, under the quad A-B-Q-P across its long edge)
    xyz = np.array([[-4.4, 2.1, 0], [-1.77, 1.77, 0], [0, 2.5, 0], [0, 5.2, 0], [-4.0, 5.0, 0]], dtype=float)
    A, C, B, Qn, P = range(5)
    lim = _sliver_lim()
    before = REP._spot_score(xyz, [[A, B, Qn, P]], [[A, C, B]], lim)
    assert before[0] == 1
    Q, T, qf, tf, src, spots = REP.mend_spots(xyz, [[A, B, Qn, P]], [[A, C, B]], ["Mid_3"], ["Mid_3"], lim)
    assert len(spots) == 1 and len(Q) == 1 and len(T) == 1          # (never more triangles)
    assert REP._spot_score(xyz, Q.tolist(), T.tolist(), lim)[0] == 0
    assert sorted(set(Q.ravel().tolist()) | set(T.ravel().tolist())) == [0, 1, 2, 3, 4]   # (no node moved or lost)
    assert sorted(src) == [0, 1] and qf == ["Mid_3"] and tf == ["Mid_3"]


def test_a_spot_on_another_face_or_with_nothing_better_stays():
    from meshpipeline.engines import shell_repair as REP

    xyz = np.array([[-4.4, 2.1, 0], [-1.77, 1.77, 0], [0, 2.5, 0], [0, 5.2, 0], [-4.0, 5.0, 0]], dtype=float)
    Q, T, _qf, _tf, _src, spots = REP.mend_spots(xyz, [[0, 2, 3, 4]], [[0, 1, 2]], ["Mid_2"], ["Mid_3"],
                                                 _sliver_lim())
    assert not spots and T.tolist() == [[0, 1, 2]]
