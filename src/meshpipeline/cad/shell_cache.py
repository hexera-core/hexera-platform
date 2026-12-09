# Responsibility: Never extract the same mid-surface twice: a finished extraction (shell.json + midsurface.brep) is kept
# under a key made of the part's GEOMETRY (the shape as read, not the file's bytes), the extraction's settings and the
# code that made it; the shell check on the stage, the run and a rerun of the same part reuse it.
# Boundaries: geometry and files only, no object store (the run seeds it from the stage's stored copy:
# engines/fea_driver). A result a clock changed (the work budget, a time limit) is never kept - it depends on the
# machine. A cache that cannot be read or written is a miss, never the run's end.
# Collaborates with: cad/midsurface.py (extract_path), cad/shell_preview.py (the stage's check),
# engines/fea_driver.py (seeds the run from the stage), application/shell_check.py (stores the key beside the check).
"""THE SHELL CACHE.

    <HEXERA_SHELL_CACHE or ~/.cache/hexera/shell>/<key>/{shell.json, midsurface.brep}

key = sha256 of {the geometry digest (the read shape's binary BRep), mm per unit, budget, plates, slivers, the record
VERSION, the code (every cad/*.py)}. Any change to the cad code is a new key: a result is only reused under the code
that made it. KEEP_ENTRIES newest kept.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

CACHE_ENV = "HEXERA_SHELL_CACHE"
#: the entries kept (the newest used); an entry is about the size of the part's mid-surface BRep
KEEP_ENTRIES = 48
RECORD_FILE = "shell.json"
SURFACE_FILE = "midsurface.brep"
#: written beside an extraction's outputs (the stage's check stores it, the run seeds from it)
KEY_FILE = "cache_key.txt"
#: the folder in a run's workspace the stage's extraction is copied into (engines/fea_driver.fetch_kept_shell)
SEED_FOLDER = "_shell_seed"
#: the record says it was reused (its "seconds" are the first extraction's)
REUSED_KEY = "reused"

_CODE: list[str] = []


#: CACHE_ENV set to this: no cache (nothing reused, nothing kept) - the unit tests' setting
OFF = "off"


def cache_dir() -> Path | None:
    """The cache folder (CACHE_ENV, else ~/.cache/hexera/shell); None when the cache is off."""
    got = os.environ.get(CACHE_ENV, "").strip()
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


def lookup(key: str, out_dir: Path | str | None = None) -> tuple[dict, Path] | None:
    """(the kept record, its midsurface.brep) for `key`, or None. With `out_dir`, both are copied there too."""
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


def remember(key: str, record_path: Path | str, surface_path: Path | str) -> bool:
    """Keep an extraction's two files under `key` (written whole, then moved in place). Never raises."""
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


def _trim(root: Path) -> None:
    entries = sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    for p in entries[KEEP_ENTRIES:]:
        shutil.rmtree(p, ignore_errors=True)
