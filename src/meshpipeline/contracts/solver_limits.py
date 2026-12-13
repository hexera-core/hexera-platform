# Responsibility: RESULT-7 - each solver's own published default element limits, the ones an engineer signs a mesh off against ("Check against: Nastran"), with the source of every number beside it.
# Boundaries: data only. The run's verdict never reads this table (it stays on the limits the run was judged with); render/solver_checks.py counts a delivered mesh's elements against it, the result screen and the sign-off report show those counts.
# Collaborates with: render/solver_checks.py (counts on the worker), console viewer/result_panel.js (the choice), render/signoff_report.py (the "Checked against" line and table).
"""THE SOLVERS' OWN LIMITS.

One row per check: (solver, element, figure, op, limit, words, source).

* element: "tet", "hex", "wedge" (solid elements), "quad", "tria" (shell plates), "face", "cell" (a flow mesh).
* figure: the per-element value render/solver_checks.py measures, in the SOLVER'S OWN definition - a row is here
  only when ours is the same quantity: "aspect" longest edge over shortest; "scaled_jacobian" signed (its sign is the
  Jacobian determinant's); "min_angle" / "max_angle" the plain interior corner angles of the element's faces;
  "warp_cos" the cosine between the normals at opposite corners of a four-sided face; "skew_deg" and "taper" MSC
  Nastran's (engines/shell_quality); "shape_factor" Abaqus's (area or volume over an equilateral one's with the same
  circumradius); "non_ortho", "skewness", "aspect_ratio" OpenFOAM checkMesh's (render/face_quality).
* op: the side that is PAST the limit ("<" past when below, ">" past when above, "<=" past at or below).

ONE NASTRAN TABLE. Every place the product judges against MSC Nastran's GEOMCHECK reads the rows below (`nastran_
geomcheck`): engines/solid_shape (the model's "Solid elements past Nastran's own GEOMCHECK limits" row), engines/
shell_quality (the shell's row and the limits its steps hold), engines/fea_solvers (the per-solver lines of a tetra
mesh) and the "Check against: Nastran" view. The source is the solver's own reference guide:

  MSC Nastran 2013.1 Quick Reference Guide, chapter "Executive Control Statements", entry GEOMCHECK, the table of
  tests (Name | Type | Default | Description); its row for TET_AR reads, word for word:
      "TET_AR | Real > 0.0 | 100.0 | Longest edge to shortest edge aspect ratio"
  and HEX_AR and PEN_AR the same ratio for CHEXA and CPENTA. (The page number we could not read: the guide's PDF is
  past our reader's size limit; the row is quoted from the guide's own text as indexed.)

The two readings of the tetrahedron's aspect ratio come from two different things. The same guide's PARAM TETRAAR
(chapter "Parameters") is "the maximum allowable aspect ratio of the longest edge to the shortest altitude for the
CTETRA element" - an older input-check parameter, not GEOMCHECK; Altair's "Element quality calculations: Nastran"
page also computes a tetrahedron's aspect ratio as longest edge over shortest height. GEOMCHECK's own TET_AR is
longest edge over shortest edge, and that is what is read here everywhere (engines/fea_solvers read it as over the
shortest height until 13 Dec).

Q4_WARP 0.05 is GEOMCHECK's default; the coefficient is computed as 2H / (D1 + D2) (H the corners' distance from
the mean plane, D1 and D2 the diagonals), as Altair's "Element quality calculations: Nastran" gives it - the guide
names the coefficient but does not print its formula.

PYRAMIDS ARE OUR READING, NOT THE GUIDE'S. The 2013.1 guide's GEOMCHECK table lists no test for pyramids (CPYRAM).
A current MSC guide we could not read: the 2022.1 Quick Reference Guide's PDF (Hexagon's documentation site) is past
our reader's size limit, and no 2021-or-later MSC page with the GEOMCHECK table was found to read instead. Autodesk
Nastran's GEOMCHECK (Autodesk Nastran Reference Manual, Case Control, GEOMCHECK; a different product) lists pyramid
tests PYR_IAMAX, PYR_IAMIN, PYR_SKEW, PYR_TAPER, PYR_WARP (a face warping ANGLE, default 45 degrees), PYR_EPAD and
PYR_EPLR, and no pyramid aspect ratio or Jacobian. Siemens' NX Nastran element-check help lists aspect ratio,
Jacobian sign and warp for CPYRAM, without the keyword defaults on the page we found. None of these confirms MSC's
own pyramid keywords and defaults, so pyramids are judged exactly as they were before 13 Dec: longest edge over
shortest past 100, a corner Jacobian at or under 0, a face warp cosine under 0.707 - the hexahedron's defaults, held
for the pyramid by us (names PYR_AR, PYR_DETJ, PYR_WARP are ours). Every pyramid row's source says so.

AT THE LIMIT. A solid element within one part in a million of a limit is AT it (PLAN-hex18, engines/solid_shape):
met at a strict limit, past at an inclusive one (a Jacobian at 0). A plate within that margin of a Nastran limit is
past (SHMESH-89e, engines/shell_quality.solver_past): the shell steps hold every plate that hair inside, so no plate
is told within that a deck reader's 10 digits could read past. Each count on the screen is judged by its row's rule.

Left out on purpose (no published default we could cite for our measure, or a different quantity):
the edge-point checks in the view (EPLR, EPIA: no midside-node figure is kept per element - engines/fea_solvers
reads the mesh's worst); Ansys's aspect ratio (its own rectangle construction, not an edge ratio),
Jacobian ratio and warping factor (not measured in Ansys's definition), any Ansys solid check; LS-DYNA (publishes no
default element limits; LS-PrePost's checker documents none); Fluent (orthogonal quality and equiangular skewness are
not measured here); OpenFOAM's -allGeometry checks.
"""
from __future__ import annotations

NASTRAN_QRG = "MSC Nastran 2013.1 Quick Reference Guide, Executive Control Statements, GEOMCHECK"
ABAQUS_VERIFY = "Abaqus/CAE User's Guide, Verify Mesh: element shape criteria limits (defaults)"
NASTRAN_PYR_OURS = ("our reading - the MSC Nastran 2013.1 guide's GEOMCHECK lists no pyramid test; the "
                    "hexahedron's default held for the pyramid as before 13 Dec")
ANSYS_SHPP = "Ansys Mechanical APDL Theory Reference 12.1 Element Shape Testing / SHPP, warning limits"
CHECKMESH = "OpenFOAM checkMesh, primitiveMeshCheck.C (v2412) thresholds"

#: solver key -> the name the screen says
SOLVERS: dict[str, str] = {"nastran": "Nastran", "abaqus": "Abaqus", "ansys": "Ansys",
                           "openfoam": "OpenFOAM checkMesh"}
#: the order the choice lists them, per kind of result
FEA_SOLVERS = ("nastran", "abaqus", "ansys")
CFD_SOLVERS = ("openfoam",)

CHECKS: tuple[tuple[str, str, str, str, float, str, str], ...] = (
    # MSC Nastran GEOMCHECK (2013.1 QRG table; the same keywords and defaults in later releases)
    ("nastran", "tet", "aspect", ">", 100.0, "Longest edge over shortest",
     f"{NASTRAN_QRG}: TET_AR 100, \"Longest edge to shortest edge aspect ratio\""),
    ("nastran", "tet", "scaled_jacobian", "<=", 0.0, "Folded or flat", f"{NASTRAN_QRG}: TET_DETJ 0"),
    ("nastran", "hex", "aspect", ">", 100.0, "Longest edge over shortest", f"{NASTRAN_QRG}: HEX_AR 100"),
    ("nastran", "hex", "scaled_jacobian", "<=", 0.0, "Folded or flat", f"{NASTRAN_QRG}: HEX_DETJ 0"),
    ("nastran", "hex", "warp_cos", "<", 0.707, "Face warp (cosine between corner normals)",
     f"{NASTRAN_QRG}: HEX_WARP 0.707"),
    ("nastran", "wedge", "aspect", ">", 100.0, "Longest edge over shortest", f"{NASTRAN_QRG}: PEN_AR 100"),
    ("nastran", "wedge", "scaled_jacobian", "<=", 0.0, "Folded or flat", f"{NASTRAN_QRG}: PEN_DETJ 0"),
    ("nastran", "wedge", "warp_cos", "<", 0.707, "Face warp (cosine between corner normals)",
     f"{NASTRAN_QRG}: PEN_WARP 0.707"),
    # pyramids: OUR reading (see PYRAMIDS above), the hexahedron's defaults as judged before 13 Dec
    ("nastran", "pyr", "aspect", ">", 100.0, "Longest edge over shortest", f"PYR_AR 100: {NASTRAN_PYR_OURS}"),
    ("nastran", "pyr", "scaled_jacobian", "<=", 0.0, "Folded or flat", f"PYR_DETJ 0: {NASTRAN_PYR_OURS}"),
    ("nastran", "pyr", "warp_cos", "<", 0.707, "Face warp (cosine between corner normals)",
     f"PYR_WARP 0.707: {NASTRAN_PYR_OURS}"),
    ("nastran", "quad", "skew_deg", "<", 30.0, "Skew (degrees)", f"{NASTRAN_QRG}: Q4_SKEW 30"),
    ("nastran", "quad", "taper", ">", 0.5, "Taper", f"{NASTRAN_QRG}: Q4_TAPER 0.5"),
    ("nastran", "quad", "warp_coef", ">", 0.05, "Warp coefficient",
     f"{NASTRAN_QRG}: Q4_WARP 0.05 (2H / (D1 + D2), as Altair's Nastran element quality page computes it)"),
    ("nastran", "quad", "min_angle", "<", 30.0, "Smallest corner angle (degrees)", f"{NASTRAN_QRG}: Q4_IAMIN 30"),
    ("nastran", "quad", "max_angle", ">", 150.0, "Largest corner angle (degrees)", f"{NASTRAN_QRG}: Q4_IAMAX 150"),
    ("nastran", "tria", "skew_deg", "<", 10.0, "Skew (degrees)", f"{NASTRAN_QRG}: T3_SKEW 10"),
    ("nastran", "tria", "max_angle", ">", 160.0, "Largest corner angle (degrees)", f"{NASTRAN_QRG}: T3_IAMAX 160"),
    # Abaqus/CAE Verify Mesh (Table "Element shape selection criteria limits": quad/hex/wedge 10 and 160 degrees,
    # tri/tet 5 and 170, aspect ratio 10 for all, shape factor 0.01 for triangles and 0.0001 for tetrahedra)
    *(("abaqus", el, "min_angle", "<", lo, "Smallest corner angle (degrees)", f"{ABAQUS_VERIFY}: under {lo:g}")
      for el, lo in (("quad", 10.0), ("hex", 10.0), ("wedge", 10.0), ("tria", 5.0), ("tet", 5.0))),
    *(("abaqus", el, "max_angle", ">", hi, "Largest corner angle (degrees)", f"{ABAQUS_VERIFY}: over {hi:g}")
      for el, hi in (("quad", 160.0), ("hex", 160.0), ("wedge", 160.0), ("tria", 170.0), ("tet", 170.0))),
    *(("abaqus", el, "aspect", ">", 10.0, "Longest edge over shortest", f"{ABAQUS_VERIFY}: aspect ratio over 10")
      for el in ("quad", "tria", "hex", "wedge", "tet")),
    ("abaqus", "tria", "shape_factor", "<", 0.01, "Shape factor", f"{ABAQUS_VERIFY}: shape factor under 0.01"),
    ("abaqus", "tet", "shape_factor", "<", 0.0001, "Shape factor", f"{ABAQUS_VERIFY}: shape factor under 0.0001"),
    # Ansys MAPDL shape testing, warning limits (Table 12.3): plates without midside nodes
    ("ansys", "tria", "max_angle", ">", 165.0, "Largest corner angle (degrees)", f"{ANSYS_SHPP}: triangle 165"),
    ("ansys", "quad", "max_angle", ">", 155.0, "Largest corner angle (degrees)",
     f"{ANSYS_SHPP}: quadrilateral without midside nodes 155"),
    # OpenFOAM checkMesh: nonOrthThreshold_ 70 (internal faces), skewThreshold_ 4 (every face, boundary too),
    # aspectThreshold_ 1000 (cells)
    ("openfoam", "face", "non_ortho", ">", 70.0, "Non-orthogonality (degrees)", f"{CHECKMESH}: nonOrthThreshold_ 70"),
    ("openfoam", "face", "skewness", ">", 4.0, "Skewness", f"{CHECKMESH}: skewThreshold_ 4"),
    ("openfoam", "cell", "aspect_ratio", ">", 1000.0, "Aspect ratio", f"{CHECKMESH}: aspectThreshold_ 1000"),
)

#: RESULT-7: each solver's checks NOT judged here, said under its table in the sign-off report - so a solver's table
#: is never read as every check that solver has
NOT_JUDGED: dict[str, str] = {
    "nastran": "its edge-point checks on midside nodes (EPLR, EPIA), its checks on beams, bars and rigid elements; "
               "the pyramid rows are our reading, not the guide's",
    "abaqus": "its geometric deviation factor, short and long edges, stable time increment and maximum frequency",
    "ansys": "its aspect ratio, angle and parallel deviation, Jacobian ratio and warping factor, every check on solid "
             "elements and on plates with midside nodes",
    "openfoam": "the checks checkMesh runs only with -allGeometry or -allTopology, and its validity checks (closed "
                "cells, face pyramids: the run's own)",
}

#: GEOMCHECK's own name of each Nastran row: (element, figure) -> name
NASTRAN_NAMES: dict[tuple[str, str], str] = {
    ("tet", "aspect"): "TET_AR", ("tet", "scaled_jacobian"): "TET_DETJ",
    ("hex", "aspect"): "HEX_AR", ("hex", "scaled_jacobian"): "HEX_DETJ", ("hex", "warp_cos"): "HEX_WARP",
    ("wedge", "aspect"): "PEN_AR", ("wedge", "scaled_jacobian"): "PEN_DETJ", ("wedge", "warp_cos"): "PEN_WARP",
    ("pyr", "aspect"): "PYR_AR", ("pyr", "scaled_jacobian"): "PYR_DETJ", ("pyr", "warp_cos"): "PYR_WARP",
    ("quad", "skew_deg"): "Q4_SKEW", ("quad", "taper"): "Q4_TAPER", ("quad", "warp_coef"): "Q4_WARP",
    ("quad", "min_angle"): "Q4_IAMIN", ("quad", "max_angle"): "Q4_IAMAX",
    ("tria", "skew_deg"): "T3_SKEW", ("tria", "max_angle"): "T3_IAMAX"}
#: GEOMCHECK's edge-point tests of a tetrahedron with midside nodes (engines/fea_solvers reads the mesh's worst):
#: name -> (default, what it holds). TET_EPLR: the midside node's place along its edge, as a ratio of the edge;
#: TET_EPIA: the included angle at the midside node. The defaults engines/fea_solvers has always read; not read again
#: from the guide for this table.
NASTRAN_EDGE_POINT: dict[str, tuple[float, str]] = {
    "TET_EPLR": (0.5, f"{NASTRAN_QRG}: TET_EPLR 0.5 (the node between the edge's quarter points)"),
    "TET_EPIA": (150.0, f"{NASTRAN_QRG}: TET_EPIA 150 (an included angle of at least 150 degrees)")}


def nastran_geomcheck() -> list[tuple[str, str, str, float, str, str]]:
    """THE ONE NASTRAN TABLE: (element, figure, op past when, limit, GEOMCHECK name, source) for every GEOMCHECK test
    the product judges."""
    return [(el, fig, op, lim, NASTRAN_NAMES[(el, fig)], src)
            for solver, el, fig, op, lim, _w, src in CHECKS if solver == "nastran"]


#: element -> (one, many) as the screen says them
ELEMENT_WORDS: dict[str, tuple[str, str]] = {
    "tet": ("tetrahedron", "tetrahedra"), "hex": ("hexahedron", "hexahedra"), "wedge": ("wedge", "wedges"),
    "pyr": ("pyramid", "pyramids"),
    "quad": ("quad", "quads"), "tria": ("triangle", "triangles"), "face": ("face", "faces"), "cell": ("cell", "cells")}


def checks_for(solver: str) -> list[tuple[str, str, str, float, str, str]]:
    """The rows of one solver: (element, figure, op, limit, words, source)."""
    return [row[1:] for row in CHECKS if row[0] == solver]


#: how near its limit a value is AT it, as a share of the limit: the one figure for a solver's limits (at_limit), our
#: own limits (engines/solid_shape.AT_PART, PLAN-hex18 / PLAN-hex29) and a typed limit (engines/mesh_requirements
#: .AT_LIMIT_TOL). One part in a hundred thousand: a 45 degree corner laid out exactly measures 44.99992 once a
#: countersink beside it has moved its rows.
AT_PART = 1e-5


def at_limit(limit: float) -> float:
    """How near its limit a value is AT it: AT_PART of it, as engines/solid_shape._eps judges our own limits
    (PLAN-hex18). A value at a strict limit (">", "<") is met, never past by a rounding hair; at an inclusive one
    ("<=", ">=" - Nastran's Jacobian at or under 0) it is past, as the solver's own rule says."""
    return AT_PART * max(1.0, abs(float(limit)))


def is_past(op: str, value, limit: float):
    """Past the limit, a value AT it judged as at it (`at_limit`). Works on a number or a numpy array (NaN: never
    past)."""
    e = at_limit(limit)
    return {"<": value < limit - e, "<=": value <= limit + e, ">": value > limit + e, ">=": value >= limit - e}[op]


__all__ = ["CFD_SOLVERS", "CHECKS", "ELEMENT_WORDS", "FEA_SOLVERS", "NASTRAN_EDGE_POINT", "NASTRAN_NAMES", "NOT_JUDGED",
           "SOLVERS",
           "at_limit", "checks_for", "is_past", "nastran_geomcheck"]
