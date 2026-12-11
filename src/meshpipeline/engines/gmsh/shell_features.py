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

from meshpipeline.engines.gmsh import shell_layout as SL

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
#: SHMESH-162: a strip side some of whose curves another step holds keeps those counts, the rest spread (else the strip
#: fell back whenever a held curve's count differed from the spread)
CUT_HELD_SIDES = True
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
    box_rows: dict[int, list[int]] = field(default_factory=dict)  # SHMESH-179: kite box annulus -> its corner points
    layout: dict[int, tuple] = field(default_factory=dict)  # SHMESH-181: strip -> (the plan's key, rows wished)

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


#: SHMESH-178: A STRIP BESIDE A FOUR-SIDED PANEL TAKES THE PANEL'S COUNT ALONG. A fillet's own size is set by its turn
#: across; along it nothing turns. Counted along at its own size (the first mesh's count on its sides), lg_groove_mid's
#: groove fillets put 58 segments (2.8 mm) on the long side of a flat panel whose far side the quad mesher gave 30
#: (5.45 mm): the panel could not keep its rows and was paved in rings spreading out from the holes across it, with
#: 1.54 times the elements. Now where a strip's long side is one whole side of a four-sided panel the quad mesher
#: fills, and the panel's far side is a free edge of the part (the quad mesher counts it from its size alone), the strip
#: takes the count of that far side (made even), so the panel's rows run straight across -
#: never longer along than STRIP_ALONG_ASPECT rows across. Strips chained to it adopt the count through their shared
#: curves as before; both long sides on panels that want two counts: as before
STRIP_ALONG_PANEL = True
#: SHMESH-180: ... and that count is 2 more than a multiple of 4. The quad mesher halves a count it is given and,
#: along a four-sided face, rounds the half up to an odd number: a panel side given 32 came out 34 (lg_groove_mid), the
#: strips beside it were fitted again after the mesher, and a strip laid out round a hole (SHMESH-179) no longer met its
#: other side node to node. Asked 34, the mesher keeps 34
PANEL_HALF_ODD = True


def _along_panel(gmsh, want: dict, P, fset: set[int], rings: set[int]) -> None:
    """SHMESH-178 (module notes): each strip in `want` whose long side is a whole side of a four-sided panel (a face
    P.steps sends to the quad mesher) recounted along to the panel's far side's first count."""
    done: dict[int, int] = {}
    for t, (sides, r, _n, le1, le2) in sorted(want.items()):
        a, _e1, b, _e2 = sides
        la, lb = _length(gmsh, a), _length(gmsh, b)
        got: set[int] = set()
        for s in (a, b):
            cs = {abs(int(c)) for c in s}
            for f in sorted({int(f_) for c in cs for f_ in gmsh.model.getAdjacencies(1, c)[0]} - {int(t)}):
                if f not in fset or f in rings or f in want or \
                        P.steps.get(f) not in ("flat: quad mesher", "curved panel: quad mesher"):
                    continue
                fs = _sides(gmsh, f)
                if fs is None:
                    continue
                at = [i for i, side in enumerate(fs) if {abs(int(c)) for c in side} == cs]
                if len(at) != 1:
                    continue
                far = fs[(at[0] + 2) % 4]
                if any(len(gmsh.model.getAdjacencies(1, abs(int(c)))[0]) != 1 for c in far):
                    continue          # (a far side shared with another face - a hat's web between two fillets - is held
                    #                   by that face's own count: recounted to it, sl_hat's flanges lost 18 quads)
                k = _first_count(gmsh, far)
                if k > 0:
                    k = max(2, k + k % 2)
                    if PANEL_HALF_ODD and k % 4 == 0:
                        k += 2
                    got.add(k)
        if len(got) != 1:
            continue
        k = got.pop()
        if 0.5 * (la + lb) / k > STRIP_ALONG_ASPECT * 0.5 * (le1 + le2) / max(int(r), 1):
            continue
        want[t] = (sides, r, k, le1, le2)
        done[t] = k
    # (the strips chained to a recounted one through a shared long curve adopt its count - a fillet in two faces, a
    # groove's two fillets - whatever their tags, where it keeps them within the aspect limit)
    moved = bool(done)
    while moved:
        moved = False
        for t, (sides, r, _n, le1, le2) in sorted(want.items()):
            if t in done:
                continue
            mine = {abs(int(c)) for s in (sides[0], sides[2]) for c in s}
            ks = {k for u, k in done.items() if mine & {abs(int(c)) for s in (want[u][0][0], want[u][0][2])
                                                         for c in s}}
            if len(ks) != 1:
                continue
            k = ks.pop()
            la, lb = _length(gmsh, sides[0]), _length(gmsh, sides[2])
            if 0.5 * (la + lb) / k > STRIP_ALONG_ASPECT * 0.5 * (le1 + le2) / max(int(r), 1):
                continue
            want[t] = (sides, r, k, le1, le2)
            done[t] = k
            moved = True


def plan(gmsh, faces: list[int], size_of: dict[int, float], *, fmin: float, high: float | None,
         rings: set[int] | frozenset = frozenset(), held: dict[int, int] | None = None,
         pinned: set[int] | frozenset = frozenset()) -> Plan:
    """SHMESH-149: which faces are feature strips (mapped rows), their counts, and what is kept out of the quad
    mesher. `size_of`, `fmin`, `high` in model units; `rings`: the washer annuli (kept out already); `held`: curve
    counts another step set (kept: a strip that needs another count there falls back); `pinned`: held curves a strip's
    side may share with others (SHMESH-162's cut rings: those kept, the rest of the side spread)."""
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
        # SHMESH-181: the layout plan's mapped / free for this face comes before the rules' own choice
        force = SL.face_mapped(t) if SL.active() else None
        if force is False:
            P.steps[t] = "free (the layout plan): quad mesher"
            continue
        if kind == "Plane" and not force:
            P.steps[t] = "flat: quad mesher"
            continue
        size = float(size_of.get(t, 0.0))
        per = sum(float(gmsh.model.occ.getMass(1, abs(int(c))))
                  for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False))
        width = 2.0 * float(gmsh.model.occ.getMass(2, t)) / per if per > 0 else 0.0
        if size <= 0 or (width >= NARROW * size and not force):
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
        wish = SL.strip_rows(gmsh, t, list(a) + list(b)) if SL.active() else None
        if wish is not None:
            # SHMESH-181: the layout plan's rows across this strip (its counts close below as any strip's)
            r = int(wish[1])
            P.layout[t] = wish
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
    if STRIP_ALONG_PANEL and want:
        _along_panel(gmsh, want, P, fset, set(rings))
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
        if SL.active() and SL.held_curves():
            # SHMESH-181: a side the layout plan holds sets the strip's count there (along, or rows across when no
            # rows were wished), so the strip keeps its rows with the plan's count instead of falling back to the quad
            # mesher on "a curve's count is held by another step"
            ph = SL.held_curves()
            hn = {sum(ph[abs(int(c))] for c in s) for s in (a, b) if s and all(abs(int(c)) in ph for c in s)}
            hr = {sum(ph[abs(int(c))] for c in s) for s in (e1, e2) if s and all(abs(int(c)) in ph for c in s)}
            if len(hn) == 1 and not got_n:
                n = hn.pop()
            if len(hr) == 1 and not got_r and t not in P.layout:
                r = hr.pop()
        # the curves the quad mesher meshes (shared with a face it fills) need an even count each
        def shown(c: int, t: int = t) -> bool:
            return any(int(s) in fset and int(s) != t and int(s) not in want and int(s) not in rings
                       and int(s) not in corner_ok for s in gmsh.model.getAdjacencies(1, c)[0])
        def counts_for(r_: int, a=a, b=b, n=n, e1=e1, e2=e2) -> dict[int, int] | None:
            plan_: dict[int, int] = {}
            ph_ = SL.held_curves() if SL.active() and SL.counted() else {}
            for s_, k_ in ((a, n), (b, n), (e1, r_), (e2, r_)):
                ev = any(shown(c) for c in s_)
                if all(c in count for c in s_):
                    plan_.update({c: count[c] for c in s_})
                    continue
                if s_ and all(c in ph_ for c in s_) and sum(ph_[c] for c in s_) == k_:
                    # SHMESH-192: a side the count plan holds whole keeps the plan's own split over its curves
                    plan_.update({c: int(ph_[c]) for c in s_})
                    continue
                if ev and k_ % 2:
                    return None
                fixed_ = {c: int(held[c]) for c in s_ if c in held and c in pinned} if CUT_HELD_SIDES else {}
                if fixed_ and len(fixed_) < len(s_):
                    # (SHMESH-162: a side some of whose curves another step holds - a ring cut by the strip - keeps
                    # them; the rest of the side takes what is left, spread by length)
                    rest_ = [c for c in s_ if c not in fixed_]
                    left_ = k_ - sum(fixed_.values())
                    if left_ < (2 if ev else 1) * len(rest_) or (ev and left_ % 2):
                        return None
                    ks_r = _spread(left_, [float(gmsh.model.occ.getMass(1, c)) for c in rest_], even=ev)
                    if sum(ks_r) != left_:
                        return None
                    plan_.update(fixed_)
                    plan_.update(dict(zip(rest_, ks_r, strict=True)))
                    continue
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
            if any(s in fset and s not in P.hide and s not in rings for s in adj) or (CUT_HELD_SIDES and c in pinned):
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


#: SHMESH-176: a triangle is in a knot when at least KNOT_OTHERS other triangles have their centres within KNOT_SIZES
#: element sizes of its own (what the eye reads as a cluster of triangles, not a lone one)
KNOT_SIZES = 2.0
KNOT_OTHERS = 2


def look_figures(mesh, size_mm: float | None = None) -> dict:
    """SHMESH-176: what the eye sees of a finished shell mesh - its triangles, the triangles in knots (KNOT_SIZES,
    KNOT_OTHERS; the element size `size_mm`, else the median edge), and its irregular inside nodes per 100 elements."""
    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    xyz = np.asarray(mesh.xyz, dtype=float)
    knots = 0
    if len(T) > KNOT_OTHERS:
        size = float(size_mm or 0.0)
        if size <= 0.0:
            E = Q if len(Q) else T
            size = float(np.median(np.linalg.norm(xyz[E] - xyz[np.roll(E, -1, axis=1)], axis=2)))
        from scipy.spatial import cKDTree

        c = xyz[T].mean(axis=1)
        near = cKDTree(c).query_ball_point(c, KNOT_SIZES * size, return_length=True)
        knots = int((np.asarray(near) > KNOT_OTHERS).sum())
    out = {"elements": int(len(Q) + len(T)), "trias": int(len(T)), "knots": knots,
           "irregular_per100": round(irregular_per100(mesh), 3)}
    try:
        out.update(row_figures(mesh))
        out.update(symmetry_figures(mesh, size_mm))
    except Exception:  # noqa: BLE001 - a figure not read is left out: the judge reads what it has
        pass
    return out


#: SHMESH-177: A ROW IS STRAIGHT WHERE THE TWO CORNERS ON ONE SIDE OF IT ADD TO 180 DEGREES. At an inside node with four
#: quads round it the grid line through it runs from one neighbour to the opposite one; the two quad corners on one
#: side of that line add to 180 degrees when it runs straight (on a flat face, and on a cylinder's or cone's face laid
#: out flat). A ring round a hole bends its rows (the hole's turn over the ring's few nodes); a panel whose rows bend
#: everywhere - ripples spreading out from its holes - bends them at most of its nodes. Read: the share of those nodes
#: whose rows bend more than ROW_BEND_DEG ("rows_bent_pct"), and their mean bend in degrees ("row_bend_mean")
ROW_BEND_DEG = 8.0


def row_figures(mesh) -> dict:
    """SHMESH-177: how far the grid lines bend at the inside nodes with four quads round them (module notes)."""
    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    xyz = np.asarray(mesh.xyz, dtype=float)
    n = len(xyz)
    if not len(Q):
        return {"rows_bent_pct": 0.0, "row_bend_mean": 0.0}
    raw = [np.stack([E, np.roll(E, -1, axis=1)], axis=2).reshape(-1, 2) for E in (Q, T) if len(E)]
    pairs, counts = np.unique(np.sort(np.vstack(raw), axis=1), axis=0, return_counts=True)
    free = np.zeros(n, dtype=bool)
    free[pairs[counts == 1].ravel()] = True
    qv = np.bincount(Q.ravel(), minlength=n)
    tv = np.bincount(T.ravel(), minlength=n) if len(T) else np.zeros(n, dtype=np.int64)
    reg = (qv == 4) & (tv == 0) & ~free
    # each quad corner: its node, its angle, and the two neighbours it lies between
    P = xyz[Q]
    a = np.roll(P, 1, axis=1) - P
    b = np.roll(P, -1, axis=1) - P
    c = (a * b).sum(2) / np.maximum(np.linalg.norm(a, axis=2) * np.linalg.norm(b, axis=2), 1e-300)
    ang = np.degrees(np.arccos(np.clip(c, -1.0, 1.0))).ravel()
    node = Q.ravel()
    nxt = np.roll(Q, -1, axis=1).ravel()
    prv = np.roll(Q, 1, axis=1).ravel()
    keep = reg[node]
    if not keep.any():
        return {"rows_bent_pct": 0.0, "row_bend_mean": 0.0}
    # (the two corners at a node on one edge out of it: their sum is the angle on that side of the line across it)
    key = np.concatenate([node[keep] * n + nxt[keep], node[keep] * n + prv[keep]])
    val = np.concatenate([ang[keep], ang[keep]])
    order = np.argsort(key, kind="stable")
    key, val = key[order], val[order]
    first = np.r_[True, key[1:] != key[:-1]]
    start = np.flatnonzero(first)
    size = np.diff(np.r_[start, len(key)])
    two = size == 2
    side = val[start[two]] + val[start[two] + 1]
    bend = np.abs(side - 180.0)
    nodes = key[start[two]] // n
    worst = np.zeros(n)
    np.maximum.at(worst, nodes, bend)
    at = np.unique(nodes)
    w = worst[at]
    return {"rows_bent_pct": round(100.0 * float((w > ROW_BEND_DEG).mean()), 2),
            "row_bend_mean": round(float(w.mean()), 2)}


#: SHMESH-177: A SYMMETRIC PART MESHED SYMMETRIC. The part's mirror planes and turns (2 to 8 fold) are read from the
#: mesh's own feature lines (free edges and the borders between faces), sampled every SYM_STEP element sizes: a map
#: is the part's when it carries those lines onto themselves (99% within SYM_TOL sizes) and moves them at all. Read:
#: the share of nodes with no node at their image within SYM_NODE_TOL sizes, mean over the maps ("sym_off_pct"; None
#: when the part has none)
SYM_STEP = 0.125
SYM_TOL = 0.1
SYM_NODE_TOL = 0.1


def symmetry_figures(mesh, size_mm: float | None = None) -> dict:
    """SHMESH-177: the part's symmetries read from the mesh's feature lines, and how far the mesh keeps them."""
    from scipy.spatial import cKDTree

    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    xyz = np.asarray(mesh.xyz, dtype=float)
    nq = len(Q)
    if not (nq + len(T)):
        return {"sym_off_pct": None}
    mid = list(getattr(mesh, "mid", None) or [])
    owner = np.asarray([hash(str(m)) for m in mid], dtype=np.int64) if len(mid) == nq + len(T) else \
        np.zeros(nq + len(T), dtype=np.int64)
    e_raw, e_own = [], []
    for E, off in ((Q, 0), (T, nq)):
        if len(E):
            k = E.shape[1]
            e_raw.append(np.stack([E, np.roll(E, -1, axis=1)], axis=2).reshape(-1, 2))
            e_own.append(np.repeat(owner[off:off + len(E)], k))
    S = np.sort(np.vstack(e_raw), axis=1)
    own = np.concatenate(e_own)
    order = np.lexsort((S[:, 1], S[:, 0]))
    S, own = S[order], own[order]
    first = np.r_[True, (S[1:] != S[:-1]).any(axis=1)]
    gid = np.cumsum(first) - 1
    cnt = np.bincount(gid)
    omin = np.full(len(cnt), np.iinfo(np.int64).max)
    omax = np.full(len(cnt), np.iinfo(np.int64).min)
    np.minimum.at(omin, gid, own)
    np.maximum.at(omax, gid, own)
    line = (cnt == 1) | (omin != omax)
    L = S[first][line]
    if not len(L):
        return {"sym_off_pct": None}
    used_n = np.unique(np.concatenate([Q.ravel(), T.ravel()]))
    X = xyz[used_n]
    size = float(size_mm or 0.0)
    if size <= 0.0:
        size = float(np.median(np.linalg.norm(xyz[S[:, 0]] - xyz[S[:, 1]], axis=1)))
    # the feature lines sampled densely
    A_, B_ = xyz[L[:, 0]], xyz[L[:, 1]]
    seg = np.linalg.norm(B_ - A_, axis=1)
    k = np.maximum(1, np.ceil(seg / (SYM_STEP * size)).astype(int))
    rep = np.repeat(np.arange(len(L)), k)
    t = (np.arange(len(rep)) - np.repeat(np.cumsum(k) - k, k)) / np.repeat(k, k)
    F = A_[rep] + (B_[rep] - A_[rep]) * t[:, None]
    if len(F) > 60000:
        F = F[:: int(math.ceil(len(F) / 60000))]
    tree = cKDTree(F)
    sub = F[:: max(1, len(F) // 4000)]
    cen = F.mean(axis=0)
    C = F - cen
    _w, V = np.linalg.eigh(C.T @ C)
    axes = [V[:, i] for i in range(3)]
    for j in range(3):
        e = np.zeros(3)
        e[j] = 1.0
        if all(abs(float(e @ a)) < 0.999 for a in axes):
            axes.append(e)
    tol = SYM_TOL * size
    images: list = []

    def fits(M, off) -> bool:
        Y = sub @ M.T + off
        if float(np.abs(Y - sub).max()) < tol:
            return False                     # (moves nothing: the plane of a flat part)
        d, _i = tree.query(Y)
        if float(np.percentile(d, 99)) >= tol:
            return False
        if any(float(np.abs(Y - Z).max()) < tol for Z in images):
            return False                     # (a map found already)
        images.append(Y)
        return True

    maps = []
    for a in axes:
        a = a / np.linalg.norm(a)
        M = np.eye(3) - 2.0 * np.outer(a, a)
        if fits(M, 2.0 * float(cen @ a) * a):
            maps.append((M, 2.0 * float(cen @ a) * a))
        for fold in range(8, 1, -1):
            th = 2.0 * math.pi / fold
            K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
            R = np.eye(3) + math.sin(th) * K + (1.0 - math.cos(th)) * K @ K
            if fits(R, cen - R @ cen):
                maps.append((R, cen - R @ cen))
                break
    if not maps:
        return {"sym_off_pct": None, "sym_maps": 0}
    nt = cKDTree(X)
    off = [float((nt.query(X @ M.T + o)[0] > SYM_NODE_TOL * size).mean()) for M, o in maps]
    return {"sym_off_pct": round(100.0 * float(np.mean(off)), 2), "sym_maps": len(maps)}


# ------------------------------------------------------------------ applied in the quad route's child process

def _point_node(gmsh, p: int) -> tuple[int, np.ndarray]:
    tags, xyz, _par = gmsh.model.mesh.getNodes(0, int(p))
    return int(tags[0]), np.asarray(xyz, dtype=float)[:3]


def _ends(gmsh, c: int) -> tuple[int, int]:
    b = [abs(int(p)) for _d, p in gmsh.model.getBoundary([(1, int(c))], oriented=True)]
    return b[0], b[-1]


def mesh_curve(gmsh, c: int, k: int) -> None:
    """A curve meshed afresh in `k` segments of equal length (its own nodes and line elements)."""
    lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
    u = np.linspace(float(lo[0]), float(hi[0]), 401)
    X = np.asarray(gmsh.model.getValue(1, int(c), u.tolist()), dtype=float).reshape(-1, 3)
    s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(X, axis=0), axis=1))])
    want = np.linspace(0.0, s[-1], int(k) + 1)[1:-1]
    mesh_curve_at(gmsh, c, np.interp(want, s, u))


def mesh_curve_at(gmsh, c: int, us) -> None:
    """A curve meshed afresh with its inner nodes at the parameters `us` (its own nodes and line elements)."""
    gmsh.model.mesh.clear([(1, int(c))])
    p0, p1 = _ends(gmsh, c)
    lo, _hi = gmsh.model.getParametrizationBounds(1, int(c))
    X = np.asarray(gmsh.model.getValue(1, int(c), [float(lo[0])]), dtype=float).reshape(-1, 3)
    us = np.sort(np.asarray(us, dtype=float))
    t0 = int(gmsh.model.mesh.getMaxNodeTag()) + 1
    tags = list(range(t0, t0 + len(us)))
    if len(us):
        xyz = np.asarray(gmsh.model.getValue(1, int(c), us.tolist()), dtype=float)
        gmsh.model.mesh.addNodes(1, int(c), tags, xyz.tolist(), us.tolist())
    (a, pa), (b, pb) = _point_node(gmsh, p0), _point_node(gmsh, p1)
    if float(np.linalg.norm(X[0] - pb)) < float(np.linalg.norm(X[0] - pa)):
        # (SHMESH-162: the curve's oriented ends run against its parameter - an arc of a hole: its nodes, laid in
        # parameter order, joined from the other end crossed each other)
        a, b = b, a
    chain = [a, *tags, b]
    conn = [x for i in range(len(chain) - 1) for x in (chain[i], chain[i + 1])]
    gmsh.model.mesh.addElementsByType(int(c), 1, [], conn)


#: SHMESH-183: A SIDE'S NODES ARE READ IN THE ORDER ITS SEGMENTS JOIN THEM. A strip's side nodes were ordered by their
#: parameters found again by projection onto the curve, the curve's direction read from its two ends' parameters. On a
#: piece of a closed curve (an IGES groove's half circle: parameters 8.93..17.85 of a period of 17.85) the far end read
#: back as 0, the side ran backwards inside its own ends, and the mapped rows joined each node to the one opposite across
#: the half circle: a fan of 96 mm elements over the groove floor. Now the curve's own line elements are walked from one
#: end to the other; the parameters are used only where that walk fails
SIDE_WALK = True
#: SHMESH-183: a mapped strip's grid with an edge over this many times the longest segment on its four sides is not
#: laid (the strip is meshed after by Frontal quads, said): a strip's rows never span it
STRIP_EDGE_X = 4.0


def _walk(gmsh, c: int, n0: int, n1: int) -> list[int] | None:
    """The node tags along curve c's mesh from node n0 to node n1, by walking its line elements, or None."""
    nxt: dict[int, list[int]] = {}
    _ty, _et, en = gmsh.model.mesh.getElements(1, int(c))
    for e in (np.asarray(en[0], dtype=np.int64).reshape(-1, 2) if en else ()):
        p, q = int(e[0]), int(e[1])
        nxt.setdefault(p, []).append(q)
        nxt.setdefault(q, []).append(p)
    out, prev = [int(n0)], None
    while out[-1] != int(n1):
        step = [q for q in nxt.get(out[-1], []) if q != prev]
        if len(step) != 1 or len(out) > len(nxt) + 1:
            return None
        prev = out[-1]
        out.append(step[0])
    return out if len(out) >= 2 else None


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
        walked = _walk(gmsh, c, n0, n1) if SIDE_WALK else None
        if walked is not None and len(walked) == len(inner) + 2 and set(walked[1:-1]) == {int(tags[i]) for i in inner}:
            # (SHMESH-183: the nodes in the order the curve's own segments join them)
            at = {int(tg): i for i, tg in enumerate(tags.tolist())}
            order = [at[v] for v in walked[1:-1]]
        else:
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


def _strip_too_long(XA, XB, X1, X2, P_in, n: int, r: int) -> str | None:
    """SHMESH-183: why a strip's grid (sides XA, XB along, X1, X2 across; inner places P_in row by row) is not laid -
    an element edge over STRIP_EDGE_X times the sides' longest median segment (a side read out of order has a few
    long jumps, its median none) - or None."""
    G = np.zeros((n + 1, r + 1, 3))
    G[:, 0], G[:, r], G[0, :], G[n, :] = XA, XB, X1, X2
    if n > 1 and r > 1:
        G[1:n, 1:r] = np.asarray(P_in, dtype=float).reshape(n - 1, r - 1, 3)
    seg = max(float(np.median(np.linalg.norm(np.diff(S, axis=0), axis=1))) for S in (XA, XB, X1, X2) if len(S) > 1)
    worst = max(float(np.linalg.norm(np.diff(G, axis=0), axis=2).max()) if n else 0.0,
                float(np.linalg.norm(np.diff(G, axis=1), axis=2).max()) if r else 0.0)
    if worst > STRIP_EDGE_X * max(seg, 1e-300):
        return f"its rows would span it ({worst:.3g} against sides' {seg:.3g})"
    return None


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
    long_ = _strip_too_long(XA, XB, X1, X2, P if new_tags else np.zeros((0, 3)), n, r)
    if long_:
        return long_
    if new_tags:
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


# ------------------------------------------------------------------ rings cut by an edge (drawn before the first mesh)

#: SHMESH-162: A HOLE TOO CLOSE TO AN EDGE FOR A WHOLE RING TAKES A RING CUT BY THAT EDGE. A round hole whose rim
#: comes within CUT_ROOM ring widths of an edge of its face (a bolt hole beside a fillet) had no ring at all - the
#: washer step refused it ("too close to an edge") and the quad mesher left triangles round it. Now its ring runs out
#: to that edge: on the side facing the edge the ring's outer row IS the edge (the strip beside it - a fillet's rows -
#: meets the ring node to node), elsewhere it is a line on the face. One edge near: the ring is a D - two straight legs
#: square off the edge, a half circle round the far side. Edges near on both sides (a hole in a groove's floor): the
#: ring is a box - two straight lines across from edge to edge. The ring is one row of quads (its hole's count equal
#: to its outer loop's, each piece's count from the angle it covers round the hole); the faces it cuts (its own and
#: the ones beside the edges it ends on, so the cut stays conformal) are cut on a copy first. A hole the edge all but
#: touches (under CUT_LEAST of a width), with another hole beside it, or whose lines would come within CUT_CLEAR of a
#: width of another edge keeps no ring, and why is told.
CUT_RINGS = False
#: the pieces of a face cut round a hole kept out of the quad mesher with its ring (meshed after it)
CUT_KEEP_PIECES = True
#: the ring's outside a circle round the hole cut off by the edge(s) (its corners on an edge open, about 110 to 160
#: degrees, one quad each side of the line from the hole), not lines square off the edge (90 degree corners: one row
#: splits them 45 / 45 - the strict level's quad corner limit - and they were cut into triangles)
CUT_CIRCLE = True
#: (the circle's radius at least this times the distance to the farthest edge it is cut by)
CUT_CIRCLE_OVER = 1.1
CUT_ROOM = 1.5
CUT_LEAST = 0.2
CUT_CLEAR = 0.4
CUT_ROUND = 0.05
#: the edge where the ring's lines end lies no further than this many widths past its nearest point to the hole
CUT_FAR = 1.0
#: SHMESH-179: A HOLE IN A NARROW STRIP IS LAID OUT FIRST. A round hole with an edge close on both sides (a hole in a
#: groove's floor between two fillet lines, under CUT_ROOM ring widths each side) had no ring - the washer step refused
#: it ("too close to an edge") - and the quad mesher paved round it with triangles. Now the strip is laid out before
#: any mesh: a square box round the hole, two straight lines across the strip from edge to edge, meshed as one row of
#: quads from the hole to the box (q rows across the strip - its width over the size - along each line, p along each
#: edge, the hole 2p + 2q round, its nodes set straight in from the box's); each piece of the strip beside a box (four
#: sides, a box's line at one end, the far end another box's line or a free edge) is mapped as q rows of quads along
#: the strip, its count along by the size. Every count is held, so the fillets beside the strip meet it node to node;
#: a count is odd only where every face beside the strip's edges is kept out of the quad mesher too. Only this kind of
#: cut ring is made while CUT_RINGS is off.
STRIP_HOLES = True
#: ... its box meshed with a kite at each corner (the corner and its two neighbours on the box joined to one hole node:
#: no 45-degree halves, which Nastran's taper cut into triangles); then at least KITE_LEAST rows across (never under
#: KITE_FLOOR of the shortest edge), the hole 2p + 2q - 8 round. Off: one row straight in from every box node
STRIP_KITES = True
KITE_LEAST = 4
KITE_FLOOR = 1.0


def _round_rim(gmsh, t: int, cl: list[int]):
    """A round hole of face t (its loop's curves): (centre on the face, radius, e1, e2, normal) or None."""
    X = np.vstack([_samples(gmsh, c, 33) for c in cl])
    centre = X.mean(axis=0)
    for _it in range(2):
        on, uv = gmsh.model.getClosestPoint(2, int(t), centre.tolist())
        o = np.asarray(on, dtype=float)
        nrm = np.asarray(gmsh.model.getNormal(int(t), list(uv)), dtype=float)[:3]
        nrm = nrm / max(float(np.linalg.norm(nrm)), 1e-300)
        a = np.eye(3)[int(np.argmin(np.abs(nrm)))]
        e1 = np.cross(nrm, a)
        e1 = e1 / max(float(np.linalg.norm(e1)), 1e-300)
        e2 = np.cross(nrm, e1)
        Y = np.column_stack([(X - o) @ e1, (X - o) @ e2])
        A = np.column_stack([2 * Y, np.ones(len(Y))])
        sol, *_r = np.linalg.lstsq(A, (Y ** 2).sum(axis=1), rcond=None)
        r = math.sqrt(max(float(sol[2] + sol[0] ** 2 + sol[1] ** 2), 0.0))
        if r <= 0:
            return None
        centre = o + sol[0] * e1 + sol[1] * e2
    dev = float(np.abs(np.linalg.norm(Y - sol[:2], axis=1) - r).max())
    ang = np.sort(np.arctan2(Y[:, 1] - sol[1], Y[:, 0] - sol[0]))
    if dev > CUT_ROUND * r or float(np.diff(np.concatenate([ang, ang[:1] + 2 * math.pi])).max()) > 0.5 * math.pi:
        return None
    on, uv = gmsh.model.getClosestPoint(2, int(t), centre.tolist())
    return np.asarray(on, dtype=float), r, e1, e2, nrm


def _circle_crossing(rows: list, R: float, sg: float, side: float):
    """Where the boundary (rows as _crossing's) crosses the circle of radius R round the hole on the side s * sg > 0,
    q * side > 0, nearest the hole's own line (smallest |q|): (curve, inner, 3D point, q, s) or None."""
    best = None
    for c, inner, P, s, q in rows:
        d = np.hypot(s, q) - R
        for i in np.nonzero(d[:-1] * d[1:] <= 0)[0]:
            den = d[i] - d[i + 1]
            f = 0.5 if abs(den) < 1e-300 else float(d[i] / den)
            qq = float(q[i] + f * (q[i + 1] - q[i]))
            ss = float(s[i] + f * (s[i + 1] - s[i]))
            if qq * side <= 0 or ss * sg <= 0:
                continue
            if best is None or abs(qq) < abs(best[3]):
                best = (c, inner, P[i] + f * (P[i + 1] - P[i]), qq, ss)
    return best


def _crossing(rows: list, s_at: float, side: float):
    """Where the boundary (rows: (curve, inner, 3D samples, s, q) in order along each curve) crosses the line s =
    s_at on the side q * side > 0, nearest the hole: (curve, inner, 3D point, q) or None."""
    best = None
    for c, inner, P, s, q in rows:
        d = s - s_at
        for i in np.nonzero(d[:-1] * d[1:] <= 0)[0]:
            den = d[i] - d[i + 1]
            f = 0.5 if abs(den) < 1e-300 else float(d[i] / den)
            qq = float(q[i] + f * (q[i + 1] - q[i]))
            if qq * side <= 0:
                continue
            if best is None or abs(qq) < abs(best[3]):
                best = (c, inner, P[i] + f * (P[i + 1] - P[i]), qq)
    return best


def imprint_cut_rings(gmsh, tag_of: dict[int, int], size_of: dict[int, float], *, low: float | None,
                      high: float | None, skip: set[int] | frozenset = frozenset(),
                      ringed: set[int] | frozenset = frozenset()) -> tuple[list[dict], dict[str, int]]:
    """SHMESH-162: every round hole too close to an edge of its face for a whole ring gets a ring cut by that edge
    (module notes). `ringed`: hole curves that have a ring already. Returns ([{"annulus", "hole", "ring", "edge",
    "counts": {curve: segments}, "kind"}], {why a hole has none: count}). Never raises."""
    made: list[dict] = []
    why: dict[str, int] = {}

    def no(w: str) -> None:
        why[w] = why.get(w, 0) + 1

    done_c: set[int] = {int(c) for c in ringed}
    tried: set[tuple] = set()
    # (sizes by the face's row: a face cut takes new tags, its pieces keep its size)
    size_k = {tag_of[t]: float(h) for t, h in size_of.items() if t in tag_of}
    for _pass in range(64):
        n_before = len(made) + sum(why.values())
        size_now = {t: size_k.get(k, 0.0) for t, k in tag_of.items()}
        try:
            _cut_pass(gmsh, tag_of, size_now, low, high, skip, made, no, done_c, tried)
        except Exception as exc:  # noqa: BLE001 - a cut ring never costs the mesh
            no(f"its ring failed ({type(exc).__name__}: {str(exc)[:80]})")
        if len(made) + sum(why.values()) == n_before:
            break
    if STRIP_HOLES:
        try:
            _strip_pieces(gmsh, made, tag_of, size_k, no)
        except Exception as exc:  # noqa: BLE001 - the pieces meshed after the quad mesher as before
            no(f"its strip pieces failed ({type(exc).__name__}: {str(exc)[:80]})")
    return made, why


def _cut_pass(gmsh, tag_of, size_of, low, high, skip, made, no, done_c, tried) -> None:
    """One pass: at most one cut ring drawn (the faces it cuts change their tags), the holes seen told."""
    from meshpipeline.engines.gmsh import shell_structured as ST_

    occ = gmsh.model.occ
    for t, _k in sorted(tag_of.items()):
        if t in skip:
            continue
        _l, loops = ST_._curve_loops(gmsh, t)
        loops = [[abs(int(c)) for c in cl] for cl in loops if len(cl)]
        if len(loops) < 2:
            continue
        length = [sum(float(occ.getMass(1, c)) for c in cl) for cl in loops]
        outer = int(np.argmax(length))
        h = float(size_of.get(t, 0.0))
        if h <= 0:
            continue
        for j, cl in enumerate(loops):
            if j == outer or set(cl) & done_c:
                continue
            key = tuple(sorted(cl))
            if key in tried:
                continue
            tried.add(key)
            try:
                if any(len(gmsh.model.getAdjacencies(1, c)[0]) != 1 for c in cl):
                    no("shared with another face")
                    continue
                rim = _round_rim(gmsh, t, cl)
                if rim is None:
                    continue                    # (not round: SHMESH-145's loop rings)
                got = _cut_one(gmsh, t, cl, rim, loops, j, outer, h, low, high, tag_of, done_c, no, skip)
                if got is not None:
                    made.append(got)
                    done_c.update(got["hole"])
                    done_c.update(got["ring"])
                    return                      # (the faces' tags changed: the next pass reads them again)
            except Exception as exc:  # noqa: BLE001 - a cut ring never costs the mesh
                no(f"its ring failed ({type(exc).__name__}: {str(exc)[:80]})")
                return


def _cut_one(gmsh, t, cl, rim, loops, j, outer, h, low, high, tag_of, done_c, no, skip=frozenset()) -> dict | None:
    """The cut ring round one hole (loop j of face t): drawn and returned, or None (why told)."""
    from meshpipeline.engines.gmsh import shell_structured as ST_

    occ = gmsh.model.occ
    c0, r, e1, e2, _n = rim
    w = min(h, max(float(low or 0.0), r))
    if high is not None:
        w = min(w, float(high))
    step = max(min(0.1 * w, 0.25 * r), 1e-9)
    rows0 = []
    for i, cl2 in enumerate(loops):
        if i == j:
            continue
        for c in cl2:
            L = float(occ.getMass(1, c))
            P = _samples(gmsh, c, int(min(max(L / step, 8), 600)))
            rows0.append((c, i != outer, P))
    allP = np.vstack([P for _c, _i, P in rows0])
    gap = np.linalg.norm(allP - c0, axis=1) - r
    k0 = int(np.argmin(gap))
    g1 = float(gap[k0])
    if g1 >= CUT_ROOM * w:
        return None                              # (room for a whole ring: the washer step's)
    if g1 < CUT_LEAST * w:
        no("the hole all but cuts into an edge")
        return None
    owner = [(c, inner) for c, inner, P in rows0 for _ in range(len(P))][k0]
    if owner[1]:
        no("another hole beside it")
        return None
    if owner[0] in done_c:
        no("another ring beside it")
        return None
    d2v = allP[k0] - c0
    u1 = np.array([float(d2v @ e1), float(d2v @ e2)])
    u1 = u1 / max(float(np.linalg.norm(u1)), 1e-300)
    Eq = u1[0] * e1 + u1[1] * e2                 # (toward the edge)
    Es = np.cross(_n, Eq)
    if STRIP_HOLES:
        # (SHMESH-179: square to the nearest edge's own line at its foot, not to the nearest sample of it - the lines
        # across a strip then run square across it)
        try:
            _on, par_ = gmsh.model.getClosestPoint(1, int(owner[0]), allP[k0].tolist())
            tg = np.asarray(gmsh.model.getDerivative(1, int(owner[0]), list(par_)), dtype=float)[:3]
            tg = tg - float(tg @ _n) * _n
            if float(np.linalg.norm(tg)) > 1e-12:
                Eq_t = np.cross(tg / float(np.linalg.norm(tg)), _n)
                Eq = Eq_t if float(Eq_t @ d2v) >= 0 else -Eq_t
                Es = np.cross(_n, Eq)
        except Exception:  # noqa: BLE001 - the frame from the nearest sample
            pass
    rows = [(c, inner, P, (P - c0) @ Es, (P - c0) @ Eq) for c, inner, P in rows0]
    d1 = r + g1
    # the other side: an edge across the hole within the same room makes the ring a box
    S = np.concatenate([x[3] for x in rows])
    Q = np.concatenate([x[4] for x in rows])
    inner_all = np.concatenate([[x[1]] * len(x[2]) for x in rows])
    opp = (Q < 0) & (np.abs(S) <= r + w)
    box = False
    d2 = math.inf
    if opp.any():
        k2 = int(np.argmin(np.where(opp, -Q, np.inf)))
        d2 = float(-Q[k2])
        if d2 - r < CUT_ROOM * w:
            if inner_all[k2]:
                no("another hole beside it")
                return None
            if d2 - r < CUT_LEAST * w:
                no("the hole all but cuts into an edge")
                return None
            box = True
    # (SHMESH-179: a hole in a narrow strip - edges near on both sides - takes a square box of straight lines across,
    # the strip's pieces beside it mapped as rows; with CUT_RINGS off that is the only cut ring made)
    straight = bool(box and STRIP_HOLES)
    if not CUT_RINGS and not straight:
        return None
    circle = bool(CUT_CIRCLE and not straight)
    A = 0.5 * (d1 + d2) if box else r + w
    feet = {}
    R_c = max(r + w, CUT_CIRCLE_OVER * (max(d1, d2) if box else d1))
    for sg in (1.0, -1.0) if circle else ():
        for side, d_ in ((1.0, d1), (-1.0, d2)) if box else ((1.0, d1),):
            f_c = _circle_crossing(rows, R_c, sg, side)
            if f_c is None or f_c[1] or abs(f_c[3]) > d_ + CUT_FAR * w:
                no("the edge beside it turns away")
                return None
            feet[(sg, side)] = f_c
    for sg in (1.0, -1.0) if not circle else ():
        f_hi = _crossing(rows, sg * A, 1.0)
        if f_hi is None or f_hi[1] or f_hi[3] > d1 + CUT_FAR * w:
            no("the edge beside it turns away")
            return None
        feet[(sg, 1.0)] = f_hi
        if box:
            f_lo = _crossing(rows, sg * A, -1.0)
            if f_lo is None or f_lo[1] or -f_lo[3] > d2 + CUT_FAR * w:
                no("the edge beside it turns away")
                return None
            feet[(sg, -1.0)] = f_lo

    def on_face(st: np.ndarray) -> np.ndarray:
        X = c0 + st[:, :1] * Es + st[:, 1:2] * Eq
        on, _uv = gmsh.model.getClosestPoint(2, int(t), X.ravel().tolist())
        return np.asarray(on, dtype=float).reshape(-1, 3)

    def foot3(f) -> np.ndarray:
        on, _p = gmsh.model.getClosestPoint(1, int(f[0]), [float(x) for x in f[2]])
        return np.asarray(on, dtype=float)

    m_leg = max(4, int(math.ceil(d1 / (0.5 * w))))

    def arc_(f_a, f_b, through: float) -> np.ndarray:
        """The circle's inner points from foot f_a to foot f_b the way that passes angle `through`."""
        pa, pb = math.atan2(f_a[3], f_a[4]), math.atan2(f_b[3], f_b[4])
        while pb < pa:
            pb += 2.0 * math.pi
        if not (pa <= through <= pb or pa <= through + 2.0 * math.pi <= pb):
            pb -= 2.0 * math.pi
        m = max(5, int(math.ceil(abs(pb - pa) * R_c / (0.5 * w))))
        ph = np.linspace(pa, pb, m)[1:-1]
        return np.column_stack([R_c * np.cos(ph), R_c * np.sin(ph)])

    if circle and box:
        lines2 = [[arc_(feet[(1.0, -1.0)], feet[(1.0, 1.0)], 0.0)],
                  [arc_(feet[(-1.0, -1.0)], feet[(-1.0, 1.0)], math.pi)]]
        ends = [[feet[(1.0, -1.0)], feet[(1.0, 1.0)]], [feet[(-1.0, -1.0)], feet[(-1.0, 1.0)]]]
    elif circle:
        lines2 = [[arc_(feet[(1.0, 1.0)], feet[(-1.0, 1.0)], -0.5 * math.pi)]]
        ends = [[feet[(1.0, 1.0)], feet[(-1.0, 1.0)]]]
    elif box:
        lines2 = []
        for sg in (1.0, -1.0):
            qa, qb = feet[(sg, -1.0)][3], feet[(sg, 1.0)][3]
            qs = np.linspace(qa, qb, max(5, int(math.ceil((qb - qa) / (0.5 * w)))))[1:-1]
            lines2.append([np.column_stack([np.full(len(qs), sg * A), qs])])
        ends = [[feet[(1.0, -1.0)], feet[(1.0, 1.0)]], [feet[(-1.0, -1.0)], feet[(-1.0, 1.0)]]]
    else:
        qa = feet[(1.0, 1.0)][3]
        qb = feet[(-1.0, 1.0)][3]
        leg1 = np.column_stack([np.full(m_leg, A), np.linspace(qa, 0.0, m_leg + 1)[1:]])
        ph = np.linspace(0.0, -math.pi, max(9, int(math.ceil(math.pi * A / (0.5 * w)))))
        arc = np.column_stack([A * np.cos(ph), A * np.sin(ph)])
        leg2 = np.column_stack([np.full(m_leg, -A), np.linspace(0.0, qb, m_leg + 1)[:-1]])
        lines2 = [[leg1, arc, leg2]]
        ends = [[feet[(1.0, 1.0)], feet[(-1.0, 1.0)]]]
    # clear of every other edge (the edges its lines end on, near their ends, aside)
    inner2 = np.vstack([seg for ln in lines2 for seg in ln])
    keep = ~np.zeros(len(S), dtype=bool)
    for ln_ends in ends:
        for f in ln_ends:
            keep &= np.hypot(S - float((f[2] - c0) @ Es), Q - float((f[2] - c0) @ Eq)) > w
    if keep.any():
        dmin = float(np.min(np.hypot(S[keep][:, None] - inner2[None, :, 0], Q[keep][:, None] - inner2[None, :, 1])))
        if dmin < CUT_CLEAR * w:
            no("another edge near its ring")
            return None
    # the faces it cuts: its own and the ones beside the edges its lines end on
    nbrs = sorted({int(s) for ln_ends in ends for f in ln_ends for s in gmsh.model.getAdjacencies(1, int(f[0]))[0]
                   if int(s) != int(t)})
    if any(s not in tag_of for s in nbrs):
        no("the face beside it is not meshed with it")
        return None
    if set(nbrs) & set(skip):
        no("the face beside it is a ring of its own")
        return None
    pts3 = []
    for ln, ln_ends in zip(lines2, ends, strict=True):
        segs = [on_face(seg) for seg in ln]
        pts3.append((foot3(ln_ends[0]), segs, foot3(ln_ends[1])))
    fuzzy = [0.0]

    def tools() -> list[tuple[int, int]]:
        out = []
        for a3, segs, b3 in pts3:
            if box or circle:
                ids = [occ.addPoint(*a3.tolist())] + [occ.addPoint(*p.tolist()) for p in segs[0]] + \
                      [occ.addPoint(*b3.tolist())]
                out.append(occ.addSpline(ids))
            else:
                l1, ar, l2 = segs
                p_a = occ.addPoint(*a3.tolist())
                ids1 = [p_a] + [occ.addPoint(*p.tolist()) for p in l1]
                ids2 = [ids1[-1]] + [occ.addPoint(*p.tolist()) for p in ar[1:]]
                ids3 = [ids2[-1]] + [occ.addPoint(*p.tolist()) for p in l2[1:]] + [occ.addPoint(*b3.tolist())]
                out += [occ.addSpline(ids1), occ.addSpline(ids2), occ.addSpline(ids3)]
        occ.synchronize()
        for c in out:
            lo, hi = gmsh.model.getParametrizationBounds(1, c)
            X = np.asarray(gmsh.model.getValue(1, c, list(np.linspace(lo[0], hi[0], 33))), dtype=float).reshape(-1, 3)
            on, _uv = gmsh.model.getClosestPoint(2, int(t), X.ravel().tolist())
            g = float(np.linalg.norm(X - np.asarray(on, dtype=float).reshape(-1, 3), axis=1).max())
            fuzzy[0] = max(fuzzy[0], 2.0 * g, 1e-7 * r)
        return [(1, c) for c in out]

    def fragment(objs, tl):
        was = gmsh.option.getNumber("Geometry.ToleranceBoolean")
        gmsh.option.setNumber("Geometry.ToleranceBoolean", float(fuzzy[0]))
        try:
            return occ.fragment(objs, tl)
        finally:
            gmsh.option.setNumber("Geometry.ToleranceBoolean", was)

    def annulus_of(cells: list[int]) -> int | None:
        for x in cells:
            for _d, c in gmsh.model.getBoundary([(2, x)], oriented=False):
                m_ = _samples(gmsh, abs(int(c)), 2)[1]
                if abs(float(np.linalg.norm(m_ - c0)) - r) < 0.1 * r:
                    return x
        return None

    want = 3 if box else 2
    copy = occ.copy([(2, t)])
    fuzzy[0] = 0.0
    tl = tools()
    _o, cmap = fragment(copy, tl)
    occ.synchronize()
    cells = [x for d, x in cmap[0] if d == 2]
    ann = annulus_of(cells)
    ok = len(cells) == want and ann is not None and len([q for q in ST_._curve_loops(gmsh, ann)[1] if len(q)]) == 2
    occ.remove([(2, x) for x in cells], recursive=True)
    occ.synchronize()
    ST_._remove_loose(gmsh, {c for got in cmap[1:] for d, c in got if d == 1})
    if not ok:
        no("its ring would not cut its face cleanly")
        return None
    # (SHMESH-179: an odd count along the strip only where every face beside its edges will be kept out of the quad
    # mesher with it - a narrow curved four-sided face, a fillet's rows; the quad mesher makes every count it meshes
    # even)
    odd_ok = bool(straight and nbrs and all(_will_map(gmsh, s, h) for s in nbrs))
    # (SHMESH-181: the layout plan's rows across the strip, read while its face still has its tag)
    wish_s = SL.strip_rows(gmsh, t) if (straight and SL.active()) else None
    # the real cut: its face and the faces beside the edges it ends on together (a conformal cut)
    free_before = _free_length(gmsh)
    objs = [(2, int(t))] + [(2, s) for s in nbrs]
    fuzzy[0] = 0.0
    tl = tools()
    _o, omap = fragment(objs, tl)
    occ.synchronize()
    new_all: list[int] = []
    for (_d, s), got in zip(objs, omap[:len(objs)], strict=True):
        kk = tag_of.pop(s)
        for d, x in got:
            if d == 2:
                tag_of[x] = kk
                new_all.append(x)
    ST_._remove_loose(gmsh, {c for got in omap[len(objs):] for d, c in got if d == 1})
    mine = [x for d, x in omap[0] if d == 2]
    ann = annulus_of(mine)
    ring = sorted({c for got in omap[len(objs):] for d, c in got if d == 1}
                  & {c for _d, c in gmsh.model.getEntities(1)})
    free_after = _free_length(gmsh)
    if ann is None:
        no("its ring did not close round it")
        return None
    bnd = sorted({abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, ann)], oriented=False)})
    hole = [c for c in bnd if abs(float(np.linalg.norm(_samples(gmsh, c, 2)[1] - c0)) - r) < 0.1 * r]
    out_l = [c for c in bnd if c not in hole]
    edge = [c for c in out_l if c not in ring]
    if straight:
        got_s = _strip_box_counts(gmsh, c0, Es, Eq, hole, [c for c in out_l if c in ring], edge, d1 + d2, h, low,
                                  high, odd_ok, rows_wish=wish_s[1] if wish_s else None)
        if got_s is None and wish_s:
            SL.note("strips", wish_s[0], "rows", "not possible", "its hole's box could not take that many rows: "
                    "the mesher's own rows kept")
            got_s = _strip_box_counts(gmsh, c0, Es, Eq, hole, [c for c in out_l if c in ring], edge, d1 + d2, h,
                                      low, high, odd_ok)
        if got_s is None:
            no("its hole could not take its box's count")
            return None
        counts, q_, p_, kite_ = got_s
        return {"annulus": int(ann), "hole": hole, "ring": [c for c in out_l if c in ring], "edge": edge,
                "counts": counts, "kind": "strip box", "width": float(w), "r": float(r), "h": float(h),
                "q": int(q_), "p": int(p_), "odd": odd_ok, "strip_w": float(d1 + d2), "kite": bool(kite_),
                "turn": 2.0 * math.pi, "free_change": float(free_after - free_before), "pieces": {}}
    # counts: each outer piece by the angle it covers round the hole, the hole the same in all
    span = {}
    for c in out_l:
        X = _samples(gmsh, c, 16)
        a_ = np.unwrap(np.arctan2((X - c0) @ Eq, (X - c0) @ Es))
        span[c] = abs(float(a_[-1] - a_[0]))
    tot = sum(span.values())
    per = sum(float(occ.getMass(1, c)) for c in out_l)
    n0 = max(per / h, 8.0)
    # (each 2 more than a multiple of 4: the quad mesher halves a held count, and where a curve is a side of a
    # four-curve face it rounds the half up to an odd number of segments along the run of such faces - 4 came out 6)
    counts = {c: max(2, 4 * int(round((n0 * span[c] / max(tot, 1e-300) - 2.0) / 4.0)) + 2) for c in out_l}
    n = sum(counts.values())
    counts.update(dict(zip(hole, _spread(n, [float(occ.getMass(1, c)) for c in hole], even=True), strict=True)))
    if sum(counts[c] for c in hole) != n:
        no("its hole could not take its ring's count")
        return None
    return {"annulus": int(ann), "hole": hole, "ring": ring, "edge": edge, "counts": counts,
            "kind": "box" if box else "one side", "width": float(w), "r": float(r), "h": float(h),
            "turn": float(tot), "free_change": float(free_after - free_before)}


def _will_map(gmsh, s: int, h: float) -> bool:
    """A face the feature plan maps as rows (kept out of the quad mesher): curved, narrower than NARROW sizes,
    four-sided."""
    try:
        if gmsh.model.getType(2, int(s)) == "Plane":
            return False
        per = sum(float(gmsh.model.occ.getMass(1, abs(int(c))))
                  for _d, c in gmsh.model.getBoundary([(2, int(s))], oriented=False))
        if per <= 0 or 2.0 * float(gmsh.model.occ.getMass(2, int(s))) / per >= NARROW * h:
            return False
        return _sides(gmsh, int(s)) is not None
    except Exception:  # noqa: BLE001
        return False


def _by_side(gmsh, curves: list[int], c0: np.ndarray, axis: np.ndarray) -> list[list[int]]:
    """The curves in two groups by the side of the hole (along `axis`) their middles lie on."""
    lo, hi = [], []
    for c in curves:
        (lo if float((_samples(gmsh, c, 3)[1] - c0) @ axis) < 0 else hi).append(int(c))
    return [g for g in (lo, hi) if g]


def _strip_box_counts(gmsh, c0, Es, Eq, hole, lines, edge, W, h, low, high, odd_ok, rows_wish=None):
    """SHMESH-179: a hole's box in a strip `W` wide: q rows across (each line across the strip), p along (each piece
    of the strip's edges in the box), the hole 2p + 2q round. ({curve: count}, q, p) or None. `rows_wish` (SHMESH-181):
    the layout plan's rows across the strip (no kite step-up to KITE_LEAST under it)."""
    occ = gmsh.model.occ
    q = max(1, int(round(W / h)))
    while q > 1 and low is not None and W / q < float(low) * (1 - 1e-9):
        q -= 1
    while high is not None and W / q > float(high):
        q += 1
    if rows_wish is not None:
        q = max(1, int(rows_wish))
    kite = False
    if STRIP_KITES and q < KITE_LEAST and rows_wish is None and W / KITE_LEAST >= KITE_FLOOR * float(low or 0.0):
        q = KITE_LEAST                   # (kite corners want 4 across: a hole of 8 round)
    p = q if (odd_ok or q % 2 == 0) else q + 1
    if STRIP_KITES and q >= KITE_LEAST and 2 * (p + q) - 8 >= 8:
        kite = True
    g_l = _by_side(gmsh, lines, c0, Es)
    g_e = _by_side(gmsh, edge, c0, Eq)
    if len(g_l) != 2 or len(g_e) != 2:
        return None
    counts: dict[int, int] = {}
    for grp, k in ((g_l[0], q), (g_l[1], q), (g_e[0], p), (g_e[1], p)):
        ks = _spread(k, [float(occ.getMass(1, c)) for c in grp], even=False)
        if sum(ks) != k:
            return None
        counts.update(dict(zip(grp, ks, strict=True)))
    n = 2 * (p + q) - (8 if kite else 0)
    ks = _spread(n, [float(occ.getMass(1, c)) for c in hole], even=False)
    if sum(ks) != n:
        return None
    counts.update(dict(zip(hole, ks, strict=True)))
    return counts, q, p, kite


def _strip_pieces(gmsh, made: list[dict], tag_of: dict[int, int], size_k: dict[int, float], no) -> None:
    """SHMESH-179: the pieces of a strip beside its holes' boxes - four-sided, a box's line across at one end - are
    laid out as mapped rows: q rows across (the box's), n along by the size, every count held so the faces beside
    them meet them node to node. Written into the first box's record ("pieces": {face: (sides, rows)}, "counts")."""
    occ = gmsh.model.occ
    boxes = [x for x in made if x.get("kind") == "strip box"]
    if not boxes:
        return
    have = {int(c) for _d, c in gmsh.model.getEntities(1)}
    line_q: dict[int, int] = {}
    owner_of: dict[int, dict] = {}
    for x in boxes:
        for c in x["ring"]:
            if int(c) in have:
                line_q[int(c)] = int(x["q"])
                owner_of[int(c)] = x
    anns = {int(x["annulus"]) for x in made}
    pieces = sorted({int(f) for c in line_q for f in gmsh.model.getAdjacencies(1, c)[0]} - anns)
    taken = {int(c) for x in made for c in x["counts"]}
    plan_: dict[int, tuple] = {}
    for tp in pieces:
        if tp not in tag_of:
            no("a strip piece beside its box is not meshed with it")
            continue
        sides = _sides(gmsh, tp)
        if sides is None:
            no("a strip piece beside its box is not four-sided")
            continue
        ends = [i for i, s in enumerate(sides) if set(s) & set(line_q)]
        i = ends[0] if ends else -1
        if not ends or set(ends) - {i, (i + 2) % 4} or not set(sides[i]) <= set(line_q):
            no("a strip piece beside its box is not four-sided")
            continue
        j = (i + 2) % 4
        e1, e2, a, b = sides[i], sides[j], sides[(i + 1) % 4], sides[(i + 3) % 4]
        q = {line_q[c] for c in e1}
        x0 = owner_of[e1[0]]
        if len(q) != 1:
            no("a strip piece's ends want two counts across")
            continue
        q = q.pop()
        odd_ok = all(owner_of[c]["odd"] for c in e1)
        if set(e2) <= set(line_q):
            if {line_q[c] for c in e2} != {q}:
                no("a strip piece's ends want two counts across")
                continue
            odd_ok = odd_ok and all(owner_of[c]["odd"] for c in e2)
        elif set(e2) & taken or any({int(f) for f in gmsh.model.getAdjacencies(1, c)[0]} != {tp} for c in e2):
            # (its far end shared: another face would hold it at its own count)
            no("a strip piece's far end is shared")
            continue
        la, lb = _length(gmsh, a), _length(gmsh, b)
        if max(la, lb) > ALIKE * max(min(la, lb), 1e-300) or set(a + b) & taken:
            no("a strip piece's long sides are unlike")
            continue
        h_p = float(size_k.get(tag_of[tp], 0.0)) or float(x0["h"])
        n = max(1, int(round(0.5 * (la + lb) / h_p)))
        if not odd_ok:
            n = max(2, n + n % 2)
        plan_[tp] = ([list(a), list(e1), list(b), list(e2)], q, n, odd_ok, x0)
    # (the counts along are the strip's edges' - the feature plan's for the fillets beside it, strip_piece_counts -
    # so they are not held here: only its far end, a free edge)
    for tp, (sides, q, n, _odd, x0) in plan_.items():
        e2 = sides[3]
        if not set(e2) <= set(line_q):
            ks = _spread(q, [float(occ.getMass(1, c)) for c in e2], even=False)
            x0["counts"].update(dict(zip(e2, ks, strict=True)))
        x0["pieces"][int(tp)] = (sides, int(q), int(n))


def strip_piece_counts(gmsh, P, pieces: dict[int, tuple]) -> tuple[dict[int, int], set[int]]:
    """SHMESH-179: the counts along a strip's pieces (`pieces`: {face: (sides, rows, n)}) from the feature plan `P`:
    both edges of the strip are long sides of mapped fillets, whose counts the plan set (the boxes' pieces held, the
    rest spread by length); each piece takes the count of its side on the fillet of the lower tag, and its other side
    the same, so its rows run straight - the other fillet's side keeps its total. ({curve: count}, the pieces that
    cannot be mapped: an edge not a mapped fillet's, or the totals would change)."""
    occ = gmsh.model.occ
    planned = {**{int(c): int(k) for c, k in P.exact.items()}, **{int(c): int(k) for c, k in P.hold.items()}}
    out: dict[int, int] = {}
    failed: set[int] = set()
    on_face: dict[int, list[tuple[int, list[int]]]] = {}
    for tp, (sides, _q, _n) in sorted(pieces.items()):
        a, _e1, b, _e2 = sides
        fa = {int(f) for c in a for f in gmsh.model.getAdjacencies(1, int(c))[0]} - {int(tp)}
        fb = {int(f) for c in b for f in gmsh.model.getAdjacencies(1, int(c))[0]} - {int(tp)}
        if (len(fa) != 1 or len(fb) != 1 or not (fa | fb) <= set(P.mapped)
                or not all(int(c) in planned for c in a + b)):
            failed.add(int(tp))
            continue
        fa_, fb_ = fa.pop(), fb.pop()
        ref, other, f_o = (a, b, fb_) if fa_ < fb_ else (b, a, fa_)
        n = sum(planned[int(c)] for c in ref)
        ks = _spread(n, [float(occ.getMass(1, c)) for c in other], even=False)
        if sum(ks) != n:
            failed.add(int(tp))
            continue
        out.update({int(c): planned[int(c)] for c in ref})
        out.update({int(c): int(k) for c, k in zip(other, ks, strict=True)})
        on_face.setdefault(f_o, []).append((int(tp), [int(c) for c in other]))
    for _f, got in on_face.items():
        if sum(planned[c] for _tp, cs in got for c in cs) != sum(out[c] for _tp, cs in got for c in cs):
            failed.update(tp for tp, _cs in got)
    for tp in failed:
        for c in pieces[tp][0][0] + pieces[tp][0][2]:
            out.pop(int(c), None)
    return out, failed


# ------------------------------------------------------------------ ligaments (drawn before the first mesh)

#: SHMESH-167: A LIGAMENT IS A STRIP. Where a straight side of a hole runs beside a straight edge of the same face (the
#: plate's edge, or a straight side of another hole) closer than LIG_W element sizes, over at least LIG_LEN sizes, the
#: stretch between them is cut out of the face as its own four-sided face (two short lines straight across, at the ends
#: of the stretch). The strip step then meshes it as rows of quads with one count on both long sides, node facing node.
#: Before, the stretch was part of the plate's face: the quad mesher paved it with its own counts on each side and a
#: 4.5 mm strip between a slot and the plate's edge came out one row of zig-zag triangles (a slotted plate: 6.9%
#: triangles, most of them in its ligaments). Only a cut that splits the face in exactly two, one of them the four-sided
#: strip, is made; anything else leaves the face as it was.
LIGAMENTS = True
LIG_W = 2.0
LIG_LEN = 2.0
LIG_PARALLEL_DEG = 3.0


def _line_ends(gmsh, c: int) -> tuple[np.ndarray, np.ndarray] | None:
    if gmsh.model.getType(1, int(c)) != "Line":
        return None
    P = _samples(gmsh, int(c), 2)
    return P[0], P[-1]


def ligament_cut(a0: np.ndarray, a1: np.ndarray, b0: np.ndarray, b1: np.ndarray, h: float
                 ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """SHMESH-167: the strip between line a (a hole's side) and line b (an edge beside it): its four corners (a at
    the start, b at the start, b at the end, a at the end of the shared stretch), or None when the lines are not
    parallel, too far apart (LIG_W h) or share too short a stretch (LIG_LEN h)."""
    u = b1 - b0
    Lb = float(np.linalg.norm(u))
    va = a1 - a0
    La = float(np.linalg.norm(va))
    if Lb < 1e-12 or La < 1e-12:
        return None
    u = u / Lb
    if abs(float(va @ u)) / La < math.cos(math.radians(LIG_PARALLEL_DEG)):
        return None
    sa = sorted([float((a0 - b0) @ u), float((a1 - b0) @ u)])
    s0, s1 = max(sa[0], 0.0), min(sa[1], Lb)
    if s1 - s0 < LIG_LEN * h:
        return None
    foot = b0 + float((a0 - b0) @ u) * u
    w = float(np.linalg.norm(a0 - foot))
    if w < 1e-9 or w >= LIG_W * h:
        return None
    off = a0 - foot                                     # (from line b to line a)

    def on_a(s: float) -> np.ndarray:
        return b0 + s * u + off

    def on_b(s: float) -> np.ndarray:
        return b0 + s * u

    return on_a(s0), on_b(s0), on_b(s1), on_a(s1)


def imprint_ligaments(gmsh, tag_of: dict[int, int], size_of: dict[int, float],
                      skip: set[int] | frozenset = frozenset(), fans_out: list | None = None
                      ) -> tuple[list[int], dict[str, int]]:
    """SHMESH-167: every ligament of a flat face cut out as its own four-sided face (LIGAMENTS); `tag_of` follows.
    Returns (the ligament faces, {why a candidate was left: count}). Never raises. `fans_out` (SHMESH-173): gets
    {"mid": a fanned end's cut middle point, "rows": the rows across it} per fanned end (its curve is found again by
    place: tags change with later cuts)."""
    made: list[int] = []
    why: dict[str, int] = {}
    tried: set[tuple] = set()
    fans_out = fans_out if fans_out is not None else []
    for _pass in range(64):
        n0 = len(made) + sum(why.values())
        try:
            _ligament_pass(gmsh, tag_of, size_of, skip, made, why, tried, fans_out)
        except Exception as exc:  # noqa: BLE001 - a ligament never costs the mesh
            why[f"failed ({type(exc).__name__})"] = why.get(f"failed ({type(exc).__name__})", 0) + 1
            break
        if len(made) + sum(why.values()) == n0:
            break
    return made, why


def _ligament_pass(gmsh, tag_of, size_of, skip, made, why, tried, fans_out) -> None:
    from meshpipeline.engines.gmsh import shell_structured as ST_

    occ = gmsh.model.occ

    def no(w: str) -> None:
        why[w] = why.get(w, 0) + 1

    for t, _k in sorted(tag_of.items()):
        if t in skip or t in made or not ST_._flat(gmsh, t):
            continue
        _l, loops = ST_._curve_loops(gmsh, t)
        loops = [[abs(int(c)) for c in cl] for cl in loops if len(cl)]
        if len(loops) < 2:
            continue
        length = [sum(float(occ.getMass(1, c)) for c in cl) for cl in loops]
        outer = int(np.argmax(length))
        h = float(size_of.get(t, 0.0))
        if h <= 0:
            continue
        ends = {c: _line_ends(gmsh, c) for cl in loops for c in cl}
        best = None
        for j, cl in enumerate(loops):
            if j == outer:
                continue
            for ca in cl:
                if ends[ca] is None:
                    continue
                for jj, cl2 in enumerate(loops):
                    if jj == j:
                        continue
                    for cb in cl2:
                        if ends[cb] is None:
                            continue
                        got = ligament_cut(*ends[ca], *ends[cb], h)
                        if got is None:
                            continue
                        # (tried by place - curve tags change with every cut)
                        key = tuple(np.round(np.concatenate(got) / max(h, 1e-12), 3).tolist())
                        if key in tried:
                            continue
                        w = float(np.linalg.norm(got[0] - got[1]))
                        if best is None or w < best[0]:
                            best = (w, key, got, ca, cl, cb, cl2)
        if best is None:
            continue
        _w, key, (p0, q0, q1, p1), ca, cl, cb, cl2 = best
        tried.add(key)
        # SHMESH-173: at each end where the hole's side runs on into a round end, the strip runs on round it (a fan)
        fans = [None, None]
        if LIG_FANS and ("straight", *key) not in tried:
            u_ = (q1 - q0) / max(float(np.linalg.norm(q1 - q0)), 1e-300)
            for i_, (p_, q_, out_) in enumerate(((p0, q0, -u_), (p1, q1, u_))):
                try:
                    fans[i_] = _fan_end(gmsh, p_, q_, out_, ca, cl, cb, cl2, h)
                except Exception:  # noqa: BLE001 - no fan: the straight cut
                    fans[i_] = None

        def tools(p0=p0, q0=q0, q1=q1, p1=p1, fans=fans) -> list[tuple[int, int]]:
            out = []
            for (p_, q_), f_ in zip(((p0, q0), (p1, q1)), fans, strict=True):
                if f_ is None:
                    out.append((1, occ.addLine(occ.addPoint(*p_.tolist()), occ.addPoint(*q_.tolist()))))
                else:
                    out.append((1, occ.addCircleArc(occ.addPoint(*f_["a"].tolist()), occ.addPoint(*f_["c"].tolist()),
                                                    occ.addPoint(*f_["b"].tolist()), center=True)))
            return out

        # a copy first: the two cuts must cut the face in exactly two, one of them four-sided
        copy = occ.copy([(2, t)])
        _o, cmap = occ.fragment(copy, tools())
        occ.synchronize()
        cells = [x for d, x in cmap[0] if d == 2]
        area = float(np.linalg.norm(p0 - q0)) * float(np.linalg.norm(q1 - q0)) + sum(
            float(f_["area"]) for f_ in fans if f_ is not None)
        # (four-sided, and the stretch's own area: material between the two lines, not a hole crossed)
        four = [x for x in cells if _four_sided(gmsh, x) and abs(float(occ.getMass(2, x)) - area) <= 0.05 * area]
        occ.remove([(2, x) for x in cells], recursive=True)
        occ.synchronize()
        ST_._remove_loose(gmsh, {c for got in cmap[1:] for d, c in got if d == 1})
        if len(cells) != 2 or len(four) != 1:
            if any(f_ is not None for f_ in fans):
                # (a fan that does not cut cleanly: the straight cut is tried on the next pass)
                no("its fan would not leave one four-sided strip")
                tried.discard(key)
                tried.add(("straight", *key))
                return
            no("its cut would not leave one four-sided strip")
            continue
        _o, omap = occ.fragment([(2, t)], tools())
        occ.synchronize()
        kk = tag_of.pop(t)
        new = [x for d, x in omap[0] if d == 2]
        for x in new:
            tag_of[x] = kk
            size_of[x] = h                       # (the pieces keep the face's size: the next pass reads it)
        strip = [x for x in new if _four_sided(gmsh, x)]
        if len(strip) == 1:
            made.append(int(strip[0]))
            if any(f_ is not None for f_ in fans):
                why["fanned ends"] = why.get("fanned ends", 0) + sum(1 for f_ in fans if f_ is not None)
                # (the rows across: as the straight cut would have had them - the strip's waist, not its fanned end)
                rows_ = _even(_w / max(h, 1e-12), 2)
                for f_ in fans:
                    if f_ is not None:
                        fans_out.append({"mid": _arc_mid(f_["c"], f_["a"], f_["b"]), "rows": int(rows_), "a": f_["a"],
                                         "b": f_["b"], "c": f_["c"], "b_hole": bool(f_["b_hole"]), "h": h})
        else:
            no("its strip did not come out four-sided")
        return                                   # (the face's tags changed: its other ligaments wait for the next pass)


#: SHMESH-173: A LIGAMENT STRIP RUNS ON ROUND THE ROUND ENDS IT MEETS. Where the hole's straight side runs on into a
#: round end (a slot's half circle), the strip's end is not drawn straight across at the tangent point: the strip runs
#: on round the end - and round the neighbour's end too, or on along the straight edge - until its end is about
#: LIG_FAN_CROSS sizes across, and that end is a circle arc square to both sides (to both round ends, or to the round
#: end and the edge). Each of the strip's rows then hugs its own hole round the start of the end, and the field meets
#: the strip's end with square corners. Why: drawn straight across at the tangent point, the end left the field a
#: narrow tongue between two round ends, and the quad mesher closed it with small triangles at both corners (slotted
#: plate: 6 triangles at 3 slot ends). A one-row band on round along the hole's side the field faces, from one fan to
#: the next, was tried and measured worse (the slotted plate 0.89% -> 1.31% triangles, 0 -> 12 in knots): not made
LIG_FANS = True
LIG_FAN_CROSS = 1.8
#: (the fan turns at most this many degrees round a round end, and leaves at least LIG_FAN_LEFT of it to the field;
#: 75 left the field a long thin wedge at each fan's tip: 7 triangles in knots against none at 45)
LIG_FAN_MAX_DEG = 45.0
LIG_FAN_LEFT_DEG = 20.0
#: (a strip between a hole and a straight edge - the plate's - fans too; off: only a strip between two holes' round
#: ends. On, a slotted plate's two edge slots and a flange's edge slot came out with more triangles round them)
LIG_FAN_EDGE = False


def fan_counts(gmsh, fans: list[dict]) -> dict[int, int]:
    """SHMESH-173: the fanned ends' cut curves found again by place ({curve: rows across}); a cut no longer a curve
    of the model is left out."""
    out: dict[int, int] = {}
    if not fans:
        return out
    cands = []
    for _d, c in gmsh.model.getEntities(1):
        if gmsh.model.getType(1, int(c)) == "Line":
            continue
        lo, hi = gmsh.model.getParametrizationBounds(1, int(c))
        m = np.asarray(gmsh.model.getValue(1, int(c), [0.5 * (float(lo[0]) + float(hi[0]))]), dtype=float)[:3]
        cands.append((int(c), m, float(gmsh.model.occ.getMass(1, int(c)))))
    for f in fans:
        best = min(cands, key=lambda x: float(np.linalg.norm(x[1] - f["mid"])), default=None)
        if best is not None and float(np.linalg.norm(best[1] - f["mid"])) <= 1e-4 * max(best[2], 1e-9):
            out[best[0]] = int(f["rows"])
    return out


def _four_sided(gmsh, x: int) -> bool:
    """A face of four sides: four curves, or (a fanned strip) four clear corners (SHMESH-141's reading)."""
    cs = {abs(int(c)) for _d, c in gmsh.model.getBoundary([(2, int(x))], oriented=False)}
    if len(cs) == 4:
        return True
    from meshpipeline.engines.gmsh import shell_quadqs as SQQ_
    try:
        return SQQ_._strip_sides(gmsh, int(x)) is not None
    except Exception:  # noqa: BLE001
        return False


def _curve_at(gmsh, cs: list[int], p: np.ndarray, skip: int, tol: float) -> int | None:
    """The curve of `cs` (not `skip`) with an end at `p`."""
    for c in cs:
        if int(c) == int(skip):
            continue
        E = _samples(gmsh, int(c), 2)
        if min(float(np.linalg.norm(E[0] - p)), float(np.linalg.norm(E[-1] - p))) <= tol:
            return int(c)
    return None


def _round_end(gmsh, c: int, p: np.ndarray, out: np.ndarray, tol: float):
    """The curve `c` as a circle arc leaving `p` along `out` (tangent): (centre, radius, the angle it spans) or None."""
    if gmsh.model.getType(1, int(c)) == "Line":
        return None
    P = _samples(gmsh, int(c), 17)
    if float(np.linalg.norm(P[-1] - p)) < float(np.linalg.norm(P[0] - p)):
        P = P[::-1]
    if float(np.linalg.norm(P[0] - p)) > tol:
        return None
    try:
        cen, r = _arc_centre(P)
    except ValueError:
        return None
    if r <= 0 or float(np.abs(np.linalg.norm(P - cen, axis=1) - r).max()) > 0.01 * r:
        return None
    rad = (p - cen) / r
    if abs(float(rad @ out)) > 0.02 or float((P[1] - P[0]) @ out) <= 0:
        return None                      # (not tangent to the side, or turning back)
    ends = (P[-1] - cen) / r
    span = math.degrees(math.atan2(float(np.linalg.norm(np.cross(rad, ends))), float(rad @ ends)))
    mid = (P[len(P) // 2] - cen) / r
    if float(mid @ out) < 0:
        span = 360.0 - span              # (over a half circle)
    return cen, r, span


def _fan_end(gmsh, p: np.ndarray, q: np.ndarray, out: np.ndarray, ca: int, cl: list[int], cb: int, cl2: list[int],
             h: float) -> dict | None:
    """SHMESH-173 (module notes): the fan at one end of a ligament - hole side at `p`, the other side at `q`, `out`
    the way out of the strip - or None (the end stays a straight cut). {"a", "b": the cut's ends, "c": its circle's
    centre, "area": the fan's own area}."""
    w = float(np.linalg.norm(p - q))
    tol = 1e-6 * max(1.0, float(np.abs(p).max()), w)
    c_a = _curve_at(gmsh, cl, p, ca, tol)
    if c_a is None:
        return None                      # (the side runs on straight past the stretch: no round end here)
    ra = _round_end(gmsh, c_a, p, out, tol)
    if ra is None:
        return None
    A, r_a, span_a = ra
    e1 = (p - A) / r_a                   # (from the round end's centre towards the strip)
    nrm = np.cross(e1, out)
    # the other side: a round end too (two holes' ends), or a straight edge running on
    side_b = None
    Eb = _line_ends(gmsh, cb)
    if Eb is not None and min(float(np.linalg.norm(Eb[0] - q)), float(np.linalg.norm(Eb[1] - q))) > tol:
        ub = (Eb[1] - Eb[0]) / max(float(np.linalg.norm(Eb[1] - Eb[0])), 1e-300)
        far = Eb[1] if float((Eb[1] - q) @ out) > 0 else Eb[0]
        if abs(abs(float(ub @ out)) - 1.0) < 1e-6:
            side_b = ("line", q, out, float((far - q) @ out))
    else:
        c_b = _curve_at(gmsh, cl2, q, cb, tol)
        if c_b is not None:
            rb = _round_end(gmsh, c_b, q, out, tol)
            if rb is not None:
                side_b = ("circle", *rb)
            elif gmsh.model.getType(1, c_b) == "Line":
                Ec = _line_ends(gmsh, c_b)
                uc = (Ec[1] - Ec[0]) / max(float(np.linalg.norm(Ec[1] - Ec[0])), 1e-300)
                if abs(abs(float(uc @ out)) - 1.0) < 1e-6:
                    far = Ec[1] if float((Ec[1] - q) @ out) > 0 else Ec[0]
                    side_b = ("line", q, out, float((far - q) @ out))
    if side_b is None or (side_b[0] == "line" and not LIG_FAN_EDGE):
        return None

    def cut(phi: float):
        """The cut at `phi` degrees round the end: (a, centre, b, its length, the fan's area) or None."""
        f = math.radians(phi)
        a = A + r_a * (math.cos(f) * e1 + math.sin(f) * out)
        tau = -math.sin(f) * e1 + math.cos(f) * out          # (along the round end at a)
        if side_b[0] == "line":
            _k, q_, ub_, room = side_b
            nb = np.cross(nrm, ub_)
            den = float(tau @ nb)
            if abs(den) < 1e-12:
                return None
            s = -float((a - q_) @ nb) / den
            C = a + s * tau
            rho = abs(s)
            cands = [C + rho * ub_, C - rho * ub_]
            b = max(cands, key=lambda x: float((x - q_) @ ub_))
            along = float((b - q_) @ ub_)
            if along <= 0 or along >= room - 0.25 * h:
                return None
        else:
            _k, B, r_b, span_b = side_b
            den = 2.0 * float(tau @ (a - B))
            if abs(den) < 1e-12:
                return None
            s = (r_b ** 2 - float((a - B) @ (a - B))) / den
            C = a + s * tau
            rho = abs(s)
            # (the cut circle meets the other end where the two circles cross: the crossing on the strip's way out)
            d = float(np.linalg.norm(C - B))
            if d <= 1e-12 or d > rho + r_b or d < abs(rho - r_b):
                return None
            x = (d * d + r_b * r_b - rho * rho) / (2 * d)
            y = math.sqrt(max(r_b * r_b - x * x, 0.0))
            ex = (C - B) / d
            ey = np.cross(nrm, ex)
            cands = [B + x * ex + y * ey, B + x * ex - y * ey]
            b = max(cands, key=lambda z: float((z - q) @ out))
            e1b = (q - B) / r_b
            ang_b = math.degrees(math.atan2(float((b - B) @ out) / r_b, float((b - B) @ e1b) / r_b))
            if ang_b <= 0 or ang_b > span_b - LIG_FAN_LEFT_DEG:
                return None
        va, vb = a - C, b - C
        ang = math.atan2(float(np.linalg.norm(np.cross(va, vb))), float(va @ vb))
        if rho <= 0 or ang >= math.pi - 1e-6:
            return None
        L = rho * ang
        # the fan's area: the polygon p, round end to a, the cut to b, back along the other side to q
        pts = [p, *[A + r_a * (math.cos(g) * e1 + math.sin(g) * out) for g in np.linspace(0.0, f, 12)[1:]]]
        k_ = np.cross(va, vb)
        k_ = k_ / max(float(np.linalg.norm(k_)), 1e-300)
        for g in np.linspace(0.0, ang, 13)[1:]:
            pts.append(C + math.cos(g) * va + math.sin(g) * np.cross(k_, va))
        if side_b[0] == "circle":
            _k, B, r_b, _sp = side_b
            e1b = (q - B) / r_b
            gb = math.atan2(float((b - B) @ out), float((b - B) @ e1b))
            pts += [B + r_b * (math.cos(g) * e1b + math.sin(g) * out) for g in np.linspace(gb, 0.0, 12)[1:]]
        else:
            pts.append(q)
        X = np.asarray(pts, dtype=float)
        u2, v2 = out, np.cross(nrm, out)
        xs, ys = (X - p) @ u2, (X - p) @ v2
        area = 0.5 * abs(float(np.dot(xs, np.roll(ys, -1)) - np.dot(ys, np.roll(xs, -1))))
        return a, C, b, L, area

    target = LIG_FAN_CROSS * h
    hi_deg = min(LIG_FAN_MAX_DEG, span_a - LIG_FAN_LEFT_DEG)
    if hi_deg <= 5.0:
        return None
    lo_deg = 0.5
    got_lo = cut(lo_deg)
    if got_lo is None or got_lo[3] >= target:
        return None                      # (wide already at the tangent point: the straight cut)
    best = got_lo
    got_hi = cut(hi_deg)
    if got_hi is not None and got_hi[3] <= target:
        best = got_hi
    else:
        for _i in range(40):
            mid = 0.5 * (lo_deg + hi_deg)
            g = cut(mid)
            if g is not None and g[3] <= target:
                lo_deg, best = mid, g
            else:
                hi_deg = mid
    if best is got_lo:
        return None
    a, C, b, _L, area = best
    return {"a": a, "c": C, "b": b, "area": area, "b_hole": side_b[0] == "circle"}


def _arc_mid(C: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """The middle of the circle arc (under a half circle) round C from a to b."""
    va, vb = a - C, b - C
    m = va + vb
    return C + m / max(float(np.linalg.norm(m)), 1e-300) * float(np.linalg.norm(va))


def _free_length(gmsh) -> float:
    """The length of the model's curves on one face only (the cut must leave it as it was)."""
    tot = 0.0
    for _d, c in gmsh.model.getEntities(1):
        if len(gmsh.model.getAdjacencies(1, int(c))[0]) == 1:
            tot += float(gmsh.model.occ.getMass(1, int(c)))
    return tot


__all__ = ["Plan", "plan", "rows_across", "mesh_curve", "mesh_strip", "imprint_slots", "imprint_cut_rings",
           "imprint_ligaments", "ligament_cut", "fan_counts", "STRIPS", "RINGS", "SLOTS", "CUT_RINGS", "LIGAMENTS",
           "LIG_FANS"]
