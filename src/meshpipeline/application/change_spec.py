# Responsibility: VER-any2..4 - the words of a change sent back on a delivered mesh read into the session's model spec at the change run's start (the same reader the intake uses), folded as edits, and each thing they asked told with the result: applied with its number, the next best and why, or not possible yet and the way on.
# Boundaries: reads this run's notes (contracts/user_notes: the ones with this change's `change_of`), the session's spec record (application/model_spec) and the measured facts; writes the record's edits and its per-job reading, and in the workspace the change's rows (FILE) and its result lines (contracts/user_notes.record_remark). It meshes nothing and never fails a run: a reading that cannot be made leaves the run as it was and says so.
# Collaborates with: agents/intake/model_spec_reader + brief_reader (the reader), application/pipeline_run (at_run_start), engines/fea_driver (tell, whole_why), engines/cfd_requirements (tell_flow, absorb), engines/fea_local_rework / engines/shell_mark (no local change when the spec changes), application/mark_results (the rows).
"""ANYTHING SAID ON A DELIVERED MESH IS READ INTO THE MODEL (docs/RULES.md VER-any2..VER-any4).

VER-any2  At the start of a change run the words of THIS change (each note with this run's `change_of`: its text, the
          faces picked, a mark's faces) are read by the intake's own reader against the session's measured facts, once
          per run (kept by job id, so a retry of the same job reads nothing again), and every setting it makes is put
          on the session's spec as an edit - hex, shell, solid or left out for a body or for all, element order, an
          analysis, elements through a wall... ONE OWNER PER SETTING: sizes (the whole mesh, a face, a one-body part),
          layers, the first layer and element counts stay the notes' (engines/mesh_requirements reads them, as it always
          did); the spec reader's readings of them are left out here. A body the change sets nothing for keeps what it
          was made as (a solid run's other bodies are pinned solid). A reading that fails leaves the run as it was, said.
VER-any3  A change that edits the spec re-meshes the whole part: no local change on the delivered mesh, and nothing
          promises "the rest stays as it is".
VER-any4  Each thing said gets its own plain line in the result, led "You asked for ...": applied, with the number built;
          the next best, with why; or not possible yet, with the way on. Never a failed run for it.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from meshpipeline.contracts import model_spec as MS

logger = logging.getLogger(__name__)

RULE_READ = "VER-any2"
RULE_WHOLE = "VER-any3"
RULE_TOLD = "VER-any4"
#: where the run carries the reading (initial state) and where the workspace keeps its rows
STATE_KEY = "change_spec"
FILE = "change_spec.json"
#: the most per-job readings a session keeps (the oldest go first)
MAX_READS = 20
#: the record's key of the per-job readings, and an edit's mark of the change that made it
READS_KEY = "change_reads"
EDIT_TAG = "change"

UNREAD_WORDS = ("Your words could not be read into your model this time ({why}), so this run made only the sizes, "
                "counts and layers they ask. Send them again if something is missing.")
WHOLE_WORDS = "The whole part was meshed again, because what you asked changes how it is meshed."
#: ...as the clause the shell's local route gives for not being used (engines/shell_mark.local_reasons)
WHOLE_CLAUSE = "what you asked changes how the part is meshed, so the whole part was meshed again"
FLOW_WHY = ("a flow mesh is made of its own cells by its mesher - bodies are not shell, solid or hex there, and there "
            "is no element order or analysis")
FLOW_WAY = 'To change the flow mesh, say a size, layers, or the mesher you want (for example "hex core" or "poly").'


# #
# the words of this change
# #

def change_job(notes: Any) -> str:
    """The job this run's change was asked on: the latest note that carries one ("" for a run that is no change)."""
    for n in reversed(list(notes or ())):
        if isinstance(n, Mapping) and n.get("change_of"):
            return str(n["change_of"])
    return ""


def words_of(notes: Any) -> tuple[str, list[dict]]:
    """(the job asked on, the words of THIS change for the reader: [{"text", "faces"?}]). A mark sent with a button and
    no words of its own carries the button's words only - nothing for this reader (the word rules read it). [] when
    the run is no change or the change has no words."""
    from meshpipeline.application.mark_asks import without_cell_words
    job = change_job(notes)
    if not job:
        return "", []
    out: list[dict] = []
    for n in notes or ():
        if not isinstance(n, Mapping) or str(n.get("change_of") or "") != job:
            continue
        mark: Mapping = n["mark"] if isinstance(n.get("mark"), Mapping) else {}
        ask: Mapping = mark["ask"] if isinstance(mark.get("ask"), Mapping) else {}
        if ask and str(ask.get("source") or "") == "button":
            continue
        text = " ".join(str(n.get("text") or "").split())
        if not text:
            continue
        if mark and not without_cell_words(text):
            continue                    # only what the cells should be: the mark's own reader (application/mark_intent)
        faces = [{"id": str(f.get("id")), "label": str(f.get("label") or "")} for f in n.get("faces") or ()
                 if isinstance(f, Mapping) and f.get("id")]
        out.append({"text": text, **({"faces": faces} if faces else {})})
    return job, out


def asks_more_than_sizes(text: Any) -> bool:
    """Whether the words, as the intake's fixed rules read them, ask the model for more than sizes (a body's
    treatment, an element order, an analysis, joints, supports or loads) - then no change is promised as made at the
    marks alone (VER-any3). Pure; never raises."""
    from meshpipeline.application.mark_asks import without_cell_words
    # what the words say of the cells (better shapes, evened out, smoother) is the marks' own ask (VER-any7)
    w = without_cell_words(text)
    if not w:
        return False
    try:
        from meshpipeline.agents.intake import model_spec_reader as R
        # (one body with a face of it picked: "this part", "here" are that body - the cautious reading of any words)
        spec = R.rules_read([{"text": w, "faces": [{"id": "Part_1_Face_1", "label": "Face 1"}]}],
                            {"bodies": [{"id": "Part_1", "name": ""}], "neighbours": []})
    except Exception:  # noqa: BLE001 - unread: the cautious answer
        return True
    return bool(MS.treatments(spec) or MS.per_body(spec, "element_order") or spec.get("analysis")
                or spec.get("connections") or spec.get("constraints") or spec.get("loads") or spec.get("shell_elements"))


# #
# one owner per setting
# #

#: the settings the notes' reader owns (engines/mesh_requirements reads them from the same words, proven on the real
#: console): never set again from the spec reader's reading of a change
NOTES_OWN_OPTIONS = frozenset({"global_size_mm", "layers", "first_layer_mm"})


def kept_path(path: str, *, about: str = "", bodies: int = 1) -> bool:
    """Whether a setting the spec reader made from a change's words is put on the spec (VER-any2's one owner): body
    treatments, orders, materials and walls, the analysis, joints, supports, loads, shell elements and the counts
    across a wall or passage are; sizes, layers and the first layer are the notes' - except a size said for one body
    of several (a "part" row), which only the spec can place."""
    p = [x for x in str(path or "").split(".") if x]
    if not p:
        return False
    if p[0] == "bodies" and len(p) == 3:
        if p[2] == "size_mm":
            return about == "part" and bodies > 1
        return p[2] in ("treatment", "element_order", "material", "thickness_mm")
    if p[0] == "faces":
        return False
    if p[0] == "options" and len(p) == 2:
        return p[1] not in NOTES_OWN_OPTIONS
    return p[0] in ("analysis", "shell_elements", "connections", "constraints", "loads")


def _body_ids(facts: Mapping | None) -> list[str]:
    return [str(b["id"]) for b in (facts or {}).get("bodies") or [] if isinstance(b, Mapping) and b.get("id")]


def _rows_of_rules(read: Mapping, items: Sequence[Mapping]) -> list[dict]:
    """The rules' reading (no model) as rows with settings: its folded fields, each one a row quoting the words."""
    quote = " ".join(str(w.get("text") or "") for w in items)[:MS.MAX_TEXT]
    rows: list[dict] = []
    for pid, b in (read.get("bodies") or {}).items():
        for key in ("treatment", "element_order", "material", "thickness_mm", "size_mm"):
            if isinstance(b, Mapping) and b.get(key) not in (None, ""):
                rows.append({"about": {"kind": "part", "ids": [pid], "name": str(b.get("name") or pid)},
                             "point": str(b.get(key)), "quote": quote, "status": "applied", "why": "",
                             "set": [{"path": f"bodies.{pid}.{key}", "value": b[key]}]})
    for key in ("analysis", "shell_elements", "connections", "constraints", "loads"):
        if read.get(key):
            rows.append({"about": {"kind": "model", "ids": [], "name": ""}, "point": key, "quote": quote,
                         "status": "applied", "why": "", "set": [{"path": key, "value": copy.deepcopy(read[key])}]})
    for key, v in (read.get("options") or {}).items():
        rows.append({"about": {"kind": "model", "ids": [], "name": ""}, "point": key, "quote": quote,
                     "status": "applied", "why": "", "set": [{"path": f"options.{key}", "value": v}]})
    return rows


def rows_of(read: Mapping, items: Sequence[Mapping], facts: Mapping | None) -> list[dict]:
    """The reading's rows that set something this change may set (kept_path), each {quote, point, status, why, about,
    set}; the rows whose settings are all the notes' are left to the notes' own lines."""
    n = len(_body_ids(facts)) or 1
    raw = read.get("brief") if read.get("by") != "rules" else None
    rows = [dict(r) for r in raw or [] if isinstance(r, Mapping)] if raw else _rows_of_rules(read, items)
    out = []
    for r in rows:
        about = str(((r.get("about") or {}) if isinstance(r.get("about"), Mapping) else {}).get("kind") or "")
        sets = [{"path": str(s.get("path")), "value": copy.deepcopy(s.get("value"))} for s in r.get("set") or []
                if isinstance(s, Mapping) and kept_path(str(s.get("path") or ""), about=about, bodies=n)
                and MS.edit_ok(str(s.get("path") or ""), s.get("value"))]
        if not sets or str(r.get("status") or "applied") not in ("applied", "next_best"):
            continue
        out.append({"quote": str(r.get("quote") or "")[:MS.MAX_TEXT], "point": str(r.get("point") or "")[:200],
                    "status": str(r.get("status") or "applied"), "why": str(r.get("why") or "")[:MS.MAX_TEXT],
                    "about": about, "set": sets})
    return out


async def read(notes: Any, facts: Mapping | None, *, session_id: str = "", owner_id: str = "",
               use_model: bool = True, ask_fn=None) -> dict:
    """VER-any2: this change's words read by the intake's reader: {"of_job", "words", "rows", "edits", "by", "failed"}.
    {} when the run is no change or its change has no words for it. Never raises."""
    job, items = words_of(notes)
    if not items:
        return {}
    from meshpipeline.agents.intake import model_spec_reader as R
    facts = facts if isinstance(facts, Mapping) and facts.get("bodies") else {"bodies": [], "neighbours": []}
    try:
        got = await R.read(items, facts, session_id=session_id, owner_id=owner_id, use_model=use_model,
                           ask_fn=ask_fn)
    except Exception as exc:  # noqa: BLE001 - the run as it was, said
        got = {"by": "rules", "by_why": f"{type(exc).__name__}"}
    out: dict[str, Any] = {"of_job": job, "words": [w["text"] for w in items], "by": str(got.get("by") or ""),
                           "bodies": len(_body_ids(facts)) or 1}
    if got.get("by") == "rules" and got.get("by_why"):
        # the model gave no reading: today's run (the notes' own readers), said - never the fixed rules' guess here
        out.update(rows=[], edits=[], failed=str(got["by_why"])[:200])
        return out
    rows = rows_of(got, items, facts)
    out.update(rows=rows, edits=[dict(s) for r in rows for s in r["set"]], failed="", sizes=sizes_said(got))
    return out


def sizes_said(read: Mapping) -> dict:
    """The sizes the reading heard (the notes own them on the mesh routes): {"global_mm"?, "bodies": {id: mm}} - kept
    for the model route only, which takes no notes' size (sized)."""
    out: dict[str, Any] = {"bodies": {}}
    rows = read.get("brief") if read.get("by") != "rules" else None
    sets = [s for r in rows or [] if isinstance(r, Mapping) for s in r.get("set") or [] if isinstance(s, Mapping)]
    if not rows:
        sets = [{"path": f"bodies.{k}.size_mm", "value": (v or {}).get("size_mm")}
                for k, v in (read.get("bodies") or {}).items() if isinstance(v, Mapping)]
        sets.append({"path": "options.global_size_mm", "value": (read.get("options") or {}).get("global_size_mm")})
    for s in sets:
        p, v = str(s.get("path") or "").split("."), s.get("value")
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 < float(v) < 1e4:
            continue
        if p == ["options", "global_size_mm"]:
            out["global_mm"] = float(v)
        elif len(p) == 3 and p[0] == "bodies" and p[2] == "size_mm":
            out["bodies"][p[1]] = float(v)
    return out


def sized(ws: Path | str, state: Mapping | None, spec: Mapping | None) -> Any:
    """VER-any2, FOR THE MODEL ROUTE (hex, a shell per body - engines/model_route, which takes no notes' size): a body
    this change turned to hex or a shell, with no size of its own, is meshed at the size the words said, else at the
    size the delivered mesh had there (its mean surface edge, measured on that mesh) - never only the model's own
    default (the widest plate over a fixed count), which knows nothing of the mesh the user saw. The size used is kept
    on the run's reading (sized_mm). The spec as given when nothing is to size. Never raises."""
    reading = (state or {}).get(STATE_KEY)
    if not spec or not isinstance(reading, dict) or not reading.get("edits"):
        return spec
    try:
        ids = [str(e["path"]).split(".")[1] for e in reading["edits"]
               if str(e.get("path") or "").endswith(".treatment") and e.get("value") in ("solid_hex", "shell")]
        have = MS.per_body(spec, "size_mm")
        need = [i for i in dict.fromkeys(ids) if not have.get(i)]
        if not need:
            return spec
        said = reading.get("sizes") or {}
        got: dict[str, tuple[float, str]] = {}
        for i in need:
            mm = (said.get("bodies") or {}).get(i) or said.get("global_mm")
            if mm:
                got[i] = (float(mm), "said")
        if len(got) < len(need):
            from meshpipeline.engines import mark_measure as MM
            prev = MM.previous_mesh(Path(ws), MM.change_job_of(state))
            s = MM.surface(prev)
            mm = MM.size_at(prev, sorted((s or {}).get("faces") or {})) if s else None
            if mm:
                for i in need:
                    got.setdefault(i, (round(float(mm), 2), "delivered"))
        if not got:
            return spec
        out = copy.deepcopy(dict(spec))
        bodies = out.setdefault("bodies", {})
        for i, (mm, _src) in got.items():
            row = bodies.setdefault(i, {"name": i})
            row["size_mm"] = mm
        reading["sized_mm"] = {i: {"mm": mm, "from": src} for i, (mm, src) in got.items()}
        return out
    except Exception:  # noqa: BLE001 - the model's own size, as before
        logger.warning("change spec: no size carried to the model route", exc_info=True)
        return spec


def read_sync(notes: Any, facts: Mapping | None, **kw) -> dict:
    """read() from a thread with no event loop. Never raises."""
    try:
        return asyncio.run(read(notes, facts, **kw))
    except Exception as exc:  # noqa: BLE001 - the run as it was, said
        logger.warning("change spec: not read (%s)", type(exc).__name__)
        job, items = words_of(notes)
        return {"of_job": job, "words": [w["text"] for w in items], "rows": [], "edits": [],
                "failed": type(exc).__name__} if items else {}


def pinned(reading: Mapping, spec: Mapping | None, facts: Mapping | None, *, settled: str) -> list[dict]:
    """VER-any2: the bodies a change that sets some bodies' treatment says nothing of keep what they were made as: on
    a solid run they are pinned solid (the shell route makes an unset body a shell). [] otherwise. Pure."""
    said = {str(e["path"]).split(".")[1] for e in reading.get("edits") or ()
            if str(e.get("path") or "").startswith("bodies.") and str(e["path"]).endswith(".treatment")}
    if not said or settled != "solid":
        return []
    have = MS.treatments(spec)
    return [{"path": f"bodies.{pid}.treatment", "value": "solid"} for pid in _body_ids(facts)
            if pid not in said and pid not in have]


def folded(record: Mapping, reading: Mapping, *, job_id: str, extra: Sequence[Mapping] = ()) -> dict:
    """The spec record with this change's edits on top (each tagged with the job that read them) and the reading kept
    under the job's id - once: a record that already holds this job's reading is returned as it was. Pure."""
    out = copy.deepcopy(dict(record or {}))
    reads = dict(out.get(READS_KEY) or {})
    if job_id in reads:
        return out
    now = time.time()
    rows = [{"path": str(e["path"]), "value": copy.deepcopy(e.get("value")), "at": now, EDIT_TAG: job_id}
            for e in [*(reading.get("edits") or ()), *extra] if isinstance(e, Mapping) and e.get("path")]
    if rows:
        from meshpipeline.application.model_spec import MAX_EDITS
        out["edits"] = [*(out.get("edits") or []), *rows][-MAX_EDITS:]
        out.setdefault("read", MS.empty())
    reads[job_id] = {**{k: copy.deepcopy(v) for k, v in reading.items()}, "pinned": [dict(e) for e in extra],
                     "at": now}
    out[READS_KEY] = dict(sorted(reads.items(), key=lambda kv: float((kv[1] or {}).get("at") or 0))[-MAX_READS:])
    return out


def at_run_start(session_id: str, notes: Any, *, job_id: str, owner_id: str = "", route: str = "",
                 use_model: bool | None = None, ask_fn=None, mark_route: str = "", engine: str = "",
                 mark_ask_fn=None) -> dict:
    """VER-any2, AT A CHANGE RUN'S START: this change's words read into the session's spec (once per job: a retry
    takes the reading kept) and the edits kept on the record; returns the reading for the run's state ({} for a run
    that is no change or has no words for it). VER-any6: the marks' own words read for what they mean too
    (application/mark_intent, `mark_route` solid / shell / flow), kept in the same reading as "marks". Blocking.
    Never raises: a failure leaves the run as it was, said."""
    from meshpipeline.application import mark_intent as MI
    from meshpipeline.application import model_spec as SPEC
    job, items = words_of(notes)
    if not (session_id and job_id and (items or MI.items_of(notes))):
        return {}
    try:
        record = SPEC.load(session_id)
        kept = (record.get(READS_KEY) or {}).get(job_id)
        if isinstance(kept, Mapping):
            return dict(kept)
        facts = SPEC._facts(session_id)
        if use_model is None:
            from meshpipeline.engines.fea_ai import FEA_AI
            use_model = bool(FEA_AI)
        reading = read_sync(notes, facts, session_id=session_id, owner_id=owner_id, use_model=use_model,
                            ask_fn=ask_fn) if items else {}
        marks = MI.read_sync(notes, route=mark_route or ("flow" if route == SPEC.ROUTE_FLOW else "solid"),
                             engine=engine, session_id=session_id, owner_id=owner_id, use_model=use_model,
                             ask_fn=mark_ask_fn) if MI.items_of(notes) else {}
        if marks:
            reading = {**(reading or {"of_job": job, "words": [w["text"] for w in items], "rows": [], "edits": [],
                                      "failed": ""}), "marks": marks}
        if not reading:
            return {}
        extra: list[dict] = []
        if reading.get("edits"):
            from meshpipeline.application.shell_check import confirmed_choice
            before = [n for n in notes or () if not (isinstance(n, Mapping) and str(n.get("change_of") or "") == job)]
            settled = confirmed_choice(session_id, before)[0]
            extra = pinned(reading, SPEC.spec_of(record, facts) if record else None, facts, settled=settled)
        new = folded(record, reading, job_id=job_id, extra=extra)
        if route and not new.get("route"):
            new["route"] = route
        SPEC.save(session_id, new)
        return dict((new.get(READS_KEY) or {}).get(job_id) or reading)
    except Exception as exc:  # noqa: BLE001 - the run as it was, said
        logger.warning("change spec: the change's words were not read into the spec (%s: %s) - session=%s",
                       type(exc).__name__, str(exc)[:200], session_id)
        return {"of_job": job, "words": [w["text"] for w in items], "rows": [], "edits": [],
                "failed": type(exc).__name__}


# #
# consequences
# #

def of_state(state: Mapping | None) -> dict:
    got = (state or {}).get(STATE_KEY)
    return dict(got) if isinstance(got, Mapping) else {}


def applies(state: Mapping | None) -> bool:
    """VER-any3: whether this run's change edits the spec (then the whole part is meshed again)."""
    return bool(of_state(state).get("edits"))


def whole_why(state: Mapping | None) -> str:
    """VER-any3: the plain reason no local change is made, "" when the change edits nothing of the spec."""
    return WHOLE_CLAUSE if applies(state) else ""


def _norm(t: Any) -> str:
    return " ".join(str(t or "").lower().split())


def _covers(quote: str, said: Sequence[str]) -> bool:
    q = _norm(quote)
    return bool(q) and any(s and (s in q or q in s) for s in (_norm(x) for x in said))


def absorb(sec: Mapping | None, state: Mapping | None) -> Any:
    """VER-any4: the notes' reading with the asks this change's spec edits carry out taken out of what it says was not
    applied (a "hex" its reader holds no setting for is made by the spec, and told by tell) - one ask, one line. The
    section as given when the change edits nothing. Never raises."""
    rows = of_state(state).get("rows") or []
    if not isinstance(sec, Mapping) or not rows:
        return sec
    try:
        said = [str(r.get("quote") or "") for r in rows]
        out = dict(sec)
        out["not_applied"] = [q for q in sec.get("not_applied") or [] if not _covers(str(q), said)]
        req = sec.get("requirements")
        if isinstance(req, Mapping):
            req = copy.deepcopy(dict(req))
            for key in ("not_mesh", "other", "elsewhere"):
                if isinstance(req.get(key), list):
                    req[key] = [e for e in req[key] if not (isinstance(e, Mapping) and _covers(str(e.get("quote") or ""),
                                                                                             said))]
            out["requirements"] = req
        if isinstance(sec.get("lines"), list):
            out["lines"] = [w for w in sec["lines"] if not (str(w).startswith("Not applied") and _covers(str(w), said))]
        return out
    except Exception:  # noqa: BLE001 - the reading as it was
        logger.warning("change spec: the notes' reading was not trimmed", exc_info=True)
        return sec


# #
# telling (VER-any4)
# #

_TREAT = {"solid_hex": "hexahedral elements", "shell": "a shell", "solid": "solid elements", "leave_out": "it left out"}


def _load(path: Path) -> dict:
    try:
        got = json.loads(path.read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _n(v: Any) -> str:
    return f"{int(v or 0):,}"


def _names(ids: Sequence[str], labels: Mapping[str, str], total: int) -> str:
    if total > 1 and len(ids) == total:
        return f"all {total} parts"
    if total == 1 and len(ids) == 1:
        return "the part"
    shown = [str(labels.get(i) or i).replace("_", " ") for i in ids]
    return ", ".join(shown[:-1]) + " and " + shown[-1] if len(shown) > 1 else (shown[0] if shown else "the part")


def _labels(rec: Mapping, spec: Mapping | None) -> dict[str, str]:
    out = {str(k): str((v or {}).get("name") or k) for k, v in ((spec or {}).get("bodies") or {}).items()
           if isinstance(v, Mapping)}
    for p in rec.get("parts") or []:
        if isinstance(p, Mapping) and p.get("id") and p.get("cad_name"):
            out[str(p["id"])] = str(p.get("name") or p["id"])
    return out


def _built(ws: Path) -> dict:
    """What this run delivered, from its own records: {"route": "model" | "bodies" | "shell" | "solid", "rec",
    "quality"}."""
    from meshpipeline.engines import shell_run as SR
    rec = _load(ws / SR.RECORD)
    q = _load(ws / "quality.json")
    if rec.get("made") and rec.get("model_route"):
        return {"route": "model", "rec": rec, "quality": q}
    if rec.get("made") and rec.get("treatments"):
        return {"route": "bodies", "rec": rec, "quality": q}
    if rec.get("made") and (ws / SR.MSH).exists():
        return {"route": "shell", "rec": rec, "quality": q}
    return {"route": "solid", "rec": rec, "quality": q}


def _hex_line(head: str, who: str, ids: list[str], rec: Mapping, made: Mapping) -> tuple[str, str, str]:
    """(status, the line, why) for hex asked on some bodies, from what the model route made of each."""
    hexa = sum(int((made.get(i) or {}).get("hexa") or 0) for i in ids)
    penta = sum(int((made.get(i) or {}).get("penta") or 0) for i in ids)
    tets = sum(int((made.get(i) or {}).get("tetra") or 0) for i in ids)
    pyr = sum(int((made.get(i) or {}).get("pyramids") or 0) for i in ids)
    swept = [i for i in ids if str((made.get(i) or {}).get("mesh") or "") == "swept hexahedra"]
    if hexa and len(swept) == len(ids):
        n = sum(int(v.get("hexa") or 0) + int(v.get("penta") or 0) for v in (made.get(i) or {} for i in ids))
        return "done", (f"{head}: done - {'all ' + str(len(ids)) + ' parts' if len(ids) > 1 else who} meshed "
                        f"with hexahedra: {_n(n)} elements ({_n(hexa)} hexahedra, {_n(penta)} wedges)."), ""
    if hexa:
        return "partly", (f"{head}: hex where it sweeps - {_n(hexa)} hexahedra, with {_n(tets)} tetrahedra and "
                          f"{_n(pyr)} pyramids round the spots that do not sweep. Total: "
                          f"{_n(rec.get('elements'))} elements."), "some spots of the part do not sweep"
    why = "; ".join(str((made.get(i) or {}).get("fallback") or "") for i in ids if (made.get(i) or {}).get(
        "fallback")) or "no part of it has one cross-section along a direction"
    return "partly", (f"{head}: the next best - no part of it could be swept into hexahedra ({why[:160]}), so "
                      f"it was meshed with tetrahedra: {_n(rec.get('elements'))} elements. Hex is made where a "
                      "body keeps one cross-section along a direction (a plate, a bar, an extrusion)."), why


def _filled(rec: Mapping) -> str:
    """" To sweep it, holes across the sweep were filled ..." when the hex model filled any (said, never silent)."""
    m = rec.get("model") or {}
    filled, total = float(m.get("filled_cross_holes_mm3") or 0), float(m.get("cad_volume_mm3") or 0)
    if filled <= 0:
        return ""
    share = f" ({filled / total:.0%} of the part's volume)" if total > 0 else ""
    return (f" To sweep it, holes across the sweep were filled in the hex mesh: {filled / 1000:.3g} cm3{share}, so "
            "those holes are not in this mesh. To keep every hole, send back \"tetrahedral\".")


def _treatment_line(value: str, ids: list[str], built: Mapping, labels: Mapping[str, str], total: int,
                    flow: bool) -> tuple[str, str, str]:
    """(status, the line, why) for one treatment asked on some bodies."""
    who = _names(ids, labels, total)
    head = f"You asked for {_TREAT.get(value, value)}" + ("" if value == "leave_out" else f" on {who}")
    if value == "leave_out":
        head = f"You asked for {who} to be left out"
    if flow:
        if value == "leave_out":
            return "done", f"{head}: done - {'it is' if len(ids) == 1 else 'they are'} not in the flow mesh.", ""
        return "not_done", f"{head}: not for a flow mesh - {FLOW_WHY}. {FLOW_WAY}", FLOW_WHY
    route, rec, q = built.get("route"), built.get("rec") or {}, built.get("quality") or {}
    made = rec.get("bodies_made") or {}
    if value == "solid_hex":
        if route == "model":
            status, line, why = _hex_line(head, who, ids, rec, made)
            filled = _filled(rec)
            if filled and status == "done":
                # the holes the sweep filled are not in the mesh: hex made, the part not kept as drawn - partly
                status, why = "partly", "holes across the sweep were filled to make it sweep"
                line = line.replace(": done - ", ": partly - ", 1)
            return status, line + filled, why
        n = int(q.get("cells") or rec.get("elements") or 0)
        why = str(rec.get("why") or "the hex model could not be built")[:160]
        return "partly", (f"{head}: the next best - {why}, so the part was meshed with tetrahedra"
                          + (f": {_n(n)} elements." if n else ".")), why
    if value == "shell":
        shells = list(((rec.get("treatments") or {}).get("shell")) or []) if route in ("bodies", "model") else \
            (ids if route == "shell" else [])
        if route == "model":
            shells = [i for i in ids if "shell" in str((made.get(i) or {}).get("mesh") or "")]
        done = [i for i in ids if i in shells]
        if done and len(done) == len(ids):
            n = int(rec.get("quads") or 0) + int(rec.get("trias") or 0)
            return "done", (f"{head}: done - meshed as a shell" + (f", {_n(n)} shell elements" if n else "")
                            + (f" ({_n(rec.get('quads'))} quads, {_n(rec.get('trias'))} triangles)." if n else ".")), ""
        why = str(rec.get("why") or "its mid-surface could not be meshed")[:160]
        return "partly", (f"{head}: the next best - {why}, so it was meshed as a solid"
                          + (f": {_n(q.get('cells'))} elements." if q.get("cells") else ".")
                          + " A shell needs a thin wall the mid-surface can be found in."), why
    if value == "leave_out":
        if route in ("bodies", "model"):
            out = list(((rec.get("treatments") or {}).get("out")) or [])
            if all(i in out for i in ids):
                return "done", f"{head}: done - not in the mesh.", ""
        return "partly", f"{head}: the next best - {MS.LEAVE_OUT_ON_SOLID}.", MS.LEAVE_OUT_ON_SOLID
    # solid
    return "done", f"{head}: done - meshed with solid elements.", ""


def _order_line(value: int, ids: list[str], spec: Mapping, built: Mapping, labels: Mapping[str, str],
                total: int, flow: bool) -> tuple[str, str, str]:
    who = _names(ids, labels, total)
    head = f"You asked for {'second' if int(value) == 2 else 'first'}-order elements on {who}"
    if flow:
        return "not_done", f"{head}: not for a flow mesh - {FLOW_WHY}. {FLOW_WAY}", FLOW_WHY
    t = MS.treatments(spec)
    route, q = built.get("route"), built.get("quality") or {}
    if route in ("model", "bodies", "shell"):
        if any(t.get(i) == "solid_hex" for i in ids):
            return ("done" if int(value) == 1 else "partly"), f"{head}: {MS.HEX_ORDER_NEXT_BEST}.", \
                "" if int(value) == 1 else MS.HEX_ORDER_NEXT_BEST
        if any(t.get(i, "shell") == "shell" for i in ids):
            return ("done" if int(value) == 1 else "partly"), f"{head}: {MS.SHELL_ORDER_NEXT_BEST}.", \
                "" if int(value) == 1 else MS.SHELL_ORDER_NEXT_BEST
    got = int(q.get("element_order") or 2)
    if got == int(value):
        return "done", f"{head}: done - {'10-node' if got == 2 else '4-node'} tetrahedra.", ""
    return "partly", f"{head}: the next best - {MS.SOLID_ORDER_NEXT_BEST}.", MS.SOLID_ORDER_NEXT_BEST


def _other_line(path: str, value: Any, spec: Mapping, built: Mapping, labels: Mapping[str, str],
                flow: bool) -> tuple[str, str, str]:
    p = path.split(".")
    if p[0] == "analysis":
        words = " and ".join(MS.ANALYSIS_WORDS.get(str(a), str(a)).lower() for a in (value or []))
        head = f"You asked for a {words or 'new'} analysis"
        if flow:
            return "not_done", f"{head}: not for a flow mesh - {FLOW_WHY}. {FLOW_WAY}", FLOW_WHY
        gap = MS.not_in_file(["analysis"], spec)
        if gap:
            return "not_done", (f"{head}: kept in your model, not in the solver file yet - {gap}. The way on: say the "
                                "supports or loads, and the file is written with it."), gap
        return "done", f"{head}: done - written in the solver file.", ""
    if p[0] == "options" and len(p) == 2 and p[1] in MS.OPTION_ACTIONS:
        said = MS.OPTION_ACTIONS[p[1]][1]["said"](value)
        return "done", f"You asked for {said}: set in your model's settings for this mesh.", ""
    if p[0] == "bodies" and len(p) == 3 and p[2] == "size_mm":
        who = str(labels.get(p[1]) or p[1]).replace("_", " ")
        return "done", f"You asked for {float(value):g} mm elements on {who}: set for that part.", ""
    if p[0] == "bodies" and len(p) == 3 and p[2] == "material":
        who = str(labels.get(p[1]) or p[1]).replace("_", " ")
        return "done", f"You asked for {who} in {value}: kept in your model for the solver file.", ""
    if p[0] == "bodies" and len(p) == 3 and p[2] == "thickness_mm":
        who = str(labels.get(p[1]) or p[1]).replace("_", " ")
        return "done", f"You asked for a {float(value):g} mm wall on {who}: set where it is a shell.", ""
    if p[0] == "shell_elements":
        return "done", f"You asked for {value} in the shell: set.", ""
    what = {"connections": "joints", "constraints": "supports", "loads": "loads"}.get(p[0], p[0])
    if flow:
        return "not_done", f"You asked for {what}: not for a flow mesh - {FLOW_WHY}.", FLOW_WHY
    status = ((built.get("rec") or {}).get("spec_outcome") or {}).get(p[0])
    if built.get("route") == "model" and status:
        return "done", f"You asked for {what}: built into the solver file (see From your model).", ""
    gap = MS.not_in_file(MS.pieces_of(path, value), spec)
    return ("not_done" if gap else "done"), (f"You asked for {what}: kept in your model" + (f", not in the solver "
                                                                                             f"file yet - {gap}." if gap
                                                                                             else ".")), gap


def lines(reading: Mapping, spec: Mapping | None, built: Mapping, *, flow: bool,
          total: int = 1) -> list[dict]:
    """VER-any4: one row per thing the change set, {quote, status: done | partly | not_done, said, why}, from what the
    run delivered (`built`). The bodies pinned to what they were made as are not said (nobody asked)."""
    spec = spec or {}
    labels = _labels(built.get("rec") or {}, spec)
    out: list[dict] = []
    for r in reading.get("rows") or []:
        by_treat: dict[str, list[str]] = {}
        by_order: dict[int, list[str]] = {}
        rest: list[dict] = []
        for s in r.get("set") or []:
            p = str(s.get("path") or "").split(".")
            if p[0] == "bodies" and len(p) == 3 and p[2] == "treatment" and s.get("value") in MS.TREATMENTS:
                by_treat.setdefault(str(s["value"]), []).append(p[1])
            elif p[0] == "bodies" and len(p) == 3 and p[2] == "element_order" and s.get("value") in (1, 2):
                by_order.setdefault(int(s["value"]), []).append(p[1])
            else:
                rest.append(s)
        got = [_treatment_line(v, ids, built, labels, total, flow) for v, ids in by_treat.items()]
        got += [_order_line(v, ids, spec, built, labels, total, flow) for v, ids in by_order.items()]
        got += [_other_line(str(s["path"]), s.get("value"), spec, built, labels, flow) for s in rest]
        for status, said, why in got:
            out.append({"quote": r.get("quote") or "", "status": status, "said": said, "why": why,
                        "rule": RULE_TOLD})
    return out


def _model_told(ws: Path) -> list[str]:
    from meshpipeline.engines.body_treatment import OUTCOME_FILE
    return [str(t) for t in _load(ws / OUTCOME_FILE).get("told") or [] if str(t or "").strip()]


def tell(ws: Path | str, state: Mapping | None, *, flow: bool = False) -> list[dict]:
    """VER-any4, AFTER THE MESH (or, on a flow run, before it: nothing a flow mesh drops depends on the mesh): each
    thing this change set said in its own result line, kept in the workspace (FILE) for the marks' rows. A reading that
    failed is said once. [] (nothing written) for a run whose change set nothing. Never raises."""
    ws = Path(ws)
    reading = of_state(state)
    if not reading:
        return []
    try:
        from meshpipeline.contracts.user_notes import drop_remark, record_remark
        if reading.get("failed"):
            record_remark(ws, UNREAD_WORDS.format(why=str(reading["failed"])[:120]), by="change_spec:unread")
            return []
        if not reading.get("rows"):
            return []
        spec = (state or {}).get("model_spec") if isinstance((state or {}).get("model_spec"), Mapping) else {}
        built: dict[str, Any] = {"route": "flow"} if flow else _built(ws)
        total = int(reading.get("bodies") or 0) or len((spec or {}).get("bodies") or {}) or 1
        rows = lines(reading, spec, built, flow=flow, total=total)
        if not rows:
            return []
        for k, r in enumerate(rows):
            record_remark(ws, r["said"], by=f"change_spec:{k}", whole=True)
        if not flow and built.get("route") in ("model", "bodies"):
            # the per-body lines of the model ("Part 1: hex was asked, but ...") are in these lines now: said once
            told = _model_told(ws)
            said = " ".join(r["said"] for r in rows)
            labels = _labels(built.get("rec") or {}, spec)
            asked = {x for e in reading.get("edits") or () if str(e.get("path") or "").startswith("bodies.")
                     for x in (str(e["path"]).split(".")[1], labels.get(str(e["path"]).split(".")[1], ""))}
            left = [t for t in told if (h := t.split(":", 1)[0].strip()) and h not in said and h not in asked
                    and "was asked" not in t]
            drop_remark(ws, by="model_spec")
            if left:
                record_remark(ws, "From your model: " + " ".join(left), by="model_spec", whole=True)
        if any(state_marks(state)):
            record_remark(ws, WHOLE_WORDS, by="change_spec:whole")
        (ws / FILE).write_text(json.dumps({"rule": RULE_TOLD, "of_job": reading.get("of_job"), "rows": rows},
                                          indent=1, default=str))
        return rows
    except Exception:  # noqa: BLE001 - the delivered mesh stands; its lines are a courtesy (NOTE-3)
        logger.warning("change spec: the change's lines were not said", exc_info=True)
        return []


def state_marks(state: Mapping | None) -> list[dict]:
    """The marks of this run's change (notes with this change's `change_of` that carry one)."""
    notes = (state or {}).get("user_notes") or []
    job = change_job(notes)
    return [dict(n["mark"]) for n in notes if isinstance(n, Mapping) and job and str(n.get("change_of") or "") == job
            and isinstance(n.get("mark"), Mapping)]


def told_rows(ws: Path | str | None) -> list[dict]:
    """The rows tell() kept in the workspace ([] with none)."""
    if not ws:
        return []
    got = _load(Path(ws) / FILE)
    return [dict(r) for r in got.get("rows") or [] if isinstance(r, Mapping)]


__all__ = ["EDIT_TAG", "FILE", "FLOW_WAY", "FLOW_WHY", "MAX_READS", "NOTES_OWN_OPTIONS", "READS_KEY", "RULE_READ",
           "RULE_TOLD", "RULE_WHOLE", "STATE_KEY", "UNREAD_WORDS", "WHOLE_CLAUSE", "WHOLE_WORDS", "absorb", "applies",
           "asks_more_than_sizes", "at_run_start", "change_job", "folded", "kept_path", "lines", "of_state", "pinned",
           "read", "read_sync", "rows_of", "state_marks", "tell", "told_rows", "whole_why", "words_of"]
