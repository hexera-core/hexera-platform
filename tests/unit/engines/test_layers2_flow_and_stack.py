"""SETUP-tmp8 in the hex core plan (the flow axis and its one line), LAY-tmp2 (the stack said by count against the
count asked) and LAY-tmp3 (fewer layers at a spot, never none on the wall). Small synthetic walls only."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.contracts import geometry_fields as GF
from meshpipeline.engines import far_field as FF
from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
from meshpipeline.engines.bodyfit import driver as D
from meshpipeline.engines.bodyfit import prism_layers as PL

HULL = ([0.0, 0.0, 0.0], [0.13, 0.11, 0.86])          # metres, length along z
PLATE = ([0.0, 0.0, 0.0], [0.01, 0.6, 1.0])
CUBE = ([0.0, 0.0, 0.0], [0.5, 0.5, 0.5])


# ------------------------------------------------------------------------ the flow axis in the plan ----
def test_no_declared_axis_a_long_body_flows_along_its_length():
    axis, words = D.flow_axis_said({}, *HULL)
    assert axis == "+z"
    assert "+z" in words and "860 mm length" in words and "to change it" in words
    # the reference length (the Reynolds number's length, so the first layer and the count) follows it
    assert FF.ruler_of(*HULL, axis, None) == pytest.approx(0.86)
    assert FF.ruler_of(*HULL, "+x", None) == pytest.approx(0.13)


def test_flat_plate_and_cube():
    assert D.flow_axis_said({}, *PLATE)[0] == "+z"
    assert D.flow_axis_said({}, *CUBE)[0] == "+x"


def test_a_declared_axis_always_wins():
    axis, words = D.flow_axis_said({"flow_axis": "-y"}, *HULL)
    assert axis == "-y" and "as set before the run" in words


def test_switch_off_is_plus_x():
    GF.LONG_AXIS_ON[0] = False
    try:
        assert D.flow_axis_said({}, *HULL)[0] == "+x"
    finally:
        GF.LONG_AXIS_ON[0] = True


def test_ground_under_the_long_axis_keeps_plus_x():
    state = {"intake_patches": [{"name": "ground", "role": "ground", "type": "wall"}], "up_axis": "+z"}
    from meshpipeline.engines.ground_plane import ground_patch_name
    if not ground_patch_name(state["intake_patches"]):
        pytest.skip("this patch list declares no ground here")
    assert D.flow_axis_said({}, *HULL, state)[0] == "+x"


# ----------------------------------------------------------------------- the stack said by count ----
def _fake(counts_per_node, T, layered, n):
    return SimpleNamespace(n=n, T=np.asarray(T), layered=np.asarray(layered, bool),
                           counts=lambda: np.asarray(counts_per_node, np.int64))


def test_layers_said_against_the_asked_count():
    T = [[0, 1, 2], [1, 2, 3], [2, 3, 4], [3, 4, 5]]
    counts = [6, 6, 6, 3, 3, 0]
    st = _fake(counts, T, [True, True, True, False], 6)
    out = PL.layers_said(st, np.ones(4), asked=6)
    # per triangle (fewest corner): 6, 3, 3, 0 (not layered)
    assert out["asked"] == 6 and out["built"] == 6 and out["half_of_asked"] == 3
    assert out["covered_share"] == 0.75 and out["half_share"] == 0.75 and out["full_share"] == 0.25
    assert "6 layers asked, 6 built" in out["words"] and "25% of the wall has none" in out["words"]
    # built short of the ask: no full stack, half judged against the ASKED count
    short = PL.layers_said(_fake([4] * 6, T, [True] * 4, 4), np.ones(4), asked=8)
    assert short["full_share"] == 0.0 and short["half_share"] == 1.0 and short["asked"] == 8


def _icosphere(r: float = 50.0, subdiv: int = 2):
    t = (1.0 + 5 ** 0.5) / 2.0
    V = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t),
         (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    F = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2), (10, 7, 6),
         (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5), (2, 4, 11), (6, 2, 10),
         (8, 6, 7), (9, 8, 1)]
    V = [np.asarray(v, float) / np.linalg.norm(v) for v in V]
    for _ in range(subdiv):
        mid: dict = {}

        def m(a, b):
            k = (min(a, b), max(a, b))
            if k not in mid:
                p = V[a] + V[b]
                V.append(p / np.linalg.norm(p))
                mid[k] = len(V) - 1
            return mid[k]
        F = [f for a, b, c in F for f in ((a, m(a, b), m(a, c)), (b, m(b, c), m(a, b)), (c, m(a, c), m(b, c)),
                                          (m(a, b), m(b, c), m(a, c)))]
    return np.asarray(V) * r, np.asarray(F, np.int64)


def test_build_says_the_stack_and_is_deterministic():
    V, T = _icosphere()
    a: dict = {}
    b: dict = {}
    PL.build(V, T, first=0.5, growth=1.2, n=4, rec=a)
    PL.build(V, T, first=0.5, growth=1.2, n=4, rec=b)
    assert a["layers_said"] == b["layers_said"]
    said = a["layers_said"]
    assert said["rule"] == PL.RULE_LAYERS_SAID and said["asked"] == 4 and said["built"] == 4
    assert said["covered_share"] > 0.99 and said["full_share"] > 0.99


def test_build_with_a_bare_patch_says_the_share():
    V, T = _icosphere()
    bare = V[:, 2] > 40.0                                  # a cap of the sphere with no layers
    rec: dict = {}
    PL.build(V, T, first=0.5, growth=1.2, n=4, rec=rec, bare_nodes=bare)
    said = rec["layers_said"]
    assert 0.0 < said["covered_share"] < 1.0
    assert said["full_share"] <= said["half_share"] <= said["covered_share"]


# ----------------------------------------------------------------------- fewer layers, never none ----
def test_prefer_fewer():
    first = {"covered_share": 0.3, "half_share": 0.3}
    assert BM.prefer_fewer(first, {"covered_share": 0.95, "half_share": 0.6})
    assert not BM.prefer_fewer(first, {"covered_share": 0.32, "half_share": 0.32})     # under FEWER_GAIN
    assert not BM.prefer_fewer(first, {"covered_share": 0.9, "half_share": 0.2})       # loses half-count wall
    note = BM.fewer_note(first, {"covered_share": 0.95, "half_share": 0.6, "words": "4 layers asked"}, True)
    assert note["kept"] == "per_spot" and "fewer layers" in note["words"] and note["rule"] == BM.RULE_FEWER


def test_fewer_layers_switch_exists():
    assert BM.FEWER_LAYERS_ON == [True] and 0.0 < BM.FEWER_TRY_BELOW <= 1.0
