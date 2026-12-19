"""INT-tmp48: a triangle file wound the wrong way is turned outward, never refused (19 Dec lab: a box duct with its
inner faces pointing into the metal stepped aside "seed in metal")."""
from __future__ import annotations

import numpy as np

from meshpipeline.cad import triangle_solid as TS


def _box(lo, hi) -> np.ndarray:
    """A closed box's 12 triangles, wound outward."""
    x0, y0, z0 = lo
    x1, y1, z1 = hi
    v = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], float)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (2, 3, 7, 6), (1, 2, 6, 5), (3, 0, 4, 7)]
    tris = []
    for a, b, c, d in quads:
        tris += [(a, b, c), (a, c, d)]
    return v[np.array(tris)]


def _volume(T: np.ndarray) -> float:
    a, b, c = T[:, 0], T[:, 1], T[:, 2]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


def _turn(T: np.ndarray, which) -> np.ndarray:
    T = T.copy()
    T[which] = T[which][:, [0, 2, 1]]
    return T


def test_a_box_wound_partly_inward_is_turned_outward():
    box = _box((0, 0, 0), (2, 3, 4))
    bad = _turn(box, [0, 3, 4, 9])
    out, facts = TS.outward(bad)
    assert abs(_volume(out) - 24.0) < 1e-9
    assert facts["turned"] == 4 and facts["pieces"] == 1 and facts["left"] == 0
    # wound inside out as a whole: every triangle turned
    out, facts = TS.outward(_turn(box, slice(None)))
    assert abs(_volume(out) - 24.0) < 1e-9 and facts["turned"] == 12
    # already outward: nothing changes
    out, facts = TS.outward(box)
    assert np.array_equal(out, box) and facts["turned"] == 0


def test_a_cavity_wall_faces_into_the_cavity():
    outer, inner = _box((0, 0, 0), (10, 10, 10)), _box((2, 2, 2), (8, 8, 8))
    # the cavity drawn wound like a body (outward from its own middle): material volume read as 1000 + 216
    out, facts = TS.outward(np.concatenate([outer, inner]))
    assert abs(_volume(out) - (1000.0 - 216.0)) < 1e-6 and facts["turned"] == 12 and facts["pieces"] == 2
    # drawn right: kept
    right = np.concatenate([outer, _turn(inner, slice(None))])
    out, facts = TS.outward(right)
    assert np.array_equal(out, right) and facts["turned"] == 0


def test_an_open_piece_stays_as_drawn():
    open_box = _turn(_box((0, 0, 0), (1, 1, 1)), [0])[2:]          # a face missing, one triangle turned
    out, facts = TS.outward(open_box)
    assert np.array_equal(out, open_box) and facts["left"] == 1 and facts["turned"] == 0


def test_the_staging_reads_a_wrongly_wound_file_turned(tmp_path):
    from meshpipeline.cad import internal_surface as IS
    from meshpipeline.cad.stl_io import write_stl_binary
    from meshpipeline.cad.triangle_solid import read_triangles
    outer, inner = _box((0, 0, 0), (10, 10, 10)), _box((2, 2, 2), (8, 8, 8))
    src = tmp_path / "input.stl"
    write_stl_binary(src, np.concatenate([outer, inner]) * 1e-3)
    path, tris = IS._outward_surface(src, read_triangles(src))
    assert path == tmp_path / ("input" + IS.OUTWARD_SUFFIX) and path.exists()
    assert abs(_volume(read_triangles(path)) - 784e-9) < 1e-12 and abs(_volume(tris) - 784e-9) < 1e-12
    # a file already outward is read as it is, no copy
    good = tmp_path / "good.stl"
    write_stl_binary(good, outer * 1e-3)
    path, _tris = IS._outward_surface(good, read_triangles(good))
    assert path == good and not (tmp_path / ("good" + IS.OUTWARD_SUFFIX)).exists()


def test_the_metal_test_reads_the_part_turned(tmp_path):
    """The fluid's point in a box duct's bore is not in the metal, however its wall was wound."""
    from meshpipeline.cad.stl_io import write_stl_binary
    from meshpipeline.engines.bodyfit.internal import seed_in_metal
    outer, inner = _box((0, 0, 0), (10, 10, 10)), _box((2, 2, 2), (8, 8, 8))
    write_stl_binary(tmp_path / "input.stl", np.concatenate([outer, inner]) * 1e-3)
    assert seed_in_metal(tmp_path, {"interior_point": [5e-3, 5e-3, 5e-3]}, {}) is None
    assert seed_in_metal(tmp_path, {"interior_point": [1e-3, 1e-3, 1e-3]}, {}) == [1.0, 1.0, 1.0]
