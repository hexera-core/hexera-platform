# Responsibility: Read the MESH REQUIREMENTS a user wrote in their notes into one closed, typed set - sizes (a global size, the shortest and longest edge, growth, a wall thickness), the element kind, and quality limits (a measure, a shape, a direction, a target, the share of elements allowed past it and the outer limit none may pass) - checked by rules, with everything else the user wrote about the mesh kept as "not applied" and told. One reading serves every route; the flow fields (a cell count, boundary layers, a size at the walls or in a named place, the flow numbers a y+ needs) are read the same way (NOTE-10).
# Boundaries: the model only fills declared fields from a quote of the user's own words; every number must be in that quote, every unit is the user's, every direction and range is checked here. It writes no mesher setting. A model that is off, slow, wrong or down never fails a run: its saved reading for these same words, else nothing applied, and said. With no words to read no model is asked and the set is empty. What a route does with the set is the route's (the shell mesh: engines/shell_requirements.py).
# Collaborates with: contracts/model_inference (the builder route; contracts/decision_cache keys and replays the round), contracts/user_notes (the notes, word for word), cad/part_words.notes_text (the words read), engines/fea_driver.py (asks once per run), engines/shell_requirements.py (limits in force, asked against delivered).
"""THE MESH REQUIREMENTS IN THE USER'S NOTES (docs/RULES.md NOTE-7..9).

The model answers with ONE `mesh_requirements` call:

    {"stated_unit": "mm" | "cm" | "m" | "in" | "um" | "none",
     "sizes": [{"what": "global" | "min_edge" | "max_edge" | "growth" | "thickness",
                "value": 10, "unit": "mm" | ... | "x_global" | "none", "quote": "Global Mesh Size = 10 mm"}],
     "element_kind": [{"what": "quads_only" | "triangles_only" | "max_triangle_percent" | "linear" | "quadratic"
                             | "free_mesh" | "no_washers" | "structured",
                       "value": 0, "quote": "no triangles"}],
     "limits": [{"measure": "warpage", "shape": "quad" | "tria" | "tet" | "cell" | "any", "direction": "max" | "min",
                 "target": 15, "allowed_percent": 1, "outer": 30, "has_outer": true,
                 "quote": "Warpage < 15° (1% between 15° and 30° is acceptable)"}],
     "other": [{"quote": "...", "kind": "mesh" | "elsewhere" | "not_mesh"}],
     # NOTE-10, the flow fields (read on every route):
     "counts": [{"what": "target" | "ceiling" | "floor", "value": 8000000, "quote": "max 8 million cells"}],
     "layers": [{"what": "count" | "first_height" | "total_thickness" | "growth" | "y_plus", "value", "unit", "quote"}],
     "local": [{"where": "the wing", "what": "size" | "finer" | "coarser", "value", "unit", "quote"}],
     "physics": [{"what": "velocity" | "length" | "kinematic_viscosity" | "reynolds" | "air" | "water", "value",
                  "unit", "quote"}]}

and the rules turn it into the set every route reads (`requirements`):

    {"sizes": {"global_mm", "min_edge_mm", "max_edge_mm", "growth", "thickness_mm", "near_wall_mm"},  # None: not asked
     "kind": {"shell": "quads" | "triangles" | None, "tria_percent_max": None | p, "order": None | "linear" | "quadratic",
              "structure": "free" | "no_washers" | "structured" (only when said),
              "feature_detail": "strict" | "low" | "medium" | "high" (only when said, SHMESH-149)},
     "cells": {"target", "ceiling", "floor"},                                              # a cell or element count
     "layers": {"count", "first_mm", "total_mm", "growth", "y_plus"},                      # the boundary layers
     "local": [{"id", "where", "what", "mm", "quote"}],                                    # sizes in one named place
     "physics": {"velocity_ms", "length_m", "nu_m2s", "reynolds", "fluid"},                # context for a y+, never asked
     "limits": [{"id", "measure", "shape", "op": "<=" | ">=", "target", "share", "outer": None | x, "quote"}],
     "rows": [{"id", "field", "quote", "asked"}]}                                          # one per requirement, in plain words

NOTE-7  the reading: one strict-schema call, every entry checked - the quote is the user's own words, every number
        is in the quote, the unit is the one the user states (mm, cm, m, inch, micron; a multiple of the global
        size; none stated: the unit the notes give once for all, else millimetres, said), the direction is the
        measure's own, the outer limit lies past the target, ranges are sane, two entries for one thing keep the
        LATEST written (the earlier one is not told back as a fault), a number the user names as the one being
        replaced ("3 layers instead of 8") is no request, the shortest edge is not over the longest. What fails is
        dropped and told in plain words.
NOTE-8  what fits no field is "not applied" and told; never silently dropped. A clause that asks nothing (no
        quantity, no mesh term, nothing named: "the rest looks good"), or only asks for restraint about the mesh's
        size as a whole with nothing to measure it by ("try not to overdo it with the number of cells"), is not a
        requirement and is not told.
NOTE-9  no words: no model call and an empty set; no answer and none saved: an empty set, and said.
NOTE-10 the flow fields of the same reading (a count, layers, a size at the walls, sizes in a place, three more flow
        measures, the flow's numbers for a y+), checked the same way; every flow engine applies them
        (engines/cfd_requirements.py), the solid and shell routes say what each is there.
NOTE-11 a shell element kind written in a few fixed phrases ("triangles only", "tri mesh", "Shell elements: triangles",
        "use triangles for shells", "no triangles", "all quads") that the model put in no field is read by the rules
        from the user's own line - never against a kind the model did read. A share of triangles carries a number:
        the model's alone.
"""
from __future__ import annotations

import asyncio
import bisect
import copy
import hashlib
import json
import logging
import math
import re
from collections.abc import Iterable, Mapping, Sequence

from meshpipeline.contracts import mesh_controls as _MC
from meshpipeline.contracts.event_stream import StaleExecutionPublish
from meshpipeline.contracts.solver_limits import AT_PART as _SOLVER_AT_PART

logger = logging.getLogger(__name__)

RULE_READ = "NOTE-7"
RULE_CONTROLS = "NOTE-13"       # the controls declared once (contracts/mesh_controls), read by one generic output
RULE_NOT_APPLIED = "NOTE-8"
RULE_NOTHING = "NOTE-9"
RULE_FLOW = "NOTE-10"          # the flow fields of the same reading (a count, layers, a size at the walls or in a place)
RULE_KIND_WORDS = "NOTE-11"
RULE_TOLD = "NOTE-12"           # every ask is told back: applied, nearest, not applied, or not a mesh setting
TOOL = "mesh_requirements"
CONSUMER = "mesh_requirements"
STEP = "mesh_requirements"
#: the reading as the workspace keeps it, for the steps that mesh in a process of their own (engines/shell_run,
#: engines/mixed_run): written when the notes ask for something, removed when they do not
FILE = "mesh_requirements.json"
#: how long the one reading may take before nothing is applied (the same as the other FEA decision)
TIMEOUT_S = 180.0
MIN_WAIT_S = 20.0
#: the most of the user's words one reading is shown (a pasted criteria sheet fits many times over; an attached
#: spec's text is part of them, NOTE-16 - past this the notes are cut with a told line)
MAX_CHARS = 24000

#: millimetres per unit the user may state
UNITS_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "um": 1e-3}
SIZE_UNITS = (*UNITS_MM, "x_global", "none")
SIZES = ("global", "min_edge", "max_edge", "growth", "thickness", "near_wall")
KINDS = ("quads_only", "triangles_only", "max_triangle_percent", "linear", "quadratic", "free_mesh", "no_washers",
         "structured", "features_strict", "features_low", "features_medium", "features_high")
#: SHMESH-43: the mesh's PATTERN (a shell's): "free_mesh" (no washers, no mapped faces), "no_washers", "structured"
#: (washers and mapped quads: what the shell mesh does anyway) - one slot, kind["structure"]
PATTERNS = {"free_mesh": "free", "no_washers": "no_washers", "structured": "structured"}
#: SHMESH-149: what each level is, in plain words (the feature's smallest element as a share of the global size)
FEATURE_WORDS = {"strict": "detail at features: strict - every element between your shortest and longest edge",
                 "low": "detail at features: low - elements at fillets and holes down to 0.4 x the global size",
                 "medium": "detail at features: medium - elements at fillets and holes down to 0.3 x the global size",
                 "high": "detail at features: high - elements at fillets and holes down to 0.2 x the global size"}
#: SHMESH-149: the shell's DETAIL AT FEATURES (fillets, bends, holes, slots) - how far under the global size a
#: feature's elements may go - one slot, kind["feature_detail"]
FEATURE_LEVELS = {"features_strict": "strict", "features_low": "low", "features_medium": "medium",
                  "features_high": "high"}
SHAPES = ("quad", "tria", "tet", "cell", "any")
OTHER_KINDS = ("mesh", "elsewhere", "not_mesh")
#: NOTE-10: the flow (CFD) fields - a cell count, the boundary layers, and sizes in a named place
COUNTS = ("target", "ceiling", "floor")
LAYERS = ("count", "first_height", "total_thickness", "growth", "y_plus")
LOCAL = ("size", "finer", "coarser")
#: the flow's own numbers a y+ needs (context, never a requirement): metres per second per speed unit
PHYSICS = ("velocity", "length", "kinematic_viscosity", "reynolds", "air", "water")
SPEEDS = {"m/s": 1.0, "km/h": 1 / 3.6, "mph": 0.44704, "kn": 0.514444, "ft/s": 0.3048}
#: the route whose meshes are cells of a flow: its words say "cell", and it alone reads the flow fields (the
#: solid and shell routes have their own steps for a count and for sizes in a place, and no boundary layers)
FLOW = "flow"
#: a cell or element count anyone means, a layer count, a y+ and a layer growth
COUNT_RANGE = (1_000.0, 1e11)
LAYER_COUNT_MAX = 60
Y_PLUS_RANGE = (0.01, 1000.0)
LAYER_GROWTH_RANGE = (1.0, 3.0)

#: THE DECLARED MEASURES: name -> (the directions it can be limited in, (lowest, highest) sane target, unit shown,
#: plain name). A direction outside these is a contradiction (an aspect ratio "over 5" is no quality limit).
MEASURES: dict[str, tuple[tuple[str, ...], tuple[float, float], str, str]] = {
    "aspect_ratio": (("max",), (1.0, 1000.0), "", "aspect ratio"),
    "warpage": (("max",), (0.0, 180.0), "°", "warpage"),
    "jacobian": (("min",), (0.0, 1.0), "", "Jacobian"),
    "skew": (("max", "min"), (0.0, 90.0), "°", "skew"),
    "taper": (("max",), (0.0, 1.0), "", "taper"),
    "min_angle": (("min",), (0.0, 180.0), "°", "smallest corner angle"),
    "max_angle": (("max",), (0.0, 180.0), "°", "largest corner angle"),
    "non_orthogonality": (("max",), (0.0, 90.0), "°", "non-orthogonality"),
    "skewness": (("max",), (0.0, 100.0), "", "skewness"),
    # NOTE-10: the flow measures checkMesh and the CFD meshers hold
    "determinant": (("min",), (0.0, 1.0), "", "determinant"),
    "min_volume": (("min",), (0.0, 1.0), " m³", "cell volume"),
    "orthogonal_quality": (("min",), (0.0, 1.0), "", "orthogonal quality"),
}
#: the measures whose sane range includes its ends (a Jacobian of 1, a taper of 0, a volume over 0)
_ENDS_SANE = ("jacobian", "taper", "min_volume", "determinant")
#: the share of elements a limit may allow past its target, in percent, at most
MAX_ALLOWED_PERCENT = 50.0

#: NOTE-14: HOW STRICT A LIMIT IS, as the user's words say it - "hard" (a gate: the mesher gives structure up before it
#: breaks it) or "flexible" (a target: it may go outside it where that keeps what the analyst wants more, and the
#: result tells how many elements are outside and by how much, never "not met"). Unstated: STRICT_DEFAULT
STRICTNESS = ("hard", "flexible")
STRICT_RULE = "NOTE-14"
#: what a strictness sentence may be about: one limit (a size field, a quality measure, the count) or a group of them
STRICT_GROUPS = ("minimums", "maximums", "sizes", "quality", "angles", "counts", "all")
#: the requirement rows a strictness can be on: the sizes that bound the elements, every quality limit, the counts
STRICT_SIZES = ("global", "min_edge", "max_edge", "near_wall")
#: the angle measures ("the angle limits are hard")
STRICT_ANGLES = ("min_angle", "max_angle", "skew", "warpage")
_STRICT_TARGETS = (*STRICT_SIZES, *MEASURES, "count", *STRICT_GROUPS)
#: STD-5: the kinds of mesh words can speak to (a saved standard is applied by them, engines/meshing_standard.merge)
MESH_KINDS = ("shell", "solid", "cfd", "any")
#: sizes: an element size anyone means (mm), a growth ratio, a multiple of the global size
SIZE_RANGE_MM = (1e-4, 1e5)
GROWTH_RANGE = (1.0, 3.0)
#: a growth written as a percent ("grow by no more than 25%", "20 percent"): the ratio is 1 + p / 100, for p up to this
GROWTH_PERCENT_MAX = 200.0
_PERCENT = re.compile(r"%|\bper\s*cent\b", re.I)


def _percent_growth(value: float | None, quote: str, numbers: list[float]) -> tuple[float | None, bool]:
    """(the growth ratio, whether it was written as a percent) for a growth the model read: a percent sign or the word
    percent in the user's words makes a number past the ratio range p% (25 -> 1.25), and a ratio the model already
    turned into one (1.25) is the user's when its percent (25) is in their words. Else the value as read."""
    if value is None or not _PERCENT.search(quote or ""):
        return value, False
    if GROWTH_RANGE[1] < value <= GROWTH_PERCENT_MAX and _in_quote(value, numbers):
        return 1.0 + value / 100.0, True
    if GROWTH_RANGE[0] < value <= GROWTH_RANGE[1] and not _in_quote(value, numbers) \
            and _in_quote(round((value - 1.0) * 100.0, 6), numbers):
        return value, True
    return value, False
MULTIPLE_RANGE = (0.01, 100.0)


def _f(v) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _g(v: float) -> str:
    """A number as the user reads it: at most 4 significant digits, no trailing zeros."""
    return f"{float(f'{float(v):.4g}'):g}"


# #
# what the model is shown
# #

SYSTEM = """You read an engineer's notes about a mesh they are ordering and pick out the MESH REQUIREMENTS in them, by calling
mesh_requirements once. You only copy what they wrote into the declared fields: never invent, guess, convert or
round a number, and never add a requirement they did not write. Every entry carries a `quote`: the user's own
words for it, copied exactly (one line or phrase, as short as holds the whole requirement and all its numbers).

- stated_unit: the length unit the notes give ONCE FOR ALL their numbers ("all dimensions in inches", "units: mm"),
  else "none".
- sizes: element (or CFD cell) sizes for the WHOLE mesh.
  global = the element or cell size they want everywhere ("Global Mesh Size = 10 mm", "keep elements around 5 mm",
  "mesh at 0.2 in", "element size 3", "base cell size 20 mm", "background cells 50 mm", "cells around 5 mm",
  "Nominal element size = 5 mm", "target element size 8 mm", "average element size 4 mm").
  min_edge = the shortest element edge / smallest element or cell size allowed ("min cell size 0.5 mm"); max_edge =
  the longest / largest allowed ("max cell size 100 mm", "no cell bigger than 0.1 m", "far-field cells max 0.5 m":
  the cells far from the body are the largest). A RANGE of sizes for the whole mesh ("element size 1-2 mm", "2 to
  5 mm elements", "elements between 1 and 3 mm") is TWO entries from the same quote: min_edge the low end and
  max_edge the high end - never one global size.
  near_wall = the cell or element size AT THE WALLS / on the body's surface, for the whole mesh ("surface cells 2 mm",
  "wall cell size 1 mm", "2 mm cells on the surface"). A first LAYER height is a layer, not this.
  growth = how fast cell or element sizes may grow from one to the next through the volume ("growth rate 1.2", "cell
  size ratio at most 1.3"): unit "none". A percent is the ratio 1 + percent / 100 ("grow by no more than 25% from
  one to the next" -> 1.25). A growth or expansion ratio of the prism LAYERS is a layer, not this.
  thickness = a wall or shell thickness they state for the part ("2 mm sheet", "thickness = 1.5 mm").
  value and unit exactly as written: the unit beside the number (mm, cm, m, in for inches or ", um for microns);
  "x_global" when the number is a multiple of the global size ("0.5 x Global Size", "half the global size" -> 0.5,
  "1.5 times the element size"); "none" when no unit is written beside it. A fraction is its value ("3/8 inch" ->
  0.375, in).
  A size for ONE part, surface or region ("3 mm on the bracket", "2 mm at the holes", "finer near the weld", "refine
  around the wing to 2 mm") is NOT a size here: it is a local entry. A total element or cell COUNT is a count.
- counts: a total cell or element count. target ("about 5 million cells", "around 500k elements"), ceiling ("max 8
  million cells", "under 2M cells", "no more than 300k elements"), floor ("at least 1 million cells"). value is the
  whole number as written: "8 million" -> 8000000, "500k" -> 500000, "2.5M" -> 2500000, "1e6" -> 1000000.
- layers: the boundary layers at the walls (prism, inflation or wall layers; CFD). count ("5 prism layers" -> 5, "no
  boundary layers" -> 0); first_height ("first layer 0.02 mm", "first cell height 1e-5 m", "wall spacing 10 um"),
  value and unit as written; total_thickness (the whole stack: "layers 3 mm thick in total"); growth (how much each
  layer grows over the one under it: "layer growth 1.2", "expansion ratio 1.15", "inflation rate 1.2", "each layer
  20% thicker" -> 1.2 - unit "none"); y_plus (the y+ they aim at: "y+ around 1" -> 1, "y+ < 5" -> 5, "y+ 30-100" -> 30, the low end of a
  range) - unit "none".
- local: a size or a refinement in ONE named place, each with `where` = the place in the user's words ("the wing",
  "the inlet", "the bracket", "the holes", "the wake", "the gap between the wheels and the floor"). what: size (a
  size given: "refine around the wing to 2 mm" -> where "the wing", value 2, mm; "wake cells 10 mm" -> where "the
  wake"), finer ("finer near the inlet", "refine the wake"; value 0, unit "none"), coarser ("coarser at the outlet";
  value 0, unit "none"). The walls, the surface or the body as a whole are not one place: a size there is near_wall;
  the far field is max_edge. A number of refinement LEVELS ("4 levels at the surface") is no size: a control.
- physics: the flow's numbers, ONLY as written, so a y+ can be turned into a first layer height. velocity ("air at
  30 m/s", "60 mph", "120 km/h"; unit m/s, km/h, mph, kn, ft/s), length (the reference length: "chord 0.5 m", "car
  length 4.2 m"; a length unit), kinematic_viscosity ("nu = 1.5e-5 m2/s"; unit m2/s), reynolds ("Re = 3e6"; unit
  none), air / water (the fluid is named; value 0, unit none). The physics lines are "not_mesh" too: list them under
  other as well.
- element_kind: quads_only ("no triangles", "quad mesh only", "all quads"; also quads PREFERRED: "mostly quads",
  "quad-dominant", "use triangles where they fit better"), triangles_only ("tria mesh", "triangles only" - never words
  that only allow some triangles), max_triangle_percent ("at most 5% trias" -> value 5), linear ("first order", "linear elements", "tet4"),
  quadratic ("second order", "tet10", "mid-side nodes"), free_mesh ("free mesh", "paved mesh", "no mapped mesh",
  "unstructured quads"), no_washers ("no washers", "no rings round the holes"), structured ("washers round holes",
  "mapped mesh", "structured quads", "rings of quads round bolt holes"). The DETAIL AT FEATURES of a shell (fillets,
  bends, holes, slots, edges): features_strict ("strict", "keep every element inside the min and max length, even at
  features", "no smaller elements at holes"), features_low ("slightly finer at holes and bends", "a little more detail
  at features"), features_medium ("finer at holes and edges", "finer at fillets", "more detail at features"),
  features_high ("much finer at holes and fillets", "fine detail at every feature", "capture fillets and holes
  closely"). value 0 unless it is max_triangle_percent.
  "shell", "solid", "mid-surface" (what to mesh the part AS) is "elsewhere". A solver's element name at the head of
  a quality line ("QUAD4: skew angle > 30", "CTRIA3 min angle 20") only names the elements the limit is for (its
  shape): it asks for no element kind or order.
- limits: element QUALITY limits. measure: aspect_ratio; warpage (warp angle, degrees); jacobian (0 to 1); skew
  (degrees); taper; min_angle and max_angle (corner angles, degrees); non_orthogonality (degrees, CFD cells:
  "non-ortho under 65", "maxNonOrtho 70"); skewness (CFD cells: "max skewness 4"); determinant (CFD cell
  determinant, 0 to 1: "min determinant 0.001"); min_volume (the smallest CFD cell volume, in cubic metres: "min
  volume 1e-15"); orthogonal_quality (Fluent's orthogonal quality, 0 to 1: "orthogonal quality above 0.1").
  shape: quad, tria, tet or cell when the line names one ("Quad Max. Angle", "tria min angle", "tets", "cells"),
  else any. direction: "max" when the value must stay UNDER the target (<, at most, below, no more than),
  "min" when it must stay OVER it (>, at least, above, no less than) - as the user wrote it, even if it looks wrong.
  target: the limit. Many criteria sheets allow a few elements past the target up to an outer limit: "Warpage < 15°
  (1% between 15° and 30° is acceptable)" -> target 15, allowed_percent 1, outer 30, has_outer true. "5% of elements
  may exceed it" with no outer limit -> allowed_percent 5, has_outer false, outer 0. No allowance written ->
  allowed_percent 0, has_outer false, outer 0.
  A limit on element LENGTH ("Min. Element Length > 0.5 x Global Size") is a size (min_edge / max_edge), not a limit.
- other: every other thing they wrote, one entry per line, sentence or clause, never left out. kind "mesh": about
  the mesh but fitting no field above or control below (chordal deviation, elements across a flange, a named
  solver's own check, a quality measure not in the list, a
  preference like "quads preferred" or "hex-dominant", a vague wish like "good quality mesh" or "resolve the
  boundary layer well").
  "elsewhere": ONLY shell or solid (what to mesh the part as). "not_mesh": loads, supports, materials, the
  analysis, the flow's physics (velocity, fluid, Reynolds number, turbulence model, wall functions, inlet and outlet
  conditions), the solver or file format the mesh is for ("mesh for Fluent", "OpenFOAM format": the export is chosen
  at download), the units or numbering of the files ("write it in mm", "node ids from 100001"), a time or cost limit,
  what to do with their files or data ("delete my CAD after"), greetings, thanks, "use your defaults", headings, a yes or a verdict on what was proposed ("looks
  good", "the rest is right", "yes that's right"), anything that asks nothing of the mesh.
- strictness: how strict the user says a limit is, one entry per sentence or clause that says it. strictness "flexible"
  when the words make it a target they can live without in places ("we're flexible around the minimum of 5 mm",
  "roughly", "where possible", "ok to go below in places", "not a hard minimum", "prefer", "aim for", "these are
  guidelines"); "hard" when they make it a gate ("must", "never", "no element under", "strictly", "hard limit", "at all
  costs"). target: what it is about - ONE limit (global, min_edge, max_edge, near_wall, a quality measure from the
  limits list, or count), or a group: minimums (every lower bound), maximums (every upper bound), sizes, quality
  (every quality limit), angles, counts, all (everything the notes limit). The quote is the user's own words for it,
  with its number when they gave one. Only how strict a limit is: "flexible hose", "hard anodised", "a hard material"
  are no strictness. "Around", "about" or "aim for" on a value of theirs makes that value flexible: give its own
  limit as the target. The quote is the user's own words - never the lines around their notes. The same sentence may also give
  the limit itself: list it in its own field too. A later sentence refines an earlier one: list both, in the order
  written.
- applies_to: which kinds of mesh the words speak to - shell, solid, cfd, or any. whole: the list as a whole (a
  structural quality list - warpage, quad and tria angles, Jacobian, element lengths - is shell and solid, its global
  size too; one of cells, y+, prism layers, non-orthogonality is cfd; a note of one or two asks is any). lines: only
  the lines that speak to other kinds than the whole list does ("export in mm", "at most 2 million cells or elements"
  -> any), each with its quote.
When the notes give the SAME thing twice ("5 layers. Actually 10 layers."), list BOTH entries, in the order written:
the LATEST one is kept (the user changed their mind).
A number the user names as the one being REPLACED ("3 prism layers instead of 8", "3 layers, not 8", "2 mm rather
than 5 mm") is not a request: list only the value they ask for (3, 3, 2).
An empty note, or one with no mesh requirement: empty lists (other still lists what was written)."""
#: NOTE-13: the controls the registry declares, one line each, generated from contracts/mesh_controls
SYSTEM += ("\n- controls: a setting from this list, each with its key, the user's number (`value`, 0 for a choice) or "
           "choice (`choice`, \"\" for a number), the unit written beside it, `where` (\"\" for the whole mesh - also "
           "when the words only name what the setting is about: \"through each wall\", \"across the pipe\", "
           "\"everywhere\"; else the ONE place in the user's words, \"the left flange\"), `strict` (true only when "
           "they say it must hold) and the quote:\n"
           + _MC.prompt_lines())


def tool() -> dict:
    q = {"type": "string", "description": "the user's own words for this entry, copied exactly"}
    return {"type": "function", "function": {
        "name": TOOL,
        "description": "The mesh requirements written in the user's notes, each with the quote it was read from.",
        "parameters": {
            "type": "object", "additionalProperties": False,
            "required": ["stated_unit", "sizes", "counts", "layers", "local", "physics", "element_kind", "limits",
                         "other", "controls", "strictness", "applies_to"],
            "properties": {
                "stated_unit": {"type": "string", "enum": [*UNITS_MM, "none"]},
                "sizes": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["what", "value", "unit", "quote"],
                    "properties": {"what": {"type": "string", "enum": list(SIZES)}, "value": {"type": "number"},
                                   "unit": {"type": "string", "enum": list(SIZE_UNITS)}, "quote": q}}},
                "counts": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["what", "value", "quote"],
                    "properties": {"what": {"type": "string", "enum": list(COUNTS)}, "value": {"type": "number"},
                                   "quote": q}}},
                "layers": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["what", "value", "unit", "quote"],
                    "properties": {"what": {"type": "string", "enum": list(LAYERS)}, "value": {"type": "number"},
                                   "unit": {"type": "string", "enum": [*UNITS_MM, "none"]}, "quote": q}}},
                "physics": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["what", "value", "unit", "quote"],
                    "properties": {"what": {"type": "string", "enum": list(PHYSICS)}, "value": {"type": "number"},
                                   "unit": {"type": "string", "enum": [*UNITS_MM, *SPEEDS, "m2/s", "none"]},
                                   "quote": q}}},
                "local": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["where", "what", "value", "unit", "quote"],
                    "properties": {"where": {"type": "string"}, "what": {"type": "string", "enum": list(LOCAL)},
                                   "value": {"type": "number"},
                                   "unit": {"type": "string", "enum": [*UNITS_MM, "none"]}, "quote": q}}},
                "element_kind": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["what", "value", "quote"],
                    "properties": {"what": {"type": "string", "enum": list(KINDS)}, "value": {"type": "number"},
                                   "quote": q}}},
                "limits": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["measure", "shape", "direction", "target", "allowed_percent", "outer", "has_outer",
                                 "quote"],
                    "properties": {"measure": {"type": "string", "enum": list(MEASURES)},
                                   "shape": {"type": "string", "enum": list(SHAPES)},
                                   "direction": {"type": "string", "enum": ["max", "min"]},
                                   "target": {"type": "number"}, "allowed_percent": {"type": "number"},
                                   "outer": {"type": "number"}, "has_outer": {"type": "boolean"}, "quote": q}}},
                "other": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["quote", "kind"],
                    "properties": {"quote": q, "kind": {"type": "string", "enum": list(OTHER_KINDS)}}}},
                # NOTE-13: ONE generic output for every control the registry declares (contracts/mesh_controls)
                "controls": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["key", "value", "choice", "unit", "where", "strict", "quote"],
                    "properties": {"key": {"type": "string", "enum": [c.key for c in _MC.read_by_reader()]},
                                   "value": {"type": "number"},
                                   "choice": {"type": "string", "enum": sorted({"", *(x for c in _MC.read_by_reader()
                                                                                       for x in c.choices)})},
                                   "unit": {"type": "string", "enum": [*UNITS_MM, "none"]},
                                   "where": {"type": "string"}, "strict": {"type": "boolean"}, "quote": q}}},
                # NOTE-14: how strict a limit, a group of them or all of them is, in the user's words
                "strictness": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["target", "strictness", "quote"],
                    "properties": {"target": {"type": "string", "enum": list(_STRICT_TARGETS)},
                                   "strictness": {"type": "string", "enum": list(STRICTNESS)}, "quote": q}}},
                # STD-5: which kinds of mesh a saved standard (and each line that differs from it) speaks to
                "applies_to": {
                    "type": "object", "additionalProperties": False, "required": ["whole", "lines"],
                    "properties": {
                        "whole": {"type": "array", "items": {"type": "string", "enum": list(MESH_KINDS)}},
                        "lines": {"type": "array", "items": {
                            "type": "object", "additionalProperties": False, "required": ["kinds", "quote"],
                            "properties": {"kinds": {"type": "array",
                                                     "items": {"type": "string", "enum": list(MESH_KINDS)}},
                                           "quote": q}}}}},
            }}}}


def notes_text(state: Mapping) -> str:
    """THE USER'S OWN WORDS, and only those (NOTE-7): what they typed in the notes box and their own chat messages
    as kept, word for word (cad/part_words.notes_text, contracts/user_notes.own_notes). Never the intake's summary
    of the request (request_txt, a model's rewrite: on a shell run it read "Generate a quadratic tetrahedral
    structural mesh ...", and was told back to the user as a note "not applied"), the geometry declaration, the
    confirmation card or any text the application wrote - so a "Not applied" line can only ever quote the user."""
    from meshpipeline.cad.part_words import notes_text as _words

    return _words(state)


def wanted(state: Mapping) -> bool:
    """NOTE-9: asked only when the user left words to read."""
    return bool(notes_text(state).strip())


def sees_pictures() -> bool:
    """Whether this step's model route declares vision (NOTE-16): only then is it shown the user's pictures."""
    from meshpipeline.agents.builder.settings import BUILDER_ROUTE
    from meshpipeline.contracts.model_routing import Capability
    return Capability.MULTIMODAL in BUILDER_ROUTE.required_capabilities


def messages_for(state: Mapping, *, route: str = "", vision: bool = False) -> list[dict]:
    """What the model is shown, as plain data in a fixed order (the decision cache keys the round by it). With
    `vision` (the route sees pictures), the user's own pictures follow the words, each after a line naming its
    note (contracts/user_pictures; blocking - the store); without, the request is exactly as before."""
    from meshpipeline.contracts.user_notes import own_notes, prompt_block

    s = state or {}
    notes = own_notes(s.get("user_notes") or [])
    shown = {"mesh_for": route,
             "user_notes": prompt_block(notes, consumer="mesh_requirements", limit=MAX_CHARS)}
    text = json.dumps(shown, sort_keys=True, separators=(",", ":"))
    pictures: list[dict] = []
    if vision:
        from meshpipeline.contracts.user_pictures import content_parts
        pictures = content_parts(notes, s.get("session_id"))
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": [{"type": "text", "text": text}, *pictures] if pictures else text}]


# #
# the answer, checked (NOTE-7)
# #

_DASHES = re.compile(r"[‐-―−]")
_NUM = re.compile(r"(?<![\w.])(?:\d+(?:[.,]\d+)?|\.\d+)")
#: numbers people write as words, for the "every number is in the quote" check
_WORDS = {"zero": 0.0, "no": 0.0, "half": 0.5, "quarter": 0.25, "one": 1.0, "two": 2.0, "twice": 2.0, "double": 2.0,
          "three": 3.0, "four": 4.0, "five": 5.0, "six": 6.0, "seven": 7.0, "eight": 8.0, "nine": 9.0, "ten": 10.0,
          "twelve": 12.0, "fifteen": 15.0, "twenty": 20.0, "thirty": 30.0, "forty": 40.0, "fifty": 50.0,
          "sixty": 60.0, "ninety": 90.0, "hundred": 100.0}


#: NOTE-54: the number words that say a share of a size already there, never a size of their own
_RELATIVE_WORDS = re.compile(r"\b(?:half|quarter|twice|double)\b", re.I)


def _relative_only(value: float, quote: str) -> bool:
    """NOTE-54: a size read off a share word alone ("about half the size there" -> 0.5) - no digit in the words is that
    number. Pure."""
    q = str(quote or "")
    if not _RELATIVE_WORDS.search(q):
        return False
    digits = [float(m.group(0).replace(",", ".")) for m in _NUM.finditer(q)]
    return not any(abs(d - float(value)) <= 1e-9 * max(1.0, abs(d)) for d in digits)


def _norm(text: str) -> str:
    t = _DASHES.sub("-", str(text or "")).replace("×", "x").replace("’", "'")
    return " ".join(t.casefold().split())


def _squash(text: str) -> str:
    return re.sub(r"[^\w.]+", "", _norm(text)).replace("_", "")


_FRACTION = re.compile(r"(?<![\w./])(\d+)\s*/\s*(\d+)(?![\w./])")
#: a length unit written right after a number, as people write it -> the unit this step converts
_UNIT_AFTER = {"mm": "mm", "millimetres": "mm", "millimeters": "mm", "millimetre": "mm", "millimeter": "mm",
               "cm": "cm", "um": "um", "µm": "um", "μm": "um", "microns": "um", "micron": "um",
               "inches": "in", "inch": "in", '"': "in", "”": "in", "metres": "m", "meters": "m"}
#: ("in" and "m" are words too - "10 in the flange" - so those two are the model's to read, never read off here)


def _unit_beside(value: float, quote: str) -> str | None:
    """The length unit the user wrote right after `value` in their own words ("0.4 in", "3/8 inch", "10mm"), or
    None when none is written there. The user's unit, never the model's guess."""
    t = _DASHES.sub("-", str(quote or "")).casefold()
    for m in re.finditer(r"(?<![\w.])(\d+\s*/\s*\d+|\d+(?:[.,]\d+)?|\.\d+)[\s-]*([a-zµμ]+|[\"”])?", t):
        raw = m.group(1)
        if "/" in raw:
            a, b = raw.split("/")
            num = float(a) / float(b) if float(b) else None
        else:
            num = float(raw.replace(",", "."))
        if num is None or abs(num - value) > 1e-9 * max(1.0, abs(value)):
            continue
        unit = _UNIT_AFTER.get(m.group(2) or "")
        if unit:
            return unit
    return None


#: a number in scientific notation as people write it: 1e-5, 2.5E6, 1x10^-5, 1×10-5, 1*10^6
_SCI = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?|\.\d+)\s*(?:[eE]|[x*]\s*10\s*\^?|\*\*)\s*([-+]?\d+)(?![\w.])")
#: a count's multiplier written after its number ("8 million", "500k", "2.5M cells", "3 mio")
_COUNT = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?|\.\d+)\s*(k|thousand|m|mio|mn|mln|million|millions|millionen|millones|"
                    r"millón|millon|milioni|milione|milhões|milhoes|b|bn|billion|万|億)?(?![a-zà-ÿ])", re.I)
_MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mio": 1e6, "mn": 1e6, "mln": 1e6, "million": 1e6, "millions": 1e6,
         "millionen": 1e6, "millones": 1e6, "millón": 1e6, "millon": 1e6, "milioni": 1e6, "milione": 1e6,
         "milhões": 1e6, "milhoes": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9, "万": 1e4, "億": 1e8}


def _sci(text: str) -> list[float]:
    t = _DASHES.sub("-", str(text or "")).replace("×", "x")
    out = []
    for a, e in _SCI.findall(t):
        try:
            out.append(float(a) * 10.0 ** int(e))
        except (ValueError, OverflowError):
            continue
    return out


def _counts(text: str) -> list[float]:
    """The counts written in the user's words, with their multipliers and thousands marks ("8 million", "500k",
    "8,000,000", "2.5M", "1e6")."""
    t = re.sub(r"(?<=\d)[,' _](?=\d{3}(?!\d))", "", _DASHES.sub("-", str(text or "")))
    out = [float(n.replace(",", ".")) * _MULT.get(m.casefold(), 1.0) for n, m in _COUNT.findall(t)]
    return out + _sci(t) + _numbers(t)


def _numbers(text: str) -> list[float]:
    t = _DASHES.sub("-", str(text or ""))
    # a fraction is its value ("3/8 inch" is 0.375, and neither 3 nor 8)
    out = [float(a) / float(b) for a, b in _FRACTION.findall(t) if float(b)]
    out += _sci(t)
    t = _FRACTION.sub(" ", t)
    out += [float(m.replace(",", ".")) for m in _NUM.findall(t)]
    # "4,5" may be the European 4.5 or a list "4, 5": both readings count as written
    for m in re.findall(r"(?<![\w.])(\d+),(\d+)(?![\w.])", t):
        out += [float(m[0]), float(m[1])]
    out += [v for w, v in _WORDS.items() if re.search(rf"\b{w}\b", t.casefold())]
    return out


def _in_quote(value: float, numbers: list[float]) -> bool:
    return any(abs(value - n) <= 1e-9 * max(1.0, abs(n)) for n in numbers)


def _quoted(quote: str, said: str, said_squashed: str) -> bool:
    """Whether the quote is the user's own words: found in the notes as written (spacing and case aside), or
    letter for letter once punctuation is set aside."""
    q = _norm(quote)
    return bool(q) and (q in said or (len(_squash(quote)) >= 4 and _squash(quote) in said_squashed))


#: a quote this close to a line or sentence of the notes is read as that line (a model that copies a long line
#: can slip a character); the entry is then checked against the USER's line, never the model's copy
QUOTE_ALIKE = 0.9


def _locate(quote: str, notes: str) -> str | None:
    """The user's own line, sentence or clause nearest the quote, when it is at least QUOTE_ALIKE like it."""
    from difflib import SequenceMatcher

    q = _norm(quote)
    if len(q) < 6:
        return None
    best, score = None, QUOTE_ALIKE
    for piece in re.split(r"\n+|(?<=[.!?;。；])\s*", str(notes or "")):
        piece = " ".join(piece.split())
        if not piece:
            continue
        r = SequenceMatcher(None, q, _norm(piece), autojunk=False).ratio()
        if r >= score:
            best, score = piece, r
    return best


#: words that make a left-over clause one about the mesh (NOTE-8's floor) - "cell", "mesh", "size" and "patch" too
#: (NOTE-12: "keep the wake cells uniform", left in no field by the model, was told nothing)
_MESH_WORDS = re.compile(r"\b(?:elements?|nodes?|quads?|trias?|triangles?|tets?|tetrahedr\w+|hex\w*|"
                         r"layers?|refine\w*|coarse\w*|jacobian|warp\w*|aspect|skew\w*|taper|washers?|"
                         r"cells?|mesh|sizes?|patch(?:es)?)\b", re.I)
#: NOTE-12: words that make a left-over clause an ask AROUND the mesh - the files, their units and numbering, the
#: run's time or cost, the user's data - told as "not a mesh setting" with what to do instead
_AROUND_WORDS = re.compile(r"\b(?:export\w*|files?|formats?|decks?|units?|fluent|openfoam|nastran|abaqus|ansys|"
                           r"calculix|cgns|ls-?dyna|optistruct|star-?ccm\+?|su2|numbering|ids?|offsets?|minutes?|"
                           r"hours?|cost|credits?|price|delete|erase|confidential|nda)\b", re.I)


#: NOTE-12: WHAT TO DO INSTEAD, for an ask that is not a mesh setting - the first that fits, in this order (a file's
#: units before its format: "export to Fluent in mm" is about the units)
_NOT_MESH_HINTS: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"\b(?:delete|remove|erase|wipe)\b.*\b(?:files?|cad|models?|uploads?|data|geometry)\b", re.I),
     "deleting one file on request is not offered yet"),
    (re.compile(r"\b(?:train\w*|confidential|nda|privacy)\b", re.I),
     "how your data is kept is set for your whole organisation, not run by run"),
    (re.compile(r"\b(?:cost|credits?|price|spend\w*|dollars?|euros?|pounds)\b|[$€£]\s*\d", re.I),
     "a cost limit is not a setting yet; the run costs what the mesh needs"),
    (re.compile(r"\b(?:minutes?|hours?|mins?|hrs?|seconds?|deadline)\b", re.I),
     "a time limit is not a setting yet; the run takes as long as the mesh needs"),
    (re.compile(r"\b(?:ids?|numbering)\b|\b(?:node|element|cell|grid)s?\b.*\b(?:numbers?|offset|start\w*)\b", re.I),
     "node and element numbers start at 1; an offset is not a setting yet"),
    (re.compile(r"\b(?:mm|millimet\w+|cm|centimet\w+|metres?|meters?|inch\w*|units?)\b", re.I),
     "every file we write is in metres and says so"),
    (re.compile(r"\b(?:cgns|ls-?dyna|optistruct|star-?ccm\+?|su2|exodus|med|unv|radioss|\.k)\b", re.I),
     "we do not write that format yet; the formats we write are offered at download"),
    (re.compile(r"\b(?:export\w*|files?|formats?|decks?|fluent|openfoam|nastran|abaqus|ansys|calculix|bdf|inp|cdb|"
                r"ensight|solver)\b", re.I),
     "every solver file we write comes with the mesh; pick the one you want at download"),
    (re.compile(r"\b(?:load\w*|forces?|pressure|supports?|fixed|clamp\w*|constrain\w*|materials?|steel|alumin\w*|"
                r"modulus|densit\w*|temperature|heat|inlet|outlet|velocity|speed|turbulen\w*|k-?omega|k-?epsilon|"
                r"sst|wall functions?|boundary conditions?|reynolds|viscosit\w*)\b", re.I),
     "it is a setting of your solver, not of the mesh: set it there (every face is a named group in the files)"),
)
#: ...and when none fits
NOT_MESH_DEFAULT = "it asks nothing of the mesh, so the mesh does not change for it"


def _notes_unit(text: str, stated: str) -> bool:
    """Whether a line only gives the unit of the notes' own numbers ("Units: mm", "all dimensions in inches"), read as
    stated_unit - never an ask about the files' units."""
    return (stated in UNITS_MM and bool(re.search(r"\b(?:units?|dimensions?|lengths?|numbers?)\b", str(text), re.I))
            and not re.search(r"\b(?:export\w*|files?|decks?|writ\w*|output\w*|deliver\w*)\b", str(text), re.I))


def instead_for(quote: str) -> str:
    """NOTE-12: what the user can do instead, for an ask that is not a mesh setting (_NOT_MESH_HINTS)."""
    for rx, said in _NOT_MESH_HINTS:
        if rx.search(str(quote or "")):
            return said
    return NOT_MESH_DEFAULT
#: ... but a clause about WHAT to mesh the part as (shell or solid, FEA or CFD, the analysis) is another reader's
#: (SHSTAGE, the purpose map), never a setting left out: "FEA shell mesh of this part" is not told as not applied
_MESH_AS = re.compile(r"\b(?:shell|mid-?surface|solid|fea|cfd|structural|static|modal|buckling|analysis)\b", re.I)
_MARKER = re.compile(r"^(?:\[n\d+\]\s*\(.*\)|<<<|>>>|\.\.\. \(cut here.*)$")


def _left_over(notes: str, quotes: list[str], *, words: re.Pattern = _MESH_WORDS, least: int = 4) -> list[str]:
    """The clauses of the user's words that no quote of the reading covers and that speak of the mesh (`words`) - at
    least `least` words, as written. The model is told to list everything; this holds it to that."""
    text = "\n".join(line for line in str(notes or "").splitlines() if not _MARKER.match(line.strip()))
    mask = bytearray(len(text))
    for q in sorted({" ".join(str(q).split()) for q in quotes if str(q).strip()}, key=len, reverse=True):
        pattern = r"\s+".join(re.escape(w) for w in q.split())
        for m in re.finditer(pattern, text, re.I):
            mask[m.start():m.end()] = b"\x01" * (m.end() - m.start())
    out, start = [], None
    runs = []
    for i in range(len(text) + 1):
        free = i < len(text) and not mask[i] and text[i] != "\n"
        if free and start is None:
            start = i
        elif not free and start is not None:
            runs.append(text[start:i])
            start = None
    for run in runs:
        for piece in re.split(r"[.;!?。；]+\s+|[.;!?。；]+$", run):
            piece = re.sub(r"^(?:[\s,:\-–]+|(?:but|and|also|then)\b)+", "", piece.strip(), flags=re.I).strip(" ,:-–")
            if (len(piece.split()) >= least and words.search(piece) and not _MESH_AS.search(piece)
                    and piece not in out):
                out.append(piece[:400])
    return out


#: THE VALUE BEING REPLACED (NOTE-7): "3 prism layers instead of 8", "3 layers, not 8", "2 mm rather than 5 mm", "in
#: place of 8", "replacing the 8" - the number after these words is the one the user is changing, never a second
#: request. Founder's run, 14 Nov: "3 prism layers instead of 8" was read as two layer counts and the 8 told back as
#: "a second layer count". "from N to M" is read by _FROM_TO: a change, or a range.
_REPLACED = re.compile(
    r"\b(?:instead\s+of|rather\s+than|in\s+place\s+of|replacing|not)\s+(?:the\s+|a\s+|an\s+|your\s+|our\s+)?"
    r"(?:(?:current|planned|proposed|suggested|default|usual|old|original|earlier)\s+)?"
    r"(\d+(?:[.,]\d+)?\s*(?:k|thousand|m|mio|mn|million|millions)?)(?![\w.])", re.I)
_AMOUNT = r"\d+(?:[.,]\d+)?\s*(?:k|thousand|m|mio|mn|million|millions)?"
#: "from N to M": N is the value being replaced only when the words CHANGE something ("change the layers from 8 to
#: 3", "go from 8 mm to 3 mm", "bring it down from 10 to 4") or the value goes down ("from 8 to 3 layers" - a range
#: is written low to high). "element sizes from 2 to 5 mm" or "cells ranging from 2 to 5 mm" is a RANGE: both ends
#: are asked for (review on #465: the 2 mm minimum was thrown away as an old value).
_FROM_TO = re.compile(rf"\bfrom\s+({_AMOUNT})\s+(?:[a-z]+\s+){{0,2}}?to\s+({_AMOUNT})(?![\w.])", re.I)
#: the words that make "from N to M" a change - a verb that moves a setting, or a direction it moves in
_CHANGE_WORDS = frozenset("""
    change changed changes changing go goes going went move moved moving switch switched switching reduce reduced
    reducing increase increased increasing decrease decreased decreasing drop dropped dropping raise raised raising
    lower lowered lowering bump bumped cut cutting bring brought take took adjust adjusted update updated modify
    modified alter altered up down back
    """.split())
#: ...and the words that make it a range whatever comes before them ("change the sizes to range from 2 to 5 mm")
_RANGE_WORDS = frozenset("range ranges ranging ranged vary varies varying varied anywhere span spans spanning "
                         "grade graded grading".split())


def _from_to_replaced(text: str, m: re.Match) -> list[float]:
    """The replaced value of one "from N to M", or [] when the words give a range (_FROM_TO)."""
    clause = re.split(r"[.;:!?\n]|,\s", text[:m.start()])[-1]
    before = re.findall(r"[a-z]+", clause.casefold())
    if before and before[-1] in _RANGE_WORDS:
        return []
    old, new = _counts(m.group(1)), _counts(m.group(2))
    goes_down = bool(old and new) and old[0] > new[0]
    if any(w in _CHANGE_WORDS for w in before) or goes_down:
        return old
    return []


def replaced_numbers(quote: str) -> list[float]:
    """The numbers the user's words name as the value being replaced (_REPLACED, and "from N to M" when it is a
    change), as written and with a count's multiplier ("instead of 8 million" is both 8 and 8,000,000): an entry of
    one of these is not a request. Both ends of a range are requests."""
    text = _DASHES.sub("-", str(quote or ""))
    out: list[float] = []
    for m in _REPLACED.finditer(text):
        out += _counts(m.group(1) or "")
    for m in _FROM_TO.finditer(text):
        out += _from_to_replaced(text, m)
    return out


#: THE WORDS A CLAUSE THAT ASKS NOTHING IS MADE OF (NOTE-8's floor): a yes, a verdict on what was proposed, and the
#: small words that hold them together. Founder's run, 14 Nov: "the rest looks good" was told back as "Not applied:
#: ... no mesh setting of ours matches it yet". A clause is a requirement only when it carries a quantity, a mesh term
#: or a word outside this closed vocabulary (a part, a place, a feature) - so this is the vocabulary of a clause, not
#: a list of phrases.
_FILLER_WORDS = frozenset("""
    a about all also am and any anything are as at be been but by can could did do does doing done else even every
    everything for from go going good great had has have here i i'd i'm id im in is it it's its just keep let let's
    lets like look looking looks me more my nice no nothing now of ok okay on only or other otherwise our perfect
    please really rest right same seem seems so sound sounds still sure than that that's thats the them then there
    these thing things this those to too us very was we well were what whatever which with yes yeah yep you your
    agree agreed approve approved fine correct cool lovely excellent awesome happy thanks thank cheers proceed
    continue carry ahead stay stays remain remains want wanted should would will can't cannot don't dont
    """.split())
#: ...and the words that make a clause about the mesh, whatever else it holds (wider than _MESH_WORDS, which only
#: decides which left-over words are told)
_MESH_TERMS = re.compile(r"\b(?:mesh\w*|cells?|elements?|nodes?|sizes?|sized|layers?|prism\w*|inflation|y\+|yplus|"
                         r"wall|walls|boundary|grid|resolution|resolve\w*|refine\w*|finer|coarser|coarse|detail\w*|"
                         r"quality|skew\w*|orthogonal\w*|aspect|jacobian|warp\w*|quads?|trias?|triangles?|tets?|hex\w*|"
                         r"gaps?|thickness|edges?|growth|count|budget)\b", re.I)
_NUMBER_WORDS = tuple(w for w in _WORDS if w != "no")
#: ...and A CALL FOR RESTRAINT about the mesh's size as a whole, with nothing to measure it by (NOTE-8's floor, a real
#: FEA run, 16 Nov: "try not to overdo it with the number of cells", beside "Aim for 800k", was told back as "Not
#: applied: ... no mesh setting of ours matches it yet"). Such a clause is made of the vocabulary above, the mesh's
#: size as a whole (_AMOUNT_WORDS) and words of moderation (_RESTRAINT_WORDS), with at least one of those. A clause
#: that names a number, a part, a place, a feature or any other mesh term ("sizes", "layers", "finer") or a plain
#: direction ("fewer", "more", "low") still asks something - this is a vocabulary, not a list of phrases.
_AMOUNT_WORDS = frozenset("cell cells element elements node nodes count counts number numbers amount total mesh meshes "
                          "budget".split())
_RESTRAINT_WORDS = frozenset("""
    not too overly overdo overdoes overdoing overdid overdone overboard crazy mad wild nuts insane silly excessive
    excessively extreme extremely huge enormous massive giant reasonable reasonably sensible sensibly sane moderate
    moderately modest manageable lot lots much many try trying tried careful mindful avoid light lean bloated
    """.split())


def _restraint(words: list[str]) -> bool:
    """Whether a clause's words only ask for restraint about the mesh's size as a whole (_RESTRAINT_WORDS)."""
    return (any(w in _RESTRAINT_WORDS for w in words)
            and all(w in _FILLER_WORDS or w in _RESTRAINT_WORDS or w in _AMOUNT_WORDS for w in words))


def asks_nothing(text: str) -> bool:
    """Whether a clause of the user's words asks nothing of the mesh: no quantity (a digit or a number written as a
    word), and either no mesh term with every word of it from the vocabulary a yes or a verdict is made of
    (_FILLER_WORDS) - "the rest looks good", "yes that's right", "looks good" - or only a call for restraint about the
    mesh's size as a whole (_restraint) - "try not to overdo it with the number of cells". A whole quote asks nothing
    when each of its clauses does."""
    t = _norm(text).replace("’", "'")
    clauses = [c for c in re.split(r"[,.;:!?()]+|\s+-\s+|\b(?:and|but)\b", t) if c.strip()]
    if not clauses:
        return False
    for c in clauses:
        if re.search(r"\d", c) or any(re.search(rf"\b{w}\b", c) for w in _NUMBER_WORDS):
            return False
        words = re.findall(r"[a-z][a-z']*", c)
        if not words:
            return False
        if not _MESH_TERMS.search(c) and all(w in _FILLER_WORDS for w in words):
            continue
        if _opener(words):
            continue
        if not _restraint(words):
            return False
    return True


#: NOTE-8 / NOTE-xx: the words of a sentence's OPENING about the mesh as a whole, cut from what it asked ("I want the
#: mesh to be" from "I want the mesh to be fine around all the edges": told back as "Not applied: ..." on 3 Dec) -
#: never a word that asks something itself ("fine", "more", "good" are not here)
_OPENER_WORDS = frozenset("""
    i i'd id i'm im we we'd want wanted would like need needs needed the a an my our this that it its for to be is
    please so mesh meshes meshed meshing make made let let's lets should could can will just
    """.split())


def _opener(words: list[str]) -> bool:
    """Whether a clause is only the opening of a sentence about the mesh ("I want the mesh to be", "make the mesh",
    "for this mesh") - the mesh named, nothing asked of it."""
    return any(w.startswith("mesh") for w in words) and all(w in _OPENER_WORDS for w in words)


#: "no triangles", "without quads", "avoid trias": the user's words say which kind is NOT wanted
_NO_KIND = re.compile(r"\b(?:no|without|avoid|zero|never|not)\s+(?:\w+\s+){0,2}?(tri\w*|quad\w*)", re.I)


def _kind_said(what: str, quote: str) -> str:
    """The element kind the user's words say, when they name one they do NOT want: "no triangles" is quads only
    and "no quads" triangles only, whatever the model read (it read "no triangles" as triangles only on 3 of 10
    tries). NOTE-28: words that PREFER quads ("mostly quads", "use triangles where they fit better") are quads -
    never triangles only, whatever the model read. Any other entry is left as read."""
    if what in ("quads_only", "triangles_only") and prefers_quads(quote):
        return "quads_only"
    m = _NO_KIND.search(str(quote or ""))
    if m is None or what not in ("quads_only", "triangles_only"):
        return what
    return "quads_only" if m.group(1).lower().startswith("tri") else "triangles_only"


#: NOTE-11: THE FEW FIXED PHRASES THAT NAME A SHELL'S ELEMENT KIND in anyone's words - "triangles only", "tria mesh",
#: "tri mesh", "all quads", "no triangles", "Shell elements: triangles", "use triangles for shells". The stage's
#: control starts on what they say (application/shell_elements), and the reading takes one the model left in no field
#: (_kind_by_words). A share of triangles ("at most 5% trias") is the model's to read: it carries a number.
_TRIA = r"(?:triangles?|triangular|trias?|tris?)"
_QUAD = r"(?:quads?|quadrilaterals?)"
_SAID_TRIANGLES = re.compile(
    rf"\b(?:{_TRIA}\s+(?:elements?\s+|mesh\s+)?only|only\s+{_TRIA}|all[- ]{_TRIA}|(?:tria|tri|triangle|triangular)\s+"
    rf"(?:shell\s+)?mesh(?:es|ing)?|no\s+{_QUAD}|without\s+{_QUAD}|avoid\s+{_QUAD}|"
    rf"(?:shell\s+)?elements?\s*(?:[:=]|are|as)\s*{_TRIA}|use\s+{_TRIA})\b", re.I)
_SAID_QUADS = re.compile(
    rf"\b(?:{_QUAD}\s+(?:elements?\s+|mesh\s+)?only|only\s+{_QUAD}|all[- ]{_QUAD}|pure\s+{_QUAD}|no\s+{_TRIA}|"
    rf"without\s+{_TRIA}|avoid\s+{_TRIA}|(?:shell\s+)?elements?\s*(?:[:=]|are|as)\s*{_QUAD}|use\s+(?:only\s+)?{_QUAD})\b",
    re.I)


RULE_NOMINAL = "NOTE-27"
#: NOTE-27: A SIZE NAMED AS THE ELEMENT SIZE FOR THE WHOLE MESH - "nominal element size", "target element size",
#: "average element size", "typical element length", "global mesh size" - is the global size, whatever field the model
#: put it in; with no bound word (min, max, shortest, ...) beside it
_NOMINAL = re.compile(r"\b(?:nominal|target|average|mean|typical|global|base|overall)\s+(?:(?:mesh|element|elem\.?|"
                      r"cell|shell)\s+)*(?:size|length)\b", re.I)
#: the names the rules read a global size from by themselves when the model read none: the less common ones (a
#: "global mesh size" the model reads; a reading the model got wrong stays nothing applied, said - NOTE-9)
_NOMINAL_RESCUE = re.compile(r"\b(?:nominal|target|average|mean|typical)\s+(?:(?:mesh|element|elem\.?|cell|shell)\s+)*"
                             r"(?:size|length)\b", re.I)
_BOUND_WORDS = re.compile(r"\b(?:min\w*|max\w*|shortest|longest|smallest|largest|least|most|at\s+least|at\s+most)\b"
                          r"|[<>≤≥]", re.I)
_NOMINAL_VALUE = re.compile(r"\s*[:=]?\s*(?:of\s+|is\s+|about\s+|around\s+|approx\w*\s+|~\s*)?(\d+(?:\.\d+)?|\.\d+)\s*"
                            r"(mm|millimet(?:er|re)s?|cm|m|in|inch(?:es)?|\"|um|µm|microns?)?(?![\w.])", re.I)
_NOMINAL_UNITS = {"millimeter": "mm", "millimetre": "mm", "millimeters": "mm", "millimetres": "mm", "inch": "in",
                  "inches": "in", '"': "in", "µm": "um", "micron": "um", "microns": "um"}


def _nominal_sizes(entries: list[dict], notes: str, taken: Sequence[str] = ()) -> list[dict]:
    """NOTE-7: the model's size entries with a size named as THE element size ("Nominal element size = 5 mm") read as
    the global size, whatever field the model gave it; and, when no entry is the global size, one read by the rules
    from the first line of the notes that names it with one number and that no other field read (`taken`: the quotes
    of a size in a place, a control, a count, layers). Every number is still checked against the quote."""
    out = []
    for e in entries:
        q = str(e.get("quote") or "")
        if (str(e.get("what")) in ("min_edge", "max_edge") and _NOMINAL.search(q) and not _BOUND_WORDS.search(q)
                and str(e.get("unit") or "") != "x_global"):
            e = {**e, "what": "global"}
        out.append(e)
    if any(str(e.get("what")) == "global" for e in out):
        return out
    for piece in re.split(r"\n+|(?<=[.!?;])\s+", str(notes or "")):
        piece = " ".join(piece.split())
        m = _NOMINAL_RESCUE.search(piece)
        if not m or _BOUND_WORDS.search(piece) or re.search(r"\bx\s*global|times\b", piece, re.I):
            continue
        if any(t and (_squash(t) in _squash(piece) or _squash(piece) in _squash(t)) for t in taken):
            continue
        v = _NOMINAL_VALUE.match(piece, m.end())
        if v is None:
            continue
        unit = (v.group(2) or "none").lower()
        unit = _NOMINAL_UNITS.get(unit, unit)
        if unit not in SIZE_UNITS:
            continue
        out.append({"what": "global", "value": float(v.group(1)), "unit": unit, "quote": piece[:400]})
        break
    return out


RULE_PREFERS_QUADS = "NOTE-28"
#: NOTE-28: THE WORDS THAT PREFER QUADS - quads as much as possible, a triangle where it fits better: "mostly
#: quads", "quad-dominant", "quads preferred", "quads where possible", "a few triangles", "triangles where needed /
#: where they fit better / where a quad can't be well shaped". Read as quads (the Quads choice), never triangles only
_PREFER_QUADS = re.compile(
    rf"\b(?:(?:mostly|mainly|largely|predominantly|primarily|preferably|ideally|prefer(?:red|ably)?)\s+(?:4[- ]node\s+)?"
    rf"{_QUAD}|{_QUAD}[- ]dominant|{_QUAD}\s+(?:are\s+)?(?:preferred|where(?:ver)?\s+possible|as\s+much\s+as\s+possible|"
    rf"mostly|first)|(?:a\s+few|some|occasional|fewest)\s+{_TRIA}|{_TRIA}\s+(?:only\s+)?(?:where|when|if)\s+(?:they(?:'re|\s+"
    rf"are)?\s+|it\s+is\s+|it's\s+)?(?:needed|necessary|required|unavoidable|better|fit|fits|fitting|suit|suits|"
    rf"appropriate|a\s+quad\s+(?:can(?:no|')?t|cannot|would|does(?:n't|\s+not)))\w*)", re.I)


def prefers_quads(text: str) -> bool:
    """NOTE-28: the words prefer quads, a triangle where it fits better (_PREFER_QUADS)."""
    return bool(_PREFER_QUADS.search(str(text or "")))


#: the words a preferred-quads row says (NOTE-28)
PREFERRED_WORDS = "shell elements: mostly quads, triangles where they fit better"


def kind_words(want: str, quote: str) -> str:
    """The words a shell element-kind row says: PREFERRED_WORDS for words that prefer quads - and (WORD-tmp8, S04-11)
    for any quads ask not held strictly, as the mesher holds it (shell_requirements.kind_of, SHMESH-87c): "5 mm quads"
    read "quads only, no triangles" and the mesh then rightly kept 14 triangles - else KIND_WORDS."""
    if want == "quads" and (prefers_quads(quote) or not _quads_held_strictly(quote)):
        return PREFERRED_WORDS
    return KIND_WORDS[want]


def _quads_held_strictly(quote: str) -> bool:
    from meshpipeline.engines.shell_requirements import QUADS_PREFERRED, STRICT_KIND
    return not QUADS_PREFERRED or bool(STRICT_KIND.search(str(quote or "")))


def kind_in_words(text: str) -> str:
    """NOTE-11: the shell element kind a piece of words names - "quads" (quads only, or quads preferred: NOTE-28),
    "triangles" or "" - the FIRST one written when it names both; words that prefer quads are quads."""
    t = str(text or "")
    if prefers_quads(t):
        return "quads"
    q, r = _SAID_QUADS.search(t), _SAID_TRIANGLES.search(t)
    if q and r:
        return "quads" if q.start() < r.start() else "triangles"
    return "quads" if q else "triangles" if r else ""


def _kind_by_words(notes: str) -> tuple[str, str] | None:
    """NOTE-11: (kind, the user's line) for the first line or sentence of the notes that names a shell element kind
    by the fixed phrases, a share of triangles aside; None with none."""
    for piece in re.split(r"\n+|(?<=[.!?;])\s+", str(notes or "")):
        piece = " ".join(piece.split())
        if not piece or "%" in piece or _MARKER.match(piece):
            continue
        got = kind_in_words(piece)
        if got:
            return got, piece[:400]
    return None


#: the words a shell element-kind row says (the settings page's "What we understood" shows them too)
KIND_WORDS = {"quads": "shell elements: quads only, no triangles", "triangles": "shell elements: triangles only"}


def _short(quote: str) -> str:
    """The user's words as told back: whole, on one line - never cut with "..." (CHAT-new3: a cut quote hid what was
    asked, and a reader of the line could not tell which of their words it meant)."""
    return " ".join(str(quote or "").split())


def _own_unit(unit: str, value: float) -> str:
    return "" if unit in ("mm", "x_global", "none") else f" ({_g(value)} {'inch' if unit == 'in' else unit})"


def _size_words(what: str, mm: float, multiple: float | None, unit: str, value: float, *, cells: bool = False) -> str:
    own = _own_unit(unit, value)
    tail = f" ({_g(multiple)} x the global size)" if multiple is not None else own
    if cells:
        # the flow route's words: a mesh of cells, sized by a cell's edge
        if what == "global":
            return f"cell size {_g(mm)} mm{tail}"
        if what == "min_edge":
            return f"no cell smaller than {_g(mm)} mm{tail}"
        if what == "max_edge":
            return f"no cell larger than {_g(mm)} mm{tail}"
        if what == "near_wall":
            return f"cells of {_g(mm)} mm at the walls{tail}"
        if what == "thickness":
            return f"wall thickness {_g(mm)} mm{tail}"
        return f"cell sizes grow by at most {_g(value)} from one cell to the next"
    if what == "global":
        return f"global element size {_g(mm)} mm{tail}"
    if what == "min_edge":
        return f"shortest element edge over {_g(mm)} mm{tail}"
    if what == "max_edge":
        return f"longest element edge under {_g(mm)} mm{tail}"
    if what == "thickness":
        return f"wall thickness {_g(mm)} mm{tail}"
    if what == "near_wall":
        return f"elements of {_g(mm)} mm at the walls{tail}"
    return f"sizes grow by at most {_g(value)} from one element to the next"


def _count_words(what: str, n: float, *, cells: bool = True) -> str:
    said, noun = _count(n), "cells" if cells else "elements"
    return {"target": f"about {said} {noun}", "ceiling": f"at most {said} {noun}",
            "floor": f"at least {said} {noun}"}[what]


def _count(n: float) -> str:
    """A cell count as people say it: 8 million, 2.5 million, 500,000."""
    n = float(n)
    if n >= 1e6:
        return f"{_g(n / 1e6)} million"
    return f"{int(round(n)):,}"


def _layer_words(what: str, value: float, mm: float | None = None, unit: str = "none") -> str:
    if what == "count":
        return "no boundary layers" if int(value) == 0 else (
            f"{int(value)} boundary layer{'' if int(value) == 1 else 's'}")
    if what == "first_height":
        return f"first boundary layer {_g(mm or 0.0)} mm thick{_own_unit(unit, value)}"
    if what == "total_thickness":
        return f"boundary layers {_g(mm or 0.0)} mm thick in all{_own_unit(unit, value)}"
    if what == "growth":
        return f"each boundary layer at most {_g(value)} times the one under it"
    return f"y+ estimate of about {_g(value)} at the walls"


def _local_words(where: str, what: str, mm: float | None, unit: str = "none", value: float = 0.0, *,
                 cells: bool = True) -> str:
    noun = "cells" if cells else "elements"
    at = "in" if re.search(r"\b(wake|gap|region|zone|box|volume)\b", where, re.I) else "at"
    if what == "size":
        return f"{noun} of {_g(mm or 0.0)} mm {at} {where}{_own_unit(unit, value)}"
    return f"{'finer' if what == 'finer' else 'coarser'} {noun} {at} {where}"


def limit_words(lim: Mapping, *, cells: bool = False) -> str:
    """One limit in plain words: "warpage under 15° (up to 1% of elements between 15° and 30°)" ("of cells" on the
    flow route)."""
    _d, _r, unit, name = MEASURES[str(lim["measure"])]
    shape = {"quad": "quad ", "tria": "triangle ", "tet": "tetrahedron ", "cell": "cell "}.get(str(lim.get("shape")), "")
    if name.startswith("cell ") and shape == "cell ":
        shape = ""
    of = "cells" if cells else "elements"
    side = "under" if lim["op"] == "<=" else "over"
    said = f"{shape}{name} {side} {_g(lim['target'])}{unit}"
    share, outer = float(lim.get("share") or 0.0), lim.get("outer")
    if share > 0 and outer is not None:
        lo, hi = sorted((float(lim["target"]), float(outer)))
        said += f" (up to {_g(100 * share)}% of {of} between {_g(lo)}{unit} and {_g(hi)}{unit})"
    elif share > 0:
        said += f" (up to {_g(100 * share)}% of {of} may be past it)"
    return said


def empty() -> dict:
    """The set with nothing asked (NOTE-9): every route runs exactly as it does with no notes. The flow fields
    (NOTE-10: `cells`, `layers`, `local`, the size at the walls) are filled on the flow route only."""
    return {"sizes": {"global_mm": None, "min_edge_mm": None, "max_edge_mm": None, "growth": None,
                      "thickness_mm": None, "near_wall_mm": None},
            "kind": {"shell": None, "tria_percent_max": None, "order": None},
            "cells": {"target": None, "ceiling": None, "floor": None},
            "layers": {"count": None, "first_mm": None, "total_mm": None, "growth": None, "y_plus": None},
            "local": [],
            # context for a y+, never a requirement (is_empty does not read it)
            "physics": {"velocity_ms": None, "length_m": None, "nu_m2s": None, "reynolds": None, "fluid": None},
            "limits": [], "rows": []}


def is_empty(req: Mapping | None) -> bool:
    """Whether a requirement set asks for nothing a route applies (None, {} or empty())."""
    r = req or {}
    return (not any(v is not None for v in (r.get("sizes") or {}).values())
            and not any(v is not None for v in (r.get("kind") or {}).values()) and not r.get("limits")
            and not any(v is not None for v in (r.get("cells") or {}).values())
            and not any(v is not None for v in (r.get("layers") or {}).values()) and not r.get("local")
            and not r.get("controls") and not r.get(WHOLE_CHANGE)
            # CFDREQ-64: boundary layers typed with faces picked
            and not r.get("layers_local"))


def check(arguments: str, notes: str, route: str = "") -> tuple[dict, list[str], list[str]]:
    """(the requirement set, what was dropped and why in plain words, what the user wrote about the mesh that
    fits no field). Never raises: an answer of any other shape gives an empty set, said. `route` "flow" fills the
    flow fields and says "cells" (NOTE-10); any other route keeps its own steps for a count and for sizes in a
    place, and a boundary layer or a size at the walls is told as not applied there."""
    try:
        return _check(arguments, notes, route=str(route or ""))
    except Exception as exc:  # noqa: BLE001 - a malformed answer is the model's, never the run's
        return empty(), [f"the reading did not fit the schema ({type(exc).__name__}): nothing applied"], []


# #
# NOTE-17: what is typed with faces picked on the model is for those faces
# #
RULE_PICKED = "NOTE-17"
#: words that say a size typed with a pick is for the whole mesh all the same
_WHOLE = re.compile(r"\b(?:global(?:ly)?|whole|overall|everywhere|entire|all\s+over|everything|rest\s+of|"
                    r"elsewhere|every\s*where\s+else|everything\s+else|the\s+rest)\b", re.I)


def picked_where(faces) -> str:
    """The place as the user saw it, in the face picker's own words: "the face you picked (the round face, Ø15 mm)";
    a face known only by its id is not named ("the face you picked")."""
    from meshpipeline.cad.part_words import face_said
    faces = list(faces or ())
    said = [w for w in (face_said(str(f.get("label") or "")) for f in faces) if w]
    head = "the face you picked" if len(faces) == 1 else f"the {len(faces)} faces you picked"
    return f"{head} ({'; '.join(said[:3])}{'; ...' if len(said) > 3 else ''})" if said else head


def spot_where(faces) -> str:
    """A spot marked by a click, as the user saw it: "the place you marked (on the curved face, 876 × 545 mm)"."""
    from meshpipeline.cad.part_words import face_said
    said = [w for w in (face_said(str(f.get("label") or "")) for f in faces or ()) if w]
    return f"the place you marked (on {said[0]})" if len(said) == 1 else "the place you marked"


def _is_spot(notes, ordinal: int) -> bool:
    from meshpipeline.contracts.user_notes import mark_of
    for n in notes or ():
        m = mark_of(n) if isinstance(n, Mapping) else None
        if m and int(m.get("ordinal") or 0) == ordinal:
            return not m.get("picked")
    return False


def _carrying(notes) -> list[tuple[str, list]]:
    # the note's own words and (NOTE-22) the earlier words its click answers
    from meshpipeline.contracts.user_notes import said
    return [(_squash(said(n)), list(n.get("faces") or ()))
            for n in notes or () if isinstance(n, Mapping) and n.get("faces")]


def _faces_in(carrying: list[tuple[str, list]], quote, notes=None) -> list | None:
    q = _squash(str(quote or ""))
    hit = next((f for text, f in carrying if len(q) >= 2 and q in text), None)
    if hit is not None or notes is None:
        return hit
    owner = owner_note(quote, notes)
    return list(owner.get("faces") or ()) if owner is not None else None


#: NOTE-34: a quote the reader paraphrased (a typo mended, two sentences joined, a word dropped) still belongs to the
#: note it was read from: the note with faces that holds this share of its words and every one of its numbers
OWNER_SHARE = 0.75
_TOKEN = re.compile(r"[a-z]{3,}|\d+(?:[.,]\d+)?")


def _tokens(text) -> set[str]:
    return {t.replace(",", ".") for t in _TOKEN.findall(str(text or "").lower())}


def owner_note(quote, notes) -> Mapping | None:
    """NOTE-34: the own note sent with faces picked that the reading's `quote` was read from - word for word, else the
    one holding OWNER_SHARE of its words and all its numbers (the reader mends typos and joins sentences: "selected"
    for "sslected" is still the pick's) - or None. Never a mark's note (scope_marks owns those). Pure."""
    from meshpipeline.contracts.user_notes import mark_of, said
    cands = [n for n in notes or () if isinstance(n, Mapping) and n.get("faces") and not mark_of(n)]
    q = _squash(str(quote or ""))
    hit = next((n for n in cands if len(q) >= 2 and q in _squash(said(n))), None)
    if hit is not None:
        return hit
    qt = _tokens(quote)
    nums = {t for t in qt if t[0].isdigit()}
    if len(qt) < 2:
        return None
    best, share = None, 0.0
    for n in cands:
        nt = _tokens(said(n))
        s = len(qt & nt) / len(qt)
        if nums <= nt and s > share:
            best, share = n, s
    return best if share >= OWNER_SHARE else None


def change_of(quote, notes) -> str:
    """VER-9: the finished run the own note whose words hold `quote` was asked on ("Request a change"), or ""."""
    from meshpipeline.contracts.user_notes import said
    q = _squash(str(quote or ""))
    return next((str(n.get("change_of") or "") for n in notes or ()
                 if isinstance(n, Mapping) and n.get("faces") and len(q) >= 2 and q in _squash(said(n))), "")


def faces_for(quote, notes) -> list | None:
    """NOTE-17: the faces picked with the own note whose words hold `quote` - the match bind_picks makes - or None.
    `notes` as bind_picks takes them."""
    return _faces_in(_carrying(notes), quote, notes)


#: VER-10: words that say ONLY THERE ("nowhere else", "just that", "only here") - they beat a whole-mesh word, so
#: "finer on this hole, NO where else, just that whole" (the owner's own words, "whole" for "hole") stays on the
#: picked faces and never spreads over the whole mesh
RULE_ONLY_THERE = "VER-10"
_ONLY_THERE = re.compile(r"\b(?:no\s*where\s+else|not?\s+(?:any\s*where|elsewhere)|nothing\s+else|only|just\s+"
                         r"(?:that|this|there|here|these|those|the\s+marked)|specifically)\b", re.I)


def flow_sizes_picked_faces(engine: str) -> bool:
    """NOTE-17: whether a FLOW engine sizes a picked face on its own triangles - snappyHexMesh and cfMesh do
    (engines/cfd_requirements.snappy_picked / cfmesh_picked, CFDREQ-34); the others tell it with the next best
    (VER-12 says so up front). VER-mark7: the body-fitted / hex-core engine too (engines/bodyfit/mark_sizing)."""
    return str(engine or "").strip().lower() in ("snappy", "cfmesh", "bodyfit")


#: NOTE-31: a whole-mesh word that only counts the user's own pick ("everything I've selected here", "all the faces I
#: picked", "all of these", "the whole selection") is THE PICK, never the whole mesh. dev, 11 Dec: "on everything ive
#: sslected here, mesh at 0.5mm" sent with 5 faces picked was read as the whole mesh for its "everything", the faces
#: were never tied to it, and the part came out at 0.5 mm everywhere (606,418 elements for a 5 mm ask). No number may
#: stand between the two words: "the whole part at 5 mm and these at 1 mm" is two asks, and stays so.
RULE_ALL_OF_THE_PICK = "NOTE-31"
_PICK_WORD = (r"(?:s+e?l+e?ct\w*|pick(?:ed|s)?|click(?:ed)?|chosen?|highlight(?:ed)?|marked|tagged|these|those|"
              r"selection)")
_ALL_OF_THE_PICK = re.compile(
    r"\b(?:every\s*thing|all|each|every|whole|entire)\b[^.;,\n\d]{0,40}?\b" + _PICK_WORD + r"\b"
    r"|\b(?:every\s*thing|all)\s+(?:(?:in|around|on)\s+)?here\b", re.I)


def says_whole_mesh(quote) -> bool:
    """Words that keep a size typed with a pick for the whole mesh all the same ("2 mm overall") - never when they
    also say only there (RULE_ONLY_THERE), and never when the whole-mesh word only counts the pick itself
    ("everything I've selected here", RULE_ALL_OF_THE_PICK)."""
    words = str(quote or "")
    return bool(_WHOLE.search(words)) and not _ONLY_THERE.search(words) and not _ALL_OF_THE_PICK.search(words)


#: NOTE-43 (11 Dec, F13): WORDS TYPED WITH A PICK THAT SIZE THE BODY the picked faces lie on - "this part at 3 mm",
#: "these two bodies", the body's own name ("the block") - the one way a size typed with faces picked reaches more than
#: those faces. Anything else typed with a pick ("all of these at 3mm") is for the faces only, on one part or many: the
#: bodies the faces lie on keep the whole mesh's size. Words naming faces ("this part's faces") stay the faces'.
RULE_BODY_WORDS = "NOTE-43"
_BODY_WORDS = re.compile(r"\b(?:th(?:is|at|ese|ose)|the|whole|entire|both|each|every|all(?:\s+of)?(?:\s+the)?)\s+"
                         r"(?:(?:whole|entire|two|three|four)\s+)?(?:parts?|bod(?:y|ies)|components?|solids?|pieces?)\b",
                         re.I)
_FACE_WORDS = re.compile(r"\b(?:faces?|surfaces?|sides?|areas?|regions?)\b", re.I)


def says_body(quote, names: Iterable[str] = ()) -> bool:
    """NOTE-43: whether words typed with faces picked size the BODY (RULE_BODY_WORDS): a body word, or one of the
    bodies' own names (`names`, "Y_Panel" read as "y panel"), and no face word. Pure."""
    words = _norm(str(quote or ""))
    if not words or _FACE_WORDS.search(words):
        return False
    if _BODY_WORDS.search(words):
        return True
    plain = " " + re.sub(r"[^\w]+", " ", words.replace("_", " ")) + " "
    for n in names or ():
        n = " ".join(re.sub(r"[^\w]+", " ", str(n or "").casefold().replace("_", " ")).split())
        if len(n) >= 3 and f" {n} " in plain:
            return True
    return False


def one_per_pick(req: dict) -> dict:
    """NOTE-43: one ask per pick - the reader may read "all of these at 3mm" sent with three faces picked as three
    asks, each bound to all three faces (F13, 11 Dec: the faces listed three times, three areas planned). A local
    entry with the same faces, kind and size as one before it is the same ask: dropped, with its row. In place."""
    if not isinstance(req, dict):
        return req
    seen: set = set()
    gone: set = set()
    kept = []
    for e in req.get("local") or []:
        if isinstance(e, Mapping) and e.get("faces") and not e.get("mark"):
            key = (tuple(sorted(str(f) for f in e["faces"])), str(e.get("what") or "size"),
                   None if e.get("mm") is None else round(float(e["mm"]), 9))
            if key in seen:
                gone.add(str(e.get("id")))
                continue
            seen.add(key)
        kept.append(e)
    if gone:
        req["local"] = kept
        req["rows"] = [r for r in req.get("rows") or [] if not (isinstance(r, Mapping) and r.get("field") == "local"
                                                                and str(r.get("id")) in gone)]
    return req


def picked_for(quote, notes) -> list | None:
    """NOTE-17, THE ONE RULE the run (bind_picks) and the checklist (application/part_matches.with_faces) both use:
    words in a note sent with faces picked are for those faces - whatever place the words name - unless they say
    the whole mesh. The faces, or None."""
    return None if says_whole_mesh(quote) else faces_for(quote, notes)


#: VER-mark16: the requirements' key for a step of the whole mesh's size asked on a delivered mesh (whole_change)
WHOLE_CHANGE = "whole_change"
#: ...the routes whose planners apply it (engines/fea_requirements.whole_sizes)
WHOLE_CHANGE_ROUTES = ("fea",)


def whole_change(req: dict, not_applied: list[str], notes) -> list[str]:
    """VER-mark16: a note asked on a delivered mesh ("Request a change") with no mark and no picked faces, whose words
    step the WHOLE mesh with no number ("make the mesh a bit finer overall"), is a requirement like any other: req
    gets {WHOLE_CHANGE: {scale, change_of, quote}} - the share of the size the last mesh had, every size of the plan
    scaled by it on the routes that read it (engines/fea_requirements.whole_sizes) - unless the reading already set a
    size for the whole mesh. The note's words are taken off `not_applied` (returned). In code, never the model."""
    from meshpipeline.application.mark_asks import whole_scale
    from meshpipeline.contracts.user_notes import mark_of, said
    if not isinstance(req, dict) or (req.get("sizes") or {}).get("global_mm") is not None:
        return list(not_applied or [])
    left = list(not_applied or [])
    for n in notes or ():
        if not isinstance(n, Mapping) or not n.get("change_of") or n.get("faces") or mark_of(n):
            continue
        words = said(n)
        f = whole_scale(words)
        if f is None:
            continue
        req[WHOLE_CHANGE] = {"scale": float(f), "change_of": str(n["change_of"]), "quote": words[:200]}
        w = _squash(words)
        left = [q for q in left if not (_squash(str(q)) and _squash(str(q)) in w)]
        # VER-mark20: "a bit" in "a bit finer overall" is the size of the step, not how strict a limit is - a reading
        # of it as a strictness made the result say "your note set no limit, so nothing in the mesh changed" beside
        # the change it made (dev, 10 Dec)
        req["strictness"] = [e for e in req.get("strictness") or []
                             if not (isinstance(e, Mapping) and quote_in(e.get("quote"), [w]))]
    return left


def bind_picks(req: dict, notes, *, cells: bool = False) -> dict:
    """NOTE-17: a size or a refinement typed in a note (or a chat message kept as one) sent with faces picked on the
    model is for THOSE faces (picked_for). A place entry gets the faces, whatever place its words name ("here", "the
    bore"); a global size typed with a pick becomes a size on those faces, never the global size; words that say the
    whole mesh are left as written. Done in code from the note that carries the faces - the model is never asked which face "here" is.
    `notes`: the user's own notes (contracts/user_notes.own_notes), each with its `faces` [{id, label, sig}]."""
    if isinstance(req, dict):
        scope_marks(req, notes, cells=cells)
    carrying = _carrying(notes)
    if not carrying or not isinstance(req, dict):
        return req

    def faces_of(quote, where: str = "") -> list | None:
        # NOTE-34: a place entry is the pick's unless ITS OWN place words say the whole mesh - a quote holding two asks
        # ("1 mm here and 5 mm on the rest of the part") is split by the reader's entries, never by the quote's words
        whole = says_whole_mesh(where) if str(where or "").strip() else says_whole_mesh(quote)
        return None if whole else _faces_in(carrying, quote, notes)

    def bind(e: dict, faces: list) -> None:
        # VER-mark24: a spot marked by a click is "the place you marked", never "the face you picked" (case 6, 10 Dec)
        where = spot_where(faces) if e.get("mark") and _is_spot(notes, int(e["mark"])) else picked_where(faces)
        # the signatures go with the ids: the run re-checks each face is still the one picked (cad/face_map.same_face)
        e.update(where=where, faces=[str(f.get("id")) for f in faces], labels=[str(f.get("label") or "") for f in faces],
                 sigs=[f.get("sig") for f in faces], rule=RULE_PICKED)
        for r in req.get("rows") or ():
            if r.get("id") == e.get("id"):
                r["field"] = "local"
                r["asked"] = _local_words(where, str(e.get("what") or "size"), e.get("mm"), cells=cells)

    req.setdefault("local", [])
    # RULE_MARK_BY_NUMBER: a mark's entry takes the faces on that mark's own note - never the first note whose words
    # hold its quote (two marks with the same words each keep their own faces)
    mark_notes = {int(m.get("ordinal") or 0): n for _t, n, m in _marked(notes)}
    for e in req["local"]:
        k = int(e.get("mark") or 0)
        if k in mark_notes:
            n = mark_notes[k]
            where = str(e.get("where") or "")
            whole = says_whole_mesh(where) if where.strip() else says_whole_mesh(e.get("quote"))
            faces = None if whole else (list(n.get("faces") or ()) or None)
            job = str(n.get("change_of") or "") if faces else ""
        else:
            faces = faces_of(e.get("quote"), str(e.get("where") or ""))
            job = change_of(e.get("quote"), notes) if faces else ""
        if faces:
            bind(e, faces)
            # VER-9: words asked on a delivered mesh ("Request a change") carry the run they were asked on
            if job:
                e["change_of"] = job
    sizes = req.get("sizes") or {}
    if sizes.get("global_mm") is not None:
        r = next((r for r in req.get("rows") or () if r.get("field") == "global"), None)
        faces = faces_of(r["quote"]) if r else None
        if faces and any(x.get("faces") and owner_note(x.get("quote"), notes) is owner_note(r["quote"], notes)
                         and x.get("mm") is not None and abs(float(x["mm"]) - float(sizes["global_mm"])) > 1e-9
                         for x in req["local"]):
            faces = None                 # NOTE-34: the same note's here-ask has its own size: this one is the rest
        if r and faces:
            e = {"id": r["id"], "where": "", "what": "size", "mm": float(sizes["global_mm"]), "quote": r["quote"]}
            sizes["global_mm"] = None
            req["local"].append(e)
            bind(e, faces)
    _picked_floor(req, notes, bind, cells=cells)
    _picked_kinds(req, notes, bind, cells=cells)
    return one_per_pick(req)


#: NOTE-34: ANYTHING TYPED WITH A PICK IS FOR THE PICK - a longest edge, a shortest edge, a quality limit, a growth
#: rate, elements through the wall, layers, the element order or kind - never the whole mesh. A longest edge there is
#: a size on those faces (the one thing the planners place on faces); the rest no mesher places on some faces only, so
#: it is NOT applied to the whole mesh either: told not met, with the way on. Only words that point at the pick count
#: ("here", "these", "the selected faces", "this hole") - "growth 1.2" typed beside a pick stays the whole mesh's.
RULE_PICK_OWNS_ALL = "NOTE-34"
_POINTS_AT_PICK = re.compile(
    r"\b(?:here|these|those|s+e?l+e?ct\w*|pick(?:ed|s)?|click(?:ed)?|highlight\w*|"
    r"this\s+(?:face|area|region|spot|edge|hole|fillet|bore|surface|wall|corner|place|feature|part))\b", re.I)
#: the field of a row so moved: what it was, never applied anywhere (engines/*_requirements report it, unplaced_row)
NOT_PLACED = "not_placed:"
NOT_PLACED_WHY = ("this mesh cannot set that on some faces only, so it was not applied - and not applied to the whole "
                  "mesh either; say it for the whole mesh to have it everywhere")


def _unset(req: dict, row: Mapping) -> bool:
    """Take the setting of one row off the whole mesh; False when the row is no such setting."""
    f, rid = str(row.get("field") or ""), row.get("id")
    sizes, kind, layers = req.get("sizes") or {}, req.get("kind") or {}, req.get("layers") or {}
    if f in ("min_edge", "growth", "near_wall"):
        key = {"min_edge": "min_edge_mm", "growth": "growth", "near_wall": "near_wall_mm"}[f]
        if sizes.get(key) is None:
            return False
        sizes[key] = None
    elif f.startswith("limit:"):
        req["limits"] = [x for x in req.get("limits") or [] if not (isinstance(x, Mapping) and x.get("id") == rid)]
    elif f.startswith("control:"):
        c = dict(req.get("controls") or {})
        if c.pop(f.split(":", 1)[1], None) is None:
            return False
        req["controls"] = c
    elif f in ("linear", "quadratic"):
        kind["order"] = None
    elif f in ("quads_only", "triangles_only"):
        kind["shell"] = None
    elif f == "max_triangle_percent":
        kind["tria_percent_max"] = None
    elif f.startswith("layers:"):
        key = f.split(":", 1)[1]
        key = {"first_height": "first_mm", "total": "total_mm"}.get(key, key)
        if layers.get(key) is None:
            return False
        layers[key] = None
    else:
        return False
    return True


def _picked_kinds(req: dict, notes, bind, *, cells: bool) -> None:
    """NOTE-34 (RULE_PICK_OWNS_ALL), after the sizes are bound. A flow mesh's own lanes are left as they are (a flow
    engine sizes picked faces itself, CFDREQ-34): this is the solid's and the shell's."""
    if cells:
        return
    sizes = req.get("sizes") or {}
    for r in list(req.get("rows") or ()):
        f, quote = str(r.get("field") or ""), str(r.get("quote") or "")
        if f in ("global", "local") or f.startswith(("cells:", NOT_PLACED)) or r.get("mark") or r.get("proposed"):
            continue
        if r.get("from", "notes") != "notes" or says_whole_mesh(quote) or not _POINTS_AT_PICK.search(quote):
            continue
        owner = owner_note(quote, notes)
        if owner is None:
            continue
        faces = list(owner.get("faces") or ())
        if f == "max_edge" and sizes.get("max_edge_mm") is not None:
            # the longest edge asked there: the size on those faces (an element at the size is at or under it)
            e = {"id": r["id"], "where": "", "what": "size", "mm": float(sizes["max_edge_mm"]), "quote": quote,
                 "rule": RULE_PICK_OWNS_ALL}
            sizes["max_edge_mm"] = None
            req.setdefault("local", []).append(e)
            bind(e, faces)
            # the row is the local entry's: measured on those faces, never as a cap on the whole mesh
            r["field"], r["rule"] = "local", RULE_PICK_OWNS_ALL
            r["asked"] = f"{str(r.get('asked') or quote).rstrip('.')} on {picked_where(faces)}"
            continue
        if _unset(req, r):
            r["asked"] = f"{str(r.get('asked') or quote).rstrip('.')} on {picked_where(faces)}"
            r["field"] = NOT_PLACED + f
            r["rule"] = RULE_PICK_OWNS_ALL


def unplaced_row(field: str) -> dict | None:
    """NOTE-34: the report row of an ask typed with a pick that no mesher places on some faces only: not met, why and
    the way on. None for any other field."""
    if not str(field or "").startswith(NOT_PLACED):
        return None
    return {"applied": False, "met": None, "delivered": f"not applied - {NOT_PLACED_WHY}"}


#: NOTE-32: one plain size typed with faces picked is a size on those faces whether or not the reading made an entry
#: of it - the pick is where, the number is what, and neither needs a model (the floor under the reading, as a mark's
#: typed ask is under it, VER-mark3)
RULE_PICKED_FLOOR = "NOTE-32"
_ONE_MM = re.compile(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*mm\b", re.I)


def plain_size_mm(text: str) -> float | None:
    """The one size in millimetres a short message holds and nothing else numeric ("mesh at 0.5mm", "1 mm on these
    too"); None for a range, two sizes, a count or no size."""
    text = str(text or "")
    sizes = _ONE_MM.findall(text)
    if len(sizes) != 1 or len(re.findall(r"\d+(?:[.,]\d+)?", text)) != 1:
        return None
    try:
        v = float(sizes[0].replace(",", "."))
    except ValueError:
        return None
    return v if v > 0 else None


def _picked_floor(req: dict, notes, bind, *, cells: bool) -> None:
    from meshpipeline.contracts.user_notes import mark_of, said
    for n in notes or ():
        if not isinstance(n, Mapping) or not n.get("faces") or mark_of(n):
            continue                     # (a mark's own ask has its own floor, scope_marks)
        words = said(n)
        text = _squash(words)
        if not text or says_whole_mesh(words):
            continue
        held = any(e.get("faces") and _squash(str(e.get("quote") or "")) and
                   (_squash(str(e.get("quote") or "")) in text) for e in req.get("local") or ())
        mm = plain_size_mm(str(n.get("text") or words))
        if held or mm is None:
            continue
        rid = f"p{len(req.get('local') or []) + 1}"
        e = {"id": rid, "where": "", "what": "size", "mm": mm, "quote": " ".join(str(words).split())[:300],
             "rule": RULE_PICKED_FLOOR}
        req["local"].append(e)
        req.setdefault("rows", []).append({"id": rid, "field": "local", "asked": "", "quote": e["quote"]})
        bind(e, list(n["faces"]))
        # the same words read as a size somewhere else on the whole mesh are the pick's now, not both
        sizes = req.get("sizes") or {}
        for key in ("global_mm", "min_edge_mm", "max_edge_mm"):
            if sizes.get(key) is not None and abs(float(sizes[key]) - mm) < 1e-9:
                row = next((r for r in req.get("rows") or () if r.get("id") != rid and
                            _squash(str(r.get("quote") or "")) and _squash(str(r.get("quote") or "")) in text and
                            str(r.get("field") or "") in ("global", "min_edge", "max_edge", key)), None)
                if row is not None:
                    sizes[key] = None
                    req["rows"] = [r for r in req["rows"] if r is not row]


#: VER-mark1 / VER-mark3: the words of a note made from ONE MARK speak to that mark only - a layer setting or a quality limit
#: read from them is the mark's (engines/mark_rework acts on it there), never the whole mesh's; and a size ask the mark
#: carries is always a place entry on the mark's faces, read or not by the model (the reading is a model; the mark's
#: typed ask is the floor under it)
RULE_MARK_SCOPE = "VER-mark3"
#: VER-mark36: A MARK'S ASK IS TIED BY ITS NUMBER, NEVER BY ITS WORDS. Each mark holds one place entry - from its own ask,
#: on the faces of its own note; what a reader read from a mark's words is folded into that entry. Two marks with the
#: same words ("coarser, about twice the size it had here" on two flat faces) each keep their own faces (dev, 14 Dec: a
#: 14-part assembly, four marks - the words matched mark 1 first, so marks 3 and 4's asks landed on marks 1 and 2's
#: faces, each three times, and marks 3 and 4 were never changed)
RULE_MARK_BY_NUMBER = "VER-mark36"
#: where a mark-scoped requirement goes: kept off the whole-mesh fields, for the mark's own step
MARK_LOCAL = "mark_local"
_LAYER_KEYS = {"count": "count", "first_height": "first_mm", "total_thickness": "total_mm", "growth": "growth",
               "y_plus": "y_plus"}


#: VER-mark13: a mark placed by a click is a SPOT, sized in its ball where the route can; a picked face is the face
RULE_SPOT = "VER-mark13"


def _spot_of(m: Mapping, words: str = "") -> dict:
    """VER-mark13: a mark placed by a click (no faces picked) is a SPOT - {"spot_m": [x, y, z, radius]} (metres), so a
    route that can size inside a ball changes the spot only, never the whole face it lies on; {} for picked faces.
    VER-mark35: "spot_along" when its finer / size ask runs ALONG THE EDGE through it (the reader's "along": "edge",
    else the words themselves: engines/fea_local_rework.along_edge) - a band along that edge, not a ball."""
    c, r = m.get("center_m"), m.get("radius_m")
    if m.get("picked") or not isinstance(c, (list, tuple)) or len(c) != 3 or not r:
        return {}
    try:
        out: dict = {"spot_m": [float(c[0]), float(c[1]), float(c[2]), float(r)]}
    except (TypeError, ValueError):
        return {}
    got = m.get("ask")
    ask: Mapping = got if isinstance(got, Mapping) else {}
    try:
        from meshpipeline.engines.fea_local_rework import along_edge
        if along_edge({"kind": ask.get("kind"), "along": ask.get("along"), "understood": ask.get("understood"),
                       "words": words or ask.get("words") or ""}):
            out["spot_along"] = True
    except Exception:  # noqa: BLE001 - not read: the spot, as before
        pass
    return out


def _marked(notes) -> list[tuple[str, dict, dict]]:
    from meshpipeline.contracts.user_notes import mark_of, said
    out = []
    for n in notes or ():
        m = mark_of(n) if isinstance(n, Mapping) else None
        if m:
            out.append((_squash(said(n)), dict(n), m))
    return out


def scope_marks(req: dict, notes, *, cells: bool = False) -> dict:
    """VER-mark3: the requirements read from a mark's own note kept to that mark. A `layers:*` or `limit:*` row whose
    quote is in a mark's words leaves the whole-mesh fields for `mark_local` ({id, field, quote, mark, faces, value |
    limit}); a place entry read from a mark's words carries the mark (`mark`, its `factor`); a mark whose ask is finer,
    coarser or a size and whose words the reading put in no place entry gets one (the mark's own ask, its words as
    the quote). Changes `req` in place; returns it."""
    marked = _marked(notes)
    if not marked:
        return req
    by_ordinal = {int(m.get("ordinal") or 0): (n, m) for _t, n, m in marked}

    def owners(quote) -> list[tuple[dict, dict]]:
        # every mark whose words hold the quote, in mark order (two marks may carry the very same words)
        q = _squash(str(quote or ""))
        if len(q) < 2:
            return []
        return [(n, m) for text, n, m in marked if q in text]

    def owner(x) -> tuple[dict, dict] | None:
        # RULE_MARK_BY_NUMBER: an entry that already carries its mark is that mark's; else the first mark whose words
        # hold the quote
        if isinstance(x, Mapping):
            k = int(x.get("mark") or 0)
            if k in by_ordinal:
                return by_ordinal[k]
            x = x.get("quote")
        got = owners(x)
        return got[0] if got else None

    def ordinal(m: Mapping) -> int:
        return int(m.get("ordinal") or 0)

    def choose(cands: list[tuple[dict, dict]], taken: set[int], e: Mapping | None = None) -> tuple[dict, dict]:
        # RULE_MARK_BY_NUMBER: of the marks whose words hold the quote, the first that has none of it yet - the one
        # whose own ask is the entry's direction first ("coarser" read from words two marks share goes to a mark asked
        # coarser) - else the first
        free = [(n, m) for n, m in cands if ordinal(m) not in taken]
        if e is not None and str(e.get("what") or "") in ("finer", "coarser"):
            same = [(n, m) for n, m in free if str((m.get("ask") or {}).get("kind") or "") == str(e.get("what"))]
            free = same or free
        return free[0] if free else cands[0]

    req.setdefault("local", [])
    scoped = req.setdefault(MARK_LOCAL, [])
    rows = req.get("rows") or []
    taken_rows: dict[str, set[int]] = {}
    for r in rows:
        field = str(r.get("field") or "")
        # a solid or shell mesh's quality pass (fea_mmg) works only around the elements past a limit, so a limit typed
        # at a mark stays one it aims at; only the flow route's step after the mesher (mark_rework) reads mark_local
        if not (field.startswith("layers:") or (cells and field.startswith("limit:"))):
            continue
        cands = owners(r.get("quote"))
        if not cands:
            continue
        took = taken_rows.setdefault(field, set())
        n, m = choose(cands, took)
        took.add(ordinal(m))
        e = {"id": r.get("id"), "field": field, "quote": r.get("quote"), "mark": int(m.get("ordinal") or 0),
             "faces": [str(f.get("id")) for f in n.get("faces") or ()], "rule": RULE_MARK_SCOPE}
        if field.startswith("layers:"):
            key = _LAYER_KEYS.get(field.split(":", 1)[1])
            lay = req.get("layers") or {}
            if key and lay.get(key) is not None:
                e["value"] = lay[key]
                lay[key] = None
        else:
            lims = req.get("limits") or []
            hit = next((x for x in lims if x.get("id") == r.get("id")), None)
            if hit is not None:
                e["limit"] = dict(hit)
                req["limits"] = [x for x in lims if x is not hit]
        r["field"] = MARK_LOCAL
        r["mark"] = e["mark"]
        scoped.append(e)
    unsized: list[dict] = []
    # RULE_MARK_BY_NUMBER: each mark holds ONE place entry - the first read from its own words; another read from the
    # same words with the same ask is that entry again (folded away with its row), never a second ask on the mark
    held: dict[int, dict] = {}
    folded: list[dict] = []
    for e in req["local"]:
        k0 = int(e.get("mark") or 0)
        cands = [by_ordinal[k0]] if k0 in by_ordinal else owners(e.get("quote"))
        if cands:
            # a place its own words put on the whole mesh ("5 mm on the rest") claims no mark's one entry
            rest = bool(str(e.get("where") or "").strip()) and says_whole_mesh(str(e.get("where") or ""))
            _n, m = cands[0] if rest else choose(cands, set(held), e)
            if not mark_sizes(m):
                # VER-mark19: the mark's own typed ask (better shapes, layers, a look) wins over a reading of its words
                # as a size: no size from it, and said
                unsized.append(e)
                continue
            k = ordinal(m)
            if not rest:
                first = held.get(k)
                if first is not None and first is not e:
                    if (str(first.get("what") or "size"), first.get("mm")) == (str(e.get("what") or "size"),
                                                                                 e.get("mm")):
                        folded.append(e)
                        continue
                else:
                    held[k] = e
            e["mark"] = k
            e.update(_spot_of(m, str(_n.get("text") or "")))
            ask = m.get("ask") or {}
            if ask.get("kind") in ("finer", "coarser") and e.get("what") in ("finer", "coarser") and e.get("mm") is None:
                # VER-mark19: the mark's own direction wins over the reading's ("coarser" typed, read as "finer")
                e["what"] = ask["kind"]
            f = ask.get("factor")
            if f and e.get("what") in ("finer", "coarser") and e.get("mm") is None:
                e["factor"] = float(f)
    if folded:
        gone = {str(e.get("id")) for e in folded if e.get("id") is not None}
        req["local"] = [e for e in req["local"] if not any(e is x for x in folded)]
        kept_ids = {str(e.get("id")) for e in req["local"]}
        rows[:] = [r for r in rows if not (str(r.get("id")) in gone and str(r.get("id")) not in kept_ids)]
    if unsized:
        _drop_unsized(req, rows, unsized, owner)
    # VER-mark19: nor does a size, an edge length or a count read from such a mark's words change the whole mesh
    for r in list(rows):
        got = owner(r.get("quote"))
        if got is not None and not mark_sizes(got[1]) and _whole_size_field(str(r.get("field") or "")):
            _drop_unsized(req, rows, [{"id": r.get("id"), "quote": r.get("quote")}], owner)
    _tag_rows(rows, req["local"])
    # RULE_MARK_BY_NUMBER: a mark holds its one entry only when one was read for it (a "the rest" entry is not its own)
    have = {k for k, e in held.items() if any(e is x for x in req["local"])}
    for _text, n, m in marked:
        ask, k = m.get("ask") or {}, int(m.get("ordinal") or 0)
        kind = ask.get("kind")
        if k in have or kind not in ("finer", "coarser", "size") or (kind == "size" and not ask.get("size_mm")):
            continue
        quote = str(n.get("text") or "")[:400]
        mm = float(ask["size_mm"]) if kind == "size" else None
        rid = f"mark_{k}"
        e = {"id": rid, "where": "the spot you marked", "what": kind, "mm": mm, "quote": quote, "mark": k,
             "rule": RULE_MARK_SCOPE, **({"factor": float(ask["factor"])} if ask.get("factor") and mm is None else {}),
             **_spot_of(m, quote)}
        req["local"].append(e)
        rows.append({"id": rid, "field": "local", "quote": quote,
                     "asked": _local_words(e["where"], kind, mm, "mm", mm or 0.0, cells=cells), "mark": k,
                     **({"spot": True} if e.get("spot_m") else {})})
    req["rows"] = rows
    return req


#: VER-mark26: the kinds of a mark's own ask the flow route meets at the mark after the mesher (engines/mark_rework) and
#: tells on the mark's row - never "not applied" in the plan (c07, 10 Dec: "make the first layer thinner here" was
#: said "Not applied ... no mesh setting of ours matches it yet" while the wall stage built it at the spot)
MARK_STEP_KINDS = ("layers", "quality", "look")


def mark_told(not_applied, notes) -> list:
    """VER-mark26: `not_applied` without the words of a mark whose own ask is one the mark's step meets (MARK_STEP_KINDS)
    - those words ARE that ask, told on the mark's row. Other words stay."""
    from meshpipeline.application.mark_asks import asks_of
    left = list(not_applied or [])
    texts = [text for text, _n, m in _marked(notes)
             if any(str(a.get("kind") or "") in MARK_STEP_KINDS for a in asks_of((m or {}).get("ask")))]
    if not texts or not left:
        return left
    return [q for q in left if not (len(_squash(str(q))) >= 2 and any(_squash(str(q)) in t for t in texts))]


#: VER-mark19: A MARK'S OWN ASK WINS. A mark whose typed ask (its button, or its own words as application/mark_asks reads
#: them) is better shapes, layers or a look asks no element size: a size, "finer", "coarser", an edge length or a count
#: a reader made of its words is not applied - never at the mark, never to the whole mesh - and the result says so.
RULE_MARK_OWN_KIND = "VER-mark19"
#: the kinds of a mark's ask that ARE a size (application/mark_asks.KINDS)
SIZE_KINDS = ("finer", "coarser", "size")
#: where the asks a mark's own kind overruled are kept (said by unsized_words)
MARK_UNSIZED = "mark_unsized"


def mark_sizes(m: Mapping | None) -> bool:
    """VER-mark19: whether a mark's own ask (its first and every `also`) asks for a size. A mark with no ask typed at all
    is left to the reading (True)."""
    from meshpipeline.application.mark_asks import asks_of
    ask = (m or {}).get("ask") if isinstance(m, Mapping) else None
    kinds = [str(a.get("kind") or "") for a in asks_of(ask)] if ask else []
    return not kinds or any(k in SIZE_KINDS for k in kinds)


def _whole_size_field(field: str) -> bool:
    return field in ("global", "min_edge", "max_edge", "near_wall", "thickness") or field.startswith("cells:")


def _drop_unsized(req: dict, rows: list, entries: list[dict], owner) -> None:
    """VER-mark19: the entries read from a size-less mark's words taken out of `req` (a place entry, or a whole-mesh size
    or count with its row) and kept under MARK_UNSIZED with the mark and what it asked instead."""
    ids = {str(e.get("id")) for e in entries if e.get("id") is not None}
    req["local"] = [e for e in req.get("local") or [] if not any(e is x for x in entries)
                    and str(e.get("id")) not in ids]
    for r in [r for r in rows if str(r.get("id")) in ids]:
        field = str(r.get("field") or "")
        if field.startswith("cells:"):
            (req.get("cells") or {})[field.split(":", 1)[1]] = None
        elif _whole_size_field(field):
            (req.get("sizes") or {})[f"{field}_mm"] = None
        rows.remove(r)
    kept = req.setdefault(MARK_UNSIZED, [])
    for e in entries:
        got = owner(e)
        m = got[1] if got else {}
        from meshpipeline.application.mark_asks import asks_of
        kinds = [str(a.get("kind") or "") for a in asks_of(m.get("ask"))] if m.get("ask") else []
        kept.append({"mark": int(m.get("ordinal") or 0), "quote": str(e.get("quote") or "")[:200],
                     "kind": next((k for k in kinds if k), "look"), "rule": RULE_MARK_OWN_KIND})


_UNSIZED_ASKED = {"quality": "better element shapes", "look": "a closer look", "layers": "a change to the layers",
                  "words": "what its words ask", "even": "the cells evened out with those round them",
                  "smooth": "a smoother change of size"}


def unsized_words(req: Mapping | None) -> list[str]:
    """VER-mark19: one line per mark whose own ask overruled a reading of its words as a size ("" with none)."""
    out = []
    for m in sorted({int(e.get("mark") or 0): e for e in (req or {}).get(MARK_UNSIZED) or []
                     if isinstance(e, Mapping)}.items()):
        k, e = m
        # VER-mark23: what the mesh did elsewhere is said as measured (engines/mark_measure.elsewhere), never assumed
        # here ("no element size was changed ... anywhere else" beside 32 % fewer elements, c4 10 Dec)
        out.append(f"From your marks: at mark {k} you asked for {_UNSIZED_ASKED.get(str(e.get('kind')), 'no size')}, "
                   "so no element size was set for it.")
    return out


def unsized_mark_words(notes) -> list[str]:
    """VER-mark19: the words (squashed) of every mark note whose own ask asks no size - a reader's entry quoting them is
    no size ask (engines/fea_part_sizes.without_unsized_marks)."""
    return [text for text, _n, m in _marked(notes) if text and not mark_sizes(m)]


def quote_in(quote, texts) -> bool:
    """Whether a quote (squashed) lies inside one of `texts` (already squashed), or one of them inside it."""
    q = _squash(str(quote or ""))
    return len(q) >= 2 and any(t and (q in t or t in q) for t in texts or ())


def _tag_rows(rows: list, local: list) -> None:
    """VER-mark12: a requirement row that is a mark's ask carries the mark (`mark`, and `spot` for a spot marked by a
    click), so the result reports it once - in the mark's own row - and never again in the notes' count."""
    by_id = {e.get("id"): e for e in local if e.get("mark")}
    for r in rows:
        e = by_id.get(r.get("id"))
        if e is not None:
            r["mark"] = int(e["mark"])
            if e.get("spot_m"):
                r["spot"] = True


#: a count of elements through or across something ("3 elements through the thickness", "two rows across the flange")
_COUNTED = re.compile(r"\b(?:\d+|one|two|three|four|five|six)\s+(?:\w+\s+)?(?:elements?|rows?|layers)\b[^.;\n]{0,24}?"
                      r"\b(?:through|across)\b", re.I)


def _length_mm(value: float, unit: str, quote: str, stated: str) -> tuple[float, str]:
    """(millimetres, the unit used) for a length the user wrote: the unit beside the number in their words, else
    the model's, else the notes' once for all, else millimetres ("none": said)."""
    used = _unit_beside(value, quote) or (unit if unit in UNITS_MM else stated)
    return value * UNITS_MM[used if used in UNITS_MM else "mm"], used if used in UNITS_MM else "none"


def _replaced_only(swapped: Mapping[str, tuple[str, str]], kept, dropped: list[str]) -> None:
    """An entry read only as the value the user is replacing ("instead of 8"), with nothing else read for its field:
    told, so the user's line is never silently left out (NOTE-8). `swapped`: field -> (what it was, the quote)."""
    for field, (said, quote) in swapped.items():
        if field not in kept:
            dropped.append(f'"{_short(quote)}": {said} is the value your words replace, and nothing else was read '
                           "from them: not applied")


def _seq(e: Mapping) -> int:
    """The rank of an entry in the order the user wrote it (set by _check's `order`)."""
    try:
        return int(e.get("_seq") or 0)
    except (TypeError, ValueError):
        return 0


def _later(earlier: str, quote: str) -> None:
    """THE LATEST ONE WINS (NOTE-7): the user changed their mind, so the later value is the one in force and the
    earlier one is not told back as a fault - only kept in the log."""
    logger.info("mesh requirements: %r replaced by the later %r", _short(earlier), _short(quote))


def counts_before_in(block: str) -> list[float]:
    """NOTE-60: the counts a rendered note's context line gives (contracts/user_notes COUNTS_BEFORE_MARK)."""
    from meshpipeline.contracts.user_notes import COUNTS_BEFORE_MARK

    at = str(block or "").find(COUNTS_BEFORE_MARK)
    if at < 0:
        return []
    line = block[at + len(COUNTS_BEFORE_MARK):].split("]", 1)[0]
    return [float(v.replace(",", "")) for v in re.findall(r"\d[\d,]*", line)]


def read_by_turn_before(value: float | None, quote: str, before: Sequence[float]) -> float | None:
    """NOTE-60: A SHORT COUNT READ WITH THE TURN BEFORE IT. Our message proposed "about 800,000 elements" and the
    answer was "okay, so tagret 800 cells": 800 is no mesh size, and 800 thousand is the count just named. The count
    is that one when the user's own figure, times a thousand or a million, is a count our message just before named
    and the reader's value is either; else None (the count is read as written, and told as it is)."""
    if value is None or not before:
        return None
    for q in _counts(quote):
        if q >= COUNT_RANGE[0]:
            continue
        for n in before:
            for mult in (1e3, 1e6):
                if abs(q * mult - n) <= 1e-6 * n and (abs(value - n) <= 1e-6 * n or abs(value - q) <= 1e-9 * max(q, 1)):
                    return float(n)
    return None


def _flow_fields(raw: Mapping, out: dict, quoted, row, dropped: list[str], stated: str, *, cells: bool,
                 order=None, before_of=None) -> None:
    """NOTE-10: the flow fields of the reading, checked like the sizes - the quote is the user's, every number is in
    it, the unit is theirs, ranges are sane, the LATEST of two is kept (`order` puts the entries in the order the
    user wrote them), a number named as the one being replaced is no request, contradictions are told."""
    order = order or (lambda rows: rows)
    # a cell count: a target, a ceiling, a floor
    counts: dict[str, tuple[float, str, int, int]] = {}
    swapped: dict[str, tuple[str, str]] = {}
    for e in order(_rows_of(raw, "counts")):
        got = quoted(e)
        if got is None:
            continue
        quote = got[0]
        what, value, tag = str(e.get("what") or ""), _f(e.get("value")), f'"{_short(quote)}"'
        by_turn = read_by_turn_before(value, quote, before_of(int(e.get("_note") or 0)) if before_of else [])
        if by_turn is not None and what in COUNTS:
            # NOTE-60: "800 cells" right after we named 800,000 is that count, as the chat took it
            logger.info("mesh requirements: %r read as %s cells with the turn before it", _short(quote), _count(by_turn))
            if what in counts:
                _later(counts[what][1], quote)
            counts[what] = (float(round(by_turn)), quote, _seq(e), int(e.get("_note") or 0))
            continue
        if what not in COUNTS:
            dropped.append(f"{tag}: not a cell count this step reads: not applied")
        elif value is None or not _in_quote(value, _counts(quote)):
            dropped.append(f"{tag}: the count {e.get('value')!r} is not in those words: not applied")
        elif _in_quote(value, replaced_numbers(quote)):
            swapped.setdefault(what, (_count(value), quote))
        elif not (COUNT_RANGE[0] <= value <= COUNT_RANGE[1]):
            dropped.append(f"{tag}: {_count(value)} cells is not a mesh size anyone means: not applied")
        else:
            if what in counts:
                _later(counts[what][1], quote)
            counts[what] = (float(round(value)), quote, _seq(e), int(e.get("_note") or 0))
    _replaced_only(swapped, counts, dropped)

    def later_of(a: str, b: str) -> str | None:
        """Of two count fields that disagree, written in DIFFERENT notes, the one written later (the user changed
        their mind); None when one note says both (a contradiction in one breath, told)."""
        if counts[a][1] == counts[b][1] or counts[a][3] == counts[b][3]:
            return None
        return a if counts[a][2] > counts[b][2] else b

    lo, hi, mid = (counts.get(k, (None, "", 0, 0))[0] for k in ("floor", "ceiling", "target"))
    if lo is not None and hi is not None and lo >= hi:
        keep = later_of("floor", "ceiling")
        if keep is None:
            dropped.append(f"at least {_count(lo)} and at most {_count(hi)} cells cannot both hold: neither is applied")
            counts.pop("floor"), counts.pop("ceiling")
        else:
            gone = "ceiling" if keep == "floor" else "floor"
            _later(counts[gone][1], counts[keep][1])
            counts.pop(gone)
        lo, hi = (counts.get(k, (None, "", 0, 0))[0] for k in ("floor", "ceiling"))
    for bound, off in (("ceiling", mid is not None and hi is not None and mid > hi),
                       ("floor", mid is not None and lo is not None and mid < lo)):
        if not off or "target" not in counts or bound not in counts:
            continue
        if later_of("target", bound) == bound or later_of("target", bound) is None:
            if later_of("target", bound) is None:
                dropped.append(f"about {_count(float(mid or 0.0))} cells is outside the range the notes give: the "
                               "range is applied")
            else:
                _later(counts["target"][1], counts[bound][1])
            counts.pop("target")
        else:
            _later(counts[bound][1], counts["target"][1])
            counts.pop(bound)
    for what in COUNTS:
        if what in counts:
            out["cells"][what] = counts[what][0]
            row(f"cells:{what}", counts[what][1], _count_words(what, counts[what][0], cells=cells))

    # the boundary layers
    lay: dict[str, tuple[float, float | None, str, str]] = {}
    swapped = {}
    for e in order(_rows_of(raw, "layers")):
        got = quoted(e)
        if got is None:
            continue
        quote, numbers = got
        what, value, tag = str(e.get("what") or ""), _f(e.get("value")), f'"{_short(quote)}"'
        unit = str(e.get("unit") or "none").strip().lower()
        if what not in LAYERS:
            dropped.append(f"{tag}: not a boundary-layer setting this step reads: not applied")
            continue
        # a layer growth written as a percent is the ratio 1 + p / 100 ("each layer 20% thicker" -> 1.2)
        value, as_pct = _percent_growth(value, quote, numbers) if what == "growth" else (value, False)
        if value is None or value < 0 or not (as_pct or _in_quote(value, numbers) or (what == "count" and value == 0
                                                                          and re.search(r"\b(no|without|zero)\b",
                                                                                        quote, re.I))):
            dropped.append(f"{tag}: the number {e.get('value')!r} is not in those words: not applied")
            continue
        if value and _in_quote(value, replaced_numbers(quote)):
            swapped.setdefault(what, (_g(value), quote))
            continue
        mm = None
        if what == "count":
            if value != int(value) or value > LAYER_COUNT_MAX:
                dropped.append(f"{tag}: {_g(value)} is not a layer count anyone means: not applied")
                continue
        elif what in ("first_height", "total_thickness"):
            mm, unit = _length_mm(value, unit, quote, stated)
            if not (SIZE_RANGE_MM[0] <= mm <= SIZE_RANGE_MM[1]) or value <= 0:
                dropped.append(f"{tag}: {_g(mm)} mm is not a layer thickness anyone means: not applied")
                continue
        elif what == "growth":
            if not (LAYER_GROWTH_RANGE[0] < value <= LAYER_GROWTH_RANGE[1]):
                dropped.append(f"{tag}: a layer growth of {_g(value)} is not between {_g(LAYER_GROWTH_RANGE[0])} and "
                               f"{_g(LAYER_GROWTH_RANGE[1])}: not applied")
                continue
        elif not (Y_PLUS_RANGE[0] <= value <= Y_PLUS_RANGE[1]):
            dropped.append(f"{tag}: a y+ target of {_g(value)} is not one anyone aims at: not applied")
            continue
        if what in lay:
            _later(lay[what][3], quote)
        lay[what] = (float(value), mm, unit, quote)
    _replaced_only(swapped, lay, dropped)
    if "count" in lay and int(lay["count"][0]) == 0 and len(lay) > 1:
        dropped.append("the notes ask for no boundary layers and also set them: no layers is kept, the rest is not "
                       "applied")
        lay = {"count": lay["count"]}
    first_mm = lay["first_height"][1] if "first_height" in lay else None
    total_mm = lay["total_thickness"][1] if "total_thickness" in lay else None
    if first_mm is not None and total_mm is not None and first_mm >= total_mm:
        dropped.append(f"the first layer ({_g(first_mm)} mm) is not thinner than the whole stack ({_g(total_mm)} mm): "
                       "the stack's thickness is not applied")
        lay.pop("total_thickness")
    keys = {"count": "count", "first_height": "first_mm", "total_thickness": "total_mm", "growth": "growth",
            "y_plus": "y_plus"}
    for what in LAYERS:
        if what not in lay:
            continue
        value, mm, unit, quote = lay[what]
        out["layers"][keys[what]] = int(value) if what == "count" else float(mm if mm is not None else value)
        words = _layer_words(what, value, mm, unit)
        if what in ("first_height", "total_thickness") and unit == "none":
            words += " (no unit was written: read as millimetres)"
        row(f"layers:{what}", quote, words)

    # a size or a refinement in one named place
    for e in _rows_of(raw, "local"):
        got = quoted(e)
        if got is None:
            continue
        quote, numbers = got
        where = " ".join(str(e.get("where") or "").split())[:120]
        what, value, tag = str(e.get("what") or ""), _f(e.get("value")), f'"{_short(quote)}"'
        unit = str(e.get("unit") or "none").strip().lower()
        if not where or what not in LOCAL:
            dropped.append(f"{tag}: no place named for it: not applied")
            continue
        mm = None
        if what == "size" and value is not None and _relative_only(value, quote):
            # NOTE-54: "about half the size there" is no size: "half" passed the every-number check as 0.5, and the row
            # read "Elements of 0.5 mm at the bolt holes" with no source (exercise_jion, dev 11 Dec). It is finer
            # (coarser for "twice"), measured against the mesh the user was looking at (VER-9)
            what = "finer" if value < 1.0 else "coarser"
        if what == "size":
            if value is None or value <= 0 or not _in_quote(value, numbers):
                dropped.append(f"{tag}: the number {e.get('value')!r} is not in those words: not applied")
                continue
            mm, unit = _length_mm(value, unit, quote, stated)
            if not (SIZE_RANGE_MM[0] <= mm <= SIZE_RANGE_MM[1]):
                dropped.append(f"{tag}: {_g(mm)} mm is not a cell size anyone means: not applied")
                continue
        words = _local_words(where, what, mm, unit, value or 0.0, cells=cells)
        if what == "size" and unit == "none":
            words += " (no unit was written: read as millimetres)"
        rid = row("local", quote, words)
        out["local"].append({"id": rid, "where": where, "what": what, "mm": mm, "quote": quote})

    # the flow's own numbers (a y+ needs them): kept only as written, never a row
    ph = out["physics"]
    for e in _rows_of(raw, "physics"):
        quote = " ".join(str(e.get("quote") or "").split())[:400]
        what, value = str(e.get("what") or ""), _f(e.get("value"))
        unit = str(e.get("unit") or "none").strip().lower()
        got = quoted(e) if quote else None
        if got is None:
            continue
        if what in ("air", "water"):
            ph["fluid"] = ph["fluid"] or what
            continue
        if value is None or value <= 0 or not _in_quote(value, got[1] + (_counts(got[0]) if what == "reynolds" else [])):
            continue
        if what == "velocity" and unit in SPEEDS and ph["velocity_ms"] is None:
            ph["velocity_ms"] = float(value) * SPEEDS[unit]
        elif what == "length" and ph["length_m"] is None:
            ph["length_m"] = _length_mm(value, unit, got[0], stated)[0] / 1000.0
        elif what == "kinematic_viscosity" and unit in ("m2/s", "none") and 1e-8 < value < 1e-2 \
                and ph["nu_m2s"] is None:
            ph["nu_m2s"] = float(value)
        elif what == "reynolds" and ph["reynolds"] is None and value >= 1.0:
            ph["reynolds"] = float(value)


_LAYER_NAMES = {"count": "layer count", "first_height": "first layer height", "total_thickness": "layer stack "
                "thickness", "growth": "layer growth", "y_plus": "y+"}


def _squash_gaps(text: str) -> frozenset[int]:
    """The places in _squash(text) where the original had a space or a mark between two kept characters: "5 layers"
    after "message 1" is a number of its own, although the squashed text runs "message15layers"."""
    gaps, n, dropped = set(), 0, False
    for ch in _norm(text):
        if ch == "_":
            continue
        if re.match(r"[\w.]", ch):
            if dropped and n:
                gaps.add(n)
            n, dropped = n + 1, False
        else:
            dropped = True
    return frozenset(gaps)


def _occurrences(q: str, text: str, gaps: frozenset[int] | None = None) -> list[int]:
    """Every place the squashed words `q` stand in the squashed notes as words of their own: a number is never read
    inside another one ("5mm" is not in "0.5mm" or "15mm", "under70" not in "under700"). `gaps` (_squash_gaps)
    says where the original text was apart; without it no number is cut."""
    def joined(k: int) -> bool:
        return gaps is not None and k not in gaps

    out, i = [], text.find(q) if q else -1
    while i >= 0:
        j = i + len(q)
        cut_before = (q[:1].isdigit() and i > 0 and joined(i)
                      and (text[i - 1].isdigit() or (text[i - 1] == "." and i > 1 and joined(i - 1)
                                                     and text[i - 2].isdigit())))
        cut_after = (q[-1:].isdigit() and j < len(text) and joined(j)
                     and (text[j].isdigit() or (text[j] == "." and j + 1 < len(text) and joined(j + 1)
                                                and text[j + 1].isdigit())))
        if not cut_before and not cut_after:
            out.append(i)
        i = text.find(q, i + 1)
    return out


def _written_at(quotes: list[str], text: str, gaps: frozenset[int] | None = None) -> list[int]:
    """WHERE EACH ENTRY WAS WRITTEN (NOTE-7), by its own words: one place per entry in the squashed notes, so of two
    the later is kept. The same words said twice are two places ("mesh at 5 mm", "mesh at 8 mm", "mesh at 5 mm":
    the second 5 mm is the latest word, review on #465): the entries that share words take their places in the
    order the model listed them, and the last of them the last place - a value said again is in force from its last
    saying, also when the model listed it once. The longest words are placed first and keep their place, so the
    words of an earlier ask inside a later sentence ("make it 10 layers, not 5 layers") are not where that ask was
    written. An entry whose words are not found sorts after the rest."""
    end = len(text) + 1
    at = [end] * len(quotes)
    claimed: list[tuple[int, int]] = []
    groups: dict[str, list[int]] = {}
    for k, q in enumerate(quotes):
        if q:
            groups.setdefault(q, []).append(k)
    for q in sorted(groups, key=lambda q: (-len(q), groups[q][0])):
        found = _occurrences(q, text, gaps)
        free = [i for i in found if not any(i < b and a < i + len(q) for a, b in claimed)]
        places = free or found
        if not places:
            continue
        members = groups[q]
        if len(members) >= len(places):
            picked = [places[min(n, len(places) - 1)] for n in range(len(members))]
        else:
            picked = places[:len(members) - 1] + [places[-1]]
        for k, i in zip(members, picked):
            at[k] = i
            claimed.append((i, i + len(q)))
    return at


def _rows_of(raw: Mapping, key: str) -> list[dict]:
    v = raw.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        raise TypeError(f"{key} is not a list")
    return [x for x in v if isinstance(x, dict)]


def _check(arguments: str, notes: str, route: str = "") -> tuple[dict, list[str], list[str]]:
    try:
        raw = json.loads(arguments or "")
    except ValueError:
        return empty(), ["the reading was not JSON: nothing applied"], []
    if not isinstance(raw, dict):
        return empty(), ["the reading was not an object: nothing applied"], []
    flow = route == FLOW
    said, squashed = _norm(notes), _squash(notes)
    out = empty()
    dropped: list[str] = []
    covered: list[str] = []          # every quote that was read: what is left of the notes is looked at below
    stated = str(raw.get("stated_unit") or "none").strip().lower()
    stated = stated if stated in UNITS_MM else "none"

    def quoted(e: Mapping) -> tuple[str, list[float]] | None:
        quote = " ".join(str(e.get("quote") or "").split())[:400]
        if not _quoted(quote, said, squashed):
            near = _locate(quote, notes) if quote else None
            if near is None:
                dropped.append(f'"{_short(quote)}" is not in your words as written: not applied' if quote
                               else "an entry with no quote: not applied")
                return None
            quote = near[:400]
        covered.append(quote)
        return quote, _numbers(quote)

    made = [0]

    def row(field: str, quote: str, asked: str) -> str:
        made[0] += 1
        rid = f"r{made[0]}"
        out["rows"].append({"id": rid, "field": field, "quote": quote, "asked": asked})
        return rid

    def unrow(*fields: str, rid: str = "") -> None:
        """A value replaced by a later one (NOTE-7, the latest wins): its row goes (ids are never reused)."""
        out["rows"] = [r for r in out["rows"] if r["field"] not in fields and r["id"] != rid]

    gaps = _squash_gaps(notes)

    def squashed_quote(e: Mapping) -> str:
        q = _squash(" ".join(str(e.get("quote") or "").split()))
        if len(q) >= 2 and _occurrences(q, squashed, gaps):
            return q
        near = _locate(str(e.get("quote") or ""), notes)
        return _squash(near) if near else ""

    # where each of the user's notes starts, in the same squashed text (a note is one message or one box entry)
    starts, run = [], 0
    blocks = re.split(r"(?=\[n\d+\] \()", str(notes or ""))

    def before_of(k: int) -> list[float]:
        """NOTE-60: the cell counts our message just before note `k` named (its context line), [] for none."""
        return counts_before_in(blocks[k]) if 0 <= k < len(blocks) else []

    for block in blocks:
        starts.append(run)
        run += len(_squash(block))

    def order(rows: list[dict]) -> list[dict]:
        """The entries in the order the user wrote them (ties: the model's order), each marked with that rank and
        the note it was written in. Each entry is placed where ITS words were written (_written_at), so the same
        words said again later are the later ask."""
        at = _written_at([squashed_quote(e) for e in rows], squashed, gaps)
        ranked = sorted(enumerate(rows), key=lambda p: (at[p[0]], p[0]))
        for n, (i, e) in enumerate(ranked):
            e["_seq"] = n
            e["_note"] = bisect.bisect_right(starts, at[i]) - 1
        return [e for _i, e in ranked]

    # sizes: the global size first (the others may be multiples of it), each kind in the order written
    sizes = order(_nominal_sizes(_rows_of(raw, "sizes"), notes,
                                 [str(x.get("quote") or "") for k in ("local", "controls", "counts", "layers")
                                  for x in _rows_of(raw, k)]))
    sizes_swapped: dict[str, tuple[str, str]] = {}
    pending: list[tuple[str, float, float | None, str, float, str]] = []
    for e in sorted(sizes, key=lambda e: 0 if str(e.get("what")) == "global" else 1):
        got = quoted(e)
        if got is None:
            continue
        quote, numbers = got
        what, value, unit = str(e.get("what") or ""), _f(e.get("value")), str(e.get("unit") or "none").strip().lower()
        tag = f'"{_short(quote)}"'
        if what not in SIZES or unit not in SIZE_UNITS:
            dropped.append(f"{tag}: not a size this step reads: not applied")
            continue
        if _COUNTED.search(quote):
            # "3 elements through the thickness" counts elements; it is no length (read once as a 3 inch wall) - told
            # unless the same words were read as a control (NOTE-13: wall_elements)
            if not any(_squash(quote) == _squash(str(x.get("quote") or "")) for x in _rows_of(raw, "controls")):
                dropped.append(f"{tag}: a count of elements through or across a wall is not a size: not applied")
            continue
        # a growth written as a percent is the ratio 1 + p / 100 ("no more than 25%" -> 1.25), never "a growth of 25"
        value, as_pct = _percent_growth(value, quote, numbers) if what == "growth" else (value, False)
        if value is None or value <= 0 or not (as_pct or _in_quote(value, numbers)):
            dropped.append(f"{tag}: the number {e.get('value')!r} is not in those words: not applied")
            continue
        if not as_pct and _in_quote(value, replaced_numbers(quote)):
            sizes_swapped.setdefault(what, (_g(value), quote))
            continue
        key = {"global": "global_mm", "min_edge": "min_edge_mm", "max_edge": "max_edge_mm", "growth": "growth",
               "thickness": "thickness_mm", "near_wall": "near_wall_mm"}[what]
        if what == "growth":
            if not (GROWTH_RANGE[0] < value <= GROWTH_RANGE[1]):
                dropped.append(f"{tag}: a growth of {_g(value)} is not between {_g(GROWTH_RANGE[0])} and "
                               f"{_g(GROWTH_RANGE[1])}: not applied")
                continue
            if out["sizes"]["growth"] is not None:
                _later(next((r["quote"] for r in out["rows"] if r["field"] == "growth"), ""), quote)
                unrow("growth")
            out["sizes"]["growth"] = float(value)
            row("growth", quote, _size_words("growth", 0.0, None, "none", value, cells=flow))
            continue
        multiple = None
        if unit == "x_global":
            if what in ("global", "thickness"):
                dropped.append(f"{tag}: a {what} size cannot be a multiple of the global size: not applied")
                continue
            if out["sizes"]["global_mm"] is None:
                dropped.append(f"{tag}: it is a multiple of the global size, and no global size was given: not applied")
                continue
            if not (MULTIPLE_RANGE[0] <= value <= MULTIPLE_RANGE[1]):
                dropped.append(f"{tag}: {_g(value)} times the global size is not a size anyone means: not applied")
                continue
            multiple, mm = value, value * float(out["sizes"]["global_mm"])
        else:
            # THE UNIT IS THE USER'S: the one written right beside the number in their words; else the one the
            # model read; else the one the notes give once for all; else millimetres, and said
            used = _unit_beside(value, quote) or (unit if unit != "none" else stated)
            mm = value * UNITS_MM[used if used != "none" else "mm"]
            if not (SIZE_RANGE_MM[0] <= mm <= SIZE_RANGE_MM[1]):
                dropped.append(f"{tag}: {_g(mm)} mm is not an element size anyone means: not applied")
                continue
            unit = used
        earlier = next((p for p in pending if p[0] == what), None)
        if earlier is not None:
            # THE LATEST ONE WINS (NOTE-7): "mesh at 5 mm. actually mesh at 8 mm" is 8 mm
            _later(earlier[5], quote)
            pending.remove(earlier)
        out["sizes"][key] = float(mm)
        pending.append((what, mm, multiple, unit, value, quote))
    _replaced_only(sizes_swapped, {p[0] for p in pending} | ({"growth"} if out["sizes"]["growth"] is not None
                                                              else set()), dropped)
    s = out["sizes"]
    # contradictions: the shortest edge over the longest, or the global size outside them
    lo, hi, glob = s["min_edge_mm"], s["max_edge_mm"], s["global_mm"]
    bad: set[str] = set()
    if lo is not None and hi is not None and lo >= hi:
        dropped.append(f"the shortest edge ({_g(lo)} mm) is not under the longest ({_g(hi)} mm): neither is applied")
        bad |= {"min_edge", "max_edge"}
    if glob is not None and lo is not None and "min_edge" not in bad and lo > glob:
        dropped.append(f"the shortest edge ({_g(lo)} mm) is over the global size ({_g(glob)} mm): the shortest "
                       "edge is not applied")
        bad.add("min_edge")
    if glob is not None and hi is not None and "max_edge" not in bad and hi < glob:
        dropped.append(f"the longest edge ({_g(hi)} mm) is under the global size ({_g(glob)} mm): the longest "
                       "edge is not applied")
        bad.add("max_edge")
    for what in bad:
        s[f"{what}_mm"] = None
    for what, mm, multiple, unit, value, quote in pending:
        if what in bad:
            continue
        words = _size_words(what, mm, multiple, unit, value, cells=flow)
        if unit == "none":
            words += " (no unit was written: read as millimetres)"
        row(what, quote, words)
    # NOTE-10: the count, the boundary layers and the sizes in a place - read the same on every route (the route
    # that applies the set says what it does with each, and what it cannot)
    _flow_fields(raw, out, quoted, row, dropped, stated, cells=flow, order=order, before_of=before_of)

    # the element kind - of two, the one written later (NOTE-7)
    for e in order(_rows_of(raw, "element_kind")):
        got = quoted(e)
        if got is None:
            continue
        quote, numbers = got
        what, tag = _kind_said(str(e.get("what") or ""), quote), f'"{_short(quote)}"'
        k = out["kind"]
        if what not in KINDS:
            dropped.append(f"{tag}: not an element kind this step reads: not applied")
        elif what in ("quads_only", "triangles_only"):
            want = "quads" if what == "quads_only" else "triangles"
            if k["shell"] != want:
                if k["shell"] is not None:
                    _later(next((r["quote"] for r in out["rows"] if r["field"] in ("quads_only", "triangles_only")),
                                ""), quote)
                    unrow("quads_only", "triangles_only")
                k["shell"] = want
                row(what, quote, kind_words(want, quote))
        elif what in FEATURE_LEVELS:
            # SHMESH-149: the detail at features - the one written later
            if k.get("feature_detail") not in (None, FEATURE_LEVELS[what]):
                _later(next((r["quote"] for r in out["rows"] if r["field"] in FEATURE_LEVELS), ""), quote)
                unrow(*FEATURE_LEVELS)
            k["feature_detail"] = FEATURE_LEVELS[what]
            row(what, quote, FEATURE_WORDS[FEATURE_LEVELS[what]])
        elif what in PATTERNS:
            # SHMESH-43: the pattern - the one written later; "no washers" beside a free mesh is part of it
            if k.get("structure") == "free" and PATTERNS[what] == "no_washers":
                continue
            if k.get("structure") != PATTERNS[what]:
                if k.get("structure") is not None:
                    _later(next((r["quote"] for r in out["rows"] if r["field"] in PATTERNS), ""), quote)
                    unrow(*PATTERNS)
                k["structure"] = PATTERNS[what]
                row(what, quote, {"free": "a free mesh: no washers round holes, no mapped faces",
                                  "no_washers": "no washers round holes",
                                  "structured": "washers round holes and mapped quads where a face allows"}[PATTERNS[what]])
        elif what == "max_triangle_percent":
            p = _f(e.get("value"))
            if p is None or not (0.0 <= p <= 100.0) or not _in_quote(p, numbers):
                dropped.append(f"{tag}: the percent {e.get('value')!r} is not in those words: not applied")
            elif _in_quote(p, replaced_numbers(quote)):
                continue
            else:
                if k["tria_percent_max"] is not None:
                    _later(next((r["quote"] for r in out["rows"] if r["field"] == what), ""), quote)
                    unrow(what)
                k["tria_percent_max"] = float(p)
                row(what, quote, f"at most {_g(p)}% triangles")
        elif k["order"] != what:
            if k["order"] is not None:
                _later(next((r["quote"] for r in out["rows"] if r["field"] in ("linear", "quadratic")), ""), quote)
                unrow("linear", "quadratic")
            k["order"] = what
            row(what, quote, f"{what} elements")
    rescued = ""
    if out["kind"]["shell"] is None and out["kind"]["tria_percent_max"] is None:
        # NOTE-11: a shell element kind the user plainly wrote ("Shell elements: triangles", "tri mesh") that the
        # model put in no field is read by the fixed phrases - the same field, from the user's own line
        got_kind = _kind_by_words(notes)
        if got_kind is not None:
            want, rescued = got_kind
            out["kind"]["shell"] = want
            covered.append(rescued)
            row("quads_only" if want == "quads" else "triangles_only", rescued, kind_words(want, rescued))
    if out["kind"]["shell"] == "quads" and out["kind"]["tria_percent_max"] is not None:
        # "quads, triangles under 5%": the share is the ask, said once (quads only would read as none at all)
        out["rows"] = [r for r in out["rows"] if r["field"] != "quads_only"]
        out["kind"]["shell"] = None
    if out["kind"]["shell"] == "triangles" and out["kind"]["tria_percent_max"] is not None:
        dropped.append("triangles only and a most share of triangles were both asked: the share is not applied")
        out["rows"] = [r for r in out["rows"] if r["field"] != "max_triangle_percent"]
        out["kind"]["tria_percent_max"] = None

    # the quality limits - of two for the same elements, the one written later (NOTE-7)
    seen: dict[tuple[str, str, str], dict] = {}
    limits_swapped: dict = {}
    for e in order(_rows_of(raw, "limits")):
        got = quoted(e)
        if got is None:
            continue
        quote, numbers = got
        tag = f'"{_short(quote)}"'
        measure, shape, direction = str(e.get("measure") or ""), str(e.get("shape") or "any"), str(e.get("direction") or "")
        target = _f(e.get("target"))
        if measure not in MEASURES or shape not in SHAPES or direction not in ("max", "min"):
            dropped.append(f"{tag}: not a quality limit this step reads: not applied")
            continue
        directions, (low, high), unit, name = MEASURES[measure]
        if target is None or not _in_quote(target, numbers):
            dropped.append(f"{tag}: the limit {e.get('target')!r} is not in those words: not applied")
            continue
        if measure == "min_volume" and re.search(r"mm\s*(?:\^\s*3|³|3\b)", quote, re.I):
            target = target * 1e-9           # the user's cubic millimetres, in the cubic metres the meshers hold
        if direction not in directions:
            dropped.append(f"{tag}: {name} can only be held {'under' if directions[0] == 'max' else 'over'} a value, "
                           f"and this asks for it {'under' if direction == 'max' else 'over'} one: not applied")
            continue
        if not (low <= target <= high) or (target in (low, high) and measure not in _ENDS_SANE
                                           and not (measure == "aspect_ratio" and target > low)):
            dropped.append(f"{tag}: {_g(target)}{unit} is not a {name} limit anyone means: not applied")
            continue
        if _in_quote(float(_f(e.get("target")) or 0.0), replaced_numbers(quote)):
            # "warpage under 10 instead of 15": the 15 is the value being replaced
            limits_swapped.setdefault((measure, shape, direction), (f"{_g(target)}{unit}", quote))
            continue
        prior = seen.get((measure, shape, direction))
        if prior is not None:
            _later(str(prior.get("quote") or ""), quote)
            unrow(rid=str(prior.get("id") or ""))
            out["limits"].remove(prior)
        share, outer = 0.0, None
        pct = _f(e.get("allowed_percent")) or 0.0
        has_outer = bool(e.get("has_outer")) and _f(e.get("outer")) is not None
        if pct:
            # the share is in the user's words, as written or as its complement ("for 99% of elements" allows 1%)
            if not (0.0 < pct <= MAX_ALLOWED_PERCENT) or not (_in_quote(pct, numbers)
                                                              or _in_quote(100.0 - pct, numbers)):
                dropped.append(f"{tag}: the allowed share {_g(pct)}% is not in those words (or not a share anyone "
                               "means): the limit is applied with no allowance")
                has_outer = False
            else:
                share = pct / 100.0
        if has_outer and share > 0:
            o = float(e["outer"])
            past = o > target if direction == "max" else o < target
            if not _in_quote(o, numbers) or not past or not (low <= o <= high):
                dropped.append(f"{tag}: the outer limit {_g(o)}{unit} is not past the target {_g(target)}{unit} (or "
                               "not in those words): the limit is applied with no allowance")
                share = 0.0
            else:
                outer = o
        lim = {"measure": measure, "shape": shape, "op": "<=" if direction == "max" else ">=", "target": float(target),
               "share": float(share), "outer": outer, "quote": quote}
        lim["id"] = row(f"limit:{measure}", quote, limit_words(lim, cells=flow))
        out["limits"].append(lim)
        seen[(measure, shape, direction)] = lim
    _replaced_only(limits_swapped, seen, dropped)

    # NOTE-13: THE CONTROLS the registry declares (contracts/mesh_controls) - one generic branch, the same checks as
    # every field: the quote is the user's, the number is in it (not the one being replaced), the unit is theirs, the
    # range is sane, a choice is named in their words, a whole-mesh control is not asked for one place, the latest wins
    controls: dict[str, dict] = {}
    for e in order(_rows_of(raw, "controls")):
        c = _MC.CONTROLS.get(str(e.get("key") or ""))
        got_q = quoted(e) if c is not None and not c.field else None
        if c is None or c.field:
            dropped.append(f'"{_short(str(e.get("quote") or ""))}": not a setting this step reads: not applied')
            continue
        if got_q is None:
            continue
        quote, numbers = got_q
        tag = f'"{_short(quote)}"'
        # A `where` that only restates the control's own subject ("each wall", "the wall thickness", "everywhere",
        # "the inlet passage", "the bore": contracts/mesh_controls.place_of) IS the whole-mesh ask. Only one place among
        # several makes it a place-specific one, and then it is still applied - to the whole mesh, the nearest we
        # have, and said on its row - never dropped to our default (jobs bfdc60b1, f2c6fc7d: 2 through for 4 and 5)
        place = _MC.place_of(c, " ".join(str(e.get("where") or "").split())[:120]) if c.where == ("mesh",) else ""
        if c.kind == "choice":
            choice = str(e.get("choice") or "")
            said_it = {"mm": r"\bmm\b|millimet", "m": r"\bm\b|\bmetres?\b|\bmeters?\b"}.get(choice, re.escape(choice))
            if choice not in c.choices or not re.search(said_it, quote, re.I):
                dropped.append(f"{tag}: {choice or 'the choice'} is not in those words: not applied")
                continue
            entry: dict = {"choice": choice}
            words = _MC.asked_words(c, choice=choice)
        else:
            value = _f(e.get("value"))
            if value is None or not _in_quote(value, numbers):
                dropped.append(f"{tag}: the number {e.get('value')!r} is not in those words: not applied")
                continue
            if _in_quote(value, replaced_numbers(quote)):
                continue
            if c.kind == "length":
                value = _length_mm(value, str(e.get("unit") or "none"), quote, stated)[0]
            if (c.integer and value != int(value)) or (c.sane and not (c.sane[0] <= value <= c.sane[1])):
                dropped.append(f"{tag}: {_g(value)} is not a value anyone means for this: not applied")
                continue
            entry = {"value": int(value) if c.integer else float(value)}
            words = _MC.asked_words(c, value=value)
        if c.key in controls:
            _later(controls[c.key]["quote"], quote)
            unrow(f"control:{c.key}")
        if place:
            entry["place"] = place
            words += f" (asked for {place}: set on the whole mesh, the nearest there is)"
        entry.update(quote=quote, strict=bool(e.get("strict")), id=row(f"control:{c.key}", quote, words))
        controls[c.key] = entry
    if controls:
        out["controls"] = controls

    # NOTE-14: how strict the user says a limit is - each checked as every field is (the quote is the user's), kept in
    # the order written so a later sentence refines an earlier one, and put on the rows it names (apply_strictness)
    strict: list[dict] = []
    for e in order(list(_rows_of(raw, "strictness"))):
        s_target, s_how = str(e.get("target") or ""), str(e.get("strictness") or "")
        # A STRICTNESS IS NO ASK: one that does not hold (words not the user's - the notes block's own "Use them as
        # GUIDANCE" read as "flexible" - or no limit or group) is set aside silently, never told as a thing not applied
        # nor counted in the tally (m483 round 11: 8c and 2c each read "1 other thing ... could not be applied")
        s_quote = " ".join(str(e.get("quote") or "").split())[:400]
        if not s_quote or not _quoted(s_quote, said, squashed):
            near = _locate(s_quote, notes) if s_quote else None
            if near is None:
                continue
            s_quote = near[:400]
        covered.append(s_quote)
        if s_target not in _STRICT_TARGETS or s_how not in STRICTNESS:
            continue
        strict.append({"target": s_target, "strictness": s_how, "quote": s_quote})
    if strict:
        out["strictness"] = strict
        apply_strictness(out)

    # STD-5: the kinds of mesh the words speak to (read for a saved standard; the job's own notes apply as typed) - each
    # line's quote checked as every field's; kept only when it says more than "any"
    raw_told = raw.get("applies_to")
    kinds_told: Mapping = raw_told if isinstance(raw_told, Mapping) else {}
    kinds_whole = [k for k in kinds_told.get("whole") or [] if k in MESH_KINDS]
    kinds_lines = []
    for ke in [x for x in kinds_told.get("lines") or [] if isinstance(x, Mapping)]:
        kinds = [k for k in ke.get("kinds") or [] if k in MESH_KINDS]
        quote = " ".join(str(ke.get("quote") or "").split())[:400]
        if kinds and quote and _quoted(quote, said, squashed):
            kinds_lines.append({"quote": quote, "kinds": kinds})
    if (kinds_whole and set(kinds_whole) != {"any"}) or kinds_lines:
        out["applies_to"] = {"whole": kinds_whole or ["any"], "lines": kinds_lines}

    def kind_read(text: str) -> bool:
        """NOTE-11 / NOTE-28: words already read as the element kind - by the fixed phrases, or words that prefer
        quads where quads were read (never told again as not applied or as guidance)."""
        return bool(kind_in_words(text)) and bool(rescued or (prefers_quads(text) and out["kind"]["shell"] == "quads"))

    # what fits no field (NOTE-8): told, never silently dropped
    not_applied: list[str] = []
    not_mesh: list[str] = []             # NOTE-12: asks that are no mesh setting, told with what to do instead
    typed = list(covered)                # the quotes read into a field: a line told "not applied" is what is left
    for e in _rows_of(raw, "other"):
        quote = " ".join(_unmarked(str(e.get("quote") or "")).split())[:400]
        if not quote:
            continue        # only a note's label ("[n1] (typed in the notes box)"): the application's words, no ask
        covered.append(quote)
        if kind_read(quote):
            continue        # NOTE-11: read above as the element kind
        if asks_nothing(quote):
            continue        # NOTE-8: a yes or a verdict ("the rest looks good") asks nothing, so nothing is left out
        kind = str(e.get("kind"))
        if kind not in ("mesh", "not_mesh") or not _quoted(quote, said, squashed):
            continue        # "elsewhere" (shell or solid) is the stage's reader's; a quote not the user's is no ask
        over = [t for t in typed if t and (_squash(t) in _squash(quote) or _squash(quote) in _squash(t))]
        if kind == "mesh" and quote not in not_applied:
            if over and not _left_over(quote, over):
                continue                 # every mesh word of it was read into a field already
            not_applied.append(quote)
        elif (kind == "not_mesh" and quote not in not_mesh and not over and not quote.rstrip().endswith(":")
              and not _notes_unit(quote, stated)):
            # read into no field (the flow's speed for a y+ is read: it is not told again); a heading asks nothing
            not_mesh.append(quote)
    # NOTE-8's floor: words about the mesh that the reading listed NOWHERE are told too, as the user wrote them (the
    # notes' own labels and fences are the application's words, never told back as the user's)
    bare = _unmarked(notes)
    for piece in _left_over(bare, covered):
        if piece not in not_applied and not kind_read(piece) and not asks_nothing(piece):
            not_applied.append(piece)
    # NOTE-12's floor: an ask AROUND the mesh (the files, their units, numbering, time, cost, the data) that the reading
    # listed nowhere is told as not a mesh setting - two words are enough ("export CGNS")
    for piece in _left_over(bare, [*covered, *not_applied], words=_AROUND_WORDS, least=2):
        if piece not in not_mesh and not asks_nothing(piece) and not _notes_unit(piece, stated):
            not_mesh.append(piece)
    if not_mesh:
        out["not_mesh"] = [{"quote": q, "instead": instead_for(q)} for q in not_mesh[:20]]
    return out, dropped, not_applied[:20]


# #
# the section, its words and its why-record entries
# #

UNREAD_WORDS = ("If your notes asked for element sizes or quality limits for the whole mesh, they were not applied "
                "this run: Opus, which reads them, gave no answer. This is our rules' own mesh.")


def section(status: str, *, requirements: Mapping | None = None, dropped=None, not_applied=None, note: str = "",
            key: str = "", source: str = "") -> dict:
    """The reading as every route carries it: status "none" (no words, or the step off), "used" (the checked set,
    maybe empty), or why nothing was applied ("failed", "invalid", "no_time")."""
    return {"status": status, "requirements": dict(requirements) if requirements else empty(),
            "dropped": list(dropped or []), "not_applied": list(not_applied or []), "note": note, "key": key,
            "source": source}


#: NOTE-44 (11 Dec, F04): AN ELEMENT COUNT IS NOT A SIZE. The model spec's reader may turn "about 300k elements" into a
#: size for the whole mesh (2.5 mm); taken, that size froze every size of the plan (the count only moves sizes the
#: user did not set, PLAN-fea-29), was told as a second ask the user never made, and built 170,258 of the 300,000.
#: A spec size whose own words hold no length and are the words of a count the reading already holds is not taken:
#: the count sizes the mesh (PLAN-fea-27), re-aimed once on the built count (PLAN-fea-31).
RULE_COUNT_NOT_SIZE = "NOTE-44"


def count_made_size(quote: str, rows) -> bool:
    """NOTE-44: whether a size's words (`quote`) are only a count the reading's rows already hold ("cells:..." rows):
    no length in them, and the same words as such a row. Pure."""
    q = _squash(str(quote or ""))
    if not q or _ONE_MM.search(str(quote or "")):
        return False                     # a length in the words: a size the user typed
    for r in rows or ():
        if isinstance(r, Mapping) and str(r.get("field") or "").startswith("cells:"):
            c = _squash(str(r.get("quote") or ""))
            if c and (c in q or q in c):
                return True
    return False


def with_spec(sec: Mapping | None, state: Mapping | None, *, route: str = "") -> dict | None:
    """NOTE-spec6: THE MESH ASKS OF THE MODEL SPEC (the brief read from what the user gave - an attached document
    included, which the notes do not hold) put in the run's reading where it left the same field unset: the size for
    the whole mesh, boundary layers and the first layer's height (flow), elements through each wall (solid FEA), cells
    across a passage (flow). The notes' own value always stands; each value taken gets a row quoting the brief's
    words, so it is told like any other. The section as given when the spec asks none of these. Pure."""
    from meshpipeline.contracts import model_spec as SPEC

    spec = (state or {}).get("model_spec")
    if not isinstance(spec, Mapping):
        return dict(sec) if isinstance(sec, Mapping) else sec
    opts = SPEC.clean(spec).get("options")
    if not opts:
        return dict(sec) if isinstance(sec, Mapping) else sec
    flow = route == FLOW
    quotes = {str(s.get("path")): str(r.get("quote") or "") for r in (spec.get("brief") or []) if isinstance(r, Mapping)
              for s in r.get("set") or [] if isinstance(s, Mapping)}
    base = dict(sec) if isinstance(sec, Mapping) else section("none")
    req = copy.deepcopy(dict(base.get("requirements") or empty()))
    for k, v in empty().items():
        req.setdefault(k, copy.deepcopy(v))
    rows = req.setdefault("rows", [])
    taken = 0

    def add(field: str, key: str, asked: str) -> str:
        nonlocal taken
        taken += 1
        rid = f"spec{taken}"
        rows.append({"id": rid, "field": field, "quote": quotes.get(f"options.{key}") or "(Your model)", "asked": asked})
        return rid

    # NOTE-48: a whole-mesh size from a row about a place not found ("1 mm on the threads") is never the whole mesh's
    def _at_place(r: Mapping) -> bool:
        a = r.get("about") or {}
        return a.get("kind") in ("part", "feature", "face") and not a.get("ids") and not says_whole_mesh(r.get("quote"))

    by_row = [(_at_place(r), s.get("value")) for r in spec.get("brief") or [] if isinstance(r, Mapping)
              for s in r.get("set") or [] if isinstance(s, Mapping) and s.get("path") == "options.global_size_mm"]
    at_place = any(p for p, _v in by_row) and not any(not p and _f(v) == _f(opts.get("global_size_mm"))
                                                    for p, v in by_row)
    if (opts.get("global_size_mm") is not None and req["sizes"].get("global_mm") is None and not at_place
            and not count_made_size(quotes.get("options.global_size_mm") or "", rows)):
        req["sizes"]["global_mm"] = float(opts["global_size_mm"])
        # NOTE-33: the row is THE global row ("global", the field every route's report and bind_picks read) - as
        # "size:global" the solid report told a size it had applied "not applied - a solid is meshed with tetrahedra"
        add("global", "global_size_mm", f"elements about {_g(float(opts['global_size_mm']))} mm")
    if flow and opts.get("layers") is not None and req["layers"].get("count") is None:
        req["layers"]["count"] = int(opts["layers"])
        add("layers:count", "layers", f"{int(opts['layers'])} boundary layers")
    if flow and opts.get("first_layer_mm") is not None and req["layers"].get("first_mm") is None:
        req["layers"]["first_mm"] = float(opts["first_layer_mm"])
        add("layers:first_height", "first_layer_mm", f"first layer {_g(float(opts['first_layer_mm']))} mm")
    controls = dict(req.get("controls") or {})
    for key, on in (("wall_elements", not flow), ("cells_across", flow)):
        if on and opts.get(key) is not None and key not in controls:
            c = _MC.CONTROLS[key]
            words = _MC.asked_words(c, value=opts[key])
            controls[key] = {"value": int(opts[key]), "quote": quotes.get(f"options.{key}") or "(Your model)",
                             "strict": False, "id": add(f"control:{key}", key, words)}
    if controls:
        req["controls"] = controls
    if not taken:
        return dict(sec) if isinstance(sec, Mapping) else sec
    out = dict(base)
    out["requirements"] = req
    if out.get("status") != "used":
        out.update(status="used", source=str(out.get("source") or "model spec"))
    return out


def with_typed_count(sec: Mapping | None, state: Mapping | None, *, cells: bool = True) -> dict | None:
    """NOTE-xx: THE COUNT THE CHAT SAID IS THE COUNT THE RUN USES - the whole-mesh count the user's own words state,
    read in code (agents/intake/plan_talk.count_asks: the checklist's row, the reply's number), put in the reading in
    place of whatever the model read for counts or the team's settings hold (STD-2: a count in the notes takes every
    count of the standard out). A count the model missed, or read as another number, is the typed one here. The
    section as given when the words state none, or when it already holds exactly that count. Pure."""
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.contracts.user_notes import own_notes
    got = None
    for n in reversed(own_notes((state or {}).get("user_notes") or [])):
        asks = PT.count_asks(str(n.get("text") or ""), n.get("counts_before") or ())        # NOTE-60
        if asks:
            got = (asks[0], str(n.get("text") or ""))
            break
    if got is None:
        return dict(sec) if isinstance(sec, Mapping) else sec
    c, quote = got
    base = dict(sec) if isinstance(sec, Mapping) else section("none")
    req = dict((base.get("requirements") if base.get("status") == "used" else None) or empty())
    want = {"target": None, "ceiling": None, "floor": None, c["what"]: int(c["value"])}
    if {k: (req.get("cells") or {}).get(k) for k in COUNTS} == want:
        return base
    req["cells"] = want
    rows = [r for r in req.get("rows") or [] if not str(r.get("field") or "").startswith("cells:")]
    rows.append({"id": "typed_count", "field": f"cells:{c['what']}", "quote": quote[:200],
                 "asked": _count_words(c["what"], c["value"], cells=cells), "from": "notes"})
    req["rows"] = rows
    return {**base, "status": "used", "requirements": req}


def requirements_of(sec: Mapping | None) -> dict | None:
    """The set a route applies: None when nothing was read or nothing asked (the route runs as it does with no
    notes), else the checked set."""
    if not sec or sec.get("status") != "used":
        return None
    req = sec.get("requirements") or {}
    return None if is_empty(req) else dict(req)


def not_applied_words(sec: Mapping | None, *, marks: tuple | list = ()) -> list[str]:
    """The lines of words() that say what was NOT applied (NOTE-8): they stay with the result. VER-mark24: never a
    mark's own words (`marks`: told once, in the mark's row of the result) nor a sentence about what to mesh the part
    as (_MESH_AS: the purpose, applied by the intake - case 6/7, 10 Dec: "CFD mesh of the flow inside this pipe
    elbow, hex core with wall layers." told "could not be applied" on a hex-core internal-flow mesh)."""
    if not sec or sec.get("status") != "used":
        return []
    told = {_squash(m) for m in marks if str(m or "").strip()}

    def theirs(line: str) -> bool:
        q = re.match(r'Not applied: "(.*)"', line)
        quote = q.group(1) if q else ""
        return bool(quote) and (_squash(quote) in told or bool(_MESH_AS.search(quote)))
    return [w for w in words(sec) if w.startswith("Not applied") and not theirs(w)]


#: the application's own marks in a notes block (contracts/user_notes.render): "[n1] (typed in the notes box)", the
#: fences round each note - never the user's words
_NOTE_MARKS = re.compile(r"\[n\d+\]\s*\([^)\n]*\)|<<<|>>>")


def _unmarked(text: str) -> str:
    """The text with the notes block's labels and fences taken out (each left as a line break)."""
    return _NOTE_MARKS.sub("\n", str(text or ""))


def decided_asks(sec: Mapping | None, *, skip: tuple[str, ...] = ()) -> list[str]:
    """NOTE-13: EVERY ask of the reading the rules decide and tell the user with what was built - applied, the nearest,
    or not applied (a row of the set, an ask the checks set aside, words no setting matches) - for the AI steps that
    also see the notes, so none of them claims, applies or refuses one in its own words. `skip`: row fields an AI step
    still reads itself (the FEA AI's element count, "cells:")."""
    if not sec or sec.get("status") != "used":
        return []
    req = sec.get("requirements") or {}
    out = [str(r["asked"]) for r in req.get("rows") or []
           if isinstance(r, Mapping) and r.get("asked") and not str(r.get("field") or "").startswith(skip)]
    out += [str(d) for d in sec.get("dropped") or [] if str(d).strip()]
    out += [f'"{_short(str(q))}" (no setting of ours matches it)' for q in sec.get("not_applied") or [] if str(q).strip()]
    # NOTE-15: an ask the product acted on outside the reading (the engine the notes name) is decided too
    out += [f'"{_short(str(q))}" ({str(e["line"]).removeprefix("From your notes: ").rstrip(".")})'
            for e in sec.get("acted") or [] if isinstance(e, Mapping) and e.get("line")
            for q in (e.get("quotes") or [])[:1] if str(q).strip()]
    # NOTE-14: how strict the limits are is the rules' too - held on the limits it names, told with them
    out += [f'"{_short(str(e["quote"]))}" (how strict the limits are: the rules hold the limits it names to it)'
            for e in req.get("strictness") or [] if isinstance(e, Mapping) and str(e.get("quote") or "").strip()]
    return out[:40]


#: the instruction beside decided_asks in an AI step's prompt
DECIDED_WORDS = ("The asks in {key} are decided by the rules - each is applied, applied as near as this mesher allows, "
                 "or not applied - and told to the user with what was built. They are not yours: plan as if they "
                 "were not asked (the rules set them over your plan), and leave them out of notes_remark - never say "
                 "you applied, capped, kept, could not set or treated one as guidance. Leave notes_remark empty when "
                 "nothing else in the notes was yours to act on.")


def decided_block(sec: Mapping | None, *, skip: tuple[str, ...] = ()) -> str:
    """decided_asks as a block of a prompt's text, with its instruction ('' with none)."""
    asks = decided_asks(sec, skip=skip)
    if not asks:
        return ""
    return ("THE ASKS THE RULES DECIDE (decided_by_rules):\n" + "\n".join(f"- {a}" for a in asks) + "\n"
            + DECIDED_WORDS.format(key="decided_by_rules"))


def ai_remark_kept(workspace) -> bool:
    """NOTE-13: whether an AI step's own notes_remark joins the result's "From your notes" lines. Not when the rules
    decided the notes' asks (a reading in use, with asks): every line the user wrote is then told by the rules' own
    rows with what was built, and the remark could only say it again in other words - or give a cause no row states
    (cfMesh beside "20 cells across the passage: 30 cells across the passage (cells of 8.613 mm at its walls)": "the
    internal passage sizing caps governed the rendered mesh", where the octree's step did; m483 round 7, 4e)."""
    try:
        return ai_remark_kept_for(read(workspace))
    except Exception:  # noqa: BLE001 - unread: the remark as before
        return True


def ai_remark_kept_for(sec: Mapping | None, *, skip: tuple[str, ...] = ()) -> bool:
    """ai_remark_kept on the reading itself (a route that holds it: the FEA AI step's, which reads an element count
    itself - `skip`)."""
    return not decided_asks(sec, skip=skip)


#: NOTE-14: the one line for a note on how strict the limits are that names no limit the user set (A6: "These limits
#: are flexible." and nothing else) - plain and fixed, never a model's sentence, never "not applied" or a count
NO_LIMIT_WORDS = "From your notes: your note set no limit, so nothing in the mesh changed because of it."
#: ...the step that keeps it among the result's remarks (contracts/user_notes.record_remark)
STRICTNESS_REMARK = "notes_strictness"


def strictness_unnamed(sec: Mapping | None) -> bool:
    """NOTE-14: whether the notes say how strict the limits are in words that name no limit the user set."""
    if not sec or sec.get("status") != "used":
        return False
    req = sec.get("requirements") or {}
    by_id = {str(r.get("id")): r for r in req.get("rows") or [] if isinstance(r, Mapping)}
    return any(not [i for i in e.get("rows") or [] if i in by_id and by_id[i].get("strictness_quote") == e.get("quote")]
               for e in req.get("strictness") or [] if isinstance(e, Mapping) and e.get("from") != "settings")


#: NOTE-12: how a line that is no mesh setting starts
NOT_MESH_LEAD = "Not a mesh setting"
#: STD-6: how a line of the team's standard that is no setting is told (engines/meshing_standard.guidance_line)
GUIDANCE_WORDS = "kept as guidance for the mesh planning"
GUIDANCE_LEAD = f"From your settings, {GUIDANCE_WORDS}"


def not_mesh_words(entries) -> list[str]:
    """NOTE-12: one line per ask that is no mesh setting, with what to do instead."""
    return [f'{NOT_MESH_LEAD}: "{_short(str(e.get("quote") or ""))}" - {e.get("instead") or NOT_MESH_DEFAULT}.'
            for e in entries or [] if isinstance(e, Mapping)]


def told_words(sec: Mapping | None) -> list[str]:
    """NOTE-8 and NOTE-12: every line of words() that says an ask was not applied or is no mesh setting - what stays
    with the result, so no ask of the notes disappears."""
    if not sec or sec.get("status") != "used":
        return []
    return [w for w in words(sec) if w.startswith(("Not applied", NOT_MESH_LEAD, GUIDANCE_LEAD))]


def write(workspace, sec: Mapping | None) -> bool:
    """Keep the reading in the workspace when it asks for something or has something to tell (what was not
    applied); remove a carried file when it has neither (a run with no notes leaves the workspace exactly as it
    always was). True when written. Never raises."""
    from pathlib import Path

    path = Path(workspace) / FILE
    try:
        # (a pick on the stage, STD-4, is kept too: the result says which elements were made and why)
        # (and a strictness: every step reads it as the rules', so no AI step's remark speaks for it, NOTE-14)
        if (requirements_of(sec) is None and not told_words(sec) and not (sec or {}).get("stage")
                and not (sec or {}).get("acted")
                and not ((sec or {}).get("requirements") or {}).get("strictness")):
            path.unlink(missing_ok=True)
            return False
        path.write_text(json.dumps(sec, indent=1, sort_keys=True), encoding="utf-8")
        return True
    except OSError:
        logger.warning("mesh requirements: could not keep %s", path, exc_info=True)
        return False


def read(workspace) -> dict:
    """The reading kept in the workspace, {} when there is none."""
    from pathlib import Path

    try:
        got = json.loads((Path(workspace) / FILE).read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def words(sec: Mapping | None) -> list[str]:
    """Before meshing, in plain words: what was read from the notes, one short line each; then what was not applied."""
    if not sec or sec.get("status") == "none":
        return []
    if isinstance(sec.get("lines"), list):
        # merged with the team's meshing standard (engines/meshing_standard): said by where each came from
        return [str(w) for w in sec["lines"]]
    # NOTE-15: what the product acted on outside the reading (the engine the notes name, ...), one line each
    acted = [str(e["line"]) for e in sec.get("acted") or [] if isinstance(e, Mapping) and e.get("line")]
    if sec.get("status") != "used":
        return [str(sec.get("note") or UNREAD_WORDS), *acted]
    req = sec.get("requirements") or {}
    here = str(sec.get(HERE_KEY) or "")
    out = []
    for r in req.get("rows") or []:
        # NOTE-new1: a row this kind of mesh never takes is never said as applied - the result's own reason, now
        why = not_on_route(str(r.get("field") or ""), "fea", here, r, req) if here else ""
        if why:
            out.append(f"{NOT_HERE_LEAD}: {r['asked']} - {why}.")
        elif r.get("proposed") is True:
            # NOTE-xx: a row nobody typed is ours, never "from your notes"
            out.append(f"Our default: {r['asked']}.")
        else:
            out.append(f"From your notes: {r['asked']}.")
    out += strictness_words(sec.get("requirements"))
    if sec.get("source") == "saved" and sec.get("note"):
        out.append(str(sec["note"]))
    out += acted
    out += [f"Not applied: {d}." for d in sec.get("dropped") or []]
    out += [f'Not applied: "{_short(q)}" - no mesh setting of ours matches it yet.' for q in sec.get("not_applied") or []]
    out += not_mesh_words((sec.get("requirements") or {}).get("not_mesh"))
    return out


def decisions(sec: Mapping | None, stage: str = "notes") -> list[dict]:
    """The why-record entries (contracts/decision_record.cite shape, source ai-lever)."""
    if not sec or sec.get("status") == "none":
        return []
    from meshpipeline.contracts.decision_record import SOURCE_AI_LEVER

    if sec.get("status") != "used":
        return [{"stage": stage, "decided": "mesh requirements not read", "value": sec.get("status"),
                 "rule": RULE_NOTHING, "inputs": {"note": sec.get("note"), "saved": sec.get("source") or ""},
                 "words": UNREAD_WORDS}]
    req = sec.get("requirements") or {}
    out = [{"stage": stage, "decided": "mesh requirements read", "value": len(req.get("rows") or []),
            "rule": RULE_READ, "source": SOURCE_AI_LEVER,
            "inputs": {"sizes": req.get("sizes"), "kind": req.get("kind"), "cells": req.get("cells"),
                       "layers": req.get("layers"), "local": req.get("local"),
                       "limits": [{k: lim.get(k) for k in ("measure", "shape", "op", "target", "share", "outer", "quote")}
                                  for lim in req.get("limits") or []],
                       "dropped": sec.get("dropped") or [], "key": sec.get("key"), "from": sec.get("source")},
            "words": " ".join(words(sec)[:4]) or "The notes ask for no mesh setting."}]
    if sec.get("not_applied") or sec.get("dropped"):
        out.append({"stage": stage, "decided": "notes not applied",
                    "value": len(sec.get("not_applied") or []) + len(sec.get("dropped") or []),
                    "rule": RULE_NOT_APPLIED, "source": SOURCE_AI_LEVER,
                    "inputs": {"not_applied": sec.get("not_applied") or [], "dropped": sec.get("dropped") or []},
                    "words": "What the notes say about the mesh that was not applied, told to the user."})
    if req.get("not_mesh"):
        out.append({"stage": stage, "decided": "notes that are no mesh setting", "value": len(req["not_mesh"]),
                    "rule": RULE_TOLD, "source": SOURCE_AI_LEVER, "inputs": {"not_mesh": req["not_mesh"]},
                    "words": "What the notes ask that is no mesh setting, told to the user with what to do instead."})
    return out


# #
# asked against delivered: what every route's report shares
# #

def pct(n: int, total: int) -> float:
    return float(f"{100.0 * n / total:.3g}") if total else 0.0


def share_words(n: int, total: int) -> str:
    return f"{pct(n, total):g}% of elements ({n:,})"


def edge_words(field: str, outside: int, n: int, limit: float, worst: float) -> str:
    """An edge-length target that some elements are outside of, in plain words: a target, with the share outside."""
    short = field == "min_edge"
    return (f"a target - {share_words(outside, n)} have an edge {'shorter' if short else 'longer'} than {_g(limit)} mm "
            f"(the {'shortest' if short else 'longest'} is {_g(worst)} mm)")


def forced_words(rec: Mapping | None, limit: float) -> str:
    """SHMESH-51o64b: the one sentence after edge_words when the record measured elements no mesh could keep over
    the shortest edge `limit` (mm) on this part at this size, with what forces them; "" when none is forced."""
    r = rec or {}
    n = int(r.get("forced") or 0)
    if n <= 0:
        return ""
    by = r.get("forced_by") or {}
    parts = []
    if int(by.get("holes") or 0) and by.get("holes_under_mm"):
        k = int(by["holes"])
        parts.append(f"{k} hole{'s' if k > 1 else ''} under "
                     f"{_g(math.ceil(10 * float(by['holes_under_mm']) + 1e-9) / 10)} mm across")
    if int(by.get("short_cad_edges") or 0) and by.get("shortest_cad_edge_mm"):
        k = int(by["short_cad_edges"])
        parts.append(f"{k} CAD edge{'s' if k > 1 else ''} shorter than {_g(limit)} mm "
                     f"(shortest {_g(float(by['shortest_cad_edge_mm']))} mm)")
    if int(by.get("narrow_gaps") or 0) and by.get("narrowest_gap_mm"):
        k = int(by["narrow_gaps"])
        parts.append(f"{k} gap{'s' if k > 1 else ''} narrower than {_g(limit)} mm "
                     f"(narrowest {_g(float(by['narrowest_gap_mm']))} mm)")
    said = f"{n:,} of these cannot be longer on this part at this size"
    return said + (": " + ", ".join(parts) + "." if parts else ".")


#: RESULT-4 / PLAN-hex18: a value at a typed limit, to one part in a hundred thousand of it, is at the limit - inside
#: it. The report's count and the result screen's (render/quality_spread.ask_spread) both read past_target; the same
#: share as engines/solid_shape.AT_PART (contracts/solver_limits.AT_PART), so a typed limit, the run's own limits and
#: a solver's limits agree on what is AT a limit.
AT_LIMIT_TOL = _SOLVER_AT_PART


def past_target(values, op: str, target: float):
    """Which `values` are past a typed limit `target` ("<=": a most, ">=": a least), a value at it to AT_LIMIT_TOL
    counted inside. A boolean array."""
    import numpy as np
    v = np.asarray(values, dtype=float)
    t = float(target)
    e = AT_LIMIT_TOL * max(1.0, abs(t))
    return v < t - e if op == ">=" else v > t + e


def limit_row(lim: Mapping, values, n: int) -> dict:
    """One quality limit against the built mesh: `values` the figure of every element the limit applies to, `n`
    all the elements of the mesh (the share a limit allows is of all of them). {"applied", "outside" (past the
    target), "outside_pct", "beyond" (past the outer limit), "share", "worst", "met", "delivered"}."""
    _d, _range, unit, _name = MEASURES[str(lim["measure"])]
    target, outer, share = float(lim["target"]), lim.get("outer"), float(lim.get("share") or 0.0)
    least = lim["op"] == ">="
    outside = int(past_target(values, lim["op"], target).sum())
    beyond = int(past_target(values, lim["op"], float(outer)).sum()) if outer is not None else 0
    worst = float(values.min() if least else values.max()) if len(values) else None
    out: dict = {"applied": True, "outside": outside, "outside_pct": pct(outside, n), "beyond": beyond,
                 "share": share, "worst": float(f"{worst:.6g}") if worst is not None else None,
                 "limit_target": target, "limit_outer": float(outer) if outer is not None else None,
                 "met": bool(outside <= share * n + 1e-9 and beyond == 0)}
    side = "under" if least else "over"
    if not outside:
        out["delivered"] = "every element is inside it"
    else:
        said = f"{share_words(outside, n)} are {side} {_g(target)}{unit}"
        if outer is not None:
            said += f", {beyond:,} of them {side} {_g(outer)}{unit}" if beyond else f", none {side} {_g(outer)}{unit}"
        out["delivered"] = said + (f"; the worst is {_g(worst)}{unit}" if worst is not None else "")
    return out


def _strict_members(target: str, req: Mapping) -> list[dict]:
    """NOTE-14: the requirement rows a strictness target names - one limit, or a group of them."""
    ops = {str(lim.get("id")): str(lim.get("op") or "") for lim in req.get("limits") or []}
    out = []
    for r in req.get("rows") or []:
        f = str(r.get("field") or "")
        lim = f.split(":", 1)[1] if f.startswith("limit:") else ""
        if not (f in STRICT_SIZES or lim or f.startswith("cells:")):
            continue
        lower = f == "min_edge" or f == "cells:floor" or ops.get(str(r.get("id"))) == ">="
        upper = f == "max_edge" or f == "cells:ceiling" or ops.get(str(r.get("id"))) == "<="
        if (target == f or (lim and target == lim) or (target == "count" and f.startswith("cells:"))
                or (target == "minimums" and lower) or (target == "maximums" and upper)
                or (target == "sizes" and f in STRICT_SIZES) or (target == "quality" and lim)
                or (target == "angles" and lim in STRICT_ANGLES) or (target == "counts" and f.startswith("cells:"))
                or target == "all"):
            out.append(r)
    return out


def apply_strictness(req: dict) -> list[dict]:
    """NOTE-14: each strictness the user gave (req["strictness"], in the order written) on the rows it names: a later
    one refines an earlier one. A quote with a number names only the rows whose own words hold that number ("flexible
    around the 5 mm minimum" is the 5 mm minimum's, not a 15 mm maximum's). Returns the entries that named no row
    (told, never silently lost); rows no entry names keep no strictness of their own (STRICT_DEFAULT)."""
    for r in req.get("rows") or []:
        r.pop("strictness", None)
        r.pop("strictness_quote", None)
    unmatched = []
    for e in req.get("strictness") or []:
        hits = _strict_members(str(e.get("target") or ""), req)
        nums = _numbers(str(e.get("quote") or ""))
        if nums:
            hits = [r for r in hits if any(_in_quote(v, nums) for v in _numbers(str(r.get("quote") or "")))]
        if not hits:
            # SOFT WORDS ON A SETTING'S OWN LINE ("aim for y+ around 1"): the row read from the same words takes it
            q = _squash(str(e.get("quote") or ""))
            hits = [r for r in req.get("rows") or [] if q and _squash(str(r.get("quote") or ""))
                    and (_squash(str(r.get("quote"))) in q or q in _squash(str(r.get("quote"))))]
        for r in hits:
            r["strictness"] = str(e["strictness"])
            r["strictness_quote"] = str(e["quote"])
        e["rows"] = [str(r["id"]) for r in hits]
        if not hits:
            unmatched.append(e)
    return unmatched


#: NOTE-14: a limit the user did not say how strict it is - an edge length is a target (criteria lists state lengths
#: as targets, the meshes made to them break them in places; every route already reports them with the share
#: outside, never as missed), every other limit is held as written (a stated allowance is that limit's own
#: flexibility: hard at the outer value, flexible inside the allowance), and a count is held
STRICT_DEFAULT = {"global": "flexible", "min_edge": "flexible", "max_edge": "flexible", "near_wall": "flexible"}


def strictness(row: Mapping) -> str:
    """NOTE-14: how strict a requirement row is - the user's word ("hard" / "flexible", row["strictness"]) when they
    gave one, else the default for its kind (STRICT_DEFAULT; "hard" for a quality limit or a count). '' for a row that
    is no limit (an element kind, a control, a layer)."""
    f = str(row.get("field") or "")
    if row.get("strictness") in STRICTNESS:
        return str(row["strictness"])
    if f in STRICT_DEFAULT:
        return STRICT_DEFAULT[f]
    return "hard" if f.startswith(("limit:", "cells:")) else ""


#: WORD-tmp5: how strict a limit is, said after the row's figures ("..., the worst 22°. You said this limit is loose.")
LOOSE_TAIL = ". You said this limit is loose"
HARD_TAIL = ". You said this limit is hard"


def _strict_report(r: dict) -> None:
    """NOTE-14 on a measured row, from the strictness the user SAID (row "strictness"): a flexible limit outside is a
    target told with how many and by how much - never "not met"; a hard edge length is judged (met only with no
    element outside). A row with no strictness said is as every route reports it. NOTE-14 (amended): a shell's
    quality limit (a row the route marked `aim`) is an aim unless the user said it is hard - outside what they allowed
    it is told with its shares (within, in the band, beyond), never "not met"; said hard, it is judged as before."""
    said = r.get("strictness")
    if str(r.get("field") or "").startswith("cells:"):
        # NOTE-new6: a count is judged by the one count rule; "around" is its band, never a flexible limit
        return
    if r.get("aim"):
        if said == "hard":
            r["aim"] = False
        else:
            if r.get("met") is False:
                r.update(met=None, target=True)
            return
    # WORD-tmp5: how strict, said after the figures in plain words - never a bare "flexible - " / "hard - " in front
    if said == "flexible" and r.get("met") is False:
        r.update(met=None, target=True, flexible=True, delivered=f"{r.get('delivered')}{LOOSE_TAIL}")
    elif said == "flexible" and r.get("target") and r.get("met") is None:
        r.update(flexible=True, delivered=f"{r.get('delivered')}{LOOSE_TAIL}")
    elif said == "hard" and r.get("met") is None and r.get("target") and r.get("outside") is not None:
        r.update(met=int(r.get("outside") or 0) == 0, target=False, hard=True,
                 delivered=f"{r.get('delivered')}{HARD_TAIL}")


def strictness_words(req: Mapping | None) -> list[str]:
    """NOTE-14 before meshing, one line per strictness the user gave: the limits it is on and how strict; a note naming
    no limit they set gets one fixed plain line (NO_LIMIT_WORDS), never "not applied" and never counted."""
    out: list[str] = []
    by_id = {str(r.get("id")): r for r in (req or {}).get("rows") or []}
    for e in (req or {}).get("strictness") or []:
        lead = "From your settings" if e.get("from") == "settings" else "From your notes"
        mine = [by_id[i] for i in e.get("rows") or [] if i in by_id
                and by_id[i].get("strictness_quote") == e.get("quote")]
        # NOTE-new6: a count's "around" is its own band (said with the count), never a flexible limit
        named = [str(r["asked"]) for r in mine if not str(r.get("field") or "").startswith("cells:")]
        if mine and not named:
            continue
        if named:
            how = ("a loose limit: the mesh may go past it in places, and the result says how many"
                   if e["strictness"] == "flexible" else "a hard limit: held before anything else")
            out.append(f"{lead}: {', '.join(named)} - {how}.")
        elif e.get("from") != "settings" and NO_LIMIT_WORDS not in out:
            # (a strictness is no ask, so it is never told "not applied": said once, plainly)
            out.append(NO_LIMIT_WORDS)
    return out


#: FEAREQ-new2 (amends NOTE-new2): a size for the whole mesh is met when the typical element - measured where the
#: size is the size (the solid away from its refined zones, the shell on its flats) - is within this share of it
#: either way (it was 1.5 times either way: 2.5 mm built for 2 mm was told "met")
GLOBAL_MET_BAND = 0.10
#: NOTE-14: built this many times finer than the size asked, the size is told finer than asked, with why (finer_global)
FAR_FINER = 1.5


def global_met(asked_mm: float, typical_mm: float) -> bool:
    """FEAREQ-new2: whether the whole mesh's typical element meets the size asked for it (within GLOBAL_MET_BAND)."""
    return asked_mm > 0 and abs(typical_mm - asked_mm) <= GLOBAL_MET_BAND * asked_mm * (1 + 1e-9)


def finer_global(row: Mapping, asked_mm: float, typical_mm: float, extent_mm: float) -> dict | None:
    """NOTE-14 on a size for the whole mesh that came out far finer than asked (under half of it): the row says the
    same true thing the plan does - what was asked, what was built, and why it is finer (the part is smaller than the
    size, or its walls, holes and curves need smaller elements to keep their shape). Flexible (the default for a size)
    it is information, never "not met"; hard it is told not met, with the same why. None when it is not that far finer
    (NOTE-new2: under the size over FAR_FINER; it was under half of it, so 2.2 mm for 4 mm was told "met")."""
    if not (asked_mm > 0 and 0 < typical_mm < asked_mm / FAR_FINER):
        return None
    across = (f"your part is {_g(extent_mm)} mm across, so " if 0 < extent_mm < 3.0 * asked_mm else "")
    said = (f"elements are about {_g(typical_mm)} mm, finer than the {_g(asked_mm)} mm asked: {across}its walls, holes "
            "and curves need smaller elements to keep their shape")
    if strictness(row) == "hard":
        return {"met": False, "delivered": said}
    return {"met": None, "finer_than_asked": True, "delivered": said}


def carried(row: Mapping) -> dict:
    """NOTE-14: what a route's report row carries over from its requirement row: the strictness the user said."""
    return {**({"strictness": row["strictness"]} if row.get("strictness") in STRICTNESS else {}),
            # VER-mark12: a mark's ask is reported in the mark's own row (mark_rows), not in the notes' count
            **({"mark": int(row["mark"])} if row.get("mark") else {}),
            **({"spot": True} if row.get("spot") else {})}


def finish_report(rows: list[dict], n: int, definitions: str) -> dict:
    """The report every route gives: its rows, each with the elements outside what was asked (`excess`: 0 when
    met - what the result's row and the verdict read), how many were met and missed, and how the figures are
    measured."""
    # VER-shmark7: a row said word for word by an earlier row is told once (c05, 10 Dec: one mark on a flat face and a
    # hole's wall read "Finer elements at the place you marked: not fully met - ..." twice, and the count said 2)
    seen: set[tuple] = set()
    once = []
    for r in rows:
        # VER-mark36: the mark's NUMBER is in the key - two marks asking the same thing in the same words are two rows
        key = (str(r.get("asked") or ""), str(r.get("delivered") or ""), r.get("met"), int(r.get("mark") or 0))
        if key[0] and key in seen:
            continue
        seen.add(key)
        once.append(r)
    rows[:] = once
    for r in rows:
        _strict_report(r)
        r["excess"] = 0 if r["met"] is not False else max(
            1, int(r.get("beyond") or 0),
            int(r.get("outside") or 0) - int(math.floor(float(r.get("share") or 0.0) * n + 1e-9)))
    return {"rows": rows, "met": sum(1 for r in rows if r["met"] is True),
            "missed": sum(1 for r in rows if r["met"] is False), "definitions": definitions}


#: NOTE-10: the fields the flow route reads that a solid or a shell mesh answers on its own terms
FLOW_FIELDS = ("near_wall", "local", "cells:target", "cells:ceiling", "cells:floor", *(f"layers:{w}" for w in LAYERS))

#: NOTE-new6: ONE COUNT RULE ON EVERY ROUTE (solid, shell, flow). "About / around / roughly N" (a target) is met when
#: the delivered mesh is within COUNT_BAND of N either way; "at most N" (a ceiling) when it has N or fewer; "at least
#: N" (a floor) when it has N or more. Outside, it is not met - said with the count built and why - and how strict the
#: user said it is never moves it ("around" is the band itself). 15%: the planners aim at N itself (FEA within 5%,
#: the flow planners on their calibrated estimates), and a wider band let real misses read as met (25% held 0.76 N as
#: met; the flow route's 0.75-1.33 N held a third over). The shell plan's re-aim and the FEA plan's line use it too.
COUNT_BAND = 0.15
#: the same band under the name the typed-requests branch gave it (one number: COUNT_BAND)
COUNT_TOLERANCE = COUNT_BAND
#: NOTE-new6: "exactly N" is held to this share; a tolerance the user typed with the count ("500k +/- 5%") is theirs
COUNT_EXACT = 0.02
_COUNT_OWN = re.compile(r"(?:±|\+/-|\+-|\bwithin\b|\bplus or minus\b)\s*(\d+(?:\.\d+)?)\s*(?:%|percent\b)", re.I)
_COUNT_EXACTLY = re.compile(r"\b(?:exact(?:ly)?|precisely)\b", re.I)


def count_tolerance(kind: str = "", quote: str = "") -> float:
    """NOTE-new6: the share an "about N" count may miss by and still be met - the same on every kind of mesh (solid,
    shell, flow): COUNT_BAND, unless the user's own words with the count (`quote`) give a tolerance ("+/- 5%",
    "within 10%") or say "exactly" (COUNT_EXACT)."""
    q = str(quote or "")
    m = _COUNT_OWN.search(q)
    if m:
        return max(0.0, float(m.group(1)) / 100.0)
    if _COUNT_EXACTLY.search(q):
        return COUNT_EXACT
    return COUNT_BAND


def count_quote(req: Mapping | None, field: str) -> str:
    """The user's words for the count row `field` of a requirement set ('' when none)."""
    return next((str(r.get("quote") or "") for r in (req or {}).get("rows") or []
                 if isinstance(r, Mapping) and r.get("field") == field), "")


def count_met(built: float, asked: float, what: str = "target", *, band: float | None = None) -> bool:
    """NOTE-new6: whether `built` elements or cells meet a count of `asked` of kind `what` ("target", "ceiling",
    "floor"; a field "cells:<what>" is read too) - a target within `band` (COUNT_BAND by default; count_tolerance
    for the user's own words) either way, a ceiling or a floor one-sided. True with nothing asked."""
    w = str(what or "target").split(":", 1)[-1]
    b, a = float(built or 0), float(asked or 0)
    if a <= 0:
        return True
    if w == "ceiling":
        return b <= a
    if w == "floor":
        return b >= a
    share = COUNT_BAND if band is None else float(band)
    return abs(b - a) <= share * a * (1.0 + 1e-9)


def count_row(field: str, asked: float, built: int, *, unit: str = "cells", why: str = "", quote: str = "") -> dict:
    """NOTE-new6: a count's row on the delivered mesh, the same on every route: met inside the rule (count_met, with
    the band the user's words `quote` give), else not met with the count built against the count asked and `why`
    (the route's own reason, in plain words)."""
    n, a = int(built or 0), int(round(float(asked or 0)))
    one = unit[:-1] if unit.endswith("s") else unit
    if n <= 0:
        return {"applied": True, "met": None, "delivered": f"the {one} count was not measured"}
    if count_met(n, a, field, band=count_tolerance(quote=quote)):
        return {"applied": True, "measured": n, "met": True, "delivered": f"the mesh has {n:,} {unit}"}
    w = str(field).split(":", 1)[-1]
    if w == "ceiling":
        said = f"{n:,} {unit}, over your limit of {a:,}"
    elif w == "floor":
        said = f"{n:,} {unit}, under your minimum of {a:,}"
    else:
        said = f"{n:,} {unit} of the {a:,} asked"
    return {"applied": True, "measured": n, "met": False, "delivered": said + (f": {why}" if why else ""),
            **({"why": why} if why else {})}


def tell_count_why(rep: Mapping | None, why: str) -> None:
    """NOTE-new6: a route that learns why its count was missed only after the report was made (the shell's re-aim)
    adds it to the missed count rows that carry no reason yet."""
    for r in (rep or {}).get("rows") or [] if isinstance(rep, Mapping) else []:
        if (why and isinstance(r, dict) and str(r.get("field") or "").startswith("cells:") and r.get("met") is False
                and not r.get("why")):
            r.update(why=why, delivered=f"{r.get('delivered')}: {why}")


#: STD-4: how a row this route cannot take is said before meshing (never "From your ...: ...", as if applied)
NOT_HERE_LEAD = "Not for this mesh"
#: NOTE-new1: the kind of FEA mesh the run builds ("solid", "shell", "mixed"), kept on the reading it says
HERE_KEY = "mesh_as"
_NO_LAYERS_HERE = "a solid or shell mesh has no boundary layers or wall cells; they are a CFD setting"


def not_on_route(field: str, route: str, here: str = "", row: Mapping | None = None, req: Mapping | None = None) -> str:
    """Why a row of `field` cannot be applied on this route at all - the same reason the result's row gives - else
    "": on a solid or shell (route "fea") boundary layers and a size at the walls; on any route a control every one of
    the route's lanes declares NotHere (contracts/mesh_controls: files in millimetres). NOTE-new1: with the kind of
    FEA mesh the run builds (`here`, "solid" or "shell") and the row, what that kind never takes (a skew limit on a
    solid's tetrahedra, a thickness on either: engines/fea_requirements and shell_requirements never_here)."""
    f = str(field or "")
    if f.startswith(NOT_PLACED):
        return NOT_PLACED_WHY            # NOTE-34: typed with a pick, placed nowhere (_picked_kinds)
    if route == "fea" and (f == "near_wall" or f.startswith("layers:")):
        return _NO_LAYERS_HERE
    if route == "fea" and here in ("solid", "shell") and row is not None:
        if here == "solid":
            from meshpipeline.engines.fea_requirements import never_here
        else:
            from meshpipeline.engines.shell_requirements import never_here
        why = never_here(row, req)
        if why:
            return why
    if f.startswith("control:") and route in ("fea", "flow"):
        c = _MC.CONTROLS.get(f.split(":", 1)[1])
        lanes = [ln for ln, (_e, r) in _MC.LANES.items() if r == route]
        got = [c.lanes.get(ln) for ln in lanes] if c else []
        if got and all(isinstance(x, _MC.NotHere) for x in got):
            return str(got[0].why)  # type: ignore[union-attr]
    return ""


def elements_row(field: str, req: Mapping, n: int, kind: str, *, why: str = "") -> dict | None:
    """A flow field (FLOW_FIELDS) on a solid or a shell mesh of `n` elements: a count is measured against what
    was asked (NOTE-new6, count_row - `why`: the plan's reason when it is missed); a size in a place is the
    sizes-per-part step's; boundary layers and a size at the walls are not built on this kind of mesh - told. None
    for any other field."""
    if field.startswith("cells:"):
        asked = float(((req.get("cells") or {}).get(field.split(":", 1)[1])) or 0.0)
        return count_row(field, asked, int(n), unit="elements", why=why, quote=count_quote(req, field))
    if field == "local" and kind == "shell":
        # SHMESH-26: a shell handed no parts reading (a mixed mesh's shell, a surface file) does not size one named
        # place - never told as applied. The shell route's own row is engines/shell_places.row (SHMESH-52)
        return {"applied": False, "met": None,
                "delivered": "not applied - a size in one named place is not applied on this shell yet; the whole "
                             "shell takes the sizes asked for the whole mesh"}
    if field == "local":
        return {"applied": True, "met": None,
                "delivered": "sizes in a named place are set part by part (see the lines about your parts)"}
    if field == "near_wall" or field.startswith("layers:"):
        return {"applied": False, "met": None,
                "delivered": f"not applied - a {kind} mesh has no boundary layers or wall cells; they are a "
                             "CFD setting"}
    return None


def line(row: Mapping) -> str:
    """One requirement as the user reads it after the mesh: what was asked, then what was delivered. Never "met"
    unless it was measured and reached."""
    asked = str(row.get("asked") or "")
    asked = asked[:1].upper() + asked[1:]
    if row.get("from") == "stage":
        # the shell line's own choice (engines/meshing_standard STD-4)
        asked += " (chosen on the stage)"
    elif row.get("from"):
        # a run with a team meshing standard (engines/meshing_standard): each row says where it came from
        asked += f" (from your {row['from']})"
    # (what was delivered may be a whole sentence of its own: one full stop, never two - dev, 11 Dec, "... with the
    # sizes you set..")
    tail = str(row.get("delivered") or "").rstrip()
    tail = tail[:-1] if tail.endswith(".") and not tail.endswith("..") else tail
    if row.get("met") is True:
        return f"{asked}: met" + (f" - {tail}." if tail and tail != "every element is inside it" else ".")
    if row.get("met") is False:
        # NOTE-new6: a count is one number - met or not met, never "not fully"
        how = "not met" if str(row.get("field") or "").startswith("cells:") else "not fully met"
        return f"{asked}: {how} - {tail if row.get('delivered') is not None else None}."
    return f"{asked}: {tail if row.get('delivered') is not None else None}."


#: NOTE-33: EVERY ASK ENDS IN EXACTLY ONE OF THREE: met; met differently (the next best, a setting not measured, a
#: shell's aim, a limit said flexible, finer than asked with its why - each said how, with its number); not met (said
#: why - measured and missed, not applied, or not checked at all). There is no fourth bucket: "applied as a setting"
#: is met differently, never met, and never silently nothing.
RULE_THREE_WAYS = "NOTE-33"
MET, DIFFERENTLY, NOT_MET = "met", "met_differently", "not_met"
#: what a row of a report that could not be worked out says (engines/fea_requirements.unchecked)
UNCHECKED_WORDS = "could not be checked on the built mesh"


def bucket(row: Mapping) -> str:
    """NOTE-33: which of the three a report row is (MET, DIFFERENTLY, NOT_MET). Pure."""
    if row.get("unchecked"):
        return NOT_MET
    if row.get("aim_not_reached"):
        return DIFFERENTLY             # SHELL-new1: a shell's aim not reached is told as what it is
    if row.get("met") is True:
        return MET
    if row.get("met") is False:
        return NOT_MET
    if row.get("applied") is False and not row.get("already_finer"):
        return NOT_MET
    return DIFFERENTLY


def asks_tally(rep: Mapping | None) -> dict:
    """WORD-tmp1: THE ONE COUNT OF THE TYPED ASKS a finished run reads - the headline, the review line and the closing
    message all count from here: {"total": the things someone typed (a row we proposed ourselves, `proposed`, is no ask
    of theirs), "missed": those the built mesh did not meet - measured and not met, or not applied at all}. A shell's
    aim not reached (SHELL-new1: met None) and a limit the user said is flexible are not misses: they are told as what
    they are. {"total": 0, "missed": 0} with nothing typed."""
    # VER-mark24: a mark's ask is counted once, by the change's own rows (final_result.marks_not_made_words) - never
    # here too (case 6, 10 Dec: one mark read "1 of the 3 things you asked for was not met")
    rows = [r for r in ((rep or {}).get("rows") or [] if isinstance(rep, Mapping) else [])
            if isinstance(r, Mapping) and r.get("proposed") is not True and not r.get("mark")]
    missed = [r for r in rows if bucket(r) == NOT_MET]
    unchecked = sum(1 for r in missed if r.get("unchecked"))
    return {"total": len(rows), "missed": len(missed), **({"unchecked": unchecked} if unchecked else {})}


def asks_missed_words(missed: int, total: int = 0, unchecked: int = 0) -> str:
    """WORD-tmp1: the typed asks the built mesh missed, in the words the headline, the review line and the closing
    message share: "1 of the 3 things you asked for was not met" ("2 things you asked for were not met" when the
    total is not known). NOTE-33: asks the run could not check at all are said so ("the 2 things you asked for could
    not be checked") - never a pass. "" with none missed. (ui/js/render/outcome.js asksWords says the same.)"""
    n, of, u = int(missed or 0), int(total or 0), max(0, min(int(unchecked or 0), int(missed or 0)))
    if n <= 0:
        return ""
    if u:
        if u == n:
            if of == n:
                return ("the one thing you asked for could not be checked" if n == 1 else
                        f"the {n} things you asked for could not be checked")
            return f"{n} of the {of} things you asked for could not be checked" if of > n else \
                f"{n} thing{'' if n == 1 else 's'} you asked for could not be checked"
        miss = n - u
        head = f"{miss} of the {of} things you asked for" if of >= n else f"{miss} thing{'' if miss == 1 else 's'} you asked for"
        return f"{head} {'was' if miss == 1 else 'were'} not met and {u} could not be checked"
    verb = "was" if n == 1 else "were"
    if of == 1 and n == 1:
        return "the one thing you asked for was not met"
    if of >= n:
        return f"{n} of the {of} thing{'' if of == 1 else 's'} you asked for {verb} not met"
    return f"{n} thing{'' if n == 1 else 's'} you asked for {verb} not met"


def report_words(rep: Mapping | None) -> list[str]:
    """A report in plain words, one line per requirement ([] with none)."""
    return [line(r) for r in (rep or {}).get("rows") or []]


def told_status(r: Mapping) -> tuple[str, str, str]:
    """(how a row that is told, not judged, stands; its status in plain words; its measured figure in words) for a
    requirement row with no met / not met: an edge-length target with its share outside, the nearest there is, a
    setting applied, or not applied. NOTE-14: a limit the user said is flexible, outside in places, is "Flexible" -
    never "Met", never "not met" - with the share outside (of a quality limit: "outside", it may bound either way).
    A shell's aim (NOTE-14 amended) past what was allowed is "Nearly all" (or "Most"), with the share past it."""
    if r.get("aim") and r.get("target"):
        return "aim", str(r.get("aim_status") or "Nearly all"), str(r.get("aim_shown") or "")
    if r.get("aim_not_reached"):
        # SHELL-new1: a shell's edge length missed is an aim not reached - told with the share outside, never "not met"
        side = "under" if str(r.get("field") or "") == "min_edge" else "over"
        return "aim", "Aim not reached", f"{float(r.get('outside_pct') or 0.0):g}% of elements {side}"
    if r.get("target"):
        share = float(r.get("outside_pct") or 0.0)
        f = str(r.get("field") or "")
        side = "under" if f == "min_edge" else "outside" if f.startswith("limit:") else "over"
        status = ("Flexible" if r.get("flexible") else "Target, not met") if r.get("outside") else "Met"
        return "target", status, f"{share:g}% of elements {side}" if r.get("outside") else "0 outside"
    if r.get("finer_than_asked"):
        # NOTE-14: a size the part's shape built far finer than asked (finer_global), with the size built
        built = r.get("measured")
        return "finer", "Finer than asked", f"about {_g(float(built))} mm" if isinstance(built, (int, float)) else ""
    if r.get("nearest"):
        return "nearest", "Nearest there is", ""
    if r.get("already_finer"):
        # NOTE-xx: a place asked finer with no number that the rules had already made finer: nothing changed
        built = r.get("measured")
        return ("already", "Already finer - nothing changed",
                f"about {_g(float(built))} mm" if isinstance(built, (int, float)) else "")
    if r.get("applied") is False:
        return "not_applied", "Not applied", ""
    if r.get("differently"):
        # NOTE-33 / NOTE-40: the next best, made and said how (a part kept solid with no plate in it, ...)
        return "differently", "Met differently", ""
    return "setting", "Applied (a setting)", ""


def _asked_label(r: Mapping) -> str:
    """A row's label in the result's list: where it came from - the stage, the notes or settings, or (NOTE-xx, a row
    nobody typed: `proposed`) our own default, never "You asked"."""
    came = str(r.get("from") or "")
    if r.get("proposed") is True:
        return f"Our default: {r.get('asked')}"
    return (f"Chosen on the stage: {r.get('asked')}" if came == "stage"
            else f"Your {came} ask: {r.get('asked')}" if came else f"You asked: {r.get('asked')}")


def asked_rows(quality: Mapping | None, *, source: str = "your notes", told: bool = False) -> list[dict]:
    """THE USER'S OWN REQUIREMENTS as rows of the result's and the verdict's one list of limits (quality.json's
    "requirements", written by the route that measured them): each measured as the elements outside what was
    asked (0 when met), with the plain line that says asked against delivered (`said`). One not reached is a
    note - the mesh is delivered - never a failure. `told` (the report's own list): EVERY typed ask has its row, met
    or not - one with nothing to judge it by (an edge-length target past its share, the nearest there is, a setting,
    not applied) too, with its status and figure in plain words (`told`, `status`, `shown`), never judged (measured 0)
    and never a verdict's limit (m485w round 15: the table showed only the asks that passed)."""
    rep = (quality or {}).get("requirements")
    out = []
    for r in (rep.get("rows") if isinstance(rep, Mapping) else None) or []:
        if not isinstance(r, Mapping):
            continue
        # NOTE-14: a limit the user said is flexible, outside in places, and a size built far finer than asked are
        # told like any target - information, never a verdict's limit (both read "0 | exactly 0 | Met", case F1)
        if r.get("met") not in (True, False):
            if not told:
                continue
            kind, status, shown = told_status(r)
            label = _asked_label(r)
            out.append({"key": f"asked_{r.get('id')}", "label": label, "op": "==", "limit": 0, "measured": 0,
                        "said": line(r), "source": source, "told": kind, "status": status, "shown": shown})
            continue
        came = str(r.get("from") or "")
        label = _asked_label(r)
        out.append({"key": f"asked_{r.get('id')}",
                    "label": label,
                    "op": "==", "limit": 0, "measured": int(r.get("excess") or 0), "said": line(r),
                    "source": ("the stage" if came == "stage" else source.replace("your notes", f"your {came}", 1))
                    if came else source})
    return out


def ask_said(r: Mapping) -> str:
    """One ask of the closing message's list: what was asked, where it came from, its outcome in the result's own
    words, and what was built ("Aspect ratio under 5 (from your notes): not fully met - 0.0163% of elements (137) are
    over 5."). An ask with nothing to judge it by says its status (`told_status`: "nearest there is", "target, not
    met", ...)."""
    said = line(r)
    built = str(r.get("delivered") or "")
    if r.get("met") in (True, False) or not built:
        return said
    # (line(): "<asked><from>: <delivered>." - delivered without its own full stop when it is a sentence)
    built = built.rstrip()
    built = built[:-1] if built.endswith(".") and not built.endswith("..") else built
    head = said[:len(said) - len(built) - 3]
    status = told_status(r)[1].lower()
    built = built.replace("a target - ", "", 1)     # the status says so
    # (a limit said loose or hard says so after its figures, WORD-tmp5: no "flexible - " in front of them)
    told = built.lower().startswith(status) or built.endswith((LOOSE_TAIL, HARD_TAIL))
    return f"{head}: {built}." if told else f"{head}: {status} - {built}."


def asks_said(rep: Mapping | None) -> str:
    """Every ask of the report, one after another (`ask_said`); "" with none. Said after `summary` in the closing
    message, whole: the user reads each thing asked for with its outcome."""
    return " ".join(ask_said(r) for r in (rep or {}).get("rows") or []
                    if isinstance(r, Mapping) and r.get("asked") and r.get("proposed") is not True
                    and not r.get("mark"))


_ABOUT = re.compile(r"^(.*?)\s+(?:are|is)\s+about\s+[\d.]+\s*mm$")


def _judged(said: str, direction: str, before: float, after: float) -> tuple[str, str]:
    """VER-mark21: (status, words) of a mark asked finer or coarser with both sizes measured and no size aimed at - done
    when it moved by mark_measure.CHANGED_SHARE or more the way asked, not done otherwise, said with both numbers
    ("elements on the flat face went from about 0.083 mm to about 0.17 mm")."""
    from meshpipeline.engines.mark_measure import _g as g
    from meshpipeline.engines.mark_measure import judge
    verdict = judge(before, after, direction)
    m = _ABOUT.match(" ".join(str(said or "").split()))
    head = m.group(1) if m else (str(said or "").strip() or "elements there")
    if verdict == "changed":
        return "done", f"{head} went from about {g(before)} mm to about {g(after)} mm"
    if verdict == "other_way":
        return "not_done", f"{head} went the other way: about {g(before)} mm before, about {g(after)} mm now"
    return "not_done", f"{head} kept their size: about {g(before)} mm before, about {g(after)} mm now"


def mark_rows(rep: Mapping | None, *, spot_kinds: tuple[str, ...] = ()) -> list[dict]:
    """VER-mark12 / VER-mark13: the report's rows that are a mark's ask, as the mark's row of the result
    (engines/mark_rework.RESULTS: {ordinal, kind, status, said, measured}). Done only when the numbers show it: met, or a
    size measured at or under (over, for coarser) the size aimed at; partly when built but short of it, or when a spot
    marked by a click was sized on the whole face (`spot_kinds`: the asks this route sizes inside the spot's ball - the
    others are made on the whole face, and said so). [] with none."""
    out = []
    for r in (rep or {}).get("rows") or []:
        if not isinstance(r, Mapping) or not r.get("mark"):
            continue
        coarser = bool(r.get("coarser"))
        kind = "coarser" if coarser else "size"
        got, target, before = r.get("measured"), r.get("target_mm"), r.get("before_mm")
        said = str(r.get("delivered") or "")
        if r.get("applied") is False:
            status = "not_done"
        elif r.get("met") is True:
            status = "done"
        elif r.get("met") is False:
            status = "partly"
        elif got is not None and target:
            ok = float(got) >= 0.75 * float(target) if coarser else float(got) <= 1.3 * float(target)
            status = "done" if ok else "partly"
            if not ok:
                said += f" - short of the {_g(float(target))} mm aimed at"
        elif got is not None and before and (r.get("mark_ask") or ("coarser" if coarser else "")) in ("finer", "coarser"):
            # VER-mark21: no size aimed at, but the size the last mesh had there IS known - judged by the two measures
            # (mark_measure.judge), never said "not known"
            status, said = _judged(said, str(r.get("mark_ask") or "coarser"), float(before), float(got))
        else:
            status = "partly"
            said += (" (not measured on the built mesh)" if got is None else
                     "; the size the last mesh had there is not known, so the change is not confirmed")
        if r.get("spot") and status != "not_done" and kind not in spot_kinds and not r.get("at_spot"):
            status = "partly"
            said += "; made on the whole face, not only the spot you marked"
        measured = []
        if got is not None:
            measured.append({"what": "element size at the mark", "before": before, "after": float(got), "unit": "mm"})
        out.append({"ordinal": int(r["mark"]), "kind": kind, "status": status, "said": said.strip(),
                    "measured": measured, "rule": "VER-mark12",
                    **({"why": said.strip()} if status == "not_done" else {})})
    return out


def closing(said: str, rep: Mapping | None) -> str:
    """The closing message's requirements remark: the short count line (`summary`, led by where the asks came
    from), then every ask with its outcome (`asks_said`). Recorded whole (contracts/user_notes.record_remark)."""
    return " ".join(x for x in (said, asks_said(rep) if said else "") if x)


def summary(rep: Mapping | None, *, kind: str = "mesh", not_applied: int | list | tuple = 0) -> str:
    """The short line the closing message carries ("From your notes: ..."): how many of the things asked for there
    are, by outcome (counts only; `closing` adds each ask with what was built), and how many things the notes say
    about the mesh that no setting of ours matches (`not_applied`, NOTE-8). "" with nothing to say."""
    # VER-mark12: a mark's ask is said once, in the mark's own row of the result (mark_rows), never counted here too
    every = [r for r in (rep or {}).get("rows") or [] if isinstance(r, Mapping) and not r.get("mark")]
    # NOTE-xx: ONLY WHAT SOMEONE TYPED IS "YOU ASKED FOR": a row nobody typed (`proposed`, our own default - a flow
    # condition the plan assumed, say) is listed apart as ours; with nothing typed there is no count line at all
    rows = [r for r in every if r.get("proposed") is not True]
    ours = defaults_said([r for r in every if r.get("proposed") is True])
    named = []
    if isinstance(not_applied, (list, tuple)):
        # NOTE-xx: the things not applied are NAMED in the line itself - "(listed with the result)" named nothing
        # (3 Dec, a shell run: "two rows around every hole" said only in the run box)
        named = [str(w).removeprefix("Not applied: ").rstrip(".") for w in not_applied if str(w).strip()]
        not_applied = len(named)
    extra = (f"{not_applied} other thing{'' if not_applied == 1 else 's'} your notes say about the mesh could not "
             + (f"be applied: {'; '.join(named)}" if named else "be applied (listed with the result)")) \
        if not_applied else ""
    if not rows:
        alone = (extra + ".").replace(" other thing", " thing") if extra else ""
        return " ".join(x for x in (alone, ours) if x)
    # NOTE-33: EVERY LINE THE USER WROTE IS COUNTED IN ONE OF THREE: met, met differently, not met (`bucket`) - each
    # ask with what was built, the next best's how and the miss's why, is said after it (`asks_said`, never cut).
    # "Of the 2 things you asked for: 0 met; 1 applied as a setting; 1 finer than asked" read as a pass (dev, 11 Dec)
    n = len(rows)
    got = [bucket(r) for r in rows]
    met, other, missed = got.count(MET), got.count(DIFFERENTLY), got.count(NOT_MET)
    out = f"Of the {n} thing{'' if n == 1 else 's'} you asked for: {met} met"
    if other:
        out += f", {other} met differently"
    if missed:
        out += f", {missed} not met"
    if extra:
        out += f". {extra}"
    return out + "." + (f" {ours}" if ours else "")


def defaults_said(rows: list) -> str:
    """NOTE-xx: the rows nobody typed (`proposed`), said apart as our own defaults ("Our defaults, not typed by you:
    inlet velocity 2 m/s; outlet pressure 0 Pa."); "" with none. Pure."""
    asked = [str(r.get("asked") or "").strip().rstrip(".") for r in rows if isinstance(r, Mapping)]
    asked = [a for a in asked if a]
    if not asked:
        return ""
    return f"Our default{'' if len(asked) == 1 else 's'}, not typed by you: {'; '.join(asked)}."


#: the most lines said live before meshing (the rest are in the plan's words on the result)
MAX_LIVE = 14
_LIVE = (("=", " is "), ("<", " under "), (">", " over "), ("{", "("), ("}", ")"), ("`", "'"), ("_", " "))


#: the fields of an element or cell count (NOTE-10): a route that tells the count itself, with its outcome, leaves them
#: out of the lines said before meshing (live_words)
COUNT_FIELDS = ("cells:",)


def _lines_of(sec: Mapping | None, fields: tuple[str, ...]) -> set[str]:
    """The "From your ..." lines words() says for the rows of these fields."""
    rows = ((sec or {}).get("requirements") or {}).get("rows") or [] if isinstance(sec, Mapping) else []
    return {f"From your {r.get('from') or 'notes'}: {r.get('asked')}." for r in rows
            if isinstance(r, Mapping) and str(r.get("field") or "").startswith(fields)}


#: the lines that tell back the user's own words, quoted ("Not applied: "..." - ...")
_TOLD_LEADS = ("Not applied", NOT_MESH_LEAD, GUIDANCE_LEAD)
_QUOTED = re.compile(r'"([^"]+)"')


def live_quotes(line: str) -> tuple[str, ...]:
    """The user's own words a told line quotes (the narration guard judges only our words around them); () for any
    other line - a line of ours that quotes nothing of the user's is judged whole."""
    w = str(line or "")
    return tuple(_QUOTED.findall(w)) if w.startswith(_TOLD_LEADS) else ()


def live_words(sec: Mapping | None, *, told_elsewhere: tuple[str, ...] = ()) -> list[str]:
    """words(), fit for the live commentary (contracts/narration's guard takes no "=", "<", ">" or snake_case: a
    quote of the user's own line is said with those spelled out). At most MAX_LIVE lines. `told_elsewhere`: fields
    the route says itself, with their outcome (the FEA plan's element count, PLAN-fea-27) - one line per fact."""
    gone = _lines_of(sec, told_elsewhere) if told_elsewhere else set()
    out = []
    for w in words(sec):
        if w in gone:
            continue
        for a, b in _LIVE:
            w = w.replace(a, b)
        out.append(" ".join(w.split()))
    if len(out) > MAX_LIVE:
        out = [*out[:MAX_LIVE - 1], f"And {len(out) - MAX_LIVE + 1} more from your notes, listed with the result."]
    return out


# #
# asking
# #

class _Blank:
    """A reading that read nothing (VER-mark3: the marks' own asks still stand on it)."""

    class _Call:
        name = TOOL
        arguments = json.dumps({"stated_unit": "none", "sizes": [], "counts": [], "layers": [], "local": [],
                                "physics": [], "element_kind": [], "limits": [], "other": [], "controls": [],
                                "strictness": [], "applies_to": {"whole": [], "lines": []}})

    tool_calls = (_Call(),)


def _args_of(rr) -> str | None:
    for c in getattr(rr, "tool_calls", ()) or ():
        if getattr(c, "name", "") == TOOL:
            return str(getattr(c, "arguments", "") or "")
    return None


def _choice(t: dict) -> dict:
    return {"type": "function", "function": {"name": t["function"]["name"]}}


def _key(messages: list[dict], t: dict) -> str:
    return hashlib.sha256(json.dumps({"m": messages, "t": t}, sort_keys=True).encode()).hexdigest()[:16]


async def decide(state: Mapping, *, route: str = "", job_id: str = "", run=None, enabled: bool = True,
                 wait_s: float = TIMEOUT_S) -> dict:
    """The reading for this run: section "none" (no words to read, or the step off - no model asked, NOTE-9),
    "used", or why nothing was applied. Never raises (but a fenced worker's stale publish)."""
    if not enabled or not wanted(state):
        return section("none")
    msgs = await asyncio.to_thread(messages_for, state, route=route, vision=sees_pictures())
    t = tool()
    key = _key(msgs, t)
    notes = notes_text(state)
    user_id = str((state or {}).get("user_id") or "")

    def answered(rr, source: str) -> dict | None:
        args = _args_of(rr) if rr is not None else None
        if args is None:
            return None
        req, dropped, not_applied = check(args, notes, route)
        # NOTE-17: what was typed with picked faces is for those faces (never the global size)
        from meshpipeline.contracts.user_notes import own_notes
        req = bind_picks(req, own_notes((state or {}).get("user_notes") or []), cells=route == FLOW)
        if route == FLOW:
            # CFDREQ-64: boundary layers typed with faces picked are for those faces, never every wall
            from meshpipeline.engines import cfd_layers_here as LH
            not_applied = LH.scope(req, own_notes((state or {}).get("user_notes") or []), not_applied)
            # VER-mark26: a mark's own layer or cell ask is met at the mark after the mesher and told on its row
            not_applied = mark_told(not_applied, own_notes((state or {}).get("user_notes") or []))
        # VER-mark16: "finer overall" asked on a delivered mesh with no mark is a step of the whole mesh's size (on
        # the routes that apply it; elsewhere it stays told as not applied)
        if route in WHOLE_CHANGE_ROUTES:
            not_applied = whole_change(req, not_applied, own_notes((state or {}).get("user_notes") or []))
        return section("used", requirements=req, dropped=dropped, not_applied=not_applied, key=key, source=source)

    def without(status: str, why: str) -> dict:
        """The AI gave no usable reading just now: its SAVED reading of these same words when there is one (the
        result never depends on the AI being available), else nothing applied, and said."""
        from meshpipeline.contracts.decision_cache import recorded_answer

        saved = answered(recorded_answer("builder", messages=msgs, tools=[t], tool_choice=_choice(t), job_id=job_id,
                                         user_id=user_id), "saved")
        if saved is not None:
            saved["note"] = f"The AI was not available just now ({why}); its saved reading of these same words was used."
            return saved
        marked = answered(_Blank(), "marks")
        got = requirements_of(marked) or {}
        if marked is not None and (got.get("local") or got.get(MARK_LOCAL) or got.get(WHOLE_CHANGE)):
            # VER-mark3: a mark's typed ask (finer, coarser, a size there) is met even with no reading of the words;
            # VER-mark20: so is a step of the whole mesh asked on a delivered mesh ("a bit finer overall") - read in code
            marked["note"] = (f"The AI was not available just now ({why}); what each mark asked, and a step of the "
                              "whole mesh's size, were still applied.")
            return marked
        logger.warning("mesh requirements: no reading (%s) and none saved - nothing applied - job_id=%s", why, job_id)
        return section(status, key=key, source="rules (nothing saved)", note=UNREAD_WORDS)

    if wait_s < MIN_WAIT_S:
        return without("no_time", "no time to spare")
    from meshpipeline.contracts import execution_guard as _fence
    from meshpipeline.contracts import model_inference as llm_router

    # FENCE: a fenced worker must not spend provider budget on a run a newer generation owns
    await _fence.assert_still_owner("mesh requirements")
    try:
        rr = await asyncio.wait_for(llm_router.call_builder_model(
            msgs, tools=[t], tool_choice=_choice(t), job_id=job_id, user_id=user_id),
            timeout=min(TIMEOUT_S, float(wait_s)))
    except StaleExecutionPublish:
        raise
    except Exception as exc:  # noqa: BLE001 - the AI never fails a run
        return without("failed", type(exc).__name__)
    note = getattr(run, "note_plan_round", None)
    if callable(note):
        note(rr)
    if getattr(rr, "failure_marker", ""):
        return without("failed", str(rr.failure_marker))
    got = answered(rr, "model")
    return got if got is not None else without("invalid", "it gave no reading")


__all__ = ["CONSUMER", "FILE", "KINDS", "KIND_WORDS", "PREFERRED_WORDS", "RULE_NOMINAL", "RULE_PREFERS_QUADS", "kind_in_words",
           "prefers_quads", "MAX_LIVE", "asked_rows", "change_of", "not_applied_words", "finish_report", "limit_row", "line", "live_words",
           "pct", "report_words", "share_words", "summary", "MEASURES", "RULE_NOTHING", "RULE_NOT_APPLIED", "RULE_READ", "SHAPES", "SIZES", "SYSTEM",
           "TOOL", "UNITS_MM", "UNREAD_WORDS", "check", "decide", "decisions", "empty", "is_empty", "limit_words",
           "messages_for", "notes_text", "read", "requirements_of", "section", "tool", "wanted", "words", "write"]
