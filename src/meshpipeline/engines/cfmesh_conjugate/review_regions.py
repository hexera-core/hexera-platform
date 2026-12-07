# Responsibility: Name the two regions a conjugate review opens, and where the coolant region's cells are.
# Boundaries: it states this engine's own vocabulary and reads a path off disk. It converts nothing and judges no mesh.
# Collaborates with: engines/review_surface.py (the shared builder this hands its region set to) and cfmesh_conjugate/adapter.py (which publishes the volume).
"""This engine's half of the review surface: WHICH regions, and WHICH one is the coolant.

WHY IT IS HERE AND NOT IN THE BUILDER. `engines/review_surface.py` builds the msh and knows no
region names - it was moved out of this bundle so the body-fitted route could read it without
reaching into another engine, and the one thing in it that knew an engine was the hardcoded
{fluid, solid} pair carried as a default. The pair is this engine's authoring vocabulary: the
same four strings are interpolated into its topoSet, splitMeshRegions and regionProperties
dictionaries (`conjugate.py`). So it is stated here, once, beside the code that writes it.

`review_volume` STAYS HERE TOO, and that is the existing shape rather than a new one.
`engines/snapgrid/native.py` defines its own `review_volume` with a different implementation, and
`engines/bodyfit/review_aids.py` now defines a third - that route exports an interior of its own,
and its region names are its own (`runner.FLUID_REGION`/`SOLID_REGION`/`CHIP_REGION`). A shared
one would need a `region=` parameter with a default, which re-opens exactly what this function's
own docstring refuses - that the coolant is named and never globbed - so the question is answered
three lines at a time in three places rather than once with a default that can be got wrong. What
IS shared is the part that was ever hard: `foam_export_times.newest_time`, which knows that
foamToVTK names a time directory `<case>_<n>` and that one without a `.vtm` beside it is an export
that died partway.
"""
from __future__ import annotations

from pathlib import Path

from meshpipeline.engines.cfmesh_conjugate.conjugate import (
    FLUID_REGION,
    FLUID_TO_SOLID,
    SOLID_REGION,
    SOLID_TO_FLUID,
)
from meshpipeline.engines.foam_export_times import newest_time
from meshpipeline.engines.review_surface import ReviewRegions

#: Where foamToVTK puts a region's cells.
_INTERNAL = "internal.vtu"

#: The pair, as THIS engine delivers it, and the only place it is named.
CONJUGATE_PAIR = ReviewRegions(names=(FLUID_REGION, SOLID_REGION), who="conjugate review",
                               model="conjugate")


def _assert_the_pair_is_the_engines_own() -> None:
    """The pair's derived sets ARE this engine's two interface constants, checked rather than
    claimed. It read `the default` until the builder moved out to `engines/review_surface.py` and
    the defaults went with it; what it guards is unchanged, because the sets it compares are."""
    if CONJUGATE_PAIR.interface != frozenset({FLUID_TO_SOLID, SOLID_TO_FLUID}):
        raise AssertionError(
            f"the pair's interface set {sorted(CONJUGATE_PAIR.interface)} is not this "
            f"engine's own pair {sorted((FLUID_TO_SOLID, SOLID_TO_FLUID))}")
    if CONJUGATE_PAIR.skip != frozenset({SOLID_TO_FLUID}):
        raise AssertionError(
            f"the pair skips {sorted(CONJUGATE_PAIR.skip)} and this engine's review has "
            f"always skipped exactly {SOLID_TO_FLUID!r}")


_assert_the_pair_is_the_engines_own()


def review_volume(workspace) -> str | None:
    """The COOLANT region's cells, as a workspace-relative path, or None.

    The fluid region explicitly, never VTK/case_0/internal.vtu. That merged file is the whole
    block as one body, which is the very thing a conjugate review has to be able to tell a real
    split apart from - and with both exports on disk a glob returns the fluid's only by
    alphabetical luck.
    """
    ws = Path(workspace)
    region_dir = ws / "VTK" / FLUID_REGION
    if not region_dir.is_dir():
        return None
    latest = newest_time(region_dir)
    if latest is None:
        return None
    hit = latest / _INTERNAL
    return hit.relative_to(ws).as_posix() if hit.is_file() else None


__all__ = ["CONJUGATE_PAIR", "review_volume"]
