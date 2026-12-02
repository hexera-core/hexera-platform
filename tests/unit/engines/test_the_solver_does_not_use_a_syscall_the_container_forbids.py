"""The solver must not depend on a syscall the container is forbidden to make.

A 59,058,510 cell plate solve pinned 16 cores for 87 minutes without finishing iteration 1, logging
68,548 copies of "Read -1, expected <N>, errno = 1". errno 1 is EPERM: Open MPI 4.1.2's vader
component moves large messages with process_vm_readv, and Docker's default seccomp profile gates
that syscall behind CAP_SYS_PTRACE, which the container does not have.

The window case ran the same image with the same flags to 1500 iterations and converged, logging 40
of those lines. Its messages fit the shared-memory FIFO and never reached CMA. So the only reason
this was not caught earlier is that the reference case was smaller than the real one, and these
tests exist so the flag that fixes it cannot be dropped as an unexplained incantation.
"""
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "devtools" / "semiconductor"))

import cht  # noqa: E402


# #
# the flag itself
# #
def test_the_single_copy_mechanism_is_turned_off():
    # Without this the solver spends every large message on a syscall that returns EPERM.
    flags = list(cht.MPI_FLAGS)
    assert "-mca" in flags
    key = f"btl_{cht.MPI_SHM_BTL}_single_copy_mechanism"
    assert key in flags, f"{key} is not in MPI_FLAGS: {flags}"
    assert flags[flags.index(key) + 1] == "none", (
        "the mechanism is named but not disabled; cma is the default so naming it changes nothing")


def test_the_parameter_name_is_built_from_the_pinned_component_name():
    # Open MPI 4.x calls the shared-memory component vader and 5.x renamed it sm, which renames this
    # parameter with it. Building the name from one constant means moving the image forward changes
    # one line and not two, and a hardcoded "vader" would silently stop applying under 5.x.
    key = f"btl_{cht.MPI_SHM_BTL}_single_copy_mechanism"
    assert key in cht.MPI_FLAGS
    assert cht.MPI_SHM_BTL in ("vader", "sm")
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    assert '"btl_vader_single_copy_mechanism"' not in src, (
        "the parameter name is hardcoded somewhere as well as derived; there must be one source")


def test_the_image_we_actually_solve_in_is_open_mpi_4_so_the_component_is_vader():
    # Measured: `mpirun --version` in us-central1-docker.pkg.dev/hexera-dev/mesh/mesh:semi-60c50209
    # reports Open MPI 4.1.2, and `ompi_info --param btl vader` reports the parameter exists with
    # current value "cma". If the image moves to Open MPI 5 this assertion is the thing that has to
    # be changed deliberately rather than discovered in a stalled run.
    assert cht.MPI_SHM_BTL == "vader"


# #
# the flags have to be usable as a flat command line
# #
def test_the_flags_join_into_a_command_line():
    assert all(isinstance(f, str) for f in cht.MPI_FLAGS), (
        "MPI_FLAGS is joined with ' '.join, so a nested sequence becomes a TypeError at run time")
    assert " ".join(cht.MPI_FLAGS).count("-mca") == 2


def test_every_mca_flag_is_followed_by_a_key_and_a_value():
    # `-mca` takes exactly two words. One missing value shifts everything after it and Open MPI
    # reads the next flag as a parameter value.
    flags = list(cht.MPI_FLAGS)
    i = 0
    seen = 0
    while i < len(flags):
        if flags[i] == "-mca":
            assert len(flags) - i >= 3, (
                f"-mca at index {i} has no key and value: {flags[i:]}")
            key, value = flags[i + 1], flags[i + 2]
            assert not key.startswith("-"), f"-mca key looks like a flag: {key}"
            assert not value.startswith("-"), f"-mca value looks like a flag: {value}"
            seen += 1
            i += 3
        else:
            i += 1
    assert seen == 2, f"expected two -mca parameters, counted {seen}"


def test_the_solver_command_carries_the_flag():
    cmd = cht.solver_command(16)
    assert "mpirun" in cmd
    assert "-np 16" in cmd
    assert f"btl_{cht.MPI_SHM_BTL}_single_copy_mechanism none" in cmd, (
        f"the solve would run without the fix: {cmd}")


@pytest.mark.parametrize("cores", [16, 2, 30])
def test_every_parallel_rank_count_carries_the_flag(cores):
    assert f"btl_{cht.MPI_SHM_BTL}_single_copy_mechanism none" in cht.solver_command(cores)


def test_a_serial_run_does_not_invoke_mpi_at_all():
    # Unchanged behaviour: one core means no mpirun, so no flags, and nothing to get wrong.
    assert cht.solver_command(1) == cht.SOLVER
    assert "mpirun" not in cht.solver_command(1)
    assert "-mca" not in cht.solver_command(1)


def test_the_flags_that_were_already_there_are_still_there():
    # The fix adds; it must not drop the two that were load-bearing before it.
    assert "--allow-run-as-root" in cht.MPI_FLAGS
    flags = list(cht.MPI_FLAGS)
    i = flags.index("btl_base_warn_component_unused")
    assert flags[i + 1] == "0"


# #
# the flag must carry its evidence, or the next person deletes it as an incantation
# #
def test_the_measurement_that_bought_the_flag_is_recorded_next_to_it():
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    for number in ("68,548", "354,728,250", "87 minutes"):
        assert number in src, f"the measured evidence for the flag is missing: {number}"
    for word in ("EPERM", "seccomp", "CAP_SYS_PTRACE", "process_vm_readv"):
        assert word in src, f"the mechanism is not written down: {word}"


def test_it_records_that_the_small_case_did_not_show_the_fault():
    # This is the part worth keeping. The same image and flags converged on the window case while
    # being broken on the plate, so "it worked on the reference case" is not evidence here.
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    assert "40" in src and "window" in src.lower()
    assert "1500" in src, "the window run's iteration count is the contrast that makes the point"


def test_the_flag_is_exported_like_the_rest_of_the_module():
    assert "MPI_SHM_BTL" in cht.__all__
    assert "MPI_FLAGS" in cht.__all__
