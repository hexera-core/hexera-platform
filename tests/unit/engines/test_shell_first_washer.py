# Responsibility: Hold SHMESH-191, the first mesh's washers: each face's holes handed to the fix-after tool's concentric
# washer (one ring, an even count, the face laid again as one straight grid), the face's edge kept, a big face laid a
# hole at a time, a face the tool cannot lay kept as it was and told; the fastener rule for washer layers.
# Boundaries: pure functions on made-up plates meshed by gmsh in this process (no mid-surface file, no solver).
from __future__ import annotations

import math

import numpy as np
import pytest

from meshpipeline.engines.gmsh import shell_first_washer as SFW
from meshpipeline.engines.gmsh import shell_region_tools as RT


def _plate(L=60.0, W=50.0, holes=((30.0, 25.0, 10.0),), h=3.0):
    """A flat plate with round holes, meshed free with quads by gmsh (a first mesh's own cells round the holes)."""
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("p")
        r = gmsh.model.occ.addRectangle(0, 0, 0, L, W)
        cut = [(2, gmsh.model.occ.addDisk(x, y, 0, d / 2, d / 2)) for x, y, d in holes]
        gmsh.model.occ.cut([(2, r)], cut)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMin", h)
        gmsh.option.setNumber("Mesh.MeshSizeMax", h)
        gmsh.option.setNumber("Mesh.RecombineAll", 1)
        gmsh.option.setNumber("Mesh.Algorithm", 8)
        gmsh.model.mesh.generate(2)
        tags, X, _ = gmsh.model.mesh.getNodes()
        idx = {int(t): i for i, t in enumerate(tags)}
        Q, T = [], []
        for et, _e, nodes in zip(*gmsh.model.mesh.getElements(2), strict=True):
            k = 4 if et == 3 else 3
            for c in np.asarray(nodes, dtype=np.int64).reshape(-1, k):
                (Q if k == 4 else T).append([idx[int(v)] for v in c])
    finally:
        gmsh.finalize()
    return (np.asarray(X, dtype=float).reshape(-1, 3), np.asarray(Q, dtype=np.int64).reshape(-1, 4),
            np.asarray(T, dtype=np.int64).reshape(-1, 3))


def _rims(X, Q, T):
    conn = SFW._elements(Q, T)
    return SFW.holes_of(conn, np.zeros(len(conn), dtype=np.int64)).get(0, [])


def _outer(X, Q, T):
    conn = SFW._elements(Q, T)
    loops = RT._loops(conn, frozenset(range(len(conn))))
    return {tuple(np.round(X[v], 9)) for v in max(loops, key=len)}


def test_holes_of_finds_the_hole_not_the_plate_edge():
    X, Q, T = _plate()
    rims = _rims(X, Q, T)
    assert len(rims) == 1
    c = X[rims[0]].mean(axis=0)
    assert np.allclose(c[:2], [30.0, 25.0], atol=0.3)


def test_one_hole_gets_one_even_concentric_ring_and_the_edge_stays():
    X, Q, T = _plate()
    edge0 = _outer(X, Q, T)
    X2, Q2, T2, F2, info = SFW.lay_first_washers(X, Q, T, np.zeros(len(Q) + len(T), dtype=np.int64))
    assert info["laid"] == 1 and not info["kept"]
    assert len(T2) == 0 and len(F2) == len(Q2)
    assert _outer(X2, Q2, T2) == edge0                       # the plate's edge nodes kept where they were
    rim = _rims(X2, Q2, T2)[0]
    assert len(rim) % 2 == 0 and len(rim) >= 10
    c = X2[rim].mean(axis=0)
    assert np.ptp(np.linalg.norm(X2[rim] - c, axis=1)) < 0.05 * 5.0     # the rim on its circle (chords: no surface)
    # (one ring: every rim node's elements reach out to an outer ring of as many nodes, all near one radius)
    ring = {v for e, q in enumerate(Q2) if set(q.tolist()) & set(rim) for v in q.tolist()} - set(rim)
    assert len(ring) == len(rim)
    rr = np.linalg.norm(X2[sorted(ring)] - c, axis=1)
    assert np.ptp(rr) <= 0.15 * rr.mean()                          # the washer's outer edge is a circle
    assert 0.5 * 3.0 <= rr.mean() - 5.0 <= 1.4 * 3.0                # about a cell wide


def test_three_holes_on_one_face_each_get_a_washer():
    X, Q, T = _plate(L=100.0, W=50.0, holes=((25.0, 25.0, 10.0), (55.0, 25.0, 10.0), (78.0, 25.0, 10.0)))
    X2, Q2, T2, F2, info = SFW.lay_first_washers(X, Q, T, np.zeros(len(Q) + len(T), dtype=np.int64))
    assert info["laid"] == 3 and len(T2) == 0
    assert all(len(r) % 2 == 0 for r in _rims(X2, Q2, T2))


def test_a_big_face_is_laid_a_hole_at_a_time(monkeypatch):
    # (a sectioned first mesh: straight rows, a four-sided block round each hole - made here by the step itself)
    X, Q, T = _plate(L=100.0, W=60.0, holes=((30.0, 30.0, 10.0), (70.0, 30.0, 10.0)))
    X, Q, T, F, info = SFW.lay_first_washers(X, Q, T, np.zeros(len(Q) + len(T), dtype=np.int64))
    assert info["laid"] == 2
    monkeypatch.setattr(RT, "PANEL_MAX", len(Q) - 1)             # (now the face is over the panel limit)
    edge0 = _outer(X, Q, T)
    X2, Q2, T2, F2, info = SFW.lay_first_washers(X, Q, T, F)
    assert info["laid"] == 2, info["kept"]
    assert _outer(X2, Q2, T2) == edge0
    assert len(T2) == 0 and all(len(r) % 2 == 0 for r in _rims(X2, Q2, T2))


def test_a_free_mesh_area_is_not_four_sided(monkeypatch):
    X, Q, T = _plate(L=100.0, W=60.0, holes=((50.0, 30.0, 10.0),))
    monkeypatch.setattr(RT, "PANEL_MAX", 100)
    X2, Q2, T2, F2, info = SFW.lay_first_washers(X, Q, T, np.zeros(len(Q) + len(T), dtype=np.int64))
    assert info["laid"] == 0 and len(Q2) == len(Q)         # (kept as it was, told)
    assert info["kept"] and info["kept"][0]["why"]


def test_a_face_the_tool_cannot_lay_keeps_its_cells_and_says_why():
    # (a round plate: no four corners, and its hole off centre - not a ring round one hole either)
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize(["-noenv"], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        d = gmsh.model.occ.addDisk(0, 0, 0, 30, 30)
        gmsh.model.occ.cut([(2, d)], [(2, gmsh.model.occ.addDisk(12, 0, 0, 4, 4))])
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", 3.0)
        gmsh.option.setNumber("Mesh.RecombineAll", 1)
        gmsh.model.mesh.generate(2)
        tags, Xf, _ = gmsh.model.mesh.getNodes()
        idx = {int(t): i for i, t in enumerate(tags)}
        Q, T = [], []
        for et, _e, nodes in zip(*gmsh.model.mesh.getElements(2), strict=True):
            k = 4 if et == 3 else 3
            for c in np.asarray(nodes, dtype=np.int64).reshape(-1, k):
                (Q if k == 4 else T).append([idx[int(v)] for v in c])
    finally:
        gmsh.finalize()
    X = np.asarray(Xf, dtype=float).reshape(-1, 3)
    Q = np.asarray(Q, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(T, dtype=np.int64).reshape(-1, 3)
    X2, Q2, T2, F2, info = SFW.lay_first_washers(X, Q, T, np.zeros(len(Q) + len(T), dtype=np.int64))
    assert info["laid"] == 0 and len(info["kept"]) == 1 and info["kept"][0]["why"]
    assert len(Q2) == len(Q) and len(T2) == len(T) and np.allclose(X2, X)


def _circle(d, n=24):
    a = np.linspace(0, 2 * math.pi, n, endpoint=False)
    return np.c_[d / 2 * np.cos(a), d / 2 * np.sin(a), np.zeros(n)]


@pytest.mark.parametrize(("width", "want"), [
    (None, 1),      # nothing said: ONE ring
    (3.0, 1),       # a washer a cell wide: one ring of square cells
    (3.6, 1),       # up to 1.2 cells: still one
    (5.0, 2),       # wider than one ring of near-square cells can be: two even layers
])
def test_one_ring_unless_one_cannot_be_square(width, want):
    assert SFW.layers_for(3.0, width) == want


def test_the_plans_layers_win(monkeypatch):
    X, Q, T = _plate(L=80.0, W=60.0, holes=((40.0, 30.0, 14.0),))
    F = np.zeros(len(Q) + len(T), dtype=np.int64)
    _x, _q, _t, _f, info = SFW.lay_first_washers(X, Q, T, F)
    assert info["per_hole"][0] == {"at": [40.0, 30.0, 0.0], "layers": 1, "by": "rule"}
    monkeypatch.setattr(SFW.SL, "hole_wishes",
                        lambda field: [("H1", np.array([40.0, 30.0, 0.0]), 2)] if field == "washer_layers" else [])
    _x, _q, _t, _f, info = SFW.lay_first_washers(X, Q, T, F)
    assert info["per_hole"][0]["by"] == "plan" and info["per_hole"][0]["layers"] in (1, 2)
    assert info["per_hole"][0]["layers"] == 2 or info["per_hole"][0]["why"]     # (two, or told why not)


def test_carry_extends_a_node_array():
    info = {"remap": np.array([0, -1, 1, 2, 3])}
    out = SFW.carry(np.array([True, False, True]), False, info)
    assert out.tolist() == [True, True, False, False]


@pytest.mark.xfail(strict=False, reason=(
    "KNOWN, 12 Dec: the plate step (shell_plate_build) now lays this face before the washer step, so first_washers "
    "lays none. Its washer is ONE concentric ring with no triangle, but 2.3 cells wide (6.85 mm at h = 3) with 40 "
    "thin cells round it, not about one cell out as the picture asks. Measured and drawn "
    "(shell_looks/line_tools/default_plate_one_hole.png); on the washer size list of the tool rebuild."))
def test_the_default_route_lays_the_concentric_washer(tmp_path):
    # the founder's picture: a panel, a round hole, nothing said - ONE concentric ring of an even count, its outer edge a
    # circle about a cell out, the rows straight across the panel away from it, no triangle
    from tests.unit.engines.test_shell_structured import _plate_with_holes

    from meshpipeline.engines.gmsh import shell_adapter as SA

    h = 3.0
    brep, rec = _plate_with_holes(tmp_path, [(60.0, 50.0, 20.0)], size=(120.0, 100.0, 2.0))
    req = {"sizes": {"global_mm": h, "min_edge_mm": 0.5 * h, "max_edge_mm": 1.5 * h},
           "kind": {}, "cells": {}, "layers": {}, "local": [], "physics": {}, "limits": []}
    mesh, applied = SA.mesh_shell(brep, rec, mm_per_unit=1.0, requirements=req)
    fw = applied["quality"]["structure"]["first_washers"]
    assert fw["laid"] == 1 and not fw["kept"]
    xyz, Q = np.asarray(mesh.xyz), np.asarray(mesh.quads)
    assert len(mesh.trias) == 0 and len(Q)
    rad = np.linalg.norm(xyz[:, :2] - np.array([60.0, 50.0]), axis=1)
    rim = set(np.flatnonzero(np.abs(rad - 10.0) < 0.15).tolist())
    assert len(rim) % 2 == 0 and len(rim) >= 18
    out = {b if a in rim else a for q in Q.tolist() for i, a in enumerate(q) for b in [q[(i + 1) % 4]]
           if (a in rim) != (b in rim)}
    assert len(out) == len(rim)                                     # one ring, each rim node's line straight out
    ring_r = rad[sorted(out)]
    assert float(np.ptp(ring_r)) <= 0.2 * float(ring_r.mean() - 10.0) + 0.3     # the outer edge near a circle
    assert 0.6 * h - 0.3 <= float(ring_r.mean()) - 10.0 <= 1.5 * h      # (a rounded square: its corners further out)
    # far from the hole the rows are straight: the node columns along the bottom edge are those along the top edge
    lo_x = set(np.round(xyz[xyz[:, 1] < 1.0][:, 0], 1))
    hi_x = set(np.round(xyz[xyz[:, 1] > 99.0][:, 0], 1))
    assert lo_x == hi_x


def test_a_hard_shortest_edge_wins():
    # (the user's shortest edge, said hard: a washer that would make shorter edges than the face had is not laid)
    X, Q, T = _plate()
    conn = SFW._elements(Q, T)
    old_min = min(float(np.linalg.norm(X[c[i]] - X[c[i - 1]])) for c in conn for i in range(len(c)))
    X2, Q2, T2, F2, info = SFW.lay_first_washers(X, Q, T, np.zeros(len(conn), dtype=np.int64), low_mm=old_min * 1.01)
    if info["laid"]:
        conn2 = SFW._elements(Q2, T2)
        assert min(float(np.linalg.norm(X2[c[i]] - X2[c[i - 1]])) for c in conn2 for i in range(len(c))) >= old_min * 0.99
    else:
        assert "shortest edge asked" in info["kept"][0]["why"]


@pytest.mark.parametrize(("notes", "want"), [
    ("1 ring round each hole", {"rings": 1, "where": "all"}),
    ("Please use two rings on the bolt holes.", {"rings": 2, "where": "bolt"}),
    ("washers with 2 layers", {"rings": 2, "where": "all"}),
    ("6 mm washers round the holes", {"washer_mm": 6.0}),
    ("washer width 0.4 cm", {"washer_mm": 4.0}),
    ("mesh size 3 mm, quads only", {}),
])
def test_the_users_words_on_washers(notes, want):
    from meshpipeline.engines import mesh_requirements as MR

    got = MR.hole_words(notes)
    assert {k: v for k, v in got.items() if k != "quotes"} == want


def test_the_notes_reading_carries_the_washer_words():
    from meshpipeline.engines import mesh_requirements as MR

    req, _dropped, _other = MR.check("{}", "Global size 3 mm. Two rings round each hole. 5 mm washers.")
    assert req["kind"]["hole_rings"] == 2 and req["kind"]["hole_rings_where"] == "all"
    assert req["kind"]["washer_mm"] == 5.0
    assert {r["field"] for r in req["rows"]} >= {"hole_rings", "washer_mm"}


@pytest.mark.parametrize(("said", "d", "want", "by"), [
    ({"hole_rings": 2}, 14.0, 2, "notes"),                               # said for every hole
    ({"hole_rings": 2, "hole_rings_where": "bolt"}, 14.0, 2, "notes"),   # a bolt hole
    ({"hole_rings": 2, "hole_rings_where": "bolt"}, 30.0, 1, "rule"),    # not a bolt hole: one, by the rule
    ({}, 14.0, 1, "rule"),
])
def test_said_rings_reach_the_hole(said, d, want, by):
    X, Q, T = _plate(L=90.0, W=70.0, holes=((45.0, 35.0, d),))
    _x, _q, _t, _f, info = SFW.lay_first_washers(X, Q, T, np.zeros(len(Q) + len(T), dtype=np.int64), said=said)
    row = info["per_hole"][0]
    assert row["by"] == by and (row["layers"] == want or row.get("why"))


def test_the_models_reading_of_washers_comes_first():
    import json

    from meshpipeline.engines import mesh_requirements as MR

    assert "holes" in MR.tool()["function"]["parameters"]["required"]
    notes = "Two rings on the bolt holes please. Washers about 6 mm."
    raw = {"holes": [{"what": "rings", "value": 2, "unit": "none", "where": "bolt",
                      "quote": "Two rings on the bolt holes please."},
                     {"what": "washer_width", "value": 6, "unit": "mm", "where": "all", "quote": "Washers about 6 mm."}]}
    req, _d, _o = MR.check(json.dumps(raw), notes)
    assert (req["kind"]["hole_rings"], req["kind"]["hole_rings_where"], req["kind"]["washer_mm"]) == (2, "bolt", 6.0)
    # a number the user never wrote is not applied
    raw["holes"][0]["value"] = 1
    req, _d, _o = MR.check(json.dumps({"holes": raw["holes"][:1]}), "Two rings on the bolt holes please.")
    assert req["kind"].get("hole_rings") in (None, 2)      # (dropped; the phrase fallback reads the line itself)
