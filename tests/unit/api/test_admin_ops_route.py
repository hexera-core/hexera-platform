# Responsibility: Verify the launch admin surface is cross-tenant, guarded, and append-only where
# it mutates billing facts.
from __future__ import annotations

import contextlib
import uuid
from datetime import UTC, datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient

import meshpipeline.settings.policy as polcfg
from meshpipeline.api.v1 import admin_ops

ADMIN_KEY = "admin-secret-value"
HEADERS = {"X-Admin-Key": ADMIN_KEY}


class _Row:
    def __init__(self, **fields):
        for key, value in fields.items():
            setattr(self, key, value)


class _OrgRepo:
    def __init__(self):
        self.seen_limits = []
        self.manual_plans = []
        self.organization = _Row(
            id=uuid.uuid4(),
            name="Acme",
            slug="acme",
            plan="team",
            stripe_subscription_id="",
            subscription_status="active",
            stripe_customer_id="cus_1",
            current_period_end=None,
            created_at=datetime(2026, 9, 1, tzinfo=UTC),
        )
        self.rows = [(self.organization, 2500)]

    async def list_with_billing(self, db, *, limit=100):
        self.seen_limits.append(limit)
        return self.rows[:limit]

    async def get_by_id(self, db, organization_id):
        return self.organization if organization_id == self.organization.id else None

    async def set_manual_plan(self, db, *, organization_id, plan):
        self.manual_plans.append({"organization_id": organization_id, "plan": plan})


class _JobRepo:
    def __init__(self, organization_id: uuid.UUID):
        self.job = _Row(
            id=uuid.uuid4(),
            owner_id="owner@example.com",
            organization_id=organization_id,
            status="running",
            created_at=datetime(2026, 9, 26, 10, 0, tzinfo=UTC),
            updated_at=datetime(2026, 9, 26, 10, 5, tzinfo=UTC),
            started_at=datetime(2026, 9, 26, 10, 1, tzinfo=UTC),
            ended_at=None,
            current_attempt=2,
            failed_reason=None,
            pipeline_backend="deferred",
            pipeline_dispatch_state="submitted",
            pipeline_execution_id="exec-1",
            pipeline_submitted_at=datetime(2026, 9, 26, 10, 0, tzinfo=UTC),
            pipeline_launch_error=None,
            lease_heartbeat_at=datetime(2026, 9, 26, 10, 4, tzinfo=UTC),
        )

    async def list_recent_admin(self, db, *, limit=50, organization_id=None):
        if organization_id and organization_id != self.job.organization_id:
            return []
        return [(self.job, "duct flow", "Acme")]

    async def stats_by_organization(self, db, *, organization_id=None):
        if organization_id is not None and organization_id != self.job.organization_id:
            return {}
        return {
            self.job.organization_id: {
                "active_runs": 1,
                "last_run_at": self.job.created_at.isoformat(),
                "run_count": 1,
            }
        }


class _LedgerRepo:
    def __init__(self):
        self.charges = {}
        self.entries = []

    async def list_for_org(self, db, *, organization_id, limit=25, before=None):
        return self.entries

    async def charges_by_job_id(self, db, *, organization_id, job_ids):
        return {job_id: self.charges[job_id] for job_id in job_ids if job_id in self.charges}

    async def usage_by_period_for_org(self, db, *, organization_id, months=6):
        return [{
            "entries": 3,
            "granted": 1000,
            "period": "2026-09-01T00:00:00+00:00",
            "spent": 420,
        }]


class _Members:
    async def list_members(self, db, *, organization_id):
        return [(_Row(email="owner@example.com", name="Owner"), "owner")]


def _client(monkeypatch, orgs: _OrgRepo, jobs: _JobRepo, ledger: _LedgerRepo):
    @contextlib.asynccontextmanager
    async def _no_db():
        yield object()

    monkeypatch.setattr(admin_ops, "get_db", _no_db)
    monkeypatch.setattr(admin_ops, "organization_repo", lambda: orgs)
    monkeypatch.setattr(admin_ops, "job_repo", lambda: jobs)
    monkeypatch.setattr(admin_ops, "ledger_repo", lambda: ledger)
    monkeypatch.setattr(admin_ops, "membership_repo", lambda: _Members())
    monkeypatch.setattr(admin_ops.credit_service, "balance", _balance)
    monkeypatch.setattr(polcfg, "ADMIN_API_KEY", ADMIN_KEY)
    app = FastAPI()
    app.include_router(admin_ops.router, prefix="/api/v1/admin/ops")
    return TestClient(app, raise_server_exceptions=False)


async def _balance(db, *, organization_id):
    return 2500


def test_activity_lists_recent_runs_across_tenants(monkeypatch):
    orgs = _OrgRepo()
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    body = client.get("/api/v1/admin/ops/activity", headers=HEADERS).json()

    assert body["runs"][0]["organization_name"] == "Acme"
    assert body["runs"][0]["task_label"] == "duct flow"
    assert body["runs"][0]["pipeline_dispatch_state"] == "submitted"


def test_customers_list_contains_operator_summary(monkeypatch):
    orgs = _OrgRepo()
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    body = client.get("/api/v1/admin/ops/organizations", headers=HEADERS).json()

    row = body["organizations"][0]
    assert row["balance"] == 2500
    assert row["run_count"] == 1
    assert row["active_runs"] == 1


def test_customers_list_can_request_every_organization(monkeypatch):
    orgs = _OrgRepo()
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    res = client.get("/api/v1/admin/ops/organizations?limit=0", headers=HEADERS)

    assert res.status_code == 200
    assert orgs.seen_limits == [None]


def test_org_detail_includes_members_ledger_and_recent_runs(monkeypatch):
    orgs = _OrgRepo()
    jobs = _JobRepo(orgs.organization.id)
    jobs.job.status = "succeeded"
    jobs.job.ended_at = datetime(2026, 9, 26, 10, 7, tzinfo=UTC)
    ledger = _LedgerRepo()
    ledger.charges[jobs.job.id] = 1234
    trace_event = _Row(
        attempt=2,
        created_at=datetime(2026, 9, 26, 10, 3, tzinfo=UTC),
        execution_generation=1,
        job_id=jobs.job.id,
        kind="event",
        name="builder_attempt",
        payload={"engine": "snappy"},
        record_type="span_event",
        seq=7,
    )

    async def _traces(db, organization_id, *, limit=50):
        return [trace_event]

    monkeypatch.setattr(admin_ops, "_trace_rows", _traces)
    client = _client(monkeypatch, orgs, jobs, ledger)

    body = client.get(f"/api/v1/admin/ops/organizations/{orgs.organization.id}", headers=HEADERS).json()

    assert body["organization"]["name"] == "Acme"
    assert body["members"][0]["email"] == "owner@example.com"
    assert body["recent_runs"][0]["status"] == "succeeded"
    assert body["recent_runs"][0]["duration_seconds"] == 360
    assert body["recent_runs"][0]["charged_credits"] == 1234
    assert body["usage_periods"][0]["spent"] == 420
    assert body["traces"][0]["name"] == "builder_attempt"
    assert body["traces"][0]["payload"] == {"engine": "snappy"}


def test_credit_grant_appends_a_positive_ledger_entry(monkeypatch):
    orgs = _OrgRepo()
    grants = []

    operation_id = uuid.uuid4()

    async def _grant(db, *, organization_id, amount, reason="", entry_id=None):
        grants.append({
            "amount": amount,
            "entry_id": entry_id,
            "organization_id": organization_id,
            "reason": reason,
        })

    monkeypatch.setattr(admin_ops.credit_service, "grant", _grant)
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    res = client.post(
        f"/api/v1/admin/ops/organizations/{orgs.organization.id}/credit-grants",
        headers=HEADERS,
        json={"amount": 1500, "operation_id": str(operation_id), "reason": "launch goodwill"},
    )

    assert res.status_code == 200
    assert grants == [{
        "amount": 1500,
        "entry_id": operation_id,
        "organization_id": orgs.organization.id,
        "reason": "launch goodwill",
    }]


def test_credit_grant_requires_an_operation_id(monkeypatch):
    orgs = _OrgRepo()
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    res = client.post(
        f"/api/v1/admin/ops/organizations/{orgs.organization.id}/credit-grants",
        headers=HEADERS,
        json={"amount": 1500, "reason": "launch goodwill"},
    )

    assert res.status_code == 422


def test_credit_grant_rejects_negative_amount(monkeypatch):
    orgs = _OrgRepo()
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    res = client.post(
        f"/api/v1/admin/ops/organizations/{orgs.organization.id}/credit-grants",
        headers=HEADERS,
        json={"amount": -1, "operation_id": str(uuid.uuid4()), "reason": "not a grant"},
    )

    assert res.status_code == 422


def test_credit_grant_rejects_blank_reason(monkeypatch):
    orgs = _OrgRepo()
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    res = client.post(
        f"/api/v1/admin/ops/organizations/{orgs.organization.id}/credit-grants",
        headers=HEADERS,
        json={"amount": 1, "operation_id": str(uuid.uuid4()), "reason": "   "},
    )

    assert res.status_code == 422


def test_manual_plan_sets_operator_managed_enterprise_tier(monkeypatch):
    orgs = _OrgRepo()
    orgs.organization.subscription_status = ""
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    res = client.post(
        f"/api/v1/admin/ops/organizations/{orgs.organization.id}/manual-plan",
        headers=HEADERS,
        json={"plan": "enterprise"},
    )

    assert res.status_code == 200
    assert orgs.manual_plans == [{
        "organization_id": orgs.organization.id,
        "plan": "enterprise",
    }]
    assert res.json()["organization"]["plan"] == "enterprise"
    assert res.json()["organization"]["status"] == ""


def test_manual_plan_rejects_live_provider_subscriptions(monkeypatch):
    orgs = _OrgRepo()
    orgs.organization.stripe_subscription_id = "sub_live"
    orgs.organization.subscription_status = "active"
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    res = client.post(
        f"/api/v1/admin/ops/organizations/{orgs.organization.id}/manual-plan",
        headers=HEADERS,
        json={"plan": "enterprise"},
    )

    assert res.status_code == 409
    assert orgs.manual_plans == []


def test_manual_plan_rejects_unknown_tier(monkeypatch):
    orgs = _OrgRepo()
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    res = client.post(
        f"/api/v1/admin/ops/organizations/{orgs.organization.id}/manual-plan",
        headers=HEADERS,
        json={"plan": "platinum"},
    )

    assert res.status_code == 422
    assert orgs.manual_plans == []


def test_every_route_carries_the_guard(monkeypatch):
    orgs = _OrgRepo()
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    probes = [
        ("GET", "/api/v1/admin/ops/activity", None),
        ("GET", "/api/v1/admin/ops/organizations", None),
        ("GET", f"/api/v1/admin/ops/organizations/{orgs.organization.id}", None),
        (
            "POST",
            f"/api/v1/admin/ops/organizations/{orgs.organization.id}/credit-grants",
            {"amount": 1, "operation_id": str(uuid.uuid4()), "reason": "guard probe"},
        ),
        (
            "POST",
            f"/api/v1/admin/ops/organizations/{orgs.organization.id}/manual-plan",
            {"plan": "enterprise"},
        ),
    ]

    for method, path, body in probes:
        res = client.request(method, path, json=body)
        assert res.status_code == 403, f"{method} {path} did not require the admin credential"


def test_job_why_reads_the_runs_rule_record_from_its_terminal_capture(monkeypatch):
    orgs = _OrgRepo()
    jobs = _JobRepo(orgs.organization.id)
    decision = {"stage": "engine_pick", "decided": "engine", "value": "snappy", "rule": "ENG-4",
                "words": "it ranked first on its lab record.", "inputs": {}, "alternatives": [],
                "source": "rule", "also": ["ENG-1"], "rules_version": "1"}
    row = _Row(created_at=datetime(2026, 10, 20, 9, 0, tzinfo=UTC), payload={
        "agent_model_configs": {"reproducibility": {"why": {
            "rules_version": "1", "decisions": [decision]}}}})
    seen = []

    async def _terminal(db, job_id):
        seen.append(job_id)
        return row

    monkeypatch.setattr(admin_ops, "_terminal_record", _terminal)
    client = _client(monkeypatch, orgs, jobs, _LedgerRepo())

    body = client.get(f"/api/v1/admin/ops/jobs/{jobs.job.id}/why", headers=HEADERS).json()

    assert seen == [jobs.job.id]
    assert body["rules_version"] == "1"
    assert body["decisions"][0]["rule"] == "ENG-4"
    assert body["sentences"] == ["Engine snappy, rule ENG-4: it ranked first on its lab record."]


def test_job_why_is_a_404_with_a_reason_when_the_run_kept_none(monkeypatch):
    orgs = _OrgRepo()

    async def _none(db, job_id):
        return None

    monkeypatch.setattr(admin_ops, "_terminal_record", _none)
    client = _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())

    for job in (str(uuid.uuid4()), "not-a-uuid"):
        res = client.get(f"/api/v1/admin/ops/jobs/{job}/why", headers=HEADERS)
        assert res.status_code == 404
        assert res.json()["detail"] == "no why record for this run"
    assert client.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/why").status_code in (401, 403, 404)


# THE REPAIR INVESTIGATION TRACE (lane D): per-region "why no package" and the per-turn trace,
# read from the job's repair_report artifact and the JSONL the repair node parked beside it.

class _Objects:
    def __init__(self, objects):
        self.objects = objects

    def get_bytes(self, *, object_key):
        return self.objects[object_key]


def _trace_client(monkeypatch, report_key, objects):
    import json as _json

    from meshpipeline.contracts import object_storage
    orgs = _OrgRepo()

    async def _report(db, job_id):
        return report_key

    monkeypatch.setattr(admin_ops, "_repair_report_key", _report)
    monkeypatch.setattr(object_storage, "_store", _Objects(
        {k: (_json.dumps(v).encode() if isinstance(v, dict) else v) for k, v in objects.items()}))
    return _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())


def _report_with(trace, *, refused=False):
    measurements = {"investigation_trace": trace}
    attempt = ({"attempted": False, "detail": {"measurements": measurements}} if refused
               else {"attempted": True, "measurements": measurements})
    return {"repair_status": "repairable", "report": {}, "repair_attempt": attempt}


def test_repair_trace_returns_the_outcomes_and_the_parked_lines(monkeypatch):
    trace = {"outcomes": [{"region": 0, "end": "runaway", "why_no_package": "runaway; no edit kept"}],
             "truncated": False,
             "transcript": {"object_key": "jobs/j/investigation-trace-ab.jsonl", "lines": 2}}
    lines = b'{"kind": "call", "tool": "edit"}\n{"kind": "end", "end": "runaway"}\n'
    client = _trace_client(monkeypatch, "jobs/j/repair_report-1.json", {
        "jobs/j/repair_report-1.json": _report_with(trace, refused=True),
        "jobs/j/investigation-trace-ab.jsonl": lines})
    body = client.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/repair-trace",
                      headers=HEADERS).json()
    assert body["outcomes"][0]["why_no_package"] == "runaway; no edit kept"
    assert [ln["kind"] for ln in body["lines"]] == ["call", "end"]
    assert body["transcript"]["object_key"].endswith(".jsonl")


def test_repair_trace_without_lines_omits_them(monkeypatch):
    trace = {"outcomes": [], "truncated": False, "transcript": {"error": "OSError: no"}}
    client = _trace_client(monkeypatch, "k", {"k": _report_with(trace)})
    body = client.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/repair-trace",
                      headers=HEADERS).json()
    assert body["lines"] == []
    assert body["transcript"]["error"] == "OSError: no"


def test_repair_trace_is_a_404_when_the_run_traced_nothing(monkeypatch):
    client = _trace_client(monkeypatch, "k", {"k": {"repair_attempt": {"measurements": {}}}})
    res = client.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/repair-trace", headers=HEADERS)
    assert res.status_code == 404
    assert res.json()["detail"] == "no investigation trace for this run"
    none = _trace_client(monkeypatch, None, {})
    res = none.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/repair-trace", headers=HEADERS)
    assert res.status_code == 404


def test_repair_trace_returns_the_handbacks_trace_too(monkeypatch):
    first = {"outcomes": [{"region": 0, "end": "runaway"}], "truncated": False,
             "transcript": {"object_key": "jobs/j/investigation-trace-aa.jsonl"}}
    handback = {"outcomes": [{"region": 4, "end": "budget_spent"}], "truncated": False,
                "transcript": {"object_key": "jobs/j/investigation-trace-bb.jsonl"}}
    report = {**_report_with(first),
              "repair_handback": {"outcome": "refused", "report": {"investigation_trace": handback}}}
    client = _trace_client(monkeypatch, "k", {
        "k": report,
        "jobs/j/investigation-trace-aa.jsonl": b'{"kind": "end", "region": 0}\n',
        "jobs/j/investigation-trace-bb.jsonl": b'{"kind": "end", "region": 4}\n'})
    body = client.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/repair-trace",
                      headers=HEADERS).json()
    assert body["outcomes"][0]["region"] == 0
    assert body["handback"]["outcomes"][0]["region"] == 4
    assert [ln["region"] for ln in body["handback"]["lines"]] == [4]


def test_repair_trace_answers_with_only_a_handback_trace(monkeypatch):
    handback = {"outcomes": [{"region": 4, "end": "runaway"}], "truncated": False,
                "transcript": {}}
    report = {"repair_attempt": {"measurements": {}},
              "repair_handback": {"report": {"investigation_trace": handback}}}
    client = _trace_client(monkeypatch, "k", {"k": report})
    body = client.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/repair-trace",
                      headers=HEADERS).json()
    assert body["outcomes"] == []
    assert body["handback"]["outcomes"][0]["end"] == "runaway"


# THE RUN LOG (contracts/run_log.py): the admin console's run log view reads it, live and after.


class _RunLogStore:
    def __init__(self, records):
        self.records = records
        self.reads = []

    def append(self, job_id, records):
        raise AssertionError("the admin read never writes")

    def read(self, job_id, *, after=0, limit=1000):
        self.reads.append((job_id, after, limit))
        return [r for r in self.records if r["seq"] > after][:limit]


def _run_log_client(monkeypatch, store, state):
    from meshpipeline.contracts import run_log
    orgs = _OrgRepo()

    async def _state(db, job_id):
        return state

    monkeypatch.setattr(admin_ops, "_job_state", _state)
    monkeypatch.setattr(run_log, "_store", store)
    return _client(monkeypatch, orgs, _JobRepo(orgs.organization.id), _LedgerRepo())


def test_run_log_pages_after_a_seq_and_says_the_run_is_live(monkeypatch):
    records = [
        {"seq": 1, "source": "job", "event": "worker_start", "severity": "INFO"},
        {"seq": 2, "source": "crs", "event": "phase", "severity": "INFO", "file_sha256": "ab", "file_name": "p.step"},
        {"seq": 3, "source": "crs", "event": "v5_failed", "severity": "ERROR", "traceback": "Traceback..."},
    ]
    store = _RunLogStore(records)
    client = _run_log_client(monkeypatch, store, ("running", None))
    job = uuid.uuid4()
    body = client.get(f"/api/v1/admin/ops/jobs/{job}/run-log?after=1&limit=10", headers=HEADERS).json()
    assert [r["seq"] for r in body["records"]] == [2, 3]
    assert body["last_seq"] == 3
    assert body["live"] is True
    assert body["summary"]["errors"] == 1
    assert body["summary"]["files"] == [{"sha256": "ab", "name": "p.step"}]
    assert store.reads == [(str(job), 1, 10)]
    # nothing new: the cursor stays where it was
    again = client.get(f"/api/v1/admin/ops/jobs/{job}/run-log?after=3", headers=HEADERS).json()
    assert again["records"] == [] and again["last_seq"] == 3


def test_run_log_of_an_ended_job_is_not_live_and_an_unknown_job_is_a_404(monkeypatch):
    client = _run_log_client(monkeypatch, _RunLogStore([]), ("completed", datetime(2026, 9, 26, tzinfo=UTC)))
    body = client.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/run-log", headers=HEADERS).json()
    assert body["live"] is False and body["records"] == [] and body["status"] == "completed"
    missing = _run_log_client(monkeypatch, _RunLogStore([]), None)
    assert missing.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/run-log", headers=HEADERS).status_code == 404


def test_run_log_needs_the_admin_credential(monkeypatch):
    client = _run_log_client(monkeypatch, _RunLogStore([]), ("running", None))
    assert client.get(f"/api/v1/admin/ops/jobs/{uuid.uuid4()}/run-log").status_code in (401, 403, 404)
