# Responsibility: gmsh as an FEA engine adapter: mesh the staged CAD solid exactly as the FEA plan (fea_plan.json) says - its base size, its zones as gmsh size fields, its lever settings - and write the deck, the quality record and the plan's rules as measured on the mesh.
# Boundaries: plan in, mesh out. It decides no size and pulls no lever (engines/fea_plan.py and engines/fea_ladder.py do); it runs inside the mesh runner, called by engines/gmsh/driver.main when the workspace holds a plan.
# Collaborates with: engines/fea_size_field.group_zones (the same zone groups the estimate read), engines/fea_checks.py (the rules measured), engines/gmsh/driver.py (deck writer, quality helpers), engines/gmsh/abaqus_deck.py.
"""THE PLAN, MESHED BY GMSH.

Each zone group becomes a Distance field (to its CAD faces, or to the edge two faces share for a
capped corner) and a Threshold on it: the group's size out to its reach, then growing at the
plan's rate to the base size. The smallest of them is the background field, and nothing else
sizes the mesh (no curvature sizing, no sizes carried in from points or boundaries), so the mesh
is the plan's. A fixed seed, the curves and surfaces on one thread (the surfaces of a part that can be split
in worker processes, MESH-23), and the volume filled by HXT on every core the job has (MESH-25: speed over
sameness, so the fill may differ slightly run to run; on one thread, MESH_GMSH_THREADS=1 in our tests, the
same plan gives the same mesh). Should HXT fail, Delaunay fills the same pass, as every pass was filled before.

Face_k in the plan is the k-th CAD face (cad/fea_measure numbers them in OpenCASCADE's order),
which is gmsh's surface tag k for the staged solid, and Face_k in the deck.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from meshpipeline.engines import fea_mesh_config as FEA_MESH_CONFIG
from meshpipeline.engines.gmsh import fea_tiny as TINY

#: 3D algorithms the plan may name (gmsh's Mesh.Algorithm3D numbers).
ALGORITHMS_3D = {"delaunay": 1, "hxt": FEA_MESH_CONFIG.HXT_ALGORITHM_3D}


#: THE STEP THE FEA MESHER IS ON (engines/mesher_stage.py reads it for the live line; the runner's
#: watchdog counts a new step as progress). gmsh's own output is the progress inside its steps.
STAGE_FILE = "fea_stage.json"


def note_stage(ws: Path, key: str, label: str, *, n: int | None = None, of: int | None = None,
               unit: str = "") -> None:
    """The mesher's step for the live line (engines/mesher_stage); `n` of `of` `unit` a count that moves
    within the step (LAD-fea-18: fTetWild's improvement rounds)."""
    import time
    step: dict = {"key": key, "label": label, "at": round(time.time(), 1)}
    if n is not None:
        step.update(n=int(n), **({"of": int(of)} if of else {}), **({"unit": unit} if unit else {}))
    try:
        (Path(ws) / STAGE_FILE).write_text(json.dumps(step))
    except OSError:
        pass
    # RUN-11: the same step, on the same clock, in the run's step log (a re-note of the step is no new step)
    from meshpipeline.engines import fea_times as TIMES
    TIMES.log(ws, key, label, at=step["at"])


class Ticker:
    """While the adapter's OWN Python steps run (the curved-element check, the quality measures, the
    solver files: plain loops that end, with no gmsh output), the step is re-noted every `every_s`
    seconds so the watchdog sees them working. Never ticks during a gmsh call: there gmsh's own
    output is the only sign of progress."""

    def __init__(self, ws: Path, every_s: float = 30.0):
        import threading
        self.ws, self.every_s = Path(ws), float(every_s)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._step: tuple[str, str] = ("", "")

    def start(self, key: str, label: str) -> None:
        import threading
        self.stop()
        self._step = (key, label)
        note_stage(self.ws, key, label)
        self._stop = threading.Event()

        def beat() -> None:
            while not self._stop.wait(self.every_s):
                note_stage(self.ws, *self._step)

        self._thread = threading.Thread(target=beat, name="fea-stage", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._thread is not None:
            self._stop.set()
            self._thread.join(timeout=5)
            self._thread = None


#: the mesher's threads when the plan names none: 0 = every core the job has (the curve and surface
#: meshing stay on one thread whatever this says - see mesh(); the surfaces use this many worker processes,
#: MESH-23; the HXT fill runs on this many threads, MESH-25)
DEFAULT_THREADS = 0
#: MESH-25: the 3D algorithm when the plan names none - HXT, on every core (the founder's decision, 13 Nov: speed
#: wins); should HXT fail, Delaunay fills the same pass (`mesh`)
DEFAULT_ALGORITHM_3D = "hxt"
#: MESH-25: the rule the fall-back cites
HXT_RULE = "MESH-25"
#: MESH-25: whether a pass whose fill failed is filled again with the other algorithm (off only in tests of other
#: rules, which count their own attempts)
SECOND_ATTEMPT = True


def mesh_threads(run: dict) -> int:
    """The mesher's thread count: the plan's `threads`, else DEFAULT_THREADS; 0 = every core the job has - and never
    more than determinism.MAX_GMSH_THREADS (MESH-25 / MESH-23: 32; 64 threads measured slower than 32)."""
    from meshpipeline.engines.determinism import MAX_GMSH_THREADS, gmsh_threads
    raw = (run or {}).get("threads")
    try:
        n = int(DEFAULT_THREADS if raw is None else raw)
    except (TypeError, ValueError):
        n = 1
    if n <= 0:
        # every core THE JOB HAS (its CPU quota), never the host's: Cloud Run's os.cpu_count() is the host's - or
        # MESH_GMSH_THREADS when set (1: our tests, the repeatable HXT fill)
        n = gmsh_threads()
    return max(1, min(n, MAX_GMSH_THREADS))


def algorithm_3d(run: dict) -> str:
    """The 3D algorithm: MESH-25's fall-back while it meshes the pass again, else the plan's `algorithm3d`, else
    DEFAULT_ALGORITHM_3D."""
    if _ALGO_3D[0]:
        return _ALGO_3D[0]
    name = str((run or {}).get("algorithm3d") or DEFAULT_ALGORITHM_3D).lower()
    return name if name in ALGORITHMS_3D else DEFAULT_ALGORITHM_3D


def apply_global_options(gmsh, run: dict) -> None:
    """The options every pass sets once, before any geometry: the job's cores, then `fea_mesh_config`'s
    fixed production options, then the 3D fill the plan names (the plan's `algorithm3d`, else HXT)."""
    # THE JOB'S CORES (Areen, 24 Oct; lab 24 Oct, 12 largest training parts run twice): gmsh's own
    # parallel work (the optimiser, the curving) on every core, while the curve and surface meshing stay
    # on ONE thread - their parallel versions are not repeatable (0/17 meshes the same twice at 8
    # threads; and 3 of 5 on 22 Oct). The surfaces still use every core: MESH-23 meshes them in worker
    # processes, the same mesh on any number (surface_mesh). MESH-25: the volume is filled by HXT on
    # every core (Mesh.MaxNumThreads3D), speed over sameness - the fill may differ slightly run to run;
    # on one thread (MESH_GMSH_THREADS=1, our tests) the mesh is the same to the byte.
    threads = mesh_threads(run)
    gmsh.option.setNumber("General.NumThreads", threads)
    gmsh.option.setNumber("Mesh.MaxNumThreads3D", threads)
    for key, value in FEA_MESH_CONFIG.fixed_options().items():
        gmsh.option.setNumber(key, value)
    gmsh.option.setNumber("Mesh.Algorithm3D", ALGORITHMS_3D.get(algorithm_3d(run), 1))


def apply_surface_switch(gmsh, run: dict) -> None:
    """Whether gmsh retries a stalled surface with another 2D algorithm, as `fea_mesh_config` has it."""
    gmsh.option.setNumber(
        "Mesh.AlgorithmSwitchOnFailure", FEA_MESH_CONFIG.algorithm_switch_on_failure(run.get("surface_switch"))
    )


#: MESH-25: the 3D algorithm a failed pass is filled again with (set by `mesh` around its second attempt)
_ALGO_3D: list[str | None] = [None]
#: MESH-25: whether the last build's size fields hold a size through a volume, and the algorithm it filled with
_VOLUME_SIZED = [False]
#: VER-mark35: the edges found through marks asked "along the edge" in the last size_fields (told in quality.json)
_MARK_EDGES: list[dict] = []
#: ...an edge is followed through every joint that turns by less than this (degrees; VER-mark33's EDGE_TURN, the
#: estimate's fea_size_field.MARK_EDGE_TURN), over at most this many CAD curves
MARK_EDGE_TURN = 30.0
MARK_EDGE_CURVES = 400
#: ...points sampled along a curve to find how near the mark it runs
MARK_EDGE_SAMPLES = 64
_FILLED: list[str | None] = [None]
#: what the last build applied of a returned STEP's mesh-size hints (engines/gmsh/staged_hints.py), or None:
#: written into quality.json as `mesh_hints` beside MESH-25's record
_HINTED: list[dict | None] = [None]
#: gmsh's MeshAdapt 2D algorithm (Mesh.Algorithm 1): the other way to mesh a surface, for the
#: surfaces a pass went wrong on (LAD-fea-6) - the default (Frontal-Delaunay) left them empty or bad
MESH_ADAPT = 1
#: at most this many invalid elements are traced back to the surfaces they touch
TRACE_BAD = 500
#: the line the driver reads the surfaces a failed pass went wrong on from (LAD-fea-6)
#: How exactly gmsh integrates 1/size along a curve to place its nodes (engines/fea_mesh_config.py).
LC_INTEGRATION_PRECISION = FEA_MESH_CONFIG.LC_INTEGRATION_PRECISION
BAD_SURFACES = "[GMSH-FEA] BAD SURFACES:"
#: The same surfaces as the CAD's face names (Face_k, or Part_k_Face_j for an assembly): what a
#: suspected CAD defect is held against (MESH-2).
BAD_FACES = "[GMSH-FEA] BAD FACES:"


#: Where a failed fill went wrong, as a file beside the mesh (the log's tail can lose the line under a
#: long traceback - fc_folding_chair, 24 Oct): the driver reads it after a pass that built nothing.
FAILURE_FILE = "fea_failure.json"


def note_failure(ws, surfaces, faces, exc=None) -> None:
    try:
        (Path(ws) / FAILURE_FILE).write_text(json.dumps({
            "bad_surfaces": sorted(int(s) for s in surfaces), "bad_faces": sorted(str(f) for f in faces),
            "error": str(exc or "")[:500]}))
    except OSError:
        pass


def interface_surfaces(gmsh, sidecar: dict, volume_tag: dict[int, int]) -> set[int]:
    """THE FUSED INTERFACES of a bonded assembly: every surface that bounds a piece two parts share (an
    overlap), or that lies between volumes of different parts - where the fuse joined parts."""
    owners: dict[int, set[int]] = {}
    for k, row in enumerate(sidecar.get("volumes") or []):
        if k in volume_tag:
            owners[int(volume_tag[k])] = {int(p) for p in row.get("parts") or []}
    out: set[int] = set()
    for _d, s in gmsh.model.getEntities(2):
        up = [int(v) for v in gmsh.model.getAdjacencies(2, s)[0]]
        parts = set().union(*(owners.get(v, set()) for v in up)) if up else set()
        if len(parts) > 1 or any(len(owners.get(v, set())) > 1 for v in up):
            out.add(int(s))
    return out


def face_names_of(tags, face_tags: dict[str, list[int]] | None) -> list[str]:
    """The CAD face names of gmsh surface `tags`: an assembly's by its sidecar, a single part's Face_k
    (gmsh numbers a single solid's faces in OpenCASCADE's order, as the measurement does)."""
    if face_tags:
        by_tag: dict[int, list[str]] = {}
        for name, ts in face_tags.items():
            for t in ts:
                by_tag.setdefault(int(t), []).append(str(name))
        return sorted({n for t in tags for n in by_tag.get(int(t), [])})
    return [f"Face_{int(t)}" for t in sorted({int(t) for t in tags})]
#: The line that says the 3D fill left whole volumes with no elements (gmsh only warns "No elements in
#: volume N" and goes on): the driver reads it, and an assembly's part is never delivered missing.
EMPTY_VOLUMES = "[GMSH-FEA] EMPTY VOLUMES:"


def empty_volumes(gmsh, vols) -> list[int]:
    """The volumes the 3D fill left with no element (gmsh warns and carries on)."""
    out = []
    for v in vols:
        _types, tags, _nodes = gmsh.model.mesh.getElements(3, int(v))
        if not sum(len(t) for t in tags):
            out.append(int(v))
    return out
#: Distance sampling per face, per direction (gmsh's "Sampling"): enough points that the spacing is
#: about half the group's size, within these bounds.
SAMPLING_MIN, SAMPLING_MAX = 20, 300
#: The most points one Distance field samples (faces x Sampling^2). gmsh samples every face of a
#: field at the one Sampling the field's largest face needs: a perforated plate's 1,467 hole and
#: plate faces at 300 x 300 came to 132M points and ran the mesh job out of memory before any
#: surface was meshed (fea0260). Past this, the faces are split into fields sampled at their own
#: size (the same sizes: the smallest of thresholds over parts is the threshold over the whole).
MAX_FIELD_POINTS = 2_000_000


def _tag(name: str) -> int | None:
    try:
        return int(str(name).rsplit("_", 1)[-1])
    except ValueError:
        return None


def _shared_curves(gmsh, a: int, b: int) -> list[int]:
    ca = {abs(t) for _d, t in gmsh.model.getBoundary([(2, a)], oriented=False)}
    cb = {abs(t) for _d, t in gmsh.model.getBoundary([(2, b)], oriented=False)}
    return sorted(ca & cb)


def edge_at(gmsh, tags: list[int], at: list[float]) -> list[int]:
    """VER-mark35: THE EDGE THROUGH A MARK - the CAD curves of the edge of faces `tags` that runs nearest the mark
    `at` ([x, y, z, radius], the model's units) and inside its radius, followed both ways through every joint that
    turns by less than MARK_EDGE_TURN degrees (a rim comes back to itself, a corner of the part ends it). A face's
    seam is no edge. [] when no edge of those faces runs through the mark."""
    import numpy as np

    p, r = np.asarray(at[:3], dtype=float), float(at[3])

    def ends(c: int):
        lo, hi = gmsh.model.getParametrizationBounds(1, c)
        return float(lo[0]), float(hi[0])

    def seam(c: int, t: int) -> bool:
        return sum(1 for _d, k in gmsh.model.getBoundary([(2, t)], oriented=True, combined=False) if abs(k) == c) > 1

    def gap(c: int, t: int) -> float:
        """How near the mark the curve runs (inf for a seam of its face, or a curve gmsh cannot evaluate)."""
        try:
            if seam(c, t):
                return float("inf")
            lo, hi = ends(c)
            u = np.linspace(lo, hi, MARK_EDGE_SAMPLES)
            q = np.asarray(gmsh.model.getValue(1, c, [float(v) for v in u]), dtype=float).reshape(-1, 3)
        except Exception:  # noqa: BLE001
            return float("inf")
        return float(np.linalg.norm(q - p, axis=1).min())

    best, start = float("inf"), 0
    seen: set[int] = set()
    for t in tags:
        for _d, c in gmsh.model.getBoundary([(2, t)], oriented=False, combined=False):
            c = abs(int(c))
            if c in seen:
                continue
            seen.add(c)
            d = gap(c, t)
            if d < best:
                best, start = d, c
    if not start or best > r:
        return []

    def leaving(c: int, v: int):
        """The curve's direction AT vertex v, pointing off the curve past v (None when it has none there)."""
        try:
            lo, hi = ends(c)
            at_v = np.asarray(gmsh.model.getValue(0, v, []), dtype=float)
            a, b = (np.asarray(gmsh.model.getValue(1, c, [u]), dtype=float) for u in (lo, hi))
            u, sign = (lo, -1.0) if np.linalg.norm(a - at_v) <= np.linalg.norm(b - at_v) else (hi, 1.0)
            d = sign * np.asarray(gmsh.model.getDerivative(1, c, [u]), dtype=float)[:3]
        except Exception:  # noqa: BLE001 - a curve gmsh cannot evaluate ends the edge
            return None
        n = float(np.linalg.norm(d))
        return None if n < 1e-14 else d / n

    took = [start]
    for _d, v0 in gmsh.model.getBoundary([(1, start)], oriented=False, combined=False):
        c, v = start, abs(int(v0))
        while len(took) < MARK_EDGE_CURVES:
            out = leaving(c, v)
            if out is None:
                break
            up, _down = gmsh.model.getAdjacencies(0, v)
            nxt, turn = 0, MARK_EDGE_TURN
            for k in (int(k) for k in up):
                back = None if k in took else leaving(k, v)
                if back is None:
                    continue
                ang = float(np.degrees(np.arccos(np.clip(float(-(back @ out)), -1.0, 1.0))))
                if ang < turn:
                    nxt, turn = k, ang
            if not nxt:
                break
            took.append(nxt)
            far = [abs(int(w)) for _dd, w in gmsh.model.getBoundary([(1, nxt)], oriented=False, combined=False)
                   if abs(int(w)) != v]
            if not far:
                break
            c, v = nxt, far[0]
    return sorted(set(took))


def _sampling(gmsh, tags: list[int], size: float) -> int:
    longest = 0.0
    for t in tags:
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(2, t)
        longest = max(longest, x1 - x0, y1 - y0, z1 - z0)
    n = math.ceil(longest / max(size / 2.0, 1e-12)) if longest > 0 else SAMPLING_MIN
    return int(min(SAMPLING_MAX, max(SAMPLING_MIN, n)))


def sampled_parts(gmsh, tags: list[int], size: float) -> list[tuple[list[int], int]]:
    """(faces, Sampling) for each Distance field a zone group's faces need: one field as before when
    it stays within MAX_FIELD_POINTS; else each face at its own Sampling, in fields of at most
    MAX_FIELD_POINTS points."""
    n = _sampling(gmsh, tags, size)
    if len(tags) * n * n <= MAX_FIELD_POINTS:
        return [(tags, n)]
    by: dict[int, list[int]] = {}
    for t in tags:
        by.setdefault(_sampling(gmsh, [t], size), []).append(t)
    out: list[tuple[list[int], int]] = []
    for k in sorted(by):
        per = max(1, MAX_FIELD_POINTS // (k * k))
        out.extend((by[k][i:i + per], k) for i in range(0, len(by[k]), per))
    return out


def _micro_place(m: dict) -> dict:
    """A micro detail as the delivery names it: where (its middle point, mm), what and how small."""
    pts = m.get("points_m") or [[0.0, 0.0, 0.0]]
    mid = pts[len(pts) // 2]
    return {"at_mm": [round(float(v) * 1000.0, 2) for v in mid], "kind": m.get("kind"),
            "size_mm": m.get("size_mm"), "faces": list(m.get("faces") or [])}


def single_skin_origin(ws: Path) -> list[int]:
    """MESH-8 for a single part (engines/fea_driver.open_single_skins): the CAD face each face of the opened staged
    solid came from, [] when the part was not opened."""
    try:
        info = json.loads((Path(ws) / "skins.json").read_text())
    except (OSError, ValueError):
        return []
    return [int(o) for o in info.get("origin") or []]


def single_skin_notes(ws: Path) -> tuple[dict[int, int], list[str], list[dict]]:
    """(the opened solid's tag -> the CAD's, the deck's note lines, the skin pairs) for a single part MESH-8
    opened; empty when it was not."""
    try:
        info = json.loads((Path(ws) / "skins.json").read_text())
    except (OSError, ValueError):
        return {}, [], []
    from meshpipeline.cad.fea_assembly import skin_pairs
    pairs = skin_pairs(info.get("skins"))
    retag = {k: int(o) for k, o in enumerate(info.get("origin") or [], start=1)}
    n = len(pairs)
    notes = ([f"MESH-8: {n} CAD face{'s' if n != 1 else ''} of no thickness (a skin lying on another face of the "
              "part, no volume) left out of the mesh - no named set, accounted for:"]
             + [f"  {p.get('words')}" for p in pairs]) if pairs else []
    return retag, notes, pairs


#: PLAN-fea-6 at a part's edge: an assembly part sized finer than the base fades into its neighbours at the plan's
#: growth (a Threshold off its surfaces); [False] only to measure the step it replaces
PART_FADE = [True]


def size_fields(gmsh, plan: dict, surfaces: set[int], face_tags: dict[str, list[int]] | None = None,
                part_volumes: dict[str, list[int]] | None = None,
                whole: set[tuple[int, int]] | None = None, short: dict | None = None) -> int | None:
    """The plan's zones as gmsh fields; returns the background field (None when no zone binds).
    face_tags: an assembly's face names (Part_k_Face_j) -> the surface tags carrying each; a single
    part's Face_k is surface k. part_volumes: an assembly's Part_k -> the volume tags carrying it
    (the part's base size holds through those volumes, PLAN-fea-17). whole: the CAD entities a MESH-9
    compound meshes (a field that can size one of them is never restricted). short: MESH-24's sized
    short edges (engines/gmsh/fea_short.plan_short), each a field of its own."""
    from meshpipeline.engines.fea_size_field import group_zones

    def tags_of(name: str) -> list[int]:
        if face_tags is not None:
            return [t for t in face_tags.get(str(name)) or [] if t in surfaces]
        t = _tag(name)
        return [t] if t in surfaces else []

    base = float(plan["base_size_m"])
    g1 = float(plan.get("growth") or 1.3) - 1.0
    ids = []
    _MARK_EDGES.clear()
    # what each field can be at its lowest, entity by entity (MESH-6, reach_restricted)
    bounds: list[dict] = []
    coarse: list[dict] = []
    graded_faces: set[int] = set()
    for g in group_zones(plan.get("zones") or []):
        size = float(g["size"])
        if ((size > base * (1.0 + COARSE_MARGIN) and g.get("user")) or g.get("coarser")) and not g.get("part") \
                and not g["edge"]:
            # NOTE-51: only a place the USER asked coarser - a rules' zone above the base (2 elements through a 30 mm
            # wall: 15 mm under a 5.39 mm base) is no ask: it raised the size cap to 20 mm and a plain 40 x 30 x 20 mm
            # block planned at about 1,053 elements was built with 88 (dev, 11 Dec); it gives way to the base below
            # VER-mark15: faces the user asked coarser than the base (below; a spot asked coarser is its whole face);
            # VER-mark29: or asked coarser at all - a face the rules round it held at 8 mm asked "coarser" for 16 mm
            # under an 18.4 mm base was a finer-than-base zone under the Min of every field, and kept its 8 mm (c1)
            coarse.append(g)
            continue
        if size >= base:
            continue
        if g.get("along"):
            # VER-mark35: a mark asked finer ALONG THE EDGE through it - the size held along that whole edge, out to
            # the mark's radius from it; no edge of its faces through the mark: the mark's ball, as VER-mark13
            a_tags = list(dict.fromkeys(t for f in g["faces"] for t in tags_of(f)))
            found = edge_at(gmsh, a_tags, [float(v) for v in g["along"]]) if a_tags else []
            length = 0.0
            for c in found:
                x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(1, c)
                length += math.dist((x0, y0, z0), (x1, y1, z1))
            _MARK_EDGES.append({"user": g.get("user"), "curves": len(found), "span": float(f"{length:.6g}"),
                                "size": size, "reach": float(g["reach"]) if found else float(g["spot_reach"]),
                                "made": "edge" if found else "ball"})
            if found:
                g = {**g, "curves": found}
            else:
                g = {**g, "edge": False, "reach": float(g["spot_reach"]), "balls": [list(g["along"])],
                     "ball_sizes": [size], "links": []}
        if g.get("balls"):
            # PLAN-fea-3's thin spots: the wall's Threshold off its face, held only inside the spots'
            # balls (each its size inside, growing at the plan's rate outside) - the larger of the two
            tags = list(dict.fromkeys(t for f in g["faces"] for t in tags_of(f)))
            if not tags:
                continue
            dist = gmsh.model.mesh.field.add("Distance")
            gmsh.model.mesh.field.setNumbers(dist, "SurfacesList", tags)
            gmsh.model.mesh.field.setNumber(dist, "Sampling", _sampling(gmsh, tags, size))
            th = gmsh.model.mesh.field.add("Threshold")
            reach = float(g["reach"])
            for key, val in (("InField", dist), ("SizeMin", size), ("SizeMax", base), ("DistMin", reach),
                             ("DistMax", reach + (base - size) / max(g1, 1e-6))):
                gmsh.model.mesh.field.setNumber(th, key, float(val))
            # PLAN-fea-41: each ball at its OWN size, and each link between two balls of one thin run a band (two
            # Frustum fields: its core at the sizes running from one ball's to the other's, then growing at the plan's
            # rate) - so a thin edge is one steady band whose size follows its thickness, never round patches
            own = [float(v) for v in g.get("ball_sizes") or [size] * len(g["balls"])]
            balls = []
            for (x, y, z, r), h in zip(g["balls"], own, strict=True):
                ball = gmsh.model.mesh.field.add("Ball")
                for key, val in (("XCenter", x), ("YCenter", y), ("ZCenter", z), ("Radius", r), ("VIn", h),
                                 ("VOut", base), ("Thickness", max(base - h, 0.0) / max(g1, 1e-6))):
                    gmsh.model.mesh.field.setNumber(ball, key, float(val))
                balls.append(ball)
            bands = []
            for i, j in g.get("links") or []:
                bands += _band(gmsh, g["balls"][i], g["balls"][j], own[i], own[j], base, g1)
            near = balls[0]
            if len(balls) + len(bands) > 1:
                near = gmsh.model.mesh.field.add("Min")
                gmsh.model.mesh.field.setNumbers(near, "FieldsList", balls + bands)
            both = gmsh.model.mesh.field.add("Max")
            gmsh.model.mesh.field.setNumbers(both, "FieldsList", [th, near])
            ids.append(both)
            bounds.append({"field": both, "dim": 2, "tags": tags, "size": size, "reach": reach,
                           "dist_max": reach + (base - size) / max(g1, 1e-6),
                           "balls": [[float(x), float(y), float(z), float(r)] for x, y, z, r in g["balls"]],
                           "ball_sizes": own, "links": [list(k) for k in g.get("links") or []],
                           "thickness": (base - size) / max(g1, 1e-6)})
            continue
        if g.get("part"):
            # PLAN-fea-17: the part's base through its whole volume (the estimate's ceiling inside it)
            vols = sorted(set((part_volumes or {}).get(str(g["part"])) or []))
            if vols:
                _VOLUME_SIZED[0] = True
                const = gmsh.model.mesh.field.add("Constant")
                gmsh.model.mesh.field.setNumber(const, "VIn", size)
                gmsh.model.mesh.field.setNumber(const, "VOut", base)
                gmsh.model.mesh.field.setNumbers(const, "VolumesList", vols)
                gmsh.model.mesh.field.setNumber(const, "IncludeBoundary", 1)
                ids.append(const)
                bounds.append({"field": const, "constant": size, "volumes": vols})
                # PLAN-fea-6 AT A PART'S EDGE: the part's own size FADES into what it touches at the plan's growth,
                # never a step to the neighbour's size in one element layer (a small part bonded on a plate left a
                # rectangle of fine elements in the plate with a hard edge round it, 6 Dec): a Threshold off the
                # part's surfaces, out to where it reaches the base
                own = sorted({abs(int(t)) for v in vols for _d, t in
                              gmsh.model.getBoundary([(3, int(v))], oriented=False)})
                fade = PART_FADE[0] and size < base / max(1.0 + g1, 1.0) and own
                for part_tags, n in (sampled_parts(gmsh, own, size) if fade else []):
                    dist = gmsh.model.mesh.field.add("Distance")
                    gmsh.model.mesh.field.setNumbers(dist, "SurfacesList", part_tags)
                    gmsh.model.mesh.field.setNumber(dist, "Sampling", n)
                    th = gmsh.model.mesh.field.add("Threshold")
                    for key, val in (("InField", dist), ("SizeMin", size), ("SizeMax", base), ("DistMin", 0.0),
                                     ("DistMax", (base - size) / max(g1, 1e-6))):
                        gmsh.model.mesh.field.setNumber(th, key, float(val))
                    ids.append(th)
                    bounds.append({"field": th, "dim": 2, "tags": list(part_tags), "size": size, "reach": 0.0,
                                   "dist_max": (base - size) / max(g1, 1e-6), "sampling": int(n)})
        dists = []
        if g["edge"]:
            curves = g.get("curves") or sorted({c for a, b in (fs for fs in g["edges"] if len(fs) == 2)
                                                for ta in tags_of(a) for tb in tags_of(b)
                                                for c in _shared_curves(gmsh, ta, tb)})
            if not curves:
                continue
            dist = gmsh.model.mesh.field.add("Distance")
            gmsh.model.mesh.field.setNumbers(dist, "CurvesList", curves)
            gmsh.model.mesh.field.setNumber(dist, "Sampling", SAMPLING_MAX)
            dists.append((dist, 1, curves, SAMPLING_MAX))
        else:
            tags = [t for f in g["faces"] for t in tags_of(f)]
            if face_tags is not None:
                tags = list(dict.fromkeys(tags))      # a face two parts share is one surface
            if not tags:
                continue
            for part, n in sampled_parts(gmsh, tags, size):
                dist = gmsh.model.mesh.field.add("Distance")
                gmsh.model.mesh.field.setNumbers(dist, "SurfacesList", part)
                gmsh.model.mesh.field.setNumber(dist, "Sampling", n)
                dists.append((dist, 2, part, n))
        reach = float(g["reach"])
        # VER-mark30: a place asked finer on a delivered mesh grades back to the size it had there, then sizes nothing
        top = min(float(g["graded_to"]), base) if g.get("graded_to") else base
        for dist, dim, src, n_s in dists:
            th = gmsh.model.mesh.field.add("Threshold")
            gmsh.model.mesh.field.setNumber(th, "InField", dist)
            gmsh.model.mesh.field.setNumber(th, "SizeMin", size)
            gmsh.model.mesh.field.setNumber(th, "SizeMax", top)
            gmsh.model.mesh.field.setNumber(th, "DistMin", reach)
            gmsh.model.mesh.field.setNumber(th, "DistMax", reach + (top - size) / max(g1, 1e-6))
            if top < base:
                gmsh.model.mesh.field.setNumber(th, "StopAtDistMax", 1)
            if g.get("within"):
                # PLAN-fea-42: a taper along a STRETCH of an edge - the edge's Threshold held only inside the ball
                # round the stretch (the larger of the two, as a thin spot's face and balls)
                x, y, z, r = (float(v) for v in g["within"])
                ball = gmsh.model.mesh.field.add("Ball")
                for key, val in (("XCenter", x), ("YCenter", y), ("ZCenter", z), ("Radius", r), ("VIn", size),
                                 ("VOut", base), ("Thickness", max(base - size, 0.0) / max(g1, 1e-6))):
                    gmsh.model.mesh.field.setNumber(ball, key, float(val))
                both = gmsh.model.mesh.field.add("Max")
                gmsh.model.mesh.field.setNumbers(both, "FieldsList", [th, ball])
                ids.append(both)
                bounds.append({"field": both, "dim": dim, "tags": list(src), "size": size, "reach": reach,
                               "dist_max": reach + (base - size) / max(g1, 1e-6), "sampling": int(n_s),
                               "balls": [[x, y, z, r]], "ball_sizes": [size], "links": [],
                               "thickness": (base - size) / max(g1, 1e-6)})
                continue
            ids.append(th)
            bounds.append({"field": th, "dim": dim, "tags": list(src), "size": size, "reach": reach,
                           "dist_max": reach + (top - size) / max(g1, 1e-6), "sampling": int(n_s)})
        if g.get("graded_to") and not g["edge"]:
            graded_faces.update(t for f in g["faces"] for t in tags_of(f))
    if graded_faces:
        _neighbours_off_boundary(gmsh, graded_faces, plan.get("zones") or [], tags_of)
    if short and short.get("edges"):
        from meshpipeline.engines.gmsh import fea_short as SHORT

        s_ids, s_bounds = SHORT.fields(gmsh, short, base, g1 + 1.0)
        ids += s_ids
        bounds += s_bounds
    wide = _coarse_field(gmsh, coarse, base, g1, tags_of, bounds) if coarse else None
    if not ids:
        return wide
    ids = reach_restricted(gmsh, ids, bounds, base, whole=whole) if whole else reach_restricted(gmsh, ids, bounds, base)
    if wide is not None:
        ids = [*_off_coarse(gmsh, ids, plan.get("zones") or [], base, tags_of), wide]
    if len(ids) == 1:
        return ids[0]
    m = gmsh.model.mesh.field.add("Min")
    gmsh.model.mesh.field.setNumbers(m, "FieldsList", ids)
    return m


def _neighbours_off_boundary(gmsh, graded: set[int], zones: list, tags_of) -> list[int]:
    """VER-mark30 (c08, 10 Dec): the faces beside a face asked finer on a delivered mesh take their size from the
    fields, not from their edges - gmsh's size-from-boundary carried the fine edge across each neighbour face (a hole
    wall asked 0.56 mm: the faces round it finer too, 117,146 -> 917,244 elements). A neighbour that is itself a zone's
    face keeps it. Returns the faces changed. Never raises."""
    try:
        own = {t for z in zones if isinstance(z, dict) for f in z.get("faces") or [] for t in tags_of(f)}
        near: set[int] = set()
        for s in graded:
            for _d, c in gmsh.model.getBoundary([(2, s)], oriented=False):
                up, _down = gmsh.model.getAdjacencies(1, abs(c))
                near.update(int(t) for t in up)
        out = sorted(near - graded - own)
        for s in out:
            gmsh.model.mesh.setSizeFromBoundary(2, s, 0)
        return out
    except Exception as exc:  # noqa: BLE001 - the neighbours sized from their edges, as before
        print(f"[GMSH-FEA] the faces beside a finer face kept their edge sizing ({exc})", file=sys.stderr)
        return []


def _band(gmsh, a, b, h_a: float, h_b: float, base: float, g1: float) -> list[int]:
    """PLAN-fea-41: the band between two thin spots' balls a = [x, y, z, r] and b: two gmsh Frustum fields along the
    segment between their centres - the core (radius running from a's to b's, size from h_a to h_b) and round it the
    growth to the base at the plan's rate (the same law as each ball's own). Off the segment's ends a Frustum gives no
    size; the balls themselves hold the ends."""
    out = []
    ga, gb = max(base - h_a, 0.0) / max(g1, 1e-6), max(base - h_b, 0.0) / max(g1, 1e-6)
    for ri_a, ro_a, ri_b, ro_b, vo_a, vo_b in ((0.0, a[3], 0.0, b[3], h_a, h_b),
                                                (a[3], a[3] + ga, b[3], b[3] + gb, base, base)):
        f = gmsh.model.mesh.field.add("Frustum")
        for key, val in (("X1", a[0]), ("Y1", a[1]), ("Z1", a[2]), ("X2", b[0]), ("Y2", b[1]), ("Z2", b[2]),
                         ("InnerR1", ri_a), ("OuterR1", ro_a), ("InnerR2", ri_b), ("OuterR2", ro_b),
                         ("InnerV1", h_a), ("OuterV1", vo_a), ("InnerV2", h_b), ("OuterV2", vo_b)):
            gmsh.model.mesh.field.setNumber(f, key, float(val))
        out.append(f)
    return out


#: VER-mark15: a zone counts as coarser than the base past this share (a rounding never makes one)
COARSE_MARGIN = 1e-6
#: gmsh's own "no size here" (MAX_LC): what a field gives where it does not size
NO_SIZE = 1e22


def _coarse_field(gmsh, coarse: list[dict], base: float, g1: float, tags_of, bounds: list[dict]) -> int | None:
    """VER-mark15: FACES ASKED COARSER THAN THE BASE (a change "coarser here", a size typed above it). Every other field
    gives the base far from what it sizes, so under their Min nothing could ever be coarser than the base. Here the
    base itself becomes a field - the asked size on those faces, growing back to the base at the plan's rate - and
    every other field is told to give no size past its own reach (Threshold StopAtDistMax, a part's Constant outside
    its volumes), so the base field holds there instead. Far from the coarser faces every size is the one it was.
    Returns the field (None when none of the faces is in the model); the size cap (Mesh.MeshSizeMax) is raised to the
    coarsest asked."""
    laws: list = []
    under: list[int] = []
    top = base
    for g in coarse:
        tags = list(dict.fromkeys(t for f in g["faces"] for t in tags_of(f)))
        if not tags:
            continue
        size, reach = float(g["size"]), float(g.get("reach") or 0.0)
        for part, n in sampled_parts(gmsh, tags, size):
            dist = gmsh.model.mesh.field.add("Distance")
            gmsh.model.mesh.field.setNumbers(dist, "SurfacesList", part)
            gmsh.model.mesh.field.setNumber(dist, "Sampling", n)
            th = gmsh.model.mesh.field.add("Threshold")
            for key, val in (("InField", dist), ("SizeMin", size), ("SizeMax", base), ("DistMin", reach),
                             ("DistMax", reach + abs(size - base) / max(g1, 1e-6))):
                gmsh.model.mesh.field.setNumber(th, key, float(val))
            # VER-mark29: a face asked coarser to a size still under the base grows to the base off it like any zone
            (under if size < base else laws).append(th)
        top = max(top, size)
    if not laws and not under:
        return None
    for b in bounds:
        if b.get("constant") is not None:
            gmsh.model.mesh.field.setNumber(int(b["field"]), "VOut", NO_SIZE)
    # every Threshold (a thin spot's too: its Max with the balls then gives no size past the Threshold's reach)
    for f in gmsh.model.mesh.field.list():
        if gmsh.model.mesh.field.getType(f) == "Threshold" and int(f) not in laws and int(f) not in under:
            gmsh.model.mesh.field.setNumber(int(f), "StopAtDistMax", 1)
    gmsh.option.setNumber("Mesh.MeshSizeMax", float(top))
    if not under:
        if len(laws) == 1:
            return laws[0]
        wide = gmsh.model.mesh.field.add("Max")
        gmsh.model.mesh.field.setNumbers(wide, "FieldsList", laws)
        return wide
    # the laws over the base give the base far off (their Max); those under it give no size past their reach when
    # laws over the base exist (else the base far off is theirs), and the smaller of the two holds near them
    if not laws:
        if len(under) == 1:
            return under[0]
        wide = gmsh.model.mesh.field.add("Min")
        gmsh.model.mesh.field.setNumbers(wide, "FieldsList", under)
        return wide
    for th in under:
        gmsh.model.mesh.field.setNumber(int(th), "StopAtDistMax", 1)
    over = laws[0]
    if len(laws) > 1:
        over = gmsh.model.mesh.field.add("Max")
        gmsh.model.mesh.field.setNumbers(over, "FieldsList", laws)
    wide = gmsh.model.mesh.field.add("Min")
    gmsh.model.mesh.field.setNumbers(wide, "FieldsList", [over, *under])
    return wide


#: VER-mark22: what of a face asked coarser the other sizes are kept off - "surface" (the face itself: its edges keep
#: the sizes of the faces they also bound), "all" (its edges and corners too), "" (nothing: the Min of every field)
COARSE_WINS_ON_ITS_FACE = "all"
#: NOTE-55: the zone kinds sized to build valid on a curve (PLAN-fea-30) - never taken off their faces by a coarser ask
ROUND_KINDS = ("hole", "fillet", "notch", "round", "blend")


def _off_coarse(gmsh, ids: list[int], zones: list[dict], base: float, tags_of) -> list[int]:
    """VER-mark22: A FACE ASKED COARSER IS SIZED BY THAT ASK ON ITS OWN SURFACE. Every other field is wrapped in a
    Restrict over every entity but the coarser faces (IncludeBoundary off, so a listed volume does not bring its
    faces back), and those faces do not take their sizes from their edges (gmsh's extend-from-boundary, this face
    only). Measured on the c3 part (10 Dec): the wall sizes of the faces above and below a 31 mm side face (9.5 mm,
    reaching 19 mm) covered all of it and held it at 9.3 mm whatever was asked. The volume keeps every size.
    Only the USER'S coarser places (a picked face, a marked spot: zones carrying `user`) - a rules' zone above the base
    (a hole's wall size) never takes the other sizes off its face."""
    faces = {int(t) for z in zones if isinstance(z, dict) and z.get("user") and z.get("kind") in ("area", "mark_spot")
             and (float(z.get("size_m") or 0.0) > base * (1.0 + COARSE_MARGIN) or z.get("coarser"))
             for f in z.get("faces") or [] for t in tags_of(f)}
    # NOTE-55 / PLAN-fea-30: a round (a hole, a fillet) that must stay fine to build valid keeps its sizes on its own
    # faces and along their edges, picked or not - a face asked coarser meets it at the round's size
    rounds = {int(t) for z in zones if isinstance(z, dict) and z.get("kind") in ROUND_KINDS and z.get("radius_m")
              for f in z.get("faces") or [] for t in tags_of(f)}
    faces -= rounds
    if not faces or not ids or not COARSE_WINS_ON_ITS_FACE:
        return ids
    curves: set[int] = set()
    points: set[int] = set()
    if COARSE_WINS_ON_ITS_FACE == "all":
        kept = {abs(int(t)) for f in rounds
                for _d, t in gmsh.model.getBoundary([(2, f)], oriented=False, combined=False)}
        curves = {abs(int(t)) for f in faces
                  for _d, t in gmsh.model.getBoundary([(2, f)], oriented=False, combined=False)} - kept
        points = {abs(int(t)) for c in curves
                  for _d, t in gmsh.model.getBoundary([(1, c)], oriented=False, combined=False)}
    lists = (("SurfacesList", [t for _d, t in gmsh.model.getEntities(2) if int(t) not in faces]),
             ("CurvesList", [t for _d, t in gmsh.model.getEntities(1) if int(t) not in curves]),
             ("PointsList", [t for _d, t in gmsh.model.getEntities(0) if int(t) not in points]),
             ("VolumesList", [t for _d, t in gmsh.model.getEntities(3)]))
    for f in sorted(faces):
        try:
            gmsh.model.mesh.setSizeFromBoundary(2, int(f), 0)
        except Exception:  # noqa: BLE001 - an older gmsh: the fields alone
            break
    out = []
    for fid in ids:
        r = gmsh.model.mesh.field.add("Restrict")
        gmsh.model.mesh.field.setNumber(r, "InField", int(fid))
        for key, tags in lists:
            if tags:
                gmsh.model.mesh.field.setNumbers(r, key, [int(t) for t in tags])
        try:
            gmsh.model.mesh.field.setNumber(r, "IncludeBoundary", 0)
        except Exception:  # noqa: BLE001 - a gmsh without the option includes no boundary
            pass
        out.append(r)
    return out


#: MESH-6: an entity's box (and a field's source box) is widened by this share of its own diagonal plus
#: this share of the model's before a distance is read off it: gmsh's boxes may come from a tessellation,
#: and a curved face can bulge a little past it. Wider only keeps more fields; it never changes a size.
BOX_PAD_OWN, BOX_PAD_MODEL = 0.05, 1e-4
#: MESH-6: a field is left out on an entity only when its lowest possible value there passes the entity's
#: ceiling by this share as well (rounding can then never make it the smallest)
PRUNE_MARGIN = 1e-6
#: MESH-6: a field's source (a face, a curve) bounds the field from above only when its area (length) is
#: above this share of the model's diagonal squared (to the first): a degenerate one may hold no sample
SAMPLED_MASS = 1e-12
#: MESH-6: the rule that consults, on each CAD entity, only the size fields that can size it
REACH_RULE = "MESH-6"
#: MESH-24: short edges and narrow faces sized at their own size (engines/gmsh/fea_short.py)
SHORT_RULE = "MESH-24"


def _boxes(gmsh, dim_tags: list[tuple[int, int]], pad_model: float):
    """Each entity's padded box (N x 6: lo, hi): gmsh's box and OpenCASCADE's, joined, widened."""
    import numpy as np

    out = np.zeros((len(dim_tags), 6))
    for k, (d, t) in enumerate(dim_tags):
        b = np.asarray(gmsh.model.getBoundingBox(d, t), dtype=float)
        try:
            o = np.asarray(gmsh.model.occ.getBoundingBox(d, t), dtype=float)
            b = np.concatenate([np.minimum(b[:3], o[:3]), np.maximum(b[3:], o[3:])])
        except Exception:  # noqa: BLE001 - gmsh's own box, widened, stands
            pass
        out[k] = b
    pad = BOX_PAD_OWN * np.linalg.norm(out[:, 3:] - out[:, :3], axis=1) + pad_model
    out[:, :3] -= pad[:, None]
    out[:, 3:] += pad[:, None]
    return out


def _box_gap(a, b):
    """The least distance between each box of `a` (N x 6) and box `b` (6,): 0 where they meet."""
    import numpy as np

    d = np.maximum(0.0, np.maximum(a[:, :3] - b[3:], b[:3] - a[:, 3:]))
    return np.sqrt((d * d).sum(axis=1))


def _box_far(a, b):
    """The greatest distance between a point of each box of `a` (N x 6) and a point of box `b` (6,)."""
    import numpy as np

    d = np.maximum(np.abs(a[:, 3:] - b[:3]), np.abs(b[3:] - a[:, :3]))
    return np.sqrt((d * d).sum(axis=1))


def _threshold_low(gap, size: float, base: float, dmin: float, dmax: float):
    """gmsh's Threshold (linear, not stopped at DistMax) at distance `gap`: the lowest it can be anywhere at
    least `gap` from its sources (it never falls as the distance grows)."""
    import numpy as np

    r = np.clip((gap - dmin) / max(dmax - dmin, 1e-300), 0.0, 1.0)
    return size * (1.0 - r) + base * r


def _ball_low(gap_to_centre, radius: float, thickness: float, v_in: float, v_out: float):
    """gmsh's Ball field at distance `gap_to_centre` from its centre: the lowest it can be that far out."""
    import numpy as np

    dist = gap_to_centre - float(radius)
    ramp = v_in + np.clip(dist, 0.0, None) / max(float(thickness), 1e-300) * (v_out - v_in)
    return np.where(dist < 0.0, v_in, np.where(dist <= thickness, ramp, v_out))


#: MESH-6: the surface kinds whose sampling by a gmsh Distance field is known to cover them to within
#: own_cover (their parameters are a length, or an angle times a radius no larger than the face's box)
COVERED_KINDS = ("Plane", "Cylinder", "Cone", "Sphere", "Torus")
#: MESH-6: own_cover's shares - of the face's sample spacing, and of its box diagonal (gmsh tessellates at
#: 0.3 rad angular deflection: its chord error is under 0.04 of a chord)
COVER_SPACINGS, COVER_CHORD_SHARE = 6.0, 0.05


def own_cover(gmsh, surface: int, box, sampling: int) -> float | None:
    """How far a point of `surface` can be from the nearest point a gmsh Distance field (Sampling `sampling`)
    sampled on it; None where that is not known (a free-form face). gmsh samples a face on its tessellation,
    each triangle cut into steps under twice the spacing (the face's box diagonal / Sampling), and the
    tessellation is within its chord error of the face; with no tessellation it samples a Sampling x Sampling
    grid of the face's parameters, whose cells, for these kinds, are under 3.5 diagonals / (Sampling - 1)."""
    import numpy as np

    try:
        kind = str(gmsh.model.getType(2, int(surface)))
    except Exception:  # noqa: BLE001 - unknown: no cover read
        return None
    if kind not in COVERED_KINDS or sampling < 3:
        return None
    diag = float(np.linalg.norm(np.asarray(box[3:]) - np.asarray(box[:3])))
    return COVER_SPACINGS * diag / float(sampling) + COVER_CHORD_SHARE * diag


def _closure_of(gmsh, surface: int) -> list[tuple[int, int]]:
    """The curves and points bounding `surface` (they lie on it)."""
    curves = [(1, abs(int(t))) for _d, t in gmsh.model.getBoundary([(2, int(surface))], oriented=False)]
    points = ([(0, abs(int(t))) for _d, t in gmsh.model.getBoundary(curves, combined=False, oriented=False)]
              if curves else [])
    return curves + points


def reach_restricted(gmsh, ids: list[int], bounds: list[dict], base: float, report: dict | None = None,
                     whole: set[tuple[int, int]] | None = None) -> list[int]:
    """MESH-6: EACH CAD ENTITY CONSULTS ONLY THE SIZE FIELDS THAT CAN SIZE IT. gmsh evaluates the background
    field at every point it places, and the smallest-of field evaluates EVERY field there - each Distance
    field a nearest-point search. ox_mc_lid (253 parts, 545 zone groups -> 2,291 fields, 753 Distance fields
    over 22.9M sample points) took 2.0 s a curve, about 10 h for its 18,229 curves before a single surface
    (lab, 26 Oct); the surface and volume stages evaluate the field many times more.

    The size at a point is the smallest field there, never more than the entity's CEILING: the base size
    (Mesh.MeshSizeMax), or a part's own base where that part's Constant field holds (its volumes and what
    bounds them). A field's LOWEST value over an entity is read from boxes alone: a Threshold is at least
    its value at the least distance between the entity's box and its sources' boxes, and a thin spot's Max
    at least the larger of that and its balls'. Where that lowest value is above the ceiling, the field can
    never be the smallest on that entity, so it is wrapped in a Restrict field that skips it there. Every
    size gmsh reads is the same number as before, to the bit: the same mesh, sooner. Returns the fields
    for the Min, each wrapped where it can be skipped somewhere.

    `whole` (MESH-9): the CAD entities a compound meshes. gmsh meshes a compound as a new entity no
    Restrict field lists, so a field that can size any of them is left whole (unwrapped: the same sizes)."""
    import numpy as np

    by_field = {int(b["field"]): b for b in bounds}
    if len(ids) < 2 or not any(b.get("tags") for b in bounds):
        return ids
    dim_tags = [(d, int(t)) for d in (0, 1, 2, 3) for _d, t in gmsh.model.getEntities(d)]
    if not dim_tags:
        return ids
    x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
    pad_model = BOX_PAD_MODEL * (math.dist((x0, y0, z0), (x1, y1, z1)) or 1.0)
    box = _boxes(gmsh, dim_tags, pad_model)
    row = {dt: k for k, dt in enumerate(dim_tags)}
    # THE CEILING on each entity: the base, or the smallest Constant (a part's own base) holding there - on
    # its volumes and everything bounding them, as gmsh's IncludeBoundary reads them
    ceiling = np.full(len(dim_tags), float(base))
    for cb in bounds:
        if cb.get("constant") is None:
            continue
        closure: set[tuple[int, int]] = set()
        for v in cb["volumes"]:
            closure.add((3, int(v)))
            faces = [(2, abs(int(t))) for _d, t in gmsh.model.getBoundary([(3, int(v))], oriented=False)]
            curves = ([(1, abs(int(t))) for _d, t in gmsh.model.getBoundary(faces, combined=False, oriented=False)]
                      if faces else [])
            points = ([(0, abs(int(t))) for _d, t in gmsh.model.getBoundary(curves, combined=False, oriented=False)]
                      if curves else [])
            closure.update(faces + curves + points)
        rows = [row[dt] for dt in closure if dt in row]
        ceiling[rows] = np.minimum(ceiling[rows], float(cb["constant"]))
    # each field's LOWEST value over each entity, and its HIGHEST: each of a field's sources holds a sample
    # point, so nowhere on the entity is the field above its value at the farthest that point can be - and
    # the smallest of those highs lowers the ceiling too
    source_box: dict[tuple[int, int], np.ndarray] = {}
    sized: dict[tuple[int, int], bool] = {}
    model_diag = pad_model / BOX_PAD_MODEL
    lows: dict[int, np.ndarray] = {}
    # each face's own Threshold laws, with how near their sample points are to every point of it
    face_laws: dict[int, list[tuple[tuple[float, float, float, float], float]]] = {}
    for fid in ids:
        b = by_field.get(int(fid))
        if b is None or not b.get("tags"):
            continue
        dim = int(b["dim"])
        want = list(dict.fromkeys((dim, int(t)) for t in b["tags"] if (dim, int(t)) not in source_box))
        if want:
            for dt, bx in zip(want, _boxes(gmsh, want, pad_model), strict=True):
                source_box[dt] = bx
                try:
                    sized[dt] = float(gmsh.model.occ.getMass(*dt)) > SAMPLED_MASS * model_diag ** dt[0]
                except Exception:  # noqa: BLE001 - not known to hold a sample point: no high read off it
                    sized[dt] = False
        gap = np.full(len(dim_tags), np.inf)
        far = np.full(len(dim_tags), np.inf)
        for t in dict.fromkeys(int(t) for t in b["tags"]):
            gap = np.minimum(gap, _box_gap(box, source_box[(dim, t)]))
            if sized[(dim, t)]:
                # a degenerate face may hold no sample point, so no high is read off it
                far = np.minimum(far, _box_far(box, source_box[(dim, t)]))
        law = (float(b["size"]), float(base), float(b["reach"]), float(b["dist_max"]))
        low, high = _threshold_low(gap, *law), _threshold_low(far, *law)
        if b.get("balls"):
            near_lo = np.full(len(dim_tags), np.inf)
            near_hi = np.full(len(dim_tags), np.inf)
            # PLAN-fea-41: each ball at its own size (its growth the plan's rate, as the group's)
            rate = (float(base) - float(b["size"])) / max(float(b["thickness"]), 1e-300)
            own = [float(v) for v in b.get("ball_sizes") or [b["size"]] * len(b["balls"])]
            for (x, y, z, r), h in zip(b["balls"], own, strict=True):
                c = np.asarray([x, y, z, x, y, z], dtype=float)
                ball = (float(r), max(float(base) - h, 0.0) / max(rate, 1e-300), h, float(base))
                near_lo = np.minimum(near_lo, _ball_low(_box_gap(box, c), *ball))
                near_hi = np.minimum(near_hi, _ball_low(_box_far(box, c), *ball))
            for i, j in b.get("links") or []:
                # a band is never under its smaller end's size + the rate x the distance past a ball round the whole
                # band (its middle, half its length plus its larger radius): a lower bound only - the balls alone
                # bound it from above (the band can only lower the smallest of them)
                pa, pb = np.asarray(b["balls"][i][:3], dtype=float), np.asarray(b["balls"][j][:3], dtype=float)
                m = 0.5 * (pa + pb)
                rad = 0.5 * float(np.linalg.norm(pb - pa)) + max(float(b["balls"][i][3]), float(b["balls"][j][3]))
                h = min(own[i], own[j])
                band = (rad, max(float(base) - h, 0.0) / max(rate, 1e-300), h, float(base))
                near_lo = np.minimum(near_lo, _ball_low(_box_gap(box, np.concatenate([m, m])), *band))
            low, high = np.maximum(low, near_lo), np.maximum(high, near_hi)
        if dim == 2 and not b.get("balls") and b.get("sampling"):
            # ON ITS OWN FACE a Threshold is near its smallest: no point of the face (or of the curves and
            # points bounding it) is further than own_cover from a point the field sampled on it
            own = np.full(len(dim_tags), np.inf)
            for t in dict.fromkeys(int(t) for t in b["tags"]):
                cover = own_cover(gmsh, t, source_box[(2, t)], int(b["sampling"]))
                if cover is None:
                    continue
                rows = [row[(2, t)]] + [row[dt] for dt in _closure_of(gmsh, t) if dt in row]
                own[rows] = np.minimum(own[rows], cover)
                face_laws.setdefault(t, []).append((law, cover))
            high = np.minimum(high, _threshold_low(own, *law))
        lows[int(fid)] = low
        ceiling = np.minimum(ceiling, high)
    # INSIDE A SOLID every point is within half its box's thinnest side of a boundary face (along that side
    # it leaves the box, and so the solid, within that): where every boundary face has a law of its own, the
    # size inside is no more than the largest of those laws that far from the face
    for k, (d, v) in enumerate(dim_tags):
        if d != 3:
            continue
        half = 0.5 * float(np.min(box[k, 3:] - box[k, :3]))
        bounding = [abs(int(t)) for _d, t in gmsh.model.getBoundary([(3, int(v))], oriented=False)]
        if not bounding or any(f not in face_laws for f in bounding):
            continue
        worst = max(min(float(_threshold_low(np.array([half + c]), *lw)[0]) for lw, c in face_laws[f]) for f in bounding)
        ceiling[k] = min(ceiling[k], worst)
    out: list[int] = []
    wrapped = skipped = 0
    for fid in ids:
        low = lows.get(int(fid))
        if low is None or int(by_field[int(fid)]["dim"]) == 1:
            # A FIELD OFF CURVES IS NEVER SKIPPED: gmsh samples a curve's Distance field from the curve's mesh
            # nodes when it has some, at the field's first use - skipped there, a field would first be used
            # after its curves were meshed, and sample other points (its highest still lowers the ceiling)
            out.append(fid)
            continue
        keep = low < ceiling * (1.0 + PRUNE_MARGIN)
        if whole and any(bool(keep[row[dt]]) for dt in whole if dt in row):
            keep[:] = True
        if report is not None:
            report.setdefault("keep", {})[int(fid)] = keep
            report["dim_tags"], report["ceiling"] = dim_tags, ceiling
        if keep.all():
            out.append(fid)
            continue
        lists: dict[int, list[int]] = {0: [], 1: [], 2: [], 3: []}
        for k in np.flatnonzero(keep).tolist():
            d, t = dim_tags[k]
            lists[d].append(t)
        rf = gmsh.model.mesh.field.add("Restrict")
        gmsh.model.mesh.field.setNumber(rf, "InField", int(fid))
        for d, key in ((0, "PointsList"), (1, "CurvesList"), (2, "SurfacesList"), (3, "VolumesList")):
            if lists[d]:
                gmsh.model.mesh.field.setNumbers(rf, key, lists[d])
        gmsh.model.mesh.field.setNumber(rf, "IncludeBoundary", 0)
        out.append(rf)
        wrapped += 1
        skipped += int((~keep).sum())
    print(f"[GMSH-FEA] size fields consulted only where they can size ({REACH_RULE}): {wrapped} of {len(ids)} "
          f"restricted, {skipped:,} of {len(dim_tags) * len(ids):,} field-entity pairs skipped", file=sys.stderr)
    return out


def _empty_surfaces(gmsh, surfaces: set[int]) -> list[int]:
    out: list[int] = []
    for s in sorted(surfaces):
        _types, tags, _nodes = gmsh.model.mesh.getElements(2, s)
        if not any(len(t) for t in tags):
            out.append(s)
    return out


#: LAD-fea-6: an analytic face (plane, cylinder, cone, sphere, torus) holding more than this share of the
#: part's surface area keeps the default 2D algorithm when a lever names it - MeshAdapt on it is very slow
#: (1 Nov: a 180,000 mm2 cylinder, over 15 minutes and counting) and gmsh's own switch-on-failure still
#: tries MeshAdapt should the default fail there
BIG_FACE_SHARE = 0.05
SMOOTH_TYPES = ("Plane", "Cylinder", "Cone", "Sphere", "Torus")


def big_smooth_faces(gmsh, surfaces) -> list[int]:
    """LAD-fea-6's exception: the large analytic faces among `surfaces` (see BIG_FACE_SHARE)."""
    if not surfaces:
        return []
    try:
        area = {int(t): float(gmsh.model.occ.getMass(2, int(t))) for _d, t in gmsh.model.getEntities(2)}
    except Exception:  # noqa: BLE001 - no CAD areas (a discrete model): nothing kept back
        return []
    total = sum(area.values()) or 1.0
    return [s for s in sorted(surfaces) if gmsh.model.getType(2, s) in SMOOTH_TYPES
            and area.get(s, 0.0) > BIG_FACE_SHARE * total]


def surface_workers(gmsh, run: dict, *, tiny: bool = False, rung: bool = False) -> int:
    """MESH-23: how many processes mesh the surfaces, each surface on its own (the same mesh on any number):
    the job's cores (the plan's `surface_workers`, else mesh_threads); 0 where the surfaces cannot be meshed
    one by one - MESH-9's compounds (a compound meshes several CAD faces as one), the last rung's part-only
    pass, a periodic face - and gmsh's own one-call surface stage meshes them, as before. So too a pass that
    meshes only the visible parts (LAD-fea-11: the parts kept from an earlier pass are hidden and held, their
    meshes read back): the blocks are meshed by visibility of their own, and would mesh the kept parts' faces."""
    from meshpipeline.engines.gmsh import fea_parallel2d as P2D

    if tiny or rung or gmsh.option.getNumber("Mesh.MeshOnlyVisible") or not P2D.can_split(gmsh):
        return 0
    raw = (run or {}).get("surface_workers")
    n = mesh_threads(run) if raw is None else int(raw)
    return P2D.workers_for(max(1, n), len(gmsh.model.getEntities(2)))


def surface_mesh(gmsh, surfaces: set[int], remesh: set[int], workers: int = 0) -> list[int]:
    """The surface mesh, LAD-fea-6's surfaces on MeshAdapt; a surface the default algorithm leaves
    with no mesh is meshed again the other way at once, in the same pass. Returns the surfaces
    still left with no mesh. `workers` >= 1: MESH-23, each surface meshed on its own, over that many
    processes - the same mesh on any number (engines/gmsh/fea_parallel2d.py); 0: gmsh's one-call stage."""
    kept = big_smooth_faces(gmsh, remesh & surfaces)
    if kept:
        print(f"[GMSH-FEA] surface(s) {kept[:12]} kept on the default 2D algorithm: large smooth faces, where "
              "MeshAdapt is slow and gmsh switches by itself if the default fails (LAD-fea-6)", file=sys.stderr)
    for s in sorted((remesh & surfaces) - set(kept)):
        gmsh.model.mesh.setAlgorithm(2, s, MESH_ADAPT)
    if workers >= 1:
        from meshpipeline.engines.gmsh import fea_parallel2d as P2D
        done = P2D.mesh_surfaces(gmsh, workers)
        print(f"[GMSH-FEA] {done['surfaces']} surfaces meshed in {done['blocks']} fixed blocks on {done['workers']} "
              f"process(es), the same mesh on any number ({P2D.RULE})", file=sys.stderr)
    else:
        gmsh.model.mesh.generate(2)
    empty = _empty_surfaces(gmsh, surfaces)
    again = [s for s in empty if s not in remesh]
    if again:
        print(f"[GMSH-FEA] surface(s) {again} left with no mesh - meshed again with MeshAdapt (LAD-fea-6)",
              file=sys.stderr)
        for s in again:
            gmsh.model.mesh.setAlgorithm(2, s, MESH_ADAPT)
        remesh_only(gmsh, again)
        empty = _empty_surfaces(gmsh, surfaces)
    return empty


def remesh_only(gmsh, surfaces) -> None:
    """THOSE SURFACES MESHED AGAIN, AND NOTHING ELSE: every other curve and surface keeps the mesh it has. The
    same mesh, to the byte, as clearing the whole model and meshing it all again (gmsh meshes each surface
    from its own curves, and numbers the nodes and elements afresh after each stage) - without meshing it all
    again: ox_mc_lid's four empty faces cost a second 1D and 2D of all 7,312 faces, 80 minutes (lab, 26 Oct).
    What was visible, and whether only that is meshed, is left as it was."""
    everything = gmsh.model.getEntities()
    seen = [e for e in everything if gmsh.model.getVisibility(*e)]
    only = gmsh.option.getNumber("Mesh.MeshOnlyVisible")
    gmsh.model.mesh.clear([(2, int(s)) for s in surfaces])
    gmsh.model.setVisibility(everything, 0)
    gmsh.model.setVisibility([(2, int(s)) for s in surfaces], 1, recursive=True)
    gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
    try:
        gmsh.model.mesh.generate(2)
    finally:
        gmsh.model.setVisibility(everything, 0)
        gmsh.model.setVisibility(seen, 1)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", only)


def fill_each_volume(gmsh, vols) -> None:
    """PARTS MESHED APART ARE FILLED APART (tie, contact): each volume on its own, from its own surface
    mesh - parts that pass into each other in space (an interference) then never make one boundary that
    crosses itself (fc_folding_chair, 24 Oct: "PLC Error: Two facets intersect" on the four overlapping
    slat pairs when all were filled at once). The same algorithm, the same surface meshes.

    MESH-7: EACH FILL SEES ONLY ITS OWN SURFACE MESH. gmsh's Delaunay reads the surface mesh of the WHOLE
    model for every volume it fills (each boundary node's size from every face's triangles, and a search
    structure of every face's triangles to classify the tetrahedra): on ox_mc_lid's 253 tied parts, 4.9M
    surface elements, that was about 30 s a volume before a single tetrahedron - two hours of a fill (lab,
    26 Oct). While a volume is filled the other surfaces' triangles are set aside, and after the last fill
    every one is put back - the same elements, tags and order - and the nodes and elements are numbered as
    gmsh numbers them after a fill. A part's boundary nodes are its own (parts meshed apart share none), so
    each fill reads exactly what it read before: the same mesh, to the byte."""
    everything = gmsh.model.getEntities()
    renumber = gmsh.option.getNumber("Mesh.Renumber")
    aside = set_aside_surfaces(gmsh)
    present: set[int] = set()
    gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
    gmsh.option.setNumber("Mesh.Renumber", 0)
    failed: list[tuple[int, str]] = []
    attempted: list[int] = []
    try:
        for v in vols:
            attempted.append(int(v))
            own = sorted({abs(int(t)) for _d, t in gmsh.model.getBoundary([(3, int(v))], oriented=False)})
            for s_ in own:
                if s_ not in present:
                    _put_back(gmsh, aside, s_)
                    present.add(s_)
            gmsh.model.setVisibility(everything, 0)
            gmsh.model.setVisibility([(3, int(v))], 1, recursive=True)
            try:
                gmsh.model.mesh.generate(3)
            except Exception as exc:
                # THE PART THAT FAILED, and where: its own surfaces whose meshes cross each other. The fill stops
                # here - after an error gmsh refuses every further mesh call in this process ("I'm busy! Ask me
                # that later", lab 27 Oct) - and the parts filled so far are kept (LAD-fea-11): the next pass meshes
                # this one and the ones not reached, this one last
                where = crossing_surfaces(gmsh, set(own)) or own[:12]
                failed.append((int(v), f"{exc} (volume {int(v)}; on surface {', surface '.join(str(t) for t in where)})"))
                print(f"[GMSH-FEA] volume {int(v)} could not be filled - the {len(attempted) - 1} filled before it "
                      f"are kept ({KEEP_RULE})", file=sys.stderr)
            for s_ in own:
                # as the fill left them (a fill turns its boundary triangles to face out of the volume)
                types, tags, nodes = gmsh.model.mesh.getElements(2, int(s_))
                aside[int(s_)] = [(int(et), tg, nd) for et, tg, nd in zip(types, tags, nodes, strict=True)]
                gmsh.model.mesh.removeElements(2, int(s_))
                present.discard(s_)
            if failed:
                break
    finally:
        # every surface's triangles back, as they were; then numbered as a fill numbers them
        for s_ in sorted(present):
            gmsh.model.mesh.removeElements(2, int(s_))
        for s_ in sorted(aside):
            _put_back(gmsh, aside, s_)
        gmsh.option.setNumber("Mesh.Renumber", renumber)
        if renumber:
            gmsh.model.mesh.renumberNodes()
            gmsh.model.mesh.renumberElements()
        gmsh.model.setVisibility(everything, 1)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 0)
    if failed:
        raise PartsFailed(failed, attempted)


class PartsFailed(RuntimeError):
    """Some volumes of parts meshed apart could not be filled; every other one was (LAD-fea-11)."""

    def __init__(self, failed: list[tuple[int, str]], attempted: list[int] | None = None):
        super().__init__("; ".join(msg for _v, msg in failed))
        self.volumes = [int(v) for v, _m in failed]
        #: the volumes the fill reached (it stops at the first that fails); the others were never tried
        self.attempted = [int(v) for v in (attempted or self.volumes)]


#: LAD-fea-11: THE PARTS A FAILED PASS DID MESH ARE KEPT - their mesh (gmsh's own file, at the scale it was
#: built at) and what the next pass needs to read it back (the scale, the sidecar's ties, which volumes)
KEEP_MSH = "fea_kept_parts.msh"
KEEP_JSON = "fea_kept_parts.json"
KEEP_RULE = "LAD-fea-11"


def save_kept(gmsh, ws: Path, *, scale: float, tied: dict, kept: list[int], failed: list[int],
              part_volumes: dict[str, list[int]] | None, tiny: dict | None = None) -> None:
    """LAD-fea-11: the parts this pass filled, kept for the next pass: the whole model's mesh as gmsh writes it
    (with each node's place on its curve or face), no physical group in it, and which volumes it keeps."""
    groups = [(d, t, list(gmsh.model.getEntitiesForPhysicalGroup(d, t)), gmsh.model.getPhysicalName(d, t))
              for d, t in gmsh.model.getPhysicalGroups()]
    keys = ("Mesh.SaveParametric", "Mesh.SaveAll", "Mesh.Binary", "Mesh.MshFileVersion")
    before = {k: gmsh.option.getNumber(k) for k in keys}
    gmsh.model.removePhysicalGroups()
    try:
        for k, v in zip(keys, (1, 1, 1, 4.1), strict=True):
            gmsh.option.setNumber(k, v)
        gmsh.write(str(Path(ws) / KEEP_MSH))
    finally:
        for k, v in before.items():
            gmsh.option.setNumber(k, v)
        for d, t, ents, name in groups:
            gmsh.model.addPhysicalGroup(d, ents, tag=t, name=name)
    part_of = {int(v): p for p, vs in (part_volumes or {}).items() for v in vs}
    # MESH-9: the kept parts' own tiny-face merges, for the pass that reads them back (curving, fold-in, record)
    own = {abs(int(t)) for v in kept for _d, t in gmsh.model.getBoundary([(3, int(v))], oriented=False)}
    kept_tiny = TINY.restricted(gmsh, tiny, own)
    (Path(ws) / KEEP_JSON).write_text(json.dumps({
        **({"tiny": kept_tiny} if kept_tiny else {}),
        "rule": KEEP_RULE, "scale": float(scale), "kept_volumes": sorted(int(v) for v in kept),
        "failed_volumes": sorted(int(v) for v in failed),
        "kept_parts": sorted({part_of[v] for v in kept if v in part_of}),
        "failed_parts": sorted({part_of[v] for v in failed if v in part_of}),
        "tags": {"surface_tag": {str(k): int(v) for k, v in (tied.get("surface_tag") or {}).items()},
                 "volume_tag": {str(k): int(v) for k, v in (tied.get("volume_tag") or {}).items()}}}))
    print(f"[GMSH-FEA] kept the mesh of {len(kept)} part volume(s) for the next pass; {len(failed)} to mesh again "
          f"({KEEP_RULE})", file=sys.stderr)


def keep_filled(gmsh, ws: Path, vols, failed, rung_vols, *, scale: float, tied: dict,
                part_volumes: dict[str, list[int]] | None, untried=(), tiny: dict | None = None) -> list[int]:
    """LAD-fea-11: the volumes of `vols` that hold elements - not failed, not fTetWild's - kept for the next
    pass. A volume gmsh left empty without raising (it only warns "No elements in volume") is a failed part, never
    a kept one: kept, it would reach the solver files with no elements. Returns the kept volumes."""
    skip = {int(v) for v in untried}
    candidates = sorted({int(v) for v in vols} - {int(v) for v in failed} - {int(v) for v in rung_vols} - skip)
    hollow = set(empty_volumes(gmsh, candidates))
    # a volume filled with a flat or inverted element (SICN under DEGENERATE_SICN) is not a mesh to keep: it is
    # meshed again, as it would be without LAD-fea-11 (kept, Netgen's optimiser crashed on such a sliver - the
    # folding chair's Part_1, lab 28 Oct)
    flat = set(flat_volumes(gmsh, [v for v in candidates if v not in hollow]))
    if flat:
        print(f"[GMSH-FEA] volume(s) {sorted(flat)} filled with a flat or inverted element - meshed again, never kept "
              f"({KEEP_RULE})", file=sys.stderr)
    hollow |= flat
    good = [v for v in candidates if v not in hollow]
    if good:
        save_kept(gmsh, ws, scale=scale, tied=tied, kept=good, failed=sorted({int(v) for v in failed} | hollow),
                  part_volumes=part_volumes, tiny=tiny)
    return good


def flat_volumes(gmsh, vols) -> list[int]:
    """LAD-fea-11: the volumes of `vols` with an element under DEGENERATE_SICN (flat or inverted, straight sides)."""
    out = []
    for v in vols:
        _types, etags, _nodes = gmsh.model.mesh.getElements(3, int(v))
        tags = [int(x) for arr in etags for x in arr]
        if tags and min(gmsh.model.mesh.getElementQualities(tags, "minSICN")) < DEGENERATE_SICN:
            out.append(int(v))
    return out


def kept_for(ws: Path, run: dict) -> dict | None:
    """LAD-fea-11: what an earlier pass kept, when this pass's plan says to use it and the files are here."""
    keep = (run or {}).get("keep")
    if not keep:
        return None
    try:
        meta = json.loads((Path(ws) / KEEP_JSON).read_text())
    except (OSError, ValueError):
        return None
    if not (Path(ws) / KEEP_MSH).exists() or not meta.get("kept_volumes"):
        return None
    meta["tags"] = {k: {int(a): int(b) for a, b in (meta.get("tags") or {}).get(k, {}).items()}
                    for k in ("surface_tag", "volume_tag")}
    return meta


def hold_volumes(gmsh, volumes: list[int]) -> list[tuple[int, int, object, object, object, list]]:
    """LAD-fea-11: the volumes' meshes and their faces', taken out of the model (gmsh's surface stage discards
    every volume's mesh, and the mesh of faces it read from a file); give_back_volumes puts them back, the same
    nodes (with their places on their faces), elements and tags."""
    held = []
    for v in volumes:
        faces = sorted({abs(int(t)) for _d, t in gmsh.model.getBoundary([(3, int(v))], oriented=False)})
        for dim, tag in [(3, int(v))] + [(2, f) for f in faces]:
            tags, xyz, par = gmsh.model.mesh.getNodes(dim, tag, includeBoundary=False, returnParametricCoord=True)
            types, etags, enodes = gmsh.model.mesh.getElements(dim, tag)
            held.append((dim, tag, tags, xyz, par, list(zip(types, etags, enodes, strict=True))))
        gmsh.model.mesh.clear([(3, int(v))] + [(2, f) for f in faces])
    return held


def give_back_volumes(gmsh, held) -> None:
    """Put held meshes back. gmsh numbers new nodes and elements from the largest tag still in the model, so the
    surface stage may have taken the held tags: every held node and element comes back above every tag in use
    now, and the held elements' references to held nodes follow (those to the curves' nodes stay)."""
    import numpy as np

    node_shift = int(gmsh.model.mesh.getMaxNodeTag())
    elem_shift = int(gmsh.model.mesh.getMaxElementTag())
    held_nodes = np.concatenate([np.asarray(h[2], dtype=np.int64) for h in held] or [np.zeros(0, np.int64)])
    top = int(held_nodes.max()) if len(held_nodes) else 0
    is_held = np.zeros(top + 1, dtype=bool)
    is_held[held_nodes] = True
    for dim, tag, tags, xyz, par, _elements in sorted(held, key=lambda h: (h[0], h[1])):
        if len(tags):
            gmsh.model.mesh.addNodes(dim, tag, (np.asarray(tags, dtype=np.int64) + node_shift).tolist(), xyz,
                                     par if dim == 2 else [])
    for _dim, tag, _tags, _xyz, _par, elements in sorted(held, key=lambda h: (h[0], h[1])):
        for et, etags, enodes in elements:
            nodes = np.asarray(enodes, dtype=np.int64)
            inside = nodes <= top
            moved = nodes.copy()
            moved[inside & is_held[np.minimum(nodes, top)]] += node_shift
            gmsh.model.mesh.addElementsByType(tag, int(et), (np.asarray(etags, dtype=np.int64) + elem_shift).tolist(),
                                              moved.tolist())


def load_kept(gmsh, ws: Path, kept: list[int]) -> list[int]:
    """LAD-fea-11: the kept parts' mesh read back onto the same entities; every other volume, with the faces,
    curves and corners bounding it, left with no mesh, to be meshed in this pass. A volume the file holds no
    element of is not kept, whatever the record says. Returns the volumes kept."""
    gmsh.merge(str(Path(ws) / KEEP_MSH))
    keep = {int(v) for v in kept} - set(empty_volumes(gmsh, sorted(int(v) for v in kept)))
    clear: set[tuple[int, int]] = set()
    for _d, v in gmsh.model.getEntities(3):
        if int(v) in keep:
            continue
        clear.add((3, int(v)))
        faces = [(2, abs(int(t))) for _d2, t in gmsh.model.getBoundary([(3, int(v))], oriented=False)]
        curves = ([(1, abs(int(t))) for _d2, t in gmsh.model.getBoundary(faces, combined=False, oriented=False)]
                  if faces else [])
        points = ([(0, abs(int(t))) for _d2, t in gmsh.model.getBoundary(curves, combined=False, oriented=False)]
                  if curves else [])
        clear.update(faces + curves + points)
    if clear:
        # volumes first, then faces, curves, corners: gmsh leaves a face's mesh in place while elements of a
        # volume not yet cleared still use its nodes. A part the file holds filled but not kept (a flat fill,
        # never kept) kept its faces' old triangles under the new mesh, and the solver files stopped on them
        # (o_fc_folding_chair, lab 28 Oct: 194 triangles on Part_1_Face_1 the face of no element)
        gmsh.model.mesh.clear(sorted(clear, key=lambda dt: (-dt[0], dt[1])))
    return sorted(keep)


#: MESH-7: the rule that fills each volume of parts meshed apart with only its own surface mesh in the model
FILL_ALONE_RULE = "MESH-7"


def set_aside_surfaces(gmsh) -> dict[int, list[tuple[int, object, object]]]:
    """Every surface's elements (type, tags, nodes - in gmsh's order), taken out of the model (MESH-7)."""
    aside: dict[int, list[tuple[int, object, object]]] = {}
    for _d, s_ in gmsh.model.getEntities(2):
        types, tags, nodes = gmsh.model.mesh.getElements(2, int(s_))
        if sum(len(t) for t in tags):
            aside[int(s_)] = [(int(et), tg, nd) for et, tg, nd in zip(types, tags, nodes, strict=True)]
            gmsh.model.mesh.removeElements(2, int(s_))
    return aside


def _put_back(gmsh, aside: dict, surface: int) -> None:
    for et, tags, nodes in aside.get(int(surface)) or []:
        gmsh.model.mesh.addElementsByType(int(surface), int(et), tags, nodes)


def crossing_surfaces(gmsh, surfaces: set[int], *, limit: int = 12) -> list[int]:
    """The surfaces whose surface meshes pass through each other (cad/crossings on the 2D mesh) - where a
    fill that failed on "facets intersect" went wrong when gmsh's message names no surface."""
    import numpy as np

    from meshpipeline.cad.crossings import find_crossings

    try:
        node_tags, xyz, _ = gmsh.model.mesh.getNodes()
        index = {int(t): k for k, t in enumerate(node_tags)}
        pts = np.asarray(xyz, dtype=float).reshape(-1, 3)
        tris, owner = [], []
        for s in sorted(surfaces):
            types, _tags, nodes = gmsh.model.mesh.getElements(2, s)
            for et, nd in zip(types, nodes, strict=True):
                if int(et) not in (2, 9):            # 3- or 6-node triangles: their corners
                    continue
                per = 3 if int(et) == 2 else 6
                arr = np.asarray(nd, dtype=np.int64).reshape(-1, per)[:, :3]
                tris.append(np.vectorize(index.get)(arr))
                owner.append(np.full(len(arr), s))
        if not tris:
            return []
        T = np.concatenate(tris)
        own = np.concatenate(owner)
        found = find_crossings(pts, T)
        hit: dict[int, int] = {}
        for a, b in found.pairs.tolist():
            for t in (own[a], own[b]):
                hit[int(t)] = hit.get(int(t), 0) + 1
        return [s for s, _n in sorted(hit.items(), key=lambda kv: -kv[1])[:limit]]
    except Exception:  # noqa: BLE001 - a search we cannot run names nothing
        return []


def surfaces_at_point(gmsh, text: str, surfaces: set[int], *, share: float = 1e-4) -> list[int]:
    """The surfaces at the point a gmsh error names ("... intersect at point (x,y,z)") - within `share`
    of the model's size, the nearest ones else - so a failed fill that names no surface still says where
    (fc_folding_chair, 24 Oct: "PLC Error: Two facets intersect at point (0.104,0.39,-0.146)")."""
    import math
    import re

    m = re.search(r"at point \(\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*,\s*([-+0-9.eE]+)\s*\)", text or "")
    if not m or not surfaces:
        return []
    p = [float(m.group(k)) for k in (1, 2, 3)]
    try:
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
        size = math.dist((x0, y0, z0), (x1, y1, z1)) or 1.0
        near = []
        for s in sorted(surfaces):
            q = gmsh.model.getClosestPoint(2, s, p)[0]
            near.append((math.dist(p, q[:3]), s))
        near.sort()
        within = [s for d, s in near if d <= share * size]
        return within or [s for _d, s in near[:2]]
    except Exception:  # noqa: BLE001 - a point we cannot place names nothing
        return []


def surfaces_named(text: str) -> list[int]:
    """The surface tags a gmsh error names ("... on surface 8", "No elements in surface 9")."""
    import re

    return sorted({int(m) for m in re.findall(r"surface (\d+)", text or "")})


#: The worst element the quality record (four decimals) still reads as above 0: an element under it reads
#: SICN 0.0, and the ladder calls the pass invalid (engines/fea_ladder.pass_facts) - so it is traced as
#: invalid too (fc_glass_frames' pane: flat tets of SICN 1.5e-5, no inverted one, and no surface named
#: for LAD-fea-6 in any of four passes).
DEGENERATE_SICN = 5e-5


def _faces_near(gmsh, points, face_tags: dict | None) -> list[str | None]:
    """LAD-fea-19's places in the CAD's words: the face (Part_k_Face_j, or Face_k by its tag) whose surface mesh
    node is nearest each point (model units)."""
    import numpy as np
    from scipy.spatial import cKDTree

    pts, owner = [], []
    for _d, s in gmsh.model.getEntities(2):
        _t, c, _p = gmsh.model.mesh.getNodes(2, s, includeBoundary=True)
        if len(c):
            pts.append(np.asarray(c, dtype=float).reshape(-1, 3))
            owner.append(np.full(len(pts[-1]), int(s)))
    if not pts or not len(points):
        return [None] * len(points)
    _dist, k = cKDTree(np.vstack(pts)).query(np.asarray(points, dtype=float))
    tags = np.concatenate(owner)[np.atleast_1d(k)]
    by_tag: dict[int, str] = {}
    for name, ts in (face_tags or {}).items():
        for t in ts:
            by_tag.setdefault(int(t), str(name))
    return [by_tag.get(int(t), f"Face_{int(t)}") for t in tags]


def bad_surfaces(gmsh, tags, qualities, *, floor: float = 0.0, skip=()) -> list[int]:
    """The CAD surfaces the invalid elements (quality not above 0) touch: their nodes on a surface,
    or on a curve or corner of one - where LAD-fea-6 meshes the next pass the other way.

    A SLIVER LOCKED BETWEEN TWO FACES (LAD-fea-6) - an element whose four corners all lie on two
    surfaces, none inside - names only the second of the two: two faces facing each other across a
    wall one element thick (fc_glass_frames' 10 mm pane at 7.5 mm, faces 5 and 6) get the same surface
    mesh, node across from node, and every four of them make a flat tet no optimiser can move. Meshing
    BOTH the other way mirrors them again; meshing one breaks the mirror (worst SICN 1.5e-5 -> 0.22)."""
    out: set[int] = set()
    locked: set[tuple[int, int]] = set()
    loose: set[int] = set()
    skipped = {int(t) for t in skip}
    bad = [int(t) for t, q in zip(tags, qualities, strict=True) if q <= floor and int(t) not in skipped][:TRACE_BAD]
    for t in bad:
        _etype, nodes, _dim, _tag = gmsh.model.mesh.getElement(t)
        mine: set[int] = set()
        corners = []
        for k, n in enumerate(nodes):
            _xyz, _par, dim, ent = gmsh.model.mesh.getNode(int(n))
            if k < 4:
                corners.append((int(dim), int(ent)))
            if dim == 2:
                mine.add(int(ent))
            elif dim in (0, 1):
                up = [int(c) for c in gmsh.model.getAdjacencies(dim, int(ent))[0]]
                if dim == 0:
                    up = [int(s) for c in up for s in gmsh.model.getAdjacencies(1, c)[0]]
                mine.update(up)
        faces = {e for d, e in corners}
        if all(d == 2 for d, _e in corners) and len(faces) == 2:
            a, b = sorted(faces)
            locked.add((a, b))
        else:
            loose.update(mine)
        out.update(mine)
    # the first face of each locked pair keeps its mesh, unless another invalid element touches it too
    keep = {a for a, _b in locked} - loose - {b for _a, b in locked}
    return sorted((out - keep) | alike_seconds(gmsh, locked))


#: Two faces are alike (same kind, area and gap to their partner) to this share of their area / the part
_ALIKE = 1e-6


def alike_seconds(gmsh, locked) -> set[int]:
    """LAD-fea-6: THE PAIRS ALIKE A LOCKED PAIR. Faces the same as a pair that locked a sliver (the same kind
    and area, the same distance apart) mesh the same way and lock their own as soon as sizes move: twelve
    alike panes in fc_glass_frames took one pass each, pass after pass (6, then 3, then 1). The second face of
    every alike pair is named with them, so one pass breaks every mirror. Best effort: nothing when the
    model cannot be measured."""
    import numpy as np

    if not locked:
        return set()
    try:
        tags = sorted(int(t) for _d, t in gmsh.model.getEntities(2))
        info = {t: (float(gmsh.model.occ.getMass(2, t)), np.asarray(gmsh.model.occ.getCenterOfMass(2, t), dtype=float),
                    str(gmsh.model.getType(2, t))) for t in tags}
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
        diag = math.dist((x0, y0, z0), (x1, y1, z1)) or 1.0
    except Exception:  # noqa: BLE001 - no geometry to compare: the locked pairs alone
        return set()
    out: set[int] = set()
    for a, b in sorted(locked):
        area, kind = info[a][0], info[a][2]
        gap = float(np.linalg.norm(info[a][1] - info[b][1]))
        same = [t for t in tags if info[t][2] == kind and abs(info[t][0] - area) <= _ALIKE * max(area, 1e-300)]
        for i, s in enumerate(same):
            for q in same[i + 1:]:
                if abs(float(np.linalg.norm(info[s][1] - info[q][1])) - gap) <= _ALIKE * diag:
                    out.add(q)
    return out


def _peak_rss_mb() -> float | None:
    """This process's peak resident memory (MB), or None where the platform does not say. Read as
    /proc's VmHWM, which starts afresh at exec: getrusage's ru_maxrss carries the parent's peak
    across fork and exec, so a mesher started by a planner that peaked at 10 GB read 10 GB."""
    try:
        with open("/proc/self/status", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return round(float(line.split()[1]) / 1024.0, 1)
    except (OSError, ValueError):
        return None
    return None


#: A staged face or solid is the sidecar's when its area (volume) agrees to this share and its centre
#: to this share of the model's size.
_SAME_SIZE, _SAME_PLACE = 1e-6, 1e-6


def staged_tags(gmsh, sidecar: dict) -> tuple[dict[int, int], dict[int, int]]:
    """gmsh's tag of each sidecar surface and volume (index, 0-based). gmsh numbers the faces and
    solids of a B-rep it reads in OpenCASCADE's MapShapes order - the sidecar's - and every one is
    checked by its area (volume) and centre; should the order not hold, each is tied to the nearest
    by both, and said."""
    import numpy as np

    x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(-1, -1)
    diag = math.dist((x0, y0, z0), (x1, y1, z1)) or 1.0

    def tie(dim: int, rows: list[dict], key: str, among=None) -> dict[int, int]:
        tags = sorted(t for _d, t in gmsh.model.getEntities(dim))
        got = {t: (float(gmsh.model.occ.getMass(dim, t)), np.asarray(gmsh.model.occ.getCenterOfMass(dim, t)))
               for t in tags}

        def gap(t: int, row: dict) -> float:
            m, c = got[t]
            want = float(row.get(key) or 0.0)
            return (abs(m - want) / max(abs(want), 1e-300)
                    + float(np.linalg.norm(c - np.asarray(row.get("centroid_m") or [0, 0, 0], dtype=float))) / diag)

        if len(tags) == len(rows) and all(gap(tags[k], r) <= _SAME_SIZE + _SAME_PLACE for k, r in enumerate(rows)):
            return {k: tags[k] for k in range(len(rows))}
        print(f"[GMSH-FEA] the staged assembly's {'faces' if dim == 2 else 'solids'} are not in the sidecar's "
              "order - tied by size and place", file=sys.stderr)
        # ONE TO ONE, closest first, each among the entities of its own parts (two parts' faces where
        # they touch have the same size and place: only the part tells them apart)
        cands = sorted((gap(t, r), k, t) for k, r in enumerate(rows)
                       for t in (among(r) if among else tags) if t in got)
        out: dict[int, int] = {}
        used: set[int] = set()
        for _g, k, t in cands:
            if k not in out and t not in used:
                out[k] = t
                used.add(t)
        return out

    vols = sidecar.get("volumes") or []
    volume_tag = tie(3, vols, "volume_m3")
    owned: dict[int, set[int]] = {}
    for k, row in enumerate(vols):
        if k in volume_tag:
            bound = {abs(int(t)) for _d, t in gmsh.model.getBoundary([(3, volume_tag[k])], oriented=False)}
            for p in row.get("parts") or []:
                owned.setdefault(int(p), set()).update(bound)

    def own_faces(row: dict) -> set[int]:
        parts = set()
        for nm in row.get("names") or []:
            try:
                parts.add(int(str(nm).split("_")[1]))
            except (IndexError, ValueError):
                pass
        return set().union(*(owned.get(p, set()) for p in parts)) if parts else set()

    return tie(2, sidecar.get("surfaces") or [], "area_m2", among=own_faces), volume_tag


def assembly_summary(asm: dict, sidecar: dict, prep) -> dict:
    """What the delivery says of an assembly: how the parts are joined, each part with its element
    count, every joint as written, and the notes."""
    choices = [c for c in sidecar.get("joints") or [] if isinstance(c, dict)]
    return {"connection": asm.get("connection"), "mode": sidecar.get("mode"),
            "parts": [{"id": p["id"], "name": p["name"], "elements": p["last"] - p["first"] + 1} for p in prep.parts],
            "joints": [{"name": j.name, "kind": j.kind, "parts": [f"Part_{j.parts[0]}", f"Part_{j.parts[1]}"],
                        "slave": j.sides[0].name, "master": j.sides[1].name, "overlap": j.overlap,
                        **({"pair": j.pair} if j.pair else {}),
                        **({"reach_m": j.reach} if j.reach else {})}
                       for j in prep.joints],
            # PLAN-fea-19/20: every pair's type and every overlap's owner, as staged, with the reason
            "pairs": [{k: c.get(k) for k in ("key", "parts", "kind", "type", "source", "why", "keep", "keep_source",
                                             "keep_why", "reach_mm") if c.get(k) is not None} for c in choices],
            "joint_counts": dict(sidecar.get("joint_counts") or {}),
            # a part with no elements of its own: wholly inside another, so fused with it (bonded)
            "absorbed": [p["id"] for p in sidecar.get("parts") or []
                         if p["id"] not in {q["id"] for q in prep.parts}],
            "interfaces": len(sidecar.get("interfaces") or []),
            "faces": len(prep.faces), "notes": list(sidecar.get("notes") or [])}


#: MESH-4: millimetres per metre - the scale the staged solid is meshed again at when it could not be
#: meshed in metres
MM_PER_M = 1000.0
#: MESH-4: the line that says the mesh was built at the CAD's millimetre scale (quality.json says it too)
MM_SCALE = "[GMSH-FEA] MESHED AT MILLIMETRE SCALE"
#: the rule that meshes a CAD solid at its own scale after the metre build failed
MM_SCALE_RULE = "MESH-4"


class NoSolid(Exception):
    """The staged file holds no solid volume."""


class FillFailed(Exception):
    """The surface mesh or the fill failed: the gmsh error, the surfaces it went wrong on, and the
    staged tags (an assembly's sidecar ties, read once at the metre scale)."""

    def __init__(self, exc: BaseException, named: list[int], face_tags: dict | None, tags: dict,
                 hollow: list[int] | None = None):
        super().__init__(str(exc))
        self.exc, self.named, self.face_tags, self.tags, self.hollow = exc, named, face_tags, tags, hollow or []

    def report(self, ws) -> None:
        """The lines (and the file) the driver reads the failure's surfaces from (LAD-fea-6, MESH-2)."""
        if self.hollow:
            print(f"{EMPTY_VOLUMES} {','.join(str(v) for v in self.hollow)}", file=sys.stderr)
        print(f"{BAD_SURFACES} {','.join(str(s) for s in self.named)}", file=sys.stderr)
        print(f"{BAD_FACES} {','.join(face_names_of(self.named, self.face_tags))}", file=sys.stderr)
        note_failure(ws, self.named, face_names_of(self.named, self.face_tags), None if self.hollow else self.exc)


def scaled_plan(plan: dict, k: float) -> dict:
    """The plan with every length (base size, zone sizes and reaches, thin-spot balls) times `k`: the
    plan as the size fields read it in a model `k` times the metre one (MESH-4)."""
    if k == 1.0:
        return plan
    out = dict(plan)
    out["base_size_m"] = float(plan["base_size_m"]) * k
    zones = []
    for z in plan.get("zones") or []:
        z = dict(z)
        for key in ("size_m", "reach_m", "radius_m"):
            if z.get(key) is not None:
                z[key] = float(z[key]) * k
        if z.get("at_m") is not None:
            z["at_m"] = [float(v) * k for v in z["at_m"]]
        zones.append(z)
    out["zones"] = zones
    # the cusps where MESH-24 reads them (in the model's units)
    if plan.get("cusps"):
        out["cusps"] = [{**c, "at_m": [float(v) * k for v in c["at_m"]]} if c.get("at_m") is not None else dict(c)
                        for c in plan["cusps"]]
    return out


def to_m(gmsh, scale: float) -> None:
    """Every mesh node of a model meshed `scale` times the metre one, back in metres (MESH-4)."""
    s = 1.0 / float(scale)
    gmsh.model.mesh.affineTransform([s, 0.0, 0.0, 0.0, 0.0, s, 0.0, 0.0, 0.0, 0.0, s, 0.0])
    print(f"{MM_SCALE} (nodes scaled by {s:g} back to metres)", file=sys.stderr)


#: MESH-5: the rule that drops a face's repeated triangles before the fill
REPEATED_TRIANGLES_RULE = "MESH-5"


def drop_repeated_triangles(gmsh, surfaces) -> dict[int, int]:
    """MESH-5: A FACE WHOSE SURFACE MESH REPEATS A TRIANGLE. gmsh's periodic mesher can lay the same three
    nodes down twice where a seam runs into a pole (nakuja_rocket's nose cone, Part_2_Face_5: an interior
    node placed just across the seam, at u = -0.017, beside the apex), and the fill then refuses the
    boundary ("Found two duplicated facets", "overlapping facets on surface 5 surface 5") whatever the 2D
    algorithm or the scale. A copy adds no surface, so one is dropped; and when the one left is a FLAP - an
    edge of it bounds no other triangle of the part's surface, so the pair was a fold out and back over
    nothing (the nose cone: edges used 1, 3 and 1 times) - it is dropped too: the surface closes without
    it, and a triangle no element has as a face would stop the solver files. A surface mesh with no repeat
    - every one the fill accepts - is left untouched. Returns {surface: triangles dropped}."""
    import numpy as np

    faces: dict[int, tuple] = {}
    for s in sorted(int(t) for t in surfaces):
        types, tags, nodes = gmsh.model.mesh.getElements(2, s)
        if len(types) != 1 or int(types[0]) != 2:          # only a face of plain 3-node triangles
            continue
        tri = np.asarray(nodes[0], dtype=np.int64).reshape(-1, 3)
        _u, first, count = np.unique(np.sort(tri, axis=1), axis=0, return_index=True, return_counts=True)
        if len(first) < len(tri):
            faces[s] = (tri, np.asarray(tags[0]), first, count)
    if not faces:
        return {}
    # how many triangles of the part's surface use each edge, every triangle counted once
    edge_use: dict[tuple[int, int], int] = {}
    for s in sorted(int(t) for t in surfaces):
        types, _tags, nodes = gmsh.model.mesh.getElements(2, s)
        for et, nd in zip(types, nodes, strict=True):
            if int(et) != 2:
                continue
            for a, b, c in np.unique(np.sort(np.asarray(nd, dtype=np.int64).reshape(-1, 3), axis=1), axis=0).tolist():
                for e in ((a, b), (b, c), (a, c)):
                    edge_use[e] = edge_use.get(e, 0) + 1
    dropped: dict[int, int] = {}
    for s, (tri, tags, first, count) in faces.items():
        keep = []
        for k, n in zip(first.tolist(), count.tolist(), strict=True):
            if n > 1:
                a, b, c = sorted(int(v) for v in tri[k])
                if any(edge_use.get(e, 0) < 2 for e in ((a, b), (b, c), (a, c))):
                    continue                               # a flap: no copy is kept
            keep.append(k)
        keep.sort()
        gmsh.model.mesh.removeElements(2, s)
        gmsh.model.mesh.addElementsByType(s, 2, [int(t) for t in tags[keep]], [int(v) for v in tri[keep].ravel()])
        dropped[s] = int(len(tri) - len(keep))
    print(f"[GMSH-FEA] repeated surface triangles dropped {dropped} ({REPEATED_TRIANGLES_RULE})", file=sys.stderr)
    return dropped


def micro_curves_one_segment(gmsh, skip: set[int] | None = None) -> list[int]:
    """MESH-4: every CAD curve shorter than PLAN-fea-12's micro length (cad/fea_measure.MICRO_FRACTION of
    the model's diagonal) meshed as ONE segment. gmsh gives a curved edge at least two, and on a curve a
    few nanometres long the node between them lies on the chord: the face beside it gets a flat triangle
    folded onto its neighbour's ("overlapping facets", dihedral 1.8e-5 degrees - libredrive_pulley_housing's
    24 nm edges where a half-hole grazes the bore). THE PART'S diagonal: in an assembly, the smallest solid
    the curve bounds - the whole model's would make every curve under a millimetre one segment in a 945 mm
    assembly (ox_mc_lid: 7,533 curves, on screws planned at 0.05 mm), against the plan. A single solid's is
    the model's, as before. `skip`: curves a MESH-9 compound meshes through (no segment of their own).
    Returns the curves."""
    from meshpipeline.cad.fea_measure import MICRO_FRACTION

    def diag(dim: int, tag: int) -> float:
        x0, y0, z0, x1, y1, z1 = gmsh.model.getBoundingBox(dim, tag)
        return math.dist((x0, y0, z0), (x1, y1, z1))

    whole = diag(-1, -1)
    solids = {int(v): diag(3, int(v)) for _d, v in gmsh.model.getEntities(3)}
    single = len(solids) <= 1

    def limit(c: int) -> float:
        if single:
            return MICRO_FRACTION * whole
        sizes = [solids[int(v)] for s in gmsh.model.getAdjacencies(1, c)[0]
                 for v in gmsh.model.getAdjacencies(2, int(s))[0] if int(v) in solids]
        return MICRO_FRACTION * (min(sizes) if sizes else whole)

    skip = set(skip or ())
    short = [int(c) for _d, c in gmsh.model.getEntities(1)
             if int(c) not in skip and float(gmsh.model.occ.getMass(1, c)) < limit(int(c))]
    for c in short:
        gmsh.model.mesh.setTransfiniteCurve(c, 2)
    return short


def _source(ftw: dict) -> str:
    """The engine line the solver files carry."""
    if not ftw:
        return "Hexera gmsh engine"
    return f"Hexera gmsh engine + {ftw.get('version') or 'fTetWild'} (LAD-fea-9: {', '.join(ftw.get('parts') or [])})"


def _start_exports(ws: Path, solid, deck: dict, ftw: dict):
    """A single part's Nastran and Ansys files, started beside the deck (fea_writers.start_all: written in their own
    processes while the mesh is measured); never raises - what cannot start is written at result(), as before."""
    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
    from meshpipeline.engines import fea_writers
    names: dict[str, str] = deck.get("cad_face_names") or {}
    units, source = str(COMPLETED_MESH_UNIT.value), _source(ftw)
    kw = {"cad_names": names, "units": units, "source": source}
    try:
        return fea_writers.start_all(ws, solid, cad_names=names, units=units, source=source)
    except Exception as exc:  # noqa: BLE001 - written one after the other instead
        print(f"[GMSH-FEA] solver files written in this process ({type(exc).__name__})", file=sys.stderr)
        return fea_writers.Started(Path(ws), [], kw, solid)


def rung_volumes(run: dict, vols: list[int], part_volumes: dict[str, list[int]] | None) -> list[int]:
    """LAD-fea-9: the volumes fTetWild meshes - the parts the plan names (plan["mesh"]["ftetwild"]
    ["parts"]), every volume when it names none (a single part, or every part of an assembly)."""
    parts = ((run or {}).get("ftetwild") or {}).get("parts")
    if not parts or not part_volumes:
        return sorted(vols)
    picked = {int(v) for p in parts for v in part_volumes.get(f"Part_{int(p)}") or []}
    return sorted(v for v in vols if v in picked) or sorted(vols)


def last_rung(gmsh, ws: Path, plan: dict, geom: Path, built: dict, asm, sidecar: dict, *, order: int,
              tick: Ticker, fell_back: str = "", scale: float = 1.0) -> dict:
    """LAD-fea-9: fTetWild's mesh of the rung's volumes, written into the model gmsh meshed the other parts
    in (engines/fea_tetwild.mesh_into). Returns the rung's record for quality.json."""
    from meshpipeline.engines import fea_tetwild as TW
    from meshpipeline.engines.determinism import job_cpus

    vols, surfaces = built["vols"], built["surfaces"]
    # each gmsh volume tag -> its solid (MapShapes order), each face index -> its gmsh surface and name
    if asm:
        volume_index = {int(t): int(k) for k, t in built["volume_tag"].items()}
        surface_tag_of = {int(k): int(t) for k, t in built["surface_tag"].items()}
        names = [str((row.get("names") or [f"Face_{k + 1}"])[0]) for k, row in enumerate(sidecar.get("surfaces") or [])]
    else:
        volume_index = {int(v): k for k, v in enumerate(sorted(vols))}
        surface_tag_of = {k: k + 1 for k in range(len(surfaces))}
        names = [f"Face_{k + 1}" for k in range(len(surfaces))]
    # fTetWild's own output is the sign of progress while it runs (the ticker would hide a stuck one)
    tick.stop()
    # the model was built `scale` times its metres and its mesh is back in metres now (MESH-4's to_m): fTetWild's
    # parts go in in metres too
    info = TW.mesh_into(gmsh, ws, plan, geom, built["rung_volumes"], volume_index=volume_index,
                        surface_tag_of=surface_tag_of, names=names, order=order, workers=job_cpus(),
                        model_scale=float(scale))
    info["tied"] = bool(built.get("gmsh_volumes"))
    info["gmsh_parts"] = len(built.get("gmsh_volumes") or [])
    if fell_back:
        info["gmsh_failed_again"] = fell_back
    info["words"] = TW.words(info)
    return info


def rung_build(gmsh, ws: Path, plan: dict, geom: Path, asm: dict | None, sidecar: dict, *,
               scale: float = 1.0, tags: dict | None = None) -> dict:
    """LAD-fea-9's build: gmsh meshes the parts fTetWild does not take (or keeps them from an earlier pass,
    LAD-fea-11); should it fail on them in this pass too, every part goes to fTetWild (said as "fell_back").
    Raises NoSolid only."""
    try:
        return build_volume(gmsh, ws, plan, geom, asm, sidecar, scale=scale, tags=tags, rung="named")
    except FillFailed as first:
        said = f"{type(first.exc).__name__}: {str(first.exc)[:300]}"
        print(f"[FTETWILD] gmsh failed on the other parts too ({said}) - every part goes to fTetWild",
              file=sys.stderr)
        gmsh.clear()
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 0)
        return {**build_volume(gmsh, ws, plan, geom, asm, sidecar, rung="all"), "fell_back": said}


def joint_surfaces(gmsh, sidecar: dict, surface_tag: dict[int, int], volume_tag: dict[int, int],
                   face_tags: dict[str, list[int]] | None) -> set[int]:
    """MESH-9's protected surfaces: every surface of a joint between parts - the fused interfaces of a
    bonded assembly, a bonded pair's shared surfaces, and the faces of a tie or contact pair."""
    if not sidecar:
        return set()
    out = interface_surfaces(gmsh, sidecar, volume_tag)
    for pair in sidecar.get("pairs") or []:
        out |= {int(surface_tag[int(k)]) for k in pair.get("surfaces") or [] if int(k) in surface_tag}
        for names in (pair.get("faces") or {}).values():
            out |= {int(t) for n in names or [] for t in (face_tags or {}).get(str(n)) or []}
    return out


def build_volume(gmsh, ws: Path, plan: dict, geom: Path, asm: dict | None, sidecar: dict, *,
                 scale: float = 1.0, tags: dict | None = None, rung: str | None = None) -> dict:
    """_build, with MESH-9's tiny-face merges; should a build with merges fail on a surface a merge
    meshes, the same build again without them (a merge never costs a part the mesh it had)."""
    try:
        return _build(gmsh, ws, plan, geom, asm, sidecar, scale=scale, tags=tags, rung=rung,
                      tiny=rung is None and not _AS_DRAWN[0])
    except FillFailed as exc:
        merged = {t for d, t in getattr(exc, "tiny_members", []) if d == 2}
        if not merged or not (set(exc.named) & merged or not exc.named):
            raise
        print(f"[GMSH-FEA] the build with tiny faces merged failed on them ({str(exc.exc)[:200]}) - built again "
              f"with every face as drawn ({TINY.RULE})", file=sys.stderr)
        gmsh.clear()
        return _build(gmsh, ws, plan, geom, asm, sidecar, scale=scale, tags=exc.tags if asm else tags, rung=rung,
                      tiny=False)


def _build(gmsh, ws: Path, plan: dict, geom: Path, asm: dict | None, sidecar: dict, *,
           scale: float = 1.0, tags: dict | None = None, rung: str | None = None, tiny: bool = False) -> dict:
    """Read the staged solid (`scale` times its metres: OpenCASCADE's own similarity as it reads), size it
    by the plan at that scale, and mesh its surfaces and its volume. Returns what the rest of the mesh
    run reads; raises NoSolid, or FillFailed with the surfaces it went wrong on. `tags`: an assembly's
    sidecar ties from an earlier read (the same file read at another scale has the same entities). Read
    at any scale but metres (MESH-4, after a failure) its micro curves are one segment each. `rung`
    (LAD-fea-9): "named" leaves the parts the plan gives fTetWild unmeshed and meshes the others, alone,
    as every pass meshes them; "all" meshes none - fTetWild takes every part (`rung_volumes`)."""
    run = plan.get("mesh") or {}
    gmsh.model.add("fea")
    gmsh.option.setNumber("Geometry.OCCScaling", float(scale))
    try:
        gmsh.model.occ.importShapes(str(geom))
    finally:
        gmsh.option.setNumber("Geometry.OCCScaling", 1.0)
    gmsh.model.occ.synchronize()
    vols = [t for _, t in gmsh.model.getEntities(3)]
    if not vols:
        raise NoSolid()
    surfaces = {t for _, t in gmsh.model.getEntities(2)}
    gmsh.model.addPhysicalGroup(3, vols, name="solid")
    gmsh.model.addPhysicalGroup(2, sorted(surfaces), name="free")
    sized = scaled_plan(plan, scale)
    gmsh.option.setNumber("Mesh.MeshSizeMax", float(sized["base_size_m"]))
    face_tags: dict[str, list[int]] | None = None
    surface_tag: dict[int, int] = {}
    volume_tag: dict[int, int] = {}
    if not asm:
        # MESH-8 FOR A SINGLE PART: the opened solid's faces sized and named for the CAD faces they came from
        origin = single_skin_origin(ws)
        if origin:
            face_tags = {f"Face_{o}": [k] for k, o in enumerate(origin, start=1) if k in surfaces}
    if asm:
        # tied by area and centre against the sidecar's metres: read once, at the metre scale
        if tags is None:
            surface_tag, volume_tag = staged_tags(gmsh, sidecar)
        else:
            surface_tag, volume_tag = tags["surface_tag"], tags["volume_tag"]
        face_tags = {}
        for k, row in enumerate(sidecar.get("surfaces") or []):
            for nm in row.get("names") or []:
                if k in surface_tag:
                    face_tags.setdefault(str(nm), []).append(surface_tag[k])
    part_volumes: dict[str, list[int]] | None = None
    if asm:
        part_volumes = {}
        for k, row in enumerate(sidecar.get("volumes") or []):
            for p in row.get("parts") or []:
                if k in volume_tag:
                    part_volumes.setdefault(f"Part_{int(p)}", []).append(volume_tag[k])
    tied = {"surface_tag": surface_tag, "volume_tag": volume_tag}
    # MESH-9: A FACE OR EDGE FAR BELOW THE ELEMENT SIZE THERE is meshed as part of its smooth neighbour
    # (gmsh compounds on the model; the CAD file is never changed). Nothing tiny: nothing set, the same mesh
    # LAD-fea-11: what an earlier pass kept (read back below); its parts' faces are this pass's to keep, never
    # to merge (MESH-9 `frozen`): a kept mesh is the mesh pass 1 made, face for face
    meta = (kept_for(ws, run) if asm and rung != "all" and str((sidecar or {}).get("mode") or "") in ("tie", "contact")
            else None)
    same_scale = meta is not None and float(meta.get("scale") or 1.0) == float(scale)
    frozen = ({abs(int(t)) for v in meta["kept_volumes"] if v in set(vols)
               for _d, t in gmsh.model.getBoundary([(3, int(v))], oriented=False)} if meta and same_scale else set())
    merges: dict = {}
    if tiny:
        merges = TINY.plan_merges(gmsh, sized, face_tags=face_tags,
                                  protected=joint_surfaces(gmsh, sidecar, surface_tag, volume_tag, face_tags)
                                  if asm else set(), frozen=frozen)
        TINY.apply(gmsh, merges)
    whole = set(TINY.members(merges)) if TINY.active(merges) else None
    micro: list[int] = []
    if scale != 1.0:
        micro = micro_curves_one_segment(gmsh, skip={t for d, t in whole or () if d == 1})
        if micro:
            print(f"[GMSH-FEA] micro curve(s) {micro[:20]} meshed as one segment each (MESH-4)", file=sys.stderr)
    # MESH-24: A CAD EDGE FAR SHORTER THAN THE ELEMENTS BESIDE IT gets elements of its own length there (not on
    # the fTetWild rung's build, which sizes from the plan alone); nothing short: no field, the same mesh
    short: dict = {}
    if rung is None and not _NO_SHORT[0]:
        from meshpipeline.engines.gmsh import fea_short as SHORT

        short = SHORT.plan_short(gmsh, sized, face_tags=face_tags,
                                 skip={t for d, t in whole or () if d == 1} | set(micro),
                                 skip_faces={t for d, t in whole or () if d == 2})
        if short.get("edges"):
            _SHORT_USED[0] = True
            print(f"[GMSH-FEA] {len(short['edges'])} short CAD edge(s) or narrow face(s) sized at their own size "
                  f"({SHORT.RULE}; {short.get('left', 0)} left as drawn by the budget)", file=sys.stderr)
    note_stage(ws, "sizing", "setting the element sizes")
    _VOLUME_SIZED[0] = False
    bg = size_fields(gmsh, sized, surfaces, face_tags, part_volumes, whole=whole, short=short)
    for m in _MARK_EDGES:
        print(f"[GMSH-FEA] mark asked along the edge: {m['made']} ({m['curves']} CAD curve(s)) (VER-mark35)",
              file=sys.stderr)
    # A RETURNED STEP'S MESH-SIZE HINTS (engines/gmsh/staged_hints.py), when the run staged them for these exact
    # bytes: under one Min with the plan's own field, so a hint only refines the faces it names. None staged:
    # nothing here touches gmsh, the same mesh
    from meshpipeline.engines.gmsh import staged_hints as HINTS
    bg, hinted = HINTS.apply(gmsh, ws, scale=scale, background=bg, log_prefix="[GMSH-FEA]")
    if hinted is not None:
        _HINTED[0] = hinted
    if bg is not None:
        gmsh.model.mesh.field.setAsBackgroundMesh(bg)
    _FILLED[0] = algorithm_3d(run)
    if _VOLUME_SIZED[0] and _FILLED[0] == "hxt":
        # MESH-25's measured exception: HXT does not read a size held through a VOLUME (a part's own base,
        # PLAN-fea-17) - the inside of such a part came out 1.6 times coarser than its base (13 Nov) - so a model
        # with one is filled by Delaunay, which does
        _FILLED[0] = "delaunay"
        gmsh.option.setNumber("Mesh.Algorithm3D", ALGORITHMS_3D["delaunay"])
        print("[GMSH-FEA] a part's own base size is held through its volume, which HXT does not read - filled "
              f"with Delaunay ({HXT_RULE})", file=sys.stderr)
    remesh = {int(s) for s in run.get("remesh_surfaces") or []}
    # LAD-fea-9, THE LAST RUNG: fTetWild's parts are left unmeshed; gmsh meshes only the others (their own
    # surfaces, each volume alone), exactly as a pass meshes them. Without a rung nothing here changes
    rung_vols: list[int] = []
    # LAD-fea-11: THE PARTS AN EARLIER PASS FILLED ARE KEPT (parts meshed apart): read back, and only the others
    # meshed in this pass. Without a kept file nothing here changes
    kept: list[int] = []
    kept_tiny: dict = {}
    if meta is not None and same_scale:
        # LAD-fea-13: a kept part the refinement after the rung makes finer is meshed again in this pass
        again = {int(v) for q in ((run.get("keep") or {}).get("remesh_parts") or [])
                 for v in (part_volumes or {}).get(f"Part_{int(q)}") or []}
        kept = [v for v in meta["kept_volumes"] if v in set(vols) and v not in again]
        if kept:
            kept = load_kept(gmsh, ws, kept)
            mine = {abs(int(t)) for v in kept for _d, t in gmsh.model.getBoundary([(3, int(v))], oriented=False)}
            kept_tiny = TINY.restricted(gmsh, meta.get("tiny"), mine)
            print(f"[GMSH-FEA] {len(kept)} part volume(s) kept from the pass before; meshing the other "
                  f"{len(vols) - len(kept)} ({KEEP_RULE})", file=sys.stderr)
    # MESH-9 on the finished mesh (curving, fold-in, the record): this pass's merges and the kept parts'
    after = TINY.united(merges, kept_tiny)
    if rung is not None or kept:
        rung_vols = [] if rung is None else (sorted(vols) if rung == "all" else rung_volumes(run, vols, part_volumes))
        # a part gmsh filled in a later pass is kept as gmsh filled it: fTetWild never meshes it a second time
        rung_vols = [v for v in rung_vols if v not in set(kept)]
        rest = [v for v in vols if v not in rung_vols and v not in set(kept)]
        # the parts that failed before are filled last: a fill that fails stops the pass's fills
        before = {int(v) for v in ((meta or {}).get("failed_volumes") or [])}
        rest = [v for v in rest if int(v) not in before] + [v for v in rest if int(v) in before]
        all_vols, all_surfaces = vols, surfaces
        if not rest:
            if rung is None:
                return {"vols": vols, "surfaces": surfaces, "face_tags": face_tags, "surface_tag": surface_tag,
                        "volume_tag": volume_tag, "part_volumes": part_volumes, "micro_curves": micro,
                        "repeated_triangles": {}, "kept_volumes": kept,
                        **({"tiny": after} if TINY.active(after) else {})}
            return {"vols": vols, "surfaces": surfaces, "face_tags": face_tags, "surface_tag": surface_tag,
                    "volume_tag": volume_tag, "part_volumes": part_volumes, "micro_curves": micro,
                    "repeated_triangles": {}, "rung_volumes": rung_vols,
                    "gmsh_volumes": sorted(v for v in vols if v not in rung_vols), "kept_volumes": kept}
        everything = gmsh.model.getEntities()
        gmsh.model.setVisibility(everything, 0)
        gmsh.model.setVisibility([(3, int(v)) for v in rest], 1, recursive=True)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 1)
        vols = rest
        surfaces = {abs(int(t)) for v in rest for _d, t in gmsh.model.getBoundary([(3, v)], oriented=False)} & surfaces
    # LAD-fea-8: after a surface stage that stalled, gmsh's first mesh of every face is kept (its repeats
    # dropped below, MESH-5) rather than thrown away for a MeshAdapt run that never ends
    apply_surface_switch(gmsh, run)
    note_stage(ws, "surface", "meshing the surfaces")
    # gmsh's surface stage throws away every volume's mesh: the kept parts' are held aside through it, and no
    # node is numbered afresh meanwhile (the held elements name their curves' nodes by tag; the fill numbers all)
    renumber = gmsh.option.getNumber("Mesh.Renumber")
    if kept:
        gmsh.option.setNumber("Mesh.Renumber", 0)
    held = hold_volumes(gmsh, kept) if kept else []
    # MESH-9: a tiny face merged into its neighbour may rightly hold no triangle of its own
    drawn = surfaces - {int(s) for s in (merges.get("faces") or {})}
    try:
        empty = surface_mesh(gmsh, drawn, remesh,
                             workers=surface_workers(gmsh, run, tiny=TINY.active(merges), rung=rung is not None))
    except Exception as exc:
        # A SURFACE NO 2D ALGORITHM COULD MESH ("Impossible to mesh periodic surface 26"): gmsh stops
        # there - the surface it names and every one it left empty are where it went wrong
        named = sorted({s for s in surfaces_named(str(exc)) if s in surfaces}
                       | set(_empty_surfaces(gmsh, drawn) if not surfaces_named(str(exc)) else []))
        raise _tiny_failed(FillFailed(exc, named, face_tags, tied), whole) from exc
    finally:
        if held:
            give_back_volumes(gmsh, held)
        gmsh.option.setNumber("Mesh.Renumber", renumber)
    # MESH-9: a compound's nodes back exactly on their CAD face or curve, with their parameters there
    TINY.settle_nodes(gmsh, merges)
    repeated = drop_repeated_triangles(gmsh, surfaces)
    try:
        note_stage(ws, "volume", "filling the solid with elements")
        if asm and str((sidecar or {}).get("mode") or "") in ("tie", "contact"):
            fill_each_volume(gmsh, vols)
        else:
            gmsh.model.mesh.generate(3)
    except Exception as exc:
        if isinstance(exc, PartsFailed):
            # LAD-fea-11: every other part was filled - kept, with the parts kept before, for the next pass
            keep_filled(gmsh, ws, (all_vols if (rung is not None or kept) else vols), exc.volumes, rung_vols,
                        scale=scale, tied=tied, part_volumes=part_volumes,
                        untried=[v for v in vols if int(v) not in set(exc.attempted)], tiny=after)
        # the surfaces the fill failed on, for the next pass (LAD-fea-6)
        named = sorted(set(empty) | {s for s in surfaces_named(str(exc)) if s in surfaces})
        if not named:
            # the error names a point, not a surface: the surfaces there - else the surfaces whose
            # surface meshes pass through each other (the "facets intersect" a fill reports)
            named = surfaces_at_point(gmsh, str(exc), surfaces) or crossing_surfaces(gmsh, surfaces)
        raise _tiny_failed(FillFailed(exc, named, face_tags, tied), whole) from exc
    # A VOLUME LEFT EMPTY is a failed fill, not a mesh (fc_computer_desk, 24 Oct: "No elements in
    # volume 5", then the deck writer crashed on the faces of a part with no elements): said with
    # its surfaces, as a fill failure is, and never delivered
    hollow = empty_volumes(gmsh, vols)
    if hollow:
        if asm and str((sidecar or {}).get("mode") or "") in ("tie", "contact"):
            # LAD-fea-11: the parts filled, kept; the ones left empty are the ones to mesh again
            keep_filled(gmsh, ws, (all_vols if (rung is not None or kept) else vols), hollow, rung_vols,
                        scale=scale, tied=tied, part_volumes=part_volumes, tiny=after)
        # (a volume's whole boundary: the ladder reads a failure that names most of a part as not on those
        # surfaces, LAD-fea-6)
        named = sorted({abs(int(t)) for v in hollow for _d, t in gmsh.model.getBoundary([(3, v)], oriented=False)
                        if int(t) in surfaces} | set(empty))
        raise _tiny_failed(FillFailed(RuntimeError(f"{EMPTY_VOLUMES} the 3D fill left volume(s) {hollow} with no "
                                                   "elements"), named, face_tags, tied, hollow=hollow), whole)
    if rung is not None or kept:
        gmsh.model.setVisibility(gmsh.model.getEntities(), 1)
        gmsh.option.setNumber("Mesh.MeshOnlyVisible", 0)
        out = {"vols": all_vols, "surfaces": all_surfaces, "face_tags": face_tags, "surface_tag": surface_tag,
               "volume_tag": volume_tag, "part_volumes": part_volumes, "micro_curves": micro,
               "repeated_triangles": repeated, "kept_volumes": kept,
               **({"tiny": after} if TINY.active(after) else {}),
               **({"short": short} if short.get("edges") else {})}
        if rung is not None:
            out.update(rung_volumes=rung_vols, gmsh_volumes=sorted(v for v in all_vols if v not in rung_vols))
        return out
    return {"vols": vols, "surfaces": surfaces, "face_tags": face_tags, "surface_tag": surface_tag,
            "volume_tag": volume_tag, "part_volumes": part_volumes, "micro_curves": micro,
            "repeated_triangles": repeated, **({"tiny": merges} if TINY.active(merges) else {}),
            **({"short": short} if short.get("edges") else {})}


def _short_record(short: dict, scale: float, face_tags: dict[str, list[int]] | None = None) -> dict:
    """quality.json's MESH-24 record (engines/gmsh/fea_short.record), its narrow faces named."""
    from meshpipeline.engines.gmsh import fea_short as SHORT

    return SHORT.record(short, scale, lambda t: ", ".join(face_names_of([t], face_tags)) or f"Face_{t}")


def _tiny_failed(exc: FillFailed, whole: set[tuple[int, int]] | None) -> FillFailed:
    """A failed build's error, with the entities its MESH-9 compounds meshed (build_volume's retry reads them)."""
    exc.tiny_members = sorted(whole or ())  # type: ignore[attr-defined]
    return exc


#: MESH-9: set while a pass is meshed again with every face as drawn (its merged mesh was not valid)
_AS_DRAWN = [False]


#: MESH-24: set while a pass is meshed again with its short edges as drawn (the sized mesh was not better)
_NO_SHORT = [False]
#: MESH-24: whether the last build sized any short edge or narrow face
_SHORT_USED = [False]
#: MESH-24: the figures a sized mesh is held to against the same pass meshed as drawn: the element-quality rows
#: of the verdict (engines/verdict_limits.fea_limits)
SHORT_HELD = ("elements_under_floor", "fea_min_scaled_jacobian", "fea_max_jacobian_ratio", "fea_max_aspect_ratio",
              "fea_min_dihedral_deg", "fea_max_dihedral_deg")
#: MESH-24: THE COMPARISON IS NEVER A SECOND MESH OF MILLIONS. A VALID sized mesh that misses an element-quality row is
#: meshed again as drawn only when it has at most this many elements - the second mesh costs about as long as the first
#: (the as-drawn mesh differs from it only round the sized edges), and above this that is an hour or more thrown away
#: half the time (a cast knuckle, 25 Nov: 10.0M elements built and written in 78 minutes, then a second full mesh of
#: the same part started). Rulebook 98: 150,000, not 1,000,000 - on the C5 knuckle (26 Nov) the second mesh added
#: 36% ("3 mm overall", 367k elements) and 44% (and "finer at the holes", 728k) to the run, and the owner's
#: 841k and 857k runs took 29 and 41 minutes against 14 for a 1M mesh built once. An invalid or unbuilt sized mesh
#: is meshed again as drawn at any size: that is no comparison but the part's only other way to a mesh.
SHORT_COMPARE_MAX_ELEMENTS = 150_000


def _short_score(q: dict) -> tuple[int, float]:
    """(element-quality rows missed, minus the worst scaled Jacobian): lower is the better mesh."""
    from meshpipeline.contracts.decision_record import limit_met
    from meshpipeline.engines.verdict_limits import fea_limits

    rows = [r for r in fea_limits(q) if r.get("key") in SHORT_HELD]
    missed = sum(1 for r in rows if limit_met(r.get("measured"), str(r.get("op")), r.get("limit")) is False)
    return missed, -float(q.get("fea_min_scaled_jacobian") or 0.0)


def _quality(ws: Path) -> dict:
    try:
        q = json.loads((ws / "quality.json").read_text())
    except (OSError, ValueError):
        return {}
    return q if isinstance(q, dict) else {}


#: the mesher's own log in the workspace (engines/gmsh/gmsh_runner.FEA_LOG): the runner writes it as the mesher runs
_MESHER_LOG = "gmshfea.log"


def mesh(workspace) -> int:
    """MESH-25: THE FILL ON EVERY CORE, AND NEVER A FAILED PASS FOR IT. The pass is filled with the plan's 3D
    algorithm - HXT on every core by default (the founder's decision, 13 Nov: speed wins) - ONCE: a mesh that comes
    back is the pass's mesh, held to every limit as any pass is. Should the fill fail (an error, no mesh, a volume
    left empty, an invalid mesh), the same pass is filled again with the other algorithm (Delaunay, as every pass
    was filled before) and that outcome stands, whatever it is - so no pass fails that Delaunay would mesh.
    quality.json says which algorithm made the mesh and why (`fea_algorithm3d`)."""
    import shutil
    import time

    ws = Path(workspace)
    try:
        run = json.loads((ws / "fea_plan.json").read_text()).get("mesh") or {}
    except (OSError, ValueError):
        run = {}
    first = algorithm_3d(run)
    _FILLED[0] = None
    _HINTED[0] = None
    threads = mesh_threads(run)
    before = {f.name: f.stat().st_mtime_ns for f in ws.iterdir() if f.is_file()}
    # what an earlier pass kept (LAD-fea-11) is this pass's input: the second attempt reads it as the first did
    inputs = ws / "_mesh25_inputs"
    shutil.rmtree(inputs, ignore_errors=True)
    for name in (KEEP_MSH, KEEP_JSON):
        if (ws / name).exists():
            inputs.mkdir(exist_ok=True)
            shutil.copy2(ws / name, inputs / name)
    t0 = time.monotonic()
    err: BaseException | None = None
    try:
        rc = _mesh_short(ws)
    except Exception as exc:  # noqa: BLE001 - the other algorithm fills the pass again; its outcome stands
        rc, err = -1, exc
    first_s = round(time.monotonic() - t0, 1)
    asked, first = first, _FILLED[0] or first
    other = "delaunay" if first == "hxt" else "hxt"
    q1 = _quality(ws) if rc == 0 else {}
    # (no times in the record: the same mesh must give the same quality.json; the times are in the log)
    record = {"rule": HXT_RULE, "first": first, "threads": threads,
              **({"why_not_hxt": "a part's own base size is held through its volume"} if asked != first else {})}
    if rc in (2, 3) or (rc == 0 and q1) or asked != first or not SECOND_ATTEMPT:
        # no geometry or no solid is never the algorithm's; a mesh that came back is the pass's, once
        _note_algorithm(ws, {**record, "used": first}, f"{first_s} s")
        shutil.rmtree(inputs, ignore_errors=True)
        if err is not None:
            raise err
        return rc
    why = (f"{type(err).__name__}: {str(err)[:200]}" if err is not None else
           f"exit {rc}" if rc != 0 else "no quality record")
    # the failed attempt's files go - never the mesher's own log, which the runner is still writing and the
    # watchdog reads (gmsh_runner.FEA_LOG); what the pass read comes back for the second attempt
    from meshpipeline.engines import fea_times as TIMES
    for f in ws.iterdir():
        # (nor the run's step log, RUN-11: the failed fill's time is the run's too)
        if (f.is_file() and f.name not in (_MESHER_LOG, TIMES.LOG_FILE)
                and before.get(f.name) != f.stat().st_mtime_ns):
            f.unlink()
    for f in (inputs.iterdir() if inputs.is_dir() else []):
        shutil.copy2(f, ws / f.name)
    print(f"[GMSH-FEA] the {first} fill failed ({why}) - the pass filled again with {other} ({HXT_RULE})",
          file=sys.stderr)
    TIMES.log(ws, "refill", "filling again another way")
    _ALGO_3D[0] = other
    t1 = time.monotonic()
    try:
        rc2 = _mesh_short(ws)
    finally:
        _ALGO_3D[0] = None
        shutil.rmtree(inputs, ignore_errors=True)
        record.update(second=other, why=why)
        _note_algorithm(ws, {**record, "used": other},
                        f"{first} {first_s} s, then {other} {round(time.monotonic() - t1, 1)} s")
    return rc2


def _note_algorithm(ws: Path, record: dict, took: str = "") -> None:
    """MESH-25's record in quality.json (`fea_algorithm3d`), and its line in the log (with the times)."""
    q = _quality(ws)
    if q:
        q["fea_algorithm3d"] = record
        if _HINTED[0] is not None:
            # the returned STEP's hints this mesh applied (engines/gmsh/staged_hints.py); absent without them
            q["mesh_hints"] = _HINTED[0]
        try:
            (ws / "quality.json").write_text(json.dumps(q, indent=1))
        except OSError:
            pass
    print(f"[GMSH-FEA] 3D fill: {record.get('used')} on {record.get('threads')} thread(s)"
          f"{f' ({took})' if took else ''} ({HXT_RULE})", file=sys.stderr)


def _mesh_short(workspace) -> int:
    """Mesh the staged solid by the plan (_mesh_tiny). MESH-24: A SIZED MESH NEVER COSTS A PART THE MESH IT HAD.
    When short edges or narrow faces were sized and the mesh still misses an element-quality limit (or was not
    built), the same pass is meshed again with them as drawn, and the better of the two is kept (fewer
    element-quality rows missed, then the better worst scaled Jacobian; FEA corpus, 3 Nov: on a bonded
    assembly whose micro edges were sized, slivers moved just past the micro set-aside). A sized mesh that
    meets every element limit is kept at once; so is a VALID one of more than SHORT_COMPARE_MAX_ELEMENTS - never two
    full meshes of millions to keep one (its record says kept: sized, compared: false)."""
    import shutil

    ws = Path(workspace)
    # what the workspace held before: the outputs are the files this pass made or wrote again
    before = {f.name: f.stat().st_mtime_ns for f in ws.iterdir() if f.is_file()}
    _SHORT_USED[0] = False
    rc = _mesh_tiny(ws)
    if not _SHORT_USED[0] or _NO_SHORT[0]:
        return rc
    try:
        q1 = json.loads((ws / "quality.json").read_text()) if rc == 0 else {}
    except (OSError, ValueError):
        q1 = {}
    if rc == 0 and q1 and _short_score(q1)[0] == 0:
        return rc
    if rc == 0 and q1 and int(q1.get("cells") or 0) > SHORT_COMPARE_MAX_ELEMENTS:
        # valid, and too big to build twice: the sized mesh stands, held to every limit as any pass is, and the
        # record says the comparison was not made and why
        q1["fea_short_edges"] = {**(q1.get("fea_short_edges") or {}), "kept": "sized", "compared": False,
                                 "why": f"a valid mesh of {int(q1['cells']):,} elements is not built a second time "
                                        f"to compare (over {SHORT_COMPARE_MAX_ELEMENTS:,})"}
        (ws / "quality.json").write_text(json.dumps(q1, indent=1))
        print(f"[GMSH-FEA] the mesh with short edges sized misses an element limit, but at {int(q1['cells']):,} "
              f"elements it is not meshed again as drawn to compare ({SHORT_RULE})", file=sys.stderr)
        return rc
    first = ws / "_mesh24_sized"
    shutil.rmtree(first, ignore_errors=True)
    first.mkdir()
    from meshpipeline.engines.fea_times import LOG_FILE as _STEPS
    for f in ws.iterdir():
        # (the run's step log stays: it is the whole run's, RUN-11)
        if f.is_file() and f.name != _STEPS and before.get(f.name) != f.stat().st_mtime_ns:
            shutil.move(str(f), first / f.name)
    print(f"[GMSH-FEA] the mesh with short edges sized {'was not built' if rc else 'still misses an element limit'} - "
          f"meshed again with them as drawn, the better kept ({SHORT_RULE})", file=sys.stderr)
    _NO_SHORT[0] = True
    from meshpipeline.engines import fea_times as TIMES
    TIMES.log(ws, "comparison", "meshing again to compare")
    try:
        rc2 = _mesh_tiny(ws)
    finally:
        _NO_SHORT[0] = False
    try:
        q2 = json.loads((ws / "quality.json").read_text()) if rc2 == 0 else {}
    except (OSError, ValueError):
        q2 = {}
    keep_drawn = rc2 == 0 and q2 and (rc != 0 or not q1 or _short_score(q2) < _short_score(q1))
    if keep_drawn:
        q2["fea_short_edges"] = {**(q1.get("fea_short_edges") or {}), "kept": "as drawn",
                                 "why": "the mesh as drawn met more element limits" if q1 else
                                 "the sized mesh was not built"}
        (ws / "quality.json").write_text(json.dumps(q2, indent=2))
        shutil.rmtree(first, ignore_errors=True)
        return rc2
    # the sized mesh stands: the as-drawn run's files go, the sized run's come back
    for f in ws.iterdir():
        if f.is_file() and (first / f.name).exists():
            f.unlink()
    for f in first.iterdir():
        shutil.move(str(f), ws / f.name)
    shutil.rmtree(first, ignore_errors=True)
    return rc


def _mesh_tiny(workspace) -> int:
    """Mesh the staged solid by the plan (_mesh). MESH-9: a mesh its tiny-face merges left NOT VALID (an
    inverted or degenerate element) is meshed again in the same pass with every face as drawn - a merge never
    costs a part the mesh it had (fc_zcoupling, 27 Oct: a collapsed sliver left inverted elements and cost
    two more passes)."""
    rc = _mesh(workspace)
    if rc != 4:
        return rc
    try:
        q = json.loads((Path(workspace) / "quality.json").read_text())
    except (OSError, ValueError):
        return rc
    if not q.get("fea_tiny"):
        return rc
    print(f"[GMSH-FEA] the mesh with tiny faces merged is not valid ({'; '.join(q.get('fatal') or [])}) - "
          f"meshed again with every face as drawn ({TINY.RULE})", file=sys.stderr)
    _AS_DRAWN[0] = True
    try:
        return _mesh(workspace)
    finally:
        _AS_DRAWN[0] = False


def _mesh(workspace) -> int:
    """Mesh the staged solid by the plan. Exit codes as the driver's: 0 a valid mesh, 2 no
    geometry, 3 no solid, 4 fatal defects."""
    from meshpipeline.engines import fea_checks as checks
    from meshpipeline.engines.fea_plan import PLAN_FILE, STAGED_SOLIDS
    from meshpipeline.engines.gmsh import driver as D

    ws = Path(workspace)
    plan = json.loads((ws / PLAN_FILE).read_text())
    # PLAN-fea-15: the staged solid the plan was measured on (gmsh's own B-rep first)
    geom = next((ws / n for n in STAGED_SOLIDS if (ws / n).exists()), ws / "geometry.step")
    # AN ASSEMBLY (PLAN-fea-17): the parts as the driver staged them - fused where they are bonded,
    # side by side where they touch or are tied - and what each face and solid of that file is
    asm = plan.get("assembly") or None
    sidecar: dict = {}
    if asm:
        geom = ws / str(asm.get("staged") or "assembly.brep")
        try:
            sidecar = json.loads((ws / str(asm.get("sidecar") or "assembly.json")).read_text())
        except (OSError, ValueError):
            print("[GMSH-FEA] the assembly's sidecar is missing - an assembly needs it", file=sys.stderr)
            return 2
    if not geom.exists():
        print(f"[GMSH-FEA] geometry.step missing in {ws}", file=sys.stderr)
        return 2
    run = plan.get("mesh") or {}
    import gmsh
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 1)
        apply_global_options(gmsh, run)
        base = float(plan["base_size_m"])
        tick = Ticker(ws)
        # LAD-fea-9: the last rung's pass (plan["mesh"]["engine"] == "ftetwild", engines/fea_tetwild.py)
        rung = str(run.get("engine") or "") == "ftetwild"
        ftw: dict = {}
        tags: dict | None = None
        scale = 1.0
        # LAD-fea-11: parts an earlier pass kept are read back at the scale they were built at
        kept_meta = kept_for(ws, run) if asm else None
        if kept_meta is not None:
            scale, tags = float(kept_meta.get("scale") or 1.0), kept_meta["tags"]
        try:
            built = (build_volume(gmsh, ws, plan, geom, asm, sidecar, scale=scale, tags=tags) if not rung
                     else rung_build(gmsh, ws, plan, geom, asm, sidecar, scale=scale, tags=tags))
        except NoSolid:
            print("[GMSH-FEA] no solid volume in geometry.step - an FEA mesh needs a closed solid",
                  file=sys.stderr)
            return 3
        except FillFailed as first:
            if scale != 1.0:
                # built at the CAD's own scale already (the kept parts' scale): nothing more to try in this pass
                first.report(ws)
                raise first.exc from None
            # MESH-4: THE CAD'S OWN SCALE. The staged solid is in metres; OpenCASCADE's fixed
            # tolerances (1e-7 of a model unit) are then a tenth of a micron, and a CAD edge of a few
            # nanometres where a feature grazes another (libredrive_pulley_housing: a 1.8 mm half-hole
            # touching a 28 mm bore, three edges of 24 nm, 56 um and 24 nm) falls inside them - a
            # periodic face no 2D algorithm can mesh, folded facets no fill can take. The same solid
            # read in millimetres, as the CAD was drawn, holds those edges a thousand times above the
            # kernel's tolerance. Only after the metre build failed: every part that meshes in metres
            # meshes exactly as before.
            print(f"[GMSH-FEA] the solid could not be meshed at the metre scale ({str(first.exc)[:200]}) - "
                  f"meshing it again at the CAD's own millimetre scale ({MM_SCALE_RULE})", file=sys.stderr)
            tags = first.tags
            gmsh.clear()
            scale = MM_PER_M
            try:
                built = build_volume(gmsh, ws, plan, geom, asm, sidecar, scale=scale, tags=tags)
            except FillFailed as again:
                again.report(ws)
                raise again.exc from None
        vols, face_tags = built["vols"], built["face_tags"]
        surface_tag, volume_tag = built["surface_tag"], built["volume_tag"]
        # gmsh's own steps on what gmsh meshed (every volume, or the rung's other parts; none when
        # fTetWild takes every part)
        meshed = not rung or bool(built.get("gmsh_volumes"))
        # RUN-11: how the solid was filled (the record's; the step's time is the step log's)
        from meshpipeline.engines import fea_times as TIMES
        TIMES.log(ws, "detail", fill={"algorithm": _FILLED[0], "threads": mesh_threads(run)})
        note_stage(ws, "optimising", "improving the elements")
        # MESH-10: no volume comes out of the optimiser with invalid elements it went in without
        from meshpipeline.engines.gmsh import optimise_guard
        optimised = optimise_guard.optimise(gmsh, "Netgen", int(run.get("optimise_passes") or 1) if meshed else 0,
                                            log_prefix="[GMSH-FEA]")
        improving: list[dict] = [{"stage": "optimising", "name": "smoothing and swapping",
                                  "changed": ("a volume it made worse was put back as filled" if optimised else
                                              "the elements reshaped in place")}]
        # LAD-fea-19: MEND, NEVER REDO - a flat or inside-out element gmsh left (a thin pane's flat tets) is mended
        # where it is, before the elements are curved: never a whole new pass for a few elements
        mended_gmsh: list[dict] = []
        if meshed:
            from meshpipeline.engines import fea_mend as MEND

            try:
                mended_gmsh = MEND.mend_model(gmsh, built.get("gmsh_volumes") or vols, scale=scale,
                                              names_of=lambda pts: _faces_near(gmsh, pts, face_tags))
            except Exception as exc:  # noqa: BLE001 - a mend that cannot run leaves the mesh as the pass made it
                print(f"[GMSH-FEA] the flat elements were not mended ({MEND.RULE}): {exc}", file=sys.stderr)
            for rec in mended_gmsh:
                print(f"[GMSH-FEA] volume {rec['volume']}: {rec['elements']} flat or inside-out element(s) - "
                      + (f"{rec['mended']} mended in place, {rec['left']} left ({MEND.RULE})"
                         if not rec.get("widespread") else f"not mended: {rec['why']} ({MEND.RULE})"), file=sys.stderr)
        # MESH-mmg-1: MMG improves the inside of a volume that still holds an element the limits would
        # note, its surface frozen - kept only when better, before the elements are curved
        mmg: dict = {}
        if meshed and not rung:
            from meshpipeline.engines import fea_mmg

            # PLAN-fea-34 x MESH-mmg-1: the user's own quality limits (their notes) the pass can aim at;
            # none (no notes, or no such limit): the pass exactly as it is without them
            mmg_targets: list = []
            try:
                from meshpipeline.engines import shell_run as _notes_reader
                mmg_targets = fea_mmg.targets_of(_notes_reader.requirements_in(ws))
            except Exception as exc:  # noqa: BLE001 - the notes never fail a mesh
                print(f"[GMSH-FEA] the notes' quality limits were not read for the quality pass: {exc}",
                      file=sys.stderr)
            # RUN-11: the quality pass is a step of its own in the run's step log (the live line stays "improving")
            TIMES.log(ws, "quality_pass", "improving the elements")
            # MESH-mmg-2: the user's limits are chased within a share of the time the run has taken so far (the step
            # log's first line is the run's start); without limits nothing reads it
            steps = TIMES.read(ws) if mmg_targets else []
            import time as _time
            budget = fea_mmg.budget_for(_time.time() - float(steps[0]["at"]) if steps else None)
            try:
                mmg = fea_mmg.improve(gmsh, vols, targets=mmg_targets or None, budget_s=budget)
            except Exception as exc:  # noqa: BLE001 - a post-pass that cannot run leaves the gmsh mesh
                mmg = {"rule": fea_mmg.RULE, "ran": False, "why": f"{type(exc).__name__}: {exc}"[:300]}
            if fea_mmg.words(mmg):
                print(f"[GMSH-FEA] {fea_mmg.words(mmg)}", file=sys.stderr)
            improving.append({"stage": "quality_pass", "name": "the quality pass", "changed": fea_mmg.changed(mmg)})
        # LAD-fea-20: a STRETCHED element still left (valid, but past the aspect or dihedral limits) that is not at a
        # needle point or micro detail of the CAD is reshaped where it is - the nodes round it moved (on the surface
        # only along the CAD face), or the few elements round it made again - never delivered past the limits when
        # a local mend can do better
        shaped: list[dict] = []
        from meshpipeline.settings.env import optional_env
        if meshed and (optional_env("FEA_SHAPE_MEND", "on") or "on").strip().lower() not in ("off", "0", "false", "no"):
            try:
                shaped = MEND.mend_shapes_model(
                    gmsh, built.get("gmsh_volumes") or vols, cusps_m=[c["at_m"] for c in plan.get("cusps") or []],
                    micro=plan.get("micro") or [], targets=(mmg_targets or None) if not rung else None, scale=scale,
                    names_of=lambda pts: _faces_near(gmsh, pts, face_tags),
                    face_name=lambda t: ", ".join(face_names_of([t], face_tags)) or f"Face_{t}")
            except Exception as exc:  # noqa: BLE001 - a mend that cannot run leaves the mesh as it was
                print(f"[GMSH-FEA] the stretched elements were not reshaped ({MEND.SHAPE_RULE}): {exc}", file=sys.stderr)
            # what the CAD forces (elements on a CAD face far narrower than the elements there) is a micro detail the
            # plan's own filter let through: set aside and named by PLAN-fea-12 below, like the plan's own
            for rec in shaped:
                for p in rec.get("forced") or []:
                    plan.setdefault("micro", []).append({"kind": "face", "size_mm": p["width_mm"], "faces": [p["face"]],
                                                         "points_m": p.pop("points_m")})
            for rec in shaped:
                said = MEND.shape_words(rec) or rec.get("why") or ""
                print(f"[GMSH-FEA] volume {rec['volume']}: {rec['elements']} stretched element(s) - {said} "
                      f"({MEND.SHAPE_RULE})", file=sys.stderr)
            if any(r.get("mended") for r in shaped):
                improving.append({"stage": "quality_pass", "name": "reshaping stretched elements",
                                  "changed": f"{sum(int(r.get('mended') or 0) for r in shaped)} reshaped in place"})
        TIMES.log(ws, "detail", improving=improving)
        # VER-mark18: "better quality here" - the straight elements inside each such mark reshaped in place
        mark_q: list = []
        if meshed:
            try:
                from meshpipeline.engines import mark_rework as MRW
                from meshpipeline.engines.gmsh import fea_mark_quality as FMQ
                q_marks = FMQ.quality_marks(MRW.read_asks(ws))
                if q_marks:
                    mark_q = FMQ.improve(gmsh, q_marks, scale)
                    for r in mark_q:
                        print(f"[GMSH-FEA] mark {r.get('ordinal')}: worst element {r.get('worst_before')} -> "
                              f"{r.get('worst_after')}, {r.get('moved', 0)} point moves ({FMQ.RULE})", file=sys.stderr)
            except Exception as exc:  # noqa: BLE001 - the mesh stays as it was, said
                print(f"[GMSH-FEA] the marked elements were not reshaped: {exc}", file=sys.stderr)
        order = int((plan.get("element") or {}).get("order") or 2)
        settled: dict = {"straightened": 0, "set_aside": [], "cusp_places_m": [], "cusp_elements": 0,
                         "micro_used": [], "micro_elements": 0}
        straight: dict = {}
        if order > 1 and meshed:
            from meshpipeline.engines.gmsh import fea_settle

            # each element's straight shape, before curving: what PLAN-fea-11 compares against
            st_tags, st_q = fea_settle.qualities(gmsh)
            straight = dict(zip(st_tags.tolist(), st_q.tolist(), strict=True))
            gmsh.option.setNumber("Mesh.HighOrderOptimize", 2)
            note_stage(ws, "curving", "curving the elements to the surface")
            # curved on the CAD at the scale it was meshed at (its midside nodes go onto the surface)
            gmsh.model.mesh.setOrder(order)
            # MESH-9: the midside nodes on a compound's faces and curves onto the CAD by their edges' middles
            TINY.curve_midsides(gmsh, built.get("tiny") or {})
        if scale != 1.0:
            # MESH-4: the mesh back to metres, the unit every file and figure below is in (a similarity:
            # every element keeps its shape and quality)
            to_m(gmsh, scale)
        if order > 1 and meshed:
            tick.start("settling", "checking the curved elements")
            # PLAN-fea-11 (never worse than straight) and PLAN-fea-10 (the cusps set aside)
            settled = fea_settle.settle(gmsh, straight, [c["at_m"] for c in plan.get("cusps") or []],
                                        D.SICN_FLOOR, micro=plan.get("micro") or [])
        if rung:
            # LAD-fea-9: fTetWild's parts into the same model, after gmsh's own (straight 10-node tets)
            ftw = last_rung(gmsh, ws, plan, geom, built, asm, sidecar, order=order, tick=tick, scale=scale,
                            fell_back=str(built.get("fell_back") or ""))
        # MESH-9: every merged tiny face's elements into its neighbour's named face, and the record
        tiny_out: dict = {}
        if built.get("tiny"):
            moved = TINY.fold_in(gmsh, built["tiny"])
            tiny_out = {**TINY.record(built["tiny"], lambda ts: face_names_of(ts, face_tags), scale),
                        "elements_moved": int(sum(moved.values()))}

        tick.start("writing", "measuring the elements and writing the solver files")
        etypes, etags, _ = gmsh.model.mesh.getElements(3)
        all_tags = [t for arr in etags for t in arr]
        qualities = gmsh.model.mesh.getElementQualities(all_tags, "minSICN") if all_tags else []
        n_elem = len(all_tags)
        n_nodes = len(gmsh.model.mesh.getNodes()[0])
        aside = set(settled["set_aside"])
        # LAD-fea-12: the last rung's slivers on the surface, set aside the same way (their tags stay out of the record)
        ftw_aside = ftw.pop("set_aside", None) if ftw else None
        if ftw_aside:
            aside |= {int(t) for t in ftw_aside.pop("tags")}
        held = [q for t, q in zip(all_tags, qualities, strict=True) if int(t) not in aside]
        # THE FLOOR holds every element but the ones set aside at a cusp (PLAN-fea-10); validity
        # (no degenerate element) holds every element without exception
        min_sicn = float(min(held)) if len(held) else (float(min(qualities)) if len(qualities) else 0.0)
        min_all = float(min(qualities)) if len(qualities) else 0.0
        # THE SHAPE LIMIT (#1130, 16 Dec): the corner scaled Jacobian, one limit for 4- and 10-node tets - a note;
        # validity (above 0) is the only blocker. The elements past it are counted on the scaled Jacobian once the
        # solver measures run below (fea_quality.measure); gmsh minSICN under the same limit stands in until then,
        # and if they cannot run
        from meshpipeline.contracts.quality_limits import FEA_SCALED_JACOBIAN_LIMIT
        note_floor = FEA_SCALED_JACOBIAN_LIMIT
        low = int(sum(1 for q in held if q < note_floor))
        aside_q = [q for t, q in zip(all_tags, qualities, strict=True) if int(t) in aside]
        fatal = []
        # LAD-fea-6: where the invalid elements are, for the next pass
        if min_all <= 0.0:
            traced = bad_surfaces(gmsh, all_tags, qualities)
        elif round(min_sicn, 4) <= 0.0:
            # INVALID BY THE RECORD (SICN under DEGENERATE_SICN, none inverted): where those elements are,
            # the cusp and micro elements set aside apart - LAD-fea-6 meshes the next pass the other way there
            traced = bad_surfaces(gmsh, all_tags, qualities, floor=DEGENERATE_SICN, skip=aside)
        else:
            traced = []
        if n_elem == 0:
            fatal.append("no volume elements generated")
        if min_all <= 0.0:
            fatal.append("degenerate elements (SICN <= 0)")
        assembly_out: dict = {}
        exports: dict = {}
        if asm:
            # AN ASSEMBLY'S FILES (engines/fea_assembly_deck.py): every part its own set, every face
            # Part_k_Face_j on its own part's side, and the joints - shared, contact or tied
            from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
            from meshpipeline.engines import fea_assembly_deck as AD
            from meshpipeline.engines.gmsh.abaqus_deck import from_gmsh

            prep = AD.prepare(from_gmsh(gmsh, sorted(vols)), sidecar, surface_tag=surface_tag,
                              volume_tag=volume_tag)
            written = AD.write_all(ws, prep, units=COMPLETED_MESH_UNIT.value, source=_source(ftw),
                                   connection=str(asm.get("connection") or "bonded"))
            deck = written["deck"]
            exports = {"nastran": written["nastran"], "ansys": written["ansys"]}
            assembly_out = assembly_summary(asm, sidecar, prep)
            # PLAN-fea-21: every bonded pair meshed apart has mesh nodes within its reach, face by face -
            # an OPEN bonded pair is named on the result, never a quiet pass
            try:
                checked = AD.open_joints(prep)
            except Exception as exc:  # noqa: BLE001 - unmeasured is said, never taken as closed
                print(f"[GMSH-FEA] the bonded pairs' reach was not checked: {exc}", file=sys.stderr)
                checked = {"checked": None, "closed": None, "open": [], "error": f"{type(exc).__name__}: {exc}"[:300]}
            assembly_out["bonded_check"] = {k: v for k, v in checked.items() if k != "open"}
            assembly_out["open_bonded"] = checked["open"]
            if checked["open"]:
                print("[GMSH-FEA] OPEN BONDED PAIR(S) (PLAN-fea-21): "
                      + "; ".join(f"{o['name']} ({o['parts'][0]}-{o['parts'][1]})" for o in checked["open"][:10]),
                      file=sys.stderr)
            # the viewer's clickable faces: each name and the mesh surfaces that carry it
            assembly_out["face_tags"] = {k: sorted(set(v)) for k, v in (face_tags or {}).items()}
        else:
            retag, skin_note, skin_rows = single_skin_notes(ws)
            deck = D._write_deck(gmsh, ws, discrete=False, source=_source(ftw), by_tag=True, retag=retag or None,
                                 notes=skin_note or None)
            if skin_rows:
                deck["skins_left_out"] = skin_rows          # MESH-8: each face left out, the face it lies on
        gmsh.write(str(ws / "mesh.msh"))
        rules: dict = {}
        shape: dict = {}
        solid = None
        writing = None
        try:
            from meshpipeline.engines import fea_quality
            from meshpipeline.engines.gmsh.abaqus_deck import from_gmsh
            # a single part's faces by their own tags (MESH-9: a merged face holds no triangle)
            solid = from_gmsh(gmsh, sorted(vols), by_tag=not asm)
            if not asm:
                # MESH-8: an opened single part's faces keyed by the CAD's tags, so Face_k is the CAD's face k
                from meshpipeline.engines.gmsh.abaqus_deck import retagged
                solid = retagged(solid, single_skin_notes(ws)[0] or None)
                # MESH ONCE, EXPORT MANY: the Nastran and Ansys files start now, each in its own process, while the
                # mesh is measured below (fea_writers.start_all: the same bytes; collected after the measures)
                writing = _start_exports(ws, solid, deck, ftw)
            rules = checks.measure(solid, plan, tags_by_name=face_tags if asm else None)
            # THE ELEMENTS AS THE SOLVERS JUDGE THEM (engines/fea_quality.py): the gate refuses an
            # inverted element (VER-1); the verdict holds the rest to the production limits (VER-2),
            # the elements set aside at a cusp apart (PLAN-fea-10: reported on their own)
            shape = fea_quality.measure(solid, set_aside=sorted(aside))
            # the elements past the shape limit, on the corner scaled Jacobian (those set aside at a cusp apart)
            over = (shape.get("over_limit") or {}).get("fea_min_scaled_jacobian")
            if over is not None:
                low = int(over)
        except Exception as exc:  # noqa: BLE001 - evidence; an unmeasured row decides as unmeasured
            print(f"[GMSH-FEA] plan rules or element quality not measured: {exc}", file=sys.stderr)
        # PLAN-fea-6 MEASURED: how smoothly the size changes between neighbours (a figure, and a note past the limit)
        size_jump: dict = {}
        try:
            if solid is not None and len(solid.elements):
                import numpy as _np

                from meshpipeline.engines import fea_grading as FG
                at = _np.zeros(int(solid.node_ids.max()) + 1, dtype=_np.int64)
                at[solid.node_ids] = _np.arange(len(solid.node_ids))
                # the mesh is back in metres here (MESH-4's to_m above), so its places need no `scale`
                size_jump = FG.size_jumps(solid.xyz, at[_np.asarray(solid.elements)[:, :4]],
                                          names_of=lambda pts: _faces_near(gmsh, pts, face_tags))
                print(f"[GMSH-FEA] {FG.words(size_jump)}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - unmeasured is said as unmeasured
            print(f"[GMSH-FEA] the size grading was not measured: {exc}", file=sys.stderr)
        # PLAN-fea-34: THE USER'S OWN REQUIREMENTS (read from their notes, kept in the workspace), asked against
        # delivered on this mesh; nothing with no requirement
        asked_report = None

        def _promises_kept(w):
            # NOTE-36: the promises checked before meshing (engines/promises.keep_solid), settled on the report's rows
            from meshpipeline.engines.promises import read as _read_promises
            got = _read_promises(w)
            return got if got.get("route") == "solid" else None
        try:
            from meshpipeline.engines import fea_requirements, shell_run
            wanted = shell_run.requirements_in(ws)
            if wanted and solid is not None:
                asked_report = fea_requirements.report(
                    solid, wanted, order=order, applied=plan.get("controls"),
                    through_wall=(rules.get("through_wall") or {}).get("min") if rules else None,
                    places=plan.get("part_sizes") if isinstance(plan.get("part_sizes"), dict) else None,
                    face_tags=face_tags if (asm or face_tags) else None,      # MESH-8: an opened part's map too
                    finer=plan.get("finer") if isinstance(plan.get("finer"), list) else None, plan=plan,
                    promises=_promises_kept(ws))
                if mmg.get("targets"):
                    from meshpipeline.engines import fea_mmg as _mmg_told
                    asked_report = _mmg_told.tell(asked_report, mmg)
        except Exception as exc:  # noqa: BLE001 - told as not measured, never a failed mesh
            print(f"[GMSH-FEA] the notes' requirements were not measured: {exc}", file=sys.stderr)
            # NOTE-33: asks that could not be checked are said so and counted - never a clean "Passed"
            try:
                from meshpipeline.engines import fea_requirements, shell_run
                asked_report = fea_requirements.unchecked(shell_run.requirements_in(ws))
            except Exception:  # noqa: BLE001 - nothing more to say than the line above
                asked_report = None
        # MESH ONCE, EXPORT MANY (design 8): the Nastran and Ansys files from the same mesh, with the
        # deck's numbers and face names; the user picks one at download
        if not asm:                                    # an assembly's were written with its deck, above
            try:
                if solid is None:
                    raise ValueError("no internal mesh was read")
                exports = (writing or _start_exports(ws, solid, deck, ftw)).result()
            except Exception as exc:  # noqa: BLE001 - the deck stands; a missing file is offered as missing
                print(f"[GMSH-FEA] Nastran / Ansys files not written: {exc}", file=sys.stderr)
        if shape.get("fea_inverted"):
            fatal.append(f"{shape['fea_inverted']} inverted element(s) (Jacobian not above zero)")
        tw = (rules.get("through_wall") or {}).get("min")
        # NOTE-13: the count through the walls the notes asked, which the report holds the mesh to (PLAN-fea-3's 2
        # otherwise)
        from meshpipeline.engines.control_appliers import asked_count
        asked_through = asked_count(plan)
        # PLAN-fea-45: the walls a size the user typed holds under 2 through - the check and the result are held to
        # the count that size gives, and say it as a note (never "2 planned" on a mesh built as asked)
        from meshpipeline.engines.fea_plan import held_walls
        held_through = held_walls(plan.get("zones") or []) if asked_through is None else None
        # EVERY CAD FACE ACCOUNTED FOR (engines/fea_review.face_accounting): named in the files, or left out for a
        # measured reason - a skin of no thickness (MESH-8) or a tiny face merged into its neighbour (MESH-9)
        try:
            from meshpipeline.engines.fea_review import face_accounting
            faces_acc = face_accounting({"deck": deck, "fea_tiny": tiny_out or {}, "fea": {"exports": exports}}, plan)
        except Exception as exc:  # noqa: BLE001 - the reviewer's facts work it out again from the records
            print(f"[GMSH-FEA] the faces were not accounted for: {exc}", file=sys.stderr)
            faces_acc = {}
        (ws / "quality.json").write_text(json.dumps({
            "cells": n_elem, "nodes": n_nodes, "element_order": order,
            "min_sicn": round(min_sicn, 4),
            # PLAN-fea-11 / PLAN-fea-10: elements given straight sides, and those set aside at a cusp
            "fea_straightened": int(settled["straightened"]),
            "fea_set_aside": {"rule": "PLAN-fea-10/PLAN-fea-12", "elements": len(aside),
                              "cusp_elements": int(settled["cusp_elements"]),
                              "micro_elements": int(settled["micro_elements"]),
                              "min_sicn": round(float(min(aside_q)), 4) if aside_q else None,
                              "places_mm": [[round(v * 1000.0, 2) for v in p] for p in settled["cusp_places_m"]],
                              "micro": [_micro_place(plan["micro"][i]) for i in settled["micro_used"]],
                              **({"ftetwild_slivers": ftw_aside} if ftw_aside else {})},
            # LAD-fea-19: the flat or inside-out elements mended in place (gmsh's volumes, fTetWild's parts), and where
            **({"fea_mended": [*mended_gmsh, *((ftw or {}).get("mended") or [])]}
               if mended_gmsh or (ftw or {}).get("mended") else {}),
            # LAD-fea-20: the stretched elements reshaped in place, and where any could not be
            **({"fea_shape_mended": shaped} if shaped else {}),
            **({"fea_size_jump": size_jump} if size_jump else {}),
            "sicn_low_fraction": round(low / n_elem, 6) if n_elem else 1.0,
            # the shape limit and the elements past it (`sicn_floor`: the same value, for old readers)
            "fatal": fatal, "size_h": base, "quality_bar": "fea", "shape_limit": note_floor, "sicn_floor": note_floor,
            "elements_under_floor": low,
            "bounds": D._final_node_bounds(gmsh),
            "groups": {"free": "free"}, "default_group": "free", "default_group_used": True,
            "deck": deck,
            **({"fea_faces": faces_acc} if faces_acc else {}),
            **({"requirements": asked_report} if asked_report else {}),
            # the worst figures, top level, where the production limits read them
            **{k: shape.get(k) for k in ("fea_min_scaled_jacobian", "fea_max_jacobian_ratio",
                                          "fea_max_aspect_ratio", "fea_min_dihedral_deg",
                                          "fea_max_dihedral_deg", "fea_inverted") if k in shape},
            "fea_rules_short": len(rules.get("short") or []) if rules else None,
            # MESH-10: the volumes the optimiser made invalid, given back the mesh they went in with
            **({"fea_optimiser_kept_input": optimised} if optimised else {}),
            # MESH-5: a face's repeated surface triangles dropped before the fill
            **({"fea_repeated_triangles": {str(k): v for k, v in built["repeated_triangles"].items()}}
               if built.get("repeated_triangles") else {}),
            # MESH-4: meshed at the CAD's millimetre scale after the metre build failed
            **({"fea_mesh_scale": "mm", "fea_mesh_scale_rule": MM_SCALE_RULE,
                "fea_micro_curves_one_segment": len(built.get("micro_curves") or [])}
               if scale != 1.0 else {}),
            # MESH-24: the short edges and narrow faces sized at their own size
            **({"fea_short_edges": _short_record(built["short"], scale, face_tags)} if built.get("short") else {}),
            # VER-mark35: the marks asked along an edge - the edge found through each (or the ball, none there)
            **({"fea_mark_edges": [dict(m) for m in _MARK_EDGES]} if _MARK_EDGES else {}),
            # MESH-9: the tiny faces meshed as part of a neighbour, and into which named face each went
            **({"fea_tiny": tiny_out} if tiny_out else {}),
            # MESH-mmg-1: what the MMG post-pass did, volume by volume
            **({"fea_mmg": mmg} if mmg else {}),
            # VER-mark18: the elements reshaped at each mark asking better quality
            **({"fea_mark_quality": mark_q} if mark_q else {}),
            "fea_bad_surfaces": traced,
            "fea_bad_faces": face_names_of(traced, face_tags),
            # PLAN-fea-17: the invalid elements' surfaces that are FUSED INTERFACES (a bonded assembly)
            "fea_bad_interface": (sorted(set(traced) & interface_surfaces(gmsh, sidecar, volume_tag))
                                  if asm and traced and str(sidecar.get("mode") or "") == "bonded" else []),
            # PLAN-fea-16: the mesher's peak memory, for the bytes-per-element model
            "peak_rss_mb": _peak_rss_mb(),
            # THE PLAN'S RULES AS MET (engines/fea_checks.py): the gate reads the through-wall
            # count in place of the flow floor (engines/gmsh/gates.py)
            "fea": {"plan": True, "limit": (plan.get("limit") or {}).get("elements"),
                    # NOTE-new5: the element size the result shows, the same number the global-size row is judged on
                    **_typical_record(solid, plan, face_tags if asm else None),
                    "estimate": (plan.get("estimate") or {}).get("elements"),
                    # PLAN-fea-8: what a plan coarsened to fit leaves short
                    **({"coarsened": plan["coarsened"],
                        "resolution_short": list(plan.get("resolution_short") or [])}
                       if plan.get("coarsened") else {}),
                    "through_wall_min": tw, "rules": rules, "quality": shape, "exports": exports,
                    **({"through_wall_asked": asked_through} if asked_through is not None else {}),
                    **({"through_wall_held": held_through} if held_through else {}),
                    # PLAN-fea-17: the parts, how they are joined, and every joint as written
                    **({"assembly": assembly_out} if asm else {}),
                    # LAD-fea-9: the parts fTetWild meshed, how close to the CAD, the faces it affected
                    **({"ftetwild": ftw} if ftw else {})},
            **({"engine_rung": "ftetwild"} if ftw else {}),
        }, indent=1))
        print(f"[GMSH-FEA] elements={n_elem} (planned ~{(plan.get('estimate') or {}).get('elements')}) "
              f"nodes={n_nodes} order={order} min_sicn={min_sicn:.3f} through_wall_min={tw} "
              f"short={rules.get('short')} worst_sj={shape.get('fea_min_scaled_jacobian')} "
              f"jac_ratio={shape.get('fea_max_jacobian_ratio')} aspect={shape.get('fea_max_aspect_ratio')} "
              f"dihedral={shape.get('fea_min_dihedral_deg')}-{shape.get('fea_max_dihedral_deg')}")
        tick.stop()
        return 0 if not fatal else 4
    finally:
        gmsh.finalize()


__all__ = ["DEFAULT_ALGORITHM_3D", "HXT_RULE", "BAD_FACES", "face_names_of", "ALGORITHMS_3D", "BAD_SURFACES", "MESH_ADAPT", "bad_surfaces", "mesh", "size_fields", "surface_mesh",
           "surfaces_named"]


def _typical_record(solid, plan: dict | None = None, face_tags: dict | None = None) -> dict:
    """NOTE-new5: engines/fea_requirements.typical_size on the delivered solid mesh, away from the plan's refined zones
    as the global-size row reads it (FEAREQ-new2): {"typical_size_mm", "typical_size_away"}; {} when it cannot be
    read."""
    if solid is None:
        return {}
    try:
        from meshpipeline.engines.fea_requirements import _measures, _typical

        got, away = _typical(solid, _measures(solid), plan, face_tags, 1000.0)
    except Exception:  # noqa: BLE001 - a figure for the result line, never a reason to fail
        return {}
    return {"typical_size_mm": float(f"{got:.4g}"), "typical_size_away": bool(away)} if got else {}
