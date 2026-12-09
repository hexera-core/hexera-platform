# Responsibility: Verify NOTE-spec4 on the shell route: a model spec that keeps one body solid ("shell everything except
# the base plate, keep it solid") gives ONE model - the other bodies as shells, the base as 10-node tetrahedra - in every
# solver file with one numbering; a body bolted to the shells is not tied (the deck's connections join it), a body
# bonded to them is tied where they meet; a hex asked is said as the next best; a body left out is not meshed; a spec
# that keeps every body a shell leaves the shell run as it was (with the thickness the spec gives).
# Boundaries: small assemblies built here, staged as a run stages them (metres), meshed in this process (about a minute
# in all); no solver run.
from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("OCP.BRepPrimAPI")
pytest.importorskip("gmsh")

from tests.fea_fixtures import _box, _compound  # noqa: E402
from tests.unit.engines.test_shell_run import _Run, _stage  # noqa: E402

from meshpipeline.contracts import model_spec as MS  # noqa: E402
from meshpipeline.engines import body_treatment as BT  # noqa: E402
from meshpipeline.engines import fea_driver as FD  # noqa: E402
from meshpipeline.engines import shell_run  # noqa: E402


def _base_and_wall(gap: float):
    """A 200 x 200 x 8 mm base plate (Part_1) and a 200 x 5 x 100 mm wall standing on it, `gap` mm above it (Part_2),
    and a second wall across the other way (Part_3)."""
    return _compound(_box(0, 0, 0, 200, 200, 8), _box(0, 97.5, 8 + gap, 200, 5, 100),
                     _box(97.5, 10, 8 + gap, 5, 80, 100))


def _spec(**bodies) -> dict:
    spec = MS.empty()
    spec["bodies"] = {k: {"treatment": v} for k, v in bodies.items()}
    return spec


def _shell_run(ws, spec: dict) -> dict:
    (ws / MS.FILE).write_text(json.dumps(spec))
    state = {"fea_mesh_as": "shell", "model_spec": spec}
    return asyncio.run(FD.shell_pass(ws, state, job_id="j", run=_Run()))


def test_one_body_kept_solid_beside_bolted_shells(tmp_path, monkeypatch):
    monkeypatch.setattr(FD, "_cite", lambda job_id, entries: None)
    ws = _stage(_base_and_wall(0.5), tmp_path / "ws")
    spec = _spec(Part_1="solid_hex", Part_2="shell", Part_3="shell")
    spec["bodies"]["Part_1"]["name"] = "Base plate"
    spec["connections"] = [{"kind": "bolt", "between": ["Part_1", "Part_2"], "at": "holes", "element": "CBUSH"},
                           {"kind": "bolt", "between": ["Part_1", "Part_3"], "at": "holes", "element": "CBUSH"}]
    rec = _shell_run(ws, spec)
    assert rec["made"] is True, rec.get("why")
    assert rec["bodies_route"] == BT.RULE and rec["treatments"] == {"shell": ["Part_2", "Part_3"],
                                                                     "solid": ["Part_1"], "out": []}
    assert rec["kept_solid"]["bodies"] == ["Part_1"] and rec["kept_solid"]["counts"]["solid_elements"] > 0
    assert rec["kept_solid"]["counts"]["ties"] == 0                     # bolted: the deck's CBUSHes join it
    bdf = (ws / "shell.bdf").read_text()
    assert "CQUAD4" in bdf and "CTETRA" in bdf and "PSOLID" in bdf
    # every shell element is of the two walls; the base is no shell
    assert {p["id"] for p in rec["parts"]} == {"Part_2", "Part_3"}
    told = " ".join(rec["spec_told"])
    assert "Hex was asked for Base plate" in told and "not tied to the shells" in told
    assert "From your model:" in (ws / "user_notes_remarks.json").read_text()
    # the viewer's mesh: the solid is drawn as the base, by its own id
    solid_face = [f for f in rec["faces"] if f.get("solid")]
    assert solid_face and solid_face[0]["part"] == "Part_1"


def test_a_bonded_solid_body_is_tied_to_the_shells(tmp_path, monkeypatch):
    monkeypatch.setattr(FD, "_cite", lambda job_id, entries: None)
    ws = _stage(_base_and_wall(0.0), tmp_path / "ws")
    rec = _shell_run(ws, _spec(Part_1="solid", Part_2="shell", Part_3="shell"))
    assert rec["made"] is True, rec.get("why")
    c = rec["kept_solid"]["counts"]
    assert c["solid_elements"] > 0 and c["ties"] > 0 and not rec.get("join_why")
    assert any("tied to the shells where they meet" in t for t in rec["spec_told"])


def test_a_body_left_out_is_not_meshed(tmp_path, monkeypatch):
    monkeypatch.setattr(FD, "_cite", lambda job_id, entries: None)
    ws = _stage(_base_and_wall(0.5), tmp_path / "ws")
    rec = _shell_run(ws, _spec(Part_1="leave_out", Part_2="shell"))
    assert rec["made"] is True, rec.get("why")
    assert rec["treatments"]["out"] == ["Part_1"] and "kept_solid" not in rec
    assert {p["id"] for p in rec["parts"]} == {"Part_2", "Part_3"}
    assert "left out of the mesh, as asked" in rec["words"]


def test_all_shell_keeps_the_shell_run_and_takes_the_thickness(tmp_path, monkeypatch):
    monkeypatch.setattr(FD, "_cite", lambda job_id, entries: None)
    ws = _stage(_base_and_wall(0.5), tmp_path / "ws")
    spec = _spec(Part_1="shell", Part_2="shell", Part_3="shell")
    spec["bodies"]["Part_2"]["thickness_mm"] = 6.5
    rec = _shell_run(ws, spec)
    assert rec["made"] is True, rec.get("why")
    assert "bodies_route" not in rec and rec["thickness_set"] == {"Part_2": 6.5}
    assert 6.5 in rec["walls_mm"]


def test_the_solid_route_says_what_it_cannot_do():
    spec = _spec(Part_1="solid_hex", Part_2="leave_out")
    told = FD.solid_route_told(spec, "solid")
    assert told[0].startswith("Hex was asked for Part_1") and "meshed with the rest" in told[1]
    assert FD.solid_route_told(spec, "shell") == [] and FD.solid_route_told(None, "solid") == []


def test_spec_sizes_reach_the_plan():
    state = {"model_spec": {**MS.empty(), "bodies": {"Part_2": {"size_mm": 4.0}},
                            "faces": {"Part_1_Face_3": {"size_mm": 1.5}}}}
    got = FD.spec_sizes({"status": "none"}, state)
    from meshpipeline.engines import fea_part_sizes as PS
    sizes = PS.sizes_of(got)
    assert sizes["Part_2"]["min_m"] == pytest.approx(0.004)
    assert sizes["Spec_Face_1"]["faces"] == ["Part_1_Face_3"] and sizes["Spec_Face_1"]["max_m"] == pytest.approx(0.0015)
    assert FD.spec_sizes({"status": "none"}, {}) == {"status": "none"}
    assert shell_run.RECORD == "shell_run.json"
