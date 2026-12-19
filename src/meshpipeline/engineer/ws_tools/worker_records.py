# Responsibility: THE LEAD OPUS OPENS ANY WORKER'S WHOLE RECORD AND PICTURES (Areen, 18 Dec: the lead of a family or a
#   study sees everything its workers found): look_worker, for any build of the part's studies and families, any time,
#   with no cap - the worker's whole record (every measured number, every bad spot, every try, what it fixed and left,
#   the review's verdicts, its reports, every look) and any or all of its pictures, shown to Opus as a look's are.
# Owns: the look_worker tool (role lead, talk and running) and the prompt line that tells the lead it can look.
# Boundaries: reads only what application/worker_records kept under the study; never builds, judges or changes a
#   study. A build with no record, or a picture that cannot be read, is said in plain words.
# Collaborates with: engineer/ws_registry.py (tool, prompt), application/worker_records.py (the record and pictures),
#   application/study_lead.py (which study and builds the part has), engineer/session.py (shows the pictures).
from __future__ import annotations

from typing import Any

from meshpipeline.application import study_lead as LEAD
from meshpipeline.application import worker_records as WR
from meshpipeline.engineer import ws_registry as REG

LOOK_WORKER = {"type": "function", "function": {
    "name": "look_worker",
    "description": "Open what a study's or a family's worker found, for any of its builds, whenever you want and as "
                   "often as you want: its whole record (every measured number, every bad spot with where it is, "
                   "every try with what it fixed and what it left, the review's verdicts, its report to you and to "
                   "the user, every look it took) and its pictures, shown to you as your own looks are. pictures: the "
                   "names to show (from the round table or the record); left out, every picture of the build.",
    "parameters": {"type": "object", "properties": {
        "study": {"type": "string", "description": "the study's id; left out, this part's open or latest study"},
        "builds": {"type": "array", "items": {"type": "integer"}, "description": "the build numbers (#n) to open"},
        "show": {"type": "string", "enum": ["both", "record", "pictures"],
                 "description": "the record, the pictures, or both (left out: both)"},
        "pictures": {"type": "array", "items": {"type": "string"},
                     "description": "picture names to show; left out: all of them"}},
        "required": ["builds"]}}}


def _study(session: Any, study_id: str | None) -> dict[str, Any]:
    """The study named (it must be this part's), else the part's open study, else its latest one."""
    sid = str(session.session_id)
    if study_id:
        return LEAD.current_study(sid, study_id)
    try:
        return LEAD.current_study(sid)
    except LEAD.Refused:
        ids = LEAD.session_state(sid)["studies"]
        if not ids:
            raise
        return LEAD.get_study(ids[-1])


def _ints(v: Any) -> list[int]:
    out = []
    for x in v if isinstance(v, list) else [v]:
        try:
            out.append(int(str(x).lstrip("#")))
        except (TypeError, ValueError):
            continue
    return out


@REG.tool(LOOK_WORKER, lists=("talk", "look", "running"), roles=("lead",))
def look_worker(session: Any, args: dict[str, Any]) -> Any:
    """The record and pictures of the builds asked for, as kept under the study: ({record per build}, [data URLs])."""
    try:
        study = _study(session, args.get("study") or None)
    except LEAD.Refused as exc:
        return {"refused": str(exc)}
    sid = str(study["id"])
    ours = {int(b.get("number")) for b in LEAD.study_builds(study) if b.get("number") is not None}
    want = _ints(args.get("builds"))
    if not want:
        return {"refused": "give builds: the build numbers to open (#n in the round table)"}
    show = str(args.get("show") or "both")
    names = [str(n) for n in args.get("pictures") or [] if str(n).strip()]
    out: dict[str, Any] = {"look": f"workers {', '.join(f'#{n}' for n in want)}", "study": sid, "builds": {}}
    urls: list[str] = []
    shown: list[str] = []
    for n in want:
        if n not in ours:
            out["builds"][f"#{n}"] = {"not_found": f"#{n} is not a build of the study \u201c{study.get('name')}\u201d"}
            continue
        rec = WR.read_record(sid, n)
        if rec is None:
            out["builds"][f"#{n}"] = {"not_kept": "no record was kept for this build (its worker did not run "
                                                  "or did not finish)"}
            continue
        pics = list(rec.get("pictures") or [])
        row: dict[str, Any] = dict(rec) if show in ("both", "record") else {
            "delivered": rec.get("delivered"), "pictures": pics}
        if show in ("both", "pictures"):
            pick = [p for p in pics if not names or p.get("name") in names or p.get("look") in names
                    or str(p.get("name", "")).rsplit(".", 1)[0] in names]
            missing = []
            for p in pick:
                data = WR.picture_data(sid, n, str(p.get("name")))
                if data is None:
                    missing.append(str(p.get("name")))
                    continue
                urls.append(data)
                shown.append(f"#{n} {p.get('name')} ({p.get('caption') or WR.caption(p)})")
            if missing:
                row["pictures_not_read"] = missing
            if names and not pick:
                row["pictures_not_found"] = names
        out["builds"][f"#{n}"] = row
    if shown:
        out["pictures_shown_in_order"] = shown
    return out, urls


REG.prompt("""WORKERS' RECORDS. In a family or a study every worker's whole record and every picture it drew are
kept: what it measured, every bad spot, every try, what it fixed and what it left, the review's verdicts, its reports.
The round table lists them per build. look_worker opens any of them, for any build, any time, as often as you like:
look before you judge a build, pick the best, or say what a worker could not fix.""")


__all__ = ["LOOK_WORKER", "look_worker"]
