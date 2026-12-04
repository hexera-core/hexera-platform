# Responsibility: Verify the measured jump from a whole layer stack's last layer to the cell over it (CFDREQ-910): read
# on the mesh by the layer census, gathered over the walls with its median and worst, and a plain warning past 5 times.
from __future__ import annotations

from tests.unit.engines.test_layer_census import _write_column_mesh

from meshpipeline.engines.layer_census import CORE_JUMP_WARN, census, core_jump


def test_the_cell_over_a_whole_stack_is_measured_against_its_last_layer(tmp_path):
    pm = tmp_path / "polyMesh"
    _write_column_mesh(pm, [0.05, 0.06, 0.072, 0.5, 1.0])
    per, _why = census(pm, 3, ["wall"])
    assert per["wall"]["core_jump_median"] == round(0.5 / 0.072, 2)
    assert per["wall"]["core_jump_area"] == 1.0


def test_a_stack_short_of_the_layers_asked_has_no_jump_read(tmp_path):
    pm = tmp_path / "polyMesh"
    _write_column_mesh(pm, [0.05, 0.5, 1.0])
    per, _why = census(pm, 3, ["wall"])
    assert "core_jump_median" not in per["wall"]


def test_a_large_jump_is_warned_with_its_fix(tmp_path):
    pm = tmp_path / "polyMesh"
    # 5 layers from 0.05 growing 1.2 end at 0.104 under a 0.9 cell: about 9 times
    _write_column_mesh(pm, [0.05, 0.06, 0.072, 0.0864, 0.10368, 0.9, 1.0])
    out = core_jump(census(pm, 5, ["wall"])[0])
    assert out["median"] == round(0.9 / 0.10368, 1) and out["worst"] >= out["median"]
    assert out["median"] > CORE_JUMP_WARN == 5.0
    # LAD-cfd-tmp5: one figure, said as what it is (the worst stays in the record, never said beside it)
    assert "about 9 times the last layer's height (the middle value over the wall)" in out["words"]
    assert "worst" not in out["words"]
    assert "more layers or a larger growth" in out["words"]


def test_the_jump_past_the_warning_is_a_missed_limit_in_the_verdict():
    from meshpipeline.engines import verdict_limits as VL
    assert VL._CORE_JUMP_WARN == CORE_JUMP_WARN
    q = {"layer_to_core_jump": {"median": 13.0, "worst": 25.0}}
    rows = VL.inputs_for(engine="bodyfit", topology="internal", manifest={"quality": q}, valid=True,
                         layers_planned=True)["limits"]
    row = next(r for r in rows if r["key"] == "layer_to_core_jump")
    assert row["measured"] == 13.0 and row["limit"] == CORE_JUMP_WARN and row["op"] == "<="
    rows = VL.inputs_for(engine="bodyfit", topology="internal", manifest={"quality": q}, valid=True,
                         layers_planned=False)["limits"]
    assert not any(r["key"] == "layer_to_core_jump" for r in rows)     # no layers planned: no jump to judge


def test_a_graded_stack_is_not_warned(tmp_path):
    pm = tmp_path / "polyMesh"
    _write_column_mesh(pm, [0.05, 0.06, 0.072, 0.2, 1.0])
    out = core_jump(census(pm, 3, ["wall"])[0])
    assert out["median"] < CORE_JUMP_WARN and "words" not in out


def test_nothing_measured_is_no_record():
    assert core_jump({}) == {} and core_jump({"wall": {"area_m2": 1.0}}) == {}
