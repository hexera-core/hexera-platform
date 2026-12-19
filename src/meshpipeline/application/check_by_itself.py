# Responsibility: The part check goes on by itself on the server (Areen, 19 Dec: the page confirmed it only while it was
#   open, so a chat whose page was closed never got its plan): once the FEA part is read and nothing holds it, the server
#   confirms what the check measured - the same body the page sends (viewer/geometry_stage autoGo, readFeaForm) - and
#   the chat goes on, so Opus plans and the card comes up. The page's own confirm, sent after, is answered as done.
# Boundaries: the FEA stage only, and only when nothing holds the part (fea_form.feaHolds: a file of which one body
#   alone can be meshed, a file still being read as a surface) and its check is ready; the confirmation and its
#   refusals are the route's own (api/v1/geometry.confirm_measured). Never raises.
# Collaborates with: api/v1/chat (a message once the part is read), application/engineer_chat.wake_reading (the
#   reading's end), api/v1/geometry (get_check, confirm_measured).
from __future__ import annotations

import logging
import uuid
from typing import Any

logger = logging.getLogger(__name__)

#: the units the page's form knows (geometry_form.SCALE): any other reads as millimetres there, and so here
UNITS = ("mm", "cm", "m", "in")


def measured_body(check: dict[str, Any]) -> dict[str, Any] | None:
    """What the page would send for this check (readFeaForm), or None when it would send nothing yet: not the FEA stage,
    confirmed already, not ready, or something holds the part."""
    from meshpipeline.application import fea_check
    if not isinstance(check, dict) or check.get("confirmed") or check.get("route") != fea_check.STAGE_FEA \
            or check.get("status") != "ready":
        return None
    f = check.get("fea") or {}
    if not isinstance(f, dict) or f.get("single_part_only") or f.get("waiting"):
        return None
    p = check.get("proposal") or {}
    body: dict[str, Any] = {"part": str(p.get("part") or "")[:80], "size_mm": p.get("size_mm") or None,
                            "unit": p.get("unit") if p.get("unit") in UNITS else "mm",
                            "scale_to_m": p.get("scale_to_m") if p.get("scale_to_m") else None}
    if p.get("up_axis"):
        body["up_axis"] = p["up_axis"]
    return body


async def confirm_if_free(session_id: Any, owner_id: str, organization_id: str = "", *,
                          go_on: bool) -> dict[str, Any] | None:
    """Confirm the check as the page would, when nothing holds it: the route's answer ({"ok", "message", "next"...}),
    or None when it was not confirmed now (not due, or refused - logged; the page or the next turn goes on)."""
    from fastapi import HTTPException

    from meshpipeline.api.v1 import geometry as G
    sid = uuid.UUID(str(session_id))
    try:
        check = await G.get_check(sid, owner_id=str(owner_id), organization_id=str(organization_id or ""))
        body = measured_body(check)
        if body is None:
            return None
        got = await G.confirm_measured(sid, G.ConfirmIn(**body), str(owner_id), str(organization_id or ""),
                                       go_on=go_on, by=G.BY_SERVER)
    except HTTPException as exc:
        logger.info("check by itself: not confirmed (%s %s) - session=%s", exc.status_code, exc.detail, session_id)
        return None
    except Exception:  # noqa: BLE001 - the page, or the next message, goes on
        logger.warning("check by itself: not confirmed - session=%s", session_id, exc_info=True)
        return None
    logger.info("check by itself: the measured part confirmed by the server - session=%s", session_id)
    return got


__all__ = ["UNITS", "confirm_if_free", "measured_body"]
