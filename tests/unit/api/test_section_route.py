# Responsibility: Verify the Section route serves an FEA solid's stored elements as they were packed (gzipped, for the
# browser to unpack), says 404 when the job stored none (the view then clips its surface), and shows a foreign tenant
# nothing.
from __future__ import annotations

import gzip
from types import SimpleNamespace

from tests.unit.api.test_viewer_endpoints import JOB, _client, _Store

from meshpipeline.engines.fea_section import SECTION_LOGICAL_KEY

_KEY = "jobs/x/viewer_section.bin.gz"


def _with_section(monkeypatch, *, stored: bool, owner: str | None = None):
    import meshpipeline.persistence.repositories.artifact_repository as arepo
    blob = gzip.compress(b"HXSV-the-packed-elements", mtime=0)
    kw = {"owner": owner} if owner else {}
    client, store = _client(monkeypatch, store=_Store({_KEY: blob}), **kw)

    class _Repo:
        async def get_by_logical_key(self, db, job_id, logical_key):
            return SimpleNamespace(storage_key=_KEY) if stored and logical_key == SECTION_LOGICAL_KEY else None
    monkeypatch.setattr(arepo, "ArtifactRepository", _Repo)
    return client, store, blob


def test_the_section_route_serves_the_packed_elements(monkeypatch):
    client, store, blob = _with_section(monkeypatch, stored=True)
    r = client.get(f"/api/v1/simulation/{JOB}/section.bin")
    assert r.status_code == 200, r.text
    assert r.headers["content-encoding"] == "gzip" and r.headers["x-content-type-options"] == "nosniff"
    assert r.content == b"HXSV-the-packed-elements"          # the client unpacks the gzip, as a browser does
    assert store.reads == [_KEY]


def test_a_job_without_a_section_says_so(monkeypatch):
    client, store, _blob = _with_section(monkeypatch, stored=False)
    r = client.get(f"/api/v1/simulation/{JOB}/section.bin")
    assert r.status_code == 404 and store.reads == []


def test_a_foreign_owner_sees_no_section(monkeypatch):
    client, store, _blob = _with_section(monkeypatch, stored=True, owner="owner-other")
    r = client.get(f"/api/v1/simulation/{JOB}/section.bin")
    assert r.status_code == 404 and store.reads == []
