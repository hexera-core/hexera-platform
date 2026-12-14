# Responsibility: THE RESULT'S ROW FOR EACH MARK of a change sent back from a finished mesh (docs/RULES.md VER-mark12): where the mark is, what it asked, whether it was done, partly done or not done, the plain line that says so, and the numbers measured there before and after - one row per mark, in mark order, for the screen to show beside each mark.
# Boundaries: reads only what the run already left - the notes' marks (contracts/user_notes.mark_of), the workspace's mark_results.json (engines/mark_rework) and the result's own "From your notes" lines; it measures nothing and changes nothing. Never raises.
# Collaborates with: application/pipeline_run (puts the rows in the final result), engines/mark_rework (the flow meshes' rows), engines/fea_part_sizes (the solid and shell routes' size lines).
"""ONE ROW PER MARK (VER-mark12).

{"ordinal": n, "where": {"center_m", "radius_m", "faces": [labels]},
 "asked": {"kind", "size_mm", "metric", "words"},
 "status": "done" | "partly" | "not_done", "said": plain words,
 "measured": [{"what", "before", "after", "unit"}], "why_not": plain words when not done,
 "try": what the user can try when not (fully) done, "elsewhere": {"said", "moved", "measured", "elements"} - what the
 run measured away from the marks (VER-mark23), only when it measured it}

VER-mark24: each sentence once, as a sentence (capital, full stop); the reason only when the line does not hold it.

Only the marks of THIS change are rows (a change of a change carries the earlier marks' notes too; those were the last
run's). A change sent with words and no mark ("make the mesh a bit finer overall") is one row of its own, ordinal 0:
{"ordinal": 0, "where": {"whole": true, "faces": []}, "asked": {"kind": "words", "words"}, "status", "said",
"measured": []} - the screen said nothing of such a change (10 Dec)."""
from __future__ import annotations

import re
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
    told = _told(state)
    if told:
        # VER-any4: what the words set in the model, each with its own status (next best is "partly", never "done")
        row.update(_from_told(told, said))
    elif said:
        row.update(status="done", said=" ".join(said))
    else:
        row.update(status="not_done", said="", why_not="Nothing in this run acted on these words.")
    return [_tidy(row)]


def _told(state: Mapping, words: str = "") -> list[dict]:
    """VER-any4: the rows the change's reading told (application/change_spec), those quoting `words` when given."""
    try:
        from meshpipeline.application.change_spec import told_rows
        rows = told_rows(str(state.get("openfoam_workspace") or ""))
    except Exception:  # noqa: BLE001 - none read
        return []
    if not words:
        return rows
    w = " ".join(words.lower().split())
    return [r for r in rows if (q := " ".join(str(r.get("quote") or "").lower().split())) and (q in w or w in q)]


def _from_told(told: list[dict], said: list[str]) -> dict:
    """The status, line and reason of a row from the change's told rows (and the other "You asked for" lines)."""
    st = [str(r.get("status") or "not_done") for r in told]
    status = "done" if all(s == "done" for s in st) else "not_done" if all(s == "not_done" for s in st) else "partly"
    lines = list(dict.fromkeys([*said, *(str(r.get("said") or "") for r in told)]))
    out: dict[str, Any] = {"status": status, "said": " ".join(x for x in lines if x)}
    why = [str(r.get("why") or "") for r in told if r.get("status") != "done" and r.get("why")]
    if why:
        out["why_not"] = _once(why)
    return out


def _asked(m: Mapping, n: Mapping) -> dict:
    ask = m.get("ask") or {}
    out = {"kind": ask.get("kind") or "look", "words": str(n.get("text") or "")}
    for k in ("size_mm", "metric", "factor", "layers", "layers_more", "first_mm", "intent", "understood", "by"):
        if ask.get(k) not in (None, ""):
            out[k] = ask[k]
    return out


def _labels(n: Mapping) -> list[str]:
    return [str(f.get("label") or f.get("id") or "") for f in n.get("faces") or () if isinstance(f, Mapping)]


#: VER-mark36: the honest sentence of a mark asked finer or coarser whose change was not measured on both meshes
UNMEASURED = ("The size the last mesh had there could not be measured against this one, so the change is not "
              "confirmed.")


def _unconfirmed(row: dict, *, local: bool = False) -> None:
    """VER-mark36: a mark asked finer or coarser is "done" only with a measured change the way it asked - its size
    measured before and after, moved by mark_measure.CHANGED_SHARE or more that way. Done without one is "partly",
    with the honest sentence. A change made on the delivered mesh itself (`local`, engines/fea_local_rework) is judged
    by its own measures there. In place."""
    kind = str((row.get("asked") or {}).get("kind") or "")
    if local or row.get("status") != "done" or kind not in ("finer", "coarser"):
        return
    from meshpipeline.engines.mark_measure import judge
    for x in row.get("measured") or ():
        if not isinstance(x, Mapping):
            continue
        what = str(x.get("what") or "").lower()
        sized = str(x.get("unit") or "") == "mm" or any(w in what for w in ("size", "cell", "edge"))
        try:
            if sized and x.get("before") and x.get("after") and \
                    judge(float(x["before"]), float(x["after"]), kind) == "changed":
                return
        except (TypeError, ValueError):
            continue
    row["status"] = "partly"
    row["why_not"] = UNMEASURED


_CHANGED_LINE = re.compile(r"the last mesh had about ([\d.]+) mm there; this one has about ([\d.]+) mm", re.I)
_KEPT_LINE = re.compile(r":\s*(?:not changed|it moved the other way)\b", re.I)


def _line_status(line: str, kind: str) -> dict:
    """VER-mark36: the status a measured change line gives a mark (engines/mark_measure.change_words): done with its two
    numbers when they moved the way asked; not done when it says the size did not change or went the other way;
    otherwise (not measured, not confirmed, or no measure in it) partly, with the honest sentence."""
    from meshpipeline.engines.mark_measure import judge
    got = _CHANGED_LINE.search(line)
    if got:
        try:
            before, after = float(got.group(1).rstrip(".")), float(got.group(2).rstrip("."))
        except ValueError:
            before = after = 0.0
        if before and after and kind in ("finer", "coarser") and judge(before, after, kind) == "changed":
            return {"status": "done", "measured": [{"what": "element size at the mark", "before": before,
                                                    "after": after, "unit": "mm"}]}
    if _KEPT_LINE.search(line):
        return {"status": "not_done", "measured": []}
    return {"status": "partly", "measured": [], "why_not": UNMEASURED}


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
            return _with_elsewhere(state or {}, _words_row(state or {}, lines))
        from meshpipeline.engines.mark_rework import read_results
        ws = str((state or {}).get("openfoam_workspace") or "")
        done = read_results(ws) if ws else []
        out = []
        for n, m in marks:
            k = int(m.get("ordinal") or 0)
            labels = _labels(n)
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
                row["said"] = _once([str(r.get("said") or "") for r in mine])
                row["measured"] = [x for r in mine for x in r.get("measured") or ()]
                # VER-mark24: a mark changed on the delivered mesh (engines/fea_local_rework) says why it was made only
                # in part too, and what to try in its own words
                why = [str(r.get("why") or "") for r in mine if r.get("why") and (
                    r.get("status") == "not_done" or (r.get("status") == "partly" and r.get("local")))]
                if why:
                    row["why_not"] = _once(why)
                tip = next((str(r["try"]) for r in mine if r.get("local") and r.get("try")), "")
                if tip:
                    row["try"] = tip
                _unconfirmed(row, local=any(r.get("local") for r in mine))
            elif row["asked"]["kind"] == "words" and _told(state or {}, str(n.get("text") or "")):
                # VER-any4: a mark whose words were read into the model: what each thing they set became
                row.update(_from_told(_told(state or {}, str(n.get("text") or "")), []), measured=[])
            else:
                # VER-mark36: a line is this mark's only when its faces are this mark's alone (two marks on faces of
                # the same name cannot be told apart by a line), and it is "done" only when it says a measured change
                # the way asked (mark_measure.change_words) - never a line that says it was not measured
                others = {lb for n2, _m2 in marks if n2 is not n for lb in _labels(n2)}
                said = _fea_line(lines, labels, row["asked"]["kind"]) if not set(labels) & others else ""
                if said:
                    row.update(_line_status(said, str(row["asked"]["kind"])), said=_sentence(said))
                else:
                    row.update(status="not_done", said="", measured=[], why_not=NOT_ACTED)
            # VER-any6: what the model understood at the mark said first; words it could map to nothing said so
            from meshpipeline.application.mark_intent import with_understood
            with_understood(row, m.get("ask") if isinstance(m.get("ask"), Mapping) else None)
            out.append(_tidy(row))
        return _with_elsewhere(state or {}, out)
    except Exception:  # noqa: BLE001 - best effort (NOTE-3)
        return []


# ----------------------------------------------------------------------------------------- the words ----
#: VER-mark24: a "Not done" row's one plain reason when no step said why
NOT_ACTED = "Nothing in this run acted on this mark."
#: VER-mark24: what the user can try after a "Not done" or "Partly done", by what the mark asked
#: (finer, coarser, even: said with an example size worked out from the size measured there - try_words; these are the
#: tips when nothing was measured)
TRY = {"finer": "You can try typing a size in mm here.",
       "size": 'You can try a different size here, or mark a smaller spot.',
       "coarser": "You can try typing a size in mm for this face.",
       "quality": 'You can try "finer here": smaller elements there usually have better shapes.',
       "layers": "You can try saying how many layers or how thin the first one should be, in mm.",
       "even": "You can try a size in mm here, or mark a larger area so the size has room to blend.",
       "smooth": "You can try marking a larger area, so the size has more room to change gently.",
       "words": "You can try saying it again with a size or a place, or mark the spot on the part."}


#: VER-mark24: the size a "try" example suggests, from the size measured there now - twice it for coarser, half it for
#: finer, the same for an even blend (a fixed "16 mm on this face" was said beside a 0.17 mm face 5 mm wide: dev, 14 Dec)
TRY_STEP = {"coarser": 2.0, "finer": 0.5, "even": 1.0}


def _now_mm(row: Mapping) -> float | None:
    """The size measured at a mark now (else before), in mm, from the row's own measures; None when none is."""
    for x in row.get("measured") or ():
        if not isinstance(x, Mapping) or str(x.get("unit") or "") != "mm":
            continue
        for k in ("after", "before"):
            v = x.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                return float(v)
    return None


def try_words(kind: str, row: Mapping) -> str:
    """VER-mark24: what the user can try after a "Not done" or "Partly done" row, with an example size worked out
    from the size measured there (TRY_STEP); the same tip without a number when none was measured."""
    now = _now_mm(row) if kind in TRY_STEP else None
    if not now:
        return TRY.get(kind, TRY["words"])
    from meshpipeline.engines.mark_measure import _g
    mm = _g(now * TRY_STEP[kind])
    if kind == "coarser":
        return f'You can try typing a size here, for example "{mm} mm on this face".'
    if kind == "finer":
        return f'You can try typing a size here, for example "{mm} mm here".'
    return f'You can try a size here, for example "{mm} mm here", or mark a larger area so the size has room to blend.'


def _sentence(s: str) -> str:
    """One sentence as a person writes it: capital first letter, a full stop at the end."""
    s = " ".join(str(s or "").split()).strip().rstrip(";,")
    if not s:
        return ""
    s = s[:1].upper() + s[1:]
    return s if s.endswith((".", "!", "?")) else s + "."


def _clauses(s: str) -> list[str]:
    """A line's "; "-separated clauses, never split inside brackets."""
    out, depth, cur = [], 0, ""
    i = 0
    while i < len(s):
        ch = s[i]
        depth += (ch == "(") - (ch == ")")
        if depth <= 0 and s.startswith("; ", i):
            out.append(cur)
            cur, i = "", i + 2
            continue
        cur += ch
        i += 1
    return [*out, cur]


def _once(parts: list[str]) -> str:
    """The parts of several steps' lines, each said once (two steps that say the same place gave the row every
    sentence twice, c5 10 Dec), as sentences."""
    seen: list[str] = []
    for p in parts:
        for piece in _clauses(str(p or "")):
            t = _sentence(piece)
            if t and t.lower() not in (x.lower() for x in seen):
                seen.append(t)
    return " ".join(seen)


def _tidy(row: dict) -> dict:
    """VER-mark24: a row says each thing once - the reason only when the line does not already hold it - and a row
    that is not done says what the user can try."""
    said = _sentence(row.get("said") or "") if "said" in row else ""
    why = _sentence(row.get("why_not") or "")
    if why and said and (why.rstrip(".").lower() in said.lower() or said.rstrip(".").lower() in why.lower()):
        why = "" if why.rstrip(".").lower() in said.lower() else why
        if not why:
            row.pop("why_not", None)
    if "said" in row:
        row["said"] = said
    if why:
        row["why_not"] = why
    if row.get("status") in ("not_done", "partly"):
        kind = str((row.get("asked") or {}).get("kind") or "words")
        row["try"] = row.get("try") or try_words(kind, row)
    else:
        row.pop("try", None)
    return row


def _with_elsewhere(state: Mapping, out: list[dict]) -> list[dict]:
    """VER-mark23: every row carries what the run measured AWAY from the marks (engines/mark_measure.elsewhere), when it
    measured it; nothing is said of elsewhere unmeasured."""
    if not out:
        return out
    from meshpipeline.engines.mark_measure import read_elsewhere
    ew = read_elsewhere(str(state.get("openfoam_workspace") or ""))
    if ew:
        for r in out:
            r["elsewhere"] = {"said": ew["said"], "moved": bool(ew.get("moved")), "measured": bool(ew.get("measured")),
                              "elements": ew.get("elements")}
    return out


__all__ = ["RULE", "STATUSES", "rows"]
