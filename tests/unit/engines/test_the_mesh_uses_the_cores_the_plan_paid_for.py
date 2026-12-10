"""The mesh has to use the cores the plan paid for, and leave the delicate tail alone.

Job e98d484a built the plate body-fitted and built it correctly - 69,313,632 cells, a conformal
interface of 7,928,859 faces either side, "Mesh OK." on both regions - in 17,998 s on an
n2-highmem-32, with every one of its 23 stages on ONE of that machine's 32 cores. There was no
mpirun, no decomposePar and no -parallel anywhere in the recorded argv. Corintis require the mesh
in under an hour, two hours absolute.

The line between what runs on many cores and what does not is NOT a matter of caution. Two things
downstream of the snap are measured to break under a decomposed mesh:

  - `runner` reads `constant/polyMesh/cellZones` straight after the zones stage, and under
    parallel that file lives in `processor*/constant/polyMesh/`. The runner's own comment records
    what an empty `report["zones"]` already cost: every delivery published a cell count of None,
    and the review's export guard priced the mesh at 0 cells.
  - `splitMeshRegions -cellZonesOnly` is what CREATES the mapped interface patches, and the
    measured rule for those is that a face and its partner must not land on different ranks.

So these tests pin the boundary, not just the speedup.
"""
from __future__ import annotations

import meshpipeline.engines.bodyfit.native as N
import meshpipeline.engines.bodyfit.runner as R

SERIAL_TAIL = ("zones", "splitMeshRegions")


def _chain(ranks: int) -> list:
    """A chain shaped like the real one, through the engine's own transformation."""
    base = [
        N.Stage("blockMesh", ("blockMesh",)),
        N.Stage("topoSet1", ("topoSet", "-dict", "system/topoSetDict.fine")),
        N.Stage("refine1", ("refineMesh", "-dict", "system/refineMeshDict.fine.x", "-overwrite")),
        N.Stage("surfaceFeatureExtract", ("surfaceFeatureExtract",)),
        N.Stage("snappyHexMesh", ("snappyHexMesh", "-overwrite")),
        N.Stage("zones", ("topoSet", "-dict", "system/topoSetDict.zones")),
        N.Stage("splitMeshRegions", ("splitMeshRegions", "-cellZonesOnly", "-overwrite")),
        N.Stage("checkMesh.fluid", ("checkMesh", "-constant", "-region", "fluid")),
    ]
    return N._parallelise(base, ranks)


def test_one_core_leaves_the_chain_exactly_as_it_was():
    """The serial route has to stay byte-identical, so nothing about it is at risk here."""
    base = _chain(0)
    for ranks in (0, 1):
        assert N._parallelise(list(base), ranks) == base, ranks


def test_the_refinement_and_the_snap_get_the_cores():
    chain = _chain(16)
    by_name = {s.name: s for s in chain}
    for name in ("topoSet1", "refine1", "snappyHexMesh", "redistributePar"):
        assert by_name[name].ranks == 16, f"{name} is still on one core"


def test_the_zones_and_the_split_run_decomposed():
    """RETARGETED ONCE AND CORRECTED AGAIN, both times because an assertion of mine was wrong.

    It first required that the zones stage and the split stay on one core, citing an arm where
    `checkMesh` exited 1 on both regions; re-run from the real decomposed state that arm exits 0,
    Mesh OK on the fluid, cell zones identical (1,095,701 / 1,032,003) and the interface exactly
    419,897 faces on both sides in both arms - the earlier failure was that harness's own partial
    per-region reconstruct. It then required `checkMesh` to run decomposed TOO, which is faster and
    is wrong for the reason the next test is about."""
    chain = _chain(16)
    by_name = {s.name: s for s in chain}
    for name in ("zones", "splitMeshRegions"):
        assert by_name[name].ranks == 16, f"{name} is still on one core"


def test_the_mesh_that_is_delivered_is_the_mesh_that_is_checked():
    """THE ORDER IS THE WHOLE POINT. `checkMesh` run decomposed reads
    `processor*/constant/<r>/polyMesh` and the merge then WRITES `constant/<r>/polyMesh`, so a
    `Mesh OK` taken before the merge describes a mesh a different tool subsequently rebuilt.
    Nothing downstream would catch it: the runner's post-merge test is five FILE NAMES, its serial
    re-check only fires when the chain left no log, and the two measurements that do run read the
    interface patch and the fin band - not cell volumes or face pyramids anywhere else. A merge
    that stitched one rank boundary wrongly would be published `checkmesh_ok`."""
    chain = _chain(16)
    names = [s.name for s in chain]
    merges = [i for i, n in enumerate(names) if n.startswith(N.RECONSTRUCT_STAGE)]
    checks = [i for i, n in enumerate(names) if n.startswith("checkMesh")]
    assert merges and checks, names
    assert min(checks) > max(merges), (
        f"a check at {min(checks)} runs before the merge at {max(merges)}: {names}")
    by_name = {s.name: s for s in chain}
    for i in checks:
        assert by_name[names[i]].ranks == 0, (
            f"{names[i]} must read the delivered files, which live on one core")


def test_the_mesh_is_decomposed_once_and_put_back_once_per_region():
    chain = _chain(16)
    names = [s.name for s in chain]
    assert names.count("decomposePar") == 1
    # decompose straight after blockMesh: there is nothing to decompose before it
    assert names[0] == "blockMesh" and names[1] == "decomposePar"
    # rebalance IMMEDIATELY before the snap, because the refinement is local to the fine box
    assert names[names.index("snappyHexMesh") - 1] == "redistributePar"
    # ONE MERGE PER DELIVERED REGION, named by the regions the chain actually checks
    merges = [n for n in names if n.startswith(N.RECONSTRUCT_STAGE)]
    checked = [n.split(".", 1)[1] for n in names if n.startswith("checkMesh.")]
    assert merges == [f"{N.RECONSTRUCT_STAGE}.{r}" for r in checked], (merges, checked)
    assert merges, "a decomposed chain has to be put back together"
    assert all(s.ranks == 0 for s in chain if s.name.startswith(N.RECONSTRUCT_STAGE)), (
        "reconstructParMesh beats the parallel alternative, 60 s against 78 s")


def test_a_tail_it_has_not_measured_is_merged_before_the_tail():
    """Only topoSet, splitMeshRegions and checkMesh have been run in a decomposed tail. A stage
    this has never seen might need the merged mesh, and the old arrangement gives it one."""
    base = [N.Stage("blockMesh", ("blockMesh",)),
            N.Stage("snappyHexMesh", ("snappyHexMesh", "-overwrite")),
            N.Stage("zones", ("topoSet", "-dict", "system/topoSetDict.zones")),
            N.Stage("splitMeshRegions", ("splitMeshRegions", "-cellZonesOnly", "-overwrite")),
            N.Stage("checkMesh.fluid", ("checkMesh", "-constant", "-region", "fluid"))]
    stranger = base[:4] + [N.Stage("transformPoints", ("transformPoints", "-scale", "(1 1 1)"))]
    stranger = stranger + [base[4]]
    out = N._parallelise(stranger, 16)
    names = [s.name for s in out]
    assert names.count(N.RECONSTRUCT_STAGE) == 1, names
    assert names.index(N.RECONSTRUCT_STAGE) < names.index("zones"), (
        "a tail with a stage this has not measured is merged before it")
    by_name = {s.name: s for s in out}
    for n in ("zones", "splitMeshRegions", "transformPoints", "checkMesh.fluid"):
        assert by_name[n].ranks == 0, f"{n} must stay on one core in an unrecognised tail"


def test_each_merge_names_its_own_region():
    """`-region <name>` cannot fall back to anything, which is the point: `-allRegions` reads a
    regionProperties this chain does not write."""
    for st in _chain(16):
        if st.name.startswith(N.RECONSTRUCT_STAGE):
            assert "-region" in st.argv, st.argv
            assert st.argv[st.argv.index("-region") + 1] == st.name.split(".", 1)[1]
            assert "-constant" in st.argv, "the mesh is in constant/, not a time directory"


def test_a_plan_with_layers_takes_the_arrangement_that_is_known_to_work():
    """A layers plan puts `addLayers.<region>` after the split, running snappyHexMesh on ONE SPLIT
    REGION. Nothing has measured that decomposed, so such a chain is merged BEFORE the tail and the
    tail stays on one core - slower, and known to work."""
    layered = [N.Stage("blockMesh", ("blockMesh",)),
               N.Stage("snappyHexMesh", ("snappyHexMesh", "-overwrite")),
               N.Stage("zones", ("topoSet", "-dict", "system/topoSetDict.zones")),
               N.Stage("splitMeshRegions", ("splitMeshRegions", "-cellZonesOnly", "-overwrite")),
               N.Stage("addLayers.fluid", ("snappyHexMesh", "-overwrite", "-region", "fluid")),
               N.Stage("checkMesh.fluid", ("checkMesh", "-constant", "-region", "fluid"))]
    out = N._parallelise(layered, 16)
    names = [s.name for s in out]
    assert names.count(N.RECONSTRUCT_STAGE) == 1, names
    assert names.index(N.RECONSTRUCT_STAGE) < names.index("zones"), (
        "a layers chain is merged before its tail")
    by_name = {s.name: s for s in out}
    for n in ("zones", "splitMeshRegions", "addLayers.fluid", "checkMesh.fluid"):
        assert by_name[n].ranks == 0, f"{n} must stay on one core in a layers chain"


def test_a_parallel_stage_runs_under_mpirun_with_parallel_last():
    st = N.Stage("snappyHexMesh", ("snappyHexMesh", "-overwrite"), ranks=16)
    argv = R._argv_for(st)
    assert argv[:3] == ("mpirun", "-np", "16")
    assert argv[-1] == "-parallel", "OpenFOAM reads its arguments in order"
    assert "--oversubscribe" in argv, "a smaller machine must run slowly, not refuse to start"
    assert "snappyHexMesh" in argv and "-overwrite" in argv


def test_a_serial_stage_is_handed_over_untouched():
    for st in (N.Stage("blockMesh", ("blockMesh",)),
               N.Stage("blockMesh", ("blockMesh",), ranks=1)):
        assert R._argv_for(st) == ("blockMesh",)


def test_the_rank_count_comes_from_configuration_and_not_the_machine():
    """`deterministic: True` is a claim that one input gives one mesh. A rank count read from the
    host would make the delivered mesh a property of whichever VM the run landed on, and
    `job_cpus` is the wrong reader for exactly that reason: it falls back to the affinity mask and
    then to the host's cores. `job_cpu_quota` does not."""
    import inspect
    src = inspect.getsource(N.mesh_ranks)
    assert "job_cpu_quota" in src, "the quota is what the job was configured with"
    assert "job_cpus" not in src and "cpu_count" not in src, (
        "a rank count must not come from the host")
    ranks, why = N.mesh_ranks()
    assert isinstance(ranks, int) and ranks >= 1
    assert isinstance(why, str) and why, "the stamp has to say what set the count"


def test_memory_can_only_lower_the_rank_count():
    """Every rank carries its own copy of the surface and its partition, so memory is the real
    bound: the sibling route learned this when a 16 GiB job was OOM-killed at the same stage an
    8 GiB one was. The plate's plan already wants 131 GiB of a 256 GiB machine."""
    from meshpipeline.engines import determinism as det
    plenty, _ = det.snappy_ranks(32, 256 * (1 << 30))
    squeezed, why = det.snappy_ranks(32, 12 * (1 << 30))
    assert squeezed < plenty, "12 GiB cannot afford the ranks 256 GiB can"
    assert "memory" in why, f"and it has to say so: {why!r}"
    assert det.snappy_ranks(32, 1 << 30)[0] >= 1, "never zero ranks"


def test_a_partial_reconstruction_is_not_delivered():
    """reconstructParMesh interrupted exits 0 with some of the polyMesh missing, and the next
    stage builds the delivered regions out of whatever it finds."""
    assert set(N.REQUIRED_POLYMESH) == {"points", "faces", "owner", "neighbour", "boundary"}
    import inspect
    src = inspect.getsource(R._run_bodyfit_local)
    assert "REQUIRED_POLYMESH" in src, "the runner has to check the reconstruct before trusting it"
    at_check = src.index("REQUIRED_POLYMESH")
    at_rmtree = src.index("rmtree")
    assert at_check < at_rmtree, (
        "the decomposed copy is the only way back, so it must be checked before it is dropped")


def test_the_decomposition_balances_cells_not_space():
    """A coordinate split of the background is wrong before the first halving: the refinement is
    local to the fine box, and `simple; n (8 1 1)` measured `unbalance:1.94` on this chain."""
    from meshpipeline.engines.bodyfit import dicts
    text = dicts.decompose_par(16)
    assert "numberOfSubdomains 16;" in text
    assert "scotch" in text and "simple" not in text
    for bad in (0, 1, -4):
        try:
            dicts.decompose_par(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad} subdomains is not a decomposition")


# ------------------------------------------------- what the parallel split leaves in processor0 --
#: MEASURED IN THE MESH IMAGE, both arms on one geometry. A SERIAL `splitMeshRegions` writes
#: `system/<region>/{fvSchemes,fvSolution}` at the case root. Run DECOMPOSED it writes them into
#: `processor0/system/<region>/` and nowhere else, and `reconstructParMesh -constant -region <r>`
#: does not create them - it exits 0 without ever needing them. Then, with the decomposed copy
#: dropped, the region is unopenable:
#:
#:     checkMesh -constant -region fluid                                 rc=1
#:     foamToVTK -constant -noZero -noFaceZones -allRegions              rc=1
#:         --> FOAM FATAL ERROR: cannot find file "<case>/system/fluid/fvSchemes"
#:
#: and that second one is `review_aids.VOLUME_ARGV` verbatim, so a mesh that passed every gate
#: reaches the reviewer with no interior. The decomposed `checkMesh -parallel` PASSES, each rank
#: reading its own `processor<N>/system/fluid/`, which is why an arm that stops at checkMesh cannot
#: see any of this. The sibling cfmesh_conjugate route hit it first (`conjugate.REGION_DICTS`).


def test_the_region_dictionaries_are_lifted_out_of_processor0(tmp_path):
    ws = tmp_path / "case"
    (ws / "system").mkdir(parents=True)
    for rank in (0, 1):
        for region in ("fluid", "solid"):
            d = ws / f"processor{rank}" / "system" / region
            d.mkdir(parents=True)
            (d / "fvSchemes").write_text(f"rank {rank} {region} schemes")
            (d / "fvSolution").write_text(f"rank {rank} {region} solution")

    out = R._lift_region_dicts(ws)

    for region in ("fluid", "solid"):
        for name in ("fvSchemes", "fvSolution"):
            f = ws / "system" / region / name
            assert f.is_file(), f"system/{region}/{name} was not lifted"
            # from processor0, which is the rank the sibling route copies from too
            assert f.read_text().startswith("rank 0 "), f.read_text()
    assert sorted(out["lifted"]) == ["fluid/fvSchemes", "fluid/fvSolution",
                                     "solid/fvSchemes", "solid/fvSolution"], out


def test_a_dictionary_already_at_the_root_is_never_clobbered(tmp_path):
    """The build writes its own dictionaries there - the port cut's topoSetDict goes to the same
    directory - so the root copy wins, which is what the sibling route's `cp -rn` buys."""
    ws = tmp_path / "case"
    (ws / "system" / "fluid").mkdir(parents=True)
    (ws / "system" / "fluid" / "fvSchemes").write_text("THE BUILD WROTE THIS")
    d = ws / "processor0" / "system" / "fluid"
    d.mkdir(parents=True)
    (d / "fvSchemes").write_text("the split wrote this")
    (d / "fvSolution").write_text("the split wrote this too")

    out = R._lift_region_dicts(ws)

    assert (ws / "system" / "fluid" / "fvSchemes").read_text() == "THE BUILD WROTE THIS"
    assert (ws / "system" / "fluid" / "fvSolution").is_file(), "the new file still arrives"
    assert out["kept"] == ["fluid/fvSchemes"], out
    assert out["lifted"] == ["fluid/fvSolution"], out


def test_a_serial_split_needs_no_lift_and_says_so(tmp_path):
    ws = tmp_path / "case"
    (ws / "system").mkdir(parents=True)
    out = R._lift_region_dicts(ws)
    assert "why" in out and "one core" in out["why"], out


def test_the_lift_happens_after_the_split_and_before_anything_opens_a_region():
    """Order, from the runner's own source: the hook is on the split stage and on rc == 0, so it
    runs before the merges and before the checks, both of which name a region."""
    import inspect
    src = inspect.getsource(R._run_bodyfit_local)
    assert "_lift_region_dicts" in src, "the runner never lifts them"
    assert "N.SPLIT_STAGE" in src, "the lift is not tied to the split stage"
    at = src.index("_lift_region_dicts")
    assert "rc == 0" in src[max(0, at - 220):at], (
        "a failed split must not have its leftovers lifted")
    # and the chain it is emitted into never opens a region before that point
    chain = _chain(16)
    names = [s.name for s in chain]
    split_at = names.index("splitMeshRegions")
    for i, st in enumerate(chain):
        if i < split_at and "-region" in st.argv:
            raise AssertionError(f"{st.name} opens a region before the split: {st.argv}")


def test_the_work_after_the_chain_is_timed_too():
    """45% OF THE WALL CLOCK HAD NO NUMBER AGAINST IT. Job 64c5ef27, the 69,313,632-cell plate:
    `report["seconds"]` summed to 7,626 s over the chain's 25 stages while the engine took
    13,946.9 s. The missing 6,321 s - 1.76 h, more than the snap and the merge together - went to
    `write_coupled_case`, two `write_index` passes over 20.2M boundary faces, and `review_aids`,
    none of them timed. It is also the stretch whose silence made the worker abandon the whole
    mesh 44 minutes before it finished.

    Read off the source, because the behavioural path needs a built 69M-cell mesh."""
    import inspect
    src = inspect.getsource(R._run_bodyfit_local)
    for key, what in (('report["seconds"]["coupled_case"]', "write_coupled_case"),
                      ('report["seconds"][f"boundary_index.{name}"]', "each write_index pass"),
                      ('report["seconds"]["review_aids"]', "review_aids")):
        assert key in src, f"{what} is not timed, so its cost cannot be seen"
    # and each one brackets the call rather than being written from nowhere
    for timed, call in (('report["seconds"]["coupled_case"]', "write_coupled_case(ws"),
                        ('report["seconds"][f"boundary_index.{name}"]', "write_index(polymesh"),
                        ('report["seconds"]["review_aids"]', "review_aids(ws")):
        at_call, at_timed = src.index(call), src.index(timed)
        assert at_call < at_timed, f"{call} is timed before it runs"
        assert "time.monotonic()" in src[max(0, at_call - 400):at_call], (
            f"nothing starts a clock before {call}")

