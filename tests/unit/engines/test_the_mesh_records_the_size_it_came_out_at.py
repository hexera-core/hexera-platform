"""The size a mesh actually came out at, recorded beside the answer it produced.

WHY THIS MATTERS AND IT IS NOT BOOKKEEPING. `convergence.py` is how the discretisation error gets
bounded, and it takes `Grid(label, cells, h, value)` where h is "(meshed volume / cells)^(1/3), THE
MESH'S OWN, not the size that was asked for". A solve report that carries the answer but not the two
numbers h is made of turns a three-mesh study into three solves plus an archaeology problem, on
meshes that get deleted because they cost money to keep.

The distinction h insists on is not theoretical here. The plan priced a 7.7408 um cell for this
part; the mesh delivered 8.3858 um, measured. Asking the plan what the x axis was would put three
points at the wrong three places.

bodyfit_solve.py lives in devtools/ and is not importable as a package, so it is loaded by path.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_BS = Path(__file__).resolve().parents[3] / "devtools" / "semiconductor" / "bodyfit_solve.py"


def _load():
    spec = importlib.util.spec_from_file_location("_bodyfit_sizes_under_test", _BS)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bs():
    if not _BS.is_file():
        pytest.skip(f"no {_BS}")
    return _load()


def check_log(cells, volume, *, with_cells=True, with_volume=True):
    """A checkMesh log, in the shape OpenFOAM actually writes one.

    Both numbers this reads sit in different sections, under different headings, and the cell count
    shares its indentation with `cell zones:` three lines below it.
    """
    stats = [
        "Mesh stats",
        "    points:           13923",
        "    faces:            37240",
        "    internal faces:   34000",
    ]
    if with_cells:
        stats.append(f"    cells:            {cells}")
    stats += [
        "    faces per cell:   5.82353",
        "    boundary patches: 6",
        "    point zones:      0",
        "    face zones:       0",
        "    cell zones:       1",
        "",
        "Overall number of cells of each type:",
        f"    hexahedra:     {cells}",
        "    prisms:        0",
        "    polyhedra:     0",
        "",
        "Checking topology...",
        "    Boundary definition OK.",
        "    Cell to face addressing OK.",
        "",
        "Checking geometry...",
        "    Overall domain bounding box (0.0199 0.0216 0.0404) (0.0207 0.0231 0.0412)",
        "    Mesh has 3 geometric (non-empty/wedge) directions (1 1 1)",
        "    Max cell openness = 1.5e-16 OK.",
        "    Max aspect ratio = 3.2 OK.",
    ]
    if with_volume:
        stats.append(
            f"    Min volume = 2.1e-16. Max volume = 4.5e-15.  Total volume = {volume}.  "
            "Cell volumes OK.")
    stats += [
        "    Mesh non-orthogonality Max: 0 average: 0",
        "    Non-orthogonality check OK.",
        "",
        "Mesh OK.",
        "",
        "End",
        "",
    ]
    return "\n".join(stats)


def run_with(tmp_path, logs):
    """A run directory carrying one checkMesh log per named region."""
    for region, text in logs.items():
        (tmp_path / f"log.checkMesh.{region}").write_text(text)
    return tmp_path


# #
# the two numbers h is made of
# #
def test_the_cell_count_and_the_meshed_volume_come_off_the_log_the_engine_already_wrote(
        bs, tmp_path):
    run = run_with(tmp_path, {"fluid": check_log(2_878_428, "1.2345e-08")})
    sizes = bs.mesh_sizes(run, ["fluid"])
    assert sizes["fluid"]["cells"] == 2_878_428
    assert sizes["fluid"]["volume_m3"] == pytest.approx(1.2345e-08)
    assert sizes["fluid"]["source"] == "log.checkMesh.fluid"


def test_the_cell_count_is_not_confused_with_the_cell_zone_count(bs, tmp_path):
    # `cells:` and `cell zones:` are three lines apart at the same indentation, and one of them is
    # always 1. A loose pattern reads the mesh as having one cell and h as the whole domain.
    run = run_with(tmp_path, {"solid": check_log(55_298_754, "9.9e-07")})
    assert bs.mesh_sizes(run, ["solid"])["solid"]["cells"] == 55_298_754


def test_h_is_the_cube_root_of_volume_over_cells(bs, tmp_path):
    # 8 cells filling 8 cubic metres is a 1 m cell, which is the only arithmetic here worth pinning
    # because getting the exponent upside down still produces a plausible small number.
    run = run_with(tmp_path, {"fluid": check_log(8, "8.0")})
    assert bs.mesh_sizes(run, ["fluid"])["fluid"]["h_m"] == pytest.approx(1.0)


def test_h_is_the_size_the_mesh_came_out_at_not_the_size_that_was_asked_for(bs, tmp_path):
    # The measured case: a 12 x 12 x 12 cell block over a 100.6297 um cube comes out at 8.3858 um,
    # which is NOT the 7.7408 um the plan priced. h has to be the first of those.
    side = 100.6297e-6
    run = run_with(tmp_path, {"fluid": check_log(12 ** 3, repr(side ** 3))})
    h = bs.mesh_sizes(run, ["fluid"])["fluid"]["h_m"]
    assert h == pytest.approx(8.3858e-6, rel=1e-3)
    assert h != pytest.approx(7.7408e-6, rel=1e-3)


# #
# what it does when it cannot tell
# #
def test_a_missing_log_leaves_the_size_unknown_and_says_so_rather_than_raising(bs, tmp_path):
    # The solve has already run by this point. Losing the whole report because a log is absent
    # would throw away the answer to keep the bookkeeping tidy.
    sizes = bs.mesh_sizes(tmp_path, ["fluid", "chip"])
    for r in ("fluid", "chip"):
        assert sizes[r]["cells"] is None
        assert sizes[r]["volume_m3"] is None
        assert sizes[r]["h_m"] is None
        assert "no checkMesh log" in sizes[r]["note"]


def test_a_log_with_no_volume_line_gives_no_h_and_names_what_is_missing(bs, tmp_path):
    run = run_with(tmp_path, {"fluid": check_log(1000, "1.0", with_volume=False)})
    e = bs.mesh_sizes(run, ["fluid"])["fluid"]
    assert e["cells"] == 1000
    assert e["volume_m3"] is None
    assert e["h_m"] is None
    assert "total volume" in e["note"]


def test_a_log_with_no_cell_count_gives_no_h_and_names_what_is_missing(bs, tmp_path):
    run = run_with(tmp_path, {"fluid": check_log(1000, "1.0", with_cells=False)})
    e = bs.mesh_sizes(run, ["fluid"])["fluid"]
    assert e["cells"] is None
    assert e["h_m"] is None
    assert "cell count" in e["note"]


def test_a_truncated_log_does_not_invent_a_size(bs, tmp_path):
    run = run_with(tmp_path, {"fluid": "Create time\n\nCreate mesh for time = constant\n"})
    e = bs.mesh_sizes(run, ["fluid"])["fluid"]
    assert e["cells"] is None and e["volume_m3"] is None and e["h_m"] is None


# #
# the pre-split log, which is the failure that actually happened
# #
def test_three_regions_reporting_the_same_size_is_one_pre_split_checkmesh(bs, tmp_path):
    # MEASURED in the body-fitted audit: checkMesh had been run before splitMeshRegions, so one log
    # described the whole mesh and was read as if it described a region. Three regions of a part do
    # not have the same cell count and the same volume, so this is reported rather than recorded.
    same = check_log(59_058_510, "4.2e-06")
    run = run_with(tmp_path, {"fluid": same, "chip": same, "solid": same})
    sizes = bs.mesh_sizes(run, ["fluid", "chip", "solid"])
    for r in ("fluid", "chip", "solid"):
        assert sizes[r]["h_m"] is None, f"{r} kept an h from a pre-split log"
        assert "BEFORE splitMeshRegions" in sizes[r]["note"]
        assert "unknown" in sizes[r]["note"]


def test_regions_that_really_differ_all_keep_their_sizes(bs, tmp_path):
    # The real plate: 2,878,428 fluid, 881,328 chip, 55,298,754 solid. The guard above must not
    # fire on a mesh that is fine, which is every mesh.
    run = run_with(tmp_path, {
        "fluid": check_log(2_878_428, "1.1e-08"),
        "chip": check_log(881_328, "2.2e-08"),
        "solid": check_log(55_298_754, "3.3e-07"),
    })
    sizes = bs.mesh_sizes(run, ["fluid", "chip", "solid"])
    assert [sizes[r]["cells"] for r in ("fluid", "chip", "solid")] == [
        2_878_428, 881_328, 55_298_754]
    for r in ("fluid", "chip", "solid"):
        assert sizes[r]["h_m"] is not None
        assert "note" not in sizes[r]


def test_two_regions_matching_by_cell_count_alone_is_not_the_pre_split_case(bs, tmp_path):
    # Two regions CAN have the same cell count, from a symmetric block stack. It is the cell count
    # and the volume together that cannot coincide, so matching on the count alone would refuse a
    # good mesh.
    run = run_with(tmp_path, {
        "fluid": check_log(1_000_000, "1.1e-08"),
        "chip": check_log(1_000_000, "7.4e-08"),
    })
    sizes = bs.mesh_sizes(run, ["fluid", "chip"])
    assert sizes["fluid"]["h_m"] is not None
    assert sizes["chip"]["h_m"] is not None


# #
# wired, not merely present
# #
def test_the_report_actually_carries_the_sizes():
    # A measured failure mode on this codebase: `native._as_dict` dropped the layer gate, so the
    # gate existed, passed its own tests, and nothing read it. A size nobody writes down is the
    # same defect, and the report dict is a literal, so this is where it is checked.
    text = _BS.read_text()
    assert '"sizes": mesh_sizes(' in text, "mesh_sizes is never called when the report is written"
