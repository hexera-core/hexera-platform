"""A decomposition into 16 must not leave 14 directories of a decomposition into 30 behind.

MEASURED 2026-12-02. The plate run root held 30 `processor*` directories while 16 ranks ran: one
attempt decomposed into 30 and had its solver refuse the rank count, the next decomposed into 16,
and `decomposePar -force` rewrites 0 through 15 and leaves 16 through 29 holding the earlier
decomposition's mesh and fields.

What makes it worth a test rather than a one-off sweep: every one of the thirty directories had an
mtime reading the EARLIER attempt's time, because decomposePar rewrites their contents and not the
directories. The check you would reach for says none of them are stale. And `reconstructPar` counts
the processor directories it finds, so a mesh or a field read back off that root is not this run's.
"""
import sys
import tokenize
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "devtools" / "semiconductor"))

import cht  # noqa: E402

SOLVE_PY = ROOT / "devtools" / "semiconductor" / "bodyfit_solve.py"


def source(path: Path) -> str:
    """The file's code with every comment's TEXT blanked and all offsets preserved.

    A test that asserts one thing appears before another in a source file will otherwise match the
    sentence in the comment that explains the thing, which makes it pass on code that is wrong. That
    has happened twice on this branch. Offsets are preserved so line and column numbers still mean
    what they mean.
    """
    raw = path.read_text(encoding="utf-8")
    out = list(raw)
    lines = raw.splitlines(keepends=True)
    starts = [0]
    for line in lines[:-1]:
        starts.append(starts[-1] + len(line))
    with open(path, "rb") as fh:
        for tok in tokenize.tokenize(fh.readline):
            if tok.type is not tokenize.COMMENT:
                continue
            (r0, c0), (r1, c1) = tok.start, tok.end
            assert r0 == r1
            for i in range(starts[r0 - 1] + c0, starts[r1 - 1] + c1):
                if out[i] != "\n":
                    out[i] = " "
    return "".join(out)


def decomposed(tmp_path: Path, n: int, *, with_contents: bool = True) -> Path:
    """A run root decomposed n ways, each directory holding something, as a real one does."""
    root = tmp_path / "run"
    (root / "constant" / "fluid" / "polyMesh").mkdir(parents=True)
    (root / "system").mkdir(parents=True)
    for i in range(n):
        d = root / f"processor{i}"
        (d / "constant" / "fluid" / "polyMesh").mkdir(parents=True)
        if with_contents:
            (d / "constant" / "fluid" / "polyMesh" / "owner").write_text("x" * 32)
            (d / "0").mkdir()
            (d / "0" / "U").write_text("x")
    return root


def names(root: Path) -> list[int]:
    return sorted(int(d.name[len("processor"):]) for d in root.glob("processor*")
                  if d.is_dir() and d.name[len("processor"):].isdigit())


# #
# the measured case
# #
def test_thirty_directories_and_sixteen_ranks_leaves_exactly_sixteen(tmp_path):
    root = decomposed(tmp_path, 30)
    gone = cht.clear_orphan_processors(root, 16)
    assert len(gone) == 14, f"expected 14 removed, got {len(gone)}: {gone}"
    assert names(root) == list(range(16))


def test_the_removed_ones_are_the_high_numbered_ones(tmp_path):
    root = decomposed(tmp_path, 30)
    gone = cht.clear_orphan_processors(root, 16)
    assert gone == [f"processor{i}" for i in range(16, 30)]


def test_the_names_come_back_in_numeric_order_not_lexical(tmp_path):
    # processor10 sorts before processor9 lexically, which would print a nonsense range.
    root = decomposed(tmp_path, 14)
    gone = cht.clear_orphan_processors(root, 2)
    assert gone == [f"processor{i}" for i in range(2, 14)]
    assert gone[0] == "processor2" and gone[-1] == "processor13"


def test_the_contents_go_not_just_the_directory_entry(tmp_path):
    root = decomposed(tmp_path, 4)
    assert (root / "processor3" / "constant" / "fluid" / "polyMesh" / "owner").is_file()
    cht.clear_orphan_processors(root, 2)
    assert not (root / "processor3").exists()
    assert not (root / "processor2").exists()
    assert (root / "processor1" / "constant" / "fluid" / "polyMesh" / "owner").is_file()


# #
# it must not take anything it was not asked for
# #
def test_nothing_goes_when_the_count_already_matches(tmp_path):
    root = decomposed(tmp_path, 16)
    assert cht.clear_orphan_processors(root, 16) == []
    assert names(root) == list(range(16))


def test_a_wider_decomposition_than_what_is_there_removes_nothing(tmp_path):
    root = decomposed(tmp_path, 4)
    assert cht.clear_orphan_processors(root, 30) == []
    assert names(root) == [0, 1, 2, 3]


def test_the_collated_processors_directory_is_left_alone(tmp_path):
    # OpenFOAM's collated format writes `processors16` beside the singular ones, and a
    # reconstruction reads THAT. Removing it would destroy the decomposition this is protecting.
    root = decomposed(tmp_path, 30)
    (root / "processors16").mkdir()
    (root / "processors16" / "x").write_text("x")
    cht.clear_orphan_processors(root, 16)
    assert (root / "processors16" / "x").is_file(), "the collated directory was swept up"


@pytest.mark.parametrize("name", ["processor", "processorA", "processor_backup", "processor16x",
                                  "processors", "postProcessing", "constant", "system",
                                  "processor16.bak"])
def test_only_processor_followed_by_digits_is_touched(tmp_path, name):
    root = decomposed(tmp_path, 4)
    (root / name).mkdir(exist_ok=True)
    cht.clear_orphan_processors(root, 2)
    assert (root / name).exists(), f"{name} was removed and it is not a processor directory"


def test_a_file_named_like_a_processor_directory_is_left_alone(tmp_path):
    root = decomposed(tmp_path, 4)
    (root / "processor99").write_text("not a directory")
    cht.clear_orphan_processors(root, 2)
    assert (root / "processor99").is_file()


def test_a_root_that_is_not_there_is_not_an_error(tmp_path):
    assert cht.clear_orphan_processors(tmp_path / "nope", 16) == []


def test_a_root_with_no_decomposition_is_not_an_error(tmp_path):
    root = tmp_path / "run"
    (root / "constant").mkdir(parents=True)
    assert cht.clear_orphan_processors(root, 16) == []


@pytest.mark.parametrize("cores", [0, -1, 1])
def test_processor0_survives_every_degenerate_core_count(tmp_path, cores):
    # cores comes from a CLI where 0 means "decide for me". It is resolved before this is called,
    # but a zero reaching here must not delete the whole decomposition.
    root = decomposed(tmp_path, 4)
    cht.clear_orphan_processors(root, cores)
    assert (root / "processor0").is_dir(), f"cores={cores} deleted processor0"


# #
# and it has to be wired where it does some good
# #
def test_the_solve_removes_orphans_before_it_decomposes():
    src = source(SOLVE_PY)
    call = src.index("cht.clear_orphan_processors(")
    dec = src.index("cht.decompose_command()")
    assert call < dec, "the orphans are removed after decomposePar has already read them"


def test_it_is_wired_below_the_dry_guard():
    # --dry means write the case and stop. Removing a decomposition is not writing a case, and a
    # directory that no decomposition follows is not an orphan yet.
    src = source(SOLVE_PY)
    guard = src.index("if a.dry:")
    call = src.index("cht.clear_orphan_processors(")
    assert guard < call, "--dry would destroy a decomposition it is not going to replace"


def test_the_rank_count_it_is_given_is_the_one_the_solver_will_use():
    # Passing anything other than the spec's cores would leave orphans or delete live directories.
    src = source(SOLVE_PY)
    i = src.index("cht.clear_orphan_processors(")
    assert src[i:i + 60].startswith("cht.clear_orphan_processors(run, spec.cores)"), src[i:i + 60]


def test_the_removal_is_reported_and_says_why_it_matters():
    src = SOLVE_PY.read_text(encoding="utf-8")
    i = src.index("cht.clear_orphan_processors(")
    after = src[i:i + 900]
    assert "reconstructPar" in after, (
        "the message does not say what the directories would have done, so a reader cannot tell "
        "whether it mattered")


def test_the_measurement_that_bought_this_is_recorded():
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    i = src.index("def clear_orphan_processors")
    doc = src[i:i + 2200]
    assert "30" in doc and "16" in doc, "the measured case is not in the docstring"
    assert "reconstructPar" in doc
    assert "mtime" in doc, "the reason the obvious check does not catch it is not written down"


def test_it_is_exported():
    assert "clear_orphan_processors" in cht.__all__
