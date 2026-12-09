"""A flawless body-fitted delivery has to get through its own gates.

NOTHING CROSSED THIS BOUNDARY, which is why two gates that prove the route's whole claim could
never pass on any real run. `measure.*` returns one set of keys, `finalize.quality_of` copies a
whitelist of them into the manifest, the manifest goes to disk as json, and
`gate_chain._gate_position` / `_gate_across` read it back and hand it to `gates.*`. Each half was
tested on its own and the halves did not agree:

  - the wall_position whitelist named "mean_m" and "p50_m", which `wall_position_error` has never
    returned, so `gates.gate_position` refused at `_unreadable(area_weighted_mean_m=None)` before
    comparing a single bar;
  - `area_share_over` is keyed by the float bar itself and json turns 5.0e-6 into "5e-06", so the
    tail arm refused a mesh for carrying "no area share beyond 5.0 um" when it carried exactly
    that;
  - `_gate_across` rebuilt a three-key dict, so `gate_across`'s quantisation arm never saw `modes`
    and its `all_gaps_off` arm could not fire;
  - and `measure.cells_across` leaves `across` None "filled by the caller", which the only caller
    never filled.

Taken together: a mesh with every stage exit 0, 0 illegal faces, both regions Mesh OK, a conformal
interface and a wetted wall 0.000407 um from the CAD was refused at the manifest boundary. On the
one measured build of this engine that is 28.34 h thrown away.

The fixtures below are the REAL key sets, copied from `measure.cells_across` (measure.py:1320) and
`measure.wall_position_error` (measure.py:2043). If a measurement's keys change, these change with
it and this test is the thing that notices.
"""
from __future__ import annotations

import json

import pytest

import meshpipeline.engines.bodyfit.finalize as F
import meshpipeline.engines.bodyfit.gates as G
import meshpipeline.engines.bodyfit.gate_chain as GC
from meshpipeline.engines.gates import GateCtx, run_gates
from meshpipeline.engines.registry import get_spec

#: `measure.cells_across`'s report for the delivered plate: a 100.6401 um median passage, one
#: width population, CV 0.57%. `across` is None exactly as that function leaves it.
ACROSS = {"walls": 7, "widths_m": [100.64e-6] * 7, "median_m": 100.6401e-6,
          "cv": 0.005739, "modes": [(100.6401e-6, 1.0)], "modes_all": [(100.6401e-6, 1.0)],
          "all_gaps_off": False, "across": None, "why": ""}

#: `measure.wall_position_error`'s report for the same mesh: 0.000407 um area-weighted over
#: 2,749,185 faces. The `area_share_over` key is a STRING here on purpose - that is what comes
#: back through json, and the in-memory float key is what hid the defect.
POS = {"faces": 2_749_185, "area_weighted_mean_m": 4.07e-10, "median_m": 2.3e-9,
       "p95_m": 1.1e-8, "p99_m": 1.9e-8, "max_m": 4.0e-8,
       "area_share": [1.0, 0.0, 0.0], "area_share_over": {"5e-06": 0.0},
       "per_axis": {"x": {"faces": 100, "area_share": 1.0, "mean_m": 1.9141e-6,
                          "mean_area_weighted_m": 1.9141e-6, "max_m": 2.0e-6}},
       "depth_axis": 1, "workers": 8, "parallel_fallback": None, "why": ""}

#: `measure.cell_from_patch_areas`: the pitch measured off the mesh's own faces.
CELL = {"cell_m": [7.739e-6, 1.07e-4, 1.006036e-4], "why": "from the patch face areas"}

ACROSS_AXIS = 0


def _flawless_report() -> dict:
    """What `runner._run_bodyfit_local` writes for a delivery with nothing wrong with it."""
    across = dict(ACROSS)
    # the caller fills the count off the measured pitch, which is what `runner._measure_region`
    # now does; `gates.gate_across` recomputes it and stays the authority
    across["across"] = across["median_m"] / CELL["cell_m"][ACROSS_AXIS]
    return {
        "plan": {"across_axis": ACROSS_AXIS, "depth_axis": 1,
                 "facts": {"cells_across": 13.0, "across_axis": ACROSS_AXIS}},
        "stages": [{"name": "blockMesh", "argv": ["blockMesh"], "rc": 0},
                   {"name": "snappyHexMesh", "argv": ["snappyHexMesh", "-overwrite"], "rc": 0},
                   {"name": "splitMeshRegions", "argv": ["splitMeshRegions"], "rc": 0},
                   {"name": "checkMesh.fluid", "argv": ["checkMesh", "-region", "fluid"], "rc": 0},
                   {"name": "checkMesh.solid", "argv": ["checkMesh", "-region", "solid"], "rc": 0}],
        "exits": {"blockMesh": 0, "snappyHexMesh": 0, "splitMeshRegions": 0},
        "snap": {"finished": True, "illegal": 0, "snapped_cells": 61_512_000,
                 "layer_cells": None, "why": ""},
        "split": {"regions": 2, "why": ""},
        "zones": {"fluid": 48_700_000, "solid": 12_812_000},
        "conformal": {"faces": [2_749_185, 2_749_185], "count_match": True,
                      "area_m2": [1.0, 1.0], "area_rel_diff": 0.0, "diag_m": 0.2,
                      "tol_m": 1e-9, "worst_centre_distance_m": 0.0,
                      "position_match": True, "conformal": True, "why": ""},
        "coupled": {"regions": ["fluid", "solid"],
                    "groups": {"fluid": ["fluid"], "solid": ["solid"]},
                    "mapped_patches": ["fluid:fluid_to_solid", "solid:solid_to_fluid"]},
        "regions": {
            "fluid": {"type": "fluid", "checkmesh_ok": True, "checkmesh_why": "Mesh OK",
                      "patches": {"inlet": 1200, "outlet": 1200,
                                  "fluid_to_solid": 2_749_185},
                      "wall_patch": "fluid_to_solid", "wall_faces": 2_749_185,
                      "cell": CELL, "across": across, "position": POS},
            "solid": {"type": "solid", "checkmesh_ok": True, "checkmesh_why": "Mesh OK",
                      "patches": {"domain_box": 500, "solid_to_fluid": 2_749_185}},
        },
        "regions_found": ["fluid", "solid"], "regions_expected": ["fluid", "solid"],
        "mesh_ok": True,
    }


@pytest.fixture()
def delivered(tmp_path):
    """A workspace holding the manifest `finalize` writes, ON DISK.

    The manifest is NOT handed to GateCtx in memory. Reading it back through json is half the
    defect: a float dict key survives in memory and becomes a string on disk, and the gate looked
    the bar up by identity.
    """
    (tmp_path / "constant").mkdir(parents=True, exist_ok=True)
    (tmp_path / "constant" / "regionProperties").write_text(
        "regions ( fluid (fluid) solid (solid) );\n", encoding="utf-8")
    (tmp_path / "log.blockMesh").write_text("Create time\nEnd\n", encoding="utf-8")
    q = F.quality_of(tmp_path, _flawless_report())
    (tmp_path / "mesh_manifest.json").write_text(
        json.dumps({"quality": q, "patch_types": {}}), encoding="utf-8")
    return tmp_path, q


def test_a_flawless_body_fitted_delivery_passes_its_own_gate_chain(delivered):
    ws, _ = delivered
    ok, key, feedback = run_gates(get_spec("bodyfit").gates,
                                  GateCtx(workspace=ws, engine="bodyfit"))
    assert ok, f"refused at {key!r}: {feedback}"
    assert not key


def test_the_wall_position_block_carries_the_keys_the_gate_reads(delivered):
    """`gates.gate_position` reads area_weighted_mean_m, p99_m, max_m and area_share_over. The
    whitelist named mean_m and p50_m, which the measurement never returns."""
    _, q = delivered
    pos = next(r for r in q["regions"] if r["type"] == "fluid")["wall_position"]
    for k in ("faces", "area_weighted_mean_m", "p99_m", "max_m", "area_share_over"):
        assert pos.get(k) is not None, f"{k} did not survive finalize.quality_of: {sorted(pos)}"
    assert pos["area_weighted_mean_m"] == POS["area_weighted_mean_m"]
    # and the two phantoms are gone rather than published as None
    assert "mean_m" not in pos and "p50_m" not in pos, sorted(pos)


def test_the_headline_publishes_the_area_weighted_number_not_none(delivered):
    """`criteria.py`'s non-gating wall_position_mean_m published None on every run, so the
    0.000407 um this route exists for never reached a manifest."""
    _, q = delivered
    assert q["wall_position_mean_m"] == POS["area_weighted_mean_m"]


def test_the_tail_bar_is_found_after_a_json_round_trip():
    """The bar is a float key; json makes it a string. Looked up by identity it vanished and the
    gate refused the mesh for carrying no tail measurement when it carried one."""
    over = {G.POSITION_TAIL_BAR_M: 0.0004}
    assert G._share_over(over, G.POSITION_TAIL_BAR_M) == 0.0004
    through = json.loads(json.dumps({str(k): v for k, v in over.items()}))
    assert G._share_over(through, G.POSITION_TAIL_BAR_M) == 0.0004, (
        f"the bar was lost on the way through json: {through}")
    assert G._share_over(None, G.POSITION_TAIL_BAR_M) is None
    assert G._share_over({"not a number": 1.0}, G.POSITION_TAIL_BAR_M) is None


def test_the_same_position_dict_passes_in_memory_and_on_disk(delivered):
    """The measured symptom: identical numbers, one verdict in memory and another off disk."""
    direct = G.gate_position(dict(POS), CELL["cell_m"])
    assert direct.passed is True, direct.why
    ws, _ = delivered
    ok, key, feedback = run_gates(get_spec("bodyfit").gates,
                                  GateCtx(workspace=ws, engine="bodyfit"))
    assert ok, f"passed in memory and refused at {key!r} off disk: {feedback}"


def test_the_width_populations_reach_the_quantisation_arm(delivered):
    """`gate_across`'s quantisation arm was deliberately made to FAIL on a missing `modes` key,
    and `_gate_across` rebuilt a dict without one, so it fired on every real run."""
    _, q = delivered
    row = next(r for r in q["regions"] if r["type"] == "fluid")
    assert row.get("width_modes"), f"modes did not survive finalize: {sorted(row)}"
    assert row.get("width_all_gaps_off") is False
    # ...and one width population is one population after json, not zero
    through = json.loads(json.dumps(row))
    assert len(through["width_modes"]) == 1


def test_the_cells_across_gate_does_not_need_a_field_its_gate_ignores(delivered):
    """`gates.gate_across` computes the count itself from the median and the measured pitch. The
    chain refused when `cells_across` was absent, which nothing in src/ ever filled."""
    ws, q = delivered
    row = next(r for r in q["regions"] if r["type"] == "fluid")
    stripped = dict(q)
    stripped["regions"] = [dict(r, cells_across=None) if r["type"] == "fluid" else r
                           for r in q["regions"]]
    (ws / "mesh_manifest.json").write_text(
        json.dumps({"quality": stripped, "patch_types": {}}), encoding="utf-8")
    ok, why = GC._gate_across(GateCtx(workspace=ws, engine="bodyfit"))
    assert ok, f"refused without a field its gate never reads: {why}"
    # and the count it would have published is the measured one
    assert row["cells_across"] == pytest.approx(13.0043, abs=5e-4)


def test_the_measurement_caller_fills_the_count_its_own_comment_promises():
    """`measure.cells_across` returns `across` None with "filled by the caller, which measures the
    mesh's own cell pitch". `runner._measure_region` is the only caller. It has to do it, divided
    by the pitch measured off the MESH: the same division against a cell the plan asked for
    answered 13.00 on a mesh that delivers 12.00."""
    import ast
    import inspect

    import meshpipeline.engines.bodyfit.runner as R
    src = inspect.getsource(R._measure_region)
    tree = ast.parse(src.lstrip())
    # ast.unparse writes string literals with single quotes, so normalise before matching
    def _t(node):
        return ast.unparse(node).replace("'", '"')

    fills = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
             and any(_t(t).endswith('["across"]') for t in n.targets)]
    assert fills, "nothing in _measure_region fills the count the measurement leaves for it"
    text = " ".join(_t(f) for f in fills)
    assert "median_m" in text, text
    # THE DIVISOR HAS TO BE THE PITCH MEASURED OFF THE MESH, never a cell the plan asked for: the
    # same division against a planned cell answered 13.00 on a mesh that delivers 12.00, and no
    # arrangement of the mesh could have made it answer anything else.
    whole = src.replace("'", '"')
    assert '.get("cell_m")' in whole, "the fill does not source the measured pitch"
    assert "plan" not in text, text
