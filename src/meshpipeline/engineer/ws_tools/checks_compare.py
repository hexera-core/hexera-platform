# Responsibility: Opus's checks and comparisons in the workspace (spec F6, F7): the tools `set_checks` (the part's
#   check list) and `compare_builds` (the settings and numbers that differ between builds, with same-camera pictures,
#   and its `compare` card), and the build-end hook that writes each build's measured facts, its check list and its
#   light grid payload.
# Owns: those tools' specs and handlers, the compare card's rows, the pictures' rendering from the stored payloads.
# Boundaries: Opus decides which checks apply and what a comparison means; code measures, marks and carries out. Every
#   number in a card row or a tool result is the build record's own (the ledger's facts, the payload's measures); a key
#   not measured is left out. One failing build or hook never ends a turn: each failure is logged and said plainly.
# Collaborates with: engineer/ws_registry.py (tool, prompt, hook, emit_card), application/build_ledger.py,
#   application/build_checks.py, render/surface_extras.py (the facts a payload gives), render/grid_payload.py (stored
#   payloads, the grid), engineer/pictures.py and engineer/scene.py (read only: the canvas and the cameras).
from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Mapping
from typing import Any

import numpy as np

from meshpipeline.engineer import ws_registry as R

logger = logging.getLogger(__name__)

#: the facts that are SETTINGS (what was asked) - the rest of a build's facts are measures (what came out). A key
#: another package adds and lists in /fields as a setting is read from there when that list can be read.
SETTINGS = ("engine", "base_size_mm", "growth", "layers", "first_layer_target_mm", "first_layer_planned_mm",
            "element_kind", "order", "count_target", "far_cell_mm", "y_plus_target", "worker_mode")
#: what a comparison holds at most (Compare grid: 2 to 6 builds)
MIN_BUILDS, MAX_BUILDS = 2, 6
#: card rows shown before the rest fold into "more"
CARD_ROWS = 6
PICTURE_W, PICTURE_H = 480, 360
#: camera words compare_builds takes (engineer/scene.NAMED_VIEWS)
CAMERAS = ("iso", "iso_back", "front", "back", "left", "right", "top", "bottom")


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


# ----------------------------------------------------------------------------------------------- words for numbers ----

def fmt(field: str, v: Any) -> str:
    """A fact as a user reads it: 3.4 M cells, 0.012 mm, 97.2 %. A word stays a word."""
    from meshpipeline.application.build_checks import FIELDS
    if isinstance(v, str):
        return v
    x = _num(v)
    if x is None:
        return "not measured"
    unit = FIELDS.get(field, ("", "", None))[1]
    if field in ("cells", "nodes") or (abs(x) >= 1e6 and float(x).is_integer()):
        s = f"{x / 1e6:.3g} M" if abs(x) >= 1e6 else (f"{x / 1e3:.3g} k" if abs(x) >= 1e4 else f"{int(x):,}")
    elif float(x).is_integer() and abs(x) < 1e6:
        s = f"{int(x):,}"
    else:
        s = f"{x:.3g}"
    if unit == "%":
        return f"{s} %"
    return f"{s} {unit}".strip() if unit else s


def label_of(field: str) -> str:
    from meshpipeline.application.build_checks import FIELDS
    if field in FIELDS:
        return FIELDS[field][0]
    return field.replace("_mm", "").replace("_pct", "").replace("_", " ").strip().capitalize()


def _settings_keys() -> set[str]:
    keys = set(SETTINGS)
    try:   # A1's /fields, when it is there: every key it calls a setting
        from meshpipeline.application import workspace_data as WD  # type: ignore[attr-defined]
        for f in WD.fields_list() if hasattr(WD, "fields_list") else []:
            if _get(f, "kind") == "setting":
                keys.add(str(_get(f, "key")))
    except Exception:  # noqa: BLE001 - our own list stands
        pass
    return keys


def diff(builds: list[Any]) -> tuple[list[dict], list[dict]]:
    """(settings, numbers): every fact whose value is not the same in every build, in the builds' order - {field,
    label, values: [one per build, None where that build does not carry it]}. The engine is a setting too. A fact no
    build carries is not listed; a fact every build carries with one value is not listed."""
    facts = [dict(_get(b, "facts") or {}) for b in builds]
    for f, b in zip(facts, builds, strict=True):
        if _get(b, "engine") and "engine" not in f:
            f["engine"] = _get(b, "engine")
    keys: list[str] = []
    for f in facts:
        for k in f:
            if k not in keys:
                keys.append(k)
    settings_keys = _settings_keys()
    settings, numbers = [], []
    for k in keys:
        vals = [f.get(k) for f in facts]
        shown = [v for v in vals if v is not None]
        if not shown:
            continue
        if len(shown) == len(vals) and all(_same(v, shown[0]) for v in shown):
            continue
        row = {"field": k, "label": label_of(k), "values": vals}
        (settings if k in settings_keys else numbers).append(row)
    return settings, numbers


def _same(a: Any, b: Any) -> bool:
    x, y = _num(a), _num(b)
    if x is not None and y is not None:
        return abs(x - y) <= 1e-12 * max(1.0, abs(x), abs(y))
    return a == b


def card_of(numbers: list[int], settings: list[dict], measured: list[dict],
            pictures: list[dict] | None = None) -> dict:
    """The comparison card (kind "compare", contract 8.7): a row per setting or number that differs - its label, then
    one value per build in the order asked - and the two same-camera pictures when they were made."""
    rows = [[r["label"], *(fmt(r["field"], v) for v in r["values"])] for r in settings + measured]
    title = (f"Build #{numbers[0]} vs #{numbers[1]}" if len(numbers) == 2
             else "Builds " + ", ".join(f"#{n}" for n in numbers[:-1]) + f" and #{numbers[-1]}")
    if not rows:
        rows = [["Settings and numbers", *("the same" for _ in numbers)]]
    card = {"kind": "compare", "ref": list(numbers), "title": title, "rows": rows[:CARD_ROWS],
            "more": max(0, len(rows) - CARD_ROWS), "buttons": ["show_in_viewer"]}
    if pictures:
        card["pictures"] = list(pictures)
    return card


def picture_name(numbers: list[int], measure: str | None, camera: str) -> str:
    """The stored name of a comparison's pictures (render/grid_payload.PICTURE_NAME): the builds, measure, camera."""
    kept = "".join(ch if ch.isascii() and ch.isalnum() else "_" for ch in str(measure or "plain").lower())
    slug = "_".join(p for p in kept.split("_") if p)[:40] or "plain"
    return f"n{'_'.join(str(int(n)) for n in numbers)}-{slug}-{camera}"


def picture_url(sid: str, n: int, name: str) -> str:
    return f"/api/v1/parts/{sid}/builds/{int(n)}/compare/{name}.png"


# ------------------------------------------------------------------------------------------------ the pictures ----

#: the two ramps (spec F5): shape measures stone -> amber -> crimson; size-type graphite -> stone -> cream
_SHAPE = np.array([[175, 174, 162], [214, 150, 60], [210, 19, 25]], float)
_SIZE = np.array([[58, 58, 56], [175, 174, 162], [226, 224, 212]], float)
_PLAIN = np.array([200, 202, 198], float)


def _ramp(t: np.ndarray, stops: np.ndarray) -> np.ndarray:
    t = np.clip(np.nan_to_num(t, nan=0.0), 0.0, 1.0) * (len(stops) - 1)
    i = np.minimum(t.astype(int), len(stops) - 2)
    f = (t - i)[:, None]
    return stops[i] * (1 - f) + stops[i + 1] * f


def _triangles_mm(surface: Mapping, measure: str | None) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    """(points mm, triangles, the measure's value on each triangle or None) over every drawn patch."""
    from meshpipeline.render.grid_payload import _faces_of_patch
    from meshpipeline.render.surface_extras import is_domain_side, mm_per, unb64f32
    k = mm_per(surface.get("mesh_units"))
    rows = ((surface.get("quality_fields") or {}).get("patches")) or {}
    Ps, Ts, Vs, base, any_v = [], [], [], 0, False
    for p in surface.get("patches") or ():
        if not isinstance(p, Mapping) or p.get("encloses_domain") or is_domain_side(str(p.get("name") or ""),
                                                                                    str(p.get("type") or "")):
            continue   # the box around a flow and its ground hide the part, as the viewer hides them
        got = _faces_of_patch(p)
        if got is None:
            continue
        pts, tris, owner = got
        Ps.append(pts * k)
        Ts.append(tris + base)
        base += len(pts)
        v = np.full(len(tris), np.nan)
        b64 = (rows.get(str(p.get("name"))) or {}).get(f"{measure}_b64") if measure else None
        if b64:
            arr = unb64f32(b64).astype(np.float64)
            if len(arr) and owner.max() < len(arr):
                v = arr[owner]
                any_v = True
        Vs.append(v)
    if not Ps:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), None
    return np.concatenate(Ps), np.concatenate(Ts), (np.concatenate(Vs) if any_v else None)


def pictures(surfaces: list[Mapping], *, measure: str | None = None, camera: str = "iso") -> tuple[list[bytes], dict]:
    """Same-camera pictures of each surface (PNG bytes): one camera and one frame for all (the union of their
    boxes), one colour range for the measure when they carry it. (pictures, what they show)."""
    from meshpipeline.engineer import pictures as PIC
    from meshpipeline.engineer.scene import named_camera, view_basis
    drawn = [_triangles_mm(s, measure) for s in surfaces]
    live = [d for d in drawn if len(d[1])]
    if not live:
        return [], {}
    lo = np.min([d[0].min(axis=0) for d in live], axis=0)
    hi = np.max([d[0].max(axis=0) for d in live], axis=0)
    box = [*lo.tolist(), *hi.tolist()]
    cam = camera if camera in CAMERAS else "iso"
    basis = {**view_basis(named_camera(cam, box), box), "source": f"the {cam} view"}
    corners = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    vals = [d[2] for d in drawn if d[2] is not None]
    rng = None
    if measure and vals:
        allv = np.concatenate([v[np.isfinite(v)] for v in vals])
        if len(allv):
            rng = (float(np.percentile(allv, 1)), float(np.percentile(allv, 99)))
    from meshpipeline.render.surface_extras import NEW_FACE_METRICS
    stops = _SIZE if (measure in NEW_FACE_METRICS) else _SHAPE
    out = []
    for X, T, v in drawn:
        cv = PIC.Canvas(basis, corners, PICTURE_W, PICTURE_H)
        if len(T):
            if rng is not None and v is not None:
                t = (v - rng[0]) / max(rng[1] - rng[0], 1e-30)
                col = _ramp(t, stops)
                col[~np.isfinite(v)] = _PLAIN
            else:
                col = np.tile(_PLAIN, (len(T), 1))
            cv.triangles(X, T, col, np.arange(len(T)))
        out.append(PIC.png(cv.img))
    info: dict[str, Any] = {"camera": basis["source"]}
    if rng is not None:
        info["colour"] = f"{measure} from {rng[0]:.3g} to {rng[1]:.3g} (1st to 99th percentile over both)"
    return out, info


# --------------------------------------------------------------------------------------------------- the tools ----

def _ledger():
    from meshpipeline.application import build_ledger as L
    return L


SET_CHECKS_SPEC = {"type": "function", "function": {
    "name": "set_checks",
    "description": (
        "The part's check list: what every build of this part is checked against (shown on each build and on plots, "
        "and used to pick a study's best). Set it from the user's words ('keep cells under 2 M' -> cells <= 2000000). "
        "Each check reads one build fact: cells, nodes, worst_shape, under_floor, base_size_mm, growth, layers, "
        "first_layer_mm, size_min_mm, size_median_mm, size_max_mm, layer_cover_pct, y_plus_est_max (the y+ estimate "
        "from the flow speed), cad_gap_max_mm, cells_across_min. A build that did not measure a fact shows that check as "
        "not measured, never passed. An empty list goes back to Hexera's own limits (the result says them). Shape "
        "limits that the mesher must keep stay with set_quality_limits; a check only reads the built figure."),
    "parameters": {"type": "object", "properties": {"checks": {"type": "array", "items": {
        "type": "object", "properties": {
            "name": {"type": "string", "description": "the words on the row, e.g. 'Cells'"},
            "field": {"type": "string"}, "op": {"type": "string", "enum": ["<=", ">=", "<", ">", "=="]},
            "limit": {"type": "number"},
            "measure": {"type": "string", "description": "the viewer measure that shows it, if any"}},
        "required": ["field", "op", "limit"]}}}, "required": ["checks"]}}}


@R.tool(SET_CHECKS_SPEC, lists=("talk", "running"), roles=("lead",))
async def set_checks(session, args: Mapping) -> dict:
    # the ledger's blocking calls and every build's re-check run off Opus's loop
    return await asyncio.to_thread(_set_checks, session, args)


def _set_checks(session, args: Mapping) -> dict:
    from meshpipeline.application import build_checks as BC
    sid = str(session.session_id)
    L = _ledger()
    known: set[str] = set()
    try:
        for b in L.list_builds(sid) or []:
            known.update(str(k) for k in (_get(b, "facts") or {}))
    except Exception:  # noqa: BLE001 - the words list stands
        logger.info("set_checks: builds not read - session=%s", sid, exc_info=True)
    kept, refused = BC.clean_specs(args.get("checks"), known)
    if refused and not kept and args.get("checks"):
        return {"refused": refused, "hexera_limits": BC.default_facts()}
    L.set_part_checks(sid, kept)
    n = BC.recheck_part(sid)
    out: dict[str, Any] = {"checks": kept or BC.default_facts(), "builds_rechecked": n}
    if not kept:
        out["note"] = "No list of the part's own: each build is checked against Hexera's own limits that apply."
    if refused:
        out["refused"] = refused
    return out


COMPARE_SPEC = {"type": "function", "function": {
    "name": "compare_builds",
    "description": (
        "Compare 2 to 6 builds of this part: the settings that differ (one value per build), the measured numbers that "
        "differ, and same-camera pictures of the first two (coloured by `measure` when given: size, first_layer_mm, "
        "y_plus_est, layers, cad_gap_mm, or a shape measure the builds carry). A comparison card with those rows goes "
        "into the chat; say in your own words what matters. Open the grid with show(window='compare', builds=[...])."),
    "parameters": {"type": "object", "properties": {
        "numbers": {"type": "array", "items": {"type": "integer"}, "description": "build numbers, e.g. [2, 4]"},
        "measure": {"type": "string"},
        "camera": {"type": "string", "enum": list(CAMERAS)}},
        "required": ["numbers"]}}}


@R.tool(COMPARE_SPEC, lists=("look", "talk", "running"), roles=("lead",))
async def compare_builds(session, args: Mapping):
    sid = str(session.session_id)
    nums: list[int] = []
    for x in args.get("numbers") or []:
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n not in nums:
            nums.append(n)
    if not MIN_BUILDS <= len(nums) <= MAX_BUILDS:
        return {"refused": f"compare takes {MIN_BUILDS} to {MAX_BUILDS} build numbers; got {len(nums)}"}
    L = _ledger()
    builds, missing = [], []
    for n in nums:
        b = await L.aget_build(sid, n)
        (builds.append(b) if b is not None else missing.append(n))
    if missing:
        return {"refused": "no build " + ", ".join(f"#{n}" for n in missing) + " on this part"}
    settings, numbers = diff(builds)
    result: dict[str, Any] = {"builds": nums, "settings": settings, "numbers": numbers}
    measure = str(args.get("measure") or "").strip() or None
    camera = str(args.get("camera") or "iso")
    camera = camera if camera in CAMERAS else "iso"
    linked: list[dict] = []
    try:
        from meshpipeline.application import build_mesh as BM
        from meshpipeline.engineer import pictures as PIC
        from meshpipeline.engineer.drawing import drawn
        # (a family or study build has no job: its mesh is kept under its study, application/build_mesh)
        surfs, meshes = [], []
        for b in builds[:2]:
            m = BM.mesh_of(b)
            meshes.append(m)
            surfs.append(await BM.astored_grid(m) if m is not None else None)
        if all(surfs):
            pngs, info = await asyncio.to_thread(drawn, pictures, surfs, measure=measure, camera=camera)
            urls = [PIC.data_url(p) for p in pngs]
            result["pictures"] = [f"#{n}, {info.get('camera')}" for n in nums[:len(pngs)]]
            if info.get("colour"):
                result["pictures_colour"] = info["colour"]
            name = picture_name(nums[:2], measure, camera)
            for n, m, png, url in zip(nums, meshes, pngs, urls, strict=False):
                try:   # the card links the stored picture; inline only when it could not be stored
                    await asyncio.to_thread(BM.put_compare_picture, m, name, png)
                    linked.append({"url": picture_url(sid, n, name), "caption": f"Build #{n}"})
                except Exception:  # noqa: BLE001
                    logger.warning("compare_builds: picture not stored - %s", m.label if m else n, exc_info=True)
                    linked.append({"url": url, "caption": f"Build #{n}"})
        else:
            result["pictures_missing"] = "a build compared has no stored mesh to picture"
    except Exception:  # noqa: BLE001 - a picture is a look; the numbers stand without it
        logger.warning("compare_builds: pictures not made - session=%s", sid, exc_info=True)
        result["pictures_missing"] = "the pictures could not be made; the numbers stand"
    card = card_of(nums, settings, numbers, linked)
    try:
        R.emit_card(sid, card)
        result["card"] = "shown in the chat"
    except Exception:  # noqa: BLE001 - the card is a view of the result; the result stands
        logger.warning("compare_builds: card not sent - session=%s", sid, exc_info=True)
    # the pictures reach the user on the card; a registered tool's result is a dict (engineer/session._call_registered)
    return result


R.prompt(
    "CHECKS AND COMPARISONS. The part has one check list (set_checks); every build is marked against it: passed, "
    "failed, or not measured when the build did not measure that fact (never passed). Hexera's own limits are facts "
    "you may adopt, not rules: a flow mesh up to 20 M cells needs no question. compare_builds(numbers, measure) gives "
    "the settings and numbers that differ and same-camera pictures; its card goes into the chat, and you say what "
    "matters. Say 'y+ estimate' for y_plus_est: it comes from the flow speed, not a solve.",
    roles=("lead",))


# ------------------------------------------------------------------------------------------ the build-end hook ----

async def measure_build(session_id: str, job_id: str) -> dict:
    """Facts from the job's stored payload into its build (add_facts), its light grid made and cached, and its check
    list written. {"build": n, "facts": {...}, "checks": [...]} - or {} when no build of the part has that job."""
    L = _ledger()
    from meshpipeline.application import build_checks as BC
    from meshpipeline.render.grid_payload import stored_grid, viewer_payload
    from meshpipeline.render.surface_extras import summary_facts
    number = None
    for b in await L.alist_builds(session_id) or []:
        if str(_get(b, "job_id") or "") == str(job_id):
            number = int(_get(b, "number"))
    if number is None:
        return {}
    facts: dict = {}
    try:
        data = await viewer_payload(str(job_id))
        surface = (data or {}).get("surface")
        if surface:
            facts = summary_facts(surface)
            if facts:
                await L.aadd_facts(session_id, number, facts)
            await stored_grid(str(job_id), surface=surface)
            from meshpipeline.render import plot_spreads as PS
            await PS.of_job(str(job_id), surface=surface)
    except Exception:  # noqa: BLE001 - the build keeps the facts it has; its checks are still written
        logger.warning("build measures not read - session=%s job=%s", session_id, job_id, exc_info=True)
    checks = await asyncio.to_thread(BC.check_build, session_id, number)
    return {"build": number, "facts": facts, "checks": checks or []}


# Both hook points await an async hook (ws_registry.job_ended and the session's after_build use run_hooks_async).

@R.hook("job_end")
async def _on_job_end(job_id, session_id):
    if job_id and session_id:
        return await measure_build(str(session_id), str(job_id))
    return None


@R.hook("after_build")
async def _on_after_build(session, build):
    job = _get(build, "job_id")
    if job:
        return await measure_build(str(session.session_id), str(job))
    return None


__all__ = ["CAMERAS", "COMPARE_SPEC", "SET_CHECKS_SPEC", "card_of", "compare_builds", "diff", "fmt", "measure_build",
           "picture_name", "picture_url", "pictures", "set_checks"]
