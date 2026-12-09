# Responsibility: FEATURE-ALIGNED SHELL MESHING (SHMESH-149) on the whole-part quad route (SHMESH-120): the part's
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

#: SHMESH-149 switches: fillet / bend strips as mapped rows; washer rings as one zipped row of quads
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
#: SHMESH-158: A STRIP IS FINE ACROSS, NOT ALONG ROUND A ROUND FACE IT ENCLOSES (gates below). A fillet whose long side is the whole
#: boundary of a face the quad mesher fills (a boss's flat top) holds its count along at that face's size (or its own,
#: where coarser), not the first mesh's: made fine at the features, the first mesh put 52 segments round lv_boss's top
#: fillet and the quad mesher filled the top inside with 585 quads of 1.6 mm (an enclosed face's quads grow as its rim
#: count squared; lv_boss came to 1.37x today's count). Other strips keep their counts: cut everywhere, lv_boss's
#: groove strips lost their rows (9.9 irregular nodes per 100 against 4.7). Rows across are as before.
STRIP_ALONG_NEIGHBOUR = True
STRIP_ALONG_ASPECT = 2.5
#: ... only where the rim's segments are under STRIP_ALONG_FINE of the enclosed face's size (lv_boss's top: about half;
#: a pan's floor in its fillets, 0.77 - recounted there, its corner pieces folded and the feature mesh was lost)
STRIP_ALONG_FINE = 0.6
STRIP_ALONG_ROUND = 0.9
#: corner faces (narrow curved faces with no four sides) kept out beside their strips and meshed after them by
#: Frontal quads. OFF: a pan's torus corner meshed after the quad mesher failed ("Impossible to mesh periodic
#: surface", 5 of 18 lab parts lost their strips for it); the quad mesher fills them with the flats
CORNERS = False
#: a strip's rows go up by one to an even count (the quad mesher holds every curve it shares even) only while each
#: row stays at least this share of the level's smallest element; else the strip falls back
EVEN_ROWS_FLOOR = 0.5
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
    slot_rows: set[int] = field(default_factory=set)        # slot washers' annuli, zipped as one row of quads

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


def _first_count(gmsh, curves: list[int]) -> int:
    """The segments the model's present (first) mesh has along these curves; 0 where one has none."""
    total = 0
    for c in curves:
        try:
            _ty, _tags, en = gmsh.model.mesh.getElements(1, int(c))
        except Exception:  # noqa: BLE001
            return 0
        k = int(sum(len(x) for x in en) // 2) if en else 0
        if k == 0:
            return 0
        total += k
    return total


def rows_across(width: float, turn: float, *, size: float, fmin: float, high: float | None) -> int:
    """SHMESH-149: rows of quads across a strip `width` wide turning `turn` radians: CURVE_PER_QUARTER a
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
    """SHMESH-149: which faces are feature strips (mapped rows), their counts, and what is kept out of the quad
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
        except Exception:  # noqa: BLE001, S112 - a face gmsh cannot read: left to the quad mesher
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
            if CORNERS and _loop(gmsh, t) is not None:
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
        # (along: the first mesh's own count on its long sides where it has one - the faces beside them were sized
        # with it, so the quad mesher's rows there need not bend to a new count)
        first = [_first_count(gmsh, side) for side in (a, b)]
        if all(first):
            n = max(2, max(first) + max(first) % 2)
        want[t] = ([a, e1, b, e2], r, n, le1, le2)
    if STRIP_ALONG_NEIGHBOUR and want:
        # (SHMESH-158: a face held inside the strips' long sides alone - a boss's flat top inside its fillet, the
        # fillet in two halves - sets their count along, never finer than its own size needs)
        long_of = {t: {abs(int(c)) for c in v[0][0]} | {abs(int(c)) for c in v[0][2]} for t, v in want.items()}
        all_long = set().union(*long_of.values())
        for s_ in sorted(fset - set(want) - set(rings)):
            h_s = float(size_of.get(s_, 0.0) or 0.0)
            bnd = {abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, s_)], oriented=False)}
            if h_s <= 0 or not bnd or not bnd <= all_long:
                continue
            # (a round face only - 4 pi area / perimeter squared at least STRIP_ALONG_ROUND: a pan's floor in its
            # fillets is enclosed too, and recounted there its corner strips folded and the feature mesh was lost)
            per_s = sum(float(gmsh.model.occ.getMass(1, c_)) for c_ in bnd)
            if per_s <= 0 or 4.0 * math.pi * float(gmsh.model.occ.getMass(2, s_)) / per_s ** 2 < STRIP_ALONG_ROUND:
                continue
            ring = {t for t, cs in long_of.items() if cs & bnd}
            # (only a closed ring of strips - each one's ends met by the others alone, a boss's fillet in halves: a
            # strip ending on a corner piece, a pan's floor fillets, recounted folded its corners)
            ends_ok = all({int(f_) for side in (want[t][0][1], want[t][0][3]) for c_ in side
                           for f_ in gmsh.model.getAdjacencies(1, abs(int(c_)))[0]} <= ring for t in ring)
            if not ends_ok:
                continue
            for t, cs in long_of.items():
                if not cs & bnd:
                    continue
                sides, r, n, le1, le2 = want[t]
                la, lb = _length(gmsh, sides[0]), _length(gmsh, sides[2])
                if 0.5 * (la + lb) / max(int(n), 1) >= STRIP_ALONG_FINE * h_s:
                    continue          # (a rim near the face's own size - a pan's floor: as before)
                h_nb = max(float(size_of.get(t, 0.0) or 0.0), h_s)
                # (never longer along than STRIP_ALONG_ASPECT rows across: a pan's floor inside its fillets took them to
                # long thin quads past the aspect limit, and the feature mesh lost to the plain one)
                h_nb = min(h_nb, STRIP_ALONG_ASPECT * 0.5 * (le1 + le2) / max(int(r), 1))
                want[t] = (sides, r, min(n, max(2, 2 * int(round(0.5 * (la + lb) / 2.0 / h_nb)))), le1, le2)
    # a curve shared by two strips takes one count: the first strip (by tag) sets it, the next adopts it
    count: dict[int, int] = {}
    side_counts: dict[int, tuple[list[int], list[int]]] = {}
    for t, (sides, r, n, le1, le2) in sorted(want.items()):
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
        def shown(c: int, t: int = t) -> bool:
            return any(int(s) in fset and int(s) != t and int(s) not in want and int(s) not in rings
                       and int(s) not in corner_ok for s in gmsh.model.getAdjacencies(1, c)[0])
        def counts_for(r_: int, a=a, b=b, n=n, e1=e1, e2=e2) -> dict[int, int] | None:
            plan_: dict[int, int] = {}
            for s_, k_ in ((a, n), (b, n), (e1, r_), (e2, r_)):
                ev = any(shown(c) for c in s_)
                if all(c in count for c in s_):
                    plan_.update({c: count[c] for c in s_})
                    continue
                if ev and k_ % 2:
                    return None
                ks = _spread(k_, [float(gmsh.model.occ.getMass(1, c)) for c in s_], even=ev)
                if sum(ks) != k_:
                    return None
                plan_.update(dict(zip(s_, ks, strict=True)))
            return plan_

        plan_c = counts_for(r)
        two = False
        if plan_c is None and r % 2 and not got_r and 0.5 * (le1 + le2) / (r + 1) >= EVEN_ROWS_FLOOR * fmin:
            # an odd count of rows against a face the quad mesher fills (it holds every curve even): one row more,
            # never under EVEN_ROWS_FLOOR of the level's smallest element (told: a row under it is said)
            plan_c = counts_for(r + 1)
            if plan_c is not None:
                r, two = r + 1, True
        if plan_c is None:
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
        P.steps[t] = ("fillet/bend: mapped rows (one more row: an even count against the quad mesher)" if two
                      else "fillet/bend: mapped rows")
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
    if CORNER_PARITY and P.corner:
        try:
            _even_corners(gmsh, P, count, held)
        except Exception:  # noqa: BLE001 - the counts as planned
            pass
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


#: SHMESH-160: A CORNER FACE BETWEEN STRIPS GETS AN EVEN COUNT ROUND IT. A feature corner (a small face where fillets
#: meet, kept out beside the strips and meshed after them by Frontal quads) whose every curve is counted by the strips
#: round it can be left with an odd number of segments all round: it keeps a triangle whatever the mesher does, and
#: the evening pass cannot help (every curve is held). Before the counts are locked, one is added along a chain: a
#: strip beside the corner takes one more along (or across), so the strip's opposite side takes one more too, and so
#: on through the strips it meets, until the chain ends on a free rim (a curve on no other face) or on another odd
#: corner (both evened). The chain never ends on a face the quad mesher fills (its curves are held even) or on a
#: curve another step holds; with no such chain within CORNER_PARITY_HOPS strips the counts stay as planned.
CORNER_PARITY = True
CORNER_PARITY_HOPS = 8


def _even_corners(gmsh, P: Plan, count: dict[int, int], held: dict[int, int]) -> None:
    """SHMESH-160 (module notes): `count` and the strips' rows in P.mapped changed in place; P.steps says so."""
    from collections import deque

    def bnd(t: int) -> list[int]:
        return sorted({abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, int(t))], oriented=False)})

    def adj(c: int) -> list[int]:
        return [int(x) for x in gmsh.model.getAdjacencies(1, int(c))[0]]

    def counted(t: int) -> bool:
        return all(c in count for c in bnd(t))

    def odd(t: int) -> bool:
        return counted(t) and sum(count[c] for c in bnd(t)) % 2 == 1

    def opposite(t: int, c: int):
        sides, _r = P.mapped[t]
        for i, side in enumerate(sides):
            if c in [abs(int(x)) for x in side]:
                o = [abs(int(x)) for x in sides[(i + 2) % 4]]
                return i, max(o, key=lambda x: float(gmsh.model.occ.getMass(1, x)))
        return None

    def chain(f0: int):
        # (state: the strip entered and the curve it was entered by, already counted one more)
        q = deque()
        for c in bnd(f0):
            if c in count and c not in held and len(adj(c)) == 2:
                for t in adj(c):
                    if t != f0 and t in P.mapped:
                        q.append((t, c, [c], []))
        while q:
            t, c, curves, strips = q.popleft()
            if len(strips) >= CORNER_PARITY_HOPS or t in [x for x, _i in strips]:
                continue
            got = opposite(t, c)
            if got is None:
                continue
            i, c2 = got
            if c2 in held or c2 in curves or c2 not in count:
                continue
            strips2, curves2 = strips + [(t, i)], curves + [c2]
            nxt = [g for g in adj(c2) if g != t]
            if not nxt:
                return curves2, strips2, None           # (a free rim)
            if len(nxt) > 1:
                continue
            g = nxt[0]
            if g in P.mapped:
                q.append((g, c2, curves2, strips2))
            elif g in P.corner and counted(g):
                if g != f0 and odd(g):
                    return curves2, strips2, g          # (another odd corner: both evened)
                for c3 in bnd(g):
                    if c3 == c2 or c3 in curves2 or c3 not in count or c3 in held or len(adj(c3)) != 2:
                        continue
                    for t3 in adj(c3):
                        if t3 != g and t3 in P.mapped:
                            q.append((t3, c3, curves2 + [c3], strips2))
        return None

    done: set[int] = set()
    for f0 in sorted(P.corner):
        if f0 in done or not odd(f0):
            continue
        got = chain(f0)
        if got is None:
            P.steps[f0] = "feature corner: Frontal quads after the strips (odd count round it: no chain to even it)"
            continue
        curves, strips, end = got
        for c in curves:
            count[c] += 1
        for t, i in strips:
            if i % 2:        # (its ends: one more row across)
                sides, r = P.mapped[t]
                P.mapped[t] = (sides, int(r) + 1)
        done.add(f0)
        P.steps[f0] = (f"feature corner: Frontal quads after the strips (odd count round it evened along "
                       f"{len(strips)} strip(s))")
        if end is not None:
            done.add(end)
            P.steps[end] = P.steps[f0]


# ------------------------------------------------------------------ the guard's structure measure

def irregular_per100(mesh) -> float:
    """Inside nodes (on no free edge) that do not have exactly four quads round them, per 100 elements."""
    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    n = len(mesh.xyz)
    if not (len(Q) + len(T)):
        return 0.0
    raw = [np.stack([E, np.roll(E, -1, axis=1)], axis=2).reshape(-1, 2) for E in (Q, T) if len(E)]
    pairs, counts = np.unique(np.sort(np.vstack(raw), axis=1), axis=0, return_counts=True)
    free = np.zeros(n, dtype=bool)
    free[pairs[counts == 1].ravel()] = True
    qv = np.bincount(Q.ravel(), minlength=n) if len(Q) else np.zeros(n, dtype=np.int64)
    tv = np.bincount(T.ravel(), minlength=n) if len(T) else np.zeros(n, dtype=np.int64)
    used = (qv + tv) > 0
    irr = used & ~free & ~((qv == 4) & (tv == 0))
    return 100.0 * float(irr.sum()) / float(len(Q) + len(T))


#: the guard keeps the feature mesh only with its irregular inside nodes per 100 elements at most GUARD_IRR times the
#: plain mesh's (plus GUARD_IRR_ADD) and its triangle share at most GUARD_TRIA over it (the irregular count already
#: takes in every inside node a triangle touches: this only catches a large swing to triangles)
GUARD_IRR = 1.05
GUARD_IRR_ADD = 0.3
GUARD_TRIA = 0.015


def guard_words(feat_mesh, plain_mesh) -> str | None:
    """Why the feature mesh is less structured than the plain one (None: it is not)."""
    i_f, i_p = irregular_per100(feat_mesh), irregular_per100(plain_mesh)
    t_f = len(feat_mesh.trias) / max(feat_mesh.n_elements, 1)
    t_p = len(plain_mesh.trias) / max(plain_mesh.n_elements, 1)
    if i_f > GUARD_IRR * i_p + GUARD_IRR_ADD:
        return f"more irregular nodes ({i_f:.1f} against {i_p:.1f} per 100 elements)"
    if t_f > t_p + GUARD_TRIA:
        return f"more triangles ({100 * t_f:.1f}% against {100 * t_p:.1f}%)"
    return None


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
    """SHMESH-149: a strip as `r` rows of quads between the nodes its two long sides carry (Coons blend of its four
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


# ------------------------------------------------------------------ slot washers (drawn before the first mesh)

#: SHMESH-149: a slot (two straight sides, two half-circle ends) in a flat face gets a washer too - one row of quads
#: round it, its ring drawn at a constant offset, every piece of the ring carrying its hole piece's count
SLOTS = True
#: the ring's width: about the end radius, never over the face's size nor under the shortest edge
SLOT_WIDTH_R = 1.0
#: room: the ring stays this share of its width clear of every other edge of its face
SLOT_ROOM = 0.5


def _arc_centre(P: np.ndarray) -> tuple[np.ndarray, float]:
    """The circle through the first, middle and last of these points (a plane arc): its centre and radius."""
    a, b, c = P[0], P[len(P) // 2], P[-1]
    ab, ac = b - a, c - a
    n = np.cross(ab, ac)
    nn = float(n @ n)
    if nn <= 0:
        raise ValueError("arc points in a line")
    cen = a + (np.cross(n, ab) * float(ac @ ac) + np.cross(ac, n) * float(ab @ ab)) / (2.0 * nn)
    return cen, float(np.linalg.norm(a - cen))


def _samples(gmsh, c: int, n: int = 9) -> np.ndarray:
    lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
    u = np.linspace(float(lo[0]), float(hi[0]), n)
    return np.asarray(gmsh.model.getValue(1, int(c), u.tolist()), dtype=float).reshape(-1, 3)


def _slot_shape(gmsh, cl: list[int]):
    """A slot (an obround hole): two straight sides alike and parallel, the rest arcs (circle or ellipse pieces, one
    end or both in several pieces) round the two ends' centres at one radius. (lines, [(arc, centre, radius,
    samples)], r, centre 1, centre 2) or None."""
    lines = [c for c in cl if gmsh.model.getType(1, c) == "Line"]
    rest = [c for c in cl if c not in lines]
    if len(lines) != 2 or not rest:
        return None
    E = [_samples(gmsh, c, 3)[[0, -1]] for c in lines]
    d0 = E[0][1] - E[0][0]
    d1 = E[1][1] - E[1][0]
    l0, l1 = float(np.linalg.norm(d0)), float(np.linalg.norm(d1))
    if l0 <= 0 or l1 <= 0 or abs(l0 - l1) > 0.02 * max(l0, l1) or abs(abs(float(d0 @ d1)) / (l0 * l1) - 1) > 1e-3:
        return None
    # the two ends: each line end paired with the other line's nearest end; a centre midway, the radius half across
    ends = []
    for p in E[0]:
        q = E[1][int(np.argmin(np.linalg.norm(E[1] - p, axis=1)))]
        ends.append((0.5 * (p + q), 0.5 * float(np.linalg.norm(p - q))))
    (c1, r1), (c2, r2) = ends
    r = min(r1, r2)
    if r <= 0 or abs(r1 - r2) > 0.02 * r:
        return None
    geo = []
    for c in rest:
        P = _samples(gmsh, c)
        cen = c1 if np.linalg.norm(P.mean(axis=0) - c1) < np.linalg.norm(P.mean(axis=0) - c2) else c2
        if float(np.abs(np.linalg.norm(P - cen, axis=1) - r).max()) > 0.02 * r:
            return None
        geo.append((c, cen, r, P))
    return lines, geo, r, c1, c2


def _even(x: float, least: int) -> int:
    return max(least, 2 * int(round(x / 2.0)))


def imprint_slots(gmsh, tag_of: dict[int, int], size_of: dict[int, float], *, low: float | None,
                  high: float | None, skip: set[int] | frozenset = frozenset()) -> tuple[list[dict], dict[str, int]]:
    """SHMESH-149: every slot of a flat face (one inner loop of two lines and two half-circles, shared with no other
    face) gets its washer ring drawn: the face is cut along the ring (a copy tried first), `tag_of` follows. Returns
    ([{"annulus", "hole", "ring", "counts": {curve: segments}}], {why a slot has none: count}). Never raises: a face
    that fails keeps no slot ring."""
    made: list[dict] = []
    why: dict[str, int] = {}

    def no(w: str) -> None:
        why[w] = why.get(w, 0) + 1

    done_c: set[int] = set()        # curves of a slot ringed, or of a ring drawn: never ringed again
    tried: set[tuple] = set()
    for _pass in range(64):
        n_before = len(made) + sum(why.values())
        _imprint_pass(gmsh, tag_of, size_of, low, high, skip, made, no, done_c, tried)
        if len(made) + sum(why.values()) == n_before:
            break
    return made, why


def _imprint_pass(gmsh, tag_of, size_of, low, high, skip, made, no, done_c, tried) -> None:
    """One pass over the faces: at most one slot ring drawn per face (its tag changes with the cut)."""
    from meshpipeline.engines.gmsh import shell_structured as ST_

    occ = gmsh.model.occ
    for t, _k in sorted(tag_of.items()):
        if t in skip:
            continue
        try:
            if not ST_._flat(gmsh, t):
                continue
            _l, loops = ST_._curve_loops(gmsh, t)
            loops = [[abs(int(c)) for c in cl] for cl in loops if len(cl)]
            if len(loops) < 2:
                continue
            length = [sum(float(occ.getMass(1, c)) for c in cl) for cl in loops]
            outer = int(np.argmax(length))
            others = [c for j, cl in enumerate(loops) for c in cl]
            h = float(size_of.get(t, 0.0))
            for j, cl in enumerate(loops):
                if j == outer or set(cl) & done_c:
                    continue
                shape = _slot_shape(gmsh, cl)
                if shape is None:
                    continue
                key = tuple(sorted(cl))
                if key in tried:
                    continue
                tried.add(key)
                if any(len(gmsh.model.getAdjacencies(1, c)[0]) != 1 for c in cl):
                    no("shared with another face")
                    continue
                lines, geo, r, c1, c2 = shape
                width = min(h, max(float(low or 0.0), SLOT_WIDTH_R * r))
                if high is not None:
                    width = min(width, float(high))
                # room: every other edge of the face clear of the ring by SLOT_ROOM of its width
                seg = c2 - c1
                L2 = max(float(seg @ seg), 1e-300)
                gap = math.inf
                for c in others:
                    if c in cl:
                        continue
                    Q = _samples(gmsh, c, 64)
                    tt = np.clip(((Q - c1) @ seg) / L2, 0.0, 1.0)
                    d = np.linalg.norm(Q - (c1 + tt[:, None] * seg), axis=1) - r
                    gap = min(gap, float(d.min()))
                if gap < width * (1.0 + SLOT_ROOM):
                    no("too close to an edge or another hole")
                    continue
                R = r + width
                along = max(float(low or 0.0), min(width, h))
                k_a = _even(math.pi * r / along, 4)
                k_l = _even(float(np.mean([occ.getMass(1, c) for c in lines])) / along, 2)
                # (an end drawn as several arcs: its count spread over them by length, each piece even)
                per_arc: dict[int, int] = {}
                for cen_ in (c1, c2):
                    end = [g for g in geo if float(np.linalg.norm(g[1] - cen_)) <= 1e-6 + 0.02 * r]
                    lens = [float(occ.getMass(1, g[0])) for g in end]
                    per_arc.update(dict(zip([g[0] for g in end], _spread(k_a, lens, even=True), strict=True)))

                def off(p: np.ndarray, geo=geo, R=R) -> list[float]:
                    g = min(geo, key=lambda g_: abs(float(np.linalg.norm(p - g_[1])) - g_[2]))
                    return (g[1] + (p - g[1]) * (R / g[2])).tolist()

                def tools(lines=lines, geo=geo) -> list[tuple[int, int]]:
                    out = []
                    for c in lines:
                        P = _samples(gmsh, c, 3)
                        out.append((1, occ.addLine(occ.addPoint(*off(P[0])), occ.addPoint(*off(P[-1])))))
                    for _c, _cen, _r, P in geo:
                        out.append((1, occ.addCircleArc(occ.addPoint(*off(P[0])), occ.addPoint(*off(P[len(P) // 2])),
                                                        occ.addPoint(*off(P[-1])), center=False)))
                    return out

                # a copy first: the ring must cut the face in exactly two
                copy = occ.copy([(2, t)])
                _o, cmap = occ.fragment(copy, tools())
                occ.synchronize()
                cells = [x for d, x in cmap[0] if d == 2]
                occ.remove([(2, x) for x in cells], recursive=True)
                occ.synchronize()
                ST_._remove_loose(gmsh, {c for got in cmap[1:] for d, c in got if d == 1})
                if len(cells) != 2:
                    no("its ring would cut another edge of its face")
                    continue
                _o, omap = occ.fragment([(2, t)], tools())
                occ.synchronize()
                kk = tag_of.pop(t)
                new = [x for d, x in omap[0] if d == 2]
                for x in new:
                    tag_of[x] = kk
                ring = sorted({c for got in omap[1:] for d, c in got if d == 1})
                ann = None
                for x in new:
                    bnd = {abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, x)], oriented=False)}
                    if set(ring) <= bnd and len(bnd) > len(ring):
                        ann = (x, sorted(bnd - set(ring)))
                done_c.update(ring)
                if ann is None:
                    no("its ring did not close round it")
                    break                        # (the face is cut: its other slots wait for the next pass)
                done_c.update(ann[1])
                # each piece's count: a line's k_l; an arc piece the count of the hole arc it lies beside (its own, or
                # the one its centre's direction is nearest)
                counts = {}
                hole_dir = {g[0]: (g[3][len(g[3]) // 2] - g[1]) for g in geo}     # (sampled before the cut)
                for c in [*ann[1], *ring]:
                    if gmsh.model.getType(1, c) == "Line":
                        counts[c] = k_l
                        continue
                    if c in per_arc:
                        counts[c] = per_arc[c]
                        continue
                    m_ = _samples(gmsh, c, 3)[1]
                    best = min(geo, key=lambda g: float(np.linalg.norm(
                        (m_ - g[1]) / max(float(np.linalg.norm(m_ - g[1])), 1e-300)
                        - hole_dir[g[0]] / max(float(np.linalg.norm(hole_dir[g[0]])), 1e-300))) +
                        (0.0 if float(np.linalg.norm(m_ - g[1])) < 1.5 * R else 10.0))
                    counts[c] = per_arc.get(best[0], k_a)
                made.append({"annulus": ann[0], "hole": ann[1], "ring": ring, "counts": counts,
                             "width": width, "r": r})
                break                            # (one slot a face a pass: the face's tag has changed)
        except Exception as exc:  # noqa: BLE001 - a slot ring never costs the mesh
            no(f"its ring failed ({type(exc).__name__}: {str(exc)[:80]})")


__all__ = ["Plan", "plan", "rows_across", "mesh_curve", "mesh_strip", "imprint_slots", "STRIPS", "RINGS", "SLOTS"]
