# Responsibility: Judge whether a size (the run's geometry, the delivered mesh's wall) is the size the user confirmed.
# Boundaries: pure arithmetic on three sides in millimetres; it reads no file and stores nothing.
# Collaborates with: application/true_size.py (before meshing), pipeline/executor.py (the delivered mesh).
from __future__ import annotations

from dataclasses import dataclass

#: UNIT-7: the delivered mesh is the size the intake confirmed, on every route
RULE = "UNIT-7"

#: the units a file or a person can name, in metres: every factor between two of them is "a plain unit factor"
_UNIT_SCALES = {"m": 1.0, "cm": 0.01, "mm": 0.001, "um": 1e-6, "in": 0.0254, "ft": 0.3048}
PLAIN_FACTORS: tuple[float, ...] = tuple(sorted({a / b for a in _UNIT_SCALES.values()
                                                for b in _UNIT_SCALES.values() if a != b}))
#: how far a ratio may sit from a plain factor and still be read as one (a wrap or a layer stack moves the wall a bit)
FACTOR_TOL = 0.06
#: the delivered wall's longest side over the confirmed one, inside which the mesh IS the part: a wrap rounds sharp
#: edges in, layers and a snapped wall move it out by a cell or two, never by a quarter of the part
MATCH_BAND = (0.8, 1.25)
#: outside this band a size that is no plain unit factor is not the part: the run stops and names both sizes
STOP_BAND = (0.5, 2.0)
#: an internal flow's mesh is the passage, which may be much smaller than its part; only a plain unit factor at least
#: this large below the part is read as one there
INSIDE_MIN_FACTOR = 9.5


def plain_factor(ratio: float) -> float | None:
    """The plain unit factor `ratio` is (25.4, 1/1000, 12 ...), or None."""
    try:
        r = float(ratio)
    except (TypeError, ValueError):
        return None
    if not r > 0:
        return None
    for f in PLAIN_FACTORS:
        if abs(r / f - 1.0) <= FACTOR_TOL:
            return f
    return None


def _sides(v) -> tuple[float, float, float] | None:
    try:
        s = tuple(abs(float(x)) for x in v)
    except (TypeError, ValueError):
        return None
    return s if len(s) == 3 and max(s) > 0 else None  # type: ignore[return-value]


def mm_words(sides) -> str:
    """'1,200 x 1,350 x 110 mm' (whole millimetres from 10 mm, three figures under)."""
    def one(v: float) -> str:
        return f"{v:,.0f}" if v >= 10 else f"{v:.3g}"
    s = _sides(sides) or (0.0, 0.0, 0.0)
    return " x ".join(one(v) for v in s) + " mm"


@dataclass(frozen=True)
class SizeVerdict:
    #: "match" | "unit_factor" (off by a plain unit factor) | "near" (off, said beside the delivery) |
    #: "mismatch" (not the part: stop) | "unmeasured"
    status: str
    confirmed_mm: tuple = ()
    measured_mm: tuple = ()
    ratio: float | None = None
    factor: float | None = None

    @property
    def flat_mid_surface(self) -> bool:
        """The mesh is a flat sheet on the part's mid-surface: its thinnest side is under a hundredth of the part's
        thinnest side (or a micrometre) while the part has a real thickness."""
        c, m = sorted(self.confirmed_mm or ()), sorted(self.measured_mm or ())
        if len(c) != 3 or len(m) != 3 or c[0] <= 0:
            return False
        return m[0] < max(0.01 * c[0], 1e-3)

    @property
    def wrong(self) -> bool:
        return self.status in ("unit_factor", "mismatch")

    def words(self, measured_as: str = "the mesh") -> str:
        """'Your part: 1,200 x 1,350 x 110 mm; the mesh: 1,201 x 1,352 x 128 mm.' A shell mesh on the part's
        mid-surface is flat - its thin side measures 0 - so it is not set beside the part ("the mesh wall: 0 x 508 x
        1,219 mm" read as a broken mesh, c5 10 Dec): the part's own size, with its real thickness, is said alone."""
        parts = []
        if self.confirmed_mm:
            parts.append(f"Your part: {mm_words(self.confirmed_mm)}")
        if self.measured_mm and not self.flat_mid_surface:
            parts.append(f"{measured_as}: {mm_words(self.measured_mm)}")
        if not parts:
            return ""
        said = "; ".join(parts)
        return said[0].upper() + said[1:] + "."

    def as_dict(self) -> dict:
        return {"rule": RULE, "status": self.status, "confirmed_mm": list(self.confirmed_mm),
                "measured_mm": list(self.measured_mm), "ratio": self.ratio, "factor": self.factor}


def judge(confirmed_mm, measured_mm, *, inside: bool = False) -> SizeVerdict:
    """Whether `measured_mm` (three sides) is the part the user confirmed at `confirmed_mm`, by the longest side.

    Inside MATCH_BAND it is. Off by a plain unit factor it is the unit, not the part ("unit_factor"); an internal flow's
    passage may be far smaller than its part, so below the part only a factor of INSIDE_MIN_FACTOR or more is read as
    one there. Outside STOP_BAND and no plain factor it is not the part ("mismatch"); between, it is said ("near")."""
    c, m = _sides(confirmed_mm), _sides(measured_mm)
    if c is None or m is None:
        return SizeVerdict("unmeasured", tuple(c or ()), tuple(m or ()))
    ratio = max(m) / max(c)
    out = {"confirmed_mm": c, "measured_mm": tuple(round(v, 6) for v in m), "ratio": ratio}
    if MATCH_BAND[0] <= ratio <= MATCH_BAND[1]:
        return SizeVerdict("match", **out)
    f = plain_factor(ratio)
    if inside and ratio < 1.0:
        if f is not None and 1.0 / f >= INSIDE_MIN_FACTOR:
            return SizeVerdict("unit_factor", factor=f, **out)
        return SizeVerdict("match", **out)
    if f is not None:
        return SizeVerdict("unit_factor", factor=f, **out)
    if STOP_BAND[0] <= ratio <= STOP_BAND[1]:
        return SizeVerdict("near", **out)
    return SizeVerdict("mismatch", **out)


__all__ = ["FACTOR_TOL", "INSIDE_MIN_FACTOR", "MATCH_BAND", "PLAIN_FACTORS", "RULE", "STOP_BAND", "SizeVerdict",
           "judge", "mm_words", "plain_factor"]
