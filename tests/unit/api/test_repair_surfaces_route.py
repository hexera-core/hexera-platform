# Responsibility: Verify the repair view's surfaces route serves what the console's two switches need after a
#                 delivered repair: the ORIGINAL part beside the repaired one, and the per-point "how far faces
#                 moved" field on it - built by the worker's own payload builder from two real STEP files, stored,
#                 and read back through the route.
# Boundaries: the route and application/repair_viewer.build; the database and the object store are stood in for.
from __future__ import annotations

import base64
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import meshpipeline.api.v1.simulation as sim
from meshpipeline.application.repair_viewer import REPAIR_VIEWER_LOGICAL_KEY, build

OWNER = "owner-repair-view"
JOB = "22222222-2222-4222-8222-222222222222"
KEY = "jobs/x/repair_viewer.json"


def _box_step(path: Path, dx: float) -> Path:
    """A 10 x 5 x 5 mm box, `dx` mm longer along x - a repair that moved one face."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    writer.Transfer(BRepPrimAPI_MakeBox(10.0 + dx, 5.0, 5.0).Shape(), STEPControl_AsIs)
    assert writer.Write(str(path)) == IFSelect_RetDone
    return path


@pytest.fixture(scope="module")
def payload(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("repair_view")
    section = {"allowed_change_mm": 0.1, "review_threshold_mm": 0.1,
               "problems": [{"id": "p1", "type": "close_faces", "status": "fixed",
                             "location": {"faces": ["1"], "points": []}}]}
    return build(_box_step(tmp / "original.step", 0.0), _box_step(tmp / "repaired.step", 0.2), section)


def _client(monkeypatch, blob: bytes):
    import meshpipeline.contracts.object_storage as osmod
    import meshpipeline.persistence.repositories.artifact_repository as arepo

    monkeypatch.setattr(osmod, "get_object_store",
                        lambda: SimpleNamespace(get_bytes=lambda *, object_key: blob))

    @asynccontextmanager
    async def _db():
        yield SimpleNamespace()
    monkeypatch.setattr(sim, "get_db", _db)

    async def fake_get_job(db, job_id, owner_id, *, organization_id=""):
        return SimpleNamespace(id=job_id, status="succeeded") if owner_id == OWNER else None
    monkeypatch.setattr(sim.svc, "get_job", fake_get_job)

    class _Repo:
        async def get_by_logical_key(self, db, job_id, logical_key):
            return SimpleNamespace(storage_key=KEY) if logical_key == REPAIR_VIEWER_LOGICAL_KEY else None
    monkeypatch.setattr(arepo, "ArtifactRepository", _Repo)

    app = FastAPI()
    app.include_router(sim.router, prefix="/api/v1/simulation")
    app.dependency_overrides[sim.owner_dep] = lambda: OWNER
    app.dependency_overrides[sim.org_dep] = lambda: ""
    return TestClient(app)


def _floats(b64: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(b64), dtype=np.float32)


def test_a_delivered_repair_serves_the_original_and_how_far_its_faces_moved(monkeypatch, payload):
    r = _client(monkeypatch, json.dumps(payload).encode()).get(f"/api/v1/simulation/{JOB}/repair/surfaces")
    assert r.status_code == 200, r.text
    body = r.json()

    # BOTH PARTS: "Original" is offered only when both are served
    for side in ("original", "repaired"):
        patches = (body.get(side) or {}).get("patches") or []
        assert patches and patches[0]["points_b64"] and patches[0]["polys_b64"], f"no {side} part served"

    # THE FIELD: one value per repaired point, millimetres, and the moved face measured (not all -1, not all 0)
    rep = body["repaired"]["patches"][0]
    dev = _floats(rep["deviation_b64"])
    assert len(dev) == len(_floats(rep["points_b64"])) // 3
    assert (dev >= 0).any(), "every point reads 'not measured' - the switch would have nothing to colour"
    assert dev.max() == pytest.approx(0.2, abs=0.02), "the face that moved 0.2 mm does not read 0.2 mm"
    assert (dev == 0).any(), "the faces the repair did not touch should read 0 mm"
    assert body["deviation"]["max_mm"] == pytest.approx(0.2, abs=0.02)

    # the original carries its own field too, the same length as its points
    orig = body["original"]["patches"][0]
    assert len(_floats(orig["deviation_b64"])) == len(_floats(orig["points_b64"])) // 3
    assert body["pins"] and body["pins"][0]["id"] == "p1"
