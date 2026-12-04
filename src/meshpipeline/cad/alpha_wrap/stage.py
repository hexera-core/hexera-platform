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
WALL_FILE = "wall.stl"
RECORD_FILE = "wrap_record.json"


def run_wrap_wall(file_stl_m: Path, workdir: Path, *, hmax_mm: float, hmin_mm: float, timeout_s: float,
                  reason: str = "", budget: int | None = None, lift_target: bool = False, early=None,
                  floor: tuple[int, float, int] | None = None, direct: bool = False, log=print) -> dict:
    """The wall for a file that is not one clean closed solid. Returns the record (also written as wrap_record.json);
    raises WrapRefused (record attached) when no clean wall can be made. `floor` (axis, place mm, +1 when the air is on
    its + side): the body stands on the ground - the wall is cut at the floor and written open along the contact
    (LAD-cfd-tmp14, cad/alpha_wrap/floor_cut). `direct` (a triangle file): when the file is already one clean closed
    surface its own triangles are re-meshed into the wall, with no caps, wrap or projection (LAD-cfd-tmp15,
    cad/alpha_wrap/direct); otherwise, or when that re-mesh cannot finish, it is wrapped - said either way."""
    from meshpipeline.cad.alpha_wrap import caps as C
    from meshpipeline.cad.alpha_wrap import direct as DI
    from meshpipeline.cad.alpha_wrap import measure as M
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.cad.alpha_wrap.mesh_ops import read_stl, weld, write_stl
    from meshpipeline.cad.alpha_wrap.words import refused_words

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    rec: dict = {"reason": reason, "steps_s": {}}

    def step(name: str, since: float) -> float:
        now = time.monotonic()
        rec["steps_s"][name] = round(now - since, 1)
        log(f"[wrap] {name}: {rec['steps_s'][name]} s")
        return now

    def refuse(why: str, extra: dict | None = None, *, by_clock: bool = False):
        rec["refused"] = why
        rec["by_clock"] = bool(by_clock)
        rec["words"] = refused_words(why, by_clock=by_clock)
        if extra:
            rec.update(extra)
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
              "early": early, "timeout_s": timeout_s}
    if direct:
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
                rec["seconds"] = round(time.monotonic() - t0, 1)
                (workdir / RECORD_FILE).write_text(json.dumps(rec, indent=1, default=float))
                return rec
            except WrapRefused as exc:
                # the clean file's own re-mesh could not finish: it is wrapped instead, and said
                for k in ("refused", "by_clock", "words"):
                    rec.pop(k, None)
                drec = rec["direct"]
                drec["fell_back"] = exc.words
                rec = {k: rec[k] for k in ("reason", "steps_s", "file_triangles", "diag_mm", "alpha_mm", "offset_mm")}
                rec["direct"] = drec
        rec["direct"]["words"] = DI.words(rec["direct"])
    cap_mm = CAP_ALPHAS * alpha
    Vc, Fc, caps = C.cap_and_bridge(V, F, cap_mm)
    rec["caps"] = {k: v for k, v in caps.items() if k != "openings"}
    rec["caps"]["openings_top"] = caps["openings"][:6]
    soup = workdir / "soup.stl"
    write_stl(soup, Vc, Fc)
    t = step("caps", t)
    try:
        # LAD-cfd-tmp21: the first wrap at the usual size has a time limit (else made coarser, said)
        wrapped = WR.wrap_outside(soup, workdir, diag, timeout=WRAP_SHARE * float(timeout_s),
                                  first_max_s=WR.WRAP_FIRST_MAX_S)
    except WrapRefused as exc:
        refuse(exc.words, {"wrap": exc.record}, by_clock=bool(exc.record.get("by_clock")))
    t = step("wrap", t)
    # LAD-cfd-tmp16: the smallest gap that still closes the body - features wider than its real leaks are kept; gaps
    # narrower than the smallest wall cell are sealed whatever
    wrapped = WR.smallest_gap(soup, workdir, wrapped, floor_alpha=0.5 * float(hmin_mm),
                              timeout=WRAP_SHARE * float(timeout_s), soup=(Vc, Fc))
    rec["gap"] = wrapped.record.get("gap")
    rec["wrap"] = wrapped.record
    alpha = wrapped.alpha
    rec["alpha_mm"] = alpha
    rec["sealed_gap_mm"] = round(2.0 * alpha, 4)
    t = step("smallest gap", t)
    Tc = Vc[Fc]
    wet, wrec = M.wetted_faces(Tc, alpha)
    # ...and of those, the ones the wrap's air reaches (not behind an opening it sealed)
    wet, srec = M.behind_sealed(Tc, wet, wrapped.V, wrapped.F, alpha)
    rec["wetted"] = {**wrec, **srec}
    _wall(rec, workdir, wrapped.V, wrapped.F, Vc, Fc, wet, floor=floor, diag=diag,
          thin_floor=THIN_FLOOR_OFFSETS * offset, offset=offset, project=True, ridge_deg=None, step=step,
          refuse=refuse, t=t, **sizes_)
    rec["seconds"] = round(time.monotonic() - t0, 1)
    (workdir / RECORD_FILE).write_text(json.dumps(rec, indent=1, default=float))
    return rec


def _wall(rec: dict, workdir: Path, Ws: np.ndarray, WsF: np.ndarray, Vc: np.ndarray, Fc: np.ndarray, wet: np.ndarray, *,
          floor, diag: float, thin_floor: float, offset: float, project: bool, ridge_deg: float | None, step, refuse,
          t: float, hmax: float, hmin: float, budget: int | None, lift_target: bool, early, timeout_s: float) -> None:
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
        Vs, Fs, par = FC.cut(Vc, Fc, fl, tol=cut_tol)
        Tc, wet = Vs[Fs], wet[par]
        Vk, Fk, _par = FC.cut(Ws, WsF, fl, tol=cut_tol)
        Vk, Fk, pockets = FC.drop_pockets(Vk, Fk, fl)
        try:
            Ws, WsF, lab, crec = FC.cap(Vk, Fk, fl, h=hmax_mm)
        except FC.FloorCutRefused as exc:
            refuse(exc.words, {"floor_cut": exc.record})
        rec["floor_cut"] = {"rule": FC.RULE, "floor": [fl.axis, fl.at, fl.up], "pockets": pockets, **crec}
        t = step("floor cut", t)
    Vp = np.asarray(Ws, float)
    if project:
        from meshpipeline.cad.alpha_wrap import features as FE
        Vp, prec = PJ.project_back(Ws, WsF, Tc, wet, offset)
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
        Vp, WsF, parent, rec["features"] = FE.recover(Vp, WsF, Tc, wet, reach=FE.REACH_ALPHAS * alpha, pinned=pin)
        if lab is not None:
            lab = lab[parent]
        t = step("sharp edges", t)
        if int(rec["features"].get("edge_points") or 0) > 0:
            try:
                _clean_wall(rec, workdir, Vp, WsF, lab, Tc, wet, fl=fl, offset=offset, thin_floor=thin_floor,
                            ridge_deg=ridge_deg, step=step, refuse=refuse, t=t, hmax=hmax, hmin=hmin, budget=budget,
                            lift_target=lift_target, early=early, timeout_s=timeout_s)
                return
            except WrapRefused as exc:
                if not rec.get("crossed_with_features"):
                    raise
                # ...a wall that crossed itself with them is made again without them, and said
                rec["features"]["dropped"] = exc.words
                for k in ("refused", "by_clock", "words", "crossed_with_features"):
                    rec.pop(k, None)
                Vp, WsF, lab = plain
                t = step("sharp edges dropped", t)
    _clean_wall(rec, workdir, Vp, WsF, lab, Tc, wet, fl=fl, offset=offset, thin_floor=thin_floor, ridge_deg=ridge_deg,
                step=step, refuse=refuse, t=t, hmax=hmax, hmin=hmin, budget=budget, lift_target=lift_target, early=early,
                timeout_s=timeout_s)


def _clean_wall(rec: dict, workdir: Path, Vp, WsF, lab, Tc, wet, *, fl, offset: float, thin_floor: float, ridge_deg,
                step, refuse, t: float, hmax: float, hmin: float, budget, lift_target: bool, early,
                timeout_s: float) -> None:
    """The projected skin re-meshed (WRAP-4), gated clean (WRAP-5), written and measured."""
    from meshpipeline.cad.alpha_wrap import floor_cut as FC
    from meshpipeline.cad.alpha_wrap import gate as G
    from meshpipeline.cad.alpha_wrap import measure as M
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap.mesh_ops import float32_round, write_stl
    hmax_mm, hmin_mm = float(hmax), float(hmin)
    budget_n = int(budget) if budget else RM.TRI_BUDGET
    sizes = None
    if lab is not None and fl is not None:
        sizes, rec["floor_cut"]["sizes"] = FC.wall_sizes(Vp, WsF, lab, fl, hmax=hmax_mm, hmin=hmin_mm,
                                                         thin_floor=thin_floor, budget=budget_n)
    try:
        W, WF, rrec = RM.remesh(Vp, WsF, workdir / "remesh", hmax=hmax_mm, hmin=hmin_mm, thin_floor=thin_floor,
                                timeout=REMESH_SHARE * float(timeout_s), budget=budget_n,
                                target=None if lift_target else RM.WALL_TARGET, early=early, patch=lab, sizes=sizes,
                                ridge_deg=ridge_deg)
    except RM.WallTooBig as exc:
        refuse(exc.words, {"remesh": exc.record})
    except RM.StepAside as exc:
        refuse(exc.words, {"remesh": exc.record, "stepped_aside_after_first_pass": True})
    except RM.ClockStop as exc:
        refuse(str(exc), by_clock=True)
    except RuntimeError as exc:
        refuse(str(exc))
    WL = rrec.pop("patch_labels", None)
    rec["remesh"] = rrec
    t = step("remesh", t)
    if fl is not None and WL is not None:
        W, rec["floor_cut"]["after_remesh"] = FC.settle(W, WF, WL, fl)
        target, _r = FC.wall_sizes(W, WF, WL, fl, hmax=hmax_mm, hmin=hmin_mm, thin_floor=thin_floor, budget=budget_n)
    else:
        target, _lim, _r = RM.size_field(W, WF, hmax=hmax_mm, hmin=hmin_mm, thin_floor=thin_floor, budget=budget_n)
    tol = GATE_TOL_SHARE * float((rrec.get("hausdorff_mm") or [hmax_mm / 20.0])[0])
    # WRAP-5 in external flow: separate parts of the body (loose blades, wheels) may be separate closed skins
    W0, WF0 = W, WF
    # LAD-cfd-tmp14: the cap and its rim stay put through the gate (in the floor, exactly)
    keep = np.unique(WF[WL == FC.CAP]) if fl is not None and WL is not None else None
    W, WF, grec = G.gate(W, WF, tol=tol, target=target, seconds=G.GATE_SECONDS, several=True, keep=keep)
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
    if not ck["passes"]:
        if int(ck.get("crossing_triangles") or 0) and int((rec.get("features") or {}).get("edge_points") or 0)                 and "dropped" not in (rec.get("features") or {}):
            rec["crossed_with_features"] = True
        refuse("the wrapped wall could not be made clean (" + ", ".join(
            s for s in (f"{ck['open_edges']} open edges" if ck["open_edges"] else "",
                        f"{ck['crossing_triangles']} crossing triangles" if ck["crossing_triangles"] else "",
                        f"{ck['nested_pieces']} pieces inside another" if ck.get("nested_pieces") else "",
                        f"{ck['inward_pieces']} pieces facing inward" if ck.get("inward_pieces") else "") if s) + ")")
    rec["wall_pieces"] = int(ck["pieces"])
    if fl is not None and WL is not None:
        # LAD-cfd-tmp14: the cap taken off - the wall goes on open along its contact with the floor
        try:
            W, WF, orec = FC.open_wall(W, WF, WL, fl)
        except FC.FloorCutRefused as exc:
            refuse(exc.words, {"floor_cut": {**rec["floor_cut"], **exc.record}})
        W = float32_round(W)
        rec["floor_cut"].update(orec, contact=FC.summary(W, WF, fl, hmax=hmax_mm))
        rec["floor_cut"]["words"] = FC.words(rec["floor_cut"])
    write_stl(workdir / WALL_FILE, W, WF)
    rec["distances"] = M.distances(Tc, wet, W, WF, offset=offset)
    step("measures", t)
    rec["wall_triangles"] = int(len(WF))


__all__ = ["RECORD_FILE", "WALL_FILE", "run_wrap_wall"]
