# Responsibility: A MARK ON A FINISHED SHELL MESH CHANGES THE MESH THERE (VER-shmark1..4): what a mark asks is sized from what the finished mesh really had there, the change run keeps the finished run's plan for everything else, a mark-only change is made on the finished mesh itself (the area round the mark redone, everything else frozen), and every change is told as measured.
# Boundaries: reads the change's marks (written by engines/fea_driver as MARKS_FILE), the finished run's own files (its delivered shell.bdf, shell_run.json, fea_plan.json, kept under mark_measure.PREV_DIR) and the shell route's mid-surface; redoes areas only through engines/gmsh/shell_region_tools.apply_tool. Never raises to the route: every failure is a fall back to the rebuild, said.
# Collaborates with: engines/shell_run (calls prepare / local / facts), engines/shell_places + engines/gmsh/shell_adapter (the rebuild's spot sizes and kept plan), engines/fea_driver (writes the marks, fetches the finished run's files), application/mark_asks (the asks), engines/mark_measure (where the finished mesh is kept).
"""A MARK ON A FINISHED SHELL MESH CHANGES THE MESH THERE, AND NOWHERE ELSE (docs/RULES.md VER-shmark1..VER-shmark4).

Before (dev, 10 Dec, c5): a 3 x 508 x 1219 mm plate, a spot marked beside a hole, "make it finer here". The spot was
turned into its whole CAD faces (the plate and the hole's bore), "finer" halved the plate's PLANNED size (15.4 ->
7.7 mm) over the whole plate, and a face carrying a size asked in a place gave every hole on it that size (8 elements
round where the finished mesh had 24): at the mark 2.4 -> 5.6 mm (coarser), every other hole 24 -> 8 round, the rest
finer, 5,568 -> 8,477 elements - while the screen said everything else stays as it was. And the shell route itself
is not repeatable to the element (the same part, the same inputs: 4,828 then 4,773 elements), so a rebuild can never
keep the rest as it was.

VER-shmark1  A relative ask at a mark ("finer", "a bit finer", "coarser") is resolved against the size MEASURED there on
           the finished mesh (finer half of it, a bit finer 0.7 of it, a lot finer a third, coarser twice it), a typed
           size wins; "finer" never gives a size there coarser than what stood. A spot is sized in its ball, never on
           its whole face, and a hole on a face asked finer keeps its own finer size.
VER-shmark2  A change run keeps the finished run's plan for everything its notes do not mention: each mid-face's size
           and the count it was built to, read from that run's own files.
VER-shmark3  (SHELL_LOCAL_REWORK=on) A change whose every note is a mark asking finer, coarser, a size or better shapes
           at a spot, a face or a hole is made ON THE FINISHED MESH: the area round the mark is redone (a spot's ball,
           the hole's zone, the face part), graded out to the kept mesh at most about 1.4 a row, the hole's rim count
           following its size, everything outside frozen; then the thickness, names and files as on any run. A note
           about the whole part, two asks at one mark, several bodies, no finished mesh, or a tool that refuses: the
           rebuild (VER-shmark1/2), said. One bad spot never fails the run.
VER-shmark4  After every change run the facts are measured and kept: the size at each mark before and after, the elements
           changed outside the marked areas, the element count before and after, the size at three other features
           before and after; "everything else stays as it was" may be promised only when the local route will be
           used; the things asked are counted one per mark or note.
VER-shmark8  A mark the local route made is told as made in its row of the asks and in the change's row: the size there
           before -> after, a hole's edge count and rings, and the rest kept - never the shell's "not applied" line
           for a place size, which only the rebuild's places step answers.
"""
from __future__ import annotations

import json
import logging
import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE_AT_MARK = "VER-shmark1"
RULE_KEEP = "VER-shmark2"
RULE_LOCAL = "VER-shmark3"
RULE_FACTS = "VER-shmark4"

#: the change's marks, as engines/fea_driver writes them for the shell run (read by `marks_in`)
MARKS_FILE = "shell_marks.json"
#: the finished run's files the change reads (out of its delivered case bundle)
PARENT_FILES = ("shell.bdf", "shell_run.json", "fea_plan.json")
BUNDLE = "gmsh_case.tar.gz"
#: the most of a bundle read to find those files (compressed bytes), and the largest one file kept
READ_MAX = 768 * 1024 * 1024
FILE_MAX = 256 * 1024 * 1024

#: VER-shmark1: the steps of a relative ask, as shares of the size measured at the mark
FINER = 0.5
BIT_FINER = 0.7
MUCH_FINER = 1.0 / 3.0
COARSER = 2.0
#: a spot with no radius of its own: about this many of the elements standing there across
SPOT_ELEMENTS = 3.0
#: the transition: at most this growth a row from the new size to the kept mesh (the founder's bar is about 1.5)
GROWTH = 1.4
STEP_MAX = 1.5
#: a step at the edge still taken (said) when the area cannot grow wider to grade it to STEP_MAX
STEP_SOFT = 1.8
#: a free-edge loop counts as a hole when it is at most this share of the part's size across
HOLE_SHARE = 0.25
#: VER-shmark5: a hole asked only finer / coarser (no size typed) may come out this share off the count asked
SHARE_SLACK = 0.25
#: VER-shmark3: the kinds a mark may ask for the local route
LOCAL_KINDS = ("finer", "coarser", "size", "quality")


# #
# the change's marks
# #

def marks_from_notes(notes: Iterable[Any] | None) -> tuple[list[dict], int]:
    """(the change's marks, the change's notes that carry no mark) from a run's notes (contracts/user_notes): each mark
    {ordinal, ask, center_m, radius_m, picked, faces, change_of, words}; a note of the change is one with `change_of`."""
    from meshpipeline.contracts.user_notes import mark_of

    marks: list[dict] = []
    other = 0
    for n in notes or ():
        if not isinstance(n, Mapping) or not n.get("change_of"):
            continue
        m = mark_of(n)
        if not m:
            other += 1
            continue
        marks.append({"ordinal": int(m.get("ordinal") or len(marks) + 1), "ask": dict(m.get("ask") or {}),
                      "center_m": m.get("center_m"), "radius_m": m.get("radius_m"), "picked": bool(m.get("picked")),
                      "faces": [str(f.get("id")) for f in n.get("faces") or () if isinstance(f, Mapping)],
                      "change_of": str(n.get("change_of") or ""), "words": str(n.get("text") or "")[:400]})
    return marks, other


def write_marks(ws, notes, *, whole: str = "") -> dict | None:
    """The change's marks kept for the shell run (MARKS_FILE): {"job", "marks", "other_notes", "whole"?}; None (and no
    file) for a run that is no change with marks. `whole`: why the whole part is meshed again whatever the marks ask
    (VER-any3: the change's words set something of the model). Never raises."""
    try:
        marks, other = marks_from_notes(notes)
        path = Path(ws) / MARKS_FILE
        if not marks:
            path.unlink(missing_ok=True)
            return None
        # the switch as the WORKER reads it: the shell run may be made on the mesh machine, whose process carries no
        # settings of its own (prepare reads it from here)
        got = {"job": next((m["change_of"] for m in marks if m["change_of"]), ""), "marks": marks,
               "other_notes": int(other), "mode": mode(), **({"whole": str(whole)} if whole else {})}
        path.write_text(json.dumps(got, indent=1, default=float))
        return got
    except Exception:  # noqa: BLE001 - no marks kept: the run is the rebuild it always was
        logger.warning("shell mark: the marks were not kept", exc_info=True)
        return None


def marks_in(ws) -> dict | None:
    try:
        got = json.loads((Path(ws) / MARKS_FILE).read_text())
        return got if isinstance(got, dict) and got.get("marks") else None
    except (OSError, ValueError):
        return None


def asked_count(change: Mapping | None) -> int:
    """VER-shmark4: the things asked - one per mark, one per note of the change with no mark."""
    if not change:
        return 0
    return len(change.get("marks") or []) + int(change.get("other_notes") or 0)


def _kinds(m: Mapping) -> list[str]:
    from meshpipeline.application.mark_asks import asks_of
    return [str(a.get("kind") or "") for a in asks_of(m.get("ask") or {})]


def local_reasons(change: Mapping | None, *, mode: str, parts: int = 1, parent: bool = True) -> str:
    """VER-shmark3: "" when the local route is for this change, else why not, in plain words."""
    if mode != "on":
        return "the local change is switched off"
    if not change or not change.get("marks"):
        return "no mark was sent"
    if change.get("whole"):
        # VER-any3: the change's words set something of the model (a shell, hex, an order...): never a local change
        return str(change["whole"])
    if int(change.get("other_notes") or 0):
        return "a note speaks of the whole part, so the whole part was meshed again"
    for m in change["marks"]:
        k = _kinds(m)
        if len(k) != 1:
            return "one mark asks two things, so the whole part was meshed again"
        if k[0] not in LOCAL_KINDS:
            return "a mark asks for something only a new mesh can give, so the whole part was meshed again"
    if parts > 1:
        return "the model has several bodies, so the whole part was meshed again"
    if not parent:
        return "the finished mesh could not be read, so the whole part was meshed again"
    return ""


def promise_rest_kept(notes, *, mode: str | None = None) -> bool:
    """VER-shmark4: whether "everything else stays as it was" may be promised before a change is sent - only when the
    local route will be used (its switch on, every note of the change a single mark asking a size or better shapes)."""
    if mode is None:
        mode = globals()["mode"]()
    marks, other = marks_from_notes(notes)
    from meshpipeline.application.change_spec import asks_more_than_sizes
    if any(asks_more_than_sizes(m.get("words")) for m in marks):
        return False                                   # VER-any3: the words ask the model for more than sizes
    return not local_reasons({"marks": marks, "other_notes": other}, mode=mode)


def mode() -> str:
    """SHELL_LOCAL_REWORK (settings/inventory): on unless set "off" (VER-shmark7, c05/c11 10 Dec: with it off a spot
    beside a hole re-meshed the whole plate - 4,661 -> 5,568 elements, the far plate 14.9 -> 13.7 mm - and the hole's
    ring sizing overrode the size asked at the mark)."""
    from meshpipeline.settings.env import optional_env
    raw = (optional_env("SHELL_LOCAL_REWORK", "on") or "on").strip().lower()
    return "off" if raw == "off" else "on"


# #
# the finished run's own files
# #

def parent_dir(ws, job: str) -> Path | None:
    from meshpipeline.engines.mark_measure import PREV_DIR
    if not job:
        return None
    d = Path(ws) / PREV_DIR / str(job)[:64]
    return d if (d / "shell.bdf").is_file() else None


def _from_tar(fileobj, dest: Path) -> int:
    import tarfile
    got = 0
    with tarfile.open(fileobj=fileobj, mode="r|gz") as tar:
        for m in tar:
            name = m.name.rsplit("/", 1)[-1]
            if m.isfile() and name in PARENT_FILES and m.size <= FILE_MAX:
                f = tar.extractfile(m)
                if f is not None:
                    (dest / name).write_bytes(f.read())
                    got += 1
                    if got == len(PARENT_FILES):
                        break
    return got


class _Capped:
    def __init__(self, raw, cap: int):
        self.raw, self.left = raw, int(cap)

    def read(self, n: int = -1) -> bytes:
        if self.left <= 0:
            return b""
        n = self.left if n is None or n < 0 else min(n, self.left)
        b = self.raw.read(n)
        self.left -= len(b)
        return b


def fetch_parent(ws, job: str) -> Path | None:
    """The finished run's shell files (PARENT_FILES), out of its delivered case bundle, kept under
    mark_measure.PREV_DIR/<job>; the folder, or None when its shell.bdf cannot be had. Never raises."""
    from meshpipeline.engines.mark_measure import PREV_DIR
    if not job:
        return None
    have = parent_dir(ws, job)
    if have is not None:
        return have
    d = Path(ws) / PREV_DIR / str(job)[:64]
    key = f"jobs/{job}/{BUNDLE}"
    try:
        from meshpipeline.contracts.object_storage import get_object_store
        d.mkdir(parents=True, exist_ok=True)
        store = get_object_store()
        try:
            import urllib.request
            from datetime import timedelta
            url = store.create_download_url(object_key=key, expires_in=timedelta(minutes=15))
            with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310 - the store's own signed URL
                _from_tar(_Capped(resp, READ_MAX), d)
        except Exception as exc:  # noqa: BLE001 - not streamable here: whole, when small enough
            logger.info("shell mark: the bundle of %s was not streamed (%s)", job, type(exc).__name__)
            if int(store.stat_object(object_key=key).size_bytes or 0) <= READ_MAX:
                import tempfile
                with tempfile.TemporaryDirectory(prefix="prev_shell_") as tmp:
                    dest = Path(tmp) / BUNDLE
                    store.download_file(object_key=key, destination=dest)
                    with dest.open("rb") as fh:
                        _from_tar(fh, d)
    except Exception as exc:  # noqa: BLE001 - no finished mesh: the rebuild, said
        logger.info("shell mark: the finished shell of %s was not read (%s)", job, type(exc).__name__)
    return parent_dir(ws, job)


def parent_record(pdir: Path | None) -> dict:
    try:
        got = json.loads((Path(pdir) / "shell_run.json").read_text()) if pdir else {}
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def parent_mesh(pdir: Path | None):
    """The finished run's shell mesh (millimetres) from its shell.bdf, or None."""
    if pdir is None:
        return None
    try:
        from meshpipeline.engines.gmsh import shell_region_tools as RT
        mesh, _cad = RT.load_run(pdir)
        return mesh if mesh.n_elements else None
    except Exception:  # noqa: BLE001 - not read: the rebuild, said
        logger.warning("shell mark: the finished mesh was not read", exc_info=True)
        return None


def plan_rows(applied: Mapping | None) -> list[dict]:
    """VER-shmark2: the plan as built - each mid-face's size (and its curves' size), for the run's record, so a change on
    this mesh keeps it."""
    out = []
    for r in (applied or {}).get("faces") or []:
        if isinstance(r, Mapping) and r.get("mid") and r.get("size_mm"):
            out.append({"mid": str(r["mid"]), "size_mm": float(r["size_mm"]),
                        **({"curve_mm": float(r["curve_mm"])} if r.get("curve_mm") else {})})
    return out


def keep_rows(rows: list[dict], owners: list[str], kept: list[Mapping] | None) -> int:
    """VER-shmark2: each plan row (`owners[k]` its mid-face) set to the size the finished run built it at; how many were
    set. Rows of mid-faces the finished run did not have stay as planned."""
    by = {str(r.get("mid")): r for r in kept or () if isinstance(r, Mapping) and r.get("size_mm")}
    n = 0
    for k, r in enumerate(rows):
        p = by.get(str(owners[k]))
        if p is None:
            continue
        r["size_mm"] = float(p["size_mm"])
        if p.get("curve_mm"):
            r["curve_mm"] = float(p["curve_mm"])
        else:
            r.pop("curve_mm", None)
        n += 1
    return n


# #
# measuring a mesh (millimetres)
# #

def _conn(mesh) -> list[list[int]]:
    return [list(map(int, q)) for q in mesh.quads] + [list(map(int, t)) for t in mesh.trias]


def centres(mesh) -> np.ndarray:
    return np.asarray([mesh.xyz[c].mean(axis=0) for c in _conn(mesh)]).reshape(-1, 3)


def _edge_mean(X: np.ndarray, conn, ids) -> float | None:
    L = [float(np.linalg.norm(X[c[i]] - X[c[i - 1]])) for e in ids for c in [conn[e]] for i in range(len(c))]
    return float(np.mean(L)) if L else None


def size_at(mesh, centre_mm, radius_mm: float, C: np.ndarray | None = None) -> float | None:
    """The mean element edge (mm) of the elements whose middles lie within `radius_mm` of the point; the three nearest
    when fewer lie there."""
    if mesh is None or not mesh.n_elements:
        return None
    C = centres(mesh) if C is None else C
    d = np.linalg.norm(C - np.asarray(centre_mm, dtype=float), axis=1)
    ids = np.nonzero(d <= float(radius_mm))[0]
    if len(ids) < 3:
        ids = np.argsort(d)[:3]
    return _edge_mean(mesh.xyz, _conn(mesh), ids)


def free_loops(mesh) -> list[list[int]]:
    """The mesh's free-edge loops (outer edges and holes' rims), node lists in order."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    conn = _conn(mesh)
    return RT._loops(conn, frozenset(range(len(conn))))


def holes(mesh) -> list[dict]:
    """The holes' rims: {nodes, centre, spacing_mm, across_mm} for each free-edge loop small beside the part."""
    X = mesh.xyz
    diag = float(np.linalg.norm(X.max(axis=0) - X.min(axis=0))) if len(X) else 0.0
    out = []
    for lp in free_loops(mesh):
        P = X[lp]
        across = float(np.max(np.linalg.norm(P - P.mean(axis=0), axis=1))) * 2.0
        if across > HOLE_SHARE * diag:
            continue
        seg = np.linalg.norm(np.roll(P, -1, axis=0) - P, axis=1)
        out.append({"nodes": lp, "centre": P.mean(axis=0), "spacing_mm": float(seg.mean()), "across_mm": across,
                    "count": len(lp)})
    return out


def hole_at(mesh, centre_mm, radius_mm: float) -> dict | None:
    """The hole whose rim comes within the mark's radius of its centre (the nearest), or None."""
    c = np.asarray(centre_mm, dtype=float)
    best = None
    for h in holes(mesh):
        d = float(np.min(np.linalg.norm(mesh.xyz[h["nodes"]] - c, axis=1)))
        if d <= float(radius_mm) and (best is None or d < best[0]):
            best = (d, h)
    return best[1] if best else None


def step_of(ask: Mapping) -> float | None:
    """VER-shmark1: the share of the size there a relative ask asks (None for a size, shapes or a look)."""
    from meshpipeline.application import mark_asks as MA
    k = str(ask.get("kind") or "")
    f = ask.get("factor")
    if k == "finer":
        f = float(f) if f else MA.STEP
        if abs(f - MA.STEP_BIT) < 1e-6:
            return BIT_FINER
        if abs(f - MA.STEP_MUCH) < 1e-6:
            return MUCH_FINER
        return FINER if abs(f - MA.STEP) < 1e-6 else f
    if k == "coarser":
        f = float(f) if f else 1.0 / MA.STEP
        return COARSER if abs(f - 1.0 / MA.STEP) < 1e-6 else f
    return None


def resolve(ask: Mapping, measured_mm: float | None, standing_mm: float | None = None) -> tuple[float | None, str]:
    """VER-shmark1: the size a mark's ask asks there - a typed size as typed; "finer" / "coarser" a share of the size
    MEASURED there on the finished mesh (else the size the plan stands at there), "finer" never at or over it. (size,
    what it was read from: "typed" | "measured" | "planned" | "" when there is nothing to read it from)."""
    k = str(ask.get("kind") or "")
    if k == "size":
        v = ask.get("size_mm")
        return (float(v), "typed") if v and float(v) > 0 else (None, "")
    f = step_of(ask)
    if f is None:
        return None, ""
    base, src = (measured_mm, "measured") if measured_mm else (standing_mm, "planned")
    if not base or not base > 0:
        return None, ""
    h = float(base) * f
    if k == "finer":
        h = min(h, 0.95 * float(base))
    elif k == "coarser":
        h = max(h, 1.05 * float(base))
    return h, src


# #
# VER-shmark3: the change made on the finished mesh
# #

def _grading(mesh, ids: Iterable[int]) -> float:
    """The largest size step between neighbouring elements among `ids` and the elements beside them."""
    conn = _conn(mesh)
    X = mesh.xyz
    ids = {int(e) for e in ids}
    if not ids:
        return 1.0
    size = {}

    def sz(e):
        if e not in size:
            c = conn[e]
            size[e] = float(np.mean([np.linalg.norm(X[c[i]] - X[c[i - 1]]) for i in range(len(c))]))
        return size[e]

    edge_users: dict[tuple[int, int], list[int]] = {}
    for e, c in enumerate(conn):
        for i in range(len(c)):
            a, b = c[i - 1], c[i]
            edge_users.setdefault((min(a, b), max(a, b)), []).append(e)
    worst = 1.0
    for es in edge_users.values():
        if len(es) == 2 and (es[0] in ids or es[1] in ids):
            a, b = sz(es[0]), sz(es[1])
            worst = max(worst, max(a, b) / max(min(a, b), 1e-12))
    return worst


def _ball(C: np.ndarray, centre, r: float) -> list[int]:
    return [int(e) for e in np.nonzero(np.linalg.norm(C - np.asarray(centre, dtype=float), axis=1) <= r)[0]]


def _badness(mesh, ids) -> float:
    """The mean shape badness of the elements: each element's worst corner angle off square (quad) or off 60 (triangle),
    in degrees."""
    conn = _conn(mesh)
    X = mesh.xyz
    out = []
    for e in ids:
        c = conn[e]
        ideal = 90.0 if len(c) == 4 else 60.0
        worst = 0.0
        for i in range(len(c)):
            a, b, d = X[c[i - 1]], X[c[i]], X[c[(i + 1) % len(c)]]
            u, v = a - b, d - b
            cosv = float(u @ v / max(np.linalg.norm(u) * np.linalg.norm(v), 1e-300))
            worst = max(worst, abs(math.degrees(math.acos(max(-1.0, min(1.0, cosv)))) - ideal))
        out.append(worst)
    return float(np.mean(out)) if out else 0.0


def _apply(mesh, cad, name: str, args: dict, limit_s: float = 240.0):
    """One mark tool, bounded in time (the AI loop's own guard); the ToolResult, never raises."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    try:
        from meshpipeline.engines.shell_ai_loop import guarded_apply

        class _TB:
            apply = staticmethod(RT.apply_tool)

        got = guarded_apply(_TB, mesh, cad, name, args, limit_s)
    except Exception as exc:  # noqa: BLE001 - a tool that fails leaves the mesh as it was
        return RT.ToolResult(False, mesh, note=f"the step stopped ({type(exc).__name__})")
    if not isinstance(got, RT.ToolResult):
        return RT.ToolResult(False, mesh, note="the step took too long and was stopped")
    return got


def _one_mark(mesh, cad, m: Mapping, mids: Mapping[str, list[str]] | None) -> tuple[Any, dict]:
    """One mark's change on `mesh` (mm): (the new mesh, what was done {ok, kind, where, size_mm, from, region (the
    finished mesh's element ids redone), note}); the mesh as it was when nothing could be done."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    ask = (m.get("ask") or {})
    kind = str(ask.get("kind") or "")
    C = centres(mesh)
    centre = np.asarray(m["center_m"], dtype=float) * 1000.0 if m.get("center_m") else None
    r_mark = float(m.get("radius_m") or 0.0) * 1000.0
    info: dict = {"ok": False, "kind": kind, "ordinal": m.get("ordinal")}
    region: list[int] = []
    if m.get("picked") and mids:
        # a face part: the elements of the mid-faces the picked CAD faces lie on
        want = {str(f) for f in m.get("faces") or ()}
        on = {mid for mid, fs in mids.items() if want & set(fs)}
        region = [e for e, mid in enumerate(mesh.mid) if mid in on]
        info["where"] = "face"
        if region and centre is None:
            centre = C[region].mean(axis=0)
    if centre is None:
        info["note"] = "the mark has no place on the mesh"
        return mesh, info
    here = size_at(mesh, centre, max(r_mark, 1e-6), C)
    if not region:
        r_spot = max(r_mark, SPOT_ELEMENTS * (here or 0.0) / 2.0)
        info["where"] = "spot"
    else:
        r_spot = 0.0
    # VER-shmark7: a spot that lists a face the mid-surface has no face for (a hole's wall, collapsed to its rim) is
    # about that hole - snapped to it from further out
    wall = bool(mids) and any(str(f) not in {x for fs in (mids or {}).values() for x in fs} for f in m.get("faces") or ())
    snap = max(r_mark, 0.5 * (here or 0.0)) * (3.0 if wall else 1.0)
    hole = hole_at(mesh, centre, snap) if not region else None
    measured = here
    if kind == "quality":
        reg = region or _ball(C, centre, r_spot + 1.5 * (here or 0.0))
        reg_r = RT.grow(mesh, RT.region_from_elements(reg), 1).elements
        before = _badness(mesh, reg_r)
        lb = RT._limits(mesh)["past"]
        got, how = _quality_steps(mesh, cad, reg_r, centre, hole)
        if got is None:
            # (nothing laid there had fewer triangles and knots: the mesh kept as it was there and said - meshing the
            # whole part again would change everything else and could not promise better shapes at the mark)
            ids = sorted(reg_r)
            n_tri = sum(1 for e in ids if e >= len(mesh.quads))
            n_knot = max(0, RT._flaws_of(mesh, ids) - n_tri)
            info.update(ok=True, how="kept", unchanged=True, region=[], badness=[round(before, 2), round(before, 2)],
                        note=quality_kept_words(n_tri, n_knot, hole is not None))
            return mesh, info
        new_ids, gone = RT.changed_elements(mesh, got.mesh)
        info.update(ok=True, how=how, region=gone, badness=[round(before, 2), round(_badness(got.mesh, new_ids), 2)],
                    past=[lb, RT._limits(got.mesh)["past"]], size_mm=measured, measured_mm=measured, note=got.note,
                    laid=got.facts.get("laid") or ("rows" if how in QUALITY_ROWS else "free"))
        return got.mesh, info
    if hole is not None:
        base = float(hole["spacing_mm"])
        h, src = resolve(ask, base)
        info.update(where="hole", measured_mm=round(base, 4))
        if h is None:
            info["note"] = "no size could be read for the mark"
            return mesh, info
        # (the washer laid again at the size asked: one concentric ring by default, then graded into the panel)
        rings = int(ask.get("rings") or WASHER_RINGS)
        got = _apply(mesh, cad, "hole_size", {"hole": [int(hole["nodes"][0])], "size_mm": h, "rings": rings,
                                              "count_slack": 0.1 if src == "typed" else SHARE_SLACK})
        if got.ok:
            new_ids, gone = RT.changed_elements(mesh, got.mesh)
            info.update(ok=True, size_mm=round(h, 4), source=src, region=gone, note=got.note, rings=rings,
                        laid=got.facts.get("laid", "free"), rim=[int(hole["count"]), None],
                        grading=round(_grading(got.mesh, new_ids), 3))
            return got.mesh, info
        info["note"] = got.note
        return mesh, info
    h, src = resolve(ask, measured)
    if h is None:
        info["note"] = "no size could be read for the mark"
        return mesh, info
    info.update(measured_mm=round(float(measured or 0.0), 4), size_mm=round(h, 4), asked_mm=round(h, 4), source=src)
    last = ""
    best = None
    core = region or _ball(C, centre, r_spot)
    widen = 1.0
    reach = r_spot + 2.0 * float(here or h)
    for _ in range(3):
        if region:
            reg = region
        else:
            # (the spot's ball, and room round it for the size to change at most GROWTH a row out to the kept mesh:
            # the room set from the kept mesh's own spacing where the area ends)
            for _k in range(5):
                reg = _ball(C, centre, reach)
                loops = RT._region_boundary(mesh, reg) if reg else []
                outer = next((lp for lp in loops if lp.outer), None)
                edge = RT._loop_spacing(mesh.xyz, list(outer.nodes)) if outer is not None else float(here or h)
                # (VER-shmark5: room for a band of rows growing at most GROWTH a row, the spot laid as a grid)
                need = widen * (max(r_spot, RT.grid_core(h, measured) * h) + sum(RT._band_widths(h, edge, GROWTH))
                                + edge)
                if reach >= need:
                    break
                reach = need
        if not reg:
            break
        got = _apply(mesh, cad, "remesh_sized", {"region": reg, "size_mm": h, "growth": GROWTH,
                                                 "centre_mm": [float(x) for x in centre], "core_mm": r_spot or None})
        if not got.ok:
            last = got.note
            if "off the mid-surface" in got.note and measured and h > 1.2 * float(measured):
                # (VER-shmark5: coarser cells on a curved surface stand off it: as coarse as the curve there allows -
                # the size taken halfway back (geometric) towards what stood, the same area tried again)
                h = math.sqrt(h * float(measured))
                info.update(size_mm=round(h, 4), curve_held=True)
                continue
            widen *= 1.4
            reach *= 1.4
            continue
        new_ids, gone = RT.changed_elements(mesh, got.mesh)
        g = _grading(got.mesh, new_ids)
        laid = got.facts.get("laid", "free")
        worse = worse_why(mesh, gone, got.mesh, new_ids, laid)
        if worse:
            # (more triangles or knots than stood there, or skewed rows: the area one row wider and tried again; the
            # reason no rows fitted said with it)
            gw = got.note.split("(no grid: ", 1)[1].rstrip(")") if "(no grid: " in got.note else ""
            last = worse + (f" (no clean rows fit there: {gw})" if gw else "")
            widen *= 1.4
            reach *= 1.4
            continue
        if best is None or g < best[0]:
            best = (g, got, gone)
        if g > STEP_MAX and not region and widen < 2.5 and laid not in LAID_IN_ROWS:
            # (a 2:1 row doubles its cells by itself: an area laid in rows is held to its rows' widths instead)
            last = f"the size changed by {g:.2f} a row at the edge"
            widen *= 1.4
            reach *= 1.4
            continue
        if info.get("curve_held"):
            got.note += "; the size kept as coarse as the curve there allows (coarser would stand off the surface)"
        info.update(ok=True, region=gone, note=got.note, grading=round(g, 3), core=len(core), laid=laid)
        return got.mesh, info
    if best is not None and best[0] <= STEP_SOFT:
        # (no room to grade it gentler: the gentlest kept, its step at the edge said)
        g, got, gone = best
        info.update(ok=True, region=gone, grading=round(g, 3), core=len(core), laid=got.facts.get("laid", "free"),
                    note=got.note + f"; the size changes by up to {g:.2f} a row where it meets the kept mesh")
        return got.mesh, info
    info["note"] = last or "the area round the mark could not be redone"
    return mesh, info


def quality_kept_words(n_tri: int, n_knot: int, at_hole: bool) -> str:
    """VER-shmark6: what is said when "better quality here" changed nothing - that nothing changed, why, and what the
    user can try."""
    had = []
    if n_tri:
        had.append(f"{n_tri} triangle{'s' if n_tri != 1 else ''}")
    if n_knot:
        had.append(f"{n_knot} point{'s' if n_knot != 1 else ''} where more or fewer than four elements meet")
    tried = "rows, " + ("rings round the hole, " if at_hole else "") + "and smoothing"
    why = (f"none of the ways tried ({tried}) gave fewer than the {' and '.join(had)} there" if had else
           "the elements there are already all four-sided and regular")
    return (f"Nothing was changed at the mark: {why}. To change it, try asking for a finer size there, or mark a "
            "wider area")


#: VER-shmark5: "better quality here" - the steps tried in turn (rows first, a hole's zone, smoothing last); the first
#: that leaves fewer triangles + knots in the area it changed is kept
QUALITY_ROWS = ("rows", "strip rows", "junction rows", "hole zone")


def _quality_steps(mesh, cad, reg, centre, hole) -> tuple[Any, str]:
    """VER-shmark5: the first step that lowers triangles + knots where it changed the mesh: (its ToolResult, how it was
    laid), or (None, "") when none does."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    steps: list[tuple[str, str, dict]] = []
    ids = sorted(int(e) for e in reg)
    C = centres(mesh)
    seed = ids[int(np.argmin(np.linalg.norm(C[ids] - np.asarray(centre, dtype=float), axis=1)))]
    fs = RT.four_sided_area(mesh, cad, pick=RT.region_from_elements(ids), seed_element=seed)
    if not isinstance(fs, str):
        steps.append(("rows", "remesh_rows", {"region": fs.region, "corners": list(fs.corners)}))
    steps.append(("strip rows", "strip_rows", {"point_xyz": [float(x) for x in centre]}))
    steps.append(("junction rows", "junction_rows", {"region": ids}))
    if hole is not None:
        steps.append(("hole zone", "set_hole_rings", {"hole": [int(hole["nodes"][0])], "rings": 2}))
    steps.append(("evened out", "smooth", {"region": ids, "iterations": 10}))
    for how, name, args in steps:
        got = _apply(mesh, cad, name, args)
        if not got.ok or got.mesh is mesh:
            continue
        new_ids, gone = RT.changed_elements(mesh, got.mesh)
        if not new_ids:
            continue
        if how == "evened out":
            # (smoothing moves nodes only: kept when the shapes there come out better, no more past the limits)
            if (RT._limits(got.mesh)["past"], _badness(got.mesh, new_ids)) < (RT._limits(mesh)["past"],
                                                                               _badness(mesh, gone)):
                return got, how
            continue
        if RT._flaws_of(got.mesh, new_ids) < RT._flaws_of(mesh, gone):
            return got, how
    return None, ""


#: VER-shmark5: how a mark tool may have laid its area in rows (a hole zone, a grid with 2:1 rows, rows): its knots are
#: the layout's own (corners, 2:1 cells), so only its triangles are held to what stood there
LAID_IN_ROWS = ("zone", "rings", "grid", "rows")


def flaws_rise(before, gone, after, new_ids, laid: str = "free") -> bool:
    """VER-shmark3: whether a change leaves more triangles, or more knots (inside nodes without four elements round
    them), in the area it changed than that area had. VER-shmark5: an area laid in rows (LAID_IN_ROWS) only may not
    leave more triangles."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    if laid in LAID_IN_ROWS:
        q_a, q_b = len(after.quads), len(before.quads)
        return sum(1 for e in new_ids if e >= q_a) > sum(1 for e in gone if e >= q_b)
    return RT._flaws_of(after, new_ids) > RT._flaws_of(before, gone)


def worse_why(before, gone, after, new_ids, laid: str = "free") -> str:
    """VER-shmark3/6: why a change is not kept - more triangles or knots than the area had (flaws_rise), or, laid in
    rows, cells more skewed than the mesh allows (skew_rise); "" when it may be kept."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    if flaws_rise(before, gone, after, new_ids, laid):
        return "the change there would leave more triangles or knots than it had"
    if laid in LAID_IN_ROWS:
        return RT.skew_rise(before, gone, after, new_ids)
    return ""


#: VER-shmark7: the rings of the washer a hole asked a new size is laid with, unless the user says (his picture: one)
WASHER_RINGS = 1
#: VER-shmark7: a mark the local change could not make without making the mesh worse there
KEPT_WORDS = ("this could not be made there without making the elements worse, so the mesh there was kept exactly "
              "as it was")


def local(mesh, cad, change: Mapping, record: Mapping | None = None) -> tuple[Any, dict]:
    """VER-shmark3: every mark of the change made on the finished mesh `mesh` (mm), its mid-surface `cad`. (the new mesh,
    {"route": "local", "marks": [...], "region": the finished mesh's element ids redone}) when every mark was made;
    (None, {"route": "rebuild", "why"}) when one could not be (the caller rebuilds). Never raises."""
    try:
        mids = {str(m.get("id")): [str(f) for f in m.get("faces") or ()] for m in (record or {}).get("mids") or []}
        cur = mesh
        done = []
        region: set[int] = set()
        base = mesh
        for m in change.get("marks") or []:
            new, info = _one_mark(cur, cad, m, mids)
            if info.get("ok") and new is not cur:
                from meshpipeline.engines.gmsh import shell_region_tools as RT
                new_ids, gone = RT.changed_elements(cur, new)
                worse = worse_why(cur, gone, new, new_ids, str(info.get("laid") or "free"))
                if worse:
                    info = {**info, "ok": False, "note": worse}
            if not info.get("ok"):
                # VER-shmark7: a mark that could not be made without making the mesh worse leaves the finished mesh
                # there as it was, said - never the whole part meshed again (c05/c11: everything else moved)
                logger.info("shell mark: mark %s kept as it was (%s)", m.get("ordinal"), str(info.get("note"))[:300])
                done.append({**info, "ok": True, "kept": True, "unchanged": True, "region": [],
                             "note": KEPT_WORDS})
                continue
            if cur is not base:
                # (ids of a later mark are on the mesh after the earlier ones: told as elements of the finished mesh)
                _n, gone0 = _gone_in(base, cur, new)
                region |= set(gone0)
            else:
                region |= set(info.get("region") or [])
            done.append(info)
            cur = new
        return cur, {"route": "local", "marks": done, "region": sorted(region)}
    except Exception as exc:  # noqa: BLE001 - one bad spot never fails the run: the rebuild, said
        logger.warning("shell mark: the local change did not run (%s: %s)", type(exc).__name__, str(exc)[:300])
        return None, {"route": "rebuild", "why": "the change could not be made on the finished mesh, so the whole part "
                                                 "was meshed again"}


def _gone_in(base, before, after) -> tuple[list[int], list[int]]:
    """Elements of `base` that a step from `before` to `after` replaced."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    _new, gone_b = RT.changed_elements(before, after)
    kb = RT._elem_keys(base)
    conn = _conn(before)
    keys = {tuple(sorted(tuple(np.round(before.xyz[v], 3)) for v in conn[e])) for e in gone_b}
    return [], sorted(e for k, e in kb.items() if k in keys)


# #
# VER-shmark4: the facts of a change, measured
# #

def facts(before, after, change: Mapping | None, *, route: str, region: Iterable[int] | None = None,
          why: str = "", cad=None) -> dict:
    """The measured facts of one change run: per mark the size there before -> after (and a hole's count round), the
    elements changed outside the marked areas, the element count before -> after, the size at three other features
    before -> after, the gap of the new elements to the mid-surface, the elements past Nastran's limits before -> after,
    whether "everything else stays as it was" holds, and the count of things asked."""
    from meshpipeline.engines.gmsh import shell_region_tools as RT
    out: dict[str, Any] = {"rule": RULE_FACTS, "route": route, "why": why, "asked": asked_count(change),
                           "elements": [int(before.n_elements), int(after.n_elements)]}
    Cb, Ca = centres(before), centres(after)
    new, gone = RT.changed_elements(before, after)
    marked: set[int] = {int(e) for e in region or ()}
    rows = []
    for m in (change or {}).get("marks") or []:
        if not m.get("center_m"):
            rows.append({"ordinal": m.get("ordinal"), "kind": _kinds(m)[:1]})
            continue
        c = np.asarray(m["center_m"], dtype=float) * 1000.0
        r = max(float(m.get("radius_m") or 0.0) * 1000.0, 1e-6)
        row = {"ordinal": m.get("ordinal"), "kind": (_kinds(m) or [""])[0],
               "size_mm": [size_at(before, c, r, Cb), size_at(after, c, r, Ca)]}
        hb, ha = hole_at(before, c, r), hole_at(after, c, r)
        if hb is not None:
            row["hole_round"] = [int(hb["count"]), int(ha["count"]) if ha else None]
            # (VER-shmark8: the spacing along the hole's edge before -> after, told with the size asked)
            row["hole_mm"] = [round(float(hb["spacing_mm"]), 4), round(float(ha["spacing_mm"]), 4) if ha else None]
        if route != "local":
            marked |= set(_ball(Cb, c, r))
        rows.append(row)
    out["marks"] = rows
    outside = [e for e in gone if e not in marked]
    out["changed_outside"] = len(outside)
    out["changed"] = [len(gone), len(new)]
    out["rest_kept"] = bool(route == "local" and not outside)
    out["past"] = [RT._limits(before)["past"], RT._limits(after)["past"]]
    out["trias"] = [int(len(before.trias)), int(len(after.trias))]
    # three other features: the holes nearest the first mark that are not at a mark, their spacing before -> after
    feats = []
    first = next((np.asarray(m["center_m"], float) * 1000.0 for m in (change or {}).get("marks") or []
                  if m.get("center_m")), None)
    hs = holes(before)
    ha_all = holes(after)
    if first is not None:
        hs.sort(key=lambda h: float(np.linalg.norm(h["centre"] - first)))
    for h in hs:
        if any(m.get("center_m") and float(np.min(np.linalg.norm(
                before.xyz[h["nodes"]] - np.asarray(m["center_m"], float) * 1000.0, axis=1)))
                <= max(float(m.get("radius_m") or 0.0) * 1000.0, 1e-6) for m in (change or {}).get("marks") or []):
            continue
        twin = min(ha_all, key=lambda g: float(np.linalg.norm(g["centre"] - h["centre"])), default=None)
        if twin is not None and float(np.linalg.norm(twin["centre"] - h["centre"])) > 0.5 * h["across_mm"]:
            twin = None
        feats.append({"at_mm": [round(float(v), 1) for v in h["centre"]],
                      "spacing_mm": [round(h["spacing_mm"], 4), round(twin["spacing_mm"], 4) if twin else None],
                      "round": [h["count"], twin["count"] if twin else None]})
        if len(feats) == 3:
            break
    out["features"] = feats
    if cad is not None and new:
        conn = _conn(after)
        nodes = sorted({v for e in new for v in conn[e]})[:4000]
        P = after.xyz[nodes]
        try:
            out["gap_mm"] = round(float(np.max(np.linalg.norm(cad.project(P) - P, axis=1))), 4)
        except Exception:  # noqa: BLE001 - not measured, not said
            pass
    return out


# #
# the shell route's two calls (engines/shell_run)
# #

def with_measured(requirements: dict | None, pmesh) -> dict | None:
    """VER-shmark1: each spot of the places reading given the size measured there on the finished mesh (at_mark_mm), so
    "finer" there is a share of what stood, never of a plan's size. The requirements as they are when nothing applies."""
    places = (requirements or {}).get("places")
    if pmesh is None or not isinstance(places, Mapping) or not places.get("entries"):
        return requirements
    C = centres(pmesh)
    entries = []
    for e in places["entries"]:
        e = dict(e)
        if e.get("spot_m") and not e.get("at_mark_mm"):
            x, y, z, r = (float(v) for v in list(e["spot_m"])[:4])
            got = size_at(pmesh, [x * 1000.0, y * 1000.0, z * 1000.0], max(r * 1000.0, 1e-6), C)
            if got:
                e["at_mark_mm"] = round(float(got), 4)
        entries.append(e)
    return {**dict(requirements or {}), "places": {**dict(places), "entries": entries}}


def prepare(ws, out, record: Mapping | None, requirements: dict | None, target: dict | None) -> dict:
    """VER-shmark1..3, before the shell is meshed: for a change asked by marks on a finished shell, the local route's
    mesh when it is for this change and holds ({"mesh", "applied"}), else the requirements the rebuild meshes with (the
    finished run's plan kept, each spot's measured size). Always {"requirements", "target", "change", "parent",
    "local"}; a run that is no such change comes back as it was. Never raises."""
    got: dict[str, Any] = {"requirements": requirements, "target": target, "change": None, "parent": None,
                           "local": None}
    try:
        change = marks_in(ws)
        if not change:
            return got
        got["change"] = change
        pdir = parent_dir(ws, str(change.get("job") or ""))
        pmesh = parent_mesh(pdir)
        got["parent"] = pmesh
        parts = len((record or {}).get("bodies") or []) or 1
        kept = str(change.get("mode") or "").strip().lower()
        why = local_reasons(change, mode=kept if kept in ("off", "on") else mode(), parts=parts,
                            parent=pmesh is not None)
        if not why:
            from meshpipeline.engines.gmsh import shell_region_tools as RT
            brep = Path(out) / "midsurface.brep"
            cad = RT.MidSurface(brep) if brep.exists() else None
            new, info = local(pmesh, cad, change, record)
            got["local"] = info
            if new is not None:
                got.update(mesh=new, applied={"quality": {}, "mark_local": {k: v for k, v in info.items()
                                                                              if k != "region"}}, cad=cad)
                return got
            why = str(info.get("why") or "")
        got["why"] = why
        kept = plan_rows(_parent_applied(pdir))
        req = dict(requirements or {})
        if kept:
            # VER-shmark2: the finished run's plan as built (its count already in it: not counted again)
            req["parent_plan"] = kept
            got["target"] = None if not target or target.get("unread") or target.get("source") == "ai" else target
        got["requirements"] = with_measured(req, pmesh) if req else requirements
    except Exception:  # noqa: BLE001 - the rebuild, as it always was
        logger.warning("shell mark: the change was not prepared", exc_info=True)
    return got


def _parent_applied(pdir: Path | None) -> dict:
    """The finished run's shell record as built (its plan rows), from its shell_run.json ("plan_rows") or shell_quality.
    json ("faces"); {} when neither is there."""
    rec = parent_record(pdir)
    if rec.get("plan_rows"):
        return {"faces": [{"mid": r.get("mid"), **r} for r in rec["plan_rows"]]}
    try:
        got = json.loads((Path(pdir) / "shell_quality.json").read_text()) if pdir else {}
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def finish(rec: dict, mark: Mapping, mesh, applied: Mapping | None) -> None:
    """VER-shmark2/4, after the shell is meshed: the plan as built kept in the run's record (a later change keeps it),
    and for a change asked by marks the measured facts (rec["mark_change"]). Never raises."""
    try:
        rows = plan_rows(applied)
        if rows:
            rec["plan_rows"] = rows
        change, pmesh = mark.get("change"), mark.get("parent")
        if not change or pmesh is None or mesh is None:
            return
        info = mark.get("local") or {}
        local_used = mark.get("mesh") is not None
        rec["mark_change"] = facts(pmesh, mesh, change, route="local" if local_used else "rebuild",
                                   region=info.get("region") if local_used else None,
                                   why="" if local_used else str(mark.get("why") or ""), cad=mark.get("cad"))
        if local_used:
            rec["mark_change"]["marks_done"] = [{k: v for k, v in m.items() if k != "region"}
                                                for m in info.get("marks") or []]
            # VER-shmark8: each mark's row of the asks says what the local route made there, measured
            local_rows(applied, rec["mark_change"])
    except Exception:  # noqa: BLE001 - the facts are lost, never the mesh
        logger.warning("shell mark: the change's facts were not measured", exc_info=True)


#: VER-shmark8: a typed size at a mark is told met when the size measured there is within this band of it
SIZE_BAND = (0.7, 1.4)


def _mm(v: float) -> str:
    """A size as the user reads it: two significant digits (1.9, 0.98, 3, 11)."""
    return f"{float(f'{float(v):.2g}'):g}"


def local_row(m: Mapping, done: Mapping, fx: Mapping) -> dict | None:
    """VER-shmark8: what the local route made at one mark, as its row of the asks ({applied, met, delivered,
    measured, before_mm, target_mm}): the size there before -> after, a hole's edge count and rings, and whether the
    rest was kept - or the plain words of a mark kept as it was. None when there is nothing measured to say."""
    from meshpipeline.engines.mark_measure import judge
    if done.get("kept"):
        return {"applied": False, "met": None, "delivered": KEPT_WORDS, "at_spot": True}
    before, after = (list(m.get("size_mm") or []) + [None, None])[:2]
    if not done.get("ok") or not before or not after:
        return None
    kind = str(m.get("kind") or done.get("kind") or "")
    typed = float(done["size_mm"]) if kind == "size" and done.get("source") == "typed" and done.get("size_mm") else None
    hr, hm = m.get("hole_round") or [], m.get("hole_mm") or []
    hole = done.get("where") == "hole" and len(hr) == 2 and bool(hr[0]) and bool(hr[1])
    # (at a hole the size there is the spacing along its edge, the elements laid there; else the spot's own size)
    there = float(hm[1]) if hole and len(hm) == 2 and hm[1] else float(after)
    if kind == "size":
        head = f"sized there only: about {_mm(before)} mm -> {_mm(after)} mm at the mark"
        head += f" ({_mm(typed)} mm asked)" if typed else ""
        met = (SIZE_BAND[0] * typed <= there <= SIZE_BAND[1] * typed) if typed else None
    elif kind in ("finer", "coarser"):
        head = f"made {kind} there only: about {_mm(before)} mm -> {_mm(after)} mm at the mark"
        v = judge(before, after, kind)
        met = True if v == "changed" else False if v in ("not_changed", "other_way") else None
    else:
        return None
    if hole:
        n = int(done.get("rings") or WASHER_RINGS)
        each = (f", about {_mm(hm[1])} mm each (was {_mm(hm[0])} mm)" if len(hm) == 2 and hm[0] and hm[1] else "")
        head += (f"; the hole's edge laid again with {int(hr[1])} elements round it (was {int(hr[0])}){each}, "
                 f"{'one ring' if n == 1 else f'{n} rings'} of elements round it")
    out = int(fx.get("changed_outside") or 0)
    if fx.get("rest_kept"):
        total, gone = (list(fx.get("elements") or []) + [0])[0], (list(fx.get("changed") or []) + [0])[0]
        head += f"; the rest of the shell kept exactly as it was ({max(0, int(total) - int(gone)):,} elements)"
    elif out:
        head += f"; {out:,} element{'' if out == 1 else 's'} outside the mark changed too"
    return {"applied": True, "met": met, "delivered": head, "measured": float(after), "before_mm": float(before),
            "at_spot": True, **({"target_mm": typed} if typed else {})}


def local_rows(applied: Mapping | None, fx: Mapping | None) -> int:
    """VER-shmark8 (c05, 11 Dec: the local route made the hole finer, 1.9 -> 0.98 mm, the rest kept - and the row said
    "not applied - a size in one named place is not applied on this shell yet", as the shell's places step never ran):
    each mark's row of the run's asks (applied["requirements"], field "local") set to what the local route made
    there; the met / missed counts follow. How many rows were set. Never raises."""
    try:
        rep = (applied or {}).get("requirements") if isinstance(applied, Mapping) else None
        if not isinstance(rep, dict) or not fx or fx.get("route") != "local":
            return 0
        by_mark = {m.get("ordinal"): m for m in fx.get("marks") or [] if isinstance(m, Mapping)}
        done_by = {d.get("ordinal"): d for d in fx.get("marks_done") or [] if isinstance(d, Mapping)}
        n = 0
        for r in rep.get("rows") or []:
            if not isinstance(r, dict) or r.get("field") != "local" or not r.get("mark"):
                continue
            k = int(r["mark"])
            got = local_row(by_mark.get(k) or {}, done_by.get(k) or {}, fx) if k in done_by else None
            if got is None:
                continue
            for key in ("measured", "before_mm", "target_mm", "why"):
                r.pop(key, None)
            r.update(got)
            r["excess"] = 0 if r["met"] is not False else 1
            n += 1
        if n:
            rows = [r for r in rep.get("rows") or [] if isinstance(r, Mapping)]
            rep["met"] = sum(1 for r in rows if r.get("met") is True)
            rep["missed"] = sum(1 for r in rows if r.get("met") is False)
        return n
    except Exception:  # noqa: BLE001 - the row as it was, never the run
        logger.warning("shell mark: the marks' rows were not told", exc_info=True)
        return 0


def rows_with_facts(rows: list[dict], fx: Mapping | None) -> list[dict]:
    """The marks' result rows (one per mark: duplicates of a mark merged) with the measured size there before and after
    from the facts (VER-shmark4), and the status the two numbers give."""
    from meshpipeline.engines.mark_measure import judge
    by = {}
    for r in rows or []:
        k = (r.get("ordinal"), r.get("kind"))
        if k not in by:
            by[k] = dict(r)
    out = list(by.values())
    if not fx:
        return out
    seen = {r.get("ordinal") for r in out}
    done_by = {d.get("ordinal"): d for d in fx.get("marks_done") or [] if isinstance(d, Mapping)}
    for m in fx.get("marks") or []:
        before, after = (m.get("size_mm") or [None, None])[:2]
        kind = m.get("kind")
        mine = [r for r in out if r.get("ordinal") == m.get("ordinal")]
        if not mine and m.get("ordinal") not in seen:
            mine = [{"ordinal": m.get("ordinal"), "kind": "coarser" if kind == "coarser" else
                     ("quality" if kind == "quality" else "size"), "rule": RULE_FACTS}]
            out.append(mine[0])
        for r in mine:
            r["measured"] = [{"what": "element size at the mark", "before": before, "after": after, "unit": "mm"}]
            r["facts"] = {"route": fx.get("route"), "changed_outside": fx.get("changed_outside"),
                          "elements": fx.get("elements"), "rest_kept": fx.get("rest_kept"),
                          **({"hole_round": m["hole_round"]} if m.get("hole_round") else {})}
            if kind in ("finer", "coarser", "size") and before and after:
                v = judge(before, after, "coarser" if kind == "coarser" else "finer")
                if kind == "size":
                    # (a typed size measured off it stays partly: VER-shmark8 local_row)
                    v = "short" if r.get("status") == "partly" else "changed"
                r["status"] = "done" if v == "changed" else "not_done" if v == "other_way" else r.get("status", "partly")
            done = done_by.get(m.get("ordinal")) or {}
            if done.get("kept"):
                # (VER-shmark7: not made, the mesh there as it was - said once, in plain words)
                r.update(status="not_done", said=KEPT_WORDS, why=KEPT_WORDS)
            elif kind == "quality" and done.get("unchanged"):
                # (VER-shmark4: "better quality" that changed nothing is never told as done)
                r.update(status="not_done", said=str(done.get("note") or ""), why=str(done.get("note") or ""))
            elif kind == "quality" and done.get("how") == "evened out":
                # (only nodes moved: hardly visible, said as it is)
                b0, b1 = (list(done.get("badness") or []) + [None, None])[:2]
                said = ("Only smoothed: the elements there were evened out"
                        + (f" (corners {b0:.0f} -> {b1:.0f} degrees off square on average)" if b0 is not None
                           and b1 is not None else "")
                        + ", but no way tried gave fewer triangles there. To change more, try asking for a finer "
                          "size there, or mark a wider area")
                r.update(status="partly", said=said)
            elif kind in ("finer", "coarser") and r.get("status") in ("done", "partly"):
                short = short_words(kind, before, after, done.get("asked_mm") or done.get("size_mm"),
                                    bool(done.get("curve_held")), done.get("measured_mm"))
                if short:
                    r.update(status="partly", said=short)
    return out


#: VER-shmark4: a size change that reaches less than this share of the way asked (in ratio, log scale) is told as
#: partly done, with how far it got
SHORT_SHARE = 0.75


def short_words(kind: str, before: float | None, after: float | None, asked: float | None, curve: bool = False,
                base: float | None = None) -> str:
    """VER-shmark4: when a "finer" / "coarser" mark got clearly less far than asked, the plain words of how far it got
    and why ("made about 1.5 times coarser (2 asked); the area is too small for more"); "" when it got there. base: the
    size the ask was read from (a hole's spacing round its rim), else `before`."""
    if not before or not after or not asked or before <= 0 or after <= 0 or asked <= 0:
        return ""
    base = float(base) if base and float(base) > 0 else float(before)
    want, got = math.log(float(asked) / base), math.log(float(after) / float(before))
    if abs(want) < 1e-9 or got / want >= SHORT_SHARE:
        return ""
    times = math.exp(abs(got))
    why = ("the surface curves there, and coarser elements would stand off it" if curve and kind == "coarser" else
           "the area is too small for more")
    return (f"made about {times:.1f} times {kind} ({math.exp(abs(want)):.1f} times asked); {why}")


__all__ = ["BIT_FINER", "COARSER", "FINER", "GROWTH", "MARKS_FILE", "RULE_AT_MARK", "RULE_FACTS", "RULE_KEEP",
           "RULE_LOCAL", "asked_count", "facts", "fetch_parent", "finish", "hole_at", "holes", "keep_rows", "local",
           "local_reasons", "local_row", "local_rows", "marks_in", "mode", "parent_dir", "parent_mesh", "parent_record", "plan_rows",
           "prepare", "promise_rest_kept", "resolve", "rows_with_facts", "size_at", "with_measured", "write_marks"]
