# Responsibility: Pin NOTE-spec21 (11 Dec): a part asked as hex that cannot be made of bricks is meshed by the standard
# solid route with the user's whole plan (the size typed for the whole part is the size built and judged), told in one
# plain sentence with no mesher error text; the model route itself builds at the whole-part size the notes set.
# Boundaries: generated shapes only (tests/fea_fixtures); the driver test runs the real route end to end with the AI
# reader stubbed (tests/unit/engines/test_fea_requirements._drive).
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.engines import model_route as MRT

HEX = {"bodies": {"Part_1": {"treatment": "solid_hex"}}}
#: words of a mesher's own error: never the user's
RAW = ("Exception", "periodic", "surface 1", "Traceback", "ValueError", "RuntimeError")


def _plate():
    from tests import fea_fixtures as fx

    s = fx._box(0, 0, 0, 120, 80, 12)
    for x, y in ((25, 20), (95, 20), (25, 60), (95, 60)):
        s = fx._cut(s, fx._cyl(x, y, 0, 5.0, 12.0))
    return s


def _counts(m) -> dict:
    out: dict = {}
    for bl in m.blocks:
        out[bl.kind] = out.get(bl.kind, 0) + len(bl.conn)
    return out


def test_a_shape_no_brick_can_be_made_of_is_handed_over_before_any_tetrahedron(tmp_path):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx

    from meshpipeline.engines import model_build as MB

    m, rec = MB.build(None, tmp_path / "a", names=["Part_1"], spec_raw=HEX, solids=[fx.bent_tube_with_flanges()],
                      whole_size_mm=2.0, hand_over=True)
    assert rec["handed"] is True and _counts(m) == {}          # nothing meshed here: the solid route's to make
    lines = MRT.to_solid(rec)
    assert len(lines) == 1 and lines[0].startswith("Part_1: it could not be meshed with bricks - ")
    assert lines[0].endswith("It is meshed with tetrahedra instead.")
    assert not any(w in lines[0] for w in RAW)
    assert rec["bodies"]["Part_1"]["fallback"]                 # the mesher's own words: kept for us


def test_a_model_that_stays_builds_at_the_size_the_notes_set_and_says_why_in_plain_words(tmp_path):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx

    from meshpipeline.engines import model_build as MB

    # (hand_over off: a model with bolts, supports or loads stays on the model route)
    m, rec = MB.build(None, tmp_path / "a", names=["Part_1"], spec_raw=HEX, solids=[fx.bent_tube_with_flanges()],
                      whole_size_mm=4.0, hand_over=False)
    b = rec["bodies"]["Part_1"]
    assert not rec.get("handed") and set(_counts(m)) == {"CTETRA"}
    assert (b["size_mm"], b["size_from"]) == (4.0, "your notes")
    coarse = _counts(MB.build(None, tmp_path / "b", names=["Part_1"], spec_raw=HEX,
                              solids=[fx.bent_tube_with_flanges()], whole_size_mm=8.0, hand_over=False)[0])
    assert coarse["CTETRA"] < 0.6 * _counts(m)["CTETRA"]       # the typed size is the size built
    _result, told = MRT.outcome(HEX, rec)
    assert len(told) == 1 and "could not be meshed with bricks" in told[0]
    assert not any(w in told[0] for w in RAW)


def test_the_bricks_are_built_at_the_whole_size_the_notes_set(tmp_path):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from meshpipeline.engines import model_build as MB

    m, rec = MB.build(None, tmp_path / "a", names=["Part_1"], spec_raw=HEX, solids=[_plate()], whole_size_mm=3.0,
                      hand_over=True)
    b = rec["bodies"]["Part_1"]
    assert not rec.get("handed") and b["mesh"] == "swept hexahedra"
    assert (b["size_mm"], b["size_from"]) == (3.0, "your notes")
    x = np.asarray(m.xyz, dtype=float)
    hexa = np.vstack([bl.conn for bl in m.blocks if bl.kind == "CHEXA"])
    edge = np.linalg.norm(x[hexa[:, 1] - 1] - x[hexa[:, 0] - 1], axis=1)       # (node ids count from 1)
    assert 2.6 <= float(np.median(edge)) <= 3.4
    # the model's own size on a body stands before the notes' whole-part size
    own = {"bodies": {"Part_1": {"treatment": "solid_hex", "size_mm": 5.0}}}
    _m, rec = MB.build(None, tmp_path / "b", names=["Part_1"], spec_raw=own, solids=[_plate()], whole_size_mm=3.0)
    assert (rec["bodies"]["Part_1"]["size_mm"], rec["bodies"]["Part_1"]["size_from"]) == (5.0, "your model")
    # and with nothing said: ours, said ours
    _m, rec = MB.build(None, tmp_path / "c", names=["Part_1"], spec_raw=HEX, solids=[_plate()])
    assert rec["bodies"]["Part_1"]["size_from"] == "our default"


def test_the_route_choice_follows_the_hand_over():
    from meshpipeline.engines import fea_driver as FD

    assert FD.mesh_as_of({"model_spec": HEX}) == "shell"       # (the model is built in the shell run's process)
    assert FD.mesh_as_of({"model_spec": HEX, MRT.TO_SOLID_KEY: True}) == "solid"
    assert FD.mesh_as_of({"model_spec": HEX, MRT.TO_SOLID_KEY: True, "fea_mesh_as": "shell"}) == "shell"


def test_a_hex_ask_no_brick_could_be_made_of_is_a_solid_run_with_the_typed_size(tmp_path, monkeypatch):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import fea_fixtures as fx
    from tests.unit.engines.test_fea_driver import _stage
    from tests.unit.engines.test_fea_requirements import _drive, _ToolRouter

    from meshpipeline.contracts.model_inference import ModelRoundResult, ToolCallRequest
    from meshpipeline.contracts.user_notes import read_remarks
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines.fea_results import results

    notes = "Global mesh size = 5 mm"
    answer = {"stated_unit": "none", "element_kind": [], "other": [], "limits": [],
              "sizes": [{"what": "global", "value": 5, "unit": "mm", "quote": notes}]}
    router = _ToolRouter(ModelRoundResult(tool_calls=(ToolCallRequest(
        id="call_abcdef123", name=MR.TOOL, arguments=json.dumps(answer)),)))
    ws = _stage(fx.bent_tube_with_flanges(), tmp_path / "tube")
    state = {"purpose": "structural", "user_notes": [{"text": notes, "source": "console"}], "user_id": "u1",
             "model_spec": HEX}
    ok, marker, cited, said = _drive(ws, monkeypatch, state, router)
    assert ok, marker
    q = json.loads((ws / "quality.json").read_text())
    # a solid run: tetrahedra, no shell words
    assert not (q.get("fea") or {}).get("shell")
    # the size the user typed is planned, and judged on the delivered mesh
    plan = json.loads((ws / "fea_plan.json").read_text())
    assert any("5 mm" in w for w in plan["words"])
    rows = {r["field"]: r for r in q["requirements"]["rows"]}
    g = rows["global"]
    assert (g["met"] is True and 4.5 <= g["measured"] <= 5.5) or (g["met"] is None and g["finer_than_asked"])
    # one plain sentence on why bricks were not made, where the result's words are read from
    every = " ".join([*(str(r) for r in read_remarks(ws)), *(line for _k, line, _o in said),
                      *(str(w) for w in plan["words"]), json.dumps(results(ws))])
    assert "could not be meshed with bricks" in every
    why = [str(r) for r in read_remarks(ws) if MRT.NO_SWEEP in str(r)]
    assert len(why) == 1 and why[0].startswith("Part_1: it could not be meshed with bricks")     # said once
    # the hex ask has its own row: met differently, never "not done - say shell"
    hexrow = rows["promise:treatment"]
    assert hexrow["met"] is None and "meshed with tetrahedra" in hexrow["delivered"]
    # the same mesh the words alone would have made (38,739 against 38,741 at 2 mm, 11 Dec)
    assert q["fea"]["typical_size_mm"] == pytest.approx(g["measured"], rel=1e-3)
    assert not any(w in every for w in RAW), [w for w in RAW if w in every]
    assert "shell elements" not in every
    assert any(c.get("rule") == MRT.RULE_TO_SOLID for c in cited)


def test_a_size_set_in_one_place_on_a_brick_body_is_told_not_applied(tmp_path):
    from meshpipeline.engines import shell_places as SP

    assert MRT.local_sizes(tmp_path, HEX) == ""
    spec = {**HEX, "faces": {"Face_3": {"size_mm": 1.0}, "Face_9": {"size_mm": 1.0}}}
    assert MRT.local_sizes(tmp_path, spec) == "on 2 picked faces"
    SP.write(tmp_path, {"places": [{"id": "p1", "name": "the bolt holes", "min_mm": 1.0, "max_mm": 1.0}]})
    where = MRT.local_sizes(tmp_path, spec)
    assert where == "on 2 picked faces and at the bolt holes"
    line = MRT.BRICK_LOCAL.format(where=where)
    assert line.startswith("The size you set on 2 picked faces and at the bolt holes is not applied: ")
    assert "Face_3" not in line
