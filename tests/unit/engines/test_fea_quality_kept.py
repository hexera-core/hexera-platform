"""VER-mark31 (c04, 10 Dec): "better quality here" is made on the delivered mesh whatever FEA_LOCAL_REWORK says; when
nothing better is found the delivered mesh is kept exactly as it was (never the inside re-made), and the mark says
"already good here (worst shape X)" on a good area instead of "Not done"."""
import json
import shutil

import numpy as np
import pytest

gmsh = pytest.importorskip("gmsh")

from tests.unit.engines.test_fea_local_rework import _note, parent  # noqa: E402,F401

from meshpipeline.engines import fea_local_rework as FLR  # noqa: E402
from meshpipeline.engines import mark_measure as MM  # noqa: E402


def _nothing_better(monkeypatch):
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    monkeypatch.setattr(FLR, "_one", lambda _RT, mesh, _cad, _ask, _p: RT.ToolResult(
        False, mesh, note="better shapes were not made: the worst element there would not be better (0.56 -> 0.55)"))


def _ws(parent, tmp_path, monkeypatch):  # noqa: F811
    ws = tmp_path / "ws"
    ws.mkdir()
    shutil.copy(parent / "geometry.step", ws / "geometry.step")
    monkeypatch.setattr(MM, "previous_mesh", lambda _ws, job: parent if job == "parent1" else None)
    monkeypatch.setenv(FLR.SETTING, "off")                          # on by default now (D20): these test it off
    return ws


def test_quality_only_asks_go_local_with_the_setting_off(monkeypatch):
    monkeypatch.setenv(FLR.SETTING, "off")
    assert FLR.quality_only([{"kind": "quality"}, {"kind": "quality"}])
    assert not FLR.quality_only([{"kind": "quality"}, {"kind": "finer"}]) and not FLR.quality_only(None)

    from types import SimpleNamespace as A

    from meshpipeline.engines.fea_review import FEA_PURPOSE
    assert FLR.will_be_local(purpose=FEA_PURPOSE, asks=[A(kind="quality", also=())])
    assert not FLR.will_be_local(purpose=FEA_PURPOSE, asks=[A(kind="finer", also=())])     # the setting still rules


def test_nothing_better_keeps_the_delivered_mesh_and_says_already_good(parent, tmp_path, monkeypatch):  # noqa: F811
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    ws = _ws(parent, tmp_path, monkeypatch)
    _nothing_better(monkeypatch)
    monkeypatch.setattr(FLR, "GOOD_SHAPE", 0.1)                     # this small test mesh's worst there is 0.27
    done = FLR.rework(ws, {"user_notes": [_note("quality")]}, {})
    assert done and done["kept"] and done["elements"] == done["elements_before"]
    m0, _c = RT.load_run(parent)
    m1, _c = RT.load_run(ws)
    assert np.array_equal(np.asarray(m0.elements), np.asarray(m1.elements))          # element for element
    row = FLR.rows_for_result(done)[0]
    assert row["status"] == "done" and row["said"].startswith("already good here (worst shape 0."), row
    assert "Not done" not in row["said"] and "Re-meshed" not in row["said"]
    assert FLR.summary(done) == "The mesh was kept exactly as it was: no element was changed."
    assert json.loads((ws / "quality.json").read_text())["cells"] == done["elements"]


def test_nothing_better_on_a_poor_area_keeps_the_mesh_and_says_why(parent, tmp_path, monkeypatch):  # noqa: F811
    ws = _ws(parent, tmp_path, monkeypatch)
    _nothing_better(monkeypatch)
    monkeypatch.setattr(FLR, "GOOD_SHAPE", 0.9)
    done = FLR.rework(ws, {"user_notes": [_note("quality")]}, {})
    row = FLR.rows_for_result(done)[0]
    assert done["kept"] and row["status"] == "not_done"
    assert row["said"].startswith("no better shape could be made here (worst shape 0.") and "kept exactly" in row["said"]
    assert row["try"] == FLR.TRY_LARGER


def test_a_finer_ask_that_cannot_be_made_still_rebuilds(parent, tmp_path, monkeypatch):  # noqa: F811
    ws = _ws(parent, tmp_path, monkeypatch)
    _nothing_better(monkeypatch)
    assert FLR.rework(ws, {"user_notes": [_note("finer", factor=0.5)]}, {}) is None
