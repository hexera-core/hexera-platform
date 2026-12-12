# Responsibility: PLAN-fea-46 in the chat - a yes in words to an offer to mesh over small features ("yes, coarsen the
#       small fillets") is the same ask the stage's button sends: the offer's own words on its faces. Code decides when
#       there is nothing to read (no offer standing, nothing in the words or our last line about one); the intake's own
#       model is asked one small question for the rest - which offer the message takes, or none.
# Owns: that question, its gate, and the offer's faces as a pick (re-read on the check's face map).
# Boundaries: a reading out, nothing written - agents/intake/message keeps the note (NOTE-18), carrying the offer's faces
#       and its words as what the message answers (NOTE-22's `answers`), so the notes path reads it as typed with a pick.
#       The offers are the check's (engines/fea_feature_offers); the model is the intake's (contracts/model_inference).
# Collaborates with: agents/intake/message.py (_keep_requirement), engines/fea_feature_offers.py (view, taken_note),
#       application/face_pick.py (verify), agents/intake/plan_go.py (the same small-question pattern).
"""A YES IN WORDS TO AN OFFER (PLAN-fea-46).

The chat has the offers as facts and says them in its own words. When the user answers one in words, the note kept for
the message carries what the button would have sent: the offer's faces, and its words as the ask the message answers.
The model only says WHICH offer the words take (or none); a question, a no or a hedge takes none, and so does any
failure - the words are then kept as they are, as any requirement is.
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping

logger = logging.getLogger(__name__)

RULE = "PLAN-fea-46"
TIMEOUT_S = 4.0
#: words that may take an offer: its own words, or a coarsening said of a kind of feature it names
_ABOUT = re.compile(r"\b(?:size\s+around|coarse\w*|mesh(?:ed)?\s+(?:them|it|those|these)\s+over|mesh\s+over|"
                    r"defeature\w*|don'?t\s+(?:need|resolve)|use\s+the\s+coarser)\b", re.I)
_KIND = {"hole": r"\bholes?\b", "fillet": r"\bfillets?\b", "round": r"\brounds?\b",
         "relief": r"\b(?:detail|lettering|relief|texture)s?\b"}


def standing(session_id: str, notes=None) -> list[dict]:
    """The offers the check made for this part and no note has taken yet ([] with none). Never raises."""
    try:
        from meshpipeline.application.fea_check import PLAN_FACT_KEY
        from meshpipeline.application.geometry_check import read_check
        from meshpipeline.engines import fea_feature_offers as FO
        got = ((read_check(str(session_id)) or {}).get("facts") or {}).get(PLAN_FACT_KEY) or {}
        return [o for o in FO.view(got.get("offers"), notes) if not o.get("taken")]
    except Exception as exc:  # noqa: BLE001 - no offer read: the words are kept as they are
        logger.info("offer yes: the offers could not be read (%s)", type(exc).__name__)
        return []


def worth_asking(text: str, last_line: str, offers: list[Mapping]) -> bool:
    """Code first: an offer stands, and either our last line said one ("at the size around them") or the words name a
    kind an offer is of with a coarsening word. Pure."""
    if not offers or not str(text or "").strip():
        return False
    said = "size around" in str(last_line or "").lower()
    named = bool(_ABOUT.search(str(text))) and any(re.search(_KIND.get(str(o.get("kind") or ""), r"$^"), str(text), re.I)
                                                    for o in offers)
    return said or named


def messages_for(text: str, last_line: str, offers: list[Mapping]) -> list[dict]:
    from meshpipeline.application.plan_sizes import plain_lengths
    system = ("The assistant offered the user to mesh some small features of their part at the size of the mesh around "
              "them, to save elements (the features keep their shape; nothing is removed). Read the user's message and "
              "say which offer it ACCEPTS. Answer with the offer's number alone, or the word none. A question about an "
              "offer, a no, a maybe, keeping them fine, or anything else is none. Accepting means they want that "
              "group meshed at the size around it.")
    body = {"assistant_last_line": str(last_line or "")[-600:], "user_message": str(text or ""),
            "offers": [{"number": i, "features": plain_lengths(str(o.get("words") or "")),
                        "saving_percent": o.get("saving_pct")} for i, o in enumerate(offers, start=1)]}
    return [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(body, ensure_ascii=False)}]


def pick(answer: str, offers: list[Mapping]) -> Mapping | None:
    """The offer the model's answer names, or None ("none", or not exactly one number in range). Pure."""
    words = re.findall(r"[a-z]+|\d+", str(answer or "").casefold())
    if len(words) != 1 or not words[0].isdigit():
        return None
    k = int(words[0])
    return offers[k - 1] if 1 <= k <= len(offers) else None


async def _ask(messages: list[dict], *, job_id: str, user_id: str) -> str:
    from meshpipeline.agents.intake.plan_go import _ask as ask
    return await ask(messages, job_id=job_id, user_id=user_id)


async def taken(text: str, last_line: str, session_id: str, *, user_id: str = "", notes=None,
                offers: list[Mapping] | None = None, ask=None) -> Mapping | None:
    """The offer these words take, or None. Never raises; the model gets TIMEOUT_S."""
    import asyncio
    offers = await asyncio.to_thread(standing, session_id, notes) if offers is None else list(offers)
    if not worth_asking(text, last_line, offers):
        return None
    try:
        got = await asyncio.wait_for((ask or _ask)(messages_for(text, last_line, offers), job_id=str(session_id),
                                                   user_id=user_id), timeout=TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - not read: the words are kept as they are
        logger.info("offer yes: not read (%s) - session=%s", type(exc).__name__, session_id)
        return None
    chosen = pick(got, offers)
    logger.info("offer yes: %s (%s) - session=%s", chosen.get("id") if chosen else "none", RULE, session_id)
    return chosen


def faces_of(session_id: str, offer: Mapping) -> list[dict]:
    """The offer's faces as a pick of them is kept: re-read on the check's face map (its label and signature), as the
    notes box keeps faces picked (application/face_pick.verify). [] when they are not on the map."""
    try:
        from meshpipeline.application import face_pick
        kept, dropped = face_pick.verify(str(session_id), [{"id": str(f), "label": ""} for f in offer.get("faces") or ()])
        return [] if dropped else list(kept)
    except Exception as exc:  # noqa: BLE001 - no faces: the words are kept as they are
        logger.info("offer yes: the faces could not be read (%s)", type(exc).__name__)
        return []
