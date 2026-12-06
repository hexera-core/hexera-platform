# Responsibility: Hold every internal identifier that has a user-facing name, and that name.
# Owns: the words themselves, grouped by the vocabulary they belong to.
# Boundaries: DATA ONLY - no imports, no logic, no formatting.
from __future__ import annotations

from typing import Final

#: Mesh engines. Keys are the registry names (the folder under `engines/`).
MESH_ENGINES: Final[dict[str, str]] = {
    "bodyfit":            "hex core",
    "cfmesh":             "even-layer cube mesh",
    "gmsh":               "tetrahedral or shell mesh",
    "netgen":             "tetrahedral mesh with wall layers",
    "snappy":             "snapped cube mesh",
    "snappy_multiregion": "cube mesh, one per region",
    "snapgrid":           "cube mesh, one per part",
    "vmtk":               "tube mesh",
}

#: Engines whose name is a NAME ("hex core"), said without an article; every other one is a description ("a snapped
#: cube mesh") and takes one where a sentence uses it as a noun (registry.engine_label's `article`).
NAMED_ENGINES: Final = frozenset({"bodyfit"})

#: WORD-tmp5 amended (WORD-tmp9, 4 Dec, the owner's rule): WHAT EACH ENGINE BUILDS, the name beside "Engine:" in the
#: run box and the result - the mesh it makes in plain words, and NO TOOL NAME anywhere a user reads it (run box, chat,
#: result, plan card, reviewer notes). The console never maps a key itself: the server sends these words
#: (events.meshing, final_result._engine_line, pipeline/engine_select). MESH_ENGINES stays the short name a sentence
#: uses ("hex core could not mesh this shape ... trying cube mesh next"). The tools' own names stay as aliases (below)
#: so a user or a model who types one still finds the engine; exports and download names keep format names. The two cube
#: meshes are told apart by what the user sees at the wall: one cuts the cubes there and snaps them on, the other lays
#: one even layer of cells along the whole wall first.
MESH_ENGINE_BUILDS: Final[dict[str, str]] = {
    "bodyfit":            "CAD-fitted mesh (wall layers + cube core)",
    "cfmesh":             "Cube mesh (even layer along the wall)",
    "gmsh":               "Tetrahedral or shell mesh",
    "netgen":             "Tetrahedral mesh with wall layers",
    "snappy":             "Cube mesh (cut and snapped to the wall)",
    "snappy_multiregion": "Cube mesh, one per region",
    "snapgrid":           "Cube mesh, one per part (thermal model)",
    "vmtk":               "Tube mesh",
}

#: WHY THIS ENGINE, in one short plain clause - the run box's "Choosing the engine" says it beside the engine on every
#: route (owner, 6 Dec: engine, why, CAD check). What the engine is good at, never a claim about the user's part.
MESH_ENGINE_WHY: Final[dict[str, str]] = {
    "bodyfit":            "its cells follow your CAD closely, with wall layers on every wall",
    "cfmesh":             "it lays one even layer of cells along every wall",
    "gmsh":               "it meshes any solid or thin-walled part and keeps its curved surfaces",
    "netgen":             "it adds wall layers to a tetrahedral mesh",
    "snappy":             "it copes with complex shapes and keeps their sharp edges",
    "snappy_multiregion": "it meshes every region of your model in one go",
    "snapgrid":           "it meshes every part of a thermal model and the gaps between them",
    "vmtk":               "it follows the centre line of tubes and vessels",
}

#: WORD-tmp9: the tool names no user-facing engine word may carry (the hygiene test). A file FORMAT the user asked for
#: (an OpenFOAM mesh, a Fluent .msh, an Abaqus deck) is not a tool name and stays.
TOOL_NAMES: Final[tuple[str, ...]] = ("snappyHexMesh", "snappy", "cfMesh", "cartesianMesh", "Gmsh", "Netgen", "VMTK",
                                      "fTetWild", "TetGen", "MMG", "splitMeshRegions", "Snap-grid")


def engine_builds(key: str) -> str:
    """WORD-tmp5/6: the engine as what it builds ("Cube mesh (snapped to the surface)"); its short name for an engine
    not listed."""
    k = str(key or "").strip()
    return MESH_ENGINE_BUILDS.get(k) or MESH_ENGINES.get(k, k)


#: Other names a user may type for a mesh engine (never shown): its older names, so a typed request still finds
#: it. "body-fitted" alone also describes most meshers' walls, so the text scan
#: (agents/intake/vocabulary.engines_named_in) reads it as this engine only when it is not describing a mesh, a
#: wall or layers ("use body-fitted" yes, "a body-fitted mesh" no).
MESH_ENGINE_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "bodyfit": ("hexcore", "hex-core", "CAD-fitted", "cad fitted", "cadfitted", "body-fitted", "body fitted"),
    # WORD-tmp9: the tools' own names, never shown, still read when typed
    "cfmesh": ("cfMesh", "cartesianMesh", "even layer cube mesh"),
    "gmsh": ("Gmsh",),
    "netgen": ("Netgen",),
    "snappy": ("snappyHexMesh", "snappy hex mesh", "cube mesh"),        # plain "cube mesh": the first of the two
    "snappy_multiregion": ("snappyHexMesh multi-region",),
    "snapgrid": ("Snap-grid multi-region (ECXML)", "snap-grid", "snapgrid multi-region"),
    "vmtk": ("VMTK",),
}

#: Simulation purposes - what the user is trying to find out.
PURPOSES: Final[dict[str, str]] = {
    "structural":              "Structural / FEA",
    "external_cfd":            "External CFD",
    "internal_cfd":            "Internal CFD",
    "conjugate_heat_transfer": "Conjugate heat transfer",
}

#: Input kinds - what the submitted geometry represents.
INPUT_KINDS: Final[dict[str, str]] = {
    "solid-body":     "Solid body",
    "fluid-domain":   "Fluid domain",
    "body-surface":   "Body surface",
    "solid-assembly": "Solid assembly",
    "planar-domain":  "Planar domain",
}

#: Every vocabulary above, by name. A guard walks this to check coverage, so a new vocabulary is
#: regulated by being added here rather than by anyone remembering to test it.
VOCABULARIES: Final[dict[str, dict[str, str]]] = {
    "mesh_engine": MESH_ENGINES,
    "purpose":     PURPOSES,
    "input_kind":  INPUT_KINDS,
}


def display_name(vocabulary: str, key: str) -> str:
    k = str(key or "").strip()
    return VOCABULARIES.get(vocabulary, {}).get(k, k)
