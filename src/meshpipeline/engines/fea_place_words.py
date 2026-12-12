# Responsibility: Read the places an FEA note asks to be finer by their shape ("the trailing edges", "the roots"), find them among the plan's measured zones, and say what was found there and what could not be placed.
"""NOTE-30: PLACES NAMED BY SHAPE, PLACED BY GEOMETRY.

"Fine elements at the leading and trailing edges and the blade roots" names places no face list holds: they are
found by what was measured - a thin edge is a thin spot the plan holds 2 elements through (PLAN-fea-37) or a sharp
edge (PLAN-fea-5); a root or neck is where a thin section runs into a thicker one (PLAN-fea-38). Each place asked
is either found (and the size held there said) or said plainly as not found - never dropped without a word. A
whole part is never made finer for these words (the parts reader is told so: `places_in`), since that is what made
a 3-blade part 14 M elements.
Pure: no I/O.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

RULE = "NOTE-30"

#: a place -> (its words, the zone kinds it is found among, its plain name)
PLACES: dict[str, tuple[re.Pattern, tuple[str, ...], str]] = {
    "thin_edges": (re.compile(r"\b(?:leading|trailing|knife|cutting)[\s-]+edges?\b", re.I),
                   ("taper", "wall_spot", "corner"), "thin edges"),
    "roots": (re.compile(r"\b(?:roots?|necks?|transitions?|blends?\s+into)\b", re.I),
              ("junction",), "roots and necks"),
}
#: words that ask for smaller elements there (a place named for any other reason is not an ask)
_FINER = re.compile(r"\b(?:fine|finer|finest|refine[ds]?|refinement|dense|denser|small(?:er)?|more\s+elements|"
                    r"resolve[ds]?|tight(?:er)?)\b", re.I)
_SENTENCE = re.compile(r"[^.;!?\n]+")


def places_in(text: str) -> list[str]:
    """The places a note asks to be finer, by shape, in the order PLACES lists them ([] with none). Pure."""
    found: list[str] = []
    for part in _SENTENCE.findall(str(text or "")):
        if not _FINER.search(part):
            continue
        for key, (words, _kinds, _name) in PLACES.items():
            if words.search(part) and key not in found:
                found.append(key)
    return [k for k in PLACES if k in found]


def _mm(v_m: float) -> str:
    v = float(v_m) * 1000.0
    return f"{v:.2g} mm" if v < 10 else f"{v:.0f} mm"


def placed(text: str, zones: Iterable[Mapping] | None) -> list[dict]:
    """Each place the note asks finer, against the plan's zones: {"place", "name", "zones", "finest_m", "coarsest_m"}
    (zones 0 when none of its kind was measured)."""
    zs = [z for z in zones or [] if isinstance(z, Mapping)]
    out = []
    for key in places_in(text):
        _words, kinds, name = PLACES[key]
        sizes = [float(z["size_m"]) for z in zs if z.get("kind") in kinds and z.get("size_m")]
        out.append({"place": key, "name": name, "zones": len(sizes),
                    "finest_m": min(sizes) if sizes else None, "coarsest_m": max(sizes) if sizes else None})
    return out


def words(rows: Iterable[Mapping] | None) -> list[str]:
    """One plain line a place asked for: found and held finer, or not found."""
    out = []
    for r in rows or []:
        name = str(r.get("name") or r.get("place") or "")
        if r.get("zones"):
            lo, hi = r.get("finest_m"), r.get("coarsest_m")
            size = _mm(lo) if lo == hi or hi is None else f"{_mm(lo)} to {_mm(hi)}"
            out.append(f"Finer where you asked - {name}: found in {r['zones']} place(s), held at {size} there, "
                       "graded smoothly into the rest.")
        else:
            out.append(f"Finer where you asked - {name}: none found in this part, so nothing there was made finer. "
                       "Mark the spot on the model if you want it finer.")
    return out


__all__ = ["PLACES", "RULE", "places_in", "placed", "words"]
