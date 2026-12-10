# Responsibility: AIPLAN-1..4 - the model WRITES the shell mesh's layout plan before the first mesh (rings round each hole, rows across each strip, side counts, size and mapped / free per face), the plan is meshed, the model looks at the result and revises once or twice, and the best mesh by measures and looks is kept - never one worse than the mesh with no plan.
# Owns: the plan pictures (the mid-surface with every id drawn at its anchor, from three directions and close up round each group of features), the feature table the model reads, the write_plan / review function schemas and their validation against the draft (unknown ids dropped and said), the measures, the keep-best rule, the run log.
# Boundaries: meshes nothing itself - the caller's mesh_fn(plan) does (engines/gmsh/shell_adapter.mesh_shell(plan=...)); calls the model ONLY through the product's visual reviewer route (contracts/model_inference), so the installed decision cache answers the same question from the record; never raises - any failure gives the mesh with no plan, said.
# Collaborates with: engines/gmsh/shell_layout (describe_layout: the draft and ids; the plan contract; the plan report), engines/shell_ai_decide (Usage, answer reading, images, reference sheets), engines/shell_ai_pictures (camera and drawing), engines/shell_ai_find (the measures).
"""AIPLAN: THE MODEL WRITES THE LAYOUT PLAN (stage 4 of AI-governed shell meshing).

write_plan(): describe_layout's draft -> the mid-surface pictured with its ids (three whole views and a close-up per
    group of features) + the feature table with the mesher's draft choice + the user's words -> the model calls
    `write_plan` with entries (id, the fields it sets, one plain reason). Validated against the draft: unknown ids and
    values out of range are dropped and said; what is left is a plan in shell_layout's contract shape.
review(): after a mesh made with the plan - the plan report (met / changed / not possible), the measures of the mesh
    with no plan and with the plan, and the same cameras on both side by side - the model calls `review`: verdict
    (better / same / worse than no plan), good by eye or not, the spots still wrong, and entry changes for the next
    try (new values, or drop: the draft's choice comes back).
run(): no-plan mesh -> plan -> mesh -> review -> (revise -> mesh -> review) x rounds -> keep_best. Budget: model calls
    and seconds; a model that fails or a step that raises ends the loop with the best mesh so far (the no-plan mesh
    when no plan mesh is better), said plainly in the log.

REPEATABILITY: every model round goes through the installed router (the decision cache), keyed on the prompt, the
table, the pictures' bytes and a key line naming the geometry and the prompt version. Same mid-surface, same meshes,
same pictures -> the same plan with no model call on replay.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE_WRITE = "AIPLAN-1"
RULE_REVIEW = "AIPLAN-2"
RULE_KEEP = "AIPLAN-3"
RULE_LOOP = "AIPLAN-4"

_PROMPTS = Path(__file__).resolve().parent.parent / "prompts" / "shell_ai_plan"
_STANDARD = Path(__file__).resolve().parent.parent / "prompts" / "shell_ai_loop" / "standard.txt"

#: the fields a plan entry may set, by the plan contract's kind (shell_layout.FIELDS)
ENTRY_FIELDS = ("rings", "ring_mm", "count", "rows", "size_mm", "mapped")
#: limits a wish must lie in (past them the entry is dropped, said)
RINGS_MAX = 6
COUNT_RANGE = (4, 400)
ROWS_RANGE = (1, 24)
SIDE_RANGE = (1, 4000)
#: a face's wished size within this factor of its draft size (either way)
SIZE_FACTOR = 20.0
#: close-ups of feature groups at most, and the table's caps
CLOSE_UPS = 6
TABLE_FACES_MAX = 120
TABLE_EDGES_MAX = 160
TABLE_HOLES_MAX = 160
#: a strip's close-up spans at most this much of its length either side of its anchor (mm)
STRIP_HALF_MAX = 30.0
#: picture sizes (px): whole views, close-ups
WHOLE_PX = 820
CLOSE_PX = 720

Call = Callable[..., Awaitable[Any]]


# ------------------------------------------------------------------------------------------------ settings, results
@dataclass
class PlanSettings:
    max_calls: int = 4            # model rounds at most (the plan, then one review per mesh)
    budget_s: float = 2400.0      # seconds for the whole loop (meshes included)
    rounds: int = 2               # revision rounds after the first plan mesh
    examples: bool = True         # the reference sheets go with each call
    close_ups: int = CLOSE_UPS


@dataclass
class Entry:
    kind: str                     # holes | strips | sides | faces
    id: str
    fields: dict                  # the contract's fields set (empty with drop)
    reason: str = ""
    drop: bool = False


@dataclass
class Answer:
    """One model round, validated."""
    source: str                   # model | record | failed
    plan: dict | None             # write_plan: the plan in contract shape; review: the plan after the changes
    reasons: dict                 # "kind id" -> one plain reason (log only, never shown raw)
    dropped: list[str]            # what was dropped and why, in plain words
    summary: str = ""
    groups: list[dict] = field(default_factory=list)
    verdict: str = ""             # review: better | same | worse
    good: bool | None = None      # review: good by eye against the standard
    problems: list[str] = field(default_factory=list)
    changes: int = 0              # review: entries changed or dropped
    raw: str = ""


# ------------------------------------------------------------------------------------------------ prompts
def prompt_text(name: str) -> str:
    text = (_PROMPTS / f"{name}.txt").read_text(encoding="utf-8")
    if "{standard}" in text:
        try:
            std = _STANDARD.read_text(encoding="utf-8").strip()
        except OSError:
            std = ""
        text = text.replace("{standard}", std)
    return text


def _h(text: str, n: int = 12) -> str:
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()[:n]


def key_line(geometry: str, step: str) -> str:
    from meshpipeline.engines.shell_ai_decide import _grouped
    return f"Key: geometry {_grouped(geometry)}; step {step}; prompt {_grouped(_h(prompt_text(step)))}."


_ENTRY_PROPS = {
    "id": {"type": "string", "description": "an id from the feature table: H<k>, F<k> or E<k>"},
    "rings": {"type": "integer", "description": "holes: quad rings round the hole (0 = no washer)"},
    "ring_mm": {"type": "number", "description": "holes: the width of all its rings together, rim to outer ring, mm"},
    "washer_layers": {"type": "integer", "description": "holes: the washer (one concentric ring) in 1 or 2 even layers; "
                                                         "1 unless the user asks 2 or one ring cannot be near-square"},
    "count": {"type": "integer", "description": "holes: elements round the hole; E edges: segments on the side"},
    "rows": {"type": "integer", "description": "strips (F of a strip, or one of its long edges): rows across"},
    "size_mm": {"type": "number", "description": "faces: element size, mm"},
    "mapped": {"type": "boolean", "description": "faces: true mapped (rows), false free"},
    "reason": {"type": "string", "description": "one plain sentence"},
}

WRITE_SCHEMA = {"type": "function", "function": {
    "name": "write_plan",
    "description": "Your layout plan for the whole part, as edits of the mesher's draft.",
    "parameters": {"type": "object", "properties": {
        "entries": {"type": "array", "items": {"type": "object", "properties": _ENTRY_PROPS,
                                               "required": ["id", "reason"]}},
        "groups": {"type": "array", "items": {"type": "object", "properties": {
            "ids": {"type": "array", "items": {"type": "string"}},
            "how": {"type": "string", "description": "how the group is laid out, one line"}},
            "required": ["ids", "how"]}},
        "summary": {"type": "string", "description": "two plain sentences"}},
        "required": ["entries", "summary"]}}}

REVIEW_SCHEMA = {"type": "function", "function": {
    "name": "review",
    "description": "Your look at the mesh made with your plan (RIGHT) against the mesh with no plan (LEFT), and the "
                   "changes for the next try.",
    "parameters": {"type": "object", "properties": {
        "verdict": {"type": "string", "enum": ["better", "same", "worse"]},
        "good": {"type": "boolean", "description": "the RIGHT mesh is good by eye against the standard"},
        "problems": {"type": "array", "items": {"type": "string"}},
        "entries": {"type": "array", "items": {"type": "object", "properties": {
            **_ENTRY_PROPS, "drop": {"type": "boolean", "description": "remove this wish (the draft's choice)"}},
            "required": ["id", "reason"]}},
        "reason": {"type": "string", "description": "one or two plain sentences"}},
        "required": ["verdict", "good", "reason"]}}}


# ------------------------------------------------------------------------------------------------ the draft's index
def _num(x) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)):
        return None
    return float(x)


def _int(x) -> int | None:
    v = _num(x)
    return int(v) if v is not None and float(v) == int(v) else None


def draft_index(draft: dict) -> dict:
    """The draft's ids by kind, and each strip's long edges back to the strip."""
    holes = {h["id"]: h for h in draft.get("holes") or []}
    strips = {s["id"]: s for s in draft.get("strips") or []}
    faces = {f["id"]: f for f in draft.get("faces") or []}
    edges = {e["id"]: e for e in draft.get("edges") or []}
    long_of = {e: s["id"] for s in strips.values() for e in s.get("long") or []}
    return {"holes": holes, "strips": strips, "faces": faces, "edges": edges, "long_of": long_of}


def _entry(raw: dict, ix: dict, *, allow_drop: bool) -> tuple[list[Entry], list[str]]:
    """One answered entry -> the contract entries it sets (one per kind touched), and what was dropped and why."""
    out: list[Entry] = []
    why: list[str] = []
    eid = str(raw.get("id", "")).strip().upper()
    reason = " ".join(str(raw.get("reason", "")).split())[:300]
    got = {k: raw[k] for k in ENTRY_FIELDS if k in raw and raw[k] is not None}
    drop = bool(raw.get("drop")) if allow_drop and isinstance(raw.get("drop"), bool) else False
    if not eid or eid[0] not in "HFE" or not eid[1:].isdigit():
        return [], [f"{eid or '(no id)'}: not an id of the table, left out"]
    if eid not in ix["holes"] and eid not in ix["faces"] and eid not in ix["edges"]:
        return [], [f"{eid}: unknown id, left out"]
    if drop:
        return [Entry("*", eid, {}, reason, drop=True)], []
    if eid.startswith("H"):
        if eid not in ix["holes"]:
            return [], [f"{eid}: unknown hole, left out"]
        f: dict = {}
        r = got.get("rings")
        if r is not None:
            ri = _int(r)
            if ri is None or not 0 <= ri <= RINGS_MAX:
                why.append(f"{eid} rings {r}: must be a whole number 0-{RINGS_MAX}, left out")
            else:
                f["rings"] = ri
        w = got.get("ring_mm")
        if w is not None:
            wv = _num(w)
            dia = float(ix["holes"][eid].get("diameter_mm") or 0.0)
            if wv is None or wv <= 0 or wv > max(4.0 * dia, 10.0):
                why.append(f"{eid} ring_mm {w}: must be over 0 and at most {max(4.0 * dia, 10.0):.0f} mm, left out")
            else:
                f["ring_mm"] = round(wv, 3)
        wl = got.get("washer_layers")
        if wl is not None:
            # (SHMESH-191: the washer in one ring or two even layers)
            wli = _int(wl)
            if wli not in (1, 2):
                why.append(f"{eid} washer_layers {wl}: must be 1 or 2, left out")
            else:
                f["washer_layers"] = wli
        c = got.get("count")
        if c is not None:
            ci = _int(c)
            if ci is None or not COUNT_RANGE[0] <= ci <= COUNT_RANGE[1]:
                why.append(f"{eid} count {c}: must be a whole number {COUNT_RANGE[0]}-{COUNT_RANGE[1]}, left out")
            else:
                if ci % 2:
                    why.append(f"{eid} count {ci}: made {ci + 1} (even, so quads close round the hole)")
                    ci += 1
                f["count"] = ci
        for k in ("rows", "size_mm", "mapped"):
            if k in got:
                why.append(f"{eid} {k}: not a field of a hole, left out")
        if f:
            out.append(Entry("holes", eid, f, reason))
        return out, why
    if eid.startswith("F"):
        if "rows" in got:
            ri = _int(got["rows"])
            if eid not in ix["strips"]:
                why.append(f"{eid} rows: {eid} is not a strip, left out")
            elif ri is None or not ROWS_RANGE[0] <= ri <= ROWS_RANGE[1]:
                why.append(f"{eid} rows {got['rows']}: must be a whole number {ROWS_RANGE[0]}-{ROWS_RANGE[1]}, "
                           "left out")
            else:
                out.append(Entry("strips", eid, {"rows": ri}, reason))
        ff: dict = {}
        if "size_mm" in got:
            s = _num(got["size_mm"])
            d = _num((ix["faces"][eid].get("default") or {}).get("size_mm"))
            lo, hi = ((d / SIZE_FACTOR, d * SIZE_FACTOR) if d else (0.01, 1e6))
            if s is None or s <= 0 or not lo <= s <= hi:
                why.append(f"{eid} size_mm {got['size_mm']}: must lie within {lo:.2f}-{hi:.0f} mm, left out")
            else:
                ff["size_mm"] = round(s, 3)
        if "mapped" in got:
            m = got["mapped"]
            if not isinstance(m, bool):
                why.append(f"{eid} mapped {m!r}: must be true or false, left out")
            elif m and not ix["faces"][eid].get("four_sided"):
                why.append(f"{eid} mapped: the face is not four-sided, so it cannot be mapped; left out")
            else:
                ff["mapped"] = m
        for k in ("rings", "ring_mm", "count"):
            if k in got:
                why.append(f"{eid} {k}: not a field of a face, left out")
        if ff:
            out.append(Entry("faces", eid, ff, reason))
        return out, why
    # an edge: a side count, or rows across the strip it is a long edge of
    if "rows" in got:
        ri = _int(got["rows"])
        if eid not in ix["long_of"]:
            why.append(f"{eid} rows: not a long edge of a strip, left out")
        elif ri is None or not ROWS_RANGE[0] <= ri <= ROWS_RANGE[1]:
            why.append(f"{eid} rows {got['rows']}: must be a whole number {ROWS_RANGE[0]}-{ROWS_RANGE[1]}, left out")
        else:
            out.append(Entry("strips", eid, {"rows": ri}, reason))
    if "count" in got:
        ci = _int(got["count"])
        if ci is None or not SIDE_RANGE[0] <= ci <= SIDE_RANGE[1]:
            why.append(f"{eid} count {got['count']}: must be a whole number {SIDE_RANGE[0]}-{SIDE_RANGE[1]}, left out")
        else:
            out.append(Entry("sides", eid, {"count": ci}, reason))
    for k in ("rings", "ring_mm", "size_mm", "mapped"):
        if k in got:
            why.append(f"{eid} {k}: not a field of an edge, left out")
    return out, why


def validate_entries(raw_entries, draft: dict, *, allow_drop: bool = False) -> tuple[list[Entry], list[str]]:
    """The model's entries checked against the draft: (the usable contract entries, what was dropped and why)."""
    ix = draft_index(draft)
    out: list[Entry] = []
    dropped: list[str] = []
    if not isinstance(raw_entries, list):
        return [], ["the entries were not a list"] if raw_entries is not None else []
    for raw in raw_entries:
        if not isinstance(raw, dict):
            dropped.append("an entry that was not an object, left out")
            continue
        es, why = _entry(raw, ix, allow_drop=allow_drop)
        out.extend(es)
        dropped.extend(why)
    return out, dropped


def empty_plan() -> dict:
    return {"holes": {}, "strips": {}, "sides": {}, "faces": {}}


def apply_entries(plan: dict | None, entries: list[Entry]) -> tuple[dict, dict]:
    """The plan with the entries put in (a drop removes the id from every kind); and the reasons by "kind id"."""
    out = copy.deepcopy(plan) if plan else empty_plan()
    for k in ("holes", "strips", "sides", "faces"):
        out.setdefault(k, {})
    reasons: dict[str, str] = {}
    for e in entries:
        if e.drop:
            for k in ("holes", "strips", "sides", "faces"):
                out[k].pop(e.id, None)
            reasons[f"drop {e.id}"] = e.reason
            continue
        out[e.kind].setdefault(e.id, {}).update(e.fields)
        reasons[f"{e.kind} {e.id}"] = e.reason
    return out, reasons


def plan_size(plan: dict | None) -> int:
    return sum(len(v) for v in (plan or {}).values() if isinstance(v, dict))


# ------------------------------------------------------------------------------------------------ the feature table
def _f(x, nd: int = 1) -> str:
    v = _num(x)
    return "?" if v is None else f"{v:.{nd}f}"


def table_text(draft: dict) -> str:
    """The feature table the model reads: holes, strips, faces, and the edges of four-sided faces, each with its
    measurements and the draft's choice. Capped (said when cut)."""
    lines = ["HOLES (id, shape, size, the face it is in, gaps, draft):"]
    holes = draft.get("holes") or []
    for h in holes[:TABLE_HOLES_MAX]:
        d = h.get("default") or {}
        gaps = [f"{_f(h.get('to_edge_mm'))} mm to the part edge" if h.get("to_edge_mm") is not None else "",
                f"{_f(h.get('to_hole_mm'))} mm to the next hole" if h.get("to_hole_mm") is not None else "",
                f"{_f(h.get('to_line_mm'))} mm to a feature line" if h.get("to_line_mm") is not None else ""]
        dft = (f"{d.get('rings', 0)} ring(s) {_f(d.get('ring_mm'))} mm wide, {d.get('count') or '?'} round"
               if d.get("rings") else f"no washer ({d.get('why') or 'no room'})")
        lines.append(f"- {h['id']} {h.get('shape')} {_f(h.get('diameter_mm'))} mm in {h.get('face')}; "
                     + ", ".join(g for g in gaps if g) + f"; draft: {dft}")
    if len(holes) > TABLE_HOLES_MAX:
        lines.append(f"  ({len(holes) - TABLE_HOLES_MAX} more holes not listed)")
    lines.append("STRIPS (narrow four-sided faces: fillets, bends, groove floors):")
    for s in draft.get("strips") or []:
        lines.append(f"- {s['id']} {_f(s.get('width_mm'))} mm wide x {_f(s.get('length_mm'), 0)} mm long, turns "
                     f"{_f(s.get('turn_deg'), 0)} deg; long sides {','.join(s.get('long') or []) or '?'}; ends "
                     f"{','.join(s.get('ends') or []) or '?'}; draft: {(s.get('default') or {}).get('rows')} rows")
    if not draft.get("strips"):
        lines.append("- (none)")
    lines.append("FACES (id, kind, area, four-sided with its sides, draft size and mapped):")
    faces = draft.get("faces") or []
    for f in faces[:TABLE_FACES_MAX]:
        d = f.get("default") or {}
        four = ("four-sided " + "/".join(_f(x, 0) for x in f.get("sides_mm") or []) + " mm"
                if f.get("four_sided") else "not four-sided")
        lines.append(f"- {f['id']} {f.get('kind')} {_f(f.get('area_mm2'), 0)} mm2, {four}; draft: size "
                     f"{_f(d.get('size_mm'), 2)} mm, {'mapped' if d.get('mapped') else 'free'}")
    if len(faces) > TABLE_FACES_MAX:
        lines.append(f"  ({len(faces) - TABLE_FACES_MAX} more faces not listed)")
    four_edges: set[str] = set()
    for f in faces:
        if f.get("four_sided"):
            four_edges.update(f.get("edges") or [])
    edges = [e for e in draft.get("edges") or [] if e["id"] in four_edges]
    lines.append("EDGES of four-sided faces (id, kind, length, its faces, draft segments):")
    for e in edges[:TABLE_EDGES_MAX]:
        lines.append(f"- {e['id']} {e.get('kind')} {_f(e.get('length_mm'))} mm, {'|'.join(e.get('faces') or [])}"
                     f"{', free edge' if e.get('free') else ''}; draft: {(e.get('default') or {}).get('count')}")
    if len(edges) > TABLE_EDGES_MAX:
        lines.append(f"  ({len(edges) - TABLE_EDGES_MAX} more edges not listed)")
    if not edges:
        lines.append("- (none)")
    return "\n".join(lines)


def plan_text(plan: dict | None) -> str:
    if not plan_size(plan):
        return "(empty: the draft everywhere)"
    rows = []
    for kind in ("holes", "strips", "sides", "faces"):
        for k in sorted((plan or {}).get(kind) or {}, key=_id_key):
            rows.append(f"{kind} {k}: {json.dumps(plan[kind][k], sort_keys=True)}")
    return "\n".join(rows)


def _id_key(s: str) -> tuple:
    return (s[:1], int(s[1:]) if s[1:].isdigit() else 0)


def report_text(applied_layout: dict | None) -> str:
    entries = (applied_layout or {}).get("entries") or []
    if not entries:
        return "(no report)"
    aside = (applied_layout or {}).get("set_aside")
    head = (f"NOTE - the plan's own mesh was NOT kept: {aside['why']}. Entries below that read \"the mesher's own "
            "steps set another\" were lost that way, not refused one by one; change what broke that limit (often rings "
            "or rows too narrow for the shortest edge allowed).\n") if aside else ""
    return head + "\n".join(f"- {e.get('kind')} {e.get('id')} {e.get('field')}: {e.get('status')}, wanted {e.get('wanted')}"
                     f" got {e.get('got')}" + (f" - {e['why']}" if e.get("why") else "") for e in entries)


# ------------------------------------------------------------------------------------------------ cameras, pictures
@dataclass
class View:
    name: str                     # whole1..3 | close<k>
    camera: Any                   # shell_ai_pictures.Camera
    ids: list[str]                # the features it shows (close-ups)
    px: int


def _cad_points(disp) -> np.ndarray:
    return np.asarray(disp.cells, dtype=float).reshape(-1, 3) if disp is not None and len(disp.cells) else np.zeros((0, 3))


def _whole_dirs(P: np.ndarray) -> tuple[np.ndarray, list[np.ndarray], float]:
    lo, hi = P.min(axis=0), P.max(axis=0)
    centre = (lo + hi) / 2
    _u, _s, vt = np.linalg.svd(P - P.mean(axis=0), full_matrices=False)
    thin = vt[2] * (1 if vt[2][int(np.argmax(np.abs(vt[2])))] > 0 else -1)
    a = vt[0] * (1 if vt[0][int(np.argmax(np.abs(vt[0])))] > 0 else -1)
    b = vt[1] * (1 if vt[1][int(np.argmax(np.abs(vt[1])))] > 0 else -1)
    return centre, [thin, thin + a + b, thin - a + b], 0.55 * float(np.linalg.norm(hi - lo))


def _u_for(n: np.ndarray) -> np.ndarray:
    u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
    return u / max(float(np.linalg.norm(u)), 1e-300)


def feature_groups(draft: dict, size_mm: float) -> list[dict]:
    """Holes and strips grouped by nearness (single link: gap under 2.5 panel elements or half the larger one's
    size), biggest group first. Each: {"ids", "centre", "half_mm"}."""
    items = []
    for h in draft.get("holes") or []:
        items.append((h["id"], np.asarray(h["at"], dtype=float), 0.5 * float(h.get("diameter_mm") or 0.0)))
    for s in draft.get("strips") or []:
        items.append((s["id"], np.asarray(s["at"], dtype=float),
                      min(0.5 * float(s.get("length_mm") or 0.0), STRIP_HALF_MAX)))
    n = len(items)
    parent = list(range(n))

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i in range(n):
        for j in range(i + 1, n):
            gap = float(np.linalg.norm(items[i][1] - items[j][1])) - items[i][2] - items[j][2]
            if gap <= max(2.5 * size_mm, 0.5 * max(items[i][2], items[j][2])):
                parent[root(i)] = root(j)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(root(i), []).append(i)
    out = []
    for members in groups.values():
        P = np.array([items[i][1] for i in members])
        lo = np.min([items[i][1] - items[i][2] for i in members], axis=0)
        hi = np.max([items[i][1] + items[i][2] for i in members], axis=0)
        c = (lo + hi) / 2
        half = float(max(np.max(np.abs(hi - c)), 1.0))
        out.append({"ids": sorted((items[i][0] for i in members), key=_id_key), "centre": c, "half_mm": half,
                    "n": len(members), "first": float(P[:, 0].min())})
    out.sort(key=lambda g: (-g["n"], _id_key(g["ids"][0])))
    return out


def _median_size(draft: dict) -> float:
    s = [float((f.get("default") or {}).get("size_mm") or 0) for f in draft.get("faces") or []]
    s = [x for x in s if x > 0]
    return float(np.median(s)) if s else 5.0


def views(disp, draft: dict, close_ups: int = CLOSE_UPS) -> list[View]:
    """The cameras: three whole views (down the part's thinnest direction and two corners), then a close-up looking
    down the CAD's normal at each of the biggest feature groups. Chosen by code, never by the model."""
    from meshpipeline.engines.shell_ai_pictures import Camera
    P = _cad_points(disp)
    if not len(P):
        return []
    centre, dirs, half = _whole_dirs(P)
    out = []
    for k, d in enumerate(dirs):
        n = d / max(float(np.linalg.norm(d)), 1e-300)
        out.append(View(f"whole{k + 1}", Camera(tuple(map(float, centre)), tuple(map(float, n)),
                                                tuple(map(float, _u_for(n))), half, None), [], WHOLE_PX))
    size = _median_size(draft)
    cells = np.asarray(disp.cells, dtype=float).reshape(-1, 4, 3).mean(axis=1)
    nor = np.asarray(disp.cell_normals, dtype=float)
    for k, g in enumerate(feature_groups(draft, size)[:max(0, close_ups)]):
        c = g["centre"]
        h = min(g["half_mm"] + 2.5 * size, half)
        near = np.linalg.norm(cells - c, axis=1) <= max(h, 2.0 * size)
        nn = nor[near] if near.any() else nor[np.argsort(np.linalg.norm(cells - c, axis=1))[:20]]
        ref = nn[0]
        nn = np.where((nn @ ref)[:, None] < 0, -nn, nn)
        n = nn.mean(axis=0)
        n = n / max(float(np.linalg.norm(n)), 1e-300) if np.linalg.norm(n) > 1e-9 else dirs[0]
        out.append(View(f"close{k + 1}", Camera(tuple(map(float, c)), tuple(map(float, n)),
                                                tuple(map(float, _u_for(n))), float(h), 1.2 * float(h) + 2.0),
                        g["ids"], CLOSE_PX))
    return out


#: label colours: holes, strips, faces, edges
MARK_RGB = {"H": "#2f6b3a", "S": "#24476b", "F": "#6b6b6b", "E": "#8b1a1a"}


def marks(draft: dict, view: View) -> list[tuple]:
    """The ids drawn at their anchors: holes and strips everywhere; on close-ups also the four-sided faces and the
    edges of four-sided faces and strips that lie in the picture."""
    strips = {s["id"] for s in draft.get("strips") or []}
    out = [(h["at"], h["id"], MARK_RGB["H"]) for h in draft.get("holes") or []]
    out += [(s["at"], s["id"], MARK_RGB["S"]) for s in draft.get("strips") or []]
    if view.name.startswith("close"):
        c, u, v, _n = view.camera.basis()
        half = view.camera.half_mm

        def inside(p) -> bool:
            q = np.asarray(p, dtype=float) - c
            return abs(float(q @ u)) <= 0.95 * half and abs(float(q @ v)) <= 0.95 * half

        four = [f for f in draft.get("faces") or [] if f.get("four_sided") and f["id"] not in strips]
        out += [(f["at"], f["id"], MARK_RGB["F"]) for f in four if inside(f["at"])]
        want = {e for f in draft.get("faces") or [] if f.get("four_sided") for e in f.get("edges") or []}
        hole_e = {e for h in draft.get("holes") or [] for e in h.get("edges") or []}
        es = [e for e in draft.get("edges") or [] if e["id"] in want and e["id"] not in hole_e and inside(e["at"])]
        es.sort(key=lambda e: float(np.linalg.norm(np.asarray(e["at"], dtype=float) - c)))
        out += [(e["at"], e["id"], MARK_RGB["E"]) for e in es[:40]]
    return out


def render_cad_marked(disp, view: View, mk: list[tuple], label: str) -> bytes:
    """The mid-surface seen by the view's camera (shell_ai_pictures.render_cad's drawing) with the ids drawn."""
    from meshpipeline.engines import shell_ai_pictures as P
    cam = view.camera
    try:
        from matplotlib.collections import LineCollection, PolyCollection
        _c, _u, _v, n = cam.basis()
        fig, ax = P._figure(view.px)
        ax.set_xlim(-cam.half_mm, cam.half_mm)
        ax.set_ylim(-cam.half_mm, cam.half_mm)
        if len(disp.cells):
            C = disp.cells.mean(axis=1)
            C2, depth = P._project(C, cam)
            keep = np.flatnonzero(P._visible(C2, depth, cam))
            order = sorted(keep.tolist(), key=lambda i: (round(float(depth[i]), 6), i))
            cols = P._shade(P.CAD_RGB, disp.cell_normals[order], n) if order else np.zeros((0, 3))
            polys = [P._project(disp.cells[i], cam)[0] for i in order]
            ax.add_collection(PolyCollection(polys, facecolors=cols, edgecolors=cols, linewidths=0.3))
        segs = []
        for Q in disp.curves:
            Q2, d = P._project(Q, cam)
            ok = (cam.depth_mm is None) | (np.abs(d) <= (cam.depth_mm or 0))
            for a in range(len(Q2) - 1):
                if ok[a] and ok[a + 1]:
                    segs.append(Q2[a:a + 2])
        if segs:
            ax.add_collection(LineCollection(segs, colors=P.CAD_EDGE_RGB, linewidths=1.4))
        for xyz, text, colour in mk:
            M2, d = P._project(np.asarray([xyz], dtype=float), cam)
            if abs(M2[0, 0]) > cam.half_mm or abs(M2[0, 1]) > cam.half_mm:
                continue
            if cam.depth_mm is not None and abs(float(d[0])) > cam.depth_mm:
                continue
            ax.text(float(M2[0, 0]), float(M2[0, 1]), text, fontsize=9 if text[0] == "E" else 10, color="white",
                    ha="center", va="center", zorder=8,
                    bbox={"facecolor": colour, "edgecolor": "none", "alpha": 0.85, "pad": 1.2})
        P._scale_bar(ax, cam)
        P._label(ax, cam, label)
        return P._png(fig)
    except Exception:  # noqa: BLE001 - a picture that cannot be made is left out
        logger.warning("AI plan: a mid-surface picture could not be made", exc_info=True)
        return b""


def scaled_display(disp, mm: float):
    """The CAD display in millimetres (the mid-surface may be in another unit)."""
    if disp is None or abs(mm - 1.0) < 1e-12:
        return disp
    from meshpipeline.engines.shell_ai_pictures import CadDisplay
    return CadDisplay(cells=np.asarray(disp.cells) * mm, cell_normals=disp.cell_normals,
                      curves=[np.asarray(c) * mm for c in disp.curves])


def plan_pictures(disp, draft: dict, vs: list[View]) -> list[tuple[str, bytes]]:
    """AIPLAN-1's pictures: the mid-surface from each view, ids drawn (caption, png)."""
    out = []
    for v in vs:
        cap = (f"{v.name}: the whole mid-surface" if v.name.startswith("whole")
               else f"{v.name}: close-up of {', '.join(v.ids)}")
        png = render_cad_marked(disp, v, marks(draft, v), v.name)
        if png:
            out.append((cap, png))
    return out


def result_pictures(base_mesh, mesh, disp, draft: dict, vs: list[View], *, knots_base=None, knots=None,
                    tag: str = "plan") -> list[tuple[str, bytes]]:
    """AIPLAN-2's pictures: each view on the no-plan mesh (left) and the plan's mesh (right), ids drawn."""
    from meshpipeline.engines import shell_ai_pictures as P
    out = []
    for v in vs:
        mk = marks(draft, v)
        a = P.render_mesh(base_mesh, v.camera, knots=knots_base, cad=disp, label=f"{v.name}: no plan",
                          px=v.px, marks=mk)
        b = P.render_mesh(mesh, v.camera, knots=knots, cad=disp, label=f"{v.name}: {tag}", px=v.px, marks=mk)
        png = P.side_by_side(a, b)
        if png:
            cap = (f"{v.name}: the whole part" if v.name.startswith("whole")
                   else f"{v.name}: close-up of {', '.join(v.ids)}")
            out.append((cap + " - LEFT no plan, RIGHT " + tag, png))
    return out


# ------------------------------------------------------------------------------------------------ measures
def measure(mesh, cad=None, draft: dict | None = None) -> tuple[dict, np.ndarray]:
    """The figures a plan mesh is judged by: elements, triangles, knot nodes (irregular inside nodes), elements past
    Nastran's limits, size jumps (neighbours over shell_ai_find.SIZE_JUMP apart), holes without a full quad ring
    (named by the draft's ids where the hole is found). Also the knot nodes (for the pictures)."""
    from meshpipeline.engines import shell_ai_find as F
    f = F.find(mesh, cad=cad)
    s = f.summary
    conn = F.conn_of(mesh)
    _C, _N, A = F.element_geometry(mesh, conn)
    h = np.sqrt(np.maximum(np.asarray(A, dtype=float), 1e-300))
    jumps = 0
    for _e, els in F._edges(conn).items():
        if len(els) == 2:
            a, b = h[els[0]], h[els[1]]
            if max(a, b) > F.SIZE_JUMP * min(a, b):
                jumps += 1
    no_rings = []
    holes = {x.label: x for x in f.holes}
    for lab in s.get("holes_without_rings") or []:
        x = holes.get(lab)
        name = lab
        if x is not None and draft:
            c = np.asarray(x.centre, dtype=float)
            best = min(draft.get("holes") or [], default=None,
                       key=lambda d: float(np.linalg.norm(np.asarray(d["at"], dtype=float) - c)))
            if best is not None and float(np.linalg.norm(np.asarray(best["at"], dtype=float) - c)) <= \
                    max(0.75 * float(best.get("diameter_mm") or 0), 0.5 * x.across_mm, 0.5):
                name = best["id"]
        no_rings.append(name)
    m = {"elements": int(s["elements"]), "trias": int(s["trias"]), "knots": int(s["irregular_inside_nodes"]),
         "knot_groups": int(s["knots"]), "past": int(s["nastran_past"]), "size_jumps": int(jumps),
         "holes": int(s.get("holes", 0)), "holes_without_rings": sorted(no_rings, key=_id_key)}
    return m, np.flatnonzero(f.irregular)


def measures_words(m: dict) -> str:
    nr = m.get("holes_without_rings") or []
    return (f"{m['elements']} elements, {m['trias']} triangles, {m['knots']} knot nodes, {m['past']} past Nastran's "
            f"limits, {m['size_jumps']} size jumps, {len(nr)} of {m['holes']} holes without a full quad ring"
            + (f" ({', '.join(nr[:12])}{', ...' if len(nr) > 12 else ''})" if nr else ""))


def _soft(m: dict) -> float:
    return float(m["trias"]) + float(m["knots"]) + 0.5 * float(m["size_jumps"])


def keep_best(base: dict, tries: list[dict]) -> tuple[dict, str]:
    """AIPLAN-3: the mesh to deliver. base: {"label", "measures"}; tries: {"label", "measures", "verdict", "good"}.
    A plan mesh is kept only when it is no worse than the no-plan mesh on the hard figures (past Nastran's limits,
    holes without rings), not worse by more than a tenth on triangles + knots + size jumps, and the model's look is
    better (or same with better figures). Of those: better look first, then good by eye, then the figures."""
    m0 = base["measures"]
    ok = []
    out: list[str] = []
    for i, t in enumerate(tries):
        m = t.get("measures")
        lab = t.get("label", f"plan {i + 1}")
        if not m:
            out.append(f"{lab}: not measured")
            continue
        if m["past"] > m0["past"]:
            out.append(f"{lab}: more elements past Nastran's limits")
            continue
        if len(m["holes_without_rings"]) > len(m0["holes_without_rings"]):
            out.append(f"{lab}: more holes without a full ring "
                       f"({len(m['holes_without_rings'])} against {len(m0['holes_without_rings'])})")
            continue
        if _soft(m) > 1.1 * _soft(m0) + 2.0:
            out.append(f"{lab}: more triangles, knots and size jumps")
            continue
        v = t.get("verdict")
        if v == "better" or (v == "same" and _soft(m) < _soft(m0)):
            ok.append((0 if v == "better" else 1, 0 if t.get("good") else 1, _soft(m), i, t))
        else:
            out.append(f"{lab}: the model's look said {v or 'nothing'}")
    if not ok:
        return base, (("the mesh with no plan is kept: " + "; ".join(out)) if tries else "no plan mesh was made")
    ok.sort(key=lambda x: x[:4])
    best = ok[0][4]
    return best, (f"{best['label']}: the model's look said {best.get('verdict')}"
                  f"{' and good by eye' if best.get('good') else ''}; {measures_words(best['measures'])} against "
                  f"{measures_words(m0)} with no plan")


def cost_usd(usage, provider: str = "anthropic", model: str = "claude-opus-5-5") -> float | None:
    """The model spend of the loop's rounds from the declared price table (None when the model is not priced)."""
    try:
        from meshpipeline.adapters.inference_telemetry.pricing import _declared_price
        p = _declared_price(provider, model)
    except Exception:  # noqa: BLE001
        p = None
    if not p:
        return None
    pin, pout, pcache = p
    cached = int(getattr(usage, "cached_input_tokens", 0) or 0)
    fresh = max(0, int(getattr(usage, "input_tokens", 0) or 0) - cached)
    return round((fresh * pin + cached * pcache + int(getattr(usage, "output_tokens", 0) or 0) * pout) / 1e6, 4)


# ------------------------------------------------------------------------------------------------ the calls
def _default_call() -> Call:
    from meshpipeline.contracts import model_inference as llm_router
    return llm_router.call_reviewer_with_tools


def _content(text: str, pictures: list[tuple[str, bytes]], sheets: tuple[str, ...] | None, examples: bool
             ) -> list[dict]:
    from meshpipeline.engines import shell_ai_decide as D
    content: list[dict] = [{"type": "text", "text": text}]
    for cap, png in pictures:
        content.append({"type": "text", "text": cap})
        content.append(D._image(png))
    if examples:
        content.extend(D._reference_content(True, sheets))
    return content


def _themes(draft: dict) -> tuple[str, ...]:
    out = ["core"]
    if draft.get("holes"):
        out.append("holes")
    if draft.get("strips") or len(draft.get("faces") or []) > 1:
        out.append("joins")
    return tuple(out)


async def _ask(messages: list[dict], tool: dict, name: str, usage, call: Call | None, job_id: str, user_id: str
               ) -> tuple[dict | None, str, str]:
    from meshpipeline.engines import shell_ai_decide as D
    try:
        r = await (call or _default_call())(messages=messages, tools=[tool], job_id=job_id, user_id=user_id)
    except Exception as exc:  # noqa: BLE001 - the model being down is never fatal
        logger.warning("AI plan: the %s call failed: %s", name, exc)
        r = None
    source = usage.add(r)
    raw, text = D._answer(r, name)
    return raw, text, source


def limits_text(requirements: dict | None) -> str:
    """The user's sizes and element limits in words (a plan mesh past an outer limit is set aside by the mesher)."""
    r = requirements or {}
    s = r.get("sizes") or {}
    parts = [f"{k.replace('_', ' ')} {s[k]:g}" for k in ("global_mm", "min_edge_mm", "max_edge_mm")
             if isinstance(s.get(k), (int, float))]
    lim = [" ".join(str(x.get("quote") or "").split())[:120] for x in r.get("limits") or [] if isinstance(x, dict)]
    if not parts and not lim:
        return "THE USER'S LIMITS: (none given)"
    return ("THE USER'S LIMITS (a plan mesh with any element past an outer limit is set aside by the mesher and the "
            "plan is lost): " + "; ".join(parts + [x for x in lim if x]))


async def write_plan(*, draft: dict, pictures: list[tuple[str, bytes]], user_words: str, geometry: str, usage,
                     call: Call | None = None, examples: bool = True, job_id: str = "", user_id: str = "",
                     requirements: dict | None = None) -> Answer:
    """AIPLAN-1: the model's plan for the whole part, validated against the draft. No usable answer: plan None."""
    text = "\n".join([key_line(geometry, "plan"), "THE FEATURE TABLE", table_text(draft), limits_text(requirements),
                      "The user's words about the mesh: " + (user_words.strip() if user_words and user_words.strip()
                                                              else "(none)")])
    messages = [{"role": "system", "content": prompt_text("plan")},
                {"role": "user", "content": _content(text, pictures, ("holes",) if draft.get("holes") else ("core",),
                                                     examples)}]
    raw, rtext, source = await _ask(messages, WRITE_SCHEMA, "write_plan", usage, call, job_id, user_id)
    if not isinstance(raw, dict):
        return Answer(source if source == "failed" else "failed", None, {}, ["the model gave no usable plan"],
                      raw=rtext[:2000])
    entries, dropped = validate_entries(raw.get("entries"), draft)
    plan, reasons = apply_entries(None, entries)
    groups = [{"ids": [str(x).upper() for x in (g.get("ids") or [])][:80], "how": " ".join(str(g.get("how", "")).split())[:200]}
              for g in raw.get("groups") or [] if isinstance(g, dict)]
    return Answer(source, plan, reasons, dropped, summary=" ".join(str(raw.get("summary", "")).split())[:600],
                  groups=groups, raw=rtext[:4000])


async def review(*, draft: dict, plan: dict, report: dict | None, base_measures: dict, measures: dict,
                 pictures: list[tuple[str, bytes]], user_words: str, geometry: str, usage, history: list[str],
                 last: bool = False, call: Call | None = None, examples: bool = True, job_id: str = "",
                 user_id: str = "", requirements: dict | None = None) -> Answer:
    """AIPLAN-2: the model's look at a plan mesh against the no-plan mesh, and its changes for the next try.
    No usable answer: verdict "" (the plan mesh is then not kept on the model's word)."""
    text = "\n".join([
        key_line(geometry, "review"), "THE FEATURE TABLE", table_text(draft), limits_text(requirements),
        "YOUR PLAN AS MESHED", plan_text(plan),
        "THE MESHER'S REPORT ON EACH ENTRY", report_text(report),
        "MEASURED: no plan: " + measures_words(base_measures), "MEASURED: with your plan: " + measures_words(measures),
        *(["EARLIER TRIES: " + "; ".join(history)] if history else []),
        "The user's words about the mesh: " + (user_words.strip() if user_words and user_words.strip() else "(none)"),
        *(["This is the last look: give the verdict, good and problems; changes will not be meshed."] if last else [])])
    messages = [{"role": "system", "content": prompt_text("review")},
                {"role": "user", "content": _content(text, pictures, _themes(draft), examples)}]
    raw, rtext, source = await _ask(messages, REVIEW_SCHEMA, "review", usage, call, job_id, user_id)
    if not isinstance(raw, dict):
        return Answer(source if source == "failed" else "failed", None, {}, ["the model gave no usable look"],
                      raw=rtext[:2000])
    v = str(raw.get("verdict", "")).strip().lower()
    verdict = v if v in ("better", "same", "worse") else ""
    good = raw.get("good") if isinstance(raw.get("good"), bool) else None
    entries, dropped = validate_entries(raw.get("entries") or [], draft, allow_drop=True)
    new, reasons = apply_entries(plan, entries)
    probs = [" ".join(str(p).split())[:300] for p in raw.get("problems") or [] if str(p).strip()][:20]
    return Answer(source, new, reasons, dropped, summary=" ".join(str(raw.get("reason", "")).split())[:600],
                  verdict=verdict, good=good, problems=probs, changes=len(entries), raw=rtext[:4000])


# ------------------------------------------------------------------------------------------------ the loop
MeshFn = Callable[[dict | None], tuple[Any, dict]]


@dataclass
class Result:
    mesh: Any
    applied: dict
    kept: str                     # "no plan" | "plan 1" | "plan 2" | ...
    why: str
    plan: dict | None             # the plan of the kept mesh (None: no plan)
    log: dict


async def run(*, mesh_fn: MeshFn, brep: str | Path, record: dict, requirements: dict | None, user_words: str,
              geometry: str, mm_per_unit: float = 1.0, settings: PlanSettings | None = None,
              call: Call | None = None, base: tuple[Any, dict] | None = None, out_dir: str | Path | None = None,
              job_id: str = "", user_id: str = "") -> Result:
    """AIPLAN-4: the whole loop in one process (module notes). mesh_fn(plan) meshes the part with the plan (None: no
    plan) and returns (mesh in mm, applied); `base` is the no-plan mesh when the caller already has it."""
    from meshpipeline.engines import shell_ai_decide as D
    s = settings or PlanSettings()
    t0 = time.monotonic()
    usage = D.Usage()
    log: dict = {"rule": RULE_LOOP, "events": [], "stop": "", "kept": "no plan"}
    out = Path(out_dir) if out_dir else None
    if out:
        out.mkdir(parents=True, exist_ok=True)

    def left() -> float:
        return s.budget_s - (time.monotonic() - t0)

    def calls_left() -> int:
        return s.max_calls - (usage.asked + usage.replayed + usage.failed)

    def finish(res_mesh, res_applied, kept: str, why: str, plan) -> Result:
        log.update(kept=kept, why=why, seconds=round(time.monotonic() - t0, 1), model=usage.as_dict(),
                   cost_usd=cost_usd(usage))
        if out:
            (out / "ai_plan_log.json").write_text(json.dumps(log, indent=1, default=str))
        return Result(res_mesh, res_applied, kept, why, plan, log)

    try:
        base_mesh, base_applied = base if base is not None else mesh_fn(None)
    except Exception as exc:  # noqa: BLE001 - the caller's own mesh failing is the caller's to report
        raise RuntimeError(f"the mesh with no plan failed: {exc}") from exc
    try:
        from meshpipeline.engines.gmsh import shell_layout as SL
        from meshpipeline.engines.gmsh import shell_region_tools as RT
        from meshpipeline.engines.shell_ai_pictures import cad_display
        draft = SL.describe_layout(brep, record, requirements, mm_per_unit)
        cad = RT.MidSurface(brep)
        disp = scaled_display(cad_display(cad), float(mm_per_unit))
        vs = views(disp, draft, s.close_ups)
        m0, k0 = measure(base_mesh, cad=cad, draft=draft)
        log.update(base=m0, draft_counts={k: len(draft.get(k) or []) for k in ("faces", "edges", "holes", "strips")})
        pics = plan_pictures(disp, draft, vs)
        ans = await write_plan(draft=draft, pictures=pics, user_words=user_words, geometry=geometry, usage=usage,
                               call=call, examples=s.examples, job_id=job_id, user_id=user_id,
                               requirements=requirements)
        log["events"].append({"step": "plan", "source": ans.source, "plan": ans.plan, "reasons": ans.reasons,
                              "dropped": ans.dropped, "groups": ans.groups, "summary": ans.summary})
        if not plan_size(ans.plan):
            log["stop"] = "the model gave no usable plan" if ans.plan is None else "the model kept the draft"
            return finish(base_mesh, base_applied, "no plan", log["stop"] + "; the mesh with no plan is delivered",
                          None)
        tries: list[dict] = []
        meshes: dict[str, tuple] = {}
        plan = ans.plan
        history: list[str] = []
        seen = {json.dumps(plan, sort_keys=True)}
        for k in range(1, s.rounds + 2):
            if left() <= 0:
                log["stop"] = "out of time"
                break
            label = f"plan {k}"
            try:
                mesh, applied = mesh_fn(plan)
                m, kn = measure(mesh, cad=cad, draft=draft)
            except Exception as exc:  # noqa: BLE001 - one failed try ends the tries, never the run
                logger.warning("AI plan: %s could not be meshed: %s", label, exc)
                log["events"].append({"step": "mesh", "label": label, "failed": f"{type(exc).__name__}: {exc}"[:300]})
                log["stop"] = f"{label} could not be meshed"
                break
            meshes[label] = (mesh, applied, plan)
            t = {"label": label, "plan": plan, "measures": m, "report": (applied or {}).get("layout"),
                 "verdict": "", "good": None}
            tries.append(t)
            if calls_left() <= 0:
                log["stop"] = "no model calls left for a look"
                break
            last = k == s.rounds + 1 or calls_left() <= 1
            rp = result_pictures(base_mesh, mesh, disp, draft, vs, knots_base=k0, knots=kn, tag=label)
            rv = await review(draft=draft, plan=plan, report=t["report"], base_measures=m0, measures=m, pictures=rp,
                              user_words=user_words, geometry=geometry, usage=usage, history=history, last=last,
                              call=call, examples=s.examples, job_id=job_id, user_id=user_id,
                              requirements=requirements)
            t.update(verdict=rv.verdict, good=rv.good, problems=rv.problems, look=rv.summary, source=rv.source)
            log["events"].append({"step": "review", "label": label, "source": rv.source, "verdict": rv.verdict,
                                  "good": rv.good, "problems": rv.problems, "reason": rv.summary,
                                  "changes": rv.changes, "dropped": rv.dropped, "reasons": rv.reasons,
                                  "measures": m, "report": t["report"]})
            history.append(f"{label}: {rv.verdict or 'no look'}, {measures_words(m)}")
            if rv.source == "failed":
                log["stop"] = "the model's look failed"
                break
            if last:
                log["stop"] = "rounds done"
                break
            new = rv.plan
            key = json.dumps(new, sort_keys=True) if new is not None else ""
            if not rv.changes or new is None or key in seen or not plan_size(new):
                log["stop"] = "the model asked for no new change"
                break
            seen.add(key)
            plan = new
        best, why = keep_best({"label": "no plan", "measures": m0}, tries)
        if best["label"] == "no plan":
            return finish(base_mesh, base_applied, "no plan", why, None)
        mesh, applied, plan = meshes[best["label"]]
        return finish(mesh, applied, best["label"], why, plan)
    except Exception as exc:  # noqa: BLE001 - any failure: the no-plan mesh, said plainly
        logger.warning("AI plan: the loop stopped: %s", exc, exc_info=True)
        log["stop"] = f"the plan loop failed ({type(exc).__name__}: {str(exc)[:200]})"
        return finish(base_mesh, base_applied, "no plan", log["stop"] + "; the mesh with no plan is delivered", None)
