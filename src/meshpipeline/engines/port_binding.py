# Responsibility: Deterministically bind the user's declared patches to the openings the
# tessellation measured, or refuse pre-mesh with an error that says exactly what to fix.
# Boundaries: pure - no I/O, no randomness, no model calls, safe to unit-test exhaustively.
# The caller re-keys its artifacts with apply_binding; physically folding a surplus opening's
# STL into the wall is the driver's job (the binder only records which ones fold).
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

# The symmetric ratio bound of the area test: measured/declared must land in [LO, HI]. A 25%
# band either way separates standard adjacent bores by a full band (40 vs 60 mm differs 2.25x
# in area) while surviving tessellation drift, chamfers and small counterbores.
AREA_RATIO_LO = 0.75
AREA_RATIO_HI = 1.25
# Two declared sizes closer than HI/LO cannot be told apart by the area test under worst-case
# drift - a counterbored 40 can measure like a reduced-bore 50 and bind SWAPPED with no
# ambiguity flag - so ports that close must be resolved by location hints instead (rule 3b).
MIN_CLASS_SEPARATION = AREA_RATIO_HI / AREA_RATIO_LO
# A hint binds only well inside the part and only if it is decisively closer to one opening
# than to the runner-up; otherwise a datum offset or wrong axis convention picks silently.
HINT_MAX_BBOX_FRACTION = 0.25
HINT_MARGIN = 0.5
# BIND BY LOCATION FIRST, THE AREA AS A CHECK. A port whose location decisively picks its opening
# is that opening; its declared size only has to be the same opening's size, not the same
# measurement of it - the band the staging's own match uses (cad/internal_surface.MATCH_RATIO, a
# factor of 2 either way). The 25% band above stays for binding by size alone (rule 3), where
# size is the only evidence. Within 2x a disagreement is two ways of measuring one opening (an
# aorta root's 922 mm2 polygon against its 1,290 mm2 box; a 0.17 mm vessel rounded to 0.01 mm) and
# it is said in the binding's size notes; beyond it the location or the size is wrong.
LOCATED_RATIO_LO = 0.5
LOCATED_RATIO_HI = 2.0
_EPS = 1e-9  # so exact boundary ratios (0.75, 1.25) compare inclusively despite float noise


class BindError(ValueError):
    """A declaration that cannot be bound unambiguously. Raised before any meshing happens,
    so it costs seconds and carries everything the user needs to disambiguate."""


class NoOpeningError(BindError):
    """INT-tmp28: a declared port that no measured opening answers (fewer openings than ports, a location hint near
    none, a size no opening has) - the one refusal an opening left as wall can settle (inside_stage.bind_or_wrap)."""


def _bore_mm(entry: dict):
    """The bore of a declared port. `outer_diameter_mm`, when the intake wrote one beside
    `inner_diameter_mm`, IS the bore - the model reads "between the centre-body outside diameter
    187 mm and the pipe bore diameter 312 mm - a 62 mm radial gap" and files the gap under
    diameter_mm and the bore under a field of its own (job eea4fe22). A diameter smaller than the
    centre body cannot be the bore either; the outer one is."""
    outer, d, inner = entry.get("outer_diameter_mm"), entry.get("diameter_mm"), entry.get("inner_diameter_mm")
    if isinstance(outer, (int, float)) and not isinstance(outer, bool) and outer > 0:
        if d is None or (isinstance(inner, (int, float)) and inner >= (d or 0.0)) or outer > (d or 0.0):
            return float(outer)
    # No bore field, and a "diameter" SMALLER than the centre body: no bore can be, so it is the
    # radial gap the user quoted ("a 49.9 mm radial gap", blade_row_passage_002, job ac839f83) -
    # the bore is the centre body plus a gap each side. Exact for a concentric annulus.
    if (isinstance(d, (int, float)) and not isinstance(d, bool) and isinstance(inner, (int, float))
            and not isinstance(inner, bool) and 0.0 < d < inner):
        return float(inner) + 2.0 * float(d)
    return d


@dataclass(frozen=True)
class DeclaredPatch:
    name: str
    role: str  # "wall" | "inlet" | "outlet"
    diameter_mm: float | None = None
    area_mm2: float | None = None
    width_mm: float | None = None
    height_mm: float | None = None
    near_mm: tuple[float, float, float] | None = None
    interchangeable_with: tuple[str, ...] = ()
    # An ANNULAR opening: the bore (diameter_mm) with a centre body of this diameter inside it.
    # The declared size is then the ring between them - stated, never computed by the model:
    # the blade-row passage intake wrote 31,403 mm2 for a 104,603 mm2 annulus (job a1593cdc)
    # because the schema gave it no way to say "453.3 mm bore around a 268.88 mm hub".
    inner_diameter_mm: float | None = None

    @classmethod
    def from_intake(cls, entry: dict) -> DeclaredPatch:
        near = entry.get("near_mm")
        return cls(
            name=entry["name"],
            role=entry["type"],
            diameter_mm=_bore_mm(entry),
            area_mm2=entry.get("area_mm2"),
            width_mm=entry.get("width_mm"),
            height_mm=entry.get("height_mm"),
            near_mm=tuple(near) if near is not None else None,
            interchangeable_with=tuple(entry.get("interchangeable_with") or ()),
            inner_diameter_mm=entry.get("inner_diameter_mm"),
        )

    def declared_area_m2(self) -> float | None:
        if self.diameter_mm is not None:
            if self.inner_diameter_mm is not None and 0.0 < self.inner_diameter_mm < self.diameter_mm:
                return (math.pi * ((self.diameter_mm / 2.0) ** 2
                                   - (self.inner_diameter_mm / 2.0) ** 2) * 1e-6)
            return math.pi * (self.diameter_mm / 2.0) ** 2 * 1e-6
        if self.area_mm2 is not None:
            return self.area_mm2 * 1e-6
        if self.width_mm is not None and self.height_mm is not None:
            return self.width_mm * self.height_mm * 1e-6
        return None

    def sizing_forms(self) -> int:
        return sum((self.diameter_mm is not None,
                    self.area_mm2 is not None,
                    self.width_mm is not None or self.height_mm is not None))


@dataclass(frozen=True)
class Binding:
    wall_name: str
    port_map: dict[str, str]           # user name -> engine opening key
    folded_into_wall: tuple[str, ...]  # engine opening keys that are blind plugs, not ports
    evidence: tuple[dict, ...]         # one row per bound port, for the disclosure note
    # TWO SIZE FORMS ON ONE PORT: the form each such port was bound by, and the words that say so
    size_forms: dict[str, str] = field(default_factory=dict)
    said: tuple[str, ...] = ()


def _dist(a, b) -> float:
    return math.dist(a, b)


def _equiv_d_mm(area_m2: float) -> float:
    return math.sqrt(4.0 * area_m2 / math.pi) * 1000.0


def _ratio_ok(measured: float, declared: float) -> bool:
    r = measured / declared
    return (AREA_RATIO_LO - _EPS) <= r <= (AREA_RATIO_HI + _EPS)


def _measures(area: float, opening: dict | None) -> list[float]:
    """Every size measure an opening offers: its face area and, when the tessellation
    reports the port face as annular (a ring), the area its inner wire encloses. A
    thin-walled duct's end ring is a few thousand mm² of metal rimming a half-metre
    bore - the declaration talks about the bore, so the ring's metal area alone must
    not be the only thing the declared size is held against."""
    out = [float(area)]
    if opening and opening.get("area") is not None:
        inner = float(opening["area"])
        out.append(inner)
        # A body standing in the bore (an annular passage's centre rod, its own solid) shows a
        # flat face inside the inner wire: the flow crosses the bore LESS that face, which is
        # what a declaration with a centre body states (cad_tessellate records it as "filled").
        filled = float(opening.get("filled") or 0.0)
        if 0.0 < filled < inner:
            out.append(inner - filled)
        # The disc the ring's OUTER wire encloses. When the STEP is the fluid itself (a
        # blade-row passage, an annular duct modelled as the flow volume), the port face IS
        # the annulus and the declaration still quotes "the pipe bore diameter" - that bore is
        # the outer wire, not the inner one, and the ring's own area is the true opening.
        out.append(float(area) + inner)
    return out


def _size_agrees(area: float, opening: dict | None, declared: float) -> bool:
    return any(_ratio_ok(m, declared) for m in _measures(area, opening))


def _located_size_agrees(area: float, opening: dict | None, declared: float) -> bool:
    """The size check on a port its location already picked: the opening's own measured area
    within LOCATED_RATIO_LO/HI of the declared one, or any of a ring's other measures (its bore,
    its bore less a centre body, its outer disc) within the tight band - a ring offers four
    numbers, and a loose band on all of them would let an invented size through."""
    return ((LOCATED_RATIO_LO - _EPS) <= float(area) / declared <= (LOCATED_RATIO_HI + _EPS)
            or _size_agrees(area, opening, declared))


def _frame(t: dict) -> str:
    return (f"engine frame (metres): bbox_min={t['bbox_min']} bbox_max={t['bbox_max']} - "
            f"state locations in these coordinates")


def _listing(openings: list[tuple]) -> str:
    rows = []
    for key, a, c, opening in openings:
        row = (f"  {key}: centroid=({c[0]:.4f}, {c[1]:.4f}, {c[2]:.4f}) m, "
               f"area={a * 1e6:.1f} mm2, equivalent diameter={_equiv_d_mm(a):.1f} mm")
        if opening and opening.get("area") is not None:
            oa = float(opening["area"])
            row += (f" (ring face; inner opening {oa * 1e6:.1f} mm2, "
                    f"equivalent diameter {_equiv_d_mm(oa):.1f} mm)")
        rows.append(row)
    return "\n".join(rows)


#: INT-tmp14: a hint nearly as near two openings binds the one whose PLANE it lies on - its distance off that plane at
#: most this share of its distance off the other's (two mouths 25 mm apart facing opposite ways never tie)
RULE_PLANE_TIE = "INT-tmp14"
PLANE_TIE_MARGIN = 0.5
#: ...and the farther plane at least this share of the smaller opening's size (square root of its area) off the hint
PLANE_TIE_MIN_SHARE = 0.05


def _plane_pick(hint_m: tuple, two: list, openings: dict) -> int | None:
    """INT-tmp14: which of two candidate openings (`two`, as ranked: [(key, (area, centroid, opening))]) the hint lies
    on the plane of - by each opening's recorded unit normal; None when either has no normal or neither plane is
    decisively nearer."""
    if len(two) < 2:
        return None
    off = []
    for key, (_a, c, _o) in two:
        o = openings.get(key) or {}
        n = o.get("normal") or o.get("plane_normal")      # (a plane's normal: its sign is not read)
        if not n or len(n) != 3:
            return None
        nn = math.sqrt(sum(float(v) ** 2 for v in n)) or 0.0
        if nn <= 0.0:
            return None
        off.append(abs(sum((float(h) - float(ci)) * float(v) / nn for h, ci, v in zip(hint_m, c, n))))
    # planes that (nearly) coincide - two mouths side by side on one face - tell nothing: the tie stands
    size = math.sqrt(max(min(float(two[0][1][0]), float(two[1][1][0])), 0.0))
    if max(off) <= PLANE_TIE_MIN_SHARE * size:
        return None
    if off[0] <= PLANE_TIE_MARGIN * off[1]:
        return 0
    if off[1] <= PLANE_TIE_MARGIN * off[0]:
        return 1
    return None


#: A PORT GIVEN MORE THAN ONE SIZE FORM IS BOUND, NEVER REFUSED (19 Dec lab: a box duct's inlet typed as "30 mm
#: diameter" and "900 mm2" was refused here, and the staging fell to the inside wrap, which held every cell to the
#: wrap's reach: the family's three levels built one mesh). The form whose area is nearest a measured opening (the one
#: nearest its location hint, when it has one) is the one bound, and that is said.
RULE_SIZE_FORMS = "INT-tmp49"
_FORMS = (("diameter", "diameter"), ("area", "area"), ("wh", "width x height"))


def _one_form(p: DeclaredPatch, form: str) -> DeclaredPatch:
    if form == "diameter":
        return replace(p, area_mm2=None, width_mm=None, height_mm=None)
    if form == "area":
        return replace(p, diameter_mm=None, inner_diameter_mm=None, width_mm=None, height_mm=None)
    return replace(p, diameter_mm=None, inner_diameter_mm=None, area_mm2=None)


def _form_words(p: DeclaredPatch, form: str) -> str:
    if form == "diameter":
        return f"a {p.diameter_mm:g} mm diameter"
    if form == "area":
        return f"a {p.area_mm2:g} mm² area"
    return f"{p.width_mm:g} x {p.height_mm:g} mm"


def one_size_form(p: DeclaredPatch, openings: list) -> tuple[DeclaredPatch, str, str]:
    """(the port with one size form, that form, the words saying which was used) - RULE_SIZE_FORMS. `openings`: the
    measured (key, area m2, centroid m, opening) rows."""
    forms = [f for f, _w in _FORMS if _one_form(p, f).sizing_forms() == 1 and _one_form(p, f).declared_area_m2()]
    if not forms:
        return p, "", ""
    pool = openings
    if p.near_mm is not None and openings:
        hint = tuple(v / 1000.0 for v in p.near_mm)
        pool = [min(openings, key=lambda o: _dist(o[2], hint))]
    def miss(f: str) -> tuple[float, float]:
        a = float(_one_form(p, f).declared_area_m2() or 0.0)
        best = min(pool, key=lambda o: abs(math.log(max(float(o[1]), 1e-30) / a))) if pool and a > 0 else None
        return (abs(math.log(max(float(best[1]), 1e-30) / a)) if best else math.inf,
                float(best[1]) if best else 0.0)
    chosen = min(forms, key=lambda f: miss(f)[0])
    area = miss(chosen)[1]
    given = " and ".join(_form_words(p, f) for f in forms)
    words = (f"{p.name} was given as {given}: {_form_words(p, chosen)} matches the opening there"
             + (f" ({area * 1e6:.0f} mm²)" if area > 0 else "") + ", so that is the size it was bound by")
    return _one_form(p, chosen), chosen, words


def bind_ports(declared: list[DeclaredPatch], t: dict) -> Binding:
    walls = [d for d in declared if d.role == "wall"]
    ports = [d for d in declared if d.role in ("inlet", "outlet")]
    if len(walls) != 1:
        raise BindError(f"the declaration must carry exactly one wall patch, found "
                        f"{len(walls)}: {[w.name for w in walls]}")
    unknown = [d.name for d in declared if d.role not in ("wall", "inlet", "outlet")]
    if unknown:
        raise BindError(f"unknown roles for patches {unknown}; expected wall, inlet or outlet")

    openings = [(key, rec["area"], tuple(rec["centroid"]), rec.get("opening"))
                for key, rec in sorted(t["openings"].items())]
    frame = _frame(t)

    # Rule 0: every port must be bindable by SOMETHING - one sizing form, a location, or both. A port given more
    # than one size form is bound by the one a measured opening matches (RULE_SIZE_FORMS)
    size_forms: dict[str, str] = {}
    said: list[str] = []
    for i, p in enumerate(ports):
        if p.sizing_forms() > 1:
            p, form, words = one_size_form(p, openings)
            if form:
                ports[i] = p
                size_forms[p.name] = form
                said.append(words)
        if p.declared_area_m2() is None and p.near_mm is None:
            raise BindError(f"port '{p.name}' has no size and no location - state its "
                            f"diameter (or area, or width x height) or roughly where it is.\n"
                            f"Detected openings:\n{_listing(openings)}\n{frame}")

    # Rule 1, missing side: fewer openings than declared ports is unfixable here - either the
    # opening's planar face is encoded as a B-spline (the detector misses it) or the declaration
    # names a port the part does not have. Both need the user, not a retry.
    if len(openings) < len(ports):
        raise NoOpeningError(
            f"declared {len(ports)} ports but only {len(openings)} openings were detected.\n"
            f"Detected openings:\n{_listing(openings)}\n{frame}\n"
            f"If a real opening is missing its face may be modelled as a B-spline rather than "
            f"a plane - pass opening_faces to identify the opening faces explicitly.")

    pool: dict[str, tuple] = {k: (a, c, o) for k, a, c, o in openings}
    bound: dict[str, str] = {}
    diag = _dist(t["bbox_min"], t["bbox_max"])

    # Rule 2: location hints bind first, in name order (deterministic). A hint must be inside
    # the part's neighbourhood, decisively nearer its opening than the runner-up, and - when the
    # port also declares a size - agree with the measured area, so a wrong-frame hint cannot
    # override the size evidence silently.
    for p in sorted((q for q in ports if q.near_mm is not None), key=lambda q: q.name):
        hint = p.near_mm
        assert hint is not None  # the filter above guarantees it; mypy cannot see through sorted
        hint_m = tuple(v / 1000.0 for v in hint)
        declared_area = p.declared_area_m2()
        if p.name in pool and t["openings"][p.name].get("declared"):
            # THE STAGING ALREADY BOUND IT: the surface staging matched this very declaration to
            # its opening by the same location (and size) and keyed the opening by the port's
            # name (cad/internal_surface.write_staged marks it `declared`). Re-picking it by the
            # nearest centroid could only swap two coaxial mouths.
            key = p.name
            area, centroid, opening = pool[key]
            if declared_area is not None and not _located_size_agrees(area, opening, declared_area):
                raise BindError(
                    f"port '{p.name}' was matched to its opening by location, but that opening "
                    f"measures {area * 1e6:.1f} mm2 (equivalent diameter {_equiv_d_mm(area):.1f} mm) "
                    f"while the port declares {declared_area * 1e6:.1f} mm2 - the location and the "
                    f"size disagree by more than two measurements of one opening can, so one of "
                    f"them is wrong.\nDetected openings:\n{_listing(openings)}\n{frame}")
            bound[p.name] = key
            del pool[key]
            continue
        ranked = sorted(pool.items(), key=lambda kv: _dist(hint_m, kv[1][1]))
        key, (area, centroid, opening) = ranked[0]
        d1 = _dist(hint_m, centroid)
        d2 = _dist(hint_m, ranked[1][1][1]) if len(ranked) > 1 else math.inf
        if d1 > HINT_MAX_BBOX_FRACTION * diag:
            raise NoOpeningError(
                f"port '{p.name}' states a location {p.near_mm} mm but the nearest detected "
                f"opening is {d1:.4f} m away (limit {HINT_MAX_BBOX_FRACTION * diag:.4f} m) - "
                f"the hint does not plausibly refer to any opening.\n"
                f"Detected openings:\n{_listing(openings)}\n{frame}")
        if d1 > HINT_MARGIN * d2:
            # INT-tmp14: two openings near alike from the hint are told apart by their planes (each opening's
            # normal): the hint lies on its own opening's plane, never on the other's
            d3 = _dist(hint_m, ranked[2][1][1]) if len(ranked) > 2 else math.inf
            won = _plane_pick(hint_m, ranked[:2], t["openings"]) if d1 <= HINT_MARGIN * d3 else None
            if won is not None:
                key, (area, centroid, opening) = ranked[won]
                d1, d2 = 0.0, math.inf
        if d1 > HINT_MARGIN * d2:
            k2, (a2, c2, _o2) = ranked[1]
            raise BindError(
                f"port '{p.name}' states a location {p.near_mm} mm that does not decisively "
                f"pick one opening: {key} at ({centroid[0]:.4f}, {centroid[1]:.4f}, "
                f"{centroid[2]:.4f}) m is {d1:.4f} m away and {k2} at ({c2[0]:.4f}, "
                f"{c2[1]:.4f}, {c2[2]:.4f}) m is {d2:.4f} m away - state a location nearer "
                f"the intended opening.\n{frame}")
        if declared_area is not None and not _located_size_agrees(area, opening, declared_area):
            raise BindError(
                f"port '{p.name}' points at opening {key} by location, but that opening "
                f"measures {area * 1e6:.1f} mm2 (equivalent diameter "
                f"{_equiv_d_mm(area):.1f} mm) while the port declares "
                f"{declared_area * 1e6:.1f} mm2 - the location and the size disagree by more "
                f"than two measurements of one opening can, so one of them is wrong."
                f"\nDetected openings:\n{_listing(openings)}\n{frame}")
        bound[p.name] = key
        del pool[key]

    # Rule 3: size classes for the remaining ports. Rule 0 guarantees each has a size.
    remaining = [p for p in ports if p.name not in bound]
    classes: dict[float, list[DeclaredPatch]] = {}
    for p in remaining:
        declared_class_area = p.declared_area_m2()
        # rule 0 guaranteed a size or a hint; hinted ports were bound (or refused) in rule 2,
        # so every remaining port has a size
        assert declared_class_area is not None
        classes.setdefault(declared_class_area, []).append(p)

    # Rule 3b (binder backstop; intake also refuses earlier): size classes the area test cannot
    # separate at worst-case drift may not coexist without hints - this is exactly how a
    # counterbored 40 binds swapped against a reduced-bore 50 with no ambiguity raised.
    areas = sorted(classes)
    for lo, hi in zip(areas, areas[1:]):
        if hi / lo < MIN_CLASS_SEPARATION - _EPS:
            lo_names = [p.name for p in classes[lo]]
            hi_names = [p.name for p in classes[hi]]
            raise BindError(
                f"declared port sizes are too close to tell apart reliably: {lo_names} "
                f"({lo * 1e6:.1f} mm2) vs {hi_names} ({hi * 1e6:.1f} mm2) differ by less "
                f"than the area test can separate under normal manufacturing drift. State "
                f"rough locations (near_mm) for these ports.\n"
                f"Detected openings:\n{_listing(openings)}\n{frame}")

    # Band-uniqueness: an opening the area test cannot assign to ONE class is fatal.
    matches: dict[str, list[float]] = {}
    for key, (area, _c, opening) in pool.items():
        matches[key] = [a for a in classes if _size_agrees(area, opening, a)]
        if len(matches[key]) > 1:
            raise BindError(
                f"detected opening {key} ({area * 1e6:.1f} mm2, equivalent diameter "
                f"{_equiv_d_mm(area):.1f} mm) matches more than one declared size - the "
                f"declaration cannot be bound by size alone. State rough locations "
                f"(near_mm).\nDetected openings:\n{_listing(openings)}\n{frame}")

    for class_area, class_ports in sorted(classes.items()):
        candidates = sorted((k for k, m in matches.items() if m == [class_area]),
                            key=lambda k: pool[k][1])
        names = sorted(p.name for p in class_ports)
        if len(candidates) < len(class_ports):
            raise NoOpeningError(
                f"declared ports {names} ({class_area * 1e6:.1f} mm2) match only "
                f"{len(candidates)} detected opening(s) of that size - a declared port has "
                f"no opening.\nDetected openings:\n{_listing(openings)}\n{frame}\n"
                f"If a real opening is missing its face may be modelled as a B-spline rather "
                f"than a plane - pass opening_faces to identify the opening faces explicitly.")
        if len(candidates) > len(class_ports):
            raise BindError(
                f"{len(candidates)} detected openings match the declared size of ports "
                f"{names} ({class_area * 1e6:.1f} mm2) but only {len(class_ports)} such "
                f"port(s) are declared - a same-size surplus opening cannot be folded into "
                f"the wall safely. If it is a real port, declare it; if it is a blind plug, "
                f"identify the true openings with opening_faces or state locations "
                f"(near_mm).\nDetected openings:\n{_listing(openings)}\n{frame}")
        if len(class_ports) > 1:
            # Rule 4: same size, same class - binding is arbitrary, which is only acceptable
            # when the user SAID the ports are interchangeable. Twin feeds carrying hot and
            # cold streams look identical here, and no gate downstream could catch a swap.
            roles = {p.role for p in class_ports}
            confirmed = all(
                q.name in p.interchangeable_with and p.name in q.interchangeable_with
                for p in class_ports for q in class_ports if p.name != q.name)
            if len(roles) > 1 or not confirmed:
                raise BindError(
                    f"ports {names} declare the same size ({class_area * 1e6:.1f} mm2) and "
                    f"cannot be told apart. If they truly carry no distinct streams, mark "
                    f"them interchangeable; otherwise state rough locations (near_mm).\n"
                    f"Detected openings:\n{_listing(openings)}\n{frame}")
            # Deterministic tie-break, stable across attempt re-tessellation: names in
            # lexicographic order onto candidates in centroid (x, y, z) order.
        for name, key in zip(names, candidates):
            bound[name] = key
        for key in candidates:
            del pool[key]

    # Whatever remains matched no declared size: blind plugs and machining faces fold into the
    # wall. (Anything that DID match a declared size was refused above, so this is safe.)
    folded = tuple(sorted(pool))

    by_name = {p.name: p for p in ports}
    evidence = tuple(
        {"name": name, "role": by_name[name].role, "engine_key": key,
         "centroid": list(t["openings"][key]["centroid"]),
         "area_m2": t["openings"][key]["area"],
         # only ring (annular) port faces carry it: the area the inner wire encloses -
         # the size the user's declaration matched when the metal ring's own area could
         # not (a thin-walled duct's end ring around a large bore)
         **({"opening_area_m2": t["openings"][key]["opening"]["area"]}
            if t["openings"][key].get("opening") else {})}
        for name, key in sorted(bound.items()))
    return Binding(wall_name=walls[0].name, port_map=dict(sorted(bound.items())),
                   folded_into_wall=folded, evidence=evidence, size_forms=size_forms, said=tuple(said))


def declaration_targets(intake_patches: list) -> list:
    """The declaration reduced to what face selection needs: name, target area in m², and the
    location hint in metres. Ports only; [] when nothing is declared."""
    out = []
    for p in (intake_patches or []):
        if not isinstance(p, dict) or (p.get("type") or "").strip() not in ("inlet", "outlet"):
            continue
        dp = DeclaredPatch.from_intake(p)
        out.append({"name": dp.name, "area_m2": dp.declared_area_m2(),
                    "near_m": (tuple(v / 1000.0 for v in dp.near_mm) if dp.near_mm else None),
                    # the declared SHAPE, for candidates whose opening is an inner wire:
                    # circles are matched by bore diameter, rectangles by W x H
                    "d_m": (dp.diameter_mm / 1000.0 if dp.diameter_mm is not None else None),
                    # INT-tmp47: a ring round a centre body - the body's diameter (its own end face is no port)
                    **({"inner_d_m": dp.inner_diameter_mm / 1000.0}
                       if dp.diameter_mm is not None and dp.inner_diameter_mm is not None
                       and 0.0 < dp.inner_diameter_mm < dp.diameter_mm else {}),
                    "wh_m": ((dp.width_mm / 1000.0, dp.height_mm / 1000.0)
                             if dp.width_mm is not None and dp.height_mm is not None
                             else None)})
    return out


def bind_intake(t: dict, intake_patches: list, *, bore: bool = True) -> tuple[dict, str, str]:
    """Bind intake-declared patches onto the measured openings: (t re-keyed to user names,
    wall key, binding-evidence note). No declaration -> t untouched, engine-canonical keys and
    an empty note, so programmatic submits keep today's behaviour exactly. A BindError
    propagates to the caller - a pre-mesh refusal, not a meshing failure. Shared by every
    engine that carves internal flow (snappy, cfmesh), so a combiner binds identically
    whichever engine meshes it. `bore`: the fluid is the bore of a part declared a body (not the
    solid itself) - which measure of a ring port face the flow crosses (region_check.flow_area_m2),
    for the note on a typed size the geometry disagrees with."""
    declared = [p for p in (intake_patches or []) if isinstance(p, dict)]
    if not declared:
        return t, "wall", ""
    b = bind_ports([DeclaredPatch.from_intake(p) for p in declared], t)
    out = apply_binding(t, b)
    if b.size_forms:
        # RULE_SIZE_FORMS: the size each such port was bound by is the one its notes compare
        keep = {"diameter": ("diameter_mm", "outer_diameter_mm", "inner_diameter_mm"), "area": ("area_mm2",),
                "wh": ("width_mm", "height_mm")}
        drop = {k for ks in keep.values() for k in ks}
        declared = [({k: v for k, v in p.items() if k not in drop or k in keep[b.size_forms[str(p.get("name"))]]}
                     if str(p.get("name")) in b.size_forms else p) for p in declared]
        out["binding"]["size_forms"] = dict(b.size_forms)
    # A TYPED SIZE THE GEOMETRY DISAGREES WITH, said before meshing: the measured opening is the
    # one meshed and judged (engines/region_check). pvc_mixing_tee's "about 20 mm" bound to the
    # pipe end's 330 mm2 metal ring, and the 801 mm2 bore it opens into is what the flow crosses.
    from meshpipeline.engines.region_check import measured_port_areas, size_notes, typed_port_areas
    sizes = size_notes(declared, measured_port_areas(out["openings"], bore=bore,
                                                     typed=typed_port_areas(declared)))
    out["binding"]["size_notes"] = sizes
    rows = "; ".join(
        f"{p['name']} ({p['role']}) at ({', '.join(f'{v:.3f}' for v in p['centroid'])}) m, "
        f"{float(p['area_m2']) * 1e6:.0f} mm²"
        + (f" (ring face; opening {float(p['opening_area_m2']) * 1e6:.0f} mm²)"
           if p.get("opening_area_m2") is not None else "")
        for p in out["binding"]["ports"])
    note = (f"bound to your declared ports: {rows}; wall = {b.wall_name}"
            + (f"; {len(b.folded_into_wall)} blind face(s) folded into the wall"
               if b.folded_into_wall else "")
            + (". Sizes: " + "; ".join(sizes) if sizes else "")
            + ("".join(f". {w}" for w in b.said)))
    return out, b.wall_name, note


def apply_binding(t: dict, b: Binding) -> dict:
    """Re-key the tessellation output so the user's names are the only names downstream.
    Folded openings leave 'openings' and their STLs move to 'folded_stls' for the driver to
    merge into the wall surface."""
    inverse = {engine: user for user, engine in b.port_map.items()}
    out = dict(t)
    out["stls"] = {b.wall_name: t["stls"]["wall"],
                   **{inverse[k]: v for k, v in t["stls"].items()
                      if k != "wall" and k in inverse}}
    out["folded_stls"] = {k: t["stls"][k] for k in b.folded_into_wall}
    out["openings"] = {inverse[k]: v for k, v in t["openings"].items() if k in inverse}
    out["binding"] = {"wall_name": b.wall_name,
                      "ports": [dict(row) for row in b.evidence],
                      "folded_into_wall": list(b.folded_into_wall)}
    return out
