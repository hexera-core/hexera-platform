"""LAD-cfd-tmp84: a sharp edge's layers end before the edge (prism_layers)."""
import numpy as np

from meshpipeline.engines.bodyfit import prism_layers as PL


def _check(real_skew, flat_skew, edges):
    fc = PL._FaceCheck()
    z = np.zeros_like(real_skew)
    fc.real = [z, real_skew, np.zeros((0, 0)), np.zeros((0, 0))]
    fc.flat = [z, flat_skew, np.zeros((0, 0)), np.zeros((0, 0))]
    fc.e = np.asarray(edges, np.int64)
    return fc


def test_only_faces_skewed_by_the_angle_alone_pick_their_edge():
    # three side faces over three edges, two levels: skewed at any height / skewed only by the height / fine
    real = np.array([[5.0, 4.5, 2.0], [6.0, 4.6, 2.1]])
    flat = np.array([[5.0, 1.0, 2.0], [5.9, 1.1, 2.0]])
    fc = _check(real, flat, [[0, 1], [2, 3], [4, 5]])
    assert fc.sharp_edges().tolist() == [[0, 1]]
    assert _check(np.zeros((0, 0)), np.zeros((0, 0)), np.zeros((0, 2))).sharp_edges().shape == (0, 2)


def test_record_counts_runs_and_says_where():
    V = np.array([[0.0, 0, 0], [1, 0, 0], [2, 0, 0], [10, 0, 0], [10, 0.5, 0]])
    se = np.array([[0, 1], [1, 2], [3, 4]])
    nodes = np.zeros(len(V), bool)
    nodes[[0, 1, 2, 3, 4]] = True
    rec: dict = {}
    PL._sharp_edge_record(V, se, nodes, rec)
    assert rec["sharp_edge_rule"] == PL.RULE_SHARP_EDGE and rec["sharp_edge_nodes"] == 5
    assert rec["sharp_edge_mm"] == 2.5 and rec["sharp_edge_runs"] == 2
    assert rec["sharp_edge_places_mm"][0] == [1.0, 0.0, 0.0]
    assert "2.5 mm of sharp edges (2 places" in rec["sharp_edge_words"] and "near 1, 0, 0 mm" in rec["sharp_edge_words"]
