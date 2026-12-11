# Responsibility: THE PART-WIDE COUNT PLAN (SHMESH-192) - the element count on every edge of a shell's mid-surface,
# chosen for the whole part at once BEFORE the first mesh, so the opposite sides of as many four-sided faces as can be
# agree and those faces are laid as plain rows. Counts were set face by face, first come first served: a face that
# found a side already counted otherwise was paved, and every later step worked inside one face with its edges frozen.
# Boundaries: pure numbers (scipy's integer program); reads the layout draft (shell_layout.describe_layout), meshes
# nothing, never raises - no plan is the mesh as before.
# Collaborates with: engines/gmsh/shell_layout.py (the plan's "counts" and "faces" wishes, hold_counts),
# engines/midmesh_run.py (the default plan), engines/gmsh/shell_features.py (the rows laid), docs/RULES.md SHMESH-192.
"""solve(draft, rows=None, low_mm=None, high_mm=None) -> {"counts": {E: n}, "faces": {F: {"mapped": True}},
"rows": {F: rows across}, "said": {...}} | None."""
from __future__ import annotations

import logging
import math
import os
import time

import numpy as np

logger = logging.getLogger(__name__)

#: SHMESH-192: on by HEXERA_SHELL_COUNT_PLAN=1 (off: the mesh as before)
ON = os.environ.get("HEXERA_SHELL_COUNT_PLAN", "0").strip() == "1"
#: what one more face laid as rows is worth, in edges each moved its whole count off its own length over size
MAP_REWARD = 2.0
#: ... and a narrow strip (a fillet, a bend: rows wished across it), which is rows or nothing
STRIP_REWARD = 20.0
#: a face is laid as rows only with its opposite sides within this of each other in length
SIDE_RATIO = 1.6
#: an edge's count across a strip weighs this much more than a count along a panel
ROWS_WEIGHT = 3.0
#: an edge's elements are at most this much longer or shorter than the size of its faces
STRETCH = 1.5
#: SHMESH-192c: edges meeting within this turn (degrees) at a point nothing else meets are one edge to the mesher
#: (engines/gmsh/shell_join.JOIN_TURN), their ends within this share of the part's span of each other
JOIN_TURN = 10.0
JOIN_POINT = 1e-6
#: the solver's time, seconds (its best plan so far is taken at the end of it)
SOLVE_S = 20.0


def solve(draft: dict, rows: dict | None = None, low_mm: float | None = None, high_mm: float | None = None,
          solve_s: float = SOLVE_S) -> dict | None:
    """The count plan for `draft` (describe_layout's): every edge's count near its length over the size of its faces
    (within STRETCH of it, never past the user's longest edge and, where it can be, not under their shortest); the
    opposite sides of each chosen four-sided face without a hole sum to one count. An edge of a face the quad mesher
    fills is even, and 2 more than a multiple of 4 where that face has four sides (there the quad mesher halves a held
    count and rounds the half up to odd: a held 16 came out 18); any count stands on an edge whose every face is rows.
    `rows` {face id: rows
    wished across it} (the strips of the default plan): their ends aim at those rows. None when there is nothing to
    plan or the solver is not there."""
    try:
        joined, runs = _joined(draft)
        got = _solve(joined, dict(rows or {}), low_mm, high_mm, solve_s)
        if got is not None:
            for head, members in runs.items():
                if head in got["counts"]:
                    got["counts"][head] = {"count": int(got["counts"][head]), "run": list(members)}
            got["said"]["runs_joined"] = len(runs)
        return got
    except Exception as exc:  # noqa: BLE001 - no count plan: the mesh as before
        logger.warning("count plan not made: %s", exc)
        return None


def _joined(draft: dict) -> tuple[dict, dict[str, list[str]]]:
    """SHMESH-192c: the draft with every run of edges the mesher will join (SHMESH-144: a point where two edges of
    the same faces meet and nothing else does, the line running on within JOIN_TURN) made one edge - named by its
    first edge, as long as the run. Returns (that draft, {the run's name: its edges})."""
    from scipy.spatial import cKDTree

    edges = [e for e in draft.get("edges") or [] if e.get("ends") and e.get("dirs")]
    if len(edges) < 2:
        return draft, {}
    pts = np.array([p for e in edges for p in e["ends"]], dtype=float)
    span = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) or 1.0
    near = cKDTree(pts).query_ball_point(pts, JOIN_POINT * span)
    parent = {e["id"]: e["id"] for e in edges}

    def root(i: str) -> str:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for hits in near:
        if len(hits) != 2:
            continue
        a, b = (edges[j // 2] for j in sorted(hits))
        if a is b or a.get("closed") or b.get("closed") or sorted(a.get("faces") or []) != sorted(b.get("faces") or []):
            continue
        # (each edge's direction of travel INTO the point; they run on when one is the other's reverse)
        ja, jb = sorted(hits)
        da = np.array(a["dirs"][ja % 2]) * (1.0 if ja % 2 else -1.0)
        db = np.array(b["dirs"][jb % 2]) * (1.0 if jb % 2 else -1.0)
        if float(da @ -db) < math.cos(math.radians(JOIN_TURN)):
            continue
        ra, rb = root(a["id"]), root(b["id"])
        if ra != rb:
            parent[rb] = ra
    groups: dict[str, list[dict]] = {}
    for e in edges:
        groups.setdefault(root(e["id"]), []).append(e)
    runs = {g[0]["id"]: [e["id"] for e in g] for g in groups.values() if len(g) > 1}
    if not runs:
        return draft, {}
    head = {m: h for h, ms in runs.items() for m in ms}
    new_edges = []
    for e in draft.get("edges") or []:
        h = head.get(e["id"])
        if h is None:
            new_edges.append(e)
        elif h == e["id"]:
            g = groups[root(h)]
            new_edges.append({**e, "length_mm": float(sum(float(x["length_mm"]) for x in g))})
    new_faces = []
    for f in draft.get("faces") or []:
        sides = f.get("sides")
        if sides:
            sides = [list(dict.fromkeys(head.get(i, i) for i in s)) for s in sides]
        new_faces.append({**f, "sides": sides})
    return {**draft, "edges": new_edges, "faces": new_faces}, runs


def _solve(draft: dict, rows: dict, low_mm, high_mm, solve_s: float) -> dict | None:
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import lil_matrix

    t0 = time.monotonic()
    size_of = {f["id"]: (f.get("default") or {}).get("size_mm") for f in draft.get("faces") or []}
    rim = {e for h in draft.get("holes") or [] for e in h.get("edges") or []}
    holed = {h.get("face") for h in draft.get("holes") or []}
    edges = [e for e in draft.get("edges") or []
             if e["id"] not in rim and float(e.get("length_mm") or 0.0) > 0
             and any(size_of.get(f) for f in e.get("faces") or [])]
    if not edges:
        return None
    col = {e["id"]: i for i, e in enumerate(edges)}
    length = np.array([float(e["length_mm"]) for e in edges])
    size = np.array([min(float(size_of[f]) for f in e["faces"] if size_of.get(f)) for e in edges])
    target = length / size
    weight = np.ones(len(edges))
    # the faces that can be rows: four sides, no hole, every side planned, opposite sides alike
    cand: list[tuple[str, list[list[int]], bool]] = []
    for f in draft.get("faces") or []:
        sides = f.get("sides")
        if not sides or len(sides) != 4 or f["id"] in holed or any(e not in col for s in sides for e in s):
            continue
        sc = [[col[e] for e in s] for s in sides]
        if len({c for s in sc for c in s}) != sum(len(s) for s in sc):
            continue                    # (an edge on two sides: a seam)
        ln = [float(length[s].sum()) for s in sc]
        strip = f["id"] in rows
        if not strip and (max(ln[0], ln[2]) > SIDE_RATIO * min(ln[0], ln[2])
                          or max(ln[1], ln[3]) > SIDE_RATIO * min(ln[1], ln[3])):
            continue
        cand.append((f["id"], sc, strip))
        if strip:
            # its ends (the shorter pair) aim at the rows wished across it, spread by length
            ends = (sc[1], sc[3]) if ln[0] + ln[2] >= ln[1] + ln[3] else (sc[0], sc[2])
            for s in ends:
                tot = float(length[s].sum())
                for c in s:
                    target[c] = float(rows[f["id"]]) * float(length[c]) / max(tot, 1e-300)
                    weight[c] = ROWS_WEIGHT
    nE, nF = len(edges), len(cand)
    k_of = {fid: k for k, (fid, _sc, _s) in enumerate(cand)}
    four = {f["id"] for f in draft.get("faces") or [] if f.get("sides") and len(f["sides"]) == 4}
    # (an edge's elements stay within STRETCH of its size, and inside the user's shortest and longest edge; the rows
    # wished across a strip stand)
    lb_n = np.array([max(1, math.ceil(t / STRETCH - 1e-9)) for t in target])
    ub_n = np.array([max(1, math.floor(t * STRETCH + 1e-9)) for t in target])
    if high_mm:
        lb_n = np.maximum(lb_n, np.array([max(1, math.ceil(L / (0.98 * high_mm) - 1e-9)) for L in length]))
    if low_mm:
        ub_n = np.minimum(ub_n, np.array([max(1, math.floor(L / low_mm + 1e-9)) for L in length]))
    wished = weight > 1
    lb_n = np.where(wished, np.minimum(lb_n, np.maximum(1, np.rint(target))), lb_n).astype(int)
    ub_n = np.where(wished, np.maximum(ub_n, np.maximum(1, np.rint(target))), ub_n).astype(int)
    # (room for a count 2 more than a multiple of 4: the first one at or over the least count - finer, never an
    # element past the longest edge)
    ub_n = np.maximum(ub_n, np.array([4 * max(0, int(math.ceil((lb - 2) / 4.0 - 1e-9))) + 2 for lb in lb_n]))
    # variables: m, p, q (count = 4 m + 2 p + q; q: odd), d (how far the count is from its aim), z (face laid as rows)
    iM, iP, iQ, iD, iZ = 0, nE, 2 * nE, 3 * nE, 4 * nE
    n_var = 4 * nE + nF
    cost = np.zeros(n_var)
    cost[iD:iD + nE] = weight / np.maximum(target, 1.0)
    cost[iZ:] = [-(STRIP_REWARD if s else MAP_REWARD) for _f, _sc, s in cand]
    big = float(ub_n.sum()) + 1.0
    rows_a: list[dict[int, float]] = []
    lo: list[float] = []
    hi: list[float] = []

    def add(coef: dict[int, float], a: float, b: float) -> None:
        rows_a.append(coef)
        lo.append(a)
        hi.append(b)

    for c, e in enumerate(edges):
        n_c = {iM + c: 4.0, iP + c: 2.0, iQ + c: 1.0}
        add(dict(n_c), float(lb_n[c]), float(ub_n[c]))                               # the count in its bounds
        add({**n_c, iD + c: -1.0}, -np.inf, float(target[c]))                        # d >= count - aim
        add({**{j: -v for j, v in n_c.items()}, iD + c: -1.0}, -np.inf, -float(target[c]))  # d >= aim - count
        for f in (f for f in e.get("faces") or [] if size_of.get(f)):
            if f in k_of:
                add({iQ + c: 1.0, iZ + k_of[f]: -1.0}, -np.inf, 0.0)    # odd only beside rows
                add({iP + c: 1.0, iZ + k_of[f]: 1.0}, 1.0, np.inf)      # not rows (it has four sides): p = 1
            else:
                add({iQ + c: 1.0}, 0.0, 0.0)                            # the quad mesher fills it: even
                if f in four:
                    add({iP + c: 1.0}, 1.0, 1.0)                        # ... and 2 over a multiple of 4
    for k, (_f, sc, _s) in enumerate(cand):
        for a, b in ((sc[0], sc[2]), (sc[1], sc[3])):
            for sign in (1.0, -1.0):    # |sum a - sum b| <= big (1 - z)
                coef: dict[int, float] = {iZ + k: big}
                for c in a:
                    for j, v in ((iM + c, 4.0), (iP + c, 2.0), (iQ + c, 1.0)):
                        coef[j] = coef.get(j, 0.0) + v * sign
                for c in b:
                    for j, v in ((iM + c, 4.0), (iP + c, 2.0), (iQ + c, 1.0)):
                        coef[j] = coef.get(j, 0.0) - v * sign
                add(coef, -np.inf, big)
    A = lil_matrix((len(rows_a), n_var))
    for r, coef in enumerate(rows_a):
        for j, v in coef.items():
            A[r, j] = v
    integrality = np.concatenate([np.ones(3 * nE), np.zeros(nE), np.ones(nF)])
    bounds = Bounds(np.zeros(n_var),
                    np.concatenate([ub_n.astype(float), np.ones(2 * nE), np.full(nE, np.inf), np.ones(nF)]))
    res = milp(cost, constraints=LinearConstraint(A.tocsr(), np.array(lo), np.array(hi)), integrality=integrality,
               bounds=bounds, options={"time_limit": float(solve_s)})
    if res.x is None:
        return None
    n = (4 * np.rint(res.x[iM:iM + nE]) + 2 * np.rint(res.x[iP:iP + nE]) + np.rint(res.x[iQ:iQ + nE])).astype(int)
    z = np.rint(res.x[iZ:]).astype(int)
    mapped, rows_out = {}, {}
    for k, (fid, sc, _strip) in enumerate(cand):
        if not z[k] or int(n[sc[0]].sum()) != int(n[sc[2]].sum()) or int(n[sc[1]].sum()) != int(n[sc[3]].sum()):
            continue
        mapped[fid] = {"mapped": True}
        ln = [float(length[s].sum()) for s in sc]
        rows_out[fid] = int(n[sc[1]].sum()) if ln[0] + ln[2] >= ln[1] + ln[3] else int(n[sc[0]].sum())
    seg = length / n
    return {"counts": {e["id"]: int(n[i]) for i, e in enumerate(edges)}, "faces": mapped, "rows": rows_out,
            "said": {"edges": nE, "four_sided": nF, "rows_faces": len(mapped),
                     "strips_asked": sum(1 for _f, _sc, s in cand if s),
                     "strips_rows": sum(1 for f, _sc, s in cand if s and f in mapped),
                     "odd_edges": int((n % 2).sum()), "not_2_over_4": int((n % 4 != 2).sum()),
                     "edges_over_25pct_off": int((np.abs(n - target) > 0.25 * np.maximum(target, 1.0)).sum()),
                     "edge_mm": [round(float(seg.min()), 3), round(float(seg.max()), 3)],
                     "solver": str(res.message)[:80], "s": round(time.monotonic() - t0, 2)}}


def add_to(plan: dict, draft: dict, low_mm: float | None = None, high_mm: float | None = None) -> dict | None:
    """The count plan put into layout plan `plan` (in place): its "counts", the faces it lays as rows wished mapped,
    and each wished strip's rows set to the count the plan gave its ends. Returns what the plan said, or None."""
    rows = {}
    for key, w in dict(plan.get("strips") or {}).items():
        try:
            rows[str(key)] = int(w["rows"])
        except (KeyError, TypeError, ValueError):
            continue
    got = solve(draft, rows, low_mm, high_mm)
    if got is None:
        return None
    plan["counts"] = got["counts"]
    faces = plan.setdefault("faces", {})
    for fid, w in got["faces"].items():
        faces[fid] = {**dict(faces.get(fid) or {}), **w}
    for fid in list(plan.get("strips") or {}):
        if fid in got["rows"]:
            plan["strips"][fid] = {**plan["strips"][fid], "rows": got["rows"][fid]}
    return got["said"]
