# Responsibility: Verify the mesh exchange is released only after a complete local collection.
# Boundaries: it drives the real collection path and stands in only for google.cloud.storage.

# Nothing production is stubbed here: the archive bytes are real tar.gz, the extraction is the
# shipped safe_extract_tar, the workspace effects are real files on disk, and the cleanup decision
# is the one cloud_run_client makes. Only the GCS client is a double, because reaching a provider
# is exactly what this mechanism exists to avoid.
from __future__ import annotations

import gzip
import io
import json
import tarfile

import pytest

import meshpipeline.adapters.mesh_execution.cloud_run_client as crc
import meshpipeline.settings.providers as provcfg
from meshpipeline.adapters.mesh_execution.exchange_coordinates import coordinates_for

#: A well-formed operation identity, and a SECOND one whose objects must never be touched.
KEY = "a" * 64
OTHER_KEY = "b" * 64

BUCKET = "mesh-exchange-bkt"
_CONFIG = {"GCP_PROJECT_ID": "proj", "GCP_MESH_BUCKET": BUCKET, "CLOUDRUN_JOB": "job",
           "GOOGLE_APPLICATION_CREDENTIALS": "/secrets/sa.json", "GCP_REGION": "us-central1"}

#: deadline_s inside the client is `timeout + 600`. -600 makes it 0, so the poll loop never
#: iterates and returns immediately. No sleep is introduced anywhere in this suite.
_IMMEDIATE_DEADLINE = -600


class _Fault(Exception):
    pass


class _FakeBlob:
    def __init__(self, bucket: _FakeBucket, key: str) -> None:
        self._b, self.key = bucket, key

    def exists(self) -> bool:
        return self.key in self._b.objects

    def download_as_bytes(self) -> bytes:
        self._b.downloads.append(self.key)
        fault = self._b.download_faults.get(self.key)
        if fault is not None:
            if self._b.transient.get(self.key):
                # a transient fault fires ONCE: the same valid bytes succeed on the retry, which is
                # what makes the replacement collector's success meaningful rather than a new upload
                self._b.download_faults.pop(self.key)
            raise fault
        if self.key not in self._b.objects:
            raise _Fault(f"404 no such object: {self.key}")
        return self._b.objects[self.key]

    def download_to_filename(self, filename) -> None:
        # the client streams the returned workspace to disk; same object, same faults
        with open(filename, "wb") as fh:
            fh.write(self.download_as_bytes())

    def upload_from_string(self, data, content_type=None) -> None:
        self._b.objects[self.key] = data if isinstance(data, bytes) else data.encode()

    def delete(self) -> None:
        self._b.deleted.append(self.key)
        if self._b.delete_fault is not None:
            raise self._b.delete_fault
        self._b.objects.pop(self.key, None)


class _FakeBucket:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = dict(objects)
        self.deleted: list[str] = []
        self.downloads: list[str] = []
        self.download_faults: dict[str, Exception] = {}
        self.transient: dict[str, bool] = {}
        self.delete_fault: Exception | None = None

    def blob(self, key: str) -> _FakeBlob:
        return _FakeBlob(self, key)


def _tar_gz(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _traversal_tar_gz() -> bytes:
    # a genuine escaping member - safe_extract_tar must reject it, and nothing may be deleted
    return _tar_gz({"../escaped.txt": b"outside"})


def _seeded(coords, *, output: bytes, result: dict | bytes | None = None) -> dict[str, bytes]:
    other = coordinates_for(OTHER_KEY)
    objects = {
        coords.input_object_key: _tar_gz({"case.foam": b"in"}),
        coords.output_object_key: output,
        # NEIGHBOURS that must survive: another operation's exchange, and keys that merely share
        # this one's prefix. A prefix delete would take all four.
        other.input_object_key: b"other-in",
        other.output_object_key: b"other-out",
        other.result_object_key: b'{"rc": 0}',
        coords.output_object_key + ".bak": b"backup",
        coords.result_object_key + ".old": b"previous",
    }
    if result is not None:
        objects[coords.result_object_key] = (
            result if isinstance(result, bytes) else json.dumps(result).encode())
    return objects


@pytest.fixture
def bucket(monkeypatch):
    for k, v in _CONFIG.items():
        monkeypatch.setattr(provcfg, k, v)
    holder: dict[str, _FakeBucket] = {}

    class _FakeClient:
        # The project is passed explicitly, never inferred. A worker container has no gcloud
        # config and no metadata server, so a client built without one fails at dispatch rather
        # than at startup - long after the credential check said everything was fine.
        def __init__(self, project=None):
            assert project == _CONFIG["GCP_PROJECT_ID"], \
                f"the exchange client was built with project={project!r}"

        def bucket(self, name):
            assert name == BUCKET, f"the client addressed an unexpected bucket: {name!r}"
            return holder["b"]

    monkeypatch.setattr("google.cloud.storage.Client", _FakeClient)
    # A resubmission is the thing this whole mechanism exists to avoid. Any call is a test failure,
    # in every case below - not only in the recovery one.
    monkeypatch.setattr(crc, "_trigger_job",
                        lambda **kw: pytest.fail("the collector submitted a new provider job"))

    def _install(objects: dict[str, bytes]) -> _FakeBucket:
        holder["b"] = _FakeBucket(objects)
        return holder["b"]

    return _install


def _collect(workspace, *, timeout=60):
    # THE production collection entry point, unmodified.
    return crc.collect_mesh_remote(workspace, engine="cfmesh", timeout=timeout, operation_key=KEY)


def _exchange_keys(coords) -> set[str]:
    return {coords.input_object_key, coords.output_object_key, coords.result_object_key}


# the cleanup decision matrix

def test_a_poll_timeout_preserves_every_exchange_object(bucket, tmp_path):
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"m"})))   # NO result object
    out = _collect(tmp_path, timeout=_IMMEDIATE_DEADLINE)
    assert out["rc"] != 0 and "no result" in out["log_tail"]
    assert out["ran_on"]["where"] == "cloud_run"
    assert b.deleted == []
    assert _exchange_keys(coords) - set(b.objects) == {coords.result_object_key}


def test_an_unreadable_result_object_preserves_every_exchange_object(bucket, tmp_path):
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"m"}), result={"rc": 0}))
    b.download_faults[coords.result_object_key] = _Fault("503 backend error")
    out = _collect(tmp_path)
    assert out["rc"] != 0
    assert b.deleted == []
    assert _exchange_keys(coords) <= set(b.objects)


@pytest.mark.parametrize("document", [b"not json at all", b'"a bare string"', b"[1,2,3]",
                                      b'{"no_verdict": true}'])
def test_a_malformed_or_unrecognised_result_preserves_every_exchange_object(document, bucket,
                                                                            tmp_path):
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"m"}), result=document))
    out = _collect(tmp_path)
    assert out["rc"] != 0
    assert b.deleted == []
    assert _exchange_keys(coords) <= set(b.objects)


def test_a_missing_output_object_preserves_every_exchange_object(bucket, tmp_path):
    # remote success, but the collectable output is not there
    coords = coordinates_for(KEY)
    objects = _seeded(coords, output=b"", result={"rc": 0, "timed_out": False})
    objects.pop(coords.output_object_key)
    b = bucket(objects)
    out = _collect(tmp_path)
    assert out["rc"] != 0
    assert b.deleted == []
    assert {coords.input_object_key, coords.result_object_key} <= set(b.objects)


def test_an_output_download_failure_preserves_every_exchange_object(bucket, tmp_path):
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"m"}),
                       result={"rc": 0, "timed_out": False}))
    b.download_faults[coords.output_object_key] = _Fault("connection reset")
    out = _collect(tmp_path)
    assert out["rc"] != 0
    assert out["ran_on"]["where"] == "cloud_run"
    assert b.deleted == []
    assert _exchange_keys(coords) <= set(b.objects)


@pytest.mark.parametrize("bad", [
    pytest.param(b"\x1f\x8b" + b"\x00" * 40, id="corrupt-gzip"),
    pytest.param(_tar_gz({"mesh.msh": b"m" * 4096})[:80], id="truncated"),
    pytest.param(_traversal_tar_gz(), id="path-traversal"),
])
def test_an_unsafe_or_broken_archive_preserves_every_exchange_object(bad, bucket, tmp_path):
    # Retrying these exact bytes cannot succeed - the point is only that nothing is DESTROYED, so
    # an operator still has the input and the result to diagnose from.
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=bad, result={"rc": 0, "timed_out": False}))
    out = _collect(tmp_path)
    assert out["rc"] != 0
    assert b.deleted == []
    assert _exchange_keys(coords) <= set(b.objects)
    assert not (tmp_path / "escaped.txt").exists()
    assert not (tmp_path.parent / "escaped.txt").exists()


def test_a_local_filesystem_failure_during_extraction_preserves_every_exchange_object(
        bucket, tmp_path, monkeypatch):
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"m"}),
                       result={"rc": 0, "timed_out": False}))
    real_open = io.open

    def _no_space(path, mode="r", *a, **k):
        if "w" in str(mode):
            raise OSError(28, "No space left on device")
        return real_open(path, mode, *a, **k)

    monkeypatch.setattr("builtins.open", _no_space)
    out = _collect(tmp_path)
    monkeypatch.undo()
    assert out["rc"] != 0
    assert b.deleted == []
    assert _exchange_keys(coords) <= set(b.objects)


def test_a_complete_collection_deletes_exactly_the_owned_exchange_objects(bucket, tmp_path):
    coords = coordinates_for(KEY)
    other = coordinates_for(OTHER_KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"solver"}),
                       result={"rc": 0, "timed_out": False, "log_tail": "ok"}))
    out = _collect(tmp_path)

    assert out["rc"] == 0 and out["provider_reference"] == ""
    assert (tmp_path / "mesh.msh").read_bytes() == b"solver"       # real workspace effect
    # exactly three deletions, one per owned key, each once
    assert sorted(b.deleted) == sorted(_exchange_keys(coords))
    assert len(b.deleted) == 3 and len(set(b.deleted)) == 3
    assert not (_exchange_keys(coords) & set(b.objects))
    # every neighbour survives - no prefix delete happened
    for survivor in (*_exchange_keys(other), coords.output_object_key + ".bak",
                     coords.result_object_key + ".old"):
        assert survivor in b.objects, f"cleanup destroyed an unrelated object: {survivor}"


def test_a_terminal_remote_failure_with_a_collectable_workspace_is_still_collected_and_cleaned(
        bucket, tmp_path):
    # The mesh job uploads the output tar BEFORE the result JSON, so a result document implies a
    # collectable workspace even when the mesh itself failed. rc is the mesh's verdict, not
    # evidence about the exchange - this is the pre-existing contract, held unchanged.
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"log/foamLog": b"FOAM FATAL"}),
                       result={"rc": 1, "timed_out": False, "log_tail": "mesh failed"}))
    out = _collect(tmp_path)
    assert out["rc"] == 1 and out["log_tail"] == "mesh failed"
    assert (tmp_path / "log" / "foamLog").exists()
    assert sorted(b.deleted) == sorted(_exchange_keys(coords))


def test_a_cleanup_failure_does_not_disguise_the_collected_result(bucket, tmp_path, caplog):
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"solver"}),
                       result={"rc": 0, "timed_out": False, "log_tail": "ok"}))
    b.delete_fault = _Fault("permission denied on s3cr3t-bucket/AKIAEXAMPLE")
    out = _collect(tmp_path)
    assert out["rc"] == 0, "a tidy-up failure downgraded a result that was already collected"
    assert (tmp_path / "mesh.msh").exists()
    assert len(b.deleted) == 3, "cleanup stopped at the first failure instead of trying each key"
    logged = " ".join(r.getMessage() for r in caplog.records)
    for leak in ("s3cr3t-bucket", "AKIAEXAMPLE", coords.input_object_key, BUCKET):
        assert leak not in logged, f"the cleanup log leaked {leak!r}"


# the recovery guarantee

def test_a_replacement_collector_recovers_without_a_second_submission(bucket, tmp_path):
    coords = coordinates_for(KEY)
    archive = _tar_gz({"mesh.msh": b"solver", "system/controlDict": b"cd"})
    b = bucket(_seeded(coords, output=archive,
                       result={"rc": 0, "timed_out": False, "log_tail": "ok"}))

    # 1-3. the first collector finds the existing result, then fails locally on the output
    b.download_faults[coords.output_object_key] = _Fault("connection reset by peer")
    b.transient[coords.output_object_key] = True
    first_ws = tmp_path / "worker-1"
    first_ws.mkdir()
    first = _collect(first_ws)
    assert first["rc"] != 0, "the first collector reported success despite failing to collect"

    # 4. every exact exchange object survives
    assert b.deleted == []
    assert _exchange_keys(coords) <= set(b.objects)
    assert b.objects[coords.output_object_key] == archive, "the output bytes were altered"

    # 5-6. a replacement collects the SAME provider result into a FRESH workspace
    second_ws = tmp_path / "worker-2"
    second_ws.mkdir()
    second = _collect(second_ws)
    assert second["rc"] == 0 and second["log_tail"] == "ok"
    assert (second_ws / "mesh.msh").read_bytes() == b"solver"
    assert (second_ws / "system" / "controlDict").exists()

    # 7. only now is the exchange released
    assert sorted(b.deleted) == sorted(_exchange_keys(coords))
    # 8. no resubmission - _trigger_job would have failed the test; assert the shape too
    assert second["provider_reference"] == "", "a collection minted a new provider reference"


def _staging_left(parent) -> list[str]:
    # the extractor stages beside the destination as .<name>.extract_*; none may outlive the call
    return [p.name for p in parent.iterdir() if ".extract_" in p.name]


def test_a_refused_collection_leaves_no_partial_output_and_keeps_the_workspace(bucket, tmp_path):
    # A refused archive is extracted into a staging directory beside the workspace, never into
    # it, so nothing partial can reach the workspace for a later collector to mistake for output -
    # and the workspace's own files (staged inputs, plan, builder records) are not destroyed with
    # it. The INPUT object is preserved too: it is what a replacement rebuilds from.
    coords = coordinates_for(KEY)
    good = _tar_gz({"mesh.msh": b"solver"})
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"partial", "../escaped.txt": b"x"}),
                       result={"rc": 0, "timed_out": False}))
    ws1 = tmp_path / "w1"
    ws1.mkdir()
    (ws1 / "staged.foam").write_bytes(b"pre-existing")
    assert _collect(ws1)["rc"] != 0
    assert sorted(p.name for p in ws1.iterdir()) == ["staged.foam"], (
        "the refused extraction left partial output in the workspace")
    assert (ws1 / "staged.foam").read_bytes() == b"pre-existing"
    assert not _staging_left(tmp_path), "a staging directory was left behind"
    assert not (tmp_path / "escaped.txt").exists()
    assert b.deleted == []
    assert coords.input_object_key in b.objects, (
        "the input object - the only thing a replacement can rebuild the workspace from - was lost")

    b.objects[coords.output_object_key] = good            # operator replaces the bad output
    ws2 = tmp_path / "w2"
    ws2.mkdir()
    assert _collect(ws2)["rc"] == 0
    assert (ws2 / "mesh.msh").exists()
    assert sorted(b.deleted) == sorted(_exchange_keys(coords))


def _attempt_workspace(root):
    # what an attempt's workspace holds when its mesh result comes back
    ws = root / "attempt_1"
    (ws / "system").mkdir(parents=True)
    (ws / "constant" / "triSurface").mkdir(parents=True)
    (ws / "system" / "meshDict").write_bytes(b"maxCellSize 0.1;\n")
    (ws / "constant" / "triSurface" / "part.stl").write_bytes(b"solid part\nendsolid part\n")
    (ws / "builder_records.json").write_bytes(b'{"rounds": 1}')
    return ws


def _files(ws) -> dict[str, bytes]:
    return {p.relative_to(ws).as_posix(): p.read_bytes() for p in sorted(ws.rglob("*"))
            if p.is_file()}


def _limits(**over):
    from dataclasses import replace

    from meshpipeline.sandbox.safe_extract import default_limits
    return replace(default_limits(), **over)


@pytest.mark.parametrize(("limits", "archive"), [
    # the archive cap - the fclib spray-can nozzle came back as 606 MB against a 512 MiB cap
    pytest.param(_limits(max_archive_bytes=64), {"polyMesh/points": b"p" * 4096}, id="archive-cap"),
    # caps only seen once extraction has begun, where the old cleanup removed the destination
    pytest.param(_limits(max_entries=2), {"a": b"1", "b": b"2", "c": b"3"}, id="entry-cap"),
    pytest.param(_limits(max_file_bytes=8), {"polyMesh/points": b"p" * 64}, id="per-file-cap"),
    pytest.param(_limits(max_total_uncompressed_bytes=8), {"a": b"1" * 6, "b": b"2" * 6},
                 id="total-cap"),
])
def test_a_returned_archive_over_a_limit_keeps_the_workspace_and_reports_uncollected(
        limits, archive, bucket, tmp_path, monkeypatch):
    from meshpipeline.contracts.mesh_execution import RUN_UNCOLLECTED_TAG
    coords = coordinates_for(KEY)
    # the remote's copy of the payload comes back beside the new mesh: the overwrite must not land
    returned = {"system/meshDict": b"REMOTE COPY", **archive}
    b = bucket(_seeded(coords, output=_tar_gz(returned),
                       result={"rc": 0, "timed_out": False, "quality": {"cells": 7_000_000}}))
    monkeypatch.setattr(crc, "result_extraction_limits", lambda: limits)
    ws = _attempt_workspace(tmp_path)
    before = _files(ws)

    out = _collect(ws)

    assert out["rc"] != 0
    assert out["log_tail"].startswith(RUN_UNCOLLECTED_TAG), out["log_tail"]
    assert "cells=7000000" in out["log_tail"], "the remote's own summary was dropped"
    assert _files(ws) == before, "a refused returned archive changed the caller's workspace"
    assert not _staging_left(tmp_path), (
        "the staging directory was left beside the workspace")
    assert b.deleted == [] and _exchange_keys(coords) <= set(b.objects)


def test_a_returned_workspace_is_merged_over_the_attempt_workspace(bucket, tmp_path):
    # the success path through the staging directory: the remote's files replace same-named ones,
    # new ones are added, and the caller's files the archive does not carry are kept
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({
        "system/meshDict": b"maxCellSize 0.05;\n",
        "constant/polyMesh/points": b"pts", "log.cartesianMesh": b"End"}),
        result={"rc": 0, "timed_out": False}))
    ws = _attempt_workspace(tmp_path)
    assert _collect(ws)["rc"] == 0
    assert _files(ws) == {
        "builder_records.json": b'{"rounds": 1}',
        "constant/polyMesh/points": b"pts",
        "constant/triSurface/part.stl": b"solid part\nendsolid part\n",
        "log.cartesianMesh": b"End",
        "system/meshDict": b"maxCellSize 0.05;\n",
    }
    assert not _staging_left(tmp_path)
    assert sorted(b.deleted) == sorted(_exchange_keys(coords))


def test_the_collector_never_downloads_the_input_object(bucket, tmp_path):
    # The input is kept for a REPLACEMENT's benefit, not read on the collect path; downloading it
    # would be a fallible step with nothing to gain.
    coords = coordinates_for(KEY)
    b = bucket(_seeded(coords, output=_tar_gz({"mesh.msh": b"m"}),
                       result={"rc": 0, "timed_out": False}))
    _collect(tmp_path)
    assert coords.input_object_key not in b.downloads


@pytest.mark.parametrize("bad", [
    pytest.param(b"\x1f\x8b" + b"\x00" * 40, id="corrupt-gzip"),
    pytest.param(_tar_gz({"mesh.msh": b"m" * 4096})[:80], id="truncated"),
    pytest.param(_traversal_tar_gz(), id="path-traversal"),
])
def test_the_unsafe_archive_fixtures_are_genuinely_unsafe(bad, tmp_path):
    # Vacuity guard for the preservation cases above: if a fixture ever became a VALID archive,
    # those tests would still pass while proving nothing about a rejected collection. Asserted
    # against the real extractor, so it also pins that these are the shapes it refuses.
    from meshpipeline.sandbox.safe_extract import WorkspaceExtractionError, safe_extract_tar
    dest = tmp_path / "probe"
    with pytest.raises(WorkspaceExtractionError):
        safe_extract_tar(fileobj=io.BytesIO(bad), dest=str(dest))


def test_a_valid_fixture_extracts_so_the_preservation_cases_are_not_vacuous(tmp_path):
    # The other half: the archive the success cases use really does extract, so "collection
    # succeeded" is a distinguishable outcome rather than the only reachable one.
    from meshpipeline.sandbox.safe_extract import safe_extract_tar
    dest = tmp_path / "ok"
    safe_extract_tar(fileobj=io.BytesIO(_tar_gz({"mesh.msh": b"solver"})), dest=str(dest))
    assert (dest / "mesh.msh").read_bytes() == b"solver"
    assert gzip.decompress(_tar_gz({"mesh.msh": b"solver"}))[:8] != b""


# ------------------------------------------------------------------------------------------
# A FINISHED MESH UNDER AN EARLIER GENERATION'S COORDINATES.
#
# The operation key carries the execution generation, and persistence/lease.claim_execution
# raises that generation whenever a different execution takes over - which a worker whose child
# died always is. So the replacement arrives with a fresh key and an empty namespace, and the
# recovery above (same key, same coordinates) can never fire for it.
#
# MEASURED, JOB 93e92d71 (2026-12-13). Generation 1 meshed the customer's cold plate for
# 2 h 32 min, uploaded 5.05 GiB with rc 0, and its collector died on a SIGSEGV. Generation 2
# meshed the SAME payload_digest for another 2 h 32 min and was thrown away the same way. Both
# claims are still in native_submission_claims differing in nothing but the generation.
#
# `finished_mesh_waiting` is what lets the replacement see the first one.

def test_a_finished_mesh_under_another_key_is_recognised(bucket):
    coords = coordinates_for(KEY)
    bucket(_seeded(coords, output=_tar_gz({"case/x": b"mesh"}),
                   result={"rc": 0, "outcome": "ok", "returned_bytes": {"raw": 23398069458}}))
    assert crc.finished_mesh_waiting(KEY) is True


def test_rc_zero_is_not_read_as_a_failure(bucket):
    """THE BUG THIS CAUGHT. `int(result.get("rc", 1) or 1)` is the idiom the rest of this file
    uses for strings, and rc 0 is falsy - so the first version of this check turned the ONE
    value worth collecting into the one value refused. Run against job 93e92d71's real
    exchange it answered False on an rc-0, checkMesh-clean, 5.05 GiB mesh."""
    coords = coordinates_for(KEY)
    bucket(_seeded(coords, output=_tar_gz({"case/x": b"mesh"}), result={"rc": 0}))
    assert crc.finished_mesh_waiting(KEY) is True, (
        "an rc of 0 is the success case and must not be read as a failure")


@pytest.mark.parametrize("result, why", [
    ({"rc": 1}, "a mesh that failed is re-meshed, not collected"),
    ({"rc": "0"}, "a string rc is not evidence of a clean run"),
    ({"outcome": "ok"}, "a document with no rc says nothing about the mesh"),
    (b"{not json", "an unreadable document is not evidence"),
])
def test_only_a_clean_finished_mesh_earns_the_skip(bucket, result, why):
    coords = coordinates_for(KEY)
    bucket(_seeded(coords, output=_tar_gz({"case/x": b"mesh"}), result=result))
    assert crc.finished_mesh_waiting(KEY) is False, why


def test_both_objects_are_required(bucket):
    """A result ordinarily implies an output - the mesher uploads the tar first. But this
    decides whether to SKIP two and a half hours of meshing, and an output a half-finished
    cleanup removed would turn that saving into a lost run."""
    coords = coordinates_for(KEY)
    objects = _seeded(coords, output=_tar_gz({"case/x": b"mesh"}), result={"rc": 0})
    del objects[coords.output_object_key]
    bucket(objects)
    assert crc.finished_mesh_waiting(KEY) is False, "a result with no output is not collectable"

    objects = _seeded(coords, output=_tar_gz({"case/x": b"mesh"}))   # no result document
    bucket(objects)
    assert crc.finished_mesh_waiting(KEY) is False, "an output with no result is not finished"


def test_an_unreachable_exchange_is_never_a_reason_not_to_mesh(bucket, monkeypatch):
    """Degrading to False means the caller submits exactly as it always did. Raising here would
    turn an optimisation into an outage."""
    coords = coordinates_for(KEY)
    bucket(_seeded(coords, output=_tar_gz({"case/x": b"mesh"}), result={"rc": 0}))
    monkeypatch.setattr("google.cloud.storage.Client",
                        lambda project=None: (_ for _ in ()).throw(_Fault("no credentials")))
    assert crc.finished_mesh_waiting(KEY) is False
