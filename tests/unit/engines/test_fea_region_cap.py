# Responsibility: ONE LOCAL CHANGE NEVER RUNS AWAY (19 Dec lab plate study, 12 mm level: remesh_size 0.05 mm on a 30 mm
#   long, 0.02 mm high sliver face asked gmsh for millions of tetrahedra on a 2,365-cell level; gmsh worked 20 minutes
#   without a log line until the build was stopped as stalled, and the family's round waited on it). What a size asks is
#   measured on the area's own elements; the room is the build's own limit, passed by the engineer; a size past it is
#   built at the finest size that fits and said, or refused before the mesher starts.
# Boundaries: a small tetrahedral block with no CAD; the re-mesh itself (gmsh) is stood in for.
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.engines.gmsh import fea_region_tools as RT
from meshpipeline.settings.policy import CELL_BUILD_WITHOUT_ASKING


def _block(n: int = 6, h_m: float = 0.005):
    """An n x n x n block of cubes h_m on a side, each cut into 6 tetrahedra (metres, as the tools work)."""
    g = np.arange(n + 1) * h_m
    X = np.array([[x, y, z] for x in g for y in g for z in g])
    idx = lambda i, j, k: (i * (n + 1) + j) * (n + 1) + k  # noqa: E731
    tets = []
    for i in range(n):
        for j in range(n):
            for k in range(n):
                c = [idx(i + a, j + b, k + d) for a in (0, 1) for b in (0, 1) for d in (0, 1)]
                tets += [[c[0], c[1], c[3], c[7]], [c[0], c[1], c[5], c[7]], [c[0], c[4], c[5], c[7]],
                         [c[0], c[2], c[3], c[7]], [c[0], c[2], c[6], c[7]], [c[0], c[4], c[6], c[7]]]
    return SimpleNamespace(node_ids=np.arange(1, len(X) + 1), elements=np.array(tets) + 1, xyz=X, faces={},
                           element_nodes=None)


@pytest.fixture(autouse=True)
def _no_limit():
    tok = RT._MOST.set(None)
    yield
    RT._MOST.reset(tok)


def test_what_an_area_asks_is_measured_on_its_own_elements():
    m = _block()
    rows = np.arange(36)
    h = float(np.median(RT._edge_len(np.asarray(m.xyz, float), (np.asarray(m.elements) - 1)[rows][:, :4])))
    assert RT.region_asks(m, rows, h) == pytest.approx(36)
    assert RT.region_asks(m, rows, h / 2) == pytest.approx(36 * 8), "half the size, eight times the elements"


def test_the_room_is_the_builds_limit_less_the_elements_kept():
    m = _block()
    rows = np.arange(36)
    assert RT.region_cap(m, rows) == CELL_BUILD_WITHOUT_ASKING - (len(m.elements) - 36), "no limit given: the policy's"
    RT._MOST.set(5_000)
    assert RT.region_cap(m, rows) == 5_000 - (len(m.elements) - 36)


def test_a_fill_past_the_room_is_refused_before_the_mesher_starts():
    m = _block()
    rows = np.arange(36)
    RT._MOST.set(5_000)
    got = RT._rebuild(m, None, rows, target_m=0.00005, mode="finer", core_rows=rows, surface=True, optimise=True)
    assert isinstance(got, str) and "this build has room for" in got and "or more fits" in got


def _stub(monkeypatch, seen):
    def run(mesh, cad, rows, *, target_m, asked_words, **kw):
        seen["target"], seen["words"] = target_m, asked_words
        return RT.ToolResult(True, mesh, note=asked_words)
    monkeypatch.setattr(RT, "_run", run)
    monkeypatch.setattr(RT, "_hold_at", lambda mesh, rows, mode="finer": 0.0)
    monkeypatch.setattr(RT, "with_room", lambda mesh, region, size: region)
    monkeypatch.setattr(RT, "_mend", lambda mesh0, cad, res, hold: res)
    monkeypatch.setattr(RT, "_new_worst", lambda res: 1.0)


def test_remesh_size_past_the_room_is_built_at_the_finest_size_that_fits_and_said(monkeypatch):
    """The lab case: 0.05 mm asked where it would make far more than the build may have."""
    m, seen = _block(), {}
    _stub(monkeypatch, seen)
    region = RT.Region(frozenset(range(36)))
    got = RT.apply_tool(m, None, "remesh_size", {"region": region, "size_mm": 0.05, "most_elements": 5_000})
    assert got.ok, got.note
    room = 5_000 - (len(m.elements) - 36)
    assert RT.region_asks(m, np.arange(36), seen["target"]) == pytest.approx(room, rel=1e-6)
    assert "0.05 mm asked; that would make about" in seen["words"] and "the finest that fits" in seen["words"]
    # a size that fits is built as asked
    RT.apply_tool(m, None, "remesh_size", {"region": region, "size_mm": 4.0, "most_elements": 5_000})
    assert seen["target"] == 0.004 and "finest that fits" not in seen["words"]


def test_a_build_with_no_room_left_refuses_the_change_and_says_why(monkeypatch):
    """A family level already at its planned count: a finer local size cannot fit, and building it would only be
    thrown away for its count after the build (engineer/session._off_family_step)."""
    m, seen = _block(), {}
    _stub(monkeypatch, seen)
    got = RT.apply_tool(m, None, "remesh_size", {"region": RT.Region(frozenset(range(36))), "size_mm": 0.05,
                                                 "most_elements": len(m.elements)})
    assert not got.ok and "no finer than the area has" in got.note and "target" not in seen


def test_the_engineer_tells_every_rework_its_builds_limit():
    from meshpipeline.application import version_service as VS
    from meshpipeline.engineer.session import EngineerSession as E
    band = VS.level_band(1.3)
    k = SimpleNamespace(role="worker", brief={"family_cells": 2_365, "family_band": band})
    k.most_cells = lambda: E.most_cells(k)
    assert E.most_cells(k) == int(2_365 * (1 + band))
    rw = {"op": "rework", "tool": "remesh_size", "args": {"size_mm": 0.05}}
    got = E._with_room(k, [{"op": "size", "size_mm": 12}, rw])
    assert got[0] == {"op": "size", "size_mm": 12} and got[1]["args"]["most_elements"] == int(2_365 * (1 + band))
    assert "most_elements" not in rw["args"], "the command Opus set is kept as it was"
    assert E._with_room(k, [rw], SimpleNamespace(name="hexcore")) == [rw], "only the tetrahedral route reads it"
    assert E._with_room(k, [rw], SimpleNamespace(name="gmsh"))[0]["args"]["most_elements"] > 0
    k.brief = {"cell_ceiling": 900_000}
    assert E.most_cells(k) == 900_000
    k.brief = {}
    assert E.most_cells(k) == CELL_BUILD_WITHOUT_ASKING
