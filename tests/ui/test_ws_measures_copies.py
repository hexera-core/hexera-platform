# Responsibility: Package 07's UI files are byte-for-byte the same under ui/ and apps/console/public/static/.
# Boundaries: reads files only; it checks package 07's own folders and stylesheets, no one else's.
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).parents[2]
STATIC = REPO / "apps/console/public/static"
OWN = ["js/workspace/measures", "js/workspace/compare", "js/workspace/checks",
       "css/ws_measures.css", "css/ws_compare.css", "css/ws_checks.css"]


def _files(root: Path, rel: str):
    p = root / rel
    return sorted(q.relative_to(root).as_posix() for q in (p.rglob("*") if p.is_dir() else [p]) if q.is_file())


def test_every_file_has_an_identical_console_copy():
    for rel in OWN:
        ui, st = _files(REPO / "ui", rel), _files(STATIC, rel)
        assert ui and ui == st, f"{rel}: ui has {ui}, the console copy has {st}"
        for f in ui:
            assert (REPO / "ui" / f).read_bytes() == (STATIC / f).read_bytes(), f"{f} differs from its console copy"
