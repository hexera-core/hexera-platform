"""CFDREQ-50: on a wall-function ask the y+ row says what share of the wall has its first cell at the height asked,
and what y+ the rest of the wall sees (thinner and thicker apart) - whatever the stack was written as."""

from __future__ import annotations

from tests.unit.engines.test_cfd_y_plus_measured import _case, _q, _y_row

from meshpipeline.engines import cfd_requirements as CR
from meshpipeline.engines import layer_census as LC


def _ask_q(written: float, *, at_ask: float, under: float, under_r: float, over: float, over_r: float) -> dict:
    q = _q(written, written, at_plan=at_ask + over)
    q.update({"layer_area_at_ask_pct": at_ask, "layer_under_ask_area_pct": under, "layer_under_first_vs_ask": under_r,
              "layer_over_ask_area_pct": over, "layer_over_first_vs_ask": over_r})
    return q


def test_a_plain_stack_says_the_share_at_the_ask_and_the_y_plus_of_the_rest(tmp_path):
    # the lab's wall-function parts with the stack left in metres: first cell at the ask on 61-69% of the wall, the
    # thin parts' faces far thinner (y+ 3-10)
    ws, _ask, written, _n, _h = _case(tmp_path, 10.0)
    row = _y_row(CR.report(ws, _ask_q(written, at_ask=65.0, under=25.0, under_r=0.2, over=10.0, over_r=1.6),
                           "snappy"))
    said = row["delivered"]
    assert "at the height asked (0.7 to 1.3 times it, a y+ estimate of about 50) on 65% of the wall" in said
    assert "under the 80% the row needs" in said
    assert "on 25% it is thinner (about 0.2 times the height, a y+ estimate of about 10)" in said
    assert "on 10% it is thicker (about 1.6 times the height, a y+ estimate of about 80)" in said
    assert "wall treatment that works at any y+" in said


def test_a_wall_all_at_the_ask_says_so_without_a_rest(tmp_path):
    ws, _ask, written, _n, _h = _case(tmp_path, 10.0)
    row = _y_row(CR.report(ws, _ask_q(written, at_ask=97.0, under=0.2, under_r=0.5, over=2.8, over_r=1.4),
                           "snappy"))
    said = row["delivered"]
    assert "on 97% of the wall" in said and "the row needs" not in said
    assert "thinner" not in said            # under half a percent is not said
    assert "on 3% it is thicker" in said
    assert "works at any y+" not in said


def test_no_share_measured_says_nothing_new():
    assert CR.ask_share_words({}, 30.0) == ""


def test_the_census_summary_carries_the_rest_of_the_wall_by_area():
    per = {"a": {"area_m2": 3.0, "faces": 30, "planned_first_m": 1e-3, "area_at_plan": 0.5, "coverage_at_plan_pct": 50,
                 "area_at_ask": 0.6, "under_ask_area": 0.3, "under_first_vs_ask": 0.25, "over_ask_area": 0.1,
                 "over_first_vs_ask": 1.5, "first_cell_m": 1e-3},
           "b": {"area_m2": 1.0, "faces": 10, "planned_first_m": 1e-3, "area_at_plan": 1.0, "coverage_at_plan_pct": 100,
                 "area_at_ask": 1.0, "under_ask_area": 0.0, "under_first_vs_ask": None, "over_ask_area": 0.0,
                 "over_first_vs_ask": None, "first_cell_m": 1e-3}}
    s = LC.wall_summary(per)
    assert s["area_at_ask_pct"] == 70.0
    assert s["under_ask_area_pct"] == 22.5 and s["under_first_vs_ask"] == 0.25
    assert s["over_ask_area_pct"] == 7.5 and s["over_first_vs_ask"] == 1.5
    hq = LC.height_quality(per)
    assert hq["layer_under_ask_area_pct"] == 22.5 and hq["layer_over_first_vs_ask"] == 1.5


# ---------------------------------------------------- CFDREQ-52: a wall-function ask is judged on the first cell --
def _wf_q(written: float, *, treated: float, at: float, small: float, thick: float, thin: float) -> dict:
    # the quality record as a census at the written first layer leaves it; layers stand on 24.5% (the aircraft)
    return {"cells": 400_000, "layer_coverage_pct": 24.5, "layer_coverage_basis": "height",
            "layer_first_planned_m": written, "layer_area_at_plan_pct": at, "layer_first_cell_m": 0.4 * written,
            "layer_first_vs_plan": 0.4, "layer_area_at_ask_pct": at, "layer_area_treated_pct": treated,
            "layer_small_cells_area_pct": small, "layer_small_first_vs_ask": 0.3, "layer_miss_thick_area_pct": thick,
            "layer_miss_thin_area_pct": thin}


def _row(rep: dict, field: str) -> dict:
    return next(r for r in rep["rows"] if r["field"] == field)


def _wf(tmp_path, **kw):
    ws, _ask, written, _n, _h = _case(tmp_path, 10.0)
    q = _wf_q(written, **kw)
    q2 = {**q, **CR.wall_function_cover(ws, q)}
    rep = CR.report(ws, q2, "snappy")
    # the layer row as a request for 3 layers reads it (CFDREQ-52: judged on the treated share)
    return ws, q2, _row(rep, "layers:y_plus"), CR._layers_row({"layers": {"count": 3}}, q2, "3 layers set")


def test_a_wall_all_at_the_ask_is_a_clean_wall_function_mesh(tmp_path):
    ws, q2, y, lay = _wf(tmp_path, treated=97.0, at=96.0, small=1.0, thick=2.0, thin=1.0)
    assert q2["layer_coverage_pct"] == 97.0 and q2["layer_coverage_layers_pct"] == 24.5
    assert q2["layer_coverage_basis"] == CR.WF_BASIS
    assert y["met"] is True and y["rule"] == CR.RULE_WF_COVER and lay["met"] is True
    assert y["delivered"].startswith("a y+ estimate of about 50 on 96% of the wall as asked")
    assert "wall treatment that works at any y+" not in y["delivered"]


def test_a_mixed_wall_passes_its_layers_and_the_y_plus_is_a_note_that_leads_with_the_ask(tmp_path):
    from meshpipeline.engines.verdict_limits import coverage_words
    ws, q2, y, lay = _wf(tmp_path, treated=86.0, at=60.0, small=26.0, thick=10.0, thin=4.0)
    # the layer row passes on the treated share: a thin part's small cell is no meshing miss
    assert lay["met"] is True and "on 26% the cells are smaller than the ask because the part is thin there" in         lay["delivered"] and "prism layers themselves stand on 24.5% of the wall" in lay["delivered"]
    # the y+ row is a note (a missed ask row is delivered with notes, never a blocker), the truth first
    assert y["met"] is False
    d = y["delivered"]
    assert d.startswith("a y+ estimate of about 50 on 60% of the wall as asked; about 15 on 26% because the part is thin there "
                        "(cells are smaller than the first layer you asked for)")
    assert "missed: 10% thicker than asked and 4% thinner than asked where the cells are bigger" in d
    assert d.endswith("Use a wall treatment that works at any y+, or ask for a resolved wall")
    said = coverage_words(q2, 86.0, 80.0)
    assert said.startswith("Wall functions need the first cell at the height asked: the wall is treated on 86%")
    # the layer-stack gate (CFDREQ-28) reads the treated share
    assert CR.stack_lost(ws, q2) is None


def test_a_wall_nearly_all_under_the_ask_leads_with_the_thin_share(tmp_path):
    # the lab's setup 1 (1.5 mm typed over thin bodies): 99% of the wall's cells under the ask
    ws, q2, y, lay = _wf(tmp_path, treated=99.6, at=0.6, small=99.0, thick=0.2, thin=0.2)
    assert lay["met"] is True and y["met"] is False
    assert y["delivered"].startswith("a y+ estimate of about 15 on 99% of the wall because the part is thin there (cells are "
                                     "smaller than the first layer you asked for); about 50 on 0.6% as asked")


def test_a_wall_bigger_than_the_ask_without_layers_is_a_real_miss(tmp_path):
    ws, _ask, written, _n, _h = _case(tmp_path, 10.0)
    q = _wf_q(written, treated=40.0, at=30.0, small=10.0, thick=55.0, thin=5.0)
    q2 = {**q, **CR.wall_function_cover(ws, q)}
    y = _row(CR.report(ws, q2, "snappy"), "layers:y_plus")
    assert y["met"] is False and "missed: 55% thicker than asked" in y["delivered"]
    assert y["y_plus_measured"] == 50.0       # the at-ask cell's y+; the row is missed on its share


def test_a_resolved_wall_keeps_its_layer_count(tmp_path):
    # no wall-function row in the plan: the coverage stands as counted
    ws, _ask, written, _n, _h = _case(tmp_path, 0.5, typed=True)
    q = _wf_q(written, treated=90.0, at=30.0, small=60.0, thick=5.0, thin=5.0)
    assert CR.wall_function_cover(ws, q) == {}
