# Responsibility: THE REAL STORE ADAPTER, OVER HTTP (live run 2, 15 Dec: a message sent during a run was "not kept"):
# MinioStore's create-if-absent against a stand-in S3 server and a GCS-like one - each takes its own precondition, a
# second write to the same key loses, a server that refuses the first header is asked with the other - and the
# engineer's mid-run message slots kept and read back through it.
# Boundaries: a loopback stand-in server (tests/unit/infra/_s3_stand_in.py); the minio client and the adapter are the
# product's own.
from __future__ import annotations

import pytest

pytest.importorskip("minio")

from tests.unit.infra._s3_stand_in import S3Stub  # noqa: E402

from meshpipeline.adapters.object_storage.minio import MinioStore  # noqa: E402

BUCKET = "hexera-test"


@pytest.fixture
def server(request, monkeypatch):
    import meshpipeline.settings.providers as provcfg
    stub = S3Stub(**getattr(request, "param", {}))
    for k, v in (("MINIO_ENDPOINT", stub.endpoint), ("MINIO_SECURE", False), ("MINIO_ACCESS_KEY", "k"),
                 ("MINIO_SECRET_KEY", "s"), ("MINIO_REGION", "us-east-1"), ("MINIO_BUCKET", BUCKET)):
        monkeypatch.setattr(provcfg, k, v)
    yield stub
    stub.close()


def _store():
    st = MinioStore()
    st._bucket = BUCKET
    return st


def _put(store, tmp_path, key, text):
    f = tmp_path / f"{abs(hash((key, text)))}.json"
    f.write_text(text)
    return store.create_object_if_absent(local_path=f, object_key=key, content_type="application/json")


@pytest.mark.parametrize("server", [{}, {"gcs": True}], indirect=True, ids=["s3", "refuses-if-none-match"])
def test_the_first_write_wins_and_the_second_loses(server, tmp_path):
    st = _store()
    assert _put(st, tmp_path, "a/slot.json", '{"id": 1}') is True
    assert _put(st, tmp_path, "a/slot.json", '{"id": 2}') is False
    assert server.objects["a/slot.json"] == b'{"id": 1}'


@pytest.mark.parametrize("server", [{"ignore_s3_header": True}], indirect=True)
def test_a_google_endpoint_sends_googles_own_header(server, tmp_path, monkeypatch):
    # a server that silently ignores If-None-Match on a PUT (writes over) is safe only with x-goog first
    st = _store()
    monkeypatch.setattr(st, "_create_headers", lambda: [MinioStore._GCS_CREATE, MinioStore._S3_CREATE])
    assert _put(st, tmp_path, "g/slot.json", "one") is True
    assert _put(st, tmp_path, "g/slot.json", "two") is False
    assert server.objects["g/slot.json"] == b"one"
    puts = [h for m, k, h in server.requests if m == "PUT" and k]
    assert all("If-None-Match" not in h for h in puts), puts


def test_the_engineers_midrun_messages_are_kept_and_read_back(server, tmp_path):
    from meshpipeline.engineer import record as REC
    st = _store()
    folder = tmp_path / "rec"
    folder.mkdir()
    why: list[str] = []
    assert REC.add_midrun(folder, "sess-1", {"id": "m1", "words": "outer edges finer"}, store=st, why=why), why
    assert REC.add_midrun(folder, "sess-1", {"id": "m2", "words": "and the holes"}, store=st, why=why), why
    got = REC.read_midrun("sess-1", folder, store=st)
    assert [n["words"] for n in got] == ["outer edges finer", "and the holes"]


@pytest.mark.parametrize("server", [{"deny": True}], indirect=True)
def test_a_store_that_refuses_says_why(server, tmp_path):
    from meshpipeline.engineer import record as REC
    st = _store()
    why: list[str] = []
    assert REC.add_midrun(tmp_path, "sess-1", {"id": "m1", "words": "x"}, store=st, why=why) is False
    assert why and "StorageError" in why[0] and "AccessDenied" in why[0], why
