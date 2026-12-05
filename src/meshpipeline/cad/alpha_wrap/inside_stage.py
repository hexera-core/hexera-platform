# Responsibility: INS-54 - WHERE THE INSIDE WRAP SITS: an internal flow whose fluid the shared staging cannot close from
# the part (or whose staged wall does not match the fluid built from the CAD, VER-25) gets its fluid wall from the
# inside wrap (WRAP-7), written as the one staging record every internal mesher reads, and said on delivery (WRAP-8).
# Owns: when the wrap is tried, the record it writes (patch STLs in metres, the one-file boundary, the openings, a
# point inside the fluid), the report the delivery reads, and which refusal stands (the wrap's when it is the user's
# to settle, else the staging's own).
# Boundaries: reads the run's metre surface (input.stl, the part's own tessellation) and the confirmed openings; never
# changes the customer's file; meshes nothing and picks no engine - the meshers' normal internal ranking runs on it.
# Collaborates with: cad/alpha_wrap/inside.py (the wrap), cad/internal_surface.py and cad/cad_tessellate.py (the
# staging that calls it), engines/cad_fluid_check.py (VER-25 before meshing), engines/manifest.py (the delivered words).
"""INS-54, IN ONE PARAGRAPH.

The internal staging builds the fluid's closed wall from the part: its B-rep's faces closed at the confirmed openings,
or its surface closed there. On awkward CAD - bodies that overlap, open shells, a rim no lid can span, a surface that
passes through itself - it cannot, and before this the run stopped there with nothing for any mesher. Now, before
that stop is said, the inside wrap builds the fluid's wall from the same part and the same confirmed openings. It
becomes the staging record (wall, one patch per opening, a point inside), so snappyHexMesh, cfMesh, Netgen, gmsh and
VMTK mesh it as they mesh any closed fluid wall, ranked as they always are; a typed engine still wins. When the wrap
refuses for a reason the user has to settle (a leak through an unmarked hole, an inlet that reaches no outlet), its
words replace the staging's, because they name the place; when it fails for reasons of ours, the staging's own stop
stands. The same happens when the fluid built from the CAD's own faces (VER-25, run before meshing for a CAD upload)
says the staged wall is not the part's fluid. Every delivery built on it says so, with the part's own numbers.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

RULE = "INS-54"
#: the inside wrap's whole time (seconds): planes, wrap(s), projection, remesh, gate and measures
STAGE_SECONDS = 1800.0
#: what the wrap writes beside the run, and the folder it works in
REPORT_FILE = "inside_wrap_report.json"
WORK_DIR = "_inside_wrap"
#: INT-tmp19: openings the wrap cannot get into are left as wall and the rest wrapped once more
RULE_LEFT_OUT = "INT-tmp19"
#: INT-tmp21: THE STAGING'S DEADLINE - a run that was given a deadline (the hex core's internal attempt writes it
#: beside the run) plans the wrap to it: the wrap's whole time is what is left until then, never under CLOCK_MIN_S
CLOCK_FILE = "staging_deadline.json"
RULE_CLOCK = "INT-tmp21"
CLOCK_MIN_S = 120.0
#: INT-tmp33: A WRAP STARTED PAST THE STAGING'S SHARE IS NOT STARVED. The staging's share is planned from the job's
#: time at its start, but the B-rep path before the wrap is not clocked: when it ran past the share (in the lab, 12
#: minutes of tessellation), the wrap - the last way before the run ends - got CLOCK_MIN_S, its program a minute, and
#: timed out. It takes at least this share of the JOB's time left (CLOCK_FILE "job_until_epoch"); the rest is the mesh's
RULE_LATE_WRAP = "INT-tmp33"
LATE_WRAP_SHARE = 0.5


def clocked(workspace, timeout_s: float, *, now: float | None = None) -> float:
    """INT-tmp21: the wrap's time - `timeout_s`, cut to what is left until the deadline written beside the run
    (CLOCK_FILE: {"until_epoch"}), never under CLOCK_MIN_S; `timeout_s` itself when no deadline was written.
    INT-tmp33: never under LATE_WRAP_SHARE of the job's own time left ({"job_until_epoch"}, when written)."""
    try:
        got = json.loads((Path(workspace) / CLOCK_FILE).read_text())
        until = float(got.get("until_epoch") or 0.0)
        job_until = float(got.get("job_until_epoch") or 0.0)
    except (OSError, ValueError, TypeError, AttributeError):
        return float(timeout_s)
    if until <= 0.0:
        return float(timeout_s)
    t = time.time() if now is None else float(now)
    floor = max(CLOCK_MIN_S, LATE_WRAP_SHARE * (job_until - t)) if job_until > 0.0 else CLOCK_MIN_S
    return float(min(float(timeout_s), max(floor, until - t)))


def _report_path(ws: Path) -> Path:
    return Path(ws) / REPORT_FILE


def read_report(workspace) -> dict | None:
    """The inside wrap's report when this run's fluid wall was built by it (or it refused), else None."""
    try:
        p = _report_path(Path(workspace))
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None


#: INS-54: the inside wrap's refusals that are facts about the PART - no way from the inlet to an outlet, separate
#: spaces - hold for every engine: the run ends on them (pipeline/graph.route_after_executor, cfd_wrap.why_not)
PART_CLOSED_CODES: tuple[str, ...] = ()       # held: today's rules (INS-39/40) stand until the founder rules
PART_CLOSED_RULE = "INS-54"


def part_closed(workspace) -> str:
    """The inside wrap's words when it found the part closed between its openings (PART_CLOSED_CODES), else ''."""
    rep = read_report(workspace) or {}
    return str(rep.get("words") or "") if rep.get("refused") in PART_CLOSED_CODES else ""


def delivered_quality(workspace) -> dict:
    """WRAP-8 on the mesh's record (engines/manifest): {"wrap": {..., "words"}} when the fluid wall the mesh was built
    on is the inside wrap's, else {}. final_result says the words on every delivery."""
    rep = read_report(workspace)
    if not rep or not rep.get("built"):
        return {}
    d = rep.get("distances") or {}
    out = {"wrapped": True, "inside": True, "rule": "WRAP-8", "reason": rep.get("why"),
           "alpha_mm": rep.get("alpha_mm"), "sealed_gap_mm": rep.get("sealed_gap_mm"),
           "wall_to_file_p95_mm": d.get("wall_to_file_p95_mm"), "wall_to_file_max_mm": d.get("wall_to_file_max_mm"),
           "file_to_wall_p95_mm": d.get("file_to_wall_p95_mm"), "file_to_wall_max_mm": d.get("file_to_wall_max_mm"),
           "sharp_edges_p95_mm": d.get("sharp_edges_p95_mm"), "sharp_edges_max_mm": d.get("sharp_edges_max_mm"),
           # INT-tmp18 / INT-tmp20 / INT-tmp19: the concerns it was handed on with
           "far": rep.get("far"), "coarsened": rep.get("coarsened"),
           "openings_left_as_wall": sorted(rep.get("left_out") or {}) or None,
           "words": rep.get("words")}
    return {"wrap": {k: v for k, v in out.items() if v is not None}}


def _part_triangles_mm(ws: Path) -> np.ndarray | None:
    from meshpipeline.cad.alpha_wrap.mesh_ops import read_stl
    p = Path(ws) / "input.stl"
    if not p.exists():
        return None
    T = read_stl(p) * 1000.0
    return T if len(T) else None


def applies(intake_patches, input_kind: str) -> bool:
    """A flow through a part (not a fluid-domain upload: that solid IS the fluid), with at least one inlet and one
    outlet confirmed with a place."""
    from meshpipeline.cad.alpha_wrap.inside import openings_of
    if str(input_kind or "").strip() == "fluid-domain":
        return False
    ops = openings_of(intake_patches or [])
    return any(o.role == "inlet" for o in ops) and any(o.role == "outlet" for o in ops)


def stage_by_inside_wrap(workspace, out_dir, *, intake_patches, input_kind: str = "", why: str = "",
                         timeout_s: float = STAGE_SECONDS) -> dict | None:
    """INS-54: the fluid wall by the inside wrap, as the staging record (cad/internal_surface.write_staged's shape).
    None when it does not apply or failed for reasons of ours (the caller's own stop stands); raises
    InternalSurfaceError with the wrap's words when it refused for a reason the user has to settle. Run once per
    workspace: a second call (another engine's staging) returns the same record, or raises the same refusal."""
    from meshpipeline.cad.alpha_wrap import inside as IW
    from meshpipeline.cad.internal_surface import InternalSurfaceError
    ws = Path(workspace)
    out_dir = Path(out_dir)
    prior = read_report(ws)
    if prior is not None:
        if prior.get("built") and (Path(prior.get("record_path") or "")).exists():
            rec = json.loads(Path(prior["record_path"]).read_text())
            return _copy_record(rec, out_dir) if Path(rec["stls"]["wall"]).parent != out_dir else rec
        if prior.get("refused") and prior.get("users"):
            raise InternalSurfaceError(str(prior.get("words")))
        return None
    if not applies(intake_patches, input_kind):
        return None
    T = _part_triangles_mm(ws)
    if T is None:
        return None
    ops = IW.openings_of(intake_patches)
    from meshpipeline.engines.workspace_facts import read_closed_holes, read_leak_closing
    closed = IW.closed_of(read_closed_holes(ws))
    leak_mm = 1000.0 * float(read_leak_closing(ws) or 0.0)
    logger.info("internal staging (%s): building the fluid by wrapping the part's inside from %d confirmed openings "
                "(%s)", RULE, len(ops), why[:200])
    timeout_s = clocked(ws, timeout_s)          # INT-tmp21: the deadline the run was given
    t_start = time.monotonic()
    left_out: dict[str, str] = {}
    try:
        try:
            wall = IW.wrap_inside(T, ops, ws / WORK_DIR, timeout_s=timeout_s, log=lambda s: logger.info("%s", s),
                                  seal_mm=leak_mm or None, closed=closed)
        except IW.InsideRefused as first:
            # INT-tmp19: openings the wrap could not get into from just inside are left as wall (closed like a hole
            # marked not an opening) and told, and the rest wrapped ONCE more while an inlet and an outlet remain
            names = list((first.record.get("refusal") or {}).get("names") or [])
            rest = [o for o in ops if o.name not in names]
            if first.code != "not_reached" or not names or not {"inlet", "outlet"} <= {o.role for o in rest}:
                raise
            from meshpipeline.cad.alpha_wrap.words import not_reached_left_words
            left_out = {n: not_reached_left_words(n) for n in names}
            logger.warning("internal staging (%s): %s left as wall; wrapping the rest", RULE_LEFT_OUT,
                           ", ".join(names))
            shut = IW.closed_of([p for p in intake_patches or [] if isinstance(p, dict)
                                 and str(p.get("name") or "") in names])
            wall = IW.wrap_inside(T, IW.openings_of([p for p in intake_patches or [] if isinstance(p, dict)
                                                     and str(p.get("name") or "") not in names]),
                                  ws / WORK_DIR, timeout_s=max(60.0, timeout_s - (time.monotonic() - t_start)),
                                  log=lambda s: logger.info("%s", s), seal_mm=leak_mm or None,
                                  closed=[*closed, *shut])
    except IW.InsideRefused as exc:
        rep = {"rule": RULE, "built": False, "refused": exc.code, "users": bool(exc.users), "words": exc.words,
               "why": why, "record": {k: exc.record.get(k) for k in ("openings", "attempts", "alpha_mm", "spaces",
                                                                     "refusal", "steps_s")}}
        _report_path(ws).write_text(json.dumps(rep, indent=1, default=str))
        logger.warning("internal staging (%s): the inside wrap refused (%s): %s", RULE, exc.code, exc.words)
        if exc.users:
            raise InternalSurfaceError(exc.words) from None
        return None
    except Exception as exc:  # noqa: BLE001 - ours: the staging's own stop stands
        logger.warning("internal staging (%s): the inside wrap failed (%s: %s)", RULE, type(exc).__name__, exc,
                       exc_info=True)
        _report_path(ws).write_text(json.dumps({"rule": RULE, "built": False, "refused": "error", "users": False,
                                                "words": f"{type(exc).__name__}: {exc}"[:300], "why": why}))
        return None
    if left_out:
        from meshpipeline.cad.internal_surface import leave_as_wall
        leave_as_wall(ws, left_out)
        wall.record["left_out"] = dict(left_out)
        wall.record["left_out_rule"] = RULE_LEFT_OUT
    rec = write_record(wall, out_dir, why=why)
    if rec.get("passage_wall"):
        # CFDREQ-57: beside the case too, where the passage measure of the delivered mesh reads it
        import shutil
        shutil.copyfile(rec["passage_wall"], ws / "passage_wall.stl")
    from meshpipeline.cad.alpha_wrap.words import inside_delivered_words
    r = wall.record
    rep = {"rule": RULE, "built": True, "why": why, "record_path": str(out_dir / "internal_surface.json"),
           "words": inside_delivered_words(r, why),
           **{k: r.get(k) for k in ("alpha_mm", "offset_mm", "sealed_gap_mm", "distances", "closed_off", "patches",
                                    "sealed_holes", "spaces_apart", "far", "coarsened", "left_out",
                                    "wall_triangles", "volume_mm3", "seconds", "attempts", "openings", "steps_s",
                                    "alpha_from")}}
    _report_path(ws).write_text(json.dumps(rep, indent=1, default=str))
    logger.info("internal staging (%s): %s", RULE, rep["words"])
    return rec


def bind_or_wrap(t: dict, intake_patches: list, *, bore: bool = True) -> tuple[dict, str, str]:
    """INS-54 AT THE BINDING (engines/port_binding.bind_intake, for every internal engine): when the staging measured
    its openings elsewhere than the ones the user confirmed (a stepped or recessed mouth read as another face - the
    hard set's ball valve 00212239: the B-rep staging found no opening within 13 mm of a verified 58 mm outlet), the
    inside wrap builds the fluid from the confirmed openings themselves and that is bound instead. When the wrap does
    not apply or fails for a reason of ours, the binding's refusal stands; the wrap's own refusal (the user's to
    settle) is raised in its words."""
    from meshpipeline.cad.internal_surface import bound_patches
    from meshpipeline.engines.port_binding import BindError, NoOpeningError, bind_intake
    if intake_patches:
        t = with_normals(t)                     # INT-tmp14: each opening's plane, for a hint between two
    ws_ = _workspace_of(t)
    # INT-tmp28: the openings already left as wall on this run (INT-tmp9) are bound by no engine
    if ws_ is not None:
        intake_patches = bound_patches(ws_, intake_patches)
    try:
        return bind_intake(t, intake_patches, bore=bore)
    except BindError as exc:
        def one_out(err: BindError = exc) -> tuple[dict, str, str]:
            # INT-tmp28, when no wrap settles it: ONE declared opening that no measured opening answers is left as
            # wall, said as a problem to fix, when an inlet and an outlet are left and the rest binds as declared
            if isinstance(err, NoOpeningError) and ws_ is not None and t.get("source") != "inside_wrap":
                got = _bind_leaving_one_out(t, intake_patches, ws_, bore=bore)
                if got is not None:
                    return got
            raise err
        if t.get("source") == "inside_wrap":
            # the wrap laid each opening's patch at the place the user marked, on the mouth's own outline: bound by
            # name, and a typed size the mouth disagrees with is said, never a refusal (00212239: the confirmed
            # "44 mm" was the flange's recess, the bore behind it 22 mm)
            return bind_by_name(t, intake_patches, exc)
        if not bore:
            return one_out()
        wall = Path(str((t.get("stls") or {}).get("wall") or ""))
        if not wall.name:
            return one_out()
        out_dir = wall.parent
        ws = out_dir.parent
        from meshpipeline.engines.workspace_facts import read_input_kind
        try:
            wrapped = stage_by_inside_wrap(ws, out_dir, intake_patches=intake_patches, input_kind=read_input_kind(ws),
                                           why=_why_words(f"the openings measured on it are not where you marked "
                                                          f"them: {exc}"))
        except Exception as e:  # noqa: BLE001 - the binding's refusal stands, unless the wrap's is the user's
            from meshpipeline.cad.internal_surface import InternalSurfaceError
            if isinstance(e, InternalSurfaceError):
                raise
            logger.debug("internal staging (%s): the inside wrap was not tried at the binding", RULE, exc_info=True)
            wrapped = None
        if wrapped is None:
            return one_out()
        logger.info("internal staging (%s): the confirmed openings were not where the staging measured them; the "
                    "inside wrap built the fluid from them instead (%s)", RULE, str(exc)[:200])
        left = bound_patches(ws, intake_patches)       # INT-tmp28: less any the wrap left as wall (INT-tmp19)
        try:
            return bind_intake(wrapped, left, bore=bore)
        except BindError as exc2:
            return bind_by_name(wrapped, left, exc2)


def _workspace_of(t: dict) -> Path | None:
    """The run's workspace: the staging's folder's parent (every staging writes its STLs one folder down)."""
    wall = str((t.get("stls") or {}).get("wall") or "")
    return Path(wall).parent.parent if wall and Path(wall).is_absolute() else None


#: INT-tmp28: a declared opening the binding finds no opening for is left as wall (one, an inlet and an outlet left)
RULE_ONE_LEFT_AT_BINDING = "INT-tmp28"


def _bind_leaving_one_out(t: dict, patches: list, ws: Path, *, bore: bool):
    """INT-tmp28: the binding with each declared port left out in turn (by name): the first whose leaving out lets the
    rest bind, an inlet and an outlet among them, is left as wall the INT-tmp9 way (internal_surface.leave_as_wall:
    told, a problem to fix, every later reading leaves it out) and that binding returned; None when no single port
    does it (the refusal stands)."""
    from meshpipeline.cad.internal_surface import leave_as_wall, left_as_wall_words
    from meshpipeline.engines.port_binding import BindError, bind_intake
    ports = sorted((p for p in patches if isinstance(p, dict) and str(p.get("type") or "") in ("inlet", "outlet")),
                   key=lambda p: str(p.get("name") or ""))
    for p in ports:
        rest = [q for q in patches if q is not p]
        roles = {str(q.get("type") or "") for q in rest if isinstance(q, dict)}
        if not {"inlet", "outlet"} <= roles:
            continue
        try:
            got = bind_intake(t, rest, bore=bore)
        except BindError:
            continue
        near = p.get("near_mm")
        name = str(p.get("name") or "")
        said = left_as_wall_words(name, [float(v) / 1000.0 for v in near] if near else None)
        leave_as_wall(ws, {name: said})
        logger.warning("internal staging (%s): %s", RULE_ONE_LEFT_AT_BINDING, said)
        return got
    return None


def with_normals(t: dict) -> dict:
    """INT-tmp14: the staging record with a "plane_normal" on each opening that has no "normal" (the B-rep path
    records none): the unit normal of its staged lid's best-fit plane, its sign unknown (never read as "out of the
    fluid"). The binder tells two near-alike openings apart by it; unchanged when a lid cannot be read."""
    ops = t.get("openings") or {}
    stls = t.get("stls") or {}
    if not ops or all((o or {}).get("normal") or (o or {}).get("plane_normal") for o in ops.values()):
        return t
    from meshpipeline.cad.stl_io import read_stl_triangles
    out = dict(ops)
    for name, o in ops.items():
        if (o or {}).get("normal") or name not in stls:
            continue
        try:
            P = np.asarray(read_stl_triangles(Path(stls[name])), float).reshape(-1, 3)
        except (OSError, ValueError):
            continue
        if len(P) < 3:
            continue
        _u, s, vt = np.linalg.svd(P - P.mean(axis=0), full_matrices=False)
        if len(s) < 3 or s[1] <= 0.0 or s[2] > 0.05 * s[1]:
            continue                            # not one flat lid: no plane to tell by
        out[name] = {**o, "plane_normal": [round(float(v), 6) for v in vt[2] / (np.linalg.norm(vt[2]) or 1.0)]}
    return t if out == ops else {**t, "openings": out}


def bind_by_name(t: dict, intake_patches: list, exc: BaseException | None = None) -> tuple[dict, str, str]:
    """INS-54: the inside wrap's record bound to the declaration by name (its openings ARE the confirmed ones), with a
    plain note where a typed size disagrees with the mouth measured where the user marked it."""
    from meshpipeline.engines.port_binding import Binding, apply_binding
    declared = [p for p in intake_patches or [] if isinstance(p, dict)]
    wall = next((str(p.get("name")) for p in declared if str(p.get("type") or "") == "wall"), "wall")
    names = list(t.get("openings") or {})
    out = apply_binding(t, Binding(wall_name=wall, port_map={n: n for n in names}, folded_into_wall=(), evidence=()))
    notes = []
    for p in declared:
        n = str(p.get("name") or "")
        o = (t.get("openings") or {}).get(n)
        if not o:
            continue
        typed = None
        if p.get("diameter_mm"):
            import math
            typed = math.pi * (float(p["diameter_mm"]) / 2.0) ** 2
        elif p.get("width_mm") and p.get("height_mm"):
            typed = float(p["width_mm"]) * float(p["height_mm"])
        got = float(o.get("area") or 0.0) * 1e6
        if typed and got and not 0.75 <= got / typed <= 1.25:
            notes.append(f"{n} measures {got:.0f} mm2 at the place you marked (you gave {typed:.0f} mm2): the mouth's "
                         "own size is meshed")
    out["binding"]["size_notes"] = notes
    note = "bound by name to the openings the inside wrap laid at your marked places" + (
        ". Sizes: " + "; ".join(notes) if notes else "")
    if exc is not None:
        logger.info("internal staging (%s): %s (the binder had said: %s)", RULE, note, str(exc)[:160])
    return out, wall, note


def _why_words(exc: BaseException | str) -> str:
    """The staging's stop, as the reason the wrap was used ('the staging could not close the fluid: ...')."""
    w = " ".join(str(exc).split()).rstrip(".")
    return f"the fluid could not be closed from your CAD as drawn ({w[:220]})" if w else \
        "the fluid could not be closed from your CAD as drawn"


def write_record(wall, out_dir: Path, *, why: str = "") -> dict:
    """The staging record (metres) every internal mesher reads, written into out_dir: a binary STL per patch (the wall
    under "wall"), the one-file named boundary, internal_surface.json."""
    from meshpipeline.cad.stl_io import _write_solid, write_stl_binary
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    V = np.asarray(wall.V, float) / 1000.0
    F = np.asarray(wall.F, np.int64)
    L = np.asarray(wall.labels, np.int64)
    names = ["wall"] + [o.name for o in wall.openings]
    stls: dict[str, str] = {}
    boundary = out_dir / "fluid_boundary.stl"
    openings: dict[str, dict] = {}
    with boundary.open("w", encoding="utf-8") as fh:
        for k, name in enumerate(names):
            T = V[F[L == k]]
            path = out_dir / ("wall.stl" if k == 0 else f"{_file_safe(name)}.stl")
            write_stl_binary(path, T)
            stls[name] = str(path)
            if len(T):
                _write_solid(fh, name, [tuple(map(tuple, t)) for t in T.tolist()])
            if k:
                o = wall.openings[k - 1]
                cr = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]) if len(T) else np.zeros((0, 3))
                a = 0.5 * np.linalg.norm(cr, axis=1)
                area = float(a.sum())
                cen = (T.mean(axis=1) * a[:, None]).sum(axis=0) / area if area > 0 else o.centre / 1000.0
                openings[name] = {"area": round(area, 10), "centroid": [round(float(v), 6) for v in cen],
                                  "normal": [round(float(v), 6) for v in o.normal], "kind": "lid",
                                  "flow_area": round(area, 10), "declared": True}
    lo, hi = V.min(axis=0), V.max(axis=0)
    passage_wall = None
    if len(getattr(wall, "inside_T", ())):
        # CFDREQ-57: the part's own inside faces, wound out of the fluid - where the meshers read the passages
        passage_wall = out_dir / "passage_wall.stl"
        write_stl_binary(passage_wall, np.asarray(wall.inside_T, float) / 1000.0)
    record = {
        "stls": stls,
        "interior_point": [round(float(v) / 1000.0, 7) for v in wall.interior],
        "bbox_min": [round(float(v), 6) for v in lo],
        "bbox_max": [round(float(v), 6) for v in hi],
        "openings": openings,
        "n_wall_faces": int(np.sum(L == 0)),
        "wall_bounds_fluid": True,
        "sealed": {"undeclared_openings": [], "open_rims": []},
        "fluid_boundary": str(boundary),
        "wall_name": "wall",
        "source": "inside_wrap",
        "passage_wall": str(passage_wall) if passage_wall else None,
        "inside_wrap": {"rule": RULE, "why": why, "alpha_mm": wall.record.get("alpha_mm"),
                        "offset_mm": wall.record.get("offset_mm")},
        "facts": {"inside_wrap": {k: wall.record.get(k) for k in ("alpha_mm", "offset_mm", "sealed_gap_mm",
                                                                   "wall_triangles", "volume_mm3", "patches")},
                  "staging_failed": why},
    }
    (out_dir / "internal_surface.json").write_text(json.dumps(record, indent=1, default=str))
    return record


def _copy_record(rec: dict, out_dir: Path) -> dict:
    """The record built once, copied into another engine's staging folder (each engine stages into its own)."""
    import shutil
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    new = json.loads(json.dumps(rec))
    for k, p in rec["stls"].items():
        q = out_dir / Path(p).name
        if Path(p).resolve() != q.resolve():
            shutil.copyfile(p, q)
        new["stls"][k] = str(q)
    if rec.get("passage_wall") and Path(rec["passage_wall"]).exists():
        pw = out_dir / "passage_wall.stl"
        if Path(rec["passage_wall"]).resolve() != pw.resolve():
            shutil.copyfile(rec["passage_wall"], pw)
        new["passage_wall"] = str(pw)
    fb = out_dir / "fluid_boundary.stl"
    if Path(rec["fluid_boundary"]).resolve() != fb.resolve():
        shutil.copyfile(rec["fluid_boundary"], fb)
    new["fluid_boundary"] = str(fb)
    (out_dir / "internal_surface.json").write_text(json.dumps(new, indent=1, default=str))
    return new


def _file_safe(name: str) -> str:
    import re
    return re.sub(r"[^A-Za-z0-9_]", "_", str(name)) or "patch"


__all__ = ["REPORT_FILE", "RULE", "STAGE_SECONDS", "applies", "bind_or_wrap", "delivered_quality", "read_report",
           "stage_by_inside_wrap", "write_record"]
