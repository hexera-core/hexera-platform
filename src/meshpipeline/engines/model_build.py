# Responsibility: Build the ANALYSIS MODEL a model spec asks for from an assembly's CAD: each body meshed as its
# treatment says (a projected plate shell, a swept hex solid, tetrahedra, or left out), the bolt joints found and
# made (a spider each side, a zero-length CBUSH between), the constraints placed (SPC at each bolt of a bolt circle,
# or one RBE2 from all of them to a central node), the gravity load cases set - then every deck written.
# Boundaries: runs the shell quad mesher and gmsh in this process (one body at a time); writes into the work folder.
# One bad spot never fails the run: a body that cannot be swept is meshed with tetrahedra, a joint whose spider
# finds no nodes is left out - each said in the record.
# Collaborates with: engines/model_spec.py, engines/plate_prism.py, engines/plate_sweep.py,
# engines/plate_fallback.py, engines/bolt_joints.py, engines/model_deck.py, engines/model_check.py.
"""BUILD THE MODEL.

Treatment by default (the spec decides when it names one): a body read as a prism stack whose height is under
PLATE_SHARE of its width is a plate - a SHELL; any other body is a SOLID (tetrahedra). A fastener body is left out
(its joint replaces it). `solid_hex` sweeps (engines/plate_sweep.py) and falls back to tetrahedra where it cannot.

Why the plate shell is PROJECTED from the prism reading and not taken from the mid-surface route
(cad/midsurface + the shell mesher on it): on the look-alike's 12 mm milled top plate the mid-surface route took
533 s and its shell weighed 11% more than the plate (mid_volume_ratio 1.113: the full-height lands and the 3 mm
floors overlap at their steps); the projected shell carries each column's own material (thickness = occupied
height, ZOFFS to its middle), so its mass is the plate's exactly, from one quad mesh of the plate's arrangement.
A body that is not a prism stack is not projected: it is meshed solid, said.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from meshpipeline.engines import bolt_joints as bj
from meshpipeline.engines import model_deck as md
from meshpipeline.engines import model_spec as msp
from meshpipeline.engines import plate_cells as pc
from meshpipeline.engines import plate_prism as pp
from meshpipeline.engines import plate_sweep as ps

logger = logging.getLogger(__name__)

#: a prism stack no taller than this share of its width is a plate (a shell by default)
PLATE_SHARE = 0.15
#: default element size: the largest plate's width over SIZE_DIVISIONS, at least SIZE_FLOOR mm
SIZE_DIVISIONS = 60
SIZE_FLOOR = 2.0
#: a fastener body is no wider across its axis than this many times its shank diameter
FASTENER_ACROSS = 4.0


#: NOTE-spec22: a size set in one place of a brick part is used for the whole part, down to this many bricks' worth
RULE_LOCAL_WHOLE = "NOTE-spec22"
LOCAL_WHOLE_BRICKS = 3.0e6


@dataclass
class Body:
    name: str
    solid: object
    prism: pp.Prism | None = None
    treatment: str = "solid"
    size: float = 10.0
    order: int = 1
    ids: np.ndarray | None = None          # its nodes' global ids
    xyz: np.ndarray | None = None          # their coordinates
    kind: str = ""                          # shell | solid | none
    material: str = "aluminium"             # a key of model_deck.MATERIALS
    wall_layers: int | None = None          # NOTE-spec14: the elements through the thickness the user asked
    thickness: float | None = None          # a shell's wall the spec sets (mm), else the plate's own
    label: str = ""                         # the body's plain name
    holes: list = field(default_factory=list)
    record: dict = field(default_factory=dict)
    edge_bolts: list = field(default_factory=list)   # (bolt, point, hole radius, "edge" | "through") of its bolts
    washers: list = field(default_factory=list)      # plate_cells.EdgeWasher made for them


def _names(n: int, names: list[str] | None) -> list[str]:
    got = list(names or [])
    return [got[k] if k < len(got) and got[k] else f"Part_{k + 1}" for k in range(n)]


def _fastener(solid) -> tuple | None:
    """(point, axis, shank radius) when the body is a fastener: every cylinder face convex and coaxial, and the body
    no wider across that axis than FASTENER_ACROSS shank diameters."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder

    holes = pp.holes_of(solid)
    if holes:
        return None
    cyls = []
    for f in pp.faces_of(solid):
        s = BRepAdaptor_Surface(f)
        if s.GetType() == GeomAbs_Cylinder:
            c = s.Cylinder()
            cyls.append((pp._v(c.Axis().Location()), pp._v(c.Axis().Direction()), float(c.Radius()), True))
    got = bj.fastener_axis(cyls)
    if got is None:
        return None
    p, a, r = got
    lo, hi = pp.bbox(solid)
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    d = corners - p
    across = float(np.linalg.norm(d - np.outer(d @ a, a), axis=1).max())
    return got if across <= FASTENER_ACROSS * 2 * r * 1.5 else None


def scaled(shapes: list, factor: float) -> list:
    """Shapes scaled about the origin (a staged file in metres to the builder's millimetres)."""
    if abs(float(factor) - 1.0) < 1e-12:
        return list(shapes)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Pnt, gp_Trsf

    tr = gp_Trsf()
    tr.SetScale(gp_Pnt(0, 0, 0), float(factor))
    return [BRepBuilderAPI_Transform(s, tr, True).Shape() for s in shapes]


def read_bodies(step: Path | str | None, names: list[str] | None, spec: msp.ModelSpec, *,
                solids: list | None = None, whole_size_mm: float | None = None,
                local_mm: Mapping | None = None) -> tuple[list[Body], dict]:
    """The bodies, read from `step` (millimetres) or given as `solids` (millimetres, in the order the spec names
    them Part_1..Part_N)."""
    if solids is None:
        from meshpipeline.cad.scout import read_cad

        solids = pp.solids_of(read_cad(step))
    nm = _names(len(solids), names)
    bodies, fasteners = [], {}
    for k, (s, name) in enumerate(zip(solids, nm, strict=True)):
        b = Body(name=name, solid=s)
        bs = spec.bodies.get(name) or spec.bodies.get(f"Part_{k + 1}") or msp.BodySpec()
        b.order = int(bs.element_order or 1)
        b.wall_layers = spec.wall_elements
        b.label = bs.name or name
        if bs.material:
            if str(bs.material) in md.MATERIALS:
                b.material = str(bs.material)
            else:
                b.record["material_not_known"] = (f"{bs.material} is not in the deck's material table: aluminium "
                                                  "is written for it")
        b.record["material"] = b.material
        b.thickness = bs.thickness_mm
        fa = _fastener(s) if bs.treatment is None else None
        if fa is not None:
            fasteners[name] = fa
            b.treatment = "leave_out"
            b.record["why"] = "a fastener body: left out, its joint replaces it"
            bodies.append(b)
            continue
        b.prism = pp.read(s)
        if bs.treatment:
            b.treatment = bs.treatment
        else:
            w = max(np.ptp([c @ b.prism.e1 for c in b.prism.cell_points]) if b.prism.cells else 0.0, 1e-9)
            b.treatment = "shell" if b.prism.sweepable and b.prism.height <= PLATE_SHARE * w else "solid"
        b.record.update(treatment=b.treatment, treatment_from="spec" if bs.treatment else "rule",
                        volume_mm3=round(b.prism.volume_mm3, 3), sweep_axis=[round(float(v), 6) for v in
                                                                               b.prism.axis],
                        levels_mm=[round(z, 4) for z in b.prism.levels], prism_notes=b.prism.notes,
                        not_prismatic=b.prism.not_prismatic)
        if bs.size_mm:
            b.size = float(bs.size_mm)
        b.record["spec_size_mm"] = bs.size_mm
        bodies.append(b)
    # default size: the widest plate over SIZE_DIVISIONS
    widths = []
    for b in bodies:
        if b.prism is not None and b.prism.cells:
            pts = np.array(b.prism.cell_points)
            widths.append(float(max(np.ptp(pts @ b.prism.e1), np.ptp(pts @ b.prism.e2))))
    default = max(round(max(widths, default=100.0) / SIZE_DIVISIONS, 1), SIZE_FLOOR)
    for b in bodies:
        if not b.record.get("spec_size_mm"):
            # NOTE-spec21: the size the user's notes set for the whole part stands before our default (dev, 11 Dec:
            # "use 2 mm on the whole part" was acknowledged and the model was built at the default)
            b.size = float(whole_size_mm) if whole_size_mm and float(whole_size_mm) > 0 else default
        b.record["size_from"] = ("your model" if b.record.get("spec_size_mm") else
                                 "your notes" if whole_size_mm and float(whole_size_mm) > 0 else "our default")
        # NOTE-spec22: a finer size set in one place of a brick part (a picked face, a place named in the notes) -
        # bricks are built at one size per part, so the next best is the WHOLE part at that size (said by the
        # route), never the size dropped; no finer than LOCAL_WHOLE_BRICKS bricks' worth (said too)
        loc = (local_mm or {}).get(b.name)
        if b.treatment == "solid_hex" and loc and 0 < float(loc) < b.size - 1e-9:
            floor = (pp.volume(b.solid) / LOCAL_WHOLE_BRICKS) ** (1.0 / 3.0)
            new = min(b.size, max(float(loc), floor))
            b.record["local_as_whole"] = {"rule": RULE_LOCAL_WHOLE, "asked_mm": float(loc), "was_mm": float(b.size),
                                          "built_mm": round(float(new), 4), "capped": bool(new > float(loc) + 1e-9)}
            b.size = float(new)
        b.record["size_mm"] = b.size
    return bodies, fasteners


# ---------------------------------------------------------------------------------------------------- meshing

def _mesh_body(m: md.Model, b: Body, work: Path, *, whole_tets: bool = True) -> None:
    from meshpipeline.engines import plate_fallback as pf

    t0 = time.time()
    pr = b.prism
    if b.treatment == "shell":
        why = _not_flat_plate(b)
        if why:
            # NOTE-spec4: not a plate of flat steps - the shell run's own mid-surface; solid only when that fails
            try:
                _mid_shell(m, b, work)
                b.record["mid_surface"] = why
            except Exception as exc:  # noqa: BLE001 - the last fallback: the body meshed solid, said
                b.record["shell_not_projected"] = f"{why}; {type(exc).__name__}: {str(exc)[:120]}"
                b.treatment = "solid"
        else:
            mid = (pr.levels[0] + pr.levels[-1]) / 2
            _seed(b, pr, bolts=b.edge_bolts)
            flat = ps.mesh_flat(pr, work / b.name, size_mm=b.size, level=mid, part=b.name, washers=b.washers)
            sh = ps.plate_shell(pr, flat)
            ids = m.add_nodes(sh.xyz)
            m.shell_nodes.update(int(i) for i in ids)
            nq = len(sh.quads)
            for kind, conn, sl in (("CQUAD4", sh.quads, slice(0, nq)), ("CTRIA3", sh.trias, slice(nq, None))):
                if not len(conn):
                    continue
                t = sh.thickness[sl]
                z = sh.zoffs[sl]
                for tv in sorted(set(np.round(t, 6))):
                    sel = np.flatnonzero(np.round(t, 6) == tv)
                    if tv <= 0:
                        b.record.setdefault("notes", []).append(f"{len(sel)} {kind} in no cell: left out")
                        continue
                    zs = z[sel]
                    if b.thickness:
                        # the wall the spec sets: one thickness, on the plate's middle
                        tv, zs = float(b.thickness), np.zeros(len(sel))
                    pid = next((p for p, v in m.props.items() if v.get("body") == b.name and v["kind"] == "PSHELL"
                                and abs(v["t"] - tv) < 1e-9), None) or m.new_pid(
                        {"kind": "PSHELL", "t": float(tv), "body": b.name, "mat": b.material,
                         "label": f"{b.label} shell t={tv:g} mm"})
                    m.blocks.append(md.Block(kind, ids[conn[sel]], pid, b.name, zoffs=zs))
            b.ids, b.xyz, b.kind = ids, sh.xyz, "shell"
            if b.thickness:
                b.record["thickness_set_mm"] = float(b.thickness)
            b.record.update(mesh="projected plate shell", quads=int(nq), trias=int(len(sh.trias)),
                            thickness_mm=sorted({float(v) for v in np.round(sh.thickness, 4)}),
                            zoffs_mm=sorted({float(v) for v in np.round(sh.zoffs, 4)}), flat_notes=flat.notes[:5])
    if b.treatment == "solid_hex":
        sect: ps.Flat | None = None
        sw: ps.Swept | None = None
        blocks = None
        # PLAN-hex14: a body with tapered holes (countersinks) is first built on the same body with each cone squared
        # into a step, its step nodes then moved onto the cone - kept only when that mesh is the body; else as before
        tries: list[tuple] = []
        if not b.edge_bolts and not b.washers:
            from meshpipeline.engines import plate_blocks as pbk
            from meshpipeline.engines import plate_taper as pt

            sq = pt.squared(b.solid, b.size)
            if sq is not None:
                # (at the size set, else a step finer - PLAN-hex11's steps and floor - when the squared holes' rings
                # do not fit there: a hole near an edge or a corner)
                pr_q, floor = pp.read(sq[0]), (pp.volume(b.solid) / LOCAL_WHOLE_BRICKS) ** (1.0 / 3.0)
                if any(isinstance(x, pt.Ramp) and (x.lift or x.inset) for x in sq[1]):
                    # PLAN-hex19: with a chamfer's step cut on a level beside it - at the size set only; when that
                    # mesh is not kept, the body squared as it reads is next
                    tries.append((sq[0], pr_q, sq[1], b.size, True))
                    sq = pt.squared(b.solid, b.size, levels=False)
                    pr_q = pp.read(sq[0]) if sq is not None else None
            if sq is not None:
                tries += [(sq[0], pr_q, sq[1], b.size * share, True) for share in (1.0, *pbk.FITTED_STEPS)
                          if share == 1.0 or b.size * share >= floor - 1e-9]
                if pr is None or not pr.sweepable:                      # (no size lays rows: free quads, if they hold
                    tries.append((sq[0], pr_q, sq[1], b.size, False))   # - not for a body that is bricks as it stands)
        asked = float(b.size)
        tries.append((b.solid, pr, [], asked, False))
        for solid_h, pr_h, tapers, size_h, rows_only in tries:
            sect, sw, blocks = None, None, None
            b.size = float(size_h)
            work_h = work / b.name / "squared" if tapers else work / b.name       # (the squared body's own files)
            if pr_h is not None and pr_h.sweepable:
                # PLAN-hex2: a sweep that is not the body (empty, or its volume off) is never delivered - the bricks-and-
                # tetrahedra mesh below is, and the record says why
                try:
                    _seed(b, pr_h, bolts=b.edge_bolts)
                    sect = ps.mesh_flat(pr_h, work_h, size_mm=b.size, part=b.name, washers=b.washers)
                    # NOTE-spec14: at least the elements through the thickness the user asked (ours, MIN_LAYERS,
                    # otherwise)
                    sw = ps.sweep(pr_h, sect, b.size, max(ps.MIN_LAYERS, int(b.wall_layers or 0)))
                    why = ps.not_the_body(pr_h, sw)
                except Exception as exc:  # noqa: BLE001 - never a failed body: the next mesh is made
                    why = f"the sweep could not be made ({type(exc).__name__}: {str(exc)[:160]})"
                if why:
                    sw = None
                    b.record["sweep_not_kept"] = {"rule": ps.RULE_KEPT, "why": why}
            blocks = None
            if sw is None and not b.edge_bolts and not b.washers:
                # PLAN-hex8: no one sweep makes the body - swept blocks that share a face node for node (an L-bracket
                # drilled in both legs, a U-channel, a boss on a side); None when it is not cut that way
                from meshpipeline.engines import plate_blocks as pb

                # PLAN-hex11: at the size set, else at the first finer size its rows and rings fit at (said by the route;
                # never finer than LOCAL_WHOLE_BRICKS bricks' worth)
                blocks = pb.mesh_fitted(solid_h, work_h / "blocks", size_mm=b.size,
                                        min_layers=max(ps.MIN_LAYERS, int(b.wall_layers or 0)),
                                        floor_mm=(pp.volume(b.solid) / LOCAL_WHOLE_BRICKS) ** (1.0 / 3.0))
            if rows_only and sw is not None and not (sect is not None and ps.laid_in_rows(sect)):
                sw = None                                # (rows and rings at a finer size before free quads here)
            if tapers and (sw is not None or blocks is not None):
                why_t = _onto_tapers(b, sw if sw is not None else blocks[0], tapers)
                if why_t:
                    sw, blocks = None, None
            if tapers and sw is None and blocks is None:
                b.record.pop("sweep_not_kept", None)
                b.record.setdefault("tapered_holes", {"rule": "PLAN-hex14", "kept": False,
                                                      "why": "the body with its tapered holes squared is not all hexahedra"})
                continue
            if tapers and size_h < asked - 1e-9:
                b.record["size_fitted"] = {"rule": pbk.RULE_FITTED, "asked_mm": asked, "built_mm": round(size_h, 4),
                                           "why": pbk.FITTED_WORDS.format(asked=asked)}
                b.record["size_mm"] = b.size
            break
        if not b.edge_bolts and not b.washers:
            # PLAN-hex23: a chamfer on an end face's edge by TAPERED LAYERS - made when the mesh above has elements
            # past a quality limit (or is not all hexahedra), kept only when it has fewer
            got_l = _layered(b, work, pr, asked, sw is not None or blocks is not None)
            if got_l is not None:
                sect, sw, blocks = got_l[0], got_l[1], None
        if blocks is not None and b.record.get("tapered_holes", {}).get("kept"):
            blocks[1]["mesh_volume_mm3"] = round(ps.volume(blocks[0]), 3)
            blocks[1]["cad_volume_mm3"] = round(pp.volume(b.solid), 3)
        if blocks is not None:
            got, brec, built_at = blocks
            if brec.get("size_fitted"):
                b.record["size_fitted"] = dict(brec["size_fitted"])
                b.size = float(built_at)
                b.record["size_mm"] = b.size
            ids = m.add_nodes(got.xyz)
            pid = m.new_pid({"kind": "PSOLID", "body": b.name, "mat": b.material, "label": f"{b.label} solid"})
            if len(got.hexa):
                m.blocks.append(md.Block("CHEXA", ids[got.hexa], pid, b.name))
            if len(got.penta):
                m.blocks.append(md.Block("CPENTA", ids[got.penta], pid, b.name))
            b.ids, b.xyz, b.kind = ids, got.xyz, "solid"
            b.record.pop("sweep_not_kept", None)
            b.record.update(mesh="swept hexahedra", hexa=int(len(got.hexa)), penta=int(len(got.penta)),
                            mesh_volume_mm3=brec["mesh_volume_mm3"], cad_volume_mm3=brec["cad_volume_mm3"],
                            hex_share=round(got.hex_share, 4), layers=got.layers, sweep_notes=got.notes,
                            flat_notes=[], swept_blocks=brec)
        elif sw is not None and sect is not None and pr is not None:
            ids = m.add_nodes(sw.xyz)
            pid = m.new_pid({"kind": "PSOLID", "body": b.name, "mat": b.material, "label": f"{b.label} solid"})
            if len(sw.hexa):
                m.blocks.append(md.Block("CHEXA", ids[sw.hexa], pid, b.name))
            if len(sw.penta):
                m.blocks.append(md.Block("CPENTA", ids[sw.penta], pid, b.name))
            b.ids, b.xyz, b.kind = ids, sw.xyz, "solid"
            b.record.update(mesh="swept hexahedra", hexa=int(len(sw.hexa)), penta=int(len(sw.penta)),
                            mesh_volume_mm3=round(ps.volume(sw), 3), cad_volume_mm3=round(pr.volume_mm3, 3),
                            hex_share=round(sw.hex_share, 4), layers=sw.layers, sweep_notes=sw.notes,
                            flat_notes=sect.notes[:5])
        else:
            got = None
            if not b.edge_bolts and not b.washers:
                # PLAN-hex16: our rows everywhere but in a small box round each face no sweep takes; None when that
                # mesh is not the body (the older bricks-and-tetrahedra mesh is made, as before)
                from meshpipeline.engines import plate_carve as pc

                got = pc.mesh_carved(b.solid, work / b.name / "carved", size_mm=b.size,
                                     min_layers=max(ps.MIN_LAYERS, int(b.wall_layers or 0)))
            if got is None:
                got = pf.mesh_mixed(b.solid, pr, work / b.name / "mixed", size_mm=b.size, whole_tets=whole_tets)
            _add_solid(m, b, got)
            b.record.update(mesh="swept hexahedra with a local tetrahedra fallback", **got.record)
    if b.treatment == "solid":
        got = pf.mesh_tets(b.solid, work / b.name, size_mm=b.size, order=1)
        _add_solid(m, b, got)
        b.record.update(mesh="tetrahedra", **got.record)
    b.record["mesh_s"] = round(time.time() - t0, 1)


#: PLAN-hex14: the moved mesh is kept when no brick of it is worse than this (scaled Jacobian) ...
TAPER_MIN_SJ = 0.2
#: PLAN-hex15: the rows behind a step follow it only when fewer bricks end past a quality limit (solid_shape.LIMITS)
#: and no brick ends under this scaled Jacobian (or the worst there was)
TAPER_SPREAD_SJ = 0.5
#: the shares of the full move the rows behind a step are tried at (the one with the fewest bricks past a limit wins)
TAPER_FOLLOW = (1.0, 0.5)
#: PLAN-hex28: the shares of a chamfer's reach its rows are tried following over (fewest elements past a limit wins)
TAPER_REACH_SHARES = (1.0, 0.6, 0.35)


def _layered(b: Body, work: Path, pr, asked: float, hexahedra: bool) -> tuple | None:
    """PLAN-hex23: (the section, the sweep) of the body with its end-face chamfers made by tapered layers, at the size
    asked; None - and the body's record and size as they were - when the body has no such chamfer, the mesh already
    made has nothing past a quality limit, or this one is not the body or has no fewer elements past a limit."""
    from meshpipeline.engines import plate_taper as pt

    now = b.record.get("tapered_holes") or {}
    if hexahedra and now.get("kept") and not int(now.get("past_a_limit") or 0):
        return None
    if hexahedra and not now.get("kept"):
        return None                                   # (hexahedra with no slanted face squared: nothing to do here)
    if pr is None:
        return None
    past_now = int(now.get("past_a_limit") or 0) if hexahedra else None
    rec0, size0, washers0 = dict(b.record), b.size, list(b.washers)
    got = None
    try:
        filled = pt.tapering(b.solid, pr.axis, float(asked))
        if filled is not None:
            pr_f = pp.read(filled[0], axis=pr.axis)
            if pr_f.sweepable:
                b.size = float(asked)
                _seed(b, pr_f, bolts=b.edge_bolts)
                least = max(ps.MIN_LAYERS, int(b.wall_layers or 0))
                sect = ps.mesh_flat(pr_f, work / b.name / "layered", size_mm=b.size, part=b.name, washers=b.washers)
                if ps.laid_in_rows(sect):
                    base = float(pr_f.origin @ pr_f.axis)
                    at = ps.layers_through(pr_f, b.size, sect, least,
                                           [v - base for v in pt.layer_lines(filled[1], pr_f.axis)],
                                           near=pt.LAYER_MERGE * b.size)
                    sw = ps.sweep(pr_f, sect, b.size, least, layers_at=at)
                    if not ps.not_the_body(pr_f, sw) and not _onto_tapers(b, sw, filled[1], axis=pr_f.axis):
                        past = int(b.record["tapered_holes"]["past_a_limit"])
                        if past_now is None or past < past_now:
                            got = (sect, sw)
                            b.record["tapered_holes"]["instead_of_past"] = past_now
    except Exception as exc:  # noqa: BLE001 - the mesh already made stands
        logger.debug("chamfers were not made by tapered layers (%s: %s)", type(exc).__name__, exc)
        got = None
    if got is None:
        tried = b.record.get("tapered_holes") or {}
        b.record.clear()
        b.record.update(rec0)
        b.size, b.washers = size0, washers0
        if tried.get("layers") and tried is not now and "tapered_holes" in b.record:
            # (made and not kept: how many of its elements were past a limit, or why it was not the body)
            b.record["tapered_holes"]["layers_tried"] = {"rule": pt.RULE_LAYERS, "kept": False,
                                                         "past_a_limit": tried.get("past_a_limit"),
                                                         "why": tried.get("why") or ""}
        return None
    for key in ("sweep_not_kept", "size_fitted", "swept_blocks"):
        b.record.pop(key, None)
    b.record["size_mm"] = b.size
    return got


def _onto_tapers(b: Body, made: ps.Swept, tapers: list, *, axis=None) -> str:
    """PLAN-hex14: `made` (bricks of the body with its tapered holes squared) with the steps' nodes moved onto the
    cones, in place. "" when the moved mesh is the body; else why it is not (and `made` is left as it was)."""
    from meshpipeline.engines import plate_taper as pt
    from meshpipeline.engines import solid_shape as ss

    lo, hi = pp.bbox(b.solid)
    tol = 1e-5 * float(np.linalg.norm(hi - lo)) + 1e-6

    def shape_of(x: np.ndarray, hexa=None, penta=None) -> tuple[float, int]:
        """(worst scaled Jacobian, how many bricks are past any of the quality limits) on these nodes."""
        sj, past = 1.0, 0
        for conn, kind in ((hexa0 if hexa is None else hexa, "CHEXA"), (penta0 if penta is None else penta, "CPENTA")):
            if len(conn):
                got = ss.element_measures(x, np.asarray(conn, int), kind)
                sj = min(sj, float(got["scaled_jacobian"].min()))
                bad = np.zeros(len(conn), bool)
                for key, _label, kinds, op, limit, _src in ss.LIMITS:
                    if kind in kinds:
                        bad |= ss._past(got[ss._FIGURE.get(key, key)], op, limit, ss.CHOOSE_PART)
                past += int(bad.sum())
        return sj, past

    # PLAN-hex23: the chamfers made by tapered layers first (each layer's outline moved in onto its chamfer); the
    # steps of the others are then moved as before
    layered = [t for t in tapers if isinstance(t, pt.Ramp) and t.taper]
    start, layers, on_chamfer = made.xyz, {}, None
    if layered:
        try:
            # (PLAN-hex28: the rows follow over the chamfer's whole reach or less - fewest elements past a limit)
            best = None
            for share in TAPER_REACH_SHARES:
                got = pt.taper_layers(made.xyz, made.hexa, made.penta, layered, axis, tol,
                                      lift=pt.LAYER_MERGE * float(b.size), share=share)
                n_past = shape_of(got[0], np.asarray(made.hexa, int), np.asarray(made.penta, int))[1]
                if best is None or n_past < best[0]:
                    best = (n_past, got, share)
                if not n_past:
                    break
            start, layers, on_chamfer = best[1]
            layers = {**layers, "reach_share": best[2]}
        except Exception as exc:  # noqa: BLE001 - not this way: the caller keeps the mesh it had
            b.record["tapered_holes"] = {"rule": pt.RULE_LAYERS, "kept": False, "layers": {"edges": len(layered)},
                                         "why": f"its layers could not be tapered ({str(exc)[:120]})"}
            return b.record["tapered_holes"]["why"]
        tapers = [t for t in tapers if not (isinstance(t, pt.Ramp) and t.taper)]
    # PLAN-hex18: where two chamfers' steps share a corner, that corner is mitred first (an element edge on the line
    # between the two chamfers; else one face there is folded 60 degrees)
    base, hexa0, penta0, mitres = start, np.asarray(made.hexa, int), np.asarray(made.penta, int), {}
    try:
        base, hexa0, penta0, mitres = pt.mitred(start, made.hexa, made.penta, tapers, tol)
    except Exception as exc:  # noqa: BLE001 - the corner as it was
        logger.debug("a corner where two chamfers meet was not mitred (%s)", exc)
    # (PLAN-hex23: the elements on the tapered layers' chamfers stay as they lie when another step's rows are moved)
    stay = None
    if layered and len(base) == len(made.xyz):
        stay = np.zeros(len(base), bool)
        for conn in (hexa0, penta0):
            if len(conn):
                stay[np.unique(conn[on_chamfer[conn].any(axis=1)])] = True
    xyz, recs = pt.move_onto(base, tapers, tol)
    worst, past = shape_of(xyz)
    spread, smooth, on_columns = 0.0, False, 0
    tried: list = [past]
    # (PLAN-hex20: last, one smooth move of every node near the steps - kept on the same terms)
    for part in (*TAPER_FOLLOW, "smooth") if tapers else ():
        try:
            # the rows behind each step follow it (plate_taper._spread) - kept when fewer bricks end past a limit
            wide, w_recs = pt.move_onto(base, tapers, tol, hexa=hexa0, penta=penta0, follow=part, stay=stay)
            w_sj, w_past = shape_of(wide)
            tried.append(w_past)
            if w_sj >= min(worst, TAPER_SPREAD_SJ) - 1e-9 and (w_past < past or (w_past == past and w_sj > worst + 0.01)):
                xyz, worst, past = wide, w_sj, w_past
                spread, smooth = (1.0, True) if part == "smooth" else (part, False)
                # (PLAN-hex30: small chamfers whose nodes went onto them along the elements' own columns)
                on_columns = sum(bool(r.get("columns")) for r in w_recs)
        except Exception as exc:  # noqa: BLE001 - the step's own nodes alone, as before
            logger.debug("the rows behind a step were not moved (%s)", exc)
    why = ""
    if any(not r["floor_nodes"] or not r["wall_nodes"] for r in recs):
        why = "a squared hole's step has no nodes of its own"
    if not why and worst < TAPER_MIN_SJ:
        why = f"a hexahedron at a tapered hole would be too skewed (scaled Jacobian {worst:.2f})"
    cad = pp.volume(b.solid)
    vol = ps.volume(ps.Swept(xyz=xyz, hexa=hexa0, penta=penta0, layers=made.layers))
    if not why and abs(vol - cad) > ps.SWEEP_VOLUME_TOL * cad:
        why = f"its volume is {(vol - cad) / cad:+.2%} off the body's"
    # PLAN-hex18: a face folded on a crease of the body (two chamfers meeting at a corner) gets an edge on the crease -
    # its column cut into wedges - kept when fewer elements end past a limit and the mesh is still the body
    creases: dict = {}
    if not why:
        try:
            hexa_c, penta_c, creases = pt.split_creased(xyz, hexa0, penta0, _gap_to(b.solid),
                                                        ends=pt.crease_ends(base, tapers, tol))
            if creases["columns"]:
                c_sj, c_past = shape_of(xyz, hexa_c, penta_c)
                c_vol = ps.volume(ps.Swept(xyz=xyz, hexa=hexa_c, penta=penta_c, layers=made.layers))
                creases["kept"] = bool(c_past < past and c_sj >= TAPER_MIN_SJ
                                       and abs(c_vol - cad) <= ps.SWEEP_VOLUME_TOL * cad)
                if creases["kept"]:
                    hexa0, penta0, worst, past = hexa_c, penta_c, c_sj, c_past
        except Exception as exc:  # noqa: BLE001 - the mesh as it was: folded faces stay, and the panel shows them
            logger.debug("folded faces were not cut on their crease (%s)", exc)
            creases = {}
    fillets = sum(isinstance(t, pt.Ramp) and t.arc for t in tapers)
    small = sum(isinstance(t, pt.Ramp) and t.fill for t in tapers)
    levelled = sum(isinstance(t, pt.Ramp) and bool(t.lift or t.inset) for t in tapers)
    edges = sum(isinstance(t, pt.Ramp) for t in tapers) - fillets + len(layered)
    holes = len(tapers) - edges - fillets
    b.record["tapered_holes"] = {"rule": pt.RULE_TAPER, "kept": not why, "holes": holes, "edges": edges,
                                 "fillets": fillets, "small_edges": small, "on_columns": on_columns,
                                 "on_a_level": levelled, "mitres": mitres,
                                 "creases": creases, "layers": {"rule": pt.RULE_LAYERS, **layers} if layered else {},
                                 "past_a_limit": past, "why": why,
                                 "worst_scaled_jacobian": round(worst, 3), "rows_follow": spread,
                                 "rows_move": "smooth" if smooth else "nearest step",
                                 # (elements past a quality limit: step nodes alone, per share tried, the smooth move)
                                 "rows_follow_past": tried,
                                 "moved_mm": max([r["moved_mm"] for r in recs] + [layers.get("moved_mm", 0.0)])}
    if not why:
        made.xyz, made.hexa, made.penta = xyz, hexa0, penta0
        said = " and ".join(x for x in (f"{holes} tapered hole(s) (countersinks)" if holes else "",
                                        f"{edges - len(layered)} chamfered edge(s)" if edges > len(layered) else "",
                                        f"{fillets} filleted corner(s)" if fillets else "") if x)
        if len(tapers):
            made.notes.append(f"{said} are hexahedra: each is built as a step and its nodes moved onto the slanted "
                              f"or round face ({pt.RULE_TAPER}, {pt.RULE_RAMP}, {pt.RULE_FILLET}).")
        if layered:
            made.notes.append(f"{len(layered)} chamfered edge(s) of an end face are hexahedra in tapered layers: each "
                              f"layer's outline lies on the chamfer and its rows run straight to the corners "
                              f"({pt.RULE_LAYERS}).")
        if small:
            made.notes.append(f"{small} chamfer(s) are smaller than an element at this size: each is one line of nodes "
                              f"on the chamfer, not a row of thin elements ({pt.RULE_CREASE}). A finer size gives them "
                              "rows of their own.")
        if on_columns:
            made.notes.append(f"A row of elements meets the edge of {on_columns} of them at a slant, so their nodes "
                              f"are on the chamfer's lower edge, each on its own column: no row is bent and no face "
                              f"between two elements is twisted ({pt.RULE_COLUMN}).")
        if levelled:
            made.notes.append(f"{levelled} chamfer(s) end within half an element of a level another feature already "
                              f"has: the layer line there bends onto the chamfer's edge, so no thin layer of elements "
                              f"lies between the two ({pt.RULE_LEVEL}).")
        if mitres.get("corners"):
            made.notes.append(f"{mitres['corners']} corner(s) where two chamfers meet are mitred: an element edge lies "
                              f"on the line between the two chamfers ({pt.RULE_CREASE}).")
        if creases.get("kept"):
            made.notes.append(f"{creases['columns']} corner column(s) where two slanted faces meet are wedges "
                              f"({creases['wedges']}), so an element edge lies on the line between the two faces "
                              f"and no face is folded across it ({pt.RULE_CREASE}).")
    return why


def _gap_to(solid):
    """point -> its distance (mm) to the body's surface."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer

    shells, ex = [], TopExp_Explorer(solid, TopAbs_SHELL)
    while ex.More():
        shells.append(ex.Current())
        ex.Next()

    def gap(p) -> float:
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(c) for c in p])).Vertex()
        return min(float(BRepExtrema_DistShapeShape(v, s).Value()) for s in shells)

    return gap


def _not_flat_plate(b: Body) -> str:
    """Why a body asked as a shell is not a plate of flat steps (projected onto its mid-plane); "" when it is."""
    pr = b.prism
    if pr is None or not pr.sweepable:
        return "it is not a prism stack (" + "; ".join((pr.not_prismatic if pr else [])[:2]) + ")"
    lo, hi = pp.bbox(b.solid)
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    width = min(float(np.ptp(corners @ pr.e1)), float(np.ptp(corners @ pr.e2)))
    if pr.height > PLATE_SHARE * width:
        return f"it is {pr.height:.3g} mm tall across its {width:.3g} mm width - not a flat plate"
    return ""


def _mid_shell(m: md.Model, b: Body, work: Path) -> None:
    """A shell body that is not a plate of flat steps: its mid-surface (cad/midsurface) meshed by the shell run's own
    mesher (engines/gmsh/shell_adapter), each element as thick as its wall and offset as the mesher says."""
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines import body_treatment as BT
    from meshpipeline.engines.gmsh import shell_adapter as sa

    d = Path(work) / b.name / "mid"
    d.mkdir(parents=True, exist_ok=True)
    record = ms.extract_file(BT._write([b.solid], d / "body.brep"), d, mm_per_unit=1.0)
    if not record.get("surface_faces"):
        raise ValueError("no mid-surface was found")
    with sa.repeatable():           # (SHMESH-new2: one input, one mesh)
        mesh, _applied = sa.mesh_run(d, mm_per_unit=1.0, requirements={"sizes": {"global_mm": float(b.size)}})
    if not mesh.n_elements:
        raise ValueError("its mid-surface mesh is empty")
    ids = m.add_nodes(mesh.xyz)
    m.shell_nodes.update(int(i) for i in ids)
    nq = len(mesh.quads)
    wall = np.asarray(mesh.wall, float)
    zo = np.zeros(mesh.n_elements) if mesh.zoffs is None else np.asarray(mesh.zoffs, float)
    for kind, conn, sl in (("CQUAD4", mesh.quads, slice(0, nq)), ("CTRIA3", mesh.trias, slice(nq, None))):
        if not len(conn):
            continue
        t = wall[sl] if not b.thickness else np.full(len(conn), float(b.thickness))
        for tv in sorted(set(np.round(t, 6))):
            sel = np.flatnonzero(np.round(t, 6) == tv)
            if tv <= 0:
                continue
            pid = next((p for p, v in m.props.items() if v.get("body") == b.name and v["kind"] == "PSHELL"
                        and abs(v["t"] - tv) < 1e-9), None) or m.new_pid(
                {"kind": "PSHELL", "t": float(tv), "body": b.name, "mat": b.material,
                 "label": f"{b.label} shell t={tv:g} mm"})
            m.blocks.append(md.Block(kind, ids[np.asarray(conn)[sel]], pid, b.name,
                                     zoffs=zo[sl][sel] if not b.thickness else np.zeros(len(sel))))
    b.ids, b.xyz, b.kind = ids, np.asarray(mesh.xyz, float), "shell"
    b.record.update(mesh="mid-surface shell", quads=int(nq), trias=int(len(mesh.trias)),
                    thickness_mm=sorted({float(v) for v in np.round(wall, 4)})[:12])


def _seed(b: Body, pr: pp.Prism, *, bolts) -> None:
    """The plate's cells seeded for rows before they are meshed (engines/plate_cells): pockets as O-grids, a
    half-washer at each bolt in a shell's edge."""
    got = pc.seed(pr, size_mm=b.size, bolts=list(bolts))
    b.washers = list(got["washers"])
    b.record["seeded"] = {"pockets": got["pockets"], "edge_washers": sum(w.edge for w in b.washers),
                          "hole_washers": sum(not w.edge for w in b.washers), "cells": got["cells"],
                          "cells_before": got["cells_before"], "notes": got["notes"]}
    # where the rings are (centre, inner and outer radius, the plate's normal): for checks, not for the report
    n = pr.axis / np.linalg.norm(pr.axis)
    b.record["washer_rings"] = [[*map(float, w.centre), float(w.r_in), float(w.r_out), *map(float, n)]
                                for w in b.washers]


def _add_solid(m: md.Model, b: Body, got) -> None:
    ids = m.add_nodes(got.xyz)
    pid = m.new_pid({"kind": "PSOLID", "body": b.name, "mat": b.material, "label": f"{b.label} solid"})
    for kind, conn in got.blocks.items():
        if len(conn):
            m.blocks.append(md.Block(kind, ids[conn], pid, b.name))
    b.ids, b.xyz, b.kind = ids, got.xyz, "solid"


# ------------------------------------------------------------------------------------------------------ spiders

def _spider_nodes(b: Body, h: bj.BodyHole, point: np.ndarray, inward: np.ndarray, *, rim: bool) -> tuple:
    """Body b's nodes a spider at hole h takes: the hole's rim at `point` (solid), its wall (a shell plate's hole),
    or, for a hole across the plate (a tapped hole in a shell's edge, or filled in a sweep), the nodes round its
    engaged length. Returns (local indices, how)."""
    x = b.xyz
    tol = max(0.02 * h.radius, 1e-3 * b.size, 1e-4)
    along = b.prism is not None and abs(float(h.axis @ b.prism.axis)) > 1 - 1e-6
    if b.kind == "shell" and any(w.edge for w in b.washers) and not along:
        # a bolt in the shell's edge: its half-washer's inner ring (engines/plate_cells), nothing further
        n = b.prism.axis / np.linalg.norm(b.prism.axis)
        def flat(v: np.ndarray) -> np.ndarray:
            return v - np.outer(v @ n, n) if v.ndim == 2 else v - (v @ n) * n
        w = min((w for w in b.washers if w.edge), key=lambda w: float(np.linalg.norm(flat(w.centre - point))))
        if float(np.linalg.norm(flat(w.centre - point))) < 0.5 * w.r_in:
            d = np.linalg.norm(flat(x - point), axis=1)
            got = np.flatnonzero(np.abs(d - w.r_in) < max(0.03 * w.r_in, 1e-3))
            # (the shell's nodes lie on its middle level: the rim's, in the plane)
            if len(got) >= 3 and bj.spread(x[got]):
                return got, "the half-washer's inner ring at the shell's edge"
    if along:
        if b.kind == "shell":
            got = bj.rim_nodes(x, h, None, tol=tol)
            how = "hole wall nodes on the shell"
        else:
            t = float((point - h.centre) @ h.axis) if rim else None
            got = bj.rim_nodes(x, h, t, tol=tol)
            how = "hole rim nodes on the contact face" if rim else "hole wall nodes"
        if len(got) >= 3 and bj.spread(x[got]):
            return got, how
    reach = max(3.0 * h.radius, 1.1 * b.size)
    p1 = point + inward * (h.hi - h.lo)
    for _ in range(4):
        got = bj.near_segment(x, point, p1, reach)
        if len(got) >= 3 and bj.spread(x[got]):
            return got, f"nodes within {reach:.3g} mm of the bolt's engaged length"
        reach *= 1.5
    return np.zeros(0, int), "no nodes found"


def _spider(m: md.Model, b: Body, nodes: np.ndarray, centre: int, kind: str, name: str) -> None:
    gids = b.ids[nodes]
    if kind == "RBE3":
        m.rigids.append(md.Rigid("RBE3", centre, gids, "123456", name, shell=b.kind == "shell"))
    else:
        m.rigids.append(md.Rigid("RBE2", centre, gids, "123456" if b.kind == "shell" else "123", name,
                                 shell=b.kind == "shell"))


def make_bolts(m: md.Model, bodies: dict[str, Body], joints: list[bj.Joint], spec: msp.ModelSpec) -> dict:
    conn_of: dict[frozenset, msp.Connection] = {}
    for c in spec.connections:
        if c.kind == "bolt" and len(c.between) == 2:
            conn_of[frozenset(c.between)] = c
    default = next((c for c in spec.connections if c.kind == "bolt" and not c.between), msp.Connection())
    pids: dict[str, int] = {}
    made, skipped = [], []
    for k, j in enumerate(joints, 1):
        ba, bb = bodies.get(j.a.body), bodies.get(j.b.body)
        if ba is None or bb is None or ba.ids is None or bb.ids is None:
            skipped.append({"bolt": k, "why": "a body of the joint is left out", "bodies": [j.a.body, j.b.body]})
            continue
        c = conn_of.get(frozenset((j.a.body, j.b.body)), default)
        # NOTE-spec12: the default is this joint's own bolt and plates (the larger hole is the clearance hole)
        e_of = [float(md.MATERIALS.get(x.material, md.ALUMINIUM)["E"]) for x in (ba, bb)]
        own = bj.joint_stiffness(2 * max(j.a.radius, j.b.radius), j.a.hi - j.a.lo, j.b.hi - j.b.lo, *e_of)
        stiff, source = bj.stiffness(c.stiffness, own)
        key = json.dumps(stiff, sort_keys=True)
        if key not in pids:
            pids[key] = m.new_pid({"kind": "PBUSH", "k": stiff, "label": f"bolt joint ({source})"})
        na, how_a = _spider_nodes(ba, j.a, j.point, -j.axis, rim=True)
        nb, how_b = _spider_nodes(bb, j.b, j.point, j.axis, rim=True)
        if not len(na) or not len(nb):
            skipped.append({"bolt": k, "why": "no mesh nodes round a hole", "bodies": [j.a.body, j.b.body],
                            "at": [round(float(v), 3) for v in j.point]})
            continue
        ca, cb = m.add_node(j.point), m.add_node(j.point)
        _spider(m, ba, na, ca, c.spider, f"bolt {k} {ba.name} side ({how_a})")
        _spider(m, bb, nb, cb, c.spider, f"bolt {k} {bb.name} side ({how_b})")
        x, y, _z = bj.bolt_frame(j.axis)
        cid = m.coord_for(x, y)
        m.bushes.append(md.Bush(ca, cb, pids[key], cid, f"bolt {k}: {ba.name} - {bb.name} at "
                                + ", ".join(f"{v:.2f}" for v in j.point)))
        made.append({"bolt": k, "between": [ba.name, bb.name], "at": [round(float(v), 3) for v in j.point],
                     "axis": [round(float(v), 6) for v in j.axis], "spider": c.spider,
                     "nodes": [int(len(na)), int(len(nb))], "how": [how_a, how_b], "kind": j.kind,
                     "fastener": j.fastener})
    return {"made": made, "skipped": skipped,
            "stiffness": [{"pid": p, **m.props[p]["k"], "source": m.props[p]["label"]} for p in pids.values()]}


# --------------------------------------------------------------------------------------------------------- bonds

#: connection kinds read as a bonded join (the bodies glued where they touch)
BOND_KINDS = ("bonded", "bond", "glue", "glued", "tie", "tied")


def _surface(m: md.Model, b: Body) -> tuple[list[np.ndarray], np.ndarray]:
    """Body b's outside as faces (node ids) and each face's reach (how far its material stands off its nodes:
    half the wall plus the offset on a shell, nothing on a solid)."""
    from meshpipeline.engines import plate_fallback as pf

    faces, reach = [], []
    solid: dict[str, list] = {}
    for bl in m.blocks:
        if bl.body != b.name:
            continue
        if bl.kind in ("CQUAD4", "CTRIA3"):
            t = float(m.props[bl.pid].get("t", 0.0))
            z = np.zeros(len(bl.conn)) if bl.zoffs is None else np.abs(bl.zoffs)
            faces += [np.asarray(c, int) for c in bl.conn]
            reach += list(t / 2 + z)
        else:
            solid.setdefault(bl.kind, []).append(bl.conn)
    if solid:
        got = pf.free_faces({k: np.vstack(v) for k, v in solid.items()})
        faces += [np.asarray(f, int) for f in got]
        reach += [0.0] * len(got)
    return faces, np.asarray(reach, float)


def _distance_to_face(p: np.ndarray, q: np.ndarray) -> float:
    """Distance from p to the polygon q (3 or 4 corners, split in triangles), or inf where p does not stand over it."""
    best = np.inf
    for tri in ((0, 1, 2),) if len(q) == 3 else ((0, 1, 2), (0, 2, 3)):
        a, b, c = q[list(tri)]
        n = np.cross(b - a, c - a)
        ln = np.linalg.norm(n)
        if ln < 1e-12:
            continue
        n = n / ln
        h = float((p - a) @ n)
        f = p - h * n
        ok = all(np.cross(v - u, f - u) @ n >= -1e-9 * ln for u, v in ((a, b), (b, c), (c, a)))
        if ok:
            best = min(best, abs(h))
    return best


def make_bonds(m: md.Model, bodies: dict[str, Body], spec: msp.ModelSpec) -> dict:
    """Bodies the spec says are bonded are glued where they touch: each node of the dependent side (the shell of a
    shell-solid pair, else the body with more nodes) within reach of the other body's outside is tied to that face's
    nodes by an RBE3 (its translations the weighted mean of theirs). Nodes already held by a spider or an SPC are
    left to that."""
    conns = [c for c in spec.connections if c.kind in BOND_KINDS]
    if not conns:
        return {"made": 0, "pairs": []}
    meshed = [b for b in bodies.values() if b.kind in ("shell", "solid") and b.ids is not None]
    pairs: list[tuple[Body, Body]] = []
    for c in conns:
        if len(c.between) == 2 and all(n in bodies for n in c.between):
            pairs.append((bodies[c.between[0]], bodies[c.between[1]]))
        elif not c.between:
            pairs += [(a, b) for i, a in enumerate(meshed) for b in meshed[i + 1:]]
    dep: set[int] = set(m.spc)
    for r in m.rigids:
        dep |= {int(r.centre)} if r.kind == "RBE3" else {int(x) for x in r.nodes}
    indep: set[int] = set()
    xyz = m.nodes
    out = []
    from scipy.spatial import cKDTree

    for a, b in pairs:
        if a.kind != b.kind:
            a, b = (a, b) if a.kind == "shell" else (b, a)
        elif len(b.ids) > len(a.ids):
            a, b = b, a
        fa, ra = _surface(m, a)
        fb, rb = _surface(m, b)
        if not fa or not fb:
            continue
        node_reach: dict[int, float] = {}
        for f, r in zip(fa, ra):
            for n in f:
                node_reach[int(n)] = max(node_reach.get(int(n), 0.0), float(r))
        tol = 0.05 * min(a.size, b.size) + 0.1
        cent = np.array([xyz[f - 1].mean(axis=0) for f in fb])
        span = max(float(np.linalg.norm(xyz[f - 1] - xyz[f - 1].mean(axis=0), axis=1).max()) for f in fb)
        tree = cKDTree(cent)
        made = 0
        for n, rn in node_reach.items():
            if n in dep or n in indep:
                continue
            p = xyz[n - 1]
            reach = rn + float(rb.max()) + tol
            best, face = np.inf, None
            for k in tree.query_ball_point(p, span + reach):
                gap = rn + float(rb[k]) + tol
                dist = _distance_to_face(p, xyz[fb[k] - 1])
                if dist <= gap and dist < best:
                    best, face = dist, fb[k]
            if face is None or any(int(x) in dep for x in face):
                continue
            # a shell node takes the face's rotation too (an edge standing on a face would hinge otherwise)
            m.rigids.append(md.Rigid("RBE3", n, np.asarray(face, int), "123456" if a.kind == "shell" else "123",
                                     f"bond {a.name} - {b.name}", shell=a.kind == "shell"))
            dep.add(n)
            indep |= {int(x) for x in face}
            made += 1
        out.append({"dependent": a.name, "independent": b.name, "nodes_tied": made})
    return {"made": sum(o["nodes_tied"] for o in out), "pairs": out,
            "how": "RBE3: each touching node of the dependent body follows the face of the other body it lies on "
                   "(a shell node its rotations too, so a wall standing on a face does not hinge)"}


# --------------------------------------------------------------------------------------------------- constraints

def _circle_for(feature: str, circles: list[bj.BoltCircle], places: dict | None = None,
                holes: dict[str, list] | None = None) -> bj.BoltCircle | None:
    """The bolt circle a constraint names: a hole group of the intake (`places`, by its id: the circle found on its
    body nearest its ring, else its own holes as one), a circle's name, or its body."""
    place = (places or {}).get(feature.strip())
    if place:
        part = str(place.get("part") or "")
        ring_r = float(place["ring_diameter_mm"]) / 2 if place.get("ring_diameter_mm") else None
        centre = np.asarray(place["centre_mm"], float) if place.get("centre_mm") else None
        on = [c for c in circles if c.body == part] or ([] if part else list(circles))
        if on:
            def far(c: bj.BoltCircle) -> float:
                return ((abs(c.radius - ring_r) if ring_r else 0.0)
                        + (float(np.linalg.norm(c.centre - centre)) if centre is not None and len(centre) == 3
                           else 0.0) + (abs(len(c.holes) - int(place.get("count") or len(c.holes)))))
            return min(on, key=far)
        own = _place_holes(place, (holes or {}).get(part) or [])
        if own is not None:
            return own
    f = feature.strip().lower()
    for c in circles:
        if f in (c.name.lower(), c.body.lower(), "bolt_circle", "interface", "circular_interface"):
            return c
    if f.endswith(".bolt_circle") or f.endswith(".interface"):
        body = f.rsplit(".", 1)[0]
        return next((c for c in circles if c.body.lower() == body), None)
    return None


def _place_holes(place: dict, holes: list) -> bj.BoltCircle | None:
    """A hole group the intake measured that stands on no fitted circle: its own holes (the body's holes within a
    radius of the group's centres) as one group, its middle as the centre."""
    cs = [np.asarray(c, float) for c in place.get("centres_mm") or [] if len(c) == 3]
    if not cs or not holes:
        return None
    got = []
    for h in holes:
        line = [h.at(h.lo), h.at(h.hi)]
        for c in cs:
            # distance from the group's centre point to the hole's axis segment
            a, b = line
            t = float(np.clip((c - a) @ (b - a) / max(float((b - a) @ (b - a)), 1e-12), 0, 1))
            if float(np.linalg.norm(a + t * (b - a) - c)) <= max(1.0, 0.6 * h.radius):
                got.append(h)
                break
    if not got:
        return None
    ctr = np.mean([h.centre for h in got], axis=0)
    r = float(np.mean([np.linalg.norm(h.centre - ctr) for h in got]))
    return bj.BoltCircle(body=got[0].body, centre=ctr, axis=got[0].axis, radius=r, holes=got, residual=float("nan"))


#: a face picked on the part, as the check names it (cad/fea_assembly.face_name)
FACE_ID = re.compile(r"^(Part_\d+)_Face_(\d+)$")


def _face_nodes(b: Body, face) -> np.ndarray:
    """Body b's mesh nodes on one of its CAD faces (local indices): within a hair of it on a solid; on a shell, within
    its half wall (the shell's nodes lie on the mid-surface, the face on its skin or its edge)."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt

    if b.kind == "shell":
        wall = b.thickness or (b.prism.slabs[-1].hi - b.prism.slabs[0].lo if b.prism is not None else 1.0)
        tol = 0.55 * float(wall)
    else:
        tol = max(1e-4 * float(b.size), 1e-3)
    box = Bnd_Box()
    BRepBndLib.Add_s(face, box)
    lo, hi = box.CornerMin(), box.CornerMax()
    lo = np.array([lo.X(), lo.Y(), lo.Z()]) - tol
    hi = np.array([hi.X(), hi.Y(), hi.Z()]) + tol
    x = b.xyz
    cand = np.flatnonzero(np.all((x >= lo) & (x <= hi), axis=1))
    got = []
    for i in cand:
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, x[i]))).Vertex()
        d = BRepExtrema_DistShapeShape(v, face)
        if d.IsDone() and d.Value() <= tol:
            got.append(int(i))
    return np.asarray(got, dtype=int)


def _face_support(m: md.Model, bodies: dict[str, Body], face_id: str, dofs: str) -> dict:
    """NOTE-spec12: SPC1 on the nodes of a face the user picked (a solid node holds only its translations)."""
    from meshpipeline.cad import fea_assembly as FA

    part, j = FACE_ID.match(face_id).groups()
    b = bodies.get(part)
    if b is None or b.ids is None:
        return {"at": face_id, "made": False, "why": f"{part} is left out"}
    faces = FA._faces(b.solid)
    if not 1 <= int(j) <= len(faces):
        return {"at": face_id, "made": False, "why": "that face is not on this body"}
    nodes = _face_nodes(b, faces[int(j) - 1])
    if not len(nodes):
        return {"at": face_id, "made": False, "why": "no mesh nodes on that face"}
    held = dofs if b.kind == "shell" else ("".join(d for d in dofs if d in "123") or "123")
    for n in b.ids[nodes]:
        m.spc[int(n)] = held
    return {"at": face_id, "made": True, "how": f"SPC on the {len(nodes)} nodes of the face", "holes": 0,
            "nodes": int(len(nodes)), "dofs": held}


def make_constraints(m: md.Model, bodies: dict[str, Body], circles: list[bj.BoltCircle], spec: msp.ModelSpec,
                     centroid: np.ndarray) -> dict:
    cons = list(spec.constraints)
    said = []
    if not cons and circles:
        cons = [msp.Constraint(at=f"bolts_of:{circles[0].name}")]
        said.append(f"no constraint in the spec: SPC 123456 at each bolt of {circles[0].name} (the bolt circle found)")
    out = []
    for c in cons:
        how, feature = msp.target(c.at)
        if how == "face" and FACE_ID.match(feature):
            out.append(_face_support(m, bodies, feature, c.dofs))
            continue
        circle = _circle_for(feature, circles, spec.places, {k: b.holes for k, b in bodies.items()})
        if how == "face" or circle is None:
            out.append({"at": c.at, "made": False,
                        "why": "no bolt circle found for it" if how != "face" else
                        "this place is not a face or a hole group of the model"})
            continue
        b = bodies.get(circle.body)
        if b is None or b.ids is None:
            out.append({"at": c.at, "made": False, "why": f"{circle.body} is left out"})
            continue
        single = how == "central_node_of" or (c.via or "") == "rbe2"
        rims, centres = [], []
        for h in circle.holes:
            ends = [h.at(h.lo), h.at(h.hi)]
            outer = max(ends, key=lambda p: float(np.linalg.norm(p - centroid)))
            inward = h.axis if np.allclose(outer, h.at(h.lo)) else -h.axis
            nodes, _how = _spider_nodes(b, h, outer, inward, rim=True)
            if len(nodes):
                rims.append(nodes)
                centres.append(outer)
        if not rims:
            out.append({"at": c.at, "made": False, "why": "no mesh nodes at the bolt circle's holes"})
            continue
        if single:
            plane = float(np.mean([p @ circle.axis for p in centres]))
            ctr = circle.centre + circle.axis * (plane - float(circle.centre @ circle.axis))
            cn = m.add_node(ctr)
            _spider(m, b, np.unique(np.concatenate(rims)), cn, "RBE2", f"{circle.name}: one RBE2, all bolts")
            m.spc[cn] = c.dofs
            out.append({"at": c.at, "made": True, "how": "one RBE2 from every bolt's rim to a central node, SPC there",
                        "holes": len(rims), "central_node": cn, "dofs": c.dofs,
                        "centre_mm": [round(float(v), 3) for v in ctr]})
        else:
            for k, (nodes, p) in enumerate(zip(rims, centres, strict=True), 1):
                cn = m.add_node(p)
                _spider(m, b, nodes, cn, "RBE2", f"{circle.name} bolt {k}")
                m.spc[cn] = c.dofs
            out.append({"at": c.at, "made": True, "how": "SPC at each bolt (an RBE2 spider from its rim)",
                        "holes": len(rims), "dofs": c.dofs})
    return {"constraints": out, "said": said}


# ---------------------------------------------------------------------------------------------------- the build

def build(step: Path | str | None, work: Path | str, *, names: list[str] | None = None,
          spec_raw: dict | None = None, title: str = "Hexera model", solids: list | None = None,
          whole_size_mm: float | None = None, hand_over: bool = False,
          local_mm: Mapping | None = None) -> tuple[md.Model, dict]:
    """The model the spec asks for. `step` in millimetres, or `solids` (millimetres, Part_1..Part_N in order).
    `whole_size_mm`: the size the user's notes set for the whole part (a body the spec sizes keeps its own).
    `hand_over` (NOTE-spec21): when the model is nothing but solid bodies (no connection, support or load asked, no
    joint found) and no hex body gets a single brick, nothing is meshed with tetrahedra here - the record comes back
    with "handed" True and the caller meshes the part on the standard solid route."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    spec = msp.read_spec(spec_raw)
    bodies, fasteners = read_bodies(step, names, spec, solids=solids, whole_size_mm=whole_size_mm,
                                    local_mm=local_mm)
    by = {b.name: b for b in bodies}
    rec: dict = {"units": md.UNITS, "spec": spec_raw or {}, "spec_extra": spec.extra, "bodies": {}}
    # joints from the CAD (before meshing: the holes are the CAD's)
    holes = {}
    for b in bodies:
        if b.prism is not None:
            b.holes = bj.merge_holes(b.name, list(b.prism.holes) + list(b.prism.cross_holes))
            holes[b.name] = b.holes
    pairs = {frozenset(c.between) for c in spec.connections if c.kind == "bolt" and len(c.between) == 2}
    joints = bj.find_joints(holes, pairs=pairs or None)
    fj, used = bj.fastener_joints(fasteners, holes)
    joints += fj
    circles = bj.bolt_circles(holes, joints)
    for k, j in enumerate(joints, 1):
        for h in (j.a, j.b):
            b = by.get(h.body)
            if b is None or b.prism is None or b.treatment not in ("shell", "solid_hex"):
                continue
            c = abs(float(h.axis @ b.prism.axis))
            if c > 1 - 1e-6:
                b.edge_bolts.append((k, np.asarray(h.centre, float), float(h.radius), "through"))
            elif c < 1e-6 and b.treatment == "shell":
                b.edge_bolts.append((k, np.asarray(j.point, float), float(h.radius), "edge"))
    rec["joints_found"] = len(joints)
    rec["fasteners_replaced"] = used
    rec["bolt_circles"] = [{"name": c.name, "holes": len(c.holes), "radius_mm": round(c.radius, 3),
                            "centre_mm": [round(float(v), 3) for v in c.centre],
                            "fit_mm": round(c.residual, 6)} for c in circles]
    m = md.Model(title=title)
    from meshpipeline.engines import plate_fallback as pf

    # NOTE-spec21: bricks first; the tetrahedra of a model that may be handed over wait until a brick exists
    lazy = (bool(hand_over) and not (spec.connections or spec.constraints or spec.loads) and not joints and not used
            and all(b.treatment in ("solid", "solid_hex") for b in bodies)
            and any(b.treatment == "solid_hex" for b in bodies))
    later: list[Body] = []
    for b in bodies:
        if b.treatment == "leave_out":
            b.kind = "none"
        elif lazy and b.treatment == "solid":
            later.append(b)
        else:
            try:
                _mesh_body(m, b, work / "bodies", whole_tets=not lazy)
            except Exception as exc:  # noqa: BLE001 - one body never fails the model: meshed with tetrahedra
                logger.warning("model build: %s not meshed as %s (%s)", b.name, b.treatment, exc)
                b.record["fallback"] = (str(exc) if isinstance(exc, pf.NoBricks) else
                                        f"{b.treatment} failed ({type(exc).__name__}: {str(exc)[:200]}): tetrahedra")
                if lazy:
                    later.append(b)
                else:
                    got = pf.mesh_tets(b.solid, work / "bodies" / b.name, size_mm=b.size, order=1)
                    _add_solid(m, b, got)
        rec["bodies"][b.name] = b.record
    if lazy and not any(bl.kind in ("CHEXA", "CPENTA") for bl in m.blocks):
        rec.update(handed=True, labels={b.name: b.label for b in bodies}, seconds=round(time.time() - t0, 1))
        return m, rec
    for b in later:
        why = b.record.get("fallback")
        got = pf.mesh_tets(b.solid, work / "bodies" / b.name, size_mm=b.size, order=1)
        _add_solid(m, b, got)
        b.record.update(mesh="tetrahedra" if b.treatment == "solid" else
                        "swept hexahedra with a local tetrahedra fallback", **got.record)
        if why:
            b.record["fallback"] = why
    lo = np.min([pp.bbox(b.solid)[0] for b in bodies], axis=0)
    hi = np.max([pp.bbox(b.solid)[1] for b in bodies], axis=0)
    centroid = (lo + hi) / 2
    rec["bolts"] = make_bolts(m, by, joints, spec)
    rec["bonds"] = make_bonds(m, by, spec)
    rec["constraints"] = make_constraints(m, by, circles, spec, centroid)
    loads = [ld for ld in spec.loads if ld.kind == "grav"] or [msp.Load()]
    for ld in loads:
        for a in ld.axes:
            v = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}.get(a)
            if v is not None:
                m.grav.append((f"{ld.g:g} g along {a.upper()}", np.array(v, float) * ld.g))
    m.g = md.G_MM_S2
    cad_volume = float(sum(b.prism.volume_mm3 if b.prism else pp.volume(b.solid) for b in bodies
                           if b.treatment != "leave_out" and b.kind != "none"))
    filled = float(sum(b.prism.filled_mm3 for b in bodies if b.prism and b.kind in ("shell", "solid")
                       and b.record.get("mesh") in ("projected plate shell", "swept hexahedra")))
    def rho(b: Body) -> float:
        return float(md.MATERIALS.get(b.material, md.ALUMINIUM)["rho"])

    cad_mass = float(sum((b.prism.volume_mm3 if b.prism else pp.volume(b.solid)) * rho(b) for b in bodies
                         if b.treatment != "leave_out" and b.kind != "none"))
    filled_mass = float(sum(b.prism.filled_mm3 * rho(b) for b in bodies if b.prism and b.kind in ("shell", "solid")
                            and b.record.get("mesh") in ("projected plate shell", "swept hexahedra")))
    rec.update(cad_volume_mm3=round(cad_volume, 3), filled_cross_holes_mm3=round(filled, 3), cad_mass_t=cad_mass,
               filled_mass_t=filled_mass, counts=m.count(), nodes=len(m.xyz), seconds=round(time.time() - t0, 1),
               analysis=list(spec.analysis), modes=int(spec.modes or md.MODES), fmax_hz=spec.fmax_hz,
               labels={b.name: b.label for b in bodies})
    m.notes += ["Bodies: " + ", ".join(f"{b.name} {b.record.get('mesh', b.treatment)}" for b in bodies) + ".",
                f"Bolts: {len(rec['bolts']['made'])} CBUSH, spiders "
                + ("RBE3" if any(c.spider == "RBE3" for c in spec.connections) else "RBE2") + "; stiffness "
                + (rec["bolts"]["stiffness"][0]["source"] if rec["bolts"]["stiffness"] else "-") + "."]
    return m, rec


def write_decks(m: md.Model, rec: dict, out: Path | str) -> dict:
    """Every deck the spec's analyses ask for, named by analysis, in `out`."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    an = set(rec.get("analysis") or ("modal", "static"))
    if "static" in an:
        files["nastran_sol101"] = ("sol101_static_grav.bdf", md.write_sol101(out / "sol101_static_grav.bdf", m))
        files["calculix_static"] = ("ccx_static_grav.inp", md.write_inp(out / "ccx_static_grav.inp", m,
                                                                         analysis="static"))
        files["abaqus_static"] = ("abaqus_static_grav.inp", md.write_inp(out / "abaqus_static_grav.inp", m,
                                                                          analysis="static", dialect="abaqus"))
    if "modal" in an:
        n, fmax = int(rec.get("modes") or md.MODES), rec.get("fmax_hz")
        files["nastran_sol103"] = ("sol103_modal.bdf", md.write_sol103(out / "sol103_modal.bdf", m, modes=n,
                                                                       fmax=fmax))
        files["calculix_modal"] = ("ccx_modal.inp", md.write_inp(out / "ccx_modal.inp", m, analysis="modal",
                                                                 modes=n, fmax=fmax))
        files["abaqus_modal"] = ("abaqus_modal.inp", md.write_inp(out / "abaqus_modal.inp", m, analysis="modal",
                                                                  dialect="abaqus", modes=n, fmax=fmax))
    files["calculix_free_free"] = ("ccx_free_free.inp", md.write_inp(out / "ccx_free_free.inp", m, analysis="modal",
                                                                     free=True, modes=12))
    return {k: {"file": f, **v} for k, (f, v) in files.items()}


__all__ = ["BOND_KINDS", "Body", "PLATE_SHARE", "build", "make_bolts", "make_bonds", "make_constraints", "read_bodies",
           "scaled", "write_decks"]
