# Responsibility: Check, for every engine alike, that each inlet and outlet the mesh delivers is the opening the user declared - the same size - so a mesh of the wrong region cannot pass with every other gate green.
# Owns: the delivered-vs-expected port area rule (expected = the opening measured on the geometry, else the size declared), the declared area of a port, the plain-words note when a typed size disagrees with the measured opening, the workspace record of measured openings, and reading delivered patch areas off an OpenFOAM case's VTK boundary.
# Boundaries: it reads the manifest and the workspace; it meshes nothing. Each engine records its patch areas (manifest quality "patch_areas_m2") and the openings its staging measured (quality "port_openings_m2"), and declares the gate in its chain.
# Collaborates with: engines/gates.py (GateCtx, refuse), the engines' finalize steps, engines/vmtk (its staged-cap check calls port_area_misses).
"""IS EACH PORT THE OPENING THAT WAS ASKED FOR?

A mesh can be valid, well shaped, carry every approved patch name and still be the wrong thing: an
inlet patch that took in the wall round the opening, a fill of a pipe's metal skin instead of its
bore, an annulus meshed as a full pipe with its centre body dropped. The size of each delivered
inlet and outlet gives each of these away, whatever engine made it: it must match the opening. On
the HOME-TURF lab audit (2026-10-06, 212 passing runs) six gmsh fluid-domain meshes passed every
gate with an inlet or outlet 2.4 to 5.3 times the declared opening - the builder's port groups had
swept in wall faces next to the openings.

WHICH SIZE IS THE OPENING. The one MEASURED on the geometry whenever the staging measured one: the
area the flow crosses at the port (flow_area_m2: a part declared a body has its fluid in the bore,
so a ring port face's inner wire less any centre body standing in it; a fluid solid's port face
itself; a surface staging's lid; gmsh measures the face its binder finds). The size the user TYPED
is used only when nothing was measured. A typed size is
often a guess: pvc_mixing_tee's spec says "about 20 mm" for a 32 mm bore (314 against 801 mm2),
and judged against the typed size every engine's correct mesh was refused. When the two disagree
the user is told so in plain words before meshing (size_notes) - not by a gate failure after it.

The band is wide on purpose: a staged lid and the delivered patch differ by the mesh's own
faceting, and a delivered port outside PORT_AREA_BAND of the opening is a different region, not a
rounding.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

#: delivered / expected port area outside this band = the port is not that opening
PORT_AREA_BAND = (0.6, 1.6)

#: a typed size within this band of the measured opening agrees with it (the port binder's own band,
#: engines/port_binding AREA_RATIO_LO/HI); outside it the user is told the measured size is used
SIZE_AGREES_BAND = (0.75, 1.25)

#: the openings the staging measured, {port: m2}, written beside the case for finalize and the gate
PORT_OPENINGS_FILE = "port_openings.json"


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def declared_port_area_m2(patch: Mapping) -> float | None:
    """The area the user declared for an inlet/outlet, in m2: a bore's disc, an annulus's ring, a
    rectangle, or a stated area. None for a port declared by location alone."""
    d, inner = _num(patch.get("diameter_mm")), _num(patch.get("inner_diameter_mm"))
    outer = _num(patch.get("outer_diameter_mm"))
    w, h, a = _num(patch.get("width_mm")), _num(patch.get("height_mm")), _num(patch.get("area_mm2"))
    if a:
        return a * 1e-6
    if inner and (outer or d):
        bore = max(outer or 0.0, d or 0.0)
        if bore > inner:
            return math.pi / 4.0 * (bore * bore - inner * inner) * 1e-6
    if d:
        return math.pi / 4.0 * d * d * 1e-6
    if w and h:
        return w * h * 1e-6
    return None


#: a ring's inner wire is its own bore when their centres are this close (a fraction of the bore's
#: across): pvc_mixing_tee's socket rings sit exactly round their bores; hvac_transition_duct's
#: flange plate's cut-out is 50 mm off its centre and holds the duct's own end inside it
CONCENTRIC_FRACTION = 0.05


def _concentric(rec: Mapping, opening: Mapping, inner: float) -> bool:
    try:
        off = math.dist([float(v) for v in rec["centroid"]], [float(v) for v in opening["centroid"]])
    except (KeyError, TypeError, ValueError):
        return False
    return off <= CONCENTRIC_FRACTION * math.sqrt(4.0 * inner / math.pi)


def flow_area_m2(rec: Mapping, *, bore: bool, typed: float | None = None) -> float | None:
    """The area the flow crosses at one staged opening, in m2; None when the staged faces do not
    say it plainly. A surface staging measured its lid ("flow_area"). A CAD port face
    (cad_tessellate) is read by which side is the fluid. The solid is the fluid, or the port face
    is a plain disc: the face itself. The fluid is the BORE of a part declared a body (`bore`) and
    the face is a ring: what its inner wire encloses, less the end face of a body standing in it
    (an annulus's centre rod, "filled") - taken when it agrees with the size typed (`typed`), or
    when the ring is a clean one round its own bore (nothing standing in it, concentric). A ring
    that is neither - a flange plate whose cut-out holds another solid's end - does not say which
    area the flow crosses, and the typed size stands."""
    if not isinstance(rec, Mapping):
        return None
    lid = _num(rec.get("flow_area"))
    if lid:
        return lid
    opening = rec.get("opening") if isinstance(rec.get("opening"), Mapping) else None
    inner = _num(opening.get("area")) if opening else None
    if not (bore and opening and inner):
        return _num(rec.get("area"))
    filled = _num(opening.get("filled")) or 0.0
    left = inner - filled if filled < inner else inner
    if not typed or SIZE_AGREES_BAND[0] <= left / typed <= SIZE_AGREES_BAND[1]:
        return left
    if not filled and _concentric(rec, opening, inner):
        return inner
    return None


def typed_port_areas(intake_patches) -> dict[str, float]:
    """{port: m2} of every declared inlet/outlet that states a size."""
    out: dict[str, float] = {}
    for p in intake_patches or []:
        if (isinstance(p, Mapping) and str(p.get("type") or "") in ("inlet", "outlet")
                and p.get("name")):
            a = declared_port_area_m2(p)
            if a:
                out[str(p["name"])] = a
    return out


def measured_port_areas(openings: Mapping | None, *, bore: bool = True,
                        typed: Mapping[str, float] | None = None) -> dict[str, float]:
    """{port: the area the flow crosses there, m2} off a staging record's openings
    (flow_area_m2, each held against its typed size in `typed`); openings with no plain measure
    are left out."""
    typed = dict(typed or {})
    out: dict[str, float] = {}
    for name, rec in dict(openings or {}).items():
        a = (flow_area_m2(rec, bore=bore, typed=typed.get(str(name)))
             if isinstance(rec, Mapping) else None)
        if a:
            out[str(name)] = a
    return out


def expected_port_areas(intake_patches, measured: Mapping[str, float] | None = None
                        ) -> dict[str, tuple[float, str]]:
    """{port: (area m2, "measured" | "declared")} for every declared inlet/outlet: the opening
    measured on the geometry where there is one, else the size the user declared; a port with
    neither is left out."""
    measured = {str(k): v for k, v in dict(measured or {}).items() if _num(v)}
    out: dict[str, tuple[float, str]] = {}
    for p in intake_patches or []:
        if not (isinstance(p, Mapping) and str(p.get("type") or "") in ("inlet", "outlet")
                and p.get("name")):
            continue
        name = str(p["name"])
        if name in measured:
            out[name] = (float(measured[name]), "measured")
        else:
            a = declared_port_area_m2(p)
            if a:
                out[name] = (a, "declared")
    return out


def _across_mm(area_m2: float) -> float:
    return math.sqrt(4.0 * area_m2 / math.pi) * 1000.0


def _typed(p: Mapping) -> str:
    d, inner = _num(p.get("diameter_mm")), _num(p.get("inner_diameter_mm"))
    w, h, a = _num(p.get("width_mm")), _num(p.get("height_mm")), _num(p.get("area_mm2"))
    if a:
        return f"{a:,.0f} mm2"
    if d and inner:
        return f"an annulus about {d:g} mm across round a {inner:g} mm centre"
    if d:
        return f"about {d:g} mm across"
    return f"{w:g} x {h:g} mm" if w and h else ""


def size_notes(intake_patches, measured: Mapping[str, float] | None,
               band: tuple[float, float] = SIZE_AGREES_BAND) -> list[str]:
    """One plain sentence for each declared inlet/outlet whose typed size disagrees with the
    opening measured on the geometry - said before meshing, and the measured one is used."""
    out = []
    measured = dict(measured or {})
    for p in intake_patches or []:
        if not (isinstance(p, Mapping) and str(p.get("type") or "") in ("inlet", "outlet")):
            continue
        if not _disagrees(p, measured, band):
            continue
        name = str(p.get("name") or "")
        typed, got = declared_port_area_m2(p) or 0.0, float(measured[name])
        round_bore = _num(p.get("diameter_mm")) and not _num(p.get("inner_diameter_mm"))
        size = (f"{_across_mm(got):.0f} mm across ({got * 1e6:,.0f} mm2)" if round_bore
                else f"{got * 1e6:,.0f} mm2 (about {_across_mm(got):.0f} mm across)")
        said = _typed(p) or f"{typed * 1e6:,.0f} mm2"
        out.append(f"{name}: you said {said}; the opening measures {size}; using the measured "
                   "opening")
    return out


#: the fields a declared port states its size in (engines/port_binding.DeclaredPatch)
_SIZE_KEYS = ("diameter_mm", "inner_diameter_mm", "outer_diameter_mm", "width_mm", "height_mm",
              "area_mm2")


def _disagrees(p: Mapping, measured: Mapping[str, float], band: tuple[float, float]) -> bool:
    typed, got = declared_port_area_m2(p), _num(measured.get(str(p.get("name") or "")))
    if typed is None or got is None:
        return False
    return not band[0] <= got / typed <= band[1]


def trusted_declaration(intake_patches, measured: Mapping[str, float] | None,
                        band: tuple[float, float] = SIZE_AGREES_BAND) -> list:
    """The declaration as the mesh is SIZED from: every port whose typed size the measured opening
    disagrees with (the ports size_notes speaks of) loses its typed size, so the measured opening
    sizes the mesh there as it is judged there. pvc_mixing_tee's "about 20 mm" on a 32 mm bore
    sized snappy's cells for a 20 mm pipe: 1.2M cells where the 32 mm declaration takes 0.39M."""
    measured = dict(measured or {})
    out = []
    for p in intake_patches or []:
        if (isinstance(p, Mapping) and str(p.get("type") or "") in ("inlet", "outlet")
                and _disagrees(p, measured, band)):
            out.append({k: v for k, v in p.items() if k not in _SIZE_KEYS})
        else:
            out.append(p)
    return out


def record_port_openings(workspace, openings: Mapping | None, *, bore: bool = True,
                         intake_patches=None) -> dict[str, float]:
    """Write the staging's measured openings ({port: m2}, measured_port_areas against the sizes
    the declaration typed) beside the case, for finalize to carry into the manifest and the gate
    to judge by; returns them ({} and nothing written when none)."""
    import json
    measured = measured_port_areas(openings, bore=bore, typed=typed_port_areas(intake_patches))
    if measured:
        (Path(workspace) / PORT_OPENINGS_FILE).write_text(
            json.dumps({k: round(v, 10) for k, v in measured.items()}, indent=1))
    return measured


def recorded_port_openings(workspace) -> dict[str, float]:
    """{port: m2} the staging recorded (record_port_openings); {} when none."""
    import json
    try:
        raw = json.loads((Path(workspace) / PORT_OPENINGS_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return {str(k): float(v) for k, v in dict(raw or {}).items() if _num(v) is not None}


def port_area_misses(delivered: Mapping[str, float], expected: Mapping[str, float],
                     band: tuple[float, float] = PORT_AREA_BAND) -> list[dict]:
    """[{name, delivered_m2, expected_m2, ratio}] for every port whose delivered area falls outside
    `band` of the expected one. A port with no delivered area, or none expected, is not judged."""
    out = []
    for name, want in expected.items():
        got = delivered.get(name)
        w, g = _num(want), _num(got)
        if w is None or g is None:
            continue
        ratio = g / w
        if not band[0] <= ratio <= band[1]:
            out.append({"name": name, "delivered_m2": g, "expected_m2": w,
                        "ratio": round(ratio, 3)})
    return out


def patch_areas_from_vtk(workspace) -> dict[str, float]:
    """{patch: area m2} of an OpenFOAM case's boundary, read off the latest foamToVTK boundary
    files (the ones engines/surface_deliverable converts). {} when there are none."""
    from meshpipeline.engines.surface_deliverable import _patch_files
    out: dict[str, float] = {}
    for path in _patch_files(Path(workspace)):
        try:
            import pyvista as pv
            mesh = pv.read(path)
            if mesh.n_cells == 0:
                continue
            area = float(mesh.compute_cell_sizes(length=False, area=True, volume=False)
                         .cell_data["Area"].sum())
        except Exception:  # noqa: BLE001 - evidence; a patch it cannot read is not judged
            logger.debug("patch area of %s unreadable", path, exc_info=True)
            continue
        out[path.stem] = out.get(path.stem, 0.0) + area
    return out


def _quality_map(manifest: Mapping, key: str) -> dict[str, float]:
    quality = manifest.get("quality")
    areas = quality.get(key) if isinstance(quality, Mapping) else None
    return {str(k): float(v) for k, v in dict(areas or {}).items() if _num(v) is not None}


def delivered_areas(manifest: Mapping) -> dict[str, float]:
    """{patch: area m2} the engine recorded in its quality report ({} when it records none)."""
    return _quality_map(manifest, "patch_areas_m2")


def measured_openings(manifest: Mapping) -> dict[str, float]:
    """{port: area m2} of the openings the engine's staging measured on the geometry ({} when
    it measured none)."""
    return _quality_map(manifest, "port_openings_m2")


#: THE OPENING THE USER CONFIRMED (rulebook 75): a delivered port this far from the size the user gave for it, in
#: area, is another opening than the one they confirmed - even when the staging's own measure agrees with the mesh
#: (it bound the same other face). A typed "about 20 mm" on a 32 mm bore is 2.6 in area and stays the measure's
DECLARED_FAR_BAND = (1.0 / 3.0, 3.0)


def _far_from_declared(intake_patches, delivered: Mapping[str, float], already: set) -> list[dict]:
    """The ports built far from the size the user confirmed (DECLARED_FAR_BAND), marked bound_elsewhere: the
    staging bound them to another face than the opening confirmed (GL45: three 5.87 mm holes built as the 3.0 mm
    holes at the bottom of their counterbores, 7.0 mm2 each against 27.1). Ports already missed are not repeated."""
    out = []
    for p in intake_patches or []:
        if not (isinstance(p, Mapping) and str(p.get("type") or "") in ("inlet", "outlet") and p.get("name")):
            continue
        name = str(p["name"])
        want, got = declared_port_area_m2(p), _num(delivered.get(name))
        if name in already or want is None or got is None:
            continue
        ratio = got / want
        if not DECLARED_FAR_BAND[0] <= ratio <= DECLARED_FAR_BAND[1]:
            out.append({"name": name, "delivered_m2": got, "expected_m2": want, "ratio": round(ratio, 3),
                        "expected_from": "declared", "bound_elsewhere": True})
    return out


#: INS-54: a delivered port within this band of the mouth's own outline (measured where the user marked it) is
#: that opening
MOUTH_BAND = (0.75, 1.33)
MOUTH_RULE = "INS-54"


def _mouth_kept(ctx, misses: list[dict]) -> list[dict]:
    """The misses left after holding each delivered port to the mouth's own outline at its confirmed place
    (cad/alpha_wrap/inside.mouth_areas on the run's surface); the ports it clears are said in the result."""
    try:
        from meshpipeline.cad.alpha_wrap.inside import mouth_areas
        from meshpipeline.cad.alpha_wrap.mesh_ops import read_stl
        ws = Path(getattr(ctx, "workspace", "") or "")
        src = ws / "input.stl"
        names = {m["name"] for m in misses}
        patches = [p for p in (ctx.intake_patches or []) if isinstance(p, Mapping) and str(p.get("name")) in names]
        if not src.exists() or not patches:
            return misses
        mouths = mouth_areas(read_stl(src) * 1000.0, patches)
    except Exception:  # noqa: BLE001 - the misses stand as they were
        logger.debug("port gate: the mouths were not read", exc_info=True)
        return misses
    left, said = [], []
    for m in misses:
        mouth = mouths.get(m["name"])
        got = float(m["delivered_m2"]) * 1e6
        if mouth and MOUTH_BAND[0] <= got / mouth <= MOUTH_BAND[1]:
            d_conf = 2.0 * (float(m["expected_m2"]) * 1e6 / 3.141592653589793) ** 0.5
            d_mouth = 2.0 * (mouth / 3.141592653589793) ** 0.5
            said.append(f"The opening you confirmed as {m['name']} is about {d_conf:.0f} mm across, but the passage "
                        f"behind it is about {d_mouth:.0f} mm across: the {m['name']} face of the mesh is that "
                        f"{d_mouth:.0f} mm mouth.")
        else:
            left.append(m)
    if said:
        logger.info("port gate (%s): %s", MOUTH_RULE, " ".join(said))
        try:
            from meshpipeline.contracts.user_notes import record_remark
            record_remark(ws, " ".join(said), by="port_areas")
        except Exception:  # noqa: BLE001 - a remark never changes the verdict
            logger.debug("port gate: remark not kept", exc_info=True)
    return left


def gate_port_areas(ctx) -> tuple[bool, str]:
    """The shared gate: every declared inlet/outlet delivered at about the size of its opening -
    the one measured on the geometry, else the one declared. A manifest without patch areas (an
    engine that does not record them) is not judged."""
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines.gates import refuse
    manifest = ctx.manifest_or_load()
    delivered = delivered_areas(manifest)
    if not delivered:
        return True, ""
    expected = expected_port_areas(ctx.intake_patches, measured_openings(manifest))
    misses = port_area_misses(delivered, {k: a for k, (a, _) in expected.items()})
    for m in misses:
        m["expected_from"] = expected[m["name"]][1]
    misses += _far_from_declared(ctx.intake_patches, delivered, {m["name"] for m in misses})
    if misses:
        # INS-54: A PATCH ON THE MOUTH'S OWN OUTLINE is that opening, whatever size it was confirmed at: the stage
        # offers a flange's recess or a counterbore round a narrower bore at the recess's size (00212239: "44 mm",
        # the bore behind it 22 mm), and the mesh rightly takes the bore - said in the result, never a refusal
        misses = _mouth_kept(ctx, misses)
    if not misses:
        return True, ""
    said = "; ".join(
        f"'{m['name']}' is {m['ratio']:g} times the opening "
        f"{'measured on the geometry' if m['expected_from'] == 'measured' else 'you confirmed' if m.get('bound_elsewhere') else 'declared'} "
        f"({m['delivered_m2'] * 1e6:,.0f} mm2 against {m['expected_m2'] * 1e6:,.0f} mm2)"
        for m in misses)
    detail = (f"the mesh's {said} - the patch is not that opening: it took in faces round it, or "
              "the mesh fills a different region than the fluid")
    return False, refuse(
        f"[PORT_REGION] {detail}. Bind each port to its own opening face (in gmsh, leave the "
        "port groups out of gmsh_spec.json and the engine binds them), then run_mesh again.",
        FailureCause.PATCH_NOT_CAPTURED, detail=detail, misses=misses)


__all__ = ["DECLARED_FAR_BAND", "PORT_AREA_BAND", "PORT_OPENINGS_FILE", "SIZE_AGREES_BAND", "declared_port_area_m2",
           "delivered_areas", "expected_port_areas", "flow_area_m2", "gate_port_areas",
           "measured_openings", "trusted_declaration", "typed_port_areas",
           "measured_port_areas", "patch_areas_from_vtk", "port_area_misses",
           "record_port_openings", "recorded_port_openings", "size_notes"]
