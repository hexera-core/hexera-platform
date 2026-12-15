# Responsibility: Make one input give one mesh: pin what a native mesher may vary by (threads, ranks, hash order) and stamp every run with what it ran under.
# Owns: the determinism settings, the native environment they pin, the record of every time a wall clock changed a decision, and the reproducibility stamp written beside the mesh.
# Boundaries: mesh side and worker side alike; it records and pins, it never judges a mesh. Engines read their pinned values from here instead of from the host.
# Collaborates with: engines/dispatch.run_engine_local (opens a run, pins, stamps), engines/snappy/native (ranks), engines/gmsh/driver (seed), the time-limited call sites (note_time_limit).
"""REPEATABILITY: SAME CLEAN FILE IN, SAME RESULT OUT.

A mesher's result may depend on more than its input and its plan:

  * threads - cfMesh (OpenMP) and gmsh insert and smooth points in the order threads finish;
    a cfMesh volute gave max non-orthogonality 82.4 / 84.3 / 85.6 on three identical runs;
  * MPI ranks - snappyHexMesh in parallel cuts the domain by the rank count, and the rank count
    came from the machine (its CPU quota and memory), so a 20 GB lab slot ran 6 ranks and a 32 GB
    one 8;
  * hash order - Python's string hash is salted per process, so anything iterating a set of
    names can write patches or regions in another order on the next run;
  * the wall clock - a pass skipped "because too little time is left" depends on how loaded the
    machine was during the passes before it.

This module fixes the first three by default (MESH_DETERMINISTIC) and records the fourth: every
time a time limit changed what a run did, `note_time_limit` says so, and the stamp carries it, so a
result that differs between two runs can be told apart from one that hit a clock.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import platform
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from meshpipeline.settings.env import ConfigurationError, bool_env, optional_env

logger = logging.getLogger(__name__)

#: Pin threads, ranks and hash order (default). Off = the host decides, as before.
MESH_DETERMINISTIC: bool = bool_env("MESH_DETERMINISTIC", "true")

#: Threads every native tool runs with (OpenMP, BLAS, VTK). The Cloud Run mesh job's size (8 vCPU),
#: so a pinned run is no slower than an unpinned one there; never the host's core count.
MESH_THREADS: int = int(optional_env("MESH_THREADS", "8") or "8")
if MESH_THREADS < 1:
    raise ConfigurationError(f"MESH_THREADS must be at least 1, got {MESH_THREADS}")

#: cfMesh's OpenMP threads. Blank = MESH_THREADS. "1" = strictly serial: the only setting under
#: which cfMesh is bit-for-bit repeatable (its smoothers update points in place, in the order
#: threads reach them), at several times the run time - a measured choice, not a default.
MESH_CFMESH_THREADS: str = optional_env("MESH_CFMESH_THREADS", "")

#: snappyHexMesh's MPI ranks. Blank = the job's CPU quota (at most SNAPPY_HARD_MAX_RANKS), or
#: MESH_THREADS when the container has no quota - never the host's core count. Memory may still
#: lower it (3 GiB a rank), and the stamp then says so. A PINNED VALUE IS NOT CAPPED (_int_or_none
#: bounds it below at 1 and not above), which is what makes the experiment named under
#: SNAPPY_HARD_MAX_RANKS a question of what to set rather than what to edit.
#:
#: ON THIS BRANCH IT HAS ONLY BEEN REACHABLE SINCE THE COMMIT NAMED UNDER SNAPPY_HARD_MAX_RANKS.
#: This is a module-level read of the CONTAINER's environment, and this branch's GCE VM route put
#: nothing there, so a plate's pin could not be set from outside. On `origin/main` it has been
#: reachable since df21f8c15 (2026-11-05); this branch forked on 2026-10-26 and never picked that
#: carrier up. `contracts/mesh_execution.submitting_snappy_ranks` reads it on the submitting side
#: and `adapters/mesh_execution/gce_vm` carries it as the `mesh-snappy-ranks` instance-metadata
#: key, which is main's name for the same attribute.
MESH_SNAPPY_RANKS: str = optional_env("MESH_SNAPPY_RANKS", "")

#: THE RANK CEILING IS AN UNMEASURED GUESS. Written down because an unexplained multiplier is one
#: nobody can safely change, the same reason gce_vm.DISK_PER_WORKSPACE_GIB carries its own table.
#: It entered as `min(os.cpu_count() or 1, 12)` in 4f98e6955, the initial import, with no comment,
#: no test and nothing in the commit message about 12. Traced 2026-12-10 with `git log -S hard_max
#: --all`: there is no measurement of snappyHexMesh at 11, 12 or 13 ranks anywhere in this repo.
#: 12 is not a result. It is only what every delivered mesh happens to have been built on.
#:
#: IT IS NOW THE ONLY THING CAPPING RANKS on the one route that reaches it. 0a9bfcd60 gives the
#: mesh container the plan's own `--cpus`, so on an n2-highmem-32 the quota arm of `snappy_ranks`
#: computes min(32, 12) and 20 of the 32 cores paid for sit idle. Before that fix the count fell
#: through to MESH_THREADS and a real run was stamped `MESH_THREADS (8): no CPU quota`, 8 ranks on
#: 32 cores through a five-hour mesh (adapters/mesh_execution/gce_vm.instance_body, where it says
#: so at the line that fixes it).
#:
#: AND IT IS THE ONLY MEMORY BOUND THERE TOO, which is the reason not to raise it blind: that
#: route's `docker run` passes --cpus and NO --memory (gce_vm.STARTUP_SCRIPT), so memory.max reads
#: "max", `job_memory_bytes` returns 0, and the 3 GiB-a-rank guard below never fires. The plan
#: prices no rank count either: bodyfit/plan.PEAK_BYTES_PER_CELL was measured on three windows of
#: 10,752 to 46,592 cells, three orders of magnitude under the plate, and that comment already
#: calls its own marginal slope an extrapolation across those three orders.
#:
#: DO NOT "FIX" THAT BY ADDING --memory, which is the obvious reading of the paragraph above and
#: the wrong one. RULE RUN-4 is that the VM IS the job (gce_vm.RULE): one container, one mesh, a
#: box that deletes itself afterwards. So the host's figure already IS this job's figure, the
#: watchdog that matters reads it (`safe_exec._wait_watched` polling `liveness.memory_in_use`),
#: and a --memory limit would only add a second ceiling for Docker to kill a finished mesh
#: against. What is missing is not a cgroup limit, it is a MEASUREMENT of what a rank costs on a
#: mesh this size.
#:
#: NO ADJACENT MEASUREMENT PRICES A RANK COUNT EITHER, and the two that look like they do are
#: CONFOUNDED. snappyHexMesh addLayers took a hand-run 82,529,515-cell cfMesh fluid region to
#: 143,236,900 cells in 4,714 s on 16 ranks against 52,021 s serial, which
#: docs/semiconductor/MESH_TIME_TO_ONE_HOUR.md reads as "11.0x on 16 ranks is 69% parallel
#: efficiency". IT IS NOT A RANK MEASUREMENT: docs/semiconductor/RESEARCH_BOUNDARY_LAYERS.md says
#: the same 11.0x came "from cutting `nLayerIter` 50 to 10 and `nRelaxedIter` 20 to 3", and its
#: table shows the serial run taking 34 passes against the parallel run's 10, so the two runs
#: differ in the dictionary as well as in the ranks. The illegal-face column (4,022 serial against
#: 23,833) is confounded the same way, nRelaxedIter 20 to 3 being the obvious other cause. Nor was
#: 16 ever chosen: devtools/semiconductor/fix1.sh sets `RANKS=$NP` off the archive's own
#: decomposition because "-np must equal the processor count or FOAM aborts". The second one,
#: CONJUGATE_LAYERS' "2,624 s on eight ranks against 10,038 s once the mesh is whole"
#: (settings/inventory.py), compares a decomposed mesh with a reconstructed one, not 8 ranks with
#: 1. MESH_TIME_TO_ONE_HOUR also refuses to extrapolate past 16: "Projected only, and layer
#: addition rebalances twice, so I would not promise better than 1.5x from a 3x rank increase."
#:
#: WHAT IS MEASURED IS THAT THE COUNT CHANGES THE MESH, which is the real reason not to move this
#: line casually: the coupon under CONJUGATE_RANKS below meshes 29,812/29,262 cells serial against
#: 29,813/29,261 parallel, because topoSet classifies a cell on a processor boundary differently.
#: Raising this therefore re-meshes every part that was delivered at 12.
#:
#: AND IT CHANGES THE MERGED POINT FILE, which is a second measured instance of the same thing and
#: is bounded - say both halves or do not say it. `reconstructParMesh` adds bit-identical duplicate
#: points to a merged region, deterministically per rank count: arm A of the body-fitted sweep
#: reads 0 duplicate pairs at 1 rank, 9 at 8, 7 at 12, 12 at 16, 22 at 24 and 18 at 32, with
#: `nCells`, `nFaces`, `nInternalFaces` and the patch list invariant throughout, and `-mergeTol`
#: over five orders of magnitude refuted as the cause. THE DELIVERED PLATE DOES NOT HAVE THEM: its
#: run was stamped 8 ranks and its two merged point files carry ZERO duplicate coordinate strings
#: in 81,709,812 points. So the rank count alone does not predict it and no delivered artifact is
#: affected; the experiment below should record the duplicate-pair count per run alongside the
#: other columns rather than treat it as a known defect. docs/semiconductor/BODYFIT_STATE.md
#: carries both tables.
#:
#: THE EXPERIMENT THAT WOULD SETTLE IT: one body-fitted plate case, unchanged but for
#: MESH_SNAPPY_RANKS at 8, 12, 16, 24 and 32, on one n2-highmem-32. Record per run the snap and
#: layer wall clock, the container's own /sys/fs/cgroup/memory.peak (the whole container, so it
#: covers every rank), and checkMesh's illegal-face count and layer coverage. Then raise this to
#: the largest count whose wall clock still improves, whose peak leaves headroom on 256 GiB and
#: whose quality does not move, and put that table here. Until it exists the number stays at 12,
#: because 12 is what the delivered meshes were built on and not because 12 is right.
#:
#: "RUNNABLE TODAY WITH NO CODE CHANGE BECAUSE A PINNED MESH_SNAPPY_RANKS IS NOT CAPPED" WAS TRUE
#: OF MAIN AND FALSE OF THIS BRANCH, and an earlier version of this comment claimed the opposite -
#: that no dispatch route anywhere had ever carried the variable. It had. `origin/main` carries
#: MESH_SNAPPY_RANKS on BOTH routes: `gce_vm` since df21f8c15 (2026-11-05, PR #409), which wrote
#: the `mesh-snappy-ranks` metadata key and the matching `-e`, repacked into main's `mesh-run`
#: attribute by 28a8f34c1 (2026-11-19, PR #487), and `cloud_run_client._trigger_job` as a named
#: container override through its own `_snappy_ranks_pin()`. What was true is narrower and purely
#: local: THIS BRANCH forked on 2026-10-26, before either commit, so it never had the carrier, and
#: a plate dispatched from this branch could only ever be stamped `the job's CPU quota (32), at
#: most 12` - which is what the 2026-12-14 plate run 743e489f was stamped, `{'ranks': 12, 'why':
#: "the job's CPU quota (32), at most 12"}` in its bodyfit_report.json.
#:
#: WHAT CARRIES THE PIN ON THIS BRANCH, added in fbaf047c9: the submitting side reads
#: MESH_SNAPPY_RANKS through `contracts/mesh_execution.submitting_snappy_ranks` and
#: `gce_vm.instance_body` writes it onto the instance as the `mesh-snappy-ranks` metadata key -
#: main's name for it - ONLY when one is pinned, the startup script reads that attribute back and
#: passes it to the container as MESH_SNAPPY_RANKS, and this module's read above is the other end
#: of it. Main writes that key unconditionally, empty string and all, and has done since
#: 2026-11-05; the conditional write here only keeps an unpinned body byte-identical to what this
#: branch submitted before, and the merge resolves to one key either way
#: (tests/unit/platform/test_a_pinned_snappy_rank_count_reaches_the_vm, and the whole-body
#: comparison in tests/unit/engines/test_the_machine_outlives_the_whole_chain). The experiment is
#: a matter of putting MESH_SNAPPY_RANKS in the DISPATCHING WORKER's environment - docker-compose
#: .yml forwards it into the worker service beside the layer angle - and sending one plate run per
#: value: the submitting read happens per dispatch rather than at import, so one worker process
#: serves successive values once it has been started with the value set. Giving a containerised
#: worker a new environment is that worker's restart, which is not free while a job is in flight.
#: Nothing here needs editing until the table exists.
#:
#: THE CLOUD RUN ROUTE DOES NOT CARRY IT ON THIS BRANCH (adapters/mesh_execution/cloud_run_client
#: ._trigger_job passes five named overrides plus the return budget) although main's does, so this
#: branch's two routes differ - as they already did for the layer angle, which that route does not
#: carry here either. That job is 8 vCPU, so its quota arm gives 8 whatever this says, and no
#: plate-sized mesh goes down it, which is why the gap was not worth closing twice before a merge
#: that closes it anyway.
#:
#: NOR DOES EITHER ROUTE CARRY MESH_THREADS OR MESH_CFMESH_THREADS, which is the same gap one
#: step further on and is NOT fixed here: no metadata key, no `-e`, no Dockerfile or deploy/ line,
#: so every mesh this product has built ran on this module's defaults - MESH_THREADS 8 and
#: MESH_CFMESH_THREADS blank, which `threads_for` resolves to the same 8 - on boxes of up to 64
#: cores. Those are a cfMesh question rather than a snappy one and want their own measurement.
SNAPPY_HARD_MAX_RANKS: int = 12

#: THE CONJUGATE MESHER'S MPI RANKS, and the one reason it has them is not speed.
#:
#: cfMesh's octree addresses its boxes with 32-bit labels and the list that overflows is PER
#: PROCESS (budget.octree_ceiling_cells), so ranks are the only thing that lifts the ceiling:
#: 178,956,970 cells on one process, twice that on two. The first real customer cold plate needs
#: about 260 million and is refused on that ceiling alone - the engine already says so in its own
#: refusal, "would build on 2 ranks".
#:
#: SPEED IS NOT THE REASON AND MUST NOT BE READ AS ONE. cfMesh saturates about four cores at 2.5x
#: and MPI buys little beyond that; the smoother runs on one thread whatever this says. Two ranks
#: is not half the time, it is a mesh that can exist at all.
#:
#: PINNED, NOT MEASURED FROM THE MACHINE, for two reasons. The sizing happens 148 lines before
#: mesh_machine.choose, so the machine is not known yet; and MACHINES is not monotonic in cores
#: (8, 16, 32, 64, then 40), so walking it for a core count inherits a trap. Every route in the
#: fleet has at least 8 cores - the Cloud Run mesh job is 8 vCPU and every VM is 8 or more - so
#: any count up to 8 is satisfiable wherever the run lands, without knowing where that is.
#:
#: 8 BY DEFAULT, AND NOTHING ALREADY MEASURED MOVES ANYWAY. This is a CEILING on what the planner
#: may offer, not a count any run gets: conjugate.ranks_for returns 1 for every mesh that fits one
#: process's octree, whatever this says. So the only parts this number reaches are the ones that
#: cannot be built on one process at all.
#:
#: IT WAS 1, and the reason given was that parallel changes the mesh: on the coupon, serial
#: 29,812/29,262 cells against parallel 29,813/29,261 - one cell moves between the regions, because
#: topoSet classifies a cell on a processor boundary differently. That is true and it is exactly
#: why ranks_for keeps small parts serial. It is not a reason to default this to 1: the coupon is
#: held serial by ranks_for, not by this, and a default of 1 therefore protected nothing it was
#: claimed to protect while turning every large part into a refusal.
#:
#: WHAT IT COST, 2026-11-13. The first customer cold plate plans at 270,984,151 cells, which is
#: 1.51x one process's ceiling. With this at 1 the planner cannot reach any plan for it at all and
#: says so - "a configuration that fits the cell limit was refused on the octree ceiling alone and
#: would build on 2 ranks" - which is a refusal that names its own remedy and then does not take
#: it. The remedy needs no operator: ranks_for already computes the 2.
#:
#: 8 is CONJUGATE_RANKS_MAX, the smallest core count any route in the fleet has, so the ceiling is
#: satisfiable wherever the run lands.
CONJUGATE_RANKS: str = optional_env("CONJUGATE_RANKS", "8")

#: The most ranks this may be set to, because it is the smallest core count any route has.
CONJUGATE_RANKS_MAX = 8

#: THE THIN CELL THIS DEPLOYMENT FORCES, in metres, or empty for "let the planner choose".
#:
#: IT IS NOT A SIZING RULE AND MUST NOT BECOME ONE BY HABIT. `cfmesh_conjugate/budget` owns how
#: fine a run is and this overrides its answer outright, so a deployment that leaves this set is a
#: deployment meshing every two-scale part at one cell size whatever the part is. It exists so a
#: cell size the ladder cannot reach can be MEASURED on a real part before anyone argues it should
#: be the rule - `engines/staircase_error` is the standing warning against the other order, since
#: on its corpus seven cells across came out fourteen times worse than six on one part and the
#: error grew under refinement on another.
#:
#: WHAT IT WAS ADDED FOR, 2026-11-14. The reachable thin cells are `broad_width / (n * 2**extra)`,
#: so nothing about the thin passages chooses one - and on the first customer cold plate not one
#: of the twelve reachable values divides the 201.2785 um pitch of its channel array. The built
#: 22.0035 um cell puts 9.1476 cells on a pitch. A pitch that is not a whole number of cells is a
#: pitch whose channels do not all snap the same way.
#:
#: A MALFORMED VALUE REFUSES THE CONTAINER rather than being ignored. A knob that is silently
#: dropped makes a run report a cell size nobody chose, which is the shape of the three defects
#: this branch spent 2026-11-13 and 14 removing.
CONJUGATE_FINE_CELL_M: str = optional_env("CONJUGATE_FINE_CELL_M", "")


def _pinned_cell(raw: object) -> float:
    """A pinned cell in metres, 0.0 for "nothing pinned", or ConfigurationError.

    ONE PARSER, read at import and again on every call, because those are two readers of one
    setting and they must not disagree about what a bad value means. Tests set this knob the way
    every other knob in this module is tested - by patching the attribute - which never passes
    through import.
    """
    text = str(raw or "").strip()
    if not text:
        return 0.0
    try:
        metres = float(text)
    except ValueError:
        raise ConfigurationError(
            f"CONJUGATE_FINE_CELL_M={raw!r} is not a length in metres") from None
    if not (0.0 < metres < 1.0):
        raise ConfigurationError(
            f"CONJUGATE_FINE_CELL_M={raw!r} is not a plausible cell size: it is read in METRES, "
            "so a 20 um cell is 2.0e-05")
    return metres


#: Fail the container at startup on a malformed value, rather than at the hour of a mesh.
_pinned_cell(CONJUGATE_FINE_CELL_M)


#: HOW MANY PRISM LAYERS the conjugate mesher grows on its interface, or 0 for none.
#:
#: 0 IS THE DEFAULT AND IT IS WHAT EVERY DELIVERED MESH USED. The engine could not grow a layer at
#: all until 2026-11-14 - the layered coolant that exists was built by hand outside the product -
#: so turning this on asks for a stage no customer run has ever taken. Three is what every
#: measured run of the first customer plate used, and the fourth layer was refused on the fit rule
#: (cfmesh_conjugate/layers.fit_complaint): the stack has to go inside ONE background cell.
CONJUGATE_LAYERS: str = optional_env("CONJUGATE_LAYERS", "0")


def _layer_count(raw: object) -> int:
    """A layer count, 0 for none, or ConfigurationError.

    ONE PARSER, read at import and again on every call, for the same reason the pinned cell has
    one: those are two readers of one setting and they must not disagree about what a bad value
    means. Tests set this knob the way every other knob here is tested, by patching the attribute,
    which never passes through import.

    AN IMPOSSIBLE COUNT IS REFUSED AT STARTUP. The fit rule allows a stack of at most
    `layers.MAX_STACK_FRACTION` of one background cell, and at `layers.EXPANSION_RATIO` the stack
    is 0.165, 0.363, 0.600 and 0.885 of a cell for one to four layers - so four can never build on
    any part at any resolution. Left to the per-job check, a typo became a run of refusals, each
    one telling a customer that their sound file could not be prepared.
    """
    text = str(raw or "").strip()
    if not text:
        return 0
    try:
        n = int(text)
    except ValueError:
        raise ConfigurationError(
            f"CONJUGATE_LAYERS={raw!r} is not a number of layers") from None
    if n < 0:
        raise ConfigurationError(f"CONJUGATE_LAYERS={raw!r} is below zero")
    from meshpipeline.engines.cfmesh_conjugate.layers import MAX_STACK_FRACTION, max_layers

    most = max_layers()
    if n > most:
        raise ConfigurationError(
            f"CONJUGATE_LAYERS={raw!r} can never be built: at this expansion ratio a stack of "
            f"{n} layers is more than {MAX_STACK_FRACTION * 100:.0f}% of one background cell "
            f"whatever the part, and a stack that does not fit its own cell is one snappyHexMesh "
            f"can only thin, which manufactures hairline cells. The most that fits is {most}")
    return n


def conjugate_layers() -> int:
    """How many prism layers this deployment asks for, and 0 when it asks for none."""
    return _layer_count(CONJUGATE_LAYERS)


#: WHETHER THE DELIVERED MESH IS PUT BACK TOGETHER. Default on, because that is what every
#: already-delivered mesh was built as and nothing about a measured part may change under it.
#:
#: WHAT TURNING IT OFF BUYS, measured on the first customer cold plate: `reconstructParMesh` is
#: 1,351 s for the fluid and chip and 3,506 s for the solid, 4,857 s and 41% of a 3.00 h run,
#: on ONE core of sixty-four. It produces nothing a solver needs - an OpenFOAM solver runs
#: `processor*/` directly, and a customer handed a merged mesh decomposes it again before
#: solving. The chain stays decomposed to the end and the per-rank copies ARE the delivery.
#:
#: WHAT IT COSTS, said plainly rather than buried: the decomposition is baked in. A customer who
#: wants a different rank count has to reconstruct it themselves, which is the work this skips
#: rather than work it destroys. The viewer's detail window also needs an index built from the
#: per-rank meshes; without one it refuses by name rather than showing an empty window.
CONJUGATE_MERGE_REGIONS: str = optional_env("CONJUGATE_MERGE_REGIONS", "1")


def conjugate_merge_regions() -> bool:
    """True when the chain reconstructs the regions into one mesh per region.

    Anything but a recognised falsehood is True, deliberately: a typo must not quietly stop a
    delivery being merged, because the merged mesh is what every delivered mesh has been.
    """
    return str(CONJUGATE_MERGE_REGIONS or "").strip().lower() not in {"0", "false", "no", "off"}


#: Fail the container at startup on a count that can never build, rather than once per job.
#: It sits here rather than beside the pinned cell's own check because it needs the parser
#: above, and that parser needs the layers module.
_layer_count(CONJUGATE_LAYERS)


def forced_fine_cell() -> float:
    """The thin cell this deployment pins, in metres, or 0.0 when it pins none."""
    return _pinned_cell(CONJUGATE_FINE_CELL_M)

#: The decomposition snappy's ranks are cut by (decomposeParDict `method`).
SNAPPY_DECOMPOSITION = "scotch"
#: gmsh: one thread and a fixed seed (engines/gmsh/driver pins them; recorded here).
GMSH_THREADS = 1
GMSH_RANDOM_SEED = 1
#: The hash seed native Python children run with (vmtk's pype, the snap-grid CLI).
PYTHON_HASH_SEED = "0"

#: The stamp beside the mesh: it travels home in the returned workspace.
STAMP_FILE = "reproducibility.json"
STAMP_VERSION = 1
#: Files of the case a mesher reads as its PLAN (dictionaries, specs) rather than its geometry.
_PLAN_SUFFIXES = (".json", ".geo", ".txt", ".dict")
_PLAN_DIRS = ("system",)
#: Never hashed: what a run writes (a later pass in the same workspace must not see an earlier
#: pass's mesh, logs, timing or stamp as a changed input).
_SKIP_PARTS = ("processor", "_rescue", "VTK", "postProcessing", "polyMesh")
_SKIP_FILES = frozenset({STAMP_FILE, "run_reproducibility.json", "mesh_quality.json", "mesh_timing.json",
                         "return_scope.json", "mesh_manifest.json", "quality.json"})
_HASH_CHUNK = 4 * 1024 * 1024


def _int_or_none(raw: str, name: str) -> int | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a whole number, got {raw!r}") from exc
    if value < 1:
        raise ConfigurationError(f"{name} must be at least 1, got {value}")
    return value


_CFMESH_THREADS = _int_or_none(MESH_CFMESH_THREADS, "MESH_CFMESH_THREADS")
_SNAPPY_RANKS = _int_or_none(MESH_SNAPPY_RANKS, "MESH_SNAPPY_RANKS")


# ------------------------------------------------------------------ what a run is pinned to ---
def threads_for(engine: str) -> int:
    """The OpenMP/BLAS/VTK threads `engine`'s native tools run with."""
    if engine == "cfmesh" and _CFMESH_THREADS:
        return _CFMESH_THREADS
    return MESH_THREADS


def native_environment(engine: str) -> dict[str, str]:
    """The environment a native run of `engine` is pinned to ({} when determinism is off)."""
    if not MESH_DETERMINISTIC:
        return {}
    n = str(threads_for(engine))
    return {
        "OMP_NUM_THREADS": n,
        # no runtime-chosen team sizes: the count asked is the count used
        "OMP_DYNAMIC": "FALSE",
        "OPENBLAS_NUM_THREADS": n,
        "MKL_NUM_THREADS": n,
        "VTK_SMP_MAX_THREADS": n,
        "PYTHONHASHSEED": PYTHON_HASH_SEED,
    }


def pin_process_environment(engine: str) -> dict[str, str]:
    """Pin this process's environment for a native run of `engine` (every native child inherits
    it: OpenFOAM through the scrubbed env, vmtk's pype directly). Returns what was pinned. The
    pinned values are authoritative while determinism is on: an operator's own OMP_NUM_THREADS
    does not survive into a mesh run (MESH_THREADS / MESH_CFMESH_THREADS are the settings)."""
    pinned = native_environment(engine)
    for name, value in pinned.items():
        os.environ[name] = value
    return pinned



def _cgroup_text(path: str) -> str:
    from pathlib import Path as _P
    try:
        return _P(path).read_text().strip()
    except OSError:
        return ""


def job_cpu_quota(fallback: int = 0) -> int:
    """The CPUs the job was CONFIGURED with, or `fallback` when nothing sets a quota.

    Distinct from `job_cpus`, which falls back to the affinity mask and then the host's core
    count. A rank count must never come from the host: Cloud Run hands the process a wide mask
    and then throttles it, so `os.cpu_count()` read as a budget ran `-np 5` on a 4-vCPU job and
    `-np 10` on an 8-vCPU one, every rank oversubscribed, with `--oversubscribe` hiding it rather
    than failing. `snappy_ranks` wants None here when there is no quota so it can fall through to
    a PINNED number instead of guessing.

    Moved here from `engines/snappy/native` so the body-fitted route reads the same quota the
    same way rather than keeping a second copy to go stale.
    """
    raw = _cgroup_text("/sys/fs/cgroup/cpu.max")              # v2: "<quota> <period>" or "max ..."
    if raw:
        parts = raw.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                return max(1, int(float(parts[0]) / float(parts[1])))
            except (ValueError, ZeroDivisionError):
                pass
    quota = _cgroup_text("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")      # v1
    period = _cgroup_text("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    try:
        q, per = int(quota), int(period)
        if q > 0 and per > 0:
            return max(1, q // per)
    except ValueError:
        pass
    return fallback


def job_memory_bytes() -> int:
    """The memory the job may use, or 0 when nothing limits it.

    Why a rank count needs this at all: every snappyHexMesh rank carries its own copy of the
    surface and of its mesh partition, so total memory grows with the rank count. CPU was the
    wrong budget - doubling the machine doubled the ranks and left memory-per-rank flat, which is
    why a 16 GiB job was OOM-killed at the same stage an 8 GiB one was.
    """
    for path in ("/sys/fs/cgroup/memory.max",                       # v2
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes"):    # v1
        raw = _cgroup_text(path)
        if raw and raw != "max":
            try:
                v = int(raw)
                if 0 < v < (1 << 62):      # v1 reports a sentinel near 2**63 when unlimited
                    return v
            except ValueError:
                pass
    return 0

def snappy_ranks(cpu_quota: int | None, memory_bytes: int, *,
                 hard_max: int = SNAPPY_HARD_MAX_RANKS,
                 gib_per_rank: float = 3.0, host_cpus: int | None = None) -> tuple[int, str]:
    """snappy's MPI rank count and, in words, what set it.

    Pinned (MESH_SNAPPY_RANKS) wins; else the job's CPU quota (what the job was configured
    with, the same on every run of that job), capped at `hard_max`; else MESH_THREADS. With
    determinism off, a host without a quota falls back to its core count, as before. Memory can
    only LOWER the count (every rank holds its own copy of the surface), and then says so."""
    if _SNAPPY_RANKS:
        ranks, basis = _SNAPPY_RANKS, f"pinned by MESH_SNAPPY_RANKS={_SNAPPY_RANKS}"
    elif cpu_quota:
        ranks = min(int(cpu_quota), hard_max)
        basis = f"the job's CPU quota ({cpu_quota}), at most {hard_max}"
    elif MESH_DETERMINISTIC or not host_cpus:
        ranks, basis = min(MESH_THREADS, hard_max), f"MESH_THREADS ({MESH_THREADS}): no CPU quota"
    else:
        ranks, basis = min(int(host_cpus), hard_max), f"the host's {host_cpus} cores (determinism off)"
    if memory_bytes:
        by_mem = max(1, int(memory_bytes / (gib_per_rank * (1 << 30))))
        if by_mem < ranks:
            basis += (f"; lowered from {ranks} to {by_mem} by memory "
                      f"({memory_bytes / (1 << 30):.0f} GiB at {gib_per_rank:g} GiB a rank)")
            ranks = by_mem
    return max(1, ranks), basis


def conjugate_ranks() -> tuple[int, str]:
    """How many processes the conjugate mesher may plan across, and in words what set it.

    THE MOST THIS WILL EVER OFFER, not what the run gets. The plan lowers it again from the mesh's
    own size (conjugate.ranks_for), so a part under the one-process octree ceiling stays serial
    however this is set - which is what keeps every already-measured part building the mesh it was
    measured building.

    Nothing is read from the host. An unreadable or absurd value is the pinned default rather than
    a guess, and says so, because a rank count that varies between two runs of the same job would
    change the mesh between them (see CONJUGATE_RANKS).

    THE WORDS SAY CEILING AND NOT CHOICE. They said "pinned by CONJUGATE_RANKS=N", and the driver
    prints them beside the count the plan actually took - which was fine while the two were the
    same number and became a contradiction the moment the default stopped being 1:

        conjugate: meshing across 2 processes - pinned by CONJUGATE_RANKS=8

    read by an operator as a run that ignored its own setting. It is the opposite: 8 is the most
    this would offer and `ranks_for` asked for 2.
    """
    raw = str(CONJUGATE_RANKS or "").strip()
    try:
        asked = int(raw)
    except ValueError:
        return 1, f"CONJUGATE_RANKS={raw!r} is not a number, so at most one process"
    if asked < 1:
        return 1, f"CONJUGATE_RANKS={asked} is below one, so at most one process"
    if asked > CONJUGATE_RANKS_MAX:
        return (CONJUGATE_RANKS_MAX,
                f"out of at most {CONJUGATE_RANKS_MAX} offered - CONJUGATE_RANKS={asked} is "
                f"capped at {CONJUGATE_RANKS_MAX}, the smallest core count any route in the "
                "fleet has")
    return asked, f"out of at most {asked} offered by CONJUGATE_RANKS"


# ------------------------------------------------------------- what a run actually did --------
class _RunRecord:
    def __init__(self) -> None:
        self.time_limited: list[dict[str, Any]] = []
        self.settings: dict[str, Any] = {}
        self.lock = threading.Lock()


_CURRENT: contextvars.ContextVar[_RunRecord | None] = contextvars.ContextVar(
    "meshpipeline_determinism_run", default=None)
#: Notes made outside an open run (worker-side planning): drained by `drain_process_notes`.
_PROCESS = _RunRecord()
_PROCESS_MAX = 200


def _record() -> _RunRecord:
    return _CURRENT.get() or _PROCESS


@contextlib.contextmanager
def recording() -> Iterator[_RunRecord]:
    """One run's record: every note_time_limit / note_setting inside the block lands in it."""
    rec = _RunRecord()
    token = _CURRENT.set(rec)
    try:
        yield rec
    finally:
        _CURRENT.reset(token)


def note_time_limit(where: str, decision: str, **facts: Any) -> None:
    """A wall-clock limit changed what this run did (a pass skipped, a measurement abandoned, a
    step cut short). Two runs that differ and both carry such a note are told apart from a
    mesher that varies on its own. Facts are numbers or short words (budget_s, left_s, ...)."""
    rec = _record()
    entry = {"where": str(where), "decision": str(decision),
             **{k: (round(v, 1) if isinstance(v, float) else v) for k, v in facts.items()}}
    with rec.lock:
        if rec is _PROCESS and len(rec.time_limited) >= _PROCESS_MAX:
            rec.time_limited.pop(0)
        rec.time_limited.append(entry)
    logger.info("time limit changed a decision: %s", entry)


def note_setting(name: str, value: Any, basis: str = "") -> None:
    """A setting this run was actually run with (ranks, threads, a seed) and what set it."""
    rec = _record()
    with rec.lock:
        rec.settings[str(name)] = {"value": value, **({"basis": basis} if basis else {})}


def drain_process_notes() -> list[dict[str, Any]]:
    """The time-limit notes made outside any open run since the last drain (worker side)."""
    with _PROCESS.lock:
        out, _PROCESS.time_limited = _PROCESS.time_limited, []
    return out


# ------------------------------------------------------------------------ the stamp -----------
def _sha256_file(path: Path, h: Any) -> None:
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK):
            h.update(chunk)


def workspace_hashes(workspace) -> dict[str, Any]:
    """Content hashes of the case as handed to the mesher: `payload` over every file (path and
    bytes, in sorted order), `plan` over the files that are its plan (system/ and the specs)."""
    ws = Path(workspace)
    payload, plan = hashlib.sha256(), hashlib.sha256()
    files = 0
    for p in sorted(ws.rglob("*")):
        rel = p.relative_to(ws).as_posix()
        if (not p.is_file() or any(part.startswith(_SKIP_PARTS) for part in Path(rel).parts)
                or p.name in _SKIP_FILES or p.suffix == ".log" or p.name.startswith("log.")):
            continue
        files += 1
        for h in (payload,) + ((plan,) if _is_plan(rel) else ()):
            h.update(rel.encode() + b"\0")
            _sha256_file(p, h)
            h.update(b"\0")
    return {"payload_sha256": payload.hexdigest(), "plan_sha256": plan.hexdigest(), "files": files}


def _is_plan(rel: str) -> bool:
    parts = rel.split("/")
    if parts[0] in _PLAN_DIRS:
        return True
    return len(parts) == 1 and Path(rel).suffix in _PLAN_SUFFIXES


def _version(module: str) -> str | None:
    try:
        from importlib.metadata import version
        return version(module)
    except Exception:  # noqa: BLE001 - a version is context, never a requirement
        return None


def tool_versions(engine: str, *, foam_version: str = "") -> dict[str, Any]:
    """The versions that can change a mesh: the package, the native tool, numpy, the CPU."""
    out: dict[str, Any] = {"meshpipeline": _meshpipeline_version(), "python": platform.python_version(),
                           "numpy": _version("numpy"), "machine": platform.machine(),
                           "cpu": _cpu_model()}
    if foam_version:
        out["openfoam"] = foam_version
    if engine == "gmsh":
        out["gmsh"] = _version("gmsh")
    if engine == "vmtk":
        out["vtk"] = _version("vtk")
    return {k: v for k, v in out.items() if v}


def _meshpipeline_version() -> str | None:
    try:
        import meshpipeline
        return str(getattr(meshpipeline, "__version__", "") or "") or None
    except Exception:  # noqa: BLE001
        return None


def job_cpus() -> int:
    """The CPUs THE JOB may use - its cgroup quota (v2 cpu.max, else v1 cfs quota), never the host's
    core count (Cloud Run hands the process a wide mask and os.cpu_count() reports the host); the
    affinity mask, then os.cpu_count(), only when no quota is set."""
    from pathlib import Path as _P

    def read(path: str) -> str:
        try:
            return _P(path).read_text().strip()
        except OSError:
            return ""

    parts = read("/sys/fs/cgroup/cpu.max").split()
    if len(parts) == 2 and parts[0] != "max":
        try:
            return max(1, int(float(parts[0]) / float(parts[1])))
        except (ValueError, ZeroDivisionError):
            pass
    try:
        q, per = int(read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")), int(read("/sys/fs/cgroup/cpu/cpu.cfs_period_us"))
        if q > 0 and per > 0:
            return max(1, q // per)
    except ValueError:
        pass
    import os
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        try:
            return max(1, len(affinity(0)))
        except OSError:
            pass
    return max(1, os.cpu_count() or 1)


def _cpu_model() -> str | None:
    """The CPU model: numpy and the native tools pick vector code paths by it, so two machines
    can round the same sums differently."""
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or None


def stamp(engine: str, *, record: _RunRecord | None = None, hashes: dict | None = None,
          foam_version: str = "", started: float | None = None,
          ) -> dict[str, Any]:
    """The reproducibility stamp of one native run: what went in (hashes), what it ran with
    (engine, versions, image, threads, ranks, seeds), and every time a clock changed a decision."""
    rec = record or _record()
    env = native_environment(engine)
    out: dict[str, Any] = {
        "version": STAMP_VERSION,
        "engine": engine,
        "deterministic": MESH_DETERMINISTIC,
        "inputs": hashes or {},
        "image": {k: v for k, v in {
            "source_tree": optional_env("MESH_SOURCE_TREE", ""),
            "execution": optional_env("CLOUD_RUN_EXECUTION", ""),
        }.items() if v},
        "tools": tool_versions(engine, foam_version=foam_version),
        "threads": {"engine": threads_for(engine), "gmsh": GMSH_THREADS},
        "python_hash_seed": {"children": env.get("PYTHONHASHSEED"),
                             "this_process_salted": sys.flags.hash_randomization == 1},
        "pinned": env,
        "settings": dict(rec.settings),
        "time_limited": list(rec.time_limited),
    }
    if engine in ("snappy",):
        out["decomposition"] = SNAPPY_DECOMPOSITION
    if engine == "gmsh":
        out["seeds"] = {"Mesh.RandomSeed": GMSH_RANDOM_SEED, "General.NumThreads": GMSH_THREADS}
    if started is not None:
        out["seconds"] = round(time.monotonic() - started, 1)
    return out


def write_stamp(workspace, data: dict) -> None:
    try:
        (Path(workspace) / STAMP_FILE).write_text(json.dumps(data, indent=1, default=str))
    except OSError:
        logger.warning("could not write %s beside the mesh", STAMP_FILE, exc_info=True)


def read_stamp(workspace) -> dict | None:
    try:
        data = json.loads((Path(workspace) / STAMP_FILE).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def comparable(a: dict, b: dict) -> list[str]:
    """What differs between two stamps that should make their meshes differ (inputs, tools,
    threads, ranks) - [] when two runs were set up the same and any difference is the mesher's."""
    diffs = []
    for key in ("engine", "deterministic", "inputs", "tools", "threads", "pinned"):
        if (a.get(key) or {}) != (b.get(key) or {}):
            diffs.append(key)
    sa = {k: (v or {}).get("value") for k, v in (a.get("settings") or {}).items()}
    sb = {k: (v or {}).get("value") for k, v in (b.get("settings") or {}).items()}
    if sa != sb:
        diffs.append("settings")
    return diffs


__all__ = [
    "CONJUGATE_RANKS", "CONJUGATE_RANKS_MAX", "conjugate_ranks",
    "GMSH_RANDOM_SEED", "GMSH_THREADS", "MESH_CFMESH_THREADS", "MESH_DETERMINISTIC",
    "MESH_SNAPPY_RANKS", "MESH_THREADS", "SNAPPY_DECOMPOSITION", "STAMP_FILE", "comparable",
    "drain_process_notes", "native_environment", "note_setting", "note_time_limit",
    "job_cpu_quota", "job_memory_bytes",
    "CONJUGATE_LAYERS", "conjugate_layers",
    "pin_process_environment", "read_stamp", "recording", "snappy_ranks", "stamp", "threads_for",
    "tool_versions", "workspace_hashes", "write_stamp",
]
