# Responsibility: Close a CAD-fitted gmsh volume on the hex core's join instead of the far-field box: the thin band of tetrahedra between the layer top (or the bare wall) and the cubes' stepped surface (LAD-cfd-23).
# Owns: the band's gmsh volume, its size field, its named surfaces (the wall, the band's side of the join) and its mesh file.
# Boundaries: runs inside the bodyfit_mesh.py stage process (gmsh already started, the wall and the layers already built by that stage); it changes no layer and decides nothing - the join surface comes from engines/bodyfit/hexcore_block.py.
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (hands over after the layers), engines/bodyfit/runner.py (converts the file and joins it to the cubes).
from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from meshpipeline.engines.bodyfit import hexcore as HX

MM = 1000.0


#: LAD-cfd-tmp28, THE BAND FILLED FROM THE JOIN IN ONE ORDER: the cubes' join surface comes from the castellation run on
#: the job's ranks, so its points and triangles arrive in an order that changes with the core count - and the fill,
#: even on one thread, follows the order it is given (the owner vehicle, the same wall and prisms, 4 vs 8 cores:
#: 1,492,209 vs 1,491,856 band cells). Sorted by position first, the band sees the same input on any machine
JOIN_CANONICAL = True


def canonical_join(xyz: np.ndarray, tris: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The join's points sorted by position and its triangles renumbered, each turned to start at its lowest point
    (its facing kept) and sorted: the same surface in one order whatever order it came in."""
    xyz = np.asarray(xyz, float).reshape(-1, 3)
    tris = np.asarray(tris, np.int64).reshape(-1, 3)
    if not len(xyz):
        return xyz, tris
    span = float(np.ptp(xyz, axis=0).max()) or 1.0
    key = np.round(xyz / (span * 1e-9))
    order = np.lexsort((key[:, 2], key[:, 1], key[:, 0]))
    inv = np.empty(len(order), np.int64)
    inv[order] = np.arange(len(order))
    t = inv[tris]
    r = np.argmin(t, axis=1)
    t = np.stack([t[np.arange(len(t)), (r + k) % 3] for k in range(3)], axis=1)
    t = t[np.lexsort((t[:, 2], t[:, 1], t[:, 0]))]
    return xyz[order], t


#: close_on_join's answer when route P's `generate` lowered the filler's columns where gmsh stopped: fill again
FILL_AGAIN = -1
#: the routes whose band is filled by gmsh's Delaunay filler, as their plain fill is (bodyfit_mesh.volume)
DELAUNAY_ROUTES = ("P1",)


def close_on_join(gmsh, ws: Path, spec: dict, route: str, rec: dict, *, base: list, inner: list[int],
                  layer_vols: list[int], bare_tags: list[int] | tuple = (), stack=None,
                  generate: Callable[[], bool] | None = None,
                  lower: Callable[[np.ndarray], bool] | None = None) -> int:
    """The band volume between `inner` (the layer top and side walls, or the bare wall; route P: its layer stack's
    filler surface) and the join surface, meshed and written to bodyfit_<route>.msh (metres) - or, with route P's
    `stack`, stitched with its prisms into constant/polyMesh. Returns 0, or FILL_AGAIN when `generate` (route P: the
    stage's fill that lowers the columns where gmsh stopped at a point it named, LAD-cfd-19) asks for another fill,
    or raises (the stage's record says why)."""
    geo = gmsh.model.geo
    geo.synchronize()
    j = np.load(ws / HX.JOIN_FILE)
    xyz, tris = np.asarray(j["points"], float), np.asarray(j["tris"], np.int64)
    if JOIN_CANONICAL:
        xyz, tris = canonical_join(xyz, tris)
        rec["join_order_rule"] = RULE_JOIN_ORDER
    # LAD-cfd-tmp1: the band's largest cell is the wall cell; the finer cubes' own join triangles size it finer there
    hband = float(j["band_max_mm"]) if "band_max_mm" in j.files else float(j["cube_min_mm"])
    s_join = gmsh.model.addDiscreteEntity(2)
    off = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    gmsh.model.mesh.addNodes(2, s_join, (np.arange(len(xyz)) + off).tolist(), xyz.ravel().tolist())
    gmsh.model.mesh.addElementsByType(s_join, 2, [], (tris + off).ravel().tolist())
    s_floor = None
    if "floor_axis" in j.files:
        # LAD-cfd-20 + 21: the body stands on the floor; the cut reached it, so the band is closed by its own piece of
        # floor - from the cubes' edge on the floor to the wall's contact with it
        s_floor = _floor_piece(gmsh, j, tris, off, inner, hband, rec)
        vband = geo.addVolume([geo.addSurfaceLoop([s_join, s_floor, *inner])])
    else:
        vband = geo.addVolume([geo.addSurfaceLoop([s_join]), geo.addSurfaceLoop(inner)])
    geo.synchronize()
    # LAD-cfd-23: the band's cells on the layer top (the wall cell, finer under a thin last layer)
    h0 = HX.top_size(float(spec["wall_m"]), HX.last_layer(spec)) * MM
    rec["band_top_mm"] = round(h0, 6)
    hmin = float(spec["min_m"]) * MM
    hcube = hband
    f1 = gmsh.model.mesh.field.add("Distance")
    gmsh.model.mesh.field.setNumbers(f1, "SurfacesList", inner)
    f2 = gmsh.model.mesh.field.add("MathEval")
    # LAD-cfd-tmp44: a counted band grows by BAND_RATIO a cell (the cubes were cut for that); else the plan's rate
    rate = (HX.BAND_RATIO - 1.0) if HX.BAND_COUNTED_ON else float(spec["growth_rate"])
    gmsh.model.mesh.field.setString(f2, "F", f"min({hcube:.9g}, {h0:.9g} + {rate:.9g}*F{f1})")
    counted = []
    if HX.BAND_COUNTED_ON:
        # LAD-cfd-tmp44: the band's first cells take the layer top's own size where they stand (its triangles, read
        # from the nearest top point: an extension that does not fade), then grow by BAND_RATIO a cell to the cube
        fs0 = gmsh.model.mesh.field.add("Extend")
        gmsh.model.mesh.field.setNumbers(fs0, "SurfacesList", list(inner))
        gmsh.model.mesh.field.setNumber(fs0, "DistMax", 1000.0 * hcube)
        gmsh.model.mesh.field.setNumber(fs0, "SizeMax", hcube)
        gmsh.model.mesh.field.setNumber(fs0, "Power", 1.0)
        fc = gmsh.model.mesh.field.add("MathEval")
        gmsh.model.mesh.field.setString(fc, "F", f"min({hcube:.9g}, F{fs0} + {rate:.9g}*F{f1})")
        counted = [fc]
        rec["band_rule"] = HX.RULE_BAND_COUNTED
        rec["band_ratio"] = HX.BAND_RATIO
    grade = HX.band_grade_mm(hcube)
    if grade > 0:
        # LAD-cfd-tmp4: the band's cells grow from each boundary's own triangles (the layer top's, the join's) to the
        # wall cell within BAND_GRADE_CELLS wall cells, not across the whole band (gmsh's interpolation between the
        # two boundaries, which kept the band's cells near the top's size for most of its height)
        fe = gmsh.model.mesh.field.add("Extend")
        gmsh.model.mesh.field.setNumbers(fe, "SurfacesList", [*inner, s_join] + ([s_floor] if s_floor is not None else []))
        gmsh.model.mesh.field.setNumber(fe, "DistMax", grade)
        gmsh.model.mesh.field.setNumber(fe, "SizeMax", hcube)
        gmsh.model.mesh.field.setNumber(fe, "Power", 1.0)
        fm = gmsh.model.mesh.field.add("Min")
        gmsh.model.mesh.field.setNumbers(fm, "FieldsList", [fe, f2, *counted])
        gmsh.model.mesh.field.setAsBackgroundMesh(fm)
        rec["band_grade_mm"] = round(grade, 6)
    elif counted:
        fm = gmsh.model.mesh.field.add("Min")
        gmsh.model.mesh.field.setNumbers(fm, "FieldsList", [f2, *counted])
        gmsh.model.mesh.field.setAsBackgroundMesh(fm)
    else:
        gmsh.model.mesh.field.setAsBackgroundMesh(f2)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    gmsh.option.setNumber("Mesh.MeshSizeMax", hcube)
    gmsh.option.setNumber("Mesh.MeshSizeMin", hmin)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0 if grade > 0 else 1)
    # the join is triangles (its squares split in their plane), so HXT fills the band with no pyramid; a stepped
    # layer end (A3) has square side walls, which only the Delaunay fill closes; route P1 is route P with gmsh's
    # Delaunay filler for a wall HXT could not fill (LAD-cfd-21's probe), so its band takes the Delaunay fill too -
    # on HXT 6 of the 7 P1 cube fills on the board stopped (1 Dec); with the Delaunay band 00052596 and 00074491
    # were delivered with cubes (fewer cells, fewer faces past 70 than their tetrahedra)
    gmsh.option.setNumber("Mesh.Algorithm3D", 1 if bare_tags or route in DELAUNAY_ROUTES else 10)
    gmsh.option.setNumber("Mesh.Optimize", 1)
    gmsh.model.addPhysicalGroup(2, [s[1] for s in base] + list(bare_tags), name=spec["wall_name"])
    gmsh.model.addPhysicalGroup(2, [s_join], name=HX.JOIN_BAND)
    if s_floor is not None:
        gmsh.model.addPhysicalGroup(2, [s_floor], name=str(spec["ground"]["name"]))
    gmsh.model.addPhysicalGroup(3, [vband, *layer_vols], name="fluid")
    rec["filler"] = HX.CUBES
    rec["join_triangles"] = int(len(tris))
    t = time.monotonic()
    if generate is None:
        gmsh.model.mesh.generate(3)
    elif not generate():
        # LAD-cfd-19's refill on the band: the columns where gmsh stopped were lowered; the caller fills again
        return FILL_AGAIN
    rec["volume_s"] = round(time.monotonic() - t, 1)
    types: dict = {}
    for et, etags in zip(*gmsh.model.mesh.getElements(3)[:2], strict=True):
        types[gmsh.model.mesh.getElementProperties(int(et))[0]] = int(len(etags))
    rec["elements3d"] = types
    rec["band_cells"] = int(sum(types.values()))
    flat = _flat_band(gmsh, h0)
    rec["band_flat_tets"] = flat
    if flat and FLAT_MEND:
        flat = _mend_flat(gmsh, h0, vband, rec)
    if not flat and SLIVER_MEND and _mend_slivers(gmsh, vband, rec):
        # the swaps may leave a flat cell: mended as any other
        flat = _flat_band(gmsh, h0)
        if flat and FLAT_MEND:
            flat = _mend_flat(gmsh, h0, vband, rec)
    if flat and stack is not None and lower is not None:
        # LAD-cfd-tmp75: a flat band cell the optimisers could not mend (every corner on the boundary: the layer top
        # pinched against the join there) is mended where it is - the layer columns under it lowered and the band
        # filled again; the cubes and the rest of the stack are kept
        pts = flat_points(gmsh, h0)
        rec.setdefault("band_flat_lowered", []).append({"rule": RULE_FLAT_LOWER, "flat": int(flat),
                                                        "points_mm": [[round(float(x), 4) for x in p] for p in pts[:8]]})
        if lower(pts):
            rec["band_flat_lowered"][-1]["lowered"] = True
            return FILL_AGAIN
    if flat:
        # LAD-cfd-23's guard: a band tetrahedron with no real height (its corners in one plane - on the stepped join, a
        # pinch the cut repair left) is a broken cell; the route is built with plain tetrahedra instead
        raise ValueError(f"{flat} band tetrahedra have no height (under {HX.BAND_HEIGHT_FLOOR:g} of the band's cell)")
    if stack is not None:
        _write_layered(gmsh, ws, spec, stack, xyz, rec, floor=_floor_of(j))
        return 0
    gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
    gmsh.option.setNumber("Mesh.Binary", 0)
    gmsh.option.setNumber("Mesh.SaveAll", 0)
    gmsh.option.setNumber("Mesh.ScalingFactor", 1.0 / MM)
    gmsh.write(str(ws / f"bodyfit_{route}.msh"))
    return 0


#: a point is on the floor when it is this share of the model's span from it (bodyfit_mesh's own box tolerance)
FLOOR_TOL = 1e-6


def flat_tets(X: np.ndarray, T: np.ndarray, size: float) -> int:
    """How many tetrahedra (rows of T into points X) are inverted or flat: a height (3 x volume over the largest face)
    under HX.BAND_HEIGHT_FLOOR of `size`."""
    T = np.asarray(T, np.int64).reshape(-1, 4)
    if not len(T):
        return 0
    a, b, c, d = (np.asarray(X, float)[T[:, k]] for k in range(4))
    vol = np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a) / 6.0
    faces = [np.linalg.norm(np.cross(q - p, r - p), axis=1) / 2.0 for p, q, r in ((a, b, c), (a, b, d), (a, c, d), (b, c, d))]
    height = 3.0 * np.abs(vol) / np.maximum(np.max(faces, axis=0), 1e-300)
    return int(((vol <= 0) | (height < HX.BAND_HEIGHT_FLOOR * float(size))).sum())


def boundary_faces_count(T: np.ndarray) -> int:
    """How many faces of the tetrahedra T are on no other of them (the fill's boundary)."""
    T = np.asarray(T, np.int64).reshape(-1, 4)
    if not len(T):
        return 0
    f = np.sort(np.concatenate([T[:, [1, 2, 3]], T[:, [0, 2, 3]], T[:, [0, 1, 3]], T[:, [0, 1, 2]]]), axis=1)
    _u, c = np.unique(f, axis=0, return_counts=True)
    return int((c == 1).sum())


#: LAD-cfd-tmp75: a flat band cell left after the optimisers lowers the layer columns under it (route P's stack), and
#: the band is filled again - at most bodyfit_mesh.HXT_RETRIES fills in all, as for a crossing gmsh names
RULE_FLAT_LOWER = "LAD-cfd-tmp75"


def flat_points(gmsh, size: float) -> np.ndarray:
    """LAD-cfd-tmp75: the centres (mm) of the band's flat or inverted tetrahedra (flat_tets' test)."""
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.zeros((int(tags.max()) + 1, 3))
    X[tags.astype(np.int64)] = xyz.reshape(-1, 3)
    out = []
    for k, conn in zip(*gmsh.model.mesh.getElements(3)[::2], strict=True):
        if int(k) != 4:
            continue
        T = conn.astype(np.int64).reshape(-1, 4)
        a, b, c, d = (X[T[:, i]] for i in range(4))
        vol = np.einsum("ij,ij->i", np.cross(b - a, c - a), d - a) / 6.0
        faces = [np.linalg.norm(np.cross(q - p, r - p), axis=1) / 2.0
                 for p, q, r in ((a, b, c), (a, b, d), (a, c, d), (b, c, d))]
        height = 3.0 * np.abs(vol) / np.maximum(np.max(faces, axis=0), 1e-300)
        bad = (vol <= 0) | (height < HX.BAND_HEIGHT_FLOOR * float(size))
        if bad.any():
            out.append(X[T[bad]].mean(axis=1))
    return np.concatenate(out) if out else np.zeros((0, 3))


def _flat_band(gmsh, size: float) -> int:
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.zeros((int(tags.max()) + 1, 3))
    X[tags.astype(np.int64)] = xyz.reshape(-1, 3)
    n = 0
    for k, conn in zip(*gmsh.model.mesh.getElements(3)[::2], strict=True):
        if int(k) == 4:
            n += flat_tets(X, conn.astype(np.int64).reshape(-1, 4), size)
    return n


#: LAD-cfd-tmp29, A FLAT BAND CELL IS MENDED WHERE IT IS: a band tetrahedron with no height (a pinch on the stepped
#: join) was a stop for the whole cube core - one such cell on a 1.7 m body gave a mesh of tetrahedra only. Now gmsh's
#: own local optimisers (FLAT_MEND_METHODS: they move and swap the band's cells, never the wall, the layers or the
#: join) run on the band first; only a flat cell they leave is the stop it was
FLAT_MEND = True
RULE_FLAT_MEND = "LAD-cfd-tmp29"
RULE_JOIN_ORDER = "LAD-cfd-tmp28"
FLAT_MEND_METHODS = ("Relocate3D", "Netgen", "")


def _mend_flat(gmsh, size: float, vband: int, rec: dict) -> int:
    """LAD-cfd-tmp29: the band's flat tetrahedra after gmsh's optimisers on the band alone, each method in turn until
    none is left; each method's count recorded (band_flat_mend)."""
    seen: list = []
    flat = _flat_band(gmsh, size)
    for m in FLAT_MEND_METHODS:
        try:
            gmsh.model.mesh.optimize(m, force=True, niter=2, dimTags=[(3, vband)])
        except Exception as exc:  # noqa: BLE001 - an optimiser that stops leaves the band as it was
            seen.append({"method": m or "gmsh", "stopped": str(exc)[:120]})
            continue
        flat = _flat_band(gmsh, size)
        seen.append({"method": m or "gmsh", "flat_left": flat})
        if not flat:
            break
    rec["band_flat_mend"] = seen
    rec["band_flat_mend_rule"] = RULE_FLAT_MEND
    rec["band_flat_tets_left"] = flat
    return flat


#: LAD-cfd-tmp34, A SLIVER IN THE BAND IS MENDED WHERE IT IS: the hull's worst faces (89.7 degrees, about 2,300 past 70)
#: are band tetrahedra all but flat in 0.2-0.3 mm seams, where every corner is on the boundary and gmsh's own pass
#: cannot move them. Netgen's optimiser swaps their faces and edges (the boundary kept) on the band alone; the count of
#: slivers (minSICN under SLIVER_SICN) before and after is recorded, and a pass that stops leaves the band as it was.
#: OFF, MEASURED WORSE: on the hull it took the slivers only 191 -> 179 and the faces past 70 degrees 2,289 -> 5,572
#: (worst 89.77 -> 89.82), for 315 s more (lab, 5 Dec). The seam slivers need a finer wall in the seam, not swaps
SLIVER_MEND = False
RULE_SLIVER_MEND = "LAD-cfd-tmp34"
SLIVER_SICN = 0.02
SLIVER_METHODS = ("Netgen",)


def _slivers(gmsh, vband: int) -> int:
    n = 0
    for et, tags in zip(*gmsh.model.mesh.getElements(3, vband)[:2], strict=True):
        if int(et) == 4 and len(tags):
            q = np.asarray(gmsh.model.mesh.getElementQualities(tags, "minSICN"))
            n += int((q < SLIVER_SICN).sum())
    return n


def _mend_slivers(gmsh, vband: int, rec: dict) -> bool:
    """LAD-cfd-tmp34: the band's slivers, and SLIVER_METHODS run on the band alone when it has any. True when a method
    ran (the band may have changed)."""
    t = time.monotonic()
    try:
        n0 = _slivers(gmsh, vband)
    except Exception as exc:  # noqa: BLE001 - no quality figures: nothing to mend by
        rec["band_slivers"] = {"rule": RULE_SLIVER_MEND, "unmeasured": str(exc)[:100]}
        return False
    out: dict = {"rule": RULE_SLIVER_MEND, "before": n0}
    if n0:
        for m in SLIVER_METHODS:
            try:
                gmsh.model.mesh.optimize(m, force=True, niter=1, dimTags=[(3, vband)])
            except Exception as exc:  # noqa: BLE001 - an optimiser that stops leaves the band as it was
                out.setdefault("stopped", []).append(f"{m}: {str(exc)[:100]}")
        out["after"] = _slivers(gmsh, vband)
    out["seconds"] = round(time.monotonic() - t, 1)
    rec["band_slivers"] = out
    return bool(n0)


def _floor_of(j) -> tuple[int, float] | None:
    return (int(j["floor_axis"]), float(j["floor_mm"])) if "floor_axis" in j.files else None


def boundary_edges(T: np.ndarray) -> np.ndarray:
    """The edges (pairs of node ids) used by exactly one triangle of T (the open rim of a surface)."""
    T = np.asarray(T, np.int64).reshape(-1, 3)
    if not len(T):
        return np.zeros((0, 2), np.int64)
    e = np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    k = np.sort(e, axis=1)
    _u, inv, cnt = np.unique(k, axis=0, return_inverse=True, return_counts=True)
    return e[cnt[inv.ravel()] == 1]


def chain_loops(edges: np.ndarray) -> list[np.ndarray]:
    """Closed loops of node ids from rim edges (each node on one loop meets two rim edges). Raises ValueError on a rim
    that does not close or that touches itself."""
    nxt: dict[int, list[int]] = {}
    for a, b in np.asarray(edges, np.int64).reshape(-1, 2).tolist():
        nxt.setdefault(a, []).append(b)
        nxt.setdefault(b, []).append(a)
    if any(len(v) != 2 for v in nxt.values()):
        raise ValueError("the floor's rim is not a set of simple loops")
    seen: set[int] = set()
    loops = []
    for s0 in nxt:
        if s0 in seen:
            continue
        loop, prev, cur = [s0], -1, s0
        seen.add(s0)
        while True:
            a, b = nxt[cur]
            n = b if a == prev else a
            if n == s0:
                break
            if n in seen:
                raise ValueError("the floor's rim is not a set of simple loops")
            loop.append(n)
            seen.add(n)
            prev, cur = cur, n
        loops.append(np.array(loop, np.int64))
    return loops


def _inside(pt: np.ndarray, poly: np.ndarray) -> bool:
    x, y = float(pt[0]), float(pt[1])
    px, py = poly[:, 0], poly[:, 1]
    qx, qy = np.roll(px, -1), np.roll(py, -1)
    cross = (py > y) != (qy > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xs = px + (y - py) * (qx - px) / (qy - py)
    return bool(np.count_nonzero(cross & (x < xs)) % 2)


def nest_loops(polys: list[np.ndarray]) -> list[tuple[int, list[int]]]:
    """Planar loops (each (k, 2)) grouped into regions by the even-odd rule: [(outer loop, [its hole loops])]. A loop
    inside an even number of others bounds a region; one inside an odd number is a hole of the smallest loop round
    it."""
    n = len(polys)
    inside = [[j for j in range(n) if j != i and _inside(polys[i][0], polys[j])] for i in range(n)]
    area = [abs(float(0.5 * np.sum(p[:, 0] * np.roll(p[:, 1], -1) - np.roll(p[:, 0], -1) * p[:, 1]))) for p in polys]
    out: dict[int, list[int]] = {i: [] for i in range(n) if len(inside[i]) % 2 == 0}
    for i in range(n):
        if len(inside[i]) % 2 == 1:
            parent = min(inside[i], key=lambda q: area[q])
            out.setdefault(parent, []).append(i)
    return sorted(out.items())


def _floor_piece(gmsh, j, tris: np.ndarray, off: int, inner: list[int], h_mm: float, rec: dict) -> int:
    """The band's piece of floor (LAD-cfd-20 + 21): the floor between the cubes' edge on it (the join's open rim) and
    the wall's contact (the inner surface's open rim), triangulated in its plane by gmsh with no new point on either
    rim (each rim segment one mesh edge), its nodes on the rims the join's and the wall's own; facing into the fluid.
    Returns the discrete surface's tag."""
    from scipy.spatial import cKDTree
    ax, at, up = int(j["floor_axis"]), float(j["floor_mm"]), int(j["floor_up"])
    keep = [d for d in range(3) if d != ax]
    tags_all, xyz_all, _p = gmsh.model.mesh.getNodes()
    tags_all = tags_all.astype(np.int64)
    X = np.zeros((int(tags_all.max()) + 1, 3))
    X[tags_all] = xyz_all.reshape(-1, 3)
    # the rims: the join's (its node ids + off are its gmsh tags) and the inner surfaces' (gmsh tags)
    rims = [boundary_edges(tris) + off]
    Ti = []
    for t in inner:
        et, _e, en = gmsh.model.mesh.getElements(2, t)
        Ti += [c.astype(np.int64).reshape(-1, 3) for k, c in zip(et, en, strict=True) if int(k) == 2]
    if Ti:
        rims.append(boundary_edges(np.vstack(Ti)))
    span = float(np.ptp(X[tags_all], axis=0).max()) or 1.0
    tol = FLOOR_TOL * span
    loops: list[np.ndarray] = []
    for E in rims:
        if not len(E):
            continue
        if (np.abs(X[E.ravel(), ax] - at) > tol).any():
            raise ValueError("an open rim of the band lies off the floor")
        loops += chain_loops(E)
    if not loops:
        raise ValueError("the cut reached no floor")
    regions = nest_loops([X[lp][:, keep] for lp in loops])
    cur = gmsh.model.getCurrent()
    gmsh.model.add("hexcore_floor")
    try:
        g = gmsh.model.geo
        pt_of: dict[int, int] = {}
        for lp in loops:
            seg = np.linalg.norm(X[lp] - X[np.roll(lp, -1)], axis=1)
            near = 0.5 * (seg + np.roll(seg, 1))
            for tag, h in zip(lp.tolist(), near.tolist(), strict=True):
                pt_of[tag] = g.addPoint(*X[tag].tolist(), min(h, h_mm))
        curve_loops, lines = [], []
        for lp in loops:
            ls = [g.addLine(pt_of[a], pt_of[b]) for a, b in zip(lp.tolist(), np.roll(lp, -1).tolist(), strict=True)]
            lines += ls
            curve_loops.append(g.addCurveLoop(ls))
        for outer, holes in regions:
            g.addPlaneSurface([curve_loops[outer]] + [curve_loops[h] for h in holes])
        g.synchronize()
        for ln in lines:
            gmsh.model.mesh.setTransfiniteCurve(ln, 2)
        gmsh.option.setNumber("Mesh.MeshSizeMax", h_mm)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 1)
        gmsh.model.mesh.generate(2)
        ft, fx, _ = gmsh.model.mesh.getNodes()
        F = []
        for _dim, sf in gmsh.model.getEntities(2):
            et, _e, en = gmsh.model.mesh.getElements(2, sf)
            F += [c.astype(np.int64).reshape(-1, 3) for k, c in zip(et, en, strict=True) if int(k) == 2]
        Fm = np.vstack(F)
        fx = fx.reshape(-1, 3)
        ft = ft.astype(np.int64)
    finally:
        gmsh.model.remove()
        gmsh.model.setCurrent(cur)
    # the floor's nodes on the rims are the join's and the wall's (by position); the rest are new
    rim_tags = np.array(sorted(pt_of), np.int64)
    d, k = cKDTree(X[rim_tags]).query(fx, k=1)
    on_rim = d <= tol
    new_tag = np.empty(len(ft), np.int64)
    new_tag[on_rim] = rim_tags[k[on_rim]]
    first = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    new_tag[~on_rim] = first + np.arange(int((~on_rim).sum()))
    idx = np.zeros(int(ft.max()) + 1, np.int64)
    idx[ft] = np.arange(len(ft))
    Fl = new_tag[idx[Fm]]
    P3 = np.zeros((int(new_tag.max()) + 1, 3))
    P3[new_tag] = fx
    nrm = np.cross(P3[Fl[:, 1]] - P3[Fl[:, 0]], P3[Fl[:, 2]] - P3[Fl[:, 0]])[:, ax]
    flip = nrm * up < 0
    Fl[flip] = Fl[flip][:, [0, 2, 1]]
    s_floor = gmsh.model.addDiscreteEntity(2)
    gmsh.model.mesh.addNodes(2, s_floor, new_tag[~on_rim].tolist(), fx[~on_rim].ravel().tolist())
    gmsh.model.mesh.addElementsByType(s_floor, 2, [], Fl.ravel().tolist())
    rec.update(floor_triangles=int(len(Fl)), floor_loops=len(loops), floor_regions=len(regions),
               floor_new_nodes=int((~on_rim).sum()))
    return s_floor


def _write_layered(gmsh, ws: Path, spec: dict, stack, join_xyz: np.ndarray, rec: dict,
                   floor: tuple[int, float] | None = None) -> None:
    """Route P with the cubes: the stack's prisms and the band's tetrahedra stitched into constant/polyMesh
    (engines/bodyfit/prism_layers.write_polymesh), the wall and the band's side of the join as its patches. gmsh's
    nodes are matched back to the stack's points by position, as the tetrahedral fill does."""
    import shutil

    from scipy.spatial import cKDTree

    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    from meshpipeline.engines.bodyfit import prism_layers as PL
    P = stack.points()
    span = float(np.ptp(np.vstack([P, join_xyz]), axis=0).max()) or 1.0
    # the band's tetrahedra after the judged quality pass (LAD-cfd-19, bodyfit_mesh.kept_fill)
    Pall, tets, _matched = BM.kept_fill(gmsh, stack, rec, float(rec.get("band_top_mm") or float(spec["wall_m"]) * MM))
    jd, jn = cKDTree(Pall).query(join_xyz, k=1)
    on_join = np.zeros(len(Pall), bool)
    on_join[jn[jd <= 1e-9 * span]] = True
    nv = len(stack.V)

    names, types = [spec["wall_name"], HX.JOIN_BAND], ["wall", "patch"]
    if floor is not None:
        names.append(str(spec["ground"]["name"]))
        types.append("wall")

    def patch_of(rows):
        rows = np.asarray(rows)
        F = np.where(rows < 0, rows[:, :1], rows)
        out = np.full(len(rows), -1)
        out[on_join[F].all(axis=1)] = 1
        out[(F < nv).all(axis=1)] = 0
        if floor is not None:
            # every corner on the floor: the ground (a wall face never lies in it - the body was cut there). The wall's
            # contact nodes are the surface STL's single-precision points, off a floor that is not at 0 by up to 1e-7
            # of its height (board part 00061861: faces left on no patch, "open cells"), hence the box's tolerance
            out[(np.abs(Pall[F][:, :, floor[0]] - floor[1]) < FLOOR_TOL * span).all(axis=1)] = 2
        return out
    pm = ws / "constant" / "polyMesh"
    shutil.rmtree(pm, ignore_errors=True)
    res = PL.write_polymesh(pm, Pall, tets, stack.prisms(), stack.split_sides(), patch_of,
                            names, types, cells=stack.step_cells())
    rec.update({f"stitch_{k}": v for k, v in res.items()})
    rec["cells"] = res["cells"]
    rec["elements3d"] = {"Tetrahedron 4": res["tets"], "Prism 6": res["prisms"],
                         "layer cells (step bands merged)": res.get("layer_cells")}


__all__ = ["DELAUNAY_ROUTES", "FILL_AGAIN", "boundary_edges", "boundary_faces_count", "chain_loops", "close_on_join",
           "flat_tets", "nest_loops"]
