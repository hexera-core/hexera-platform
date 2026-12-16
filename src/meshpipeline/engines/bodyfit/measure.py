# Responsibility: Measure what a body-fitted mesh actually delivered - cells across a passage, wall position against the CAD, and interface conformality.
# Owns: the chord scan, the exact point-to-surface distance, the conformality proof, and the per-face Newell/centroid arithmetic - ONE copy of it in this module, called by both of this module's own face readers, `patch_geometry` and `internal_faces`.
# Boundaries: measurement only. It renders no dict, runs no mesher and decides no gate (engines/bodyfit/gates.py does that).
"""What the mesh HAS, read off the mesh, because what it was asked for is a different number.

THE DEFECT THIS MODULE EXISTS TO MAKE IMPOSSIBLE. `engines/passage.py: measure_passage` divides a
passage's width by the MEAN WALL EDGE LENGTH. On an isotropic mesh that is roughly the cell, so it
roughly works. On an anisotropic wall the wall edges are the TANGENTIAL and DEPTH edges, which here
are 13 and 14 times the across-channel edge, so a mesh with a true 13 cells across reports under 1.
That is the exact failure class that caused the route change: a customer was quoted a number our
own instrument got wrong.

So the across-channel count is a CHORD SCAN. Cast a ray along the channel normal, find where the
wall faces are, and count the cells between consecutive walls. It cannot be fooled by cell shape
because it never looks at a cell edge.

AND BODY-FITTEDNESS IS A POSITION TEST, NOT AN ANGLE TEST. The obvious metric is "how much of the
wall area points along an axis", and on this part it is inverted: the delivered cut-cell wall is
100.0000% within half a degree of an axis in the fin band, while the CAD ITSELF is 90.17%, because
the channel sidewalls genuinely ARE axis-parallel. A perfect body-fitted mesh scores about 90 and a
pure staircase scores 100, so the test would pass the mesh it exists to reject. What a cut-cell
mesh really does is quantise the wall POSITION: one 100.6 um channel came out as three populations,
88.014 um (36.1%), 110.017 um (52.7%) and 132.021 um (6.4%). Slot flow goes as width cubed, so two
channels the CAD made identical came out 3.4x apart in conductance.

Everything here reads ASCII polyMesh with numpy and nothing else. A binary polyMesh is not readable
and that is why every stage of this route writes `writeFormat ascii`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

#: How far two interface face centres may sit apart and still be the SAME face, as a fraction of the
#: patch's own bounding-box diagonal. Conformality is measured as a distance and never as a hash of
#: rounded coordinates: a hash on a fixed grid gives a FALSE FAIL whenever a value lands on a
#: rounding boundary, and the two sides' centroids come from the same vertices in opposite WINDING,
#: so their floating-point means differ in the last bit.
#:
#: MEASURED on a mesh splitMeshRegions cut from one block, so conformal by construction: the real
#: nearest-neighbour distance between the two centre sets was 8.5e-18 m on coordinates of order
#: 0.02 m - one or two ulps - while the rounded-triple sets differed in 32 of 1,928 entries. And
#: coarsening the grid does not fix it: the symmetric difference went 32 at 1e-11, 4 at 1e-10 and
#: 288 at 1e-9.
#:
#: 1e-12 of the diagonal is about 4,000 ulps of head-room on a 0.2 m part and still four orders
#: below any merge distance this route uses, so it cannot call a drifted interface conformal.
CONFORMAL_REL_TOL = 1e-12

#: How far off an axis a normal has to point before it counts as ANGLED wall.
#:
#: 10 degrees, which sits above the snap's own sub-degree to few-degree tilt on a nominally
#: axis-parallel face and well below the 22 to 26 degrees the CAD's real angled segments sit at.
#: Measured in one box on `bf/ang_aniso`, the mesh's share moves 91.44% to 78.57% as the tolerance
#: goes 0.5 to 15 degrees while the CAD's moves only 78.08% to 75.52%, so the RATIO the angle gate
#: judges moves 117% to 104% - second order. What was first order was measuring the two sides in
#: DIFFERENT boxes: the published 12.51% was the whole fin band and the 97.71% was one window, and
#: the gate read the ratio as keeping 781% of an angled wall. One instrument, one box, both sides.
AXIS_TOL_DEG = 10.0

#: How close two point spacings have to be, RELATIVELY, to be the same cell size. One uniform grid
#: writes spacings that differ in the last bits of a double, and one refinement level is a factor
#: of two away, so anything between those two works; 1e-6 is nowhere near either.
PITCH_REL_TOL = 1e-6

#: Two wall faces are on the same wall when their centroids are within this of each other along the
#: scan axis. Half a channel is far too coarse and a cell is too fine; 2 um is about a quarter of
#: the across-channel cell and well under the 100 um channel.
CLUSTER_TOL_M = 2.0e-6

#: Decimal places the plan's own plane coordinates are ROUNDED TO before anything downstream reads
#: them back: `cad.scales.scales_of_field` writes the fine box as `round(float(v), 12)` and
#: `geometry.depth_planes` writes `depth_plane_m` the same way.
BAND_ROUND_DECIMALS = 12

#: The largest error `round(v, 12)` can introduce: half of the last decimal it keeps, 5e-13 m. It
#: is ABSOLUTE and not relative, because that is what decimal rounding is.
BAND_ROUND_M = 0.5 * 10.0 ** -BAND_ROUND_DECIMALS

#: How far OUTSIDE a depth band a face centre may sit and still be counted as inside it.
#:
#: THIS IS NOT A FUDGE, IT IS THE ROUNDING THE BAND ITSELF CARRIES. The band handed to these
#: measurements is `(plan.fine.lo[d], plan.fine.hi[d])`, and `plan.fine` came through
#: `cad.scales.scales_of_field`, which rounds every bound to `BAND_ROUND_DECIMALS`. The MESH is
#: built from the unrounded plane - `dicts.block_mesh` writes `plan.depth_planes`, which
#: `geometry.depth_planes` returns at full double precision - so the channel ceiling is a cell face
#: a floating-point hair ABOVE a bound that claims to be the same plane, and a bare `centre <= hi`
#: drops every face on it.
#:
#: MEASURED on the delivered 69,313,632-cell Corintis plate (job's own `ex/bodyfit_plan.json` and
#: the fluid region's own `points`/`faces`): `plan.depth_planes[-1]` is 0.033446177840232849 and
#: `plan.fine.hi[1]` is 0.033446177840, a gap of 2.328485e-13 m; the mesh's own ASCII-written
#: ceiling faces sit 1.999997e-13 m above it. 2,762,009 of the wall patch's 7,928,859 faces sit on
#: that one plane, every one of them within a degree of y, and the bare comparison excluded all of
#: them - which is 14.691477% of the area the wall position was measured over, at a distance from
#: the CAD of 2e-13 m. So the headline wall error was REPORTED 14.6915% HIGHER than the mesh's own.
#:
#: 1 pm is TWICE `BAND_ROUND_M`, which is the bound to clear from below.
#:
#: AND IT IS BOUNDED FROM ABOVE BY THE MESH, not by taste: on that same patch the nearest face
#: centre above the bound that is NOT on the ceiling plane sits 4.227143e-04 m away - 4.23e8 times
#: this tolerance - because the next thing above a band boundary is half a cell row away, and the
#: thinnest depth row this engine has ever built is 93.750 um. A tolerance would have to be eight
#: orders larger before it could sweep in a face that genuinely belongs elsewhere.
BAND_TOL_M = 2.0 * BAND_ROUND_M


def in_band(centre, band, depth_axis: int, *, tol: float = BAND_TOL_M):
    """Which face centres lie in `band` along `depth_axis`, to the band's own rounding.

    THE ONE PIECE OF THIS COMPARISON. `cells_across`, `offaxis_pair` and `wall_position_error` each
    had their own bare `(centre >= band[0]) & (centre <= band[1])`, and all three were fed the same
    rounded band from `runner.py`, so all three silently dropped the same 2,762,009 ceiling faces -
    see `BAND_TOL_M`.
    """
    import numpy as np

    c = np.asarray(centre)[:, depth_axis]
    return (c >= band[0] - tol) & (c <= band[1] + tol)


@dataclass(frozen=True)
class Patch:
    """One boundary patch's geometry: a centroid, an area vector and an area per face."""

    name: str
    centre: object          # (n, 3) float array
    normal: object          # (n, 3) unit array
    area: object            # (n,) array

    def __len__(self) -> int:
        return len(self.area)


def _body(text: str) -> str:
    """Everything after the FoamFile header, found by MATCHING its brace and not by the first one.

    `text.find("}", i)` cuts at the FIRST closing brace after `FoamFile`, which is right only when
    the header carries no nested block. Every real polyMesh file written by this chain carries a
    `note` or an `arch` sub-block, and on those the cut landed INSIDE the header and left
    `location "constant/polyMesh"; object faces;` at the head of the body - where the tokeniser
    then read `faces` and `polyMesh` as data. Count the braces.
    """
    i = text.find("FoamFile")
    if i < 0:
        return text
    j = text.find("{", i)
    if j < 0:
        return text
    depth = 0
    for k in range(j, len(text)):
        if text[k] == "{":
            depth += 1
        elif text[k] == "}":
            depth -= 1
            if depth == 0:
                return text[k + 1:]
    return text[j + 1:]


def read_points(polymesh: Path):
    """The point coordinates, with the declared count CHECKED and non-finite values REFUSED.

    THE HARDENING `read_faces` WAS GIVEN AND THIS WAS NOT, in the one reader every geometric
    answer in this module is built on. It took `nums[0]` as the count and sliced, so a truncated
    file quietly reshaped fewer points than it declared, and `nan` and `inf` sailed through
    `float()` into every centroid, area and distance downstream - where they cleared every bar in
    `gates.py`, because a comparison against NaN is False in both directions.
    """
    import numpy as np
    t = _body((Path(polymesh) / "points").read_text())
    nums = []
    for tok in t.replace("(", " ").replace(")", " ").split():
        try:
            nums.append(float(tok))
        except ValueError:
            pass
    if not nums:
        raise ValueError(f"{polymesh}/points carries no numbers at all")
    n = int(nums[0])
    if n <= 0:
        raise ValueError(f"{polymesh}/points declares {n} points")
    have = len(nums) - 1
    if have < 3 * n:
        raise ValueError(f"{polymesh}/points declares {n} points, which needs {3 * n} "
                         f"coordinates, and carries {have}. A short list is not a result: every "
                         f"answer taken off it would be wrong")
    P = np.asarray(nums[1:1 + 3 * n]).reshape(n, 3)
    if not np.isfinite(P).all():
        raise ValueError(f"{polymesh}/points carries {int((~np.isfinite(P)).sum())} non-finite "
                         f"coordinate(s). NaN and inf clear every bar in gates.py silently, so "
                         f"they are refused at the reader")
    return P


def read_faces(polymesh: Path):
    """Face connectivity as (flat vertex list, per-face size).

    TOKENISED, not matched line by line, because the layout is not fixed. OpenFOAM writes a short
    face as `4(a b c d)` on one line and a long one as a count, then `(`, then ONE VERTEX PER LINE,
    and a line-anchored regex drops every face written the second way, leaving the list short of
    what `boundary` declares. A token stream does not care which layout it is handed.

    HOW LONG A FACE ACTUALLY GETS HERE, MEASURED 2026-12-02 over all 28 ASCII polyMeshes under
    `runs/`, 2.7 MB to 594.1 MB of `faces`: the maximum per-face vertex count anywhere is EIGHT,
    and every face in all 28 is written inline. An earlier version of this note said a 67-vertex
    face from `refineMesh`'s transition cells was what forced the tokeniser; no mesh on this box
    has one, so the layout-independence is a robustness choice and not a defect this box can
    evidence.

    AND A SHORT LIST IS AN ERROR, not a result. A reader that quietly returns a short list gives a
    wrong answer to every question asked of it afterwards. So the declared count is checked against
    what was parsed.

    THIS IS THE BOTTLENECK NOW, AND IT IS THE PARSE. Stage split MEASURED 2026-12-02 in WSL
    (32 logical cores, 15 GB) on `runs/corintis_straight_baseline_100um-2across`, whose `faces` is
    594,126,062 bytes and 17,355,956 faces, 16,792,444 of them internal:

        read_faces     23.761 s   80.0%
        face_geometry   3.330 s   11.2%     (at the shipped FACE_BLOCK of 10,000)
        read_points     2.621 s    8.8%
        TOTAL          29.711 s             peak RSS 8,271 MiB for the whole measurement

    The same run at the previous 100,000-face block split 24.927 / 3.640 / 2.719 s, so changing the
    block moved the geometry stage and left the parse exactly where it was, which is the point.

    So a whole-mesh measurement is now four fifths string tokenising in Python, and the next person
    to make this module faster should start HERE and not in `face_geometry`, which was the previous
    bottleneck and is no longer. It is left alone deliberately rather than for want of a reason to
    change it: this function also carries the count and layout hardening above, and the peak RSS a
    caller's memory estimate is built on, so replacing it is its own piece of work with its own
    proof that both survived.
    """
    import numpy as np
    t = _body((Path(polymesh) / "faces").read_text())
    toks = t.replace("(", " ( ").replace(")", " ) ").split()
    try:
        head = toks.index("(")
    except ValueError:
        raise ValueError(f"{polymesh}/faces has no list at all") from None
    declared = None
    if head and toks[head - 1].isdigit():
        declared = int(toks[head - 1])

    sizes: list[int] = []
    conn: list[int] = []
    i = head + 1
    while i < len(toks) and toks[i] != ")":
        k = int(toks[i])
        i += 1
        if i >= len(toks) or toks[i] != "(":
            raise ValueError(f"{polymesh}/faces: face {len(sizes)} declares {k} vertices and no "
                             f"list follows")
        i += 1
        verts: list[int] = []
        while i < len(toks) and toks[i] != ")":
            verts.append(int(toks[i]))
            i += 1
        i += 1                                  # past the closing paren
        if len(verts) != k:
            raise ValueError(f"{polymesh}/faces: face {len(sizes)} declares {k} vertices and "
                             f"carries {len(verts)}")
        sizes.append(k)
        conn.extend(verts)

    if declared is not None and len(sizes) != declared:
        raise ValueError(f"{polymesh}/faces declares {declared} faces and {len(sizes)} were read. "
                         f"A short list is not a result: every answer taken off it would be wrong")
    return np.asarray(conn, dtype=np.int64), np.asarray(sizes, dtype=np.int32)


#: A patch name is whatever OpenFOAM will accept, not whatever this module's first guess admitted.
#: `[A-Za-z_][\w.]*` silently SKIPPED any patch whose name carries a character outside it - a
#: hyphen, a leading digit - so a renamed patch read as a missing one and the caller was told the
#: patch did not exist.
_PATCH_BLOCK = re.compile(r"([^\s(){};]+)\s*\{([^{}]*)\}")


def read_boundary(polymesh: Path) -> dict[str, tuple[int, int]]:
    """Patch name -> (nFaces, startFace), with the DECLARED PATCH COUNT checked.

    The same hardening `read_faces` has and `read_points` was missing: a patch whose block this
    cannot parse used to vanish from the dict without a word, and the caller then asked about a
    patch that was not there. The count at the head of the file is the test.
    """
    t = _body((Path(polymesh) / "boundary").read_text())
    declared = None
    for tok in t.split("(", 1)[0].split():
        if tok.isdigit():
            declared = int(tok)
    out: dict[str, tuple[int, int]] = {}
    unreadable: list[str] = []
    for m in _PATCH_BLOCK.finditer(t):
        nf = re.search(r"nFaces\s+(\d+)", m.group(2))
        sf = re.search(r"startFace\s+(\d+)", m.group(2))
        if nf and sf:
            out[m.group(1)] = (int(nf.group(1)), int(sf.group(1)))
        else:
            unreadable.append(m.group(1))
    if declared is not None and len(out) != declared:
        raise ValueError(
            f"{polymesh}/boundary declares {declared} patch(es) and {len(out)} were read"
            + (f"; could not read nFaces/startFace for {unreadable}" if unreadable else "")
            + ". A patch that vanishes from this dict reads downstream as a patch the mesh does "
              "not have")
    return out


def surface_bounds(path: str | Path, *, band: tuple[float, float] | None = None,
                   axis: int = 1) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """The bounding box of an STL, in metres, optionally only the part inside a depth band.

    WHY THE BAND. The coolant of a cold plate is a tall manifold: measured on the Corintis part it
    runs y 21.61 to 58.68 mm, and the FIN FIELD is the bottom 1.5 mm of that. The plenums and
    risers above it are 24 times taller than the thing being meshed, so the whole surface's
    bounding box says the coolant spans x -59.58 to 110.63 mm when the fin field spans -5.93 to
    51.77. A window checked against the wrong one of those is not checked.

    A triangle counts as in the band if it REACHES it, not if it is wholly inside: a wall that
    spans the band's full height has its vertices at the top and bottom and neither is strictly
    inside.

    Handles both ASCII and binary STL, because the parts arrive as both: see `_stl_triangles`,
    which `surface_lattice` reads the same surface through.
    """
    p = Path(path)
    tris = _stl_triangles(p)
    if band is not None:
        lo_t, hi_t = tris.min(axis=1), tris.max(axis=1)
        keep = (hi_t[:, axis] >= band[0] - 1e-9) & (lo_t[:, axis] <= band[1] + 1e-9)
        if not keep.any():
            raise ValueError(
                f"{p} has no triangle reaching the band {band[0] * 1e3:.4f} to "
                f"{band[1] * 1e3:.4f} mm on axis {axis}, so there is nothing there to mesh")
        tris = tris[keep]
    pts = tris.reshape(-1, 3)
    lo = tuple(float(v) for v in pts.min(axis=0))
    hi = tuple(float(v) for v in pts.max(axis=0))
    return lo, hi    # type: ignore[return-value]


#: How far apart two axis-normal triangles may sit along that axis and still be on ONE plane of
#: the part. Shares `CLUSTER_TOL_M`'s reasoning and its value, and the choice is MEASURED rather
#: than argued on this part: the z-normal plane count in the fin band is 12 at every tolerance from
#: 0.0200 um to 5.0000 um, and the fitted pitch, phase and residual are identical to every digit
#: printed across that whole range. The x-normal count is not: 2,475 planes at 0.0200 um, 2,200 at
#: 0.1000, 1,558 at 0.5000, 1,184 at 2.0000 and 1,036 at 5.0000. That is not a tolerance to be
#: tuned away - it is what a surface whose features are NOT on a lattice looks like, and
#: `surface_lattice` refuses it at all five counts rather than picking the tolerance that flatters
#: it. Every number this
#: function returns carries the tolerance it was measured at, and `plane_scan` carries the others.
LATTICE_CLUSTER_TOL_M = CLUSTER_TOL_M

#: The tolerances `plane_scan` re-measures at, as multiples of the one the answer was fitted at.
#: 0.01 to 2.5 of the 2 um default is 0.02 to 5 um, which is the range quoted above.
LATTICE_TOL_SCAN = (0.01, 0.05, 0.25, 1.0, 2.5)

#: Candidate pitches come from the gaps between consecutive planes, each divided by 1..this. A
#: lattice shows up in the gaps directly only when two neighbouring planes are one lattice line
#: apart; the fin band's 12 z planes sit on lines 169, 171, 172, 293, 295, 418, 420, 543, 545, 666,
#: 667 and 669, so the 100 um pitch IS a gap there (171 to 172) and 8 is far more head-room than
#: this part needs. It is the one thing this search cannot do without: a part whose every observed
#: gap is more than 8 pitches wide has a lattice this function will not find, and it says
#: `pitch_m = None` rather than inventing one.
LATTICE_DIV_MAX = 8

#: How close a plane has to sit to a lattice line to be ON it, as a fraction of the candidate
#: pitch. Relative and not absolute, because a 1 mm lattice judged at a fixed micron is judged at a
#: thousandth of itself while a 10 um one is judged at a fifth.
LATTICE_RESID_FRAC = 0.01

#: And capped in absolute terms, at the same 2 um that decides whether two triangles are on ONE
#: plane. The two have to agree: with a tolerance wider than the clustering's, two planes the
#: clustering deliberately kept apart could both be counted as sitting on the same lattice line,
#: and then the plane set and the lattice fitted to it would be measuring at two different
#: resolutions. On a 1 mm pitch 1% is 10 um, which is five of those planes.
#:
#: AND ON THIS PART IT NEVER BINDS, measured single-variable: removing the cap entirely
#: (`tol_cap_m=1.0`) changes no answer on any of the four rows in `surface_lattice`'s table,
#: because the winning candidate's own 1% is 1.0070 um on x and 1.0000 um on z, both already under
#: it. So it is not what refuses x: the area floor is.
LATTICE_TOL_CAP_M = 2.0e-6

#: What share of an axis's normal AREA a lattice has to explain before it is that axis's lattice.
#:
#: MEASURED on the customer part, /home/rehaan/corintis_fitted/fluid.stl, at a 2 um clustering
#: tolerance and 1 degree:
#:
#:      z, fin band        12 planes    100.000001 um    100.000% of the normal area
#:      z, whole part      64 planes     99.999730 um     92.985%
#:      y, whole part       9 planes    662.500039 um     78.788%
#:      x, fin band     1,184 planes    100.703075 um     65.495%
#:
#: So any floor between 0.79 and 0.93 answers the two axes that are on a lattice and refuses the
#: two that are not, and 0.90 sits in that gap. The 65.495% is the number that matters: x DOES have
#: a periodic component at the channel pitch, it is strong enough to score a phase concentration of
#: 0.9539, and two thirds of an axis is not a lattice. Area and not plane count, because the plenum
#: faces outnumber nothing and carry almost no area while a channel wall carries most of it.
#:
#: The y row misses both bars and the sharper one fires first: its 78.788% rests on TWO of its
#: nine planes, at 28.146178 and 33.446178 mm, whose gap is 5.300000 mm and whose "pitch" is that
#: over 8, so `LATTICE_MIN_PLANES` refuses it on the inlier count before this floor is reached.
LATTICE_AREA_FLOOR = 0.90

#: Fewer planes than this and there is no lattice to measure. THREE, and the two-plane case is
#: refused deliberately and not for want of arithmetic: a uniform lattice through two planes fits
#: them EXACTLY at their own gap whatever that gap is, so it would come back with a zero residual
#: and a 100% area share on any input at all. Three planes is the first count at which the fit can
#: be wrong.
#:
#: AND IT IS CHECKED ON THE INLIER SET, NOT ONLY ON THE PLANE SET, because the degeneracy walks
#: straight back in through the area share otherwise. Measured on this part's whole-part y axis:
#: nine planes, of which the winning lattice explains TWO - and those two carry 78.788% of the
#: y-normal area, so the fit came back with an inlier residual of exactly 0.0000 nm. A lattice
#: resting on two planes is an exact fit to one gap however the rest of the part is arranged.
LATTICE_MIN_PLANES = 3

#: How many times the least-squares refit reassigns its integer indices before it stops. The real
#: part converges on the first pass; the loop exists for a candidate that starts one line out.
LATTICE_FIT_ITERS = 5


def _stl_triangles(path: str | Path):
    """The (n, 3, 3) vertex array of an STL in metres, ASCII or binary, because parts arrive as both.

    Extracted from `surface_bounds` so that `surface_lattice` reads a surface the same way rather
    than keeping a second copy of the parser. Binary vertices are float32 in the file, and that is
    the floor on any distance measured off one: 1.19e-7 of a 67 mm coordinate is 4 nm.
    """
    import numpy as np

    p = Path(path)
    raw = p.read_bytes()
    if raw[:5] == b"solid" and b"facet" in raw[:512]:
        text = raw.decode("ascii", "replace")
        vals = [float(t) for line in text.splitlines() if line.strip().startswith("vertex")
                for t in line.split()[1:4]]
        return np.asarray(vals, dtype=float).reshape(-1, 3, 3)
    n = int(np.frombuffer(raw[80:84], dtype="<u4")[0])
    body = np.frombuffer(raw[84:], dtype=np.uint8)
    n = min(n, body.size // 50)
    if n <= 0:
        raise ValueError(f"{p} carries no triangles")
    rec = body[:n * 50].reshape(n, 50)
    return rec[:, 12:48].copy().view("<f4").reshape(n, 3, 3).astype(float)


def wetted_area_by_band(tri, *, domain_lo, domain_hi, bands=(), depth_axis: int = 1):
    """The CAD's wetted area resolved onto the three axes, one row per depth band.

    `Plan.castellated_cells` prices a castellated plan off an AREA, because castellation refines the
    cells the surface cuts and no box in `plan` describes that. The area has to be resolved two
    ways to be priced: onto the axis each triangle FACES, because a face normal to y costs
    `area / (dx*dz)` cells and one normal to x costs `area / (dy*dz)`; and onto the depth BAND it
    sits in, because a block stack's depth cell differs band by band - 62.5 to 792.6 um on the real
    plate at level 4.

    Returns `((lo, hi, area_x, area_y, area_z), ...)`, which is exactly the shape
    `Plan.wetted_area_by_band_m2` takes. `bands` is `Plan.bands()`; with none given there is one row
    spanning the domain, which is the right answer for a uniform background.

    A triangle is assigned to a band by its CENTROID, which is the same rule `offaxis_share`'s
    callers use to clip the CAD to a mesh's own bounding box.

    THE PER-AXIS FIGURE IS A PROJECTION AND NOT A BUCKET, so the three do NOT sum to the surface
    area. `area_x` is `sum(a * |u.x|)`, the area projected onto the x normal direction, because a
    plane of normal `u` crosses `a * (|u.x|/(dy*dz) + |u.y|/(dx*dz) + |u.z|/(dx*dy))` cells of an
    axis-aligned lattice and an oblique face crosses cells on more than one axis at once. Bucketing
    each triangle onto the largest component of its normal instead - which was the first thing tried
    here - charges every oblique face wholly to one axis and so MISSES the cells it also crosses on
    the others.

    THE NOTE THAT STOOD HERE HAD THAT BACKWARDS. It said bucketing over-counted the plate 1.68x.
    Recomputed over the plate domain on this part's own depth bands, with the same wall cells and
    the band rule below, bucket against projection comes out 0.9629x at level 3, 0.9453x at level 4
    and 0.9227x at level 5: the bucket UNDER-counts, by 4 to 8%, and the gap WIDENS with the level
    count. Under-counting is the direction that kills a finished mesh, which is the real reason the
    projection is what ships - not a 1.68x that does not exist.

    THE NORMAL IS RECOMPUTED AND THE STORED ONE IS NEVER READ. The customer's own
    `corintis_fitted/fluid.stl` stores all 52,334 facet normals as exactly (0, 0, 0), so a reader
    that trusts the file gets no orientation at all - see `reference_stl_null_normals`.
    """
    import numpy as np

    t = np.asarray(tri, dtype=float)
    if t.ndim != 3 or t.shape[1:] != (3, 3):
        raise ValueError(f"wetted_area_by_band wants an (n, 3, 3) triangle array, got {t.shape}")
    cr = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    mag = np.linalg.norm(cr, axis=1)
    area = 0.5 * mag
    unit = np.abs(cr / np.where(mag[:, None] > 0, mag[:, None], 1.0))
    cent = t.mean(axis=1)
    lo = np.asarray(domain_lo, dtype=float)
    hi = np.asarray(domain_hi, dtype=float)
    inside = np.all((cent >= lo) & (cent <= hi), axis=1) & (mag > 0)
    rows = [(float(b["lo"]), float(b["hi"])) for b in bands] or [
        (float(lo[depth_axis]), float(hi[depth_axis]))]
    # EXACTLY ONE BAND PER TRIANGLE, by `plan.band_index`'s rule: half-open `[lo, hi)` with the
    # last band closed. The vectorised form is `searchsorted` over the bands' upper faces, which
    # is the same rule - `plan.band_index` is the statement of it and a test asserts this agrees
    # with it triangle by triangle. It used to be `lo - tol <= d < hi + tol` per band, which put
    # every triangle sitting ON a depth plane in two bands at once.
    from meshpipeline.engines.bodyfit.plan import BAND_TOL_M
    d = cent[:, depth_axis]
    faces = np.asarray([bhi - BAND_TOL_M for _blo, bhi in rows[:-1]], dtype=float)
    which = np.searchsorted(faces, d, side="right") if len(faces) else np.zeros(len(d), dtype=int)
    held = inside & (d >= rows[0][0] - BAND_TOL_M) & (d <= rows[-1][1] + BAND_TOL_M)
    out = []
    for n, (blo, bhi) in enumerate(rows):
        m = held & (which == n)
        out.append((blo, bhi, *(float((area[m] * unit[m, i]).sum()) for i in range(3))))
    return tuple(out)


def _plane_clusters(v, w, tol: float):
    """Sorted coordinates `v` with weights `w` grouped into planes no wider than `tol`.

    Returns (position, weight, members) arrays, the position being the WEIGHTED mean of the
    cluster's members. Bounded clustering, for the reason `wall_clusters` gives: single linkage
    chains one plane into the next through a single intermediate value, and on a surface whose
    planes are 100 um apart with triangles a micron either side of each, that would merge the lot.
    """
    import numpy as np

    order = np.argsort(v, kind="stable")
    v, w = np.asarray(v)[order], np.asarray(w)[order]
    pos, wt, cnt = [], [], []
    i0 = 0
    for i in range(1, len(v) + 1):
        if i == len(v) or v[i] - v[i - 1] > tol or v[i] - v[i0] > tol:
            seg_v, seg_w = v[i0:i], w[i0:i]
            s = float(seg_w.sum())
            pos.append(float((seg_v * seg_w).sum() / s) if s > 0 else float(seg_v.mean()))
            wt.append(s)
            cnt.append(int(i - i0))
            i0 = i
    return np.asarray(pos), np.asarray(wt), np.asarray(cnt, dtype=int)


def _circular_phase(pos, w, pitch: float):
    """The weighted circular mean of `pos` modulo `pitch`, in [0, pitch), and its resultant.

    The resultant - the length of the mean unit vector, 1 when every plane sits at the same phase
    and about 0.886/sqrt(n) when the phases are uniform - is the only statistic here that answers
    "is there a lattice at this pitch" without first having to pick a tolerance, which is why the
    search scores candidates with it before any inlier is defined. It is NOT what decides: a
    concentration of 0.9539 is what this part's x axis scores, and x is refused.
    """
    import numpy as np

    th = 2.0 * np.pi * np.asarray(pos) / pitch
    tot = float(np.sum(w))
    s = float(np.sum(w * np.sin(th)))
    c = float(np.sum(w * np.cos(th)))
    r = float(np.hypot(s, c) / tot) if tot > 0 else 0.0
    return float((np.arctan2(s, c) / (2.0 * np.pi) * pitch) % pitch), r


def _nearest_line(pos, pitch: float, phase: float):
    """Each plane's signed distance to the nearest line of the lattice (pitch, phase)."""
    import numpy as np

    return ((np.asarray(pos) - phase + 0.5 * pitch) % pitch) - 0.5 * pitch


def _lattice_candidates(pos, div_max: int):
    """The pitches worth trying: every gap between consecutive planes, over 1..div_max.

    Deduplicated at 1e-6 relative, which is `PITCH_REL_TOL`: two candidates that close together
    cannot be told apart by any plane set this function will see.
    """
    import numpy as np

    g = np.diff(np.asarray(pos))
    g = g[g > 0]
    if not len(g):
        return np.asarray([])
    c = np.sort(np.concatenate([g / d for d in range(1, div_max + 1)]))
    keep = [float(c[0])]
    for q in c[1:]:
        if q - keep[-1] > PITCH_REL_TOL * keep[-1]:
            keep.append(float(q))
    return np.asarray(keep)


def _lattice_fit(pos, w, *, div_max: int = LATTICE_DIV_MAX,
                 resid_frac: float = LATTICE_RESID_FRAC,
                 tol_cap_m: float = LATTICE_TOL_CAP_M,
                 iters: int = LATTICE_FIT_ITERS) -> dict | None:
    """The best uniform lattice through a weighted plane set, searched then refitted.

    TWO STAGES, and the second is where the resolution comes from.

    SEARCH. Every candidate pitch from `_lattice_candidates` gets a phase from the weighted
    circular mean, a tolerance of `min(resid_frac * pitch, tol_cap_m)`, and a score: the share of
    WEIGHT within that tolerance of a lattice line. The winner is the highest share, and the
    LARGEST pitch among equals - a lattice at pitch p is also a lattice at p/2, p/3 and p/4, all
    with the identical share, and the coarsest of those is the one the part has.

    REFIT. The winner's planes get integer line indices, and `pitch` and `phase` come back out of a
    weighted least-squares fit of position against index over the planes the lattice explains, with
    the indices reassigned and the fit repeated until they stop moving. This is what reads
    nanometres off a 100 um quantity: the residual bounds the pitch error at about
    `residual / span` of itself, so 12 planes over 50 mm at a 2.9 nm residual pin the pitch to
    6e-8 of itself. A histogram of the gaps cannot do that at any bin width.

    AND THE REFIT IS OVER THE INLIERS ONLY, which is what keeps one off-lattice plane from
    dragging the answer. It shows up in `residual_all` and in the share instead.

    Returns None when there is nothing to search, and otherwise the fit WITHOUT judging it:
    whether a share of 0.655 is a lattice is `surface_lattice`'s decision and not this helper's.
    """
    import numpy as np

    pos = np.asarray(pos, dtype=float)
    w = np.asarray(w, dtype=float)
    tot = float(w.sum())
    if len(pos) < 2 or tot <= 0:
        return None
    span = float(pos[-1] - pos[0])
    mean_gap = span / (len(pos) - 1) if len(pos) > 1 and span > 0 else float("inf")
    best = None
    for p in _lattice_candidates(pos, div_max):
        phase, r = _circular_phase(pos, w, p)
        tol = min(resid_frac * p, tol_cap_m)
        inl = np.abs(_nearest_line(pos, p, phase)) <= tol
        share = float(w[inl].sum() / tot)
        # rounded, so that p/2 and p score EQUAL on share and the tie goes to the larger pitch
        key = (round(share, 12), float(p))
        if best is None or key > best[0]:
            best = (key, float(p), phase, r)
    if best is None:
        return None
    _, pitch, phase, _ = best
    inl = np.abs(_nearest_line(pos, pitch, phase)) <= min(resid_frac * pitch, tol_cap_m)
    for _ in range(iters):
        k = np.round((pos - phase) / pitch)
        if int(inl.sum()) < 2 or np.ptp(k[inl]) == 0:
            break
        kk, xx, ww = k[inl], pos[inl], w[inl]
        kbar = float((ww * kk).sum() / ww.sum())
        xbar = float((ww * xx).sum() / ww.sum())
        var = float((ww * (kk - kbar) ** 2).sum())
        if var <= 0:
            break
        pitch = float((ww * (kk - kbar) * (xx - xbar)).sum() / var)
        if pitch <= 0:
            return None
        # The intercept, and NOT reduced here. `_nearest_line` is modular and does not care, and
        # one place owning the [0, pitch) contract is better than two: the second reduction was a
        # no-op whenever this loop ran, because the indices are assigned against
        # `_circular_phase`'s already-reduced phase and the intercept tracks it.
        phase = float(xbar - pitch * kbar)
        nxt = np.abs(_nearest_line(pos, pitch, phase)) <= min(resid_frac * pitch, tol_cap_m)
        done = bool((nxt == inl).all())
        inl = nxt
        if done:
            break
    tol = min(resid_frac * pitch, tol_cap_m)
    # The second of the two reductions, and EITHER ONE ALONE DOES THE JOB, measured: removing
    # this one fails none of the 15 pitch tests because `_circular_phase` already reduced the
    # phase the indices were assigned against, and removing THAT one fails none of them because
    # this line reduces the intercept that tracks it. Removing both fails 2 of 15. Both stay, each
    # function keeping its own [0, pitch) contract, and
    # `test_a_part_at_negative_coordinates_still_reports_a_phase_inside_its_pitch` is what holds
    # the pair: a part whose planes are negative and whose phase is past half a pitch.
    phase = float(phase % pitch)
    d = _nearest_line(pos, pitch, phase)
    inl = np.abs(d) <= tol
    _, concentration = _circular_phase(pos, w, pitch)
    k = np.round((pos - phase) / pitch)
    lines = int(np.ptp(k)) + 1
    return {
        "pitch_m": pitch,
        "phase_m": phase,
        "tol_m": tol,
        "residual_m": float(np.abs(d[inl]).max()) if inl.any() else None,
        "residual_all_m": float(np.abs(d).max()),
        "area_share": float(w[inl].sum() / tot),
        # REPORTED, NEVER GATED, and the denominator is the PITCH. The share a plane set at a
        # random phase explains is the share of the axis the tolerance windows cover, `2 * tol /
        # pitch`, and the planes' own spacing does not enter it: a denser set puts more planes
        # near every line and more planes everywhere else in the same proportion. Written against
        # the mean GAP instead, this read 4.13% on this part and 1.0 on any dense set, and a gate
        # on that wrong number is what used to stand here. With `tol` at most 1% of the pitch the
        # null is at most 2%, so a gate on it could never fire under a 90% area floor, and a check
        # that cannot fire is not a check.
        "null_share": float(min(1.0, 2.0 * tol / pitch)) if pitch > 0 else 1.0,
        "mean_gap_m": float(mean_gap) if np.isfinite(mean_gap) else None,
        "phase_concentration": concentration,
        "span_m": span,
        "lines": lines,
        "occupancy": float(len(pos) / lines) if lines else None,
        "offsets": d,
        "inlier": inl,
    }


def surface_lattice(stl_path_or_triangles, axis: int, *, band: tuple[float, float] | None = None,
                    depth_axis: int = 1, angle_deg: float = 1.0,
                    cull_box: tuple | None = None,
                    cluster_tol_m: float = LATTICE_CLUSTER_TOL_M,
                    div_max: int = LATTICE_DIV_MAX,
                    resid_frac: float = LATTICE_RESID_FRAC,
                    tol_cap_m: float = LATTICE_TOL_CAP_M,
                    area_floor: float = LATTICE_AREA_FLOOR,
                    min_planes: int = LATTICE_MIN_PLANES,
                    scan: bool = True) -> dict:
    """The PART's own feature pitch along an axis, read off the CAD, or a refusal with a reason.

    WHAT THIS IS FOR. `plan.py` sets the along-channel cell from the channel WIDTH
    (`ALONG_CELLS_PER_WIDTH`), with nothing tying it to the part's own features, and on the plate
    that cost a beat: the mesh's z pitch came out 100.603622 um against the CAD's 100.000 um
    z-normal walls, +0.603622 um per 100 um, which walks half a cell in 8.33 mm of z and puts a
    worst face 49.698342 um off the wall it is meant to be. The division count was wrong by three,
    497 where the part wants 500. This function is how the engine can find that 100.000 um for
    itself instead of being told it, and the hardcoded alternative is exactly the kind of number
    this branch keeps having to retract.

    HOW IT FITS, and what that buys. Triangles whose normal is within `angle_deg` of `axis` are
    clustered along that axis into planes no wider than `cluster_tol_m`, each plane weighted by its
    triangles' area. `_lattice_fit` then searches the pitches the consecutive gaps suggest, scoring
    each by the share of area it puts within `min(resid_frac * pitch, tol_cap_m)` of a lattice
    line, and refits the winner by weighted least squares over the planes it explains. Fitting and
    not histogramming is what resolves nanometres on a 100 um quantity: see `_lattice_fit`.

    WHAT IT CANNOT DO.

      - It will not find a pitch whose every observed gap is more than `div_max` lattice lines
        wide, because every candidate it tries is a gap over 1..`div_max`.
      - It reads ONE axis at a time and only the triangles that face it. A wall at 23 degrees to
        the axis - which is 51.430% of the delivered plate's z-normal face error - belongs to no
        axis's plane set and is in none of these numbers.
      - It cannot tell a feature pitch from a modelling grid. 100.000 um here is both.
      - It says nothing about whether a mesh SHOULD use the pitch it finds. That is `plan.py`.
      - A refusal is "not a uniform lattice on this axis", never "not periodic": this part's x axis
        has a real 100.703 um periodic component and is refused anyway, because two thirds of an
        axis's area is not a lattice.
      - Precision is bounded by the file. A binary STL's vertices are float32, so 4 nm on a 67 mm
        coordinate, and the 2.9036 nm residual below IS that floor rather than the part's.

    MEASURED, 2026-12-02, on /home/rehaan/corintis_fitted/fluid.stl (52,334 triangles) in WSL on
    the laptop, at `angle_deg=1.0` and `cluster_tol_m=2.0e-6`, and every count below moves with the
    band and the tolerance so both are quoted with it. "Band" is the engine's own fin band,
    `depth_axis=1` 21.610178 to 23.110000 mm, a triangle counting as in it if it REACHES it
    (26,514 triangles), with the engine's own cull to the domain box grown 3 mm on top
    (39,787 of 52,334 kept, which is the figure `distance_to_surface` quotes, and 26,514 in the
    band and the cull together). The whole-part rows are the same file with no band and no cull.

        axis  where        planes  on it  pitch_m um    phase_m um  residual_m   area_share
        x     band+cull     1,184      -  REFUSED                                    65.495%
        y     band+cull         1      -  REFUSED
        z     band+cull        12     12   100.000001      9.598671    2.9036 nm   100.000%
        x     whole part    1,225      -  REFUSED                                    55.965%
        y     whole part        9      2  REFUSED                                    78.788%
        z     whole part       64     33    99.999730      9.621114  617.9256 nm    92.985%

    "on it" is `inlier_planes`, the planes the lattice explains, and the percentages in the
    REFUSED rows are the share the refused fit reached - they come back under `rejected` and never
    as `area_share`, which is None whenever `pitch_m` is. The cost, in WSL on the laptop with
    `scan=True`, over two runs: 0.02 to 0.03 s for z in the band, 0.06 to 0.09 s for z whole-part,
    3.1 to 3.6 s for x in the band and 3.3 to 3.9 s for x whole-part. The x rows are 1,184 and
    1,225 planes offering about 9,500 candidate pitches each, re-measured at five clustering
    tolerances; `scan=False` is a fifth of that.

    THE z ANSWER IS THE FINDING, and it is stable: 12 planes, and the same pitch, phase and
    residual to every digit printed, at clustering tolerances 0.02, 0.1, 0.5, 2.0 and 5.0 um and
    at `angle_deg` 0.01, 0.1, 1.0 and 5.0. Its 12 planes sit on lines 169, 171, 172, 293, 295, 418,
    420, 543, 545, 666, 667 and 669 of a 100.000001 um lattice whose phase is 9.598671 um, they
    carry 707.0259 mm2 which is 3.460% of the band's area, and the worst of them is 2.9036 nm off
    its line. The cull changes nothing on this axis in this band: band-only reads the same 12
    planes and the same fit.

    THE x REFUSAL IS THE ACCEPTANCE TEST. Its best uniform pitch is 100.703075 um, it scores a
    phase concentration of 0.9539 - higher than the whole-part z lattice's 0.9460, which IS
    answered - and it is refused at 65.495% of 17,070.3984 mm2, with a worst plane 49.0297 um off
    the lattice and plane phases spread from -0.4864 to +0.4869 of a pitch, mean absolute offset
    7.5398 um. It is refused at every tolerance in the scan, so the refusal is not an artifact of
    one clustering tolerance: in the band, 2,475 planes at 0.02 um (best 1.250054 um, 55.624%),
    2,200 at 0.1 um (1.250054, 55.529%), 1,558 at 0.5 um (100.703280, 65.637%), 1,184 at 2 um
    (100.703075, 65.495%) and 1,036 at 5 um (100.702296, 65.528%). Whole-part x is the same story
    one step worse, 55.965% at 1,225 planes, and its 0.02 um row is the shape of the degenerate
    end of the search: 2,529 planes, best pitch 0.003725 um, 46.698%.

    y IN THE BAND IS ONE PLANE, and that is the band's own doing: the coolant floor at
    21.610178 mm is in it and the fin tops at 23.110177 mm are 177 nm ABOVE `BAND_HI`
    (23.110000 mm), so they are cut. Whole-part y has 9 planes at 21.610178, 23.110177, 24.110178,
    28.146178, 33.446178, 33.946179, 40.446177, 50.686151 and 52.183316 mm, and the best lattice
    over them rests on exactly TWO - 28.146178 and 33.446178, 5.300000 mm apart, hence a pitch of
    that over 8 - at a 0.0000 nm residual which is arithmetic and not a measurement. Those two
    carry 78.788% of the y-normal area, so this axis misses both bars and the inlier count is the
    one that fires. The worst of the seven planes it does not explain is 287.501 um off it.

    EARLIER PASSES ON THIS PART DISAGREE WITH THE PLANE COUNTS and the provenance is why: one read
    22 z planes in the band and another 99 whole-part. This instrument reads 12 and 64 at 2 um, 12
    and 96 at 0.02 um, and the 12 does not move for any tolerance, any angle, the cull, splitting
    the walls by which way they face (6 planes face +z and 6 face -z, and they are the same 12
    coordinates) or using the triangles' vertices instead of their centroids (6,996 coordinates,
    still 12 planes). I cannot reproduce the 22 from this file and I am not going to guess what
    produced it.

    Returns a dict. `pitch_m` is None on every refusal and `why` then says what was measured and
    which bar it missed; `why` is "" when there is an answer.
    """
    import numpy as np

    src = (stl_path_or_triangles if isinstance(stl_path_or_triangles, (str, Path))
           else f"{len(stl_path_or_triangles)} triangles")
    tris = (_stl_triangles(stl_path_or_triangles)
            if isinstance(stl_path_or_triangles, (str, Path))
            else np.asarray(stl_path_or_triangles, dtype=float))
    if tris.ndim != 3 or tris.shape[1:] != (3, 3):
        raise ValueError(f"expected an (n, 3, 3) triangle array or an STL path, got shape "
                         f"{tris.shape} from {src}")
    out: dict = {"axis": int(axis), "angle_deg": float(angle_deg), "band": band,
                 "depth_axis": int(depth_axis), "cluster_tol_m": float(cluster_tol_m),
                 "triangles": int(len(tris)), "planes": [], "n_planes": 0,
                 "pitch_m": None, "phase_m": None, "residual_m": None, "residual_all_m": None,
                 "area_share": None, "source": str(src), "why": ""}
    lo_t, hi_t = tris.min(axis=1), tris.max(axis=1)
    keep = np.ones(len(tris), dtype=bool)
    if band is not None:
        keep &= ((hi_t[:, depth_axis] >= band[0] - 1e-9)
                 & (lo_t[:, depth_axis] <= band[1] + 1e-9))
    if cull_box is not None:
        clo, chi = cull_box
        for i in range(3):
            keep &= (hi_t[:, i] >= clo[i]) & (lo_t[:, i] <= chi[i])
    out["kept_triangles"] = int(keep.sum())
    if not keep.any():
        out["why"] = (f"{src} has no triangle left after the band "
                      + (f"{band[0] * 1e3:.6f} to {band[1] * 1e3:.6f} mm on axis {depth_axis}"
                         if band is not None else "(none asked for)")
                      + (" and the cull box" if cull_box is not None else "")
                      + ", so there is no surface here to find a lattice on")
        return out
    t = tris[keep]
    nvec = 0.5 * np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    unit, area = _unit_and_area(nvec)
    cent = t.mean(axis=1)
    out["area_m2"] = float(area.sum())
    sel = (area > 0) & (np.abs(unit[:, axis]) > np.cos(np.radians(angle_deg)))
    out["axis_triangles"] = int(sel.sum())
    out["axis_area_m2"] = float(area[sel].sum())
    out["axis_area_share"] = (float(area[sel].sum() / area.sum()) if area.sum() > 0 else 0.0)
    if not sel.any():
        out["why"] = (f"no triangle of {src} has a non-zero area and a normal within "
                      f"{angle_deg:g} degrees of axis {axis}, out of {int(keep.sum()):,} kept, so "
                      f"this axis has no plane set to fit. An axis a part has no walls normal to "
                      f"has no pitch, and that is not the same as a pitch it failed to find")
        return out
    pos, wt, cnt = _plane_clusters(cent[sel, axis], area[sel], cluster_tol_m)
    out["planes"] = [(float(p), float(w)) for p, w in zip(pos, wt)]
    out["plane_members"] = [int(c) for c in cnt]
    out["n_planes"] = int(len(pos))
    if scan:
        rows = []
        for f in LATTICE_TOL_SCAN:
            tol = f * cluster_tol_m
            p2, w2, _ = _plane_clusters(cent[sel, axis], area[sel], tol)
            fit2 = _lattice_fit(p2, w2, div_max=div_max, resid_frac=resid_frac,
                                tol_cap_m=tol_cap_m) if len(p2) >= min_planes else None
            rows.append((float(tol), int(len(p2)),
                         None if fit2 is None else float(fit2["pitch_m"]),
                         None if fit2 is None else float(fit2["area_share"])))
        out["plane_scan"] = rows
    if len(pos) < min_planes:
        extra = ""
        if len(pos) == 2:
            extra = (f" Their one gap is {(pos[1] - pos[0]) * 1e6:.6f} um and that is the whole of "
                     f"what can be said: a uniform lattice through two planes fits them EXACTLY at "
                     f"their own gap whatever that gap is, so it would be a zero residual on any "
                     f"input and not a measurement.")
        out["why"] = (f"axis {axis} of {src} has {len(pos)} plane(s) normal to it, measured at a "
                      f"{cluster_tol_m * 1e6:.4f} um clustering tolerance and within "
                      f"{angle_deg:g} degrees of the axis, and a pitch needs {min_planes}."
                      + extra)
        return out
    fit = _lattice_fit(pos, wt, div_max=div_max, resid_frac=resid_frac, tol_cap_m=tol_cap_m)
    if fit is None:
        out["why"] = (f"the {len(pos)} planes normal to axis {axis} of {src} produced no fit: "
                      f"no positive gap between consecutive planes, so there was no candidate "
                      f"pitch to try. Clustering at {cluster_tol_m * 1e6:.4f} um should make that "
                      f"impossible, and it is reported here rather than raised")
        return out
    d = fit.pop("offsets")
    inl = fit.pop("inlier")
    out.update(fit)
    out["inlier_planes"] = int(inl.sum())
    out["outlier_planes"] = int(len(pos) - inl.sum())
    # The twenty worst, because the list is for reading and a part can put hundreds of planes off
    # a lattice; `outlier_planes` is the count and this is a sample of it.
    out["outliers"] = sorted(((float(pos[i]), float(wt[i]), float(d[i]))
                              for i in range(len(pos)) if not inl[i]),
                             key=lambda r: -abs(r[2]))[:20]
    if int(inl.sum()) < min_planes:
        for k in ("pitch_m", "phase_m", "residual_m", "residual_all_m", "area_share"):
            out[k] = None
        out["rejected"] = dict(fit)
        out["why"] = (
            f"the best lattice over the {len(pos)} planes normal to axis {axis} of {src} rests on "
            f"{int(inl.sum())} of them, and {min_planes} is the fewest that can disagree with a "
            f"uniform pitch. Its {fit['pitch_m'] * 1e6:.6f} um accounts for "
            f"{fit['area_share']:.3%} of the axis-normal area at a "
            f"{fit['residual_m'] * 1e9 if fit['residual_m'] is not None else float('nan'):.4f} nm "
            f"residual, and that residual is arithmetic rather than a measurement: a uniform "
            f"lattice through {int(inl.sum())} plane(s) fits them exactly whatever their spacing")
        return out
    if fit["area_share"] < area_floor:
        miss = (f"below the {area_floor:.0%} floor, against the {fit['null_share']:.3%} a plane "
                f"set at a random phase would land inside that tolerance by accident")
        # EVERY TOP-LEVEL NUMBER GOES BACK TO None, and the fit moves to `rejected`. A caller that
        # reads `area_share` without reading `pitch_m` would otherwise be handed 0.655 as though
        # something had been measured about a lattice, and there is no lattice.
        for k in ("pitch_m", "phase_m", "residual_m", "residual_all_m", "area_share"):
            out[k] = None
        out["rejected"] = {k: fit[k] for k in ("pitch_m", "phase_m", "tol_m", "residual_m",
                                               "residual_all_m", "area_share", "null_share",
                                               "phase_concentration", "span_m", "lines",
                                               "occupancy")}
        out["why"] = (
            f"the {len(pos)} planes normal to axis {axis} of {src} are not on a uniform lattice. "
            f"The best pitch the {len(pos) - 1} gaps offer is {fit['pitch_m'] * 1e6:.6f} um, and "
            f"it accounts for {fit['area_share']:.3%} of the {out['axis_area_m2'] * 1e6:.4f} mm2 "
            f"of axis-normal area within {fit['tol_m'] * 1e6:.4f} um of a lattice line, which is "
            f"{miss}. The worst plane is {fit['residual_all_m'] * 1e6:.4f} um off it and the plane "
            f"phases run {np.min(d) / fit['pitch_m']:+.4f} to {np.max(d) / fit['pitch_m']:+.4f} of "
            f"a pitch, mean absolute offset {float(np.abs(d).mean()) * 1e6:.4f} um. Measured at a "
            f"{cluster_tol_m * 1e6:.4f} um clustering tolerance and {angle_deg:g} degrees; "
            f"`plane_scan` carries the other tolerances. A best fit on a part whose features are "
            f"not on a lattice is a number belonging to nothing, so there is none")
        return out
    out["why"] = ""
    return out


def open_face_areas(polymesh: str | Path, patch: str) -> dict:
    """How much of `patch` sits on each of the six faces of the mesh's bounding box, by area.

    Returns {"xmin": m2, "xmax": m2, ...}, with a key only for the faces that carry some.

    WHAT IT IS FOR. The outer boundary of a body-fitted coolant region is one patch, and the ends
    of the channels are whichever part of it lies on a face of the domain. Which face that is
    depends on which way the fins run, and that is not something to assume: measured on the
    reference window, xmin came back as 100% open and xmax as 0%, because the fins run along z and
    a cut at one x lands wholly in a channel or wholly in a fin.

    Areas, not face counts. A count is biased by refinement - the across-channel axis here is 13
    times finer than the other two - so the face with the most faces on it is not the face with
    the most area.
    """
    import numpy as np

    pm = Path(polymesh)
    pts = read_points(pm)
    conn, sizes = read_faces(pm)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    text = (pm / "boundary").read_text(errors="replace")
    m = re.search(
        r"^\s{4}" + re.escape(patch) + r"\s*$\s*\{(?:[^{}]*?)\bnFaces\s+(\d+);"
        r"(?:[^{}]*?)\bstartFace\s+(\d+);", text, re.M | re.S)
    if not m:
        raise ValueError(f"{pm}/boundary has no patch {patch!r}")
    count, start = int(m.group(1)), int(m.group(2))
    off = np.concatenate(([0], np.cumsum(sizes)))
    out: dict[str, float] = {}
    for k in range(count):
        f = start + k
        idx = conn[off[f]:off[f] + sizes[f]]
        poly = pts[idx]
        c0 = poly.mean(axis=0)
        area = 0.0
        centre = np.zeros(3)
        for j in range(len(poly)):
            tri = np.cross(poly[j] - c0, poly[(j + 1) % len(poly)] - c0)
            mag = float(np.linalg.norm(tri)) / 2.0
            area += mag
            centre += mag * (poly[j] + poly[(j + 1) % len(poly)] + c0) / 3.0
        if area <= 0.0:
            continue
        centre /= area
        for i, ax in enumerate("xyz"):
            for edge, side in ((lo[i], "min"), (hi[i], "max")):
                if abs(centre[i] - edge) < 1e-7:
                    out[f"{ax}{side}"] = out.get(f"{ax}{side}", 0.0) + area
    return out


def flow_axis(areas: dict) -> tuple[str, float, float]:
    """Which axis the channels run along, from `open_face_areas`.

    The flow axis is the one whose BOTH opposite faces carry open area: a channel cut square
    across has two ends. An axis with area at one end and nothing at the other is an axis the
    channels do not run along - that is the signature of a cut that landed inside one channel.

    Returns (axis, area at min, area at max). Raises if no axis has both ends open, because then
    the region has no two ends to drive it between and a solver would find it sealed.
    """
    best = None
    for ax in "xyz":
        a, b = areas.get(f"{ax}min", 0.0), areas.get(f"{ax}max", 0.0)
        if min(a, b) <= 0.0:
            continue
        if best is None or min(a, b) > min(best[1], best[2]):
            best = (ax, a, b)
    if best is None:
        shown = ", ".join(f"{k} {v * 1e6:.4f} mm2" for k, v in sorted(areas.items())) or "none"
        raise ValueError(
            "no axis has open area at both ends, so this region has no two ends to drive it "
            f"between and a solver will find it sealed. Open faces: {shown}")
    return best


#: How many faces one vectorised block gathers at a time.
#:
#: SWEPT, NOT GUESSED, and swept DOWN as well as up. The sweep that first chose 100,000 started at
#: 50,000, so its floor was the chosen value's own neighbourhood and the real optimum was below
#: the range it looked at. Re-swept 2026-12-02 in WSL (32 logical cores, 15 GB) on
#: `runs/unit_cell_100um-4across/constant/polyMesh`, 1,915,210 internal faces, best of three
#: repeats, peak RSS from `ru_maxrss` in a FRESH PROCESS PER SIZE because that mark cannot be
#: reset. `ru_maxrss` is in KiB, so the peak column below is MiB; the arrays were pre-loaded from
#: .npy, so 130 MiB of every peak is the mesh itself and not the block:
#:
#:     block       1,000   0.462 s   4,143,660 faces/s   peak  232 MiB
#:     block       2,500   0.384 s   4,993,178 faces/s   peak  233 MiB
#:     block       5,000   0.383 s   5,000,228 faces/s   peak  234 MiB
#:     block      10,000   0.343 s   5,581,206 faces/s   peak  235 MiB   <- shipped
#:     block      25,000   0.418 s   4,579,619 faces/s   peak  240 MiB
#:     block      50,000   0.415 s   4,613,042 faces/s   peak  249 MiB
#:     block     100,000   0.438 s   4,371,338 faces/s   peak  250 MiB
#:     block     200,000   0.444 s   4,309,094 faces/s   peak  268 MiB
#:     block     500,000   0.607 s   3,155,080 faces/s   peak  305 MiB
#:     block   1,000,000   0.600 s   3,194,450 faces/s   peak  393 MiB
#:     whole mesh          0.662 s   2,895,196 faces/s   peak  554 MiB
#:
#: THE OPTIMUM IS AN INTERIOR ONE AND IT IS A PLATEAU. 1,000 is slower than 2,500, so this is a
#: minimum and not another edge. A second pass at best of five put 5,000 to 20,000 inside the
#: repeat-to-repeat spread of each other - 0.350, 0.337, 0.370, 0.354, 0.378 s at 5,000, 7,500,
#: 10,000, 15,000 and 20,000 - while 30,000 and 100,000 came out at 0.398 and 0.407 s.
#:
#: 10,000 IS THE MIDDLE OF THAT PLATEAU, AND NOT THE FASTEST SIZE EVERYWHERE. An earlier version of
#: this note said it was the fastest size in both passes. The second pass printed right above
#: refutes that, so the claim is withdrawn rather than restated. What the two passes show:
#:
#:   - pass one, best of three: 10,000 WINS OUTRIGHT at 0.343 s, ahead of 5,000 at 0.383 s and
#:     25,000 at 0.418 s, and ahead of every other size in the table.
#:   - pass two, best of five: 10,000 comes FOURTH OF FIVE at 0.370 s. 7,500 at 0.337 s is 9.8%
#:     faster, 5,000 at 0.350 s is 5.7% faster and 15,000 at 0.354 s is 4.5% faster. Of those
#:     five, only 20,000, at 0.378 s, is slower than 10,000. The pass measured two sizes above
#:     the band as well, 30,000 at 0.398 s and 100,000 at 0.407 s, and 10,000 beats both.
#:
#: THAT ORDERING IS NOT A RANKING. It comes from the same pass that found 5,000 to 20,000 inside
#: each other's repeat-to-repeat spread, so inside the band it cannot separate the sizes it lists,
#: and 7,500 beating 10,000 by 0.033 s is a difference that pass has already said it cannot
#: resolve. So the reason to ship 10,000 is NOT that it is fastest everywhere. It is that it sits
#: in the MIDDLE of the plateau rather than at an edge, so a faster or slower box moves it onto
#: sizes the sweep measured instead of off the end of them, and it is the size that wins both
#: best-of-three sweeps outright, on two meshes 6x apart in size.
#:
#: WHAT BOTH PASSES DO SEPARATE is the plateau from 100,000: 10,000 beats 100,000 by 27.7% in pass
#: one, 0.343 against 0.438 s, and by 10.0% in pass two, 0.370 against 0.407 s. That is the 10% to
#: 28% over 100,000, and it is a gap the whole band has, not one 10,000 owns alone.
#:
#: CONFIRMED ON A SECOND, 6x LARGER MESH, `runs/unit_cell_100um-8across`, 11,446,106 internal
#: faces, best of three: 2,500 -> 2.593 s, 5,000 -> 2.293 s, 10,000 -> 2.165 s, 20,000 -> 2.470 s,
#: 50,000 -> 2.749 s, 100,000 -> 2.580 s, 500,000 -> 3.557 s, whole mesh -> 3.590 s. Same winner,
#: so 10,000 is not an artefact of one mesh's size.
#:
#: A BIGGER BLOCK IS SLOWER, not faster. The gathered (block, nverts, 3) coordinate array is
#: 960 kB of quads at 10,000 and 9.6 MB at 100,000, so the small block stays in cache and the
#: large one streams from memory on every one of the four vertex passes.
#:
#: AND THE WHOLE MESH AT ONCE IS NOT AN OPTION. A gathered quad is 4 verts x 3 coords x 8 B = 96 B.
#: The plate's root mesh has 59,058,510 cells and about 177 M internal faces, so the coordinate
#: array alone is 177e6 x 96 B = 17.0 GB, and the gather also holds TWO int64 (m, 4) index arrays
#: at once - the `off[k] + arange(nv)` index and the `conn[...]` it feeds - at 177e6 x 4 x 8 B =
#: 5.7 GB each, so an unblocked gather would ADD 17.0 + 5.7 + 5.7 = 28.3 GB on a 15 GB box. That is
#: memory the per-face loop never needed, so a reader with no block would have traded 2.5 hours for
#: an OOM.
#: THAT ARITHMETIC IS CHECKED AGAINST A MEASUREMENT, not only projected: on the 11,446,106-face
#: mesh above, which is 99.5% quads, gathering the whole mesh at once peaked at 3,031 MiB against
#: 1,199 MiB at block 10,000, a delta of 1,832 MiB = 1.92 GB, where the same formula predicts
#: 1.099 + 0.366 + 0.366 = 1.83 GB. Within 5%, and the 5% is the non-quad groups and the
#: `nonzero`/fancy-index temporaries the gather allocates beside the three arrays counted here.
#:
#: BUT THAT 28.3 GB IS NOT THE PEAK, AND THE PEAK IS NOT THE ARRAYS AT ALL. An earlier version of
#: this note read "for a peak of ... 28.3 GB" and had the whole-mesh gather as the reason a
#: measurement peaks where it does. The gather arithmetic above survives as what an unblocked
#: gather would COST; the mechanism does not, and is withdrawn rather than restated. WHAT WAS
#: ACTUALLY MEASURED is the stage split `read_faces` RECORDS IN ITS OWN DOCSTRING. "Records" and
#: not "prints": this module has no `print(`, no `logging` and no `perf_counter` in it at all.
#: Which mesh, how big it was and what each stage cost are all stated THERE and deliberately not
#: here, for the reason below.
#:
#: THAT TABLE IS DELIBERATELY NOT RESTATED HERE, and the reason is measured. A copy of it did sit
#: here, 800 lines below the original, and `test_the_parse_peak_constant_is_the_measurement_it_
#: cites` reads the figure with `re.search`, which takes the FIRST match. So the copy was unguarded:
#: changing the peak figure, or the mesh size, IN THE COPY left the whole suite green, while the
#: same two edits to the original fail it. A pasted
#: measurement that nothing reads goes stale in silence the next time the real one is re-run, and a
#: second source of truth for a measurement has cost this tree time twice already. What this
#: paragraph actually reasons from is two figures out of that table, and both are stated below in
#: the sentences that use them: `face_geometry` is 11.2% of the run, and the peak RSS is 14.598x
#: the faces file.
#:
#: The peak is ONE number for the whole measurement: that run
#: did not break the peak down per stage, so which objects are resident at the peak is not
#: something it measured and nothing here names any. What it does separate is the stages, and
#: `face_geometry` - the only one a block size touches - is 11.2% of a run whose peak is 14.598x an
#: input it never reads. So the peak is not the block's to move, and the sweep table above says
#: how little the block moves a peak even where it does act: 232 to 250 MiB across block 1,000 to
#: 100,000, two decades of block size for 18 MiB, in a process the parse never ran in at all
#: because those arrays came from .npy.
#:
#: CONSISTENT WITH THE OTHER MEMORY FIGURE IN THIS MODULE, by arithmetic and not by a second
#: measurement: the plate root mesh's `faces` is 6.9e9 bytes as this tree states it, and 6.9 GB at
#: 14.598x is 100.7 GB, against the "about 99 GB to read" that `cell_from_patch_areas` quotes for
#: that same mesh. 1.7% apart, so one claim at the precision "about" carries. An earlier version
#: of this line called the 99 GB "14.598x a 6.8 GB `faces`", and 6.8 GB was the 99 divided back by
#: 14.598, so it could not have disagreed with the figure it was offered as a check on. The
#: tree's own 6.9e9 can disagree, and does not. That 99 GB is a parse bill too.
#:
#: SO BLOCKING IS NOT WHAT KEEPS THE PLATE INSIDE MEMORY. The parse peak is past every box named in
#: this module before the block is reached at all. What the block buys is 28.3 GB NOT stacked on
#: top of that peak. Whoever wants the whole measurement to fit in less memory should go at the
#: tokeniser, which is where `read_faces` already sends the next person for the time.
#:
#: AND BLOCKING COSTS NOTHING IN THE ANSWER. Every size in both sweeps above produced the same
#: sha256 over the raw float64 bytes of both output arrays - bit for bit, 11 sizes on one mesh and
#: 8 on the other - because every face's arithmetic reads only its own vertices.
FACE_BLOCK = 10_000


def face_geometry(points, conn, off, first: int, count: int, *, block: int = FACE_BLOCK):
    """Per-face centroid and area vector for faces `[first, first + count)`, by Newell's method.

    THE ONE PIECE OF THIS ARITHMETIC. `patch_geometry` and `internal_faces` both call it, because
    two hand-written copies of a Newell sum are two things that drift, and a drift here is a wrong
    cell size and a wrong wall position with nothing to compare them against.

    Newell and not a triangle cross product: a snapped wall face can have more than three vertices
    and need not be planar, and Newell's normal is the exact area vector of the polygon either way.

    WHY IT IS VECTORISED. py-spy caught the live plate measurement inside
    `_mean (numpy/core/_methods.py:181)` <- `internal_faces` <- `cell_pitch`. The old reader walked
    faces ONE AT A TIME in Python - two numpy calls and an `nverts`-iteration inner loop per face -
    and ran at about 20,000 faces/s on the plate box. At 177 M internal faces that is about 2.5 h
    for ONE number, and the interface patch alone, 4,434,103 faces, was 220 s.
    MEASURED 2026-12-02 against the old loop on IDENTICAL faces of a real mesh,
    `runs/unit_cell_100um-4across/constant/polyMesh`, in WSL, four runs because the spread is wide:
    300,000 internal faces 3.54 to 4.87 s -> 0.070 to 0.096 s, which is 62k to 85k faces/s against
    3.1 M to 4.0 M, a 43.6x to 59.8x speedup; the 67,604 face `xmin` patch 0.76 to 0.96 s ->
    0.012 to 0.017 s, 46.7x to 62.6x. All of it bit-identical, centroid, unit normal and area.

    GROUPED BY VERTEX COUNT, because a real mesh is not all quads. The same mesh carries 68
    triangles, 2,059,878 quads, 7,136 pentagons and 1,300 hexagons, so the grouping is not a
    hypothetical. MEASURED 2026-12-02 over all 28 ASCII polyMeshes under `runs/`, 2.7 MB to
    594.1 MB of `faces`: the HIGHEST per-face vertex count anywhere on this box is EIGHT. Nine of
    the 28 carry an octagon at all, between 2 and 280 of them, and the 280 is
    `manifold_two_level-5across` and `p_manifold_two_level_5`, which have the same 5,433,386-face
    distribution. An earlier version of this note said `refineMesh`'s transition
    cells make faces of 67 vertices; no mesh here has one, so that number is withdrawn rather than
    restated. One `(m, nverts, 3)` array per vertex count keeps every count exact whatever the
    maximum turns out to be, which is the point of grouping rather than padding: there is no fill
    value anywhere, so there is nothing for a short face to be polluted by.

    BIT-IDENTICAL TO THE OLD LOOP, and two choices here are the whole reason it holds. Both were
    MEASURED on random float64 coordinates at this part's 0.03 m scale, not assumed:

    1. The Newell sum accumulates over the VERTEX INDEX with `+=` across faces, in source order,
       which is the order the old `n[0] += ...` loop used. `np.sum` over the vertex axis instead
       DIFFERED in 774 of 12,000 floats by up to 2.6e-18, because numpy's pairwise summation
       reorders the addition. That is the trap this loop exists to avoid.
    2. `V.mean(axis=1)` on an `(m, nverts, 3)` array IS bit-identical to the old per-face
       `v.mean(axis=0)` on `(nverts, 3)`: checked for nverts 3, 4, 5, 6 and 8, which are the counts
       the meshes here actually carry, and at a SYNTHETIC 67 as a robustness case, at m from 10 to
       2,000,000, identical in every case. Neither reduction runs along the contiguous axis, so
       neither takes numpy's pairwise path.

    AND THIS IS NO LONGER WHERE THE TIME GOES. The parse is: see the stage split in `read_faces`,
    which is 80.0% of a whole-mesh measurement against this helper's 11.2%.
    """
    import numpy as np
    cent = np.zeros((count, 3))
    nvec = np.zeros((count, 3))
    if count <= 0:
        return cent, nvec
    if first < 0:
        # A NEGATIVE FIRST IS A WRAPPED RANGE, NOT A SHORT ONE, and it is the one case the old
        # per-face loop was SILENT about. MEASURED 2026-12-02 against a retyped copy of that loop
        # on 10 mixed faces, numpy 1.26.4 in WSL: `first=-1, count=3` raised nothing. `off[-1]` is
        # the LAST offset, so `conn[off[-1]:off[0]]` is an empty slice, and the face came back with
        # an all-NaN centroid and a zero area vector behind two RuntimeWarnings nobody reads
        # ("Mean of empty slice.", "invalid value encountered in divide"). NaN clears every bar in
        # `gates.py`, so this is refused here rather than wrapped.
        raise ValueError(f"face index {first} is negative, so it would read the offsets from the "
                         f"END of the list and come back as an empty vertex slice with a NaN "
                         f"centroid. A wrapped range is not a result")
    if first + count + 1 > len(off):
        # A RANGE THE OFFSETS DO NOT COVER IS AN ERROR, not a result. Here the per-face loop raised
        # IndexError, which was at least loud; a numpy slice silently comes back SHORT, and a short
        # slice would leave the tail of `cent` and `nvec` at the zeros they were initialised to -
        # faces at the origin with no area, which `offaxis_share` and `cell_from_patch_areas` would
        # then average in without a word.
        raise ValueError(f"faces [{first}, {first + count}) need {first + count + 1} offsets and "
                         f"{len(off)} were given. A short offset list is not a result: the faces "
                         f"past its end would read as zero-area faces at the origin")
    # The vertex count per face, off the offsets rather than off `sizes`, so the only connectivity
    # this helper needs is what it was handed.
    nverts = off[first + 1:first + count + 1] - off[first:first + count]
    step = max(1, int(block))
    for s0 in range(0, count, step):
        grp = nverts[s0:s0 + step]
        for nv in np.unique(grp):
            nv = int(nv)
            rows = np.nonzero(grp == nv)[0]
            # A pure gather: `off[k] + arange(nv)` is exactly `conn[off[k]:off[k + 1]]` for a face
            # of nv vertices, so no arithmetic happens before the Newell sum does.
            starts = off[first + s0 + rows]
            V = points[conn[starts[:, None] + np.arange(nv, dtype=np.int64)[None, :]]]
            cent[s0 + rows] = V.mean(axis=1)
            N = np.zeros((len(rows), 3))
            for q in range(nv):
                A = V[:, q, :]
                B = V[:, (q + 1) % nv, :]
                N[:, 0] += (A[:, 1] - B[:, 1]) * (A[:, 2] + B[:, 2])
                N[:, 1] += (A[:, 2] - B[:, 2]) * (A[:, 0] + B[:, 0])
                N[:, 2] += (A[:, 0] - B[:, 0]) * (A[:, 1] + B[:, 1])
            nvec[s0 + rows] = 0.5 * N
    return cent, nvec


def _unit_and_area(nvec):
    """A face's unit normal and scalar area from its area vector, guarding the zero-area face.

    THE GUARD IS NOT COSMETIC. A degenerate face - a repeated vertex, a collapsed sliver - has a
    zero area vector, and `nvec / 0` is NaN in every component. NaN clears every bar in `gates.py`
    because a comparison against NaN is False in both directions, which is the exact failure class
    `read_points` refuses non-finite coordinates for. A zero-area face gets a zero unit normal,
    which is the honest answer: it has no direction.
    """
    import numpy as np
    area = np.linalg.norm(nvec, axis=1)
    unit = nvec / np.where(area[:, None] > 0, area[:, None], 1.0)
    return unit, area


def patch_geometry(polymesh: Path, patch: str) -> Patch:
    """One patch's per-face centroid, unit normal and area, by Newell's method.

    The arithmetic is `face_geometry`, shared with `internal_faces`. This function's own job is
    only to find where in `faces` the patch starts and how many faces it owns.
    """
    import numpy as np
    polymesh = Path(polymesh)
    P = read_points(polymesh)
    conn, sizes = read_faces(polymesh)
    bnd = read_boundary(polymesh)
    if patch not in bnd:
        raise KeyError(f"no patch {patch!r} in {polymesh}; have {sorted(bnd)}")
    nf, sf = bnd[patch]
    off = np.zeros(len(sizes) + 1, dtype=np.int64)
    np.cumsum(sizes, out=off[1:])
    cent, nvec = face_geometry(P, conn, off, sf, nf)
    unit, area = _unit_and_area(nvec)
    return Patch(patch, cent, unit, area)


#: How close two face areas have to be, relatively, to count as the same area. The fluid region is
#: reported by checkMesh at max skewness 1.80e-12 and max non-orthogonality 0, so a lattice's faces
#: agree far tighter than this; 1e-3 is loose enough that a real snapped mesh is not refused for
#: rounding and tight enough that two genuinely different cell sizes are two populations.
AREA_SAME_REL = 1.0e-3

#: What share of one axis's faces must sit at that axis's modal area before the region is treated as
#: a lattice. Below this the cell is refused rather than averaged, because an average over two
#: populations is a number belonging to neither.
AREA_POP_FLOOR = 0.95

#: How far a face normal may be from an axis and still count as normal to it.
AREA_AXIS_DEG = 1.0


def cell_from_patch_areas(p: Patch, *, rel_tol: float = AREA_SAME_REL,
                          pop_floor: float = AREA_POP_FLOOR,
                          angle_deg: float = AREA_AXIS_DEG) -> dict:
    """The cell edges along all three axes, from one patch's face areas.

    For an axis-aligned box cell an x-normal face has area dy*dz, a y-normal face dx*dz and a
    z-normal face dx*dy, so dx = sqrt(A_y * A_z / A_x) and likewise for the other two. Every input
    is a reading off the mesh; no planned or requested figure enters.

    WHY NOT `cell_pitch`. That counts internal face planes and divides the span by the count, which
    needs the planes to tile the span. They do on the root mesh, which costs about 99 GB to read,
    and they do not on a region, where they stop at every wall - measured, 6.78 cells across a
    channel whose true count is 13. This reads a patch, which is what the rest of the measurement
    already reads.

    THE PRECONDITION IS MEASURED, NOT ASSUMED. The arithmetic holds only for a lattice, so each
    axis's faces must have one area. The share at the modal area is reported either way, and a
    region whose faces are not one population per axis is refused with that share in the reason.

    Returns `cell_m` as a 3-tuple, or None with `why` set, plus the per-axis evidence.
    """
    import numpy as np

    # `getattr`, because this is a measurement and it must not fall over for want of a label: a
    # Patch-shaped object without a name is still something whose areas can be read.
    name = getattr(p, "name", "the patch")
    out: dict = {"cell_m": None, "axes": [], "faces": int(len(p.area)), "why": ""}
    if not len(p.area):
        out["why"] = f"patch {name!r} has no faces, so it has no areas to read a cell from"
        return out

    cos_lim = np.cos(np.radians(angle_deg))
    nrm = np.asarray(p.normal, dtype=float)
    area = np.asarray(p.area, dtype=float)
    modal = []
    aligned_any = np.zeros(len(area), dtype=bool)
    for axis in range(3):
        keep = np.abs(nrm[:, axis]) > cos_lim
        aligned_any |= keep
        a = area[keep]
        rec: dict = {"axis": axis, "faces": int(keep.sum())}
        if not len(a):
            rec.update({"modal_area_m2": None, "share": 0.0, "spread_rel": None})
            modal.append(None)
            out["axes"].append(rec)
            continue
        med = float(np.median(a))
        near = np.abs(a - med) <= rel_tol * max(abs(med), 1e-300)
        share = float(near.mean())
        sel = a[near] if near.any() else a
        rec.update({"modal_area_m2": float(np.mean(sel)),
                    "share": share,
                    "spread_rel": float((a.max() - a.min()) / max(abs(med), 1e-300))})
        modal.append(rec["modal_area_m2"] if share >= pop_floor else None)
        out["axes"].append(rec)

    out["axis_aligned_share"] = float(aligned_any.mean())
    missing = [r["axis"] for r in out["axes"] if r["faces"] == 0]
    if missing:
        out["why"] = (
            f"patch {name!r} has no faces normal to axis/axes {missing} within {angle_deg:g} "
            f"degrees, so the area of a face on that axis is unknown and the cell cannot be "
            f"solved. Face counts by axis: "
            f"{[(r['axis'], r['faces']) for r in out['axes']]}")
        return out
    weak = [(r["axis"], round(r["share"], 4)) for r in out["axes"] if r["share"] < pop_floor]
    if weak:
        out["why"] = (
            f"patch {name!r} is not one area per axis, so its cells are not one size and this "
            f"arithmetic would return a number belonging to neither: axis/share at the modal area "
            f"{weak}, against a floor of {pop_floor:g} at a relative tolerance of {rel_tol:g}. "
            f"Spreads by axis: "
            f"{[(r['axis'], None if r['spread_rel'] is None else round(r['spread_rel'], 6)) for r in out['axes']]}")
        return out

    ax, ay, az = modal
    out["cell_m"] = (float(np.sqrt(ay * az / ax)),
                     float(np.sqrt(ax * az / ay)),
                     float(np.sqrt(ax * ay / az)))
    return out


#: One octree refinement level halves BOTH in-plane edges of a face, so one level is a factor of
#: exactly 4 in face AREA. A graded patch's areas therefore sit on a 4**k ladder, and this is the
#: base `cell_from_face_rungs` groups them by. It is the mesher's own arithmetic (hexRef8 splits a
#: cell in all three directions) and not a fitted figure.
RUNG_RATIO = 4.0

#: How wide the dominant rung's OWN area distribution may be, as an interquartile spread over its
#: median, before that median stops being the lattice area.
#:
#: THE RUNG SHARE ALONE IS NOT ENOUGH, and this is the one way the ladder can lie. Two cell sizes
#: less than a factor of two apart in LENGTH land in the same 4**k rung, and then the rung's median
#: sits between them - a number belonging to neither, which is exactly what `cell_from_patch_areas`
#: refuses to return. An octree cannot produce that (its levels are a factor of 4 in area, so two
#: sizes are always two rungs apart and the share floor catches them), but a graded block or an
#: anisotropic base can, so the spread is measured rather than assumed.
#:
#: MEASURED ON TEN REAL ARMS against each arm's own blockMeshDict + snappyHexMeshDict control,
#: 16 December (`/home/rehaan/snapexp_measure/rung_spread.py` and `rung_control.py`). Worst
#: interquartile spread over the three axes, against the worst error in the cell it returned:
#:
#:     arm    worst iqr_rel    worst error vs the control
#:     C4h       0.000835               0.0007%
#:     B6h       0.000837               0.0007%
#:     B6        0.000837               0.0004%
#:     E4        0.010331               0.0000%
#:     B4h       0.015103               0.0357%
#:     B4        0.015195               0.0366%
#:     D3        0.115620               1.7523%
#:     D4        0.123910               1.2288%
#:     H5        0.127728               1.1714%
#:
#: The relation is monotone in the WORST axis, and one bad axis poisons all three edges because the
#: solve couples them: D3's z rung spreads 0.1156 over 298 faces and its x comes out -1.71% while
#: its z comes out +1.74%, which is the signature of a single mis-read area (dx scales as sqrt(Az)
#: and dz as 1/sqrt(Az)). So the bar is bracketed by measurement on BOTH sides - 0.0152 reads right
#: to 0.037% and 0.1156 reads wrong by 1.75%, a 32x step with nothing between them - and 0.05 is
#: the geometric middle of that gap. It is ten arms of one part and it says so.
RUNG_SPREAD_BAR = 0.05


def cell_from_face_rungs(p: Patch, *, pop_floor: float = AREA_POP_FLOOR,
                         spread_bar: float = RUNG_SPREAD_BAR,
                         angle_deg: float = AREA_AXIS_DEG,
                         ratio: float = RUNG_RATIO) -> dict:
    """The cell edges along all three axes, from the patch's face areas ON THE OCTREE LADDER.

    WHY THIS EXISTS: `cell_from_patch_areas` IS A LATTICE RULER AND A BODY-FITTED WALL IS NOT A
    LATTICE. That function needs `AREA_POP_FLOOR` of each axis's faces within `AREA_SAME_REL` of
    one area. A snapped face is not an axis-aligned rectangle - its area is whatever the CAD is -
    so the share collapses and the cell comes back None. Measured on the arms: 0.6888 / 0.6949 /
    0.7669 on C4h against a 0.95 floor, 0.431 / 0.4091 / 0.3352 on B4. **So the gate that judges
    whether a mesh is body-fitted had no bar to judge it against precisely when it WAS**, and
    `gate_chain._gate_across` refused for a missing cell before `gate_across` ever ran.

    WHAT IT DOES INSTEAD. One refinement level is a factor of `ratio` (4) in face area, so the areas
    on one axis of a graded patch sit on rungs of a 4**k ladder anchored at that axis's smallest
    face. Each face is put on its nearest rung, the DOMINANT rung must hold `pop_floor` of the
    axis's faces, and that rung's MEDIAN area is the lattice area - the snap's two-sided smear moves
    the quartiles and leaves the median where the lattice put it. Then the same arithmetic as the
    lattice ruler: dx = sqrt(A_y * A_z / A_x).

    IT IS THE SAME READING WHERE THE OLD ONE WORKS. On arm A, the pure staircase (every axis one
    rung, share 1.0000, interquartile spread exactly 0), the two instruments return the same three
    lengths: 7.5571 x 845.4286 x 99.9997 um, which is also the delivered plate's own plan figure.
    On the nine arms the old one refuses it returns a cell that agrees with each arm's own
    blockMeshDict + snappyHexMeshDict control to 0.0000%-1.7523% (see `RUNG_SPREAD_BAR`).

    EVERY INPUT IS STILL A READING OFF THE MESH. No planned or requested figure enters here either;
    the control above is used to CHECK this function and is not consulted by it.

    Returns `cell_m` as a 3-tuple, or None with `why` set, plus the per-axis ladder as evidence.
    """
    import numpy as np

    name = getattr(p, "name", "the patch")
    out: dict = {"cell_m": None, "axes": [], "faces": int(len(p.area)), "why": ""}
    if not len(p.area):
        out["why"] = f"patch {name!r} has no faces, so it has no areas to read a cell from"
        return out

    cos_lim = np.cos(np.radians(angle_deg))
    nrm = np.asarray(p.normal, dtype=float)
    area = np.asarray(p.area, dtype=float)
    log_ratio = float(np.log(ratio))
    modal: list[float | None] = []
    aligned_any = np.zeros(len(area), dtype=bool)
    for axis in range(3):
        keep = np.abs(nrm[:, axis]) > cos_lim
        aligned_any |= keep
        a = area[keep]
        rec: dict = {"axis": axis, "faces": int(keep.sum())}
        if not len(a):
            rec.update({"modal_area_m2": None, "share": 0.0, "rungs": 0, "dominant_rung": None,
                        "iqr_rel": None})
            modal.append(None)
            out["axes"].append(rec)
            continue
        # THE ANCHOR IS THE AXIS'S OWN SMALLEST FACE, which only sets where the rung boundaries
        # fall. A rogue tiny face shifts every face by the same whole number of rungs and leaves
        # the dominant rung's membership alone; what it can do is straddle one population across
        # two rungs, which LOWERS the share and lands in a refusal. The unsafe direction is closed.
        amin = float(a.min())
        rung = np.rint(np.log(a / amin) / log_ratio).astype(np.int64)
        ks, cnt = np.unique(rung, return_counts=True)
        top = int(cnt.argmax())
        k = int(ks[top])
        share = float(cnt[top]) / float(len(a))
        d = a[rung == k]
        q25, q50, q75 = (float(v) for v in np.percentile(d, [25.0, 50.0, 75.0]))
        iqr_rel = float((q75 - q25) / q50) if q50 > 0 else float("inf")
        rec.update({"modal_area_m2": q50, "share": share, "rungs": int(len(ks)),
                    "dominant_rung": k, "iqr_rel": iqr_rel,
                    "spread_rel": float((a.max() - a.min()) / max(abs(q50), 1e-300))})
        modal.append(q50 if (share >= pop_floor and iqr_rel <= spread_bar) else None)
        out["axes"].append(rec)

    out["axis_aligned_share"] = float(aligned_any.mean())
    missing = [r["axis"] for r in out["axes"] if r["faces"] == 0]
    if missing:
        out["why"] = (
            f"patch {name!r} has no faces normal to axis/axes {missing} within {angle_deg:g} "
            f"degrees, so the area of a face on that axis is unknown and the cell cannot be "
            f"solved. Face counts by axis: "
            f"{[(r['axis'], r['faces']) for r in out['axes']]}")
        return out
    weak = [(r["axis"], round(r["share"], 6)) for r in out["axes"] if r["share"] < pop_floor]
    wide = [(r["axis"], round(r["iqr_rel"], 6)) for r in out["axes"]
            if r["iqr_rel"] is not None and r["iqr_rel"] > spread_bar]
    bad = []
    if weak:
        bad.append(f"no single rung of the {ratio:g}**k area ladder holds {pop_floor:g} of the "
                   f"faces on axis/share {weak}, so this patch carries more than one cell size on "
                   f"that axis and a median over them would belong to neither")
    if wide:
        bad.append(f"the dominant rung's own interquartile spread is over the "
                   f"{spread_bar:g} bar on axis/spread {wide}, so its median is not a lattice area "
                   f"- measured, a spread this wide reads the cell 1.17% to 1.75% wrong")
    if bad:
        out["why"] = (f"patch {name!r}: " + "; ".join(bad) + ". Rungs by axis: "
                      f"{[(r['axis'], r['rungs'], r['dominant_rung']) for r in out['axes']]}")
        return out

    ax, ay, az = modal
    out["cell_m"] = (float(np.sqrt(ay * az / ax)),
                     float(np.sqrt(ax * az / ay)),
                     float(np.sqrt(ax * ay / az)))
    return out


def delivered_cell(p: Patch, **kw) -> dict:
    """The cell the mesh HAS, from whichever of the two rulers can read this patch.

    `cell_from_patch_areas` first, because on a lattice it is exact and its precondition is the
    tighter one; `cell_from_face_rungs` when the lattice ruler refuses, which on this route is the
    normal case and not the exception - a wall ON the CAD is not a lattice.

    THIS IS THE ONLY FUNCTION THE PRODUCT SHOULD CALL for a delivered cell. Both sub-reports come
    back whole under `lattice` and `rungs`, and `instrument` names which one answered, so a reader
    can always see that the lattice ruler refused and why. `cell_m`, `axes` and `faces` keep the
    shape and the meaning `cell_from_patch_areas` published, so every existing consumer of
    `report.regions.<r>.cell` reads the same keys: `axes` stays the LATTICE evidence, because the
    per-axis modal-area share is the figure that says whether these walls are grid-quantised.
    """
    lattice = cell_from_patch_areas(p, **{k: v for k, v in kw.items()
                                         if k in ("rel_tol", "pop_floor", "angle_deg")})
    out: dict = {
        "cell_m": lattice.get("cell_m"),
        "why": "",
        "instrument": "modal_area",
        "faces": lattice.get("faces"),
        "axes": lattice.get("axes") or [],
        "axis_aligned_share": lattice.get("axis_aligned_share"),
        "lattice_why": lattice.get("why") or "",
        "rung_why": "",
        "lattice": lattice,
        "rungs": None,
    }
    if lattice.get("cell_m") is not None:
        return out
    rungs = cell_from_face_rungs(p, **{k: v for k, v in kw.items()
                                       if k in ("pop_floor", "spread_bar", "angle_deg", "ratio")})
    out["rungs"] = rungs
    out["rung_why"] = rungs.get("why") or ""
    out["rung_axes"] = rungs.get("axes") or []
    if rungs.get("cell_m") is not None:
        out["cell_m"] = rungs["cell_m"]
        out["instrument"] = "rung_median"
        return out
    # BOTH REFUSED, so there genuinely is no cell here and the gate's precondition is honest. Both
    # reasons travel: a caller that only saw one of them could not tell a patch with no
    # axis-aligned face from a patch carrying two cell sizes.
    out["instrument"] = ""
    out["why"] = (f"neither cell instrument could read this patch. The lattice ruler says: "
                  f"{lattice.get('why') or 'no reason recorded'}. The octree-ladder ruler says: "
                  f"{rungs.get('why') or 'no reason recorded'}")
    return out


def wall_clusters(p: Patch, axis: int, *, tol: float = CLUSTER_TOL_M,
                  band: tuple[float, float] | None = None,
                  depth_axis: int = 1) -> list[tuple[float, int, float]]:
    """Where the walls normal to `axis` are, as (position, face count, spread).

    A cut-cell mesh puts every wall on a lattice line, so its clusters land on a few positions and
    its channel widths come out multi-modal. A snapped mesh puts them where the CAD does.
    """
    import numpy as np
    keep = np.abs(p.normal[:, axis]) > np.cos(np.radians(1.0))
    if band is not None:
        keep &= in_band(p.centre, band, depth_axis)
    vals = np.sort(p.centre[keep, axis])
    out: list[tuple[float, int, float]] = []
    if not len(vals):
        return out
    # BOUNDED, NOT SINGLE-LINKAGE. `x - run[-1] <= tol` alone chains: face rows a micron apart
    # join into one cluster of unbounded width, so a staircased wall reads as one smooth wall and
    # the passage between two of them disappears from `cells_across` with no explanation. Measured
    # on the shipped band: three of eight clusters had a spread wider than the tolerance itself.
    # A new cluster starts when a value is further than `tol` from the cluster's FIRST member too,
    # which caps every cluster at `tol` wide.
    run = [vals[0]]
    for x in vals[1:]:
        if x - run[-1] <= tol and x - run[0] <= tol:
            run.append(x)
        else:
            out.append((float(np.mean(run)), len(run), float(run[-1] - run[0])))
            run = [x]
    out.append((float(np.mean(run)), len(run), float(run[-1] - run[0])))
    return out


def cells_across(p: Patch, axis: int, passage_m: float, *, tol_frac: float = 0.3,
                 band: tuple[float, float] | None = None,
                 depth_axis: int = 1) -> dict:
    """Cells across a passage, by chord scan, NEVER by dividing a width by a mean edge length.

    The gaps between consecutive wall clusters alternate passage, material, passage, material. The
    ones within `tol_frac` of the declared passage width are the passages; the rest are the fins.

    Returns the measured widths and the count across at the mesh's own across-channel cell, which
    is the distance between the two innermost face rows. A count is only meaningful with the width
    distribution beside it, so both come back together.
    """
    import numpy as np
    clus = wall_clusters(p, axis, band=band, depth_axis=depth_axis)
    pos = np.array([c[0] for c in clus])
    if len(pos) < 2:
        return {"walls": len(pos), "widths_m": [], "median_m": None, "cv": None,
                "across": None,
                "why": f"only {len(pos)} wall cluster(s) normal to axis {axis}: nothing to span"}
    gaps = np.diff(pos)
    lo, hi = passage_m * (1 - tol_frac), passage_m * (1 + tol_frac)
    widths = gaps[(gaps >= lo) & (gaps <= hi)]
    # THE FILTER HAPPENS BEFORE THE POPULATIONS ARE COUNTED, so the staircase this measurement
    # exists to catch cannot be reported as what it is: a mesh quantised a whole cell away has its
    # off-nominal channels dropped by the +-30% window and the survivors look clean. So the modes
    # are reported over EVERY gap as well, and a gap list with nothing in the window is a FAILED
    # measurement rather than an absent one.
    modes_all = _modes(gaps) if len(gaps) else []
    if not len(widths):
        return {"walls": len(pos), "widths_m": [float(g) for g in gaps], "median_m": None,
                "cv": None, "across": None, "modes": None, "modes_all": modes_all,
                "all_gaps_off": True,
                "why": f"no gap within {tol_frac:.0%} of the declared {passage_m * 1e6:.2f} um, "
                       f"out of {len(gaps)} measured; gaps are "
                       f"{np.array2string(gaps * 1e6, precision=2)} um"}
    med = float(np.median(widths))
    cv = float(widths.std() / widths.mean()) if len(widths) > 1 else 0.0
    return {
        "walls": len(pos),
        "widths_m": [float(w) for w in widths],
        "median_m": med,
        "cv": cv,
        "modes": _modes(widths),
        "modes_all": modes_all,
        "all_gaps_off": False,
        "across": None,          # filled by the caller, which measures the mesh's own cell pitch
        "why": "",
    }


#: A population needs this many members, or this share, to be a population rather than an outlier.
#: Measured both ways round: one stray gap used to split a distribution whose CV is 0.38% into two
#: "populations" and fail the quantisation arm, while single-linkage chaining merged twelve real
#: ones into "1 population(s)" and passed it. Two members, or 5% of the gaps, is what separates
#: the delivered mesh's real 5.17% second population from a single outlier out of 38.
MODE_MIN_MEMBERS = 2
MODE_MIN_SHARE = 0.05


def _modes(widths, *, tol: float = 5e-6, minor: bool = False) -> list[tuple[float, float]]:
    """Distinct width populations and their shares, largest first.

    This is the staircase test. The CAD is unimodal at CV 0.89%; the delivered cut-cell mesh
    measures 92.57% at 100.6 um with 5.17% at 125.8 and 2.26% at 75.4 - one 25.16 um cell either
    side of nominal - which is the defect stated as a measurement. (The 88.014 / 110.017 / 132.021
    triple this docstring used to carry is the BEFORE column of a fix the repo already recorded:
    that mesh was built at 22.0035 um, not the delivered 25.1578.)

    BOUNDED CLUSTERING, like `wall_clusters`: a population may be no wider than `tol`, because
    single-linkage chains one population into the next through a single intermediate value.

    `minor=True` returns the outlier groups too, for reporting. The default returns only the
    groups large enough to be a population, which is what a gate may count.
    """
    import numpy as np
    v = np.sort(np.asarray(widths))
    if not len(v):
        return []
    groups: list[list[float]] = [[float(v[0])]]
    for x in v[1:]:
        if x - groups[-1][-1] <= tol and x - groups[-1][0] <= tol:
            groups[-1].append(float(x))
        else:
            groups.append([float(x)])
    n = len(v)
    out = [(float(np.mean(g)), len(g) / n, len(g)) for g in groups]
    out.sort(key=lambda t: -t[1])
    if not minor:
        out = [t for t in out if t[2] >= MODE_MIN_MEMBERS or t[1] >= MODE_MIN_SHARE] or out[:1]
    return [(m, sh) for m, sh, _ in out]


def offaxis_share(normals, areas, *, axis_tol_deg: float = AXIS_TOL_DEG) -> float:
    """The share of area, as a percentage, whose normal points more than `axis_tol_deg` off every
    axis.

    THE ONE INSTRUMENT FOR BOTH SIDES, AND THE SAME BOX. `gates.gate_angle` compares a mesh's
    share against the CAD's in the same window, and that is only a comparison if the two came off
    the same instrument over the same geometry. The published pair - mesh 97.71%, CAD 12.51% - was
    a window against a whole band, and the gate read it as keeping 781% of the angled wall. Clip
    the CAD to the mesh's own bounding box and call this once for each side. See `AXIS_TOL_DEG`.

    Feed it triangle normals and triangle areas for the CAD, and face normals and face areas for
    the mesh.
    """
    import numpy as np
    n = np.asarray(normals, dtype=float)
    a = np.asarray(areas, dtype=float)
    if not len(a) or a.sum() <= 0:
        return 0.0
    mag = np.linalg.norm(n, axis=1)
    u = n / np.where(mag[:, None] > 0, mag[:, None], 1.0)
    # A normal is "on axis" when one of its components is within `axis_tol_deg` of +-1, which is
    # the same test `wall_position_error` uses for its per-axis area shares.
    on_axis = (np.abs(u) > np.cos(np.radians(axis_tol_deg))).any(axis=1)
    return float(100.0 * a[~on_axis].sum() / a.sum())


def surface_offaxis_share(stl, *, band: tuple[float, float] | None = None,
                          depth_axis: int = 1, axis_tol_deg: float = AXIS_TOL_DEG) -> float:
    """The off-axis area share of a CAD SURFACE, as a percentage, before any mesh exists.

    `offaxis_pair` answers this for a delivered mesh and its CAD together, which is the comparison
    `gates.gate_angle` judges. This answers it for the CAD ALONE, which is a question that has to be
    asked BEFORE a plan is composed: `driver.surface_levels_for` reads it to decide whether a part
    has an angled wall worth the castellated price at all. A part with none pays 1.370x the cells
    for a wall it already has, and under `gates.ANGLE_MEANINGFUL_PCT` the angle gate then answers
    N/A, so nothing could confirm the castellation delivered anything.

    THE NORMALS COME FROM THE WINDING AND NOT FROM THE FILE, which is not an optimisation: every one
    of the 52,334 facets of the first customer STL stores (0, 0, 0) as its normal. Reading them
    reports 100.0000% off-axis for ANY part - a null normal normalises to (0, 0, 0), no component of
    which exceeds `cos(axis_tol_deg)`, so every facet fails the on-axis test and the whole area is
    counted as angled - and 100% is exactly the answer that would castellate a part with no angled
    wall in it. The cross product of two edges gives the direction and twice the area, which is the
    only source either number should come from. Same rule as `offaxis_pair`'s CAD side, same
    `offaxis_share` underneath, so the decision and the gate cannot drift.

    Measured on the real customer coolant (md5 6eeda216...): 16.7026% whole, 17.1442% in the fine
    band, 7.7783% in the fine box. On 289 straight axis-aligned channels: 0.0000%.

    `band` restricts to triangles whose CENTROID falls in that span of `depth_axis`, the same rule
    `wetted_area_by_band` assigns by. Omitted, the whole surface is read - which is what the driver
    does, because the band is not known until `geometry.compose` has run.
    """
    import numpy as np

    t = _stl_triangles(stl)
    if not len(t):
        return 0.0
    if band is not None:
        t = t[in_band(t.mean(axis=1), band, depth_axis)]
        if not len(t):
            return 0.0
    cr = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    return float(offaxis_share(cr, 0.5 * np.linalg.norm(cr, axis=1), axis_tol_deg=axis_tol_deg))


def internal_faces(polymesh: Path):
    """Centroid, unit normal and area of every INTERNAL face, by Newell's method.

    OpenFOAM writes the internal faces FIRST in `faces`, so their count is the total minus what
    `boundary` declares. Nothing else is needed - no `owner`, no `neighbour` - and the declared
    counts in both files are checked by their own readers.

    The arithmetic is `face_geometry`, shared with `patch_geometry`. This is the call py-spy caught
    the plate run inside, and the reason that helper is vectorised rather than a per-face loop.
    """
    import numpy as np
    polymesh = Path(polymesh)
    P = read_points(polymesh)
    conn, sizes = read_faces(polymesh)
    bnd = read_boundary(polymesh)
    n_int = len(sizes) - sum(nf for nf, _ in bnd.values())
    if n_int <= 0:
        return (np.zeros((0, 3)), np.zeros((0, 3)), np.zeros(0))
    off = np.zeros(len(sizes) + 1, dtype=np.int64)
    np.cumsum(sizes, out=off[1:])
    cent, nvec = face_geometry(P, conn, off, 0, n_int)
    unit, area = _unit_and_area(nvec)
    return cent, unit, area


#: The fractions of the passage the plane count is scanned over, and how many of them have to
#: agree before the count is reported. Measured on the engine's own probe case, the plateau is
#: wide and unmistakable:
#:
#:     tol  channel/8   12.579 um ->  48 planes   across  6.12
#:          channel/10  10.063 um ->  50 planes   across  6.37
#:          channel/12   8.386 um ->  90 planes   across 11.37
#:          channel/15   6.709 um ->  95 planes   across 11.9984
#:          channel/20   5.032 um ->  95 planes   across 11.9984
#:          channel/25   4.025 um ->  95 planes   across 11.9984
#:          channel/30   3.354 um ->  95 planes   across 11.9984
#:          channel/40   2.516 um ->  95 planes   across 11.9984
#:          channel/50   2.013 um ->  96 planes   across 12.12
#:          channel/60   1.677 um -> 101 planes   across 12.75
#:
#: Five of ten tolerances, over a 2.7x range, agree on 95. Above the plateau whole planes merge;
#: below it the snap's own displacement splits one plane into two. So the tolerance is not chosen,
#: it is scanned, and a mesh with no plateau is reported as having no answer rather than given the
#: answer one tolerance happened to produce.
PLANE_TOL_DIVISORS = (10, 12, 15, 20, 25, 30, 40, 50)
PLANE_PLATEAU_MIN = 3

#: How far the widest gap between consecutive planes may exceed the pitch they imply, before the
#: planes are judged not to tile the span and `span / (planes + 1)` is refused as a pitch.
#:
#: MEASURED. On the root mesh the planes run the full width and the ratio is about 1: the probe
#: case's modal plane spacing is 8.4724 um against a pitch of 8.3869, 1% out, because the snap moves
#: the planes without removing any. On a five-channel fluid REGION the internal faces stop at every
#: wall, so one gap spans a whole fin, and `span / (planes + 1)` returned 14.843635 um where the
#: truth was 7.738989 - 6.7778 cells across a channel instead of 13.0000, with an empty `why`.
#:
#: 2.0 rather than something tighter because a real snapped mesh's gaps do vary, and the failure
#: this catches is not marginal: it is a gap the width of a fin against a pitch the width of a cell.
PLANE_TILE_MAX = 2.0


def cell_pitch(polymesh: Path, axis: int, *, passage_m: float,
               band: tuple[float, float] | None = None, depth_axis: int = 1,
               angle_deg: float = 5.0) -> dict:
    """The mesh's OWN cell size along an axis, by COUNTING its internal face planes.

    READ OFF THE MESH, WHICH IS THE WHOLE POINT. `gates.gate_across` used to be handed the cell
    the PLAN had chosen, which made "13.00 cells across" a channel-width check wearing a
    cell-count name: the probe case delivers 8.3858 um where the plan asked for 7.7408, so the real
    figure was 12.00 and no arrangement of the mesh could have made the gate say so.

    THE OBVIOUS INSTRUMENT DOES NOT WORK, and this is measured rather than assumed. Reading the
    spacing of the distinct POINT coordinates gives nothing: on the engine's own probe case the
    root mesh has **12,637 distinct x coordinates over an 805 um window** where the background
    grid offers 96, because snappy's snap solves a mesh motion and moves interior points too, not
    only the boundary. The most common point spacing there is 0.0000 um and the largest is 8.30.

    WHAT IS EXACT IS THE COUNT OF PLANES. The internal faces normal to an axis ARE the cell
    boundaries along it, and however far the snap has moved each one, there are still exactly
    `cells - 1` of them. Measured on the same case: 96 planes, and 805.1473 / 96 = 8.3869 um
    against the plan's own 8.3858. The modal SPACING of those planes is 8.4724 um, 1% out, because
    the snap moved them - so the count is read and the spacing is not.

    AND THE ONE TOLERANCE IT NEEDS IS SCANNED, NOT CHOSEN. How close two faces have to be to lie
    on one plane is the only free parameter, and the count is flat across a wide range of it: see
    `PLANE_TOL_DIVISORS` for the measured plateau. The modal count over that scan is what comes
    back, with the scan beside it, and a mesh whose count never settles is reported as having no
    answer.
    """
    import numpy as np
    cent, unit, _ = internal_faces(polymesh)
    pts = read_points(polymesh)
    if not len(cent):
        return {"pitch_m": None, "planes": 0,
                "why": f"{polymesh} has no internal faces, so it has no cell boundaries to count"}
    keep = np.abs(unit[:, axis]) > np.cos(np.radians(angle_deg))
    if band is not None:
        keep &= in_band(cent, band, depth_axis)
    v = np.sort(cent[keep, axis])
    if not len(v):
        return {"pitch_m": None, "planes": 0,
                "why": f"no internal face is within {angle_deg:g} degrees of normal to axis "
                       f"{axis}" + (" in this band" if band is not None else "")}
    scan = []
    for div in PLANE_TOL_DIVISORS:
        tol = passage_m / div
        planes = [float(v[0])]
        for q in v[1:]:
            if q - planes[-1] > tol:
                planes.append(float(q))
        scan.append((div, len(planes), planes))

    counts: dict[int, int] = {}
    for _, n, _ in scan:
        counts[n] = counts.get(n, 0) + 1
    best, agree = max(counts.items(), key=lambda kv: (kv[1], -kv[0]))
    span = float(pts[:, axis].max() - pts[:, axis].min())
    out = {"planes": best,
           "cells": best + 1,
           "span_m": span,
           "faces": int(keep.sum()),
           "plateau": agree,
           "scan": [(d, n) for d, n, _ in scan]}
    if agree < PLANE_PLATEAU_MIN:
        out["pitch_m"] = None
        out["why"] = (f"the plane count never settled: {out['scan']} over passage/"
                      f"{PLANE_TOL_DIVISORS[0]} to passage/{PLANE_TOL_DIVISORS[-1]}, and "
                      f"{PLANE_PLATEAU_MIN} tolerances have to agree. A count that depends on the "
                      f"tolerance is not a measurement of the mesh")
        return out
    planes = np.asarray(next(p for _, n, p in scan if n == best), dtype=float)
    d = np.diff(planes)
    pitch = span / (best + 1)

    # THE PLANES HAVE TO TILE THE SPAN, or this division is not a pitch. `span` is the full extent
    # of the POINTS along this axis and `best` counts only the planes the internal faces reveal. In
    # a region mesh those faces stop at every wall, so the count belongs to the channels and the
    # span belongs to the whole part. Measured on a five-channel fluid region: 60 planes over a
    # 905.4617 um span gave 14.843635 um and 6.7778 cells across a channel whose true count is 13,
    # with `why` empty and the tolerance plateau satisfied 6 of 8. Every gap between consecutive
    # planes, and the two margins at the span's ends, is one cell wide when the arithmetic holds.
    lo = float(pts[:, axis].min())
    hi = float(pts[:, axis].max())
    gaps = np.concatenate([d, [planes[0] - lo, hi - planes[-1]]]) if len(planes) else np.array([])
    widest = float(np.max(gaps)) if len(gaps) else float("inf")
    ratio = widest / pitch if pitch > 0 else float("inf")
    out["widest_gap_m"] = widest
    out["gap_over_pitch"] = ratio
    if not np.isfinite(ratio) or ratio > PLANE_TILE_MAX:
        out["pitch_m"] = None
        out["why"] = (
            f"the {best} plane(s) do not tile the {span:.6g} m span: the widest gap between "
            f"consecutive planes (or at the span's ends) is {widest:.6g} m, which is {ratio:.4g}x "
            f"the {pitch:.6g} m pitch they would imply, and the limit is {PLANE_TILE_MAX:g}x. "
            f"That is what a region mesh looks like, where the internal faces stop at every wall "
            f"so the count belongs to the channels while the span belongs to the whole part. "
            f"span/(planes+1) would have answered {pitch:.6g} m. Measure the cell from the "
            f"interface patch's own face areas instead")
        return out

    out["pitch_m"] = pitch
    # reported, never used: the snap moves the planes, so this is about 1% out on a real mesh
    out["modal_spacing_m"] = float(np.median(d)) if len(d) else None
    out["why"] = ""
    return out


#: Radius buckets grow by this factor, so the bucket count is logarithmic in the radius range and
#: every bucket's bound is within the factor of each member's own radius. 7.4 um to 54 mm, the real
#: coolant surface's range, is seven buckets.
BUCKET_FACTOR = 4.0


def _radius_buckets(tc, rad, cKDTree):  # noqa: N803
    """Triangles grouped by radius, each group with its own tree and its own radius bound.

    WHY THIS EXISTS, MEASURED. The bound a ball query needs is `best + rad[j]`, which is per
    triangle, and a ball query takes one radius per point. Using the global `rad.max()` is valid but
    on the real coolant surface it is 38.7959 mm against a median of 1.0006 mm, because 3.4% of the
    triangles the engine keeps are plenum faces. That took the candidate count from 403 a point to
    23,852 and made the tree path 4.0x SLOWER than the dense one it replaced.

    Grouped by radius, each group is queried at its own maximum, so the 1 mm walls are queried at
    about 1 mm. The plenum lands in a group of its own: a wide radius over very few triangles, which
    is cheap because there are few of them.

    Returns [(global indices, tree over their centroids, that group's max radius)].
    """
    import numpy as np

    order = np.argsort(rad, kind="stable")
    rs = rad[order]
    lo = float(rs[0])
    hi = float(rs[-1])
    if hi <= 0.0 or lo <= 0.0 or hi / max(lo, 1e-30) < BUCKET_FACTOR:
        # One size, or degenerate: one bucket is already tight and avoids building many trees.
        return [(order, cKDTree(tc[order]), hi)]
    edges = [lo]
    while edges[-1] < hi:
        edges.append(edges[-1] * BUCKET_FACTOR)
    cuts = np.searchsorted(rs, edges[1:-1], side="right")
    out = []
    for a0, b0 in zip([0, *cuts.tolist()], [*cuts.tolist(), len(order)]):
        if b0 <= a0:
            continue
        idx = order[a0:b0]
        out.append((idx, cKDTree(tc[idx]), float(rad[idx].max())))
    return out


def _tree_chunk(Q, buckets, A, B, C):  # noqa: N803
    """One chunk of points against the bucketed trees. The serial inner loop, lifted out whole.

    Both the serial and the parallel path call THIS, so there is one piece of arithmetic and not
    two that have to be kept agreeing.
    """
    import numpy as np

    out = np.empty(len(Q), dtype=float)
    # `near_d` is a genuine upper bound on the answer, because a triangle's centroid lies INSIDE
    # it, so the distance to the nearest centroid is at least the distance to its triangle. Taken
    # across buckets, since the nearest centroid may be in any of them.
    near_d = np.full(len(Q), np.inf)
    near_j = np.zeros(len(Q), dtype=np.int64)
    for idx, tree, _r in buckets:
        d, k = tree.query(Q, k=1)
        closer = d < near_d
        near_d[closer] = d[closer]
        near_j[closer] = idx[np.asarray(k)[closer]]
    cands: list[list] = [[] for _ in range(len(Q))]
    for idx, tree, r_max in buckets:
        # Per bucket, so the walls are queried at the walls' own radius. A global max puts every
        # point's ball around the largest triangle anywhere in the set.
        for i, hit in enumerate(tree.query_ball_point(Q, near_d + r_max)):
            if hit:
                cands[i].append(idx[np.asarray(hit, dtype=np.int64)])
    for i in range(len(Q)):
        pick = (np.concatenate(cands[i]) if cands[i]
                else np.array([near_j[i]], dtype=np.int64))
        out[i] = _point_triangle(Q[i], A[pick], B[pick], C[pick]).min()
    return out


#: Filled once per worker process by `_worker_init`, so the triangles and their trees are built
#: once per worker rather than once per chunk.
_WORKER: dict = {}


def _worker_init(tri):
    import numpy as np
    from scipy.spatial import cKDTree

    tc = tri.mean(axis=1)
    rad = np.max(np.linalg.norm(tri - tc[:, None, :], axis=2), axis=1)
    _WORKER["buckets"] = _radius_buckets(tc, rad, cKDTree)
    _WORKER["abc"] = (tri[:, 0, :], tri[:, 1, :], tri[:, 2, :])


def _worker_chunk(Q):
    a, b, c = _WORKER["abc"]
    return _tree_chunk(Q, _WORKER["buckets"], a, b, c)


def default_workers() -> int:
    """PHYSICAL cores, which is what a numpy-bound loop gets anything out of.

    MEASURED on the mesh box: `nproc` says 32 and `lscpu` says 2 sockets x 8 cores x 2 threads, so
    asking for 32 oversubscribes 16 real cores. `core id` is only unique WITHIN a socket, so the
    pair (physical id, core id) is what has to be counted - keying on `core id` alone halves every
    two-socket machine. Open MPI counts slots the same way; see devtools cht.mpi_slots.
    """
    import os

    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return max(1, os.cpu_count() or 1)
    pairs = set()
    phys = core = None
    for line in text.splitlines() + [""]:
        if not line.strip():
            if phys is not None and core is not None:
                pairs.add((phys, core))
            phys = core = None
            continue
        if line.startswith("physical id"):
            phys = line.split(":", 1)[1].strip()
        elif line.startswith("core id"):
            core = line.split(":", 1)[1].strip()
    return len(pairs) if pairs else max(1, os.cpu_count() or 1)


#: Why the LAST parallel attempt fell back to one core, or None if the last one did not fall back.
#:
#: THE DEFECT THIS EXISTS TO MAKE IMPOSSIBLE, 2026-12-02. `_parallel_chunks` ended in
#: `except Exception: return None`, and `distance_to_surface` fell through to its serial loop with
#: no word anywhere. A pool that never started was then INDISTINGUISHABLE from a stage that is
#: serial by design, and that cost 45 minutes of diagnosis on a run that was being watched for
#: exactly this: the run was one thread of sixteen and nothing said whether that was the pool
#: failing or the next stage simply not being parallel. At the 333 points/s this measurement runs
#: at on one core, the plate's 5,387,302 boundary faces are about 4.5 hours, against about 17
#: minutes on sixteen - so WHICH of the two it is, is the question being asked.
#:
#: FALLING BACK IS STILL THE BEHAVIOUR. Every reason a pool fails here - no fork, a daemonic
#: parent, no /dev/shm in the container - is a reason to be slower and not a reason to have no
#: answer. What changed is that it is no longer silent.
#:
#: AND THE FIRST FIX DID NOT COVER THE SERIAL ROUTES. The record was written only inside
#: `_parallel_chunks`, which is reached only on the cKDTree branch, so `workers=16` with
#: `dense=True`, or with scipy not importable, or with no triangles, or with no points, answered on
#: one core and left None behind it - exactly the reading this record exists to rule out. Every
#: route through `distance_to_surface` that answers without entering the pool now records why; see
#: `_note_serial_answer`.
_PARALLEL_FALLBACK: dict | None = None


def last_parallel_fallback() -> dict | None:
    """Why the last `distance_to_surface` call answered on one core, or None if it did not.

    `distance_to_surface` CLEARS this on entry, so what is read after a call always belongs to that
    call and never to an earlier one. `None` therefore means one of exactly two things, and the
    caller knows which it asked for: the pool ran, or no pool was asked for (`workers <= 1`).

    THAT CLAIM COVERS THE ROUTES THAT NEVER REACH A POOL, which is what it did not do when it was
    first written. `dense=True`, scipy not importable, a surface with no triangles and a call with
    no points all answer serially, and each records its own reason whenever `workers > 1`.

    The dict carries `reason` (plain words), `error` and `message` (the exception's type name and
    its text, or None where there was no exception), and `workers` and `chunks` as they were asked
    for, because "the pool was asked for 16 workers and had 1 chunk" is a different problem from
    "the pool raised".
    """
    return _PARALLEL_FALLBACK


def _note_parallel_fallback(reason: str | None, *, exc: BaseException | None = None,
                            workers: int | None = None, chunks: int | None = None) -> None:
    """Record why the parallel path was not used. `reason=None` clears the record."""
    global _PARALLEL_FALLBACK
    if reason is None:
        _PARALLEL_FALLBACK = None
        return
    _PARALLEL_FALLBACK = {
        "reason": reason,
        "error": None if exc is None else type(exc).__name__,
        "message": None if exc is None else str(exc),
        "workers": None if workers is None else int(workers),
        "chunks": None if chunks is None else int(chunks),
    }


def _note_serial_answer(workers, reason: str, *, chunks: int | None = None) -> None:
    """Record `reason` when more than one worker was asked for and the answer is taken serially.

    THE ROUTES THAT NEVER REACH THE POOL AT ALL. `_parallel_chunks` records its own four reasons,
    but it is only called on the cKDTree branch, and `distance_to_surface` has four other ways to
    answer: `dense=True`, scipy not importable, a surface with no triangles, and no points. All
    four used to leave None behind a `workers=16` call, which is the one reading
    `last_parallel_fallback()` promises cannot happen.

    `workers <= 1` writes nothing, because "no pool was asked for" is the other thing None means
    and it is not a fallback. The record is never cleared here: clearing is `distance_to_surface`'s
    own first statement, so one call writes at most one reason.
    """
    if int(workers) > 1:
        _note_parallel_fallback(reason, workers=int(workers), chunks=chunks)


def _parallel_chunks(points, tri, workers: int, step: int):
    """The same chunks, solved in parallel, concatenated in order. None if a pool cannot start.

    Returns None rather than raising, so a measurement that cannot be parallelised is still a
    measurement - and records WHY in `_PARALLEL_FALLBACK`, readable through
    `last_parallel_fallback()`, so that a serial answer is never silent about being serial.
    """
    import numpy as np

    try:
        from concurrent.futures import ProcessPoolExecutor
    except ImportError as e:
        _note_parallel_fallback("concurrent.futures could not be imported", exc=e,
                                workers=workers)
        return None
    chunks = [points[s0:s0 + step] for s0 in range(0, len(points), step)]
    if len(chunks) < 2:
        # Not a failure: one chunk cannot be split, so a pool for it is pure cost. Recorded all the
        # same, because "serial" with no reason is the thing being fixed.
        _note_parallel_fallback(f"{len(points)} points make {len(chunks)} chunk(s) at "
                                f"{step} per chunk, which a pool cannot split",
                                workers=workers, chunks=len(chunks))
        return None
    try:
        with ProcessPoolExecutor(max_workers=min(workers, len(chunks)),
                                 initializer=_worker_init, initargs=(tri,)) as pool:
            # `map` preserves input order, which is what keeps this bit-identical to serial.
            parts = list(pool.map(_worker_chunk, chunks))
    except Exception as e:  # noqa: BLE001 - any failure to parallelise falls back to answering slowly
        _note_parallel_fallback("the process pool raised", exc=e, workers=workers,
                                chunks=len(chunks))
        return None
    if len(parts) != len(chunks) or any(p is None for p in parts):
        _note_parallel_fallback(f"the pool returned {len(parts)} part(s) for {len(chunks)} "
                                f"chunk(s), {sum(p is None for p in parts)} of them empty",
                                workers=workers, chunks=len(chunks))
        return None
    _note_parallel_fallback(None)
    return np.concatenate(parts)


def distance_to_surface(points, tri, *, chunk: int = 200, dense: bool = False,
                        tree_chunk: int = 20_000, workers: int = 1):
    """Exact distance from each point to the nearest triangle of a surface.

    Exact point-to-TRIANGLE, not point-to-vertex and not point-to-centroid: a 100 um channel
    tessellated into 1.5 mm triangles has vertices far from most of its own wall, so a vertex
    distance reports tens of microns on a perfect mesh.

    THE PREFILTER USED TO BE THE WHOLE COST. It builds a dense `chunk x triangles` matrix of
    point-to-centroid distances, which is O(points x triangles) no matter how well it prunes
    afterwards. MEASURED 2026-12-02: that is seconds on the 0.8 mm reference window and did not
    finish in 2 h 26 m on the plate, which has 4.5x the coolant and the whole fin field. The mesh
    was finished and good; this call was what the run died in.

    SO THE CANDIDATES COME OUT OF A TREE, AND THE ANSWER DOES NOT CHANGE. A triangle's centroid
    lies inside it, so `dc[j]` is an upper bound on the distance to triangle j and `dc[j] - rad[j]`
    is a lower bound. The dense path keeps triangle j when `dc[j] - rad[j] <= best`, which is the
    same as `dc[j] <= best + rad[j]`, which implies `dc[j] <= best + rad_max`. A ball query of that
    radius therefore returns a SUPERSET of what the dense path keeps, and it always holds the true
    nearest triangle, so the exact minimum over it is the same number. No tolerance is involved.

    `dense=True` forces the original path. It is what the tests compare against, and it is the
    fallback when scipy is not importable.

    AND THE BALL QUERY IS CHUNKED. `query_ball_point` over every point at once returns one index
    array PER POINT and builds them all before it returns. Measured: on a dense fin field that is
    billions of indices in one allocation, and it killed a 15 GB machine twice - the same way the
    dense path killed the plate run, which is a poor way to replace it. `tree_chunk` points are
    done at a time and the answer is unchanged, since each point's minimum is independent.

    MEASURED ON THE CUSTOMER SURFACE, which is the only benchmark worth quoting here. An earlier
    version of this docstring carried a table taken from a SYNTHETIC fin field of uniformly 1.5 mm
    triangles, and that table is what hid the defect above: with one triangle size, rad_max sits
    near the median and a global bound looks tight. The real surface is 1 mm walls with 3.4% plenum
    faces up to 38.8 mm.

    /home/rehaan/corintis_fitted/fluid.stl, the engine's own cull applied (39,787 of 52,334
    triangles kept), probe points sampled at random from the fin band, both paths agreeing to
    0.000e+00 at every size. Triangle count varied by tiling the real surface so the radius
    distribution is preserved:

      triangles   buckets   cand dense   cand tree   tree pts/s   dense pts/s
         39,787         6          782       1,748        333.3          92.3
         79,574         6          945       1,965        292.0          42.8
        159,148         6          940       1,957        204.2          28.5
        318,296         6        1,062       2,183        123.0           8.8
        636,592         6          831       1,870         65.7           4.5

    The dense path's cost is O(points x triangles) and shows it: 16x the triangles cost it 20x the
    time. The bucketed tree holds about 2.2x the dense path's candidate count, which is the price of
    a per-bucket bound rather than a per-triangle one, and wins anyway because it never builds the
    (points x triangles) distance matrix. At 333 points/s the plate's 5,387,302 boundary faces are
    about 4.5 hours, against 16 hours for the dense path.

    One honest caveat on the margin at the smallest size. A probe of the FIRST 150 triangle
    centroids, which are spatially clustered, measured dense at 268.8 points/s and the tree at
    214.5. A random sample over the band, which is what a real patch's face centres look like,
    measures 92.3 and 333.3. The win at the real triangle count therefore depends on the points
    being spread out, and it grows with the triangle count either way.

    AND IF IT ANSWERED SERIALLY IT SAYS WHY, ON EVERY ROUTE AND NOT ONLY THE POOL'S.
    `workers > 1` and a pool that will not start is a 4.5 hour answer where a 17 minute one was
    asked for, and the old code fell back without a word, so a run being watched for exactly that
    could not be told from a stage that is serial by design. EIGHT routes here answer on one core
    and each records its reason: four inside `_parallel_chunks` (no `concurrent.futures`, fewer
    than two chunks, the pool raised, the pool lost parts), and four that never reach it at all -
    `dense=True`, `scipy.spatial.cKDTree` not importable, a surface with no triangles, and a call
    with no points. The record is cleared on entry and read with `last_parallel_fallback()`, so
    `None` after this returns means the pool ran, or none was asked for. See `_PARALLEL_FALLBACK`
    and `_note_serial_answer`.
    """
    import numpy as np
    _note_parallel_fallback(None)
    points = np.asarray(points, dtype=float)
    A, B, C = tri[:, 0], tri[:, 1], tri[:, 2]
    tc = tri.mean(axis=1)
    rad = np.max(np.linalg.norm(tri - tc[:, None, :], axis=2), axis=1)
    out = np.empty(len(points))

    if len(points) and not len(tri):
        # NO SURFACE TO BE A DISTANCE FROM. Pre-existing behaviour was
        # `ValueError: zero-size array to reduction operation minimum which has no identity`, from
        # inside numpy, on both the tree and the dense path. It is reachable: the caller culls the
        # STL to the patch's bounding box grown by 3 mm, and a patch that misses the surface culls
        # every triangle. `inf` is the honest distance to nothing, and `gates._unreadable` already
        # turns a non-finite measurement into a refused gate that says so.
        _note_serial_answer(workers, f"the surface carries 0 triangles, so all {len(points)} "
                                     f"distances are inf by inspection and there is no per-point "
                                     f"work for a pool to split", chunks=0)
        return np.full(len(points), np.inf)
    if not dense and len(tri) and len(points):
        try:
            from scipy.spatial import cKDTree
        except ImportError:
            cKDTree = None
        if cKDTree is not None:
            buckets = _radius_buckets(tc, rad, cKDTree)
            step = max(1, int(tree_chunk))
            if int(workers) > 1:
                # SAME CHUNKS, SAME ORDER, so the answer is bit-identical to the serial path.
                got = _parallel_chunks(points, tri, int(workers), step)
                if got is not None:
                    return got
                # Fall through and answer serially rather than not answering. `_parallel_chunks`
                # has already recorded WHY in `_PARALLEL_FALLBACK`; this path is slow, not silent.
            for s0 in range(0, len(points), step):
                out[s0:s0 + step] = _tree_chunk(points[s0:s0 + step], buckets, A, B, C)
            return out
        # Only reachable with cKDTree None: the branch above always returns.
        _note_serial_answer(workers, "scipy.spatial.cKDTree is not importable, so the answer comes "
                                     "off the dense reference path, which has no pool")
    elif not len(points):
        _note_serial_answer(workers, "there are 0 points to measure, so there is nothing for a "
                                     "pool to split", chunks=0)
    else:
        # `dense` is the only remaining way to be here: zero triangles returned above and zero
        # points is the branch before this one.
        _note_serial_answer(workers, "dense=True was asked for, so the answer comes off the dense "
                                     "reference path, which has no pool")

    for s in range(0, len(points), chunk):
        Q = points[s:s + chunk]
        dc = np.linalg.norm(Q[:, None, :] - tc[None, :, :], axis=2)
        lower = dc - rad[None, :]
        best = dc.min(axis=1)
        for i in range(len(Q)):
            cand = np.nonzero(lower[i] <= best[i])[0]
            if not len(cand):
                cand = np.array([int(np.argmin(dc[i]))])
            out[s + i] = _point_triangle(Q[i], A[cand], B[cand], C[cand]).min()
    return out


def _point_triangle(p, A, B, C):
    import numpy as np
    ab, ac, ap = B - A, C - A, p - A
    n = np.cross(ab, ac)
    nn = np.einsum("ij,ij->i", n, n)
    nn = np.where(nn > 0, nn, 1.0)
    d00 = np.einsum("ij,ij->i", ab, ab)
    d01 = np.einsum("ij,ij->i", ab, ac)
    d11 = np.einsum("ij,ij->i", ac, ac)
    d20 = np.einsum("ij,ij->i", ap, ab)
    d21 = np.einsum("ij,ij->i", ap, ac)
    den = d00 * d11 - d01 * d01
    den = np.where(np.abs(den) > 0, den, 1.0)
    v = (d11 * d20 - d01 * d21) / den
    w = (d00 * d21 - d01 * d20) / den
    # A COLLAPSED TRIANGLE IS NOT A PLANE, so it can never be the "inside" case. With a zero
    # normal `nn` was forced to 1 and `perp` came out as |ap . 0| / 1 = 0, so a zero-area triangle
    # reported distance ZERO from every point in space - and the minimum over candidates then made
    # one degenerate triangle anywhere in a surface put the whole wall exactly on the CAD. The
    # radius prefilter cannot save it either: a collapsed triangle has radius 0, so it is always a
    # candidate. Excluded from `inside`, it falls through to the edge distances, which for a
    # collapsed triangle is the distance to its longest edge or to its single point - correct.
    inside = (v >= 0) & (w >= 0) & (v + w <= 1) & (np.einsum("ij,ij->i", n, n) > 0)
    perp = np.abs(np.einsum("ij,ij->i", ap, n)) / np.sqrt(nn)

    def edge(Pa, Qb):
        pq = Qb - Pa
        den2 = np.einsum("ij,ij->i", pq, pq)
        t = np.clip(np.einsum("ij,ij->i", p - Pa, pq) / np.where(den2 > 0, den2, 1.0), 0.0, 1.0)
        return np.linalg.norm(p - (Pa + t[:, None] * pq), axis=1)

    return np.where(inside, perp, np.minimum(np.minimum(edge(A, B), edge(B, C)), edge(C, A)))


def offaxis_pair(p: Patch, tri, *, band: tuple[float, float] | None = None,
                 depth_axis: int = 1, axis_tol_deg: float = AXIS_TOL_DEG) -> dict:
    """The mesh's off-axis area share and the CAD's, ONE instrument, ONE box.

    `offaxis_share` had no caller in the product. It and `gates.gate_angle` were written together,
    tested together, and never reached: the one failure `wall_position` cannot see - a snap that
    followed the axis-parallel walls and flattened the 22 to 26 degree segments - was measured by
    nothing. An area-weighted mean is a scalar over the whole patch, and a flattened minority of
    angled wall moves it by less than the axis-parallel majority's own scatter.

    THE BOX IS THE MESH'S, which is `offaxis_share`'s own instruction and the reason the published
    pair (mesh 97.71%, CAD 12.51%) was nonsense: a window of mesh against a whole band of CAD read
    as keeping 781% of the angled wall. Here the mesh faces are taken in the same band
    `wall_position_error` uses, their bounding box is formed, and only the CAD triangles whose
    centroid falls inside it are measured.

    THE CAD NORMALS COME FROM THE WINDING, NOT FROM THE FILE. Every one of the 52,334 facets of
    the first customer STL stores (0, 0, 0) as its normal, and reading them reports 100.0000%
    off-axis for any part - NOT 0.0000%, which is what this note said until it was measured: a null
    normal normalises to (0, 0, 0), no component of which exceeds `cos(axis_tol_deg)`, so every
    facet fails the on-axis test and the whole area is counted as angled. So the failure mode is a
    CAD that appears to be ALL angled wall, against which a correct mesh reads as having flattened
    almost everything - not a CAD with none, which `gate_angle` would have answered N/A. The cross
    product of two edges gives both the direction and twice the area, which is the only source
    either number should come from.

    `axis_tol_deg` is RETURNED so the gate compares at the tolerance the measurement used. Both
    constants read 10.0 today; carrying it means they cannot drift apart silently.
    """
    import numpy as np

    keep = np.ones(len(p), dtype=bool)
    if band is not None:
        keep = in_band(p.centre, band, depth_axis)
    c, a, u = p.centre[keep], p.area[keep], p.normal[keep]
    out: dict = {"faces": int(len(c)), "axis_tol_deg": float(axis_tol_deg), "why": ""}
    if not len(c):
        out["why"] = "no faces in the band, so no angle was measured"
        return out
    out["mesh_pct"] = float(offaxis_share(u, a, axis_tol_deg=axis_tol_deg))
    lo, hi = c.min(axis=0), c.max(axis=0)
    out["box"] = [[float(x) for x in lo], [float(x) for x in hi]]
    t = np.asarray(tri, dtype=float) if tri is not None else np.zeros((0, 3, 3))
    if t.ndim != 3 or t.shape[1:] != (3, 3) or not len(t):
        out["why"] = ("the CAD surface was not readable here, so the mesh's own share stands "
                      "alone and there is nothing to compare it against")
        return out
    mid = t.mean(axis=1)
    inside = np.all((mid >= lo) & (mid <= hi), axis=1)
    v = t[inside]
    out["cad_tris"] = int(len(v))
    if not len(v):
        out["why"] = ("no CAD triangle has its centroid inside this patch's own bounding box, so "
                      "the two sides would not be the same geometry")
        return out
    cr = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0])
    out["cad_pct"] = float(offaxis_share(cr, 0.5 * np.linalg.norm(cr, axis=1),
                                         axis_tol_deg=axis_tol_deg))
    return out


def wall_position_error(p: Patch, tri, *, band: tuple[float, float] | None = None,
                        depth_axis: int = 1, workers: int = 1) -> dict:
    """How far this patch sits from the CAD, area-weighted, as a distribution, AND PER AXIS.

    THE GATE IS AREA-WEIGHTED, and the raw maximum is reported without gating on it. What a
    conjugate case feels is the wetted area and the hydraulic diameter, and both are area
    integrals; a handful of slivers out of thousands of faces is a mesh-quality problem and
    checkMesh is what judges that.

    AND IT REPORTS WHICH WALLS IT MEASURED, because omitting that produced three wrong headline
    numbers. A block whose depth axis runs exactly from the channel floor to its ceiling puts both
    of them on the domain BOUNDARY, so they leave the wall patch entirely and the error reported
    over it is a SIDEWALL error wearing the wall's name. Measured across six meshes built today:

        patch with the floor INSIDE the domain   y-normal area 1.16 to 3.05%,  p99  3.1 to 49.6 um
        patch with the floor on the boundary     y-normal area 0.00%,          p99 0.01 to  1.9 um

    So `area_share` carries the share of patch area normal to each axis, and a share of zero on an
    axis means that axis's walls are NOT IN THIS MEASUREMENT. Any mesh a customer receives contains
    the floor.

    AND IT REPORTS WHETHER IT GOT THE BOX IT ASKED FOR. `parallel_fallback` is None when the pool
    ran or when none was asked for, and otherwise carries why this number was measured on one core
    - which is a 4.5 hour answer against a 17 minute one, and used to be invisible.

    THE BAND IS COMPARED THROUGH `in_band`, AND THAT IS NOT COSMETIC. The band comes in rounded to
    12 decimals and the mesh is built from the unrounded plane, so a bare `centre <= band[1]` drops
    the whole channel CEILING: 2,762,009 of the delivered plate's 7,928,859 wall faces, 14.691477%
    of the area this function then averaged over, all of it 2e-13 m from the CAD. The number above
    came back 14.6915% HIGHER than the mesh's own because of it. The fix belongs HERE and not in
    `cad.scales`, which is where the rounding happens: unrounding the plan's fine box would change
    the fine topoSet and therefore the MESH, and the mesh was never wrong - only its measurement
    was. See `BAND_TOL_M`.
    """
    import numpy as np
    keep = np.ones(len(p), dtype=bool)
    if band is not None:
        keep = in_band(p.centre, band, depth_axis)
    c, a, u = p.centre[keep], p.area[keep], p.normal[keep]
    if not len(c):
        return {"faces": 0, "area_share": (0.0, 0.0, 0.0), "why": "no faces in the band"}
    d = distance_to_surface(c, tri, workers=workers)
    # Read it HERE, immediately after the call, because the record describes the last call and
    # nothing else in this function is allowed to run first. `None` means the pool ran, or none
    # was asked for; a dict means this number took one core and says why.
    fallback = last_parallel_fallback()
    w = a / a.sum()
    # Share of area whose normal lies along each axis, within a degree. The three need not sum to
    # one: a snapped wall at 23 degrees belongs to none of them, and that is itself informative.
    share = tuple(float(a[np.abs(u[:, i]) > np.cos(np.radians(1.0))].sum() / a.sum())
                  for i in range(3))
    # THE TAIL, AS AN AREA SHARE AT SEVERAL BARS. The area-weighted mean and the p99 between them
    # do not bound it: a mesh with 1.9% of its wall area 50 um off the CAD cleared both, because
    # 1.9% moves the mean by under a micron and the p99 of a distribution with a 2% tail sits
    # below where that tail starts. `gates.gate_position` reads this.
    over = {float(b): float(a[d > b].sum() / a.sum())
            for b in (1.0e-6, 2.0e-6, 5.0e-6, 1.0e-5, 5.0e-5)}
    per_axis = {}
    for i, name in enumerate("xyz"):
        m = np.abs(u[:, i]) > np.cos(np.radians(1.0))
        if m.sum():
            # BOTH MEANS, because the gate needs the area-weighted one and the plain one is
            # what every earlier reading of this field quoted. `gates.POSITION_MEAN_CELL_FRAC` is
            # justified by an area integral - what a conjugate case feels is the wetted area and
            # the hydraulic diameter - so gating `mean_m`, a plain mean over the faces within a
            # degree of the axis, gated a different number from the one the bar was set against.
            # They coincide only when the axis's faces all carry the same area, which on this
            # part's x is nearly true (every x face is 10,777.6804 um2) and on a mixed patch is
            # not.
            per_axis[name] = {"faces": int(m.sum()),
                              "area_share": float(a[m].sum() / a.sum()),
                              "mean_m": float(d[m].mean()),
                              "mean_area_weighted_m": float((d[m] * a[m]).sum() / a[m].sum()),
                              "max_m": float(d[m].max())}
    return {
        "faces": int(len(d)),
        "area_weighted_mean_m": float((d * w).sum()),
        "median_m": float(np.median(d)),
        "p95_m": float(np.percentile(d, 95)),
        "p99_m": float(np.percentile(d, 99)),
        "max_m": float(d.max()),
        "area_share": share,
        "area_share_over": over,
        "per_axis": per_axis,
        "depth_axis": depth_axis,
        "workers": int(workers),
        "parallel_fallback": fallback,
        "why": "",
    }


def conformality(case: Path, region_a: str, region_b: str, *,
                 rel_tol: float = CONFORMAL_REL_TOL, a_patch: Patch | None = None) -> dict:
    """Do two regions SHARE their interface faces, or merely count the same number of them.

    Three independent answers, because each one alone is insufficient:

      COUNT. Necessary and nowhere near sufficient: two sides stay equal in number while the
      geometry drifts.

      AREA, integrated separately on each side. Catches drift, and cannot tell two different
      tilings of the same patch apart.

      POSITION, as the nearest-neighbour DISTANCE between the two face-centre sets, against a
      tolerance tied to floating-point noise on the coordinate magnitude. This is the one that
      decides.

    IT IS A DISTANCE AND NOT A HASH, and that is a correction. A hash of rounded coordinates gives
    a FALSE FAIL whenever a value lands on a rounding boundary - the two sides' centroids come from
    the same vertices in opposite WINDING, so their floating-point means differ in the last bit.
    Measured on a mesh `splitMeshRegions` cut from one block: real distance 8.5e-18 m, and 32 of
    1,928 rounded triples different. Coarsening does not help (32 at 1e-11, 4 at 1e-10, 288 at
    1e-9). Earlier meshes passed the hash by luck.

    The alternative to a conformal split, matching two meshes afterwards, was measured on this part
    at +34% / -40% local flux error over 21,708,529 faces and refused.

    `a_patch` IS THE A SIDE ALREADY READ, and handing it over is how the one pipeline caller stops
    paying for the same parse twice. `runner._measure_region` reads `<a>_to_<b>` with
    `patch_geometry` a few lines before this is called, and this function then read the very same
    patch of the very same region AGAIN - so every delivery parsed the coolant's `faces` and
    `points` twice and the metal's once.

    WHAT ONE PARSE COSTS, measured 2026-12-15 on this box over the real two-region
    `runs/corintis_straight_baseline_100um-2across` coolant region (249,331,738 B of `faces`,
    87,455,027 B of `points`, 7,413,200 faces, 2,189,200 of them on the interface):

        read_points     1.719 s   16.5%    50.89 MB/s
        read_faces      8.325 s   80.0%    29.95 MB/s
        read_boundary   0.001 s    0.0%
        face_geometry   0.357 s    3.4%    6.13 M faces/s
        patch_geometry 10.403 s            peak RSS 3,552 MB

    Four fifths of a patch read is `read_faces` tokenising ASCII in Python - the same share its own
    docstring measured on 2026-12-02 on a different mesh - and it reads the WHOLE `faces` file to
    reach one patch's slice of it. That is why this is worth a parameter rather than a comment: on
    the delivered 69,313,632-cell plate (job 64c5ef27) the coolant's `faces` is 4,174,871,929 B and
    its `points` 1,995,604,662 B, so at these rates the duplicate read is about 180 s of a
    1,780 s measurement phase.
    """
    import numpy as np
    case = Path(case)
    want_a = f"{region_a}_to_{region_b}"
    # A PATCH UNDER ANOTHER NAME IS READ HERE ANYWAY rather than trusted. This is the measurement
    # that decides whether the split is conformal (the docstring calls position "the one that
    # decides"), and measuring the wrong patch quickly is worse than measuring the right one
    # slowly - so the fast path is taken only when the caller's patch IS this patch.
    pa = (a_patch if a_patch is not None and getattr(a_patch, "name", None) == want_a
          else patch_geometry(case / "constant" / region_a / "polyMesh", want_a))
    pb = patch_geometry(case / "constant" / region_b / "polyMesh",
                        f"{region_b}_to_{region_a}")

    # AN EMPTY SIDE IS A FAILED SPLIT AND NOT AN ERROR. `pa.centre.min(axis=0)` raises
    # `ValueError: zero-size array to reduction operation` on a zero-face patch, which is an
    # unhandled exception out of a measurement, so `gates.gate_conformal` was never reached at all
    # on exactly the split that had gone wrong. It is reported as a verdict instead.
    if not len(pa) or not len(pb):
        return {"faces": (len(pa), len(pb)), "count_match": len(pa) == len(pb),
                "area_m2": (float(pa.area.sum()), float(pb.area.sum())),
                "area_rel_diff": float("nan"), "diag_m": float("nan"), "tol_m": float("nan"),
                "worst_centre_distance_m": float("nan"), "position_match": False,
                "conformal": False,
                "why": f"the interface has {len(pa):,} faces on the {region_a} side and "
                       f"{len(pb):,} on the {region_b} side, so the two regions do not share one"}

    A, B = float(pa.area.sum()), float(pb.area.sum())
    rel = abs(A - B) / max(A, B, 1e-300)

    lo = np.minimum(pa.centre.min(axis=0), pb.centre.min(axis=0))
    hi = np.maximum(pa.centre.max(axis=0), pb.centre.max(axis=0))
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    tol = diag * rel_tol

    # CHUNKED ON THE RIGHT AXIS. The old loop chunked `pa` at 512 and then materialised the WHOLE
    # of `pb` for each chunk, so a real delivered interface - 21.7M faces - asked for 512 x 21.7M
    # x 3 doubles, about 266 GB, in one allocation. The gate its own docstring calls "the one that
    # decides" could not run on anything but a toy. A k-d tree is O(n log n) and exact; the brute
    # force stays as a fallback and now chunks BOTH sides, so it is bounded in memory and simply
    # slow.
    worst = 0.0
    tree = None
    try:
        from scipy.spatial import cKDTree
        tree = cKDTree(pb.centre)
    except Exception:
        tree = None
    if tree is not None:
        for s0 in range(0, len(pa), 65536):
            d, _ = tree.query(pa.centre[s0:s0 + 65536], k=1)
            worst = max(worst, float(np.max(d)))
    else:
        for s0 in range(0, len(pa), 512):
            Q = pa.centre[s0:s0 + 512]
            best = np.full(len(Q), np.inf)
            for s1 in range(0, len(pb), 8192):
                R = pb.centre[s1:s1 + 8192]
                best = np.minimum(best,
                                  np.linalg.norm(Q[:, None, :] - R[None, :, :], axis=2).min(axis=1))
            worst = max(worst, float(best.max()))

    return {
        "faces": (len(pa), len(pb)),
        "count_match": len(pa) == len(pb),
        "area_m2": (A, B),
        "area_rel_diff": rel,
        "diag_m": diag,
        "tol_m": tol,
        "worst_centre_distance_m": worst,
        "position_match": worst <= tol,
        "conformal": len(pa) == len(pb) and worst <= tol,
        "why": "",
    }
