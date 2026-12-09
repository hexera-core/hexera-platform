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

AND THE INTERIOR, WHICH WAS THE GAP THIS FILE USED TO RECORD AS THE NEXT ONE.
`spec.review_requires_the_interior` is True, so the region obligation never waives, and
`render_adapter.expand_region_targets` offers a region only when a volume resolved or a cut frame
came home that a cell is countable in - so a route that exported neither could reach the renderer
and then refuse on the interior. This package now runs its OWN serial `foamToVTK` and publishes
the coolant's cells.

ITS OWN, AND THAT IS HALF OF WHAT IS ASSERTED HERE. The obvious move was to call
`cfmesh_conjugate/foam_exec.export_volume_vtk`, and that is a cross-engine edge
`architecture/test_engine_contract_layers` forbids - KNOWN_CROSS_ENGINE_EDGES is empty and "can
only shrink". It is also wrong on the merits: that function is most of a rank-merging export,
there because that engine delivers its regions decomposed, and it reads `cfmesh_conjugate.pinch`
to find the ranks. This chain has no ranks. What the two routes DO share is the pair of numbers
that bound any foamToVTK export, and those are `engines/foam_export_times.py`, the peer that
already names that tool's output layout.

WHAT IS STILL MISSING AFTER THIS is the cut FRAMES, published as a stated absence
(`review_aids.NO_CUTS_WHY`) rather than a dangling path, which is what
`manifest._published_volume` insists on in those words: "Absence is a real, stated state; a
stand-in path is not."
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
        "zones": dict.fromkeys(regions, 3),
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


def test_finalize_states_an_absence_instead_of_promising_it(tmp_path):
    """`manifest._published_volume`: "Absence is a real, stated state; a stand-in path is not."
    A dangling volume path cost job 0ff6f9e5 its review - the interior had been UNLINKED to get
    the archive under its ceiling and the manifest still promised three cuts through it.

    ASKED WITH NO OPENFOAM ENVIRONMENT, which is every caller outside the pipeline: there is no
    foamToVTK on PATH to export with, so the volume is absent and says which absence it is."""
    ws = _delivered(tmp_path)
    report = _report()
    report["review"] = RA.review_aids(ws, list(REGIONS))
    assert report["review"]["volume"] is None
    assert report["review"]["cuts"] == []
    assert report["review"]["volume_why"] == RA.NO_BASHRC_WHY
    assert "no cut was drawn" in report["review"]["cuts_why"]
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
    assert "bashrc=bashrc" in src.split("review_aids(ws, found")[1][:200], (
        "the interior export needs the chain's own OpenFOAM environment, and without one it "
        "states NO_BASHRC_WHY instead of exporting")
    # the mesh's own verdict and size are worked out BEFORE the pass, because `mesh_ok` below is
    # set after it - and they decide whether a refused mesh gets an interior at all.
    assert src.index("delivered_ok = ") < src.index("review_aids(ws, found")
    assert src.index("cells = sum(") < src.index("review_aids(ws, found")


# #
# the interior: this package's own export, and the path it leaves
# #
def _vtk(ws: Path, region: str, time_name: str, *, finished: bool = True,
         body: str = "<VTKFile/>") -> Path:
    """One foamToVTK time directory, closed with its .vtm unless asked otherwise.

    `<case>_<n>/` with `<case>_<n>.vtm` BESIDE it is foamToVTK's own layout, and the marker is
    what tells a finished export from one that died partway - both facts measured in
    `engines/foam_export_times.py`, both on a real run before they were.
    """
    d = ws / "VTK" / region / time_name
    d.mkdir(parents=True, exist_ok=True)
    (d / "internal.vtu").write_text(body)
    if finished:
        d.with_suffix(".vtm").write_text("<VTKFile/>")
    return d


def test_the_interior_reaches_into_no_other_engine(tmp_path):
    """THE RULE THIS WHOLE SHAPE EXISTS FOR, executed on the module rather than described.
    `architecture/test_engine_contract_layers.KNOWN_CROSS_ENGINE_EDGES` is empty and its comment
    says it can only shrink, so the export had to be this package's own. Asserted here too
    because this is the file that would have reached, and the obvious edge is one import away."""
    import ast

    src = Path(RA.__file__).read_text(encoding="utf-8")
    bundles = {"cfmesh", "cfmesh_conjugate", "snappy", "snappy_multiregion", "snapgrid"}
    reached = []
    for n in ast.walk(ast.parse(src)):
        mods = []
        if isinstance(n, ast.ImportFrom):
            mods = [n.module or ""]
        elif isinstance(n, ast.Import):
            mods = [a.name for a in n.names]
        for mod in mods:
            reached += [f"{mod} at line {n.lineno}" for b in bundles
                        if mod.startswith(f"meshpipeline.engines.{b}.")]
    assert not reached, f"bodyfit/review_aids.py imports another engine's internals: {reached}"


def test_the_two_bounds_are_the_shared_peer_s_and_not_a_second_copy():
    """Both numbers are the ones the cut-cell route already runs its export under, and neither is
    restated here - a 7,200 and a 40,000,000 that can drift apart is the whole reason they moved
    to a peer rather than being copied into this package."""
    from meshpipeline.engines import foam_export_times as FXT

    assert FXT.EXPORT_TIMEOUT_S == 7200.0
    assert FXT.VOLUME_SKIP_ABOVE_CELLS == 40_000_000
    src = Path(RA.__file__).read_text(encoding="utf-8")
    assert "7200" not in src and "40_000_000" not in src, (
        "a bound was written into this module instead of being read from the peer")


def test_the_coolant_s_cells_are_the_volume_and_the_merged_block_never_is(tmp_path):
    """`splitMeshRegions -overwrite` leaves the UNSPLIT root mesh on disk, so a serial foamToVTK
    writes `VTK/<case>_<n>/internal.vtu` as well - the whole block as one body, which is the very
    thing a review of a split has to be able to tell a real split apart from. With both on disk a
    glob returns the coolant's only by alphabetical luck, so the region is named."""
    ws = _delivered(tmp_path)
    _vtk(ws, "fluid", "case_0")
    _vtk(ws, "fluid", "case_1")            # the newest FINISHED time, and _10 would sort after _9
    _vtk(ws, "solid", "case_1")
    (ws / "VTK" / "case_1").mkdir(parents=True)
    (ws / "VTK" / "case_1" / "internal.vtu").write_text("the merged block")
    (ws / "VTK" / "case_1.vtm").write_text("<VTKFile/>")

    assert RA.review_volume(ws) == "VTK/fluid/case_1/internal.vtu"
    assert RA.review_volume(ws, region="solid") == "VTK/solid/case_1/internal.vtu"


def test_a_truncated_export_is_not_believed(tmp_path):
    """A time directory with no `.vtm` beside it is an export that died partway, and it reads as a
    mesh. Measured on a live run: the newest time was 65,539 bytes stopping mid-base64, pv.read
    raised, and the review opened with no coolant at all on a mesh whose fluid was correct."""
    ws = _delivered(tmp_path)
    _vtk(ws, "fluid", "case_0")
    _vtk(ws, "fluid", "case_1", finished=False)
    assert RA.review_volume(ws) == "VTK/fluid/case_0/internal.vtu", (
        "the unmarked newer time is a truncated export and the finished older one is the mesh")


def test_a_workspace_with_no_export_says_none_rather_than_a_path(tmp_path):
    ws = _delivered(tmp_path)
    assert RA.review_volume(ws) is None
    (ws / "VTK" / "fluid" / "case_0").mkdir(parents=True)
    assert RA.review_volume(ws) is None, "a time directory with no internal.vtu is not a volume"


def test_the_export_runs_publishes_the_coolant_and_gives_the_metal_s_copy_back(tmp_path):
    """THE WIRING, EXECUTED. `bashrc=/dev/null` is a real `_run` through `run_guarded` with no
    foamToVTK on PATH - the same way this repository exercises the cut-cell export - so what is
    asserted is the resolution and the reclaim around it, on a tree staged where the export would
    have written one. The metal's copy is a second copy of every cell that nothing reads; on a
    cold plate it is the larger half of the export, and `return_scope.OPTIONAL_GLOBS` already
    gives these files up first on the way home."""
    ws = _delivered(tmp_path)
    _vtk(ws, "fluid", "case_1", body="x" * 11)
    _vtk(ws, "solid", "case_1", body="y" * 2222)

    out = RA.review_aids(ws, list(REGIONS), bashrc="/dev/null")

    assert out["volume"] == "VTK/fluid/case_1/internal.vtu", out.get("volume_why")
    assert out["volume_bytes"] == 11
    assert (ws / "VTK" / "fluid" / "case_1" / "internal.vtu").is_file()
    assert not (ws / "VTK" / "solid" / "case_1" / "internal.vtu").exists(), (
        "every region but the coolant's is given back on the disk, where a run can die")
    assert out["volume_dropped_bytes"] == 2222
    assert "disk_free_bytes_before_export" in out, (
        "an export stopped by ENOSPC and one stopped by anything else arrive looking identical")
    # ...and the REQUIRED artifact still came out of the index, not out of this tree
    assert out["surface"] == "mesh.msh", out.get("surface_why")


def test_a_refused_mesh_over_the_shared_bar_keeps_its_surface_and_skips_its_interior(tmp_path):
    """The one case that does not export, and the one place this route differs from the cut-cell
    route's skip: there the surface is converted from the very .vtp tree being skipped, so a
    refusal over this size is delivered with no picture of itself at all. Here the surface comes
    from the boundary index, so a reader of a refusal still sees what was refused."""
    from meshpipeline.engines.foam_export_times import VOLUME_SKIP_ABOVE_CELLS

    ws = _delivered(tmp_path)
    out = RA.review_aids(ws, list(REGIONS), bashrc="/dev/null", refused=True,
                         cells=336_666_582)
    assert out["volume"] is None
    assert f"{VOLUME_SKIP_ABOVE_CELLS:,}" in out["volume_why"]
    assert not (ws / "VTK").exists(), "nothing was exported at all"
    assert out["surface"] == "mesh.msh", out.get("surface_why")

    # and a SMALL refusal still exports, because a reviewer may yet be asked about it
    small = RA.review_aids(_delivered(tmp_path / "b"), list(REGIONS), bashrc="/dev/null",
                           refused=True, cells=VOLUME_SKIP_ABOVE_CELLS)
    assert "over the" not in (small.get("volume_why") or "")


def test_a_spent_budget_does_not_start_the_export_and_says_which_it_was(tmp_path):
    """Said as the resource it is: the mesh is on disk and the run's TIME ran out, which a reader
    has to be able to tell apart from a foamToVTK that broke. The machine's own life is derived
    from that same budget, so a pass allowed its own 7,200 s on top of it finishes after the VM
    has been deleted."""
    ws = _delivered(tmp_path)
    out = RA.review_aids(ws, list(REGIONS), bashrc="/dev/null", budget_left_s=0.0)
    assert out["volume"] is None
    assert "budget was spent" in out["volume_why"]
    assert not (ws / "VTK").exists()


def test_a_delivery_with_no_coolant_region_says_so(tmp_path):
    ws = _delivered(tmp_path, regions=("solid",))
    out = RA.review_aids(ws, ["solid"], bashrc="/dev/null")
    assert out["volume"] is None
    assert "no fluid region" in out["volume_why"]
    assert out["surface"] == "mesh.msh", "the metal alone is still a delivered boundary"


def test_the_required_artifact_is_built_before_the_optional_export(tmp_path):
    """THE ORDER, and it is load-bearing twice. The surface is the REQUIRED artifact, so it cannot
    be lost to the export running out of budget; and `review_surface.build_region_msh` prefers a
    .vtp tree over the boundary index when BOTH are on disk, so building it first is what keeps
    the DELIVERED boundary - rather than foamToVTK's copy of it - the thing a first run opens."""
    import inspect

    src = inspect.getsource(RA.review_aids)
    assert src.index("_surface(ws, found") < src.index("_volume(ws, found")
    assert "max(0.0, float(budget_left_s) - (time.monotonic() - started))" in src, (
        "the remaining budget is recomputed between the two, because the first may have spent it")


def test_a_spent_budget_and_the_surface_THE_HALF_THAT_WAS_NEVER_PINNED(tmp_path):
    """The same call, asserted on the artifact the review REQUIRES rather than the optional one.

    The file next door pinned `budget_left_s=0.0` against the VOLUME only, and the volume is
    declared optional as an artifact. `mesh_paths.surface` is declared required=True, and
    `spec.review_requires_the_interior` is True so the region obligation never waives - so a
    spent budget here is the difference between a mesh that can be reviewed and one that comes
    back EVIDENCE_MISSING after the hours it cost. That is the configuration that shipped, and a
    test shaped like this one would have caught it on day one.

    What it asserts now is the behaviour, not a preference: at a budget of zero the surface IS
    refused, and the refusal says which resource ran out and names no other engine's knob. The
    product-side half is `_run_bodyfit_local` taking its budget from `native_time.wall_for` - the
    machine's real wall - instead of from the engine's own estimate of how long a mesh might take.
    """
    ws = _delivered(tmp_path)
    out = RA.review_aids(ws, list(REGIONS), bashrc="/dev/null", budget_left_s=0.0)
    assert out["surface"] is None, "a zero budget somehow built a surface"
    said = out.get("surface_refused") or out.get("surface_why") or ""
    assert said, "the surface was refused with no reason recorded, which reads as a crash"
    assert "budget" in said, said
    assert "CONJUGATE_RUN_TIMEOUT_S" not in said, (
        "a bodyfit report sends its reader to another engine's env knob: " + said)


def test_the_same_delivery_with_the_budget_absent_builds_the_surface_THE_CONTROL(tmp_path):
    """So the test above is about the budget and not about the fixture."""
    ws = _delivered(tmp_path)
    out = RA.review_aids(ws, list(REGIONS), bashrc="", budget_left_s=None)
    assert out["surface"], out.get("surface_refused") or out.get("surface_why")
