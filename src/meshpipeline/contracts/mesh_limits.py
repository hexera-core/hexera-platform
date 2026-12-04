# Responsibility: The older name of the one non-orthogonality bar; the number itself lives in contracts/quality_limits.
# Boundaries: a re-export only, so no second number can exist. New code reads contracts/quality_limits.
"""ONE NON-ORTHOGONALITY BAR (VER-2: "one bar for every engine").

The number is stated once, in contracts/quality_limits (with the solver ceiling and the skewness bar). This module
keeps the name the layer-build margin (engines/snappy) and the one-bar test read.
"""
from __future__ import annotations

from meshpipeline.contracts.quality_limits import NON_ORTHO_LIMIT

__all__ = ["NON_ORTHO_LIMIT"]
