# Responsibility: SHELL MESHING ON THE FEA STAGE, ONLY WHEN THE USER SAID IT (SHSTAGE-2..5). Words the user wrote
# (application/mesh_as, purpose_map: "shell", "mid-surface", "plate elements", "CQUAD4", "S4", "SHELL181" ...) are
# the only way to a shell: plain "FEA" is a solid mesh, exactly as before shell existed. When they asked for a
# shell, this runs the shell check of the part in the geometry-check worker (cad/shell_preview in a process of its
# own, up to SHELL_CHECK_LIMIT_S), keeps a short summary of it, and says what the stage shows: the mid-surface,
# what is not in the shell and where plates do not meet - and settles the choice when the user presses Proceed, so
# the run never waits on the user.
# Boundaries: never guesses or suggests a shell - no recommendation, no pick on the stage. A shell asked for on a
# part nothing can be made of (a triangle file, a part with no thin wall) is meshed solid, said in one sentence;
# never a refusal. The view functions are pure.
# Collaborates with: cad/shell_preview.py (the extraction and the drawing), application/geometry_check.py (the
# store, the upload's reading, the FEA naming that starts this), application/fea_check.py (the FEA view this
# joins), api/v1/geometry.py (serves the view and the drawing, starts a check asked for later, settles it),
# application/pipeline_run.py (reads the settled choice into the run), engines/fea_driver.py (meshes the shell),
# contracts/geometry_check.py (the worker seam), ui/js/render/fea_form.js and ui/js/viewer/geometry_stage.js.
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from meshpipeline.application import purpose_map as pm

logger = logging.getLogger(__name__)

#: The stored shell check, under the session's geometry check (geometry_check.check_object_key).
STATUS_FILE = "shell/status.json"
RECORD_FILE = "shell/shell.json"
SURFACE_FILE = "shell/midsurface.brep"
OVERLAY_FILE = "shell/overlay.json"
#: SHSTAGE-n (card size): what the shell plan counts from (cad/shell_preview.PLAN_FILE, written by the child), kept for a size
#: typed later
PLAN_FILE = "shell/plan_inputs.json"
PLAN_INPUTS = "plan_inputs.json"
#: Its states.
MEASURING, READY, UNAVAILABLE = "measuring", "ready", "unavailable"
#: BACKGROUND MID-SURFACE (the cofounder's call, 8 Dec): the extraction starts as soon as the user picks FEA - not at
#: upload - or says shell / mid-surface, in the background: nothing new on the stage (view_for shows a check only for
#: a said shell), the steps that need it just finish sooner - the check, the preview and the run reuse the one result
#: (cad/shell_cache: the same faces and settings). A part that then goes CFD or solid stops it quietly (cancel_quietly).
BACKGROUND_ON_FEA = True
#: the status of a check stopped that way (as if never started: a shell said later starts it again)
CANCELLED = "cancelled"
#: a stop asked for: {"run": the check's run token}; the worker reads it while the extraction runs
CANCEL_FILE = "shell/cancel.json"
#: how often the worker reads it, seconds
CANCEL_POLL_S = 2.0
#: SHSTAGE-2: the shell check's own time limit, seconds. The extraction takes up to about ten minutes on the
#: biggest parts of the training corpus (sh0020/21: 528 s); past this the stage says the mid-surface could not be
#: drawn, and the run still makes the shell itself.
SHELL_CHECK_LIMIT_S = 900
#: ... and a check still "measuring" this long after it started is read as stopped (a worker that died).
STALE_AFTER_S = SHELL_CHECK_LIMIT_S + 300
#: The CAD formats a mid-surface is extracted from (a triangle file has no faces to pair).
CAD_FORMATS = ("step", "stp", "iges", "igs", "brep", "3dm")  # a Rhino model is read as CAD

QUESTION = "Mesh as"
SHELL_LABEL = "Shell: the mid-surface, meshed with plate elements"
SOLID_LABEL = "Solid"
MEASURING_WORDS = "Making the mid-surface. This can take a few minutes; you can proceed now."
SAID_SHELL = "You asked for a shell mesh."
#: A shell asked for that cannot be made: one plain sentence each, and the part is meshed solid (never a refusal)
TRIANGLES_WHY = ("You asked for a shell, but this file is triangles with no faces to find the mid-surface on, so it "
                 "is meshed as a solid.")
NOTHING_TO_SHELL = "You asked for a shell, but this part has no plate or thin wall to make one from, so it is meshed as a solid."
NOTHING_TO_SHELL_DETAIL = ("You asked for a shell, but this part has no plate or thin wall to make one from ({detail}), "
                           "so it is meshed as a solid.")
#: The check could not draw the mid-surface: the run makes the shell itself (engines/fea_driver.shell_pass)
NOT_DRAWN = "The mid-surface could not be drawn here ({reason}); the run still meshes the part as a shell."


def key(session_id: str, name: str) -> str:
    from meshpipeline.application.geometry_check import check_object_key

    return check_object_key(session_id, name)


def _store_json(object_key: str, payload: dict) -> None:
    from meshpipeline.application.geometry_check import _store_json as store

    store(object_key, payload)


def read_status(session_id: str) -> dict | None:
    """The stored shell check's status (with its summary once ready), or None before it was started."""
    from meshpipeline.contracts.object_storage import ObjectNotFound, get_object_store

    try:
        got = json.loads(get_object_store().get_bytes(object_key=key(session_id, STATUS_FILE)))
    except ObjectNotFound:
        return None
    return got if isinstance(got, dict) else None


def is_cad(facts: dict | None) -> bool:
    """Whether the upload is a CAD file a mid-surface can be extracted from (not a triangle file)."""
    f = facts or {}
    return (str(f.get("source_format") or "").lower() in CAD_FORMATS
            and (f.get("validity") or {}).get("kind") != "triangles")


# ------------------------------------------------------------------------------------------------ the worker


def start(session_id: str, owner_id: str, *, facts: dict | None, interpretation: dict | None) -> bool:
    """SHSTAGE-2: start the shell check of an FEA part the user asked to mesh as a shell (wants_shell): the
    status says "measuring" at once (the stage shows it), and the worker runs it. A triangle file is not
    checked (no faces to pair). Only ever called for a said shell: a solid FEA part costs no worker time."""
    if not is_cad(facts):
        _store_json(key(session_id, STATUS_FILE), {"status": UNAVAILABLE, "reason": "triangles",
                                                   "written_at": time.time()})
        return False
    import uuid

    from meshpipeline.contracts import geometry_check as seam

    _store_json(key(session_id, STATUS_FILE), {"status": MEASURING, "started_at": time.time(),
                                               "written_at": time.time(), "run": uuid.uuid4().hex})
    if not seam.enqueue_shell_check(session_id=session_id, owner_id=owner_id, interpretation=interpretation):
        _store_json(key(session_id, STATUS_FILE), {"status": UNAVAILABLE, "reason": "the shell check is not set up "
                                                   "on this deployment", "written_at": time.time()})
        return False
    return True


def run_shell_check(*, session_id: str, owner_id: str = "", interpretation: dict | None = None) -> dict:
    """The worker task body: read the upload as the FEA measurement reads it (the same coordinates, so the
    drawing lands on the stage's part), extract and draw it in a child process, store what it wrote and a
    short summary. Never raises: a check that cannot run says why (the run still makes the shell)."""
    from meshpipeline.application import geometry_check as gc
    from meshpipeline.contracts.object_storage import get_object_store

    started = time.time()
    run_token = str((_status_of(session_id) or {}).get("run") or "")
    try:
        stored = gc.read_check(session_id) or {}
        with tempfile.TemporaryDirectory(prefix="shell_check_") as tmp:
            work = Path(tmp)
            cad, mm_per_unit = _cad_of(stored, interpretation, work)
            out = work / "out"
            proc = _preview(cad, out, mm_per_unit, session_id, run_token)
            if proc is None:
                # BACKGROUND MID-SURFACE: stopped quietly (the part went CFD or solid); its status already says so
                logger.info("shell check stopped (the part is not a shell now) - session=%s", session_id)
                return {"status": CANCELLED}
            if proc.returncode != 0 or not (out / "shell.json").exists():
                raise RuntimeError(f"the shell check stopped (exit {proc.returncode}): {proc.stderr[-300:]}")
            record = json.loads((out / "shell.json").read_text())
            drawn = json.loads((out / "overlay.json").read_text())
            store = get_object_store()
            store.upload_file(local_path=out / "shell.json", object_key=key(session_id, RECORD_FILE))
            store.upload_file(local_path=out / "midsurface.brep", object_key=key(session_id, SURFACE_FILE))
            store.upload_file(local_path=out / "overlay.json", object_key=key(session_id, OVERLAY_FILE))
            _keep_for_run(store, owner_id, out)
            # SHSTAGE-n (card size): the shell plan's inputs, kept for a size typed later; its count with nothing typed in the
            # summary the stage reads
            inputs = _read_json_file(out / PLAN_INPUTS)
            if inputs is not None:
                store.upload_file(local_path=out / PLAN_INPUTS, object_key=key(session_id, PLAN_FILE))
        status = {"status": READY, "written_at": time.time(), "seconds": round(time.time() - started, 1),
                  # the unit it was read in (the naming's): a unit corrected later re-reads its lengths
                  "scale_to_m": float(mm_per_unit) / 1000.0, "mm_per_unit": float(mm_per_unit),
                  "summary": {**summarise(record, drawn), "plan": plan_count(inputs)}}
    except subprocess.TimeoutExpired:
        status = {"status": UNAVAILABLE, "reason": "it took longer than the time allowed",
                  "written_at": time.time(), "seconds": round(time.time() - started, 1)}
    except Exception as exc:  # noqa: BLE001 - said on the stage; the run still makes the shell
        logger.warning("shell check failed - session=%s (%s: %s)", session_id, type(exc).__name__, str(exc)[:300])
        status = {"status": UNAVAILABLE, "reason": f"the part could not be read for it ({type(exc).__name__})",
                  "written_at": time.time(), "seconds": round(time.time() - started, 1)}
    _store_json(key(session_id, STATUS_FILE), status)
    logger.info("shell check %s - session=%s in %.1fs", status["status"], session_id, time.time() - started)
    return {"status": status["status"]}


def _preview(cad: Path, out: Path, mm_per_unit: float, session_id: str, run_token: str):
    """cad/shell_preview in a child, stopped at SHELL_CHECK_LIMIT_S (subprocess.TimeoutExpired, as before) or - None -
    when this check is cancelled (cancel_quietly) while it runs."""
    proc = subprocess.Popen([sys.executable, "-m", "meshpipeline.cad.shell_preview", str(cad), str(out),
                             repr(float(mm_per_unit))], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    end = time.monotonic() + SHELL_CHECK_LIMIT_S
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=CANCEL_POLL_S)
                return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
            except subprocess.TimeoutExpired:
                pass
            if run_token and _cancelled(session_id, run_token):
                return None
            if time.monotonic() >= end:
                raise subprocess.TimeoutExpired(proc.args, SHELL_CHECK_LIMIT_S)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()


def _cancelled(session_id: str, run_token: str) -> bool:
    try:
        from meshpipeline.contracts.object_storage import get_object_store

        got = json.loads(get_object_store().get_bytes(object_key=key(session_id, CANCEL_FILE)))
    except Exception:  # noqa: BLE001 - none asked for (or unreadable): it runs on
        return False
    return isinstance(got, dict) and str(got.get("run") or "") == run_token


def cancel_quietly(session_id: str) -> bool:
    """BACKGROUND MID-SURFACE: the part went CFD or solid - a check still measuring is stopped (its worker reads the
    stop within CANCEL_POLL_S) and its status set CANCELLED, as if never started. Nothing is said. True when one was
    stopped; never raises."""
    try:
        status = _status_of(session_id) or {}
        if status.get("status") != MEASURING:
            return False
        _store_json(key(session_id, CANCEL_FILE), {"run": str(status.get("run") or ""), "written_at": time.time()})
        _store_json(key(session_id, STATUS_FILE), {"status": CANCELLED, "written_at": time.time()})
        return True
    except Exception as exc:  # noqa: BLE001 - not stopped: it ends by itself, unseen
        logger.info("shell check: not stopped (%s)", type(exc).__name__)
        return False


def _keep_for_run(store, owner_id: str, out: Path) -> None:
    """BACKGROUND MID-SURFACE: the check's extraction kept as the owner's copy (cad/shell_cache keep_remote), where the
    run finds it by the part's faces (engines/fea_driver.fetch_kept_shell). Never raises."""
    from meshpipeline.cad import shell_cache as SC

    try:
        finger = (out / SC.LOCATOR_FILE).read_text().strip()
    except OSError:
        return
    SC.keep_remote(store, SC.remote_prefix(owner_id, finger), out)


def _read_json_file(path: Path) -> dict | None:
    try:
        got = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def plan_count(inputs: dict | None, requirements: dict | None = None, target: dict | None = None) -> dict | None:
    """SHSTAGE-n (card size): the shell plan's element count on the kept inputs - the shell mesh's own planning function
    (engines/gmsh/shell_adapter.planned_elements, the one the run's "about N elements planned" comes from); None when
    there are none. Never raises."""
    if not isinstance(inputs, dict):
        return None
    try:
        from meshpipeline.engines.gmsh.shell_adapter import planned_elements

        return planned_elements(inputs, requirements=requirements, target=target)
    except Exception as exc:  # noqa: BLE001 - no estimate: the card says the shell is sized when it runs
        logger.warning("shell check: the shell plan was not counted (%s: %s)", type(exc).__name__, str(exc)[:200])
        return None


def plan_inputs_of(session_id: str) -> dict | None:
    """The shell plan's kept inputs (PLAN_FILE), or None. Never raises."""
    from meshpipeline.contracts.object_storage import get_object_store

    try:
        got = json.loads(get_object_store().get_bytes(object_key=key(session_id, PLAN_FILE)))
    except Exception:  # noqa: BLE001 - none kept
        return None
    return got if isinstance(got, dict) else None


def _cad_of(stored: dict, interpretation: dict | None, work: Path) -> tuple[Path, float]:
    """The upload as a CAD file and its millimetres per unit, read as the FEA measurement reads it."""
    from meshpipeline.application import geometry_check as gc
    from meshpipeline.cad.ingest import canonicalise
    from meshpipeline.cad.normalise import occ_scale_transform
    from meshpipeline.contracts.geometry_source import GeometryInterpretationRef, GeometrySourceRef
    from meshpipeline.contracts.intake_formats import GeometryKind

    ref = GeometrySourceRef.from_payload(stored["source"])
    interp_ref = GeometryInterpretationRef.from_payload(interpretation) if interpretation else None
    fetched = gc._fetch(ref, work)
    canonical = canonicalise(fetched, work, stem="geometry", ecxml_form="placed")
    if canonical.kind is not GeometryKind.cad:
        raise ValueError("not a CAD file")
    prepared, _note = gc._prepared_coordinates(canonical.path, interp_ref, ref)
    return canonical.path, 1000.0 * float(occ_scale_transform(prepared).ScaleFactor())


def _r(v, n: int = 3):
    return None if v is None else round(float(v), n)


def summarise(record: dict, drawn: dict | None = None) -> dict:
    """What the stage needs of the shell record, kept small (the record itself is stored apart): the bodies'
    verdicts, the thin-wall share by area, the walls, every region that stays solid with its reason and place,
    and where the plates do not meet. Lengths in the record's millimetres."""
    drawn = drawn or {}
    places = drawn.get("solid_at_mm") or {}
    pairs = {str(p.get("id")): p for p in record.get("pairs") or []}
    faces = {str(f.get("face")): f for f in record.get("faces") or []}
    walls = [float(p["thickness_mm"]) for p in pairs.values() if p.get("shell") and p.get("thickness_mm")]
    bodies, area, thin = [], 0.0, 0.0
    regions: list[dict] = []
    for row in record.get("bodies") or []:
        body, verdict = str(row.get("body")), str(row.get("verdict") or "solid")
        a = float(row.get("area_mm2") or 0.0)
        area += a
        thin += a * float(row.get("shell_area_share") or 0.0)
        bodies.append({"body": body, "verdict": verdict})
        if verdict == "solid":
            regions.append({"body": body, "whole": True, "why": str(row.get("why") or ""),
                            "at_mm": places.get(body)})
        for k, reg in enumerate(row.get("solid_regions") or [], start=1):
            names = [str(n) for n in reg.get("faces") or []]
            # a "thickness" only when the two faces are a wall: as wide as they are apart at least. Two small
            # faces far apart (a bar's two end caps) are a length, not a thickness - no number is said then
            thick = sorted({float(pairs[p]["thickness_mm"]) for n in names for p in (faces.get(n) or {}).get("pairs") or []
                            if p in pairs and _is_wall(pairs[p])})
            regions.append({"body": body, "whole": False, "faces": names[:12], "n_faces": len(names),
                            "thick_mm": _r(thick[0]) if thick else None, "at_mm": places.get(f"{body}:{k}")})
    # SHSTAGE-9: what the shell mesh has no elements for - each region's size and shares (cad/shell_words.left_out
    # reads the bodies in the same order as above), and the totals
    from meshpipeline.cad.shell_words import left_out

    lo = left_out(record)
    for reg, got in zip(regions, lo.get("regions") or [], strict=False):
        reg.update({k: got[k] if k == "size_mm" else _r(got[k]) for k in ("size_mm", "volume_share", "area_share")
                    if got.get(k) is not None})
    opened = [q for row in record.get("sewn") or [] for q in row.get("open_at_mm") or []]
    groups = [{"body": g.get("body"), "at_mm": (g.get("at_mm") or [None])[0]} for g in record.get("fallback_regions") or []]
    return {"bodies": bodies, "share": _r(thin / area) if area > 0 else 0.0,
            "t_min_mm": _r(min(walls)) if walls else None, "t_max_mm": _r(max(walls)) if walls else None,
            "solid_regions": regions[:50], "solid_more": max(0, len(regions) - 50),
            "open_edges": len(opened), "open_places": groups[:50] or [{"at_mm": q} for q in opened[:50]],
            "open_at_mm": opened[:400], "connected": bool((record.get("checks") or {}).get("connected", True)),
            "complete": bool(record.get("complete", False)), "notes": list(record.get("notes") or [])[:6],
            "left_out": {k: v for k, v in lo.items() if k != "regions"},
            # MIXED-15: the shell run will keep the thick regions as solid in the same mesh (MIXED-12)
            "keeps_thick": _keeps_thick(record),
            # NOTE-spec8: the bodies with no plate the shell run of an assembly keeps as solid beside the shells
            "keeps_bodies": _keeps_bodies(record),
            # SHELL-23: the walls that are a shell only because the user asked (short for their thickness): the
            # stage says one line of advice from these rows, in the unit it shows
            "short_walls": [{k: r.get(k) for k in ("body", "sheet", "thickness_mm", "span_mm", "width_mm", "span_walls",
                                                   "width_walls")} for r in (record.get("short_walls") or [])[:200]],
            "overlay": bool(drawn.get("triangles")), "t_min_drawn_mm": drawn.get("t_min"),
            "t_max_drawn_mm": drawn.get("t_max")}


# ------------------------------------------------------------------------------------------------ the stage


def _keeps_bodies(record: dict) -> list[str]:
    """NOTE-spec8: the bodies with no plate a shell run of this assembly keeps as solid beside the shells
    (engines/shell_run.solid_bodies_to_keep), by the names the record gives them."""
    from meshpipeline.engines import shell_run

    return list(shell_run.solid_bodies_to_keep(record)) if shell_run.KEEP_SOLID_BODIES else []


#: NOTE-spec8: what the stage and the plan say of the bodies a shell run keeps solid
KEPT_BODIES_WORDS = "{names} {verb} kept as solid elements in the same mesh: no wall of {them} is a plate."


def _names_of(names: list[str]) -> str:
    names = [str(n) for n in names]
    if len(names) <= 3:
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"{len(names)} parts ({', '.join(names[:3])} and more)"


def kept_bodies_words(names: list[str]) -> str:
    """NOTE-spec8: one sentence naming the bodies kept solid ("" when none)."""
    if not names:
        return ""
    many = len(names) > 1
    return KEPT_BODIES_WORDS.format(names=_names_of(names), verb="are" if many else "is", them="them" if many else "it")


def _kept_and_left(summary: dict) -> tuple[str, str]:
    """(the sentence for the bodies the run keeps solid, the sentence for what else a shell has no elements for) -
    each "" when there is none. The left-out sentence counts only what is really left out (its share recomputed)."""
    from meshpipeline.cad.shell_words import kept_words, left_out_words

    kept = [str(b) for b in summary.get("keeps_bodies") or []]
    regions = list(summary.get("solid_regions") or [])
    rest = [r for r in regions if not (r.get("whole") and str(r.get("body")) in kept)]
    lo = dict(summary.get("left_out") or {})
    if kept:
        shares = [r.get("volume_share") for r in rest]
        lo.update(whole=[w for w in lo.get("whole") or [] if str(w) not in kept],
                  thick=sum(1 for r in rest if not r.get("whole")),
                  volume_share=sum(float(s) for s in shares) if rest and all(s is not None for s in shares) else None)
    left = (kept_words if summary.get("keeps_thick") else left_out_words)({**lo, "regions": rest}) if rest else ""
    return kept_bodies_words(kept), left


def _keeps_thick(record: dict) -> bool:
    """MIXED-15: a shell run of this part will try to keep its thick regions as solid (engines/shell_run.keeps_thick,
    under its switch)."""
    from meshpipeline.engines import shell_run

    return bool(shell_run.KEEP_THICK and shell_run.keeps_thick(record))


def _mm(v) -> str:
    v = float(v)
    return f"{v:.2g} mm" if v < 1 else f"{v:.3g} mm"


def _solid_detail(summary: dict | None, body: str | None = None) -> str:
    """SHSTAGE-3b: the measured reason a whole body stays solid ("its most plate-like wall is 8 mm thick and spans
    about 42 mm, ..."), read from the shell check's words after its colon; "" when there is none. With no body
    named, the part's: its one body's, or the reason every solid body shares."""
    whys = {str(r.get("why") or "") for r in (summary or {}).get("solid_regions") or []
            if r.get("whole") and (body is None or r.get("body") == body)}
    details = {w.split(": ", 1)[1].strip() for w in whys if ": " in w}
    return details.pop() if len(details) == 1 else ""


def _is_wall(pair: dict) -> bool:
    """A face pair that reads as a wall: it has a thickness, and its faces are at least as wide as they are
    apart (no width measured: taken as a wall, as before)."""
    t = pair.get("thickness_mm")
    if not t:
        return False
    w = pair.get("width_mm")
    return w is None or float(w) >= float(t)


#: The measured reason a body stays solid (cad/midsurface._solid_words), in a few words for the stage's one line.
_SPAN_WHY = re.compile(r"is ([\d.]+) mm thick and spans about [\d.]+ mm, only ([\d.]+) times")
_WIDTH_WHY = re.compile(r"is ([\d.]+) mm thick but only [\d.]+ mm wide, ([\d.]+) times")


def solid_short(detail: str) -> str:
    """A whole body's reason to stay solid in a few words: "too thick (4 mm wall, 9.7× span)", "too narrow (6 mm
    wall, 2× width)", "no thin wall"; "" when the words are none of these."""
    d = str(detail or "")
    m = _SPAN_WHY.search(d)
    if m:
        return f"too thick ({m.group(1)} mm wall, {m.group(2)}× span)"
    m = _WIDTH_WHY.search(d)
    if m:
        return f"too narrow ({m.group(1)} mm wall, {m.group(2)}× width)"
    if "round a tight bore" in d:
        return "a thick ring"
    if "no two of its faces run side by side" in d or "across a gap" in d:
        return "no plate"
    if "belong to a sheet with thicker walls" in d:
        return "part of a thicker sheet"
    return ""


def _sized(reg: dict) -> list[str]:
    """SHSTAGE-9: a left-out region's size and share of the part's volume, as measured (cad/midsurface SHELL-60)."""
    from meshpipeline.cad.shell_words import dims, pct

    bits = []
    if reg.get("size_mm"):
        bits.append(f"about {dims(reg['size_mm'])} mm")
    if reg.get("volume_share") is not None:
        bits.append(f"{pct(reg['volume_share'])} of the part's volume")
    return bits


def not_shelled(summary: dict | None) -> list[dict]:
    """What a shell mesh of the part leaves out (SHSTAGE-9: no solid is made beside a shell, so it has no elements
    there), and where the plates do not meet, each in plain words with a tag and a place to mark: S1, S2 ... for the
    regions left out, O1, O2 ... for open places; first a head row with the totals and the way on. Each also carries
    `short`, the same in a few words for the stage's one line (the full words stay for its tooltip)."""
    from meshpipeline.cad.shell_words import kept_short, kept_words, left_out_short, left_out_words

    s = summary or {}
    many = len(s.get("bodies") or []) > 1
    out: list[dict] = []
    lo = s.get("left_out") or {}
    kept = bool(s.get("keeps_thick"))           # MIXED-15: kept as solid, not left out
    bodies_kept = {str(b) for b in s.get("keeps_bodies") or []}     # NOTE-spec8: whole bodies kept solid
    if lo and s.get("solid_regions") and bodies_kept:
        kept_line, left_line = _kept_and_left(s)
        words = " ".join(w for w in (kept_line, left_line) if w)
        out.append({"id": "", "kind": "solid_head", "at_mm": None, "faces": [], "words": words,
                    "short": kept_line if not left_line else f"{kept_line} {left_line.split('. ')[0]}."})
    elif lo and s.get("solid_regions"):
        out.append({"id": "", "kind": "solid_head", "at_mm": None, "faces": [],
                    "words": (kept_words if kept else left_out_words)({**lo, "regions": s["solid_regions"]}),
                    "short": (kept_short if kept else left_out_short)({**lo, "regions": s["solid_regions"]})})
    for k, reg in enumerate(s.get("solid_regions") or [], start=1):
        who = reg.get("body") if many else "The part"
        name = reg.get("body") if many else "Whole part"
        sized = _sized(reg)
        if reg.get("whole") and str(reg.get("body")) in bodies_kept:
            detail = _solid_detail(s, reg.get("body"))
            words = f"{reg.get('body')} is kept as solid elements in the same mesh: no wall of it is a plate" + (
                f": {detail}." if detail else ".")
            short = f"{name} · {solid_short(detail) or 'no plate'} · kept as solid"
            out.append({"id": f"S{k}", "kind": "solid", "words": words, "short": short, "at_mm": reg.get("at_mm"),
                        "faces": list(reg.get("faces") or []), "kept": True})
            continue
        if reg.get("whole"):
            words = (f"{reg.get('body')} is not in this shell mesh: no wall of it is a plate." if many
                     else "The whole part is not in this shell mesh: no wall of it is a plate.")
            detail = _solid_detail(s, reg.get("body"))
            if detail:
                words = f"{words[:-1]}: {detail}."
            short = f"{name} · {solid_short(detail) or 'no plate'} · not in the mesh"
        else:
            n = int(reg.get("n_faces") or len(reg.get("faces") or []))
            where = (f"A thick region of {who if many else 'the part'} ("
                     + ", ".join([f"{n} face{'s' if n != 1 else ''}", *sized]) + ")")
            words = (f"{where} is not in this shell mesh: it is {_mm(reg['thick_mm'])} thick or more, too thick for a "
                     "shell." if reg.get("thick_mm") else f"{where} is not in this shell mesh: it is not a thin wall.")
            size = f", {sized[0][len('about '):]}" if sized and reg.get("size_mm") else ""
            short = (f"{reg.get('body') if many else 'Thick region'} · "
                     + (f"{_mm(reg['thick_mm'])}+ thick{size}" if reg.get("thick_mm") else f"not a thin wall{size}")
                     + " · not in the mesh")
            if kept:
                words = (f"{where} is kept as solid elements: it is {_mm(reg['thick_mm'])} thick or more, too thick "
                         "for a shell." if reg.get("thick_mm") else f"{where} is kept as solid elements: it is not a "
                         "thin wall.")
                short = short[: -len("not in the mesh")] + "kept as solid"
        out.append({"id": f"S{k}", "kind": "solid", "words": words, "short": short, "at_mm": reg.get("at_mm"),
                    "faces": list(reg.get("faces") or []), **({"kept": True} if kept and not reg.get("whole") else {})})
    if s.get("solid_more"):
        out.append({"id": "", "kind": "solid", "words": f"And {s['solid_more']} more regions are not in this shell mesh.",
                    "short": f"+{s['solid_more']} more not in the mesh", "at_mm": None, "faces": []})
    places = s.get("open_places") or []
    if s.get("open_edges"):
        n = len(places) or int(s["open_edges"])
        out.append({"id": "", "kind": "open_head", "at_mm": None, "faces": [],
                    "words": (f"The plates do not meet at {n} place{'s' if n != 1 else ''}: shown in red. A shell mesh "
                              "has a gap there."),
                    "short": f"Plates don't meet at {n} place{'s' if n != 1 else ''} (red)"})
        for k, p in enumerate(places, start=1):
            out.append({"id": f"O{k}", "kind": "open", "words": f"Plates do not meet here ({k} of {n}).",
                        "short": "plates don't meet", "at_mm": p.get("at_mm"), "faces": []})
    return out


def _stale(status: dict | None, now: float) -> bool:
    if not status or status.get("status") != MEASURING:
        return False
    return now - float(status.get("started_at") or 0.0) > STALE_AFTER_S


def state_of(status: dict | None, *, cad: bool, now: float | None = None) -> tuple[str, str]:
    """(measuring | ready | unavailable, the reason it is unavailable)."""
    if not cad:
        return UNAVAILABLE, "triangles"
    if status is None:
        # the naming that starts it has not landed: the walls are about to be measured
        return MEASURING, ""
    if _stale(status, time.time() if now is None else now):
        return UNAVAILABLE, "it took longer than the time allowed"
    st = str(status.get("status") or "")
    if st in (MEASURING, READY):
        return st, ""
    return UNAVAILABLE, str(status.get("reason") or "the shell check did not run")


def shell_view(status: dict | None, facts: dict | None, said: dict | None = None, *,
               now: float | None = None) -> dict | None:
    """SHSTAGE-2..4: what the stage shows when the user asked for a shell (`said`: application/mesh_as.as_record);
    None otherwise - a solid FEA part's stage is the one from before shell existed. What it will be meshed as
    ("shell", or "solid" with the one-sentence reason when no shell can be made), and once the check is ready,
    what is not in the shell and the mid-surface's legend. Pure."""
    if pm.mesh_as_answer((said or {}).get("value")) != pm.MESH_SHELL:
        return None
    cad = is_cad(facts)
    state, reason = state_of(status, cad=cad, now=now)
    summary = (status or {}).get("summary") if state == READY else None
    if isinstance(summary, dict):
        summary = _in_unit(summary, (status or {}).get("scale_to_m"), (facts or {}).get("scale_to_m"))
    mesh_as, why = pm.MESH_SHELL, ""
    if not cad:
        mesh_as, why = pm.MESH_SOLID, TRIANGLES_WHY
    elif isinstance(summary, dict) and {b.get("verdict") for b in summary.get("bodies") or []} <= {"solid"}:
        detail = _solid_detail(summary)
        mesh_as = pm.MESH_SOLID
        why = NOTHING_TO_SHELL_DETAIL.format(detail=detail) if detail else NOTHING_TO_SHELL
    elif state == UNAVAILABLE:
        why = NOT_DRAWN.format(reason=reason or "the check did not run")
    elif isinstance(summary, dict) and summary.get("short_walls"):
        # SHELL-23: walls short for their thickness are shelled as asked, with one line of advice
        from meshpipeline.cad.shell_words import short_wall_words

        why = short_wall_words(list(summary["short_walls"]))
    settle_why = ""
    if mesh_as == pm.MESH_SHELL and isinstance(summary, dict) and summary.get("left_out") \
            and summary.get("solid_regions"):
        # SHSTAGE-9: what this shell mesh has no elements for is said where the user reads the choice, and settled
        # with it (the declaration carries it to the request card and the run). MIXED-15: a part the run will keep
        # whole says so, and what happens if the join fails; NOTE-spec8: so does a body with no plate the run keeps
        # solid beside the shells
        kept_line, left = _kept_and_left(summary)
        left = " ".join(w for w in (kept_line, left) if w)
        why = f"{left} {why}".strip()
        settle_why = f"{SAID_SHELL} {left}"
    elif mesh_as == pm.MESH_SHELL and state != READY and cad:
        # NOTE-spec7: settled before the mid-surface is measured - the one sentence that says what is kept solid
        settle_why = f"{SAID_SHELL} {KEPT_SOLID_PLAN}"
    out: dict = {"question": QUESTION, "state": state, "said": pm.MESH_SHELL, "said_words": SAID_SHELL,
           "mesh_as": mesh_as, "label": SHELL_LABEL if mesh_as == pm.MESH_SHELL else SOLID_LABEL, "reason": why,
           "measuring_words": MEASURING_WORDS if state == MEASURING and mesh_as == pm.MESH_SHELL else ""}
    if settle_why:
        out["settle_why"] = settle_why
    if isinstance(summary, dict) and mesh_as == pm.MESH_SHELL:
        out.update(plan=summary.get("plan"))
        out.update(share=summary.get("share"), t_min_mm=summary.get("t_min_mm"), t_max_mm=summary.get("t_max_mm"),
                   bodies=summary.get("bodies"), not_shelled=not_shelled(summary),
                   open_edges=int(summary.get("open_edges") or 0),
                   open_at_mm=list(summary.get("open_at_mm") or []), overlay=bool(summary.get("overlay")),
                   legend_mm=[summary.get("t_min_drawn_mm"), summary.get("t_max_drawn_mm")],
                   scale=_k((status or {}).get("scale_to_m"), (facts or {}).get("scale_to_m")))
    return out


# ------------------------------------------------------------------------------------- the card's mesh size (SHSTAGE-n (card size))

#: SHSTAGE-n (card size): THE CARD'S "Mesh size" FOR A SHELL is the shell plan's own count (plan_count), never the solid mesh's
#: (s06, 3 Dec: an L bracket asked as a shell read "about 132,103 elements" - the solid's - where the shell plan was
#: 2,114 and the build 2,358). One plain line; while the mid-surface is still being made, that it is being counted.
COUNTING_WORDS = "Counting the shell elements. You can go on."
NOT_COUNTED_WORDS = "The shell is sized when it runs."
#: ... and the hot spots' line says what the shell plan does with them: our rules refine round every hole edge and
#: bend (SHMESH-3/4); a size the user typed is used everywhere instead (SHMESH-24: their size beats our minimums)
SHELL_REFINE_WORDS = "holes and bends refined"
TYPED_SIZE_WORDS = "your {size} size is used everywhere"
TYPED_COUNT_WORDS = "sized to your element count"


def typed_requirements(session_id: str) -> dict | None:
    """The requirements the user has typed so far, as the run will read them: the latest kept reading of their notes
    (application/part_matches - the notes read with the team's standard, NOTE-26's `fea_inputs`) through
    engines/mesh_requirements.requirements_of. None when nothing is kept or nothing asked. Read only; never raises."""
    try:
        from meshpipeline.application import part_matches as PMX
        from meshpipeline.engines import mesh_requirements as MR

        got = PMX._read(session_id, PMX.MATCHES) or {}
        if got.get("status") != "done":
            got = got.get("previous") if isinstance(got.get("previous"), dict) else {}
        asked = (got.get("fea_inputs") or {}).get("asked") if isinstance(got.get("fea_inputs"), dict) else None
        return MR.requirements_of(asked) if isinstance(asked, dict) else None
    except Exception as exc:  # noqa: BLE001 - nothing typed is read: the card shows the rules' count
        logger.warning("shell check: the typed requirements were not read (%s)", type(exc).__name__)
        return None


def _sizes_typed(req: dict | None) -> bool:
    s = (req or {}).get("sizes") or {}
    return any(s.get(k) is not None for k in ("global_mm", "min_edge_mm", "max_edge_mm"))


def card_plan(view: dict | None, typed: dict | None = None) -> dict | None:
    """SHSTAGE-n (card size): the card's "Mesh size" for a part meshed as a shell (`view`: shell_view's), as the stage's plan
    row reads it: the shell plan's count with nothing typed (the view's `plan`), or `typed` - plan_count with what the
    user typed. None for a part not meshed as a shell. Pure."""
    if not isinstance(view, dict) or view.get("mesh_as") != pm.MESH_SHELL:
        return None
    if view.get("state") == MEASURING:
        return {"state": "sizing", "words": COUNTING_WORDS, "shell": True}
    got = typed if isinstance(typed, dict) and typed.get("elements") else view.get("plan")
    n = int((got or {}).get("elements") or 0)
    if n <= 0:
        return {"state": "not_sized", "words": NOT_COUNTED_WORDS, "shell": True}
    words = f"About {n:,} elements"
    if (got or {}).get("size_mm"):
        words += f", at your {_mm(got['size_mm'])} size"
    return {"state": "sized", "choice": False, "words": words + ".", "why": "", "options": [], "shell": True,
            "elements": n}


def refine_words(typed: dict | None) -> str:
    """SHSTAGE-n (card size): what a shell mesh does at the hot spots, in a few words (see SHELL_REFINE_WORDS). Pure."""
    if isinstance(typed, dict) and typed.get("size_mm"):
        return TYPED_SIZE_WORDS.format(size=_mm(typed["size_mm"]))
    if isinstance(typed, dict) and typed.get("user_size"):
        return TYPED_COUNT_WORDS
    return SHELL_REFINE_WORDS


def with_shell_card(fea: dict | None, view: dict | None, session_id: str = "", *,
                    requirements: dict | None = None) -> dict | None:
    """SHSTAGE-n (card size): the FEA view of a part meshed as a shell, its card telling the shell's numbers: "Mesh size" the
    shell plan's count (card_plan) - counted again with what the user typed (`requirements`, else the session's
    typed_requirements) - and the hot spots' line what the shell does with them (refine_words). Anything else (a
    solid, no view): `fea` as it is."""
    if not isinstance(fea, dict) or not isinstance(view, dict) or view.get("mesh_as") != pm.MESH_SHELL:
        return fea
    req = requirements if requirements is not None else (typed_requirements(session_id) if session_id else None)
    typed = None
    if _sizes_typed(req) and view.get("state") == READY:
        typed = plan_count(plan_inputs_of(session_id), requirements=req) if session_id else None
    out = dict(fea)
    plan = card_plan(view, typed)
    if plan is not None:
        out["plan"] = plan
    if isinstance(out.get("measure"), dict):
        out["measure"] = {**out["measure"], "refine_words": refine_words(typed)}
    return out


def _user_texts(messages) -> list[str]:
    return [str(m.get("content") or "") for m in messages or []
            if isinstance(m, dict) and m.get("role") == "user"]


def said_of(facts: dict | None, messages=None) -> dict:
    """What the user's words said about shell or solid. THE LATEST WORD STANDS: the newest message of the user's
    the word table reads as shell or solid (a shell asked for in a note after the check, or taken back), else the
    FEA naming's stored reading (the table, and the model for a paraphrase), else nothing said."""
    from meshpipeline.application.geometry_check import MESH_AS_KEY

    for text in reversed(_user_texts(messages)):
        reading = pm.mesh_as_of(text)
        if reading.value:
            return {"value": reading.value, "by": reading.by, "why": reading.why}
    got = (facts or {}).get(MESH_AS_KEY)
    if isinstance(got, dict):
        return got
    return {"value": "", "by": "", "why": "nothing said"}


def wants_shell(facts: dict | None, messages=None) -> bool:
    """Whether the user's words asked for a shell mesh - the only way to one."""
    return pm.mesh_as_answer(said_of(facts, messages).get("value")) == pm.MESH_SHELL


def _status_of(session_id: str) -> dict | None:
    try:
        return read_status(session_id)
    except Exception as exc:  # noqa: BLE001 - an unreadable store is "not drawn", never a broken stage
        logger.warning("shell check: status unreadable (%s)", type(exc).__name__)
        return {"status": UNAVAILABLE, "reason": "it could not be read"}


def view_for(session_id: str, facts: dict | None, messages=None) -> dict | None:
    """The stage's shell view for a session (None unless the user asked for a shell): its stored shell check and
    what the words said."""
    said = said_of(facts, messages)
    if pm.mesh_as_answer(said.get("value")) != pm.MESH_SHELL:
        return None
    return shell_view(_status_of(session_id), facts, said)


def start_if_asked(session_id: str, owner_id: str, *, facts: dict | None, messages=None,
                   interpretation: dict | None = None) -> bool:
    """A SHELL ASKED FOR AFTER THE FEA NAMING (a later message, a note): the shell check starts now, once - only for a
    measured FEA part (the naming's reading stored), and only when no check was started yet. True when started."""
    from meshpipeline.application.geometry_check import MESH_AS_KEY

    if not isinstance((facts or {}).get(MESH_AS_KEY), dict) or not wants_shell(facts, messages):
        return False
    if (_status_of(session_id) or {}).get("status", CANCELLED) != CANCELLED:
        return False
    return start(session_id, owner_id, facts=facts, interpretation=interpretation)


def _k(measured_under, now_in) -> float:
    try:
        a, b = float(measured_under or 0.0), float(now_in or 0.0)
    except (TypeError, ValueError):
        return 1.0
    return b / a if a > 0 and b > 0 else 1.0


def _in_unit(summary: dict, measured_under, now_in) -> dict:
    """The summary re-read in the unit the stage shows now (the user may have corrected it since)."""
    k = _k(measured_under, now_in)
    if abs(k - 1.0) <= 1e-12:
        return summary
    from meshpipeline.application.geometry_check import rescaled_lengths

    return rescaled_lengths(summary, k)


def settle(view: dict | None) -> dict:
    """SHSTAGE-5: THE CHOICE, SETTLED WHEN THE USER PRESSES PROCEED - the run never waits on the user. A shell only
    when the user's words asked for one (the view is None otherwise: a solid, as before shell existed); a shell
    asked for that cannot be made is a solid, with its one-sentence reason. Pressed while the check still measures,
    a said shell is a shell: the run makes it itself.
    {"mesh_as": "shell" | "solid", "picked": "shell" | "", "by": "words" | "", "why": plain words}"""
    v = view or {}
    if v.get("said") != pm.MESH_SHELL:
        return {"mesh_as": pm.MESH_SOLID, "picked": "", "by": "", "why": ""}
    if v.get("mesh_as") == pm.MESH_SOLID:
        return {"mesh_as": pm.MESH_SOLID, "picked": pm.MESH_SHELL, "by": "words", "why": str(v.get("reason") or "")}
    # (a surface file's view carries its own reason: it is a shell by what the file is, SURF-6)
    return {"mesh_as": pm.MESH_SHELL, "picked": pm.MESH_SHELL, "by": str(v.get("by") or "words"),
            "why": str(v.get("settle_why") or SAID_SHELL)}


#: The declaration's heads, one per settled choice (declaration_words); the request card reads them back
SHELL_HEAD = ("Meshed as: a shell - the mid-surface with plate elements, each with its wall thickness, in Nastran, "
              "CalculiX, Abaqus and Ansys files.")
MIXED_HEAD = ("Meshed as: shell where thin, solid where thick - plate elements on the thin walls joined to tetrahedra in "
              "the thick regions, in Nastran, CalculiX, Abaqus and Ansys files. The solid mesh is made beside it, as before.")
#: SURF-6: the head for a file that is a surface (application/surface_check): the plates lie on the surface itself
SURFACE_HEAD = ("Meshed as: a shell - plate elements on the surface as given, in Nastran, CalculiX, Abaqus and Ansys "
                "files.")
#: The request card's "Mesh as" row for a settled shell or shell + solid (a solid needs no row: it is the default)
CARD_LABELS = {pm.MESH_SHELL: "Shell (mid-surface, plate elements)",
               pm.MESH_MIXED: "Shell + solid (thin walls shell, thick regions solid)"}


def declaration_words(settled: dict | None) -> str:
    """The declaration's line for the settled choice: "Meshed as: a shell (the mid-surface ...). <why>"."""
    s = settled or {}
    if s.get("mesh_as") == pm.MESH_SHELL:
        head = SURFACE_HEAD if s.get("by") == "surface file" else SHELL_HEAD
    elif s.get("mesh_as") == pm.MESH_MIXED:
        head = MIXED_HEAD
    elif s.get("mesh_as") == pm.MESH_SOLID and s.get("picked") == pm.MESH_SHELL:
        # a shell asked for that could not be made: said; a plain solid says nothing, as before shell existed
        head = "Meshed as: a solid."
    else:
        return ""
    why = str(s.get("why") or "").strip()
    return f"{head} {why}".strip()


#: CHAT-llm11: the declaration's head for a model whose parts the user set differently (one solid, the rest shells):
#: the parts' own treatments, never one kind for the whole model. (It still begins "Meshed as: a shell" - the shell
#: route meshes it - and names the mix after it.)
MIX_HEAD = ("Meshed as: a shell and solid mix, each part as the user set it - {mix}. The shells are plate elements on "
            "their mid-surfaces, the solids tetrahedra, joined in one model where they meet.")


def mix_declaration_words(mix: str) -> str:
    """The declaration's line for a per-part mix ("Shell: 5 parts; solid: Block"). "" with no mix. Pure."""
    m = str(mix or "").strip().rstrip(".")
    return MIX_HEAD.format(mix=m) if m else ""


#: NOTE-spec7: the one sentence a shell of a solid part says before it runs, in the plan and the settled declaration
#: (while the mid-surface is still being measured): what cannot be a shell is kept solid, and the result names it
KEPT_SOLID_PLAN = ("Walls too thick for a shell, and parts with no plate in them, are kept as solid elements in the "
                   "same mesh where they can be joined to the shells; the result says which parts are shells and "
                   "which are solid.")


def declared_kept_solid(messages) -> bool:
    """Whether the latest geometry declaration settled a shell of a SOLID part (SHELL_HEAD; never a surface file, which
    has no thick region to keep)."""
    from meshpipeline.application.geometry_confirmation import _is_declaration

    for m in reversed(list(messages or [])):
        if isinstance(m, dict) and _is_declaration(m):
            return SHELL_HEAD in str(m.get("content") or "")
    return False


def declared_shell(messages) -> bool:
    """Whether the conversation's latest geometry declaration settled a SHELL (plates only, no tetrahedra): a part
    meshed as a shell or a surface file (SURF-6) - never shell + solid, which has tetrahedra in its thick regions."""
    from meshpipeline.application.geometry_confirmation import _is_declaration

    for m in reversed(list(messages or [])):
        if isinstance(m, dict) and _is_declaration(m):
            text = str(m.get("content") or "")
            return SHELL_HEAD in text or SURFACE_HEAD in text
    return False


#: The words of a solid tetrahedral mesh, which a shell run's summary must never promise (the intake's FEA path wrote
#: "Generate a quadratic tetrahedral structural mesh ..." for a surface file meshed as a shell)
TET_WORDS = re.compile(r"\b(?:tetrahedr\w*|tets?|10-node|ten-node|c3d10|solid187|ctetra|quadratic)\b", re.I)
#: How a shell run's summary says its mesh instead
SHELL_SUMMARY = ("a shell mesh - plate elements (linear 4-node quads, a few 3-node triangles) on the part's "
                 "mid-surface, or on the surface itself for a surface file, each carrying its wall thickness, every "
                 "face kept as a named group")


def card_mesh_as(declaration: str) -> str:
    """The request card's "Mesh as" row, read from the conversation's FEA declaration (its head, written by
    declaration_words at Proceed): a label for a shell or shell + solid, "" for a solid or none. Pure."""
    text = str(declaration or "")
    for kind, head in ((pm.MESH_MIXED, MIXED_HEAD), (pm.MESH_SHELL, SHELL_HEAD), (pm.MESH_SHELL, SURFACE_HEAD)):
        if head in text:
            return CARD_LABELS[kind]
    return ""


#: The request card's "Engine settings" for a shell run (engines/shell_writers: CQUAD4 / S4 / SHELL181 plates, linear,
#: a few 3-node triangles where quads do not fit) - no solid is made beside a shell (SHSTAGE-7), so an element order
#: is said only for a shell + solid run's thick regions (engines/mixed_mesh: C3D10)
SHELL_ELEMENTS = "Shell: linear plates (4-node quads, a few 3-node triangles)"
MIXED_ELEMENTS = "Thin walls: linear plates (4-node quads, a few 3-node triangles)"
#: SHSTAGE-8: the same for an all-triangle shell (Triangles on the stage, or asked in the notes or settings)
TRIA_ELEMENTS = "Shell: linear plates (3-node triangles)"
TRIA_MIXED_ELEMENTS = "Thin walls: linear plates (3-node triangles)"
#: ... and what a shell run's summary says instead of SHELL_SUMMARY
TRIA_SHELL_SUMMARY = ("a shell mesh - plate elements (linear 3-node triangles) on the part's mid-surface, or on the "
                      "surface itself for a surface file, each carrying its wall thickness, every face kept as a named "
                      "group")
#: the declaration's sentence for triangles (application/shell_elements.declaration_words)
_TRIA_DECLARED = re.compile(r"\bElements: triangles\b")


def card_elements(declaration: str) -> str:
    """SHSTAGE-8: "triangles" when the conversation's FEA declaration settled an all-triangle shell, else "". Pure."""
    return "triangles" if _TRIA_DECLARED.search(str(declaration or "")) else ""


def shell_summary(messages) -> str:
    """What a shell run's summary says it delivers: SHELL_SUMMARY, or its all-triangle form when the latest
    declaration settled triangles (SHSTAGE-8)."""
    from meshpipeline.application.geometry_confirmation import _is_declaration

    for m in reversed(list(messages or [])):
        if isinstance(m, dict) and _is_declaration(m):
            return TRIA_SHELL_SUMMARY if card_elements(str(m.get("content") or "")) else SHELL_SUMMARY
    return SHELL_SUMMARY


def card_engine_settings(mesh_as_label: str, params: dict | None, *, elements: str = "") -> str:
    """The request card's "Engine settings" row for a shell or shell + solid run, true to what is written: the plates
    are linear, and the element order applies to the solid made beside them (and to the thick regions kept solid).
    `elements` "triangles": an all-triangle shell (card_elements). "" for a solid run (the card shows the settings as
    they are). Pure."""
    kind = next((k for k, label in CARD_LABELS.items() if label == mesh_as_label), "")
    if not kind:
        return ""
    p = dict(params or {})
    order = p.pop("element_order", None)
    tria = elements == "triangles"
    parts = [(TRIA_ELEMENTS if tria else SHELL_ELEMENTS) if kind == pm.MESH_SHELL
             else (TRIA_MIXED_ELEMENTS if tria else MIXED_ELEMENTS)]
    if order not in (None, "") and kind == pm.MESH_MIXED:
        parts.append(f"thick regions and the solid mesh made beside it: element order {order}")
    parts += [f"{str(k).replace('_', ' ')}: {v}" for k, v in p.items()]
    return "; ".join(parts)


def confirmed_mesh_as(session_id: str, notes=None) -> str:
    """The settled choice as confirmed on the stage (the stored confirmation's fea_mesh_as): "shell" (or "mixed",
    from a confirmation stored before shell + solid was taken off the stage) or "solid"; "solid" when nothing says
    (no confirmation, an unreadable store) - today's path. A SHELL ASKED FOR IN A NOTE AFTER PROCEED (the request
    card's notes, `notes`: contracts/user_notes) is a shell, unless the stage already found it could not be one, or
    the file is triangles (confirmed_choice says why)."""
    return confirmed_choice(session_id, notes)[0]


def _upload_facts(session_id: str) -> dict:
    """The upload's facts as the geometry check stored them ({} when they cannot be read)."""
    try:
        from meshpipeline.application.geometry_check import read_check

        facts = (read_check(session_id) or {}).get("facts")
    except Exception:  # noqa: BLE001 - unknown facts: the note's shell stands, as before
        return {}
    return facts if isinstance(facts, dict) else {}


def confirmed_choice(session_id: str, notes=None) -> tuple[str, str]:
    """confirmed_mesh_as with the sentence the run's result must say: (mesh_as, why). `why` is TRIANGLES_WHY when a
    shell was asked in a note after Proceed on a triangle file (no faces to find the mid-surface on): the part is
    meshed as a solid, never sent to the shell run, and the result says so. "" otherwise (the stage's declaration
    already said a shell it could not make, at Proceed)."""
    if not session_id:
        return pm.MESH_SOLID, ""
    from meshpipeline.contracts.object_storage import get_object_store

    try:
        record = json.loads(get_object_store().get_bytes(object_key=key(session_id, "confirmed.json")))
    except Exception:  # noqa: BLE001 - unknown is today's solid path, never a refusal
        return pm.MESH_SOLID, ""
    record = record if isinstance(record, dict) else {}
    got = record.get("fea_mesh_as")
    if got in (pm.MESH_SHELL, pm.MESH_MIXED):
        return str(got), ""
    if str(record.get("fea_mesh_as_picked") or "").startswith(pm.MESH_SHELL):
        return pm.MESH_SOLID, ""
    texts = [str(n.get("text") or "") for n in notes or [] if isinstance(n, dict)]
    for text in reversed(texts):
        reading = pm.mesh_as_of(text)
        if not reading.value and reading.unsure:
            # NOTE-spec7: words the table cannot read alone (both kinds, a word taken back) are read by the model here
            # too - before, a note naming both was "nothing said" at the run and the part went solid with no word
            from meshpipeline.application import mesh_as

            reading = mesh_as.read_mesh_as_sync(text, session_id=session_id)
        if reading.value:
            if reading.value != pm.MESH_SHELL:
                return pm.MESH_SOLID, ""
            facts = _upload_facts(session_id)
            if (facts.get("source_format") or (facts.get("validity") or {}).get("kind")) and not is_cad(facts):
                # a triangle file has no faces to find the mid-surface on: a solid, and said on the result
                return pm.MESH_SOLID, TRIANGLES_WHY
            return pm.MESH_SHELL, ""
    return pm.MESH_SOLID, ""


__all__ = ["MIX_HEAD", "mix_declaration_words", "CARD_LABELS", "MEASURING", "MIXED_ELEMENTS", "NOTHING_TO_SHELL", "QUESTION", "READY", "SHELL_CHECK_LIMIT_S",
           "SHELL_ELEMENTS", "SHELL_SUMMARY", "TET_WORDS", "TRIA_ELEMENTS", "TRIA_SHELL_SUMMARY", "TRIANGLES_WHY",
           "UNAVAILABLE", "card_elements", "card_engine_settings", "shell_summary",
           "card_mesh_as", "declared_shell", "confirmed_choice", "confirmed_mesh_as",
           "declaration_words", "is_cad", "not_shelled", "solid_short", "read_status", "run_shell_check", "said_of", "settle",
           "shell_view", "start", "start_if_asked", "state_of", "summarise", "view_for", "wants_shell"]
