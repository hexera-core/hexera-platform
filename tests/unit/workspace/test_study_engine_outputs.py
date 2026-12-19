# Responsibility: Verify that a study build is downloadable like any build (18 Dec): its delivered mesh finalized as a
#   job's, its downloads planned by the job's own planner (the solver files the mesher wrote, the bundle) and kept
#   under the study build, and read back as the rows the build's outputs route reads from a job's artifacts.
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

pytest.importorskip("meshpipeline.contracts.workspace")

from meshpipeline.application import study_workers as SW  # noqa: E402

STUDY = {"id": "st_9", "session_id": "55555555-5555-4555-8555-555555555555"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    from meshpipeline.contracts.object_storage import StoredObject
    root = tmp_path / "store"

    class Store:
        keys: dict[str, Path] = {}

        def upload_file(self, *, local_path, object_key, content_type):
            dest = root / object_key
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = Path(local_path).read_bytes()
            dest.write_bytes(data)
            self.keys[object_key] = dest
            return StoredObject(object_key=object_key, size_bytes=len(data), content_type=content_type,
                                checksum=hashlib.md5(data).hexdigest())  # noqa: S324

        def download_file(self, *, object_key, destination):
            Path(destination).write_bytes(self.keys[object_key].read_bytes())

        def stat_object(self, *, object_key):
            return StoredObject(object_key=object_key, size_bytes=self.keys[object_key].stat().st_size)

        def delete_object(self, *, object_key):
            self.keys.pop(object_key, None)
    s = Store()
    monkeypatch.setattr(SW, "_store", lambda: s)
    return s


def test_a_real_fea_build_is_delivered_with_the_job_s_own_downloads(tmp_path, store):
    pytest.importorskip("gmsh")
    from tests.unit.engineer import synthetic_parts as SP

    from meshpipeline.engineer.routes.gmsh_fea import GmshFea

    route = GmshFea(SP.bracket_with_holes(tmp_path), 1.0)
    root = tmp_path / "w"
    route.scene(root)
    res = route.build(root, "b1", [{"id": "C1", "op": "size", "where": ["all"], "size_mm": 6}])
    assert res.ok, res.error
    facts = SW.measure_delivered(root, root / "builds" / "b1" / "mesh.msh", {"controls": []}, "b1", route,
                                 keep=lambda ws, engine: SW.keep_outputs(ws, engine, STUDY, 3))
    assert "cad_gap_max_mm" in facts
    # the Plot view's counts of this mesh, kept beside its downloads: a study build has no stored viewer mesh
    from meshpipeline.render import plot_spreads as PS
    kept = json.loads(store.keys[SW.spreads_key("st_9", 3)].read_text())
    assert kept["v"] == PS.VERSION and kept["default"] == "scaled_jacobian" and kept["note"] == ""
    assert {"scaled_jacobian", "size", "size_step", "max_dihedral"} <= {m["measure"] for m in kept["measures"]}
    assert len({m["n"] for m in kept["measures"]}) == 1              # every one of them counts every element
    engine, rows = SW.study_outputs("st_9", 3)
    assert engine == "gmsh"
    types = {t for t, _k, _s, _b in rows}
    assert "mesh_bundle" in types, rows                            # the job's own archive
    names = {Path(s).name for _t, _k, s, _b in rows}
    assert "mesh.inp" in names, names                              # the solver decks, as a job offers them
    assert all(s.startswith("studies/st_9/b3/outputs/") for _t, _k, s, _b in rows)
    assert "viewer_data" not in types                              # the viewer's own payloads are never offered
    for _t, _k, s, b in rows:
        assert store.keys[s].stat().st_size == b
    assert not (root / "_measure").exists()


def _case(root: Path) -> Path:
    """A hex core build's case as the mesh machine returns it: the polyMesh and the exports it wrote beside it."""
    from meshpipeline.engines import cfd_exports as CX
    case = root / "builds" / "b2" / "case"
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True)
    for name in ("points", "faces", "owner", "neighbour"):
        (pm / name).write_text(f"// {name}\n")
    (pm / "boundary").write_text("2\n(\n body\n {\n type wall;\n nFaces 4;\n startFace 0;\n }\n farfield\n {\n"
                                 " type patch;\n nFaces 2;\n startFace 4;\n }\n)\n")
    (case / "system").mkdir()
    (case / "system" / "controlDict").write_text("application none;\n")
    (case / "mesh_quality.json").write_text(json.dumps({"cells": 812_000}))
    (case / "bodyfit_spec.json").write_text(json.dumps({"far_name": "farfield"}))
    CX.write_exports(case, bashrc="/nonexistent/bashrc", guard_s=60)      # the OpenFOAM case zip; no converter here
    assert (case / CX.OPENFOAM_ZIP).is_file()
    return pm


def test_a_cfd_build_keeps_the_solver_files_the_mesher_wrote_through_the_job_s_planner(tmp_path, store,
                                                                                       monkeypatch):
    from meshpipeline.application import artifact_uploader as AU
    from meshpipeline.engines import cfd_exports as CX
    from meshpipeline.engines import registry, runtime

    finalized: list[str] = []

    class Engine:
        def finalize(self, ws, patches, engine, domain, internal, params, flow):
            finalized.append(engine)
            Path(ws, "mesh_manifest.json").write_text(json.dumps({"patch_types": {"body": "wall",
                                                                                   "farfield": "farfield"}}))
            return {"success": True}
    monkeypatch.setattr(runtime, "get_engine", lambda name: Engine())
    monkeypatch.setattr(registry, "get_spec", lambda name: type("S", (), {"viewer_surface": None})())
    planned: list = []

    def plan(job_id, ws, scratch, engine):
        # what the job's planner gives a flow engine's workspace: its solver files (the job's own cfd_export_plan)
        # and the viewer's payload, which is never a download
        got = AU.cfd_export_plan(job_id, ws)
        view = ws / "viewer.json"
        view.write_text("{}")
        scratch.append(view)
        planned.extend(got)
        return [*got, AU._Planned(AU.ArtifactType.viewer_data, "viewer", f"jobs/{job_id}/viewer.json",
                                  "application/json", view, required=False)]
    monkeypatch.setattr(AU, "plan_artifacts", plan)
    pm = _case(tmp_path)
    SW.measure_delivered(tmp_path, pm, {}, "b2", route=None,
                         keep=lambda ws, engine: SW.keep_outputs(ws, engine, STUDY, 4))
    assert finalized == ["bodyfit"]
    engine, rows = SW.study_outputs("st_9", 4)
    assert engine == "bodyfit" and [Path(s).name for _t, _k, s, _b in rows] == [CX.OPENFOAM_ZIP]
    assert rows[0][0] == "mesh" and "export" in rows[0][1]
    assert store.keys[rows[0][2]].read_bytes() == (pm.parent.parent / CX.OPENFOAM_ZIP).read_bytes()


def test_a_build_with_nothing_kept_has_no_downloads(store):
    assert SW.study_outputs("st_9", 7) == ("", [])


def test_a_download_that_cannot_be_kept_never_ends_the_build(tmp_path, store, monkeypatch):
    from meshpipeline.application import artifact_uploader as AU

    def broken(*a, **k):
        raise RuntimeError("store down")
    monkeypatch.setattr(AU, "plan_artifacts", broken)
    monkeypatch.setattr(SW, "_fea_surface", lambda *a, **k: {"quality_fields": {"summary": {"size_min_mm": 1.5}}})
    mesh = tmp_path / "mesh.msh"
    mesh.write_text("x")
    facts = SW.measure_delivered(tmp_path, mesh, {}, "b1", route=None,
                                 keep=lambda ws, engine: SW.keep_outputs(ws, engine, STUDY, 5))
    assert facts == {"size_min_mm": 1.5}


# ------------------------------------------------------------------------------- the build's outputs route
PART = "66666666-6666-4666-8666-666666666666"


@pytest.fixture
def route(fake_ledger, monkeypatch):
    """The builds router with its real owner check (deps.part_session): the part is u1's."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from meshpipeline.api.security import owner_dep
    from meshpipeline.api.v1.workspace import builds as B
    from meshpipeline.api.v1.workspace import deps as D
    from meshpipeline.application import build_ledger as BL
    from meshpipeline.application import job_service
    from meshpipeline.persistence.repositories import session_repository as SR

    class Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    async def get_for_owner(self, db, sid, owner_id, organization_id=None):
        return object() if str(sid) == PART and owner_id == "u1" else None
    monkeypatch.setattr(D, "get_db", lambda: Db())
    monkeypatch.setattr(SR.SessionRepository, "get_for_owner", get_for_owner)
    signed: list[str] = []

    async def signed_url(self, key, size=None):
        signed.append(key)
        return f"https://signed/{key}"
    monkeypatch.setattr(job_service.JobService, "signed_url", signed_url)
    monkeypatch.setattr(SW, "study_outputs", lambda study_id, n: (
        "bodyfit", [("mesh", "openfoam_case_export", f"studies/{study_id}/b{n}/outputs/openfoam_case.zip", 2048),
                    ("viewer_data", "viewer", f"studies/{study_id}/b{n}/outputs/viewer.json", 10)]))
    BL.reserve_build(PART, parent=None, study_id="st_9", round=1, started_by="opus", worker_mode="as_set",
                     engine="bodyfit")
    user = {"id": "u1"}
    app = FastAPI()
    app.include_router(B.router, prefix="/api/v1")
    app.dependency_overrides[owner_dep] = lambda: user["id"]
    from meshpipeline.api.security import org_dep
    app.dependency_overrides[org_dep] = lambda: ""
    return TestClient(app), user, signed


def test_the_owner_gets_a_study_build_s_downloads_with_signed_links(route):
    client, _user, signed = route
    got = client.get(f"/api/v1/parts/{PART}/builds/1/outputs")
    assert got.status_code == 200, got.text
    outs = got.json()["outputs"]
    assert [(o["kind"], o["bytes"]) for o in outs] == [("mesh", 2048)]          # the viewer's payload never offered
    assert outs[0]["url"] == "https://signed/studies/st_9/b1/outputs/openfoam_case.zip"
    assert signed == ["studies/st_9/b1/outputs/openfoam_case.zip"]


def test_another_user_gets_nothing_and_no_link_is_made(route):
    client, user, signed = route
    user["id"] = "u2"
    got = client.get(f"/api/v1/parts/{PART}/builds/1/outputs")
    assert got.status_code == 404
    assert "signed" not in got.text and signed == []
