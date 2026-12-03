"""A long single-chunk run has to reach disk before it ends, or an interruption costs all of it.

WHY THIS FILE EXISTS. `cht.chunks` records that a chunk costs a solver start and that a solver start
on this case is expensive; the 500-division plate measured 6351.8 s of interface map before its
first energy equation. So a long run wants ONE chunk. But `writeInterval` was the chunk length, so
one chunk of 2000 wrote nothing until iteration 2000 - and the run that proved this needed fixing
was killed at iteration 10 by a 7200 s per-stage timeout that the 6352 s map had almost used up,
leaving zero time directories and nothing to restart from. Two hours of solver time, unrecoverable.

Every failure pinned here is silent. The dict still renders, the solver still runs, the run still
converges. What goes missing is the ability to stop it, look at it, or pick it up again - which is
only noticed when something has already gone wrong and it is too late to add.

cht.py and bodyfit_solve.py live in devtools/ and are not importable as packages, so they are
loaded by path.
"""
import ast
import importlib.util
import re
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_CHT = _ROOT / "devtools" / "semiconductor" / "cht.py"
_BS = _ROOT / "devtools" / "semiconductor" / "bodyfit_solve.py"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cht():
    if not _CHT.is_file():
        pytest.skip(f"no {_CHT}")
    return _load(_CHT, "_cht_restartable")


@pytest.fixture(scope="module")
def driver_tree():
    if not _BS.is_file():
        pytest.skip(f"no {_BS}")
    return ast.parse(_BS.read_text(encoding="utf-8")), _BS.read_text(encoding="utf-8")


def _spec(cht, iterations=2000):
    """The plate acceptance run's spec: three regions, heat into the chip, flow along z."""
    return cht.SolveSpec(inlet="inlet", outlet="outlet", heated_face="domain_box",
                         heated_region="chip", inlet_axis="zmin", iterations=iterations)


def _entry(text, key):
    """One top-level `key   value;` out of a rendered FOAM dict."""
    m = re.search(rf"^{key}\s+(\S+);", text, re.M)
    assert m, f"no {key} entry in the rendered dict"
    return m.group(1)


# --------------------------------------------------------------- the default must not move
def test_the_default_write_interval_is_still_the_chunk_length(cht):
    # Every run before this flag existed got writeInterval == the chunk length, and the --reuse
    # comparisons read those directories. A default that moved would change what each of them did.
    for start, end in ((0, 200), (0, 50), (150, 200), (1000, 2000)):
        text = cht.control_dict(_spec(cht), start=start, end=end)
        assert _entry(text, "writeInterval") == str(end - start), (start, end)


def test_the_default_leaves_the_dict_unmodifiable(cht):
    # `runTimeModifiable true` makes the solver stat its dicts every iteration. Harmless, but it is
    # a behaviour change to every short run, so it arrives WITH a periodic write and not before.
    text = cht.control_dict(_spec(cht), start=0, end=200)
    assert _entry(text, "runTimeModifiable") == "false"


def test_a_write_interval_of_zero_means_the_default_and_not_never_write(cht):
    # 0 is the flag's default and has to mean "as before". A literal writeInterval of 0 would be
    # the worst case of all: a run that never writes and reports no error about it.
    zero = cht.control_dict(_spec(cht), start=0, end=200, write_every=0)
    plain = cht.control_dict(_spec(cht), start=0, end=200)
    assert zero == plain
    assert _entry(zero, "writeInterval") == "200"


# --------------------------------------------------------------- what asking for one does
def test_asking_for_a_periodic_write_sets_the_interval(cht):
    for every in (1, 25, 100, 500):
        text = cht.control_dict(_spec(cht), start=0, end=2000, write_every=every)
        assert _entry(text, "writeInterval") == str(every), every


def test_a_periodic_write_makes_the_run_stoppable(cht):
    # The point of pairing these: a run writing every 25 iterations can be ENDED cleanly by editing
    # `stopAt` in the dict it is reading. Without runTimeModifiable the only way to stop it is to
    # kill it, and killing a chtMultiRegion run under mpirun leaves orphan ranks holding the RAM.
    text = cht.control_dict(_spec(cht), start=0, end=2000, write_every=25)
    assert _entry(text, "runTimeModifiable") == "true"
    assert _entry(text, "stopAt") == "endTime"


def test_a_periodic_write_changes_nothing_else_about_the_run(cht):
    # The flag must not be a way to accidentally alter the run. Anything that decides WHAT is
    # solved has to come out identical; only the two write entries may differ.
    plain = cht.control_dict(_spec(cht), start=0, end=2000)
    often = cht.control_dict(_spec(cht), start=0, end=2000, write_every=25)
    for key in ("application", "startFrom", "startTime", "stopAt", "endTime", "deltaT",
                "writeControl", "purgeWrite", "writeFormat", "writePrecision",
                "writeCompression", "timeFormat", "timePrecision"):
        assert _entry(plain, key) == _entry(often, key), key
    differ = {k for k in ("writeInterval", "runTimeModifiable")
              if _entry(plain, k) != _entry(often, k)}
    assert differ == {"writeInterval", "runTimeModifiable"}


def test_the_function_objects_that_judge_the_run_survive_a_periodic_write(cht):
    # The verdict is read out of these. A dict that solves correctly and reports nothing is the
    # defect this repo has hit most often, so the flag is checked against it explicitly.
    text = cht.control_dict(_spec(cht), start=0, end=2000, write_every=25)
    for name in ("functions", "inletBulkT", "outletBulkT"):
        assert name in text, name


def test_a_later_chunk_still_picks_up_where_it_left_off(cht):
    # Chunking and periodic writing are independent, and both have to work at once: the restart
    # mechanism is `startFrom latestTime`, and a periodic write is what leaves a latest time there.
    text = cht.control_dict(_spec(cht), start=150, end=2000, write_every=25)
    assert _entry(text, "startFrom") == "latestTime"
    assert _entry(text, "endTime") == "2000"
    assert _entry(text, "writeInterval") == "25"


# --------------------------------------------------------------- the driver has to USE it
def _calls_named(tree, name):
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            got = (f.attr if isinstance(f, ast.Attribute)
                   else f.id if isinstance(f, ast.Name) else "")
            if got == name:
                out.append(node)
    return out


def test_the_driver_offers_a_write_interval_on_its_command_line(driver_tree):
    tree, _ = driver_tree
    flags = {a.value for c in _calls_named(tree, "add_argument") for a in c.args
             if isinstance(a, ast.Constant) and isinstance(a.value, str)}
    assert "--write-every" in flags, f"no --write-every among {sorted(flags)}"


def test_the_driver_passes_its_write_interval_into_the_dict_it_writes(driver_tree):
    # THE FAILURE THIS CATCHES is a flag that is parsed and then ignored. It is the shape this
    # repo has produced more than once: a layer gate dropped on the native path, a wall-position
    # table computed and truncated away, nine findings printed and three judged. argparse accepts
    # --write-every either way, the run looks correct, and nothing is written until the end.
    tree, _ = driver_tree
    calls = _calls_named(tree, "control_dict")
    assert len(calls) == 1, f"expected one control_dict call in the driver, found {len(calls)}"
    kw = {k.arg: k.value for k in calls[0].keywords}
    assert "write_every" in kw, (
        "the driver writes controlDict without passing write_every, so --write-every is parsed "
        "and discarded")


def test_the_interval_the_driver_passes_is_the_one_it_parsed(driver_tree):
    # And not a literal. `write_every=0` or `write_every=25` would satisfy the test above while
    # making the flag do nothing, or do one fixed thing whatever was asked for.
    tree, _ = driver_tree
    calls = _calls_named(tree, "control_dict")
    value = {k.arg: k.value for k in calls[0].keywords}["write_every"]
    assert not isinstance(value, ast.Constant), (
        f"the driver hardcodes write_every={getattr(value, 'value', '?')!r} instead of passing "
        "the parsed argument, so the flag is accepted and ignored")
    assert isinstance(value, ast.Attribute) and value.attr == "write_every", (
        "write_every should be the parsed namespace attribute, got "
        f"{ast.dump(value)[:120]}")
