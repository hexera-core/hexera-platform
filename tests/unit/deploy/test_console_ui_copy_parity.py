# Responsibility: Keep the two shipped copies of the browser UI - ui/ and the console's vendored
# static/ - byte-identical, so CI over one actually gates both.
# Boundaries: a read-only repository gate; it builds nothing and calls no cloud.
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).parents[3]
UI = REPO / "ui"
CONSOLE_STATIC = REPO / "apps" / "console" / "public" / "static"

# AND BYTE-IDENTITY IS NEARLY ALL THE COVERAGE THE CONSOLE TREE HAS. One behavioural gate runs
# against the console's own files - tests/ui/test_the_served_console_viewer_tells_the_same_truth,
# over its viewer.js layer panel. Everything else in tests/ui is served from `ui/` through
# STATIC_DIR, which tests/ui/conftest sets with `setdefault`, so an outer value wins. Pointing it
# straight at apps/console/public/static/ does NOT work: that tree has no index.html (the one file
# excluded below), and api/app.py's /ui route returns it, so every test errors with "File at path
# .../static/index.html does not exist." Copy the tree plus ui/index.html into a throwaway root and
# point STATIC_DIR at that, and the whole browser suite runs over the console's bytes - which is
# how ec0298ba2's five tests were measured against this tree: five failed before the backport
# below ("Failed to fetch dynamically imported module: .../shell/client_config.js") and five pass
# after. Nothing in CI does that today, so this byte check is what carries the rest.
#
# ui/index.html is the legacy server-rendered mount point; the console has its own Next.js pages
# instead and carries no counterpart. Every other file under ui/ is the same browser copy the
# console's public/static/ vendors - see design-spec decision 9: shipping the console "stops the
# drift getting worse by putting the console copy under CI", which is true only if the two trees
# are actually kept identical. They are not otherwise checked anywhere else, so this is that check.
_NO_CONSOLE_COUNTERPART = {"index.html"}


def _relative_files(base: Path) -> set[str]:
    return {str(p.relative_to(base)) for p in base.rglob("*") if p.is_file()}


def test_the_console_static_copy_is_byte_identical_to_ui():
    ui_files = _relative_files(UI) - _NO_CONSOLE_COUNTERPART
    console_files = _relative_files(CONSOLE_STATIC)

    only_in_ui = sorted(ui_files - console_files)
    only_in_console = sorted(console_files - ui_files)

    # BOTH QUESTIONS, ONE REPORT. A missing file used to end this test before the byte comparison
    # ran at all. ec0298ba2 reached only ui/, adding ONE new file (js/shell/client_config.js) and
    # EDITING three others; the gate named the new file and said nothing about the other three, so
    # a reader who backported just that one would have been met by a second, different failure
    # naming the rest. The byte check now runs over the files both trees do have, whatever the
    # lists say, and one assertion carries every kind of drift that was found.
    drifted = [
        rel for rel in sorted(ui_files & console_files)
        if (UI / rel).read_bytes() != (CONSOLE_STATIC / rel).read_bytes()
    ]

    assert not (only_in_ui or only_in_console or drifted), (
        "ui/ and apps/console/public/static/ are not the same tree - "
        f"only in ui/: {only_in_ui}; only in the console copy: {only_in_console}; "
        f"present in both but differing byte-for-byte: {drifted}. The console ships its own copy "
        "of the browser UI rather than serving ui/ directly, so a fix applied to one silently "
        "does not reach the other; backport the change into whichever tree is missing it so the "
        "two stay identical (equivalent to: diff -rq ui apps/console/public/static, ignoring "
        "ui/index.html)."
    )
