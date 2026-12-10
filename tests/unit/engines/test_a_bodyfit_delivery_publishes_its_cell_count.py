"""The delivered cell count was read out of the wrong text, so every delivery published none.

`native.cell_zones` parses a `cellZones` FILE. Its docstring says so, and it warns that the
`names 2 ( a b )` header is present and correct while both zones are empty, which cost one wrong
read already. The runner handed it the topoSet stage's LOG, so `report["zones"]` came back {} on
every run. Two readers went quiet behind that:

  - `finalize.quality_of` takes each region's cell count from `report["zones"].get(name)`
    (finalize.py:134) and the manifest's top-level `cell_count` is the sum, so a 61,512,000-cell
    delivery published nothing;
  - the review's interior-export guard prices the mesh with the same number, so `cells` was 0 and
    a refused mesh of any size still exported a second copy of every cell.

And it has to be read DURING the stage loop: `splitMeshRegions -overwrite` runs later and takes the
root polyMesh with it, so afterwards there is no file left to read.
"""
from __future__ import annotations

import ast
import inspect

import meshpipeline.engines.bodyfit.finalize as F
import meshpipeline.engines.bodyfit.native as N
import meshpipeline.engines.bodyfit.runner as R

#: A `cellZones` file as the zones stage writes one, trimmed to the parts the reader looks at.
CELLZONES = """FoamFile
{
    version     2.0;
    format      ascii;
    class       regIOobject;
    location    "constant/polyMesh";
    object      cellZones;
}

3
(
fluid
{
    type        cellZone;
    cellLabels  List<label> 6409270
(
0
1
)
;
}

solid
{
    type        cellZone;
    cellLabels  List<label> 48699730
(
2
)
;
}

chip
{
    type        cellZone;
    cellLabels  List<label> 6403000
(
3
)
;
}
)
"""

#: What the topoSet stage prints. The reader was given THIS.
TOPOSET_LOG = """Create time

Reading topoSetDict

Created cellSet fluidCells
    Applying source surfaceToCell
    Adding cells with centre within surface fluid.stl
    cellSet fluidCells now size 6409270
Created cellZoneSet fluid
    Applying source setToCellZone
    cellZoneSet fluid now size 6409270
End
"""


def test_the_reader_reads_a_file_and_finds_nothing_in_a_log():
    """Both halves. The second is why the old wiring could only ever produce {}."""
    assert N.cell_zones(CELLZONES) == {"fluid": 6_409_270, "solid": 48_699_730,
                                       "chip": 6_403_000}
    assert N.cell_zones(TOPOSET_LOG) == {}, (
        "the topoSet log carries the counts in prose, which this reader cannot see, so handing it "
        "the log produced an empty dict on every run")


def test_the_runner_reads_the_file_and_not_a_log():
    """The read now lives in `_zones_here` because the zones stage runs decomposed and the counts
    have to be summed over the ranks. The property is the same one and is checked where it went:
    a FILE, never a stage log."""
    src = inspect.getsource(R._zones_here)
    calls = [n for n in ast.walk(ast.parse(src.lstrip()))
             if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("cell_zones")]
    assert calls, "the runner no longer reads the cell zones at all"
    args = " ".join(ast.unparse(a) for c in calls for a in c.args)
    assert "read_text" in args, f"cell_zones is still fed something other than a file: {args}"
    assert "logs" not in args, f"cell_zones is still fed a stage log: {args}"
    assert "cellZones" in src, "the file name is not named in the reader"
    assert "_zones_here" in inspect.getsource(R._run_bodyfit_local), (
        "the runner has to actually call the reader")


def test_the_ranks_are_summed_because_each_writes_only_its_own_partition():
    """Under mpirun every rank writes a `cellZones` holding ITS OWN cells, so a single-file read
    finds nothing at all - the same empty dict that once made every delivery publish None.
    Verified against the real decomposed state: eight ranks summed give 1,095,701 and 1,032,003,
    the serial arm's numbers to the cell."""
    import re
    src = inspect.getsource(R._zones_here)
    assert "processor*" in src, "it has to look in the processor dirs"
    assert re.search(r"total\[name\]\s*=\s*total\.get\(name,\s*0\)\s*\+", src), (
        "the per-rank counts have to be ADDED, not overwritten")


def test_the_zones_are_read_before_the_split_can_remove_them():
    """`splitMeshRegions -overwrite` takes the root polyMesh with it, so a read after the stage
    loop finds no file. The read has to sit in the loop, keyed on the stage that writes it."""
    tree = ast.parse(inspect.getsource(R._run_bodyfit_local).lstrip())
    guarded = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        if any(isinstance(c, ast.Call) and ast.unparse(c.func).endswith("_zones_here")
               for c in ast.walk(node)):
            guarded.append(ast.unparse(node.test))
    assert guarded, "the read is not guarded by the stage that writes the file"
    assert any("ZONES_STAGE" in g for g in guarded), guarded
    assert R.ZONES_STAGE == "zones", R.ZONES_STAGE


def test_a_populated_zones_publishes_the_delivered_cell_count(tmp_path):
    report = {"zones": N.cell_zones(CELLZONES),
              "regions": {"fluid": {"type": "fluid", "checkmesh_ok": True},
                          "solid": {"type": "solid", "checkmesh_ok": True},
                          "chip": {"type": "solid", "checkmesh_ok": True}},
              "regions_found": ["fluid", "solid", "chip"],
              "regions_expected": ["fluid", "solid", "chip"], "mesh_ok": True}
    q = F.quality_of(tmp_path, report)
    by_name = {r["name"]: r["cells"] for r in q["regions"]}
    assert by_name == {"fluid": 6_409_270, "solid": 48_699_730, "chip": 6_403_000}
    assert q["cells"] == 61_512_000, q.get("cells")


def test_an_empty_zones_publishes_nothing_which_is_what_shipped(tmp_path):
    """The control: with the log-parsed {} every region's count is None and the total is 0, so the
    manifest said a 61.5 M-cell mesh had none."""
    report = {"zones": N.cell_zones(TOPOSET_LOG),
              "regions": {"fluid": {"type": "fluid", "checkmesh_ok": True},
                          "solid": {"type": "solid", "checkmesh_ok": True}},
              "regions_found": ["fluid", "solid"],
              "regions_expected": ["fluid", "solid"], "mesh_ok": True}
    q = F.quality_of(tmp_path, report)
    assert [r["cells"] for r in q["regions"]] == [None, None]
    assert not q["cells"]
