# Responsibility: THE WRAP STAGE - from the file's triangles to the wall the CAD-fitted mesher grows its layers on, in
# the recipe's order (caps, wrap, projection, sized remesh, gate, measures), with one record and plain outcomes.
# Owns: the order of the steps, their shared sizes (alpha, offset, the cap size, the thin floor, the move tolerance),
# the time each may take, and the record the engine delivers.
# Boundaries: millimetres inside, metres in the file it reads; writes only into its work folder; it raises WrapRefused
# with words when no clean wall can be made. It meshes no volume and picks no engine.
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (the `wrap` stage calls run_wrap_wall), every module of this
# package.
"""THE WRAP STAGE (WRAP-1..6), one call: run_wrap_wall(file, folder, hmax, hmin) -> the record; the wall is written
as `wall.stl` (binary, millimetres, outward, one closed piece) in the folder."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import numpy as np

from meshpipeline.cad.alpha_wrap.wrap import WrapRefused

#: caps and bridges reach this many wrap sizes (alpha): a seam between panels wider than that is a real gap
CAP_ALPHAS = 2.0
#: the size field ignores thickness and gaps under this many wrap offsets (the wrap's own pinches)
THIN_FLOOR_OFFSETS = 2.0
#: the gate may move the surface at most this share of the wall's Hausdorff bound
GATE_TOL_SHARE = 0.5
#: shares of the stage's time: the wrap (with its escalation), the remesh - shares of the STAGE'S time, fixed when it
#: starts (never of what is left after an earlier step: that made a backstop's edge move with the machine's speed)
WRAP_SHARE, REMESH_SHARE = 0.5, 0.25
#: WALL-tmp3: the PRICED time of the smallest-gap tries (the first wrap's: FIRST_PRICE_SHARE below) - a share of the
#: stage's time, planned from sizes under the backstops above
GAP_PLAN_SHARE = 0.2
#: WALL-tmp21: ...the first wrap priced at this share of the stage's planned time (its faces read from two probes),
#: so its safety stop (FIRST_STOP_SHARE of the wrap's share: 0.375 of the stage) sits 1.5 x its price past it. A size
#: priced near the stop finishes or not by the machine's load: owner shape B at 0.96 mm finished in 293 s on one run (4 Dec) and was stopped at 335 s
#: on another; at 1.04 mm (priced 244 s, plan 810 s) it was stopped at 304 s beside five other jobs (5 Dec). The
#: fixed rate table also runs up to 1.3 x fast on fine detailed wraps (895,734 faces at 0.96 mm, 732,800 priced)
FIRST_PRICE_SHARE = 0.25
#: WALL-tmp31, THE WALL IS PLANNED BY ONE FIXED NUMBER: under the progress watch every size and count above is taken
#: from this plan (the standard 30-minute job's wrap share, engines/bodyfit/wrapped_run.WALL_PLAN_JOB_S), never from
#: the caller's seconds - so the first wrap's faces allowed are a count from the soup's triangles alone, and the same
#: file gives the same first size on any machine, at any load, in any job
RULE_PLAN = "WALL-tmp31"
PLAN_S = 810.0
#: WALL-tmp32: on a wall of sheets wrapped two-sided, thicknesses under this many times the sheets' own thickness are
#: the sheets themselves (measured a little over it on the wrap's rounded faces), not a thin feature to size cells by
SHEET_FLOOR_SHARE = 1.5
WALL_FILE = "wall.stl"
RECORD_FILE = "wrap_record.json"


def run_wrap_wall(file_stl_m: Path, workdir: Path, *, hmax_mm: float, hmin_mm: float, timeout_s: float,
                  reason: str = "", budget: int | None = None, lift_target: bool = False, early=None,
                  floor: tuple[int, float, int] | None = None, direct: bool = False, log=print,
                  fit: int | None = None, alpha_min_mm: float | None = None, stop_s: float | None = None,
                  cap: dict | None = None, edge_scale: float = 1.0) -> dict:
    """The wall for a file that is not one clean closed solid. Returns the record (also written as wrap_record.json);
    raises WrapRefused (record attached) when no clean wall can be made. `floor` (axis, place mm, +1 when the air is on
    its + side): the body stands on the ground - the wall is cut at the floor and written open along the contact
    (LAD-cfd-tmp14, cad/alpha_wrap/floor_cut). `direct` (a triangle file): when the file is already one clean closed
    surface its own triangles are re-meshed into the wall, with no caps, wrap or projection (LAD-cfd-tmp15,
    cad/alpha_wrap/direct); otherwise, or when that re-mesh cannot finish, it is wrapped - said either way. `fit`: the
    largest wall the caller's time can layer and fill (WALL-tmp2, remesh.remesh(fit=)), None when not held to it.
    `cap` (WALL-tmp34, the count path): the counts' cap on the wall (engines/bodyfit/bodyfit_mesh.wall_count_cap) -
    with it there is no wall target, no time fit and no field budget; only cap["allowed"] holds the wall.
    `alpha_min_mm` (WALL-tmp9): the wrap is made no finer than this (the caller's retry one size coarser after a wall
    that could not be meshed); the file's own surface is then not tried directly. `timeout_s`: the seconds the stage
    PLANS by (a number from the job's stated time - every size, count and branch comes from it and the counts);
    `stop_s`: what this run really has (WALL-tmp21: the safety stop only; `timeout_s` when not given)."""
    from meshpipeline.cad.alpha_wrap import caps as C
    from meshpipeline.cad.alpha_wrap import direct as DI
    from meshpipeline.cad.alpha_wrap import measure as M
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.cad.alpha_wrap.mesh_ops import read_stl, weld, write_stl
    from meshpipeline.cad.alpha_wrap.words import refused_words

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    from meshpipeline.cad.alpha_wrap import wrap as _WR
    asked_s = float(timeout_s)
    if _WR.WATCHED[0]:
        # WALL-tmp31: under the progress watch the stage plans by the one fixed number, whatever the caller's job had
        timeout_s = PLAN_S
    # WALL-tmp21: the plan's seconds (a number) and this run's real stop (the safety stop only)
    _CLOCK.update(plan=float(timeout_s), stop=t0 + float(stop_s if stop_s else timeout_s))
    if _WR.WATCHED[0]:
        # WATCH-1 (the owner, 5 Dec): no pass of the wall is skipped or cut short for the time left - the stage's
        # safety stop is off; each step keeps only its own planned bound until it is converted to a progress watch
        _CLOCK["stop"] = float("inf")
    rec: dict = {"reason": reason, "steps_s": {}}
    if _WR.WATCHED[0]:
        rec["plan"] = {"rule": RULE_PLAN, "plan_s": float(timeout_s), "caller_s": round(asked_s, 1)}

    def step(name: str, since: float) -> float:
        # a step run again (the wall made again, LAD-cfd-tmp18) adds to its time
        now = time.monotonic()
        rec["steps_s"][name] = round(float(rec["steps_s"].get(name) or 0.0) + now - since, 1)
        log(f"[wrap] {name}: {round(now - since, 1)} s")
        return now

    def refuse(why: str, extra: dict | None = None, *, by_clock: bool = False):
        rec["refused"] = why
        rec["by_clock"] = bool(by_clock)
        rec["words"] = refused_words(why, by_clock=by_clock)
        if extra:
            rec.update(extra)
        _said_watch(rec)
        (workdir / RECORD_FILE).write_text(json.dumps(rec, indent=1, default=float))
        raise WrapRefused(why, rec)

    T = read_stl(file_stl_m) * 1000.0
    pts = T.reshape(-1, 3)
    diag = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) if len(pts) else 0.0
    if diag <= 0:
        refuse("the file has no triangles to wrap")
    V, F = weld(T, tol=1e-7 * diag)
    alpha, offset = WR.sizes(diag)
    rec.update(file_triangles=int(len(T)), diag_mm=round(diag, 6), alpha_mm=alpha, offset_mm=offset)
    t = time.monotonic()
    sizes_ = {"hmax": hmax_mm, "hmin": hmin_mm, "budget": int(budget) if budget else None, "lift_target": lift_target,
              "early": early, "timeout_s": timeout_s, "fit": fit, "cap": cap, "edge_scale": edge_scale}
    if direct and not alpha_min_mm:
        # LAD-cfd-tmp15: a clean closed triangle file is its own wall
        Fo, drec = DI.read_closed(V, F)
        rec["direct"] = drec
        t = step("direct read", t)
        if Fo is not None:
            try:
                _wall(rec, workdir, V, Fo, V, Fo, np.ones(len(Fo), bool), floor=floor, diag=diag, thin_floor=0.0,
                      offset=offset, project=False, ridge_deg=DI.RIDGE_DEG, step=step, refuse=refuse, t=t, **sizes_)
                rec["direct"]["used"] = True
                rec["direct"]["words"] = DI.words(rec["direct"])
                _said_watch(rec)
                rec["seconds"] = round(time.monotonic() - t0, 1)
                (workdir / RECORD_FILE).write_text(json.dumps(rec, indent=1, default=float))
                return rec
            except WrapRefused as exc:
                # the clean file's own re-mesh could not finish: it is wrapped instead, and said
                for k in ("refused", "by_clock", "words"):
                    rec.pop(k, None)
                drec = rec["direct"]
                drec["fell_back"] = exc.words
                rec = {k: rec[k] for k in ("reason", "steps_s", "file_triangles", "diag_mm", "alpha_mm", "offset_mm",
                                           "plan") if k in rec}
                rec["direct"] = drec
        rec["direct"]["words"] = DI.words(rec["direct"])
    cap_mm = CAP_ALPHAS * alpha
    Vc, Fc, caps = C.cap_and_bridge(V, F, cap_mm)
    rec["caps"] = {k: v for k, v in caps.items() if k != "openings"}
    rec["caps"]["openings_top"] = caps["openings"][:6]
    soup = workdir / "soup.stl"
    write_stl(soup, Vc, Fc)
    t = step("caps", t)
    # WALL-tmp3: the first wrap size, coarser than the diagonal's when the wrap would not finish in its time
    Ts = Vc[Fc]
    area = 0.5 * float(np.linalg.norm(np.cross(Ts[:, 1] - Ts[:, 0], Ts[:, 2] - Ts[:, 0]), axis=1).sum())
    # WALL-tmp14: priced from counts; WALL-tmp21: at FIRST_PRICE_SHARE of the plan, so the safety stop trips only on a
    # run about twice slower than the price
    plan_s = FIRST_PRICE_SHARE * float(timeout_s)
    # WALL-tmp20: a file of open sheets (most of its edges open)
    sheets = WR.open_edge_share(F, least=WR.SHEET_MIN_OPEN) > WR.SHEET_OPEN_SHARE
    sk: dict[str, Any] = {"sheets": True} if sheets else {}
    a_first, rec["first_size"] = WR.first_size(soup, workdir, diag, area, seconds=plan_s, soup_triangles=int(len(Fc)),
                                               **sk)
    if rec["first_size"].get("probe"):
        t = step("wrap size", t)
    if sheets and a_first < WR.SHEET_CELL_SHARE * float(hmax_mm) and (
            rec["first_size"].get("probe_hollow") or WR.WATCHED[0]):
        # ...that the wrap goes inside: wrapped on both sides, no finer than the plan's wall cell needs (WALL-tmp32:
        # every file of sheets - the probe's reading at its one size was what decided before, and a barrel of skin and
        # frames read under the hollow share there was wrapped at the diagonal's size for 45 minutes)
        rec["first_size"]["sheets_alpha_mm"] = a_first = min(WR.SHEET_CELL_SHARE * float(hmax_mm),
                                                             WR.ALPHA_MAX_SHARE * diag)
    coarser = a_first > WR.sizes(diag)[0] * 1.0001
    if alpha_min_mm and float(alpha_min_mm) > a_first:
        # WALL-tmp9: the retry one size coarser
        a_first, coarser = float(alpha_min_mm), True
        rec["first_size"]["alpha_min_mm"] = round(float(alpha_min_mm), 6)
    # WALL-tmp3: the wrap and the smallest-gap tries share one WRAP_SHARE of the stage's time
    wrap_by = time.monotonic() + WRAP_SHARE * float(timeout_s)
    wk = dict(sk)
    if sheets and WR.WATCHED[0]:
        # WALL-tmp32: a sheet wrapped on both sides is SHEET_THICK_SHARE of the wall cell thick, centred on it
        wk["sheet_offset"] = 0.5 * WR.SHEET_THICK_SHARE * float(hmax_mm)
    if WR.WATCHED[0] and float(rec["first_size"].get("faces_allowed") or 0) > 0:
        # WALL-tmp29: the wrap is held to the faces its plan counted (a count, never a clock)
        wk["faces_plan"] = float(rec["first_size"]["faces_allowed"])
    if stop_s:
        wk["stop"] = _CLOCK["stop"] - STAGE_RESERVE_S        # (WALL-tmp21: the real stop, when the caller gave one)
    try:
        if coarser:
            wrapped = WR.wrap_outside(soup, workdir, diag, timeout=WRAP_SHARE * float(timeout_s), alpha=a_first,
                                      **wk)
        else:
            wrapped = WR.wrap_outside(soup, workdir, diag, timeout=WRAP_SHARE * float(timeout_s), **wk)
    except WrapRefused as exc:
        refuse(exc.words, {"wrap": exc.record}, by_clock=bool(exc.record.get("by_clock")))
    t = step("wrap", t)
    both_sides = bool(wrapped.record.get("sheets"))
    if not both_sides:
        # LAD-cfd-tmp16: the smallest gap that still closes the body - features wider than its real leaks are kept;
        # gaps narrower than the smallest wall cell are sealed whatever (WALL-tmp20: sheets wrapped on both sides
        # close nothing)
        wrapped = WR.smallest_gap(soup, workdir, wrapped,
                                  floor_alpha=max(0.5 * float(hmin_mm), float(alpha_min_mm or 0.0)),
                                  # WATCH-1: under the watch no clock bounds the finer wrap (its count cap does)
                                  timeout=float("inf") if WR.WATCHED[0] else
                                  max(0.0, min(wrap_by - time.monotonic(), _left())),
                                  seconds=GAP_PLAN_SHARE * float(timeout_s), soup=(Vc, Fc))
    rec["gap"] = wrapped.record.get("gap")
    rec["wrap"] = wrapped.record
    # WALL-tmp21: the wrap's trips (a size too slow for its safety stop, the next planned size taken), said
    pr = rec["first_size"].get("probe") or {}
    if (pr.get("by_clock") or pr.get("half_by_clock") or wrapped.record.get("coarser_for_time")
            or any("did not finish" in str((t_ or {}).get("failed") or "")
                   for t_ in ((rec["gap"] or {}).get("tries") or []))):
        rec.setdefault("clock_cuts", []).append("the wrap")
    if wrapped.record.get("coarser_for_stuck"):
        # WATCH-1: the sizes the progress watch stopped (stalled / crawling), each with its sentence
        rec["watch_words"] = [str((w or {}).get("words") or "") for w in wrapped.record["coarser_for_stuck"] if w]
    alpha = wrapped.alpha
    # WALL-tmp3: a wrap started coarser for its time sits its own offset off the file
    offset = wrapped.offset
    rec["alpha_mm"], rec["offset_mm"] = alpha, offset
    rec["sealed_gap_mm"] = round(2.0 * alpha, 4)
    t = step("smallest gap", t)
    Tc = Vc[Fc]
    wet, wrec = M.wetted_faces(Tc, alpha)
    # ...and of those, the ones the wrap's air reaches (not behind an opening it sealed)
    wet, srec = M.behind_sealed(Tc, wet, wrapped.V, wrapped.F, alpha)
    rec["wetted"] = {**wrec, **srec}
    if both_sides:
        # WALL-tmp20: the wall stays where the wrap laid it, an offset off each face of every sheet (laid onto a sheet
        # with no thickness, its two sides would meet); said
        rec["sheets"] = {**wrapped.record["sheets"], "open_edge_share": round(WR.open_edge_share(F), 4)}
    thin_floor = THIN_FLOOR_OFFSETS * offset
    project = not both_sides
    if both_sides and rec["sheets"].get("thickness_rule"):
        # WALL-tmp32: the sheets' own two-sided thickness is no feature to size cells by (only real gaps and parts
        # thicker than it are), and faces drawn with real thickness - closed pieces of the file - are laid back on
        thin_floor = SHEET_FLOOR_SHARE * 2.0 * offset
        solid = WR.closed_piece_faces(Fc)
        rec["sheets"].update(cell_mm=round(float(hmax_mm), 4), share_of_cell=WR.SHEET_THICK_SHARE,
                             solid_faces=int((solid & wet).sum()))
        rec["sheets"]["words"] = WR.sheet_thickness_words(float(rec["sheets"]["thickness_mm"]))
        if (solid & wet).any():
            wet, project = wet & solid, True
    _wall(rec, workdir, wrapped.V, wrapped.F, Vc, Fc, wet, floor=floor, diag=diag,
          thin_floor=thin_floor, offset=offset, project=project, ridge_deg=None, step=step,
          last_rung=True, refuse=refuse, t=t, **sizes_)
    _said_watch(rec)
    rec["seconds"] = round(time.monotonic() - t0, 1)
    (workdir / RECORD_FILE).write_text(json.dumps(rec, indent=1, default=float))
    return rec


def _wall(rec: dict, workdir: Path, Ws: np.ndarray, WsF: np.ndarray, Vc: np.ndarray, Fc: np.ndarray, wet: np.ndarray, *,
          floor, diag: float, thin_floor: float, offset: float, project: bool, ridge_deg: float | None, step, refuse,
          t: float, hmax: float, hmin: float, budget: int | None, lift_target: bool, early, timeout_s: float,
          fit: int | None = None, last_rung: bool | None = None, cap: dict | None = None, edge_scale: float = 1.0) -> None:
    """From the skin (Ws, WsF: the wrap's, or a clean file's own) to the wall written in `workdir`: the floor cut (a body
    on the ground), the projection back onto the file's wetted faces (`project`: the wrap's skin), the sized remesh
    (`ridge_deg`: the edges mmgs keeps, None its default), the gate, the measures. Fills `rec`; `refuse` raises."""
    from meshpipeline.cad.alpha_wrap import floor_cut as FC
    from meshpipeline.cad.alpha_wrap import project as PJ
    hmax_mm = float(hmax)
    Tc = Vc[Fc]
    fl = FC.Floor.of(floor)
    lab = None
    if fl is not None:
        # LAD-cfd-tmp14: THE BODY ON THE GROUND - the skin cut at the floor, its footprint capped flat (patch CAP) until
        # the gate; the file's own faces over the floor are what the wall is pulled onto and measured against
        cut_tol = FC.SNAP_SHARE * diag
        real = fl
        try:
            # WALL-tmp26: a contact that touches itself is cut a little higher (the wall set down on the floor at the end)
            fl, (Vs, Fs, par), (Ws, WsF, lab), pockets, crec = FC.cut_and_cap(Vc, Fc, Ws, WsF, fl, h=hmax_mm,
                                                                               tol=cut_tol)
        except FC.FloorCutRefused as exc:
            refuse(exc.words, {"floor_cut": exc.record})
        Tc, wet = Vs[Fs], wet[par]
        rec["floor_cut"] = {"rule": FC.RULE, "floor": [real.axis, real.at, real.up], "pockets": pockets, **crec}
        t = step("floor cut", t)
    Vp = np.asarray(Ws, float)
    # WALL-tmp11: the wrapped skin before it is laid onto the file - it never crosses itself (the mend's last hold)
    skin = (np.asarray(Ws, float).copy(), np.asarray(WsF, np.int64).copy()) if project else None
    if project:
        from meshpipeline.cad.alpha_wrap import features as FE
        # WALL-tmp24: seams narrower than about the wall's cell near detail stay bridged (BRIDGE_ALPHAS of the wrap
        # size, which seals what is narrower than itself anyway; never wider than the plan's wall cell)
        Vp, prec = PJ.project_back(Ws, WsF, Tc, wet, offset,
                                   bridge_mm=min(BRIDGE_ALPHAS * float(rec.get("alpha_mm") or offset / 0.1), hmax_mm))
        pin = None
        if lab is not None and fl is not None:
            # the cap and the contact stay where they are; no point by the contact is pulled through the floor
            pin = np.zeros(len(Ws), bool)
            pin[WsF[lab == FC.CAP].ravel()] = True
            Vp[pin] = Ws[pin]
            h0, hp = fl.height(Ws), fl.height(Vp)
            low = ~pin & (hp < FC.KEEP_HEIGHT_SHARE * h0)
            Vp[low, fl.axis] = fl.at + fl.up * FC.KEEP_HEIGHT_SHARE * h0[low]
            prec["held_over_floor"] = int(low.sum())
        rec["projection"] = prec
        t = step("projection", t)
        # LAD-cfd-tmp18: the file's sharp edges and the lines where its parts meet, back on the skin as rows of edges
        alpha = float(rec.get("alpha_mm") or offset / 0.1)
        plain = (Vp, WsF, lab)
        reach = FE.REACH_ALPHAS * alpha
        if _left() >= 2.0 * PASS_MIN_S:
            Vf, Ff, parent, rec["features"] = FE.recover(Vp, WsF, Tc, wet, reach=reach, pinned=pin,
                                                         seconds=_cap(FE_SHARE * _CLOCK["plan"]))
            if rec["features"].get("stopped_for_time") or rec["features"].get("crossing_rounds_cut_for_time"):
                rec.setdefault("clock_cuts", []).append("tracing the sharp edges")
        else:
            # WALL-tmp21: a trip - this run has not the time to make the wall with them and again without; said
            Vf, Ff, parent = Vp, WsF, np.arange(len(WsF))
            rec["features"] = {"rule": FE.RULE, "edge_points": 0, "skipped_for_time": True}
            rec.setdefault("clock_cuts", []).append("tracing the sharp edges")
        t = step("sharp edges", t)
        (workdir / GRAFT_FILE).unlink(missing_ok=True)       # (WALL-tmp19: only this wrap's edged wall is ever used)
        tries = 0
        held_before = np.zeros(len(Vp), bool)
        while int(rec["features"].get("edge_points") or 0) > 0:
            try:
                t = _clean_wall(rec, workdir, Vf, Ff, None if lab is None else lab[parent], Tc, wet, fl=fl,
                                offset=offset, thin_floor=thin_floor, ridge_deg=ridge_deg, step=step, refuse=refuse, t=t,
                                hmax=hmax, hmin=hmin, budget=budget, lift_target=lift_target, early=early,
                                timeout_s=timeout_s, fit=fit, cap=cap, last=False, skin=skin, plain=(plain[0], plain[1]), edge_scale=edge_scale)
                return
            except WrapRefused as exc:
                failed = rec.pop("remesh_failed", None)
                if failed is not None:
                    # WALL-tmp6: the re-meshing failed with the recovered edges - the wall is made without them, said
                    for k in ("refused", "by_clock", "words", "remesh"):
                        rec.pop(k, None)
                    rec["features"] = {**rec["features"], "dropped": failed, "dropped_for": "remesh"}
                    t = time.monotonic()
                    break
                spots = rec.pop("crossed_with_features", None)
                if spots is None:
                    raise
                for k in ("refused", "by_clock", "words"):
                    rec.pop(k, None)
                t = time.monotonic()                 # (the failed wall's re-mesh and gate are in their own steps)
                tries += 1
                feats = rec["features"]
                if tries > FEATURE_RETRIES or not len(spots):
                    # ...a wall that still crosses itself with them is made without them, and said
                    rec["features"] = {**feats, "dropped": exc.words}
                    break
                # LAD-cfd-tmp18: where the wall crossed itself, the edges are left off (the skin there held as
                # projected) and the rest put back again
                held = _near(Vp, np.asarray(spots, float), FEATURE_HOLD_REACHES * reach) | held_before
                held_before = held.copy()
                if pin is not None:
                    held |= pin
                Vf, Ff, parent, rec["features"] = FE.recover(Vp, WsF, Tc, wet, reach=reach, pinned=held)
                rec["features"]["held_round_crossings"] = [*feats.get("held_round_crossings", []),
                                                           {"spots": int(len(spots)), "points_held": int(held.sum()),
                                                            "where_mm": np.round(np.asarray(spots, float), 2).tolist(),
                                                            "reach_mm": round(float(reach), 4)}]
                t = step("sharp edges", t)
        Vp, WsF, lab = plain if int(rec["features"].get("edge_points") or 0) == 0 or "dropped" in rec["features"]             else (Vf, Ff, None if lab is None else lab[parent])
        if "dropped" in rec["features"] and not _pass_fits(rec):
            # WALL-tmp21: a trip - this run has not the time to re-mesh the wall again without the edges: the next rung
            # down, the laid skin itself (through the same gate), said
            rec["raw_after_gate"] = "this run was slower than planned"
            _clean_wall(rec, workdir, Vp, WsF, lab, Tc, wet, fl=fl, offset=offset, thin_floor=thin_floor,
                        ridge_deg=ridge_deg, step=step, refuse=refuse, t=t, hmax=hmax, hmin=hmin, budget=budget,
                        lift_target=lift_target, early=early, timeout_s=timeout_s, fit=fit, cap=cap, last=True, raw=True,
                        skin=skin, edge_scale=edge_scale)
            return
    # (WALL-tmp6's last rung is the wrapped skin; a clean file's own triangles that cannot be re-meshed are wrapped
    # instead, LAD-cfd-tmp15 - the caller does it on the refusal)
    _clean_wall(rec, workdir, Vp, WsF, lab, Tc, wet, fl=fl, offset=offset, thin_floor=thin_floor, ridge_deg=ridge_deg,
                step=step, refuse=refuse, t=t, hmax=hmax, hmin=hmin, budget=budget, lift_target=lift_target, early=early,
                timeout_s=timeout_s, fit=fit, cap=cap, last=project if last_rung is None else last_rung, skin=skin, edge_scale=edge_scale)


#: LAD-cfd-tmp18: a wall that crosses itself with the recovered edges is made again this many times with the edges left
#: off round the crossings (points within FEATURE_HOLD_REACHES x the edges' reach of one, every round's spots kept), then
#: without any edges. Off by default: on the external batch's vehicle the crossings moved rather than went (111 crossing
#: triangles, then 18, then 21 elsewhere), each round a re-mesh and a gate (about 300 s) for nothing
FEATURE_RETRIES = 0
FEATURE_HOLD_REACHES = 2.0
#: WALL-tmp16: one local re-mesh round's safety stop, as a share of the stage's time (planned it costs one read and
#: write of the wall - well under a full re-mesh)
LOCAL_SHARE = 0.05


#: WALL-tmp19: the edged wall kept aside while the plain wall is made, and the grafting's safety stop (a share of the
#: stage's time: planned it is a few crossing checks of the wall)
GRAFT_FILE = "edged_wall.npz"
GRAFT_SHARE = 0.1
#: WALL-tmp23: the last rung under the laid skin - the wrapped surface itself
WRAPPED_WALL_RULE = "WALL-tmp23"
#: WALL-join1, ONE BAD SPOT NEVER ENDS THE RUN (the owner): a wall that is closed, faces one way and crosses nowhere,
#: but still holds flat folds or needles after every rung, is handed on with them placed and told - the fill's own
#: fold mend (engines/bodyfit/wall_spot_mend, LAD-cfd-tmp76) mends them where they are. gate.FOLDS_REFUSE = [True]
#: restores the old way (the wrap refused on them).
RULE_FOLDS_ON = "WALL-join1"


def _folds_handed_on(ck: dict) -> dict:
    """WALL-join1: the record and plain words for a wall handed on with flat folds or needles left."""
    nf, nn = int(ck.get("flat_folds") or 0), int(ck.get("needles") or 0)
    at = [list(p) for p in (ck.get("fold_spots") or [])[:20]]
    n = nf + nn
    near = ("" if not at else " near " + "; ".join(f"({p[0]:g}, {p[1]:g}, {p[2]:g}) mm" for p in at[:3])
            + (f" and {len(at) - 3} more place{'s' if len(at) - 3 != 1 else ''}" if len(at) > 3 else ""))
    words = (f"{n} wall triangle{'s' if n != 1 else ''} lay folded flat or very thin{near}; they were mended where they "
             "are in the next step rather than stopping the mesh.")
    return {"rule": RULE_FOLDS_ON, "flat_folds": nf, "needles": nn, "places": at, "words": words}


#: WALL-tmp21: THE PLAN IS MADE ONCE, FROM COUNTS AND THE PLANNED SECONDS. `timeout_s` is a number the caller plans by
#: (engines/bodyfit/wrapped_run: from the job's stated minutes, never from the time left) - the same deadline gives the
#: same plan on any load (joined tree 2, 5 Dec: two runs of one part planned 673.65 s and 677.7 s from the time left,
#: so two first wrap sizes and two walls). Every step's time limit is a fixed share of those planned seconds - a safety
#: stop, never a size, a count or a branch; the real clock (`stop_s`, what this run really has) only caps them. A stop
#: that fires is a TRIP, the one way two runs may differ: recorded (clock_cuts) and said ("this run was slower than
#: planned, so at ... it took the next coarser planned step"); a pass is begun only with PASS_MIN_S really left, else the
#: next rung down the planned ladder is taken at once (the edged wall, the plain wall, the laid skin itself, the
#: wrapped surface itself). Never a refusal for time. STAGE_RESERVE_S is kept for the measures and the writing.
#: The gate's work is bounded by counts (gate.REDO_ROUNDS, its moves); GATE_SHARE is its safety stop, set past what a
#: large wall's counted work takes (lab b001_045, 5 Dec: 279,374 triangles, 483 slivers - stopped at 0.3 of 810 s)
GATE_SHARE = 0.45
#: WALL-tmp24 (cad/alpha_wrap/project.py): the bridge width against the wrap size - owner shape B's wall cells near
#: detail were 0.72 mm (p50) under a 1.47 mm wrap
BRIDGE_ALPHAS = 0.5
CLEAN_UP = "the wall's clean-up"
GATE_MIN_S = 20.0
REMESH_MIN_S = 60.0
FE_SHARE = 0.15
STAGE_RESERVE_S = 30.0
PASS_MIN_S = 120.0
CORNER_SHARE = 0.1
_CLOCK = {"stop": float("inf"), "plan": float("inf")}


def _watch_facts(node, out: list) -> None:
    """Every progress-watch record (a dict with "verdict" and "words" under a "watch" / "watch_stops" key) in `node`."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("watch", "watch_stops", "half_watch"):
                for f in (v if isinstance(v, list) else [v]):
                    if isinstance(f, dict) and f.get("verdict") and f.get("words"):
                        out.append(f)
            else:
                _watch_facts(v, out)
    elif isinstance(node, list):
        for v in node:
            _watch_facts(v, out)


def _said_watch(rec: dict) -> None:
    """WATCH-1: each step the progress watch stopped is said once with the wall (rec["watch_words"], in order); the
    longest quiet each watched kind showed goes beside it as information only (rec["watch_quiet_s"])."""
    from meshpipeline.cad.alpha_wrap import watched as WA
    facts: list = []
    _watch_facts({k: v for k, v in rec.items() if k != "watch_words"}, facts)
    words = list(dict.fromkeys([*(str(w) for w in rec.get("watch_words") or [] if w),
                                *(str(f["words"]) for f in facts)]))
    if words:
        rec["watch_words"] = words
    if WA.on() and WA.QUIET:
        rec["watch_quiet_s"] = dict(WA.QUIET)


def _left() -> float:
    """Seconds this run REALLY has left in the stage (WALL-tmp21's safety stop), the reserve taken off."""
    return _CLOCK["stop"] - STAGE_RESERVE_S - time.monotonic()


#: WALL-join3, NO STEP OF THE WALL IS HANDED A CLOCK UNDER THE WATCH: under the progress watch (wrap.WATCHED) every
#: step's `seconds` / `timeout` is infinite - each step already ran stall-only there (the gate, the corners, the stitch,
#: the re-meshers and the wrap program read their bound only with the watch off), now no planned share is even passed.
#: STEP_CLOCKS = [True] restores the planned shares (still unread by the watched steps).
STEP_CLOCKS = [False]
RULE_NO_STEP_CLOCK = "WALL-join3"


def _cap(planned_s: float, floor: float = GATE_MIN_S) -> float:
    """A step's safety stop: its planned seconds, cut to what is really left (never under `floor`). WALL-join3: none
    under the progress watch."""
    from meshpipeline.cad.alpha_wrap import wrap as _WR
    if _WR.WATCHED[0] and not STEP_CLOCKS[0]:
        return float("inf")
    return max(float(floor), min(float(planned_s), _left()))


def _pass_fits(rec: dict, where: str = "making the wall again") -> bool:
    """WALL-tmp21: a pass of the wall may be begun (PASS_MIN_S really left); else a trip, said."""
    if _left() >= PASS_MIN_S:
        return True
    rec.setdefault("clock_cuts", []).append(where)
    return False


def _trip_if(rec: dict, grec: dict, where: str = "the wall's clean-up") -> None:
    """WALL-tmp21: a step's safety stop fired (its record says timed_out / stopped_for_time) - a trip, said."""
    if grec.get("timed_out") or grec.get("stopped_for_time"):
        rec.setdefault("clock_cuts", []).append(where)


def _gate_s() -> float:
    from meshpipeline.cad.alpha_wrap import gate as G
    return _cap(min(G.GATE_SECONDS, GATE_SHARE * _CLOCK["plan"]))


def _remesh_s(timeout_s: float) -> float:
    return _cap(REMESH_SHARE * float(timeout_s), REMESH_MIN_S)


def _graft(rec: dict, path: Path, W, WF, ck: dict, *, tol: float, timeout_s: float, step, t: float):
    """WALL-tmp19: the plain wall (W, WF, its checks `ck`) swapped for the edged wall kept at `path` with the plain
    wall's triangles stitched in round each spot it crossed, when that is clean through the gate; said. Returns
    (W, WF, ck, t), unchanged when it is not."""
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import graft as GR
    from meshpipeline.cad.alpha_wrap.mesh_ops import float32_round
    z = np.load(path)
    Wg, WFg, grec = GR.graft(z["W"], z["F"], W, WF,
                             seconds=_cap(GRAFT_SHARE * float(timeout_s)))
    _trip_if(rec, grec, "the stitching round the spots")
    if grec.get("passes") and grec.get("places"):
        Wg, WFg, lg = G.gate(Wg, WFg, tol=tol, target=None, seconds=_gate_s(), several=True)
        _trip_if(rec, lg)
        Wg = float32_round(Wg)
        ckg = G.checks(Wg, WFg, several=True)
        grec["slivers"] = {"before": lg["before"]["slivers"], "after": int(lg["checks"].get("slivers") or 0)}
        grec["passes"] = bool(ckg["passes"])
        _graft_left(grec, ckg)
        if grec["passes"]:
            grec["words"] = GR.words(grec)
            feats = rec.get("features") or {}
            # the traced edges are on the wall again, but for the spots
            rec["features"] = {k: v for k, v in feats.items() if k not in ("dropped", "dropped_for")}
            rec["features"]["kept_except_at"] = {"rule": GR.RULE, "spots": int(grec["places"]),
                                                 "was_dropped": feats.get("dropped")}
            rec["gate"]["checks"] = ckg
            W, WF, ck = Wg, WFg, ckg
    if isinstance(rec.get("graft"), dict):
        grec["in_the_ladder"] = rec["graft"]          # what the try inside the wall's ladder found, kept
    rec["graft"] = grec
    return W, WF, ck, step("sharp edges kept round the spots", t)


def _graft_local(rec: dict, W, WF, ck: dict, sources: list, *, tol: float, timeout_s: float, step, t: float):
    """WALL-tmp19 inside the wall's ladder: W, WF (checks `ck`, failing on crossings or shared edges) with each
    source skin in turn stitched in round the spots, until one comes out clean through the gate's sliver pass. Returns
    (W, WF, ck, t), unchanged when none does; the record (rec["graft"]) says which and where."""
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import graft as GR
    from meshpipeline.cad.alpha_wrap.mesh_ops import float32_round
    feats = rec.get("features") or {}
    edges = bool(int(feats.get("edge_points") or 0)) and "dropped" not in feats
    tries: list[dict] = []
    for Vs, Fs, name in sources:
        Wg, WFg, grec = GR.graft(W, WF, np.asarray(Vs, float), np.asarray(Fs, np.int64),
                                 seconds=_cap(GRAFT_SHARE * float(timeout_s)))
        _trip_if(rec, grec, "the stitching round the spots")
        grec.pop("labels", None)
        grec["source"] = name
        if grec.get("passes") and grec.get("places"):
            Wg, WFg, lg = G.gate(Wg, WFg, tol=tol, target=None, seconds=_gate_s(), several=True)
            _trip_if(rec, lg)
            Wg = float32_round(Wg)
            ckg = G.checks(Wg, WFg, several=True)
            grec["slivers"] = {"before": lg["before"]["slivers"], "after": int(lg["checks"].get("slivers") or 0)}
            grec["passes"] = bool(ckg["passes"])
            _graft_left(grec, ckg)
            if grec["passes"]:
                grec["words"] = GR.words(grec, edges=edges)
                if tries:
                    grec["earlier"] = tries
                rec["graft"] = grec
                rec["gate"]["checks"] = ckg
                return Wg, WFg, ckg, step("wall re-made round the spots", t)
        tries.append({k2: grec.get(k2) for k2 in ("source", "crossing_before", "places", "passes", "seconds",
                                                  "flat_folds_left", "needles_left", "kept_words") if k2 in grec})
    rec["graft"] = {"rule": GR.RULE, "passes": False, "tries": tries}
    return W, WF, ck, step("wall re-made round the spots", t)


def _graft_left(grec: dict, ckg: dict) -> None:
    """WALL-tmp37 (2): a stitched wall that does not pass is never handed on - what it would have left is recorded, and
    when that is flat folds the words say the wall was kept as it was there (said with the wall)."""
    if grec.get("passes"):
        return
    nf, nn = int(ckg.get("flat_folds") or 0), int(ckg.get("needles") or 0)
    grec.update(flat_folds_left=nf, needles_left=nn)
    if nf or nn:
        at = ckg.get("fold_spots") or []
        grec["kept_words"] = (f"Stitching the wall round {int(grec.get('places') or 0)} spot"
                              f"{'s' if int(grec.get('places') or 0) != 1 else ''} would have left a triangle folded "
                              f"flat onto its neighbour at {max(1, len(at))} place{'s' if len(at) > 1 else ''}, so the "
                              "wall there was kept as it was before the stitching.")


def _faults(ck: dict) -> str:
    """What keeps a wall from passing, in plain words (WALL-tmp37: the flat folds and needles too, with where)."""
    folded = int(ck.get("flat_folds") or 0) + int(ck.get("needles") or 0)
    at = ck.get("fold_spots") or []
    return ", ".join(s for s in (
        f"{ck['open_edges']} open edges" if ck.get("open_edges") else "",
        f"{ck['crossing_triangles']} crossing triangles" if ck.get("crossing_triangles") else "",
        f"{ck['nested_pieces']} pieces inside another" if ck.get("nested_pieces") else "",
        f"{ck['inward_pieces']} pieces facing inward" if ck.get("inward_pieces") else "",
        (f"{folded} triangles folded flat onto a neighbour at {len(at)} place{'s' if len(at) != 1 else ''}, near "
         + "; ".join(f"({p[0]:g}, {p[1]:g}, {p[2]:g}) mm" for p in at[:3])) if folded and at else
        (f"{folded} triangles folded flat onto a neighbour" if folded else "")) if s)


def _near(V: np.ndarray, spots: np.ndarray, r: float) -> np.ndarray:
    """The points of V within r (mm) of any of `spots`."""
    from scipy.spatial import cKDTree
    out = np.zeros(len(V), bool)
    if len(spots) and len(V):
        d, _ = cKDTree(spots).query(np.asarray(V, float), distance_upper_bound=float(r))
        out = np.isfinite(d)
    return out


def _clean_wall(rec: dict, workdir: Path, Vp, WsF, lab, Tc, wet, *, fl, offset: float, thin_floor: float, ridge_deg,
                step, refuse, t: float, hmax: float, hmin: float, budget, lift_target: bool, early,
                timeout_s: float, fit: int | None = None, last: bool = True, raw: bool = False,
                skin: tuple[np.ndarray, np.ndarray] | None = None,
                plain: tuple[np.ndarray, np.ndarray] | None = None, tight: bool = False,
                cap: dict | None = None, edge_scale: float = 1.0) -> float:
    """The projected skin re-meshed (WRAP-4), gated clean (WRAP-5), written and measured; the clock after it. `last`
    (WALL-tmp6): when the re-meshing fails, or its wall cannot be gated clean, the skin itself is the wall (`raw`: made
    so at once); else (a wall with recovered edges, made again without them by the caller) the failure is refused with
    rec["remesh_failed"]. `edge_scale` (ENG-tmp2): the user's "finer at the edges", handed to the re-mesh's sizes."""
    from meshpipeline.cad.alpha_wrap import floor_cut as FC
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import measure as M
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap.mesh_ops import float32_round, write_stl
    hmax_mm, hmin_mm = float(hmax), float(hmin)
    # WALL-tmp34: on the count path the field is not held to a budget (the counts' cap is applied in the re-mesh)
    budget_n = int(budget) if budget else (RM.FIELD_UNCAPPED if cap else RM.TRI_BUDGET)
    sizes = None
    if lab is not None and fl is not None:
        sizes, rec["floor_cut"]["sizes"] = FC.wall_sizes(Vp, WsF, lab, fl, hmax=hmax_mm, hmin=hmin_mm,
                                                         thin_floor=thin_floor, budget=budget_n)
    try:
        if raw:
            raise RuntimeError(str(rec.get("raw_after_gate") or "the re-meshed wall could not be made clean"))
        W, WF, rrec = RM.remesh(Vp, WsF, workdir / "remesh", hmax=hmax_mm, hmin=hmin_mm, thin_floor=thin_floor,
                                timeout=_remesh_s(timeout_s), budget=budget_n,
                                # WALL-tmp34: the count path has no wall target (an arbitrary count) and no time fit
                                target=None if (lift_target or cap) else RM.WALL_TARGET, early=early, patch=lab,
                                sizes=sizes, ridge_deg=ridge_deg, fit=None if (lift_target or cap) else fit,
                                panel_hausd_share=None if tight else RM.WRAP_PANEL_HAUSD_SHARE,
                                **({"cap": cap, "edge_scale": edge_scale} if cap else {}))
    except RM.StepAside as exc:
        refuse(exc.words, {"remesh": exc.record, "stepped_aside_after_first_pass": True})
    except RuntimeError as exc:
        # mmgs failed, ran out of its time, or would make a wall past what it takes (RM.WallTooBig, RM.ClockStop)
        why = exc.words if isinstance(exc, RM.WallTooBig) else str(exc)
        if isinstance(exc, RM.ClockStop):
            rec.setdefault("clock_cuts", []).append("the wall's re-meshing")      # WALL-tmp21: a trip, said
        if isinstance(exc, RM.Stuck):
            # WATCH-1: the re-mesher stuck - this pass alone failed; the next planned rung (never the same pass again)
            rec.setdefault("watch_stops", []).append(exc.watch)
        if (not raw and not tight and not isinstance(exc, (RM.WallTooBig, RM.ClockStop, RM.Stuck))
                and _pass_fits(rec)):
            # WALL-tmp18: the re-mesher failing at the looser panel bound is tried once at the plain bound (lab 002
            # and 044, 4 Dec: it stopped on their edged walls)
            rec["panel_tight_retry"] = {"rule": RM.RULE_PANEL, "remesh_failed": why}
            return _clean_wall(rec, workdir, Vp, WsF, lab, Tc, wet, fl=fl, offset=offset, thin_floor=thin_floor,
                               ridge_deg=ridge_deg, step=step, refuse=refuse, t=t, hmax=hmax, hmin=hmin, budget=budget,
                               lift_target=lift_target, early=early, timeout_s=timeout_s, fit=fit, cap=cap, last=last,
                               skin=skin, plain=plain, tight=True, edge_scale=edge_scale)
        if not last:
            # WALL-tmp6: with the recovered edges - the caller makes the wall again without them
            rec["remesh_failed"] = why
            refuse(why, {"remesh": getattr(exc, "record", None) or {"failed": why}})
        # WALL-tmp6, the last rung: the projected wrap skin itself is the wall (closed and checked by the gate below),
        # without the re-meshing pass - recorded and said
        W, WF = np.asarray(Vp, float).copy(), np.asarray(WsF, np.int64).copy()
        rrec = {"rule": RM.RULE_RAW, "raw_skin": why, "triangles": int(len(WF)),
                "patch_labels": None if lab is None else np.asarray(lab, np.int64).copy()}
    WL = rrec.pop("patch_labels", None)
    if rrec.get("second_pass_failed") and "did not finish" in str(rrec["second_pass_failed"].get("why") or ""):
        rec.setdefault("clock_cuts", []).append("the wall's re-meshing")          # WALL-tmp21: a trip, said
    rec["remesh"] = rrec
    t = step("remesh", t)
    if not raw and rec.get("projection") is not None and not rec.get("sheets") and not rrec.get("raw_skin"):
        # WALL-tmp22: the file's inside corners back on the made wall (a fin's root, a step's foot), before the gate
        from meshpipeline.cad.alpha_wrap import features as FE
        pin_c = None
        if fl is not None and WL is not None:
            pin_c = np.zeros(len(W), bool)
            pin_c[np.unique(WF[np.asarray(WL) == FC.CAP])] = True
        feats = rec.get("features") or {}
        if FE.LAY_AFTER_REMESH[0] and "dropped" not in feats:
            # WALL-tmp36: every sharp line of the file one chain of wall edges on the made wall (the tracing again,
            # after the re-mesh; ends near the line moved onto it instead of a sliver split). Where a wall crossed
            # itself with the edges (LAD-cfd-tmp18's rounds) they stay off here too; a wall made without its edges
            # (dropped) keeps WALL-tmp22's corner step below
            held_r = feats.get("held_round_crossings") or []
            where = [s for h in held_r for s in (h.get("where_mm") or [])]
            if where:
                r_h = FEATURE_HOLD_REACHES * max(float(h.get("reach_mm") or 0.0) for h in held_r)
                hold = _near(W, np.asarray(where, float), r_h)
                pin_c = hold if pin_c is None else (pin_c | hold)
            W, WF, lpar, crec = FE.recover(W, WF, Tc, wet, reach=FE.REACH_ALPHAS * float(rec.get("alpha_mm") or 0.0),
                                           pinned=pin_c, snap_share=FE.LAY_SNAP_SHARE)
            crec["rule_after_remesh"] = FE.LAY_RULE
            if WL is not None:
                WL = np.asarray(WL)[lpar]
            rec["corners"] = crec
            t = step("sharp edges on the wall", t)
        else:
            W, crec = FE.snap_corners(W, WF, Tc, wet, reach=FE.REACH_ALPHAS * float(rec.get("alpha_mm") or 0.0),
                                      pinned=pin_c, seconds=_cap(CORNER_SHARE * _CLOCK["plan"]))
            rec["corners"] = crec
            _trip_if(rec, crec, "setting the inside corners")
            t = step("inside corners", t)
    if fl is not None and WL is not None:
        W, rec["floor_cut"]["after_remesh"] = FC.settle(W, WF, WL, fl)
        target, _r = FC.wall_sizes(W, WF, WL, fl, hmax=hmax_mm, hmin=hmin_mm, thin_floor=thin_floor, budget=budget_n)
    else:
        target, _lim, _r = RM.size_field(W, WF, hmax=hmax_mm, hmin=hmin_mm, thin_floor=thin_floor, budget=budget_n,
                                         edge_scale=edge_scale)
    tol = GATE_TOL_SHARE * float((rrec.get("hausdorff_mm") or [hmax_mm / 20.0])[0])
    # WRAP-5 in external flow: separate parts of the body (loose blades, wheels) may be separate closed skins
    W0, WF0 = W, WF
    # LAD-cfd-tmp14: the cap and its rim stay put through the gate (in the floor, exactly)
    keep = np.unique(WF[WL == FC.CAP]) if fl is not None and WL is not None else None
    W, WF, grec = G.gate(W, WF, tol=tol, target=target, seconds=_gate_s(), several=True, keep=keep)
    if fl is not None and WL is not None:
        # the cap found again: the gate kept its points exactly in the floor, so a face is the cap only when it lies in
        # the floor exactly (a wall face near the floor - a wrap's rounded lower edge - is never read as cap)
        WL = FC.relabel(W0, WF0, WL, W, WF, fl, tol=0.0)
        W, rec["floor_cut"]["after_gate"] = FC.settle(W, WF, WL, fl)
    W = float32_round(W)
    grec["checks"] = G.checks(W, WF, several=True)
    rec["gate"] = grec
    if grec.get("timed_out"):
        # the gate's passes are bounded by counts; its clock fired as the backstop - said, never silent
        rec.setdefault("clock_cuts", []).append("the wall's clean-up")
    t = step("gate", t)
    ck = grec["checks"]
    if not ck["passes"] and (ck.get("nested_pieces") or ck.get("inward_pieces")):
        # WALL-tmp12: pieces inside the body are out of the flow's reach - left out, the outer wall kept, said
        from meshpipeline.cad.alpha_wrap import enclosed as EN
        W2, WF2, kept, erec = EN.drop_enclosed(W, WF)
        if erec["pieces_left_out"]:
            W, WF = W2, WF2
            if WL is not None:
                WL = np.asarray(WL)[kept]
            ck = G.checks(W, WF, several=True)
            grec["checks"] = ck
            erec["words"] = EN.enclosed_words(erec)
            rec["enclosed"] = erec
            t = step("enclosed pieces", t)
    if (not ck["passes"] and int(ck.get("crossing_triangles") or 0) and not ck["open_edges"] and not ck["shared_edges"]
            and not ck.get("inward_pieces") and not ck.get("nested_pieces") and _pass_fits(rec, CLEAN_UP)):
        # WALL-tmp5: the wall crosses itself at a few places - mended there (held on the skin it was remeshed from),
        # the rest untouched, said
        from meshpipeline.cad.alpha_wrap import mend as MD
        keep_now = np.unique(WF[WL == FC.CAP]) if fl is not None and WL is not None else None
        Wm, mrec = MD.hold_crossings(W, WF, Vp, WsF, keep=keep_now, wrap=skin)
        Wm = float32_round(Wm)
        ckm = G.checks(Wm, WF, several=True)
        # (mended only when no crossing is left before the rounding too - a crossing the rounding hides is not mended,
        # b001_021, lab 4 Dec)
        mrec["passes"] = bool(ckm["passes"]) and int(mrec.get("crossing_after") or 0) == 0
        rec["mend"] = mrec
        if mrec["passes"]:
            W, ck = Wm, ckm
            grec["checks"] = ckm
            rec["mend"]["words"] = MD.words(mrec)
        t = step("mend", t)
    if (not ck["passes"] and int(ck.get("crossing_triangles") or 0) and not ck["open_edges"] and not ck["shared_edges"]
            and not ck.get("inward_pieces") and not ck.get("nested_pieces") and _pass_fits(rec, CLEAN_UP)):
        # WALL-tmp16: still crossing - the triangles round each crossing re-made from the plain laid skin, every other
        # triangle held (the traced edges kept everywhere else), said
        from meshpipeline.cad.alpha_wrap import local as LR
        keep_now = np.unique(WF[WL == FC.CAP]) if fl is not None and WL is not None else None
        hz = float((rrec.get("hausdorff_mm") or [hmax_mm / 20.0])[0])
        refs = None if WL is None else np.asarray(WL, np.int64) - int(np.min(WL)) + 1
        W3, WF3, R3, lrec = LR.remake_round_crossings(
            W, WF, plain if plain is not None else (Vp, WsF), workdir / "local", hmin=hmin_mm, hmax=hmax_mm,
            hausd=hz, timeout=_cap(LOCAL_SHARE * float(timeout_s), 10.0), ref=refs, keep=keep_now)
        WL3 = None if WL is None or R3 is None else R3 - 1 + int(np.min(WL))
        if int(lrec.get("crossing_after") or 0) == 0 and lrec.get("rounds"):
            # the re-made triangles through the gate's sliver pass (the re-mesher may leave a sliver where a re-made
            # patch meets the held triangles), the cap kept exactly as the gate keeps it
            keep3 = np.unique(WF3[WL3 == FC.CAP]) if fl is not None and WL3 is not None else None
            Wg, WFg, lg = G.gate(W3, WF3, tol=tol, target=None, seconds=_gate_s(), several=True, keep=keep3)
            _trip_if(rec, lg)
            if fl is not None and WL3 is not None:
                WL3 = FC.relabel(W3, WF3, WL3, Wg, WFg, fl, tol=0.0)
                Wg, _settled = FC.settle(Wg, WFg, WL3, fl)
            W3, WF3 = Wg, WFg
            lrec["slivers"] = {"before": lg["before"]["slivers"], "after": int(lg["checks"].get("slivers") or 0)}
        W3 = float32_round(W3)
        ckl = G.checks(W3, WF3, several=True)
        lrec["passes"] = bool(ckl["passes"]) and int(lrec.get("crossing_after") or 0) == 0
        rec["local"] = lrec
        if any("in its time" in str(r.get("why") or "") for r in lrec.get("rounds") or []):
            rec.setdefault("clock_cuts", []).append("the re-make round the crossings")   # WALL-tmp21: a trip
        if lrec["passes"]:
            W, WF, ck, WL = W3, WF3, ckl, WL3
            grec["checks"] = ckl
            feats = rec.get("features") or {}
            rec["local"]["words"] = LR.words(lrec, edges=bool(int(feats.get("edge_points") or 0))
                                             and "dropped" not in feats)
        t = step("local re-mesh", t)
    if (not ck["passes"] and (not raw or skin is not None) and WL is None and not ck["open_edges"]
            and not ck.get("inward_pieces") and not ck.get("nested_pieces")
            and (int(ck.get("crossing_triangles") or 0) or ck["shared_edges"]) and _pass_fits(rec, CLEAN_UP)):
        # WALL-tmp19: still not clean - a patch round each spot cut out and the skin the wall was made from stitched
        # in there (the laid skin without traced edges, else the wrapped skin, which never crosses itself), the rest of
        # the wall kept as made; never the whole wall for a few spots (the laid skin itself as the wall: the wrapped
        # skin there)
        srcs = [] if raw else [(plain[0], plain[1], "the laid skin without traced edges")] if plain is not None else []
        if not raw:
            srcs.append((Vp, WsF, "the laid skin"))
        if skin is not None:
            srcs.append((skin[0], skin[1], "the wrapped skin"))
        W, WF, ck, t = _graft_local(rec, W, WF, ck, srcs, tol=tol, timeout_s=timeout_s, step=step, t=t)
    if not ck["passes"]:
        feats = rec.get("features") or {}
        if int(ck.get("crossing_triangles") or 0) and int(feats.get("edge_points") or 0) and "dropped" not in feats:
            # where (LAD-cfd-tmp18: the edges are left off there and the wall made again)
            rec["crossed_with_features"] = G.crossing_spots(W, WF)
            if (not last and WL is None and not ck["open_edges"] and not ck["shared_edges"]
                    and not ck.get("inward_pieces") and not ck.get("nested_pieces")):
                # WALL-tmp19: the edged wall kept aside - the plain wall made next takes its place only round the spots
                np.savez(workdir / GRAFT_FILE, W=np.asarray(W, np.float64), F=np.asarray(WF, np.int64))
        fits = raw or _pass_fits(rec)
        if last and not raw and not tight and int(ck.get("crossing_triangles") or 0) and fits:
            # WALL-tmp18: a wall made at the looser panel bound that still crosses itself is made once more at the
            # plain bound (finer panels, as before) before the raw skin (lab 002, 4 Dec: 13 crossing triangles left)
            rec["panel_tight_retry"] = {"rule": RM.RULE_PANEL, "crossing_triangles": int(ck["crossing_triangles"])}
            for k in ("crossed_with_features", "mend", "local"):
                rec.pop(k, None)
            return _clean_wall(rec, workdir, Vp, WsF, lab, Tc, wet, fl=fl, offset=offset, thin_floor=thin_floor,
                               ridge_deg=ridge_deg, step=step, refuse=refuse, t=t, hmax=hmax, hmin=hmin, budget=budget,
                               lift_target=lift_target, early=early, timeout_s=timeout_s, fit=fit, cap=cap, last=True,
                               skin=skin, plain=plain, tight=True, edge_scale=edge_scale)
        if last and not raw and skin is not None and fl is None and not _pass_fits(rec, CLEAN_UP):
            # WALL-tmp21: no time left for the laid skin's own clean-up - the next planned rung at once: the wrapped
            # surface itself (WALL-tmp23; it never crosses itself), said
            rec["wrapped_wall"] = {"rule": WRAPPED_WALL_RULE, "for_time": True, "offset_mm": round(float(offset), 4)}
            for k in ("crossed_with_features", "mend", "local", "graft"):
                rec.pop(k, None)
            return _clean_wall(rec, workdir, skin[0], skin[1], lab, Tc, wet, fl=fl, offset=offset,
                               thin_floor=thin_floor, ridge_deg=ridge_deg, step=step, refuse=refuse, t=t, hmax=hmax,
                               hmin=hmin, budget=budget, lift_target=lift_target, early=early, timeout_s=timeout_s,
                               fit=fit, cap=cap, last=True, raw=True, skin=None, edge_scale=edge_scale)
        if last and not raw:
            # WALL-tmp6: the re-meshed wall cannot be gated clean - the projected skin itself, through the same gate
            rec["raw_after_gate"] = "the re-meshed wall could not be made clean (" + _faults(ck) + ")"
            for k in ("crossed_with_features", "mend", "local"):
                rec.pop(k, None)
            return _clean_wall(rec, workdir, Vp, WsF, lab, Tc, wet, fl=fl, offset=offset, thin_floor=thin_floor,
                               ridge_deg=ridge_deg, step=step, refuse=refuse, t=t, hmax=hmax, hmin=hmin, budget=budget,
                               lift_target=lift_target, early=early, timeout_s=timeout_s, fit=fit, cap=cap, last=True, raw=True,
                               skin=skin, edge_scale=edge_scale)
        if (last and raw and skin is not None and fl is None and not ck["open_edges"]
                and len(skin[1]) == len(WsF) and not np.array_equal(np.asarray(skin[0]), np.asarray(Vp))):
            # WALL-tmp23: the laid skin itself still crosses itself - the wrapped surface before it was laid onto the
            # part is the wall (it never crosses itself: about one offset outside the part everywhere), said; never a
            # stop (lab b001_012, 5 Dec: 1,807 crossing triangles left on the laid skin)
            rec["wrapped_wall"] = {"rule": WRAPPED_WALL_RULE, "laid_skin_crossing": int(ck.get("crossing_triangles") or 0),
                                   "offset_mm": round(float(offset), 4)}
            for k in ("crossed_with_features", "mend", "local", "graft"):
                rec.pop(k, None)
            return _clean_wall(rec, workdir, skin[0], skin[1], lab, Tc, wet, fl=fl, offset=offset,
                               thin_floor=thin_floor, ridge_deg=ridge_deg, step=step, refuse=refuse, t=t, hmax=hmax,
                               hmin=hmin, budget=budget, lift_target=lift_target, early=early, timeout_s=timeout_s,
                               fit=fit, cap=cap, last=True, raw=True, skin=None, edge_scale=edge_scale)
        from meshpipeline.cad.alpha_wrap import reclose as RC
        if (RC.RECLOSE[0] and WL is None and int(ck.get("crossing_triangles") or 0) and not ck["open_edges"]
                and not ck["shared_edges"] and not ck.get("inward_pieces") and not ck.get("nested_pieces")):
            # WALL-join2: still crossing after every rung - cut out round each crossing and closed again there when
            # the crossing is local (reclose.LOCAL_MAX_SHARE / LOCAL_MAX_AREA_SHARE), placed and told
            W2, WF2, rrc, mended = RC.reclose(W, WF)
            rec["reclose"] = {k: v for k, v in rrc.items() if k != "checks"}
            if mended:
                W, WF, ck = W2, WF2, rrc["checks"]
                grec["checks"] = ck
            t = step("closing the wall again round its crossings", t)
        if ck["passes"]:
            pass
        elif not G.handed_on(ck):
            refuse("the wrapped wall could not be made clean (" + _faults(ck) + ")")
        else:
            # WALL-join1: only flat folds or needles are left - the wall is handed on, placed and told; the fill's
            # fold mend (LAD-cfd-tmp76) takes them where they are, never the whole run for a few spots
            rec["folds_handed_on"] = _folds_handed_on(ck)
    edged = workdir / GRAFT_FILE
    if edged.is_file():
        if last and not raw and WL is None and ck["passes"]:
            W, WF, ck, t = _graft(rec, edged, W, WF, ck, tol=tol, timeout_s=timeout_s, step=step, t=t)
        edged.unlink(missing_ok=True)
    rec["wall_pieces"] = int(ck["pieces"])
    if fl is not None and WL is not None:
        # LAD-cfd-tmp14: the cap taken off - the wall goes on open along its contact with the floor
        try:
            W, WF, orec = FC.open_wall(W, WF, WL, fl)
        except FC.FloorCutRefused as exc:
            refuse(exc.words, {"floor_cut": {**rec["floor_cut"], **exc.record}})
        real = FC.Floor(*rec["floor_cut"]["floor"])
        if real != fl:
            # WALL-tmp26: the wall cut over the floor is set down on it
            W = FC.put_down(W, WF, fl, real)
            fl = real
        W = float32_round(W)
        rec["floor_cut"].update(orec, contact=FC.summary(W, WF, fl, hmax=hmax_mm))
        rec["floor_cut"]["words"] = FC.words(rec["floor_cut"])
    write_stl(workdir / WALL_FILE, W, WF)
    rec["distances"] = M.distances(Tc, wet, W, WF, offset=offset)
    rec["wall_triangles"] = int(len(WF))
    return step("measures", t)


__all__ = ["RECORD_FILE", "WALL_FILE", "run_wrap_wall"]
