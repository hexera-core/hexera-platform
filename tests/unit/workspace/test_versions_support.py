# Responsibility: Fakes for package 06's tests: an in-memory build ledger, study engine, object store and (until the
#   workspace seam lands) tool registry, wired into application/version_service and engineer/ws_tools/versions.
# Boundaries: test support only, no tests here. Loaded by path from each test_versions_*.py, so it works whether or not
#   tests/unit/workspace is a package. Public parts only: the bracket and the demo car's numbers are made up for tests.
from __future__ import annotations

import importlib
import io
import sys
import types
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from meshpipeline.application import version_service as VS
from meshpipeline.contracts.object_storage import ObjectNotFound, StoredObject

SID = "6a1f3c2e-0000-4000-8000-000000000001"
OTHER_SID = "6a1f3c2e-0000-4000-8000-000000000002"


class FakeObjects:
    """The object store in memory; a download link is signed afresh on every call."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.signed = 0

    def put(self, key: str, data: bytes) -> None:
        self.blobs[key] = data

    def upload_file(self, *, local_path: Path, object_key: str, content_type=None, metadata=None) -> StoredObject:
        data = Path(local_path).read_bytes()
        self.blobs[object_key] = data
        return StoredObject(object_key=object_key, size_bytes=len(data), content_type=content_type)

    def download_file(self, *, object_key: str, destination: Path) -> None:
        if object_key not in self.blobs:
            raise ObjectNotFound(object_key)
        Path(destination).write_bytes(self.blobs[object_key])

    def get_bytes(self, *, object_key: str) -> bytes:
        return self.blobs[object_key]

    def stat_object(self, *, object_key: str) -> StoredObject:
        if object_key not in self.blobs:
            raise ObjectNotFound(object_key)
        return StoredObject(object_key=object_key, size_bytes=len(self.blobs[object_key]))

    def create_download_url(self, *, object_key: str, expires_in, download_name=None) -> str:
        self.signed += 1
        return f"https://store.test/{object_key}?sig={self.signed}&ttl={int(expires_in.total_seconds())}"

    def exists(self, *, object_key: str) -> bool:
        return object_key in self.blobs

    def delete_object(self, *, object_key: str) -> None:
        self.blobs.pop(object_key, None)

    def unzip(self, key: str) -> dict[str, bytes]:
        with zipfile.ZipFile(io.BytesIO(self.blobs[key])) as z:
            return {n: z.read(n) for n in z.namelist()}


class FakeLedger:
    def __init__(self) -> None:
        self.builds: dict[tuple[str, int], dict] = {}
        self.labels: dict[tuple[str, int], str | None] = {}

    def add(self, sid: str, number: int, **fields: Any) -> dict:
        b = {"number": number, "id": f"b_{number:04d}", "job_id": f"00000000-0000-4000-8000-{number:012d}",
             "status": "passed", "engine": "hexcore", "facts": {}, "pictures": [], **fields}
        self.builds[(sid, number)] = b
        return b

    def get_build(self, session_id: str, number: int) -> dict | None:
        return self.builds.get((str(session_id), int(number)))

    def list_builds(self, session_id: str, *, study_id=None) -> list[dict]:
        return [b for (s, _n), b in sorted(self.builds.items()) if s == str(session_id)]

    def set_version(self, session_id: str, number: int, label: str | None) -> None:
        self.labels[(str(session_id), int(number))] = label


class FakeStudies:
    """The study engine's names (application/study_service), recording what was asked."""

    def __init__(self, ledger: FakeLedger) -> None:
        self.ledger = ledger
        self.studies: dict[str, dict] = {}
        self.rounds: dict[str, list[dict]] = {}
        self.next_build = 100

    def create_study(self, session_id, *, kind, name, aim, limits, vary, worker_mode, plan, budget_builds,
                     card_numbers):
        sid = f"st_{len(self.studies) + 1}"
        self.studies[sid] = {"id": sid, "session_id": str(session_id), "kind": kind, "name": name, "aim": aim,
                             "limits": limits, "vary": vary, "worker_mode": worker_mode, "plan": plan,
                             "budget": {"builds": budget_builds, "used": 0}, "card_numbers": card_numbers,
                             "status": "waiting_proceed", "best": None, "rounds": [],
                             "started_at": datetime.now(UTC).isoformat()}
        return dict(self.studies[sid])

    def start_round(self, study_id, *, why, briefs):
        st = self.studies[study_id]
        st["status"] = "running"
        workers = []
        for _b in briefs:
            self.next_build += 1
            workers.append({"build": self.next_build, "state": "waiting"})
        rnd = {"n": len(self.rounds.get(study_id, [])) + 1, "why": why, "workers": workers, "briefs": briefs}
        self.rounds.setdefault(study_id, []).append(rnd)
        st["budget"]["used"] += len(briefs)
        return {"n": rnd["n"], "why": why, "workers": workers}

    def get_study(self, study_id):
        st = dict(self.studies[study_id])
        st.pop("session_id")      # the contract's Study does not carry the part
        return st

    def study_record(self, study_id):
        return dict(self.studies[study_id])

    def round_results(self, study_id, round_n):
        rnd = self.rounds[study_id][round_n - 1]
        st = self.studies[study_id]
        return [self.ledger.get_build(st["session_id"], w["build"]) for w in rnd["workers"]]

    def end(self, study_id, *, best=None, status="ended"):
        self.studies[study_id].update(best=best, status=status)


def fake_registry() -> types.ModuleType:
    """The workspace seam's engineer/ws_registry, as far as package 06 uses it."""
    m = types.ModuleType("meshpipeline.engineer.ws_registry")
    m.tools_seen, m.prompts, m.hooks, m.cards = {}, [], {}, []

    def tool(spec, *, lists=("talk",), roles=("lead",)):
        def put(fn):
            m.tools_seen[spec["function"]["name"]] = {"spec": spec, "lists": lists, "roles": roles, "fn": fn}
            return fn
        return put

    def prompt(text, *, roles=("lead",)):
        m.prompts.append(text)

    def hook(name):
        def put(fn):
            m.hooks.setdefault(name, []).append(fn)
            return fn
        return put

    m.tool, m.prompt, m.hook = tool, prompt, hook
    m.emit_card = lambda sid, card: m.cards.append((sid, card))
    return m


def artifact(job_id: str, logical_key: str, storage_key: str, size: int, cls: str = "mesh") -> SimpleNamespace:
    return SimpleNamespace(job_id=job_id, artifact_type=cls, logical_key=logical_key, storage_key=storage_key,
                           size_bytes=size, checksum=None)


class Env(SimpleNamespace):
    """Everything a test needs: the fakes, the memory records, and a helper to add a delivered build with files."""

    def build(self, number: int, *, sid: str = SID, facts: dict | None = None, files: dict | None = None,
              **fields: Any) -> dict:
        b = self.ledger.add(sid, number, facts=dict(facts or {}), **fields)
        rows = []
        for logical, (cls, data) in (files or {}).items():
            key = f"jobs/{b['job_id']}/{logical}.bin"
            self.objects.put(key, data)
            rows.append(artifact(b["job_id"], logical, key, len(data), cls))
        self.records.artifacts[b["job_id"]] = rows
        return b


def install(monkeypatch) -> Env:
    ledger = FakeLedger()
    studies = FakeStudies(ledger)
    objects = FakeObjects()
    records = VS.MemoryStore(creator="Areen")
    monkeypatch.setattr(VS, "_store", records)
    monkeypatch.setattr(VS, "_ledger", lambda: ledger)
    monkeypatch.setattr(VS, "_studies", lambda: studies)
    monkeypatch.setattr(VS, "_objects", lambda: objects)
    return Env(ledger=ledger, studies=studies, objects=objects, records=records, cards=[])


def tools_module(monkeypatch, env: Env):
    """engineer/ws_tools/versions imported against the real registry when the seam has landed, else the fake; its
    cards are caught in env.cards either way."""
    try:
        reg = importlib.import_module("meshpipeline.engineer.ws_registry")
    except ImportError:
        reg = fake_registry()
        monkeypatch.setitem(sys.modules, "meshpipeline.engineer.ws_registry", reg)
        monkeypatch.delitem(sys.modules, "meshpipeline.engineer.ws_tools.versions", raising=False)
    env.cards = []
    monkeypatch.setattr(reg, "emit_card", lambda sid, card: env.cards.append((str(sid), card)))
    mod = importlib.import_module("meshpipeline.engineer.ws_tools.versions")
    if getattr(mod, "R", None) is not reg:
        mod = importlib.reload(mod)
    return mod


def session(sid: str = SID, *, context: dict | None = None, role: str = "lead") -> SimpleNamespace:
    return SimpleNamespace(session_id=sid, role=role, t={"context": context or {}, "mode": "talk"}, brief=None)


def contract():
    """contracts/workspace when the seam has landed, else None."""
    try:
        return importlib.import_module("meshpipeline.contracts.workspace")
    except ImportError:
        return None


CAR_FACTS = {"base_size_mm": 4.0, "growth": 1.2, "layers": 8, "first_layer_mm": 0.012, "cells": 3_400_000,
             "nodes": 3_610_000, "worst_shape": 0.23, "layer_cover_pct": 97.2, "y_plus_est_max": 0.9}
CAR_FILES = {"export_fluent": ("mesh", b"FLUENT-MESH" * 997), "mesh_bundle": ("mesh_bundle", b"\x1f\x8bCASE" * 503),
             "signoff_report": ("signoff_report", b"<html>report</html>")}
