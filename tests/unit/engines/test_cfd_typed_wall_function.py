# Responsibility: Verify CFDREQ-52 on a TYPED wall-function y+ (the aircraft of 30 Nov, job 4655ada4: y+ 30 from the
# settings) and RUN-19: the plan row carries the wall-function facts, the first cells are measured on the mesher and
# read home, and first cells that could not be measured are said - never judged on the layer count.
# Boundaries: the case as the dict writer leaves it (snappy_dict, the plan files), a small ascii polyMesh, the quality
# record as finalize builds it; then the readers the delivery takes (report rows, the verdict's layer row).
from __future__ import annotations

import pytest
from tests.unit.engines.test_cfd_external_wall import SHM, _ext, _num
from tests.unit.engines.test_cfd_requirements import _read
from tests.unit.engines.test_layer_census import _write_column_mesh

from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines import layer_census as LC
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines import verdict_limits as VL


def _case(tmp_path, *, typed_y_plus: float | None = 30.0, first_cell_of_written: float = 1.0):
    """The aircraft's ask - air at 10 m/s on a 1.3 m body, y+ 30 typed, 3 layers growing 1.2 - planned on 6 mm wall
    cells, with a mesh whose first cell is `first_cell_of_written` times the first layer written."""
    layers = [{"what": "count", "value": 3, "unit": "none", "quote": "3 boundary layers"},
              {"what": "growth", "value": 1.2, "unit": "none", "quote": "1.2 times"}]
    if typed_y_plus is not None:
        layers.insert(0, {"what": "y_plus", "value": typed_y_plus, "unit": "none", "quote": "y+ about 30"})
    req, _d, _ = _read("y+ about 30. 3 boundary layers, each 1.2 times the one under it", layers=layers)
    sec = CR.with_conditions(MR.section("used", requirements=req), {"request_txt": _ext("10 m/s"),
                                                                    "intake_patches": [], "purpose": "external_cfd"})
    ask = CR.Ask(MR.requirements_of(sec), "snappy")
    ask.length_m, ask.length_from = 1.3, "the body's length"
    out = CR.snappy_dict(ask, SHM, wall_cell_m=0.006)
    ws = tmp_path / "case"
    (ws / "system").mkdir(parents=True)
    (ws / "system" / "snappyHexMeshDict").write_text(out)
    MR.write(ws, sec)
    ask.write(ws)
    (ws / "patches_contract.txt").write_text("  • wall  →  type wall\n  • side  →  type patch\n")
    (ws / "flow_topology").write_text("external")
    written = float(_num(out, "firstLayerThickness"))
    _write_column_mesh(ws / "constant" / "polyMesh", [first_cell_of_written * written, 1.2 * written, 1.0, 1.0])
    return ws, ask, written


def _rows(ws, q) -> dict:
    return {r["field"]: r for r in CR.report(ws, q, "snappy")["rows"]}


def _layer_row(q) -> dict:
    inp = VL.inputs_for(engine="snappy", topology="external", manifest={"quality": q}, valid=True,
                        layers_planned=True)
    return next(r for r in inp["limits"] if r["key"] == "layer_coverage_pct")


def _no_walk_here(monkeypatch):
    # the worker: a walk of this mesh does not fit its memory (RUN-17's guard)
    monkeypatch.setattr(LC, "CENSUS_MEMORY_SHARE", 1e-12)


def test_a_typed_wall_function_y_plus_plans_a_wall_function_row(tmp_path):
    ws, ask, written = _case(tmp_path)
    row = ask.rows[ask.rid("layers:y_plus")]
    assert row["treatment"] == "functions" and row["y_plus_expected"] == pytest.approx(30.0, rel=0.02)
    assert row["first_m"] == pytest.approx(written, rel=1e-3)
    assert CR._wall_function_row(ws) is not None
    # a resolved y+ typed is no wall-function ask
    req, _d, _ = _read("y+ 1", layers=[{"what": "y_plus", "value": 1, "unit": "none", "quote": "y+ 1"}])
    sec = CR.with_conditions(MR.section("used", requirements=req), {"request_txt": _ext("10 m/s"),
                                                                    "intake_patches": [], "purpose": "external_cfd"})
    lo = CR.Ask(MR.requirements_of(sec), "snappy")
    lo.first_layer(length_m=1.3, length_from="the body's length")
    assert lo.rows[lo.rid("layers:y_plus")].get("treatment") is None


def test_the_first_cells_measured_on_the_mesher_judge_the_wall_at_home(tmp_path, monkeypatch):
    ws, ask, written = _case(tmp_path)
    got = CR.measure_first_cells(ws)                   # on the mesher, beside the mesh
    rec = got[CR.FIRST_CELLS_KEY]
    assert rec["planned_m"] == pytest.approx(written) and rec["figures"]["layer_area_treated_pct"] == 100.0
    _no_walk_here(monkeypatch)                         # at home: the worker could not walk it
    q = {"cells": 15_000_000, "layer_coverage_pct": 19.0, "layer_coverage_source": "overall", **got}
    q.update(CR.wall_function_cover(ws, q))            # snappy finalize
    assert q["layer_coverage_basis"] == CR.WF_BASIS and q["layer_coverage_pct"] == 100.0
    assert q["layer_coverage_layers_pct"] == 19.0
    rows = _rows(ws, q)
    y = rows["layers:y_plus"]
    assert y["rule"] == CR.RULE_WF_COVER and y["met"] is True
    assert "on 100% of the wall as asked" in y["delivered"]
    lay = CR._layers_row(ask.req, q, "3 layers on every wall")   # the count row as the plan applied it
    assert lay.get("rule") == CR.RULE_WF_COVER and "at the height asked on 100% of the wall" in lay["delivered"]
    v = _layer_row(q)
    assert v["measured"] == 100.0 and v["label"].startswith("Wall with its first cell at the height asked")
    assert v["said"].startswith("Wall functions need the first cell at the height asked")


def test_first_cells_not_measured_are_said_and_never_judged_on_the_layer_count(tmp_path, monkeypatch):
    ws, ask, _written = _case(tmp_path)
    _no_walk_here(monkeypatch)                         # no record from the mesher, and no walk here
    q = {"cells": 15_000_000, "layer_coverage_pct": 19.0, "layer_coverage_source": "overall"}
    q.update(CR.wall_function_cover(ws, q))
    assert q["layer_coverage_basis"] == CR.WF_UNMEASURED and q["layer_coverage_pct"] is None
    assert q["layer_coverage_layers_pct"] == 19.0 and "not walked" in q["layer_first_cells_note"]
    rows = _rows(ws, q)
    rows["layers:count"] = CR._layers_row(ask.req, q, "3 layers on every wall")
    for f in ("layers:y_plus", "layers:count"):
        assert rows[f]["met"] is None, f
        assert "not measured" in rows[f]["delivered"] and "not walked" in rows[f]["delivered"]
    assert "y+ estimate of about" not in rows["layers:y_plus"]["delivered"]
    v = _layer_row(q)
    assert v["measured"] is None                        # listed as unmeasured: decides nothing
    assert v["said"].startswith("Not measured: wall functions need the first cell")
    assert "prism layers stand on 19% of the wall" in v["said"]
    # the CFDREQ-28 stack check never reads the layer count of such a wall either
    assert CR.stack_lost(ws, q) is None


def test_a_mesher_that_could_not_walk_it_is_said_as_its_reason(tmp_path, monkeypatch):
    ws, _ask, written = _case(tmp_path)
    q = {"layer_coverage_pct": 19.0, CR.FIRST_CELLS_KEY: {"planned_m": written, "why": "not walked: too big"}}
    q.update(CR.wall_function_cover(ws, q))
    assert q["layer_coverage_basis"] == CR.WF_UNMEASURED
    assert q["layer_first_cells_note"] == "not walked: too big (on the machine that built it)"


def test_the_mesher_measures_nothing_without_a_wall_function_plan_or_a_mesh(tmp_path):
    ws, _ask, _w = _case(tmp_path, typed_y_plus=None)  # no y+ typed: the conditions' own y+
    assert CR.measure_first_cells(tmp_path / "empty") == {}
    (ws / "constant" / "polyMesh" / "owner").unlink()
    assert CR.measure_first_cells(ws) in ({},)


def test_the_remote_payload_carries_what_the_mesher_census_reads():
    from meshpipeline.engines.snappy.drivers import REMOTE_WORKSPACE_FACTS
    from meshpipeline.engines.thin_body import FILE as THIN_FILE
    assert {CR.PLAN_FILE, "patches_contract.txt", THIN_FILE} <= set(REMOTE_WORKSPACE_FACTS)
