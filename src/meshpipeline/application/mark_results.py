# Responsibility: THE RESULT'S ROW FOR EACH MARK of a change sent back from a finished mesh (docs/RULES.md VER-mark12): where the mark is, what it asked, whether it was done, partly done or not done, the plain line that says so, and the numbers measured there before and after - one row per mark, in mark order, for the screen to show beside each mark.
# Boundaries: reads only what the run already left - the notes' marks (contracts/user_notes.mark_of), the workspace's mark_results.json (engines/mark_rework) and the result's own "From your notes" lines; it measures nothing and changes nothing. Never raises.
# Collaborates with: application/pipeline_run (puts the rows in the final result), engines/mark_rework (the flow meshes' rows), engines/fea_part_sizes (the solid and shell routes' size lines).
"""ONE ROW PER MARK (VER-mark12).

{"ordinal": n, "where": {"center_m", "radius_m", "faces": [labels]},
 "asked": {"kind", "size_mm", "metric", "words"},
 "status": "done" | "partly" | "not_done", "said": plain words,
 "measured": [{"what", "before", "after", "unit"}], "why_not": plain words when not done}

Only the marks of THIS change are rows (a change of a change carries the earlier marks' notes too; those were the last
run's)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

RULE = "VER-mark12"
STATUSES = ("done", "partly", "not_done")


def _marks(state: Mapping) -> list[tuple[dict, dict]]:
    from meshpipeline.contracts.user_notes import mark_of
    got = [(dict(n), mark_of(n)) for n in state.get("user_notes") or () if isinstance(n, Mapping) and mark_of(n)]
    if not got:
        return []
    latest = got[-1][0].get("change_of")
    return [(n, m) for n, m in got if n.get("change_of") == latest]


def _asked(m: Mapping, n: Mapping) -> dict:
    ask = m.get("ask") or {}
    out = {"kind": ask.get("kind") or "look", "words": str(n.get("text") or "")}
    for k in ("size_mm", "metric", "factor", "layers", "layers_more", "first_mm"):
        if ask.get(k) not in (None, ""):
            out[k] = ask[k]
    return out


def _fea_line(lines: list[str], labels: list[str], kind: str) -> str:
    for ln in lines:
        low = ln.lower()
        if kind in ("finer", "coarser", "size") and ("elements at" in low or "cells at" in low) and \
                any(lb and lb.lower() in low for lb in labels):
            return ln
    return ""


def rows(state: Mapping, *, remarks: list[str] | None = None) -> list[dict]:
    """VER-mark12: the result's rows for the marks of this change (see the module); [] when the run had none."""
    try:
        marks = _marks(state or {})
        if not marks:
            return []
        from meshpipeline.engines.mark_rework import read_results
        ws = str((state or {}).get("openfoam_workspace") or "")
        done = read_results(ws) if ws else []
        lines = [str(x) for x in (remarks if remarks is not None else (state or {}).get("notes_remarks") or [])]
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
