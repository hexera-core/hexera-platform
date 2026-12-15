# Responsibility: THE REAL STORE ADAPTER, OVER HTTP (live run 2, 15 Dec: a message sent during a run was "not kept"):
# MinioStore's create-if-absent against a stand-in S3 server and a GCS-like one - each takes its own precondition, a
# second write to the same key loses, a server that refuses the first header is asked with the other - and the
# engineer's mid-run message slots kept and read back through it.
# Boundaries: a loopback stand-in server (tests/unit/infra/_s3_stand_in.py); the minio client and the adapter are the
# product's own.
from __future__ import annotations

import pytest

pytest.importorskip("minio")

from datetime import UTC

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


GOOGLE = {"google_hmac": "s"}


@pytest.mark.parametrize("server", [GOOGLE], indirect=True)
def test_minios_own_signing_can_never_carry_googles_precondition(server, tmp_path, monkeypatch):
    # live run 3, 15 Dec: the S3 signer adds x-amz-date and x-amz-content-sha256, and GCS with an HMAC key refuses
    # any x-goog-* header beside them (400 ExcessHeaderValues) - the cause, kept on record
    st = _store()
    monkeypatch.setattr(st, "_google", lambda: False)
    monkeypatch.setattr(st, "_create_headers", lambda: [MinioStore._GCS_CREATE])
    with pytest.raises(Exception, match="ExcessHeaderValues"):
        _put(st, tmp_path, "g/slot.json", "one")


@pytest.mark.parametrize("server", [GOOGLE], indirect=True)
def test_on_google_the_write_is_signed_googles_way_and_the_second_loses(server, tmp_path, monkeypatch):
    st = _store()
    monkeypatch.setattr(st, "_google", lambda: True)
    assert _put(st, tmp_path, "g/slot.json", "one") is True
    assert _put(st, tmp_path, "g/slot.json", "two") is False
    assert server.objects["g/slot.json"] == b"one"
    puts = [h for m, k, h in server.requests if m == "PUT" and k]
    assert len(puts) == 2 and all(h["Authorization"].startswith("GOOG4-HMAC-SHA256 ") for h in puts)
    assert all(h["x-goog-if-generation-match"] == "0" and not any(n.lower().startswith("x-amz-") for n in h)
               and "If-None-Match" not in h for h in puts), puts


@pytest.mark.parametrize("server", [GOOGLE], indirect=True)
def test_on_google_the_engineers_midrun_messages_are_kept(server, tmp_path, monkeypatch):
    from meshpipeline.engineer import record as REC
    monkeypatch.setattr(MinioStore, "_google", staticmethod(lambda: True))
    st = _store()
    why: list[str] = []
    for i, words in enumerate(("outer edges finer", "and the holes")):
        assert REC.add_midrun(tmp_path, "sess-1", {"id": f"m{i}", "words": words}, store=st, why=why), why
    assert [n["words"] for n in REC.read_midrun("sess-1", tmp_path, store=st)] == ["outer edges finer",
                                                                                    "and the holes"]


def test_the_google_signer_is_the_s3_signer_with_googles_names():
    # the same canonical request minio signs (AWS4, byte for byte), so GOOG4 differs only in the names GCS documents
    from datetime import datetime

    from minio.helpers import BaseURL
    from minio.signer import sign_v4_s3

    from meshpipeline.adapters.object_storage.goog4 import sign
    now = datetime(2026, 12, 15, 20, 1, 2, tzinfo=UTC)
    url = BaseURL("https://storage.googleapis.com", "auto").build("PUT", "auto", bucket_name="b",
                                                                  object_name="sessions/a b/slot/000000.json")
    h = {"Content-Type": "application/json", "x-goog-if-generation-match": "0", "Content-Length": "2"}
    creds = type("C", (), {"access_key": "AK", "secret_key": "SK", "session_token": None})()
    ref = sign_v4_s3("PUT", url, "auto", {**h, "Host": url.netloc, "x-amz-content-sha256": "UNSIGNED-PAYLOAD",
                                          "x-amz-date": "20261215T200102Z"}, creds, "UNSIGNED-PAYLOAD", now)
    kw = {"method": "PUT", "host": url.netloc, "path": "/b/sessions/a b/slot/000000.json", "region": "auto",
              "access_key": "AK", "secret_key": "SK", "headers": h, "now": now}
    assert sign(**kw, scheme="AWS4")["Authorization"] == ref["Authorization"]
    goog = sign(**kw)
    assert goog["Authorization"].startswith("GOOG4-HMAC-SHA256 Credential=AK/20261215/auto/storage/goog4_request")
    assert goog["x-goog-date"] == "20261215T200102Z" and not any(k.startswith("x-amz") for k in goog)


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


#: THE KNOWN VECTOR: GCS's documented V4 recipe for this one request, frozen (the test below also computes it
#: independently of goog4.py, so a change to the signer that drifts from the recipe fails here twice)
VECTOR_SIGNATURE = "e816f4395d7effa638bfe1708912aa426392e726042cc23335d780fba5405b6a"


def _google_headers(monkeypatch):
    from datetime import datetime

    import meshpipeline.settings.providers as provcfg
    for k, v in (("MINIO_ENDPOINT", "storage.googleapis.com"), ("MINIO_REGION", "auto"),
                 ("MINIO_ACCESS_KEY", "GOOG1EXAMPLEID"), ("MINIO_SECRET_KEY", "example-secret")):
        monkeypatch.setattr(provcfg, k, v)
    st = MinioStore.__new__(MinioStore)
    path = "/dev-bucket/sessions/s1/engineer/midrun/slot/000000.json"
    return path, st._goog4_headers(path, b'{"id": "m1"}', "application/json",
                                   datetime(2026, 12, 15, 19, 32, 13, tzinfo=UTC))


def test_the_create_only_write_on_google_sends_exactly_googles_headers(monkeypatch):
    # live run 3, 15 Dec: 400 ExcessHeaderValues - GCS refuses x-amz-* beside x-goog-*. The exact set, pinned.
    _path, h = _google_headers(monkeypatch)
    assert sorted(n.lower() for n in h) == ["authorization", "content-length", "content-md5", "content-type", "host",
                                            "x-goog-content-sha256", "x-goog-date", "x-goog-if-generation-match"]
    assert not any(n.lower().startswith("x-amz-") for n in h) and "If-None-Match" not in h
    assert h["x-goog-if-generation-match"] == "0" and h["x-goog-content-sha256"] == "UNSIGNED-PAYLOAD"
    assert h["Authorization"] == (
        "GOOG4-HMAC-SHA256 Credential=GOOG1EXAMPLEID/20261215/auto/storage/goog4_request, SignedHeaders="
        "content-length;content-md5;content-type;host;x-goog-content-sha256;x-goog-date;x-goog-if-generation-match, "
        f"Signature={VECTOR_SIGNATURE}")


def test_the_signature_is_googles_v4_recipe_worked_out_here(monkeypatch):
    # the recipe written out without goog4.py: canonical request, string to sign, the GOOG4 key chain
    import hashlib
    import hmac
    path, h = _google_headers(monkeypatch)
    canon = {k.lower(): v for k, v in h.items() if k != "Authorization"}
    names = sorted(canon)
    request = "\n".join(["PUT", path, "", "".join(f"{n}:{canon[n]}\n" for n in names), ";".join(names),
                         "UNSIGNED-PAYLOAD"])
    scope = "20261215/auto/storage/goog4_request"
    to_sign = "\n".join(["GOOG4-HMAC-SHA256", "20261215T193213Z", scope,
                         hashlib.sha256(request.encode()).hexdigest()])
    key = ("GOOG4" + "example-secret").encode()
    for part in ("20261215", "auto", "storage", "goog4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    assert hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest() == VECTOR_SIGNATURE


@pytest.mark.parametrize("server", [GOOGLE], indirect=True)
def test_a_refused_create_says_its_status_code_and_header_names_never_values(server, tmp_path, monkeypatch):
    # the next dev run must say exactly what GCS answered: here the server holds another secret, so it refuses
    import meshpipeline.settings.providers as provcfg
    from meshpipeline.engineer import record as REC
    monkeypatch.setattr(MinioStore, "_google", staticmethod(lambda: True))
    monkeypatch.setattr(provcfg, "MINIO_SECRET_KEY", "not-the-servers")
    why: list[str] = []
    assert REC.add_midrun(tmp_path, "sess-1", {"id": "m1", "words": "x"}, store=_store(), why=why) is False
    said = why[0]
    assert "403" in said and "SignatureDoesNotMatch" in said, said
    assert "headers sent: authorization, content-length, content-md5, content-type, host, x-goog-content-sha256, " \
           "x-goog-date, x-goog-if-generation-match" in said, said
    assert "not-the-servers" not in said and "Signature=" not in said and "GOOG4-HMAC" not in said
