# Responsibility: THE SHELL MESH OF A SURFACE FILE (SURF-3..6): a CAD file that is a surface, not a solid
# (cad/surface_model reads and sews it), meshed as a shell ON the surface as given - the record and surface the
# mid-surface extractor would write are built from the file itself, and from there everything is the shell path's own:
# the sizes (engines/shell_plan), the mesher and its clean-up (engines/gmsh/shell_adapter), the solver files
# (engines/shell_writers), the viewer mesh and the run's record (engines/shell_run's shell_run.json), the delivery
# (engines/shell_delivery). The wall thickness is the user's (contracts/shell_thickness); with none given the mesh is
# still delivered, sized as for a thin sheet, with the thickness plainly not set in every file. The surface is
# cleaned by rule before it is meshed (SURF-8..10, cad/surface_clean: small gaps stitched, a face written twice left
# out, pinholes filled) and the result says what was done; a stitch tolerance or a hole size in the user's notes
# (contracts/surface_stitch) is honoured. The user's element count (SHMESH-23) and the mesh requirements read from
# their notes (NOTE-7..9, engines/mesh_requirements when that reader is in the build) reach the shell mesher here
# exactly as they reach it for a mid-surface shell.
# Boundaries: deterministic, no model call, no store. Run in a process of its own (main()): OpenCASCADE and gmsh can
# crash, and a crash must cost the run a plain reason, never a hang. Writes only into the workspace it is given. Never
# raises from run(). A file that is not a surface (a solid, faces that close, a closed skin with a gap) is left alone:
# its record says which, and the FEA driver carries on exactly as before.
# The notes' mesh requirements (NOTE-7) reach it too (SURF-7, engines/surface_requirements): their sizes, limits and
# element kind are the shell mesher's, a global size with no thickness sizes the sheet itself, and a thickness in them
# is used when the word table read none.
# Collaborates with: engines/fea_driver.py (calls surface_pass, cites it), cad/surface_model.py, engines/shell_run.py,
# engines/shell_delivery.py, contracts/shell_thickness.py, engines/surface_requirements.py.
from __future__ import annotations

import json
import logging
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)

#: the surface run's own record of what the file is (beside shell_run.json, which a made shell also writes)
READING = "surface_model.json"
GATE = "fea_surface"
#: SURF-5: WITH NO THICKNESS GIVEN, the sizes follow the shape as for a thin sheet: a wall of the sheet's size (the
#: square root of its area) over SIZING_DIVISIONS. Measured on the shell lab's 72 public thin-walled parts: the
#: thinnest wall over the largest sheet's size is 1/120 at the middle and 1/300 at the lower quarter - so three real
#: parts in four are at least this thick, and their own floor (half the wall) would be no finer. The wall is used
#: for the sizes only (the floor, what counts as a panel, the sliver clean-up): no thickness is written.
SIZING_DIVISIONS = 300.0
#: ... and when the mesh sized so leaves elements past Nastran's own limits (the sliver clean-up works in walls: a
#: thin wall cleans little), the sheet is sized again at each of these multiples of that wall, and the first mesh
#: inside the limits is kept - else the one with the fewest elements past them. Measured on the lab's parts of known
#: wall: 4 of 28 left 2 to 5 triangles past the limits at the thin wall.
SIZING_AGAIN = (2.0, 4.0)
#: SURF-4: a thickness past this share of its sheet's size is said (shell theory holds to about 1/10, SHELL-2);
#: the user's number still stands
THICK_SHARE = 0.1
#: the run's time limit, seconds (sewing is seconds; the shell mesh is bounded by its own deadline, SHMESH-21) - its
#: usual stop: SHMESH-21e moves it out to a shell mesh priced longer, up to RUN_CAP_S
RUN_LIMIT_S = 1800
#: SHMESH-21e: the most the surface run is given (no solid to fall back to: up to 0.8 of what the attempt has left,
#: as the usual stop) - the Cloud Run job's wall less its margin (fea_driver.ceiling_for, 13,800 s)
RUN_CAP_S = 13_800


def run_limits(left_s: float | None) -> tuple[float, float]:
    """SURF-3 / SHMESH-21e: (the surface run's usual stop, its hard cap), seconds: RUN_LIMIT_S and RUN_CAP_S, each at
    most 0.8 of what the attempt has left (the usual stop at least 120 s, the cap never under it)."""
    limit, cap = float(RUN_LIMIT_S), float(RUN_CAP_S)
    if left_s is not None:
        limit = max(120.0, min(limit, 0.8 * left_s))
        cap = min(cap, 0.8 * left_s)
    return limit, max(limit, cap)
SURFACE_LINE = "This file is a surface, not a solid. It is meshed as a shell"
#: with no thickness given: what the stage says before the run, and what the result says after it
NO_THICKNESS_YET = ('No thickness given yet. Add it to your notes (for example "1.2 mm thick"), or set it later in '
                    "the solver file.")
NO_THICKNESS = ('No thickness was given, so none is set in the files: add it to your notes (for example "1.2 mm '
                'thick") and run again, or set it on the property line in the file.')


def _mm(v: float) -> str:
    from meshpipeline.contracts.shell_thickness import words

    return words(v)


def line(thickness_mm: float | None) -> str:
    """SURF-6: THE ONE LINE the user reads, on the stage and on the result."""
    return f"{SURFACE_LINE}, {_mm(thickness_mm)} thick." if thickness_mm else f"{SURFACE_LINE}."


def words(rec: dict) -> str:
    """What the surface run made, in plain words, for the decision record and the result."""
    s = rec.get("surface") or {}
    if not rec.get("made"):
        # SURF-8: with no mesh, what the clean-up did and what is still open are said too (the gaps, the widest, the
        # words that close them when a tolerance was tried and closed them) - before, only the reason was
        cleaned = s.get("cleaned") if isinstance(s.get("cleaned"), dict) else None
        told = (clean_words(cleaned) + gap_words(int(cleaned.get("open_places") or 0), cleaned)) if cleaned else []
        first = (f"{skins_line(s)[:-1]} - and the shell mesh could not be made" if s.get("two_skins") else
                 "This file is a surface, not a solid, so it can only be meshed as a shell - and the shell mesh could "
                 "not be made")
        return " ".join([f"{first}: {rec.get('why') or 'it could not be made'}.", *told])
    n, q, t = int(rec.get("elements") or 0), int(rec.get("quads") or 0), int(rec.get("trias") or 0)
    gone = ((rec.get("quality") or {}).get("face_watch") or {}).get("words")
    from meshpipeline.engines.shell_delivery import cover_short, cover_words

    short = cover_words(rec.get("coverage")) if cover_short(rec.get("coverage")) else ""
    said = [*([short] if short else []),      # MESH-1c: a shell short of the part, said first
            *([gone] if gone else []),      # SHMESH-74: faces left out are said first
            *(skins_words(s) if s.get("two_skins") else [line(s.get("thickness_mm"))]),
            f"{n:,} elements ({q:,} quads, {t:,} triangles). Files: Nastran .bdf, CalculiX and Abaqus .inp, Ansys .cdb."]
    if not s.get("thickness_mm"):
        said.append(NO_THICKNESS)
    sheets = int(s.get("sheets") or 1)
    if sheets > 1:
        said.append(f"The file's {sheets} separate sheets are {sheets} parts, each with its own property.")
    closing = rec.get("mesh_close") if isinstance(rec.get("mesh_close"), dict) else None
    said += clean_words(s.get("cleaned"), closing)
    if _told_by_place(s.get("cleaned"), closing):
        # SURF-12 / SURF-13: one sentence per place - what was done there, by how much, where - then what is open
        said += place_words(s.get("cleaned"), closing)
        edge_n = sum(1 for r in (closing or {}).get("places") or [] if r.get("not_gap"))
        if edge_n:
            said.append(f"{_count(edge_n, 'place')} where the mid-faces' edges do not meet "
                        f"{'lies' if edge_n == 1 else 'lie'} on the sheet's own edge (a hole or its outline) or "
                        f"{'is' if edge_n == 1 else 'are'} joined in the mesh: not {'a gap' if edge_n == 1 else 'gaps'}.")
        n_open = int(rec.get("open_edges") or 0)
        if n_open:
            said.append(f"The surfaces still do not meet at {_count(n_open, 'place')}: the shell has gaps there.")
    else:
        said += gap_words(int(rec.get("open_edges") or 0), s.get("cleaned"))
    if s.get("others_mm"):
        said.append("Your notes also name " + ", ".join(_mm(v) for v in s["others_mm"]) + ": one thickness is used for "
                    "the whole file; change a part's on its own property line.")
    if s.get("unread"):
        said.append(f"{str(s['unread'])[:1].upper()}{str(s['unread'])[1:]} was not read as a thickness: say it in mm.")
    if s.get("thick_for_mm"):
        said.append(f"At {_mm(s['thickness_mm'])} the sheet is thick for its size ({s['thick_for_mm']:.3g} mm): a "
                    "shell is less exact for it.")
    from meshpipeline.engines.shell_plan import count_words

    counted = count_words(rec.get("target"))
    if counted:
        said.append(counted)
    if rec.get("count_set_aside"):
        said.append(f"Your element count ({int(rec['count_set_aside']):,}) was not used: the global size you gave "
                    "decides the sizes.")
    return " ".join(said)


def _gap(mm: float) -> str:
    """A gap as it is said: "0.12 mm", "0.004 mm"."""
    return f"{float(mm):.2g} mm"


#: SURF-13: where the reach came from, as the words say it
REACH_WORDS = {"notes": "the gap your notes allow", "asked": "the element size you asked for",
               "run": "the element size of this mesh", "part": "1/100 of the part's size",
               "wall": "three quarters of the sheet's thickness"}
#: the most places told one by one (the rest are in the run's record)
MAX_TOLD = 12


def _told_by_place(cleaned: dict | None, closing: dict | None) -> bool:
    """Whether the places are told one by one (SURF-12/13: the clean-up ran and named its places, and the user did not
    ask for the surfaces to be kept as drawn - then only stitching ran, and it is told as before)."""
    c = cleaned or {}
    return "places" in c and c.get("stitch") != "off" and not (c.get("mend") or {}).get("off")


def _at(at) -> str:
    return "(" + ", ".join(f"{round(float(v), 1) + 0.0:g}" for v in list(at or [])[:3]) + ") mm"


def _between(faces: list) -> str:
    """ "Face_3 and Face_7", "Face_3 and its 3 neighbours" (a face lifted off all its neighbours)."""
    pairs = [list(f) for f in faces or [] if len(f) == 2]
    if not pairs:
        return "two faces"
    if len(pairs) == 1:
        return f"{pairs[0][0]} and {pairs[0][1]}"
    names = [n for f in pairs for n in f]
    common = max(sorted(set(names)), key=names.count)
    others = sorted({n for f in pairs for n in f if n != common})
    return f"{common} and its {len(others)} neighbours" if names.count(common) == len(pairs) else \
        " and ".join(sorted(set(names)))


def _names(names: list) -> str:
    """ "Face_3 and Face_7", "Face_3, Face_7 and Face_9"."""
    names = [str(n) for n in names]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def place_words(cleaned: dict | None, closing: dict | None) -> list[str]:
    """SURF-12 / SURF-13: ONE PLAIN SENTENCE PER PLACE: what was done there, by how much and where - a face extended,
    trimmed or its edge moved (the surfaces changed), the faces stitched, the gap closed in the mesh - or why it is
    left open. At most MAX_TOLD; the rest are counted and are in the run's record."""
    c = cleaned or {}
    m = c.get("mend") or {}
    out: list[str] = []
    for r in m.get("changes") or []:
        a, b = (list(r.get("faces") or []) + ["a face", "its neighbour"])[:2]
        by = _gap(float(r.get("moved_mm") or r.get("gap_mm") or 0.0))
        how = str(r.get("how") or "")
        if how.startswith("extended both"):
            did = f"{a} and {b} were both extended, by up to {by}, to meet each other"
        elif how.startswith("extended") and "strip" in how:
            did = f"{a} was extended {by} straight on past its edge to meet {b}"
        elif how.startswith("extended"):
            did = f"{a} was extended {by} along its own surface to meet {b}"
        elif how.startswith("trimmed"):
            did = f"{a} was trimmed back {by} to the edge of {b}"
        elif how.startswith("filled a hole"):
            out.append(f"At {_at(r.get('at_mm'))}, a hole up to {by} across between "
                       f"{_names(list(r.get('round') or []) or [a, b])} was filled with a new face.")
            continue
        elif how.startswith("filled"):
            out.append(f"At {_at(r.get('at_mm'))}, a strip up to {by} wide between {a} and {b} was filled with a new face.")
            continue
        else:
            did = f"the edge of {a} was moved {by} onto {b}"
        out.append(f"At {_at(r.get('at_mm'))}, {did}.")
    for p in c.get("stitched_places") or []:
        out.append(f"At {_at(p.get('at_mm'))}, the faces were stitched together across a {_gap(float(p.get('gap_mm') or 0.0))} gap.")
    reach = float((closing or {}).get("reach_mm") or 0.0)
    rows = (closing or {}).get("places")
    if rows is None:
        # nothing went to the mesh (no mesh made, or nothing left): the places still open, as the reading has them
        rows = [{"at_mm": p.get("at_mm"), "gap_mm": p.get("gap_mm"), "faces": p.get("faces"), "closed": False,
                 "why": ""} for p in c.get("places") or []]
    for r in rows:
        if r.get("not_gap"):
            continue                    # SURF-20b: the sheet's own edge, or joined in the mesh (told once, words)
        gap = _gap(float(r.get("gap_mm") or 0.0))
        where = f"At {_at(r.get('at_mm'))}, the {gap} gap between {_between(r.get('faces') or [])}"
        if r.get("closed"):
            n = int(r.get("joined") or 0) + int(r.get("put_in") or 0)
            out.append(f"{where} was closed in the mesh: {n} nodes joined across it, none moved more than "
                       f"{_gap(float(r.get('moved_mm') or 0.0))}.")
            continue
        why = str(r.get("why") or "")
        if why == "wider than the reach":
            why = (f"it is wider than {REACH_WORDS.get(str((closing or {}).get('reach_from')), 'the reach')} "
                   f"({_gap(reach)})")
        out.append(f"{where} is left open{': ' + why if why else ''}.")
    if len(out) > MAX_TOLD:
        extra = len(out) - (MAX_TOLD - 1)
        out = out[:MAX_TOLD - 1] + [f"{extra} more places are listed in the run's record."]
    return out


def clean_words(cleaned: dict | None, closing: dict | None = None) -> list[str]:
    """SURF-8..10: WHAT THE CLEAN-UP DID, one short sentence each, nothing when it did nothing. `closing`: what the
    mesh closed (SURF-13), counted with the rest."""
    c = cleaned or {}
    out = []
    by_place = _told_by_place(c, closing)
    if c.get("duplicates"):
        n = int(c["duplicates"])
        out.append(f"{_count(n, 'face was', 'faces were')} in the file twice: the second copy of {'it' if n == 1 else 'each'} is left out.")
    loose = c.get("loose") or {}
    if loose.get("faces"):
        # SURF-16: loose debris left out, never silently
        n, k = int(loose["faces"]), int(loose.get("sheets") or 1)
        size = ("the element size you asked for" if loose.get("element_from") == "asked"
                else "one element of this mesh")
        out.append(f"Left out {_count(n, 'loose face')} ({_count(k, 'stray piece')}, "
                   f"{'' if k == 1 else 'the largest '}{_gap(float(loose.get('widest_mm') or 0.0))} across, "
                   f"{float(loose.get('area_mm2') or 0.0):.2g} mm2 in all): smaller than {size} "
                   f"({_gap(float(loose.get('element_mm') or 0.0))}), they are stray bits of the export, not part "
                   "of the sheet.")
    in_mesh = int((closing or {}).get("closed") or 0)
    if c.get("closed_places") or in_mesh:
        # SURF-8: said in PLACES, the count the record and gap_words use: places before - closed = places after.
        # (Joins inside a place that stays open - part of its length - are not a place closed.)
        asked = (f", as your notes asked (up to {_gap(c['limit_mm'])})"
                 if c.get("limit_from") == "notes" and not c.get("fell_back") else "")
        widest = float(c.get("closed_places_widest_mm") or 0.0)
        k = int(c.get("closed_places") or 0) + in_mesh
        if by_place:
            out.append(f"Closed {_closed_of(k, int(c.get('places_before') or 0))} where the surfaces did not meet"
                       f"{asked}.")
        else:
            out.append(f"Closed {_closed_of(k, int(c.get('places_before') or 0))} where "
                       f"the surfaces did not meet{f', the widest {_gap(widest)}' if widest > 0 else ''}{asked}.")
    if c.get("pinholes"):
        asked = ", as your notes asked" if c.get("holes_from") == "notes" else ""
        k = int(c["pinholes"])
        what = _count(k, "hole") if c.get("holes_from") == "notes" else _count(k, "pinhole")
        out.append(f"Filled {what}, {'' if k == 1 else 'the largest '}{_gap(c.get('pinhole_widest_mm') or 0.0)} "
                   f"across{asked}.")
    m = c.get("mend") or {}
    if m.get("closed") and not by_place:
        how = [f"{int(m[k])} {w}" for k, w in (("moved", "moved onto a neighbour"),
                                                ("extended", "extended along their own surface"),
                                                ("trimmed", "trimmed back to a neighbour's edge")) if m.get(k)]
        out.append(f"To make the surfaces meet, {', '.join(how)} - by up to {_gap(m.get('widest_mm') or 0.0)}"
                   f" (each change is listed in the run's record).")
    if m.get("off"):
        out.append("No surface was changed, as your notes asked.")
    if m.get("stopped_s"):
        # SURF-17: the clock stopped the changes; the places not tried are stitched or closed in the mesh if they can be
        k = int(m.get("untried") or 0)
        out.append(f"Changing the surfaces to make them meet did not finish in {int(smd_limit_min())} minutes, so "
                   f"{_count(k, 'place was', 'places were')} not tried: they are stitched or closed in the mesh where "
                   "they can be. The mesh goes ahead.")
    if c.get("fell_back"):
        out.append(f"Stitching up to {_gap(c['limit_mm'])}, as your notes asked, would have left more open than the "
                   f"usual {_gap(c.get('rule_mm') or 0.0)}, so the usual result is kept.")
    if c.get("stitch") == "off":
        out.append("Nothing was stitched, as your notes asked.")
    return out


def smd_limit_min() -> float:
    """SURF-17: the clock on making the surfaces meet, in minutes."""
    from meshpipeline.cad.surface_mend import MEND_LIMIT_S

    return MEND_LIMIT_S / 60.0


def gap_words(n: int, cleaned: dict | None) -> list[str]:
    """SURF-2 / SURF-8: WHERE THE SURFACES DO NOT MEET, by the one count the record holds (cad/surface_model.
    open_places: n places in all, the same whatever tolerance was asked). Those within what was stitched are said
    with why they were left, and no tolerance is offered for them (a larger one would not close them either); those
    wider are said with a tolerance only when it was tried on this file and closed them."""
    if not n:
        return []
    c = cleaned or {}
    if "left_open" not in c:
        return [f"The surfaces do not meet at {_count(n, 'place')}: the shell has gaps there."]
    out = []
    left, wide = int(c.get("left_open") or 0), int(c.get("wider_gaps") or 0)
    if c.get("stitch") == "off" or c.get("applied_mm") is None:
        return [f"The surfaces do not meet at {_count(n, 'place')}: the shell has gaps there (the widest "
                f"{_gap(max(float(c.get('left_widest_mm') or 0.0), float(c.get('wider_widest_mm') or 0.0)))})."]
    applied = float(c["applied_mm"])
    out.append(f"The surfaces do not meet at {_count(n, 'place')}: the shell has gaps there.")
    # every sentence stands alone: it names what was stitched, and its counts add up to the n above
    if left:
        said = (f"At {_of(left, n)}, the gap is narrower than the {_gap(applied)} stitched here (the widest "
                f"{_gap(float(c.get('left_widest_mm') or 0.0))}) but stitching does not join "
                f"{'it' if left == 1 else 'them'}")
        said += f", because {c['refused']}." if c.get("refused") else ": an edge lies over its neighbour's face, or a corner is off its neighbour's corner."
        out.append(said)
    if wide:
        lo, hi = float(c.get("wider_narrowest_mm") or 0.0), float(c.get("wider_widest_mm") or 0.0)
        span = _gap(hi) if abs(hi - lo) <= 1e-9 * max(hi, 1.0) else f"{_gap(lo)[:-3]} to {_gap(hi)}"
        said = (f"At {_of(wide, n)}, the surfaces run side by side {span} apart, wider than the {_gap(applied)} "
                "stitched here.")
        if c.get("advice_mm"):
            said += f' If they should meet, add to your notes: "stitch gaps up to {float(c["advice_mm"]):g} mm".'
        else:
            said += f" Stitching does not close {'it' if wide == 1 else 'them'} cleanly, so {'it is' if wide == 1 else 'they are'} left as drawn."
        out.append(said)
    m = c.get("mend") or {}
    rows = [r for r in m.get("left_places") or [] if r.get("why")]
    if rows and n:
        # SURF-12: why the surfaces were not changed where they still do not meet (the commonest reason first)
        whys = [str(r["why"]) for r in rows]
        top = max(sorted(set(whys)), key=whys.count)
        k = min(whys.count(top), n)
        out.append(f"At {_of(k, n)}, the surfaces were not changed: {top}.")
    return out


def _closed_of(k: int, n: int) -> str:
    """ "the 1 place", "both places", "all 3 places", "2 of the 5 places"."""
    if n <= 1:
        return "the 1 place"
    if k >= n:
        return "both places" if n == 2 else f"all {n} places"
    return f"{k} of the {n} places"


def _count(k: int, noun: str, nouns: str | None = None) -> str:
    """ "1 place", "3 places" ("1 face was", "2 faces were" when the plural is given)."""
    return f"{k} {noun}" if k == 1 else f"{k} {nouns or noun + 's'}"


def _of(k: int, n: int) -> str:
    """ "that place", "both places", "all 3 places", "2 of these 4 places"."""
    if n == 1:
        return "that place"
    if k == n:
        return "both places" if n == 2 else f"all {n} places"
    return f"{k} of these {n} places"


def stitch_for(state):
    """SURF-8 / SURF-10: what the user's words say about the clean-up (contracts/surface_stitch): a stitch tolerance,
    "do not stitch", a hole size - the latest word standing, a note over the intake's summary."""
    from meshpipeline.contracts import shell_thickness as st
    from meshpipeline.contracts import surface_stitch as ss

    return ss.read(st.texts_of(state))


def requirements_in(workspace: Path | str) -> dict | None:
    """NOTE-7..9: the mesh requirements the FEA driver read from the user's notes and left in the workspace (a global
    size, edge lengths, quality limits, the element kind), for the shell mesher: the same reading engines/shell_run
    takes (SURF-7). None when nothing was asked."""
    from meshpipeline.engines import shell_run

    try:
        return shell_run.requirements_in(workspace)
    except Exception as exc:  # noqa: BLE001 - no requirements read is no requirements
        logger.warning("surface run: the notes' mesh requirements were not read (%s)", type(exc).__name__)
        return None


def _global_mm(requirements: dict | None) -> float | None:
    """SURF-12: the element size the user asked for everywhere (the notes' mesh requirements), in mm: a gap under one
    element is one the surfaces may be changed by."""
    try:
        v = ((requirements or {}).get("sizes") or {}).get("global_mm")
        return float(v) if v else None
    except (TypeError, ValueError):
        return None


def _close_in_mesh(mesh, applied, reading: dict, *, requirements: dict | None, sew_mm: float | None,
                   wall_mm: float | None):
    """SURF-13: the places the surfaces still do not meet at, closed in the shell mesh where the gap is narrower than
    the reach (the notes' "close gaps up to ...", else one element - the user's size, else the run's - never past
    1/100 of the part). Returns (the mesh, the record) - (mesh, None) when nothing was to be closed, or the user said
    not to close gaps ("do not stitch") or to keep the surfaces as drawn (then only stitching closes anything). Never
    raises: a failure leaves the mesh as made, every place told open."""
    from meshpipeline.cad import surface_mend as smd
    from meshpipeline.engines import surface_mesh_close as smc

    c = reading.get("cleaned") or {}
    places = [p for p in c.get("places") or [] if p.get("faces")]
    if not places or c.get("stitch") == "off" or (c.get("mend") or {}).get("off"):
        return mesh, None
    m = c.get("mend") or {}
    if m.get("reach_mm"):
        reach, reach_from = float(m["reach_mm"]), str(m.get("reach_from") or "part")
    else:
        size = _global_mm(requirements)
        size_from = "asked"
        if not size:
            size, size_from = smd.run_element_mm(reading.get("sheets") or [], wall_mm), "run"
        reach, reach_from = smd.reach_of(float(reading.get("diag_mm") or 0.0), limit_mm=sew_mm, element_mm=size,
                                         element_from=size_from)
    rows = [dict(p, gap_mm=max(float(p.get("gap_mm") or 0.0), float(p.get("apart_mm") or 0.0)),
                 drawn_gap_mm=p.get("gap_mm")) for p in places]
    try:
        got, record = smc.close(mesh, rows, reach_mm=reach, reach_from=reach_from)
    except Exception as exc:  # noqa: BLE001 - the mesh as made; every place is told open
        logger.warning("surface run: the gaps were not closed in the mesh (%s: %s)", type(exc).__name__, str(exc)[:200])
        return mesh, {"rule": smc.RULE, "error": type(exc).__name__, "closed": 0, "left": len(rows), "places": [],
                      "reach_mm": reach, "reach_from": reach_from}
    if record.get("closed") and isinstance(applied, dict):
        # the quality as delivered: measured again on the closed mesh (the steps' own counts kept)
        from meshpipeline.engines import shell_quality
        from meshpipeline.engines.shell_mesh import edge_census

        before: dict = applied["quality"] if isinstance(applied.get("quality"), dict) else {}
        q = shell_quality.measure(got)
        q["edges"] = {k: v for k, v in edge_census(got).items() if k != "free_edges"}
        applied["quality"] = {**before, **q}
    return got, record


def _absorb_flat(mesh, applied, out: Path):
    """SURF-13: engines/surface_mesh_close.absorb_flat on the delivered mesh, the quality measured again when any
    flat triangle was taken in. Never raises: (the mesh, how many)."""
    from meshpipeline.engines import shell_quality
    from meshpipeline.engines import surface_mesh_close as smc
    from meshpipeline.engines.shell_mesh import edge_census

    try:
        got, n = smc.absorb_flat(mesh)
    except Exception as exc:  # noqa: BLE001 - the mesh as made
        logger.warning("surface run: flat triangles were not taken in (%s: %s)", type(exc).__name__, str(exc)[:200])
        return mesh, 0
    if n and isinstance(applied, dict):
        before: dict = applied["quality"] if isinstance(applied.get("quality"), dict) else {}
        q = shell_quality.measure(got)
        q["edges"] = {k: v for k, v in edge_census(got).items() if k != "free_edges"}
        applied["quality"] = {**before, **q, "flat_absorbed": n}
        (out / "shell_plan.json").write_text(json.dumps(applied, indent=1, sort_keys=True, default=float))
    return got, n


def _after_close(out: Path, record: dict, applied: dict, closing: dict) -> None:
    """SURF-13: the record and the quality as the closed mesh has them (shell.json's notes and its connected check,
    shell_plan.json's quality)."""
    from meshpipeline.cad import midsurface as ms

    k, left = int(closing.get("closed") or 0), int(closing.get("left") or 0)
    record.setdefault("notes", []).append(
        f"{k} place(s) where the surfaces did not meet were closed in the mesh: the boundary nodes facing each other "
        f"across the gap joined, none moved farther than the gap (SURF-13).")
    if not left and not any(int(c.get("open_edges") or 0) > k for c in record.get("sewn") or []):
        record.setdefault("checks", {})["connected"] = True
    (out / ms.RECORD_FILE).write_text(json.dumps(record, indent=1, sort_keys=True))
    (out / "shell_plan.json").write_text(json.dumps(applied, indent=1, sort_keys=True, default=float))


def _mesh(out: Path, *, mm_per_unit: float, target: dict | None, requirements: dict | None):
    """The shell mesher on the record in `out`, with the user's count and (when given) their notes' requirements."""
    from meshpipeline.engines.gmsh import shell_adapter as sa

    # with no requirement the mesher is called exactly as before (no new keyword)
    more: dict = {"requirements": requirements} if requirements else {}
    return sa.mesh_run(out, mm_per_unit=mm_per_unit, target=target, **more)


def deck_notes(thickness_mm: float | None, *, two_skins: bool = False, measured: bool = False) -> list[str]:
    """The lines every solver file carries at its top about where the shell came from and its thickness.
    `two_skins` (SURF-20): the file was both sides of a sheet - the elements lie on its mid-surface; `measured`: the
    thickness is the distance between the two sides (else the user's)."""
    if two_skins and thickness_mm:
        return ["Made from a surface file that is both sides of a sheet: the elements lie on its mid-surface.",
                f"Wall thickness {_mm(thickness_mm)}, " + ("measured between the file's two sides." if measured
                                                           else "as the user gave it.")]
    out = ["Made from a surface file: the elements lie on the surface as given."]
    if thickness_mm:
        out.append(f"Wall thickness {_mm(thickness_mm)}, as the user gave it.")
    else:
        out += ["WALL THICKNESS NOT SET: the file is a surface and no thickness was given.",
                "Every shell property below carries 0: set the real thickness on each before solving."]
    return out


def _past(applied: dict) -> int:
    """How many elements of a mesh are folded or past Nastran's own limits (the plan as applied, shell_adapter)."""
    q = applied.get("quality") if isinstance(applied, dict) else None
    if not isinstance(q, dict):
        return 0
    return int(q.get("invalid") or 0) + sum(int(v) for v in (q.get("nastran_past") or {}).values())


def sizing_wall(size_mm: float) -> float:
    """SURF-5: the wall a sheet is sized with when no thickness was given (mm)."""
    return float(f"{float(size_mm) / SIZING_DIVISIONS:.6g}")


#: SURF-19 (rulebook 132): ONE ROUTE TAKES A FILE WITH NO SOLID. The solid route (MESH-1) and this route read "the faces
#: close" by one share (cad/surface_model.CLOSED_HOLD_SHARE), one sewing unit (MESH-1e) and one face test (MESH-1d);
#: should the two still disagree - the solid route made no solid and sent the file here, and here its faces close -
#: the part is not handed back: with a shell asked for, its faces are meshed as the part's skin, and the user is told
BETWEEN_ROUTES_RULE = "SURF-19"
BETWEEN_ROUTES_WHY = ("its faces close, but no solid could be made of them, and a shell was asked for: the faces are "
                      "meshed as the part's skin")


#: SURF-20 (cad/two_skins): A SURFACE FILE THAT IS BOTH SIDES OF A SHEET is meshed at its mid-surface, never as two
#: skins a thickness apart. The skins are sewn into a solid first (SURF-20a) and the solid route's mid-surface
#: extraction makes the shell (engines/shell_run, joins and holes and all); when they do not sew into a valid solid of
#: a sheet's volume, the mid-faces of the paired skins are meshed as a surface (SURF-20b: sewn, cleaned and closed
#: as any surface). The thickness is the measured distance between the two sides, unless the user gave one.
TWO_SKINS = True
TWO_SKINS_RULE = "SURF-20"
ROUTE_SOLID, ROUTE_MIDS = "sewn into a solid", "mid-faces of the pairs"
#: the solid file SURF-20a writes into the workspace (the shell run reads it)
SKINS_SOLID = "two_skins_solid.brep"
#: a user's thickness this close to the measured one is the same thickness (SURF-20a keeps the measured walls);
#: farther, the user's is used on the mid-faces (SURF-20b) and both are told
SAME_THICKNESS = 0.05
#: the measured thickness is said as one number when the pairs agree within this share, else as a range
THICKNESS_VARIES = 0.05
#: the faces left out named one by one up to this many
SKINS_NAMED = 6
#: SURF-20b: the mid-faces are never fused as a whole part at once (SURF-2's imprint, in the reading and as SURF-12's
#: last way to join a changed face): mid-faces of neighbouring pairs lap a hair at each bend, so the fuse always
#: changes the area past IMPRINT_AREA and is refused - on a stamped part 4 tries, 40 s each, none kept, of a 4 min
#: reading. A changed face is still joined to the faces concerned (surface_mend._imprint_some). False: as before
WHOLE_IMPRINT_MIDS = False
#: SURF-20b: THE SURFACES ARE MADE TO MEET ACROSS AT LEAST THIS SHARE OF THE WALL. Mid-faces of two plates meeting at a
#: corner or a rib's foot end where the other plate's skin starts: half a wall short of its mid-face, whatever the
#: part's size - and SURF-12's reach is 1/100 of the part (a 40 mm bracket of 3.3 mm plate: 0.4 mm, its 11 mid-faces
#: never joined, 68% of its mid-surface meshed). Holes stay open (hole_max_mm, the wall)
JUNCTION_REACH = 0.75


#: SURF-20b: THE MESHER'S FIRST STEP DONE ONCE. Before each whole mesh it makes, the shell mesher cuts every closed
#: face at its seam and re-makes every offset face as a B-spline, then fuses the surface back together
#: (shell_adapter.split_closed, SHMESH-11/11g/30) - the same input each time, the same surface out. A pair's mid-face
#: lies on an offset of its skin, so on SURF-20b nearly every face is re-made: on a stamped part 82 s a mesh, three
#: meshes (the first and SHMESH-76's two), 245 s of a 363 s shell mesh. Here it runs once, by the mesher's own
#: function, on the surface as written; the mesher then finds nothing to cut or re-make. When it fails the surface is
#: left as written (the mesher does it, or meshes whole, as before)
SPLIT_ONCE = True


def _faces_in(brep: Path) -> int:
    """SURF-25: the faces in a written surface (-1 unread)."""
    try:
        from OCP.BRep import BRep_Builder
        from OCP.BRepTools import BRepTools
        from OCP.TopoDS import TopoDS_Shape

        from meshpipeline.cad import midsurface as ms

        shp = TopoDS_Shape()
        BRepTools.Read_s(shp, str(brep), BRep_Builder())
        return len(ms._faces(shp))
    except Exception:  # noqa: BLE001 - said as unread
        return -1


def _split_once(out: Path, record: dict) -> None:
    """SPLIT_ONCE on the surface written in `out`: midsurface.brep replaced by the split one, shell.json written again
    with its owners as surface_faces (`record` itself is left as it was: written again with the surface as sewn, the
    two still agree)."""
    import tempfile

    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines.gmsh import shell_adapter as sa

    brep = out / ms.SURFACE_FILE
    try:
        with tempfile.TemporaryDirectory(prefix="surface_split_") as tmp:
            cut = Path(tmp) / "cut.brep"
            owners = sa.split_closed(brep, list(record["surface_faces"]), cut)
            if not cut.exists():
                return
            cut.replace(brep)
    except (ValueError, OSError) as exc:
        logger.info("surface run: the mid-surface was not split ahead of the mesher (%s)", exc)
        return
    (out / ms.RECORD_FILE).write_text(json.dumps({**record, "surface_faces": list(owners)}, indent=1, sort_keys=True))


#: SURF-20b: A PLACE ON THE SHEET'S OWN EDGE IS NO GAP. The reading finds the places where mid-faces' edges do not
#: meet; on a sheet given as two skins many of them are a hole's rim or the outline, where the mid-faces of the pairs
#: round it end a little apart (a stamped part: 10 of its 11 places, told "the shell has gaps there" while the mesh
#: had none). A place left open is told as the sheet's edge when it lies within SHEET_EDGE_NEAR walls of the skins'
#: edge faces (the thin faces between the two skins: the outline and the holes' walls), and as joined when the mesh
#: has no free edge within half its gap (and half a wall) of it; only the rest are told as gaps. False: all as gaps
SHEET_EDGES_TOLD = True
SHEET_EDGE_NEAR = 1.0


def _not_gaps(closing: dict | None, mesh, skin_faces: list, skins, *, mm_per_unit: float) -> int:
    """SHEET_EDGES_TOLD on the places SURF-13 left open (marked in place: "not_gap" "edge" | "joined"): how many."""
    import numpy as np
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape

    from meshpipeline.cad import midsurface as ms

    rows = [r for r in (closing or {}).get("places") or [] if not r.get("closed")]
    if not rows:
        return 0
    mm = float(mm_per_unit)
    t = float(skins.thickness_mm)
    edges = ms._compound([skin_faces[k] for k in skins.edges if k < len(skin_faces)]) if skins.edges else None
    a_, b_ = _free_mesh_edges(mesh)
    n = 0
    for r in rows:
        at = np.array([float(v) for v in r.get("at_mm") or []][:3])
        if len(at) != 3:
            continue
        gap = float(r.get("gap_mm") or 0.0)
        if edges is not None:
            d = BRepExtrema_DistShapeShape(ms._vertex(at / mm), edges)
            if d.IsDone() and float(d.Value()) * mm <= SHEET_EDGE_NEAR * t:
                r["not_gap"] = "edge"
                n += 1
                continue
        if len(a_):
            ab = b_ - a_
            s_ = np.clip(((at - a_) * ab).sum(1) / np.maximum((ab * ab).sum(1), 1e-30), 0.0, 1.0)
            if float(np.linalg.norm(a_ + ab * s_[:, None] - at, axis=1).min()) > max(0.5 * gap, 0.5 * t):
                r["not_gap"] = "joined"
                n += 1
    return n


def _free_mesh_edges(mesh) -> tuple:
    """The ends (mm) of the mesh's free edges: those of one element only."""
    from collections import Counter

    import numpy as np

    count: Counter = Counter()
    for e in mesh.elements():
        k = len(e)
        for i in range(k):
            a, b = int(e[i]), int(e[(i + 1) % k])
            count[(min(a, b), max(a, b))] += 1
    free = [e for e, c in count.items() if c == 1]
    if not free:
        return np.zeros((0, 3)), np.zeros((0, 3))
    ij = np.array(free)
    return mesh.xyz[ij[:, 0]], mesh.xyz[ij[:, 1]]


def _closes(shape) -> bool:
    """Do the file's faces close as the clean check sews them (cad/surface_model.sew: no free edge left)? Such a file
    is read as before (MESH-1, SURF-14, SURF-19), never as two skins."""
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.cad import surface_model as sm

    try:
        sewn = sm.sew(shape)
        return sewn is not None and not ms._free_edge_list(ms._compound(sewn.faces))
    except Exception:  # noqa: BLE001 - unread: read as two skins only if they are
        return False


def _two_skins(shape, *, mm_per_unit: float):
    """SURF-20: the file's faces read as two skins of a sheet (cad/two_skins, no mid-faces yet), None when not."""
    from meshpipeline.cad import two_skins as ts

    return ts.read(shape, mm_per_unit=mm_per_unit, mids=False)


def skins_record(skins, *, route: str, user_mm: float | None, solid=None) -> dict:
    """SURF-20: what the run's record keeps of the two skins (rec["surface"]["two_skins"])."""
    got = dict(skins.summary(), route=route, user_mm=float(user_mm) if user_mm else None)
    if solid is not None:
        got.update(sew_mm=round(float(solid.tol_mm), 4), tiny_faces=len(solid.left),
                   tiny_area_mm2=round(float(solid.left_area_mm2), 4), volume_mm3=round(float(solid.volume_mm3), 1))
    return got


def _thick_words(two: dict) -> str:
    t, lo, hi = (float(two.get(k) or 0.0) for k in ("thickness_mm", "thickness_lo_mm", "thickness_hi_mm"))
    if hi > lo * (1.0 + THICKNESS_VARIES):
        return f"{_mm(lo)} to {_mm(hi)}"
    return _mm(t)


def skins_line(surface: dict) -> str:
    """SURF-20's ONE LINE: "This file is both sides of a 3 mm sheet, so its mid-surface is meshed as a shell,
    3 mm thick." """
    two = surface.get("two_skins") or {}
    apart = _thick_words(two)
    user = two.get("user_mm")
    if user and abs(float(user) - float(two.get("thickness_mm") or 0.0)) > SAME_THICKNESS * float(user):
        return (f"This file is both sides of a {apart} sheet, so its mid-surface is meshed as a shell, at the "
                f"{_mm(float(user))} you gave.")
    lo, hi = float(two.get("thickness_lo_mm") or 0.0), float(two.get("thickness_hi_mm") or 0.0)
    thick = ("each region at its own measured thickness" if two.get("route") == ROUTE_SOLID and
             hi > lo * (1.0 + THICKNESS_VARIES) else f"{_mm(float(surface.get('thickness_mm') or two['thickness_mm']))} thick")
    return f"This file is both sides of a {apart} sheet, so its mid-surface is meshed as a shell, {thick}."


def skins_words(surface: dict) -> list[str]:
    """SURF-20: the line, then what was left out (faces with no other side, tiny faces) and where the mid-surface
    runs past one side of the sheet, in plain words."""
    two = surface.get("two_skins") or {}
    out = [skins_line(surface)]
    left = list(two.get("left_faces") or [])
    if left:
        names = ", ".join(left[:SKINS_NAMED]) + (f" and {len(left) - SKINS_NAMED} more" if len(left) > SKINS_NAMED else "")
        out.append(f"{_count(len(left), 'face has', 'faces have')} no other side to pair with, so "
                   f"{'it is' if len(left) == 1 else 'they are'} not in the mesh ({names}; "
                   f"{float(two.get('left_area_mm2') or 0.0):.3g} mm2).")
    if two.get("pairs_past_a_skin"):
        k = int(two["pairs_past_a_skin"])
        faces = list(two.get("past_skin_faces") or [])
        named = ", ".join(faces[:SKINS_NAMED]) + (f" and {len(faces) - SKINS_NAMED} more" if len(faces) > SKINS_NAMED else "")
        out.append(f"In {_count(k, 'place')} the two sides of the sheet do not end together, and the mid-surface runs up "
                   f"to {_mm(float(two.get('past_skin_mm') or 0.0))} past the shorter side: it could not be cut back, "
                   f"so check the mesh there ({named}).")
    if two.get("tiny_faces"):
        k = int(two["tiny_faces"])
        out.append(f"{_count(k, 'tiny face was', 'tiny faces were')} left out ({float(two.get('tiny_area_mm2') or 0.0):.2g}"
                   f" mm2 in all): smaller across than the {float(two.get('sew_mm') or 0.0):.2g} mm the sides were "
                   "joined at, they are slivers of the export.")
    return out


def _two_skins_solid(ws: Path, shape, skins, *, mm_per_unit: float, thickness_mm: float | None, source: str,
                     target: dict | None, requirements: dict | None, started: float) -> dict | None:
    """SURF-20a: the skins sewn into a valid solid and meshed by the solid route's shell run; the run's record (the
    surface run's shape: "surface" says what the file is), or None when they do not sew into one, the shell could not
    be made of it, or the user gave a thickness of their own (the mid-faces carry it, SURF-20b)."""
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.cad import two_skins as ts
    from meshpipeline.engines import shell_run

    if thickness_mm and abs(float(thickness_mm) - skins.thickness_mm) > SAME_THICKNESS * float(thickness_mm):
        return None
    try:
        solid = ts.sew_solid(ms._faces(shape), skins, mm_per_unit=mm_per_unit)
    except Exception as exc:  # noqa: BLE001 - the mid-faces are tried
        logger.warning("surface run: the two skins were not sewn into a solid (%s: %s)", type(exc).__name__,
                       str(exc)[:200])
        solid = None
    if solid is None:
        return None
    from OCP.BRepTools import BRepTools

    path = ws / SKINS_SOLID
    BRepTools.Write_s(solid.shape, str(path))
    rec = shell_run.run(ws, path, mm_per_unit=mm_per_unit, source=source, target=target, requirements=requirements)
    if not rec.get("made"):
        logger.warning("surface run: the two skins' solid gave no shell (%s); the mid-faces are tried",
                       str(rec.get("why") or "")[:200])
        return None
    walls = [float(w) for w in rec.get("walls_mm") or []]
    rec["surface"] = {"kind": "surface", "why": skins.why, "faces": skins.faces, "sheets": len(rec.get("parts") or []) or 1,
                      "thickness_mm": float(sorted(walls)[len(walls) // 2]) if walls else skins.thickness_mm, "thickness_set": True,
                      "two_skins": skins_record(skins, route=ROUTE_SOLID, user_mm=thickness_mm, solid=solid)}
    rec["words"] = " ".join([*skins_words(rec["surface"]), str(rec.get("words") or "")]).strip()
    rec["seconds"] = round(time.time() - started, 1)
    (ws / shell_run.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    (ws / "surface_run.json").write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    return rec


def _two_skins_mids(shape, skins, *, mm_per_unit: float):
    """SURF-20b: the mid-faces of the paired skins as one compound, None when no pair gave one."""
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.cad import two_skins as ts

    try:
        ts.mid_surface(ms._faces(shape), skins, mm_per_unit=mm_per_unit)
    except Exception as exc:  # noqa: BLE001 - the surface as given, as before
        logger.warning("surface run: no mid-faces of the two skins (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None
    return ts.mid_shape(skins) if skins.mids else None


def run(workspace: Path | str, step: Path | str, *, mm_per_unit: float, thickness_mm: float | None = None,
        source: str = "", target: dict | None = None, said_shell: bool = False, others_mm: list | None = None,
        unread: str = "", stitch: bool = True, sew_mm: float | None = None, holes_mm: float | None = None,
        requirements: dict | None = None, mend: bool = True,
        thickness_how: dict | None = None, closed_skin: bool = False) -> dict:
    """Read `step` (coordinates `mm_per_unit` mm each); when it is a surface, sew it, mesh it as a shell and write
    every file a shell run writes into `workspace`. Returns the run's record, shell_run.json's shape plus "surface":
    {"kind", "why", "thickness_mm", "thickness_set", "sizing_wall_mm", "sheets", "faces", "open_share", ...}.
    `thickness_mm`: the user's (None: not given); `said_shell`: their words asked for a shell (SURF-1). `stitch`
    False, `sew_mm`, `holes_mm`: what their notes say of the clean-up (SURF-8, SURF-10). `target`: the element count
    they asked for (SHMESH-23). `requirements`: the mesh requirements read from the user's notes
    (engines/mesh_requirements) - applied as on any shell (SHMESH-24..26) and told asked against delivered; a global
    size among them sizes a sheet with no thickness (SURF-7). `thickness_how`: where the thickness came from
    (engines/surface_requirements.thickness). None: the rules' own surface shell, exactly as before. `closed_skin`
    (SURF-14): the file's faces close, but the solid they bound has no wall a shell could stand for and a shell was
    asked for - they are read as the part's skin."""
    import numpy as np

    from meshpipeline.cad import midsurface as ms
    from meshpipeline.cad import surface_model as sm
    from meshpipeline.cad.scout import read_cad
    from meshpipeline.engines import shell_progress as PROG
    from meshpipeline.engines import shell_run
    from meshpipeline.engines import shell_writers as sw
    from meshpipeline.engines import surface_requirements as srq

    ws = Path(workspace)
    started = time.time()
    PROG.start(ws)                  # (its mesh's steps, said on the run's live line while it works)
    rec: dict = {"made": False, "mm_per_unit": float(mm_per_unit), "surface": {"kind": "unread"}}
    try:
        wall = float(thickness_mm or 0.0)
        given = wall > 0
        shape = read_cad(Path(step))
        part_mm2 = float(ms._area(shape)) * float(mm_per_unit) ** 2      # MESH-1c: the file's face area, as read
        skins = None
        hole_max = None
        skin_faces: list = []
        if TWO_SKINS and not closed_skin and not sm.has_solid(shape) and not _closes(shape):
            # SURF-20: both sides of a sheet, given as loose faces - meshed at the mid-faces of its pairs (SURF-20b),
            # else sewn into a solid and sent down the solid route's mid-surface (SURF-20a); never both skins
            skins = _two_skins(shape, mm_per_unit=mm_per_unit)
            if skins is not None:
                mids = _two_skins_mids(shape, skins, mm_per_unit=mm_per_unit)
                if mids is None:
                    done = _two_skins_solid(ws, shape, skins, mm_per_unit=mm_per_unit,
                                            thickness_mm=wall if given else None, source=source, target=target,
                                            requirements=requirements, started=started)
                    if done is not None:
                        return done
                    skins = None
                else:
                    skin_faces = ms._faces(shape)
                    shape, said_shell = mids, True
                    hole_max = float(skins.thickness_mm)   # SURF-20: a punched hole is no narrower than the sheet
                    part_mm2 = float(skins.paired_mm2)          # MESH-1c: the mid-surface is half of it
                    if not given:
                        wall, given = float(skins.thickness_mm), True
        reading, sewn = sm.read(shape, mm_per_unit=mm_per_unit, said_shell=said_shell or given,
                                stitch=stitch, sew_mm=sew_mm, holes_mm=holes_mm, mend=mend,
                                element_mm=_global_mm(requirements), wall_mm=wall if given else None,
                                closed_skin=closed_skin, hole_max_mm=hole_max,
                                whole_imprint=not (skins is not None and not WHOLE_IMPRINT_MIDS),
                                reach_min_mm=JUNCTION_REACH * float(skins.thickness_mm) if skins is not None else None)
        if reading["kind"] == "closed" and (said_shell or given):
            # SURF-19: the solid route made no solid of these faces (it sent the file here), and they close: the part
            # is never handed back between the two routes. A shell was asked for: the faces are the part's skin
            reading, sewn = sm.read(shape, mm_per_unit=mm_per_unit, said_shell=True, stitch=stitch, sew_mm=sew_mm,
                                    holes_mm=holes_mm, mend=mend, element_mm=_global_mm(requirements),
                                    wall_mm=wall if given else None, closed_skin=True)
            reading["why"] = BETWEEN_ROUTES_WHY
            reading["between_routes"] = True
        (ws / READING).write_text(json.dumps(reading, indent=1, sort_keys=True, default=float))
        rec["surface"] = {"kind": reading["kind"], "why": reading.get("why"), "faces": reading.get("faces"),
                          "open_share": reading.get("open_share"), "sheets": len(reading.get("sheets") or []),
                          "sew_tolerance_mm": reading.get("sew_tolerance_mm"),
                          "thickness_mm": wall if given else None, "thickness_set": given,
                          "others_mm": [float(v) for v in others_mm or []] if given else [],
                          "unread": str(unread or ""), "cleaned": reading.get("cleaned")}
        if skins is not None:
            rec["surface"]["two_skins"] = skins_record(skins, route=ROUTE_MIDS, user_mm=thickness_mm)
        if reading["kind"] != "surface" or sewn is None:
            rec["why"] = f"the file is not a surface part ({reading.get('why')})"
        else:
            sheets = reading["sheets"]
            # SURF-7: a global size in the notes and no thickness - the sheet is worked at the size asked, never at
            # the thin-sheet guess (SURF-5), and it is not sized again
            by_size = None if given else srq.working_wall(requirements)
            walls = {s["part"]: (wall if given else by_size if by_size is not None else sizing_wall(s["size_mm"]))
                     for s in sheets}
            if not given:
                rec["surface"]["sizing_wall_mm"] = sorted(set(walls.values()))
                if by_size is not None:
                    rec["surface"]["sizing_by"] = "global size"
            else:
                thick = [s["size_mm"] for s in sheets if wall > THICK_SHARE * s["size_mm"]]
                if thick:
                    rec["surface"]["thick_for_mm"] = float(min(thick))
            record, surface = sm.record(reading, sewn, mm_per_unit=mm_per_unit, walls_mm=walls,
                                        given=dict.fromkeys(walls, given))
            out = ws / shell_run.FOLDER
            sm.write(record, surface, out)
            n_read = _faces_in(out / ms.SURFACE_FILE)
            if skins is not None and SPLIT_ONCE:
                _split_once(out, record)
            if skins is not None:
                # (SURF-25: the two-skin model's faces, then as read and sewn, then as handed to the mesher)
                logger.warning("surface run: faces - the two-skin model %d, read and sewn %d, handed to the mesher %d",
                               len(skins.mids), n_read, _faces_in(out / ms.SURFACE_FILE))
            rec.update(bodies={"shell": len(sheets)}, extract_s=round(time.time() - started, 1), solid_bodies=0,
                       open_edges=int(sum(int(r.get("open_edges") or 0) for r in record["sewn"])),
                       free_edges=int(sum(s["free_edges"] for s in sheets)))
            t1 = time.time()
            mesh, applied = _mesh(out, mm_per_unit=mm_per_unit, target=target, requirements=requirements)
            if not given and by_size is None and _past(applied):
                # SURF-5: sized again for a thicker sheet while elements are left past Nastran's own limits
                best = (_past(applied), mesh, applied, record, walls)
                for factor in SIZING_AGAIN:
                    walls_k = {p: float(f"{w * factor:.6g}") for p, w in walls.items()}
                    record_k, surface_k = sm.record(reading, sewn, mm_per_unit=mm_per_unit, walls_mm=walls_k,
                                                    given=dict.fromkeys(walls_k, False))
                    sm.write(record_k, surface_k, out)
                    try:
                        mesh_k, applied_k = _mesh(out, mm_per_unit=mm_per_unit, target=target,
                                                  requirements=requirements)
                    except ValueError:
                        continue
                    if _past(applied_k) < best[0]:
                        best = (_past(applied_k), mesh_k, applied_k, record_k, walls_k)
                    if not best[0]:
                        break
                _n, mesh, applied, record, walls = best
                sm.write(record, surface, out)
                (out / "shell_plan.json").write_text(json.dumps(applied, indent=1, sort_keys=True, default=float))
                rec["surface"]["sizing_wall_mm"] = sorted(set(walls.values()))
            # SURF-13: what is still open, narrower than the reach, closed in the mesh
            mesh, closing = _close_in_mesh(mesh, applied, reading, requirements=requirements, sew_mm=sew_mm,
                                           wall_mm=wall if given else None)
            if closing is not None:
                rec["mesh_close"] = closing
                if closing.get("closed"):
                    _after_close(out, record, applied, closing)
                    rec["open_edges"] = max(0, int(rec["open_edges"]) - int(closing["closed"]))
                if skins is not None and SHEET_EDGES_TOLD:
                    rec["open_edges"] = max(0, int(rec["open_edges"]) - _not_gaps(closing, mesh, skin_faces, skins,
                                                                                    mm_per_unit=mm_per_unit))
            # SURF-13: a flat triangle past Nastran's limits at a seam (a node more on one side, zipped by a triangle
            # of no area) taken into the element across it
            mesh, flat = _absorb_flat(mesh, applied, out)
            if flat:
                rec["flat_absorbed"] = flat
            rec["mesh_s"] = round(time.time() - t1, 1)
            if requirements and isinstance(applied, dict) and applied.get("requirements"):
                # SURF-7: asked against delivered, said as a surface file's (its thickness is the user's, applied)
                # (a report with no rows to say is kept as the mesher gave it)
                applied["requirements"] = srq.told(applied["requirements"], elements=int(mesh.n_elements),
                                                   thickness_mm=wall if given else None, how=thickness_how,
                                                   unread=str(unread or "")) or applied["requirements"]
                (out / "shell_plan.json").write_text(json.dumps(applied, indent=1, sort_keys=True, default=float))
            if not given:
                # SURF-5: the sizing wall sized the mesh; it is no thickness, and none is written
                mesh.wall = np.zeros(mesh.n_elements, dtype=float)
                mesh.node_wall, mesh.varies = None, None
            # AILOOP-15: the AI fix loop on the finished shell (as engines/shell_run; off unless switched on), on the
            # surface as meshed (out/midsurface.brep); a mid-surface run (engines/midmesh_run) moves the mesh after it
            from meshpipeline.engines import shell_ai_loop as AIL
            mesh = AIL.after_mesh(mesh, out, requirements, rec)
            # SHWRITE-1: each sheet named as a shell run names its parts (Part_k where the staging named none)
            shell_run.name_parts(mesh, ws)
            PROG.step("writing")
            exports = sw.write_all(ws, mesh, units="m", source=source,
                                   notes=deck_notes(wall if given else None, two_skins=skins is not None,
                                                    measured=skins is not None and not thickness_mm))
            faces = shell_run.write_msh(ws / shell_run.MSH, mesh)
            xyz_m = mesh.xyz / 1000.0
            q = applied.get("quality") if isinstance(applied, dict) else None
            (ws / "shell_quality.json").write_text(json.dumps(applied, indent=1, sort_keys=True, default=float))
            rec.update(nodes=int(len(mesh.xyz)), faces=faces, parts=shell_run.parts_of(mesh, faces),
                       bounds_m=[float(v) for v in (*xyz_m.min(axis=0), *xyz_m.max(axis=0))] if len(xyz_m) else None,
                       made=all((ws / f).exists() and (ws / f).stat().st_size > 0 for f in shell_run.FILES),
                       elements=int(mesh.n_elements), quads=int(len(mesh.quads)), trias=int(len(mesh.trias)),
                       walls_mm=sorted({round(float(w), 3) for w in mesh.wall}) if given else [],
                       quality=q if isinstance(q, dict) else None,
                       exports={k: v for k, v in exports.items() if isinstance(v, dict)})
            # MESH-1c: how much of the surface the shell covers, against the upload when the driver staged less of it
            from meshpipeline.engines import shell_delivery as SD

            cov = SD.coverage(mesh, part_mm2=part_mm2, mid=skins is not None, kept=SD.kept_share(ws, source))
            if cov:
                rec["coverage"] = cov
            if isinstance(applied, dict) and isinstance(applied.get("target"), dict):
                rec["target"] = applied["target"]
            if isinstance(applied, dict) and requirements:
                for key in ("requirements", "sizing", "count_set_aside"):
                    if applied.get(key):
                        rec[key] = applied[key]
                rec["surface"]["notes"] = srq.words(thickness_how, requirements, given=given)
                if thickness_how and thickness_how.get("by"):
                    rec["surface"]["thickness_by"] = thickness_how["by"]
            if not rec["made"]:
                rec["why"] = "the solver files could not all be written"
            for name in (ms.RECORD_FILE, ms.SURFACE_FILE):
                if (out / name).exists():
                    import shutil

                    shutil.copyfile(out / name, ws / name)
    except Exception as exc:  # noqa: BLE001 - said in the record; the driver tells the user
        logger.warning("surface run: no shell mesh (%s: %s)", type(exc).__name__, str(exc)[:300])
        from meshpipeline.engines.gmsh.shell_adapter import said_words

        rec.update(made=False, why=said_words(exc)
                   or f"the shell mesh could not be made ({type(exc).__name__}: {str(exc)[:200]})")
    rec["seconds"] = round(time.time() - started, 1)
    if (rec.get("surface") or {}).get("kind") == "surface":
        rec["words"] = words(rec)
        (ws / shell_run.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    (ws / "surface_run.json").write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    return rec


def read(workspace: Path | str) -> dict:
    """The surface run's record, {} when none ran."""
    try:
        got = json.loads((Path(workspace) / "surface_run.json").read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


#: SURF-14, A CLOSED SKIN WITH NO WALL IN IT IS THE PART'S SKIN: a file with no solid whose surfaces close is read
#: as the solid they bound (MESH-1) and that solid's mid-surface is extracted (SHSTAGE-6). When the user asked for a
#: shell and the extraction finds no wall a shell could stand for in any body (every body solid, "no wall of it is a
#: plate": a boat hull 2 m long whose only "wall" is the 55 mm across its inside), the surfaces themselves are the
#: part's skin: meshed as a surface part (SURF-3) at the user's thickness (SURF-4) or none (SURF-5), and told in one
#: line. A closed skin whose solid has a shell wall (a solid written as its surfaces) keeps its extracted shell; a
#: file whose surfaces do not close, or a run that did not ask for a shell, is read exactly as before.
CLOSED_SKIN_NO_PLATE = "no wall of it is a plate"


def closed_skin_no_wall(record: dict | None) -> bool:
    """SURF-14: does the mid-surface extraction's record (cad/midsurface) say every body is solid with no wall a shell
    could stand for?"""
    bodies = (record or {}).get("bodies") or []
    return bool(bodies) and all(str(b.get("verdict")) == "solid" and CLOSED_SKIN_NO_PLATE in str(b.get("why") or "")
                                for b in bodies)


#: TIME-10 (rulebook 77): THE CLOSED-SKIN CHECK STOPS AT THIS MANY SECONDS. It runs the whole mid-surface extraction
#: before any meshing starts, and the shell run extracts again after it with its own limit: a public 1,220-face IGES
#: cover kept it 1,968 s, to the extraction's own 1,800 s limit, and the answer was "not a skin". Stopped, the file is
#: not read as a skin: it goes on to the shell run as the solid its surfaces close round, and the run says so
CLOSED_SKIN_LIMIT_S = 300.0
CLOSED_SKIN_UNFINISHED = ("The check of whether your file's surfaces are only a skin, with no wall inside, did not "
                          f"finish in {CLOSED_SKIN_LIMIT_S / 60:g} minutes, so they are meshed as the solid they close "
                          "round. The mesh goes ahead.")


def closed_skin_check(ws: Path, told: dict | None = None) -> bool:
    """SURF-14: the staged solid (made from the file's closed surfaces, MESH-1) read by the mid-surface extraction
    alone, in a process of its own: True when no body has a wall a shell could stand for. TIME-10: the extraction is
    stopped at CLOSED_SKIN_LIMIT_S; it is then False and `told` (when given) gets "unfinished"."""
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines.fea_driver import staged_mm_per_unit
    from meshpipeline.engines.fea_plan import STAGED_SOLIDS

    step = next((ws / n for n in STAGED_SOLIDS if (ws / n).exists()), None)
    if step is None:
        return False
    try:
        record = ms.extract_file(step, None, mm_per_unit=staged_mm_per_unit(step), deadline_s=CLOSED_SKIN_LIMIT_S)
    except Exception as exc:  # noqa: BLE001 - read as before: the solid route
        logger.warning("surface run: the closed skin could not be read (%s)", type(exc).__name__)
        return False
    stopped = f"ran past {CLOSED_SKIN_LIMIT_S:.0f} s and was stopped"
    if any(stopped in str(b.get("why") or "") for b in (record or {}).get("bodies") or []):
        if told is not None:
            told["unfinished"] = CLOSED_SKIN_LIMIT_S
        return False
    return closed_skin_no_wall(record)


def closed_skin_words(rec: dict | None) -> str:
    """SURF-14's one told line."""
    t = ((rec or {}).get("surface") or {}).get("thickness_mm")
    wall = f", {_mm(t)} thick" if t else ", with no thickness given (sized as a thin sheet)"
    return f"The file's surfaces close round a space with no wall in it, so they were meshed as the part's skin{wall}."


def is_surface(rec: dict | None) -> bool:
    """Whether a run's record (shell_run.json or surface_run.json) is a surface file's."""
    return isinstance(rec, dict) and (rec.get("surface") or {}).get("kind") == "surface"


def said_shell(state) -> bool:
    """Whether a shell was asked for: the choice settled on the stage from the user's words (SHSTAGE-5's
    fea_mesh_as), which SURF-1 reads for a file whose faces nearly close."""
    return str((state or {}).get("fea_mesh_as") or "").strip().lower() == "shell"


def thickness_for(state):
    """SURF-4: THE RUN'S THICKNESS, the latest word standing: a thickness in the user's notes (kept word for word,
    a note can be added after the stage), else the one settled on the stage at Proceed from their messages (state
    fea_shell_thickness_mm), else one in the intake's summary. A contracts/shell_thickness.ThicknessReading."""
    from meshpipeline.contracts import shell_thickness as st

    s = state or {}
    notes = st.read([str(n.get("text") or "") for n in s.get("user_notes") or [] if isinstance(n, dict)])
    if notes.given:
        return notes
    try:
        settled = float(s.get("fea_shell_thickness_mm") or 0.0)
    except (TypeError, ValueError):
        settled = 0.0
    if st.MIN_MM <= settled <= st.MAX_MM:
        return st.ThicknessReading(mm=settled, quote="as said before the run", unread=notes.unread)
    summary = st.read([str(s.get("request_txt") or "")])
    return summary if summary.given or not notes.unread else st.ThicknessReading(unread=notes.unread)


async def surface_pass(ws: Path, state, *, job_id: str, run=None, target: dict | None = None, cite=None,
                       left_s: float | None = None, closed_skin: bool = False, env: dict | None = None) -> dict | None:
    """SURF-3: the FEA driver's step for a file with no solid whose faces do not close. Reads the user's thickness
    (SURF-4), runs the surface run in a process of its own and cites what it found. Returns the run's record when
    the file IS a surface part (made or not - there is no solid to fall back to), None when it is not (the driver
    carries on as before). `env`: the environment the run's process gets (fea_driver.shell_env; the run's stops are
    added to it, SHMESH-31g/21e); None: this process's, no stops told."""
    import asyncio
    import subprocess

    from meshpipeline.engines.fea_plan import STAGED_SOLIDS
    from meshpipeline.engines.gmsh import shell_adapter as sa

    step = next((ws / n for n in STAGED_SOLIDS if (ws / n).exists()), None)
    if step is None:
        return None
    # SURF-7: the notes' mesh requirements, as the driver left them in the workspace (None: nothing asked), and
    # the ONE thickness - the word table's, else the one in the notes' typed set; SURF-8..10: what the notes say of
    # the clean-up
    from meshpipeline.engines import surface_requirements as srq

    req = requirements_in(ws)
    got, how = srq.thickness(thickness_for(state), req)
    sewing = stitch_for(state)
    args = {"thickness_mm": got.mm, "others_mm": list(got.others_mm), "unread": got.unread,
            **({"thickness_how": how} if req else {}),
            "said_shell": said_shell(state), "target": {k: target[k] for k in ("elements", "mode", "low", "high")
                                                         if k in target} if target and target.get("elements") else None,
            "stitch": not sewing.off, "sew_mm": sewing.mm, "holes_mm": sewing.holes_mm,
            "mend": not sewing.keep_surfaces, **({"closed_skin": True} if closed_skin else {})}
    limit, cap = run_limits(left_s)
    # AILOOP-11: the job and its owner, for the AI fix loop's decision record (written only while it is on)
    from meshpipeline.engines import shell_ai_fix
    shell_ai_fix.hand_over(ws, job_id=job_id, owner=str((state or {}).get("user_id") or ""))
    try:
        # (SHMESH-31g/21e: the shell mesh is told this run's stops; one priced longer moves the stop out, never past
        # `cap`)
        # (made on the mesh machine when one is bound: engines/shell_machine)
        from meshpipeline.engines import shell_machine

        proc, _allowed = await asyncio.to_thread(
            shell_machine.run, [sys.executable, "-m", __name__, str(ws), str(step), "staged", json.dumps(args)],
            base_s=limit, cap_s=cap, folder=ws, env=env)
        rec = read(ws)
        if not rec:
            rec = {"made": False, "surface": {"kind": "unread"},
                   "why": f"the surface run stopped (exit {proc.returncode})"}
    except subprocess.TimeoutExpired as exc:
        rec = {"made": False, "surface": {"kind": "surface"},
               "why": sa.run_stopped_words(float(exc.timeout or limit), ws)}
    except Exception as exc:  # noqa: BLE001 - not a surface run: the driver carries on as before
        logger.warning("surface run: not started (%s)", type(exc).__name__)
        return None
    if not is_surface(rec):
        return None
    if not rec.get("words"):
        rec["words"] = words(rec)
    s = rec.get("surface") or {}
    if cite is not None:
        cite(job_id, [{"stage": GATE, "decided": "surface part", "value": s.get("sheets"), "rule": "SURF-1",
                       "inputs": {k: s.get(k) for k in ("why", "faces", "open_share", "sheets", "sew_tolerance_mm")},
                       "words": f"The file is a surface, not a solid: {s.get('why')}."},
                      {"stage": GATE, "decided": "thickness", "value": s.get("thickness_mm"), "rule": "SURF-4",
                       "inputs": {"quote": got.quote, "others_mm": list(got.others_mm), "unread": got.unread,
                                  "sizing_wall_mm": s.get("sizing_wall_mm"),
                                  **({"read_by": how["by"], "sizing_by": s.get("sizing_by")} if req else {})},
                       "words": (f"The wall thickness is the user's: {_mm(s['thickness_mm'])} (\"{got.quote}\")."
                                 if s.get("thickness_mm") else
                                 "No thickness was given: the mesh is sized at the global size the notes ask for "
                                 "and no thickness is written (SURF-7)." if s.get("sizing_by") else
                                 "No thickness was given: the mesh is sized as for a thin sheet and no thickness is "
                                 "written (SURF-5).")},
                      *_clean_cites(s.get("cleaned"), sewing),
                      {"stage": GATE, "decided": "shell mesh" if rec.get("made") else "no shell mesh",
                       "value": rec.get("elements"), "rule": "SURF-3",
                       "inputs": {k: rec.get(k) for k in ("open_edges", "free_edges", "seconds", "why", "target")},
                       "words": rec["words"]}]
             + ([{"stage": GATE, "decided": "notes applied", "value": len(req.get("rows") or []),
                  "rule": srq.RULE,
                  "inputs": {"sizes": req.get("sizes"), "thickness_by": how["by"], "thickness_set_mm": how["set_mm"],
                             "sizing_by": s.get("sizing_by")},
                  "words": s.get("notes") or srq.words(how, req, given=bool(s.get("thickness_mm")))}]
                if req and rec.get("made") else []))
    return rec


def _clean_cites(cleaned: dict | None, sewing) -> list[dict]:
    """SURF-8..10: the clean-up in the decision record - one entry, only when it did or was asked something."""
    c = cleaned or {}
    did = clean_words(c)
    if not did and not c.get("left_open") and not getattr(sewing, "given", False):
        return []
    return [{"stage": GATE, "decided": "surface cleaned", "value": int(c.get("closed_places") or 0), "rule": "SURF-8",
             "inputs": {"limit_mm": c.get("limit_mm"), "limit_from": c.get("limit_from"), "rung_mm": c.get("rung_mm"),
                        "places_before": c.get("places_before"), "joined_edge_pairs": c.get("closed_edges"),
                        "closed_widest_mm": c.get("closed_widest_mm"), "duplicates": c.get("duplicates"),
                        "pinholes": c.get("pinholes"), "left_open": c.get("left_open"),
                        "left_widest_mm": c.get("left_widest_mm"), "refused": c.get("refused"),
                        "quote": getattr(sewing, "quote", ""), "holes_quote": getattr(sewing, "holes_quote", "")},
             "words": " ".join(did) or "Nothing in the surface needed closing."}]


def main(argv: list[str] | None = None) -> int:
    """python -m meshpipeline.engines.surface_run <workspace> <staged file> <mm per unit | staged> [<JSON: thickness_mm,
    others_mm, unread, said_shell, target, thickness_how, stitch, sew_mm, holes_mm, closed_skin>] (the mesh requirements read from
    the notes are the workspace's own file, as for engines/shell_run)"""
    args = list(sys.argv[1:] if argv is None else argv)
    more: dict = {}
    if len(args) == 4:
        try:
            got = json.loads(args.pop())
            more = got if isinstance(got, dict) else {}
        except ValueError:
            more = {}
    if len(args) != 3:
        print(main.__doc__, file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.WARNING)
    ws = Path(args[0])
    if args[2] == "staged":
        from meshpipeline.engines.fea_driver import staged_mm_per_unit

        try:
            mm = staged_mm_per_unit(Path(args[1]))
        except Exception as exc:  # noqa: BLE001 - said in the record
            rec = {"made": False, "surface": {"kind": "unread"},
                   "why": f"the staged file could not be read ({type(exc).__name__})"}
            (ws / "surface_run.json").write_text(json.dumps(rec, indent=1))
            return 0
    else:
        mm = float(args[2])
    step = args[1]
    if args[2] == "staged" and abs(mm - 1.0) > 1e-9:
        # SURF-15: the staged surface (metres) is cleaned and meshed in millimetres, as SHELL-18m does for a solid
        from meshpipeline.engines.shell_run import in_millimetres

        try:
            step, mm = str(in_millimetres(ws, Path(args[1]), mm)), 1.0
        except Exception as exc:  # noqa: BLE001 - meshed in the staged unit, as before
            logger.warning("surface run: the staged surface was not put in millimetres (%s)", type(exc).__name__)
    t = more.get("thickness_mm")
    sew_mm, holes_mm = more.get("sew_mm"), more.get("holes_mm")
    run(ws, step, mm_per_unit=mm, thickness_mm=float(t) if t else None, source=Path(args[1]).name,
        target=more.get("target") if isinstance(more.get("target"), dict) else None,
        said_shell=bool(more.get("said_shell")), others_mm=list(more.get("others_mm") or []),
        unread=str(more.get("unread") or ""), stitch=more.get("stitch") is not False,
        sew_mm=float(sew_mm) if sew_mm else None, holes_mm=float(holes_mm) if holes_mm else None,
        requirements=requirements_in(ws), mend=more.get("mend") is not False,
        thickness_how=more.get("thickness_how") if isinstance(more.get("thickness_how"), dict) else None,
        closed_skin=bool(more.get("closed_skin")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["RUN_CAP_S", "run_limits", "CLOSED_SKIN_LIMIT_S", "CLOSED_SKIN_UNFINISHED", "GATE", "NO_THICKNESS", "NO_THICKNESS_YET", "READING", "SIZING_AGAIN", "SIZING_DIVISIONS", "clean_words",
           "closed_skin_check", "closed_skin_no_wall", "closed_skin_words", "deck_notes", "gap_words", "is_surface", "line", "main", "read", "requirements_in", "run", "said_shell",
           "sizing_wall", "stitch_for", "surface_pass", "thickness_for", "words"]
