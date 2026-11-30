# Responsibility: Measure what a body-fitted mesh actually delivered - cells across a passage, wall position against the CAD, and interface conformality.
# Owns: the chord scan, the exact point-to-surface distance, and the conformality proof. The ONE implementation; devtools is a CLI over this.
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
    i = text.find("FoamFile")
    return text if i < 0 else text[text.find("}", i) + 1:]


def read_points(polymesh: Path):
    import numpy as np
    t = _body((Path(polymesh) / "points").read_text())
    nums = []
    for tok in t.replace("(", " ").replace(")", " ").split():
        try:
            nums.append(float(tok))
        except ValueError:
            pass
    n = int(nums[0])
    return np.asarray(nums[1:1 + 3 * n]).reshape(n, 3)


def read_faces(polymesh: Path):
    """Face connectivity as (flat vertex list, per-face size).

    TOKENISED, not matched line by line, because a long face spans lines. OpenFOAM writes a short
    face as `4(a b c d)` on one line and a long one as a count, then `(`, then ONE VERTEX PER LINE.
    `refineMesh`'s transition cells make long faces: a **67-vertex** face appeared in the first mesh
    this route built with a refined sub-box, and a line-anchored regex dropped it, leaving the list
    one face short of what `boundary` declares.

    AND A SHORT LIST IS AN ERROR, not a result. The dropped face surfaced as an IndexError in the
    caller, which was luck; a reader that quietly returns a short list gives a wrong answer to every
    question asked of it afterwards. So the declared count is checked against what was parsed.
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


def read_boundary(polymesh: Path) -> dict[str, tuple[int, int]]:
    t = _body((Path(polymesh) / "boundary").read_text())
    out = {}
    for m in re.finditer(r"([A-Za-z_][\w.]*)\s*\{([^}]*)\}", t):
        nf = re.search(r"nFaces\s+(\d+)", m.group(2))
        sf = re.search(r"startFace\s+(\d+)", m.group(2))
        if nf and sf:
            out[m.group(1)] = (int(nf.group(1)), int(sf.group(1)))
    return out


def patch_geometry(polymesh: Path, patch: str) -> Patch:
    """One patch's per-face centroid, unit normal and area, by Newell's method.

    Newell and not a triangle cross product: a snapped wall face can have more than three vertices
    and need not be planar, and Newell's normal is the exact area vector of the polygon either way.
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
    cent = np.zeros((nf, 3))
    nvec = np.zeros((nf, 3))
    for k in range(sf, sf + nf):
        v = P[conn[off[k]:off[k + 1]]]
        cent[k - sf] = v.mean(axis=0)
        n = np.zeros(3)
        for i in range(len(v)):
            a, b = v[i], v[(i + 1) % len(v)]
            n[0] += (a[1] - b[1]) * (a[2] + b[2])
            n[1] += (a[2] - b[2]) * (a[0] + b[0])
            n[2] += (a[0] - b[0]) * (a[1] + b[1])
        nvec[k - sf] = 0.5 * n
    area = np.linalg.norm(nvec, axis=1)
    unit = nvec / np.where(area[:, None] > 0, area[:, None], 1.0)
    return Patch(patch, cent, unit, area)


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
    run = [vals[0]]
    for x in vals[1:]:
        if x - run[-1] <= tol:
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
    if not len(widths):
        return {"walls": len(pos), "widths_m": [float(g) for g in gaps], "median_m": None,
                "cv": None, "across": None,
                "why": f"no gap within {tol_frac:.0%} of the declared {passage_m * 1e6:.2f} um; "
                       f"gaps are {np.array2string(gaps * 1e6, precision=2)} um"}
    med = float(np.median(widths))
    cv = float(widths.std() / widths.mean()) if len(widths) > 1 else 0.0
    return {
        "walls": len(pos),
        "widths_m": [float(w) for w in widths],
        "median_m": med,
        "cv": cv,
        "modes": _modes(widths),
        "across": None,          # filled by the caller, which knows the plan's across cell
        "why": "",
    }


def _modes(widths, *, tol: float = 5e-6) -> list[tuple[float, float]]:
    """Distinct width populations and their shares.

    This is the staircase test. The CAD is unimodal at CV 0.89%; the delivered cut-cell mesh is
    trimodal at 88.014 / 110.017 / 132.021 um, which is the defect stated as a measurement.
    """
    import numpy as np
    v = np.sort(np.asarray(widths))
    groups: list[list[float]] = [[float(v[0])]]
    for x in v[1:]:
        if x - groups[-1][-1] <= tol:
            groups[-1].append(float(x))
        else:
            groups.append([float(x)])
    n = len(v)
    return [(float(np.mean(g)), len(g) / n) for g in groups]


def distance_to_surface(points, tri, *, chunk: int = 200):
    """Exact distance from each point to the nearest triangle of a surface.

    Exact point-to-TRIANGLE, not point-to-vertex and not point-to-centroid: a 100 um channel
    tessellated into 1.5 mm triangles has vertices far from most of its own wall, so a vertex
    distance reports tens of microns on a perfect mesh.
    """
    import numpy as np
    A, B, C = tri[:, 0], tri[:, 1], tri[:, 2]
    tc = tri.mean(axis=1)
    rad = np.max(np.linalg.norm(tri - tc[:, None, :], axis=2), axis=1)
    out = np.empty(len(points))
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
    inside = (v >= 0) & (w >= 0) & (v + w <= 1)
    perp = np.abs(np.einsum("ij,ij->i", ap, n)) / np.sqrt(nn)

    def edge(Pa, Qb):
        pq = Qb - Pa
        den2 = np.einsum("ij,ij->i", pq, pq)
        t = np.clip(np.einsum("ij,ij->i", p - Pa, pq) / np.where(den2 > 0, den2, 1.0), 0.0, 1.0)
        return np.linalg.norm(p - (Pa + t[:, None] * pq), axis=1)

    return np.where(inside, perp, np.minimum(np.minimum(edge(A, B), edge(B, C)), edge(C, A)))


def wall_position_error(p: Patch, tri, *, band: tuple[float, float] | None = None,
                        depth_axis: int = 1) -> dict:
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
    """
    import numpy as np
    keep = np.ones(len(p), dtype=bool)
    if band is not None:
        keep = ((p.centre[:, depth_axis] >= band[0]) & (p.centre[:, depth_axis] <= band[1]))
    c, a, u = p.centre[keep], p.area[keep], p.normal[keep]
    if not len(c):
        return {"faces": 0, "area_share": (0.0, 0.0, 0.0), "why": "no faces in the band"}
    d = distance_to_surface(c, tri)
    w = a / a.sum()
    # Share of area whose normal lies along each axis, within a degree. The three need not sum to
    # one: a snapped wall at 23 degrees belongs to none of them, and that is itself informative.
    share = tuple(float(a[np.abs(u[:, i]) > np.cos(np.radians(1.0))].sum() / a.sum())
                  for i in range(3))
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
        "per_axis": per_axis,
        "depth_axis": depth_axis,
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

    A, B = float(pa.area.sum()), float(pb.area.sum())
    rel = abs(A - B) / max(A, B, 1e-300)

    lo = np.minimum(pa.centre.min(axis=0), pb.centre.min(axis=0))
    hi = np.maximum(pa.centre.max(axis=0), pb.centre.max(axis=0))
    diag = float(np.linalg.norm(hi - lo)) or 1.0
    tol = diag * rel_tol

    worst = float("inf")
    if len(pa) and len(pb):
        worst = 0.0
        # Chunked, because the interface runs to millions of faces on a real delivery.
        for s0 in range(0, len(pa), 512):
            Q = pa.centre[s0:s0 + 512]
            d = np.linalg.norm(Q[:, None, :] - pb.centre[None, :, :], axis=2).min(axis=1)
            worst = max(worst, float(d.max()))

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
    }
