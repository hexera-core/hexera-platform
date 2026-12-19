# Responsibility: The size rows after a build: each size command's words say the size measured where it was asked (a region, a part, the whole model, a face, an edge) against the size asked - "measured 4.98 mm against the 5 mm asked", or how much coarser or finer with the number - never only the size that was asked.
# Boundaries: reads the built mesh's measures (the facts and their arrays); meshes nothing. The sizer (engineer/gmsh_sizes.py) writes each size row before any element exists; this rewrites the words it wrote for each place, in order.
# Collaborates with: engineer/routes/gmsh_cfd.py and engineer/routes/gmsh_fea.py (call it), engineer/mesh_facts.py (inside_region), engineer/gmsh_sizes.py (the words it replaces).
from __future__ import annotations

from typing import Any

import numpy as np

from meshpipeline.engineer.mesh_facts import inside_region

#: a place whose measured median is within this share of the asked size is said to have landed on it
LAND_TOL = 0.05
#: a place measured coarser than asked by more than this share leaves its command not done (sizes are approximate,
#: +-10%: a near miss is said with its number, and is not a failed command)
NOT_DONE_TOL = 0.10
REGION_KINDS = ("box", "sphere", "point", "cylinder", "cone")
MEASURE = "median element size"
#: why a part or the whole model can measure finer than its own size: other commands and automatic refinement
FINER_WHY = "finer sizes asked nearby or automatic refinement (thin walls, holes, curves) set much of it"


def region_kind(ref: Any) -> str | None:
    return next((k for k in REGION_KINDS if isinstance(ref, dict) and k in ref), None)


def label(ref: Any) -> str:
    """The words the sizer starts a place's piece with ("the box region", "every part", "P2", "F7")."""
    k = region_kind(ref)
    return f"the {k} region" if k else ("every part" if str(ref) == "all" else str(ref))


def words(name: str, got: float, asked: float, why_finer: str = "", why_off: str = "") -> tuple[str, bool]:
    """(words, done): the measured size against the asked one - "measured X against Y" only within LAND_TOL, else
    how much coarser or finer, with the number and why (`why_off`: the mesher's own spread, either way; `why_finer`:
    what else sized the place finer). Done is False only past NOT_DONE_TOL coarser (finer still carries the command
    out)."""
    off = got / asked - 1.0
    if abs(off) <= LAND_TOL:
        return f"{name} measured {got:.3g} mm against the {asked:g} mm asked ({MEASURE})", True
    why = [w for w in (why_off, why_finer if off < 0 else "") if w]
    tail = "".join(f"; {w}" for w in why)
    return (f"{name} measured {got:.3g} mm, {abs(off) * 100:.0f}% {'coarser' if off > 0 else 'finer'} than the "
            f"{asked:g} mm asked ({MEASURE}{tail})"), off <= NOT_DONE_TOL


def median_in(ref: dict[str, Any], C, H) -> float | None:
    """The median element size inside a region, None when no element lies in it."""
    if not len(C):
        return None
    sel = inside_region(ref, np.asarray(C), nearest=False)
    return float(np.median(np.asarray(H)[sel])) if sel.any() else None


def rewrite(applied: list[dict[str, Any]], said: list[tuple[Any, Any, float, str, bool]]) -> None:
    """Each (command id, place, asked size, words, landed): the sizer's piece for that place in the command's row
    ("<place> at <size> mm ...") becomes the measured words, in the order the places were named; a piece the sizer
    left to a ramp ("... left to ...") is not this command's size there and stays. A row with no such piece gets the
    words added. A place that came out coarser than asked makes its command not done."""
    used: dict[int, set[int]] = {}
    for cid, ref, asked, new, landed in said:
        row = next((a for a in applied if a.get("id") == cid and a.get("op") == "size"), None)
        if row is None:
            continue
        pieces = [p for p in str(row.get("note") or "").split("; ") if p]
        taken = used.setdefault(id(row), set())
        start = f"{label(ref)} at {asked:g} mm"
        hit = next((i for i, p in enumerate(pieces) if i not in taken and p.startswith(start)
                    and not p[len(start):].startswith(" left to")), None)
        if hit is None:
            pieces.append(new)
            taken.add(len(pieces) - 1)
        else:
            pieces[hit] = new
            taken.add(hit)
        row["note"] = "; ".join(pieces)
        row["done"] = bool(row.get("done")) and landed


def region_rows(regions: list[tuple[Any, dict[str, Any], float]], applied: list[dict[str, Any]], C, H,
                empty: str = "holds no element (it lies outside the mesh)") -> None:
    """The region pieces of the size rows, measured: (command id, region, asked size) each."""
    said = []
    for cid, ref, asked in regions:
        got = median_in(ref, C, H)
        if got is None:
            said.append((cid, ref, asked, f"{label(ref)} {empty}, so its {asked:g} mm sizes nothing", False))
        else:
            said.append((cid, ref, asked, *words(label(ref), got, asked)))
    rewrite(applied, said)


def solid_rows(controls: list[dict[str, Any]], applied: list[dict[str, Any]], facts: dict[str, Any], C, H, O,
               scale: float = 1.0, automatic: bool = False, why_off: str = "") -> None:
    """Every place of every size command on a solid mesh, measured. A part's or the whole model's size is measured
    on its own elements outside every region asked finer and outside every part with a size of its own (those are
    other commands' places); a face or an edge on its own surface or line elements. With every size scaled for an
    element count asked, each is held to the scaled size and says so. `why_off`: why this mesher lands only near the
    size (said on a place that misses it)."""
    C, H, O = np.asarray(C), np.asarray(H), np.asarray(O)
    sizes = [c for c in controls if c.get("op") == "size" and isinstance(c.get("size_mm"), int | float)]
    own_parts = {str(r): float(c["size_mm"]) for c in sizes for r in c.get("where") or [] if str(r) in facts.get("parts", {})}
    finer_any = automatic or len(sizes) > 1
    scaled = f" (every size scaled by {scale:.3g} for the element count asked)" if abs(scale - 1.0) > 1e-6 else ""
    said = []
    for c in sizes:
        size = float(c["size_mm"])
        asked = size * scale
        for r in c.get("where") or []:
            got: float | None
            if region_kind(r):
                got = median_in(r, C, H)
                if got is None:
                    said.append((c.get("id"), r, size, f"{label(r)} holds no element of the part (it lies outside "
                                                       f"it), so its {size:g} mm sizes nothing", False))
                    continue
                why = ""
            elif str(r) == "all" or str(r) in facts.get("parts", {}):
                sel = np.ones(len(H), dtype=bool)
                if str(r) != "all":
                    sel &= O == int(str(r)[1:])
                else:
                    for p in own_parts:
                        sel &= O != int(p[1:])
                for c2 in sizes:
                    if float(c2["size_mm"]) < size:
                        for r2 in c2.get("where") or []:
                            if region_kind(r2) and len(C):
                                sel &= ~inside_region(r2, C, nearest=False)
                if not sel.any():
                    continue
                got = float(np.median(H[sel]))
                why = FINER_WHY if finer_any else ""
            else:
                key = "faces" if str(r).startswith("F") else "edges" if str(r).startswith("E") else ""
                got = (facts.get(key) or {}).get(str(r), {}).get("median") if key else None
                if got is None:
                    continue
                why = ""
            w, landed = words(label(r), float(got), asked, why, why_off)
            said.append((c.get("id"), r, size, w + scaled, landed or bool(scaled)))
    rewrite(applied, said)
