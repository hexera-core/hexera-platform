"""Two ways `devtools/semiconductor/bodyfit_engine_three.py` reported a verdict it had not earned.

ONE: IT REPORTED THE PLAN'S OWN REQUEST AS A MEASUREMENT. When `measure.cell_pitch` cannot read the
mesh's own cell size it returns `pitch_m None` with a reason. The engine printed that reason and
then assigned the plan's smallest target cell - 7.7408 um, the number the plan ASKED for - and
handed it to `gates.gate_across`. Driven with nothing else changed, the output was:

    cell       could not be measured: ...
    PASS  cells across: 13.0000 cells across a median 100.6300 um passage at a measured 7.7408 um
          cell, CV 0.40%, 1 population(s); ... so the mesh has 13 cells across every channel
    ROSTER     PASS

and the process exited 0. "12 to 15 cells across the channel" is the customer's hard acceptance
requirement, so that is our own request handed back to us as the evidence that we had met it, with
the word `measured` on it. `gates.gate_across`'s own docstring says the opposite in words: the cell
"MUST be the pitch measured off the mesh's own points", because dividing by the cell the plan chose
makes the arm "a channel-WIDTH check wearing a cell-count name".

TWO: THE EXIT CODE DID NOT CARRY THE VERDICT. `return 0` sat at the function's own indent, outside
the fluid-region block and not conditioned on `ok`, so:

  - a ROSTER FAIL exited 0 (measured: a position gate at 16.8 um area-weighted against a 1.0 um
    bar, printed `ROSTER     FAIL`, `echo $?` gave 0);
  - a case with no fluid region exited 0 having printed no ROSTER line at all, which is the
    quietest possible way to report that nothing was judged.

`gates.judge` already refuses to call an unjudged roster a pass - "An unjudged mesh is not a cleared
one" - and the exit code threw that away.

HOW THESE TESTS WORK. `main` is driven for real; only what it reads off a mesh and off two STLs on
a mesh box is replaced, because none of that exists in a clean clone. `--measure-only` means the
run writes nothing and starts no container. The fakes are deliberately GOOD - a wall on the CAD to
a nanometre, one population of passages, a conformal interface - so that the only thing standing
between this mesh and a ROSTER PASS is the unmeasurable cell. A test built on failing fakes would
pass on the broken engine.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

ENGINE = (Path(__file__).resolve().parents[3] / "devtools" / "semiconductor"
          / "bodyfit_engine_three.py")

#: The plan's own smallest target cell for this window, which is what the broken branch substituted.
PLAN_ASKED_UM = "7.7408"


@pytest.fixture
def engine():
    """The devtool, loaded from the tree this test file lives in."""
    assert ENGINE.is_file(), f"no {ENGINE}"
    spec = importlib.util.spec_from_file_location("bodyfit_engine_three_under_test", ENGINE)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop(spec.name, None)


class _Patch:
    """Only what the engine itself touches on a patch: `.name`, `.centre`, `.normal`, `.area`.

    x-normal faces ONLY, deliberately: `cell_from_patch_areas` needs a face on all three axes to
    solve the cell, so the real second instrument refuses on this fixture. That is what lets every
    test written before it existed keep the meaning it had.
    """

    def __init__(self, band_mid: float):
        # `name` as well, because the real `measure.Patch` has one and a double that is missing a
        # field of the type it stands in for fails for reasons that belong to the double.
        self.name = "fluid_to_solid"
        c = np.zeros((4, 3))
        c[:, 0] = [0.019960, 0.020100, 0.020300, 0.020750]
        c[:, 1] = band_mid
        c[:, 2] = 0.0405
        self.centre = c
        self.area = np.full(4, 1e-10)
        self.normal = np.tile([1.0, 0.0, 0.0], (4, 1))

    def __len__(self) -> int:
        return 4


#: A clean `checkMesh` log, in the shape the real one has. `gate_check_mesh` reads the verdict out
#: of this and the engine prints a selection of its lines, so a fixture standing for a GOOD mesh has
#: to carry one per region.
CHECK_OK = """Checking geometry...
    cells:            12865748
    Number of regions: 1 (OK).
    Max aspect ratio = 13.8429124338 OK.
    Mesh non-orthogonality Max: 0 average: 0
    Max skewness = 1.8e-12 OK.
Mesh OK.
End
"""

#: The log the reviewer used, verbatim in its numbers: this was printed in full by the engine and
#: then scored ROSTER PASS with exit 0.
CHECK_BAD = """Checking geometry...
    cells:            12865748
    Number of regions: 59
 ***Max non-orthogonality 89.9 > 70
    Max skewness = 18.2 FAILED
Failed 5 mesh checks.
End
"""

SNAP_OK = """Initial mesh : cells:59058510
Snapped mesh : cells:59058510
Finished meshing without any errors
End
"""

#: 7,431 illegal faces, which snappyHexMesh reports itself and no later stage removes.
SNAP_ILLEGAL = """Initial mesh : cells:59058510
Snapped mesh : cells:59058510
Finished meshing with 7431 illegal faces
End
"""

#: A stage that DIED rather than one that passed. `native.snappy_verdict` is explicit that a
#: missing verdict is not a clean one.
SNAP_NO_VERDICT = """Initial mesh : cells:59058510
End
"""

BLOCK_OK = "Creating block mesh from\n    system/blockMeshDict\nEnd\n"
BLOCK_FATAL = ("--> FOAM FATAL ERROR:\n"
               "    the blocks do not fill the domain\n\nFOAM exiting\n")


def _case(tmp_path: Path, *, fluid: bool = True, chip: bool = True, checks: str = "ok",
          split: int | None = 3, snap: str = "clean", block: str = "clean") -> Path:
    """A case on disk, complete and clean unless a knob says otherwise.

    Every knob corresponds to one finding the engine prints. The defaults are a mesh that should
    pass everything, so a test that turns one knob is testing one thing.
    """
    case = tmp_path / "case"
    subs = ["constant/solid/polyMesh", "constant/polyMesh", "constant/triSurface"]
    if fluid:
        subs.append("constant/fluid/polyMesh")
    if chip:
        subs.append("constant/chip/polyMesh")
    for sub in subs:
        (case / sub).mkdir(parents=True, exist_ok=True)

    regions = [r for r, on in (("solid", True), ("fluid", fluid), ("chip", chip)) if on]
    if checks != "none":
        for r in regions:
            body = {"ok": CHECK_OK, "bad": CHECK_BAD,
                    "wrongmesh": CHECK_OK.replace("Checking geometry...",
                                                  "No regionProperties found\nChecking geometry..."),
                    "noverdict": "Checking geometry...\n    cells:  12865748\nEnd\n"}[checks]
            (case / f"log.checkMesh.{r}").write_text(body, encoding="utf-8")
    if split is not None:
        (case / "log.split").write_text(f"Number of regions:{split}\nEnd\n", encoding="utf-8")
    elif split is None:
        pass
    if snap != "none":
        (case / "log.snappyHexMesh").write_text(
            {"clean": SNAP_OK, "illegal": SNAP_ILLEGAL, "noverdict": SNAP_NO_VERDICT}[snap],
            encoding="utf-8")
    if block != "none":
        (case / "log.blockMesh").write_text(
            {"clean": BLOCK_OK, "fatal": BLOCK_FATAL}[block], encoding="utf-8")
    return case


def _drive(mod, monkeypatch, case: Path, *, pitch_m: float | None,
           position_m: float, areas_cell: float | None = -1.0) -> int:
    """Run `main` over `case` with every mesh and STL read replaced.

    `pitch_m` None is `cell_pitch` saying it could not measure the mesh's own cell; `position_m` is
    the wall's area-weighted error, which is the one lever for making a gate FAIL.

    `areas_cell` is the SECOND instrument, `cell_from_patch_areas`. The default -1.0 leaves the
    real function in place, which on this fixture's x-only patch refuses - so every test written
    before the second instrument existed keeps the meaning it had. A float stands in for a
    reading, and None stands in for a refusal.
    """
    M = mod.M
    band_mid = 0.5 * (mod.BAND_LO + mod.BAND_HI)

    def surface_bounds(path, band=None, axis=1, **kw):
        # a surface that contains the window whole, so the coverage refusal is not what is tested
        return (np.array([-0.05, 0.019, -0.05]), np.array([0.09, 0.024, 0.09]))

    def cell_pitch(polymesh, axis, *, passage_m, band=None, **kw):
        if pitch_m is None:
            return {"pitch_m": None, "planes": 0, "cells": 0, "span_m": 0.0, "faces": 0,
                    "plateau": 1, "scan": [(96, 12), (48, 13)],
                    "why": "the plane count never settled, so the mesh's own cell is unknown"}
        return {"pitch_m": pitch_m, "planes": 96, "cells": 97, "span_m": 805.1473e-6,
                "faces": 1542, "plateau": 7, "scan": [(96, 96)], "why": ""}

    def wall_position_error(p, tri, *, band=None, **kw):
        # `parallel_fallback` as the real one returns it: None when the pool ran or when none was
        # asked for, a dict with the reason otherwise. It is on the RETURN because that is where
        # the real function reads it, immediately after the call it describes, and the driver
        # prefers it over the module global for the same reason.
        return {"faces": 1542, "area_weighted_mean_m": position_m, "median_m": position_m,
                "p95_m": position_m, "p99_m": position_m, "max_m": position_m,
                "parallel_fallback": None,
                "area_share_over": {mod.G.POSITION_TAIL_BAR_M:
                                    0.0 if position_m < mod.G.POSITION_TAIL_BAR_M else 0.019},
                "area_share": (0.5, 0.3, 0.2), "depth_axis": 1,
                # `per_axis` AS THE REAL ONE RETURNS IT. Without it `gate_position`'s per-axis arm
                # has nothing to compare and refuses the whole gate, which is correct of the gate
                # and was stale of this double: the arm reads each axis's error against THAT
                # axis's own cell, so a report with no per-axis block cannot be cleared. Both
                # means, because the real record carries both and the gate prefers the
                # area-weighted one; here every face of an axis carries the same error so they are
                # the same number, as they are on the delivered plate, where every x-normal face is
                # 10,777.6804 um2 and every z-normal face 829.0790 um2.
                "per_axis": {
                    ax: {"faces": n, "area_share": sh, "mean_m": position_m,
                         "mean_area_weighted_m": position_m, "max_m": position_m}
                    for ax, n, sh in (("x", 771, 0.5), ("y", 463, 0.3), ("z", 308, 0.2))},
                "why": ""}

    def cells_across(p, axis, passage_m, *, band=None, **kw):
        return {"walls": 619, "median_m": mod.CHANNEL, "cv": 0.004,
                "modes": [(mod.CHANNEL, 1.0)], "all_gaps_off": False, "why": ""}

    def conformality(case_dir, a, b, **kw):
        return {"why": "", "faces": (21708529, 21708529), "count_match": True,
                "area_rel_diff": 1.2e-15, "position_match": True,
                "worst_centre_distance_m": 1e-14, "tol_m": 1e-9}

    def read_stl(path):
        tri = np.zeros((2, 3, 3))
        tri[:, :, 0] = 0.0201
        tri[:, :, 1] = band_mid
        tri[:, :, 2] = 0.0405
        return tri

    monkeypatch.setattr(M, "surface_bounds", surface_bounds)
    monkeypatch.setattr(M, "cell_pitch", cell_pitch)
    monkeypatch.setattr(M, "wall_position_error", wall_position_error)
    monkeypatch.setattr(M, "cells_across", cells_across)
    monkeypatch.setattr(M, "conformality", conformality)
    monkeypatch.setattr(M, "patch_geometry", lambda *a, **k: _Patch(band_mid), raising=False)

    # THE LAST READ OF THE CUSTOMER CAD, and the one this fixture was missing. The driver's
    # `lattice` stage calls `M.surface_lattice(FLUID, ...)` with FLUID being the literal
    # /home/rehaan/corintis_fitted/fluid.stl, so until this fake existed every test in this file
    # and in test_a_stage_that_starts_reports_that_it_ended opened the real 52,334-triangle
    # customer part off a developer's disk. Two consequences, both measured in CI run 47786558043:
    # all 35 of those tests failed with FileNotFoundError on a machine that is not this laptop,
    # which is 35 of that run's 51 failures from one unfaked call, and a unit suite was reading
    # licensed customer geometry to decide whether a stage printed its end line.
    #
    # THE NUMBERS ARE THE REAL ONES, measured on that STL on 2026-12-07 rather than invented, so
    # the behaviour these tests were written against is the behaviour they still get: the part's z
    # features sit on an exact 100 um lattice, all 12 planes are inliers, they carry all of that
    # axis's area, and the worst residual is 2.9 nm. `test_a_parts_feature_pitch_is_measured_or_
    # refused.py` is what owns whether `surface_lattice` reads a real part correctly, and it skips
    # itself when the CAD is absent. This file owns the driver's stage reporting, which does not
    # depend on the part at all.
    def surface_lattice(path, axis, *, band=None, depth_axis=None, **kw):
        return {"pitch_m": 1.0000000083158626e-04, "phase_m": 9.598671268165604e-06,
                "residual_m": 2.9036323970763923e-09, "residual_all_m": 2.9036323970763923e-09,
                "n_planes": 12, "inlier_planes": 12, "outlier_planes": 0, "outliers": [],
                "area_share": 1.0, "span_m": 0.04999999701976776, "triangles": 52334,
                "tol_m": 1.0000000083158626e-06, "why": ""}

    monkeypatch.setattr(M, "surface_lattice", surface_lattice)
    # THE DRIVER'S OWN READER, not a name on `measure`. `measure` has no `_read_stl` -
    # `grep -c "_read_stl" src/meshpipeline/engines/bodyfit/measure.py` returns 0 - so patching one
    # there turned on a branch that no run of the driver can reach, and the reader the run DOES use
    # went untested while this fixture believed it had replaced it. No `raising=False` either: if
    # that reader is renamed, this says so instead of quietly reading a 2.6 MB STL off a mesh box.
    monkeypatch.setattr(mod, "_read_binary_stl", read_stl)
    if areas_cell != -1.0:
        def cell_from_patch_areas(p, **kw):
            if areas_cell is None:
                return {"cell_m": None, "axes": [], "faces": 4,
                        "axis_aligned_share": 1.0,
                        "why": "FORCED BY THE TEST: the patch is not one area per "
                               "axis, so its cells are not one size"}
            return {"cell_m": (areas_cell, 107.1357e-6, 100.6036e-6),
                    "faces": 5_387_302, "axis_aligned_share": 1.0,
                    "axes": [{"axis": 0, "faces": 2_100_000, "share": 1.0,
                              "spread_rel": 0.0},
                             {"axis": 1, "faces": 1_800_000, "share": 1.0,
                              "spread_rel": 0.0},
                             {"axis": 2, "faces": 1_487_302, "share": 1.0,
                              "spread_rel": 0.0}],
                    "why": ""}
        monkeypatch.setattr(M, "cell_from_patch_areas", cell_from_patch_areas,
                            raising=False)
    return mod.main(["bodyfit_engine_three.py", str(case), "--measure-only"])


# ----------------------------------------------- ONE: an unmeasurable cell is not a cell
def test_an_unmeasurable_cell_never_reaches_a_pass(engine, monkeypatch, tmp_path, capsys):
    rc = _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=None, position_m=1.0e-9)
    out = capsys.readouterr().out
    assert "could not be measured" in out, "the engine must say the cell was not measured"
    assert "ROSTER     PASS" not in out, (
        "a mesh whose own cell size could not be read was reported as PASSING its acceptance "
        f"gates:\n{out}")
    assert "ROSTER     FAIL" in out
    assert not any(ln.startswith("PASS  cells across") for ln in out.splitlines()), (
        "the across gate reached a PASS without a measured cell to divide by")
    assert rc != 0, "an unjudged mesh exited 0"


def test_the_plan_number_is_never_printed_as_the_measured_cell(engine, monkeypatch, tmp_path,
                                                               capsys):
    """The exact lie, pinned on the exact string the broken engine printed.

    Not "7.7408 is absent from the output" - the plan's own `describe()` prints `asked for 7.7408`
    and `the across axis is x at 7.7408 um asked, 13 cells across a 100.63 um passage` several
    lines up, and both are labelled as the request they are. What may never appear is the plan's
    number inside a GATE VERDICT, or a cell line claiming MEASURED when nothing was.
    """
    _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=None, position_m=1.0e-9)
    out = capsys.readouterr().out
    assert f"at a measured {PLAN_ASKED_UM}" not in out, (
        "the across verdict divided by the cell the PLAN asked for and called it measured")
    assert "um MEASURED" not in out, (
        "a cell line claims MEASURED on a run where `cell_pitch` returned None")
    verdicts = [ln for ln in out.splitlines()
                if ln.startswith(("PASS", "FAIL", "N/A")) and "cells across" in ln]
    for line in verdicts:
        assert PLAN_ASKED_UM not in line, f"the plan's own cell is in the across verdict: {line}"
    assert verdicts, "the across gate printed no verdict line at all, so this test is vacuous"


def test_a_measured_cell_still_reaches_its_verdict(engine, monkeypatch, tmp_path, capsys):
    """The other side of the refusal: a measurable cell is still judged, and 8.3858 um is it.

    Without this, "refuse when the cell is None" could be implemented as "refuse always" and every
    test above would still pass.
    """
    # `areas_cell` matches the pitch so the two instruments agree and the cross-check line is
    # not what this test is reading; it is here because the per-axis position arm needs a cell on
    # all three axes and only this instrument reads three.
    rc = _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=8.3858e-6,
                position_m=1.0e-9, areas_cell=8.3858e-6)
    out = capsys.readouterr().out
    assert "8.3858 um MEASURED" in out
    assert "PASS  cells across: 12.0000 cells across" in out, (
        f"a measured 8.3858 um cell over a 100.63 um passage is 12.00 across:\n{out}")
    assert "ROSTER     PASS" in out
    assert rc == 0, "a roster that passed must exit 0"


# ----------------------------------------------- TWO: the exit code is the verdict
def test_a_roster_fail_exits_non_zero(engine, monkeypatch, tmp_path, capsys):
    rc = _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=8.3858e-6,
                position_m=16.8e-6)
    out = capsys.readouterr().out
    assert "ROSTER     FAIL" in out, f"the fixture no longer fails a gate:\n{out}"
    assert rc != 0, (
        "the engine printed ROSTER FAIL and exited 0, so every shell script that drives it by its "
        "status was told the mesh had passed")


def test_a_case_with_no_fluid_region_fails_loudly(engine, monkeypatch, tmp_path, capsys):
    rc = _drive(engine, monkeypatch, _case(tmp_path, fluid=False), pitch_m=8.3858e-6,
                position_m=1.0e-9)
    out = capsys.readouterr().out
    assert rc != 0, "a case with no fluid region, and therefore no gate run at all, exited 0"
    assert "ROSTER" in out, (
        "no verdict line was printed at all: the run ended after the checkMesh summary and said "
        f"nothing about whether the mesh had been judged:\n{out}")
    assert "ROSTER     PASS" not in out
    assert "fluid" in out.split("ROSTER", 1)[1], "the verdict must say what was missing"


# ----------------------------------------------- THREE: the second instrument
#: The plate's own delivered x cell, which the interface patch's face areas recover exactly.
AREAS_CELL_M = 7.738989e-6


def test_the_face_areas_answer_when_the_plane_count_cannot(engine, monkeypatch, tmp_path, capsys):
    """This is the measurement the delivery is waiting on.

    `cell_pitch` has no answer available at plate scale: the root mesh costs about 99 GB to read,
    and on a region its planes stop at every wall, where span/(planes+1) gave 14.843635 um against
    a truth of 7.738989 - 6.78 cells across a channel whose true count is 13. The face areas of the
    patch the engine has already loaded give the cell exactly.
    """
    rc = _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=None,
                position_m=1.0e-9, areas_cell=AREAS_CELL_M)
    out = capsys.readouterr().out
    assert "MEASURED from the interface patch's own face areas" in out, out
    assert "7.7390 um MEASURED" in out, out
    assert "the plane count could not answer" in out, (
        "the run used the second instrument without saying the first one had failed")
    across = [ln for ln in out.splitlines() if "cells across" in ln and ln.startswith("PASS")]
    assert across, f"the across gate did not reach a PASS on a measured cell:\n{out}"
    assert "13.0" in across[0], across[0]
    assert "ROSTER     PASS" in out
    assert rc == 0


def test_the_areas_answer_is_the_mesh_and_not_the_plan(engine, monkeypatch, tmp_path, capsys):
    # The defect this whole area replaces was the plan's 7.7408 um wearing the word measured. Feed
    # the areas a cell that is nothing like the plan's and the verdict must follow the areas.
    _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=None,
           position_m=1.0e-9, areas_cell=9.1234e-6)
    out = capsys.readouterr().out
    assert "9.1234 um MEASURED" in out, out
    verdicts = [ln for ln in out.splitlines() if "cells across" in ln
                and ln.startswith(("PASS", "FAIL", "N/A"))]
    assert verdicts
    for line in verdicts:
        assert PLAN_ASKED_UM not in line, f"the plan's own cell is in the across verdict: {line}"


def test_both_instruments_are_cross_checked_when_both_answer(engine, monkeypatch, tmp_path,
                                                             capsys):
    # Two independent readings agreeing is the strongest thing that can be said about this number.
    _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=8.3858e-6,
           position_m=1.0e-9, areas_cell=8.3858e-6)
    out = capsys.readouterr().out
    assert "8.3858 um MEASURED" in out
    assert "cross-check" in out, "both instruments answered and neither was compared to the other"
    assert "8.3858 um, +0.000%" in out, out


def test_a_disagreement_between_the_instruments_is_printed_not_hidden(engine, monkeypatch,
                                                                      tmp_path, capsys):
    # If the two disagree we want to know before quoting either, and the plane count stays the
    # answer because it is the one with a validated history.
    _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=8.0e-6,
           position_m=1.0e-9, areas_cell=9.0e-6)
    out = capsys.readouterr().out
    assert "8.0000 um MEASURED" in out, "the plane count must still be the answer it reports"
    assert "9.0000 um, +12.500%" in out, out


def test_neither_instrument_still_refuses_and_says_both_reasons(engine, monkeypatch, tmp_path,
                                                                capsys):
    rc = _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=None,
                position_m=1.0e-9, areas_cell=None)
    out = capsys.readouterr().out
    assert "could not be measured by either instrument" in out, out
    assert "planes:" in out and "areas:" in out, (
        "a refusal that does not say why each instrument failed cannot be acted on")
    assert "FORCED BY THE TEST" in out, "the areas' own reason was not printed"
    assert "um MEASURED" not in out
    assert "ROSTER     PASS" not in out
    assert rc != 0


def test_the_cross_check_says_so_when_only_the_planes_answered(engine, monkeypatch, tmp_path,
                                                               capsys):
    _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=8.3858e-6,
           position_m=1.0e-9, areas_cell=None)
    out = capsys.readouterr().out
    assert "8.3858 um MEASURED" in out
    assert "cross-check unavailable" in out, out
    assert "FORCED BY THE TEST" in out


def test_the_default_fixture_leaves_the_real_second_instrument_in_place(engine, monkeypatch,
                                                                       tmp_path, capsys):
    # The tests written before the second instrument existed must keep their meaning: this
    # fixture's patch has x-normal faces only, so the real function refuses and the engine falls
    # through to the same refusal those tests assert.
    rc = _drive(engine, monkeypatch, _case(tmp_path, fluid=True), pitch_m=None, position_m=1.0e-9)
    out = capsys.readouterr().out
    assert "could not be measured" in out
    assert "um MEASURED" not in out
    assert "no faces normal to axis" in out, (
        "the real cell_from_patch_areas was not reached, so the default fixture is not exercising "
        f"the path the older tests rely on:\n{out}")
    assert rc != 0


# ----------------------------------------------- FOUR: every finding the engine prints is judged
# The reviewer's measurement, on the engine's own deliberately-GOOD fixtures: each of these was
# printed in full by the engine and then scored ROSTER PASS with exit 0, because only the three
# measurement arms reached the roster.

def _good(engine, monkeypatch, case, capsys):
    """Drive a complete clean case, and assert the fixture itself passes.

    `areas_cell` IS SUPPLIED, and that is not padding. `gate_position`'s per-axis arm needs a cell
    on every axis, and the only instrument that reads three axes is `cell_from_patch_areas`, which
    refuses on this fixture's deliberately x-normal-only patch. A real complete run has the cell:
    the plate's own patch answered 7.7390 um. A fixture standing for a complete run and carrying no
    three-axis cell is standing for a run that could not judge its own wall position.
    """
    rc = _drive(engine, monkeypatch, case, pitch_m=8.3858e-6, position_m=1.0e-9,
                areas_cell=8.3858e-6)
    out = capsys.readouterr().out
    return rc, out


def test_the_complete_clean_fixture_passes_so_the_tests_below_mean_something(
        engine, monkeypatch, tmp_path, capsys):
    rc, out = _good(engine, monkeypatch, _case(tmp_path), capsys)
    assert "ROSTER     PASS" in out, (
        f"the fixture standing for a GOOD mesh does not pass, so every test below is vacuous:"
        f"\n{out}")
    assert rc == 0


def test_a_checkmesh_that_failed_five_checks_fails_the_roster(engine, monkeypatch, tmp_path,
                                                              capsys):
    rc, out = _good(engine, monkeypatch, _case(tmp_path, checks="bad"), capsys)
    assert "Failed 5 mesh checks" in out
    assert "ROSTER     PASS" not in out, (
        f"a mesh failing five of checkMesh's own checks was reported as passing:\n{out}")
    assert "ROSTER     FAIL" in out
    assert rc != 0


def test_a_region_with_no_checkmesh_log_fails_the_roster(engine, monkeypatch, tmp_path, capsys):
    rc, out = _good(engine, monkeypatch, _case(tmp_path, checks="none"), capsys)
    assert "no log" in out
    assert "ROSTER     PASS" not in out, "an unchecked region was reported as a clean one"
    assert rc != 0


def test_checkmesh_on_the_wrong_mesh_fails_the_roster(engine, monkeypatch, tmp_path, capsys):
    # `-allRegions` reads constant/regionProperties, which this chain never writes, so checkMesh
    # warned once and checked the PRE-SPLIT root mesh. Its verdict is about a different mesh.
    rc, out = _good(engine, monkeypatch, _case(tmp_path, checks="wrongmesh"), capsys)
    assert "WRONG MESH" in out
    assert "ROSTER     PASS" not in out
    assert rc != 0


def test_a_checkmesh_log_with_no_verdict_fails_the_roster(engine, monkeypatch, tmp_path, capsys):
    rc, out = _good(engine, monkeypatch, _case(tmp_path, checks="noverdict"), capsys)
    assert "ROSTER     PASS" not in out
    assert rc != 0


def test_a_snap_with_illegal_faces_fails_the_roster(engine, monkeypatch, tmp_path, capsys):
    rc, out = _good(engine, monkeypatch, _case(tmp_path, snap="illegal"), capsys)
    assert "illegal=7431" in out
    assert "ROSTER     PASS" not in out, (
        f"a snap that finished with 7,431 illegal faces was reported as passing:\n{out}")
    assert rc != 0


def test_a_snap_that_never_reached_a_verdict_fails_the_roster(engine, monkeypatch, tmp_path,
                                                              capsys):
    rc, out = _good(engine, monkeypatch, _case(tmp_path, snap="noverdict"), capsys)
    assert "ROSTER     PASS" not in out, "a stage that died was reported as a clean one"
    assert rc != 0


def test_a_blockmesh_fatal_fails_the_roster(engine, monkeypatch, tmp_path, capsys):
    rc, out = _good(engine, monkeypatch, _case(tmp_path, block="fatal"), capsys)
    assert "blockMesh  FATAL" in out
    assert "ROSTER     PASS" not in out
    assert rc != 0


def test_a_split_that_produced_one_region_fails_the_roster(engine, monkeypatch, tmp_path, capsys):
    rc, out = _good(engine, monkeypatch, _case(tmp_path, split=1), capsys)
    assert "ROSTER     PASS" not in out, (
        "a split that found one region and did nothing was reported as passing")
    assert rc != 0


def test_a_missing_region_fails_its_interface_instead_of_removing_it(engine, monkeypatch, tmp_path,
                                                                     capsys):
    # THE WORST OF THEM. A case with no chip ran ZERO chip conformal gates, and the arms that did
    # run carried it to ROSTER PASS with exit 0, the chip never mentioned again. A roster that is
    # SHORTER because a region is missing reads exactly like a roster that is clean.
    rc, out = _good(engine, monkeypatch, _case(tmp_path, chip=False), capsys)
    assert "ROSTER     PASS" not in out, (
        f"a case missing a region of the deliverable was reported as passing:\n{out}")
    assert "conformal chip/solid" in out, (
        "the chip interface was not mentioned at all, which is the defect")
    assert "chip" in out.split("ROSTER", 1)[0]
    assert rc != 0


def test_the_roster_now_judges_more_than_three_arms(engine, monkeypatch, tmp_path, capsys):
    # The count is the point: three arms out of nine findings printed is what let all of the above
    # through. This asserts the roster grew rather than that any one gate exists.
    _rc, out = _good(engine, monkeypatch, _case(tmp_path), capsys)
    verdicts = [ln for ln in out.splitlines() if ln.startswith(("PASS  ", "FAIL  ", "N/A  "))]
    assert len(verdicts) >= 9, (
        f"the roster carries {len(verdicts)} verdict line(s); the engine prints nine findings and "
        f"three of them used to be all that were judged:\n" + "\n".join(verdicts))
    names = " ".join(verdicts)
    for expect in ("wall position", "cells across", "conformal", "checkMesh", "snap", "regions",
                   "split", "blockMesh"):
        assert expect in names, f"{expect} is printed by the engine but not in the roster"
