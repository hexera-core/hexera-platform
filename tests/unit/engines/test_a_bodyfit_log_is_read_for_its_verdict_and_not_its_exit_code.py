# Responsibility: A body-fitted stage is judged on the one line in its log that is a verdict, never on an exit code or the absence of an error.
# Owns: engines/bodyfit/native.py's verdict readers, and the dict values in dicts.py that are silent when wrong.
# Boundaries: text in, verdict out. No OpenFOAM runs here; the chain itself is exercised by the probe in devtools.
"""Three of the four failures measured on this part exited 0 and printed no error.

  - A 30.96 um plan ended "Finished meshing with 25 illegal faces" at exit code 0, and the string
    "Detected 0 illegal faces" appears EARLIER IN THAT SAME LOG, at line 780 of 3136. A gate
    asserting on that string passes the known-bad run, which is the failure mode the gate exists
    to prevent.

  - A pre-split layer pass reported "Layers added in = 0.61 s" and "Finished meshing without any
    errors" while the cell count went 281,216 -> 281,216. Zero cells added, exit 0.

  - The `cellZones` file's `names 2 ( coolant metal )` header is present and correct while BOTH
    zones are empty. Only the per-zone `cellLabels List<label> N` counts say anything, and reading
    the header cost one wrong read.

So these tests feed the readers the shapes those real logs had, and hold them answering honestly.
They also pin the three dict values that are silent when wrong, because each one was found by a
run that looked like it had worked.
"""
from __future__ import annotations

from meshpipeline.engines.bodyfit import dicts, native
from meshpipeline.engines.bodyfit.plan import Box, plan_for_passages

MM = 1e-3
UM = 1e-6
PLATE = Box("plate", (0.0, 20.1102 * MM, 0.0), (177.5 * MM, 61.9462 * MM, 101.0 * MM))
FIN = Box("fin_field", (0.0, 21.610162 * MM, 0.0), (57.71 * MM, 23.11 * MM, 50.01 * MM))


def _plan(**kw):
    return plan_for_passages(PLATE, FIN, 100.63 * UM, 1.4998 * MM, **kw)


# ------------------------------------------------------------------ the verdict readers ----
#: The shape of the real level-1 log: a clean-looking line early, the real verdict at the end.
LOG_25_ILLEGAL = """
Checking initial mesh ...
Detected 0 illegal faces (concave, zero area or negative cell pyramid volume)
...3000 lines of refinement and snapping...
Snapped mesh : cells:35152  faces:110000  points:40000
Finished meshing with 25 illegal faces (concave, zero area or negative cell pyramid volume)
Finished meshing in = 7.44 s.
"""

LOG_CLEAN = """
Detected 0 illegal faces (concave, zero area or negative cell pyramid volume)
Snapped mesh : cells:11648  faces:37344  points:14175
Finished meshing without any errors
Finished meshing in = 2.16 s.
"""

#: The real zero-layer log: an encouraging timing line, no error, and the counts unchanged.
LOG_ZERO_LAYERS = """
Snapped mesh : cells:281216  faces:900000  points:320000
Layers added in = 0.61 s
Layer mesh : cells:281216  faces:900000  points:320000
Finished meshing without any errors
"""

LOG_REAL_LAYERS = """
Snapped mesh : cells:281216  faces:900000  points:320000
Layer mesh : cells:338402  faces:1050000  points:390000
Finished meshing without any errors
"""


def test_the_early_clean_line_does_not_pass_the_run_that_ended_badly():
    """The one that matters most: "Detected 0 illegal faces" is in the bad log too."""
    assert "Detected 0 illegal faces" in LOG_25_ILLEGAL
    v = native.snappy_verdict(LOG_25_ILLEGAL)
    assert v["finished"] is True
    assert v["illegal"] == 25, "the FINAL line carries the verdict and the count"


def test_a_clean_run_reads_clean():
    v = native.snappy_verdict(LOG_CLEAN)
    assert v["illegal"] == 0
    assert v["snapped_cells"] == 11648


def test_a_log_with_no_final_line_is_not_a_clean_verdict():
    """A stage that died has no verdict. Reporting that as zero illegal faces is how a dead stage
    becomes a passing one."""
    v = native.snappy_verdict("Create mesh for time = 0\n--> FOAM FATAL ERROR\n")
    assert v["finished"] is False
    assert v["illegal"] is None
    assert "not a clean one" in v["why"]


def test_a_layer_pass_that_added_nothing_is_refused_although_it_exited_cleanly():
    ok, why = native.layers_were_added(LOG_ZERO_LAYERS)
    assert ok is False
    assert "added 0 cells" in why and "281,216 -> 281,216" in why
    assert "exits 0 and prints no error" in why


def test_a_layer_pass_that_added_cells_passes():
    ok, why = native.layers_were_added(LOG_REAL_LAYERS)
    assert ok is True and why == ""


def test_a_cellzones_header_is_not_a_zone_count():
    """The header is correct while both zones are empty. Only the cellLabels counts answer."""
    text = """
names 2 ( coolant metal )
coolant
{
    type            cellZone;
    cellLabels      List<label> 0
()
;
}
metal
{
    type            cellZone;
    cellLabels      List<label> 0
()
;
}
"""
    assert native.cell_zones(text) == {"coolant": 0, "metal": 0}


def test_a_real_two_zone_split_reads_its_counts():
    text = ("coolant\n{\n type cellZone;\n cellLabels List<label> 5824\n()\n;\n}\n"
            "metal\n{\n type cellZone;\n cellLabels List<label> 5824\n()\n;\n}\n")
    assert native.cell_zones(text) == {"coolant": 5824, "metal": 5824}


def test_a_split_that_found_one_region_says_so():
    v = native.split_verdict("Using current cellZones ...\nOnly one region. Doing nothing.\n")
    assert v["regions"] == 1 and "were not formed" in v["why"]
    v2 = native.split_verdict("Number of regions:2\nSizes of interfaces between regions:\n")
    assert v2["regions"] == 2 and v2["why"] == ""


# ---------------------------------------------------------------------- the silent dicts ---
def test_write_precision_is_raised_because_snappy_refuses_to_start_without_it():
    """At the default 6 digits snappy refuses to start on this geometry, offering binary
    writeFormat as the fix - which would make the polyMesh unreadable to the viewer."""
    cd = dicts.case_skeleton()["controlDict"]
    assert "writePrecision 12" in cd
    assert "writeFormat ascii" in cd, "binary breaks the boundary index and the viewer"


def test_min_vol_comes_from_the_cell_and_not_from_the_shipped_absolute():
    """The shipped meshQualityDict has an absolute 1e-13 m3. A 7.74 um cube's pyramids are 7.7e-17,
    so every face of a perfect mesh reads illegal and layers go to 0% at exit code 0."""
    p = _plan()
    mv = dicts.min_vol_for(p)
    assert mv < 1e-13 / 1000, f"{mv:.3g} is not far enough below the shipped 1e-13"
    assert f"minVol {mv:.3g}" in dicts.snappy(p, surface="coolant.stl", zone="fluid",
                                              inside_solid=(0.0, 0.0, 0.0))


def test_min_tet_quality_is_left_alone_on_purpose():
    """It is volume over length cubed: dimensionless and scale-invariant, so it was never the
    blocker, and clearing it only disables inverted-cell detection."""
    d = dicts.snappy(_plan(), surface="coolant.stl", zone="fluid", inside_solid=(0, 0, 0))
    assert "minTetQuality 1e-15" in d


def test_the_block_is_not_inside_out():
    """Going 0 -> 1 -> 2 -> 3 the right-hand normal must point toward 4567, or blockMesh refuses
    the block after printing six negative-pyramid-volume warnings that read like a geometry
    problem."""
    import numpy as np
    text = dicts.block_mesh(_plan())
    nums = [[float(v) for v in line.strip("() \n").split()]
            for line in text.splitlines() if line.strip().startswith("(") and
            len(line.strip().strip("()").split()) == 3]
    v = np.asarray(nums[:8])
    n = np.cross(v[1] - v[0], v[2] - v[1])
    toward = v[4] - v[0]
    assert float(n @ toward) > 0, "the first face's right-hand normal points away from 4567"


def test_only_one_surface_carries_a_cellzone():
    """Two nested surfaces each with `cellZoneInside inside` make every inner cell a member of
    both, the later entry wins, and OpenFOAM floods `already marked as being in zone ...` once per
    cell. The second material is the complement."""
    d = dicts.snappy(_plan(), surface="coolant.stl", zone="fluid", inside_solid=(0, 0, 0))
    assert d.count("cellZoneInside inside") == 1
    assert d.count("cellZone ") == 1


def test_the_complement_uses_zonetocell_because_snappy_wrote_a_zone_not_a_set():
    """`cellToCell` looks for a cell SET of that name and dies with
    `cannot find file ".../polyMesh/sets/coolant"`."""
    t = dicts.complement_zone("fluid", "solid")
    assert "source zoneToCell" in t and "cellToCell" not in t
    assert "action invert" in t
    assert "type cellZoneSet" in t, "splitMeshRegions -cellZonesOnly refuses an unzoned cell"


def test_the_refinement_names_one_direction_only():
    """snappy's own refinement halves all three axes; this one is the reason the route is
    affordable."""
    for axis, want in ((0, "(1 0 0)"), (1, "(0 1 0)"), (2, "(0 0 1)")):
        t = dicts.refine_one_axis(axis, cell_set="fine")
        assert "directions ( tan1 );" in t
        assert f"tan1 {want}" in t
        assert "useHexTopology  true" in t


# ------------------------------------------------------------------------- the sequence ---
def test_the_chain_refines_one_axis_at_a_time_and_rebuilds_its_cellset_each_time():
    """refineMesh renumbers the cells it splits, so a cellSet reused across two refinements
    refines the wrong cells and nothing says so."""
    p = _plan()
    st = native.stages(p, surface="coolant.stl", fluid_zone="fluid", solid_zone="solid",
                       inside_solid=(0.0, 0.0, 0.0))
    names = [s.name for s in st]
    assert names[0] == "blockMesh"
    # ONE checkMesh PER DELIVERED REGION. `-allRegions` reads constant/regionProperties, which
    # this chain never writes, so it warned once and checked the PRE-SPLIT root mesh - every
    # `Mesh OK` the chain has reported was a check of the wrong mesh.
    assert names[-2:] == ["checkMesh.fluid", "checkMesh.solid"]
    assert not any("-allRegions" in s.argv for s in st), (
        "-allRegions silently falls back to the default region, which after "
        "splitMeshRegions -overwrite is the unsplit mesh still on disk")
    assert names[-3] == "splitMeshRegions"
    refines = [s for s in st if s.name.startswith("refine")]
    assert len(refines) == sum(a.halvings for a in p.axes), (
        "one refineMesh per halving, per axis")
    topo = [s for s in st if s.name.startswith("topoSet")]
    assert len(topo) == len(refines), "the cellSet is rebuilt before every refinement"
    for s in refines:
        assert "directions ( tan1 );" in s.dict_text


def test_the_split_asks_for_cellzonesonly():
    """-cellZones also splits on connectivity and then abandons the zone names: measured 11 regions
    called domain0..domain10 where -cellZonesOnly gave exactly the two that were asked for."""
    st = native.stages(_plan(), surface="coolant.stl", fluid_zone="fluid", solid_zone="solid",
                       inside_solid=(0, 0, 0))
    split = next(s for s in st if s.name == "splitMeshRegions")
    assert "-cellZonesOnly" in split.argv
    assert "-cellZones" not in [a for a in split.argv if a != "-cellZonesOnly"]


def test_the_hardest_axis_is_refined_first():
    p = _plan()
    st = native.stages(p, surface="coolant.stl", fluid_zone="fluid", solid_zone="solid",
                       inside_solid=(0, 0, 0))
    first = next(s for s in st if s.name.startswith("refine"))
    hardest = max(p.axes, key=lambda a: a.halvings)
    assert hardest.name in first.dict_name
