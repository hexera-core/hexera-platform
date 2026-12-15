# Responsibility: THE MODEL SPEC OF A SESSION (NOTE-spec1..3): gather the user's words (every message and note, with the
# faces each picked) and the model's measured facts (its bodies' boxes and thin axis, their holes and bolt circles,
# which bodies sit side by side), have them read into the spec (agents/intake/model_spec_reader), keep the reading and
# the user's panel edits beside the geometry check, serve the "Your model" panel, and hand the spec to the run.
# Boundaries: reads and writes the check's own objects only (sessions/<id>/geometry_check/model_spec.json). The model
# is asked only by read_now (a request the console makes after the user's words change), never by a view. Nothing here
# fails a check, a turn or a run: no facts, no words or no reading is "nothing said" (NOTE-9).
# Collaborates with: application/part_matches.py (the parts table and the parts model it keeps), application/fea_check
# (the route), api/v1/geometry.py (the panel's routes), application/pipeline_run.py (for_run), contracts/model_spec.py.
"""THE MODEL SPEC OF A SESSION.

Stored beside the check: {"key": <words + facts hash>, "read": <the reading of the words>, "edits": [{"path", "value",
"at"}], "asked": [<questions already asked>], "at": <time>}. The spec the user sees and the run obeys is the reading
with the edits on top (contracts/model_spec.with_edits).
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import logging
import math
import re
import time
from collections.abc import Mapping, Sequence
from typing import Any

from meshpipeline.contracts import body_names as BN
from meshpipeline.contracts import model_spec as MS

logger = logging.getLogger(__name__)

RULE = MS.RULE_SPEC
SPEC_FILE = "model_spec.json"
#: the most edits one session keeps (the oldest go first)
MAX_EDITS = 400


def _key(session_id: str) -> str:
    from meshpipeline.application.geometry_check import check_object_key
    return check_object_key(session_id, SPEC_FILE)


def load(session_id: str) -> dict:
    from meshpipeline.contracts.object_storage import get_object_store
    try:
        got = json.loads(get_object_store().get_bytes(object_key=_key(session_id)))
    except Exception:  # noqa: BLE001 - none yet
        return {}
    return got if isinstance(got, dict) else {}


def save(session_id: str, record: Mapping) -> None:
    from meshpipeline.application.geometry_check import _store_json
    _store_json(_key(session_id), dict(record))


# #
# the words
# #

def only_starts_the_run(text: str) -> bool:
    """NOTE-48, ONE READING: a message that only starts the run ("Proceed", "go", "yes do it", "ok let's mesh it") adds
    no ask, so it is no word of the model's: the card, the cost and the run keep the reading of the last message that
    said something. Typing "Proceed" moved the words on from the model reading's key, the card read for it held no
    model, and the plan card said "Engine: tetrahedral or shell mesh / Elements: Tetrahedra, 10-node" for "hex mesh,
    5 mm" while the run went the brick route (dev, 11 Dec, job 19ec1c38). Never a message with a number, a unit or a
    mesh word in it (plan_talk.requirement_content), never a question, never a go with a condition. Pure."""
    from meshpipeline.agents.intake import plan_talk as PT
    t = str(text or "")
    if not t.strip() or "?" in t or PT.requirement_content(t):
        return False
    return PT.exact_go(t) or PT._plain_go(t)


def words_of(session: Any) -> list[dict]:
    """The user's own words, in order: every message they typed (with the faces it picked) and every note from the
    console's box. The application's own turns are never the user's."""
    from meshpipeline.contracts.user_notes import SOURCE_CONSOLE, carried, clean, system_written
    out: list[dict] = []
    docs: set[str] = set()

    def documents(row: Mapping) -> None:
        # NOTE-spec6: a document the user attached (PDF, Word, email, text) is information from them about their part
        for a in carried(row).get("attachments") or []:
            text = str(a.get("text") or "")
            key = str(a.get("id") or "") or text[:200]
            if text.strip() and key not in docs:
                docs.add(key)
                out.append({"text": text, "source": f"document: {a.get('name') or 'attached file'}"})

    for m in getattr(session, "messages", None) or []:
        if not isinstance(m, Mapping) or m.get("_synthetic") or m.get("role") != "user":
            continue
        text = str(m.get("content") or "")
        if system_written(text):
            continue
        faces = carried(m).get("faces") or []
        if not faces and not carried(m).get("attachments") and only_starts_the_run(text):
            continue                    # NOTE-48: "Proceed" / "go" adds no ask - the reading before it stands
        if text.strip() or faces:
            out.append({"text": text, **({"faces": faces} if faces else {})})
        documents(m)
    seen = {w["text"].strip() for w in out}
    for n in clean(getattr(session, "user_notes", None)):
        if n.get("source") != SOURCE_CONSOLE or str(n.get("text") or "").strip() in seen:
            documents(n)
            continue
        faces = carried(n).get("faces") or []
        if not faces and not carried(n).get("attachments") and only_starts_the_run(str(n.get("text") or "")):
            continue
        out.append({"text": str(n.get("text") or ""), **({"faces": faces} if faces else {})})
        documents(n)
    return out


# #
# the facts
# #

def _decode(b64: str, dtype: str, width: int):
    import numpy as np
    a = np.frombuffer(base64.b64decode(b64 or ""), dtype=dtype)
    return a.reshape(-1, width) if width > 1 else a


def _boxes(model: Mapping) -> tuple[dict[str, list], dict[str, list]]:
    """From the parts model: each part's box (its triangles' points), and each area's spots (centre, radius)."""
    import numpy as np
    order = list(model.get("order") or [])
    pts = _decode(model.get("points_b64", ""), "<f4", 3).astype(float)
    tris = _decode(model.get("tris_b64", ""), "<u4", 3).astype(np.int64)
    part = _decode(model.get("part_b64", ""), "<u2", 1).astype(np.int64)
    boxes: dict[str, list] = {}
    if len(tris) and len(part) == len(tris):
        for k, pid in enumerate(order):
            sel = tris[part == k + 1]
            if len(sel):
                p = pts[np.unique(sel)]
                boxes[str(pid)] = [p.min(axis=0).tolist(), p.max(axis=0).tolist()]
    spots: dict[str, list] = {}
    for s in model.get("spots") or []:
        spots.setdefault(str(s.get("part")), []).append(s)
    return boxes, spots


def _ring(centres: list[list[float]]) -> float | None:
    """The diameter of the circle the centres stand on, or None when they are not on one (3 or more, each within 3% of
    the mean radius, spread round it)."""
    if len(centres) < 3:
        return None
    import numpy as np
    c = np.asarray(centres, dtype=float)
    mid = c.mean(axis=0)
    r = np.linalg.norm(c - mid, axis=1)
    if r.mean() <= 1e-9 or r.std() > 0.03 * r.mean():
        return None
    return float(2 * r.mean())


_DIAM = re.compile(r"(\d+(?:\.\d+)?)\s*mm across")


def facts_of(check: Mapping | None, model: Mapping | None = None) -> dict | None:
    """The model's facts for the reading: each body's id, CAD name, size, box and thin axis, its hole groups (count,
    diameter, centres, a bolt circle), which bodies sit side by side, and which way is up. None when the check has not
    measured the parts."""
    from meshpipeline.application.part_matches import parts_seen
    seen = parts_seen(check)
    if seen is None:
        prop = (check or {}).get("proposal") or {}
        size = [float(v) for v in prop.get("size_mm") or [] if isinstance(v, (int, float))]
        if len(size) != 3:
            return None
        body = {"id": "Part_1", "name": str(prop.get("part") or ""), "size_mm": sorted(size, reverse=True)}
        return {"bodies": [body], "neighbours": [], "up": str(prop.get("up_axis") or "z").lower()[-1:] or "z"}
    table = list(seen.get("table") or [])
    boxes, spots = _boxes(model or {})
    bodies: list[dict] = []
    by_id: dict[str, dict] = {}
    for r in table:
        if r.get("feature"):
            continue
        b = {"id": str(r["id"]), "name": str(r.get("name") or ""), "size_mm": r.get("size_mm"),
             "thickness_mm": r.get("typical_wall_mm") or (r.get("size_mm") or [None])[-1]}
        box = boxes.get(b["id"])
        if box:
            ext = [box[1][i] - box[0][i] for i in range(3)]
            b["box_mm"] = [[round(v, 3) for v in box[0]], [round(v, 3) for v in box[1]]]
            k = min(range(3), key=lambda i: ext[i])
            rest = sorted(ext)[1]
            if rest > 0 and ext[k] < 0.25 * rest:
                b["thin_axis"] = "xyz"[k]
        if r.get("bore_diameters_mm"):
            b["bore_diameters_mm"] = r["bore_diameters_mm"]
        b["holes"] = []
        bodies.append(b)
        by_id[b["id"]] = b
    for r in table:
        owner = by_id.get(str(r.get("in_part") or ""))
        if r.get("feature") and str(r.get("kind") or "") == "flange" and owner is not None:
            # NOTE-54: a flange - a plate-like region with bolt holes through it, and its thickness
            owner.setdefault("flanges", []).append(
                {"id": str(r["id"]), "name": str(r.get("name") or ""),
                 **({"thickness_mm": r["thickness_mm"]} if r.get("thickness_mm") else {})})
        if not r.get("feature") or str(r.get("kind") or "") not in ("hole", "hole group", "bore"):
            continue
        if owner is None:
            continue
        h: dict[str, Any] = {"id": str(r["id"]), "name": str(r.get("name") or ""), "count": int(r.get("count") or 1),
                             **({"bolt": True} if r.get("bolt") else {})}     # NOTE-54: holes a bolt would use
        m = _DIAM.search(h["name"])
        if m:
            h["diameter_mm"] = float(m.group(1))
        cs = [[round(float(v), 3) for v in s.get("c") or []] for s in spots.get(h["id"]) or [] if s.get("c")]
        if cs:
            h["centres_mm"] = cs[:200]
            ring = _ring(cs)
            if ring:
                h.update(ring=True, ring_diameter_mm=round(ring, 2),
                         centre_mm=[round(sum(c[i] for c in cs) / len(cs), 3) for i in range(3)])
        owner["holes"].append(h)
    confirmed_up = str(((check or {}).get("proposal") or {}).get("up_axis") or "z").lower()[-1:]
    return {"bodies": bodies, "neighbours": neighbours(bodies), "up": confirmed_up if confirmed_up in "xyz" else "z"}


def neighbours(bodies: Sequence[Mapping]) -> list[list[str]]:
    """Bodies whose boxes touch or stand within a small gap (bolted plates often stand a fraction of a millimetre apart):
    within 3 mm or 1% of the model's size, whichever is more."""
    boxed = [b for b in bodies if b.get("box_mm")]
    if len(boxed) < 2:
        return []
    lo = [min(b["box_mm"][0][i] for b in boxed) for i in range(3)]
    hi = [max(b["box_mm"][1][i] for b in boxed) for i in range(3)]
    tol = max(3.0, 0.01 * math.dist(lo, hi))
    out = []
    for i, a in enumerate(boxed):
        for b in boxed[i + 1:]:
            gap = max(max(0.0, a["box_mm"][0][k] - b["box_mm"][1][k], b["box_mm"][0][k] - a["box_mm"][1][k])
                      for k in range(3))
            if gap <= tol:
                out.append([str(a["id"]), str(b["id"])])
    return out


def _facts(session_id: str) -> dict | None:
    from meshpipeline.application.geometry_check import read_check
    from meshpipeline.application.part_matches import model_bytes
    check = read_check(session_id)
    raw = model_bytes(session_id)
    model = None
    if raw:
        try:
            model = json.loads(raw)
        except ValueError:
            model = None
    return facts_of(check, model)


#: NOTE-spec9: a flow job's brief is read too (sizes, boundary layers, cells across a passage); before, only the FEA
#: route's words reached the reader and a CFD brief typed in the console was never read into the run
RULE_FLOW_BRIEF = "NOTE-spec9"
#: NOTE-spec10: the words said up to "go" are read at the run's start, waited for there with no clock, and a reading
#: that fails is said on the run - the approval only marks them (it once waited 90 s and went on without them, unsaid)
RULE_READ_AT_RUN = "NOTE-spec10"
ROUTE_FEA, ROUTE_FLOW = "fea", "flow"
#: what the run says while it reads the words, and when it could not (the console's own words for the reading)
READING_WORDS = "Reading your notes…"
UNREAD_WORDS = ("Your latest words could not be read into your model, so this run goes with the reading made before "
                "them. Say them again after the run if they are missing from the mesh.")


def _route(session: Any, check: Mapping | None) -> str:
    """"fea" or "flow" once the user's words settle the purpose, else "" (the thermal stage has no spec)."""
    from meshpipeline.application import fea_check
    got = fea_check.stage_route(dict(check or {}), getattr(session, "messages", None))
    return {fea_check.STAGE_FEA: ROUTE_FEA, fea_check.STAGE_FLOW: ROUTE_FLOW}.get(got, "")


def _fea(session: Any, check: Mapping | None) -> bool:
    return _route(session, check) == ROUTE_FEA


def key_of(words: list[dict], facts: Mapping | None) -> str:
    return hashlib.sha256(json.dumps({"w": words, "f": facts}, sort_keys=True, default=str).encode()).hexdigest()[:20]


# #
# the spec as it stands, the panel, the edits
# #

def _ids(facts: Mapping | None) -> list[str]:
    return [str(b["id"]) for b in (facts or {}).get("bodies") or []]


def spec_of(record: Mapping, facts: Mapping | None = None) -> dict:
    """The reading with the user's edits on top (NOTE-spec3), checked; its bodies named as the Parts list names them
    (NOTE-52, with_body_names)."""
    spec = MS.with_edits(record.get("read") or MS.empty(), record.get("edits") or [],
                         bodies=_ids(facts) if facts else None)
    return with_body_names(spec, facts) if facts else spec


def file_names(facts: Mapping | None) -> dict[str, str]:
    """Each body's own name from the file, where it reads as one (contracts/body_names.readable)."""
    return {k: n for k, v in BN.of_rows((facts or {}).get("bodies")).items() if (n := BN.readable(v))}


def with_body_names(spec: Mapping, facts: Mapping | None) -> dict:
    """NOTE-52: the spec's bodies and its card rows about parts carry the name the Parts list shows - the file's own
    name - where they carried none or only an id ("Part_6"), so every line written from the spec (the treatment rows,
    the joins, the chat's turn) names a body as the Parts list does. A name the reading or the user gave stays. Pure."""
    names = file_names(facts)
    out = copy.deepcopy(dict(spec))
    if not names:
        return out
    for bid, b in (out.get("bodies") or {}).items():
        if isinstance(b, dict) and str(bid) in names and BN.is_id_said(b.get("name")):
            b["name"] = names[str(bid)]
    known = {**names, **BN.of_spec(out)}
    for r in out.get("brief") or []:
        about = r.get("about") if isinstance(r, dict) else None
        if (isinstance(about, dict) and about.get("kind") == "part" and about.get("ids")
                and BN.is_id_said(about.get("name"))):
            about["name"] = BN.listed([str(i) for i in about["ids"]], known)
    return out


def centres_of(facts: Mapping | None) -> dict[str, list[float]]:
    """A point on each body (its box's middle) and each hole group (its holes' middle), mm - where the card's row
    points on the part when it is hovered."""
    out: dict[str, list[float]] = {}
    for b in (facts or {}).get("bodies") or []:
        box = b.get("box_mm")
        if isinstance(box, list) and len(box) == 2:
            out[str(b["id"])] = [round((float(lo) + float(hi)) / 2, 3) for lo, hi in zip(box[0], box[1], strict=False)]
        for h in b.get("holes") or []:
            cs = [c for c in h.get("centres_mm") or [] if isinstance(c, list) and len(c) == 3]
            if cs and h.get("id"):
                out[str(h["id"])] = [round(sum(c[i] for c in cs) / len(cs), 3) for i in range(3)]
    return out


def boxes_of(facts: Mapping | None) -> dict[str, list[list[float]]]:
    """Each body's box and each hole group's (its holes' centres, widened by a hole's radius), mm - outlined on the
    part while the card's row about it is pointed at."""
    out: dict[str, list[list[float]]] = {}
    for b in (facts or {}).get("bodies") or []:
        box = b.get("box_mm")
        if isinstance(box, list) and len(box) == 2:
            out[str(b["id"])] = [[float(v) for v in box[0]], [float(v) for v in box[1]]]
        for h in b.get("holes") or []:
            cs = [c for c in h.get("centres_mm") or [] if isinstance(c, list) and len(c) == 3]
            if cs and h.get("id"):
                r = float(h.get("diameter_mm") or 0.0) / 2
                out[str(h["id"])] = [[round(min(c[i] for c in cs) - r, 3) for i in range(3)],
                                     [round(max(c[i] for c in cs) + r, 3) for i in range(3)]]
    return out


def _view(record: Mapping, facts: Mapping | None, *, status: str) -> dict:
    spec = spec_of(record, facts)
    parts = [{"id": b["id"], "name": b.get("name") or ""} for b in (facts or {}).get("bodies") or []]
    edited = [str(e.get("path") or "") for e in record.get("edits") or [] if isinstance(e, Mapping)]
    out = {"status": status, **MS.view(spec, parts=parts, edited=edited, centres=centres_of(facts),
                                               boxes=boxes_of(facts)),
           "said_anything": MS.said_anything(spec),
           "by": str((record.get("read") or {}).get("by") or ""),
           "by_why": str((record.get("read") or {}).get("by_why") or "")}
    return out


#: the word reader's verdicts on a row (contracts/model_spec STATUS): not said on the AI mesh engineer's FEA solid
_RULE_VERDICTS = ("next_best", "not_possible")


#: contracts/model_spec's heading for a place named in words that no face or body was found for
_UNPLACED = "Not found yet:"


def without_verdicts(panel: Any) -> Any:
    """The panel with every "Next best" / "Not possible yet" verdict (and its why) taken off its rows and said-lines:
    on the AI mesh engineer's FEA solid the engineer decides what is applied and says so itself. Pure."""
    if isinstance(panel, Mapping):
        out = {k: without_verdicts(v) for k, v in panel.items()}
        if out.get("status") in _RULE_VERDICTS:
            out["status"], out["why"] = "", ""
        # ...nor a place the word reader could not find: the engineer finds it on the part itself ("NOT FOUND YET:
        # BLADE EDGES AND TIPS" on a propeller whose engineer then sized the blade edges and tips, live run 3)
        name = out.get("name")
        if isinstance(name, str) and name.startswith(_UNPLACED):
            out["name"] = name[len(_UNPLACED):].strip()[:1].upper() + name[len(_UNPLACED):].strip()[1:]
        return out
    if isinstance(panel, list):
        return [without_verdicts(x) for x in panel]
    return panel


def view(session: Any) -> dict:
    """The "Your model" panel as it stands (no model call): {"status": "none"} off the FEA route; "waiting" until the
    parts are measured; else "ready" with the rows. Never raises."""
    try:
        from meshpipeline.application.geometry_check import read_check
        sid = str(getattr(session, "id", "") or "")
        check = read_check(sid)
        if not _fea(session, check):
            return {"status": "none"}
        facts = _facts(sid)
        if facts is None:
            return {"status": "waiting"}
        record = load(sid)
        stale = record.get("key") != key_of(words_of(session), facts)
        return _view(record, facts, status="stale" if stale and words_of(session) else "ready")
    except Exception as exc:  # noqa: BLE001 - the panel is drawn without its rows
        logger.warning("model spec: the panel was not drawn (%s: %s)", type(exc).__name__, str(exc)[:200])
        return {"status": "none"}


#: NOTE-spec16: once Proceed is pressed (the plan approved, the words marked for the run, or the run made) the panel
#: asks nothing more
RULE_NO_ASK_AFTER_GO = "NOTE-spec16"


def proceeded(session: Any, record: Mapping | None = None) -> bool:
    """Whether the user already pressed Proceed (or said go): the run exists, its words were marked for it, or the
    plan's approval was given. Pure; never raises."""
    try:
        if getattr(session, "job_id", None) is not None or (record or {}).get("for_run"):
            return True
        approval = ((getattr(session, "intake_gate", None) or {}).get("approval") or {})
        from meshpipeline.agents.intake import approval as ap
        return str(approval.get("status") or "") in (ap.APPROVED, ap.DISPATCHED)
    except Exception:  # noqa: BLE001 - unknown: asked as before
        return False


def read_now(session: Any, *, owner_id: str = "", use_model: bool | None = None) -> dict:
    """Read the user's words as they stand into the spec (the model once per change of the words or the facts), drop
    the edits the newer words overtook (NOTE-spec3), keep it, and answer the panel - with `ask`: the one question, the
    first time it comes up. Blocking (call it off the event loop). Never raises."""
    from meshpipeline.application.geometry_check import read_check
    sid = str(getattr(session, "id", "") or "")
    try:
        check = read_check(sid)
        route = _route(session, check)
        if not route:
            return {"status": "none"}
        facts = _facts(sid)
        if facts is None:
            return {"status": "waiting"}
        words = words_of(session)
        key = key_of(words, facts)
        record = load(sid)
        if record.get("key") == key:
            return _view(record, facts, status="ready")
        went = proceeded(session, record)
        record, ask = _read_into(sid, record, words, facts, key, route=route,
                                 owner_id=owner_id or str(getattr(session, "owner_id", "")), use_model=use_model)
        out = _view(record, facts, status="ready")
        if ask and went:
            # NOTE-spec16: nothing asks a question once Proceed was pressed - the run goes on what it has
            logger.info("model spec: a question after Proceed not asked (%s) - session=%s", RULE_NO_ASK_AFTER_GO, sid)
            ask = ""
        return {**out, **({"ask": ask} if ask else {})}
    except Exception as exc:  # noqa: BLE001 - nothing read; the panel shows what it had
        logger.warning("model spec: the words were not read (%s: %s) - session=%s", type(exc).__name__,
                       str(exc)[:200], sid)
        return {"status": "none", "failed": True}


def _read_into(sid: str, record: Mapping, words: list[dict], facts: Mapping, key: str, *, route: str,
               owner_id: str, use_model: bool | None) -> tuple[dict, str]:
    """Read `words` into the spec and keep it (the edits the newer words overtook dropped, NOTE-spec3): (the record
    kept, the one question when it is new). Blocking; raises what the store raises."""
    from meshpipeline.agents.intake import model_spec_reader as R
    if use_model is None:
        from meshpipeline.engines.fea_ai import FEA_AI
        use_model = bool(FEA_AI)
    got = R.read_sync(words, facts, session_id=sid, owner_id=owner_id, use_model=use_model)
    edits = MS.edits_overtaken(record.get("edits") or [], record.get("read"), got)
    asked = list(record.get("asked") or [])
    question = str(got.get("question") or "")
    # NOTE-47: ONE QUESTION PER PLACE NOT FOUND, ASKED ONCE. The model words its question afresh on every reading, so
    # "Which body should remain solid?" came back as "Which body should be solid? Please click it." on the next,
    # unrelated message ("roughly how many elements is that now?") - the same place asked about turn after turn
    about = sorted({" ".join(str(r.get("quote") or "").lower().split()) for r in got.get("brief") or []
                    if isinstance(r, Mapping) and (r.get("about") or {}).get("kind") in ("part", "feature", "face")
                    and not (r.get("about") or {}).get("ids") and r.get("quote")})
    asked_about = list(record.get("asked_about") or [])
    ask = question if question and question not in asked and not (about and set(about) <= set(asked_about)) else ""
    if ask:
        asked.append(ask)
        asked_about.extend(q for q in about if q not in asked_about)
    out = {"key": key, "read": got, "edits": edits, "asked": asked[-20:], "at": time.time(), "route": route,
           **({"asked_about": asked_about[-40:]} if asked_about else {})}
    save(sid, out)
    return out, ask


def mark_for_run(session: Any, *, owner_id: str = "") -> str:
    """NOTE-spec10, AT "GO": the words as they stand are kept for the run to read at its start (no model call here, so
    the approval never waits on a reading nor goes on without it). "current" when they are read already, "marked" when
    the run is to read them, "" when there is nothing to read (no route with a spec, the parts not measured). Never
    raises."""
    from meshpipeline.application.geometry_check import read_check
    sid = str(getattr(session, "id", "") or "")
    try:
        route = _route(session, read_check(sid))
        facts = _facts(sid) if route else None
        if facts is None:
            return ""
        words = words_of(session)
        key = key_of(words, facts)
        record = load(sid)
        if record.get("key") == key:
            return "current"
        record["for_run"] = {"key": key, "words": words, "route": route, "at": time.time(),
                             "owner_id": owner_id or str(getattr(session, "owner_id", "") or "")}
        save(sid, record)
        return "marked"
    except Exception as exc:  # noqa: BLE001 - the run reads what it can find
        logger.warning("model spec: the words were not kept for the run (%s: %s) - session=%s", type(exc).__name__,
                       str(exc)[:200], sid)
        return ""


def read_for_run(session_id: str, *, use_model: bool | None = None) -> str:
    """NOTE-spec10, AT THE RUN'S START: read the words kept at "go" when no reading of them landed since - waited for
    with no clock (a big part's brief takes minutes). "" when there was nothing to read, "read" when read now, "failed"
    when the reading could not be made (the run goes with the reading before, and says so). Blocking. Never raises."""
    try:
        record = load(session_id)
        pend = record.get("for_run")
        if not isinstance(pend, Mapping):
            return ""
        record.pop("for_run", None)
        if record.get("key") == pend.get("key"):
            save(session_id, record)
            return ""
        facts = _facts(session_id)
        words = [dict(w) for w in pend.get("words") or [] if isinstance(w, Mapping)]
        if facts is None or not words:
            save(session_id, record)
            return ""
        _read_into(session_id, record, words, facts, key_of(words, facts), route=str(pend.get("route") or ROUTE_FEA),
                   owner_id=str(pend.get("owner_id") or ""), use_model=use_model)
        return "read"
    except Exception as exc:  # noqa: BLE001 - said on the run by the caller
        logger.warning("model spec: the words kept for the run were not read (%s: %s) - session=%s",
                       type(exc).__name__, str(exc)[:200], session_id)
        return "failed"


def for_flow_run(spec: Mapping | None) -> dict | None:
    """NOTE-spec9: what a flow run takes from the spec - the mesh asks (options) and the brief's quotes for them; the
    FEA rows (connections, supports, loads, analyses, a body's shell or solid) belong to no flow mesh. CFDREQ-66: a
    body left out is the flow mesh's too (engines/flow_left_out takes it out of the CAD) - its name and treatment
    only. None when it asks nothing. Pure."""
    left = MS.left_out(spec) if isinstance(spec, Mapping) else []
    if not isinstance(spec, Mapping) or not (spec.get("options") or left):
        return None
    out = MS.empty()
    if spec.get("options"):
        out["options"] = copy.deepcopy(dict(spec["options"]))
    if spec.get("brief"):
        out["brief"] = copy.deepcopy(list(spec["brief"]))
    if left:
        bodies = spec.get("bodies") or {}
        out["bodies"] = {pid: {"name": (bodies.get(pid) or {}).get("name"), "treatment": "leave_out"} for pid in left}
    return out


def _edit_ok(path: str, value: Any) -> bool:
    """The fields the panel may set, and what each takes (one definition: contracts/model_spec.edit_ok)."""
    return MS.edit_ok(path, value)


def edit(session: Any, edits: list[Mapping]) -> dict | None:
    """The user's edits on the panel, kept on top of the reading (NOTE-spec3); None when one names nothing the panel
    may set. Answers the panel."""
    sid = str(getattr(session, "id", "") or "")
    rows = [{"path": str(e.get("path") or ""), "value": e.get("value"), "at": time.time()} for e in edits or ()
            if isinstance(e, Mapping)]
    if not rows or not all(r["path"] and _edit_ok(str(r["path"]), r["value"]) for r in rows):
        return None
    record = load(sid)
    record["edits"] = [*(record.get("edits") or []), *rows][-MAX_EDITS:]
    record.setdefault("read", MS.empty())
    save(sid, record)
    return view(session)


def treatments_edited(session_id: str) -> bool:
    """Whether the user set a body's shell / solid on the "Your model" card themselves (an edit of a treatment)."""
    try:
        edits = load(session_id).get("edits") or []
    except Exception:  # noqa: BLE001 - unread: no edit known
        return False
    return any(str(e.get("path") or "").endswith(".treatment") for e in edits if isinstance(e, Mapping))


def run_mesh_as(spec: Mapping | None, settled: str, *, edited: bool, texts: Sequence[str] = ()) -> str:
    """NOTE-spec7: SHELL OR SOLID FOR THE RUN, from the stage's settled choice (`settled`, shell_check.confirmed_choice)
    and the model spec. The spec's reading moves the run only where the user's words or clicks back it: a shell the
    spec reads stands when some of the user's words ask for a shell (`texts`) or the card was edited; a spec that
    reads every body solid turns a shell the words asked for into a solid only when the card was edited (a reading
    that made every body solid from "shell every panel, keep thick regions solid" meshed a shell ask as a solid,
    9 Dec). Pure."""
    from meshpipeline.application import purpose_map as pm

    said = MS.mesh_as(spec)
    if not said:
        return settled
    if said == pm.MESH_SHELL:
        asked = edited or any(pm.mesh_as_of(t).value == pm.MESH_SHELL
                              or (pm.mesh_as_of(t).unsure and pm._SHELL_WORDS.search(str(t or ""))) for t in texts)
        return pm.MESH_SHELL if asked or settled in (pm.MESH_SHELL, pm.MESH_MIXED) else settled
    if settled in (pm.MESH_SHELL, pm.MESH_MIXED) and not edited:
        return settled
    return said


def for_shell_run(spec: Mapping | None, bodies: Sequence[str] | None = None) -> dict | None:
    """The spec a shell run obeys when the words asked for a shell but the reading kept no body a shell (run_mesh_as
    held the shell): the body treatments dropped - a shell of every body that can be one, the rest kept solid by the
    run - everything else as read. NOTE-40: only when the reading made EVERY body solid (`bodies`: the part's body
    ids, else the spec's own): "keep this one solid, shell the rest" read as the one body solid and nothing of the
    rest leaves the rest a shell (body_treatment.plan) - dropping its "solid" meshed the block as a shell. Pure."""
    if spec is None:
        return None
    out = copy.deepcopy(dict(spec))
    if MS.mesh_as(out) == "shell":
        return out
    said = MS.treatments(out)
    every = [str(b) for b in (bodies if bodies else (out.get("bodies") or {}).keys())]
    if any(said.get(b) not in ("solid", "solid_hex", "leave_out") for b in every):
        return out                 # a body said nothing of: the run makes it a shell beside the solids said
    for row in (out.get("bodies") or {}).values():
        # NOTE-37: only a "solid" the reading set gives way to the shell the words asked; a body the user said to
        # leave out, or to sweep as hex, keeps it ("shell it and leave out the bolts" meshed the bolts, 11 Dec audit)
        if isinstance(row, dict) and row.get("treatment") == "solid":
            row.pop("treatment", None)
    return out


#: NOTE-spec17 (11 Dec): THE PLAN SAYS A MIX THE USER ASKED FOR. "This one solid, everything else a shell" showed on
#: the "Your model" card only; the plan card beside it said "Shell" on one run and "solid mesh" on the next.
RULE_PLAN_SAYS_THE_MIX = "NOTE-spec17"
_MIX_WORDS = {"shell": "shell", "solid": "solid", "solid_hex": "solid (hex)", "leave_out": "left out"}


def _named(ids: Sequence[str], names: Mapping[str, str]) -> str:
    """One or two parts by name (NOTE-52: as the Parts list names them), more by their count."""
    if len(ids) > 2:
        return f"{len(ids)} parts"
    return BN.listed(ids, names)


def mix_words(spec: Mapping | None, facts: Mapping | None) -> str:
    """NOTE-spec17: the plan card's "Mesh as" row for a model whose parts are said to be meshed differently - "Shell:
    5 parts; solid: Z_Panel". "" unless some part is said a shell and another something else (one kind for every part
    is the stage's own row). Pure."""
    said = MS.treatments(spec)
    if "shell" not in said.values() or len(set(said.values())) < 2:
        return ""
    names = {str(b["id"]): str(b.get("name") or "") for b in (facts or {}).get("bodies") or []}
    order = [i for i in names if i in said] + [i for i in said if i not in names]
    rows = []
    for kind, word in _MIX_WORDS.items():
        ids = [i for i in order if said[i] == kind]
        if ids:
            rows.append(f"{word}: {_named(ids, names)}")
    text = "; ".join(rows)
    return text[:1].upper() + text[1:]


#: NOTE-spec20: the plan card's engine and element words for a model whose parts are not all tetrahedra - the card
#: said "Engine: tetrahedral or shell mesh", "Elements: Tetrahedra, 10-node" and "Tetrahedral or shell mesh can mesh
#: this part" under "Use a hexahedral solid mesh" (dev, 11 Dec, cs_00005044)
PLAN_HEX_ENGINE = "hex mesh (hexahedra where the part sweeps)"
PLAN_HEX_ELEMENTS = "8-node hexahedra where the part sweeps; tetrahedra where it does not"


def plan_engine_words(kinds: Sequence[str] | None) -> str:
    """The engine as the plan card names it for a model of these treatments; "" when the stage's own name stands
    (every part a tetrahedral solid, or every part a shell). Pure."""
    k = set(kinds or ())
    if "solid_hex" in k and "shell" in k:
        return "shell and hex mesh"
    if "solid_hex" in k:
        return PLAN_HEX_ENGINE
    if "shell" in k and "solid" in k:
        return "shell and solid mesh"
    return ""


#: NOTE-spec28: why, beside the engine on the run box's "Choosing the engine" (dev, 11 Dec: every brick run said
#: "Tetrahedral or shell mesh - it meshes any solid or thin-walled part", then "Engine: Swept hex mesh (bricks)")
RUN_HEX_WHY = "you asked for hexahedra; a part that cannot be hexahedra is meshed with tetrahedra"
RUN_MIX_WHY = "each part is meshed the way your model sets it"
RULE_RUN_ENGINE = "NOTE-spec28"


def run_engine_line(spec: Mapping | None) -> str:
    """NOTE-spec28: the run box's engine line ("Mesh engine: <what it builds> - <why>") for a run whose model sets its
    parts to something other than all-tetrahedra or all-shell; "" when the engine's own line stands. Pure."""
    kinds = sorted(set(MS.treatments(spec).values()) - {"leave_out"})
    words = plan_engine_words(kinds)
    if not words:
        return ""
    why = RUN_HEX_WHY if set(kinds) <= {"solid_hex", "solid"} else RUN_MIX_WHY
    return f"Mesh engine: {words[0].upper()}{words[1:]} - {why}"


#: NOTE-spec30 (dev, 11 Dec, hex round 2): THE PLAN CARD NEVER SHOWS ANOTHER MESH THAN THE ONE ASKED WHILE THE WORDS
#: ARE READ. For about 50 s after "hex mesh, 2 mm" the card read "Engine: tetrahedral or shell mesh / Elements:
#: Tetrahedra, 10-node" with no Base size row, then changed to the hex card - a Proceed pressed in that window approved
#: a tetrahedral plan for a hex ask. And once "Proceed" was typed the words had moved on from the reading, so the card
#: of a brick run went back to tetrahedra. Two halves: (1) the plan's readers below keep the reading HELD while newer
#: words are read (the card changes when the new reading lands, never back to our default in between); (2) before any
#: reading is held, the card's engine and element rows say the notes are being read (application/card_read.
#: first_read_pending, intake_brief) - never a plan the words did not ask for.
RULE_CARD_WAITS = "NOTE-spec30"


def _held(record: Mapping | None) -> bool:
    """NOTE-spec30: whether a reading of the user's words is held (current or not)."""
    return bool(record) and isinstance(record.get("read"), Mapping) and bool(record.get("key"))


def plan_kinds(session: Any) -> list[str]:
    """The treatments the session's model sets, as last read (plan_mix's own reading; NOTE-spec30: kept while newer
    words are read); [] when nothing is held. Never raises."""
    try:
        sid = str(getattr(session, "id", "") or "")
        record = load(sid) if sid else {}
        if not record or record.get("route") == ROUTE_FLOW:
            return []
        facts = _facts(sid)
        if facts is None or not _held(record):
            return []
        return sorted({str(v) for v in MS.treatments(spec_of(record, facts)).values()} - {"leave_out"})
    except Exception as exc:  # noqa: BLE001 - the plan card as before
        logger.warning("model spec: the plan's treatments were not read (%s)", type(exc).__name__)
        return []


#: NOTE-spec23 (dev, 11 Dec, job 0207a014, "make the mesh hexahedral, 2 mm elements"): THE PLAN CARD SHOWS THE SIZE THE
#: MODEL SETS. The card said "Base size: 18.4 mm: our default" beside "Use 2 mm elements" on the model card - the
#: tetrahedral plan's default, while the bricks were built at the 2 mm typed.
RULE_PLAN_SIZE = "NOTE-spec23"


def plan_sizes(session: Any) -> dict[str, float]:
    """NOTE-spec23: the element size the session's model sets on each solid body that is meshed (hex or not), in mm,
    as last read (NOTE-spec30); {} when none is set. Never raises."""
    try:
        sid = str(getattr(session, "id", "") or "")
        record = load(sid) if sid else {}
        if not record or record.get("route") == ROUTE_FLOW:
            return {}
        facts = _facts(sid)
        if facts is None or not _held(record):
            return {}
        spec = spec_of(record, facts)
        kinds = MS.treatments(spec)
        out: dict[str, float] = {}
        for bid, b in (spec.get("bodies") or {}).items():
            if not isinstance(b, Mapping) or kinds.get(str(bid)) not in ("solid", "solid_hex"):
                continue
            try:
                v = float(b.get("size_mm") or 0.0)
            except (TypeError, ValueError):
                continue
            if v > 0:
                out[str(bid)] = v
        return out
    except Exception as exc:  # noqa: BLE001 - the plan card as before
        logger.warning("model spec: the plan's sizes were not read (%s)", type(exc).__name__)
        return {}


def plan_mix(session: Any) -> str:
    """mix_words for the session's model as it stands (the reading with the user's edits on top); "" while the words
    have moved on from the reading, or when nothing is held. Never raises."""
    try:
        sid = str(getattr(session, "id", "") or "")
        record = load(sid) if sid else {}
        if not record or record.get("route") == ROUTE_FLOW:
            return ""
        facts = _facts(sid)
        if facts is None or not _held(record):
            return ""
        return mix_words(spec_of(record, facts), facts)
    except Exception as exc:  # noqa: BLE001 - the plan card as before
        logger.warning("model spec: the plan's mix was not read (%s)", type(exc).__name__)
        return ""


def body_ids(session_id: str) -> list[str]:
    """The part's body ids as measured for the session ([] when not measured). Never raises."""
    try:
        return _ids(_facts(session_id))
    except Exception:  # noqa: BLE001 - unknown: the spec's own bodies stand for them
        return []


def for_run(session_id: str) -> dict | None:
    """The spec the run obeys: the reading with the edits on top, or None when it says nothing (NOTE-9). Never raises."""
    try:
        record = load(session_id)
        if not record:
            return None
        spec = spec_of(record, _facts(session_id))
        if record.get("route") == ROUTE_FLOW:
            return for_flow_run(spec)
        return spec if MS.said_anything(spec) else None
    except Exception as exc:  # noqa: BLE001 - the run as before
        logger.warning("model spec: not handed to the run (%s) - session=%s", type(exc).__name__, session_id)
        return None


__all__ = ["READING_WORDS", "RULE", "RULE_FLOW_BRIEF", "RULE_READ_AT_RUN", "SPEC_FILE", "UNREAD_WORDS", "edit",
           "facts_of", "for_flow_run", "for_run", "for_shell_run", "key_of", "load", "mark_for_run", "mix_words",
           "neighbours", "only_starts_the_run", "plan_mix", "body_ids", "read_for_run", "read_now", "run_mesh_as", "save", "spec_of", "treatments_edited", "view", "words_of"]
