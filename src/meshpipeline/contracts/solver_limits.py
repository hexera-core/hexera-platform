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

Left out on purpose (no published default we could cite for our measure, or a different quantity):
MSC Nastran Q4_WARP (a warp coefficient whose definition we could not confirm), the edge-point checks (EPLR: no
midside-node figure is kept per element); Ansys's aspect ratio (its own rectangle construction, not an edge ratio),
Jacobian ratio and warping factor (not measured in Ansys's definition), any Ansys solid check; LS-DYNA (publishes no
default element limits; LS-PrePost's checker documents none); Fluent (orthogonal quality and equiangular skewness are
not measured here); OpenFOAM's -allGeometry checks.
"""
from __future__ import annotations

NASTRAN_QRG = "MSC Nastran Quick Reference Guide, GEOMCHECK defaults"
ABAQUS_VERIFY = "Abaqus/CAE User's Guide, Verify Mesh: element shape criteria limits (defaults)"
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
    ("nastran", "tet", "aspect", ">", 100.0, "Longest edge over shortest", f"{NASTRAN_QRG}: TET_AR 100"),
    ("nastran", "tet", "scaled_jacobian", "<=", 0.0, "Folded or flat", f"{NASTRAN_QRG}: TET_DETJ 0"),
    ("nastran", "hex", "aspect", ">", 100.0, "Longest edge over shortest", f"{NASTRAN_QRG}: HEX_AR 100"),
    ("nastran", "hex", "scaled_jacobian", "<=", 0.0, "Folded or flat", f"{NASTRAN_QRG}: HEX_DETJ 0"),
    ("nastran", "hex", "warp_cos", "<", 0.707, "Face warp (cosine between corner normals)",
     f"{NASTRAN_QRG}: HEX_WARP 0.707"),
    ("nastran", "wedge", "aspect", ">", 100.0, "Longest edge over shortest", f"{NASTRAN_QRG}: PEN_AR 100"),
    ("nastran", "wedge", "scaled_jacobian", "<=", 0.0, "Folded or flat", f"{NASTRAN_QRG}: PEN_DETJ 0"),
    ("nastran", "wedge", "warp_cos", "<", 0.707, "Face warp (cosine between corner normals)",
     f"{NASTRAN_QRG}: PEN_WARP 0.707"),
    ("nastran", "quad", "skew_deg", "<", 30.0, "Skew (degrees)", f"{NASTRAN_QRG}: Q4_SKEW 30"),
    ("nastran", "quad", "taper", ">", 0.5, "Taper", f"{NASTRAN_QRG}: Q4_TAPER 0.5"),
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

#: element -> (one, many) as the screen says them
ELEMENT_WORDS: dict[str, tuple[str, str]] = {
    "tet": ("tetrahedron", "tetrahedra"), "hex": ("hexahedron", "hexahedra"), "wedge": ("wedge", "wedges"),
    "quad": ("quad", "quads"), "tria": ("triangle", "triangles"), "face": ("face", "faces"), "cell": ("cell", "cells")}


def checks_for(solver: str) -> list[tuple[str, str, str, float, str, str]]:
    """The rows of one solver: (element, figure, op, limit, words, source)."""
    return [row[1:] for row in CHECKS if row[0] == solver]


def at_limit(limit: float) -> float:
    """How near its limit a value is AT it: one part in a million, as engines/solid_shape._eps judges our own limits
    (PLAN-hex18). A value at a strict limit (">", "<") is met, never past by a rounding hair; at an inclusive one
    ("<=", ">=" - Nastran's Jacobian at or under 0) it is past, as the solver's own rule says."""
    return 1e-6 * max(1.0, abs(float(limit)))


def is_past(op: str, value: float, limit: float) -> bool:
    e = at_limit(limit)
    return {"<": value < limit - e, "<=": value <= limit + e, ">": value > limit + e, ">=": value >= limit - e}[op]


__all__ = ["CFD_SOLVERS", "CHECKS", "ELEMENT_WORDS", "FEA_SOLVERS", "SOLVERS", "at_limit", "checks_for", "is_past"]
