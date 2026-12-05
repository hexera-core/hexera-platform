"""INT-tmp6: the fluid's side of an internal part's staged surface is read face piece by face piece - a CAD
tessellation's long strips are cut to a few wall cells first, so a pipe's outside is never taken for its bore."""
from __future__ import annotations

import math

import numpy as np

from meshpipeline.engines import cad_fidelity as CF


def _surface(T: np.ndarray) -> CF.Surface:
    T = np.asarray(T, float).reshape(-1, 3, 3)
    return CF.Surface(T.reshape(-1, 3), np.arange(3 * len(T)).reshape(-1, 3))


def _pipe(r_in: float, r_out: float, length: float, throat: float, n: int = 24):
    """A thick pipe along x in long strips (metres): its outside a plain cylinder, its bore narrowing to `throat` at
    the middle; the end annuli as wall; a lid on each end of the bore."""
    a = np.linspace(0.0, 2.0 * math.pi, n, endpoint=False)
    xs = np.array([0.0, 0.4, 0.5, 0.6, 1.0]) * length
    rb = np.array([r_in, r_in, throat, r_in, r_in])

    def ring(x, r):
        return np.stack([np.full(n, x), r * np.cos(a), r * np.sin(a)], axis=1)
    wall, inlet, outlet = [], [], []
    o0, o1 = ring(0.0, r_out), ring(length, r_out)
    for i in range(n):
        j = (i + 1) % n
        wall += [[o0[i], o0[j], o1[j]], [o0[i], o1[j], o1[i]]]          # the outside: strips the whole length
    for s in range(len(xs) - 1):
        b0, b1 = ring(xs[s], rb[s]), ring(xs[s + 1], rb[s + 1])
        for i in range(n):
            j = (i + 1) % n
            wall += [[b0[i], b1[j], b0[j]], [b0[i], b1[i], b1[j]]]       # the bore, facing in
    i0, i1 = ring(0.0, r_in), ring(length, r_in)
    for i in range(n):
        j = (i + 1) % n
        wall += [[i0[i], o0[j], o0[i]], [i0[i], i0[j], o0[j]]]          # the end annuli
        wall += [[i1[i], o1[i], o1[j]], [i1[i], o1[j], i1[j]]]
        inlet.append([[0.0, 0.0, 0.0], i0[i], i0[j]])
        outlet.append([[length, 0.0, 0.0], i1[j], i1[i]])
    return {"wall": _surface(wall), "inlet": _surface(inlet), "outlet": _surface(outlet)}


def test_long_faces_are_cut_to_the_length_asked_and_keep_their_area():
    s = _pipe(0.010, 0.013, 0.200, 0.002)["wall"]
    f = CF.fine_faces(s, 0.002)
    C = f.corners()
    e = np.max([np.linalg.norm(C[:, k] - C[:, (k + 1) % 3], axis=1) for k in range(3)], axis=0)
    assert e.max() <= 0.002 + 1e-12
    assert abs(f.areas().sum() - s.areas().sum()) < 1e-9 and f.n > s.n


def test_short_faces_are_left_as_they_are():
    s = _pipe(0.010, 0.013, 0.200, 0.002)["inlet"]
    assert CF.fine_faces(s, 1.0) is s


def _outside_share(parts, cell):
    wet = CF.wetted_side(parts, ["inlet", "outlet"], cell)
    assert wet is not None
    c = wet.centroids()
    r = np.linalg.norm(c[:, 1:], axis=1)
    a = wet.areas()
    return a[r > 0.01025].sum() / a.sum(), a[(r < 0.006) & (np.abs(c[:, 0] - 0.1) < 0.02)].sum()


def test_the_fluids_side_of_a_thin_walled_throat_pipe_is_its_bore_not_its_outside():
    # a wall half a wall cell thick, its outside in 200 mm strips: read at the strips' centroids alone, half the
    # surface kept was the pipe's outside; cut first, the bore is kept and the outside is not
    parts = _pipe(0.010, 0.0105, 0.200, 0.002)
    cell = 0.001
    raw_share, _ = _outside_share(parts, cell)
    share, throat = _outside_share({k: CF.fine_faces(v, CF.FINE_EDGE_CELLS * cell) for k, v in parts.items()}, cell)
    assert raw_share > 0.3
    assert share < 0.05 and throat > 0
