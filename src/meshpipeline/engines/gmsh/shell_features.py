# Responsibility: FEATURE-ALIGNED SHELL MESHING (SHMESH-141) on the whole-part quad route (SHMESH-120): the part's
# features are meshed first, as an engineer lays them out by hand - every fillet or bend (a narrow curved strip with
# four sides) as mapped rows of quads along its length, its rows across set from its width and curvature within the
# detail-at-features level, and every washer ring as one row of quads round its hole - and the quad mesher fills the
# flats from those fixed edges. A face a step cannot fit falls back on its own (the quad mesher, or Frontal quads
# after it) with the reason recorded; its neighbours stay structured.
# Boundaries: plans only (counts, faces kept out, corners); reads the gmsh model the shell adapter built, sets no
# mesh constraint itself (the quad route's child process applies the plan). Never raises.
# Collaborates with: engines/gmsh/shell_adapter.py (calls plan before the quad route), engines/gmsh/shell_quadqs.py
# (whole_model / _in_model_child apply it), engines/shell_requirements.py (the level, FEATURE_FRACTION).
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

#: SHMESH-141 switches: fillet / bend strips as mapped rows; washer rings as one zipped row of quads
STRIPS = True
RINGS = True
#: a curved face is a strip when twice its area over its boundary's length (its mean width) is under NARROW times
#: its planned size: wider curved faces are panels, filled by the quad mesher
NARROW = 2.5
#: two curves joined at under SMOOTH_DEG of turn are one side of the strip
SMOOTH_DEG = 30.0
#: a strip's opposite sides alike within ALIKE times (a tapered strip up to that)
ALIKE = 2.25
#: rows across a fillet: CURVE_PER_QUARTER elements a quarter-turn wanted (45 degrees each), never under the
#: level's smallest element nor over the longest edge
CURVE_PER_QUARTER = 2
#: the plan is made in a forked process, given at most this many seconds (none: the part is meshed as before)
PLAN_S = 120.0


@dataclass
class Plan:
    hide: set[int] = field(default_factory=set)            # faces kept out of the quad mesher
    hold: dict[int, int] = field(default_factory=dict)      # curve -> even count (meshed by the quad mesher)
    exact: dict[int, int] = field(default_factory=dict)     # curve -> count, meshed after (hidden from the mesher)
    mapped: dict[int, tuple] = field(default_factory=dict)  # strip -> ([long a, end 1, long b, end 2], rows across)
    corner: set[int] = field(default_factory=set)           # feature faces meshed after by Frontal quads
    steps: dict[int, str] = field(default_factory=dict)     # face -> the step that meshes it, or why not
    rings: bool = False                                     # washer rings zipped as one row of quads

    def record(self) -> dict:
        from collections import Counter
        return {"strips": len(self.mapped), "corners": len(self.corner),
                "steps": dict(sorted(Counter(self.steps.values()).items()))}


def _tangent(gmsh, c: int, at_end: bool) -> np.ndarray:
    lo, hi = gmsh.model.getParametrizationBounds(1, c)
    u = float(hi[0]) if at_end else float(lo[0])
    d = np.asarray(gmsh.model.getDerivative(1, c, [u]), dtype=float)[:3]
    n = float(np.linalg.norm(d))
    return d / n if n > 0 else d


def _loop(gmsh, t: int) -> list[int] | None:
    """The face's boundary as ONE closed loop of signed curves (each curve once: no seam), chained end to end from
    the model's own boundary (read only: the OCC kernel's curve loops are not asked - asking them left a beaded
    sheet unmeshable by the quad mesher after); None with holes, seams or a loop that does not close."""
    try:
        cs = sorted({abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, int(t))], combined=False, oriented=False)})
        raw = [int(c) for _d, c in gmsh.model.getBoundary([(2, int(t))], combined=False, oriented=True)]
    except Exception:  # noqa: BLE001
        return None
    if not cs or len(raw) != len(cs):
        return None                       # (a seam: a periodic face is left to the quad mesher)
    pts = {}
    for c in cs:
        b = [abs(int(p)) for _d, p in gmsh.model.getBoundary([(1, c)], oriented=True)]
        if len(b) != 2 or b[0] == b[1]:
            return None                   # (a closed curve: a round hole's rim or a ring)
        pts[c] = (b[0], b[1])
    first = abs(raw[0])
    loop = [first if raw[0] > 0 else -first]
    at = pts[first][1] if raw[0] > 0 else pts[first][0]
    start = pts[first][0] if raw[0] > 0 else pts[first][1]
    left = set(cs) - {first}
    while left:
        nxt = [c for c in left if at in pts[c]]
        if len(nxt) != 1:
            return None
        c = nxt[0]
        left.discard(c)
        if pts[c][0] == at:
            loop.append(c)
            at = pts[c][1]
        else:
            loop.append(-c)
            at = pts[c][0]
    return loop if at == start else None


def _sides(gmsh, t: int) -> list[list[int]] | None:
    """The face's one loop as sides: runs of curves joined smoothly (under SMOOTH_DEG); None with holes or no loop."""
    oriented = _loop(gmsh, t)
    if oriented is None:
        return None
    if len(oriented) < 3 or len({abs(c) for c in oriented}) != len(oriented):
        return None                       # (a seam: a periodic face is left to the quad mesher)
    turns = []
    for i, c in enumerate(oriented):
        nxt = oriented[(i + 1) % len(oriented)]
        a = _tangent(gmsh, abs(c), at_end=c > 0) * (1 if c > 0 else -1)
        b = _tangent(gmsh, abs(nxt), at_end=nxt < 0) * (1 if nxt > 0 else -1)
        turns.append(math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(a, b)))))))
    cut = [i for i, tr in enumerate(turns) if tr >= SMOOTH_DEG]      # a corner after curve i
    if len(cut) != 4:
        return None
    sides = []
    for k in range(4):
        a, b = cut[k], cut[(k + 1) % 4]
        run, i = [], (a + 1) % len(oriented)
        while True:
            run.append(abs(oriented[i]))
            if i == b:
                break
            i = (i + 1) % len(oriented)
        sides.append(run)
    return sides


def _corner_points(gmsh, sides: list[list[int]]) -> list[int]:
    pts = []
    for k in range(4):
        a = {abs(int(p)) for _d, p in gmsh.model.getBoundary([(1, sides[k][-1])], oriented=False)}
        b = {abs(int(p)) for _d, p in gmsh.model.getBoundary([(1, sides[(k + 1) % 4][0])], oriented=False)}
        common = sorted(a & b)
        if not common:
            return []
        pts.append(common[0])
    return pts


def _length(gmsh, cs: list[int]) -> float:
    return float(sum(gmsh.model.occ.getMass(1, c) for c in cs))


def _turn_across(gmsh, t: int, a: list[int], b: list[int]) -> float:
    """The angle (radians) the surface turns between the middles of its two long sides."""
    def mid_normal(cs: list[int]) -> np.ndarray:
        c = max(cs, key=lambda x: float(gmsh.model.occ.getMass(1, x)))
        lo, hi = gmsh.model.getParametrizationBounds(1, c)
        p = gmsh.model.getValue(1, c, [0.5 * (float(lo[0]) + float(hi[0]))])
        uv = gmsh.model.getParametrization(2, t, list(p))
        n = np.asarray(gmsh.model.getNormal(t, uv), dtype=float)[:3]
        return n / max(float(np.linalg.norm(n)), 1e-300)
    try:
        return math.acos(max(-1.0, min(1.0, float(np.dot(mid_normal(a), mid_normal(b))))))
    except Exception:  # noqa: BLE001
        return 0.0


def rows_across(width: float, turn: float, *, size: float, fmin: float, high: float | None) -> int:
    """SHMESH-141: rows of quads across a strip `width` wide turning `turn` radians: CURVE_PER_QUARTER a
    quarter-turn wanted, each element held between the level's smallest `fmin` and `size` (and the longest edge
    `high`); at least one."""
    want = size
    if turn > 1e-6:
        radius = width / turn
        want = min(size, radius * (math.pi / 2.0) / CURVE_PER_QUARTER)
    want = max(want, fmin)
    r = max(1, int(round(width / want)))
    while r > 1 and width / r < fmin * (1 - 1e-9):
        r -= 1
    while high is not None and width / r > high:
        r += 1
    return r


def _spread(total: int, lengths: list[float], even: bool) -> list[int]:
    """`total` segments over curves of `lengths` by length, each at least 1 (2 when `even`, every piece even)."""
    unit = 2 if even else 1
    k = total // unit
    if k < len(lengths):
        k = len(lengths)
    raw = [k * x / max(sum(lengths), 1e-300) for x in lengths]
    out = [max(1, int(math.floor(v))) for v in raw]
    while sum(out) < k:
        i = max(range(len(out)), key=lambda j: raw[j] - out[j])
        out[i] += 1
    while sum(out) > k:
        i = max(range(len(out)), key=lambda j: out[j] - raw[j] if out[j] > 1 else -1e9)
        out[i] -= 1
    return [unit * v for v in out]


def plan(gmsh, faces: list[int], size_of: dict[int, float], *, fmin: float, high: float | None,
         rings: set[int] | frozenset = frozenset(), held: dict[int, int] | None = None) -> Plan:
    """SHMESH-141: which faces are feature strips (mapped rows), their counts, and what is kept out of the quad
    mesher. `size_of`, `fmin`, `high` in model units; `rings`: the washer annuli (kept out already); `held`: curve
    counts another step set (kept: a strip that needs another count there falls back)."""
    P = Plan()
    held = dict(held or {})
    fset = {int(t) for t in faces}
    want: dict[int, tuple[list[list[int]], int, int]] = {}
    corner_ok: set[int] = set()     # narrow curved faces that are no strip (a bead's end, a corner of two fillets)
    for t in sorted(fset - set(rings)):
        try:
            kind = gmsh.model.getType(2, t)
        except Exception:  # noqa: BLE001
            continue
        if kind == "Plane":
            P.steps[t] = "flat: quad mesher"
            continue
        size = float(size_of.get(t, 0.0))
        per = sum(float(gmsh.model.occ.getMass(1, abs(int(c))))
                  for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False))
        width = 2.0 * float(gmsh.model.occ.getMass(2, t)) / per if per > 0 else 0.0
        if size <= 0 or width >= NARROW * size:
            P.steps[t] = "curved panel: quad mesher"
            continue
        sides = _sides(gmsh, t)
        if sides is None:
            P.steps[t] = "feature not four-sided: quad mesher"
            if _loop(gmsh, t) is not None:
                corner_ok.add(t)          # (one plain loop: it may be kept out beside a strip, meshed after it)
            continue
        ln = [_length(gmsh, s) for s in sides]
        # the long pair and the ends
        if ln[0] + ln[2] >= ln[1] + ln[3]:
            a, b, e1, e2 = sides[0], sides[2], sides[1], sides[3]
        else:
            a, b, e1, e2 = sides[1], sides[3], sides[0], sides[2]
        la, lb, le1, le2 = (_length(gmsh, s) for s in (a, b, e1, e2))
        if max(la, lb) > ALIKE * max(min(la, lb), 1e-300) or max(le1, le2) > ALIKE * max(min(le1, le2), 1e-300):
            P.steps[t] = "feature sides too unlike to map: quad mesher"
            continue
        w = 0.5 * (le1 + le2)
        r = rows_across(w, _turn_across(gmsh, t, a, b), size=size, fmin=fmin, high=high)
        n = max(2, 2 * int(round(0.5 * (la + lb) / 2.0 / size)))
        want[t] = ([a, e1, b, e2], r, n)
    # a curve shared by two strips takes one count: the first strip (by tag) sets it, the next adopts it
    count: dict[int, int] = {}
    side_counts: dict[int, tuple[list[int], list[int]]] = {}
    for t, (sides, r, n) in sorted(want.items()):
        a, e1, b, e2 = sides
        cs = {c for s in sides for c in s}
        # a side already counted by another strip fixes this strip's count along / across
        got_n = {sum(count[c] for c in s) for s in (a, b) if all(c in count for c in s)}
        got_r = {sum(count[c] for c in s) for s in (e1, e2) if all(c in count for c in s)}
        if len(got_n) > 1 or len(got_r) > 1:
            P.steps[t] = "fillet counts held two ways by its neighbours: quad mesher"
            continue
        n = got_n.pop() if got_n else n
        r = got_r.pop() if got_r else r
        # the curves the quad mesher meshes (shared with a face it fills) need an even count each
        def shown(c: int) -> bool:
            return any(int(s) in fset and int(s) != t and int(s) not in want and int(s) not in rings
                       and int(s) not in corner_ok for s in gmsh.model.getAdjacencies(1, c)[0])
        plan_c: dict[int, int] = {}
        ok = True
        for s, k in ((a, n), (b, n), (e1, r), (e2, r)):
            ev = any(shown(c) for c in s)
            if all(c in count for c in s):
                plan_c.update({c: count[c] for c in s})
                continue
            if ev and k % 2:
                ok = False
                break
            ks = _spread(k, [float(gmsh.model.occ.getMass(1, c)) for c in s], even=ev)
            if sum(ks) != k:
                ok = False
                break
            plan_c.update(dict(zip(s, ks, strict=True)))
        if not ok:
            P.steps[t] = "one row across meets a quad-mesher face (odd count): quad mesher"
            continue
        if any(c in held and held[c] != plan_c[c] for c in cs):
            P.steps[t] = "a curve's count is held by another step: quad mesher"
            continue
        if len(_corner_points(gmsh, sides)) != 4:
            P.steps[t] = "corners not found: quad mesher"
            continue
        count.update(plan_c)
        side_counts[t] = (a, b)
        P.mapped[t] = ([list(a), list(e1), list(b), list(e2)], int(r))
        P.hide.add(t)
        P.steps[t] = "fillet/bend: mapped rows"
    # a strip whose odd-counted curve now meets a face the quad mesher fills (a neighbour strip fell back) falls
    # back too, until none does
    def corners_now() -> set[int]:
        # (a corner face beside a mapped strip is kept out with it and meshed after it by Frontal quads)
        near: set[int] = set()
        for t_ in P.mapped:
            for _d, c in gmsh.model.getBoundary([(2, t_)], oriented=False):
                near |= {int(s) for s in gmsh.model.getAdjacencies(1, abs(int(c)))[0] if int(s) in corner_ok}
        return near

    changed = True
    while changed:
        changed = False
        P.corner = corners_now()
        P.hide = set(P.mapped) | P.corner
        for t in sorted(P.mapped):
            for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False):
                c = abs(int(c))
                if count.get(c, 0) % 2 and any(int(s) in fset and int(s) not in P.hide and int(s) not in rings
                                               for s in gmsh.model.getAdjacencies(1, c)[0]):
                    del P.mapped[t]
                    P.steps[t] = "one row across meets a quad-mesher face (odd count): quad mesher"
                    changed = True
                    break
            if changed:
                break
    for t in sorted(P.corner):
        P.steps[t] = "feature corner: Frontal quads after the strips"
    # the curves of the kept-out faces: shown ones held (even), the rest meshed after at their own counts
    for t in sorted(P.mapped):
        for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False):
            c = abs(int(c))
            if c not in count:
                continue
            adj = [int(s) for s in gmsh.model.getAdjacencies(1, c)[0]]
            if any(s in fset and s not in P.hide and s not in rings for s in adj):
                P.hold[c] = count[c]
            else:
                P.exact[c] = count[c]
    return P


# ------------------------------------------------------------------ applied in the quad route's child process

def _point_node(gmsh, p: int) -> tuple[int, np.ndarray]:
    tags, xyz, _par = gmsh.model.mesh.getNodes(0, int(p))
    return int(tags[0]), np.asarray(xyz, dtype=float)[:3]


def _ends(gmsh, c: int) -> tuple[int, int]:
    b = [abs(int(p)) for _d, p in gmsh.model.getBoundary([(1, int(c))], oriented=True)]
    return b[0], b[-1]


def mesh_curve(gmsh, c: int, k: int) -> None:
    """A curve meshed afresh in `k` segments of equal length (its own nodes and line elements)."""
    gmsh.model.mesh.clear([(1, int(c))])
    p0, p1 = _ends(gmsh, c)
    lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
    u = np.linspace(float(lo[0]), float(hi[0]), 401)
    X = np.asarray(gmsh.model.getValue(1, int(c), u.tolist()), dtype=float).reshape(-1, 3)
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(X, axis=0), axis=1))])
    want = np.linspace(0.0, s[-1], int(k) + 1)[1:-1]
    us = np.interp(want, s, u)
    t0 = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    tags = list(range(t0, t0 + len(us)))
    if len(us):
        xyz = np.asarray(gmsh.model.getValue(1, int(c), us.tolist()), dtype=float)
        gmsh.model.mesh.addNodes(1, int(c), tags, xyz.tolist(), us.tolist())
    a, b = _point_node(gmsh, p0)[0], _point_node(gmsh, p1)[0]
    chain = [a, *tags, b]
    conn = [x for i in range(len(chain) - 1) for x in (chain[i], chain[i + 1])]
    gmsh.model.mesh.addElementsByType(int(c), 1, [], conn)


def _side_nodes(gmsh, curves: list[int], start_xyz: np.ndarray) -> tuple[list[int], np.ndarray] | None:
    """The nodes of a side (a chain of meshed curves) in order from the end nearest `start_xyz`."""
    pieces = []
    for c in curves:
        tags, xyz, par = gmsh.model.mesh.getNodes(1, int(c), includeBoundary=True)
        if len(tags) < 2:
            return None
        tags = np.asarray(tags, dtype=np.int64)
        X = np.asarray(xyz, dtype=float).reshape(-1, 3)
        p0, p1 = _ends(gmsh, c)
        n0, x0 = _point_node(gmsh, p0)
        n1, x1 = _point_node(gmsh, p1)
        inner = [i for i, tg in enumerate(tags.tolist()) if tg not in (n0, n1)]
        # (ordered by their place along the curve from its first end: each node's parameter found again)
        par = (np.asarray(gmsh.model.getParametrization(1, int(c), X[inner].ravel().tolist()), dtype=float)
               if inner else np.zeros(0))
        u0 = float(gmsh.model.getParametrization(1, int(c), x0.tolist())[0])
        u1 = float(gmsh.model.getParametrization(1, int(c), x1.tolist())[0])
        key = dict(zip(inner, (par - u0) * (1.0 if u1 >= u0 else -1.0), strict=True))
        order = sorted(inner, key=lambda i: key[i])
        pieces.append(([n0, *[int(tags[i]) for i in order], n1], np.vstack([x0, *[X[i] for i in order], x1])))
    # chain the pieces end to end, from the end nearest start_xyz
    rest = list(pieces)
    first = min(rest, key=lambda pc: min(np.linalg.norm(pc[1][0] - start_xyz), np.linalg.norm(pc[1][-1] - start_xyz)))
    rest.remove(first)
    if np.linalg.norm(first[1][-1] - start_xyz) < np.linalg.norm(first[1][0] - start_xyz):
        first = (first[0][::-1], first[1][::-1])
    tags, X = list(first[0]), list(first[1])
    while rest:
        nxt = next((pc for pc in rest if tags[-1] in (pc[0][0], pc[0][-1])), None)
        if nxt is None:
            return None
        rest.remove(nxt)
        if nxt[0][-1] == tags[-1]:
            nxt = (nxt[0][::-1], nxt[1][::-1])
        tags += nxt[0][1:]
        X += list(nxt[1][1:])
    return tags, np.vstack(X)


def mesh_strip(gmsh, t: int, sides: list[list[int]], r: int) -> str | None:
    """SHMESH-141: a strip as `r` rows of quads between the nodes its two long sides carry (Coons blend of its four
    sides, set onto the face); None when made, else why not (the face is then meshed after by Frontal quads)."""
    a, e1, b, e2 = sides
    try:
        e1_nodes = _side_nodes(gmsh, e1, np.zeros(3))
        if e1_nodes is None:
            return "an end not meshed"
        # side a starts at the e1 end it shares
        A = _side_nodes(gmsh, a, e1_nodes[1][0])
        if A is None:
            return "a long side not meshed"
        if np.linalg.norm(A[1][0] - e1_nodes[1][0]) > 1e-9 * (1 + np.abs(A[1]).max()):
            e1_nodes = (e1_nodes[0][::-1], e1_nodes[1][::-1])
            A = _side_nodes(gmsh, a, e1_nodes[1][0])
        if A is None or A[0][0] != e1_nodes[0][0]:
            return "sides do not meet at a corner"
        B = _side_nodes(gmsh, b, e1_nodes[1][-1])
        if B is None or B[0][0] != e1_nodes[0][-1]:
            return "sides do not meet at a corner"
        E2 = _side_nodes(gmsh, e2, A[1][-1])
        if E2 is None or E2[0][0] != A[0][-1] or E2[0][-1] != B[0][-1]:
            return "the far end does not meet the long sides"
        n = len(A[0]) - 1
        if len(B[0]) - 1 != n:
            return f"long sides meshed {n} and {len(B[0]) - 1}"
        if len(e1_nodes[0]) - 1 != r or len(E2[0]) - 1 != r:
            return f"ends meshed {len(e1_nodes[0]) - 1} and {len(E2[0]) - 1}, not {r}"
    except Exception as exc:  # noqa: BLE001
        return f"strip sides: {type(exc).__name__}"
    XA, XB, X1, X2 = A[1], B[1], e1_nodes[1], E2[1]
    grid = np.zeros((n + 1, r + 1), dtype=np.int64)
    grid[:, 0], grid[:, r] = A[0], B[0]
    grid[0, :], grid[n, :] = e1_nodes[0], E2[0]
    # u by the long sides' mean arc length, v by the ends'
    sa = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(XA, axis=0), axis=1))])
    sb = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(XB, axis=0), axis=1))])
    u = 0.5 * (sa / max(sa[-1], 1e-300) + sb / max(sb[-1], 1e-300))
    new_xyz, new_tags = [], []
    t0 = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    for i in range(1, n):
        for j in range(1, r):
            v = j / r
            lin = (1 - v) * XA[i] + v * XB[i]
            p = (lin + (1 - u[i]) * (X1[j] - ((1 - v) * XA[0] + v * XB[0]))
                 + u[i] * (X2[j] - ((1 - v) * XA[n] + v * XB[n])))
            new_xyz.append(p)
            grid[i, j] = t0 + len(new_tags)
            new_tags.append(int(grid[i, j]))
    if new_tags:
        P = np.asarray(new_xyz, dtype=float)
        try:
            on = np.asarray(gmsh.model.getClosestPoint(2, int(t), P.ravel().tolist())[0], dtype=float).reshape(-1, 3)
            if np.isfinite(on).all() and len(on) == len(P):
                P = on
        except Exception:  # noqa: BLE001 - the blend's own points
            pass
        gmsh.model.mesh.addNodes(2, int(t), new_tags, P.ravel().tolist())
    tags_all, X_all, _ = gmsh.model.mesh.getNodes(2, int(t), includeBoundary=True)
    pos = {int(k): np.asarray(X_all, dtype=float).reshape(-1, 3)[i] for i, k in enumerate(tags_all)}
    conn = []
    for i in range(n):
        for j in range(r):
            conn.append([int(grid[i, j]), int(grid[i + 1, j]), int(grid[i + 1, j + 1]), int(grid[i, j + 1])])
    # turned to the face's own normal
    q = conn[0]
    p0, p1, p3 = (pos.get(q[0]), pos.get(q[1]), pos.get(q[3]))
    if p0 is not None and p1 is not None and p3 is not None:
        try:
            uv = gmsh.model.getParametrization(2, int(t), (0.5 * (p1 + p3)).tolist())
            nrm = np.asarray(gmsh.model.getNormal(int(t), uv), dtype=float)[:3]
            if float(np.dot(np.cross(p1 - p0, p3 - p0), nrm)) < 0:
                conn = [c[::-1] for c in conn]
        except Exception:  # noqa: BLE001
            pass
    gmsh.model.mesh.addElementsByType(int(t), 3, [], [x for c in conn for x in c])
    return None


__all__ = ["Plan", "plan", "rows_across", "mesh_curve", "mesh_strip", "STRIPS", "RINGS"]
