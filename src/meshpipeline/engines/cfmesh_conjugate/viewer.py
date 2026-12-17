# Responsibility: Draw the delivered conjugate case in the viewer - the coolant and the metal, each patch under its own region.
# Boundaries: presentation only. It reads the two region meshes and judges nothing.
# Collaborates with: engines/polymesh_surface.py (reads), render/viewer_pack.py (packs), application/viewer_payload.py (calls it through the spec).
from __future__ import annotations

import logging
import re
from pathlib import Path

from meshpipeline.engines.cfmesh_conjugate.conjugate import (
    SOLID_REGION,
)

logger = logging.getLogger(__name__)

#: What a poor-cell set is called in the viewer's part roster, and the patch type it wears. The
#: type is not an OpenFOAM patch type - there is no patch - it is what this surface IS, and the
#: roster shows it beside the regions so a reader can switch it on over either of them.
POOR_TYPE = "poorQuality"
#: A set past this many triangles is not drawn. The sets are the cells that FAILED a check, so on
#: a mesh worth delivering they are small by definition - 28,132 cells out of 102.6 million on the
#: first customer plate, 4 on a deliberately bad 4-cell test case. A set big enough to break the
#: budget is a mesh with nothing worth highlighting, because the highlight would be the mesh.
#:
#: WHERE THE FIGURE COMES FROM, because the paragraph above is an argument and not a measurement.
#: It is `skin_mesh.STAGE_MAX_TRIANGLES`, the budget the tessellated INPUT skin has used since it
#: was written, borrowed for a set it was never measured on. The measurements that DO exist are
#: in settings/viewer_limits: VRAM binds at about 92 B per drawn POLYGON, and 1,904,636 polygons
#: on one actor was verified in a real browser. Against those, this number is not wrong - it is
#: simply not the thing that was measured.
#:
#: AND IT IS NOT WHAT KEPT THE LARGEST DEFECT IN A DELIVERED MESH OFF THE SCREEN. Job
#: 79e1a3e4, the two-region cold plate, measured 2026-12-16: the coolant's concave cells are a
#: set of 1,339,131 cells whose own surface is 6,834,655 polygons over 6,937,667 points - 17.1x
#: this budget, 3.6x the whole-page polygon figure that was browser-verified, 628.8 MB of VRAM at
#: 92 B a polygon and 280.3 MiB of base64 on the wire for ONE overlay, against the ~24 MB the
#: whole delivered mesh packs to. No budget admits that, so the set is not drawn - but it is
#: NAMED, with its true size and the reason, in the part roster. See `_poor_rows`.
POOR_MAX_TRIANGLES = 400_000

#: A coupling is ONE surface with two sides - measured at 93,600 faces on each side of the unit
#: cell, and at 353,184 on each side of the chip-to-plate contact on the coupled plate - so only
#: one side is drawn: drawing both doubles the geometry for a view that is already on screen. The
#: solid's side is the one dropped, because the solid is also the region whose other patches are
#: the outside of the block and open hidden.
#:
#: DERIVED, NOT LISTED. A literal tuple went stale twice over: it named "solid_to_fluid" as a
#: string while every other name here comes from SOLID_REGION, so renaming a region turned the skip
#: off silently; and when a third region arrived it had to be extended by hand, which is how
#: `solid_to_chip` got added and the solid's side of an air coupling did not. With an air region
#: delivered that omission draws one surface twice - measured, air/air_to_solid 1,589,600 beside
#: solid/solid_to_air 1,589,463.
def _skip_for(delivered) -> tuple[str, ...]:
    """The solid's side of every coupling to another delivered region."""
    return tuple(f"{SOLID_REGION}_to_{r}" for r in delivered if r != SOLID_REGION)


def _triangles(patch: dict) -> int:
    """How many triangles this patch's poly stream fans to.

    COUNTED OFF THE STREAM, not assumed from the polygon count. The lossless merge emits 4-corner
    rectangles beside faces kept whole at 4 to 8 corners, and an n-gon fans to n - 2 - so
    `2 * polygons` is right only by accident and wrong on every mesh with a hanging node.
    """
    import numpy as np

    buf = patch.get("polys")
    if not buf:
        return 0
    vals = np.frombuffer(buf, dtype=np.uint32)
    at, total = 0, 0
    n = int(vals.size)
    while at < n:
        k = int(vals[at])
        total += max(k - 2, 0)
        at += k + 1
    return total


def _exact_total(notes: dict, raw: list[dict], triangles: int) -> dict:
    """One `exact` block for the whole payload, summed from the regions that produced it.

    `max_vertex_shift_m` is a MAXIMUM over regions and not a sum, and it is the figure that makes
    this block worth printing: an area ratio can hide a twist - it did, for one commit - and a
    displacement in metres cannot.
    """
    # THE PER-PATCH BLOCK IS KEYED OFF `raw`, NOT OFF THE NOTES. `exact_surface` is called without
    # `region=` because the prefixing happens in the caller's loop, so its own keys are bare -
    # `fluid_to_solid` where the payload says `fluid/fluid_to_solid`. viewer.js looks this up by
    # the drawn patch's name, so bare keys would miss on every patch and every one would silently
    # fall back to printing the DRAWN count as the mesh's own, which is the exact bug the merged
    # view's `facesOf` exists to prevent.
    delivered = sum(int(p.get("face_count") or 0) for p in raw)
    polys = sum(int(p.get("poly_count") or 0) for p in raw)
    per_patch = {}
    for p in raw:
        got = p.get("exact") or {}
        per_patch[str(p["name"])] = {
            "delivered_faces": int(p.get("face_count") or 0),
            "drawn_polygons": int(p.get("poly_count") or 0),
            "area_error": float(got.get("area_error") or 0.0),
            "max_vertex_shift_m": float(got.get("max_vertex_shift_m") or 0.0),
        }
    return {
        "delivered_faces": delivered,
        "drawn_polygons": polys,
        "drawn_triangles": triangles,
        "collapse": (delivered / polys) if polys else 0.0,
        "lossless": True,
        "how": "coplanar axis-aligned faces merged into the rectangles they already tile; "
               "adjacency by exact coordinate equality, no tolerance",
        "area_error": max((float(n.get("area_error") or 0.0) for n in notes.values()), default=0.0),
        "max_vertex_shift_m": max((float(n.get("max_vertex_shift_m") or 0.0)
                                   for n in notes.values()), default=0.0),
        "patches": per_patch,
    }


def _regions(ws: Path) -> list[tuple[str, Path]]:
    """This workspace's delivered regions, named, each with a readable boundary.

    `delivered_regions` returns one unnamed region on a single-region engine; there is nothing for
    this file to prefix in that case, so it is dropped rather than drawn as "/patch".
    """
    from meshpipeline.render.detail_window import delivered_regions

    return [(r, pm) for r, pm in delivered_regions(ws)
            if r and (pm / "boundary").is_file()]


def conjugate_viewer(workspace, *, roles: dict, units: str,
                     skip_names: tuple[str, ...] = ()) -> dict | None:
    """Both regions' boundaries as one payload, or None when no split mesh was written.

    EVERY PATCH UNDER ITS REGION, as "fluid/coolant_in" and "solid/ymin". Two reasons, and the
    first is correctness: both regions are cut from the same block, so both own a patch called
    `ymin` and both own one called `wall`. Drawn under their bare names one would silently
    replace the other in the viewer's part roster, and which one survived would depend on the
    order the directories happened to be read in.

    The second is that the region is the thing a reader of a conjugate mesh wants to pick apart:
    the question is always whether the coolant is where the coolant should be and the metal is
    everywhere else, and that is answered by isolating one of them.

    constant/polyMesh is NOT read. splitMeshRegions leaves the pre-split mesh in place at the
    root, carrying every patch with the two regions' face counts added together (ymin: 532 at the
    root, which is the fluid's 128 plus the solid's 404), so a viewer pointed there draws a mesh
    that was never delivered and shows no split at all.
    """
    from meshpipeline.engines.polymesh_surface import boundary_surface
    from meshpipeline.render.exact_surface import exact_surface
    from meshpipeline.render.index_surface import surface_from_index
    from meshpipeline.render.viewer_pack import polymesh_response

    ws = Path(workspace)
    raw: list[dict] = []
    merged_roles = dict(roles or {})
    stats: list[dict] = []
    #: per region, what the lossless merge did - or None for a region that fell back to a route
    #: that cannot report it. ONE region failing is enough to disqualify the claim for the whole
    #: payload: a surface that is exact on the coolant and clustered on the metal is not an exact
    #: surface, and saying so would be the merged view's own bug wearing better wording.
    exact_notes: dict[str, dict] = {}
    # EVERY DELIVERED REGION, not the fluid/solid pair. The coupled plate+chip case delivers
    # three - fluid, solid and chip - and a loop over the pair drops the chip, which is the body
    # the coupled case exists to model. `delivered_regions` also knows to leave out the pre-split
    # block at constant/polyMesh, which naming the regions skipped and a glob would pick up. It
    # sorts, so a two-region workspace still yields (fluid, solid) in the old order.
    regions = _regions(ws)
    delivered = {r for r, _pm in regions}
    for region, polymesh in regions:
        skip = tuple(skip_names) + _skip_for(delivered)
        try:
            # THE INDEX FIRST, BECAUSE THE PARSE DOES NOT SURVIVE THIS SIZE. `boundary_surface`
            # reads the whole polyMesh - the entire points file in one bytes object plus a
            # translated copy of it, then one Python list per boundary face - which `native.py`
            # prices at about 303 s for 13,181,685 faces behind a 2.7 GB points file. This plate's
            # coolant region is 31,184,373 boundary faces behind 246,049,422 internal ones and its
            # metal region 40,667,460 behind 711,609,849. `write_index` did that parse once in the
            # worker and wrote the answer down; `surface_from_index` slices it. Byte-identical
            # output, so this is a cost change and not a measurement change.
            #
            # NO `region=`. The prefixing is done below, on purpose, and passing it here as well
            # gives "fluid/fluid/coolant_in".
            #
            # THE LOSSLESS MERGE FIRST, because the budget below is a last resort and this is not
            # one. `exact_surface` merges only faces that already lay flat in the same plane, which
            # moves nothing: on the delivered plate it takes 19,599,615 faces to 1,360,201 polygons
            # with no vertex displaced at all. That is fewer triangles than `fit_to_budget`
            # produces AND it is the mesh rather than an approximation of it, so there is no trade
            # here to weigh - it is better input for the budget even when the budget still has to
            # run afterwards.
            try:
                patches, note = exact_surface(polymesh, skip_names=skip)
                cell_stats = note.get("cell_stats")
                exact_notes[region] = note
            except Exception as exc:  # noqa: BLE001 - anything at all falls back to the old route
                logger.info("conjugate viewer: %s could not be drawn exactly (%s), merging to "
                            "the budget instead", region, exc)
                patches, cell_stats = surface_from_index(polymesh, skip_names=skip)
        except Exception as exc:  # noqa: BLE001 - any trouble with the sidecar falls back
            logger.info("conjugate viewer: %s has no usable boundary index (%s), parsing the "
                        "polyMesh instead", region, exc)
            try:
                patches, cell_stats = boundary_surface(polymesh, skip_names=skip)
            except (OSError, ValueError):
                logger.warning("conjugate viewer: %s has no readable mesh", region, exc_info=True)
                continue
        for p in patches:
            bare = str(p["name"])
            p["name"] = f"{region}/{bare}"
            merged_roles[p["name"]] = (roles or {}).get(bare, p["type"])
            # THE METAL'S OUTSIDE WRAPS EVERYTHING. A cooled solid is a block with coolant inside
            # it, so the solid region's every patch except the coupling is a face of that block,
            # and a viewer that opens them shown draws six grey rectangles with the part of
            # interest sealed inside. `encloses_domain` is how an engine says this: render/
            # mesh_facts opens such a part HIDDEN and the viewer re-frames on what is left, which
            # on this engine is the coolant. Without it the first thing a reader sees of a
            # conjugate mesh is the one surface that tells them nothing.
            # THE METAL'S OUTSIDE IS WHATEVER IT DOES NOT SHARE WITH A DELIVERED BODY. An
            # earlier version of this exempted every `solid_to_*` patch, on the reasoning that a
            # coupling is not a face of the block - which is false when the other side is the
            # AMBIENT. `solid_to_air` IS the outside face of the block, and exempting it left the
            # coupled mesh with no enclosing patch at all: its one drawn solid patch,
            # solid_to_air at 1,589,463 faces, opened VISIBLE and sealed the chip and the coolant
            # inside an opaque grey shell. So the test is the delivered set, not the patch name:
            # the air is ambient and never delivered, the fluid and the chip are bodies.
            # The chip region encloses nothing either way - it is a body INSIDE the metal, and
            # hiding it by default would hide the thing being cooled.
            other = bare[len(region) + 4:] if bare.startswith(region + "_to_") else None
            if region == SOLID_REGION and (other is None or other not in delivered):
                p["encloses_domain"] = True
        raw += patches
        if cell_stats:
            stats.append(cell_stats)
    if not raw:
        return None

    # THE FINER OF THE TWO REGIONS sets the scale. The viewer uses these to pick a size legend,
    # and the coolant is both the finer region and the one the resolution was chosen for, so a
    # legend drawn off the metal's coarse interior would describe neither region's cells.
    cell_stats = None
    if stats:
        cell_stats = {k: min(float(s[k]) for s in stats if s.get(k) is not None)
                      for k in ("p10", "typ") if any(s.get(k) is not None for s in stats)}
    # WHAT A BROWSER CAN ACTUALLY CARRY. Packed whole, the first real customer cold plate's
    # coolant side is 13,022,400 faces: 416.8 MB raw, 555.8 MB of base64, measured on the
    # delivered workspace on 2026-10-28. That is past the 512 MiB `sandbox.safe_extract` puts on a
    # workspace archive before a browser has been asked to parse a byte of it, and 32x the
    # 400,000-triangle budget the INPUT skin path has considered browser-safe all along. The
    # delivered path had no budget of any kind. `fit_to_budget` merges cells FOR DRAWING and
    # returns the record that says so; nothing about the mesh on disk changes.
    from meshpipeline.render.polymesh_budget import DRAWN_MAX_TRIANGLES, fit_to_budget

    # WHEN THE LOSSLESS MERGE IS ENOUGH ON ITS OWN, the budget must not run. Every region has to
    # have taken that route for the claim to hold, and the whole thing has to fit - a payload that
    # is exact on two regions and clustered on the third is not an exact payload.
    exact_note = None
    if len(exact_notes) == len(regions) and exact_notes:
        tris = sum(_triangles(p) for p in raw)
        if tris <= DRAWN_MAX_TRIANGLES:
            exact_note = _exact_total(exact_notes, raw, tris)
            # `face_count` IS THE DRAWN COUNT IN A SERVED PAYLOAD - the convention `fit_to_budget`
            # sets on line 186 and that viewer.js reads three ways (the quality ramp applies only
            # when a value array is this long, the whole-screen edge budget is sized from it, and
            # the parts roster prints it). Skipping the budget means nothing else sets it, so it
            # is set here. The mesh's own count is NOT smuggled onto the patch beside it -
            # `polymesh_response` builds each patch dict explicitly and would drop it anyway. It
            # lives in `exact.patches[name].delivered_faces`, which is where `reduced` keeps its
            # copy and where viewer.js already looks.
            for p in raw:
                p["face_count"] = int(p.get("poly_count") or p.get("face_count") or 0)
            logger.info("conjugate viewer: drawn exactly, %s faces as %s polygons (%s triangles, "
                        "budget %s)", format(exact_note["delivered_faces"], ","),
                        format(exact_note["drawn_polygons"], ","), format(tris, ","),
                        format(DRAWN_MAX_TRIANGLES, ","))
        else:
            logger.info("conjugate viewer: the exact surface is %s triangles against a budget of "
                        "%s, so it is merged further", format(tris, ","),
                        format(DRAWN_MAX_TRIANGLES, ","))
    raw, reduced = ([p for p in raw], None) if exact_note else fit_to_budget(raw)

    # THE POOR CELLS GO IN AFTER THE BUDGET, deliberately, so they are never merged. Corintis
    # asked for a "highlight of poor-quality cells" (2026-10-29) and the two mechanisms that
    # could have answered it both stop before the mesh they asked about: the per-face heatmap is
    # dropped once cells are merged for drawing (a colour on a merged face was measured on none
    # of the faces it stands for), and the measurement behind it refuses a mesh past
    # face_quality.MAX_FACES_FOR_FIELDS - 40 M faces, against this plate's 200 M. The sets are
    # the one answer that holds at any size: OpenFOAM wrote them in the container, on the mesh
    # itself, and a few thousand faces draw exactly whatever the rest of the mesh had to give up.
    # AND THE SETS THAT CANNOT BE DRAWN TRAVEL BESIDE THEM. A set too big for any budget is still
    # the mesh's largest quality finding - on job 79e1a3e4 it is 1,339,131 concave cells in the
    # coolant, more than six times every other set on the plate put together - so it is carried as
    # a record and listed in the roster with its true size. Dropping it left a reader a panel of
    # twelve sets with no way to tell that a thirteenth existed.
    drawable, poor_omitted = _poor_rows(ws)
    raw += _poor_surfaces(ws, rows=drawable, omitted=poor_omitted)

    resp = polymesh_response(raw, cell_stats or None, merged_roles, units, reduced=reduced,
                             exact=exact_note)
    if resp:
        if poor_omitted:
            resp["poor_omitted"] = poor_omitted
        # THE COLOURS ARE PER FACE AND THE HOTSPOTS ARE NOT, and that is the whole difference.
        # Once cells have been merged for drawing, one drawn face stands for several delivered
        # ones and a colour on it was measured on none of them - so the arrays go. A hotspot is a
        # place and a number, measured on the faces the mesher wrote, and merging the drawing
        # does not move it or change it. This used to skip BOTH on a reduced mesh, which is the
        # mesh a reader most needs told where to look.
        # COLOURS ONLY WHERE A COLOUR WAS MEASURED ON THE THING IT IS ON. `_paint`'s arrays are
        # one value per DELIVERED face; after either kind of merge the drawn polygons are fewer,
        # so those arrays describe a surface that is not on screen. viewer.js drops an array whose
        # length does not match the polygon count - silently, by design - so passing them would
        # not paint anything wrong, it would simply paint nothing while looking as though it had.
        _paint(resp, ws, colours=not (reduced or exact_note))
        if exact_note:
            # The exact route CAN carry colours, which the budget route never could: it knows
            # exactly which delivered faces went into each polygon, so it summarises them instead
            # of guessing. See `_attach_exact_colours` for what that summary is and is not.
            _attach_exact_colours(resp, raw)
    return resp


#: HOW MANY POLYGONS A SET'S FILE SAYS IT HOLDS, out of the `<Piece>` tag on line 5 of it - so how
#: big a set is can be known for a 4 KB read instead of a parse. Measured on job 79e1a3e4's
#: 293,946,010-byte coolant set, in the worker image: the header read is 0.0003 s, `pyvista.read`
#: of the same file is 1.29 s and 219 MB of resident memory, and the two numpy copies the surface
#: is built from are another 210.2 MB thrown straight away. That read is what this pattern skips.
#:
#: IT MATCHES THE ATTRIBUTE, NOT A PAIR OF THEM, because the two writers that produce these files
#: do not agree on the order. OpenFOAM's own writer puts the counts side by side in single quotes
#: - `<Piece NumberOfPoints='6937667' NumberOfPolys='6834655'>` on the real set - and VTK's puts
#: three other counts between them in double quotes: `<Piece NumberOfPoints="18" NumberOfVerts="0"
#: NumberOfLines="0" NumberOfStrips="0" NumberOfPolys="16">`. A pattern written against the first
#: shape alone read every pyvista-written file as unreadable, which is every file any test makes.
_PIECE_POLYS = re.compile(rb"""<Piece\b[^>]*?NumberOfPolys=['"](\d+)['"]""", re.S)


def _header_polys(path: Path) -> int | None:
    """How many polygons this set's file says it holds, or None when the file cannot say.

    A legacy `.vtk` set carries no such tag, and neither does a truncated or unreadable one, so
    None means "ask the reader" and never "it is small": `_poor_surfaces` keeps the same test
    against the parsed mesh as a backstop.
    """
    try:
        with path.open("rb") as fh:
            head = fh.read(4096)
    except OSError:
        return None
    m = _PIECE_POLYS.search(head)
    return int(m.group(1)) if m else None


#: WHAT EACH SET COUNTS, and the manifest key that holds the TRUE number of them. The file is a
#: SURFACE - the boundary of the cells that failed - so its own polygon count is not the size of
#: the set: the coolant's 1,339,131 concave cells come out as 6,834,655 faces. Any number shown
#: beside an undrawn set has to be the member count, which only the manifest has.
#:
#: GREPPED, NOT GUESSED. Every key here is written per region by both paths that produce a
#: manifest for this engine - finalize.quality_of (the `rows.append` block) and native.py's
#: report serialiser - and read by render/mesh_facts as a published metric. A set whose count is
#: not published is listed with its surface size and no member count rather than with a number
#: nothing wrote.
_SET_MEMBERS: dict[str, tuple[str, str]] = {
    "concaveCells": ("cells", "concave_cells"),
    "underdeterminedCells": ("cells", "small_determinant_cells"),
    "skewFaces": ("faces", "skew_faces"),
    "lowWeightFaces": ("faces", "low_weight_faces"),
    "lowVolRatioFaces": ("faces", "low_vol_ratio_faces"),
    "lowQualityTetFaces": ("faces", "low_quality_tet_faces"),
}


def _set_stem(stem: str) -> str:
    """The set's own name, with the rank prefix `collect_poor_sets` adds in parallel taken off."""
    head, _, tail = stem.partition("_")
    if tail and head.startswith("processor") and head[9:].isdigit():
        return tail
    return stem


def _true_members(man: dict, region: str, stem: str) -> tuple[str, int] | None:
    """(what the set counts, how many there are) from the delivered manifest, or None."""
    counts = _SET_MEMBERS.get(_set_stem(stem))
    if not counts:
        return None
    what, key = counts
    q = man.get("quality") if isinstance(man.get("quality"), dict) else {}
    for row in (q.get("regions") or ()):
        if isinstance(row, dict) and str(row.get("name") or "") == region:
            v = row.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return what, int(v)
    return None


def _poor_rows(ws: Path) -> tuple[list[dict], list[dict]]:
    """Which poor-cell sets are drawable and which are not, decided off the FILE HEADER.

    THE DECISION MOVED IN FRONT OF THE READ. It used to be made on the parsed mesh, after
    `pyvista.read` and after both numpy copies - so the one set that could not be drawn was the
    one the renderer paid the most to look at: 1.51 s and 728 MB of peak RSS on job 79e1a3e4,
    all of it discarded (measured in the worker image, 2026-12-16).

    THE SECOND RETURN IS THE POINT. An undrawn set used to be a log line and nothing else: the
    payload carried 12 of this plate's 13 sets and the roster listed 12, so the single largest
    quality finding in the delivered mesh - 1,339,131 concave cells in the coolant, against
    82,041 low-weight faces and 71,529 under-determined cells that both drew - was the only one a
    reader could not see and the only one the panel did not mention. These rows carry the set's
    name, its TRUE member count from the manifest, the size of the surface that could not be
    drawn, and why, so `render.mesh_facts.parts` can list it beside the twelve that drew.

    THOSE TWO COMPARISONS ARE MEMBER COUNTS, and that sentence said 205,214 until it was checked
    against the thing it is about. 205,214 is the POLYGON count in
    `poor_cells/fluid/underdeterminedCells.vtp`'s own header; checkMesh's log for the same run
    says "Writing 71529 under-determined cells to set underdeterminedCells" and the manifest
    carries 71,529 under `small_determinant_cells`. Publishing the first as a count of bad cells
    is the exact error the rest of this function exists to prevent, so it is worth saying that
    this docstring made it: a set's file is its BOUNDARY, and nothing about it is a member count.
    """
    import json

    from meshpipeline.engines.cfmesh_conjugate.foam_exec import poor_sets

    man: dict = {}
    drawable: list[dict] = []
    omitted: list[dict] = []
    for row in poor_sets(ws):
        path = ws / str(row.get("path") or "")
        polys = _header_polys(path)
        if polys is None or polys <= POOR_MAX_TRIANGLES:
            drawable.append(row)
            continue
        if not man:
            try:
                man = json.loads((ws / "mesh_manifest.json").read_text())
            except Exception:              # noqa: BLE001 - a missing count is said as missing
                man = {"quality": {}}
        region, stem = path.parent.name, str(row.get("name") or path.stem)
        rec: dict = {"name": f"{region}/{stem}", "region": region, "set": _set_stem(stem),
                     "surface_faces": int(polys), "bytes": int(row.get("bytes") or 0)}
        members = _true_members(man, region, stem)
        if members:
            rec["counts"], rec["members"] = members
        # AND THE SENTENCE MAY ONLY CLAIM A COUNT WHEN THERE IS ONE. Both halves ended
        # "so this set is counted and not drawn", which is true of the plate's concave cells and
        # FALSE of every set the manifest publishes no count for - 10 of foam_exec.POOR_SETS' 16,
        # `nonOrthoFaces` among them, which is the set most likely to be the one over the budget
        # on a mesh that failed the non-orthogonality check. Nothing counts those: `_true_members`
        # returns None, no `members` key is set, and the roster chip beside the row is blank. A
        # row that says it was counted and shows no number is the reader's problem, not a fact.
        # "more members than the manifest records" read as a comparison against a number the
        # manifest has, too, where the truth is that it has none.
        reason_tail = (f"their surface is {polys:,} polygons, past the {POOR_MAX_TRIANGLES:,} a "
                       "highlight may draw, so this set is ")
        if members:
            size = f"{rec['members']:,} {rec['counts']}"
            rec["reason"] = f"{size}: {reason_tail}counted and not drawn"
        else:
            size = "no published count of its members"
            rec["reason"] = (f"{reason_tail}not drawn, and the manifest publishes no count of "
                             "its members to show in the picture's place")
        omitted.append(rec)
        logger.info("conjugate viewer: %s is %s polygons by its own header, past %s - not drawn, "
                    "listed as %s", rec["name"], format(polys, ","),
                    format(POOR_MAX_TRIANGLES, ","), size)
    return drawable, omitted


def _poor_surfaces(ws: Path, rows: list[dict] | None = None,
                   omitted: list[dict] | None = None) -> list[dict]:
    """Every poor-cell set checkMesh kept, as its own drawable surface.

    `checkMesh -writeSets vtk` writes one file per set it filled, at
    postProcessing/constant/<set>/<set>.vtp, and the engine's foam_exec.collect_poor_sets moves
    them under poor_cells/<region>/ so a later region's run cannot pick them up again. Measured in
    the mesh image on a 4-cell mesh of aspect ratio 2500: "Writing 4 cells with high aspect ratio
    to set highAspectRatioCells", then one .vtp of 18 points and 16 polys - already a SURFACE, the
    boundary of the cells that failed, which is the thing to draw.

    EMPTY ON A GOOD MESH, which is the common case and not a defect: a set holds the cells that
    failed a check, so a mesh that passes writes no files and this returns nothing.

    `rows` ARE THE DRAWABLE SETS AND NOTHING ELSE. `_poor_rows` sorts them by the file's own
    header before anything is parsed; called without them this asks it, so a caller that only
    wants the drawable half still gets it. The size test below stays as a backstop for a file
    whose header could not be read, and for one whose header is a lie.

    `omitted` IS APPENDED TO, when a caller passes the list `_poor_rows` gave it. That is how the
    backstop stays honest: a set dropped here would otherwise be a set the roster never mentions,
    which is the whole defect this pair of returns exists to end.
    """
    import numpy as np

    rows = _poor_rows(ws)[0] if rows is None else rows
    if not rows:
        return []
    try:
        import pyvista as pv
    except ImportError:                    # pragma: no cover - the worker has it; a probe may not
        logger.info("conjugate viewer: %d poor-cell set(s) kept but pyvista is absent", len(rows))
        return []
    out: list[dict] = []
    for row in rows:
        path = ws / str(row.get("path") or "")
        region = path.parent.name
        try:
            # ALREADY A SURFACE. `-writeSets` takes a surfaceFormat, so what lands is PolyData
            # (measured: NumberOfPoints='18' NumberOfPolys='16' on the 4-cell slab) and
            # extract_surface on PolyData is a pass that only asks pyvista which algorithm to
            # warn about. Anything else that ever lands here still gets converted.
            mesh = pv.read(path)
            if not isinstance(mesh, pv.PolyData):
                mesh = mesh.extract_surface()
            faces = np.asarray(mesh.faces, dtype=np.uint32)
            points = np.asarray(mesh.points, dtype=np.float32)
        except Exception:                  # noqa: BLE001 - a highlight never costs the view
            logger.warning("conjugate viewer: could not read the poor-cell set %s",
                           path.name, exc_info=True)
            continue
        if not mesh.n_cells or not mesh.n_points:
            continue
        if mesh.n_cells > POOR_MAX_TRIANGLES:
            # THE BACKSTOP, not the decision. `_poor_rows` has already made it off the header, so
            # reaching here means the file could not say how big it was - a legacy .vtk, or a
            # header that disagrees with its own contents. It is still said out loud: the count
            # here is the SURFACE's, which is not the set's member count, so the record carries it
            # under `surface_faces` where nothing can print it as one.
            stem = str(row.get("name") or path.stem)
            logger.info("conjugate viewer: %s/%s is %d faces, past %d - not drawn",
                        region, stem, mesh.n_cells, POOR_MAX_TRIANGLES)
            if omitted is not None:
                omitted.append({
                    "name": f"{region}/{stem}", "region": region, "set": _set_stem(stem),
                    "surface_faces": int(mesh.n_cells), "bytes": int(row.get("bytes") or 0),
                    "reason": (f"its surface is {mesh.n_cells:,} polygons, past the "
                               f"{POOR_MAX_TRIANGLES:,} a highlight may draw, so this set is not "
                               "drawn; its file does not state how many members it holds")})
            continue
        out.append({
            # the set's own name, under its region, so the two regions' sets stay apart exactly
            # as their patches do
            "name": f"{region}/{row.get('name')}",
            "type": POOR_TYPE,
            "face_count": int(mesh.n_cells),
            "points": points.tobytes(),
            # [n, i0..i(n-1)] per face, which is pyvista's own face layout and the one
            # polymesh_surface writes
            "polys": faces.tobytes(),
        })
    if out:
        logger.info("conjugate viewer: %d poor-cell set(s) drawn - %s", len(out),
                    ", ".join(f"{d['name']} ({d['face_count']} faces)" for d in out))
    return out


def _attach_exact_colours(resp: dict, raw: list[dict]) -> None:
    """Per-DRAWN-POLYGON quality arrays, in the shape viewer.js already decodes.

    THE WHOLE PART GETS A HEATMAP FOR THE FIRST TIME. The budget route could never carry one: it
    clusters faces by position and has no record of which delivered faces ended up under a drawn
    one, so a colour on it was measured on none of them and `_paint` drops the arrays. The lossless
    merge knows exactly which faces each rectangle replaced, because the merge is what put them
    there, so it can summarise them.

    WHAT THE COLOUR IS, and it is not a face's value. A merged rectangle stands for up to 544,272
    delivered faces on this plate - the chip's flat top is one polygon - so it carries the WORST of
    them. That is an upper bound a reader can act on: red means there is a bad face in there. It is
    NOT "this is a bad face", and the probe says `worst of N` wherever N is more than one, because
    a 544,272-face polygon painted by its single worst cell would otherwise read as a ruined chip.
    `faces_per_polygon_b64` travels so the client can say that number.

    A face kept whole carries its own value, with N = 1, and on this plate that is about 8% of the
    boundary - so some of the heatmap is exact per face and the rest is bounded.

    Written in the keys `face_quality.quality_fields` uses, so the viewer's existing ramp, legend,
    hotspots and probe read it with no special case anywhere.
    """
    import base64

    import numpy as np

    qf = resp.get("quality_fields")
    if not isinstance(qf, dict) or not qf.get("metrics"):
        return
    keys = {"non_ortho": "non_ortho_b64", "skewness": "skewness_b64",
            "aspect_ratio": "aspect_ratio_b64"}
    out: dict = {}
    for p in raw:
        got = p.get("quality") or {}
        vals = got.get("values") or {}
        name = str(p.get("name") or "")
        n = int(p.get("poly_count") or 0)
        if not name or not n or not vals:
            continue
        row: dict = {}
        for metric, b64key in keys.items():
            v = (vals.get(metric) or {}).get("worst")
            if not v:
                continue
            # LENGTH IS THE CONTRACT. viewer.js drops an array that does not match the polygon
            # count rather than trusting it, because a misaligned field paints every face with its
            # neighbour's number. Check it here too, so a mismatch is a log line and not silence.
            if len(v) != n * 4:
                logger.warning("conjugate viewer: %s has %d bytes of %s for %d polygons, dropped",
                               name, len(v), metric, n)
                continue
            row[b64key] = base64.b64encode(v).decode("ascii")
        fp = p.get("faces_per_polygon")
        if row and fp and len(fp) == n * 4:
            row["faces_per_polygon_b64"] = base64.b64encode(
                np.frombuffer(fp, dtype=np.uint32).astype("<u4").tobytes()).decode("ascii")
        if row:
            out[name] = row
    if out:
        qf["patches"] = out
        qf["per_polygon"] = ("a merged polygon carries the WORST of the delivered faces it "
                             "replaced, and faces_per_polygon says how many that was; a face "
                             "kept whole carries its own value")
        logger.info("conjugate viewer: per-polygon colours on %d patch(es)", len(out))


def _paint(resp: dict, ws: Path, *, colours: bool = True) -> None:
    """The heatmap the viewer colours the boundary with, measured on BOTH regions' meshes.

    The bar it paints red is this engine's own non-orthogonality criterion, so the picture and the
    gate agree about what is bad.

    BOTH, because the metal is the worse region on a real part and it was never painted. This read
    the coolant alone, on the grounds that "the metal is mostly untouched background (1.21 degrees
    against the coolant's 27.99 on the unit cell), so painting the metal's numbers would show a
    flawless mesh either way". True of the unit cell. On the customer coupon the engine's own
    checkMesh says the opposite, in the same report:

        fluid   max non-ortho 15.82   avg 1.52   max skew 0.296   max aspect 1.61
        solid   max non-ortho 26.98   avg 2.03   max skew 0.514   max aspect 2.44

    The metal is worse on every one of those, and on the 336 M-cell plate it holds 27,932 of the
    28,132 poor cells. A reader who opens the heatmap and sees the coolant clean is being told the
    mesh is clean by the half of it that is.

    One response carries one `quality_fields`, so the two reads are merged: the per-patch arrays
    union (the names are region-prefixed, so nothing collides), the hotspots concatenate, and each
    metric keeps the WORSE max and the sum of what is over - the figure a reader wants from a
    two-region mesh is the two-region figure.
    """
    try:
        from meshpipeline.engines.openfoam_criteria import MAX_NON_ORTHO
        from meshpipeline.render.boundary_quality import attach_sidecar_quality
        from meshpipeline.render.face_quality import attach_quality_fields
        bar = MAX_NON_ORTHO.threshold
        if not isinstance(bar, (int, float)):
            return
        merged: dict = {}
        for region, polymesh in _regions(ws):
            # THE NAMES THIS VIEWER DRAWS ARE NOT THE NAMES ON DISK. Every patch here is written
            # "<region>/<patch>" so the two regions' identically named block faces cannot replace
            # one another in the roster; the polyMesh knows only the bare name. Handing the
            # prefixed names to the quality reader matched nothing, so it returned None and this
            # engine has never drawn a heatmap - silently, because a missing heatmap is swallowed
            # by design. The map is the correspondence, stated once.
            prefix = f"{region}/"
            # A POOR-CELL SET IS NOT A PATCH. It wears a region prefix so the two regions' sets
            # stay apart, but the polyMesh has never heard of it and there is nothing to colour:
            # it already IS the highlight.
            mine = [q for q in (resp.get("patches") or [])
                    if isinstance(q, dict) and str(q.get("name", "")).startswith(prefix)
                    and q.get("type") != POOR_TYPE]
            if not mine:
                continue
            alias = {str(q["name"]): str(q["name"])[len(prefix):] for q in mine}
            # ONLY THIS REGION'S PATCHES GO IN. The other region's names would travel unaliased
            # and be looked for, by their prefixed names, in a polyMesh that has never heard of
            # them - harmless, but it asks a reader of this code to work that out.
            one: dict = {"patches": mine}
            attach_quality_fields(one, polymesh, non_ortho_limit=float(bar), patch_of=alias)
            # AND WHEN THE MESH IS TOO BIG TO MEASURE AGAIN, read what checkMesh measured.
            # `face_quality` re-derives all three metrics from the whole polyMesh and refuses
            # past MAX_FACES_FOR_FIELDS, 40 M faces - which this plate's coolant region exceeds
            # by 237 M and its metal region by 712 M. Before this the refusal ended the heatmap:
            # no colours, no figures, no hotspots, and viewer.js gives up when it has neither
            # patches nor hotspots, so two of the six readings the customer asked for by name
            # went missing on exactly the meshes that need them. checkMesh had already written
            # the numbers down and nothing read them.
            attach_sidecar_quality(one, polymesh, non_ortho_limit=float(bar), patch_of=alias)
            _merge_quality(merged, one.get("quality_fields"))
        if not merged:
            return
        if not colours:
            # The measurement still runs - it is bounded by face_quality.MAX_FACES_FOR_FIELDS,
            # which refuses a mesh past 40 M faces on its own - and what survives is the figures
            # and the places. `metrics` is the mesh describing itself and `hotspots` are where its
            # worst cells are; only the per-patch arrays depended on the drawn faces being the
            # delivered ones.
            merged.pop("patches", None)
            logger.info("conjugate viewer: cells were merged for drawing, so the heatmap is the "
                        "figures and %d hotspot(s) without the per-face colours",
                        len(merged.get("hotspots") or []))
        resp["quality_fields"] = merged
    except Exception:                      # noqa: BLE001 - a heatmap never costs the view
        logger.warning("conjugate viewer: no quality heatmap (non-fatal)", exc_info=True)


#: Per metric, how the two regions' figures become one. `limit` is the same bar on both sides, so
#: it is taken as it comes; `floor` and `scale_to` span the viewer's colours and have to cover
#: both.
_WORSE = ("max", "scale_to")
#: And the one that goes the other way. `min` under the `_WORSE` rule would report the BETTER of
#: the two regions as the mesh's smallest value, which is the opposite of what the word says.
_BETTER = ("min",)
_SUMMED = ("n_over", "n_faces")
#: Weighted by face count, because the regions differ in size - 16.6 M coolant faces against
#: 18.1 M metal ones on the delivered plate - and the straight average of two means is a number no
#: face in either region has. The weight has to be read BEFORE `_SUMMED` adds to it.
_WEIGHTED = ("mean",)

#: Keys that are carried from the first region and must not be, because every region writes one.
#: `regions` is the per-region distribution block; merging it is a dict update, since a region
#: name appears once.
_PER_REGION = ("regions",)


def _merge_quality(into: dict, one: dict | None) -> None:
    """Fold one region's quality fields into the response's, in place."""
    if not isinstance(one, dict):
        return
    if not into:
        into.update({k: v for k, v in one.items()
                     if k not in ("patches", "hotspots", "metrics") + _PER_REGION})
        into["patches"] = dict(one.get("patches") or {})
        into["hotspots"] = list(one.get("hotspots") or [])
        into["metrics"] = {k: dict(v) for k, v in (one.get("metrics") or {}).items()
                           if isinstance(v, dict)}
        into["regions"] = dict(one.get("regions") or {})
        return
    into["patches"].update(one.get("patches") or {})
    into["hotspots"].extend(one.get("hotspots") or [])
    # EVERY REGION'S OWN BLOCK, not the first one's. The seed above used to take any key it did not
    # know by name from region one and then never revisit it, so a distribution published per
    # region would have shown the coolant's numbers under a heading naming all three.
    into.setdefault("regions", {}).update(one.get("regions") or {})
    for name, m in (one.get("metrics") or {}).items():
        if not isinstance(m, dict):
            continue
        have = into["metrics"].get(name)
        if not isinstance(have, dict):
            into["metrics"][name] = dict(m)
            continue
        for k in _WORSE:
            if k in m:
                have[k] = max(float(have.get(k) or 0.0), float(m[k]))
        for k in _BETTER:
            if k in m:
                here = have.get(k)
                have[k] = float(m[k]) if here is None else min(float(here), float(m[k]))
        for k in _WEIGHTED:
            # Read the counts before `_SUMMED` folds this region's into the running total.
            if k in m:
                w_have = float(have.get("n_faces") or 0.0)
                w_one = float(m.get("n_faces") or 0.0)
                if w_have + w_one > 0:
                    have[k] = ((float(have.get(k) or 0.0) * w_have
                                + float(m[k]) * w_one) / (w_have + w_one))
        for k in _SUMMED:
            if k in m:
                have[k] = int(have.get(k) or 0) + int(m[k])


__all__ = ["conjugate_viewer"]
