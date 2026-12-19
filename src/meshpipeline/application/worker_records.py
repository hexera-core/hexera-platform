# Responsibility: A STUDY WORKER'S WHOLE RECORD, FOR ITS LEAD (Areen, 18 Dec: "Opus sees everything the moment it
#   exists"): what one worker of a family or study measured, every bad spot it found, every try with what it fixed and
#   what it left, its reports, every look it took and every picture it drew - kept under the study build beside its
#   mesh, listed in the lead's wake turn, and opened whole by the lead's look_worker tool whenever it wants.
# Owns: the record's shape (RECORD_FILE under studies/{study}/b{n}/), every picture of the worker kept under
#   studies/{study}/b{n}/pictures/, the lines the lead's round table shows per build (listing), and the record and
#   pictures as look_worker hands them over.
# Boundaries: facts only, from the worker engineer's own record (engineer/session.py: s.builds, s.looks, t.checks,
#   its measured numbers and its bad-spot list) and from the worker's own report_to_lead. Nothing here judges, ranks or
#   reads a word for meaning; a record that cannot be kept or read is said, never fatal to the build.
# Collaborates with: application/study_workers.py (keeps it at the end of a worker's turn), engineer/ws_tools/worker.py
#   (report_to_lead), engineer/ws_tools/worker_records.py (look_worker), application/study_lead.py (the wake table),
#   api/v1/workspace/studies.py (the picture route).
from __future__ import annotations

import base64
import json
import logging
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: the worker's whole record, beside its mesh under the study build
RECORD_FILE = "record.json"
#: the record's shape
VERSION = 1
#: what each look tool draws, in the lead's words
LOOK_WORDS = {"look_picture": "picture", "look_bad_elements": "bad-element close-up", "look_views": "views",
              "look_mesh_sizes": "sizes", "look_record": "record", "look_plan": "plan", "look_parts": "parts",
              "look_engines": "engines", "review": "the review's views"}


def _store() -> Any:
    from meshpipeline.contracts.object_storage import get_object_store
    return get_object_store()


def _key(study_id: Any, build: int, name: str) -> str:
    from meshpipeline.application.study_workers import study_key
    return study_key(str(study_id), int(build), name)


def _url(study: Mapping[str, Any], build: int, name: str) -> str:
    from meshpipeline.application.study_workers import picture_url
    return picture_url(study, int(build), name)


# ================================================================================================ the pictures
def look_of(name: str) -> str:
    """The look id a picture file belongs to: "L5_2.png" -> "L5", "L3.png" -> "L3", "user_1_picked.png" -> ""."""
    head = Path(name).stem.split("_", 1)[0]
    return head if head[:1] == "L" and head[1:].isdigit() else ""


def _order(f: Path) -> tuple[int, int, str]:
    lid = look_of(f.name)
    rest = f.stem[len(lid):].lstrip("_") if lid else f.stem
    return (int(lid[1:]) if lid else 10 ** 6), (int(rest) if rest.isdigit() else 0), f.stem


def keep_all_pictures(here: Path, study: Mapping[str, Any], build: int,
                      looks: Mapping[str, Any] | None = None,
                      chosen: list[Any] | None = None) -> list[dict[str, Any]]:
    """EVERY PICTURE THE WORKER DREW (its folder's pictures/: each look's picture, each bad-element close-up, each
    views sheet and its single views, the views its review was shown), kept under the study build by its own file name, in look order. Each row:
    {name, url, look, tool, build (the worker's build id it shows), caption (the worker's, when it chose it), chosen,
    bytes}. A picture that cannot be kept is left out (logged)."""
    folder = here / "pictures"
    files = sorted((f for f in folder.glob("*.png") if f.is_file()), key=_order) if folder.is_dir() else []
    picked: dict[str, str] = {}
    for p in chosen or []:
        ref = str((p.get("look") or p.get("id") or p.get("name")) if isinstance(p, Mapping) else p or "").strip()
        if ref:
            picked.setdefault(ref, str(p.get("caption") or "") if isinstance(p, Mapping) else "")
    store = _store()
    out: list[dict[str, Any]] = []
    for f in files:
        name = f.name[:120]
        try:
            store.upload_file(local_path=f, object_key=_key(study["id"], build, f"pictures/{name}"),
                              content_type="image/png")
        except Exception:  # noqa: BLE001 - one picture not kept never costs the others
            logger.warning("study worker: picture %s of build #%s was not kept", name, build, exc_info=True)
            continue
        lid = look_of(name)
        look = dict((looks or {}).get(lid) or {})
        args = look.get("args") if isinstance(look.get("args"), Mapping) else {}
        if not lid and "_review_" in f.stem:
            # (the views the review was shown of a build: "b2_review_1.png", "b2_review_1_3.png")
            look, args = {"tool": "review"}, {"build": f.stem.split("_review_", 1)[0]}
        # the worker names a picture by its look id or its file name ("L5" is every picture of L5, "L5_2" just one)
        cap = next((c for ref, c in picked.items() if ref in (Path(name).stem, lid, name)), None)
        out.append({"name": name, "url": _url(study, build, name), "look": lid, "tool": str(look.get("tool") or ""),
                    "build": str(args.get("build") or ""), "caption": cap or "", "chosen": cap is not None,
                    "bytes": f.stat().st_size})
    return out


def build_pictures(kept: list[Mapping[str, Any]]) -> list[dict[str, str]]:
    """The build's own pictures (contract Build.pictures, the build card's): the ones the worker chose for the lead,
    in look order with its captions; with none chosen, its bad-element close-ups and single views."""
    chosen = [p for p in kept if p.get("chosen")]
    rows = chosen or [p for p in kept if p.get("tool") in ("look_bad_elements", "look_views")
                      and "_" in Path(str(p.get("name"))).stem]
    return [{"url": str(p["url"]), "caption": str(p.get("caption") or caption(p))[:200]} for p in rows]


def caption(p: Mapping[str, Any]) -> str:
    """A picture's words when the worker gave none: its look, what kind of look, and the build it shows."""
    what = LOOK_WORDS.get(str(p.get("tool") or ""), "picture")
    return f"{p.get('look') or ''} {what}".strip() + (f" of {p['build']}" if p.get("build") else "")


# ================================================================================================ the record
def _num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _try_row(bid: str, b: Mapping[str, Any], delivered: str | None) -> dict[str, Any]:
    n = b.get("numbers") or {}
    q = n.get("quality") or {}
    reworks = [{k: c.get(k) for k in ("id", "tool", "where", "args", "base") if c.get(k) not in (None, "", {})}
               for c in b.get("controls") or [] if isinstance(c, Mapping) and c.get("op") == "rework"]
    row: dict[str, Any] = {"id": bid, "kept": bid == delivered, "ok": bool(b.get("ok")),
                           "engine": b.get("engine"), "elements": n.get("elements", b.get("elements")),
                           "worst_shape": q.get("min"), "under_floor": n.get("under_floor"),
                           "note": str(b.get("note") or ""), "seconds": b.get("seconds")}
    if reworks:
        row["reworks"] = reworks
    if b.get("final_check"):
        row["product_check_misses"] = list(b["final_check"])
    if b.get("measured"):
        row["measured"] = dict(b["measured"])
    if b.get("error"):
        row["error"] = str(b["error"])[-600:]
    return {k: v for k, v in row.items() if v not in (None, "")}


def fixed_and_left(tries: list[Mapping[str, Any]]) -> tuple[list[str], list[str]]:
    """What the worker's tries changed from its first good build to the kept one, and what the kept one still misses,
    in plain lines from the numbers alone."""
    kept = next((t for t in tries if t.get("kept")), None)
    if kept is None:
        return [], (["no build was delivered"] if tries else ["nothing was built"])
    first = next((t for t in tries if t.get("ok")), kept)
    fixed = [f"local rework {r.get('id') or ''} ({r.get('tool') or 'rework'}) at "
             f"{json.dumps(r.get('where'), default=str)}".replace("  ", " ") for r in kept.get("reworks") or []]
    if first is not kept:
        for key, words in (("under_floor", "elements under the quality floor"), ("worst_shape", "worst shape"),
                           ("elements", "elements")):
            a, b = first.get(key), kept.get(key)
            if _num(a) and _num(b) and a != b:
                fixed.append(f"{words}: {a} on {first['id']} -> {b} on {kept['id']}")
    left = ["product check: " + json.dumps(m, default=str) for m in kept.get("product_check_misses") or []]
    if _num(kept.get("under_floor")) and kept["under_floor"] > 0:
        left.append(f"{kept['under_floor']} elements under the quality floor")
    return fixed, left


def record_of(session: Any, delivered: str | None, study: Mapping[str, Any], build: int,
              report: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """THE WORKER'S WHOLE RECORD from its engineer, after its turn: every try with its numbers, checks and reworks,
    the delivered build's every measured number and every bad spot (the spot list the engineer looks from, and every
    bad element in clusters), the review's verdicts, its report to the user, its report to the lead, and every look
    it took. The caller adds the pictures and the surface facts."""
    s = getattr(session, "s", None) or {}
    t = getattr(session, "t", None) or {}
    builds = s.get("builds") or {}
    tries = [_try_row(b, builds.get(b) or {}, delivered) for b in list(t.get("builds") or [])]
    rec = builds.get(str(delivered or "")) or {}
    spots: dict[str, Any] = {}
    if delivered and hasattr(session, "bad_spots"):
        try:
            spots = dict(session.bad_spots(str(delivered)) or {})
        except Exception:  # noqa: BLE001 - the record stands without them, said
            logger.warning("study worker: the bad spots of %s were not listed", delivered, exc_info=True)
            spots = {"not_listed": True}
    fixed, left = fixed_and_left(tries)
    looks = {lid: {"tool": v.get("tool"), "args": v.get("args"), "turn": v.get("turn")}
             for lid, v in (s.get("looks") or {}).items() if isinstance(v, Mapping)}
    reviews = [{k: c.get(k) for k in ("build", "verdicts", "broken", "summary", "final_check") if c.get(k)}
               for c in t.get("checks") or [] if isinstance(c, Mapping)]
    rep = dict(report or {})
    return {"v": VERSION, "study": str(study.get("id")), "build": int(build), "delivered": delivered or None,
            "engine": rec.get("engine") or s.get("engine"), "commands": rec.get("controls") or s.get("controls"),
            "numbers": rec.get("numbers") or {}, "measured": rec.get("measured") or {},
            "acceptance": t.get("lines") or [], "product_check": rec.get("final_check") or [],
            "bad_spots": spots, "tries": tries, "fixed": fixed, "left": left,
            "decisions": t.get("decisions") or [], "reviews": reviews,
            "report_to_user": str(t.get("report") or ""),
            "report_to_lead": {k: rep[k] for k in ("summary", "found", "fixed", "left", "pictures") if rep.get(k)},
            "looks": looks}


def keep_record(record: Mapping[str, Any], study: Mapping[str, Any], build: int) -> str:
    """The record kept under the study build (RECORD_FILE). '' when not kept (logged): the lead is told so."""
    key = _key(study["id"], build, RECORD_FILE)
    try:
        with tempfile.TemporaryDirectory(prefix="worker_record_") as tmp:
            path = Path(tmp) / RECORD_FILE
            path.write_text(json.dumps(record, default=str), encoding="utf-8")
            _store().upload_file(local_path=path, object_key=key, content_type="application/json")
        return key
    except Exception:  # noqa: BLE001 - the build stands; its record is said as not kept
        logger.warning("study worker: the record of build #%s was not kept", build, exc_info=True)
        return ""


def read_record(study_id: str, build: int) -> dict[str, Any] | None:
    """A study build's worker record as kept; None when there is none (a worker that never ran, or not kept)."""
    try:
        raw = _store().get_bytes(object_key=_key(study_id, build, RECORD_FILE))
        got = json.loads(bytes(raw).decode("utf-8"))
        return got if isinstance(got, dict) else None
    except Exception:  # noqa: BLE001 - not kept: said by the caller
        return None


def picture_data(study_id: str, build: int, name: str) -> str | None:
    """One kept picture as a data URL for Opus; None when it cannot be read."""
    if not name or "/" in name or "\\" in name or not name.endswith(".png"):
        return None
    try:
        raw = _store().get_bytes(object_key=_key(study_id, build, f"pictures/{name}"))
    except Exception:  # noqa: BLE001 - said by the caller
        return None
    return "data:image/png;base64," + base64.b64encode(bytes(raw)).decode("ascii")


# ================================================================================================ the lead's lines
def _short(v: Any) -> str:
    return (f"{v:.3g}" if isinstance(v, float) else str(v)) if _num(v) else str(v)


def spot_line(sp: Mapping[str, Any]) -> str:
    """One bad spot in one line: its id, kind, why, worst shape, how many elements, what it touches, where."""
    bits = [str(sp.get("id") or f"C{sp.get('spot')}"), str(sp.get("kind") or "bad elements")]
    if sp.get("why"):
        bits.append(str(sp["why"]))
    if _num(sp.get("worst_shape")):
        bits.append(f"worst shape {_short(sp['worst_shape'])}")
    if _num(sp.get("count")):
        bits.append(f"{sp['count']} elements")
    touch = [x for x in sp.get("touches") or sp.get("label") or [] if isinstance(x, str)]
    if touch:
        bits.append("at " + ", ".join(touch[:4]))
    if sp.get("at_mm"):
        bits.append("@ " + ", ".join(_short(round(float(x), 2)) for x in list(sp["at_mm"])[:3]) + " mm")
    return " · ".join(bits)


def picture_groups(pics: list[Mapping[str, Any]]) -> list[str]:
    """The pictures by the look that drew them, in order: "L2.png … L2_4.png (5: the worker's caption)", one name
    and its caption for a look of one picture. look_worker opens a whole look by its id (L2) or one picture by name."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for p in pics:
        key = str(p.get("look") or (f"review {p.get('build')}" if p.get("tool") == "review" else p.get("name")))
        groups.setdefault(key, []).append(p)
    out = []
    for ps in groups.values():
        words = ps[0].get("caption") or caption(ps[0])
        out.append(f"{ps[0]['name']} ({words})" if len(ps) == 1 else
                   f"{ps[0]['name']} … {ps[-1]['name']} ({len(ps)}: {words})")
    return out


def listing(study_id: str, build: int, row: Mapping[str, Any] | None = None) -> list[str]:
    """WHAT THE LEAD'S ROUND TABLE SAYS UNDER ONE BUILD: the worker's own words to the lead (what it found, fixed and
    left), then from its kept record every bad spot on the delivered mesh, each try, what changed, what is left, and
    every picture by name - with the one call that opens all of it. A build with no record says so."""
    rec = read_record(str(study_id), int(build))
    if rec is None:
        pics = list((row or {}).get("pictures") or [])
        return [f"no full record was kept for #{int(build)}"
                + (f"; its {len(pics)} picture(s) open with look_worker(build={int(build)})" if pics else "")]
    lines: list[str] = []
    rep = rec.get("report_to_lead") or {}
    for key in ("found", "fixed", "left"):
        said = [str(x) for x in rep.get(key) or [] if str(x).strip()]
        if said:
            lines.append(f"the worker says it {key}: " + "; ".join(said))
    sp = rec.get("bad_spots") or {}
    spots, clusters = list(sp.get("spots") or []), list(sp.get("clusters") or [])
    if spots or clusters:
        head = f"bad spots on {rec.get('delivered')}: {len(spots)} listed"
        if _num(sp.get("under_floor")):
            head += f", {sp['under_floor']} elements under the floor {_short(sp.get('floor'))}"
        lines.append(head)
        lines += ["  " + spot_line(x) for x in spots]
        if clusters:
            lines.append(f"  bad elements in {len(clusters)} cluster(s): " + " | ".join(spot_line(c) for c in clusters))
    elif rec.get("delivered"):
        lines.append(f"bad spots on {rec.get('delivered')}: none listed by its measures")
    if rec.get("tries"):
        lines.append("tries: " + " -> ".join(
            f"{t.get('id')}{' (kept)' if t.get('kept') else ''} "
            + ", ".join(f"{k.replace('_', ' ')} {_short(t[k])}" for k in ("elements", "worst_shape", "under_floor")
                        if k in t) for t in rec["tries"]))
    if rec.get("fixed"):
        lines.append("fixed: " + "; ".join(rec["fixed"]))
    if rec.get("left"):
        lines.append("left: " + "; ".join(rec["left"]))
    pics = list(rec.get("pictures") or [])
    if pics:
        lines.append(f"{len(pics)} pictures: " + ", ".join(picture_groups(pics)))
    n = len(rec.get("numbers") or {}) + len(rec.get("measured") or {}) + len(rec.get("facts") or {})
    lines.append(f"full record ({n} measured entries, {len(rec.get('looks') or {})} looks, reviews, reports): "
                 f"look_worker(build={int(build)}) opens it and any or all of its pictures")
    return lines


__all__ = ["LOOK_WORDS", "RECORD_FILE", "VERSION", "build_pictures", "caption", "fixed_and_left",
           "keep_all_pictures", "keep_record", "listing", "look_of", "picture_data", "picture_groups", "read_record",
           "record_of", "spot_line"]
