# Responsibility: Verify CHAT-llm13 stage 3b, the delivered CFD mesh place by place (engines/place_index_cfd): the wall
# cut into regions, each with its surface face width, the wall's first cell and first layer and the layers counted there
# (the census's own figures), its quality from the viewer's own fields (the real payload's shape: per patch, one value
# per wall face), y+ only with the run's viscous length; attached to a polyMesh viewer response from the workspace;
# and the chat's lookup finds a region by a pick's signature or a point.
# Boundaries: a small written polyMesh; the census itself is test_layer_census's.
from __future__ import annotations

import base64

import numpy as np
from tests.unit.engines.test_layer_census import _write_column_mesh

from meshpipeline.application import mesh_lookup as ML
from meshpipeline.engines import place_index_cfd as PC

LAYERED = [0.05, 0.06, 0.072, 1.0, 1.0, 1.0]
ROLES = {"wall": "wall", "side": "patch"}


def _fields(n_wall: int) -> dict:
    """The viewer's quality fields in the real payload's shape (render/face_quality, edd4be8b): per patch, one float32
    per boundary face, base64."""
    no = np.linspace(10.0, 75.0, n_wall).astype("<f4")
    b64 = lambda v: base64.b64encode(np.asarray(v, "<f4").tobytes()).decode()  # noqa: E731
    return {"basis": "owner_cell_max",
            "metrics": {"non_ortho": {"label": "non-orthogonality", "limit": 70.0, "max": 75.0},
                        "skewness": {"label": "skewness", "limit": 4.0, "boundary_limit": 20.0, "max": 0.5}},
            "patches": {"wall": {"count": n_wall, "non_ortho_b64": b64(no),
                                 "skewness_b64": b64(np.full(n_wall, 0.5)), "cell_faces_b64": ""}}}


def test_the_wall_is_indexed_by_region_with_its_first_cell_layers_and_quality(tmp_path):
    pm = tmp_path / "constant" / "polyMesh"
    _write_column_mesh(pm, LAYERED, nx=6)
    idx = PC.build(pm, roles=ROLES, quality_fields=_fields(36), layers_asked=3)
    assert idx["kind"] == "polymesh" and idx["wall_patches"] == ["wall"] and idx["layers_asked"] == 3
    rows = idx["faces"]
    assert 1 < len(rows) <= PC.MAX_REGIONS and sum(r["wall_faces"] for r in rows.values()) == 36
    one = next(iter(rows.values()))
    assert one["patch"] == "wall" and one["face_width_mm"][1] == 1000.0
    assert one["first_cell_mm"][1] == 50.0 and one["first_layer_mm"] == 50.0
    assert one["layers"]["asked"] == 3 and one["layers"]["mean_found"] == 3.0
    assert one["quality"]["skewness"]["limit"] == 4.0 and one["quality"]["skewness"]["boundary_limit"] == 20.0 and "non_ortho" in one["quality"]
    assert sum(r["quality"]["non_ortho"]["past_limit"] for r in rows.values()) >= 1
    assert "y_plus" not in one and "viscous length" in idx["y_plus_not_held"]
    withy = PC.build(pm, roles=ROLES, layers_asked=3, visc_m=1e-4)
    assert "y_plus" in next(iter(withy["faces"].values())) and "y_plus_not_held" not in withy


def test_no_layers_asked_still_gives_the_first_cell_and_no_layer_figures(tmp_path):
    pm = tmp_path / "constant" / "polyMesh"
    _write_column_mesh(pm, [1.0, 1.0, 1.0], nx=3)
    one = next(iter(PC.build(pm, roles=ROLES)["faces"].values()))
    assert one["first_cell_mm"][1] == 1000.0 and "layers" not in one and "first_layer_mm" not in one


def test_it_is_attached_to_a_polymesh_viewer_response_and_found_by_a_pick_or_a_point(tmp_path):
    pm = tmp_path / "constant" / "polyMesh"
    _write_column_mesh(pm, LAYERED, nx=6)
    resp = {"kind": "polymesh", "patches": [{"name": "wall", "type": "wall"}, {"name": "side", "type": "patch"}]}
    PC.attach(resp, tmp_path, {"quality": {"layers_requested": 3}, "patch_types": ROLES})
    idx = ML.index_of({"surface": resp})
    assert idx and idx["layers_asked"] == 3
    # a CAD face picked near the wall's corner (its signature, metres) is matched to the region there
    pick = {"id": "Face_7", "label": "Face 7", "sig": {"centroid_m": [0.5, 0.5, 0.0], "area_m2": 1.0,
                                                      "normal": [0, 0, -1]}}
    at = ML.built_at(idx, [pick])
    got = at["faces"]["Face_7"]
    assert got["matched"]["region"].startswith("wall@") and got["first_cell_mm"][1] == 50.0
    near = ML.look(idx, {"point_mm": [5500, 5500, 0], "radius_mm": 1})
    assert near["at_point"]["faces_there"] and all(r["patch"] == "wall" for r in near["at_point"]["faces_there"].values())
    seen = ML.overview(idx)
    assert seen["fewest_layers"][0]["mean_found"] == 3.0 and seen["tallest_first_cell"][0]["first_cell_mm"][1] == 50.0
    assert seen["layers_asked"] == 3 and "y_plus_not_held" in seen
    assert PC.build(tmp_path / "nothing", roles=ROLES) is None
    other = {"kind": "stl"}
    PC.attach(other, tmp_path, {})
    assert "place_index" not in other
