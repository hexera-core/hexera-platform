# Responsibility: Verify that route P's filler surface is judged crossed where gmsh's HXT would stop on it: a triangle whose far edge goes through a triangle it shares one corner with (a step side through the bare wall at a knife edge) is a crossing, the points gmsh names in its stop are read, and the columns there are lowered and the fill tried again a bounded number of times.
# Boundaries: pure numpy on synthetic triangles and a fake gmsh; no mesher.
from __future__ import annotations

import os

import numpy as np
import pytest
from tests.unit.engines.test_bodyfit_prism_layers import _grid

from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import prism_layers as PL


def _knife_edge_pair():
    # the edge of a thin plate: the bare wall triangle on one side (z = 0) and a step side from the other side that
    # shares its corner O and folds through it (its far edge goes from above the wall to below it)
    P = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.3, 0.3, 0.2], [0.3, 0.3, -0.2]])
    return P, np.array([[0, 1, 2], [0, 3, 4]])


def test_a_far_edge_through_a_triangle_sharing_one_corner_is_a_crossing(monkeypatch):
    P, F = _knife_edge_pair()
    assert PL.crossing_triangles(P, F).tolist() == [0, 1]
    assert PL.crossing_triangles(P, F[::-1]).tolist() == [0, 1]            # either way round
    monkeypatch.setattr(PL, "SHARED_CORNER_CROSSING", False)
    assert PL.crossing_triangles(P, F).tolist() == []                       # what the check read before


def test_neighbours_sharing_a_corner_or_an_edge_on_a_plain_wall_do_not_cross():
    V, T = _grid(7, 6, lambda a, b: [10 * a, 8 * b, 2 * np.sin(3 * a) * np.cos(2 * b)])
    assert PL.crossing_triangles(V, T).tolist() == []
    P, F = _knife_edge_pair()
    P[3:, 2] = [0.2, 0.1]                                                   # the step side stays above the wall
    assert PL.crossing_triangles(P, F).tolist() == []


def test_the_glider_knife_edge_gmsh_stopped_on_is_seen():
    # the four filler triangles at the point gmsh's HXT stopped on ("Two facets intersect at point (56.0073, 16.6582,
    # 0.761092)") on a thin wing of a wrapped glider wall, to the last digit; the builder's check read 0 there
    P = np.array([[55.820899963378906, 16.722055435180664, 0.7690165042877197],
                  [56.007991790771484, 16.6583251953125, 0.7620000243186951],
                  [56.09652328491211, 16.45856475830078, 0.5907998085021973],
                  [56.10747528076172, 16.629167556762695, 0.7620000243186951],
                  [55.834537299764726, 16.63191281365026, 0.5314099286088589]])
    F = np.array([[1, 2, 4], [1, 4, 0], [2, 0, 3], [2, 1, 0]])
    assert PL.crossing_triangles(P, F).tolist() == [0, 1, 2]


def test_the_points_gmsh_names_are_read():
    text = ("Info : Recovering 3 missing facets\nPLC Error:  A segment and a facet intersect at point "
            "(231.067,5.79158,-188.709).\nPLC Error:  Two facets intersect at point (56.0073,16.6582,0.761092).\n"
            "PLC Error:  Two facets intersect at point (56.0073,16.6582,0.761092).\nError   : HXT 3D mesh failed\n")
    assert BM._plc_points(text) == [[231.067, 5.79158, -188.709], [56.0073, 16.6582, 0.761092]]
    assert BM._plc_points("Error   : HXT 3D mesh failed") == []


def _plate_stack():
    V, T = _grid(9, 9, lambda a, b: [10 * a, 10 * b, 0.0])
    return PL.build(V, T, first=0.1, growth=1.2, n=4)


def test_columns_near_a_named_point_are_lowered_and_no_others():
    st = _plate_stack()
    s0 = st.s.copy()
    rec: dict = {}
    n = PL.lower_at(st, [[5.0, 5.0, 0.3]], rec)
    lowered = np.where(st.s < s0)[0]
    cut = np.isclose(st.s, PL.UNTANGLE_CUT * s0) & (s0 > 0)
    assert n == int(cut.sum()) > 0 and rec["lowered_at_points_nodes"] == n
    # the columns around them only as far as the neighbour ratio asks, and nothing away from the point
    assert len(lowered) >= n and (st.s[lowered] >= PL.UNTANGLE_CUT * s0[lowered] - 1e-12).all()
    assert (np.linalg.norm(st.V[lowered] - [5.0, 5.0, 0.0], axis=1) < 5.0).all()
    assert PL.lower_at(st, np.zeros((0, 3))) == 0


class _FakeMesh:
    def __init__(self, fail_with: str | None):
        self.fail_with = fail_with
        self.calls = 0

    def generate(self, dim):
        self.calls += 1
        if self.fail_with is not None:
            os.write(1, self.fail_with.encode())     # gmsh's C side writes to the process's stdout
            raise Exception("HXT 3D mesh failed")


class _FakeGmsh:
    def __init__(self, fail_with):
        self.model = type("M", (), {})()
        self.model.mesh = _FakeMesh(fail_with)


def test_a_stop_at_a_named_point_lowers_the_columns_there_and_asks_for_another_fill(capfd):
    st = _plate_stack()
    s0 = st.s.copy()
    rec: dict = {}
    g = _FakeGmsh("PLC Error:  Two facets intersect at point (5,5,0.3).\n")
    assert BM._generate_or_lower(g, st, rec, 0) is False
    assert (st.s < s0).any()
    assert rec["filler_hxt_retries"][0]["points_mm"] == [[5.0, 5.0, 0.3]]
    assert rec["filler_hxt_retries"][0]["columns_lowered"] > 0
    assert "Two facets intersect" in capfd.readouterr().out                 # gmsh's words still reach the log
    # the last try, or a stop with no point named, is raised as before
    with pytest.raises(Exception, match="HXT"):
        BM._generate_or_lower(_FakeGmsh("PLC Error:  Two facets intersect at point (5,5,0.3).\n"), st, {},
                              BM.HXT_RETRIES)
    with pytest.raises(Exception, match="HXT"):
        BM._generate_or_lower(_FakeGmsh("Error   : HXT 3D mesh failed\n"), st, {}, 0)
    assert BM._generate_or_lower(_FakeGmsh(None), st, {}, 0) is True


class _FakeMeshNodes(_FakeMesh):
    def getLastNodeError(self):
        return [3, 3, 7]

    def getNode(self, tag):
        return {3: ([5.0, 5.0, 0.3], [], 2, 1), 7: ([20.0, 20.0, 0.3], [], 2, 1)}[tag]


def test_a_stop_that_names_no_point_lowers_the_columns_at_the_nodes_gmsh_recorded(capfd):
    """'Invalid boundary mesh (overlapping facets)' names no point in its words: the nodes gmsh recorded with the stop
    say where it was, and the columns there are lowered as for a named point."""
    st = _plate_stack()
    s0 = st.s.copy()
    g = _FakeGmsh("Error   : Invalid boundary mesh (overlapping facets) on surface 1 surface 1\n")
    g.model.mesh = _FakeMeshNodes(g.model.mesh.fail_with)
    rec: dict = {}
    assert BM._generate_or_lower(g, st, rec, 0) is False
    assert rec["filler_hxt_retries"][0]["points_mm"] == [[5.0, 5.0, 0.3], [20.0, 20.0, 0.3]]
    assert (st.s < s0).any()
    assert BM._error_nodes(_FakeGmsh(None)) == []                            # nothing recorded: nothing read
