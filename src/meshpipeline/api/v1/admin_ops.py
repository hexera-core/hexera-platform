# Responsibility: Answer launch-operator questions across tenants, and expose append-only controls.
# Boundaries: HTTP shape, the admin credential, and orchestration over repositories/services.
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

import meshpipeline.settings.billing as billcfg
import meshpipeline.settings.plans as plancfg
from meshpipeline.api.v1.admin_billing import admin_dep
from meshpipeline.application import audit, credit_service
from meshpipeline.persistence.models import (
    Artifact,
    CaptureOperation,
    CreditLedgerEntry,
    Organization,
    SimulationJob,
)
from meshpipeline.persistence.session import get_db

router = APIRouter()


class CreditGrantRequest(BaseModel):
    amount: int = Field(gt=0, le=10_000_000)
    operation_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=128)


class ManualPlanRequest(BaseModel):
    plan: str = Field(max_length=64)


@router.get("/activity", dependencies=[Depends(admin_dep)])
async def read_activity(limit: int = 50) -> dict:
    async with get_db() as db:
        rows = await job_repo().list_recent_admin(db, limit=limit)
    return {"runs": [_run(row[0], row[1], row[2]) for row in rows]}


@router.get("/organizations", dependencies=[Depends(admin_dep)])
async def list_organizations(limit: int = 250) -> dict:
    bounded = None if limit <= 0 else max(1, min(limit, 500))
    async with get_db() as db:
        rows = await organization_repo().list_with_billing(db, limit=bounded)
        stats = await _stats(db)
    return {
        "billing_enabled": billcfg.enabled(),
        "organizations": [_organization(org, balance, stats.get(org.id, {})) for org, balance in rows],
    }


@router.get("/organizations/{organization_id}", dependencies=[Depends(admin_dep)])
async def read_organization(organization_id: str) -> dict:
    organization = _parse(organization_id)
    async with get_db() as db:
        org = await organization_repo().get_by_id(db, organization)
        if org is None:
            raise HTTPException(status_code=404, detail="organisation not found")
        balance = await credit_service.balance(db, organization_id=organization)
        ledger = await ledger_repo().list_for_org(db, organization_id=organization, limit=50)
        usage_periods = await ledger_repo().usage_by_period_for_org(
            db, organization_id=organization, months=12)
        members = await membership_repo().list_members(db, organization_id=organization)
        runs = await job_repo().list_recent_admin(db, organization_id=organization, limit=25)
        charges = await ledger_repo().charges_by_job_id(
            db,
            organization_id=organization,
            job_ids=[row[0].id for row in runs],
        )
        stats = (await _stats(db, organization_id=organization)).get(org.id, {})
        traces = await _trace_rows(db, organization, limit=75)
    return {
        "billing_enabled": billcfg.enabled(),
        "organization": _organization(org, balance, stats),
        "ledger": [_ledger(row) for row in ledger],
        "members": [
            {"email": user.email, "name": user.name or user.email,
             "role": getattr(role, "value", role)}
            for user, role in members
        ],
        "recent_runs": [_run(row[0], row[1], row[2], charges=charges) for row in runs],
        "traces": [_trace(row) for row in traces],
        "usage_periods": usage_periods,
    }


@router.post("/organizations/{organization_id}/credit-grants", dependencies=[Depends(admin_dep)])
async def grant_credits(organization_id: str, body: CreditGrantRequest) -> dict:
    organization = _parse(organization_id)
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(status_code=422, detail="reason is required")
    async with get_db() as db:
        org = await organization_repo().get_by_id(db, organization)
        if org is None:
            raise HTTPException(status_code=404, detail="organisation not found")
        try:
            await credit_service.grant(
                db,
                organization_id=organization,
                amount=body.amount,
                reason=reason,
                entry_id=body.operation_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        balance = await credit_service.balance(db, organization_id=organization)
    audit.record("admin.credit_grant", actor="admin", organization_id=str(organization),
                 target=str(body.operation_id or ""), detail={"amount": body.amount})
    return {"balance": balance}


@router.post("/organizations/{organization_id}/manual-plan", dependencies=[Depends(admin_dep)])
async def set_manual_plan(organization_id: str, body: ManualPlanRequest) -> dict:
    organization = _parse(organization_id)
    plan = body.plan.strip().lower()
    if plan and plan not in plancfg.PLANS:
        raise HTTPException(status_code=422, detail="unknown plan")
    async with get_db() as db:
        org = await organization_repo().get_by_id(db, organization)
        if org is None:
            raise HTTPException(status_code=404, detail="organisation not found")
        if _has_live_subscription(org):
            raise HTTPException(
                status_code=409,
                detail="cannot set a manual plan while a provider subscription is live",
            )
        try:
            await organization_repo().set_manual_plan(db, organization_id=organization, plan=plan)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        org.plan = plan
        org.subscription_status = ""
        org.current_period_end = None
        balance = await credit_service.balance(db, organization_id=organization)
        stats = (await _stats(db, organization_id=organization)).get(org.id, {})
    return {"organization": _organization(org, balance, stats)}


@router.get("/jobs/{job_id}/why", dependencies=[Depends(admin_dep)])
async def read_job_why(job_id: str) -> dict:
    """THE RUN'S WHY RECORD (docs/RULES.md): every decision it made on its own, the rule behind
    it and the facts that rule read, from the run's terminal capture record. 404 when the run
    kept none (still running, or data collection was off)."""
    job = _parse_job(job_id)
    async with get_db() as db:
        row = await _terminal_record(db, job)
    payload = row.payload if row is not None and isinstance(row.payload, dict) else {}
    configs = payload.get("agent_model_configs")
    repro = configs.get("reproducibility") if isinstance(configs, dict) else None
    why = repro.get("why") if isinstance(repro, dict) else None
    if not isinstance(why, dict):
        raise HTTPException(status_code=404, detail="no why record for this run")
    from meshpipeline.contracts.decision_record import sentences
    decisions = [d for d in (why.get("decisions") or []) if isinstance(d, dict)]
    return {
        "job_id": str(job),
        "recorded_at": row.created_at.isoformat() if row is not None and row.created_at else None,
        "rules_version": str(why.get("rules_version") or ""),
        "decisions": decisions,
        "sentences": sentences(decisions),
    }


#: How many trace lines one read returns. The JSONL is already capped where it is written.
_TRACE_LINES_MAX = 5_000


@router.get("/jobs/{job_id}/repair-trace", dependencies=[Depends(admin_dep)])
async def read_job_repair_trace(job_id: str) -> dict:
    """THE REPAIR INVESTIGATION TRACE (CAD_REPAIR_INVESTIGATION_TRACE, dev diagnostics): per region,
    how the investigation ended and why no package, and the per-turn trace the repair node parked
    in object storage. Read from the run's repair_report artifact. 404 when the run traced nothing
    (the flag was off, no investigator ran, or there is no report)."""
    import asyncio
    import json

    from meshpipeline.contracts.object_storage import get_object_store

    job = _parse_job(job_id)
    async with get_db() as db:
        key = await _repair_report_key(db, job)
    missing = HTTPException(status_code=404, detail="no investigation trace for this run")
    if not key:
        raise missing
    store = get_object_store()
    try:
        report = json.loads(await asyncio.to_thread(store.get_bytes, object_key=key))
    except Exception:  # noqa: BLE001 - an unreadable report traced nothing we can show
        raise missing from None
    report = _as_dict(report)
    attempt = _as_dict(report.get("repair_attempt"))
    measurements = _as_dict(attempt.get("measurements")) or _as_dict(
        _as_dict(attempt.get("detail")).get("measurements"))
    trace = measurements.get("investigation_trace")
    # THE MESHER HANDBACK'S REPAIR, when it ran: its own trace rides its record.
    handback_trace = _as_dict(_as_dict(report.get("repair_handback")).get("report")).get(
        "investigation_trace")
    if not isinstance(trace, dict) and not isinstance(handback_trace, dict):
        raise missing
    out = {"job_id": str(job), **await _trace_view(store, trace)}
    if isinstance(handback_trace, dict):
        out["handback"] = await _trace_view(store, handback_trace)
    return out


#: the most run-log records one read returns; a reader pages with `after`
_RUN_LOG_READ_MAX = 2_000


@router.get("/jobs/{job_id}/run-log", dependencies=[Depends(admin_dep)])
async def read_job_run_log(job_id: str, after: int = 0, limit: int = 500) -> dict:
    """THE RUN LOG (contracts/run_log.py): the job's ordered records - worker lifecycle, graph nodes, mesh launches
    and every CRS agent step - with `seq` > `after`. A live reader polls with `after` = the `last_seq` it was given.
    `live` says the job has not ended, so a reader knows whether to keep polling. Empty, never 404, for a job that
    logged nothing (yet)."""
    import asyncio

    from meshpipeline.contracts import run_log

    job = _parse_job(job_id)
    bounded = max(1, min(int(limit), _RUN_LOG_READ_MAX))
    async with get_db() as db:
        row = await _job_state(db, job)
    if row is None:
        raise HTTPException(status_code=404, detail="job not found")
    try:
        records = await asyncio.to_thread(run_log.read, str(job), after=max(0, int(after)), limit=bounded)
        error = ""
    except Exception as exc:  # noqa: BLE001 - the page says the log is unreadable, rather than a 500
        records, error = [], f"{type(exc).__name__}: the run log could not be read"
    status = getattr(row[0], "value", row[0])
    last = max((int(r.get("seq") or 0) for r in records), default=max(0, int(after)))
    return {"job_id": str(job), "status": str(status), "live": row[1] is None,
            "records": records, "last_seq": last, "more": len(records) >= bounded,
            "summary": run_log.summary(records), "error": error}


async def _job_state(db, job_id: uuid.UUID):
    """(status, ended_at) of the job, or None when there is no such job."""
    return (await db.execute(select(SimulationJob.status, SimulationJob.ended_at)
                             .where(SimulationJob.id == job_id))).first()


def _as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


async def _trace_view(store, trace: object) -> dict:
    """One trace's outcome table, its location, and its parked lines (capped)."""
    import asyncio
    import json

    trace = _as_dict(trace)
    transcript = _as_dict(trace.get("transcript"))
    lines: list = []
    if transcript.get("object_key"):
        try:
            raw = await asyncio.to_thread(store.get_bytes, object_key=transcript["object_key"])
            for text in raw.decode("utf-8", "replace").splitlines()[:_TRACE_LINES_MAX]:
                try:
                    lines.append(json.loads(text))
                except ValueError:
                    continue
        except Exception as exc:  # noqa: BLE001 - the table still answers without the lines
            transcript = {**transcript, "read_error": type(exc).__name__}
    return {"outcomes": list(trace.get("outcomes") or []),
            "truncated": bool(trace.get("truncated")), "transcript": transcript,
            "lines": lines}


async def _repair_report_key(db, job_id: uuid.UUID) -> str | None:
    result = await db.execute(
        select(Artifact.storage_key)
        .where(Artifact.job_id == job_id)
        .where(Artifact.logical_key == "repair_report")
        .limit(1))
    return result.scalars().first()


async def _terminal_record(db, job_id: uuid.UUID) -> CaptureOperation | None:
    result = await db.execute(
        select(CaptureOperation)
        .where(CaptureOperation.job_id == job_id)
        .where(CaptureOperation.name == "final_result_built")
        .order_by(CaptureOperation.seq.desc())
        .limit(1))
    return result.scalars().first()


def _parse_job(job_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="no why record for this run")


async def _stats(db, *, organization_id: uuid.UUID | None = None) -> dict:
    stats_reader = getattr(job_repo(), "stats_by_organization", None)
    if stats_reader is None:
        return {}
    return await stats_reader(db, organization_id=organization_id)


def _organization(org: Organization, balance: int, stats: dict) -> dict:
    plan = org.plan or ""
    return {
        "active_runs": int(stats.get("active_runs") or 0),
        "balance": int(balance),
        "created_at": org.created_at.isoformat() if org.created_at else None,
        "current_period_end": org.current_period_end.isoformat() if org.current_period_end else None,
        "has_billing_account": bool(org.stripe_customer_id),
        "id": str(org.id),
        "included_credits": plancfg.limits_for(plan).included_credits,
        "last_run_at": stats.get("last_run_at"),
        "name": org.name,
        "plan": plan,
        "run_count": int(stats.get("run_count") or 0),
        "slug": org.slug,
        "status": org.subscription_status,
        "stripe_customer_id": org.stripe_customer_id or "",
    }


def _run(job: SimulationJob, task_label: str | None, organization_name: str | None, *,
         charges: dict[uuid.UUID, int] | None = None) -> dict:
    duration_seconds = _duration_seconds(job)
    return {
        "attempts": job.current_attempt,
        "charged_credits": int((charges or {}).get(job.id, 0)),
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "duration_seconds": duration_seconds,
        "ended_at": job.ended_at.isoformat() if job.ended_at else None,
        "failed_reason": getattr(job.failed_reason, "value", job.failed_reason),
        "id": str(job.id),
        "lease_heartbeat_at": job.lease_heartbeat_at.isoformat() if job.lease_heartbeat_at else None,
        "organization_id": str(job.organization_id) if job.organization_id else "",
        "organization_name": organization_name or "",
        "owner_id": job.owner_id,
        "pipeline_backend": job.pipeline_backend or "",
        "pipeline_dispatch_state": job.pipeline_dispatch_state or "",
        "pipeline_execution_id": job.pipeline_execution_id or "",
        "pipeline_launch_error": job.pipeline_launch_error or "",
        "pipeline_submitted_at": (
            job.pipeline_submitted_at.isoformat() if job.pipeline_submitted_at else None
        ),
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "status": getattr(job.status, "value", job.status),
        "task_label": task_label or "",
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


def _duration_seconds(job: SimulationJob) -> int | None:
    started = getattr(job, "started_at", None)
    if not started:
        return None
    finished = getattr(job, "ended_at", None) or getattr(job, "updated_at", None)
    if not finished:
        return None
    return max(0, int((finished - started).total_seconds()))


def _ledger(row: CreditLedgerEntry) -> dict:
    return {
        "amount": row.amount,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "entry_type": getattr(row.entry_type, "value", row.entry_type),
        "id": str(row.id),
        "metered_at": row.metered_at.isoformat() if row.metered_at else None,
        "overage": int(getattr(row, "overage", 0) or 0),
        "reason": row.reason,
    }


async def _trace_rows(db, organization_id: uuid.UUID, *, limit: int = 75) -> list[CaptureOperation]:
    bounded = max(1, min(limit, 250))
    result = await db.execute(
        select(CaptureOperation)
        .join(SimulationJob, SimulationJob.id == CaptureOperation.job_id)
        .where(SimulationJob.organization_id == organization_id)
        .order_by(CaptureOperation.seq.desc())
        .limit(bounded))
    return list(result.scalars().all())


def _trace(row: CaptureOperation) -> dict:
    return {
        "attempt": row.attempt,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "execution_generation": row.execution_generation,
        "job_id": str(row.job_id),
        "kind": row.kind,
        "name": row.name,
        "payload": row.payload,
        "record_type": row.record_type,
        "seq": int(row.seq),
    }


_LIVE_SUBSCRIPTION_STATUSES = frozenset({"active", "trialing", "past_due", "unpaid", "incomplete"})


def _has_live_subscription(org: Organization) -> bool:
    status = (org.subscription_status or "").strip().lower()
    return bool(org.stripe_subscription_id) and status in _LIVE_SUBSCRIPTION_STATUSES


def _parse(organization_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(organization_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="organisation not found")


def organization_repo():
    from meshpipeline.persistence.repositories.organization_repository import (
        OrganizationRepository,
    )
    return OrganizationRepository()


def job_repo():
    from meshpipeline.persistence.repositories.job_repository import JobRepository
    return JobRepository()


def ledger_repo():
    from meshpipeline.persistence.repositories.credit_ledger_repository import (
        CreditLedgerRepository,
    )
    return CreditLedgerRepository()


def membership_repo():
    from meshpipeline.persistence.repositories.membership_repository import (
        MembershipRepository,
    )
    return MembershipRepository()
