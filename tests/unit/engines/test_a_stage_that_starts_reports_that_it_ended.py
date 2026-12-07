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


def _clean(engine, monkeypatch, tmp_path, *, root: bool = False, **kw):  # noqa: F811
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
def test_every_stage_that_starts_reports_that_it_ended(engine, monkeypatch, tmp_path, capsys):  # noqa: F811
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


def test_the_wall_stage_is_the_one_this_was_written_for(engine, monkeypatch, tmp_path, capsys):  # noqa: F811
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


def _measure_names(tree):
    """Every name this driver can reach `measure` through: (module aliases, functions imported bare).

    THE HOLE THIS CLOSES. The net matched `ast.Attribute` calls whose value was the single literal
    name `M`, so two perfectly ordinary spellings walked past it:

        import meshpipeline.engines.bodyfit.measure as MM
        MM.surface_lattice(...)                    # an Attribute, but not on `M`

        from meshpipeline.engines.bodyfit.measure import surface_lattice
        surface_lattice(...)                       # a Name, so not an Attribute at all

    Either would have put an untimed read of a 6.9 GB faces file in this driver with every test in
    this file green. A net that is stepped around by renaming an import is not a net.

    `MEASURE_ALIAS` stays the seed so the net still has a subject if the imports are ever written
    in a form this does not anticipate.
    """
    mods = {MEASURE_ALIAS}
    bare: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name.split(".")[-1] == "measure":
                    mods.add(a.asname or a.name.split(".")[-1])
        elif isinstance(n, ast.ImportFrom):
            if (n.module or "").split(".")[-1] == "measure":
                # `from ...measure import surface_lattice` - the function is now a bare name
                bare |= {a.asname or a.name for a in n.names}
            else:
                # `from ...bodyfit import measure as M` - the module is now a name
                mods |= {a.asname or a.name for a in n.names if a.name == "measure"}
    # `MM = M` carries the module one more hop, the same way `_stage_builds` follows its alias
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Name) and n.value.id in mods:
            mods |= {t.id for t in n.targets if isinstance(t, ast.Name)}
    return mods, bare


def _measure_calls(tree):
    """[(measured function name, the Call node)] for every call into `measure`, however spelled."""
    mods, bare = _measure_names(tree)
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        if isinstance(n.func, ast.Attribute) and getattr(n.func.value, "id", None) in mods:
            out.append((n.func.attr, n))
        elif isinstance(n.func, ast.Name) and n.func.id in bare:
            out.append((n.func.id, n))
    return out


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
    calls = _measure_calls(tree)
    assert len(calls) >= len(STAGE_LABELS), (
        f"{len(calls)} call(s) into `measure` in {ENGINE.name}, fewer than the "
        f"{len(STAGE_LABELS)} stages this file watches, so this net has lost its subject")
    loose = sorted({(name, n.lineno) for name, n in calls
                    if name not in CHEAP and id(n) not in timed})
    assert not loose, (
        f"{loose} reads `measure` outside every timed stage. Either put the call in a "
        f"`_Stage`, or name it in this file's CHEAP with the reason it costs nothing - a "
        f"measurement with no stage around it is the 35 minutes of load 1.00 again")
    stale = sorted(set(CHEAP) - {name for name, _n in calls})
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
def test_the_elapsed_figure_comes_from_a_monotonic_clock(engine, monkeypatch, tmp_path, capsys):  # noqa: F811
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
def test_a_stage_that_raises_still_reports_that_it_ended(engine, monkeypatch, tmp_path, capsys):  # noqa: F811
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
def test_the_root_mesh_stage_says_what_makes_it_expensive(engine, monkeypatch, tmp_path, capsys):  # noqa: F811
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
        engine, monkeypatch, tmp_path, capsys):  # noqa: F811
    # The fixture case has no root mesh at all. A count it cannot read is not a reason to go quiet:
    # the expensive, single-threaded fact is still the one the reader needs.
    _clean(engine, monkeypatch, tmp_path)
    out = capsys.readouterr().out
    pitch = _stage_lines(out).get("pitch", [])
    assert len(pitch) == 2, f"the root-mesh stage printed {len(pitch)} line(s): {pitch}"
    assert "SINGLE-THREADED" in pitch[0], pitch[0]
    assert "could not be read" in pitch[0] and "faces" in pitch[0], (
        f"the start line neither quotes a face count nor says why it has none: {pitch[0]!r}")


def test_the_stage_lines_stay_in_the_files_own_two_column_format(engine, monkeypatch, tmp_path,  # noqa: F811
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
def test_the_wall_stage_says_its_pool_did_not_run(engine, monkeypatch, tmp_path, capsys):  # noqa: F811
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


def test_a_wall_stage_that_did_reach_its_pool_is_not_reported_as_serial(engine, monkeypatch,  # noqa: F811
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


def test_a_stage_too_short_to_judge_claims_nothing_about_its_pool(engine, monkeypatch, tmp_path,  # noqa: F811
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


def test_the_measurements_own_fallback_reason_wins_over_the_arithmetic(engine, monkeypatch):  # noqa: F811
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


def test_a_measure_without_the_reader_still_reports_the_fallback_it_can_measure(engine,  # noqa: F811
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
def test_a_stage_too_short_to_time_reports_its_count_and_not_a_rate(engine, monkeypatch, capsys):  # noqa: F811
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


def test_a_stage_long_enough_to_time_does_quote_its_rate(engine, monkeypatch, capsys):  # noqa: F811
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
def test_a_pitch_stage_whose_reader_refused_prints_no_rate(engine, monkeypatch, tmp_path, capsys):  # noqa: F811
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


def test_a_pitch_stage_that_did_walk_the_mesh_does_report_a_rate(engine, monkeypatch, tmp_path,  # noqa: F811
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


def test_the_elapsed_figure_gets_a_readable_form_once_seconds_stop_being_one(engine):  # noqa: F811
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
def test_the_engine_under_test_is_the_file_this_test_points_at(engine):  # noqa: F811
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


def test_the_fallback_reader_names_a_real_attribute_of_measure(engine):  # noqa: F811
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


def test_the_driver_probes_no_name_measure_does_not_have(engine):  # noqa: F811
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


def test_the_parse_peak_constant_is_the_measurement_it_cites(engine):  # noqa: F811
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


def test_the_memory_estimate_agrees_with_the_99_gb_this_tree_already_quotes(engine):  # noqa: F811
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


def test_the_rate_the_start_line_quotes_is_recorded_in_this_tree(engine):  # noqa: F811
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
def test_the_fallback_the_measurement_returned_beats_the_module_global(engine, monkeypatch):  # noqa: F811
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


def test_a_return_without_the_key_falls_back_to_the_module_global(engine, monkeypatch):  # noqa: F811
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


def test_the_child_cpu_bar_admits_a_pool_that_really_ran(engine, monkeypatch):  # noqa: F811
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


# ------------------------------- NINE: the mesh chain is the longest stage and said nothing at all
#
# MEASURED 2026-12-02 on the 500-division plate build. The driver printed its plan and then nothing
# for 6,812 s. Load sat at 1.00 the whole time. Telling that apart from a hang took an SSH session,
# a process table and the newest log.* in the case directory:
#
#     ps:  142017  1783 s  99.9%  42,542,020 KB  snappyHexMesh
#     log: log.snappyHexMesh written 15 s ago, "Smoothing displacement ... Iteration 20"
#
# Which is this file's own subject - a stage that announces its start and not its end - except the
# chain announced NEITHER, and it is the longest part of the run by a wide margin.
SUBPROCESS_CALL = "run"


def _subprocess_runs(tree):
    """Every `subprocess.run(...)`, by whichever name `subprocess` was imported under."""
    mods = {"subprocess"}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.asname or a.name for a in n.names if a.name == "subprocess"}
    return [n for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == SUBPROCESS_CALL
            and getattr(n.func.value, "id", None) in mods]


def test_every_subprocess_the_driver_runs_is_inside_a_timed_stage():
    """The same property as the measurement net, for the calls that actually run the mesher.

    The measurement net covers everything that reads a mesh. It said nothing about the call that
    BUILDS one, which is the expensive one: a plate chain is hours and the measurements are
    minutes.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    runs = _subprocess_runs(tree)
    assert runs, (
        f"no `subprocess.{SUBPROCESS_CALL}` in {ENGINE.name}, so this net has lost its subject - "
        f"if the chain is now run some other way, this test has to follow it there")
    timed = _timed(tree)
    loose = sorted(n.lineno for n in runs if id(n) not in timed)
    assert not loose, (
        f"a subprocess is run outside every timed stage at line(s) {loose}. The chain used to be "
        f"exactly this and it printed nothing for 6,812 s of a real build")


def test_the_chain_runs_a_container_per_stage_and_not_one_for_the_whole_chain():
    """One `docker run` per stage, which is what makes a line per stage possible at all.

    THE SHAPE THIS REFUSES, verbatim from the version that was measured silent:

        script = "; ".join(f"{' '.join(s.argv)} > {s.log_name()} 2>&1" for s in st) + "; true"
        subprocess.run(f"docker run ... -lc \"source {N.BASHRC}; {script}\"", ...)

    Twenty stages joined with `;` into one container, so Python blocked on one call for the whole
    build. Putting that back would make every per-stage line disappear again, and a `with _Stage`
    wrapped around it would still satisfy the net above while timing the entire chain as one stage.
    So this asserts the loop: the run is inside a `for` over the stage list.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    runs = _subprocess_runs(tree)
    # The stage list is whatever `native.stages(...)` was assigned to.
    built = [t.id for n in ast.walk(tree) if isinstance(n, ast.Assign)
             for t in n.targets if isinstance(t, ast.Name)
             and isinstance(n.value, ast.Call)
             and getattr(n.value.func, "attr", None) == "stages"]
    assert len(built) == 1, (
        f"the stage list is assigned {len(built)} time(s) ({built}), so this test cannot tell "
        f"which name the loop should be over")
    over = set(built)
    looped: set[int] = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.For):
            continue
        it = n.iter
        # `for s in st` and `for i, s in enumerate(st, 1)` both count
        names = {getattr(it, "id", None)} | {getattr(a, "id", None)
                                            for a in getattr(it, "args", [])}
        if names & over:
            for stmt in n.body:
                looped |= {id(sub) for sub in ast.walk(stmt)}
    loose = sorted(n.lineno for n in runs if id(n) not in looped)
    assert not loose, (
        f"a subprocess at line(s) {loose} is not inside a loop over `{built[0]}`, so it is not one "
        f"container per stage. One container for all twenty is the 6,812 s of silence again")


def test_every_stage_the_chain_runs_has_its_exit_code_collected_and_judged():
    """The exit codes exist, reach a gate, and the gate's verdict reaches the roster.

    ALL THREE, because the old code failed at the first: `"; ".join(...) + "; true"` run under
    `check=False` discarded every one of the twenty codes by construction, and a refineMesh pass
    could die with the sixteen stages after it running over the wreckage and nothing recording it.
    Collecting them and not judging them would be the same defect one step along - this project has
    printed nine findings and judged three before.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    runs = _subprocess_runs(tree)
    assert runs, "no subprocess to collect an exit code from"

    # the `; true` that threw them away, and `check=False` without a returncode read
    src = ENGINE.read_text(errors="replace")
    assert '+ "; true"' not in src, (
        "the chain still terminates its command string with `; true`, which discards every "
        "stage's exit code before `check=False` even gets to")

    # something reads `.returncode` off the run, inside the loop
    reads = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute)
             and n.attr == "returncode"]
    assert reads, (
        "nothing reads `.returncode` in the driver, so the exit codes are still being thrown away")

    # the gate is called, and its verdict is appended to the roster list the run is judged on
    gate_calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                  and getattr(n.func, "attr", None) == "gate_stage_exits"]
    assert len(gate_calls) == 1, (
        f"`gate_stage_exits` is called {len(gate_calls)} time(s); the exit codes are collected and "
        f"nothing judges them")
    appended = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                and getattr(n.func, "attr", None) == "append"
                and getattr(n.func.value, "id", "") == "stage_vs"]
    assert appended, "nothing is appended to `stage_vs`, so this test has lost its subject"


def test_the_exit_gate_refuses_a_dead_building_stage_and_reports_a_failed_check():
    """The gate itself: a FAIL for a stage nothing else can see, a report for one something can.

    `checkMesh` exits non-zero exactly when it prints `Failed N mesh checks`, which
    `gate_check_mesh` already reads and names, so gating the code as well would report one defect
    twice and the exit code is the less informative of the two reports. Every other stage is gated,
    because for 13 of the 20 the exit code is the only instrument in the tree.
    """
    from meshpipeline.engines.bodyfit import gates as G

    assert G.gate_stage_exits([]).passed is None, (
        "nothing ran, which is what --measure-only hands this gate, and that is not a pass")
    assert G.gate_stage_exits(None).passed is None

    clean = [("blockMesh", "blockMesh", 0), ("refineMesh.3", "refineMesh", 0),
             ("checkMesh.fluid", "checkMesh", 0)]
    assert G.gate_stage_exits(clean).passed is True

    # checkMesh found failed checks: reported here, judged by gate_check_mesh
    told = [("blockMesh", "blockMesh", 0), ("checkMesh.fluid", "checkMesh", 1)]
    v = G.gate_stage_exits(told)
    assert v.passed is True, f"a failed checkMesh is gated twice: {v.line()}"
    assert "gate_check_mesh" in v.why, (
        f"the gate does not say who judges the checkMesh exit it declined to judge: {v.why}")

    # a refineMesh that died: nothing else in the tree can see this
    dead = [("blockMesh", "blockMesh", 0), ("refineMesh.3", "refineMesh", 139)]
    v = G.gate_stage_exits(dead)
    assert v.passed is False, f"a refineMesh exit 139 passed: {v.line()}"
    assert "refineMesh.3" in v.why and "139" in v.why

    # and it says the exit code is the ONLY evidence for that one, which is not true of blockMesh
    assert "refineMesh.3" in v.why.split("no instrument")[0]
    v2 = G.gate_stage_exits([("blockMesh", "blockMesh", 1)])
    assert v2.passed is False
    assert "no instrument" not in v2.why, (
        f"blockMesh's log IS read for FATAL, so claiming its exit code is the only instrument is "
        f"false: {v2.why}")

    # a shape it cannot read is a FAIL and not a quiet pass
    assert G.gate_stage_exits([("blockMesh", 0)]).passed is False


# ------------------------------- TEN: the rate floor is bounded at both ends
def test_a_stage_of_one_second_still_quotes_its_rate(engine, monkeypatch, capsys):  # noqa: F811
    """Closes the gap between the 32 us floor and the 10.0 s ceiling the other two tests pin.

    THE HOLE. One test drives 32 us and requires no rate; another drives 10.0 s and requires one.
    Everything between was free, so `RATE_MIN_S` could be moved from 0.1 to 5.0 with every test in
    this file green - and the rate would silently vanish from stages that really take that long.
    `measure`'s own measured stage split on a 17,355,956-face mesh is read_faces 23.761 s,
    face_geometry 3.330 s, read_points 2.621 s, so a floor at 5.0 s would drop two of the three.
    One second is below all of them.
    """
    ticks = iter([0.0, 1.0])
    monkeypatch.setattr(engine, "_now", lambda: next(ticks))
    with engine._Stage("wall", "measuring 21,708,529 faces against the CAD") as stg:
        stg.count(21_708_529, "faces")
    end = [ln for ln in capsys.readouterr().out.splitlines()
           if ln[:COL].strip() == "wall" and ELAPSED.match(ln[COL + 1:])]
    assert len(end) == 1, f"the stage printed {len(end)} end line(s), not one"
    assert "21,708,529 faces/s" in end[0], (
        f"21,708,529 faces over 1.0 s is 21,708,529 faces/s and the end line does not say so, so "
        f"the rate floor has been raised above a duration real stages take: {end[0]!r}")


def test_the_rate_floor_sits_between_the_two_measurements_that_bound_it(engine):  # noqa: F811
    """Both ends, stated as the measurements rather than as the value.

    ABOVE 32 us because that is the measured stage - the engine's own 4-face fixture patch - whose
    rate came out `668,983,950,555 faces/s`, a number nobody can use.

    AT OR BELOW 2.621 s because that is the SHORTEST stage in `measure`'s own measured split of a
    real mesh walk (read_faces 23.761 s, face_geometry 3.330 s, read_points 2.621 s). A floor above
    it drops the rate from a stage that genuinely did that much work in that much time.
    """
    assert engine.RATE_MIN_S > 32.0e-6, (
        f"the floor is {engine.RATE_MIN_S} s, at or below the 32 us stage that printed "
        f"668,983,950,555 faces/s, so that number can come back")
    assert engine.RATE_MIN_S <= 2.621, (
        f"the floor is {engine.RATE_MIN_S} s, above the 2.621 s read_points stage in `measure`'s "
        f"own measured split, so a real stage's rate is being suppressed as clock noise")


# ------------------------------- ELEVEN: a dead stage stops the chain, on two instruments
#
# THE EVIDENCE THE ABORT RESTS ON. The 497 chain produced a mesh that solved 20 outer iterations
# with zero faults, so it is a good run, and all 23 of its stage logs end with `End` with no
# `FOAM FATAL` anywhere. So aborting on a dead stage will not break a build that works.
#
# AND THE ONE CASE IT CANNOT RULE OUT, from the same table: the three `checkMesh` stages print
# `End` AND exit non-zero, because that is what checkMesh does when checks fail. So a utility that
# prints `End` and still exits non-zero exists, and an abort on the exit code alone could kill a
# working build on one. Hence two instruments that have to agree, and a disagreement that is
# printed rather than acted on.
ABORT_TERMS = ("returncode", "ended", "EXIT_REPORTED_NOT_GATED")


def _loop_breaks(tree):
    """Every `break` in the driver, with the `ast.If` that guards it."""
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.If):
            continue
        if any(isinstance(sub, ast.Break) for stmt in n.body for sub in ast.walk(stmt)):
            out.append(n)
    return out


def test_a_dead_building_stage_stops_the_chain_only_when_both_instruments_agree():
    """The abort consults the exit code AND the log, and exempts the reported-not-gated stages.

    A STRUCTURAL CLAIM, because the condition sits inside a loop that runs a container per stage
    and cannot be driven from a unit test without a mesher. What it pins is that all three terms
    are in the guard: drop the log term and the abort fires on an exit code alone, which is the one
    case the 497 chain gave no evidence for; drop the exemption and a `checkMesh` reporting failed
    checks kills the chain before the other two regions are ever checked.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    guards = _loop_breaks(tree)
    assert guards, (
        "no `break` guarded by an `if` anywhere in the driver, so the chain never stops early and "
        "a dead stage still gets 16 more stages built on top of it")
    src = ENGINE.read_text(errors="replace")
    best = max(guards, key=lambda g: sum(
        term in ast.get_source_segment(src, g.test) for term in ABORT_TERMS))
    cond = ast.get_source_segment(src, best.test)
    missing = [term for term in ABORT_TERMS if term not in cond]
    assert not missing, (
        f"the abort condition {cond!r} does not consult {missing}. All three are load-bearing: "
        f"the exit code is the only instrument for 13 of 20 stages, the log is what rules out a "
        f"utility that prints End and exits non-zero, and the exemption is what stops a checkMesh "
        f"reporting failed checks from killing the chain")


def test_a_stage_log_is_read_for_an_END_LINE_and_not_for_the_word(engine, tmp_path):  # noqa: F811
    """`End` at the start of a line, not the word anywhere in the file.

    Anchoring matters: snappyHexMesh prints plenty of prose, and a stage that merely MENTIONS an
    end has not reached one. `Finished meshing` counts too, because that is what the 497 run's
    snappyHexMesh printed beside it (`Finished meshing in = 10585.65 s.`).

    A MISSING LOG IS None AND NOT False. None means there was nothing to read, which is a different
    answer from "it did not finish" - and it has to be, because the abort only fires on an explicit
    False. A missing log reading False would make a stage that never wrote one look dead.
    """
    cases = {
        "End\n": True,
        "Create mesh ...\nEnd\n": True,
        "Finished meshing in = 10585.65 s.\nEnd\n": True,
        "Finished meshing in = 10585.65 s.\n": True,
        "  End\n": False,                       # indented, so not an end line
        "Reached the End of the list\n": False,  # the word, not the line
        "--> FOAM FATAL ERROR:\nsomething\n": False,
        "": False,
    }
    for text, want in cases.items():
        p = tmp_path / "log.x"
        p.write_text(text)
        got = engine._stage_ended(p)
        assert got is want, (
            f"a log of {text!r} read as ended={got!r}, not {want!r}")
    assert engine._stage_ended(tmp_path / "log.not_there") is None, (
        "a log that does not exist must read None, not False: None is `nothing to read` and False "
        "is `it did not finish`, and the abort fires only on False")


# ------------------------------- TWELVE: a verdict's reason reaches stdout whole
def test_a_long_roster_verdict_is_wrapped_and_not_cut(engine, capsys):  # noqa: F811
    """Every character of a gate's reason is printed, however long the reason is.

    MEASURED on the 500-division run, which is where this was found. `print(line[:200])` ended the
    wall-position verdict at `per axis against 0.2` - mid-number - and the per-axis table after it
    had been computed and formatted by the gate and was simply discarded. 5.5 hours of meshing and
    the finding the run existed to produce was not in its output.

    THE ASSERTION IS ON THE CHARACTERS AND NOT ON THE WIDTH, so the wrapping may be re-styled
    freely: what is pinned is that joining the printed lines back up recovers the whole reason.
    """
    import re as _re
    long_why = ("area-weighted 2.0951 um over 4,446,004 faces, p99 19.5266 um; worst single face "
                "48.7941 um, which is reported and not gated; 2.771% of the area beyond 5.0 um; "
                "per axis against 0.25 of each axis's own cell: x 1.9141/7.7390 = 0.2473 over "
                "89.67% of area, y 0.0001/107.1357 = 0.0000 over 3.40%, z 0.0044/100.0000 = "
                "0.0000 over 6.93%; and the tail is what fails this, at 2.771% of area beyond "
                "5.0 um against a 0.100% bar")
    assert len(long_why) > 200, "the fixture has to be longer than the cut this test is about"

    v = engine.G.Verdict("wall position", False, long_why)
    line = v.line()
    # THROUGH THE DRIVER'S OWN HELPER. An earlier version of this called
    # `engine.textwrap.fill(...)` with the same arguments the driver uses, which tested textwrap
    # and not the driver: `_say` could have been deleted or changed back to a cut and this would
    # still have passed. A test that reimplements its subject is testing itself.
    engine._say(line, indent=6)
    out = capsys.readouterr().out

    # join the wrapped lines back up: the reason has to survive the round trip intact
    rejoined = " ".join(ln.strip() for ln in out.splitlines() if ln.strip())
    collapsed = _re.sub(r"\s+", " ", long_why)
    assert collapsed in rejoined, (
        f"the verdict's reason does not survive printing. {len(out)} characters came out for a "
        f"{len(line)} character line, and the tail that is missing is where the per-axis table "
        f"lives:\n  printed: {rejoined[-120:]!r}\n  wanted ending: {collapsed[-120:]!r}")
    assert "0.2473" in rejoined and "0.100% bar" in rejoined, (
        "the per-axis numbers and the bar that actually failed are the point of the reason, and "
        "they are the first thing a 200-character cut removes")


def test_the_driver_does_not_cut_a_roster_line_to_a_fixed_width():
    """No `[:N]` on the roster print, which is the shape of the defect rather than its value.

    Raising 200 to 2000 would fix the measured line and truncate the next longer one, so what is
    refused here is the slice itself.
    """
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    # ON THE AST AND NOT ON THE TEXT. A first version of this grepped the source and matched
    # `print(line[:200])` inside the COMMENT that documents the defect, which is documentation and
    # not the defect. The AST cannot see a comment, and it also catches the slice written any
    # other way - `line[0:200]`, `line[:WIDTH]` - which a regex for one spelling does not.
    cuts = [n.lineno for n in ast.walk(tree)
            if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "print"
            for a in n.args if isinstance(a, ast.Subscript) and isinstance(a.slice, ast.Slice)]
    assert not cuts, (
        f"a roster line is still cut to a fixed width, at line(s) {cuts}. A gate's reason IS the "
        f"finding; a fixed cut drops whichever part of it happens to be last, and on the "
        f"500-division run that was the entire per-axis table")
    fills = [n.lineno for n in ast.walk(tree)
             if isinstance(n, ast.Call) and getattr(n.func, "attr", None) == "fill"]
    assert fills, (
        "nothing calls textwrap.fill in the driver, so a long verdict either runs off the line or "
        "gets cut again")
    # AND THE ROSTER GOES THROUGH THE HELPER. Proving this pair found that a roster rewritten as a
    # bare `print(line)` passes everything above - no slice to find, and `_say`'s own body still
    # satisfies the fill check - while the behavioural test drives `_say` directly and never sees
    # the roster at all. Nothing is lost in that state, so it is not the defect these nets are
    # for, but it is a gap and it closes here rather than being written up as a known one.
    # THE ROSTER LOOP SPECIFICALLY, and not just any loop. A first version asked whether SOME
    # `for` in the driver calls `_say`, and the refusal loop does, so a roster rewritten as a bare
    # `print(line)` satisfied it. The roster loop is the one iterating whatever `G.judge(...)` was
    # unpacked into.
    judged = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)                 and getattr(n.value.func, "attr", None) == "judge":
            for t in n.targets:
                judged |= {e.id for e in getattr(t, "elts", []) if isinstance(e, ast.Name)}
    assert judged, (
        "nothing in the driver unpacks a `judge(...)` call, so this test cannot find the roster "
        "loop and has lost its subject")
    roster = [n for n in ast.walk(tree) if isinstance(n, ast.For)
              and getattr(n.iter, "id", None) in judged]
    assert roster, f"no loop iterates the roster lines from judge() ({sorted(judged)})"
    assert all(any(isinstance(c, ast.Call) and getattr(c.func, "id", None) == "_say"
                   for stmt in n.body for c in ast.walk(stmt)) for n in roster), (
        "the roster loop does not print through `_say`, so its lines are neither wrapped nor "
        "bound by the behavioural test above, whatever else the driver does elsewhere")
