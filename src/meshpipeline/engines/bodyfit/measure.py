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

    Handles both ASCII and binary STL, because the parts arrive as both.
    """
    import numpy as np

    p = Path(path)
    raw = p.read_bytes()
    if raw[:5] == b"solid" and b"facet" in raw[:512]:
        text = raw.decode("ascii", "replace")
        vals = [float(t) for line in text.splitlines() if line.strip().startswith("vertex")
                for t in line.split()[1:4]]
        tris = np.asarray(vals, dtype=float).reshape(-1, 3, 3)
    else:
        n = int(np.frombuffer(raw[80:84], dtype="<u4")[0])
        body = np.frombuffer(raw[84:], dtype=np.uint8)
        n = min(n, body.size // 50)
        if n <= 0:
            raise ValueError(f"{p} carries no triangles")
        rec = body[:n * 50].reshape(n, 50)
        tris = rec[:, 12:48].copy().view("<f4").reshape(n, 3, 3).astype(float)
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
#: 10,000, 15,000 and 20,000 - while 30,000 and 100,000 came out at 0.398 and 0.407 s. 10,000 sits
#: in the middle of that band and was the fastest size in both passes, by 10% to 28% over 100,000
#: depending on the repeat count.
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
#: 5.7 GB each, for a peak of 17.0 + 5.7 + 5.7 = 28.3 GB on a 15 GB box. That is memory the
#: per-face loop never needed, so a reader with no block would have traded 2.5 hours for an OOM.
#: THAT ARITHMETIC IS CHECKED AGAINST A MEASUREMENT, not only projected: on the 11,446,106-face
#: mesh above, which is 99.5% quads, gathering the whole mesh at once peaked at 3,031 MiB against
#: 1,199 MiB at block 10,000, a delta of 1,832 MiB = 1.92 GB, where the same formula predicts
#: 1.099 + 0.366 + 0.366 = 1.83 GB. Within 5%, and the 5% is the non-quad groups and the
#: `nonzero`/fancy-index temporaries the gather allocates beside the three arrays counted here.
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
        keep &= (p.centre[:, depth_axis] >= band[0]) & (p.centre[:, depth_axis] <= band[1])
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
        keep &= (cent[:, depth_axis] >= band[0]) & (cent[:, depth_axis] <= band[1])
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
    """
    import numpy as np
    keep = np.ones(len(p), dtype=bool)
    if band is not None:
        keep = ((p.centre[:, depth_axis] >= band[0]) & (p.centre[:, depth_axis] <= band[1]))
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
            per_axis[name] = {"faces": int(m.sum()),
                              "area_share": float(a[m].sum() / a.sum()),
                              "mean_m": float(d[m].mean()),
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
                 rel_tol: float = CONFORMAL_REL_TOL) -> dict:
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
    """
    import numpy as np
    case = Path(case)
    pa = patch_geometry(case / "constant" / region_a / "polyMesh",
                        f"{region_a}_to_{region_b}")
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
