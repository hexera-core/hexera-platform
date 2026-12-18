# Responsibility: Say what the FEA stage shows for a part - its size, its unit, how many bodies the
# file has and what the clean check found - and, for an assembly, its parts, where they touch or
# pass into each other, and the one question how they are connected. Also say which stage a
# session's check opens on, from what the user said the mesh is for.
# Boundaries: pure over the stored check's facts and the conversation; it stores nothing and
# meshes nothing. The unit box and its suggestion stay the generic check's (api/v1/geometry).
# It also serves what the measurement found (cad/fea_measure, FEA build step 3) - the thinnest wall
# and the stress hot spots - for the stage to show, and re-reads that record in a confirmed unit.
# Collaborates with: application/purpose_map.py (the route), api/v1/geometry.py (serves the view,
# takes the connection answer), ui/js/render/fea_form.js (draws it), cad/fea_measure.py and
# cad/fea_assembly.py (the record), application/geometry_check.py (measures and stores it),
# application/pipeline_run.py (reads the stored answer into the run).
from __future__ import annotations

from meshpipeline.cad import fea_pairs as FP

#: The question the stage asks (design 3.1, Areen's words).
QUESTION = "Is this your part and are the units right?"
#: An assembly's one question (design 14), and its answers: bonded is the default.
CONNECTION_QUESTION = "How are the parts connected?"
CONNECTION_OPTIONS = (
    {"key": "bonded", "label": "Bonded", "words": "welded or glued: the parts move as one where they touch"},
    {"key": "contact", "label": "Contact", "words": "they can slide or separate where they touch"},
)
DEFAULT_CONNECTION = "bonded"
#: PLAN-fea-18: THE SMALL-GAP JOIN as the stage proposes it - parts that face each other across a small
#: gap are joined there (a weld or a thread the CAD does not draw), unless the user switches it off.
GAP_JOIN_QUESTION = "Join parts across small gaps (welds and threads the CAD does not draw)"
DEFAULT_GAP_JOINS = True
#: The check modes a stage opens in. "thermal" is the ECXML model's own (contracts/intake_formats).
STAGE_FLOW, STAGE_FEA, STAGE_THERMAL = "flow", "fea", "thermal"


def stage_route(stored: dict | None, messages) -> str:
    """Which stage the check opens on: "thermal" for a whole thermal model (its file decides),
    "fea" or "flow" once the user's words settle the purpose (application/purpose_map), and ""
    while they do not - no answer yet, or the one purpose question still open. A stage opened
    before the purpose is known would show an FEA part the flow form and its stickers. A part confirmed on its stage
    keeps that stage, as the intake's route does (agents/intake/flow.route_of): a question that merely mentions the
    other analysis changes nothing; only the part check opened again does (it takes the confirmation away)."""
    from meshpipeline.application import purpose_map as pm
    from meshpipeline.application.geometry_confirmation import _is_declaration, fea_declared
    from meshpipeline.contracts.intake_formats import THERMAL_CHECK

    if (stored or {}).get("check_mode") == THERMAL_CHECK:
        return STAGE_THERMAL
    if any(isinstance(m, dict) and _is_declaration(m) for m in messages or ()):
        return STAGE_FEA if fea_declared(messages) else STAGE_FLOW
    reading = pm.reading_for(messages)
    if not reading.settled:
        return ""
    return STAGE_FEA if reading.route == pm.ROUTE_FEA else STAGE_FLOW


def body_count(facts: dict | None) -> int | None:
    """How many solid bodies the scout found (separate shells, for a triangle file); None unknown."""
    try:
        n = (facts or {}).get("solids")
        return int(n) if n is not None else None
    except (TypeError, ValueError):
        return None


def sewn_body_count(facts: dict | None) -> int | None:
    """How many bodies a file of loose surfaces sews into (cad/fea_measure.sewn_bodies), when it has no
    solids to count; None otherwise."""
    from meshpipeline.cad.fea_measure import FACT_KEY

    rec = (facts or {}).get(FACT_KEY)
    try:
        n = rec.get("bodies_sewn") if isinstance(rec, dict) else None
        return int(n) if n is not None else None
    except (TypeError, ValueError):
        return None


def piece_count(facts: dict | None) -> int | None:
    """How many separate pieces the clean check found (cad/validity: its connected bodies) - more
    than the solids when one solid is made of pieces that pass into each other, as a turbine blade
    and its root drawn as two overlapping lumps of one solid. None when it did not count them."""
    try:
        n = (((facts or {}).get("validity") or {}).get("measured") or {}).get("bodies")
        return int(n) if n is not None else None
    except (TypeError, ValueError):
        return None


def clean_words(facts: dict | None) -> tuple[bool | None, str]:
    """The CAD check in plain words: (clean yes/no/unknown, one sentence). The verdict is the CAD repair's own
    inspection (application/intake_cad_check), so the stage and the repair never disagree about what is wrong."""
    from meshpipeline.application import intake_cad_check as ICC

    f = facts or {}
    if ICC.FACT_KEY not in f:
        # A CHECK MADE BEFORE THE REPAIR'S INSPECTION JOINED IT (a stored or reused check, Dec 2026) has no
        # `cad_check`: its own clean check (cad/validity, #224) still says what it found - never "not checked"
        v = f.get("validity") or {}
        clean, summary = v.get("clean"), str(v.get("summary") or "").strip()
        if v.get("kind") in ("unchecked", "check_failed") or clean not in (True, False):
            return None, summary or ICC.UNCHECKED_SUMMARY
        return clean, summary or (ICC.CLEAN_SUMMARY if clean else "The geometry is not clean.")
    v = f.get(ICC.FACT_KEY) or {}
    clean = v.get("clean")
    summary = str(v.get("summary") or "").strip()
    if clean not in (True, False):
        return None, summary or ICC.UNCHECKED_SUMMARY
    if clean is True:
        return True, summary or ICC.CLEAN_SUMMARY
    return False, summary or "The geometry is not clean."


def declared_clean(facts: dict | None, messages=None) -> str:
    """The clean check's sentence for the confirmation's declaration. A FILE THAT IS A SURFACE (SURF-6) is not
    declared "not clean" for the open edges that make it a surface: what else the check found is said, else that it
    is a surface."""
    from meshpipeline.application import surface_check

    if surface_check.is_surface(facts, messages):
        return str((surface_check.clean_view(facts) or {}).get("clean_summary") or surface_check.DECLARED_CLEAN)
    # THE STAGE'S OWN LINE LEADS (fea_view clean_short): the Confirmed card and the stage say the same
    # thing about the same part - a part the stage flagged is never declared "clean", and one the check
    # never ran on is "Not checked", never "not clean"
    clean, said = clean_words(facts)
    blocked = blocker(facts, messages)[0]
    short = clean_line(facts, clean, blocked, [] if blocked else warnings(facts))
    if short == "Not checked":
        return said if said.lower().startswith("not checked") else f"Not checked: {said}"
    if short == "Clean" or short.rstrip(".") in said:
        return said
    return f"{short}. {said}"


#: NOT A CLOSED SOLID (Areen's Camaro STL, 2026-10-23: a car body of 395 open, overlapping surface
#: pieces was told "395 separate bodies - export each part on its own"). Version 1 meshes a closed
#: solid; what the clean check found that rules one out, in plain words, worst first. Every mesh
#: format (STL, OBJ, PLY, 3MF, GLB) and a CAD file with no solid in it are read the same way.
NOT_SOLID_REASONS = (
    ("open_shell", "its faces do not close around a volume"),
    ("open_boundary", "its surface has open edges - holes in the skin"),
    ("zero_volume", "it encloses no volume"),
    ("flat", "it is flat"),
    ("bodies_overlap", "separate pieces of it pass into each other"),
    ("non_manifold_edges", "some edges join more than two faces"),
    ("non_manifold_vertices", "some surfaces touch only at a point"),
)
NOT_SOLID = ("This is a surface, not a closed solid: {why}. FEA version 1 meshes closed solids only; "
             "shell meshes for surfaces like this are coming.")
#: The way on from a part version 1 cannot mesh.
WAY_OUT_SOLID = ("To go on, upload the part as one closed solid (a STEP from your CAD, or a watertight "
                 "STL). If you meant a fluid flowing around or through it (CFD), upload it again and "
                 "say so.")
_BREP_FORMATS = ("step", "stp", "iges", "igs", "brep", "3dm")  # a Rhino model is read as CAD


def has_solid(facts: dict | None) -> bool:
    """A CLOSED SOLID CAN BE READ from the file: a CAD file with at least one solid body, or a triangle
    file whose surface closes. Then nothing the clean check says stops the stage (MESH-1: mesh first,
    warn - a good file is never blocked by our own broken-CAD checks)."""
    f = facts or {}
    v = f.get("validity") or {}
    n = body_count(f)
    brep = str(f.get("source_format") or "").lower() in _BREP_FORMATS and v.get("kind") != "triangles"
    if brep and n and n >= 1:
        return True
    if v.get("kind") in ("unchecked", "check_failed") or v.get("clean") is None:
        # the clean check could not say: never a stop on a file we could not judge
        return True
    errors = {str(r.get("code")) for r in v.get("reasons") or []
              if isinstance(r, dict) and str(r.get("severity") or "error") == "error"}
    # a triangle surface closes into a solid when it has no open edge and no edge shared by more than
    # two faces (the Camaro STL: 395 overlapping skins with non-manifold edges is a surface)
    # a CAD file of faces with no solid entity is still a solid when its faces close (the FEA staging
    # makes the closed shells solids - engines/fea_driver.solids_from_shells)
    if brep:
        return not (errors & {"open_shell", "open_boundary", "zero_volume", "flat"})
    return not (errors & {"open_shell", "open_boundary", "zero_volume", "flat", "non_manifold_edges"})


def not_solid_message(facts: dict | None) -> str:
    """The plain message for a file that is not one closed solid, "" when nothing says so - or when a
    closed solid can still be read from it (then what the clean check found is a warning: warnings())."""
    if has_solid(facts):
        return ""
    f = facts or {}
    v = f.get("validity") or {}
    errors = {str(r.get("code")) for r in v.get("reasons") or []
              if isinstance(r, dict) and str(r.get("severity") or "error") == "error"}
    n = body_count(f)
    brep = str(f.get("source_format") or "").lower() in _BREP_FORMATS and v.get("kind") != "triangles"
    if brep and n is not None and n > 1:
        # CLOSED SOLIDS PASSING INTO EACH OTHER are an assembly's interference: a meshing choice
        # (bonded: one piece there; contact: a pair), never a reason to stop (design 14)
        errors.discard("bodies_overlap")
    said = [words for code, words in NOT_SOLID_REASONS if code in errors]
    if brep and n == 0 and not said:
        said = ["the file holds faces but no solid"]
    if not said:
        return ""
    why = " and ".join(said[:2])
    if n is not None and n > 1 and v.get("kind") == "triangles":
        why = f"it is made of {n} separate surface pieces, and {why}"
    return NOT_SOLID.format(why=why)


#: A BODY THAT CROSSES ITSELF is a CAD defect (Areen, 23 Oct): found, named and stopped at the stage,
#: never healed here - the CAD repair stage owns healing.
SELF_OVERLAP = "{who} overlaps itself – it needs CAD repair before it can be meshed."
WAY_OUT_REPAIR = "Fix it in your CAD and upload it again."
WAY_OUT_REPAIR_PART = "Fix it in your CAD and upload it again, or remove that part and upload the rest."


def _part_label(pid: str, name: str) -> str:
    return f"Part {name} ({pid})" if name else pid


def self_overlap_message(facts: dict | None) -> tuple[str, str]:
    """(the plain message, the way on) for a body whose surface passes through itself - ("", "") when
    none does. An assembly's part is named (its CAD name and Part_k); a single part is "This part"."""
    from meshpipeline.cad.fea_assembly import FACT_KEY as ASM_KEY
    from meshpipeline.cad.fea_measure import FACT_KEY

    f = facts or {}
    v = f.get("validity") or {}
    hit = next((r for r in v.get("reasons") or [] if isinstance(r, dict)
                and str(r.get("code")) == "self_intersection" and str(r.get("severity") or "error") == "error"),
               None)
    if hit is None:
        return "", ""
    n = body_count(f)
    if n is None or n <= 1:
        return SELF_OVERLAP.format(who="This part"), WAY_OUT_REPAIR
    measured = f.get(FACT_KEY)
    rec = measured.get(ASM_KEY) if isinstance(measured, dict) else None
    names = {str(p.get("id")): str(p.get("name") or "") for p in (rec or {}).get("parts") or []
             if isinstance(p, dict)}
    bodies = [int(b) for b in ((hit.get("details") or {}).get("bodies") or []) if 1 <= int(b) <= n]
    if not bodies:
        return SELF_OVERLAP.format(who="A part"), WAY_OUT_REPAIR_PART
    said = [SELF_OVERLAP.format(who=_part_label(f"Part_{b}", names.get(f"Part_{b}", ""))) for b in bodies[:3]]
    if len(bodies) > 3:
        said.append(f"So do {len(bodies) - 3} more part(s).")
    return " ".join(said), WAY_OUT_REPAIR_PART


#: A SURFACE THAT FOLDS BACK ON ITSELF (cad/fold_back.py; car_vs_pole, 24 Oct): two faces lying on each
#: other along an edge - a knife edge of almost no angle or a crack of almost no width - which no mesher
#: can fill. A CAD defect like a self-overlap: found, named and stopped at the stage, never healed here.
FOLD_BACK = ("{who} has a paper-thin fold: {faces} lie on top of each other along an edge {length} long. "
             "It needs CAD repair before it can be meshed.")


def _length_words(mm: float) -> str:
    return f"{mm / 1000.0:.2g} m" if mm >= 1000.0 else f"{mm:.3g} mm"


def fold_back_message(facts: dict | None) -> tuple[str, str]:
    """(the plain message, the way on) for a part whose surface folds back on itself - ("", "") when
    none does. The longest fold is named, with its part (an assembly's) and its two faces."""
    from meshpipeline.cad.fea_assembly import FACT_KEY as ASM_KEY
    from meshpipeline.cad.fea_measure import FACT_KEY

    measured = (facts or {}).get(FACT_KEY)
    folds = [f for f in (measured or {}).get("fold_back") or [] if isinstance(f, dict)] \
        if isinstance(measured, dict) else []
    if not folds:
        return "", ""
    worst = max(folds, key=lambda f: float(f.get("length_mm") or 0.0))
    faces = " and ".join(str(x) for x in worst.get("faces") or []) or "two faces"
    length = _length_words(float(worst.get("length_mm") or 0.0))
    n = body_count(facts)
    if n is None or n <= 1:
        return FOLD_BACK.format(who="This part", faces=faces, length=length), WAY_OUT_REPAIR
    rec = measured.get(ASM_KEY) if isinstance(measured, dict) else None
    names = {str(p.get("id")): str(p.get("name") or "") for p in (rec or {}).get("parts") or []
             if isinstance(p, dict)}
    pid = f"Part_{int(worst.get('body') or 0)}"
    who = _part_label(pid, names.get(pid, "")) if worst.get("body") else "A part"
    parts = sorted({int(f.get("body") or 0) for f in folds})
    more = f" Folds are found in {len(parts)} parts." if len(parts) > 1 else ""
    return FOLD_BACK.format(who=who, faces=faces, length=length) + more, WAY_OUT_REPAIR_PART


#: MESH-1: what the stage says beside a possible defect (Areen, 24 Oct: mesh first).
MESH_RULE = "MESH-1"
TRY_ANYWAY = ("The mesh will be tried anyway: if it fails at that spot, the part needs CAD repair there; "
              "if it succeeds, the result notes the spot.")


def warnings(facts: dict | None) -> list[str]:
    """MESH-1: what the CAD check found on a part a closed solid can be read from - each a WARNING the user can go
    on past, never a stop: every problem the CAD repair's own inspection reports (application/intake_cad_check),
    in its words, with where it is - and what our own measure finds that valid CAD can still hold and a mesh
    cannot (a face crossing another of its body, a paper-thin fold or knife edge: cad/suspect_defects, confirmed
    only when two independent measures agree). The repair finds no defect in those, so they are said here."""
    from meshpipeline.application import intake_cad_check as ICC
    from meshpipeline.cad import suspect_defects as SD

    f = facts or {}
    if not has_solid(f):
        return []
    from meshpipeline.application import loose_surface

    # LOOSE-1: surfaces in no solid, which a solid mesh leaves out - said first, with what share of the model they are
    loose = loose_surface.stage_warning(f)
    out = ([loose] if loose else []) + ICC.problem_lines(f)
    names, many = _part_names(f), (body_count(f) or 0) > 1
    seen: set = set()
    for sus in _suspects(f):
        key = (sus.get("kind"), int(sus.get("body") or 0), tuple(sorted(sus.get("faces") or [])))
        if key in seen:
            continue
        seen.add(key)
        pid = f"Part_{int(sus.get('body') or 0)}"
        out.append(SD.words(sus, _part_label(pid, names.get(pid, "")) if many and sus.get("body") else "The part"))
    if ICC.FACT_KEY not in f:
        # an older stored check (no repair inspection): its own clean check's findings, as they were said
        v = f.get("validity") or {}
        found = {str(r.get("code")) for r in v.get("reasons") or []
                 if isinstance(r, dict) and str(r.get("severity") or "error") == "error"}
        said = [words for code, words in NOT_SOLID_REASONS if code in found
                and not (code == "bodies_overlap" and many)]
        if said:
            out.append(f"The clean check says {' and '.join(said[:2])}, though a solid can be read from the file.")
    if out:
        out.append(TRY_ANYWAY)
    return out


def check_live(stored: dict | None) -> bool:
    """Whether the stored check is still running (pending or scouted): its FEA measurement may still come."""
    from meshpipeline.application.geometry_check import STATUS_PENDING, STATUS_SCOUTED

    return str((stored or {}).get("status") or "") in (STATUS_PENDING, STATUS_SCOUTED)


def blocker(facts: dict | None, messages=None, *, live: bool = True) -> tuple[str, str, str]:
    """(what stops version 1, its kind - "surface" | "gap" | "surface_reading" | "surface_unread" | "", the way on)
    for the stage and the confirmation alike. Several bodies are no stop: an assembly is meshed (design 14); a body
    that crosses itself is (it needs CAD repair; detected only, never healed). A CAD FILE THAT IS A SURFACE
    (application/surface_check, SURF-1) is no stop either: it is meshed as a shell. `messages`: the
    conversation, for a shell or a thickness said after the check. SURF-18: a CAD file with no solid whose surface
    reading is still to come (`live`: the check is still running) waits ("surface_reading", no way out to give);
    one whose measurement ended with no reading says what stopped it ("surface_unread") - never "coming"."""
    from meshpipeline.application import surface_check

    if surface_check.is_surface(facts, messages):
        return "", "", ""
    if surface_check.is_gap(facts, messages) and not has_solid(facts):
        return surface_check.GAP_WORDS, "gap", surface_check.GAP_WAY_OUT
    # MESH-1 (Areen, 24 Oct): only a file no closed solid can be read from stops here - a surface, or
    # nothing at all. A face crossing another, a fold, an open or invalid patch on a readable solid are
    # warnings (warnings()): the mesh is tried, and only a mesh that fails at that spot says
    # "needs CAD repair" (engines/fea_driver)
    surface = not_solid_message(facts)
    if surface:
        if surface_check.reading_pending(facts, live=live):
            return surface_check.PENDING_WORDS, surface_check.PENDING_KIND, ""
        unread = surface_check.unread_why(facts, live=live)
        if unread:
            return surface_check.UNREAD_WORDS.format(why=unread), surface_check.UNREAD_KIND, surface_check.UNREAD_WAY_OUT
        return surface, "surface", WAY_OUT_SOLID
    return "", "", ""


#: What a suspect is, in the clean check's one line on the stage.
_SUSPECT_SHORT = {"fold": "a paper-thin fold", "self_overlap": "self-crossing faces"}


def _suspects(facts: dict) -> list[dict]:
    """What the stage still says from cad/suspect_defects (the FEA measure's `suspects`) beside the repair's own
    inspection: a paper-thin fold or knife edge (a measured angle between two faces - valid CAD the repair finds
    nothing in, and one no mesh resolves), and faces crossing that two independent measures CONFIRM. A crossing
    one measure alone suspects stays off the stage: those were the old check's false alarms. When the repair's
    inspection already names problems, a confirmed crossing is left to its words (the same place, said once)."""
    from meshpipeline.application import intake_cad_check as ICC
    from meshpipeline.cad.fea_measure import FACT_KEY

    raw = facts.get(FACT_KEY)
    repair_said = int((facts.get(ICC.FACT_KEY) or {}).get("count") or 0) > 0
    return [s for s in (raw.get("suspects") or [] if isinstance(raw, dict) else [])
            if isinstance(s, dict) and (s.get("kind") == "fold" or (s.get("confirmed") and not repair_said))]


def _part_names(facts: dict) -> dict[str, str]:
    """Each assembly part's id and its name from the file (cad/fea_assembly's record)."""
    from meshpipeline.cad.fea_assembly import FACT_KEY as ASM_KEY
    from meshpipeline.cad.fea_measure import FACT_KEY

    raw = facts.get(FACT_KEY)
    rec = raw.get(ASM_KEY) if isinstance(raw, dict) else None
    return {str(p.get("id")): str(p.get("name") or "") for p in (rec or {}).get("parts") or [] if isinstance(p, dict)}


def clean_line(facts: dict | None, clean: bool | None, blocked: str, found: list[str] | None = None) -> str:
    """The CAD check in ONE short line for the stage ("Clean", "2 problems - we'll still try", "Not a closed
    solid"); the full words open under it (fea_view's clean_details)."""
    from meshpipeline.application import intake_cad_check as ICC

    if blocked:
        return "Not a closed solid"
    f = facts or {}
    from meshpipeline.application import loose_surface

    loose = loose_surface.of_facts(f)
    if loose and loose_surface.most_missing(loose):
        # LOOSE-1: most of the model is surfaces a solid mesh leaves out - that is the line, before any problem count
        return (f"{loose_surface._pct(loose.get('area_share') or 0)} of the model is loose surfaces - a solid mesh "
                "leaves them out")
    names, many = _part_names(f), (body_count(f) or 0) > 1
    whos: dict[str, set] = {}
    for sus in _suspects(f):
        pid = f"Part_{int(sus.get('body') or 0)}"
        who = (names.get(pid) or pid) if many and sus.get("body") else ("A part" if many else "The part")
        whos.setdefault(who, set()).add(str(sus.get("kind") or "self_overlap"))
    if whos and not int((f.get(ICC.FACT_KEY) or {}).get("count") or 0):
        # what our measure found on valid CAD (a fold, a knife edge, faces crossing), the repair having nothing
        kinds = set().union(*whos.values())
        what = _SUSPECT_SHORT.get(next(iter(kinds)), "faces to check") if len(kinds) == 1 else "faces to check"
        who = next(iter(whos)) if len(whos) == 1 else f"{len(whos)} parts"
        return f"{who} may have {what} - we'll still try"
    if clean is True and not (warnings(facts) if found is None else found):
        return "Clean"
    if clean is None:
        return "Not checked"
    n = int(((facts or {}).get(ICC.FACT_KEY) or {}).get("count") or 0)
    return f"{n} problem{'s' if n != 1 else ''} - we'll still try" if n else "Not clean - we'll still try"


def clean_details(said: str, clean: bool | None, found: list[str]) -> list[str]:
    """The clean check's full words, one line each, for the stage to open under its one line: what the check said
    (nothing for a clean part) and each warning ("we'll still try" is in the line already)."""
    out = [] if clean is True or not said else [said]
    out += [w for w in found if w != TRY_ANYWAY]
    return out


def _said(note) -> str:
    """A reading note as a sentence: capital first letter, one full stop."""
    t = str(note).strip()
    return t[:1].upper() + t[1:].rstrip(".") + "."


def fea_view(facts: dict | None, messages=None, *, live: bool = True, notes=None, offers: dict | None = None) -> dict:
    """What the FEA stage shows beside the part (the size and unit come with the proposal); for an
    assembly also its parts, their interfaces and the connection question. SURF-18: while a CAD file with no solid
    is still being read as a surface, `waiting` says so and Proceed waits - no stop and no way out is shown."""
    from meshpipeline.application import surface_check

    clean, said = clean_words(facts)
    blocked, kind, way_out = blocker(facts, messages, live=live)
    waiting = ""
    if kind == surface_check.PENDING_KIND:
        waiting, blocked = blocked, ""
    found = [] if blocked or waiting else warnings(facts)
    details = clean_details(said, clean, found)
    if found:
        said = f"{said} {' '.join(found)}".strip()
    out = {"question": QUESTION, "bodies": body_count(facts), "pieces": piece_count(facts),
           "clean": clean, "clean_summary": said, "single_part_only": blocked, "blocked_kind": kind, "way_out": way_out,
           "can_proceed": not (blocked or waiting), "waiting": waiting, "warnings": found,
           "measure": None if waiting else measure_view(facts),
           "clean_short": surface_check.PENDING_SHORT if waiting else clean_line(facts, clean, blocked, found),
           "clean_details": details,
           # THE PANEL'S TITLE: an assembly is named after its file - the first part's own name would read as the
           # whole (a bolt's name over an 11-part assembly); "" leaves the stage its own
           "title": str((facts or {}).get("file_name") or "") if (body_count(facts) or 0) > 1 else "",
           # ...and a one-part file whose part has no real name (a STEP writer's "UNIDENTIFIED_PRODUCT", live run 4)
           # is named after its file too
           "file_name": str((facts or {}).get("file_name") or "")}
    sewn = sewn_body_count(facts)
    if sewn is not None:
        out["bodies_sewn"] = sewn
    # RHINO-2: WHAT THE FILE'S READING SAYS, on the stage under the check (objects carried as their triangles,
    # objects left out and why), never only in the record
    said_notes = [_said(n) for n in list((facts or {}).get("file_notes") or [])[:4] if str(n).strip()]
    if said_notes:
        out["file_notes"] = said_notes
    if surface_check.is_surface(facts, messages):
        # SURF-6: A SURFACE'S OPEN EDGES ARE ITS OWN - the check row says what the file is, not that it is broken;
        # and the solid measurement (a thinnest wall, hot spots to refine) is not said of a sheet: it has no wall
        # to measure, and its sizes are the shell rules'
        out.update(surface_check.clean_view(facts) or {})
        out["measure"] = None
    # several closed solids: an assembly, with its one question (a surface that is no solid stops first)
    asm = None if blocked or waiting else assembly_view(facts)
    if asm is not None:
        out["assembly"] = asm
    plan = None if blocked or waiting else plan_view(facts, notes, offers=offers)
    if plan is not None:
        out["plan"] = plan
    return out


#: PLAN-fea-22: THE SIZE CHOICE as the stage asks it - the full-rules mesh or a quicker one (application facts
#: key, engines/fea_plan_options); the full-rules mesh is made when nothing was picked.
PLAN_FACT_KEY = "fea_plan"
PLAN_QUESTION = "Which mesh?"
PLAN_FULL, PLAN_QUICKER = "full", "quicker"
#: TIME-11: THE SIZING ALWAYS ENDS. Why it was not sized, in the stage's words (plan_view adds what the run does):
#: stopped by its own clock (engines/fea_plan_options.BUDGET_S), or its worker gone (killed, its machine rolled)
SIZING_OUT_OF_TIME = "Sizing the mesh did not finish in {minutes} minutes"
SIZING_WORKER_GONE = "The worker sizing the mesh stopped before it finished"
#: an ended naming task whose sizing marker is still on the check this long after it ended stored nothing (the
#: result is written before the task ends: the grace only covers a reader that read the two a moment apart)
SIZING_END_GRACE_S = 30.0
#: the rule a settled sizing names on its fact
SIZING_RULE = "TIME-11"


def out_of_time_words(budget_s: float | None = None) -> str:
    """TIME-11: the sizing stopped by its clock, in minutes."""
    from meshpipeline.engines.fea_plan_options import BUDGET_S
    seconds = BUDGET_S if budget_s is None else float(budget_s)
    return SIZING_OUT_OF_TIME.format(minutes=max(1, round(seconds / 60.0)))


def sizing_now(facts: dict | None, naming: dict | None, now: float) -> dict | None:
    """TIME-11: the check's facts with a size choice still marked "sizing" settled when nothing will ever end it: past
    the marker's own deadline (`until`: the sizing's clock and its margins - its worker would have stored the clock's
    stop by then), or its worker gone (the naming task's record, `naming`: ended with the marker still on the check,
    or its heartbeat quiet for application/geometry_progress.BEAT_STALE_S). Settled, it is "not sized" with why in
    plain words (`stopped`: "clock" or "worker"), so the stage and the chat stop waiting and the run sizes it
    itself. Pure; the same facts when nothing is settled."""
    got = (facts or {}).get(PLAN_FACT_KEY)
    if not isinstance(got, dict) or not got.get("sizing"):
        return facts
    stopped = ""
    try:
        until = float(got.get("until") or 0.0)
    except (TypeError, ValueError):
        until = 0.0
    if until and now > until:
        stopped = "clock"
    elif got.get("where"):
        # TIME-21: SIZED AWAY FROM THE NAMING TASK (on a VM, or by its watch after the VM failed it): that task has
        # ended by design, so only the marker's own clock settles it
        stopped = ""
    elif isinstance(naming, dict):
        ended = naming.get("ended_at")
        if ended is not None:
            try:
                gone = now - float(ended) > SIZING_END_GRACE_S
            except (TypeError, ValueError):
                gone = False
        else:
            from meshpipeline.application import geometry_progress as gp
            gone = gp.beating(naming, now) is False
        stopped = "worker" if gone else ""
    if not stopped:
        return facts
    why = out_of_time_words() if stopped == "clock" else SIZING_WORKER_GONE
    return {**(facts or {}), PLAN_FACT_KEY: {"sized": False, "why": why, "stopped": stopped, "rule": SIZING_RULE}}


def _elements_words(n: int, at_least: bool = False) -> str:
    said = f"{n / 1e6:.1f} million" if n >= 1_000_000 else f"{n:,}"
    return f"{'at least' if at_least else 'about'} {said} elements"


def _time_words(minutes, usual=None) -> str:
    """A mesh's time: what it usually takes and its upper end (Areen, 28 Oct)."""
    from meshpipeline.engines.fea_plan_options import minutes_words
    try:
        m = int(minutes)
    except (TypeError, ValueError):
        return ""
    try:
        u = int(usual) if usual is not None else None
    except (TypeError, ValueError):
        u = None
    return minutes_words(u, m)


#: said once under the times: a pass the ladder repeats takes longer than one pass
RETRY_WORDS = "A retry can take longer."


def _machine_words(row: dict) -> str:
    if row.get("standard"):
        return "the standard machine"
    if isinstance(row.get("cores"), int) and row["cores"] > 0:
        from meshpipeline.contracts import mesh_machine as MM
        return MM.phrase(row)                          # RUN-10: as the run's live line says it
    cpus = row.get("cpus")
    if isinstance(cpus, int) and cpus > 0:
        return f"a {cpus}-core machine"                # RUN-10: as the run's live line says it
    gib = row.get("memory_gib")
    return f"a {gib:g} GiB machine" if isinstance(gib, (int, float)) and gib else "a bigger machine"


def _option(row: dict, key: str, recommended: str) -> dict:
    # WORD-tmp5: plain words for the two meshes ("Full rules" named our rulebook, not the mesh)
    label = "Full accuracy" if key == PLAN_FULL else "Quicker"
    bits = [_elements_words(int(row.get("elements") or 0), bool(row.get("at_least"))), _machine_words(row),
            _time_words(row.get("minutes"), row.get("usual_minutes"))]
    words = " · ".join(b for b in bits if b)
    if key == PLAN_QUICKER and row.get("short_zones"):
        n = int(row["short_zones"])
        words += f" · {n} zone{'' if n == 1 else 's'} made coarser"
    return {"key": key, "label": label, "words": words, "recommended": key == recommended,
            "short": list(row.get("short") or [])[:6], "short_kinds": list(row.get("short_kinds") or [])}


def plan_view(facts: dict | None, notes=None, *, offers: dict | None = None) -> dict | None:
    """PLAN-fea-22, the size choice as the stage shows it: "sizing" while the check plans the mesh, then the two
    meshes with the one the evidence recommends (preselected) and why - or, when the full-rules mesh fits the
    standard machine, that there is nothing to choose; "not sized" when the check could not plan it in time
    (the run sizes it and takes the recommended mesh itself - it never waits for the user). None before the check
    started sizing it."""
    got = (facts or {}).get(PLAN_FACT_KEY)
    if not isinstance(got, dict):
        return None
    if got.get("sizing"):
        # WORD-tmp2: no "by then" with nothing it points at - what happens if they press Proceed first, in plain words;
        # the console replaces this line once the part is confirmed (render/fea_form.settlePlan)
        return {"state": "sizing", "words": ("Sizing the mesh... You need not wait: if you proceed first, the run sizes "
                                                 "it and takes the recommended mesh.")}
    if not got.get("sized"):
        return {"state": "not_sized", "words": (got.get("why") or "The mesh is sized when it runs") + ": "
                "the run sizes it and takes the recommended mesh, without waiting for you."}
    full = got.get("full") or {}
    stand = got.get("stand") if isinstance(got.get("stand"), dict) else None
    if stand and (not got.get("choice") or got.get("recommended") != PLAN_QUICKER):
        # NOTE-26: THE COUNT A RUN STARTED NOW WOULD PLAN (application/plan_cost.stand: the team's standard and the AI
        # step's decision with it, the function the first count line's "from" and the run use) - the card and the
        # chat never state two counts for the same mesh (the C5 knuckle: "about 883,835" here, "from about 1.1
        # million" in the chat)
        full = {**full, **{k: v for k, v in stand.items() if k in (
            "elements", "at_least", "where", "machine", "cpus", "cores", "memory_gib", "standard", "minutes",
            "usual_minutes")}}
        if stand.get("source") == "asked":
            # NOTE-61: the count the notes state, before it is costed: the run aims at it - its time and machine are
            # the run's to say, never the other count's
            full = {k: v for k, v in full.items() if k not in ("minutes", "usual_minutes")}
            full["asked"] = str(stand.get("mode") or "about")
    rec = PLAN_QUICKER if got.get("recommended") == PLAN_QUICKER else PLAN_FULL
    options = [_option(full, PLAN_FULL, rec)]
    if got.get("choice") and isinstance(got.get("quicker"), dict):
        options.append(_option(got["quicker"], PLAN_QUICKER, rec))
    why = str(got.get("why") or "")
    out: dict = {"state": "sized", "choice": len(options) > 1, "recommended": rec,
                 "why": " ".join(w for w in (why, RETRY_WORDS) if w),
                 "question": PLAN_QUESTION, "options": options}
    # PLAN-fea-46: the offers to mesh over small features, with their cost - each taken or not by the user's notes
    from meshpipeline.engines import fea_feature_offers as FO
    # `offers`: those of the plan the next run will mesh (engines/fea_feature_offers.next_run: the plan with the
    # user's notes, when they typed something it costs) - else the check's own, planned before any notes
    shown = FO.view(offers if offers is not None else got.get("offers"), notes)
    if shown:
        out["offers"] = shown
    if len(options) == 1:
        # NOTHING TO CHOOSE: ONE PLAIN LINE (s06, 3 Dec: the count's line and a "full-rules mesh ... nothing to choose"
        # note under it each said "A retry can take longer.") - the count and the time, and the machine only when it
        # is not the standard one (RUN-10: a faster machine to finish sooner)
        count = _elements_words(int(full.get("elements") or 0), bool(full.get("at_least")))
        if full.get("asked"):
            bound = {"at_most": "at most", "at_least": "at least"}.get(str(full["asked"]), "about")
            count = f"{bound} {count.split(' ', 1)[1]}, as you asked"
        where = "" if full.get("standard", True) else f" on {_machine_words(full)}"
        when = _time_words(full.get("minutes"), full.get("usual_minutes"))
        out["words"] = f"{count[:1].upper()}{count[1:]}{where}{f', {when}' if when else ''}."
        out["why"] = ""
    return out


def plan_answer(value, facts: dict | None) -> str:
    """The size choice the stage sent, checked against what the check offered: "full" or "quicker" when there
    was a choice (the recommended one when the stage sent neither), "" when there was none to make."""
    view = plan_view(facts)
    if not view or not view.get("choice"):
        return ""
    v = str(value or "").strip().lower()
    return v if v in (PLAN_FULL, PLAN_QUICKER) else str(view.get("recommended") or PLAN_FULL)


def plan_words(answer: str, facts: dict | None) -> str:
    """The size choice in the declaration's words."""
    view = plan_view(facts) or {}
    opt = next((o for o in view.get("options") or [] if o["key"] == answer), None)
    if not opt:
        return ""
    return f"Mesh: {opt['label'].lower()} ({opt['words']})."


def plans_object_key(session_id: str) -> str:
    """Where the check keeps the plans its sizing made (engines/fea_plan_options.PLANS_FILE); "" without a session."""
    if not session_id:
        return ""
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.engines.fea_plan_options import PLANS_FILE
    return check_object_key(session_id, PLANS_FILE)


def confirmed_plan_choice(session_id: str) -> str:
    """PLAN-fea-22: the size choice confirmed on the stage (the stored confirmation's fea_plan): "quicker" or
    "full"; "" when nothing was picked (the run then takes the recommended mesh itself, and says so)."""
    import json

    if not session_id:
        return ""
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.contracts.object_storage import get_object_store

    try:
        record = json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, "confirmed.json")))
    except Exception:  # noqa: BLE001 - unknown is the full-rules mesh, never a refusal
        return ""
    v = str((record or {}).get("fea_plan") or "").strip().lower() if isinstance(record, dict) else ""
    return v if v in (PLAN_FULL, PLAN_QUICKER) else ""


#: NOTE-20: what is said when the product holds no planned size before the run, by why (one sentence each: what is
#: not known yet, and when it will be)
SIZES_AT_RUN = ("The overall element size is worked out from the measured part when the mesh is built, so I'll have "
                "it, and the element count, once the run starts.")
SIZES_BEING_PLANNED = ("The check is still sizing the mesh, so the overall element size and the element count will "
                       "be on the stage in a moment.")
#: NOTE-57: the check sized the model all solid; with some parts shells its numbers are not this model's
SIZES_FOR_THE_MIX = ("The check's element count was for every part as a solid; with some parts as shells, the count "
                     "for the parts as you set them is worked out now and shows on the plan card.")
#: the zone kinds of the FEA plan (engines/fea_plan.zones) in the words the answer names them by
_ZONE_WORDS = {"wall": "the thin walls", "wall_spot": "thin spots in a wall", "taper": "the walls that thin towards an edge",
               "corner": "the sharp inside corners",
               "round": "the rounded edges", "relief": "the raised or sunk detail", "fillet": "the fillets",
               "hole": "the holes", "notch": "the notches", "groove": "the grooves", "area": "an area you named"}


def _g(v: float) -> float:
    return float(f"{float(v):.3g}")


def _kept_plans(session_id: str) -> dict:
    """The plans the check's sizing kept for the run (PLAN-fea-22, engines/fea_plan_options.PLANS_FILE), or {}."""
    import json

    from meshpipeline.contracts.object_storage import get_object_store
    try:
        got = json.loads(get_object_store().get_bytes(object_key=plans_object_key(session_id)))
    except Exception:  # noqa: BLE001 - none kept: the sizes are said as not known yet
        return {}
    return got if isinstance(got, dict) else {}


def planned_sizes(session_id: str, facts: dict | None = None) -> dict:
    """NOTE-20: THE NUMBERS THE PRODUCT ALREADY HOLDS about the mesh before it runs, for the plan step's answer to a
    question about it: from the check's own sizing (PLAN-fea-22, made before the user's requirements) the plan's base
    size (`coarsest_mm`), an assembly's part sizes (`parts_mm`, PLAN-fea-17), the finest zone and what it is
    (`finest_mm`, `finest_where`), the element estimate and the time in the stage's own words (`elements`, `time`),
    the estimate as a number and the plan's element order (`planned`, `element_order`: the plan card's, NOTE-xx);
    `step`: the one step "finer" / "coarser" with no number takes (PLAN-fea-36). Nothing estimated here. When none is
    held, `known` is False and `why` says in one sentence what is not known yet and when it will be. Never raises."""
    from meshpipeline.engines.fea_part_sizes import SCALES
    out: dict = {"known": False, "step": {"finer": SCALES["refine"], "coarser": SCALES["coarsen"]},
                 "why": SIZES_AT_RUN}
    try:
        if facts is None:
            # read as every reader reads the check (TIME-11): a sizing that will never end is not "still sizing"
            from meshpipeline.application import geometry_progress as gp
            from meshpipeline.application.geometry_check import naming_requested, read_check, time_boxed
            stored = time_boxed(read_check(session_id), naming_requested(session_id),
                                progress=gp.read_progress(session_id) or {})
            facts = (stored or {}).get("facts") or {}
        got = (facts or {}).get(PLAN_FACT_KEY)
        if not isinstance(got, dict) or not got.get("sized"):
            if isinstance(got, dict) and got.get("sizing"):
                out["why"] = SIZES_BEING_PLANNED
            return out
        from meshpipeline.application.plan_cost import mix_of
        if mix_of(session_id) is not None:
            # NOTE-57: the stage sized every body as a solid (panels.step: "at least 8.3 million elements, about 65
            # minutes, down to about 1 mm at the thin walls") - never said for a model of shells and a solid; its
            # count is the reading's cost (application/plan_cost.mix_side)
            out["why"] = SIZES_FOR_THE_MIX
            return out
        pick = confirmed_plan_choice(session_id) or str(got.get("recommended") or PLAN_FULL)
        chosen, full = got.get(pick), got.get("full")
        row: dict = chosen if isinstance(chosen, dict) else full if isinstance(full, dict) else {}
        plan = _kept_plans(session_id).get(pick if isinstance(got.get(pick), dict) else PLAN_FULL)
        plan = plan if isinstance(plan, dict) else {}
        n = int(row.get("elements") or 0)
        if n:
            out["elements"] = _elements_words(n, bool(row.get("at_least")))
            out["planned"] = n                 # NOTE-xx: the number itself, for the plan card (intake_brief.mesh_plan_of)
        order = (plan.get("element") or {}).get("order") if isinstance(plan.get("element"), dict) else None
        if order:
            out["element_order"] = int(order)
        t = _time_words(row.get("minutes"), row.get("usual_minutes"))
        if t:
            out["time"] = t
        if plan.get("base_size_m"):
            out["coarsest_mm"] = _g(float(plan["base_size_m"]) * 1e3)
        zones = [z for z in plan.get("zones") or [] if isinstance(z, dict) and z.get("size_m")]
        parts = sorted(_g(float(z["size_m"]) * 1e3) for z in zones if z.get("kind") == "part")
        if len(parts) > 1:
            out["parts_mm"] = [parts[0], parts[-1]]
        fine = min((z for z in zones if z.get("kind") != "part"), key=lambda z: float(z["size_m"]), default=None)
        if fine is not None:
            out["finest_mm"] = _g(float(fine["size_m"]) * 1e3)
            out["finest_where"] = _ZONE_WORDS.get(str(fine.get("kind") or ""), f"the {fine.get('kind')}s")
        if any(k in out for k in ("elements", "coarsest_mm")):
            out.update(known=True, before_requirements=True)
            out.pop("why", None)
    except Exception:  # noqa: BLE001 - not known: said as not known yet, never a made-up number
        return {"known": False, "step": out["step"], "why": SIZES_AT_RUN}
    return out


def assembly_view(facts: dict | None) -> dict | None:
    """An assembly as the stage shows it: its parts (Part_k and the CAD's name), the interfaces the
    measurement found - where parts touch (contact candidates) and where they pass into each other
    (interference) - each with a place to mark, and the one question, bonded the default. None for
    a single part. A file of several bodies not measured yet still gets the question, with no
    interfaces to show."""
    from meshpipeline.cad.fea_assembly import FACT_KEY as ASM_KEY
    from meshpipeline.cad.fea_measure import FACT_KEY

    n = body_count(facts)
    measured = (facts or {}).get(FACT_KEY)
    rec = measured.get(ASM_KEY) if isinstance(measured, dict) else None
    if not isinstance(rec, dict) and not (n is not None and n > 1):
        return None
    rec = rec if isinstance(rec, dict) else {}
    parts = [{"id": p.get("id"), "name": p.get("name") or "", "faces": p.get("faces"),
              "centroid_mm": p.get("centroid_mm"), "box_mm": p.get("box_mm")} for p in rec.get("parts") or []]
    interfaces = [{"id": i.get("id"), "kind": i.get("kind"), "parts": list(i.get("parts") or []),
                   "at_mm": i.get("at_mm"), "area_mm2": i.get("area_mm2"), "overlap_share": i.get("overlap_share"),
                   "faces": i.get("faces") or {}} for i in rec.get("interfaces") or []]
    for i, src in zip(interfaces, rec.get("interfaces") or [], strict=False):
        if src.get("kind") == "gap" or src.get("line"):
            i.update(gap_mm=src.get("gap_mm"), gap_max_mm=src.get("gap_max_mm"), gap_limit_mm=src.get("gap_limit_mm"),
                     line=bool(src.get("line")))
    over = sum(1 for i in interfaces if i["kind"] == "overlap")
    gaps = [i for i in interfaces if i["kind"] == "gap" or i.get("line")]
    words = [f"{len(parts) or n} parts", *joint_phrases(interfaces)]
    label ={p["id"]: (p["name"] or p["id"]) for p in parts}
    raw_joins = rec.get("joins")
    joins: dict = raw_joins if isinstance(raw_joins, dict) else {}
    for i, src in zip(interfaces, rec.get("interfaces") or [], strict=False):
        if src.get("kind") == "gap" and src.get("reach_mm") is not None:
            i["reach_mm"] = src.get("reach_mm")
        if src.get("kind") == "overlap" and src.get("depth_mm") is not None:
            i["depth_mm"] = src.get("depth_mm")
    return {"parts": parts, "interfaces": interfaces, "free_parts": list(rec.get("free_parts") or []),
            # PLAN-fea-19/20: EVERY PAIR, each with its type to pick (its default under each answer of
            # the whole-assembly question and the small-gap switch) and, where parts pass into each
            # other, which part keeps the shared piece
            "pairs": pair_rows(rec), "pair_types": [{"key": t, "label": FP.TYPE_LABELS[t], "words": FP.TYPE_WORDS[t]}
                                                    for t in FP.TYPES],
            "pair_note": PAIR_NOTE if rec.get("interfaces") else "",
            "notes": list(rec.get("notes") or []), "summary": ", ".join(words),
            # NOT MEASURED YET is not "nothing touches": the stage says which
            "measured": bool(rec),
            # PLAN-fea-18: each small-gap joint in words, and the one switch for them (on by default)
            "gap_joins": [{"id": i["id"], "parts": i["parts"], "gap_mm": i.get("gap_mm"),
                           "words": gap_words(label.get(i["parts"][0], i["parts"][0]),
                                              label.get(i["parts"][1], i["parts"][1]), i.get("gap_mm"),
                                              line=bool(i.get("line")))}
                          for i in gaps],
            "gap_question": GAP_JOIN_QUESTION if gaps else "", "gap_default": DEFAULT_GAP_JOINS,
            "join_notes": list(joins.get("notes") or []),
            "question": CONNECTION_QUESTION, "options": [dict(o) for o in CONNECTION_OPTIONS],
            "default": DEFAULT_CONNECTION,
            "overlap_note": ("Where parts pass into each other, a bonded mesh makes them one piece of material "
                             "there, and the smaller part keeps its full shape (the larger gives way); with contact, "
                             "the solver starts with them overlapping." if over else "")}


#: What the stage says under the pair list.
PAIR_NOTE = ("Each pair follows the answer above unless you change it here. Off leaves the two parts unconnected "
             "in the mesh.")


def _volumes(rec: dict) -> dict[str, float]:
    # the volume itself where the record has it (a share rounds small parts to 0), else the share
    out: dict[str, float] = {}
    for p in rec.get("parts") or []:
        if isinstance(p, dict):
            v = p.get("volume_mm3")
            out[str(p.get("id"))] = float(v if v is not None else (p.get("volume_share") or 0.0))
    return out


def pair_rows(rec: dict | None) -> list[dict]:
    """Every pair of the assembly record as the stage lists it (PLAN-fea-19/20): its parts, what was
    measured (the gap, the facing area, how deep they pass into each other), its default type under
    each answer ("bonded|on" = Bonded with small gaps joined, ...), the reason, and for an overlap
    the part that keeps the shared piece and why."""
    rec = rec if isinstance(rec, dict) else {}
    itfs = [i for i in rec.get("interfaces") or [] if isinstance(i, dict)]
    vols = _volumes(rec)
    rule = FP.choose(itfs, connection=DEFAULT_CONNECTION, gap_joins=DEFAULT_GAP_JOINS, volume_of=vols)
    out = []
    for i, c in zip(itfs, rule, strict=False):
        defaults = {f"{conn}|{'on' if on else 'off'}": FP.default_type(c["kind"], conn, on, i.get("gap_mm"))[0]
                    for conn in ("bonded", "contact") for on in (True, False)}
        whys = {k: FP.default_type(c["kind"], k.split("|")[0], k.endswith("on"), i.get("gap_mm"))[1] for k in defaults}
        row = {"id": i.get("id"), "key": c["key"], "parts": c["parts"], "kind": c["kind"],
               "gap_mm": i.get("gap_mm"), "gap_max_mm": i.get("gap_max_mm"), "reach_mm": i.get("reach_mm"),
               "area_mm2": i.get("area_mm2"), "overlap_share": i.get("overlap_share"), "depth_mm": i.get("depth_mm"),
               "type": c["type"], "defaults": defaults, "why": whys}
        if c.get("keep"):
            row.update(keep=c["keep"], keep_why=c["keep_why"])
        out.append(row)
    return out


def pairs_answer(raw, asm: dict | None, *, connection: str, gap_joins: bool) -> dict[str, dict]:
    """What the stage sent for single pairs, checked against the assembly's pairs, and only where it
    differs from the rule under the confirmed answers: a pair left as the rule had it follows the rule
    when the run stages it."""
    rows = list((asm or {}).get("pairs") or [])
    if not rows or not raw:
        return {}
    rule = [{"key": r["key"], "kind": r["kind"], "parts": r["parts"],
             "type": r["defaults"].get(f"{connection}|{'on' if gap_joins else 'off'}", r["type"]),
             **({"keep": r["keep"]} if r.get("keep") else {})} for r in rows]
    return FP.changes_only(FP.clean_overrides(raw), rule)


def pairs_summary(changes: dict[str, dict], asm: dict | None) -> str:
    """The pairs the user set on the stage, in one plain sentence for the declaration ("" for none)."""
    if not changes:
        return ""
    label = {p["id"]: (f"{p['id']} ({p['name']})" if p.get("name") else p["id"]) for p in (asm or {}).get("parts") or []}
    said = []
    for key, c in list(changes.items())[:8]:
        a, b = key.split("|")
        bits = []
        if c.get("type"):
            bits.append(FP.TYPE_LABELS[c["type"]])
        if c.get("keep"):
            bits.append(f"{label.get(c['keep'], c['keep'])} keeps the overlap")
        if c.get("reach_mm"):
            bits.append(f"reach {c['reach_mm']:g} mm")
        said.append(f"{label.get(a, a)} and {label.get(b, b)}: {', '.join(bits)}")
    more = f" and {len(changes) - 8} more" if len(changes) > 8 else ""
    return "Set for single pairs: " + "; ".join(said) + more + "."


def confirmed_pairs(session_id: str) -> dict[str, dict]:
    """The single-pair choices confirmed on the stage (the stored confirmation's fea_pairs), checked;
    {} when nothing says - every pair then follows the rule."""
    import json

    if not session_id:
        return {}
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.contracts.object_storage import get_object_store

    try:
        record = json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, "confirmed.json")))
    except Exception:  # noqa: BLE001 - unknown is the rule, never a refusal
        return {}
    return FP.clean_overrides(record.get("fea_pairs") or {}) if isinstance(record, dict) else {}


def gap_words(a: str, b: str, gap_mm, *, line: bool = False) -> str:
    """One small-gap joint in plain words: "Bolt M8 sits 0.19 mm from Part_8 - joined across the gap"."""
    try:
        g = float(gap_mm)
        said = f"{g:.2g} mm" if g < 1 else f"{g:.3g} mm"
    except (TypeError, ValueError):
        said = "a small gap"
    if line:
        return f"{a} meets {b} only along a line or an edge{'' if said == '0 mm' else ', ' + said + ' apart'} - joined there"
    return f"{a} sits {said} from {b} - joined across the gap"


def gap_joins_answer(value) -> bool:
    """The small-gap switch the stage sent: on unless it was plainly switched off."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("false", "0", "no", "off")


def confirmed_gap_joins(session_id: str) -> bool:
    """Whether parts facing each other across a small gap are joined there (PLAN-fea-18), as confirmed
    on the stage (the stored confirmation's fea_gap_joins); on when nothing says."""
    import json

    if not session_id:
        return DEFAULT_GAP_JOINS
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.contracts.object_storage import get_object_store

    try:
        record = json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, "confirmed.json")))
    except Exception:  # noqa: BLE001 - unknown is the default, never a refusal
        return DEFAULT_GAP_JOINS
    if not isinstance(record, dict) or record.get("fea_gap_joins") is None:
        return DEFAULT_GAP_JOINS
    return gap_joins_answer(record.get("fea_gap_joins"))


#: What a flow check proposes that an FEA part has none of: its openings and how they were found,
#: which way the fluid goes, the far-field box, the ground, the point inside the flow - and the
#: scout's notes, which are its reading of the part as a flow ("the flow is proposed along +x",
#: "opening 6 is the inlet").
FLOW_ONLY_KEYS = ("openings", "openings_reason", "seed_point_m", "seed_point_mm", "flow", "flow_axis",
                  "flow_axis_confidence", "flow_axis_from", "flow_axis_guessed", "flow_question",
                  "grounded", "reference_length_mm", "extents", "inside", "notes")


def without_flow_openings(proposal: dict) -> dict:
    """The check's proposal as an FEA stage serves it: the part, its size, unit and up axis - with
    no openings to confirm and no flow, far field or ground (FLOW_ONLY_KEYS). The card follows
    the analysis the user chose."""
    out = {k: v for k, v in (proposal or {}).items() if k not in FLOW_ONLY_KEYS}
    out["openings"] = []
    return out


def joint_counts(interfaces) -> dict[str, int]:
    """Where an assembly's parts meet, counted ONE way for every surface (the stage, the declaration
    the chat reads, the run's plan): each interface once - where parts touch, across a small gap
    (those that meet only along a line or an edge among them), where they pass into each other."""
    out = {"touching": 0, "gap": 0, "line": 0, "overlap": 0}
    for i in interfaces or ():
        if not isinstance(i, dict):
            continue
        if i.get("line"):
            out["gap"] += 1
            out["line"] += 1
        elif i.get("kind") in ("touching", "gap", "overlap"):
            out[str(i["kind"])] += 1
    return out


def joint_phrases(interfaces) -> list[str]:
    """joint_counts in the stage's words: "1 place where parts touch", "5 across a small gap"."""
    c = joint_counts(interfaces)
    words = []
    if c["touching"]:
        words.append(f"{c['touching']} place{'s' if c['touching'] != 1 else ''} where parts touch")
    if c["gap"]:
        words.append(f"{c['gap']} across a small gap"
                     + (f" ({c['line']} of them only along a line or an edge)" if c["line"] else ""))
    if c["overlap"]:
        words.append(f"{c['overlap']} where parts pass into each other")
    return words


def joints_words(interfaces) -> str:
    """Every joint of an assembly in one line: "6 joints: 1 place where parts touch, 5 across a
    small gap"; "" when the parts meet nowhere."""
    phrases = joint_phrases(interfaces)
    total = sum(v for k, v in joint_counts(interfaces).items() if k != "line")
    return f"{total} joint{'s' if total != 1 else ''}: {', '.join(phrases)}" if phrases else ""


def parts_words(asm: dict | None) -> str:
    """An assembly's parts in one plain line for the declaration: "3 parts: Part_1 (Valve body),
    Part_2 and Part_3"."""
    parts = list((asm or {}).get("parts") or [])
    if not parts:
        return ""
    named = [f"{p['id']} ({p['name']})" if p.get("name") else str(p.get("id")) for p in parts[:12]]
    more = f" and {len(parts) - 12} more" if len(parts) > 12 else ""
    if more or len(named) == 1:
        shown = ", ".join(named)
    else:
        shown = ", ".join(named[:-1]) + " and " + named[-1]
    return f"{len(parts)} parts: {shown}{more}"


def connection_answer(value: str | None) -> str:
    """The connection the stage sent, checked: bonded or contact ("" for anything else)."""
    v = str(value or "").strip().lower()
    return v if v in {o["key"] for o in CONNECTION_OPTIONS} else ""


def confirmed_connection(session_id: str) -> str:
    """How the parts of the session's FEA assembly are joined, as confirmed on the stage (the stored
    confirmation's fea_connection): "bonded" or "contact"; "" when nothing says (a single part, no
    confirmation, a store that cannot be read - the driver then bonds them, the default)."""
    import json

    if not session_id:
        return ""
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.contracts.object_storage import get_object_store

    try:
        record = json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, "confirmed.json")))
    except Exception:  # noqa: BLE001 - unknown, never a refusal
        return ""
    return connection_answer(record.get("fea_connection")) if isinstance(record, dict) else ""


#: The stage is sent EVERY hot spot the record holds (all of them, up to cad/fea_features.
#: MAX_HOT_SPOTS): a hot spot the stage leaves out looks the same as one never found (Areen's F1
#: car, 21 Oct: a rear-wing corner had no tag while its mirror twin had one). The stage draws a
#: long list as small marks and the panel groups it by type.
SHOWN_HOT_SPOTS = None
#: What the stage needs of a hot spot: what it is, how big, where, and whether it is capped.
_SHOWN_KEYS = ("id", "type", "shape", "radius_mm", "angle_deg", "length_mm", "depth_mm", "faces",
               "at_mm", "capped")
#: Hot-spot words, one and many, in the order they are said.
_NOUNS = {"hole": ("hole", "holes"), "fillet": ("fillet", "fillets"),
          "notch": ("notch or groove", "notches or grooves"),
          "sharp_corner": ("sharp inside corner", "sharp inside corners")}


def measure_view(facts: dict | None) -> dict | None:
    """The measurement as the stage shows it (V1: shown only, nothing to edit): the thinnest wall
    and where, and the hot spots the plan will refine. None before anything was measured."""
    from meshpipeline.cad.fea_measure import FACT_KEY

    rec = (facts or {}).get(FACT_KEY)
    if not isinstance(rec, dict):
        return None
    if not rec.get("measured"):
        return {"measured": False, "reason": str(rec.get("reason") or "the part was not measured")}
    spots = [{k: h[k] for k in _SHOWN_KEYS if k in h} for h in rec.get("hot_spots") or []]
    thick = dict(rec.get("thickness") or {})
    tap = thick.get("tapered") or {}
    if tap.get("min_mm") is not None and (thick.get("min_mm") is None or tap["min_mm"] < thick["min_mm"]):
        # THE PART'S THINNEST WALL, a blade's included (live run 2, 15 Dec: a propeller's panel said the hub's 3.17 mm
        # beside blade tips 0.12-0.27 mm thick): a face the taper rule leaves unread, by its median wall
        thick.update(min_mm=tap["min_mm"], face=tap.get("face"), at_mm=tap.get("at_mm"))
    counts = {str(k): int(v) for k, v in (rec.get("counts") or {}).items()}
    shown = spots if SHOWN_HOT_SPOTS is None else spots[:SHOWN_HOT_SPOTS]
    return {"measured": True, "basis": rec.get("basis"), "thickness_min_mm": thick.get("min_mm"),
            "thickness_face": thick.get("face"), "thickness_at_mm": thick.get("at_mm"),
            "hot_spots": shown, "counts": counts, "more": max(0, sum(counts.values()) - len(shown)),
            "summary": hot_spot_words(counts), "notes": list(rec.get("notes") or []),
            "contacts": int(rec.get("contact_count") or 0)}


def hot_spot_words(counts: dict[str, int]) -> str:
    """"1 hole, 2 fillets and 1 sharp inside corner", or "no hot spots"."""
    parts = [f"{counts[k]} {_NOUNS[k][0 if counts[k] == 1 else 1]}" for k in _NOUNS if counts.get(k)]
    if not parts:
        return "no hot spots"
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def in_unit(record: dict | None, scale_to_m: float | None) -> dict | None:
    """The measurement re-read in the unit the user confirmed: every length scales by the ratio of
    the confirmed unit to the one it was measured under (a file read as millimetres and confirmed
    as inches has every length 25.4 times longer). For FEA build step 4, which plans in the
    confirmed unit."""
    if not isinstance(record, dict):
        return record
    measured_under = float(record.get("scale_to_m") or 0.0)
    if not scale_to_m or measured_under <= 0:
        return dict(record)
    k = float(scale_to_m) / measured_under
    if abs(k - 1.0) <= 1e-12:
        return dict(record)
    from meshpipeline.application.geometry_check import rescaled_lengths

    out = rescaled_lengths(record, k)
    out["scale_to_m"] = float(scale_to_m)
    return out


__all__ = ["TRY_ANYWAY", "declared_clean", "has_solid", "warnings", "FOLD_BACK", "fold_back_message", "SELF_OVERLAP", "WAY_OUT_REPAIR", "WAY_OUT_REPAIR_PART", "self_overlap_message", "CONNECTION_OPTIONS", "CONNECTION_QUESTION", "DEFAULT_CONNECTION", "NOT_SOLID", "NOT_SOLID_REASONS",
           "QUESTION", "SHOWN_HOT_SPOTS", "GAP_JOIN_QUESTION", "DEFAULT_GAP_JOINS", "gap_words",
           "PAIR_NOTE", "confirmed_pairs", "pair_rows", "pairs_answer", "pairs_summary", "joint_counts", "joint_phrases", "joints_words", "FLOW_ONLY_KEYS", "without_flow_openings",
           "gap_joins_answer", "confirmed_gap_joins", "STAGE_FEA", "STAGE_FLOW", "STAGE_THERMAL", "WAY_OUT_SOLID", "assembly_view",
           "SIZING_OUT_OF_TIME", "SIZING_WORKER_GONE", "blocker", "body_count", "sewn_body_count", "clean_details", "clean_line", "clean_words", "confirmed_connection", "connection_answer", "fea_view",
           "hot_spot_words", "in_unit", "measure_view", "not_solid_message", "parts_words", "stage_route"]
