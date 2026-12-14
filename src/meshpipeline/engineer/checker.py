# Responsibility: The separate checker: a different model call that marks each locked acceptance line pass or fail with its measured number, from the user's exact words, the engineer's stated plan and pictures of the mesh.
# Boundaries: it judges only the locked lines (extra lines are dropped, never added to the bar). When the model cannot
#             be reached, the measured numbers against their bars stand in, and the run says so.
# Collaborates with: engineer/session.py (calls it on the mesh about to be delivered), engineer/prompts.py, engineer/ports.py.
from __future__ import annotations

import json
from typing import Any

from meshpipeline.engineer import acceptance as ACC
from meshpipeline.engineer import prompts as PR
from meshpipeline.engineer import tools as TL


async def judge(port, *, said: list[str], plan_message: str, lines: list[dict[str, Any]],
                measured: dict[str, Any], before: dict[str, Any] | None, pictures: list[str]) -> dict[str, Any]:
    """{'verdicts': {line id: bool}, 'notes': {id: str}, 'measured': {...}, 'summary': str, 'by': 'checker'|'numbers'}"""
    rows = []
    for ln in lines:
        rows.append({**ln, "measured": measured.get(ln["id"]),
                     "inside_its_bar": ACC.within(ln, measured.get(ln["id"])),
                     **({"before": before.get(ln["id"])} if before and ln["id"] in before else {})})
    content: list[dict[str, Any]] = [{"type": "text", "text": (
        "The user's exact words (oldest first):\n" + "\n".join(f"- {s}" for s in said)
        + f"\n\nThe engineer's stated plan:\n{plan_message}"
        + "\n\nThe locked acceptance list with the measured numbers:\n" + json.dumps(rows, indent=1)
        + "\n\nPictures of the mesh follow (coloured by element size).")}]
    for url in pictures:
        content.append({"type": "image_url", "image_url": {"url": url}})
    messages = [{"role": "system", "content": PR.CHECKER}, {"role": "user", "content": content}]
    ids = {ln["id"] for ln in lines}
    fallback: dict[str, Any] = {"verdicts": {ln["id"]: bool(ACC.within(ln, measured.get(ln["id"])) is not False) for ln in lines},
                "notes": {}, "measured": measured, "by": "numbers",
                "summary": "The checker could not be reached; the measured numbers against their bars stand in."}
    for _attempt in range(2):
        try:
            reply = await port(messages, TL.CHECKER)
        except Exception as exc:      # noqa: BLE001 - an unreachable checker never ends the run
            fallback["summary"] += f" ({type(exc).__name__})"
            return fallback
        if not reply.ok:
            return fallback
        call = next((c for c in reply.tool_calls if c.name == "verdict"), None)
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
            notes[lid] = "not judged by the checker; the measured number against its bar stands in"
        return {"verdicts": verdicts, "notes": notes, "measured": measured, "checker_said": said_measured,
                "summary": str(args.get("summary") or ""), "by": "checker"}
    return fallback
