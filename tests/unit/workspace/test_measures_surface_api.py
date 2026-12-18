# Responsibility: Verify the workspace's surface routes (api/v1/workspace/surface): a build's payload with its measures
#   and regions, the grid's light payload, and a plain sentence (never a stack trace or an id) for every failure.
from __future__ import annotations

import importlib
import sys
import types

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

MOD = "meshpipeline.api.v1.workspace.surface"


class _Ledger(types.ModuleType):
    def __init__(self):
        super().__init__("meshpipeline.application.build_ledger")
        self.builds: dict[int, dict] = {}

    def get_build(self, sid, n):
        return self.builds.get(int(n))


@pytest.fixture
def client(monkeypatch):
    led = _Ledger()
    deps = types.ModuleType("meshpipeline.api.v1.workspace.deps")

    async def part_session(sid: str):
        if sid != "s1":
            raise HTTPException(404, "There is no such part.")
        return sid
    deps.part_session = part_session
    import meshpipeline.application as app
    monkeypatch.setitem(sys.modules, "meshpipeline.application.build_ledger", led)
    monkeypatch.setattr(app, "build_ledger", led, raising=False)
    monkeypatch.setitem(sys.modules, "meshpipeline.api.v1.workspace.deps", deps)
    monkeypatch.delitem(sys.modules, MOD, raising=False)
    mod = importlib.import_module(MOD)
    import meshpipeline.render.grid_payload as G
    store = {"j3": {"surface": {"kind": "polymesh", "mesh_units": "m", "place_index": {"secret": 1},
                                "patches": [{"name": "inlet", "type": "inlet", "face_count": 1},
                                            {"name": "wall", "type": "wall", "face_count": 1}],
                                "quality_fields": {"metrics": {}, "patches": {}}}}}

    async def payload(job, db=None):
        if job == "broken":
            raise OSError("store down at 10.0.0.3")
        return store.get(job)

    async def grid(job, *, surface=None, db=None):
        data = await payload(job)
        return {**data["surface"], "grid": {"thinned": False, "faces": 2}} if data else None
    monkeypatch.setattr(G, "viewer_payload", payload)
    monkeypatch.setattr(G, "stored_grid", grid)
    monkeypatch.setattr(mod, "_up_axis", lambda sid: _none())
    api = FastAPI()
    api.include_router(mod.router, prefix="/api/v1")
    yield types.SimpleNamespace(c=TestClient(api), led=led)
    sys.modules.pop(MOD, None)


async def _none():
    return None


def test_a_builds_surface_is_todays_payload_with_regions(client):
    client.led.builds[3] = {"number": 3, "status": "passed", "job_id": "j3"}
    r = client.c.get("/api/v1/parts/s1/builds/3/surface")
    assert r.status_code == 200
    body = r.json()
    assert body["job_id"] == "j3" and body["build"] == 3 and body["kind"] == "polymesh"
    assert "place_index" not in body
    assert body["regions"] == [{"name": "inlet", "kind": "opening", "patches": ["inlet"]},
                               {"name": "wall", "kind": "part", "patches": ["wall"]}]


def test_the_grid_surface_has_the_same_shape(client):
    client.led.builds[3] = {"number": 3, "status": "passed", "job_id": "j3"}
    r = client.c.get("/api/v1/parts/s1/builds/3/grid-surface")
    assert r.status_code == 200
    body = r.json()
    assert body["grid"] == {"thinned": False, "faces": 2}
    assert [p["name"] for p in body["patches"]] == ["inlet", "wall"] and body["regions"]


@pytest.mark.parametrize("path", ["surface", "grid-surface"])
def test_every_failure_is_a_plain_sentence(client, path):
    client.led.builds.update({4: {"number": 4, "status": "building", "job_id": None},
                              5: {"number": 5, "status": "not_delivered", "job_id": None},
                              6: {"number": 6, "status": "passed", "job_id": "broken"},
                              7: {"number": 7, "status": "passed", "job_id": "gone"}})
    cases = {9: (404, "There is no build #9 on this part."),
             4: (404, "Build #4 is still building: its mesh is shown when it ends."),
             5: (404, "Build #5 delivered no mesh to show."),
             6: (503, "The mesh view is not reachable right now. Try again in a moment."),
             7: (404, "Build #7 delivered no mesh to show.")}
    for n, (code, words) in cases.items():
        r = client.c.get(f"/api/v1/parts/s1/builds/{n}/{path}")
        assert (r.status_code, r.json()["detail"]) == (code, words), n
    r = client.c.get(f"/api/v1/parts/other/builds/3/{path}")
    assert r.status_code == 404


def test_a_compare_picture_is_served_from_its_builds_job(client, monkeypatch):
    import meshpipeline.render.grid_payload as G
    pics = {("j3", "n3_4-size-iso"): b"\x89PNG-bytes"}
    monkeypatch.setattr(G, "get_compare_picture", lambda job, name: pics.get((job, name)))
    client.led.builds[3] = {"number": 3, "status": "passed", "job_id": "j3"}
    r = client.c.get("/api/v1/parts/s1/builds/3/compare/n3_4-size-iso.png")
    assert r.status_code == 200 and r.content == b"\x89PNG-bytes" and r.headers["content-type"] == "image/png"
    r = client.c.get("/api/v1/parts/s1/builds/3/compare/n3_4-gap-iso.png")
    assert r.status_code == 404 and r.json()["detail"].startswith("That comparison picture of build #3")
    assert client.c.get("/api/v1/parts/other/builds/3/compare/n3_4-size-iso.png").status_code == 404


def test_a_bad_picture_name_reads_as_no_picture():
    from meshpipeline.render.grid_payload import get_compare_picture
    assert get_compare_picture("j3", "../../secrets") is None
