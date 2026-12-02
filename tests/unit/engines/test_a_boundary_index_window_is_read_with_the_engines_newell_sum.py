# Responsibility: The devtools scripts that measure a window of a boundary index read it with the engine's own Newell sum and not a copy of it.
# Owns: window_geometry in devtools/semiconductor/bodyfit_quant_scan.py, bodyfit_delivered_width.py and bodyfit_delivered_wall.py.
# Boundaries: the gather only. face_geometry's own arithmetic is measure.py's tests' business.
"""Three devtools scripts each hand-rolled the same scalar Newell loop over a boundary index.

`measure.face_geometry` already owns that arithmetic, and `patch_geometry` and `internal_faces`
read every mesh in this chain through it. Three further copies in devtools are three things that
drift, and a drift here is a wrong wall position and a wrong channel width with nothing to compare
them against. The loop was also 94,806 to 109,138 faces/s against the helper's 3.30 M to 4.10 M,
measured in WSL on the delivered fluid index's 16,622,416 faces, which over the 44 windows
`bodyfit_quant_scan.py` scans was 8.3938 to 8.5213 s of the 13.22 to 14.44 s that script took.

The scripts now gather their scattered window into one packed array and hand it to
`face_geometry`, because that helper takes a CONTIGUOUS face range. Two things have to hold for
that to be a refactor rather than a fourth implementation, and both are pinned here:

  1. the gather returns EXACTLY what a per-face Newell sum over the same faces returns, on mixed
     vertex counts and not only on the quads the real windows happen to contain
  2. the three scripts' gathers are the same code, so one of them cannot quietly become a fourth
     implementation again

The reference below takes its norm with `np.linalg.norm(nvec, axis=1)`, the way `_unit_and_area`
does. MEASURED on the delivered fluid index, 2026-12-02 in WSL: against a per-face
`np.linalg.norm(nrm[k])` on a 1-D 3-vector, which numpy sends to a BLAS dot, 30 of a scattered
1,315-face selection differed by exactly 1 ulp and all 30 had all THREE normal components nonzero.
The area VECTORS were identical at a max difference of 0.0 for every vertex count present, 4
through 8, so the ulp is the norm's reduction and not the gather, and pinning the gather is what
these tests are for.
"""
from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import measure as M

DEVTOOLS = Path(__file__).resolve().parents[3] / "devtools" / "semiconductor"
SCRIPTS = ("bodyfit_quant_scan.py", "bodyfit_delivered_width.py", "bodyfit_delivered_wall.py")

#: The scalar loop all three carried. If it comes back, these tests stop being about anything.
OLD_LOOP = "(a[1] - b[1]) * (a[2] + b[2])"


def _window_geometry(name: str):
    """The `window_geometry` defined in one devtools script, compiled on its own.

    By `ast` and not by import: `bodyfit_delivered_wall.py` does its work at module level and would
    go looking for a 767 MB boundary index and a customer STL the moment it was imported.
    """
    path = DEVTOOLS / name
    src = path.read_text()
    for node in ast.parse(src).body:
        if isinstance(node, ast.FunctionDef) and node.name == "window_geometry":
            ns: dict = {"np": np, "M": M}
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
            return ns["window_geometry"]
    raise AssertionError(f"no window_geometry in {path}")


def _body_source(name: str) -> str:
    """One script's `window_geometry` source past its docstring, so the comparison is of CODE."""
    path = DEVTOOLS / name
    src = path.read_text()
    node = next(n for n in ast.parse(src).body
                if isinstance(n, ast.FunctionDef) and n.name == "window_geometry")
    return ast.get_source_segment(src, node).split('"""')[2]


def _index(seed: int = 11):
    """A boundary index's three arrays: float32 points, per-face vertex counts, packed conn.

    Float32 points because that is what `points.f32` holds and what the scripts widen, and mixed
    vertex counts because a real index is not all quads: the delivered coolant index carries
    16,585,309 quads, 34,953 pentagons, 2,039 hexagons, 113 of 7 and 2 of 8.
    """
    rng = np.random.default_rng(seed)
    counts = np.array([3, 4, 4, 5, 4, 6, 4, 8, 4, 7, 4, 5, 3, 4, 6], dtype=np.int64)
    pts = np.asarray(rng.uniform(-0.03, 0.06, size=(int(counts.sum()) + 40, 3)), dtype=np.float32)
    conn = np.asarray(rng.permutation(len(pts))[:int(counts.sum())], dtype=np.uint32)
    off = np.zeros(len(counts) + 1, dtype=np.int64)
    np.cumsum(counts, out=off[1:])
    return pts, counts, conn, off


def _reference(pts, conn, off, ix):
    """Per-face Newell, the loop the three scripts carried, with `_unit_and_area`'s own norm."""
    nvec = np.zeros((len(ix), 3))
    for k, f in enumerate(ix):
        v = np.asarray(pts[np.asarray(conn[off[f]:off[f + 1]], dtype=np.int64)], dtype=float)
        n = np.zeros(3)
        for i in range(len(v)):
            a, b = v[i], v[(i + 1) % len(v)]
            n[0] += (a[1] - b[1]) * (a[2] + b[2])
            n[1] += (a[2] - b[2]) * (a[0] + b[0])
            n[2] += (a[0] - b[0]) * (a[1] + b[1])
        nvec[k] = 0.5 * n
    area = np.linalg.norm(nvec, axis=1)
    unit = nvec / np.where(area[:, None] > 0, area[:, None], 1.0)
    return unit, area


@pytest.mark.parametrize("name", SCRIPTS)
def test_the_gather_is_bit_identical_to_a_per_face_newell_sum(name):
    """A SCATTERED window, which is the only kind a boundary index selection ever is."""
    pts, counts, conn, off = _index()
    ix = np.array([0, 3, 4, 5, 7, 9, 11, 14], dtype=np.int64)
    assert sorted(set(counts[ix].tolist())) == [3, 4, 5, 6, 7, 8], "the window must mix shapes"

    unit, area = _window_geometry(name)(ix, pts, counts, conn, off)
    ref_unit, ref_area = _reference(pts, conn, off, ix)

    assert np.array_equal(area, ref_area)
    assert np.array_equal(unit, ref_unit)


@pytest.mark.parametrize("name", SCRIPTS)
def test_a_contiguous_window_and_the_whole_index_are_read_the_same_way(name):
    """The gather must not depend on the window being scattered, or on where it starts."""
    pts, counts, conn, off = _index(seed=4)
    fn = _window_geometry(name)
    for ix in (np.arange(len(counts)), np.arange(4, 9), np.array([len(counts) - 1])):
        unit, area = fn(np.asarray(ix, dtype=np.int64), pts, counts, conn, off)
        ref_unit, ref_area = _reference(pts, conn, off, np.asarray(ix, dtype=np.int64))
        assert np.array_equal(area, ref_area), f"{name} on window {ix}"
        assert np.array_equal(unit, ref_unit), f"{name} on window {ix}"


@pytest.mark.parametrize("name", SCRIPTS)
def test_a_collapsed_face_gets_no_direction_rather_than_a_nan(name):
    """`_unit_and_area`'s guard has to survive the gather.

    A zero-area face through `nvec / 0` is NaN in all three components, and NaN clears every bar in
    `gates.py` because a comparison against NaN is False in both directions.
    """
    pts = np.array([[0.0, 0.0, 0.0], [1e-3, 0.0, 0.0], [1e-3, 1e-3, 0.0], [0.0, 1e-3, 0.0],
                    [2e-3, 2e-3, 2e-3]], dtype=np.float32)
    counts = np.array([4, 4], dtype=np.int64)
    # Face 1 is four copies of one point, so its area vector is exactly zero.
    conn = np.array([0, 1, 2, 3, 4, 4, 4, 4], dtype=np.uint32)
    off = np.array([0, 4, 8], dtype=np.int64)

    unit, area = _window_geometry(name)(np.array([0, 1], dtype=np.int64), pts, counts, conn, off)
    assert area[1] == 0.0
    assert np.array_equal(unit[1], np.zeros(3))
    assert np.isfinite(unit).all()
    assert area[0] > 0.0


def test_the_three_scripts_share_one_gather_and_carry_no_newell_loop():
    """The whole point. Three copies of this arithmetic are three things that drift."""
    bodies = {name: _body_source(name) for name in SCRIPTS}
    first = bodies[SCRIPTS[0]]
    for name, body in bodies.items():
        assert body == first, f"{name}'s gather has drifted from {SCRIPTS[0]}'s"
    assert "face_geometry" in first
    for name in SCRIPTS:
        src = (DEVTOOLS / name).read_text()
        loops = [ln for ln in src.splitlines()
                 if OLD_LOOP in ln and not ln.lstrip().startswith("#")]
        assert not loops, f"{name} has a hand-rolled Newell sum again: {loops}"
