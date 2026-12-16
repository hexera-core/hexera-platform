# Responsibility: The engineer's joints on an FEA assembly (a mesh of several solids): which pairs of parts meet - they share faces (the build fragments touching parts, so they share nodes there) or face each other across a small gap - how each pair is joined (set_joints: bonded, contact or tie; with no command, bonded where they touch), and the assembly's solver files written through engines/fea_assembly_deck with the open-joint check.
# Boundaries: pure over a solid mesh (abaqus_deck.SolidMesh, tetrahedra) and the engineer's commands; it meshes nothing and decides nothing the commands do not say. A pair it cannot join is said, never fatal.
# Collaborates with: engines/fea_engineer.py (write_delivery writes the files), engineer/routes/gmsh_fea.py (the build's facts and its row), engines/fea_assembly_deck.py (prepare, write_all, open_joints), cad/fea_joins.py (the small-gap limit), cad/fea_pairs.py (the pair types and counts).
"""THE ENGINEER'S JOINTS ON AN ASSEMBLY.

The build fragments an assembly, so parts that touch share their faces - and their nodes - there: a
bonded joint as one mesh. Each pair of parts that meets is joined as the engineer's set_joints says:

* BONDED (the default where parts touch): the shared nodes stand; the joint's faces are named on each
  side (Bond_n_Part_k). Parts that face each other across a small gap are tied (a tie closes a gap).
* TIE: where the parts touch, the second part gets its own nodes on the shared faces (the same places,
  new numbers) and the two sides are tied (*TIE, Nastran BCTABLE IGLUE=1, Ansys CONTA174 KEYOPT(12)=5);
  across a small gap, tied with the gap as the reach.
* CONTACT: as a tie, but a contact pair (*CONTACT PAIR, BCTABLE IGLUE=0, CONTA174 KEYOPT(12)=0).

Parts are Part_k with k the engineer's part number (P3 -> Part_3), faces Part_k_Face_j with j the
engineer's face number (F12 on P3 -> Part_3_Face_12), so a number the engineer saw names the same thing
in the solver files.
"""
from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

KINDS = ("bonded", "contact", "tie")
#: a pair that meets and is left unjoined (parts across a gap with no command joining them)
OFF = "off"
#: two faces face each other when their outward normals are within this angle of opposite (cad/fea_joins.FACING_DEG)
FACING_COS = math.cos(math.radians(45.0))
#: a face meets the other part across a gap when at least this share of its area faces it within the gap
NEAR_AREA_SHARE = 0.05
#: each triangle is measured exactly against this many of the other part's nearest triangles (by their centres)
NEAR_K = 8
_CHUNK = 20000
#: the facts list at most this many pairs and joints (the rest are counted): a big assembly stays readable
FACT_ROWS = 40
#: the solver files' words for each way a pair is joined
JOINED_WORDS = {
    "bonded": "bonded - one mesh there, the parts share their nodes",
    "tie": "tied - each part has its own nodes there, joined by a tie (*TIE, Nastran glue IGLUE=1, Ansys bonded "
           "contact)",
    "contact": "a contact pair - each part has its own nodes there and they can slide or separate (hard, "
               "frictionless: change it to your case)",
    OFF: "not joined",
}


def commands(controls: list[dict] | None) -> list[dict]:
    """The engineer's set_joints commands, in the order set."""
    return [c for c in controls or [] if c.get("op") == "joints"]


def part_no(ref: Any) -> int | None:
    s = str(ref).strip()
    return int(s[1:]) if s[:1] in ("P", "p") and s[1:].isdigit() else None


def _covers(c: dict, p: int, q: int) -> bool:
    pairs = c.get("pairs") or []
    if not pairs:
        return True
    for pr in pairs:
        if isinstance(pr, (list, tuple)) and len(pr) >= 2:
            a, b = part_no(pr[0]), part_no(pr[1])
            if a is not None and b is not None and {a, b} == {p, q}:
                return True
    return False


def kind_of(cmds: list[dict], p: int, q: int, touching: bool) -> tuple[str, dict | None]:
    """(how the pair is joined, the command that says so): the last set_joints that covers the pair; with none,
    bonded where the parts touch (one mesh) and not joined where they are apart."""
    c = next((c for c in reversed(cmds) if _covers(c, p, q)), None)
    if c is None or str(c.get("how")) not in KINDS:
        return ("bonded" if touching else OFF), None
    return str(c["how"]), c


@dataclass
class Pair:
    p: int
    q: int
    shared: list[int]                                   # face tags both parts bound (one mesh there)
    near: dict[int, list[int]]                          # part -> its faces facing the other across a gap
    gap: tuple[float, float] | None                     # the narrowest and widest gap measured (mesh units)
    limit: float                                        # the gap read as meeting (mesh units)
    how: str                                            # bonded | contact | tie | off
    by: str | None = None                               # the command's id; None: the default
    gap_given: bool = False

    @property
    def gap_joined(self) -> bool:
        return bool(self.near.get(self.p)) and bool(self.near.get(self.q))


@dataclass
class Plan:
    vols: list[int]
    bound: dict[int, list[int]]
    pairs: list[Pair]
    mm: float                                           # millimetres per mesh unit
    cmds: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _tris(rows: Any) -> np.ndarray:
    r = np.asarray(rows, dtype=np.int64)
    return r.reshape(len(r), -1)[:, :3] if len(r) else np.zeros((0, 3), dtype=np.int64)


def bounding(mesh) -> tuple[list[int], dict[int, list[int]], dict[int, np.ndarray]]:
    """(the solids, each face's solids - a face two solids share bounds both -, each solid's nodes as a mask)."""
    el = np.asarray(mesh.elements, np.int64)
    vol = np.asarray(mesh.element_volume, np.int64)
    vols = sorted({int(v) for v in vol.tolist()})
    big = int(np.asarray(mesh.node_ids, np.int64).max()) + 1
    has: dict[int, np.ndarray] = {}
    for v in vols:
        h = np.zeros(big, dtype=bool)
        c = el[vol == v]
        h[c[c > 0]] = True
        has[v] = h
    bound: dict[int, list[int]] = {}
    for t, rows in (mesh.faces or {}).items():
        tri = _tris(rows)
        if len(tri):
            bound[int(t)] = [v for v in vols if has[v][tri].all(axis=1).mean() > 0.5]
    return vols, bound, has


# ------------------------------------------------------------------------------------------------ the near faces
def _skin(X: np.ndarray, row: np.ndarray, el_part: np.ndarray, tri: np.ndarray):
    """The triangles of a part's own faces: centres, outward unit normals (away from their element), areas, corners."""
    from meshpipeline.engines.gmsh.abaqus_deck import TET_FACE_CORNERS, TetFaceIndex

    e, lab = TetFaceIndex(el_part).lookup(tri)
    other = 6 - np.asarray(TET_FACE_CORNERS)[lab - 1].sum(axis=1)       # the corner off the face (0+1+2+3 = 6)
    a, b, c = (X[row[tri[:, k]]] for k in range(3))
    d = X[row[el_part[e, other]]]
    n = np.cross(b - a, c - a)
    mag = np.linalg.norm(n, axis=1)
    n = n / np.maximum(mag, 1e-300)[:, None]
    n[np.einsum("ij,ij->i", n, d - a) > 0] *= -1.0
    return (a + b + c) / 3.0, n, 0.5 * mag, np.stack([a, b, c], axis=1)


def _facing_gap(pts: np.ndarray, normals: np.ndarray, tri_b: np.ndarray, cent_b: np.ndarray,
                n_b: np.ndarray) -> np.ndarray:
    """Each point's distance to the nearest of the other part's triangles that faces it (inf: none near)."""
    from scipy.spatial import cKDTree

    from meshpipeline.engines.fea_assembly_deck import _point_triangle_exact

    out = np.full(len(pts), np.inf)
    if not len(pts) or not len(cent_b):
        return out
    tree = cKDTree(cent_b)
    k = min(NEAR_K, len(cent_b))
    for s in range(0, len(pts), _CHUNK):
        P, N = pts[s:s + _CHUNK], normals[s:s + _CHUNK]
        _d, idx = tree.query(P, k=k)
        idx = np.asarray(idx).reshape(len(P), k)
        t = tri_b[idx]
        d = _point_triangle_exact(P[:, None, :], t[:, :, 0], t[:, :, 1], t[:, :, 2])
        facing = np.einsum("ij,ikj->ik", N, n_b[idx]) <= -FACING_COS
        out[s:s + len(P)] = np.where(facing, d, np.inf).min(axis=1)
    return out


def near_pairs(mesh, vols: list[int], bound: dict[int, list[int]], limit_of) -> tuple[dict, list[str]]:
    """Pairs of parts whose own faces face each other within the pair's gap limit (mesh units):
    {(p, q): {"faces": {p: [tags], q: [tags]}, "gap": (narrowest, widest)}}, and what could not be measured (one
    part that cannot be read is said; the rest are measured)."""
    X = np.asarray(mesh.xyz, float)
    ids = np.asarray(mesh.node_ids, np.int64)
    row = np.full(int(ids.max()) + 1, -1, np.int64)
    row[ids] = np.arange(len(ids))
    el = np.asarray(mesh.elements, np.int64)
    vol = np.asarray(mesh.element_volume, np.int64)
    skins: dict[int, tuple] = {}
    said: list[str] = []
    for v in vols:
        own = [t for t, vs in sorted(bound.items()) if vs == [v]]
        blocks = [(_tris(mesh.faces[t]), t) for t in own]
        blocks = [(b, t) for b, t in blocks if len(b)]
        if not blocks:
            continue
        try:
            tri = np.concatenate([b for b, _t in blocks])
            tag = np.concatenate([np.full(len(b), t, np.int64) for b, t in blocks])
            cent, n, area, corners = _skin(X, row, el[vol == v], tri)
        except Exception as exc:  # noqa: BLE001 - this part's gaps are not measured; the others are
            said.append(f"P{v}'s faces could not be read for gaps ({type(exc).__name__}: {str(exc)[:120]})")
            continue
        flat = corners.reshape(-1, 3)
        skins[v] = (tag, cent, n, area, corners, flat.min(axis=0), flat.max(axis=0))
    out: dict[tuple[int, int], dict] = {}
    for i, p in enumerate(vols):
        for q in vols[i + 1:]:
            if p not in skins or q not in skins:
                continue
            lim = float(limit_of(p, q))
            if lim <= 0:
                continue
            lo_p, hi_p = skins[p][5], skins[p][6]
            lo_q, hi_q = skins[q][5], skins[q][6]
            if np.any(lo_p - lim > hi_q) or np.any(lo_q - lim > hi_p):
                continue
            faces: dict[int, list[int]] = {p: [], q: []}
            gaps: list[np.ndarray] = []
            for a, b in ((p, q), (q, p)):
                tag, cent, n, area, _c, _lo, _hi = skins[a]
                _t, cent_b, n_b, _ar, corners_b, lo, hi = skins[b]
                cand = np.flatnonzero(np.all((cent >= lo - lim) & (cent <= hi + lim), axis=1))
                if not len(cand):
                    continue
                d = _facing_gap(cent[cand], n[cand], corners_b, cent_b, n_b)
                near = d <= lim * (1.0 + 1e-6)
                for t in sorted(set(tag[cand[near]].tolist())):
                    on = tag[cand] == t
                    got = float(area[cand][on & near].sum())
                    if got > 0 and got >= NEAR_AREA_SHARE * float(area[tag == t].sum()):
                        faces[a].append(int(t))
                        gaps.append(d[on & near])
            if faces[p] and faces[q]:
                g = np.concatenate(gaps)
                out[(p, q)] = {"faces": faces, "gap": (float(g.min()), float(g.max()))}
    return out, said


# ------------------------------------------------------------------------------------------------------ the plan
def plan(mesh, controls: list[dict] | None, *, mm_per_unit: float) -> Plan:
    """Every pair of parts that meets and how it is joined. `mm_per_unit`: millimetres per unit of the mesh's
    coordinates (1 for a mesh in mm, 1000 for one in metres)."""
    from meshpipeline.cad.fea_joins import gap_limit_mm

    mm = float(mm_per_unit)
    cmds = commands(controls)
    vols, bound, _has = bounding(mesh)
    shared: dict[tuple[int, int], list[int]] = {}
    for t, vs in sorted(bound.items()):
        for i, a in enumerate(vs):
            for b in vs[i + 1:]:
                shared.setdefault((a, b), []).append(t)
    X = np.asarray(mesh.xyz, float)
    ids = np.asarray(mesh.node_ids, np.int64)
    row = np.full(int(ids.max()) + 1, -1, np.int64)
    row[ids] = np.arange(len(ids))
    el = np.asarray(mesh.elements, np.int64)
    vol = np.asarray(mesh.element_volume, np.int64)
    diag: dict[int, float] = {}
    for v in vols:
        c = el[vol == v]
        P = X[row[c[c > 0]]]
        diag[v] = float(np.linalg.norm(P.max(axis=0) - P.min(axis=0))) * mm if len(P) else 0.0

    def limit_of(p: int, q: int) -> float:
        _how, c = kind_of(cmds, p, q, False)
        if c is not None and c.get("gap_mm") is not None:
            try:
                return max(float(c["gap_mm"]), 0.0) / mm
            except (TypeError, ValueError):
                pass
        return gap_limit_mm(diag[p], diag[q]) / mm

    notes: list[str] = []
    try:
        near, said = near_pairs(mesh, vols, bound, limit_of)
        notes += said
    except Exception as exc:  # noqa: BLE001 - touching pairs stand; gaps unmeasured is said
        near = {}
        notes.append(f"the gaps between parts were not measured ({type(exc).__name__}: {str(exc)[:160]}); only "
                     "parts that touch are joined")
    pairs = []
    for key in sorted(set(shared) | set(near)):
        p, q = key
        how, c = kind_of(cmds, p, q, key in shared)
        nr = near.get(key) or {}
        by = (str(c.get("id")) if c.get("id") else "set_joints") if c else None
        pairs.append(Pair(p=p, q=q, shared=shared.get(key, []), near=nr.get("faces") or {}, gap=nr.get("gap"),
                          limit=limit_of(p, q), how=how, by=by, gap_given=bool(c and c.get("gap_mm") is not None)))
    return Plan(vols=vols, bound=bound, pairs=pairs, mm=mm, cmds=cmds, notes=notes)


def _faces_words(tags: list[int]) -> str:
    return ", ".join(f"F{t}" for t in tags[:6]) + (f" and {len(tags) - 6} more" if len(tags) > 6 else "")


def _mm(v: float) -> str:
    return f"{v:.2g} mm" if v < 1 else f"{v:.3g} mm"


def _reach(pr: Pair) -> float:
    """A gap joint's reach (mesh units): the widest gap measured on it and cad/fea_assembly's margin more."""
    from meshpipeline.cad.fea_assembly import GAP_REACH_MARGIN

    return float(pr.gap[1]) * (1.0 + GAP_REACH_MARGIN) if pr.gap else 0.0


def pair_words(pr: Pair, mm: float) -> str:
    """One pair in plain words: where the parts meet and how they are joined there."""
    who = f"P{pr.p} and P{pr.q}"
    by = f" ({pr.by})" if pr.by else " (the default)"
    parts = []
    if pr.shared:
        parts.append(f"touch on {_faces_words(pr.shared)}")
    if pr.gap_joined and pr.gap:
        lo, hi = pr.gap
        parts.append(f"face each other {_mm(lo * mm)}" + (f" to {_mm(hi * mm)}" if hi - lo > 1e-6 * max(hi, 1e-12)
                                                            else "")
                     + f" apart (P{pr.p} {_faces_words(pr.near[pr.p])}, P{pr.q} {_faces_words(pr.near[pr.q])}; "
                     f"within the {_mm(pr.limit * mm)} gap)")
    where = " and ".join(parts)
    if pr.how == OFF:
        return (f"{who} {where} and are not joined{by} - set_joints joins them: bonded or tie ties the gap, "
                "contact lets them touch")
    if pr.shared and pr.how == "bonded":
        return f"{who} {where}: {JOINED_WORDS['bonded']}" + ("; tied across the gap" if pr.gap_joined else "") + by
    how = pr.how if pr.shared else ("contact" if pr.how == "contact" else "tie")
    s = f"{who} {where}: {JOINED_WORDS[how]}"
    if pr.gap_joined and pr.gap:
        s += f", reaching {_mm(_reach(pr) * mm)} across the gap"
    return s + by


def needs_split(pl: Plan) -> bool:
    return any(pr.shared and pr.how in ("contact", "tie") for pr in pl.pairs)


# ----------------------------------------------------------------------------------------- one mesh, parted
def split(mesh, pl: Plan) -> tuple[Any, dict[tuple[int, int], int]]:
    """The mesh with the parts that are not bonded given their own nodes where they share some (contact and tie
    pairs): a node several parts share is kept by the first part's bonded group and copied - same place, a new
    number - for each other group. Returns (that mesh, each (face, part) -> the face tag of that part's side): a
    shared face whose sides parted gets a new tag for the second side."""
    vols, bound = pl.vols, pl.bound
    el = np.asarray(mesh.elements, np.int64)
    vol = np.asarray(mesh.element_volume, np.int64)
    ids = np.asarray(mesh.node_ids, np.int64)
    big = int(ids.max()) + 1
    same = {(t, v): int(t) for t, vs in bound.items() for v in vs}
    if len(vols) < 2:
        return mesh, same
    _v, _b, has = bounding(mesh)
    M = np.stack([has[v] for v in vols], axis=1)
    multi = np.flatnonzero(M.sum(axis=1) > 1)
    if not len(multi):
        return mesh, same
    combos, inv = np.unique(M[multi], axis=0, return_inverse=True)
    inv = np.asarray(inv).reshape(-1)
    maps: dict[int, np.ndarray] = {}
    copies: list[np.ndarray] = []
    nxt = big
    for ci, combo in enumerate(combos):
        parts = [vols[i] for i in np.flatnonzero(combo)]
        root = {v: v for v in parts}

        def find(v: int, root=root) -> int:
            while root[v] != v:
                v = root[v]
            return v
        for i, a in enumerate(parts):
            for b in parts[i + 1:]:
                if kind_of(pl.cmds, a, b, True)[0] == "bonded":
                    ra, rb = find(a), find(b)
                    root[max(ra, rb)] = min(ra, rb)
        groups: dict[int, list[int]] = {}
        for v in parts:
            groups.setdefault(find(v), []).append(v)
        comps = sorted(groups.values(), key=min)
        if len(comps) < 2:
            continue
        nodes = multi[inv == ci]
        for comp in comps[1:]:
            new = np.arange(nxt, nxt + len(nodes), dtype=np.int64)
            nxt += len(nodes)
            copies.append(nodes)
            for v in comp:
                if v not in maps:
                    maps[v] = np.arange(big, dtype=np.int64)
                maps[v][nodes] = new
    if not maps:
        return mesh, same
    el2 = el.copy()
    for v, m in maps.items():
        sel = vol == v
        el2[sel] = m[el[sel]]
    row = np.full(big, -1, np.int64)
    row[ids] = np.arange(len(ids))
    src = np.concatenate(copies)
    X = np.asarray(mesh.xyz, float)
    faces2: dict[int, np.ndarray] = {}
    side: dict[tuple[int, int], int] = {}
    tag_next = max([int(t) for t in (mesh.faces or {})] or [0]) + 1
    for t, rows in sorted((mesh.faces or {}).items()):
        r = np.asarray(rows, np.int64)
        vs = bound.get(int(t)) or []
        if not vs:
            faces2[int(t)] = r
            continue
        seen: list[tuple[np.ndarray, int]] = []
        for v in vs:
            rv = maps[v][r] if v in maps and len(r) else r
            hit = next((tg for arr, tg in seen if arr.shape == rv.shape and np.array_equal(arr, rv)), None)
            if hit is None:
                hit = int(t) if not seen else tag_next
                if seen:
                    tag_next += 1
                faces2[hit] = rv
                seen.append((rv, hit))
            side[(int(t), v)] = hit
    parted = dataclasses.replace(mesh, node_ids=np.concatenate([ids, np.arange(big, nxt, dtype=np.int64)]),
                                 xyz=np.concatenate([X, X[row[src]]]), elements=el2, faces=faces2)
    return parted, side


def face_name(part: int, tag: int) -> str:
    return f"Part_{int(part)}_Face_{int(tag)}"


def sidecar(pl: Plan, side: dict[tuple[int, int], int]) -> tuple[dict, dict[int, int], dict[int, int]]:
    """The staged-assembly record fea_assembly_deck.prepare reads (cad/fea_assembly.stage's shape), made from the
    mesh: (sidecar, surface_tag, volume_tag)."""
    by_tag: dict[int, list[str]] = {}
    for (t, v), tg in sorted(side.items()):
        by_tag.setdefault(tg, []).append(face_name(v, t))
    surfaces: list[dict] = []
    surface_tag: dict[int, int] = {}
    index: dict[int, int] = {}
    for tg in sorted(by_tag):
        index[tg] = len(surfaces)
        surface_tag[len(surfaces)] = tg
        surfaces.append({"names": by_tag[tg]})
    volumes = [{"parts": [v]} for v in pl.vols]
    volume_tag = dict(enumerate(pl.vols))
    parts = [{"id": f"Part_{n}", "name": f"P{n}"} for n in range(1, max(pl.vols) + 1)]
    pairs: list[dict] = []

    def add(kind: str, p: int, q: int, **kw) -> None:
        pairs.append({"id": f"Interface_{len(pairs) + 1}", "key": f"Part_{min(p, q)}|Part_{max(p, q)}",
                      "parts": [p, q], "kind": kind, **kw})

    for pr in pl.pairs:
        if pr.how == OFF:
            continue
        p, q = pr.p, pr.q
        near = {str(p): [face_name(p, t) for t in pr.near.get(p, [])],
                str(q): [face_name(q, t) for t in pr.near.get(q, [])]}
        reach = _reach(pr) if pr.gap_joined else 0.0
        if pr.shared and pr.how == "bonded":
            add("bonded", p, q, surfaces=sorted({index[side[(t, p)]] for t in pr.shared if (t, p) in side}))
            if pr.gap_joined:
                add("tie", p, q, faces=near, reach=reach)
        elif pr.shared:
            faces = {str(p): [face_name(p, t) for t in pr.shared] + near[str(p)],
                     str(q): [face_name(q, t) for t in pr.shared] + near[str(q)]}
            add(pr.how, p, q, faces=faces, **({"reach": reach} if reach else {}))
        elif pr.gap_joined:
            add("contact" if pr.how == "contact" else "tie", p, q, faces=near, reach=reach)
    mode = ("contact" if any(pr.how == "contact" for pr in pl.pairs)
            else "tie" if any(pr.how == "tie" or (pr.gap_joined and pr.how != OFF) for pr in pl.pairs) else "bonded")
    return ({"parts": parts, "volumes": volumes, "surfaces": surfaces, "pairs": pairs, "skins": [], "mode": mode,
             "notes": list(pl.notes)}, surface_tag, volume_tag)


def prepared(mesh, pl: Plan):
    """fea_assembly_deck.prepare on the mesh as the plan joins it: (prep, sidecar)."""
    from meshpipeline.engines import fea_assembly_deck as AD

    if needs_split(pl):
        parted, side = split(mesh, pl)
    else:
        parted, side = mesh, {(t, v): int(t) for t, vs in pl.bound.items() for v in vs}
    sc, surface_tag, volume_tag = sidecar(pl, side)
    return AD.prepare(parted, sc, surface_tag=surface_tag, volume_tag=volume_tag), sc


def open_check(prep) -> dict:
    """fea_assembly_deck.open_joints, never fatal: a check that cannot run is said as unmeasured (checked None)."""
    from meshpipeline.engines import fea_assembly_deck as AD

    try:
        return AD.open_joints(prep)
    except Exception as exc:  # noqa: BLE001 - unmeasured is said, never taken as closed
        return {"checked": None, "closed": None, "open": [], "error": f"{type(exc).__name__}: {exc}"[:300]}


def _in_metres(row: dict, mm: float) -> dict:
    """An open-joint row with its lengths in metres (cad/fea_pairs.open_words reads metres)."""
    k = mm / 1000.0
    out = dict(row)
    for key in ("reach_m", "needed_m"):
        if out.get(key) is not None:
            out[key] = float(out[key]) * k
    out["faces"] = [{**f, "nearest_m": float(f.get("nearest_m") or 0.0) * k} for f in row.get("faces") or []]
    return out


def _face_words(name: Any) -> str:
    """Part_3_Face_12 -> F12 on P3."""
    s = str(name)
    try:
        return f"F{s.rsplit('_Face_', 1)[1]} on P{s.split('_')[1]}"
    except IndexError:
        return s


def open_words(row: dict, mm: float) -> str:
    """One open tie in the engineer's words: which faces have no node within the reach, and the way on."""
    parts = [f"P{str(p).rsplit('_', 1)[-1]}" for p in row.get("parts") or ["?", "?"]]
    reach = float(row.get("reach_m") or 0.0) * mm
    need = float(row.get("needed_m") or 0.0) * mm
    faces = [f"{_face_words(f.get('face'))} (nearest {_mm(float(f.get('nearest_m') or 0.0) * mm)})"
             for f in row.get("faces") or [] if isinstance(f, dict)]
    if faces:
        what = ", ".join(faces[:4]) + (" have" if len(faces) > 1 else " has") + f" no mesh node within the " \
                                                                                f"{_mm(reach)} reach"
    else:
        what = f"no node of it lies over the other part within the {_mm(reach)} reach"
    return (f"{row.get('name')} ({parts[0]} and {parts[1]}): OPEN - {what}, so the solver joins nothing there; "
            f"a set_joints gap_mm of at least {_mm(need * 1.05 + 1e-6)} for this pair ties it, or contact lets "
            "them touch")


def joint_rows(prep, mm: float) -> list[dict]:
    """Every joint as written, in the engineer's words (mm)."""
    from meshpipeline.engines.fea_assembly_deck import tie_tolerance, tied_nodes

    out = []
    for j in prep.joints:
        r: dict[str, Any] = {"name": j.name, "kind": j.kind, "parts": [f"P{j.parts[0]}", f"P{j.parts[1]}"],
                             "slave": j.sides[0].name, "master": j.sides[1].name}
        if j.kind == "tie":
            tol = tie_tolerance(j)
            r.update(tied_nodes=int(len(tied_nodes(j))), slave_nodes=int(len(j.sides[0].nodes)),
                     **({"reach_mm": round(float(tol) * mm, 6)} if tol else {}))
        elif j.kind == "contact" and j.reach:
            r["reach_mm"] = round(float(j.reach) * mm, 6)
        out.append(r)
    return out


def pair_rows(pl: Plan) -> list[dict]:
    rows = []
    for pr in pl.pairs:
        r: dict[str, Any] = {"parts": [f"P{pr.p}", f"P{pr.q}"], "joined": pr.how, "by": pr.by or "default",
                             "words": pair_words(pr, pl.mm)}
        if pr.shared:
            r["touch_faces"] = [f"F{t}" for t in pr.shared]
        if pr.gap:
            r.update(gap_mm=[round(pr.gap[0] * pl.mm, 6), round(pr.gap[1] * pl.mm, 6)],
                     gap_faces={f"P{k}": [f"F{t}" for t in v] for k, v in pr.near.items()})
        rows.append(r)
    return rows


def facts(mesh, controls: list[dict] | None, *, mm_per_unit: float) -> dict:
    """What the engineer reads of an assembly's joints on a built mesh: the parts, every pair that meets and how it
    is joined, every joint as the files will write it, and the open-joint check (an open bonded pair is named)."""
    pl = plan(mesh, controls, mm_per_unit=mm_per_unit)
    rows = pair_rows(pl)
    out: dict[str, Any] = {"parts": len(pl.vols), "pairs": rows[:FACT_ROWS],
                           **({"pairs_total": len(rows)} if len(rows) > FACT_ROWS else {})}
    if not pl.pairs:
        out["words"] = (f"{len(pl.vols)} parts and none of them touch or face another across a small gap: each "
                        "part is on its own in the solver files (Part_k element sets)")
    else:
        out["words"] = "; ".join(pair_words(pr, pl.mm) for pr in pl.pairs[:12]) + (
            f"; and {len(pl.pairs) - 12} more pairs" if len(pl.pairs) > 12 else "")
    if pl.notes:
        out["notes"] = list(pl.notes)
    apart = any(pr.how != OFF and (pr.gap_joined or (pr.shared and pr.how != "bonded")) for pr in pl.pairs)
    if not apart:
        out["open_check"] = {"checked": 0, "closed": 0,
                             "words": "every joined pair shares its nodes (bonded, one mesh): none can be open"}
        return out
    prep, _sc = prepared(mesh, pl)
    checked = open_check(prep)
    joints = joint_rows(prep, pl.mm)
    out["joints"] = joints[:FACT_ROWS]
    if len(joints) > FACT_ROWS:
        out["joints_total"] = len(joints)
    out["open_check"] = {k: v for k, v in checked.items() if k != "open"}
    out["open"] = [open_words(o, pl.mm) for o in checked.get("open") or []]
    if checked.get("checked") is None:
        out["open_check"]["words"] = "the open-joint check could not run: whether every tie holds is not known"
    return out


# ----------------------------------------------------------------------------------------------------- the files
def assembly_groups(prep, groups: dict | None) -> dict:
    """The engineer's named groups (fea_engineer.named_groups: {"faces": [Face_k...]} or {"volumes": [tag...]}) in
    the assembly's names: a face is every part's side of it (Part_k_Face_j), a part its Part_k."""
    by_face: dict[str, list[str]] = {}
    for f in prep.faces:
        by_face.setdefault("Face_" + f.name.rsplit("_Face_", 1)[-1], []).append(f.name)
    parts = {int(p["n"]) for p in prep.parts}
    out: dict[str, dict] = {}
    for name, g in (groups or {}).items():
        if g.get("faces"):
            got = [n for f in g["faces"] for n in by_face.get(str(f), [])]
            if got:
                out[name] = {"faces": got}
        elif g.get("volumes"):
            got_p = [int(v) for v in g["volumes"] if int(v) in parts]
            if got_p:
                out[name] = {"parts": got_p}
    return out


def summary(pl: Plan, prep, checked: dict, sc: dict) -> dict:
    """What quality.json says of the assembly (fea.assembly, the shape fea_results and verdict_limits read): the
    parts with their element counts, every pair and joint as written, and the open-joint check."""
    from meshpipeline.cad import fea_pairs as FP

    pairs = []
    for pr in pl.pairs:
        typ = FP.CONTACT if pr.how == "contact" else FP.OFF if pr.how == OFF else FP.BONDED
        pairs.append({"key": f"Part_{pr.p}|Part_{pr.q}", "parts": [f"Part_{pr.p}", f"Part_{pr.q}"],
                      "kind": FP.TOUCHING if pr.shared else FP.GAP, "type": typ, "how": pr.how,
                      "source": "engineer" if pr.by else "rule", "why": pair_words(pr, pl.mm),
                      **({"gap_mm": [round(pr.gap[0] * pl.mm, 6), round(pr.gap[1] * pl.mm, 6)]} if pr.gap else {})})
    return {"connection": sc.get("mode"), "mode": sc.get("mode"), "made_by": "engineer",
            "parts": [{"id": p["id"], "name": p["name"], "elements": p["last"] - p["first"] + 1} for p in prep.parts],
            "joints": [{"name": j.name, "kind": j.kind, "parts": [f"Part_{j.parts[0]}", f"Part_{j.parts[1]}"],
                        "slave": j.sides[0].name, "master": j.sides[1].name, "overlap": j.overlap,
                        **({"pair": j.pair} if j.pair else {}),
                        **({"reach_m": j.reach * pl.mm / 1000.0} if j.reach else {})}
                       for j in prep.joints],
            "pairs": pairs, "joint_counts": FP.counts(pairs),
            "bonded_check": {k: v for k, v in checked.items() if k != "open"},
            "open_bonded": [_in_metres(o, pl.mm) for o in checked.get("open") or []],
            "faces": len(prep.faces), "notes": list(pl.notes)}


def write(ws: Path | str, mesh, controls: list[dict] | None, *, groups: dict | None = None, units: str = "m",
          source: str = "", mm_per_unit: float = 1000.0) -> dict:
    """mesh.inp, mesh.bdf and mesh.cdb of an assembly into `ws` (fea_assembly_deck: every part its own set and
    property, every face Part_k_Face_j, the joints as the plan says, the engineer's groups). Returns {"deck",
    "exports", "assembly"}. Raises when the mesh cannot be written as an assembly (the caller keeps its own files)."""
    from meshpipeline.engines import fea_assembly_deck as AD

    pl = plan(mesh, controls, mm_per_unit=mm_per_unit)
    prep, sc = prepared(mesh, pl)
    written = AD.write_all(ws, prep, units=units, source=source,
                           connection="contact" if sc.get("mode") == "contact" else "bonded",
                           groups=assembly_groups(prep, groups) or None)
    checked = open_check(prep)
    return {"deck": written["deck"], "exports": {"nastran": written["nastran"], "ansys": written["ansys"]},
            "assembly": summary(pl, prep, checked, sc)}


__all__ = ["KINDS", "OFF", "Pair", "Plan", "assembly_groups", "commands", "facts", "kind_of", "near_pairs",
           "open_check", "pair_words", "plan", "prepared", "sidecar", "split", "summary", "write"]
