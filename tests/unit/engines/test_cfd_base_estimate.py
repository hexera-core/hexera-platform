"""CFDREQ-51: the plan's base estimate is calibrated on what the lab's meshes built.

snappyHexMesh: the wall's faces at their priced factor (RUN-12's feature band) count in the castellated wall cells as
well as the layers. Measured on the lab's 11 external bodies meshed without thin bands (tree 5716d547, the CFD
board's 12-part set; one part had no priced factor): the estimate without the factor read 0.70-1.57 of what they
built, with it 0.63-1.15 - never far under, so a plan that fits by its estimate fits as built.
cfMesh / every re-plan: never budgeted under what the attempt before really built without its bands."""

from __future__ import annotations

import json

import pytest

from meshpipeline.engines import thin_body as TB
from meshpipeline.engines.snappy.snappy_runner import castellated_estimate, final_estimate

# part, background cells, wall faces area/wall cell^2, priced faces (RUN-12), distance-band cells (graded), wake and
# near-body box cells, layers, cells built - abc parts, snappyHexMesh, no thin bands (lab label cfthinB_5716d547)
PAIRS = [
    ("00008746", 250632, 132338, 221855, 2183682, 898794, 10, 5395817),
    ("00026250", 357216, 21569, 51516, 355864, 197138, 10, 1845515),
    ("00026497", 196416, 56863, 128732, 938328, 327053, 10, 3486186),
    ("00043928", 206700, 163355, 215846, 2714904, 1166461, 9, 4525990),
    ("00046824", 258216, 23167, 68098, 379106, 433422, 10, 2250623),
    ("00049962", 158760, 10116, 27150, 166627, 132281, 10, 936773),
    ("00054680", 272896, 33105, 47939, 543324, 640075, 10, 1521367),
    ("00071867", 336168, 51690, 59284, 847022, 519162, 10, 2360973),
    ("00111789", 351360, 12154, 21338, 200543, 141420, 1, 802012),
    ("00115996", 363072, 26090, 46628, 430437, 257438, 10, 2046409),
    ("00116175", 121770, 58284, 105689, 952908, 610452, 10, 2796644),
]


def _estimate(bg, faces, priced, bands, extra, n, *, calibrated: bool) -> float:
    # the same plan in the estimate's own terms: a unit wall cell at level 0, the area its faces, one distance band
    # holding the graded band cells
    ff = priced / faces if calibrated else 1.0
    d0 = bands / 2.0 / faces
    cast = castellated_estimate(area=float(faces), divisions=[bg, 1, 1], base_cell=1.0, surface_level=0,
                                near=(d0, 0), far=(d0, 0), face_factor=ff)
    fin = final_estimate(castellated=cast, budget=10 ** 12, area=float(faces), wall_cell=1.0, n_layers=n,
                         face_factor=ff)
    return float(fin) + extra


def test_the_face_factor_scales_the_castellated_wall_cells():
    one = castellated_estimate(area=100.0, divisions=[10, 1, 1], base_cell=1.0, surface_level=0, near=(0.0, 0),
                               far=(0.0, 0))
    two = castellated_estimate(area=100.0, divisions=[10, 1, 1], base_cell=1.0, surface_level=0, near=(0.0, 0),
                               far=(0.0, 0), face_factor=2.0)
    assert one == pytest.approx(10 + 550.0) and two == pytest.approx(10 + 1100.0)
    # never under the plain wall
    assert castellated_estimate(area=100.0, divisions=[10, 1, 1], base_cell=1.0, surface_level=0, near=(0.0, 0),
                                far=(0.0, 0), face_factor=0.5) == pytest.approx(one)


def test_the_calibrated_estimate_lands_where_the_lab_meshes_built():
    old = [built / _estimate(*p[1:7], calibrated=False) for p in PAIRS for built in (p[7],)]
    new = [built / _estimate(*p[1:7], calibrated=True) for p in PAIRS for built in (p[7],)]
    # before: up to 1.57 times what was planned (abc 00046824: 1.43 M planned, 2.25 M built)
    assert max(old) > 1.5
    # now: never more than 1.2 times the plan, and no plan more than about twice what is built
    assert max(new) <= 1.2 and min(new) >= 0.6
    assert sorted(new)[len(new) // 2] == pytest.approx(0.93, abs=0.08)


def _attempt(tmp_path, n, cells, rec):
    ws = tmp_path / "job" / f"attempt_{n}"
    (ws / "constant" / "polyMesh").mkdir(parents=True)
    (ws / "constant" / "polyMesh" / "owner").write_text(
        f'FoamFile {{ note "nPoints:10 nCells:{cells} nFaces:10 nInternalFaces:5"; }}\n')
    (ws / TB.FILE).write_text(json.dumps(rec))
    return ws


def test_a_re_plan_is_budgeted_on_what_the_attempt_before_built(tmp_path):
    # the attempt before built 6.0 M cells, 1.0 M of them its bands' plan: the next plan's base is 5.0 M, not the
    # 3.06 M estimate (abc 00116175 on cfMesh: 10.9 M built on a re-plan)
    _attempt(tmp_path, 1, 6_000_000, {"cells": 1_000_000, "engine": "cfmesh"})
    nxt = tmp_path / "job" / "attempt_2"
    nxt.mkdir(parents=True)
    assert TB.retry_base(nxt, 3_060_000) == pytest.approx(5_000_000, rel=1e-6)
    # ...and never lowered by it
    assert TB.retry_base(nxt, 7_000_000) == pytest.approx(7_000_000)
    # a first attempt keeps its estimate
    assert TB.retry_base(tmp_path / "job" / "attempt_1", 3_060_000) == pytest.approx(3_060_000)
