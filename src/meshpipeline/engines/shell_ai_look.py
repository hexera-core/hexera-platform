# Responsibility: AILOOP-12 - the founder's eye on a delivered shell mesh: how each hole's washer sits (one ring, in proportion, boxed in straight rows, no 2:1 rows beside it) and whether each panel is laid as rows (regular nodes, proportionate cells, even sizes, straight rows) - with or without a single triangle.
# Owns: the ring layers round a hole, the washer figures and flags, the panel figures and flags, their thresholds, and the tint each flag gets in a close-up.
# Boundaries: pure and deterministic over a ShellMesh (millimetres); changes nothing. Called by shell_ai_find.find with its own connectivity, patches and irregular-node mask.
# Collaborates with: engines/shell_ai_find (folds the flags into regions, facts and the summary), engines/shell_ai_pictures (the tints), engines/shell_ai_loop (refuses an edit that adds a ring, adds 2:1 cells next to a washer or lowers a panel's regular-node share).
"""AILOOP-12: THE FOUNDER'S EYE.
The standard (he judges by eye, like an ANSA user): ONE concentric ring round a hole (the washer), its cells
near-square and about the size of the elements round it, its outer edge a circle; no square box - lines run from
the washer straight to the panel's edges and the rows bend gently to meet it, straight again within about two
cells. The same for any panel: stretched, squeezed, unevenly sized cells or wandering rows are a defect even
with no triangle at all.

    W = washer_looks(...)     per hole: rings, size ratio, cell aspect, twisted spokes, stray knots and 2:1 cells
                              within two rows, and the flags it fails
    P = panel_looks(...)      per face part: regular share, aspect spread, size jumps, row turn, and its flags

Thresholds were set on the proof-run test parts (sl_flange6, lg_groove_mid, lv_flank_bs) so clean areas stay clean.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

RULE = "AILOOP-12"

#: rings round a hole nobody asked for more of (the washer)
RINGS_WANTED = 1
#: ... though two EVEN concentric layers (widths within this ratio) are one washer of two layers, not a stack
#: (the commercial meshers' bolt-hole washer; allowed until the founder decides one or two)
EVEN_LAYERS = 1.33
#: ... and each of the two layers at least this share of the panel's cell size round it (thin layers next to big
#: cells are out of proportion)
LAYER_MIN = 0.5
#: a ring is looked for out to this many layers
MAX_LAYERS = 6
#: the washer's cell size over the mean size of the first row outside it: in proportion between these
WASHER_SIZE_LO = 0.6
WASHER_SIZE_HI = 1.3
#: the washer's mean cell aspect (along the rim over across it, or the other way) at most this
WASHER_ASPECT = 1.6
#: a spoke (rim node -> its ring node) more than this off the rim's outward direction is twisted ...
SPOKE_DEG = 20.0
#: ... and the washer is twisted when at least this share of its spokes (and at least two) are
SPOKE_SHARE = 0.1
#: the rows outside the rings looked at for 2:1 transition cells
BAND_ROWS = 2
#: the rows round the washer must settle to a straight grid (no knots) within this many rows ...
SETTLE_ROWS = 3
#: ... besides at most this many forced odd nodes (three or five quads) within one cell of the ring
FORCED_MAX = 6
#: the washer is concentric: its width (rim to outer node) varies by at most this share of the median ...
CONC_DEPTH = 0.25
#: ... and round a round hole its outer nodes lie on a circle (radius spread over mean at most this)
CONC_ROUND = 0.06
#: neighbours in that band whose sizes differ by this ratio or more are a 2:1 step
TRANSITION_JUMP = 1.6
#: a face part with fewer elements is not judged as a panel
PANEL_MIN_ELEMENTS = 24
#: a panel's inside nodes that are regular (four quads), the washers' four box corners left out: at least this share
PANEL_REGULAR = 0.97
#: a panel's 90th-percentile quad aspect (longest edge over shortest) at most this (not judged on strips)
PANEL_ASPECT_P90 = 2.2
#: neighbours on a panel whose sizes differ by more than this ratio ...
PANEL_JUMP = 1.5
#: ... at most this share of the neighbour pairs
PANEL_JUMP_SHARE = 0.05
#: the mean turn of the row lines through a panel's regular inside nodes (degrees, in the surface) at most this
PANEL_TURN_DEG = 6.0

#: the close-up tint each flag gets (RGB 0-1), and its words for the prompt
FLAG_RGB: dict[str, tuple[float, float, float]] = {
    "extra_rings": (0.63, 0.49, 0.82),     # violet: the rings past the first
    "washer": (0.96, 0.58, 0.25),          # orange: washer cells out of proportion / twisted
    "not_concentric": (0.95, 0.80, 0.25),  # yellow: a washer ring that is not concentric
    "fanned_box": (0.50, 0.33, 0.20),      # brown: a layer fanned out from the ring to a square box
    "unsettled": (0.88, 0.36, 0.33),       # red: cells round a knot near the washer (rows not settled)
    "transition": (0.85, 0.40, 0.70),      # magenta: 2:1 cells next to a washer
    "stretched": (0.40, 0.75, 0.72),       # teal: stretched or squeezed panel cells
    "size_jump": (0.72, 0.82, 0.35),       # yellow-green: panel cells beside a much bigger or smaller one
    "bent_rows": (0.45, 0.70, 0.92),       # light blue: cells round a node where the rows turn
}
FLAG_WORDS: dict[str, str] = {
    "extra_rings": "violet = rings past the first (a stack of rings)",
    "washer": "orange = washer cells out of proportion or twisted",
    "not_concentric": "yellow = washer ring not concentric (uneven width, or outer edge not a circle)",
    "fanned_box": "brown = a layer fanned out from the ring to a square box (slivers, long diagonals)",
    "unsettled": "red = cells round a knot near the washer (rows not settled to a straight grid)",
    "transition": "magenta = 2:1 transition cells next to a washer",
    "stretched": "teal = stretched or squeezed cells",
    "size_jump": "yellow-green = cells beside a much bigger or smaller one",
    "bent_rows": "light blue = cells where the rows turn",
}


def rings_asked(notes: str) -> int | None:
    """The ring count the user's own words ask for ("2 rings", "two washers", "rings: 3"), else None."""
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "single": 1, "double": 2}
    m = re.search(r"\b(\d|one|two|three|four|single|double)\s+(?:quad\s+)?(?:rings?|washers?|washer\s+layers?)\b",
                  (notes or "").lower())
    if not m:
        m = re.search(r"\b(?:rings?|washer\s+layers?)\s*[:=]\s*(\d)\b", (notes or "").lower())
    if not m:
        return None
    g = m.group(1)
    return int(g) if g.isdigit() else words.get(g)


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-300 else v


# ------------------------------------------------------------------------------------------------ rings
def ring_layers(conn, node_el, nq: int, rim: list[int], max_layers: int = MAX_LAYERS
                ) -> tuple[list[list[int]], list[set[int]]]:
    """(the full quad rings round the rim, innermost first, as element lists; the loops: loops[0] the rim, loops[k]
    the outer loop of ring k). Same rule as shell_ai_find.hole_rings: one quad per loop edge, two at every loop node,
    and a far loop of the same length."""
    loop = set(rim)
    seen_el: set[int] = set()
    seen_nodes = set(rim)
    layers: list[list[int]] = []
    loops: list[set[int]] = [set(rim)]
    for _ in range(max_layers):
        E = sorted({e for v in loop for e in node_el[v]} - seen_el)
        if not E or any(e >= nq for e in E) or len(E) != len(loop):
            break
        if any(sum(1 for e in E if v in conn[e]) != 2 for v in loop):
            break
        far = {w for e in E for w in conn[e]} - seen_nodes
        if len(far) != len(loop):
            break
        layers.append(E)
        loops.append(far)
        seen_el |= set(E)
        seen_nodes |= far
        loop = far
    return layers, loops


@dataclass
class WasherLook:
    hole: str
    rings: int
    size_ratio: float | None = None       # washer cell size over the first row outside the rings
    aspect: float | None = None           # mean washer cell aspect (>= 1)
    spokes: int = 0
    twisted: int = 0                      # spokes more than SPOKE_DEG off the rim's outward direction
    worst_spoke_deg: float = 0.0
    corners: list[int] = field(default_factory=list)       # the few forced odd nodes within one cell of the ring
    stray: list[int] = field(default_factory=list)         # other knots within SETTLE_ROWS rows outside the rings
    depth_spread: float | None = None     # (max - min) / median of the ring's width round the hole
    round_spread: float | None = None     # radius spread / mean of the ring's outer nodes (round holes only)
    layer_ratio: float | None = None      # two layers: the wider one's width over the narrower one's
    even_two: bool = False                # two EVEN concentric layers: one washer of two layers (allowed)
    layer_min: float | None = None        # two even layers: the thinner one's width over the panel's cell size
    one_aspect: float | None = None       # two even layers: the cell shape ONE ring as deep as both would give

    @property
    def two_needed(self) -> bool:
        """AILOOP-13, the founder's decision: two even layers are right only where one ring as deep could not be
        near square (unmeasured: not held against them)."""
        return self.one_aspect is None or self.one_aspect > WASHER_ASPECT
    transition: list[int] = field(default_factory=list)    # 2:1 cells within BAND_ROWS rows outside the rings
    ring_elements: list[list[int]] = field(default_factory=list)
    box_layer: list[int] = field(default_factory=list)     # the layer from the washer out to its box, if any
    band: list[int] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)         # extra_rings|washer|not_concentric|fanned_box|unsettled|transition
    asked: int = RINGS_WANTED

    def words(self) -> list[str]:
        out = []
        if "extra_rings" in self.flags and self.even_two:
            out.append(f"two layers round it where one ring would already be near square ({self.one_aspect:.1f}:1): "
                       "one ring is the default, two only where one cannot be near square")
        elif "extra_rings" in self.flags:
            out.append(f"{self.rings} rings round it where {self.asked} (the washer) is wanted: a stack of rings "
                       "looks skewed and out of proportion (too many rings)")
        if "washer" in self.flags:
            bits = []
            if self.size_ratio is not None and not WASHER_SIZE_LO <= self.size_ratio <= WASHER_SIZE_HI:
                bits.append(f"washer cells {self.size_ratio:.2f}x the size of the elements round them (aim "
                            f"{WASHER_SIZE_LO:g}-{WASHER_SIZE_HI:g}x)")
            if self.aspect is not None and self.aspect > WASHER_ASPECT:
                bits.append(f"washer cells {self.aspect:.1f}:1 long-to-short (aim near square, under "
                            f"{WASHER_ASPECT:g})")
            if self.layer_min is not None and self.layer_min < LAYER_MIN:
                bits.append(f"its two layers are thin, {self.layer_min:.2f}x the panel's cells round them (each "
                            f"layer at least {LAYER_MIN:g}x)")
            if self.twisted:
                bits.append(f"{self.twisted} of {self.spokes} spokes twisted up to {self.worst_spoke_deg:.0f} degrees "
                            "off straight out")
            out.append("washer out of proportion: " + "; ".join(bits))
        if "not_concentric" in self.flags:
            bits = []
            if self.depth_spread is not None and self.depth_spread > CONC_DEPTH:
                bits.append(f"its width varies by {100 * self.depth_spread:.0f}% round the hole (aim under "
                            f"{100 * CONC_DEPTH:.0f}%)")
            if self.round_spread is not None and self.round_spread > CONC_ROUND:
                bits.append(f"its outer edge is not a circle (radius spread {100 * self.round_spread:.0f}%)")
            out.append("washer not concentric: " + "; ".join(bits))
        if "fanned_box" in self.flags:
            out.append("the ring is fanned out to a square box (slivers at the sides, long diagonals at the "
                       "corners): the washer's outer edge should be a circle, the rows blending to it")
        if "unsettled" in self.flags:
            out.append(f"rows round the washer do not settle to a straight grid: {len(self.stray)} knot nodes "
                       f"within {SETTLE_ROWS} rows of it (besides a few forced right next to the ring)")
        if "transition" in self.flags:
            out.append(f"{len(self.transition)} 2:1 transition cells within {BAND_ROWS} rows of the washer")
        return out


def _gap(X, inner, outer) -> float:
    """Mean distance from each node of the outer loop to the nearest node of the inner loop (a layer's width)."""
    A, B = X[sorted(inner)], X[sorted(outer)]
    return float(np.mean(np.min(np.linalg.norm(B[:, None, :] - A[None, :, :], axis=2), axis=1)))


def _spread(X, nodes, centre) -> float:
    """Spread (std over mean) of the nodes' distances from the centre: 0 on a circle."""
    r = np.linalg.norm(X[sorted(nodes)] - np.asarray(centre, dtype=float), axis=1)
    return float(r.std() / max(float(r.mean()), 1e-300))


def washer_looks(X, N, conn, node_el, nq: int, holes, patch: np.ndarray, interior: np.ndarray,
                 irregular: np.ndarray, size: np.ndarray, asked: int | None = None) -> dict[str, WasherLook]:
    """hole label -> its WasherLook, for every hole (not slit) with at least one full ring."""
    want = asked if asked else RINGS_WANTED
    out: dict[str, WasherLook] = {}
    pre: dict[str, tuple] = {}
    all_corners: set[int] = set()
    for h in holes:
        if getattr(h, "kind", "hole") != "hole":
            continue
        layers, loops = ring_layers(conn, node_el, nq, list(h.nodes))
        if not layers:
            continue
        outer = loops[-1]
        c5 = sorted(v for v in outer if interior[v] and len(node_el[v]) == 5 and all(e < nq for e in node_el[v]))
        # (the last of two or more full layers whose outer loop has exactly four corners where five quads meet is
        # a layer fanned out from the ring to a square box - slivers at the sides, long diagonals at the corners)
        box_layer = (len(layers) >= 2 and len(c5) == 4
                     and _spread(X, loops[-1], h.centre) > _spread(X, loops[-2], h.centre) + CONC_ROUND)
        rings = layers[:-1] if box_layer else layers
        # the few odd nodes (three or five quads) forced within one cell of the ring are no knots
        near = {v for u in loops[len(rings)] for e in node_el[u] for v in conn[e]} - set().union(*loops[:len(rings)])
        odd = sorted(v for v in near if irregular[v] and interior[v] and len(node_el[v]) in (3, 5)
                     and all(e < nq for e in node_el[v]))
        corners = odd if len(odd) <= FORCED_MAX else []
        all_corners |= set(corners)
        pre[h.label] = (h, layers, loops, corners, rings, box_layer)
    for lab, (h, layers, loops, corners, rings, box_layer) in pre.items():
        w = WasherLook(hole=lab, rings=len(rings), corners=corners, asked=want,
                       ring_elements=[list(x) for x in rings], box_layer=list(layers[-1]) if box_layer else [])
        ring_set = {e for L in rings for e in L}
        rim_els = {e for v in h.nodes for e in node_el[v]}
        pats = {int(patch[e]) for e in rim_els}
        # the bands: BAND_ROWS (2:1 cells) and SETTLE_ROWS (knots) rows of the same face part(s) outside the rings
        band, settle = set(ring_set), set()
        for k in range(max(BAND_ROWS, SETTLE_ROWS)):
            band |= {f for e in list(band) for v in conn[e] for f in node_el[v] if int(patch[f]) in pats}
            if k + 1 == BAND_ROWS:
                settle = set(band)
        settle, band = band - ring_set, settle - ring_set
        w.band = sorted(settle)
        first_row = (list(w.box_layer) if box_layer else
                     sorted({e for v in loops[-1] for e in node_el[v]} - ring_set))
        r1 = layers[0]
        s_ring = float(np.median(size[r1]))
        if first_row:
            w.size_ratio = round(s_ring / max(float(np.median(size[first_row])), 1e-300), 3)
        # cell aspect: along the rim (edges on one loop) over across it (spokes)
        L0, L1 = loops[0], loops[1]
        asp = []
        spoke_of: dict[int, int] = {}
        for e in r1:
            c = conn[e]
            along, across = [], []
            for k in range(4):
                a, b = c[k], c[(k + 1) % 4]
                d = float(np.linalg.norm(X[a] - X[b]))
                if (a in L0 and b in L0) or (a in L1 and b in L1):
                    along.append(d)
                else:
                    across.append(d)
                    if a in L0 and b in L1:
                        spoke_of[a] = b
                    elif b in L0 and a in L1:
                        spoke_of[b] = a
            if along and across:
                t, r = float(np.mean(along)), float(np.mean(across))
                asp.append(max(t, r) / max(min(t, r), 1e-300))
        if asp:
            w.aspect = round(float(np.mean(asp)), 3)
        # spokes against the rim's outward direction, in the surface
        rim = list(h.nodes)
        ctr = np.asarray(h.centre, dtype=float)
        worst, bad_n = 0.0, 0
        for i, v in enumerate(rim):
            if v not in spoke_of:
                continue
            n = _unit(np.sum(N[node_el[v]], axis=0))
            t = X[rim[(i + 1) % len(rim)]] - X[rim[i - 1]]
            o = _unit(np.cross(t, n))
            if float(o @ (X[v] - ctr)) < 0:
                o = -o
            s = X[spoke_of[v]] - X[v]
            s = _unit(s - (s @ n) * n)
            deg = math.degrees(math.acos(max(-1.0, min(1.0, float(s @ o)))))
            worst = max(worst, deg)
            bad_n += deg > SPOKE_DEG
        w.spokes, w.twisted, w.worst_spoke_deg = len(spoke_of), int(bad_n), round(worst, 1)
        # concentric: an even width round the hole and, round a round hole, the outer nodes on a circle
        if len(spoke_of) >= 3:
            dep = np.array([np.linalg.norm(X[b] - X[a]) for a, b in spoke_of.items()])
            w.depth_spread = round(float((dep.max() - dep.min()) / max(float(np.median(dep)), 1e-300)), 3)
            rr = np.linalg.norm(X[rim] - ctr, axis=1)
            if float(rr.std() / max(rr.mean(), 1e-300)) < 0.05:
                ro = np.linalg.norm(X[sorted(loops[1])] - ctr, axis=1)
                w.round_spread = round(float(ro.std() / max(ro.mean(), 1e-300)), 3)
        if w.twisted < max(2, SPOKE_SHARE * max(w.spokes, 1)):
            w.twisted = 0
        # stray knots in the settle band and 2:1 cells in the band (nodes inside the face part only: a face edge
        # may turn)
        inner = set().union(*loops[:len(rings)])
        band_nodes = {v for e in settle for v in conn[e]} | loops[len(rings)]
        stray = sorted(v for v in band_nodes - inner
                       if irregular[v] and v not in all_corners and all(int(patch[e]) in pats for e in node_el[v]))
        w.stray = stray
        stray3 = {v for v in stray if len(node_el[v]) == 3}
        zone = band                          # (the washer against the rows round it is the size ratio's job)
        trans = set()
        for e in band:
            if any(v in stray3 for v in conn[e]):
                trans.add(e)
                continue
            for v in conn[e]:
                for f in node_el[v]:
                    if f != e and f in zone and len(set(conn[e]) & set(conn[f])) == 2:
                        r = max(size[e], size[f]) / max(min(size[e], size[f]), 1e-300)
                        if r >= TRANSITION_JUMP:
                            trans.add(e)
        w.transition = sorted(trans)
        # two EVEN concentric layers (about the same width) are one washer of two layers - right only where one ring
        # as deep could not be near square (the founder, 2026-12-10); its proportion is that of the two together
        if len(rings) == 2 and not asked:
            d0, d1 = _gap(X, loops[0], loops[1]), _gap(X, loops[1], loops[2])
            w.layer_ratio = round(max(d0, d1) / max(min(d0, d1), 1e-300), 3)
            if w.layer_ratio <= EVEN_LAYERS:
                w.even_two = True
                L1s = loops[1]
                t1 = [float(np.linalg.norm(X[a] - X[b])) for e in layers[0] for a, b in
                      zip(conn[e], list(conn[e][1:]) + [conn[e][0]], strict=True) if a in L1s and b in L1s]
                if t1:
                    t, across = float(np.mean(t1)), d0 + d1
                    # (thin layers read as one washer, thick ones each on its own: the nearer to square)
                    one = max(t, across) / max(min(t, across), 1e-300)
                    w.one_aspect = round(one, 3)
                    w.aspect = round(min(w.aspect or 1e9, one), 3)
                    if first_row:
                        w.size_ratio = round(math.sqrt(t * across) / max(float(np.median(size[first_row])), 1e-300),
                                             3)
                if first_row:
                    w.layer_min = round(min(d0, d1) / max(float(np.median(size[first_row])), 1e-300), 3)
        if w.rings > want and not (w.even_two and w.two_needed):
            w.flags.append("extra_rings")
        if ((w.size_ratio is not None and not WASHER_SIZE_LO <= w.size_ratio <= WASHER_SIZE_HI)
                or (w.aspect is not None and w.aspect > WASHER_ASPECT) or w.twisted
                or (w.layer_min is not None and w.layer_min < LAYER_MIN)):
            w.flags.append("washer")
        if ((w.depth_spread is not None and w.depth_spread > CONC_DEPTH)
                or (w.round_spread is not None and w.round_spread > CONC_ROUND)):
            w.flags.append("not_concentric")
        if box_layer:
            w.flags.append("fanned_box")
        if w.stray:
            w.flags.append("unsettled")
        if w.transition:
            w.flags.append("transition")
        out[lab] = w
    return out


def washer_tints(w: WasherLook, conn, node_el) -> dict[str, list[int]]:
    t: dict[str, list[int]] = {}
    if "extra_rings" in w.flags:
        t["extra_rings"] = sorted(e for L in w.ring_elements[1:] for e in L)
    if "washer" in w.flags and w.ring_elements:
        t["washer"] = list(w.ring_elements[0])
    if "not_concentric" in w.flags and w.ring_elements:
        t["not_concentric"] = list(w.ring_elements[0])
    if "fanned_box" in w.flags:
        t["fanned_box"] = list(w.box_layer)
    if "unsettled" in w.flags:
        bs = set(w.band)                     # (the rings keep their own tints)
        t["unsettled"] = sorted({e for v in w.stray for e in node_el[v] if e in bs})
    if "transition" in w.flags:
        t["transition"] = list(w.transition)
    return t


# ------------------------------------------------------------------------------------------------ panels
def node_turns(X, conn, node_el, N, nodes) -> dict[int, float]:
    """node -> the mean turn (degrees, in the surface's tangent plane) of the two row lines through it, for regular
    nodes (four quads round it)."""
    out: dict[int, float] = {}
    for v in nodes:
        els = node_el[v]
        pairs = []
        for e in els:
            c = conn[e]
            k = c.index(v)
            pairs.append((c[k - 1], c[(k + 1) % 4]))
        nbrs = sorted({w for p in pairs for w in p})
        if len(nbrs) != 4:
            continue
        n = _unit(np.sum(N[els], axis=0))
        turns, used = [], set()
        for a in nbrs:
            if a in used:
                continue
            share = {w for p in pairs if a in p for w in p if w != a}
            opp = [w for w in nbrs if w != a and w not in share]
            if len(opp) != 1:
                continue
            used |= {a, opp[0]}
            d1, d2 = X[a] - X[v], X[opp[0]] - X[v]
            d1, d2 = d1 - (d1 @ n) * n, d2 - (d2 @ n) * n
            c = float(d1 @ d2) / max(float(np.linalg.norm(d1) * np.linalg.norm(d2)), 1e-300)
            turns.append(180.0 - math.degrees(math.acos(max(-1.0, min(1.0, c)))))
        if turns:
            out[int(v)] = float(np.mean(turns))
    return out


@dataclass
class PanelLook:
    patch: int
    face: str
    elements: list[int]
    inside_nodes: int = 0
    regular_share: float = 1.0
    aspect_p90: float | None = None       # None on a strip (a fillet, a land): long cells are right there
    jump_share: float = 0.0               # share of neighbour pairs over PANEL_JUMP
    worst_jump: float = 1.0
    turn_mean_deg: float = 0.0
    trias: int = 0
    holes: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)        # irregular | stretched | size_jump | bent_rows
    tints: dict[str, list[int]] = field(default_factory=dict)
    strip: bool = False
    stray: list[int] = field(default_factory=list)        # the irregular inside nodes counted against it

    @property
    def flagged(self) -> bool:
        return bool(self.flags)

    def words(self) -> list[str]:
        out = [f"Panel figures: {100 * self.regular_share:.0f}% of its {self.inside_nodes} inside nodes regular "
               f"(four quads; aim {100 * PANEL_REGULAR:.0f}%+ - a panel sectioned into rectangles is ~100%)"
               + ("" if self.aspect_p90 is None else
                  f"; cell aspect {self.aspect_p90:.1f}:1 at the 90th percentile (aim under {PANEL_ASPECT_P90:g})")
               + f"; {100 * self.jump_share:.0f}% of neighbours differ in size by over {PANEL_JUMP:g}x (worst "
               f"{self.worst_jump:.1f}x; aim under {100 * PANEL_JUMP_SHARE:.0f}%); rows turn {self.turn_mean_deg:.0f}"
               f" degrees per node on average (aim under {PANEL_TURN_DEG:g})"
               + (f"; {self.trias} triangles" if self.trias else "") + "."]
        if self.flags:
            what = {"irregular": "too few regular nodes (paved, not rows)",
                    "stretched": "stretched / squeezed cells", "size_jump": "uneven cell sizes",
                    "bent_rows": "wandering rows"}
            out.append("PANEL NOT LAID AS ROWS: " + ", ".join(what[f] for f in self.flags) + ". It should be "
                       "sectioned into rectangles (one concentric washer round each hole, lines from it straight to "
                       "the panel's edges, four-sided pieces) and every piece filled with straight rows.")
        return out


def panel_looks(X, N, conn, node_el, nq: int, patch: np.ndarray, labels, interior: np.ndarray,
                irregular: np.ndarray, size: np.ndarray, aspect: np.ndarray | None, edges, holes,
                washers: dict[str, WasherLook], med: float, shape: dict) -> list[PanelLook]:
    """Every face part of at least PANEL_MIN_ELEMENTS elements, judged as a panel."""
    corners = {v for w in washers.values() for v in w.corners}
    loop_nodes: set[int] = set()
    for w in washers.values():
        for L in w.ring_elements:
            loop_nodes |= {v for e in L for v in conn[e]}
    rim_of = {v: h.label for h in holes for v in h.nodes}
    pairs: dict[int, list[float]] = {}
    pair_els: dict[int, set[int]] = {}
    for es in edges.values():
        if len(es) == 2 and int(patch[es[0]]) == int(patch[es[1]]):
            a, b = es
            r = max(size[a], size[b]) / max(min(size[a], size[b]), 1e-300)
            p = int(patch[a])
            pairs.setdefault(p, []).append(float(r))
            if r > PANEL_JUMP:
                pair_els.setdefault(p, set()).update((a, b))
    out: list[PanelLook] = []
    members_of: dict[int, list[int]] = {}
    for e, p in enumerate(patch.tolist()):
        members_of.setdefault(int(p), []).append(e)
    for p in sorted(members_of):
        els = members_of[p]
        if len(els) < PANEL_MIN_ELEMENTS or p < 0:
            continue
        pl = PanelLook(patch=p, face=str(labels[els[0]]) if labels is not None else "", elements=els)
        pl.trias = sum(1 for e in els if e >= nq)
        nodes = sorted({v for e in els for v in conn[e]})
        inside = [v for v in nodes if interior[v] and all(int(patch[f]) == p for f in node_el[v])
                  and v not in corners]
        pl.inside_nodes = len(inside)
        stray = [v for v in inside if irregular[v]]
        pl.stray = stray
        pl.regular_share = round(1.0 - len(stray) / len(inside), 4) if inside else 1.0
        area, per = shape.get(p, (0.0, 0.0))
        width = area / max(per / 2.0, 1e-300)
        pl.strip = width <= 4.0 * med
        q = [e for e in els if e < nq]
        if aspect is not None and q and not pl.strip:
            pl.aspect_p90 = round(float(np.percentile(aspect[q], 90)), 3)
        rs = pairs.get(p, [])
        if rs:
            pl.jump_share = round(float(np.mean(np.asarray(rs) > PANEL_JUMP)), 4)
            pl.worst_jump = round(float(max(rs)), 3)
        reg = [v for v in inside if not irregular[v] and v not in loop_nodes]
        turns = node_turns(X, conn, node_el, N, reg)
        if turns:
            pl.turn_mean_deg = round(float(np.mean(list(turns.values()))), 2)
        pl.holes = sorted({rim_of[v] for v in nodes if v in rim_of}, key=lambda s: (s[0], int(s[1:])))
        if inside and len(inside) >= 8 and pl.regular_share < PANEL_REGULAR:
            pl.flags.append("irregular")
            pl.tints["unsettled"] = sorted({e for v in stray for e in node_el[v]})
        if pl.aspect_p90 is not None and pl.aspect_p90 > PANEL_ASPECT_P90:
            pl.flags.append("stretched")
            pl.tints["stretched"] = sorted(e for e in q if aspect[e] > PANEL_ASPECT_P90)
        if pl.jump_share > PANEL_JUMP_SHARE:
            pl.flags.append("size_jump")
            pl.tints["size_jump"] = sorted(pair_els.get(p, set()))
        if pl.turn_mean_deg > PANEL_TURN_DEG and not pl.strip:
            pl.flags.append("bent_rows")
            pl.tints["bent_rows"] = sorted({e for v, d in turns.items() if d > 2 * PANEL_TURN_DEG
                                            for e in node_el[v]})
        out.append(pl)
    return out
