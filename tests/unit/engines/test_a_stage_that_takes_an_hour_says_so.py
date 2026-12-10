"""A body-fitted stage has to say how long it took, or the mesh cannot be made faster.

Corintis require the mesh in UNDER AN HOUR, two hours absolute. Job e98d484a built the plate
body-fitted and correctly - 69,313,632 cells, conformal to 1.96e-17 m, "Mesh OK." on both
regions - in 17,998 s of VM time, which is 5.0 h and 2.5x over the ceiling.

Across those 23 stages the report carried name, argv, rc and log, and no clock on any of them. So
the only way to learn where the five hours went was to watch a SECOND run from the outside and
infer it from resident memory, which bounds the 8 refinement passes at about 45 min and leaves the
snap and what follows holding at least 4.2 h - a bound, not a measurement, and the run it came
from was cancelled before it finished. One float a stage replaces that with the number.
"""
from __future__ import annotations

import ast
import inspect

import meshpipeline.engines.bodyfit.runner as R


def _loop_source() -> ast.AST:
    return ast.parse(inspect.getsource(R._run_bodyfit_local).lstrip())


def _stage_record_keys(tree: ast.AST) -> list[set[str]]:
    """Every dict literal in the function that looks like a stage record."""
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        keys = {k.value for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)}
        if {"name", "argv", "rc"} <= keys:
            out.append(keys)
    return out


def test_every_stage_record_carries_its_own_seconds():
    records = _stage_record_keys(_loop_source())
    assert records, "no stage record found in the runner, so this test is not reading the loop"
    for keys in records:
        assert "seconds" in keys, (
            f"a stage record with no clock on it is why a 5.0 h mesh had to be timed "
            f"from outside the process: {sorted(keys)}")


def test_the_seconds_are_clocked_inside_the_stage_loop():
    """Bracketing the stage, with a MONOTONIC clock, and not reusing the run's overall timer.

    The function already read `time.monotonic` twice for its own duration before any of this, so
    counting reads across the whole function says nothing - the reads have to be in the loop that
    runs the stages, on both sides of it.
    """
    loop = None
    for node in ast.walk(_loop_source()):
        if (isinstance(node, ast.For) and isinstance(node.target, ast.Name)
                and node.target.id == "st"):
            loop = node
    assert loop is not None, "the `for st in chain` loop was not found"
    monotonic = [n for n in ast.walk(loop)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "monotonic"]
    assert len(monotonic) >= 2, (
        f"a stage duration needs the clock read on both sides of the stage, inside the "
        f"loop; found {len(monotonic)} read(s) there")


def test_the_report_opens_a_place_to_collect_them():
    """`exits` maps stage -> rc and is read by the gates; `seconds` is its sibling, so one
    lookup gives a reader the cost of the stage it is judging."""
    tree = _loop_source()
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            if {"plan", "stages", "exits"} <= keys:
                assert "seconds" in keys, (
                    f"the report has no seconds map beside exits: {sorted(keys)}")
                return
    raise AssertionError("the report dict was not found, so this test is not reading the runner")
