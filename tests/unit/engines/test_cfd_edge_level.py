# Responsibility: Verify CFDREQ-40 - on an external body the sharp edges (snappyHexMesh's feature-edge refinement) are
# refined only as far as the planned layer stack fits their cells, never coarser than the wall's own level; the
# internal case, the laminar band and a size the user typed keep their levels; the layer row says what was done.
# Boundaries: pure over dictionary text; no mesher is run.
from __future__ import annotations

import re

import pytest
from tests.unit.engines.test_cfd_external_wall import SHM, _ask

from meshpipeline.contracts.decision_record import RULES_VERSION
from meshpipeline.engines import cfd_requirements as CR

WC = 0.0004                                                # the stack about 1.7 plain wall cells deep
EDGES = ('castellatedMeshControls { features ( { file "body.eMesh"; level 6; } { file "ground-contact.eMesh"; '
         'level 6; } ); refinementSurfaces { body { level (4 4); } } resolveFeatureAngle 25; }\n')


def _dict(wall: int, feat: int) -> str:
    return (f'castellatedMeshControls {{ features ( {{ file "body.eMesh"; level {feat}; }} ); refinementSurfaces '
            f'{{ body {{ level ({wall} {wall}); }} }} resolveFeatureAngle 25; }}\n')


def _num(text: str, key: str) -> float | None:
    m = re.search(rf"\b{key}\s+([-+0-9.eE]+)\s*;", text)
    return float(m.group(1)) if m else None


def test_the_rulebook_holds_the_rule():
    assert int(RULES_VERSION) >= 137


def test_a_stack_as_deep_as_the_wall_cell_keeps_the_edges_at_the_wall_level():
    out, edge = CR.feature_level_for_stack(_dict(5, 7), stack_m=0.002, wall_cell_m=0.002)
    assert CR.feature_level_of(out) == 5
    assert edge == {"from": 7, "to": 5, "cell_m": pytest.approx(0.002), "stack_m": pytest.approx(0.002)}


def test_the_edges_stay_as_fine_as_the_stack_fits():
    # a stack 0.59 of the wall cell: one level finer holds it (1.18 times that cell), two levels do not (2.4 times)
    out, edge = CR.feature_level_for_stack(_dict(3, 5), stack_m=0.616e-3, wall_cell_m=1.042e-3)
    assert CR.feature_level_of(out) == 4 and edge["to"] == 4 and edge["cell_m"] == pytest.approx(0.521e-3)
    # a stack far thinner than the edge cells: the plan's level is kept, and nothing is said
    out, edge = CR.feature_level_for_stack(_dict(3, 5), stack_m=0.05e-3, wall_cell_m=1.042e-3)
    assert out == _dict(3, 5) and edge is None


def test_never_coarser_than_the_wall_and_nothing_to_read_is_unchanged():
    # a stack deeper than the wall cell itself: the edges go to the wall's level, no coarser
    out, _ = CR.feature_level_for_stack(_dict(5, 7), stack_m=0.01, wall_cell_m=0.002)
    assert CR.feature_level_of(out) == 5
    # edges at the wall level already, no features entry, no stack: unchanged
    assert CR.feature_level_for_stack(_dict(5, 5), stack_m=0.002, wall_cell_m=0.002) == (_dict(5, 5), None)
    plain = "castellatedMeshControls { refinementSurfaces { body { level (5 5); } } }\n"
    assert CR.feature_level_for_stack(plain, stack_m=0.002, wall_cell_m=0.002) == (plain, None)
    assert CR.feature_level_for_stack(_dict(5, 7), stack_m=0.0, wall_cell_m=0.002)[1] is None


def test_only_the_bodys_own_feature_edges_change():
    out, edge = CR.feature_level_for_stack(EDGES, stack_m=WC, wall_cell_m=WC)
    assert edge is not None and CR.feature_level_of(out) == 4
    assert 'file "ground-contact.eMesh"; level 6;' in out          # the contact line keeps its own level


def test_the_external_body_plan_refines_its_edges_as_far_as_the_stack_fits():
    ask = _ask("10 m/s", 0.06)
    out = CR.snappy_dict(ask, EDGES + SHM, wall_cell_m=WC, relative_ok=True, relative_now=False)
    n = int(_num(out, "nSurfaceLayers"))
    stack = CR._stack_depth(_num(out, "firstLayerThickness"), _num(out, "expansionRatio") or 1.2, n, None)
    assert stack > CR.FEATURE_CELL_STACK_MAX * WC / 2                # one level finer would not hold it
    assert CR.feature_level_of(out) == 4
    assert ask.edge_level and ask.edge_level["from"] == 6 and ask.edge_level["to"] == 4
    row = ask.rows[ask.rid("layers:y_plus")]
    assert "sharp edges are meshed with cells of" in row["note"] and f"{n}-layer stack" in row["note"]
    assert row["edge_level"] == {"from": 6, "to": 4}


def test_the_internal_case_and_a_typed_size_keep_their_edges():
    internal = CR.snappy_dict(_ask("10 m/s", 0.06), EDGES + SHM, wall_cell_m=WC, relative_now=False)
    assert CR.feature_level_of(internal) == 6
    typed = _ask("10 m/s", 0.06)
    typed.wall_m = WC                                              # the user typed the size at the walls
    out = CR.snappy_dict(typed, EDGES + SHM, wall_cell_m=WC, relative_ok=True, relative_now=False)
    assert CR.feature_level_of(out) == 6 and typed.edge_level is None


def test_a_small_wall_keeps_its_edge_cells():
    # under EDGE_MIN_WALL_FACES faces at its own cell, every stop of the stack steps it down over most of the wall
    small = _ask("10 m/s", 0.06)
    out = CR.snappy_dict(small, EDGES + SHM, wall_cell_m=WC, relative_ok=True, relative_now=False,
                         bridge={"faces": CR.EDGE_MIN_WALL_FACES - 1, "room": 1e9})
    assert CR.feature_level_of(out) == 6 and small.edge_level is None
    big = _ask("10 m/s", 0.06)
    out = CR.snappy_dict(big, EDGES + SHM, wall_cell_m=WC, relative_ok=True, relative_now=False,
                         bridge={"faces": CR.EDGE_MIN_WALL_FACES, "room": 1e9})
    assert CR.feature_level_of(out) == 4 and big.edge_level is not None


def test_the_refusal_blames_finer_faces_only_where_there_are_some(tmp_path):
    (tmp_path / "system").mkdir()
    shm = tmp_path / "system" / "snappyHexMeshDict"
    shm.write_text(_dict(5, 7))
    assert CR.edges_finer_than_wall(tmp_path)
    shm.write_text(_dict(5, 5))
    assert not CR.edges_finer_than_wall(tmp_path)
    assert CR.edges_finer_than_wall(tmp_path / "missing")          # unreadable: the old words stand
