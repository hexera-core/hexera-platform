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

    # AND IT HAS TO HAVE COMPARED SOMETHING. REPO above is `parents[3]`: move this file one
    # directory in either direction and both globs resolve to nothing, both sets come out empty,
    # and the assertion below passes having read no bytes at all. Measured, with neither tree
    # present: PASSED. A single missing tree is already caught - the other tree's files all land
    # in only_in_ui/only_in_console - so this is the one blind spot, and it is the quiet kind: the
    # gate keeps reporting green for as long as it takes someone to notice it stopped looking.
    assert ui_files and console_files, (
        f"this gate compared nothing: {len(ui_files)} file(s) under {UI} and "
        f"{len(console_files)} under {CONSOLE_STATIC}. Both trees ship and both are populated, so "
        "an empty one means these paths no longer resolve to the shipped trees - this file moved, "
        "or a tree was renamed - and the byte comparison below would pass without reading anything."
    )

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


# THE GATE'S OWN TWO PROPERTIES, PINNED. Both were measured on throwaway trees when they were
# written and then not committed, which leaves the gate above as the only unguarded thing in a
# directory full of guards: a revert of `ui_files & console_files` back to `ui_files`, re-split
# across two assertions, would be caught by nothing. These run the real comparison over real files.
# The two roots are redirected with `monkeypatch.setitem(globals(), ...)` rather than through
# `sys.modules[__name__]`, which a loader that does not register the module leaves absent.


def _two_trees(root: Path) -> tuple[Path, Path]:
    ui, console = root / "ui", root / "console"
    for d in (ui, console):
        (d / "js").mkdir(parents=True)
    (ui / "js" / "shared.js").write_bytes(b"same\n")
    (console / "js" / "shared.js").write_bytes(b"same\n")
    return ui, console


def test_one_run_names_a_missing_file_and_a_byte_drift_together(tmp_path, monkeypatch):
    """ec0298ba2 added ONE file and edited THREE, and the gate named only the added one.

    The file-list check asserted first, so the byte comparison never ran; a reader who backported
    the named file alone was met by a second, different failure naming the rest. Both kinds of
    drift now have to appear in one message, which is what this holds.
    """
    ui, console = _two_trees(tmp_path)
    (ui / "js" / "only_in_ui.js").write_bytes(b"new module\n")
    (ui / "js" / "drifted.js").write_bytes(b"fixed\n")
    (console / "js" / "drifted.js").write_bytes(b"stale\n")
    monkeypatch.setitem(globals(), "UI", ui)
    monkeypatch.setitem(globals(), "CONSOLE_STATIC", console)

    try:
        test_the_console_static_copy_is_byte_identical_to_ui()
    except AssertionError as refusal:
        message = str(refusal)
    else:
        raise AssertionError(
            "the gate passed two trees that differ by a missing file AND a byte drift")

    assert "js/only_in_ui.js" in message, (
        f"the refusal did not name the file missing from the console copy: {message}")
    assert "js/drifted.js" in message, (
        "the refusal named the missing file and said nothing about the file that differs "
        f"byte-for-byte, so a reader backporting what it names is not done: {message}")


def test_the_gate_refuses_to_compare_nothing(tmp_path, monkeypatch):
    """Two empty trees are not two identical trees, and this gate used to call them that."""
    monkeypatch.setitem(globals(), "UI", tmp_path / "absent-ui")
    monkeypatch.setitem(globals(), "CONSOLE_STATIC", tmp_path / "absent-console")

    try:
        test_the_console_static_copy_is_byte_identical_to_ui()
    except AssertionError as refusal:
        assert "compared nothing" in str(refusal), str(refusal)
    else:
        raise AssertionError(
            "the gate reported the two shipped trees identical without reading one byte of either")
