# Responsibility: WRAP-6 - the plain sentences about a wrap: what a delivered wrapped mesh says (with that part's own
# numbers) and what a refusal says (why, and what to do).
# Owns: the wording; never silent about wrapping (the founder's rule).
# Boundaries: words from a record; it measures nothing and decides nothing.
# Collaborates with: cad/alpha_wrap/stage.py (the record), engines/bodyfit/driver.py (says them).
"""WRAP-6: NEVER SILENT ABOUT WRAPPING.

Every delivered mesh built on a wrapped wall says so with its own numbers: how far the wall sits from the file (95% of
it, and the worst), the gap size the wrap sealed, how much sharp edges are rounded, and how many small spots lost their
layers. A refused wrap says why and what to do."""
from __future__ import annotations

from collections.abc import Mapping

RULE = "WRAP-6"
#: SAME FILE IN, SAME MESH OUT: every step of the wrapped path is bounded by a count or by a prediction from sizes; a
#: clock is only a backstop. When one fires, the result says so - never silent. WALL-tmp21 (5 Dec): the words never
#: send the user to repair a file that has nothing wrong with it, nor to another machine
CLOCK_REFUSED = "this run was slower than planned and its time ran out, not because of anything in your file"
CLOCK_CUT = "This run was slower than planned, so at {where} it took the next coarser planned step."


def _mm(x) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "an unmeasured distance"
    if v >= 100:
        return f"{v:.0f} mm"
    if v >= 10:
        return f"{v:.1f} mm"
    if v >= 0.01:
        return f"{v:.2g} mm"
    return "under 0.01 mm"


def _cells(n) -> str:
    v = max(0.0, float(n or 0.0))
    if v >= 10e6:
        return f"{v / 1e6:.0f} million"
    if v >= 1e6:
        return f"{v / 1e6:.1f} million"
    return f"{int(round(v, -3)):,}"


def count_cap_words(cc: Mapping) -> str:
    """WALL-tmp34: the wall held to the counts (cells built without asking, the machine's memory), in plain words: the
    triangles it has and the cells a mesh that fully follows the part's edges would need. '' when no cap bound."""
    if not isinstance(cc, Mapping) or not cc.get("bound"):
        return ""
    n = int(cc.get("triangles") or 0)
    need = cc.get("asked_cells")
    if need is None:
        need = float(cc.get("asked") or 0) * float(cc.get("cells_per_triangle") or 0) + float(cc.get("cubes") or 0)
    more = ""
    if cc.get("ceiling") and float(need) > float(cc["ceiling"]):
        more = f", more than the {_cells(cc['ceiling'])} built without asking"
    return (f"The wall follows the edges with {n:,} triangles; fully following them would need about "
            f"{_cells(need)} cells{more}: ask for it if wanted.")


def why_wrapped(reason: str) -> str:
    return {
        "not_closed": "it is not one closed solid (it has loose faces or open edges)",
        "stl": "it is a triangle file whose surface is not one closed skin",
        # LAD-cfd-tmp15 (cad/alpha_wrap/direct): a clean triangle file whose own re-mesh did not finish
        "stl_direct": "its own triangles could not be re-meshed into a clean wall",
        "folded": "faces of it lie flat on each other or pieces of it touch along a line",
        "crossing": "faces of it cross each other",
        # LAD-cfd-tmp6 (engines/bodyfit/bodyfit_mesh.join_solids, _mesh_wall_or_mend)
        "join": "its separate solids could not be joined into one body as drawn",
        "faces": "some of its faces could not be meshed as drawn (their edges do not close)",
        # WALL-tmp1 (engines/bodyfit/runner._surface_or_heal): the surface step stopped making progress on its faces
        # (its progress watch - INT-tmp48: never a time share), or stopped on the file
        "wall_slow": "the step that meshes its faces as drawn stopped making progress",
        "wall_died": "the surface step stopped on its faces as drawn",
    }.get(str(reason or ""), "it is not one clean closed solid")


def delivered_words(rec: Mapping, *, bare_spots: int | None = None, bare_share: float | None = None) -> str:
    """The sentence a delivered wrapped mesh carries (rec: the wrap stage's record)."""
    d = rec.get("distances") or {}
    n = int(rec.get("wall_pieces") or 1)
    skins = "one closed skin" if n <= 1 else f"{n} closed skins, one over each separate part of it,"
    if rec.get("reason_words"):
        # WALL-tmp30: the faces that sent the part to the wrap, named (count, size, where)
        parts = [f"{str(rec['reason_words']).rstrip('.')}: the mesh was built on {skins} laid over it."]
    else:
        parts = [f"Your file could not be meshed as drawn because {why_wrapped(str(rec.get('reason') or ''))}, so the "
                 f"mesh was built on a wrapped surface: {skins} laid over it."]
    if d.get("wall_to_file_p95_mm") is not None:
        parts.append(f"The mesh's wall sits within {_mm(d.get('wall_to_file_p95_mm'))} of your file over 95% of it, "
                     f"{_mm(d.get('wall_to_file_max_mm'))} at the worst point.")
    if d.get("file_to_wall_p95_mm") is not None:
        parts.append(f"Your file's wetted surface lies within {_mm(d.get('file_to_wall_p95_mm'))} of the wall over 95% "
                     f"of it, {_mm(d.get('file_to_wall_max_mm'))} at the worst point.")
    from meshpipeline.cad.alpha_wrap.project import bridged_words
    bw = bridged_words((rec.get("projection") or {}).get("bridged") if isinstance(rec.get("projection"), Mapping)
                       else None)
    if bw:
        # WALL-tmp24: seams narrower than a wall cell bridged over
        parts.append(bw)
    seal = rec.get("sealed_gap_mm")
    sh = rec.get("sheets")
    if isinstance(sh, Mapping) and sh.get("words"):
        # WALL-tmp32: the sheets' thickness, once, with the number
        parts.append(str(sh["words"]))
        seal = None
    elif isinstance(sh, Mapping) and sh.get("thickness_mm"):
        # WALL-tmp20: open sheets wrapped on both sides, nothing sealed
        parts.append(f"Your file is open surfaces with no thickness, so the wall wraps each one on both sides (about "
                     f"{_mm(sh.get('thickness_mm'))} thick): the flow sees both faces of every panel and stiffener, "
                     "and the spaces between them stay open to it.")
        seal = None
    if seal:
        parts.append(f"Gaps and openings narrower than about {_mm(seal)} were sealed over.")
        # LAD-cfd-tmp16: the smallest gap that closes the part, or why it was not tried smaller
        from meshpipeline.cad.alpha_wrap.wrap import gap_words
        said = gap_words(rec.get("gap") or {})
        if said:
            parts.append(said)
    mend = rec.get("mend")
    if isinstance(mend, Mapping) and mend.get("words"):
        # WALL-tmp5: where the wall would have crossed itself, mended there only
        parts.append(str(mend["words"]))
    loc = rec.get("local")
    if isinstance(loc, Mapping) and loc.get("words"):
        # WALL-tmp16: where it still would have, re-made there only
        parts.append(str(loc["words"]))
    co = rec.get("corners")
    if isinstance(co, Mapping) and int(co.get("moved") or 0) > 0:
        # WALL-tmp22: inside corners put back sharp
        parts.append(f"{int(co['moved']):,} points of the wall were set onto your part's inside corners (where one "
                     "face meets another, such as a fin's root), so those corners are sharp rather than rounded off.")
    gr = rec.get("graft")
    if isinstance(gr, Mapping) and gr.get("passes") and gr.get("words"):
        # WALL-tmp19: the sharp edges kept but for a few spots, where the plain wall was stitched in
        parts.append(str(gr["words"]))
    rc = rec.get("reclose")
    if isinstance(rc, Mapping) and rc.get("mended") and rc.get("words"):
        # WALL-join2: the wall cut out and closed again round its last crossings, placed
        parts.append(str(rc["words"]))
    fh = rec.get("folds_handed_on")
    if isinstance(fh, Mapping) and fh.get("words"):
        # WALL-join1: flat folds or needles handed on to the fill's mend, placed
        parts.append(str(fh["words"]))
    enc = rec.get("enclosed")
    if isinstance(enc, Mapping) and enc.get("words"):
        # WALL-tmp12: pieces inside the body, out of the flow's reach, left out
        parts.append(str(enc["words"]))
    behind =float((rec.get("wetted") or {}).get("behind_sealed_share") or 0.0)
    if behind >= 0.001:
        parts.append(f"{100.0 * behind:.2g}% of your file's outside surface lies behind such sealed openings and is "
                     "not part of the mesh's wall.")
    rm = rec.get("remesh") or {}
    feats = rec.get("features") or {}
    ww = rec.get("wrapped_wall")
    if isinstance(ww, Mapping):
        # WALL-tmp23: under the laid skin - the wrapped surface itself
        why = ("There was no time left in this run to lay the wall exactly onto your part" if ww.get("for_time") else
               "The wall could not be laid exactly onto your part without crossing itself")
        parts.append(f"{why}, so it is the wrapped surface itself: about {_mm(ww.get('offset_mm'))} outside your part "
                     f"everywhere, its triangles less even than usual.")
    elif isinstance(rm, Mapping) and rm.get("raw_skin"):
        # WALL-tmp6, the last rung: the wrapped skin itself, not re-meshed
        parts.append("The wall is the wrapped surface as laid, without its final re-meshing pass (that pass did not "
                     "finish on this surface), so its triangles are less even than usual.")
    elif isinstance(feats, Mapping) and (feats.get("skipped_for_time") or feats.get("stopped_for_time")):
        # WALL-tmp21: no time left in the stage to trace them
        parts.append(f"The part's sharp edges were not traced on the wall within this run's time, so they are rounded "
                     f"by up to about {_mm(rec.get('alpha_mm'))}.")
    elif isinstance(feats, Mapping) and feats.get("dropped_for") == "remesh":
        # WALL-tmp6: made again without the traced sharp edges
        parts.append("The part's sharp edges could not be traced on the wall (the re-meshing with them did not "
                     "finish), so they are rounded.")
    lim = rm.get("budget_limited") if isinstance(rm, Mapping) else None
    aim = rm.get("first_pass_aimed") if isinstance(rm, Mapping) else None
    if isinstance(aim, Mapping) and aim.get("triangles"):
        # WALL-tmp7: the first pass was aimed at the time's target - said against the full-size estimate
        two: Mapping = lim if isinstance(lim, Mapping) and lim.get("triangles") else {}
        tf2 = two.get("time_fit")
        far = bool(tf2.get("far_coarser")) if isinstance(tf2, Mapping) else bool(aim.get("far_coarser"))
        last = two if two and not two.get("second_pass_failed") else aim
        lim = {"triangles": last.get("triangles"), "first_triangles": aim.get("estimate"),
               "wall_cell_p50_mm": last.get("wall_cell_p50_mm"), "time_fit": {"far_coarser": far},
               "second_pass_failed": bool(two.get("second_pass_failed")), "target": aim.get("target")}
    if isinstance(lim, Mapping) and lim.get("second_pass_failed"):
        # WALL-tmp6: the coarser second pass failed - the first pass's wall is kept
        parts.append(f"The wall kept its first re-meshing pass ({int(lim.get('triangles') or 0):,} triangles, more "
                     f"than the {int(lim.get('target') or 0):,} aimed at) because the coarser pass did not finish.")
    elif isinstance(lim, Mapping) and lim.get("triangles"):
        # WALL-tmp2: limited by the time this run has left for its layers and fill, not only by the usual wall target
        tf = lim.get("time_fit")
        fit: Mapping = tf if isinstance(tf, Mapping) else {}
        why = ("so its wall layers and fill fit the time and memory this run has" if fit else
               "to keep the run to a sensible time")
        much = (" This is much coarser than planned: small details of the part are smoothed over."
                if fit.get("far_coarser") else "")
        parts.append(f"The wrapped surface's detail was limited {why}: wall cells of about "
                     f"{_mm(lim.get('wall_cell_p50_mm'))} ({int(lim['triangles']):,} wall triangles instead of "
                     f"{int(lim.get('first_triangles') or 0):,}).{much} Ask for a finer mesh, or type a wall size, "
                     "to get more.")
    cc = rm.get("count_cap") if isinstance(rm, Mapping) else None
    if isinstance(cc, Mapping) and cc.get("bound"):
        # WALL-tmp34: the wall held to the counts, with the cells the full detail would need
        parts.append(str(cc.get("words") or count_cap_words(cc)))
    first = rec.get("first_size")
    wr = rec.get("wrap")
    if isinstance(wr, Mapping) and wr.get("coarser_for_time"):
        # WALL-tmp3: the wrap was too slow at its first size on this machine and went coarser on the clock
        parts.append(f"The wrap was made coarser, closing gaps up to about {_mm(rec.get('sealed_gap_mm'))}, so it "
                     "finished in the time this run has.")
    elif isinstance(first, Mapping) and float(first.get("coarser") or 1.0) > 1.0:
        # WALL-tmp3: the wrap itself started coarser so it finishes in its time
        parts.append(f"The wrap closed gaps up to about {_mm(2.0 * float(first.get('alpha_mm') or 0.0))} instead of "
                     f"{_mm(2.0 * float(first.get('alpha_first_mm') or 0.0))}, so it finishes in the time this run has.")
    if d.get("sharp_edges_p95_mm") is not None:
        parts.append(f"Sharp edges are rounded by up to {_mm(d.get('sharp_edges_p95_mm'))} (95% of their length), "
                     f"{_mm(d.get('sharp_edges_max_mm'))} at the most.")
    if bare_spots:
        share = f" ({100.0 * float(bare_share):.2g}% of the wall)" if bare_share else ""
        parts.append(f"{int(bare_spots)} small spot{'s' if int(bare_spots) != 1 else ''}{share} lost "
                     f"{'their' if int(bare_spots) != 1 else 'its'} wall layers so every cell checks out.")
    elif bare_spots == 0:
        parts.append("No spot of the wall lost its layers.")
    cuts = [str(c) for c in (rec.get("clock_cuts") or []) if str(c).strip()]
    if cuts:
        parts.append(CLOCK_CUT.format(where=", ".join(dict.fromkeys(cuts))))
    # WATCH-1: a wrap size the progress watch found stalled or crawling, left for the next coarser one
    parts += [str(w) for w in (rec.get("watch_words") or []) if str(w).strip()]
    if str(rec.get("reason") or "") not in NOTHING_TO_REPAIR:
        parts.append("For a mesh on your exact surface, repair the CAD into one closed solid and run it again.")
    return " ".join(parts)


#: WALL-tmp21: reasons that are no fault of the file (its faces were slow to mesh as drawn, or a clean triangle file's
#: own re-mesh did not finish) - no repair asked for
NOTHING_TO_REPAIR = ("wall_slow", "stl_direct")


def refused_words(why: str, *, by_clock: bool = False) -> str:
    """The sentence when the wrap cannot make a wall of the file (`by_clock`: a time limit stopped it, not the file)."""
    w = str(why or "").strip().rstrip(".")
    if by_clock:
        # WALL-tmp21: nothing in the file is wrong - no repair asked for, no other machine named
        return (f"The wrapped wall for the hex core mesher was not finished: {CLOCK_REFUSED}. The other meshers try "
                "the file as drawn.")
    return (f"The file could not be wrapped into a wall for the hex core mesher: {w}. "
            "Repair the CAD so it is one closed solid (or upload the closed solid), then run it again; meanwhile the "
            "other meshers try the file as drawn.")


# ------------------------------------------------------------------------------- WRAP-8: the inside wrap's words ----
RULE_INSIDE = "WRAP-8"


def _at(p) -> str:
    try:
        x, y, z = (float(v) for v in p)
    except (TypeError, ValueError):
        return ""
    return f" at about ({x:.1f}, {y:.1f}, {z:.1f}) mm"


def _cap(name) -> str:
    n = str(name or "the inlet")
    return n[:1].upper() + n[1:]


def _names(names) -> str:
    n = [str(x) for x in names or []]
    return n[0] if len(n) == 1 else ", ".join(n[:-1]) + " and " + n[-1] if n else "the other openings"


def inside_refused_words(code: str, **kw) -> str:
    """WRAP-8: why the inside wrap could not build the fluid's wall, in plain words, and what to do - with the place
    (millimetres, the file's frame) and the size where it is known. A refusal the user (or the CAD) has to settle says
    what to change; one of ours says only that this way did not work."""
    if code == "leak":
        w = kw.get("width_mm")
        size = f", about {_mm(w)} wide" if w else ""
        if kw.get("lid"):
            return (f"The fluid gets out past the lid on {kw['lid']}{_at(kw.get('at'))}{size}: the opening's rim "
                    f"does not lie in one plane with it, or the opening is not where it is marked. Check where "
                    f"{kw['lid']} is marked on the picture, then run again.")
        return (f"The fluid inside your part gets out through a hole that is not marked as an opening"
                f"{_at(kw.get('at'))}{size}. Mark that hole on the picture as an opening, or as not an opening to "
                "close it, then run again.")
    if code == "no_way_through":
        where = _at(kw.get("at"))
        wall = kw.get("wall_mm")
        if kw.get("seam"):
            return (f"{_cap(kw.get('inlet'))} does not reach {_names(kw.get('others'))}: two bodies of your part "
                    f"touch{where} with no gap between them, and that seam closes the passage. Join the bodies into "
                    "one in the CAD (or move the openings), then run again.")
        thick = f" (a wall about {_mm(wall)} thick)" if wall else ""
        return (f"{_cap(kw.get('inlet'))} does not reach {_names(kw.get('others'))}: a wall or a closed valve is "
                f"in the way{where}{thick}. Check the openings on the picture, or open the passage in the CAD, then "
                "run again.")
    if code == "separate_spaces":
        groups = "; ".join(", ".join(g) for g in kw.get("groups") or [])
        return (f"The inside of your part is {len(kw.get('groups') or [])} separate spaces ({groups}), so "
                f"{_names(kw.get('others'))} cannot be reached from {kw.get('inlet')}: they come nearest"
                f"{_at(kw.get('at'))}"
                + (f", with a wall about {_mm(kw.get('wall_mm'))} thick between them" if kw.get("wall_mm") else "")
                + ". Mesh each space as its own job, or open the way between them in the CAD.")
    if code == "not_reached":
        return (f"The wrap could not get into {_names(kw.get('names'))} from just inside "
                f"{'it' if len(kw.get('names') or []) == 1 else 'them'}: the opening is not where it is marked, or "
                "its inside is closed. Check it on the picture, then run again.")
    if code == "too_few_openings":
        return "The fluid needs at least one inlet and one outlet, each marked on the picture with its place and size."
    if code == "too_big":
        return (f"Your part is too big against its smallest opening ({_mm(kw.get('d_min'))}) to wrap its inside "
                f"finely enough: it would need about {float(kw.get('faces') or 0) / 1e6:.0f} million triangles.")
    if code == "memory":
        return f"Wrapping the inside of your part needed more than the {kw.get('gb'):g} GB of memory it may use."
    if code == "timed_out":
        return f"Wrapping the inside of your part did not finish within {float(kw.get('minutes') or 0):.0f} minutes."
    if code == "stalled":
        # INT-tmp48: the wrap stopped by its progress watch (a stall or a crawl), in the watch's own sentence
        return str(kw.get("words") or "Wrapping the inside of your part stopped making progress.")
    if code == "not_clean":
        return "The wrapped fluid wall could not be made clean enough to mesh (it crossed itself or did not close)."
    if code == "touching_spaces":
        return ("The fluid inside your part could not be built as one clean wall: "
                + inside_apart_words(str(kw.get("inlet") or "the inlet"), list(kw.get("apart") or []))
                + " Join those bodies in the CAD (or open the way between them), or mark the openings of each space "
                  "for it, then run again.")
    if code == "too_far":
        return (f"The wrapped fluid wall would sit up to {_mm(kw.get('p95'))} from your part's inside faces over 5% of "
                "it, too far to stand for them.")
    if code == "too_big_wall":
        return str(kw.get("why") or "The wrapped fluid wall would be too big.")
    return "The inside of your part could not be wrapped" + (f" ({kw['why']})" if kw.get("why") else "") + "."


def _lie(a) -> str:
    return "lies" if len(a.get("openings") or []) == 1 else "lie"


def inside_apart_words(inlet: str, apart: list) -> str:
    """WRAP-8: which openings lie in a space the inlet does not reach, where it comes nearest and how thick the wall is
    there (the facts the told line of INS-40 / INS-39 carries)."""
    bits = []
    for a in apart:
        where = _at(a.get("at_mm"))
        if a.get("seam"):
            bits.append(f"{_names(a.get('openings'))} {_lie(a)} in a space {inlet} does not reach: the two spaces touch{where} "
                        "with no gap between them (a seam between two bodies)")
        else:
            bits.append(f"{_names(a.get('openings'))} {_lie(a)} in a space {inlet} does not reach: a wall about "
                        f"{_mm(a.get('wall_mm'))} thick parts them{where}")
    return "; ".join(bits) + "." if bits else ""


def inside_delivered_words(rec: Mapping, why: str = "") -> str:
    """WRAP-8: NEVER SILENT. The sentence a mesh built on the inside wrap carries, with that part's own numbers: why
    the wrap, how far its wall sits from the part's inside faces (95% and the worst), how much inside corners are
    rounded, the gap size it sealed, and any side branch it closed off (its place and size)."""
    d = rec.get("distances") or {}
    because = f" because {why}" if why else ""
    parts = [f"The fluid inside your part was built by wrapping its inside from the openings you marked{because}."]
    if d.get("wall_to_file_p95_mm") is not None:
        parts.append(f"Its wall sits within {_mm(d.get('wall_to_file_p95_mm'))} of your part's inside faces over 95% "
                     f"of it, {_mm(d.get('wall_to_file_max_mm'))} at the worst point.")
    if d.get("sharp_edges_p95_mm") is not None:
        parts.append(f"Inside corners and edges are rounded by up to {_mm(d.get('sharp_edges_p95_mm'))} (95% of "
                     f"their length), {_mm(d.get('sharp_edges_max_mm'))} at the most.")
    if rec.get("sealed_gap_mm"):
        parts.append(f"Gaps narrower than about {_mm(rec.get('sealed_gap_mm'))} in the part's walls were sealed.")
    fh = rec.get("folds_handed_on")
    if isinstance(fh, Mapping) and fh.get("words"):
        # WALL-join1: flat folds or needles on the inside wall, handed on to be mended there, placed
        parts.append(str(fh["words"]))
    gap = rec.get("small_gap_closed") or {}
    if gap:
        at = gap.get("at_mm")
        where = f" at about ({', '.join(f'{float(x):.1f}' for x in at)}) mm" if at else ""
        parts.append(f"The fluid got out by a gap{where}, about {_mm(gap.get('width_mm'))} wide, that is not marked as "
                     "an opening; it is narrow against your openings, so it was closed with the others under "
                     f"{_mm(rec.get('sealed_gap_mm'))}. If it is an opening, mark it and run again.")
    for h in rec.get("sealed_holes") or []:
        if h.get("reached"):
            parts.append(f"The {_mm(h.get('size_mm'))} hole{_at(h.get('at_mm'))} was closed, as you marked it not an "
                         "opening.")
    sa = rec.get("spaces_apart") or {}
    if sa.get("words"):
        parts.append(str(sa["words"])[:1].upper() + str(sa["words"])[1:])
    co = rec.get("closed_off") or {}
    if co.get("said") and co.get("spots"):
        s0 = co["spots"][0]
        more = len(co["spots"]) - 1
        parts.append(f"A side passage narrower than about {_mm(rec.get('sealed_gap_mm'))} was closed off"
                     f"{_at(s0.get('centre_mm'))} (about {_mm(s0.get('size_mm'))} long)"
                     + (f", and {more} more like it" if more > 0 else "")
                     + f": {100.0 * float(co.get('lost_share') or 0):.2g}% of your part's inside surface is not in "
                       "the mesh.")
    far = rec.get("far") or {}
    if far.get("p95_mm") is not None:
        # INT-tmp18: a wall farther from the part than the wrap's own limit is meshed and told, never refused
        parts.append(f"Over 5% of it the wall sits up to {_mm(far.get('p95_mm'))} from your part's inside faces "
                     f"(more than the {_mm(far.get('limit_mm'))} a wrapped wall is held to), "
                     f"{_mm(far.get('max_mm'))} at the worst{_at(far.get('worst_at_mm'))}: there the mesh follows "
                     "the wrap, not your part's faces.")
    coarse = rec.get("coarsened") or {}
    if coarse.get("alpha_mm"):
        # INT-tmp20: a part too big for the wrap's size is wrapped once coarser, told
        parts.append(f"Your part is large against its smallest opening ({_mm(coarse.get('d_min_mm'))}), so it was "
                     f"wrapped coarser than usual (about {_mm(coarse.get('alpha_mm'))} instead of "
                     f"{_mm(coarse.get('from_mm'))}) to keep the wall to a size that can be meshed.")
    for said in (rec.get("left_out") or {}).values():
        # INT-tmp19: an opening the wrap could not get into is left as wall and told
        parts.append(str(said)[:1].upper() + str(said)[1:] + ".")
    parts.append("For a mesh on your exact faces, repair the CAD so its fluid closes, then run again.")
    return " ".join(parts)


def not_reached_left_words(name: str) -> str:
    """INT-tmp19: the sentence for an opening the inside wrap could not get into from just inside it, left as wall."""
    return (f"the wrap could not get into {name} from just inside it (it is not where it is marked, or its inside is "
            "closed), so it was left as wall and the rest of the part was meshed. Check it on the picture to use it")


__all__ = ["CLOCK_CUT", "CLOCK_REFUSED", "RULE", "RULE_INSIDE", "delivered_words",
           "inside_delivered_words", "inside_refused_words", "refused_words", "why_wrapped"]
