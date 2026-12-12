# Responsibility: VER-mark21 - every "what changed" number a change on a delivered mesh reports is measured: on the mesh this run delivered, against the mesh the change was asked on.
# Boundaries: reads two gmsh meshes (this run's mesh.msh, and the previous job's delivered mesh.msh from the object store at its own key) and says what the numbers show; it plans and meshes nothing.
# Collaborates with: engines/fea_driver.built_remark (restates the change lines and the marks' rows after meshing), engines/mesh_requirements.mark_rows (the rows it measures), artifact_keys.mesh_artifact_key (where the previous mesh is), contracts/object_storage.
"""A CHANGE IS SAID ONLY AS MEASURED (docs/RULES.md VER-mark21).

A person marks a spot (or picks a face) on a delivered mesh and asks for it finer or coarser. The plan aims at a size
there; the mesher may or may not build it (a neighbouring face's wall size can hold a face asked coarser where it
was). Before, the result said the PLAN's numbers ("the last mesh had about 18 mm there; this one has about 37 mm")
while the face measured 10.5 mm before and after (dev, 10 Dec, c3). Now:

- "before" is measured on the previous job's delivered mesh, "after" on this run's, on the same faces (inside the
  marked spot's ball for a spot), as the mean edge of the surface triangles there;
- the change counts only when the size moved by at least CHANGED_SHARE in the direction asked; otherwise the line
  says the size did not change there, with both numbers and the reason when one is known;
- when either mesh cannot be measured there, no number is said as a change: the line says what was built and that
  the change could not be confirmed.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

RULE = "VER-mark21"
#: the share a measured size must move by, in the direction asked, before a line may call it changed: under it the
#: mesh there is "not changed" (a size step the console can see is a half or a double; 15 % is well inside either and
#: well above the scatter of one mesher run against the next - the same plan, rebuilt, moved Face 2 by 0 %, c3)
CHANGED_SHARE = 0.15
#: where the previous job's delivered mesh is kept in the workspace while the run measures it
PREV_DIR = "previous_mesh"
MESH = "mesh.msh"


def previous_mesh(ws: Path, job_id: str) -> Path | None:
    """The directory holding the delivered mesh of the job the change was asked on (`job_id`), fetched once from the
    object store at the product's own key; None when it cannot be had (never raises)."""
    if not job_id:
        return None
    d = Path(ws) / PREV_DIR / str(job_id)[:64]
    if (d / MESH).exists() and (d / MESH).stat().st_size > 0:
        return d
    try:
        from meshpipeline.artifact_keys import mesh_artifact_key
        from meshpipeline.contracts.object_storage import get_object_store

        d.mkdir(parents=True, exist_ok=True)
        get_object_store().download_file(object_key=mesh_artifact_key(str(job_id)), destination=d / MESH)
        return d if (d / MESH).stat().st_size > 0 else None
    except Exception as exc:  # noqa: BLE001 - no previous mesh: nothing is said as changed
        logger.info("mark measure: the previous mesh of %s was not fetched (%s)", job_id, type(exc).__name__)
        return None


#: the previous job's plan, read from its delivered case bundle (engines/gmsh/spec: gmsh_case.tar.gz)
PLAN = "fea_plan.json"
BUNDLE = "gmsh_case.tar.gz"
#: the most of a bundle read to find the plan in it (compressed bytes; a bundle streamed in recipe order has the decks
#: first) and the largest bundle downloaded whole when it cannot be streamed
PLAN_READ_MAX = 768 * 1024 * 1024
PLAN_FILE_MAX = 32 * 1024 * 1024


def _plan_from_tar(fileobj) -> dict | None:
    import json
    import tarfile

    with tarfile.open(fileobj=fileobj, mode="r|gz") as tar:
        for m in tar:
            if m.isfile() and m.name.rsplit("/", 1)[-1] == PLAN and m.size <= PLAN_FILE_MAX:
                f = tar.extractfile(m)
                got = json.loads(f.read().decode("utf-8")) if f is not None else None
                return got if isinstance(got, dict) else None
    return None


class _Capped:
    """A stream that ends after `cap` bytes."""

    def __init__(self, raw, cap: int):
        self.raw, self.left = raw, int(cap)

    def read(self, n: int = -1) -> bytes:
        if self.left <= 0:
            return b""
        n = self.left if n is None or n < 0 else min(n, self.left)
        b = self.raw.read(n)
        self.left -= len(b)
        return b


def previous_plan(ws: Path, job_id: str) -> dict | None:
    """AI-fea-10: the fea_plan.json the job a change was asked on (`job_id`) was meshed from, read out of its delivered
    case bundle (streamed and left as soon as the plan is read; else downloaded whole when small enough) and kept beside
    its mesh in the workspace; None when it cannot be had (never raises)."""
    import json

    if not job_id:
        return None
    d = Path(ws) / PREV_DIR / str(job_id)[:64]
    if (d / PLAN).is_file():
        try:
            got = json.loads((d / PLAN).read_text())
            return got if isinstance(got, dict) else None
        except (OSError, ValueError):
            return None
    key = f"jobs/{job_id}/{BUNDLE}"
    got = None
    try:
        from meshpipeline.contracts.object_storage import get_object_store

        store = get_object_store()
        try:
            import urllib.request
            from datetime import timedelta

            url = store.create_download_url(object_key=key, expires_in=timedelta(minutes=15))
            with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310 - the store's own signed URL
                got = _plan_from_tar(_Capped(resp, PLAN_READ_MAX))
        except Exception as exc:  # noqa: BLE001 - not streamable here: whole, when small enough
            logger.info("mark measure: the bundle of %s was not streamed (%s)", job_id, type(exc).__name__)
            if int(store.stat_object(object_key=key).size_bytes or 0) <= PLAN_READ_MAX:
                import tempfile

                with tempfile.TemporaryDirectory(prefix="prev_plan_") as tmp:
                    dest = Path(tmp) / BUNDLE
                    store.download_file(object_key=key, destination=dest)
                    with dest.open("rb") as fh:
                        got = _plan_from_tar(fh)
        if got is not None:
            d.mkdir(parents=True, exist_ok=True)
            (d / PLAN).write_text(json.dumps(got))
        return got
    except Exception as exc:  # noqa: BLE001 - no previous plan: the run's own choices stand, said
        logger.info("mark measure: the previous plan of %s was not read (%s)", job_id, type(exc).__name__)
        return None


def change_job_of(state: Mapping | None) -> str:
    """The job a change on this run was asked on, from the run's notes (application/change_request `change_of`); "".
    The latest such note: a change of a change carries the earlier change's notes first (change_payload merges)."""
    for n in reversed(list((state or {}).get("user_notes") or [])):
        if isinstance(n, Mapping) and n.get("change_of"):
            return str(n["change_of"])
    return ""


_CACHE: dict[str, dict] = {}


def skin_origin(ws: Path | str) -> list[int]:
    """MESH-8: the CAD face each face of an opened single part came from (skins.json beside the mesh), [] when the part
    was not opened (engines/gmsh/fea_adapter.single_skin_origin, read the same way)."""
    try:
        import json
        return [int(o) for o in json.loads((Path(ws) / "skins.json").read_text()).get("origin") or []]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def by_origin(faces: dict, origin: list[int]) -> dict:
    """The mesh's faces named for the CAD faces they came from: entity Face_k is Face_<origin[k-1]> (two entities from
    one CAD face are one face); as they were when there is no map. Pure."""
    if not origin:
        return faces
    import numpy as np
    out: dict = {}
    for name, rows in faces.items():
        k = int(str(name)[5:]) if str(name).startswith("Face_") and str(name)[5:].isdigit() else 0
        key = f"Face_{origin[k - 1]}" if 1 <= k <= len(origin) else name
        out[key] = np.concatenate([out[key], rows]) if key in out else rows
    return out


def surface(mesh_dir: Path | str | None) -> dict | None:
    """{"xyz": (P,3) metres, "faces": {Face_k: (T,3) corner node rows}} of a gmsh mesh's surface triangles (a quad is two),
    one entry per surface entity named as the FEA deck names a single part's faces. None when it cannot be read."""
    if mesh_dir is None:
        return None
    path = Path(mesh_dir) / MESH
    key = f"{path}:{path.stat().st_mtime_ns if path.exists() else 0}"
    if key in _CACHE:
        return _CACHE[key]
    if not path.exists():
        return None
    import gmsh
    import numpy as np

    mine = not gmsh.isInitialized()
    if mine:
        gmsh.initialize(interruptible=False)
    out = None
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("mark_measure")
        gmsh.merge(str(path))
        tags, coords, _ = gmsh.model.mesh.getNodes()
        tags = np.asarray(tags, dtype=np.int64)
        index = np.full(int(tags.max()) + 1 if len(tags) else 1, -1, dtype=np.int64)
        index[tags] = np.arange(len(tags))
        faces: dict[str, np.ndarray] = {}
        for _d, ent in gmsh.model.getEntities(2):
            rows = []
            types, _e, nodes = gmsh.model.mesh.getElements(2, ent)
            for et, nd in zip(types, nodes):
                _n, _dim, _o, nn, _l, nprim = gmsh.model.mesh.getElementProperties(int(et))
                block = np.asarray(nd, dtype=np.int64).reshape(-1, int(nn))[:, :int(nprim)]
                if block.shape[1] == 3:
                    rows.append(index[block])
                elif block.shape[1] == 4:
                    q = index[block]
                    rows += [q[:, [0, 1, 2]], q[:, [0, 2, 3]]]
            if rows:
                faces[f"Face_{int(ent)}"] = np.concatenate(rows)
        # MESH-8: an opened single part's entity k is CAD face origin[k-1] (as engines/gmsh/fea_adapter names it)
        faces = by_origin(faces, skin_origin(path.parent))
        # VER-mark23: the element count of the mesh (its volume elements; a shell mesh's surface elements)
        cells = 0
        for dim in (3, 2):
            _t, etags, _n = gmsh.model.mesh.getElements(dim)
            cells = int(sum(len(t) for t in etags))
            if cells:
                break
        out = {"xyz": np.asarray(coords, dtype=float).reshape(-1, 3), "faces": faces, "cells": cells}
        gmsh.model.remove()
    except Exception as exc:  # noqa: BLE001 - not measured is said as not measured
        logger.warning("mark measure: %s not read (%s)", path, type(exc).__name__)
        out = None
    finally:
        if mine:
            gmsh.finalize()
    if out is not None:
        # two meshes held: the one the change was asked on and this run's (each is measured many times)
        while len(_CACHE) >= 2:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = out
    return out


def size_at(mesh_dir: Path | str | None, faces: Iterable[str], spot=None) -> float | None:
    """The median distinct edge (mm) of the surface triangles on `faces` - only those whose centre is inside the spot's
    ball (`spot`: [x, y, z, radius] metres) for a spot marked by a click. None when nothing of them is there.
    CHAT-N3 (dev, 12 Dec, job 7208969d): the change's row said Face_31 "went from about 1.77 mm" (the MEAN of every
    triangle's edges) while the size-here answer said 1.8501 mm (the MEDIAN distinct edge, engines/place_index) - two
    measures of one face in one chat. A face's size is one measure: the median distinct edge, as the index takes it."""
    import numpy as np

    from meshpipeline.engines.place_index import edge_lengths

    s = surface(mesh_dir)
    if not s:
        return None
    tris = [s["faces"][f] for f in faces or () if f in s["faces"]]
    if not tris:
        return None
    rows = np.concatenate(tris)
    if spot is not None and len(spot) >= 4:
        c, r = np.asarray([float(x) for x in spot[:3]]), float(spot[3])
        rows = rows[np.linalg.norm(s["xyz"][rows].mean(axis=1) - c, axis=1) <= r]
    if not len(rows):
        return None
    return float(np.median(edge_lengths(s["xyz"], rows))) * 1000.0


def whole_size(mesh_dir: Path | str | None) -> float | None:
    """The median surface edge (mm, size_at) over every face of a mesh; None when it cannot be read."""
    s = surface(mesh_dir)
    return size_at(mesh_dir, list(s["faces"])) if s else None


def judge(before: float | None, after: float | None, direction: str) -> str:
    """"changed" (moved by CHANGED_SHARE or more the way asked), "not_changed", "other_way" (moved by that much the
    other way), or "unknown" (a size not measured). `direction`: "finer" or "coarser"."""
    if not before or not after:
        return "unknown"
    r = float(after) / float(before)
    if direction == "coarser":
        return "changed" if r >= 1.0 + CHANGED_SHARE else ("other_way" if r <= 1.0 - CHANGED_SHARE else "not_changed")
    return "changed" if r <= 1.0 - CHANGED_SHARE else ("other_way" if r >= 1.0 + CHANGED_SHARE else "not_changed")


def _g(mm: float) -> str:
    return f"{float(mm):.2g}" if float(mm) < 10 else f"{float(mm):.0f}"


def change_words(where: str, direction: str, before: float | None, after: float | None, *, why: str = "") -> str:
    """One measured sentence about one place asked finer or coarser (the lead "You asked for ..." included; `where`
    with its own preposition: "at the face you picked (...)", "over the whole mesh")."""
    head = f"You asked for {direction} elements {where}"
    verdict = judge(before, after, direction)
    if verdict == "changed":
        return f"{head}: the last mesh had about {_g(before)} mm there; this one has about {_g(after)} mm."
    if verdict == "unknown":
        built = f"elements there are about {_g(after)} mm" if after else "it was not measured on the built mesh"
        return f"{head}: {built}; the size the last mesh had there could not be measured, so the change is not confirmed."
    moved = "it moved the other way" if verdict == "other_way" else "not changed"
    return (f"{head}: {moved} - about {_g(after)} mm now, about {_g(before)} mm in the last mesh"
            + (f"; {why}" if why else "") + ".")


_FEATURE = {"hole": "a hole", "round": "a round edge", "fillet": "a round edge", "corner": "a sharp inside corner",
            "edge": "a sharp edge", "wall_spot": "a thin spot", "taper": "a thin edge", "hot_spot": "a stress spot", "mark_spot": "a marked spot"}


def held_by(plan: Mapping | None, faces: Iterable[str], after: float | None) -> str:
    """What is known of why a place kept its size: the size the plan set there (its `finer` row on those faces) and
    that the mesher did not build it - never a guessed cause. "" when the plan set none there."""
    own = sorted(str(f) for f in faces or ())
    # a feature of the face itself the rules keep finer (a hole, a round, a thin spot on it): it stays as it is
    # (VER-mark22 takes only the OTHER faces' sizes off a face asked coarser), named in plain words
    mine = [z for z in (plan or {}).get("zones") or [] if isinstance(z, Mapping) and not z.get("user")
            and z.get("kind") not in (None, "part", "wall", "area") and set(own) & {str(f) for f in z.get("faces") or []}
            and after and float(z.get("size_m") or 0.0) * 1000.0 < 0.9 * float(after)]
    if mine:
        k = min(mine, key=lambda z: float(z["size_m"]))
        what = _FEATURE.get(str(k.get("kind")), "a small feature")
        return (f"{what} on this face keeps its own finer size (about {_g(float(k['size_m']) * 1000.0)} mm), "
                "so the face cannot be coarser all over")
    row = next((r for r in (plan or {}).get("finer") or [] if isinstance(r, Mapping)
                and sorted(str(f) for f in r.get("faces") or []) == own and r.get("target_mm")), None)
    if row is None or not after:
        return ""
    return f"the plan set about {_g(float(row['target_mm']))} mm there, but the mesher kept the size it had"


def _local(plan: Mapping | None) -> list[dict]:
    from meshpipeline.engines.mesh_requirements import requirements_of
    req = requirements_of((plan or {}).get("requirements")) or {}
    return [e for e in req.get("local") or [] if isinstance(e, Mapping)]


def change_job(plan: Mapping | None, ws: Path | str | None = None) -> str:
    """The job a change on this run was asked on (VER-9 `change_of`), from the plan's sizes or its requirements (or,
    given the workspace, the marks kept there); "" for a run that is no change."""
    from meshpipeline.engines.mesh_requirements import WHOLE_CHANGE, requirements_of
    for v in ((plan or {}).get("user_sizes") or {}).values():
        if isinstance(v, Mapping) and v.get("change_of"):
            return str(v["change_of"])
    for e in _local(plan):
        if e.get("change_of"):
            return str(e["change_of"])
    step = (requirements_of((plan or {}).get("requirements")) or {}).get(WHOLE_CHANGE) or {}
    if step.get("change_of"):
        return str(step["change_of"])
    # VER-mark23: a mark that set no size (better quality here) - the job its own note was made on
    if ws is not None:
        from meshpipeline.engines.mark_rework import read_asks
        for a in read_asks(ws):
            if a.get("change_of"):
                return str(a["change_of"])
    return ""


def finer_lines(ws: Path, plan: Mapping, prev: Path | None) -> list[tuple[str, str]]:
    """(remark key, the measured sentence) for each place asked finer or coarser on the delivered mesh
    (engines/fea_part_sizes.finer_outcomes rows with `change`), replacing the plan's own numbers."""
    out = []
    for r in plan.get("finer") or []:
        if not (isinstance(r, Mapping) and r.get("change") and r.get("faces")):
            continue
        coarser = bool(r.get("coarser"))
        spot = r.get("spot_m") if r.get("spot_m") and not coarser else None
        before = size_at(prev, r["faces"], spot)
        after = size_at(ws, r["faces"], spot)
        direction = "coarser" if coarser else "finer"
        why = held_by(plan, r["faces"], after) if judge(before, after, direction) == "not_changed" else ""
        out.append((f"fea_finer:{r['id']}", change_words(f"at {r.get('name') or 'the place you marked'}", direction,
                                                         before, after, why=why)))
    return out


def mark_rows(ws: Path, rows: list[dict], plan: Mapping, prev: Path | None) -> list[dict]:
    """The marks' size rows (engines/mesh_requirements.mark_rows) with "before" measured on the previous mesh and the
    status the two measures give: done only when the size moved the way asked by CHANGED_SHARE or more; not done,
    said with both numbers, when it did not."""
    by_mark = {int(e.get("mark") or 0): e for e in _local(plan) if e.get("mark") and e.get("faces")}
    out = []
    for row in rows or []:
        e = by_mark.get(int(row.get("ordinal") or 0))
        if e is None or row.get("kind") not in ("size", "coarser"):
            out.append(row)
            continue
        coarser = e.get("what") == "coarser"
        spot = e.get("spot_m") if e.get("spot_m") and not coarser else None
        before, after = size_at(prev, e["faces"], spot), size_at(ws, e["faces"], spot)
        direction = "coarser" if coarser else "finer"
        verdict = judge(before, after, direction)
        row = dict(row)
        m = [dict(x) for x in row.get("measured") or []]
        if m and before is not None:
            m[0]["before"] = float(f"{before:.4g}")
        if m and after is not None:
            m[0]["after"] = float(f"{after:.4g}")
        row["measured"] = m
        where = "The spot you marked" if spot else "The face you picked" if len(e["faces"]) == 1 else "The faces you picked"
        if verdict == "changed" and e.get("what") in ("finer", "coarser"):
            row.update(status="done", said=f"{where} went from about {_g(before)} mm to about {_g(after)} mm.",
                       rule=RULE)
        elif verdict in ("not_changed", "other_way"):
            # one sentence for what was measured, one (apart) for the known cause - never the same words twice
            why = held_by(plan, e["faces"], after) if coarser else ""
            said = (f"{where} kept its size: about {_g(before)} mm before, about {_g(after)} mm now."
                    if verdict == "not_changed" else
                    f"{where} went the other way: about {_g(before)} mm before, about {_g(after)} mm now.")
            row.update(status="not_done", said=said, why=(why[:1].upper() + why[1:] + ".") if why else "", rule=RULE)
        out.append(row)
    return out


# ------------------------------------------------------------------------------------------ elsewhere ----
#: VER-mark23: the share the mesh AWAY from the marks may move (element count, or the size at one of the part's own
#: refined features) before the result says it moved - a change re-meshes the whole part, and the owner saw 61 % of
#: the elements go with nothing said (10 Dec, c2)
ELSEWHERE_SHARE = 0.05
#: where the measure is kept for the result's rows (application/mark_results)
ELSEWHERE_FILE = "elsewhere.json"
#: the part's own refined features, in plain words (plural: "at the holes")
_FEATURES = {"hole": "the holes", "round": "the round edges", "fillet": "the round edges", "notch": "the notches",
             "corner": "the inside corners", "wall_spot": "the thin spots", "hot_spot": "the stress spots",
             "edge": "the sharp edges"}


def _n(v: int) -> str:
    return f"{int(v):,}"


def elsewhere(ws: Path | str | None, plan: Mapping | None, prev: Path | str | None,
              marked_faces: Iterable[str] = ()) -> dict:
    """VER-mark23: what changed AWAY from the marks, measured on the two meshes: the element count before -> after and
    the size at the part's own refined features on faces no mark is on (at most three, the most moved first).
    {"measured": bool, "moved": bool, "elements": [before, after], "features": [{what, before, after}], "said"}.
    "moved" when a size measured AWAY from the marks moved by ELSEWHERE_SHARE or more (CHAT-N3: never the count alone -
    a finer marked face fills its own volume); with nothing measured away from the marks only the totals are said.
    Never raises."""
    try:
        s0, s1 = surface(prev), surface(ws)
    except Exception:  # noqa: BLE001 - not measured is said as not measured
        s0 = s1 = None
    b, a = int((s0 or {}).get("cells") or 0), int((s1 or {}).get("cells") or 0)
    if not b or not a:
        return {"measured": False, "moved": False, "elements": [b or None, a or None], "features": [],
                "said": "Elsewhere: not measured - the last mesh could not be read, so I can't say if the rest moved."}
    mine = {str(f) for f in marked_faces or ()}
    near = _near(s0, s1, mine) or mine        # the marked faces and the faces next to them: never "elsewhere"
    by_kind: dict[str, set[str]] = {}
    for z in (plan or {}).get("zones") or []:
        if not isinstance(z, Mapping) or z.get("user") or str(z.get("kind")) not in _FEATURES:
            continue
        faces = {str(f) for f in z.get("faces") or []} - near
        if faces:
            by_kind.setdefault(_FEATURES[str(z["kind"])], set()).update(faces)
    feats = []
    for what, faces in by_kind.items():
        f0, f1 = size_at(prev, sorted(faces)), size_at(ws, sorted(faces))
        if f0 and f1:
            feats.append({"what": what, "before": float(f"{f0:.3g}"), "after": float(f"{f1:.3g}")})
    feats.sort(key=lambda f: -abs(f["after"] / f["before"] - 1.0))
    feats = feats[:3]
    count_moved = abs(a / b - 1.0) >= ELSEWHERE_SHARE
    moved_feats = [f for f in feats if abs(f["after"] / f["before"] - 1.0) >= ELSEWHERE_SHARE]
    at = "; ".join(f"at {f['what']} about {_g(f['before'])} mm -> {_g(f['after'])} mm" for f in moved_feats)
    totals = f"The mesh went from {_n(b)} to {_n(a)} elements"
    out = {"measured": True, "moved": False, "elements": [b, a], "features": feats, "rule": "VER-mark23"}
    if moved_feats:
        # measured away from the marks: the part's own features moved
        if count_moved:
            said = f"Elsewhere: the mesh got {'coarser' if a < b else 'finer'}, {_n(b)} -> {_n(a)} elements; {at}."
        else:
            said = f"Elsewhere: about the same element count ({_n(b)} -> {_n(a)}), but {at}."
        return {**out, "moved": True, "said": said}
    same = f", and the same size at {', '.join(str(f['what']) for f in feats)}" if feats else ""
    rest = rest_sizes(prev, ws, s0, s1, mine)
    if rest is not None and abs(rest[1] / rest[0] - 1.0) >= ELSEWHERE_SHARE:
        # CHAT-N3: the surface away from the marks (and the faces next to them) measured, and it moved
        how = "finer" if rest[1] < rest[0] else "coarser"
        said = (f"Elsewhere: away from the marks the mesh got {how}, about {_g(rest[0])} mm -> {_g(rest[1])} mm. "
                f"{totals}.")
        return {**out, "moved": True, "said": said, "rest_mm": [float(f"{rest[0]:.3g}"), float(f"{rest[1]:.3g}")],
                "rule_rest": RULE_AWAY}
    if rest is not None and count_moved:
        # VER-any5: the count moved, but every measured place away from the marks kept its size - the count moved with
        # the change asked (a finer hole wall fills its own volume), never "the mesh got finer" elsewhere
        said = (f"Elsewhere: no change measured - the rest of the surface kept about {_g(rest[1])} mm{same}. "
                f"{totals}, from the change you asked for.")
        return {**out, "said": said, "rest_mm": [float(f"{rest[0]:.3g}"), float(f"{rest[1]:.3g}")],
                "count_from_change": RULE_REST}
    if rest is None and not feats:
        # CHAT-N3 (dev, 12 Dec, job 7208969d: "Elsewhere: the mesh got finer, 19,005 -> 27,232 elements", while an
        # untouched face kept its 128 triangles at 1.85 mm - most of the rise was the marked face itself): nothing was
        # measured away from the marks, so nothing is said of elsewhere - only the two totals
        return {**out, "said": f"{totals}.", "away": False, "rule_rest": RULE_AWAY}
    if count_moved:
        # the part's own features away from the marks were measured and kept their size; the count is said as totals
        kept = ", ".join(str(f["what"]) for f in feats)
        return {**out, "said": f"Elsewhere: no change measured - the same size at {kept}. {totals}."}
    return {**out, "said": f"Elsewhere: no change measured - {_n(b)} -> {_n(a)} elements{same}."}


#: VER-any5: a count that moved while every measured place away from the marks kept its size moved with the change
RULE_REST = "VER-any5"
#: CHAT-N3: "elsewhere" is said only from a measure taken AWAY from the marks - not on a marked face, nor on a face
#: next to one (the change grades into its neighbours) - never from the element count alone
RULE_AWAY = "CHAT-N3"


def away_faces(s0: Mapping | None, s1: Mapping | None, marked: Iterable[str]) -> list[str]:
    """CHAT-N3: the faces in both meshes that are neither marked nor next to a marked face (sharing a node with one, in
    either mesh). [] when no face is marked (the mark's place is not known: nothing is away from it). Never raises."""
    mine = {str(f) for f in marked or ()}
    f0, f1 = (s0 or {}).get("faces") or {}, (s1 or {}).get("faces") or {}
    if not mine or not f0 or not f1:
        return []
    near = _near(s0, s1, mine)
    return sorted((set(f0) & set(f1)) - near) if near is not None else []


def _near(s0: Mapping | None, s1: Mapping | None, mine: set[str]) -> set[str] | None:
    """The marked faces and every face sharing a node with one, in either mesh; None when it cannot be told."""
    import numpy as np

    near = set(mine)
    try:
        for s in (s0, s1):
            faces = (s or {}).get("faces") or {}
            held = [np.asarray(faces[f]).ravel() for f in mine if f in faces]
            if not held:
                continue
            nodes = np.unique(np.concatenate(held))
            near |= {str(f) for f, t in faces.items() if np.isin(np.asarray(t).ravel(), nodes).any()}
    except Exception:  # noqa: BLE001 - not known: nothing is said to be away
        return None
    return near


def rest_sizes(prev, ws, s0: Mapping | None, s1: Mapping | None, marked: Iterable[str]) -> tuple[float, float] | None:
    """CHAT-N3: (before, after) median surface edge (mm, size_at) over the faces away from the marks (away_faces); None
    when there are none, or they cannot be measured in both meshes."""
    faces = away_faces(s0, s1, marked)
    if not faces:
        return None
    r0, r1 = size_at(prev, faces), size_at(ws, faces)
    return (float(r0), float(r1)) if r0 and r1 else None


def rest_kept(prev, ws, s0: Mapping | None, s1: Mapping | None, marked: Iterable[str]) -> tuple[float, float] | None:
    """VER-any5: (before, after) median surface edge (mm) over the faces away from the marks (rest_sizes), when it
    stayed within ELSEWHERE_SHARE; None when it moved, or cannot be measured."""
    rest = rest_sizes(prev, ws, s0, s1, marked)
    if rest is None or abs(rest[1] / rest[0] - 1.0) >= ELSEWHERE_SHARE:
        return None
    return rest


def write_elsewhere(ws: Path | str, measure: Mapping) -> None:
    """Keep the elsewhere measure in the workspace for the result's rows. Best effort."""
    import json
    try:
        (Path(ws) / ELSEWHERE_FILE).write_text(json.dumps(dict(measure), indent=1))
    except OSError:
        logger.warning("mark measure: the elsewhere measure was not kept", exc_info=True)


def read_elsewhere(ws: Path | str | None) -> dict:
    """The kept elsewhere measure ({} when this run measured none)."""
    import json
    if not ws:
        return {}
    try:
        d = json.loads((Path(ws) / ELSEWHERE_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) and d.get("said") else {}


def whole_line(ws: Path, plan: Mapping, prev: Path | None) -> str:
    """The measured sentence for a whole-mesh change ("finer overall", VER-mark16), "" for any other run."""
    from meshpipeline.engines.mesh_requirements import WHOLE_CHANGE, requirements_of
    step = (requirements_of(plan.get("requirements")) or {}).get(WHOLE_CHANGE) or {}
    if not step.get("scale"):
        return ""
    direction = "finer" if float(step["scale"]) < 1.0 else "coarser"
    return change_words("over the whole mesh", direction, whole_size(prev), whole_size(ws)).replace(
        " there;", " on average over its surface;").replace(" there.", ".")


__all__ = ["CHANGED_SHARE", "ELSEWHERE_FILE", "ELSEWHERE_SHARE", "PREV_DIR", "RULE", "RULE_REST", "change_job",
           "change_words", "rest_kept", "rest_sizes", "away_faces", "RULE_AWAY",
           "elsewhere", "finer_lines", "held_by", "judge", "mark_rows", "previous_mesh", "read_elsewhere", "size_at",
           "surface", "whole_line", "whole_size", "write_elsewhere"]
