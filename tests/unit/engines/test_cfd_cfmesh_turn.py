# Responsibility: Verify CFDREQ-41 - an external snappyHexMesh mesh whose layer cover or y+ row misses the verdict is
# refused by the layer-stack gate (the y+ row's own measure, CFDREQ-22, unchanged), so the next engine gets its turn
# with this mesh kept; the refusal and the kept mesh's concern say which in plain words; and with the edges at the wall
# level the stack is not marked for the relative retry that would spend that turn.
# Boundaries: pure over small workspace files and dictionary text; no mesher is run.
from __future__ import annotations

from tests.unit.engines.test_cfd_edge_level import EDGES, WC
from tests.unit.engines.test_cfd_external_wall import SHM, _ask
from tests.unit.engines.test_cfd_layer_stack_switch import _Ctx, _ws

from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines.snappy import flow_gates as FG
from meshpipeline.pipeline import engine_fallback as EF


def _q(cover: float, share: float | None, met: bool | None) -> dict:
    rows = [] if share is None else [{"id": "c1", "field": "layers:y_plus", "met": met, "bl_area_met_pct": share}]
    return {"layer_coverage_pct": cover, "requirements": {"rows": rows}}


def test_the_y_plus_row_missed_refuses_a_well_covered_stack(tmp_path):
    _ws(tmp_path)
    got = CR.stack_lost(tmp_path, _q(91.0, 77.9, False))
    assert got["coverage_pct"] == 91.0 and got["bl_area_met_pct"] == 77.9 and got["bl_row"] == "c1"
    assert CR.stack_lost(tmp_path, _q(91.0, 84.0, True)) is None          # the row met: nothing to answer
    assert CR.stack_lost(tmp_path, _q(91.0, None, None)) is None          # no such row: the cover alone decides
    low = CR.stack_lost(tmp_path, _q(61.8, 40.0, False))                   # under the cover bar: as before
    assert low["coverage_pct"] == 61.8
    assert CR.stack_lost(_ws(tmp_path / "int", flow="internal"), _q(91.0, 50.0, False)) is None


def test_the_refusal_says_which_row_and_the_ladder_reads_its_distance(tmp_path):
    _ws(tmp_path)
    ok, why = FG._gate_layer_stack(_Ctx(tmp_path, _q(91.0, 77.9, False)))
    assert not ok and "only 77.9% of the wall has the 10 cells across its boundary layer" in str(why)
    assert getattr(why, "facts", {}).get("bl_area_met_pct") == 77.9
    ok, why = FG._gate_layer_stack(_Ctx(tmp_path, _q(61.8, 40.0, False)))
    assert not ok and "under the 80% the layer row needs" in str(why)
    # of two refused meshes the one nearer its bar is kept (LAD-cfd-9): the y+ row's share against its 80%
    assert EF.gate_distance("layer_stack", {}, {"coverage_pct": 91.0, "bl_area_met_pct": 77.9}) == 80.0 - 77.9
    assert EF.gate_distance("layer_stack", {}, {"coverage_pct": 61.8, "bl_area_met_pct": 40.0}) == 80.0 - 61.8
    c = EF.deliverable_refusal("layer_stack", {}, {"coverage_pct": 91.0, "layers": 10, "bl_area_met_pct": 77.9})
    assert "stands on 91% of the wall, but only 78% of the wall has the 10 cells across" in c["words"]


def test_edges_at_the_wall_level_leave_no_relative_retry_to_spend_the_turn():
    ask = _ask("10 m/s", 0.06)
    out = CR.snappy_dict(ask, EDGES + SHM, wall_cell_m=WC, relative_ok=True, relative_now=False)
    assert CR.feature_level_of(out) == 4 and not CR._edges_past_wall(out)
    assert CR.RELATIVE_ON_RETRY_KEY not in out
    # a small wall keeps its finer edges (CFDREQ-40), and with them the relative retry (CFDREQ-33)
    small = CR.snappy_dict(_ask("10 m/s", 0.06), EDGES + SHM, wall_cell_m=WC, relative_ok=True, relative_now=False,
                           bridge={"faces": CR.EDGE_MIN_WALL_FACES - 1, "room": 1e9})
    assert CR._edges_past_wall(small) and CR.RELATIVE_ON_RETRY_KEY in small
