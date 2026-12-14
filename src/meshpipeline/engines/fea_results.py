# Responsibility: Say what a delivered FEA mesh is, the way a structural engineer reads it (the V1 result screen, design 3.8): its elements and quality in plain words against each limit, the through-wall check, the units, the plan in words, the hot spots, every named face, and what the download holds.
# Boundaries: a reader over the workspace's own records (quality.json, fea_plan.json); it measures nothing and decides no verdict - the limits it lists are the ones the verdict reads (engines/verdict_limits.fea_limits). Engine-neutral: any FEA adapter writes the same records.
# Collaborates with: engines/gmsh/spec.py (the gmsh viewer hook attaches it as the payload's `fea` block), engines/fea_quality.py and engines/fea_checks.py (the numbers), ui/js/viewer/fea_results.js (draws it).
"""THE FEA RESULT BLOCK (the viewer payload's `fea`).

    {"title", "summary", "units": {"mesh", "words"}, "level",
     "check": {"outcome": "pass" | "concerns" | "fail", "words", "rows": [{key, label, measured,
               limit, op, ok, words}]},
     "through_wall": {"ok", "min", "needed", "words", "short": [{face, thickness_mm, elements}]},
     "plan_words": [...], "hot_spots": [{id, shape, words, faces, at_m, capped, per_quarter_turn}],
     "faces": [{name, cad_name, kind, area_mm2, label}],
     "download": {"words", "contains": [...], "later": "..."},
     "solvers": [{solver, label, file, element, tested, tested_words, outcome, words, rows, file_ready}],
     "assembly": {"connection", "words", "parts": [{id, name, elements}], "joints": [{name, kind, words}],
                  "notes"}  (an assembly only)}
"""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: the solver files the download holds today, and what is next (design 8: step 6 writes the rest)
CONTAINS = (
    ("mesh.inp", "CalculiX / Abaqus input deck: 10-node tetrahedra (C3D10), every CAD face a *SURFACE "
                 "and a *NSET named Face_k"),
    ("mesh.bdf", "Nastran bulk data to INCLUDE in your run deck: 10-node CTETRA, every CAD face a SET3 of "
                 "its grids and a BSURFS of its element faces, numbered k"),
    ("mesh.cdb", "Ansys MAPDL archive: SOLID187, every CAD face a node component FACE_k"),
    ("fea_plan.json", "the mesh plan: every size and the rule it came from"),
    ("geometry.step", "the CAD the mesh was built from, in metres"),
)
#: FEAW-new1: the solver files' lines for a mesh of 4-node (linear) tetrahedra, the user's ask
CONTAINS_LINEAR = (
    ("mesh.inp", "CalculiX / Abaqus input deck: 4-node tetrahedra (C3D4), every CAD face a *SURFACE "
                 "and a *NSET named Face_k"),
    ("mesh.bdf", "Nastran bulk data to INCLUDE in your run deck: 4-node CTETRA, every CAD face a SET3 of "
                 "its grids and a BSURFS of its element faces, numbered k"),
    ("mesh.cdb", "Ansys MAPDL archive: SOLID285 (4-node), every CAD face a node component FACE_k"),
    *CONTAINS[3:],
)
SAME_NUMBERS = ("Every file has the same node and element numbers and the same Face_k, and its lengths in "
                "metres. Each solver file is also its own download above: pick the one for your solver.")


def _read(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _fmt(v: Any) -> str:
    if isinstance(v, bool) or v is None:
        return "not measured"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        return f"{v:.3g}" if math.isfinite(v) else "not measured"
    return str(v)


def _shape_words(h: Mapping) -> str:
    shape = str(h.get("shape") or h.get("type") or "hot spot")
    if h.get("radius_mm") is not None:
        return f"{shape}, radius {float(h['radius_mm']):.3g} mm"
    if h.get("angle_deg") is not None:
        return f"sharp {shape}, {float(h['angle_deg']):.0f} degrees" + (" (capped)" if h.get("capped") else "")
    return shape


def _face_key(name: str) -> tuple:
    """Face_2 before Face_10, Part_1_Face_9 before Part_2_Face_1."""
    import re

    return tuple(int(x) if x.isdigit() else x for x in re.split(r"(\d+)", str(name)))


#: How an assembly's joints are said, by kind.
JOINT_WORDS = {
    "bonded": "bonded: one mesh, the parts share their nodes on {slave} / {master}",
    "contact": "contact pair: {slave} (slave) on {master} (master)",
    "tie": "tied: {slave} (slave) to {master} (master)",
}


def viewer_face_names(workspace) -> dict[int, str] | None:
    """An assembly's mesh surfaces by name for the viewer (quality.json's fea.assembly.face_tags):
    surface tag -> Part_k_Face_j, a face two parts share named by the lower-numbered part's (the
    other side is inside the mesh); None for a single part."""
    q = _read(Path(workspace) / "quality.json")
    tags = ((q.get("fea") or {}).get("assembly") or {}).get("face_tags") or {}
    if not tags and (q.get("fea") or {}).get("shell"):
        # a delivered shell: its parts by the CAD's names, each holding its mid-faces (engines/shell_delivery
        # part_tags); one delivered before its parts were named, its mid-faces (Mid_k) as shell.msh groups them
        tags = (q.get("fea") or {}).get("part_tags") or (q.get("fea") or {}).get("face_tags") or {}
    if not tags:
        return None
    out: dict[int, str] = {}
    for name in sorted(tags, key=_face_key):
        for t in tags[name]:
            out.setdefault(int(t), str(name))
    return out


def assembly_block(asm: Mapping) -> dict | None:
    """An assembly's lines on the result screen: its parts with their element counts, how they are
    joined and every joint as written (PLAN-fea-17); None for a single part."""
    if not asm:
        return None
    mode = str(asm.get("mode") or "")
    joints = [{"name": j.get("name"), "kind": j.get("kind"), "parts": j.get("parts"),
               "words": JOINT_WORDS.get(str(j.get("kind")), "{slave} / {master}").format(
                   slave=j.get("slave"), master=j.get("master"))
               + (" - they start overlapping" if j.get("overlap") else "")} for j in asm.get("joints") or []]
    words = {"bonded": "Bonded (welded or glued): one conformal mesh - the parts share their nodes where they touch.",
             "contact": "Contact: each part meshed on its own, with a named contact pair wherever two parts touch.",
             "tie": "Bonded, tied: each part meshed on its own and tied where they touch (the parts could not be "
                    "fused into one mesh, or a pair is set not to be bonded)."}.get(mode, "")
    from meshpipeline.cad import fea_pairs as FP
    from meshpipeline.engines.fea_plan import apart_words

    # PLAN-fea-17: parts that touch nowhere are said as they are - separate pieces, not joined - never "bonded"
    words = apart_words(asm) or words

    # PLAN-fea-19/20: every pair's type and every overlap's owner, as the run joined them
    pairs = [{"key": c.get("key"), "parts": c.get("parts"), "kind": c.get("kind"), "type": c.get("type"),
              "source": c.get("source"), "words": FP.pair_words(c)} for c in asm.get("pairs") or []
             if isinstance(c, Mapping) and len(c.get("parts") or []) == 2]
    raw_counts = asm.get("joint_counts")
    counts: Mapping = raw_counts if isinstance(raw_counts, Mapping) else {}
    if any(counts.get(t) for t in FP.TYPES):
        words += (f" Pairs: {counts.get(FP.BONDED, 0)} bonded, {counts.get(FP.CONTACT, 0)} contact, "
                  f"{counts.get(FP.OFF, 0)} off" + (f" ({counts['edited']} set on the stage)." if counts.get("edited")
                                                     else "."))
    # PLAN-fea-21: AN OPEN BONDED PAIR, named in red with the way on - never a quiet pass
    opened = [{"name": o.get("name"), "pair": o.get("pair"), "parts": o.get("parts"), "words": FP.open_words(o)}
              for o in asm.get("open_bonded") or [] if isinstance(o, Mapping)]
    raw_check = asm.get("bonded_check")
    check: Mapping = raw_check if isinstance(raw_check, Mapping) else {}
    return {"connection": asm.get("connection"), "mode": mode, "words": words,
            "parts": [{"id": p.get("id"), "name": p.get("name") or "", "elements": p.get("elements")}
                      for p in asm.get("parts") or []],
            "joints": joints, "pairs": pairs, "open_bonded": opened,
            "bonded_check": ({"checked": check.get("checked"), "closed": check.get("closed")} if check else None),
            "absorbed": list(asm.get("absorbed") or []), "notes": list(asm.get("notes") or [])}


def safety_net_block(ftw: Mapping) -> dict | None:
    """LAD-fea-9's lines on the result screen: which parts fTetWild meshed after gmsh could not, how close
    its surface is to the CAD, and the faces it affected; None when gmsh meshed every part."""
    if not ftw:
        return None
    return {"engine": "fTetWild", "version": ftw.get("version"), "rule": ftw.get("rule") or "LAD-fea-9",
            "parts": list(ftw.get("parts") or []), "tied": bool(ftw.get("tied")),
            "epsilon_mm": ftw.get("epsilon_mm"), "deviation_mm": ftw.get("deviation_mm"),
            "moved_faces": list(ftw.get("moved_faces") or []), "lost_faces": list(ftw.get("lost_faces") or []),
            "words": str(ftw.get("words") or "")}


#: Said on the result screen of an FEA mesh whose 3D view could not be built.
FEA_VIEW_MISSING = ("The 3D view could not be built for this mesh, so it is not shown. The mesh is valid and "
                    "its files are complete - download them below.")
#: Said beside a solver whose file could not be written: the deck and the other files are complete.
FILE_MISSING = "This solver file isn't available for this mesh; the other files are complete."


def _present(ws: Path, name: str) -> bool:
    from meshpipeline.engines.bucket_files import present
    return present(ws, name)


def _ready(ws: Path, line: dict) -> dict:
    from meshpipeline.engines.bucket_files import present
    ready = present(ws, line["file"])      # a big file kept in the bucket is ready (RUN-7)
    return {**line, "file_ready": ready, **({} if ready else {"file_note": FILE_MISSING})}


def _asked_words(q) -> list[str]:
    """PLAN-fea-34: each requirement of the user's notes, asked against delivered ([] with none)."""
    from meshpipeline.engines.mesh_requirements import report_words
    return report_words(q.get("requirements"))


def roots_block(rules: Mapping) -> dict | None:
    """PLAN-fea-38 / PLAN-fea-40 as built, in plain words: the elements through the thin wall where each root meets the
    thicker part, and through the section it runs into (the neck) - each the fewest measured against the number
    planned. None when the part has no root."""
    j, s = rules.get("junctions") or {}, rules.get("sections") or {}
    if not j.get("places") and not s.get("places"):
        return None

    def part(row: Mapping, what: str) -> str:
        n, need = row.get("min"), row.get("needed")
        if n is None:
            return ""
        short = len(row.get("short") or [])
        return (f"at least {float(n):.2g} elements through {what} ({need} planned"
                + (f"; {short} place(s) a little under it)" if short else ")"))

    said = [w for w in (part(j, "the thin wall where it meets the thicker part"), part(s, "the section it runs into"))
            if w]
    if not said:
        return None
    places = max(int(j.get("places") or 0), int(s.get("places") or 0))
    return {"places": places, "junction_min": j.get("min"), "section_min": s.get("min"),
            "words": f"Roots and necks ({places} place(s)): " + "; ".join(said) + "."}


def results(workspace) -> dict | None:
    """The block, or None for a workspace that holds no FEA plan."""
    from meshpipeline.contracts.decision_record import limit_met
    from meshpipeline.engines.fea_plan import held_walls_built_words
    from meshpipeline.engines.fea_solvers import judge
    from meshpipeline.engines.verdict_limits import (
        fea_limits,
        through_wall_built,
        through_wall_held,
        through_wall_planned,
        words,
    )

    ws = Path(workspace)
    plan = _read(ws / "fea_plan.json")
    q = _read(ws / "quality.json")
    if (q.get("fea") or {}).get("made_by") == "engineer":
        # THE ENGINEER'S MESH: its block from the record's numbers (the same numbers the chat quotes)
        from meshpipeline.engines.fea_engineer import engineer_results
        return engineer_results(ws)
    if not plan or not (q.get("fea") or {}).get("plan"):
        return None
    if (q.get("fea") or {}).get("shell"):
        # SHSTAGE-7: the delivered shell's own block (its count, quality, the user's count, one plain line)
        from meshpipeline.engines.shell_delivery import results as shell_results
        return shell_results(ws, q, plan)
    fea = q.get("fea") or {}
    rules = fea.get("rules") or {}
    cells = int(q.get("cells") or 0)
    level = "Recommended"

    # THE CHECK: the one gating row (validity), then every note row - the same rows, the same limits,
    # as the job's verdict reads (engines/verdict_limits.fea_limits), so the two never disagree
    tw = fea.get("through_wall_min")
    gating = [
        {"key": "fea_inverted", "label": "Inverted elements (a Jacobian not above zero)", "op": "==",
         "limit": 0, "measured": q.get("fea_inverted")},
    ]
    rows = []
    # EVERY TYPED ASK HAS ITS ROW (m485w round 15): the asks with nothing to judge them by - an edge-length target past
    # its share, a setting, the nearest there is, not applied - told with their status, never judged
    from meshpipeline.engines.mesh_requirements import asked_rows as _asked
    told = [r for r in _asked(q, source="your notes (engines/fea_requirements.py)", told=True) if r.get("told")]
    for r in gating + fea_limits(q) + told:
        met = None if r.get("told") else limit_met(r.get("measured"), str(r.get("op")), r.get("limit"))
        # A VALID MESH IS THE ONLY BLOCKER: inverted elements fail; the floor and the walls are notes
        held = r in gating and r["key"] == "fea_inverted"
        rows.append({**{k: r.get(k) for k in ("key", "label", "op", "limit", "measured")}, "ok": met,
                     **({k: r[k] for k in ("told", "status", "shown") if k in r} if r.get("told") else {}),
                     "gating": held, "words": words(r)})
    if any(r["ok"] is False and r["gating"] for r in rows) or q.get("fatal"):
        outcome, said = "fail", "The mesh fails a check no solver can work around."
    elif any(r["ok"] is False for r in rows):
        # VER-new3: the headline names what was missed - never "Passed" over it
        from meshpipeline.engines.verdict_limits import missed_headline
        outcome = "concerns"
        said = f"{missed_headline([r for r in rows if r['ok'] is False])}. The mesh is valid; each is listed below."
    elif any(r["ok"] is None and not r.get("told") for r in rows):
        # NOT MEASURED IS NOT MET: a figure missing (an older runner, a measurement that failed) is
        # never said to pass
        outcome, said = "unmeasured", ("Not fully checked: some figures were not measured on this mesh "
                                        "(listed). The ones measured meet their limits.")
    else:
        outcome, said = "pass", "Every element meets the strictest limit of the solvers it is for."

    short = (rules.get("through_wall") or {}).get("short") or []
    # NOTE-13: the count the notes asked when they asked one (verdict_limits.through_wall_planned), else our 2
    need, floor, why = through_wall_planned(fea)
    tw_n = float(tw) if tw is not None else None
    reached = tw_n is not None and tw_n >= floor
    held = through_wall_held(fea)
    through = {"ok": reached, "min": tw, "needed": need,
               "short": [{"face": s.get("face"), "thickness_mm": s.get("thickness_mm"), "elements": s.get("elements")}
                         for s in short],
               # PLAN-fea-45: walls held under 2 through by the size typed - said as held, with the way back
               **({"held": held} if held else {}),
               # CHAT-N6: the held walls said once, from the mesh measured ("your 2 mm was held, so the thinnest gets
               # about 0.86 elements through (1.68 mm wall at Face_7) ...")
               "words": (f"{'As planned' if reached else 'Fewer than planned'} - "
                         f"{held_walls_built_words(held, through_wall_built(fea))}"
                         if held and tw_n is not None else
                         f"Yes - at least {tw_n:.3g} elements through every wall "
                         f"({need} {'asked in your notes' if why else 'needed'})."
                         if reached and tw_n is not None else
                         f"No - {tw_n:.3g} elements through the thinnest wall, {need} asked in your notes."
                         if tw_n is not None and why and not short else
                         ("No - " + ", ".join(f"{s.get('face')} has {s.get('elements')} through a "
                                              f"{s.get('thickness_mm')} mm wall" for s in short[:5])
                          if short else "Not measured on this mesh."))}

    roots = roots_block(rules)
    spot_rows = {s.get("spot"): s for s in (rules.get("hot_spots") or {}).get("short") or []}
    spots = []
    for h in plan.get("hot_spots") or []:
        row = {"id": h.get("id"), "type": h.get("type"), "shape": h.get("shape"), "faces": h.get("faces") or [],
               "at_m": h.get("at_m"), "capped": bool(h.get("capped")), "words": _shape_words(h),
               "radius_mm": h.get("radius_mm")}
        if h.get("id") in spot_rows:
            row["short"] = spot_rows[h["id"]]
        spots.append(row)

    # THE FACES THE DECK NAMES are the list (its face sets), each with what the plan measured of it
    deck = q.get("deck") or {}
    names = {str(k): str(v) for k, v in (deck.get("cad_face_names") or {}).items()}
    measured = {str(f.get("name")): f for f in plan.get("faces") or []}
    listed = list((deck.get("face_sets") or {}).keys()) or list(measured)
    faces = []
    for n in sorted(listed, key=_face_key):
        f = measured.get(n) or {}
        cad = names.get(n) or names.get(n.rsplit("_", 1)[-1]) or ""
        faces.append({"name": n, "cad_name": cad, "kind": f.get("kind"), "area_mm2": f.get("area_mm2"),
                      "label": f"{n} · {cad}" if cad else n})

    # one authority for a delivered mesh's unit (contracts/mesh_units): every deck is written in it
    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT, export_units_words
    mesh_units = COMPLETED_MESH_UNIT.value
    asm = assembly_block(fea.get("assembly") or {})
    extra: dict[str, Any] = {"assembly": asm} if asm else {}
    net = safety_net_block(fea.get("ftetwild") or {})
    if net:
        extra["safety_net"] = net
    # MESH-9: the tiny faces meshed as part of a neighbour - each one's area is in that neighbour's named face
    from meshpipeline.engines.gmsh.fea_tiny import words as tiny_words
    tiny = q.get("fea_tiny") or {}
    if tiny.get("merged"):
        extra["merged_faces"] = [{"face": m.get("face"), "into": m.get("into"), "width_mm": m.get("width_mm")}
                                 for m in tiny["merged"]]
    # MESH-8: the CAD faces left out as skins of no thickness, each with the face it lies on - accounted for, as
    # the merged faces are (engines/fea_review.face_accounting)
    from meshpipeline.engines.fea_review import face_accounting, faces_short, faces_words
    acc = q.get("fea_faces") or face_accounting(q, plan)
    if acc.get("skins"):
        extra["skins_left_out"] = [{"face": s.get("face"), "on": s.get("on"), "words": s.get("words")}
                                   for s in acc["skins"]]
    faces_said = faces_words(acc) if (acc.get("skins") or acc.get("merged") or acc.get("missing")) else ""
    # PLAN-fea-27: the element count the user named, beside the count the mesh has
    tgt = plan.get("target") or {}
    if tgt.get("asked"):
        from meshpipeline.engines.fea_plan import count_line
        planned = int((plan.get("estimate") or {}).get("elements") or 0)
        line = count_line(tgt, planned, int(cells))
        extra["target"] = {"asked": int(tgt["asked"]), "mode": tgt.get("mode") or "about",
                           "planned": planned, "built": cells,
                           "scale": float(tgt.get("scale") or 1.0), "beyond": float(tgt.get("beyond") or 1.0),
                           "lowest": bool(tgt.get("lowest")),
                           **{k: int(tgt[k]) for k in ("low", "high") if tgt.get(k) is not None},
                           "words": line[:1].upper() + line[1:]}
    # PLAN-fea-29 / AI-fea-9: the sizes the user asked for per part, how their words were tied to parts, and the
    # pictures that showed the model the parts (kept for the console)
    ps = plan.get("part_sizes") or {}
    if ps.get("status") == "used" and (ps.get("entries") or ps.get("dropped")):
        extra["part_sizes"] = {"entries": list(ps.get("entries") or []), "dropped": list(ps.get("dropped") or []),
                               "pictures": list(ps.get("pictures") or []), "sizes": plan.get("user_sizes") or {}}
    if faces_said:
        # the same account in one short line, for the result screen (the whole sentence is in the plan words)
        extra["faces_short"] = faces_short(acc)
    # RUN-11: where the run's time went (engines/fea_times), for the record and the report's table
    from meshpipeline.engines import fea_times as TIMES
    spent = TIMES.load(ws)
    if spent:
        extra["times"] = {**spent, "rows": TIMES.table_rows(spent)}
    # NOTE-new5: what the mesh is made of and its size, in one plain line on the result panel - the size the same
    # number the global-size row is judged on (fea_requirements.typical_size, measured on the delivered mesh)
    order = int(q.get("element_order") or 2)
    extra["element_words"] = "4-node tets" if order == 1 else "10-node tets"
    if float(fea.get("typical_size_mm") or 0) > 0:
        extra["typical_size_mm"] = float(fea["typical_size_mm"])
    # FEAW-new1: 4-node tetrahedra when the user asked for linear elements - said as built, in every line
    tets = "4-node tetrahedra (linear)" if order == 1 else "quadratic tetrahedra (10-node)"
    # SHSTAGE-7b: a shell asked for and this solid delivered instead - why, the report's first line
    from meshpipeline.engines.shell_run import asked_not_made
    lead = asked_not_made(ws)
    if lead:
        extra["lead"] = lead
    return {**extra,
        "title": "FEA mesh",
        "summary": (f"{cells:,} {tets}, a solid mesh"
                    + (f" of {len(asm['parts'])} parts" if asm else "")
                    + (f", {level} level" if level else "") + f"; {len(faces)} named faces."),
        "level": level,
        # the one sentence the result screen, the report and the chat all say (contracts/mesh_units)
        "units": {"mesh": mesh_units, "words": export_units_words()},
        "check": {"outcome": outcome, "words": said, "rows": rows,
                  "solvers": "Limits: the strictest of Abaqus/CalculiX, Nastran and Ansys."},
        "elements": cells,
        "through_wall": through,
        "plan_words": (list(plan.get("words") or []) + ([net["words"]] if net and net.get("words") else [])
                       + [w for w in [tiny_words(tiny), faces_said, (roots or {}).get("words")] if w]
                       + _asked_words(q)),
        **({"roots": roots} if roots else {}),
        "hot_spots": spots,
        "faces": faces,
        "download": {"words": "The full download holds:",
                     "contains": [{"file": f, "words": w} for f, w in (CONTAINS_LINEAR if order == 1 else CONTAINS)
                                  if _present(ws, f)],
                     "later": SAME_NUMBERS},
        # PASS / WARNINGS / FAIL PER SOLVER, by each solver's own published checks
        # (engines/fea_solvers.py), with its file and whether that solver has really run it
        "solvers": [_ready(ws, line) for line in judge({**q, **(fea.get("quality") or {})})],
    }


__all__ = ["CONTAINS", "CONTAINS_LINEAR", "JOINT_WORDS", "SAME_NUMBERS", "assembly_block", "results", "roots_block",
           "safety_net_block",
           "viewer_face_names"]
