# Responsibility: INT-tmp41 - THE FLUID REGION'S SANITY CHECK on the hex core's internal flow: after the fluid region is
# built, measured facts say whether it is plainly not the part's inside (a token disc, one bolt hole, the part's own
# solid, pieces that do not join the inlet to an outlet); the mesh is still delivered, but never as a clean one.
# Owns: the facts read (the fluid's volume and wall, each opening's lid against its mark, the spaces' openings, the
# part's inside-space map, the CAD solids' volumes), the thresholds, the plain words, bodyfit_region.json and the
# verdict's record of it.
# Boundaries: measures and records only - never stops, re-stages or changes the fluid. No part names, no tuning per part.
# Collaborates with: engines/bodyfit/internal.drive (runs it once the fluid is built), cad/open_ends + cad/inside_space
# (INS-1's map, read again on the run's staged surface), engines/bodyfit/fluid_solid (the solids' volumes it records),
# engines/manifest + engines/verdict_limits (the region row of the verdict).
"""INT-tmp41, IN ONE PARAGRAPH.

The openings the user marks decide what the hex core fills. A token guess - two small discs, the two end stubs of a
vessel, one bore, a bolt hole, the part's own solid - meshes cleanly and passes every mesh check, so it read as a clean
delivery. Once the fluid region is built, five measured facts are read: (1) its volume against the space INS-1's inside
map finds within the part's skin (the closed shells' inside plus the passages); (2) on a body-surface upload, its volume
against each CAD solid body's own; (3) each opening's lid against the opening the user marked; (4) whether every
separate piece of it holds an inlet and an outlet; (5) its openings' area against its own wall's (recorded only: a
short hole is a real reducer or orifice ring as often as a wrong bore, so it never trips). Any that trips makes
the run deliver its mesh with a problem in plain words, first among the verdict's rows (VER-2: delivered with notes,
never a pass), and the one click that sends the user back to mark the openings again.
"""
from __future__ import annotations

import json
import logging
import math
from pathlib import Path
from typing import Any

import numpy as np

from meshpipeline.contracts import one_click as OC

# the record beside the run (sent with the payload; engines/manifest reads it for the verdict)
from meshpipeline.engines.workspace_facts import REGION_FILE

logger = logging.getLogger(__name__)

RULE_REGION_SANITY = "INT-tmp41"

#: (1) the fluid is under this share of the space within the part's skin (INS-1: the closed shells' inside plus the
#: passages, which counts the part's material too). On batch 1's 13 delivered internal meshes the fluids judged right
#: filled 26-87% of it and the token ones 0.07-7%; a twentieth leaves a drilled block's channels (about 5% of the
#: block) at the edge and a fivefold margin below the lowest right one
FEW_PERCENT = 0.05
#: (2) the fluid's volume is within this share of one CAD solid body's own volume: the region is that body (its
#: material), not the space the flow fills - the solid's volume and the fluid's agree to well under 1% when the fluid IS
#: the solid (exact B-rep volumes on one side, the staged fluid on the other); 5% leaves room for a faceted staged wall
BODY_MATCH = 0.05
#: (3) an opening's lid is under this share of the opening the user marked: the lid closes a small hole near the mark
#: (a bolt hole beside a port), not the port. The staged lids came within 20% of their marks on every opening of batch 1
PATCH_SHARE_MIN = 0.25
#: (5) the openings' area against the fluid's own wall is RECORDED, never judged: a short reducer ring whose openings
#: were checked by eye reads 1.52, a valve seat ring's bore 1.58 and one bolt hole 0.5-3.6 - a short hole through a
#: part is a real flow as often as a wrong one (reducers, orifice and nozzle rings), so no bar on it separates them.
#: Kept in the record (mouths_over_wall) so a later rule can pair it with a fact that does
#: at most this many CAD solids' volumes are kept in the fluid record (an assembly of thousands of screws)
MAX_SOLIDS = 400

#: the one-click way back (INT-tmp45, contracts/one_click): the product's own click record {"label", "send"}
REMARK_CHOICE = OC.click(OC.REMARK_SEND)
#: INT-tmp45: the delivered mesh's way forward - its one sentence and that click
REGION_WAY = OC.way("and I will show your part again so you can mark its openings",
                    before="To mesh the space the flow fills")
#: the told note's key (contracts/user_notes)
REMARK = "bodyfit_region_sanity"


# ------------------------------------------------------------------------------------------------ judging ----
def _pct(x: float) -> str:
    p = 100.0 * float(x)
    return f"{p:.0f}" if p >= 10.0 else f"{p:.1f}".rstrip("0").rstrip(".") if p >= 0.1 else f"{p:.2f}"


def _names(ns: list[str]) -> str:
    ns = [str(n) for n in ns]
    return ns[0] if len(ns) == 1 else ", ".join(ns[:-1]) + " and " + ns[-1]


def judge(facts: dict) -> list[dict]:
    """INT-tmp41's problems from the measured facts (all volumes m3, areas m2; a fact absent is not judged):
    fluid_m3, wall_m2, part_inside_m3 (INS-1: enclosed + passages), body_m3 [each CAD solid], input_kind,
    lids_m2 {opening: lid area}, marks_m2 {opening: marked area}, spaces [[openings of each separate piece]],
    roles {opening: inlet|outlet}. Each problem: {code, words, rule, + its numbers}."""
    out: list[dict] = []
    v = _f(facts.get("fluid_m3"))
    inside = _f(facts.get("part_inside_m3"))
    if v and inside and v / inside < FEW_PERCENT:
        out.append({"code": "few_percent", "share": round(v / inside, 5),
                    "words": f"The fluid meshed is only {_pct(v / inside)}% of the space inside your part: check "
                             "the openings"})
    fluid_domain = str(facts.get("input_kind") or "") == "fluid-domain"
    if v and not fluid_domain:
        same = [b for b in (_f(x) for x in facts.get("body_m3") or ()) if b and abs(v - b) <= BODY_MATCH * b]
        if same:
            out.append({"code": "is_a_body", "body_m3": same[0],
                        "words": "The fluid meshed has the volume of one of your part's own solid bodies, so it is "
                                 "the part's material, not the space the flow fills: check the openings"})
    lids, marks = facts.get("lids_m2") or {}, facts.get("marks_m2") or {}
    small = sorted(n for n, a in lids.items() if _f(marks.get(n)) and _f(a) is not None
                   and float(a) < PATCH_SHARE_MIN * float(marks[n]))
    if small:
        n0 = small[0]
        out.append({"code": "patch_small", "openings": small,
                    "words": f"The opening{'s' if len(small) > 1 else ''} {_names(small)} meshed at only "
                             f"{_pct(float(lids[n0]) / float(marks[n0]))}% of the size you marked"
                             f"{' (the first)' if len(small) > 1 else ''}: check where "
                             f"{'they are' if len(small) > 1 else 'it is'} placed"})
    roles = facts.get("roles") or {}
    spaces = [list(s) for s in facts.get("spaces") or () if s is not None]
    cut = [s for s in spaces if not {"inlet", "outlet"} <= {str(roles.get(n) or "") for n in s}]
    if len(spaces) > 1 and cut:
        held = f"one holds only {_names(sorted(cut[0]))}" if cut[0] else "one holds no opening"
        out.append({"code": "not_joined", "pieces": [sorted(s) for s in cut],
                    "words": f"The fluid meshed is {len(spaces)} separate pieces that do not join an inlet to an "
                             f"outlet ({held}): check the openings"})
    for p in out:
        p["rule"] = RULE_REGION_SANITY
    return out


def _f(x: Any) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0.0 else None


def headline(problems: list[dict]) -> str:
    """The one sentence the delivered mesh leads with: the first problem's words, closed."""
    return str(problems[0]["words"]).rstrip(".") + "." if problems else ""


# ------------------------------------------------------------------------------------------------ measuring ----
def mark_area_m2(patch: dict) -> float | None:
    """The area of the opening the user marked (the stage's sticker, millimetres): its own area, else its width by
    height, else its diameter's circle; None when it carries no size."""
    a = _f(patch.get("area_mm2"))
    if a:
        return a * 1e-6
    w, h = _f(patch.get("width_mm")), _f(patch.get("height_mm"))
    if w and h:
        return w * h * 1e-6
    d = _f(patch.get("diameter_mm"))
    return math.pi * d * d / 4.0 * 1e-6 if d else None


def tri_area(tris) -> float:
    t = np.asarray(tris, float).reshape(-1, 3, 3)
    if not len(t):
        return 0.0
    return float(0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum())


def part_inside_m3(skin: Path) -> float | None:
    """INS-1's space within the part's skin, read again on the run's staged surface (metres): the closed shells'
    inside plus the passages - the geometry check's enclosed_mm3 + open_mm3. None when the map cannot be read."""
    try:
        from meshpipeline.cad.inside_space import read_inside_or_none
        from meshpipeline.cad.open_ends import surface
        from meshpipeline.cad.stl_io import read_stl_triangles
        if not Path(skin).exists():
            return None
        mesh = surface(np.asarray(read_stl_triangles(Path(skin)), float).reshape(-1, 3, 3))
        imap = read_inside_or_none(mesh) if mesh is not None else None
        if imap is None:
            return None
        return float(imap.enclosed_volume + sum(p.volume for p in imap.passages())) or None
    except Exception:  # noqa: BLE001 - a fact not read is not judged
        logger.info("bodyfit internal (%s): the part's inside was not mapped", RULE_REGION_SANITY, exc_info=True)
        return None


def closed_shell_volumes(tris, *, decimals: int = 9) -> list[float]:
    """The volume of each CLOSED piece of a triangle surface (every edge of the piece used twice; vertices welded at
    `decimals`): a triangle file's solid bodies."""
    from scipy.sparse.csgraph import connected_components
    t = np.asarray(tris, float).reshape(-1, 3, 3)
    if len(t) < 4:
        return []
    _u, inv = np.unique(np.round(t.reshape(-1, 3), decimals), axis=0, return_inverse=True)
    F = np.asarray(inv).reshape(-1, 3)
    n = int(F.max()) + 1
    _k, lab_v = connected_components(_vertex_graph(F, n), directed=False)
    lab = lab_v[F[:, 0]]
    out = []
    for k in np.unique(lab):
        f = F[lab == k]
        e = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
        _e, cnt = np.unique(e, axis=0, return_counts=True)
        if not np.all(cnt == 2):
            continue
        a, b, c = _u[f[:, 0]], _u[f[:, 1]], _u[f[:, 2]]
        out.append(abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum())) / 6.0)
    return out


def _vertex_graph(F: np.ndarray, n: int):
    from scipy.sparse import coo_matrix
    i = np.concatenate([F[:, 0], F[:, 1], F[:, 2]])
    j = np.concatenate([F[:, 1], F[:, 2], F[:, 0]])
    return coo_matrix((np.ones(len(i)), (i, j)), shape=(n, n))


def body_volumes_m3(ws: Path, tri_file: bool) -> list[float]:
    """Each solid body of the part (m3): the CAD's solids as the fluid build read them (bodyfit_fluid.json), else (a
    triangle file, or no build) the closed pieces of the run's staged surface (input.stl)."""
    try:
        rec_p = Path(ws) / "bodyfit_fluid.json"
        if not tri_file and rec_p.exists():
            got = [float(v) for v in json.loads(rec_p.read_text()).get("solid_volumes_m3") or [] if _f(v)]
            if got:
                return got
        from meshpipeline.cad.stl_io import read_stl_triangles
        skin = Path(ws) / "input.stl"
        return closed_shell_volumes(read_stl_triangles(skin)) if skin.exists() else []
    except Exception:  # noqa: BLE001 - a fact not read is not judged
        logger.info("bodyfit internal (%s): the part's bodies were not read", RULE_REGION_SANITY, exc_info=True)
        return []


def facts_of(ws: Path, state, rec: dict, fluid: dict) -> dict:
    """INT-tmp41's facts for the fluid region the run is about to mesh (`rec` the staging record, `fluid` the fluid
    record, as internal.drive holds them)."""
    from meshpipeline.engines.bodyfit import internal as I
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    ws = Path(ws)
    state = state or {}
    openings = rec.get("openings") or {}
    roles = {str(k): str(v) for k, v in (rec.get("roles") or {}).items()}
    lids = {}
    for n, o in openings.items():
        a = I.lid_frame(I._lid(ws, rec, n), None)[2]
        lids[str(n)] = a or float(o.get("flow_area") or o.get("area") or 0.0)
    marks = {str(p.get("name")): mark_area_m2(p) for p in (state.get("intake_patches") or [])
             if isinstance(p, dict) and str(p.get("name")) in openings}
    spaces = [list(sp.get("openings") or []) for sp in fluid.get("spaces") or [] if isinstance(sp, dict)]
    v = sum(float(sp.get("volume_m3") or 0.0) for sp in fluid.get("spaces") or [] if isinstance(sp, dict)) \
        or _f(fluid.get("volume_m3"))
    wall_rel = (rec.get("stls") or {}).get("wall")
    kernel = bool(fluid.get("ok")) and not fluid.get("triangle_wall") and not fluid.get("inside_wrap") \
        and (ws / "bodyfit_fluid.brep").exists()
    wall = None
    if kernel:
        wall = I.solid_wall_area(ws)
    elif rec.get("wall_bounds_fluid") and wall_rel:
        from meshpipeline.cad.stl_io import read_stl_triangles
        wall = tri_area(read_stl_triangles(I._abs(ws, str(wall_rel)))) or None
        if not v:
            v = I.closed_volume(I._boundary_triangles(ws)) or None
    tri_file = not (ws / CAD_RECORD).exists()
    mouths = sum(float(a) for a in lids.values() if _f(a))
    return {"fluid_m3": v, "wall_m2": wall, "part_inside_m3": part_inside_m3(ws / "input.stl"),
            "mouths_over_wall": round(mouths / wall, 3) if wall and mouths else None,
            "body_m3": body_volumes_m3(ws, tri_file), "input_kind": str(state.get("input_kind") or ""),
            "lids_m2": lids, "marks_m2": {k: a for k, a in marks.items() if a}, "spaces": spaces, "roles": roles}


def check(ws: Path, state, rec: dict, fluid: dict) -> dict:
    """INT-tmp41 on the fluid region built: its facts, its problems, the record written (REGION_FILE). Never raises."""
    ws = Path(ws)
    try:
        facts = facts_of(ws, state, rec, fluid)
    except Exception:  # noqa: BLE001 - the check never ends a run
        logger.warning("bodyfit internal (%s): the region's facts were not read", RULE_REGION_SANITY, exc_info=True)
        facts = {}
    problems = judge(facts)
    out = {"rule": RULE_REGION_SANITY, "facts": facts, "problems": problems, "words": headline(problems),
           **({"choices": [dict(REMARK_CHOICE)], OC.WAY_KEY: dict(REGION_WAY)} if problems else {})}
    try:
        (ws / REGION_FILE).write_text(json.dumps(out, indent=1, default=float), encoding="utf-8")
    except OSError:
        logger.warning("bodyfit internal (%s): the region record was not written", RULE_REGION_SANITY, exc_info=True)
    logger.info("bodyfit internal (%s): %s", RULE_REGION_SANITY,
                "; ".join(p["code"] for p in problems) or "the fluid region reads as the part's inside")
    return out


__all__ = ["BODY_MATCH", "FEW_PERCENT", "MAX_SOLIDS", "PATCH_SHARE_MIN", "REGION_FILE", "REGION_WAY", "REMARK_CHOICE",
           "RULE_REGION_SANITY", "body_volumes_m3", "check", "closed_shell_volumes", "facts_of",
           "headline", "judge", "mark_area_m2", "part_inside_m3"]
