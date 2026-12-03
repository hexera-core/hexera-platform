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

The solid block is here for the same reason and is checked the same way. On the delivered case,
`/mnt/work/run/log.solve-20` on the mesh box shows three h solves per outer iteration at 2, 13 and
348 iterations, and `/mnt/work/run/system/solid/fvSolution` there is `solver PCG; preconditioner
DIC; tolerance 1e-10; relTol 0.01;`. Neither path is in this repo. Every value the solid GAMG block
writes is bound below, because deleting `nCellsInCoarsestLevel` from it silently restores the
coarsest-level-10 pathology this file was opened for.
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
# the solid regions get the same multigrid, and every value in their block is bound here
# #
def he_block(text: str) -> str:
    """The `"(h|e)"` entry of a solid or chip fvSolution."""
    i = text.index('"(h|e)"')
    j = text.index("}", i)
    return text[i:j + 1]


@pytest.mark.parametrize("region", [cht.SOLID])
def test_the_solid_energy_solve_is_multigrid(region):
    b = he_block(cht.fv_solution(region))
    assert entry(b, "solver") == "GAMG", (
        "the solid h equation is what is left of the per-outer-iteration cost once the pressure "
        "block above is fixed: PCG with DIC is the arrangement that took 348 iterations for the "
        "factor of 100 relTol 0.01 asks for")
    assert entry(b, "preconditioner") is None, (
        "GAMG takes a smoother, not a preconditioner; a leftover `preconditioner DIC` is a key "
        "OpenFOAM ignores and a reader does not")


@pytest.mark.parametrize("region", [cht.SOLID])
def test_the_solid_coarsest_level_is_set_and_not_left_at_ten(region):
    got = entry(cht.fv_solution(region), "nCellsInCoarsestLevel")
    assert got is not None, (
        "nCellsInCoarsestLevel is unset on a 43,011,962 cell region, so it defaults to 10 - the "
        "same pathology as the 0.997-per-cycle p_rgh above, on a region 3.3x larger")
    assert int(got) == cht.GAMG_COARSEST_CELLS
    assert int(got) >= 1000, (
        f"{got} cells in the coarsest level on a 43,011,962 cell region is still about "
        f"{43011962 // max(int(got), 1)} levels")


@pytest.mark.parametrize("region", [cht.SOLID])
def test_the_solid_smoother_does_not_degrade_across_processor_boundaries(region):
    got = entry(cht.fv_solution(region), "smoother")
    assert got == "DICGaussSeidel", (
        f"smoother is {got!r}; plain GaussSeidel is block-Jacobi across processor boundaries in "
        f"parallel, which is where a coarse grid spread over 16 ranks loses its smoothing")


@pytest.mark.parametrize("region", [cht.SOLID])
@pytest.mark.parametrize("key,want", [
    ("cacheAgglomeration", "true"),
    ("agglomerator", "faceAreaPair"),
    ("mergeLevels", "1"),
    ("nPreSweeps", "1"),
    ("nPostSweeps", "2"),
])
def test_the_rest_of_the_solid_multigrid_is_named_rather_than_defaulted(region, key, want):
    assert entry(cht.fv_solution(region), key) == want


@pytest.mark.parametrize("region", [cht.SOLID, cht.CHIP])
def test_the_solid_tolerances_are_the_ones_the_delivered_case_ran(region):
    b = he_block(cht.fv_solution(region))
    assert entry(b, "tolerance") == "1e-10"
    assert entry(b, "relTol") == "0.01", (
        "relTol is already 0.01 in the delivered case's own system/solid/fvSolution, so it is not "
        "a lever, and moving it here would stop the GAMG comparison being single-variable")


@pytest.mark.parametrize("region", [cht.SOLID])
def test_the_solid_cycle_count_is_left_at_the_default(region):
    assert entry(cht.fv_solution(region), "maxIter") is None, (
        "a maxIter on the solid changes the stopping behaviour as well as the solver, so a faster "
        "arm could be a cap that fired rather than a win - which is not a measurement")


@pytest.mark.parametrize("region", [cht.SOLID, cht.CHIP])
def test_the_solid_dictionary_is_one_openfoam_will_read(region):
    t = cht.fv_solution(region)
    assert t.count("{") == t.count("}"), (
        f"{t.count('{')} open against {t.count('}')} close: a mis-rendered f-string brace is a "
        f"dictionary the solver refuses to read")
    assert "}}" not in t and "{{" not in t, "an f-string's escaped brace was written out literally"
    keys = re.findall(r"^\s*([A-Za-z]\w*)\s+\S", he_block(t), re.M)
    assert len(keys) == len(set(keys)), f"a key appears twice: {keys}"


@pytest.mark.parametrize("region", [cht.SOLID, cht.CHIP])
def test_a_solid_region_is_not_handed_the_fluid_blocks(region):
    t = cht.fv_solution(region)
    assert "p_rgh" not in t, "a solid region has no pressure equation to solve"
    assert "momentumPredictor" not in t, "a solid region has no momentum equation either"


# #
# what the solid block's settings cost, cited rather than asserted from memory
# #
def test_the_solid_block_cites_the_log_and_the_dictionary_it_was_priced_from():
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    i = src.index("THE PLATE SOLID'S ENERGY EQUATION")
    doc = src[i:i + 6000]
    for fragment in ("log.solve-20", "No Iterations 348",
                     "solver PCG; preconditioner DIC; tolerance 1e-10; relTol 0.01;"):
        assert fragment in doc, f"the cited evidence for this block is missing: {fragment}"
    assert "WALL CLOCK PER OUTER ITERATION, NOT ITERATION COUNT" in doc, (
        "a GAMG No Iterations is a V-cycle, so a fall in the iteration count is not the result; "
        "the experiment's measurement has to be stated and it is not")
    assert "REPORTED, NOT MEASURED IN THIS REPO" in doc, (
        "the numbers that came off the box and are in no file here have to be labelled as reports")


# #
# and the region the multigrid block is NOT written to, which is what makes the arm one variable
# #
def test_the_chip_keeps_dic_pcg_so_the_gamg_arm_changes_one_region():
    """The chip is not multigrid, and that is the whole single-variable claim.

    MEASURED DEFECT. This branch was `else:`, and `cht.py` writes
    `(f"system/{r}/fvSolution", fv_solution(r))` for every solid region, so the GAMG block landed
    in `system/chip/fvSolution` as well and the two files rendered byte-identical. Every number in
    the block is the plate's: it prices itself at 43,011,962 cells against the chip's 3,180,800,
    and its early-warning rule keys off "the solid's 231,602 polyhedra" where the chip mesh has
    ZERO (MESH_REGISTER.md).

    AND IT COST THE EXPERIMENT ITS SINGLE VARIABLE, which is the part that matters. The cited log
    has two solid h solves per outer iteration, one at 348 iterations and one at 13. With both
    regions switched, a run whose seconds per outer iteration did not fall could not separate a
    solid-GAMG failure from a chip-GAMG regression.
    """
    solid = cht.fv_solution(cht.SOLID)
    chip = cht.fv_solution(cht.CHIP)
    assert solid != chip, (
        "the plate solid and the chip render the SAME fvSolution, so the GAMG arm changes two "
        "regions and cannot be read as a single-variable result")
    b = he_block(chip)
    assert entry(b, "solver") == "PCG", (
        f"the chip's energy solver is {entry(b, 'solver')!r}; the cited log has it finishing in 13 "
        f"iterations, so there is nothing here for a V-cycle to win")
    assert entry(b, "preconditioner") == "DIC"
    for key in ("nCellsInCoarsestLevel", "smoother", "agglomerator", "cacheAgglomeration",
                "mergeLevels", "nPreSweeps", "nPostSweeps"):
        assert entry(chip, key) is None, (
            f"the chip's block carries GAMG's {key}, so the multigrid block is still being written "
            f"to a region none of its numbers describe")
    assert "GAMG" not in chip, "GAMG appears in the chip's dictionary"


def test_an_extra_solid_region_defaults_to_dic_pcg_rather_than_to_multigrid():
    """A solid region this module has never measured gets the conservative block, not the plate's.

    `spec.solid_regions` is a list, so a case can carry a third solid. The GAMG block is priced on
    one region's measured 348 iterations and 43,011,962 cells, and applying it to a region nobody
    has measured would be applying a number to a thing it does not describe - which is exactly the
    defect the chip case above records.
    """
    other = cht.fv_solution("heatsink")
    assert entry(he_block(other), "solver") == "PCG"
    assert "GAMG" not in other


def test_both_multigrid_comments_quote_the_same_face_area_and_it_is_the_cell_s_own():
    # The x-normal face is the delivered cell's y by z, and both the fluid comment and the solid
    # one quote it as the reason faceAreaPair coarsens along x. They disagreed by 4 um2 once, in
    # the same file, which is the drift that makes a reader stop trusting the rest of the number.
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    quoted = re.findall(r"x-normal\D{0,60}?([\d,]{5,}) um2", src)
    assert len(quoted) == 2, f"the face area should be quoted in both comments, found {quoted}"
    assert quoted[0] == quoted[1], f"the two comments disagree about the same face: {quoted}"
    area = 107.1357 * 100.6036      # the cell's y and z, docs/semiconductor/COMMENSURABILITY.md
    assert int(quoted[0].replace(",", "")) == round(area), (
        f"the comment says {quoted[0]} um2 and 107.1357 x 100.6036 um is {area:.2f}")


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
    # A chunk costs a solver start, and a solver start on this case builds the coolant-to-metal
    # mappedWall map. A small chunk pays it over and over, which is the opposite of what chunking
    # is for, so the cost has to be written where the chunk size gets chosen.
    #
    # THIS TEST USED TO REQUIRE THE WRONG NUMBER. It asserted "forty minutes", which was a 2.6x
    # understatement: the first ExecutionTime is 6351.8 s on the 500-division plate and 6616.17 s
    # on the 497, about 1.8 h. A docstring is where a chunk size gets decided, so an understatement
    # there is exactly the figure that would justify a small chunk - and a test demanding it is
    # worse than no test, because it refuses the correction.
    doc = cht.chunks.__doc__ or ""
    assert "4,434,103" in doc or "mappedWall" in doc, (
        "nothing records that a chunk costs an interface-map rebuild")
    assert "6351.8" in doc or "6616.17" in doc, (
        "the docstring does not carry a measured solver-start cost")
    assert "forty minutes" not in doc and "40 min" not in doc, (
        "the forty-minute figure is refuted by the two first-ExecutionTime measurements and must "
        "not come back")


def test_the_constants_are_exported_values_and_not_magic_numbers_in_a_string():
    assert isinstance(cht.GAMG_COARSEST_CELLS, int)
    assert isinstance(cht.GAMG_MAX_CYCLES, int)
    src = (ROOT / "devtools" / "semiconductor" / "cht.py").read_text(encoding="utf-8")
    i = src.index("def fv_solution")
    blk = src[i:i + 2500]
    assert "{GAMG_COARSEST_CELLS}" in blk and "{GAMG_MAX_CYCLES}" in blk, (
        "the dictionary hardcodes the numbers instead of reading the constants, so the constants "
        "and the dictionary can drift")
