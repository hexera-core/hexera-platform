# Responsibility: Verify the builds endpoints (workspace A1, contract 8.1) on the fake ledger: the list leaves out steps,
#   tries and pictures; an empty part is [] with a 200; a missing build is a 404 in plain words; one build is the full
#   Build; fields and series come from the builds' facts; a plot that is not a PlotSpec is a 422 in words; Opus's
#   look_builds gives the same numbers the endpoint returns.
from __future__ import annotations

import asyncio
import time
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meshpipeline.application import build_ledger as BL

SID = str(uuid.UUID(int=77))


@pytest.fixture
def client(fake_ledger):
    from meshpipeline.api.v1.workspace import builds as B
    from meshpipeline.api.v1.workspace.deps import Part, part_session

    app = FastAPI()
    app.include_router(B.router, prefix="/api/v1")

    async def mine(sid: uuid.UUID) -> Part:
        return Part(session_id=sid, session=None, owner_id="u1", organization_id="")

    from meshpipeline.api.security import owner_dep
    app.dependency_overrides[part_session] = mine
    app.dependency_overrides[owner_dep] = lambda: "u1"
    return TestClient(app)


def _three(ledger):
    """#1 a first mesh, #2 a send-back of #1, #3 a change of #2 - with their cells."""
    for n, (parent, cells, shape) in enumerate([(None, 1200, 0.3), (1, 1500, 0.21), (2, 2100, 0.08)], 1):
        got = BL.reserve_build(SID, parent=parent, study_id=None, round=None, started_by="user", worker_mode=None,
                               engine="gmsh")
        assert got == n
        BL.attach_job(SID, n, str(uuid.UUID(int=n)))
        BL.finish_build(SID, n, status="passed", facts={"cells": cells, "worst_shape": shape, "base_size_mm": 5 - n,
                                                       "y_plus_est_max": None},
                        steps=[{"name": "Filling the volume", "seconds": 30.0, "reused": False}],
                        summary=f"Passed at {cells:,} cells.")
    BL.set_checks(SID, 3, [{"name": "Worst shape", "field": "worst_shape", "op": ">=", "limit": 0.1, "value": 0.08,
                            "result": "failed", "measure": "scaled_jacobian"}])


def test_an_empty_part_has_an_empty_list(client):
    got = client.get(f"/api/v1/parts/{SID}/builds")
    assert got.status_code == 200 and got.json() == {"builds": []}
    assert client.get(f"/api/v1/parts/{SID}/fields").json() == {"fields": []}


def test_the_list_and_one_build(client, fake_ledger):
    _three(fake_ledger)
    rows = client.get(f"/api/v1/parts/{SID}/builds").json()["builds"]
    assert [(r["number"], r["parent"], r["facts"]["cells"]) for r in rows] == [(1, None, 1200), (2, 1, 1500),
                                                                               (3, 2, 2100)]
    assert all(k not in r for r in rows for k in ("steps", "tries", "pictures"))
    assert "y_plus_est_max" not in rows[0]["facts"]               # not measured: absent, never null
    assert rows[2]["fails"] == 1 and rows[0]["fails"] == 0
    one = client.get(f"/api/v1/parts/{SID}/builds/2").json()
    assert one["steps"][0]["name"] == "Filling the volume" and one["status_words"] == "Passed"
    from meshpipeline.contracts.workspace import Build
    Build.model_validate(one)


def test_a_missing_build_is_a_404_in_words(client, fake_ledger):
    _three(fake_ledger)
    got = client.get(f"/api/v1/parts/{SID}/builds/9")
    assert got.status_code == 404 and got.json()["detail"] == "This part has no build #9."


def test_a_build_with_no_job_has_no_outputs_yet(client, fake_ledger):
    BL.reserve_build(SID, parent=None, study_id="st_1", round=1, started_by="opus", worker_mode="fix", engine=None)
    got = client.get(f"/api/v1/parts/{SID}/builds/1/outputs")
    assert got.status_code == 200 and got.json() == {"outputs": []}


def test_fields_and_series(client, fake_ledger):
    _three(fake_ledger)
    keys = [f["key"] for f in client.get(f"/api/v1/parts/{SID}/fields").json()["fields"]]
    assert keys[0] == "base_size_mm" and set(keys) == {"base_size_mm", "cells", "worst_shape"}
    got = client.post(f"/api/v1/parts/{SID}/series", json={"kind": "scatter", "x": "base_size_mm", "y": "worst_shape",
                                                          "colour_by": None, "lines_by": None, "builds": [],
                                                          "checks": True}).json()
    assert [(p["build"], p["fails"]) for p in got["points"]] == [(1, []), (2, []), (3, ["Worst shape"])]
    assert got["limits"] == [{"field": "worst_shape", "op": ">=", "value": 0.1, "label": "limit 0.10"}]
    bad = client.post(f"/api/v1/parts/{SID}/series", json={"kind": "pie"})
    assert bad.status_code == 422 and bad.json()["detail"].startswith("This is not a plot the workspace can draw")


def test_look_builds_gives_opus_the_numbers_the_endpoint_returns(client, fake_ledger, fake_session):
    from meshpipeline.engineer.ws_tools import builds as T
    _three(fake_ledger)
    served = client.get(f"/api/v1/parts/{SID}/builds").json()["builds"]
    seen = asyncio.run(T.look_builds(fake_session(session_id=SID), {}))
    assert seen["of"] == 3
    assert [(b["number"], b["facts"], b.get("parent")) for b in seen["builds"]] == \
        [(b["number"], b["facts"], b["parent"]) for b in served]
    only = asyncio.run(T.look_builds(fake_session(session_id=SID), {"numbers": [3], "fields": ["cells"]}))
    assert only["builds"][0]["facts"] == {"cells": 2100} and only["builds"][0]["checks"][0]["result"] == "failed"
    one = asyncio.run(T.look_build(fake_session(session_id=SID), {"number": 2}))
    assert one["build"]["steps"][0]["seconds"] == 30.0 and "job_id" not in one["build"]
    assert "refused" in asyncio.run(T.look_build(fake_session(session_id=SID), {"number": 8}))
    empty = asyncio.run(T.look_builds(fake_session(session_id="nobody"), {}))
    assert empty == {"builds": [], "of": 0, "note": "this part has no builds yet"}


def test_the_tools_are_registered_for_the_lead_and_workers():
    from meshpipeline.engineer import tools as TL
    from meshpipeline.engineer import ws_registry as R
    R.load_all()
    for role in ("lead", "worker"):
        names = TL.names(TL.every(role))
        assert {"look_build", "look_builds"} <= set(names[len(TL.EVERY):])
    entry = R.registered("look_builds")
    assert R.allowed(entry, role="lead", mode="talk", running=True) == ""


def test_the_list_answers_fast_for_a_part_with_100_builds(client, fake_ledger):
    for n in range(1, 101):
        BL.reserve_build(SID, parent=n - 1 or None, study_id=None, round=None, started_by="user", worker_mode=None,
                         engine="gmsh")
        BL.finish_build(SID, n, status="passed", facts={"cells": 1000 * n, "worst_shape": 0.2})
    client.get(f"/api/v1/parts/{SID}/builds")
    t0 = time.perf_counter()
    got = client.get(f"/api/v1/parts/{SID}/builds")
    assert got.status_code == 200 and len(got.json()["builds"]) == 100
    assert time.perf_counter() - t0 < 0.3


# ------------------------------------------------------------------------------------- one mesh's spreads (Plot view)
class _Store:
    """The object store as the spreads read it: what was put is there, and every read is counted."""

    def __init__(self):
        self.held: dict[str, bytes] = {}
        self.reads: list[str] = []

    def exists(self, *, object_key):
        return object_key in self.held

    def get_bytes(self, *, object_key):
        self.reads.append(object_key)
        return self.held[object_key]

    def upload_file(self, *, local_path, object_key, content_type):
        self.held[object_key] = local_path.read_bytes()


@pytest.fixture
def stored(monkeypatch):
    """A store, and job -> surface for the payloads it stands for."""
    from meshpipeline.contracts import object_storage as OS
    from meshpipeline.render import grid_payload as GP
    store, surfaces, opened = _Store(), {}, []

    async def payload(job_id, db=None):
        opened.append(job_id)
        return {"surface": surfaces[job_id]} if job_id in surfaces else None
    monkeypatch.setattr(OS, "get_object_store", lambda: store)
    monkeypatch.setattr(GP, "viewer_payload", payload)
    return store, surfaces, opened


def _measured():
    from meshpipeline.render import plot_spreads as PS
    qf: dict = {"metrics": {"scaled_jacobian": {"limit": 0.1, "low": True}}, "patches": {}}
    PS.add(qf, "scaled_jacobian", [0.05, 0.4, 0.8, 0.9], limit=0.1, low=True)
    PS.add(qf, "size", [0.001, 0.002, 0.002, 0.004], scale=1000.0)
    return {"quality_fields": qf}


def test_one_mesh_s_spreads_are_served_as_counts_and_made_once(client, fake_ledger, stored):
    from meshpipeline.contracts.workspace import Histogram, Spreads
    _three(fake_ledger)
    store, surfaces, opened = stored
    job = str(uuid.UUID(int=2))
    surfaces[job] = _measured()
    got = client.get(f"/api/v1/parts/{SID}/builds/2/spreads")
    assert got.status_code == 200
    body = Spreads.model_validate(got.json())
    assert body.build == 2 and body.default == "scaled_jacobian" and body.note == ""
    assert [(m.measure, m.n, m.past) for m in body.measures] == [("scaled_jacobian", 4, 1), ("size", 4, 0)]
    # asked again: the kept counts, the mesh itself is not opened a second time
    assert client.get(f"/api/v1/parts/{SID}/builds/2/spreads").json() == got.json() and opened == [job]
    assert f"jobs/{job}/viewer_spreads.json" in store.held
    # the chat card's histogram of a number with no bars in the viewer
    from meshpipeline.api.v1 import simulation as SIM

    async def data(*a, **k):
        return {"surface": surfaces[job]}
    import pytest as _p
    with _p.MonkeyPatch.context() as mp:
        mp.setattr(SIM, "_viewer_data", data)
        one = client.get(f"/api/v1/parts/{SID}/builds/2/histogram?measure=size")
        assert one.status_code == 200 and Histogram.model_validate(one.json()).n == 4
        assert client.get(f"/api/v1/parts/{SID}/builds/2/histogram?measure=warp").status_code == 404


def test_a_build_with_nothing_to_plot_says_why(client, fake_ledger, stored):
    _three(fake_ledger)
    got = client.get(f"/api/v1/parts/{SID}/builds/1/spreads").json()
    assert got == {"build": 1, "default": None, "measures": [], "note": "Build #1 has no mesh to plot."}
    BL.reserve_build(SID, parent=None, study_id="st_1", round=1, started_by="opus", worker_mode="fix", engine="gmsh")
    assert client.get(f"/api/v1/parts/{SID}/builds/4/spreads").json()["note"] == "Build #4 is still building."
    BL.finish_build(SID, 4, status="passed", facts={"cells": 5})
    assert "before its elements were counted" in client.get(f"/api/v1/parts/{SID}/builds/4/spreads").json()["note"]


def test_a_study_build_s_spreads_are_the_ones_its_worker_kept(client, fake_ledger, stored):
    import json

    from meshpipeline.application.study_workers import spreads_key
    from meshpipeline.render import plot_spreads as PS
    store, _surfaces, _opened = stored
    BL.reserve_build(SID, parent=None, study_id="st_1", round=1, started_by="opus", worker_mode="fix", engine="gmsh")
    BL.finish_build(SID, 1, status="passed", facts={"cells": 4})
    store.held[spreads_key("st_1", 1)] = json.dumps({"v": PS.VERSION, **PS.spreads_of(_measured())}).encode()
    got = client.get(f"/api/v1/parts/{SID}/builds/1/spreads").json()
    assert [m["measure"] for m in got["measures"]] == ["scaled_jacobian", "size"]
    assert client.get(f"/api/v1/parts/{SID}/builds/1/histogram?measure=size").json()["n"] == 4


def test_a_store_that_is_down_is_a_503_in_words(client, fake_ledger, stored, monkeypatch):
    from meshpipeline.render import plot_spreads as PS
    _three(fake_ledger)

    async def down(*a, **k):
        raise ConnectionError("store")
    monkeypatch.setattr(PS, "of_job", down)
    got = client.get(f"/api/v1/parts/{SID}/builds/2/spreads")
    assert got.status_code == 503 and "not reachable" in got.json()["detail"]
