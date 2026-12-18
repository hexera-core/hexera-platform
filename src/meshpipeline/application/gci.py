# Responsibility: THE GRID CONVERGENCE INDEX for a mesh family (workspace package 06, spec F15 / 6.6): from one solver
#   number per mesh, which the USER gives from their own solver, the observed order, the extrapolated value and the GCI,
#   by the procedure of Celik et al. (2008), "Procedure for Estimation and Reporting of Uncertainty Due to
#   Discretization in CFD Applications", J. Fluids Eng. 130(7), 078001.
# Owns: the arithmetic only - the representative cell size h of a mesh, the refinement ratios, the fixed-point solve for
#   the observed order p, phi_ext, the approximate and extrapolated relative errors, GCI_fine and GCI_coarse.
# Boundaries: pure numbers in, numbers and plain sentences out. It never makes a solver result: Hexera does not solve.
#   It reads nothing and stores nothing; which meshes form the family is Opus's choice.
# Collaborates with: engineer/ws_tools/versions.py (the compute_gci tool), application/version_service.py (h of a family).
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

#: Celik et al. (2008) recommend a refinement ratio above 1.3 per direction.
RECOMMENDED_RATIO = 1.3
#: the factor of safety for three meshes (Roache; Celik et al. 2008, eq. 10)
SAFETY = 1.25
#: the fixed-point solve for p stops when p moves less than this, or after this many steps
_P_TOL = 1e-10
_P_STEPS = 500


class GciError(ValueError):
    """The numbers cannot give a GCI; the message says why in plain words."""


def cell_size(*, cells: float, volume: float | None = None, area: float | None = None, dims: int = 3) -> float | None:
    """The representative cell size h = (V / N)^(1/3) in 3D or (A / N)^(1/2) in 2D (Celik et al. 2008, eq. 1-2).
    None when the volume (or area) is not measured: never a made-up size."""
    size = volume if dims == 3 else area
    if not cells or cells <= 0 or not size or size <= 0:
        return None
    return float((size / cells) ** (1.0 / dims))


def relative_sizes(cells: Sequence[float], *, dims: int = 3) -> list[float]:
    """h of each mesh relative to the finest, from the cell counts alone. Ratios of these are exact ratios of h for
    meshes of one domain, which is all the GCI needs."""
    if any((c or 0) <= 0 for c in cells):
        raise GciError("every mesh needs a cell count above zero")
    finest = max(cells)
    return [float((finest / c) ** (1.0 / dims)) for c in cells]


@dataclass(frozen=True)
class Gci:
    """The result, finest mesh first (Celik's 1 = fine, 2 = medium, 3 = coarse)."""

    values: tuple[float, float, float]
    h: tuple[float, float, float]
    r21: float
    r32: float
    order: float                   # p, the observed (apparent) order
    oscillating: bool              # eps32 / eps21 < 0
    extrapolated: float            # phi_ext^21
    approx_error_21: float         # e_a^21, a fraction
    extrap_error_21: float         # e_ext^21, a fraction
    gci_fine: float                # GCI_fine^21, a fraction
    gci_medium: float              # GCI^32, the medium mesh's band, a fraction
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "values_fine_to_coarse": list(self.values),
            "h_fine_to_coarse": [round(v, 6) for v in self.h],
            "r21": round(self.r21, 4), "r32": round(self.r32, 4),
            "order": round(self.order, 4),
            "oscillating": self.oscillating,
            "extrapolated": _sig(self.extrapolated, 6),
            "approx_error_21_pct": round(100 * self.approx_error_21, 3),
            "extrap_error_21_pct": round(100 * self.extrap_error_21, 3),
            "gci_fine_pct": round(100 * self.gci_fine, 3),
            "gci_medium_pct": round(100 * self.gci_medium, 3),
            "notes": list(self.notes),
        }


def _sig(x: float, n: int) -> float:
    if x == 0 or not math.isfinite(x):
        return x
    return round(x, n - 1 - int(math.floor(math.log10(abs(x)))))


def _order(r21: float, r32: float, e21: float, e32: float) -> float:
    """Solve p = |ln|e32/e21| + q(p)| / ln(r21), q(p) = ln((r21^p - s) / (r32^p - s)) by fixed point (Celik eq. 5)."""
    s = 1.0 if e32 / e21 > 0 else -1.0
    lead = math.log(abs(e32 / e21))
    p = abs(lead) / math.log(r21)  # q = 0: exact when the two ratios are equal
    for _ in range(_P_STEPS):
        num, den = r21 ** p - s, r32 ** p - s
        if num <= 0 or den <= 0:
            raise GciError("the observed order has no solution for these numbers")
        nxt = abs(lead + math.log(num / den)) / math.log(r21)
        if abs(nxt - p) < _P_TOL:
            return nxt
        p = nxt
    raise GciError("the observed order did not settle for these numbers")


def compute_gci(values: Sequence[float], h: Sequence[float]) -> Gci:
    """GCI from three meshes: `values` is one solver number per mesh, `h` its representative cell size (or any size
    proportional to it), in any order. Raises GciError with a plain sentence when the numbers cannot give one."""
    if len(values) != len(h):
        raise GciError("give one solver number for each mesh")
    if len(values) != 3:
        raise GciError(f"the GCI needs exactly three meshes (coarse, medium, fine); {len(values)} were given")
    pairs = sorted(zip((float(x) for x in h), (float(v) for v in values), strict=True))
    (h1, f1), (h2, f2), (h3, f3) = pairs
    if min(h1, h2, h3) <= 0:
        raise GciError("every mesh size must be above zero")
    if not (h1 < h2 < h3):
        raise GciError("the three meshes must have three different sizes")
    r21, r32 = h2 / h1, h3 / h2
    e21, e32 = f2 - f1, f3 - f2
    notes: list[str] = []
    if min(r21, r32) < RECOMMENDED_RATIO:
        notes.append(f"a refinement ratio is below {RECOMMENDED_RATIO} (r21 {r21:.2f}, r32 {r32:.2f}); "
                     "Celik et al. recommend at least 1.3, so the GCI is less reliable")
    if e21 == 0 or e32 == 0:
        raise GciError("two meshes gave the same number, so no order can be found: the result does not move "
                       "with the mesh at this precision")
    oscillating = e32 / e21 < 0
    if oscillating:
        notes.append("the numbers go up and down with refinement (oscillatory convergence), so the order and the "
                     "GCI are only indicative")
    p = _order(r21, r32, e21, e32)
    rp = r21 ** p
    ext = (rp * f1 - f2) / (rp - 1)
    ea21 = abs((f1 - f2) / f1) if f1 else math.inf
    eext21 = abs((ext - f1) / ext) if ext else math.inf
    gci_fine = SAFETY * ea21 / (rp - 1)
    ea32 = abs((f2 - f3) / f2) if f2 else math.inf
    gci_medium = SAFETY * ea32 / (r32 ** p - 1)
    if p > 6 or p < 0.5:
        notes.append(f"the observed order {p:.2f} is far from the scheme's formal order, so the meshes may not yet be "
                     "in the asymptotic range")
    return Gci(values=(f1, f2, f3), h=(h1, h2, h3), r21=r21, r32=r32, order=p, oscillating=oscillating,
               extrapolated=ext, approx_error_21=ea21, extrap_error_21=eext21, gci_fine=gci_fine,
               gci_medium=gci_medium, notes=notes)


__all__ = ["RECOMMENDED_RATIO", "Gci", "GciError", "cell_size", "compute_gci", "relative_sizes"]
