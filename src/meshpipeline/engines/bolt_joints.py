# Responsibility: Find the BOLT JOINTS of an assembly and its BOLT CIRCLES from the CAD alone: coaxial holes in two
# bodies whose hole ends meet (a clearance hole through one plate, a tapped hole in the next plate's edge or face),
# fastener bodies sitting in such holes (removed and replaced by the joint), and rings of free holes on one body (a
# bolt-circle interface). Also the joint's default stiffness and its spider-node pick on a mesh.
# Boundaries: pure over the holes it is handed (engines/plate_prism.holes_of reads them) and numpy meshes; no files.
# Collaborates with: engines/plate_prism.py (holes), engines/model_deck.py (spiders, CBUSH, constraints).
"""BOLT JOINTS.

A JOINT is two holes in two bodies whose axes are one line (parallel within JOINT_ANGLE, apart by under
JOINT_OFFSET) and whose extents along it meet (end to end within JOINT_GAP). Its CONTACT POINT is where they meet,
on the axis: both spider centres sit there, so the CBUSH between them has zero length and its own axes (a CORD2R
with x along the bolt) carry the axial force, the two shears, the torsion and the two bending moments.

A FASTENER BODY is a small body made of convex cylinders along one axis that runs through holes of two or more
other bodies: it is left out of the mesh and its joint is made between the two outermost bodies it joins.

A BOLT CIRCLE is a ring of at least CIRCLE_MIN free holes (in no joint) of one radius on one body, their axes
parallel and their centres on a circle within CIRCLE_TOL of its radius.

DEFAULT STIFFNESS, an aluminium plate joint with an M5-M8 steel bolt (M6 values; N/mm, N.mm/rad):
- K1 axial 2.0e5: the bolt's resilience, VDI 2230 Part 1 (2015) section 5.1.1: k = E_s A_s / l_k with E_s 205 GPa,
  A_s 20.1 mm2 (M6 stress area, ISO 898-1) and l_k ~ 20 mm clamped length (two 10 mm plates).
- K2, K3 shear 7.0e4: Huth's fastener flexibility, H. Huth, "Influence of fastener flexibility on the prediction of
  load transfer and fatigue life for multiple-row joints", ASTM STP 927 (1986): C = ((t1+t2)/2d)^(2/3) (3/n)
  [1/(t1 E1) + 1/(n t2 E2) + 1/(2 t1 E3) + 1/(2 n t2 E3)], bolted metallic, single shear (n = 1), t1 = t2 = 10 mm,
  d = 6 mm, E1 = E2 = 70 GPa, E3 = 205 GPa: C = 1.4e-5 mm/N.
- K4 torsion 1.0e6 and K5, K6 bending 5.0e6: the clamped joint's rotation, estimated as K1 x r^2 with r = 5 mm (the
  M6 head's bearing radius) - an engineering estimate, not a handbook value; ECSS-E-HB-32-23A (Threaded fasteners
  handbook, 2010) section 8 models a joint as such a spring and asks for the stiffness to be correlated by test.
Values from the spec replace any of these.

NOTE-spec12: each joint's default is these formulas for ITS OWN bolt and plates (joint_stiffness): the bolt size read
from the larger hole of the pair (the clearance hole: ISO 273 medium series, the nearest size whose clearance fits),
its stress area (ISO 898-1), the clamped length = the two holes' lengths, the plates' own Young's moduli, a steel bolt
(E 205 GPa); torsion as 0.2 x K1 r^2 (the M6 ratio above), r = 0.8 d. The M6 table above is what a joint whose size
cannot be read gets.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

#: axes parallel within this angle (radians, as 1 - cos) and apart by under JOINT_OFFSET mm
JOINT_ANGLE = 1e-6
JOINT_OFFSET = 0.05
#: hole ends meet within this gap (mm) along the axis
JOINT_GAP = 0.5
#: a bolt hole is at most this radius (mm): M24 clearance
BOLT_RADIUS_MAX = 13.0
#: a bolt circle has at least this many holes, their centres within this share of its radius of the circle
CIRCLE_MIN = 6
CIRCLE_TOL = 0.01
#: the default joint stiffness (see the module text for the sources): K1 axial, K2/K3 shear, K4 torsion, K5/K6 bending
DEFAULT_STIFFNESS = {"K1": 2.0e5, "K2": 7.0e4, "K3": 7.0e4, "K4": 1.0e6, "K5": 5.0e6, "K6": 5.0e6}
STIFFNESS_SOURCE = ("default aluminium M5-M8 joint (M6): axial VDI 2230-1:2015 5.1.1, shear Huth ASTM STP 927 "
                    "(1986), rotation K1 x r_head^2 estimate (ECSS-E-HB-32-23A sec. 8: correlate by test)")
#: ISO metric bolt size d (mm) -> (ISO 273 medium clearance hole mm, ISO 898-1 stress area mm2)
BOLT_SIZES = {3: (3.4, 5.03), 4: (4.5, 8.78), 5: (5.5, 14.2), 6: (6.6, 20.1), 8: (9.0, 36.6), 10: (11.0, 58.0),
              12: (13.5, 84.3), 14: (15.5, 115.0), 16: (17.5, 157.0), 20: (22.0, 245.0), 24: (26.0, 353.0)}
#: a steel bolt's Young's modulus (MPa)
BOLT_E = 205000.0
#: torsion over the bending stiffness of a clamped joint (the M6 default's ratio, 1.0e6 / 5.0e6)
TORSION_SHARE = 0.2


def bolt_size(hole_diameter: float) -> int | None:
    """The ISO metric size a hole of this diameter takes: the largest whose medium clearance hole fits it (within
    0.05 mm); a hole smaller than M3's clearance but at least M3's own diameter (a tapped hole) is M3. None outside."""
    d = float(hole_diameter)
    fits = [s for s, (clear, _a) in BOLT_SIZES.items() if clear <= d + 0.05]
    if fits:
        return max(fits) if d <= BOLT_SIZES[max(fits)][0] * 1.5 else None
    return 3 if d >= 2.5 else None


def joint_stiffness(hole_diameter: float, t1: float, t2: float, e1: float, e2: float) -> tuple[dict[str, float], str]:
    """NOTE-spec12: a joint's six default stiffnesses (N/mm, N.mm/rad) from its own bolt and plates (module text),
    and where they came from in plain words. Units: mm, MPa."""
    size = bolt_size(hole_diameter)
    if size is None:
        return dict(DEFAULT_STIFFNESS), STIFFNESS_SOURCE
    d, a_s = float(size), BOLT_SIZES[size][1]
    t1, t2 = max(float(t1), 0.5), max(float(t2), 0.5)
    k1 = BOLT_E * a_s / max(t1 + t2, d)
    c = ((t1 + t2) / (2 * d)) ** (2.0 / 3.0) * 3.0 * (1 / (t1 * e1) + 1 / (t2 * e2) + 1 / (2 * t1 * BOLT_E)
                                                       + 1 / (2 * t2 * BOLT_E))
    r = 0.8 * d
    k = {"K1": k1, "K2": 1 / c, "K3": 1 / c, "K4": TORSION_SHARE * k1 * r * r, "K5": k1 * r * r, "K6": k1 * r * r}
    k = {key: float(f"{v:.4g}") for key, v in k.items()}
    return k, (f"default for an M{size} steel bolt through {t1:g} + {t2:g} mm: axial VDI 2230-1 5.1.1, shear Huth "
               "(ASTM STP 927), rotation K1 r^2 estimate - replace with your test values")


@dataclass
class BodyHole:
    body: str
    centre: np.ndarray
    axis: np.ndarray
    radius: float
    lo: float              # its extent along `axis` from `centre`
    hi: float
    through: bool = False

    def at(self, t: float) -> np.ndarray:
        return self.centre + self.axis * t


@dataclass
class Joint:
    a: BodyHole
    b: BodyHole
    point: np.ndarray       # the contact point on the axis
    axis: np.ndarray        # unit, from a towards b
    kind: str = "holes"     # holes | fastener
    fastener: str | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class BoltCircle:
    body: str
    centre: np.ndarray
    axis: np.ndarray
    radius: float
    holes: list[BodyHole]
    residual: float

    @property
    def name(self) -> str:
        return f"{self.body}.bolt_circle"


def merge_holes(body: str, holes) -> list[BodyHole]:
    """One BodyHole per hole: cylinder faces of one radius on one axis line whose extents touch are one hole (a hole
    drawn as two half faces, or cut by a pocket)."""
    out: list[BodyHole] = []
    for h in sorted(holes, key=lambda h: (round(h.radius, 6), tuple(np.round(h.centre, 4)))):
        ax = h.axis / np.linalg.norm(h.axis)
        k = int(np.argmax(np.abs(ax)))
        if ax[k] < 0:
            ax = -ax
        lo, hi = h.ends
        c = h.centre
        for o in out:
            if abs(o.radius - h.radius) > 1e-6 * max(1.0, h.radius) or abs(abs(float(o.axis @ ax)) - 1) > 1e-9:
                continue
            d = c - o.centre
            off = d - (d @ o.axis) * o.axis
            if np.linalg.norm(off) > 1e-4:
                continue
            t = float(d @ o.axis)
            a, b = t + lo * float(ax @ o.axis), t + hi * float(ax @ o.axis)
            a, b = min(a, b), max(a, b)
            if a <= o.hi + 1e-6 and b >= o.lo - 1e-6:
                o.lo, o.hi = min(o.lo, a), max(o.hi, b)
                o.through = o.through or bool(getattr(h, "through", False))
                break
        else:
            out.append(BodyHole(body=body, centre=c.copy(), axis=ax, radius=float(h.radius), lo=float(lo),
                                hi=float(hi), through=bool(getattr(h, "through", False))))
    for o in out:                                    # recentre each on the middle of its extent
        m = (o.lo + o.hi) / 2
        o.centre = o.centre + o.axis * m
        o.lo, o.hi = o.lo - m, o.hi - m
    return out


def _meet(a: BodyHole, b: BodyHole) -> tuple[np.ndarray, np.ndarray] | None:
    """The contact point and the axis (from a towards b) when a and b are one bolt's two holes; else None."""
    if abs(abs(float(a.axis @ b.axis)) - 1.0) > JOINT_ANGLE:
        return None
    d = b.centre - a.centre
    off = d - (d @ a.axis) * a.axis
    if np.linalg.norm(off) > JOINT_OFFSET:
        return None
    t = float(d @ a.axis)
    s = float(b.axis @ a.axis)
    b_lo, b_hi = sorted((t + b.lo * s, t + b.hi * s))
    if b_lo >= a.hi - 1e-6 and b_lo - a.hi <= JOINT_GAP:
        return a.at((a.hi + b_lo) / 2), a.axis.copy()
    if a.lo >= b_hi - 1e-6 and a.lo - b_hi <= JOINT_GAP:
        return a.at((a.lo + b_hi) / 2), -a.axis
    return None


def find_joints(holes: dict[str, list[BodyHole]], *, pairs: set[frozenset] | None = None) -> list[Joint]:
    """Every bolt joint between two bodies' holes (`pairs`: only these body pairs, when given)."""
    names = sorted(holes)
    out: list[Joint] = []
    for i, na in enumerate(names):
        for nb in names[i + 1:]:
            if pairs is not None and frozenset((na, nb)) not in pairs:
                continue
            for ha in holes[na]:
                if ha.radius > BOLT_RADIUS_MAX:
                    continue
                for hb in holes[nb]:
                    if hb.radius > BOLT_RADIUS_MAX:
                        continue
                    got = _meet(ha, hb)
                    if got is not None:
                        out.append(Joint(a=ha, b=hb, point=got[0], axis=got[1]))
    return out


def fastener_axis(cyls) -> tuple[np.ndarray, np.ndarray, float] | None:
    """A fastener body's axis (a point, unit axis, its largest shank radius) when every cylinder face of it is convex
    and on one axis line; else None. `cyls`: (centre, axis, radius, convex) per cylinder face."""
    conv = [c for c in cyls if c[3]]
    if not conv:
        return None
    p0, a0 = conv[0][0], conv[0][1] / np.linalg.norm(conv[0][1])
    for p, a, _r, _cv in conv:
        if abs(abs(float(a @ a0)) - 1) > JOINT_ANGLE:
            return None
        d = p - p0
        if np.linalg.norm(d - (d @ a0) * a0) > JOINT_OFFSET:
            return None
    return p0, a0, min(c[2] for c in conv)


def fastener_joints(fasteners: dict[str, tuple[np.ndarray, np.ndarray, float]],
                    holes: dict[str, list[BodyHole]]) -> tuple[list[Joint], list[str]]:
    """Joints made by fastener bodies: each fastener's axis through holes of other bodies; the joint is made between
    the two bodies whose holes are its outermost along the axis. Returns the joints and the fasteners used."""
    out, used = [], []
    for name, (p, a, r) in sorted(fasteners.items()):
        hits = []
        for body, hs in holes.items():
            if body == name:
                continue
            for h in hs:
                if h.radius < r - 1e-6 or abs(abs(float(h.axis @ a)) - 1) > JOINT_ANGLE:
                    continue
                d = h.centre - p
                if np.linalg.norm(d - (d @ a) * a) > JOINT_OFFSET + h.radius - r + 1e-6:
                    continue
                hits.append((float(d @ a), h))
        bodies = {h.body for _t, h in hits}
        if len(bodies) < 2:
            continue
        hits.sort(key=lambda x: x[0])
        first, last = hits[0][1], hits[-1][1]
        if first.body == last.body:
            others = [h for _t, h in hits if h.body != first.body]
            last = others[-1]
        t_a = float((first.centre - p) @ a) + first.hi * float(first.axis @ a)
        t_b = float((last.centre - p) @ a) + last.lo * float(last.axis @ a)
        pt = p + a * (t_a + t_b) / 2
        out.append(Joint(a=first, b=last, point=pt, axis=a / np.linalg.norm(a), kind="fastener", fastener=name,
                         notes=[f"fastener body {name} left out and replaced by the joint"]))
        used.append(name)
    return out, used


def fit_circle(pts2: np.ndarray) -> tuple[np.ndarray, float, float]:
    """Least-squares circle through 2D points: centre, radius, the largest distance off it."""
    x, y = pts2[:, 0], pts2[:, 1]
    A = np.c_[2 * x, 2 * y, np.ones(len(x))]
    b = x * x + y * y
    (cx, cy, c), *_ = np.linalg.lstsq(A, b, rcond=None)
    r = float(np.sqrt(max(c + cx * cx + cy * cy, 0.0)))
    res = float(np.abs(np.hypot(x - cx, y - cy) - r).max())
    return np.array([cx, cy]), r, res


def bolt_circles(holes: dict[str, list[BodyHole]], joints: list[Joint]) -> list[BoltCircle]:
    """Rings of free holes on one body (see the module text)."""
    in_joint = {id(j.a) for j in joints} | {id(j.b) for j in joints}
    out = []
    for body, hs in sorted(holes.items()):
        free = [h for h in hs if id(h) not in in_joint and h.radius <= BOLT_RADIUS_MAX]
        groups: dict[tuple, list[BodyHole]] = {}
        for h in free:
            key = (round(h.radius, 3), tuple(np.round(h.axis, 6)))
            groups.setdefault(key, []).append(h)
        for (_r, ax), g in sorted(groups.items()):
            if len(g) < CIRCLE_MIN:
                continue
            ax = np.array(ax, float)
            e1 = np.eye(3)[int(np.argmin(np.abs(ax)))]
            e1 = e1 - (e1 @ ax) * ax
            e1 /= np.linalg.norm(e1)
            e2 = np.cross(ax, e1)
            p2 = np.array([[h.centre @ e1, h.centre @ e2] for h in g])
            c2, r, res = fit_circle(p2)
            if r <= 0 or res > CIRCLE_TOL * r:
                continue
            h_along = float(np.mean([h.centre @ ax for h in g]))
            centre = e1 * c2[0] + e2 * c2[1] + ax * h_along
            out.append(BoltCircle(body=body, centre=centre, axis=ax, radius=r, holes=g, residual=res))
    return out


def stiffness(spec_value, default: tuple[dict[str, float], str] | None = None) -> tuple[dict[str, float], str]:
    """The joint's six stiffnesses: the defaults (`default`: the joint's own, joint_stiffness; else the M6 table) with
    the spec's values over them, and where they came from."""
    base, source = default if default is not None else (DEFAULT_STIFFNESS, STIFFNESS_SOURCE)
    k = dict(base)
    if isinstance(spec_value, dict):
        got = {str(a).upper(): float(v) for a, v in spec_value.items() if str(a).upper() in k}
        k.update(got)
        return k, ("from the spec" if len(got) == 6 else f"from the spec ({', '.join(sorted(got))}); the rest "
                   + source) if got else source
    if isinstance(spec_value, (list, tuple)) and len(spec_value) == 6:
        return {f"K{i + 1}": float(v) for i, v in enumerate(spec_value)}, "from the spec"
    if isinstance(spec_value, (int, float)):
        k["K1"] = float(spec_value)
        return k, "K1 from the spec; the rest " + source
    return k, source


def bolt_frame(axis: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A right-handed frame with x along the bolt: (x, y, z)."""
    x = axis / np.linalg.norm(axis)
    a = np.eye(3)[int(np.argmin(np.abs(x)))]
    y = a - (a @ x) * x
    y /= np.linalg.norm(y)
    return x, y, np.cross(x, y)


def rim_nodes(xyz: np.ndarray, hole: BodyHole, plane_t: float | None, *, tol: float) -> np.ndarray:
    """Nodes of a mesh on the hole's wall (distance to the axis = its radius, within tol), and, when `plane_t` is
    given, on the plane square to the axis at that axis parameter (within tol): the hole's rim there."""
    d = xyz - hole.centre
    t = d @ hole.axis
    radial = np.linalg.norm(d - np.outer(t, hole.axis), axis=1)
    on = np.abs(radial - hole.radius) <= tol
    if plane_t is not None:
        on &= np.abs(t - plane_t) <= tol
    else:
        on &= (t >= hole.lo - tol) & (t <= hole.hi + tol)
    return np.flatnonzero(on)


def near_segment(xyz: np.ndarray, p0: np.ndarray, p1: np.ndarray, reach: float) -> np.ndarray:
    """Nodes within `reach` of the segment p0-p1."""
    v = p1 - p0
    ln = float(v @ v)
    t = np.clip(((xyz - p0) @ v) / ln, 0.0, 1.0) if ln > 0 else np.zeros(len(xyz))
    d = np.linalg.norm(xyz - (p0 + np.outer(t, v)), axis=1)
    return np.flatnonzero(d <= reach)


def spread(xyz: np.ndarray) -> bool:
    """Whether the points span a plane or more (not one point, not one line): a spider on them holds rotation."""
    if len(xyz) < 3:
        return False
    c = xyz - xyz.mean(axis=0)
    s = np.linalg.svd(c, compute_uv=False)
    return bool(s[1] > 1e-6 * max(s[0], 1e-12))


__all__ = ["BOLT_RADIUS_MAX", "DEFAULT_STIFFNESS", "STIFFNESS_SOURCE", "BodyHole", "BoltCircle", "Joint",
           "bolt_circles", "bolt_frame", "fastener_axis", "fastener_joints", "find_joints", "fit_circle",
           "merge_holes", "near_segment", "rim_nodes", "spread", "stiffness"]
