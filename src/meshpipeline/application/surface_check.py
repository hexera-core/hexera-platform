# Responsibility: THE FEA STAGE FOR A FILE THAT IS A SURFACE, NOT A SOLID (SURF-1, SURF-4, SURF-6). Reads the
# surface reading the FEA measurement kept (cad/surface_model, measured once with the part), says whether the file is
# a surface part, reads the wall thickness from the user's own words, and gives the stage its one line: "This file
# is a surface, not a solid. It is meshed as a shell, 1.2 mm thick." - in the stage's existing shell fold, with no
# control of its own. Settles the thickness at Proceed so the run uses what the stage said.
# Boundaries: pure over the stored check's facts and the conversation, but for the one read of the stored
# confirmation. It measures nothing itself (measure() is the geometry check's call into cad/surface_model), never
# asks a question and never refuses: a surface with no thickness given proceeds, and its line says how to set one.
# A file with a solid, or whose faces close, has no reading here and is untouched.
# Collaborates with: cad/surface_model.py (the reading), contracts/shell_thickness.py (the words), application/
# fea_check.py (the stage's blocker and clean line), application/shell_check.py (the fold's shape, settle),
# api/v1/geometry.py (serves and settles it), application/pipeline_run.py (reads the settled thickness into the
# run), engines/surface_run.py (the run and the line's words).
from __future__ import annotations

import json
import logging

from meshpipeline.application import purpose_map as pm
from meshpipeline.contracts import shell_thickness as st

logger = logging.getLogger(__name__)

#: where the reading is kept: inside the FEA measurement's record (so a reused measurement carries it)
KEY = "surface_model"
SURFACE, GAP = "surface", "gap"
#: the stage's check line for a surface (the clean check judges solids: an open edge is a surface's own)
CLEAN_SHORT = "A surface, not a solid"
UNMET_SHORT = "A surface · {n} edge{s} do not meet"
UNMET_WORDS = ("{n} edge{s} lie{v} along a neighbouring face without meeting it (within {tol} mm): the shell mesh has "
               "a gap there.")
#: ... and what the confirmation's declaration says of it, in place of the clean check's "not closed"
DECLARED_CLEAN = "The file is a surface: its open edges are the sheet's own, not a fault."
#: the clean check's reasons that only restate "this is a surface"
SURFACE_REASONS = frozenset({"open_shell", "open_boundary", "flat", "zero_volume"})
#: a file whose faces nearly close: said, with the two ways on
GAP_WORDS = ("This file has no solid, and its faces nearly close into one but leave small gaps, so it is read "
             "neither as a solid nor as a sheet.")
GAP_WAY_OUT = ("To go on, close the gaps in your CAD and upload it again. If it is a surface you want meshed as a "
               'shell, say so (for example "shell, 1.2 mm thick").')
#: SURF-18: A CAD FILE WITH NO SOLID BEFORE ITS SURFACE READING IS MADE (the reading comes with the FEA measurement,
#: minutes after the scout): the stage waits, it does not say the file cannot be meshed...
READING_RULE = "SURF-18"
PENDING_KIND = "surface_reading"
PENDING_WORDS = ("This file has no closed solid, so it is being read as a surface to mesh as a shell. This can take "
                 "a few minutes; Proceed opens when it is done.")
PENDING_SHORT = "No closed solid - reading it as a surface"
PENDING_LABEL = "No closed solid: it is being read as a surface, to mesh as a shell."
PENDING_MEASURING = "This can take a few minutes."
#: ... and when the measurement ended with no reading, what stopped it and the way on
UNREAD_KIND = "surface_unread"
UNREAD_WORDS = "This file has no closed solid, and it could not be read as a surface to mesh as a shell: {why}."
UNREAD_WAY_OUT = ("To go on, upload it again to read it once more, or upload the part as one closed solid (a STEP from "
                  "your CAD). If you meant a fluid flowing around or through it (CFD), upload it again and say so.")
UNREAD_STOPPED = "the check stopped before the surface was read"
UNREAD_FACES = "its faces could not be read as one surface"
_BREP_FORMATS = ("step", "stp", "iges", "igs", "brep", "3dm")  # a Rhino model is read as CAD


def summarise(reading: dict | None) -> dict | None:
    """What the stage keeps of cad/surface_model's reading (small: no loops, no places); None for a file with a
    solid or no faces."""
    r = reading or {}
    if r.get("kind") not in (SURFACE, GAP, "closed"):
        return None
    sheets = list(r.get("sheets") or [])
    return {"kind": r["kind"], "why": str(r.get("why") or ""), "faces": r.get("faces"), "sheets": len(sheets),
            "open_share": r.get("open_share"), "sew_tolerance_mm": r.get("sew_tolerance_mm"),
            "free_edges": sum(int(s.get("free_edges") or 0) for s in sheets),
            "unmet_edges": sum(int(s.get("unmet_edges") or 0) for s in sheets),
            "size_mm": max([float(s.get("size_mm") or 0.0) for s in sheets] or [0.0])}


def measure(shape, *, mm_per_unit: float) -> dict | None:
    """The geometry check's call (with the FEA measurement, for a CAD file with no solid): the surface reading of
    the shape as read, summarised. Never raises: a reading that cannot be made is no reading."""
    try:
        from meshpipeline.cad import surface_model as sm

        got = summarise(sm.read(shape, mm_per_unit=mm_per_unit)[0])
    except Exception as exc:  # noqa: BLE001 - no reading: the stage is the one from before surfaces
        logger.warning("surface check: the file could not be read as a surface (%s: %s)", type(exc).__name__,
                       str(exc)[:200])
        return None
    if got is not None and got.get("kind") in (SURFACE, GAP):
        # SURF-20: both sides of a sheet - found here so the stage says so before the run (no mid-faces made yet)
        from meshpipeline.cad import two_skins as ts

        skins = ts.read(shape, mm_per_unit=mm_per_unit, mids=False)
        if skins is not None:
            s = skins.summary()
            got["two_skins"] = {k: s[k] for k in ("thickness_mm", "thickness_lo_mm", "thickness_hi_mm", "pairs",
                                                  "paired_share", "left_area_mm2")}
    return got


def reading_of(facts: dict | None) -> dict | None:
    from meshpipeline.cad.fea_measure import FACT_KEY

    rec = (facts or {}).get(FACT_KEY)
    got = rec.get(KEY) if isinstance(rec, dict) else None
    return got if isinstance(got, dict) else None


def cad_without_solid(facts: dict | None) -> bool:
    """A B-rep file (STEP, IGES, BREP) in which the scout found no solid: the files the surface reading is made for."""
    f = facts or {}
    v = f.get("validity") or {}
    solids = f.get("solids")
    return (str(f.get("source_format") or "").lower() in _BREP_FORMATS and v.get("kind") != "triangles"
            and isinstance(solids, (int, float)) and not isinstance(solids, bool) and int(solids) == 0)


def reading_pending(facts: dict | None, *, live: bool = True) -> bool:
    """SURF-18: a CAD file with no solid whose FEA measurement (and with it the surface reading) is still to come:
    no measurement record yet, and the check still running (`live`: its status pending or scouted). A file whose
    faces the clean check found closed is a solid (MESH-1) and waits for nothing."""
    from meshpipeline.application.fea_check import has_solid
    from meshpipeline.cad.fea_measure import FACT_KEY

    return (live and cad_without_solid(facts) and not has_solid(facts)
            and not isinstance((facts or {}).get(FACT_KEY), dict))


def unread_why(facts: dict | None, *, live: bool = True) -> str:
    """SURF-18: why a CAD file with no solid has no surface reading once its measurement is over, in plain words; ""
    when it has one, is still to get one, or is no such file."""
    from meshpipeline.cad.fea_measure import FACT_KEY

    if not cad_without_solid(facts) or reading_of(facts) is not None or reading_pending(facts, live=live):
        return ""
    rec = (facts or {}).get(FACT_KEY)
    if not isinstance(rec, dict):
        return UNREAD_STOPPED
    if not rec.get("measured"):
        return str(rec.get("reason") or "").strip().rstrip(".") or UNREAD_STOPPED
    return UNREAD_FACES


def _user_texts(messages) -> list[str]:
    return [str(m.get("content") or "") for m in messages or []
            if isinstance(m, dict) and m.get("role") == "user"]


def thickness_of(messages) -> st.ThicknessReading:
    """SURF-4: the wall thickness the user's own messages give (the latest word stands)."""
    return st.read(_user_texts(messages))


def said_shell(facts: dict | None, messages=None) -> bool:
    """Whether the user's words asked for a shell: shell words (SHSTAGE-1), or a wall thickness."""
    from meshpipeline.application import shell_check

    return shell_check.wants_shell(facts, messages) or thickness_of(messages).given


def is_surface(facts: dict | None, messages=None) -> bool:
    """SURF-1 on the stage: the file is a surface part - by its shape, or (a file whose faces nearly close) because
    the user's words asked for a shell."""
    r = reading_of(facts)
    if r is None:
        return False
    return r.get("kind") == SURFACE or (r.get("kind") == GAP and said_shell(facts, messages))


def is_gap(facts: dict | None, messages=None) -> bool:
    r = reading_of(facts)
    return r is not None and r.get("kind") == GAP and not said_shell(facts, messages)


def view(facts: dict | None, messages=None, *, live: bool = True) -> dict | None:
    """SURF-6: the stage's shell fold for a surface file (the shape application/shell_check.shell_view gives, so the
    stage draws it with what it has): its ONE line, and the thickness read from the user's words. SURF-18: while the
    reading of a CAD file with no solid is still to come, the fold says it is being read (state "measuring"), so it
    never says "you can proceed now" beside a Proceed that waits. None for any other file."""
    pending = reading_pending(facts, live=live)
    if not pending and not is_surface(facts, messages):
        return None
    from meshpipeline.engines.surface_run import NO_THICKNESS_YET, line

    r = reading_of(facts) or {}
    got = thickness_of(messages)
    two = r.get("two_skins") if isinstance(r.get("two_skins"), dict) else None
    if pending:
        said = PENDING_LABEL
    elif two:
        # SURF-20: both sides of a sheet - its mid-surface is meshed at the measured thickness (or the user's)
        from meshpipeline.engines.surface_run import skins_line

        said = skins_line({"two_skins": {**two, "user_mm": got.mm if got.given else None}})
    else:
        said = line(got.mm)
    return {"question": "Mesh as", "state": "measuring" if pending else "ready", "said": pm.MESH_SHELL,
            "said_words": "", "mesh_as": pm.MESH_SHELL, "label": said,
            "reason": "" if got.given or pending or two else NO_THICKNESS_YET,
            "measuring_words": PENDING_MEASURING if pending else "",
            "surface": True, "by": "surface file", "settle_why": said,
            "thickness_mm": got.mm, "thickness_quote": got.quote, "sheets": r.get("sheets"),
            "bodies": [], "not_shelled": [], "open_edges": 0, "open_at_mm": [], "overlay": False}


def clean_view(facts: dict | None) -> dict | None:
    """What the stage's check row says of a surface: a surface's open edges are its own, so the clean check's
    "not closed" is not said as a fault; anything else it found still is, and so are edges that do not meet."""
    r = reading_of(facts)
    if r is None:
        return None
    v = (facts or {}).get("validity") or {}
    other = [str(x.get("message") or x.get("code")) for x in v.get("reasons") or []
             if isinstance(x, dict) and str(x.get("severity") or "error") == "error"
             and str(x.get("code")) not in SURFACE_REASONS]
    n = int(r.get("unmet_edges") or 0)
    details = list(other)
    short = CLEAN_SHORT
    if n:
        one = n == 1
        short = UNMET_SHORT.format(n=n, s="" if one else "s").replace("edge do not", "edge does not")
        details.insert(0, UNMET_WORDS.format(n=n, s="" if one else "s", v="s" if one else "",
                                             tol=f"{float(r.get('sew_tolerance_mm') or 0.0):.2g}"))
    return {"clean": not details, "clean_short": short, "clean_details": details,
            "clean_summary": " ".join(details), "bodies_sewn": int(r.get("sheets") or 0)}


def confirmed_thickness(session_id: str) -> float | None:
    """The thickness settled on the stage at Proceed (the stored confirmation's fea_shell_thickness_mm), None when
    there is none - no confirmation, no thickness said, a store that cannot be read."""
    if not session_id:
        return None
    from meshpipeline.application.geometry_check import check_object_key
    from meshpipeline.contracts.object_storage import get_object_store

    try:
        record = json.loads(get_object_store().get_bytes(object_key=check_object_key(session_id, "confirmed.json")))
        t = float(record.get("fea_shell_thickness_mm") or 0.0) if isinstance(record, dict) else 0.0
    except Exception:  # noqa: BLE001 - unknown is "not given", never a refusal
        return None
    return t if st.MIN_MM <= t <= st.MAX_MM else None


#: SURF-20: WHAT THE CHAT IS TOLD OF A FILE WITH NO CLOSED SOLID (dev, 11 Dec, sample_hard_top.3dm: "FEA on this" was
#: answered "Okay, an FEA mesh" while the part panel said "No closed solid - reading it as a surface"; asked "why is
#: this saying it's doing shell when I said FEA"). Facts for the model's own words, never a sentence to say
CHAT_RULE = "SURF-20"
CHAT_MEANS = ("the file holds surfaces only - no closed solid - so there is no volume to fill with solid elements: its "
              "FEA mesh can only be a shell mesh, 2-D plate elements on that surface (a shell mesh IS an FEA mesh, the "
              "usual one for thin sheet parts). A solid mesh needs the part as one closed solid")
_CHAT_READING = {SURFACE: "read as a surface: it is meshed as a shell",
                 GAP: "its faces nearly close into one but leave small gaps, so it is read neither as a solid nor as "
                      "a sheet until the gaps are closed or a shell is asked for",
                 "closed": "its faces close into one: it is meshed as a solid"}


def chat_fact(facts: dict | None, messages=None, *, live: bool = True) -> dict | None:
    """SURF-20: the part check's own reading of a B-rep file with no closed solid (`cad_without_solid`: the field the
    part panel's "No closed solid" line is built from), as facts for the chat - what the file holds, what that means
    for an FEA mesh, where the surface reading stands and the shell thickness said. None for every other file. Pure,
    but for nothing."""
    try:
        if not cad_without_solid(facts):
            return None
        r = reading_of(facts)
        kind = str((r or {}).get("kind") or "")
        from meshpipeline.application.fea_check import has_solid
        if kind == "closed" or (kind != SURFACE and has_solid(facts)):
            # faces that close are a solid's mesh: nothing to tell - by the surface reading, or, before it is made (no
            # analysis chosen yet), by the clean check the FEA stage itself goes by (dev, 18 Dec: one IGES was told
            # "not one closed solid, re-export a STEP" before a route and planned as a solid mesh after it)
            return None
        out: dict = {"rule": CHAT_RULE, "no_closed_solid": True, "what_that_means": CHAT_MEANS}
        if kind in _CHAT_READING:
            out["surface_reading"] = _CHAT_READING[kind]
            if kind == SURFACE or (kind == GAP and said_shell(facts, messages)):
                out["meshed_as"] = "shell"
        elif reading_pending(facts, live=live):
            out["surface_reading"] = "still being read as a surface, to mesh as a shell (it takes a few minutes)"
            out["meshed_as"] = "shell"
        else:
            why = unread_why(facts, live=live)
            if why:
                out["surface_reading"] = f"it could not be read as a surface: {why}"
        t = thickness_of(messages) if messages else None
        mm = getattr(t, "mm", None) if t is not None else None
        out["shell_thickness"] = (f"{mm:g} mm, as they said" if isinstance(mm, (int, float)) and mm > 0 else
                                  "not given yet - a shell needs one, which they can say in words")
        return out
    except Exception:  # noqa: BLE001 - no fact: the chat goes on without it
        logger.info("surface check: no chat fact (%s)", CHAT_RULE)
        return None


#: where a file goes on as a solid FEA mesh, in the chat's facts
AS_SOLID = "solid"


def routes_for_chat(facts: dict | None, messages=None, *, live: bool = True) -> dict:
    """WHAT EACH ANALYSIS WILL REALLY DO WITH THIS FILE, for a reply before one is chosen (dev, 18 Dec, session
    f6682737): read from the functions the FEA stage itself goes by (fea_check.blocker, clean_line), so the chat can
    never turn away a file the stage then takes. {} before the part is measured. Never raises."""
    try:
        from meshpipeline.application import fea_check

        f = facts or {}
        if not f.get("source_format") and not f.get("validity"):
            return {}
        stop, kind, way_out = fea_check.blocker(f, messages, live=live)
        if is_surface(f, messages) or kind == PENDING_KIND:
            fea = {"goes_ahead": True, "meshed_as": "shell", "how": "the file is a surface: FEA meshes it as a shell"}
        elif stop:
            fea = {"goes_ahead": False, "why": stop, "way_on": way_out}
        else:
            clean = (f.get("validity") or {}).get("clean")
            loose = cad_without_solid(f)
            fea = {"goes_ahead": True, "meshed_as": AS_SOLID,
                   "how": ("the file is loose faces, which are sewn into a solid first; then the solid is meshed"
                           if loose else "the solid is meshed as it is"),
                   "the_part_panel_will_say": fea_check.clean_line(f, clean if isinstance(clean, bool) else None, "")}
        from meshpipeline.application.geometry_confirmation import flow_question

        # (the stage's own question about flow through a part on which fewer than two openings are found or marked)
        asks = flow_question(f.get("inside"), (), f.get("surface"))
        return {"FEA": fea,
                "CFD, flow around the part": {"goes_ahead": True, "how": "the flow mesh is made from the file's surface"},
                "CFD, flow through the part": (
                    {"goes_ahead": False, "why": asks, "unless": "an inlet and an outlet are marked on the part"} if asks
                    else {"goes_ahead": True, "how": "the flow mesh is made from the file's surface, between its openings"}),
                "say": ("where goes_ahead is true the file is taken as it is: never say it cannot be meshed that way, and "
                        "never ask for a repair, a re-export or another file for it")}
    except Exception:  # noqa: BLE001 - no fact: the chat goes on without it
        logger.info("surface check: what each route does was not read", exc_info=True)
        return {}


__all__ = ["AS_SOLID", "routes_for_chat", "CLEAN_SHORT", "DECLARED_CLEAN", "GAP", "GAP_WAY_OUT", "GAP_WORDS", "KEY", "PENDING_KIND", "PENDING_SHORT",
           "PENDING_WORDS", "READING_RULE", "CHAT_MEANS", "CHAT_RULE", "chat_fact", "SURFACE", "UNREAD_KIND", "UNREAD_WAY_OUT", "UNREAD_WORDS",
           "cad_without_solid", "clean_view", "confirmed_thickness", "is_gap", "is_surface", "measure", "reading_of",
           "reading_pending", "said_shell", "summarise", "thickness_of", "unread_why", "view"]
