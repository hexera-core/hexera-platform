# Responsibility: CHECK an analysis model and its decks before anyone runs them: its mass against the CAD's volume
# x density, that every node is held (one connected model, every spider spanning a plane, no orphan node), that the
# Nastran decks read back card by card (every grid, property and coordinate system they cite is there), and - when
# CalculiX is installed - run its CalculiX decks: the free-free modes (exactly six rigid ones: no mechanism), the
# constrained modes, and the gravity reactions against the weight on every axis.
# Boundaries: reads the model and the deck files; runs ccx as a child process in the deck folder; writes nothing
# else.
# Collaborates with: engines/model_deck.py, engines/model_build.py.
"""MODEL CHECKS."""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np

from meshpipeline.engines import model_deck as md
from meshpipeline.settings.env import optional_env

#: a mode under this frequency (Hz) is a rigid-body mode
RIGID_HZ = 1.0


def connectivity(m: md.Model) -> dict:
    """Connected parts of the model through elements, spiders and bushes; nodes in nothing."""
    n = len(m.xyz)
    parent = np.arange(n + 1)

    def root(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def join(a: int, b: int) -> None:
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    used = np.zeros(n + 1, bool)
    for b in m.blocks:
        c = b.conn
        used[c.ravel()] = True
        for k in range(1, c.shape[1]):
            for a, bb in zip(c[:, 0], c[:, k], strict=True):
                join(int(a), int(bb))
    for r in m.rigids:
        used[r.centre] = True
        used[r.nodes] = True
        for x in r.nodes:
            join(int(r.centre), int(x))
    for bu in m.bushes:
        used[[bu.ga, bu.gb]] = True
        join(bu.ga, bu.gb)
    roots = {root(i) for i in range(1, n + 1) if used[i]}
    held = {root(i) for i in m.spc}
    return {"parts": len(roots), "parts_without_spc": len(roots - held) if m.spc else len(roots),
            "orphan_nodes": int((~used[1:]).sum())}


def spiders(m: md.Model) -> dict:
    """Every spider's nodes span a plane (a line of nodes cannot hold a rotation about itself)."""
    x = m.nodes
    flat = []
    for r in m.rigids:
        p = x[r.nodes - 1]
        c = p - p.mean(axis=0)
        s = np.linalg.svd(c, compute_uv=False) if len(p) >= 3 else np.zeros(3)
        if len(p) < 3 or s[1] <= 1e-6 * max(s[0], 1e-12):
            flat.append(r.name)
    sizes = [len(r.nodes) for r in m.rigids]
    return {"spiders": len(m.rigids), "on_a_line": flat, "nodes_min": min(sizes, default=0),
            "nodes_median": float(np.median(sizes)) if sizes else 0.0, "nodes_max": max(sizes, default=0)}


def solid_signs(m: md.Model) -> int:
    """Solid elements with a volume of zero or less."""
    bad = 0
    for i, v in m.element_volumes().items():
        if m.blocks[i].kind in md.SOLID_KINDS:
            bad += int((v <= 0).sum())
    return bad


def read_bdf(path: Path | str) -> dict:
    """The deck read back card by card (small field, GRID* large field): counts, and every grid / property /
    coordinate system an element, spider, bush or constraint cites is defined - and (NOTE-spec12) every material a
    property names, every GRAV a LOAD combines, and every SPC / LOAD / METHOD set the case control selects."""
    cards: list[list[str]] = []
    cur: list[str] | None = None
    bulk = False
    asked: dict[str, set[int]] = {"SPC": set(), "LOAD": set(), "METHOD": set()}
    with open(path) as fh:
        for raw in fh:
            line = raw.rstrip("\n")
            if not bulk:
                bulk = line.startswith("BEGIN BULK")
                key, eq, val = line.partition("=")
                if eq and key.strip().upper() in asked and val.strip().isdigit():
                    asked[key.strip().upper()].add(int(val))
                continue
            if not line or line.startswith("$") or line.startswith("ENDDATA"):
                continue
            if line.startswith("*"):
                cur += [line[8:24].strip()]
                continue
            if line.startswith(" " * 8) and cur is not None:
                cur += [line[k:k + 8].strip() for k in range(8, len(line), 8)]
                continue
            name = line[:8].strip()
            if "," in line:
                cur = [x.strip() for x in line.split(",")]
            elif name.endswith("*"):
                cur = [name[:-1], line[8:24].strip(), line[24:40].strip(), line[40:56].strip(), line[56:72].strip()]
            else:
                cur = [name] + [line[k:k + 8].strip() for k in range(8, len(line), 8)]
            cards.append(cur)
    count: dict[str, int] = {}
    grids, pids, cids, mids, sets = set(), set(), {0}, set(), {"SPC": set(), "LOAD": set(), "METHOD": set()}
    grav = set()
    for c in cards:
        count[c[0]] = count.get(c[0], 0) + 1
        if c[0] == "GRID":
            grids.add(int(c[1]))
        elif c[0] in ("PSHELL", "PSOLID", "PBUSH"):
            pids.add(int(c[1]))
        elif c[0] == "CORD2R":
            cids.add(int(c[1]))
        elif c[0] == "MAT1":
            mids.add(int(c[1]))
        elif c[0] in ("SPC1", "SPC"):
            sets["SPC"].add(int(c[1]))
        elif c[0] in ("LOAD", "GRAV", "FORCE", "PLOAD4"):
            sets["LOAD"].add(int(c[1]))
            if c[0] == "GRAV":
                grav.add(int(c[1]))
        elif c[0] in ("EIGRL", "EIGR"):
            sets["METHOD"].add(int(c[1]))
    missing = {"grids": 0, "pids": 0, "cids": 0, "mids": 0, "loads": 0, "sets": 0}
    for c in cards:
        if c[0] == "PSHELL":
            missing["mids"] += sum(int(int(x) not in mids) for x in (c[2], *(c[4:5] if len(c) > 4 else []),
                                                                   *(c[6:7] if len(c) > 6 else [])) if x)
        elif c[0] == "PSOLID":
            missing["mids"] += int(int(c[2]) not in mids)
        elif c[0] == "LOAD":
            missing["loads"] += sum(int(int(x) not in grav and int(x) not in sets["LOAD"])
                                    for x in c[4::2] if x)
    missing["sets"] = sum(int(n not in sets[k]) for k, ns in asked.items() for n in ns)
    k_nodes = {"CQUAD4": 4, "CTRIA3": 3, "CHEXA": 8, "CPENTA": 6, "CTETRA": 4, "CPYRAM": 5}
    for c in cards:
        if c[0] in k_nodes:
            missing["pids"] += int(int(c[2]) not in pids)
            missing["grids"] += sum(int(int(g) not in grids) for g in c[3:3 + k_nodes[c[0]]])
        elif c[0] == "RBE2":
            missing["grids"] += sum(int(int(g) not in grids) for g in [c[2]] + [x for x in c[4:] if x])
        elif c[0] == "RBE3":
            missing["grids"] += sum(int(int(g) not in grids) for g in [c[3]] + [x for x in c[7:] if x])
        elif c[0] == "CBUSH":
            missing["pids"] += int(int(c[2]) not in pids)
            missing["grids"] += int(int(c[3]) not in grids) + int(int(c[4]) not in grids)
            missing["cids"] += int(int(c[8] or 0) not in cids)
        elif c[0] == "SPC1":
            missing["grids"] += sum(int(int(g) not in grids) for g in c[3:] if g)
    return {"cards": count, "missing": missing}


# ---------------------------------------------------------------------------------------------------- CalculiX

#: the CalculiX binary and its threads (declared in settings/inventory: CCX_BIN, CCX_THREADS)
CCX_BIN: str = optional_env("CCX_BIN", "")
try:
    CCX_THREADS: int = max(1, int(optional_env("CCX_THREADS", "2") or "2"))
except ValueError:
    CCX_THREADS = 2

def ccx_path() -> str | None:
    """The CalculiX binary: CCX_BIN (settings/inventory), else ccx on the PATH."""
    p = CCX_BIN
    if p and Path(p).exists():
        return p
    return shutil.which("ccx")


def run_ccx(inp: Path | str, *, timeout_s: float = 3600.0) -> dict:
    inp = Path(inp)
    exe = ccx_path()
    if exe is None:
        return {"ran": False, "why": "CalculiX (ccx) is not installed here"}
    t0 = time.time()
    # (ccx inherits this process's environment as it is; only its thread count is set, on its own command line)
    cmd = [exe, "-i", inp.stem]
    if shutil.which("env"):
        cmd = ["env", f"OMP_NUM_THREADS={CCX_THREADS}", *cmd]
    try:
        p = subprocess.run(cmd, cwd=inp.parent, capture_output=True, text=True, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return {"ran": False, "why": f"ccx ran past {timeout_s:.0f} s"}
    out = (p.stdout or "") + (p.stderr or "")
    dat = inp.with_suffix(".dat")
    rec = {"ran": True, "seconds": round(time.time() - t0, 1), "returncode": p.returncode,
           "errors": [ln.strip() for ln in out.splitlines() if "*ERROR" in ln][:10],
           "warnings": len([ln for ln in out.splitlines() if "*WARNING" in ln])}
    if dat.exists():
        rec.update(parse_dat(dat.read_text(errors="replace")))
    return rec


_NUM = r"[-+]?\d*\.?\d+(?:[eEdD][-+]?\d+)?"


def parse_dat(text: str) -> dict:
    """Frequencies (Hz), effective modal mass totals and the totals of reaction forces per step from a .dat."""
    out: dict = {}
    m = re.search(r"E I G E N V A L U E   O U T P U T(.*?)(?:P A R T I C I P|\Z)", text, re.S)
    if m:
        hz = []
        for ln in m.group(1).splitlines():
            f = re.findall(_NUM, ln)
            if len(f) >= 5 and re.match(r"\s*\d+\s", ln):
                hz.append(float(f[3]))
        out["frequencies_hz"] = hz
    m = re.search(r"E F F E C T I V E   M O D A L   M A S S(.*?)(?:\n\s*\n\s*\n|\Z)", text, re.S)
    if m:
        tot = re.search(r"TOTAL\s+(" + _NUM + r")\s+(" + _NUM + r")\s+(" + _NUM + r")", m.group(1))
        if tot:
            out["effective_mass_t"] = [float(tot.group(k)) for k in (1, 2, 3)]
    m2 = re.search(r"T O T A L   E F F E C T I V E   M A S S(.*?)(?:\n\s*\n\s*\n|\Z)", text, re.S)
    if m2:
        vals = re.findall(_NUM, m2.group(1))
        if len(vals) >= 3:
            out["total_effective_mass_t"] = [float(v) for v in vals[:3]]
    rf = re.findall(r"total force \(fx,fy,fz\) for set NSPC and time\s+(" + _NUM + r")\s*\n\s*\n?\s*(" + _NUM
                    + r")\s+(" + _NUM + r")\s+(" + _NUM + r")", text)
    if rf:
        out["reactions_n"] = [[float(r[1]), float(r[2]), float(r[3])] for r in rf]
    rm = re.findall(r"total force \(fx,fy,fz\) for set NSPCM and time\s+(" + _NUM + r")\s*\n\s*\n?\s*(" + _NUM
                    + r")\s+(" + _NUM + r")\s+(" + _NUM + r")", text)
    if rm:
        out["reaction_moments_nmm"] = [[float(r[1]), float(r[2]), float(r[3])] for r in rm]
    return out


# --------------------------------------------------------------------------------------------------- the checks

def check(m: md.Model, rec: dict, decks: dict, out: Path | str, *, run: bool = True) -> dict:
    """Every check on the model and its decks; CalculiX runs when installed and `run`."""
    out = Path(out)
    rho = float(m.material["rho"])
    mass = m.mass()
    # (each body's own material when the build gave them: rec cad_mass_t / filled_mass_t)
    cad = float(rec["cad_mass_t"]) if rec.get("cad_mass_t") else float(rec.get("cad_volume_mm3") or 0.0) * rho
    filled = (float(rec["filled_mass_t"]) if rec.get("filled_mass_t") is not None
              else float(rec.get("filled_cross_holes_mm3") or 0.0) * rho)
    res: dict = {"mass_t": mass, "mass_kg": mass * 1000.0, "cad_mass_t": cad,
                 "mass_vs_cad": (mass - cad) / cad if cad else None,
                 "mass_vs_cad_less_filled_holes": (mass - filled - cad) / cad if cad else None,
                 "connectivity": connectivity(m), "spiders": spiders(m), "solids_not_positive": solid_signs(m)}
    for key in ("nastran_sol101", "nastran_sol103"):
        if key in decks:
            res[key] = read_bdf(out / decks[key]["file"])
    if not run:
        return res
    weight = mass * m.g
    if "calculix_free_free" in decks:
        r = run_ccx(out / decks["calculix_free_free"]["file"])
        hz = r.get("frequencies_hz") or []
        r["rigid_modes"] = int(sum(abs(f) < RIGID_HZ for f in hz))
        r["first_elastic_hz"] = [round(f, 3) for f in hz if abs(f) >= RIGID_HZ][:6]
        res["ccx_free_free"] = r
    if "calculix_modal" in decks:
        r = run_ccx(out / decks["calculix_modal"]["file"])
        r["modes_under_rigid_hz"] = int(sum(abs(f) < RIGID_HZ for f in r.get("frequencies_hz") or []))
        res["ccx_modal"] = r
    if "calculix_static" in decks:
        r = run_ccx(out / decks["calculix_static"]["file"])
        rf = r.get("reactions_n") or []
        r["weight_n"] = weight
        r["reaction_vs_weight"] = [(-float(np.dot(f, v / np.linalg.norm(v))) - weight * np.linalg.norm(v)) / weight
                                   for f, (_lab, v) in zip(rf, m.grav, strict=False)]
        res["ccx_static"] = r
    return res


__all__ = ["RIGID_HZ", "ccx_path", "check", "connectivity", "parse_dat", "read_bdf", "run_ccx", "solid_signs",
           "spiders"]
