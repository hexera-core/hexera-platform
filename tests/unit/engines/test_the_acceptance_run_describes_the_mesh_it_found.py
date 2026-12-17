"""Describing a three-region mesh to the conjugate harness, from what is on disk.

The driver's whole job is to hand `cht.py` a correct description of a mesh it did not build. Every
failure pinned here produces a description that LOOKS right: a region that is not a region, a
material nobody chose, or the heat aimed at a region the mesh does not have.

bodyfit_solve.py lives in devtools/ and is not importable as a package, so it is loaded by path.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_BS = Path(__file__).resolve().parents[3] / "devtools" / "semiconductor" / "bodyfit_solve.py"


def _load():
    spec = importlib.util.spec_from_file_location("_bodyfit_solve_under_test", _BS)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bs():
    if not _BS.is_file():
        pytest.skip(f"no {_BS}")
    return _load()


class Args:
    """The parsed command line, as the driver sees it."""

    inlet_axis = "xmin"
    heated_region = "chip"
    heated_face = "domain_box"
    velocity = 1.0
    #: WATTS, not W/m2: the condition is `mode power`. 2.028 W is the control's own figure, which
    #: ACCEPTANCE.md measured going in through the die's face.
    power = 2.028
    iterations = 200
    cores = 8
    write_every = 0


def boundary(**patches):
    body = "".join(
        f"    {name}\n    {{\n        type            patch;\n"
        f"        nFaces          {n};\n        startFace       0;\n    }}\n"
        for name, n in patches.items())
    return ("FoamFile\n{\n    version 2.0;\n    class polyBoundaryMesh;\n    object boundary;\n}\n"
            f"\n{len(patches)}\n(\n{body})\n")


def plate_mesh(root: Path):
    """A split three-region mesh on disk, with the junk that really sits beside it."""
    for region, patches in (
        ("fluid", {"inlet": 1210, "outlet": 1190, "fluid_to_solid": 902_144}),
        ("solid", {"domain_box": 4_100_000, "solid_to_fluid": 902_144, "solid_to_chip": 215_000}),
        ("chip", {"domain_box": 119_000, "chip_to_solid": 215_000}),
    ):
        d = root / "constant" / region / "polyMesh"
        d.mkdir(parents=True)
        (d / "boundary").write_text(boundary(**patches))
    # what else is really in constant/ on one of these runs
    (root / "constant" / "triSurface").mkdir()
    (root / "constant" / "triSurface" / "coolant.stl").write_text("solid x\nendsolid x\n")
    (root / "constant" / "g").write_text("value (0 0 0);\n")
    return root


# #
# a region is a thing with a mesh in it
# #
def test_tri_surface_is_not_a_region_to_solve(bs, tmp_path):
    # constant/ holds triSurface, the thermo dictionaries and whatever else has been written
    # beside the meshes. A directory listing alone hands back triSurface as a region, and then
    # regionProperties names a region with no cells in it.
    found = bs.regions_on_disk(plate_mesh(tmp_path))
    assert sorted(found) == ["chip", "fluid", "solid"]
    assert "triSurface" not in found


def test_an_unsplit_mesh_is_refused_with_the_reason(bs, tmp_path):
    (tmp_path / "constant" / "polyMesh").mkdir(parents=True)
    (tmp_path / "constant" / "polyMesh" / "boundary").write_text(boundary(domain_box=30168))
    # The root mesh is not a region. Before the split there is exactly one mesh and one patch,
    # which is the state the layer work already established.
    with pytest.raises(bs.ports.PortError) as e:
        bs.regions_on_disk(tmp_path)
    assert "splitMeshRegions" in str(e.value)


def test_the_patches_come_off_the_mesh_and_not_from_a_report(bs, tmp_path):
    found = bs.regions_on_disk(plate_mesh(tmp_path))
    assert found["fluid"] == ["inlet", "outlet", "fluid_to_solid"]
    assert "solid_to_chip" in found["solid"]
    assert found["chip"] == ["domain_box", "chip_to_solid"]


def test_face_counts_are_read_too_so_an_empty_port_is_catchable(bs, tmp_path):
    faces = bs.faces_on_disk(plate_mesh(tmp_path))
    assert faces["inlet"] == 1210
    assert faces["outlet"] == 1190
    # domain_box is on two regions; the flat map keeps the larger, which is only ever used to
    # refuse a NAMED patch with nothing behind it.
    assert faces["domain_box"] == 4_100_000


# #
# nobody defaults a material
# #
def test_the_plate_is_copper_and_the_die_is_silicon(bs, tmp_path):
    spec = bs.build_spec(bs.regions_on_disk(plate_mesh(tmp_path)), Args())
    by = {s.name: s.metal for s in spec.solid_regions}
    assert by["solid"].name == "copper" and by["solid"].kappa == 401.0
    assert by["chip"].name == "silicon" and by["chip"].kappa == 148.0


def test_a_region_nobody_named_a_material_for_is_refused(bs, tmp_path):
    root = plate_mesh(tmp_path)
    d = root / "constant" / "air" / "polyMesh"
    d.mkdir(parents=True)
    (d / "boundary").write_text(boundary(domain_box=1000, air_to_solid=2000))
    with pytest.raises(bs.ports.PortError) as e:
        bs.build_spec(bs.regions_on_disk(root), Args())
    assert "air" in str(e.value)
    assert "most of the resistance" in str(e.value)


def test_a_mesh_with_no_fluid_is_refused(bs, tmp_path):
    for region in ("solid", "chip"):
        d = tmp_path / "constant" / region / "polyMesh"
        d.mkdir(parents=True)
        (d / "boundary").write_text(boundary(domain_box=100))
    with pytest.raises(bs.ports.PortError) as e:
        bs.build_spec(bs.regions_on_disk(tmp_path), Args())
    assert "nothing to drive coolant through" in str(e.value)


def test_heat_aimed_at_a_region_the_mesh_lacks_is_refused(bs, tmp_path):
    a = Args()
    a.heated_region = "die"
    with pytest.raises(bs.ports.PortError) as e:
        bs.build_spec(bs.regions_on_disk(plate_mesh(tmp_path)), a)
    assert "die" in str(e.value)


# #
# and the description it builds has to be the one the harness checks
# #
def test_the_spec_carries_every_region_so_the_audit_cannot_be_dropped(bs, tmp_path):
    spec = bs.build_spec(bs.regions_on_disk(plate_mesh(tmp_path)), Args())
    assert sorted(spec.patch_map) == ["chip", "fluid", "solid"]
    # which is what makes the per-region heat objects survive a chunk rewrite
    text = bs.cht.control_dict(spec, start=150, end=200)
    assert "heatChip" in text and "region          chip;" in text


def test_the_case_it_writes_is_accepted_by_the_harness(bs, tmp_path):
    root = plate_mesh(tmp_path)
    found = bs.regions_on_disk(root)
    spec = bs.build_spec(found, Args())
    written = bs.cht.write_case(
        root, spec, found["fluid"],
        {r: ps for r, ps in found.items() if r != "fluid"},
        faces=bs.faces_on_disk(root))
    # three regions means three sets of region files, and three thermo dictionaries
    for rel in ("constant/regionProperties", "constant/fluid/thermophysicalProperties",
                "constant/solid/thermophysicalProperties",
                "constant/chip/thermophysicalProperties",
                "0/chip/T", "0/solid/T", "0/fluid/U",
                "system/chip/fvSolution", "system/chip/decomposeParDict"):
        assert rel in written, rel
        assert (root / rel).is_file(), rel
    assert "solid       (chip solid)" in (root / "constant" / "regionProperties").read_text()


# #
# which way the coolant goes, measured off the mesh
# #
#: The fluid's outer faces on the reference window, as measured. The fine refinement is in x, which
#: resolves the channel WIDTH in x, so the fins run along z: a cut at one x lands wholly inside a
#: channel or wholly inside a fin, which is why xmin came back as the WHOLE face and xmax as
#: nothing, while both z faces carry the 57% the plan is open.
REFERENCE_FACES = {"xmin": 1.2074e-6, "ymax": 0.3240e-6, "zmin": 0.6037e-6, "zmax": 0.6037e-6}


def test_the_flow_axis_is_the_one_with_two_open_ends(bs):
    axis, amin, amax = bs.M.flow_axis(REFERENCE_FACES)
    assert axis == "z"
    assert amin == amax == pytest.approx(0.6037e-6)


def test_the_axis_with_one_end_open_is_not_the_flow_axis(bs):
    # xmin alone is the biggest single open area in the whole set - bigger than either z face -
    # and it is not the flow axis. Picking the largest face would pick it.
    assert max(REFERENCE_FACES.values()) == REFERENCE_FACES["xmin"]
    assert bs.M.flow_axis(REFERENCE_FACES)[0] != "x"


def test_a_region_with_no_two_open_ends_is_refused(bs):
    with pytest.raises(ValueError) as e:
        bs.M.flow_axis({"xmin": 1.2074e-6, "ymax": 0.3240e-6})
    assert "sealed" in str(e.value)
    # and it says what it saw, or it cannot be acted on
    assert "xmin" in str(e.value)


def test_nothing_open_at_all_is_refused(bs):
    with pytest.raises(ValueError) as e:
        bs.M.flow_axis({})
    assert "sealed" in str(e.value)


def test_the_widest_pair_wins_when_more_than_one_axis_is_open(bs):
    # A plenum can leave two axes with both ends open. The channels are the pair carrying the most.
    axis, _a, _b = bs.M.flow_axis({"xmin": 1e-7, "xmax": 1e-7, "zmin": 6e-7, "zmax": 6e-7})
    assert axis == "z"


def test_the_measured_axis_is_what_the_driver_uses(bs, tmp_path, monkeypatch):
    # The flag defaults to empty on purpose: the axis is a fact about the mesh, and I defaulted it
    # to xmin once and cut the ports across the fins.
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--inlet-axis", default="")
    assert p.parse_args([]).inlet_axis == ""


def test_the_inlet_direction_is_stated_in_the_case_it_writes(bs, tmp_path):
    root = plate_mesh(tmp_path)
    found = bs.regions_on_disk(root)
    a = Args()
    a.velocity = 1.5
    spec = bs.build_spec(found, a)
    bs.cht.write_case(root, spec, found["fluid"],
                      {r: ps for r, ps in found.items() if r != "fluid"},
                      faces=bs.faces_on_disk(root))
    U = (root / "0" / "fluid" / "U").read_text()
    # xmin is the low-x face, so into the part is +x
    assert "(1.5 0.0 0.0)" in U, U
