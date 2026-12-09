"""A body-fitted run has to come home saying which way it stopped, and has to keep its lease.

TWO WAYS A WORKING OR STUCK RUN WAS LOST, both found by a read-only audit of this bundle and both
with a peer engine next door doing it right.

A STALL CAME HOME AS THE WALL. `_run` returns -8 for a stall and -9 for the wall, and the comment
above the result dict says in capitals that both are a timeout here. But
`safe_exec.describe_native_result` sets no `stalled` key, and
`native_time.stopped_at_the_wall` is `timed_out and not result.get("stalled")` - so a HANG read as
"still working at the Cloud Run wall". RUN-5 then cited itself and ran the byte-identical stuck
case again on a VM with a 20 h wall instead of 3.83 h, and the builder was coached about mesh size
on a run that was never slow.

AND THE ONE STRETCH THAT CANNOT PRINT WAS NOT WATCHED. Everything between the last checkMesh and
the review aids runs in this process and writes no stage log: the interface measurement, the wall
position against the CAD, the conformality check, the coupled case, and `write_index` once per
region. `PROGRESS_GRACE_S` is 900 + 120 s; the wall measurement alone is priced at about 17
minutes in `_measure_region`'s own docstring, and the index pass runs over the delivered plate's
186,654,298 faces against the 999 s the peer engine measured on 71.8M. So the silent window is
provably multiples of the grace, and a correct, finished, measured mesh is killed for silence.
"""
from __future__ import annotations

import ast
import inspect

import meshpipeline.contracts.native_time as NT
import meshpipeline.engines.bodyfit.runner as R


def _result(rc: int) -> dict:
    """The dict the failed-stage branch hands back, built the way it builds it."""
    from meshpipeline.sandbox.safe_exec import NativeOutcome, describe_native_result
    return describe_native_result(
        returncode=rc, args=["snappyHexMesh", "-overwrite"], stage="snappyHexMesh",
        output="[BODYFIT] snappyHexMesh exited %d" % rc,
        outcome=NativeOutcome.timed_out if rc in (-8, -9) else None)


def test_a_stall_and_the_wall_cannot_be_told_apart_without_the_flag():
    """The mechanism, so the one line in the runner is not guarding a thing that was never true."""
    stall = _result(-8)
    assert stall.get("timed_out") is True
    assert NT.stopped_at_the_wall(stall) is True, (
        "without the flag a stall already read as a wall stop, which is the whole defect")
    stall["stalled"] = True
    assert NT.stopped_at_the_wall(stall) is False, (
        "with the flag set, RUN-5 must not re-run a stuck case on a bigger machine")


def test_the_wall_keeps_reading_as_the_wall():
    """RUN-5 is right for a run that was still working, so the fix must not suppress it."""
    wall = _result(-9)
    assert wall.get("stalled") in (None, False)
    assert NT.stopped_at_the_wall(wall) is True


def test_the_runner_sets_the_flag_on_the_stall_code_only():
    """`_run` returns -8 for a stall and -9 for the wall. Only -8 is stuck."""
    tree = ast.parse(inspect.getsource(R._run_bodyfit_local).lstrip())
    sets = [n for n in ast.walk(tree) if isinstance(n, ast.Assign)
            and any(ast.unparse(t).replace("'", '"').endswith('["stalled"]') for t in n.targets)]
    assert sets, "the runner never sets `stalled`, so a hang still buys a bigger machine"
    guards = [n for n in ast.walk(tree) if isinstance(n, ast.If)
              and any(isinstance(d, ast.Assign)
                      and any(ast.unparse(t).replace("'", '"').endswith('["stalled"]')
                              for t in d.targets)
                      for d in ast.walk(n))]
    assert guards, "`stalled` is set unconditionally, which would suppress RUN-5 on a wall stop"
    assert any("-8" in ast.unparse(g.test) for g in guards), (
        "the flag is not keyed on the stall code: " + "; ".join(ast.unparse(g.test)
                                                                for g in guards))


def _with_watches(fn):
    """Every `with watching_progress(...)` in `fn`, as (phase source, the calls it contains)."""
    tree = ast.parse(inspect.getsource(fn).lstrip())
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            call = item.context_expr
            if isinstance(call, ast.Call) and ast.unparse(call.func).endswith("watching_progress"):
                inner = {ast.unparse(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)}
                out.append((ast.unparse(call), inner))
    return out


def test_the_measurement_runs_inside_a_progress_watch():
    """`_measure_region` and `conformality` print nothing and are priced at about 17 minutes."""
    watched = _with_watches(R._run_bodyfit_local)
    assert watched, "nothing in the body-fitted run is watched for progress"
    assert any("_measure_region" in inner for _, inner in watched), (
        "the measurement is outside every watch: " + str([w for w, _ in watched]))
    assert any("conformality" in inner for _, inner in watched)


def test_the_boundary_index_runs_inside_a_watch_that_sees_its_sidecars():
    """`write_index` is one numpy pass that prints nothing and writes its sidecar at the end, so
    the files appearing are the only sign it gives: they have to be the watch's output sign."""
    watched = _with_watches(R._run_bodyfit_local)
    holding = [w for w, inner in watched if "write_index" in inner]
    assert holding, "the index pass is outside every watch, which is where the lease was lost"
    assert any("watch_paths" in w for w in holding), (
        "the index watch hands it no output sign, so a region finishing does not count as "
        "progress: " + str(holding))
    assert any("INDEX_DIRNAME" in w for w in holding), str(holding)


def test_the_two_phases_are_named_once_and_not_borrowed():
    """The engine contract forbids reaching into cfmesh_conjugate, so the phase names are declared
    here. They match its log names on purpose, so an operator reads the same files either way."""
    assert R.MEASURE_PHASE and R.INDEX_PHASE
    assert R.INDEX_PHASE == "boundary_index"
    src = inspect.getsource(R)
    assert "from meshpipeline.engines.cfmesh_conjugate" not in src
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            where = getattr(node, "module", "") or ""
            names = [a.name for a in node.names]
            assert "cfmesh_conjugate" not in where, where
            assert not any("cfmesh_conjugate" in n for n in names), names
