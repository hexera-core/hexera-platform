# Responsibility: Verify the gap to the CAD (integration, 19 Dec: Opus got only the volume's off_pct): every build
#                 measures how far its boundary sits from the part's surface in mm - largest, 95th percentile, where -
#                 on a CFD mesh on its wall only; a gap past a quarter of the element size there is a "gap to CAD" bad
#                 spot drawn as a close-up (a cut on a flow mesh); the build's numbers, its facts file and the
#                 delivered quality records carry it.
# Boundaries: hand-built triangle surfaces (no gmsh, no mesher, no model), fake scenes and meshes, a bare session.
# Collaborates with: meshpipeline.engineer.cad_gap, meshpipeline.engineer.picture_set, meshpipeline.engineer.session,
#                    meshpipeline.engines.fea_engineer, meshpipeline.engines.cfd_engineer.
from __future__ import annotations

import json
import math
from types import SimpleNamespace

import numpy as np

from meshpipeline.engineer import cad_gap as GAP
from meshpipeline.engineer import picture_set as PS
from meshpipeline.engineer.session import EngineerSession


def _plate_scene():
    """A 100 x 50 mm plate's top face F1 given as a triangle input (its own two triangles are the reference)."""
    X = np.array([[0.0, 0, 0], [100, 0, 0], [0, 50, 0], [100, 50, 0]])
    T = np.array([[0, 1, 2], [1, 3, 2]])

    def nearest(p):
        return {"face": "F1", "point_mm": list(p)}
    return SimpleNamespace(X=X, T=T, F=np.array([1, 1]), facts={"loaded": {"surface": True}}, diag=111.8,
                           box=[0.0, 0.0, 0.0, 100.0, 50.0, 5.0], nearest=nearest, path="")


def _grid(n: int, h: float, lift=None, z: float = 0.0):
    """An n x n grid of h mm squares on the plane z, each split in two; `lift(x, y)` -> z moves nodes off it."""
    xs = np.arange(n + 1) * h
    X = np.array([[x, y, z + (lift(x, y) if lift else 0.0)] for y in xs for x in xs])
    T = []
    for j in range(n):
        for i in range(n):
            a = j * (n + 1) + i
            T += [[a, a + 1, a + n + 1], [a + 1, a + n + 2, a + n + 1]]
    return X, np.array(T)


def _mesh(X, T, F=None, facts=None):
    return SimpleNamespace(MX=X, MT=T, MF=np.zeros(len(T), dtype=np.int64) if F is None else F, facts=facts or {})


def test_a_boundary_on_the_cad_has_no_gap_and_no_spot():
    X, T = _grid(20, 1.0)
    gap = GAP.measure(_plate_scene(), _mesh(X, T))
    assert gap["max_mm"] < 1e-9 and gap["p95_mm"] < 1e-9 and gap["spots"] == [] and gap["over_bar_pct"] == 0.0
    assert gap["against"] == "the input's own triangle surface"


def test_a_boundary_off_the_cad_is_measured_in_mm_and_is_a_spot_where_it_is():
    # the nodes over x, y in 5-8 mm stand 0.6 mm off the plate: past a quarter of the 1.1 mm elements there
    X, T = _grid(20, 1.0, lift=lambda x, y: 0.6 if 5 <= x <= 8 and 5 <= y <= 8 else 0.0)
    gap = GAP.measure(_plate_scene(), _mesh(X, T))
    assert abs(gap["max_mm"] - 0.6) < 1e-9 and gap["max_face"] == "F1"
    assert 5 <= gap["max_at_mm"][0] <= 8 and 5 <= gap["max_at_mm"][1] <= 8
    assert gap["p95_mm"] <= gap["max_mm"] and gap["over_bar_pct"] > 0
    assert len(gap["spots"]) == 1                                  # one place: one close-up, not one per triangle
    spot = gap["spots"][0]
    assert spot["face"] == "F1" and spot["gap_mm"] == 0.6 and spot["bar_mm"] < 0.6
    assert spot["radius_mm"] >= GAP.SPOT_ELEMENTS * spot["element_mm"] * 0.99
    # a gap under the bar (0.1 mm on 1.1 mm elements) is measured but is no spot
    X, T = _grid(20, 1.0, lift=lambda x, y: 0.1 if 5 <= x <= 8 and 5 <= y <= 8 else 0.0)
    low = GAP.measure(_plate_scene(), _mesh(X, T))
    assert abs(low["max_mm"] - 0.1) < 1e-9 and low["spots"] == []
    # ...unless the user's tolerance is tighter: "within 0.05 mm of the CAD" is the bar everywhere
    tight = GAP.measure(_plate_scene(), _mesh(X, T), (0.05, "A3"))
    assert len(tight["spots"]) == 1 and tight["spots"][0]["bar_mm"] == 0.05 and "line A3" in tight["bar"]
    # and a looser one wins over the share: 0.6 mm off is within "1 mm of the CAD"
    X, T = _grid(20, 1.0, lift=lambda x, y: 0.6 if 5 <= x <= 8 and 5 <= y <= 8 else 0.0)
    assert GAP.measure(_plate_scene(), _mesh(X, T), (1.0, "A3"))["spots"] == []


def test_one_place_off_the_cad_is_one_spot_whatever_order_the_mesh_lists_it_and_two_places_are_two():
    # 19 Dec: on the VM's numpy the lifted patch came out as two spots (equal gaps tie, and the first pick fell on
    # its edge). Touching past-bar triangles are one area, one spot, covering all of it, in any triangle order.
    lifted = lambda x, y: 0.6 if 5 <= x <= 8 and 5 <= y <= 8 else 0.0     # noqa: E731
    X, T = _grid(20, 1.0, lift=lifted)
    for seed in range(6):
        order = np.random.default_rng(seed).permutation(len(T))
        spots = GAP.measure(_plate_scene(), _mesh(X, T[order]))["spots"]
        assert len(spots) == 1
        s = spots[0]
        corners = np.array([[x, y, 0.6] for x in (5.0, 8.0) for y in (5.0, 8.0)])
        assert (np.linalg.norm(corners - np.asarray(s["at_mm"]), axis=1) <= s["radius_mm"]).all()
    # two lifted patches that do not touch are two places, two spots
    X, T = _grid(20, 1.0, lift=lambda x, y: 0.6 if (2 <= x <= 4 or 14 <= x <= 16) and 2 <= y <= 4 else 0.0)
    spots = GAP.measure(_plate_scene(), _mesh(X, T))["spots"]
    assert len(spots) == 2 and {s["at_mm"][0] < 10 for s in spots} == {True, False}


def test_a_checklist_line_on_the_gap_is_measured_and_its_bar_is_the_users_tolerance():
    from meshpipeline.engineer import acceptance as ACC
    line = {"id": "A3", "says": "within 0.1 mm of the CAD", "kind": "asked",
            "measure": {"what": "gap_to_cad", "stat": "max"}, "at_most": 0.1}
    assert "gap_to_cad" in ACC.MEASURES
    mesh = SimpleNamespace(facts={"gap_to_cad": {"max_mm": 0.18, "p95_mm": 0.06}})
    assert ACC.measure(line, mesh, "gmsh") == 0.18 and ACC.within(line, 0.18) is False
    assert ACC.measure({**line, "measure": {"what": "gap_to_cad", "stat": "p95"}}, mesh, "gmsh") == 0.06
    assert ACC.gap_tolerance([{"id": "A1", "measure": {"what": "growth"}, "at_most": 1.8}, line]) == (0.1, "A3")
    tol, lid = ACC.gap_tolerance([{**line, "at_most": None, "target": 0.2, "tolerance_pct": 50}])
    assert abs(tol - 0.3) < 1e-12 and lid == "A3"
    assert ACC.gap_tolerance([{**line, "measure": {"what": "gap_to_cad", "stat": "p95"}}]) is None   # not the largest
    assert ACC.gap_tolerance([]) is None


def test_a_flat_element_over_a_curve_sags_by_its_chord_and_stays_under_the_bar():
    # a 5 mm radius tube: the reference at 1 degree a side, the mesh an octagon - its sag is R(1 - cos(22.5 deg))
    def tube(n, length=8.0, rows=2):
        X, T = [], []
        for k in range(rows + 1):
            for i in range(n):
                a = 2 * math.pi * i / n
                X.append([5 * math.cos(a), 5 * math.sin(a), length * k / rows])
        for k in range(rows):
            for i in range(n):
                a, b = k * n + i, k * n + (i + 1) % n
                T += [[a, b, a + n], [b, b + n, a + n]]
        return np.array(X), np.array(T)
    RX, RT = tube(360, rows=8)
    scene = SimpleNamespace(X=RX, T=RT, facts={"loaded": {"surface": True}}, diag=13.0, box=[-5, -5, 0, 5, 5, 8],
                            nearest=lambda p: {"face": "F3"}, path="")
    X, T = tube(8)
    gap = GAP.measure(scene, _mesh(X, T))
    assert abs(gap["max_mm"] - 5 * (1 - math.cos(math.pi / 8))) < 0.01
    assert gap["spots"] == []                      # the sag is a tenth of an element: a curve, not a bad spot


def test_a_flow_mesh_is_measured_on_its_wall_only():
    wall_X, wall_T = _grid(10, 2.0)
    top_X, top_T = _grid(10, 2.0, z=1.0)            # the top of the layers, 1 mm over the wall
    box_X, box_T = _grid(2, 300.0, z=500.0)         # a side of the far-field box
    X = np.vstack([wall_X, top_X, box_X])
    T = np.vstack([wall_T, top_T + len(wall_X), box_T + len(wall_X) + len(top_X)])
    F = np.r_[np.full(len(wall_T), 7), np.full(len(top_T), 8), np.full(len(box_T), 9)]
    tagged = GAP.measure(_plate_scene(), _mesh(X, T, F, {"cfd": {}, "wall_surface_tags": [7]}))
    assert tagged["max_mm"] < 1e-9 and tagged["triangles_measured"] == len(wall_T)
    # a flow mesh with no wall tags (hex core keeps only its wall): the far-field box is still left out by the box
    no_tags = GAP.measure(_plate_scene(), _mesh(np.vstack([wall_X, box_X]), np.vstack([wall_T, box_T + len(wall_X)]),
                                               facts={"cfd": {}}))
    assert no_tags["max_mm"] < 1e-9 and no_tags["triangles_measured"] == len(wall_T)


def test_a_gap_past_its_bar_is_a_bad_spot_seen_as_a_close_up_or_a_cut():
    scene = _plate_scene()
    gap = {"max_mm": 0.6, "spots": [{"at_mm": [6.0, 6.0, 0.6], "radius_mm": 6.8, "gap_mm": 0.6, "element_mm": 1.14,
                                     "bar_mm": 0.285, "face": "F1"}]}
    fea = PS.spots(scene, SimpleNamespace(facts={"gap_to_cad": gap}), [], {}, fea=True)
    spot = next(s for s in fea if s["kind"] == PS.GAP_KIND)
    assert "0.6 mm off the CAD surface at F1" in spot["why"] and "the bar is 0.285 mm" in spot["why"]
    assert spot["label"] == ["F1"] and "cut" not in spot
    views, unknown = PS.resolve(scene, SimpleNamespace(facts={}), [spot["id"]], fea, None)
    assert not unknown and views[0]["kind"] == PS.GAP_KIND and views[0]["radius_mm"] == 6.8     # a close-up
    flow = PS.spots(scene, SimpleNamespace(facts={"gap_to_cad": gap, "cfd": {}}), [], {}, fea=False)
    spot = next(s for s in flow if s["kind"] == PS.GAP_KIND)
    views, _u = PS.resolve(scene, SimpleNamespace(facts={}), [spot["id"]], flow, None)
    assert views[0]["kind"] == "cut" and views[0]["cut"]["radius_mm"] == 6.8                  # the CAD line on a cut


def test_the_build_keeps_the_gap_in_its_facts_and_its_numbers(tmp_path):
    X, T = _grid(20, 1.0, lift=lambda x, y: 0.6 if 5 <= x <= 8 and 5 <= y <= 8 else 0.0)
    facts_path = tmp_path / "mesh_facts.json"
    facts_path.write_text(json.dumps({"elements": 10}))
    mesh = SimpleNamespace(MX=X, MT=T, MF=np.zeros(len(T), dtype=np.int64), facts={"elements": 10}, path=facts_path,
                           summary=lambda: {"size_everywhere_mm": {"median": 1.1}})
    s = EngineerSession.__new__(EngineerSession)
    s._ensure_scene = _plate_scene
    s._gap_vs_cad(mesh)
    assert json.loads(facts_path.read_text())["gap_to_cad"]["max_mm"] == 0.6      # every later read of the build has it
    n = EngineerSession._numbers(s, mesh)
    assert n["gap_to_cad"]["max_mm"] == 0.6 and n["gap_to_cad"]["max_face"] == "F1"
    assert "spots" not in n["gap_to_cad"] and n["gap_to_cad"]["spots_past_bar"] == 1
    # a part with no surface to measure against: no number, never a stop
    s._ensure_scene = lambda: SimpleNamespace(X=np.zeros((0, 3)), T=np.zeros((0, 3), dtype=np.int64),
                                              facts={"loaded": {"surface": True}}, diag=1.0, path="")
    bare = SimpleNamespace(**{**vars(mesh), "facts": {}})
    s._gap_vs_cad(bare)
    assert "gap_to_cad" not in bare.facts


def test_the_delivered_quality_records_carry_the_gap(tmp_path):
    from meshpipeline.engines.cfd_engineer import MARK_KEY, deliver_case
    from meshpipeline.engines.fea_engineer import panel_numbers
    gap = {"max_mm": 0.6, "p95_mm": 0.1, "max_at_mm": [6, 6, 0.6], "max_face": "F1", "over_bar_pct": 0.8,
           "bar": "0.25 of the element size there", "against": "the CAD surface (its fine tessellation)"}
    panel = panel_numbers({"numbers": {"gap_to_cad": {**gap, "spots_past_bar": 1, "median_mm": 0.0}}})
    assert panel["gap_to_cad"] == gap                                  # FEA: quality.json's engineer panel and top
    case, ws = tmp_path / "case", tmp_path / "ws"
    case.mkdir()
    ws.mkdir()
    (case / "mesh_quality.json").write_text(json.dumps({"max_non_ortho": 40}))
    deliver_case(ws, case, build={"numbers": {"gap_to_cad": gap}}, report="r", floor={}, delivered="b2")
    q = json.loads((ws / "mesh_quality.json").read_text())
    assert q["gap_to_cad"] == gap and q[MARK_KEY]["numbers"]["gap_to_cad"] == gap and q["max_non_ortho"] == 40
