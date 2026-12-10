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


def test_the_tail_runs_decomposed_too():
    """RETARGETED, and the old assertion was mine and was wrong. This used to require that the
    zones stage and the split stay on one core, on the strength of an arm where `checkMesh` exited
    1 on both regions. Re-run from the real decomposed post-snap state that arm exits 0, Mesh OK on
    the fluid, with the cell zones identical (1,095,701 / 1,032,003) and - the check that decides
    it - an interface of exactly 419,897 faces on both sides in both arms. The earlier failure was
    that harness's own partial per-region reconstruct."""
    chain = _chain(16)
    by_name = {s.name: s for s in chain}
    wide = ["zones", "splitMeshRegions"] + [s.name for s in chain
                                            if s.name.startswith("checkMesh.")]
    assert len(wide) >= 3, f"the chain should have a zones, a split and a checkMesh: {wide}"
    for name in wide:
        assert by_name[name].ranks == 16, f"{name} is still on one core"


def test_the_mesh_is_decomposed_once_and_put_back_once_per_region():
    chain = _chain(16)
    names = [s.name for s in chain]
    assert names.count("decomposePar") == 1
    # decompose straight after blockMesh: there is nothing to decompose before it
    assert names[0] == "blockMesh" and names[1] == "decomposePar"
    # rebalance IMMEDIATELY before the snap, because the refinement is local to the fine box
    assert names[names.index("snappyHexMesh") - 1] == "redistributePar"
    # ONE MERGE PER DELIVERED REGION, and they come LAST
    merges = [n for n in names if n.startswith(N.RECONSTRUCT_STAGE)]
    checked = [n.split(".", 1)[1] for n in names if n.startswith("checkMesh.")]
    assert merges == [f"{N.RECONSTRUCT_STAGE}.{r}" for r in checked], (merges, checked)
    assert merges, "a decomposed chain has to be put back together"
    assert names[-len(merges):] == merges, "the merges are the end of the chain"
    assert all(s.ranks == 0 for s in chain if s.name.startswith(N.RECONSTRUCT_STAGE)), (
        "reconstructParMesh beats the parallel alternative, 60 s against 78 s")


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
