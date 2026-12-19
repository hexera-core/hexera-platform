# Responsibility: OPUS FROM THE UPLOAD ON (Areen, 18 Dec): a turn asked before the user said what the mesh is for is told
#   so - it answers, says what the part is from what is known, asks what the mesh is for, and makes no plan.
# Owns: the turn_context hook that carries that line.
# Boundaries: reads the route the API kept for the turn (application/engineer_chat.mark_early); decides nothing else. A
#   hook that fails is logged by the registry and skipped.
# Collaborates with: engineer/ws_registry.py (loaded by load_all), application/engineer_chat.py.
from __future__ import annotations

from meshpipeline.engineer import ws_registry as REG


@REG.hook("turn_context")
def purpose_not_said(session) -> str | None:
    from meshpipeline.application import engineer_chat as EC
    sid = str(getattr(session, "session_id", "") or "")
    return EC.UNSAID_LINE.strip() if sid and EC.purpose_unsaid(sid) else None
