# Responsibility: Verify API-NO-CAD's split of the upload's bytes: a chat turn never fetches or measures the upload
# (measured_choice.staged_upload is "", the store untouched); the geometry worker fetches it, checks the bytes
# against the source record and measures only a match (geometry_check._keep_shape_traits); and the API's local
# copy (geometry_materializer.session_upload_path, no longer used by a turn) keeps its own rules.
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import shutil
from pathlib import Path

import pytest

import meshpipeline.application.geometry_materializer as gm
import meshpipeline.settings.runtime as rtcfg
from meshpipeline.agents.intake import measured_choice
from meshpipeline.contracts.geometry_source import GeometrySourceRef


class _Store:
    """The object store's download, over a dict of key -> bytes."""

    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects
        self.downloads = 0

    def download_file(self, *, object_key: str, destination: Path) -> None:
        self.downloads += 1
        Path(destination).write_bytes(self.objects[object_key])


def _ref(data: bytes, *, key: str = "uploads/u1/src1", suffix: str = ".stl",
         sha: str | None = None) -> GeometrySourceRef:
    return GeometrySourceRef(source_id="src1", owner_id="u1", object_key=key,
                             sha256=sha or hashlib.sha256(data).hexdigest(),
                             size_bytes=len(data), original_filename=f"part{suffix}",
                             suffix_hint=suffix)


_STL = b"solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\n" \
       b"endloop\nendfacet\nendsolid t\n"


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(rtcfg, "JOBS_DIR", str(tmp_path))
    return tmp_path


def test_a_turn_never_fetches_the_upload_staged_or_stored(jobs, monkeypatch):
    # API-NO-CAD (the yacht's confirm died at the request's 300 s measuring the upload in the API)
    monkeypatch.setattr(gm, "get_object_store", lambda: pytest.fail("a turn fetched the upload"))
    (jobs / "sess").mkdir()
    (jobs / "sess" / "input.stl").write_bytes(_STL)
    assert measured_choice.staged_upload("sess", _ref(_STL)) == ""
    assert measured_choice.staged_upload("other", _ref(_STL)) == ""
    assert sorted(p.name for p in (jobs / "sess").iterdir()) == ["input.stl"]


def _worker_keeps(monkeypatch, stored_bytes: bytes, ref: GeometrySourceRef) -> list:
    from meshpipeline.application import geometry_check as GC
    from meshpipeline.contracts import object_storage
    measured: list = []
    monkeypatch.setattr(object_storage, "get_object_store", lambda: _Store({ref.object_key: stored_bytes}))
    monkeypatch.setattr(measured_choice, "keep_traits",
                        lambda sid, path, **kw: measured.append(Path(path).read_bytes()) or {"kept": True})
    GC._keep_shape_traits("sess", {"source": ref.to_payload()}, {"read_as": "mesh"},
                          {"flow": "internal", "input_kind": "fluid-domain", "openings": []})
    return measured


def test_the_worker_measures_the_stored_upload_when_its_bytes_match_the_source_record(monkeypatch):
    assert _worker_keeps(monkeypatch, _STL, _ref(_STL)) == [_STL]


def test_bytes_that_do_not_match_the_source_record_are_never_measured(monkeypatch):
    # on the worker now (geometry_check._fetch: size and sha256 against the upload's record)
    assert _worker_keeps(monkeypatch, _STL + b"tampered", _ref(_STL)) == []


def test_the_api_copy_reads_a_staged_file_as_before(jobs, monkeypatch):
    monkeypatch.setattr(gm, "get_object_store", lambda: pytest.fail("fetched a staged upload"))
    (jobs / "sess").mkdir()
    (jobs / "sess" / "input.stl").write_bytes(_STL)
    assert gm.session_upload_path("sess", _ref(_STL)) == str(jobs / "sess" / "input.stl")


def test_the_api_copy_fetches_the_stored_source_once_and_refuses_bytes_that_do_not_match(jobs, monkeypatch):
    store = _Store({"uploads/u1/src1": _STL})
    monkeypatch.setattr(gm, "get_object_store", lambda: store)
    path = gm.session_upload_path("sess", _ref(_STL))
    assert path and Path(path).read_bytes() == _STL and Path(path).parent == jobs / "sess"
    assert gm.session_upload_path("sess", _ref(_STL)) == path and store.downloads == 1
    monkeypatch.setattr(gm, "get_object_store", lambda: _Store({"uploads/u1/src1": _STL + b"tampered"}))
    assert gm.session_upload_path("bad", _ref(_STL)) == ""
    assert not [p for p in (jobs / "bad").glob("*") if p.is_file()]


def test_no_source_too_big_or_an_unreachable_store_answers_nothing(jobs, monkeypatch):
    assert measured_choice.staged_upload("sess", None) == ""
    assert gm.session_upload_path("sess", None) == ""
    big = _ref(_STL)
    big = dataclasses.replace(big, size_bytes=gm.INTAKE_COPY_MAX_BYTES + 1)
    monkeypatch.setattr(gm, "get_object_store", lambda: pytest.fail("fetched an oversized upload"))
    assert gm.session_upload_path("sess", big) == ""

    class _Down:
        def download_file(self, **_kw):
            raise OSError("store unreachable")
    monkeypatch.setattr(gm, "get_object_store", lambda: _Down())
    assert gm.session_upload_path("sess", _ref(_STL)) == ""


def test_the_copies_on_one_host_stay_inside_their_total_bound(jobs, monkeypatch):
    # a hosted API's disk is memory: the oldest copies go first
    monkeypatch.setattr(gm, "INTAKE_COPY_TOTAL_BYTES", 2 * len(_STL))
    objects = {f"k{i}": _STL for i in range(4)}
    monkeypatch.setattr(gm, "get_object_store", lambda: _Store(objects))
    for i in range(4):
        assert gm.session_upload_path(f"s{i}", _ref(_STL, key=f"k{i}"))
    left = sorted(p.parent.name for p in jobs.glob("*/intake_copy.*"))
    assert left == ["s2", "s3"]


def test_a_real_upload_is_ranked_in_a_turn_without_fetching_it(jobs, monkeypatch):
    # end to end through the turn's own entry: no staged file, the bytes only in the store
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    import meshpipeline.agents.intake.agent as intake
    w = STEPControl_Writer()
    w.Transfer(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), 10.0,
                                        200.0).Shape(), STEPControl_AsIs)
    scratch = jobs / "scratch"
    scratch.mkdir()
    w.Write(str(scratch / "pipe.step"))
    data = (scratch / "pipe.step").read_bytes()
    shutil.rmtree(scratch)
    # API-NO-CAD: the turn never fetches it - with no traits kept it ranks on the flow alone, and says so
    monkeypatch.setattr(gm, "get_object_store", lambda: pytest.fail("a turn fetched the upload"))
    state = {"session_id": "sess", "purpose": "internal_cfd", "input_kind": "fluid-domain",
             "geometry": {"ref": _ref(data, suffix=".step").to_payload()},
             "intake_patches": [{"name": "inlet", "type": "inlet", "diameter_mm": 20.0},
                                {"name": "outlet", "type": "outlet", "diameter_mm": 20.0},
                                {"name": "wall", "type": "wall"}]}
    rec = asyncio.run(intake._measured_recommendation(state, []))
    assert rec is not None and rec.engine in rec.ranking and not measured_choice.measured(rec)
