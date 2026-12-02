# Responsibility: Prove every measurement stage in the bodyfit three-region driver reports that it ENDED, with a real elapsed time.
# Owns: devtools/semiconductor/bodyfit_engine_three.py's stage timing - the start/end pairing, the monotonic clock, and the report of whether the wall measurement's pool ran.
# Boundaries: the driver's own output. What the measurements MEASURE is test_an_unmeasured_cell_is_not_a_verdict_and_a_fail_is_not_an_exit_0's business, and measure.py's readers are their own tests'.
"""A stage that starts must report that it ended.

WHAT THIS COST, measured on 2026-12-02. The driver printed

    wall       measuring 4,434,103 faces against the CAD on 16 physical core(s)

and then printed nothing at all until every measurement below it had finished. System load sat at
1.00 for 35 minutes after that line, which was read as the 16-worker pool having silently failed,
and 45 minutes went into experiments on a pool that was working perfectly. The pool had FINISHED.
What was single-threaded was the NEXT stage, the root-mesh pitch, which printed no line of its own
at all.

So a long stage that announces its start and not its end is indistinguishable from a stalled one,
and that ambiguity is the whole cost. Nothing about the mesh was wrong and nothing about the pool
was wrong.

THESE TESTS ASSERT THE PROPERTY AND NOT THE WORDING. An end line is recognised by its SHAPE - it
leads with an elapsed figure in seconds - and never by a phrase, so "done in" may be renamed
without touching this file. What is pinned: that every stage pairs up, that the figure comes off a
monotonic clock, that a stage which RAISES still reports that it ended instead of leaving its start
line dangling, that the stage whose silence caused the confusion says on its start line what makes
it expensive, and that a wall measurement which fell back to one core says so.

HOW THEY RUN. `main` is driven for real over the tiny case and the fakes that
`test_an_unmeasured_cell_is_not_a_verdict_and_a_fail_is_not_an_exit_0` already builds, imported
rather than copied: a second copy of those fakes would be a second definition of what a good mesh
is, and this repo has lost time to a second source of truth twice.
"""
import ast
import itertools
import re
from pathlib import Path

import pytest

from test_an_unmeasured_cell_is_not_a_verdict_and_a_fail_is_not_an_exit_0 import (  # noqa: F401
    _case,
    _drive,
    engine,
)

ENGINE = (Path(__file__).resolve().parents[3] / "devtools" / "semiconductor"
          / "bodyfit_engine_three.py")

#: The label column: ten characters, then one space, then the content. Every line the driver prints
#: is in this shape, and the stage lines had to stay in it rather than inventing a second format.
COL = 10

#: AN END LINE LEADS WITH ITS ELAPSED TIME. That is the property - a stage reports how long it took
#: - and the shape is what is matched, not the verb in front of it: one word, optionally two, then
#: a number of seconds. A start line cannot match it, because no start line leads with a number.
ELAPSED = re.compile(r"^\w+(?: \w+)? (\d+\.\d+) s\b")

#: The class the driver times its stages with, and the labels it prints them under. Labels, not
#: sentences: nothing here asserts what a stage SAYS.
STAGE_CLASS = "_Stage"
STAGE_LABELS = ("surfaces", "patch", "cad", "wall", "across", "pitch", "areas", "conformal")

#: The plate's own root mesh, so the expense the start line quotes is the one that was measured:
#: 59,058,510 cells, 177,175,530 internal faces, 4,434,103 of them on the interface patch.
ROOT_INTERNAL_FACES = 177_175_530
ROOT_BOUNDARY_FACES = 4_434_103

#: The plate's `faces` file and what parsing it peaks at, as this tree states them: roughly 6.9 GB,
#: and about 99 GB - which `measure.cell_from_patch_areas` and the driver's own cross-check both
#: say in words.
PLATE_FACES_BYTES = 6.9e9
#: 6.9e9 bytes of `faces` at the measured 14.598x is 100.7 GB. The tree's prose says "about
#: 99 GB" in two places, which is the same claim at the precision "about" carries, and the
#: test below asserts they agree to 5% rather than to the digit so that one of them moving by a
#: rounding does not read as a contradiction.
PLATE_PEAK_GB = 101

#: What the tree's prose rounds it to.
PLATE_PEAK_GB_PROSE = 99

#: The two rates. 5,581,206 faces/s is what `measure.FACE_BLOCK`'s sweep records for the block this
#: tree ships. THIS IS THE WHOLE CHAIN, not `face_geometry` alone: `read_faces` plus
#: `face_geometry` plus `read_points` over 16,792,444 internal faces in 29.711 s, measured in WSL
#: on `runs/corintis_straight_baseline_100um-2across`. The geometry-only rate is about ten times
#: this and pricing the walk with it understates the walk by that factor, which is the mistake
#: this constant was carrying. 20,000 faces/s is the per-face Python loop that is NOT in this tree.
ROOT_CHAIN_FACES_PER_S = 565_193.0
OLD_LOOP_FACES_PER_S = 20_000.0
SHIPPED_ROW = "<- shipped"

#: How the driver imports `measure`, which is what the net below follows.
MEASURE_ALIAS = "M"

#: The calls into `measure` that are NOT measurements, each with the reason it needs no stage.
#: Anything else read off that module has to be inside one.
CHEAP = {
    "read_boundary": "the `boundary` file alone, which is small by design and is what makes the "
                     "pitch stage's start line printable BEFORE the walk it prices",
    "default_workers": "two reads of /proc/cpuinfo, and it is what the wall stage's own start "
                       "line reports asking for",
}

_FOAM = """FoamFile
{
    version     2.0;
    format      ascii;
    class       %s;
    note        "written by the test, headers only";
    location    "constant/polyMesh";
    object      %s;
}

"""


def _stage_lines(out: str) -> dict[str, list[str]]:
    """{label: [content, ...]} for the stage labels only, in the order they were printed.

    Continuation lines carry a blank label and are not stage lines, so they cannot be mistaken for
    either half of a pair.
    """
    seen: dict[str, list[str]] = {}
    for line in out.splitlines():
        if len(line) <= COL or line[COL] != " ":
            continue
        label = line[:COL].strip()
        if label in STAGE_LABELS:
            seen.setdefault(label, []).append(line[COL + 1:])
    return seen


def _under(out: str, label: str) -> list[str]:
    """The continuation lines printed directly under `label`'s end line."""
    lines = out.splitlines()
    for i, line in enumerate(lines):
        if (len(line) > COL and line[:COL].strip() == label
                and ELAPSED.match(line[COL + 1:])):
            tail = []
            for nxt in lines[i + 1:]:
                if len(nxt) > COL and not nxt[:COL].strip():
                    tail.append(nxt[COL + 1:])
                else:
                    break
            return tail
    return []


def _root_headers(case: Path, *, total: int, boundary: int) -> None:
    """A root polyMesh that DECLARES its face counts and carries no mesh.

    The start line may only read the headers: on the plate, parsing that file peaks at about 99 GB,
    which is what the line exists to warn about. So a case with nothing but the two declarations is
    exactly the input the line is built to read, and if it ever starts reading the mesh this
    fixture stops working.
    """
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)
    (pm / "faces").write_text(_FOAM % ("faceList", "faces") + f"{total}\n(\n", encoding="utf-8")
    (pm / "boundary").write_text(
        _FOAM % ("polyBoundaryMesh", "boundary")
        + "1\n(\n    fluid_to_solid\n    {\n        type            wall;\n"
        + f"        nFaces          {boundary};\n        startFace       {total - boundary};\n"
        + "    }\n)\n", encoding="utf-8")


def _clean(engine, monkeypatch, tmp_path, *, root: bool = False, **kw):
    """A complete clean case, measured. Every gate passes, so nothing below is vacuous.

    `root=True` adds the plate's own root-mesh HEADERS, which is what the pitch stage prices itself
    off. Without them that stage can read no count and says so instead.

    `measure.last_parallel_fallback` is pinned to None because it is a MODULE GLOBAL that the real
    `distance_to_surface` sets and clears: another test in the same process can leave a reading in
    it, and these tests would then be measuring the order pytest happened to run in.
    """
    monkeypatch.setattr(engine.M, "last_parallel_fallback", lambda: None, raising=False)
    case = _case(tmp_path)
    if root:
        _root_headers(case, total=ROOT_INTERNAL_FACES + ROOT_BOUNDARY_FACES,
                      boundary=ROOT_BOUNDARY_FACES)
    kw.setdefault("pitch_m", 8.3858e-6)
    kw.setdefault("position_m", 1.0e-9)
    # A THREE-AXIS CELL, because `gate_position`'s per-axis arm compares each axis's wall error
    # against that axis's own cell and refuses when it has none. The shared fake leaves
    # `cell_from_patch_areas` real, and the real one refuses on this fixture's x-normal-only patch,
    # so without this every "clean" case failed the wall-position gate and the driver exited 1 -
    # which made this helper's promise that every gate passes untrue.
    kw.setdefault("areas_cell", 8.3858e-6)
    return _drive(engine, monkeypatch, case, **kw)


# ----------------------------------------------- ONE: every start has an end
def test_every_stage_that_starts_reports_that_it_ended(engine, monkeypatch, tmp_path, capsys):
    rc = _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    assert rc == 0, f"the clean fixture no longer passes, so this test is vacuous:\n{out}"
    seen = _stage_lines(out)
    missing = [s for s in STAGE_LABELS if s not in seen]
    assert not missing, (
        f"{missing} printed nothing at all on a complete clean case, so this test is not watching "
        f"the stages it was written for:\n{out}")
    for label, lines in sorted(seen.items()):
        ends = [ln for ln in lines if ELAPSED.match(ln)]
        starts = [ln for ln in lines if not ELAPSED.match(ln)]
        assert starts, f"{label} printed an end line and no start line: {lines}"
        assert len(starts) == len(ends), (
            f"{label} printed {len(starts)} start line(s) and {len(ends)} end line(s). A stage "
            f"that announces its start and not its end is indistinguishable from a stalled one, "
            f"which is what cost 45 minutes on 2026-12-02:\n" + "\n".join(lines))


def test_the_wall_stage_is_the_one_this_was_written_for(engine, monkeypatch, tmp_path, capsys):
    """The exact line that was left dangling, pinned on its own.

    Without this, "every stage pairs up" could be satisfied by a driver that stopped printing the
    start line, which is the other way to make the two halves match and the opposite of the fix.
    """
    _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    wall = _stage_lines(out).get("wall", [])
    assert len(wall) == 2, f"the wall stage printed {len(wall)} line(s): {wall}"
    assert "measuring" in wall[0] and "faces against the CAD" in wall[0], (
        "the start line no longer says what it is measuring")
    assert ELAPSED.match(wall[1]), (
        f"the wall stage still does not report that it ended; its second line is {wall[1]!r}")


def _stage_builds(tree):
    """Every construction of the timing helper, however it is spelled.

    A bare `ast.Name` is not the only way to build one: `engine._Stage(...)` is an attribute, and
    `S = _Stage` then `S(...)` is an alias. A net that is stepped around by writing the same thing
    differently is not a net, so both are matched here.
    """
    alias = {STAGE_CLASS}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Name) and n.value.id in alias:
            alias |= {t.id for t in n.targets if isinstance(t, ast.Name)}
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)
            and (getattr(n.func, "id", None) in alias
                 or getattr(n.func, "attr", None) == STAGE_CLASS)]


def _timed(tree):
    """`id()` of every node lexically inside the body of a `with <the timing helper>(...)`."""
    builds = {id(n) for n in _stage_builds(tree)}
    inside: set[int] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.With) and any(isinstance(it.context_expr, ast.Call)
                                           and id(it.context_expr) in builds for it in n.items):
            for stmt in n.body:
                inside |= {id(sub) for sub in ast.walk(stmt)}
    return inside


def test_no_stage_is_opened_outside_a_with_block():
    """Every stage that IS built is entered with `with`, which is what guarantees its end line.

    A NARROW CLAIM, deliberately. It says nothing about a measurement added with no stage around
    it at all - counting constructions of the helper cannot - and that is
    `test_every_expensive_measurement_the_driver_makes_is_inside_a_timed_stage`'s job.

    Constructed and called plainly, the helper prints nothing and times nothing. Entered with
    `with`, the end line is printed by `__exit__` on every path out of the body, a raise included.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    built = _stage_builds(tree)
    assert len(built) >= len(STAGE_LABELS), (
        f"{len(built)} construction(s) of {STAGE_CLASS} in {ENGINE.name} against the "
        f"{len(STAGE_LABELS)} labels this file watches, so some of those stages are no longer "
        f"built here at all")
    labels = {n.args[0].value for n in built if n.args and isinstance(n.args[0], ast.Constant)}
    assert set(STAGE_LABELS) <= labels, (
        f"these stage labels are not constructed anywhere in the driver: "
        f"{sorted(set(STAGE_LABELS) - labels)}")
    timed = _timed(tree)
    entered = {id(item.context_expr) for n in ast.walk(tree) if isinstance(n, ast.With)
               for item in n.items if isinstance(item.context_expr, ast.Call)}
    loose = [n.lineno for n in built if id(n) not in entered]
    assert not loose, (
        f"a stage is built outside a `with` at line(s) {loose}, so nothing prints its end line")
    assert timed, "no node is inside a timed stage, so the net below is watching nothing"


def test_every_expensive_measurement_the_driver_makes_is_inside_a_timed_stage():
    """THE PROPERTY the eight stage labels only sample.

    Measured on this file's first structural test: it collected constructions of `_Stage` and
    checked the ones it found were entered with `with`, so a tenth expensive measurement with no
    `_Stage` anywhere near it passed every test here. Pinning the stages that exist says nothing
    about the one somebody adds.

    So the net is on the CALLS. Everything this driver reads off a mesh, a surface or a patch goes
    through `measure`, so "every expensive measurement is timed" is "every call into `measure` is
    inside a timed stage", and the only way out is to be named in `CHEAP` with the reason.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    timed = _timed(tree)
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and getattr(n.func.value, "id", None) == MEASURE_ALIAS]
    assert len(calls) >= len(STAGE_LABELS), (
        f"{len(calls)} call(s) into `{MEASURE_ALIAS}` in {ENGINE.name}, fewer than the "
        f"{len(STAGE_LABELS)} stages this file watches, so this net has lost its subject")
    loose = sorted({(n.func.attr, n.lineno) for n in calls
                    if n.func.attr not in CHEAP and id(n) not in timed})
    assert not loose, (
        f"{loose} reads `{MEASURE_ALIAS}` outside every timed stage. Either put the call in a "
        f"`_Stage`, or name it in this file's CHEAP with the reason it costs nothing - a "
        f"measurement with no stage around it is the 35 minutes of load 1.00 again")
    stale = sorted(set(CHEAP) - {n.func.attr for n in calls})
    assert not stale, f"CHEAP still exempts {stale}, which this driver no longer calls"


def test_the_finding_is_handed_the_measurements_own_return():
    """The call site passes `err`, which is where the fallback record actually lives.

    `measure.wall_position_error` reads `last_parallel_fallback()` inside itself, immediately after
    the call it describes, and returns it as `parallel_fallback`. The driver used to ignore that
    and read the module global instead - the same record one call later, which is a second source
    of truth and the weaker one. What this pins is that the value handed to `_pool_finding` is the
    name the wall measurement was assigned to; `_pool_finding`'s own preference is driven by
    `test_the_fallback_the_measurement_returned_beats_the_module_global`.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    measured = [t.id for n in ast.walk(tree) if isinstance(n, ast.Assign)
                for t in n.targets if isinstance(t, ast.Name)
                if isinstance(n.value, ast.Call)
                and getattr(n.value.func, "attr", "") == "wall_position_error"]
    assert len(measured) == 1, (
        f"the wall measurement is assigned to {measured}; one name is what this test can follow")
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", "") == "_pool_finding"]
    assert len(calls) == 1, f"{len(calls)} call(s) to _pool_finding in {ENGINE.name}"
    args = [getattr(a, "id", None) for a in calls[0].args]
    assert measured[0] in args, (
        f"_pool_finding is called with {args}, which does not include {measured[0]!r} - the "
        f"record the measurement itself returned. A module global read afterwards is the same "
        f"answer from a weaker place")


def test_the_timing_lives_in_one_helper_and_not_at_every_call_site():
    # One helper, so a stage cannot be added with half the reporting. The clock is read exactly
    # twice, both times inside the helper: once going in and once coming out.
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    helper = [n for n in ast.walk(tree)
              if isinstance(n, ast.ClassDef) and n.name == STAGE_CLASS]
    assert len(helper) == 1, f"{len(helper)} class(es) named {STAGE_CLASS} in {ENGINE.name}"
    inside = {id(n) for n in ast.walk(helper[0])}
    reads = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_now"]
    assert len(reads) == 2, (
        f"the clock is read {len(reads)} time(s); two is a stage's start and its end, and a third "
        f"is timing code at a call site that the helper should be doing")
    loose = [n.lineno for n in reads if id(n) not in inside]
    assert not loose, (
        f"the clock is read outside {STAGE_CLASS} at line(s) {loose}, so a stage is timing itself")


# ----------------------------------------------- TWO: the clock is monotonic
def test_the_elapsed_figure_comes_from_a_monotonic_clock(engine, monkeypatch, tmp_path, capsys):
    """Driven: the clock the stages read is the one this test moves.

    `_now` is the driver's only clock. Replaced with a counter that adds exactly 7.5 s per call,
    every stage - which reads it once going in and once coming out - must report 7.5 s. A stage
    timing itself off the time of day would report the real elapsed time of a run that takes
    milliseconds, which rounds to 0.0 s, and a stage reporting a constant would not move with it.
    """
    tick = itertools.count()
    monkeypatch.setattr(engine, "_now", lambda: 7.5 * next(tick))
    _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    figures = [ELAPSED.match(ln).group(1)
               for lines in _stage_lines(out).values() for ln in lines if ELAPSED.match(ln)]
    assert len(figures) >= len(STAGE_LABELS), f"only {len(figures)} end line(s) were found:\n{out}"
    assert set(figures) == {"7.5"}, (
        f"the stages reported {sorted(set(figures))} where the clock this test moved advanced by "
        f"7.5 s across each one, so the elapsed figure is not coming off `_now`:\n{out}")


def test_the_only_clock_in_the_driver_is_the_monotonic_one():
    """CLOCK_MONOTONIC and not the time of day, read off the CODE and not off the prose.

    A plain `"time.time(" not in source` fails on correct code here, because `_now`'s own docstring
    explains that the time of day steps when ntp corrects it and an elapsed figure taken off it
    comes out negative or an hour long. The parse is the point: what `time` is read FOR.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    read = {n.attr for n in ast.walk(tree)
            if isinstance(n, ast.Attribute) and getattr(n.value, "id", "") == "time"}
    assert read == {"monotonic"}, (
        f"the driver reads {sorted(read)} off `time`; every elapsed figure it prints must come off "
        f"the monotonic clock and nothing else")
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
                for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree)
                 if isinstance(n, ast.ImportFrom) and n.module}
    assert not {"datetime", "calendar"} & imported, (
        f"the driver imports {sorted({'datetime', 'calendar'} & imported)}, which can only be a "
        f"wall-clock time of day")


# ----------------------------------------------- THREE: a stage that raises still ends
def test_a_stage_that_raises_still_reports_that_it_ended(engine, monkeypatch, tmp_path, capsys):
    """A traceback under a dangling start line reads exactly like a stall, which is the defect.

    `cell_from_patch_areas` is the one measurement the shared fake leaves real, so making it raise
    reaches the stage without the fixture fighting over it.
    """
    def boom(p, **kw):
        raise RuntimeError("FORCED BY THE TEST: the patch areas could not be solved")

    monkeypatch.setattr(engine.M, "cell_from_patch_areas", boom, raising=False)
    # `areas_cell=-1.0` leaves the real function in place so the `boom` above survives: `_clean`
    # otherwise replaces it with a fake that answers, and this test would then be driving a
    # measurement that cannot raise.
    with pytest.raises(RuntimeError):
        _clean(engine, monkeypatch, tmp_path, areas_cell=-1.0)
    out = capsys.readouterr().out
    areas = _stage_lines(out).get("areas", [])
    assert len(areas) == 2, (
        f"the stage that raised printed {len(areas)} line(s), so its start line is dangling and "
        f"the run looks stalled rather than failed:\n{out}")
    assert ELAPSED.match(areas[1]), f"the end line does not report how long it took: {areas[1]!r}"
    assert "RuntimeError" in areas[1] and "FORCED BY THE TEST" in areas[1], (
        f"the end line does not say what the stage failed with: {areas[1]!r}")


# ----------------------------------------------- FOUR: the start line says what it will cost
def test_the_root_mesh_stage_says_what_makes_it_expensive(engine, monkeypatch, tmp_path, capsys):
    """THE LINE WHOSE ABSENCE CAUSED THE CONFUSION, so it carries the cost before paying it.

    TWO FACTS, and they are not the two this line used to carry. The stage is still SINGLE-THREADED
    - `cell_pitch` -> `internal_faces` -> `face_geometry` forks nothing, so a load average of 1.00
    under it is the reading to expect - but what BINDS it is no longer time. `face_geometry` is
    vectorised now, but the CHAIN is four fifths parse: `measure.internal_faces` measures
    read_faces 23.761 s, face_geometry 3.330 s and read_points 2.621 s over 16,792,444 internal
    faces, so 565,193 faces/s and about 5.2 minutes for the plate's 177,175,530. What the plate
    cannot afford is the MEMORY: the parse peaks at a measured 14.598x the `faces` file, and the
    plate's roughly 6.9 GB file is therefore about 101 GB on a 15 GB box.

    So "about 2.5 h at the measured 20,000 faces/s" is the OLD per-face Python loop's price, and
    that loop is not in this tree. A start line quoting it prices a reader nobody runs.
    """
    _clean(engine, monkeypatch, tmp_path, root=True)
    out = capsys.readouterr().out
    pitch = _stage_lines(out).get("pitch", [])
    assert len(pitch) == 2, f"the root-mesh stage printed {len(pitch)} line(s): {pitch}"
    assert "SINGLE-THREADED" in pitch[0], (
        f"the start line does not say the walk is single-threaded, which is the fact that made the "
        f"load average of 1.00 look like a failed pool: {pitch[0]!r}")
    assert f"{ROOT_INTERNAL_FACES:,}" in pitch[0], (
        f"the start line does not say how many faces it is about to walk: {pitch[0]!r}")
    assert "MEMORY" in pitch[0] and f"{engine.PARSE_PEAK_PER_FACES_BYTE:.2f}x" in pitch[0], (
        f"the start line does not name the constraint that actually binds this stage, nor the "
        f"measured ratio it comes from: {pitch[0]!r}")
    assert f"{ROOT_CHAIN_FACES_PER_S:,.0f} faces/s" in pitch[0], (
        f"the start line does not price the walk at the rate this tree records for the reader it "
        f"calls: {pitch[0]!r}")
    assert f"{OLD_LOOP_FACES_PER_S:,.0f} faces/s" not in pitch[0] and "2.5 h" not in pitch[0], (
        f"the start line still prices the walk at the per-face loop's rate, which is not the "
        f"reader this driver calls: {pitch[0]!r}")


def test_a_root_mesh_whose_face_count_cannot_be_read_still_says_it_is_single_threaded(
        engine, monkeypatch, tmp_path, capsys):
    # The fixture case has no root mesh at all. A count it cannot read is not a reason to go quiet:
    # the expensive, single-threaded fact is still the one the reader needs.
    _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    pitch = _stage_lines(out).get("pitch", [])
    assert len(pitch) == 2, f"the root-mesh stage printed {len(pitch)} line(s): {pitch}"
    assert "SINGLE-THREADED" in pitch[0], pitch[0]
    assert "could not be read" in pitch[0] and "faces" in pitch[0], (
        f"the start line neither quotes a face count nor says why it has none: {pitch[0]!r}")


def test_the_stage_lines_stay_in_the_files_own_two_column_format(engine, monkeypatch, tmp_path,
                                                                 capsys):
    # Not a second output format. The label sits in the same ten-character column every other line
    # in this driver uses, so one `cut -c1-10` reads the whole run.
    _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    rows = [ln for ln in out.splitlines() if len(ln) > COL and ln[:COL].strip() in STAGE_LABELS]
    assert len(rows) >= 2 * len(STAGE_LABELS), f"only {len(rows)} stage line(s) were printed"
    for line in rows:
        label = line[:COL].strip()
        assert line[:COL] == f"{label:<{COL}}", f"the label column is not ten wide: {line!r}"
        assert line[COL] == " " and line[COL + 1] != " ", (
            f"the content does not start at column {COL + 2}: {line!r}")


# ----------------------------------------------- FIVE: a pool that did not run says so
def test_the_wall_stage_says_its_pool_did_not_run(engine, monkeypatch, tmp_path, capsys):
    """A fallback from the pool to one core is reported, not left to be read off the load average.

    Reading it off the load average is what was done on 2026-12-02 and it was wrong twice over: the
    pool had finished, and the 1.00 belonged to the stage after it.

    THE EVIDENCE IS CHILD CPU TIME. `os.times()` counts a reaped child's CPU, and the parallel path
    solves its chunks in child processes and joins them, so a pool that ran leaves child CPU well
    above the wall time and a fallback leaves exactly none. How far above is NOT the worker count -
    measured on a real 16-worker run, 13.87 s of child CPU over 4.68 s of wall, 2.97x. Here the
    fakes fork nothing, so there is none at all, and the stage is held open long enough for that to
    mean something.
    """
    tick = itertools.count()
    monkeypatch.setattr(engine.M, "default_workers", lambda: 16)
    monkeypatch.setattr(engine, "_now", lambda: 7.5 * next(tick))
    _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    said = _under(out, "wall")
    assert said, f"the wall stage reported nothing about the 16 workers it asked for:\n{out}"
    assert "SERIAL" in said[0], (
        f"a measurement that did not reach its pool did not say so, which is the 35 minutes of "
        f"load 1.00 all over again: {said[0]!r}")
    assert "16" in said[0], f"the finding does not say how many workers were asked for: {said[0]!r}"


def test_a_wall_stage_that_did_reach_its_pool_is_not_reported_as_serial(engine, monkeypatch,
                                                                        tmp_path, capsys):
    # The other side, or "say SERIAL" could be implemented as "always say SERIAL" and the test
    # above would still pass. 100 s of child CPU over a 7.5 s stage is a pool that ran.
    tick, cpu = itertools.count(), itertools.count()
    monkeypatch.setattr(engine.M, "default_workers", lambda: 16)
    monkeypatch.setattr(engine, "_now", lambda: 7.5 * next(tick))
    monkeypatch.setattr(engine, "_cpu", lambda: (0.0, 100.0 * next(cpu)))
    _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    said = _under(out, "wall")
    assert said, f"the wall stage reported nothing about its pool:\n{out}"
    assert "SERIAL" not in said[0], (
        f"a stage with 100.0 s of child CPU over 7.5 s of wall was reported as serial: {said[0]!r}")
    assert "100.0 s of child CPU" in said[0], (
        f"the finding does not carry the evidence it was reached on: {said[0]!r}")


def test_a_stage_too_short_to_judge_claims_nothing_about_its_pool(engine, monkeypatch, tmp_path,
                                                                  capsys):
    # The fakes return instantly, so the real run of this stage is microseconds. A microsecond
    # stage says nothing about whether a worker was scheduled, and claiming SERIAL off it would be
    # a measurement nobody made.
    monkeypatch.setattr(engine.M, "default_workers", lambda: 16)
    _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    said = _under(out, "wall")
    assert said, f"the wall stage reported nothing about its pool:\n{out}"
    assert "SERIAL" not in said[0], f"a microsecond stage was called a fallback: {said[0]!r}"
    assert "too short" in said[0], said[0]


def test_the_measurements_own_fallback_reason_wins_over_the_arithmetic(engine, monkeypatch):
    """`measure.last_parallel_fallback` is the authority when it has a reading, and it is read.

    Only it can tell "no fork" from "no /dev/shm in the container" from "one chunk, so a pool was
    pointless", and those are different problems. So a reading from it is printed even when the CPU
    evidence here would have said the pool ran, because a measurement beats an inference.

    And no reading is NOT evidence that a pool ran: the same None comes back when no measurement
    was taken at all, so the claim is left to the child CPU below.
    """
    stage = engine._Stage("wall", "x")
    stage.elapsed, stage.cpu_children = 220.4, 3480.1   # CPU evidence that a pool DID run
    monkeypatch.setattr(engine.M, engine.FALLBACK_READER,
                        lambda: {"reason": "a pool could not be started",
                                 "error": "OSError", "message": "no /dev/shm in the container",
                                 "workers": 16, "chunks": 222},
                        raising=False)
    got = engine._pool_finding(stage, 16)
    assert "SERIAL" in got, f"the measurement said it fell back and the driver did not: {got!r}"
    assert "a pool could not be started" in got and "no /dev/shm" in got, (
        f"the reason the measurement recorded is not in the output: {got!r}")
    monkeypatch.setattr(engine.M, engine.FALLBACK_READER, lambda: None, raising=False)
    quiet = engine._pool_finding(stage, 16)
    assert "SERIAL" not in quiet and "the pool ran" in quiet, (
        f"with no fallback recorded and 3,480.1 s of child CPU over 220.4 s of wall, the pool "
        f"ran: {quiet!r}")


def test_a_measure_without_the_reader_still_reports_the_fallback_it_can_measure(engine,
                                                                                monkeypatch):
    # The driver has to keep running against a `measure` that predates the reader, and the whole
    # point of the finding is that it works on the run in front of you. 0.0 s of child CPU over a
    # 220.4 s stage is a measurement, with or without the module's own report.
    monkeypatch.delattr(engine.M, engine.FALLBACK_READER, raising=False)
    stage = engine._Stage("wall", "x")
    stage.elapsed, stage.cpu_children = 220.4, 0.0
    got = engine._pool_finding(stage, 16)
    assert "SERIAL" in got and "0.0 s of child CPU" in got, got
    stage.cpu_children = 3480.1
    assert "the pool ran" in engine._pool_finding(stage, 16)


# ----------------------------------------------- SIX: the end line's rate is a rate, or absent
def test_a_stage_too_short_to_time_reports_its_count_and_not_a_rate(engine, monkeypatch, capsys):
    """MEASURED on the engine's own 4-face fixture patch: dividing 21,708,529 interface faces by a
    32 microsecond stage printed `668,983,950,555 faces/s`, which is not a number anybody can use.

    It belongs here because it is on the END LINE, the line this file exists about, and a reader
    who has just been told a stage is expensive reads its rate off that line. The COUNT still
    prints: how much the stage got through is a measurement either way, and only the rate is the
    clock's resolution being reported as a speed.
    """
    ticks = iter([0.0, 32.0e-6])
    monkeypatch.setattr(engine, "_now", lambda: next(ticks))
    with engine._Stage("wall", "measuring 21,708,529 faces against the CAD") as stg:
        stg.count(21_708_529, "faces")
    end = [ln for ln in capsys.readouterr().out.splitlines()
           if ln[:COL].strip() == "wall" and ELAPSED.match(ln[COL + 1:])]
    assert len(end) == 1, f"the stage printed {len(end)} end line(s), not one"
    assert "21,708,529 faces" in end[0], (
        f"the end line dropped the count, which is a measurement: {end[0]!r}")
    assert "/s" not in end[0], (
        f"a 32 microsecond stage quoted a rate off a clock that cannot resolve it: {end[0]!r}")


def test_a_stage_long_enough_to_time_does_quote_its_rate(engine, monkeypatch, capsys):
    # The other side, or the floor above could be satisfied by never printing a rate at all, which
    # loses the figure that makes a long stage readable. 10.0 s is a hundred times RATE_MIN_S, so
    # the figure is the clock's answer and not its resolution.
    ticks = iter([0.0, 10.0])
    monkeypatch.setattr(engine, "_now", lambda: next(ticks))
    with engine._Stage("wall", "measuring 21,708,529 faces against the CAD") as stg:
        stg.count(21_708_529, "faces")
    end = [ln for ln in capsys.readouterr().out.splitlines()
           if ln[:COL].strip() == "wall" and ELAPSED.match(ln[COL + 1:])]
    assert len(end) == 1, f"the stage printed {len(end)} end line(s), not one"
    assert "2,170,853 faces/s" in end[0], (
        f"21,708,529 faces over 10.0 s is 2,170,853 faces/s and the end line does not say so: "
        f"{end[0]!r}")


# ----------------------------------------------- SEVEN: a rate is a claim about work done
def test_a_pitch_stage_whose_reader_refused_prints_no_rate(engine, monkeypatch, tmp_path, capsys):
    """A RATE IS A CLAIM ABOUT WORK DONE, and this one was made whatever the reader did.

    Measured: driven with `cell_pitch` returning its own refusal and the clock advancing 7.5 s a
    stage, the driver printed

        pitch      done in 7.5 s, 177,175,530 faces at 23,623,404 faces/s

    and, two lines later, `cell       could not be measured by either instrument`. 23.6 M faces/s
    is the DECLARED header count divided by the elapsed time of a stage that never read the mesh.
    The count is real; the division is not.
    """
    tick = itertools.count()
    monkeypatch.setattr(engine, "_now", lambda: 7.5 * next(tick))
    # `areas_cell=-1.0` keeps the REAL second instrument, which refuses on this fixture's
    # x-normal-only patch. That refusal is the point: with both instruments silent the stage has
    # no reading, and what is being tested is that it then prints no rate.
    _clean(engine, monkeypatch, tmp_path, root=True, pitch_m=None, areas_cell=-1.0)
    out = capsys.readouterr().out
    assert "could not be measured by either instrument" in out, (
        f"the fixture no longer refuses the cell, so this test is vacuous:\n{out}")
    pitch = _stage_lines(out).get("pitch", [])
    assert len(pitch) == 2, f"the root-mesh stage printed {len(pitch)} line(s): {pitch}"
    assert "faces/s" not in pitch[1], (
        f"a stage whose reader refused to measure the mesh reported a throughput for it: "
        f"{pitch[1]!r}")
    assert f"{ROOT_INTERNAL_FACES:,} faces" in pitch[1], (
        f"the end line drops the count it did read: {pitch[1]!r}")
    assert "header" in pitch[1], (
        f"the end line does not say the count came from the header rather than from faces "
        f"processed: {pitch[1]!r}")


def test_a_pitch_stage_that_did_walk_the_mesh_does_report_a_rate(engine, monkeypatch, tmp_path,
                                                                 capsys):
    # The other side, or "print no rate" could be implemented as "never print a rate" and the test
    # above would still pass. Same clock, same headers; the only change is that the reader answers.
    tick = itertools.count()
    monkeypatch.setattr(engine, "_now", lambda: 7.5 * next(tick))
    _clean(engine, monkeypatch, tmp_path, root=True)
    out = capsys.readouterr().out
    pitch = _stage_lines(out).get("pitch", [])
    assert len(pitch) == 2, f"the root-mesh stage printed {len(pitch)} line(s): {pitch}"
    assert f"at {ROOT_INTERNAL_FACES / 7.5:,.0f} faces/s" in pitch[1], (
        f"{ROOT_INTERNAL_FACES:,} faces over a 7.5 s stage that did walk the mesh is "
        f"{ROOT_INTERNAL_FACES / 7.5:,.0f} faces/s, and the end line does not report it: "
        f"{pitch[1]!r}")
    assert "header" in pitch[1], (
        f"the rate is printed without saying the count came from the header: {pitch[1]!r}")


def test_the_elapsed_figure_gets_a_readable_form_once_seconds_stop_being_one(engine):
    """`_secs`'s two long-form branches, neither of which had a test.

    The seconds come FIRST on every line, so one shape reads the elapsed figure out of all of them;
    the readable form is beside it and never instead of it. 21,000 s is the five hours and fifty
    minutes the 19.81% wetted window meshed for on 2026-12-01, which is the length of run this
    form exists for.
    """
    assert engine._secs(0.0) == "0.0 s"
    assert engine._secs(119.9) == "119.9 s"
    assert engine._secs(120.0) == "120.0 s (2 m 0 s)"
    assert engine._secs(220.4) == "220.4 s (3 m 40 s)"
    assert engine._secs(3600.0) == "3600.0 s (1 h 0 m)"
    assert engine._secs(21_000.0) == "21000.0 s (5 h 50 m)"


# ----------------------------------------------- EIGHT: the numbers these lines are made of
def test_the_engine_under_test_is_the_file_this_test_points_at(engine):
    """WHICH FILE was imported, printed from inside the pytest process.

    A conftest in this tier imports `meshpipeline` before any test file's own `sys.path` insert
    runs, and that voided a whole regression proof on 2026-12-02: four defects reintroduced into
    /tmp copies of a module all still passed, because the live tree had already been imported. So
    a proof that a test catches a defect has to show the module under test is the mutated copy, and
    this is where that shows.
    """
    print(f"engine under test:  {engine.__file__}")
    print(f"measure under test: {engine.M.__file__}")
    assert Path(engine.__file__).resolve() == ENGINE.resolve(), (
        f"the driver under test is {engine.__file__}, not {ENGINE}")


def test_the_fallback_reader_names_a_real_attribute_of_measure(engine):
    """THE ONE WIRE between this driver and `measure`'s pool, and a typo in it is silent.

    Measured: with `FALLBACK_READER` set to `"last_paralell_fallback"` - one transposition - both
    tests that exercise the serial-with-reason branch still PASSED, because they set and delete the
    attribute THROUGH the constant with `raising=False` and so assert nothing about its value. The
    driver reads no reader at all, every pool finding quietly comes off the weaker instrument, and
    nothing says so.

    So this asserts against the REAL module and prints which file that was.
    """
    M = engine.M
    print(f"measure under test: {M.__name__} at {M.__file__}")
    assert M.__name__ == "meshpipeline.engines.bodyfit.measure", M.__name__
    assert hasattr(M, engine.FALLBACK_READER), (
        f"{engine.FALLBACK_READER!r} is not an attribute of {M.__name__}, so the driver's only "
        f"wire to the pool's own report is a dead string: `getattr` returns None, the finding "
        f"falls to the child-CPU arithmetic, and no test that monkeypatches through this constant "
        f"can tell")
    assert callable(getattr(M, engine.FALLBACK_READER)), (
        f"{engine.FALLBACK_READER!r} exists on {M.__name__} but is not callable")


def test_the_driver_probes_no_name_measure_does_not_have(engine):
    """A `hasattr` guard around a name `measure` lacks is not a fallback, it is a dead branch.

    Measured: `grep -c "_read_stl" src/meshpipeline/engines/bodyfit/measure.py` returns 0, so
    `tri = M._read_stl(FLUID) if hasattr(M, "_read_stl") else None` always took the `else` and the
    inline reader under it was the only path. The one thing that ever made the first arm run was a
    TEST monkeypatching the name onto `measure`, which is how the tests came to drive a reader no
    run of this file uses.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    probes = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and getattr(n.func, "id", "") in ("hasattr", "getattr")):
            continue
        if len(n.args) < 2 or getattr(n.args[0], "id", "") != MEASURE_ALIAS:
            continue
        a = n.args[1]
        if isinstance(a, ast.Constant) and isinstance(a.value, str):
            probes.append((a.value, n.lineno))
        elif isinstance(a, ast.Name):   # the name held in a module constant, e.g. FALLBACK_READER
            probes.append((getattr(engine, a.id), n.lineno))
    assert probes, (
        f"no probe of `{MEASURE_ALIAS}` was found in {ENGINE.name} at all, so this test is "
        f"watching nothing")
    missing = [(name, line) for name, line in probes if not hasattr(engine.M, name)]
    assert not missing, (
        f"{missing} is probed on {engine.M.__name__}, which does not have it. A branch behind a "
        f"guard that is always False is dead code that only a monkeypatch can reach")


def test_the_parse_peak_constant_is_the_measurement_it_cites(engine):
    """The ratio must come out of `measure.py`'s own recorded peak, read from the file.

    AN EARLIER VERSION OF THIS TEST PINNED A FIGURE THAT IS NOWHERE IN THE TREE. It asserted
    14.30 against "7.913 GiB of peak", while `measure.internal_faces` records the peak for that
    same 594,126,062-byte `faces` as 8,271 MiB, which is 14.598x. An independent re-measure of
    `ru_maxrss` in a fresh process read 14.54x. So the test agreed with a number nobody had
    measured, and it is repointed at the one the tree carries by PARSING it rather than by
    retyping it.
    """
    src = Path(engine.M.__file__).read_text(errors="replace")
    m = re.search(r"peak RSS ([\d,]+) MiB", src)
    assert m, "measure.py no longer records a peak RSS, so there is nothing to pin this to"
    peak_mib = int(m.group(1).replace(",", ""))
    assert re.search(r"594,126,062", src), "the file the peak was measured on is no longer named"
    measured = peak_mib * 2 ** 20 / 594_126_062
    assert abs(engine.PARSE_PEAK_PER_FACES_BYTE - measured) < 0.01, (
        f"the constant says {engine.PARSE_PEAK_PER_FACES_BYTE} where measure.py's own "
        f"{peak_mib:,} MiB over 594,126,062 bytes gives {measured:.4f}")


def test_the_memory_estimate_agrees_with_the_99_gb_this_tree_already_quotes(engine):
    """Two places in this tree say the root mesh costs about 99 GB to read, and the start line now
    derives its figure from a ratio instead. They have to be the same claim.

    `measure.cell_from_patch_areas` says it in words, and the cross-check under the pitch stage
    says it again. 6.9 GB of `faces` at the measured 14.598x is 100.7 GB, and the prose rounds to
    "about 99 GB". Those are the same claim, so this asserts they agree to 5% rather than to the
    digit: a ratio corrected from 14.30 to 14.598 moved the derived figure by 2% and that is not a
    contradiction between the two places.
    """
    peak = PLATE_FACES_BYTES * engine.PARSE_PEAK_PER_FACES_BYTE
    assert round(peak / 1e9) == PLATE_PEAK_GB, f"{peak / 1e9:.1f} GB against {PLATE_PEAK_GB} GB"
    rel = abs(peak / 1e9 - PLATE_PEAK_GB_PROSE) / PLATE_PEAK_GB_PROSE
    assert rel < 0.05, (
        f"the derived {peak / 1e9:.1f} GB and the prose's {PLATE_PEAK_GB_PROSE} GB are {rel:.1%} "
        f"apart, so they are no longer the same claim")
    src = Path(engine.M.__file__).read_text(errors="replace")
    assert f"{PLATE_PEAK_GB_PROSE} GB" in src, (
        f"measure.py no longer says {PLATE_PEAK_GB_PROSE} GB, so this agreement is with nothing")


def test_the_rate_the_start_line_quotes_is_recorded_in_this_tree(engine):
    """Derived from a rate this tree measured, not invented for the line.

    `measure.FACE_BLOCK`'s sweep records the rate for every block size it tried and marks the one
    the tree ships, measured in WSL on `runs/unit_cell_100um-4across/constant/polyMesh`, 1,915,210
    internal faces. That row is the reader this stage calls. The 20,000 faces/s in the same module
    is the old per-face loop, which is not in this tree.

    THE SWEEP MOVES, so the marked row is what this reads: the block size went from 100,000 to
    10,000 during this very pass, and the rate with it. A test that only looked for the number
    somewhere in the file would have gone on passing while the driver priced the walk at a block
    nothing ships.
    """
    assert engine.ROOT_FACES_PER_S == ROOT_CHAIN_FACES_PER_S, (
        f"the driver prices the walk at {engine.ROOT_FACES_PER_S:,.0f} faces/s")

    # THE CHAIN, NOT THE ARITHMETIC. This test used to pin the driver's rate to the `<- shipped`
    # row of `measure.FACE_BLOCK`'s sweep, which times `face_geometry` ALONE on arrays its own note
    # says were pre-loaded from .npy. That is 11% of the stage, and pinning to it understated the
    # walk by about ten times. So the rate is derived from the STAGE SPLIT table instead, which is
    # the only place in the tree that times what this stage actually runs.
    src = Path(engine.M.__file__).read_text(errors="replace")
    faces = re.search(r"([\d,]+) of them internal", src)
    total = re.search(r"TOTAL\s+([\d.]+) s", src)
    assert faces and total, (
        "measure.py no longer carries the stage-split table, so there is nothing to derive the "
        "chain rate from")
    n = int(faces.group(1).replace(",", ""))
    secs = float(total.group(1))
    derived = n / secs
    assert abs(engine.ROOT_FACES_PER_S - derived) / derived < 0.01, (
        f"the driver prices the walk at {engine.ROOT_FACES_PER_S:,.0f} faces/s against the "
        f"{derived:,.0f} faces/s measure.py's own stage split gives ({n:,} internal faces in "
        f"{secs} s)")

    # And the sweep row still has to exist, because the geometry stage's own rate is what tells
    # the next reader that the parse and not the arithmetic is what this number is made of.
    shipped = [ln for ln in src.splitlines() if SHIPPED_ROW in ln]
    assert len(shipped) == 1, (
        f"{len(shipped)} row(s) in {engine.M.__file__} are marked {SHIPPED_ROW!r}; one is the "
        f"block size that ships")
    assert engine.ROOT_FACES_PER_S < derived * 1.01, "the chain cannot be faster than itself"
    assert engine.ROOT_FACES_PER_S != OLD_LOOP_FACES_PER_S


# ----------------------------------------------- NINE: whose fallback reading gets printed
def test_the_fallback_the_measurement_returned_beats_the_module_global(engine, monkeypatch):
    """THE PER-CALL TRUTH WINS. The measurement reads its own record immediately after the call it
    describes, and returns it as `parallel_fallback`; the module global is the same record a few
    calls later, which is a second source of truth and the weaker one.

    Both readings are made to disagree here, so whichever one is printed identifies itself.
    """
    stage = engine._Stage("wall", "x")
    stage.elapsed, stage.cpu_children = 220.4, 3480.1   # CPU evidence that a pool DID run
    monkeypatch.setattr(engine.M, engine.FALLBACK_READER,
                        lambda: {"reason": "STALE: left in the global by an earlier measurement"},
                        raising=False)
    got = engine._pool_finding(stage, 16, {"parallel_fallback": None})
    assert "STALE" not in got and "SERIAL" not in got, (
        f"the driver printed the module global over the record the call itself returned: {got!r}")
    assert "the pool ran" in got, got
    fell = engine._pool_finding(
        stage, 16, {"parallel_fallback": {"reason": "a pool could not be started",
                                          "error": "OSError", "message": "no /dev/shm"}})
    assert "SERIAL" in fell and "no /dev/shm" in fell, (
        f"the record the measurement returned was not printed: {fell!r}")


def test_a_return_without_the_key_falls_back_to_the_module_global(engine, monkeypatch):
    # The global is not dead: a `measure` whose return does not carry `parallel_fallback` at all -
    # the no-faces-in-the-band early return does not - is exactly what it is for. A key that is
    # present and None is an ANSWER and must not reach the global; that is the test above.
    monkeypatch.setattr(engine.M, engine.FALLBACK_READER,
                        lambda: {"reason": "the process pool raised", "error": "OSError"},
                        raising=False)
    stage = engine._Stage("wall", "x")
    stage.elapsed, stage.cpu_children = 220.4, 3480.1
    got = engine._pool_finding(stage, 16, {"faces": 0, "why": "no faces in the band"})
    assert "SERIAL" in got and "the process pool raised" in got, got


def test_the_child_cpu_bar_admits_a_pool_that_really_ran(engine, monkeypatch):
    """The bar is a quarter of the wall, and `workers x wall` was never the measurement.

    MEASURED on a real 16-worker run: 13.87 s of child CPU over 4.68 s of wall, which is 2.97x and
    not 16x, because child CPU scales with min(workers, chunk count) and with utilisation. A bar
    set where the old comment pointed would have called that run SERIAL.
    """
    monkeypatch.delattr(engine.M, engine.FALLBACK_READER, raising=False)
    stage = engine._Stage("wall", "x")
    stage.elapsed, stage.cpu_children = 4.68, 13.87
    got = engine._pool_finding(stage, 16)
    assert "SERIAL" not in got and "the pool ran" in got, (
        f"13.87 s of child CPU over 4.68 s of wall is a measured 16-worker run, reported as: "
        f"{got!r}")
    assert "13.9 s of child CPU" in got and "2.96x" in got, got
    assert engine.POOL_CHILD_CPU_MIN_FRAC < 13.87 / 4.68, (
        f"the bar is {engine.POOL_CHILD_CPU_MIN_FRAC} of the wall, which a measured 2.97x pool "
        f"does not clear")
