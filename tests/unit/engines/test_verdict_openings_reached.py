# Responsibility: Verify a delivered mesh with a confirmed opening missing is never a pass (VER-24), on any engine.
from __future__ import annotations

from meshpipeline.contracts import decision_record as dr
from meshpipeline.engines import verdict_limits as vl


def _manifest(faces: dict, told=None):
    q = {"port_openings_m2": {"inlet": 1e-3, "outlet_1": 1e-3, "outlet_2": 1e-3}}
    if told:
        q["openings_not_meshed"] = told
    return {"quality": q, "patch_face_counts": {"wall": 4144, **faces}}


def _inputs(engine: str, manifest: dict, topology: str = "internal") -> dict:
    return vl.inputs_for(engine=engine, topology=topology, manifest=manifest, valid=True)


def test_a_confirmed_opening_with_no_face_is_no_pass_whatever_built_the_mesh():
    # 178388 on the CFD board: cfMesh meshed inlet and outlet_1, outlet_2 had no face, and the run read pass
    for engine in ("cfmesh", "snappy", "bodyfit", "gmsh"):
        inputs = _inputs(engine, _manifest({"inlet": 224, "outlet_1": 224}))
        row = next(r for r in inputs["limits"] if r["key"] == "openings_reached")
        assert row["measured"] == ["outlet_2"] and row["rule"] == "VER-24"
        assert vl.words(row).startswith("The fluid does not reach outlet_2")
        outcome, _rule = dr.verdict(inputs)
        assert outcome != "pass", engine


def test_every_confirmed_opening_meshed_meets_the_row():
    inputs = _inputs("cfmesh", _manifest({"inlet": 224, "outlet_1": 224, "outlet_2": 10}))
    row = next(r for r in inputs["limits"] if r["key"] == "openings_reached")
    assert row["measured"] == [] and dr.limit_met(row["measured"], row["op"], row["limit"]) is True


def test_an_opening_already_told_unmeshed_keeps_its_own_row_and_external_flow_has_none():
    inputs = _inputs("cfmesh", _manifest({"inlet": 224, "outlet_1": 224}, told=["outlet_2"]))
    assert next(r for r in inputs["limits"] if r["key"] == "openings_reached")["measured"] == []
    assert not [r for r in _inputs("snappy", _manifest({}), topology="external")["limits"]
                if r["key"] == "openings_reached"]
