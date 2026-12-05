# Responsibility: INT-tmp45 - the ONE-CLICK WAY FORWARD a run-ending stop or a flagged delivery carries, in the product's
# own record shape, so the console's existing button under a finished run offers it with no new console code.
# Owns: the click record ({"label", "send"}), the way record (one plain sentence + its click), the ladder offer that
# carries a way, and the send texts the intake answers (INT-tmp46, agents/intake/message._settle_remark).
# Boundaries: words and small dicts only - it decides nothing about a mesh and never ends a run.
# Collaborates with: engines/bodyfit (internal, leak_close, region_sanity: the places that say a way),
# cad/internal_surface.record_staging_stop (the stop's record carries it), pipeline/engine_fallback (offer,
# improvement_offer: the ladder's one offer), agents/intake/message (the click's answer).
"""INT-tmp45, IN ONE PARAGRAPH.

A stop the user has to settle (the openings, a hole, the part's own CAD) ends with one plain sentence that says what to
do, and one click that does it. The click is the product build's own button under a finished run
(application/final_result.next_step_of: {"label", "send"}, the label the send text with its first letter a capital),
and the sentence carries the click as 'reply "<send>"', which is exactly what next_step_of reads off the run's one offer
(engine_ladder.offer.text) to draw that button. So every place builds its way here (`way`), records it under WAY_KEY
(the stop's refusal facts, the hex core's own records), and the engine ladder turns it into its one offer (`offer_of`).
A click sends its words as an ordinary chat message; the intake answers each send text in SENDS (INT-tmp46).
"""
from __future__ import annotations

from collections.abc import Mapping

RULE = "INT-tmp45"
#: INT-tmp46: the rule of the intake's answer to a click
ANSWER_RULE = "INT-tmp46"
#: the send text of the one click back to the openings (the stage shows the part again, its openings to mark)
REMARK_SEND = "mark the openings again"
#: every send text this build's ways use - each answered by the intake (agents/intake/message._settle_remark)
SENDS: tuple[str, ...] = (REMARK_SEND,)
#: the key a way is recorded under (a stop's refusal facts, a hex core record, the mesh's quality record)
WAY_KEY = "way_forward"
#: the ladder offer's kind for a way (pipeline/engine_fallback.offer's record)
OFFER_KIND = "way_forward"


def _one_line(text) -> str:
    return " ".join(str(text or "").split())


def click(send: str) -> dict:
    """THE CLICK: {"label", "send"} - the shape application/final_result.next_step_of gives its button in the product
    build (the label is the send text with its first letter a capital; a click sends `send` as the user's message)."""
    said = _one_line(send)
    return {"label": said[:1].upper() + said[1:], "send": said}


def sentence(after: str, send: str = REMARK_SEND, *, before: str = "") -> str:
    """The way's ONE plain sentence, carrying its click as 'reply "<send>"' (what next_step_of reads):
    '<Before>, reply "<send>" <after>.' or 'Reply "<send>" <after>.'"""
    said, tail = _one_line(send), _one_line(after).rstrip(".")
    lead = _one_line(before).rstrip(",. ")
    head = f'{lead[:1].upper()}{lead[1:]}, reply "{said}"' if lead else f'Reply "{said}"'
    return f"{head} {tail}." if tail else f"{head}."


def way(after: str, send: str = REMARK_SEND, *, before: str = "") -> dict:
    """THE WAY FORWARD: {"words": its one sentence, "choices": [its click], "rule"}."""
    return {"words": sentence(after, send, before=before), "choices": [click(send)], "rule": RULE}


def way_of(record) -> dict | None:
    """The way a record carries (under WAY_KEY, or the record itself when it is one), checked: one sentence and one
    click whose send text is answered (SENDS); None otherwise."""
    if not isinstance(record, Mapping):
        return None
    inner = record.get(WAY_KEY)
    got: Mapping = inner if isinstance(inner, Mapping) else record
    words = _one_line(got.get("words"))
    choices = [c for c in got.get("choices") or () if isinstance(c, Mapping)]
    if not words or len(choices) != 1:
        return None
    send = _one_line(choices[0].get("send"))
    if send not in SENDS or f'"{send}"' not in words:
        return None
    return {"words": words, "choices": [click(send)], "rule": str(got.get("rule") or RULE)}


def offer_of(record, *, optional: bool = False) -> dict | None:
    """The ladder's one offer for a way (pipeline/engine_fallback.offer's record: kind, engine, same_contract, changes,
    reply, text): its text the way's sentence, so the result's closing ends with it and the product build's
    next_step_of draws its button. `optional` for a delivered mesh (improvement_offer's). None with no way."""
    w = way_of(record)
    if w is None:
        return None
    send = w["choices"][0]["send"]
    return {"kind": OFFER_KIND, "engine": "", "same_contract": False, "changes": [], "reply": send,
            "text": w["words"], "rule": RULE, **({"optional": True} if optional else {})}


def answered_send(text: str) -> str:
    """INT-tmp46: the send text a message is - a click on a way, or the same words typed - else "". Case, spacing and a
    closing full stop or exclamation mark do not count."""
    said = _one_line(text).lower().rstrip(".!").strip()
    return said if said in SENDS else ""


__all__ = ["ANSWER_RULE", "OFFER_KIND", "REMARK_SEND", "RULE", "SENDS", "WAY_KEY", "answered_send", "click",
           "offer_of", "sentence", "way", "way_of"]
