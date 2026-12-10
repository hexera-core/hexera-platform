# Responsibility: Solve the simplification check's linear-static problems (10-node tets, isotropic, prescribed displacements only) with CalculiX's own discretisation in numpy/scipy, so a mesh too large for CalculiX's direct solver on one thread can still be judged: same element, same quadrature, same energy and reactions, solved by preconditioned conjugate gradients.
# Boundaries: numbers in, numbers out - no gmsh, no OpenCASCADE, no files. Runs inside the verification child (cad/simplify/verify.py run_job), never in the worker's own process. Knows nothing of features, budgets or load cases.
# Collaborates with: cad/simplify/verify.py (Meshed, the solver contract solve_ccx defines, and the dispatch between the two), devtools/simplify/fast_solve.py (the bench solver this ports: its element, its elimination and its P2 -> P1 multigrid, there in numba/MKL/PETSc, here in numpy/scipy/pyamg).
"""CALCULIX'S ANSWER, ITERATIVELY.

THE ELEMENT is CalculiX's C3D10 with its 4-point Gauss rule (gauss3d5), so on the same mesh the two
solve the same discrete problem and agree to solver precision. The strain energy is u.K.u/2, which
for this quadrature is exactly CalculiX's ELSE (the Gauss sum of sigma:eps/2); the reaction at a node
set is the sum of the nodal internal forces K.u over it (CalculiX RF).

DIRICHLET CONDITIONS by elimination: constrained rows and columns are zeroed except their own
diagonal and their coupling moves to the right-hand side, so the free-dof answer is the reduced
system's exactly. The blocks elimination touches are kept aside and put back before K.u is formed,
so reactions come from the unmodified stiffness.

THE SOLVER is conjugate gradients to ||r|| <= rtol ||b|| under a two-level p-multigrid
preconditioner, the one that won on the bench (DEVLOG, fast_solve): Chebyshev smoothing with 3x3
block Jacobi on the quadratic (P2) system, a Galerkin projection onto the corner-node linear (P1)
space, and one smoothed-aggregation V-cycle there (pyamg, rigid-body modes as the near-null
space). Plain smoothed aggregation on P2 did not converge in 300 iterations on a sliver-laden mesh;
the P1 level is what makes AMG work for quadratic elements.

Memory goes as the matrix: about 1.2 kB per tet in 3x3 blocks, plus the P1 hierarchy. CalculiX's
direct solver peaked at 29.6 GB on 460k tets; this needs a few.
"""
from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

E_MPA, NU = 210_000.0, 0.3

_A, _B = 0.585410196624968, 0.138196601125011
#: CalculiX gauss3d5: (xi, eta, zeta) of the four points, each of weight 1/24
GAUSS = np.array([[_B, _B, _B], [_A, _B, _B], [_B, _A, _B], [_B, _B, _A]])
WEIGHT = 1.0 / 24.0
#: C3D10 midside nodes 5..10 sit on these corner pairs
EDGES = np.array([[0, 1], [1, 2], [2, 0], [0, 3], [1, 3], [2, 3]])
#: CG stops when ||b - K u|| <= RTOL ||b||. The check reads relative energy changes near 1e-4, and
#: the energy error of CG goes as the square of the residual's. Measured against 1e-9 (8 Dec, two corpus originals of
#: 182k and 220k tets, the driver's load): 1e-7 moves the energy 4.6e-9 and 4.7e-9 - under this solver's own agreement
#: with CalculiX (3e-8 to 6e-8) - in 26 and 29 iterations against 58 and 45, the solve 37% and 25% shorter; 1e-6 moved it
#: 1.2e-6 and 2.4e-7, too near the readings to keep. (1e-9 was the bench solver's, chosen to agree with CalculiX.)
RTOL = 1e-7
MAXITER = 2000
#: elements per batch while assembling: the batch's element matrices take about 30 kB each
CHUNK = 4096
#: threads that compute element batches (the worker has 4 vCPUs)
THREADS = 4
#: Chebyshev smoothing degree and the slice of the spectrum it damps, as fractions of the largest
#: eigenvalue of D^-1 K. The bench used PETSc's [0.1, 1.1]; the P1 level already takes everything smooth, so the
#: smoother is aimed higher: on Schenkel (266k tets, the slowest part measured, a slender lever) [0.3, 1.1]
#: with two P1 sweeps took 40 iterations and 49 s against 70 and 73 s; the heat sink (101k) and lbracket_c (304k)
#: were unchanged (27 against 29, 16 against 17 iterations). Degree 3 took MORE iterations (76).
CHEB_DEGREE = 2
#: the AMG hierarchy stops coarsening below this many unknowns and factorises the rest (sparse LU; pyamg's default
#: dense pseudo-inverse took 65 s on 6k unknowns)
MAX_COARSE = 500
#: the P1 hierarchy's strength-of-connection threshold. Measured on lbracket_c at 304k tets: 0.0 took 25
#: iterations, 0.02 took 17, 0.08 (with MAX_COARSE 500) 16.
STRENGTH = 0.08
CHEB_LOWER, CHEB_UPPER = 0.3, 1.1
#: block Gauss-Seidel sweeps before and after each P1 level (one: Schenkel 50 iterations with [0.3, 1.1]; two: 40)
P1_SWEEPS = 2


def _dshape(xi: float, eta: float, zeta: float) -> np.ndarray:
    """dN/d(xi, eta, zeta) of the ten C3D10 shape functions, (10, 3)."""
    lam = np.array([1.0 - xi - eta - zeta, xi, eta, zeta])
    dl = np.array([[-1.0, -1.0, -1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]])
    out = np.zeros((10, 3))
    for k in range(4):
        out[k] = (4.0 * lam[k] - 1.0) * dl[k]
    for e, (i, j) in enumerate(EDGES):
        out[4 + e] = 4.0 * (lam[i] * dl[j] + lam[j] * dl[i])
    return out


#: (4, 10, 3): shape-function derivatives at the four Gauss points
DN = np.stack([_dshape(*g) for g in GAUSS])


def lame(e: float = E_MPA, nu: float = NU) -> tuple[float, float]:
    return e * nu / ((1 + nu) * (1 - 2 * nu)), e / (2 * (1 + nu))


def _gradients(x: np.ndarray, q: int) -> tuple[np.ndarray, np.ndarray]:
    """grad_x N (c, 10, 3) and det J (c,) at Gauss point q for a batch of element coordinates (c, 10, 3)."""
    jac = np.einsum("ai,cak->cik", DN[q], x)
    det = np.linalg.det(jac)
    g = np.einsum("cik,ak->cai", np.linalg.inv(jac), DN[q])
    return g, det


def _strain_matrix(g: np.ndarray) -> np.ndarray:
    """B (c, 6, 30): engineering strain (exx, eyy, ezz, gxy, gyz, gzx) from the 30 nodal displacements (node-major)."""
    b = np.zeros((g.shape[0], 6, 10, 3))
    b[:, 0, :, 0] = g[:, :, 0]
    b[:, 1, :, 1] = g[:, :, 1]
    b[:, 2, :, 2] = g[:, :, 2]
    b[:, 3, :, 0], b[:, 3, :, 1] = g[:, :, 1], g[:, :, 0]
    b[:, 4, :, 1], b[:, 4, :, 2] = g[:, :, 2], g[:, :, 1]
    b[:, 5, :, 0], b[:, 5, :, 2] = g[:, :, 2], g[:, :, 0]
    return b.reshape(-1, 6, 30)


def elasticity(lam: float, mu: float) -> np.ndarray:
    d = np.zeros((6, 6))
    d[:3, :3] = lam
    d[np.arange(6), np.arange(6)] += np.array([2 * mu, 2 * mu, 2 * mu, mu, mu, mu])
    return d


def element_stiffness(x: np.ndarray, lam: float, mu: float) -> tuple[np.ndarray, int]:
    """(c, 10, 3, 10, 3) element stiffness of a batch - entry [e, a, i, b, j] couples node a's dof i to node b's dof
    j - and how many elements had det J <= 0 at a Gauss point. All four points in one batched product B^T (wD) B."""
    d = elasticity(lam, mu)
    bs, dbs = [], []
    bad = np.zeros(x.shape[0], dtype=bool)
    for q in range(4):
        g, det = _gradients(x, q)
        bad |= det <= 0.0
        b = _strain_matrix(g)
        bs.append(b)
        dbs.append(np.einsum("kl,clm->ckm", d, b) * (WEIGHT * det)[:, None, None])
    ke = np.matmul(np.concatenate(bs, axis=1).transpose(0, 2, 1), np.concatenate(dbs, axis=1))
    return ke.reshape(-1, 10, 3, 10, 3), int(bad.sum())


@dataclass
class Pattern:
    """The node graph of a mesh as a block-CSR pattern, and where each element's 10 x 10 node pairs land in it."""
    indptr: np.ndarray
    indices: np.ndarray

    @property
    def nnzb(self) -> int:
        return int(self.indices.shape[0])


def pattern(conn: np.ndarray, n: int) -> Pattern:
    import scipy.sparse as sp
    rows = np.repeat(conn, 10, axis=1).ravel()
    cols = np.tile(conn, (1, 10)).ravel()
    g = sp.csr_matrix((np.ones(rows.shape[0], dtype=np.int8), (rows, cols)), shape=(n, n))
    g.sum_duplicates()
    g.sort_indices()
    return Pattern(g.indptr.astype(np.int64), g.indices.astype(np.int64))


def _batch(xyz: np.ndarray, conn: np.ndarray, keys: np.ndarray, n: int, lam: float, mu: float):
    """One batch's element matrices and the flat index of each entry in the (nnzb * 9) block data."""
    ke, bad = element_stiffness(xyz[conn], lam, mu)
    want = (np.repeat(conn, 10, axis=1) * n + np.tile(conn, (1, 10))).reshape(-1, 10, 10)
    pos = np.searchsorted(keys, want) * 9                                        # (c, a, b)
    at = pos[:, :, None, :, None] + (3 * np.arange(3))[None, None, :, None, None] + np.arange(3)
    return ke.ravel(), at.ravel(), bad


def assemble(xyz: np.ndarray, conn: np.ndarray, lam: float, mu: float) -> tuple[np.ndarray, Pattern, int]:
    """K as (nnzb, 3, 3) blocks on the node pattern; conn indexes rows of xyz. Also the count of inverted elements.
    Batches are computed on THREADS threads (numpy's batched products release the GIL); the scatter stays on one."""
    from concurrent.futures import ThreadPoolExecutor
    n = xyz.shape[0]
    pat = pattern(conn, n)
    keys = pat.indices + np.repeat(np.arange(n, dtype=np.int64) * n, np.diff(pat.indptr))
    data = np.zeros(pat.nnzb * 9)
    bad = 0
    starts = range(0, conn.shape[0], CHUNK)
    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        for vals, at, b in pool.map(lambda s: _batch(xyz, conn[s:s + CHUNK], keys, n, lam, mu), starts):
            np.add.at(data, at, vals)
            bad += b
    return data.reshape(-1, 3, 3), pat, bad


def _bsr(data: np.ndarray, pat: Pattern, n: int):
    import scipy.sparse as sp
    return sp.bsr_matrix((data, pat.indices, pat.indptr), shape=(3 * n, 3 * n))


def _csr_rows(data: np.ndarray, pat: Pattern, n: int, r0: int, r1: int):
    """Block rows r0..r1 of K as a scalar CSR (rows 3 r0 .. 3 r1, every column), built straight from the blocks:
    scipy's BSR product measured 3x slower than CSR's, and going through a whole-matrix CSR held a third copy."""
    import scipy.sparse as sp
    b0, b1 = int(pat.indptr[r0]), int(pat.indptr[r1])
    cnt = np.diff(pat.indptr[r0:r1 + 1])
    rk = np.repeat(np.arange(r1 - r0), cnt)                                   # block -> local block row
    within = np.arange(b1 - b0) - (pat.indptr[r0:r1][rk] - b0)                 # its place in that row
    start = 9 * (pat.indptr[r0:r1] - b0)[:, None] + 3 * cnt[:, None] * np.arange(3)   # (rows, i)
    at = (start[rk][:, :, None] + 3 * within[:, None, None] + np.arange(3)).ravel()  # (block, i, j)
    vals = np.empty(9 * (b1 - b0))
    vals[at] = data[b0:b1].ravel()
    cols = np.empty(9 * (b1 - b0), dtype=np.int32)
    cols[at] = np.broadcast_to((3 * pat.indices[b0:b1])[:, None, None] + np.arange(3), (b1 - b0, 3, 3)).ravel()
    indptr = np.concatenate([[0], np.cumsum(np.repeat(3 * cnt, 3))]).astype(np.int64)
    return sp.csr_matrix((vals, cols, indptr), shape=(3 * (r1 - r0), 3 * n))


class RowSplit:
    """K as THREADS scalar-CSR row slabs of about equal nonzeros, multiplied on threads (scipy's sparse product
    releases the GIL): 1.7x on 4 vCPUs at 300k tets. `starts` are the slabs' first scalar rows."""

    def __init__(self, data: np.ndarray, pat: Pattern, n: int, pool):
        self.shape, self.dtype, self._pool = (3 * n, 3 * n), np.dtype(float), pool
        cuts = np.unique(np.searchsorted(pat.indptr, np.linspace(0, pat.nnzb, THREADS + 1).astype(np.int64)))
        cuts[0], cuts[-1] = 0, n
        self.cuts = [(int(a), int(b)) for a, b in zip(cuts[:-1], cuts[1:], strict=True) if b > a]
        self.slabs = [_csr_rows(data, pat, n, a, b) for a, b in self.cuts]

    def __matmul__(self, x: np.ndarray) -> np.ndarray:
        return np.concatenate(list(self._pool.map(lambda s: s @ x, self.slabs)))

    def matvec(self, x: np.ndarray) -> np.ndarray:
        return self @ x

    def galerkin(self, p):
        """P^T K P, slab by slab (no whole-matrix temporary)."""
        out = None
        for (a, b), s in zip(self.cuts, self.slabs, strict=True):
            part = p[3 * a:3 * b].T @ (s @ p)
            out = part if out is None else out + part
        return out


def rigid_body_modes(xyz: np.ndarray) -> np.ndarray:
    """(3n, 6): three translations and three rotations about the centroid."""
    x = xyz - xyz.mean(axis=0)
    b = np.zeros((len(x), 3, 6))
    b[:, 0, 0] = b[:, 1, 1] = b[:, 2, 2] = 1.0
    b[:, 1, 3], b[:, 2, 3] = -x[:, 2], x[:, 1]
    b[:, 0, 4], b[:, 2, 4] = x[:, 2], -x[:, 0]
    b[:, 0, 5], b[:, 1, 5] = -x[:, 1], x[:, 0]
    return b.reshape(-1, 6)


def _prolongation(conn: np.ndarray, n: int):
    """P2 -> P1 interpolation on the node graph: corner nodes keep their value, a midside node takes the mean of its
    two corners. Returns (P as a scalar CSR on dofs, the corner node rows)."""
    import scipy.sparse as sp
    corners = np.unique(conn[:, :4])
    coarse = np.full(n, -1, dtype=np.int64)
    coarse[corners] = np.arange(len(corners))
    mid = conn[:, 4:].ravel()
    ends = conn[:, EDGES].reshape(-1, 2)
    mid, first = np.unique(mid, return_index=True)
    ends = ends[first]
    rows = np.concatenate([corners, mid, mid])
    cols = np.concatenate([coarse[corners], coarse[ends[:, 0]], coarse[ends[:, 1]]])
    vals = np.concatenate([np.ones(len(corners)), np.full(len(mid), 0.5), np.full(len(mid), 0.5)])
    p = sp.csr_matrix((vals, (rows, cols)), shape=(n, len(corners)))
    return sp.kron(p, sp.identity(3, format="csr"), format="csr"), corners


class TwoLevel:
    """The preconditioner: Chebyshev/block-Jacobi on P2, one smoothed-aggregation V-cycle on the Galerkin P1 operator.
    Symmetric (the same polynomial before and after, a symmetric coarse cycle), so CG may use it."""

    def __init__(self, k: RowSplit, diag_blocks: np.ndarray, conn: np.ndarray, xyz: np.ndarray):
        import pyamg
        self.k = k
        self.dinv = np.linalg.inv(diag_blocks)
        self.p, corners = _prolongation(conn, xyz.shape[0])
        coarse = k.galerkin(self.p).tobsr(blocksize=(3, 3))
        self.ml = pyamg.smoothed_aggregation_solver(
            coarse, B=rigid_body_modes(xyz[corners]), strength=("symmetric", {"theta": STRENGTH}),
            smooth=("jacobi", {"omega": 4.0 / 3.0}), max_coarse=MAX_COARSE, coarse_solver="splu", keep=False,
            presmoother=("block_gauss_seidel", {"sweep": "forward", "iterations": P1_SWEEPS}),
            postsmoother=("block_gauss_seidel", {"sweep": "backward", "iterations": P1_SWEEPS}))
        self.coarse = self.ml.aspreconditioner(cycle="V")
        self.lmax = self._lmax()

    def _jacobi(self, r: np.ndarray) -> np.ndarray:
        return np.einsum("nij,nj->ni", self.dinv, r.reshape(-1, 3)).ravel()

    def _lmax(self, its: int = 12) -> float:
        rng = np.random.default_rng(0)
        v = rng.standard_normal(self.k.shape[0])
        lam = 1.0
        for _ in range(its):
            w = self._jacobi(self.k @ v)
            lam = float(np.linalg.norm(w) / np.linalg.norm(v))
            v = w / np.linalg.norm(w)
        return lam

    def _smooth(self, r: np.ndarray) -> np.ndarray:
        """Chebyshev iteration on D^-1 K from a zero guess (the polynomial applied to r)."""
        a, b = CHEB_LOWER * self.lmax, CHEB_UPPER * self.lmax
        theta, delta = (b + a) / 2.0, (b - a) / 2.0
        sigma = theta / delta
        rho = 1.0 / sigma
        z = self._jacobi(r)
        d = z / theta
        x = d.copy()
        for _ in range(CHEB_DEGREE - 1):
            res = r - self.k @ x
            rho_new = 1.0 / (2.0 * sigma - rho)
            d = rho_new * rho * d + (2.0 * rho_new / delta) * self._jacobi(res)
            rho = rho_new
            x += d
        return x

    def __call__(self, r: np.ndarray) -> np.ndarray:
        x = self._smooth(r)
        res = r - self.k @ x
        x += self.p @ self.coarse.matvec(self.p.T @ res)
        x += self._smooth(r - self.k @ x)
        return x


class OutOfTime(RuntimeError):
    pass


class Inverted(RuntimeError):
    """Elements with a nonpositive jacobian: the stiffness is indefinite, so CG is never started on it (it could run to
    the deadline and be told as a time-out, and the straight-sided mesh that would solve never be tried)."""

    def __init__(self, count: int):
        super().__init__(f"{count} elements have a nonpositive jacobian")
        self.count = count


def _in_time(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise OutOfTime


def _cg(k, b: np.ndarray, x0: np.ndarray, m, rtol: float, deadline: float | None) -> tuple[np.ndarray, int, float]:
    import scipy.sparse.linalg as sla
    its = [0]

    def tick(_):
        its[0] += 1
        _in_time(deadline)        # every iteration: a clock read is nothing beside a preconditioned matvec

    a = sla.LinearOperator(k.shape, matvec=k.matvec, dtype=float)
    op = sla.LinearOperator(k.shape, matvec=m, dtype=float)
    u, info = sla.cg(a, b, x0=x0.copy(), rtol=rtol, atol=0.0, maxiter=MAXITER, M=op, callback=tick)
    nb = float(np.linalg.norm(b)) or 1.0
    residual = float(np.linalg.norm(b - k @ u)) / nb
    if info != 0 and residual > 10 * rtol:
        raise RuntimeError(f"conjugate gradients did not converge in {its[0]} iterations (residual {residual:.2e})")
    return u, its[0], residual


@dataclass
class Solution:
    u: np.ndarray        # (n, 3)
    f: np.ndarray        # (n, 3) nodal internal force K.u: the reaction at constrained dofs
    energy: float        # u.K.u / 2
    iterations: int
    residual: float
    inverted: int
    times: dict


def solve(xyz: np.ndarray, conn: np.ndarray, fixed: np.ndarray, values: np.ndarray, *,
          e: float = E_MPA, nu: float = NU, rtol: float = RTOL, deadline: float | None = None) -> Solution:
    """The array core. conn indexes rows of xyz (C3D10 order); fixed (n, 3) bool marks prescribed dofs and values
    (n, 3) their displacements. Raises OutOfTime past `deadline` (time.monotonic())."""
    t = {"start": time.monotonic()}
    n = xyz.shape[0]
    lam, mu = lame(e, nu)
    data, pat, inverted = assemble(xyz, conn, lam, mu)
    if inverted:
        raise Inverted(inverted)
    _in_time(deadline)
    t["assemble"] = time.monotonic()
    rowof = np.repeat(np.arange(n), np.diff(pat.indptr))
    up = np.where(fixed, values, 0.0).ravel()
    b = -(_bsr(data, pat, n) @ up)
    # eliminate: zero the constrained couplings, keep each constrained dof's own diagonal; what elimination took out
    # is kept (touched blocks only) so the reaction is formed with the unmodified stiffness
    is_diag = rowof == pat.indices
    dsc = np.einsum("nii->ni", data[is_diag])
    touched = np.flatnonzero(fixed[rowof].any(axis=1) | fixed[pat.indices].any(axis=1))
    before = data[touched]
    mask = fixed[rowof[touched]][:, :, None] | fixed[pat.indices[touched]][:, None, :]
    mask &= ~(is_diag[touched][:, None, None] & np.eye(3, dtype=bool)[None])
    after = np.where(mask, 0.0, before)
    data[touched] = after
    removed = before - after
    del before, after, mask
    fx = fixed.ravel()
    b[fx] = dsc.ravel()[fx] * up[fx]
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=THREADS)
    try:
        k = RowSplit(data, pat, n, pool)
        diag_blocks = data[is_diag]
        t_rows, t_cols = rowof[touched], pat.indices[touched]
        del data, rowof, is_diag
        _in_time(deadline)
        m = TwoLevel(k, diag_blocks, conn, xyz)
        _in_time(deadline)
        t["setup"] = time.monotonic()
        u, its, residual = _cg(k, b, up, m, rtol, deadline)
        t["solve"] = time.monotonic()
        f = (k @ u).reshape(n, 3)
    finally:
        pool.shutdown(wait=False)
    uu = u.reshape(n, 3)
    np.add.at(f, t_rows, np.einsum("kij,kj->ki", removed, uu[t_cols]))
    energy = 0.5 * float(uu.ravel() @ f.ravel())
    t["recover"] = time.monotonic()
    times = {"assemble": t["assemble"] - t["start"], "setup": t["setup"] - t["assemble"],
             "solve": t["solve"] - t["setup"], "recover": t["recover"] - t["solve"]}
    return Solution(uu, f, energy, its, residual, inverted, times)


def solve_meshed(m, bcs: Sequence[tuple[np.ndarray, int, np.ndarray]], *, reaction_sets: Sequence[str],
                 want_field: bool, budget_s: float) -> dict:
    """verify.solve_ccx's contract on a verify.Meshed: bcs are (node tags, dof 1..3, values)."""
    t0 = time.monotonic()
    idx = np.full(int(m.tags.max()) + 1, -1, dtype=np.int64)
    idx[m.tags] = np.arange(len(m.tags))
    n = len(m.tags)
    fixed = np.zeros((n, 3), dtype=bool)
    values = np.zeros((n, 3))
    for nodes, dof, vals in bcs:
        rows = idx[np.asarray(nodes, dtype=np.int64)]
        fixed[rows, dof - 1] = True
        values[rows, dof - 1] = np.broadcast_to(vals, rows.shape)
    conn = idx[m.conn]
    used = np.zeros(n, dtype=bool)
    used[conn.ravel()] = True
    keep = np.flatnonzero(used)
    try:
        if len(keep) == n:
            s = solve(m.xyz, conn, fixed, values, deadline=t0 + budget_s)
        else:
            # gmsh's frontal 3D mesher can leave nodes that no element uses (80 of 689k on nist_stc_06): they carry
            # no stiffness, so the system is solved on the others; theirs read no force and no displacement (NaN,
            # so a saved field leaves them out)
            new = np.full(n, -1, dtype=np.int64)
            new[keep] = np.arange(len(keep))
            s = solve(m.xyz[keep], new[conn], fixed[keep], values[keep], deadline=t0 + budget_s)
            u, f = np.full((n, 3), np.nan), np.zeros((n, 3))
            u[keep], f[keep] = s.u, s.f
            s = Solution(u, f, s.energy, s.iterations, s.residual, s.inverted, s.times)
    except Inverted as exc:
        # the words _retry_mesh reads to try the straight-sided mesh (verify.solve_ccx's own)
        return {"ok": False, "why": str(exc)}
    except OutOfTime:
        return {"ok": False, "why": "the solve ran past its time", "timed_out": True}
    except (RuntimeError, np.linalg.LinAlgError, ValueError) as exc:
        return {"ok": False, "why": f"the iterative solve failed: {exc}"[:300]}
    if s.inverted:
        return {"ok": False, "why": f"{s.inverted} elements have a nonpositive jacobian"}
    reactions: Mapping[str, list[float]] = {
        name: s.f[idx[np.asarray(m.sets[name], dtype=np.int64)]].sum(axis=0).tolist() for name in reaction_sets}
    out: dict = {"ok": True, "energy": s.energy, "reactions": dict(reactions), "solve_s": time.monotonic() - t0,
                 "solver": "cg", "iterations": s.iterations, "residual": s.residual,
                 "times": {k: round(v, 2) for k, v in s.times.items()}}
    if want_field:
        out["u"] = s.u
    return out
