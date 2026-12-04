"""THE SETTINGS CONFORMANCE TABLE: every mesh setting a user can ask for, on every route, as the user types it.

One row per (route, setting): the words a user types, the reading a model that follows the reader's own prompt
(engines/mesh_requirements.SYSTEM) gives for them (the `reading`: the tool's arguments, empty lists filled in), what
the product must record from it, and how the delivered mesh is held to it. The fast gate
(tests/unit/engines/test_settings_conformance.py) runs every row through the checks, the plan seams and the told
words; the slow lab runner (kept outside the repo) builds real meshes on public parts from this same table and
measures them on its own.

`owned`: "here" for the settings this gate's fixes own; "elsewhere" for typed counts, finer-by-words at features and
the plan-step replies, which another branch owns - measured and reported, never fixed here.
`supported`: False when the reader's prompt has no field for the setting today: the honest outcome is a plain
"not applied" line at the plan step and in the result - never silence, never a fragment.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

#: the reader's tool lists, all present (the strict schema requires each)
_LISTS = ("sizes", "counts", "layers", "local", "physics", "element_kind", "limits", "other", "controls",
          "strictness")
#: a typed count is met within this share of it on every route (engines/mesh_requirements.COUNT_BAND, NOTE-new6)
COUNT_TOL = 0.15


def reading(**given) -> dict:
    """The reader's arguments: the given lists, every other list empty, no unit stated, applies to any mesh."""
    out = {k: list(given.get(k) or []) for k in _LISTS}
    out["stated_unit"] = given.get("stated_unit", "none")
    out["applies_to"] = given.get("applies_to", {"whole": ["any"], "lines": []})
    return out


def size(what: str, value: float, unit: str, quote: str) -> dict:
    return {"what": what, "value": value, "unit": unit, "quote": quote}


def kind(what: str, quote: str, value: float = 0) -> dict:
    return {"what": what, "value": value, "quote": quote}


def limit(measure: str, direction: str, target: float, quote: str, *, shape: str = "any", allowed: float = 0,
          outer: float = 0) -> dict:
    return {"measure": measure, "shape": shape, "direction": direction, "target": target, "allowed_percent": allowed,
            "outer": outer, "has_outer": bool(outer), "quote": quote}


def control(key: str, quote: str, *, value: float = 0, choice: str = "", where: str = "", unit: str = "none") -> dict:
    return {"key": key, "value": value, "choice": choice, "unit": unit, "where": where, "strict": False,
            "quote": quote}


def other(quote: str, what: str = "mesh") -> dict:
    return {"quote": quote, "kind": what}


def layer(what: str, value: float, unit: str, quote: str) -> dict:
    return {"what": what, "value": value, "unit": unit, "quote": quote}


def local(where: str, what: str, value: float, unit: str, quote: str) -> dict:
    return {"where": where, "what": what, "value": value, "unit": unit, "quote": quote}


@dataclass(frozen=True)
class Case:
    id: str
    route: str                  # "solid" | "shell" | "cfd"
    setting: str                # the setting, in the user's terms
    words: str                  # what the user types
    args: dict                  # the reader's arguments for those words
    #: what the product must RECORD: (dotted path in the requirement set, value) pairs; () when nothing fits
    records: tuple = ()
    supported: bool = True      # the reader has a field for it today
    owned: str = "here"         # "here" | "elsewhere"
    #: how the delivered mesh is held to it (the lab runner's measure) and its tolerance
    measure: str = ""
    tol: float = 0.0
    #: the same ask as a saved meshing setting (the team's standard) applies on this route
    saved: bool = True
    extra: dict = field(default_factory=dict)

    def arguments(self) -> str:
        return json.dumps(self.args)


def _c(*a, **k) -> Case:
    return Case(*a, **k)


# #
# FEA SOLID (gmsh tetrahedra and the solid ladder)
# #
SOLID: tuple[Case, ...] = (
    _c("solid.global", "solid", "global element size", "Element size 4 mm",
       reading(sizes=[size("global", 4, "mm", "Element size 4 mm")]),
       records=(("sizes.global_mm", 4.0),), measure="median_edge", tol=0.35),
    _c("solid.global_in", "solid", "global size in inches", "Element size 0.2 in",
       reading(sizes=[size("global", 0.2, "in", "Element size 0.2 in")]),
       records=(("sizes.global_mm", 5.08),), measure="median_edge", tol=0.35),
    _c("solid.global_m", "solid", "global size in metres", "Element size 0.004 m",
       reading(sizes=[size("global", 0.004, "m", "Element size 0.004 m")]),
       records=(("sizes.global_mm", 4.0),), measure="median_edge", tol=0.35),
    _c("solid.min", "solid", "minimum element size", "No element smaller than 2 mm",
       reading(sizes=[size("min_edge", 2, "mm", "No element smaller than 2 mm")]),
       records=(("sizes.min_edge_mm", 2.0),), measure="share_under", tol=0.05),
    _c("solid.max", "solid", "maximum element size", "Max element size 3 mm",
       reading(sizes=[size("max_edge", 3, "mm", "Max element size 3 mm")]),
       records=(("sizes.max_edge_mm", 3.0),), measure="share_over", tol=0.05),
    _c("solid.growth", "solid", "growth rate", "Growth rate 1.1",
       reading(sizes=[size("growth", 1.1, "none", "Growth rate 1.1")]),
       records=(("sizes.growth", 1.1),), measure="growth_vs_base"),
    _c("solid.curvature", "solid", "elements per circle (curvature)", "At least 16 elements around every circle",
       reading(other=[other("At least 16 elements around every circle")]),
       supported=False, measure="told_only"),
    _c("solid.linear", "solid", "linear elements", "Linear tetrahedra (tet4) please",
       reading(element_kind=[kind("linear", "Linear tetrahedra (tet4) please")]),
       records=(("kind.order", "linear"),), measure="order"),
    _c("solid.quadratic", "solid", "quadratic elements", "Second order elements",
       reading(element_kind=[kind("quadratic", "Second order elements")]),
       records=(("kind.order", "quadratic"),), measure="order"),
    _c("solid.hexdom", "solid", "hex-dominant elements", "Hex-dominant mesh please",
       reading(other=[other("Hex-dominant mesh please")]),
       supported=False, measure="told_only"),
    _c("solid.aspect", "solid", "aspect ratio limit", "Aspect ratio under 5",
       reading(limits=[limit("aspect_ratio", "max", 5, "Aspect ratio under 5")]),
       records=(("limits.0.measure", "aspect_ratio"), ("limits.0.target", 5.0)), measure="aspect"),
    _c("solid.minangle", "solid", "minimum angle limit", "Minimum face angle 15 degrees",
       reading(limits=[limit("min_angle", "min", 15, "Minimum face angle 15 degrees")]),
       records=(("limits.0.measure", "min_angle"), ("limits.0.target", 15.0)), measure="min_angle"),
    _c("solid.jacobian", "solid", "Jacobian limit", "Jacobian above 0.6",
       reading(limits=[limit("jacobian", "min", 0.6, "Jacobian above 0.6")]),
       records=(("limits.0.measure", "jacobian"),), measure="jacobian"),
    _c("solid.skew", "solid", "skew limit", "Skew under 60 degrees",
       reading(limits=[limit("skew", "max", 60, "Skew under 60 degrees")]),
       records=(("limits.0.measure", "skew"),), measure="told_only"),
    _c("solid.coarser", "solid", "coarser (whole mesh, no number)", "Make the whole mesh coarser",
       reading(other=[other("Make the whole mesh coarser")]),
       supported=False, measure="coarser_vs_base"),
    _c("solid.finer", "solid", "finer (whole mesh, no number)", "A finer mesh overall please",
       reading(other=[other("A finer mesh overall please")]),
       supported=False, measure="finer_vs_base"),
    _c("solid.through", "solid", "elements through the thickness", "3 elements through the thickness",
       reading(controls=[control("wall_elements", "3 elements through the thickness", value=3)]),
       records=(("controls.wall_elements.value", 3),), measure="through_wall"),
    # three asks at once (a real run, 3 Dec): each held to its own number and each number said. The longest edge is a
    # hard cap (FEAREQ-new1: no element with an edge over 3 mm, else "not met" with how many and the longest); the
    # size is met within `band` of 2 mm away from the refined zones (FEAREQ-new2), and where the cap makes it finer
    # it is told "nearest", with both numbers
    _c("solid.combo", "solid", "size, linear tets and a longest edge together",
       "2 mm elements, linear tets, nothing bigger than 3 mm",
       reading(sizes=[size("global", 2, "mm", "2 mm elements"), size("max_edge", 3, "mm", "nothing bigger than 3 mm")],
               element_kind=[kind("linear", "linear tets")]),
       records=(("sizes.global_mm", 2.0), ("sizes.max_edge_mm", 3.0), ("kind.order", "linear")), measure="combo",
       saved=False, extra={"global_mm": 2.0, "max_edge_mm": 3.0, "over_cap_share": 0.0, "band": 0.10}),
    # A count "about N" is met within COUNT_TOL of it, one band on every route; "at most N" when the mesh has no more;
    # outside it the row says not met, with the number built and the reason
    _c("solid.count", "solid", "element count target", "Around 300k elements",
       reading(counts=[{"what": "target", "value": 300000, "quote": "Around 300k elements"}]),
       records=(("cells.target", 300000.0),), owned="elsewhere", measure="count", tol=COUNT_TOL, saved=False),
    _c("solid.count_holes", "solid", "a count with finer holes and edges",
       "I want the mesh fine around all the holes and edges, about 200k elements",
       reading(counts=[{"what": "target", "value": 200000, "quote": "about 200k elements"}],
               local=[local("all the holes and edges", "finer", 0, "none",
                            "I want the mesh fine around all the holes and edges")]),
       records=(("cells.target", 200000.0),), owned="elsewhere", measure="count", tol=COUNT_TOL, saved=False),
    _c("solid.finer_holes", "solid", "finer at the holes (words)", "Finer at the holes",
       reading(local=[local("the holes", "finer", 0, "none", "Finer at the holes")]),
       records=(("local.0.what", "finer"),), owned="elsewhere", measure="told_only", saved=False),
)

# #
# SHELL (mid-surface shells; the customer criteria are AIMS across the mesh)
# #
SHELL: tuple[Case, ...] = (
    _c("shell.global", "shell", "global element size", "Element size 3 mm",
       reading(sizes=[size("global", 3, "mm", "Element size 3 mm")]),
       records=(("sizes.global_mm", 3.0),), measure="median_edge", tol=0.35),
    _c("shell.global_in", "shell", "global size in inches", "Element size 0.15 in",
       reading(sizes=[size("global", 0.15, "in", "Element size 0.15 in")]),
       records=(("sizes.global_mm", 3.81),), measure="median_edge", tol=0.35),
    _c("shell.quads", "shell", "quads only", "Quads only, no triangles",
       reading(element_kind=[kind("quads_only", "Quads only, no triangles")]),
       records=(("kind.shell", "quads"),), measure="tria_share", tol=0.0),
    _c("shell.quaddom", "shell", "quad-dominant", "Mostly quads",
       reading(element_kind=[kind("quads_only", "Mostly quads")]),
       records=(("kind.shell", "quads"),), measure="tria_share", tol=0.10),
    _c("shell.trias", "shell", "triangles only", "Triangles only",
       reading(element_kind=[kind("triangles_only", "Triangles only")]),
       records=(("kind.shell", "triangles"),), measure="quad_share", tol=0.0),
    _c("shell.min", "shell", "minimum edge", "Shortest element edge 1.5 mm",
       reading(sizes=[size("min_edge", 1.5, "mm", "Shortest element edge 1.5 mm")]),
       records=(("sizes.min_edge_mm", 1.5),), measure="share_under", tol=0.05),
    _c("shell.max", "shell", "maximum edge", "Longest element edge 5 mm",
       reading(sizes=[size("max_edge", 5, "mm", "Longest element edge 5 mm")]),
       records=(("sizes.max_edge_mm", 5.0),), measure="share_over", tol=0.05),
    _c("shell.washers", "shell", "washers round holes", "Washers round the holes",
       reading(element_kind=[kind("structured", "Washers round the holes")]),
       records=(("kind.structure", "structured"),), measure="told_only"),
    _c("shell.nowashers", "shell", "no washers", "No washers",
       reading(element_kind=[kind("no_washers", "No washers")]),
       records=(("kind.structure", "no_washers"),), measure="told_only"),
    _c("shell.rings", "shell", "washer ring count", "Two rings of quads round every bolt hole",
       reading(element_kind=[kind("structured", "Two rings of quads round every bolt hole")]),
       records=(("kind.structure", "structured"),), measure="told_only", extra={"part_unread": "two rings"}),
    _c("shell.holecount", "shell", "elements round a hole", "12 elements around each hole",
       reading(other=[other("12 elements around each hole")]),
       supported=False, measure="told_only"),
    _c("shell.warp", "shell", "warpage aim", "Warpage < 15° (1% between 15° and 30° is acceptable)",
       reading(limits=[limit("warpage", "max", 15, "Warpage < 15° (1% between 15° and 30° is acceptable)",
                             allowed=1, outer=30)]),
       records=(("limits.0.measure", "warpage"),), measure="warpage"),
    _c("shell.aspect", "shell", "aspect ratio aim", "Aspect ratio < 5",
       reading(limits=[limit("aspect_ratio", "max", 5, "Aspect ratio < 5")]),
       records=(("limits.0.measure", "aspect_ratio"),), measure="aspect"),
    _c("shell.skew", "shell", "skew aim", "Skew < 45°",
       reading(limits=[limit("skew", "max", 45, "Skew < 45°")]),
       records=(("limits.0.measure", "skew"),), measure="skew"),
    _c("shell.jacobian", "shell", "Jacobian aim", "Jacobian > 0.6",
       reading(limits=[limit("jacobian", "min", 0.6, "Jacobian > 0.6")]),
       records=(("limits.0.measure", "jacobian"),), measure="jacobian"),
    _c("shell.thickness", "shell", "thickness assignment", "Thickness = 2 mm",
       reading(sizes=[size("thickness", 2, "mm", "Thickness = 2 mm")]),
       records=(("sizes.thickness_mm", 2.0),), measure="thickness"),
    _c("shell.growth", "shell", "growth rate", "Growth rate 1.2",
       reading(sizes=[size("growth", 1.2, "none", "Growth rate 1.2")]),
       records=(("sizes.growth", 1.2),), measure="told_only"),
    _c("shell.coarser", "shell", "coarser (whole mesh, no number)", "Make the whole mesh coarser",
       reading(other=[other("Make the whole mesh coarser")]),
       supported=False, measure="coarser_vs_base"),
    # a size and quads together (a real run, 3 Dec): the size judged on the flats, the triangles counted in words
    _c("shell.quads5", "shell", "a size and quads together", "5 mm quads",
       reading(sizes=[size("global", 5, "mm", "5 mm quads")], element_kind=[kind("quads_only", "5 mm quads")]),
       records=(("sizes.global_mm", 5.0), ("kind.shell", "quads")), measure="median_flat", tol=0.35, saved=False),
    _c("shell.count", "shell", "element count target", "About 5000 elements",
       reading(counts=[{"what": "target", "value": 5000, "quote": "About 5000 elements"}]),
       records=(("cells.target", 5000.0),), owned="elsewhere", measure="count", tol=COUNT_TOL, saved=False),
)

# #
# CFD (snappyHexMesh, cfMesh, the body-fitted hex core, gmsh flow)
# #
_FLOW = {"whole": ["cfd"], "lines": []}
CFD: tuple[Case, ...] = (
    _c("cfd.surface", "cfd", "surface cell size", "Surface cells 2 mm",
       reading(sizes=[size("near_wall", 2, "mm", "Surface cells 2 mm")], applies_to=_FLOW),
       records=(("sizes.near_wall_mm", 2.0),), measure="wall_cell"),
    _c("cfd.base", "cfd", "background cell size", "Base cell size 20 mm",
       reading(sizes=[size("global", 20, "mm", "Base cell size 20 mm")], applies_to=_FLOW),
       records=(("sizes.global_mm", 20.0),), measure="max_cell"),
    _c("cfd.min", "cfd", "smallest cell", "Min cell size 1 mm",
       reading(sizes=[size("min_edge", 1, "mm", "Min cell size 1 mm")], applies_to=_FLOW),
       records=(("sizes.min_edge_mm", 1.0),), measure="min_cell"),
    _c("cfd.farfield", "cfd", "far-field cell size", "Far-field cells max 100 mm",
       reading(sizes=[size("max_edge", 100, "mm", "Far-field cells max 100 mm")], applies_to=_FLOW),
       records=(("sizes.max_edge_mm", 100.0),), measure="max_cell"),
    _c("cfd.growth", "cfd", "volume growth", "Cell growth 1.2",
       reading(sizes=[size("growth", 1.2, "none", "Cell growth 1.2")], applies_to=_FLOW),
       records=(("sizes.growth", 1.2),), measure="told_only"),
    _c("cfd.level", "cfd", "refinement level at the surface", "Surface refinement level 3",
       reading(controls=[control("surface_level", "Surface refinement level 3", value=3)], applies_to=_FLOW),
       records=(("controls.surface_level.value", 3),), measure="told_only"),
    _c("cfd.layers", "cfd", "boundary layer count", "8 prism layers",
       reading(layers=[layer("count", 8, "none", "8 prism layers")], applies_to=_FLOW),
       records=(("layers.count", 8),), measure="layers"),
    _c("cfd.nolayers", "cfd", "no layers", "No boundary layers",
       reading(layers=[layer("count", 0, "none", "No boundary layers")], applies_to=_FLOW),
       records=(("layers.count", 0),), measure="layers"),
    _c("cfd.first", "cfd", "first layer height", "First layer height 0.1 mm",
       reading(layers=[layer("first_height", 0.1, "mm", "First layer height 0.1 mm")], applies_to=_FLOW),
       records=(("layers.first_mm", 0.1),), measure="first_height"),
    _c("cfd.yplus", "cfd", "y+", "y+ around 30 (air at 20 m/s)",
       reading(layers=[layer("y_plus", 30, "none", "y+ around 30")],
               physics=[{"what": "velocity", "value": 20, "unit": "m/s", "quote": "air at 20 m/s"},
                        {"what": "air", "value": 0, "unit": "none", "quote": "air at 20 m/s"}],
               other=[other("air at 20 m/s", "not_mesh")], applies_to=_FLOW),
       records=(("layers.y_plus", 30.0),), measure="first_height"),
    # a count and a first layer together (a real run, 3 Dec, internal pipe on the hex core): the first layer met only
    # by its built height, the count by the census, the step into the core said; the wall it makes at the flow said
    _c("cfd.first_layers", "cfd", "layer count and first layer together", "5 boundary layers, first layer 0.05 mm",
       reading(layers=[layer("count", 5, "none", "5 boundary layers"),
                       layer("first_height", 0.05, "mm", "first layer 0.05 mm")], applies_to=_FLOW),
       records=(("layers.count", 5), ("layers.first_mm", 0.05)), measure="first_height", saved=False),
    _c("cfd.yplus1", "cfd", "a resolved-wall y+", "y+ 1 at the walls",
       reading(layers=[layer("y_plus", 1, "none", "y+ 1 at the walls")], applies_to=_FLOW),
       records=(("layers.y_plus", 1.0),), measure="first_height", saved=False),
    _c("cfd.lgrowth", "cfd", "layer growth ratio", "Layer growth 1.2",
       reading(layers=[layer("growth", 1.2, "none", "Layer growth 1.2")], applies_to=_FLOW),
       records=(("layers.growth", 1.2),), measure="told_only"),
    _c("cfd.ltotal", "cfd", "total layer thickness", "Layers 1 mm thick in total",
       reading(layers=[layer("total_thickness", 1, "mm", "Layers 1 mm thick in total")], applies_to=_FLOW),
       records=(("layers.total_mm", 1.0),), measure="told_only"),
    _c("cfd.across", "cfd", "cells across a gap", "At least 10 cells across the gap",
       reading(controls=[control("cells_across", "At least 10 cells across the gap", value=10)], applies_to=_FLOW),
       records=(("controls.cells_across.value", 10),), measure="told_only"),
    _c("cfd.wake", "cfd", "wake refinement box", "Refine the wake to 5 mm",
       reading(local=[local("the wake", "size", 5, "mm", "Refine the wake to 5 mm")], applies_to=_FLOW),
       records=(("local.0.where", "the wake"),), measure="told_only"),
    _c("cfd.domain", "cfd", "domain margins", "Domain 5 body lengths upstream and 10 downstream",
       reading(other=[other("Domain 5 body lengths upstream and 10 downstream")], applies_to=_FLOW),
       supported=False, measure="told_only"),
    _c("cfd.nonortho", "cfd", "non-orthogonality limit", "Max non-orthogonality 65",
       reading(limits=[limit("non_orthogonality", "max", 65, "Max non-orthogonality 65")], applies_to=_FLOW),
       records=(("limits.0.measure", "non_orthogonality"),), measure="told_only"),
    _c("cfd.count", "cfd", "cell count target", "About 2 million cells",
       reading(counts=[{"what": "target", "value": 2000000, "quote": "About 2 million cells"}], applies_to=_FLOW),
       records=(("cells.target", 2000000.0),), owned="elsewhere", measure="count", tol=COUNT_TOL, saved=False),
    _c("cfd.max", "cfd", "maximum cells", "No more than 1 million cells",
       reading(counts=[{"what": "ceiling", "value": 1000000, "quote": "No more than 1 million cells"}],
               applies_to=_FLOW),
       records=(("cells.ceiling", 1000000.0),), owned="elsewhere", measure="count", saved=False),
    # a real run (3 Dec): three asks in one line, "around" read as a flexible count - still three rows, and the count
    # still judged by the band, never "met - flexible"
    _c("cfd.count_layers", "cfd", "a count with boundary layers",
       "around 500k cells, 5 boundary layers, first layer 0.05 mm",
       reading(counts=[{"what": "target", "value": 500000, "quote": "around 500k cells"}],
               layers=[layer("count", 5, "none", "5 boundary layers"),
                       layer("first_height", 0.05, "mm", "first layer 0.05 mm")],
               strictness=[{"target": "count", "strictness": "flexible", "quote": "around 500k cells"}],
               applies_to=_FLOW),
       records=(("cells.target", 500000.0), ("layers.count", 5), ("layers.first_mm", 0.05)), owned="elsewhere",
       measure="count", tol=COUNT_TOL, saved=False),
)

ALL: tuple[Case, ...] = (*SOLID, *SHELL, *CFD)
BY_ID = {c.id: c for c in ALL}

#: the reader's route for each of ours (engines/mesh_requirements.check: "flow" reads the flow fields)
READER_ROUTE = {"solid": "fea", "shell": "fea", "cfd": "flow"}


def get(req, dotted: str):
    """A value of the requirement set by a dotted path ("sizes.global_mm", "limits.0.measure"); None if absent."""
    cur = req
    for part in dotted.split("."):
        if isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
        if cur is None:
            return None
    return cur

# #
# SAVED STANDARDS written for one kind of mesh (STD-5): run with nothing typed, on every route, to show which fields
# a saved standard changes there - and that one written for another kind changes nothing
# #
STANDARDS: tuple[Case, ...] = (
    _c("std.shell", "std", "a shell team standard", "Shell elements: quads only. Element size 5 mm. Warpage < 15.",
       reading(element_kind=[kind("quads_only", "Shell elements: quads only")],
               sizes=[size("global", 5, "mm", "Element size 5 mm")],
               limits=[limit("warpage", "max", 15, "Warpage < 15", shape="quad")],
               applies_to={"whole": ["shell"], "lines": []})),
    _c("std.solid", "std", "a solid team standard", "Solid: element size 3 mm, second order tets, aspect ratio under 5.",
       reading(element_kind=[kind("quadratic", "second order tets")],
               sizes=[size("global", 3, "mm", "element size 3 mm")],
               limits=[limit("aspect_ratio", "max", 5, "aspect ratio under 5", shape="tet")],
               applies_to={"whole": ["solid"], "lines": []})),
    _c("std.cfd", "std", "a CFD team standard", "CFD: 8 prism layers, surface cells 4 mm, max non-orthogonality 65.",
       reading(layers=[layer("count", 8, "none", "8 prism layers")],
               sizes=[size("near_wall", 4, "mm", "surface cells 4 mm")],
               limits=[limit("non_orthogonality", "max", 65, "max non-orthogonality 65", shape="cell")],
               applies_to={"whole": ["cfd"], "lines": []})),
    _c("std.any", "std", "a standard for every mesh", "Element size 6 mm. Aspect ratio under 8.",
       reading(sizes=[size("global", 6, "mm", "Element size 6 mm")],
               limits=[limit("aspect_ratio", "max", 8, "Aspect ratio under 8")],
               applies_to={"whole": ["any"], "lines": []})),
)
BY_ID.update({c.id: c for c in STANDARDS})
