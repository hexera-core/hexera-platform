"""The ports step must not need a previous run of the same case.

MEASURED 2026-12-02, on the restored plate. `topoSet -region fluid` succeeded and then
`createPatch -region fluid -overwrite` died with

    --> FOAM FATAL ERROR: cannot find file "/case/system/fluid/fvSchemes"

`createPatch` builds an fvMesh and reads the region's fvSchemes; `topoSet` does not. `cht.write_case`
writes that file and runs AFTER the ports are cut, deliberately, because a field naming a patch that
does not exist yet is fatal before the first iteration.

So why had it always worked? Because every earlier run was on the reference window, a case that had
been solved before, so `system/fluid/fvSchemes` was lying there from a previous `write_case`. The
ports step was depending on state left by a run before it, and nothing said so. The plate case was
restored from an archive containing only `constant/`, which is the first time the case was genuinely
fresh.

That is the class of defect these tests are for: a step that passes because of what an earlier run
left behind.

bodyfit_solve.py lives in devtools/ and is not importable as a package, so it is loaded by path.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_BS = Path(__file__).resolve().parents[3] / "devtools" / "semiconductor" / "bodyfit_solve.py"


def _load():
    spec = importlib.util.spec_from_file_location("_bodyfit_ports_fv_under_test", _BS)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bs():
    if not _BS.is_file():
        pytest.skip(f"no {_BS}")
    return _load()


def bare_case(tmp_path):
    """A case as an archive restores it: `constant/` and nothing else."""
    (tmp_path / "constant" / "fluid" / "polyMesh").mkdir(parents=True)
    (tmp_path / "constant" / "fluid" / "polyMesh" / "boundary").write_text("0\n(\n)\n")
    return tmp_path


# #
# the files appear on a case that has never been solved
# #
def test_the_region_fv_dicts_are_written_on_a_case_that_has_only_constant(bs, tmp_path):
    run = bare_case(tmp_path)
    assert not (run / "system").exists(), "the fixture is not a fresh case"
    written = bs.write_region_fv_dicts(run, "fluid")
    assert (run / "system" / "fluid" / "fvSchemes").is_file()
    assert (run / "system" / "fluid" / "fvSolution").is_file()
    assert len(written) == 2


def test_it_creates_the_directories_it_needs(bs, tmp_path):
    # system/ does not exist, let alone system/fluid/. A plain write_text would raise here.
    run = bare_case(tmp_path)
    bs.write_region_fv_dicts(run, "chip")
    assert (run / "system" / "chip").is_dir()


def test_it_is_idempotent_because_write_case_runs_over_it_later(bs, tmp_path):
    run = bare_case(tmp_path)
    bs.write_region_fv_dicts(run, "fluid")
    first = (run / "system" / "fluid" / "fvSchemes").read_text()
    bs.write_region_fv_dicts(run, "fluid")
    assert (run / "system" / "fluid" / "fvSchemes").read_text() == first


# #
# and the content is cht's, not a second copy
# #
def test_the_text_is_exactly_what_cht_would_write(bs, tmp_path):
    # THE POINT. A second fvSchemes here would be a second source of truth for the discretisation,
    # and write_case would later overwrite this copy with its own, silently, so the two could drift
    # apart with nobody seeing it. The ports step must run against the file the solve runs against.
    run = bare_case(tmp_path)
    bs.write_region_fv_dicts(run, "fluid")
    assert (run / "system" / "fluid" / "fvSchemes").read_text() == bs.cht.fv_schemes("fluid")
    assert (run / "system" / "fluid" / "fvSolution").read_text() == bs.cht.fv_solution("fluid")


def test_a_solid_region_gets_its_own_text_not_the_fluid_one(bs, tmp_path):
    # fv_schemes takes a region for a reason: a solid region has no momentum or turbulence to
    # discretise. Handing every region the fluid's would be wrong in a way that still runs.
    run = bare_case(tmp_path)
    bs.write_region_fv_dicts(run, "solid")
    solid = (run / "system" / "solid" / "fvSchemes").read_text()
    assert solid == bs.cht.fv_schemes("solid")
    if bs.cht.fv_schemes("solid") != bs.cht.fv_schemes("fluid"):
        assert solid != bs.cht.fv_schemes("fluid")


def test_the_header_names_the_region_directory(bs, tmp_path):
    # cht writes the FoamFile location into the header. A file whose header says system/ while it
    # sits in system/fluid/ is the kind of thing OpenFOAM reads happily and a human misreads.
    run = bare_case(tmp_path)
    bs.write_region_fv_dicts(run, "fluid")
    assert "system/fluid" in (run / "system" / "fluid" / "fvSchemes").read_text()


# #
# wired into the driver, before the thing that needs it
# #
def test_the_driver_writes_them_before_it_cuts_the_ports():
    # A helper nothing calls is the defect this repo keeps hitting: native._as_dict dropped the
    # layer gate, so the gate existed, passed its own tests, and nothing read it.
    text = _BS.read_text()
    assert "write_region_fv_dicts(run, cht.FLUID)" in text, (
        "nothing calls write_region_fv_dicts in the driver")
    call = text.index("write_region_fv_dicts(run, cht.FLUID)")
    cut = text.index("rc = ports.main(")
    assert call < cut, (
        "the fv dicts are written AFTER the ports are cut, which is the bug: createPatch reads "
        "system/<region>/fvSchemes and will not find it")


def test_it_is_inside_the_same_branch_that_cuts_the_ports():
    # Writing them unconditionally would also work, but putting them in the branch keeps a
    # --skip-ports run from creating files it does not need, and more importantly stops the call
    # drifting away from the step it exists for.
    text = _BS.read_text()
    guard = text.index('if not a.skip_ports and "inlet" not in found.get(cht.FLUID, []):')
    call = text.index("write_region_fv_dicts(run, cht.FLUID)")
    cut = text.index("rc = ports.main(")
    assert guard < call < cut
