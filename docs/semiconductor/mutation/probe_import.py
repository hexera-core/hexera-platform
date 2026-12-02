# A pytest plugin that answers ONE question from INSIDE the pytest process: which tree did the
# code under test actually come from. Loaded with `-p probe_import`.
#
# WHY IT EXISTS. On 2026-12-02 a regression proof ran a test file out of /tmp/mut/<name>/ with
# sys.path[0:3] pointing at the copy, and all four reintroduced defects still passed 33/33. The
# cause: tests/unit/conftest.py imports `meshpipeline` at module level, which pytest runs BEFORE
# the test file's own `sys.path.insert`, so the live tree was already in sys.modules and the test
# file's `from meshpipeline... import measure` got it straight back out of there. Printing sys.path
# proves nothing; it was right. Only an imported module's `__file__` is evidence.
#
# It checks three things and FAILS THE RUN on any of them:
#   1. every `meshpipeline.*` module in sys.modules resolves inside the copy,
#   2. the same for the devtool the `engine` fixture loads by file path - checked while the test is
#      still running, because that fixture pops it from sys.modules on teardown,
#   3. every name in MUT_REQUIRE_SEEN was observed at least once. A module that was never imported
#      cannot be the mutated copy, and a mutation nothing imported is a measurement of nothing.
#
# MUT_EXPECT_ROOT  the copy's root; every path must be under it.
# MUT_REQUIRE_SEEN comma-separated module names or prefixes that must have been loaded.
import os
import sys

import pytest

EXPECT = os.path.realpath(os.environ["MUT_EXPECT_ROOT"])
REQUIRE = [s for s in os.environ.get("MUT_REQUIRE_SEEN", "").split(",") if s]

#: The devtool is loaded by a FIXTURE (importlib.util.spec_from_file_location) under a name of its
#: own, so it is matched by prefix rather than by an import path.
_WATCH_PREFIX = "bodyfit_engine_three"

_seen: dict = {}
_printed: set = set()


def _inside(path: str) -> bool:
    return os.path.realpath(path).startswith(EXPECT + os.sep)


def _scan(when: str) -> list:
    bad = []
    for name in sorted(sys.modules):
        if not (name.split(".")[0] == "meshpipeline" or name.startswith(_WATCH_PREFIX)):
            continue
        f = getattr(sys.modules.get(name), "__file__", None)
        if f is None:
            continue
        _seen.setdefault(name, set()).add(f)
        if any(name == r or name.startswith(r) for r in REQUIRE) and name not in _printed:
            print(f"PROBE[{when}] IMPORTED {name} -> {f}", flush=True)
            _printed.add(name)
        if not _inside(f):
            bad.append(f"{name} -> {f}")
    return bad


def _assert(when: str) -> None:
    bad = _scan(when)
    assert not bad, (
        f"PROBE-FAIL at {when}: code under test was imported from OUTSIDE the mutated copy, so "
        f"this run measured the live tree and its result means nothing:\n  "
        + "\n  ".join(sorted(set(bad))) + f"\n  expected every path under {EXPECT}")


def pytest_collection_finish(session):
    print(f"PROBE[collected] expect under {EXPECT}", flush=True)
    print(f"PROBE[collected] sys.path[0:4]={sys.path[0:4]}", flush=True)
    _assert("collected")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    # AFTER the test body and BEFORE fixture teardown: the `engine` fixture pops its module out of
    # sys.modules on the way out, so a check at teardown would find nothing and say nothing.
    yield
    _assert("ran")


def pytest_sessionfinish(session, exitstatus):
    missing = [r for r in REQUIRE
               if not any(n == r or n.startswith(r) for n in _seen)]
    assert not missing, (
        f"PROBE-FAIL: {missing} was never loaded in this run, so the mutation was never "
        f"imported and the result is a measurement of nothing. Loaded: {sorted(_seen)[:8]}")
    for r in REQUIRE:
        for name, paths in sorted(_seen.items()):
            if name == r or name.startswith(r):
                print(f"PROBE[finished] {name} came from {sorted(paths)}", flush=True)
