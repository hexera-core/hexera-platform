# Responsibility: Carry the body-fitted builder's system prompt and tool set - kept for the engine seam, though a deterministic driver builds every attempt.
# Boundaries: text and names only.
from __future__ import annotations

BODYFIT_SYSTEM = """WORKFLOW (body-fitted, deterministic): every attempt is built by the engine's driver from bodyfit_spec.json, not by a model: the closed CAD body's own faces are meshed (sized from the body, its thin parts and its curves), prism layers are grown on the wall (gmsh's own extrusion; snappyHexMesh layers on the tetrahedra when that mesh misses a check), and the far-field box is filled with tetrahedra. There is nothing for a model to author; submit_mesh is called by the driver."""

BODYFIT_TOOL_NAMES = {"read_file", "list_directory", "submit_mesh", "run_mesh"}
