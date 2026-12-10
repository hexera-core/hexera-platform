# Responsibility: THE LAYOUT PLAN (SHMESH-181) - what a model may decide about a shell mesh's layout before the first
# mesh (rings round each hole, rows across each strip, node counts per side, size and mapped/free per face), the ids it
# names things by (stable for one midsurface.brep), the draft it edits (describe_layout) and the report of what the mesh
# made of each wish (report).
# Boundaries: reads the mid-surface (OpenCASCADE, gmsh for the draft); meshes nothing; never raises from a hook - a wish
# that cannot be met falls back to the mesher's own choice for that feature, said in the report.
# Collaborates with: engines/gmsh/shell_adapter.py (mesh_shell(plan=...), the hooks), shell_structured.py (washers),
# shell_features.py (strip rows), docs/RULES.md SHMESH-181.
"""THE LAYOUT PLAN CONTRACT (SHMESH-181).

    describe_layout(brep, record, requirements=None, mm_per_unit=1.0) -> {"version": 1, "mm_per_unit", "faces": [..],
        "edges": [..], "holes": [..], "strips": [..]}  - everything the model is shown BEFORE meshing, each with the
        mesher's own DEFAULT choice (a draft to edit) and xyz anchors ("at", mm) to label pictures with. Ids are stable for
        one midsurface.brep: F<k> its k-th sewn face (record["surface_faces"] order), E<k> its k-th edge (OpenCASCADE
        MapShapes order), H<k> its k-th hole (an inner loop of one face, bounding that face only), all 1-based.
      faces:  {"id", "mid", "kind" ("plane", "cylinder", ...), "area_mm2", "four_sided", "sides_mm", "edges": [E..],
               "at", "default": {"size_mm", "mapped"}}
      edges:  {"id", "kind" ("line", "circle", ...), "length_mm", "faces": [F..], "free", "at", "default": {"count"}}
      holes:  {"id", "face", "shape" ("round", "slot", "square", "other"), "diameter_mm", "edges": [E..], "to_edge_mm",
               "to_hole_mm", "to_line_mm" (nearest feature line: an edge two faces share), "at",
               "default": {"rings", "ring_mm", "count"} (rings 0: no washer by default, "why" says why)}
      strips: {"id" (its face F..), "long": [E..], "ends": [E..], "width_mm", "length_mm", "turn_deg", "at",
               "default": {"rows"}}  - narrow four-sided faces (fillets, bends, groove floors)
    PLAN (every key and field optional): {"holes": {H: {"rings": int, "ring_mm": float, "count": int}},
        "strips": {F or E (a long edge of the strip): {"rows": int}}, "sides": {E: int (segments)},
        "faces": {F: {"size_mm": float, "mapped": bool}}}
    mesh_shell(..., plan=None): plan None is today's mesh, unchanged. A plan's entries are WISHES: counts must close round
    a face and match along a run of faces, rings must fit; the mesher resolves, never fails a mesh for a wish, and returns
    applied["layout"] = {"entries": [{"kind", "id", "field", "wanted", "got", "status": "met" | "changed" |
    "not possible" | "unknown id", "why"}], "met", "changed", "not_possible"} - got measured on the delivered mesh.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: SHMESH-181: the plan's own version (describe_layout's output carries it)
VERSION = 1
#: the plan's kinds and each kind's fields
FIELDS = {"holes": ("rings", "ring_mm", "count"), "strips": ("rows",), "sides": ("count",),
          "faces": ("size_mm", "mapped")}


def describe_layout(brep: Path | str, record: dict, requirements: dict | None = None,
                    mm_per_unit: float = 1.0) -> dict:
    """The draft layout a model edits (module notes)."""
    raise NotImplementedError


def report(mesh, plan: dict | None, notes: list | None = None) -> dict | None:
    """The plan report on the delivered mesh (module notes); None with no plan."""
    raise NotImplementedError
