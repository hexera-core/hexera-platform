# Responsibility: Turn "Request a change" on a delivered mesh (marks on the model plus words) into a requirement of a new run of the same part.
# Boundaries: pure readers and builders - the route owns the transaction and the dispatch; the reply is written by agents/intake/change_reply.
# Collaborates with: cad/face_map (the upload's own faces), application/face_pick (the session's face map), contracts/user_notes (the note), application/dispatch_contract (the new run's payload).
"""A CHANGE ASKED ON A DELIVERED MESH IS A REQUIREMENT, AND IT REBUILDS (docs/RULES.md VER-9..VER-12).

The person marks spots on the finished mesh, types what they want, and sends it. When the words ask for a
change ("finer here", "2 mm on this hole") it is a mesh requirement for a NEW run of the same part, exactly
like a message sent with faces picked at the plan step (NOTE-17): each mark is tied to the CAD face(s) under
it through the upload's own face map, the words become one more of the user's notes carrying those faces,
and the new run keeps everything the finished run had (its dispatch payload: the confirmed setup, the saved
settings as read then, every earlier note). The reviewer does not decide whether the change happens; it
reviews the new mesh afterwards with the change in its brief.

Words that only doubt the mesh ("this looks bad, look again") ask for a second look, not a change: they keep
the reviewer's re-inspection of the same mesh (VER-11).
"""
from __future__ import annotations

import copy
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

#: VER-9: a change asked on a delivered mesh is a requirement of a new run, never a review of the old one
RULE_CHANGE_RUN = "VER-9"
#: VER-10: each mark is tied to the CAD face(s) under it, in the upload's own frame and unit
RULE_MARK_FACES = "VER-10"
#: VER-11: words that only doubt the mesh keep the reviewer's re-inspection, with marks it can show
RULE_DOUBT_REVIEW = "VER-11"
#: VER-12: the reply to a change request is written by the model, under the plan step's guard
RULE_REPLY = "VER-12"

#: what a request is, as the route answers it
KIND_CHANGE = "change"      # a new run with the requirement added
KIND_REVIEW = "review"      # the reviewer looks again at the same mesh (the old dispute path)
KIND_ASK = "ask"            # nothing could be tied to the part: nothing starts, we ask for the spot again
KIND_CANNOT = "cannot"      # every ask is one this kind of mesh cannot make at a spot: nothing starts, said why

#: VER-mark25: a layer or cell-shape ask at a spot is met on the built mesh, beside the mesher, only by these flow meshes
#: (engines/mark_rework.rework_beside_mesher in each one's runner); on any other flow mesh it is said before the run,
#: and when it is all that was asked nothing is rebuilt (a hex core's "thinner first layer here" came back unchanged
#: after a 7.8-minute rebuild, 10 Dec)
RULE_CANNOT_HERE = "VER-mark25"
REWORK_ENGINES = frozenset({"bodyfit", "cfmesh", "netgen", "snappy"})
#: the asks met on the built mesh (a size is met by the mesher as it meshes; a look is a second look)
BUILT_MESH_KINDS = ("quality", "layers")

#: VER-17: the new run is made from the upload; when the file is no longer kept nothing can start, and this is said
UPLOAD_GONE = ("The file this run was made from is no longer kept, so I can't start a new run from it. "
               "Upload the file again and ask for the change there.")

#: VER-18: an accepted mesh is judged again against the bar the person stated; nothing is rebuilt
ACCEPT_REPLY = ("On Proceed I'll check the same mesh again against what you said is good enough for your study, and "
                "tell you what it finds. Nothing is rebuilt.")
#: A CHANGE STARTS ONLY BY ITS CARD'S PROCEED (Areen, 18 Dec): how every reply to one ends before that
ON_THE_CARD = "It's on the card: press Proceed to start it"

#: a face other than the one under the mark is meant only when the whole face is about the mark's size: the
#: wall of a hole or a fillet inside the circle, never a large face that merely passes under it
SMALL_FACE_SHARE = 4.0
#: the most faces one request ties (face_pick.MAX_PICKS, the plan step's own cap)
MAX_FACES = 20

#: VER-any1: with "rebuild", any words that are not plainly a doubt or a question about the mesh start a change run -
#: no list of words decides what counts as a change (application/mark_asks.plainly_doubt)
RULE_ANY_WORDS = "VER-any1"
# words that name ONE place, in the singular (NOTE-21's sense)
_ONE_PLACE = re.compile(r"\b(?:this|that|the)\s+(?:\w+\s+)?(?:hole|bore|fillet|edge|face|notch|corner|spot|area|"
                        r"region|slot|boss|rib|wall|groove|chamfer)\b(?!s)", re.I)


def _words(text: Any) -> str:
    return " ".join(str(text or "").split())


def is_change(comment: Any) -> bool:
    """VER-9 / VER-11 / VER-any1, decided in code from the words: ANY words are a requirement of a new run (the run's
    own readers read them: sizes, counts, shell / solid / hex, leaving a body out, element order, the analysis...),
    except words that only doubt the mesh, ask for a second look or ask a question about it ("this looks wrong", "look
    again", "why is it so coarse here?"), and no words at all - those are a review. A doubt that also names a change
    ("I think it should be a shell") is a change."""
    from meshpipeline.application import mark_asks as MA

    words = _words(comment)
    return bool(words) and not MA.plainly_doubt(words)


#: VER-9 / PLAN-fea-36: "finer" / "coarser" with no number, on a change request - the one step against the size the
#: delivered mesh had at the marked faces
_FINER_WORDS = re.compile(r"\b(?:finer|refine\w*|denser|smaller|more elements|more cells)\b", re.I)
_COARSER_WORDS = re.compile(r"\b(?:coarser|coarsen\w*|bigger|larger|fewer elements|fewer cells)\b", re.I)
SIZE_STEP_FINER = "about half the size the last mesh had there"
SIZE_STEP_COARSER = "about twice the size the last mesh had there"


def size_step(comment: Any) -> str:
    """What a change request's words do to the size at the marked faces, in a few plain words: "finer" with no
    number halves what the delivered mesh had there, "coarser" doubles it (PLAN-fea-36 on a change request); a typed
    size (a number) is the size asked, said by its own words - "" then, and for words that set no size."""
    words = _words(comment)
    if not words or re.search(r"\d", words):
        return ""
    if _FINER_WORDS.search(words):
        return SIZE_STEP_FINER
    if _COARSER_WORDS.search(words):
        return SIZE_STEP_COARSER
    return ""


def one_place_words(comment: Any) -> bool:
    """The words name one place in the singular ("this hole", "that edge")."""
    return bool(_ONE_PLACE.search(_words(comment)))


# ------------------------------------------------------------------------------------- marks -> faces ----
@dataclass(frozen=True)
class MarkFaces:
    """One mark, tied: the faces it means ({id, label, sig}), the face right under it first. `faces` empty when
    the mark is on no face of the part (off the part, on a cut through it)."""

    ordinal: int
    faces: tuple[dict, ...] = ()
    radius_m: float = 0.0

    @property
    def tied(self) -> bool:
        return bool(self.faces)


def _point(flag: Mapping) -> tuple[float, float, float] | None:
    try:
        p = (float(flag["x"]), float(flag["y"]), float(flag["z"]))
    except (KeyError, TypeError, ValueError):
        return None
    return p if all(math.isfinite(v) for v in p) else None


def radius_of(flag: Mapping, *, span_factor: float) -> float:
    """The mark's radius in metres: the viewer sends `span` = its radius times the span factor
    (ui/js/viewer/viewer.js placeMarker, settings VIEWER_FLAG_SPAN_FACTOR)."""
    try:
        span = float(flag.get("span") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(span) or span <= 0 or span_factor <= 0:
        return 0.0
    return span / span_factor


def _near_faces(fm, p, r: float) -> dict[int, float]:
    """Face index -> its nearest distance to p (map metres), for every face that comes within r of p."""
    import numpy as np

    from meshpipeline.cad import face_map as FM

    if r <= 0 or not len(fm.tris):
        return {}
    xyz = fm.xyz.astype(float)
    a, b, c = (xyz[fm.tris[:, k]] for k in range(3))
    q = np.asarray(p, dtype=float)
    lo = np.minimum(np.minimum(a, b), c) - r
    hi = np.maximum(np.maximum(a, b), c) + r
    near = np.nonzero(np.all((lo <= q) & (q <= hi), axis=1))[0]
    if not len(near):
        return {}
    closest = FM._closest_on_triangles(q, a[near], b[near], c[near])
    dist = np.linalg.norm(closest - q, axis=1)
    out: dict[int, float] = {}
    for t, d in zip(near, dist, strict=True):
        if d <= r:
            k = int(fm.label[t])
            out[k] = min(out.get(k, math.inf), float(d))
    return out


def resolve_marks(fm, flags: Sequence[Mapping], *, scale: float = 1.0, span_factor: float) -> list[MarkFaces]:
    """VER-10: each mark tied to the CAD face(s) under it. A mark's point is in the delivered mesh's frame, in
    metres (contracts/mesh_units: every delivered mesh is in metres, in the part's own frame); the face map is in
    the skin's metres when it was made, and `scale` is the skin's unit now over the map's (face_pick.current), so
    the point is divided by it exactly as a click on the stage is (cad/face_map.face_at). The face right under the
    point is always meant; another face within the mark's radius is meant too when the whole face is about the
    mark's size (the wall of the hole the circle is drawn round, a fillet inside it) - a big face that only passes
    under the circle is not. A mark on no face (off the part, or on a cut face inside it) ties nothing."""
    from meshpipeline.cad import face_map as FM

    out: list[MarkFaces] = []
    s = float(scale) if scale and math.isfinite(scale) and scale > 0 else 1.0
    for i, flag in enumerate(flags, 1):
        p = _point(flag)
        r_m = radius_of(flag, span_factor=span_factor)
        picked = picked_faces(fm, flag, scale=s)
        if picked:
            # VER-mark5: faces the person PICKED on the finished mesh are the faces - never re-guessed from the point
            out.append(MarkFaces(i, tuple(picked), r_m))
            continue
        if p is None or fm is None:
            out.append(MarkFaces(i, (), r_m))
            continue
        q = tuple(v / s for v in p)          # the map's own metres
        r_map = r_m / s
        normal = flag.get("normal") if isinstance(flag.get("normal"), (list, tuple)) else None
        under = FM.face_at(fm, p, normal, scale=s)
        near = _near_faces(fm, q, r_map)
        if under is None and near:
            # the point sits just off the skin (a shell's mid-surface, a cell centre on a curved wall): the
            # nearest face inside the circle is the one under it
            under = min(near, key=lambda k: near[k])
        if under is None:
            out.append(MarkFaces(i, (), r_m))
            continue
        chosen = [under]
        r_mm = r_map * 1000.0
        for k in sorted(near, key=lambda k: near[k]):
            if k != under and float(max(fm.extent_mm[k])) <= SMALL_FACE_SHARE * 2.0 * r_mm:
                chosen.append(k)
        faces = tuple({"id": fm.names[k], "label": FM.label(fm, k), "sig": FM.signature(fm, k, scale=s)}
                      for k in chosen)
        out.append(MarkFaces(i, faces, r_m))
    return out


#: CHAT-llm13: a change asked in the chat goes as one mark per picked face, as the Changes box sends a picked face
RULE_CHAT_CHANGE = "CHAT-llm13"


def flags_of_picked(faces: Sequence[Mapping], *, span_factor: float, limit: int = 20) -> list[dict]:
    """CHAT-llm13: the marks a change asked in the chat sends - one per face the message carries, as the Changes box
    sends a picked face: the face itself (taken as picked, VER-mark5), and where it is from its signature (centre and
    normal in the delivered mesh's metres, a radius from its area) only to ring it on screen. Pure."""
    out: list[dict] = []
    for f in list(faces or ())[:limit]:
        if not isinstance(f, Mapping) or not f.get("id"):
            continue
        sig = f.get("sig") if isinstance(f.get("sig"), Mapping) else {}
        try:
            c = [float(v) for v in sig.get("centroid_m") or ()]
        except (TypeError, ValueError):
            c = []
        if len(c) != 3 or not all(math.isfinite(v) for v in c):
            c = [0.0, 0.0, 0.0]
        flag: dict[str, Any] = {"x": c[0], "y": c[1], "z": c[2],
                                "faces": [{"id": str(f["id"])[:128], "label": str(f.get("label") or "")[:120]}]}
        try:
            area = float(sig.get("area_m2") or 0.0)
        except (TypeError, ValueError):
            area = 0.0
        if area > 0 and math.isfinite(area) and span_factor > 0:
            flag["span"] = math.sqrt(area / math.pi) * span_factor
        n = sig.get("normal")
        if isinstance(n, (list, tuple)) and len(n) == 3:
            try:
                flag["normal"] = [float(v) for v in n]
            except (TypeError, ValueError):
                pass
        out.append(flag)
    return out


#: VER-mark5: a face picked on the finished mesh (flag.faces) is taken as picked when it is on the part's own face list
RULE_PICKED_FACES = "VER-mark5"


def picked_faces(fm, flag: Mapping, *, scale: float = 1.0) -> list[dict]:
    """VER-mark5: the faces a mark carries as PICKED ({id, label}), each found on the upload's own face map by its name
    and given its label and signature there; a name the map does not have is left out (never guessed). [] when the
    mark picked none or there is no map."""
    from meshpipeline.cad import face_map as FM

    raw = flag.get("faces") if isinstance(flag, Mapping) else None
    if fm is None or not isinstance(raw, (list, tuple)):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for f in raw[:MAX_FACES]:
        fid = str((f.get("id") if isinstance(f, Mapping) else f) or "").strip()
        if not fid or fid in seen or fid not in fm.names:
            continue
        seen.add(fid)
        k = fm.names.index(fid)
        out.append({"id": fid, "label": FM.label(fm, k), "sig": FM.signature(fm, k, scale=scale)})
    return out


def faces_of(marks: Sequence[MarkFaces]) -> list[dict]:
    """Every face the marks tie, once each, in mark order, at most MAX_FACES."""
    seen: set[str] = set()
    out: list[dict] = []
    for m in marks:
        for f in m.faces:
            if f["id"] not in seen and len(out) < MAX_FACES:
                seen.add(f["id"])
                out.append(dict(f))
    return out


def separate_spots(marks: Sequence[MarkFaces]) -> int:
    """How many separate places the tied marks are on: marks that share a face are one place (two marks round
    the same hole), marks with no face in common are two."""
    groups: list[set[str]] = []
    for m in marks:
        if not m.tied:
            continue
        ids = {f["id"] for f in m.faces}
        touching = [g for g in groups if g & ids]
        for g in touching:
            ids |= g
            groups.remove(g)
        groups.append(ids)
    return len(groups)


# ------------------------------------------------------------------------------------- the new run ----
def change_note(comment: str, faces: Sequence[Mapping], *, of_job_id: str = "") -> dict:
    """The user's words as one more of their notes, carrying the faces the marks tie (NOTE-17): word for word
    (NOTE-1), from the console - stamped with the finished run it was asked on (`change_of`, VER-9), so its "finer"
    or "coarser" is against the size that run had at those faces (PLAN-fea-36), never the mesh round them."""
    from meshpipeline.contracts import user_notes as UN

    return UN.make(str(comment or "")[:UN.MAX_NOTE_CHARS], source=UN.SOURCE_CONSOLE, faces=list(faces),
                   change_of=str(of_job_id or ""))


#: the head of brief_line, with the finished run's id cut to its first 8 characters
CHANGE_BRIEF_HEAD = "CHANGE ASKED ON THE PREVIOUS RESULT (job "


def changed_from(payload: Mapping | None, own_id: str = "") -> str | None:
    """RESULT-8: the finished run a CHANGE run (VER-9: change_payload, the route's "Finer here" / words that ask a
    change) was made from: the last of its notes stamped `change_of` (this change's own notes are added after the
    earlier ones), when the last change line of its brief names that same run - so a fresh run whose notes still carry
    an earlier change's stamp is never taken for a change. None when it is no change run. Pure."""
    import re

    p = payload if isinstance(payload, Mapping) else {}
    stamps = [str(n.get("change_of") or "") for n in p.get("user_notes") or () if isinstance(n, Mapping)]
    of = next((s for s in reversed(stamps) if s), "")
    heads = re.findall(re.escape(CHANGE_BRIEF_HEAD) + r"([0-9a-fA-F-]{1,8})\)", str(p.get("review_brief_txt") or ""))
    if not of or not heads or not of.startswith(heads[-1]) or of == str(own_id or ""):
        return None
    return of


def brief_line(comment: str, faces: Sequence[Mapping], *, of_job_id: str) -> str:
    """What the reviewer of the NEW mesh is told about the change (it reviews the new mesh as any mesh, with this
    in its brief)."""
    where = ", ".join(str(f.get("label") or f.get("id")) for f in faces[:6]) or "the places they marked"
    return ("\n\n" + CHANGE_BRIEF_HEAD + str(of_job_id)[:8] + "): the engineer marked "
            + where + " on the delivered mesh and asked: " + _words(comment)[:600]
            + "\nThis run was built with that as a requirement on those faces only. Check the mesh there "
              "and say what you measured; everything else was meant to stay as it was.")


def change_payload(parent_payload: Mapping, *, job_id: str, note: Mapping | None = None, brief: str,
                   notes: Sequence[Mapping] = (), engine: str = "") -> dict:
    """VER-9: the new run's dispatch payload - the finished run's own payload (the confirmed setup, the saved
    settings as read then, every earlier note), with this note (or these notes, one per mark: VER-mark3) added and the
    change in the review brief. Nothing else changes: the purpose, the patches, the unit and the fingerprint the
    approval bound stay. VER-mark6: `engine` - the engine that DELIVERED the finished run - is the engine the new run
    starts with, so the rest of the mesh keeps its treatment (a note that names another engine still wins: the run's
    typed override reads the notes)."""
    from meshpipeline.application.dispatch_contract import build
    from meshpipeline.contracts.user_notes import merge

    fields = copy.deepcopy({k: v for k, v in dict(parent_payload or {}).items() if k != "schema_version"})
    fields.pop("user_dispute", None)
    fields["job_id"] = str(job_id)
    added = [dict(n) for n in notes or ()] + ([dict(note)] if note else [])
    fields["user_notes"] = merge(fields.get("user_notes") or [], added)
    fields["review_brief_txt"] = str(fields.get("review_brief_txt") or "") + brief
    if engine and not _notes_name_engine(added):
        fields["mesh_engine"] = str(engine)
    return build(**fields)


#: VER-mark6: a change run starts with the engine that delivered the finished run
RULE_PIN_ENGINE = "VER-mark6"


def _notes_name_engine(notes: Sequence[Mapping]) -> bool:
    from meshpipeline.engines.notes_acted import engine_asked

    try:
        return any(engine_asked(str(n.get("text") or ""))[0] for n in notes)
    except Exception:  # noqa: BLE001 - an unreadable note names no engine
        return False


def delivered_engine(parent) -> str:
    """VER-mark6: the engine that delivered the finished run (its final result), else the one it was dispatched with,
    else "" - only a registered engine name."""
    from meshpipeline.engines.registry import engine_names

    names = set(engine_names())
    fr = getattr(parent, "final_result", None)
    for d in (fr, (fr or {}).get("summary") if isinstance(fr, Mapping) else None):
        e = str((d or {}).get("engine") or "").strip().lower() if isinstance(d, Mapping) else ""
        if e in names:
            return e
    e = str(getattr(parent, "mesh_engine", "") or "").strip().lower()
    return e if e in names else ""


def mark_notes(flags: Sequence[Mapping], marks: Sequence[MarkFaces], asks: Sequence[Any], *, of_job_id: str,
               span_factor: float) -> list[dict]:
    """VER-mark1 / VER-mark3: one note per mark that asks something - its own words (or the words its button stands for),
    its own faces, and the mark itself (centre, radius, normal, the typed ask) - so each ask is read and met on its
    own faces. A mark on no face still carries its centre and radius: the run can act on the spot itself."""
    from meshpipeline.application import mark_asks as MA
    from meshpipeline.contracts import user_notes as UN

    out: list[dict] = []
    for i, (flag, ask) in enumerate(zip(flags, asks, strict=False), 1):
        if ask is None:
            # words at a mark that speak of the whole mesh ("finer overall"): a whole-mesh note, never dropped
            own = " ".join(str(flag.get("note") or "").split())
            if own:
                out.append(UN.make(own[:UN.MAX_NOTE_CHARS], source=UN.SOURCE_CONSOLE, change_of=str(of_job_id or "")))
            continue
        m = marks[i - 1] if i - 1 < len(marks) else MarkFaces(i)
        d = ask.as_dict() if isinstance(ask, MA.MarkAsk) else dict(ask)
        words = str(d.get("words") or "").strip() or (MA.plain(d) + " here")
        p = _point(flag)
        mark = {"ordinal": i, "center_m": list(p) if p else None, "radius_m": radius_of(flag, span_factor=span_factor),
                "normal": flag.get("normal"), "ask": d, "picked": bool(flag.get("faces"))}
        out.append(UN.make(words[:UN.MAX_NOTE_CHARS], source=UN.SOURCE_CONSOLE, faces=[dict(f) for f in m.faces],
                           change_of=str(of_job_id or ""), mark=mark))
    return out


def review_payload(parent_payload: Mapping, *, job_id: str, user_dispute: Mapping, brief: str) -> dict:
    """VER-18: a second look's dispatch payload - the finished run's own payload, exactly as a change's is (the
    confirmed setup, the saved settings as read then, every typed note and picked face, the count), with the
    dispute added and the review brief as amended. Before (dev, 26 Nov: 8b79fdb2 -> 31e51296) it was a fresh payload
    of the intake fields alone: the rebuild after the second look dropped "3mm global cell size", "2 mm on this face"
    and "finer in/around the holes" and meshed at the saved 6 mm."""
    from meshpipeline.application.dispatch_contract import build

    fields = copy.deepcopy({k: v for k, v in dict(parent_payload or {}).items() if k != "schema_version"})
    fields["job_id"] = str(job_id)
    fields["user_dispute"] = copy.deepcopy(dict(user_dispute))
    fields["review_brief_txt"] = brief
    return build(**fields)


def asks_change(flags: Sequence[Mapping], comment: Any) -> bool:
    """VER-9 / VER-mark2: whether a request on a delivered mesh is a change (a new run with the ask as a requirement)
    rather than a second look - its words ask a change, or a mark carries an ask other than "look". The route and the
    lab's replay of a real request both ask this one function (api/v1/simulation.dispute_job)."""
    from meshpipeline.application import mark_asks as MA

    flags = list(flags or ())
    asks = MA.for_flags(flags, comment)
    if is_change(comment) or any(a is not None and a.kind != "look" for a in asks):
        return True
    # VER-any1: a mark's own words about the whole mesh ("finer overall" typed at a mark) are a change too
    return any(a is None and is_change((f or {}).get("note")) for f, a in zip(flags, asks, strict=False))


def cannot_here(asks: Sequence[Any], *, engine: str, flow: bool) -> list[dict]:
    """VER-mark25: [{"mark", "asked"}] for each ask at a mark that this kind of mesh cannot make on its built cells (a
    layer or cell-shape ask on a flow mesh whose runner has no step for it), in mark order. [] on a mesh that can, on a
    solid or shell mesh (its own steps), or when the mesh is not known (the run says what came of it)."""
    from meshpipeline.application import mark_asks as MA

    if not flow or not engine or engine in REWORK_ENGINES:
        return []
    out: list[dict] = []
    for i, a in enumerate(asks, 1):
        for sub in MA.asks_of(a) if a is not None else ():
            if sub.get("kind") in BUILT_MESH_KINDS:
                out.append({"mark": i, "asked": MA.plain(sub)})
    return out


def nothing_else_asked(flags: Sequence[Mapping], asks: Sequence[Any], cannot: Sequence[Mapping], comment: Any) -> bool:
    """VER-mark25: whether every ask of the request is one this mesh cannot make at a spot - then no run starts. A mark
    whose words speak of the whole mesh, a size ask, or shared words that ask a change of their own (a note of their
    own in the new run, as request_notes makes it) are other work, and the run goes ahead for them."""
    from meshpipeline.application import mark_asks as MA

    if not cannot or not flags:
        return False
    n_cannot = len(cannot)
    n_all = sum(len(MA.asks_of(a)) if a is not None else 0 for a in asks)
    if n_all != n_cannot:
        return False
    if any(a is None and " ".join(str((f or {}).get("note") or "").split()) for f, a in zip(flags, asks, strict=False)):
        return False
    words = str(comment or "")
    return not (words.strip() and not MA.uses_shared(list(flags)) and is_change(words))


def request_notes(flags: Sequence[Mapping], marks: Sequence[MarkFaces], comment: Any, faces: Sequence[Mapping], *,
                  of_job_id: str, span_factor: float) -> list[dict]:
    """VER-9 / VER-mark1 / VER-mark3: the notes a change request adds to the new run - one note per mark (its own ask on
    its own faces), the shared words a note of their own only when every mark had words or a button of its own (else
    they ARE those marks' asks); with no mark, the words as one note carrying the faces the marks tie. The route and
    the lab's replay of a real request both make the notes here (api/v1/simulation._change_request)."""
    from meshpipeline.application import mark_asks as MA

    words = str(comment or "")
    if not flags:
        return [change_note(words, list(faces), of_job_id=of_job_id)]
    notes = mark_notes(list(flags), list(marks), MA.for_flags(list(flags), words), of_job_id=of_job_id,
                       span_factor=span_factor)
    if words.strip() and not MA.uses_shared(list(flags)) and is_change(words):
        notes.append(change_note(words, [], of_job_id=of_job_id))
    return notes


def marks_of(marks: Sequence[MarkFaces]) -> list[dict]:
    """VER-18: each tied mark's faces ({ordinal, faces: [{id, label, sig}]}), carried in the dispute so the rebuild
    after the second look can make the mesh finer there (engines/marked_spots)."""
    return [{"ordinal": m.ordinal, "faces": [dict(f) for f in m.faces]} for m in marks if m.tied]


def upload_gone(parent) -> bool:
    """VER-17: the file the finished run was made from was removed after its retention period (its source row
    keeps the record, the bytes are gone), so a new run of it cannot start."""
    return getattr(getattr(parent, "geometry_source", None), "purged_at", None) is not None


def minutes_of(started, ended) -> int | None:
    """The finished run's time in whole minutes (at least 1), or None when it is not known."""
    try:
        secs = (ended - started).total_seconds()
    except Exception:  # noqa: BLE001 - an unknown time is said as unknown
        return None
    return max(1, round(secs / 60.0)) if secs > 0 else None


# ------------------------------------------------------------------------------------- what is said ----
#: VER-mark23: what a change promises about the rest of the mesh - the part is meshed again as a whole, so the rest
#: can move (c2, 10 Dec: 61 % of the elements went while the reply said "Everything else stays as it was"); the result
#: measures it (engines/mark_measure.elsewhere)
REST_OF_MESH = ("the rest of the mesh is meant to stay as it is, but the whole part is meshed again, so it can move a little; the result will measure it and say if it did")
#: ...and the code sentence that says it
REST_SAID = "The rest should stay as it is; I'll measure it and tell you if it moved."
#: VER-mark24 (FEA_LOCAL_REWORK on, engines/fea_local_rework.will_be_local): the change is made on the delivered mesh at
#: the marks, every other element kept as it was - the only time the rest may be promised to stay as it is
REST_LOCAL = ("only the marked area is re-meshed, on the delivered mesh; every other element stays exactly as it is "
              "(if nothing can be made there, the whole part is meshed again and the result says so)")
REST_SAID_LOCAL = "Only the marked area is re-meshed; the rest stays as it is."
#: VER-any2: words read by the new run's own reader into the model (shell, solid, hex, left out, order, analysis...)
READ_BY_RUN = ("their words go to the new run as they are; the run reads them into how the part is meshed (shell, "
               "solid, hex, a body left out, element order, analysis, sizes, counts) and meshes the whole part again; "
               "the result says what came of each thing they asked - done, the next best and why, or not yet and the "
               "way on")
READ_SAID = "The whole part is meshed again, and the result will say what came of each thing you asked."


@dataclass
class ChangeFacts:
    """What the system really did with the request - the reply is written from this and checked against it."""

    kind: str
    words: str
    faces: list[dict] = field(default_factory=list)
    marks: int = 0
    untied: list[int] = field(default_factory=list)
    spots: int = 0
    one_place: bool = False
    flow_cannot_size_a_face: bool = False
    last_run_minutes: int | None = None
    #: "about half the size the last mesh had there" (size_step), "" when the words set no such step
    size_change: str = ""
    #: VER-17: the upload's face list is no longer kept, so the marks could not be tied to faces
    marks_lost: bool = False
    #: VER-mark1: what each mark asks, in mark order: [{"mark": n, "asked": plain words, "where": face labels}]
    each_mark: list[dict] = field(default_factory=list)
    #: VER-mark13: spots marked by a click that this route can only change as their whole face (the face's words)
    whole_face_only: list[str] = field(default_factory=list)
    #: VER-mark24: the change will be made on the delivered mesh at the marks only (FEA_LOCAL_REWORK on)
    local_only: bool = False
    #: VER-any2: words the quick rules do not read (or that ask the model for more than sizes) go to the new run's
    #: reader, which may change how the whole part is meshed
    read_by_run: bool = False

    def rest(self) -> str:
        """What is said of the rest of the mesh: kept as it is only when the change is made there alone; nothing promised
        when the words go to the run's reader (VER-any3: what they set re-meshes the whole part)."""
        if self.read_by_run:
            return READ_BY_RUN
        return REST_LOCAL if self.local_only else REST_OF_MESH
    #: VER-mark25: the asks at marks this kind of mesh cannot make at a spot ([{"mark", "asked"}], cannot_here)
    cannot: list[dict] = field(default_factory=list)

    def cannot_words(self) -> str:
        """What cannot be made at a spot, in plain words ("a thinner first layer")."""
        return " or ".join(dict.fromkeys(str(c.get("asked") or "") for c in self.cannot if c.get("asked"))) or \
            "that change"

    def where(self) -> str:
        from meshpipeline.cad.face_map import plain_label
        labels = [plain_label(str(f.get("label") or f.get("id"))) for f in self.faces]
        if not labels:
            return ""
        if len(labels) <= 3:
            return ", ".join(labels)
        return f"{', '.join(labels[:2])} and {len(labels) - 2} more faces"

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "message": {"words": self.words, "faces_picked": [_plain(f) for f in self.faces]},
            "what_happens": {KIND_CHANGE: "the change is on the card and has not started: only the card's Proceed button "
                                          "starts it. The press makes a new run of the same part with their words as a "
                                          "requirement on the faces they marked; " + self.rest(),
                             KIND_ASK: "nothing starts: no mark is on the part, so we ask them to mark the spot on "
                                       "the part again",
                             KIND_CANNOT: "nothing starts: this kind of mesh cannot make what they asked at one spot, "
                                          "so no new run is made and their mesh stays as it is",
                             KIND_REVIEW: "a second look at the delivered mesh is on the card and has not started: only "
                                          "the card's Proceed button starts it. It goes to the spots they marked; "
                                          "then it is rebuilt: what the second look finds there is fixed, and if it "
                                          "finds nothing past a limit the mesh is made finer at those spots (about "
                                          "half the size it had there); everything else they asked for is kept"
                             }[self.kind],
            "marks": self.marks,
        }
        if self.kind == KIND_REVIEW:
            out["second_look"] = {"where": self.where() or "where they marked it",
                                  "finer_there_if_nothing_found": bool(self.faces),
                                  "rest_of_mesh": REST_OF_MESH}
        elif self.kind == KIND_CHANGE and self.each_mark:
            # VER-mark1 / VER-mark3: each mark's own ask, on its own place - said mark by mark, never merged
            out["applied"] = [{"mark": m["mark"], "what": m["asked"], "where": m.get("where") or "the spot they marked",
                               "place": "they marked it on the model"} for m in self.each_mark]
            out["rest_of_mesh"] = self.rest()
            out["how"] = ("each mark's ask is aimed at that mark only; the result will say, mark by mark, what was "
                          "measured there before and after, and what moved elsewhere")
        elif self.kind == KIND_CHANGE and self.faces:
            out["applied"] = [{"what": "what their words ask", "where": self.where(),
                               "place": "they marked it on the model"}]
            out["rest_of_mesh"] = self.rest()
            if self.size_change:
                out["size_change_there"] = self.size_change
        elif self.kind == KIND_CHANGE:
            # no spot marked: the words are one more requirement of the new run, placed by the run's own reader
            # from the words (NOTE-2, NOTE-8) - kept, never said as set
            out["kept_for_the_run"] = True
            out["no_marks"] = ("no spot was marked: their words are kept as a requirement of the new run, the run "
                               "places them from the words, and the result will say what came of it")
        if self.marks_lost and self.kind == KIND_REVIEW:
            out["marks_not_used"] = ("the part's list of faces from the upload is no longer kept, so their marks could "
                                     "not be tied to faces: the second look still goes to the marks, but nothing is "
                                     "made finer there unless it finds something - say plainly the marks were not tied")
        elif self.marks_lost:
            out["marks_not_used"] = ("the part's list of faces from the upload is no longer kept, so their marks could "
                                     "not be tied to the part; the change goes ahead from their words alone - say "
                                     "plainly that their marks were not used, and that they can name the place in words "
                                     "if it matters")
        if self.untied:
            out["marks_not_on_the_part"] = {"which": self.untied,
                                            "said": "these marks are on no face of the part (off it, or on a cut "
                                                    "through it), so nothing was set there"}
        if self.one_place and self.spots > 1:
            out["one_place_words_several_spots"] = {
                "spots": self.spots, "done": "the change goes on every spot they marked; say so, and that they can "
                                             "remove a mark and send again if they meant one"}
        if self.whole_face_only:
            out["whole_face_not_only_the_spot"] = {
                "faces": self.whole_face_only,
                "said": "this kind of mesh changes a whole face, not part of one: the whole face their spot is on is "
                        "changed, not only the spot - say so plainly before the run"}
        if self.cannot:
            out["cannot_at_a_spot"] = {
                "what": self.cannot_words(), "marks": [c["mark"] for c in self.cannot],
                "nothing_starts": self.kind == KIND_CANNOT,
                "said": ("this kind of mesh cannot make this at one spot: say so in one plain line; nothing is "
                         "rebuilt for it" if self.kind == KIND_CANNOT else
                         "this kind of mesh cannot make this at one spot: say so in one plain line - the new run "
                         "will not make it, never promise it")}
        if self.flow_cannot_size_a_face:
            out["flow_limit"] = ("this flow mesher cannot size one face on its own; the run will refine what it can "
                                 "there and the result will say what it did")
        if self.last_run_minutes:
            out["last_run_took_minutes"] = self.last_run_minutes
        if self.local_only and self.kind == KIND_CHANGE:
            out["local_only"] = True
        if self.read_by_run and self.kind == KIND_CHANGE:
            out["read_by_the_run"] = READ_BY_RUN
        out["plain_version_that_is_exactly_right"] = plain_reply(self)
        return out


def _plain(f: Mapping) -> str:
    from meshpipeline.cad.face_map import plain_label
    return plain_label(str(f.get("label") or f.get("id")))


#: VER-mark13: the routes and asks that change a spot marked by a click INSIDE the spot (a ball on its face); any other
#: changes the whole face the spot lies on, and says so before the run and in the result
SPOT_ENGINES = frozenset({"bodyfit"})


def spot_whole_face(flags: Sequence[Mapping], marks: Sequence, asks: Sequence, *, payload: Mapping) -> list[str]:
    """VER-mark13: the faces (plain words) of spots marked by a click whose ask this route can only make on the whole
    face - a shell; a solid asked coarser; a flow mesher other than the body-fitted one. [] when every spot is sized in
    the spot (or no mark is a spot)."""
    from meshpipeline.engines.fea_review import FEA_PURPOSE
    fea = str(payload.get("purpose") or "") == FEA_PURPOSE
    shell = fea and str(payload.get("mesh_as") or "").lower() in ("shell", "mixed")
    engine = str(payload.get("mesh_engine") or "")
    out: list[str] = []
    for f, m, a in zip(flags, marks, asks, strict=False):
        kind = getattr(a, "kind", None)
        if kind not in ("finer", "coarser", "size") or (isinstance(f, Mapping) and f.get("faces")):
            continue                                     # not a size ask, or faces picked: the face IS the ask
        if fea and not shell and kind != "coarser":
            continue
        if not fea and engine in SPOT_ENGINES:
            continue
        for face in getattr(m, "faces", ())[:1]:
            out.append(_plain(face))
    return list(dict.fromkeys(out))


def plain_reply(f: ChangeFacts) -> str:
    """The code sentence said when the model's reply is refused, fails or is slow (VER-12's fallback)."""
    if f.kind == KIND_ASK:
        return ("I couldn't find the part under your marks, so nothing has started. Mark the spot on the part "
                "itself and send it again.")
    if f.kind == KIND_REVIEW:
        return _plain_review(f)
    rest = REST_SAID_LOCAL if f.local_only else REST_SAID
    if f.kind == KIND_CANNOT:
        return (f"This kind of mesh can't make {f.cannot_words()} at one spot, so nothing has started and your mesh "
                "stays as it is.")
    if f.each_mark:
        parts = [f"mark {m['mark']}: {m['asked']}" + (f" on {m['where']}" if m.get("where") else "")
                 for m in f.each_mark[:6]]
        lead = "I'll read this into how your part is meshed - " if f.read_by_run else "I'll do this at your marks only - "
        out = [lead + "; ".join(parts) + ". " + (READ_SAID if f.read_by_run else rest)]
    elif f.faces and f.size_change:
        step = "coarser" if f.size_change == SIZE_STEP_COARSER else "finer"
        # CHAT-new2: what changes, never filler in front of it
        out = [f"{step.capitalize()} on {f.where()} only, {f.size_change}. {rest}"]
    elif f.faces and f.read_by_run:
        out = [f"I'll read that into how your part is meshed, starting from {f.where()}. {READ_SAID}"]
    elif f.faces:
        out = [f"I'll make that change on {f.where()} only. {rest}"]
    elif f.read_by_run:
        out = [f"I'll read that into how your part is meshed. {READ_SAID}"]
    else:
        out = ["I've kept that as a requirement of the new run, and the result will say what came of it."]
    if f.marks_lost:
        out.append("Your marks were not used: the part's list of faces from the upload is no longer kept, so the "
                   "change goes from your words alone. Name the place in words if it matters.")
    if f.untied:
        n = len(f.untied)
        out.append(f"{'One mark is' if n == 1 else f'{n} marks are'} not on the part, so I left "
                   f"{'it' if n == 1 else 'them'} out.")
    if f.one_place and f.spots > 1:
        out.append(f"You marked {f.spots} separate spots, so it goes on all of them.")
    if f.whole_face_only:
        out.append(f"This kind of mesh can only change a whole face, so {', '.join(f.whole_face_only[:3])} will be "
                   "changed as a whole, not only your spot.")
    if f.cannot:
        out.append(f"This kind of mesh can't make {f.cannot_words()} at one spot, so the new run won't do that part.")
    if f.flow_cannot_size_a_face:
        out.append("This flow mesher can't size one face on its own, so the result will say what it did there.")
    out.append(ON_THE_CARD + (f"; the last run took {f.last_run_minutes} min." if f.last_run_minutes else "."))
    return " ".join(out)


def started_reply(f: ChangeFacts) -> str:
    """What is said once the change's Proceed was pressed and its run has started."""
    took = f" The last run took {f.last_run_minutes} min." if f.last_run_minutes else ""
    if f.kind == KIND_REVIEW:
        return f"Taking the second look now{f' at {f.where()}' if f.faces else ''}, then rebuilding.{took}"
    return f"Making the change now{f' on {f.where()}' if f.faces else ''}.{took}"


def joined_bodies(held: Mapping, new: Mapping) -> dict:
    """THE CHANGES WAITING ON ONE CARD, AS ONE REQUEST (DisputeIn's fields): what the card holds (a change sent, or the
    messages of a run that ended) with what was sent now after it. A mark that leaned on its request's shared words
    carries them itself, so no request's words reach another's marks; the same thing sent twice is there once."""
    flags: list[dict] = []
    words: list[str] = []
    first = held.get("body") or {"comment": "\n".join(_said_with_its_place(n) for n in held.get("notes") or ())}
    for b in (first, new):
        comment = str(b.get("comment") or "").strip()
        marks = [dict(f) for f in b.get("flags") or ()]
        shared = any(not f.get("note") and not f.get("ask") for f in marks)
        for f in marks:
            if comment and not f.get("note") and not f.get("ask"):
                f["note"] = comment[:500]
            if f not in flags:
                flags.append(f)
        if comment and (not shared or len(comment) > 500) and comment not in words:
            words.append(comment)
    return {"flags": flags, "comment": "\n".join(words)[:2000], "mode": "rebuild"}


def _said_with_its_place(note: Mapping) -> str:
    at = ", ".join(str(p.get("label") or p.get("id") or "") for p in note.get("picks") or () if isinstance(p, Mapping))
    words = " ".join(str(note.get("words") or "").split())
    return f"{words} (at {at})" if at else words


def card_rows(f: ChangeFacts) -> list[list[str]]:
    """The change card's rows: what they asked (mark by mark when the marks differ), where, what happens to the rest."""
    if f.each_mark:
        rows = [[f"Mark {m['mark']}", m["asked"] + (f" on {m['where']}" if m.get("where") else "")] for m in f.each_mark[:6]]
    else:
        rows = [["Change", f.words or ("a second look at the marked spots" if f.kind == KIND_REVIEW else "the marked spots")]]
        if f.where():
            rows.append(["Where", f.where()])
    if f.kind == KIND_REVIEW:
        rows.append(["Then", "the mesh is rebuilt, finer there if nothing is past a limit"])
    if f.last_run_minutes:
        rows.append(["Last run", f"{f.last_run_minutes} min"])
    return rows


def _plain_review(f: ChangeFacts) -> str:
    """VER-18: the second look's code sentence - where it looks, what the rebuild does, that the rest is kept."""
    many = f.spots > 1
    if f.faces:
        out = [f"I'll take a second look at the {'spots' if many else 'spot'} you marked on {f.where()}.",
               f"If nothing there is past a limit, I'll rebuild with a finer mesh at {'those spots' if many else 'that spot'}"
               " and keep everything else you asked for."]
    else:
        out = ["I'll take a second look at the mesh where you marked it, then rebuild it, keeping everything else you "
               "asked for."]
    if f.marks_lost:
        out.append("Your marks were not tied to faces: the part's list of faces from the upload is no longer kept, so "
                   "nothing will be made finer there unless the second look finds something.")
    if f.untied:
        n = len(f.untied)
        out.append(f"{'One mark is' if n == 1 else f'{n} marks are'} not on the part, so nothing will be made finer "
                   f"{'there' if n == 1 else 'at them'}.")
    out.append(ON_THE_CARD + (f"; the last run took {f.last_run_minutes} min." if f.last_run_minutes else "."))
    return " ".join(out)


def said_in_chat(comment: Any, *, marks: int, where: str = "") -> str:
    """The person's side of a change request as the conversation keeps it: their words as typed, then one plain
    line for the marks ("2 spots marked: Face 12 · round Ø15 mm"), with the face labels the reply names."""
    words = str(comment or "").strip()
    if not marks:
        return words
    note = f"{marks} spot{'' if marks == 1 else 's'} marked" + (f": {where}" if where else "")
    return f"{words}\n\n{note}" if words else note


__all__ = ["RULE_CHAT_CHANGE", "flags_of_picked", "RULE_PICKED_FACES", "RULE_PIN_ENGINE", "delivered_engine", "mark_notes", "picked_faces",
           "ACCEPT_REPLY", "BUILT_MESH_KINDS", "KIND_ASK", "KIND_CANNOT", "KIND_CHANGE", "KIND_REVIEW", "MAX_FACES",
           "REWORK_ENGINES", "RULE_CANNOT_HERE", "cannot_here", "nothing_else_asked", "RULE_CHANGE_RUN", "RULE_DOUBT_REVIEW",
           "RULE_MARK_FACES", "RULE_REPLY", "SIZE_STEP_COARSER", "SIZE_STEP_FINER", "SMALL_FACE_SHARE", "UPLOAD_GONE",
           "CHANGE_BRIEF_HEAD", "ChangeFacts", "MarkFaces", "brief_line", "changed_from",
           "change_note", "change_payload", "faces_of", "is_change", "marks_of", "minutes_of", "one_place_words",
           "plain_reply", "radius_of", "resolve_marks", "review_payload", "said_in_chat", "separate_spots", "size_step",
           "upload_gone"]
