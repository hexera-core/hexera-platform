# Responsibility: Verify the Compare grid's light payload (render/grid_payload): at most the cap of faces, the same
#   shape of payload, the part's shape kept, every measure carried with the worst never thinned out of sight.
from __future__ import annotations

import base64
import time

import numpy as np
import pytest

from meshpipeline.render import grid_payload as G


def _f32(b64: str) -> np.ndarray:
    return np.frombuffer(base64.b64decode(b64), dtype=np.float32)


def _sphere_patches(n_lat: int, n_lon: int, r: float = 0.05):
    """A UV sphere split in two patches (upper and lower half), quads as polygon records, metres."""
    lat = np.linspace(0.0, np.pi, n_lat + 1)
    lon = np.linspace(0.0, 2 * np.pi, n_lon + 1)[:-1]
    P = np.array([[r * np.sin(a) * np.cos(b), r * np.sin(a) * np.sin(b), r * np.cos(a)] for a in lat for b in lon])
    quads = {"upper": [], "lower": []}
    for i in range(n_lat):
        for j in range(n_lon):
            k0, k1 = i * n_lon + j, i * n_lon + (j + 1) % n_lon
            q = [k0, k0 + n_lon, k1 + n_lon, k1]
            quads["upper" if i < n_lat // 2 else "lower"].append(q)
    patches, qf = [], {"metrics": {"skewness": {"label": "skewness", "limit": 4.0, "family": "shape"},
                                   "scaled_jacobian": {"label": "sj", "limit": 0.1, "low": True, "family": "shape"},
                                   "size": {"label": "cell size", "unit": "m", "family": "size"}},
                       "patches": {}}
    rng = np.random.default_rng(1)
    for name, qs in quads.items():
        used = sorted({v for q in qs for v in q})
        loc = {v: i for i, v in enumerate(used)}
        recs = []
        for q in qs:
            recs += [4] + [loc[v] for v in q]
        patches.append({"name": name, "type": "wall", "face_count": len(qs),
                        "points_b64": base64.b64encode(P[used].astype("<f4").tobytes()).decode(),
                        "polys_b64": base64.b64encode(np.asarray(recs, dtype="<u4").tobytes()).decode()})
        sk = rng.uniform(0.0, 1.0, len(qs))
        sj = rng.uniform(0.5, 1.0, len(qs))
        if name == "upper":
            sk[7] = 9.0                       # one bad face: it must stay in sight
            sj[11] = 0.01
        qf["patches"][name] = {"count": len(qs), "skewness_b64": base64.b64encode(sk.astype("<f4").tobytes()).decode(),
                               "scaled_jacobian_b64": base64.b64encode(sj.astype("<f4").tobytes()).decode(),
                               "size_b64": base64.b64encode(np.full(len(qs), 0.001, "<f4").tobytes()).decode(),
                               "cell_faces_b64": base64.b64encode(np.full(len(qs), 6, np.uint8).tobytes()).decode()}
    return {"kind": "polymesh", "mesh_units": "m", "cell_stats": {}, "patches": patches, "quality_fields": qf,
            "place_index": {"x": 1}}


def _area(surface) -> float:
    tot = 0.0
    for p in surface["patches"]:
        pts, tris, _o = G._faces_of_patch(p)
        tot += float(0.5 * np.linalg.norm(np.cross(pts[tris[:, 1]] - pts[tris[:, 0]], pts[tris[:, 2]] - pts[tris[:, 0]]),
                                          axis=1).sum())
    return tot


def test_a_payload_under_the_cap_comes_back_as_it_is():
    s = _sphere_patches(10, 20)
    g = G.grid_of(s, cap=10_000)
    assert g["grid"] == {"thinned": False, "faces": 200}
    assert g["patches"] == s["patches"]


def test_the_grid_holds_the_cap_keeps_the_shape_and_every_array_lines_up():
    s = _sphere_patches(160, 320)                                      # 51,200 faces
    t0 = time.monotonic()
    g = G.grid_of(s, cap=5_000)
    took = time.monotonic() - t0
    assert g["grid"]["thinned"] is True and g["grid"]["from_faces"] == 51_200
    assert g["grid"]["faces"] <= 5_000 and g["grid"]["faces"] > 1_000
    assert [p["name"] for p in g["patches"]] == ["upper", "lower"]
    assert "place_index" not in g and g["kind"] == "polymesh" and g["mesh_units"] == "m"
    # the shape: the same area within 5 % and every point near the sphere
    assert _area(g) == pytest.approx(_area(s), rel=0.05)
    for p in g["patches"]:
        pts, _t, _o = G._faces_of_patch(p)
        assert np.allclose(np.linalg.norm(pts, axis=1), 0.05, rtol=0.03)
        row = g["quality_fields"]["patches"][p["name"]]
        assert row["count"] == p["face_count"]
        for key in ("skewness_b64", "scaled_jacobian_b64", "size_b64"):
            assert len(_f32(row[key])) == p["face_count"]
        assert "cell_faces_b64" not in row
    up = g["quality_fields"]["patches"]["upper"]
    assert float(np.nanmax(_f32(up["skewness_b64"]))) == pytest.approx(9.0)        # the worst kept
    assert float(np.nanmin(_f32(up["scaled_jacobian_b64"]))) == pytest.approx(0.01)  # low: the smallest kept
    assert np.allclose(_f32(up["size_b64"]), 0.001)                                  # a size by its mean
    assert g["quality_fields"]["metrics"] == s["quality_fields"]["metrics"]
    assert took < 5.0


def test_a_triangle_payload_is_thinned_too():
    rng = np.random.default_rng(0)
    s = _sphere_patches(80, 160)
    # the same sphere as a kind=stl triangle soup (positions_b64), one patch
    tris = []
    for p in s["patches"]:
        pts, t, _o = G._faces_of_patch(p)
        tris.append(pts[t])
    flat = np.concatenate(tris).astype("<f4")
    soup = {"kind": "stl", "mesh_units": "m", "patches": [{"name": "body", "type": "wall", "tri_count": len(flat),
                                                          "positions_b64": base64.b64encode(flat.tobytes()).decode()}],
            "quality_fields": {"metrics": {"cad_gap_mm": {"label": "distance to CAD", "unit": "mm", "family": "size"}},
                               "patches": {"body": {"count": len(flat), "cad_gap_mm_b64": base64.b64encode(
                                   rng.uniform(0, 0.01, len(flat)).astype("<f4").tobytes()).decode()}}}}
    g = G.grid_of(soup, cap=4_000)
    assert g["grid"]["faces"] <= 4_000
    p = g["patches"][0]
    assert p["face_count"] == g["quality_fields"]["patches"]["body"]["count"]
    assert "positions_b64" not in p and p["points_b64"] and p["polys_b64"]
