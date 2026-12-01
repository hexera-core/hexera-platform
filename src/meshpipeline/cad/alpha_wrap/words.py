# Responsibility: WRAP-6 - the plain sentences about a wrap: what a delivered wrapped mesh says (with that part's own
# numbers) and what a refusal says (why, and what to do).
# Owns: the wording; never silent about wrapping (the founder's rule).
# Boundaries: words from a record; it measures nothing and decides nothing.
# Collaborates with: cad/alpha_wrap/stage.py (the record), engines/bodyfit/driver.py (says them).
"""WRAP-6: NEVER SILENT ABOUT WRAPPING.

Every delivered mesh built on a wrapped wall says so with its own numbers: how far the wall sits from the file (95% of
it, and the worst), the gap size the wrap sealed, how much sharp edges are rounded, and how many small spots lost their
layers. A refused wrap says why and what to do."""
from __future__ import annotations

from collections.abc import Mapping

RULE = "WRAP-6"
#: SAME FILE IN, SAME MESH OUT: every step of the wrapped path is bounded by a count or by a prediction from sizes; a
#: clock is only a backstop. When one fires, the result says so - a mesh or a refusal that could differ on another
#: machine is never silent
CLOCK_REFUSED = ("stopped by the time limit, not by the file: a re-run on a faster or quieter machine may get "
                 "further")
CLOCK_CUT = ("Stopped by the time limit at {where}: a re-run on a faster or quieter machine may give a different "
             "mesh.")


def _mm(x) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "an unmeasured distance"
    if v >= 100:
        return f"{v:.0f} mm"
    if v >= 10:
        return f"{v:.1f} mm"
    if v >= 0.01:
        return f"{v:.2g} mm"
    return "under 0.01 mm"


def why_wrapped(reason: str) -> str:
    return {
        "not_closed": "it is not one closed solid (it has loose faces or open edges)",
        "stl": "it is a triangle file whose surface is not one closed skin",
        "folded": "faces of it lie flat on each other or pieces of it touch along a line",
        "crossing": "faces of it cross each other",
    }.get(str(reason or ""), "it is not one clean closed solid")


def delivered_words(rec: Mapping, *, bare_spots: int | None = None, bare_share: float | None = None) -> str:
    """The sentence a delivered wrapped mesh carries (rec: the wrap stage's record)."""
    d = rec.get("distances") or {}
    parts = [f"Your file could not be meshed as drawn because {why_wrapped(str(rec.get('reason') or ''))}, so the mesh "
             f"was built on a wrapped surface: one closed skin laid over it."]
    if d.get("wall_to_file_p95_mm") is not None:
        parts.append(f"The mesh's wall sits within {_mm(d.get('wall_to_file_p95_mm'))} of your file over 95% of it, "
                     f"{_mm(d.get('wall_to_file_max_mm'))} at the worst point.")
    if d.get("file_to_wall_p95_mm") is not None:
        parts.append(f"Your file's wetted surface lies within {_mm(d.get('file_to_wall_p95_mm'))} of the wall over 95% "
                     f"of it, {_mm(d.get('file_to_wall_max_mm'))} at the worst point.")
    seal = rec.get("sealed_gap_mm")
    if seal:
        parts.append(f"Gaps and openings narrower than about {_mm(seal)} were sealed over.")
    behind = float((rec.get("wetted") or {}).get("behind_sealed_share") or 0.0)
    if behind >= 0.001:
        parts.append(f"{100.0 * behind:.2g}% of your file's outside surface lies behind such sealed openings and is "
                     "not part of the mesh's wall.")
    lim = (rec.get("remesh") or {}).get("budget_limited")
    if isinstance(lim, Mapping) and lim.get("triangles"):
        parts.append(f"The wrapped surface's detail was limited to keep the run to a sensible time: wall cells of about "
                     f"{_mm(lim.get('wall_cell_p50_mm'))} ({int(lim['triangles']):,} wall triangles instead of "
                     f"{int(lim.get('first_triangles') or 0):,}). Ask for a finer mesh, or type a wall size, to get more.")
    if d.get("sharp_edges_p95_mm") is not None:
        parts.append(f"Sharp edges are rounded by up to {_mm(d.get('sharp_edges_p95_mm'))} (95% of their length), "
                     f"{_mm(d.get('sharp_edges_max_mm'))} at the most.")
    if bare_spots:
        share = f" ({100.0 * float(bare_share):.2g}% of the wall)" if bare_share else ""
        parts.append(f"{int(bare_spots)} small spot{'s' if int(bare_spots) != 1 else ''}{share} lost "
                     f"{'their' if int(bare_spots) != 1 else 'its'} wall layers so every cell checks out.")
    elif bare_spots == 0:
        parts.append("No spot of the wall lost its layers.")
    cuts = [str(c) for c in (rec.get("clock_cuts") or []) if str(c).strip()]
    if cuts:
        parts.append(CLOCK_CUT.format(where=", ".join(dict.fromkeys(cuts))))
    parts.append("For a mesh on your exact surface, repair the CAD into one closed solid and run it again.")
    return " ".join(parts)


def refused_words(why: str, *, by_clock: bool = False) -> str:
    """The sentence when the wrap cannot make a wall of the file (`by_clock`: a time limit stopped it, not the file)."""
    w = str(why or "").strip().rstrip(".")
    if by_clock:
        w += f" ({CLOCK_REFUSED})"
    return (f"The file could not be wrapped into a wall for the hex core mesher: {w}. "
            "Repair the CAD so it is one closed solid (or upload the closed solid), then run it again; meanwhile the "
            "other meshers try the file as drawn.")


__all__ = ["CLOCK_CUT", "CLOCK_REFUSED", "RULE", "delivered_words", "refused_words", "why_wrapped"]
