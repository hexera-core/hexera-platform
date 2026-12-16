# Responsibility: VER-mark24 behind FEA_LOCAL_REWORK - a change asked at marks on a delivered solid FEA mesh made THERE, on that mesh (engines/gmsh/fea_region_tools), instead of a new mesh of the whole part.
# Boundaries: reads the run's notes (the marks, application/change_request), the previous job's delivered mesh (engines/mark_measure.previous_mesh) and the run's staged CAD; writes the run's mesh files and quality.json as the route's adapter does; plans nothing. Off unless FEA_LOCAL_REWORK=on; any ask it cannot make locally leaves the run to rebuild as before.
# Collaborates with: engines/fea_driver.drive (calls it after the plan is written, delivers what it wrote), engines/gmsh/fea_region_tools (the tools), engines/mark_measure (VER-mark21: the change lines are measured on the files written here), engines/mark_rework.add_results (the marks' rows).
"""A MARKED CHANGE ON A SOLID FEA MESH IS MADE THERE (docs/RULES.md VER-mark24).

Before: "make it finer here" re-meshed the whole part - the mark went 8.0 -> 2.1 mm, and both holes 1.12 -> 1.86 mm,
117,669 -> 45,787 elements, unsaid (dev, 10 Dec). With FEA_LOCAL_REWORK=on a change run whose every change note is a
mark asking finer, coarser, a size or better quality takes the previous job's delivered mesh and changes it at each
mark only; every element elsewhere is the delivered one, bit for bit. A note that speaks of the whole part ("finer
overall"), a mark asking anything else, an assembly, no previous mesh, or no ask made: the run re-meshes as before.
VER-mark27: so too when the areas asked, with the room their size needs to blend in, would replace more than half the
part - that is not a local change; the run re-meshes the whole part with the size asked at the mark and says why in
plain words ("every other element is as it was" is only ever said on the local route).
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RULE = "VER-mark24"
SETTING = "FEA_LOCAL_REWORK"
#: the asks made locally (application/mark_asks.KINDS); any other keeps the rebuild. VER-any7: "even" arrives here as a
#: "size" with intent "even" (application/mark_intent.resolve) and is sized again from the elements round the mark;
#: VER-any8: "smooth" is made by the region tools' smooth_sizes
LOCAL_KINDS = ("finer", "coarser", "size", "quality", "even", "smooth")
#: asks made on the delivered mesh whatever FEA_LOCAL_REWORK says: a whole re-mesh cannot make them (VER-mark31)
ALWAYS_LOCAL = ("quality", "even", "smooth")
#: a mark's area grown by this many element layers for "better quality" (the worst element and the ones round it)
QUALITY_LAYERS = 1
#: VER-mark27: an area (with its room to grade) that would replace more than this share of the part's elements is not
#: a local change: the whole part is re-meshed as before, with the size asked at the mark, and said so
WHOLE_SHARE = 0.5
RULE_WHOLE = "VER-mark27"
#: VER-mark29, for changes the AI orders on its own (no user asked): an area (with its room to grade) over this share
#: of the part is not a local fix - it is a whole-part setting, said as such and never kept as a local change
AI_LOCAL_SHARE = 0.25
#: VER-mark29: the AI's kept local fixes on one part may add at most this share of the part's elements as it came
#: (all kept fixes together); a user's element limit or typed count, when given, is the cap instead
AI_GROWTH_SHARE = 0.25
RULE_AI = "VER-mark29"
#: where rework leaves the plain sentence of why the whole part was re-meshed (read by the driver: whole_said)
WHOLE_FILE = "fea_local_whole.json"
_FACE = re.compile(r"^Face_(\d+)$")
#: VER-mark33, A MARK ASKED FINER ALONG AN EDGE IS A BAND ALONG THAT EDGE, NEVER A ROUND PATCH ON IT (11 Dec; Areen:
#: "refinement: bands, not blobs", on send-backs as on the first mesh). The reader of the mark's words says so
#: (application/mark_intent: "along": "edge"); the edge is the one through the mark, followed until the part turns a
#: corner (fea_region_tools.edge_of whole); the band reaches in from it as far as the mark is big (a picked pair of
#: faces: BAND_REACH elements of the size there now). No edge through the mark, or the band refused: made at the spot
#: as before, and said. Coarser is never banded.
RULE_BAND = "VER-mark33"
BAND_REACH = 3.0
#: the word rules' reading when no model read the mark (the model's "along" stands when it did)
_ALONG = re.compile(r"\balong\b[^.;]*\b(edge|rim|lip)\b|\b(trailing|leading)[ -]edge\b"
                    r"|\b(whole|entire|full|all the) (edge|rim)\b", re.I)
BAND_NO_EDGE = "no edge of the part runs through the mark, so it was made at the spot"
BAND_REFUSED = "a band along the edge was tried first and could not be made, so it was made at the spot"


MODES = ("off", "on")


def enabled() -> bool:
    """FEA_LOCAL_REWORK (settings/inventory, off by default), read when asked: on | off. Anything else is off."""
    from meshpipeline.settings.env import optional_env
    return (optional_env("FEA_LOCAL_REWORK", "off") or "off").strip().lower() == "on"


#: VER-mark31: the worst element shape (minSICN, 1 is perfect) at or over which an area is already good - a "better
#: quality here" there is answered "already good here", never "Not done"
GOOD_SHAPE = 0.5
RULE_QUALITY = "VER-mark31"


def quality_only(asks: list[dict] | None) -> bool:
    """VER-mark31: every mark of the change asks better quality - made on the delivered mesh whatever FEA_LOCAL_REWORK
    says: a whole re-mesh for it made the inside again and improved nothing (c04, 10 Dec: 117,146 -> 117,766 elements,
    the worst at the mark still 0.56, "no change measured")."""
    return bool(asks) and all(a.get("kind") == "quality" for a in asks or ())


def _get(a: Any, key: str) -> Any:
    return a.get(key) if isinstance(a, Mapping) else getattr(a, key, None)


def always_local(asks) -> bool:
    """VER-mark31 / VER-any7 / VER-any8: every mark asks better shapes, an evening-out with the cells round it, or
    smoother sizes - made on the delivered mesh whatever FEA_LOCAL_REWORK says (a whole re-mesh cannot make them)."""
    asks = list(asks or ())
    return bool(asks) and all(a is not None and (_get(a, "kind") in ALWAYS_LOCAL
                                                 or _get(a, "intent") in ("even", "smooth")) for a in asks)


def local_asks(state: Mapping | None) -> list[dict] | None:
    """The marks of this change run, each {ordinal, kind, factor, size_mm, center_m, radius_m, faces, picked, words},
    when every note of the change is a mark asking one of LOCAL_KINDS; None otherwise (not a change, a whole-part note,
    another ask, a combined ask)."""
    from meshpipeline.application import change_spec as CS
    from meshpipeline.engines import mark_measure as MM
    job = MM.change_job_of(state)
    if not job or CS.applies(state):
        # VER-any3: a change whose words set something of the model (hex, a shell, an order...) re-meshes the whole part
        return None
    out: list[dict] = []
    for n in (state or {}).get("user_notes") or []:
        if not isinstance(n, Mapping) or str(n.get("change_of") or "") != job:
            continue
        m = n.get("mark")
        if not isinstance(m, Mapping):
            return None                                   # words of the whole part: the whole part is re-meshed
        a = m.get("ask") if isinstance(m.get("ask"), Mapping) else {}
        if a.get("kind") not in LOCAL_KINDS or a.get("also"):
            return None
        faces = []
        for f in n.get("faces") or []:
            hit = _FACE.match(str((f or {}).get("id") or ""))
            if hit:
                faces.append(int(hit.group(1)))
        out.append({"ordinal": int(m.get("ordinal") or len(out) + 1), "kind": str(a["kind"]),
                    "factor": a.get("factor"), "size_mm": a.get("size_mm"), "center_m": m.get("center_m"),
                    "radius_m": m.get("radius_m"), "faces": faces, "picked": bool(m.get("picked")),
                    "words": str(n.get("text") or a.get("words") or ""),
                    # VER-any6..8: what the model understood there, and an "even" / "smooth" behind a size or quality
                    **{k: a[k] for k in ("intent", "understood", "around_mm", "along") if a.get(k)}})
    return out or None


def along_edge(ask: Mapping) -> bool:
    """VER-mark33: whether a mark's finer / size ask runs along the edge at it: the model's reading ("along": "edge"),
    else - no model read it - the words themselves."""
    if ask.get("kind") not in ("finer", "size"):
        return False
    if ask.get("along") == "edge":
        return True
    return not ask.get("understood") and bool(_ALONG.search(str(ask.get("words") or "")))


def band_plan(RT, mesh, ask: Mapping, core, spot: Mapping) -> dict | str:
    """VER-mark33: the mark's change as a band along the edge through it (the tool's own plan, its share known before
    it runs), or a plain sentence when no edge runs through the mark. `spot`: the change planned at the spot."""
    import numpy as np
    two = ask.get("picked") and len(ask.get("faces") or ()) == 2
    r = float(ask.get("radius_m") or 0.0)
    reach = r if (r and not ask.get("picked")) else BAND_REACH * float(spot["h0_m"])
    args = {"size_mm": float(spot["target_m"]) * 1e3, "reach_mm": reach * 1e3, "whole_edge": True,
            "typed": bool(spot.get("typed")), **({"faces": list(ask["faces"])} if two else {})}
    areas = [core]
    c = ask.get("center_m")
    if c is not None and r and not ask.get("picked"):
        areas.append(RT.region_from_ball(mesh, np.asarray(c, float), 2.0 * r))      # a mark just off the edge
    ep: dict | str = BAND_NO_EDGE
    for area in areas:
        if not area.elements:
            continue
        ep = RT.plan_edge_band(mesh, {**args, "region": area})
        if not isinstance(ep, str):
            args["region"] = area
            break
    if isinstance(ep, str):
        return BAND_NO_EDGE
    return {"core": ep["band"], "region": ep["region"], "share": ep["share"], "target_m": ep["target_m"],
            "h0_m": ep["h0_m"], "typed": args["typed"], "tool": "edge_band", "tool_args": {**args, "plan": ep},
            "band": {"length_mm": round(float(ep["edge"]["length_m"]) * 1e3, 3), "reach_mm": round(reach * 1e3, 3),
                     "size_mm": round(float(ep["target_m"]) * 1e3, 4)},
            "spot": dict(spot)}


def _area(RT, mesh, ask: Mapping):
    """(the core, where the ask is met) of one mark: its picked faces (and a spot's faces for "coarser", made on the
    whole face as VER-mark13 makes it), else the spot's ball."""
    import numpy as np
    on_faces = ask["faces"] and (ask["picked"] or ask["kind"] == "coarser")
    if on_faces:
        core = RT.region_from_faces(mesh, ask["faces"], layers=0)
        if core.elements:
            return core
    c, r = ask.get("center_m"), ask.get("radius_m")
    if c is None or not r:
        return None
    core = RT.region_from_ball(mesh, np.asarray(c, float), float(r))
    return core if core.elements else None


def _plan(RT, mesh, ask: Mapping) -> dict | None:
    """One mark's change as it would be made: {core, region (with its room to grade), target_m}; None when the mark
    is on no element."""
    core = _area(RT, mesh, ask)
    if core is None:
        return None
    p = plan_core(RT, mesh, core, ask)
    if along_edge(ask) and p.get("target_m") and p.get("h0_m") and p["target_m"] < p["h0_m"]:
        b = band_plan(RT, mesh, ask, core, p)             # VER-mark33
        if isinstance(b, dict):
            return b
        p["band_why"] = b
    return p


def plan_core(RT, mesh, core, ask: Mapping) -> dict:
    """One change on a known core as it would be made: {core, region (with its room to grade), target_m, h0_m,
    share (of the part's elements the region replaces)}. The product's marks and the AI loop's orders both plan here
    (VER-mark29), so the share is known before the tool runs. ask: kind finer|coarser|size|quality|even|smooth,
    factor, size_mm."""
    import numpy as np
    n = max(len(mesh.elements), 1)

    def made(region, **more) -> dict:
        return {"core": core, "region": region, "share": len(region.elements) / n, **more}

    ix = RT._Ix(mesh)
    h0 = float(np.median(RT._edge_len(ix.X, ix.C[sorted(core.elements)])))
    if ask["kind"] == "smooth":
        # VER-any8: the area and two layers round it, its sizes smoothed and graded from the mesh kept round it
        return made(RT.grow(mesh, core, SMOOTH_LAYERS), target_m=None, smooth=True, h0_m=h0)
    if ask["kind"] == "even" or ask.get("intent") == "even":
        # VER-any7: the size measured just round the mark, on this very mesh (its elements one to three layers out)
        around = around_m(RT, mesh, core)
        if around is None or abs(h0 - around) <= EVEN_SAME * around:
            # already the size round it (or nothing round it to measure): what is left to even out is the shapes
            return made(RT.grow(mesh, core, QUALITY_LAYERS), target_m=None, even=True, h0_m=h0, around_m=around)
        return made(RT.with_room(mesh, core, around), target_m=around, even=True, h0_m=h0, around_m=around)
    if ask["kind"] == "quality":
        return made(RT.grow(mesh, core, QUALITY_LAYERS), target_m=None, h0_m=h0, around_m=around_m(RT, mesh, core))
    if ask["kind"] == "size" and ask.get("size_mm"):
        target = float(ask["size_mm"]) * 1e-3
    else:
        f = float(ask.get("factor") or (0.5 if ask["kind"] == "finer" else 2.0))
        target = h0 * f
    # VER-mark30: a size the user typed on the mark is met as typed (the tool's own step under a size is for ours)
    typed = ask["kind"] == "size" and bool(ask.get("size_mm"))
    return made(RT.with_room(mesh, core, target), target_m=target, h0_m=h0, typed=typed)


#: VER-any8: the layers of elements round a mark re-laid with it for smoother sizes
SMOOTH_LAYERS = 2
#: VER-any7: a size round a mark within this share of the size at it is already even (application/mark_intent)
EVEN_SAME = 0.15
#: VER-any7: the element layers round a mark whose size is "the size round it" (the first is the seam, often graded)
AROUND_LAYERS = (1, 3)


def around_m(RT, mesh, core) -> float | None:
    """VER-any7: the median edge (m) of the elements one to three layers round `core` - the size just round a mark;
    None when there are none."""
    import numpy as np
    try:
        inner = set(RT.grow(mesh, core, AROUND_LAYERS[0]).elements)
        outer = set(RT.grow(mesh, core, AROUND_LAYERS[1]).elements)
        ring = sorted(outer - inner)
        if len(ring) < 4:
            return None
        ix = RT._Ix(mesh)
        return float(np.median(RT._edge_len(ix.X, ix.C[ring])))
    except Exception:  # noqa: BLE001 - unmeasured
        return None


def _one(RT, mesh, cad, ask: Mapping, made: dict | None = None):
    """The tool's result for one mark, or None when the mark is on no element. VER-any6: a better-quality ask the
    shapes-only re-lay cannot better is tried again at the size round the mark, then with smoother sizes - the first
    that betters the worst shape there is kept; what was tried is said."""
    p = made if made is not None else _plan(RT, mesh, ask)
    if p is None:
        return None
    if p.get("tool") == "edge_band":
        # VER-mark33: bands along the edge through the mark; refused -> at the spot, as before, and said
        res = RT.apply_tool(mesh, cad, "edge_band", p["tool_args"])
        if res.ok:
            return res
        tried = res.note
        p = {**p["spot"], "band_why": BAND_REFUSED}
        logger.info("fea local rework: the band along the edge was not made (%s) - made at the spot", tried[:300])
    if p.get("smooth"):
        res = RT.apply_tool(mesh, cad, "smooth_sizes", {"region": p["region"], "core": p["core"]})
        if res.ok:
            return res
        # VER-any9: no gentler sizes could be made - the next best there, said: the shapes made better / more even
        r2 = RT.apply_tool(mesh, cad, "move_nodes", {"region": p["region"]})
        if r2.ok:
            jb = ((res.measured or {}).get("jump") or [None])[0]
            r2.note += "; " + SMOOTH_FALLBACK_NOTE.format(
                step=f" (the largest size step there is {float(jb):.2f}x)" if jb is not None else "")
            return r2
        return res
    if p["target_m"] is None:
        res = RT.apply_tool(mesh, cad, "improve_quality", {"region": p["region"]})
        if res.ok:
            return res
        tried = ["re-laid at the same size with better shapes"]
        around = p.get("around_m")
        h0 = p.get("h0_m")
        if around and h0 and abs(h0 - around) > EVEN_SAME * around:
            r2 = RT.apply_tool(mesh, cad, "remesh_size", {"region": RT.with_room(mesh, p["core"], around),
                                                          "core": p["core"], "size_mm": around * 1e3})
            tried.append(f"at the size round it ({around * 1e3:.2g} mm)")
            if r2.ok and _better(r2):
                r2.note += "; " + QUALITY_FALLBACK_NOTE.format(how=tried[-1])
                return r2
        r3 = RT.apply_tool(mesh, cad, "smooth_sizes", {"region": RT.grow(mesh, p["core"], SMOOTH_LAYERS),
                                                       "core": p["core"]})
        tried.append("with smoother sizes through it")
        if r3.ok and _better(r3):
            r3.note += "; " + QUALITY_FALLBACK_NOTE.format(how=tried[-1])
            return r3
        res.note += "; tried: " + ", ".join(tried)
        return res
    res = RT.apply_tool(mesh, cad, "remesh_size", {"region": p["region"], "core": p["core"],
                                                   "size_mm": p["target_m"] * 1e3, "typed": p.get("typed", False)})
    if p.get("band_why"):
        res.measured = {**(res.measured or {}), "band_why": p["band_why"]}
    if not p.get("even"):
        return res
    # VER-any9: "even" is met when the sizes there grow more alike; a re-lay at the size round the mark that spreads
    # them wider (and leaves more poor shapes) is not kept - the shapes are evened in place instead, said
    worse = _less_even(res) if res.ok else ""
    if res.ok and not worse:
        return res
    r2 = RT.apply_tool(mesh, cad, "improve_quality", {"region": RT.grow(mesh, p["core"], QUALITY_LAYERS)})
    if r2.ok and _better(r2):
        r2.note += "; " + EVEN_FALLBACK_NOTE.format(mm=f"{p['target_m'] * 1e3:.2g}",
                                                    why=worse or "it could not be made there")
        return r2
    if res.ok:
        return type(res)(False, mesh, note=f"the size round it ({p['target_m'] * 1e3:.2g} mm) was not kept: {worse}; "
                                             "the mesh is as it was", limits_before=res.limits_before,
                         limits_after=res.limits_before, measured=res.measured)
    return res


#: VER-any6: a better-quality ask made by its fallback - said in the row
QUALITY_FALLBACK_NOTE = "better shapes made {how}"
#: VER-any9: a "smooth" ask whose sizes could not change more gently, made better in shape instead - said in the row
SMOOTH_FALLBACK_NOTE = ("no gentler sizes could be made here{step} without worse shapes, so the shapes there were "
                        "made better instead")
#: VER-any9: an "even" ask whose re-lay at the size round it was not kept, evened in shape instead - said in the row
EVEN_FALLBACK_NOTE = "the size round it ({mm} mm) was not kept: {why}; the shapes there were evened out instead"


def _less_even(res) -> str:
    """VER-any9: plain words when a re-lay left the sizes there spread wider than they were ("" when not, or
    unmeasured)."""
    m = dict(res.measured or {})
    sp = m.get("size_spread") or [None, None]
    if sp[0] is None or sp[1] is None or float(sp[1]) <= float(sp[0]):
        return ""
    lo = m.get("shape_low_n") or [None, None]
    return (f"it left the sizes there less even (spread {float(sp[0]):.2f}x -> {float(sp[1]):.2f}x, 90th over 10th "
            f"percentile)" + (f" and {int(lo[1])} elements under 0.4 (there were {int(lo[0])})"
                              if lo[0] is not None and lo[1] is not None and lo[1] > lo[0] else ""))


def _better(res) -> bool:
    """Whether a tool's result betters the shapes where it worked: its worst element, or (VER-any6) the area's shapes
    clearly more even with the worst held (engines/gmsh/fea_region_tools.more_even)."""
    from meshpipeline.engines.gmsh.fea_region_tools import more_even
    w = (res.measured or {}).get("worst_shape") or [None, None]
    if w[0] is not None and w[1] is not None and float(w[1]) > float(w[0]) + 1e-6:
        return True
    ev = more_even(dict(res.measured or {}))
    if ev and "more even" not in str(res.note or ""):
        res.note += f"; {ev}"
    return bool(ev)


def whole_share(RT, mesh, plans: list[dict | None]) -> float:
    """VER-mark27: the share of the part's elements the marks' areas (with their room to grade) would replace."""
    n = len(mesh.elements)
    rows: set[int] = set()
    for p in plans:
        if p is not None:
            rows |= set(p["region"].elements)
    return len(rows) / n if n else 0.0


def whole_said(ws: Path) -> str | None:
    """The plain sentence rework left when the whole part had to be re-meshed instead (VER-mark27), else None."""
    try:
        return str(json.loads((Path(ws) / WHOLE_FILE).read_text())["said"]) or None
    except Exception:  # noqa: BLE001 - none left
        return None


def rework(ws: Path, state: Mapping | None, plan: Mapping | None = None) -> dict | None:
    """Each mark's ask made on the previous job's delivered mesh, and the result written to the workspace as the route
    writes it (mesh.msh, mesh.inp, mesh.bdf, mesh.cdb, quality.json). {"rows": [...], "elements": n} when at least one
    ask was made; None when the run must re-mesh as before (said in the log; when the areas asked are most of the part,
    VER-mark27, also in plain words for the run to say: whole_said). Never raises."""
    ws = Path(ws)
    try:
        (ws / WHOLE_FILE).unlink(missing_ok=True)
        asks = local_asks(state)
        if not asks:
            return None
        from meshpipeline.engines import mark_measure as MM
        from meshpipeline.engines.gmsh import fea_region_tools as RT
        prev = MM.previous_mesh(ws, MM.change_job_of(state))
        if prev is None or not (ws / "geometry.step").is_file():
            logger.info("fea local rework: no previous mesh or CAD - the part is re-meshed")
            return None
        with tempfile.TemporaryDirectory(prefix="fea_local_") as tmp:
            shutil.copy(prev / MM.MESH, Path(tmp) / "mesh.msh")
            shutil.copy(ws / "geometry.step", Path(tmp) / "geometry.step")
            if (ws / "geometry.brep").is_file():          # read when gmsh cannot read the STEP (VER-mark26)
                shutil.copy(ws / "geometry.brep", Path(tmp) / "geometry.brep")
            mesh, cad = RT.load_run(tmp)
        why = RT.load_run_note(mesh)
        if why:
            logger.info("fea local rework: %s", why)
        try:
            return _made(ws, RT, mesh, cad, asks, plan)
        finally:
            if cad is not None:
                cad.close()                               # no gmsh state left in the worker
    except Exception:  # noqa: BLE001 - the run re-meshes as before
        logger.warning("fea local rework: not made - the part is re-meshed", exc_info=True)
        return None


def _made(ws: Path, RT, mesh, cad, asks: list[dict], plan: Mapping | None) -> dict | None:
    import numpy as np
    if len(np.unique(np.asarray(mesh.element_volume))) > 1:
        logger.info("fea local rework: an assembly (its joints are the full route's) - the part is re-meshed")
        return None
    plans = [_plan(RT, mesh, ask) for ask in asks]
    share = whole_share(RT, mesh, plans)
    if share > WHOLE_SHARE:
        # VER-mark27: not local - the area asked (with the room its size needs to grade into the mesh round it) is
        # most of the part; the run re-meshes the whole part with the size asked at the mark, and says so
        said = (f"The whole part was re-meshed, because the area asked is most of it: with the room the size needs "
                f"to blend into the mesh round it, the change would replace {100 * share:.0f}% of the part's "
                f"{len(mesh.elements):,} elements. The size asked is held at the mark and graded out from there.")
        logger.info("fea local rework: %s", said)
        try:
            (ws / WHOLE_FILE).write_text(json.dumps({"rule": RULE_WHOLE, "share": round(share, 4), "said": said}))
        except OSError:
            logger.warning("fea local rework: the whole-part sentence was not written", exc_info=True)
        return None
    rows, made, n0 = [], 0, int(len(mesh.elements))
    first = mesh
    for ask, p in zip(asks, plans, strict=True):
        if mesh is not first:
            p = _plan(RT, mesh, ask)                      # planned again on the mesh as the marks before left it
        res = _one(RT, mesh, cad, ask, p)
        band = (p or {}).get("band") if res is not None and res.ok and "bands_mm" in (res.measured or {}) else None
        if res is None:
            rows.append({"ordinal": ask["ordinal"], "kind": ask["kind"], "status": "not_done", "rule": RULE,
                         "said": "the mark is on no element of the mesh", "measured": []})
            continue
        if res.ok:
            mesh, made = res.mesh, made + 1
        swap = (res.measured or {}).get("elements")
        rows.append({"ordinal": ask["ordinal"], "kind": ask["kind"], "status": res.status if res.ok else
                     "not_done", "said": res.note, "rule": RULE, "local": True,
                     **{k: ask[k] for k in ("intent", "understood") if ask.get(k)},
                     **({"around_mm": round(float(p["around_m"]) * 1e3, 4)}
                        if p and p.get("around_m") else {}),
                     # VER-mark33: made as a band along the edge (its length, how far in, its size), or why not
                     **({"band": dict(band), "rule_band": RULE_BAND} if band else {}),
                     **({"band_why": str(res.measured["band_why"])} if (res.measured or {}).get("band_why") else {}),
                     "measured": [{"what": k, "before": v[0], "after": v[1]}
                                  for k, v in (res.measured or {}).items()
                                  if isinstance(v, list | tuple) and len(v) == 2
                                  and k not in ("elements", "bands_mm", "layers")],
                     # the elements taken out of the delivered mesh there and the ones put in their place
                     **({"replaced": [int(swap[0]), int(swap[1])]} if res.ok and isinstance(swap, list | tuple)
                        and len(swap) == 2 else {}),
                     "frozen_ok": bool(res.frozen_ok), "on_cad_gap_mm": res.on_cad_gap_mm})
    if not made and always_local(asks):
        # VER-mark31: nothing better was found - the delivered mesh is kept exactly as it was (never re-made silently),
        # and each mark says so: "already good here" when its worst element is a good shape
        rows = [_kept_row(RT, first, ask, p, row) for ask, p, row in zip(asks, plans, rows, strict=True)]
        _write(ws, first, cad, plan or {}, rows)
        logger.info("fea local rework: better quality asked, nothing better found - the delivered mesh is kept (%s)",
                    RULE_QUALITY)
        return {"rows": rows, "elements": n0, "elements_before": n0, "kept": True}
    if not made:
        logger.info("fea local rework: no ask could be made locally - the part is re-meshed: %s",
                    "; ".join(r["said"] for r in rows)[:500])
        return None
    _write(ws, mesh, cad, plan or {}, rows)
    return {"rows": rows, "elements": int(len(mesh.elements)), "elements_before": n0}


def _kept_row(RT, mesh, ask: Mapping, p: dict | None, row: dict) -> dict:
    """VER-mark31: a better-quality mark where nothing better was made, the mesh kept as it was: its worst element
    shape there said in plain words - "already good here" at GOOD_SHAPE or over."""
    import numpy as np
    worst = None
    if p is not None:
        try:
            worst = float(np.min(RT._sj(mesh, np.array(sorted(p["core"].elements), np.int64))))
        except Exception:  # noqa: BLE001 - unmeasured: said without the number
            worst = None
    out = {**row, "status": "not_done", "local": True, "rule": RULE_QUALITY, "kept": True,
           "measured": ([{"what": "worst_shape", "before": round(worst, 4), "after": round(worst, 4)}]
                        if worst is not None else [])}
    out.pop("replaced", None)
    note = str(row.get("said") or "")
    out["tool_note"] = note[:2000]                       # the tool's own words, kept in quality.json
    shown = f" (worst shape {worst:.2f}, 1 is perfect)" if worst is not None else ""
    kind = str(ask.get("kind") or "")
    even = kind == "even" or ask.get("intent") == "even"
    m = re.search(r"tried: (.*)$", note)
    tried = f" Tried: {m.group(1)}." if m else ""
    # the tool's own reason in plain words, when it names one this module reads (never a guessed one)
    reason = _plain_why(note, kind)[0]
    reason = "" if reason == GENERIC else reason
    if kind == "smooth":
        out.update(said=f"the sizes here could not be made to change more gently{shown}, so the mesh was kept "
                        f"exactly as it was" + (f". {reason}" if reason else ""),
                   why=reason or "no smoother sizes could be made here without making the mesh worse")
    elif even and p is not None and p.get("target_m"):
        out.update(said=f"the area could not be re-laid at the size round it ({p['target_m'] * 1e3:.2g} mm){shown}, "
                        f"so the mesh was kept exactly as it was" + (f". {reason}" if reason else ""),
                   why=reason or "the size round it could not be made here without making the mesh worse")
    elif worst is not None and worst >= GOOD_SHAPE:
        lead = (f"already the size round it ({float(p['around_m']) * 1e3:.2g} mm) and already good here"
                if even and p is not None and p.get("around_m") else "already good here")
        out.update(status="done", said=f"{lead} (worst shape {worst:.2f}, 1 is perfect), so the mesh was kept "
                                       "exactly as it was")
    else:
        out.update(said=f"no better shape could be made here{shown}, so the mesh was kept exactly as it was.{tried}",
                   why=f"no better shape could be made here{shown}")
    return out


def _write(ws: Path, mesh, cad, plan: Mapping, rows: list[dict]) -> None:
    """The route's files for `mesh`: mesh.msh and the decks from one gmsh model on the CAD's face tags, and quality.json
    with the figures the route's gates and result read."""
    import gmsh
    import numpy as np

    from meshpipeline.contracts.mesh_units import COMPLETED_MESH_UNIT
    from meshpipeline.contracts.quality_limits import FEA_SCALED_JACOBIAN_LIMIT
    from meshpipeline.engines import fea_checks, fea_quality, fea_writers
    from meshpipeline.engines import fea_grading as FG
    from meshpipeline.engines.gmsh import driver as D
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    source = "Hexera gmsh engine (local change, VER-mark24)"
    RT.write_msh(mesh, cad, ws / "mesh.msh", keep_model=True)
    try:
        deck = D._write_deck(gmsh, ws, discrete=False, source=source, by_tag=True)
        etype = 11 if np.asarray(mesh.elements).shape[1] == 10 else 4
        tags, _n = gmsh.model.mesh.getElementsByType(etype)
        q = np.asarray(gmsh.model.mesh.getElementQualities(list(tags), "minSICN"), float) if len(tags) else np.zeros(0)
        bounds = D._final_node_bounds(gmsh)
    finally:
        gmsh.model.remove()
    order = 2 if np.asarray(mesh.elements).shape[1] == 10 else 1
    # THE SHAPE LIMIT (#1130, 16 Dec): the corner scaled Jacobian, one limit for 4- and 10-node tets - a note
    floor = FEA_SCALED_JACOBIAN_LIMIT
    exports = fea_writers.write_all(ws, mesh, cad_names=deck.get("cad_face_names") or {},
                                    units=str(COMPLETED_MESH_UNIT.value), source=source)
    try:
        shape = fea_quality.measure(mesh)
    except Exception as exc:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: gmsh minSICN stands in for the count, said
        logger.warning("fea local rework: the solver shape measures were not taken (%s)", type(exc).__name__)
        shape = {"error": f"the solver shape measures could not be taken ({type(exc).__name__}: {exc}); the "
                          f"counts read gmsh minSICN instead"[:300]}
    try:
        rules = fea_checks.measure(mesh, plan)
    except Exception:  # noqa: BLE001 - unmeasured, said as unmeasured
        rules = {}
    ix = RT._Ix(mesh)
    jump = FG.size_jumps(ix.X, ix.C)
    asked = None
    try:
        from meshpipeline.engines import fea_requirements, shell_run
        wanted = shell_run.requirements_in(ws)
        if wanted:
            asked = fea_requirements.report(mesh, wanted, order=order, applied=plan.get("controls"),
                                            through_wall=(rules.get("through_wall") or {}).get("min"),
                                            places=plan.get("part_sizes") if isinstance(plan.get("part_sizes"),
                                                                                        dict) else None,
                                            finer=plan.get("finer") if isinstance(plan.get("finer"), list) else None,
                                            plan=plan)
    except Exception:  # noqa: BLE001 - told as not measured
        logger.info("fea local rework: the notes' requirements were not measured", exc_info=True)
    # elements past the shape limit: the corner scaled Jacobian under it (fea_quality.measure's count)
    over = (shape.get("over_limit") or {}).get("fea_min_scaled_jacobian")
    n_el, low = int(len(mesh.elements)), int(over) if over is not None else int((q < floor).sum())
    fatal = [f"{shape['fea_inverted']} inverted element(s) (Jacobian not above zero)"] if shape.get("fea_inverted") \
        else []
    if not fatal and shape.get("error") and len(q) and float(q.min()) <= 0.0:
        fatal = [f"{int((q <= 0.0).sum())} inverted element(s) (gmsh minSICN not above zero)"]
    (ws / "quality.json").write_text(json.dumps({
        "cells": n_el, "nodes": int(len(mesh.node_ids)), "element_order": order,
        "min_sicn": round(float(q.min()), 4) if len(q) else 0.0,
        "sicn_low_fraction": round(low / n_el, 6) if n_el else 1.0,
        # the shape limit and the elements past it (`sicn_floor`: the same value, for old readers)
        "fatal": fatal, "quality_bar": "fea", "shape_limit": floor, "sicn_floor": floor, "elements_under_floor": low,
        "bounds": bounds, "groups": {"free": "free"}, "default_group": "free", "default_group_used": True,
        "deck": deck, **({"fea_size_jump": jump} if jump else {}),
        **({"requirements": asked} if asked else {}),
        **{k: shape.get(k) for k in ("fea_min_scaled_jacobian", "fea_max_jacobian_ratio", "fea_max_aspect_ratio",
                                     "fea_min_dihedral_deg", "fea_max_dihedral_deg", "fea_inverted") if k in shape},
        "fea": {"plan": True, "limit": (plan.get("limit") or {}).get("elements"),
                "through_wall_min": (rules.get("through_wall") or {}).get("min"), "rules": rules, "quality": shape,
                "exports": exports},
        # VER-mark24: what each mark's local change did, measured
        "fea_local_rework": {"rule": RULE, "marks": rows},
    }, indent=1, default=float))


# ------------------------------------------------------------------------------------------- the words ----
#: what to try when a local change was not (fully) made: a bigger area gives the size room to change
TRY_LARGER = "You can try marking a larger area, so the size has more room to change."
TRY_AGAIN = "You can try marking the spot again, on the part itself."
TRY_FINER_FOR_SHAPES = 'You can try "finer here": smaller elements fit a narrow strip better.'
_NUM = r"([0-9][0-9.,]*)"


def _num(s: str) -> str:
    return s.rstrip(".,")


def _plain_why(note: str, kind: str) -> tuple[str, str]:
    """(one plain sentence for why the tool did not (fully) make the ask, what to try) from the tool's own note
    (engines/gmsh/fea_region_tools): its numbers kept, its words, ids and exceptions never shown."""
    t = " ".join(str(note or "").split())
    worse = "coarser" if kind == "coarser" else "finer"
    m = re.search(rf"stopped at {_NUM} mm, the \w+ size that keeps .*? at {_NUM} or better \({_NUM} mm would leave "
                  rf"a worst element of {_NUM}\)", t)
    if m:
        got, kept, asked, w = (_num(x) for x in m.groups())
        return (f"Stopped at {got} mm, not the {asked} mm asked: any {worse} and the element shapes would get worse "
                f"(worst {w} at {asked} mm, against {kept} kept).", TRY_LARGER)
    m = re.search(rf"every size from {_NUM} mm back towards {_NUM} mm leaves a worse worst element than .*?, {_NUM} "
                  rf"\({_NUM} at the size asked\)", t)
    if m:
        asked, now, kept, w = (_num(x) for x in m.groups())
        return (f"Every size between {now} mm and the {asked} mm asked would make the element shapes there worse "
                f"(worst {w} at {asked} mm, against {kept} now), so this area was left as it was.", TRY_LARGER)
    m = re.search(rf"reached {_NUM} mm there, not {_NUM} mm", t)
    if m:
        got, asked = (_num(x) for x in m.groups())
        return (f"Reached about {got} mm, not the {asked} mm asked: the marked area is too small to change the size "
                f"that far smoothly.", TRY_LARGER)
    m = re.search(rf"the size there is {_NUM} mm, the {_NUM} mm asked was not reached", t)
    if m:
        got, asked = (_num(x) for x in m.groups())
        return f"The size there stayed about {got} mm; the {asked} mm asked was not reached.", TRY_LARGER
    m = re.search(rf"steps by up to {_NUM}x between neighbours at the region's edge \(it was {_NUM}x; the route's "
                  rf"rule is {_NUM}x", t)
    if m:
        j, _was, rule = (_num(x) for x in m.groups())
        return (f"At the edge of the area the element size now jumps by up to {j}x between neighbours (the usual "
                f"limit is {rule}x).", TRY_LARGER)
    m = re.search(rf"the CAD has a {_NUM} mm wide face here.*?narrower than the {_NUM} mm elements", t)
    if m:
        w, h = (_num(x) for x in m.groups())
        return (f"The part has a {w} mm wide strip here, narrower than its {h} mm elements, so their shapes cannot "
                f"get better without changing the part.", TRY_FINER_FOR_SHAPES)
    m = re.search(rf"the largest size step there stayed {_NUM}x \(it was {_NUM}x\)", t)
    if m:
        got, was = (_num(x) for x in m.groups())
        return (f"Re-laid, the largest size step between neighbours there stayed about {got}x (it was {was}x), so "
                f"this area was left as it was.", TRY_LARGER)
    if "on no element of the mesh" in t:
        return "The mark is not on the mesh.", TRY_AGAIN
    m = re.search(rf"{_NUM} new element\(s\) would be inside out", t)
    if m:
        return (f"It would have made {_num(m.group(1))} inside-out element(s), so this area was left as it was.",
                TRY_LARGER)
    m = re.search(rf"{_NUM} more element\(s\) would be past the route's limits", t)
    if m:
        return (f"It would have put {_num(m.group(1))} more element(s) past the quality limits, so this area was "
                f"left as it was.", TRY_LARGER)
    m = re.search(rf"the new surface would stand {_NUM} mm off the CAD.*?\(allowed {_NUM} mm\)", t)
    if m:
        off, allowed = (_num(x) for x in m.groups())
        return (f"The new surface would sit {off} mm off the part's shape, more than the {allowed} mm allowed, so "
                f"this area was left as it was.", TRY_LARGER)
    m = re.search(rf"the worst element there would not be better \({_NUM} ->", t)
    if m or "nothing better was made" in t or "better shapes were not made" in t:
        lean = " The worst element there leans on the mesh round the area." if "kept mesh" in t else ""
        now = f" (worst {_num(m.group(1))})" if m else ""
        return f"No better shapes could be made there{now}, so this area was left as it was.{lean}", TRY_LARGER
    if "would have changed" in t:
        return "The change could not be kept inside the marked area, so this area was left as it was.", TRY_LARGER
    if "node to node" in t:
        return ("The new elements would not join the rest of the mesh cleanly, so this area was left as it was.",
                TRY_LARGER)
    return GENERIC, TRY_LARGER


#: the reason when the tool's note names none this module reads (never the note itself)
GENERIC = "The change could not be made there without making the mesh worse, so this area was left as it was."
#: ...and for a mark made only in part
GENERIC_PARTLY = "It was made only in part there: going further would have made the mesh worse."


def _made_words(r: Mapping) -> str:
    """The plain line for a mark the tool changed, from its measurement on the mesh written."""
    m = {x.get("what"): x for x in r.get("measured") or [] if isinstance(x, Mapping)}
    w, s, j = m.get("worst_shape") or {}, m.get("size_mm") or {}, m.get("jump") or {}
    shape = (f"worst shape {float(w['before']):.2f} -> {float(w['after']):.2f}"
             if w.get("before") is not None and w.get("after") is not None else "")
    even = r.get("kind") == "even" or r.get("intent") == "even"
    said = str(r.get("said") or "")
    lo = m.get("shape_low_n") or {}
    low = (f"elements under 0.4 there {int(lo['before'])} -> {int(lo['after'])}"
           if lo.get("before") is not None and lo.get("after") is not None else "")
    nums = "; ".join(x for x in ((f"{shape} (1 is perfect)" if shape else ""), low) if x)
    if "no gentler sizes could be made here" in said:
        # VER-any9: "smooth" where the sizes cannot change more gently - the next best made, said with its numbers
        st = re.search(r"no gentler sizes could be made here( \(the largest size step there is [0-9.]+x\))?", said)
        return (f"The sizes here could not change more gently{st.group(1) if st and st.group(1) else ''} without "
                f"worse shapes, so the shapes were made better instead" + (f": {nums}." if nums else "."))
    nk = re.search(r"the size round it \(([0-9.]+) mm\) was not kept: ([^;]*)", said)
    if even and nk:
        # VER-any9: the size round the mark spread the sizes wider - not kept; the shapes evened in place, said
        return (f"Re-laying at the size round it ({nk.group(1)} mm) {nk.group(2).removeprefix('it ')}, so it was not "
                f"kept; the shapes there were evened out instead" + (f": {nums}." if nums else "."))
    if ("node(s) of the area moved" in said and "smoother sizes" not in said
            and r.get("kind") in ("quality", "even", "smooth") and nums):
        # VER-any9: the nodes moved, the elements kept as they are joined
        return f"Nodes moved there for better shapes, the elements kept as they are joined: {nums}."
    if even and s.get("before") and s.get("after") and r.get("around_mm"):
        # VER-any7: the size there against the size round it, measured on the mesh written
        return (f"Elements in the marked area went from about {float(s['before']):.2g} mm to "
                f"{float(s['after']):.2g} mm, the same as around it ({float(r['around_mm']):.2g} mm)"
                + (f"; {shape}." if shape else "."))
    ev = re.search(r"the shapes there are more even: ([^;]*(?:; the single worst element [0-9.]+ -> [0-9.]+)?)", said)
    if ev and r.get("kind") in ("quality", "even") and "smoother sizes" not in said:
        # VER-any6: the area's shapes more even though its one worst element is not better - said with the numbers
        return f"Re-meshed there, the shapes are more even: {ev.group(1)} (1 is perfect)."
    if r.get("kind") == "smooth" or "smoother sizes" in said:
        # VER-any8: the size spread there (or the largest step between neighbours), before and after
        sp = m.get("size_spread") or {}
        if sp.get("before") and sp.get("after") and "size spread there" in said:
            step = (f"the spread of element sizes there went from {float(sp['before']):.2f}x to "
                    f"{float(sp['after']):.2f}x")
        elif j.get("before") is not None and j.get("after") is not None:
            step = (f"the largest size step between neighbours there went from {float(j['before']):.2f}x to "
                    f"{float(j['after']):.2f}x")
        else:
            step = ""
        lead = ("Re-meshed there with smoother sizes" if r.get("kind") == "smooth" else
                "Re-meshed there with better shapes, made with smoother sizes")
        return lead + (f": {step}" if step else "") + (f"; {shape}." if shape else ".")
    if r.get("kind") == "quality" and "at the size round it" in str(r.get("said") or "") and shape:
        return ("Re-meshed there with better shapes, at the size round it"
                + (f" ({float(s['before']):.2g} -> {float(s['after']):.2g} mm)" if s.get("before") and s.get("after")
                   else "") + f": {shape}.")
    if r.get("kind") == "quality" and shape:
        return f"Re-meshed there with better shapes: {shape}."
    b = r.get("band") if isinstance(r.get("band"), Mapping) else None
    if b:
        # VER-mark33: a band along the edge through the mark
        return (f"Re-meshed in a band along the edge through the mark ({float(b['length_mm']):.3g} mm of edge, "
                f"{float(b['reach_mm']):.2g} mm in from it)"
                + (f": elements about {float(s['before']):.3g} mm -> {float(s['after']):.3g} mm."
                   if s.get("before") and s.get("after") else f" at about {float(b['size_mm']):.2g} mm."))
    tail = ""
    if r.get("band_why"):
        why = str(r["band_why"])
        tail = " " + why[:1].upper() + why[1:] + "."
    if s.get("before") and s.get("after"):
        return f"Re-meshed there: elements about {float(s['before']):.3g} mm -> {float(s['after']):.3g} mm.{tail}"
    return "Re-meshed there." + tail


def rows_for_result(done: Mapping) -> list[dict]:
    """The marks' rows the result shows (engines/mark_rework.RESULTS), one per mark, said from what the tool measured
    on the mesh written (the route's size measure, VER-mark21's), in plain words: what was made there, and when it was
    not (fully) made, why in one sentence and what to try. The tool's own note stays in quality.json."""
    out = []
    for r in done.get("rows") or []:
        st = str(r.get("status") or "not_done")
        if r.get("kept"):
            # VER-mark31: the mesh kept as it was - its own plain line ("already good here ...") as written
            out.append({"ordinal": r.get("ordinal"), "kind": r.get("kind"), "status": st, "local": True,
                        "measured": r.get("measured") or [], "rule": RULE_QUALITY, "said": r.get("said") or "",
                        **({"why": r["why"], "try": TRY_LARGER} if r.get("why") else {})})
            continue
        row = {"ordinal": r.get("ordinal"), "kind": r.get("kind"), "status": st, "measured": r.get("measured") or [],
               "rule": RULE, "local": True, "said": _made_words(r) if st != "not_done" else ""}
        if st != "done":
            why, tip = _plain_why(str(r.get("said") or ""), str(r.get("kind") or ""))
            if st == "partly" and why == GENERIC:
                why = GENERIC_PARTLY
            row.update(why=why, **{"try": tip})
            if st == "not_done":
                row["said"] = why
        out.append(row)
    return out


def summary(done: Mapping) -> str:
    """VER-mark24: the one line for the whole change - "Only the marked area was re-meshed: N elements replaced, the
    rest unchanged." ("" when nothing was replaced)."""
    if done.get("kept"):
        return "The mesh was kept exactly as it was: no element was changed."
    n = sum(int((r.get("replaced") or [0])[0] or 0) for r in done.get("rows") or [] if r.get("status") != "not_done")
    return f"Only the marked area was re-meshed: {n:,} elements replaced, the rest unchanged." if n else ""


def _mark_line(r: Mapping) -> str:
    said = str(r.get("said") or "")
    why = str(r.get("why") or "") if r.get("status") == "partly" else ""
    return f"Mark {r.get('ordinal')}: " + (said[:1].lower() + said[1:] + (" " + why if why else "")).strip()


def say_local(ws: Path, done: Mapping, plan: Mapping | None = None) -> None:
    """The run's "elsewhere" measure and its remark for a local change: the rest is the delivered mesh, element for
    element (the tool checked it), so the line says so with the count replaced and each mark's measured before -> after;
    the plan's own per-place lines (said before the change was made) step aside. Never raises."""
    try:
        from meshpipeline.contracts.user_notes import drop_remark, record_remark
        from meshpipeline.engines.mark_measure import write_elsewhere
        line = summary(done)
        if not line:
            return
        before, after = done.get("elements_before"), done.get("elements")
        write_elsewhere(ws, {"measured": True, "moved": False, "elements": [before, after], "features": [],
                             "said": line, "rule": RULE, "local": True})
        for r in (plan or {}).get("finer") or []:
            if isinstance(r, Mapping) and r.get("change") and r.get("id"):
                drop_remark(ws, by=f"fea_finer:{r['id']}")
        marks = [_mark_line(r) for r in rows_for_result(done)[:6]]
        record_remark(ws, " ".join([line, *marks]), by="elsewhere")
    except Exception:  # noqa: BLE001 - the lines as they were
        logger.warning("fea local rework: the change's lines were not said", exc_info=True)


def will_be_local(*, purpose: str, mesh_as: str = "", input_kind: str = "", asks=(), all_tied: bool = True,
                  words: str = "") -> bool:
    """Whether a change about to start will be made on the delivered mesh at the marks (the reply before the run may
    then say the rest stays as it is): the setting on, a solid FEA part of one body, every mark tied to the part and
    asking one of LOCAL_KINDS alone, and no words that ask the model for more than sizes (VER-any3: `words`, every
    word of the request - "finer here and make it a shell" is a whole rebuild). The run still re-meshes the whole part
    when nothing can be made there (said by the result, measured)."""
    from meshpipeline.engines.fea_review import FEA_PURPOSE
    asks = list(asks or ())
    only_quality = always_local(asks)                                   # VER-mark31, VER-any7, VER-any8
    if not (enabled() or only_quality) or purpose != FEA_PURPOSE or not all_tied:
        return False
    if str(mesh_as or "").lower() in ("shell", "mixed", "surface") or input_kind not in ("", "solid-body"):
        return False
    from meshpipeline.application.change_spec import asks_more_than_sizes
    if asks_more_than_sizes(words):
        return False
    return bool(asks) and all(a is not None and getattr(a, "kind", None) in LOCAL_KINDS and not getattr(a, "also", ())
                              for a in asks)


def replace_rows(ws: Path, done: Mapping) -> None:
    """Each locally changed mark's row is this rule's (the plan's own row for that mark, said before the change was
    made, is replaced). Never raises."""
    try:
        from meshpipeline.engines.mark_rework import RESULTS, read_results
        mine = rows_for_result(done)
        ords = {r["ordinal"] for r in mine}
        keep = [r for r in read_results(ws) if r.get("ordinal") not in ords]
        (Path(ws) / RESULTS).write_text(json.dumps([*keep, *mine], indent=1, default=float))
    except Exception:  # noqa: BLE001 - the rows as they were
        logger.warning("fea local rework: the marks' rows were not replaced", exc_info=True)


__all__ = ["AI_GROWTH_SHARE", "AI_LOCAL_SHARE", "GOOD_SHAPE", "LOCAL_KINDS", "RULE", "RULE_AI", "RULE_QUALITY",
           "RULE_WHOLE", "SETTING", "TRY_LARGER", "WHOLE_SHARE", "enabled", "local_asks", "plan_core",
           "quality_only", "replace_rows", "rework", "rows_for_result", "say_local", "summary", "whole_said",
           "whole_share", "will_be_local"]
