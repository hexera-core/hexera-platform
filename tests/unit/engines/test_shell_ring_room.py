"""SHMESH-169: a ring's room to an edge is read at the edge's nearest point (not its nearest of a few samples)."""
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_structured as ST


@pytest.fixture
def gm():
    import gmsh

    gmsh.initialize(["-noenv"], readConfigFiles=False)
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("room")
    yield gmsh
    gmsh.finalize()


def test_the_gap_to_a_long_edge_is_its_nearest_point(gm):
    occ = gm.model.occ
    c = occ.addLine(occ.addPoint(-150, -100, 0), occ.addPoint(150, -100, 0))
    occ.synchronize()
    assert abs(ST._gap_to(gm, c, np.array([-60.0, -95.0, 0.0])) - 5.0) < 1e-6


@pytest.mark.parametrize("exact", [True, False])
def test_a_hole_2_mm_from_a_long_plate_edge_gets_no_ring_against_the_edge(gm, monkeypatch, exact):
    monkeypatch.setattr(ST, "ROOM_EXACT", exact)
    occ = gm.model.occ
    plate = occ.addRectangle(-150, -100, 0, 300, 200)
    occ.cut([(2, plate)], [(2, occ.addDisk(-60, -95, 0, 3, 3))])
    occ.synchronize()
    tag_of = {int(t): 0 for _d, t in gm.model.getEntities(2)}
    keep, _why, lines = ST.plan_washers(gm, tag_of, dict.fromkeys(tag_of, 5.0), lambda r, k: 5.0, 1.0,
                                        low_mm=2.5, high_mm=7.5)
    # every ring planned stays clear of the edge (its outer row inside the plate, a row's room beside it)
    low = [float(w.centre[1]) - w.R if w.loop is None else float(np.asarray(w.loop_out)[:, 1].min()) for w in keep]
    # (read at its nearest of 32 samples, the edge seemed 5 mm away and the ring came within 0.14 mm of it)
    assert (min(low, default=0.0) > -100.0 + 0.5) == exact
