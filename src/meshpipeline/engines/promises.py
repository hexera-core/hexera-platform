# Responsibility: PROMISES KEPT (NOTE-35, NOTE-36). What the system told the user it set - the model spec's settings
# (the "Your model" card), the checklist's rows (the parts reader as the card showed them), the requirements reading's
# rows and the sizes typed with faces picked (the chat's short way) - as ONE normalised list, each promise {id, kind,
# where {whole | bodies | faces | words}, value, quote, told_as, sources}; two sources that disagree about the same
# words are settled here (the user's own pick and the number in their words win) and the disagreement is kept. Then,
# on the solid FEA route, each promise is compared with what the planner is handed, before any mesh: mended in code where
# that is exact, else told before the mesh starts and counted not met in the result. Routes whose planners cannot be
# probed yet record each promise "not checked on this route" - never silently skipped.
# Boundaries: pure over plain data, except `keep` / `not_checked` (the run's workspace and its progress line). Never
# raises into a run: a guard that fails leaves the run as it was, logged. Reads the readers, never rewrites them.
# Collaborates with: engines/mesh_requirements (bind_picks, says_whole_mesh, plain_size_mm, picked_where, bucket),
# engines/fea_requirements (whole_sizes, report: settles each promise's row), engines/fea_driver (calls keep before
# planning), agents/intake/plan_talk.plain_face_rows (the chat's short way is from_pick), contracts/model_spec.
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from meshpipeline.contracts import body_names as BN
from meshpipeline.engines import mesh_requirements as MR

logger = logging.getLogger(__name__)

RULE_LIST = "NOTE-35"            # one promise list from everything the user was told was set
RULE_CHECK = "NOTE-36"           # each promise checked against the planner's inputs before meshing; mended or told
FILE = "promises.json"
#: a size held to within this share of the value promised
TOL = 0.10

MET, DIFFERENTLY, NOT_MET = MR.MET, MR.DIFFERENTLY, MR.NOT_MET
#: measured on the built mesh by the route's own report (a limit, a count, layers): the guard leaves it to that
AFTER = "after"
NOT_CHECKED = "not_checked"

#: spec / requirement statuses that were told as set (a promise); a "not possible" row was told as not done
_TOLD_SET = ("applied", "next_best")


def _squash(text: Any) -> str:
    return "".join(ch for ch in str(text or "").lower() if ch.isalnum())


def _same_words(a: Any, b: Any) -> bool:
    x, y = _squash(a), _squash(b)
    return bool(x) and bool(y) and (x in y or y in x)


def _g(v: float) -> str:
    return MR._g(float(v))


def _promise(kind: str, where: Mapping, value: Any, quote: str, told_as: str, source: str, **extra) -> dict:
    return {"kind": kind, "where": dict(where), "value": value, "quote": " ".join(str(quote or "").split())[:300],
            "told_as": told_as, "sources": [source], **extra}


def where_words(where: Mapping, names: Mapping[str, str] | None = None) -> str:
    """The place of a promise in the user's words, never an id."""
    if where.get("words"):
        return str(where["words"])
    if where.get("faces"):
        n = len(where["faces"])
        return "the face you picked" if n == 1 else f"the {n} faces you picked"
    if where.get("bodies"):
        got = [str((names or {}).get(b) or "") for b in where["bodies"]]
        got = [g for g in got if g]
        n = len(where["bodies"])
        return ", ".join(got[:3]) if got and len(got) == n else ("the part" if n == 1 else f"{n} parts")
    return "the whole mesh"


# #
# (a) THE LIST
# #

def from_pick(note: Mapping | None) -> dict | None:
    """NOTE-35: the promise a note sent with faces picked makes when its words hold one plain size and do not say the
    whole mesh - THE rule the chat's short way (agents/intake/plan_talk.plain_face_rows) and the run (bind_picks,
    NOTE-32) share, so the chat never says "set on the faces you picked" where the run sizes the whole mesh. None
    otherwise."""
    if not isinstance(note, Mapping):
        return None
    from meshpipeline.contracts.user_notes import mark_of
    faces = [f for f in note.get("faces") or () if isinstance(f, Mapping) and f.get("id")]
    text = str(note.get("text") or "")
    if not faces or not text.strip() or mark_of(note) or MR.says_whole_mesh(text):
        return None
    mm = MR.plain_size_mm(text)
    if mm is None:
        return None
    where = {"faces": [str(f["id"]) for f in faces], "words": MR.picked_where(faces)}
    return _promise("size", where, mm, text, f"{_g(mm)} mm on {where['words']}", "pick")


_ROW_KINDS = {"global": "size", "max_edge": "max_edge", "min_edge": "min_edge", "growth": "growth",
              "linear": "order", "quadratic": "order", "control:wall_elements": "wall_elements",
              "thickness": "thickness"}


def _from_requirements(req: Mapping | None) -> list[dict]:
    out: list[dict] = []
    if not isinstance(req, Mapping):
        return out
    sizes = req.get("sizes") or {}
    local = {str(e.get("id")): e for e in req.get("local") or [] if isinstance(e, Mapping)}
    for r in req.get("rows") or []:
        if not isinstance(r, Mapping) or r.get("proposed") is True or r.get("mark"):
            continue
        f, quote, asked = str(r.get("field") or ""), str(r.get("quote") or ""), str(r.get("asked") or "")
        src = "settings" if r.get("from") == "settings" else "notes"
        if f == "global" and sizes.get("global_mm") is not None:
            out.append(_promise("size", {"whole": True}, float(sizes["global_mm"]), quote, asked, src, row=r.get("id")))
        elif f == "local":
            e = local.get(str(r.get("id"))) or {}
            what = str(e.get("what") or "size")
            where = ({"faces": [str(x) for x in e["faces"]], "words": str(e.get("where") or "")} if e.get("faces")
                     else {"words": str(e.get("where") or "")})
            out.append(_promise("size" if what == "size" else what, where, e.get("mm"), quote, asked, src,
                                row=r.get("id")))
        elif f.startswith(MR.NOT_PLACED):
            continue                     # told not met by the reading itself (NOTE-34)
        elif f in _ROW_KINDS:
            value = {"max_edge": sizes.get("max_edge_mm"), "min_edge": sizes.get("min_edge_mm"),
                     "growth": sizes.get("growth"), "linear": 1, "quadratic": 2}.get(f)
            if f == "control:wall_elements":
                value = ((req.get("controls") or {}).get("wall_elements") or {}).get("value")
            out.append(_promise(_ROW_KINDS[f], {"whole": True}, value, quote, asked, src, row=r.get("id")))
        elif f.startswith("cells:"):
            out.append(_promise("count", {"whole": True}, None, quote, asked, src, row=r.get("id"), after=True))
        elif f.startswith(("limit:", "layers:", "control:")) or f == "near_wall":
            out.append(_promise("other", {"whole": True}, None, quote, asked, src, row=r.get("id"), after=True))
    return out


def _from_checklist(reading: Mapping | None) -> list[dict]:
    """The checklist's rows as the card showed them (the parts reader's entries the user approved)."""
    out: list[dict] = []
    if not isinstance(reading, Mapping) or reading.get("status") != "used":
        return out
    features = dict(reading.get("features") or {})
    for e in reading.get("entries") or []:
        if not isinstance(e, Mapping) or e.get("ask") != "size" or e.get("min_mm") is None:
            continue
        if e.get("min_mm") != e.get("max_mm"):
            continue                     # a range: the planner holds a band - left to the report
        parts = [str(p) for p in e.get("parts") or []]
        faces = [str(f) for p in parts if p in features for f in features[p]]
        bodies = [p for p in parts if p not in features]
        where = {"faces": faces} if faces and not bodies else {"bodies": bodies} if bodies and not faces else {}
        if not where:
            continue
        out.append(_promise("size", where, float(e["min_mm"]), str(e.get("quote") or ""),
                            f"{_g(float(e['min_mm']))} mm", "checklist"))
    return out


def _from_spec(spec: Mapping | None) -> list[dict]:
    out: list[dict] = []
    if not isinstance(spec, Mapping):
        return out
    quotes: dict[str, str] = {}
    status: dict[str, str] = {}
    for r in spec.get("brief") or []:
        if isinstance(r, Mapping):
            for s in r.get("set") or []:
                if isinstance(s, Mapping) and s.get("path"):
                    quotes[str(s["path"])] = str(r.get("quote") or "")
                    status[str(s["path"])] = str(r.get("status") or "applied")
    names = {str(k): str((v or {}).get("name") or "") for k, v in (spec.get("bodies") or {}).items()}
    for bid, b in (spec.get("bodies") or {}).items():
        if not isinstance(b, Mapping):
            continue
        for key, kind in (("treatment", "treatment"), ("size_mm", "size"), ("element_order", "order"),
                          ("thickness_mm", "thickness")):
            v = b.get(key)
            path = f"bodies.{bid}.{key}"
            if v in (None, "") or status.get(path, "applied") not in _TOLD_SET:
                continue
            told = (f"{_g(v)} mm" if kind in ("size", "thickness") else
                    f"{'1st' if v == 1 else '2nd'}-order elements" if kind == "order" else str(v).replace("_", " "))
            out.append(_promise(kind, {"bodies": [str(bid)], "words": names.get(str(bid)) or ""}, v,
                                quotes.get(path, ""), f"{told} on {names.get(str(bid)) or 'the part'}", "spec"))
    for fid, f in (spec.get("faces") or {}).items():
        if isinstance(f, Mapping) and f.get("size_mm") is not None:
            path = f"faces.{fid}.size_mm"
            out.append(_promise("size", {"faces": [str(fid)]}, float(f["size_mm"]), quotes.get(path, ""),
                                f"{_g(f['size_mm'])} mm on the face you picked", "spec"))
    return out


_PLACE_RANK = {"pick": 0, "spec": 1, "notes": 2, "settings": 3, "checklist": 4}


def _rank(p: Mapping) -> tuple:
    w = p.get("where") or {}
    return (0 if w.get("faces") and "pick" in p["sources"] else 1 if w.get("faces") else 2 if w.get("bodies") else 3,
            min(_PLACE_RANK.get(s, 9) for s in p["sources"]))


def build(*, req: Mapping | None = None, spec: Mapping | None = None, checklist: Mapping | None = None,
          notes: Iterable[Mapping] = ()) -> dict:
    """NOTE-35: THE PROMISE LIST: {"promises": [...], "disagreements": [...]}. Promises about the same words and the
    same kind are one: its place is the user's own pick before a place a reader chose, and its value the number the
    user's own words hold; where the sources said different things that is kept in `disagreements` (and on the
    promise, `overruled`). Pure."""
    from meshpipeline.contracts.user_notes import own_notes
    own = own_notes(list(notes or []))
    picks = [p for p in (from_pick(n) for n in own) if p]
    # each picked face's signature (area, centre): a face id is trusted on a run only with it (NOTE-17)
    sigs = {str(f["id"]): dict(f["sig"]) for n in own for f in n.get("faces") or ()
            if isinstance(f, Mapping) and f.get("id") and isinstance(f.get("sig"), Mapping)}
    items = [*picks, *_from_spec(spec), *_from_requirements(req), *_from_checklist(checklist)]
    groups: list[list[dict]] = []
    for p in items:
        g = next((g for g in groups if g[0]["kind"] == p["kind"] and (
            (p["quote"] and _same_words(g[0]["quote"], p["quote"]))
            or (not p["quote"] and not g[0]["quote"] and g[0]["where"] == p["where"]))), None)
        if g is None:
            groups.append([p])
        else:
            g.append(p)
    out, disagreements = [], []
    for k, g in enumerate(groups, start=1):
        g = sorted(g, key=_rank)
        best = dict(g[0])
        best["sources"] = sorted({s for p in g for s in p["sources"]}, key=lambda s: _PLACE_RANK.get(s, 9))
        typed = MR.plain_size_mm(best["quote"]) if best["kind"] == "size" else None
        values = {p["value"] for p in g if p["value"] is not None}
        if typed is not None and any(abs(float(v) - typed) <= 1e-9 for v in values if isinstance(v, (int, float))):
            best["value"] = typed
        rows = [p.get("row") for p in g if p.get("row")]
        if rows:
            best["row"] = rows[0]
        others = [p for p in g[1:] if p["where"] != best["where"] or p["value"] != best["value"]]
        if others:
            said = [{"source": p["sources"][0], "where": p["where"], "value": p["value"]} for p in others]
            best["overruled"] = said
            disagreements.append({"quote": best["quote"], "kept": {"where": best["where"], "value": best["value"]},
                                  "others": said})
        faces = (best.get("where") or {}).get("faces") or []
        if any(f in sigs for f in faces):
            best["sigs"] = {f: sigs[f] for f in faces if f in sigs}
        best["id"] = f"P{k}"
        out.append(best)
    return {"promises": out, "disagreements": disagreements}


# #
# (b) THE CHECK BEFORE MESHING (solid FEA): each promise against what the planner is handed
# #

def _mid_mm(e: Mapping) -> float | None:
    try:
        return 0.5 * (float(e["min_m"]) + float(e["max_m"])) * 1000.0
    except (KeyError, TypeError, ValueError):
        return None


def _near(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(float(a) - float(b)) <= TOL * max(abs(float(b)), 1e-12)


def _is_area(e: Mapping) -> bool:
    return bool(e.get("faces"))


def check_solid(promises: list[dict], sizes: dict, *, req: Mapping | None, part_ids: Iterable[str],
                known_faces: Iterable[str] | None = None, gone: Iterable[str] = (), names=None,
                fm=None, body_names: Iterable[str] = ()) -> tuple[list[dict], dict]:
    """NOTE-36 on the solid route: each promise against the planner's sizes (`sizes`, PLAN-fea-29's part / area ->
    {min_m, max_m, faces?, whole?, quote?}) and the reading (`req`: order, growth, controls). Returns (one result per
    promise {id, outcome, said, mended?}, the sizes MENDED where that is exact: a size on picked faces forced onto
    them - and the same words taken off a whole part, whose own size the caller gives back (fea_requirements
    .whole_sizes). `gone`: the lines the parts reader told for faces no longer on the model (never mended by id)."""
    from meshpipeline.engines import fea_plan as P
    sizes = {k: dict(v) for k, v in (sizes or {}).items()}
    parts = [str(p) for p in part_ids] or ["Part_1"]
    known = set(known_faces) if known_faces is not None else None
    gone_lines = [str(x) for x in gone or ()]
    results: list[dict] = []
    face_promises = [p for p in promises if p["kind"] == "size" and (p.get("where") or {}).get("faces")]
    # part entries a promise stands behind (a body's size from the spec or the checklist): never taken off
    claimed = {str(b) for p in promises if p["kind"] == "size" for b in (p.get("where") or {}).get("bodies") or []}

    def res(p, outcome, said="", **kw):
        results.append({"id": p["id"], "kind": p["kind"], "outcome": outcome, "said": said, "quote": p["quote"],
                        "told_as": p["told_as"], **({"row": p["row"]} if p.get("row") else {}), **kw})

    # sizes on picked faces first: they may take a whole part's entry made of the same words off it
    for p in face_promises:
        faces, v = [str(f) for f in p["where"]["faces"]], p["value"]
        here = where_words(p["where"])
        if v is None:
            res(p, AFTER)
            continue
        lost = _lost_faces(fm, faces, p.get("sigs") or {})
        if lost:
            # a face id is not the face the user saw (the part was renumbered, MESH-1g): never sized as another face
            for k in [k for k, e in sizes.items() if _is_area(e) and str(k).startswith(SPEC_AREA)]:
                sizes[k]["faces"] = [f for f in sizes[k]["faces"] if str(f) not in lost]
                if not sizes[k]["faces"]:
                    sizes.pop(k)
            faces = [f for f in faces if f not in lost]
            if not faces:
                one = len(lost) == 1
                res(p, NOT_MET, f"You asked {p['told_as']}: not done - {'that face' if one else 'those faces'} could "
                                "not be found on the part as meshed, so no size was set there (no other face was "
                                f"guessed). Pick {'it' if one else 'them'} again.", lost=len(lost))
                continue
        held = [k for k, e in sizes.items() if _is_area(e) and set(map(str, e["faces"])) & set(faces)
                and _near(_mid_mm(e), v)]
        covered = {str(f) for k in held for f in sizes[k]["faces"]}
        wide = [k for k, e in sizes.items() if not _is_area(e) and not e.get("whole") and k not in claimed
                and _near(_mid_mm(e), v) and _same_words(e.get("quote"), p["quote"])]
        # NOTE-43: a body another reader sized from these same words (the model spec's "3 mm (Your model)", F13) is
        # taken off too - unless the words say the body ("this part", its name)
        if not MR.says_body(p["quote"], body_names):
            over = {str(b) for o in p.get("overruled") or () if isinstance(o, Mapping) and _near(o.get("value"), v)
                    for b in (o.get("where") or {}).get("bodies") or ()}
            wide += [k for k in sorted(over) if k in sizes and k not in wide and not _is_area(sizes[k])
                     and not sizes[k].get("whole") and k not in claimed and _near(_mid_mm(sizes[k]), v)]
        for k in wide:
            sizes.pop(k)                      # the pick's words never size a whole part (NOTE-31)
        if set(faces) <= covered and lost:
            res(p, DIFFERENTLY, f"You asked {p['told_as']}: set on the {len(faces)} still found; {len(lost)} could not "
                                "be found on the part as meshed, so no size was set there. Pick "
                                + ("it" if len(lost) == 1 else "them") + " again.", lost=len(lost))
            continue
        if set(faces) <= covered:
            res(p, MET, mended=bool(wide), **({"taken_off": len(wide)} if wide else {}))
            continue
        if any(_same_words(p["quote"], line.split('":', 1)[0]) for line in gone_lines):
            res(p, NOT_MET, f"You asked {p['told_as']}: not done - the faces you picked are not on the part as it "
                            "was meshed, so no size was set there (no other face was guessed). Pick them again.")
            continue
        missing = [f for f in faces if f not in covered and (known is None or f in known)]
        if not missing:
            res(p, NOT_MET, f"You asked {p['told_as']}: not done - the faces you picked could not be found on the "
                            "part as it was meshed, so no size was set there. Pick them again.")
            continue
        key = f"Promise_{p['id']}"
        mm = float(v) * 1e-3
        sizes[key] = {"min_m": mm, "max_m": mm, "faces": missing, "name": here, "quote": p["quote"],
                      "rule": RULE_CHECK}
        res(p, MET, mended=True, **({"taken_off": len(wide)} if wide else {}))
    for p in promises:
        if p in face_promises:
            continue
        w, v, kind = p.get("where") or {}, p["value"], p["kind"]
        if p.get("after") or kind in ("other", "count"):
            res(p, AFTER)
        elif kind == "size" and w.get("whole") and v is not None:
            # NOTE-41: the parts reader's "the rest" (on a one-part file: the part) and a part at the same size are
            # this same ask read twice - one ask, one row - never a replacement of it (F01, 11 Dec)
            own = [k for k in parts if k in sizes and not (sizes[k].get("whole") or sizes[k].get("rest")
                                                           or _near(_mid_mm(sizes[k]), v))]
            if own and len(own) == len(parts):
                by = sizes[own[0]]
                q = " ".join(str(by.get("quote") or "").split())[:200]
                res(p, DIFFERENTLY if own[0] in claimed else NOT_MET,
                    f"You asked {_g(v)} mm for the whole mesh: "
                    + (f"the part has its own size, {_g(_mid_mm(by) or 0)} mm" if own[0] in claimed else
                       f"not done - the part was given {_g(_mid_mm(by) or 0)} mm instead"
                       + (f", read from your words \"{q}\"" if q else "")) + ".")
            elif any(e.get("whole") and not e.get("rel_scale") and not _near(_mid_mm(e), v) for e in sizes.values()):
                res(p, NOT_MET, f"You asked {_g(v)} mm for the whole mesh: not done - the parts were held at another "
                                "size.")
            else:                             # (a part with no entry takes it: fea_requirements.whole_sizes)
                res(p, MET)
        elif kind == "size" and w.get("bodies") and v is not None:
            bad = [b for b in w["bodies"] if not _near(_mid_mm(sizes.get(b) or {}), v)]
            for b in bad:
                if b in parts:
                    sizes[b] = {"min_m": float(v) * 1e-3, "max_m": float(v) * 1e-3, "quote": p["quote"],
                                "rule": RULE_CHECK}
            res(p, MET, mended=bool(bad))
        elif kind == "size" and not w.get("faces") and not w.get("bodies"):
            res(p, AFTER)                     # a named place: the parts reader's, measured by the report (NOTE-33)
        elif kind in ("finer", "coarser"):
            res(p, AFTER)
        elif kind == "order":
            asked = P.asked_order(req)
            if v == 1 and asked == 1:
                res(p, MET)
            elif v == 1:
                from meshpipeline.contracts.model_spec import SOLID_ORDER_NEXT_BEST
                res(p, DIFFERENTLY, f"You asked {p['told_as']}: {SOLID_ORDER_NEXT_BEST}.")
            elif v == 2 and asked == 1:
                res(p, NOT_MET, f"You asked {p['told_as']}: not done - 4-node elements were asked in other words, "
                                "and those were built.")
            else:
                res(p, MET)
        elif kind == "treatment":
            from meshpipeline.contracts.model_spec import LEAVE_OUT_ON_SOLID
            if v == "solid":
                res(p, MET)
            elif v == "leave_out":
                res(p, DIFFERENTLY, f"You asked {p['told_as']}: {LEAVE_OUT_ON_SOLID}.")
            elif v == "solid_hex":
                # NOTE-spec21: a hex ask reaches this route only when no brick could be made (engines/model_route
                # to_solid): the next best, said - never "this run meshes every part as a solid, say shell"
                # (`row_said`: the row's own words - its "asked" already says what was asked)
                how = "it could not be meshed with hexahedra, so it is meshed with tetrahedra, with the sizes you set"
                res(p, DIFFERENTLY, f"You asked {p['told_as']}: {how}.", row_said=how)
            else:
                res(p, NOT_MET, f"You asked {p['told_as']}: not done - this run meshes every part as a solid. Say "
                                "\"mesh it as a shell\" (or set it on Your model) to have that part a shell.")
        elif kind == "thickness":
            res(p, NOT_MET, f"You asked {p['told_as']}: not done - a solid mesh keeps the walls of your CAD; a "
                            "thickness is set on a shell.")
        elif kind == "growth":
            got = ((req or {}).get("sizes") or {}).get("growth")
            res(p, MET if _near(got, v) else NOT_MET,
                "" if _near(got, v) else f"You asked {p['told_as']}: not done - no growth rate reached the planner.")
        elif kind == "wall_elements":
            got = (((req or {}).get("controls") or {}).get("wall_elements") or {}).get("value")
            res(p, MET if got == v else NOT_MET,
                "" if got == v else f"You asked {p['told_as']}: not done - the count did not reach the planner.")
        elif kind in ("max_edge", "min_edge"):
            key = "cap_mm" if kind == "max_edge" else "floor_m"
            ok = any(e.get("whole") and e.get(key) is not None for e in sizes.values()) or kind == "min_edge"
            res(p, MET if ok else NOT_MET, "" if ok else f"You asked {p['told_as']}: not done - no part holds it.")
        else:
            res(p, AFTER)
    order = {p["id"]: i for i, p in enumerate(promises)}
    results.sort(key=lambda r: order.get(r["id"], 0))
    return results, sizes


#: the planner's area made from a face the model spec sized (engines/fea_driver.spec_sizes)
SPEC_AREA = "Spec_Face_"


def _lost_faces(fm, faces: Iterable[str], sigs: Mapping) -> list[str]:
    """The faces whose signature does not match the face of that name on the part as meshed (cad/face_map.same_face);
    none when the face map or the signatures cannot say."""
    if fm is None or not sigs:
        return []
    from meshpipeline.cad.face_map import same_face
    out = []
    for f in faces:
        sig = sigs.get(f)
        try:
            if isinstance(sig, Mapping) and not same_face(fm, f, dict(sig)):
                out.append(f)
        except Exception as exc:  # noqa: BLE001 - a face that cannot be checked is left to the report
            logger.debug("promises: face %s not checked (%s)", f, type(exc).__name__)
    return out


def held_reach(ws: Path | str, plan: dict) -> dict:
    """NOTE-36 on the plan, before meshing: a promise "S on these faces, G elsewhere" is held in VOLUME by each zone's
    size and reach, not by its size alone. A rules' zone brought finer by the user's size keeps that size only
    AREA_REACH sizes deep (as the user's own area does, engines/fea_plan.user_sized) - its own reach, meant for its own
    size, held the pick's 0.5 mm through a 17 mm wall (dev, 11 Dec, PLAN-fea-44). A zone whose rule set its size keeps
    its reach. Mends the plan in place and records each zone mended; never raises."""
    try:
        from meshpipeline.engines import fea_plan as P
        reach_x = float(getattr(P, "AREA_REACH", 3.0))
        mended = []
        for z in plan.get("zones") or []:
            size, rule = float(z.get("size_m") or 0.0), float(z.get("rule_size_m") or 0.0)
            if z.get("kind") == "part" or not z.get("user") or not 0.0 < size < rule * (1.0 - 1e-6):
                continue
            cap = reach_x * size
            if float(z.get("reach_m") or 0.0) > cap * (1.0 + 1e-6):
                mended.append({"zone": z.get("id"), "reach_m": z["reach_m"], "now_m": cap})
                z["reach_m"] = cap
        if mended:
            logger.info("promises: %d zone(s) brought finer by a size you asked held it too deep - capped", len(mended))
            got = read(ws)
            write(ws, {**got, "reach_capped": mended})
        return plan
    except Exception as exc:  # noqa: BLE001 - the plan as made
        logger.warning("promises: reach not checked (%s)", type(exc).__name__)
        return plan


def mend_solid(state: Mapping | None, asked: Mapping | None, part_sizes: Mapping | None, sizes: dict | None,
               record: Mapping, surface, diag_m: float) -> tuple[dict | None, dict | None]:
    """NOTE-36's check on the solid route, with no workspace: (the sizes to plan with, {promises, disagreements,
    results} or None when nothing was promised). THE ONE COPY the run (keep_solid) and the plan step's cost
    (engines/fea_plan_options.requirements_plan) both use, so the count on the plan card is the run's own. Raises
    only what its callers guard."""
    from meshpipeline.engines import fea_plan as P
    from meshpipeline.engines import fea_requirements as FR
    state = state or {}
    req = MR.requirements_of(asked or {}) or {}
    built = build(req=req, spec=state.get("model_spec"), checklist=state.get("part_matches"),
                  notes=state.get("user_notes") or [])
    if not built["promises"]:
        return sizes, None
    parts = FR.part_ids(P.zones(record))
    names = getattr(surface, "names", None)
    results, mended = check_solid(built["promises"], sizes or {}, req=req, part_ids=parts,
                                  known_faces=list(names) if names else None,
                                  gone=[str(d) for d in (part_sizes or {}).get("dropped") or []], fm=surface,
                                  body_names=[str((b or {}).get("name") or "") for b in
                                              ((state.get("model_spec") or {}).get("bodies") or {}).values()
                                              if isinstance(b, Mapping)])
    if any(r.get("mended") or r.get("lost") for r in results):
        # the whole mesh's own size back on every part a pick's words were taken off (PLAN-fea-33)
        mended = FR.whole_sizes(mended, req, parts, base_m=P.base_size(diag_m))
    return mended, {**built, "results": results}


async def keep_solid(ws: Path | str, state: Mapping | None, asked: Mapping | None, part_sizes: Mapping | None,
                     sizes: dict, record: Mapping, surface, diag_m: float, *, publish=None) -> dict:
    """NOTE-35/36 ON THE SOLID ROUTE, before the first planning: the promise list built from the run's state and its
    reading, checked against the sizes the planner is about to be handed, mended where exact (the whole mesh's own
    size given back to a part a pick's words were taken off), kept in the workspace for the report (settle), and each
    promise not held as asked said on the progress line BEFORE the mesh starts. Returns the sizes to plan with; the
    sizes as given when nothing was promised or the guard itself fails (logged, never fatal)."""
    try:
        mended, kept = mend_solid(state, asked, part_sizes, sizes, record, surface, diag_m)
        if kept is None:
            return sizes
        built, results = kept, kept["results"]
        write(ws, {**built, "route": "solid", "results": results})
        for d in built["disagreements"]:
            logger.info("promises: the readers disagreed on %r - kept %s", d["quote"][:80], d["kept"])
        if publish is not None:
            from meshpipeline.contracts import narration as _N
            for i, line in enumerate(lines(results)):
                await _N.asay(publish, line, op_id=f"fea:promise:{i}")
        return mended
    except Exception as exc:  # noqa: BLE001 - the run as before, said in the log
        logger.warning("promises: not checked before meshing (%s)", type(exc).__name__, exc_info=True)
        return sizes


#: what became of one ask of a chat turn (turn_outcome)
SET, SET_DIFFERENTLY, NOT_PLACED, WAITING = "set", "set_differently", "not_placed", "waiting"


def turn_outcome(note: Mapping | None, spec: Mapping | None = None) -> list[dict]:
    """NOTE-35 FOR THE CHAT: what ONE message (a user note, with its picked faces) actually set, from the card's own
    rows - the one source a chat reply is written from, so it never says "I've set" beside a card row that set nothing.
    One entry per ask read from the message's words: {"asked": what (the card's point), "where": in words, "status":
    SET | SET_DIFFERENTLY (the next best, said why) | NOT_PLACED (nothing set: why) | WAITING (the user's click or the
    reading is still to come), "why", "quote", "words": one plain sentence}. Before the card has read the message, the
    run's own rule for a size typed with a pick (from_pick) is the one entry, SET. Pure; [] when nothing was asked."""
    if not isinstance(note, Mapping):
        return []
    text = str(note.get("text") or "")
    rows = [r for r in (spec or {}).get("brief") or [] if isinstance(r, Mapping)
            and r.get("quote") and _same_words(r["quote"], text) and len(_squash(r["quote"])) <= len(_squash(text))]
    out = []
    for r in rows:
        about = r.get("about") or {}
        kind, ids = str(about.get("kind") or "model"), list(about.get("ids") or [])
        if kind == "part" and ids and BN.is_id_said(about.get("name")):
            # NOTE-52: a part said as the Parts list names it, never its id ("recorded for part 6" on Block)
            about = {**about, "name": BN.listed([str(i) for i in ids], BN.of_spec(spec))}
        where = (str(about.get("name") or "") if kind in ("face", "feature", "part") and about.get("name") else
                 "the whole model" if kind == "model" else (f"{len(ids)} place{'s' if len(ids) != 1 else ''}"
                                                              if ids else "a place not found yet"))
        status = str(r.get("status") or "noted")
        sets = list(r.get("set") or [])
        got = (SET if status == "applied" and sets else
               SET_DIFFERENTLY if status == "next_best" and sets else
               WAITING if kind in ("face", "feature", "part") and not ids else
               NOT_PLACED)
        why = str(r.get("why") or "")
        point = str(r.get("point") or "").rstrip(".")
        words = {SET: f"{point}: set on {where}.", SET_DIFFERENTLY: f"{point}: the nearest there is on {where} - {why}.",
                 WAITING: f"{point}: not set yet - {why or 'pick the place on the model'}.",
                 NOT_PLACED: f"{point}: not set - {why or 'nothing in the model takes it yet'}."}[got]
        out.append({"asked": point, "where": where, "status": got, "why": why, "quote": str(r["quote"]),
                    "words": words})
    if not out:
        p = from_pick(note)
        if p is not None:
            out.append({"asked": f"{_g(p['value'])} mm elements", "where": p["where"]["words"], "status": SET,
                        "why": "", "quote": p["quote"], "words": f"{_g(p['value'])} mm elements: set on "
                                                                  f"{p['where']['words']}."})
    return out


def lines(results: Iterable[Mapping]) -> list[str]:
    """The lines said before the mesh starts: one per promise the plan does not hold as asked."""
    return [str(r["said"]) for r in results if r.get("outcome") in (NOT_MET, DIFFERENTLY) and r.get("said")]


def write(ws: Path | str, data: Mapping) -> None:
    try:
        Path(ws, FILE).write_text(json.dumps(data, default=str))
    except Exception as exc:  # noqa: BLE001 - the run as before, logged
        logger.warning("promises: not kept in the workspace (%s)", type(exc).__name__)


def read(ws: Path | str | None) -> dict:
    try:
        return json.loads(Path(ws, FILE).read_text()) if ws is not None else {}
    except Exception:  # noqa: BLE001 - none kept
        return {}


def not_checked(ws: Path | str, state: Mapping | None, *, route: str, req: Mapping | None = None) -> list[dict]:
    """NOTE-36 where a route's planner cannot be probed yet: every promise is recorded "not checked on this route" in
    the run's workspace and log - never silently skipped. Never raises."""
    try:
        state = state or {}
        built = build(req=req, spec=state.get("model_spec"), checklist=state.get("part_matches"),
                      notes=state.get("user_notes") or [])
        results = [{"id": p["id"], "kind": p["kind"], "outcome": NOT_CHECKED, "quote": p["quote"],
                    "told_as": p["told_as"], "said": f"not checked on the {route} route before meshing"}
                   for p in built["promises"]]
        for r in results:
            logger.info("promises: %s (%s) not checked on the %s route", r["id"], r["kind"], route)
        write(ws, {**built, "route": route, "results": results})
        return results
    except Exception as exc:  # noqa: BLE001 - the run as before
        logger.warning("promises: not recorded (%s)", type(exc).__name__)
        return []


# #
# (b2) THE SHELL ROUTE: each body's treatment checked before meshing and judged on the delivered mesh (NOTE-40)
# #

#: NOTE-40 (11 Dec, H02): A BODY'S TREATMENT IS A PROMISE ON EVERY ROUTE. "This solid, everything else a shell" was
#: meshed so, yet no line said which part became what - every line said "shell", and a reader of the result could
#: not tell. Each body the user's model sets is checked against the run's own model before meshing and judged from
#: the delivered mesh: met, met differently (said how and why), or not met.
RULE_TREATMENT = "NOTE-40"
_KIND_WORDS = {"shell": "a shell", "solid": "a solid", "solid_hex": "a hex solid", "leave_out": "left out"}


def _body_name(spec: Mapping | None, bid: str, rec: Mapping | None = None) -> str:
    b = BN.name_in(bid, (spec or {}).get("bodies") or {})       # NOTE-52: keyed "6" or "Part_6"
    name = str((b or {}).get("name") or "") if isinstance(b, Mapping) else ""
    if name and not BN.is_id_said(name):         # NOTE-52: never "Part_6" for a body with a name
        return name
    # NOTE-spec20: else the CAD's own name, as the run's record holds it (dev, 11 Dec, H02: "Mesh part 6 as a
    # solid" for the body the user's file calls Block)
    for p in (rec or {}).get("parts") or []:
        if isinstance(p, Mapping) and str(p.get("id")) == bid and p.get("cad_name") and str(p.get("name") or "").strip():
            return str(p["name"]).strip()
    return BN.said(bid)              # NOTE-52: "part 6", as the Parts list numbers it


def delivered_bodies(rec: Mapping | None) -> dict[str, str]:
    """NOTE-40: what each body is in a delivered shell run's mesh (engines/shell_run's record): "shell" (plate
    elements on its mid-surface), "solid" (kept as 10-node tetrahedra, NOTE-spec4), "out" (left out). A body with
    none of these is not in the mesh. {} when no mesh was made. Pure."""
    rec = rec or {}
    if not rec.get("made"):
        return {}
    out: dict[str, str] = {}
    for f in rec.get("faces") or []:
        if isinstance(f, Mapping) and f.get("part") and not f.get("solid") and int(f.get("elements") or 0) > 0:
            out[str(f["part"])] = "shell"
    for b in (rec.get("kept_solid") or {}).get("bodies") or []:
        out[str(b)] = "solid"
    for b in (rec.get("treatments") or {}).get("out") or []:
        out[str(b)] = "out"
    return out


def _model_row(want: str, made: Mapping) -> dict:
    """NOTE-40 on the analysis model (engines/model_route, its record's bodies_made): what the body was built as,
    against what was asked. Hex: swept bricks is met (wedges said); bricks with tetrahedra round the rest, or
    tetrahedra alone, is the next best, said."""
    mesh = str(made.get("mesh") or "")
    hexa, penta, tets, pyr = (int(made.get(k) or 0) for k in ("hexa", "penta", "tetra", "pyramids"))
    plates = int(made.get("quads") or 0) + int(made.get("trias") or 0)
    if not mesh:
        return {"met": False, "excess": 1, "delivered": "it is not in the delivered mesh"}
    if want == "solid_hex":
        if mesh == "swept hexahedra" and hexa:
            share = hexa / max(hexa + penta, 1)
            return {"met": True, "excess": 0,
                    "delivered": f"swept hex mesh: {hexa:,} hexahedra" + (f" and {penta:,} wedges ({share:.0%} hexahedra)"
                                                                      if penta else ", no wedges")}
        if hexa:
            return {"met": None, "differently": True, "excess": 0,
                    "delivered": f"hexahedra where it sweeps ({hexa:,}" + (f", and {penta:,} wedges" if penta else "")
                                 + f"), with {tets:,} tetrahedra joined by {pyr:,} pyramids round the rest"}
        why = str(made.get("fallback") or "no part of it sweeps")[:160]
        return {"met": None, "differently": True, "excess": 0, "delivered": f"meshed with tetrahedra instead: {why}"}
    if want == "shell":
        if "shell" in mesh:
            return {"met": True, "excess": 0, "delivered": f"a shell, {plates:,} plate elements"}
        why = str(made.get("shell_not_projected") or "its mid-surface could not be meshed")[:160]
        return {"met": None, "differently": True, "excess": 0, "delivered": f"kept as a solid instead: {why}"}
    if "shell" in mesh:
        return {"met": None, "differently": True, "excess": 0, "delivered": "meshed as a shell instead"}
    return {"met": True, "excess": 0, "delivered": f"a solid ({mesh})"}


def treatment_rows(spec: Mapping | None, rec: Mapping | None) -> list[dict]:
    """NOTE-40: one report row per body whose treatment the user's model sets, judged on the delivered shell run
    (`rec`): met; met differently - the next best, said with its reason (a body with no plate kept solid, a solid
    that could not be meshed made a shell, hex made as tetrahedra, a solid not tied to the shells); not met (not in
    the mesh). Rows in the requirement report's shape (engines/mesh_requirements.line, bucket). Pure."""
    from meshpipeline.contracts import model_spec as MS

    said = MS.treatments(spec)
    rec = rec or {}
    if not said or not rec.get("made"):
        return []
    got = delivered_bodies(rec)
    counts = (rec.get("kept_solid") or {}).get("counts") or {}
    tets = int(counts.get("solid_elements") or 0)
    per_shell: dict[str, int] = {}
    for f in rec.get("faces") or []:
        if isinstance(f, Mapping) and f.get("part") and not f.get("solid"):
            per_shell[str(f["part"])] = per_shell.get(str(f["part"]), 0) + int(f.get("elements") or 0)
    ties = {str(k): int(v) for k, v in (rec.get("ties_by_body") or {}).items()}
    alone = {str(b) for b in rec.get("not_joined") or []}
    told = " ".join(str(t) for t in rec.get("spec_told") or [])
    rows = []
    for bid, want in said.items():
        name = _body_name(spec, bid, rec)
        have = got.get(bid, "")
        row = {"id": f"treatment_{bid}", "field": "treatment", "body": bid, "rule": RULE_TREATMENT,
               # (the ask first: the line capitalises its first letter, never a part's own name - "mY_Panel")
               "asked": f"leave {name} out of the mesh" if want == "leave_out" else
               f"mesh {name} as {_KIND_WORDS.get(want, want)}"}
        made = (rec.get("bodies_made") or {}).get(bid) if rec.get("model_route") else None
        if isinstance(made, Mapping) and want != "leave_out":
            # the analysis model's own record of the body (bricks, wedges, tetrahedra, plates): judged on that
            row.update(_model_row(want, made))
            rows.append(row)
            continue
        if want == "leave_out":
            ok = have in ("out", "")
            row.update(met=ok, excess=0 if ok else 1,
                       delivered="left out" if ok else f"it is in the mesh as {_KIND_WORDS.get(have, have)}")
        elif want in ("solid", "solid_hex"):
            if have == "solid":
                alone_solid = sum(v == "solid" for v in got.values()) == 1
                built = (f"{tets:,} 10-node tetrahedra" if alone_solid else
                         f"10-node tetrahedra ({tets:,} across the solid parts)") if tets else "10-node tetrahedra"
                if bid in alone:
                    row.update(met=None, differently=True, excess=0,
                               delivered=f"a solid ({built}), but not tied to the shells: it meets no shell edge "
                                         "and sits on no shell's face")
                elif want == "solid_hex":
                    row.update(met=None, differently=True, excess=0,
                               delivered=f"a solid of {built}: an all-hex mesh of it could not be made here")
                else:
                    joined = f", tied to the shells ({ties[bid]:,} ties)" if ties.get(bid) else ""
                    row.update(met=True, excess=0, delivered=f"a solid, {built}{joined}")
            elif have == "shell":
                why = "it could not be meshed as a solid" if "could not be meshed as a solid" in told else \
                    "the run made it a shell"
                row.update(met=None, differently=True, excess=0, delivered=f"meshed as a shell instead: {why}")
            else:
                row.update(met=False, excess=1, delivered="it is not in the delivered mesh")
        else:
            if have == "shell":
                row.update(met=True, excess=0, delivered=f"a shell, {per_shell.get(bid, 0):,} plate elements")
            elif have == "solid":
                row.update(met=None, differently=True, excess=0,
                           delivered="kept as a solid instead: it has no plate in it to make a shell of")
            else:
                row.update(met=False, excess=1, delivered="it is not in the delivered mesh")
        rows.append(row)
    return rows


#: NOTE-spec24 (dev, 11 Dec, job 0207a014: "make the mesh hexahedral, 2 mm elements" ended "Of the 1 thing you asked
#: for" - the 2 mm had no row): A SIZE ASKED ON THE ANALYSIS MODEL IS JUDGED ON THE DELIVERED MESH. Each size promise
#: (typed for the whole mesh, set on a part in the model, or set on a picked face) gets a row: the size MEASURED on
#: the body's own elements (engines/model_route.built_sizes: the median edge across its bricks) against the size
#: asked - met inside the whole-mesh band, finer than asked, met differently (a size in one place used for the whole
#: brick part, NOTE-spec22; a part's own size before the whole mesh's, NOTE-spec1) or not met. Solid bodies only.
RULE_MODEL_SIZE = "NOTE-spec24"
_FACE_OF = re.compile(r"^(Part_\d+)_Face_\d+$")
ONE_SIZE = "this mesh is built at one size per part"


def _face_body(face: Any, bodies: Mapping) -> str:
    """The body a face id is on: the part its id names ("Part_2_Face_7"), else the only body there is ("Face_9" on a
    one-part file); "" when it cannot be told."""
    m = _FACE_OF.match(str(face))
    return m.group(1) if m else next(iter(bodies)) if len(bodies) == 1 else ""


def _mm_said(v: Any) -> str:
    return f"{float(f'{float(v):.3g}'):g}"


def _built_words(made: Mapping) -> str:
    """What a body's elements measure, in words: "bricks are about 2 mm" (", 1.67 mm along the stack" when the
    layers differ from the rows by more than the whole-mesh band)."""
    built = made.get("built_mm") or {}
    across, through = float(built.get("across") or 0.0), float(built.get("through") or 0.0)
    bricks = int(made.get("hexa") or 0) > 0
    said = f"{'hexahedra' if bricks else 'elements'} are about {_mm_said(across)} mm"
    if bricks and through and abs(through - across) > MR.GLOBAL_MET_BAND * across:
        said += f" across and {_mm_said(through)} mm along the stack"
    return said


def _size_on_body(asked: float, made: Mapping, place: str) -> dict:
    """One body's elements against one size asked (`place`: "whole", "body" or "face")."""
    across = float((made.get("built_mm") or {}).get("across") or 0.0)
    words = _built_words(made)
    whole = made.get("local_as_whole") if isinstance(made.get("local_as_whole"), Mapping) else None
    own = float(made.get("size_mm") or 0.0) if made.get("size_from") == "your model" else 0.0
    if place == "face":
        if whole and abs(float(whole.get("asked_mm") or 0.0) - asked) <= 1e-6 * asked:
            if whole.get("capped"):
                return {"met": None, "differently": True, "measured": across,
                        "delivered": f"the whole part is built finer instead ({words}): {_mm_said(asked)} mm on all "
                                     "of it would pass 3 million hexahedra"}
            return {"met": None, "differently": True, "measured": across,
                    "delivered": f"used for the whole part ({words}): {ONE_SIZE}"}
        if across <= asked * (1.0 + MR.GLOBAL_MET_BAND):
            return {"met": None, "differently": True, "already_finer": True, "measured": across,
                    "delivered": f"the whole part is already that fine ({words})"}
        return {"met": False, "applied": False, "excess": 1, "measured": across,
                "delivered": f"not applied ({words}): {ONE_SIZE}"}
    if MR.global_met(asked, across):
        return {"met": True, "excess": 0, "measured": across, "delivered": words}
    fitted = made.get("size_fitted") if isinstance(made.get("size_fitted"), Mapping) else None
    if fitted and across < asked:
        # PLAN-hex11: built finer so the whole part is bricks - said with why
        return {"met": None, "differently": True, "measured": across,
                "delivered": f"{words}: {fitted.get('why') or 'it does not fit at that size'}, so the part is built "
                             "finer and is all hexahedra"}
    if whole and across < asked:
        return {"met": None, "differently": True, "measured": across,
                "delivered": f"{words}: the {_mm_said(whole.get('asked_mm'))} mm you set in one place is used for "
                             "the whole part"}
    if place == "whole" and own and not MR.global_met(asked, own):
        return {"met": None, "differently": True, "measured": across,
                "delivered": f"{words}: the {_mm_said(own)} mm set for that part in your model is used"}
    if across < asked:
        return {"met": None, "finer_than_asked": True, "measured": across,
                "delivered": f"{words}, finer than the {_mm_said(asked)} mm asked: the rows and rings are fitted to "
                             "the part's edges and holes"}
    return {"met": False, "excess": 1, "measured": across, "delivered": words}


def with_typed_size(kept: Mapping | None, req: Mapping | None) -> dict:
    """NOTE-spec24: the promise list with the size the notes typed for the whole mesh on it. The list of a shell or
    model run is built without the notes' reading (check_shell), so "2 mm elements" typed beside "hex" was no promise
    at all. Left out when a promise already holds that row, or the same size on a part or the whole mesh (the model
    read the same words into the part's own size: one ask, one row). Pure."""
    out = dict(kept or {})
    promises = [dict(p) for p in out.get("promises") or [] if isinstance(p, Mapping)]
    results = [dict(r) for r in out.get("results") or [] if isinstance(r, Mapping)]
    for p in _from_requirements(req):
        v = p.get("value")
        if p["kind"] != "size" or not p["where"].get("whole") or not isinstance(v, (int, float)) or v <= 0:
            continue
        same = [q for q in promises if q.get("kind") == "size" and (
            (p.get("row") and q.get("row") == p.get("row"))
            or (not (q.get("where") or {}).get("faces") and isinstance(q.get("value"), (int, float))
                and abs(float(q["value"]) - float(v)) <= 1e-6 * float(v)))]
        if same:
            continue
        p["id"] = f"P{len(promises) + 1}"
        promises.append(p)
        results.append({"id": p["id"], "kind": p["kind"], "quote": p["quote"], "told_as": p["told_as"],
                        "outcome": AFTER, "said": "judged on the delivered mesh"})
    out["promises"], out["results"] = promises, results
    return out


def model_size_rows(spec: Mapping | None, rec: Mapping | None, kept: Mapping | None,
                    req: Mapping | None = None) -> list[dict]:
    """NOTE-spec24: one report row per size promise of an analysis-model run (`rec`: engines/model_route's record),
    judged on the delivered mesh; a promise that came from a row of the notes' reading (`req`) keeps that row's own
    words and id. [] on any other run, or when no solid body was measured. Each row carries "promise" (its id). Pure."""
    rec = rec or {}
    if not (rec.get("model_route") and rec.get("made")):
        return []
    solid = {str(b): m for b, m in (rec.get("bodies_made") or {}).items() if isinstance(m, Mapping)
             and isinstance(m.get("built_mm"), Mapping) and float(m["built_mm"].get("across") or 0.0) > 0.0}
    if not solid:
        return []
    asked_rows = {str(r.get("id")): r for r in (req or {}).get("rows") or [] if isinstance(r, Mapping) and r.get("id")}
    order = [NOT_MET, DIFFERENTLY, MET]
    rows: list[dict] = []
    for p in (kept or {}).get("promises") or []:
        if not isinstance(p, Mapping) or p.get("kind") != "size":
            continue
        try:
            asked = float(p.get("value"))
        except (TypeError, ValueError):
            continue
        where = p.get("where") or {}
        if asked <= 0:
            continue
        if where.get("faces"):
            place = "face"
            # (a one-part file names its faces "Face_9", with no part before it: dev job ae02afd5, 11 Dec - the face
            # ask had no row at all and the tally said 2 things of 3)
            bodies = sorted({_face_body(f, solid) for f in where["faces"]} & set(solid))
            what = f"{_mm_said(asked)} mm on {where_words({'faces': where['faces']})}"
        elif where.get("bodies"):
            place = "body"
            bodies = [str(b) for b in where["bodies"] if str(b) in solid]
            what = f"{_mm_said(asked)} mm elements on " + ", ".join(_body_name(spec, b, rec) for b in bodies[:3])
        elif where.get("whole"):
            place, bodies = "whole", list(solid)
            what = f"{_mm_said(asked)} mm elements on the whole mesh"
        else:
            continue
        if not bodies:
            continue
        judged = [(b, _size_on_body(asked, solid[b], place)) for b in bodies]
        body, worst = min(judged, key=lambda bj: order.index(MR.bucket(bj[1])))
        if len(judged) > 1:
            # several parts: the row stands as its worst part, each said by name
            worst = {**worst, "delivered": "; ".join(f"{_body_name(spec, b, rec)}: {j['delivered']}"
                                                     for b, j in judged[:4])}
        base = dict(asked_rows.get(str(p.get("row"))) or {})
        row = {**base, "id": str(base.get("id") or f"size_{p.get('id')}"),
               "field": str(base.get("field") or "promise:size"), "asked": str(base.get("asked") or what),
               "rule": RULE_MODEL_SIZE, "promise": p.get("id"), "body": body}
        if p.get("quote") and not row.get("quote"):
            row["quote"] = p["quote"]
        for k in ("met", "differently", "finer_than_asked", "already_finer", "applied", "excess", "unchecked"):
            row.pop(k, None)
        row.update(worst)
        rows.append(row)
    return rows


def model_limit_rows(ws: Path | str, rec: Mapping | None, req: Mapping | None) -> list[dict]:
    """RESULT-4 on the analysis model: each quality limit the user typed (a "limit:<measure>" row of the notes'
    reading `req`) measured over EVERY solid element of the delivered model (engines/solid_shape.asked_values, on the
    model the route kept, engines/fea_view_quality.MODEL_SOLID_FILE) by the report's own rule (mesh_requirements
    .limit_row) - the count the result's row, the view's jump and the report say. A limit no figure of a solid
    element reads is told "not applied", with why - never left out. Said in the row as read: a typed Jacobian is read
    as the scaled Jacobian at the element's corners (the model's own measure, solid_shape); on a model that also has
    plate elements, the count is of its solid elements and the row says so (a plate's figure of the same name is
    another measure - engines/shell_quality - and is not mixed into one number). [] on any other run, or with no such
    row."""
    import numpy as np

    from meshpipeline.engines import solid_shape as SS
    from meshpipeline.engines.fea_view_quality import load_model_solid

    rec = rec or {}
    if not (rec.get("model_route") and rec.get("made")) or not req:
        return []
    limits = {str(x.get("id")): x for x in req.get("limits") or [] if isinstance(x, Mapping)}
    asked = [r for r in req.get("rows") or [] if isinstance(r, Mapping)
             and str(r.get("field") or "").startswith("limit:") and str(r.get("id")) in limits]
    ms = load_model_solid(ws) if asked else None
    if not ms:
        return []
    n = sum(len(c) for _k, c in ms["blocks"])
    plates = int(rec.get("quads") or 0) + int(rec.get("trias") or 0)
    rows = []
    for r in asked:
        lim = limits[str(r["id"])]
        measure, op = str(lim.get("measure")), str(lim.get("op"))
        v = SS.asked_values(ms["x_mm"], ms["blocks"], measure, op)
        if v is None or not np.isfinite(v).any():
            name = MR.MEASURES[measure][3] if measure in MR.MEASURES else measure.replace("_", " ")
            got = {"applied": False, "met": None,
                   "delivered": f"not applied - {name} is not a measure of this model's solid elements"}
        else:
            got = MR.limit_row(lim, v[np.isfinite(v)], n)
            said = []
            if measure == "jacobian":
                said.append("the Jacobian read as the scaled Jacobian at each element's corners (1 is a perfect "
                            "element)")
            if plates:
                said.append(f"counted on the {n:,} solid elements only - the {plates:,} plate "
                            f"element{' is' if plates == 1 else 's are'} not counted")
            if said:
                got["delivered"] = f"{got['delivered']} ({'; '.join(said)})"
        rows.append({"id": r["id"], "field": str(r["field"]), "asked": str(r.get("asked") or lim.get("quote") or ""),
                     "op": op, **got, **({"from": r["from"]} if r.get("from") else {}), **MR.carried(r)})
    return MR.finish_report(rows, n, "")["rows"]


def check_shell(ws: Path | str, state: Mapping | None, *, route: str, req: Mapping | None = None) -> list[dict]:
    """NOTE-36 / NOTE-40 before a shell or mixed run: each body's treatment promise is in the model the run is handed
    (state["model_spec"], which the bodies route meshes body by body, engines/body_treatment) and is judged on the
    delivered mesh (settle_shell); the other promises are recorded "not checked on this route" (not_checked).
    Writes the workspace's promise list; returns the results. Never raises."""
    try:
        state = state or {}
        spec = state.get("model_spec")
        built = build(req=req, spec=spec, checklist=state.get("part_matches"), notes=state.get("user_notes") or [])
        results = []
        for p in built["promises"]:
            res = {"id": p["id"], "kind": p["kind"], "quote": p["quote"], "told_as": p["told_as"]}
            if p["kind"] == "treatment":
                bodies = [str(b) for b in (p.get("where") or {}).get("bodies") or []]
                res.update(outcome=AFTER, said="judged on the delivered mesh", bodies=bodies)
                logger.info("promises: %s (%s on %s) judged on the delivered mesh (%s)", p["id"], p.get("value"),
                            ",".join(bodies), RULE_TREATMENT)
            else:
                res.update(outcome=NOT_CHECKED, said=f"not checked on the {route} route before meshing")
                logger.info("promises: %s (%s) not checked on the %s route", p["id"], p["kind"], route)
            results.append(res)
        write(ws, {**built, "route": route, "results": results})
        return results
    except Exception as exc:  # noqa: BLE001 - the run as before
        logger.warning("promises: not recorded (%s)", type(exc).__name__)
        return []


def settle_shell(ws: Path | str, spec: Mapping | None, rec: dict) -> list[dict]:
    """NOTE-40 after a shell or mixed run: each body's treatment row judged on the delivered mesh, put among the
    run's requirement rows (rec["requirements"]["rows"], which the delivery's report and the asks tally read), the
    promise list's results settled with them, and one line said with the result. Returns the rows. Never raises."""
    try:
        rows = treatment_rows(spec, rec)
        kept = read(ws)
        # NOTE-spec24: on the analysis model each size asked is judged on the delivered mesh too
        try:
            asked = MR.requirements_of(MR.read(ws)) if rec.get("model_route") else None
            if asked:
                kept = with_typed_size(kept, asked)
            sized = model_size_rows(spec, rec, kept, asked)
        except Exception as exc:  # noqa: BLE001 - the treatments' rows as before
            logger.warning("promises: the sizes were not judged (%s: %s)", type(exc).__name__, str(exc)[:200])
            sized = []
        # RESULT-4: ... and each quality limit typed, over every solid element of the model
        try:
            sized = [*sized, *model_limit_rows(ws, rec, asked)]
        except Exception as exc:  # noqa: BLE001 - the other rows as before
            logger.warning("promises: the typed limits were not judged (%s: %s)", type(exc).__name__, str(exc)[:200])
        if not rows and not sized:
            return []
        req = dict(rec.get("requirements") or {})
        mine = {r["id"] for r in sized}
        req["rows"] = [*[r for r in req.get("rows") or [] if isinstance(r, Mapping) and r.get("field") != "treatment"
                         and r.get("id") not in mine], *rows, *sized]
        rec["requirements"] = req
        by_promise = {r["promise"]: r for r in sized if r.get("promise")}
        for res in kept.get("results") or []:
            if res.get("id") in by_promise:
                res.update(outcome=MR.bucket(by_promise[res["id"]]), said=MR.line(by_promise[res["id"]]))
        if not rows:
            if kept:
                write(ws, kept)
            return sized
        by_body = {r["body"]: r for r in rows}
        for res in kept.get("results") or []:
            if res.get("kind") == "treatment":
                got = [by_body[b] for b in res.get("bodies") or [] if b in by_body]
                if got:
                    worst = min((MR.bucket(r) for r in got), key=[NOT_MET, DIFFERENTLY, MET].index)
                    res.update(outcome=worst, said="; ".join(MR.line(r) for r in got))
        if kept:
            write(ws, kept)
        from meshpipeline.contracts.user_notes import record_remark
        record_remark(ws, "Each part as you set it: " + " ".join(MR.line(r) for r in rows), by="body_treatment",
                      whole=True)
        return [*rows, *sized]
    except Exception as exc:  # noqa: BLE001 - the mesh is the result; the rows are said where they can be
        logger.warning("promises: the parts' treatments were not judged (%s: %s)", type(exc).__name__, str(exc)[:200])
        return []


# #
# (c) THE VERDICT: each promise's outcome settles its row of the solid report
# #

def settle(rows: list[dict], kept: Mapping | None) -> list[dict]:
    """NOTE-36: the report's rows with each checked promise's outcome on its row - not met (said why) or met
    differently (said how) where the check before meshing found it so; a promise with no row of its own (a body's
    treatment, a size the spec or a pick gave) gets one, so every promise ends in one of the three. Rows the check
    found met keep what the built mesh measured. Pure."""
    results = [r for r in (kept or {}).get("results") or [] if isinstance(r, Mapping)]
    if not results:
        return rows
    out = [dict(r) for r in rows]
    for res in results:
        outcome = res.get("outcome")
        row = next((r for r in out if res.get("row") and r.get("id") == res["row"]), None)
        if row is None and res.get("quote"):
            row = next((r for r in out if _same_words(r.get("asked"), res["quote"])
                        or _same_words(r.get("quote"), res["quote"])), None)
        if outcome == NOT_MET:
            fix = {"met": False, "applied": False, "delivered": str(res.get("said") or "not done"), "promise": res["id"]}
        elif outcome == DIFFERENTLY:
            fix = {"met": None, "differently": True, "delivered": str(res.get("row_said") or res.get("said") or ""),
                   "promise": res["id"]}
        else:
            continue
        if row is not None:
            if outcome == DIFFERENTLY and MR.bucket(row) == MR.NOT_MET:
                continue                       # measured not met on the built mesh: that stands
            row.update(fix)
        else:
            out.append({"id": res["id"], "field": f"promise:{res.get('kind')}", "asked": str(res.get("told_as") or ""),
                        "excess": 0 if outcome != NOT_MET else 1, **fix})
    return out


__all__ = ["AFTER", "DIFFERENTLY", "FILE", "MET", "NOT_CHECKED", "NOT_MET", "RULE_CHECK", "RULE_LIST",
           "RULE_MODEL_SIZE", "RULE_TREATMENT", "build", "model_limit_rows", "model_size_rows", "with_typed_size", "check_shell", "check_solid", "delivered_bodies", "settle_shell", "treatment_rows", "from_pick", "held_reach", "keep_solid", "lines", "mend_solid", "turn_outcome", "not_checked", "read", "settle", "where_words", "write"]
