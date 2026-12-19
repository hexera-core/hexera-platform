# Responsibility: What a look at a built mesh can show and the drawing of it: the bad spots the measured facts point at (worst shapes, inverted elements, growth jumps, layer gaps, thin walls short of elements, places where the size missed the ask), listed as numbered candidates; and the views a model asks for - candidate spots, places on the part, points, whole views - drawn as one numbered sheet with a caption per view.
# Boundaries: code measures and draws; which views to look at is the model's choice (the engineer's look_views, the checker's own look), never a fixed shot list here (Areen, 16 Dec). Whole views of a real mesh are mostly colour; close-ups are what count.
# Collaborates with: engineer/pictures.py, engineer/session.py (look_views, the build's candidate spots), engineer/checker.py, engineer/acceptance.py.
from __future__ import annotations

from typing import Any

import numpy as np

from meshpipeline.engineer import acceptance as ACC
from meshpipeline.engineer import pictures as PIC
from meshpipeline.engineer.scene import NAMED_VIEWS, named_camera, view_basis

#: candidates listed per kind (worst first)
PER_KIND = 3
#: a growth jump listed when no growth line sets the bar: one element this many times its neighbour's size
JUMP = 2.0
#: elements across a thin wall below which the wall is short of elements (FEA)
ACROSS = 2.0
#: a face whose layer cover (any layer) is under this share is listed (CFD)
LAYER_COVER_PCT = 90.0
#: the most views drawn in one look
MAX_VIEWS = 12
#: the bad-spot kind of a boundary past its gap bar (engineer/cad_gap)
GAP_KIND = "gap to CAD"
#: the sheet: tiles of TILE_W x TILE_H, COLUMNS across
TILE_W, TILE_H, COLUMNS = 480, 360, 3
#: a close-up given no radius is drawn no wider than this many element sizes round its centre, so its elements
#: are about TILE_W / (2 * 12) = 20 px wide on the sheet - a whole fine face at sheet size is only colour
ELEMENTS_ACROSS_HALF = 12.0


def cluster(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bad elements in clusters (within about three of their sizes of each other), worst first."""
    spots: list[dict[str, Any]] = []
    for r in rows:
        at = r.get("at_mm") or [0, 0, 0]
        size = float(r.get("size_mm") or 0) or 1.0
        home = next((s for s in spots if sum((x - y) ** 2 for x, y in zip(s["at_mm"], at, strict=True)) ** 0.5
                     <= 3.0 * max(size, s["size_mm"])), None)
        if home is None:
            spots.append({"spot": len(spots) + 1, "at_mm": list(at), "size_mm": size, "count": 1,
                          "worst_shape": r.get("shape"), "touches": list(r.get("touches") or []),
                          "radius_mm": round(max(4.0 * size, 1e-3), 4),
                          "elements": [{"at_mm": list(at), "size_mm": size,
                                        **({"corners_mm": r["corners_mm"]} if r.get("corners_mm") else {})}],
                          **({"inside": r["inside"]} if r.get("inside") else {})})
        else:
            home["count"] += 1
            home["touches"] = sorted(set(home["touches"]) | set(r.get("touches") or []))
            if len(home["elements"]) < 4:
                home["elements"].append({"at_mm": list(at), "size_mm": size,
                                         **({"corners_mm": r["corners_mm"]} if r.get("corners_mm") else {})})
    return spots


def _g(v: Any) -> str:
    return f"{float(v):.3g}"


def place(scene, mesh, ref: str) -> dict[str, Any] | None:
    """Where a face / edge sits and how big a close-up shows it: {at_mm, radius_mm}."""
    row = scene.by_id.get(ref)
    if row is None or ref[:1] not in ("F", "E"):
        return None
    size = float(((mesh.facts.get("faces" if ref[0] == "F" else "edges") or {}).get(ref) or {}).get("median")
                 or 0.0) if mesh is not None else 0.0
    if ref[0] == "E":
        at, span = row.get("middle_mm"), float(row.get("length_mm") or 0.0) / 2
    else:
        b = row.get("box_mm") or [0] * 6
        at, span = row.get("centre_mm"), float(np.linalg.norm(np.subtract(b[3:], b[:3]))) / 2
    if at is None:
        return None
    r = min(max(span, 6.0 * size, 1e-3), float(scene.diag) / 3)
    near = _near_size(mesh, at, r)
    size = near or size
    if size > 0:
        r = min(r, ELEMENTS_ACROSS_HALF * size)
    return {"at_mm": list(at), "radius_mm": round(r, 4), "size_mm": size}


def _near_size(mesh, at, r: float) -> float:
    """The median surface element size within r of a point (the typical one: half the view
    is finer, half coarser); 0 when there is no surface mesh there."""
    X, T = getattr(mesh, "MX", None), getattr(mesh, "MT", None)
    if X is None or T is None or not len(T):
        return 0.0
    try:
        c = X[T].mean(axis=1)
        sel = np.linalg.norm(c - np.asarray(at, float), axis=1) <= r
        if sel.sum() < 3:
            return 0.0
        Ts = T[sel]
        e = (np.linalg.norm(X[Ts[:, 0]] - X[Ts[:, 1]], axis=1) + np.linalg.norm(X[Ts[:, 1]] - X[Ts[:, 2]], axis=1)
             + np.linalg.norm(X[Ts[:, 2]] - X[Ts[:, 0]], axis=1)) / 3
        return float(np.median(e))
    except Exception:      # noqa: BLE001 - a size less; the face's measured size stands
        return 0.0


def _face_view(scene, mesh, kind: str, ref: str, why: str) -> dict[str, Any] | None:
    got = place(scene, mesh, ref)
    if got is None:
        return None
    return {"kind": kind, "why": why, "at_mm": got["at_mm"], "radius_mm": got["radius_mm"],
            "highlight": [ref] if ref[0] == "F" else [], "label": [ref], "mark": False}


def spots(scene, mesh, lines: list[dict[str, Any]], measured: dict[str, Any], *, fea: bool) -> list[dict[str, Any]]:
    """Every bad spot the measured facts point at, as numbered candidates S1, S2 ... (by kind, worst first)."""
    f = mesh.facts
    out: list[dict[str, Any]] = []

    def add(row: dict[str, Any] | None) -> None:
        if row is not None:
            out.append({"id": f"S{len(out) + 1}", **row})
    for v in f.get("reworked_areas") or []:
        # A REDONE AREA (LAD-cfd-tmp96): the whole area and its edge, where the new cells meet the kept ones - drawn
        # as a cut through the flow mesh, so the layers and the cells running on across it show
        add({"kind": "reworked area", "why": f"{v.get('what')} ({v.get('tool')}, rework {v.get('rework')})",
             "at_mm": v["at_mm"], "radius_mm": v["radius_mm"], "label": [], "mark": False,
             "cut": {**_cut_through(scene, v["at_mm"], float(v["radius_mm"])),
                     **({"rework_index": int(v["rework_index"])} if v.get("rework_index") else {})}})
    worst = list((f.get("bad_elements") or {}).get("worst") or [])
    if (f.get("bad_elements") or {}).get("cfd"):
        # A HEX CORE MESH: its worst cells by checkMesh's measures (no element shape figure there)
        bad = f["bad_elements"]
        for key, name, rows in (("non_ortho_deg", "worst non-orthogonality", worst),
                                ("skewness", "worst skewness", list(bad.get("worst_skewness") or []))):
            spots_ = cluster([{**r, "shape": r.get(key)} for r in rows])
            for s in spots_[:PER_KIND]:
                first = next((r for r in rows if r.get("at_mm") == s["at_mm"]), {})
                add({"kind": name, "why": f"{s['count']} cell(s) at {name.split(' ', 1)[1]} {_g(s['worst_shape'])}"
                     + (" degrees" if key == "non_ortho_deg" else "") + f", a {first.get('kind', 'cell')}",
                     "at_mm": s["at_mm"], "radius_mm": s["radius_mm"], "label": [], "mark": True,
                     "elements": s["elements"]})
        worst = []
    inverted = [r for r in worst if float(r.get("shape") if r.get("shape") is not None else 1.0) <= 0.0]
    for s in cluster(inverted)[:PER_KIND]:
        add({"kind": "inverted", "why": f"{s['count']} inverted element(s), shape {_g(s['worst_shape'])}",
             "at_mm": s["at_mm"], "radius_mm": s["radius_mm"], "label": [t for t in s["touches"] if t[:1] in "FE"],
             "mark": True, "elements": s["elements"]})
    for g in ((f.get("gap_to_cad") or {}).get("spots") or [])[:PER_KIND]:
        # THE BOUNDARY OFF THE CAD past its bar (a share of the element there): a close-up on a solid mesh, a cut
        # with the CAD's line on a flow mesh
        face = [g["face"]] if str(g.get("face") or "")[:1] == "F" else []
        add({"kind": GAP_KIND, "why": f"the mesh's boundary is {_g(g['gap_mm'])} mm off the CAD surface"
             + (f" at {face[0]}" if face else "") + f" ({_g(g['element_mm'])} mm elements there; the bar is "
             f"{_g(g['bar_mm'])} mm)", "at_mm": g["at_mm"], "radius_mm": g["radius_mm"], "label": face,
             "highlight": face, "mark": False,
             **({} if fea else {"cut": _cut_through(scene, g["at_mm"], float(g["radius_mm"]))})})
    floor = (f.get("bad_elements") or {}).get("floor")
    for s in cluster([r for r in worst if r not in inverted])[:PER_KIND]:
        under = floor is not None and s["worst_shape"] is not None and float(s["worst_shape"]) < float(floor)
        add({"kind": "worst shape", "why": f"worst-shaped element(s): shape {_g(s['worst_shape'])}"
             + (f", under the {floor:g} floor" if under else ""), "at_mm": s["at_mm"], "radius_mm": s["radius_mm"],
             "label": [t for t in s["touches"] if t[:1] in "FE"], "mark": True, "elements": s["elements"]})
    for ln in lines:
        m = ln.get("measure") or {}
        if m.get("what") != "element_size" or ACC.within(ln, measured.get(ln.get("id"))) is not False:
            continue
        for ref in [r for r in m.get("where") or [] if isinstance(r, str) and r[:1] in "FE"][:PER_KIND]:
            add(_face_view(scene, mesh, "size missed the ask", ref,
                           f"{ref} of {ln.get('id')} \"{ln.get('says')}\": measured {_g(measured.get(ln['id']))} mm"))
    gaps = []
    for g in f.get("layer_groups") or []:
        pct = g.get("any_pct")
        if pct is not None and float(pct) < LAYER_COVER_PCT:
            gaps += [(float(pct), str(face), f"layer group {g.get('id')}: {_g(pct)}% of it has a layer")
                     for face in (g.get("faces") or [])[:1] if str(face).startswith("F")]
    for face, pct in (f.get("layer_cover") or {}).items():
        if pct is not None and float(pct) < LAYER_COVER_PCT and str(face).startswith("F"):
            gaps.append((float(pct), str(face), f"{face}: {_g(pct)}% of it has a layer"))
    for _pct, face, why in sorted(gaps)[:PER_KIND]:
        add(_face_view(scene, mesh, "layer gap", face, why))
    add(_layer_top_spot(scene, f))
    if fea:
        thin = []
        for row in scene.facts.get("faces") or []:
            wall = row.get("thinnest_mm") or row.get("thickness_mm")
            size = ((f.get("faces") or {}).get(row["id"]) or {}).get("median")
            if wall and size and float(wall) / float(size) < ACROSS:
                thin.append((float(wall) / float(size), row["id"], float(wall), float(size)))
        for across, face, wall, size in sorted(thin)[:PER_KIND]:
            add(_face_view(scene, mesh, "thin wall", face,
                           f"{face}: a {_g(wall)} mm wall with {_g(size)} mm elements, about {across:.1f} across"))
    bar = next((float(ln["at_most"]) for ln in lines if (ln.get("measure") or {}).get("what") == "growth"
                and ln.get("at_most") is not None), JUMP)
    for j in [j for j in (f.get("growth") or {}).get("worst_at") or [] if float(j.get("ratio") or 0) >= bar][:PER_KIND]:
        small, big = (list(j.get("sizes_mm") or [0, 0]) + [0, 0])[:2]
        add({"kind": "growth jump", "why": f"one element {_g(j['ratio'])} times its neighbour's size "
             f"({_g(small)} mm beside {_g(big)} mm)", "at_mm": j["at_mm"],
             "radius_mm": round(max(8.0 * float(small or 0), 1e-3), 4), "label": [], "mark": True,
             "elements": [{"at_mm": p, "size_mm": s, **({"corners_mm": c} if c else {})}
                          for p, s, c in zip(j.get("pair_mm") or [], (small, big),
                                             j.get("pair_corners_mm") or [None, None], strict=False)]})
    return out


def _cut_through(scene, at: list[float], r: float) -> dict[str, Any]:
    """A cut through a point, its plane across the axis the nearest wall faces least, so the wall's normal lies in it
    and the layers show in profile (z when the part is far)."""
    k = 2
    T = np.asarray(getattr(scene, "T", []) if scene is not None else [])
    if len(T):
        X = np.asarray(scene.X, float)
        cen = X[T].mean(axis=1)
        i = int(np.argmin(np.linalg.norm(cen - np.asarray(at, float), axis=1)))
        if float(np.linalg.norm(cen[i] - np.asarray(at, float))) <= 2.0 * r:
            n = np.cross(X[T[i, 1]] - X[T[i, 0]], X[T[i, 2]] - X[T[i, 0]])
            k = int(np.argmin(np.abs(n)))
    return {"axis": "xyz"[k], "at_mm": round(float(at[k]), 4), "centre_mm": [round(float(v), 4) for v in at],
            "radius_mm": round(float(r), 4)}


def _layer_top_spot(scene, f: dict[str, Any]) -> dict[str, Any] | None:
    """A flow build whose air cells over the layers jump past the product's warning (facts cfd.layer_top_jump): a spot
    drawn as a cut through the largest wall face, a few wall cells across, so the layers and the air over them show."""
    cfd = f.get("cfd") or {}
    jump = cfd.get("layer_top_jump") or {}
    med, warn = jump.get("median"), jump.get("warn_above")
    if med is None or warn is None or float(med) <= float(warn):
        return None
    faces = [r for r in scene.facts.get("faces") or [] if r.get("area_mm2")]
    if not faces or not len(getattr(scene, "T", [])):
        return None
    big = max(faces, key=lambda r: float(r["area_mm2"]))
    tag = int(str(big["id"])[1:])
    tris = np.flatnonzero(np.asarray(scene.F) == tag)
    if not len(tris):
        return None
    cen = np.asarray(scene.X)[np.asarray(scene.T)[tris]].mean(axis=1)
    at = cen[int(np.argmin(np.linalg.norm(cen - np.asarray(big.get("centre_mm") or cen.mean(axis=0)), axis=1)))]
    k = int(np.argmin(np.abs(np.asarray(big.get("outward_normal") or [0.0, 0.0, 1.0], float))))
    r = max(4.0 * float(cfd.get("wall_cell_mm") or 0.0), scene.diag / 200.0)
    return {"kind": "layer top jump",
            "why": f"the air cells just over the layers are about {_g(med)} times the last layer's height (middle "
                   f"value), past the {_g(warn)} the product warns at",
            "at_mm": [round(float(v), 4) for v in at], "radius_mm": round(r, 4), "label": [big["id"]], "mark": False,
            "cut": {"axis": "xyz"[k], "at_mm": round(float(at[k]), 4), "centre_mm": [round(float(v), 4) for v in at],
                    "radius_mm": round(r, 4)}}


def brief(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The candidates as the model reads them."""
    return [{k: r[k] for k in ("id", "kind", "why", "at_mm", "label") if r.get(k)} for r in rows]


def whole(scene, name: str, camera: dict[str, Any] | None) -> dict[str, Any]:
    """A whole view: 'user' (the user's camera), a named side (front ... iso_back), or 'opposite' (the side facing
    away from the user's camera, else the back left)."""
    if name == "user" or (name == "overall" and camera):
        basis = view_basis(camera, scene.box)
    elif name == "opposite":
        first = view_basis(camera, scene.box)
        eye = np.asarray(first["eye"], float) - np.asarray(first["target"], float)
        basis = view_basis({"eye": list(np.asarray(first["target"], float) - eye), "target": list(first["target"]),
                            "up": list(first["up"])}, scene.box)
        basis["source"] = "the whole mesh from the opposite side"
    else:
        basis = view_basis(named_camera(name if name in NAMED_VIEWS else "iso", scene.box), scene.box)
        basis["source"] = f"the whole mesh from the {name if name in NAMED_VIEWS else 'iso'} view"
    return {"kind": "whole", "why": basis["source"], "basis": basis}


def opening_view(mesh, name: str) -> dict[str, Any] | None:
    """A flow mesh's opening by its patch name ('inlet', 'outlet_x'): a close-up at its measured centre, framed by its
    size; None when the mesh has no opening of that name with a centre. (A run's reviewer asked to see the openings by
    name, was told 'not_found', and failed a line the measured openings met.)"""
    cfd = (getattr(mesh, "facts", None) or {}).get("cfd") or {}
    for row in [*((cfd.get("fluid") or {}).get("openings") or []), *(cfd.get("openings") or [])]:
        if not isinstance(row, dict) or str(row.get("name") or "") != name or row.get("centre_mm") is None:
            continue
        d = float(row.get("hydraulic_diameter_mm") or 0.0) or 2.0 * float(np.sqrt(float(row.get("area_mm2") or 0.0)
                                                                                     / np.pi))
        return {"kind": "chosen", "why": f"the opening {name}", "at_mm": [float(x) for x in row["centre_mm"]],
                "radius_mm": round(max(d, 1e-6), 4), "highlight": [], "label": [], "mark": False}
    return None


def resolve(scene, mesh, show: list[Any], candidates: list[dict[str, Any]],
            camera: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[str]]:
    """The views asked for, in order: a candidate id ('S3'), a face or edge ('F12'), a whole view ('user', 'opposite',
    'front' ... 'iso_back'), a flow mesh's opening by name ('inlet'), or {why, where: [faces / edges] or at_mm,
    radius_mm}. (views, what could not be shown)."""
    by_id = {c["id"]: c for c in candidates}
    items: list[dict[str, Any]] = []
    unknown: list[str] = []
    for s in show[:MAX_VIEWS]:
        if isinstance(s, str):
            if s in by_id and isinstance(by_id[s].get("cut"), dict):
                # a spot seen through the flow mesh (the layer top): drawn as its cut
                items.append({"kind": "cut", "why": f"{s}: {by_id[s]['why']}", "cut": dict(by_id[s]["cut"])})
            elif s in by_id:
                items.append(dict(by_id[s]))
            elif s in NAMED_VIEWS or s in ("user", "opposite", "overall"):
                items.append(whole(scene, s, camera))
            elif opening_view(mesh, s) is not None:
                items.append(opening_view(mesh, s))
            else:
                got = _face_view(scene, mesh, "place", s, s)
                (items.append(got) if got else unknown.append(s))
            continue
        if not isinstance(s, dict):
            continue
        why = str(s.get("why") or "a chosen view")
        if isinstance(s.get("cut"), dict):
            # a cut through a flow mesh (cfd_cut): a plane across x, y or z through at_mm or a point, framed by radius_mm
            items.append({"kind": "cut", "why": why, "cut": dict(s["cut"])})
            continue
        where = [r for r in s.get("where") or [] if isinstance(r, str) and r[:1] in "FE"]
        if s.get("at_mm") is not None:
            items.append({"kind": "chosen", "why": why, "at_mm": list(s["at_mm"]),
                          "radius_mm": float(s.get("radius_mm") or scene.diag / 10),
                          "highlight": [x for x in where if x[0] == "F"], "label": where, "mark": False})
            continue
        places = [(ref, p) for ref, p in ((ref, place(scene, mesh, ref)) for ref in where) if p]
        if not places:
            unknown.append(why)
            continue
        at = np.mean([p["at_mm"] for _r, p in places], axis=0)
        spread = max(float(np.linalg.norm(np.subtract(p["at_mm"], at))) for _r, p in places)
        r = float(s.get("radius_mm") or max(max(p["radius_mm"] for _r, p in places), spread))
        sizes = [p["size_mm"] for _r, p in places if p["size_mm"] > 0]
        if not s.get("radius_mm") and sizes and r > ELEMENTS_ACROSS_HALF * min(sizes) and len(places) > 1:
            # places too far apart for one close-up with visible elements: one close-up each
            for ref, p in places:
                items.append({"kind": "chosen", "why": f"{why} ({ref})", "at_mm": list(p["at_mm"]),
                              "radius_mm": p["radius_mm"], "highlight": [ref] if ref[0] == "F" else [],
                              "label": [ref], "mark": False})
            continue
        items.append({"kind": "chosen", "why": why, "at_mm": [float(x) for x in at],
                      "radius_mm": round(min(r, float(scene.diag) / 2), 4),
                      "highlight": [x for x in where if x[0] == "F"], "label": where, "mark": False})
    return items, unknown


def _half(img: np.ndarray) -> np.ndarray:
    """An image at half size, each pixel the mean of four: a 1 px element edge stays a line (taking every other pixel
    broke it into dashes that read as needle elements)."""
    h, w = img.shape[0] // 2 * 2, img.shape[1] // 2 * 2
    a = img[:h, :w].astype(np.uint16)
    return ((a[0::2, 0::2] + a[1::2, 0::2] + a[0::2, 1::2] + a[1::2, 1::2] + 2) // 4).astype(np.uint8)


def draw(scene, mesh, items: list[dict[str, Any]], cut=None) -> tuple[bytes, list[dict[str, Any]], list[bytes]]:
    """The views as one numbered sheet (COLUMNS across), their captions, and each view on its own at full size. `cut`
    draws a cut view (cfd_cut.Cutter of a flow mesh); without one a cut is said not drawn, with the way to ask."""
    tiles: list[np.ndarray] = []
    captions: list[dict[str, Any]] = []
    singles: list[bytes] = []
    for it in items:
        if it["kind"] == "cut" and cut is None:
            captions.append({"kind": "cut", "why": it["why"], "not_drawn": "a cut is drawn through a flow mesh; on an "
                             "FEA mesh ask look_picture with a section"})
            continue
        try:
            if it["kind"] == "cut":
                img, info = cut(it["cut"], width=TILE_W * 2, height=TILE_H * 2)
            elif it["kind"] == "whole":
                img, info = PIC.render_image(scene, it["basis"], mesh=mesh, label="parts",
                                             width=TILE_W * 2, height=TILE_H * 2)
            else:
                img, info = PIC.closeup_image(scene, mesh, it["at_mm"], radius_mm=it["radius_mm"],
                                              label=it.get("label"), highlight=it.get("highlight"),
                                              mark=bool(it.get("mark")), width=TILE_W * 2, height=TILE_H * 2,
                                              elements=it.get("elements"))
        except Exception as exc:      # noqa: BLE001 - a view less, never a look less
            captions.append({"kind": it["kind"], "why": it["why"], "not_drawn": type(exc).__name__})
            continue
        singles.append(PIC.png(img))
        tiles.append(_half(img))
        cap: dict[str, Any] = {"view": len(tiles), "kind": it["kind"], "why": it["why"]}
        if it.get("id"):
            cap["spot"] = it["id"]
        if it.get("at_mm") is not None:
            cap["at_mm"] = [round(float(v), 3) for v in it["at_mm"]]
            cap["radius_mm"] = round(float(it["radius_mm"]), 4)
        for key in ("colour_scale", "labels_shown", "highlights_hidden", "edges", "outlined", "cut", "cells_cut",
                    "layer_cells_cut", "redone_cells_cut", "area_edge_faces_cut", "past_limit", "how", "cad_line",
                    "note"):
            if info.get(key):
                cap[key] = info[key]
        captions.append(cap)
    if not tiles:
        return PIC.png(np.tile(PIC.BG, (TILE_H, TILE_W, 1))), captions, singles
    rows = (len(tiles) + COLUMNS - 1) // COLUMNS
    sheet = np.tile(np.array([40, 40, 40], np.uint8), (rows * (TILE_H + 4) + 4, COLUMNS * (TILE_W + 4) + 4, 1))
    for j, t in enumerate(tiles):
        y0, x0 = 4 + (j // COLUMNS) * (TILE_H + 4), 4 + (j % COLUMNS) * (TILE_W + 4)
        sheet[y0:y0 + t.shape[0], x0:x0 + t.shape[1]] = t[:TILE_H, :TILE_W]
        PIC._text(sheet, str(j + 1), x0 + 18, y0 + 16, colour=(255, 255, 255), box=(20, 20, 20), scale=3)
    return PIC.png(sheet), captions, singles
