# Responsibility: CUSP-1 - at mesh time, a CAD face that narrows to a point between a SPLIT LINE (an edge between two faces of one smooth surface, such as the seam an IGES writer cuts a pipe into halves along) and another edge that touches it at almost no angle is meshed without that point: near it, the split line's mesh runs along the other edge, and the zero-width tip of the face holds no element. The CAD is never changed.
# Boundaries: a gmsh model in, its curve and surface meshes changed only on the cusp's own split line and the two faces it divides; nothing when the two faces are not one smooth surface (a real edge is never moved), and any step that would leave the surface open or turn a triangle over is undone (the faces as drawn). Never raises.
# Collaborates with: engineer/routes/gmsh_fea.py (plan before meshing, align after the curves, close after the surfaces, curve_midsides after the quadratic order), engines/gmsh/fea_tiny.py (its tangent and midside helpers).
"""CUSP-1: A FACE THAT NARROWS TO A POINT AT A SPLIT LINE IS MESHED THROUGH THE POINT.

Areen's IGES (18 Dec): the main pipe is cut into halves along straight seams at the top and bottom, and the branch
fillet's edge touches each seam at one point, along it (0.0 degrees between the two edges). The pipe half beside the
fillet then ends in a sliver that narrows to that point: 0.19 mm wide 4 mm from it, thinner than an element for 14 mm.
A mesh that puts nodes on both edges must put a needle triangle in that point, and the tetrahedra on it are slivers
however small the elements are (finer elements made it worse: scaled Jacobian 0.007 -> 0.004). 19 elements stayed
under the 0.1 limit after five builds.

The seam is no feature: both halves are one surface of revolution. So, at mesh time only:

* A CUSP is a corner of a face where two of its edges meet at under CUSP_DEG, and one of them (the SPLIT LINE)
  divides two faces that are one smooth surface there: their normals agree within SAME_DEG and their principal
  curvatures within SAME_CURVATURE at points along it. A corner with no such edge is left as drawn.
* After the curve stage, the split line takes the other edge's nodes near the point, put on itself (its own nodes
  further on stay), as far as the sliver between them is narrower than ZIP_SHARE of the element length there.
* After the surface stage, those split-line nodes are put on the other edge's nodes: the neighbour face's triangles
  reach the other edge (that edge lies on the neighbour's own surface, so no node leaves the CAD), the sliver's
  triangles, flat now, are dropped, and the split line's segments there go (the other edge's segments stand). The
  surface stays closed; if it would not, or a triangle would turn over, nothing is changed.

A model with no cusp is untouched: the same mesh, to the byte.
"""
from __future__ import annotations

import math
import sys
from typing import Any

#: CUSP-1: two edges of one face meeting at under this angle make a cusp corner (Areen's IGES: 0.0)
CUSP_DEG = 5.0
#: two faces whose normals agree within this angle along an edge, and ...
SAME_DEG = 0.5
#: ... whose principal curvatures agree within this share (of the larger, or of 1 / the part's size), are one surface
SAME_CURVATURE = 0.02
#: the split line follows the other edge while the sliver between them is narrower than this share of the element
#: length there: past it the sliver's triangles are fair (their smallest angle over about 25 degrees)
ZIP_SHARE = 0.5
RULE = "CUSP-1"


def _log(msg: str) -> None:
    print(f"[GMSH-FEA] {RULE}: {msg}", file=sys.stderr)


def _curves(gmsh, s: int) -> list[int]:
    out: list[int] = []
    for _d, t in gmsh.model.getBoundary([(2, int(s))], oriented=False, combined=False):
        if abs(int(t)) not in out:
            out.append(abs(int(t)))
    return out


def _ends(gmsh, c: int) -> list[int]:
    return [abs(int(t)) for _d, t in gmsh.model.getBoundary([(1, int(c))], oriented=False, combined=False)]


def _faces_of(gmsh, c: int) -> list[int]:
    return sorted({int(s) for s in gmsh.model.getAdjacencies(1, int(c))[0]})


def _xyz(gmsh, p: int) -> list[float]:
    return [float(v) for v in gmsh.model.getValue(0, int(p), [])]


def _diag(gmsh) -> float:
    try:
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
        return max(math.dist((x0, y0, z0), (x1, y1, z1)), 1e-9)
    except Exception:  # noqa: BLE001
        return 1.0


def _unit(v) -> list[float] | None:
    n = math.sqrt(sum(float(x) * float(x) for x in v))
    return [float(x) / n for x in v] if n > 0 else None


def _surface_at(gmsh, s: int, xyz: list[float]) -> tuple[list[float], float, float, list[float]] | None:
    """Face s at a point on it: unit normal, the two principal curvatures and the first principal direction."""
    try:
        uv = list(gmsh.model.getParametrization(2, int(s), xyz))
        n = _unit(gmsh.model.getNormal(int(s), uv))
        k1, k2, d1, _d2 = gmsh.model.getPrincipalCurvatures(int(s), uv)
    except Exception:  # noqa: BLE001
        return None
    if n is None:
        return None
    return n, float(k1[0]), float(k2[0]), _unit(d1[:3]) or [0.0, 0.0, 0.0]


def one_surface(gmsh, a: int, f: int, g: int, diag: float) -> bool:
    """Faces f and g are one smooth surface along curve a: the same normal line and principal curvatures at points
    along it (its middle and either side of it)."""
    try:
        lo, hi = gmsh.model.getParametrizationBounds(1, int(a))
        lo_, hi_ = float(lo[0]), float(hi[0])
    except Exception:  # noqa: BLE001
        return False
    floor = 1.0 / max(diag, 1e-9)
    for share in (0.2, 0.5, 0.8):
        p = [float(v) for v in gmsh.model.getValue(1, int(a), [lo_ + share * (hi_ - lo_)])]
        sf, sg = _surface_at(gmsh, f, p), _surface_at(gmsh, g, p)
        if sf is None or sg is None:
            return False
        cos = abs(sum(x * y for x, y in zip(sf[0], sg[0], strict=True)))
        if math.degrees(math.acos(max(-1.0, min(1.0, cos)))) > SAME_DEG:
            return False
        # curvatures compared as values (a normal turned over flips their signs: compare magnitudes in order)
        kf = sorted((abs(sf[1]), abs(sf[2])))
        kg = sorted((abs(sg[1]), abs(sg[2])))
        for x, y in zip(kf, kg, strict=True):
            if abs(x - y) > SAME_CURVATURE * max(x, y, floor):
                return False
    return True


def _tangent(gmsh, c: int, p: int) -> list[float] | None:
    from meshpipeline.engines.gmsh import fea_tiny as TINY
    return TINY._tangent(gmsh, int(c), int(p))


def plan(gmsh, skip_faces=(), skip_curves=()) -> list[dict[str, Any]]:
    """The cusps of the model (before meshing): each {face, point, split (the split line), keep (the other edge),
    other (the face across the split line), angle_deg, at}. Never raises (no cusp read is none)."""
    try:
        return _plan(gmsh, {int(s) for s in skip_faces}, {int(c) for c in skip_curves})
    except Exception as exc:  # noqa: BLE001 - a part that cannot be read for cusps is meshed as drawn
        _log(f"not read ({str(exc)[:160]})")
        return []


def _plan(gmsh, skip_faces: set[int], skip_curves: set[int]) -> list[dict[str, Any]]:
    diag = _diag(gmsh)
    out: list[dict[str, Any]] = []
    seen: set[tuple[int, int, int]] = set()
    for _d, f in gmsh.model.getEntities(2):
        f = int(f)
        if f in skip_faces:
            continue
        at: dict[int, list[int]] = {}
        for c in _curves(gmsh, f):
            ends = _ends(gmsh, c)
            if len(ends) != 2 or ends[0] == ends[1]:
                continue                     # a closed curve has no corner of its own
            for p in ends:
                at.setdefault(p, []).append(c)
        for p, cs in at.items():
            for i in range(len(cs)):
                for j in range(i + 1, len(cs)):
                    a, b = cs[i], cs[j]
                    ta, tb = _tangent(gmsh, a, p), _tangent(gmsh, b, p)
                    if ta is None or tb is None:
                        continue
                    dot = max(-1.0, min(1.0, sum(x * y for x, y in zip(ta, tb, strict=True))))
                    angle = math.degrees(math.acos(dot))
                    if angle >= CUSP_DEG:
                        continue
                    for split, keep in ((a, b), (b, a)):
                        if split in skip_curves or keep in skip_curves:
                            continue
                        others = [s for s in _faces_of(gmsh, split) if s != f]
                        if len(others) != 1 or others[0] in skip_faces:
                            continue
                        g = others[0]
                        if not one_surface(gmsh, split, f, g, diag):
                            continue
                        key = (f, p, split)
                        if key in seen:
                            break
                        seen.add(key)
                        out.append({"face": f, "point": p, "split": split, "keep": keep, "other": g,
                                    "angle_deg": round(angle, 3), "at": [round(v, 4) for v in _xyz(gmsh, p)]})
                        break
    # one split line zipped from one end only: a line with a cusp at both ends keeps the first (the second is said)
    used: set[int] = set()
    kept = []
    for c in out:
        if c["split"] in used:
            c["left"] = "its split line already follows another edge from its other end"
            continue
        used.add(c["split"])
        kept.append(c)
    if out:
        _log(f"{len(kept)} cusp(s) at a split line: " + "; ".join(
            f"face {c['face']} at point {c['point']} ({c['angle_deg']:g} deg, split line {c['split']} onto curve "
            f"{c['keep']})" for c in kept))
    return kept


# --------------------------------------------------------------------------------------------- after the curves
def _chain(gmsh, c: int, p: int):
    """Curve c's mesh nodes in order from its end point p: [(tag, xyz, param)], both ends included."""
    import numpy as np

    tags, xyz, _par = gmsh.model.mesh.getNodes(1, int(c), includeBoundary=True)
    X = np.asarray(xyz, dtype=float).reshape(-1, 3)
    t = np.asarray(gmsh.model.getParametrization(1, int(c), X.ravel().tolist()), dtype=float)
    order = np.argsort(t)
    rows = [(int(tags[k]), X[k], float(t[k])) for k in order]
    P = np.asarray(_xyz(gmsh, p))
    if np.linalg.norm(rows[-1][1] - P) < np.linalg.norm(rows[0][1] - P):
        rows.reverse()
    return rows


def align(gmsh, cusps: list[dict[str, Any]]) -> int:
    """After the curve stage: each cusp's split line takes the other edge's nodes near the point, as far as the sliver
    is narrower than ZIP_SHARE of the element length (each cusp's "pairs": split-line node -> other-edge node).
    Returns how many cusps were aligned. Never raises: a cusp that cannot be aligned is left as drawn."""
    n = 0
    for c in cusps:
        c.pop("pairs", None)
        try:
            if _align(gmsh, c):
                n += 1
        except Exception as exc:  # noqa: BLE001 - this cusp as drawn
            c["left"] = f"its split line could not be aligned ({str(exc)[:120]})"
            _log(f"cusp at point {c['point']} left as drawn: {exc}")
    return n


def _align(gmsh, c: dict[str, Any]) -> bool:
    import numpy as np

    a, b, p = int(c["split"]), int(c["keep"]), int(c["point"])
    A, B = _chain(gmsh, a, p), _chain(gmsh, b, p)
    if len(B) < 3 or len(A) < 2:
        return False
    a_len = float(np.linalg.norm(A[-1][1] - A[0][1]))
    rising = A[-1][2] > A[0][2]
    picks = []           # (other-edge node tag, point on the split line, its parameter there, width, length)
    for i in range(1, len(B) - 1):
        q = B[i][1]
        h = 0.5 * (float(np.linalg.norm(B[i][1] - B[i - 1][1])) + float(np.linalg.norm(B[i + 1][1] - B[i][1])))
        # the point of the split line nearest it, and its parameter there (gmsh's getClosestPoint gives no usable
        # parameter on a curve: it is read back from the point)
        on = np.asarray(gmsh.model.getClosestPoint(1, a, q.tolist())[0], dtype=float)
        t = float(gmsh.model.getParametrization(1, a, on.tolist())[0])
        w = float(np.linalg.norm(on - q))
        last_t = picks[-1][2] if picks else A[0][2]
        why = ("the sliver is wide enough" if w >= ZIP_SHARE * h else
               "the other edge turns back" if (t <= last_t if rising else t >= last_t) else
               "the split line's middle" if float(np.linalg.norm(on - A[0][1])) > 0.5 * a_len else "")
        if why:
            c["stop"] = f"{why} at node {i} (width {w:.4g}, element {h:.4g}, parameter {t:.6g} after {last_t:.6g})"
            break
        picks.append((B[i][0], on, t, w, h))
    if not picks:
        return False
    B_xyz = [B[i][1] for i in range(1, len(picks) + 1)]
    last_on, last_t, last_h = picks[-1][1], picks[-1][2], picks[-1][4]
    rest = [(tag, x, t) for tag, x, t in A[1:-1]
            if ((t > last_t) if rising else (t < last_t)) and float(np.linalg.norm(x - last_on)) > 0.5 * last_h]
    # the split line's mesh again: its end nodes, the picks put on it, then its own nodes further on - added in the
    # curve's own direction (rising parameter, from its first point to its last), as gmsh reads a curve's mesh
    gmsh.model.mesh.clear([(1, a)])
    tag0 = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    inner = [(on, float(t), True, k) for k, (_b, on, t, _w, _h) in enumerate(picks)]
    inner += [(x, float(t), False, -1) for _tag, x, t in rest]
    inner.sort(key=lambda r: r[1])
    new = list(range(tag0, tag0 + len(inner)))
    coords = [float(v) for on, _t, _p, _k in inner for v in on]
    gmsh.model.mesh.addNodes(1, a, new, coords, [r[1] for r in inner])
    ends = sorted((A[0], A[-1]), key=lambda r: r[2])
    chain = [ends[0][0], *new, ends[1][0]]
    e0 = int(gmsh.model.mesh.getMaxElementTag()) + 1
    seg = []
    for u, v in zip(chain[:-1], chain[1:], strict=True):
        seg += [u, v]
    gmsh.model.mesh.addElementsByType(a, 1, list(range(e0, e0 + len(chain) - 1)), seg)
    # each pair by its two points: gmsh numbers the nodes afresh after every stage (Mesh.Renumber), so a tag read
    # here names another node once the surfaces are meshed
    c["pairs"] = [([float(v) for v in on], [float(v) for v in B_xyz[k]]) for k, (_b, on, _t, _w, _h) in enumerate(picks)]
    c["reach"] = round(float(np.linalg.norm(picks[-1][1] - A[0][1])), 4)
    c["widest"] = round(float(picks[-1][3]), 5)
    _log(f"split line {a} follows curve {b} for {len(picks)} node(s), {c['reach']:g} from the point (sliver up to "
         f"{c['widest']:g} wide); stopped: {c.get('stop') or 'the other edge ends'}")
    return True


# --------------------------------------------------------------------------------------------- after the surfaces
def close(gmsh, cusps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """After the surface stage: each aligned cusp's split-line nodes put on the other edge's nodes, the sliver's
    flat triangles dropped and the split line's segments along them removed. Returns the cusps closed (with their
    "dropped" triangle count). A cusp whose closing would open the surface or turn a triangle over is put back as it
    was (left as drawn). Never raises."""
    done = []
    for c in cusps:
        if not c.get("pairs"):
            continue
        try:
            got = _close(gmsh, c)
        except Exception as exc:  # noqa: BLE001
            got = False
            c["left"] = f"could not be closed ({str(exc)[:120]})"
        if got:
            done.append(c)
            try:
                c["fans"] = _drop_fans(gmsh, c)
            except Exception as exc:  # noqa: BLE001 - the closed surface stands as it is
                _log(f"cusp at point {c['point']}: three-triangle fans left ({str(exc)[:120]})")
        else:
            _log(f"cusp at point {c['point']} left as drawn: {c.get('left')}")
    if done:
        # the split lines' nodes now in no element leave the model (gmsh files each node under the entities of the
        # elements that use it): left on their curves, the volume mesher would take them as points 0.03 mm under
        # the surface and build slivers on them
        spare = {int(k) for c in done for k in c["resolved"]}
        gmsh.model.mesh.reclassifyNodes()
        left = spare & {int(t) for c in done for t in gmsh.model.mesh.getNodes(1, int(c["split"]))[0]}
        if left:
            _log(f"{len(left)} spare split-line node(s) still on their curves")
    return done


#: CUSP-1: a node inside the closed face with only three triangles round it, within this many times the zip's reach
#: of the point, is taken out (the three triangles made one): on a curved face such a fan is nearly flat, and the
#: volume mesher fills the dip under it with a flat tetrahedron (areen.IGS plain mesh, 18 Dec: 0.0029 at the zip's end)
FAN_REACH = 1.5


def _drop_fans(gmsh, c: dict[str, Any]) -> int:
    """The closed face's inner nodes with exactly three triangles round them, near the cusp, each taken out: the
    three triangles replaced by the one across their outer corners, when its normal agrees with theirs. Returns how
    many were taken out (their nodes leave the model at the next reclassifyNodes)."""
    import numpy as np

    f = int(c["face"])
    rows = _elements(gmsh, 2, f)
    tri = [(et, tg, nd) for et, tg, nd in rows if et == 2]
    if len(tri) != 1 or len(rows) != 1:
        return 0
    et, tg, T = tri[0]
    inner = {int(t) for t in gmsh.model.mesh.getNodes(2, f, includeBoundary=False)[0]}
    nt, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.zeros((int(nt.max()) + 1, 3))
    X[np.asarray(nt, dtype=np.int64)] = np.asarray(xyz, dtype=float).reshape(-1, 3)
    at = np.asarray(c["at"], dtype=float)
    reach = FAN_REACH * float(c.get("aligned_reach") or c.get("reach") or 0.0)
    around: dict[int, list[int]] = {}
    for i, row in enumerate(T):
        for n in row:
            if int(n) in inner:
                around.setdefault(int(n), []).append(i)
    keep = np.ones(len(T), dtype=bool)
    new: list[list[int]] = []
    taken = 0
    for n, ids in around.items():
        if len(ids) != 3 or not keep[ids].all() or np.linalg.norm(X[n] - at) > reach:
            continue
        nxt = {}
        for i in ids:
            a, b, d = (int(v) for v in T[i])
            k = (a, b, d).index(n)
            x, y = (a, b, d)[(k + 1) % 3], (a, b, d)[(k + 2) % 3]
            nxt[x] = y
        if len(nxt) != 3:
            continue
        a = next(iter(nxt))
        b = nxt[a]
        d = nxt.get(b)
        if d is None or nxt.get(d) != a:
            continue
        one = _normals(X, np.asarray([[a, b, d]]))[0]
        old = _normals(X, T[ids])
        # the one triangle agrees with the fan as a whole and with each of its triangles that has real area (one
        # with next to none - the node on an edge, the very sliver this removes - may point either way)
        real = np.linalg.norm(old, axis=1) > 0.05 * np.linalg.norm(one)
        if old.sum(axis=0) @ one <= 0.0 or np.any((old @ one <= 0.0) & real):
            continue
        keep[ids] = False
        new.append([a, b, d])
        taken += 1
    if not taken:
        return 0
    T2 = np.vstack([T[keep], np.asarray(new, dtype=np.int64)])
    tags = np.concatenate([tg[keep], tg[~keep][:len(new)]])
    _put(gmsh, 2, f, [(et, tags, T2)])
    _log(f"cusp at point {c['point']}: {taken} inner node(s) with three triangles taken out near the point")
    return taken


def _elements(gmsh, dim: int, tag: int):
    import numpy as np

    types, etags, enodes = gmsh.model.mesh.getElements(dim, tag)
    out = []
    for et, tg, nd in zip(types, etags, enodes, strict=True):
        per = len(nd) // max(len(tg), 1)
        out.append((int(et), np.asarray(tg, dtype=np.int64), np.asarray(nd, dtype=np.int64).reshape(-1, per)))
    return out


def _put(gmsh, dim: int, tag: int, rows) -> None:
    gmsh.model.mesh.removeElements(dim, tag)
    for et, tg, nd in rows:
        if len(tg):
            gmsh.model.mesh.addElementsByType(tag, et, tg.tolist(), nd.ravel().tolist())


def _normals(X, T):
    import numpy as np

    P = X[T]
    return np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])


def _pairs_now(gmsh, c: dict[str, Any]) -> dict[int, int]:
    """The aligned pairs as node tags now (split-line node -> other-edge node), found by their points on the two
    curves; empty when one is no longer there."""
    import numpy as np

    out: dict[int, int] = {}
    ta, xa, _p = gmsh.model.mesh.getNodes(1, int(c["split"]))
    tb, xb, _p = gmsh.model.mesh.getNodes(1, int(c["keep"]))
    if not len(ta) or not len(tb):
        return {}
    XA, XB = np.asarray(xa, dtype=float).reshape(-1, 3), np.asarray(xb, dtype=float).reshape(-1, 3)
    tol = 1e-9 * _diag(gmsh)
    for pa, pb in c["pairs"]:
        da, db = np.linalg.norm(XA - np.asarray(pa), axis=1), np.linalg.norm(XB - np.asarray(pb), axis=1)
        ia, ib = int(np.argmin(da)), int(np.argmin(db))
        if da[ia] > tol or db[ib] > tol:
            return {}
        out[int(ta[ia])] = int(tb[ib])
    return out


def _close(gmsh, c: dict[str, Any]) -> bool:
    """One cusp closed: all its pairs, or as many from the point outward as close without turning a triangle over
    (the sliver is widest at the far end, where a triangle of the face beyond can lie across the move)."""
    import numpy as np

    f, g, a = int(c["face"]), int(c["other"]), int(c["split"])
    pairs = _pairs_now(gmsh, c)
    if not pairs:
        c["left"] = "its aligned nodes were not found after the surface stage"
        return False
    already = _open_edges(gmsh, f, g)
    if already:
        c["left"] = f"the surface mesh round it was open before closing ({already} edge(s))"
        return False
    p_node = int(gmsh.model.mesh.getNodes(0, int(c["point"]))[0][0])
    before = {(2, f): _elements(gmsh, 2, f), (2, g): _elements(gmsh, 2, g), (1, a): _elements(gmsh, 1, a)}
    nt, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.zeros((int(nt.max()) + 1, 3))
    X[np.asarray(nt, dtype=np.int64)] = np.asarray(xyz, dtype=float).reshape(-1, 3)
    order = list(pairs.items())                       # from the point outward
    for n in range(len(order), 0, -1):
        got = _zipped(before, X, dict(order[:n]), p_node, f)
        if isinstance(got, str):
            c["left"] = got
            continue
        after, dropped = got
        for (dim, tag), rows in after.items():
            _put(gmsh, dim, tag, rows)
        opened = _open_edges(gmsh, f, g)
        if opened:
            for (dim, tag), rows in before.items():
                _put(gmsh, dim, tag, rows)
            c["left"] = f"closing it would leave the surface open ({opened} edge(s))"
            return False
        c.pop("left", None)
        c["resolved"] = sorted(k for k, _v in order[:n])
        c["dropped"] = dropped
        if n < len(order):
            reach = float(np.linalg.norm(X[order[n - 1][1]] - X[p_node]))
            _log(f"cusp at point {c['point']}: {n} of {len(order)} pair(s) closed (to {reach:.4g} from the point: "
                 "further on a triangle would turn over)")
            c.setdefault("aligned_reach", c.get("reach"))
            c["reach"] = round(reach, 4)
        return True
    return False


def _zipped(before, X, pairs: dict[int, int], p_node: int, f: int):
    """The elements with each split-line node of `pairs` put on its other-edge node: the face's flat triangles
    dropped, the split line's segments along the other edge dropped. (after, dropped), or why not (a str)."""
    import numpy as np

    lut = np.arange(X.shape[0], dtype=np.int64)
    for k, v in pairs.items():
        lut[k] = v
    zset = np.zeros(X.shape[0], dtype=bool)
    zset[list(set(pairs.values()) | {p_node})] = True
    after = {}
    dropped = 0
    for (dim, tag), rows in before.items():
        new_rows = []
        for et, tg, nd in rows:
            m = lut[nd]
            keep = np.ones(len(m), dtype=bool)
            if dim == 2 and tag == f:
                corners = m[:, :3]
                dup = (corners[:, 0] == corners[:, 1]) | (corners[:, 1] == corners[:, 2]) | (corners[:, 0] == corners[:, 2])
                flat = zset[corners].all(axis=1)
                keep = ~(dup | flat)
                dropped += int((~keep).sum())
            elif dim == 1:
                keep = ~zset[m[:, :2]].all(axis=1)
            if dim == 2:
                # a triangle that moved must not turn over (its normal against its old one)
                moved = np.any(m[:, :3] != nd[:, :3], axis=1) & keep
                if moved.any():
                    n0, n1 = _normals(X, nd[moved][:, :3]), _normals(X, m[moved][:, :3])
                    over = np.einsum("ij,ij->i", n0, n1) <= 0.0
                    if over.any():
                        at = X[m[moved][over][0][:3]].mean(axis=0)
                        return (f"closing it would turn a triangle of face {tag} over (at "
                                f"{', '.join(f'{v:.4g}' for v in at)})")
            new_rows.append((et, tg[keep], m[keep]))
        after[(dim, tag)] = new_rows
    return after, dropped


def _closed_round(gmsh, f: int, g: int) -> bool:
    """Every triangle edge of the volumes bounded by faces f and g is shared by exactly two triangles."""
    return _open_edges(gmsh, f, g) == 0


def _open_edges(gmsh, f: int, g: int) -> int:
    """How many triangle edges of the volumes bounded by faces f and g are not shared by exactly two triangles."""
    import numpy as np

    vols = {int(v) for s in (f, g) for v in gmsh.model.getAdjacencies(2, int(s))[0]}
    faces = {abs(int(t)) for v in vols for _d, t in gmsh.model.getBoundary([(3, v)], oriented=False, combined=False)}
    if not faces:
        faces = {f, g}
        for s in (f, g):
            for cv in _curves(gmsh, s):
                faces |= set(_faces_of(gmsh, cv))
    tris = []
    for s in faces:
        for _et, _tg, nd in _elements(gmsh, 2, s):
            tris.append(nd[:, :3])
    if not tris:
        return 1
    T = np.concatenate(tris)
    E = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
    _u, counts = np.unique(E, axis=0, return_counts=True)
    return int(np.sum(counts != 2)) if vols else int(np.sum(counts > 2))


# --------------------------------------------------------------------------------------------- after the order
def curve_midsides(gmsh, done: list[dict[str, Any]]) -> int:
    """After the quadratic order is set: the midside nodes on the closed cusps' faces and kept edges put on them
    (a split-line node now on the other edge has no parameters of its own on its face)."""
    if not done:
        return 0
    from meshpipeline.engines.gmsh import fea_tiny as TINY
    faces = sorted({int(c["face"]) for c in done} | {int(c["other"]) for c in done})
    curves = sorted({int(c["keep"]) for c in done})
    try:
        return TINY.curve_midsides(gmsh, {"faces": {}, "alone": faces, "chains": [[k] for k in curves]})
    except Exception as exc:  # noqa: BLE001 - gmsh's own midside nodes stand
        _log(f"midside nodes left where gmsh put them ({str(exc)[:120]})")
        return 0


def record(cusps: list[dict[str, Any]], done: list[dict[str, Any]]) -> dict[str, Any]:
    """The build's record: every cusp found, closed or left as drawn (and why)."""
    closed = {(c["face"], c["point"], c["split"]) for c in done}
    return {"rule": RULE, "cusp_deg": CUSP_DEG, "zip_share": ZIP_SHARE,
            "cusps": [{"face": f"F{c['face']}", "at_mm": c.get("at"), "angle_deg": c.get("angle_deg"),
                       "split_line": f"E{c['split']}", "along": f"E{c['keep']}", "with_face": f"F{c['other']}",
                       "closed": (c["face"], c["point"], c["split"]) in closed,
                       **({"reach_mm": c.get("reach"), "widest_mm": c.get("widest"),
                           "triangles_dropped": c.get("dropped")} if (c["face"], c["point"], c["split"]) in closed
                          else {"left": c.get("left") or "left as drawn"})}
                      for c in cusps]}


def words(rec: dict[str, Any] | None) -> str:
    """The record in plain words (empty when there was no cusp)."""
    rows = list((rec or {}).get("cusps") or [])
    if not rows:
        return ""
    closed = [r for r in rows if r.get("closed")]
    left = [r for r in rows if not r.get("closed")]
    out = []
    if closed:
        at = "; ".join(f"{r['face']} at ({', '.join(f'{v:.4g}' for v in r.get('at_mm') or [])}) mm" for r in closed[:6])
        out.append(f"{len(closed)} cusp(s): a CAD face narrows to a point where a split line between two pieces of one "
                   f"surface touches another edge ({at}). There the split line was meshed along that edge (up to "
                   f"{max(float(r.get('reach_mm') or 0) for r in closed):.3g} mm from the point), so no element is "
                   "squeezed into the point. Every node stays on the CAD; the CAD file is unchanged.")
    if left:
        out.append(f"{len(left)} cusp(s) left as drawn ({'; '.join(str(r.get('left')) for r in left[:3])}).")
    return " ".join(out)


__all__ = ["CUSP_DEG", "RULE", "SAME_CURVATURE", "SAME_DEG", "ZIP_SHARE", "align", "close", "curve_midsides", "one_surface",
           "plan", "record", "words"]
