# Responsibility: THE PROJECTS LIST (Areen, 19 Dec): one row per project - a part's conversation - with the runs made
#   inside it, newest activity first. A redo in the same chat is a run of that project, never a row of its own.
# Owns: the grouping (a run belongs to the session its dispatch payload names; a run with no session is a project of
#       its own), a project's title, what a rename stores, and the two reads/one write the routes are transport over.
# Boundaries: `group` is pure over the rows ProjectRepository reads; the service functions take the caller's db.
from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace

from meshpipeline.application.final_result import review_outcome_of
from meshpipeline.persistence.repositories.project_repository import ProjectRepository

#: The longest name a rename keeps: a project name is a title on one line, not a note.
NAME_MAX = 120
#: How many projects one read returns, and how many of the newest runs it groups. One read, so the page filters a
#: user's whole list as they type; the bounds keep a request from scanning a tenant's entire history.
PROJECTS_MAX = 500
RUNS_MAX = 3000

repo = ProjectRepository()


def file_title(file: str | None) -> str:
    """A file name as the console shows a part: "front_arm_v3.step" -> "Front arm v3" (ui crumbs.js partName)."""
    base = re.sub(r"\.[a-z0-9_]+$", "", re.split(r"[\\/]", str(file or ""))[-1], flags=re.I)
    base = re.sub(r"[_-]+", " ", base).strip()
    return base[:1].upper() + base[1:] if base else ""


def clean_name(raw) -> str | None:
    """What a rename stores: the words on one line, spaces collapsed, at most NAME_MAX; None for nothing (the
    project is called after its file again)."""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    return text[:NAME_MAX].rstrip() or None


def project_title(*, name: str | None, file: str | None, label: str | None) -> str:
    """The one title a project is shown under everywhere (the list, the sidebar, the top bar)."""
    return (name or "").strip() or file_title(file) or (label or "").strip() or "Untitled project"


#: The review outcomes of a DELIVERED run that are not a clean pass (the console's run-status.ts DELIVERED_WITH_NOTES)
WITH_NOTES = frozenset({"passed_with_notes", "delivered_with_concerns", "review_inconclusive", "asks_not_met"})
_STATUS_WORDS = {"succeeded": "Ready", "failed": "Failed", "running": "Running", "pending": "Queued",
                 "queued": "Queued", "pending_review": "Needs your review", "cancelled": "Cancelled"}
_VERDICT_WORDS = {"passed_with_notes": "Passed, with notes", "delivered_with_concerns": "Delivered with concerns",
                  "asks_not_met": "Delivered, but not everything you asked for was met",
                  "review_inconclusive": "Delivered, review not finished"}
_LIVE = frozenset({"running", "pending", "queued", "pending_review"})
KIND_WORDS = {"cfd_external": "CFD external", "cfd_internal": "CFD internal", "fea_solid": "FEA solid",
              "shell": "Shell", "mixed": "Shell and solid", "fea": "FEA"}


def mark(status: str | None, outcome: str | None) -> dict:
    """How a run (or a project, by its latest run) is marked: the mark's tone, the status word and what the mark
    means in words - the same reading as the console's run-status.ts (statusClass, statusLabel, verdictWords)."""
    s = str(status or "")
    if s == "succeeded":
        tone = "warn" if outcome in WITH_NOTES else "ok"
        verdict = _VERDICT_WORDS.get(outcome or "", "Passed")
    else:
        tone = "bad" if s == "failed" else "live" if s in _LIVE else ""
        verdict = ("Failed: the mesh did not fit the request" if s == "failed" and outcome == "wrong_problem"
                   else _STATUS_WORDS.get(s, s.replace("_", " ").capitalize()))
    words = _STATUS_WORDS.get(s, s.replace("_", " ").capitalize())
    return {"tone": tone, "status_words": words, "verdict": verdict}


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _value(v):
    return getattr(v, "value", v)


def run_item(row, *, kind_of: Callable) -> dict:
    """One run inside a project, as its line in the project's menu needs it. `kind_of` reads the mesh kind from a
    job-shaped object (api/v1/simulation.mesh_kind_of, the run list's own rule)."""
    final = row.final if isinstance(row.final, dict) else {}
    job = SimpleNamespace(dispatch_payload={"purpose": row.purpose} if row.purpose else {}, final_result=final)
    status, outcome, kind = _value(row.status), review_outcome_of(final), kind_of(job)
    return {
        "id": str(row.id),
        "status": status,
        "review_outcome": outcome,
        **mark(status, outcome),
        "mesh_kind": kind,
        "kind_words": KIND_WORDS.get(kind or "", ""),
        "created_at": _iso(_aware(row.created_at)),
        "ended_at": _iso(_aware(row.ended_at)),
        "attempts": row.current_attempt,
        "failed_reason": _value(row.failed_reason),
        "is_rerun": bool(row.is_rerun),
        "build_number": row.build_number,
        "label": row.label,
    }


def group(parts: list, runs: list, *, kind_of: Callable) -> list[dict]:
    """The projects, newest activity first. `parts` are session rows, `runs` lean job rows newest first."""
    acc: dict[str, dict] = {}

    def project(key: str, *, session_id: str | None) -> dict:
        p = acc.get(key)
        if p is None:
            p = acc[key] = {"id": key, "session_id": session_id, "name": None, "file": None, "label": None,
                            "created": None, "updated": None, "runs": []}
        return p

    def touch(p: dict, created: datetime | None, updated: datetime | None) -> None:
        if created and (p["created"] is None or created < p["created"]):
            p["created"] = created
        if updated and (p["updated"] is None or updated > p["updated"]):
            p["updated"] = updated

    for s in parts:
        p = project(str(s.id), session_id=str(s.id))
        p.update(name=s.name, file=s.file, label=s.domain)
        touch(p, _aware(s.created_at), _aware(s.updated_at))
    for r in runs:
        sid = str(r.session_id) if r.session_id else None
        p = project(sid or f"run:{r.id}", session_id=sid)
        p["runs"].append(run_item(r, kind_of=kind_of))
        # a part read without its file (or not read at all) takes its run's: the list never says "Untitled" for a file
        p["file"] = p["file"] or r.file
        p["label"] = p["label"] or r.label
        when = _aware(r.created_at)
        touch(p, when, when)

    out = []
    for p in acc.values():
        latest = p["runs"][0] if p["runs"] else None
        out.append({
            "id": p["id"], "session_id": p["session_id"],
            "title": project_title(name=p["name"], file=p["file"], label=p["label"]),
            "name": p["name"], "file": p["file"],
            "created_at": _iso(p["created"]), "updated_at": _iso(p["updated"]),
            # the project's mark is its latest run's: what the user would see if they opened it now
            "status": latest["status"] if latest else None,
            "review_outcome": latest["review_outcome"] if latest else None,
            # a part with no run yet says so in the mark's words
            **({k: latest[k] for k in ("tone", "status_words", "verdict")} if latest
               else {"tone": "", "status_words": "No run yet", "verdict": "No run yet"}),
            "mesh_kind": latest["mesh_kind"] if latest else None,
            "kind_words": latest["kind_words"] if latest else "",
            "latest_run_id": latest["id"] if latest else None,
            "run_count": len(p["runs"]),
            "runs": p["runs"],
            "_sort": (p["updated"] or datetime.min.replace(tzinfo=UTC), p["id"]),
        })
    out.sort(key=lambda p: p["_sort"], reverse=True)
    for p in out:
        del p["_sort"]
    return out


async def list_projects(db, owner_id: str, *, organization_id: str = "", limit: int = PROJECTS_MAX,
                        kind_of: Callable) -> dict:
    """The caller's projects, newest activity first, with `more` when older ones were left out. Two queries."""
    bounded = max(1, min(PROJECTS_MAX, int(limit or PROJECTS_MAX)))
    parts = await repo.parts(db, owner_id, organization_id=organization_id, limit=bounded + 1)
    runs = await repo.runs(db, owner_id, organization_id=organization_id, limit=RUNS_MAX + 1)
    projects = group(parts[:bounded], runs[:RUNS_MAX], kind_of=kind_of)
    return {"items": projects[:bounded],
            "more": len(parts) > bounded or len(runs) > RUNS_MAX or len(projects) > bounded}


async def read_project(db, session_id: uuid.UUID, owner_id: str, *, organization_id: str = "") -> dict | None:
    """One part's name and title (the top bar's crumb), or None when it is not the caller's."""
    row = await repo.part(db, session_id, owner_id, organization_id=organization_id)
    if row is None:
        return None
    return {"id": str(row.id), "session_id": str(row.id), "name": row.name, "file": row.file,
            "title": project_title(name=row.name, file=row.file, label=row.domain)}


async def rename_project(db, session_id: uuid.UUID, owner_id: str, raw_name, *,
                         organization_id: str = "") -> dict | None:
    """Store the part's new name (nothing = its file's name again) and answer the part as it reads now; None when
    the part is not the caller's."""
    if not await repo.rename(db, session_id, owner_id, organization_id=organization_id, name=clean_name(raw_name)):
        return None
    return await read_project(db, session_id, owner_id, organization_id=organization_id)


__all__ = ["NAME_MAX", "PROJECTS_MAX", "RUNS_MAX", "clean_name", "file_title", "group", "list_projects",
           "project_title", "read_project", "rename_project", "run_item"]
