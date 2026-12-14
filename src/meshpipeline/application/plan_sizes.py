# Responsibility: VIEW-2 - the planned element size of every CAD face, for the stage's "Sizes" view before Proceed:
# the face map's triangles with their face, each face's planned size and the plain words of why, the size range, and
# the plan's thinnest walls and smallest holes as marks.
# Owns: the per-face reading of the kept plan (`face_sizes`, the same zones and the same finest-first choice as
# application/mesh_lookup.planned_at, indexed so every face is read at once), the words, the marks and the payload.
# Boundaries: one reading, never a second calculation - the plan is THE ONE THE NEXT RUN WILL MESH
# (mesh_lookup.next_run_plan, CHAT-N5: with the user's notes as they stand - a typed size held - and, while their
# reading or its costing is under way, said as not ready, never the check's plan from before them), the faces are the
# face map the check kept (application/face_pick.current). Nothing about the CAD is measured here: this serves stored
# facts (API-NO-CAD). It shows the PLAN, never a mesh.
from __future__ import annotations

import base64
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping

import numpy as np

RULE = "VIEW-2"
VERSION = 1
#: the most triangles the stage is sent; a bigger face map is merged on a grid, every triangle keeping its face
MAX_TRIANGLES = 300_000
#: the plan's thinnest walls and smallest holes marked on the part, each
MAX_MARKS = 3


def _zone_size(z: Mapping) -> float | None:
    from meshpipeline.application.mesh_lookup import _zone_size as size
    return size(z)


def zones_by_face(zones: list[Mapping], face_ids: Iterable[str]) -> dict[str, list[int]]:
    """For each face id, the indices of the zones reaching it, in the plan's order - the test planned_at makes (the
    face named, or a name under it: "Part_1" reaches "Part_1_Face_3"), read through one index of the zones' faces
    instead of every zone for every face. Pure."""
    exact: dict[str, set[int]] = defaultdict(set)
    under: dict[str, set[int]] = defaultdict(set)
    for i, z in enumerate(zones):
        for f in z.get("faces") or ():
            f = str(f)
            exact[f].add(i)
            parts = f.split("_")
            for k in range(1, len(parts)):
                under["_".join(parts[:k])].add(i)
    return {pid: sorted(exact.get(pid, set()) | under.get(pid, set())) for pid in face_ids}


def face_sizes(plan: Mapping | None, face_ids: Iterable[str]) -> dict[str, dict]:
    """Each face's planned size: {id: {"size_mm", "zone" (the finest zone reaching it, the one the mesher holds there;
    None where no zone reaches and the plan's overall size holds)}}; a face the plan gives no size is left out. The
    numbers are planned_at's for the same face. Pure."""
    plan = plan if isinstance(plan, Mapping) else {}
    base = float(plan["base_size_m"]) * 1e3 if plan.get("base_size_m") else None
    zones = [z for z in plan.get("zones") or () if isinstance(z, Mapping)]
    ids = [str(f) for f in face_ids]
    reach = zones_by_face(zones, ids)
    out: dict[str, dict] = {}
    for pid in ids:
        here = sorted((zones[i] for i in reach[pid]), key=lambda z: _zone_size(z) or float("inf"))
        sized = [s for s in (_zone_size(z) for z in here) if s]
        if sized:
            out[pid] = {"size_mm": round(min(sized), 4), "zone": here[0]}
        elif base:
            out[pid] = {"size_mm": round(base, 4), "zone": None}
    return out


def length(v_mm: float) -> str:
    """A length in the stage's words, as a token the stage says in the unit and rounding of the panel's own lengths
    ("{mm:4.5}" -> "4.5 mm", "0.177 in": ui/js/render/fea_form.lengthsIn). One reading, rounded once, on the screen:
    the server never picks the unit the words are said in. Pure."""
    v = float(v_mm)
    return "{mm:%s}" % (f"{v:.6g}" if math.isfinite(v) and v > 0 else "0")


def _typed(plan: Mapping) -> str:
    """The size the user typed for the whole part, held by the plan with their notes ("5 mm", "2-5 mm"), or ""."""
    whole = plan.get("whole_mm") if plan.get("with_your_notes") else None
    if not isinstance(whole, (list, tuple)) or len(whole) != 2:
        return ""
    try:
        lo, hi = float(whole[0]), float(whole[1])
    except (TypeError, ValueError):
        return ""
    return length(lo) if abs(hi - lo) <= 1e-9 * max(hi, 1.0) else f"{length(lo)} to {length(hi)}"


def plain_lengths(text: str) -> str:
    """The words with their length tokens said in mm ("{mm:4.5} hole" -> "4.5 mm hole"), for a reader with no stage
    unit (the chat's facts). Pure."""
    import re

    return re.sub(r"\{mm:([-+0-9.eE]+)\}", lambda m: f"{_mm(float(m.group(1)))} mm", str(text or ""))


def _mm(v: float) -> str:
    """A length in mm as the chat has always been told it: three significant figures, no trailing zeros ("1.18",
    "12", "0.05", "1234"). Pure."""
    v = float(v)
    if v <= 0 or not math.isfinite(v):
        return "0"
    digits = max(0, 2 - int(math.floor(math.log10(v))))
    return f"{round(v, digits):.{digits}f}".rstrip("0").rstrip(".")


def _moved_by_the_user(zone: Mapping) -> bool:
    """A zone a size of the user's changed (engines/fea_plan: `user` with the rules' own size kept beside it) - one
    their range left as the rules sized it is still the rules'. Pure."""
    try:
        size, rule = float(zone.get("size_m") or 0.0), float(zone.get("rule_size_m") or 0.0)
    except (TypeError, ValueError):
        return False
    return bool(zone.get("user")) and rule > 0 and abs(rule - size) > 1e-9 * max(size, rule)


def _in_typed(zone: Mapping, plan: Mapping) -> bool:
    whole = plan.get("whole_mm")
    try:
        return float(whole[0]) - 1e-6 <= float(zone["size_m"]) * 1e3 <= float(whole[1]) + 1e-6
    except (TypeError, ValueError, KeyError, IndexError):
        return False


def why_words(zone: Mapping | None, plan: Mapping) -> str:
    """Why a face has its size, in plain words: "set by the 4.5 mm hole", "the size you typed for the
    whole part", "finer than your 2 mm: the 4.5 mm hole needs it to mesh validly", "the part's overall size" (lengths
    as `length` tokens). Never a zone id or a rule. Pure."""
    typed = _typed(plan)
    if zone is None or str(zone.get("kind") or "") == "part":
        return "the size you typed for the whole part" if typed else "the part's overall size"
    kind = str(zone.get("kind") or "")
    if kind in ("area", "mark_spot"):
        return "the size you asked for here"
    if not zone.get("valid_held") and _moved_by_the_user(zone):
        return "the size you typed for the whole part" if typed and _in_typed(zone, plan) else "the size you asked for here"
    r = float(zone["radius_m"]) * 1e3 if zone.get("radius_m") else None
    t = float(zone["thickness_m"]) * 1e3 if zone.get("thickness_m") else None
    where = {
        "hole": f"the {length(2 * r)} hole" if r else "a hole",
        "fillet": f"the {length(r)} fillet" if r else "a fillet",
        "round": f"the {length(r)} round" if r else "a round",
        "relief": f"the {length(r)} relief" if r else "a relief",
        "wall": f"the {length(t)} wall" if t else "a thin wall",
        "wall_spot": f"a {length(t)} thin spot" if t else "a thin spot",
        "taper": f"a wall tapering to {length(t)}" if t else "a tapering wall",
        "notch": "a notch", "corner": "a sharp corner", "edge": "a sharp edge",
        "junction": "where parts meet", "section": "a thin section",
    }.get(kind, "")
    if zone.get("valid_held"):
        # the user's size holds everywhere but where the elements would not build valid: said as theirs, and why not
        needs = f"{where} needs it to mesh validly" if where else "needed here to mesh validly"
        return f"finer than your {typed}: {needs}" if typed else needs
    # dev 14 Dec: "5 mm - finest zone here, from the 10 mm wall" read as the part's finest size (its holes were 1.05 mm)
    return f"set by {where}" if where else "a finer zone here"


def line(size_mm: float, zone: Mapping | None, plan: Mapping, *, tokens: bool = False) -> str:
    """The one line for a face: its size and why, "1.18 mm - set by the 4.5 mm hole". In plain mm for
    every reader with no stage unit (the chat: application/mesh_lookup's size_and_why); with `tokens` the lengths are
    `length` tokens the stage says in the panel's unit ("{mm:1.18} - ... the {mm:4.5} hole"). Pure."""
    said = f"{length(size_mm)} - {why_words(zone, plan)}"
    return said if tokens else plain_lengths(said)


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


def merged(xyz: np.ndarray, tris: np.ndarray, label: np.ndarray, max_triangles: int = MAX_TRIANGLES):
    """At most `max_triangles` triangles for drawing, each keeping its face: corners snapped to the centre of a grid
    cell sized from the surface's area (render/skin_mesh.simplified's merge), collapsed triangles dropped with their
    labels. Unchanged under the budget. Pure."""
    xyz = np.asarray(xyz, dtype=np.float64).reshape(-1, 3)
    tris = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    label = np.asarray(label, dtype=np.int64).reshape(-1)
    if len(tris) <= max_triangles or not len(tris):
        return xyz, tris, label
    a, b, c = xyz[tris[:, 0]], xyz[tris[:, 1]], xyz[tris[:, 2]]
    area = 0.5 * float(np.linalg.norm(np.cross(b - a, c - a), axis=1).sum())
    lo = xyz.min(axis=0)
    span = float(np.linalg.norm(xyz.max(axis=0) - lo)) or 1.0
    h = max(math.sqrt(2.0 * area / max(max_triangles, 1)), 1e-6 * span)
    best = (xyz, tris, label)
    for _ in range(8):
        key = np.floor((xyz - lo) / h).astype(np.int64)
        _, inverse, counts = np.unique(key, axis=0, return_inverse=True, return_counts=True)
        inverse = inverse.reshape(-1)
        sums = np.zeros((len(counts), 3))
        np.add.at(sums, inverse, xyz)
        reps = sums / counts[:, None]
        t = inverse[tris]
        keep = (t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])
        best = (reps, t[keep], label[keep])
        if keep.sum() <= max_triangles:
            break
        h *= 1.4
    return best


def _marks(plan: Mapping, where_of) -> list[dict]:
    """The plan's thinnest walls and smallest holes ({"kind", "at_m", "words"}), up to MAX_MARKS of each, at a point on
    the first face of theirs the face map holds (`where_of(face id) -> xyz or None`). Pure but for `where_of`."""
    zones = [z for z in plan.get("zones") or () if isinstance(z, Mapping)]
    walls = sorted((z for z in zones if str(z.get("kind") or "") in ("wall", "wall_spot", "taper")
                    and z.get("thickness_m")), key=lambda z: float(z["thickness_m"]))
    holes = sorted((z for z in zones if str(z.get("kind") or "") == "hole" and z.get("radius_m")),
                   key=lambda z: float(z["radius_m"]))
    out: list[dict] = []
    for kind, group, words in (("wall", walls, lambda z: f"{length(float(z['thickness_m']) * 1e3)} wall"),
                               ("hole", holes, lambda z: f"{length(2e3 * float(z['radius_m']))} hole")):
        seen: set[str] = set()
        n = 0
        for z in group:
            at = next((p for p in (where_of(str(f)) for f in z.get("faces") or ()) if p is not None), None)
            key = words(z)
            if at is None or (key, tuple(np.round(at, 4))) in seen:
                continue
            seen.add((key, tuple(np.round(at, 4))))
            out.append({"kind": kind, "at_m": [round(float(v), 9) for v in at], "words": key})
            n += 1
            if n >= MAX_MARKS:
                break
    return out


def build(plan: Mapping | None, fm, scale: float = 1.0, *, max_triangles: int = MAX_TRIANGLES) -> dict | None:
    """The Sizes payload for a plan and a face map (cad/face_map.FaceMap; `scale` its unit to the skin's): None when the
    plan sizes no face of the map. Pure."""
    if not isinstance(plan, Mapping) or not plan or fm is None or not len(fm.tris):
        return None
    sizes = face_sizes(plan, fm.names)
    if not sizes:
        return None
    order = [k for k, name in enumerate(fm.names) if name in sizes]
    slot = {k: i for i, k in enumerate(order)}
    label = np.asarray(fm.label, dtype=np.int64)
    keep = np.isin(label, np.asarray(order, dtype=np.int64))
    xyz = np.asarray(fm.xyz, dtype=np.float64) * float(scale)
    pts, tris, lab = merged(xyz, np.asarray(fm.tris)[keep], label[keep], max_triangles)
    used, local = np.unique(tris.ravel(), return_inverse=True)
    face_of = np.fromiter((slot[int(k)] for k in lab), dtype=np.uint32, count=len(lab))
    faces = [{"id": fm.names[k], "size_mm": sizes[fm.names[k]]["size_mm"],
              "line": line(sizes[fm.names[k]]["size_mm"], sizes[fm.names[k]]["zone"], plan,
                                      tokens=True)} for k in order]
    all_mm = [f["size_mm"] for f in faces]

    index = {name: k for k, name in enumerate(fm.names)}

    def where_of(name: str):
        k = index.get(name, -1)
        if k < 0 or name not in sizes:
            return None
        own = np.asarray(fm.tris)[label == k]
        if not len(own):
            return None
        # the middle of the face's own triangle nearest its centre: on the face, never at a corner of it
        mids = xyz[own].mean(axis=1)
        c = np.asarray(fm.centroid_m[k], dtype=np.float64) * float(scale)
        return mids[int(np.argmin(np.linalg.norm(mids - c, axis=1)))]

    typed = _typed(plan)
    return {"version": VERSION, "rule": RULE, "units": "m",
            "points_b64": _b64(pts[used].astype(np.float32)), "tris_b64": _b64(local.reshape(-1, 3).astype(np.uint32)),
            "face_b64": _b64(face_of), "triangles": int(len(lab)), "faces": faces,
            "min_mm": min(all_mm), "max_mm": max(all_mm),
            **({"held": f"Held at your {typed}"} if typed else {}),
            "marks": _marks(plan, where_of), "with_your_notes": bool(plan.get("with_your_notes"))}


#: the view's answer while the plan with the user's notes is being worked out: the stage waits and asks again
PENDING = {"pending": True}
#: CHAT-N8: why the sizes are not shown yet, in the stage's words: `pending_why` is mesh_lookup's notes state
PENDING_WORDS = {
    "typed": "Your typed sizes go into the plan once the part check is confirmed.",
}
PENDING_WORKING = "Working out the sizes with what you typed…"     # (the stage's own ellipsis, one character)


def pending_payload(state: str) -> dict:
    """CHAT-N8: the Sizes view's answer while the sizes are not the ones the next run will mesh: {"pending": True,
    "pending_why", "words"} - the stage reads `pending`, shows `words`, and asks again. Pure."""
    why = str(state or "pending")
    return {**PENDING, "pending_why": why, "words": PENDING_WORDS.get(why, PENDING_WORKING)}


async def next_payload(session_id: str, session=None) -> dict | None:
    """The stage's Sizes view as the NEXT RUN will mesh it (CHAT-N5): the plan with the user's notes as they stand
    (mesh_lookup.next_run_plan, with the session so the notes are read as typed) on the face map the check kept.
    PENDING while those notes are being read or costed - the request never waits, and the check's plan from before
    the notes is never painted as the plan (exercise_jion, "2 mm on the whole part": 0.44 / 0.76 mm from the rules'
    plan, where the run holds 2 mm and goes to 1.18 mm only where it must). A plan made before notes that could not be
    costed is painted and marked `before_your_notes`. None when there is no plan face by face. Never raises."""
    import asyncio
    try:
        from meshpipeline.application import face_pick
        from meshpipeline.application.mesh_lookup import next_run_plan
        sid = str(session_id)
        plan = await next_run_plan(sid, session=session, wait_s=0.0)
        if not plan:
            return None
        if plan.get("pending"):
            return pending_payload(str(plan.get("pending")))
        if plan.get("no_notes"):
            plan = await asyncio.to_thread(_stand_or, sid, plan)
        fm, scale = await asyncio.to_thread(face_pick.current, sid)
        got = await asyncio.to_thread(build, plan, fm, scale)
        if got and not plan.get("with_your_notes") and not plan.get("no_notes"):
            got["before_your_notes"] = True
        return got
    except Exception:  # noqa: BLE001 - no Sizes view for this part
        return None


def _stand_or(session_id: str, plan: dict) -> dict:
    """Nothing typed: the plan the card counts and the run meshes (plan_cost.stand_plan), when one is kept for this
    sizing - else the check's own, as given. Never raises."""
    try:
        from meshpipeline.application import geometry_check as GC
        from meshpipeline.application import plan_cost
        facts = (GC.read_check(session_id) or {}).get("facts")
        stand = plan_cost.stand_plan(session_id, facts if isinstance(facts, Mapping) else None)
        return {**stand, "no_notes": True} if stand else plan
    except Exception:  # noqa: BLE001 - the check's own
        return plan


def payload(session_id: str) -> dict | None:
    """The Sizes view from the plan kept for a session (mesh_lookup.kept_plan), with no session to read the notes'
    state from - for a caller off the request path; the stage is served `next_payload`. None when the plan or the
    face map is missing (a flow part: no plan face by face; a check still sizing). Never raises."""
    try:
        from meshpipeline.application import face_pick
        from meshpipeline.application.mesh_lookup import kept_plan
        plan = kept_plan(str(session_id))
        if not plan:
            return None
        fm, scale = face_pick.current(str(session_id))
        return build(plan, fm, scale)
    except Exception:  # noqa: BLE001 - no Sizes view for this part
        return None

