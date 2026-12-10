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
#: a fastener hole (SHMESH-191 item 2): round, this many mm across, with room round it - takes two washer layers
FASTENER_MM = (5.0, 25.0)
FASTENER_ROOM = 0.6
HOLE_ROOM = 1.0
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


def _room(X: np.ndarray, nodes: list[int], R: np.ndarray) -> float:
    if not nodes:
        return math.inf
    return float(np.min(np.linalg.norm(X[nodes][:, None, :] - R[None], axis=2)))


def layers_for(d: float, room_mm: float, h: float, room_holes_mm: float = math.inf, round_: bool = True) -> int:
    """SHMESH-191 item 2, by rule until the AI's plan says: two even washer layers on a likely fastener hole (round,
    FASTENER_MM across, room to the nearest edge or feature line at least FASTENER_ROOM x its diameter and to the
    nearest other hole at least HOLE_ROOM x - two washers of two layers face to face warp the rows between - each layer
    at least half a cell wide), else one."""
    if not (round_ and FASTENER_MM[0] <= d <= FASTENER_MM[1]):
        return 1
    if room_mm < FASTENER_ROOM * d or room_holes_mm < HOLE_ROOM * d:
        return 1
    # (the washer about a quarter of the hole across, kept to WASHER_CELLS of a cell: two layers need it a cell wide)
    width = min(max(0.25 * d, WASHER_CELLS[0] * h), WASHER_CELLS[1] * h)
    return 2 if width / 2 >= 0.5 * h - 1e-9 else 1


def washer_layers(rim_xyz: np.ndarray, room_mm: float, h: float, room_holes_mm: float = math.inf) -> int:
    """layers_for on a hole's rim nodes (round: its radius within a tenth of itself all round)."""
    c = rim_xyz.mean(axis=0)
    r = np.linalg.norm(rim_xyz - c, axis=1)
    return layers_for(2.0 * float(r.mean()), room_mm, h, room_holes_mm,
                      round_=float(r.max() - r.min()) <= 0.1 * float(r.mean()))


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


def _lay(X, Q, T, reg: frozenset[int], rim: list[int], surface, mm: float, layers: int, low_mm: float | None = None):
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
    res = RT.apply_tool(sub, cad, "set_hole_rings", {"hole": [loc[rim[0]]], "washer_layers": int(layers),
                                                      "panel_only": True})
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
                      mm: float = 1.0, log=None, layers_rule=washer_layers, low_mm: float | None = None):
    """Every face with holes: the face laid as one panel by the tool when it can be, else each hole's own area.
    Returns (xyz, Q, T, face_of, info); a per-node array of the input is carried on with `carry`."""
    X = np.asarray(xyz, dtype=float)
    Q = np.asarray(Q, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(T, dtype=np.int64).reshape(-1, 3)
    F = np.asarray(face_of, dtype=np.int64)
    info: dict = {"faces": 0, "holes": 0, "laid": 0, "layers": {}, "per_hole": [], "kept": [], "n_in": len(X),
                  "remap": np.arange(len(X))}
    conn = _elements(Q, T)
    todo = holes_of(conn, F)
    if not todo:
        return X, Q, T, F, info
    surface = None
    wishes = SL.hole_wishes("washer_layers")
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
                    face_edge = {v for lp in RT._loops(conn, frozenset(face_set)) for v in lp}
                    whole = ShellMesh(xyz=X, quads=Q, trias=T, wall=np.zeros(len(conn)), mid=["Mid"] * len(conn),
                                      part=["Part_1"] * len(conn))
                    sub, h = _sub_areas(whole, conn, ne, face_set, rim, [lp for lp in rims_now if lp is not None])
                    areas += [a for a in sub if a not in areas]
                    laid = None
                    for reg in areas:
                        in_reg = [i for i in left if all(e in reg for v in rims_now[i] for e in ne[v] if e in face_set)]
                        # (each hole's layers: the plan's wish, else the rule - room to the face's edges and feature
                        # lines apart from room to its other holes; the tool lays one count per area: a wish of two
                        # wins, else two only where every hole's rule says two)
                        want: dict[int, tuple[int, str, str | None]] = {}
                        for i in in_reg:
                            R_i = X[rims_now[i]]
                            c_i = R_i.mean(axis=0)
                            r_i = float(np.linalg.norm(R_i - c_i, axis=1).mean())
                            wish = [(hid, v) for hid, at, v in wishes if float(np.linalg.norm(at - c_i)) < 0.5 * r_i]
                            if wish:
                                want[i] = (2 if int(wish[0][1]) >= 2 else 1, "plan", wish[0][0])
                                continue
                            others = {v for j, lp in enumerate(rims_now) if lp is not None and j != i for v in lp}
                            edge_v = sorted(face_edge - set(rims_now[i]) - others)
                            hole_v = sorted(others & face_edge)
                            room = _room(X, edge_v, R_i)
                            room_h = _room(X, hole_v, R_i)
                            want[i] = (layers_rule(R_i, room, h, room_h), "rule", None)
                        lay = (2 if any(w[0] == 2 and w[1] == "plan" for w in want.values())
                               else min((w[0] for w in want.values()), default=1))
                        got = _lay(X, Q, T, reg, rim, surface, mm, lay, low_mm)
                        if isinstance(got, str):
                            # (the other count where this one cannot be laid - a washer either way, said)
                            got2 = _lay(X, Q, T, reg, rim, surface, mm, 3 - lay, low_mm)
                            if isinstance(got2, str):
                                why = got
                                continue
                            got, lay = got2, 3 - lay
                        if lay == 2 and "one washer layer, not the two asked" in got[3]:
                            lay = 1
                        laid = (reg, got, in_reg, lay, want)
                        break
                    if laid is None:
                        done.add(i0)
                        info["kept"].append({"face": int(k), "hole_at": [round(float(x), 2) for x in rim_pts[i0].mean(axis=0)],
                                             "why": why or "no four-sided area round it"})
                        continue
                    reg, (P_new, nq_, nt_, note), in_reg, lay, want = laid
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
                        info["layers"][str(lay)] = info["layers"].get(str(lay), 0) + 1
                        w_i, by, hid = want.get(i, (lay, "rule", None))
                        row = {"at": [round(float(x), 2) for x in rim_pts[i].mean(axis=0)], "layers": lay, "by": by,
                               **({"wanted": w_i} if w_i != lay else {})}
                        if w_i != lay:
                            row["why"] = ("two did not fit here" if w_i == 2 else
                                          "one could not be laid here (or a hole beside it in the same area takes two)")
                        info["per_hole"].append(row)
                        if hid is not None:
                            SL.note("holes", hid, "washer_layers", "met" if w_i == lay else "changed",
                                    row.get("why", ""), value=lay)
                    if log is not None:
                        log.append(f"SHMESH-191 face {k}: {len(in_reg)} hole(s) laid with the concentric washer "
                                   f"({lay} layer(s)), {len(P_new)} new nodes of {n_old}: {note[:200]}")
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
