"""PLAN-hex6: a swept section laid out directly - straight rows, and ONE round ring at each round hole set into the
rows (11 Dec; Areen's target picture: a ring of quads round the hole, its outer nodes the rim of a block of cells
taken out of the grid, the rows bending gently to meet it and straight again within a few cells, 4 knots a hole at
most, no free paving, no triangle).

The section must be a rectangle with round holes / round inner faces (a blind bore's floor); anything else raises
NoLayout and the caller meshes the section the plain way. Pure numpy: no mesher runs here.

How: a grid of rows over the rectangle, its lines placed so each hole sits in a block of whole cells; the block's
cells are taken out; the block's rim nodes are put on the ring's outer circle (equal angles), the hole's nodes on
the same radial lines; the grid nodes within a few cells are relaxed so the rows bend gently. A hole with no room
for a row between its ring and an edge of the section has the ring run out to that edge (the rim nodes of that side
stay on the edge). A round inner face is filled with a small block of rows and rings round it."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

RULE = "PLAN-hex6"
#: a hole stands at least this many elements from an edge its ring runs out to (nearer: no layout). PLAN-hex27: a
#: quarter of an element (was 0.4) - one layer a quarter of an element thin under a hole is a cell four times as
#: long as thin, inside the limit of five; thinner than a fifth cannot be inside it at that size.
RING_MIN = 0.25
#: PLAN-hex27: THE STRIP BETWEEN A HOLE AND AN EDGE, A QUARTER TO 0.4 OF AN ELEMENT THIN, IS PART OF THE HOLE'S RING.
#: Under 0.4 of an element there was no row-and-ring layout at all: the section fell to the next way of meshing it,
#: which left wedges and cells past a limit in and beside the strip (a hole 5 elements in radius, 0.375 of an
#: element from an edge: 18 wedges, 21 elements past a limit, corner 37 degrees, longest edge over shortest 8.2).
#: Now the ring runs out to that edge like any other ring near an edge, with three things for a strip thinner than
#: STRIP_THIN elements:
#: - the block's sides beside the strip stand near enough for the spoke from each of the block's corners on the edge
#:   to rise STRIP_SPOKE degrees from the edge (the two cells there opened at 40 - 44 degrees: the ring is thin
#:   where the corner's spoke leaves the edge, so a flat spoke is a sharp cell);
#: - a ring whose layers would be thinner than LAYER_THIN elements in the strip gets no more layers than leave its
#:   cells least long, in the strip and at its corners;
#: - the ring may be as thin as its strip (every other ring keeps RING_PINCH elements at least).
#: A ring with no strip under STRIP_THIN elements is laid out exactly as before.
RULE_STRIP = "PLAN-hex27"
LAYER_THIN = 0.2
STRIP_THIN = 0.4
STRIP_SPOKE = 50.0
RING_PINCH = 0.4
#: PLAN-hex29: A HOLE NEAR A CORNER OF THE SECTION HAS A RING, RUN OUT TO BOTH EDGES. It was refused ("a hole stands
#: in a corner of the section"): a plate with a hole 4 mm from two edges that meet was built with wedges and 6 to 26
#: elements past a limit at 4 to 8 mm, and with countersinks there as tetrahedra at 5 to 8 mm (230 to 287 past) and
#: at half the size asked at 3 and 4 mm. Now (CORNER_HOLES):
#: - its block is the free ring's with two of its sides on the two edges, its two free sides standing by
#:   PLAN-hex27's spoke rule; the spoke from the section's corner halves that corner (45 degrees each side, the
#:   least a square corner shared by two cells allows) - the hole's own nodes turn for it (`_spokes`);
#: and for EVERY ring run out to an edge that has long cells - a cell over EVEN_FROM times as long as its shortest
#: edge, the tallest layer the section is swept in counting as an edge (`high`), a countersink's cells counted where
#: its cone takes them (CONE_IN, CONE_HIGH) - whichever of these leaves the fewest (as many: the longest least
#: long by LESS_LONG; a ring with no long cell is laid out exactly as before):
#: - the rim's nodes on the edge slid along it towards equal angles from the hole (RIM_SLIDE: half-way, all the way);
#: - round a plain hole, the hole's own nodes spaced more evenly round it (HOLE_EVEN) - not on a round face (a
#:   counterbore's floor, a countersink): a cone's cells on slanted spokes warp (measured: 15 degrees);
#: - one layer more or fewer in the ring (RING_RELAYER);
#: - the nodes on a round face's own hole spaced evenly round it when the cells there would be long (BORE_EVEN).
#: - never a corner sharper or wider than the ring's own, once past 45 / 135 degrees.
#: Measured, a hole 1 to 8 elements in radius, 0.3 to 1.6 elements from two edges that meet (the same room from both
#: and not, 32 layouts): a layout every time, no corner under 45 or over 134 degrees, the longest cell 4.8 to 1
#: except a 1-element hole 0.3 and 1 elements from the two edges (1 cell, 5.0). (All off: as before.)
RULE_CORNER = "PLAN-hex29"
CORNER_HOLES = True
HOLE_EVEN = 1.0
RIM_SLIDE = 1.0
BORE_EVEN = 1.0
RING_RELAYER = True
CONE_IN = 0.3
CONE_HIGH = 1.2
LESS_LONG = 0.05
EVEN_FROM = 4.0
#: a side of a hole is free (the ring a circle there, rows past it) when the room past the ring is at least this
#: many elements; with less the ring runs out to the section's edge
ROW_ROOM = 0.75
#: the ring's width: the element size, but on a small hole no more than this share of its radius, and at least this
#: share of the element size (a washer layer thinner than half a cell reads as a sliver)
RING_OF_RADIUS = 0.8
RING_FLOOR = 0.5
#: a ring side between two corners out on the section's edges comes back in to the ring's own width at its middle,
#: this sharply (1 = straight lines, 2 = a round bulge)
SIDE_DIP_POWER = 1.5
#: a ring wider than this many elements (on average) is cut into layers of about one element
LAYER_FROM = 1.5
#: a round face's inner block of rows: its corners at this share of the radius
DISC_BLOCK = 0.72
#: cells along a free block's side per ring radius over the element size
BLOCK_PER_RADIUS = 1.9
#: the rows are relaxed this many cells out from a ring (a ring run out to an edge: the second)
RELAX_CELLS = (4, 8)
RELAX_SWEEPS = 400
#: a layout whose worst quad corner is under this (1 = square) is not used
MIN_CORNER = 0.25
#: grid lines nearer than this (elements) are one line
SNAP = 0.5
#: PLAN-hex13 (Areen, 12 Dec, "yes, start" on real-style parts): A ROUND FACE WITH A HOLE IN ITS MIDDLE IS RINGS. A
#: counterbore's floor, or a drilled round boss, is two circles on one centre. The layout refused it ("one round
#: face of the section lies in another") and the section fell to free quads: wavy rows over the whole plate. Now
#: the face between the two circles is rings of quads on the spokes of the ring outside it, each no longer across
#: than BORE_LONG times its side on the hole.
RULE_BORE = "PLAN-hex13"
BORE_LONG = 2.5


class NoLayout(ValueError):
    """The section cannot be laid out this way (the caller meshes it plain)."""


@dataclass(frozen=True)
class Circle:
    u: float
    v: float
    r: float
    disc: bool = False          # a round inner face (meshed inside) - not a hole
    bore: float = 0.0           # PLAN-hex13: the radius of a round hole in the middle of that face (0: none)



#: PLAN-hex21: THE SAME PART GIVES THE SAME COUNT ON EVERY PATH. A length's element count is the length over the
#: size to the nearest whole one - and a 3 mm step at 2 mm is 1.5 elements. `int(round(1.5))` is 2, but the product
#: reads its part in metres and scales it to millimetres, the step measures 2.9999999999 mm, 1.4999999 rounds to 1:
#: the same file gave 17,390 hexahedra on dev and 16,935 built from the shape in the lab (12 Dec, job 7eb48893). A
#: count within COUNT_FIRM of a half goes UP, whichever side of the half the noise put it.
RULE_COUNT = "PLAN-hex21"
COUNT_FIRM = 1e-6


def whole(x: float) -> int:
    """PLAN-hex21: how many elements a length takes - `x` (the length over the size) to the nearest whole number,
    a half (to within COUNT_FIRM) going up."""
    return int(math.floor(float(x) + 0.5 + COUNT_FIRM))


#: PLAN-hex25: the ring round a hole of RING_BIG[0] elements in radius or more is RING_BIG[1] elements wide (it is
#: in two layers from about there: at one element wide its layers were half an element thin at the sides) - where
#: it has the room for that on every side and beside every other hole; else it is the ring it was (a hole of radius
#: 20 standing 2 mm from an edge, 1 mm elements: the wider ring had to run out to the edge, and a cell there was 14
#: times as long as wide)
RING_BIG = (7.0, 1.5)


def ring_width(r: float, size: float) -> float:
    return min(size, max(RING_FLOOR * size, RING_OF_RADIUS * r))


def _roomy_width(r: float, size: float) -> float:
    """PLAN-hex25: the ring's width where it has the room: RING_BIG[1] elements round a big hole."""
    return RING_BIG[1] * size if r >= RING_BIG[0] * size else ring_width(r, size)


def _sides(c: Circle, rect, size: float):
    """Per side (right, top, left, bottom): the distance from the centre to the section's edge when the ring runs
    out to it, else None (free)."""
    u0, u1, v0, v1 = rect
    w = ring_width(c.r, size)
    out: list[float | None] = []
    for far in (u1 - c.u, v1 - c.v, c.u - u0, c.v - v0):
        room = far - c.r
        if room >= w + ROW_ROOM * size:
            out.append(None)
        elif room >= (RING_MIN - 1e-9) * size:
            out.append(float(far))
        else:
            raise NoLayout("a hole stands too near the section's edge for a ring")
    if not CORNER_HOLES and (out[0] is not None or out[2] is not None) and (out[1] is not None or out[3] is not None):
        raise NoLayout("a hole stands in a corner of the section")
    roomy = _roomy_width(c.r, size)
    if all(h is None for h in out) and min(u1 - c.u, v1 - c.v, c.u - u0, c.v - v0) - c.r >= roomy + ROW_ROOM * size:
        w = roomy                                                     # (PLAN-hex25: free on every side with room)
    return out, w


def _beside(circles, size: float) -> list[float]:
    """PLAN-hex13: per circle, the widest its ring may be for the hole nearest it - the two rings share the room
    between the holes and leave a row (ROW_ROOM elements) between them. (Two countersunk holes 4 mm apart at their
    mouths, 2 mm elements: both rings at their full width left 0.08 mm between them, a brick 26 times as long as
    wide.) No layout when even rings of the least width (RING_FLOOR) leave no row."""
    cap = [math.inf] * len(circles)
    for i, a in enumerate(circles):
        for j in range(i + 1, len(circles)):
            b = circles[j]
            room = math.hypot(a.u - b.u, a.v - b.v) - a.r - b.r - ROW_ROOM * size
            if _roomy_width(a.r, size) + _roomy_width(b.r, size) <= room:
                continue
            wa, wb = ring_width(a.r, size), ring_width(b.r, size)
            if wa + wb <= room:
                cap[i], cap[j] = min(cap[i], wa), min(cap[j], wb)     # (PLAN-hex25: no room for the wider rings)
                continue
            if room < 2.0 * RING_FLOOR * size:
                raise NoLayout("two holes stand too near each other for a ring each")
            cap[i], cap[j] = min(cap[i], 0.5 * room), min(cap[j], 0.5 * room)
    return cap


def _even(c: Circle, clamp, w: float, rect, size: float) -> float:
    """PLAN-hex9: a ring run out to an edge or a step line is as wide on its free sides as on that one (the block
    stays centred on the hole: with the ring's own width there its far corners opened to 146 - 150 degrees), as long
    as every free side keeps its row."""
    held = [h - c.r for h in clamp if h is not None]
    if not held:
        return w
    u0, u1, v0, v1 = rect
    free = [far - c.r for far, h in zip((u1 - c.u, v1 - c.v, c.u - u0, c.v - v0), clamp, strict=True) if h is None]
    cap = min(free) - ROW_ROOM * size if free else min(held)
    return max(w, min(min(held), cap))


#: PLAN-hex9, a ring run out to an edge or a step line: its outer nodes lie this share of the way from the ring's
#: round shape to the block's own grid nodes (0 = round, 1 = the square block; a free ring stays round)
HELD_SQUARE = 0.5
#: PLAN-hex15: the narrowest row between a step line and an edge (or another step): its cells are at most this many
#: times as long as wide. (Before: any step within half an element of an edge refused the whole layout.)
STEP_LONG = 4.0
#: ... and its widest cell is no longer than this many of its own edges on the hole (longer: two layers)
HELD_LONG = 4.0


#: PLAN-hex25: THE RING ROUND A BIG HOLE IS PART-WAY SQUARE ON ITS OUTER SIDE. The ring's outer nodes are the rim
#: of a square block of cells, put on a circle: at each of the block's four corners the circle runs at 45 degrees to
#: both rows, so the two cells beside the corner open at 45 degrees until the rows bend - and between a circle of
#: radius R and its square there is more room to bend through the bigger R is in elements. Measured 12 Dec, the least
#: corner in plan with no other feature near: 65 degrees at R = 2 elements, 57 at 4, 46.4 at 8, 38.9 at 12, 33.6 at
#: 16, 28 at 21 - past the 45 degree limit from about 9 elements (and a countersink four elements wide tipped the 46
#: over: 176 elements past on a plate at 1 mm). Now a free ring's outer side lies SQUARE of the way from its circle
#: to the square round it - SQUARE_PER per element of the ring's radius over SQUARE_FROM, SQUARE_MOST at most - the
#: ring wider at the four corners (an O-grid's rim), and in as many layers as its width there asks for. The hole's
#: own circle is untouched. A countersunk plate at 1 mm: 176 elements past a limit -> 0. Least corner now 54 - 62
#: degrees from 8 to 21 elements; a ring whose outer radius is SQUARE_FROM elements or fewer (a hole of about 3) is
#: laid out exactly as before. A ring run out to an edge or a step line is not squared (PLAN-hex9 shapes that one).
RULE_SQUARE = "PLAN-hex25"
SQUARE_FROM = 4.0
SQUARE_PER = 0.05
SQUARE_MOST = 0.6
SQUARE_CORNER = 1.25


def squareness(rho: float, size: float) -> float:
    """PLAN-hex25: how far a free ring's outer side lies from its circle (0) to the square round it (1)."""
    return float(min(SQUARE_MOST, max(0.0, SQUARE_PER * (float(rho) / float(size) - SQUARE_FROM))))


def _rim(c: Circle, clamp, w: float, ku: int, kv: int, at=None, floor: float = 0.0, square: float = 0.0):
    """The ring's outer nodes, counter-clockwise from the block's bottom-right corner: angles and radii.
    Equal angles; a node of a side run out to an edge lies on that edge, a free corner on the ring's circle, the
    nodes of a free side between its corners' radii.
    PLAN-hex9, `at` ((n, 2), the rim's own grid nodes from the hole's centre, same order): each corner lies in the
    direction of its grid node, the nodes of a side at equal angles between its two corners; and the outer nodes of
    a ring run out to an edge lie HELD_SQUARE of the way to their grid nodes. (A block that is not a square centred
    on the hole - a ring run out to a step on one side - kept equal angles and a round rim, so the rows met the rim
    at a steep slant beside its corners and a cell there opened to 146 - 150 degrees.)"""
    n = 2 * (ku + kv)
    d = 2.0 * math.pi / n
    th = -0.5 * math.pi + 0.5 * ku * d + d * np.arange(n)
    if at is not None:
        cs = [0, kv, kv + ku, 2 * kv + ku]
        turn = [math.atan2(float(at[k, 1]), float(at[k, 0])) for k in cs]
        if turn[0] < 0 < turn[1] < turn[2] and turn[3] < 0:          # (the hole's centre inside its block)
            turn = [turn[0], turn[1], turn[2], turn[3] + 2.0 * math.pi, turn[0] + 2.0 * math.pi]
            th = np.concatenate([turn[s] + (turn[s + 1] - turn[s]) * np.arange(k) / k
                                 for s, k in enumerate((kv, ku, kv, ku))])
        else:
            at = None
    corners = [0, kv, kv + ku, 2 * kv + ku]                           # BR, TR, TL, BL
    side_of = [(0, corners[0], corners[1]), (1, corners[1], corners[2]), (2, corners[2], corners[3]),
               (3, corners[3], n)]
    rad = np.full(n, np.nan)

    def on_edge(side: int, t: int) -> float:
        h = clamp[side]
        return h / abs(math.cos(th[t % n])) if side in (0, 2) else h / abs(math.sin(th[t % n]))

    for side, a, b in side_of:
        if clamp[side] is not None:
            for t in range(a, b + 1):
                rad[t % n] = on_edge(side, t)
    for k in corners:
        if np.isnan(rad[k]):
            rad[k] = c.r + w
    held = [h - c.r for h in clamp if h is not None]
    mid = c.r + max(w, min(held)) if held else c.r + w
    for side, a, b in side_of:
        if clamp[side] is None:
            ra, rb = rad[a % n], rad[b % n]
            dip = max(0.0, min(ra, rb) - mid)                         # both corners out on an edge: come back in
            for t in range(a + 1, b):
                s = (t - a) / (b - a)
                rad[t] = ra + (rb - ra) * s - dip * (1.0 - abs(2.0 * s - 1.0) ** SIDE_DIP_POWER)
    if square > 0.0 and not held:
        # PLAN-hex25: a free ring's outer side part-way out to the square round its circle
        rad = rad * ((1.0 - square) + square / np.maximum(np.abs(np.cos(th)), np.abs(np.sin(th))))
    if at is not None and held:
        round_ = rad[:, None] * np.stack([np.cos(th), np.sin(th)], axis=1)
        for share in (HELD_SQUARE, 0.5 * HELD_SQUARE):               # (less square where the ring would get thin)
            pos = (1.0 - share) * round_ + share * at
            if float(np.linalg.norm(pos, axis=1).min()) - c.r >= max(floor, 0.75 * float((rad - c.r).min())):
                th = np.unwrap(np.arctan2(pos[:, 1], pos[:, 0]))
                rad = np.linalg.norm(pos, axis=1)
                break
    return th, rad


def _ring_cells(c: Circle, th, rad, ang, layers: int, high: float) -> tuple[int, float, float, float]:
    """(cells of the ring that are long or sharp, the longest's ratio, the ring's least corner and its greatest,
    degrees) with the hole's own nodes at the angles
    `ang`: a cell counts when it is more than EVEN_FROM times as long as its shortest edge (an element's height
    counts as one of its edges: the cell is swept that high) or has a corner under 45 / over 135 degrees. A round
    face's own hole counts too (the cells on it are as wide as its nodes are apart)."""
    n = len(th)
    rim = np.asarray(rad, float)[:, None] * np.stack([np.cos(th), np.sin(th)], axis=1)
    hole = c.r * np.stack([np.cos(ang), np.sin(ang)], axis=1)
    nxt = np.roll(np.arange(n), -1)
    past, worst, least, most = 0, 0.0, 180.0, 0.0
    for s in range(layers):
        a, b = rim + (hole - rim) * s / layers, rim + (hole - rim) * (s + 1) / layers
        quad = np.stack([a, a[nxt], b[nxt], b], axis=1)
        edge = np.linalg.norm(quad - np.roll(quad, -1, axis=1), axis=2)
        if s == layers - 1 and c.disc and c.bore > 0.0:
            # (a round face with a hole of its own may be a countersink: the ring's innermost cells then reach in
            # down its cone - measured, to CONE_IN of the way from its foot to its mouth -, as much narrower there
            # as the cone is)
            edge[:, 2] *= (c.bore + CONE_IN * (c.r - c.bore)) / c.r
        ratio = np.maximum(edge.max(axis=1), high) / np.maximum(edge.min(axis=1), 1e-12)
        bad = ratio > EVEN_FROM + 1e-9
        for k in range(4):
            u, v = quad[:, k - 1] - quad[:, k], quad[:, (k + 1) % 4] - quad[:, k]
            cos = np.einsum("ij,ij->i", u, v) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), 1e-12)
            deg = np.degrees(np.arccos(np.clip(cos, -1.0, 1.0)))
            bad |= (deg < 45.0 - 1e-6) | (deg > 135.0 + 1e-6)
            least, most = min(least, float(deg.min())), max(most, float(deg.max()))
        past += int(bad.sum())
        worst = max(worst, float(ratio.max()))
    if c.disc and c.bore > 0.0:
        chord = 2.0 * c.bore * np.abs(np.sin(0.5 * (np.asarray(ang)[nxt] - np.asarray(ang))))
        ratio = CONE_HIGH * high / np.maximum(chord, 1e-12)
        past += int((ratio > EVEN_FROM + 1e-9).sum())
        worst = max(worst, float(ratio.max()))
    return past, worst, least, most


def _spokes(c: Circle, clamp, th, rad, ku: int, kv: int, high: float, layers: int):
    """(the rim's angles and radii, the directions of the hole's own nodes from its centre - one per rim node -, what
    was done: {"slid": 0 to 1, "evened": 0 to 1}).

    The rim as `_rim` made it and the hole's nodes on its spokes (radial), but (PLAN-hex29):

    - where the ring is run out to two edges that meet, the spoke from that corner of the section lies on the line
      that halves the corner (else one of the corner's two cells is under 45 degrees whenever the hole is not the
      same distance from both edges), the hole's nodes between it and the block's next corners turned less and less;
    - a ring run out to an edge whose cells are long (`_ring_cells`): the rim's nodes ON that edge are slid along it
      towards equal angles from the hole and, round a plain hole, the hole's own nodes spaced more evenly round it -
      as far as leaves fewer long cells, not at all when it leaves no fewer. (A block's nodes, evenly spaced along
      its straight sides, are seen from the hole twice as close together at the block's corners as at its sides:
      the cells on those spokes were a third of an element wide at the hole and the whole ring long. On a round
      face - a counterbore's floor, a countersink - the spokes stay radial: a cone's cells on slanted spokes warp.)"""
    n = len(th)
    base = np.unwrap(np.asarray(th, float))
    rad = np.asarray(rad, float)
    turn_at = [0, kv, kv + ku, 2 * kv + ku]                           # BR, TR, TL, BL
    sides = [(3, 0), (0, 1), (1, 2), (2, 3)]                          # the two sides that meet at each
    lens = [kv, ku, kv, ku]                                           # cells on the side AFTER each corner
    normal = [0.0, 0.5 * math.pi, math.pi, 1.5 * math.pi]             # right, top, left, bottom

    def slid(share: float):
        s_th, s_rad = base.copy(), rad.copy()
        if share <= 0.0:
            return s_th, s_rad
        for s in range(4):
            if clamp[s] is None:
                continue
            lo, cells = turn_at[s], lens[s]
            end = base[(lo + cells) % n] + (2.0 * math.pi if lo + cells >= n else 0.0)
            for m in range(1, cells):
                k = lo + m
                ang = base[k] + share * (base[lo] + (end - base[lo]) * m / cells - base[k])
                cos = abs(math.cos(ang - normal[s]))
                if cos > 1e-6:
                    s_th[k], s_rad[k] = ang, clamp[s] / cos
        return s_th, s_rad

    def turned(ang, r_th, r_rad):
        out = np.array(ang, float)
        for ci, (k, (sa, sb)) in enumerate(zip(turn_at, sides, strict=True)):
            if not CORNER_HOLES or clamp[sa] is None or clamp[sb] is None:
                continue
            q = r_rad[k] * np.array([math.cos(r_th[k]), math.sin(r_th[k])])  # the section's corner, from the centre
            d = -np.sign(q) / math.sqrt(2.0)
            qd = float(q @ d)
            under = qd * qd - float(q @ q) + c.r * c.r
            if under <= 0.0:
                continue                                              # (the halving line misses the hole)
            h = q + (-qd - math.sqrt(under)) * d
            turn = (math.atan2(h[1], h[0]) - ang[k] + math.pi) % (2.0 * math.pi) - math.pi
            before, after = lens[ci - 1], lens[ci]
            span = min(abs(ang[(k + after) % n] - ang[k]) % (2.0 * math.pi),
                       abs(ang[k] - ang[(k - before) % n]) % (2.0 * math.pi))
            turn = float(np.clip(turn, -0.6 * span, 0.6 * span))
            for m in range(-before + 1, after):
                out[(k + m) % n] += turn * (1.0 - abs(m) / (after if m >= 0 else before))
        return out

    def made(share: float, w: float, k: int = layers):
        s_th, s_rad = slid(share)
        ang = s_th
        if w > 0.0:
            even = s_th[0] + 2.0 * math.pi * np.arange(n) / n
            ang = s_th + w * (even + float((s_th - even).mean()) - s_th)   # (evened, not turned as a whole)
        ang = turned(ang, s_th, s_rad)
        return s_th, s_rad, ang, _ring_cells(c, s_th, s_rad, ang, k, high)

    best, done, kept = made(0.0, 0.0), (0, 0, 0.0, 0.0), layers
    own = best[3]
    if high > 0.0 and best[3][0] > 0 and any(h is not None for h in clamp):
        shares = (0.0, 0.5 * RIM_SLIDE, RIM_SLIDE) if RIM_SLIDE > 0.0 else (0.0,)
        evens = (0.0, 0.5 * HOLE_EVEN, HOLE_EVEN) if HOLE_EVEN > 0.0 and not c.disc else (0.0,)
        counts = [layers] + ([k for k in range(1, layers + 2) if k != layers] if RING_RELAYER else [])
        for k in counts:
            for share in shares:
                for w in evens:
                    got = made(share, w, k)
                    # (fewer long cells; as many: the longest less long; as long: its own layer count, then the least
                    # of evening and of sliding)
                    key = (int(k != layers), abs(k - layers), w, share)
                    # (never a corner sharper or wider than the ring's own, once past 45 / 135 degrees)
                    if (got[3][2] < min(own[2], 45.0) - 1e-6) or (got[3][3] > max(own[3], 135.0) + 1e-6):
                        continue
                    fewer = got[3][0] < best[3][0]
                    same = got[3][0] == best[3][0]
                    if (fewer or (same and got[3][1] < best[3][1] - LESS_LONG)
                            or (same and abs(got[3][1] - best[3][1]) <= LESS_LONG and key < done)):
                        best, done, kept = got, key, k
    return (best[0], best[1], np.stack([np.cos(best[2]), np.sin(best[2])], axis=1), kept,
            {"slid": done[3], "evened": done[2]})


def _counts(c: Circle, clamp, w: float, size: float, rect):
    """Cells along the block's sides (ku along u, kv along v) as first planned."""
    u0, u1, v0, v1 = rect
    rho = c.r + w
    k = max(2, whole(BLOCK_PER_RADIUS * rho / size))
    if all(h is None for h in clamp):
        return k, k
    v_held = clamp[1] is not None or clamp[3] is not None
    if v_held and (clamp[0] is not None or clamp[2] is not None):
        # (a hole near a corner: its block is the free ring's, two sides of it on the two edges)
        top = (clamp[1] if clamp[1] is not None else 0.9 * rho) + (clamp[3] if clamp[3] is not None else 0.9 * rho)
        wide = (clamp[0] if clamp[0] is not None else 0.9 * rho) + (clamp[2] if clamp[2] is not None else 0.9 * rho)
        return max(2, whole(wide / size)), max(2, whole(top / size))
    hs = [h for h in ((clamp[1], clamp[3]) if v_held else (clamp[0], clamp[2])) if h is not None]
    h = min(hs)
    # the ring's width beside the hole is about the room it has at the edge, never under the ring's own width
    alpha = math.acos(min(1.0, h / (c.r + max(w, h - c.r))))
    a = 2.0 * alpha / math.pi
    top = (clamp[1] if clamp[1] is not None else 0.9 * rho) + (clamp[3] if clamp[3] is not None else 0.9 * rho)
    wide = (clamp[0] if clamp[0] is not None else 0.9 * rho) + (clamp[2] if clamp[2] is not None else 0.9 * rho)
    if v_held:
        kv = max(2, whole(top / size))
        return max(2, whole(kv * a / max(1.0 - a, 1e-9))), kv
    ku = max(2, whole(wide / size))
    return ku, max(2, whole(ku * a / max(1.0 - a, 1e-9)))


#: PLAN-hex26: A BLOCK'S FREE SIDE STANDS NO MORE THAN BLOCK_CROWD ELEMENTS INSIDE ITS RING'S OUTERMOST NODE THERE.
#: The block's side was put at the middle of where that side's rim nodes end up. Round a free ring a side is a
#: quarter of the rim and its middle is a tenth of the radius inside its outermost node; but the free side of a ring
#: run out to an edge is nearly half the rim, and its middle is a third of the radius inside - inside the hole
#: itself on a big one. Every grid column between the block's side and the ring was then squeezed into the room
#: beside the ring: a hole 20 elements in radius, 1.6 elements from both edges of a strip, had 7 columns in 1.4
#: elements (254 cells past a limit, longest edge over shortest 11), and one edge away the rows folded (no layout).
#: Measured after, radius 16 to 28 elements, 0.8 to 1.6 elements from one edge or two: a layout every time, nothing
#: past a limit except 2 to 8 cells at 38 degrees on the 28-element hole by one edge. (0: the middle, as before.)
RULE_CROWD = "PLAN-hex26"
BLOCK_CROWD = 3.0
#: ... and a ring run out to an edge that would be in this many layers or more gets no more layers than leave its
#: cells least long (as PLAN-hex25 counts them): three layers in a ligament half an element wide were slivers
HELD_LAYERS = 3


def _block(c: Circle, clamp, th, rad, ku: int, kv: int, rect, size: float = 0.0):
    """The block's box before its rim is moved: an edge of the section where the ring runs out to it, else the
    middle of where that side's rim nodes end up (so they move in and out by like amounts)."""
    u0, u1, v0, v1 = rect
    n = len(th)
    x, y = rad * np.cos(th), rad * np.sin(th)
    cs = [0, kv, kv + ku, 2 * kv + ku, n]
    idx = [np.arange(cs[s], cs[s + 1] + 1) % n for s in range(4)]
    # (a hole near a corner: both free sides stand by the spoke rule, however wide the strips)
    corner = (clamp[0] is not None or clamp[2] is not None) and (clamp[1] is not None or clamp[3] is not None)

    def out(vals, beside) -> float:
        far = float(np.abs(vals).max())
        mid = float(np.abs(vals.mean()))
        # PLAN-hex27: beside a strip thinner than STRIP_THIN elements the side stands near enough for the spoke from
        # its corner on the edge to rise STRIP_SPOKE degrees from the edge
        thin = [h for h in beside if h is not None and (corner or h - c.r < STRIP_THIN * size)]
        if thin and size > 0.0 and STRIP_SPOKE > 0.0:
            mid = min(mid, min(thin) / math.tan(math.radians(STRIP_SPOKE)))
        return max(mid, far - BLOCK_CROWD * size) if BLOCK_CROWD > 0.0 and size > 0.0 else mid

    right = u1 if clamp[0] is not None else c.u + out(x[idx[0]], (clamp[1], clamp[3]))
    top = v1 if clamp[1] is not None else c.v + out(y[idx[1]], (clamp[0], clamp[2]))
    left = u0 if clamp[2] is not None else c.u - out(x[idx[2]], (clamp[1], clamp[3]))
    bottom = v0 if clamp[3] is not None else c.v - out(y[idx[3]], (clamp[0], clamp[2]))
    return left, right, bottom, top


def _lines(ends: list[float], lo: float, hi: float, size: float, hard: tuple = ()) -> np.ndarray:
    """The grid's main lines along one axis: the section's two edges, its step lines (`hard`, PLAN-hex7) and the
    blocks' sides, lines nearer than SNAP elements made one (an edge of the section wins, then a step line)."""
    steps = [float(h) for h in hard]
    # (value, whether it is an edge or a step line - a block's side on such a line is that line, not a second one)
    vals = sorted([(float(lo), True), (float(hi), True)] + [(h, True) for h in steps]
                  + [(float(x), False) for x in ends])
    groups: list[list[float]] = []
    held: list[float | None] = []                # per group: its edge or step line, when it has one
    for x, firm in vals:
        if groups and x - groups[-1][-1] < SNAP * size:
            if firm and held[-1] is not None:
                # PLAN-hex15: a step line near an edge or another step (a small chamfer's own line) is a NARROW ROW,
                # not a refusal - while that row's cells are no longer than STEP_LONG of their width
                if x - held[-1] < size / STEP_LONG - 1e-9 * size:
                    raise NoLayout("two steps of the section stand nearer than half an element")
                groups.append([x])
                held.append(x)
            else:
                groups[-1].append(x)
                if firm:
                    held[-1] = x
        else:
            groups.append([x])
            held.append(x if firm else None)
    out: list[float] = []
    for g in groups:
        own = [h for h in steps if h in g]
        if len(own) > 1 or (own and (lo in g or hi in g)):
            raise NoLayout("two steps of the section stand nearer than half an element")
        out.append(lo if lo in g else hi if hi in g else own[0] if own else float(np.mean(g)))
    return np.array(sorted(set(out)))


def _fine(lines: np.ndarray, size: float) -> np.ndarray:
    """Every grid line: each stretch between two main lines in equal cells of about the element size."""
    out = [float(lines[0])]
    for a, b in zip(lines[:-1], lines[1:], strict=True):
        n = max(1, whole((b - a) / size))
        out.extend(float(a + (b - a) * k / n) for k in range(1, n + 1))
    return np.array(out)


def _given(lines, lo: float, hi: float) -> np.ndarray:
    """PLAN-hex8: the grid lines another block gives along one axis, cut to this section (its two edges among them)."""
    tol = 1e-7 * (hi - lo)
    got = np.array(sorted(float(x) for x in lines if lo - tol <= float(x) <= hi + tol))
    if len(got) < 2 or abs(got[0] - lo) > tol or abs(got[-1] - hi) > tol or np.any(np.diff(got) <= tol):
        raise NoLayout("the lines given by the block beside it do not fit this section")
    got[0], got[-1] = lo, hi
    return got


def mesh(rect, circles: list[Circle], size: float, *, hard_u: tuple = (), hard_v: tuple = (),
         panels=None, lines_u=None, lines_v=None, frozen: tuple = (), must_u: tuple = (),
         must_v: tuple = (), high: float = 0.0) -> tuple[np.ndarray, np.ndarray, dict]:
    """The section (u0, u1, v0, v1) with its round holes / inner faces as rows and rings.
    PLAN-hex7: `hard_u` / `hard_v` are the section's step lines (u = const / v = const, inside the rectangle): a grid
    line lies on each, kept straight, so every quad is on one side of every step. `panels` (bool, one per rectangle
    between two neighbouring step lines / edges, [along u, along v]): False where the rectangle is no part of the
    section (an L or a T) - no quad is made there. A ring is fitted inside its own panel, a step line its edge.
    PLAN-hex8: `lines_u` / `lines_v` are every grid line along one axis, given by the block this section's block
    meets (its own lines on the shared face), used as they are; `frozen` rectangles (ua, ub, va, vb) hold the nodes
    of a face shared with another block where the grid puts them - no ring may reach one; `must_u` / `must_v` are
    lines the grid must have (the edges of a block that meets this one) - no step of the section: a ring may sit
    across one.
    Returns (uv (n, 2), quads (m, 4) counter-clockwise, record). Raises NoLayout."""
    tall = max(float(high), 0.0) or float(size)                  # (the tallest layer the section is swept in)
    u0, u1, v0, v1 = (float(x) for x in rect)
    size = float(size)
    if not (u1 - u0 > 0 and v1 - v0 > 0 and size > 0):
        raise NoLayout("no section")
    us = np.array([u0, *sorted(float(x) for x in hard_u), u1])
    vs = np.array([v0, *sorted(float(x) for x in hard_v), v1])
    if np.any(np.diff(us) <= 0) or np.any(np.diff(vs) <= 0):
        raise NoLayout("a step line lies on the section's edge")
    pan = np.ones((len(us) - 1, len(vs) - 1), bool) if panels is None else np.asarray(panels, bool)
    if pan.shape != (len(us) - 1, len(vs) - 1) or not pan.any():
        raise NoLayout("the section's panels do not fit its step lines")
    plans = []
    narrow = _beside(circles, size)
    for k, c in enumerate(circles):
        a, b = int(np.searchsorted(us, c.u, side="right")) - 1, int(np.searchsorted(vs, c.v, side="right")) - 1
        if not (0 <= a < len(us) - 1 and 0 <= b < len(vs) - 1) or not pan[a, b]:
            raise NoLayout("a round face of the section stands outside it")
        own = (float(us[a]), float(us[a + 1]), float(vs[b]), float(vs[b + 1]))      # (the whole section: no steps)
        clamp, w = _sides(c, own, size)
        w = min(_even(c, clamp, w, own, size), narrow[k])
        ku, kv = _counts(c, clamp, w, size, own)
        th, rad = _rim(c, clamp, w, ku, kv, square=squareness(c.r + w, size))
        plans.append({"c": c, "clamp": clamp, "w": w, "box": _block(c, clamp, th, rad, ku, kv, own, size)})
    need_u = tuple(float(x) for x in must_u if not np.any(np.abs(us - float(x)) < 1e-7 * (u1 - u0)))
    need_v = tuple(float(x) for x in must_v if not np.any(np.abs(vs - float(x)) < 1e-7 * (v1 - v0)))
    U = (_fine(_lines([x for p in plans for x in p["box"][:2]], u0, u1, size, tuple(us[1:-1]) + need_u), size)
         if lines_u is None else _given(lines_u, u0, u1))
    V = (_fine(_lines([x for p in plans for x in p["box"][2:]], v0, v1, size, tuple(vs[1:-1]) + need_v), size)
         if lines_v is None else _given(lines_v, v0, v1))
    nu, nv = len(U) - 1, len(V) - 1
    for grid, must, span in ((U, need_u, u1 - u0), (V, need_v, v1 - v0)):
        for x in must:
            k = int(np.argmin(np.abs(grid - x)))
            if abs(grid[k] - x) > 1e-7 * span:
                raise NoLayout("an edge of the block beside this one is no line of the grid")
            grid[k] = x
    for x in us:                                                  # (a given line within a hair of a step is the step)
        i = int(np.argmin(np.abs(U - x)))
        if abs(U[i] - x) < 1e-7 * (u1 - u0):
            U[i] = x
    for x in vs:
        j = int(np.argmin(np.abs(V - x)))
        if abs(V[j] - x) < 1e-7 * (v1 - v0):
            V[j] = x
    hard_i = sorted({int(np.argmin(np.abs(U - x))) for x in us})
    hard_j = sorted({int(np.argmin(np.abs(V - x))) for x in vs})
    if (len(hard_i) != len(us) or len(hard_j) != len(vs) or np.abs(U[hard_i] - us).max() > 1e-9 * (u1 - u0)
            or np.abs(V[hard_j] - vs).max() > 1e-9 * (v1 - v0)):
        raise NoLayout("a step line of the section is no line of the grid")
    outside = ~pan[np.ix_(np.searchsorted(us, 0.5 * (U[:-1] + U[1:]), side="right") - 1,
                          np.searchsorted(vs, 0.5 * (V[:-1] + V[1:]), side="right") - 1)]
    for p in plans:
        left, right, bottom, top = p["box"]
        p["i"] = (int(np.argmin(np.abs(U - left))), int(np.argmin(np.abs(U - right))))
        p["j"] = (int(np.argmin(np.abs(V - bottom))), int(np.argmin(np.abs(V - top))))
        if p["i"][1] - p["i"][0] < 2 or p["j"][1] - p["j"][0] < 2:
            raise NoLayout("a hole is too small for a ring at this element size")
        (i0, i1), (j0, j1) = p["i"], p["j"]
        if (outside[i0:i1, j0:j1].any() or any(i0 < h < i1 for h in hard_i) or any(j0 < h < j1 for h in hard_j)):
            raise NoLayout("a ring would cross a step of the section")
    for a in range(len(plans)):
        for b in range(a + 1, len(plans)):
            pa, pb = plans[a], plans[b]
            if (pa["i"][0] <= pb["i"][1] and pb["i"][0] <= pa["i"][1]
                    and pa["j"][0] <= pb["j"][1] and pb["j"][0] <= pa["j"][1]):
                raise NoLayout("two holes stand too near each other for a ring each")
    # the grid's nodes and cells, the blocks' insides left out
    inside = np.zeros((nu + 1, nv + 1), bool)
    cut = np.zeros((nu, nv), bool)
    for p in plans:
        (i0, i1), (j0, j1) = p["i"], p["j"]
        inside[i0 + 1:i1, j0 + 1:j1] = True
        cut[i0:i1, j0:j1] = True
    ids = -np.ones((nu + 1, nv + 1), int)
    # (PLAN-hex7: a node with no cell of the section round it is no node)
    near = np.zeros((nu + 1, nv + 1), bool)
    for di in (0, 1):
        for dj in (0, 1):
            near[di:nu + di, dj:nv + dj] |= ~outside
    keep = ~inside & near
    ids[keep] = np.arange(int(keep.sum()))
    gu, gv = np.meshgrid(U, V, indexing="ij")
    held_at = np.zeros((nu + 1, nv + 1), bool)
    for ua, ub, va, vb in frozen:
        tu, tv = 1e-7 * (u1 - u0), 1e-7 * (v1 - v0)
        held_at |= (gu >= ua - tu) & (gu <= ub + tu) & (gv >= va - tv) & (gv <= vb + tv)
    for p in plans:
        (i0, i1), (j0, j1) = p["i"], p["j"]
        if held_at[i0:i1 + 1, j0:j1 + 1].any():
            raise NoLayout("a ring would reach a face shared with another block")
    pts = [np.stack([gu[keep], gv[keep]], axis=1)]
    n_pts = int(keep.sum())
    ii, jj = np.nonzero(~cut & ~outside)
    quads = [np.stack([ids[ii, jj], ids[ii + 1, jj], ids[ii + 1, jj + 1], ids[ii, jj + 1]], axis=1)]
    # the section's edges and its step lines stay straight: a node on one slides along it, on two it is fixed
    on_u = np.zeros((nu + 1, nv + 1), bool)
    on_v = np.zeros((nu + 1, nv + 1), bool)
    on_u[hard_i, :] = True
    on_v[:, hard_j] = True
    fixed = np.zeros(n_pts, bool)
    fixed[ids[on_u & on_v & keep]] = True
    fixed[ids[held_at & keep]] = True
    edge = np.zeros(n_pts, int)                                       # 1: slides along u, 2: along v
    edge[ids[on_v & keep]] = 1
    edge[ids[on_u & keep]] = 2
    xy = pts[0].copy()
    extra: list[np.ndarray] = []
    rims: list[np.ndarray] = []
    loose: list[np.ndarray] = []
    rings = []
    held = False
    for p in plans:
        c, (i0, i1), (j0, j1) = p["c"], p["i"], p["j"]
        ku, kv = i1 - i0, j1 - j0
        rim = np.array([ids[i1, j] for j in range(j0, j1)] + [ids[i, j1] for i in range(i1, i0, -1)]
                       + [ids[i0, j] for j in range(j1, j0, -1)] + [ids[i, j0] for i in range(i0, i1)])
        centre = np.array([c.u, c.v])
        square = 0.0 if any(h is not None for h in p["clamp"]) else squareness(c.r + p["w"], size)
        # (PLAN-hex27: a ring run out to an edge nearer than RING_PINCH elements is as thin as its strip, no thinner)
        pinch = min([RING_PINCH * size] + [h - c.r for h in p["clamp"] if h is not None])
        th, rad = _rim(c, p["clamp"], p["w"], ku, kv, xy[rim] - centre, pinch, square=square)
        if float((rad - c.r).min()) < pinch - 1e-9 * size:
            raise NoLayout("no room for a ring round a hole")
        n = len(rim)
        dirs = np.stack([np.cos(th), np.sin(th)], axis=1)
        xy[rim] = centre + rad[:, None] * dirs
        fixed[rim] = True
        nxt = np.roll(np.arange(n), -1)
        wide = float((rad - c.r).mean())
        layers = max(1, whole(wide / size)) if wide > LAYER_FROM * size else 1
        if square > 0.0:
            # PLAN-hex25: a part-way square ring is narrow at its sides and wide at its corners: the layer count
            # that leaves its cells least long, both there (thin across) and at the corners (long across). With the
            # count from its mean width the corner cells were two elements long, and a countersink's cone
            # stretched them past 5 to 1; with the count from its corners the side cells were a sixth of an element
            # (a long corner cell counts SQUARE_CORNER times a thin side cell: it is the one a step or a cone on
            # the hole stretches further)
            lo, hi = float((rad - c.r).min()) / size, float((rad - c.r).max()) / size
            layers = min(range(1, int(hi) + 2), key=lambda k: (max(k / lo, SQUARE_CORNER * hi / k), k))
        elif layers >= HELD_LAYERS:
            # PLAN-hex26: a ring run out to an edge, in many layers for its width at its corners: no more layers
            # than leave its cells least long where it is thin (between the hole and the edge) and at its corners
            lo, hi = float((rad - c.r).min()) / size, float((rad - c.r).max()) / size
            layers = min(layers, min(range(1, int(hi) + 2), key=lambda k: (max(k / lo, SQUARE_CORNER * hi / k), k)))
        if layers == 1 and float((rad - c.r).max()) > HELD_LONG * 2.0 * c.r * math.sin(math.pi / n):
            layers = 2                                                # (PLAN-hex9: never a cell five times as long)
        strip = min([h - c.r for h in p["clamp"] if h is not None], default=math.inf) < STRIP_THIN * size
        if strip and layers > 1 and float((rad - c.r).min()) < layers * LAYER_THIN * size:
            # PLAN-hex27: its layers would be thinner than LAYER_THIN elements where the ring is narrowest (the strip
            # between the hole and an edge): no more layers than leave its cells least long, there and at its corners
            lo, hi = float((rad - c.r).min()) / size, float((rad - c.r).max()) / size
            layers = min(range(1, layers + 1), key=lambda k: (max(k / lo, SQUARE_CORNER * hi / k), k))
        # (a hole near a corner: the spoke from the section's corner halves the corner - the hole's own nodes turn)
        planned = layers
        th, rad, hole_dirs, layers, spoked = _spokes(c, p["clamp"], th, rad, ku, kv, tall, layers)
        xy[rim] = centre + rad[:, None] * np.stack([np.cos(th), np.sin(th)], axis=1)
        on_hole = centre + c.r * hole_dirs
        last = rim
        for s in range(1, layers + 1):
            layer = n_pts + np.arange(n)
            extra.append(xy[rim] + (on_hole - xy[rim]) * s / layers)
            n_pts += n
            quads.append(np.stack([last, last[nxt], layer[nxt], layer], axis=1))
            last = layer
        rims.append(rim)
        held_here = any(h is not None for h in p["clamp"])
        held = held or held_here
        rings.append({"at": [c.u, c.v], "radius": c.r, "cells_round": int(n), "disc": bool(c.disc),
                      "layers": int(layers), "width": [float((rad - c.r).min()), float((rad - c.r).max())],
                      "to_edge": [s for s, h in zip(("right", "top", "left", "bottom"), p["clamp"], strict=True)
                                  if h is not None]})
        rings[-1].update({k: float(v) for k, v in spoked.items() if v > 0.0})
        if layers != planned:
            rings[-1]["layers_planned"] = int(planned)
        dirs = (on_hole - centre) / c.r                              # (inside the circle: the hole's own spokes)
        if c.disc and c.bore > 0.0:
            # PLAN-hex13: the round face has a hole in its middle (a counterbore's floor, a drilled boss): rings of
            # quads from its circle in to the hole's, on the outer ring's own spokes
            span = c.r - c.bore
            chord = 2.0 * c.bore * math.sin(math.pi / n)
            m = max(1, whole(span / size), int(math.ceil(span / (BORE_LONG * max(chord, 1e-12)))))
            # PLAN-hex29: the cells on the round face's own hole would be over EVEN_FROM times as high (an element)
            # as wide where the rim's nodes are seen closest together: that hole's nodes are spaced evenly round it
            ang = np.unwrap(np.arctan2(dirs[:, 1], dirs[:, 0]))
            even = ang
            least = 2.0 * c.bore * float(np.abs(np.sin(0.5 * (ang[nxt] - ang))).min())
            if BORE_EVEN > 0.0 and held_here and CONE_HIGH * tall > EVEN_FROM * least:
                even = ang[0] + 2.0 * math.pi * np.arange(n) / n
                even = ang + BORE_EVEN * (even + float((ang - even).mean()) - ang)
                rings[-1]["bore_evened"] = True
            for s in range(1, m + 1):
                layer = n_pts + np.arange(n)
                turn = ang + (even - ang) * s / m
                extra.append(centre + (c.r - span * s / m) * np.stack([np.cos(turn), np.sin(turn)], axis=1))
                n_pts += n
                quads.append(np.stack([last, last[nxt], layer[nxt], layer], axis=1))
                last = layer
            rings[-1]["bore"] = {"radius": float(c.bore), "layers": int(m)}
        elif c.disc:
            # the round face: rings in from its circle to a small block of rows in its middle
            corners = [0, kv, kv + ku, 2 * kv + ku, n]
            inner = np.zeros((n, 2))
            for s in range(4):
                a, b = corners[s], corners[s + 1]
                pa, pb = centre + DISC_BLOCK * c.r * dirs[a % n], centre + DISC_BLOCK * c.r * dirs[b % n]
                for t in range(a, b):
                    inner[t] = pa + (pb - pa) * (t - a) / (b - a)
            on_circle = centre + c.r * dirs
            gap = float(np.linalg.norm(on_circle - inner, axis=1).mean())
            m = max(1, whole(gap / size))
            for s in range(1, m + 1):
                layer = n_pts + np.arange(n)
                extra.append(on_circle * (1 - s / m) + inner * (s / m))
                n_pts += n
                quads.append(np.stack([last, last[nxt], layer[nxt], layer], axis=1))
                loose.append(layer)
                last = layer
            # the block: (ku + 1) x (kv + 1) nodes, its rim the last layer (same order as the ring's)
            blk = -np.ones((ku + 1, kv + 1), int)
            order = ([(ku, b) for b in range(0, kv)] + [(a, kv) for a in range(ku, 0, -1)]
                     + [(0, b) for b in range(kv, 0, -1)] + [(a, 0) for a in range(0, ku)])
            for t, (a, b) in enumerate(order):
                blk[a, b] = last[t]
            p00, p10, p11, p01 = inner[corners[3] % n], inner[corners[0]], inner[corners[1]], inner[corners[2]]
            new = []
            for a in range(1, ku):
                for b in range(1, kv):
                    s, t = a / ku, b / kv
                    blk[a, b] = n_pts
                    n_pts += 1
                    new.append((1 - s) * (1 - t) * p00 + s * (1 - t) * p10 + s * t * p11 + (1 - s) * t * p01)
            if new:
                extra.append(np.array(new))
                loose.append(np.arange(n_pts - len(new), n_pts))
            aa, bb = np.meshgrid(np.arange(ku), np.arange(kv), indexing="ij")
            aa, bb = aa.ravel(), bb.ravel()
            quads.append(np.stack([blk[aa, bb], blk[aa + 1, bb], blk[aa + 1, bb + 1], blk[aa, bb + 1]], axis=1))
    xy = np.vstack([xy, *extra]) if extra else xy
    q = np.vstack(quads)
    fixed = np.concatenate([fixed, np.ones(len(xy) - len(fixed), bool)])
    edge = np.concatenate([edge, np.zeros(len(xy) - len(edge), int)])
    for ls in loose:
        fixed[ls] = False
    # which nodes are relaxed: the grid's within a few cells of a ring, and the inside of every round face
    e = np.vstack([q[:, [0, 1]], q[:, [1, 2]], q[:, [2, 3]], q[:, [3, 0]]])
    e = np.unique(np.sort(e, axis=1), axis=0)
    nbr: list[list[int]] = [[] for _ in range(len(xy))]
    for a, b in e.tolist():
        nbr[a].append(b)
        nbr[b].append(a)
    reach = RELAX_CELLS[1 if held else 0]
    dist = np.full(len(xy), -1)
    grid_n = int(keep.sum())
    front = [int(k) for r_ in rims for k in r_]
    for k in front:
        dist[k] = 0
    while front:
        nxt_front = []
        for k in front:
            if dist[k] >= reach:
                continue
            for j in nbr[k]:
                if dist[j] < 0 and j < grid_n:
                    dist[j] = dist[k] + 1
                    nxt_front.append(j)
        front = nxt_front
    move = (dist > 0) & ~fixed
    for ls in loose:
        move[ls] = True
    mv = np.flatnonzero(move)
    if len(mv):
        rows = np.concatenate([np.full(len(nbr[k]), k) for k in mv])
        cols = np.concatenate([np.asarray(nbr[k], int) for k in mv])
        cnt = np.bincount(rows, minlength=len(xy))[mv].astype(float)
        for _ in range(RELAX_SWEEPS):
            acc = np.zeros_like(xy)
            np.add.at(acc, rows, xy[cols])
            new = acc[mv] / cnt[:, None]
            new[edge[mv] == 1, 1] = xy[mv][edge[mv] == 1, 1]
            new[edge[mv] == 2, 0] = xy[mv][edge[mv] == 2, 0]
            xy[mv] = new
    worst = corner_min(xy, q)
    if not worst >= MIN_CORNER:
        raise NoLayout(f"the rows would fold at a ring (worst corner {worst:.2f})")
    return xy, q, {"rule": RULE, "rings": rings, "rows": [int(nu), int(nv)], "quads": int(len(q)),
                   "worst_corner": round(float(worst), 3), "steps": [len(us) - 2, len(vs) - 2],
                   "cells_outside": int(outside.sum()), "lines": [U.tolist(), V.tolist()]}


def corner_min(xy: np.ndarray, q: np.ndarray) -> float:
    """The worst corner of the quads: the sine-like measure of each corner (cross of its two edges over their
    lengths), 1 for a right angle, under 0 for a folded quad."""
    p = xy[q]
    worst = np.inf
    for k in range(4):
        a = p[:, (k + 1) % 4] - p[:, k]
        b = p[:, (k - 1) % 4] - p[:, k]
        cr = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
        worst = min(worst, float((cr / np.maximum(np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1), 1e-300)).min()))
    return worst
