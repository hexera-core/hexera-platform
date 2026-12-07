# Responsibility: No test module defines the same test name twice, because pytest would silently run only the last one.
"""A test defined twice is a test that does not run.

Python binds the second `def` over the first, so pytest collects ONE function under that name and
the earlier body never executes. Nothing fails, the count drops by one, and the assertion that
stopped running is the one nobody notices.

WHY THIS FILE EXISTS, SPECIFICALLY. ruff's F811 catches that as a side effect of catching
redefinition in general. Four files under tests/unit/engines/ import a fixture from a sibling test
module - `engine` from test_an_unmeasured_cell_is_not_a_verdict_and_a_fail_is_not_an_exit_0, `case`
from test_conjugate_row - and every test that takes it as a parameter reads to ruff as a
redefinition of that import. Those 46 findings carry `# noqa: F811` on the def line, which is the
convention two other files in that directory already used.

The catch is that on a single-line signature BOTH findings anchor on the same physical line: the
fixture-parameter one, and the one a real duplicate `def test_x` would raise. A per-line noqa
suppresses both. So the part of F811 worth keeping is re-asserted here, repository-wide and
narrowed to the thing that actually matters, which costs nothing and does not depend on any
file's noqa.

It reads the source rather than pytest's collection on purpose: by the time pytest sees the module
the duplicate is already collapsed to one function, so collection cannot report it.
"""
from __future__ import annotations

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parents[2]


def _dupes(names: list[str]) -> list[str]:
    seen: set[str] = set()
    out: set[str] = set()
    for n in names:
        if n in seen:
            out.add(n)
        seen.add(n)
    return sorted(out)


def _module_and_class_tests(tree: ast.Module) -> tuple[list[str], dict[str, list[str]]]:
    """Top-level `def test_*` names in source order, and the same per class body."""
    top = [n.name for n in tree.body
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")]
    per_class = {}
    for n in tree.body:
        if isinstance(n, ast.ClassDef):
            per_class[n.name] = [
                m.name for m in n.body
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name.startswith("test_")]
    return top, per_class


def test_no_test_module_defines_the_same_test_twice():
    offenders, checked = [], 0
    for py in sorted(TESTS.rglob("test_*.py")):
        try:
            tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError as exc:            # a module that cannot parse is a different failure
            offenders.append(f"{py.relative_to(TESTS).as_posix()}: does not parse ({exc})")
            continue
        checked += 1
        rel = py.relative_to(TESTS).as_posix()
        top, per_class = _module_and_class_tests(tree)
        for name in _dupes(top):
            offenders.append(f"{rel}: {name} defined twice at module level")
        for cls, names in sorted(per_class.items()):
            for name in _dupes(names):
                offenders.append(f"{rel}: {cls}.{name} defined twice")

    # The sweep must have actually swept. A path mistake here would make this pass vacuously, which
    # is the failure mode the guard is least able to notice about itself.
    assert checked > 500, f"only {checked} test modules parsed - is TESTS pointing at tests/?"
    assert not offenders, (
        "a test name is defined twice, so only the LAST body runs and the first silently stopped "
        "reporting:\n  " + "\n  ".join(offenders))
