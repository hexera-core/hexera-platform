# Responsibility: the first mesh's hole washers (SHMESH-191). Each face of the first mesh with holes in it is handed,
# as a four-sided panel, to the fix-after tool's concentric washer (shell_region_tools' set_hole_rings: the panel laid
# again as one straight grid, each hole in ONE concentric ring whose lines run straight on to the panel's edges), so
# the first mesh and the AI fix loop lay the same washer. A face too big for the tool's panel is handed a hole at a
# time: the hole's own cells and a few cells of the face round them. A face (or hole) the tool cannot lay keeps the
# first mesh's own cells there, and the run says why - one bad spot never ends a run.
from __future__ import annotations

import math
import os

import numpy as np

from meshpipeline.engines.gmsh import shell_layout as SL
from meshpipeline.engines.gmsh import shell_region_tools as RT
from meshpipeline.engines.shell_mesh import ShellMesh

#: the step on (False: the first mesh's own box cells round each hole, as before SHMESH-191)
FIRST_WASHER = os.environ.get("HEXERA_SHELL_FIRST_WASHER", "1") != "0"
#: a hole laid on its own (its face over the tool's panel limit): its area grown, a cell at a time, until every edge
#: of it is at least the hole's radius + this many cells from the hole's centre, then tried at that size and a few
#: cells more (the tool takes the first that it can lay as one grid)
SUB_ROOM_CELLS = 3.0
SUB_TRIES = 2
#: "bolt holes" in the user's words: the round holes up to this many mm across
BOLT_HOLE_MM = 25.0
#: the washer's width, in cells of the panel (the founder's 0.6 - 1.2)
WASHER_CELLS = (0.6, 1.2)


class _PanelCad:
    """The tool's view of the mid-surface: an element's "face" is the panel it belongs to (1) or not (0), so the
    tool's own face flood stops at the panel's edge; points are put back on the real mid-surface."""

    def __init__(self, mesh: ShellMesh, inside: np.ndarray, surface, mm: float):
        from scipy.spatial import cKDTree
        conn = RT._conn(mesh)
        self._tree = cKDTree(np.asarray([mesh.xyz[c].mean(axis=0) for c in conn]))
        self._label = np.asarray(inside, dtype=np.int64)
        self._surface = surface
        self._mm = float(mm)

    def faces_at(self, P: np.ndarray) -> np.ndarray:
        return self._label[self._tree.query(np.atleast_2d(np.asarray(P, dtype=float)))[1]]

    def project(self, P: np.ndarray) -> np.ndarray:
        P = np.atleast_2d(np.asarray(P, dtype=float))
        if self._surface is None:
            return P
        return np.asarray(self._surface.project(P / self._mm), dtype=float) * self._mm


def _elements(Q: np.ndarray, T: np.ndarray) -> list[list[int]]:
    return [list(map(int, q)) for q in np.asarray(Q).reshape(-1, 4)] + [list(map(int, t))
                                                                       for t in np.asarray(T).reshape(-1, 3)]


def holes_of(conn: list[list[int]], face_of: np.ndarray, only: int | None = None) -> dict[int, list[list[int]]]:
    """Each face's holes: closed free-edge loops with every element along them on that face, the face's own outer
    loop (its longest boundary loop) left out."""
    ee = RT._edge_elems(conn)
    out: dict[int, list[list[int]]] = {}
    for k in ([only] if only is not None else sorted({int(f) for f in face_of})):
        reg = frozenset(np.flatnonzero(face_of == k).tolist())
        loops = RT._loops(conn, reg)
        if len(loops) < 2:
            continue
        free = [lp for lp in loops
                if all(len(ee[(min(a, b), max(a, b))]) == 1 for a, b in zip(lp, lp[1:] + lp[:1], strict=True))]
        longest = max(loops, key=len)
        got = [lp for lp in free if lp is not longest]
        if got:
            out[k] = got
    return out


def _int_or(v, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def layers_for(h: float, width_mm: float | None = None) -> int:
    """SHMESH-191 (the founder's word, 2026-12-10): ONE ring round each hole unless the user says otherwise; two even
    layers only where one ring cannot give near-square cells - a washer asked wider than WASHER_CELLS[1] cells (each
    layer then at least half a cell), else one."""
    if width_mm is None or not h or width_mm <= WASHER_CELLS[1] * h + 1e-9:
        return 1
    return 2 if width_mm / 2 >= 0.5 * h - 1e-9 else 1


def _grow(conn, ne, reg: set[int], within: set[int]) -> set[int]:
    nodes = {v for e in reg for v in conn[e]}
    return reg | {e for v in nodes for e in ne[v] if e in within}


def _four_sided(mesh: ShellMesh, conn, reg: frozenset[int]) -> list[int] | None:
    """The area's outer loop if it has four corners laid flat (the tool's own corner test), else None."""
    loops = RT._loops(conn, reg)
    if not loops:
        return None
    outer = max(loops, key=len)
    uv, _tris = RT._flatten(mesh, reg)
    O = np.asarray([uv[v] for v in outer])
    if RT._flat_area(O) < 0:
        O = O[::-1]
    return outer if RT._panel_corners(O) is not None else None


def _sub_areas(mesh: ShellMesh, conn, ne, face_set: set[int], rim: list[int], rims_all: list[list[int]]):
    """The hole's own areas to try, smallest first: grown from its rim's elements a cell at a time (any other hole
    reached taken in whole); kept once four-sided (in the first mesh's sectioned grid: the hole's box cell, then the
    box and a cell of strip round it, ...) with every edge SUB_ROOM_CELLS cells or more past the rim; SUB_TRIES of
    them."""
    X = mesh.xyz
    c = X[rim].mean(axis=0)
    r = float(np.linalg.norm(X[rim] - c, axis=1).mean())
    reg = {e for v in rim for e in ne[v] if e in face_set}
    h = float(np.median([np.linalg.norm(X[conn[e][k]] - X[conn[e][k - 1]]) for e in reg for k in range(len(conn[e]))]))
    rim_of = {v: i for i, lp in enumerate(rims_all) for v in lp}
    out = []
    for _ in range(int(math.ceil(r / max(h, 1e-9))) + 12 + SUB_TRIES):
        new = _grow(conn, ne, reg, face_set)
        hit = {rim_of[v] for e in new - reg for v in conn[e] if v in rim_of}
        for i in hit:
            new |= {e for v in rims_all[i] for e in ne[v] if e in face_set}
        if new == reg or len(new) >= RT.PANEL_MAX:
            break
        reg = new
        loops = RT._loops(conn, frozenset(reg))
        edge = max(loops, key=len) if loops else []
        if not edge or float(np.min(np.linalg.norm(X[edge] - c, axis=1))) < r + SUB_ROOM_CELLS * h:
            continue
        if _four_sided(mesh, conn, frozenset(reg)) is not None:
            out.append(frozenset(reg))
            if len(out) >= SUB_TRIES:
                break
    return out, h


def _lay(X, Q, T, reg: frozenset[int], rim: list[int], surface, mm: float, layers: int | dict,
         low_mm: float | None = None, width_mm: float | None = None):
    """The tool's washer on the area `reg` (its elements, all on one face) round the hole `rim`, on the area and one
    ring of elements round it. Returns (new node rows, new quads, new trias as global / new indices) or the why."""
    conn = _elements(Q, T)
    nq = len(Q)
    ne = RT._node_elems(conn)
    ring = {e for v in {v for e in reg for v in conn[e]} for e in ne[v]} - set(reg)
    keep = sorted(set(reg) | ring)
    gnodes = sorted({v for e in keep for v in conn[e]})
    loc = {v: i for i, v in enumerate(gnodes)}
    sq = [[loc[v] for v in conn[e]] for e in keep if e < nq]
    st = [[loc[v] for v in conn[e]] for e in keep if e >= nq]
    order = [e for e in keep if e < nq] + [e for e in keep if e >= nq]
    k = len(order)
    sub = ShellMesh(xyz=X[gnodes].copy(), quads=np.asarray(sq, dtype=np.int64).reshape(-1, 4),
                    trias=np.asarray(st, dtype=np.int64).reshape(-1, 3), wall=np.zeros(k), mid=["Mid"] * k,
                    part=["Part_1"] * k)
    inside = np.asarray([1 if e in reg else 0 for e in order], dtype=np.int64)
    cad = _PanelCad(sub, inside, surface, mm)
    if isinstance(layers, dict):
        # (a hole's count by a rim node of it, renumbered into the area's own mesh)
        layers = {**{loc[int(v)]: int(n) for v, n in layers.items() if v != "default" and int(v) in loc},
                  "default": int(layers.get("default", 1))}
    else:
        layers = int(layers)
    args = {"hole": [loc[rim[0]]], "washer_layers": layers, "panel_only": True}
    if width_mm:
        # (the washer as wide as the user said: each layer's share of it)
        most = max([v for k, v in layers.items() if k != "default"] or [1]) if isinstance(layers, dict) else layers
        args["ring_width_mm"] = float(width_mm) / max(int(most), 1)
    res = RT.apply_tool(sub, cad, "set_hole_rings", args)
    if not res.ok:
        return res.note or "the tool refused"
    if not res.frozen_ok:
        return "the tool moved a node of the area's edge"
    if not res.note.startswith("the whole panel"):
        return "the area could not be laid as one grid (" + res.note[:160] + ")"
    # (the area's edge and the ring round it come back where they were: matched on their exact positions)
    at = {tuple(X[v].tolist()): v for v in gnodes}
    Y = np.asarray(res.mesh.xyz, dtype=float)
    gid = np.full(len(Y), -1, dtype=np.int64)
    new_rows = []
    for j, p in enumerate(Y):
        v = at.get(tuple(p.tolist()))
        if v is None:
            gid[j] = len(X) + len(new_rows)
            new_rows.append(p)
        else:
            gid[j] = v
    ring_keys = {frozenset(conn[e]) for e in ring}
    got_q = [gid[np.asarray(q)].tolist() for q in np.asarray(res.mesh.quads).reshape(-1, 4)]
    got_t = [gid[np.asarray(t)].tolist() for t in np.asarray(res.mesh.trias).reshape(-1, 3)]
    got_q = [q for q in got_q if frozenset(q) not in ring_keys]
    got_t = [t for t in got_t if frozenset(t) not in ring_keys]
    if len(got_q) + len(got_t) + len(ring) != len(res.mesh.quads) + len(res.mesh.trias):
        return "the ring round the area did not come back whole"
    if low_mm:
        # (the user's shortest edge, said hard, wins: no new edge under it where the area had none)
        Y_all = np.vstack([X, np.asarray(new_rows, dtype=float).reshape(-1, 3)])

        def shortest(els) -> float:
            return min((float(np.linalg.norm(Y_all[c[i]] - Y_all[c[i - 1]])) for c in els for i in range(len(c))),
                       default=math.inf)

        new_min, old_min = shortest(got_q + got_t), shortest([conn[e] for e in reg])
        if new_min < 0.98 * low_mm and new_min < old_min:
            return f"an edge of {new_min:.2f} mm, under the shortest edge asked ({low_mm:g} mm)"
    return np.asarray(new_rows, dtype=float).reshape(-1, 3), got_q, got_t, res.note


def lay_first_washers(xyz: np.ndarray, Q: np.ndarray, T: np.ndarray, face_of: np.ndarray, *, brep=None,
                      mm: float = 1.0, log=None, low_mm: float | None = None, said: dict | None = None, skip=None):
    """Every face with holes: the face laid as one panel by the tool when it can be, else each hole's own area.
    skip: faces left as they are (built whole, each hole already in its one ring, by shell_plate_build).
    Returns (xyz, Q, T, face_of, info); a per-node array of the input is carried on with `carry`."""
    X = np.asarray(xyz, dtype=float)
    Q = np.asarray(Q, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(T, dtype=np.int64).reshape(-1, 3)
    F = np.asarray(face_of, dtype=np.int64)
    info: dict = {"faces": 0, "holes": 0, "laid": 0, "layers": {}, "per_hole": [], "kept": [], "n_in": len(X),
                  "remap": np.arange(len(X))}
    conn = _elements(Q, T)
    todo = {k: v for k, v in holes_of(conn, F).items() if int(k) not in set(skip or ())}
    if not todo:
        return X, Q, T, F, info
    surface = None
    said = dict(said or {})
    w_said = float(said["washer_mm"]) if said.get("washer_mm") else None
    wishes = SL.hole_wishes("washer_layers")
    widths = SL.hole_wishes("ring_mm")
    ring_wishes = [(hid, at, v) for hid, at, v in SL.hole_wishes("rings") if _int_or(v) >= 2]
    import gmsh
    was = gmsh.isInitialized()
    try:
        if brep is not None:
            try:
                surface = RT.MidSurface(brep)
            except Exception as exc:  # noqa: BLE001 - the washers go on flat, unprojected, and say so
                info["surface"] = f"mid-surface not read ({type(exc).__name__}): new nodes not put back on it"
        for k, rims in sorted(todo.items()):
            info["faces"] += 1
            info["holes"] += len(rims)
            rim_pts = [X[lp].copy() for lp in rims]
            done: set[int] = set()
            why = ""
            for i, P in enumerate(rim_pts):
                # (a plan that asks rings - two or more - round a hole is met as planned: no washer over it)
                c_p = P.mean(axis=0)
                r_p = float(np.linalg.norm(P - c_p, axis=1).mean())
                asked = [(hid, v) for hid, at, v in ring_wishes if float(np.linalg.norm(at - c_p)) < 0.5 * r_p]
                if asked:
                    done.add(i)
                    info["kept"].append({"face": int(k), "hole_at": [round(float(x), 2) for x in c_p],
                                         "why": f"the plan asks {asked[0][1]} rings round {asked[0][0]}: laid as planned"})
            try:
                for _round in range(len(rims) + 1):
                    conn = _elements(Q, T)
                    ne = RT._node_elems(conn)
                    face_set = set(np.flatnonzero(F == k).tolist())
                    cur = holes_of(conn, F, only=k).get(k, [])
                    # (each hole found again by its rim's middle: earlier areas laid its rim again)
                    rims_now = []
                    for P in rim_pts:
                        c_p = P.mean(axis=0)
                        r_p = float(np.linalg.norm(P - c_p, axis=1).mean())
                        near = [lp for lp in cur if np.linalg.norm(X[lp].mean(axis=0) - c_p) < 0.25 * r_p]
                        rims_now.append(near[0] if near else None)
                    left = [i for i in range(len(rims)) if i not in done and rims_now[i] is not None]
                    if not left:
                        break
                    i0 = left[0]
                    rim = rims_now[i0]
                    areas: list[frozenset[int]] = []
                    if len(face_set) < RT.PANEL_MAX and _round == 0:
                        areas.append(frozenset(face_set))
                    whole = ShellMesh(xyz=X, quads=Q, trias=T, wall=np.zeros(len(conn)), mid=["Mid"] * len(conn),
                                      part=["Part_1"] * len(conn))
                    sub, h = _sub_areas(whole, conn, ne, face_set, rim, [lp for lp in rims_now if lp is not None])
                    areas += [a for a in sub if a not in areas]
                    laid = None
                    for reg in areas:
                        in_reg = [i for i in left if all(e in reg for v in rims_now[i] for e in ne[v] if e in face_set)]
                        # (each hole's layers: the plan's wish - the user's words - else ONE, or two where the
                        # washer asked is wider than one ring of near-square cells can be)
                        want: dict[int, tuple[int, str, str | None]] = {}
                        for i in in_reg:
                            R_i = X[rims_now[i]]
                            c_i = R_i.mean(axis=0)
                            r_i = float(np.linalg.norm(R_i - c_i, axis=1).mean())
                            wish = [(hid, v) for hid, at, v in wishes if float(np.linalg.norm(at - c_i)) < 0.5 * r_i]
                            if wish:
                                want[i] = (2 if int(wish[0][1]) >= 2 else 1, "plan", wish[0][0])
                                continue
                            wide = [(hid, v) for hid, at, v in widths if float(np.linalg.norm(at - c_i)) < 0.5 * r_i]
                            if wide:
                                want[i] = (layers_for(h, float(wide[0][1])), "plan", wide[0][0])
                                continue
                            if said.get("hole_rings") and (said.get("hole_rings_where", "all") == "all" or (
                                    float(np.ptp(np.linalg.norm(R_i - c_i, axis=1))) <= 0.1 * r_i
                                    and 2 * r_i <= BOLT_HOLE_MM)):
                                want[i] = (2 if int(said["hole_rings"]) >= 2 else 1, "notes", None)
                            elif said.get("washer_mm"):
                                want[i] = (layers_for(h, float(said["washer_mm"])), "notes", None)
                            else:
                                want[i] = (1, "rule", None)
                        # (each hole its own count: the tool takes them by a rim node of each hole)
                        per = {int(rims_now[i][0]): w[0] for i, w in want.items()}
                        got = _lay(X, Q, T, reg, rim, surface, mm, {**per, "default": 1}, low_mm, w_said)
                        got_n = {i: w[0] for i, w in want.items()}
                        if isinstance(got, str) and all(w[0] == 1 for w in want.values()):
                            # (two where one cannot be laid - a washer either way, said)
                            got2 = _lay(X, Q, T, reg, rim, surface, mm, 2, low_mm, w_said)
                            if not isinstance(got2, str):
                                got, got_n = got2, dict.fromkeys(want, 2)
                        if isinstance(got, str):
                            why = got
                            continue
                        if "one washer layer, not the two asked" in got[3]:
                            got_n = dict.fromkeys(want, 1)
                        laid = (reg, got, in_reg, got_n, want)
                        break
                    if laid is None:
                        done.add(i0)
                        info["kept"].append({"face": int(k), "hole_at": [round(float(x), 2) for x in rim_pts[i0].mean(axis=0)],
                                             "why": why or "no four-sided area round it"})
                        continue
                    reg, (P_new, nq_, nt_, note), in_reg, got_n, want = laid
                    n_old = len(X)
                    X = np.vstack([X, P_new])
                    nq = len(Q)
                    keep_q = [e for e in range(nq) if e not in reg]
                    keep_t = [e for e in range(len(T)) if nq + e not in reg]
                    Q = np.vstack([Q[keep_q], np.asarray(nq_, dtype=np.int64).reshape(-1, 4)])
                    T = np.vstack([T[keep_t], np.asarray(nt_, dtype=np.int64).reshape(-1, 3)])
                    F = np.concatenate([F[:nq][keep_q], np.full(len(nq_), k, dtype=np.int64),
                                        F[nq:][keep_t], np.full(len(nt_), k, dtype=np.int64)])
                    for i in in_reg:
                        done.add(i)
                        info["laid"] += 1
                        lay = got_n.get(i, 1)
                        info["layers"][str(lay)] = info["layers"].get(str(lay), 0) + 1
                        w_i, by, hid = want.get(i, (lay, "rule", None))
                        row = {"at": [round(float(x), 2) for x in rim_pts[i].mean(axis=0)], "layers": lay, "by": by,
                               **({"wanted": w_i} if w_i != lay else {})}
                        if w_i != lay:
                            row["why"] = ("two did not fit here" if w_i == 2 else
                                          "one could not be laid here: two were")
                        info["per_hole"].append(row)
                        if hid is not None:
                            SL.note("holes", hid, "washer_layers", "met" if w_i == lay else "changed",
                                    row.get("why", ""), value=lay)
                    if log is not None:
                        log.append(f"SHMESH-191 face {k}: {len(in_reg)} hole(s) laid with the concentric washer "
                                   f"(layers {sorted(got_n.values())}), {len(P_new)} new nodes of {n_old}: {note[:200]}")
            except Exception as exc:  # noqa: BLE001 - one face never ends the run: it keeps its cells, told
                info["kept"].append({"face": int(k), "why": f"the washer step failed here "
                                     f"({type(exc).__name__}: {str(exc)[:160]}); the face keeps its cells"})
                if os.environ.get("HEXERA_SHELL_FIRST_WASHER_DEBUG"):
                    raise
    finally:
        if not was and gmsh.isInitialized():
            gmsh.finalize()
    # (nodes no element uses any more - the areas' old inside nodes - dropped, the rest renumbered in order)
    used = np.zeros(len(X), dtype=bool)
    used[Q.ravel()] = True
    used[T.ravel()] = True
    remap = -np.ones(len(X), dtype=np.int64)
    remap[used] = np.arange(int(used.sum()))
    info["remap"] = remap
    return X[used], remap[Q], remap[T], F, info


def carry(A, fill, info: dict) -> np.ndarray:
    """A per-node array of the input mesh carried onto the washers' mesh: new nodes take `fill`."""
    A = np.asarray(A)
    remap = np.asarray(info["remap"])
    full = np.concatenate([A, np.full(len(remap) - len(A), fill, dtype=A.dtype)])
    return full[remap >= 0]
