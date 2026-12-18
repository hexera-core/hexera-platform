# Responsibility: THE PART'S BUILDS FOR OPUS (workspace A1): look_builds (every build as the Builds list shows it, filtered
#   as Opus asks) and look_build (one build in full), reading the same ledger the endpoints serve; and the ledger's
#   writers on the registry's hooks - job_end (the build's row, written once from the run's record) and after_build
#   (each engineer try listed in its job's row as it is built).
# Boundaries: reads and records; decides nothing - which builds a study or a comparison uses is Opus's. A hook that fails
#   is logged by the registry and skipped; a job's outcome is never touched.
# Collaborates with: engineer/ws_registry.py, application/build_ledger.py, application/build_ledger_db.py.
from __future__ import annotations

from typing import Any

from meshpipeline.engineer import ws_registry as R
from meshpipeline.engineer.tools import _tool

#: what each build row carries for Opus in look_builds (the list's fields; look_build adds steps, tries, pictures)
_ROW = ("number", "status_words", "parent", "engine", "started_by", "study_id", "round", "version", "worker_mode",
        "started_at", "seconds", "summary")

LOOK_BUILDS = _tool(
    "look_builds", "This part's builds as the user sees them in the Builds list (#1, #2 ...: every mesh they were "
    "given, each rebuild after a send-back or a change, each study point): number, status, the build it was made from "
    "(parent), engine, who started it, every setting used and every measured number (facts), its checks and its "
    "one-line summary. Say a build by this number. Filter by numbers, status or study; `fields` lists only those "
    "facts. A number that is not in a build's facts was not measured.",
    {"numbers": {"type": "array", "items": {"type": "integer"}},
     "status": {"type": "array", "items": {"type": "string", "enum": ["building", "passed", "notes",
                                                                       "not_delivered", "stopped"]}},
     "study": {"type": "string"},
     "fields": {"type": "array", "items": {"type": "string"}}}, [])

LOOK_BUILD = _tool(
    "look_build", "One build of this part in full (look_builds lists them): its settings and measured numbers, checks, "
    "the steps with their times, your own tries inside it and which one was kept, its pictures.",
    {"number": {"type": "integer"}}, ["number"])


def _ints(xs: Any) -> set[int]:
    return {int(n) for n in xs or [] if isinstance(n, int) and not isinstance(n, bool)}


async def _all(session: Any) -> list[dict]:
    from meshpipeline.application import build_ledger as BL
    if not getattr(session, "session_id", ""):
        return []
    return [b.model_dump(mode="json", by_alias=True) for b in await BL.alist_builds(str(session.session_id))]


@R.tool(LOOK_BUILDS, lists=("look", "talk", "running"), roles=("lead", "worker"))
async def look_builds(session: Any, args: dict) -> dict:
    builds = await _all(session)
    nums, status = _ints(args.get("numbers")), {str(s) for s in args.get("status") or []}
    study, fields = str(args.get("study") or ""), [str(f) for f in args.get("fields") or []]
    rows = []
    for b in builds:
        if (nums and b["number"] not in nums) or (status and b["status"] not in status) or \
                (study and str(b.get("study_id") or "") != study):
            continue
        row = {k: b.get(k) for k in _ROW if b.get(k) not in (None, "")}
        row["facts"] = {k: b["facts"][k] for k in fields if k in b["facts"]} if fields else b["facts"]
        if b.get("checks"):
            row["checks"] = [{k: c.get(k) for k in ("name", "op", "limit", "value", "result")} for c in b["checks"]]
        rows.append(row)
    got: dict[str, Any] = {"builds": rows, "of": len(builds)}
    if not builds:
        got["note"] = "this part has no builds yet"
    elif not rows:
        got["note"] = "no build matches that filter"
    return got


@R.tool(LOOK_BUILD, lists=("look", "talk", "running"), roles=("lead", "worker"))
async def look_build(session: Any, args: dict) -> dict:
    n = args.get("number")
    if not isinstance(n, int) or isinstance(n, bool):
        return {"refused": "say which build by its number (look_builds lists them)"}
    found = next((b for b in await _all(session) if b["number"] == n), None)
    if found is None:
        return {"refused": f"this part has no build #{n} (look_builds lists them)"}
    return {"build": {k: v for k, v in found.items() if k not in ("id", "job_id") and v not in (None, "", [])}}


# ------------------------------------------------------------------------------------------------------------- writers
@R.hook("job_end")
async def write_build_at_job_end(job_id: str, session_id: str) -> None:
    from meshpipeline.application import build_ledger as BL
    from meshpipeline.application.build_ledger_db import DbLedger, record_job_end
    if isinstance(BL.backend(), DbLedger):
        await record_job_end(job_id, session_id)


@R.hook("after_build")
async def note_engineer_try(session: Any, build: dict) -> None:
    from meshpipeline.application import build_ledger as BL
    from meshpipeline.application.build_ledger_db import DbLedger, note_try
    if isinstance(BL.backend(), DbLedger):
        await note_try(str(build.get("job_id") or ""), str(getattr(session, "session_id", "") or ""),
                       str(build.get("id") or ""), ok=bool(build.get("ok")))
