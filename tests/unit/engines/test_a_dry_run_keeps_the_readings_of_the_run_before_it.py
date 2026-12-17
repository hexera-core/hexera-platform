"""A `--dry` run must destroy nothing, and that is a claim about what runs BEFORE the guard.

MEASURED, on a throwaway three-region run built by `finished_run` below. `bodyfit_solve.py --dry`
is documented as "write the case and stop". It returned 0 having removed 14 files, 13 of which
belonged to the run before it: both time directories, every `processor*/250` and `processor*/500`,
and all three `postProcessing/fluid/*/0/*.dat`. Those .dat files are the acceptance readings - the
inlet and outlet temperatures and the heat the coolant carried - and they are the only record of
what the mesh did. (The fourteenth is a stale `0/fluid/cellToRegion`, which `write_case` and the
prune legitimately replace; see `test_a_dry_run_deletes_nothing_outside_the_case_it_writes`.)
`cht.clear_previous_run` and `cht.clear_post` sat twenty lines ABOVE the `if a.dry: return 0`
guard: at lines 410 and 411, against a guard at 430.

THIS IS THE SECOND TIME. The sibling engine's `--measure-only` guarded the docker stage run,
because that is the part that meshes, and twenty lines above it `shutil.rmtree(case)` deleted the
59,058,510 cell mesh it had been asked to measure (601d563aa). The general form of the mistake is
not "I forgot the rmtree". It is enumerating the SLOW operations and calling that the guard, when
a read-only or write-only mode has to be guarded against the DESTRUCTIVE ones.

So this file does not name two calls. It enumerates every write and delete `main()` performs,
splits them into the ones a flag called `--dry` may do (write the case: that is its name) and the
ones it may not (destroy the run before it, or spend a solve), and requires the split to hold. The
last of those checks finds the operations by walking the AST rather than by reading a list, so a
NEW destructive call added above the guard fails it without anyone having to remember this file
exists.

The behavioural tests come first because they are the real ones: unlike the sibling engine, this
driver can be run end to end on a fixture - it reads its regions off `polyMesh/boundary` and the
only thing it needs docker for is below the guard.
"""
from __future__ import annotations

import ast
import importlib.util
import sys
import tokenize
from pathlib import Path

import pytest

ENGINE = (Path(__file__).resolve().parents[3] / "devtools" / "semiconductor"
          / "bodyfit_solve.py")

GUARD = "if a.dry:"

#: Everything `main()` does that destroys the previous run or spends a solve. None of it may run
#: before the `--dry` guard. `clear_previous_run` is first because it is the one that deletes the
#: readings; the rest are here because listing only the one that bit is how this happened twice.
DESTROYS = (
    "cht.clear_previous_run(run)",
    "cht.clear_post(run)",
    'foam(run, cht.decompose_command() + " -time 0",',
    '(run / "system" / "controlDict").write_text(',
    "foam(run, cht.solver_command(spec.cores), log, a.timeout)",
    '(run / "solve-report.json").write_text(',
)

#: And everything it does that IS writing the case, which is what `--dry` exists to do, so these
#: have to stay ABOVE the guard or the flag stops doing its job. Each one is here with a reason:
#:
#: `write_region_fv_dicts`  system/<region>/fvSchemes, which createPatch reads. Additive.
#: `ports.main`             cuts inlet and outlet out of domain_box. Additive to the patch set,
#:                          and `write_case` REFUSES a fluid region with no inlet patch, so a
#:                          `--dry` run that skipped this could not write a case at all.
#: `cht.write_case`         the case. The entire point of the flag.
#: `prune_stale_fields`     unlinks, but only inside `0/`, and only what `write_case` did not
#:                          write. `0/` is the initial condition the flag is there to produce; no
#:                          reading is ever in it.
WRITES_THE_CASE = (
    "write_region_fv_dicts(run, cht.FLUID)",
    'ports.main(["split_ports", str(run),',
    "cht.write_case(run, spec, fluid_patches, solid_patches,",
    "prune_stale_fields(run, written)",
)


def _load():
    spec = importlib.util.spec_from_file_location("_bodyfit_solve_dry_under_test", ENGINE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bs():
    if not ENGINE.is_file():
        pytest.skip(f"no {ENGINE}")
    return _load()


def boundary(**patches):
    body = "".join(
        f"    {name}\n    {{\n        type            patch;\n"
        f"        nFaces          {n};\n        startFace       0;\n    }}\n"
        for name, n in patches.items())
    return ("FoamFile\n{\n    version 2.0;\n    class polyBoundaryMesh;\n    object boundary;\n}\n"
            f"\n{len(patches)}\n(\n{body})\n")


#: What a finished solve leaves on a workspace, and what has to still be there afterwards.
#: `processor*/0` and `0/` are the case; `250`, `500` and `postProcessing` are the RUN.
STATE = (
    "250/fluid/T", "500/fluid/T",
    "processor0/250/fluid/T", "processor0/500/fluid/T",
    "processor3/250/fluid/T", "processor3/500/fluid/T",
    "processor0/constant/fluid/polyMesh/owner",
    "postProcessing/fluid/inletT/0/inletT.dat",
    "postProcessing/fluid/outletT/0/outletT.dat",
    "postProcessing/fluid/coolantHeat/0/coolantHeat.dat",
)


@pytest.fixture
def finished_run(tmp_path):
    """A split three-region mesh with the ports already cut AND a finished solve beside it.

    The ports being already cut is what makes this runnable without docker: `main` skips the
    split_ports step when the fluid region already has an inlet, which a workspace that has been
    solved on always does.
    """
    run = tmp_path
    for region, patches in (
        ("fluid", {"inlet": 1210, "outlet": 1190, "fluid_to_solid": 902_144}),
        ("solid", {"domain_box": 4_100_000, "solid_to_fluid": 902_144, "solid_to_chip": 215_000}),
        ("chip", {"domain_box": 119_000, "chip_to_solid": 215_000}),
    ):
        d = run / "constant" / region / "polyMesh"
        d.mkdir(parents=True)
        (d / "boundary").write_text(boundary(**patches))
    (run / "constant" / "triSurface").mkdir()
    (run / "constant" / "triSurface" / "coolant.stl").write_text("solid x\nendsolid x\n")
    for t in ("250", "500"):
        (run / t / "fluid").mkdir(parents=True)
        (run / t / "fluid" / "T").write_text(f"internalField uniform 3{t};\n")
    for p in ("processor0", "processor1", "processor2", "processor3"):
        for t in ("0", "250", "500"):
            (run / p / t / "fluid").mkdir(parents=True)
            (run / p / t / "fluid" / "T").write_text(f"{p} {t}\n")
        (run / p / "constant" / "fluid" / "polyMesh").mkdir(parents=True)
        (run / p / "constant" / "fluid" / "polyMesh" / "owner").write_text("mesh\n")
    # the acceptance readings, in the shape cht writes them
    for fn, rows in (("inletT", "# Time weightedAreaAverage(T)\n500 300.00\n"),
                     ("outletT", "# Time weightedAreaAverage(T)\n500 320.18\n"),
                     ("coolantHeat", "# Time sum(phi)\n500 6.5\n")):
        d = run / "postProcessing" / "fluid" / fn / "0"
        d.mkdir(parents=True)
        (d / f"{fn}.dat").write_text(rows)
    # and a diagnostic field in 0/ that write_case does not write, so the prune has work to do
    (run / "0" / "fluid").mkdir(parents=True)
    (run / "0" / "fluid" / "cellToRegion").write_text("stale diagnostic\n")
    for rel in STATE:
        assert (run / rel).is_file(), f"the fixture did not build {rel}"
    return run


def dry(bs, run):
    # `--power` is required and in watts: the heated face's condition is `mode power`, so a flux
    # is no longer something this driver can be handed.
    return bs.main(["bodyfit_solve", str(run), "--dry", "--inlet-axis=zmin", "--cores=1",
                    "--power=2.028"])


# #
# what --dry does to a workspace that already holds a finished run
# #
def test_a_dry_run_keeps_every_reading_the_previous_solve_took(bs, finished_run):
    # THE DEFECT. These three .dat files are the acceptance readings and there is no second copy
    # of them anywhere. --dry deleted all three and returned 0.
    assert dry(bs, finished_run) == 0
    for rel in ("postProcessing/fluid/inletT/0/inletT.dat",
                "postProcessing/fluid/outletT/0/outletT.dat",
                "postProcessing/fluid/coolantHeat/0/coolantHeat.dat"):
        assert (finished_run / rel).is_file(), f"--dry deleted {rel}"
    assert "320.18" in (finished_run / "postProcessing/fluid/outletT/0/outletT.dat").read_text()


def test_a_dry_run_keeps_the_time_directories_and_the_decomposition(bs, finished_run):
    # The reconstructed times and the processor directories are the solve's state. Losing them
    # means re-solving to get a number that had already been measured.
    dry(bs, finished_run)
    for rel in STATE:
        assert (finished_run / rel).is_file(), f"--dry deleted {rel}"


def test_a_dry_run_deletes_nothing_outside_the_case_it_writes(bs, finished_run):
    # The general statement, rather than a list of paths: the only file --dry may remove is one
    # inside 0/, because 0/ is the initial condition it exists to write.
    before = {p.relative_to(finished_run).as_posix()
              for p in finished_run.rglob("*") if p.is_file()}
    dry(bs, finished_run)
    after = {p.relative_to(finished_run).as_posix()
             for p in finished_run.rglob("*") if p.is_file()}
    outside = sorted(p for p in before - after if not p.startswith("0/"))
    assert outside == [], f"--dry removed {outside}, which is not the case it was asked to write"


def test_a_dry_run_still_writes_the_case_because_that_is_its_name(bs, finished_run):
    # The fix must not be "guard everything": --dry is "write the case and stop", and a version
    # that stops before writing is a flag that does nothing.
    assert dry(bs, finished_run) == 0
    for rel in ("constant/regionProperties", "constant/fluid/thermophysicalProperties",
                "constant/chip/thermophysicalProperties", "0/fluid/U", "0/fluid/T",
                "system/controlDict", "system/fluid/fvSchemes", "system/chip/decomposeParDict"):
        assert (finished_run / rel).is_file(), f"--dry did not write {rel}"


# #
# and the solve path has to be exactly what it was
# #
def _first_foam(bs, monkeypatch, run, argv_extra=()):
    """Run main() for real up to the first FOAM command, then stop. Nothing is executed."""
    seen = {}

    def fake_foam(run_, command, log, timeout):
        if "command" not in seen:
            seen["command"] = command
            seen["files"] = {p.relative_to(run_).as_posix()
                             for p in Path(run_).rglob("*") if p.is_file()}
        return 1, 0.0

    monkeypatch.setattr(bs, "foam", fake_foam)
    rc = bs.main(["bodyfit_solve", str(run), "--inlet-axis=zmin", "--cores=1", "--power=2.028",
                  *argv_extra])
    return rc, seen


def test_the_solve_path_still_clears_the_previous_run_before_it_decomposes(
        bs, finished_run, monkeypatch):
    # THE THING THE MOVE MUST NOT BREAK, and the reason the clearing exists at all: controlDict
    # uses `startFrom latestTime`, so a leftover 500/ makes the next run continue someone else's
    # solve. Moving the guard up must not move the clearing past decomposePar.
    rc, seen = _first_foam(bs, monkeypatch, finished_run)
    assert rc == 1, "the stub returns a failure, so main should stop at the first FOAM command"
    assert seen["command"].startswith("decomposePar"), seen.get("command")
    left = sorted(p for p in seen["files"]
                  if p.startswith("postProcessing/")
                  or p.split("/")[0] in ("250", "500")
                  or (p.startswith("processor") and p.split("/")[1] in ("250", "500")))
    assert left == [], f"decomposePar would run with the previous run still on disk: {left}"


def test_the_solve_path_reaches_decomposepar_with_the_case_it_just_wrote(
        bs, finished_run, monkeypatch):
    # The other half: the clearing must not eat the case. cht._KEEP holds "0", "constant",
    # "system" and "triSurface" for exactly this reason, and that is what makes it safe to run
    # the clearing AFTER write_case rather than before it.
    _rc, seen = _first_foam(bs, monkeypatch, finished_run)
    for rel in ("0/fluid/T", "0/fluid/U", "system/controlDict", "constant/regionProperties",
                "constant/fluid/thermophysicalProperties"):
        assert rel in seen["files"], f"{rel} was gone by the time decomposePar ran"


# #
# the source-level net, so a NEW destructive call above the guard fails without being listed here
# #
def code() -> str:
    """The driver's CODE: comment text blanked, offsets preserved, string literals untouched.

    The raw text will not do. The guard now carries a comment naming `cht.clear_previous_run` and
    `cht.clear_post` and explaining that they used to run above it, so a plain `index()` over the
    raw file finds the PROSE. `tokenize` is used rather than splitting on "#" because it knows a
    "#" inside a string from a real comment, and this file's strings are full of punctuation.

    Docstrings are NOT blanked - they are string tokens, not comments - which is why every anchor
    is also asserted to be unique below.
    """
    raw = ENGINE.read_text(errors="replace")
    starts, pos = [], 0
    for line in raw.splitlines(keepends=True):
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


def test_the_driver_is_there_and_reads_the_flag():
    assert ENGINE.is_file(), f"no {ENGINE}"
    assert GUARD in code(), "nothing reads a.dry"


def test_every_destructive_operation_sits_after_the_dry_guard():
    # THE CHECK THAT WAS MISSING. The first version of the sibling test asked what came after the
    # guard and never asked what came before it, so it passed on code that deleted a mesh.
    s = code()
    guard = s.index(GUARD)
    for op in DESTROYS:
        assert op in s, f"{op!r} has gone from the driver, so this list is stale"
        assert s.index(op) > guard, (
            f"{op!r} runs BEFORE --dry is consulted, so the flag destroys or spends what it was "
            "asked to leave alone")


def test_the_case_writing_operations_are_still_above_the_guard():
    # The other direction, which is what stops the fix being "guard everything and ship a no-op".
    s = code()
    guard = s.index(GUARD)
    for op in WRITES_THE_CASE:
        assert op in s, f"{op!r} has gone from the driver, so this list is stale"
        assert s.index(op) < guard, (
            f"{op!r} is below the --dry guard, so --dry no longer writes the case and its help "
            "text is a lie")


def _dotted(call: ast.Call) -> str:
    f, parts = call.func, []
    while isinstance(f, ast.Attribute):
        parts.append(f.attr)
        f = f.value
    if isinstance(f, ast.Name):
        parts.append(f.id)
    elif parts:
        parts.append("<expr>")
    else:
        return ""
    return ".".join(reversed(parts))


#: Terminal call names that write to or delete from a filesystem, or start a process.
WRITE_VERBS = frozenset({
    "write_text", "write_bytes", "mkdir", "unlink", "rmdir", "touch", "rename", "replace",
    "symlink_to", "chmod", "rmtree", "copy", "copy2", "copytree", "move", "open",
    "run", "Popen", "call", "check_call", "check_output",
})
#: And the imported helpers that do, which a name pattern does NOT catch: `ports.main` is the one
#: that matters, because nothing about the word "main" says it runs createPatch -overwrite in
#: docker. Missing it is the exact shape of the mistake this file is about.
#:
#: THE `cht.` HALF IS DERIVED, NOT LISTED. An earlier version of this file listed the cht functions
#: by hand, and a reviewer defeated it in one line: `cht.clear_orphan_processors(run, 99)` above the
#: guard went undetected, because that function was added to cht.py after the list was written. A
#: hand-written list of destructive CALLEES is the same mistake as a hand-written list of
#: destructive OPERATIONS, one level up. So cht.py is parsed and every function that reaches a write
#: verb, directly or through another function in that module, counts.
HAND_WRITTEN_EXTERNAL = frozenset({"ports.main"})


def _module_writers(path) -> frozenset:
    """Every top-level function in `path` that reaches a WRITE_VERB, resolved within the module."""
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    funcs = {n.name: n for n in tree.body
             if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    direct = set()
    calls = {}
    for name, node in funcs.items():
        seen = set()
        for call in (c for c in ast.walk(node) if isinstance(c, ast.Call)):
            dotted = _dotted(call)
            if dotted is None:
                continue
            leaf = dotted.rsplit(".", 1)[-1]
            if leaf in WRITE_VERBS:
                direct.add(name)
            if leaf in funcs:
                seen.add(leaf)
        calls[name] = seen
    writers = set(direct)
    changed = True
    while changed:                      # transitive closure, so a one-line wrapper cannot hide one
        changed = False
        for name, callees in calls.items():
            if name not in writers and callees & writers:
                writers.add(name)
                changed = True
    return frozenset(writers)


CHT = ENGINE.parent / "cht.py"
EXTERNAL_WRITERS = HAND_WRITTEN_EXTERNAL | frozenset(f"cht.{n}" for n in _module_writers(CHT))
#: What may appear above the guard. An entry here is a decision, written down with its reason in
#: WRITES_THE_CASE above. The test asserts equality, so a stale entry fails too.
ALLOWED_ABOVE = frozenset({
    "write_region_fv_dicts", "ports.main", "cht.write_case", "prune_stale_fields",
})


def _writers(tree: ast.Module) -> frozenset:
    """Which of the driver's own functions can write or delete, transitively."""
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    writers: set = set()
    changed = True
    while changed:
        changed = False
        for name, node in funcs.items():
            if name in writers:
                continue
            for call in (c for c in ast.walk(node) if isinstance(c, ast.Call)):
                dotted = _dotted(call)
                if (dotted.rsplit(".", 1)[-1] in WRITE_VERBS
                        or dotted in EXTERNAL_WRITERS
                        or dotted in writers):
                    writers.add(name)
                    changed = True
                    break
    return frozenset(writers)


def _flagged() -> tuple[list, list]:
    """Every write/delete/run call in `main`, split by whether it is above or below the guard."""
    src = ENGINE.read_text(errors="replace")
    tree = ast.parse(src)
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    writers = _writers(tree)
    guard = next(n for n in main.body
                 if isinstance(n, ast.If) and ast.unparse(n.test) == "a.dry")
    above, below = [], []
    for call in (c for c in ast.walk(main) if isinstance(c, ast.Call)):
        dotted = _dotted(call)
        if not (dotted.rsplit(".", 1)[-1] in WRITE_VERBS
                or dotted in EXTERNAL_WRITERS
                or dotted in writers):
            continue
        (above if call.lineno < guard.lineno else below).append((call.lineno, dotted))
    return sorted(above), sorted(below)


def test_nothing_that_writes_or_deletes_hides_above_the_guard():
    # THE WHOLE CLASS, not the six calls listed at the top of this file. Every call in main() that
    # touches the filesystem or starts a process is found by walking the AST - including calls to
    # this file's own helpers, resolved transitively, which is how `prune_stale_fields` is caught
    # for its `p.unlink()` and `foam` for its `subprocess.run`. Adding a new one above the guard
    # fails this test whether or not anybody remembers to update DESTROYS.
    above, below = _flagged()
    assert {d for _ln, d in above} == ALLOWED_ABOVE, (
        f"above the --dry guard: {above}. Expected exactly {sorted(ALLOWED_ABOVE)}. Anything else "
        "runs when the operator asked for the case to be written and nothing else.")
    assert len(below) >= 6, f"the detector found only {below} below the guard, so it is broken"


def test_the_detector_is_not_vacuous():
    # If _writers or _dotted stopped matching anything, the test above would pass on any file.
    above, below = _flagged()
    found = {d for _ln, d in above} | {d for _ln, d in below}
    for must in ("cht.clear_previous_run", "cht.clear_post", "cht.write_case", "ports.main",
                 "prune_stale_fields", "write_region_fv_dicts", "foam", "<expr>.write_text"):
        assert must in found, f"the AST walk did not find {must}: {sorted(found)}"


def test_the_dry_guard_really_stops_the_run():
    # "After the guard" means nothing if the guard does not return, or if it is nested inside a
    # branch or a loop that can be skipped. It has to be a top-level statement of main() whose
    # body is exactly `return 0`.
    tree = ast.parse(ENGINE.read_text(errors="replace"))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    guards = [n for n in main.body if isinstance(n, ast.If) and ast.unparse(n.test) == "a.dry"]
    assert len(guards) == 1, f"expected one top-level `if a.dry:` in main, found {len(guards)}"
    g = guards[0]
    assert g.orelse == [], "the --dry guard has an else branch, so what it skips is not obvious"
    body = [n for n in g.body if not isinstance(n, ast.Expr)]
    assert len(body) == 1 and isinstance(body[0], ast.Return), ast.unparse(g)
    assert isinstance(body[0].value, ast.Constant) and body[0].value.value == 0


def test_the_flag_says_what_it_does():
    # The sibling's flag claimed "nothing is run" while it deleted a mesh. This one claimed "write
    # the case and stop" while it cleared the previous run, which is the same lie in fewer words.
    s = code()
    assert "write the case and stop" in s, "the flag no longer says what it does"
    assert "no previous run is cleared" in s, (
        "the help text must say the previous run is NOT cleared: that is the part that was wrong, "
        "and an operator reads the help before they read the code")


# #
# the helper, because a broken one makes every source-level test above it vacuous
# #
def test_comment_text_is_blanked_but_code_and_strings_are_not():
    blanked = code()
    raw = ENGINE.read_text(errors="replace")
    assert len(blanked) == len(raw), "offsets moved, so every index comparison above is wrong"
    # a sentence that exists only in a comment
    assert "Belt and braces" in raw
    assert "Belt and braces" not in blanked, "comments are not being blanked"
    # and a sentence that exists only inside a string literal, which must survive or the checks
    # that locate printed messages become vacuous
    assert "cleared an earlier run from this workspace" in blanked


def test_every_anchor_is_unique_in_the_code():
    # index() takes the FIRST occurrence. Docstrings are not comments and are not blanked, so an
    # anchor short enough to appear in one would be located in prose and the answer would be
    # wrong in whichever direction the prose happens to sit.
    blanked = code()
    for op in DESTROYS + WRITES_THE_CASE:
        assert blanked.count(op) == 1, (
            f"{op!r} appears {blanked.count(op)} times in the code, so index() cannot be trusted "
            "to find the call")


# #
# the net has to catch a destructive callee nobody listed, which is how the last one was defeated
# #
def test_the_derived_net_sees_a_cht_function_that_was_never_listed():
    # THE COUNTEREXAMPLE THAT DEFEATED THE HAND-WRITTEN LIST. cht.clear_orphan_processors calls
    # shutil.rmtree and was added to cht.py after the list was written, so a reviewer put it above
    # the guard in one line and the net did not notice.
    assert "cht.clear_orphan_processors" in EXTERNAL_WRITERS, (
        "a cht function that calls shutil.rmtree is not seen as a writer, so putting it above the "
        f"guard would go undetected. Derived set: {sorted(EXTERNAL_WRITERS)}")


def test_the_derivation_is_not_vacuous_and_finds_the_ones_we_knew_about():
    for known in ("cht.clear_previous_run", "cht.clear_post", "cht.write_case"):
        assert known in EXTERNAL_WRITERS, f"{known} writes and the derivation missed it"
    # and it must not flag everything, or it says nothing
    assert "cht.solver_command" not in EXTERNAL_WRITERS
    assert "cht.decompose_command" not in EXTERNAL_WRITERS
    assert "cht.mpi_slots" not in EXTERNAL_WRITERS
    assert len(EXTERNAL_WRITERS) < 40, (
        f"{len(EXTERNAL_WRITERS)} of cht's functions counted as writers, which is too many to be "
        "a real signal")


def test_the_derivation_is_transitive_so_a_wrapper_cannot_hide_a_delete(tmp_path):
    mod = tmp_path / "m.py"
    mod.write_text(
        "import shutil\n"
        "def leaf(p):\n    shutil.rmtree(p)\n\n"
        "def wrapper(p):\n    leaf(p)\n\n"
        "def two_deep(p):\n    wrapper(p)\n\n"
        "def innocent(p):\n    return str(p)\n", encoding="utf-8")
    w = _module_writers(mod)
    assert w == {"leaf", "wrapper", "two_deep"}, w
