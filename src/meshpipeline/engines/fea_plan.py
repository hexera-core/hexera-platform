# Responsibility: Compute the FEA meshing plan from a part's measurements: the element type, the zones the rules ask for (walls, hot spots, capped corners, rounds) with the size each one needs, the base size where no rule asks for finer, the element estimate against the element limit, and - when the rules need more than the limit - the finest zones coarsened until it fits, never past what keeps elements valid, with what that leaves short named.
# Boundaries: pure over plain data (the measurement record, the volume histogram, the limit); no engine, no file, no model. Every number names the rule it comes from (docs/RULES.md PLAN-fea-n).
# Collaborates with: cad/fea_measure.py (the record), engines/fea_size_field.py (the histogram), engines/fea_driver.py (runs it and records it), engines/gmsh/fea_adapter.py (meshes it).
"""THE FEA PLAN (fea_plan.json), engine-neutral: ONE rules-based plan (Areen, 21 Oct).

    {"version": 2,
     "element": {"family": "tetrahedra", "order": 2, "solid_only": true},
     "base_size_m": .., "growth": 1.3, "per_h3": 4.5,
     "zones": [{"id": "W3", "kind": "wall" | "wall_spot" | "taper" | "hole" | "fillet" | "notch" | "corner" | "round",
                "faces": ["Face_3"], "size_m", "reach_m", "rule": "PLAN-fea-3", "why": "...",
                "spot": "H1", "capped": bool, "thickness_m" | "radius_m"}],
     "histogram": [[size_m, volume_m3], ...],
     "estimate": {"elements": ..}, "limit": {"elements": .., "why": ".."},
     "fits": true, "coarsened": {...} | absent, "resolution_short": [...],
     "levers": [], "cusps": [...], "micro": [...], "words": ["..."], "decisions": [...]}

Lengths are metres (the unit gmsh and the deck work in); the measurement record is millimetres.

THE RULES (docs/RULES.md):
  PLAN-fea-1  quadratic tetrahedra, solid only (version 1)
  PLAN-fea-3  at least 2 elements through every wall
  PLAN-fea-4  hot spots: 6 elements per quarter-turn of a hole, fillet or notch, and 3 through
              the wall beside it
  PLAN-fea-5  sharp inside corners are capped at a quarter of the wall beside them
  PLAN-fea-6  sizes grow by at most 1.3 away from every zone
  PLAN-fea-7  every curved face keeps its shape: 4 elements per quarter-turn, by its own curvature
  PLAN-fea-8  the estimate is checked against the element limit before meshing and never stops the
              run: over it, the finest zones are coarsened until it fits, never past what keeps
              elements valid, and what that leaves short is named (resolution_short)
  PLAN-fea-17 an assembly: every part sized by its own rules (its base a tenth of the part), the
              element limit over the whole assembly; bonded parts share their nodes where they touch,
              contact parts are meshed apart with named contact pairs
  PLAN-fea-10 a CUSP is set aside from the quality floor with straight sides, and named
  PLAN-fea-11 curving never makes an element worse
  PLAN-fea-12 a MICRO DETAIL is set aside and named the same way
  PLAN-fea-14 the base size is the coarsest the part allows; the rules refine where they ask
  PLAN-fea-27 an element count the user named: every size (the base and every zone) scaled by ONE
              factor until the estimate is near it, both ways, the hard minimums re-applied after
              (2 through every wall, 4 per quarter-turn of every curved face, the corner cap) and
              never past the largest machine
  PLAN-fea-28 under such a count the base grows to a fifth of the part at most
  PLAN-fea-29 the sizes the user asked for per part hold every size in those parts inside [min, max]
  PLAN-fea-30 only validity stops a user's size or count: 3 per quarter-turn of every curve, 3 across every part
  PLAN-fea-31 the estimate reads the surface too (thin walls at coarse sizes), and a count built off the ask is
              re-aimed once on the built count
"""
from __future__ import annotations

import math
from collections.abc import Mapping

from meshpipeline.engines.fea_size_field import Histogram, elements

VERSION = 2
PLAN_FILE = "fea_plan.json"
#: THE STAGED SOLID the FEA path reads, first found (PLAN-fea-15): gmsh's own B-rep file, written
#: beside the STEP when the part is staged - lossless, where gmsh's STEP writer and reader together
#: lose faces on some parts (fea0080 could not be read back; fea0100 left a face with no surface
#: mesh) - else the STEP.
STAGED_SOLIDS = ("geometry.brep", "geometry.step")

#: PLAN-fea-8: the most elements one FEA mesh is built with (Areen, 21 Oct).
ELEMENT_LIMIT = 8_000_000
#: The plan aims this far under its limit: the estimate is an estimate (step 8: built/planned
#: median 0.93, 90th percentile 1.12 on 178 meshes).
LIMIT_AIM = 0.85
#: NOTE-new3: the element limit is named in the plan's line only when the plan is within this factor of it
LIMIT_NAMED_WITHIN = 2.0
#: PLAN-fea-14: the base size is the part's diagonal over this - the coarsest the part allows (a
#: part is never one element); every rule refines below it where it asks to.
MIN_DIVISIONS = 10

#: PLAN-fea-3: elements through every wall (version 1 is solid only).
WALL_ELEMENTS = 2
#: PLAN-fea-4: elements per quarter-turn of a hole, fillet or notch, and through the wall beside it.
#: 6 for QUADRATIC tetrahedra (Areen, 24 Oct, option b): a 10-node element's curved sides follow
#: the arc, and the textbook Kt cases hold their tolerance at 6 (lab, 24 Oct - see RULES.md
#: PLAN-fea-4); 10 made a 25 mm shaft coupler 2.8M elements and 63 minutes.
HOT_SPOT_PER_QUARTER = 6
STRESS_WALL_ELEMENTS = 3
#: PLAN-fea-4: how far off the feature's faces the hot-spot size is held before it grows (a share
#: of the radius). The stress peak sits at the root and falls off within about a radius; holding the
#: full density a whole radius deep along the whole feature was most of a small assembly's elements
#: (chrono_assembly: 56% of 1.86M from two R2 fillets), and growth 1.3 beyond it still reaches the
#: base size gradually.
HOT_SPOT_REACH = 0.5
#: PLAN-fea-12: a CAD detail (edge length, face width) under this fraction of the finest element the
#: plan asks for is a MICRO DETAIL: the mesh cannot follow it, so the elements on it are set aside.
MICRO_KEEP = 0.05
#: PLAN-fea-5: a sharp inside corner is refined to its wall over this, and no further.
CORNER_DIVISIONS = 4
#: PLAN-fea-6: the largest ratio between neighbouring element sizes away from a zone.
GROWTH = 1.3
#: PLAN-fea-7: elements per quarter-turn of a round that is not a hot spot (its shape only).
ROUND_PER_QUARTER = 4
#: Tetrahedra per size cubed INSIDE the part, measured on gmsh's own Delaunay fill. Before rulebook 57 it was 4.5 with
#: the boundary included (lab ~/fea4_lab: a cube at 10/6/4 mm gave 4.9/4.6/4.2 per h^3), and plans coarser than the
#: rules' were under-counted (#417: 1.38M planned, 1.73M built). PLAN-fea-31 counts the boundary on its own
#: (fea_size_field.SURFACE_PER_AREA), so the volume's own rate is refitted with it: 32 builds of 8 parts (single parts and
#: assemblies, 1,100 to 250k elements) at the rules' sizes, twice coarser, and past the accuracy minimums (lab
#: ~/feabudget_lab/calib.jsonl, fit.py): 3.5 per h^3 and 2.8 per area / h^2 - built over planned 0.88-1.13 at the rules'
#: sizes and 0.80-0.95 past the minimums on every build over 3,000 elements (it was 0.75-1.15 and 0.71-0.87 with 4.5 and
#: the surface at 1.5; 0.26 rms log error with no surface term, 0.10 now).
PER_H3 = 3.5
#: PLAN-fea-8's VALIDITY MINIMUMS: coarsening a zone never goes past what keeps its elements valid -
#: this many elements through a wall, and per quarter-turn of a round (step 8's VM lab: six coarsened
#: plans put under one element across a 0.1-0.5 mm wall and failed).
KEEP_THROUGH = 1.0
KEEP_PER_QUARTER = 3

#: PLAN-fea-27: THE USER'S ELEMENT COUNT. Every size is scaled until the estimate is within this share of the count, in
#: at most TARGET_STEPS estimates per stage (engines/fea_driver.target_plan): first one factor inside the accuracy
#: minimums, then past them as far as valid elements allow (PLAN-fea-30) - no fixed largest factor stops it. Finer, the
#: factor stays at SCALE_MIN or over.
TARGET_TOLERANCE = 0.05
TARGET_STEPS = 8
SCALE_MIN = 1.0 / 20.0
#: PLAN-fea-28: under the user's count the base size grows to the part's diagonal over this at most - twice
#: PLAN-fea-14's tenth. The base is the size only where no rule asks for finer (walls, curved faces and
#: hot spots keep their own minimums), so this bounds the bulk of a chunky part: measured on the
#: textbook cases (RULES.md PLAN-fea-28).
TARGET_MIN_DIVISIONS = 5
#: PLAN-fea-30: THE VALIDITY LIMITS - what alone stops a size the user asked for (per part, or through an element
#: count past the accuracy minimums): elements the mesher can build valid. Measured (lab ~/feabudget_lab/valid,
#: 5 Nov, gmsh as the FEA adapter runs it, quadratic): flat and bent plates 0.5-2 mm thick built valid at every
#: size tried, up to 16 times the wall - a wall is NOT a validity limit; a 1-2 mm tube failed ("a segment and a
#: facet intersect") at 1.96 and 1.44 elements per quarter-turn of its bore and built at 2.16 and more - so every
#: curved face keeps VALID_PER_QUARTER; and a part keeps VALID_DIVISIONS elements across its diagonal.
VALID_PER_QUARTER = KEEP_PER_QUARTER
VALID_DIVISIONS = 3

QUARTER = math.pi / 2.0
#: zone kinds in plain words (PLAN-fea-8's coarsening says which it touched and which it kept)
KIND_WORDS = {"relief": "raised or sunk details", "round": "rounds", "corner": "capped corners", "wall": "walls", "wall_spot": "thin spots",
              "taper": "walls that thin towards an edge",
              "part": "the parts' own sizes", "hole": "holes", "fillet": "fillets", "notch": "notches",
              "edge": "edges you asked finer", "junction": "junctions", "section": "sections at a root or neck",
              "blend": "blends at a root or neck"}
_MM = 1e-3


def _f(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def _r(v: float) -> float:
    return float(f"{float(v):.6g}")


def zones(record: Mapping, *, tighten: Mapping[str, float] | None = None) -> list[dict]:
    """Every zone the rules ask for, from the measurement record (millimetres in, metres out).
    `tighten`: zone id -> factor, the ladder's LAD-fea-3 (a zone that fell short, made finer)."""
    tighten = dict(tighten or {})
    out: list[dict] = []
    spot_faces: set[str] = set()
    thinnest = _f((record.get("thickness") or {}).get("min_mm"))
    own = _part_thinnest(record)
    # PLAN-fea-24 and PLAN-fea-25: the cosmetic fillets (no hot spot of their own) and the round faces whose
    # wall reading is only their own edge break (no wall of their own)
    cosmetic_rows = cosmetic_fillets(record)
    cosmetic = {c["spot"] for c in cosmetic_rows}
    cosmetic_faces = {f for c in cosmetic_rows for f in c["faces"]} - {
        str(f) for h in record.get("hot_spots") or [] if h.get("id") not in cosmetic for f in h.get("faces") or []}
    no_wall = {r["face"]: r for r in round_walls(record)}
    face_rows = record.get("faces") or {}

    for h in record.get("hot_spots") or []:
        faces = [str(f) for f in h.get("faces") or []]
        t = _f(h.get("local_thickness_mm"))
        if h.get("id") in cosmetic:
            # PLAN-fea-24: a cosmetic fillet is meshed at the size round it (its face is a micro round below)
            continue
        if h.get("type") == "sharp_corner":
            # a corner whose faces read no wall of their own: the thinnest wall of ITS OWN PART
            # (PLAN-fea-17: every part sized by its own rules), the whole part's only for a single part
            basis = _f(h.get("cap_basis_mm")) or t or own.get(_part_key(faces[0]) if faces else "", thinnest)
            if no_wall and any(f in no_wall for f in faces):
                # PLAN-fea-25: a corner beside a round whose reading was its own edge break is capped by the wall
                # of its other faces (the round's reading is no wall)
                read = [_face_wall(face_rows.get(f) or {}) for f in faces if f not in no_wall]
                rest = [v for v in read if v is not None]
                if rest:
                    basis = min(rest)
            if basis is None or len(faces) < 2:
                continue
            size = basis / CORNER_DIVISIONS
            out.append({"id": f"C{h.get('id', '')[1:]}", "kind": "corner", "faces": faces[:2],
                        "size_m": size * _MM, "reach_m": size * _MM, "rule": "PLAN-fea-5",
                        "spot": h.get("id"), "capped": True, "thickness_m": basis * _MM,
                        "why": (f"sharp inside corner ({_deg(h.get('angle_deg'))}): refined to a quarter of "
                                f"the {_mm(basis)} wall beside it, and capped there")})
            continue
        r = _f(h.get("radius_mm"))
        if r is None or not faces:
            continue
        spot_faces.update(faces)
        arc = QUARTER * r / HOT_SPOT_PER_QUARTER
        size = min(arc, t / STRESS_WALL_ELEMENTS) if t else arc
        why = f"{h.get('shape') or h.get('type')} of radius {_mm(r)}: {HOT_SPOT_PER_QUARTER} elements per quarter-turn"
        if t and t / STRESS_WALL_ELEMENTS < arc:
            why = (f"{h.get('shape') or h.get('type')} of radius {_mm(r)} in a {_mm(t)} wall: "
                   f"{STRESS_WALL_ELEMENTS} elements through the wall beside it")
        out.append({"id": f"H{h.get('id', '')[1:]}", "kind": str(h.get("type")), "faces": faces,
                    "size_m": size * _MM, "reach_m": HOT_SPOT_REACH * r * _MM, "rule": "PLAN-fea-4",
                    "spot": h.get("id"), "capped": False, "radius_m": r * _MM, "why": why,
                    **({"thickness_m": t * _MM, "wall_elements": STRESS_WALL_ELEMENTS} if t else {})})

    for name in sorted(face_rows, key=_face_sort):
        row = face_rows[name] or {}
        if row.get("relief"):
            continue               # PLAN-fea-12: a raised or sunk detail's face - its relief zone below sizes it
        # PLAN-fea-3, THIN ONLY WHERE IT IS THIN: a face thin only in places keeps the wall the rest
        # of it agrees on, and each thin spot is a zone of its own round where its readings are
        t = _f(row.get("thickness_wall_mm")) or _f(row.get("thickness_min_mm"))
        span = no_wall[name]["span_mm"] if name in no_wall else None
        if span is not None and t is not None and t <= span:
            # PLAN-fea-25: the reading across a micro round's own edge break is no wall (the faces it joins
            # carry the wall rule for any real thin material there)
            t = None
        # PLAN-fea-42: a thin spot the measure's caps left out is never left under the rule unsaid - the face's own
        # wall is held to the thinnest of them (rare: a wall that thins along an edge is a taper, below)
        dropped = _f(row.get("thin_dropped_mm"))
        held = t is not None and dropped is not None and dropped < t and not (span is not None and dropped <= span)
        if held:
            t = dropped
        if t is not None:
            out.append({"id": f"W{_face_tag(name)}", "kind": "wall", "faces": [name],
                        "size_m": t / WALL_ELEMENTS * _MM, "reach_m": t * _MM, "rule": "PLAN-fea-3",
                        "thickness_m": t * _MM, "capped": False,
                        "why": (f"a {_mm(t)} wall under {name}: {WALL_ELEMENTS} elements through it"
                                + (" (more thin spots on it than are sized one by one, so the whole face is held to "
                                   "the thinnest of the rest)" if held else ""))})
        # PLAN-fea-42, A WALL THAT THINS TOWARDS AN EDGE: bands along that edge, each held out to its own distance
        # from it at WALL_ELEMENTS through the thinnest wall read there or farther in, growing at the plan's rate
        # past it - the size follows the edge, never a row of balls
        for ti, tp in enumerate(row.get("tapers") or [], start=1):
            pair = [str(f) for f in tp.get("edge") or []]
            if len(pair) < 2:
                continue
            # (a run along a stretch of the edge only: its bands hold inside the ball round that stretch)
            within = [float(v) * _MM for v in tp["within_mm"]] if len(tp.get("within_mm") or []) == 4 else None
            for bi, band in enumerate(tp.get("bands") or [], start=1):
                ts, reach = _f(band.get("thickness_mm")), _f(band.get("reach_mm"))
                if not ts or not reach or (span is not None and ts <= span) or (t is not None and ts >= t):
                    continue        # (a band no thinner than the face's own wall adds nothing)
                out.append({"id": f"B{_face_tag(name)}_{ti}_{bi}", "kind": "taper", "faces": pair[:2],
                            "size_m": ts / WALL_ELEMENTS * _MM, "reach_m": reach * _MM, "rule": "PLAN-fea-42",
                            "thickness_m": ts * _MM, "capped": False,
                            **({"within_m": within} if within else {}),
                            "why": (f"the wall under {name} thins to {_mm(ts)} along "
                                    f"{'a stretch of ' if within else ''}its edge with {pair[1]}: "
                                    f"{WALL_ELEMENTS} elements through it out to {_mm(reach)} from that edge")})
        # PLAN-fea-43, A THIN RUN WITH NO EDGE ALONG IT: bands round its thinnest part, each held inside the balls
        # the measure laid along it (one zone a ball, "run" naming the run it belongs to: never linked to its
        # neighbours as loose spots are, and said by the run)
        for ri, rn in enumerate(row.get("thin_runs") or [], start=1):
            for bi, band in enumerate(rn.get("bands") or [], start=1):
                ts, rad = _f(band.get("thickness_mm")), _f(band.get("radius_mm"))
                if not ts or not rad or (span is not None and ts <= span) or (t is not None and ts >= t):
                    continue        # (a band no thinner than the face's own wall adds nothing)
                for ci, c in enumerate(band.get("at_mm") or [], start=1):
                    out.append({"id": f"R{_face_tag(name)}_{ri}_{bi}_{ci}", "kind": "wall_spot", "faces": [name],
                                "size_m": ts / WALL_ELEMENTS * _MM, "reach_m": ts * _MM, "rule": "PLAN-fea-43",
                                "thickness_m": ts * _MM, "capped": False, "radius_m": rad * _MM,
                                "at_m": [float(v) * _MM for v in c], "run": f"R{_face_tag(name)}_{ri}",
                                "why": (f"the wall under {name} thins to {_mm(ts)} with no edge along it: "
                                        f"{WALL_ELEMENTS} elements through it in a band round its thinnest part")})
        for i, sp in enumerate(row.get("thin_spots") or [], start=1):
            ts, rad = _f(sp.get("thickness_mm")), _f(sp.get("radius_mm"))
            if not ts or rad is None or (span is not None and ts <= span):
                continue
            out.append({"id": f"T{_face_tag(name)}_{i}", "kind": "wall_spot", "faces": [name],
                        "size_m": ts / WALL_ELEMENTS * _MM, "reach_m": ts * _MM, "rule": "PLAN-fea-3",
                        "thickness_m": ts * _MM, "capped": False, "radius_m": rad * _MM,
                        "at_m": [float(v) * _MM for v in sp.get("at_mm") or [0.0, 0.0, 0.0]],
                        "why": (f"a {_mm(ts)} thin spot of the wall under {name}, {_mm(rad)} across: "
                                f"{WALL_ELEMENTS} elements through it there")})
        r = _f(row.get("radius_mm"))
        if r is not None and name in cosmetic_faces:
            # PLAN-fea-24: a cosmetic fillet's face keeps its shape the way a micro round does
            continue
        if r is not None and name not in spot_faces and r < ROUND_MICRO * _part_diag(record, name):
            # PLAN-fea-12: A ROUND KEPT ONLY FOR ITS SHAPE that is smaller than ROUND_MICRO of its part is an edge
            # break the elements' curved sides follow, not a shape that needs elements of its own (a 127 mm
            # coil's 0.06 mm rounds asked for 0.024 mm elements, 31.6M of them); named among the micro details
            continue
        if r is not None and name not in spot_faces:
            out.append({"id": f"R{_face_tag(name)}", "kind": "round", "faces": [name],
                        "size_m": QUARTER * r / ROUND_PER_QUARTER * _MM, "reach_m": 0.0,
                        "rule": "PLAN-fea-7", "radius_m": r * _MM, "capped": False,
                        "why": f"a round of radius {_mm(r)} on {name}: {ROUND_PER_QUARTER} elements per quarter-turn"})
    # PLAN-fea-12: A RAISED OR SUNK DETAIL (lettering, a logo, a shallow texture) keeps its shape with one zone as
    # fine as it is high: one element through its height, none of its walls' or corners' rules
    for i, g in enumerate(record.get("relief") or [], start=1):
        hgt, faces = _f(g.get("height_mm")), [str(f) for f in g.get("faces") or []]
        if hgt is None or not faces:
            continue
        out.append({"id": f"E{i}", "kind": "relief", "faces": faces, "size_m": hgt * _MM, "reach_m": 0.0,
                    "rule": "PLAN-fea-12", "capped": False, "height_m": hgt * _MM,
                    "why": (f"{'raised' if g.get('raised', True) else 'sunk'} detail {_mm(hgt)} "
                            f"{'high' if g.get('raised', True) else 'deep'} on {g.get('parent')} ({len(faces)} faces): "
                            "one element through its height")})
    # PLAN-fea-38: A JUNCTION - a thin member running into a much thicker one (a blade into its shank, a web into a
    # boss) - is where the load turns: held along the edge the two faces share at STRESS_WALL_ELEMENTS through the
    # thinner wall, a thin wall deep, then growing at the plan's rate, so the root is refined and graded, never the
    # coarsest place of a part (a blade's 50 mm shank was its coarsest, at 7-10 mm, beside 0.5 mm at the blade)
    for i, j in enumerate(record.get("junctions") or [], start=1):
        faces = [str(f) for f in j.get("faces") or []]
        t, m, thick = _f(j.get("wall_mm")), _f(j.get("median_mm")), _f(j.get("thick_median_mm"))
        if t is None or len(faces) < 2 or any(f in cosmetic_faces for f in faces):
            continue
        size = t / STRESS_WALL_ELEMENTS
        out.append({"id": f"J{i}", "kind": "junction", "faces": faces[:2], "size_m": size * _MM,
                    "reach_m": JUNCTION_REACH * (m or t) * _MM, "rule": "PLAN-fea-38", "capped": False,
                    "thickness_m": t * _MM, "wall_elements": STRESS_WALL_ELEMENTS,
                    "why": (f"a junction: the {_mm(t)} wall of {faces[0]} runs into the "
                            f"{_mm(thick) if thick else 'thicker'} section of {faces[1]}: {STRESS_WALL_ELEMENTS} "
                            "elements through the thinner wall where they meet")})
    out += section_zones(record, cosmetic_faces)
    # PLAN-fea-17: EVERY PART OF AN ASSEMBLY HAS ITS OWN BASE SIZE - a tenth of the part, as
    # PLAN-fea-14 gives a single part - so a bolt beside a flange is sized as the bolt it is
    for part in record.get("part_bases") or []:
        d = _f(part.get("diag_mm"))
        faces = [str(f) for f in part.get("faces") or []]
        if d is None or not faces:
            continue
        size = d / MIN_DIVISIONS
        named = f" ({part['name']})" if part.get("name") else ""
        out.append({"id": f"P{part.get('n')}", "kind": "part", "faces": faces, "size_m": size * _MM,
                    "reach_m": 0.0, "rule": "PLAN-fea-17", "capped": False, "part": part.get("id"),
                    "diag_m": d * _MM,
                    "why": f"{part.get('id')}{named} is {_mm(d)} across: its base size is a tenth of it"})
    for z in out:
        k = tighten.get(z["id"])
        if k:
            z["size_m"] = z["size_m"] * float(k)
            z["tightened"] = float(k)
        z["size_m"] = _r(z["size_m"])
        z["reach_m"] = _r(z["reach_m"])
    return out


#: PLAN-fea-38: how deep a junction's size is held off the edge its faces share, in the thinner member's median walls
#: (the stress at a root falls off within about a wall)
JUNCTION_REACH = 1.0
#: PLAN-fea-40: THE SECTION A THIN MEMBER RUNS INTO carries its load (a blade's neck, a web's boss): elements through
#: that thicker section's own wall where it meets the thin one - the industry floor for a load-carrying section in
#: quadratic tetrahedra is 4-6 through it; we hold the upper end, as the root of a member is its stress raiser
SECTION_ELEMENTS = 6
#: PLAN-fea-40: how far along the thicker member that size is held off the edge the two share, in its median walls: a
#: change of section disturbs the stress for about one section depth (Saint-Venant), on its far side as well, so two
#: depths keep the disturbed stretch and its fade at the section size before it grows at the plan's rate
SECTION_DEPTHS = 2.0
#: PLAN-fea-40: A BLEND - the curved face a thin member's own faces run into (a fillet or a flared root at the change of
#: section, its tightest bend no larger than the section's wall) - gets this many elements per quarter-turn (the
#: industry's 8-12 round a 90-degree fillet at a section change), held half its radius deep like a hot spot (PLAN-fea-4)
BLEND_PER_QUARTER = 8
SECTION_RULE = "PLAN-fea-40"


def section_zones(record: Mapping, skip: set[str] | frozenset[str] = frozenset()) -> list[dict]:
    """PLAN-fea-40: the zones of each junction's THICKER side (PLAN-fea-38 refines the thin side): its section held at
    SECTION_ELEMENTS through its own wall, SECTION_DEPTHS of its median walls along it from the edge the two share, then
    growing at the plan's rate - and a BLEND, the curved thick face a thinner member runs into whose tightest bend is
    no larger than its own wall (a fillet, a flared root, a neck's rounded corners - not a gently curved broad face), at
    BLEND_PER_QUARTER per quarter-turn of that bend, over the whole face. Faces in `skip` (cosmetic fillets) take none.
    Millimetres in, metres out."""
    rows = record.get("faces") or {}
    out: list[dict] = []
    blended: set[str] = set()
    for i, j in enumerate(record.get("junctions") or [], start=1):
        faces = [str(f) for f in j.get("faces") or []]
        if len(faces) < 2 or any(f in skip for f in faces) or _f(j.get("wall_mm")) is None:
            continue
        thin, thick = faces[0], faces[1]
        row = rows.get(thick) or {}
        wall = _face_wall(row)
        median = _f(j.get("thick_median_mm")) or _f(row.get("thickness_median_mm")) or wall
        if wall is None or median is None:
            continue
        size = wall / SECTION_ELEMENTS
        out.append({"id": f"S{i}", "kind": "section", "faces": [thin, thick], "size_m": size * _MM,
                    "reach_m": SECTION_DEPTHS * median * _MM, "rule": SECTION_RULE, "capped": False,
                    "thickness_m": wall * _MM, "wall_elements": SECTION_ELEMENTS,
                    "why": (f"the {_mm(wall)} section of {thick} that {thin} runs into carries its load: "
                            f"{SECTION_ELEMENTS} elements through it, {SECTION_DEPTHS:g} section depths along it")})
        r = _f(row.get("radius_mm"))
        if r is None or r > wall or thick in blended:
            continue
        blended.add(thick)
        arc = QUARTER * r / BLEND_PER_QUARTER
        out.append({"id": f"B{i}", "kind": "blend", "faces": [thick], "size_m": arc * _MM,
                    "reach_m": HOT_SPOT_REACH * r * _MM, "rule": SECTION_RULE, "capped": False,
                    "radius_m": r * _MM, "per_quarter": BLEND_PER_QUARTER,
                    "why": (f"the blend {thick} (radius {_mm(r)}) where {thin} runs into the thicker section: "
                            f"{BLEND_PER_QUARTER} elements per quarter-turn")})
    return out
#: PLAN-fea-12: a round kept only for its shape (PLAN-fea-7) under this share of its part's diagonal is an
#: edge break, not a shape (cad/fea_measure.MICRO_FRACTION: the CAD details recorded as micro)
ROUND_MICRO = 1e-3
#: PLAN-fea-24: A COSMETIC FILLET is a fillet whose radius is under this share of the wall it sits in (and,
#: as every micro round, under ROUND_MICRO of its part). Resolving one would ask for elements under 1/150 of
#: that wall (6 per quarter-turn: 0.26 r), and its stress peak is confined to about one radius of its root -
#: the defeaturing both Ansys Mechanical (defeature size, "remove fillets below") and Abaqus/CAE (Geometry
#: Edit: remove small fillets) apply before meshing for stiffness and the stress away from the feature.
COSMETIC_WALL_SHARE = 0.05
#: PLAN-fea-25: a micro round's wall reading up to this many radii is its own edge break - the ray across the
#: round meets the neighbouring face within about two radii - not a wall
ROUND_WALL_SPAN = 3.0


def cosmetic_fillets(record: Mapping) -> list[dict]:
    """PLAN-fea-24: the fillet hot spots that are cosmetic - radius under COSMETIC_WALL_SHARE of the wall they
    sit in AND under ROUND_MICRO of their part. Holes and notches are never cosmetic (a hole carries load round
    it; a notch is cut on purpose), nor is a fillet with no wall reading."""
    out = []
    for h in record.get("hot_spots") or []:
        if h.get("type") != "fillet":
            continue
        r, t = _f(h.get("radius_mm")), _f(h.get("local_thickness_mm"))
        faces = [str(f) for f in h.get("faces") or []]
        if r is None or t is None or not faces:
            continue
        if r < COSMETIC_WALL_SHARE * t and r < ROUND_MICRO * _part_diag(record, faces[0]):
            out.append({"spot": h.get("id"), "faces": faces, "radius_mm": r, "wall_mm": t})
    return out


def round_walls(record: Mapping) -> list[dict]:
    """PLAN-fea-25: the micro rounds and cosmetic fillets (faces) whose own wall reading is at most
    ROUND_WALL_SPAN of their radius - the gap across their own edge break, not a wall. Each with the span
    (mm) a reading must be over to count as a wall there."""
    rounds = {m["face"]: float(m["radius_mm"]) for m in micro_rounds(record)}
    for c in cosmetic_fillets(record):
        for f in c["faces"]:
            rounds.setdefault(f, float(c["radius_mm"]))
    out = []
    rows = record.get("faces") or {}
    for name in sorted(rounds, key=_face_sort):
        row = rows.get(name) or {}
        span = ROUND_WALL_SPAN * rounds[name]
        readings = [_f(row.get("thickness_wall_mm")) or _f(row.get("thickness_min_mm"))]
        readings += [_f(sp.get("thickness_mm")) for sp in row.get("thin_spots") or []]
        readings += [_f(b.get("thickness_mm")) for tp in row.get("tapers") or [] for b in tp.get("bands") or []]
        under = [v for v in readings if v is not None and v <= span]
        if under:
            out.append({"face": name, "radius_mm": rounds[name], "span_mm": span, "reading_mm": min(under)})
    return out


#: PLAN-fea-26: a plan whose base size is more than this many times its finest zone is said to be slow to mesh
#: before it meshes. Calibrated on the 240 corpus parts planned on main beside their corpus run (docs/RULES.md
#: PLAN-fea-26): under 100 to 1 the median part meshed at 0.5 ms an element; 100-300, 2.2 ms; over 300, 15-25 ms
#: (and 3 of 3 failed)
SLOW_RATIO = 300.0


def size_at(faces, zone_list: list[dict], base_m: float) -> float:
    """PLAN-fea-12: the element size the plan asks for at these CAD faces (metres): the finest zone naming one of
    them, else the base."""
    names = {str(f) for f in faces or ()}
    return min([float(z["size_m"]) for z in zone_list if _f(z.get("size_m")) and names & {str(f) for f in z.get("faces") or []}]
               + [float(base_m)])


def slow_ratio(zone_list: list[dict], base_m: float) -> dict | None:
    """PLAN-fea-26: the plan's size spread (base over finest zone) when it is over SLOW_RATIO, else None."""
    sized = [z for z in zone_list if _f(z.get("size_m"))]
    if not sized or not base_m:
        return None
    fin = min(sized, key=lambda z: float(z["size_m"]))
    ratio = float(base_m) / float(fin["size_m"])
    if ratio <= SLOW_RATIO:
        return None
    return {"ratio": _r(ratio), "base_mm": _r(base_m * 1e3), "finest_mm": _r(float(fin["size_m"]) * 1e3),
            "zone": str(fin["id"])}


def _face_wall(row: Mapping) -> float | None:
    return _f(row.get("thickness_wall_mm")) or _f(row.get("thickness_min_mm"))


def _part_diag(record: Mapping, face: str) -> float:
    """The diagonal (mm) of the part `face` belongs to: its assembly part's, else the part's own."""
    key = _part_key(face)
    for b in record.get("part_bases") or []:
        if b.get("id") == key and _f(b.get("diag_mm")):
            return float(b["diag_mm"])
    return float(_f(record.get("diag_mm")) or 0.0)


def _part_key(face: str) -> str:
    """Part_k of an assembly's Part_k_Face_j; "" for a single part's Face_j."""
    head, sep, _tail = str(face).rpartition("_Face_")
    return head if sep else ""


def _part_thinnest(record: Mapping) -> dict[str, float]:
    """An assembly's thinnest measured wall, part by part (Part_k -> mm); empty for a single part."""
    if not record.get("part_bases"):
        return {}
    out: dict[str, float] = {}
    for name, row in (record.get("faces") or {}).items():
        t = None if (row or {}).get("relief") else _f((row or {}).get("thickness_min_mm"))
        key = _part_key(name)
        if t is not None and key:
            out[key] = min(out.get(key, t), t)
    return out


def _face_order(name: str) -> int:
    try:
        return int(str(name).rsplit("_", 1)[-1])
    except ValueError:
        return 0


def _face_tag(name: str) -> str:
    """A face zone's id tail: "9" for a single part's Face_9, "2.9" for an assembly's Part_2_Face_9 - every
    part numbers its faces from 1, so the part is in the id (FEA hunt, 27 Oct: 44 of 46 assembly plans gave two
    zones one id, and a lever or an AI choice naming "W9" took both parts' walls)."""
    part = _part_key(name)
    j = _face_order(name)
    return f"{part.rsplit('_', 1)[-1]}.{j}" if part else str(j)


def _face_sort(name: str) -> tuple[int, int]:
    """Faces part by part, then by number (a single part's faces are all part 0)."""
    part = _part_key(name)
    try:
        k = int(part.rsplit("_", 1)[-1]) if part else 0
    except ValueError:
        k = 0
    return k, _face_order(name)


def _mm(v_mm: float) -> str:
    return f"{float(v_mm):.3g} mm"


def _deg(v) -> str:
    x = _f(v)
    return f"{x:.0f} degrees" if x is not None else "sharp"


def keep_size(z: dict, through: float = KEEP_THROUGH) -> float | None:
    """The coarsest size a zone may be given and still keep its elements valid; None for no limit."""
    sizes = []
    if z.get("thickness_m"):
        sizes.append(float(z["thickness_m"]) / through)
    if z["kind"] in ("hole", "fillet", "notch", "round", "blend") and z.get("radius_m"):
        sizes.append(QUARTER * float(z["radius_m"]) / KEEP_PER_QUARTER)
    if z["kind"] == "relief" and z.get("height_m"):
        sizes.append(float(z["height_m"]))          # one element through a relief's height is its shape
    return min(sizes) if sizes else None


def floored(zone_list: list[dict], floor_m: float, through: float = KEEP_THROUGH,
            kinds: tuple[str, ...] | None = None) -> list[dict]:
    """PLAN-fea-8's coarsening: every zone finer than `floor_m` meshed at `floor_m` instead - but
    never coarser than its validity minimum (keep_size) - the size its rule asked for kept
    (`rule_size_m`) so what it leaves short can be named. `kinds`: only zones of these kinds."""
    out = []
    for z in zone_list:
        size = float(z["size_m"])
        if size < floor_m and (kinds is None or z["kind"] in kinds):
            keep = keep_size(z, through)
            new = float(floor_m) if keep is None else max(size, min(float(floor_m), keep))
            if new > size:
                out.append({**z, "rule_size_m": size, "size_m": new, "short": True,
                            **({"kept_valid": True} if keep is not None and new < floor_m else {})})
                continue
        out.append(dict(z))
    return out


#: A SHELL THAT FELL BACK TO SOLID IS SIZED LIKE THE SHELL: when the user asked for a shell and none could be made
#: (its mid-surface ran out of time, or could not be made), the solid mesh delivered instead is planned with the shell
#: route's own floor (engines/shell_plan SHMESH-2: nothing finer than half the plates' wall - its slivers merged,
#: SHMESH-12): a detail finer than that (a sliver face, a tiny edge, a sub-millimetre round) sets no element size. A
#: 10-plate milled assembly, 1,546 mm across, fell back and was sized down to 0.098 mm by its 1,946 sliver faces and
#: rounds: 10.3 M elements and over an hour of volume fill. The record carries the floor under this key.
SHELL_FALLBACK_KEY = "shell_fallback"
#: the zone kinds such a floor sets aside (the parts' own base, an area the user picked and the edges they asked finer
#: are never set aside: what the user asked wins)
FALLBACK_DETAIL_KINDS = ("wall", "wall_spot", "taper", "hole", "fillet", "notch", "corner", "round", "relief")


def fallback_floor(zone_list: list[dict], floor_m: float) -> tuple[list[dict], list[dict]]:
    """The shell's floor on a solid fallback (SHELL_FALLBACK_KEY): (the zones kept, the detail zones finer than
    `floor_m` set aside - they size nothing)."""
    kept, aside = [], []
    for z in zone_list:
        if z.get("kind") in FALLBACK_DETAIL_KINDS and float(z.get("size_m") or 0.0) < float(floor_m):
            aside.append(z)
        else:
            kept.append(z)
    return kept, aside


def fallback_words(aside: list[dict], floor_m: float) -> str:
    """The plain sentence for what the shell's floor set aside on a solid fallback ("" for nothing)."""
    if not aside:
        return ""
    kinds = sorted({KIND_WORDS.get(str(z.get("kind")), str(z.get("kind"))) for z in aside})
    return (f"The shell could not be made, so the part is meshed solid at the shell's own sizes: {len(aside):,} "
            f"detail{'s' if len(aside) != 1 else ''} finer than {_mm(floor_m / _MM)} ({', '.join(kinds)}; slivers, "
            "tiny edges and small rounds) set no element size.")


def base_size(diag_m: float, scale: float = 1.0, beyond: float = 1.0) -> float:
    """The base size: PLAN-fea-14's tenth of the part, times PLAN-fea-27's factor, never coarser than
    PLAN-fea-28's fifth of the part; past the accuracy minimums (`beyond` > 1, PLAN-fea-30) times that too,
    never coarser than VALID_DIVISIONS across the part."""
    base = float(diag_m) / MIN_DIVISIONS
    if scale == 1.0 and beyond == 1.0:
        return base
    base = min(base * float(scale), float(diag_m) / TARGET_MIN_DIVISIONS)
    if beyond > 1.0:
        base = max(base, min(base * float(beyond), float(diag_m) / VALID_DIVISIONS))
    return base


def valid_cap(z: Mapping) -> tuple[float, str] | None:
    """PLAN-fea-30: the coarsest a zone may be and still build valid, and why in plain words; None for no limit
    (a wall is none: plates built valid at 16 times their wall)."""
    kind = z.get("kind")
    r = _f(z.get("radius_m"))
    if kind in ("hole", "fillet", "notch", "round", "blend") and r:
        return QUARTER * r / VALID_PER_QUARTER, "curve"
    if kind == "part" and _f(z.get("diag_m")):
        return float(z["diag_m"]) / VALID_DIVISIONS, "part"
    return None


def _accuracy(z: Mapping, row: dict, new: float) -> None:
    """What a zone made coarser than its rule's size gives, for the mesh check (so a zone coarser by the user's
    choice is not "short" and tightened again, LAD-fea-3) and for the words: per quarter-turn and through the wall
    of a hot spot (`below_accuracy` past PLAN-fea-4's 6 and 3), through a wall (`crossed` past PLAN-fea-3's 2),
    per quarter-turn of a round (`crossed` past PLAN-fea-7's 4)."""
    size = float(z["size_m"])
    if new <= size:
        return
    r, t = _f(z.get("radius_m")), _f(z.get("thickness_m"))
    kind = z.get("kind")
    if kind in ("hole", "fillet", "notch"):
        if r:
            got = QUARTER * r / new
            row["per_quarter"] = round(min(float(z.get("per_quarter") or HOT_SPOT_PER_QUARTER), got), 3)
            if got < HOT_SPOT_PER_QUARTER * (1 - 1e-6):
                row["below_accuracy"] = True
            if got < ROUND_PER_QUARTER * (1 - 1e-6):
                row["crossed"] = "PLAN-fea-7"
        if t:
            got_t = t / new
            row["wall_elements"] = round(min(float(z.get("wall_elements") or STRESS_WALL_ELEMENTS), got_t), 3)
            if got_t < STRESS_WALL_ELEMENTS * (1 - 1e-6):
                row["below_accuracy"] = True
            if got_t < WALL_ELEMENTS * (1 - 1e-6):
                row["crossed"] = row.get("crossed") or "PLAN-fea-3"
    elif kind in ("wall", "wall_spot", "taper") and t:
        got_t = t / new
        if z.get("wall_elements") or got_t < WALL_ELEMENTS * (1 - 1e-6):
            row["wall_elements"] = round(min(float(z.get("wall_elements") or WALL_ELEMENTS), got_t), 3)
        if got_t < WALL_ELEMENTS * (1 - 1e-6):
            row["crossed"] = "PLAN-fea-3"
    elif kind == "round" and r and QUARTER * r / new < ROUND_PER_QUARTER * (1 - 1e-6):
        row["crossed"] = "PLAN-fea-7"
    elif kind == "corner" and t and new > t / WALL_ELEMENTS * (1 + 1e-6):
        row["crossed"] = "PLAN-fea-5"


def scale_cap(z: Mapping) -> tuple[float, str] | None:
    """PLAN-fea-27: the coarsest a zone may be scaled to and keep the hard minimums, and the rule that sets it:
    2 elements through its wall (PLAN-fea-3; a sharp corner's wall too), 4 per quarter-turn of a curved
    face (PLAN-fea-7; a hole, fillet or notch is one), a part's own base at a fifth of the part
    (PLAN-fea-28). None for no limit."""
    kind = z.get("kind")
    caps: list[tuple[float, str]] = []
    t, r = _f(z.get("thickness_m")), _f(z.get("radius_m"))
    if kind in ("wall", "wall_spot", "taper", "corner", "hole", "fillet", "notch") and t:
        caps.append((t / WALL_ELEMENTS, "PLAN-fea-3"))
    if kind in ("hole", "fillet", "notch", "round", "blend") and r:
        caps.append((QUARTER * r / ROUND_PER_QUARTER, "PLAN-fea-7"))
    if kind == "part":
        d = _f(z.get("diag_m")) or float(z["size_m"]) * MIN_DIVISIONS
        caps.append((d / TARGET_MIN_DIVISIONS, "PLAN-fea-28"))
    return min(caps) if caps else None


def eased(zone_list: list[dict], factor: float) -> list[dict]:
    """NOTE-xx: ONLY the places the user asked finer with no number (`relative` zones: the edges, an area) made
    `factor` times coarser - every automatic zone (walls, hot spots, corners, rounds) and the base keep their sizes.
    How a count under the plan with those places is met when the automatic plan alone is under it: the extra the
    user's places cost is what gives, never the refinement the part had with nothing typed."""
    f = float(factor)
    return [({**z, "unscaled_m": float(z["size_m"]), "size_m": _r(float(z["size_m"]) * f)} if z.get("relative")
             else dict(z)) for z in zone_list]


def scaled(zone_list: list[dict], scale: float, beyond: float = 1.0) -> list[dict]:
    """PLAN-fea-27: every zone's size times `scale`, the hard minimums re-applied: coarser never past
    scale_cap (and never finer than the zone already was); finer, a capped sharp corner keeps its cap
    (PLAN-fea-5: refining it buys nothing). Each zone keeps the size the rules gave it (`unscaled_m`);
    one a minimum held is marked with that rule (`held`); a hot spot made coarser than PLAN-fea-4's
    accuracy size is marked `below_accuracy`, and the counts the mesh is checked against become what its
    scaled size gives (`per_quarter`, `wall_elements`), so a zone coarser by the user's choice is not
    "short" and tightened again (LAD-fea-3)."""
    s, u = float(scale), float(beyond)
    if s == 1.0 and u == 1.0:
        return [dict(z) for z in zone_list]
    out = []
    for z in zone_list:
        size = float(z["size_m"])
        if z.get("user") and not z.get("relative"):
            # PLAN-fea-29: a part the user sized keeps the sizes they asked for; the count moves the rest (a place
            # asked finer with no number moves with it, NOTE-xx)
            out.append(dict(z))
            continue
        want = size * s
        new, held = want, ""
        if s > 1.0:
            cap = scale_cap(z)
            if cap is not None and cap[0] < want:
                new, held = max(size, cap[0]), cap[1]
        elif z.get("kind") == "corner" and z.get("capped"):
            new, held = size, "PLAN-fea-5"
        row = {**z, "unscaled_m": size}
        if u > 1.0:
            # PLAN-fea-30: PAST THE ACCURACY MINIMUMS, as far as valid elements allow
            vc = valid_cap(z)
            far = new * u if vc is None else max(new, min(new * u, vc[0]))
            if vc is not None and vc[0] < new * u:
                row["valid_held"] = vc[1]
            if far > new:
                row.pop("held", None)
                held = ""
                new = far
        row["size_m"] = _r(new)
        if held:
            row["held"] = held
        _accuracy(z, row, new)
        out.append(row)
    return out


def _raises(v: Mapping) -> bool:
    """VER-mark15: an area whose ask may raise the sizes on it - asked coarser, or a size typed (held inside its range
    both ways), never one the user let go finer (NOTE-14's flexible shortest edge)."""
    if v.get("scale") is not None:
        return float(v["scale"]) > 1.0
    return not v.get("min_flexible") and v.get("min_m") is not None


#: VER-mark35: A MARK ASKED FINER ALONG AN EDGE IS A BAND ALONG THAT EDGE ON THE WHOLE RE-MESH TOO (VER-mark33 was the
#: local change only, and that is off by default: the same words on a whole re-mesh made a ball)
RULE_MARK_EDGE = "VER-mark35"


def _spot_ball(v: Mapping) -> bool:
    """VER-mark13: an area that is a spot marked by a click and asks for smaller elements than were there."""
    spot = v.get("spot_m")
    if not (isinstance(spot, (list, tuple)) and len(spot) == 4 and float(spot[3]) > 0):
        return False
    if v.get("scale") is not None:
        return float(v["scale"]) < 1.0
    return True


def user_sized(zone_list: list[dict], sizes: Mapping[str, Mapping]) -> list[dict]:
    """PLAN-fea-29: THE SIZES THE USER ASKED FOR, part by part (part id -> {"min_m", "max_m"}; a single part is
    Part_1). In such a part every size - its own base (the middle of the range) and every zone in it: walls,
    curves, hot spots, corners, the AI's refinements - is held inside [min, max]: a rule asking finer than min
    stops at min, unless the elements there would not build valid (PLAN-fea-30: a curve keeps 3 per
    quarter-turn), and then it is held at that limit and named (`valid_held`). What that leaves short of a rule
    is marked for the words (`crossed`, `below_accuracy`); the mesh check is held to what the size gives, so the
    ladder does not tighten it back."""
    if not sizes:
        return [dict(z) for z in zone_list]
    # NOTE-6 / PLAN-fea-32: AN AREA INSIDE A PART THE USER SIZED (a feature id with its faces) wins over its part on
    # its faces: every zone on them is held inside the area's range, and the area gets a zone of its own
    areas = {k: v for k, v in sizes.items() if v.get("faces")}
    # VER-mark13: a spot marked by a click and asked finer (or a size) is held inside the spot's ball on its faces - the
    # zones on those faces keep their sizes (a ball can only make the mesh finer, so a coarser spot stays a face ask)
    spots = {k: v for k, v in areas.items() if _spot_ball(v)}
    area_of = {str(f): k for k, v in areas.items() if k not in spots for f in v["faces"]}
    # VER-mark15: a face the user asked coarser (or typed a size for) is sized by that ask, not by a zone that runs over
    # it and other faces too (a wall's through-thickness size over fifty faces held the face asked coarser at the
    # wall's size: "coarser here" changed nothing). Such a zone keeps its size on its other faces; a zone that would
    # not build valid coarser (a round's 3 per quarter-turn, PLAN-fea-30) keeps the face.
    raised = {str(f): k for k, v in areas.items() if k not in spots and not v.get("kept") and _raises(v)
              for f in v["faces"]}
    # NOTE-55: the areas whose size typed is COARSER than a rules' size on their faces (a 2 mm sheet's walls at 1 mm under
    # faces asked "3 mm"): held at the ask on their faces as a place asked coarser is (VER-mark29), whatever the base
    lifted: set[str] = set()
    out = []
    for z in zone_list:
        zf0 = [str(f) for f in z.get("faces") or []]
        if (raised and z.get("kind") not in ("part", "corner", "edge") and valid_cap(z) is None
                and any(f in raised for f in zf0) and not all(f in raised for f in zf0)):
            cut = [f for f in zf0 if f in raised and float(z["size_m"]) < float(areas[raised[f]]["min_m"])]
            if cut:
                z = {**z, "faces": [f for f in zf0 if f not in cut], "faces_given_up": cut}
                lifted.update(raised[f] for f in cut)
        # a zone is the area's only when ALL its faces are the area's: a wall zone running over fifty faces, one of them
        # a fillet asked finer, kept its own size off the fillet (the area's own zone, below, sizes the fillet itself) -
        # held to the fillet's 0.028 mm it put fea0254 at 124 million elements (round 7)
        zf = [str(f) for f in z.get("faces") or []]
        on = ([area_of[zf[0]]] if zf and z.get("kind") != "part" and all(f in area_of for f in zf)
              and len({area_of[f] for f in zf}) == 1 else [])
        key = on[0] if on else (str(z.get("part") or "") if z.get("kind") == "part"
                                else (_part_key((z.get("faces") or [""])[0]) or "Part_1"))
        want = sizes.get(key)
        if on and want and want.get("kept") and float(z["size_m"]) > float(want.get("target_m") or 0.0) * (1 + 1e-9):
            # PLAN-fea-36: an area asked finer that keeps the rules' sizes - a zone on it coarser than its target (a
            # wall's through-thickness size on a fillet already finer) is sized as off the area: nothing refined
            on, key = [], _part_key((z.get("faces") or [""])[0]) or "Part_1"
            want = sizes.get(key)
        if (on and want and want.get("change_of")
                and _graded_to(want, 0.5 * (float(want["min_m"]) + float(want["max_m"])))):
            # VER-mark32: a place asked finer on a delivered mesh is sized by its own zone (below: the size asked on
            # its faces, graded back to what the mesh had there). A rules' zone on those faces is sized as off the
            # place - as the delivered mesh had it, size and reach. Brought to the asked size, it held it over its own
            # reach: a hole wall's wall zone held 0.56 mm for 8.4 mm into the part, then grew to the base -
            # 117,159 -> 917,293 elements, the thin spots 4 -> 1.5 mm (c08 on the console, 11 Dec)
            on, key = [], _part_key((z.get("faces") or [""])[0]) or "Part_1"
            want = sizes.get(key)
        if not want:
            out.append(dict(z))
            continue
        lo, hi = float(want["min_m"]), float(want["max_m"])
        mid = 0.5 * (lo + hi)
        size = float(z["size_m"])
        row = {**z, "user": key, "user_min_m": lo, "user_max_m": hi, "rule_size_m": size}
        typed = False
        if z.get("kind") == "part":
            # FEAREQ-new2: the part's own size is what the mesher is set to for the size typed
            new = float(want.get("set_m") or mid)
        elif want.get("min_flexible") and size < lo:
            # NOTE-14: under a flexible shortest edge a zone the rules make finer keeps its own size (the user said it
            # may go below it in places); only past the middle of the range is it brought down
            new = min(size, mid)
        elif want.get("rel_scale"):
            # VER-mark16: "finer / coarser overall" on a delivered mesh - every zone's size stepped by the same share
            # (the holes and fillets stay as much finer than the rest as they were)
            new = size * float(want["rel_scale"])
        elif on and want.get("change_of"):
            # PLAN-fea-36 on a change request (VER-9): the area's target is half (or twice) the size the delivered mesh
            # had there - a zone on it coarser than that is brought to it ("finer"), one finer keeps its size; asked
            # coarser, a zone finer than the target is raised to it
            new = min(size, mid) if float(want.get("scale") or 0.5) < 1.0 else max(size, mid)
        elif on and want.get("kept"):
            # PLAN-fea-36: an area asked finer that the accuracy rules already size at or under half the mesh round it
            # keeps the rules' sizes - never raised by a size for the whole mesh, never refined (the cast knuckle's 21
            # fillets went from 0.47 mm to 0.14 mm and the mesh from 1 to 10 million elements, 25 Nov)
            new = size
        elif on and want.get("scale"):
            # PLAN-fea-36 on an area ("finer at the fillets"): finer than the mesh round it - a zone on it coarser than
            # the target is brought to it, one already finer keeps its size (a wall's through-thickness size is never
            # set to the fillet's 0.028 mm over the wall's 1.6 mm reach: 124 million elements on fea0254); "coarser"
            # keeps what the accuracy rules make finer there
            new = min(size, mid) if float(want["scale"]) < 1.0 else size
        elif want.get("scale") is not None and float(want["scale"]) < 1.0:
            # PLAN-fea-36 / NOTE-xx: "finer" on a whole part with no number NEVER RAISES a zone - the band's low end is
            # the finest the rules gave, so the AI step's refinements at holes and fillets (finer still) were raised
            # to it and "finer, about 500k" took a plan from about 57,000 to about 30,000 elements (3 Dec)
            new = min(size, mid)
        else:
            typed = True
            new = min(max(size, lo), mid)
            vc = valid_cap(z)
            if vc is not None and vc[0] < new:
                new = max(size, vc[0])
                row["valid_held"] = vc[1]
        if on and new < size * (1 - 1e-9) and (typed or z.get("kind") == "wall"):
            # PLAN-fea-44: a rules' zone brought FINER by a size asked on its faces holds that size no farther than the
            # ask's own zone does (AREA_REACH elements), then grows away. Its reach was the rule's measure for the
            # rule's size - a wall's whole thickness, for 2 elements through it. Kept, "0.5 mm on these 5 faces" held
            # 0.5 mm through the 17 and 19 mm walls under two picked fillets, and faces 16-27 mm from any picked face
            # came out at 0.5 mm: 318,001 elements, the 5 mm typed for the whole mesh nowhere (exercise_jion, 11 Dec)
            held = AREA_REACH * new
            if float(z.get("reach_m") or 0.0) > held:
                row["reach_m"] = _r(held)
        if typed and on and new > size * (1 + 1e-9):
            lifted.add(key)                 # NOTE-55: the size typed raised a rules' size on the area's own faces
        row["size_m"] = _r(new)
        if relative(want):
            row["relative"] = True
        _accuracy(z, row, new)
        out.append(row)
    for k, v in areas.items():
        if v.get("kept"):
            continue                    # PLAN-fea-36: kept at the rules' sizes - no zone of its own
        lo, hi = float(v["min_m"]), float(v["max_m"])
        mid = 0.5 * (lo + hi)
        if k in spots:
            x, y, z, r = (float(c) for c in v["spot_m"])
            for i, f in enumerate(v["faces"], start=1):
                out.append({"id": f"UM{str(k).rsplit('_', 1)[-1]}_{i}", "kind": "mark_spot", "faces": [str(f)],
                            "size_m": _r(mid), "reach_m": _r(AREA_REACH * mid), "radius_m": _r(r),
                            "at_m": [x, y, z], "user": k, "user_min_m": lo, "user_max_m": hi,
                            "rule_size_m": _r(mid), "rule": "VER-mark13",
                            # VER-mark35: asked ALONG THE EDGE through the spot - held along that whole edge, as far
                            # in from it as the mark is big (the mesher finds the edge; none there: the ball)
                            **({"along": "edge", "rule": RULE_MARK_EDGE} if v.get("spot_along") else {})})
            continue
        # a face picked on the model (NOTE-17, Pick_n) never shares its zone id with an area found (Feature_n)
        tag = "UP" if str(k).startswith("Pick_") else "U"
        graded = _graded_to(v, mid)
        out.append({"id": f"{tag}{str(k).rsplit('_', 1)[-1]}", "kind": "area", "faces": [str(f) for f in v["faces"]],
                    "size_m": _r(mid), "reach_m": _r((GRADED_REACH if graded else AREA_REACH) * mid), "user": k,
                    "user_min_m": lo,
                    "user_max_m": hi, "rule_size_m": _r(mid), "rule": "PLAN-fea-32",
                    **({"relative": True} if relative(v) else {}),
                    # VER-mark29: asked coarser - held on its faces by that ask even below the base (the base is the
                    # coarsest far from any rule; a face held finer by the rules round it is coarsened to the ask)
                    **({"coarser": True} if v.get("scale") is not None and float(v["scale"]) > 1.0 else {}),
                    # NOTE-55: a size typed coarser than the rules' sizes on its faces is held there the same way
                    **({"coarser": True, "rule_coarser": RULE_TYPED_COARSER}
                       if k in lifted and v.get("scale") is None else {}),
                    **graded})
    return out


#: NOTE-55: a size typed for picked faces (or an area found) that is coarser than what the rules give there is held on
#: those faces whatever the base - the size field keeps every other size off them (engines/gmsh/fea_adapter._off_coarse)
RULE_TYPED_COARSER = "NOTE-55"
#: NOTE-55: the key user_words' `measured` gives the size asked for the whole mesh under (its "global" row's measure)
MEASURED_WHOLE = "(whole mesh)"


#: VER-mark30: the rule that grades a place asked finer on a delivered mesh back to the size it had there
RULE_GRADED_BACK = "VER-mark30"
#: VER-mark32: the rules' zones on a place asked finer on a delivered mesh keep their sizes (the place's own zone sizes it)
RULE_ZONES_KEPT = "VER-mark32"


def _graded_to(v: Mapping, mid: float) -> dict:
    """VER-mark30: A PLACE ASKED FINER ON A DELIVERED MESH GRADES BACK TO THE SIZE IT HAD THERE, not to the base. Its
    size grew off it at the plan's rate all the way to the part's base, so it ran finer than every size round it out
    to tens of millimetres: a 14 mm hole wall asked finer (1.12 -> 0.56 mm) took the part from 117,146 to 917,244
    elements, its neighbour faces finer and the worst shape 0.19 -> 0.078 (c08, 10 Dec). Graded back to the mesh's own
    size there it reaches only a few element layers; past that every size is the one the rules give. {} when the ask is
    not a finer change of a delivered mesh with that size known."""
    there = v.get("there_m")
    if not (v.get("change_of") and v.get("scale") is not None and float(v["scale"]) < 1.0 and there):
        return {}
    there = float(there)
    return {"graded_to_m": _r(there)} if there > mid * (1.0 + 1e-9) else {}


def relative(want: Mapping | None) -> bool:
    """NOTE-xx: a size the user asked for with NO NUMBER ("finer at the fillets", "finer at the edges") - the one step
    of PLAN-fea-36 against the mesh round it. Under an element count it moves with the count (`scaled`): the count is
    the budget and the place keeps its share of the density. A size they typed (a number) never moves (PLAN-fea-29)."""
    return want is not None and want.get("scale") is not None and not want.get("change_of")


def relative_whole(sizes: Mapping[str, Mapping] | None) -> tuple[dict, list[str]]:
    """NOTE-xx: under an element count, a WHOLE part asked finer or coarser with no number is the count's to size - the
    count says how fine the whole part is ("make it fine, about 300k" is one ask, not two that fight). Returns (the
    sizes without those, the words they were asked in)."""
    kept, gone = {}, []
    for k, v in (sizes or {}).items():
        if relative(v) and not v.get("faces"):
            gone.append(str(v.get("quote") or ""))
            continue
        kept[k] = v
    return kept, gone


#: NOTE-xx: "finer at the edges" - the record key the run's planner reads the sharp edges from, the turn across an edge
#: that makes it sharp (a fillet's tangent seam turns ~0), and how far the edge size holds off the edge (in that size)
EDGES_KEY = "fea_edges_asked"
EDGE_TURN_DEG = 30.0
EDGE_REACH = 2.0


def sharp_edges(surface, faces: set[str] | None = None) -> list[list[str]]:
    """NOTE-xx: the pairs of faces that meet along a SHARP edge (the surface turns by EDGE_TURN_DEG or more across it,
    convex or concave), by the surface's own face names - optionally only those with a face in `faces` (one part of an
    assembly). Sorted, each pair once."""
    import numpy as np

    from meshpipeline.cad.fea_features import edge_pairs
    if surface is None or not len(getattr(surface, "tris", ())):
        return []
    ep = edge_pairs(surface)
    la, lb = np.asarray(surface.label)[ep.tri_a], np.asarray(surface.label)[ep.tri_b]
    keep = (la != lb) & (ep.turn_deg >= EDGE_TURN_DEG)
    names = list(surface.names)
    pairs = {tuple(sorted((names[int(a)], names[int(b)]))) for a, b in zip(la[keep], lb[keep], strict=True)}
    if faces is not None:
        pairs = {p for p in pairs if p[0] in faces or p[1] in faces}
    return [list(p) for p in sorted(pairs, key=lambda p: (_face_sort(p[0]), _face_sort(p[1])))]


def edge_zones(asked: Mapping | None, base_m: float, zone_list: list[dict] | None = None) -> list[dict]:
    """NOTE-xx: "finer at the edges" with no number - one zone along each sharp edge (`asked`: the record's EDGES_KEY
    entry, {"pairs", "scale", "quote"}), FINER THAN THE MESH THERE: the ask's one step (half) of the size the plan
    already gives the two faces that meet at it (the finest zone on either - a wall's, a hole's - else the part's own
    size, `base_m`), held EDGE_REACH of that size off the edge, then growing as every size does. (Half the part's own
    size alone changed nothing on a part whose walls were already finer: 3 Dec lab.) Relative: under a count it moves
    with the count, so the edges keep their share of the density."""
    if not isinstance(asked, Mapping) or not asked.get("pairs") or not base_m:
        return []
    on: dict[str, float] = {}
    for z in zone_list or ():
        if z.get("kind") in ("part", "edge") or float(z.get("size_m") or 0.0) <= 0.0:
            continue
        for f in z.get("faces") or ():
            on[str(f)] = min(on.get(str(f), math.inf), float(z["size_m"]))
    k = float(asked.get("scale") or 0.5)
    out = []
    for i, (a, b) in enumerate(asked["pairs"], start=1):
        there = min(float(base_m), on.get(str(a), math.inf), on.get(str(b), math.inf))
        size = there * k
        out.append({"id": f"EDGE{i}", "kind": "edge", "faces": [str(a), str(b)], "size_m": _r(size),
                    "reach_m": _r(EDGE_REACH * size), "relative": True, "user": "edges", "rule_size_m": _r(there),
                    "quote": str(asked.get("quote") or ""), "rule": "NOTE-xx"})
    return out


#: PLAN-fea-32: how far an area's own size holds off its faces, in that size (then the sizes grow by PLAN-fea-6)
AREA_REACH = 3.0
#: VER-mark32: ...and for a place asked finer on a delivered mesh, graded back to what it had there (VER-mark30): the size
#: asked on its faces, then the plan's growth straight back - three rows to the size it had. A 60 mm hole wall asked
#: 1.1 -> 0.56 mm (c08 lab, 11 Dec): held three rows deep 117,183 -> 241,317 elements, one row 179,190, none 152,365
#: (the wall measured 0.575 mm)
GRADED_REACH = 0.0


def user_base(sizes: Mapping[str, Mapping]) -> float | None:
    """PLAN-fea-29: the base the user's sizes ask for - the middle of the coarsest range (the base is the
    ceiling; each part's own base holds inside it). An area inside a part (NOTE-6) sets no base. FEAREQ-new2: a size
    typed for the whole mesh is the size the mesher is set to for it ("set_m": gmsh builds a little over the size
    set), so it builds at the size typed."""
    mids = [float(v["set_m"]) if v.get("set_m") else 0.5 * (float(v["min_m"]) + float(v["max_m"]))
            for v in (sizes or {}).values() if not v.get("faces")]
    return max(mids) if mids else None


def shortfalls(zone_list: list[dict], n: int = 12) -> list[str]:
    """What the coarsened zones leave short of their rules, the worst first, in plain words
    (resolution_short): elements through a wall, per quarter-turn of a round."""
    rows = []
    for z in zone_list:
        if not z.get("short"):
            continue
        size = float(z["size_m"])
        where = ", ".join(z.get("faces") or []) or str(z.get("id"))
        if z["kind"] in ("wall", "wall_spot", "taper") and z.get("thickness_m"):
            got = float(z["thickness_m"]) / size
            rows.append((got / WALL_ELEMENTS, f"{where}: about {got:.2g} elements through the "
                         f"{float(z['thickness_m']) * 1e3:.3g} mm wall instead of {WALL_ELEMENTS}"))
        elif z["kind"] in ("hole", "fillet", "notch") and z.get("radius_m"):
            got = QUARTER * float(z["radius_m"]) / size
            rows.append((got / HOT_SPOT_PER_QUARTER, f"{z.get('spot') or z['id']} ({z['kind']}, radius "
                         f"{float(z['radius_m']) * 1e3:.3g} mm, {where}): about {got:.2g} elements per quarter-turn "
                         f"instead of {HOT_SPOT_PER_QUARTER}"))
        else:
            ratio = float(z.get("rule_size_m") or size) / size
            rows.append((ratio, f"{z['id']} ({z['kind']}, {where}): elements {1 / ratio:.2g} times the size its "
                         "rule asks for"))
    rows.sort(key=lambda r: r[0])
    words = [w for _r, w in rows[:n]]
    if len(rows) > n:
        words.append(f"and {len(rows) - n} more zone(s) coarser than their rule")
    return words


def finish(record: Mapping, zone_list: list[dict], hist: Histogram, *, diag_m: float, limit: int,
           levers: list[dict] | None = None, growth: float = GROWTH, scale: float = 1.0, beyond: float = 1.0,
           base_m: float | None = None) -> dict:
    """The whole plan, from the zones and their histogram (see the module text): the base size is
    the coarsest the part allows (PLAN-fea-14; times PLAN-fea-27's `scale` under the user's element
    count, the zones scaled already), and the plan fits when its estimate is within LIMIT_AIM of
    `limit` (PLAN-fea-8)."""
    # PLAN-fea-29: the base the user's sizes set (a single part's middle; an assembly's coarsest part), when larger
    base = base_size(diag_m, scale, beyond)
    if base_m:
        base = float(base_m) if not record.get("part_bases") else max(base, float(base_m))
    est = elements(hist, base, PER_H3)
    # PLAN-fea-8: a count that ran out of cubes after counting further (engines/fea_driver._histogram) is a
    # floor; under the limit it fits - a plan short of its machine steps up when it runs (RUN-3)
    fits = (hist.complete or getattr(hist, "stopped", "") == "cubes") and est <= LIMIT_AIM * float(limit)
    plan: dict = {
        "version": VERSION,
        "element": {"family": "tetrahedra", "order": 2, "solid_only": True},
        "base_size_m": _r(base), "growth": float(growth), "per_h3": PER_H3,
        "zones": zone_list, "histogram": hist.as_list(), "histogram_complete": hist.complete,
        "estimate": {"elements": int(round(est)), **({} if hist.complete else {"at_least": True})},
        "limit": {"elements": int(limit)},
        "fits": bool(fits), "levers": list(levers or []),
        **({"scale": float(scale)} if scale != 1.0 else {}),
        **({"beyond": float(beyond)} if beyond != 1.0 else {}),
        # PLAN-fea-31: the thin walls' surface rows the estimate reads at coarse sizes
        **({"histogram_surface": hist.surface_list()} if getattr(hist, "surface", None) else {}),
        # PLAN-fea-10: the cusps the adapter sets aside (metres, the mesh's unit)
        "cusps": [{"at_m": [_r(float(v) * _MM) for v in c["at_mm"]], "faces": list(c.get("faces") or []),
                   "angle_deg": c.get("angle_deg")} for c in record.get("cusps") or []],
    }
    # PLAN-fea-17: an assembly's parts, its staged file and how they are joined (the driver's)
    if record.get("assembly_plan"):
        plan["assembly"] = dict(record["assembly_plan"])
    # PLAN-fea-12: the micro details far below the element this plan asks for AT them - the finest zone that names
    # one of the detail's faces, else the base. It was the finest element anywhere on the part, so a 0.013 mm strip
    # under 0.85 mm elements was dropped because a hole elsewhere asked for 0.108 mm (abc_00014702_015, Dec 2026)
    plan["micro"] = [{"kind": m.get("kind"), "size_mm": m.get("size_mm"), "faces": list(m.get("faces") or []),
                      "points_m": [[_r(float(v) * _MM) for v in p] for p in m.get("points_mm") or []]}
                     for m in record.get("micro") or []
                     if float(m.get("size_mm") or 0.0) < MICRO_KEEP * size_at(m.get("faces") or [], zone_list, base) / _MM]
    rounds = micro_rounds(record)
    if rounds:
        plan["micro_rounds"] = rounds          # PLAN-fea-12 (absent when there is none: the plan is as before)
    cosmetic = cosmetic_fillets(record)
    if cosmetic:
        plan["cosmetic"] = cosmetic            # PLAN-fea-24 (absent when there is none)
    edge_breaks = round_walls(record)
    if edge_breaks:
        plan["round_walls"] = edge_breaks      # PLAN-fea-25 (absent when there is none)
    slow = slow_ratio(zone_list, float(base))
    if slow:
        plan["slow"] = slow                    # PLAN-fea-26 (absent when the sizes are not that far apart)
    plan["words"] = words(record, plan)
    plan["decisions"] = decisions(record, plan)
    return plan


def micro_rounds(record: Mapping) -> list[dict]:
    """PLAN-fea-12: the rounds kept only for their shape that are under ROUND_MICRO of their part - no zone of
    their own (zones() leaves them out), named."""
    # the faces of the holes, fillets and notches (a cosmetic fillet's too: PLAN-fea-24 names those itself);
    # a sharp corner's faces may be micro rounds, as zones() reads them
    spot = {str(f) for h in record.get("hot_spots") or []
            if h.get("type") != "sharp_corner" for f in h.get("faces") or []}
    out = []
    for name, row in sorted((record.get("faces") or {}).items(), key=lambda kv: _face_order(kv[0])):
        r = _f((row or {}).get("radius_mm"))
        if r is not None and name not in spot and r < ROUND_MICRO * _part_diag(record, name):
            out.append({"face": name, "radius_mm": r})
    return out


def linear(plan: Mapping) -> bool:
    """FEAW-new1: whether this plan builds 4-node (linear) tetrahedra - only when the user asked for them."""
    return int((plan.get("element") or {}).get("order") or 2) == 1


def asked_order(req: Mapping | None) -> int | None:
    """FEAW-new1: the element order the user's requirements (typed or saved, engines/mesh_requirements) ask of a
    solid: 1 for linear elements, None otherwise (quadratic asked, or nothing: the plan's own order 2 stands)."""
    return 1 if ((req or {}).get("kind") or {}).get("order") == "linear" else None


def with_order(plan: dict, req: Mapping | None) -> dict:
    """FEAW-new1: the plan set to the element order the user asked (`asked_order`); unchanged, the very same dict,
    when they asked none - so a plan with nothing asked stays byte-identical."""
    order = asked_order(req)
    if order is not None:
        plan["element"] = {**(plan.get("element") or {}), "order": order}
    return plan


def limit_named(estimate: int, limit: int, coarsened: bool = False) -> bool:
    """NOTE-new3: whether the plan's lines name the element limit - only when it shaped the plan (coarsened to fit)
    or the plan is within LIMIT_NAMED_WITHIN of it."""
    return bool(coarsened) or int(estimate) * LIMIT_NAMED_WITHIN >= int(limit)


def words(record: Mapping, plan: Mapping) -> list[str]:
    """The plan in plain words (design 3.8: what was refined and why, where corners were capped)."""
    zs = plan["zones"]
    est = plan["estimate"]["elements"]
    limit = int((plan.get("limit") or {}).get("elements") or ELEMENT_LIMIT)
    scale = float(plan.get("scale") or 1.0)
    if float(plan.get("beyond") or 1.0) > 1.0:
        first = (f"The mesh sized to your element count: the base element size is {plan['base_size_m'] * 1e3:.3g} mm, "
                 "and every size was made coarser to reach the count (what that costs is said below).")
    elif scale != 1.0:
        first = (f"The mesh sized to your element count: the base element size is {plan['base_size_m'] * 1e3:.3g} mm "
                 f"(a tenth of the part's diagonal, times {scale:.3g}), and every rule below makes it finer where it asks to, "
                 "scaled by the same factor.")
    else:
        first = (f"The mesh the rules recommend: the base element size is {plan['base_size_m'] * 1e3:.3g} mm (a tenth "
                 "of the part's diagonal), and every rule below makes it finer where it asks to.")
    out = [first, ("4-node tetrahedra (linear), as you asked, a solid mesh; every CAD face is a named group."
                   if linear(plan) else "Quadratic tetrahedra (10-node), a solid mesh; every CAD face is a named group.")]
    out.extend(target_words(plan))
    out.extend(user_words(plan))
    out.extend(edge_words(plan))
    out.extend(assembly_words(plan.get("assembly") or {}))
    walls = [z for z in zs if z["kind"] == "wall" and z["size_m"] < plan["base_size_m"]]
    if walls:
        thin = min(walls, key=lambda z: z["thickness_m"])
        # NOTE-13: a count the notes asked (engines/control_appliers.fea_wall_elements) is said as theirs
        counted = int(thin.get("wall_elements") or 0) if "as your notes ask" in str(thin.get("why") or "") else 0
        lead = (f"Walls: {counted} elements through every wall, as your notes ask." if counted
                else f"Walls: at least {WALL_ELEMENTS} elements through every wall.")
        out.append(f"{lead} {len(walls)} face(s) sit on "
                   f"walls thin enough to need it; the thinnest, {thin['thickness_m'] * 1e3:.3g} mm thick, gets "
                   f"{thin['size_m'] * 1e3:.3g} mm elements.")
    in_runs = [z for z in zs if z["kind"] == "wall_spot" and z.get("run") and z["size_m"] < plan["base_size_m"]]
    if in_runs:
        # PLAN-fea-43: said by the runs, never by their balls' count
        t = min(in_runs, key=lambda z: z["thickness_m"])
        out.append(f"{len({z['run'] for z in in_runs})} place(s) where a wall thins with no edge along it are sized in "
                   f"bands round the thinnest part, finest there and growing away from it; the thinnest, "
                   f"{t['thickness_m'] * 1e3:.3g} mm on {t['faces'][0]}, gets {t['size_m'] * 1e3:.3g} mm elements.")
    spots_thin = [z for z in zs if z["kind"] == "wall_spot" and not z.get("run")
                  and z["size_m"] < plan["base_size_m"]]
    if spots_thin:
        t = min(spots_thin, key=lambda z: z["thickness_m"])
        out.append(f"{len(spots_thin)} spot(s) where a wall is thin only in places get their own elements there, "
                   f"not across the whole face; the thinnest, {t['thickness_m'] * 1e3:.3g} mm on {t['faces'][0]}, gets "
                   f"{t['size_m'] * 1e3:.3g} mm elements.")
    bands = [z for z in zs if z["kind"] == "taper" and z["size_m"] < plan["base_size_m"]]
    if not (walls or spots_thin or in_runs or bands):
        # (only when no wall binds at all: said beside "N face(s) sit on walls thin enough" it read as both at once)
        out.append(f"Walls: at least {WALL_ELEMENTS} elements through every wall; the base size already gives "
                   "that everywhere.")
    if bands:
        # PLAN-fea-42: said by the edges, never by the bands' count
        edges = {tuple(z["faces"][:2]) for z in bands}
        t = min(bands, key=lambda z: z["thickness_m"])
        out.append(f"{len(edges)} edge(s) where a wall thins towards the edge are sized in bands along the edge, "
                   f"finest at the edge and growing away from it; the thinnest, {t['thickness_m'] * 1e3:.3g} mm, "
                   f"gets {t['size_m'] * 1e3:.3g} mm elements.")
    spots = [z for z in zs if z["kind"] in ("hole", "fillet", "notch")]
    if spots:
        by: dict[str, int] = {}
        for z in spots:
            by[z["kind"]] = by.get(z["kind"], 0) + 1
        said = ", ".join(f"{n} {k}{'' if n == 1 else ('es' if k == 'notch' else 's')}" for k, n in by.items())
        finest = min(spots, key=lambda z: z["size_m"])
        base = plan["base_size_m"]
        if finest["size_m"] < base:
            refined = sum(1 for z in spots if z["size_m"] < base)
            out.append(f"Hot spots: {said}. At least {HOT_SPOT_PER_QUARTER} elements per quarter-turn of each round; "
                       f"{refined} refined below the base size, the finest, {finest['spot']}, to "
                       f"{finest['size_m'] * 1e3:.3g} mm elements.")
        else:
            out.append(f"Hot spots: {said}. At least {HOT_SPOT_PER_QUARTER} elements per quarter-turn of each round; "
                       "the base size is already that fine at every one of them.")
    corners = [z for z in zs if z["kind"] == "corner" and z["size_m"] < plan["base_size_m"]]
    if corners:
        out.append(f"Sharp inside corners: {len(corners)} capped at a quarter of the wall beside them (the "
                   "finest at {:.3g} mm). Their stress never settles under refinement, so refining further "
                   "would only add elements.".format(min(z["size_m"] for z in corners) * 1e3))
    joins = [z for z in zs if z["kind"] == "junction" and z["size_m"] < plan["base_size_m"]]
    if joins:
        out.append(f"Junctions: {len(joins)} place(s) where a thin section runs into a much thicker one (a root or a "
                   f"neck), where the load turns. Each gets {STRESS_WALL_ELEMENTS} elements through the thinner wall "
                   "where they meet (the finest at {:.3g} mm), growing smoothly away.".format(
                       min(z["size_m"] for z in joins) * 1e3))
    necks = [z for z in zs if z["kind"] == "section" and z["size_m"] < plan["base_size_m"]]
    blends = [z for z in zs if z["kind"] == "blend" and z["size_m"] < plan["base_size_m"]]
    if necks:
        out.append(f"Roots and necks: the thicker section each thin one runs into gets {SECTION_ELEMENTS} elements "
                   f"through it, held {SECTION_DEPTHS:g} section depths along it"
                   + (f", and its {len(blends)} blend face(s) {BLEND_PER_QUARTER} per quarter-turn" if blends else "")
                   + " (the finest at {:.3g} mm), growing smoothly away.".format(
                       min(z["size_m"] for z in necks + blends) * 1e3))
    rounds = [z for z in zs if z["kind"] == "round" and z["size_m"] < plan["base_size_m"]]
    if rounds:
        out.append(f"{len(rounds)} other round face(s) keep their shape: {ROUND_PER_QUARTER} elements per quarter-turn.")
    lying = [list(c.get("faces") or []) for c in record.get("coincident") or []]
    if lying:
        named = "; ".join(" and ".join(f) for f in lying[:6]) + (f" and {len(lying) - 6} more" if len(lying) > 6 else "")
        out.append(f"Faces lying on each other: {len(lying)} pair(s) of faces of one part lie on top of each other "
                   f"with no material between them ({named}) - a skin of no thickness in the CAD. They set no wall "
                   "size: the wall there is read past them.")
    small = plan.get("micro_rounds") or []
    if small:
        out.append(f"{len(small)} round face(s) far smaller than their part (the smallest of radius "
                   f"{min(float(m['radius_mm']) for m in small):.3g} mm) are edge breaks the elements' curved sides "
                   "follow; they get no elements of their own.")
    cosmetic = plan.get("cosmetic") or []
    if cosmetic:
        c = min(cosmetic, key=lambda x: x["radius_mm"])
        out.append(f"Cosmetic fillets: {len(cosmetic)} fillet(s) far smaller than the wall they sit in (the smallest, "
                   f"radius {c['radius_mm']:.3g} mm on {c['faces'][0]} in a {c['wall_mm']:.3g} mm wall) are meshed at "
                   "the size around them, not refined: they do not change the part's stiffness or the stress away "
                   "from them. The stress right at them is not resolved - it will read lower than the true peak. If "
                   "a peak there matters (fatigue, a crack starting there), ask for those fillets to be refined.")
    edge_breaks = plan.get("round_walls") or []
    if edge_breaks:
        e = min(edge_breaks, key=lambda x: x["reading_mm"])
        out.append(f"{len(edge_breaks)} small round face(s) read a 'wall' only across their own edge break (the "
                   f"thinnest, {e['reading_mm']:.3g} mm on {e['face']}, of radius {e['radius_mm']:.3g} mm). That is "
                   "no wall, so it sets no size; the faces beside each round still keep at least "
                   f"{WALL_ELEMENTS} elements through any real wall there.")
    cusps = plan.get("cusps") or []
    if cusps:
        out.append(f"Cusps: {len(cusps)} place(s) where two CAD edges of a face meet at almost no angle, or a "
                   "fillet or blend runs out to a point, so the material runs to nothing there. No element there "
                   "can be well shaped at any size: the ones touching them that miss the quality limits get "
                   "straight sides and are set aside, and the delivery names each place.")
    micro = plan.get("micro") or []
    if micro:
        smallest = min(float(m.get("size_mm") or 0.0) for m in micro)
        out.append(f"Micro details: {len(micro)} CAD edge(s) or face(s) far smaller than the elements there "
                   f"(the smallest {smallest:.3g} mm). The mesh cannot follow them: the elements on them get "
                   "straight sides and are set aside, and the delivery names each one. Stress right at them is "
                   "not resolved - on a gear, that includes the contact stress at the tooth tips.")
    out.append("Curved elements: an element that curving onto the CAD would leave worse than straight keeps "
               "straight sides.")
    out.append(f"Sizes grow by at most {plan.get('growth', GROWTH)} from one element to the next away from "
               "these spots.")
    coarse = plan.get("coarsened") or {}
    if coarse:
        floors = coarse.get("floors_m") or {}
        if floors:
            done = "; ".join(f"{KIND_WORDS.get(k, k)} to {float(v) * 1e3:.3g} mm" for k, v in floors.items())
            kept = [KIND_WORDS.get(k, k) for k in coarse.get("kept") or []]
            out.append(f"The rules need {coarse['needed_words']}, more than the {limit:,}-element limit allows: the "
                       f"low-stress zones were made coarser first, each only as far as it had to be ({done}), never "
                       "past 1 element through any wall or 3 per quarter-turn of any round"
                       + (f"; {', '.join(kept)} kept the sizes their rules ask for" if kept else "")
                       + ". What that leaves short: " + ("; ".join(plan.get("resolution_short") or []) or "nothing")
                       + ".")
        else:
            out.append(f"The rules need {coarse['needed_words']}, more than the {limit:,}-element limit allows: the "
                       f"finest zones were made coarser - to {float(coarse['zone_floor_m']) * 1e3:.3g} mm - until it "
                       "fits, never past 1 element through any wall or 3 per quarter-turn of any round. What that "
                       "leaves short: " + "; ".join(plan.get("resolution_short") or []) + ".")
        if coarse.get("at_minimums"):
            out.append("Even with every zone at those minimums the part needs more than the limit: meshed so "
                       "anyway, as the least resolution that keeps every element valid.")
        if coarse.get("over_memory"):
            out.append("That least valid mesh may be more than the mesh job's memory holds; it is meshed anyway, "
                       "and if the memory runs out the result says so.")
    out.append(f"Estimated before meshing: about {est:,} elements"
               + (f" (the limit is {limit:,})." if limit_named(est, limit, bool(coarse)) else "."))
    slow = plan.get("slow") or {}
    if slow:
        out.append(f"Slow to mesh: element sizes here run from {slow['base_mm']:.3g} mm down to {slow['finest_mm']:.3g} mm "
                   f"({slow['zone']}, {slow['ratio']:,.0f} to 1). Sizes that far apart make the surface stage slow on "
                   "every face the small zones touch, so this run may take a long time.")
    for lever in plan.get("levers") or []:
        out.append(str(lever.get("words") or ""))
    return [w for w in out if w]


#: the zone kinds a held minimum is said for, in plain words, with what it keeps
_HELD_WORDS = {"PLAN-fea-3": f"{WALL_ELEMENTS} elements through their wall",
               "PLAN-fea-7": f"{ROUND_PER_QUARTER} elements per quarter-turn of their curve",
               "PLAN-fea-5": "their cap at a quarter of the wall beside them",
               "PLAN-fea-28": "their base at a fifth of their part"}


def _n(v) -> str:
    """An element count in plain words: 1.04M, 640k, 9,500."""
    x = float(v)
    if x >= 1e9:
        return f"{x / 1e9:.3g} billion"
    if x >= 1e6:
        return f"{x / 1e6:.3g}M"
    if x >= 1e4:
        return f"{x / 1e3:.3g}k"
    return f"{int(round(x)):,}"


def held_words(z: Mapping) -> str:
    """The minimum that held one zone, where it is: 'the 4 mm wall under Face_7'."""
    where = (z.get("faces") or [z.get("id")])[0]
    if z.get("held") == "PLAN-fea-3" and z.get("thickness_m"):
        return f"{WALL_ELEMENTS} elements through the {float(z['thickness_m']) * 1e3:.3g} mm wall under {where}"
    if z.get("held") == "PLAN-fea-7" and z.get("radius_m"):
        return (f"{ROUND_PER_QUARTER} elements per quarter-turn of the radius "
                f"{float(z['radius_m']) * 1e3:.3g} mm curve of {where}")
    return f"{_HELD_WORDS.get(str(z.get('held')), 'its minimum')} ({where})"


def held_zones(zone_list: list[dict], base_m: float) -> list[dict]:
    """The zones a minimum held under PLAN-fea-27 that still size the mesh (finer than the base)."""
    return [z for z in zone_list if z.get("held") and float(z["size_m"]) < float(base_m)]


def binding(zone_list: list[dict], base_m: float = math.inf) -> dict | None:
    """The held zone a lower count would break first: the thinnest held wall, else the smallest held
    curve, else any held zone (PLAN-fea-27's words)."""
    held = [z for z in held_zones(zone_list, base_m) if z.get("held") != "PLAN-fea-5"]
    walls = [z for z in held if z["held"] == "PLAN-fea-3" and z.get("thickness_m")]
    if walls:
        return min(walls, key=lambda z: float(z["thickness_m"]))
    curves = [z for z in held if z["held"] == "PLAN-fea-7" and z.get("radius_m")]
    if curves:
        return min(curves, key=lambda z: float(z["radius_m"]))
    return held[0] if held else None


#: AI-fea-4: the AI step that reads the notes gave no answer (and no saved one): a count in them is not applied
UNREAD_WORDS = ("If your notes asked for an element count, it was not applied this run: the AI step that reads "
                "your notes did not answer, so the mesh is the rules' own plan.")
UNREAD_REMARK = ("any element count you asked for was not applied this run: the AI step that reads your notes did "
                 "not answer, so the mesh is the rules' own plan.")


def asked_words(t: Mapping) -> str:
    """The count the user named, as they asked it: "about 1M", "between 700k and 1.5M", "at most 300k"."""
    if t.get("mode") == "range" and t.get("low") is not None:
        return f"between {_n(t['low'])} and {_n(t['high'])}"
    said = {"at_most": "at most", "at_least": "at least"}.get(str(t.get("mode")), "about")
    return f"{said} {_n(t['asked'])}"


def _thinnest(zs: list[dict], kinds: tuple[str, ...]) -> dict | None:
    sel = [z for z in zs if z.get("kind") in kinds and _f(z.get("thickness_m"))]
    return min(sel, key=lambda z: float(z["thickness_m"])) if sel else None


def crossed_words(zs: list[dict], *, why: str) -> list[str]:
    """The accuracy minimums a choice of the user's crossed, where, and what it costs, in plain words (no rule ids):
    walls under 2 elements through, curves under 4 per quarter-turn, hot spots under the stress size, corners
    coarser than their cap - and the curves a validity limit held. `why`: what crossed them ("your count", "your
    sizes")."""
    out: list[str] = []
    walls = [z for z in zs if z.get("crossed") == "PLAN-fea-3" and z.get("kind") in ("wall", "wall_spot", "taper")]
    if walls:
        w = _thinnest(walls, ("wall", "wall_spot", "taper")) or walls[0]
        got = float(w["thickness_m"]) / float(w["size_m"])
        # never a face's own id ("52.4 mm under Face_2", 10 Dec): the wall is said by its thickness
        out.append(f"Because of {why}, {len(walls)} wall(s) get fewer than {WALL_ELEMENTS} elements through them; the "
                   f"thinnest, {float(w['thickness_m']) * 1e3:.3g} mm thick, gets about "
                   f"{got:.2g} elements across, so bending stress in those walls is less accurate.")
    curves = [z for z in zs if z.get("crossed") == "PLAN-fea-7"]
    if curves:
        c = min(curves, key=lambda z: QUARTER * float(z.get("radius_m") or 0.0) / float(z["size_m"]))
        got = QUARTER * float(c.get("radius_m") or 0.0) / float(c["size_m"])
        out.append(f"Because of {why}, {len(curves)} curved face(s) get fewer than {ROUND_PER_QUARTER} elements per "
                   f"quarter-turn (the coarsest about {got:.2g}, on {(c.get('faces') or [c['id']])[0]}), so their shape "
                   "is followed less closely and the stress on them is less accurate.")
    low = [z for z in zs if z.get("below_accuracy")]
    if low:
        worst = min(low, key=lambda z: float(z.get("per_quarter") or HOT_SPOT_PER_QUARTER))
        names = ", ".join(str(z.get("spot") or z["id"]) for z in low[:6]) + (f" and {len(low) - 6} more" if len(low) > 6 else "")
        out.append(f"{len(low)} hot spot(s) ({names}) are coarser than the size their peak stress needs "
                   f"({HOT_SPOT_PER_QUARTER} per quarter-turn and {STRESS_WALL_ELEMENTS} through the wall beside it; the "
                   f"coarsest has about {float(worst.get('per_quarter') or HOT_SPOT_PER_QUARTER):.2g} per quarter-turn): "
                   "the peak stress there is less accurate.")
    corners = [z for z in zs if z.get("crossed") == "PLAN-fea-5"]
    if corners:
        out.append(f"{len(corners)} sharp inside corner(s) are coarser than a quarter of the wall beside them.")
    held = [z for z in zs if z.get("valid_held") == "curve" and (z.get("user") or z.get("crossed")
                                                                   or float(z["size_m"]) < float(z.get("user_min_m") or 0))]
    if held:
        c = min(held, key=lambda z: float(z.get("radius_m") or 0.0))
        out.append(f"{len(held)} small curve(s) were kept finer than asked - at {VALID_PER_QUARTER} elements per "
                   f"quarter-turn - because coarser elements there cannot be built valid (the smallest, radius "
                   f"{float(c.get('radius_m') or 0.0) * 1e3:.3g} mm, gets {float(c['size_m']) * 1e3:.3g} mm elements).")
    return out


#: PLAN-fea-45: the walls a size the user typed holds coarser than 2 elements through - said as held, everywhere
RULE_HELD_WALLS = "PLAN-fea-45"
#: PLAN-fea-45: what the user can say to have the walls' own count back (control:wall_elements, NOTE-13)
HELD_WALLS_WAY_BACK = "say \"2 elements through the thin walls\" to get the finer size there"


def held_walls(zones) -> dict | None:
    """PLAN-fea-45 (dev, 12 Dec, exercise_jion, "2 mm on the whole part"): THE WALLS A SIZE THE USER TYPED HOLDS COARSER
    THAN THE RULE'S COUNT THROUGH THEM (user_sized marks them `crossed` PLAN-fea-3; Areen, 11 Dec: a typed size holds
    on thin walls too, warned). The plan said the rule's 0.76 mm and "2 through" at the thinnest while the mesh was
    built at the 2 mm asked, and the check held it to 2 planned. {"walls", "thickness_mm", "size_mm", "rules_size_mm",
    "through" (elements across the thinnest at the size held), "faces", "rule"} for the thinnest of them; None when
    no wall is held (nothing typed, or a count through the walls asked: it wins and clears the mark). Pure."""
    walls = [z for z in zones or () if isinstance(z, Mapping) and z.get("crossed") == "PLAN-fea-3"
             and z.get("kind") in ("wall", "wall_spot", "taper") and z.get("user") and not z.get("count_wins")
             and _f(z.get("thickness_m")) and _f(z.get("size_m"))]
    if not walls:
        return None
    w = min(walls, key=lambda z: float(z["thickness_m"]) / float(z["size_m"]))
    t, h = float(w["thickness_m"]), float(w["size_m"])
    rule = _f(w.get("rule_size_m"))
    return {"walls": len(walls), "thickness_mm": round(t * 1e3, 4), "size_mm": round(h * 1e3, 4),
            **({"rules_size_mm": round(rule * 1e3, 4)} if rule else {}),
            "through": round(t / h, 2), "faces": [str(f) for f in w.get("faces") or ()][:4],
            "rule": RULE_HELD_WALLS}


def held_walls_words(h: Mapping | None) -> str:
    """PLAN-fea-45: the held walls in one plain sentence, said before the run as a warning the user can act on - "2 mm
    held on the thin walls as you asked: about 0.76 elements through the 1.52 mm wall at Face_7 (57 walls get fewer than
    2); say ... to get the finer size there". "" with none. Pure."""
    if not h:
        return ""
    at = f" at {h['faces'][0]}" if h.get("faces") else ""
    n = int(h.get("walls") or 1)
    more = f" ({n} walls get fewer than {WALL_ELEMENTS})" if n > 1 else ""
    return (f"{float(h['size_mm']):.3g} mm held on the thin walls as you asked: about {float(h['through']):.2g} "
            f"elements through the {float(h['thickness_mm']):.3g} mm wall{at}{more}, so bending stress there is less "
            f"accurate; {HELD_WALLS_WAY_BACK}.")


def held_walls_built_words(h: Mapping | None, built: Mapping | None) -> str:
    """CHAT-N6 (dev, 12 Dec, exercise_jion at 2 mm): after the run the held walls were said twice in one line ("held by
    the size you asked: 2 mm held ... as you asked") and with the PLANNED 0.76 through the 1.52 mm wall, beside the
    panel's measured 0.9 and the chat's 0.86. After a run they are said once, from the mesh: "your 2 mm was held, so the
    thinnest gets about 0.86 elements through (1.68 mm wall at Face_7); 57 walls get fewer than 2. Say ... to refine
    them." `built` = {"through", "thickness_mm"?, "face"?, "fewer"?} as measured (verdict_limits.through_wall_built);
    without a measured count the plan's words stand, marked planned. "" with nothing held. Pure."""
    if not h:
        return ""
    size = f"{float(h['size_mm']):.3g}"
    got = (built or {}).get("through")
    if not isinstance(got, (int, float)) or isinstance(got, bool):
        return f"Planned before the run: {held_walls_words(h)}"
    t = (built or {}).get("thickness_mm")
    face = (built or {}).get("face")
    place = (f" ({float(t):.3g} mm wall{f' at {face}' if face else ''})" if isinstance(t, (int, float))
             else f" (at {face})" if face else "")
    n = (built or {}).get("fewer")
    many = (f"; {int(n)} wall{'' if int(n) == 1 else 's'} get{'s' if int(n) == 1 else ''} fewer than {WALL_ELEMENTS}"
            if isinstance(n, int) and not isinstance(n, bool) and n > 1 else "")
    from meshpipeline.contracts.narration import wall_count
    return (f"your {size} mm was held, so the thinnest gets about {wall_count(got)} elements through{place}{many}. "
            f"Say \"{WALL_ELEMENTS} elements through the thin walls\" to refine them.")


def held_walls_card(h: Mapping | None) -> str:
    """PLAN-fea-45: the held walls as the plan card's one short row - "2 mm held: about 0.76 elements through the
    1.52 mm wall" (the full sentence is the chat's and the result's). "" with none. Pure."""
    if not h:
        return ""
    return (f"{float(h['size_mm']):.3g} mm held: about {float(h['through']):.2g} elements through the "
            f"{float(h['thickness_mm']):.3g} mm wall")


def _one_part(plan: Mapping) -> bool:
    """True when the model is a single part: no assembly, no face named Part_k_Face_j, at most one part sized whole."""
    if plan.get("assembly"):
        return False
    zs = [z for z in plan.get("zones") or [] if isinstance(z, Mapping)]
    sizes = {k: v for k, v in (plan.get("user_sizes") or {}).items() if isinstance(v, Mapping)}
    faces = [str(f) for z in zs for f in z.get("faces") or []] + [str(f) for v in sizes.values()
                                                                   for f in v.get("faces") or []]
    if any(_part_key(f) for f in faces):
        return False
    parts = {str(z["part"]) for z in zs if z.get("part")} | {str(k) for k, v in sizes.items() if not v.get("faces")}
    return len(parts) <= 1


def _part_said(v: Mapping, pid: str, one: bool, names: Mapping[str, str] | None = None) -> str:
    """A part as the user knows it: its own name from the file, else "your part" on a one-part model - never the
    internal "Part_1" (owner, 10 Dec) - else "part k" among the others, as the Parts list names it (NOTE-52; `names`:
    the plan's own part names, part_sizes)."""
    from meshpipeline.contracts import body_names as BN
    own = BN.readable(v.get("name")) or BN.readable((names or {}).get(pid))
    return BN.said(pid, {pid: own}, one=one)


def user_words(plan: Mapping, measured: Mapping[str, tuple[float, bool | None]] | None = None) -> list[str]:
    """PLAN-fea-29 in plain words: each part the user sized, what it got, and what that leaves short. `measured`
    (NOTE-55, after meshing): an ask's id -> (the size measured on its faces in mm, met or not) - then that ask is
    said as built, never as planned (one story: "meshed at 3 mm" beside "not met: about 1.02 mm", 11 Dec)."""
    sizes = plan.get("user_sizes") or {}
    one = _one_part(plan)
    finer = plan.get("finer")
    if finer is None and sizes:
        from meshpipeline.engines.fea_part_sizes import finer_outcomes
        finer = finer_outcomes(sizes)
    # PLAN-fea-36: each area asked "finer" with no number - half the mesh round it, or kept at the rules' sizes
    out: list[str] = [str(r["words"]) for r in finer or [] if r.get("words")]
    if not sizes:
        return out
    zs = list(plan.get("zones") or [])
    # NOTE-52: the parts' own names, as the plan measured them (its part sizes)
    names = {str(p["id"]): str(p.get("name") or "") for p in (plan.get("part_sizes") or {}).get("parts") or []
             if isinstance(p, Mapping) and p.get("id")}
    by: dict[tuple[float, float], list[str]] = {}
    for pid, v in sizes.items():
        if v.get("faces") and "target_m" in v:
            continue                        # said above
        if v.get("scale"):
            # PLAN-fea-36: "finer" / "coarser" on a whole part, with no number
            # (an area asked so, NOTE-6: its own zone's size)
            got_m = next((float(z["size_m"]) for z in zs
                          if z.get("user") == pid and z.get("kind") in ("part", "area")),
                         0.5 * (float(v["min_m"]) + float(v["max_m"])))
            finer = float(v["scale"]) < 1.0
            out.append(f"You asked for {'finer' if finer else 'coarser'} elements on {_part_said(v, pid, one, names)}: its own "
                       f"size is {'halved' if finer else 'doubled'}, from {float(v.get('rule_m') or 0) * 1e3:.3g} mm to "
                       f"{got_m * 1e3:.3g} mm; " + ("what was already finer there keeps its size." if finer else
                                                   "walls, rounds and hot spots keep the sizes their accuracy needs."))
            continue
        by.setdefault((float(v["min_m"]), float(v["max_m"])), []).append(pid)
    for (lo, hi), ids in sorted(by.items()):
        own = [z for z in zs if z.get("user") in ids]
        finest = min([float(z["size_m"]) for z in own if z.get("kind") != "part"] or [0.5 * (lo + hi)])
        # WHAT THE PARTS REALLY GOT: an area inside them sized on its own (NOTE-6, PLAN-fea-32/36 - "finer at the
        # fillets", or a change asked on the delivered mesh, VER-9) holds its zones under its own key, so the part's
        # zones alone said the size the mesh had before it ("nothing finer than 1.2 mm" beside a 0.6 mm area)
        areas = {k: v for k, v in sizes.items() if v.get("faces")
                 and (_part_key(sorted(str(f) for f in v["faces"])[0]) or "Part_1") in ids}
        inside = [z for z in zs if z.get("user") in areas and float(z.get("size_m") or 0.0) > 0.0]
        built = min([finest] + [float(z["size_m"]) for z in inside])
        finer_area = next((str(areas[str(z["user"])].get("name") or z["user"]) for z in
                           sorted(inside, key=lambda z: float(z["size_m"])) if built < finest * (1 - 1e-6)), "")
        rng = f"{lo * 1e3:.3g} mm" if abs(hi - lo) < 1e-12 else f"{lo * 1e3:.3g}-{hi * 1e3:.3g} mm"
        said = [_part_said(sizes[i], i, one, names) for i in ids[:8]]
        asked = ""
        # FEAREQ-new3: a size the parts reader read is said in the user's own words, never as the range held round it
        # ("You asked for 1-3 mm elements" for "2 mm elements")
        quote = str(sizes[ids[0]].get("quote") or "").strip() if len(ids) == 1 else ""
        meshed, held = 0.5 * (lo + hi), ""
        if all(sizes[i].get("whole") for i in ids):
            # PLAN-fea-33: a size asked for the whole mesh (engines/fea_requirements) is said once, not per part; sized
            # by edge lengths alone, it is said as asked - the range is the rules' size, not theirs
            ids, said = ids[:1], [str(sizes[ids[0]].get("name") or "the whole mesh")]
            asked = str(sizes[ids[0]].get("asked") or "")
            v0 = sizes[ids[0]]
            from meshpipeline.engines.fea_requirements import CAP_RATIO, SET_PER_BUILT
            if v0.get("cap_m") and v0.get("set_m") and float(v0["set_m"]) < meshed * SET_PER_BUILT * (1 - 1e-6):
                # FEAREQ-new1: the longest edge typed wins over the size typed - said with both numbers
                meshed = float(v0["set_m"]) / SET_PER_BUILT
                cap_mm = float(v0.get("cap_mm") or float(v0["cap_m"]) * CAP_RATIO * 1e3)
                held = f" (finer than {0.5 * (lo + hi) * 1e3:.3g} mm, so no edge is over {cap_mm:.3g} mm)"
        elif quote:
            asked = f'"{quote}"'
        line = (f"You asked for {asked or f'{rng} elements'} on {', '.join(said)}"
                f"{' and more' if len(ids) > 8 else ''}: {'its elements are' if asked else 'they are'} meshed at "
                f"{meshed * 1e3:.3g} mm{held}, and nothing in them finer than "
                f"{max(min(built, meshed), 0.0) * 1e3:.3g} mm"
                + (f" (at {finer_area}, where you asked for finer)" if finer_area else ""))
        got = [measured[i] for i in ids if i in (measured or {})]
        if all(sizes[i].get("whole") for i in ids) and MEASURED_WHOLE in (measured or {}):
            # NOTE-55: the size for the whole mesh said as its row measured it on the built mesh, never the setting
            # ("meshed at 5 mm, and nothing in them finer than 1.83 mm" beside "about 2.93 mm": dev, job 19ec1c38)
            mm, met = measured[MEASURED_WHOLE]
            ask_mm = 0.5 * (lo + hi) * 1e3
            how = ("" if met is not False else
                   f", finer than the {ask_mm:.3g} mm asked" if mm < ask_mm else f", coarser than the {ask_mm:.3g} mm asked")
            out.append(f"You asked for {asked or f'{rng} elements'} on {', '.join(said)}: its elements came out at "
                       f"about {mm:.3g} mm{how}.")
            continue
        if got and len(got) == len(ids):
            # NOTE-55: said as measured on the built mesh - the same number as the ask's own row in the result
            short = [g for g in got if g[1] is False]
            line = (f"You asked for {asked or f'{rng} elements'} on {', '.join(said)}"
                    f"{' and more' if len(ids) > 8 else ''}: {'its elements' if asked else 'they'} came out at about "
                    f"{(short or got)[0][0]:.3g} mm" + (f", not the {0.5 * (lo + hi) * 1e3:.3g} mm asked." if short else "."))
            out.append(line)
            continue
        across = max([float(z.get("diag_m") or 0.0) for z in own if z.get("kind") == "part"] or [0.0])
        if 0.0 < across < 3.0 * 0.5 * (lo + hi):
            # NOTE-14: a size larger than the part itself is no size it is meshed at - said as the result's row says it
            # (mesh_requirements.finer_global): asked, built, and why it is finer
            line = (f"You asked for {asked or f'{rng} elements'} on {', '.join(said)}"
                    f"{' and more' if len(ids) > 8 else ''}: your part is {across * 1e3:.3g} mm across, so its "
                    f"elements are finer than the {0.5 * (lo + hi) * 1e3:.3g} mm {'planned' if all(sizes[i].get('edges_only') for i in ids) else 'asked'} "
                    f"- down to {max(finest, 0.0) * 1e3:.3g} mm, so its walls, "
                    "holes and curves keep their shape")
        counted = [z for z in own if z.get("count_wins")]
        if counted and finest < lo * (1 - 1e-6):
            # NOTE-13: the elements through the walls the notes ask are the more exact ask, and win over the range
            line += (f" - finer than you asked in the thin walls, to give the {int(counted[0]['count_wins'])} elements "
                     "through them your notes ask for.")
        else:
            line += (" - finer than you asked only where coarser elements cannot be built valid."
                     if finest < lo * (1 - 1e-6) and not 0.0 < across < 3.0 * 0.5 * (lo + hi) else ".")
        out.append(line)
    user_zones = [z for z in zs if z.get("user")]
    out.extend(crossed_words(user_zones, why="the sizes you asked for"))
    if not one:
        # said only where there IS another part: on a single part it named parts the model does not have (10 Dec)
        out.append("Where a part you sized meets another, the sizes blend over a short distance, so a few elements "
                   "there are finer.")
    return out


def edge_words(plan: Mapping) -> list[str]:
    """NOTE-xx: "finer at the edges" in plain words - how many sharp edges, the size set along them (as planned, so
    under a count the size the count left them), and that it is half the mesh beside them; [] with none asked."""
    es = [z for z in plan.get("zones") or [] if z.get("kind") == "edge"]
    if not es:
        return []
    mm = sorted(float(z["size_m"]) * 1e3 for z in es)
    rng = f"{mm[0]:.3g} mm" if mm[-1] < mm[0] * 1.05 else f"{mm[0]:.3g}-{mm[-1]:.3g} mm"
    eased = float((plan.get("target") or {}).get("eased") or plan.get("eased") or 1.0)
    share = ("half the size beside them" if eased == 1.0 else
             f"{0.5 * eased:.2g} of the size beside them (eased from half to fit the element count you asked for)")
    t = plan.get("target") or {}
    rest = ("the rest of the part is unchanged." if not t or eased != 1.0 else
            "the element count you asked for sets how fine everything is, these edges included.")
    return [f"You asked for finer elements at the edges: the {len(es)} sharp edge(s) of the part are meshed at {rng}, "
            f"{share}, out to two elements from each edge; {rest}"]


def target_words(plan: Mapping) -> list[str]:
    """PLAN-fea-27/30 in plain words: what the user asked for, what was planned, how (inside the accuracy minimums,
    past them, or at the validity limits), and where the stress is now less accurate."""
    t = plan.get("target") or {}
    if not t and plan.get("target_unread"):
        return [UNREAD_WORDS]
    if not t:
        m = plan.get("target_missed") or {}
        if m:
            return [f"You asked for about {_n(m['asked'])} elements; even with every size at its smallest the plan is "
                    "more than the largest machine allowed holds, so it is made coarser as any plan over its limit is "
                    "(below)."]
        return []
    said = asked_words(t)
    src = {"ai": " (read from your notes by the AI)", "settings": " (from your team's settings)"}.get(
        str(t.get("source") or ""), "")
    out: list[str] = []
    est = int((plan.get("estimate") or {}).get("elements") or 0)
    rules = int(t.get("rules_elements") or 0)
    s = float(t.get("scale") or 1.0)
    u = float(t.get("beyond") or 1.0)
    if t.get("kept_rules"):
        return [f"You asked for {said} elements{src}; the rules' own plan, about {_n(rules)}, already meets that, so "
                "it is meshed as the rules recommend."]
    if t.get("machine"):
        out.append(f"You asked for {said} elements{src}: more than the largest machine allowed holds, so the plan "
                   f"aims at {_n(t['aim'])}, the most it fits.")
    if t.get("sizes_first"):
        out.append("Your sizes per part come first; the element count only moved the parts you did not size.")
    inside = " - inside your range." if t.get("mode") == "range" and t.get("hit") else "."
    if t.get("eased"):
        # NOTE-xx: over the count only because of the places asked finer with no number - those gave, nothing else
        out.append(f"You asked for {said} elements{src}; with the places you asked finer at their full step the plan "
                   f"is about {_n(rules)}, so those places are a little less fine ({float(t['eased']):.3g} times their "
                   "step) and every size the part has with nothing typed stays as it is: planned about "
                   f"{_n(est)}{inside}")
    elif abs(s - 1.0) < 1e-9 and u <= 1.0:
        out.append(f"You asked for {said} elements{src}; the rules' own plan is about {_n(rules)}, close enough, so "
                   "every size stays as the rules give it.")
    elif s < 1.0:
        out.append(f"You asked for {said} elements{src}; the rules alone plan about {_n(rules)}. Every size was made "
                   f"{1 / s:.3g} times finer: planned about {_n(est)}{inside}")
    elif u <= 1.0:
        out.append(f"You asked for {said} elements{src}; the rules alone plan about {_n(rules)}. Every size was made "
                   f"{s:.3g} times coarser, keeping {WALL_ELEMENTS} elements through every wall and {ROUND_PER_QUARTER} "
                   f"per quarter-turn of every curve: planned about {_n(est)}{inside}")
    else:
        out.append(f"You asked for {said} elements{src}; the rules alone plan about {_n(rules)}. To get near your "
                   f"count every size was made coarser, past the sizes accuracy asks for (below): planned about "
                   f"{_n(est)}{inside}")
    built = int(t.get("built") or 0)
    if built:
        out.append(count_line(t, est, built)[:1].upper() + count_line(t, est, built)[1:])
    if t.get("lowest") and not (built and count_reached(t, built)):
        out.append(f"The lowest this part can go is about {_n(built or est)} elements: every element is already as large as it "
                   f"can be and still build valid - every curve keeps {VALID_PER_QUARTER} elements per quarter-turn and "
                   f"every part {VALID_DIVISIONS} elements across.")
    elif (not t.get("hit") and not t.get("machine") and not t.get("lowest")
          and not (built and count_reached(t, built))):
        out.append(f"That is as close to your count as the search got (it aims within "
                   f"{int(TARGET_TOLERANCE * 100)}%).")
    zs = list(plan.get("zones") or [])
    base = float(plan.get("base_size_m") or 0.0)
    spots = [z for z in zs if z.get("kind") in ("hole", "fillet", "notch")]
    if spots and base and u <= 1.0:
        f = min(spots, key=lambda z: float(z["size_m"]))
        ratio = base / float(f["size_m"])
        if ratio > 1.05:
            out.append(f"Fine areas stay finer than the rest: the finest hot spot ({f.get('spot') or f['id']}) is "
                       f"{ratio:.3g} times finer than the base size.")
    if t.get("base_capped"):
        out.append(f"The base size stops at a fifth of the part ({base * 1e3:.3g} mm), so the part keeps its shape.")
    out.extend(crossed_words([z for z in zs if not z.get("user")], why="the element count you asked for"))
    return out


def count_reached(t: Mapping, got: float) -> bool:
    """NOTE-new6: whether `got` elements meet the user's count `t` (fea_driver.element_target's): inside the range,
    else the one count rule of every route (mesh_requirements.count_met)."""
    from meshpipeline.engines.mesh_requirements import count_met, count_tolerance
    if t.get("mode") == "range":
        return float(t.get("low") or 0) <= float(got) <= float(t.get("high") or 0)
    what = {"at_most": "ceiling", "at_least": "floor"}.get(str(t.get("mode") or ""), "target")
    return count_met(float(got), float(t.get("asked") or t.get("elements") or 0), what,
                     band=count_tolerance(quote=str(t.get("quote") or "")))


def count_why(t: Mapping | None, planned: int, built: int) -> str:
    """NOTE-new6: why a built solid missed the user's count, in plain words ('' when it met it or none was asked)."""
    t = t or {}
    if not t.get("asked") or count_reached(t, built):
        return ""
    if t.get("lowest") and built > float(t["asked"]):
        return "that is the lowest this part can go with every element still valid"
    if t.get("machine"):
        return "that is the most the largest machine holds"
    side = "more" if built > (planned or built) else "fewer"
    if planned and abs(built / float(planned) - 1.0) > COUNT_SLIP:
        return f"the sizes were planned for about {_n(planned)}, and the mesher made {side}"
    return f"the plan got as close as it could: about {_n(planned or built)}"


#: NOTE-new6: a built count further than this from the plan's own estimate is the mesher's slip, said so
COUNT_SLIP = 0.1


def count_line(t: Mapping, planned: int, built: int | None = None) -> str:
    """PLAN-fea-27's one honest line: asked, planned, built - and whether the count was reached."""
    said = asked_words(t)
    if t.get("kept_rules"):
        line = f"you asked for {said} elements; the rules' own plan already meets it: planned about {_n(planned)}"
    else:
        line = f"you asked for {said} elements; planned about {_n(planned)}"
    if built is not None:
        line += f", built {built:,}"
        got = float(built)
    else:
        got = float(planned)
    reached = count_reached(t, got)
    # NOTE-new6: a built count is judged by the band even when the rules' plan met the ask
    if reached or (t.get("kept_rules") and built is None):
        return line + "."
    if t.get("lowest"):
        return line + (" - not reached: that is the lowest this part can go with every element still valid.")
    if t.get("machine"):
        return line + " - not reached: that is the most the largest machine holds."
    return line + f" - not reached: {'more' if got > float(t['asked']) else 'fewer'} than asked."


def target_remark(plan: Mapping, built: int | None = None) -> str:
    """PLAN-fea-27's one line for the result ("From your notes: ..."), '' without a count."""
    t = plan.get("target") or {}
    m = plan.get("target_missed") or {}
    if plan.get("target_unread") and not t:
        return UNREAD_REMARK
    if m and not t:
        return (f"you asked for about {_n(m['asked'])} elements; even at every minimum the plan was over the largest "
                "machine, so it was made coarser as any plan over its limit is"
                + (f"; built {built:,}." if built is not None else "."))
    if not t:
        return ""
    est = int((plan.get("estimate") or {}).get("elements") or 0)
    out = count_line(t, est, built)
    if t.get("sizes_first"):
        out += " Your sizes per part came first; the count moved only the parts you did not size."
    return out


def assembly_words(asm: Mapping) -> list[str]:
    """PLAN-fea-17 in plain words: the parts, how they are joined, and the notes (an empty list for
    a single part)."""
    if not asm:
        return []
    parts = list(asm.get("parts") or [])
    named = [f"{p['id']} ({p['name']})" if p.get("name") else str(p["id"]) for p in parts]
    shown = ", ".join(named[:8]) + (f" and {len(named) - 8} more" if len(named) > 8 else "")
    out = [f"An assembly of {len(parts)} parts: {shown}. Each part is its own element set (give each its "
           "material in your solver), each is sized by its own rules, and the element limit covers the whole "
           "assembly. Its faces are named Part_k_Face_j."]
    n = int(asm.get("pairs") or 0)
    mode = asm.get("mode")
    apart = apart_words(asm)
    if apart:
        # PLAN-fea-17: NOTHING TOUCHES - no joint, whatever the connection asked: said first and plainly (a three-blade
        # file was shown "Several parts - bonded" and its reviewer wrote "shared-node assembly" with 0 joints)
        out.append(apart)
        out.extend(str(x) for x in asm.get("notes") or [] if x and "no other part" not in str(x))
        return out
    if mode == "bonded":
        out.append(f"Bonded (welded or glued): one mesh, and the parts share their nodes where they touch "
                   f"({n} joint(s)); each joint's faces are named Bond_n_Part_k.")
    elif mode == "tie":
        out.append(f"Bonded, tied: each part is meshed on its own and the {n} touching pair(s) are tied in the "
                   "files (bonded, but their nodes are not shared).")
    else:
        out.append(f"Contact (the parts can slide or separate): each part is meshed on its own, and the {n} "
                   "touching pair(s) are written as named contact pairs, the smaller surface the slave.")
    raw = asm.get("joint_counts")
    counts: Mapping = raw if isinstance(raw, Mapping) else {}
    kinds = [t for t in ("bonded", "contact", "off") if counts.get(t)]
    if len(kinds) > 1 or counts.get("edited"):
        # PLAN-fea-19: the pairs are not all joined one way - each as its own choice says
        out.append(f"Each pair as chosen: {counts.get('bonded', 0)} bonded, {counts.get('contact', 0)} "
                   f"contact, {counts.get('off', 0)} off" + (f", {counts['edited']} of them set on the stage."
                                                              if counts.get("edited") else "."))
    out.extend(str(x) for x in asm.get("notes") or [] if x)
    return out


def apart_words(asm: Mapping | None) -> str:
    """PLAN-fea-17: an assembly whose parts touch nowhere (no pair to join), in one plain sentence with the way on;
    "" when any two parts meet (or for a single part)."""
    if not asm:
        return ""
    parts = list(asm.get("parts") or [])
    def count(v) -> int:
        return len(v) if isinstance(v, (list, tuple)) else int(v or 0)

    if len(parts) < 2 or count(asm.get("pairs")) or count(asm.get("interfaces")) or asm.get("joints"):
        return ""
    return (f"Not joined: the {len(parts)} parts do not touch each other, so each is a separate piece in the mesh "
            "(0 joints). To make them one structure, add the part that holds them together in your CAD, or hold "
            "each piece with its own support in your solver.")


def _base_why(plan: Mapping) -> str:
    """NOTE-xx: where the base size came from, as the plan row says it - "a tenth of the part" only when it is (it was
    said beside a base the user's "finer" had halved, 3 Dec)."""
    if (plan.get("target") or {}) and float(plan.get("scale") or 1.0) != 1.0:
        return "sized to the element count you asked for"
    if plan.get("user_sizes") and user_base(plan["user_sizes"]) is not None:
        whole = [v for v in plan["user_sizes"].values() if isinstance(v, Mapping) and not v.get("faces")]
        # VER-mark16's step of a delivered mesh keeps its share as "rel_scale" (fea_requirements.whole_sizes): "a bit
        # finer overall" was said "from the sizes you asked for" though no size was asked (c1, 10 Dec)
        scale_of = lambda v: v.get("scale") or v.get("rel_scale")  # noqa: E731
        scales = {float(scale_of(v)) for v in whole if scale_of(v)}
        if whole and len(scales) == 1 and all(scale_of(v) for v in whole):
            # PLAN-fea-36: "finer" / "coarser" with no number asked no size: "from the sizes you asked for" beside a
            # "make the mesh a bit finer overall" named a size nobody gave (owner, 10 Dec)
            k = scales.pop()
            step = "half" if abs(k - 0.5) < 1e-9 else "twice" if abs(k - 2.0) < 1e-9 else f"{k:.2g} times"
            return f"{step} the size the rules give, as you asked for {'finer' if k < 1 else 'coarser'} elements"
        return "from the sizes you asked for"
    # WORD-tmp8 (S01-2): "a tenth of the part" read as a tenth of a side (18 mm on a 111 x 90 x 110 mm part): it is a
    # tenth of the part's DIAGONAL, said with the diagonal
    base = plan.get("base_size_m")
    plain = float(plan.get("scale") or 1.0) == 1.0 and float(plan.get("beyond") or 1.0) <= 1.0
    if isinstance(base, (int, float)) and not isinstance(base, bool) and base > 0 and plain:
        diag_mm = base * MIN_DIVISIONS * 1e3
        # "180 mm", "1,240 mm", "4.5 mm" - never "1.24e+03 mm"
        said = f"{diag_mm:,.0f}" if diag_mm >= 10 else f"{diag_mm:.2g}"
        return f"a tenth of the part's diagonal ({said} mm)"
    return "a tenth of the part's diagonal"


def _base_words(plan: Mapping) -> str:
    """The base size's line. NOTE-50: a size typed for the whole mesh is said as typed - the mesher is set a little
    under it (FEAREQ-new2: gmsh builds a little over the size set), and "Base size 4 mm: from the sizes you asked for"
    after "5 mm nominal element size" read as a size nobody asked for (dev, 11 Dec, K01)."""
    base_mm = float(plan["base_size_m"]) * 1e3
    why = _base_why(plan)
    whole = [v for v in (plan.get("user_sizes") or {}).values() if isinstance(v, Mapping) and not v.get("faces")
             and v.get("set_m") and v.get("max_m")]
    if why == "from the sizes you asked for" and whole:
        asked = max(float(v["max_m"]) for v in whole) * 1e3
        if abs(asked - base_mm) > 1e-6 * asked and abs(max(float(v["set_m"]) for v in whole) * 1e3 - base_mm) < 1e-6 * asked:
            return (f"Base size {asked:.3g} mm: from the sizes you asked for (the mesher is set to {base_mm:.3g} mm, as it "
                    "builds a little over the size it is set to), the rules refine below it.")
    return f"Base size {base_mm:.3g} mm: {why}, the rules refine below it."


def decisions(record: Mapping, plan: Mapping) -> list[dict]:
    """The why-record entries the plan makes (contracts/decision_record.cite shape), one per rule
    that decided something on this part."""
    zs = plan["zones"]
    limit = int((plan.get("limit") or {}).get("elements") or ELEMENT_LIMIT)
    out = [
        # FEAW-new1: 4-node tetrahedra when the user asked for linear elements
        {"stage": "fea_plan", "decided": "element", "value": "linear tetrahedra, solid", "rule": "FEAW-new1",
         "inputs": {"solid_only": True, "order": 1}, "words": "4-node tetrahedra, as you asked."}
        if linear(plan) else
        {"stage": "fea_plan", "decided": "element", "value": "quadratic tetrahedra, solid", "rule": "PLAN-fea-1",
         "inputs": {"solid_only": True}, "words": "Version 1 meshes the solid with 10-node tetrahedra."},
        {"stage": "fea_plan", "decided": "base size", "value": plan["base_size_m"], "rule": "PLAN-fea-14",
         "inputs": {"min_divisions": MIN_DIVISIONS, "per_h3": PER_H3},
         "words": _base_words(plan)},
    ]
    base = float(plan.get("base_size_m") or 0.0)
    for rule, kinds, what in (("PLAN-fea-3", ("wall", "wall_spot", "taper"), "walls"), ("PLAN-fea-4", ("hole", "fillet", "notch"), "hot spots"),
                              ("PLAN-fea-5", ("corner",), "capped corners"), ("PLAN-fea-7", ("round",), "rounds")):
        sel = [z for z in zs if z["kind"] in kinds]
        if sel:
            # SAID ONLY WHERE IT REFINES: a zone at the base size is meshed like the rest of the part, so the words
            # count the zones finer than the base (16 Nov: every wall at the base size read "475 wall areas, the
            # finest 279 mm" beside "Base size 279 mm", as if a wall were that thick); none finer, nothing said
            finer = [z for z in sel if not base or float(z["size_m"]) < base * (1 - 1e-6)]
            out.append({"stage": "fea_plan", "decided": what, "value": len(sel), "rule": rule,
                        "inputs": {"finest_m": min(z["size_m"] for z in sel), "finer_than_base": len(finer)},
                        "words": (f"{len(finer)} {what} zone(s), the finest {min(z['size_m'] for z in finer) * 1e3:.3g} mm."
                                  if finer else "")})
    asm = plan.get("assembly") or {}
    if asm:
        out.append({"stage": "fea_plan", "decided": "assembly", "value": asm.get("mode"), "rule": "PLAN-fea-17",
                    "inputs": {"parts": len(asm.get("parts") or []), "connection": asm.get("connection"),
                               "pairs": asm.get("pairs")},
                    "words": " ".join(assembly_words(asm)[:2])})
    lying = [list(c.get("faces") or []) for c in record.get("coincident") or []]
    if lying:
        out.append({"stage": "fea_plan", "decided": "faces lying on each other read through", "value": len(lying),
                    "rule": "PLAN-fea-3", "inputs": {"pairs": lying},
                    "words": f"{len(lying)} pair(s) of faces lying on each other set no wall size."})
    cusps = plan.get("cusps") or []
    if cusps:
        out.append({"stage": "fea_plan", "decided": "cusps set aside", "value": len(cusps), "rule": "PLAN-fea-10",
                    "inputs": {"places_m": [c["at_m"] for c in cusps]},
                    "words": f"{len(cusps)} cusp(s): the elements touching them are set aside."})
    micro = plan.get("micro") or []
    if micro:
        out.append({"stage": "fea_plan", "decided": "micro details set aside", "value": len(micro),
                    "rule": "PLAN-fea-12",
                    "inputs": {"smallest_mm": min(float(m.get("size_mm") or 0.0) for m in micro), "keep": MICRO_KEEP},
                    "words": f"{len(micro)} micro detail(s): the elements on them are set aside."})
    cosmetic = plan.get("cosmetic") or []
    if cosmetic:
        out.append({"stage": "fea_plan", "decided": "cosmetic fillets", "value": len(cosmetic), "rule": "PLAN-fea-24",
                    "inputs": {"spots": [c["spot"] for c in cosmetic], "wall_share": COSMETIC_WALL_SHARE,
                               "part_share": ROUND_MICRO},
                    "words": (f"{len(cosmetic)} cosmetic fillet(s) meshed at the size around them; the stress right at "
                              "them is not resolved.")})
    edge_breaks = plan.get("round_walls") or []
    if edge_breaks:
        out.append({"stage": "fea_plan", "decided": "edge breaks read as no wall", "value": len(edge_breaks),
                    "rule": "PLAN-fea-25", "inputs": {"faces": [e["face"] for e in edge_breaks], "span": ROUND_WALL_SPAN},
                    "words": f"{len(edge_breaks)} small round(s) read a wall only across their own edge break: no wall."})
    slow = plan.get("slow") or {}
    if slow:
        out.append({"stage": "fea_plan", "decided": "slow to mesh", "value": slow["ratio"], "rule": "PLAN-fea-26",
                    "inputs": {**slow, "warn_ratio": SLOW_RATIO},
                    "words": f"Sizes {slow['ratio']:,.0f} to 1 apart: the run may be slow."})
    if not linear(plan):                    # FEAW-new1: 4-node elements are never curved
        out.append({"stage": "fea_plan", "decided": "curving", "value": "never worse than straight",
                    "rule": "PLAN-fea-11", "inputs": {},
                    "words": "An element curving would leave worse than straight keeps straight sides."})
    out.append({"stage": "fea_plan", "decided": "growth", "value": plan["growth"], "rule": "PLAN-fea-6", "inputs": {},
                "words": f"Element sizes grow by at most {plan.get('growth', GROWTH)} away from every zone."})
    coarse = plan.get("coarsened") or {}
    out.append({"stage": "fea_plan", "decided": "limit", "rule": "PLAN-fea-8",
                "value": "coarsened to fit" if coarse else "fits",
                "inputs": {"estimate": plan["estimate"]["elements"], "limit": limit, "aim": LIMIT_AIM,
                           "needed": coarse.get("needed"), "zone_floor_m": coarse.get("zone_floor_m"),
                           "at_minimums": coarse.get("at_minimums"),
                           **({"floors_m": coarse["floors_m"], "kept": coarse.get("kept")}
                              if coarse.get("floors_m") else {})},
                # NOTE-new3: the limit is named only when it matters - the plan was coarsened for it, or is within
                # LIMIT_NAMED_WITHIN of it ("About 21,619 elements against the 145,582,663 limit" said nothing)
                "words": (f"About {plan['estimate']['elements']:,} elements."
                          if not limit_named(plan["estimate"]["elements"], limit, bool(coarse)) else
                          f"About {plan['estimate']['elements']:,} elements against the {limit:,} limit: "
                          + (("the low-stress zones coarsened first to fit, short where named"
                              + (f"; {', '.join(KIND_WORDS.get(k, k) for k in coarse.get('kept') or [])} kept"
                                 if coarse.get("kept") else "") + ".") if coarse.get("floors_m") else
                             "the finest zones coarsened to fit, short where named." if coarse else
                             "meshed as planned."))})
    t = plan.get("target") or {}
    if t:
        held = held_zones(list(zs), float(plan["base_size_m"]))
        out.append({"stage": "fea_plan", "decided": "element count", "rule": "PLAN-fea-27",
                    "value": float(t.get("scale") or 1.0),
                    "inputs": {k: t.get(k) for k in ("asked", "mode", "source", "quote", "aim", "machine",
                                                     "rules_elements", "steps", "beyond", "lowest", "crossed", "sizes_first", "kept_rules",
                                                     "low", "high", "hit") if t.get(k) is not None}
                    | {"estimate": plan["estimate"]["elements"], "held": len(held),
                       "below_accuracy": [z.get("spot") or z["id"] for z in zs if z.get("below_accuracy")]},
                    "words": " ".join(target_words(plan)[:2])})
        if t.get("base_capped"):
            out.append({"stage": "fea_plan", "decided": "base size under the element count", "rule": "PLAN-fea-28",
                        "value": plan["base_size_m"], "inputs": {"divisions": TARGET_MIN_DIVISIONS},
                        "words": "The base size stops at a fifth of the part."})
    sizes = plan.get("user_sizes") or {}
    if sizes:
        uz = [z for z in zs if z.get("user")]
        out.append({"stage": "fea_plan", "decided": "sizes per part", "rule": "PLAN-fea-29", "value": len(sizes),
                    "inputs": {"parts": {k: {"min_m": v.get("min_m"), "max_m": v.get("max_m")} for k, v in sizes.items()},
                               "crossed": sorted({str(z["crossed"]) for z in uz if z.get("crossed")}),
                               "valid_held": len([z for z in uz if z.get("valid_held")])},
                    "words": " ".join(user_words(plan)[:2])})
    held_valid = [z for z in zs if z.get("valid_held")]
    if held_valid or float(t.get("beyond") or 1.0) > 1.0:
        out.append({"stage": "fea_plan", "decided": "validity limits", "rule": "PLAN-fea-30", "value": len(held_valid),
                    "inputs": {"per_quarter": VALID_PER_QUARTER, "divisions": VALID_DIVISIONS,
                               "lowest": bool(t.get("lowest")), "beyond": t.get("beyond")},
                    "words": (f"Sizes the user asked for stop only where elements would not build valid: {VALID_PER_QUARTER} "
                              f"per quarter-turn of every curve, {VALID_DIVISIONS} across every part.")})
    if plan.get("histogram_surface"):
        out.append({"stage": "fea_plan", "decided": "thin walls counted", "rule": "PLAN-fea-31",
                    "value": plan["estimate"]["elements"], "inputs": {"rows": len(plan["histogram_surface"])},
                    "words": "The estimate counts the elements a thin wall holds when the elements are larger than it."})
    memory = (plan.get("limit") or {}).get("memory")
    if memory:
        out.append({"stage": "fea_plan", "decided": "memory limit", "rule": "PLAN-fea-16",
                    "value": int(memory.get("memory_elements") or 0),
                    "inputs": {**memory, "over_memory": bool(coarse.get("over_memory"))},
                    "words": (f"The mesh job's {memory.get('memory_gib'):g} GiB holds about "
                              f"{int(memory.get('memory_elements') or 0):,} elements "
                              f"({memory.get('bytes_per_element'):g} bytes each, {memory.get('margin'):g} times to spare)"
                              + ("; even the least valid mesh is over it, and it is meshed anyway."
                                 if coarse.get("over_memory") else "."))})
    return out


__all__ = ["CORNER_DIVISIONS", "assembly_words", "ELEMENT_LIMIT", "GROWTH", "HOT_SPOT_PER_QUARTER", "HOT_SPOT_REACH", "KEEP_PER_QUARTER",
           "KEEP_THROUGH", "LIMIT_AIM", "MICRO_KEEP", "MIN_DIVISIONS", "PER_H3", "PLAN_FILE", "ROUND_PER_QUARTER",
           "SCALE_MIN", "VALID_DIVISIONS", "VALID_PER_QUARTER", "STRESS_WALL_ELEMENTS", "TARGET_MIN_DIVISIONS", "TARGET_STEPS",
           "TARGET_TOLERANCE", "UNREAD_REMARK", "UNREAD_WORDS", "VERSION", "WALL_ELEMENTS", "asked_words", "base_size", "binding", "count_line", "count_reached", "count_why", "crossed_words", "decisions", "finish", "floored",
           "HELD_WALLS_WAY_BACK", "RULE_HELD_WALLS", "held_walls", "held_walls_built_words", "held_walls_card",
           "held_walls_words",
           "held_words", "held_zones", "keep_size", "scale_cap", "scaled", "shortfalls", "target_remark", "target_words", "user_base", "user_sized", "user_words", "valid_cap", "words",
           "zones"]
