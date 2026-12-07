# Responsibility: Draw a delivered body-fitted case for the browser viewer - every region's boundary, each patch under its region's name.
# Boundaries: it reads the delivered polyMesh and returns the viewer's response. It measures nothing and judges nothing.
# Collaborates with: render/detail_window.py for the region roster, render/index_surface.py and render/exact_surface.py for the surfaces, render/viewer_pack.py for the response.
"""The delivered mesh, drawn, and the three things that make drawing THIS mesh different.

THE ROOT MESH IS NOT THE DELIVERED MESH. `splitMeshRegions` leaves the pre-split block at
`constant/polyMesh` carrying every patch with the regions' face counts ADDED TOGETHER, so a viewer
pointed there draws a mesh that was never delivered and shows no split at all.
`render/detail_window.delivered_regions` is the one reader that knows to leave it out, and it is
shared rather than cloned for that reason.

EVERY PATCH UNDER ITS REGION. All regions are cut from one block, so more than one owns a patch
called `domain_box`. Drawn under bare names one would silently replace another in the viewer's part
roster, and which survived would depend on the order the directories happened to be read in.

AN INTERFACE IS ONE SURFACE AND TWO PATCHES, so one side has to be skipped or the same triangles
are drawn twice, z-fighting against themselves. Which side is skipped is DERIVED from the pair -
the later name alphabetically - and not keyed off a region called `solid`: the coupled plate
delivers `chip`, `fluid` and `solid`, so a rule naming one region drops the wrong side of the
chip-to-solid pair and draws it twice.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def interface_sides_to_skip(delivered) -> tuple[str, ...]:
    """One side of every region-to-region interface, so each interface is drawn once.

    DERIVED FROM THE PAIR. For regions a and b the split writes `a_to_b` and `b_to_a`, which are
    the same surface read from both meshes. The side kept is the one belonging to the region whose
    name sorts FIRST, so the choice is stable across runs and needs no region to be special.
    """
    names = sorted({str(r) for r in delivered if r})
    return tuple(f"{b}_to_{a}" for i, a in enumerate(names) for b in names[i + 1:])


def _regions(ws: Path) -> list[tuple[str, Path]]:
    from meshpipeline.render.detail_window import delivered_regions

    return [(r, pm) for r, pm in delivered_regions(ws) if r and (pm / "boundary").is_file()]


def bodyfit_viewer(workspace, *, roles: dict, units: str,
                   skip_names: tuple[str, ...] = ()) -> dict | None:
    """Every delivered region's boundary as one payload, or None when no split mesh was written.

    THE INDEX FIRST, BECAUSE THE PARSE DOES NOT SURVIVE THIS SIZE. A full polyMesh read holds the
    entire points file plus a translated copy of it and one Python list per boundary face; the
    delivered plate is 63,638,038 points and 186,654,298 faces. `render/index_surface` reads the
    boundary index the mesher wrote beside the mesh instead, which is the route that works at
    production size. The parse is the fallback for a small case with no index.
    """
    from meshpipeline.render.viewer_pack import polymesh_response

    ws = Path(workspace)
    regions = _regions(ws)
    if not regions:
        return None
    delivered = {r for r, _pm in regions}
    skip = tuple(skip_names) + interface_sides_to_skip(delivered)
    raw: list[dict] = []
    merged_roles = dict(roles or {})
    notes: dict[str, dict] = {}
    for region, polymesh in regions:
        patches, note = _region_surface(region, polymesh, skip=skip)
        if not patches:
            logger.info("bodyfit viewer: region %s produced no drawable patch", region)
            continue
        notes[region] = note
        for p in patches:
            bare = str(p.get("name") or "")
            p["name"] = f"{region}/{bare}"
            # THE ROLE FOLLOWS THE PREFIXED NAME. `roles` is keyed by the bare patch name the
            # manifest carries, and the viewer colours by the name it is given - so without this
            # every patch of every region would be drawn as the default role.
            if bare in merged_roles:
                merged_roles[p["name"]] = merged_roles[bare]
        raw.extend(patches)
    if not raw:
        return None
    # THE FINER REGION SETS THE SCALE, the same rule and the same reason as the conjugate viewer:
    # the coolant is the region the resolution was chosen for, so a size legend drawn off the
    # metal's coarse interior describes neither region's cells.
    stats = [n["cell_stats"] for n in notes.values() if n.get("cell_stats")]
    cell_stats = None
    if stats:
        cell_stats = {k: min(float(s[k]) for s in stats if s.get(k) is not None)
                      for k in ("p10", "typ") if any(s.get(k) is not None for s in stats)}
    resp = polymesh_response(raw, cell_stats or None, merged_roles, units)
    resp["regions"] = sorted(delivered)
    resp["interface_sides_skipped"] = list(skip)
    # WHERE EACH REGION'S SURFACE CAME FROM, per region, and NOT a claim that it is lossless.
    # `render/exact_surface` is what makes that claim and it is not called here; the index route
    # returns the boundary index's own cell statistics, which is a different fact. A payload that
    # said "exact" because it came from an index would be asserting something nothing measured -
    # and one region on the index with another on the parse is not one surface either way, which
    # is why this is a map and not a flag.
    resp["surface_source"] = notes
    return resp


def _region_surface(region: str, polymesh: Path, *, skip: tuple[str, ...]):
    """One region's boundary patches, by the index when there is one and the parse when there is
    not.

    `region` IS NOT PASSED TO `surface_from_index`. It prefixes the patch names there, and this
    function's caller does its own prefixing - passing both gives "fluid/fluid/domain_box", which
    is the trap its own docstring names.
    """
    from meshpipeline.render.index_surface import surface_from_index

    try:
        patches, stats = surface_from_index(polymesh, skip_names=skip)
        if patches:
            return patches, {"from": "boundary index", "cell_stats": stats}
    except Exception:                        # noqa: BLE001 - the parse is the fallback
        logger.info("bodyfit viewer: no usable boundary index for %s; parsing the polyMesh",
                    region, exc_info=True)
    # THE PARSE. `engines/polymesh_surface.boundary_surface` takes a polyMesh path and returns
    # its patches' triangles, and not one line of it is about which mesher wrote the file - which
    # is why it sits beside the bundles rather than inside one, and why reading it here is no
    # longer a reach into another engine. Cloning it would be a second reader of the same file
    # format, and the one that falls behind is the one that draws a mesh nobody delivered.
    from meshpipeline.engines.polymesh_surface import boundary_surface

    patches, stats = boundary_surface(polymesh, skip_names=skip)
    return patches, {"from": "polyMesh parse", "cell_stats": stats}


__all__ = ["bodyfit_viewer", "interface_sides_to_skip"]
