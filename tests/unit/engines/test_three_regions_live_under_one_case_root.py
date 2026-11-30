# Responsibility: Where a multi-region deliverable lives on disk, and that the three route-independent readers of it all answer.
# Owns: the one layout decision every body-fitted engine inherits; nothing about how the mesh is made.
# Boundaries: layout only. What each reader then DOES with its answer is its own test's business.
"""Corintis asked for the plate and the chip "meshed separately, conformal at the interface".

The tempting reading is two case directories, `plate/` and `chip/`, each with its own polyMesh.
It is the wrong one, for two independent reasons.

FIRST, `splitMeshRegions` already gives them what they asked for. It cuts one mesh along existing
cell faces into `constant/<region>/polyMesh` directories coupled by interface patches with matched
faces, so each region IS a separate case that a solver reads on its own, and the interface is
conformal by construction rather than by matching afterwards. Measured on a real two-region probe:
784 faces on each side, areas equal to a relative 4.0e-16, and identical coordinate hashes at
10 picometre rounding.

SECOND, and this is why it is a test and not a comment: three readers that have nothing to do with
which mesher ran all glob `constant/*/polyMesh/...` at the WORKSPACE ROOT. A `plate/` + `chip/`
layout makes every one of them answer empty, and answering empty is not an error - the manifest
simply ships with no patch counts, the bundle record claims no cells, and the gate sees no meshed
region. So the failure is silent, which is the kind this project keeps paying for.

These tests build the chosen layout by hand and hold all three readers answering on it. They are
cheap and they are the first thing a new engine's layout has to satisfy.
"""
from __future__ import annotations

from pathlib import Path

from meshpipeline.engines.bundled_delivery import CELLS_FILE, cells_in_archive
from meshpipeline.engines.cfmesh_conjugate.gates import meshed_regions
from meshpipeline.engines.manifest import _patch_face_counts

#: The layout of record for every body-fitted route: one case root, one directory per region.
REGIONS = ("fluid", "solid", "chip")

#: What each region's boundary file says, as splitMeshRegions writes it. The interface patches are
#: `mappedWall`, which is what the delivered sidecar carries and what `checkMesh` needs retyped on
#: a check-time copy.
BOUNDARY = """FoamFile
{{
    version 2.0; format ascii; class polyBoundaryMesh;
    location "constant/{region}/polyMesh"; object boundary;
}}

{n}
(
{body}
)
"""


def _patch(name: str, kind: str, nfaces: int, start: int) -> str:
    return ("    %s\n    {\n        type            %s;\n"
            "        nFaces          %d;\n        startFace       %d;\n    }\n"
            % (name, kind, nfaces, start))


def write_case(root: Path, regions=REGIONS, *, decomposed: bool = False) -> Path:
    """One case root with a polyMesh per region, each carrying a boundary and an owner.

    `owner` and not just the directory: splitMeshRegions makes the directory before it writes into
    it, so a run killed between the two leaves a region that exists and holds nothing, and the gate
    is written to refuse exactly that.
    """
    for i, r in enumerate(regions):
        pm = root / "constant" / r / "polyMesh"
        pm.mkdir(parents=True, exist_ok=True)
        patches = [_patch("wall_outer", "wall", 1000 + i, 0)]
        for other in regions:
            if other != r:
                patches.append(_patch(f"{r}_to_{other}", "mappedWall", 784, 1000 + i))
        pm.joinpath("boundary").write_text(
            BOUNDARY.format(region=r, n=len(patches), body="".join(patches)))
        pm.joinpath(CELLS_FILE).write_text("FoamFile { note \"nCells: %d\"; }\n0\n()\n" % (10 * i))
    if decomposed:
        for rank in range(2):
            for r in regions:
                pm = root / ("processor%d" % rank) / "constant" / r / "polyMesh"
                pm.mkdir(parents=True, exist_ok=True)
                pm.joinpath(CELLS_FILE).write_text("0\n()\n")
    return root


def test_the_manifest_counts_faces_in_every_region(tmp_path):
    """`_patch_face_counts` sums per BARE patch name across the regions, so an interface shows up
    on both sides and a wall shows up once per region that reaches it."""
    ws = write_case(tmp_path / "ws")
    counts = _patch_face_counts(ws)
    assert counts, "the manifest found no patches under constant/<region>/polyMesh"
    # one interface patch per ordered pair: fluid_to_solid, solid_to_fluid, and so on
    for a in REGIONS:
        for b in REGIONS:
            if a != b:
                name = f"{a}_to_{b}"
                assert counts.get(name) == 784, f"{name} came back as {counts.get(name)}"
    assert counts["wall_outer"] == 1000 + 1001 + 1002, (
        "wall_outer should sum across the three regions that each declare one")


def test_the_gate_sees_every_region_that_has_cells(tmp_path):
    ws = write_case(tmp_path / "ws")
    assert sorted(meshed_regions(ws)) == sorted(REGIONS)


def test_the_gate_refuses_a_region_directory_that_holds_nothing(tmp_path):
    """splitMeshRegions makes the directory before it writes into it, so this is a real state and
    the one the gate exists for."""
    ws = write_case(tmp_path / "ws")
    (ws / "constant" / "chip" / "polyMesh" / CELLS_FILE).unlink()
    assert sorted(meshed_regions(ws)) == ["fluid", "solid"], (
        "a region with a directory and no cells must not count as meshed")


def test_the_bundle_record_finds_the_cells_of_a_merged_delivery(tmp_path):
    """Archive member names for the merged case: one rank, recorded as the empty string."""
    names = [f"bundle/constant/{r}/polyMesh/{CELLS_FILE}" for r in REGIONS]
    names += [f"bundle/constant/{r}/polyMesh/boundary" for r in REGIONS]   # not cells
    got = cells_in_archive(names, "bundle")
    assert got == {r: [""] for r in REGIONS}, got


def test_the_bundle_record_finds_the_cells_of_a_decomposed_delivery(tmp_path):
    names = ["bundle/processor%d/constant/%s/polyMesh/%s" % (k, r, CELLS_FILE)
             for k in (0, 1) for r in REGIONS]
    got = cells_in_archive(names, "bundle")
    assert got == {r: ["processor0", "processor1"] for r in REGIONS}, got


def test_a_second_case_directory_is_invisible_to_all_three(tmp_path):
    """The whole point, stated as a test rather than as a comment.

    Lay the same three regions out as `plate/` + `chip/` sub-cases and every one of the three
    readers answers EMPTY. None of them raises, which is why this had to be measured: a layout
    change here would have shipped a manifest with no patch counts, a bundle claiming no cells and
    a gate seeing no meshed region, with nothing anywhere saying so.
    """
    ws = tmp_path / "ws"
    write_case(ws / "plate", regions=("fluid", "solid"))
    write_case(ws / "chip", regions=("chip",))

    assert _patch_face_counts(ws) == {}, "the manifest should see nothing at the root"
    assert meshed_regions(ws) == [], "the gate should see no meshed region at the root"
    names = [f"bundle/plate/constant/fluid/polyMesh/{CELLS_FILE}",
             f"bundle/chip/constant/chip/polyMesh/{CELLS_FILE}"]
    assert cells_in_archive(names, "bundle") == {}, "the bundle record should see no cells"
