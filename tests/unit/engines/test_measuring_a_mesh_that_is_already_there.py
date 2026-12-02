"""Measuring a mesh that is already there, without destroying it.

The plate mesh finished at 00:10:43 with every region `Mesh OK`, and the measurement after it had to
be killed for taking longer than the mesh did. With that cost fixed, re-running it needed either a
7 h re-mesh or a second copy of the call sequence that decides which band, which patch, which axis
and which cell. A second copy of that is a second source of truth for what the delivered resolution
IS, and this repo has lost time to that twice.

WHAT THIS FILE IS REALLY FOR. The first version of `--measure-only` guarded the docker stage run,
because that is the part that meshes, and it deleted a 59,058,510 cell mesh: twenty lines above the
guard the engine does `shutil.rmtree(case)`, so the case is rebuilt from scratch on every run. The
first version of this test asked whether the measurement came AFTER the guard and never asked what
came BEFORE it.

So these tests do not name one destructive operation. They enumerate every way this file can write
to the case and require all of them to sit inside the guard, because the mistake was enumerating
one and missing the rest.

This is a source-level check, which is weaker than driving the function, and it is deliberate:
`main` reads two STLs from absolute paths that exist only on a mesh box, so a behavioural test here
would test a mock of the part that matters.
"""
from pathlib import Path

ENGINE = (Path(__file__).resolve().parents[3] / "devtools" / "semiconductor"
          / "bodyfit_engine_three.py")

#: Every way this file changes the case on disk, or spends money doing it. A read-only mode has to
#: cover all of them. `rmtree` is first because it is the one that cost a mesh.
DESTRUCTIVE = (
    "shutil.rmtree(case)",
    '(case / "constant" / "triSurface").mkdir(parents=True)',
    '(case / "system").mkdir(exist_ok=True)',
    "shutil.copy(FLUID,",
    "shutil.copy(CHIP,",
    "dicts.case_skeleton()",
    "out_path.write_text(s.dict_text)",
    "docker run",
)

GUARD = 'if "--measure-only" in argv:'


def source():
    """The engine's CODE, with comment text blanked out and offsets preserved.

    The raw text will not do. The guard carries a comment explaining that the `shutil.rmtree(case)`
    below it is what cost a mesh, so a plain `.index("shutil.rmtree(case)")` finds that sentence,
    decides the rmtree is above the guard, and fails on correct code. Blanking comments with
    `tokenize` rather than splitting on "#" is the point: tokenize knows a "#" inside a string from
    a real comment, and this file's docker command is a string full of punctuation.
    """
    import tokenize

    raw = ENGINE.read_text(errors="replace")
    lines = raw.splitlines(keepends=True)
    starts = []
    pos = 0
    for line in lines:
        starts.append(pos)
        pos += len(line)
    out = list(raw)
    with ENGINE.open("rb") as fh:
        for tok in tokenize.tokenize(fh.readline):
            if tok.type == tokenize.COMMENT:
                row, col = tok.start
                begin = starts[row - 1] + col
                for i in range(begin, min(begin + len(tok.string), len(out))):
                    out[i] = " "
    blanked = "".join(out)
    assert len(blanked) == len(raw), "blanking moved the offsets"
    return blanked


def test_the_engine_devtool_is_there():
    assert ENGINE.is_file(), f"no {ENGINE}"


def test_the_flag_exists_and_says_what_it_does():
    s = source()
    assert GUARD in s, "the flag is not read"
    assert "nothing is written and nothing is run" in s, (
        "the flag must say it writes nothing, not just that it runs nothing: the version that only "
        "claimed to run nothing deleted the mesh")


def test_every_destructive_operation_sits_after_the_guard():
    # THE TEST THAT WAS MISSING. Naming only the docker run is what cost the mesh.
    s = source()
    guard = s.index(GUARD)
    for op in DESTRUCTIVE:
        assert op in s, f"{op!r} has gone from the engine, so this test is stale"
        assert s.index(op) > guard, (
            f"{op!r} runs BEFORE --measure-only is consulted, so the flag destroys the case it was "
            "asked to measure")


def test_every_destructive_operation_is_inside_the_else_branch():
    # After the guard is not enough: it has to be in the branch that --measure-only skips. A
    # dedent back to the function body puts it after the guard and still runs it.
    s = source()
    guard = s.index(GUARD)
    tail = s[guard:]
    assert "\n    else:\n" in tail, "the guard has no else branch"
    body = tail.split("\n    else:\n", 1)[1]
    for op in DESTRUCTIVE:
        assert op in body, f"{op!r} is not inside the else branch"
        # and nothing may dedent out of the else before it
        before = body[:body.index(op)]
        for line in before.splitlines():
            if line.strip() and not line.startswith("        "):
                raise AssertionError(
                    f"the else branch ends at {line!r}, which is before {op!r}")


def test_the_measurement_still_follows_the_guard():
    # --measure-only is worthless if the block it exists to reach is above it.
    s = source()
    guard = s.index(GUARD)
    for name in ("wall_position_error", "cells_across", "cell_pitch", "ROSTER"):
        assert s.index(name) > guard, f"{name} runs before the guard, so the flag cannot reach it"


def test_the_stage_list_is_still_built_before_the_guard():
    # The plan and the stage list are read-only and are needed either way. The measurement no
    # longer has a fallback cell at all: `min(plan.target_m)` was it, and quoting the plan's own
    # request as a measured cell is what made an unreadable mesh print ROSTER PASS. An
    # unmeasurable cell now refuses the across gate. Only the WRITING moved inside the branch.
    s = source()
    guard = s.index(GUARD)
    assert s.index("stages     ") < guard, "the stage list is no longer built in measure-only mode"


def test_the_case_written_line_is_inside_the_branch():
    # It claims the case was written. In measure-only mode nothing is, so saying so would be a lie
    # in the log that someone reads afterwards to work out what ran.
    s = source()
    guard = s.index(GUARD)
    assert s.index("case written from the engine's own modules") > guard


# #
# the helper, because a broken one makes every test above it vacuous
# #
def test_comment_text_is_blanked_but_code_is_not():
    blanked = source()
    raw = ENGINE.read_text(errors="replace")
    assert len(blanked) == len(raw), "offsets moved, so every index comparison above is wrong"
    # exactly one rmtree survives, and it is the real one
    assert blanked.count("shutil.rmtree(case)") == 1, (
        f"expected one rmtree in code, found {blanked.count('shutil.rmtree(case)')}: "
        "either a comment was not blanked or there is a second rmtree")
    # the raw text has more than one, which is what made the naive version fail
    assert raw.count("shutil.rmtree(case)") >= 1
    # and a string's contents are NOT blanked, or the docker check would be vacuous
    assert "docker run" in blanked
