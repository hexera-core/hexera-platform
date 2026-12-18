# Responsibility: Drive a multi-region run: mesh the assembly, split it into regions, and reconcile them.
# Owns: the stage sequence, region reconciliation and the completeness check per region.
# Boundaries: a region is complete only with a non-empty polyMesh of its own.
from __future__ import annotations

import logging
import re
from pathlib import Path

from meshpipeline.cad.stl_io import _write_solid, read_stl_triangles

# The snappyHexMesh mechanics this engine shares with `snappy` - the case skeleton the mesher
# needs, and how to read its log. gave them their own authority, so this engine no
# longer depends on another engine's runner for either.
from meshpipeline.engines.snappy_hexmesh import (
    _write_case_skeleton,
    off_grid_point,
    parse_layer_coverage,
)
from meshpipeline.engines.snappy_multiregion import region_select as _select
from meshpipeline.engines.snappy_multiregion import thermal_fidelity as _thermal
from meshpipeline.engines.snappy_multiregion.foam_exec import (  # noqa: F401  re-exported for the adapter
    _CM,
    _DEFAULT_BASHRC,
    _FATAL,
    _foam_env,
    scan_case_dicts,
)
from meshpipeline.engines.snappy_multiregion.foam_exec import check_mesh as _single_region_check_mesh
from meshpipeline.engines.snappy_multiregion.thermal_fidelity import THERMAL_MODEL
from meshpipeline.render.review_artifacts import build_review_msh  # noqa: F401  adapter surface

logger = logging.getLogger(__name__)

_HDR = ("FoamFile{{ version 2.0; format ascii; class {cls}; "
        "location \"{loc}\"; object {obj}; }}\n")


# region-name helpers

from dataclasses import dataclass
from dataclasses import field as _dc_field

from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT


@dataclass(frozen=True)
class MultiregionAssemblyPlan:
    fluid_regions: tuple = ()
    solid_regions: tuple = ()
    body_to_region: dict = _dc_field(default_factory=dict)
    expected_regions: tuple = ()
    expected_interfaces: tuple = ()
    allow_inert_background: bool = False


def compile_assembly_plan(regions: list) -> MultiregionAssemblyPlan:
    rmap = region_map(regions)
    return MultiregionAssemblyPlan(
        fluid_regions=tuple(fluid_regions(rmap)),
        solid_regions=tuple(solid_regions(rmap)),
        body_to_region={int(i): n for n, r in rmap.items() for i in r["solids"]},
        expected_regions=tuple(rmap),
    )


def _region_interior_point(stl_path, bbox_min, bbox_max):
    try:
        import pyvista as pv
        surf = pv.read(str(stl_path)).extract_surface().triangulate()
        (x0, y0, z0), (x1, y1, z1) = bbox_min, bbox_max
        dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
        cands = [((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)]
        for fx in (0.05, 0.15, 0.3):
            cands += [(x0 + fx * dx, y0 + fx * dy, z0 + fx * dz),
                      (x1 - fx * dx, y1 - fx * dy, z1 - fx * dz),
                      ((x0 + x1) / 2, y0 + fx * dy, (z0 + z1) / 2),
                      (x0 + fx * dx, (y0 + y1) / 2, (z0 + z1) / 2)]
        pts = pv.PolyData([list(c) for c in cands])
        sel = pts.select_enclosed_points(surf, check_surface=False)
        for i, inside in enumerate(sel["SelectedPoints"]):
            if inside:
                return cands[i]
    except Exception:  # noqa: BLE001 - fall through to the structured failure at the caller
        logger.exception("region interior-point probe failed")
    return None


def _safe_region_name(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_]", "_", str(name)).strip("_")
    return s or "region"


def region_map(regions: list) -> dict:
    out: dict[str, dict] = {}
    owned: set[int] = set()
    for r in regions or []:
        name = _safe_region_name(r.get("name", ""))
        rtype = str(r.get("type", "")).strip().lower()
        solids = [int(s) for s in (r.get("solids") or []) if int(s) not in owned]
        owned.update(solids)
        out[name] = {"type": rtype, "solids": solids}
    return out


def fluid_regions(rmap: dict) -> list[str]:
    return [n for n, r in rmap.items() if r["type"] == "fluid"]


def solid_regions(rmap: dict) -> list[str]:
    return [n for n, r in rmap.items() if r["type"] == "solid"]


# pure renderers (unit-tested)

def render_region_properties(regions: list) -> str:
    rmap = region_map(regions)
    fluids = " ".join(fluid_regions(rmap))
    solids = " ".join(solid_regions(rmap))
    return (
        _HDR.format(cls="dictionary", loc="constant", obj="regionProperties")
        + "\nregions\n(\n"
        + f"    fluid       ({fluids})\n"
        + f"    solid       ({solids})\n"
        + ");\n"
    )


def render_refinement_surfaces(rmap: dict, surface_level: tuple, interface_refinement: int,
                               region_refinement: dict | None = None) -> str:
    region_refinement = region_refinement or {}
    lines = ["    refinementSurfaces", "    {"]
    for name, r in rmap.items():
        _ovr = region_refinement.get(name)
        lo, hi = (int(_ovr[0]), int(_ovr[1])) if _ovr else (int(surface_level[0]), int(surface_level[1]))
        lvl_hi = hi + (int(interface_refinement) if r["type"] == "solid" else 0)
        lines += [
            f"        {name}",
            "        {",
            f"            level ({lo} {lvl_hi});",
            f"            cellZone {name};",
            f"            faceZone {name};",
            "            cellZoneInside inside;",
            "        }",
        ]
    lines += ["    }"]
    return "\n".join(lines)


def render_geometry_block(rmap: dict) -> str:
    lines = ["geometry", "{"]
    for name in rmap:
        lines += [f"    {name}.stl {{ type triSurfaceMesh; name {name}; }}"]
    lines += ["}"]
    return "\n".join(lines)


def background_box(bbox_min, bbox_max, base_cell: float, pad: float = 0.15
                   ) -> tuple[tuple, tuple, tuple]:
    """(lo, hi, divisions) of the background block render_block_mesh writes: the box padded by
    `pad` of its extent on every side, cut into cells about `base_cell` wide. The corners are the
    numbers AS WRITTEN (6 significant digits), so a point placed against this grid
    (snappy_hexmesh.off_grid_point) is placed against the grid the mesher builds."""
    (x0, y0, z0), (x1, y1, z1) = bbox_min, bbox_max
    dx, dy, dz = (x1 - x0), (y1 - y0), (z1 - z0)
    mx, my, mz = dx * pad, dy * pad, dz * pad
    lo = tuple(float(f"{v:.6g}") for v in (x0 - mx, y0 - my, z0 - mz))
    hi = tuple(float(f"{v:.6g}") for v in (x1 + mx, y1 + my, z1 + mz))
    bc = max(base_cell, 1e-9)
    div = tuple(max(1, round((hi[i] - lo[i]) / bc)) for i in range(3))
    return lo, hi, div


def render_block_mesh(bbox_min, bbox_max, base_cell: float, pad: float = 0.15) -> str:
    (x0, y0, z0), (x1, y1, z1), (nx, ny, nz) = background_box(bbox_min, bbox_max, base_cell,
                                                              pad=pad)
    verts = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
             (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    vtxt = "\n".join(f"    ({v[0]:.6g} {v[1]:.6g} {v[2]:.6g})" for v in verts)
    return (
        _HDR.format(cls="dictionary", loc="system", obj="blockMeshDict")
        + "\nscale 1;\n\nvertices\n(\n" + vtxt + "\n);\n\n"
        + f"blocks\n(\n    hex (0 1 2 3 4 5 6 7) ({nx} {ny} {nz}) simpleGrading (1 1 1)\n);\n\n"
        + "edges ();\n"
        # THE OUTSIDE IS A NAMED WALL PATCH, not blockMesh's unnamed default (an `empty` patch that
        # snappyHexMesh refuses to relax a 3D mesh against). It is what the cells outside every
        # declared region are cut back to (native.py), and what the ports are taken from.
        + f"boundary\n(\n    {EXTERIOR_PATCH}\n    {{\n        type wall;\n        faces\n        (\n"
        + "            (0 3 2 1)\n            (4 5 6 7)\n            (0 1 5 4)\n"
        + "            (2 3 7 6)\n            (1 2 6 5)\n            (0 4 7 3)\n"
        + "        );\n    }\n);\nmergePatchPairs ();\n"
    )


#: the background's outer boundary, and every face left facing it once the cells outside all
#: declared regions are removed (native.py: topoSet + subsetMesh before splitMeshRegions)
EXTERIOR_PATCH = "exterior"
#: the cellSet of every cell in a declared region
ZONED_SET = "zoned"


def render_zoned_set_dict(rmap: dict) -> str:
    """topoSet actions: the cells of every declared region's cellZone, as one cellSet."""
    acts = [f"    {{ name {ZONED_SET}; type cellSet; action {'new' if i == 0 else 'add'}; "
            f"source zoneToCell; zone {name}; }}" for i, name in enumerate(rmap)]
    return (_HDR.format(cls="dictionary", loc="system", obj="topoSetDict")
            + "\nactions\n(\n" + "\n".join(acts) + "\n);\n")


#: The exterior patches the native stage cuts the fluid's outside into, when the file names them.
EXTERIOR_PATCHES = "exterior_patches.json"
#: The band around each domain side, as a fraction of the domain's diagonal (a thousandth of the
#: background cell). The meshed outside sits up to ~2.3e-6 of the diagonal off the file's planes:
#: 0.5 um on a 0.25 m set-top box, 0.62 um on a 0.27 m ducted board (lab, 2026-10-06). A 1e-6
#: band left those faces unnamed. 2.5e-5 is ten times the worst seen, and still an eighth of a
#: cell at refinement level 7, so no face a cell inside the domain is taken for a side.
EXTERIOR_BAND = 2.5e-5


def thermal_exterior_patches(sidecar: dict, *, tol: float | None = None) -> list[dict]:
    """The fluid's outside as the thermal model declares it, as boxes (metres) around each
    rectangle on a domain side: the fans, vents and plates on the sides first ("device"), then
    each side ("side"), which keeps what the devices leave of it. Fans and vents are open
    boundaries (type patch); plates and heat-flux rectangles are walls. `tol` is the band around
    each rectangle; by default EXTERIOR_BAND of the domain's diagonal."""
    from meshpipeline.contracts.patch_names import mesh_safe, unreserved

    box = (sidecar.get("domain") or {}).get("box_m") or {}
    lo, hi = box.get("min"), box.get("max")
    if not (lo and hi):
        return []
    if tol is None:
        tol = EXTERIOR_BAND * sum((float(hi[k]) - float(lo[k])) ** 2 for k in range(3)) ** 0.5
    rows = [p for p in sidecar.get("patches") or [] if p.get("domain_face")]
    devices = [p for p in rows if p.get("role") != "domain_boundary"]
    sides = [p for p in rows if p.get("role") == "domain_boundary"]
    taken: set[str] = set()
    out: list[dict] = []
    for kind, group in (("device", devices), ("side", sides)):
        for p in group:
            face = str(p["domain_face"])
            axis = "xyz".index(face[1])
            at = float(hi[axis] if face[0] == "+" else lo[axis])
            b_lo, b_hi = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
            b_lo[axis], b_hi[axis] = at - tol, at + tol
            for k, a in enumerate(p.get("size_axes") or []):
                i = "xyz".index(a)
                c, s = float(p["centre_m"][i]), float(p["size_m"][k])
                b_lo[i], b_hi[i] = c - s / 2 - tol, c + s / 2 + tol
            name = base = unreserved(mesh_safe(p.get("name"), fallback=f"side_{face[1]}"))
            n = 1
            while name.casefold() in taken:
                n += 1
                name = f"{base}_{n}"
            taken.add(name.casefold())
            out.append({"name": name, "file_name": p.get("name"), "kind": kind, "face": face,
                        "role": p.get("role"),
                        "type": "wall" if p.get("role") in ("wall", "heat_flux") else "patch",
                        "lo": b_lo, "hi": b_hi})
    return out


def interface_name(region_a: str, region_b: str) -> str:
    return f"{region_a}_to_{region_b}"


# boundary parsing / interface conformality

def _parse_boundary_nfaces(boundary_file: Path) -> dict:
    if not boundary_file.exists():
        return {}
    txt = boundary_file.read_text(errors="replace")
    out: dict[str, int] = {}
    # walk each `name { ... nFaces N; ... }` block
    for m in re.finditer(r"([A-Za-z0-9_]+)\s*\{(.*?)\}", txt, re.S):
        block = m.group(2)
        nf = re.search(r"nFaces\s+(\d+)\s*;", block)
        if nf:
            out[m.group(1)] = int(nf.group(1))
    return out


def _parse_boundary_of_types(boundary_file: Path) -> dict:
    if not boundary_file.exists():
        return {}
    txt = boundary_file.read_text(errors="replace")
    out: dict[str, str] = {}
    for m in re.finditer(r"([A-Za-z0-9_]+)\s*\{(.*?)\}", txt, re.S):
        t = re.search(r"\btype\s+([A-Za-z]+)\s*;", m.group(2))
        if t:
            out[m.group(1)] = t.group(1)
    return out


# OpenFOAM geometric type -> the user-contract ROLE it evidences. Only these load-bearing kinds are
# recorded in the mesh boundary itself; a generic `patch` carries no role by itself.
_OF_TYPE_TO_ROLE = {"wall": "wall", "symmetryplane": "symmetry", "symmetry": "symmetry",
                    "empty": "empty"}
# Roles the MESH must physically evidence (they are real OF boundary types). If the user declared
# one of these but the mesh delivered a generic patch, that is a re-role - never echo the
# declaration back to mask it.
_MESH_EVIDENCED_ROLES = frozenset({"wall", "symmetry", "empty"})


def _delivered_user_role(of_type: str, declared_role: str | None) -> str:
    mapped = _OF_TYPE_TO_ROLE.get((of_type or "").strip().lower())
    if mapped:
        return mapped
    # generic OF patch: echo the declared role ONLY for flow roles the mesh genuinely cannot witness
    if declared_role and declared_role.strip().lower() not in _MESH_EVIDENCED_ROLES:
        return declared_role
    return "patch"


def delivered_user_boundary_types(ws: Path, intake_patches: list) -> dict[str, str]:
    declared_role = {(p.get("name") or "").strip(): (p.get("type") or "").strip()
                     for p in (intake_patches or []) if isinstance(p, dict) and p.get("name")}
    out: dict[str, str] = {}
    for region in _region_dirs(ws):
        bnd = ws / "constant" / region / "polyMesh" / "boundary"
        of_types = _parse_boundary_of_types(bnd)
        for p in _parse_boundary_nfaces(bnd):
            if "_to_" in p:
                continue   # region interface - engine-owned, never part of the user contract
            out.setdefault(p, _delivered_user_role(of_types.get(p, ""), declared_role.get(p)))
    return out


def check_interfaces(workspace, rmap: dict) -> dict:
    ws = Path(workspace)
    interfaces: list[dict] = []
    mismatch: list[str] = []
    fluids, solids = fluid_regions(rmap), solid_regions(rmap)
    for f in fluids:
        fb = _parse_boundary_nfaces(ws / "constant" / f / "polyMesh" / "boundary")
        for s in solids:
            sb = _parse_boundary_nfaces(ws / "constant" / s / "polyMesh" / "boundary")
            a, b = interface_name(f, s), interface_name(s, f)
            fa, sb_ = fb.get(a), sb.get(b)
            if fa is None and sb_ is None:
                continue                       # these two regions do not touch - fine
            interfaces.append({"name": a, "fluid": f, "solid": s,
                               "faces_fluid": fa, "faces_solid": sb_})
            if fa is None or sb_ is None or fa != sb_:
                mismatch.append(a)
    return {
        "interface_ok": (bool(interfaces) and not mismatch),
        "interfaces": interfaces,
        "interface_mismatch": mismatch,
    }


# geometry: split the assembly into per-solid surfaces

def _prepared_from(context):
    geometry = getattr(context, "geometry", None)
    if geometry is None:
        raise ValueError(
            "the multiregion bundle was asked to read an assembly without execution geometry; "
            "the physical size of every region would be a guess")
    return geometry.prepared


#: B-rep formats an assembly can arrive in, by suffix
_CAD_SUFFIXES = (".step", ".stp", ".iges", ".igs", ".brep", ".brp")


def _read_cad_shape(geom_path):
    """The whole shape of a STEP, IGES or BREP file, as OpenCASCADE transfers it."""
    from OCP.IFSelect import IFSelect_RetDone
    suffix = Path(geom_path).suffix.lower()
    if suffix in (".brep", ".brp"):
        from OCP.BRep import BRep_Builder
        from OCP.BRepTools import BRepTools
        from OCP.TopoDS import TopoDS_Shape
        shape = TopoDS_Shape()
        if not BRepTools.Read_s(shape, str(geom_path), BRep_Builder()):
            raise RuntimeError(f"OpenCASCADE could not read CAD file: {Path(geom_path).name}")
        return shape
    from OCP.STEPControl import STEPControl_Reader

    from meshpipeline.cad.iges_read import iges_reader
    reader = iges_reader() if suffix in (".iges", ".igs") else STEPControl_Reader()
    if reader.ReadFile(str(geom_path)) != IFSelect_RetDone:
        raise RuntimeError(f"OpenCASCADE could not read CAD file: {Path(geom_path).name}")
    reader.TransferRoots()
    return reader.OneShape()


def read_surface_solids(stl_path, out_dir, *, scale: float = 1.0) -> list[dict]:
    """The solids of an assembly that arrived as a surface: each NAMED solid of an ASCII STL is one
    body; an unnamed soup is split into the closed bodies it bounds (surface_solids.split_shells:
    a shared face written twice comes apart, a cavity stays with the body around it, and the file's
    winding is not trusted). Coordinates are multiplied by `scale` (metres out)."""
    import json as _json

    import numpy as np

    from meshpipeline.cad.stl_io import read_stl_solids, write_stl_binary
    from meshpipeline.engines.snappy_multiregion.surface_solids import shell_facts, split_shells
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    named = {n: np.asarray(t, dtype=float) * scale for n, t in read_stl_solids(Path(stl_path)).items()
             if len(t)}
    bodies: list[tuple[str, np.ndarray]] = []
    if len(named) > 1:
        bodies = list(named.items())
    else:
        soup = next(iter(named.values())) if named else np.zeros((0, 3, 3))
        bodies = [(f"shell_{i}", sh) for i, sh in enumerate(split_shells(soup))]
    if not bodies:
        raise RuntimeError("the surface holds no closed solid - a multi-region case needs one "
                           "closed solid per region")
    solids: list[dict] = []
    for idx, (name, tris) in enumerate(bodies):
        fx = shell_facts(tris)
        stl = out_dir / f"solid_{idx}.stl"
        write_stl_binary(stl, [tuple(map(tuple, t)) for t in tris])
        solids.append({"index": idx, "stl": str(stl), "volume": round(fx["volume"], 12),
                       "bbox_min": fx["bbox_min"], "bbox_max": fx["bbox_max"],
                       "centroid": [round(v, 6) for v in fx["centroid"]], "name": name})
    (out_dir / "solids.json").write_text(_json.dumps(solids))
    return solids


def read_assembly_solids(geom_path, out_dir, *, prepared=None) -> list[dict]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if Path(geom_path).suffix.lower() not in _CAD_SUFFIXES:
        # a SURFACE assembly (STL): its closed shells are its solids
        return read_surface_solids(geom_path, out_dir,
                                   scale=prepared.to_metres if prepared is not None else 1.0)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.BRepGProp import BRepGProp
    from OCP.gp import gp_Trsf
    from OCP.GProp import GProp_GProps
    from OCP.StlAPI import StlAPI_Writer
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.cad.occ_box import incremental_mesh
    shape = _read_cad_shape(geom_path)
    if prepared is None:
        raise ValueError(
            "the multiregion bundle needs the typed coordinate state to place its assembly in "
            "metres; the fixed 1e-3 it used to apply was right only for millimetre CAD and "
            "silently wrong by 25.4x for an inch assembly")
    trsf = gp_Trsf(); trsf.SetScaleFactor(prepared.to_metres)
    shape = BRepBuilderAPI_Transform(shape, trsf, True).Shape()
    solids: list[dict] = []
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    idx = 0
    while exp.More():
        solid = exp.Current()
        props = GProp_GProps(); BRepGProp.VolumeProperties_s(solid, props)
        vol = props.Mass()
        c = props.CentreOfMass()
        stl = out_dir / f"solid_{idx}.stl"
        incremental_mesh(solid, 5.0e-4, 0.2)
        StlAPI_Writer().Write(solid, str(stl))
        tris = read_stl_triangles(stl)
        if tris:
            bb_min = [min(v[i] for t in tris for v in t) for i in range(3)]
            bb_max = [max(v[i] for t in tris for v in t) for i in range(3)]
        else:
            bb_min = bb_max = [0.0, 0.0, 0.0]
        solids.append({"index": idx, "stl": str(stl), "volume": round(vol, 12),
                       "area": round(_solid_area({"stl": str(stl)}), 10),
                       "bbox_min": bb_min, "bbox_max": bb_max,
                       "centroid": [round(c.X(), 6), round(c.Y(), 6), round(c.Z(), 6)]})
        idx += 1
        exp.Next()
    if not solids:
        raise RuntimeError("the CAD file contains no solids - a multi-region case needs a multi-solid assembly")
    _attach_solid_names(geom_path, solids, trsf)
    return solids


def _attach_solid_names(geom_path, solids: list[dict], trsf) -> None:
    """The name each solid carries in the CAD file (a named assembly component or top-level
    shape - an ECXML model's 'air', 'PCB', 'CPU_heat_sink'), matched to the solid by its centroid
    and volume, so the builder maps regions by the names the file gives instead of guessing from
    sizes. Never fatal: a file that names nothing reports no names."""
    import math

    try:
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        from OCP.TopAbs import TopAbs_SOLID
        from OCP.TopExp import TopExp_Explorer

        from meshpipeline.cad.regions import _meaningful, components_of

        _doc, tool, found, _roots = components_of(Path(geom_path))
        if len({n for _label, n in found if _meaningful(n)}) < 2:
            return
        named: list[tuple[list[float], float, str]] = []
        for label, name in found:
            shape = tool.GetShape_s(label)
            if not _meaningful(name) or shape is None or shape.IsNull():
                continue
            shape = BRepBuilderAPI_Transform(shape, trsf, True).Shape()
            exp = TopExp_Explorer(shape, TopAbs_SOLID)
            while exp.More():
                props = GProp_GProps()
                BRepGProp.VolumeProperties_s(exp.Current(), props)
                c = props.CentreOfMass()
                named.append(([c.X(), c.Y(), c.Z()], abs(props.Mass()), name))
                exp.Next()
        lo = [min(s["bbox_min"][i] for s in solids) for i in range(3)]
        hi = [max(s["bbox_max"][i] for s in solids) for i in range(3)]
        # the staged centroid is rounded to the micrometre (read_assembly_solids): up to 0.87 um
        # of that is rounding alone, which left any solid whose centroid is no round number -
        # an enclosure with round fan holes, the air around it - unnamed
        tol = 1e-6 * (math.dist(lo, hi) or 1.0) + 1e-6
        for s in solids:
            near = [(math.dist(c, s["centroid"]), v, n) for c, v, n in named]
            near = [t for t in near if t[0] <= tol and abs(t[1] - abs(s["volume"]))
                    <= max(1e-4 * t[1], 2e-12)]
            if near:
                s["name"] = min(near)[2]
    except Exception as exc:  # noqa: BLE001 - names are a help to the builder, never a failure
        logger.info("multiregion: solid names could not be read (%s)", exc)


def inspect_stl(workspace, geometry_file: str = "input.stl", *, context=None) -> dict:
    ws = Path(workspace)
    solids = ensure_assembly_solids(ws, context=context)
    # SCALE-AWARE PLANNING (engine-owned): a multi-scale assembly (mm fasteners in a
    # 0.3 m air box) cannot be resolved by one global surface level - the 19-solid stress
    # runs burned every attempt on exactly that. Report each solid's characteristic size,
    # the level the DEFAULT base cell needs to resolve it (~4 cells across), and flag the
    # tiny ones so the builder plans per-region refinement instead of guessing globally.
    import math
    allmins = [min(s["bbox_min"][i] for s in solids) for i in range(3)] if solids else [0, 0, 0]
    allmaxs = [max(s["bbox_max"][i] for s in solids) for i in range(3)] if solids else [1, 1, 1]
    assembly_diag = sum((allmaxs[i] - allmins[i]) ** 2 for i in range(3)) ** 0.5 or 1.0
    base_cell = assembly_diag / 40.0   # mirrors configure_mesh's background sizing
    per_solid = []
    small = []
    for s2 in solids:
        ext = [max(s2["bbox_max"][i] - s2["bbox_min"][i], 1e-12) for i in range(3)]
        char = min(ext)   # the thinnest axis is what castellation must resolve
        need = max(0, math.ceil(math.log2(max(base_cell / max(char / 4.0, 1e-12), 1.0))))
        # ...or, for a SHELL (a pipe wall), its wall thickness: its extent is the pipe's
        wall = wall_thickness(s2)
        if wall:
            need = max(need, level_for(base_cell, wall, MIN_CELLS_ACROSS_REGION))
        per_solid.append({"index": s2["index"], "char_size": round(char, 6),
                          **({"wall_thickness": round(wall, 6)} if wall else {}),
                          "needed_level": need})
        if need >= 5:
            small.append(s2["index"])
    scale_ratio = (min(p["char_size"] for p in per_solid) / assembly_diag) if per_solid else 1.0
    warnings = []
    if small:
        listed = small if len(small) <= 20 else small[:20] + [f"... {len(small) - 20} more"]
        warnings.append(
            f"solids {listed} are TINY relative to the assembly (scale ratio "
            f"{scale_ratio:.2e}): resolving them needs surface level >= 5 at the default "
            "background. Give THEIR region a higher region_refinement level instead of "
            "raising the global surface_level (which multiplies cells everywhere); if the "
            "budget cannot afford their needed_level, say so and stop - do not silently "
            "under-resolve them (their cellZone will leak and the region split will fail).")
    # THE REGION MAP, WHEN THE FILE SAYS WHICH SOLIDS ARE THE FLUID: a thermal model's sidecar
    # names its air; otherwise a named solid whose box is the whole assembly is the air box.
    thermal = _thermal.load(ws)
    fluids = ([str(r["name"]) for r in thermal.get("regions") or [] if r.get("type") == "fluid"]
              if thermal else _select.enclosing(solids))
    suggested = _select.suggested_regions(solids, fluids)
    note = ("assign every solid to a fluid or solid region in configure_mesh - by index, by the "
            "name below, or by a glob pattern over the names ('Cap_*'); one entry "
            "{per_solid: true, type: 'solid', solids: ['*']} makes every solid no other entry "
            "claims its own region, named after it. region_refinement {region or pattern: "
            "[min,max]} refines regions holding small solids (see needed_level)")
    if len(solids) <= _select.COMPACT_ABOVE:
        out = {"solids": [{k: s[k] for k in ("index", "name", "volume", "bbox_min", "bbox_max",
                                             "centroid") if k in s}
                          for s in solids],
               "n_solids": len(solids),
               "assembly_diag": round(assembly_diag, 6),
               "base_cell_estimate": round(base_cell, 6),
               "per_solid_scale": per_solid,
               "small_solids": small,
               "scale_ratio": scale_ratio,
               "scale_ratio_warnings": warnings,
               "note": note}
    else:
        # A LARGE ASSEMBLY, COMPACTLY: name groups, then one short row per solid (geometry.py
        # pages the rows when even they do not fit). A full dict per solid ran to 241k chars for
        # 1,000 solids against the 16k tool reply, and the builder never saw one.
        needed = {int(p["index"]): int(p["needed_level"]) for p in per_solid}
        grp, more = _select.groups(solids, needed)
        out = {"n_solids": len(solids),
               "assembly_diag": round(assembly_diag, 6),
               "base_cell_estimate": round(base_cell, 6),
               "solid_groups": grp,
               **({"solid_groups_omitted": more} if more else {}),
               "solids_format": _select.ROW_FORMAT,
               "solids": _select.compact_rows(solids, needed),
               "small_solids_count": len(small),
               "scale_ratio": scale_ratio,
               "scale_ratio_warnings": warnings,
               "note": note}
    if suggested:
        out["suggested_regions"] = suggested
    if thermal:
        out["thermal_model"] = ("an electronics thermal model: configure_mesh raises each region "
                                "to the level its thinnest layer needs and refuses, with the "
                                "reason, a model this engine cannot mesh faithfully")
    return out


def staged_cad(ws: Path) -> Path | None:
    """The staged B-rep of this workspace, whichever CAD format it arrived in."""
    for suffix in _CAD_SUFFIXES:
        p = Path(ws) / f"geometry{suffix}"
        if p.exists():
            return p
    return None


#: A region needs at least this many cells across its thinnest wall, at its surface level, for
#: snappy to give it a connected cellZone. Calibrated on the 18 home-turf CHT assemblies (lab,
#: 2026-10-06): the two walls under the default level's cell - s_duct_001_cht (0.53 across, a
#: 7.7 mm wall under 14 mm cells) and s_duct_008_cht (0.33) - came out of the split with no
#: wall_solid (s_duct_001: five unzoned pieces, domain1..domain5); walls from 0.61 across up kept
#: their zone. One cell is the least that holds a zone everywhere, not by where cells happen to
#: fall; a first rule of two cells raised 13 of the 18 walls and timed s_duct_001 out at 50 min.
MIN_CELLS_ACROSS_REGION = 1.0
#: A solid is a SHELL - a wall whose thickness, not its extent, is what castellation must resolve -
#: when 2 x volume / area (a thin wall's thickness) is under this fraction of its smallest extent.
#: A cube reads 1/3, a rod 1/2, a plate 1: none is a shell; a pipe wall reads t / D.
SHELL_THICKNESS_RATIO = 0.25
#: The deepest surface level the engine raises a thin region to on its own; a wall needing more is
#: said (thin_regions_unresolved), not meshed into pieces.
MAX_THIN_REGION_LEVEL = 7


def _solid_area(s: dict) -> float:
    """The solid's surface area, m2: recorded at staging, else read off its STL."""
    a = s.get("area")
    if a:
        return float(a)
    try:
        import numpy as np
        t = np.asarray(read_stl_triangles(Path(s["stl"])), dtype=float).reshape(-1, 3, 3)
    except Exception:  # noqa: BLE001 - no area, no thickness reading
        return 0.0
    return float(0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum())


def wall_thickness(s: dict) -> float | None:
    """A shell solid's wall thickness (2 x volume / surface area: exact for a thin wall), m; None
    for a solid whose smallest extent is what matters (a block, a rod, a plate)."""
    vol, area = float(s.get("volume") or 0.0), _solid_area(s)
    ext = [float(s["bbox_max"][i]) - float(s["bbox_min"][i]) for i in range(3)]
    if vol <= 0.0 or area <= 0.0 or min(ext) <= 0.0:
        return None
    t = 2.0 * vol / area
    return t if t < SHELL_THICKNESS_RATIO * min(ext) else None


def level_for(base_cell: float, size: float, cells_across: float) -> int:
    """The surface level whose cell (base_cell / 2^level) puts `cells_across` cells across `size`."""
    import math
    if size <= 0.0:
        return 0
    return max(0, math.ceil(math.log2(max(base_cell * cells_across / size, 1.0)) - 1e-9))


def thin_region_levels(rmap: dict, by_index: dict, base_cell: float, surface_level,
                       region_refinement: dict | None = None) -> dict[str, dict]:
    """{region: {"thickness": m, "level": the level its thinnest wall needs}} for every region
    holding a shell solid that its current surface level (the builder's override, else
    surface_level) leaves under MIN_CELLS_ACROSS_REGION cells across."""
    region_refinement = region_refinement or {}
    out: dict[str, dict] = {}
    for name, r in rmap.items():
        walls = [t for t in (wall_thickness(by_index[int(i)]) for i in r["solids"]
                             if int(i) in by_index) if t]
        if not walls:
            continue
        thin = min(walls)
        need = level_for(base_cell, thin, MIN_CELLS_ACROSS_REGION)
        have = int((region_refinement.get(name) or surface_level)[0])
        if need > have:
            out[name] = {"thickness": thin, "level": need}
    return out


def ensure_assembly_solids(ws: Path, *, context=None) -> list[dict]:
    """The assembly's solids (_assembly/solids.json), read once: from the staged B-rep when the
    upload was CAD (its coordinate state comes from the run's own geometry, through the builder
    tool context), from the staged surface (input.stl, already metres) when it was a surface."""
    import json
    ws = Path(ws)
    meta = ws / "_assembly" / "solids.json"
    if meta.exists():
        return json.loads(meta.read_text())
    cad = staged_cad(ws)
    if cad is not None:
        solids = read_assembly_solids(cad, ws / "_assembly", prepared=_prepared_from(context))
    elif (ws / "input.stl").exists():
        solids = read_surface_solids(ws / "input.stl", ws / "_assembly", scale=1.0)
    else:
        raise RuntimeError("nothing was staged: no CAD assembly and no surface in the workspace")
    (ws / "_assembly").mkdir(parents=True, exist_ok=True)
    meta.write_text(json.dumps(solids))
    return solids


def tessellate_to_stl(geom_path, out_stl, *, context=None, prepared=None,
                      stage_timeout_s: float | None = None):
    import json
    import shutil

    from meshpipeline.cad.cad_tessellate import tessellate_to_stl as _whole
    out_stl = Path(out_stl); ws = out_stl.parent
    # the B-rep is staged under its OWN format: an IGES copied to geometry.step was read by the
    # STEP reader and refused ("OpenCASCADE could not read CAD file")
    shutil.copy2(geom_path, ws / f"geometry{Path(geom_path).suffix.lower()}")
    # a thermal model's physics travels with its geometry: the outside patches are cut from it
    from meshpipeline.cad.ingest.ecxml_build import SIDECAR_SUFFIX
    sidecar = Path(str(geom_path) + SIDECAR_SUFFIX)
    if sidecar.is_file():
        shutil.copy2(sidecar, ws / THERMAL_MODEL)
    _whole(geom_path, out_stl, prepared=prepared)                # preview of the whole assembly
    solids = read_assembly_solids(geom_path, ws / "_assembly", prepared=prepared)
    (ws / "_assembly" / "solids.json").write_text(json.dumps(solids))
    return out_stl


# configure: render the multi-region case

def _merge_region_stl(ws: Path, name: str, solid_stls: list[str]) -> None:
    tris: list = []
    for p in solid_stls:
        tris += read_stl_triangles(Path(p))
    dst = ws / "constant" / "triSurface" / f"{name}.stl"
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w") as fh:
        _write_solid(fh, name, tris)


def configure_mesh(workspace, *, strategy: dict, wall_patch: str = "",
                   geometry_file: str = "input.stl", **_ignored) -> dict:
    import json
    ws = Path(workspace)
    surface_level = tuple(strategy.get("surface_level") or (2, 2))
    interface_refinement = int(strategy.get("interface_refinement", 1))
    n_layers = int(strategy.get("n_layers", 3))
    last_rel = float(strategy.get("last_layer_rel", 0.35))
    quality = strategy.get("quality", "balanced")
    max_cells = int(strategy.get("max_cells", 6_000_000))
    # CFDREQ-1: THE USER'S REQUIREMENTS from their notes (engines/cfd_requirements) - the one seam. None: every line
    # below writes exactly the case it always has
    from meshpipeline.engines import cfd_requirements as CR
    _ask = CR.Ask.of(ws, "snappy_multiregion")
    if _ask is not None:
        max_cells = _ask.budget(max_cells)
        if _ask.n_layers is not None:
            n_layers = int(_ask.n_layers)
            _ask.done("layers:count", "no boundary layers" if n_layers == 0 else
                      f"{n_layers} layers on every fluid side of a solid")

    # resolve region -> solid STLs from the staged assembly. COVERAGE IS A SCHEMA RULE:
    # every assembly solid must be assigned exactly once, no unknown indices, nothing
    # silently dropped. (The prompt always said "assign EVERY solid"; a live 19-solid run
    # showed prompt-only rules do not hold - and the old `if i in by_index` silently
    # dropped unknown indices instead of rejecting them.)
    solids = ensure_assembly_solids(ws)
    by_index = {int(s["index"]): s for s in solids}
    # A LARGE ASSEMBLY'S REGIONS BY NAME (region_select): solids by index, by the name the file
    # gives them or by a pattern, and one region per solid from one entry - resolved to indices
    # here, before anything reads the map, so every rule below sees plain indices.
    regions, _unresolved = _select.resolve_regions(list(strategy.get("regions") or []), solids)
    region_refinement, _unmatched = _select.expand_refinement(
        dict(strategy.get("region_refinement") or {}), [str(r.get("name")) for r in regions])
    if _unresolved or _unmatched:
        problems = _unresolved + _unmatched
        return {"success": False, "code": "multiregion_region_names_unresolved",
                "problems": problems[:20], "problems_total": len(problems),
                "error": ("Some region entries name no solid of this assembly: "
                          + "; ".join(problems[:5])
                          + ". Name solids by index, by their exact name in geometry_report, or "
                            "by a glob pattern over those names.")}
    rmap = region_map(regions)
    _assigned: list[int] = [int(i) for r in rmap.values() for i in r["solids"]]
    _seen: set[int] = set()
    _dups: set[int] = set()
    for _i in _assigned:
        (_dups if _i in _seen else _seen).add(_i)
    duplicate = sorted(_dups)
    unknown = sorted({i for i in _assigned if i not in by_index})
    missing = sorted(set(by_index) - set(_assigned))
    if duplicate or unknown or missing:
        # (lists capped: on a 2,000-solid assembly the whole list would overrun the tool reply)
        return {
            "success": False,
            "code": "multiregion_region_coverage_invalid",
            "missing_indices": missing[:50],
            "unknown_indices": unknown[:50],
            "duplicate_indices": duplicate[:50],
            "missing_count": len(missing), "unknown_count": len(unknown),
            "duplicate_count": len(duplicate),
            "expected_inventory_count": len(by_index),
            "assigned_count": len(set(_assigned) & set(by_index)),
            "error": ("Every assembly solid must be assigned exactly once to either the fluid "
                      "region or a solid region. Fix the regions map using the indices from "
                      "geometry_report and call configure_mesh again."),
        }
    for name, r in rmap.items():
        _merge_region_stl(ws, name, [by_index[int(i)]["stl"] for i in r["solids"]])

    # per-region interior seed points: locationsInMesh both ASSIGNS the region and makes
    # snappy REMOVE cells reachable from no seed (the unzoned-background fix). A region we
    # cannot seed is a structured failure, not a guess.
    region_points: dict = {}
    for name in fluid_regions(rmap):
        r = rmap[name]
        _mins = [min(by_index[int(i)]["bbox_min"][k] for i in r["solids"]) for k in range(3)]
        _maxs = [max(by_index[int(i)]["bbox_max"][k] for i in r["solids"]) for k in range(3)]
        _pt = _region_interior_point(ws / "constant" / "triSurface" / f"{name}.stl", _mins, _maxs)
        if _pt is None:
            return {"success": False, "code": "multiregion_region_unseedable",
                    "region": name,
                    "error": (f"could not find a point provably inside fluid region {name!r} - "
                              "its merged surface may be open or degenerate. Check the region's "
                              "solid assignment.")}
        region_points[name] = _pt

    plan = compile_assembly_plan(regions)
    (ws / ".assembly_plan.json").write_text(json.dumps({
        "fluid_regions": list(plan.fluid_regions), "solid_regions": list(plan.solid_regions),
        "body_to_region": {str(k): v for k, v in plan.body_to_region.items()},
        "expected_regions": list(plan.expected_regions),
        "allow_inert_background": plan.allow_inert_background}))

    # background box over the whole assembly bbox
    allmins = [min(s["bbox_min"][i] for s in solids) for i in range(3)]
    allmaxs = [max(s["bbox_max"][i] for s in solids) for i in range(3)]
    diag = sum((allmaxs[i] - allmins[i]) ** 2 for i in range(3)) ** 0.5
    base_cell = max(diag / _thermal.BACKGROUND_DIVISIONS, 1e-6)
    if _ask is not None:
        _ask.length_m, _ask.length_from = diag, "the assembly's size"
        base_cell, surface_level, _ask_levels = CR.multiregion_sizes(
            _ask, base_cell, surface_level, extent=[allmaxs[i] - allmins[i] for i in range(3)], regions=list(rmap))
        region_refinement = {**region_refinement, **_ask_levels}

    # A THERMAL MODEL'S THINNEST LAYERS SET HOW FINE ITS MESH MUST BE (thermal_fidelity.plan).
    # Each region is raised to the surface level that puts two cells across its thinnest layer
    # and across the narrow air beside it. A model whose need does not fit the cell budget (or
    # even a VM's wall) is refused here, before any case file is written, with the reason - not
    # meshed for 50 minutes into a mesh that loses the layer (ECXML-TEST, 2026-10-06). NO GUESSED
    # TIME LIMIT (contracts/native_time): the time it may take is the wall of the biggest machine it
    # can go to, and a plan past the Cloud Run job's wall runs on a VM (RUN-5, machine_for_plan) -
    # it was this engine's fixed 3,000 s, which refused models the cell budget held.
    thermal_plan = None
    side = _thermal.load(ws)
    if side is not None:
        from meshpipeline.contracts.native_time import VM_WALL_S
        thermal_plan = _thermal.plan(
            side, _thermal.file_regions(rmap, solids, side),
            {n: str(r["type"]) for n, r in rmap.items()}, base_cell, surface_level,
            region_refinement,
            budget_cells=min(max_cells, int(_ignored.get("cell_budget") or max_cells)),
            timeout_s=float(VM_WALL_S))
        (ws / _thermal.THERMAL_PLAN).write_text(json.dumps(thermal_plan.as_dict()))
        if thermal_plan.refusal:
            (ws / "system" / "snappyHexMeshDict").unlink(missing_ok=True)
            return {"success": False, "code": "thermal_model_beyond_engine",
                    "error": thermal_plan.refusal,
                    "next": ("No setting of this engine meshes this model faithfully within its limits. "
                             "Tell the user this reason with the way on it names (fewer regions, a coarser "
                             "model, or another engine).")}
        region_refinement = {**region_refinement, **{
            d: lv for d, lv in thermal_plan.levels.items()
            if lv != [int(v) for v in (region_refinement.get(d) or surface_level)]}}
    # WHERE IT RUNS (RUN-5): a plan whose time passes the Cloud Run job's wall goes to a VM; RUN-13: a big one, to the
    # speed machine
    machine_for_plan(ws, thermal_plan.seconds if thermal_plan is not None else None,
                     cells=thermal_plan.cells if thermal_plan is not None else None)

    # A THIN REGION gets the level its wall needs: a region under one cell across its wall loses
    # its cellZone (s_duct_001_cht's 7.7 mm pipe wall under 14 mm cells split into five unzoned
    # pieces and no wall_solid). Raised here, never lowered below what the builder asked;
    # beyond MAX_THIN_REGION_LEVEL it is said, not meshed into pieces.
    region_refinement = {k: list(v) for k, v in dict(region_refinement).items()}
    _thin = thin_region_levels(rmap, by_index, base_cell, surface_level, region_refinement)
    thin_regions: dict = {}
    unresolved: dict = {}
    for _name, _t in _thin.items():
        _row = {"wall_thickness_mm": round(_t["thickness"] * 1000.0, 3), "level": _t["level"]}
        if _t["level"] > MAX_THIN_REGION_LEVEL:
            unresolved[_name] = _row
            continue
        _lo, _hi = region_refinement.get(_name) or surface_level
        region_refinement[_name] = [_t["level"], max(int(_hi), _t["level"])]
        thin_regions[_name] = _row
    if _ask is not None:
        surface_level, region_refinement = CR.multiregion_cap(_ask, base_cell, surface_level, region_refinement,
                                                              thin_regions)

    _write_case_skeleton(ws)
    # BACKGROUND CONTAINMENT: when one fluid region's bbox spans the whole assembly (an
    # enclosing fluid, e.g. an air box around the parts), padding the background beyond it
    # guarantees a shell of unzoned cells - the delivered undeclared domain0. Zero padding
    # makes the background coincide with the enclosing fluid's outer faces, so every cell
    # belongs to a declared region. Non-enclosing assemblies keep the normal margin; any
    # residual unzoned cells are caught by the reconciliation gate, never shipped.
    _pad = 0.15
    for _fname in fluid_regions(rmap):
        _fr = rmap[_fname]
        _fmins = [min(by_index[int(i)]["bbox_min"][k] for i in _fr["solids"]) for k in range(3)]
        _fmaxs = [max(by_index[int(i)]["bbox_max"][k] for i in _fr["solids"]) for k in range(3)]
        _diag = sum((allmaxs[k] - allmins[k]) ** 2 for k in range(3)) ** 0.5 or 1.0
        if all(abs(_fmins[k] - allmins[k]) < 0.001 * _diag
               and abs(_fmaxs[k] - allmaxs[k]) < 0.001 * _diag for k in range(3)):
            _pad = 0.0
            break
    (ws / "system" / "blockMeshDict").write_text(
        render_block_mesh(allmins, allmaxs, base_cell, pad=_pad))
    # THE SEEDS OFF THE GRID (snappy_hexmesh.off_grid_point), as the internal snappy case places
    # its own: a region's seed is the centre of its box when that lies inside it, which on a part
    # symmetric about a plane is ON that plane - and the background box, padded evenly round the
    # assembly, is symmetric about it too, so the seed sat on a cell face or edge.
    _grid = background_box(allmins, allmaxs, base_cell, pad=_pad)
    region_points = {n: off_grid_point(p, *_grid) for n, p in region_points.items()}
    # A THERMAL MODEL NAMES ITS OWN OUTSIDE. Its domain sides and the fans, vents and plates on
    # them are exact rectangles in the file (cad/ingest's sidecar, staged as thermal_model.json);
    # the native stage cuts the fluid's exterior into those patches instead of one wall.
    (ws / EXTERIOR_PATCHES).unlink(missing_ok=True)
    thermal = ws / THERMAL_MODEL
    if thermal.exists() and _pad == 0.0:
        (ws / EXTERIOR_PATCHES).write_text(json.dumps(
            thermal_exterior_patches(json.loads(thermal.read_text()))))
    (ws / "system" / "topoSetDict.zoned").write_text(render_zoned_set_dict(rmap))
    _shm = render_snappy_multiregion_dict(rmap, allmins, allmaxs, surface_level=surface_level,
                                          interface_refinement=interface_refinement, n_layers=n_layers,
                                          last_layer_rel=last_rel, quality=quality, max_cells=max_cells,
                                          region_points=region_points, region_refinement=region_refinement)
    if _ask is not None:
        _shm = CR.snappy_dict(_ask, _shm, wall_cell_m=base_cell / 2 ** int(surface_level[1]))
        _ask.write(ws)
        CR.say_sync(ws, _ask.lines())
    (ws / "system" / "snappyHexMeshDict").write_text(_shm)
    # feature extraction dict for every region surface. MUST carry the FoamFile header
    # like every other rendered dict - the first live assembly run failed at
    # surfaceFeatureExtract "line 1" because this render alone omitted it.
    (ws / "system" / "surfaceFeatureExtractDict").write_text(
        _HDR.format(cls="dictionary", loc="system", obj="surfaceFeatureExtractDict")
        + "\n" + "\n".join(f'{n}.stl {{ extractionMethod extractFromSurface; '
                             f'extractFromSurfaceCoeffs {{ includedAngle 150; }} writeObj no; }}'
                             for n in rmap) + "\n")
    (ws / ".regions.json").write_text(json.dumps(regions))
    reason = scan_case_dicts(ws)
    if reason:
        raise ValueError(f"case dicts rejected: {reason}")
    out = {"regions": list(rmap), "fluids": fluid_regions(rmap), "solids": solid_regions(rmap),
           "surface_level": list(surface_level), "n_layers": n_layers, "base_cell": base_cell}
    if len(rmap) > _select.COMPACT_ABOVE:
        # a large assembly's reply names a few regions and counts the rest: listing 2,000 region
        # names overran the tool reply, and the builder read a successful configure as a failure
        shown = _select.COMPACT_ABOVE // 2
        out["n_regions"], out["n_solid_regions"] = len(rmap), len(out["solids"])
        out["regions"] = list(rmap)[:shown] + [f"... and {len(rmap) - shown} more"]
        out["solids"] = out["solids"][:shown] + [f"... and {len(out['solids']) - shown} more"]
    if thermal_plan is not None:
        out["thermal_model"] = {"levels_raised": thermal_plan.raised[:20],
                                "levels_raised_count": len(thermal_plan.raised),
                                "cells_at_least": round(thermal_plan.cells),
                                "cells_allowed": round(thermal_plan.limit_cells)}
    if thin_regions:
        out["thin_regions"] = thin_regions
        out["region_refinement"] = {k: region_refinement[k] for k in thin_regions}
    if unresolved:
        out["thin_regions_unresolved"] = unresolved
        out["note"] = ("region(s) " + ", ".join(
            f"{k} (wall {v['wall_thickness_mm']:g} mm, needs surface level {v['level']})"
            for k, v in unresolved.items())
            + f" need more than surface level {MAX_THIN_REGION_LEVEL} to put "
            f"{MIN_CELLS_ACROSS_REGION:g} cell(s) across the wall; meshed as asked, such a region "
            "usually comes out in pieces. Say so to the user rather than retrying blindly.")
    return out


def machine_for_plan(workspace, planned_s: float | None, *, cells: float | None = None) -> dict:
    """RUN-5 FOR multi-region snappy: where the case written in `workspace` runs - the Cloud Run job,
    or (its planned time, thermal_fidelity.plan's seconds, with the margin past the job's wall) the
    smallest VM, which has no such wall. RUN-13: a plan of at least MM.SPEED_CELLS `cells` (the thermal
    plan's) runs on the speed machine. Written into the workspace (contracts/mesh_machine) and
    returned; a case with no plan runs on the Cloud Run job, as always."""
    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.contracts.native_time import CLOUD_RUN_WALL_S
    decision = MM.choose(process_gib=0.0, workspace_gib=0.0, why="multi-region thermal plan")
    decision = MM.for_time(decision, planned_s=float(planned_s) if planned_s else None,
                           wall_s=float(CLOUD_RUN_WALL_S), cells=float(cells) if cells else None)
    MM.write(workspace, decision)
    if decision.get("where") == "gce":
        logger.warning("multi-region plan: %s", decision.get("words"))
    return decision


def _locations_in_mesh(region_points: dict | None, fallback) -> str:
    # 12 significant digits: a seed placed off the grid (configure_mesh) stays where it was put -
    # six could round it back within a hair of the cell face it was moved off
    p = next(iter(region_points.values())) if region_points else fallback
    return f"locationInMesh ({p[0]:.12g} {p[1]:.12g} {p[2]:.12g});"


def render_snappy_multiregion_dict(rmap: dict, bbox_min, bbox_max, *, surface_level, interface_refinement,
                           n_layers, last_layer_rel, quality, max_cells,
                           region_points: dict | None = None,
                           region_refinement: dict | None = None) -> str:
    (x0, y0, z0), (x1, y1, z1) = bbox_min, bbox_max
    loc = ((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2)
    fluids = fluid_regions(rmap)
    features = "\n".join(f'        {{ file "{n}.eMesh"; level {int(surface_level[1])}; }}' for n in rmap)
    strict = quality == "strict"
    # layer spec: prism layers on every fluid-side interface patch and fluid external walls
    layer_patches = []
    for f in fluids:
        for s in solid_regions(rmap):
            layer_patches.append(f'        "{interface_name(f, s)}" {{ nSurfaceLayers {n_layers}; }}')
    layer_block = "\n".join(layer_patches) or "        // (no fluid-solid interfaces to layer)"
    return f"""{_HDR.format(cls="dictionary", loc="system", obj="snappyHexMeshDict")}
castellatedMesh true;
snap            true;
addLayers       {str(n_layers > 0).lower()};

{render_geometry_block(rmap)}

castellatedMeshControls
{{
    maxLocalCells   {max(100000, max_cells)};
    maxGlobalCells  {max_cells};
    minRefinementCells 10;
    maxLoadUnbalance 0.10;
    nCellsBetweenLevels 3;
    resolveFeatureAngle 30;
    allowFreeStandingZoneFaces true;

    features
    (
{features}
    );

{render_refinement_surfaces(rmap, surface_level, interface_refinement, region_refinement)}

    refinementRegions {{}}

    {_locations_in_mesh(region_points, loc)}
}}

snapControls
{{
    nSmoothPatch 3; tolerance 2.0; nSolveIter 30; nRelaxIter 5;
    nFeatureSnapIter 10; implicitFeatureSnap false; explicitFeatureSnap true;
    multiRegionFeatureSnap true;
}}

addLayersControls
{{
    relativeSizes true;
    layers
    {{
{layer_block}
    }}
    expansionRatio 1.2;
    finalLayerThickness {last_layer_rel};
    minThickness {last_layer_rel * 0.25:.4g};
    nGrow 0; featureAngle 130; nRelaxIter 5;
    nSmoothSurfaceNormals 1; nSmoothNormals 3; nSmoothThickness 10;
    maxFaceThicknessRatio 0.5; maxThicknessToMedialRatio 0.3;
    minMedialAxisAngle 90; nBufferCellsNoExtrude 0;
    nLayerIter 50; nRelaxedIter 20;
}}

meshQualityControls
{{
    maxNonOrtho {65 if strict else 70};
    maxBoundarySkewness 20;
    maxInternalSkewness {3.5 if strict else 4};
    maxConcave 80; minVol 1e-13; minTetQuality 1e-15;
    minArea -1; minTwist 0.02; minDeterminant 0.001;
    minFaceWeight 0.05; minVolRatio 0.01; minTriangleTwist -1;
    nSmoothScale 4; errorReduction 0.75;
}}

mergeTolerance 1e-6;
"""


def assembly_preflight(ws) -> dict | None:
    import json
    ws = Path(ws)
    inventory = ws / "_assembly" / "solids.json"
    if not inventory.exists():
        return {"code": "multiregion_not_staged",
                "error": "this workspace has no staged assembly inventory - the geometry was "
                         "never tessellated for the multi-region engine"}
    try:
        solids = json.loads(inventory.read_text())
    except (ValueError, OSError) as exc:
        return {"code": "multiregion_not_staged",
                "error": f"the staged assembly inventory could not be read: {exc}"}

    if len(solids) < 2:
        return {"code": "multiregion_requires_multiple_solids",
                "solids_found": len(solids),
                "error": (f"this geometry contains {len(solids)} solid; a multi-region "
                          "conjugate case needs at least two so that a shared interface "
                          "exists between them. Mesh it with a single-region engine, or "
                          "supply an assembly whose parts are separate solids.")}

    plan_file = ws / ".assembly_plan.json"
    if not plan_file.exists():
        return {"code": "multiregion_region_coverage_invalid",
                "expected_inventory_count": len(solids),
                "error": ("no validated region plan is staged for this workspace - "
                          "configure_mesh must accept a region map before meshing can start.")}
    try:
        plan = json.loads(plan_file.read_text())
    except (ValueError, OSError) as exc:
        return {"code": "multiregion_region_coverage_invalid",
                "error": f"the staged region plan could not be read: {exc}"}

    expected = list(plan.get("expected_regions") or [])
    if len(expected) < 2:
        return {"code": "multiregion_requires_multiple_solids",
                "regions_declared": len(expected),
                "error": (f"{len(expected)} region is declared; a conjugate case needs at "
                          "least two regions with a shared interface.")}
    if len(set(expected)) != len(expected):
        dup = sorted({n for n in expected if expected.count(n) > 1})
        return {"code": "multiregion_region_names_ambiguous", "duplicate_regions": dup,
                "error": (f"region name(s) {dup} are declared more than once - each region "
                          "must have one unique name so its mesh and interfaces can be "
                          "identified.")}
    missing = [n for n in expected if not (ws / "constant" / "triSurface" / f"{n}.stl").exists()]
    if missing:
        return {"code": "multiregion_region_surface_missing", "missing_regions": missing,
                "error": (f"no staged surface for region(s) {missing} - the region map names "
                          "regions this workspace has no geometry for.")}
    return None


# run: mesh -> split -> regionProperties -> per-region check

def _run_snappy_multiregion_local(workspace, *, bashrc: str = _DEFAULT_BASHRC,
                                  timeout: int = 2400) -> dict:
    from meshpipeline.engines.snappy_multiregion.native import run_native_build

    return run_native_build(workspace, preflight=assembly_preflight,
                            render_region_properties=render_region_properties,
                            parse_layer_coverage=parse_layer_coverage,
                            bashrc=bashrc, timeout=timeout)


def _region_dirs(ws: Path) -> list[str]:
    from meshpipeline.engines.snappy_multiregion.regions import present_regions

    return list(present_regions(ws))


def check_mesh(workspace) -> dict:
    import json
    ws = Path(workspace)
    regions_declared = []
    if (ws / ".regions.json").exists():
        regions_declared = json.loads((ws / ".regions.json").read_text())
    rmap = region_map(regions_declared)
    present = _region_dirs(ws)
    missing = [n for n in rmap if n not in present]

    per_region: list[dict] = []
    fatal: list = []
    total_cells = 0
    worst_skew_frac = 0.0
    worst_non_ortho = None
    for name in present:
        # region-aware: checkMesh -region <name> from the CASE ROOT (constant/<name> is
        # not a case - running there parses nothing and every region reads as 0 cells)
        q = _single_region_check_mesh(ws, region=name) if (ws / "constant" / name).is_dir() else {}
        cells = int(q.get("cells", 0) or 0)
        total_cells += cells
        # A MULTI-REGION CASE IS 3D: an `empty` patch in it is a broken case whatever checkMesh's
        # wording - every solver refuses it - so it is read from the boundary itself too.
        empties = sorted(p for p, t in _parse_boundary_of_types(
            ws / "constant" / name / "polyMesh" / "boundary").items() if t == "empty")
        if empties:
            q.setdefault("fatal", [])
            q["fatal"] = list(q["fatal"]) + [f"empty patch(es) {empties} on a 3D mesh"]
        if q.get("fatal"):
            fatal += [f"{name}:{f}" for f in q["fatal"]]
        worst_skew_frac = max(worst_skew_frac, q.get("skew_fraction", 0.0) or 0.0)
        no = q.get("max_non_ortho")
        if no is not None:
            worst_non_ortho = no if worst_non_ortho is None else max(worst_non_ortho, no)
        per_region.append({"name": name, "type": rmap.get(name, {}).get("type", "?"),
                           "cells": cells, "fatal": q.get("fatal", []),
                           "skew_fraction": q.get("skew_fraction", 0.0),
                           "volume_m3": q.get("total_volume")})
    # A THERMAL MODEL'S MESH IS THE FILE'S MODEL OR IT FAILS: every region present, its volume
    # the file's, no contact the file lacks, two cells across every layer (thermal_fidelity).
    try:
        staged = json.loads((ws / "_assembly" / "solids.json").read_text())
    except (OSError, ValueError):
        staged = []                            # regions are then matched by their own names
    thermal = _thermal.failures(ws, rmap, {r["name"]: r for r in per_region},
                                staged) if _thermal.load(ws) else []
    if thermal:
        # the way on first: a caller that shortens the list keeps it
        fatal += [f"thermal model: not the file's model - {_thermal.WAY_ON}"]
        fatal += [f"thermal model: {x}" for x in thermal[:20]]
        if len(thermal) > 20:                  # a 2,000-region case: the run reply stays small
            fatal.append(f"thermal model: ... and {len(thermal) - 20} more")
    iface = check_interfaces(ws, rmap)
    # RECONCILIATION: actual split regions vs the declared plan. An undeclared region is a
    # semantic defect, not cosmetic - the delivered domain0 carried a coupled domain0_to_air
    # patch that regionProperties never listed, i.e. a region the solver would trip over.
    undeclared = [n for n in present if rmap and n not in rmap]
    return {
        "cells": total_cells,
        "fatal": fatal,
        "skew_fraction": worst_skew_frac,
        "max_non_ortho": worst_non_ortho,
        "regions": per_region,
        "regions_missing": missing,
        "regions_undeclared": undeclared,
        "thermal_fidelity": thermal,
        **iface,
        "mesh_ok": (not fatal) and (not missing) and (not undeclared) and iface["interface_ok"],
    }


#: The carve-stage snappyHexMesh log (native.py's run_stage writes log.<stage>). The ONLY record
#: of prism-layer coverage in a multi-region case: layers are added during the background carve,
#: BEFORE splitMeshRegions, and per-region checkMesh knows nothing about them.
LAYER_LOG = "log.snappyHexMesh"


def attach_layer_coverage(ws: Path, q: dict) -> dict:
    """Thread the carve log's prism-layer coverage into the manifest quality dict.

    check_mesh() aggregates per-region checkMesh output, which carries NO layer key - so
    without this the layer_coverage_pct criterion reads measured=None and silently never
    evaluates. Same evidence pattern as engines/snappy/finalize.py: layer_coverage_pct plus
    a layer_coverage_source provenance key ('overall' is the AREAL cells-added headline;
    'per_patch_min' is a THICKNESS-percent fallback measuring a different thing - downstream
    policy accepts only the areal figure and fails closed on the fallback or an absent key).
    """
    log = ws / LAYER_LOG
    if not log.exists():
        return q
    try:
        lc = parse_layer_coverage(log.read_text(errors="replace"))
        per = lc.get("per_patch", {}) or {}
        # coverage on the LAYERED patches only - the fluid-side interface walls. Rows whose
        # layer target is 0 (the background box faces, solid-side patches) carry no layers
        # by design, so they must not drag the per-patch minimum to zero.
        walls = {n: v for n, v in per.items() if (v.get("layers_target") or 0) > 0}
        if lc.get("overall_pct") is not None:
            q["layer_coverage_pct"] = lc["overall_pct"]
            q["layer_coverage_source"] = "overall"
            if lc.get("cells_with_layers") is not None:
                q["layer_cells_with"] = lc["cells_with_layers"]
                q["layer_cells_targeted"] = lc["cells_targeted"]
        elif walls:
            q["layer_coverage_pct"] = min(v["coverage_pct"] for v in walls.values())
            q["layer_coverage_source"] = "per_patch_min"
        if walls:
            q["per_patch_layers"] = {
                n: {"layers": v.get("layers"), "target": v.get("layers_target"),
                    "coverage_pct": v.get("coverage_pct")} for n, v in walls.items()}
    except Exception:
        logger.exception("multiregion finalize: layer-coverage parse failed (non-fatal)")
    return q


# finalize: manifest (executor seam)

def finalize(workspace_dir: str, intake_patches: list, engine: str, domain: str = "",
             internal_flow: bool = False, engine_params: dict | None = None,
             flow_topology: str = "") -> dict:
    import json
    ws = Path(workspace_dir)
    # The region declaration must be present AND readable. An existence check passed a truncated
    # file straight through to the manifest, where nothing else looks at it.
    from meshpipeline.engines.snappy_multiregion import regions as _regions
    try:
        _regions.read_region_properties(ws)
    except _regions.RegionPropertiesError as exc:
        return {"success": False, "stdout": "", "stderr": "",
                "output": f"[SNAPPY_MULTIREGION] {exc}"}
    q = check_mesh(ws)
    # LAYER EVIDENCE: checkMesh carries no layer key - thread the carve log's coverage into the
    # quality dict, or the layer_coverage_pct criterion never evaluates (see attach_layer_coverage).
    attach_layer_coverage(ws, q)
    # DELIVERED USER BOUNDARIES (the user-contract surface): external, non-interface patches across
    # every region, each carrying the role the mesh actually evidences. See
    # delivered_user_boundary_types - extracted so the interface exclusion and role derivation are
    # directly testable rather than inlined here.
    patch_types = delivered_user_boundary_types(ws, intake_patches)
    # REVIEW SURFACE: this engine declares visual review, so the reviewer NEEDS mesh.msh -
    # a live 2-solid run passed every executor gate and then FAILED at the reviewer because
    # this finalize never wrote one. Build it from the staged per-region surfaces (one named
    # physical group per region), same shared writer the flow engines use. Render-only.
    patch_entities: dict = {}
    try:
        from meshpipeline.cad.stl_io import read_stl_solids
        _tris: dict = {}
        for _name in _region_dirs(ws):
            _stl = ws / "constant" / "triSurface" / f"{_name}.stl"
            if _stl.exists():
                _sol = read_stl_solids(_stl)
                _tris[_name] = [t for v in _sol.values() for t in v]
        if _tris:
            patch_entities, _ = build_review_msh(ws, _tris)
    except Exception:
        logger.exception("multiregion finalize: review-mesh build failed (non-fatal)")
    allmins = [0.0, 0.0, 0.0]; allmaxs = [1.0, 1.0, 1.0]
    if (ws / "_assembly" / "solids.json").exists():
        solids = json.loads((ws / "_assembly" / "solids.json").read_text())
        allmins = [min(s["bbox_min"][i] for s in solids) for i in range(3)]
        allmaxs = [max(s["bbox_max"][i] for s in solids) for i in range(3)]
    # carry the declared regions so the region-contract gate can compare
    ep = dict(engine_params or {})
    if (ws / ".regions.json").exists():
        ep["_regions"] = json.loads((ws / ".regions.json").read_text())
    from meshpipeline.engines.manifest import write_manifest
    write_manifest(
        ws,
        patch_types=patch_types,
        patch_entities={**{n: [] for n in patch_types}, **patch_entities},
        bbox=(allmins[0], allmins[1], allmins[2], allmaxs[0], allmaxs[1], allmaxs[2]),
        quality=q,
        domain=domain or "multi-region coupled",
        body_bbox=(tuple(allmins), tuple(allmaxs)),
        mesh_bounds=(allmins[0], allmins[1], allmins[2], allmaxs[0], allmaxs[1], allmaxs[2]),
        # No volume file is exported here, and constant/ (a directory) is no VTU the review can
        # slice: publishing it promised interior slices no review could cut, so no multi-region
        # review ever reached the model. No volume is published until one is exported.
        volume_path=None,
        mesh_units=COMPLETED_MESH_UNIT.value,
        mesh_mode="snappy_multiregion",
        flow_topology=flow_topology,
        engine_params=ep,
    )
    names = [r["name"] for r in q["regions"]]
    if len(names) > _select.COMPACT_ABOVE:          # a 2,000-region case: count, do not list
        names = names[:20] + [f"... {len(names) - 20} more ({len(names)} regions)"]
    out = (f"[SNAPPY_MULTIREGION] regions={names} "
           f"cells={q['cells']} missing={q['regions_missing'][:20]} "
           f"interfaces_ok={q['interface_ok']} fatal={q['fatal'][:20]}")
    return {"success": q["mesh_ok"], "stdout": out, "stderr": "", "output": out}
