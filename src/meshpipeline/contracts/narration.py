# Responsibility: Say what Hexera is doing and what it decided, in short plain words, on the run's live stream.
# Owns: the narration phrase table (what each kind of work is called), the machine sentence, the leak guard
# every narrated line passes, and the helpers that publish a step row or a commentary line.
# Boundaries: words only - it decides nothing and reads only its arguments. A line that fails the guard is
# dropped, never published; a publisher that cannot narrate (an older double) is skipped.
# Collaborates with: events (the NARRATE type), contracts/mesh_progress (the mesher's stages), engines/fea_driver
# (machine, plan and retry lines), ui/js/render/run_progress.js (draws them).
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from meshpipeline.contracts import quality_limits as _QL
from meshpipeline.contracts.event_stream import EventStreamError

#: The kinds of work a step row can be. Each has its own status icon in the UI; "say" is a commentary line.
KINDS = ("read", "measure", "plan", "refine", "layer", "fill", "check", "export", "machine", "say")

#: What the running mesher is doing, by the stage key engines/mesher_stage and runtime/mesh_runner report.
#: The user reads THESE words, never the mesher's own label: those name tools and phases ("castellating").
#: THE KIND IS THE STEP (owner, 6 Dec: one format on every route): "Creating the mesh" shows the same five steps for
#: every mesher, and the kind says which one a stage is part of (ui/js/core/run_format.KIND_STEP): machine = getting
#: the machine ready, read/measure/refine = meshing the surface, fill = filling the volume, layer = boundary layers,
#: check/export = improving the elements. A mesher that fills before it snaps (snappy) keeps its snap in the fill.
STAGES: dict[str, tuple[str, str]] = {
    "uploading":    ("machine", "Sending your part to the mesh machine"),
    "starting":     ("machine", "Getting the mesher ready"),
    "background":   ("fill",    "Laying out the starting cells"),
    "features":     ("measure", "Finding the sharp edges"),
    "castellating": ("fill",    "Refining the cells around your part"),
    "octree":       ("fill",    "Sizing the cells around your part"),
    "sizing":       ("refine",  "Setting the element sizes"),
    "snapping":     ("fill",    "Fitting the cells to your surfaces"),
    "surface":      ("refine",  "Meshing the surfaces"),
    "layers":       ("layer",   "Building boundary layers"),
    "cells":        ("fill",    "Filling the volume"),
    "volume":       ("fill",    "Filling the volume"),
    "optimising":   ("check",   "Improving the elements"),
    "improving":    ("check",   "Improving cell quality"),
    "curving":      ("check",   "Curving the elements onto the surface"),
    "balancing":    ("check",   "Finishing up"),
    "splitting":    ("machine", "Splitting the work across processors"),
    "joining":      ("check",   "Joining the pieces back together"),
    # RUN-10: the faster machine could not be started, so the run went to the standard one (cloud_run_client)
    "machine_fallback": ("machine", "The faster machine was not available, so it meshes on the standard one"),
    # RUN-10: the fastest machine could not be started, so the run went to the next fast one (cloud_run_client)
    "machine_fallback_vm": ("machine", "The fastest machine was not available, so it meshes on another fast one"),
    "patches":      ("export",  "Naming the boundaries"),
    "checking":     ("check",   "Checking the cells"),
    "returning":    ("export",  "Sending the finished mesh back"),
    # the FEA ladder's last rung (engines/fea_tetwild): its fill, its improvement rounds, its face names
    "ftetwild":           ("fill",   "Filling the volume a second way"),
    "ftetwild_improving": ("check",  "Improving the elements, round by round"),
    "ftetwild_sizing":    ("check",  "Refining the elements to the sizes asked for"),
    "ftetwild_faces":     ("export", "Naming the faces after your CAD"),
    # the hex core's own steps, which it notes itself (engines/mesher_stage.note; engines/bodyfit/runner)
    "wall":         ("refine",  "Meshing the wall"),
    "wall_mend":    ("refine",  "Mending the wall"),
    "wrap":         ("refine",  "Wrapping the part in a clean wall"),
    "cubes":        ("fill",    "Filling the core with cubes"),
    "fill_again":   ("fill",    "Filling again, with the layers eased where they stopped"),
    # the FEA mesher's last two steps (engines/gmsh/fea_adapter)
    "settling":     ("check",   "Checking the curved elements"),
    "writing":      ("export",  "Writing the solver files"),
    # the shell and surface route's own steps, which its run notes itself (engines/shell_progress): a step with its
    # own numbers carries its own line ("First mesh done: 9,412 elements, 96% quads"); these are the words without
    "midsurface":    ("measure", "Making the mid-surface"),
    "shell_faces":   ("refine",  "Meshing the faces"),
    "shell_first":   ("refine",  "First mesh done"),
    "shell_trying":  ("refine",  "Trying other ways to mesh the faces"),
    "shell_better":  ("check",   "A better mesh is kept"),
    "shell_more":    ("check",   "Using the time left for more quality passes"),
    "shell_quality": ("check",   "Improving the elements"),
    "shell_local":   ("machine", "Meshing on this machine"),
    "shell_thick":   ("fill",    "Finishing the thick regions as solid elements"),
    # AILOOP-11: the AI tidy of the finished shell (engines/shell_ai_loop): "Looking at 12 areas", "Area 4 of 12: ..."
    "shell_tidy":    ("check",   "Tidying the mesh"),
}
#: A stage key this table does not know still narrates - as plain meshing, never as its raw label.
UNKNOWN_STAGE = ("fill", "Meshing your part")

#: The longest line a row or a commentary bubble carries.
MAX_CHARS = 240

# THE LEAK GUARD. A line the user reads never names a file or a path, a rule id, a mesher, a mesher's
# algorithm, a model or its provider, a prompt, or a config key. One list, tested.
_LEAKS = [
    re.compile(r"[\\/][\w.-]+[\\/]"),                                         # a path
    re.compile(r"\b[\w-]+\.(?:json|py|log|ya?ml|txt|sh|msh|inp|stl|step|stp|vtk|cdb|bdf|dict)\b", re.I),
    re.compile(r"\b[A-Z]{2,}(?:-[a-z]+)?-\d+\b"),                             # a rule id: RUN-4, PLAN-fea-13
    re.compile(r"\[[A-Z_]{3,}\]"),                                            # a gate tag: [FEA_PLAN]
    re.compile(r"\b\w+_\w+\b"),                                               # a snake_case key or a raw name
    re.compile(r"[{}<>=`]"),                                                  # markup, code, config
    re.compile(r"\b(?:snappy\w*|blockmesh|cartesianmesh|castellat\w*|cfmesh|gmsh|netgen|tetgen|ftetwild|"
               r"tetwild|mmg\w*|salome|meshadapt|delaunay|hxt|frontal|decomposepar|reconstructparmesh|"
               r"checkmesh|surfacefeature\w*)\b", re.I),                     # meshers and their internals
    re.compile(r"\b(?:gpt|openai|deepseek|deepinfra|claude|anthropic|llama|qwen|mistral|gemini|terra|"
               r"llm|prompt\w*|tokens?|model)\b", re.I),                     # models and their plumbing
]


def leaks(text: str, *, quoted: Iterable[str] = ()) -> bool:
    """Whether `text` says something the user must never read (see _LEAKS). The guard judges OUR words: `quoted` are
    the user's own words the line quotes ("this goes into a crash model"), each between straight double quotes - those
    quoted segments are theirs and are left out of the judgement; every other word of the line is judged as before."""
    line = str(text or "")
    for q in quoted or ():
        q = str(q or "")
        if q:
            line = line.replace(f'"{q}"', '""')
    return any(rx.findall(line) for rx in _LEAKS)


def plain(text: str, *, quoted: Iterable[str] = ()) -> str | None:
    """`text` as one tidy line, or None when it is empty, too long, or fails the leak guard (`quoted`: the user's own
    words the line quotes, see leaks)."""
    line = " ".join(str(text or "").split())
    if not line or len(line) > MAX_CHARS or leaks(line, quoted=[" ".join(str(q).split()) for q in quoted or ()]):
        return None
    return line


#: ENG-tmp6: A MODEL'S OWN WORDS TO THE USER pass the same guard. On 4 Dec the builder's notes put "submit_mesh()",
#: "run_mesh()", "max_cell_factor", "mesh.msh", "octree guard" and the meshers' names on screen. Its notes are said a
#: sentence at a time: a sentence that names a mesher, code, a file, a setting or our own checks' machinery is left
#: out (the leak guard above, and the few a model's prose adds). A note with nothing left is not said.
RULE_MODEL_WORDS = "ENG-tmp6"
_MODEL_EXTRA_LEAKS = [
    re.compile(r"\b[a-z]+[A-Z]\w*\b"),                     # a camelCase name: cfMesh, maxCellSize, meshDict
    re.compile(r"\b\w+\(\)"),                              # a function call
    re.compile(r"\bguard\w*\b|\bbrakes?\b|\bvmtk\b|\bhex ?core\b", re.I),   # our run checks' machinery, engines
]
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
MODEL_NOTE_MAX_CHARS = 1200


def model_note(text: str) -> str:
    """A model's note as the user may read it (RULE_MODEL_WORDS): its sentences that pass the guard; '' when none
    does."""
    kept: list[str] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        bullet = line[:2] if line[:2] in ("- ", "* ") else ""
        out = []
        for s in _SENTENCE.split(line[len(bullet):]):
            s = s.strip()
            if s and not leaks(s) and not any(rx.search(s) for rx in _MODEL_EXTRA_LEAKS):
                out.append(s[0].upper() + s[1:])
        if out:
            kept.append(bullet + " ".join(out))
    note = "\n".join(kept).strip()
    if len(note) > MODEL_NOTE_MAX_CHARS:
        note = note[:MODEL_NOTE_MAX_CHARS].rsplit(" ", 1)[0] + " ..."
    return note if any(c.isalpha() for c in note) else ""


def stage_words(key: str) -> tuple[str, str]:
    """(kind, words) for a mesher stage key, never the mesher's own label."""
    return STAGES.get(str(key or "").strip().lower(), UNKNOWN_STAGE)


def machine_words(machine: dict | None) -> str:
    """The machine sentence: "Meshing on a faster machine (16 cores)", from the run's machine decision
    (contracts/mesh_machine.phrase; RUN-10: a big FEA mesh is sent to a faster machine, so its cores are what the user
    can weigh). Its name and route are internal."""
    from meshpipeline.contracts.mesh_machine import phrase
    return f"Meshing on {phrase(machine)}"


def again_words(words: str) -> str:
    """A step that comes round again in one mesher run, said as work moving on: "Filling the core with cubes again".
    A line that already says so, or one that goes on past a comma, is said as it is."""
    line = str(words or "").strip()
    if not line or "again" in line.lower() or "," in line:
        return line
    return f"{line} again"


def still_words(words: str, elapsed_s: float) -> str:
    """The heartbeat on a stage that has not moved: "Still filling the volume · 34 min"."""
    minutes = max(1, int(round(float(elapsed_s or 0) / 60)))
    head = words[:1].lower() + words[1:] if words else "working"
    return f"Still {head} · {minutes} min"


def _publisher(publish: Any):
    return getattr(publish, "anarrate", None) if publish is not None else None


async def astep(publish: Any, kind: str, words: str, *, n: int | None = None, of: int | None = None,
                unit: str = "", op_id: str = "", quoted: Iterable[str] = ()) -> bool:
    """Publish a step row. False when nothing was said (no publisher, an unknown kind, a leaking line).
    A lost claim (EventStreamError) is raised, as at every fenced boundary; any other failure is swallowed:
    narration is a courtesy, never a reason to fail a run."""
    line = plain(words, quoted=quoted)
    say = _publisher(publish)
    if say is None or line is None or kind not in KINDS:
        return False
    try:
        await say(kind, line, n=n, of=of, unit=unit, op_id=op_id)
    except EventStreamError:
        raise
    except Exception:  # noqa: BLE001 - the live line is a courtesy
        return False
    return True


async def asay(publish: Any, text: str, *, op_id: str = "", quoted: Iterable[str] = ()) -> bool:
    """Publish one commentary line: what was decided and why, in the user's terms (`quoted`: the user's own words it
    quotes, never judged as ours - see leaks)."""
    return await astep(publish, "say", text, op_id=op_id, quoted=quoted)


# # what the FEA driver says as it decides

#: Words in a decision's own sentence that read better for a user.
# the plan says "87 walls zone(s)" (its own group names are plural): one plural is enough - "87 wall areas"
_SOFTEN = [(re.compile(r"^Version \d+ meshes"), "Meshing"),
           (re.compile(r"^An element curving would leave worse than straight keeps straight sides\.?$"),
            "Elements stay straight wherever curving them onto the surface would make them worse."),
           (re.compile(r"\b(wall|hot spot|capped corner|round)s zone\(s\)"), r"\1 areas"), (re.compile(r"\bzone\(s\)"), "areas"), (re.compile(r"\belement\(s\)"), "elements"),
           (re.compile(r"\bpair\(s\)"), "pairs"), (re.compile(r"\bface\(s\)"), "faces")]


def soften(text: str) -> str:
    for rx, to in _SOFTEN:
        text = rx.sub(to, text)
    return text


def plan_lines(decisions: list[dict] | None, *, limit: int = 3) -> list[str]:
    """Up to `limit` commentary lines from a plan's decision records: their own words, softened, and
    only those that pass the guard. The records are the source of truth; nothing here is invented."""
    out: list[str] = []
    for d in decisions or []:
        words = plain(soften(str((d or {}).get("words") or "")))
        if words and words not in out:
            out.append(words)
        if len(out) >= limit:
            break
    return out


def retry_line(n: int, lever: dict | None, reason: str = "") -> str:
    """Why the next attempt runs, and what it does: "<why the last try was thrown away> · trying again: <the lever's own
    sentence>" - the pass record's own reason (engines/fea_ladder.retry_reason) when it has one, else "The last try
    missed a quality check". No attempt numbers: the run box numbers its attempts."""
    why = reason_words(reason) or "The last try missed a quality check"
    words = plain(soften(str((lever or {}).get("words") or "")))
    if words:
        return f"{why} · trying again: {words[:1].lower()}{words[1:].rstrip('.')}"
    return f"{why} · trying again with smaller sizes where it fell short"


def reason_words(reason: str | None) -> str:
    """A pass record's `retry_reason` as the run box says it: one plain clause, capitalised - no exit code, no measure's
    name ("its worst element (SICN -0.02) is not above 0" reads "An element came out flat or inside-out"). '' when
    there is none, or it does not read plainly."""
    r = " ".join(str(reason or "").split())
    if not r:
        return ""
    r = re.sub(r"\s*\(exit [^)]*\)", "", r)
    if re.match(r"^its worst element\b", r, re.I):
        r = "an element came out flat or inside-out"
    r = r.replace("element(s)", "elements").replace(" - too many", ", too many")
    r = re.sub(r"^1 flat or inside-out elements\b", "1 flat or inside-out element", r)
    line = plain(soften(r))
    return f"{line[:1].upper()}{line[1:]}".rstrip(".") if line else ""


#: a CAD face's OWN name, never said to the user: "Face_12", "Part_2_Face_14", "Region_3" (owner, 10 Dec: "next near
#: face 12" named a face no screen shows; the face picker says "flat 143 x 112 mm face")
_FACE_ID = re.compile(r"^(?:part_?\d+_)?(?:face|region)_?\d+$", re.I)


def _face_words(place: Mapping[str, Any]) -> str:
    """A place's CAD face as the face picker names it to the user: the plain words its producer wrote (`where`: "the
    flat face, 143 × 112 mm", cad/face_map.plain_label), or a named boundary ("inlet_wall" -> "inlet wall"). '' for
    a bare face id, which no screen shows."""
    said = " ".join(str(place.get("where") or "").split())
    if said:
        return said
    name = str(place.get("face") or "").strip()
    return "" if not name or _FACE_ID.match(name) else name.replace("_", " ").strip()


def _place_key(place: Mapping[str, Any]) -> str:
    return str(place.get("face") or place.get("where") or "")


def where_words(places: Iterable[Any] | None, *, count: bool = True) -> str:
    """WHERE ON THE PART, in plain words: " near the flat face, 143 × 112 mm", " near the round face, Ø15 mm and 2
    other places" - from places that carry their face in words (`where`); a place known only by its face's id is
    counted, never named: " at 4 spots" (`count`; nothing for one). '' when no place is given."""
    got = [p for p in (places or []) if isinstance(p, Mapping) and _place_key(p)]
    n = len({_place_key(p) for p in got})
    faces = list(dict.fromkeys(w for w in (_face_words(p) for p in got) if w))
    if not faces:
        return f" at {n} spots" if count and n > 1 else ""
    rest = n - 1
    return f" near {faces[0]}" + (f" and {rest} other place{'s' if rest > 1 else ''}" if rest > 0 else "")


def mended_line(mended: dict | None) -> str:
    """LAD-fea-19's mend in one line: "Mended 113 elements in place near the flat face, 40 × 25 mm". '' when nothing
    was mended."""
    m = mended if isinstance(mended, dict) else {}
    k = int(_num(m.get("elements")) or 0)
    if k <= 0:
        return ""
    return plain(f"Mended {k:,} element{'' if k == 1 else 's'} in place{where_words(m.get('places'))}") or ""


#: A build line that says a pass was mended in place, not thrown away: the run box shows it under the attempt's steps.
MENDED_UNIT = "mended"


async def amended(publish: Any, mended: dict | None, *, op_id: str = "") -> bool:
    """Say that a pass's few flat elements were mended where they were (one line under the attempt's steps)."""
    line = mended_line(mended)
    if not line:
        return False
    return await astep(publish, "say", line, n=int(_num((mended or {}).get("elements")) or 0), unit=MENDED_UNIT,
                       op_id=op_id)


#: THE NEW-ATTEMPT SIGNAL inside one build: a "plan" step counted in this unit. The run box reads it as "Attempt N",
#: with its words as the one line saying why and what happens next (ui/js/core/run_format.isNewTry).
ATTEMPTS_UNIT = "attempts"


async def atry(publish: Any, why: str, *, n: int, of: int | None = None, op_id: str = "") -> bool:
    """Say that a new attempt starts inside this build, why, and what it does next - one short plain line ("The first
    way could not meet every check · trying again a different way"). `n` is the attempt starting (2 or more), `of` how
    many the build may make when it knows."""
    return await astep(publish, "plan", why, n=max(2, int(n)), of=int(of) if of else None, unit=ATTEMPTS_UNIT,
                       op_id=op_id)


def length_words(m: float) -> str:
    """A cell size as an engineer reads it: "160 mm", "0.42 mm", "1.2 m"."""
    return f"{m:.3g} m" if m >= 1 else f"{m * 1e3:.3g} mm"


def cfd_plan_lines(*, internal: bool, cells: int | None = None, layers: int | None = None,
                   wake: bool = False, boxes: int = 0, cells_across: int | None = None,
                   base_m: float | None = None, wall_m: float | None = None) -> list[str]:
    """What a CFD plan decided, in plain words, from its own numbers (engines/snappy/drivers):
    the base cell and the finest wall cell when the case carries them."""
    from meshpipeline.events import cells_words

    out = ["The fluid fills the inside of your part, so I'm meshing the space within it." if internal
           else "The flow goes around your part, so I'm meshing the space around it."]
    if base_m and base_m > 0:
        finer = (f", refined down to about {length_words(wall_m)} at the walls"
                 if wall_m and 0 < wall_m < base_m else "")
        out.append(f"Base cells about {length_words(base_m)} across{finer}.")
    if internal and cells_across:
        out.append(f"At least {int(cells_across)} cells go across the narrowest passage, so the flow there is resolved.")
    if layers:
        out.append(f"{int(layers)} thin wall layers follow every wall, where the flow changes fastest.")
    if wake:
        out.append("The wake behind the part gets finer cells.")
    if boxes:
        out.append(f"{int(boxes)} more {'area gets' if int(boxes) == 1 else 'areas get'} finer cells where the flow needs them.")
    if cells:
        out.append(f"I expect about {cells_words(cells)} cells.")
    return [line for line in (plain(x) for x in out) if line]


def grid_plan_lines(plan: dict | None) -> list[str]:
    """What a thermal model's grid plan decided (engines/snapgrid/runner.plan_for), in plain words,
    from its own numbers: the detail level and cell limit, the cells through thin layers and across
    gaps, heat sources and openings, and how fast the cells may grow."""
    from meshpipeline.events import cells_words

    p = plan if isinstance(plan, dict) else {}

    def n(key):
        v = _num(p.get(key))
        return int(v) if v is not None and v > 0 else None

    def cells(k: int) -> str:
        return f"{k} cell{'s' if k != 1 else ''}"

    out: list[str] = []
    fid, top = str(p.get("fidelity") or "").strip().lower(), n("max_cells")
    if top:
        out.append(f"{fid.capitalize() + ' detail' if fid else 'The plan'}: up to {cells_words(top)} cells.")
    if n("min_cells_across"):
        out.append(f"At least {cells(n('min_cells_across'))} through every thin layer.")
    if n("gap_cells"):
        out.append(f"{cells(n('gap_cells'))} across every gap between parts.".capitalize())
    if n("hot_cells_across"):
        out.append(f"{cells(n('hot_cells_across'))} across every heat source.".capitalize())
    if n("opening_cells"):
        out.append(f"{cells(n('opening_cells'))} across every opening and fan.".capitalize())
    growth = _num(p.get("growth"))
    if growth and growth > 1:
        out.append(f"Cells grow by at most {growth:g} times from one to the next.")
    return [line for line in (plain(x) for x in out) if line]


def _criteria(keys) -> str:
    # each is a criterion's concern in the user's words, which may hold a comma of its own: "; " keeps them apart
    words = [str(k).replace("_", " ").strip() for k in keys if str(k).strip()]
    return "; ".join(words[:4]) + (f" and {len(words) - 4} more" if len(words) > 4 else "")


#: OpenFOAM's own checkMesh limits: past these the solver needs care (more correctors, a smaller step). The verdict's
#: own numbers (VER-new2: contracts/quality_limits), never restated here.
NON_ORTHO_LIMIT = _QL.NON_ORTHO_LIMIT
SKEWNESS_LIMIT = _QL.SKEWNESS_LIMIT


def three_figures(v: float) -> str:
    """A measured figure as the result panel says it (ui/js/viewer/result_panel.js `three`): three significant
    figures, half up from the record's digits (live run 3, 15 Dec: the run box said 0.24 beside a panel saying 0.245)."""
    from decimal import ROUND_HALF_UP, Decimal

    x = float(v)
    if x == 0 or x != x or abs(x) == float("inf"):
        return f"{x:g}"
    d = Decimal(repr(float(f"{x:.4g}")))
    q = Decimal(1).scaleb(d.adjusted() - 2)
    return f"{float(d.quantize(q, rounding=ROUND_HALF_UP)):g}"


def _num(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def layer_cover_words(q: Mapping[str, Any] | None) -> str | None:
    """THE RUN'S WALL-LAYER FIGURE, NAMED AS WHAT IT IS (RESULT-9). layer_coverage_pct is not one quantity: from
    snappyHexMesh's log ("overall", engines/snappy_hexmesh.parse_layer_coverage) it is the layer cells built out of
    the layer cells asked - not a share of the walls; its per-wall fallback ("per_patch_min") is the layer thickness
    reached on the wall with least; the other routes' figure is a share of the walls. The run box, the result
    panel's row and the chat's facts all say it in these words. None when the run measured none."""
    q = q if isinstance(q, Mapping) else {}
    cover = _num(q.get("layer_coverage_pct"))
    if cover is None:
        return None
    src = q.get("layer_coverage_source")
    if src == "overall":
        return f"{cover:.0f}% of the wall-layer cells asked were built"
    if src == "per_patch_min":
        return f"{cover:.0f}% of the layer thickness asked was reached on the wall with least"
    return f"Wall layers on {cover:.0f}% of the walls"


def wall_count(tw: float) -> str:
    """The elements through a wall as ONE figure on every screen - two significant figures: "0.86", "2.6", "12"
    (CHAT-N6, dev 12 Dec: the panel's "0.9" beside the note's and the chat's "0.86" for the same wall). The result
    panel rounds the same way (ui/js/viewer/result_panel.js wallCount)."""
    x = float(tw)
    n = round(x, 2 if abs(x) < 1 else 1 if abs(x) < 10 else 0)
    return f"{n:g}"


def wall_across(tw: float) -> str:
    """The thinnest wall in elements across it, ONE number and one wording on every screen (owner, 10 Dec: the chat
    said "2 elements thick" beside the panel's "2.6 elements across"): "2.6 elements across", "0.86 elements across",
    "1 element across" - the figure as wall_count gives it, as the result panel shows it."""
    n = wall_count(tw)
    return f"{n} element{'' if n == '1' else 's'} across"


def count_noun(q: dict | None) -> str:
    """What a mesh's measured count counts, in the user's word, from the executor's record (as quality_line reads
    it): "shell elements" for a shell mesh, "elements" for any other FEA mesh, "cells" for a flow mesh."""
    q = q if isinstance(q, dict) else {}
    fea = q["fea"] if isinstance(q.get("fea"), dict) else {}
    if _num(q.get("min_sicn")) is None and not fea:
        return "cells"
    model = fea["model"] if isinstance(fea.get("model"), dict) else {}
    if model.get("noun"):
        return str(model["noun"])             # NOTE-spec18: an analysis model's own word (bricks are "elements")
    counts = q["element_counts"] if isinstance(q.get("element_counts"), dict) else {}
    if fea.get("shell") and int(counts.get("solid") or 0) > 0:
        return "elements"                     # NOTE-spec20: plates AND tetrahedra are not all "shell elements"
    return "shell elements" if fea.get("shell") else "elements"


def quality_line(q: dict | None, past_limits: list[str] | None = None) -> str | None:
    """What the mesh's MEASURED quality says, in one plain line: the executor's own record
    (quality.json / the manifest's quality), never anything the reviewer wrote. None when there is
    nothing measured to say. FEA: inverted elements, the worst element (scaled Jacobian, 1 is
    perfect), elements through the thinnest wall; `past_limits` the verdict's FEA rows the mesh
    misses (good only when there is none). CFD: cells, worst non-orthogonality and skewness;
    `past_limits` the verdict's VER-2 rows the mesh misses - "good" only when it is given and
    empty (VER-26), never from the angle and skewness alone."""
    q = q if isinstance(q, dict) else {}
    fea: dict = q["fea"] if isinstance(q.get("fea"), dict) else {}
    sicn, no, sk = _num(q.get("min_sicn")), _num(q.get("max_non_ortho")), _num(q.get("max_skewness"))
    cells = int(_num(q.get("cells")) or 0)
    # WORD-tmp7: A BUILT COUNT IN FULL DIGITS ("32,418", never "32k") and the figures past a limit as a sentence of
    # their own after the measures - "...listed in the report: 32k shell elements" ended on a count that was no list
    past_said = _past_words(past_limits)
    if sicn is not None or fea:
        inverted = int(_num(q.get("fea_inverted")) or 0)
        if inverted > 0:
            return plain(f"{inverted:,} element{'' if inverted == 1 else 's'} {'is' if inverted == 1 else 'are'} "
                         "inside out, so no solver can use this mesh yet.")
        bits = [f"{cells:,} {'shell ' if fea.get('shell') else ''}elements"] if cells else []
        # the worst element is the scaled Jacobian, the figure the result screen and the report
        # show beside its limit (dev-areen 2026-10-30: the line said 0.33, the SICN, beside a 0.198)
        worst = _num(q.get("fea_min_scaled_jacobian"))
        worst = worst if worst is not None else sicn
        if worst is not None:
            bits.append(f"worst element {worst:.3g} (1 is perfect)")
        tw = _num(fea.get("through_wall_min"))
        if tw is not None:
            bits.append(f"the thinnest wall {wall_across(tw)}")
        if not bits:
            return None
        # THE VERDICT'S OWN LIMITS (demo dry run, 2 Nov: the line said "Quality looks good ... worst
        # element 0.00286" while the verdict listed that same figure under its 0.01 limit). The caller
        # passes the rows of engines/verdict_limits.fea_limits the mesh misses, read as the verdict and
        # the result screen read them; without them, the floor, the plan's rules and the walls decide
        if past_limits is not None:
            notes = bool(past_limits)
        else:
            notes = int(_num(q.get("elements_under_floor")) or 0) > 0 or bool(q.get("fea_rules_short")) \
                or (tw is not None and tw < 2)
        if notes:
            return plain(f"The mesh is valid: {', '.join(bits)}. {past_said or SOME_PAST}")
        return plain(f"Quality looks good: {', '.join(bits)}.")
    if no is None and sk is None:
        return None
    bits = [f"{cells:,} cells"] if cells else []
    if no is not None:
        bits.append(f"worst non-orthogonality {no:.0f}°")
    if sk is not None:
        bits.append(f"worst skewness {sk:.2g}")
    steep = (no is not None and no > NON_ORTHO_LIMIT) or (sk is not None and sk > SKEWNESS_LIMIT)
    # VER-26: "good" only from the WHOLE verdict - `past_limits` the VER-2 rows the mesh misses, read as the verdict
    # reads them (pipeline/executor._cfd_past_limits). Angle and skewness alone never make it: a mesh of good cubes
    # whose wall was a patchwork of fine and coarse slabs read "Quality looks good" (dev-areen elbow, 1 Dec)
    if steep:
        return plain(f"The mesh is built: {', '.join(bits)}. A few cells are steep, so the solver needs care with them.")
    if past_limits:
        return plain(f"The mesh is built: {', '.join(bits)}. {past_said}")
    if past_limits is None:
        return plain(f"The mesh is built: {', '.join(bits)}.")
    return plain(f"Quality looks good: {', '.join(bits)}.")


def quality_facts(q: dict | None, *, worst_limit: float | None = None) -> list[dict]:
    """THE REVIEW'S NUMBERS, the same kinds on every route (owner, 6 Dec): the count, the worst element against its
    limit, and the thinnest wall in elements (FEA, shells) or the wall layers (CFD) - receipt rows {label, value, why}
    the run box shows as its "Reviewing the mesh" facts. From the executor's own record only; [] when it has none."""
    q = q if isinstance(q, dict) else {}
    fea: dict = q["fea"] if isinstance(q.get("fea"), dict) else {}
    cells = int(_num(q.get("cells")) or 0)
    rows: list[dict] = []

    def row(label: str, why: str) -> None:
        line = plain(why)
        if line:
            rows.append({"label": label, "value": "", "why": line})

    if _num(q.get("min_sicn")) is not None or fea:
        if cells:
            # NOTE-spec28: in the mesh's own word - an analysis model of bricks is not "shell elements"
            model = fea["model"] if isinstance(fea.get("model"), dict) else {}
            row("Count", f"{cells:,} {str(model.get('count_noun') or '') or count_noun(q)}")
        worst = _num(q.get("fea_min_scaled_jacobian"))
        worst = worst if worst is not None else _num(q.get("min_sicn"))
        if fea.get("made_by") == "engineer":
            # ONE WORST NUMBER ON THE ENGINEER'S RUN (live run 2, 15 Dec: the run box said 0.13 and 0.057 - the scaled
            # Jacobian - beside a panel and a chat saying 0.27-0.38 and 0.143): the delivered mesh's measured minSICN,
            # against the engineer's own floor, the number the panel and the chat quote
            panel = (q.get("engineer") or {}).get("panel") or {}
            got = _num(panel.get("worst_shape"))
            worst = got if got is not None else _num(q.get("min_sicn"))
            worst_limit = _num(panel.get("floor"))
        if worst is not None:
            row("Worst element", f"Worst element {three_figures(worst)}"
                + (f" (limit {three_figures(worst_limit)}; 1 is perfect)" if worst_limit else " (1 is perfect)"))
        if worst is not None and worst_limit and worst < worst_limit:
            # THE REASON, IN PLAIN WORDS (live on dev, 18 Dec: "Not delivered" said no why): how many elements are
            # under the shape limit - the run box says it with "Not delivered" (ui/js/render/review_row.js)
            panel = (q.get("engineer") or {}).get("panel") or {}
            under = _num(panel.get("under_floor"))
            under = int(under if under is not None else (_num(q.get("elements_under_floor")) or 0))
            lead = (f"{under:,} element{'s are' if under != 1 else ' is'} under" if under
                    else "Elements are under")
            row("Why", f"{lead} the {three_figures(worst_limit)} shape limit (worst {three_figures(worst)})")
        tw = _num(fea.get("through_wall_min"))
        if tw is not None:
            row("Thinnest wall", f"Thinnest wall {wall_across(tw)}")
        # the measured notes, each saying where (the run box lists them under "The reviewer noted")
        for t in review_notes(q):
            row("Note", t)
        return rows
    if cells:
        row("Count", f"{cells:,} cells")
    no = _num(q.get("max_non_ortho"))
    if no is not None:
        row("Worst element", f"Worst cell angle {no:.0f}° (limit {NON_ORTHO_LIMIT:.0f}°)")
    layers = _num(q.get("layer_built") if not isinstance(q.get("layer_built"), bool) else None) \
        or _num(q.get("layers")) or _num(q.get("layer_count"))
    cover = _num(q.get("layer_coverage_pct"))
    said = layer_cover_words(q)                 # the figure named as what it is (a share of the walls only when it is)
    if layers and cover is not None and q.get("layer_coverage_source") in ("overall", "per_patch_min"):
        row("Wall layers", f"{int(layers)} wall layers asked: {said}")
    elif layers and cover is not None:
        row("Wall layers", f"{int(layers)} wall layers on {cover:.0f}% of the walls")
    elif said:
        row("Wall layers", said)
    elif layers:
        row("Wall layers", f"{int(layers)} wall layers")
    # the measured notes on a flow mesh too (a wrapped wall, said with where)
    for t in review_notes(q):
        row("Note", t)
    return rows


def review_notes(q: dict | None) -> list[str]:
    """THE MEASURED NOTES of a mesh, each saying where on the part (owner, 6 Dec: "notes say where"): the size grading
    past its limit (engines/fea_grading, quality.json `fea_size_jump`). The run box shows them with the review's notes,
    before the pictures."""
    q = q if isinstance(q, dict) else {}
    out: list[str] = []
    jump = q.get("fea_size_jump")
    fig: dict = jump if isinstance(jump, dict) else {}
    lim, top = _num(fig.get("limit")), _num(fig.get("max"))
    if fig.get("smooth") is False and lim:
        line = plain(f"Element sizes change faster than {lim:g}x from one element to the next"
                     f"{where_words(fig.get('places'))}" + (f" (at most {top:.1f}x)" if top else "")
                     + "; the mesh is valid")
        if line:
            out.append(line)
    wrap = wrap_note(q.get("wrap"))
    if wrap:
        out.append(wrap)
    return out


def wrap_note(w: dict | None) -> str:
    """WRAP-told in the run box: a mesh built on a wrapped surface, said as a note with where it strays most from the
    CAD (quality.json `wrap`: the hex core's wrapped wall, the inside wrap's fluid wall; the executor adds the rung's
    own wrap in the same shape). '' for no wrap, or a clean file re-meshed from its own triangles."""
    w = w if isinstance(w, dict) else {}
    if not w.get("wrapped"):
        return ""
    far = _num(w.get("wall_to_file_max_mm"))
    where = where_words(w.get("places"), count=False)
    spots = int(_num(w.get("bare_spots")) or 0)
    said = "Built on a wrapped surface laid over your CAD, not on your exact faces"
    if far:
        far_mm = f"{far:.0f}" if far >= 10 else f"{far:.2g}"
        said += f"; it sits up to {far_mm} mm from your CAD at the worst point{where}"
    elif where:
        said += f"; it strays most from your CAD{where}"
    if spots:
        said += f"; {spots:,} small spot{'' if spots == 1 else 's'} left uncovered"
    return plain(said) or ""


#: The receipt the review's numbers travel in (stage executor -> the "Reviewing the mesh" row).
QUALITY_TITLE = "The mesh"


#: WORD-tmp7: figures past a limit when the line is not told which
SOME_PAST = "Some figures are past a limit; the result lists them."


def _past_words(past_limits: list[str] | None) -> str:
    """'1 figure is past a limit; the result lists it.' / '6 figures are past a limit; the result lists them.' ("" with
    none, or none given)."""
    n = len(past_limits or [])
    if not n:
        return ""
    return ("1 figure is past a limit; the result lists it." if n == 1
            else f"{n:,} figures are past a limit; the result lists them.")


def review_line(*, passed: bool, failed_axes=(), rebuild_axes=(), blocking_axes=(), asks_missed: int = 0,
                asks_total: int = 0) -> str:
    """The review's finding in one plain line, from the criteria it checked (never the reviewer's prose). NOTE-xx:
    `asks_missed` of the `asks_total` things the user typed were not met on the built mesh - then the line never says
    the brief passes."""
    if passed and asks_missed:
        # WORD-tmp1: the same words as the result's headline (engines/mesh_requirements.asks_missed_words)
        from meshpipeline.engines.mesh_requirements import asks_missed_words
        n, of = int(asks_missed), int(asks_total or asks_missed)
        return f"The review found the mesh sound, but {asks_missed_words(n, of)}; the result says which."
    if passed:
        return "The review checked the mesh against your brief, and it passes."
    if blocking_axes:
        return f"The review found this mesh answers a different problem, on: {_criteria(blocking_axes)}."
    # COUNTED, NOT TITLED (dev-areen tee, 3 Dec): a criterion's concern is the title of its FAILURE ("The near-wall
    # cells ... are missing") and read over a finding of 93% layer coverage; its key ("near wall layers generated") is
    # no words at all. The points themselves are the reviewer's, told with the result. Nor is a pass promised here:
    # whether one runs is decided after the review, and the run box says which happened.
    if rebuild_axes:
        return f"The review found {_points(rebuild_axes)} to fix."
    if failed_axes:
        return f"The review noted {_points(failed_axes)}; the result lists them."
    return "The review noted points the delivery will list."


def _points(keys) -> str:
    n = len([k for k in keys if str(k).strip()])
    return "one point" if n == 1 else f"{n} points"


def pass_words(n: int, most: int) -> str:
    """A counted pass: "Pass 2 of up to 6"."""
    return f"Pass {int(n)} of up to {int(most)}"


__all__ = ["ATTEMPTS_UNIT", "KINDS", "MAX_CHARS", "MENDED_UNIT", "QUALITY_TITLE", "amended", "atry", "mended_line",
           "reason_words", "review_notes", "where_words", "wrap_note", "quality_facts", "STAGES", "UNKNOWN_STAGE", "again_words", "asay", "astep", "count_noun", "leaks",
           "machine_words",
           "pass_words", "plain", "plan_lines", "quality_line", "retry_line", "review_line", "cfd_plan_lines",
           "grid_plan_lines", "layer_cover_words", "length_words", "soften",
           "stage_words", "still_words"]
