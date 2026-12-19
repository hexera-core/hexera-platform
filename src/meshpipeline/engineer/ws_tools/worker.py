# Responsibility: WHAT A STUDY WORKER OPUS HAS BEYOND TODAY'S ENGINEER (workspace package 04, spec 6.2): its tool
#   report_to_lead (its whole report for the lead: a summary, every bad spot it found, what it fixed, what it left,
#   and the pictures of those spots), the words that tell it it is a worker, and the stop: a worker of a stopped study
#   ends its turn cleanly at its next Opus call.
# Owns: the report_to_lead tool (role worker), the worker's system-prompt fragment, the between_calls hook for workers.
# Boundaries: a handler uses only session.session_id, .role, .t and .brief (the seam's rule). Nothing here builds, judges
#   or reads a word for meaning; the report is kept as written and the lead reads it. Code keeps the worker's whole
#   record and every picture besides (application/worker_records.py), whatever the worker writes here.
# Collaborates with: engineer/ws_registry.py (the seam), application/study_service.py (where the report is kept),
#   application/study_workers.py (starts the worker and gives it session.brief).
from __future__ import annotations

import logging
from typing import Any

from meshpipeline.engineer.ws_registry import hook, prompt, tool

logger = logging.getLogger(__name__)

#: the longest summary kept (a few short lines; every number is in the kept record anyway)
MAX_SUMMARY = 2000
#: the longest one line of found / fixed / left
MAX_LINE = 600

_LINES = {"type": "array", "items": {"type": "string"}}

REPORT_TO_LEAD = {"type": "function", "function": {
    "name": "report_to_lead",
    "description": "Study workers only. Tell the lead engineer everything about your build: a short summary (what "
                   "you built and measured), every bad spot you found (where, what, its numbers), what you fixed and "
                   "how, what you left and why, and the pictures that show those spots, by look id (L5 is every "
                   "picture of that look, L5_2 one of them). Every number from the record. Call it once your mesh "
                   "is ready, then deliver with report. Your whole record and every picture you drew are kept for the "
                   "lead as well.",
    "parameters": {"type": "object", "properties": {
        "summary": {"type": "string", "description": "A few short lines; every number from the record."},
        "found": {**_LINES, "description": "Every bad spot you found, one line each: where, what, its numbers."},
        "fixed": {**_LINES, "description": "What you fixed, one line each: the spot, the change, before -> after."},
        "left": {**_LINES, "description": "What you left, one line each, and why."},
        "pictures": {"type": "array", "description": "The pictures of the spots above, best first: as many as "
                     "show them.", "items": {
                         "type": "object", "properties": {
                             "look": {"type": "string", "description": "The look id (or look id and number) of "
                                                                       "the picture."},
                             "caption": {"type": "string", "description": "A few plain words: what it shows."}},
                         "required": ["look"]}}},
        "required": ["summary"]}}}

WORKER_PROMPT = (
    "STUDY WORKER. When your first message says you are a worker of a study, you build one point of a study the user "
    "approved: nobody but the lead engineer reads you, so never ask the user anything and never wait for a Proceed. "
    "Start from the commands already set; what you may change is said by your mode (as set: build once, change "
    "nothing; fix bad spots: local fixes after the first build; free: anything that helps meet the limits). Measure "
    "what the lead asked for, look at the mesh and its bad spots, then call report_to_lead with everything: a short "
    "summary, every bad spot you found, what you fixed, what you left, and the pictures of those spots (it still "
    "works after decide deliver); then deliver with report.")


def _brief(session: Any) -> dict[str, Any]:
    b = getattr(session, "brief", None)
    return b if isinstance(b, dict) else {}


def _lines(v: Any) -> list[str]:
    items = v if isinstance(v, list) else ([v] if isinstance(v, str) else [])
    return [" ".join(str(x).split())[:MAX_LINE] for x in items if str(x or "").strip()]


@tool(REPORT_TO_LEAD, lists=("act", "running", "report"), roles=("worker",))
def report_to_lead(session: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Keep the worker's whole report - summary, found, fixed, left and pictures - with its place in the round, for
    the lead and the build's record."""
    b = _brief(session)
    if getattr(session, "role", "") != "worker" or not b.get("study_id"):
        return {"refused": "report_to_lead is for study workers only"}
    summary = " ".join(str(args.get("summary") or "").split())[:MAX_SUMMARY]
    if not summary:
        return {"refused": "write the summary first"}
    pics = []
    for p in list(args.get("pictures") or []):
        if isinstance(p, dict) and str(p.get("look") or "").strip():
            pics.append({"look": str(p["look"]).strip()[:80], "caption": str(p.get("caption") or "")[:200]})
        elif isinstance(p, str) and p.strip():
            pics.append({"look": p.strip()[:80], "caption": ""})
    found, fixed, left = _lines(args.get("found")), _lines(args.get("fixed")), _lines(args.get("left"))
    from meshpipeline.application import study_service as SS
    SS.worker_report(str(b["study_id"]), int(b["build"]), summary, pics, found=found, fixed=fixed, left=left)
    turn = getattr(session, "t", None)
    if isinstance(turn, dict):
        turn["reported_to_lead"] = True
    return {"kept": True, "pictures": len(pics), "found": len(found), "fixed": len(fixed), "left": len(left),
            "next": "deliver with report"}


prompt(WORKER_PROMPT, roles=("worker",))


@hook("between_calls")
def stop_when_study_stops(session: Any) -> bool:
    """A worker of a stopped or ended study ends its turn cleanly before its next Opus call."""
    if getattr(session, "role", "") != "worker":
        return False
    b = _brief(session)
    if not b.get("study_id"):
        return False
    from meshpipeline.application import study_service as SS
    return SS.stopping(str(b["study_id"]))


__all__ = ["REPORT_TO_LEAD", "WORKER_PROMPT", "report_to_lead", "stop_when_study_stops"]
