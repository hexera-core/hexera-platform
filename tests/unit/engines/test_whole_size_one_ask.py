# Responsibility: Verify NOTE-41: a size typed for the whole mesh and read again by the parts reader (for the part, the
# rest or the whole file, or at the same size) is one ask with one row, never "replaced on the part by" itself; and
# the whole mesh's size is measured on its surface triangles (read off the tetrahedra), not on the tetrahedra inside.
# F01 (dev, 11 Dec, "mesh this for stress, 5mm elements overall"): told "0 met, 1 not met - about 6.52 mm".
# Boundaries: synthetic tetrahedra and plans; no model, no mesher.
from __future__ import annotations

import numpy as np
import pytest

from meshpipeline.engines import fea_requirements as FR
from meshpipeline.engines import promises as PK
from meshpipeline.engines.gmsh.abaqus_deck import SolidMesh

SAID = "mesh this for stress, 5mm elements overall"
REQ = {"sizes": {"global_mm": 5.0},
       "rows": [{"id": "r1", "field": "global", "asked": "global element size 5 mm", "quote": SAID}]}


def _whole_promises():
    return PK.build(req=REQ)["promises"]


@pytest.mark.parametrize("entry", [
    {"rest": True},                               # the parts reader's "the rest" - on a one-part file, the part
    {"whole": True},                              # its "the whole file"
    {},                                           # the part, at the very size asked for the whole mesh
])
def test_the_same_size_read_twice_is_one_ask_and_met(entry):
    sizes = {"Part_1": {"min_m": 0.005, "max_m": 0.005, "quote": SAID, **entry}}
    (r,), _ = PK.check_solid(_whole_promises(), sizes, req=REQ, part_ids=["Part_1"])
    assert r["outcome"] == PK.MET, r
    plan = {"user_sizes": sizes}
    assert FR.replaced_global(plan, 5.0) is None


def test_a_part_given_another_size_still_replaces_the_whole_mesh_size():
    sizes = {"Part_1": {"min_m": 0.003, "max_m": 0.003, "quote": "3 mm on the bracket"}}
    (r,), _ = PK.check_solid(_whole_promises(), sizes, req=REQ, part_ids=["Part_1"])
    assert r["outcome"] == PK.NOT_MET and "given 3 mm instead" in r["said"]
    assert FR.replaced_global({"user_sizes": sizes}, 5.0) == {"mm": 3.0, "quote": "3 mm on the bracket"}
    # the parts reader's "the rest" at another size is still the whole mesh's size read again, not a replacement
    assert FR.replaced_global({"user_sizes": {"Part_1": {**sizes["Part_1"], "rest": True}}}, 5.0) is None


def _two_tets() -> SolidMesh:
    """A regular tetrahedron of 10 mm edges and a flat one on its base, its top 1 mm above the base's centre."""
    a = [(0, 0, 0), (10, 0, 0), (5, 8.660254, 0)]
    pts = a + [(5, 2.886751, 8.164966), (5, 2.886751, -1.0)]
    return SolidMesh(node_ids=np.arange(1, 6), xyz=np.array(pts, dtype=float) * 1e-3,
                     elements=np.array([[1, 2, 3, 4], [1, 3, 2, 5]], dtype=np.int64),
                     element_volume=np.ones(2, dtype=np.int64), faces={})


def test_the_whole_mesh_size_is_measured_on_the_surface_triangles():
    mesh = _two_tets()
    size, centre = FR._surface_size(mesh)
    assert len(size) == len(centre) == 6                 # the shared base is inside: not on the surface
    side = np.linalg.norm(np.array([5, 2.886751, -1.0]))  # the flat one's edges to its top
    want = np.median([10.0] * 3 + [(10.0 + 2 * side) / 3] * 3)
    assert FR.typical_size(mesh) == pytest.approx(want, rel=1e-5)
    # the tetrahedra's own mean edge would read otherwise
    tet = np.median([10.0, (30.0 + 3 * side) / 6])
    assert abs(tet - want) > 0.3
    # no tetrahedra: the recorded edges are measured
    assert FR._surface_size(object()) is None
