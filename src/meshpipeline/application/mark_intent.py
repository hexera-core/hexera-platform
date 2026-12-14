# Responsibility: Read what a person wrote AT A MARK on a delivered mesh for what they mean, with the model, into the exact asks this product can make there (application/mark_asks kinds) - plus one plain sentence of what was understood; and turn the asks no route tool takes as such into the nearest one a route has (an "even" into the size measured round the mark).
# Boundaries: one model call per change run (kept with the change's reading, application/change_spec); the word rules (application/mark_asks) are the fast path before the run and the fallback when the model is off or fails. Plans nothing, meshes nothing: the routes' own tools make the asks (engines/fea_local_rework, engines/shell_mark, engines/mark_rework, the requirements).
# Collaborates with: application/change_spec.at_run_start (reads once per job, keeps the reading), application/pipeline_run (folds the asks into the run's notes), engines/fea_driver and engines/cfd_requirements (resolve before the requirements are read), application/mark_results (the "Understood: ..." of each mark's row).
"""A MARK'S WORDS ARE READ FOR WHAT THEY MEAN (docs/RULES.md VER-any6..VER-any8).

VER-any6  At a change run's start the words of each mark (and the shared words a mark took) are read by the model, with
       what is marked (a spot and its radius, or the faces picked, in plain words), the route (solid FEA, shell, flow and
       its mesher) and the asks this product can make at a mark there. It answers with one or more of those asks, exact
       (kind and its numbers), and one short sentence of what it understood. Code then runs exactly those tools, and a
       result is kept only when it is not worse (the routes' own keep / undo rules). The model off, failed or answering
       nothing usable: the word rules' reading stands, said in the log. Words it cannot map to any ask: nothing is made
       there, and the row says what was understood, that it cannot be done at a spot yet, and what can be said instead
       - never a silent look.
VER-any7  "even": the marked area re-laid at the element size measured just round it, graded into the mesh kept round it
       (the size is the surroundings' measured size, never a factor). On a solid FEA mesh it is made there on the
       delivered mesh; on a route with no local tool it is a size asked at the mark, the size measured round it.
VER-any8  "smooth": a gentler change of size through the marked area - re-laid with its sizes smoothed and graded from
       the mesh round it, kept only when its largest size step falls and its worst shape holds. Where a route has no
       such tool it is made as better shapes there (the shell's own evening-out), said as the next best.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RULE = "VER-any6"
RULE_EVEN = "VER-any7"
RULE_SMOOTH = "VER-any8"
MODEL_NAME = "MarkIntent"
#: the model's answer is waited for this long at most; past it the word rules' reading stands
TIMEOUT_S = 90.0
MAX_TOKENS = 2_000
ROUTES = ("solid", "shell", "flow")
#: the asks a mark can carry on each route (application/mark_asks kinds), as the model is told them
CAN: dict[str, tuple[str, ...]] = {
    "solid": ("finer", "coarser", "size", "quality", "even", "smooth"),
    "shell": ("finer", "coarser", "size", "quality", "even", "smooth"),
    "flow": ("finer", "coarser", "size", "quality", "even", "smooth", "layers"),
}
_ABOUT = {
    "finer": '{"kind": "finer", "factor": 0.5} - smaller elements there; factor = new size / size there now '
             '(0.75 a bit, 0.5 plain, 0.33 a lot)',
    "coarser": '{"kind": "coarser", "factor": 2.0} - larger elements there; factor = new size / size there now '
               '(1.33 a bit, 2 plain, 3 a lot)',
    "size": '{"kind": "size", "size_mm": 2.0} - an element size there, in mm, only when they gave or plainly implied one',
    "quality": '{"kind": "quality", "metric": ""} - better element shapes there, the same size (bad, distorted, skewed '
               'or stretched cells, "fix the quality metrics", "clean this up"); metric one of skewness, '
               'non_orthogonality, aspect_ratio, jacobian, warpage, or "" for the worst one there',
    "even": '{"kind": "even"} - the marked area re-laid at the element size measured just round it and blended into the '
            'mesh round it (cells clumped, crowded, too dense or too sparse against their neighbours, "make it even '
            'with the cells around it", "match the rest")',
    "smooth": '{"kind": "smooth"} - a gentler change of size through the marked area ("the size jumps here", '
              '"smoother here", "a smoother transition")',
    "layers": '{"kind": "layers", "layers": 5} or {"kind": "layers", "layers_more": 2} or '
              '{"kind": "layers", "first_mm": 0.01} or {"kind": "layers", "first_factor": 0.5} - the wall layers there',
}
#: VER-mark33: on these routes a finer / size ask may run ALONG THE EDGE at the mark (engines/fea_local_rework makes
#: it as bands parallel to that edge), told to the model as one more line
ALONG_ROUTES = ("solid",)
ALONG = ('- on a "finer" or "size" ask only, add "along": "edge" when they want it ALONG AN EDGE of the part that runs '
         'through the mark, not just at the spot ("finer along this edge", "refine the trailing edge", "the whole '
         'rim", "all along here"): it is then made in bands parallel to that whole edge, as far in from it as the mark '
         'is big. Leave it out for a spot ("finer here").')
#: what a person can say at a mark instead, when their words map to nothing a mark can do
SAY_INSTEAD = ('You can say "finer here", "coarser here", a size such as "2 mm here", "better shapes here", "even it out '
               'with the cells around it" or "smoother sizes here".')
CANNOT = "That can't be done at a spot yet, so nothing was changed there."
#: a size measured round a mark within this share of the size at it: the area is already the size round it
EVEN_SAME = 0.15


# #
# what is read
# #

def _ask_of(n: Mapping) -> dict:
    m = n.get("mark")
    a = m.get("ask") if isinstance(m, Mapping) else None
    return dict(a) if isinstance(a, Mapping) else {}


def _where(n: Mapping) -> str:
    m: Mapping = n["mark"] if isinstance(n.get("mark"), Mapping) else {}
    labels = [str(f.get("label") or f.get("id") or "") for f in n.get("faces") or () if isinstance(f, Mapping)]
    try:
        from meshpipeline.cad.face_map import plain_label
        labels = [plain_label(x) or x for x in labels]
    except Exception:  # noqa: BLE001 - the labels as they are
        pass
    on = ", ".join(x for x in labels[:3] if x)
    if m.get("picked"):
        return f"the face(s) they picked: {on}" if on else "the faces they picked"
    r = float(m.get("radius_m") or 0.0) * 1e3
    if not r:
        return f"a spot on {on}" if on else "a spot"
    return f"a spot {r:.3g} mm in radius" + (f" on {on}" if on else "")


def items_of(notes: Any) -> list[dict]:
    """The marks of THIS change whose words are read: [{"mark", "words", "where", "button"?, "rules"}] - a mark sent with
    a button and no words of its own is left to the button."""
    from meshpipeline.application.change_spec import change_job
    job = change_job(notes)
    if not job:
        return []
    out = []
    for n in notes or ():
        if not (isinstance(n, Mapping) and str(n.get("change_of") or "") == job and isinstance(n.get("mark"), Mapping)):
            continue
        a = _ask_of(n)
        words = " ".join(str(n.get("text") or a.get("words") or "").split())
        if not words or str(a.get("source") or "") == "button":
            continue
        ordinal = int(n["mark"].get("ordinal") or 0)
        out.append({"mark": ordinal, "words": words[:500], "where": _where(n),
                    **({"button": a["kind"]} if a.get("source") == "both" and a.get("kind") else {}),
                    "rules": str(a.get("kind") or "")})
    return out


def messages(items: Sequence[Mapping], *, route: str, engine: str = "") -> list[dict]:
    """The model's messages: the asks this route can make at a mark, and each mark's words and place."""
    route = route if route in CAN else "solid"
    kinds = CAN[route]
    what = {"solid": "a solid FEA mesh (tetrahedra)", "shell": "a shell FEA mesh (quads and triangles on mid-surfaces)",
            "flow": "a flow (CFD) mesh"}[route]
    system = (
        "A person marked places on a finished mesh and wrote what they want there. Read what they MEAN, the way an "
        "experienced meshing engineer would, and answer with the exact asks this product can make at a mark. The mesh "
        f"is {what}{f', made by {engine}' if engine else ''}. The asks you may use (no others):\n"
        + "\n".join(f"- {_ABOUT[k]}" for k in kinds)
        + (f"\n{ALONG}" if route in ALONG_ROUTES else "")
        + "\nRules: one or more asks per mark, in the order they matter; never invent a number they did not give or "
          "plainly imply (a factor for \"finer\" / \"coarser\" is fine). If they only doubt the mesh or ask a question "
          "about it, give no asks and \"look\": true. If they want something none of these asks can do at a spot, give "
          "no asks and say what they want in \"understood\". \"understood\": one short plain sentence, in their "
          "language, of what they want there (\"Even out the cells here with those around them.\").\n"
          'Answer JSON only: {"marks": [{"mark": <n>, "asks": [...], "understood": "...", "look": false}]}')
    user = json.dumps({"marks": [{k: v for k, v in it.items() if k != "rules"} for it in items]}, ensure_ascii=False)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _one(raw: Any, route: str) -> dict | None:
    """One ask of the model's answer, checked against what the route can make (None when it is not one)."""
    from meshpipeline.application.mark_asks import METRICS
    if not isinstance(raw, Mapping):
        return None
    k = str(raw.get("kind") or "").strip().lower()
    if k not in CAN.get(route, CAN["solid"]):
        return None
    out: dict[str, Any] = {"kind": k}
    if k in ("finer", "coarser"):
        f = _num(raw.get("factor"))
        if f is None or not (0.05 < f < 20):
            f = 0.5 if k == "finer" else 2.0
        if (k == "finer") != (f < 1.0):
            f = 1.0 / f
        out["factor"] = round(min(max(f, 0.1), 5.0), 4)
    elif k == "size":
        mm = _num(raw.get("size_mm"))
        if mm is None or not (0 < mm < 1e5):
            return None
        out["size_mm"] = mm
    elif k == "quality":
        met = str(raw.get("metric") or "").strip().lower()
        out["metric"] = met if met in METRICS else ""
    elif k == "layers":
        for key in ("layers", "layers_more"):
            v = _num(raw.get(key))
            if v is not None and v == int(v) and 0 < abs(v) <= 60:
                out[key] = int(v)
        for key in ("first_mm", "first_factor"):
            v = _num(raw.get(key))
            if v is not None and v > 0:
                out[key] = v
        if len(out) == 1:
            out["layers_more"] = 2
    if not out.get("metric"):
        out.pop("metric", None)
    if k in ("finer", "size") and route in ALONG_ROUTES and str(raw.get("along") or "").strip().lower() == "edge":
        out["along"] = "edge"                             # VER-mark33
    return out


def parse(text: Any) -> dict | None:
    """The model's answer as one JSON object (None when it holds none)."""
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", str(text or "").strip())
    start = raw.find("{")
    if start < 0:
        return None
    try:
        got, _end = json.JSONDecoder().raw_decode(raw[start:])
    except json.JSONDecodeError:
        return None
    return got if isinstance(got, dict) else None


def checked(answer: Mapping | None, items: Sequence[Mapping], route: str) -> dict[str, dict]:
    """{"<mark>": {"asks": [...], "understood": str, "look": bool}} for the marks asked about, from the model's answer:
    every ask checked against what the route can make; a mark the answer leaves out is not in it."""
    asked = {int(it["mark"]) for it in items}
    out: dict[str, dict] = {}
    for r in (answer or {}).get("marks") or ():
        if not isinstance(r, Mapping):
            continue
        k = int(_num(r.get("mark")) or 0)
        if k not in asked:
            continue
        asks = [a for a in (_one(x, route) for x in r.get("asks") or ()) if a is not None][:4]
        out[str(k)] = {"asks": asks, "understood": " ".join(str(r.get("understood") or "").split())[:300],
                       "look": bool(r.get("look")) and not asks}
    return out


async def _ask_model(msgs: list[dict], *, session_id: str, owner_id: str) -> Any:
    from meshpipeline.contracts import model_inference as llm_router
    got = await llm_router.call_intake_model(messages=msgs, job_id=f"mark-{session_id}", user_id=owner_id,
                                             name=MODEL_NAME, max_tokens=MAX_TOKENS)
    if not getattr(got, "ok", True):
        raise RuntimeError(str(getattr(got, "failure_marker", "") or "no answer"))
    return got


async def read(notes: Any, *, route: str, engine: str = "", session_id: str = "", owner_id: str = "",
               use_model: bool = True, ask_fn=None, timeout_s: float = TIMEOUT_S) -> dict:
    """VER-any6: {"by": "model" | "rules", "route", "marks": {...}, "failed": why} for this change's marks with words;
    {} when there are none. Never raises: a failed or empty answer leaves the word rules' reading ("by": "rules")."""
    items = items_of(notes)
    if not items:
        return {}
    route = route if route in CAN else "solid"
    base = {"route": route, "marks": {}, "words": {str(it["mark"]): it["words"] for it in items}}
    if not use_model and ask_fn is None:
        return {**base, "by": "rules", "failed": "the model is off for this run"}
    call = ask_fn or (lambda m: _ask_model(m, session_id=session_id, owner_id=owner_id))
    try:
        got = call(messages(items, route=route, engine=engine))
        if asyncio.iscoroutine(got) or isinstance(got, asyncio.Future):
            got = await asyncio.wait_for(got, timeout=timeout_s)
        text = getattr(got, "assistant_text", None)
        answer = parse(text if text is not None else got)
        if answer is None:
            return {**base, "by": "rules", "failed": "the answer held no JSON object"}
        marks = checked(answer, items, route)
        if not marks:
            return {**base, "by": "rules", "failed": "the answer named none of the marks"}
        return {**base, "by": "model", "marks": marks, "failed": ""}
    except Exception as exc:  # noqa: BLE001 - provider weather: the word rules' reading stands
        why = f"no answer within {timeout_s:g} s" if isinstance(exc, (asyncio.TimeoutError, TimeoutError)) else \
            f"{type(exc).__name__}: {str(exc)[:120]}"
        logger.warning("mark intent: the marks' words were not read by the model (%s) - the word rules stand", why)
        return {**base, "by": "rules", "failed": why}


def read_sync(notes: Any, **kw) -> dict:
    """read() from a worker thread (its own event loop). Never raises."""
    try:
        return asyncio.run(read(notes, **kw))
    except Exception as exc:  # noqa: BLE001 - the rules stand
        return {"by": "rules", "marks": {}, "failed": type(exc).__name__}


# #
# folded into the run's notes
# #

def fold(notes: Any, reading: Mapping | None) -> list:
    """The run's notes with each read mark's ask as the model read it (VER-any6): its asks (the first, the rest as
    `also`), what it understood, and "by": "model"; a mark it could map to nothing keeps kind "words" with "cannot";
    a plain doubt becomes a look. Marks the model did not read keep the word rules' ask ("by": "rules")."""
    notes = list(notes or [])
    # the reading read() returns, or its "marks" alone
    marks = (reading or {}).get("marks") if isinstance((reading or {}).get("marks"), Mapping) else (reading or {})
    if not isinstance(marks, Mapping) or not marks:
        return notes
    from meshpipeline.application.change_spec import change_job
    job = change_job(notes)
    out = []
    for n in notes:
        if not (isinstance(n, Mapping) and isinstance(n.get("mark"), Mapping) and str(n.get("change_of") or "") == job):
            out.append(n)
            continue
        got = marks.get(str(int(n["mark"].get("ordinal") or 0)))
        old = _ask_of(n)
        if not isinstance(got, Mapping) or str(old.get("source") or "") == "button":
            out.append(n)
            continue
        words = " ".join(str(n.get("text") or old.get("words") or "").split())
        said = str(got.get("understood") or "")
        asks = [dict(a) for a in got.get("asks") or () if isinstance(a, Mapping)]
        common = {"words": words, "source": old.get("source") or "words", "by": "model",
                  **({"understood": said} if said else {})}
        if asks:
            first = {**asks[0], **common}
            if len(asks) > 1:
                first["also"] = [{**a, "words": words, "source": common["source"]} for a in asks[1:]]
            ask = first
        elif got.get("look"):
            ask = {"kind": "look", **common}
        else:
            ask = {"kind": "words", **common, "cannot": True}
        out.append({**n, "mark": {**n["mark"], "ask": ask}})
    return out


# #
# what a route can make of "even" and "smooth"
# #

def size_around_mm(prev: Path | str | None, mark: Mapping, faces: Sequence[str] = ()) -> tuple[float | None, float | None]:
    """(the mean surface edge in mm just round the mark - between its radius and twice it, off the faces picked -, the
    mean edge at the mark) on the delivered mesh `prev`. (None, None) when it cannot be measured."""
    import numpy as np

    from meshpipeline.engines import mark_measure as MM
    s = MM.surface(prev)
    if not s:
        return None, None
    allf = list(s["faces"])
    tri = np.concatenate([s["faces"][f] for f in allf]) if allf else np.zeros((0, 3), int)
    if not len(tri):
        return None, None
    P = s["xyz"][tri]
    cen = P.mean(axis=1)
    # VER-mark36: an assembly's picked faces (Part_k_Face_j) by the mesh's own name map
    picked = MM.keys_of(s, faces) if mark.get("picked") else []
    if picked:
        mine = np.concatenate([s["faces"][f] for f in picked])
        Q = s["xyz"][mine]
        c = Q.reshape(-1, 3).mean(axis=0)
        r = float(np.linalg.norm(Q.reshape(-1, 3) - c, axis=1).max())
        on = np.zeros(len(tri), bool)
        off = 0
        for f in allf:
            n = len(s["faces"][f])
            on[off:off + n] = f in picked
            off += n
    else:
        c = np.asarray([float(x) for x in (mark.get("center_m") or [0, 0, 0])[:3]])
        r = float(mark.get("radius_m") or 0.0)
        on = np.linalg.norm(cen - c, axis=1) <= r
    if not r:
        return None, None
    d = np.linalg.norm(cen - c, axis=1)

    def edge(sel: np.ndarray) -> float | None:
        p = P[sel]
        if not len(p):
            return None
        e = np.concatenate([np.linalg.norm(p[:, a] - p[:, b], axis=1) for a, b in ((0, 1), (1, 2), (2, 0))])
        return float(e.mean()) * 1e3

    ring = (~on) & (d <= 2.0 * r)
    if ring.sum() < 6:
        ring = (~on) & (d <= 3.0 * r)
    return edge(ring), edge(on)


def resolve(ws: Path | str, state: Any, *, route: str) -> int:
    """VER-any7 / VER-any8, before a route reads its requirements: each "even" of this change's marks becomes the size
    measured just round the mark on the delivered mesh (kind "size", intent "even"), so every route's size tools make
    it; on a route with no local "smooth" tool (shell, flow) a "smooth" is made as better shapes there (intent
    "smooth", the next best, said). On a solid FEA mesh "smooth" stays: the local rework makes it. The run's notes are
    changed in place; returns how many asks were turned. Never raises."""
    try:
        from meshpipeline.application.change_spec import change_job
        from meshpipeline.engines import mark_measure as MM
        notes = (state or {}).get("user_notes") if isinstance(state, Mapping) else None
        if not notes:
            return 0
        job = change_job(notes)
        prev: Path | None = None
        fetched = False
        turned = 0
        for i, n in enumerate(notes):
            if not (isinstance(n, Mapping) and isinstance(n.get("mark"), Mapping) and str(n.get("change_of") or "")
                    == job):
                continue
            a = _ask_of(n)
            subs = [a, *[dict(x) for x in a.get("also") or () if isinstance(x, Mapping)]]
            if not any(s.get("kind") in ("even", "smooth") for s in subs):
                continue
            faces = [str(f.get("id")) for f in n.get("faces") or () if isinstance(f, Mapping) and f.get("id")]
            new = []
            for s in subs:
                k = s.get("kind")
                if k == "even":
                    if not fetched:
                        prev, fetched = MM.previous_mesh(Path(ws), job), True
                    around, at = size_around_mm(prev, n["mark"], faces)
                    if around and at and abs(at - around) <= EVEN_SAME * around:
                        # already the size round it: what is left to even out is the shapes
                        s = {**s, "kind": "quality", "intent": "even", "around_mm": round(around, 4),
                             "at_mm": round(at, 4)}
                    elif around:
                        s = {**s, "kind": "size", "size_mm": round(around, 4), "intent": "even",
                             "around_mm": round(around, 4), **({"at_mm": round(at, 4)} if at else {})}
                    else:
                        s = {**s, "kind": "quality", "intent": "even"}
                    turned += 1
                elif k == "smooth" and route != "solid":
                    s = {**s, "kind": "quality", "intent": "smooth"}
                    turned += 1
                new.append(s)
            first = {k2: v for k2, v in new[0].items() if k2 != "also"}
            if len(new) > 1:
                first["also"] = new[1:]
            notes[i] = {**n, "mark": {**n["mark"], "ask": first}}
        return turned
    except Exception:  # noqa: BLE001 - never the asks as they were: a route with no tool for them would answer nothing
        logger.warning("mark intent: even / smooth not resolved", exc_info=True)
        return _as_quality(state, route=route)


def _as_quality(state: Any, *, route: str) -> int:
    """The floor under resolve: when the size round a mark could not be worked out, an "even" (and, off the solid
    route, a "smooth") is made as better shapes there - the next best every route has a tool for - so the mark is
    never left with an ask no tool answers (a row with no words). Never raises."""
    turned = 0
    try:
        notes = (state or {}).get("user_notes") if isinstance(state, Mapping) else None
        for i, n in enumerate(notes or ()):
            if not (isinstance(n, Mapping) and isinstance(n.get("mark"), Mapping)):
                continue
            a = n["mark"].get("ask")
            if isinstance(a, Mapping) and (a.get("kind") == "even" or (a.get("kind") == "smooth" and route != "solid")):
                notes[i] = {**n, "mark": {**n["mark"], "ask": {**a, "kind": "quality", "intent": str(a["kind"])}}}
                turned += 1
    except Exception:  # noqa: BLE001
        logger.warning("mark intent: the floor under even / smooth failed", exc_info=True)
    return turned


# #
# what is said
# #

def understood(ask: Mapping | None) -> str:
    """The model's sentence of what it understood at a mark, as a sentence ("" when the rules read it)."""
    s = " ".join(str((ask or {}).get("understood") or "").split()).strip()
    if not s:
        return ""
    s = s[:1].upper() + s[1:]
    return s if s.endswith((".", "!", "?")) else s + "."


def with_understood(row: dict, ask: Mapping | None) -> dict:
    """VER-any6: a mark's result row with what was understood first ("Understood: even out the cells here. ...");
    a mark whose words map to nothing a mark can do says so, with what can be said instead."""
    u = understood(ask)
    if (ask or {}).get("cannot"):
        row.update(status="not_done", said=(f"Understood: {u[:1].lower() + u[1:]} " if u else "") + CANNOT,
                   measured=[], **{"try": SAY_INSTEAD})
        row.pop("why_not", None)
        return row
    a = ask or {}
    if a.get("intent") == "smooth" and a.get("kind") == "quality" and SMOOTH_NEXT_BEST not in str(row.get("said") or ""):
        # VER-any8: the next best on a route with no size-smoothing tool, said
        row["said"] = (str(row.get("said") or "").rstrip() + " " + SMOOTH_NEXT_BEST).strip()
        if row.get("status") == "done":
            row["status"] = "partly"
            row.setdefault("why_not", SMOOTH_NEXT_BEST)
    if a.get("intent") == "even" and a.get("kind") == "size" and a.get("around_mm") and \
            "round it" not in str(row.get("said") or ""):
        row["said"] = (str(row.get("said") or "").rstrip() + " " +
                       EVEN_SAID.format(mm=float(a["around_mm"]))).strip()
    if u:
        said = str(row.get("said") or "")
        if not said.lower().startswith("understood"):
            row["said"] = f"Understood: {u[:1].lower() + u[1:]} " + said
        row["understood"] = u
    return row


#: VER-any8: said when "smooth" was made as better shapes (shell, flow)
SMOOTH_NEXT_BEST = ("This kind of mesh has no tool to smooth the sizes at a spot, so the next best was made: better "
                    "element shapes there.")
#: VER-any7: said when "even" was made as a size at the mark (a route with no local tool)
EVEN_SAID = "The size asked there was the size measured round it on the last mesh, {mm:.2g} mm."


__all__ = ["CAN", "CANNOT", "EVEN_SAME", "MODEL_NAME", "ROUTES", "RULE", "RULE_EVEN", "RULE_SMOOTH", "SAY_INSTEAD",
           "checked", "fold", "items_of", "messages", "parse", "read", "read_sync", "resolve", "size_around_mm",
           "understood", "with_understood"]
