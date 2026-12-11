# Responsibility: Verify VER-mark26 - a layer ask at a mark on a flow mesh meshed on another machine (Cloud Run / a VM)
# is met and told there: the marks' asks travel with the case, the wall measures read the wall's own faces, a thinner
# first layer the wall stage built is measured where no OpenFOAM is, and an ask that truly could not be made says the
# first layer as it stands, in mm. The request body is the console's real one (c07, dev-areen 10 Dec).
# Collaborates with: engines/mark_rework.py, engines/bodyfit/internal.py + driver.py, engines/netgen/driver.py,
# engines/snappy/drivers.py, contracts/mesh_execution.py, engines/mesh_requirements.py (mark_told).
from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest

from meshpipeline.application import mark_asks as MA
from meshpipeline.contracts import mesh_execution as ME
from meshpipeline.contracts import user_notes as UN
from meshpipeline.engines import mark_rework as MRW
from meshpipeline.engines import mesh_requirements as MR
from meshpipeline.engines.bodyfit import mark_sizing as MKS

#: the console's real POST /dispute body for c07 (base job 6c5db789, change job cca55539)
C07_BODY = {"flags": [{"x": 0.2423395812511444, "y": 0.009350017334024149, "z": 0.2328060418367386,
                       "span": 0.06430780618346943, "patch": "wall",
                       "normal": [0, 0.06020749807273363, 0.9981858830778073],
                       "note": "make the first layer thinner here"}], "comment": "", "mode": "rebuild"}
RADIUS_M = 0.02572312247338777          # the mark's radius as the route resolved it (the job's mark_results)


def _c07_note(words: str | None = None) -> dict:
    flag = dict(C07_BODY["flags"][0])
    if words is not None:
        flag["note"] = words
    ask = MA.for_flags([flag], C07_BODY["comment"])[0]
    assert ask is not None
    return UN.make(flag["note"], source=UN.SOURCE_CONSOLE, change_of="6c5db789",
                   mark={"ordinal": 1, "center_m": [flag["x"], flag["y"], flag["z"]], "radius_m": RADIUS_M,
                         "normal": flag["normal"], "ask": ask.as_dict() if hasattr(ask, "as_dict") else dict(ask)})


def _box(case: Path, n=4):
    from tests.unit.engines.test_cfd_requirements import _box_mesh
    _box_mesh(case, n=n)
    internal, outer = 3 * n * n * (n - 1), 6 * n * n
    (case / "constant" / "polyMesh" / "boundary").write_text(
        "FoamFile\n{ version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n"
        f"1\n(\n    walls\n    {{\n        type wall;\n        nFaces {outer};\n        startFace {internal};\n    }}\n)\n")
    return internal, outer


# -- the asks go with the case ---------------------------------------------------------------------------------------

def test_the_real_request_asks_a_thinner_first_layer_the_rebuild_carries(tmp_path):
    asks = MRW.write_asks(tmp_path, [_c07_note()])
    assert asks[0]["ask"]["kind"] == "layers" and asks[0]["ask"].get("first_factor")
    planned = MKS.layer_marks(tmp_path, 0.0024678477507114587)            # the real plan's first layer
    assert [(m["ordinal"], m["factor"]) for m in planned] == [(1, asks[0]["ask"]["first_factor"])]


def test_the_marks_payload_is_the_asks_and_their_picked_surfaces(tmp_path):
    assert MRW.payload(tmp_path) == []
    MRW.write_asks(tmp_path, [_c07_note()])
    assert MRW.payload(tmp_path) == [MRW.FILE]
    rows = json.loads((tmp_path / MRW.FILE).read_text())
    rows[0]["picked"] = "picked_1"
    (tmp_path / MRW.FILE).write_text(json.dumps(rows))
    assert MRW.payload(tmp_path) == [MRW.FILE]                           # no such surface: not declared
    (tmp_path / "constant" / "triSurface").mkdir(parents=True)
    (tmp_path / "constant" / "triSurface" / "picked_1.stl").write_text("solid p\nendsolid p\n")
    assert MRW.payload(tmp_path) == [MRW.FILE, "constant/triSurface/picked_1.stl"]
    rows[0]["picked"] = "../../etc/passwd"
    (tmp_path / MRW.FILE).write_text(json.dumps(rows))
    assert MRW.payload(tmp_path) == [MRW.FILE]


def test_a_declared_payload_with_the_marks_uploads_the_asks(tmp_path):
    # c07: the internal route declared its payload without mark_asks.json, so the mesher never saw the ask
    (tmp_path / "bodyfit_spec.json").write_text("{}")
    MRW.write_asks(tmp_path, [_c07_note()])
    ME.note_native_payload(tmp_path, ["bodyfit_spec.json", *MRW.payload(tmp_path)])
    names = [p.name for p in ME.submission_payload_files(tmp_path)]
    assert MRW.FILE in names


@pytest.mark.parametrize("module", ["meshpipeline.engines.bodyfit.internal", "meshpipeline.engines.bodyfit.driver",
                                    "meshpipeline.engines.netgen.driver"])
def test_every_route_that_declares_its_payload_sends_the_marks(module):
    # (snappy declares its members in one function: test_the_snappy_payload_lists_the_asks)
    import importlib
    src = inspect.getsource(importlib.import_module(module))
    calls = src.split("note_native_payload(ws, ")[1:]
    assert calls, module
    for rest in calls:
        assert "mark_payload(ws)" in rest[:200], (module, rest[:200])


def test_the_snappy_payload_lists_the_asks(tmp_path):
    from meshpipeline.engines.snappy import drivers as SD
    (tmp_path / "system").mkdir()
    MRW.write_asks(tmp_path, [_c07_note()])
    assert MRW.FILE in SD._native_payload_members(tmp_path)


# -- the wall's own faces ----------------------------------------------------------------------------------------------

def test_the_wall_faces_are_read_from_their_start(tmp_path):
    internal, outer = _box(tmp_path)
    assert MRW._boundary(tmp_path) == [{"name": "walls", "start": internal, "n": outer, "type": "wall"}]
    import numpy as np

    from meshpipeline.engines import cfd_cell_measures as CM
    m = CM.read(tmp_path)
    _v, cc = CM.volumes_and_centres(m)
    walls = [b for b in MRW._boundary(tmp_path) if b["type"] == "wall"]
    # every cell of the box is 1 x 1 x 1: the first cell on the wall is 1 tall (the internal faces read 0 or 2 apart)
    h = MRW._first_layer(tmp_path, m, cc, np.ones(m["n_cells"], bool), walls)
    assert h == pytest.approx(1.0)


# -- told where the mesh is finished ----------------------------------------------------------------------------------

def _layer_case(tmp_path, built: bool):
    _box(tmp_path)
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps({"layers": 8, "layer_growth": 1.2}))
    note = UN.make("make the first layer thinner here", source=UN.SOURCE_CONSOLE, change_of="p",
                   mark={"ordinal": 1, "center_m": [0.5, 0.5, 0.5], "radius_m": 0.8,
                         "ask": {"kind": "layers", "first_factor": 0.5}})
    MRW.write_asks(tmp_path, [note])
    if built:
        (tmp_path / MRW.LAYER_MARKS_FILE).write_text(json.dumps(
            [{"id": "mark_1", "ordinal": 1, "factor": 0.5, "nodes": 6, "plan_first_mm": 2.468,
              "built_first_mm": 1.36}]))


def test_a_first_layer_the_wall_stage_built_is_done_with_numbers_without_openfoam(tmp_path, monkeypatch):
    _layer_case(tmp_path, built=True)
    monkeypatch.setattr(MRW, "_first_layer_at", lambda *a, **k: (1.36e-3, 2.46e-3))
    rows = MRW.rework(tmp_path, bashrc=str(tmp_path / "no-openfoam-here"))
    r = rows[0]
    assert r["status"] == "done" and r["rebuilt"] and not MRW.changed_mesh(rows)
    assert r["said"] == ("first layer at the mark 2.46 -> 1.36 mm; 8 layers kept; graded back to the rest of the "
                         "wall, which keeps its 2.46 mm")
    assert r["measured"] == [{"what": "first layer", "before": pytest.approx(2.46), "after": pytest.approx(1.36),
                              "unit": "mm"}]
    assert "could not run" not in r["said"]


def test_a_first_layer_in_mm_not_reached_is_partly_with_both_numbers(tmp_path, monkeypatch):
    _layer_case(tmp_path, built=True)
    rows = json.loads((tmp_path / MRW.FILE).read_text())
    rows[0]["ask"] = {"kind": "layers", "first_mm": 0.2}
    (tmp_path / MRW.FILE).write_text(json.dumps(rows))
    monkeypatch.setattr(MRW, "_first_layer_at", lambda *a, **k: (0.6e-3, 2.46e-3))
    r = MRW.rework(tmp_path, bashrc=str(tmp_path / "no-openfoam-here"))[0]
    assert r["status"] == "partly"
    assert "0.2 mm was asked; 0.6 mm is as thin as the layers there were built" in r["said"]


def test_a_layer_ask_that_could_not_run_says_the_first_layer_as_it_stands(tmp_path):
    _layer_case(tmp_path, built=False)
    r = MRW.rework(tmp_path, bashrc=str(tmp_path / "no-openfoam-here"))[0]
    assert r["status"] == "not_done"
    assert "the first layer there is still 1e+03 mm and 8 layers were kept as they were" in r["said"]
    assert r["measured"][0]["what"] == "first layer" and r["measured"][0]["after"] is None


def test_split_words_say_the_layer_count_before_and_after():
    said = MRW._words_of({"kind": "layers", "splits": 2, "before": {"first_layer_m": 2.46e-3, "layers": 8},
                          "after": {"first_layer_m": 0.509e-3, "layers": 10}})
    assert said == "first layer at the mark 2.46 -> 0.509 mm; layers there 8 -> 10"


# -- the plan does not say it was not applied --------------------------------------------------------------------------

def test_a_marks_layer_words_are_not_said_not_applied_in_the_plan():
    notes = UN.own_notes([_c07_note()])
    words = C07_BODY["flags"][0]["note"]
    assert MR.mark_told([words, "use polyhedra"], notes) == ["use polyhedra"]
    # a mark asking a size keeps the words to the size path (a place entry), never dropped here
    finer = UN.own_notes([_c07_note("finer here")])
    assert MR.mark_told(["finer here"], finer) == ["finer here"]
    assert MR.mark_told([words], []) == [words]
