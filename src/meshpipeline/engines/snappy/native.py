# Responsibility: Run blockMesh, surfaceFeatureExtract and snappyHexMesh and report the result.
# Boundaries: the native seam: it executes the real mesher and returns the shared result contract. It judges nothing.
from __future__ import annotations

import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import time as _time
from pathlib import Path

from meshpipeline.engines.snappy.foam_exec import (
    _DEFAULT_BASHRC,
    _foam_env,
    scan_case_dicts,
)
from meshpipeline.engines.snappy_hexmesh import parse_layer_coverage
from meshpipeline.sandbox.safe_exec import (
    NativeOutcome,
    describe_native_result,
    run_guarded,
)

logger = logging.getLogger(__name__)

#: The FoamFile header a case dictionary opens with.
_HDR = ("FoamFile{{ version 2.0; format ascii; class {cls}; object {obj}; }}\n")

#: Wall seconds per native step (every stage, snappyHexMesh's own three phases, checkMesh, the
#: passage measure, foamToVTK, total) and the rank count, written beside the mesh and carried in
#: the result as `timing` - the record cfMesh and Netgen already keep under the same name.
TIMING_FILE = "mesh_timing.json"

#: snappyHexMesh's own clock for each phase, as its log prints it ("Mesh refined in = 12.3 s.").
_SNAPPY_PHASES = (("castellate_s", re.compile(r"Mesh refined in\s*=\s*([0-9.eE+-]+)\s*s")),
                  ("snap_s", re.compile(r"Mesh snapped in\s*=\s*([0-9.eE+-]+)\s*s")),
                  ("layers_s", re.compile(r"Layers added in\s*=\s*([0-9.eE+-]+)\s*s")))


def stage_timing(stages: list, snappy_log: str, *, ranks: int) -> dict:
    """{step: wall seconds} of one native run: each stage as it ran (a name run twice adds up),
    snappyHexMesh's castellate / snap / layer phases from its own log, and the rank count."""
    timing: dict = {"ranks": int(ranks)}
    for s in stages:
        name = getattr(s, "name", "") or "stage"
        words = str(getattr(s, "command", "")).split()
        if name == "mpirun" and "-np" in words and words.index("-np") + 2 < len(words):
            name = words[words.index("-np") + 2]       # `mpirun ... -np N <tool>`: the tool
        key = f"{name}_s"
        timing[key] = round(float(timing.get(key, 0.0)) + float(getattr(s, "dt_s", 0.0) or 0.0), 2)
    for key, pat in _SNAPPY_PHASES:
        hits = pat.findall(snappy_log or "")
        if hits:
            try:
                timing[key] = round(float(hits[-1]), 1)
            except ValueError:
                pass
    return timing


def _measure(ws: Path, bashrc: str, out: dict, timing: dict) -> None:
    """checkMesh (+ the passage measure on internal flow) on the finished mesh, into
    `out["quality"]` and mesh_quality.json beside it; seconds into `timing`. Never raises."""
    # QUALITY IS MEASURED HERE, beside the mesh, and travels home in the result. The worker
    # carries no OpenFOAM, so a checkMesh there came back empty on every Cloud Run mesh (`cells=None`
    # in every log line, the reviewer refusing for missing `max_non_ortho` evidence after a mesh
    # had been built and paid for). The mesh is here, the binary is here.
    # VER-mark8..30: the asks at each mark that are met on the built mesh (better cells, a look, layers there) - before
    # the mesh is checked, so every step after reads the mesh as delivered
    from meshpipeline.engines.mark_rework import rework as _mark_rework
    _mark_rework(ws, bashrc=bashrc)
    try:
        from meshpipeline.engines.snappy.foam_exec import check_mesh
        t1 = _time.monotonic()
        q = check_mesh(ws, bashrc=bashrc)
        timing["checkMesh_s"] = round(_time.monotonic() - t1, 1)
        if not q:
            return
        # cells across the local passage at every wall point (internal flow):
        # flow_gates.resolution_floor holds 12 at the narrowest wall
        try:
            from meshpipeline.engines.passage import passage_of_polymesh
            from meshpipeline.engines.workspace_facts import read_flow_topology
            # the fact the driver ships in the payload (drivers.REMOTE_WORKSPACE_FACTS); read
            # through the one reader, so a workspace without it is "not internal" rather than a
            # traceback after every mesh
            if read_flow_topology(ws) == "internal":
                t2 = _time.monotonic()
                q.update(passage_of_polymesh(ws))
                timing["passage_measure_s"] = round(_time.monotonic() - t2, 1)
        except Exception:  # noqa: BLE001 - evidence, not a verdict
            logger.warning("passage measure after meshing failed; omitted", exc_info=True)
        # RUN-19: a wall-function plan's first cells, measured HERE where the mesh and the memory are (the worker
        # that collects a 12-20 M-cell mesh cannot walk it); measure_first_cells never raises
        from meshpipeline.engines.cfd_requirements import measure_first_cells
        t3 = _time.monotonic()
        q.update(measure_first_cells(ws))
        timing["first_cells_s"] = round(_time.monotonic() - t3, 1)
        out["quality"] = q
        # Beside the mesh, not just in the return value: finalize, solvability and the judge
        # read it on the far side, and a file travels home with the mesh it describes.
        (ws / "mesh_quality.json").write_text(json.dumps(q, default=str))
    except Exception:  # noqa: BLE001 - a measurement must never lose a finished mesh
        logger.warning("checkMesh after meshing failed; quality omitted", exc_info=True)


def _export_volume_timed(ws: Path, bashrc: str) -> float:
    """foamToVTK's volume export beside the mesh (the reviewer slices it; the worker has no
    OpenFOAM to write it); its wall seconds. Never raises."""
    t0 = _time.monotonic()
    try:
        from meshpipeline.engines.snappy.foam_exec import export_volume_vtk
        if export_volume_vtk(ws, bashrc=bashrc):
            logger.info("volume VTK exported beside the mesh for review")
    except Exception:  # noqa: BLE001 - an export must never lose a finished mesh
        logger.warning("foamToVTK after meshing failed; the reviewer will have no volume to "
                       "slice", exc_info=True)
    return round(_time.monotonic() - t0, 1)


def run_snappy(workspace, *, context=None, bashrc: str = _DEFAULT_BASHRC,
               timeout: int = 1800) -> dict:
    reason = scan_case_dicts(workspace)
    if reason:
        return {"rc": -2, "timed_out": False, "log_tail": f"REJECTED: {reason}",
                "layer_coverage": 0.0, "per_patch_layers": {}}
    from meshpipeline.contracts.mesh_execution import run_mesh
    result = run_mesh(workspace, engine="snappy", timeout=timeout)
    # A cloud FAILURE dict carries only {rc, timed_out, log_tail}; guarantee the layer keys
    # the snappy path reads so a dispatch failure degrades cleanly (no KeyError downstream).
    result.setdefault("layer_coverage", 0.0)
    result.setdefault("per_patch_layers", {})
    return result


def _snappy_result(ws: Path, rc: int, timed_out: bool, snappy_log: str,
                   *, stages: list | None = None, stage_note: str = "",
                   benign: dict | None = None) -> dict:
    tail = "\n".join((snappy_log or "").splitlines()[-30:]) if snappy_log else ""
    cov = parse_layer_coverage(snappy_log)
    # The shared reading first, then this bundle's own layer facts on top. A signal is named
    # here exactly as it is for every other engine, because the seam does not know the engine.
    result = describe_native_result(
        returncode=rc, args=["bash", "-lc", "snappyHexMesh"],
        stage=stage_note or "snappyHexMesh", output=tail,
        outcome=NativeOutcome.timed_out if timed_out else None)
    result.update({"layer_coverage": cov["overall_pct"], "per_patch_layers": cov["per_patch"],
                   "stages": [s.to_dict() if hasattr(s, "to_dict") else s for s in (stages or [])],
                   "stage_note": stage_note, "benign": benign})
    return result


def _foam_version(bashrc: str) -> str:
    try:
        out = subprocess.run(["bash", "-lc", f"source {bashrc} >/dev/null 2>&1 && "
                              "printf %s \"$WM_PROJECT_VERSION\""],
                             capture_output=True, text=True, timeout=30, env=_foam_env())
        return (out.stdout or "").strip()
    except Exception:  # noqa: BLE001 - version context is diagnostic, never fatal
        return ""


def _cgroup_value(path: str) -> str:
    try:
        return pathlib.Path(path).read_text().strip()
    except OSError:
        return ""


def _container_cpus(fallback: int) -> int:
    """CPUs this container may actually use, not the host's core count.

    cpu.max (v2) and cfs_quota_us (v1) express a QUOTA, which no affinity mask reflects:
    Cloud Run hands the process a wide mask and then throttles it. Reading the quota is
    the only way to see the limit the job was actually configured with.
    """
    raw = _cgroup_value("/sys/fs/cgroup/cpu.max")           # v2: "<quota> <period>" or "max ..."
    if raw:
        parts = raw.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                return max(1, int(float(parts[0]) / float(parts[1])))
            except (ValueError, ZeroDivisionError):
                pass
    quota = _cgroup_value("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")   # v1
    period = _cgroup_value("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    try:
        q, per = int(quota), int(period)
        if q > 0 and per > 0:
            return max(1, q // per)
    except ValueError:
        pass
    return fallback


def _container_mem_bytes() -> int:
    for path in ("/sys/fs/cgroup/memory.max",                      # v2
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes"):   # v1
        raw = _cgroup_value(path)
        if raw and raw != "max":
            try:
                v = int(raw)
                # v1 reports a sentinel near 2**63 when unlimited.
                if 0 < v < (1 << 62):
                    return v
            except ValueError:
                pass
    return 0


#: The most MPI ranks one snappy run takes: the biggest mesh VM's cores (contracts/mesh_machine,
#: n2-highmem-64). The Cloud Run job's quota (8) sets its own count far below it. It was 12, which
#: left 52 of a 64-core VM's cores idle on the very meshes that were sent there for their size.
RANKS_MAX = 64
#: RUN-14: the log of a run stopped in snappyHexMesh's leak-path writer, kept beside the run made again
LEAK_WRITER_LOG = "snappyHexMesh.leak_writer.log"
#: TIME-tmp1, THE KEPT PASS: a snappyHexMesh run stopped by its time after it wrote its SNAPPED mesh (the castellated
#: cells snapped to the wall, no layers yet) hands that mesh back - a real, body-fitted mesh, its missing layers a note -
#: instead of nothing. The castellated mesh alone (a staircase wall) and blockMesh's background box are never kept.
#: Measured (fb8 lab, 4 Dec): both owner shapes' snapped meshes (4.28 M and 4.39 M cells) were on disk 10 and 15 min
#: before the clock stopped their layer stage, and both runs ended with no mesh.
RULE_KEPT_PASS = "TIME-tmp1"  # noqa: S105 - a rule id, not a password
#: the time the kept mesh's reassembly may take after the stop (reconstructParMesh of a few million cells: about a minute)
KEPT_PASS_S = 600


def kept_snapped_phase(ws: Path, log_text: str, *, ranks: int) -> dict | None:
    """The snapped mesh a stopped run left whole: {"time": where it is ("constant" or a time folder), "cells": its
    count, "phase": "snapped"} - when the log says the snapped mesh was written in full (every "Writing mesh to time"
    has its "Wrote mesh in", and "Mesh snapped in" follows) and the layer stage did not finish. None otherwise."""
    import re
    if "Mesh snapped in" not in log_text or "Layers added in" in log_text:
        return None
    if log_text.count("Writing mesh to time") != log_text.count("Wrote mesh in"):
        return None                                  # stopped while a mesh was being written: nothing whole to keep
    m = re.findall(r"Snapped mesh : cells:(\d+)", log_text)
    cells = int(m[-1]) if m else 0
    if cells <= 0:
        return None
    where = "constant"
    first = ws / "processor0" if ranks >= 2 else ws
    for t in ("2", "1"):
        # a run without -overwrite (engines/snapped_keep, progressive snapshots) writes each phase in its own folder
        if (first / t / "polyMesh" / "owner").exists():
            where = t if t == "2" else ""
            break
    if not where:
        return None                                  # only the castellated phase's folder: a staircase, never kept
    if not (first / ("constant" if where == "constant" else where) / "polyMesh" / "owner").exists():
        return None
    return {"rule": RULE_KEPT_PASS, "phase": "snapped", "time": where, "cells": cells}


def _rank_count(*, hard_max: int = RANKS_MAX, gib_per_rank: float = 3.0) -> int:
    """How many MPI ranks this container can afford - bounded by MEMORY, not just CPU.

    Two bugs lived in the one-liner this replaces (`min(os.cpu_count() or 1, 12)`):

    os.cpu_count() reports the HOST's cores and ignores the cgroup quota entirely, so a
    4-vCPU Cloud Run job ran `-np 5` and an 8-vCPU job ran `-np 10` - every rank
    oversubscribed, with `--oversubscribe` hiding it rather than failing.

    And CPU was the wrong budget to begin with. Every snappy rank carries its own copy of
    the surface and its mesh partition, so total memory grows with rank count. Doubling
    the machine doubled the ranks and left memory-per-rank flat, which is why a 16 GiB job
    was OOM-killed at the same stage an 8 GiB one was. Ranks must be capped by memory or
    buying a bigger container buys nothing.
    """
    # REPEATABLE (engines/determinism.py): the rank count decides how snappy cuts the domain,
    # so it comes from the job's configuration (its CPU quota, or a pinned value), never from
    # the host it lands on; memory may only lower it, and the stamp says when it did.
    from meshpipeline.engines import determinism as det
    ranks, basis = det.snappy_ranks(_container_cpus(0) or None, _container_mem_bytes(),
                                    hard_max=hard_max, gib_per_rank=gib_per_rank,
                                    host_cpus=os.cpu_count())
    det.note_setting("snappy_ranks", ranks, basis)
    det.note_setting("snappy_decomposition", det.SNAPPY_DECOMPOSITION if ranks >= 2 else "serial")
    return ranks


def _run_snappy_local(workspace, *, bashrc: str = _DEFAULT_BASHRC,
                      timeout: int = 1800) -> dict:
    from meshpipeline.contracts.native_time import STALL_WINDOW_S
    from meshpipeline.engines.snappy import parallel_stages as ps
    from meshpipeline.sandbox.safe_exec import MemoryExpired, StalledExpired, StoppedByWatch

    ws = Path(workspace)
    nproc = _rank_count()
    attempt_started = _time.time()
    stages: list[ps.StageResult] = []
    # NO GUESSED TIME LIMIT (contracts/native_time): `timeout` is the WALL of the machine this runs
    # on, for the whole run - every stage shares it - and each stage is WATCHED: stopped only when
    # its log has not grown for the stall window. A slow snappy that is still refining, snapping or
    # adding layers is never cut (it was, at 2,400 s, and then re-planned smaller).
    wall_at = _time.monotonic() + float(timeout)
    stalled: list[str] = []
    oom: list[float] = []      # stopped before the machine ran out of memory (GiB in use then)
    kept_pass: list[dict] = []  # TIME-tmp1: the snapped mesh a run stopped by its time handed back

    # THE SIZE BRAKE (engines/size_brake): an external body's snappyHexMesh is stopped as
    # soon as its own log says the mesh is headed far past its cell budget - after castellation, or
    # after snapping and before the layer stage - and the driver re-plans the pass smaller
    oversize: list[dict] = []

    def _brake_for(logname: str):
        if not logname.startswith("snappyHexMesh"):
            return None
        from meshpipeline.engines.size_brake import SizeBrake, case_budget, layer_counts_of
        from meshpipeline.engines.workspace_facts import read_flow_topology
        budget = case_budget(ws)
        if not budget or read_flow_topology(ws) == "internal":
            return None
        # RUN-12: judged again at castellation's end, on the castellated wall's own faces
        return SizeBrake(ws / logname, budget, case_dir=ws, layers=layer_counts_of(ws))

    def _sh(cmd: str, logname: str, *, name: str = "", authoritative: bool = True,
            expected: tuple[str, ...] = (), append: bool = False) -> ps.StageResult:
        full = f"source {bashrc} >/dev/null 2>&1 && {cmd}"
        t0 = _time.time()
        rc, timed_out = 0, False
        brake = _brake_for(logname)
        try:
            with (ws / logname).open("a" if append else "w") as fh:
                proc = run_guarded(["bash", "-lc", full], cwd=str(ws), env=_foam_env(),
                                   stdout=fh, stderr=subprocess.STDOUT,
                                   timeout=max(1.0, wall_at - _time.monotonic()),
                                   stall_s=STALL_WINDOW_S, watch=brake)
            rc = proc.returncode
        except StoppedByWatch:
            rc = -1
            if brake is not None and brake.tripped:
                oversize.append(dict(brake.tripped))
        except MemoryExpired as exc:
            rc, timed_out = -1, False
            oom.append(float(exc.used_gib))
        except StalledExpired:
            rc, timed_out = -1, True
            stalled.append(name or cmd.split()[0])
        except subprocess.TimeoutExpired:
            rc, timed_out = -1, True
        present = {p: (ws / p).exists() and (ws / p).stat().st_size > 0 for p in expected}
        s = ps.StageResult(name=name or cmd.split()[0], command=cmd, log=logname, rc=rc,
                           timed_out=timed_out, dt_s=round(_time.time() - t0, 2),
                           authoritative=authoritative, expected_outputs=expected,
                           outputs_present=present)
        stages.append(s)
        return s

    def _finish() -> dict:
        # RUN-15: the patches named like OpenFOAM groups get their own names back before anything reads the mesh
        PN.show(ws)
        log = ws / "snappyHexMesh.log"
        snap_log = log.read_text(errors="replace") if log.exists() else ""
        verdict = ps.classify(ws, stages, foam_version=_foam_version(bashrc),
                              attempt_started=attempt_started)
        out = _snappy_result(ws, verdict["rc"], verdict["timed_out"], snap_log,
                             stages=stages, stage_note=verdict["note"],
                             benign=verdict["benign"])
        # STUCK, not slow: the stage that made no progress for the stall window (the driver's
        # re-plan-smaller lever answers only this; a run stopped at the machine's wall still
        # working moves to a bigger machine instead - contracts/mesh_machine.off_the_wall)
        if stalled:
            out["stalled"] = True
            out["stalled_stage"] = stalled[-1]
        if oom:
            # OUT OF MEMORY, stopped cleanly (sandbox/safe_exec.MemoryExpired): one machine up
            out.update(out_of_memory=True, timed_out=False, used_gib=oom[-1])
        if oversize:
            # STOPPED BY THE SIZE BRAKE: headed far past the budget (its count, stage and ratio)
            out["oversize"] = oversize[-1]
        if leak_fault:
            # RUN-14: the leak-path writer fault, and whether the run made without the sealed-space points meshed
            out["leak_writer_fault"] = dict(leak_fault[-1])
        _launch = ps.launch_failure(snap_log) if out.get("rc") not in (0, None) else None
        if _launch:
            # THE PARALLEL RUN NEVER STARTED (OpenMPI's own words): no snappyHexMesh ran, so constant/polyMesh is
            # blockMesh's background box - never sent home as a mesh to be judged ("the wall came out with no
            # faces", job c06bb745), and the driver ends the attempt on this reason instead of re-planning it
            out["launch_failed"] = _launch
            shutil.rmtree(ws / "constant" / "polyMesh", ignore_errors=True)
            logger.error("snappy: %s", _launch)
        if kept_pass:
            # TIME-tmp1: the run was stopped by its time, and its snapped mesh is the mesh it hands back - a finished
            # run for every reader after this (no guard trip, no replay), its missing layers said by `kept_pass`
            out.update(kept_pass=dict(kept_pass[-1]), timed_out=False, rc=0, stopped_by_time=True)
        from meshpipeline.engines.snapped_keep import read_reuse
        _reuse = read_reuse(ws)
        if _reuse:
            # CFDREQ-33 (engines/snapped_keep): which path this snappyHexMesh ran - the layers only, or the whole mesh
            out["layer_reuse"] = _reuse
        # quality and the volume export are measured HERE, beside the mesh (see _measure)
        timing = stage_timing(stages, snap_log, ranks=nproc)
        if (ws / "constant" / "polyMesh" / "owner").exists():
            # THE VOLUME EXPORT RUNS BESIDE THE MEASUREMENT, not after it: foamToVTK and
            # checkMesh are both serial readers of the same finished mesh and write to
            # different places (VTK/ and constant/polyMesh/sets), so the slower one sets the
            # wall instead of the two adding up - 34 s + 34 s on a 3.5 M-cell car at 8 ranks.
            # The MEASURE stays on this thread: the passage measure's guard is a SIGALRM, which
            # only arms on the main thread (engines/passage.measure_deadline).
            from concurrent.futures import ThreadPoolExecutor
            t_m = _time.monotonic()
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="snappy-vtk") as pool:
                vtk = pool.submit(_export_volume_timed, ws, bashrc)
                _measure(ws, bashrc, out, timing)
                timing["foamToVTK_s"] = vtk.result()
            timing["measure_wall_s"] = round(_time.monotonic() - t_m, 1)
        timing["total_s"] = round(_time.time() - attempt_started, 1)
        out["timing"] = timing
        try:
            (ws / TIMING_FILE).write_text(json.dumps(timing))
        except OSError:
            pass
        logger.info("snappy native steps (s): %s", timing)
        return out

    leak_fault: list[dict] = []

    def _leak_recovery(failed: ps.StageResult | None) -> bool:
        """RUN-14 (parallel_stages.leak_writer_fault): when snappyHexMesh stopped in its leak-path writer, the dict is
        written again without the sealed-space points for ONE more run (the failed run's log kept beside it as
        LEAK_WRITER_LOG) and True is returned; any other failure, or a second one, is left as it is."""
        if leak_fault or failed is None or failed.ok or failed.timed_out or oversize or oom:
            return False
        shm, log = ws / "system" / "snappyHexMeshDict", ws / "snappyHexMesh.log"
        try:
            dict_text, log_text = shm.read_text(), log.read_text(errors="replace")
        except OSError:
            return False
        why = ps.leak_writer_fault(log_text, dict_text)
        if not why:
            return False
        shm.write_text(ps.without_outside_points(dict_text))
        log.replace(ws / LEAK_WRITER_LOG)
        if failed in stages:
            stages.remove(failed)
        leak_fault.append({"rule": ps.LEAK_WRITER_RULE, "words": why, "ranks": int(nproc), "recovered": False})
        logger.warning("snappy: %s (%s) - meshing once more without the sealed-space points", why, ps.LEAK_WRITER_RULE)
        return True

    def _merge_class_patches():
        # The renderer authors system/createPatchDict only when the layer policy split the wall
        # into synthetic class regions (see render_snappy_case): fold them back into the declared
        # wall so the delivered boundary is exactly the one the user signed. Authoritative - a
        # merge that fails would leave the contract unmet, which is a failed run either way.
        if (ws / "system" / "createPatchDict").exists():
            _sh("createPatch -overwrite", "createPatch.log",
                expected=("constant/polyMesh/boundary",))

    # RUN-15 (engines/snappy/patch_names): a patch named like an OpenFOAM group (a body wall named `wall`) is meshed
    # under a private name - OpenFOAM erases a group that shares a patch's name, and snappyHexMesh's leak-path step
    # needs the group `wall` - and gets its own name back in _finish
    from meshpipeline.engines.snappy import patch_names as PN
    PN.hide(ws)
    # background grid + feature edges (fast, serial). A pre-parallel failure short-circuits.
    if not _sh("blockMesh", "blockMesh.log",
               expected=("constant/polyMesh/points",)).ok:
        return _finish()
    if not _sh("surfaceFeatureExtract", "surfaceFeatureExtract.log").ok:
        return _finish()

    if nproc >= 2:
        (ws / "system" / "decomposeParDict").write_text(
            _HDR.format(cls="dictionary", obj="decomposeParDict")
            + f"numberOfSubdomains {nproc}; method scotch;\n")
        # CFDREQ-33 amended (rulebook 116, engines/snapped_keep): THE RELATIVE RETRY ADDS ONLY THE LAYERS to the first
        # attempt's kept snapped mesh; an attempt that may be followed by that retry keeps its snapped mesh
        from meshpipeline.engines import snapped_keep as SK
        _mpi = f"mpirun --allow-run-as-root --oversubscribe -np {nproc} snappyHexMesh -overwrite -parallel"
        reuse = SK.read_reuse(ws) or {}
        _ready, _why = SK.layers_only_ready(ws, nproc)
        sm = None
        timed_out = False
        if _ready:
            _t_r = _time.monotonic()
            SK.unpack(ws)
            PN.hide_meshes(ws)          # RUN-15: the kept mesh under the same private names as the dict
            with SK.stage_dict(ws, "layers"):
                lo = _sh(_mpi, "snappyHexMesh.log")
            if lo.ok or lo.timed_out or oversize or oom:
                sm = lo
                reuse = {**reuse, "path": "layers_only", "restart_s": round(_time.monotonic() - _t_r, 2)}
            else:
                # the kept mesh could not be read or extended: the whole mesh is built, as before
                stages.remove(lo)
                for pd in ws.glob("processor*"):
                    shutil.rmtree(pd, ignore_errors=True)
                reuse = {**reuse, "path": "full", "why": f"the layers-only run on the kept mesh exited {lo.rc}"}
        elif _why:
            reuse = {**reuse, "path": "full", "why": _why}
        if sm is None:
            _keep_now = SK.wants_keep(ws)
            dp = _sh("decomposePar -force", "decomposePar.log", expected=("processor0",))
            timed_out = dp.timed_out
            if dp.ok and _keep_now:
                # ONE RUN, AS ALWAYS, ITS PHASES KEPT: without -overwrite each phase's mesh lands in its own time
                # directory (written in binary, exactly as held); the snapped one is kept aside until this attempt's
                # layer verdict is known and the layered one becomes the mesh. A run split in two (layers added to a
                # read-back snapped mesh) folded cells on parts the one run meshes cleanly (00058385, ENGINEER 39)
                _key = SK.snap_key(ws)
                with SK.stage_dict(ws, "as_authored", binary=True):
                    sm = _sh(_mpi.replace(" -overwrite", ""), "snappyHexMesh.log")
                if sm.ok:
                    _promoted, kept = SK.promote_phases(ws, nproc, _key)
                    if kept:
                        reuse = {**reuse, "kept": kept}
                    if not _promoted:
                        reuse = {**reuse, "why": "the layered mesh was not where the run writes it"}
            elif dp.ok:
                sm = _sh(_mpi, "snappyHexMesh.log")
            if reuse:
                reuse.setdefault("path", "full")
        if _leak_recovery(sm):
            # RUN-14: the same case once more, on the same ranks, without the sealed-space points - a run that cannot
            # reach the leak-path writer - instead of a re-plan that writes the same points and dies the same way
            for pd in ws.glob("processor*"):
                shutil.rmtree(pd, ignore_errors=True)
            dp = _sh("decomposePar -force", "decomposePar.log", expected=("processor0",))
            timed_out = dp.timed_out
            sm = _sh(_mpi, "snappyHexMesh.log") if dp.ok else None
            leak_fault[-1]["recovered"] = bool(sm is not None and sm.ok)
            if reuse:
                reuse = {**reuse, "path": "full", "why": "made again without the sealed-space points (RUN-14)"}
        if reuse:
            SK.write_reuse(ws, reuse)
            logger.info("snappy layer reuse: %s", reuse)
        if sm is not None:
            timed_out = timed_out or sm.timed_out
            if sm.ok:
                rp = _sh("reconstructParMesh -constant -mergeTol 1e-6",
                         "reconstructParMesh.log",
                         expected=("constant/polyMesh/owner", "constant/polyMesh/boundary"))
                timed_out = timed_out or rp.timed_out
                if rp.ok:
                    _merge_class_patches()
            elif sm.timed_out and not oversize and not oom:
                # TIME-tmp1, THE KEPT PASS: stopped by its time with its snapped mesh written whole - that mesh is
                # put together and handed back (no layers, said), given KEPT_PASS_S past the stop to do it
                _log = ws / "snappyHexMesh.log"
                _kp = kept_snapped_phase(ws, _log.read_text(errors="replace") if _log.exists() else "",
                                         ranks=nproc)
                if _kp is not None:
                    wall_at = max(wall_at, _time.monotonic() + KEPT_PASS_S)
                    _t = _kp["time"]
                    _cmd = ("reconstructParMesh -constant -mergeTol 1e-6" if _t == "constant" else
                            f"reconstructParMesh -time {_t} -mergeTol 1e-6 && rm -rf constant/polyMesh && "
                            f"mv {_t}/polyMesh constant/polyMesh && rm -rf {_t}")
                    rp = _sh(_cmd, "reconstructParMesh.log", name="kept_pass", authoritative=False,
                             expected=("constant/polyMesh/owner", "constant/polyMesh/boundary"))
                    if rp.ok:
                        _merge_class_patches()
                        kept_pass.append(_kp)
                        logger.warning("snappy: stopped by its time after the snapped mesh was written - the snapped "
                                       "mesh (%d cells, no layers) is kept (%s)", _kp["cells"], RULE_KEPT_PASS)
        if not timed_out:                                   # keep the workspace / round-trip tar lean
            for pd in ws.glob("processor*"):                # (preserve processor dirs on timeout as evidence)
                shutil.rmtree(pd, ignore_errors=True)
    else:
        # PROGRESSIVE SNAPSHOTS (engines/snappy/progressive): with the deployment's switch on, the
        # serial run is invoked WITHOUT `-overwrite`, so each phase's mesh is kept in its own
        # numbered time directory and the runner can publish a frame of the castellated one while
        # snappy is still working. With the switch off this is `snappyHexMesh -overwrite`, exactly
        # as it has always been, and no branch below it runs.
        from meshpipeline.engines import snapped_keep as SK
        from meshpipeline.engines.snappy import progressive as prog
        if SK.drop(ws):
            # a serial run keeps no snapped mesh and adds no layers to one (engines/snapped_keep): the whole mesh
            SK.write_reuse(ws, {**(SK.read_reuse(ws) or {}), "path": "full", "why": "this run is serial"})
        snapshotting = prog.snapshots_enabled(nproc=nproc)
        _serial_cmd = prog.snappy_command(nproc=nproc)
        sm = _sh(_serial_cmd, "snappyHexMesh.log", expected=() if snapshotting else ("constant/polyMesh/owner",))
        if _leak_recovery(sm):
            # RUN-14: a serial run reaches the same leak-path writer; once more without the sealed-space points
            if snapshotting:
                prog.drop_time_dirs(ws)
            sm = _sh(_serial_cmd, "snappyHexMesh.log", expected=() if snapshotting else ("constant/polyMesh/owner",))
            leak_fault[-1]["recovered"] = sm.ok
        if sm.ok and snapshotting:
            # AUTHORITATIVE: the phase meshes are in `1/`, `2/`, `3/` and `constant/polyMesh` still
            # holds blockMesh's background box, which every gate downstream would read as the
            # delivered mesh. Promotion moves the last phase's mesh into place and removes the
            # intermediates; when it cannot, it removes `constant/polyMesh` so the run fails on a
            # missing mesh rather than delivering the box.
            promoted = ps.StageResult(
                name="promote_phase_mesh", command="(progressive snapshots: promote phase mesh)",
                log="snappyHexMesh.log", rc=0 if prog.promote_final_mesh(ws) else -1,
                timed_out=False, dt_s=0.0, authoritative=True,
                expected_outputs=("constant/polyMesh/owner",),
                outputs_present={"constant/polyMesh/owner":
                                 (ws / "constant" / "polyMesh" / "owner").exists()})
            stages.append(promoted)
            if promoted.ok:
                _merge_class_patches()
        elif snapshotting:
            # A run that failed or was stopped still has its intermediates on disk, and they ride
            # home in the archive (engines/return_scope: a 1M-cell polyMesh is about 42 MB and the
            # extraction ceiling is 512 MiB). The logs are the evidence of a failed phase; a second
            # copy of the mesh is not.
            prog.drop_time_dirs(ws)
        elif sm.ok:
            _merge_class_patches()

    return _finish()


__all__ = ["TIMING_FILE", "_foam_version", "_run_snappy_local", "_snappy_result", "run_snappy", "stage_timing"]
