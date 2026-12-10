# Responsibility: Fold the fluid an assembly holds (cad/fluid_volume) into the geometry check's
# proposal: its openings - the caps where the fluid meets the outside - become the openings the user
# confirms on the picture, its point inside the flow the seed, and what it found or could not find is
# said in the notes. When it cannot be sure it says what it found and leaves the reading it had.
# INT-tmp24: every space proposed has a way in and a way out, and two openings of two spaces facing each
# other across a short gap are one joint between parts, never an inlet/outlet pair (facing_joints).
# Boundaries: the scout's facts dict in, the same dict out (cad/scout's opening shape). No
# OpenCASCADE here (the split runs in a child process), no engine, no storage, no model call.
from __future__ import annotations

import logging
import math
from pathlib import Path

logger = logging.getLogger(__name__)

#: The fluid is read off the parts only for a file of several parts (an assembly: a valve's body,
#: disc, stem and seats) or of surfaces; one solid keeps the scout's own face-by-face reading.
MIN_PARTS = 2


def wants_fluid_volume(facts: dict) -> bool:
    """Whether the check splits the space of a CAD file: several solids, or a file of surfaces."""
    n = int(facts.get("solids") or 0)
    return n >= MIN_PARTS or (n == 0 and facts.get("body_kind") == "surface")


def triangle_parts(source: Path) -> int:
    """How many closed parts a triangle file holds, counted on its own triangles (the scout's skin
    joins parts pressed face to face into one); 0 when it is too big to split anyway."""
    from meshpipeline.cad.fluid_volume import MAX_TRIANGLES, closed_pieces
    from meshpipeline.cad.stl_io import read_stl_triangles
    try:
        if (Path(source).stat().st_size - 84) // 50 > MAX_TRIANGLES:
            return 0
        tris = read_stl_triangles(Path(source))
        return closed_pieces(tris) if len(tris) <= MAX_TRIANGLES else 0
    except Exception:  # noqa: BLE001 - a skin it cannot read is no assembly to split
        return 0


def _task(source: Path, scale: float, kind: str) -> dict:
    return {"task": "propose", "source": str(source), "scale": float(scale), "kind": kind}


def start_fluid_volume(source: Path, *, work: Path, scale: float = 1.0, kind: str = "cad",
                       budget_s: float | None = None):
    """THE SPLIT, STARTED EARLY (cad/beside): the same child read_fluid_volume runs, begun as soon as the
    scout knows it will want it, so it works beside the skin's holes and the clean check instead of after
    them. Hand the handle to read_fluid_volume(started=...). None when it could not start."""
    from meshpipeline.cad.beside import Beside
    from meshpipeline.cad.fluid_volume import CHECK_BUDGET_S

    budget = float(budget_s or CHECK_BUDGET_S)
    handle = Beside("meshpipeline.cad.fluid_volume", _task(source, scale, kind), Path(work) / "fluid_volume",
                    name="fluid_volume", timeout_s=budget)
    handle.task = _task(source, scale, kind)  # type: ignore[attr-defined]
    return handle if handle.proc is not None else None


def _answer_of(handle, budget: float) -> dict:
    """The started child's answer, worded as run_bounded words the same outcomes."""
    got = handle.result()
    if got is None:
        return {"error": "finding the fluid inside the parts stopped without an answer"}
    if got.get("timed_out") and set(got) == {"error", "timed_out"}:
        return {"error": f"finding the fluid inside the parts took over {budget:.0f} s"}
    return got


def read_fluid_volume(facts: dict, source: Path, *, work: Path, scale: float = 1.0,
                      kind: str = "cad", budget_s: float | None = None, started=None) -> None:
    """Split the space the parts of `source` bound (a child process, time-boxed) and fold what it
    found into `facts`. Never raises: a split that fails or runs out of time is a note, and the
    scout's own reading stands. `started` is the same split begun earlier (start_fluid_volume): its
    answer is used when it is for this very task, and it is stopped when the split is not wanted."""
    from meshpipeline.cad.fluid_volume import CHECK_BUDGET_S, run_bounded

    budget = float(budget_s or CHECK_BUDGET_S)
    if not (triangle_parts(source) >= MIN_PARTS if kind == "triangles" else wants_fluid_volume(facts)):
        if started is not None:
            started.close()
        return
    try:
        if started is not None and getattr(started, "task", None) == _task(source, scale, kind):
            answer = _answer_of(started, budget)
        else:
            if started is not None:
                started.close()
            answer = run_bounded(_task(source, scale, kind), Path(work) / "fluid_volume", budget)
    except Exception as exc:  # noqa: BLE001 - the scout's reading stands
        answer = {"error": f"{type(exc).__name__}: {exc}"[:300]}
    fold(facts, answer)


def fold(facts: dict, answer: dict) -> None:
    """Fold the split's answer (fluid_volume.Extraction.as_dict, or {"error"}) into the facts."""
    facts["fluid_volume"] = _summary(answer)
    notes = facts.setdefault("notes", [])
    if answer.get("error") or not answer.get("found"):
        why = answer.get("error") or answer.get("reason") or "no space inside the parts"
        if "do not touch" in why:
            return
        ops = [o for o in facts.get("openings") or [] if o.get("role") != "not_an_opening"]
        if len(ops) < 2 and facts.get("flow") == "internal":
            notes.append(f"the fluid inside the parts could not be found ({why}); the openings shown "
                         "are read from the parts' flat faces - add or move them on the picture")
        return
    every = [dict(p, openings=[dict(o) for o in p.get("openings") or []]) for p in answer.get("passages") or []]
    joints = facing_joints(every)
    joint_ids = {id(o) for pair in joints for o in pair[:2]}
    for p in every:
        way_in_and_out(p, joint_ids)
    passages = [p for p in every if any(o.get("proposed") for o in p["openings"])]
    proposed = [(k, o) for k, p in enumerate(passages) for o in p["openings"] if o.get("proposed")]
    notes.extend(_joint_words(a, b, gap) for a, b, gap in joints[:3])
    if len(proposed) < 2:
        # one opening is no flow through: the reading it had stands - and when the parts' spaces are only
        # dead ends (each behind a joint, a hole that ends in metal), that is said with what was found
        if joints or answer.get("blind_holes"):
            notes.append(_no_way_through(answer))
        return
    openings, space_of, source_of = _openings(proposed)
    facts["openings"] = openings
    facts["openings_from"] = "fluid_volume"
    seed = passages[0].get("seed_mm")
    if seed:
        facts["seed_point_mm"] = seed
        facts["seed_point_m"] = [round(v / 1000.0, 6) for v in seed]
    if facts.get("flow") == "internal" or facts.get("body_kind") == "surface":
        # the space inside the parts IS the passage: a pipe wall's skin, an open sheet's inside
        facts["flow"], facts["input_kind"] = "internal", "body-surface"
        facts["body_kind"] = "assembly_cavity"
        facts.setdefault("confidence", {})["input_kind"] = 0.85
    litres = sum(float(p.get("volume_l") or 0.0) for p in passages)
    parts = int(answer.get("parts") or 0)
    notes.append(f"the fluid is the space inside the {parts} part{'s' if parts != 1 else ''}, closed off "
                 f"at {len(openings)} opening{'s' if len(openings) != 1 else ''} ({_litres(litres)})")
    if len(passages) > 1:
        rows = "; ".join(f"space {k + 1}: openings "
                         + ", ".join(str(o["id"]) for o in openings if space_of[o["id"]] == k)
                         for k in range(len(passages)))
        notes.append(f"the parts close it into {len(passages)} spaces that do not connect ({rows}) - a "
                     "valve drawn shut, or a part sealing the passage; each space is meshed on its own")
    at_joint = {n for n, src in source_of.items() if id(src) in joint_ids}
    blind = [o for o in openings if not o.get("clear_ahead") and o["id"] not in at_joint]
    for o in blind:
        notes.append(f"opening {o['id']} opens into another part whose inside reaches the outside some "
                     "other way (a gap in it?): check it on the picture")
    gaps = [g for p in passages for g in p["openings"] if g.get("gap")]
    if gaps:
        widest = max(g["area_mm2"] / max(math.pi * math.sqrt(4.0 * g["hole_mm2"] / math.pi), 1e-9) for g in gaps)
        notes.append(f"{len(gaps)} gap{'s' if len(gaps) != 1 else ''} between parts (up to {widest:.2f} mm "
                     "wide) where a lid does not quite meet its body: closed into the wall")
    small = sum(1 for p in passages for o in p["openings"]
                if not o.get("proposed") and not o.get("gap") and id(o) not in joint_ids)
    if small:
        notes.append(f"{small} small opening{'s' if small != 1 else ''} of the space (taps, vents) "
                     "sealed into the wall: add one on the picture to make it an opening")


def _openings(proposed: list) -> tuple[list[dict], dict[int, int], dict[int, dict]]:
    """The scout's opening dicts (cad/scout.Opening.as_dict) for the proposed caps, named the scout's
    way (two: the lower along their axis is the inlet; more: the widest), which space each sticker
    opens into, and the split's own opening each sticker is."""
    from meshpipeline.cad.scout import Opening, _name_openings

    pool, where, src = [], {}, {}
    for k, o in proposed:
        hole = float(o["hole_mm2"]) * 1e-6
        area = float(o["area_mm2"]) * 1e-6
        w, h = (float(v) * 1e-3 for v in (o.get("wh_mm") or (0.0, 0.0)))
        wh = (w, h)
        op = Opening(face_index=-1, kind="ring", centroid=_xyz([v * 1e-3 for v in o["centroid_mm"]]),
                     normal=_xyz(o["normal"]), area=hole, wh=wh, clear_ahead=bool(o.get("clear_ahead", True)),
                     on_extremity=bool(o.get("on_extremity")), outer_wh=wh,
                     filled=max(hole - area, 0.0) if hole - area > 0.01 * hole else 0.0)
        pool.append(op)
        where[id(op)] = k
        src[id(op)] = o
    pool.sort(key=lambda q: -(q.area - q.filled))
    named = _name_openings(pool)
    out, space_of, source_of = [], {}, {}
    for n, op in enumerate(named, start=1):
        op.sticker = n
        op.confidence = 0.85 if (op.on_extremity and op.clear_ahead) else 0.7 if op.clear_ahead else 0.5
        # which of the split's spaces it opens into (INS-55: an opening needs another into the same space)
        out.append({**op.as_dict(), "space": int(where[id(op)])})
        space_of[n] = where[id(op)]
        source_of[n] = src[id(op)]
    return out, space_of, source_of


# ------------------------------------------------------------ INT-tmp24: a way in and out ----
#: docs/RULES.md: every space proposed has a way in and a way out, and two openings of two spaces
#: that face each other across a short gap are one joint between parts, never an inlet/outlet pair
WAY_THROUGH_RULE = "INT-tmp24"
#: Two openings face each other when their outward normals are opposed within about 25 degrees...
JOINT_FACING_COS = 0.9
#: ...each lies ahead of the other, at most this share of the narrower one's width away...
JOINT_GAP_SHARE = 0.5
#: ...and off the other's axis by at most this share of the wider one's width.
JOINT_AXIS_SHARE = 0.5


def _diameter_mm(o: dict) -> float:
    hole = float(o.get("hole_mm2") or o.get("area_mm2") or 0.0)
    return 2.0 * math.sqrt(max(hole, 0.0) / math.pi)


def facing_joints(passages: list[dict]) -> list[tuple[dict, dict, float]]:
    """INT-tmp24: (opening, opening, gap mm) for each two openings of two different spaces that face
    each other across a short gap - the two sides of a joint between parts (a spray can's valve cup
    and its nozzle's socket, 1.5 mm apart round the stem), where the fluid would cross from one part
    into the other: never the inlet and the outlet of a flow. Each opening is in one joint at most,
    the narrowest gaps first. Read on the split's answer (fluid_volume.Extraction.as_dict)."""
    cands = [(k, o) for k, p in enumerate(passages) for o in p.get("openings") or [] if not o.get("gap")]
    found = []
    for a in range(len(cands)):
        for b in range(a + 1, len(cands)):
            (ka, oa), (kb, ob) = cands[a], cands[b]
            if ka == kb:
                continue
            na, nb = _unit(oa.get("normal")), _unit(ob.get("normal"))
            if na is None or nb is None or _dot(na, nb) > -JOINT_FACING_COS:
                continue
            d = [float(q) - float(p) for p, q in zip(oa["centroid_mm"], ob["centroid_mm"])]
            along = _dot(d, na)
            da, db = _diameter_mm(oa), _diameter_mm(ob)
            narrow, wide = min(da, db), max(da, db)
            if narrow <= 0.0 or along < -0.01 * narrow or along > JOINT_GAP_SHARE * narrow:
                continue
            lateral = math.sqrt(max(_dot(d, d) - along * along, 0.0))
            if lateral > JOINT_AXIS_SHARE * wide:
                continue
            found.append((along, oa, ob))
    found.sort(key=lambda t: t[0])
    out: list = []
    used: set = set()
    for gap, oa, ob in found:
        if id(oa) in used or id(ob) in used:
            continue
        used.update((id(oa), id(ob)))
        out.append((oa, ob, gap))
    return out


def way_in_and_out(passage: dict, joint_ids: set) -> None:
    """INT-tmp24: which openings of one space are proposed (`proposed`, set in place). The split's
    widest-first rule (fluid_volume.MIN_PORT_SHARE) on the openings that are not the side of a joint;
    a space left with one gets a way out - its side of a joint (where the fluid comes in from the
    other part) or else its widest smaller opening (a vent, a spray hole); a space whose only openings
    are sides of joints is a dead end behind them and proposes none. A gap is never proposed."""
    from meshpipeline.cad.fluid_volume import MIN_PORT_SHARE

    ops = [o for o in passage.get("openings") or [] if not o.get("gap")]
    for o in passage.get("openings") or []:
        o["proposed"] = False
    other = sorted((o for o in ops if id(o) not in joint_ids), key=lambda o: -float(o.get("area_mm2") or 0.0))
    joint = sorted((o for o in ops if id(o) in joint_ids), key=lambda o: -float(o.get("area_mm2") or 0.0))
    if not other:
        return
    widest = float(other[0].get("area_mm2") or 0.0)
    main = [o for o in other if float(o.get("area_mm2") or 0.0) >= MIN_PORT_SHARE * widest]
    if len(main) == 1:
        rest = joint or other[1:]
        if rest:
            main.append(rest[0])
    for o in main:
        o["proposed"] = True


def _joint_words(a: dict, b: dict, gap: float) -> str:
    return (f"the openings at {_at(a)} mm and {_at(b)} mm face each other {gap:.2g} mm apart: they are where two "
            "parts meet, not an inlet and an outlet, and the gap between the parts there is open to the air - if "
            f"the parts are meant to meet there, the file needs them to touch ({WAY_THROUGH_RULE})")


def _no_way_through(answer: dict) -> str:
    words = ("nothing inside the parts runs from one opening to another: no closed space inside them has both "
             "a way in and a way out")
    holes = [h for h in answer.get("blind_holes") or [] if h.get("centroid_mm")]
    if holes:
        words += "; " + "; ".join(
            f"the hole {float(h['diameter_mm']):.2g} mm across at {_at(h)} mm ends {float(h['depth_mm']):.2g} mm in, "
            "in solid material, so no space inside the parts reaches it" for h in holes[:3])
    return words + f". Add the inlet and the outlet on the picture ({WAY_THROUGH_RULE})"


def _at(o: dict) -> str:
    return "(" + ", ".join(f"{round(float(v), 2) + 0.0:.4g}" for v in o["centroid_mm"]) + ")"   # never "-0"


def _unit(v) -> list[float] | None:
    if not v or len(v) != 3:
        return None
    n = math.sqrt(sum(float(x) * float(x) for x in v))
    return [float(x) / n for x in v] if n > 0 else None


def _dot(a, b) -> float:
    return sum(float(x) * float(y) for x, y in zip(a, b))


def _xyz(v) -> tuple[float, float, float]:
    return (float(v[0]), float(v[1]), float(v[2]))


def _summary(answer: dict) -> dict:
    keep = ("found", "reason", "error", "parts", "caps", "regions", "seconds", "pockets_left_out")
    out = {k: answer[k] for k in keep if k in answer}
    out["passages"] = [{"volume_l": p.get("volume_l"), "openings": len(p.get("openings") or []),
                        "proposed": sum(1 for o in p.get("openings") or [] if o.get("proposed"))}
                       for p in answer.get("passages") or []]
    return out


def _litres(v: float) -> str:
    if v >= 1.0:
        return f"{v:.1f} litres"
    return f"{v * 1000.0:.0f} ml"


__all__ = ["MIN_PARTS", "WAY_THROUGH_RULE", "facing_joints", "fold", "read_fluid_volume", "start_fluid_volume",
           "triangle_parts", "wants_fluid_volume", "way_in_and_out"]
