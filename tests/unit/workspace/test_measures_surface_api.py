# Responsibility: Verify the workspace's surface routes (api/v1/workspace/surface): a build's payload with its measures
#   and regions, the grid's light payload, and a plain sentence (never a stack trace or an id) for every failure.
from __future__ import annotations

import types

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient


class _Ledger:
    """The seam's in-memory ledger (conftest.fake_ledger) as these tests write it: builds by number, the part's check
    list, and each build's checks as they were written."""

    def __init__(self, ledger, sid="s1"):
        self.l, self.sid, self.written = ledger, sid, {}
        put = ledger.set_checks

        def record(session_id, number, checks):
            put(session_id, number, checks)
            self.written[int(number)] = ledger.rows[session_id][int(number)]["checks"]
        ledger.set_checks = record

    @property
    def builds(self):
        return _Rows(self)

    @builds.setter
    def builds(self, rows):
        self.l.rows.pop(self.sid, None)
        self.l.top.pop(self.sid, None)
        _Rows(self).update(rows)

    @property
    def part(self):
        return self.l.part_checks(self.sid)

    @part.setter
    def part(self, checks):
        self.l.set_part_checks(self.sid, checks)

    def put(self, n, row):
        while self.l.top.get(self.sid, 0) < n:       # the numbers between are reserved and left building
            self.l.reserve_build(self.sid, parent=None, study_id=None, round=None, started_by="user",
                                 worker_mode=None, engine=None)
        self.l.finish_build(self.sid, n, **{k: ("" if k == "job_id" and v is None else v)
                                            for k, v in row.items() if k != "number"})


class _Rows(dict):
    def __init__(self, view):
        super().__init__(view.l.rows.get(view.sid) or {})
        self.v = view

    def __setitem__(self, n, row):
        self.v.put(int(n), row)
        super().__setitem__(n, self.v.l.rows[self.v.sid][int(n)])

    def update(self, rows):
        for n, row in dict(rows).items():
            self[n] = row


@pytest.fixture
def client(fake_ledger, monkeypatch):
    led = _Ledger(fake_ledger)
    from meshpipeline.api.v1.workspace import deps
    from meshpipeline.api.v1.workspace import surface as mod

    async def part_session(sid: str):                          # the caller owns s1 only
        if sid != "s1":
            raise HTTPException(404, deps.NOT_FOUND)
        return deps.Part(session_id=sid, session=None, owner_id="u", organization_id="o")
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
    api.dependency_overrides[deps.part_session] = part_session
    yield types.SimpleNamespace(c=TestClient(api), led=led)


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
