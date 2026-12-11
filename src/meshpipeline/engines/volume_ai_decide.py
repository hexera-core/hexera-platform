# Responsibility: AIVOL-4 - ask the vision model what to do with one SECTION of a finished solid FEA or CFD mesh: ok, fix with one local change from the menu (and its arguments), a CAD defect, or a tool we lack (in its own words); validate the answer, never raise.
# Owns: the FEA and CFD tool menus (every operation the marked-region path offers today, marked "truly local today" or "whole part re-meshed with a local size change", plus the tools being built and not built yet), the decide prompt's assembly from prompts/volume_ai_loop/*.txt, the reference sheet for the mesh kind, the key line.
# Boundaries: reuses the shell loop's brain as it is (engines/shell_ai_decide: the menu text and function schema, the answer reading and argument validation, Usage, Decision, the image block) - it changes none of it; the model is reached ONLY through the product's visual reviewer route (contracts/model_inference.call_reviewer_with_tools), so the decision cache records and replays each round. It orders nothing itself: the decision is the order a careful user would give through a mark.
# Collaborates with: engines/volume_ai_find (sections and facts), engines/volume_ai_pictures (the picture), the lab sheets.
"""AIVOL-4: THE MODEL'S CALL ON ONE SECTION.

The model sees the section picture (wall | CAD | cut), the finder's facts, the whole mesh's summary, the written
standard for its kind (FEA or CFD) and the labelled reference sheet, and calls `decide`:
    verdict ok | fix | model_defect | need_tool, tool, args, reason, sure, (defect | wanted)
`model_defect` here means the cause is the CAD (a sliver, a gap, a micro edge), not the mesh. A tool marked "being
built" or "not built yet" may be chosen: the choice is counted (which tools to build next) and never run.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
from pathlib import Path

from meshpipeline.engines import shell_ai_decide as SD
from meshpipeline.engines.shell_ai_decide import Decision, Usage

logger = logging.getLogger(__name__)

RULE = "AIVOL-4"
_PROMPTS = Path(__file__).resolve().parent.parent / "prompts" / "volume_ai_loop"
EXAMPLES_DIR = _PROMPTS / "examples"

#: how each operation acts on the mesh today
LOCAL = "truly local today"
WHOLE = "today: the whole part is meshed again with a local size change"
BUILDING = "being built (truly local; your choice is counted, not run)"
NOT_BUILT = "not built yet (your choice is counted, not run)"

_DIRECTION = {"type": "str", "about": "finer | coarser | size"}
_FACTOR = {"type": "float | None", "range": "0.2-3", "default": 0.5,
           "about": "the size there over what it has now (finer < 1, coarser > 1)"}
_SIZE = {"type": "float | None", "range": "0.0001-100000", "about": "a set element / cell size there, mm"}
_RADIUS = {"type": "float | None", "range": "0-100000",
           "about": "a ball of this radius (mm) at the section's centre; leave out for the section's own faces"}

FEA_TOOLS: dict[str, dict] = {
    "size_here": {
        "description": f"Finer, coarser or a set size on the section's CAD faces, or in a ball at its centre "
                       f"(fea_part_sizes, the mark's finer / coarser / size ask). [{WHOLE}]",
        "use_when": "a hole, fillet, notch or curved face has too few elements round it; a stress raiser is no "
                    "finer than round it; a wall needs smaller elements to get more through it",
        "args": {"direction": _DIRECTION, "factor": _FACTOR, "size_mm": _SIZE, "radius_mm": _RADIUS}},
    "size_on_edges": {
        "description": f"Finer along the CAD edges in the section (fea_part_sizes.edge_asks). [{WHOLE}]",
        "use_when": "a sharp or filleted edge line (a root, an inside corner, a joint's edge) needs a finer row",
        "args": {"factor": _FACTOR}},
    "better_quality_here": {
        "description": f"Reshape the elements in a ball: inner nodes moved only when the worst element round them "
                       f"gets better; nothing added or removed (gmsh/fea_mark_quality.improve). [{LOCAL}]",
        "use_when": "a few poor elements (flat, sliver, large angle) where the sizes are right",
        "args": {"radius_mm": _RADIUS}},
    "remesh_size": {
        "description": f"Cut out the elements in the section (or a ball), keep the cut's boundary frozen, refill at "
                       f"the size given (or the factor of the size there now), the area grown so the size grades into "
                       f"the mesh round it; surface nodes stay on the CAD; every element outside is kept bit for bit; "
                       f"refused unless no more elements are past a limit (gmsh/fea_region_tools remesh_size). "
                       f"[{LOCAL}]",
        "use_when": "a hole, fillet, notch, curved face or edge row needs smaller (or larger) elements; a stress "
                    "raiser is no finer than round it",
        "args": {"size_mm": _SIZE, "factor": _FACTOR, "radius_mm": _RADIUS}},
    "improve_quality": {
        "description": f"Cut out and refill the elements in the section for shape alone, outside frozen; the area "
                       f"grows by one or two element layers when the worst element sits against the kept mesh "
                       f"(gmsh/fea_region_tools improve_quality). [{LOCAL}]",
        "use_when": "poor elements that moving nodes cannot mend (slivers locked between faces)",
        "args": {"radius_mm": _RADIUS}},
    "n_through_wall": {
        "description": f"N elements through this wall here, refined mostly near the section's surface on a deep "
                       f"wall, the rest frozen (gmsh/fea_region_tools n_through_wall). [{LOCAL}]",
        "use_when": "a thin wall or a root with too few elements through it",
        "args": {"count": {"type": "int", "range": "2-8",
                           "about": "elements through the wall: the count the finder says to aim at, no more - one "
                                    "more through costs several times the elements"},
                 "radius_mm": _RADIUS}},
    "edge_band": {
        "description": f"Bands parallel to an edge of the part: the flagged area that runs along the edge is "
                       f"re-meshed by the distance from that edge - finest at the edge, each band farther in a little "
                       f"coarser, growing smoothly into the mesh round it; every element outside kept bit for bit "
                       f"(gmsh/fea_region_tools edge_band, VER-mark31). [{LOCAL}]",
        "use_when": "a wall that thins towards an edge (a blade's trailing edge, a lip, a knife edge) with too few "
                    "elements through it, or any change wanted in a strip along an edge - never round patches along "
                    "an edge",
        "args": {"count": {"type": "int | None", "range": "2-8",
                           "about": "elements through the wall, band by band (give this or size_mm): the count "
                                    "the finder says to aim at, no more - one more through costs several times "
                                    "the elements"},
                 "size_mm": {"type": "float | None", "range": "0.0001-100000",
                             "about": "instead of count: the element size at the edge, mm"},
                 "reach_mm": {"type": "float | None", "range": "0.001-100000",
                              "about": "how far in from the edge the bands hold, mm; leave out for the flagged "
                                       "area's own depth"}}},
}

CFD_TOOLS: dict[str, dict] = {
    "size_on_faces": {
        "description": f"Finer, coarser or a set cell size on the section's wall faces / their patch (snappy part "
                       f"levels, cfMesh localRefinement, hex core mark_sizing; the mark's finer / coarser / size "
                       f"ask). [{WHOLE}]",
        "use_when": "the wall here is too coarse to follow the CAD (a rounded sharp edge, a wall off the CAD), or "
                    "a gap needs more cells across and its walls set the size",
        "args": {"direction": _DIRECTION, "factor": _FACTOR, "size_mm": _SIZE}},
    "wake_box": {
        "description": f"A refinement box behind the body, 3 body lengths along the flow, finer or a set size only "
                       f"(cfd_requirements' notes wake box). [{WHOLE}]",
        "use_when": "an external body's wake is too coarse",
        "args": {"size_mm": _SIZE}},
    "layers_here": {
        "description": f"More layers or a thinner first layer on the marked walls (mark_rework: OpenFOAM's "
                       f"refineWallLayer splits the wall's first cells in place; on hex core the plan carries "
                       f"layer marks and the mesh is built again). [{LOCAL} on snappy / cfMesh; {WHOLE} on hex "
                       f"core]",
        "use_when": "the boundary layer is missing, too thin a stack or collapsed over an area",
        "args": {"layers_more": {"type": "int | None", "range": "1-10", "about": "layers to add"},
                 "first_factor": {"type": "float | None", "range": "0.1-0.95",
                                  "about": "the first layer's height over what it has now"}}},
    "better_quality_here": {
        "description": f"Move the free inner points of the poor cells in the section and the ring of cells round "
                       f"them (walls and wall layers held, nothing added or removed), each move kept only when the "
                       f"worst cell it changes gets better; the whole change undone unless the mesh check, "
                       f"non-orthogonality and skewness stay within limits and no cell beyond the ring changed "
                       f"(engines/cfd_local_quality.better_quality_here). Cannot change sizes. [{LOCAL}]",
        "use_when": "a few poor cells (non-orthogonal, skewed) where sizes and layers are right",
        "args": {"metric": {"type": "str | None", "about": "non_orthogonality | skewness | aspect_ratio | (empty: worst)"}}},
    "refine_box": {
        "description": f"Make the cells in the section's box smaller in place, every cell outside kept exactly "
                       f"(engines/cfd_local_refine.local_refine: hexahedra and prisms off the wall split into 8 with "
                       f"2:1 at the box's edge; a tetrahedral region is cut out and re-filled finer, its skin kept; "
                       f"wall-layer cells never touched; undone unless checkMesh, non-orthogonality and skewness "
                       f"stay within limits). Each level halves the cell size once. Cannot move the wall or "
                       f"coarsen. [{LOCAL}]",
        "use_when": "a volume region (not the wall itself) needs smaller cells: a gap's middle, a wake, a size jump "
                    "in the core, round a body",
        "args": {"levels": {"type": "int | None", "range": "1-2", "default": 1,
                            "about": "times the cells are halved"}}},
    "refine_near_patch": {
        "description": f"Make the core cells within a distance of the section's wall patch smaller, the same way "
                       f"as refine_box (the layer cells are left as they are). [{LOCAL}]",
        "use_when": "the cells just off a wall, past its layers, are too coarse along a whole patch",
        "args": {"distance_mm": {"type": "float | None", "range": "0.001-100000",
                                 "about": "how far from the patch, mm (default: 3 local cells)"},
                 "levels": {"type": "int | None", "range": "1-2", "default": 1,
                            "about": "times the cells are halved"}}},
    "edge_band": {
        "description": f"Make the cells along the wall edge that runs through the section smaller, in bands by "
                       f"distance from that edge - a strip that follows the edge, never a ball round a point "
                       f"(engines/cfd_edge_band.edge_band: the edge is read from the mesh's own walls, where two "
                       f"wall faces meet at more than 30 degrees - a straight edge, a rim's circle or a curved "
                       f"edge alike; the band at the edge is halved `levels` times, each band further out once "
                       f"less; the cells are split or re-filled the same way as refine_box, every cell outside "
                       f"kept exactly, wall-layer cells never touched). New wall points stay on the wall's flat "
                       f"faces: it does not sharpen a rounded edge or move the wall. [{LOCAL}]",
        "use_when": "the cells along a sharp edge of the wall are too coarse for the flow there: a trailing or "
                    "leading edge, a lip, a step's corner, a hole's or an inlet's rim",
        "args": {"levels": {"type": "int | None", "range": "1-2", "default": 1,
                            "about": "bands: times the cells at the edge are halved (each one more is about 8 "
                                     "times the cells there)"},
                 "reach_mm": {"type": "float | None", "range": "0.001-100000",
                              "about": "how far from the edge the bands hold, mm (default: 3 local cells a band)"},
                 "whole_edge": {"type": "bool | None", "default": False,
                                "about": "true: follow the edge beyond the section to its ends, until it turns a "
                                         "corner; false: only the part in the section"}}},
}


#: what each tool's change is (the asks a person makes with a mark): a tool that re-meshes the whole part is offered
#: only for the asks no local tool (built or being built) serves, so one ask has one tool and the model's choice
#: cannot wobble between a whole re-mesh and a local edit of the same change
SERVES: dict[str, dict[str, set[str]]] = {
    "fea": {"size_here": {"finer", "coarser"}, "size_on_edges": {"finer"}, "better_quality_here": {"quality"},
            "remesh_size": {"finer", "coarser"}, "improve_quality": {"quality_refill"},
            "n_through_wall": {"through"}, "edge_band": {"through", "finer"}},
    "cfd": {"size_on_faces": {"wall_finer", "wall_coarser"}, "wake_box": {"volume_finer"}, "layers_here": {"layers"},
            "better_quality_here": {"quality"}, "refine_box": {"volume_finer"}, "refine_near_patch": {"volume_finer"},
            "edge_band": {"volume_finer"}},
}


def _is_local(spec: dict) -> bool:
    d = str(spec.get("description", ""))
    return any(s.split(" (")[0] in d for s in (LOCAL, BUILDING))


def menu_for(kind: str) -> dict:
    """The menu the model sees: every local tool; a whole re-mesh tool only for the asks no local tool serves (with
    its direction narrowed to those), or not at all."""
    full = FEA_TOOLS if kind == "fea" else CFD_TOOLS
    serves = SERVES["fea" if kind == "fea" else "cfd"]
    covered = set().union(*(serves.get(n, set()) for n, s in full.items() if _is_local(s)))
    out: dict[str, dict] = {}
    for name, spec in full.items():
        if _is_local(spec):
            out[name] = spec
            continue
        left = serves.get(name, set()) - covered
        if not left:
            continue
        if left != serves.get(name, set()) and "direction" in (spec.get("args") or {}):
            only = sorted(left & {"finer", "coarser"})
            spec = {**spec, "directions": only,
                    "description": spec["description"] + f" Offered here only to go {' or '.join(only)}: a local "
                    "tool does the rest.",
                    "args": {**spec["args"], "direction": {"type": "str", "about": " | ".join(only)}}}
        out[name] = spec
    return out


def status_of(menu: dict, tool: str) -> str:
    d = str(menu.get(tool, {}).get("description", ""))
    for s, name in ((BUILDING, "being built"), (NOT_BUILT, "not built yet"), (LOCAL, "truly local today"),
                    (WHOLE, "whole part re-meshed today")):
        if s.split(" (")[0] in d:
            return name
    return ""


def _menu_text(menu: dict) -> str:
    """The shell loop's menu text, with each tool's use_when line."""
    lines = []
    for name in sorted(menu):
        spec = menu[name]
        lines.append(f"- {name}: {spec['description']}")
        if spec.get("use_when"):
            lines.append(f"    use_when: {spec['use_when']}")
        for arg, a in (spec.get("args") or {}).items():
            lines.append(SD._arg_line(arg, a))
    return "\n".join(lines)


def schema(menu: dict) -> dict:
    """The shell loop's `decide` schema for this menu, without the shell's surface rectangle, the defect said as a
    CAD defect."""
    s = copy.deepcopy(SD.decide_schema(menu))
    props = s["function"]["parameters"]["properties"]
    props.pop("box", None)
    props["defect"]["description"] = ("model_defect only: what is wrong with the CAD (not the mesh) and where, one "
                                      "line")
    s["function"]["description"] = "Your decision for this section: leave it (ok), change it with one tool, a CAD " \
                                   "defect, or a tool we lack."
    return s


def prompt_text(kind: str) -> str:
    text = (_PROMPTS / "decide.txt").read_text(encoding="utf-8")
    std = (_PROMPTS / f"standard_{kind}.txt").read_text(encoding="utf-8").strip()
    return text.replace("{standard}", std).replace("{tools}", _menu_text(menu_for(kind))).replace(
        "{kind}", "solid FEA" if kind == "fea" else "CFD")


def _h(text: str, n: int = 12) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:n]


def key_line(*, geometry: str, sig: str, kind: str) -> str:
    return (f"Key: geometry {SD._grouped(_h(geometry))}; section {SD._grouped(sig[:12])}; prompt "
            f"{SD._grouped(_h(prompt_text(kind)))}.")


def reference_sheet(kind: str) -> bytes:
    p = EXAMPLES_DIR / f"sheet_{kind}.png"
    try:
        return p.read_bytes()
    except OSError:
        return b""


def messages(*, kind: str, sec, summary: list[str], picture: bytes, geometry: str, notes: str = "",
             examples: bool = True, tried: str = "") -> list[dict]:
    lines = [key_line(geometry=geometry, sig=sec.signature, kind=kind),
             "The whole mesh:", *[f"- {s}" for s in summary],
             f"Section {sec.label} ({', '.join(sec.kinds)}){' ' + sec.where if sec.where else ''}:",
             *[f"- {f}" for f in sec.facts],
             f"- its box: centre [{', '.join(f'{x:.2f}' for x in sec.centre)}] mm, half sizes {sec.half_u_mm:.1f} x "
             f"{sec.half_v_mm:.1f} x {sec.half_w_mm:.1f} mm; local size about {sec.h_mm:.3g} mm.",
             "The user's notes about the mesh: " + (notes.strip() if notes and notes.strip() else "(none)")]
    if tried and tried.strip():
        # AIVOL-9: the loop's own round before - the change ordered here, run, and not kept, with the tool's words -
        # so the next order is a different change (or none), never the same one again
        lines.append("Already tried here and NOT kept (the mesh is as it was): " + tried.strip()
                     + " Order a different change that avoids that reason, or none.")
    content: list[dict] = [{"type": "text", "text": "\n".join(lines)}]
    if picture:
        content.append(SD._image(picture))
    sheet = reference_sheet(kind) if examples else b""
    if sheet:
        content.append({"type": "text", "text": "Reference sheet (labelled examples, not of this part; green label "
                                                "= good, red = bad, each with its reason):"})
        content.append(SD._image(sheet))
    return [{"role": "system", "content": prompt_text(kind)}, {"role": "user", "content": content}]


def _fallback(why: str) -> Decision:
    return Decision(verdict="need_tool", tool="", args={}, box=None, reason=f"no usable answer: {why}",
                    source="fallback", sure=False, wanted="")


async def decide(*, kind: str, sec, summary: list[str], picture: bytes, geometry: str, usage: Usage,
                 notes: str = "", call=None, examples: bool = True, job_id: str = "", user_id: str = "",
                 tried: str = "") -> Decision:
    """AIVOL-4: one section's decision, validated by the shell loop's rules. No usable answer: a `need_tool`
    marked source "fallback" (nothing is ordered without a look)."""
    menu = menu_for(kind)
    msgs = messages(kind=kind, sec=sec, summary=summary, picture=picture, geometry=geometry, notes=notes,
                    examples=examples, tried=tried)
    try:
        r = await (call or SD._default_call())(messages=msgs, tools=[schema(menu)], job_id=job_id, user_id=user_id)
    except Exception as exc:  # noqa: BLE001 - the model being down is never fatal
        logger.warning("volume AI loop: the decide call failed: %s", exc)
        r = None
    source = usage.add(r)
    raw, text = SD._answer(r, "decide")
    if raw is None:
        d = _fallback("the model did not answer" if source == "failed" else "the answer could not be read")
        d.raw = text
        return d
    raw = {k: v for k, v in raw.items() if k != "box"}
    clean, problems = SD.validate(raw, menu, sec, set())
    if clean.get("tool") and "direction" in (clean.get("args") or {}):
        allowed = menu.get(clean["tool"], {}).get("directions") or ("finer", "coarser", "size")
        if str(clean["args"]["direction"]).strip().lower() not in allowed:
            problems.append(f"direction must be one of {', '.join(allowed)}")
    if problems:
        d = _fallback("; ".join(problems))
        d.problems, d.raw = problems, text
        return d
    return Decision(verdict=clean["verdict"], tool=clean["tool"], args=clean["args"], box=None,
                    reason=clean["reason"], source=source, sure=bool(clean["sure"]), raw=text,
                    defect=clean["defect"], wanted=clean["wanted"])


def record(dec: Decision, kind: str) -> dict:
    d = dec.as_dict()
    d["tool_status"] = status_of(menu_for(kind), dec.tool) if dec.tool else ""
    return json.loads(json.dumps(d, default=str))


__all__ = ["BUILDING", "CFD_TOOLS", "FEA_TOOLS", "LOCAL", "NOT_BUILT", "RULE", "WHOLE", "decide", "menu_for",
           "messages", "prompt_text", "record", "schema", "status_of"]
