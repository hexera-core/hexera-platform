# Responsibility: The engineer's tools as the model sees them: LOOK (pictures, parts, faces and edges, measured sizes, the plan, the engines), ACT (the mesher's own controls) and the flow (state the plan, build, decide, report, ask).
# Boundaries: declarations only; engineer/session.py carries each call out. Nothing here lists what a user may ask:
#             a tool is a mesher control or a measurement, and the model maps any words onto them.
# Collaborates with: engineer/session.py, engineer/controls.py, engineer/acceptance.py.
from __future__ import annotations

from typing import Any

from meshpipeline.engineer.controls import EXPORTS_BUILT

_PLACE = {"description": "a part 'P3', a face 'F12', an edge 'E7', 'all', or a region in mm: "
                         "{'box': [xmin,ymin,zmin,xmax,ymax,zmax]} | {'sphere': [x,y,z,r]} | {'point': [x,y,z], "
                         "'radius_mm': r} | {'cylinder': [x1,y1,z1,x2,y2,z2,r]} | {'cone': [x1,y1,z1,x2,y2,z2,r1,r2]} "
                         "(a cone: r1 at the first end, r2 at the second, 0 at a tip)"}
_PLACES = {"type": "array", "items": _PLACE}
_SOURCE = {
    "type": "object",
    "description": "where a number came from: {'from': 'user', 'quote': exact words} | {'from': 'measured', "
                   "'look': 'L4'} | {'from': 'derived', 'how': 'one line: which measurement or words, and the "
                   "arithmetic'}",
    "properties": {"from": {"type": "string", "enum": ["user", "measured", "derived"]},
                   "quote": {"type": "string"}, "look": {"type": "string"}, "how": {"type": "string"}},
    "required": ["from"],
}


def _sources(*keys: str) -> dict[str, Any]:
    return {"type": "object", "description": "one source per number: " + ", ".join(keys),
            "properties": dict.fromkeys(keys, _SOURCE), "required": list(keys)}


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required}}}


_CAMERA = {"type": "string", "description": "'user' (what the user sees now), or front, back, left, right, top, "
                                            "bottom, iso, iso_back"}

LOOK = [
    _tool("look_parts", "The part list: every part's number, name, size, position, volume, what it touches, and "
          "where it sits on the user's screen (x -1 left .. +1 right, y -1 bottom .. +1 top, depth 0 near .. 1 far).",
          {"camera": _CAMERA}, []),
    _tool("look_faces_edges", "Faces and edges: kind (Plane, Cylinder, BSpline...), area or length, radius, width, "
          "thickness, the wedge angle at an edge, neighbours, owning parts, and where each sits on screen. Give "
          "`of` (parts/faces/edges) or `near` (a point and radius).",
          {"of": {"type": "array", "items": {"type": "string"}},
           "near": {"type": "object", "properties": {"point": {"type": "array", "items": {"type": "number"}},
                                                     "radius_mm": {"type": "number"}}},
           "want": {"type": "string", "enum": ["both", "faces", "edges"]},
           "limit": {"type": "integer"}, "camera": _CAMERA}, []),
    _tool("look_picture", "A picture of the part, or of a built mesh coloured by element size, with numbered labels. "
          "Label 'parts', 'faces', 'edges' or a list of numbers; highlight places in red.",
          {"show": {"type": "string", "enum": ["part", "mesh"]},
           "build": {"type": "string", "description": "which build's mesh: 'latest', 'best', 'delivered', an id, or a build of the part by its number ('#5', a family's or study's too)"},
           "camera": _CAMERA,
           "label": {"description": "'parts' | 'faces' | 'edges' | a list such as ['parts', 'E7', 'F3']"},
           "highlight": {"type": "array", "items": {"type": "string"}},
           "section": {"type": "object", "description": "with show 'mesh': cut the mesh by a plane across x, y or z "
                       "as the user's Section does - whole elements kept on one side, the elements cut through drawn "
                       "on the plane with their edges - to count elements across a wall or see bad ones inside. "
                       "at_mm: where (the middle unless set); keep: 'below' (default) or 'above'. Without a camera "
                       "it looks at the cut face. On a FLOW mesh it is a straight-on cut: the cells the plane cuts, "
                       "coloured by size, the layer top as a dark blue line, the CAD's line in red, cells past the "
                       "non-orthogonality limit in magenta and the worst in view in orange; centre_mm [x, y, z] and "
                       "radius_mm frame it (a few mm for the layers at an edge, the part's size for the grading).",
                       "properties": {"axis": {"type": "string", "enum": ["x", "y", "z"]},
                                      "at_mm": {"type": "number"},
                                      "keep": {"type": "string", "enum": ["below", "above"]},
                                      "centre_mm": {"type": "array", "items": {"type": "number"}},
                                      "radius_mm": {"type": "number"}}}}, []),
    _tool("look_mesh_sizes", "Measured element size (mean edge length per element, mm) of a built mesh on parts, "
          "faces, edges or regions, and at points; with the count, kinds and quality.",
          {"build": {"type": "string", "description": "'latest', 'best', 'delivered', an id, or a build of the part by its number ('#5')"},
           "where": _PLACES,
           "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}}}, []),
    _tool("look_bad_elements", "The worst-shaped elements of a built mesh and every one under the product's "
          "shape limit: each one's shape value (FEA: the scaled Jacobian of its corners; flow: gmsh minSICN; 1 is "
          "ideal), kind, size, shortest edge, the part, "
          "the CAD faces / edges it touches (or the nearest face and how deep when it is inside), coordinates and "
          "the size of the elements round it; with close-up pictures of the worst spots, faces and edges labelled.",
          {"build": {"type": "string", "description": "'latest', 'best', 'delivered', an id, or a build of the part by its number ('#5')"},
           "count": {"type": "integer", "description": "how many to list (20 unless set)"},
           "closeups": {"type": "integer", "description": "close-up pictures of the worst spots (3 unless set)"}},
          []),
    _tool("look_y_plus", "The first layer height for a y+ (CFD), worked out by the platform's own wall estimate: a "
          "flat plate for a flow round a body (on its length), a smooth pipe for a flow through one (on its "
          "diameter). Give the speed and the fluid (air or water) or its kinematic viscosity. The result's look "
          "id is the source of a first_mm.",
          {"y_plus": {"type": "number"}, "speed_m_s": {"type": "number"}, "length_mm": {"type": "number"},
           "fluid": {"type": "string", "enum": ["air", "water"]}, "nu_m2_s": {"type": "number"},
           "flow": {"type": "string", "enum": ["external", "internal"]}}, ["y_plus", "length_mm"]),
    _tool("look_views", "Look at a built mesh: the views you choose, drawn as one numbered sheet with a caption per "
          "view. Each build lists its bad spots (S1, S2 ...: worst shapes, inverted elements, growth jumps, layer "
          "gaps, thin walls short of elements, places where the size missed the ask). Show the ones you want to see, "
          "the places the user named, the places this part needs (holes, fillets, sharp edges, tips, trailing edges, "
          "gaps) and a whole view or two (a whole view of a fine mesh is mostly colour: judge the close-ups).",
          {"build": {"type": "string", "description": "'latest', 'best', 'delivered', an id, or a build of the part by its number ('#5')"},
           "show": {"type": "array", "description": "in order, at most 12: a spot id ('S2'); a face or edge ('F12', "
                    "'E7'); a whole view ('user', 'opposite', 'front', 'back', 'left', 'right', 'top', 'bottom', "
                    "'iso', 'iso_back'); or {why, where: [faces / edges] or at_mm: [x, y, z], radius_mm}; or, on a "
                    "flow mesh, an opening by its patch name ('inlet'), or a cut through it: {why, cut: {axis: 'x'|'y'|'z', at_mm, centre_mm: [x, y, z], "
                    "radius_mm}} - the layers, the grading and the cells inside, which a view of the wall cannot show",
                    "items": {}}}, ["show"]),
    _tool("look_record", "The job record: every message said in this conversation (both sides, in order), every "
          "mesh built with its settings and measured numbers, which one was delivered at each turn, the locked "
          "checklists, every decision and review verdict. Read it for 'last time', 'the one before', 'what was the "
          "plan'.", {"builds": {"type": "array", "items": {"type": "string"},
                                "description": "only these builds' full numbers (all, in short, unless set)"}}, []),
    _tool("look_plan", "The commands set now, the locked acceptance list, every build so far with its numbers, "
          "the engine, the delivered mesh, the time used.", {}, []),
    _tool("look_engines", "Every engine for this job, described by its cells, layers, speed, what it is good at "
          "and its limits.", {}, []),
]

ACT = [
    _tool("set_size", "Element size on places (a part's size holds through its volume; a face, edge or region "
          "gets its size and grows back at the growth rate). 'all' sets every part. A later command on the same "
          "place wins.",
          {"where": _PLACES, "size_mm": {"type": "number"}, "sources": _sources("size_mm")},
          ["where", "size_mm", "sources"]),
    _tool("set_graded_size", "A size that changes with distance from places: near_mm at them, far_mm at over_mm "
          "away (linear between). With `within` (parts), it is THE size through those parts; without, it only "
          "refines near the places.",
          {"from": _PLACES, "near_mm": {"type": "number"}, "far_mm": {"type": "number"},
           "over_mm": {"type": "number"}, "within": {"type": "array", "items": {"type": "string"}},
           "sources": _sources("near_mm", "far_mm", "over_mm")},
          ["from", "near_mm", "far_mm", "over_mm", "sources"]),
    _tool("set_expression_size", "A size given by a gmsh expression of x, y, z in mm (for example "
          "'0.5 + 2.5*Fabs(y-100)/100'), through `within` parts or everywhere it is finer.",
          {"expression": {"type": "string"}, "within": {"type": "array", "items": {"type": "string"}},
           "sources": _sources("expression")}, ["expression", "sources"]),
    _tool("set_automatic_refinement", "Switch the mesher's automatic refinement on or off on places ('all' by "
          "default). On: curved faces get points_per_circle elements round a full circle, thin walls "
          "elements_through_thickness - each the engine's own default unless set (look_engines: "
          "defaults_when_unset).",
          {"on": {"type": "boolean"}, "where": _PLACES, "points_per_circle": {"type": "integer"},
           "what": {"type": "array", "description": "which refinement: curvature (curved faces), sharp_edges, "
                    "thin (thin edges and walls); all three when left out",
                    "items": {"type": "string", "enum": ["curvature", "sharp_edges", "thin"]}},
           "elements_through_thickness": {"type": "integer"},
           "sources": {"type": "object", "properties": {"points_per_circle": _SOURCE,
                                                         "elements_through_thickness": _SOURCE}}},
          ["on"]),
    _tool("set_layers", "Boundary layers (CFD) on wall places: count, first layer height, growth, total height. "
          "count 0 removes them. On the hex core: 'all' for the whole wall, or chosen faces - one call per group, "
          "each with its own count and first height; faces no group names get the whole-wall layers, else none.",
          {"where": _PLACES, "count": {"type": "integer"}, "first_mm": {"type": "number"},
           "growth": {"type": "number"}, "total_mm": {"type": "number"},
           "builder": {"type": "string", "enum": ["auto", "grown_on_wall", "cell_by_cell"],
                       "description": "hex core, whole wall: which layer builder starts (look_engines: "
                                      "layer_routes); the others follow if it gives no clean mesh"},
           "sources": {"type": "object", "properties": dict.fromkeys(("count", "first_mm", "growth", "total_mm"),
                                                                       _SOURCE)}},
          ["where", "count"]),
    _tool("set_growth", "How fast sizes grow away from a finer place, per element (about 1.2-1.5).",
          {"rate": {"type": "number"}, "sources": _sources("rate")}, ["rate", "sources"]),
    _tool("set_elements", "Element shape and order. FEA on gmsh: 'tetrahedra', 'hexahedra' (block-shaped parts), "
          "'hexahedra_by_splitting'; order 1 or 2. CFD shapes come with the engine.",
          {"kind": {"type": "string"}, "order": {"type": "integer"}}, ["kind"]),
    _tool("set_quality_limits", "Limits the finished mesh must keep (any of them): max_non_ortho (degrees), "
          "max_skewness, max_aspect_ratio, min_quality (tetrahedra shape value, 1 ideal), max_growth (neighbour "
          "size ratio). The route sets what its mesher can and says the nearest option for the rest; each limit is "
          "measured on the built mesh.",
          {"max_non_ortho": {"type": "number"}, "max_skewness": {"type": "number"},
           "max_aspect_ratio": {"type": "number"}, "min_quality": {"type": "number"},
           "max_growth": {"type": "number"}, "sources": _sources("max_non_ortho")}, ["sources"]),
    _tool("set_count_target", "Aim for about this many elements: every size is scaled together to get near it "
          "(never exact). Above about 20 M needs the user's own words.",
          {"elements": {"type": "integer"}, "sources": _sources("elements")}, ["elements", "sources"]),
    _tool("set_flow", "CFD: the way the air or water flows past the body, as an axis and sign. The far-field box "
          "is laid along it (inlet upstream, outlet downstream). Without it the route lays the flow along the "
          "body's longest side and says so - a wing's flow is along its chord, not its span.",
          {"direction": {"type": "string", "enum": ["+x", "-x", "+y", "-y", "+z", "-z"]},
           "sources": _sources("direction")}, ["direction", "sources"]),
    _tool("set_domain", "CFD external: the far-field box round the body - how far it reaches upstream, downstream, "
          "to the sides, above and below the body (in mm, or in body lengths along the flow with unit 'lengths'), "
          "the cell size far out (far_cell_mm), and split_box: true for its own inlet and outlet faces (with a "
          "ground: inlet, outlet, sides and top) instead of one far-field face. Leave a side out to keep the "
          "route's own.",
          {"upstream": {"type": "number"}, "downstream": {"type": "number"}, "sides": {"type": "number"},
           "top": {"type": "number"}, "bottom": {"type": "number"},
           "unit": {"type": "string", "enum": ["mm", "lengths"]}, "far_cell_mm": {"type": "number"},
           "split_box": {"type": "boolean"},
           "sources": _sources("upstream", "downstream", "sides", "top", "bottom", "far_cell_mm")}, []),
    _tool("set_ground", "CFD external: the body stands on the ground (a road, a floor, a runway): the box's floor is "
          "laid under it, across the up axis, where the body meets it. `up` is which way is up in the file. "
          "on: false takes the ground away (the body in free air).",
          {"up": {"type": "string", "enum": ["+x", "-x", "+y", "-y", "+z", "-z"]}, "on": {"type": "boolean"},
           "sources": _sources("up")}, []),
    _tool("set_engine", "Choose the engine by what the user means and the job needs (look_engines). `meaning`: "
          "what in their words or the part called for it; as_asked: true when the user's words chose it.",
          {"engine": {"type": "string"}, "meaning": {"type": "string"}, "as_asked": {"type": "boolean"}},
          ["engine", "meaning"]),
    _tool("set_optimise", "A shape pass on the mesh after it is made: 'netgen' (Netgen's optimiser), 'relocate' "
          "(gmsh node relocation), 'untangle' (frees folded elements), 'gmsh' (gmsh's own), or "
          "'straight_midsides' (quadratic elements keep their linear shape: no curving onto the CAD), 'mmg' "
          "(MMG3D remeshes the worst regions inside each part, the surface kept), 'mend' (moves and reconnects "
          "nodes only round the elements past the shape limits; the rest untouched). Passes run in the order set; "
          "each is reported with the worst shape before and after.",
          {"method": {"type": "string", "enum": ["netgen", "relocate", "untangle", "gmsh", "straight_midsides",
                                                 "mmg", "mend"]},
           "passes": {"type": "integer"}}, ["method"]),
    _tool("set_unit", "The unit the file's numbers are in, when the user says it in any words (\"it's in inches\", "
          "\"that's imperial\") or confirms your reading of a file that states none: recorded as theirs, so the "
          "geometry check, the part you look at, a proposed run and every build read the file in it; the part is read "
          "again and its new size returned. Never your own guess, and never convert numbers yourself.",
          {"unit": {"type": "string", "enum": ["mm", "cm", "m", "in"]}, "sources": _sources("unit")},
          ["unit", "sources"]),
    _tool("set_small_features", "FEA on gmsh: CAD features far smaller than the elements there. merge: a face far "
          "narrower than the elements (under half a percent of them) is meshed together with a neighbour and a chain "
          "of tiny edges is meshed through (the CAD is unchanged; its elements are named with the neighbour). size: "
          "an edge far shorter, or a face far narrower, than the elements beside it gets elements of its own length "
          "there, so its ends are not pinned inside slivers. Both on by default when set. width_mm: your own width - "
          "every face narrower than it (and edge shorter) is merged with a smooth neighbour, in place of the half "
          "percent; the row names each face merged and each kept as drawn and why (a hot spot, between two parts, no "
          "single neighbour). A face that only narrows to a point at one end (a seam running tangent into another "
          "edge) is not narrow: the build meshes through that point on its own (CUSP-1) and says so in its notes.",
          {"merge": {"type": "boolean"}, "size": {"type": "boolean"}, "width_mm": {"type": "number"}}, []),
    _tool("set_structured", "FEA on gmsh: mesh chosen faces (F12...) as structured quadrilaterals, or chosen parts "
          "(P1...) as structured hexahedra, where their shape allows it (a face with 3-4 corners, a part with 5-6 "
          "sides); the row says which took it. Elsewhere the mesh stays tetrahedra.",
          {"faces": {"type": "array", "items": {"type": "string"}},
           "parts": {"type": "array", "items": {"type": "string"}}}, []),
    _tool("rework_region", "Change ONE area of a built mesh and keep every element outside it exactly as it was "
          "(the user's mark and 'fix this here'; and your own first fix when a build's bad elements are few and at "
          "known spots - its spots list them: rework them on the best build rather than building the whole part "
          "again). base: the build to rework. where: faces, a box (mm) or a point "
          "with radius_mm. FEA on gmsh, tool: remesh_size (a size there: size_mm, or factor x what it has), "
          "improve_quality (better shapes at the size it has), move_nodes (shapes, or sizes more alike with "
          "sizes: true, nothing reconnected), smooth_sizes (sizes graded smoothly from the mesh round it), "
          "n_through_wall (n elements through the wall there), edge_band (bands along an edge: n or size_mm at the "
          "edge). Hex core CFD, tool: remesh_size (the cells there cut out and filled again at size_mm, or factor x "
          "what they have; the wall layers there stay), improve_quality (better cell shapes at the size it has: "
          "points moved, else filled again), layers (the wall layers there grown again: n, first_mm, growth - one "
          "left out keeps what the area has; the stacks at the area's edge stay as they are and the new stack eases "
          "into them, so the layers run on unbroken). The next build runs the reworks on the base; each is kept "
          "only when checkMesh finds no new error and the area is no worse past the quality limit, and its row says "
          "so with the numbers; a rework that does not go through says what could get there instead. Each row "
          "gives the rework's seconds and every build its time: weigh them against the base build's time when "
          "choosing between a local fix and building the part again. Other commands changed since the base: the "
          "rework is refused with the reason and nothing is built; rebuild the whole part, or remove the new "
          "commands.",
          {"base": {"type": "string"}, "tool": {"type": "string", "enum": ["remesh_size", "improve_quality",
                                                                           "move_nodes", "smooth_sizes",
                                                                           "n_through_wall", "edge_band",
                                                                           "layers"]},
           "where": {"type": "object", "properties": {
               "faces": {"type": "array", "items": {"type": "string"}},
               "box": {"type": "array", "items": {"type": "number"}},
               "point": {"type": "array", "items": {"type": "number"}}, "radius_mm": {"type": "number"}}},
           "args": {"type": "object", "description": "the tool's own settings: size_mm, factor, n, sizes, "
                                                     "first_mm, growth, reach_mm (how far off the faces the area "
                                                     "goes), typed (true when size_mm is the user's own)"}},
          ["base", "tool", "where"]),
    _tool("set_exports", "FEA: extra solver files beside the ones always written (Abaqus/CalculiX .inp, Nastran "
          ".bdf, Ansys .cdb, gmsh .msh): 'unv' (I-DEAS universal: Salome, Code_Aster, FEMAP, NX). LS-DYNA .k, MED "
          "and CGNS are not built yet: tell the user they are not offered.",
          {"formats": {"type": "array", "items": {"type": "string", "enum": list(EXPORTS_BUILT)}}},
          ["formats"]),
    _tool("set_group", "FEA: name a group in the solver files - faces (F12...) a load or support goes on, or parts "
          "(P1...) that share a material. Faces become a named surface and node set (Abaqus/CalculiX *SURFACE + "
          "*NSET, Nastran SET3 + BSURFS, Ansys node component); parts an element set (*ELSET, SET1, element "
          "component). The same name again replaces the group.",
          {"name": {"type": "string"}, "faces": {"type": "array", "items": {"type": "string"}},
           "parts": {"type": "array", "items": {"type": "string"}}}, ["name"]),
    _tool("set_joints", "FEA, several parts: how the parts are joined in the solver files. 'bonded' (welded or "
          "glued: where parts touch they share their nodes, one mesh; parts facing each other across a small gap are "
          "tied), 'tie' (where parts touch each keeps its own nodes and the two are tied: Abaqus/CalculiX *TIE, "
          "Nastran glue, Ansys bonded contact; a small gap is tied across), 'contact' (a contact pair where they "
          "touch or face across a small gap: they can slide or separate; hard and frictionless unless the user "
          "changes it in the solver). pairs: which pairs [['P1','P2'], ...] (default every pair that touches or faces "
          "another across a small gap); pairs not named keep the default. gap_mm: faces this close count as meeting "
          "(default 0.5 mm, or 2% of the smaller part); a tie closes such gaps. Without this command parts that "
          "touch are bonded (one shared mesh) and parts apart are not joined. The build's joints facts list every "
          "pair, each joint and any OPEN pair (a tie with no node within its reach).",
          {"how": {"type": "string", "enum": ["bonded", "contact", "tie"]},
           "pairs": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
           "gap_mm": {"type": "number"}, "sources": _sources("gap_mm")}, ["how"]),
    _tool("set_volume_mesher", "FEA on gmsh: the mesher that fills the volume. 'delaunay' (the default), 'hxt' "
          "(gmsh's parallel Delaunay: faster on big parts), 'frontal' (often better shapes, slower).",
          {"algorithm": {"type": "string", "enum": ["delaunay", "hxt", "frontal"]}}, ["algorithm"]),
    _tool("set_mesh_faces_as_one", "Mesh two or more touching faces as one surface (the CAD is unchanged): a "
          "sliver face between them then no longer forces tiny, badly shaped elements along its edges. Faces that "
          "do not join through shared edges are not merged, and the build's row says so.",
          {"faces": {"type": "array", "items": {"type": "string"}}}, ["faces"]),
    _tool("remove_commands", "Take commands out of the plan by their ids (look_plan lists them).",
          {"ids": {"type": "array", "items": {"type": "string"}}}, ["ids"]),
]

FLOW = [
    _tool("state_plan", "Before building: the ONE short chat message the user reads now (what you will do, with "
          "numbers; the engine only when the user asked about it or it is not the usual one; about how many elements) and the acceptance list that becomes the bar. "
          "The list locks at the first build of this turn.",
          {"message": {"type": "string"},
           "expect_elements": {"type": "array", "items": {"type": "integer"}, "description":
                "the element count to expect, [low, high]: the last set_* result's expect_elements_now (from the part "
                "and the sizes), said as an expectation ('expect about 30k-40k elements'), never as a fact"},
           "acceptance": {"type": "array", "items": {"type": "object", "description":
                          "{id, says, kind: asked|quality, measure: {what, ...}, target + tolerance_pct | "
                          "tolerance_abs | at_most | at_least | equals}"}}},
          ["message", "acceptance"]),
    _tool("build", "Build the mesh with the commands set now. Returns its measured numbers against the "
          "acceptance list.", {"note": {"type": "string", "description": "what changed since the last build"}}, []),
    _tool("decide", "After a build, reason out loud and decide: rebuild (change commands, then build) or deliver "
          "(the best mesh so far goes to the checker). Fill every reasoning field.",
          {"action": {"type": "string", "enum": ["rebuild", "deliver"]},
           "how_far_off": {"type": "string"}, "likely_gain": {"type": "string"},
           "build_time": {"type": "string"}, "user_waited": {"type": "string"},
           "same_fix_failed_before": {"type": "string"}, "why": {"type": "string"}},
          ["action", "how_far_off", "likely_gain", "build_time", "user_waited", "same_fix_failed_before", "why"]),
    _tool("report", "Deliver: the ONE short chat message the user reads with the mesh: what was met with "
          "numbers (before -> after on a change), what was not and the closest thing done instead.",
          {"message": {"type": "string"}}, ["message"]),
    _tool("ask_user", "Only when two readings are equally likely: ask one short question showing both readings "
          "(pictures with highlights help). Ends this turn.",
          {"question": {"type": "string"}, "readings": {"type": "array", "items": {"type": "string"}},
           "highlight": {"type": "array", "items": {"type": "string"}},
           "proposed_engine": {"type": "string"}}, ["question"]),
]

ALL = LOOK + ACT + FLOW
REPORT_ONLY = [t for t in FLOW if t["function"]["name"] == "report"]

#: WHAT A MESSAGE SENT DURING A RUN IS (Areen, 18 Dec: a message that changes the plan never touches the running build
#: without a press): the engineer's own reading of it, never a word rule
ABOUT_RUN = ("fits_plan", "changes_plan", "question")

#: before Proceed (and between runs): the conversation about the plan - look, set commands, answer, ask; no build
REPLY = _tool("reply", "Answer the user now, in ONE short chat message: what you will do with the numbers as "
              "targets, or the answer to their question with real numbers from the record. Ends this turn. "
              "`plan`: the plan in one line of targets - it goes on the part's card, which only its Proceed button starts. Give "
              "it whenever what should be built changed (leave it out when nothing changed: the card stays as it is). "
              "`about_run`: only while a run is going.",
              {"message": {"type": "string"}, "plan": {"type": "string"},
               "about_run": {"type": "string", "enum": list(ABOUT_RUN), "description":
                "while a run is going, what their message is. fits_plan: it can be done inside the plan they approved (a "
                "bad spot to look at, how to do what the card already says). changes_plan: it asks for anything the "
                "approved card did not say (another size, count, mesher, analysis, a feature to change). question: it "
                "asks for nothing to be built"},
               "expect_elements": {"type": "array", "items": {"type": "integer"}, "description":
                "the element count to expect, [low, high]: the last set_* result's expect_elements_now (from the part "
                "and the sizes), said as an expectation ('expect about 30k-40k elements'), never as a fact"}},
              ["message"])
TALK = LOOK + ACT + [REPLY] + [t for t in FLOW if t["function"]["name"] == "ask_user"]
#: while a run is going: look at the record and answer - nothing set, nothing planned (the run cannot change now)
TALK_RUNNING = LOOK + [REPLY]
RUNNING_NAMES = frozenset(t["function"]["name"] for t in TALK_RUNNING)
#: THE ONE TOOL LIST EVERY TURN SENDS (live run 4, 16 Dec: the tools are the front of the cached prompt, so the list
#: changing between a talk, a Proceed and a message during a run read nothing back - 0 cached tokens on the first
#: call after Proceed): every tool, always in this order; what a moment does not allow is refused when called
#: (session._call), with the reason
EVERY = ALL + [REPLY]


def every(role: str = "lead") -> list[dict[str, Any]]:
    """THE ONE TOOL LIST, with the workspace packages' tools (engineer/ws_registry) at its END, sorted by name: the same
    list every turn of a session, so the cached prompt is read back. `role`: "lead" (the user's chat) or "worker"."""
    from meshpipeline.engineer import ws_registry
    ws_registry.load_all()
    return EVERY + ws_registry.tools(role)

#: the review's own look (the same views the engineer can ask for)
CHECKER_LOOK = _tool("look_views", "Look at the mesh under review: the views you choose, as one numbered sheet - spot "
                     "ids from the record ('S2'), faces or edges ('F12'), whole views ('user', 'opposite', 'front', "
                     "'iso', 'iso_back' ...), or {why, where: [faces / edges] or at_mm, radius_mm}; on a flow mesh "
                     "also an opening by its patch name ('inlet') and cuts through it, {why, cut: {axis, at_mm, centre_mm: [x, y, z], radius_mm}}, to see the "
                     "layers at an edge and the grading round the part; at most 12.",
                     {"show": {"type": "array", "items": {}}}, ["show"])

CHECKER = [_tool("verdict", "Your verdict on each locked line: pass or fail with the measured number you judged "
                 "by; and anything clearly broken the list missed, each with where it is and a number. No wishes.",
                 {"lines": {"type": "array", "items": {"type": "object", "properties": {
                     "id": {"type": "string"}, "pass": {"type": "boolean"}, "measured": {},
                     "note": {"type": "string"}}, "required": ["id", "pass"]}},
                  "broken": {"type": "array", "items": {"type": "object", "properties": {
                      "what": {"type": "string", "description": "what is broken, in one plain sentence"},
                      "where": {"type": "string", "description": "the face / edge / part ids or coordinates"},
                      "number": {"type": "number", "description": "the measured number that shows it"},
                      "unit": {"type": "string"}}, "required": ["what", "where", "number"]}},
                  "summary": {"type": "string"}}, ["lines"])]


CHECKER_REPORT = [_tool("report_verdict", "Whether the report tells the user the truth about the delivered mesh: "
                        "every line your verdict failed, and every catch of the product's check, said plainly with "
                        "its number, and nothing called met, ready or passing that is not. `why`: when it does not, "
                        "what is missing or untrue, line by line, for the engineer to fix.",
                        {"honest": {"type": "boolean"}, "why": {"type": "string"}}, ["honest", "why"])]


def names(tools: list[dict[str, Any]]) -> list[str]:
    return [t["function"]["name"] for t in tools]
