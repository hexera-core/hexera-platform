# Responsibility: Verify the pre-split root block is taken off the disk once both regions are
# merged, and is KEPT whenever the delivered roster cannot account for them.
# Boundaries: the drop and its guard. Nothing here meshes, archives or uploads.
#
# WHAT THIS IS FOR, measured on the delivered 69,313,632-cell body-fitted run (the bundle under
# /home/rehaan/harvest, listed member by member with tar -tzvf):
#
#     43,718,737,739 B   the whole return (result.json returned_bytes.raw)
#     17,405,232,956 B   constant/polyMesh  -  39.81% of it
#      8,162,107,471 B   constant/polyMesh/faces, which IS returned_bytes.largest
#
# That one file is the measured FLOOR of the 86.2 s return scope - return_scope's own docstring
# says "The floor is one file" - and the whole block is 44.0% of the customer bundle's members.
# `splitMeshRegions -overwrite` leaves it behind as blockMesh's unsnapped background box, carrying
# every patch with the two regions' face counts ADDED TOGETHER. The deliverable's two-star
# `must_contain` refuses to be SATISFIED by it and that is all it ever did: every byte was still
# archived on the mesher, uploaded, downloaded, inflated at home, and compressed into the bundle.
#
# THE RISK THIS GUARDS is not the saving, it is a delivery. `delivered_regions` falls back to the
# root when no named region exists, so on a run whose split did not land the root is the only mesh
# on the disk. The guard asks that roster - the one the delivery itself asks - and keeps the block
# whenever it cannot see two named regions.

import json

import pytest

from meshpipeline.engines.bodyfit.runner import ROOT_BLOCK, drop_root_block
from meshpipeline.render.detail_window import delivered_regions

#: enough of a polyMesh for `delivered_regions` to count a region: it reads `boundary`.
MESH_FILES = ("boundary", "faces", "owner", "neighbour", "points")


def _polymesh(d, size: int = 64):
    d.mkdir(parents=True, exist_ok=True)
    for f in MESH_FILES:
        (d / f).write_bytes(b"x" * size)
    return d


def _split_workspace(tmp_path, *, regions=("fluid", "solid"), root=True):
    """A workspace as `splitMeshRegions -overwrite` leaves one: the named regions beside the
    pre-split block it does not remove."""
    ws = tmp_path / "ws"
    if root:
        _polymesh(ws / "constant" / "polyMesh", size=4096)   # the big one, as on the real run
    for r in regions:
        _polymesh(ws / "constant" / r / "polyMesh")
    (ws / "constant" / "regionProperties").write_text("regions (fluid solid);")
    return ws


def test_the_root_block_goes_once_both_regions_are_merged(tmp_path):
    """THE 39.81%. The block is gone, the delivered regions are untouched, and what was freed is
    on the record rather than only in a log line."""
    ws = _split_workspace(tmp_path)
    report: dict = {}

    assert (ws / "constant" / "polyMesh").is_dir()
    freed = drop_root_block(ws, report)

    assert not (ws / "constant" / "polyMesh").exists(), "the pre-split block still travels"
    assert freed == 5 * 4096
    assert report["dropped"][ROOT_BLOCK] == 5 * 4096
    # the delivery still has everything it is made of
    assert sorted(n for n, _ in delivered_regions(ws)) == ["fluid", "solid"]
    for r in ("fluid", "solid"):
        for f in MESH_FILES:
            assert (ws / "constant" / r / "polyMesh" / f).is_file()
    assert (ws / "constant" / "regionProperties").is_file()    # the deliverable's marker


@pytest.mark.parametrize("regions", [(), ("fluid",)])
def test_a_root_block_that_is_the_only_mesh_on_the_disk_is_kept(tmp_path, regions):
    """THE GUARD, AND THE WHOLE REASON IT IS THE ROSTER AND NOT THE STAGE NAME. With fewer than two
    named regions `delivered_regions` falls back to the root, so the root IS the delivered mesh.
    Dropping it there would turn a saving into a lost run - a 69M-cell one, five hours in."""
    ws = _split_workspace(tmp_path, regions=regions)
    report: dict = {}

    assert drop_root_block(ws, report) == 0
    assert (ws / "constant" / "polyMesh" / "boundary").is_file(), "a run's only mesh was deleted"
    assert "dropped" not in report


def test_a_workspace_with_no_root_block_is_not_an_error(tmp_path):
    """A second pass, or a route that never left one: nothing to do, nothing recorded, no raise.
    The caller does not check the return value, so this must never be the thing that fails a run."""
    ws = _split_workspace(tmp_path, root=False)
    report: dict = {}
    assert drop_root_block(ws, report) == 0
    assert report == {}


def test_the_record_survives_the_json_the_report_is_written_as(tmp_path):
    """`report` is written out as JSON, so a key with a slash in it has to come back as it went
    in - the figure is the only evidence of what the saving actually was on a given run."""
    ws = _split_workspace(tmp_path)
    report: dict = {"seconds": {}}
    drop_root_block(ws, report)
    assert json.loads(json.dumps(report))["dropped"][ROOT_BLOCK] == 5 * 4096
