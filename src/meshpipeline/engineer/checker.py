# Responsibility: The review pass: the same model in a separate call with a fresh context built from the job record, that marks each locked checklist line pass or fail with its measured number, and names anything clearly broken the list missed (with where and a number).
# Boundaries: it judges only the locked lines and clearly broken things; it may not add wishes. A broken item without a
#             place and a number is dropped. When the model cannot be reached, the measured numbers against their bars
#             stand in, and the run says so.
# Collaborates with: engineer/session.py (builds the review's input from the record and calls it on the mesh about to be delivered), engineer/prompts.py, engineer/ports.py.
from __future__ import annotations

import json
from typing import Any

from meshpipeline.engineer import acceptance as ACC
from meshpipeline.engineer import prompts as PR
from meshpipeline.engineer import tools as TL


def _broken(rows: Any) -> list[dict[str, Any]]:
    """Clearly broken things the list missed: kept only with a place and a number."""
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        what, where, num = str(r.get("what") or "").strip(), str(r.get("where") or "").strip(), r.get("number")
        if not what or not where or not isinstance(num, int | float) or isinstance(num, bool):
            continue
        out.append({"what": what, "where": where, "number": num, "unit": str(r.get("unit") or "")})
    return out


#: the most looks the review takes before its verdict
LOOKS = 2


async def judge(port, *, review: dict[str, Any], lines: list[dict[str, Any]], measured: dict[str, Any],
                look=None, pictures: list[str] | None = None) -> dict[str, Any]:
    """{'verdicts': {line id: bool}, 'notes': {id: str}, 'broken': [...], 'measured': {...}, 'summary': str,
    'by': 'checker'|'numbers'}. `review` is the record's facts for this build (the user's words, the plan said, the
    mesh's numbers, the worst elements, the bad spots measured on it); `lines` the locked checklist. THE REVIEW
    CHOOSES ITS OWN PICTURES (Areen, 16 Dec): `look(show)` draws the views it asks for ([data URL], {views...}) -
    it looks at least once before its verdict when it can."""
    rows = [{**ln, "measured": measured.get(ln["id"]), "inside_its_bar": ACC.within(ln, measured.get(ln["id"]))}
            for ln in lines]
    content: list[dict[str, Any]] = [{"type": "text", "text": (
        "THE JOB RECORD for this review (read from the record, not from the engineer's thread):\n"
        + json.dumps(review, indent=1, default=str)
        + "\n\nTHE LOCKED CHECKLIST with the measured numbers:\n" + json.dumps(rows, indent=1, default=str)
        + ("\n\nLook at the mesh first with look_views (the spots above, the places named, the places this part "
           "needs, a whole view or two), then give the verdict." if look is not None else ""))}]
    for url in pictures or []:
        content.append({"type": "image_url", "image_url": {"url": url}})
    messages = [{"role": "system", "content": PR.CHECKER}, {"role": "user", "content": content}]
    ids = {ln["id"] for ln in lines}
    fallback: dict[str, Any] = {
        "verdicts": {ln["id"]: bool(ACC.within(ln, measured.get(ln["id"])) is not False) for ln in lines},
        "notes": {}, "broken": [], "measured": measured, "by": "numbers",
        "summary": "The review could not be reached; the measured numbers against their bars stand in."}
    looks = 0
    for _attempt in range(2 + LOOKS):
        tools = TL.CHECKER + ([TL.CHECKER_LOOK] if look is not None and looks < LOOKS else [])
        try:
            reply = await port(messages, tools)
        except Exception as exc:      # noqa: BLE001 - an unreachable review never ends the run
            fallback["summary"] += f" ({type(exc).__name__})"
            return fallback
        if not reply.ok:
            return fallback
        seen = next((c for c in reply.tool_calls if c.name == "look_views"), None)
        if seen is not None and look is not None and looks < LOOKS:
            looks += 1
            try:
                show = json.loads(seen.arguments or "{}").get("show") or []
            except json.JSONDecodeError:
                show = []
            try:
                urls, got = look(show)
            except Exception as exc:      # noqa: BLE001 - a look less, never a review less
                urls, got = [], {"refused": f"the views could not be drawn ({type(exc).__name__})"}
            messages.append({"role": "assistant", "content": f"(looking at: {json.dumps(show, default=str)})"})
            messages.append({"role": "user", "content": [{"type": "text", "text": json.dumps(got, default=str)},
                                                         *[{"type": "image_url", "image_url": {"url": u}}
                                                           for u in urls]]})
            continue
        call = next((c for c in reply.tool_calls if c.name == "verdict"), None)
        if call is not None and look is not None and looks == 0:
            looks = LOOKS - 1           # one nudge, then its verdict stands
            messages.append({"role": "assistant", "content": reply.assistant_text or "(verdict without a look)"})
            messages.append({"role": "user", "content": "Look at the mesh first (look_views), then the verdict."})
            continue
        if call is None:
            messages.append({"role": "assistant", "content": reply.assistant_text or None})
            messages.append({"role": "user", "content": "Answer with the verdict tool, one entry per locked line."})
            continue
        try:
            args = json.loads(call.arguments or "{}")
        except json.JSONDecodeError:
            continue
        verdicts, notes, said_measured = {}, {}, {}
        for row in args.get("lines") or []:
            lid = str(row.get("id") or "")
            if lid not in ids:
                continue          # no new wishes: a line that was not locked is not part of the bar
            verdicts[lid] = bool(row.get("pass"))
            notes[lid] = str(row.get("note") or "")
            said_measured[lid] = row.get("measured")
        for lid in ids - set(verdicts):
            ln = next(x for x in lines if x["id"] == lid)
            verdicts[lid] = bool(ACC.within(ln, measured.get(lid)) is not False)
            notes[lid] = "not judged by the review; the measured number against its bar stands in"
        # a locked line with a number is never passed against its own measurement: the number decides it
        for ln in lines:
            if ACC.within(ln, measured.get(ln["id"])) is False and verdicts.get(ln["id"]):
                verdicts[ln["id"]] = False
                notes[ln["id"]] = (notes.get(ln["id"]) or "") + " (the measured number is outside its bar)"
        return {"verdicts": verdicts, "notes": notes, "broken": _broken(args.get("broken")), "measured": measured,
                "checker_said": said_measured, "summary": str(args.get("summary") or ""), "by": "checker"}
    return fallback
