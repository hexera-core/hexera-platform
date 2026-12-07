"""A body-fitted run could not be reviewed at all, and this is what it was missing.

THE FAILURE, which is not a theory. `bodyfit/_shared._RENDER_ARTIFACTS` declares
`mesh_paths.surface` `required=True`, and `engines/manifest._published_surface` publishes
`<workspace>/mesh.msh` or states its absence. Nothing in the bodyfit package wrote that file. So
every body-fitted run - a 61.5M-cell plate at 28.34 h on the real Corintis part - would have
meshed, passed its gates, written its manifest, and then been refused EVIDENCE_MISSING at the
review before any renderer started. The cut-cell route learned the identical lesson expensively on
job 57b613d7: 283,410,955 cells, every gating criterion passed, "required artifact
'mesh_paths.surface' does not exist".

AND A SECOND ONE BESIDE IT. `finalize` passed `patch_entities={n: [] for n in patch_types}` -
every tag list EMPTY - and `manifest.renderable_entities` returns only the names whose list is
non-empty, because "a name with an empty one is a boundary the mesh HAS that this engine's review
surface does not carry". So the manifest said the mesh had thirteen boundaries and that none of
them could be drawn: the PATCH obligation had nothing to name and discovery came up empty.

THE CONTROL IS EXECUTED, NOT DESCRIBED. `test_without_the_aids_the_product_itself_refuses` builds
the same delivered workspace, skips the new pass, and asks the product's own publisher - the one
test here that would still pass if every other assertion were deleted.

WHAT IS STILL MISSING AFTER THIS, asserted rather than left for a reader to discover: the
INTERIOR. `spec.review_requires_the_interior` is True, so the region obligation never waives, and
`render_adapter.expand_region_targets` offers a region only when a volume resolved or a cut frame
came home that a cell is countable in. This route exports neither yet. A bodyfit review therefore
now REACHES the renderer and refuses on the interior, instead of refusing before it starts - and
the two absences are published with their reasons attached (`review_aids.NO_VOLUME_WHY`,
`NO_CUTS_WHY`) rather than as dangling paths, which is what `manifest._published_volume` insists
on in those words: "Absence is a real, stated state; a stand-in path is not."
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from foam_fixtures import write_row_of_hexes  # noqa: E402

from meshpipeline.engines.bodyfit import finalize as F  # noqa: E402
from meshpipeline.engines.bodyfit import review_aids as RA  # noqa: E402
from meshpipeline.engines.manifest import _published_surface, renderable_entities  # noqa: E402
from meshpipeline.render.boundary_index import write_index  # noqa: E402

#: The two regions a body-fitted cold plate delivers, and the order the surface must carry them in.
REGIONS = ("fluid", "solid")


def _delivered(tmp_path, regions=REGIONS, *, index=True) -> Path:
    """A workspace shaped like one a finished body-fitted run leaves behind.

    THE POLYMESH IS REAL, from `tests/foam_fixtures.write_row_of_hexes` - three unit hexes with
    inlet/outlet/wall, every face wound so its normal points out of its owner. The boundary index
    is then written by the PRODUCT's own `boundary_index.write_index`, exactly as
    `runner._run_bodyfit_local` writes it, because the whole claim being tested is that the review
    surface comes out of that sidecar.

    AND THERE IS NO VTK TREE AND NO STAGED CAD HERE, deliberately, which is the state a real
    bodyfit workspace is in: the chain runs no foamToVTK, so the index is the only source there is.
    """
    ws = tmp_path / "ws"
    for r in regions:
        pm = ws / "constant" / r / "polyMesh"
        write_row_of_hexes(pm)
        if index:
            write_index(pm, region=r)
    return ws


def _report(regions=REGIONS) -> dict:
    """The report `finalize` reads, carrying only what it actually requires."""
    return {
        "plan": {"domain": {"lo": [0.0, 0.0, 0.0], "hi": [3.0, 1.0, 1.0]}},
        "regions": {r: {"type": ("fluid" if r == "fluid" else "solid"),
                        "checkmesh_ok": True, "checkmesh_why": "Mesh OK",
                        "patches": {"inlet": 1, "outlet": 1, "wall": 12},
                        "wall_patch": "wall", "wall_faces": 12}
                    for r in regions},
        "zones": {r: 3 for r in regions},
        "regions_found": list(regions),
        "regions_expected": sorted(regions),
        "mesh_ok": True,
    }


# #
# the control
# #
def test_without_the_aids_the_product_itself_refuses(tmp_path):
    """The delivered workspace, asked of the product's own publisher, with the new pass skipped.

    Both halves of the defect in one place and neither of them stated by this test: the surface is
    absent because no file is there, and nothing is renderable because every tag list is empty.
    """
    ws = _delivered(tmp_path)
    assert not (ws / "mesh.msh").exists(), "the chain writes no msh of its own"
    assert _published_surface(ws) is None, (
        "this is what the review resolves `mesh_paths.surface` to, and it is the EVIDENCE_MISSING")

    # ...and the entity map as finalize used to build it
    patch_types = F.delivered_boundary_types(ws, [])
    assert sorted(patch_types) == ["inlet", "outlet", "wall"]
    assert renderable_entities({"patches": {n: [] for n in patch_types}}) == [], (
        "every tag list empty means nothing can be drawn, so no patch obligation can be met")


# #
# the surface itself
# #
def test_the_surface_is_written_and_carries_every_delivered_region(tmp_path):
    ws = _delivered(tmp_path)
    out = RA.review_aids(ws, list(REGIONS))

    assert out["surface"] == "mesh.msh", out.get("surface_why")
    assert (ws / "mesh.msh").is_file()
    assert sorted(out["groups"]) == ["fluid", "solid"]
    assert all(out["groups"][r] for r in REGIONS), "a region with no entity tag draws nothing"
    assert out["bbox"] and len(out["bbox"]) == 6


def test_the_file_opens_in_the_reader_the_review_uses(tmp_path):
    """THE ONLY ASSERTION THAT MATTERS ABOUT THE FORMAT. `review_surface.build_region_msh` makes
    every element a triangle because `sandbox/mesh_reader.read_mesh` prefixes each face block with
    a corner-count column and then np.vstack()s the blocks, so a group holding both quadrangles
    and pentagons raises ValueError and the review never opens. Measured on a real two-region
    case: the mixed-type file is 28,781,401 bytes and read_mesh FAILS. This asks the reader."""
    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
    from meshpipeline.sandbox.mesh_reader import read_mesh

    ws = _delivered(tmp_path)
    assert RA.review_aids(ws, list(REGIONS))["surface"] == "mesh.msh"
    mesh = read_mesh(str(ws / "mesh.msh"), COMPLETED_MESH_UNIT.value)
    # `physical_groups` rows are (dim, tag, name, entity tags)
    assert sorted(g[2] for g in mesh.physical_groups) == ["fluid", "solid"], mesh.physical_groups
    assert sorted(mesh.entity_tags_by_name) == ["fluid", "solid"]


def test_the_wetted_wall_comes_first_and_its_side_of_the_interface_is_the_one_kept(tmp_path):
    """The order is load-bearing twice: `ReviewRegions` keeps the EARLIER region's side of each
    `<a>_to_<b>` pair (they are the same surface - 93,600 faces on both sides of the cut-cell
    plate) and `review_surface._fit` gives the interface patches first claim on the triangle
    budget. Fluid first therefore means the surface the review opens this file to look at is the
    WETTED wall, carried once, at the resolution the budget can afford."""
    regions = RA.review_regions(["solid", "chip", "fluid"])
    assert regions.names == ("fluid", "chip", "solid"), (
        "fluid first, then whatever else the split delivered, in a stable order")
    # ONE SIDE OF EACH OF THE THREE PAIRS IS DROPPED, and it is the LATER region in that order.
    # Which side is kept does not matter - they are the same faces - but that exactly half the
    # ordered pairs are carried does, because carrying both doubles the interface geometry in a
    # file sized by a triangle budget.
    assert regions.skip == frozenset({"chip_to_fluid", "solid_to_fluid", "solid_to_chip"})
    assert sorted(regions.interface - regions.skip) == [
        "chip_to_solid", "fluid_to_chip", "fluid_to_solid"]
    assert len(regions.interface) == 6 and len(regions.skip) == 3
    # and a part with no fluid region at all is still carried rather than dropped
    assert RA.review_regions(["solid"]).names == ("solid",)


def test_the_staged_cad_is_never_the_source(tmp_path):
    """THE TRAP NEXT DOOR. `snappy_multiregion/multiregion_runner.py` builds its review msh out of
    `constant/triSurface/<region>.stl` - the surfaces the mesher was GIVEN. Here that would be the
    one picture a reviewer must not be shown: the whole claim of this route is that the delivered
    wall sits ON the CAD, so drawing the CAD and labelling it the delivered boundary makes a
    body-fitted mesh and a staircased one identical.

    So: an STL is staged that does NOT match the mesh, and the surface is built with the index
    removed. If the CAD were a source the file would appear; it must not.
    """
    ws = _delivered(tmp_path, index=False)
    tri = ws / "constant" / "triSurface"
    tri.mkdir(parents=True)
    for r in REGIONS:
        (tri / f"{r}.stl").write_text(
            "solid x\n facet normal 0 0 1\n  outer loop\n"
            "   vertex 0 0 0\n   vertex 9 0 0\n   vertex 0 9 0\n"
            "  endloop\n endfacet\nendsolid x\n")

    out = RA.review_aids(ws, list(REGIONS))
    assert out["surface"] is None, "the staged CAD is not a delivered boundary"
    assert not (ws / "mesh.msh").exists()
    assert out["surface_why"], "an absence has to say which absence it is"


def test_a_split_that_delivered_nothing_says_so_rather_than_raising(tmp_path):
    ws = tmp_path / "ws"
    (ws / "constant").mkdir(parents=True)
    out = RA.review_aids(ws, [])
    assert out["surface"] is None
    assert "no region directory" in out["surface_why"]
    assert out["surface_regions"] == []


# #
# what finalize publishes
# #
def test_finalize_publishes_the_surface_and_its_groups(tmp_path):
    ws = _delivered(tmp_path)
    report = _report()
    report["review"] = RA.review_aids(ws, list(REGIONS))
    (ws / "bodyfit_report.json").write_text(json.dumps(report))

    res = F.finalize(ws, [], "bodyfit")
    assert res["success"] is True, res["output"]

    m = json.loads((ws / "mesh_manifest.json").read_text())
    assert m["mesh_paths"]["surface"] == str((ws / "mesh.msh").resolve())
    assert renderable_entities(m) == ["fluid", "solid"], (
        "the regions are what this engine's review surface draws, so they are what a patch "
        "obligation can name")
    # the declared boundaries are still there with no tags, which is what they are
    assert m["patches"]["wall"] == []


def test_finalize_states_the_two_absences_instead_of_promising_them(tmp_path):
    """`manifest._published_volume`: "Absence is a real, stated state; a stand-in path is not."
    A dangling volume path cost job 0ff6f9e5 its review - the interior had been UNLINKED to get
    the archive under its ceiling and the manifest still promised three cuts through it."""
    ws = _delivered(tmp_path)
    report = _report()
    report["review"] = RA.review_aids(ws, list(REGIONS))
    assert report["review"]["volume"] is None
    assert report["review"]["cuts"] == []
    assert "no foamToVTK" in report["review"]["volume_why"]
    assert "interior this route does not export" in report["review"]["cuts_why"]
    (ws / "bodyfit_report.json").write_text(json.dumps(report))

    F.finalize(ws, [], "bodyfit")
    m = json.loads((ws / "mesh_manifest.json").read_text())
    assert m["mesh_paths"]["volume"] is None

    # AND THE REGION OBLIGATION THEREFORE STILL STANDS, which is the honest outcome and the next
    # gap rather than this one. `review_requires_the_interior` is what keeps it standing.
    from meshpipeline.contracts.review_evidence import TargetKind
    from meshpipeline.engines.registry import get_spec

    spec = get_spec("bodyfit")
    assert spec.review_requires_the_interior is True
    obs = spec.expected_target_obligations(m, {}, "")
    assert [o for o in obs if o.kind is TargetKind.REGION], (
        "an absent volume must NOT waive the region obligation here - a review of the outside of "
        "a mesh whose whole point is the inside would pass with no concerns")
    assert [o for o in obs if o.kind is TargetKind.PATCH][0].exact_ids == (
        "patch:fluid", "patch:solid")


# #
# the pass is actually wired into the run
# #
def test_the_run_builds_it_after_the_index_and_before_it_reports(tmp_path):
    """The ORDER is the load-bearing part: the index is the only source the surface has here, and
    it is written after the mappedWall retype so its stamp matches the `boundary` file on disk."""
    import inspect

    from meshpipeline.engines.bodyfit import runner as R

    src = inspect.getsource(R._run_bodyfit_local)
    assert src.count("review_aids(ws, found") == 1
    assert src.index("write_index(polymesh") < src.index("review_aids(ws, found"), (
        "the surface reads the index, so the index has to exist first")
    assert src.index("review_aids(ws, found") < src.index('report["mesh_ok"]'), (
        "the report is written straight after mesh_ok, so the review key has to be set before it")
    assert "budget_left_s=left" in src, (
        "a pass killed with the machine leaves a part-written msh and nothing to say why")
