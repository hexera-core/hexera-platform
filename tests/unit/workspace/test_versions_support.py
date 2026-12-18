# Responsibility: Package 06's test support on top of the seam's conftest (fake_ledger, fake_session): an in-memory
#   study engine and object store wired into application/version_service, and a helper that adds a delivered build
#   with stored files to the fake ledger.
# Boundaries: test support only, no tests here. Loaded by path from each test_versions_*.py. Public parts only: the
#   numbers are made up for tests.
from __future__ import annotations

import importlib
import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from meshpipeline.application import build_ledger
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

    def stat_object(self, *, object_key: str) -> StoredObject:
        if object_key not in self.blobs:
            raise ObjectNotFound(object_key)
        return StoredObject(object_key=object_key, size_bytes=len(self.blobs[object_key]))

    def create_download_url(self, *, object_key: str, expires_in, download_name=None) -> str:
        self.signed += 1
        return f"https://store.test/{object_key}?sig={self.signed}&ttl={int(expires_in.total_seconds())}"

    def delete_object(self, *, object_key: str) -> None:
        self.blobs.pop(object_key, None)

    def unzip(self, key: str) -> dict[str, bytes]:
        with zipfile.ZipFile(io.BytesIO(self.blobs[key])) as z:
            return {n: z.read(n) for n in z.namelist()}


class FakeStudies:
    """The study engine's names (application/study_service), recording what was asked; a round reserves its builds
    in the ledger as the real engine does."""

    def __init__(self) -> None:
        self.studies: dict[str, dict] = {}
        self.rounds: dict[str, list[dict]] = {}

    def create_study(self, session_id, *, kind, name, aim, limits, vary, worker_mode, plan, budget_builds,
                     card_numbers, user_cells=None, engine=None):
        sid = f"st_{len(self.studies) + 1}"
        self.studies[sid] = {"id": sid, "session_id": str(session_id), "kind": kind, "name": name, "aim": aim,
                             "limits": limits, "vary": vary, "worker_mode": worker_mode, "plan": plan,
                             "budget": {"builds": budget_builds, "used": 0}, "card_numbers": card_numbers,
                             "user_cells": user_cells, "engine": engine,
                             "status": "waiting_proceed", "best": None, "rounds": [],
                             "started_at": datetime.now(UTC).isoformat()}
        return dict(self.studies[sid])

    @staticmethod
    def engine_of(commands):
        """As study_service._engine_of: a worker's engine is its op: engine command, nothing else."""
        return next((str(c["engine"]) for c in commands if c.get("op") == "engine" and c.get("engine")), None)

    def start_round(self, study_id, *, why, briefs):
        st = self.studies[study_id]
        st["status"] = "running"
        workers = [{"build": build_ledger.reserve_build(st["session_id"], parent=b.get("parent"), study_id=study_id,
                                                        round=1, started_by="opus", worker_mode=b["mode"],
                                                        engine=self.engine_of(b["commands"])), "state": "waiting"}
                   for b in briefs]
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
        return [build_ledger.get_build(self.studies[study_id]["session_id"], w["build"]) for w in rnd["workers"]]

    def end(self, study_id, *, best=None, status="ended"):
        self.studies[study_id].update(best=best, status=status)


def artifact(job_id: str, logical_key: str, storage_key: str, size: int, cls: str = "mesh") -> SimpleNamespace:
    return SimpleNamespace(job_id=job_id, artifact_type=cls, logical_key=logical_key, storage_key=storage_key,
                           size_bytes=size, checksum=None)


class Env(SimpleNamespace):
    def build(self, number: int, *, sid: str = SID, facts: dict | None = None, files: dict | None = None,
              status: str = "passed", engine: str = "hexcore", pictures: list | None = None) -> Any:
        """Finish build #number on the fake ledger (reserving up to it first) with these facts and stored files."""
        led = self.ledger
        while led.top.get(sid, 0) < number:
            led.reserve_build(sid, parent=None, study_id=None, round=None, started_by="opus", worker_mode=None,
                              engine=engine)
        job = f"00000000-0000-4000-8000-{number:012d}"
        led.attach_job(sid, number, job)
        led.finish_build(sid, number, status=status, engine=engine, facts=dict(facts or {}),
                         pictures=list(pictures or []))
        rows = []
        for logical, (cls, data) in (files or {}).items():
            key = f"jobs/{job}/{logical}.bin"
            self.objects.put(key, data)
            rows.append(artifact(job, logical, key, len(data), cls))
        self.records.artifacts[job] = rows
        return build_ledger.get_build(sid, number)

    def label(self, number: int, sid: str = SID) -> str | None:
        return build_ledger.get_build(sid, number).version


def install(monkeypatch, ledger) -> Env:
    studies = FakeStudies()
    objects = FakeObjects()
    records = VS.MemoryStore(creator="Areen")
    monkeypatch.setattr(VS, "_store", records)
    monkeypatch.setattr(VS, "_studies", lambda: studies)
    monkeypatch.setattr(VS, "_objects", lambda: objects)
    return Env(ledger=ledger, studies=studies, objects=objects, records=records, cards=[])


def tools_module(monkeypatch, env: Env):
    """engineer/ws_tools/versions on the real registry; its cards are caught in env.cards."""
    from meshpipeline.engineer import ws_registry as reg
    monkeypatch.setattr(reg, "emit_card", lambda sid, card: env.cards.append((str(sid), card)))
    # A seam test's registry reset can leave the cached module imported but unregistered, so each test gets its own
    # copy of the registry (undone after it) with this module freshly registered in it.
    name = "meshpipeline.engineer.ws_tools.versions"
    monkeypatch.setattr(reg, "_tools", {k: v for k, v in reg._tools.items() if v.module != name})
    monkeypatch.setattr(reg, "_prompts", [p for p in reg._prompts if p[0] != name])
    monkeypatch.setattr(reg, "_hooks", {k: [h for h in v if getattr(h[2], "__module__", "") != name]
                                        for k, v in reg._hooks.items()})
    module = importlib.import_module(name)
    return importlib.reload(module)


def turn(context: dict | None = None) -> dict:
    """A talk turn's record as the session keeps it: what the user had open is t["context"]."""
    return {"mode": "talk", "running": False, "phase": "talk", "context": dict(context or {})}


def contract():
    return importlib.import_module("meshpipeline.contracts.workspace")


CAR_FACTS = {"base_size_mm": 4.0, "growth": 1.2, "layers": 8, "first_layer_mm": 0.012, "cells": 3_400_000,
             "nodes": 3_610_000, "worst_shape": 0.23, "layer_cover_pct": 97.2, "y_plus_est_max": 0.9}
CAR_FILES = {"export_fluent": ("mesh", b"FLUENT-MESH" * 997), "mesh_bundle": ("mesh_bundle", b"\x1f\x8bCASE" * 503),
             "signoff_report": ("signoff_report", b"<html>report</html>")}
