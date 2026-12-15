# Responsibility: Tie the phrases of the user's notes that are about PARTS ("3-4 mm for the frame rail", "refine near the bolts", "the inlet duct is the long tube") to the real parts of the model, for every route: the vision model is shown the parts as measured (a facts table) and as drawn (pictures, each part its own colour and number) and answers with part ids, what the phrase asks (a size, finer, coarser, a name) and the user's own numbers; the rules check every entry and drop what does not hold.
# Boundaries: the model only ever picks part ids from the table and repeats numbers from a quote of the user's words - it invents no size. A model that is off, slow, unsure, wrong or down never fails a run: nothing is applied for that phrase, and it is said. What a route does with the mapping is the route's (the FEA sizes: engines/fea_plan PLAN-fea-29).
# Collaborates with: engines/fea_part_sizes.py (the FEA route), render/part_pictures.py (the pictures), contracts/model_inference (the reviewer route - the vision model the geometry check asks; contracts/decision_cache keys and replays it), contracts/user_notes (the notes, word for word).
"""THE USER'S WORDS TIED TO PARTS (NOTE-4), for any route.

The model answers with ONE `part_words` call:

    {"phrases": [{"parts": ["Part_9"], "everything_else": false, "ask": "size", "min": 3, "max": 4, "unit": "mm",
                  "quote": "3 - 4 mm for the frame rail", "why": "the only long hollow beam", "confidence": 0.9}],
     "words": ["..."]}

`ask`: "size" (an element size: min and max in the user's own numbers), "refine" (finer there), "coarsen"
(coarser there) or "name" (which part is which); only "size" carries numbers. The rules check each entry
(`check`): the quote is the user's own words (found in the notes), a size's numbers are in the quote, min <= max,
both positive, the unit one of mm / cm / m / in (converted to mm), every id in the table, the size sane for each
part (no finer than PART_FINEST of the part, no coarser than the part itself), the model sure enough
(MIN_CONFIDENCE: "unsure" is allowed and applies nothing), no part given two sizes (the first keeps it). What fails
is dropped with a plain note; the rest stands. No answer and none saved: nothing is applied, and said.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from meshpipeline.cad import bolt_places as BP
from meshpipeline.contracts.event_stream import StaleExecutionPublish

logger = logging.getLogger(__name__)

RULE = "NOTE-4"
TOOL = "part_words"
ASKS = ("size", "refine", "coarsen", "name")
#: NOTE-4: what a phrase's words name - whole parts (or a listed area), a portion of one part no row is, or unsure
EXTENTS = ("whole", "portion", "unsure")
#: where the pictures are kept in the workspace, and the record beside them
PICTURES_DIR = "part_pictures"
#: how long the model may take before nothing is applied (the same as the other FEA decision)
TIMEOUT_S = 180.0
MIN_WAIT_S = 20.0
#: the most parts in the table (an assembly past it: the largest by volume, the rest said)
MAX_PARTS = 120
#: an entry the model is less sure of than this is dropped (applied nothing) with a note
MIN_CONFIDENCE = 0.6
#: a size finer than the part's diagonal over this is not a size anyone means for that part (0.001 mm on a bolt)
PART_FINEST = 2000.0
UNITS_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4}
#: alike parts: the same size and volume within this share
ALIKE_SHARE = 0.02


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _g(v: float) -> float:
    return float(f"{float(v):.4g}")


# #
# what the parts are, measured
# #

def _part_of(name: str) -> str:
    """Part_k of an assembly's Part_k_Face_j; "Part_1" for a single part's Face_j."""
    head, sep, _tail = str(name).rpartition("_Face_")
    return head if sep else "Part_1"


def part_table(record: Mapping, surface) -> list[dict]:
    """One row per part, the facts the model ties words to: its CAD name, its box (longest first), volume,
    area, how full its box is (a hollow beam or a thin plate is far under 1), its walls, the bores and
    shafts it has (diameters of its round faces), how many alike, and which parts it touches."""
    import numpy as np

    names = list(getattr(surface, "names", []) or [])
    label = np.asarray(getattr(surface, "label", []), dtype=np.int64)
    tris = np.asarray(getattr(surface, "tris", []), dtype=np.int64).reshape(-1, 3)
    xyz = np.asarray(getattr(surface, "xyz", []), dtype=float).reshape(-1, 3)
    part_of_label = np.array([_part_of(n) for n in names] + ["?"], dtype=object)
    lab = np.where((label >= 0) & (label < len(names)), label, len(names))
    tri_part = part_of_label[lab] if len(tris) else np.zeros(0, dtype=object)
    bases = {str(b.get("id")): b for b in record.get("part_bases") or []}
    asm = record.get("assembly_plan") or {}
    touches: dict[str, set[str]] = {}
    for p in asm.get("pair_list") or []:
        ps = [str(x) for x in (p.get("parts") or []) if x]
        for a in ps:
            touches.setdefault(a, set()).update(x for x in ps if x != a)
    faces = record.get("faces") or {}
    ids = sorted({str(x) for x in tri_part if x != "?"} | set(bases), key=_part_order)
    rows: list[dict] = []
    for pid in ids:
        sel = np.flatnonzero(tri_part == pid) if len(tris) else np.zeros(0, dtype=np.int64)
        row: dict = {"id": pid, "name": str((bases.get(pid) or {}).get("name") or "")}
        if len(sel):
            t = tris[sel]
            pts = xyz[np.unique(t)]
            ext = sorted((pts.max(axis=0) - pts.min(axis=0)).tolist(), reverse=True)
            a, b, c = xyz[t[:, 0]], xyz[t[:, 1]], xyz[t[:, 2]]
            vol = abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0)
            area = float(0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1).sum())
            box = max(ext[0] * ext[1] * ext[2], 1e-12)
            row.update(size_mm=[_g(e) for e in ext], diag_mm=_g(float(np.linalg.norm(ext))),
                       volume_mm3=_g(vol), area_mm2=_g(area), box_fill=round(min(1.0, vol / box), 3))
        own = {n: r or {} for n, r in faces.items() if _part_of(n) == pid}
        walls = sorted(float(r.get("thickness_wall_mm") or r.get("thickness_median_mm") or 0.0) for r in own.values())
        walls = [w for w in walls if w > 0]
        if walls:
            mins = [float(r["thickness_min_mm"]) for r in own.values() if _f(r.get("thickness_min_mm"))]
            row["thinnest_wall_mm"] = _g(min(mins) if mins else walls[0])
            row["typical_wall_mm"] = _g(walls[len(walls) // 2])
        tap = (record.get("thickness") or {}).get("tapered") or {}
        if _f(tap.get("min_mm")) and _part_of(str(tap.get("face") or "")) == pid \
                and float(tap["min_mm"]) < float(row.get("thinnest_wall_mm") or float("inf")):
            # a blade's faces read no wall of their own (they taper to an edge): their median wall is the part's
            # thinnest, the one the panel shows (cad/fea_measure `thickness.tapered`; live run 3, 15 Dec)
            row["thinnest_wall_mm"] = _g(float(tap["min_mm"]))
        bores = sorted({_g(2 * float(r["radius_mm"])) for r in own.values()
                        if r.get("kind") == "cylinder" and r.get("concave") and _f(r.get("radius_mm"))})
        shafts = sorted({_g(2 * float(r["radius_mm"])) for r in own.values()
                         if r.get("kind") == "cylinder" and not r.get("concave") and _f(r.get("radius_mm"))})
        kinds: dict[str, int] = {}
        for r in own.values():
            kinds[str(r.get("kind") or "other")] = kinds.get(str(r.get("kind") or "other"), 0) + 1
        row.update(faces=len(own), face_kinds=dict(sorted(kinds.items())))
        if bores:
            row["bore_diameters_mm"] = bores[:8]
        if shafts:
            row["shaft_diameters_mm"] = shafts[:8]
        if pid in touches:
            row["touches"] = sorted(touches[pid], key=_part_order)
        rows.append(row)
    for row in rows:
        row["alike"] = sum(1 for o in rows if _alike(row, o))
    if len(rows) > MAX_PARTS:
        rows = sorted(rows, key=lambda r: -float(r.get("volume_mm3") or 0.0))[:MAX_PARTS]
        rows.sort(key=lambda r: _part_order(r["id"]))
    return rows


def check_record(record: Mapping) -> dict:
    """The geometry check's FEA record (cad/fea_measure, an assembly's under fea_assembly.FACT_KEY) in the shape
    part_table reads off the driver's: each part's id and CAD name, and which parts touch."""
    asm = record.get("assembly") or {}
    return {"faces": record.get("faces") or {}, "hot_spots": record.get("hot_spots") or [], "bores": record.get("bores") or [],
            "part_bases": [{"id": p.get("id"), "name": p.get("name") or ""} for p in asm.get("parts") or []
                           if p.get("id")],
            "assembly_plan": {"pair_list": [{"parts": list(i.get("parts") or [])}
                                            for i in asm.get("interfaces") or []]}}


def _alike(a: Mapping, b: Mapping) -> bool:
    va, vb = _f(a.get("volume_mm3")), _f(b.get("volume_mm3"))
    sa, sb = a.get("size_mm") or [], b.get("size_mm") or []
    if not va or not vb or len(sa) != 3 or len(sb) != 3:
        return a is b
    def near(x: float, y: float) -> bool:
        return abs(x - y) <= ALIKE_SHARE * max(abs(x), abs(y), 1e-9)

    return near(va, vb) and all(near(x, y) for x, y in zip(sa, sb, strict=True))


def _part_order(pid: str) -> int:
    try:
        return int(str(pid).rsplit("_", 1)[-1])
    except ValueError:
        return 0


# #
# what the model is shown
# #

SYSTEM = """You tie an engineer's words about PARTS of the model they are meshing to the parts themselves.
You are given their notes word for word, a table of the parts as measured (id, CAD name, box size longest first,
volume, how full its box is - a hollow beam or a thin plate is far under 1 -, walls, bore and shaft diameters, how
many parts are alike, which parts each touches), and pictures: the whole model with each part in its own colour and
its id number on it, and each part alone with its id.

Call part_words once. For each phrase in the notes about particular parts - an element SIZE there (a length per
element: "an element size of around 3-4 mm for X", "2 mm elements on the bolts", "mesh everything else at 5 mm"):
ask "size"; finer there without a number ("refine near the mounts"): ask "refine"; coarser there: "coarsen";
only which part is which ("the long tube is the inlet duct"): "name". For each:
- parts: the ids of the parts it means, from the table only. Tie the words to parts by what they ARE: the CAD name
  when it says, else the shape - a long hollow or open beam (long box, low box_fill) is a frame member, rail or beam; a
  cylinder with a hex head and a shaft the size of a thread (M8 = 8 mm) is a bolt; a thin flat ring is a washer;
  a short thick tube welded or set into a larger part is a boss; a small plate with holes is a bracket. Count:
  "the bolts" is every alike bolt. If the words mean every part not named elsewhere ("everything else", "the
  rest"), give parts [] and everything_else true.
- min, max: for "size" only, the numbers EXACTLY as the user wrote them, in their unit (unit: mm, cm, m or in); a
  single number is min = max. Never convert, never invent, never round. Any other ask: 0 and 0.
- quote: the user's own words for this phrase, copied exactly from the notes (the numbers in it).
- why: one short plain sentence - which parts you took and what told you ("Part_9 is the only long hollow beam").
- confidence: 0 to 1. Below 0.6 when you cannot tell which parts are meant - say so in why; never guess. It is
  about WHICH parts or areas only: whether the words mean all of a part or a piece of it is extent, never a reason
  for a lower confidence (on a model of one part, the part is never in doubt).
Some rows are AREAS INSIDE A PART (feature: true): a hole or a group of alike holes, a bore, a notch, fillets,
bosses or shafts, a flange (kind "flange": a plate-like region with bolt holes through it, its thickness_mm), thin
walls (ribs), a large flat face - each with a plain name, how many, its size and the part it is in (in_part); in the
pictures each area has its own colour and an F number (F3 is Feature_3), the rest of the part grey. Words about such
an area ("1 mm at the mounting holes", "fine on the fillets", "coarser on the big flat face") take the area's id;
words about a whole part take the part's id; "elsewhere" or "everything else" means the rest of the parts
(everything_else true), never the areas. A hole row with bolt true is one a bolt would use: "the bolt holes", "the
mounting holes" take the bolt rows; "the flanges" take the flange rows.
A large flat face says how it lies in the pictures (z is up there): "upright", or "level" at the top or bottom of
its part. Words that name a piece of a part take the area that is that piece when one is listed ("the vertical
leg" of a bent bracket: its upright flat face; "the top face": the level one at the top).
- extent: what the words name, judged from the part itself as the table and the pictures show it - never from the
  word alone:
  "whole": whole parts, or a listed area. The name the user gives a part is the whole part, whatever word they use
  for it: on a model that is one flat motor-mount plate, "the base plate" is that part; on a model that is one
  bracket, "the bracket", "the mount", "the body" or "the part" is that part; on a model of a plate bolted to a
  frame, "the plate" is the plate's part, all of it; "the bolts" is every bolt, all of each.
  "portion": only a piece of one part that no row of the table is: "the vertical leg" of an L-shaped plate that is
  one flat face, "the left end" of a rail, "one side" of a plate, "near the tip" of a blade, "the upper half" of a
  housing. Give that part's id - the whole part is then the nearest there is, and the user is told so.
  "unsure": you cannot tell whether the words mean the whole part or a piece of it (told as the nearest there is).
- extent_words: the words of the quote that name the place, copied exactly ("the base plate", "the vertical leg").
NOT sizes: an element COUNT ("500k elements"), loads, pressures, bolt sizes alone (M8), part dimensions,
elements through a wall. If the notes say nothing about particular parts, phrases is an empty list.
words: one or two short plain sentences for the user on how you read their words. No ids-only answers: name the
parts as the user did."""


def size_tool() -> dict:
    return {"type": "function", "function": {
        "name": TOOL,
        "description": "The phrases of the user's notes about particular parts, tied to the parts' ids.",
        "parameters": {
            "type": "object", "additionalProperties": False, "required": ["phrases", "words"],
            "properties": {
                "phrases": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["parts", "everything_else", "ask", "min", "max", "unit", "quote", "why",
                                 "confidence", "extent", "extent_words"],
                    "properties": {
                        "parts": {"type": "array", "items": {"type": "string"}},
                        "everything_else": {"type": "boolean"},
                        "ask": {"type": "string", "enum": list(ASKS)},
                        "min": {"type": "number"}, "max": {"type": "number"},
                        "unit": {"type": "string", "enum": list(UNITS_MM)},
                        "quote": {"type": "string"}, "why": {"type": "string"},
                        "confidence": {"type": "number"},
                        "extent": {"type": "string", "enum": list(EXTENTS)},
                        "extent_words": {"type": "string"}}}},
                "words": {"type": "array", "items": {"type": "string"}}}}}}


def squash(text: str) -> str:
    return " ".join(re.sub(r"[^\w.\-–]+", " ", str(text or "").casefold()).split()).strip(" .")


def sentences(text: str) -> list[str]:
    """The sentences (and lines) of a text, as written."""
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", str(text or "")) if s.strip()]


def notes_text(state: Mapping) -> str:
    """THE USER'S OWN WORDS, and only those: what they typed in the notes box and their own chat messages as kept
    (contracts/user_notes.own_notes), word for word. Never the intake's summary of the request (request_txt, a
    model's rewrite): read beside the notes, its sentences were quoted back to the user as theirs - on the card's
    checklist (NOTE-5) and as "not applied" lines."""
    from meshpipeline.contracts.user_notes import own_notes, render
    return render(own_notes((state or {}).get("user_notes") or []))


def wanted(state: Mapping) -> bool:
    """Asked only when the user left words to read (a run without notes asks nothing)."""
    return bool(notes_text(state).strip())


def messages_for(state: Mapping, table: list[dict], pictures: list[Path], *, consumer: str,
                 purpose: str = "") -> list[dict]:
    """What the reader is sent: the notes and the parts table, the parts' pictures, then the user's own pictures
    (NOTE-16: the newest few, each after a line naming the note it came with - contracts/user_pictures; their data
    URLs exist only here, in the request). Blocking (the pictures are read)."""
    from meshpipeline.contracts.user_notes import own_notes, prompt_block
    from meshpipeline.contracts.user_pictures import content_parts
    s = state or {}
    notes = own_notes(s.get("user_notes") or [])
    text = {"mesh_for": purpose,
            "user_notes": prompt_block(notes, consumer=consumer),
            "parts": table,
            "pictures": [p.stem for p in pictures]}
    content: list[dict] = [{"type": "text", "text": json.dumps(text, sort_keys=True, separators=(",", ":"))}]
    for p in pictures:
        content.append({"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(Path(p).read_bytes()).decode("ascii")}})
    content += content_parts(notes, s.get("session_id"))
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}]


# #
# the answer, checked
# #

_DASHES = re.compile(r"[‐-―−]")
_NUM = re.compile(r"\d+(?:[.,]\d+)?|\.\d+")


def _norm(text: str) -> str:
    return " ".join(_DASHES.sub("-", str(text or "")).casefold().split())


def quoted_in(quote: str, text: str) -> bool:
    """The reader's own word-for-word test (`check`): whether a phrase's quote stands in a text."""
    q = _norm(quote)
    return bool(q) and q in _norm(text)


def _numbers(text: str) -> list[float]:
    return [float(m.replace(",", ".")) for m in _NUM.findall(_DASHES.sub("-", str(text or "")))]


def check(arguments: str, table: list[dict], notes: str,
          unsure: list[dict] | None = None) -> tuple[list[dict], list[str], list[str]]:
    """(the entries that hold, in millimetres; what was dropped, in plain words; the model's words). Never raises.
    `unsure`, when given, is told each phrase dropped only because it was not clear which parts it means (its
    index, quote, ask and sizes): the console offers those for the user to pick the parts."""
    try:
        return _check(arguments, table, notes, unsure)
    except Exception as exc:  # noqa: BLE001 - a malformed answer is the model's, never the run's
        return [], [f"the answer did not fit the schema ({type(exc).__name__}): nothing applied"], []


def _check(arguments: str, table: list[dict], notes: str,
           unsure: list[dict] | None = None) -> tuple[list[dict], list[str], list[str]]:
    try:
        raw = json.loads(arguments or "")
    except ValueError:
        return [], ["the answer was not JSON: nothing applied"], []
    if not isinstance(raw, dict) or not isinstance(raw.get("phrases") or raw.get("sizes") or [], list):
        return [], ["the answer was not a list of phrases: nothing applied"], []
    rows = {str(r["id"]): r for r in table}
    said = _norm(notes)
    out: list[dict] = []
    dropped: list[str] = []
    taken: set[str] = set()
    rest_entry: dict | None = None
    for i, e in enumerate(raw.get("phrases") or raw.get("sizes") or []):
        if not isinstance(e, dict):
            dropped.append("an entry that was not an object: dropped")
            continue
        read_as = e                                 # the reader's own reading, before NOTE-4 settles a low-sure extent
        quote = " ".join(str(e.get("quote") or "").split())[:300]
        tag = f'"{quote}"' if quote else "an entry with no quote"
        ask = str(e.get("ask") or "size")
        lo, hi = _f(e.get("min")), _f(e.get("max"))
        unit = str(e.get("unit") or "mm").strip().lower()
        conf = _f(e.get("confidence"))
        why = " ".join(str(e.get("why") or "").split())[:300]
        if not quote or _norm(quote) not in said:
            dropped.append(f"{tag}: not found word for word in your notes, so nothing was applied for it")
            continue
        if ask not in ASKS:
            dropped.append(f"{tag}: {ask!r} is not something the mesh can do with a part, so nothing was applied")
            continue
        if ask != "size":
            lo = hi = 1.0          # no numbers to check; the part ids and the sureness still are
            unit = "mm"
        elif lo is None or hi is None or lo <= 0 or hi <= 0:
            dropped.append(f"{tag}: the sizes were not positive numbers, so nothing was applied for it")
            continue
        if lo > hi:
            dropped.append(f"{tag}: the smaller size is over the larger, so nothing was applied for it")
            continue
        nums = _numbers(quote)
        if ask == "size" and not all(any(abs(v - n) <= 1e-9 * max(1.0, abs(n)) for n in nums) for v in (lo, hi)):
            dropped.append(f"{tag}: the sizes are not the numbers you wrote, so nothing was applied for it")
            continue
        if unit not in UNITS_MM:
            dropped.append(f"{tag}: the unit {unit!r} is not a length unit, so nothing was applied for it")
            continue
        absent = _absent_kind(quote, rows) if not why.startswith("picked by you") and not e.get("everything_else") \
            else ""
        if absent:
            # NOTE-23: A KIND OF PLACE THIS PART DOES NOT HAVE ("finer at the fillets" on a flat panel with holes and
            # notches) is never spread over the whole part: nothing is set, and the words wait for a click (NOTE-22)
            found = found_words(rows)
            if unsure is not None:
                unsure.append({"phrase": i, "quote": quote, "ask": ask, "none_of": absent, "noun": absent,
                               "found": found, "why": f"the words name {_plural(absent)} and the part has none",
                               **({"min_mm": _g(lo * UNITS_MM[unit]), "max_mm": _g(hi * UNITS_MM[unit])}
                                  if ask == "size" else {})})
            dropped.append(f"{tag}: this part has no {_plural(absent)}" + (f" (it has {found})" if found else "")
                           + ", so nothing was applied until you click the face you mean")
            continue
        holes = _holes_named(quote, rows)
        flanges = [] if holes else _flanges_named(quote, rows)
        tied_by_us = False
        chosen, left = "", ""
        if (holes or flanges) and (conf is None or conf < MIN_CONFIDENCE
                                   or not any(str(p) in rows for p in e.get("parts") or [])):
            tied_by_us = True
            # NOTE-6: words about the holes are tied by our own hole finding, the same every run: every area of the
            # hole kinds (holes, hole groups, bores). A reader unsure whether "the holes" meant the one bore it saw
            # left a place that exists on the part "could not be applied" (fea0184, m483 round 10). NOTE-54: words
            # that name the holes a bolt uses ("the bolt holes") take those (a flange's, the small repeated ones),
            # and words that name the flanges take the flanges - our reading, told so
            e = {**e, "parts": holes or flanges, "everything_else": False}
            conf = max(float(conf or 0.0), MIN_CONFIDENCE)
            if holes and _BOLT_WORDS.search(quote) and any(rows[p].get("bolt") for p in holes):
                from meshpipeline.cad.bolt_places import holes_words
                chosen = holes_words([rows[p] for p in holes])
                # the holes left out, named, so the user can say if they meant them too (exercise_jion, 11 Dec: only
                # the two 4.5 mm holes were taken and the five 11 mm holes were not said)
                left = holes_words([r for k, r in rows.items() if r.get("feature") and k not in holes
                                    and str(r.get("kind") or "") in HOLE_KINDS])
                why = (f"{why} - " if why else "") + f"taken as the holes a bolt would use: {chosen}"
            elif holes:
                why = (f"{why} - " if why else "") + "tied to the part's holes as our own hole finding found them"
            else:
                why = (f"{why} - " if why else "") + "tied to the part's flanges as our own finding found them"
        bodies = [str(i) for i, r in rows.items() if not r.get("feature")]
        if ((conf is None or conf < MIN_CONFIDENCE) and len(bodies) == 1
                and [str(p) for p in e.get("parts") or []] == bodies and not e.get("everything_else")):
            # NOTE-4: ON A MODEL OF ONE BODY, WHICH PART IS MEANT IS NOT IN DOUBT. A reader unsure only whether the
            # words mean all of it or a piece no area is ("the vertical leg" of an L plate that is one face: 0.45) is
            # unsure of the extent - a portion, told as the nearest there is - never "not clear which parts you
            # meant", which dropped the place from the shell (m483 round 13, 6b)
            e = {**e, "extent": "whole" if _names_whole(e, quote) else "portion"}
            conf = MIN_CONFIDENCE
        if conf is None or conf < MIN_CONFIDENCE:
            if unsure is not None:
                unsure.append({"phrase": i, "quote": quote, "ask": ask, "why": why,
                               **({"min_mm": _g(lo * UNITS_MM[unit]), "max_mm": _g(hi * UNITS_MM[unit])}
                                  if ask == "size" else {})})
            dropped.append(f"{tag}: it was not clear which parts you meant ({why or 'no reason given'}), so "
                           "nothing was applied for it")
            continue
        k = UNITS_MM[unit]
        lo_mm, hi_mm = lo * k, hi * k
        rest = bool(e.get("everything_else"))
        ids = [str(p) for p in e.get("parts") or [] if str(p)]
        unknown = [p for p in ids if p not in rows]
        if unknown:
            dropped.append(f"{tag}: {', '.join(unknown[:5])} is not a part of this model, so nothing was applied "
                           "for it")
            continue
        if not ids and not rest:
            dropped.append(f"{tag}: it named no part, so nothing was applied for it")
            continue
        one = _one_place(quote) if why != "picked by you" and not rest else ""
        if one:
            # NOTE-21: WORDS THAT NAME ONE PLACE ("this hole", "that fillet") are never spread over several. Our own
            # hole tie is narrowed by what the words say (a part, a size, big or small); one candidate left is set as
            # before, several the words do not tell apart wait for one click - nothing is applied for them
            if tied_by_us:
                ids = _told_apart(ids, rows, quote)
            n = _candidates(ids, rows)
            if n > 1:
                if unsure is not None:
                    unsure.append({"phrase": i, "quote": quote, "ask": ask, "which_one": n, "noun": one,
                                   "why": f"the words name one {one} and the part has {n} they do not tell apart",
                                   **({"min_mm": _g(lo * UNITS_MM[unit]), "max_mm": _g(hi * UNITS_MM[unit])}
                                      if ask == "size" else {})})
                dropped.append(f"{tag}: it names one {one} and there are {n} it could be, so nothing was applied "
                               "until you click the one you mean")
                continue
        entry: dict[str, Any] = {"phrase": i, "parts": [], "everything_else": rest, "ask": ask, "quote": quote, "why": why,
                 "confidence": round(float(conf), 2),
                 **({"min_mm": _g(lo_mm), "max_mm": _g(hi_mm), "unit": unit, "asked": [lo, hi]} if ask == "size" else {}),
                 # NOTE-54: the holes our reading took for "the bolt holes", said with the result
                 **({"chosen": chosen, "rule": BOLT_RULE} if chosen else {}),
                 **({"left": left} if chosen and left else {})}
        ids, whole = _by_geometry(ids, rows)
        every = [str(k) for k, r in rows.items() if not r.get("feature")]
        if (not rest and len(every) > 1 and ids and set(ids) != set(every) and all(p in every for p in ids)
                and _says_whole_model(quote, rows)):
            # NOTE-48: "use 5 mm on the whole part" / "everywhere" / "overall" names the whole model, a pick on or not:
            # the reading tied it to the picked body (Block, dev 11 Dec) while the card set the whole model - one reading
            ids, whole, why = every, True, (f"{why} - " if why else "") + "the whole model, as the words say"
            entry["why"] = why
        if any(not rows[p].get("feature") for p in ids) and not (whole or _names_whole(e, quote)):
            # the words mean a piece of a part no row is, or the reader could not say: the whole part is the nearest
            # there is (told so)
            entry["piece"] = True
        place = (_place_not_found(quote, ids, rows) if entry.get("piece") and ask != "name" and not rest
                 and not why.startswith("picked by you") and _reader_says_portion(read_as) else "")
        if place:
            # NOTE-48: A SIZE ASKED AT A PLACE NOT FOUND IS NEVER THE WHOLE MESH'S. "put 1 mm elements on the threads" on
            # a part with no threads found was tied to the part as "the nearest there is", and the run, the cost and the
            # chat took 1 mm for the whole part while the card set nothing (dev, 11 Dec): nothing is set, and the words
            # wait for a click, as for a kind of place the part does not have (NOTE-23)
            found = found_words(rows)
            if unsure is not None:
                one = _singular(place)                     # the reply says it plural (plan_talk.plural)
                unsure.append({"phrase": i, "quote": quote, "ask": ask, "none_of": one, "noun": one,
                               "found": found, "why": f"no {place} were found on the model by that name",
                               "rule": RULE_PLACE_NOT_WHOLE,
                               **({"min_mm": _g(lo_mm), "max_mm": _g(hi_mm)} if ask == "size" else {})})
            dropped.append(f"{tag}: no {place} were found on the model, so nothing was applied until you click the "
                           "faces you mean")
            continue
        if ask != "size":
            entry["parts"] = ids
            if entry["parts"] or rest:
                out.append(entry)
            continue
        for p in ids:
            d = _f((rows[p] or {}).get("diag_mm"))
            if p in taken:
                dropped.append(f"{tag}: {p} was already sized by an earlier phrase; that one stands")
                continue
            if d and hi_mm > d:
                dropped.append(f"{tag}: {_mm(hi_mm)} is coarser than {p} itself ({_mm(d)} across), so it was not "
                               f"applied to {p}")
                continue
            if d and lo_mm < d / PART_FINEST:
                dropped.append(f"{tag}: {_mm(lo_mm)} is far finer than any mesh of {p} ({_mm(d)} across) could "
                               f"hold, so it was not applied to {p}")
                continue
            entry["parts"].append(p)
            taken.add(p)
        if rest:
            if rest_entry is not None:
                dropped.append(f"{tag}: \"everything else\" was already sized by an earlier phrase; that one stands")
                entry["everything_else"] = False
            else:
                rest_entry = entry
        if entry["parts"] or entry["everything_else"]:
            out.append(entry)
    if rest_entry is not None:
        # "everything else": every part no other phrase sized, each checked against its own size
        for p, row in rows.items():
            # "everything else" is the rest of the PARTS: an area inside a part (NOTE-6) is sized only when named
            if p in taken or row.get("feature"):
                continue
            d = _f(row.get("diag_mm"))
            if d and (rest_entry["max_mm"] > d or rest_entry["min_mm"] < d / PART_FINEST):
                dropped.append(f"\"{rest_entry.get('quote')}\": not applied to {p} ({_mm(d)} across) - "
                               + ("coarser than the part itself" if rest_entry["max_mm"] > d else "far too fine for it"))
                continue
            rest_entry.setdefault("rest_parts", []).append(p)
            taken.add(p)
    words = [" ".join(str(w).split())[:300] for w in raw.get("words") or [] if str(w).strip()][:3]
    return out, dropped, words


def _mm(v: float) -> str:
    return f"{float(v):.3g} mm"


#: NOTE-6: the areas our own code finds as holes (cad/part_features), and the words the user's quote names them by
HOLE_KINDS = ("hole", "hole group", "bore")
_HOLE_WORDS = BP.HOLE_WORDS


#: NOTE-54: words that name the holes a bolt uses, and words that name flanges (cad/bolt_places)
BOLT_RULE = "NOTE-54"
_BOLT_WORDS = BP.BOLT_WORDS
_FLANGE_WORDS = BP.FLANGE_WORDS


def _holes_named(quote: str, rows: Mapping[str, Mapping]) -> list[str]:
    """The ids of every hole area of the table when the user's words name holes ("on the holes", "around the bolt
    holes") - our hole finding's, not a reading's guess; [] when the words name none or the part has none. NOTE-54:
    words that name the holes a bolt uses ("the bolt holes", "the mounting holes", "the bolt circle") take the holes
    a bolt would use (cad/bolt_places: a flange's through holes, else the small repeated ones), the natural reading
    when the part does not mark them - every hole only when it has none of those."""
    q = str(quote or "")
    if not (_HOLE_WORDS.search(q) or _BOLT_WORDS.search(q)):
        return []
    every = [str(i) for i, r in rows.items() if r.get("feature") and str(r.get("kind") or "") in HOLE_KINDS]
    if _BOLT_WORDS.search(q):
        bolts = [i for i in every if rows[i].get("bolt")]
        return bolts or every
    return every


def _flanges_named(quote: str, rows: Mapping[str, Mapping]) -> list[str]:
    """NOTE-54: the ids of the flange areas when the words name flanges ("2 mm on the flanges", "the mounting
    flange"); [] when they name none or the part has none (then NOTE-23 / a click, as before)."""
    if not _FLANGE_WORDS.search(str(quote or "")):
        return []
    return [str(i) for i, r in rows.items() if r.get("feature") and str(r.get("kind") or "") == "flange"]


#: NOTE-21: words that name ONE place are never spread over several (rulebook 88)
ONE_PLACE_RULE = "NOTE-21"
#: the places of a part people name one at a time (cad/part_features' areas and their everyday names)
#: (a feature's own name first: "the round hole" names a hole; the shape words only when no feature is named)
_PLACE_NOUNS = (("hole", "bore", "fillet", "notch", "slot", "groove", "boss", "rib", "flange", "pocket", "chamfer",
                 "cutout", "opening", "lip", "tab"), ("round", "corner", "edge", "face", "wall"))
_ONE_LEAD = r"\b(?:this|that|the|a|an|one|single)\s+(?:[\w.]+\s+){0,3}?"


def _plural(noun: str) -> str:
    return noun + ("es" if noun.endswith(("ch", "sh", "s", "x")) else "s")


#: NOTE-23: a kind of place the part does not have is never spread over the whole part (rulebook 92)
NONE_HERE_RULE = "NOTE-23"
#: NOTE-6's kinds of place as the user names them, singular or plural, and the area kinds (cad/part_features) that
#: are one: (noun, words, kinds). A flange or a rib is a thin wall or a large flat face; a bend a rounded edge, a thin
#: wall or a flat face (a bent sheet's legs) - any of them on the part and the words are read as before
_KIND_WORDS = (
    ("hole", r"holes?", HOLE_KINDS), ("bore", r"bores?", HOLE_KINDS), ("notch", r"notch(?:es)?", ("notch",)),
    ("fillet", r"fillets?", ("fillets",)), ("boss", r"boss(?:es)?", ("bosses",)), ("shaft", r"shafts?", ("bosses",)),
    ("thin wall", r"thin[\s-]*walls?", ("thin wall",)),
    ("flange", r"flanges?", ("flange", "thin wall", "flat face")),
    ("rib", r"ribs?", ("thin wall", "flat face")), ("bend", r"bends?", ("fillets", "thin wall", "flat face")))
#: what was found, as the reply names it: (area kinds, noun)
_FOUND = ((("hole", "hole group"), "hole"), (("bore",), "bore"), (("notch",), "notch"), (("fillets",), "fillet"),
          (("bosses",), "boss"), (("flange",), "flange"))


#: NOTE-48: a size asked at a place the model's own rows do not have is never the whole mesh's
RULE_PLACE_NOT_WHOLE = "NOTE-48"
#: words that put an ask at a place ("on the threads", "around the weld"), and the words that are the whole, never a place
_PLACE_AT = re.compile(r"\b(?:on|at|around|near|along|across|in|over|to)\s+(?:the\s+|all\s+(?:the\s+)?|each\s+|every\s+|"
                       r"its\s+|both\s+)?([a-z][a-z-]*(?:\s+[a-z][a-z-]*){0,2})", re.I)
_WHOLE_WORDS = re.compile(r"\b(?:whole|entire|overall|everywhere|global(?:ly)?|all\s+over|everything)\b", re.I)
_NOT_A_PLACE = {"part", "parts", "model", "mesh", "assembly", "thing", "things", "everything", "whole", "entire", "body",
                "bodies", "solid", "component", "geometry", "it", "all", "everywhere", "overall", "least", "most",
                "general", "total", "this", "that", "these", "those", "me", "you", "us", "elements", "element", "size",
                "mm", "default", "place", "places", "spot", "here", "there", "average", "order", "about", "around"}
#: NOTE-4 beside NOTE-48: words that name a piece of the part's own shape ("the vertical leg", "the base plate", "the
#: left end") - told as the nearest there is, the whole part (m483 round 13) - never a kind of place not found
_REGION_WORDS = {"leg", "legs", "plate", "plates", "base", "end", "ends", "side", "sides", "half", "top", "bottom", "tip",
                 "face", "faces", "edge", "edges", "corner", "corners", "region", "area", "section", "portion", "wall",
                 "walls", "web", "arm", "arms", "tab", "lip", "rim", "front", "back", "left", "right", "upper", "lower",
                 "middle", "centre", "center", "root", "outer", "inner", "surface", "surfaces", "body", "shell", "skin"}
_PLACE_STOP = {"of", "and", "with", "for", "please", "pls", "too", "only", "then", "so", "but", "if"}


#: NOTE-48: words that name the whole model ("the whole part", "everywhere", "overall") - never "this whole part" (the
#: body picked) and never "everything else" (the rest, read as everything_else)
_THIS_WHOLE = re.compile(r"\bth(?:is|at|ese|ose)\s+(?:whole|entire)\b", re.I)
_REST_WORDS = re.compile(r"\b(?:else|rest|other|others|remaining)\b", re.I)


def _says_whole_model(quote: str, rows: Mapping[str, Mapping]) -> bool:
    """NOTE-48: whether the words size the whole model, not a body: a whole word, no part's own name, not "this whole
    part", not the rest."""
    q = str(quote or "")
    if not _WHOLE_WORDS.search(q) or _THIS_WHOLE.search(q) or _REST_WORDS.search(q):
        return False
    plain = " " + " ".join(re.sub(r"[^a-z0-9]+", " ", q.lower()).split()) + " "
    for r in rows.values():
        n = " ".join(re.sub(r"[^a-z0-9]+", " ", str(r.get("name") or "").lower().replace("_", " ")).split())
        if not r.get("feature") and len(n) >= 3 and f" {n} " in plain:
            return False
    return True


def _singular(noun: str) -> str:
    """"threads" -> "thread", "notches" -> "notch", "boss" -> "boss"."""
    if re.search(r"(?:ch|sh|ss|x)es$", noun):
        return noun[:-2]
    return noun[:-1] if noun.endswith("s") and not noun.endswith("ss") else noun


def _place_not_found(quote: str, ids: Sequence[str], rows: Mapping[str, Mapping]) -> str:
    """NOTE-48: the place the words put an ask at ("threads" in "1 mm elements on the threads") when the reading could
    only tie them to every part of the model as a whole - "" when the words say the whole, name a part, or the tie
    leaves some part of the model out (a piece of one body of several stands as that body, told)."""
    parts = {str(k) for k, r in rows.items() if not r.get("feature")}
    if not ids or set(map(str, ids)) != parts or _WHOLE_WORDS.search(str(quote or "")):
        return ""
    names = {" ".join(re.sub(r"[^a-z0-9]+", " ", str(r.get("name") or "").lower()).split())
             for k, r in rows.items() if not r.get("feature")} - {""}
    for m in _PLACE_AT.finditer(str(quote or "")):
        w: list[str] = []
        for t in m.group(1).lower().split():
            if t in _PLACE_STOP:
                break
            w.append(t)
        if any(t in _REGION_WORDS for t in w):
            continue                # a piece of the part's own shape: the whole part is the nearest there is (NOTE-4)
        if w and w[0] not in _NOT_A_PLACE and w[-1] not in _NOT_A_PLACE and " ".join(w) not in names:
            return " ".join(w)
    return ""


def _absent_kind(quote: str, rows: Mapping[str, Mapping]) -> str:
    """NOTE-23: the kind of place the words name when this part has none of it ("fillet" for "finer at the fillets" on
    a panel with only holes and notches); "" when the words name no kind, or one the part has, or when it cannot be
    told: a model of more than one body (a part's own name may be the word, NOTE-4), faces not measured (the flow
    route's staged STL has no CAD faces), the area list cut at its most, or a plate's thin walls (the plate itself)."""
    named = [(noun, kinds) for noun, words, kinds in _KIND_WORDS if re.search(rf"\b{words}\b", str(quote or ""), re.I)]
    bodies = [r for r in rows.values() if not r.get("feature")]
    if not named or len(bodies) != 1 or not int(bodies[0].get("faces") or 0):
        return ""
    from meshpipeline.cad.part_features import MAX_FEATURES
    have = {str(r.get("kind") or "") for r in rows.values() if r.get("feature")}
    if sum(1 for r in rows.values() if r.get("feature")) >= MAX_FEATURES:
        return ""
    body = bodies[0]
    name = str(body.get("name") or "")
    sizes = [float(s) for s in body.get("size_mm") or () if _f(s)]
    plate = bool(sizes) and float(_f(body.get("typical_wall_mm")) or 0.0) >= 0.5 * min(sizes)
    for noun, kinds in named:
        if have & set(kinds) or re.search(rf"\b{noun}", name, re.I) or (noun == "thin wall" and plate):
            return ""
    return named[0][0]


def found_words(rows: Mapping[str, Mapping]) -> str:
    """NOTE-23: the places the part does have, as the reply names them ("10 holes and 4 notches"); "" for none."""
    out = []
    for kinds, noun in _FOUND:
        n = sum(int(c) if isinstance((c := r.get("count")), (int, float)) and c >= 1 else 1
                for r in rows.values() if r.get("feature") and str(r.get("kind") or "") in kinds)
        if n:
            out.append(f"{n} {noun if n == 1 else _plural(noun)}")
    if len(out) < 2:
        return "".join(out)
    return ", ".join(out[:-1]) + f" and {out[-1]}"


#: the area kinds whose count is how many of them there are (a thin-wall area's count is its faces)
_COUNTED_KINDS = ("hole", "hole group", "bore", "notch", "fillets", "bosses")
_BIG = re.compile(r"\b(?:big|bigger|biggest|large|larger|largest|main|wide|widest)\b", re.I)
_SMALL = re.compile(r"\b(?:small|smaller|smallest|little|tiny|narrow|narrowest)\b", re.I)


def _one_place(quote: str) -> str:
    """NOTE-21: the noun when the words name ONE place ("this hole", "that fillet", "the notch here", "the 22 mm
    hole"); "" when they name none or several ("the holes", "all holes", "every fillet", "each hole")."""
    q = str(quote or "")
    for nouns in _PLACE_NOUNS:
        m = re.search(_ONE_LEAD + r"(" + "|".join(nouns) + r")\b", q, re.I)
        if m:
            noun = m.group(1).casefold()
            many = re.search(rf"\b{_plural(noun)}\b", q, re.I) or re.search(
                rf"\b(?:all|every|each|both|any)\s+(?:[\w.]+\s+){{0,3}}?{noun}\b", q, re.I)
            return "" if many else noun
    return ""


def _candidates(ids: list[str], rows: Mapping[str, Mapping]) -> int:
    """How many places the ids are: a hole group or a fillet group counts its members; any other row is one."""
    n = 0
    for p in ids:
        r = rows.get(p) or {}
        c = r.get("count") if r.get("feature") and str(r.get("kind") or "") in _COUNTED_KINDS else 1
        n += int(c) if isinstance(c, (int, float)) and c >= 1 else 1
    return n


def _told_apart(ids: list[str], rows: Mapping[str, Mapping], quote: str) -> list[str]:
    """NOTE-21: the candidates the words tell apart: those in the part the words name ("in part 2"), those whose own
    size is a number in the words ("the 22 mm hole"), the biggest or the smallest when the words say so. The ids as
    they were when the words say none of these."""
    q = str(quote or "")
    cands = list(ids)
    part = re.search(r"\bpart\s*(\d+)\b", q, re.I)
    if part:
        cands = [p for p in cands if str((rows.get(p) or {}).get("in_part") or "").rsplit("_", 1)[-1] == part.group(1)]
    nums = set(_numbers(q))
    if nums:
        sized = [p for p in cands if nums & set(_numbers(str((rows.get(p) or {}).get("name") or "")))]
        cands = sized or cands
    if len(cands) > 1 and (_BIG.search(q) or _SMALL.search(q)):
        size = {p: float((rows.get(p) or {}).get("diag_mm") or 0.0) for p in cands}
        pick = max(size.values()) if _BIG.search(q) else min(size.values())
        ends = [p for p in cands if size[p] == pick]
        cands = ends if len(ends) == 1 else cands
    return cands


def _by_geometry(ids: list[str], rows: Mapping[str, Mapping]) -> tuple[list[str], bool]:
    """NOTE-4, GEOMETRY FIRST: (the ids the words name, whether the geometry says they name whole parts). An area the
    words resolve to that is the whole of its part (cad/part_features: every other face is an opening or an edge) IS
    that part - its row is judged on the whole part's mesh and can be met; the ids are then the parts. Anything else
    stands as the reader tied it, and the geometry says nothing (False)."""
    if ids and all(rows[p].get("feature") and rows[p].get("whole_part") for p in ids):
        parts = list(dict.fromkeys(str(rows[p].get("in_part") or "") for p in ids))
        if all(p in rows and not rows[p].get("feature") for p in parts):
            return parts, True
    return ids, False


def _names_whole(e: Mapping, quote: str) -> bool:
    """NOTE-4, WHERE THE GEOMETRY CANNOT TELL (the words were tied to a part, and a part's id is both the part and
    every piece of it): the reader's `extent` - "whole" only with its extent_words found in the quote; "portion",
    "unsure", missing or words not the user's are a portion, told as the nearest there is. (A saved reading of the
    tool before `extent`: its `piece` flag.)"""
    extent = str(e.get("extent") or "").strip().lower()
    if not extent and isinstance(e.get("piece"), bool):
        return e["piece"] is False
    words = squash(str(e.get("extent_words") or ""))
    return extent == "whole" and bool(words) and words in squash(quote)


def _reader_says_portion(e: Mapping) -> bool:
    """NOTE-48 beside NOTE-4: whether the reader itself read the words as a portion of the part it tied them to
    ("portion", or a saved reading's `piece`). Only then can the place be "not found": a reading "whole", "unsure" or
    none tied the words to the part as the part ("3 mm elements on the mount" of a one-body model), kept as a portion
    of that part, told as the nearest there is."""
    extent = str(e.get("extent") or "").strip().lower()
    if extent:
        return extent == "portion"
    return e.get("piece") is True


def per_part(entries: list[dict], faces_of: Mapping[str, list[str]] | None = None) -> dict[str, dict]:
    """Part id (or area id, NOTE-6) -> {"min_m", "max_m", "quote"} from the checked entries (metres, the plan's
    unit); an area also carries its "faces" (`faces_of`), where its size holds."""
    out: dict[str, dict] = {}
    faces_of = faces_of or {}
    for e in entries:
        if e.get("ask", "size") != "size":
            continue
        for p in [*e.get("parts", []), *e.get("rest_parts", [])]:
            out.setdefault(p, {"min_m": float(e["min_mm"]) * 1e-3, "max_m": float(e["max_mm"]) * 1e-3,
                               "quote": e.get("quote") or "", "rest": p in e.get("rest_parts", []),
                               **({"faces": list(faces_of[p])} if p in faces_of else {})})
    return out


# #
# asking
# #

UNREAD_WORDS = ("If your notes asked for something on particular parts, it was not applied this run: the AI step "
                "that ties your words to the parts did not answer, so those parts are meshed by the rules.")


def section(status: str, *, entries=None, dropped=None, words=None, table=None, pictures=None, note: str = "",
            key: str = "", source: str = "", phrases=None, unsure=None) -> dict:
    """`phrases`: the model's own answer (kept so a part the user picks on the stage is checked by the same rules);
    `unsure`: the phrases dropped only because it was not clear which parts they mean."""
    return {"status": status, "rule": RULE, "entries": list(entries or []), "dropped": list(dropped or []),
            "words": list(words or []), "parts": list(table or []), "pictures": [str(p) for p in pictures or []],
            "note": note, "key": key, "source": source, "phrases": list(phrases or []), "unsure": list(unsure or [])}


def _phrases_of(arguments: str) -> list[dict]:
    try:
        raw = json.loads(arguments or "")
    except ValueError:
        return []
    got = raw.get("phrases") if isinstance(raw, dict) else None
    return [e for e in got if isinstance(e, dict)] if isinstance(got, list) else []


def picked(ps: Mapping, picks: Mapping[str, list[str]], table: list[dict], notes: str) -> dict:
    """The reading `ps` with the parts the user picked on the stage (`picks`: phrase index -> part ids), checked
    again by the same rules: a picked phrase is the user's own (sure), its quote and numbers still the notes', its
    sizes still sane for each part. A pick of no parts drops the phrase. Pure; never raises."""
    phrases = [dict(e) for e in ps.get("phrases") or []]
    if not phrases or not picks:
        return dict(ps)
    for k, ids in picks.items():
        try:
            i = int(k)
        except (TypeError, ValueError):
            continue
        if 0 <= i < len(phrases):
            # no parts picked: the phrase is back to "which parts?" (unsure), never lost
            phrases[i].update(parts=[str(p) for p in ids or []], everything_else=False,
                              confidence=1.0 if ids else 0.0, why="picked by you" if ids else "no part picked")
    args = json.dumps({"phrases": phrases, "words": ps.get("words") or []})
    unsure: list[dict] = []
    entries, dropped, words = check(args, table, notes, unsure)
    out = dict(ps)
    out.update(entries=entries, dropped=dropped, words=words, phrases=phrases, unsure=unsure, picked=True)
    return out


def from_stored(stored: Mapping | None, table: list[dict]) -> dict | None:
    """A reading made before approval (the stage's checklist, maybe corrected by the user), for this run's own parts
    table: every entry kept only on the parts this run has; None when nothing usable was stored."""
    if not stored or stored.get("status") != "used":
        return None
    # a part is the same part only when its id is, and its name too where both readings have one (the check and the
    # run may number the parts of a file in their own order)
    then = {str(r.get("id")): str(r.get("name") or "") for r in stored.get("parts") or []}
    ids = {str(r["id"]) for r in table
           if not (then.get(str(r["id"])) and r.get("name") and then[str(r["id"])] != str(r["name"]))}
    entries = []
    gone: list[str] = []
    for e in stored.get("entries") or []:
        e = dict(e)
        for f in ("parts", "rest_parts"):
            kept = [p for p in e.get(f) or [] if p in ids]
            gone.extend(p for p in e.get(f) or [] if p not in ids)
            if f in e:
                e[f] = kept
        if e.get("parts") or e.get("rest_parts") or (e.get("everything_else") and e.get("ask") != "size"):
            entries.append(e)
    if stored.get("entries") and not entries:
        return None                 # nothing of it is on the parts this run has: the route reads the notes itself
    dropped = list(stored.get("dropped") or [])
    if gone:
        dropped.append(f"{', '.join(sorted(set(gone))[:5])} is not a part of the model as meshed, so nothing was "
                       "applied there")
    return section("used", entries=entries, dropped=dropped, words=stored.get("words") or [], table=table,
                   pictures=[], key=str(stored.get("key") or ""), source="checked before approval",
                   phrases=stored.get("phrases") or [], unsure=stored.get("unsure") or [])


# #
# NOTE-17: the faces the user picked on the model, as areas of their own
# #
PICK = "Pick_"
_PICK_ASK = {"size": "size", "finer": "refine", "coarser": "coarsen"}
GONE_WORDS = "is no longer on the model as meshed, so nothing was applied there (no other face was guessed)"


def _unit_of(mm: float, quote: str) -> tuple[float, str]:
    """(the number the user wrote, its unit) for a size the requirements hold in millimetres: the unit whose number
    is in their words ("0.1 in" is 2.54 mm), else millimetres."""
    nums = _numbers(quote)
    for unit, k in UNITS_MM.items():
        v = float(mm) / k
        if any(abs(v - n) <= 1e-6 * max(1.0, abs(n)) for n in nums):
            return v, unit
    return float(mm), "mm"


#: a CAD face's own id, which no screen shows the user: "Face_9", "Face 9", "Part_2_Face_3", "Region 4"
_FACE_ID = re.compile(r"^(?:part[ _]?\d+[ _])?(?:face|region)[ _]?\d+$", re.I)


def face_said(label: str) -> str:
    """A picked face in the words the face picker gives the user: its label ("Face 9 · flat 143 × 112 mm") said
    plainly, "the flat face, 143 × 112 mm" (cad/face_map.plain_label); a label that is only the face's id ("Face_9")
    is no name the user knows: ''."""
    from meshpipeline.cad.face_map import plain_label
    s = " ".join(str(label or "").split())
    if not s or _FACE_ID.match(s):
        return ""
    said = plain_label(s)
    if said != s:
        return said
    head, sep, _rest = s.partition(" · ")
    return "" if sep and _FACE_ID.match(head) else s


def _about_pick(line: str, applied: list[tuple[str, list[str]]]) -> bool:
    """Whether one of the reader's lines speaks of a pick that was applied: it quotes the pick's words or names one of
    the picked faces by its id ("Face_2", "Face 2") - a line the pick's own line replaces (NOTE-17)."""
    n = _norm(line)
    for q, ids in applied:
        if q and q in n:
            return True
        for f in ids:
            hit = re.search(r"face_(\d+)$", _norm(f))
            if hit and re.search(rf"(?<![a-z])face[\s_]*{hit.group(1)}(?!\d)", n):
                return True
    return False


def with_picks(ps: Mapping | None, req: Mapping | None, surface) -> dict:
    """NOTE-17: the reading `ps` with each size typed with faces picked on the model (engines/mesh_requirements
    .bind_picks: a `local` entry with `faces` and their `sigs`) as an area of its own, `Pick_n` (`feature`, its
    faces in `features`, `in_part`), and an entry tied to it with the user's quote and numbers, checked by the same
    rules as any other (`check`: quote in the words, numbers in the quote, size sane for the area). Each picked face
    is kept only when it is still the face picked on THIS run's own surface (cad/face_map.same_face: its area and
    centre); one that is not is told, never guessed. The user's pick wins over the reader on the same words: an entry
    the reader tied to a whole part for those words is dropped (a size typed with a pick is never the part's).
    Pure; never raises; `ps` unchanged when nothing was picked."""
    picks, seen = [], set()
    for e in (req or {}).get("local") or []:
        if not (isinstance(e, Mapping) and e.get("faces")):
            continue
        # NOTE-43: one area per pick - the same faces at the same size read twice are one ask (F13, 11 Dec)
        key = (tuple(sorted(str(f) for f in e["faces"])), str(e.get("what") or "size"), e.get("mm"), bool(e.get("mark")))
        if key in seen and not e.get("mark"):
            continue
        seen.add(key)
        picks.append(e)
    if not picks:
        return dict(ps) if ps is not None else section("none")
    try:
        from meshpipeline.cad import face_map as FM
        fm = FM.from_surface(surface, scale_to_m=1.0)
    except Exception as exc:  # noqa: BLE001 - no surface to re-check against: every pick told, none guessed
        logger.warning("part words: picked faces not re-checked (%s)", type(exc).__name__)
        fm = None
    ps = dict(ps or {})
    used = ps.get("status") == "used"
    entries = [dict(e) for e in ps.get("entries") or []] if used else []
    table = [dict(r) for r in ps.get("parts") or []] if used else []
    features = dict(ps.get("features") or {})
    dropped = list(ps.get("dropped") or []) if used else []
    said = list(ps.get("words") or []) if used else ([str(ps.get("note"))] if ps.get("note") and
                                                     ps.get("status") not in (None, "none") else [])
    quotes = {_norm(str(e.get("quote") or "")) for e in picks}
    # the pick wins on its own words: the reader's entry for the same words sized a whole part
    entries = [e for e in entries if not any(q and (q in _norm(str(e.get("quote") or "")) or
                                                    _norm(str(e.get("quote") or "")) in q) for q in quotes)]
    # NOTE-17: the reader's own lines (what it set aside, its free words) stay apart until the picks are placed - a
    # pick that is applied is the one source of truth for its words, and the reader's line on the same words is never
    # told beside it (dev, 10 Dec: "Not applied: ... (The selected Face_2 ... but the table ...)" next to the pick held)
    reader_dropped, dropped = dropped, []
    applied: list[tuple[str, list[str]]] = []
    for n, e in enumerate(picks, 1):
        pid = f"{PICK}{n}"
        ids = [str(f) for f in e.get("faces") or []]
        sigs = list(e.get("sigs") or [])
        labels = list(e.get("labels") or [])
        quote = " ".join(str(e.get("quote") or "").split())[:300]
        kept: list[str] = []
        gone: list[str] = []
        for i, f in enumerate(ids):
            sig = sigs[i] if i < len(sigs) and isinstance(sigs[i], Mapping) else None
            ok = fm is not None and sig is not None and FM.same_face(fm, f, dict(sig))
            (kept if ok else gone).append(f)
        for f in gone:
            label = labels[ids.index(f)] if ids.index(f) < len(labels) and labels[ids.index(f)] else ""
            # (its own name: `said` is the reader's sentences - reused here it put the face's name in their place)
            gone_said = face_said(label)
            dropped.append(f'"{quote}": {gone_said or "the face you picked"} {GONE_WORDS}')
        if not kept or fm is None:
            continue
        import numpy as np
        sel = np.isin(fm.label, [fm.names.index(f) for f in kept])
        pts = fm.xyz[np.unique(fm.tris[sel])].astype(float) * 1000.0
        diag = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) if len(pts) else 0.0
        # each face as the face picker names it to the user ("the flat face, 143 × 112 mm"), never its own id
        # ("Face 9 · flat 143 × 112 mm" reached the chat, 10 Dec); a face known only by its id is not named
        shown = [s for s in (face_said(labels[ids.index(f)] if ids.index(f) < len(labels) else "") for f in kept) if s]
        listed = f" ({'; '.join(shown[:3])}{'; ...' if len(shown) > 3 else ''})" if shown else ""
        where = ((shown[0] if shown else "the face you picked") if len(kept) == 1 else
                 f"the {len(kept)} faces you picked{listed}")
        if e.get("marked") or e.get("spot_m"):
            # VER-18: a spot marked on the delivered mesh for a second look; VER-mark13: a spot marked by a click on a
            # finished mesh - the spot, on the face it lies on
            where = "the spot you marked" + (f" on {' and '.join(shown[:2])}" if shown else "")
        row = {"id": pid, "feature": True, "kind": "picked", "name": where, "in_part": _part_of(kept[0]),
               "faces": len(kept), **({"diag_mm": _g(diag)} if diag > 0 else {})}
        ask = _PICK_ASK.get(str(e.get("what") or "size"), "size")
        phrase: dict[str, Any] = {"quote": quote, "ask": ask, "parts": [pid], "everything_else": False,
                                  "confidence": 1.0, "why": "picked by you on the model"}
        if ask == "size":
            if e.get("mm") is None:
                dropped.append(f'"{quote}": no size was read from it, so nothing was applied there')
                continue
            v, unit = _unit_of(float(e["mm"]), quote)
            phrase.update(min=v, max=v, unit=unit)
        got, why_not, _w = check(json.dumps({"phrases": [phrase]}), [row], quote)
        dropped.extend(d.replace(pid, where) for d in why_not)
        for g in got:
            g.update(phrase=None, rule="NOTE-17", picked=kept,
                     # VER-mark13: a spot marked by a click - sized in its ball, not on the whole face
                     **({"spot_m": [float(x) for x in e["spot_m"]]} if e.get("spot_m") else {}),
                     **({"spot_along": True} if e.get("spot_m") and e.get("spot_along") else {}),     # VER-mark35
                     # VER-9: asked on a delivered mesh - "finer" is against the size that run had here
                     **({"change_of": str(e["change_of"])} if e.get("change_of") else {}),
                     # VER-18: the mark it answers, and what the second look found there
                     **({"marked": int(e["marked"]), "finding": str(e.get("finding") or ""),
                         "marked_where": "; ".join(shown[:2])} if e.get("marked") else {}))
            entries.append(g)
            table.append(row)
            features[pid] = kept
        if got:
            applied.append((_norm(quote), ids))
    if applied:
        dropped = [d for d in reader_dropped if not _about_pick(d, applied)] + dropped
        # the reader's own free sentences were written before the pick was placed (it reads "here" as a face of its
        # own choosing, or says it could not tie the face to an area of its table): each entry's line says what was
        # read, so with a pick applied they are never told beside it (c1, 10 Dec)
        said = []
    else:
        dropped = reader_dropped + dropped
    # a phrase that waited for a click (NOTE-21) is placed by the pick on its words (NOTE-22): no longer unplaced
    unsure = [u for u in (ps.get("unsure") or [] if used else [])
              if not (isinstance(u, Mapping) and _norm(str(u.get("quote") or "")) in quotes)]
    out = section("used", entries=entries, dropped=dropped, words=said, table=table,
                  pictures=ps.get("pictures") or [], note=str(ps.get("note") or ""), key=str(ps.get("key") or ""),
                  source=str(ps.get("source") or "picked on the model"), phrases=ps.get("phrases") or [],
                  unsure=unsure)
    out["features"] = features
    return out


def _key(messages: list[dict], tool: dict) -> str:
    import hashlib
    return hashlib.sha256(json.dumps({"m": messages, "t": tool}, sort_keys=True).encode()).hexdigest()[:16]


def _args_of(rr) -> str | None:
    for c in getattr(rr, "tool_calls", ()) or ():
        if getattr(c, "name", "") == TOOL:
            return str(getattr(c, "arguments", "") or "")
    return None


def draw(ws: Path, surface, table: list[dict]) -> list[Path]:
    """The pictures for the model (and kept for the console): [] when they cannot be drawn."""
    try:
        from meshpipeline.render.part_pictures import render_parts
        return render_parts(surface, [r["id"] for r in table], Path(ws) / PICTURES_DIR)
    except Exception as exc:  # noqa: BLE001 - fewer pictures, never a failed run
        logger.warning("part words: the pictures were not drawn (%s)", exc)
        return []


def table_of(record: Mapping, surface) -> tuple[list[dict], dict[str, list[str]], Any]:
    """The rows the words are tied to - the parts (part_table) and, where the record names its faces, the areas
    inside them (NOTE-6, cad/part_features: holes, fillets, bosses, thin walls, large flat faces) - their faces, and
    the surface the pictures are drawn on (each area its own colour; on one part, the rest of it grey)."""
    table = part_table(record, surface)
    faces_of: dict[str, list[str]] = {}
    shown = surface
    try:
        from meshpipeline.cad import part_features as PF
        feats, faces_of = PF.features(record, surface)
        if feats:
            table = [*table, *feats]
            shown = PF.labelled(surface, faces_of, parts=True)
    except Exception as exc:  # noqa: BLE001 - the parts alone
        logger.warning("part words: the areas inside the parts were not read (%s)", type(exc).__name__)
    return table, faces_of, shown


def _as_run(kept: dict | None, faces_of: Mapping) -> dict | None:
    """A reading kept on this run's parts (from_stored) with the faces of each area inside them, as decide hands it
    to the plan: an area's entry ("finer at the holes") sizes those faces only with them."""
    if kept is not None:
        kept["features"] = dict(faces_of)
    return kept


def as_run(stored: Mapping | None, record: Mapping, surface) -> dict | None:
    """THE READING MADE BEFORE APPROVAL AS THE RUN TAKES IT (decide, without asking anything): its entries kept on the
    parts this part has, with the faces of each area. The plan step's cost (application/plan_cost, NOTE-26) plans with
    it, so an area asked finer or sized is costed on its faces (the checklist's own reading keeps no faces: the C5
    knuckle's "finer in/around the holes" was costed as a part named Feature_n that does not exist, and changed
    nothing). None when nothing of it is usable."""
    table, faces_of, _shown = table_of(record, surface)
    return _as_run(from_stored(stored, table), faces_of) if table else None


async def decide(ws: Path, record: Mapping, surface, state: Mapping, *, consumer: str, purpose: str = "",
                 job_id: str = "", run=None, enabled: bool = True, wait_s: float = TIMEOUT_S) -> dict:
    """NOTE-4's section for this run: "none" (no words to read, or the AI off), "used" (the checked entries,
    maybe none), or why nothing was applied ("failed", "invalid", "no_time"). `record`: the measurement record
    (its face rows and assembly, when the route has them; {} reads the surface alone). `consumer`: the route's
    user-notes consumer. Never raises (but a fenced worker's stale publish)."""
    if not enabled or not wanted(state):
        return section("none")
    table, faces_of, shown = table_of(record, surface)
    if not table:
        return section("none", note="no parts could be measured")
    # THE READING MADE BEFORE APPROVAL (the stage's checklist, as the user left it) is the one used: the user saw
    # it and approved it. The model is asked again only when there is none.
    stored = _as_run(from_stored((state or {}).get("part_matches"), table), faces_of)
    if stored is not None:
        return stored
    pictures = await asyncio.to_thread(draw, ws, shown, table)
    got = await ask(ws, table, pictures, state, consumer=consumer, purpose=purpose, job_id=job_id, run=run,
                    wait_s=wait_s)
    got["features"] = dict(faces_of)
    return with_change_of(got, state)


#: VER-9 for typed words: "finer there" written on a delivered mesh is against what that mesh had there
CHANGE_RULE = "NOTE-54"


def with_change_of(got: dict, state: Mapping | None) -> dict:
    """NOTE-54: each area asked finer or coarser in words sent back on a delivered mesh (a note carrying that run's
    `change_of`, application/change_request) is asked against that mesh, as a marked spot is (VER-9): "make it finer
    around the bolt holes, about half the size there" is half the size those holes had in the delivered mesh
    (engines/fea_part_sizes measures it), never half the size round them. In place; returns `got`."""
    try:
        notes = [n for n in (state or {}).get("user_notes") or () if isinstance(n, Mapping) and n.get("change_of")]
        if not notes or got.get("status") != "used":
            return got
        feats = set(got.get("features") or {})
        for e in got.get("entries") or []:
            if e.get("change_of") or str(e.get("ask") or "") not in ("refine", "coarsen"):
                continue
            if not any(p in feats for p in e.get("parts") or []):
                continue                        # (a whole part asked finer keeps its own rule, PLAN-fea-36)
            note = next((n for n in reversed(notes) if quoted_in(str(e.get("quote") or ""), str(n.get("text") or ""))),
                        None)
            if note is not None:
                e["change_of"] = str(note["change_of"])
    except Exception:  # noqa: BLE001 - the reading as it was
        logger.warning("part words: a change's areas were not tied to the delivered mesh", exc_info=True)
    return got


async def ask(ws: Path | None, table: list[dict], pictures: list[Path], state: Mapping, *, consumer: str,
              purpose: str = "", job_id: str = "", run=None, wait_s: float = TIMEOUT_S) -> dict:
    """The model asked on a parts table and its pictures, already made (decide's second half; the geometry check's
    step before approval calls it on what it measured). Never raises (but a fenced worker's stale publish)."""
    msgs = await asyncio.to_thread(messages_for, state, table, pictures, consumer=consumer, purpose=purpose)
    tool = size_tool()
    key = _key(msgs, tool)
    notes = notes_text(state)
    user_id = str((state or {}).get("user_id") or "")
    rel = [p.relative_to(ws) if ws is not None and Path(p).is_relative_to(ws) else p for p in pictures]

    def answered(rr, source: str) -> dict | None:
        args = _args_of(rr) if rr is not None else None
        if args is None:
            return None
        unsure: list[dict] = []
        entries, dropped, words = check(args, table, notes, unsure)
        return section("used", entries=entries, dropped=dropped, words=words, table=table, pictures=rel, key=key,
                       source=source, phrases=_phrases_of(args), unsure=unsure)

    def without(status: str, why: str) -> dict:
        from meshpipeline.contracts.decision_cache import recorded_answer
        saved = answered(recorded_answer("reviewer", messages=msgs, tools=[tool], tool_choice="auto", job_id=job_id,
                                         user_id=user_id), "saved")
        if saved is not None:
            saved["note"] = f"The AI was not available just now ({why}); its saved reading of these same words was used."
            return saved
        logger.warning("part words: no answer (%s) and none saved - nothing applied - job_id=%s", why, job_id)
        return section(status, table=table, pictures=rel, key=key, source="rules (nothing saved)",
                       note=UNREAD_WORDS)

    if wait_s < MIN_WAIT_S:
        return without("no_time", "no time to spare")
    from meshpipeline.contracts import execution_guard as _fence
    from meshpipeline.contracts import model_inference as llm_router

    await _fence.assert_still_owner("part words")
    try:
        rr = await asyncio.wait_for(llm_router.call_reviewer_with_tools(msgs, [tool], job_id=job_id, user_id=user_id),
                                    timeout=min(TIMEOUT_S, float(wait_s)))
    except StaleExecutionPublish:
        raise
    except Exception as exc:  # noqa: BLE001 - AI-fea-6: the AI never fails a run
        return without("failed", type(exc).__name__)
    note = getattr(run, "note_plan_round", None)
    if callable(note):
        note(rr)
    if getattr(rr, "failure_marker", ""):
        return without("failed", str(rr.failure_marker))
    got = answered(rr, "model")
    return got if got is not None else without("invalid", "it gave no answer")


def words(ps: Mapping | None) -> list[str]:
    """What became of the sizes in the notes, in plain words (the plan's own lines say what each did)."""
    if not ps or ps.get("status") == "none":
        return []
    if ps.get("status") != "used":
        return [str(ps.get("note") or UNREAD_WORDS)]
    out = [str(w) for w in ps.get("words") or []]
    names = {str(r["id"]): (r.get("name") or "") for r in ps.get("parts") or []}
    for e in ps.get("entries") or []:
        ids = [*e.get("parts", []), *e.get("rest_parts", [])]
        # NOTE-17: a picked or marked place is said by its name alone ("the spot you marked on the flat face"), never
        # by our id for it ("Pick_1")
        shown = ", ".join((names[p] if str(p).startswith(PICK) else f"{p} ({names[p]})") if names.get(p) else p
                          for p in ids[:8])
        if len(ids) > 8:
            shown += f" and {len(ids) - 8} more"
        why = f": {str(e.get('why')).rstrip('.')}" if e.get("why") else ""
        what = {"size": "", "refine": " (finer there)", "coarsen": " (coarser there)", "name": ""}.get(str(e.get("ask")), "")
        out.append(f"\"{e.get('quote')}\" was read as {shown}{what}{why}.")
    if ps.get("source") == "saved" and ps.get("note"):
        out.append(str(ps["note"]))
    out.extend(f"Not applied: {d}." for d in ps.get("dropped") or [])
    return out


def decisions(ps: Mapping | None, stage: str = "notes") -> list[dict]:
    """The why-record entries (source ai-lever)."""
    if not ps or ps.get("status") == "none":
        return []
    from meshpipeline.contracts.decision_record import SOURCE_AI_LEVER
    if ps.get("status") != "used":
        return [{"stage": stage, "decided": "notes about parts not read", "value": ps.get("status"), "rule": RULE,
                 "inputs": {"note": ps.get("note"), "saved": ps.get("source") or ""}, "words": UNREAD_WORDS}]
    return [{"stage": stage, "decided": "notes tied to parts", "value": len(ps.get("entries") or []), "rule": RULE,
             "source": SOURCE_AI_LEVER,
             "inputs": {"entries": [{k: e.get(k) for k in ("parts", "rest_parts", "ask", "min_mm", "max_mm", "quote", "why",
                                                           "confidence")} for e in ps.get("entries") or []],
                        "dropped": ps.get("dropped") or [], "key": ps.get("key"), "from": ps.get("source")},
             "words": " ".join(words(ps)[:3])}]


__all__ = ["ASKS", "as_run", "MIN_CONFIDENCE", "PART_FINEST", "PICTURES_DIR", "RULE", "SYSTEM", "TOOL", "UNREAD_WORDS", "UNITS_MM",
           "ask", "check", "check_record", "decide", "decisions", "draw", "from_stored", "messages_for", "notes_text",
           "part_table", "per_part", "picked", "section", "size_tool", "wanted", "with_picks", "words"]
