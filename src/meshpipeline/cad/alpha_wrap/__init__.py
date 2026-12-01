# Responsibility: THE CFD SURFACE WRAP FOR MESSY EXTERNAL-FLOW FILES - one closed, clean wall laid over a file that is not
# one clean closed solid (loose faces, open edges, overlapping shells, a broken STL), for the CAD-fitted mesher's layers
# and cube fill (docs/RULES.md WRAP-1..6, LAD-cfd-30).
# Owns: the wrap recipe end to end - caps and bridges, the alpha wrap and its hollow guard, the projection back onto the
# file, the sized remesh, the wall gate, the measured distances and every sentence the user reads about the wrap.
# Boundaries: numpy / scipy over triangles in MILLIMETRES (the lab's proven scale), two native programs run as separate
# processes (hexera-alphawrap: CGAL, GPL; mmgs_O3: Mmg, LGPL - docs/reference/third-party.md). It never changes the
# customer's file, never meshes a volume and decides no engine: the CAD-fitted runner calls it (engines/bodyfit).
# Collaborates with: engines/bodyfit/runner.py and bodyfit_mesh.py (the wrap stage and the wall it hands on),
# engines/bodyfit/prism_layers.py (the crossing test), cad/thin_features.py (the thickness the size field reads),
# cad/surface_wrap.py (the exact point-to-surface distance).
"""THE WRAP, IN ONE PARAGRAPH (docs/RULES.md WRAP-1..6).

A file whose surface is not one clean closed solid cannot be the wall of a body-fitted mesh as it is. Commercial
meshers wrap such a file first; so does this. (1) Small flaw holes (a loop of open edges up to a size) are capped and
facing rims (a crack, a seam left open) are bridged, so the wrap does not fall inside (WRAP-1). (2) CGAL's 3D alpha wrap
lays one closed, outward skin over the file - alpha = the box diagonal / 1000, offset = alpha / 10; when more than 20%
of the skin is a thin double wall the wrap went inside through an opening, and alpha is doubled until it stays outside,
up to 2.5% of the diagonal, else the file is refused in plain words: open surfaces, not a closed body (WRAP-2). (3) The
skin's points are pulled back onto the file's wetted faces and any crossing that makes is undone (WRAP-3). (4) The skin
is remeshed by mmgs to sizes measured on it - thickness, gaps, curvature, sharp edges - with a floor at twice the
offset, a Hausdorff bound per part, a triangle budget and a refusal past 4 M triangles (WRAP-4). (5) The wall gate: one
closed outward piece, no crossing triangles, no sliver and no triangle far under its size (a targeted collapse / flip
pass) (WRAP-5). (6) Every delivered wrapped mesh says it was built on a wrapped surface, with that part's own numbers;
every refusal says why and what to do (WRAP-6).
"""
from __future__ import annotations

RULE_CAPS = "WRAP-1"
RULE_WRAP = "WRAP-2"
RULE_PROJECT = "WRAP-3"
RULE_REMESH = "WRAP-4"
RULE_GATE = "WRAP-5"
RULE_WORDS = "WRAP-6"

__all__ = ["RULE_CAPS", "RULE_GATE", "RULE_PROJECT", "RULE_REMESH", "RULE_WORDS", "RULE_WRAP"]
