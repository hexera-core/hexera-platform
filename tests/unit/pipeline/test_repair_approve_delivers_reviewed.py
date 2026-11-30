# Responsibility: Lock that answering a CRS v5 change review NEVER repairs again: approving delivers the very repair
#                 the person reviewed (byte for byte, with the same result), keeping the original keeps it, and a
#                 held repair that is gone ends the run saying so plainly instead of repairing again.
# Boundaries: the repair node, the held store (in the unit tier's in-memory object store), the terminal path's
#             repaired-CAD delivery and the review route; the repair engine itself is stood in for.
"""On slug runs of 0057_00578564 (repair-only), the run parked for review with "4 of 4 fixed, 0.921 mm". Approving it
dispatched a re-run that repaired the part from scratch; the repair is not deterministic, and the delivered result was
"2 of 4 fixed, 0.0057 mm" - not what the person approved. The parked repair is now held in the job's object store and
the answered run restores it (application/repair_held.py)."""
from __future__ import annotations

import asyncio
import hashlib
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from tests._geometry_support import geometry_state

import meshpipeline.settings.cad_repair as rcfg
from meshpipeline.application import repair_held
from meshpipeline.application import repair_review_park as park
from meshpipeline.cad.repair.conservative import RESULT_V5_KEY
from meshpipeline.cad.repair.contracts import RepairMeasurement, RepairReport, RepairStatus
from meshpipeline.contracts.object_storage import get_object_store
from meshpipeline.persistence.models import JobStatus
from meshpipeline.pipeline import repair_result as RR
from meshpipeline.pipeline.repair_attempt import node_repair_attempt

JOB = "abcdef12-0000-4000-8000-0000000000aa"

#: What the parked run found: every problem fixed by a broader repair that moved the part 0.921 mm.
PARKED = {"engine": "v5", "choice": "standalone", "outcome": "repaired", "allowed_change_mm": 0.1,
          "max_change_mm": 0.921, "needs_review": True, "auto_accepted": False, "meshers_passing": 4,
          "meshers_total": 4, "volume_ratio": 1.0, "size_ratio": 1.0, "flags": [], "seconds": 3.0,
          "spend_usd": 0.0,
          "problems": [{"id": f"p{n}", "type": "close_faces", "status": "fixed", "change_mm": None}
                       for n in range(1, 5)]}
#: What a second repair of the same part found - the result the person did NOT approve.
SECOND = {**PARKED, "outcome": "partly_repaired", "max_change_mm": 0.0057,
          "problems": [{**p, "status": "fixed" if n < 2 else "unchanged"}
                       for n, p in enumerate(PARKED["problems"])]}


def _report(contract: dict) -> RepairReport:
    return RepairReport(defects=(), operations=({"name": "v5_repair", "status": "kept", "targets": ["p1"]},),
                        summary="repaired", measurements=(RepairMeasurement("engine", "v5"),
                                                          RepairMeasurement("resolved", True)),
                        diagnostics={"engine": "v5", RESULT_V5_KEY: contract})


def _state(tmp_path: Path, directives=()) -> dict:
    report = {"report": {"summary": "inspected", "defects": [{"code": "wire_gap", "severity": "error"}],
                         "entities": [{"code": "wire_gap", "severity": "error", "entity": "edge:8",
                                       "region": "unknown", "message": "a gap", "measurements": {},
                                       "location": {"centroid": [1.0, 2.0, 3.0]}}]}}
    return {"job_id": JOB, "engine": "snappy", "geometry": geometry_state(tmp_path), "session_id": "s-1",
            "repair_status": RepairStatus.repairable.value, "repair_report": report,
            "repair_goal": {"goal": "standalone"}, "repair_directives": list(directives)}


@pytest.fixture(autouse=True)
def _repair_on(monkeypatch):
    monkeypatch.setattr(rcfg, "CAD_REPAIR_ENABLED", True)
    monkeypatch.setattr(rcfg, "CAD_REPAIR_AUTONOMOUS", True)
    monkeypatch.setattr(rcfg, "CAD_REPAIR_ENGINE", "v5")
    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", True)
    monkeypatch.setattr("meshpipeline.pipeline.repair_promote.stages_for",
                        lambda geometry, engine="", budget_s=None: (True, ""))

    async def quiet(*a, **k):
        return None

    monkeypatch.setattr("meshpipeline.pipeline.repair_words.asay", quiet)
    monkeypatch.setattr("meshpipeline.pipeline.repair_receipt.apublish", quiet)
    monkeypatch.setattr("meshpipeline.pipeline.repair_progress.apublish", quiet)


def _repairs(monkeypatch, contract: dict, marker: bytes) -> list:
    calls: list = []

    def repair(source, destination, **kw):
        calls.append(destination)
        destination.write_bytes(source.read_bytes() + marker)
        return _report(contract)

    monkeypatch.setattr("meshpipeline.cad.repair.conservative.repair_step_file", repair)
    return calls


def _park_and_hold(tmp_path, monkeypatch) -> tuple[dict, dict, bytes]:
    """The parked run: it repairs, waits for review, and the terminal path holds the repair with the park.
    Returns (the park's change-review item, as the database would hold it, the held reference, the held bytes)."""
    _repairs(monkeypatch, PARKED, b"\n/* the reviewed repair */\n")
    state = _state(tmp_path)
    out = asyncio.run(node_repair_attempt(state))
    assert out.get("repair_review_wait") is True
    final = {**state, **out}
    held_bytes = Path(out["repair_attempt"]["held_path"]).read_bytes()
    ref = asyncio.run(repair_held.store(job_id=JOB, state=final))
    assert ref is not None
    plan = park.with_held(park.plan_review(final, status=JobStatus.failed), ref)
    assert plan is not None and plan.park
    (item,) = plan.items
    assert item["proposal"]["candidate"] == ref
    # THE RE-RUN'S WORKSPACE IS NEW: nothing the parked worker wrote is on disk any more
    Path(out["repair_attempt"]["held_path"]).unlink()
    Path(out["repair_attempt"]["held_report_path"]).unlink()
    return item, ref, held_bytes


def _answered(item: dict, state: str):
    """The directives the review route sends for the change answered `state` (api/v1/repair_review.run_review)."""
    from meshpipeline.api.v1 import repair_review as route
    row = SimpleNamespace(id=uuid.UUID(int=7), state=state, proposal=item["proposal"], decision=None,
                          fingerprint=item["fingerprint"], defect_code=item["defect_code"],
                          origin=item["origin"])
    if state == "accepted":
        return route._engineer_directives(row, [row])
    return [{"op": RR.LEAVE_OP, "targets": [row.fingerprint], "item_id": str(row.id), "source": "engineer",
             "candidate": item["proposal"]["candidate"]}]


def _never_repairs(monkeypatch) -> None:
    def refuse(*a, **k):
        raise AssertionError("an answered review must never repair the part again")
    monkeypatch.setattr("meshpipeline.cad.repair.conservative.repair_step_file", refuse)


# --------------------------------------------------------------------------------------------- approve

def test_approval_delivers_the_reviewed_repair_byte_for_byte_and_never_repairs_again(tmp_path, monkeypatch):
    item, ref, held_bytes = _park_and_hold(tmp_path, monkeypatch)
    _never_repairs(monkeypatch)
    directives = _answered(item, "accepted")
    assert RR.review_answer(directives) == RR.APPROVED and RR.held_candidate(directives) == ref

    state = _state(tmp_path, directives)
    out = asyncio.run(node_repair_attempt(state))
    record = out["repair_attempt"]
    assert record["attempted"] is True and not out.get("repair_review_wait")
    decision = record["result"]
    assert decision["applied"] and decision["accepted_by_person"] and not decision["waiting_for_review"]
    # THE SAME RESULT the review showed: same problems fixed, same largest change
    assert decision["engine_result"] == PARKED and record[RESULT_V5_KEY] == PARKED
    section = RR.section({**state, **out}, choice="standalone")
    assert section["counts"]["fixed"] == 4 and section["max_change_mm"] == 0.921 and section["applied"]
    # THE SAME BYTES: what the ending hands back is the held part
    assert Path(record["repaired_path"]).read_bytes() == held_bytes
    assert record["restored_from"] == ref

    # ...and what the terminal path uploads as the job's repaired CAD is byte-identical to the held object
    from meshpipeline.pipeline.repair_deliver import node_repair_deliver
    delivery = asyncio.run(node_repair_deliver({**state, **out}))["repair_delivery"]
    assert delivery["path"] == record["repaired_path"]
    stored = _deliver_repaired(monkeypatch, delivery["path"])
    assert stored == get_object_store().get_bytes(object_key=ref["step_key"]) == held_bytes
    assert hashlib.sha256(stored).hexdigest() == ref["step_sha256"]


def _deliver_repaired(monkeypatch, path: str) -> bytes:
    from contextlib import asynccontextmanager

    from meshpipeline.application import repair_report_delivery as rrd
    from meshpipeline.persistence.repositories import artifact_repository as ar

    seen: dict = {}

    class _Repo:
        async def deliver_artifact(self, db, **kw):
            seen.update(kw)
            return ar.DeliveryOutcome.created

    monkeypatch.setattr(ar, "ArtifactRepository", _Repo)

    class _Db:
        async def commit(self):
            return None

    @asynccontextmanager
    async def session():
        yield _Db()

    outcome = asyncio.run(rrd.deliver_repaired_cad(session, job_id=JOB, local_path=path, suffix=".step"))
    assert outcome == ar.DeliveryOutcome.created.value
    return get_object_store().get_bytes(object_key=seen["storage_key"])


def test_a_second_repair_would_have_delivered_something_else(tmp_path, monkeypatch):
    """The bug, kept honest: the stand-in engine really does answer differently the second time, so the test
    above passes only because nothing repairs again."""
    _park_and_hold(tmp_path, monkeypatch)
    calls = _repairs(monkeypatch, SECOND, b"\n/* another repair */\n")
    out = asyncio.run(node_repair_attempt(_state(tmp_path)))
    assert calls and out["repair_attempt"]["result"]["engine_result"]["max_change_mm"] == 0.0057


# ---------------------------------------------------------------------------------------------- reject

def test_keeping_the_original_keeps_it_and_never_repairs_again(tmp_path, monkeypatch):
    item, _ref, _held = _park_and_hold(tmp_path, monkeypatch)
    _never_repairs(monkeypatch)
    state = _state(tmp_path, _answered(item, "left"))
    original = Path(state["geometry"]["local_path"]).read_bytes()
    out = asyncio.run(node_repair_attempt(state))
    record = out["repair_attempt"]
    assert record["attempted"] is False and record["outcome"] == "needs_review"
    assert record["result"]["applied"] is False and record["result"]["declined_by_person"] is True
    assert "repaired_path" not in record and "geometry" not in out and "repair_lineage" not in out
    assert not out.get("repair_review_wait") and out.get("repair_review_candidates", []) == []
    assert Path(state["geometry"]["local_path"]).read_bytes() == original
    from meshpipeline.application.final_result import render_standalone
    section = RR.section({**state, **out}, choice="standalone")
    assert "You kept your original CAD" in render_standalone(section)
    # what the review found is still what the section reports
    assert section["max_change_mm"] == 0.921


def test_keeping_the_original_needs_nothing_from_the_store(tmp_path, monkeypatch):
    item, ref, _held = _park_and_hold(tmp_path, monkeypatch)
    _never_repairs(monkeypatch)
    get_object_store().delete_object(object_key=ref["record_key"])
    out = asyncio.run(node_repair_attempt(_state(tmp_path, _answered(item, "left"))))
    record = out["repair_attempt"]
    assert record["outcome"] == "needs_review" and record["result"]["declined_by_person"] is True
    from meshpipeline.pipeline.graph import route_after_repair_attempt
    assert route_after_repair_attempt({**_state(tmp_path), **out}) != "__end__"


# ------------------------------------------------------------------------------------------- held lost

@pytest.mark.parametrize("gone", ["step_key", "record_key"])
def test_an_approved_repair_that_is_gone_ends_the_run_plainly_and_never_repairs(tmp_path, monkeypatch, gone):
    item, ref, _held = _park_and_hold(tmp_path, monkeypatch)
    _never_repairs(monkeypatch)
    get_object_store().delete_object(object_key=ref[gone])
    state = _state(tmp_path, _answered(item, "accepted"))
    out = asyncio.run(node_repair_attempt(state))
    record = out["repair_attempt"]
    assert record["outcome"] == RR.CANDIDATE_LOST and record["attempted"] is False
    assert "repaired_path" not in record and "geometry" not in out
    from meshpipeline.pipeline.graph import route_after_repair_attempt
    assert route_after_repair_attempt({**state, **out}) == "__end__"
    section = RR.section({**state, **out}, choice="standalone")
    assert section["candidate_lost"] is True

    from meshpipeline.application import final_result as fr
    closing = fr.render_message(fr.with_repair(fr.build_final_result(
        job_id=JOB, owner_id="o", status=fr.TerminalStatus.failed, engine="", purpose="", dimensionality="",
        requested_mesh_fidelity="", effective_mesh_fidelity="", mesh_fidelity_source="", fidelity_policy_version="",
        approved_snapshot_id="", executor_success=False, reviewer_verdict="", failed_gate="", api_failure="",
        attempts=0, attempts_max=1, attempts_made=0, required_ready=False, delivered_types=[],
        optional_warnings=[]), section))
    assert closing == repair_held.LOST_TEXT
    assert "Run the repair again" in closing and "Download" not in closing
    from meshpipeline.contracts.repair_plain import leaks
    assert not leaks(closing)


def test_held_bytes_that_changed_are_refused(tmp_path, monkeypatch):
    item, ref, _held = _park_and_hold(tmp_path, monkeypatch)
    _never_repairs(monkeypatch)
    store = get_object_store()
    tampered = tmp_path / "other.step"
    tampered.write_bytes(b"not the reviewed part")
    store.upload_file(local_path=tampered, object_key=ref["step_key"])
    out = asyncio.run(node_repair_attempt(_state(tmp_path, _answered(item, "accepted"))))
    assert out["repair_attempt"]["outcome"] == RR.CANDIDATE_LOST


def test_a_run_that_answers_no_review_still_repairs(tmp_path, monkeypatch):
    calls = _repairs(monkeypatch, {**PARKED, "needs_review": False, "max_change_mm": 0.01}, b"\n")
    assert RR.review_answer([{"op": "fill_planar_hole", "targets": ["e1"]}]) is None
    asyncio.run(node_repair_attempt(_state(tmp_path)))
    assert calls


def test_a_bypass_run_never_holds_anything(tmp_path, monkeypatch):
    _repairs(monkeypatch, PARKED, b"\n")
    state = {**_state(tmp_path), "repair_goal": {"goal": "standalone", "auto_accept_repairs": True}}
    out = asyncio.run(node_repair_attempt(state))
    assert not out.get("repair_review_wait") and "held_path" not in out["repair_attempt"]
    assert out["repair_attempt"]["result"]["auto_accepted"] is True
    assert asyncio.run(repair_held.store(job_id=JOB, state={**state, **out})) is None


# ------------------------------------------------------------------------------- a store that blips

class _Flaky:
    """The unit tier's store, failing its first `fails` reads the way an unreachable provider does."""

    def __init__(self, inner, fails: int):
        self.inner, self.fails, self.reads = inner, fails, 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def _blip(self):
        from meshpipeline.contracts.object_storage import StorageError
        self.reads += 1
        if self.reads <= self.fails:
            raise StorageError("the provider did not answer")

    def get_bytes(self, *, object_key):
        self._blip()
        return self.inner.get_bytes(object_key=object_key)

    def download_file(self, *, object_key, destination):
        self._blip()
        return self.inner.download_file(object_key=object_key, destination=destination)


def _flaky(monkeypatch, fails: int) -> _Flaky:
    from meshpipeline.contracts import object_storage
    store = _Flaky(get_object_store(), fails)
    object_storage.set_object_store(store)
    monkeypatch.setattr(repair_held, "READ_BACKOFF_S", (0.0,))
    return store


def test_a_brief_store_outage_still_delivers_the_approved_repair(tmp_path, monkeypatch):
    item, ref, held_bytes = _park_and_hold(tmp_path, monkeypatch)
    _never_repairs(monkeypatch)
    store = _flaky(monkeypatch, fails=repair_held.READ_TRIES - 1)
    out = asyncio.run(node_repair_attempt(_state(tmp_path, _answered(item, "accepted"))))
    record = out["repair_attempt"]
    assert record["attempted"] is True and record["result"]["accepted_by_person"]
    assert Path(record["repaired_path"]).read_bytes() == held_bytes
    assert store.reads > repair_held.READ_TRIES - 1


def test_a_store_that_stays_down_is_said_as_ours_never_as_a_lost_part(tmp_path, monkeypatch):
    item, _ref, _held = _park_and_hold(tmp_path, monkeypatch)
    _never_repairs(monkeypatch)
    store = _flaky(monkeypatch, fails=10_000)
    state = _state(tmp_path, _answered(item, "accepted"))
    out = asyncio.run(node_repair_attempt(state))
    assert out["repair_attempt"]["outcome"] == RR.CANDIDATE_LOST
    assert store.reads == repair_held.READ_TRIES
    section = RR.section({**state, **out}, choice="standalone")
    assert section["candidate_lost"] and section["candidate_unreachable"]
    from meshpipeline.application import final_result as fr
    closing = fr.render_message(fr.with_repair(fr.build_final_result(
        job_id=JOB, owner_id="o", status=fr.TerminalStatus.failed, engine="", purpose="", dimensionality="",
        requested_mesh_fidelity="", effective_mesh_fidelity="", mesh_fidelity_source="", fidelity_policy_version="",
        approved_snapshot_id="", executor_success=False, reviewer_verdict="", failed_gate="", api_failure="",
        attempts=0, attempts_max=1, attempts_made=0, required_ready=False, delivered_types=[],
        optional_warnings=[]), section))
    assert closing == repair_held.UNREACHABLE_TEXT and "no longer stored" not in closing


def test_a_missing_object_is_not_retried(tmp_path, monkeypatch):
    item, ref, _held = _park_and_hold(tmp_path, monkeypatch)
    get_object_store().delete_object(object_key=ref["record_key"])
    slept: list = []
    from meshpipeline.contracts.object_storage import ObjectNotFound

    def gone():
        raise ObjectNotFound("gone")

    with pytest.raises(repair_held.HeldRepairLost) as caught:
        repair_held._read(gone, "record", sleep=slept.append)
    assert not isinstance(caught.value, repair_held.HeldRepairUnreachable) and slept == []


# ------------------------------------------------------------------------------------ account erasure

def test_account_erasure_deletes_a_held_repair_by_its_job_even_without_a_park(tmp_path, monkeypatch):
    """The held objects have no artifact row, so erasure derives them from the job id and its execution generation
    - also when the park that named them never committed, and for a generation a takeover replaced."""
    from datetime import UTC, datetime

    from sqlalchemy.sql import Select

    from meshpipeline.application import privacy_service as ps
    from meshpipeline.artifact_keys import held_keys
    from meshpipeline.persistence.models import SimulationJob

    _repairs(monkeypatch, PARKED, b"\n")
    state = _state(tmp_path)
    out = asyncio.run(node_repair_attempt(state))
    old = asyncio.run(repair_held.store(job_id=JOB, state={**state, **out}, generation=0))
    ref = asyncio.run(repair_held.store(job_id=JOB, state={**state, **out}, generation=1))
    assert old is not None and ref is not None and old["step_key"] != ref["step_key"]
    store = get_object_store()
    assert all(store.exists(object_key=k) for k in held_keys(JOB, 1))

    class _Rows:
        def __init__(self, rows):
            self.rows = rows

        def scalars(self):
            return iter(self.rows)

        def all(self):
            return list(self.rows)

    class _Db:
        async def execute(self, stmt):
            cols = stmt.column_descriptions if isinstance(stmt, Select) else []
            if [c.get("name") for c in cols] == ["id", "execution_generation"] \
                    and cols[0].get("entity") is SimulationJob:
                return _Rows([(uuid.UUID(JOB), 1)])
            return _Rows([])

        async def delete(self, row):
            return None

        async def flush(self):
            return None

    asyncio.run(ps._erase_bytes(_Db(), store, uuid.uuid4(), datetime.now(UTC)))
    assert not any(store.exists(object_key=k) for k in held_keys(JOB, 1))


def test_a_replaced_generation_never_overwrites_the_parked_repair(tmp_path, monkeypatch):
    """A worker whose lease was taken over writes under its own generation's keys: the repair the current
    generation parked is still the one approval delivers."""
    item, ref, held_bytes = _park_and_hold(tmp_path, monkeypatch)
    stale = tmp_path / "stale-repaired.step"
    stale.write_bytes(b"a replaced worker's repair")
    report = repair_held.report_path_for(stale)
    report.write_text("{}")
    asyncio.run(repair_held.store(job_id=JOB, generation=7, state={
        "repair_attempt": {"held_path": str(stale), "held_report_path": str(report)}}))
    assert get_object_store().get_bytes(object_key=ref["step_key"]) == held_bytes


@pytest.mark.parametrize("inspection", ["abstained", "missing"])
def test_an_inspection_that_fails_on_the_answered_run_never_discards_the_approved_repair(
        tmp_path, monkeypatch, inspection):
    """The answered run inspects the upload again; an inspection that times out (triage abstains) or left no
    report must not stop it delivering the repair the person approved."""
    item, _ref, held_bytes = _park_and_hold(tmp_path, monkeypatch)
    _never_repairs(monkeypatch)
    state = _state(tmp_path, _answered(item, "accepted"))
    if inspection == "missing":
        state["repair_report"] = {}
    else:
        state["repair_status"] = "inconclusive"
        from meshpipeline.cad.repair.triage import ROUTE_CONSERVATIVE_REPAIR, recommend
        advice = recommend(repair_status="inconclusive", report=state["repair_report"], target_engine="snappy")
        assert advice.route != ROUTE_CONSERVATIVE_REPAIR, "the stand-in inspection must make triage decline"
    out = asyncio.run(node_repair_attempt(state))
    record = out["repair_attempt"]
    assert record["attempted"] is True and record["result"]["accepted_by_person"], record.get("reason")
    assert Path(record["repaired_path"]).read_bytes() == held_bytes
