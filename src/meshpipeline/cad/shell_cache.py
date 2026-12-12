# Responsibility: Never extract the same mid-surface twice: a finished extraction (shell.json + midsurface.brep) is kept
# under a key made of the part's GEOMETRY (the shape as read, not the file's bytes), the extraction's settings and the
# code that made it; the shell check on the stage, the run and a rerun of the same part reuse it.
# Boundaries: geometry and files; the owner's kept copy goes through the object store handed in (keep_remote,
# fetch_remote: application/shell_check keeps the check's, engines/fea_driver the run's). A result a clock changed
# (the work budget, a time limit) is never kept - it depends on the machine. A cache that cannot be read or written is
# a miss, never the run's end.
# Collaborates with: cad/midsurface.py (extract_path), cad/shell_preview.py (the stage's check),
# engines/fea_driver.py (seeds the run from the stage), application/shell_check.py (stores the key beside the check).
"""THE SHELL CACHE.

    <HEXERA_SHELL_CACHE or ~/.cache/hexera/shell>/<key>/{shell.json, midsurface.brep}

key = sha256 of {the geometry digest (the read shape's binary BRep), mm per unit, budget, plates, slivers, the record
VERSION, the code (every cad/*.py)}. Any change to the cad code is a new key: a result is only reused under the code
that made it. KEEP_ENTRIES newest kept.

THE SECOND KEY (alias_key): the same with the part's FACES in place of its bytes (fingerprint: each face's kind, area
and centre, in millimetres, to a thousandth of a millimetre, in the file's order). The stage's check reads the upload;
the run reads the staged copy, put into metres and back - the same faces in the same order, the same part to a
billionth of a millimetre, but not the same bytes. A result is reused under its exact key first, then its second.

THE OWNER'S KEPT COPY (keep_remote / fetch_remote), for the check and the run on other machines:
    shell_cache/<owner>/<fingerprint>/{cache_alias.txt, <alias key>/{shell.json, midsurface.brep}}
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

from meshpipeline.settings.env import optional_env

logger = logging.getLogger(__name__)

CACHE_ENV = "HEXERA_SHELL_CACHE"
#: the entries kept (the newest used); an entry is about the size of the part's mid-surface BRep
KEEP_ENTRIES = 48
RECORD_FILE = "shell.json"
SURFACE_FILE = "midsurface.brep"
#: written beside an extraction's outputs (the stage's check stores it, the run seeds from it)
KEY_FILE = "cache_key.txt"
#: ... its second key (alias_key) and its faces' fingerprint (the owner's kept copy's folder)
ALIAS_FILE = "cache_alias.txt"
LOCATOR_FILE = "cache_locator.txt"
#: the folder in a run's workspace the kept extraction is copied into (engines/fea_driver.fetch_kept_shell)
SEED_FOLDER = "_shell_seed"
#: the owner's kept copies, in the object store
REMOTE_PREFIX = "shell_cache/"
#: the record says it was reused (its "seconds" are the first extraction's)
REUSED_KEY = "reused"

_CODE: list[str] = []


#: CACHE_ENV set to this: no cache (nothing reused, nothing kept) - the unit tests' setting
OFF = "off"


def cache_dir() -> Path | None:
    """The cache folder (CACHE_ENV, else ~/.cache/hexera/shell); None when the cache is off."""
    got = optional_env("HEXERA_SHELL_CACHE", "").strip()
    if got.lower() == OFF:
        return None
    return Path(got) if got else Path.home() / ".cache" / "hexera" / "shell"


def _code_digest() -> str:
    # every module of the cad package (the extraction and what it calls): a change to any is a new key
    if not _CODE:
        h = hashlib.sha256()
        here = Path(__file__).resolve().parent
        for p in sorted(here.glob("*.py")):
            h.update(p.name.encode())
            h.update(p.read_bytes())
        _CODE.append(h.hexdigest())
    return _CODE[0]


def geometry_digest(shape) -> str:
    """sha256 of the shape's binary BRep: the same geometry read from any file gives the same digest."""
    from OCP.BinTools import BinTools

    with tempfile.TemporaryDirectory(prefix="shell_key_") as tmp:
        path = os.path.join(tmp, "g.bin")
        BinTools.Write_s(shape, path)
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()


def cache_key(shape, *, mm_per_unit: float, budget_s: float | None = None, plates: bool = True,
              slivers: bool = True) -> str:
    from meshpipeline.cad.midsurface import VERSION

    settings = {"geometry": geometry_digest(shape), "mm": repr(round(float(mm_per_unit), 12)),
                "budget": None if budget_s is None else repr(float(budget_s)), "plates": bool(plates),
                "slivers": bool(slivers), "version": VERSION, "code": _code_digest()}
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


#: the fingerprint's grain, mm (a face's centre) and significant digits (its area)
FINGER_MM = 1e-3
FINGER_DIGITS = 7


def fingerprint(shape, mm_per_unit: float) -> str:
    """sha256 of the part's faces in order - each one's kind, area (FINGER_DIGITS) and centre (FINGER_MM), in
    millimetres - and its solids: the same part however it was written (alias_key)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    mm = float(mm_per_unit)
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    solids = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, solids)
    h = hashlib.sha256(f"{solids.Extent()}/{faces.Extent()}".encode())
    for k in range(1, faces.Extent() + 1):
        f = TopoDS.Face_s(faces.FindKey(k))
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, g)
        c = g.CentreOfMass()
        area = float(g.Mass()) * mm * mm
        row = (int(BRepAdaptor_Surface(f).GetType()), float(f"{area:.{FINGER_DIGITS}g}"),
               *(round(v * mm / FINGER_MM) for v in (c.X(), c.Y(), c.Z())))
        h.update(repr(row).encode())
    return h.hexdigest()


def alias_key(shape, *, mm_per_unit: float, budget_s: float | None = None, plates: bool = True,
              slivers: bool = True, finger: str | None = None) -> str:
    """THE SECOND KEY: cache_key with the faces' fingerprint for the geometry's bytes. `finger`: fingerprint(shape),
    when it was read already."""
    from meshpipeline.cad.midsurface import VERSION

    settings = {"faces": finger or fingerprint(shape, mm_per_unit), "mm": repr(round(float(mm_per_unit), 12)),
                "budget": None if budget_s is None else repr(float(budget_s)), "plates": bool(plates),
                "slivers": bool(slivers), "version": VERSION, "code": _code_digest(), "alias": 1}
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def keys_of(shape, **settings) -> tuple[str, str, str]:
    """(the exact key, the second key, the faces' fingerprint) of a shape read with these settings."""
    finger = fingerprint(shape, settings["mm_per_unit"])
    return cache_key(shape, **settings), alias_key(shape, finger=finger, **settings), finger


def write_keys(out_dir: Path | str, key: str, alias: str | None, finger: str | None) -> None:
    out = Path(out_dir)
    (out / KEY_FILE).write_text(key)
    if alias:
        (out / ALIAS_FILE).write_text(alias)
    if finger:
        (out / LOCATOR_FILE).write_text(finger)


def lookup(key: str, out_dir: Path | str | None = None, *, alias: str | None = None) -> tuple[dict, Path] | None:
    """(the kept record, its midsurface.brep) for `key` - else for the second key `alias` - or None. With `out_dir`,
    both are copied there too."""
    got = _lookup(key, out_dir)
    if got is None and alias:
        got = _lookup(alias, out_dir)
    return got


def _lookup(key: str, out_dir: Path | str | None = None) -> tuple[dict, Path] | None:
    root = cache_dir()
    if root is None:
        return None
    d = root / key
    try:
        record = json.loads((d / RECORD_FILE).read_text())
        brep = d / SURFACE_FILE
        if not isinstance(record, dict) or not brep.is_file():
            return None
        os.utime(d)                                     # (newest used: kept longest)
        record[REUSED_KEY] = True
        if out_dir is not None:
            out = Path(out_dir)
            out.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(brep, out / SURFACE_FILE)
            (out / RECORD_FILE).write_text(json.dumps(record, indent=1, sort_keys=True))
            (out / KEY_FILE).write_text(key)
        return record, brep
    except (OSError, ValueError) as exc:
        logger.debug("shell cache: no entry for %s (%s)", key[:12], type(exc).__name__)
        return None


def keepable(record: dict) -> bool:
    """A result the machine could not have changed: made in full (not the solid kept when the extraction failed or
    ran out of time) and no clock changed what it made."""
    if not isinstance(record, dict) or record.get(REUSED_KEY):
        return False
    if record.get("clock_limited"):
        return False
    return not any(b.get("out_of_time") for b in record.get("bodies") or [])


def remember(key: str, record_path: Path | str, surface_path: Path | str, *, alias: str | None = None) -> bool:
    """Keep an extraction's two files under `key`, and its second key `alias` (each written whole, then moved in
    place). Never raises."""
    ok = _remember(key, record_path, surface_path)
    if ok and alias and alias != key:
        _remember(alias, record_path, surface_path)
    return ok


def _remember(key: str, record_path: Path | str, surface_path: Path | str) -> bool:
    root = cache_dir()
    if root is None:
        return False
    try:
        record = json.loads(Path(record_path).read_text())
        if not keepable(record):
            return False
        root.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=".part_", dir=root))
        shutil.copyfile(record_path, tmp / RECORD_FILE)
        shutil.copyfile(surface_path, tmp / SURFACE_FILE)
        dest = root / key
        if dest.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            os.replace(tmp, dest)
        _trim(root)
        return True
    except (OSError, ValueError) as exc:
        logger.info("shell cache: not kept (%s)", type(exc).__name__)
        return False


def seed(folder: Path | str) -> bool:
    """Keep an extraction stored elsewhere (the stage's check, downloaded into `folder` with its KEY_FILE) here, so
    the run finds it. Never raises."""
    f = Path(folder)
    try:
        key = (f / KEY_FILE).read_text().strip()
    except OSError:
        return False
    if len(key) != 64 or not all(c in "0123456789abcdef" for c in key):
        return False
    root = cache_dir()
    if root is None:
        return False
    if (root / key).exists():
        return True
    return remember(key, f / RECORD_FILE, f / SURFACE_FILE)


def _hex64(v: str) -> bool:
    return len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def remote_prefix(owner: str, finger: str) -> str:
    """The owner's kept copy's folder for a part (its faces' fingerprint); "" when either is not a plain name."""
    import re

    if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,128}", str(owner or "")) or not _hex64(str(finger or "")):
        return ""
    return f"{REMOTE_PREFIX}{owner}/{finger}/"


def keep_remote(store, prefix: str, folder: Path | str) -> bool:
    """Keep an extraction made in `folder` (its own: its ALIAS_FILE written, so finished and keepable - never a
    reuse) as the owner's copy under `prefix`; each second key's files under it, the pointer last (a copy half kept is
    never fetched). Never raises."""
    out = Path(folder)
    try:
        alias = (out / ALIAS_FILE).read_text().strip()
        if not prefix or not _hex64(alias) or json.loads((out / RECORD_FILE).read_text()).get(REUSED_KEY):
            return False
        for name in (RECORD_FILE, SURFACE_FILE):
            store.upload_file(local_path=out / name, object_key=f"{prefix}{alias}/{name}")
        store.upload_file(local_path=out / ALIAS_FILE, object_key=prefix + ALIAS_FILE)
        return True
    except Exception as exc:  # noqa: BLE001 - not kept: the next one extracts it again
        logger.info("shell cache: the owner's copy was not kept (%s)", type(exc).__name__)
        return False


def fetch_remote(store, prefix: str, dest: Path | str) -> bool:
    """The owner's kept copy under `prefix` copied into `dest` (the run's SEED_FOLDER), its key last (seed passes a
    folder without one by). Never raises."""
    d = Path(dest)
    try:
        if not prefix or not store.exists(object_key=prefix + ALIAS_FILE):
            return False
        alias = store.get_bytes(object_key=prefix + ALIAS_FILE).decode().strip()
        if not _hex64(alias):
            return False
        d.mkdir(parents=True, exist_ok=True)
        for name in (RECORD_FILE, SURFACE_FILE):
            store.download_file(object_key=f"{prefix}{alias}/{name}", destination=d / name)
        (d / KEY_FILE).write_text(alias)
        return True
    except Exception as exc:  # noqa: BLE001 - none reused: extracted as before
        logger.info("shell cache: the owner's copy was not fetched (%s)", type(exc).__name__)
        return False


def _trim(root: Path) -> None:
    entries = sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    for p in entries[KEEP_ENTRIES:]:
        shutil.rmtree(p, ignore_errors=True)
