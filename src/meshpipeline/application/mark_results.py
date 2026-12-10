# Responsibility: THE RESULT'S ROW FOR EACH MARK of a change sent back from a finished mesh (docs/RULES.md VER-mark12): where the mark is, what it asked, whether it was done, partly done or not done, the plain line that says so, and the numbers measured there before and after - one row per mark, in mark order, for the screen to show beside each mark.
# Boundaries: reads only what the run already left - the notes' marks (contracts/user_notes.mark_of), the workspace's mark_results.json (engines/mark_rework) and the result's own "From your notes" lines; it measures nothing and changes nothing. Never raises.
# Collaborates with: application/pipeline_run (puts the rows in the final result), engines/mark_rework (the flow meshes' rows), engines/fea_part_sizes (the solid and shell routes' size lines).
"""ONE ROW PER MARK (VER-mark12).

{"ordinal": n, "where": {"center_m", "radius_m", "faces": [labels]},
 "asked": {"kind", "size_mm", "metric", "words"},
 "status": "done" | "partly" | "not_done", "said": plain words,
 "measured": [{"what", "before", "after", "unit"}], "why_not": plain words when not done}

Only the marks of THIS change are rows (a change of a change carries the earlier marks' notes too; those were the last
run's). A change sent with words and no mark ("make the mesh a bit finer overall") is one row of its own, ordinal 0:
{"ordinal": 0, "where": {"whole": true, "faces": []}, "asked": {"kind": "words", "words"}, "status", "said",
"measured": []} - the screen said nothing of such a change (10 Dec)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

RULE = "VER-mark12"
STATUSES = ("done", "partly", "not_done")
#: the lead every result line for an ask the user made starts with ("You asked for finer elements on your part: ...")
ASKED_LEAD = "you asked for"


def _latest_change(state: Mapping) -> str:
    """The job THIS run's change was sent from: the last note that carries one; '' for a run that is no change."""
    jobs = [str(n.get("change_of")) for n in state.get("user_notes") or () if isinstance(n, Mapping)
            and n.get("change_of")]
    return jobs[-1] if jobs else ""


def _marks(state: Mapping) -> list[tuple[dict, dict]]:
    from meshpipeline.contracts.user_notes import mark_of
    got = [(dict(n), mark_of(n)) for n in state.get("user_notes") or () if isinstance(n, Mapping) and mark_of(n)]
    if not got:
        return []
    latest = _latest_change(state) or got[-1][0].get("change_of")
    return [(n, m) for n, m in got if n.get("change_of") == latest]


def _words_row(state: Mapping, lines: list[str]) -> list[dict]:
    """The row of a change sent with words and no mark: what was asked, and the result's own lines for the asks it
    holds ("You asked for finer elements on your part: its own size is halved, from 13.8 mm to 6.91 mm; ...").
    [] when this run is no change, or its change had marks."""
    latest = _latest_change(state)
    if not latest:
        return []
    words = [" ".join(str(n.get("text") or "").split()) for n in state.get("user_notes") or ()
             if isinstance(n, Mapping) and str(n.get("change_of") or "") == latest]
    words = [w for w in words if w]
    if not words:
        return []
    said = [ln for ln in lines if ln.strip().lower().startswith(ASKED_LEAD)]
    row: dict[str, Any] = {"ordinal": 0, "where": {"whole": True, "faces": []},
                           "asked": {"kind": "words", "words": "; ".join(words)}, "measured": []}
    if said:
        row.update(status="done", said=" ".join(said))
    else:
        row.update(status="not_done", said="", why_not="no step of this run said it acted on these words")
    return [row]


def _asked(m: Mapping, n: Mapping) -> dict:
    ask = m.get("ask") or {}
    out = {"kind": ask.get("kind") or "look", "words": str(n.get("text") or "")}
    for k in ("size_mm", "metric", "factor", "layers", "layers_more", "first_mm"):
        if ask.get(k) not in (None, ""):
            out[k] = ask[k]
    return out


def _fea_line(lines: list[str], labels: list[str], kind: str) -> str:
    from meshpipeline.cad.part_words import face_said
    # the line names a face by its label, or (cad/part_words.face_said) as the face picker says it to the user
    said = [s.lower() for s in (*labels, *(face_said(lb) for lb in labels)) if s]
    for ln in lines:
        low = ln.lower()
        if kind in ("finer", "coarser", "size") and ("elements at" in low or "cells at" in low) and \
                any(s in low for s in said):
            return ln
    return ""


def rows(state: Mapping, *, remarks: list[str] | None = None) -> list[dict]:
    """VER-mark12: the result's rows for the marks of this change (see the module), or the one row of a change sent
    with words alone; [] when the run is no change."""
    try:
        marks = _marks(state or {})
        lines = [str(x) for x in (remarks if remarks is not None else (state or {}).get("notes_remarks") or [])]
        if not marks:
            return _words_row(state or {}, lines)
        from meshpipeline.engines.mark_rework import read_results
        ws = str((state or {}).get("openfoam_workspace") or "")
        done = read_results(ws) if ws else []
        out = []
        for n, m in marks:
            k = int(m.get("ordinal") or 0)
            labels = [str(f.get("label") or f.get("id") or "") for f in n.get("faces") or ()]
            from meshpipeline.cad.face_map import plain_label
            # VER-mark12: where the change was made, for the screen to ring - the mark's centre and radius, and the
            # faces it lies on (in plain words, and their ids)
            row: dict[str, Any] = {"ordinal": k,
                                   "where": {"center_m": m.get("center_m"), "radius_m": m.get("radius_m"),
                                             "faces": [plain_label(x) for x in labels],
                                             "face_ids": [str(f.get("id") or "") for f in n.get("faces") or ()],
                                             "spot": not m.get("picked")},
                                   "asked": _asked(m, n)}
            mine = [r for r in done if int(r.get("ordinal") or -1) == k]
            if mine:
                st = [str(r.get("status") or "not_done") for r in mine]
                row["status"] = ("done" if all(s == "done" for s in st) else
                                 "not_done" if all(s == "not_done" for s in st) else "partly")
                row["said"] = "; ".join(str(r.get("said") or "") for r in mine if r.get("said"))
                row["measured"] = [x for r in mine for x in r.get("measured") or ()]
                why = [str(r.get("why") or "") for r in mine if r.get("status") == "not_done" and r.get("why")]
                if why:
                    row["why_not"] = "; ".join(why)
            else:
                said = _fea_line(lines, labels, row["asked"]["kind"])
                if said:
                    row.update(status="done", said=said, measured=[])
                else:
                    row.update(status="not_done", said="", measured=[],
                               why_not="no step of this run said it acted at this mark")
            out.append(row)
        return out
    except Exception:  # noqa: BLE001 - best effort (NOTE-3)
        return []


__all__ = ["RULE", "STATUSES", "rows"]
