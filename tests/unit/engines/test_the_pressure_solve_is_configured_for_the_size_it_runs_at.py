"""The pressure solve's multigrid was unconfigured, and on 12.87 M cells that is 0.997 per cycle.

MEASURED on the plate, 16 ranks, the settings as shipped:

    GAMG:  Solving for p_rgh, Initial residual = 1, Final residual = 0.056135303, No Iterations 1000

1000 cycles for a factor of 17.8 is an asymptotic rate of 0.997 per cycle, against the 0.1 to 0.3 a
healthy multigrid gives. It is not diverging; it is about 5,000x slower than multigrid should be,
every iteration.

WHAT RULES OUT THE CELL. The same settings, the same 13:1 anisotropy and the same coupling BC
converge fine on the window case - p_rgh to 3.37e-10 in 0 to 11 cycles. What differs is 12.87 M
cells over 16 ranks against a tiny mesh over 4, which is the parallel coarse-grid degradation:
`nCellsInCoarsestLevel` defaults to 10, so the coarsest grids hold fewer cells than there are
ranks, and OpenFOAM's `GaussSeidel` is block-Jacobi across processor boundaries there.

These tests check the rendered DICTIONARY and not the source, because the patch that produced it
mixes f-strings into a literal concatenation and a mis-rendered brace would be a dictionary
OpenFOAM refuses to read after a 7.6 minute decomposePar.
"""
import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "devtools" / "semiconductor"))

import cht  # noqa: E402


@pytest.fixture
def fluid_fv():
    return cht.fv_solution(cht.FLUID)


def entry(text: str, key: str):
    """The value of `key` in a flat OpenFOAM entry list, or None."""
    m = re.search(rf"^\s*{re.escape(key)}\s+(.+?);\s*$", text, re.M)
    return m.group(1).strip() if m else None


def p_rgh_block(text: str) -> str:
    i = text.index("p_rgh")
    j = text.index("}", i)
    return text[i:j + 1]


# #
# the knobs that were missing
# #
def test_the_coarsest_level_is_set_and_not_left_at_ten(fluid_fv):
    got = entry(fluid_fv, "nCellsInCoarsestLevel")
    assert got is not None, "nCellsInCoarsestLevel is still unset, so it defaults to 10"
    assert int(got) == cht.GAMG_COARSEST_CELLS
    assert int(got) >= 1000, (
        f"{got} cells in the coarsest level on a 12,865,748 cell region is still about "
        f"{12865748 // max(int(got), 1)} levels")


def test_the_cycle_count_is_capped(fluid_fv):
    got = entry(fluid_fv, "maxIter")
    assert got is not None, (
        "maxIter is unset, so one hard iteration burns the default 1000 cycles - measured at forty "
        "minutes on the plate")
    assert int(got) == cht.GAMG_MAX_CYCLES
    assert 20 <= int(got) <= 1000


def test_the_smoother_does_not_degrade_across_processor_boundaries(fluid_fv):
    got = entry(fluid_fv, "smoother")
    assert got == "DICGaussSeidel", (
        f"smoother is {got!r}; plain GaussSeidel is block-Jacobi across processor boundaries in "
        f"parallel, which is where the smoothing is lost on a coarse grid over 16 ranks")


@pytest.mark.parametrize("key,want", [
    ("cacheAgglomeration", "true"),
    ("agglomerator", "faceAreaPair"),
    ("mergeLevels", "1"),
    ("nPreSweeps", "1"),
    ("nPostSweeps", "2"),
])
def test_the_rest_of_the_multigrid_is_named_rather_than_defaulted(fluid_fv, key, want):
    assert entry(fluid_fv, key) == want


def test_the_solver_and_tolerances_are_unchanged(fluid_fv):
    b = p_rgh_block(fluid_fv)
    assert entry(b, "solver") == "GAMG"
    assert entry(b, "tolerance") == "1e-9"
    assert entry(b, "relTol") == "0.01"


# #
# it has to be a dictionary OpenFOAM will read, after a 7.6 minute decomposePar
# #
def test_the_braces_balance(fluid_fv):
    assert fluid_fv.count("{") == fluid_fv.count("}"), (
        f"{fluid_fv.count('{')} open against {fluid_fv.count('}')} close: a mis-rendered f-string "
        f"brace is a dictionary the solver refuses to read")
    depth = 0
    for ch in fluid_fv:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            assert depth >= 0, "a closing brace with nothing open"
    assert depth == 0


def test_every_entry_ends_with_a_semicolon(fluid_fv):
    body = fluid_fv[fluid_fv.index("solvers"):]
    for line in body.splitlines():
        t = line.strip()
        if not t or t in ("{", "}") or t.startswith(("solvers", "SIMPLE", "relaxationFactors",
                                                     "p_rgh", '"(U|h|e)"', "fields", "equations")):
            continue
        if t.endswith(("{", "}")) or "{" in t:
            continue
        assert t.endswith(";"), f"entry without a semicolon: {line!r}"


def test_no_key_is_written_twice_in_the_pressure_block(fluid_fv):
    b = p_rgh_block(fluid_fv)
    keys = re.findall(r"^\s*([A-Za-z]\w*)\s+\S", b, re.M)
    keys = [k for k in keys if k != "p_rgh"]
    assert len(keys) == len(set(keys)), f"a key appears twice: {keys}"


def test_no_literal_double_brace_survived_the_f_string(fluid_fv):
    assert "}}" not in fluid_fv and "{{" not in fluid_fv, (
        "an f-string's escaped brace was written out literally")


# #
# the other regions are not touched
# #
@pytest.mark.parametrize("region", ["solid", "chip"])
def test_the_solid_regions_keep_their_own_solver(region):
    t = cht.fv_solution(region)
    assert entry(t, "solver") == "PCG"
    assert entry(t, "preconditioner") == "DIC"
    assert "GAMG" not in t
    assert "maxIter" not in t, "a solid region's energy solve was never the problem"
    assert t.count("{") == t.count("}")


# #
# the evidence has to travel with the numbers
# #
def test_the_measurement_that_bought_these_settings_is_recorded():
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    i = src.index("GAMG_COARSEST_CELLS")
    doc = src[max(0, i - 900):i + 1200]
    for number in ("0.997", "1000", "17.8", "3.37e-10", "12,865,748"):
        assert number in doc, f"the evidence for these settings is missing: {number}"
    assert "window" in doc.lower(), (
        "the window case is what rules out the cell as the cause, and it is not recorded")


def test_the_chunk_size_trap_is_written_down():
    # A chunk costs a solver start, and a solver start on this case builds a 4,434,103 face
    # interface map: about forty minutes before the first energy equation. A small chunk pays it
    # over and over, which is the opposite of what chunking is for.
    doc = cht.chunks.__doc__ or ""
    assert "4,434,103" in doc or "mappedWall" in doc, (
        "nothing records that a chunk costs an interface-map rebuild")
    assert "forty minutes" in doc or "40 min" in doc


def test_the_constants_are_exported_values_and_not_magic_numbers_in_a_string():
    assert isinstance(cht.GAMG_COARSEST_CELLS, int)
    assert isinstance(cht.GAMG_MAX_CYCLES, int)
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    i = src.index("def fv_solution")
    blk = src[i:i + 2500]
    assert "{GAMG_COARSEST_CELLS}" in blk and "{GAMG_MAX_CYCLES}" in blk, (
        "the dictionary hardcodes the numbers instead of reading the constants, so the constants "
        "and the dictionary can drift")
