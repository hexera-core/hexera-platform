"""Measuring a mesh that is already there.

The plate mesh finished at 00:10:43 with every region `Mesh OK`, and the measurement after it had to
be killed for taking longer than the mesh did. With that fixed, re-running it needed either a 7 h
re-mesh or a second copy of the call sequence that decides which band, which patch, which axis and
which cell. A second copy of that is a second source of truth for what the delivered resolution IS,
and this codebase has lost a day to that kind of duplication twice.

`--measure-only` therefore skips exactly one thing, the docker stage run, and lets the rest read the
case off disk as it already does.

This is a source-level check, which is weaker than driving the function, and it is deliberate:
`main` reads two STLs from absolute paths that exist only on a mesh box, so a behavioural test here
would be testing a mock of the thing that matters. What CAN be pinned, and is the thing that would
actually break, is that the docker invocation sits inside the guard rather than beside it.
"""
from pathlib import Path

ENGINE = (Path(__file__).resolve().parents[3] / "devtools" / "semiconductor"
          / "bodyfit_engine_three.py")


def source():
    return ENGINE.read_text(errors="replace")


def test_the_engine_devtool_is_there():
    assert ENGINE.is_file(), f"no {ENGINE}"


def test_the_flag_exists_and_says_what_it_does():
    s = source()
    assert '"--measure-only" in argv' in s, "the flag is not read"
    assert "--measure-only  nothing is run" in s, "the flag does not announce itself"


def test_the_docker_run_is_inside_the_guard_and_not_beside_it():
    # The whole point. If the stage run sits after the guard rather than in its else branch, then
    # --measure-only re-meshes the case it was asked to measure, over the top of a finished mesh.
    s = source()
    assert "docker run" in s, "the stage run has gone"
    guard = s.index('if "--measure-only" in argv:')
    docker = s.index("docker run")
    assert docker > guard, "the docker run happens BEFORE the guard is consulted"
    between = s[guard:docker]
    assert "\n    else:\n" in between, "the docker run is not in the guard's else branch"
    # and the else branch has to be the one that owns it: nothing may dedent back to the function
    # body between the else and the docker call.
    tail = between.split("\n    else:\n", 1)[1]
    for line in tail.splitlines():
        if line.strip():
            assert line.startswith("        "), f"dedented out of the else before docker: {line!r}"


def test_the_measurement_still_follows_the_guard():
    # --measure-only is worthless if the block it exists to reach is above it.
    s = source()
    guard = s.index('if "--measure-only" in argv:')
    for name in ("wall_position_error", "cells_across", "cell_pitch", "ROSTER"):
        assert s.index(name) > guard, f"{name} runs before the guard, so the flag cannot reach it"


def test_the_stage_list_is_still_built_so_the_dicts_match_the_case():
    # The dicts are written above the guard and are rewritten identically for the same window.
    # That is only true while they are still built from the plan rather than skipped.
    s = source()
    guard = s.index('if "--measure-only" in argv:')
    assert s.index("case written from the engine's own modules") < guard
