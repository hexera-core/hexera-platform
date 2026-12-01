"""Naming the two ends of the coolant, and the ways that goes wrong quietly.

The engine delivers a mesh whose whole outer boundary is one patch, on purpose. Anything that
wants to drive the mesh has to cut the ends out of it, and every failure pinned here leaves a mesh
that LOOKS driveable: a port with no faces, both ends taken by one slab, or a utility that resolved
its dictionary somewhere else and said nothing.

split_ports.py lives in devtools/ and is not importable as a package, so it is loaded by path.
"""
import importlib.util
import re
import sys
from pathlib import Path

import pytest

_SP = Path(__file__).resolve().parents[3] / "devtools" / "semiconductor" / "split_ports.py"


def _load():
    spec = importlib.util.spec_from_file_location("_split_ports_under_test", _SP)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def sp():
    if not _SP.is_file():
        pytest.skip(f"no {_SP}")
    return _load()


def slabs(text):
    """Every `boxToFace` box in a topoSetDict, as (lo, hi) triples of floats.

    One parser, with a real pattern, because splitting the line on punctuation picked up the
    trailing semicolon and failed for a reason that had nothing to do with what was being tested.
    """
    out = []
    for line in text.splitlines():
        m = re.search(r"box\s*\(([^)]*)\)\s*\(([^)]*)\)", line)
        if not m:
            continue
        lo = [float(v) for v in m.group(1).split()]
        hi = [float(v) for v in m.group(2).split()]
        out.append((lo, hi))
    return out


#: The real plate window, from the blockMeshDict the engine wrote for job bodyfit-plate-12010638.
PLATE_BOUNDS = ((0.0361, 0.0938), (0.0196816581676, 0.02311), (0.0286, 0.0786))


def plate_ports(sp, **kw):
    args = {"axis": "x", "low": 0.0361, "high": 0.0938, "bounds": PLATE_BOUNDS,
            "inlet_at": "low"}
    args.update(kw)
    return sp.Ports(**args)


def boundary(**patches):
    """A polyMesh/boundary file with the given patches, in OpenFOAM's own layout."""
    body = "".join(
        f"    {name}\n    {{\n        type            patch;\n"
        f"        nFaces          {n};\n        startFace       0;\n    }}\n"
        for name, n in patches.items())
    return ("FoamFile\n{\n    version 2.0;\n    format ascii;\n    class polyBoundaryMesh;\n"
            "    object boundary;\n}\n\n"
            f"{len(patches)}\n(\n{body})\n")


# #
# the dictionaries have to say what they look like they say
# #
def test_the_face_sets_are_the_outer_patch_narrowed_to_one_plane(sp):
    text = plate_ports(sp).topo_set_dict()
    # new from the patch, THEN narrowed. The other way round - a box first, the patch as the
    # subset - takes internal faces into the set on the first action.
    first = text.index("action new")
    assert text.index("patchToFace") < text.index("boxToFace")
    assert first < text.index("action subset")
    assert "patch domain_box;" in text
    assert text.count("action new") == 2 and text.count("action subset") == 2


def test_each_slab_is_a_slab_and_not_an_infinite_plane(sp):
    # A box unbounded on the cross axes would reach the whole mesh, and `boxToFace` would hand
    # back every face whose centre is at that x - including internal ones if the set were not
    # already narrowed to the patch.
    boxes = slabs(plate_ports(sp).topo_set_dict())
    assert len(boxes) == 2
    for lo, hi in boxes:
        # thin on x, the full domain plus a whisker on y and z
        assert hi[0] - lo[0] == pytest.approx(2 * sp.SLAB_M)
        assert hi[1] - lo[1] > 0.003
        assert hi[2] - lo[2] > 0.049


def test_the_two_slabs_are_at_the_two_different_ends(sp):
    xs = [round((lo[0] + hi[0]) / 2, 6) for lo, hi in slabs(plate_ports(sp).topo_set_dict())]
    assert sorted(xs) == [0.0361, 0.0938]


def test_which_end_the_coolant_enters_is_recorded_both_ways(sp):
    low = plate_ports(sp, inlet_at="low")
    high = plate_ports(sp, inlet_at="high")
    assert low.inlet_axis == "xmin"
    assert high.inlet_axis == "xmax"
    # and the sets swap with it, so `inlet` is always the end the coolant comes in at
    def first_box_centre(p):
        lo, hi = slabs(p.topo_set_dict())[0]
        return round((lo[0] + hi[0]) / 2, 6)

    assert first_box_centre(low) == 0.0361
    assert first_box_centre(high) == 0.0938


def test_the_ports_are_patches_and_not_walls(sp):
    # A `wall` carries no flow, and the entire purpose of these two is that it does.
    text = plate_ports(sp).create_patch_dict()
    assert text.count("type patch;") == 2
    assert "wall" not in text
    assert "pointSync false;" in text
    assert "constructFrom set;" in text


def test_no_dict_flag_is_ever_passed_with_a_region(sp):
    # `topoSet -region fluid -dict system/topoSetDict.ports` resolves that path UNDER the region,
    # looks for system/fluid/system/topoSetDict.ports and dies - and the chain around it still
    # exited 0, so nothing downstream called it a failure.
    for _name, cmd in sp.commands():
        assert "-dict" not in cmd, cmd
        assert "-region fluid" in cmd, cmd
    assert [n for n, _ in sp.commands()] == ["topoSet", "createPatch"]


def test_only_the_fluid_is_touched(sp):
    for _name, cmd in sp.commands():
        assert "chip" not in cmd and "solid" not in cmd


# #
# and the boundary file is read back, because that is the only thing worth trusting
# #
def test_a_pruned_outer_patch_is_read_as_absent_and_not_as_zero(sp):
    # `createPatch` PRUNES a patch it has emptied. If every domain_box face on the fluid was one
    # of the two ends then domain_box is gone, and code expecting it with zero faces is wrong in
    # exactly the case that matters.
    after = sp.read_boundary(boundary(inlet=1200, outlet=1200, fluid_to_solid=900000))
    assert "domain_box" not in after
    assert after == {"inlet": 1200, "outlet": 1200, "fluid_to_solid": 900000}
    assert sp.check({"domain_box": 2400}, after) == []


def test_a_port_that_caught_nothing_is_a_problem_and_not_a_pass(sp):
    after = sp.read_boundary(boundary(inlet=1200, fluid_to_solid=900000))
    problems = sp.check({"domain_box": 2400}, after)
    assert any("no outlet patch" in p for p in problems)


def test_faces_are_moved_and_never_invented(sp):
    before = {"domain_box": 2400}
    after = sp.read_boundary(boundary(inlet=1200, outlet=1100, fluid_to_solid=900000))
    problems = sp.check(before, after)
    assert any("100 out" in p for p in problems), problems


def test_one_slab_taking_both_ends_is_caught(sp):
    # A tolerance large enough to reach both planes puts every face in both sets, and createPatch
    # takes them for whichever came first: one port gets everything and the other is pruned to
    # nothing or near it. The face arithmetic alone would not catch the near-it case.
    before = {"domain_box": 2400}
    after = sp.read_boundary(boundary(inlet=2395, outlet=5, fluid_to_solid=900000))
    problems = sp.check(before, after)
    assert any("wildly different sizes" in p for p in problems), problems


def test_two_square_ends_are_accepted(sp):
    before = {"domain_box": 2400}
    after = sp.read_boundary(boundary(inlet=1210, outlet=1190, fluid_to_solid=900000))
    assert sp.check(before, after) == []


def test_the_domain_comes_from_the_dict_the_engine_wrote(sp, tmp_path):
    # Not re-derived and not passed in. The window is whatever blockMesh was given, and a second
    # copy of that arithmetic is a second thing to keep right.
    (tmp_path / "system").mkdir()
    (tmp_path / "system" / "blockMeshDict").write_text(
        "scale 1;\nvertices\n(\n"
        "    (0.0361 0.0196816581676 0.0286)\n    (0.0938 0.0196816581676 0.0286)\n"
        "    (0.0361 0.02311 0.0786)\n    (0.0938 0.02311 0.0786)\n);\n")
    bounds, lo, hi = sp._extent(tmp_path, "x")
    assert (lo, hi) == (0.0361, 0.0938)
    assert bounds[1] == (0.0196816581676, 0.02311)
    assert bounds[2] == (0.0286, 0.0786)


def test_the_two_dicts_land_where_a_region_run_will_find_them(sp, tmp_path):
    written = sp.write(tmp_path, plate_ports(sp))
    assert written == ["system/fluid/topoSetDict", "system/fluid/createPatchDict"]
    for rel in written:
        assert (tmp_path / rel).is_file()
    # the names are the plain utility names, because -dict is not passed
    assert (tmp_path / "system" / "fluid" / "topoSetDict").name == "topoSetDict"
