# Responsibility: Verify VER-26: the size-smoothness figures read a graded mesh as smooth and a mesh whose cell size jumps across flat wall as not, the figure reaches the verdict's table as a production limit, and the live line never calls a flow mesh good from its angle and skewness alone.
# Boundaries: engines/size_smoothness on generated ascii polyMeshes (structured hex grids with chosen cell widths); no OpenFOAM.
from __future__ import annotations

from pathlib import Path

import numpy as np

from meshpipeline.contracts import narration as N
from meshpipeline.engines import size_smoothness as SS
from meshpipeline.engines import verdict_limits as VL


def _grid(case: Path, xs, ys, zs, *, wall_skip: bool = False) -> None:
    """A structured hex grid on the given node coordinates as an ascii polyMesh: the y = ys[0] side is the patch
    "wall" (type wall), the y = ys[-1] side "ground" (type wall), the rest "sides" (type patch)."""
    xs, ys, zs = (np.asarray(v, dtype=float) for v in (xs, ys, zs))
    nx, ny, nz = len(xs) - 1, len(ys) - 1, len(zs) - 1

    def pid(i, j, k):
        return (i * (ny + 1) + j) * (nz + 1) + k

    def cid(i, j, k):
        return (i * ny + j) * nz + k

    P = np.array([[x, y, z] for x in xs for y in ys for z in zs])
    internal = []
    for i in range(nx):
        for j in range(ny):
            for k in range(nz):
                if i + 1 < nx:
                    internal.append((cid(i, j, k), cid(i + 1, j, k),
                                     [pid(i + 1, j, k), pid(i + 1, j + 1, k), pid(i + 1, j + 1, k + 1), pid(i + 1, j, k + 1)]))
                if j + 1 < ny:
                    internal.append((cid(i, j, k), cid(i, j + 1, k),
                                     [pid(i, j + 1, k), pid(i, j + 1, k + 1), pid(i + 1, j + 1, k + 1), pid(i + 1, j + 1, k)]))
                if k + 1 < nz:
                    internal.append((cid(i, j, k), cid(i, j, k + 1),
                                     [pid(i, j, k + 1), pid(i + 1, j, k + 1), pid(i + 1, j + 1, k + 1), pid(i, j + 1, k + 1)]))
    internal.sort(key=lambda t: (t[0], t[1]))
    wall, ground, sides = [], [], []
    for i in range(nx):
        for k in range(nz):
            wall.append((cid(i, 0, k), [pid(i, 0, k), pid(i + 1, 0, k), pid(i + 1, 0, k + 1), pid(i, 0, k + 1)]))
            ground.append((cid(i, ny - 1, k), [pid(i, ny, k), pid(i, ny, k + 1), pid(i + 1, ny, k + 1), pid(i + 1, ny, k)]))
    for j in range(ny):
        for k in range(nz):
            sides.append((cid(0, j, k), [pid(0, j, k), pid(0, j, k + 1), pid(0, j + 1, k + 1), pid(0, j + 1, k)]))
            sides.append((cid(nx - 1, j, k), [pid(nx, j, k), pid(nx, j + 1, k), pid(nx, j + 1, k + 1), pid(nx, j, k + 1)]))
    for i in range(nx):
        for j in range(ny):
            sides.append((cid(i, j, 0), [pid(i, j, 0), pid(i, j + 1, 0), pid(i + 1, j + 1, 0), pid(i + 1, j, 0)]))
            sides.append((cid(i, j, nz - 1), [pid(i, j, nz), pid(i + 1, j, nz), pid(i + 1, j + 1, nz), pid(i, j + 1, nz)]))
    faces = [f for _o, _n, f in internal] + [f for _o, f in wall + ground + sides]
    owner = [o for o, _n, _f in internal] + [o for o, _f in wall + ground + sides]
    nei = [n for _o, n, _f in internal]
    pm = case / "constant" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)

    def write(name, cls, items):
        body = "\n".join(items)
        (pm / name).write_text(f"FoamFile\n{{ version 2.0; format ascii; class {cls}; object {name}; }}\n"
                               f"{len(items)}\n(\n{body}\n)\n")

    write("points", "vectorField", [f"({x:.9g} {y:.9g} {z:.9g})" for x, y, z in P])
    write("faces", "faceList", [f"4({' '.join(str(v) for v in f)})" for f in faces])
    write("owner", "labelList", [str(o) for o in owner])
    write("neighbour", "labelList", [str(n) for n in nei])
    start = len(internal)
    rows = [("wall", "wall", len(wall)), ("ground", "wall", len(ground)), ("sides", "patch", len(sides))]
    blocks = []
    for name, typ, n in rows:
        blocks.append(f"{name}\n{{\n    type {typ};\n    nFaces {n};\n    startFace {start};\n}}")
        start += n
    (pm / "boundary").write_text("FoamFile\n{ version 2.0; format ascii; class polyBoundaryMesh; object boundary; }\n"
                                 f"{len(rows)}\n(\n" + "\n".join(blocks) + "\n)\n")


def _graded(n: int, first: float, growth: float) -> np.ndarray:
    return np.r_[0.0, np.cumsum(first * growth ** np.arange(n))]


def test_a_graded_grid_reads_smooth(tmp_path):
    xs = _graded(12, 1.0, 1.2)
    _grid(tmp_path, xs, _graded(6, 1.0, 1.2), _graded(4, 1.0, 1.0))
    rec = SS.measure(tmp_path, skip=("ground",), volume=True)
    assert rec is not None and rec["rule"] == "VER-26"
    assert rec["volume_jump_share"] == 0.0
    assert rec["wall_patch_share"] == 0.0 and rec["wall_front_edges"] == 0


#: a wide flat wall of 20 mm cells with a strip of 1 mm columns across its middle, far from its rim: the size jumps
#: 4.5x from one wall face to the next on flat wall, with no feature of the part anywhere near
_COARSE = 20.0 * np.arange(11)
_PATCHY_X = np.r_[_COARSE, 200.0 + np.arange(1, 21) * 1.0, 220.0 + _COARSE[1:]]
_LONG_Z = 20.0 * np.arange(31)


def test_a_size_jump_across_flat_wall_far_from_any_feature_is_patchwork(tmp_path):
    _grid(tmp_path, _PATCHY_X, _graded(2, 1.0, 1.0), _LONG_Z)
    rec = SS.measure(tmp_path, skip=("ground",), volume=True)
    assert rec["volume_jump_share"] > 0.0          # 20x in volume across the strip's sides: past one octree level
    assert rec["wall_front_edges"] == 2 * 30          # the strip's two sides, thirty faces long each
    # the parts of those sides more than EXPLAIN_CELLS of the 20 mm face from the rim follow no feature
    assert 0 < rec["wall_lone_edges"] < rec["wall_front_edges"]
    assert rec["wall_patch_share"] > 0.05


def test_a_size_jump_next_to_the_rim_follows_it(tmp_path):
    # the fine strip against the wall's rim (an opening's edge): a band refined round a feature, not patchwork
    xs = np.r_[np.arange(7) * 1.0, 6.0 + np.arange(1, 7) * 20.0]
    _grid(tmp_path, xs, _graded(4, 1.0, 1.0), _graded(3, 1.0, 1.0))
    rec = SS.measure(tmp_path, skip=("ground",))
    assert rec["wall_front_edges"] == 3 and rec["wall_lone_edges"] == 0 and rec["wall_patch_share"] == 0.0


def test_a_ground_plane_is_left_out_of_the_wall_figure(tmp_path):
    _grid(tmp_path, _PATCHY_X, _graded(2, 1.0, 1.0), _LONG_Z)
    with_ground = SS.measure(tmp_path)
    without = SS.measure(tmp_path, skip=("ground",))
    assert with_ground["wall_front_edges"] == 2 * without["wall_front_edges"]


def test_the_row_is_in_the_verdict_for_every_flow_mesher():
    for engine in ("snappy", "cfmesh", "bodyfit", "netgen", "vmtk", "gmsh"):
        assert any(r.key == SS.QUALITY_KEY for r in VL.limits_for(engine, "internal", layers_planned=False)), engine
    assert not any(r.key == SS.QUALITY_KEY for r in VL.limits_for("gmsh", "", layers_planned=False))


def _inputs(share):
    q = {"cells": 1000, "max_non_ortho": 40.0, "max_skewness": 1.0,
         SS.QUALITY_KEY: {"rule": SS.RULE, "wall_patch_share": share, "volume_jump_share": 0.0}}
    return VL.inputs_for(engine="cfmesh", topology="internal", manifest={"quality": q, "mesh_mode": "cfmesh",
                                                                       "flow_topology": "internal"}, valid=True)


def test_a_patchwork_wall_misses_the_limit_and_says_so():
    from meshpipeline.contracts.decision_record import missed_limits, verdict
    bad = _inputs(3.0 * SS.WALL_FRONT_LIMIT)
    missed = [r for r in missed_limits(bad) if r["key"] == SS.QUALITY_KEY]
    assert missed and "jumps" in VL.words(missed[0]) and "of the wall" in VL.words(missed[0])
    assert verdict(bad)[0] != "pass"
    good = _inputs(0.5 * SS.WALL_FRONT_LIMIT)
    assert not [r for r in missed_limits(good) if r["key"] == SS.QUALITY_KEY]


def test_an_unmeasured_mesh_decides_nothing():
    from meshpipeline.contracts.decision_record import missed_limits
    q = {"cells": 1000, "max_non_ortho": 40.0}
    rows = missed_limits(VL.inputs_for(engine="snappy", topology="external", manifest={"quality": q}, valid=True))
    assert not [r for r in rows if r["key"] == SS.QUALITY_KEY]


def test_the_live_line_is_good_only_from_the_whole_verdict():
    from meshpipeline.pipeline.executor import _cfd_past_limits
    q = {"cells": 2081224, "max_non_ortho": 44.5, "max_skewness": 1.9}
    # angle and skewness alone: built, never "good"
    assert N.quality_line(q) == "The mesh is built: 2,081,224 cells, worst non-orthogonality 44°, worst skewness 1.9."
    patchy = {**q, SS.QUALITY_KEY: {"rule": SS.RULE, "wall_patch_share": 3.0 * SS.WALL_FRONT_LIMIT,
                                    "volume_jump_share": 0.0}}
    m = {"quality": patchy, "mesh_mode": "cfmesh", "flow_topology": "internal"}
    past = _cfd_past_limits(m)
    assert past and N.quality_line(patchy, past_limits=past).startswith("The mesh is built: 2,081,224 cells")
    assert N.quality_line(patchy, past_limits=past).endswith("past a limit; the result lists it.")
    even = {**patchy, SS.QUALITY_KEY: {**patchy[SS.QUALITY_KEY], "wall_patch_share": 0.0}}
    past = _cfd_past_limits({**m, "quality": even})
    assert past == [] and N.quality_line(even, past_limits=past).startswith("Quality looks good")
    assert _cfd_past_limits({"quality": {"fea": {"plan": "p"}}}) is None
