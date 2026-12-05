"""INT-tmp28: one declared opening that no opening of the part answers is left as wall on EVERY internal engine, not only
the hex core - the shared binding (cad/alpha_wrap/inside_stage.bind_or_wrap) leaves it out when an inlet and an outlet
are left, says it as a problem to fix, and every engine's seam binds the rest; the CAD tessellation and the inside-wrap
retry take the reduced openings too. Synthetic staged records, no CAD kernel."""
from __future__ import annotations

import sys
import types
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.cad.stl_io import _box_triangles, write_stl_binary

# a 20 x 20 x 100 mm duct staged the B-rep way: engine keys inlet / outlet_1, its lids at z = 0 and z = 0.1 m
_LO, _HI = (0.0, 0.0, 0.0), (0.02, 0.02, 0.1)
_A = 0.02 * 0.02


def _staged(ws: Path) -> dict:
    d = ws / "_internal_stls"
    d.mkdir(parents=True)
    box = np.asarray(_box_triangles(_LO, _HI), float)
    z = box.mean(axis=1)[:, 2]
    parts = {"wall": box[~np.isclose(z, 0.0) & ~np.isclose(z, 0.1)], "inlet": box[np.isclose(z, 0.0)],
             "outlet_1": box[np.isclose(z, 0.1)]}
    stls = {}
    for k, tris in parts.items():
        write_stl_binary(d / f"{k}.stl", tris)
        stls[k] = str(d / f"{k}.stl")
    return {"stls": stls, "openings": {"inlet": {"area": _A, "centroid": [0.01, 0.01, 0.0]},
                                       "outlet_1": {"area": _A, "centroid": [0.01, 0.01, 0.1]}},
            "bbox_min": list(_LO), "bbox_max": list(_HI), "interior_point": [0.01, 0.01, 0.05],
            "wall_bounds_fluid": True}


def _declared(vent_role="outlet"):
    # the vent marked 150 mm off the duct, where the part has no opening
    return [{"name": "wall", "type": "wall"},
            {"name": "feed", "type": "inlet", "near_mm": [10, 10, 0]},
            {"name": "exit", "type": "outlet", "near_mm": [10, 10, 100]},
            {"name": "vent", "type": vent_role, "near_mm": [150, 10, 50]}]


@pytest.fixture
def problems(monkeypatch):
    import meshpipeline.contracts as contracts
    rows: list = []
    fake = types.ModuleType("meshpipeline.contracts.problems_to_fix")
    fake.add = lambda ws, words, label="", where="": rows.append((label, where))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "meshpipeline.contracts.problems_to_fix", fake)
    monkeypatch.setattr(contracts, "problems_to_fix", fake, raising=False)
    return rows


@pytest.fixture(autouse=True)
def no_wrap(monkeypatch):
    # the inside wrap is not built here (no program): the binding's own way stands
    from meshpipeline.cad.alpha_wrap import inside_stage as IST
    monkeypatch.setattr(IST, "stage_by_inside_wrap", lambda *a, **kw: None)


def _left(ws):
    from meshpipeline.cad.internal_surface import openings_left_as_wall
    return openings_left_as_wall(ws)


def _hexcore(ws, t, decl):
    from meshpipeline.engines.bodyfit.internal import finish_staging
    keep = finish_staging(ws, {"intake_patches": decl}, t)
    return set(keep["openings"])


def _snappy(ws, t, decl):
    from meshpipeline.engines.snappy.drivers import _bind_declared_ports
    return set(_bind_declared_ports(t, decl, bore=True)[0]["openings"])


def _cfmesh(ws, t, decl):
    from meshpipeline.engines.cfmesh.cfmesh_runner import _bind_intake_shared
    return set(_bind_intake_shared(t, decl, bore=True)[0]["openings"])


def _netgen(ws, t, decl, monkeypatch=None):
    from meshpipeline.cad import internal_surface as IS
    from meshpipeline.engines.netgen import staging as NS
    IS_stage = IS.stage_internal
    IS.stage_internal = lambda *a, **kw: t                       # the B-rep staging, as recorded above
    try:
        got = NS.stage_declared(ws, geometry_path=str(ws / "part.step"), prepared=None, intake_patches=decl,
                                input_kind="fluid-domain")
    finally:
        IS.stage_internal = IS_stage
    assert got is not None
    return set(got["openings"])


@pytest.mark.parametrize("engine", [_hexcore, _snappy, _cfmesh, _netgen], ids=["hexcore", "snappy", "cfmesh", "netgen"])
def test_one_opening_on_no_hole_is_left_as_wall_and_the_rest_meshed_on_every_engine(tmp_path, problems, engine):
    ws = tmp_path / "ws"
    t = _staged(ws)
    assert engine(ws, t, _declared()) == {"feed", "exit"}
    left = _left(ws)
    assert list(left) == ["vent"] and "matches no opening of the part; it was left as wall" in left["vent"]
    assert problems == [("an opening was left as wall", "vent")]


@pytest.mark.parametrize("engine", [_hexcore, _snappy, _cfmesh], ids=["hexcore", "snappy", "cfmesh"])
def test_with_no_outlet_left_the_refusal_stands_on_every_engine(tmp_path, problems, engine):
    from meshpipeline.engines.port_binding import BindError
    ws = tmp_path / "ws"
    t = _staged(ws)
    decl = [p for p in _declared() if p["name"] != "exit"]
    with pytest.raises(BindError):
        engine(ws, t, decl)
    assert _left(ws) == {} and problems == []


def test_an_opening_already_left_as_wall_is_bound_by_no_engine_and_not_staged_again(tmp_path, monkeypatch):
    from meshpipeline.cad import cad_tessellate as CT
    from meshpipeline.cad import surface_wrap as SW
    from meshpipeline.cad.internal_surface import write_left_as_wall
    ws = tmp_path / "ws"
    t = _staged(ws)
    write_left_as_wall(ws, {"vent": "x"})
    # the binding: the full declaration given, the vent left out before binding (nothing refused)
    assert _snappy(ws, t, _declared()) == {"feed", "exit"}
    # the CAD tessellation is given no port for it
    seen = {}
    monkeypatch.setattr(CT, "_tessellate_internal", lambda g, o, **kw: seen.update(kw) or {"stls": {}})
    monkeypatch.setattr(SW, "wrap_staged_if_asked", lambda rec, out: rec)
    CT.tessellate_internal("part.step", ws / "_internal_stls",
                           declared_ports=[{"name": "feed"}, {"name": "exit"}, {"name": "vent"}])
    assert [p["name"] for p in seen["declared_ports"]] == ["feed", "exit"]


def test_the_wrap_retry_binds_the_reduced_openings(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import inside_stage as IST
    from meshpipeline.cad.internal_surface import write_left_as_wall
    ws = tmp_path / "ws"
    t = _staged(ws)
    write_left_as_wall(ws, {"vent": "x"})
    given = []

    def wrap(ws_, out_dir, *, intake_patches, input_kind, why):
        given.append([p["name"] for p in intake_patches])
        return {**t, "source": "inside_wrap"}
    monkeypatch.setattr(IST, "stage_by_inside_wrap", wrap)
    t2 = {**t, "openings": {"inlet": t["openings"]["inlet"]}}      # the staging found one opening: the wrap runs
    got, _w, _n = IST.bind_or_wrap(t2, _declared(), bore=True)
    assert given == [["wall", "feed", "exit"]] and set(got["openings"]) == {"feed", "exit"}
