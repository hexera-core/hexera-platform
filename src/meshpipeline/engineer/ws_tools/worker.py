# Responsibility: WHAT A STUDY WORKER OPUS HAS BEYOND TODAY'S ENGINEER (workspace package 04, spec 6.2): its tool
#   report_to_lead (a two-line summary and the pictures that show its build best, for the lead), the words that tell it
#   it is a worker, and the stop: a worker of a stopped study ends its turn cleanly at its next Opus call.
# Owns: the report_to_lead tool (role worker), the worker's system-prompt fragment, the between_calls hook for workers.
# Boundaries: a handler uses only session.session_id, .role, .t and .brief (the seam's rule). Nothing here builds, judges
#   or reads a word for meaning; the report is kept as written and the lead reads it.
# Collaborates with: engineer/ws_registry.py (the seam), application/study_service.py (where the report is kept),
#   application/study_workers.py (starts the worker and gives it session.brief).
from __future__ import annotations

import logging
from typing import Any

from meshpipeline.engineer.ws_registry import hook, prompt, tool

logger = logging.getLogger(__name__)

#: the most pictures a worker hands the lead (the lead reads every worker's best two, spec 6.3 step 6)
MAX_PICTURES = 2
#: the summary is two lines
MAX_SUMMARY = 600

REPORT_TO_LEAD = {"type": "function", "function": {
    "name": "report_to_lead",
    "description": "Study workers only. Tell the lead engineer how your build went: a two-line summary from the record "
                   "(what you built, what you measured, what you fixed or could not), and the one or two pictures that "
                   "show it best, by their look ids. Call it once your mesh is ready, then deliver with report.",
    "parameters": {"type": "object", "properties": {
        "summary": {"type": "string", "description": "Two short lines; every number from the record."},
        "pictures": {"type": "array", "description": "At most two pictures, best first.", "items": {
            "type": "object", "properties": {
                "look": {"type": "string", "description": "The look id the picture came from."},
                "caption": {"type": "string", "description": "A few plain words: what it shows."}},
            "required": ["look"]}}},
        "required": ["summary"]}}}

WORKER_PROMPT = (
    "STUDY WORKER. When your first message says you are a worker of a study, you build one point of a study the user "
    "approved: nobody but the lead engineer reads you, so never ask the user anything and never wait for a Proceed. "
    "Start from the commands already set; what you may change is said by your mode (as set: build once, change "
    "nothing; fix bad spots: local fixes after the first build; free: anything that helps meet the limits). Measure "
    "what the lead asked for, look at the mesh, then call report_to_lead with two plain lines and your best one or two "
    "pictures, and deliver with report.")


def _brief(session: Any) -> dict[str, Any]:
    b = getattr(session, "brief", None)
    return b if isinstance(b, dict) else {}


@tool(REPORT_TO_LEAD, lists=("act", "running"), roles=("worker",))
def report_to_lead(session: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Keep the worker's summary and chosen pictures with its place in the round, for the lead and the build's record."""
    b = _brief(session)
    if getattr(session, "role", "") != "worker" or not b.get("study_id"):
        return {"refused": "report_to_lead is for study workers only"}
    summary = " ".join(str(args.get("summary") or "").split())[:MAX_SUMMARY]
    if not summary:
        return {"refused": "write the two-line summary first"}
    pics = []
    for p in list(args.get("pictures") or [])[:MAX_PICTURES]:
        if isinstance(p, dict) and str(p.get("look") or "").strip():
            pics.append({"look": str(p["look"]).strip()[:80], "caption": str(p.get("caption") or "")[:200]})
        elif isinstance(p, str) and p.strip():
            pics.append({"look": p.strip()[:80], "caption": ""})
    from meshpipeline.application import study_service as SS
    SS.worker_report(str(b["study_id"]), int(b["build"]), summary, pics)
    return {"kept": True, "pictures": len(pics), "next": "deliver with report"}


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


__all__ = ["MAX_PICTURES", "REPORT_TO_LEAD", "WORKER_PROMPT", "report_to_lead", "stop_when_study_stops"]
