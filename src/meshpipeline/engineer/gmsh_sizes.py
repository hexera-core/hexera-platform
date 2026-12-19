# Responsibility: Carry the engineer's size commands out as gmsh's own size fields (Constant, Distance + Threshold, Box, Ball, MathEval, Restrict, Min, Max), and say for each command whether gmsh took it.
# Boundaries: runs inside a gmsh child; lengths are millimetres (the model is scaled to mm on load). It carries out
#             exactly what the commands say - it chooses no size of its own except the documented automatic
#             refinement, which the engineer switches on or off anywhere.
# Collaborates with: engineer/routes/gmsh_fea.py and engineer/routes/cfd_routes.py (call it), engineer/controls.py (the command shapes).
"""HOW THE COMMANDS BECOME ONE SIZE FIELD.

    base    = Min over parts of Constant(part's size)          - a part's own size through its volume
              (a part whose size is a graded/expression field "within" it takes that field instead)
              plus a blend off every face two parts share (the finer part's size growing into the coarser one)
    middle  = Max(base, every size asked COARSER than what is under it)   - Constant / Box / Ball / MathEval with 0
              outside (a cylinder or a cone region is a MathEval of how far a point is outside it: region_field)
    final   = Min(middle, every size asked FINER, every graded or expression size, automatic refinement)
              - each finer size grows away at the growth rate and stops where it reaches the size around it

Automatic refinement (on unless the engineer switches it off, anywhere): a curved face gets 2 pi r / points_per_circle,
a thin face half its measured thickness (two elements through it), never finer than a tenth of its part's size.

A GRADED RAMP OWNS THE FACES IT CROSSES (live run 4, 16 Dec: a propeller tip graded smoothly to x=147, then stepped
0.20 -> 0.12 mm in a straight line at the CAD face seam, because the tip faces carried their own flat size): a size held
flat over a whole face (automatic refinement, a face's own size, a ramp that starts from a whole face) ends in a line
at that face's edge wherever a ramp passes through it. So where an explicit ramp (set_graded_size) reaches a face and
goes at least as fine there as that face's flat size, the flat size is left out and the ramp sizes the face - each
one said. A flat size finer than every ramp over its face (a hole the user wants finer) stays.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

#: the regions in space a size can be set in (engineer/controls.py checks their shapes)
REGION_KINDS = ("box", "sphere", "point", "cylinder", "cone")


def _f(v: float) -> str:
    """A number as gmsh's MathEval reads it: fixed point, never an exponent, in brackets (so x-(-50) never reads x--50)."""
    return f"({float(v):.6f})"


def axis_region_expr(ref: dict, inside: float, outside: float, thickness: float) -> str:
    """A cylinder [x1, y1, z1, x2, y2, z2, r] or a cone [x1, y1, z1, x2, y2, z2, r1, r2] (mm) as a gmsh MathEval:
    `inside` within it, going over to `outside` across `thickness` past its side or its ends (as Box and Ball do).
    gmsh's own Cylinder field has no ramp and its Frustum field sized nothing (18 Dec lab: a 200 mm box meshed to no
    tetrahedra); this one measured 5.1-5.5 mm edges inside a 4 mm cone and grew to the far size past it."""
    c = [float(v) for v in (ref["cone"] if "cone" in ref else ref["cylinder"])]
    a, b = c[:3], c[3:6]
    r1, r2 = (c[6], c[7]) if "cone" in ref else (c[6], c[6])
    L = math.dist(a, b) or 1e-9
    u = [(b[i] - a[i]) / L for i in range(3)]
    dx, dy, dz = (f"(x-{_f(a[0])})", f"(y-{_f(a[1])})", f"(z-{_f(a[2])})")
    s = f"({dx}*{_f(u[0])}+{dy}*{_f(u[1])}+{dz}*{_f(u[2])})"                 # along the axis from the first end
    radial = f"sqrt(max({dx}*{dx}+{dy}*{dy}+{dz}*{dz}-{s}*{s},0))"
    here = f"({_f(r1)}+{_f(r2 - r1)}*min(max({s}/{_f(L)},0),1))"           # the radius at this point's place
    out = f"max(max({radial}-{here},max(-{s},{s}-{_f(L)})),0)"               # how far outside (0 inside)
    return f"{_f(inside)}+{_f(outside - inside)}*min(1,{out}/{_f(max(thickness, 1e-3))})"


def region_field(f, ref: dict, inside: float, outside: float, thickness: float) -> int:
    """One region (mm) as a gmsh size field: a Box, a Ball (a sphere, or a point with radius_mm), or a MathEval for a
    cylinder or a cone - `inside` within it, `outside` past it, over `thickness`. `f` is gmsh.model.mesh.field."""
    if "box" in ref:
        x0, y0, z0, x1, y1, z1 = (float(v) for v in ref["box"])
        b = f.add("Box")
        for key, val in (("XMin", min(x0, x1)), ("XMax", max(x0, x1)), ("YMin", min(y0, y1)),
                         ("YMax", max(y0, y1)), ("ZMin", min(z0, z1)), ("ZMax", max(z0, z1)),
                         ("VIn", inside), ("VOut", outside), ("Thickness", thickness)):
            f.setNumber(b, key, float(val))
        return b
    if "cylinder" in ref or "cone" in ref:
        m = f.add("MathEval")
        f.setString(m, "F", axis_region_expr(ref, inside, outside, thickness))
        return m
    if "sphere" in ref:
        x, y, z, r = (float(v) for v in ref["sphere"])
    else:
        x, y, z = (float(v) for v in ref["point"])
        r = float(ref.get("radius_mm") or 0.0)
    b = f.add("Ball")
    for key, val in (("XCenter", x), ("YCenter", y), ("ZCenter", z), ("Radius", r), ("VIn", inside),
                     ("VOut", outside), ("Thickness", thickness)):
        f.setNumber(b, key, float(val))
    return b


#: automatic refinement's defaults (the engineer can change both with an auto_refinement command)
POINTS_PER_CIRCLE = 12
THROUGH_THICKNESS = 2
#: automatic refinement never asks finer than this share of its part's size
AUTO_FLOOR_SHARE = 0.1
#: the growth rate when the engineer sets none (sizes grow about 1.2-1.5x per element)
DEFAULT_GROWTH = 1.3
HUGE = 1.0e9
#: a ramp from a face this many of its own elements across is flat long enough to show as a line where it ends
PLATEAU_ROWS = 20


def _ref_kind(ref: Any) -> tuple[str, Any]:
    if isinstance(ref, dict):
        for key in REGION_KINDS:
            if key in ref:
                return key, ref
        return "unknown", ref
    s = str(ref)
    if s == "all":
        return "all", None
    if len(s) > 1 and s[0] in "PFE" and s[1:].isdigit():
        return {"P": "part", "F": "face", "E": "edge"}[s[0]], int(s[1:])
    return "unknown", ref


class Sizer:
    """Builds the background field from the commands, one command at a time, recording what became of each."""

    def __init__(self, gmsh, scene: dict[str, Any]):
        self.g = gmsh
        self.f = gmsh.model.mesh.field
        self.scene = scene
        self.vols = [t for _d, t in gmsh.model.getEntities(3)]
        self.part_faces = {int(p["tag"]): [int(f[1:]) for f in p["faces"]] for p in scene["parts"]}
        self.face = {int(f["tag"]): f for f in scene["faces"]}
        self.edge = {int(e["tag"]): e for e in scene["edges"]}
        self.applied: list[dict[str, Any]] = []
        self.growth = DEFAULT_GROWTH
        self.base: dict[int, tuple[float, str]] = {}
        self.replaced: dict[int, int] = {}       # part tag -> the field that sizes it instead of its Constant
        self.finer: list[int] = []
        self.coarser: list[int] = []
        self.auto: dict[int, bool] = {}           # face tag -> automatic refinement on/off
        self.ppc = POINTS_PER_CIRCLE
        self.through = THROUGH_THICKNESS
        self.ramps: list[dict[str, Any]] = []     # the explicit graded ramps, measured before any face size is set
        self.auto_said_on: set[int] = set()       # faces the engineer switched automatic refinement on by name

    # -- small helpers -------------------------------------------------------------------------------------------
    def _done(self, c: dict, done: bool, note: str = "") -> None:
        self.applied.append({"id": c.get("id"), "op": c.get("op"), "done": bool(done), "note": note})

    def _owner_base(self, faces: Sequence[int] = (), curves: Sequence[int] = (), vols: Sequence[int] = ()) -> float:
        owners = set(vols)
        for s in faces:
            owners.update(int(p[1:]) for p in self.face.get(s, {}).get("parts", []))
        for c in curves:
            owners.update(int(p[1:]) for p in self.edge.get(c, {}).get("parts", []))
        sizes = [self.base[v][0] for v in owners if v in self.base]
        if sizes:
            return max(sizes)
        return max((b for b, _ in self.base.values()), default=float(self.scene.get("diag_mm") or 1.0) / 10)

    def _sampling(self, dim: int, tags: list[int], size: float) -> int:
        span = 0.0
        for t in tags:
            x0, y0, z0, x1, y1, z1 = self.g.model.getBoundingBox(dim, t)
            span = max(span, math.dist((x0, y0, z0), (x1, y1, z1)))
        cap = 2000 if dim == 1 else 300
        return int(min(cap, max(20, 2.5 * span / max(size, 1e-9))))

    def _distance(self, refs: list[Any]) -> tuple[int | None, list[int], list[int], list[int], float]:
        """A Distance field from parts, faces, edges and points named in refs; returns (field, faces, curves,
        volumes, extent)."""
        faces, curves, vols, points = [], [], [], []
        for r in refs:
            kind, v = _ref_kind(r)
            if kind == "part":
                vols.append(v)
                faces += self.part_faces.get(v, [])
            elif kind == "face":
                faces.append(v)
            elif kind == "edge":
                curves.append(v)
            elif kind == "point":
                tag = self.g.model.occ.addPoint(*[float(x) for x in v["point"]])
                points.append(tag)
            elif kind == "all":
                vols += self.vols
                for vv in self.vols:
                    faces += self.part_faces.get(vv, [])
        if points:
            self.g.model.occ.synchronize()
        if not (faces or curves or points):
            return None, [], [], [], 0.0
        d = self.f.add("Distance")
        if faces:
            self.f.setNumbers(d, "SurfacesList", sorted(set(faces)))
        if curves:
            self.f.setNumbers(d, "CurvesList", sorted(set(curves)))
        if points:
            self.f.setNumbers(d, "PointsList", points)
        return d, sorted(set(faces)), sorted(set(curves)), sorted(set(vols)), 0.0

    def _threshold(self, dist: int, near: float, far: float, d_min: float, d_max: float, stop: bool) -> int:
        th = self.f.add("Threshold")
        self.f.setNumber(th, "InField", dist)
        self.f.setNumber(th, "SizeMin", float(near))
        self.f.setNumber(th, "SizeMax", float(far))
        self.f.setNumber(th, "DistMin", float(d_min))
        self.f.setNumber(th, "DistMax", float(max(d_max, d_min + 1e-9)))
        if stop:
            self.f.setNumber(th, "StopAtDistMax", 1)
        return th

    def _restrict(self, field: int, vols: list[int]) -> int:
        r = self.f.add("Restrict")
        self.f.setNumber(r, "InField", field)
        self.f.setNumbers(r, "VolumesList", vols)
        faces = sorted({s for v in vols for s in self.part_faces.get(v, [])})
        if faces:
            self.f.setNumbers(r, "SurfacesList", faces)
        try:
            self.f.setNumber(r, "IncludeBoundary", 1)
        except Exception:      # noqa: BLE001 - an older gmsh without the option restricts to the volumes as listed
            pass
        return r

    def _region(self, ref: dict, inside: float, outside: float, thickness: float) -> int:
        return region_field(self.f, ref, inside, outside, thickness)

    def _grow(self, size: float, around: float) -> float:
        return max(around - size, 0.0) / max(self.growth - 1.0, 1e-6)

    # -- which ramp owns a face ----------------------------------------------------------------------------------
    def _box(self, dim: int, tag: int) -> tuple[float, ...]:
        try:
            return tuple(float(v) for v in self.g.model.getBoundingBox(dim, tag))
        except Exception:      # noqa: BLE001 - an entity gmsh does not know has no box
            return ()

    @staticmethod
    def _to_box(p: Sequence[float], b: Sequence[float]) -> float:
        return math.sqrt(sum(max(0.0, b[i] - p[i], p[i] - b[i + 3]) ** 2 for i in range(3)))

    def _ramp_spec(self, c: dict) -> dict[str, Any] | None:
        """An explicit ramp's sources (their boxes) and its sizes, before any field is made."""
        faces, curves, boxes = set(), set(), []
        for r in c.get("from") or []:
            kind, v = _ref_kind(r)
            if kind == "face" and v in self.face:
                faces.add(v)
                boxes.append(self._box(2, v))
            elif kind == "edge" and v in self.edge:
                curves.add(v)
                boxes.append(self._box(1, v))
            elif kind == "part" and v in self.vols:
                for s in self.part_faces.get(v, []):
                    faces.add(s)
                    boxes.append(self._box(2, s))
            elif kind == "point":
                p = [float(x) for x in v["point"]]
                boxes.append((*p, *p))
        boxes = [b for b in boxes if len(b) == 6]
        try:
            near, far, over = float(c["near_mm"]), float(c["far_mm"]), float(c["over_mm"])
        except (KeyError, TypeError, ValueError):
            return None
        if not boxes or far <= near or c.get("within"):
            return None
        over = max(over, (far - near) / max(self.growth - 1.0, 1e-6))
        return {"id": str(c.get("id") or ""), "faces": faces, "curves": curves, "boxes": boxes, "near": near,
                "far": far, "over": over, "from": [str(r) for r in c.get("from") or [] if not isinstance(r, dict)]}

    def _over_face(self, ramp: dict[str, Any], s: int) -> tuple[float, float] | None:
        """The ramp's finest and coarsest size over face s (box distances), or None where it does not reach."""
        fb = self._box(2, s)
        if len(fb) != 6:
            return None
        dmin = min(math.sqrt(sum(max(0.0, b[i] - fb[i + 3], fb[i] - b[i + 3]) ** 2 for i in range(3)))
                   for b in ramp["boxes"])
        if dmin >= ramp["over"]:
            return None
        corners = [(fb[0 + 3 * i], fb[1 + 3 * j], fb[2 + 3 * k]) for i in (0, 1) for j in (0, 1) for k in (0, 1)]
        dmax = max(min(self._to_box(p, b) for b in ramp["boxes"]) for p in corners)

        def at(d: float) -> float:
            return ramp["near"] + (ramp["far"] - ramp["near"]) * min(d, ramp["over"]) / ramp["over"]
        return at(dmin), at(dmax)

    def _owner(self, s: int, flat: float, *, but: str = "") -> tuple[dict[str, Any], tuple[float, float]] | None:
        """The explicit ramp that crosses face s and goes at least as fine there as `flat`, if any: that ramp sizes
        the face, and a flat size on it would only end in a line at the face's edge."""
        for ramp in self.ramps:
            if ramp["id"] == but or s in ramp["faces"]:
                continue
            span = self._over_face(ramp, s)
            if span and span[0] <= flat * 1.0001:
                return ramp, span
        return None

    @staticmethod
    def _ramp_words(ramp: dict[str, Any]) -> str:
        return f"the ramp from {', '.join(ramp['from'][:6])}{' …' if len(ramp['from']) > 6 else ''}"

    # -- the commands --------------------------------------------------------------------------------------------
    def run(self, controls: list[dict[str, Any]]) -> int | None:
        for c in controls:
            if c.get("op") == "growth":
                self.growth = float(c["rate"])
                self._done(c, True, f"sizes grow {self.growth:g}x per element away from a finer place")
        # part sizes first (later commands on the same part win), so every other size knows what is under it
        for c in controls:
            if c.get("op") != "size":
                continue
            for r in c.get("where") or []:
                kind, v = _ref_kind(r)
                if kind == "all":
                    for vv in self.vols:
                        self.base[vv] = (float(c["size_mm"]), str(c.get("id")))
                elif kind == "part" and v in self.vols:
                    self.base[v] = (float(c["size_mm"]), str(c.get("id")))
        for v in self.vols:
            self.auto[v] = True
        # the explicit ramps first, so a face size knows whether a ramp already runs through its face
        for c in controls:
            if c.get("op") == "graded_size":
                spec = self._ramp_spec(c)
                if spec:
                    self.ramps.append(spec)
        face_auto = dict.fromkeys(self.face, True)
        level_scale = 1.0
        for c in controls:
            op = c.get("op")
            if op == "size":
                self._size(c)
            elif op == "graded_size":
                self._graded(c)
            elif op == "expression_size":
                self._expression(c)
            elif op == "auto_refinement":
                on = bool(c.get("on"))
                if c.get("points_per_circle"):
                    self.ppc = float(c["points_per_circle"])
                if c.get("elements_through_thickness"):
                    self.through = float(c["elements_through_thickness"])
                if c.get("level_scale"):
                    level_scale = float(c["level_scale"])
                touched = 0
                for r in c.get("where") or ["all"]:
                    kind, v = _ref_kind(r)
                    faces = (list(self.face) if kind == "all" else self.part_faces.get(v, []) if kind == "part"
                             else [v] if kind == "face" else [])
                    for s in faces:
                        face_auto[s] = on
                        touched += 1
                        if on and kind == "face":
                            self.auto_said_on.add(s)
                        else:
                            self.auto_said_on.discard(s)
                self._done(c, touched > 0, f"automatic refinement {'on' if on else 'off'} on {touched} face(s)"
                           if touched else "names no face or part of this model")
        if level_scale > 0 and abs(level_scale - 1.0) > 1e-9:
            # A MESH FAMILY'S LEVEL (application/version_service, 19 Dec lab plate: the coarse level took 2.5 mm on its
            # 5 mm faces from "half the wall" while the medium took none, and came out with more cells than the
            # medium): the automatic sizes step with the level, as every size the family sets does
            self.ppc, self.through = self.ppc / level_scale, self.through / level_scale
        auto_fields = self._automatic(face_auto)
        return self._combine(auto_fields)

    def _size(self, c: dict) -> None:
        size = float(c["size_mm"])
        notes = []
        any_done = False
        for r in c.get("where") or []:
            kind, v = _ref_kind(r)
            if kind in ("all", "part"):
                any_done = any_done or kind == "all" or v in self.vols
                notes.append(f"{'every part' if kind == 'all' else r} at {size:g} mm")
                continue
            if kind in REGION_KINDS:
                under = self._owner_base()
                if size < under:
                    self.finer.append(self._region(v, size, HUGE, self._grow(size, under)))
                else:
                    self.coarser.append(self._region(v, size, 0.0, 0.0))
                any_done = True
                notes.append(f"the {kind} region at {size:g} mm")
                continue
            if kind not in ("face", "edge"):
                notes.append(f"{r!r} is not a part, face or edge of this model")
                continue
            faces = [v] if kind == "face" else []
            curves = [v] if kind == "edge" else []
            if (kind == "face" and v not in self.face) or (kind == "edge" and v not in self.edge):
                notes.append(f"{r} is not in this model")
                continue
            under = self._owner_base(faces=faces, curves=curves)
            owned = self._owner(v, size) if kind == "face" and size < under else None
            if owned:
                ramp, (lo, hi) = owned
                notes.append(f"{r} at {size:g} mm left to {self._ramp_words(ramp)}, which crosses it at "
                             f"{lo:.3g}-{hi:.3g} mm (a flat size there would end in a line at its edge)")
                any_done = True
                continue
            if size < under:
                d, *_ = self._distance([r])
                if d is None:
                    continue
                self.f.setNumber(d, "Sampling", self._sampling(2 if faces else 1, faces or curves, size))
                self.finer.append(self._threshold(d, size, under, 0.0, self._grow(size, under), True))
            else:
                const = self.f.add("Constant")
                self.f.setNumber(const, "VIn", size)
                self.f.setNumber(const, "VOut", 0.0)
                self.f.setNumbers(const, "SurfacesList" if faces else "CurvesList", faces or curves)
                try:
                    self.f.setNumber(const, "IncludeBoundary", 1)
                except Exception:      # noqa: BLE001
                    pass
                self.coarser.append(const)
            any_done = True
            notes.append(f"{r} at {size:g} mm ({'finer' if size < under else 'not finer'} than the {under:g} mm "
                         "around it)")
        self._done(c, any_done, "; ".join(notes))

    def _graded(self, c: dict) -> None:
        src = list(c.get("from") or [])
        near_asked = float(c.get("near_mm") or 0.0)
        # a ramp FROM a whole face is flat across that face: where another ramp already runs through that face at
        # least as fine, this one's flat start is left out there (the same rule as a face's own size)
        left = []
        for r in list(src):
            kind, v = _ref_kind(r)
            if kind == "face" and v in self.face:
                # (strictly finer: two ramps of the same size from neighbouring faces keep both)
                owned = self._owner(v, near_asked * 0.999, but=str(c.get("id") or ""))
                if owned:
                    src.remove(r)
                    left.append(f"{r} (left to {self._ramp_words(owned[0])}, {owned[1][0]:.3g}-{owned[1][1]:.3g} mm "
                                "there)")
        if left and not src:
            self._done(c, True, "every place it starts from is already graded by another ramp: "
                                + "; ".join(left))
            return
        c = {**c, "from": src}
        d, faces, curves, _vols, _ = self._distance(src)
        if d is None:
            self._done(c, False, "the grading starts from nothing in this model")
            return
        near, far, over = float(c["near_mm"]), float(c["far_mm"]), float(c["over_mm"])
        # ONE SMOOTH RAMP, NEVER STEEPER THAN THE GROWTH LIMIT (live run 3, 15 Dec: 0.51 -> 0.30 -> 0.15 mm in bands
        # 1-2 elements wide at a propeller tip): a size that changes by (far - near) needs (far - near) / (growth - 1)
        # of distance at the growth rate; a shorter over_mm is stretched to that and said
        need = abs(far - near) / max(self.growth - 1.0, 1e-6)
        stretched = need > over * 1.0001
        over = max(over, need)
        self.f.setNumber(d, "Sampling", self._sampling(2 if faces else 1, faces or curves, min(near, far)))
        within = [v for r in c.get("within") or [] for kind, v in [_ref_kind(r)] if kind == "part" and v in self.vols]
        th = self._threshold(d, near, far, float(c.get("start_mm") or 0.0), over, stop=not within)
        if within:
            field = self._restrict(th, within)
            for v in within:
                self.replaced[v] = field
            self._done(c, True, f"{near:g} mm at {', '.join(map(str, c.get('from') or []))} to {far:g} mm "
                                f"{over:g} mm away, through {', '.join(f'P{v}' for v in within)}")
        else:
            self.finer.append(th)
            # FLAT ACROSS A LONG FACE: a ramp from a whole face holds `near` over all of it and climbs from its edges,
            # which shows as a line there - said, with the way out
            long = [s for s in faces if (b := self._box(2, s)) and len(b) == 6
                    and math.dist(b[:3], b[3:]) > PLATEAU_ROWS * near]
            plateau = ""
            if long:
                span = max(math.dist(b[:3], b[3:]) for s in long if len(b := self._box(2, s)) == 6)
                plateau = (f"; it is flat at {near:g} mm across {', '.join(f'F{s}' for s in long[:6])} (up to "
                           f"{span:.3g} mm) and climbs from their edges, which can show as a line there: to taper "
                           "toward an end, grade from that end (its end faces, edges or a point)")
            self._done(c, True, f"{near:g} mm at {', '.join(map(str, c.get('from') or []))} growing to {far:g} mm "
                                f"{over:g} mm away" + (f" (over_mm stretched to {over:.3g} mm: the growth rate "
                                                       f"{self.growth:g} allows no steeper change)" if stretched else "")
                                + plateau + (f"; not from {'; '.join(left)}" if left else ""))

    def _expression(self, c: dict) -> None:
        m = self.f.add("MathEval")
        try:
            self.f.setString(m, "F", str(c["expression"]))
        except Exception as exc:      # noqa: BLE001 - gmsh's own refusal goes back to the engineer
            self._done(c, False, f"gmsh refused the expression: {exc}")
            return
        within = [v for r in c.get("within") or [] for kind, v in [_ref_kind(r)] if kind == "part" and v in self.vols]
        if within:
            field = self._restrict(m, within)
            for v in within:
                self.replaced[v] = field
        else:
            self.finer.append(m)
        self._done(c, True, f"size = {c['expression']} (mm, x y z in mm)"
                            + (f" through {', '.join(f'P{v}' for v in within)}" if within else ""))

    def _automatic(self, face_auto: dict[int, bool]) -> list[int]:
        fields = []
        self.auto_rows: list[dict[str, Any]] = []
        self.ramp_owned: dict[str, list[str]] = {}
        # ONE FIELD PER SIZE, NOT PER FACE (17 Dec, a 255-face SolidWorks IGES: a Distance field for each of ~200
        # faces, every one asked at every point gmsh sized, meshed 101 edges in 529 s and never finished; the faces
        # that take the same size from the same ceiling share one field, which sizes them exactly the same)
        groups: dict[tuple[float, float], list[int]] = {}
        for s, on in face_auto.items():
            if not on:
                continue
            f = self.face[s]
            under = self._owner_base(faces=[s])
            want = []
            if f.get("radius_mm") and f.get("kind") != "Plane":
                want.append(2 * math.pi * float(f["radius_mm"]) / self.ppc)
            if f.get("thickness_mm"):
                want.append(float(f["thickness_mm"]) / self.through)
            if not want:
                continue
            size = max(min(want), under * AUTO_FLOOR_SHARE)
            if size >= under * 0.95:
                continue
            owned = None if s in self.auto_said_on else self._owner(s, size)
            if owned:
                self.ramp_owned.setdefault(owned[0]["id"], []).append(f"F{s}")
                continue
            groups.setdefault((size, under), []).append(s)
            self.auto_rows.append({"face": f"F{s}", "size_mm": round(size, 4)})
        for (size, under), faces in groups.items():
            d = self.f.add("Distance")
            self.f.setNumbers(d, "SurfacesList", faces)
            self.f.setNumber(d, "Sampling", self._sampling(2, faces, size))
            fields.append(self._threshold(d, size, under, 0.0, self._grow(size, under), True))
        for rid, owned_faces in self.ramp_owned.items():
            ramp = next(r for r in self.ramps if r["id"] == rid)
            self.applied.append({"id": "automatic", "op": "auto_refinement", "done": True, "note": (
                f"automatic refinement left off {len(owned_faces)} face(s) {self._ramp_words(ramp)} crosses "
                f"({', '.join(owned_faces[:12])}{' …' if len(owned_faces) > 12 else ''}): the ramp sizes them, so "
                "no face ends in a line at its edge (switch it on by face name to keep it there)")})
        if self.auto_rows:
            # SAID, so the engineer knows what else sizes its faces (live run 3: a propeller blade's faces each took
            # one size from their own median wall - steps at every face seam the engineer's gradings could not
            # smooth, because the finest size wins)
            rows = sorted(self.auto_rows, key=lambda r: r["size_mm"])
            shown = ", ".join(f"{r['face']} {r['size_mm']:g} mm" for r in rows[:12])
            self.applied.append({"id": "automatic", "op": "auto_refinement", "done": True, "note": (
                f"automatic refinement sized {len(rows)} face(s) on its own, one size per face (curvature or half "
                f"its median wall): {shown}{' …' if len(rows) > 12 else ''}. The finest size wins, so on a part "
                "whose wall tapers across several faces these sizes step at each face seam: switch it off there "
                "(set_automatic_refinement) and grade from the thin end (set_graded_size) for one smooth ramp")})
        return fields

    def _combine(self, auto_fields: list[int]) -> int | None:
        base_fields = []
        for v in self.vols:
            if v in self.replaced:
                if self.replaced[v] not in base_fields:
                    base_fields.append(self.replaced[v])
                continue
            if v not in self.base:
                continue
            const = self.f.add("Constant")
            self.f.setNumber(const, "VIn", self.base[v][0])
            self.f.setNumber(const, "VOut", HUGE)
            self.f.setNumbers(const, "VolumesList", [v])
            try:
                self.f.setNumber(const, "IncludeBoundary", 1)
            except Exception:      # noqa: BLE001
                pass
            base_fields.append(const)
        # bonded parts blend at the faces they share: the finer part's size grows into the coarser one
        for v in self.vols:
            for s in self.part_faces.get(v, []):
                others = [int(p[1:]) for p in self.face[s]["parts"] if int(p[1:]) != v]
                for o in others:
                    if v in self.base and o in self.base and self.base[o][0] < self.base[v][0]:
                        d = self.f.add("Distance")
                        self.f.setNumbers(d, "SurfacesList", [s])
                        self.f.setNumber(d, "Sampling", self._sampling(2, [s], self.base[o][0]))
                        base_fields.append(self._threshold(d, self.base[o][0], self.base[v][0], 0.0,
                                                           self._grow(self.base[o][0], self.base[v][0]), True))
        if not base_fields and not self.finer and not auto_fields and not self.coarser:
            return None
        base = None
        if base_fields:
            base = base_fields[0]
            if len(base_fields) > 1:
                base = self.f.add("Min")
                self.f.setNumbers(base, "FieldsList", base_fields)
        middle = base
        if self.coarser:
            middle = self.f.add("Max")
            self.f.setNumbers(middle, "FieldsList", ([base] if base is not None else []) + self.coarser)
        finals = ([middle] if middle is not None else []) + self.finer + auto_fields
        if len(finals) == 1:
            return finals[0]
        top = self.f.add("Min")
        self.f.setNumbers(top, "FieldsList", finals)
        return top


def set_background(gmsh, field: int | None) -> None:
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    if field is not None:
        gmsh.model.mesh.field.setAsBackgroundMesh(field)
