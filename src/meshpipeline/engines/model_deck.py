# Responsibility: THE ANALYSIS MODEL a model spec asks for, as one engine-neutral object (nodes, shell and solid
# elements with their properties, spiders, bolts, constraints, gravity loads) and its SOLVER DECKS: Nastran SOL 101
# (one subcase per gravity axis) and SOL 103 (EIGRL), CalculiX (the same model, run here to check it) and Abaqus.
# Boundaries: pure numpy and text; it meshes nothing (engines/model_build.py fills the model) and runs no solver
# (engines/model_check.py does).
# Collaborates with: engines/model_build.py, engines/model_check.py, engines/bolt_joints.py.
"""THE MODEL AND ITS DECKS.

UNITS: millimetre, tonne, second (mm-t-s): force N, stress MPa, density t/mm^3, acceleration mm/s^2. Aluminium is
MAT1 E = 70000 MPa, nu = 0.33, rho = 2.7e-9 t/mm^3; one g is 9810 mm/s^2.

Numbering: nodes 1..n in the order added; elements (shells, then solids) from 1, then the rigid elements, then the
bushes; properties per body (and per shell thickness); coordinate systems from 100 (one per bolt axis direction).

Per solver:
- Nastran: CQUAD4/CTRIA3 with ZOFFS + PSHELL; CHEXA/CPENTA/CTETRA/CPYRAM + PSOLID; RBE2 (CM 123456 on shell nodes,
  123 on solid nodes) or RBE3; CBUSH + PBUSH with CID (x along the bolt) between two coincident centre nodes; SPC1;
  GRAV. SOL 101: one SUBCASE per axis; SOL 103: EIGRL.
- CalculiX: S4/S3 with *SHELL SECTION OFFSET (in thicknesses: -ZOFFS / t), C3D8I/C3D6/C3D4 (a pyramid as two
  C3D4: CalculiX has no pyramid), each spider a *RIGID BODY (REF NODE + ROT NODE; an RBE3 as averaging
  *EQUATIONs on translations), each bush six SPRING2 between the two REF and the two ROT nodes in its *ORIENTATION, *BOUNDARY, *DLOAD
  GRAV; one *STATIC step per axis, or *FREQUENCY.
- Abaqus: as CalculiX, but each spider a *COUPLING (*KINEMATIC, or *DISTRIBUTING for RBE3) and each bush a CONN3D2
  with a BUSHING *CONNECTOR SECTION and *CONNECTOR ELASTICITY; pyramids C3D5.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

#: aluminium, mm-t-s
ALUMINIUM = {"name": "AL_7075_LIKE", "E": 70000.0, "nu": 0.33, "rho": 2.7e-9}
#: the materials a body may name (the intake's words: contracts/model_spec.MATERIAL_WORDS), typical handbook values in
#: mm-t-s (E MPa, rho t/mm^3); a body naming none is aluminium
MATERIALS = {
    "aluminium": ALUMINIUM,
    "steel": {"name": "STEEL", "E": 210000.0, "nu": 0.30, "rho": 7.85e-9},
    "stainless_steel": {"name": "STAINLESS", "E": 193000.0, "nu": 0.29, "rho": 8.0e-9},
    "titanium": {"name": "TI_6AL_4V_LIKE", "E": 114000.0, "nu": 0.34, "rho": 4.43e-9},
    "copper": {"name": "COPPER", "E": 117000.0, "nu": 0.34, "rho": 8.96e-9},
}
G_MM_S2 = 9810.0
UNITS = "mm-t-s: length mm, mass t, time s, force N, stress MPa, density t/mm3, g = 9810 mm/s2"
#: CalculiX decks: a held DOF is grounded through a spring this stiff (N/mm, N.mm/rad), so its reaction is reported
GROUND_K = 1.0e12
#: the modes SOL 103 / *FREQUENCY ask for
MODES = 20
SOLID_KINDS = ("CHEXA", "CPENTA", "CTETRA", "CPYRAM")
SHELL_KINDS = ("CQUAD4", "CTRIA3")
_NODES = {"CQUAD4": 4, "CTRIA3": 3, "CHEXA": 8, "CPENTA": 6, "CTETRA": 4, "CPYRAM": 5}


@dataclass
class Block:
    kind: str                       # CQUAD4 | CTRIA3 | CHEXA | CPENTA | CTETRA | CPYRAM
    conn: np.ndarray                # (e, k) 1-based node ids
    pid: int
    body: str
    zoffs: np.ndarray | None = None  # shells: per element, along its normal (mm)


@dataclass
class Rigid:
    kind: str                       # RBE2 | RBE3
    centre: int                     # RBE2: the independent node; RBE3: the reference (dependent) node
    nodes: np.ndarray               # RBE2: the dependent nodes; RBE3: the independent (weighted) nodes
    cm: str                         # RBE2: the dependent DOFs; RBE3: the reference DOFs
    name: str
    shell: bool = False             # the nodes are shell nodes


@dataclass
class Bush:
    ga: int
    gb: int
    pid: int
    cid: int
    name: str


@dataclass
class Model:
    xyz: list = field(default_factory=list)                 # node k (1-based) is xyz[k - 1]
    blocks: list[Block] = field(default_factory=list)
    props: dict[int, dict] = field(default_factory=dict)   # pid -> {"kind": PSHELL|PSOLID|PBUSH, ...}
    rigids: list[Rigid] = field(default_factory=list)
    bushes: list[Bush] = field(default_factory=list)
    coords: dict[int, tuple] = field(default_factory=dict)  # cid -> (origin, x axis, y axis)
    spc: dict[int, str] = field(default_factory=dict)       # node -> DOFs
    grav: list[tuple[str, np.ndarray]] = field(default_factory=list)   # (label, unit vector) per subcase
    g: float = G_MM_S2
    material: dict = field(default_factory=lambda: dict(ALUMINIUM))
    title: str = "Hexera model"
    notes: list[str] = field(default_factory=list)
    shell_nodes: set = field(default_factory=set)

    # -- building
    def add_nodes(self, xyz: np.ndarray) -> np.ndarray:
        start = len(self.xyz) + 1
        self.xyz.extend(np.asarray(xyz, float).reshape(-1, 3))
        return np.arange(start, start + len(xyz))

    def add_node(self, p) -> int:
        self.xyz.append(np.asarray(p, float))
        return len(self.xyz)

    def new_pid(self, prop: dict) -> int:
        pid = max(self.props, default=0) + 1
        self.props[pid] = prop
        return pid

    def mat_of(self, pid: int) -> dict:
        """The material of property pid (its "mat" key, MATERIALS), else the model's own."""
        return MATERIALS.get(str(self.props.get(pid, {}).get("mat") or ""), self.material)

    def materials(self) -> list[dict]:
        """The materials the properties use, in first-use order (MID 1, 2, ...)."""
        out: list[dict] = []
        for pid in sorted(self.props):
            if self.props[pid]["kind"] in ("PSHELL", "PSOLID"):
                mt = self.mat_of(pid)
                if mt not in out:
                    out.append(mt)
        return out or [self.material]

    def mid_of(self, pid: int) -> int:
        return self.materials().index(self.mat_of(pid)) + 1

    def coord_for(self, x: np.ndarray, y: np.ndarray) -> int:
        """The coordinate system with this x and y (one per bolt axis direction), made when new."""
        for cid, (_o, cx, cy) in self.coords.items():
            if np.allclose(cx, x, atol=1e-9) and np.allclose(cy, y, atol=1e-9):
                return cid
        cid = 100 + len(self.coords)
        self.coords[cid] = (np.zeros(3), np.asarray(x, float), np.asarray(y, float))
        return cid

    # -- reading
    @property
    def nodes(self) -> np.ndarray:
        return np.array(self.xyz, float).reshape(-1, 3)

    def count(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for b in self.blocks:
            out[b.kind] = out.get(b.kind, 0) + len(b.conn)
        out["RBE2"] = sum(r.kind == "RBE2" for r in self.rigids)
        out["RBE3"] = sum(r.kind == "RBE3" for r in self.rigids)
        out["CBUSH"] = len(self.bushes)
        return {k: v for k, v in out.items() if v}

    def element_volumes(self) -> dict[int, np.ndarray]:
        """Each block's elements' volumes (mm3): shells area x thickness, solids their own."""
        x = self.nodes
        out = {}
        for i, b in enumerate(self.blocks):
            c = b.conn - 1
            if b.kind == "CQUAD4":
                a = 0.5 * np.linalg.norm(np.cross(x[c[:, 2]] - x[c[:, 0]], x[c[:, 3]] - x[c[:, 1]]), axis=1)
                out[i] = a * float(self.props[b.pid]["t"])
            elif b.kind == "CTRIA3":
                a = 0.5 * np.linalg.norm(np.cross(x[c[:, 1]] - x[c[:, 0]], x[c[:, 2]] - x[c[:, 0]]), axis=1)
                out[i] = a * float(self.props[b.pid]["t"])
            else:
                out[i] = solid_volumes(x, c, b.kind)
        return out

    def mass(self) -> float:
        return float(sum(v.sum() * float(self.mat_of(self.blocks[i].pid)["rho"])
                         for i, v in self.element_volumes().items()))


_TETS = {"CHEXA": ((0, 1, 3, 4), (1, 2, 3, 6), (1, 4, 5, 6), (3, 4, 6, 7), (1, 3, 4, 6)),
         "CPENTA": ((0, 1, 2, 3), (1, 2, 3, 4), (2, 3, 4, 5)),
         "CTETRA": ((0, 1, 2, 3),),
         "CPYRAM": ((0, 1, 2, 4), (0, 2, 3, 4))}


def solid_volumes(x: np.ndarray, c: np.ndarray, kind: str) -> np.ndarray:
    """Signed volumes of straight-sided solids (a split into tetrahedra; exact for flat faces)."""
    v = np.zeros(len(c))
    for a, b, cc, d in _TETS[kind]:
        p = x[c[:, [a, b, cc, d]]]
        v += np.einsum("ij,ij->i", np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), p[:, 3] - p[:, 0]) / 6.0
    return v


# ----------------------------------------------------------------------------------------------------- Nastran

def _f8(v: float) -> str:
    """A real in 8 characters (Nastran small field): the closest of the plain and the exponent forms."""
    v = float(v)
    if v == 0:
        return "0."
    best, err = None, math.inf
    for p in range(7, 0, -1):
        for s in (f"{v:.{p}g}", f"{v:.{p - 1}e}"):
            if "e" in s:
                m, e = s.split("e")
                s = (m if "." in m else m + ".") + ("-" if e.startswith("-") else "+") + e.lstrip("+-").lstrip("0")
                back = float(m) * 10.0 ** int(e)
            else:
                if "." not in s:
                    s += "."
                back = float(s)
            if len(s) <= 8 and abs(back - v) < err:
                best, err = s, abs(back - v)
        if best is not None and err <= 1e-12 * abs(v):
            break
    if best is None:
        raise ValueError(v)
    return best


def _rbe3_equations(m: Model, r: Rigid) -> list[tuple[int, list[tuple[int, int, float]]]]:
    """An RBE3 as equations on its nodes' translations: theta = M^-1 sum r_i x u_i (r_i from the nodes' middle,
    M = sum |r_i|^2 I - r_i r_i^T) and u_ref = mean u_i + theta x d (d from the middle to the reference node) -
    exact for any rigid motion. Rotations (DOFs 4-6) only where the reference DOFs ask for them; for a reference node
    in no element they are written on a ROT node's translations."""
    x = np.array([m.xyz[int(j) - 1] for j in r.nodes], float)
    n = len(x)
    c = x.mean(axis=0)
    rr = x - c
    mm = sum(float(v @ v) * np.eye(3) - np.outer(v, v) for v in rr)
    scale = max(float(np.trace(mm)), 1e-30)
    if n >= 3 and np.linalg.matrix_rank(mm, tol=1e-9 * scale) == 3:
        inv = np.linalg.inv(mm)
        b = [inv @ _skew(v) for v in rr]                       # theta = sum b_i u_i
    else:
        b = [np.zeros((3, 3)) for _ in rr]                    # on a line: the mean only
    d = np.asarray(m.xyz[r.centre - 1], float) - c
    out = []
    for k in range(3):
        if str(k + 1) not in r.cm:
            continue
        row = np.eye(3)[k] / n
        terms = []
        for j, bi in zip(r.nodes, b):
            a = row - (_skew(d) @ bi)[k]                     # u_ref = mean u + theta x d = mean u - [d]x theta
            terms += [(int(j), q + 1, float(a[q])) for q in range(3) if abs(a[q]) > 1e-12]
        out.append((k + 1, terms))
    if any(str(k) in r.cm for k in (4, 5, 6)):
        for k in range(3):
            if str(k + 4) not in r.cm:
                continue
            terms = [(int(j), q + 1, float(bi[k, q])) for j, bi in zip(r.nodes, b) for q in range(3)
                     if abs(bi[k, q]) > 1e-12]
            if terms:
                out.append((k + 4, terms))
    return out


def _skew(v: np.ndarray) -> np.ndarray:
    return np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]], float)


def _f16(v: float) -> str:
    s = f"{float(v):.9E}".replace("E", "e")
    m, e = s.split("e")
    return f"{m}E{int(e):+03d}"[:16].rjust(16)


def _fld(v) -> str:
    if v is None or v == "":
        return " " * 8
    if isinstance(v, (float, np.floating)):
        return _f8(v).rjust(8)
    return str(v).rjust(8)


def _card(name: str, fields: list) -> list[str]:
    """A small-field card, 8 fields a line, continued with blank-name continuation lines."""
    out = []
    line = name.ljust(8)
    n = 0
    for f in fields:
        if n == 8:
            out.append(line)
            line = " " * 8
            n = 0
        line += _fld(f)
        n += 1
    out.append(line.rstrip())
    return out


def _bulk(m: Model) -> tuple[list[str], dict]:
    """The bulk data every Nastran deck of the model shares, and the ids it gave."""
    L: list[str] = []
    for mid, mat in enumerate(m.materials(), 1):
        L += [f"$ material {mat['name']} ({UNITS})"]
        L += _card("MAT1", [mid, mat["E"], None, mat["nu"], mat["rho"]])
    for pid in sorted(m.props):
        p = m.props[pid]
        L.append(f"$ property {pid}: {p.get('label', '')}")
        if p["kind"] == "PSHELL":
            mid = m.mid_of(pid)
            L += _card("PSHELL", [pid, mid, float(p["t"]), mid, None, mid])
        elif p["kind"] == "PSOLID":
            L += _card("PSOLID", [pid, m.mid_of(pid)])
        elif p["kind"] == "PBUSH":
            k = p["k"]
            L += _card("PBUSH", [pid, "K", *[float(k[f"K{i}"]) for i in range(1, 7)]])
    for cid in sorted(m.coords):
        o, x, y = m.coords[cid]
        z = np.cross(x, y)
        a, b, c = o, o + z, o + x
        L += _card("CORD2R", [cid, 0, *[float(v) for v in a], *[float(v) for v in b], *[float(v) for v in c]])
    L.append("$ nodes")
    for i, p in enumerate(m.xyz, 1):
        L.append(f"GRID*   {i:>16d}{'':16s}{_f16(p[0])}{_f16(p[1])}")
        L.append(f"*       {_f16(p[2])}")
    eid = 0
    ids: dict = {"blocks": [], "rigids": [], "bushes": []}
    for b in m.blocks:
        L.append(f"$ {b.body}: {len(b.conn)} {b.kind}")
        first = eid + 1
        for k, conn in enumerate(b.conn):
            eid += 1
            if b.kind == "CQUAD4":
                z = float(b.zoffs[k]) if b.zoffs is not None else 0.0
                L += _card("CQUAD4", [eid, b.pid, *map(int, conn), None, z if z else None])
            elif b.kind == "CTRIA3":
                z = float(b.zoffs[k]) if b.zoffs is not None else 0.0
                L += _card("CTRIA3", [eid, b.pid, *map(int, conn), None, z if z else None])
            else:
                L += _card(b.kind, [eid, b.pid, *map(int, conn)])
        ids["blocks"].append((first, eid))
    L.append("$ spiders")
    for r in m.rigids:
        eid += 1
        ids["rigids"].append(eid)
        L.append(f"$ {r.name}")
        if r.kind == "RBE2":
            L += _card("RBE2", [eid, r.centre, r.cm, *map(int, r.nodes)])
        else:
            L += _card("RBE3", [eid, None, r.centre, r.cm, 1.0, "123", *map(int, r.nodes)])
    L.append("$ bolts: zero-length CBUSH, element axes = CID (x along the bolt)")
    for bu in m.bushes:
        eid += 1
        ids["bushes"].append(eid)
        L.append(f"$ {bu.name}")
        L += _card("CBUSH", [eid, bu.pid, bu.ga, bu.gb, None, None, None, bu.cid])
    if m.spc:
        L.append("$ constraints")
        by: dict[str, list[int]] = {}
        for n, d in sorted(m.spc.items()):
            by.setdefault(d, []).append(n)
        for d, ns in sorted(by.items()):
            L += _card("SPC1", [1, d, *ns])
    return L, ids


def _header(m: Model, what: str, notes: list[str]) -> list[str]:
    out = [f"$ {m.title}", f"$ {what}", f"$ units: {UNITS}"]
    out += [f"$ {s}" for n in (m.notes + notes) for s in _wrap(n)]
    return out


def _wrap(text: str, width: int = 70) -> list[str]:
    words, line, out = text.split(), "", []
    for w in words:
        if len(line) + len(w) + 1 > width:
            out.append(line)
            line = w
        else:
            line = (line + " " + w).strip()
    if line:
        out.append(line)
    return out


def write_sol101(path: Path | str, m: Model, notes: list[str] = ()) -> dict:
    """SOL 101: one SUBCASE per gravity axis (GRAV, 1 g along it), SPC 1, displacements, SPC forces, element forces
    (the CBUSH forces and moments, in their bolt axes)."""
    bulk, ids = _bulk(m)
    L = _header(m, "SOL 101 linear static: 1 g GRAV along each axis, one subcase each", list(notes))
    L += ["SOL 101", "CEND", f"TITLE = {m.title[:60]}", "ECHO = NONE", "DISPLACEMENT(PLOT) = ALL",
          "SPCFORCES(PRINT,PLOT) = ALL", "FORCE(PLOT) = ALL", "STRESS(PLOT) = ALL", *_spc_request(m)]
    for i, (label, _v) in enumerate(m.grav, 1):
        L += [f"SUBCASE {i}", f"  LABEL = {label}", f"  LOAD = {10 + i}"]
    L += ["BEGIN BULK", *PARAMS]
    for i, (_label, v) in enumerate(m.grav, 1):
        # NOTE-spec12: each subcase's LOAD combination (scale 1.0) of its GRAV, so a user adds loads to a case there
        L += _card("LOAD", [10 + i, 1.0, 1.0, 100 + i])
        L += _card("GRAV", [100 + i, None, float(m.g), *[float(a) for a in v]])
    L += bulk + ["ENDDATA"]
    Path(path).write_text("\n".join(L) + "\n")
    return {"subcases": len(m.grav), **_sizes(m)}


def write_sol103(path: Path | str, m: Model, notes: list[str] = (), modes: int = MODES,
                 fmax: float | None = None) -> dict:
    """SOL 103 normal modes: EIGRL for the first `modes` (below `fmax` Hz when given), effective mass printed."""
    bulk, _ids = _bulk(m)
    upto = f" up to {fmax:g} Hz" if fmax else ""
    L = _header(m, f"SOL 103 normal modes: the first {modes}{upto} (EIGRL, Lanczos)", list(notes))
    L += ["SOL 103", "CEND", f"TITLE = {m.title[:60]}", "ECHO = NONE", "METHOD = 100", *_spc_request(m),
          "DISPLACEMENT(PLOT) = ALL", "MEFFMASS(PRINT) = YES", "BEGIN BULK", *PARAMS]
    L += _card("EIGRL", [100, None, float(fmax) if fmax else None, modes])
    L += bulk + ["ENDDATA"]
    Path(path).write_text("\n".join(L) + "\n")
    return {"modes": modes, "fmax_hz": fmax, **_sizes(m)}


#: the PARAMs a Nastran user expects: op2 results, singular DOFs held (a shell's drilling turn, a solid node's
#: rotations), the mass and its centre printed about the origin
PARAMS = ["PARAM,POST,-1", "PARAM,AUTOSPC,YES", "PARAM,GRDPNT,0"]


def _spc_request(m: Model) -> list[str]:
    """SPC = 1 only when the model holds supports: a free model's deck names no SPC set it lacks (a fatal error)."""
    return ["SPC = 1"] if m.spc else []


def _sizes(m: Model) -> dict:
    return {"nodes": len(m.xyz), "elements": m.count()}


# ---------------------------------------------------------------------------------------- CalculiX and Abaqus

_CCX = {"CQUAD4": "S4", "CTRIA3": "S3", "CHEXA": "C3D8I", "CPENTA": "C3D6", "CTETRA": "C3D4"}


def _r(v: float) -> str:
    """A real CalculIX reads as a real: always with a point or an exponent (a bare 200000 on a *SPRING line is
    read as a DOF line: "*SPRING card without data")."""
    s = f"{float(v):.9g}"
    if "." in s or "n" in s:
        return s
    if "e" in s:
        a, b = s.split("e")
        return f"{a}.e{b}"
    return s + "."


def _lines(ids, per: int = 16) -> list[str]:
    ids = [int(i) for i in ids]
    return [", ".join(str(i) for i in ids[k:k + per]) for k in range(0, len(ids), per)]


def write_inp(path: Path | str, m: Model, *, analysis: str, dialect: str = "calculix", free: bool = False,
              modes: int = MODES, notes: list[str] = (), fmax: float | None = None) -> dict:
    """A CalculiX (or Abaqus, dialect="abaqus") deck of the model: analysis "static" (one *STATIC step per gravity
    axis) or "modal" (*FREQUENCY). free=True: no constraint (a free-free modal check: six rigid modes, no more)."""
    abq = dialect == "abaqus"
    L = [f"** {m.title}", f"** {analysis} ({dialect}); units {UNITS}"]
    L += [f"** {s}" for n in (m.notes + list(notes)) for s in _wrap(n)]
    L.append("*NODE, NSET=NALL")
    for i, p in enumerate(m.xyz, 1):
        L.append(f"{i}, {p[0]:.9g}, {p[1]:.9g}, {p[2]:.9g}")
    next_node = len(m.xyz) + 1
    eid = 0
    sections: list[str] = []
    elsets: list[str] = []
    said: list[str] = []
    for bi, b in enumerate(m.blocks):
        conn = b.conn
        if b.kind == "CPYRAM" and not abq:
            conn = np.vstack([conn[:, [0, 1, 2, 4]], conn[:, [0, 2, 3, 4]]])
            kind = "C3D4"
            said.append(f"{len(b.conn)} pyramids written as two C3D4 each (CalculiX has no pyramid)")
        else:
            kind = "C3D5" if b.kind == "CPYRAM" else _CCX[b.kind]
        if b.kind in SHELL_KINDS:
            z = b.zoffs if b.zoffs is not None else np.zeros(len(conn))
            t = float(m.props[b.pid]["t"])
            groups: dict[float, list[int]] = {}
            for k in range(len(conn)):
                groups.setdefault(round(-float(z[k]) / t, 6) if t else 0.0, []).append(k)
            for g, (off, ks) in enumerate(sorted(groups.items())):
                name = f"E{bi + 1}_{g + 1}"
                elsets.append(name)
                L.append(f"*ELEMENT, TYPE={kind}, ELSET={name}")
                for k in ks:
                    eid += 1
                    L.append(f"{eid}, " + ", ".join(str(int(n)) for n in conn[k]))
                sections += [f"*SHELL SECTION, ELSET={name}, MATERIAL=M{m.mid_of(b.pid)}"
                             + (f", OFFSET={off:.6g}" if off else ""),
                             _r(t)]
        else:
            name = f"E{bi + 1}"
            elsets.append(name)
            L.append(f"*ELEMENT, TYPE={kind}, ELSET={name}")
            for c in conn:
                eid += 1
                L.append(f"{eid}, " + ", ".join(str(int(n)) for n in c))
            sections += [f"*SOLID SECTION, ELSET={name}, MATERIAL=M{m.mid_of(b.pid)}"]
    L.append("*ELSET, ELSET=EALL")
    L += [", ".join(elsets[k:k + 8]) for k in range(0, len(elsets), 8)]
    for mid, mat in enumerate(m.materials(), 1):
        L += [f"*MATERIAL, NAME=M{mid}", "*ELASTIC", f"{_r(mat['E'])}, {_r(mat['nu'])}", "*DENSITY", _r(mat["rho"])]
    L += sections
    # spiders
    rot: dict[int, int] = {}
    in_elements = {int(x) for bl in m.blocks for x in np.unique(bl.conn)}
    shell_nodes = {int(x) for bl in m.blocks if bl.kind in ("CQUAD4", "CTRIA3") for x in np.unique(bl.conn)}
    for k, r in enumerate(m.rigids, 1):
        L.append(f"*NSET, NSET=SP{k}")
        L += _lines(r.nodes)
        if abq:
            L += [f"*SURFACE, TYPE=NODE, NAME=SPS{k}", f"SP{k}, 1.",
                  f"*COUPLING, CONSTRAINT NAME=C{k}, REF NODE={r.centre}, SURFACE=SPS{k}"]
            L += (["*KINEMATIC", "1, 3" if r.cm == "123" else "1, 6"] if r.kind == "RBE2" else
                  ["*DISTRIBUTING", "1, 6"])
        elif r.kind == "RBE2":
            rn = rot.get(r.centre)
            if rn is None:
                rn = next_node
                next_node += 1
                rot[r.centre] = rn
                L += ["*NODE, NSET=NROT", f"{rn}, " + ", ".join(f"{v:.9g}" for v in m.xyz[r.centre - 1])]
            L.append(f"*RIGID BODY, NSET=SP{k}, REF NODE={r.centre}, ROT NODE={rn}")
        else:
            # RBE3 in CalculiX: the reference node follows the least-squares rigid motion of its nodes (equations)
            eqs = _rbe3_equations(m, r)
            if r.centre in shell_nodes and any(d > 3 for d, _t in eqs):
                # measured (CalculiX 2.21, a shell strip held at one edge): a shell node's rotation is carried by
                # neither *EQUATION nor *RIGID BODY - only *BOUNDARY reaches it; the tie keeps its translations
                eqs = [(d, t) for d, t in eqs if d <= 3]
                if "CalculiX cannot tie" not in " ".join(said):
                    said.append("CalculiX cannot tie a shell node's rotation (only its translations): a shell edge "
                                "bonded edge-on to a face hinges there in this deck - the Nastran and Abaqus decks "
                                "carry it")
            tr_ref = r.centre
            for dof, terms in eqs:
                cells = [f"{int(j)}, {d}, {_r(c)}" for j, d, c in terms]
                ref = f"{tr_ref}, {dof}"
                if dof > 3 and r.centre not in in_elements:
                    # a free reference node has no rotations in CalculiX: they live on a ROT node's translations
                    rn = rot.get(r.centre)
                    if rn is None:
                        rn = next_node
                        next_node += 1
                        rot[r.centre] = rn
                        L += ["*NODE, NSET=NROT", f"{rn}, " + ", ".join(f"{v:.9g}" for v in m.xyz[r.centre - 1])]
                    ref = f"{rn}, {dof - 3}"
                L += ["*EQUATION", f"{len(cells) + 1}", f"{ref}, -1."]
                L += [", ".join(cells[i:i + 4]) for i in range(0, len(cells), 4)]
            if "RBE3 in CalculiX" not in " ".join(said):
                said.append("RBE3 in CalculiX: equations - the reference node takes the least-squares rigid motion "
                            "of its nodes (translations, and rotations where it is a shell node)")
    # bushes
    orients: set[str] = set()
    for k, bu in enumerate(m.bushes, 1):
        _o, x, y = m.coords[bu.cid]
        orient = f"OB{bu.cid}"
        if orient not in orients:
            orients.add(orient)
            L += [f"*ORIENTATION, NAME={orient}, SYSTEM=RECTANGULAR", ", ".join(f"{v:.9g}" for v in (*x, *y))]
        kk = m.props[bu.pid]["k"]
        if abq:
            eid += 1
            L += [f"*ELEMENT, TYPE=CONN3D2, ELSET=B{k}", f"{eid}, {bu.ga}, {bu.gb}",
                  f"*CONNECTOR SECTION, ELSET=B{k}, BEHAVIOR=BB{k}", "BUSHING", orient,
                  f"*CONNECTOR BEHAVIOR, NAME=BB{k}"]
            for i in range(1, 7):
                L += [f"*CONNECTOR ELASTICITY, COMPONENT={i}", _r(kk[f"K{i}"])]
            continue
        ra, rb = rot.get(bu.ga), rot.get(bu.gb)
        pairs = [(bu.ga, bu.gb, i, float(kk[f"K{i}"])) for i in (1, 2, 3)]
        if ra and rb:
            pairs += [(ra, rb, i - 3, float(kk[f"K{i}"])) for i in (4, 5, 6)]
        for a, b, dof, kv in pairs:
            eid += 1
            L += [f"*ELEMENT, TYPE=SPRING2, ELSET=B{eid}", f"{eid}, {a}, {b}",
                  f"*SPRING, ELSET=B{eid}, ORIENTATION={orient}", f"{dof}, {dof}", _r(kv)]
    # constraints
    if m.spc and not free and abq:
        L.append("*NSET, NSET=NSPC")
        L += _lines(sorted(m.spc))
        L.append("*BOUNDARY")
        for n, d in sorted(m.spc.items()):
            for c in sorted({int(c) for c in d if c in "123456"}):
                L.append(f"{n}, {c}, {c}")
    elif m.spc and not free:
        # CalculiX 2.21 reports no reaction at a node held only through a *RIGID BODY (its REF / ROT node): each held
        # DOF is grounded through a GROUND_K spring to a node of its own fixed there, and those nodes' reactions are
        # the support's - the whole load, none applied at a held node
        ground, ground_m, bl = [], [], ["*BOUNDARY"]
        for n, d in sorted(m.spc.items()):
            for c in sorted({int(c) for c in d if c in "123456"}):
                a = n if c <= 3 else rot.get(n)
                if a is None:
                    continue
                g = next_node
                next_node += 1
                (ground if c <= 3 else ground_m).append(g)
                dof = c if c <= 3 else c - 3
                eid += 1
                L += ["*NODE, NSET=NGROUND", f"{g}, " + ", ".join(f"{v:.9g}" for v in m.xyz[n - 1]),
                      f"*ELEMENT, TYPE=SPRING2, ELSET=G{eid}", f"{eid}, {a}, {g}",
                      f"*SPRING, ELSET=G{eid}", f"{dof}, {dof}", _r(GROUND_K)]
                bl.append(f"{g}, 1, 3")
        L.append("*NSET, NSET=NSPC")
        L += _lines(ground)
        if ground_m:
            L.append("*NSET, NSET=NSPCM")
            L += _lines(ground_m)
        L += bl
        said.append(f"each held DOF grounded through a {GROUND_K:.0e} N/mm spring (CalculiX reports no reaction at "
                    "a rigid body's reference node)")
    if analysis == "static":
        for i, (label, v) in enumerate(m.grav, 1):
            L += [f"** step {i}: {label}", "*STEP", "*STATIC", "*DLOAD" + (", OP=NEW" if i > 1 else ""),
                  f"EALL, GRAV, {_r(m.g)}, {_r(v[0])}, {_r(v[1])}, {_r(v[2])}",
                  "*NODE PRINT, NSET=NSPC, TOTALS=ONLY", "RF"]
            if not abq and "*NSET, NSET=NSPCM" in L:
                L += ["*NODE PRINT, NSET=NSPCM, TOTALS=ONLY", "RF"]
            L += ["*NODE FILE", "U"] if not abq else ["*OUTPUT, FIELD", "*NODE OUTPUT", "U, RF"]
            L.append("*END STEP")
    else:
        L += ["*STEP", "*FREQUENCY" + (", EIGENSOLVER=LANCZOS" if abq else ""),
              f"{modes}" + (", -1." if free and not abq else f", 0., {_r(fmax)}" if fmax and not abq
                             else f", , {_r(fmax)}" if fmax else "")]
        L += ["*NODE FILE", "U"] if not abq else ["*OUTPUT, FIELD", "*NODE OUTPUT", "U"]
        L.append("*END STEP")
    Path(path).write_text("\n".join(L) + "\n")
    return {"dialect": dialect, "analysis": analysis, "free": free, "nodes": next_node - 1, "said": said}


__all__ = ["ALUMINIUM", "G_MM_S2", "MATERIALS", "MODES", "UNITS", "Block", "Bush", "Model", "Rigid", "solid_volumes",
           "write_inp", "write_sol101", "write_sol103"]
