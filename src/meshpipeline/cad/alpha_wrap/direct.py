# Responsibility: LAD-cfd-tmp15 - a triangle file that is already one clean closed surface is not wrapped: its own
# triangles are read for closure and handed to the wall's sized remesh instead of the caps, the wrap and the projection.
# Owns: the reading (closed, two triangles on every edge, one fan round every point, wound one way, crossing nowhere,
# no piece inside another), the turning of each piece outward, and the told line either way.
# Boundaries: millimetres; triangles only; it decides whether the file is clean, nothing about the mesh.
# Collaborates with: cad/alpha_wrap/stage.py (run_wrap_wall(direct=True)), cad/alpha_wrap/gate.py (the same checks a
# wall passes), engines/bodyfit/bodyfit_mesh.wall_crossings.
"""LAD-cfd-tmp15: A CLEAN TRIANGLE FILE IS RE-MESHED, NOT WRAPPED.

A triangle file in external flow went to the wrap whatever it held. When it is already one clean closed surface - no
open edge, no edge shared by more than two triangles, one fan of triangles round every point, every piece wound one way
and facing out, no triangle crossing another, no piece inside another - the wrap adds nothing but its offset and its
rounding. Such a file skips the caps, the wrap and the projection: its own triangles go to WRAP-4's sized remesh (the
averaged-normal size field, edges over PLAN-cfd-10's 30 degrees kept as mesh edges), then the gate, the layers and the
cube core as any wall. A file that is not clean still goes to the wrap, and the told line says what was found; a clean
file whose remesh or gate cannot finish goes to the wrap too, and says so.
"""
from __future__ import annotations

from collections import deque

import numpy as np

RULE = "LAD-cfd-tmp15"
#: the edges mmgs keeps as edges on a clean file's own surface: PLAN-cfd-10's sharp edge (WRAP-4's sharp test), not the
#: wrap's 40 degrees (that is for a wrap's own faceting, which a drawn surface does not have)
RIDGE_DEG = 30.0


def orient(F: np.ndarray) -> tuple[np.ndarray, int]:
    """(triangles turned to agree with their neighbours across every two-triangle edge, how many edges still run the
    same way in both - a one-sided piece, which no turning mends)."""
    F = np.asarray(F, np.int64).reshape(-1, 3)
    nf = len(F)
    e = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    face = np.tile(np.arange(nf), 3)
    key = np.sort(e, axis=1)
    fwd = e[:, 0] < e[:, 1]
    order = np.lexsort((key[:, 1], key[:, 0]))
    ks = key[order]
    same = np.flatnonzero((ks[1:] == ks[:-1]).all(axis=1))
    h0, h1 = order[same], order[same + 1]
    nbr: list[list[tuple[int, bool]]] = [[] for _ in range(nf)]
    for a, b in zip(h0.tolist(), h1.tolist(), strict=True):
        s = bool(fwd[a] == fwd[b])
        nbr[int(face[a])].append((int(face[b]), s))
        nbr[int(face[b])].append((int(face[a]), s))
    flip = np.zeros(nf, bool)
    seen = np.zeros(nf, bool)
    for s0 in range(nf):
        if seen[s0]:
            continue
        seen[s0] = True
        q = deque([s0])
        while q:
            f = q.popleft()
            for g, s in nbr[f]:
                if not seen[g]:
                    seen[g] = True
                    flip[g] = bool(flip[f] ^ s)
                    q.append(g)
    out = F.copy()
    out[flip] = out[flip][:, ::-1]
    e2 = np.vstack([out[:, [0, 1]], out[:, [1, 2]], out[:, [2, 0]]])
    bad = int(len(e2) - len(np.unique(e2, axis=0)))
    return out, bad


def fan_points(F: np.ndarray, nv: int) -> int:
    """How many points the triangles round them meet in more than one fan (two pieces touching at a point)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    F = np.asarray(F, np.int64).reshape(-1, 3)
    nf = len(F)
    if not nf:
        return 0
    # corners (face, k) of one point joined across each shared edge: one fan is one joined set
    k0 = np.repeat(np.arange(3)[None, :], nf, axis=0).ravel()
    f0 = np.repeat(np.arange(nf), 3)
    a = F[f0, k0]
    b = F[f0, (k0 + 1) % 3]
    key = np.sort(np.stack([a, b], axis=1), axis=1)
    order = np.lexsort((key[:, 1], key[:, 0]))
    ks = key[order]
    same = np.flatnonzero((ks[1:] == ks[:-1]).all(axis=1))
    h0, h1 = order[same], order[same + 1]

    def corner(h, which):
        k = k0[h] if which == 0 else (k0[h] + 1) % 3
        return f0[h] * 3 + k
    same_dir = a[h0] == a[h1]
    # the corner of the same point in each triangle
    c_a0 = corner(h0, 0)
    c_b0 = corner(h0, 1)
    c_a1 = np.where(same_dir, corner(h1, 0), corner(h1, 1))
    c_b1 = np.where(same_dir, corner(h1, 1), corner(h1, 0))
    r = np.concatenate([c_a0, c_b0])
    c = np.concatenate([c_a1, c_b1])
    g = coo_matrix((np.ones(len(r), np.int8), (r, c)), shape=(3 * nf, 3 * nf))
    _n, lab = connected_components(g, directed=False)
    pt = F.ravel()
    pairs = np.unique(np.stack([pt, lab], axis=1), axis=0)
    fans = np.bincount(pairs[:, 0], minlength=nv)
    return int((fans > 1).sum())


def read_closed(V: np.ndarray, F: np.ndarray) -> tuple[np.ndarray | None, dict]:
    """(the triangles wound outward, piece by piece - or None when the file is not one clean closed surface, record).
    The record says what was found, in numbers and a plain reason."""
    from meshpipeline.cad.alpha_wrap.enclosed import nested_pieces
    from meshpipeline.cad.alpha_wrap.mesh_ops import open_and_shared, pieces, volumes
    from meshpipeline.engines.bodyfit.bodyfit_mesh import wall_crossings
    F = np.asarray(F, np.int64).reshape(-1, 3)
    rec: dict = {"rule": RULE, "triangles": int(len(F))}
    op, sh = open_and_shared(F)
    rec.update(open_edges=op, shared_edges=sh)
    if op or sh:
        rec["why"] = " and ".join(x for x in (f"{op:,} open edges" if op else "",
                                              f"{sh:,} edges shared by more than two triangles" if sh else "") if x)
        return None, rec
    Fo, one_sided = orient(F)
    rec["one_sided_edges"] = one_sided
    if one_sided:
        rec["why"] = "a piece of it has no inside and outside (its triangles cannot all be wound one way)"
        return None, rec
    fans = fan_points(Fo, len(V))
    rec["pinched_points"] = fans
    if fans:
        rec["why"] = f"{fans:,} points where pieces of it touch at a single point"
        return None, rec
    lab = pieces(Fo, len(V))
    vol = volumes(V, Fo, lab)
    turn = vol[lab] < 0
    Fo[turn] = Fo[turn][:, ::-1]
    vol = np.abs(vol)
    rec["pieces"] = int(len(vol))
    if (vol <= 0).any():
        rec["why"] = "a piece of it encloses no volume"
        return None, rec
    nested = nested_pieces(V, Fo, lab) if len(vol) > 1 else 0
    rec["nested_pieces"] = int(nested)
    if nested:
        rec["why"] = f"{nested} pieces of it lie inside another"
        return None, rec
    c = wall_crossings(V, Fo)
    rec["crossing_triangles"] = int(len(c))
    if len(c):
        rec["why"] = f"{len(c):,} of its triangles cross others"
        return None, rec
    rec["clean"] = True
    return Fo, rec


def words(rec: dict) -> str:
    """The told line for a triangle file: re-meshed from its own surface, or wrapped and why (what was found, or why
    the re-mesh of a clean file could not finish)."""
    if rec.get("used"):
        n = int(rec.get("pieces") or 1)
        return (f"Your triangle file is {'one clean closed surface' if n <= 1 else f'{n} clean closed surfaces'}, so "
                "the mesh's wall was re-meshed from its own triangles (no wrap): its sharp edges are kept as edges.")
    if rec.get("fell_back"):
        return (f"Your triangle file is one clean closed surface, but re-meshing it directly did not finish "
                f"({str(rec['fell_back']).rstrip('.')}), so it was wrapped instead.")
    if rec.get("why"):
        return f"Your triangle file is not one clean closed surface ({rec['why']}), so it was wrapped."
    return ""


def delivered_words(rec: dict, *, bare_spots: int | None = None, bare_share: float | None = None) -> str:
    """The sentence a mesh whose wall was re-meshed from a clean triangle file carries (rec: the wall stage's record):
    what was done, how close the wall sits to the file, what was limited - never a wrap it did not have."""
    from meshpipeline.cad.alpha_wrap.words import CLOCK_CUT, _mm
    d = rec.get("distances") or {}
    parts = [words(rec.get("direct") or {})]
    if d.get("wall_to_file_p95_mm") is not None:
        parts.append(f"The mesh's wall sits within {_mm(d.get('wall_to_file_p95_mm'))} of your file over 95% of it, "
                     f"{_mm(d.get('wall_to_file_max_mm'))} at the worst point.")
    lim = (rec.get("remesh") or {}).get("budget_limited")
    if isinstance(lim, dict) and lim.get("triangles"):
        parts.append(f"The wall's detail was limited to keep the run to a sensible time: wall cells of about "
                     f"{_mm(lim.get('wall_cell_p50_mm'))} ({int(lim['triangles']):,} wall triangles instead of "
                     f"{int(lim.get('first_triangles') or 0):,}). Ask for a finer mesh, or type a wall size, to get more.")
    if bare_spots:
        share = f" ({100.0 * float(bare_share):.2g}% of the wall)" if bare_share else ""
        parts.append(f"{int(bare_spots)} small spot{'s' if int(bare_spots) != 1 else ''}{share} lost "
                     f"{'their' if int(bare_spots) != 1 else 'its'} wall layers so every cell checks out.")
    cuts = [str(c) for c in (rec.get("clock_cuts") or []) if str(c).strip()]
    if cuts:
        parts.append(CLOCK_CUT.format(where=", ".join(dict.fromkeys(cuts))))
    return " ".join(p for p in parts if p)


__all__ = ["RIDGE_DEG", "RULE", "delivered_words", "fan_points", "orient", "read_closed", "words"]
