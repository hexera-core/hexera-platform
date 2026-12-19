# Responsibility: THE CARD'S REPAIR CHOICE FOR OPUS AND AT A RUN'S END (Areen, 18 Dec): set_repair (the user said in words
#   to repair the CAD first, or to mesh it as it is) and the job_end hook that brings a direct run's card back with
#   "repair" chosen when its CAD could not be meshed as it is.
# Owns: the tool's spec and handler, the hook, and the prompt line on the choice.
# Boundaries: nothing here starts anything: the card's Proceed does (application/card_press). The choice is kept by
#   application/card_rule (set_repair, repair_again); repair's own logic (pipeline/repair_goal, the repair stage) is not
#   touched. A hook that fails is logged by the registry and skipped; a job's outcome is never touched.
# Collaborates with: engineer/ws_registry.py (tool, hook, prompt: loaded by load_all), application/card_rule.py.
from __future__ import annotations

import logging
import uuid
from typing import Any

from meshpipeline.engineer import ws_registry as REG

logger = logging.getLogger(__name__)

#: the run's failure that means its CAD could not be meshed as it is (application/final_result)
CAD_REFUSED = "input_rejected"
#: why the card comes back with "repair" chosen
REPAIR_WHY = "The CAD could not be meshed as it is{detail}. Repairing it first should let it mesh."


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    # (the shape engineer/tools.py's _tool makes)
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


@REG.tool(_tool(
    "set_repair",
    "Set the card's repair choice when the user says in words to repair the CAD first, or to mesh it as it is. The "
    "card takes it at once; nothing starts (its Proceed does). `said`: the user's own words from this message.",
    {"choice": {"type": "string", "enum": ["direct", "repair"],
                "description": "direct: mesh the CAD as it is; repair: repair it first, then mesh"},
     "said": {"type": "string", "description": "the user's own words from this message that ask for it"},
     "why": {"type": "string", "description": "one short line the card shows beside the choice"}},
    ["choice", "said"]))
def set_repair(session, args: dict[str, Any]) -> dict[str, Any]:
    from meshpipeline.application import card_rule as CR
    choice = str(args.get("choice") or "").strip().lower()
    if choice not in CR.REPAIR_CHOICES:
        return {"refused": "the choice is direct or repair"}
    refused = CR.quoted(session, str(args.get("said") or ""))
    if refused:
        return {"refused": refused}
    got, row = CR.set_repair(str(session.session_id), None, None, choice, why=str(args.get("why") or "").strip(),
                             by="words")
    if got == CR.OK:
        return {"set": choice, "says": "the card shows it now: say so in one short line; Proceed starts it"}
    if got == CR.LOCKED:
        return {"refused": CR.REPAIR_LOCKED.get(str((row or {}).get("kind")), "this card's repair is fixed")}
    if got == CR.NONE:
        return {"refused": "there is no card yet: the choice goes on the card once there is a plan"}
    return {"refused": "the card in front has started already, so its repair can't change now"}


@REG.hook("job_end")
async def repair_card_after_refused_cad(job_id: str, session_id: str) -> None:
    """A DIRECT RUN WHOSE CAD COULD NOT BE MESHED: its card comes back with "repair" chosen and why. It does not start."""
    from meshpipeline.application import card_rule as CR
    from meshpipeline.persistence.repositories.job_repository import JobRepository
    from meshpipeline.persistence.session import get_db
    async with get_db() as db:
        job = await JobRepository().get_internal(db, uuid.UUID(str(job_id)))
    if job is None:
        return
    payload = getattr(job, "dispatch_payload", None) or {}
    fr = job.final_result if isinstance(job.final_result, dict) else {}
    sid = str(session_id or payload.get("session_id") or "")
    if not sid or str(payload.get("repair_goal") or "") != CR.REPAIR_GOAL[CR.DIRECT] \
            or str(fr.get("failure_category") or "") != CAD_REFUSED:
        return
    detail = str(fr.get("failure_detail") or "").strip().rstrip(".")
    why = REPAIR_WHY.format(detail=f": {detail[0].lower() + detail[1:]}" if detail else "")
    if CR.repair_again(sid, why, job_id=str(job_id)) is not None:
        logger.info("card repair: job %s refused the CAD as it is; its card is back with repair chosen - session=%s",
                    job_id, sid)
