# Responsibility: Verify api/v1/workspace/versions: the five endpoints answer in the contract's shapes, an empty part
#   is [] with a 200, another tenant's part or version is a 404 with one plain sentence, and delete is soft.
from __future__ import annotations

import importlib.util
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meshpipeline.api.security import org_dep, owner_dep
from meshpipeline.application import version_service as VS


def _support():
    name = "_hexera_versions_support"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("test_versions_support.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


S = _support()
SID, OTHER = S.SID, S.OTHER_SID


class _Sessions:
    """SessionRepository's tenant-scoped read: only "areen" owns SID."""

    async def get_for_owner(self, db, session_id, owner_id, *, organization_id=""):
        return object() if (str(session_id), owner_id) == (SID, "areen") else None


@asynccontextmanager
async def _no_db():
    yield None


@pytest.fixture
def env(monkeypatch, fake_ledger):
    from meshpipeline.api.v1.workspace import deps
    from meshpipeline.api.v1.workspace import versions as API
    from meshpipeline.persistence.repositories import session_repository
    e = S.install(monkeypatch, fake_ledger)
    # the real tenant rule (part_session) on both paths, /parts/{sid} and /versions/{id}, on a fake read
    monkeypatch.setattr(session_repository, "SessionRepository", _Sessions)
    monkeypatch.setattr(deps, "get_db", _no_db)
    app = FastAPI()
    app.include_router(API.router, prefix="/api/v1")
    e.who = "areen"
    app.dependency_overrides[owner_dep] = lambda: e.who
    app.dependency_overrides[org_dep] = lambda: ""
    e.client = TestClient(app)
    return e


def _tag(env, n, number, facts=None):
    import asyncio

    async def go():
        env.build(n, facts=facts or S.CAR_FACTS, files=S.CAR_FILES)
        got = await VS.propose(SID, name="Wing", build=n, number=number, bundle=["all"], key_numbers=["cells"])
        return await VS.make(SID, got["proposal"])
    return asyncio.run(go())


def test_an_empty_part_lists_nothing_with_a_200(env):
    r = env.client.get(f"/api/v1/parts/{SID}/versions")
    assert r.status_code == 200 and r.json() == {"versions": []}


def test_another_tenants_part_or_version_is_a_plain_404(env):
    v = _tag(env, 14, "1.0")
    r = env.client.get(f"/api/v1/parts/{OTHER}/versions")
    assert r.status_code == 404 and r.json() == {"detail": "This part was not found."}
    env.who = "someone-else"
    for path in (f"/versions/{v['id']}", f"/versions/{v['id']}/bundle", f"/versions/{v['id']}/diff"):
        r = env.client.get("/api/v1" + path)
        assert r.status_code == 404 and r.json()["detail"] == "That version is not there. It may have been deleted."
    assert env.client.delete(f"/api/v1/versions/{v['id']}").status_code == 404
    assert len(VS.store().versions) == 1 and VS.store().versions[v["id"]]["deleted_at"] is None


def test_list_get_diff_bundle_delete(env):
    a = _tag(env, 8, "1.1", facts={**S.CAR_FACTS, "base_size_mm": 5.0, "cells": 4_200_000})
    b = _tag(env, 14, "1.2")
    listed = env.client.get(f"/api/v1/parts/{SID}/versions").json()["versions"]
    assert [(v["number"], v["latest"]) for v in listed] == [("1.2", True), ("1.1", False)]
    assert env.client.get(f"/api/v1/versions/{b['id']}").json() == listed[0]
    d = env.client.get(f"/api/v1/versions/{b['id']}/diff", params={"from": a["id"]}).json()
    assert d["from"] == "1.1" and d["settings"] == [{"field": "base_size_mm", "old": 5.0, "new": 4.0}]
    assert env.client.get(f"/api/v1/versions/{b['id']}/diff").json() == d     # defaults to the one it follows
    first = env.client.get(f"/api/v1/versions/{a['id']}/diff")
    assert first.status_code == 404 and "first of its name" in first.json()["detail"]
    one = env.client.get(f"/api/v1/versions/{b['id']}/bundle").json()
    two = env.client.get(f"/api/v1/versions/{b['id']}/bundle").json()
    assert one["url"] != two["url"] and one["bytes"] == b["bundle"]["bytes"]
    assert env.client.delete(f"/api/v1/versions/{b['id']}").json() == {"ok": True}
    assert env.client.get(f"/api/v1/versions/{b['id']}").status_code == 404
    assert [v["id"] for v in env.client.get(f"/api/v1/parts/{SID}/versions").json()["versions"]] == [a["id"]]


def test_an_unknown_version_is_a_plain_404(env):
    r = env.client.get(f"/api/v1/versions/v_{uuid.uuid4().hex}")
    assert r.status_code == 404 and r.json()["detail"] == "That version is not there. It may have been deleted."
