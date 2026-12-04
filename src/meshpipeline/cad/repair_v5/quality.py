# Responsibility: v5's low_quality DETECTORS (step 10, lever 4): turn the `v5_quality_facts` measurement into faults
#                 (small edge, small face, sliver, tiny/floating solid) sized against the shipped mesh, put them on
#                 the loop's defects as the cause + aim + op parameters, and make layer 1's SOFT small_face/small_edge
#                 findings defects of their own. Plus the re-measurement the local check uses for those.
# Owns: the thresholds (`E_OF_H` ... - PROVISIONAL), `QualityFault`, `faults_of`, `attach_quality`, `measure`,
#       `still_there`; and the CURVED-STRIP aim for a low_quality defect with nothing small at its worst elements
#       (`strip_of`, `attach_strips`, `measure_strips`, `strip_points`).
# Boundaries: pure except `measure` (one kernel call through the pool). The kernel half is `quality_kernel.py`; the
#             ops are `repair_v4/ops/quality.py` (+ remove_small, refit_cluster, fuse, split_by_proximity); the class
#             menu rows are `loop.CLASS_REPAIRS`; `seq.params_for` reads the parameters this module writes on the cause.
"""low_quality: what is small, measured against the mesh that will be made of it.

THRESHOLDS (Cubit's rule, owner decision 2026-11-24 lever 4): `e` = `E_OF_H` x the shipped element size `h`.
- a SMALL EDGE is shorter than `e`;
- a SMALL FACE has an area under `e^2`;
- a SLIVER (narrow region) is a face whose inertia width - how far apart its two long boundary curves are - is
  under `e`;
- a SMALL SOLID keeps under `TINY_SOLID_FRACTION` of the part's volume; FLOATING when it touches no other solid.
All four constants are PROVISIONAL: named here, to be calibrated on the dev set's low_quality defects.

WHERE A FAULT BECOMES A DEFECT. Clean = valid + meshes, so a small entity nothing fails on is not broken. Two ways in:
1. a `low_quality` defect (a mesher's low_quality/inverted_elements, or a sliver site) whose faces carry a fault:
   the fault is its CAUSE (the most severe one: smallest against its threshold), and its KIND picks the rule seed;
2. layer 1's SOFT small_face/small_edge findings (step 2's gap: the loop built defects from HARD codes only, so the
   class rows for them never fired): each soft entity the detector also measures under `e` is a low_quality
   VALIDITY defect, up to `MAX_SOFT_PER_KIND` per kind, smallest first. Its local check re-measures (`still_there`).

RULE SEEDS by kind (the merge is a real topology edit, the deviation measured by the op):
- sliver -> `merge_sliver` into the neighbour it continues most smoothly into; a sliver meeting every neighbour
  above `FEATURE_ANGLE_DEG` is a FEATURE (a chamfer) and is protected - unless it is the wall of a STEP between two
  parallel faces, lower than `e`: then the wall and the smaller side go (the step collapsed); deviation limit `e`;
  menu: `refit_cluster` on sliver + that neighbour under the same deviation limit, `remove_small`, split;
- small face -> `merge_sliver` (no feature protection: a face small both ways moves the part by less than its size);
- small edge -> `collapse_edge` (its two vertices become one, the edges that met it and the faces round it move to
  meet there: the edge is removed, never hidden in a tolerance); menu: `remove_small`, split;
- small solid -> `fuse` it into the solid it touches; floating -> `drop_solid` (the loss guard judges it).
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Any

from meshpipeline.cad.repair_v4.local_verify import Defect
from meshpipeline.cad.repair_v4.types import Site, StableId

#: e = this x the shipped element size (Cubit: a tenth of the element size). PROVISIONAL
E_OF_H = 0.1
#: a solid under this share of the part's volume is small. PROVISIONAL
TINY_SOLID_FRACTION = 1e-3
#: a sliver whose every neighbour meets it above this dihedral (deg) is a feature, not a sliver. PROVISIONAL
FEATURE_ANGLE_DEG = 30.0
#: the merge's deviation limit, x e. PROVISIONAL
MERGE_DEVIATION_OF_E = 1.0
#: layer 1's soft findings made defects, per kind (small_face, small_edge), smallest first. PROVISIONAL
MAX_SOFT_PER_KIND = 4
#: remove_small / collapse_edge must clear the entity's own measured size (the measurement's rounding)
SIZE_MARGIN = 1.05
#: a low_quality defect aims at most this many faults of its cause's kind at its site (worst first). PROVISIONAL
MAX_AIM = 4
#: ...and only those at most this many times the worst one's size (ratio to e). The op is sized by the LARGEST aimed
#: fault (`max_length_mm` / `max_width_mm`), so one rider 17x the worst made the whole repair a different one: on the
#: shaft housing (f9501251fb30 B7) the site's 0.067 mm edges rode with a 1.13 mm one, collapse_edge was sized
#: 1.19 mm, moved the part 1.13 mm, took 485 s and left the failure; the 0.067 mm and 0.199 mm edges collapsed
#: alone (0.2 mm moved) took gmsh_prod on that body from SICN 0.0019 to a pass. PROVISIONAL
RIDE_ALONG_OF_WORST = 4.0
MULTI_KINDS = ("small_edge", "small_face", "sliver")
#: no feature protection (merge_sliver's `feature_deg` for a small face)
NO_PROTECTION_DEG = 180.0

LOW_QUALITY = "low_quality"
#: fault kinds; `kind` on a defect's cause, which picks its class-menu row (`loop.CLASS_REPAIRS["low_quality:<kind>"]`)
KINDS = ("small_edge", "small_face", "sliver", "tiny_solid", "floating_solid")
#: layer 1's soft code -> the fault kinds that confirm it
SOFT_KINDS = {"small_face": ("small_face", "sliver"), "small_edge": ("small_edge",)}
SOFT_CODES = frozenset(SOFT_KINDS)
#: the defect id prefix of a soft-finding defect (no site: the detector located it)
SOFT_ID = "Q@"


def e_of(h_mm: float) -> float:
    return E_OF_H * h_mm


@dataclass(frozen=True)
class QualityFault:
    kind: str
    #: the entity the repair aims at (an edge, a face, a body), stable id
    entity: StableId
    #: how far under its threshold, as measured / threshold (smaller = worse); the cause ranking
    ratio: float
    why: str
    #: the faces it sits on (an edge's two faces, a face itself, a solid's none) - what a located failure meets
    faces: tuple[StableId, ...] = ()
    #: the solid it is part of (faces) or is (solids)
    body: StableId | None = None
    measured: dict = field(default_factory=dict)
    #: what the class's ops take, from this measurement (`seq.params_for` reads them off the cause)
    params: dict = field(default_factory=dict)


#: THE SLIVER LADDER, one for every sliver cause (low_quality's sliver and small face, facet_crossing_local's sliver):
#: merge the face into the neighbour it continues into (its neighbours extended over it, the deviation measured);
#: remove it (defeaturing, else ShapeFix_FixSmallFace's strip/spot collapse, and its small edges by
#: ShapeFix_Wireframe); defeature it at the located faces; collapse its short ends; refine a close pair's facets;
#: refit it with that neighbour as one surface. A rung the cause cannot size is an explicit NoParameters in the match
#: log, never a silent omission. AT MOST `tournament.MAX_ENTRANTS` (6) rungs, in the order the paired subset run
#: (sliver_all, REF b5a2c0f69) found them surviving on sliver defects - merge 14, remove_small 12, defeature 12,
#: collapse (ends) a few, split_by_proximity 1, refit_cluster 1 - so the largest parts (3 entrants) get the three that
#: earned it; unify_same_domain (1 survivor in 46, 0 on the crossing strips) is left out.
#: split_turn (fourth) replaces split_by_proximity (1 survivor in 46; on the shaft housing it came back NoParameters,
#: "needs a measured gap", and still took an entrant slot). A CURVED strip narrower than a quarter element - a long
#: fillet - is a sliver by width, and its facets cross because the mesher spans its turn with one chord, not because
#: it is thin: on f9501251fb30's housing alone the 3.175 mm fillets F370/F376 (5 mm wide, 64 mm long) failed
#: gmsh_default with overlapping facets, split_turn at 30 deg cleared them, merge_sliver/defeature handed them back.
#: It is a pure split (nothing moves) aimed only at a facet_crossing_local cause's measured curved faces
#: (`seq.params_for`): on a low_quality cause it is unaimable and takes no slot.
SLIVER_LADDER: tuple[tuple[str, ...], ...] = (("merge_sliver",), ("remove_small",), ("defeature",), ("split_turn",),
                                              ("collapse_edge",), ("refit_cluster",))


def sliver_params(row: dict, reverse: dict, e: float, *, protect: bool) -> dict:
    """The sliver ladder's parameters for one flagged face (kernel indices in `row`, `reverse`: (prefix, index) ->
    stable id): merge_sliver / refit_cluster / remove_small sizes, the neighbour it merges into, and its ENDS - its
    edges shorter than `e` - for collapse_edge. `e` is the size under which the class calls the face a sliver."""
    near = [n for n in row.get("neighbours") or [] if ("F", int(n["face"])) in reverse]
    smooth = [n for n in near if n.get("dihedral_deg") is not None and n["dihedral_deg"] <= FEATURE_ANGLE_DEG]
    into = max(smooth, key=lambda n: n["shared_mm"]) if smooth else None
    out: dict[str, Any] = {"max_dev_mm": MERGE_DEVIATION_OF_E * e,
                           "feature_deg": FEATURE_ANGLE_DEG if protect else NO_PROTECTION_DEG,
                           "max_width_mm": SIZE_MARGIN * float(row.get("rs_width_mm") or row.get("width_mm") or 0.0),
                           "refit_tol_mm": MERGE_DEVIATION_OF_E * e}
    if into is not None:
        out["neighbour"] = reverse[("F", int(into["face"]))]
        out["neighbour_dihedral_deg"] = into["dihedral_deg"]
    else:
        out["protected"] = [n.get("dihedral_deg") for n in near]
    ends = [(reverse[("E", int(j))], float(length)) for j, length in row.get("short_edges") or []
            if 0 < float(length) < e and ("E", int(j)) in reverse]
    if ends:
        out["ends"] = [sid for sid, _ in ends]
        out["max_length_mm"] = SIZE_MARGIN * max(length for _, length in ends)
    return out


#: the name narrow.py (round 2 fix E) calls it by
_merge_params = sliver_params


def faults_of(facts: dict, reverse: dict[tuple[str, int], StableId], *, h_mm: float) -> list[QualityFault]:
    """The low_quality faults in one `v5_quality_facts` answer, as stable ids (`reverse`: (prefix, index) -> id).
    Pure. An entity the reverse index cannot place is skipped (never guessed)."""
    e = float(facts.get("e_mm") or e_of(h_mm))
    out: list[QualityFault] = []

    def face(i: Any) -> StableId | None:
        return reverse.get(("F", int(i)))

    def body(i: Any) -> StableId | None:
        return reverse.get(("B", int(i))) if i else None

    for row in facts.get("small_edges") or []:
        sid = reverse.get(("E", int(row["edge"])))
        if sid is None:
            continue
        length = float(row["length_mm"])
        out.append(QualityFault(
            "small_edge", sid, length / e, f"edge {sid} is {length:.4g} mm long, under e = {e:.4g} mm",
            faces=tuple(f for f in (face(i) for i in row.get("faces") or []) if f),
            measured={"length_mm": length, "e_mm": e, "dihedral_deg": row.get("dihedral_deg")},
            params={"max_length_mm": SIZE_MARGIN * length, "max_width_mm": SIZE_MARGIN * length}))
    for kind, key in (("small_face", "small_faces"), ("sliver", "narrow_faces")):
        for row in facts.get(key) or []:
            sid = face(row["face"])
            if sid is None:
                continue
            area, width = float(row["area_mm2"]), float(row["width_mm"])
            ratio = area / (e * e) if kind == "small_face" else width / e
            why = (f"face {sid} has {area:.4g} mm2, under e^2 = {e * e:.4g} mm2" if kind == "small_face" else
                   f"face {sid} is {width:.4g} mm wide, under e = {e:.4g} mm (a sliver)")
            out.append(QualityFault(kind, sid, ratio, why, faces=(sid,), body=body(row.get("solid")),
                                    measured={"area_mm2": area, "width_mm": width, "e_mm": e,
                                              "neighbours": (row.get("neighbours") or [])[:4]},
                                    params=sliver_params(row, reverse, e, protect=kind == "sliver")))
    total = facts.get("part_volume")
    for row in facts.get("solid_volumes") or []:
        sid = body(row["solid"])
        if sid is None or not total:
            continue
        share = float(row["volume_mm3"]) / float(total)
        if share >= TINY_SOLID_FRACTION:
            continue
        touching = bool(row.get("touching"))
        partner = body(row.get("nearest_solid")) if touching else None
        kind = "tiny_solid" if touching and partner else "floating_solid"
        out.append(QualityFault(
            kind, sid, share / TINY_SOLID_FRACTION,
            f"solid {sid} is {share:.3g} of the part (under {TINY_SOLID_FRACTION:g}), "
            + (f"touching {partner}" if partner else f"floating ({row.get('nearest_mm')} mm from the nearest)"),
            body=sid, measured={"share": share, "nearest_mm": row.get("nearest_mm")},
            params={"max_volume_fraction": min(0.1, SIZE_MARGIN * share), **({"partner": partner} if partner else {})}))
    return sorted(out, key=lambda f: (f.ratio, KINDS.index(f.kind), f.entity))


def _cause(fault: QualityFault) -> dict:
    aim = [fault.entity, fault.params["partner"]] if fault.kind == "tiny_solid" else [fault.entity]
    return {"kind": fault.kind, "aim": aim, "fault": fault.measured, "fault_why": fault.why,
            "faces": list(fault.faces), **fault.params}


def _where(defect: Defect, site: Site | None) -> set[StableId]:
    return set(defect.entities) | set(site.entities if site is not None else ())


def attach_quality(defects: list[Defect], faults: list[QualityFault], sites: dict[str, Site], *,
                   soft: dict[StableId, str], site_of: Any, diagonal_mm: float | None = None) -> list[Defect]:
    """`defects` with the low_quality faults put on them, plus the soft-finding defects. Pure.

    - a low_quality defect whose faces (or bodies) carry a fault gets the WORST one as its cause (kind, aim, the
      ops' parameters); one with none keeps the class's general row;
    - each soft entity (`soft`: stable id -> layer-1 code) the detector confirms under `e`, not already taken by a
      defect, becomes a low_quality validity defect (`SOFT_ID<kind>:<entity>`), `MAX_SOFT_PER_KIND` per code."""
    taken: set[StableId] = set()
    out: list[Defect] = []
    for d in defects:
        if d.cls != LOW_QUALITY:
            out.append(d)
            continue
        where = _where(d, site_of(d, sites))
        hit = [f for f in faults if f.entity in where or set(f.faces) & where or (f.body and f.body in where)]
        if not hit:
            out.append(d)
            continue
        pick = hit[0]
        # a short edge that bounds a flagged face is a symptom of that face (a sliver's two ends are short edges):
        # the face is the cause, and merging it takes its edges with it (measured on the injected step, VM)
        pick = next((f for f in hit if f.kind in ("sliver", "small_face") and f.entity in pick.faces), pick)
        taken.add(pick.entity)
        cause = _cause(pick)
        # the mesher's point rarely names ONE entity: the site's other faults of the same kind ride along, worst
        # first (dev, VM: the single worst face was often not the one the element failed at)
        also = [f for f in hit if f.kind == pick.kind and f is not pick and f.kind in MULTI_KINDS
                and f.ratio <= RIDE_ALONG_OF_WORST * max(pick.ratio, 1e-12)][:MAX_AIM - 1]
        if also:
            cause["aim"] = [pick.entity, *(f.entity for f in also)]
            for key in ("max_length_mm", "max_width_mm"):
                if key in cause or any(key in f.params for f in also):
                    cause[key] = max([cause.get(key, 0.0), *(f.params.get(key, 0.0) for f in also)])
            ends = [e for f in (pick, *also) for e in f.params.get("ends") or []]
            if ends:
                cause["ends"] = list(dict.fromkeys(ends))
            taken.update(f.entity for f in also)
        out.append(dataclasses.replace(d, cause={**d.cause, **cause},
                                       rule=f"{d.rule}; measured {pick.kind}: {pick.why}"
                                            + (f" (+{len(also)} more at the site)" if also else "")))
    per_code: dict[str, int] = {}
    for f in faults:
        code = next((c for c, kinds in SOFT_KINDS.items() if f.kind in kinds and soft.get(f.entity) == c), None)
        if code is None or f.entity in taken or per_code.get(code, 0) >= MAX_SOFT_PER_KIND:
            continue
        # the same rule as a mesher defect's above: a soft short edge that bounds a flagged face is a SYMPTOM of
        # that face, and the face is the cause (its sliver ladder; collapse_edge still gets its short ends)
        cause_f, of = _face_of_edge(f, faults), ""
        if cause_f is not None:
            if cause_f.entity in taken:
                taken.add(f.entity)        # the face's other end: that face is already a defect of its own
                continue
            of = f"layer-1 soft {code} {f.entity} bounds a flagged {cause_f.kind}; "
            f = cause_f
        per_code[code] = per_code.get(code, 0) + 1
        taken.add(f.entity)
        taken.update(f.params.get("ends") or ())
        measurement = {"diagonal_mm": diagonal_mm} if diagonal_mm else {}
        # ONLY the measured entity: when an earlier repair in the round removes it, relocation finds nothing and
        # the loop re-checks it (gone -> resolved by the earlier repair), instead of aiming at a dead id (VM)
        out.append(Defect(id=f"{SOFT_ID}{f.kind}:{f.entity}", kind="validity", code=code, entities=(f.entity,),
                          measurement=measurement, cls=LOW_QUALITY,
                          rule=f"{of or f'layer-1 soft {code}, '}measured {f.kind}: {f.why}", cause=_cause(f)))
    return out


def _face_of_edge(edge: QualityFault, faults: list[QualityFault]) -> QualityFault | None:
    """The worst flagged sliver/small face `edge` (a small_edge fault) bounds, or None. Pure.

    WHY (CRS v5 lane C, 2026-12-04): layer 1's soft small edges came two by two - the two short ENDS of one narrow
    strip face (de9ad40118a4: E113/E115 0.0023 mm, both on the 0.0023 mm-wide F47; the same pairs on d45c51096902,
    0e8e2236c74f, 01413e3ff099). Each end was its own defect with collapse_edge as its only aimable entrant: the first
    end collapsed, the second then folded the strip onto itself (`new_defect: self_intersection`) and was left - and
    the face the edges belonged to was never aimed. The face's own ladder (merge, remove, defeature, collapse its ends)
    is the repair; the edge is only how layer 1 saw it."""
    if edge.kind != "small_edge":
        return None
    return next((f for f in faults if f.kind in ("sliver", "small_face") and f.entity in edge.faces), None)


#: the detectors' share of one diagnosis
#: raised 3x by owner rule 2026-12-02 (was 30.0)
FACTS_BUDGET_S = 90.0
def measure(pool: Any, ws: Any, *, h_mm: float, faces: list[int] | None = None) -> dict | None:
    """One `v5_quality_facts` call on `ws` at e = `E_OF_H` x `h_mm`; None when the kernel gave no answer (a
    measurement that failed degrades the causes, never loses a defect)."""
    from meshpipeline.cad.repair_v4.sites import _call

    return _call(pool, "v5_quality_facts", {"brep_path": ws.brep_path, "e_mm": e_of(h_mm), "faces": faces,
                                            "budget_s": FACTS_BUDGET_S})


def still_there(faults: list[QualityFault], defect: Defect, carried: set[StableId]) -> list[QualityFault]:
    """The faults of the defect's kind left on the entities its own carried forward to (pure). An entity a repair
    removed carries to nothing: gone. A collapsed edge's faces carry on: a small edge left on them is still there."""
    kind = (defect.cause or {}).get("kind")
    same = (kind,) if kind not in ("small_face", "sliver") else ("small_face", "sliver")
    return [f for f in faults if f.kind in same and f.entity in carried]


def h_of(defect: Defect) -> float | None:
    """The element size a defect's faults were measured at (e / E_OF_H), from its cause."""
    e = ((defect.cause or {}).get("fault") or {}).get("e_mm")
    return float(e) / E_OF_H if e else None


# --- CURVED STRIPS: nothing small at the worst elements --------------------------------------------------------------
# A low_quality mesher defect whose worst elements have NOTHING SMALL OR NARROW near them (`narrow.py` found no edge,
# face or neck under e within its reach) is not left to the general row's guesses. Measured on the dev files (lab,
# 2026-12-01): the worst tets sit on a CURVED STRIP - a fillet turning through ~90 deg across a width under the element
# size, so the mesher spans the whole turn with one surface element and the tet on it is flat. 84148b671b4f: the three
# worst gmsh_prod tets (SICN 1.4e-4) sat on three R1/R2 quarter-cylinder fillets (1.5/3.0 mm wide at h 8.1 mm);
# split_angle (60 deg) on those three faces alone took gmsh_prod to SICN 0.014 and the panel to 4/4 (a pure split,
# nothing moves); on one of them alone the worst element moved to the next fillet.
#
# THE RULE: the faces within `STRIP_REACH_OF_E` x e of the worst points of the member (every site's, nearest first per
# point) whose normal turns by at least `STRIP_MIN_TURN_DEG` across a width under the element size `h` are the cause
# (`kind` = `curved_strip`): split_angle on them is the rule seed (max_deg sized to cut each turn at least in two), the
# general row's ops follow. Nothing curved and narrow there: the defect keeps its cause (and says so).

#: the kind a curved-strip cause carries; picks `loop.CLASS_REPAIRS["low_quality:curved_strip"]`
CURVED_STRIP = "curved_strip"
#: the strip detector looks this many e round each worst point (narrow.py's reach, so the same neighbourhood)
STRIP_REACH_OF_E = 3.0
#: a face whose normal turns by at least this much (deg) across it is curved enough for split_angle to cut. PROVISIONAL
STRIP_MIN_TURN_DEG = 45.0
#: ... and narrower (inertia width) than this many h: the mesher spans the turn with one element. PROVISIONAL
STRIP_WIDTH_OF_H = 1.0
#: split_angle's max_deg: this share of the smallest aimed turn (so each strip is cut at least in two), in the op's
#: schema range [30, 60]
STRIP_SPLIT_SHARE = 0.75
STRIP_DEG_RANGE = (30.0, 60.0)
#: raised 3x by owner rule 2026-12-02 (was 20.0)
STRIP_BUDGET_S = 60.0
def strip_points(sites: Any, member: str | None, first: list, panel: Any = ()) -> list[tuple[float, float, float]]:
    """The defect's own worst points first, then every other site's points of the SAME member, then the full check's
    own located worst elements of that member (`panel`: the verdict's members), deduplicated: the mesher's worst
    elements are spread over the part (84148b671b4f: three fillets), a split of only one of them moves the worst
    element to the next, and a per-body region site carries only the points its region mesh located. Pure."""
    from meshpipeline.cad.repair_v5 import narrow as N

    out: list[tuple[float, float, float]] = [tuple(p) for p in first]

    def add(p: tuple[float, float, float]) -> None:
        if all(sum((a - b) ** 2 for a, b in zip(p, q, strict=False)) > 1e-12 for q in out):
            out.append(p)

    for site in sites:
        for p in N.worst_points(site, member):
            add(p)
    for m in panel or ():
        if getattr(m, "name", None) != member:
            continue
        for loc in getattr(m, "located", None) or ():
            xyz = getattr(loc, "xyz", None)
            if xyz is not None and str(getattr(loc, "mesher_tag", "") or "").startswith("nodes"):
                try:
                    add(tuple(float(c) for c in xyz[:3]))  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    continue
    return out


def measure_strips(pool: Any, ws: Any, points: list, *, h_mm: float) -> dict | None:
    """One `v5_strip_facts` call round `points`; None when nothing was measured."""
    from meshpipeline.cad.repair_v4.sites import _call

    if not points or not h_mm or h_mm <= 0:
        return None
    return _call(pool, "v5_strip_facts", {"brep_path": ws.brep_path, "points": [list(p) for p in points[:12]],
                                          "radius_mm": STRIP_REACH_OF_E * e_of(h_mm), "budget_s": STRIP_BUDGET_S})


def strip_of(facts: dict | None, reverse: dict, *, h_mm: float) -> dict | None:
    """The curved-strip cause at the worst points, or None (pure): per point its NEAREST curved strip first (one
    strip per worst element before any second one), at most `MAX_AIM` faces. A face the reverse index cannot place is
    skipped (never guessed)."""
    if not facts or not h_mm or h_mm <= 0:
        return None
    per_point: list[list[tuple[float, StableId, dict]]] = []
    for pt in facts.get("points") or []:
        mine = []
        for row in pt.get("faces") or []:
            sid = reverse.get(("F", int(row["face"])))
            turn = row.get("turn_deg")
            if sid is None or turn is None or float(turn) < STRIP_MIN_TURN_DEG:
                continue
            if not 0.0 < float(row.get("width_mm") or 0.0) < STRIP_WIDTH_OF_H * h_mm:
                continue
            mine.append((float(row["dist_mm"]), sid, row))
        per_point.append(sorted(mine, key=lambda c: (c[0], c[1])))
    aim: list[StableId] = []
    rows: list[dict] = []
    for rank in range(max((len(c) for c in per_point), default=0)):
        for cands in per_point:
            if rank < len(cands) and cands[rank][1] not in aim and len(aim) < MAX_AIM:
                aim.append(cands[rank][1])
                rows.append(cands[rank][2])
    if not aim:
        return None
    lo, hi = STRIP_DEG_RANGE
    max_deg = round(max(lo, min(hi, STRIP_SPLIT_SHARE * min(float(r["turn_deg"]) for r in rows))), 1)
    first = rows[0]
    why = (f"{len(aim)} curved strip(s) at {len(per_point)} worst element(s) (nearest {aim[0]}: turns "
           f"{float(first['turn_deg']):.0f} deg across {float(first['width_mm']):.3g} mm, under h = {h_mm:.3g} mm)")
    return {"kind": CURVED_STRIP, "aim": aim, "faces": list(aim), "fault_why": why, "located_by": "worst_elements",
            "fault": {"h_mm": h_mm, "e_mm": e_of(h_mm), "strips": [{"face": a, "turn_deg": r.get("turn_deg"),
                                                                    "width_mm": r.get("width_mm")}
                                                                   for a, r in zip(aim, rows, strict=True)]},
            "op_params": {"split_angle": {"max_deg": max_deg}}}


def attach_strips(defects: list[Defect], strips: dict[str, dict | None]) -> list[Defect]:
    """`defects` with each measured nothing-small low_quality defect aimed at its curved strips (`strips`: defect id
    -> `strip_of`'s cause or None). Pure. A defect with no strip keeps its cause."""
    out = []
    for d in defects:
        cause = strips.get(d.id)
        if cause is None:
            out.append(d)
            continue
        # the earlier fault's sizes go with its aim (narrow.py's FAULT_KEYS): remove_small sized for a 0.5 mm edge and
        # aimed at a 3 mm strip refuses it (84148b671b4f, lab); without them it is sized from the site's narrowest face
        from meshpipeline.cad.repair_v5 import narrow as N

        merged = {**{k: v for k, v in (d.cause or {}).items() if k not in N.FAULT_KEYS and k != "ends"}, **cause}
        out.append(dataclasses.replace(d, cause=merged, rule=f"{d.rule}; at the worst elements: {cause['fault_why']}"))
    return out


def wants_strips(defect: Defect) -> bool:
    """A low_quality MESHER defect the worst-element detector measured and found nothing small or narrow at: its cause
    carries the worst points and was not re-aimed there (`located_by`). A fault the SITE carries elsewhere (a short
    edge on one of its faces, `attach_quality`) does not count: the mesher says the worst element is not at it
    (84148b671b4f round 2: a 0.5 mm edge on the site, collapse_edge left the worst element where it was). Pure."""
    cause = defect.cause or {}
    return (defect.cls == LOW_QUALITY and defect.kind == "mesher" and bool(cause.get("worst_points"))
            and cause.get("located_by") != "worst_elements" and cause.get("kind") != CURVED_STRIP)
