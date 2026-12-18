# Responsibility: Verify the studies endpoints: [] with a 200 for a part with none, a study with its rounds and workers, a
#   404 with a plain sentence for a study that is not on the caller's part, Stop answering {"ok": true}, and the list
#   answering well under 300 ms for a part with many studies.
from __future__ import annotations

import time
import uuid

import pytest

pytest.importorskip("meshpipeline.contracts.workspace")
deps = pytest.importorskip("meshpipeline.api.v1.workspace.deps")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from meshpipeline.api.v1.workspace import studies as API  # noqa: E402
from meshpipeline.application import study_service as SS  # noqa: E402

SID = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER = uuid.UUID("22222222-2222-4222-8222-222222222222")


class _Ledger:
    def __init__(self):
        self.n = 0

    def reserve_build(self, session_id, **_k):
        self.n += 1
        return self.n

    def finish_build(self, *_a, **_k):
        return None

    def list_builds(self, *_a, **_k):
        return []


@pytest.fixture
def client():
    SS.reset()
    SS.use_memory()
    SS.configure(ledger=_Ledger(), pusher=lambda *a: None, hooks=lambda *a: None, starter=lambda **k: None,
                 owner=lambda sid: ("u1", None), history=lambda *a: None)
    app = FastAPI()
    app.include_router(API.router, prefix="/api/v1")

    async def part(sid: uuid.UUID):
        if sid not in (SID, OTHER):
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=deps.NOT_FOUND)
        return deps.Part(session_id=sid, session=None, owner_id="u1", organization_id="")
    app.dependency_overrides[deps.part_session] = part
    yield TestClient(app)
    SS.reset()


def _study(sid=SID, name="Best shape under 20 M"):
    return SS.create_study(str(sid), kind="study", name=name, aim={"field": "worst_shape", "better": "high"},
                           limits=[], vary=[{"field": "growth", "from": 1.1, "to": 1.3}], worker_mode="as_set",
                           plan="A map of 4.", budget_builds=4, card_numbers=["cells"])


def test_a_part_with_no_study_lists_an_empty_list(client):
    r = client.get(f"/api/v1/parts/{SID}/studies")
    assert r.status_code == 200 and r.json() == {"studies": []}


def test_a_study_comes_with_its_rounds_and_workers(client):
    st = _study()
    SS.start_round(st.id, why="A map of 2.", briefs=[{"commands": [], "mode": "as_set"}] * 2)
    r = client.get(f"/api/v1/parts/{SID}/studies/{st.id}")
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "running" and d["budget"] == {"builds": 4, "used": 2}
    assert d["vary"] == [{"field": "growth", "from": 1.1, "to": 1.3}]
    assert [w["build"] for w in d["rounds"][0]["workers"]] == [1, 2]
    assert client.get(f"/api/v1/parts/{SID}/studies").json()["studies"][0]["id"] == st.id


def test_a_study_of_another_part_is_not_found_in_plain_words(client):
    st = _study(sid=OTHER)
    for path in (f"/api/v1/parts/{SID}/studies/{st.id}", f"/api/v1/parts/{SID}/studies/st_missing"):
        r = client.get(path)
        assert r.status_code == 404 and r.json() == {"detail": "This study was not found."}
    r = client.post(f"/api/v1/parts/{SID}/studies/{st.id}/stop")
    assert r.status_code == 404
    assert SS.get_study(st.id).status == "waiting_proceed"


def test_stop_answers_ok_and_stops_the_study(client):
    st = _study()
    r = client.post(f"/api/v1/parts/{SID}/studies/{st.id}/stop")
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert SS.get_study(st.id).status == "stopped"
    assert client.post(f"/api/v1/parts/{SID}/studies/{st.id}/stop").json() == {"ok": True}


def test_a_picture_name_that_is_not_a_kept_picture_is_refused(client):
    st = _study()
    r = client.get(f"/api/v1/parts/{SID}/studies/{st.id}/builds/1/pictures/..%2Fsecret.png")
    assert r.status_code == 404


def test_the_list_answers_quickly_for_many_studies(client):
    for i in range(40):
        st = _study(name=f"Study {i} with a long name to read cleanly at 1280 px wide")
        SS.start_round(st.id, why="map", briefs=[{"commands": [], "mode": "as_set"}] * 2)
    t0 = time.perf_counter()
    r = client.get(f"/api/v1/parts/{SID}/studies")
    assert r.status_code == 200 and len(r.json()["studies"]) == 40
    assert time.perf_counter() - t0 < 0.3
