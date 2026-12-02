"""A rank count that Open MPI will actually honour.

MEASURED 2026-12-02 on the plate. decomposePar cut 59,058,510 cells into 30 subdomains in 7.9
minutes, then the solver died in 0.0 minutes before its first equation:

    There are not enough slots available in the system to satisfy the 30 slots that were
    requested by the application: chtMultiRegionSimpleFoam

`nproc` says 32 on that box. `lscpu` says 2 sockets x 8 cores x 2 threads, so 16 physical cores, and
Open MPI 4.1.2 maps a slot to a core. The 30 came from the DEFAULT: `--cores 0` meant "all but two"
and took it from `os.cpu_count()`, which counts threads. So the default value of --cores could not
run on any hyperthreaded machine, and every cloud mesh box is hyperthreaded. It had never shown
because the reference window was always driven with --cores=4.

cht.py and bodyfit_solve.py live in devtools/ and are not importable as packages, so both are loaded
by path.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_D = Path(__file__).resolve().parents[3] / "devtools" / "semiconductor"


def _load(name, alias):
    spec = importlib.util.spec_from_file_location(alias, _D / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cht():
    if not (_D / "cht.py").is_file():
        pytest.skip("no cht.py")
    return _load("cht", "_cht_mpi_under_test")


def cpuinfo(sockets, cores_per_socket, threads_per_core):
    """/proc/cpuinfo as Linux writes it: one block per LOGICAL cpu, blank line between blocks."""
    blocks = []
    n = 0
    for t in range(threads_per_core):
        for s in range(sockets):
            for c in range(cores_per_socket):
                blocks.append(
                    f"processor\t: {n}\n"
                    f"vendor_id\t: GenuineIntel\n"
                    f"model name\t: Intel(R) Xeon(R) CPU @ 2.80GHz\n"
                    f"physical id\t: {s}\n"
                    f"siblings\t: {cores_per_socket * threads_per_core}\n"
                    f"core id\t\t: {c}\n"
                    f"cpu cores\t: {cores_per_socket}\n")
                n += 1
    return "\n".join(blocks) + "\n"


# #
# counting slots
# #
def test_the_box_this_failed_on_offers_sixteen_not_thirty_two(cht):
    # n2-highmem-32: nproc 32, 2 sockets x 8 cores x 2 threads. This is the exact machine.
    assert cht.mpi_slots(cpuinfo(2, 8, 2)) == 16


def test_a_machine_without_hyperthreading_offers_all_of_them(cht):
    assert cht.mpi_slots(cpuinfo(1, 4, 1)) == 4


def test_one_socket_with_hyperthreading_halves(cht):
    assert cht.mpi_slots(cpuinfo(1, 8, 2)) == 8


def test_four_threads_per_core_still_counts_cores(cht):
    assert cht.mpi_slots(cpuinfo(2, 4, 4)) == 8


def test_a_cpuinfo_with_no_topology_fields_falls_back_rather_than_returning_zero(cht):
    # Some kernels and some architectures do not publish physical id / core id. Returning 0 there
    # would refuse every rank count, which is worse than a number that is wrong on a hyperthreaded
    # box, because it is the only number available.
    bare = "processor\t: 0\nmodel name\t: something\n\nprocessor\t: 1\nmodel name\t: something\n"
    assert cht.mpi_slots(bare) >= 1


def test_an_empty_cpuinfo_still_gives_at_least_one(cht):
    assert cht.mpi_slots("\n") >= 1


def test_the_last_block_counts_even_without_a_trailing_blank_line(cht):
    # A file that ends on the last processor's fields, with no blank line to close the block, would
    # drop one core if the block is only flushed on a blank line.
    text = ("processor\t: 0\nphysical id\t: 0\ncore id\t\t: 0\n\n"
            "processor\t: 1\nphysical id\t: 0\ncore id\t\t: 1\n")
    assert cht.mpi_slots(text) == 2


def test_threads_sharing_a_core_are_counted_once(cht):
    # The whole mechanism: two logical cpus with the same (physical id, core id) are ONE slot.
    text = ("processor\t: 0\nphysical id\t: 0\ncore id\t\t: 0\n\n"
            "processor\t: 1\nphysical id\t: 0\ncore id\t\t: 0\n")
    assert cht.mpi_slots(text) == 1


def test_the_same_core_id_on_two_sockets_is_two_slots(cht):
    # core id is only unique WITHIN a socket. Keying on core id alone would report 1 here, which
    # would halve every two-socket machine.
    text = ("processor\t: 0\nphysical id\t: 0\ncore id\t\t: 0\n\n"
            "processor\t: 1\nphysical id\t: 1\ncore id\t\t: 0\n")
    assert cht.mpi_slots(text) == 2


# #
# refusing before the decomposition, not after it
# #
def test_thirty_ranks_on_sixteen_slots_is_refused(cht):
    why = cht.refuse_for_mpi_slots(30, 16)
    assert why
    assert "30" in why and "16" in why


def test_the_refusal_says_to_pass_the_number_that_works(cht):
    why = cht.refuse_for_mpi_slots(30, 16)
    assert "--cores=16" in why, f"the refusal does not say what to pass: {why}"


def test_the_refusal_explains_that_a_slot_is_a_core(cht):
    # Without this the reader looks at nproc, sees 32, and concludes the message is wrong.
    why = cht.refuse_for_mpi_slots(30, 16)
    assert "CORE" in why or "core" in why
    assert "thread" in why


def test_exactly_the_slot_count_is_allowed(cht):
    assert cht.refuse_for_mpi_slots(16, 16) == ""


def test_fewer_than_the_slot_count_is_allowed(cht):
    assert cht.refuse_for_mpi_slots(4, 16) == ""


def test_one_rank_is_always_allowed(cht):
    assert cht.refuse_for_mpi_slots(1, 1) == ""


# #
# and the driver uses it, before it decomposes
# #
def test_the_driver_refuses_before_it_decomposes():
    text = (_D / "bodyfit_solve.py").read_text(errors="replace")
    assert "cht.refuse_for_mpi_slots(" in text, "the driver never consults the slot count"
    refusal = text.index("cht.refuse_for_mpi_slots(")
    decompose = text.index("cht.decompose_command()")
    assert refusal < decompose, (
        "the rank count is checked AFTER decomposePar, which is the 7.9 minutes this exists to save")


def test_the_driver_default_comes_from_slots_and_not_from_cpu_count():
    # THE ACTUAL DEFECT. `--cores 0` used to mean os.cpu_count() - 2, which is 30 on a 16-core
    # hyperthreaded box, so the default could not run anywhere it mattered.
    text = (_D / "bodyfit_solve.py").read_text(errors="replace")
    # Asserted on the EXPRESSION, not on the string "os.cpu_count", because the replacement
    # carries a comment explaining what os.cpu_count counts and why it is the wrong number here.
    # A substring check over the raw text finds that sentence and fails on correct code.
    assert "(os.cpu_count() or 2) - 2" not in text, (
        "the default is still all-but-two of the HARDWARE THREADS, which Open MPI will not honour")
    assert "a.cores = slots" in text


def test_the_ports_fix_from_earlier_is_still_wired():
    # These two changes touch the same function; this is here so one does not quietly undo the other.
    text = (_D / "bodyfit_solve.py").read_text(errors="replace")
    assert "write_region_fv_dicts(run, cht.FLUID)" in text
