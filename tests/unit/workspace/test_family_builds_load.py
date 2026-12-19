# Responsibility: Verify that a family or study build loads everywhere a chat build loads (19 Dec, Areen's "Shaft family
#   v1": its 3D view said "could not load", its Compare grid "None of these builds could be loaded", its outputs were
#   empty). A study build has no pipeline job: application/build_mesh finds its mesh under its study, and every
#   per-build read goes through it - the 3D view, the Compare grid, a comparison's pictures, the histogram, the
#   downloads, a version's files, Opus's compare and its step card. A build made before its worker kept its 3D view
#   has the view remade from its kept mesh on the first read (the backfill), and a real gmsh build is remade end to end.
from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import json
import time
import types
from pathlib import Path

import numpy as np
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from meshpipeline.application import build_mesh as BM

SID = "55555555-5555-4555-8555-555555555555"
STUDY = "st_fam"


# ================================================================================================== the fakes
class MemStore:
    """The object store in memory: what the routes, the helper and the worker call."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def upload_file(self, *, local_path, object_key, content_type):
        from meshpipeline.contracts.object_storage import StoredObject
        data = Path(local_path).read_bytes()
        self.objects[object_key] = data
        return StoredObject(object_key=object_key, size_bytes=len(data), content_type=content_type,
                            checksum=hashlib.md5(data).hexdigest())  # noqa: S324

    def download_file(self, *, object_key, destination):
        if object_key not in self.objects:
            raise FileNotFoundError(object_key)
        Path(destination).write_bytes(self.objects[object_key])

    def get_bytes(self, *, object_key):
        return self.objects[object_key]

    def exists(self, *, object_key):
        return object_key in self.objects

    def stat_object(self, *, object_key):
        from meshpipeline.contracts.object_storage import StoredObject
        return StoredObject(object_key=object_key, size_bytes=len(self.objects[object_key]))

    def delete_object(self, *, object_key):
        self.objects.pop(object_key, None)

    def put_json(self, key: str, body: dict) -> None:
        self.objects[key] = json.dumps(body).encode()


@pytest.fixture
def store(monkeypatch):
    from meshpipeline.contracts import object_storage as OS
    s = MemStore()
    monkeypatch.setattr(OS, "_store", s)
    BM._KNOWN.clear()
    return s


@pytest.fixture
def remaker(monkeypatch):
    """The remake asked for: a list of (study, build); `then` says what the worker does (write the view, fail, wait)."""
    asked: list = []
    box = types.SimpleNamespace(asked=asked, then=None)

    def ask(*, study_id, build):
        asked.append((study_id, int(build)))
        if box.then is not None:
            box.then(study_id, int(build))
    old = BM.use_remaker(ask)
    monkeypatch.setattr(BM, "REMAKE_POLL_S", 0.01)
    yield box
    BM.use_remaker(old)


def _square(value=0.5):
    """A tiny drawable surface: one unit square (two triangles, mm) with a size measure."""
    P = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], "<f4")
    recs = np.array([3, 0, 1, 2, 3, 0, 2, 3], "<u4")
    return {"kind": "polymesh", "mesh_units": "mm",
            "patches": [{"name": "wall", "type": "wall", "face_count": 2,
                         "points_b64": base64.b64encode(P.tobytes()).decode(),
                         "polys_b64": base64.b64encode(recs.tobytes()).decode()}],
            "quality_fields": {"metrics": {"size": {"family": "size", "unit": "mm"}},
                               "patches": {"wall": {"count": 2, "size_b64": base64.b64encode(
                                   np.full(2, value, "<f4").tobytes()).decode()}}}}


def _family(ledger, statuses=("passed", "notes", "passed")):
    """A family of builds #1.. made by a study's workers: no job on any of them, as on dev."""
    for status in statuses:
        n = ledger.reserve_build(SID, parent=None, study_id=STUDY, round=1, started_by="opus", worker_mode="fix",
                                 engine="gmsh")
        ledger.finish_build(SID, n, status=status, facts={"cells": 1000 * n})
    return ledger


def _until(test, s: float = 5.0) -> None:
    t0 = time.monotonic()
    while not test() and time.monotonic() - t0 < s:
        time.sleep(0.02)


def _view_key(n: int) -> str:
    return f"studies/{STUDY}/b{n}/{BM.VIEW_FILE}"


@pytest.fixture
def api(fake_ledger, store, monkeypatch):
    from meshpipeline.api.v1.workspace import builds as B
    from meshpipeline.api.v1.workspace import deps
    from meshpipeline.api.v1.workspace import surface as S

    async def part_session(sid: str):
        if sid != SID:
            raise HTTPException(404, deps.NOT_FOUND)
        return deps.Part(session_id=sid, session=None, owner_id="u", organization_id="o")

    async def no_up(sid):
        return None
    monkeypatch.setattr(S, "_up_axis", no_up)
    app = FastAPI()
    app.include_router(S.router, prefix="/api/v1")
    app.include_router(B.router, prefix="/api/v1")
    app.dependency_overrides[deps.part_session] = part_session
    return types.SimpleNamespace(c=TestClient(app), led=fake_ledger, store=store)


# ================================================================================================== the map
def test_every_kind_of_build_maps_to_where_its_mesh_is():
    job = BM.mesh_of({"number": 3, "status": "passed", "job_id": "j3"})
    assert (job.kind, job.prefix, job.label) == ("job", "jobs/j3", "j3")
    st = BM.mesh_of({"number": 4, "status": "notes", "job_id": "", "study_id": "st_1"})
    assert (st.kind, st.prefix, st.key("x.json")) == ("study", "studies/st_1/b4", "studies/st_1/b4/x.json")
    for status in ("building", "not_delivered", "stopped"):
        assert BM.mesh_of({"number": 5, "status": status, "job_id": "", "study_id": "st_1"}) is None
    assert BM.mesh_of({"number": 6, "status": "passed", "job_id": ""}) is None        # neither kind: nothing kept
    assert BM.mesh_of(None) is None


# ================================================================================================== every lookup
def test_the_3d_view_of_a_family_build_loads(api):
    _family(api.led)
    api.store.put_json(_view_key(2), {"engine": "gmsh", "surface": {**_square(), "place_index": {"x": 1}}})
    r = api.c.get(f"/api/v1/parts/{SID}/builds/2/surface")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["build"] == 2 and body["job_id"] == "" and body["patches"][0]["name"] == "wall"
    assert "place_index" not in body and body["regions"]


def test_the_compare_grid_loads_every_family_build_and_caches_beside_it(api):
    _family(api.led)
    for n in (1, 2, 3):
        api.store.put_json(_view_key(n), {"surface": _square(0.5 * n)})
    for n in (1, 2, 3):
        r = api.c.get(f"/api/v1/parts/{SID}/builds/{n}/grid-surface")
        assert r.status_code == 200, r.text
        assert r.json()["build"] == n and r.json()["patches"]
        assert f"studies/{STUDY}/b{n}/viewer_grid.json" in api.store.objects       # made once, kept with the build
    api.store.objects.pop(_view_key(1))                                             # the cache answers alone now
    assert api.c.get(f"/api/v1/parts/{SID}/builds/1/grid-surface").status_code == 200


def test_a_comparison_picture_of_a_family_build_is_served_from_its_study(api):
    _family(api.led)
    m = BM.mesh_of(api.led.get_build(SID, 2))
    BM.put_compare_picture(m, "n1_2-size-iso", b"\x89PNG-fam")
    assert f"studies/{STUDY}/b2/compare/n1_2-size-iso.png" in api.store.objects
    r = api.c.get(f"/api/v1/parts/{SID}/builds/2/compare/n1_2-size-iso.png")
    assert r.status_code == 200 and r.content == b"\x89PNG-fam"
    assert api.c.get(f"/api/v1/parts/{SID}/builds/2/compare/n1_2-gap-iso.png").status_code == 404
    assert BM.get_compare_picture(m, "../../secrets") is None


def test_the_outputs_of_a_family_build_are_its_kept_downloads(api, monkeypatch):
    from meshpipeline.application import job_service, study_workers

    _family(api.led)
    monkeypatch.setattr(study_workers, "study_outputs", lambda study, n: ("gmsh", [
        ("mesh_bundle", "mesh_bundle", f"studies/{study}/b{n}/outputs/bundle.zip", 10),
        ("mesh", "export_inp", f"studies/{study}/b{n}/outputs/mesh.inp", 20)]))

    class Svc:
        async def signed_url(self, key, size=None):
            return "https://signed/" + key
    monkeypatch.setattr(job_service, "JobService", Svc)
    r = api.c.get(f"/api/v1/parts/{SID}/builds/3/outputs")
    assert r.status_code == 200
    urls = [o["url"] for o in r.json()["outputs"]]
    assert urls and all(u.startswith(f"https://signed/studies/{STUDY}/b3/outputs/") for u in urls)


def test_the_histogram_of_a_family_build_reads_its_view(api, monkeypatch):
    from meshpipeline.application import build_ledger_data as WD
    _family(api.led)
    api.store.put_json(_view_key(1), {"surface": _square()})
    seen = []

    def histogram_of(surface, measure):
        seen.append(bool(surface))
        return {"measure": measure, "bins": [1, 2]} if surface else None
    monkeypatch.setattr(WD, "histogram_of", histogram_of)

    async def spreads(build):
        return {"build": build["number"], "default": None, "measures": [], "note": ""}
    from meshpipeline.api.v1.workspace import builds as B
    monkeypatch.setattr(B, "_spreads", spreads)
    r = api.c.get(f"/api/v1/parts/{SID}/builds/1/histogram?measure=size")
    assert r.status_code == 200 and r.json()["bins"] == [1, 2] and seen == [True]


def test_a_version_of_a_family_build_carries_its_downloads(monkeypatch):
    from meshpipeline.application import study_workers
    from meshpipeline.application import version_service as V
    monkeypatch.setattr(study_workers, "study_outputs", lambda study, n: ("gmsh", [
        ("mesh_bundle", "mesh_bundle", f"studies/{study}/b{n}/outputs/bundle.zip", 10)]))
    build = {"number": 2, "status": "passed", "job_id": "", "study_id": STUDY, "engine": "gmsh", "facts": {}}
    items = asyncio.run(V.available_items(build))
    assert [(i.kind, i.key) for i in items] == [("bundle", f"studies/{STUDY}/b2/outputs/bundle.zip")]


def test_opus_compares_family_builds_with_pictures_kept_under_their_study(fake_ledger, store, registry_snapshot,
                                                                          monkeypatch):
    from meshpipeline.contracts.workspace import Card
    R = registry_snapshot
    mod = importlib.reload(importlib.import_module("meshpipeline.engineer.ws_tools.checks_compare"))
    cards: list = []
    monkeypatch.setattr(R, "emit_card", lambda sid, card: (Card.model_validate(card), cards.append(card)))
    _family(fake_ledger)
    for n in (1, 2):
        store.put_json(_view_key(n), {"surface": _square(0.5 * n)})
    got = asyncio.run(mod.compare_builds(types.SimpleNamespace(session_id=SID, role="lead", t={}, brief=None),
                                         {"numbers": [1, 2], "measure": "size", "camera": "top"}))
    assert "pictures_missing" not in got, got
    assert got["pictures"] == ["#1, the top view", "#2, the top view"]
    assert {f"studies/{STUDY}/b1/compare/n1_2-size-top.png",
            f"studies/{STUDY}/b2/compare/n1_2-size-top.png"} <= set(store.objects)
    assert cards[-1]["pictures"][1]["url"] == f"/api/v1/parts/{SID}/builds/2/compare/n1_2-size-top.png"


def test_a_family_builds_step_card_offers_the_viewer():
    from meshpipeline.engineer.ws_tools import chat_screen as CS
    build = {"number": 2, "status": "passed", "status_words": "Passed", "job_id": "", "study_id": STUDY,
             "facts": {"cells": 1000}, "steps": [{"name": "Building the mesh", "seconds": 12.0}]}
    card, _missing = CS.step_card(build, "Building the mesh", [])
    assert card["buttons"] == ["show_in_viewer"]
    card, _missing = CS.step_card({**build, "status": "building", "study_id": STUDY}, "Building the mesh", [])
    assert card["buttons"] == []


def test_a_build_still_building_or_with_no_mesh_says_so(api):
    _family(api.led, statuses=("passed",))
    n = api.led.reserve_build(SID, parent=None, study_id=STUDY, round=1, started_by="opus", worker_mode="fix",
                              engine="gmsh")
    m = api.led.reserve_build(SID, parent=None, study_id=STUDY, round=1, started_by="opus", worker_mode="fix",
                              engine="gmsh")
    api.led.finish_build(SID, m, status="not_delivered")
    for path in ("surface", "grid-surface"):
        r = api.c.get(f"/api/v1/parts/{SID}/builds/{n}/{path}")
        assert (r.status_code, r.json()["detail"]) == (404, f"Build #{n} is still building: its mesh is shown when "
                                                             "it ends.")
        r = api.c.get(f"/api/v1/parts/{SID}/builds/{m}/{path}")
        assert (r.status_code, r.json()["detail"]) == (404, f"Build #{m} delivered no mesh to show.")


# ================================================================================================== the backfill
def test_an_old_family_build_has_its_view_remade_on_the_first_read(api, remaker):
    _family(api.led)

    def worker_makes_it(study, n):          # what the geometry worker's remake leaves (study_workers.remake_view)
        api.store.put_json(_view_key(n), {"surface": _square()})
    remaker.then = worker_makes_it
    r = api.c.get(f"/api/v1/parts/{SID}/builds/2/surface")
    assert r.status_code == 200, r.text
    assert remaker.asked == [(STUDY, 2)]
    assert api.c.get(f"/api/v1/parts/{SID}/builds/2/surface").status_code == 200
    assert remaker.asked == [(STUDY, 2)]                                 # kept now: never asked again


def test_reading_the_builds_list_backfills_every_old_family_build_once(api, remaker):
    _family(api.led, statuses=("passed", "notes", "not_delivered", "passed"))
    api.store.put_json(_view_key(4), {"surface": _square()})             # #4's worker kept its view already
    assert api.c.get(f"/api/v1/parts/{SID}/builds").status_code == 200
    _until(lambda: len(remaker.asked) >= 2)
    assert sorted(remaker.asked) == [(STUDY, 1), (STUDY, 2)]             # #3 delivered nothing; #4 has its view
    assert api.c.get(f"/api/v1/parts/{SID}/builds").status_code == 200
    time.sleep(0.3)
    assert sorted(remaker.asked) == [(STUDY, 1), (STUDY, 2)]             # asked once, not on every poll
    assert f"studies/{STUDY}/b1/{BM.REMAKE_MARK}" in api.store.objects


def test_a_remake_that_fails_is_said_in_words_and_a_slow_one_says_try_again(api, remaker, monkeypatch):
    _family(api.led, statuses=("passed", "passed"))

    def fails(study, n):
        if n == 1:
            api.store.put_json(f"studies/{study}/b{n}/{BM.REMAKE_MARK}",
                               {"at": time.time(), "failed": "build #1 kept no mesh"})
    remaker.then = fails
    r = api.c.get(f"/api/v1/parts/{SID}/builds/1/surface")
    assert (r.status_code, r.json()["detail"]) == (
        404, "The 3D view of build #1 could not be made: build #1 kept no mesh. Its downloads have the full mesh.")
    monkeypatch.setattr(BM, "REMAKE_WAIT_S", 0.05)
    r = api.c.get(f"/api/v1/parts/{SID}/builds/2/grid-surface")
    assert (r.status_code, r.json()["detail"]) == (
        503, "The 3D view of build #2 is being made from its mesh. Try again in a minute.")


def test_with_nothing_to_remake_an_old_build_says_it_has_no_mesh_to_show(api):
    _family(api.led, statuses=("passed",))
    old = BM.use_remaker(None)
    try:
        r = api.c.get(f"/api/v1/parts/{SID}/builds/1/surface")
        assert (r.status_code, r.json()["detail"]) == (404, "Build #1 delivered no mesh to show.")
    finally:
        BM.use_remaker(old)


def test_the_remake_runs_on_the_geometry_queue():
    from meshpipeline.adapters.pipeline_execution.celery_app import celery_app
    assert celery_app.conf.task_routes["worker.tasks.study_build_view"] == {"queue": "geometry_checks"}


# ================================================================================================== a real build
def test_a_real_family_build_keeps_its_view_and_an_old_one_is_remade_from_its_kept_mesh(tmp_path, fake_ledger, store,
                                                                                          monkeypatch):
    """A real gmsh build delivered by a worker: its 3D view kept with it (a new build); then that view, its downloads
    and its spreads thrown away (a build made before 19 Dec) and remade from the kept mesh by remake_view - and the
    route serves it, the grid made from it."""
    pytest.importorskip("gmsh")
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.application import study_service as SS
    from meshpipeline.application import study_workers as SW
    from meshpipeline.engineer.routes.gmsh_fea import GmshFea

    monkeypatch.setattr(SW, "_store", lambda: store)
    monkeypatch.setattr(SS, "_ledger", lambda: importlib.import_module("meshpipeline.application.build_ledger"))
    monkeypatch.setattr(SS, "_store", lambda: types.SimpleNamespace(
        get=lambda sid: {"id": STUDY, "session_id": SID} if sid == STUDY else None))
    import meshpipeline.settings.runtime as rtcfg
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path / "jobs"))
    _family(fake_ledger, statuses=("passed",))
    study = {"id": STUDY, "session_id": SID}

    route = GmshFea(SP.bracket_with_holes(tmp_path), 1.0)
    root = tmp_path / "w"
    route.scene(root)
    res = route.build(root, "b1", [{"id": "C1", "op": "size", "where": ["all"], "size_mm": 6}])
    assert res.ok, res.error
    (root / "session.json").write_text(json.dumps({"builds": {"b1": {"mesh_path": str(root / "builds" / "b1" /
                                                                                       "mesh.msh")}}}))
    assert SW.keep_base(root, "b1", study, 1)
    SW.measure_delivered(root, root / "builds" / "b1" / "mesh.msh", {"controls": []}, "b1", route,
                         keep=lambda ws, engine: SW.keep_outputs(ws, engine, study, 1))
    view = json.loads(store.objects[_view_key(1)])                        # a new build keeps its view as a job
    assert view["surface"]["is_mesh"] is True and view["surface"]["patches"]
    first = view["surface"]["cell_count"]

    for key in [k for k in store.objects if k != f"studies/{STUDY}/b1/{SW.BASE_FILE}"]:
        store.objects.pop(key)                                           # an old build: only its base was kept
    got = SW.remake_view(STUDY, 1)
    assert got == {"status": "made"}, got
    remade = json.loads(store.objects[_view_key(1)])
    assert remade["surface"]["is_mesh"] is True and remade["surface"]["cell_count"] == first
    assert SW.study_outputs(STUDY, 1)[1]                                 # its downloads came back too
    assert SW.spreads_key(STUDY, 1) in store.objects                     # and its spreads
    assert SW.remake_view(STUDY, 1) == {"status": "kept already"}

    m = BM.mesh_of(fake_ledger.get_build(SID, 1))
    surface = asyncio.run(BM.asurface(m))
    assert surface["patches"] == remade["surface"]["patches"]
    grid = asyncio.run(BM.astored_grid(m))
    assert grid and grid["patches"] and f"studies/{STUDY}/b1/viewer_grid.json" in store.objects


def test_a_remake_with_no_kept_mesh_is_marked_failed(tmp_path, fake_ledger, store, monkeypatch):
    from meshpipeline.application import study_service as SS
    from meshpipeline.application import study_workers as SW
    monkeypatch.setattr(SW, "_store", lambda: store)
    monkeypatch.setattr(SS, "_ledger", lambda: importlib.import_module("meshpipeline.application.build_ledger"))
    monkeypatch.setattr(SS, "_store", lambda: types.SimpleNamespace(
        get=lambda sid: {"id": STUDY, "session_id": SID} if sid == STUDY else None))
    import meshpipeline.settings.runtime as rtcfg
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path / "jobs"))
    _family(fake_ledger, statuses=("passed",))
    got = SW.remake_view(STUDY, 1)
    assert got["status"] == "failed" and "kept no mesh" in got["reason"]
    mark = json.loads(store.objects[f"studies/{STUDY}/b1/{BM.REMAKE_MARK}"])
    assert "kept no mesh" in mark["failed"]
    assert SW.remake_view("nope", 1)["status"] == "failed"
