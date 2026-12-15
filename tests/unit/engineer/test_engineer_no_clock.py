# Responsibility: No clock on the engineer's builds (Areen, 14 Dec: big meshes can take hours): a build that keeps
# making progress - new lines in its log, or new or growing files in its folder - is never cut off, however long it
# runs; one that shows no progress for the stall window is stopped and comes back as a failed build. No turn or build
# has a time limit left.
# Boundaries: real child processes with a stall window of about a second; no mesher.
# Collaborates with: meshpipeline.engineer.routes.base, meshpipeline.engineer.session.
from __future__ import annotations

import dataclasses
import inspect
import sys
import textwrap

from meshpipeline.engineer.routes import base as B


def _child(tmp_path, code: str):
    script = tmp_path / "child.py"
    script.write_text(textwrap.dedent(code), encoding="utf-8")
    return [sys.executable, str(script)]


def test_a_slow_build_that_keeps_writing_its_log_is_never_cut_off(tmp_path):
    # four times the stall window in all, a line every 0.3 s
    argv = _child(tmp_path, """
        import sys, time
        for i in range(14):
            print("step", i, flush=True)
            time.sleep(0.3)
        print("done", flush=True)
    """)
    code, seconds, tail = B.run_watched(argv, log=tmp_path / "build.log", stall_s=1.0, poll_s=0.1)
    assert code == 0 and seconds > 4.0 and tail.endswith("done")


def test_a_slow_build_that_only_writes_files_is_never_cut_off(tmp_path):
    # silent log, but its folder grows: that is progress too (a mesher writing its output)
    out = tmp_path / "out"
    argv = _child(tmp_path, f"""
        import time, pathlib
        out = pathlib.Path({str(out)!r}); out.mkdir(exist_ok=True)
        for i in range(14):
            (out / f"part{{i}}.bin").write_bytes(b"x" * (i + 1))
            time.sleep(0.3)
    """)
    code, seconds, _tail = B.run_watched(argv, log=tmp_path / "build.log", stall_s=1.0, watch=out, poll_s=0.1)
    assert code == 0 and seconds > 4.0


def test_a_silent_build_is_stopped_as_stalled(tmp_path):
    argv = _child(tmp_path, """
        import time
        print("started", flush=True)
        time.sleep(60)
    """)
    code, seconds, tail = B.run_watched(argv, log=tmp_path / "build.log", stall_s=1.0, poll_s=0.1)
    assert code == B.STALLED and seconds < 20 and "started" in tail


def test_a_build_that_stalls_after_progress_is_stopped_from_its_last_progress(tmp_path):
    argv = _child(tmp_path, """
        import time
        for i in range(6):
            print("step", i, flush=True)
            time.sleep(0.3)
        time.sleep(60)
    """)
    code, seconds, tail = B.run_watched(argv, log=tmp_path / "build.log", stall_s=1.0, poll_s=0.1)
    assert code == B.STALLED and 2.0 < seconds < 20 and "step 5" in tail


def test_a_stalled_build_comes_back_failed_with_the_reason(tmp_path, monkeypatch):
    from meshpipeline.engineer.routes import gmsh_fea as GF
    monkeypatch.setattr(GF, "run_child", lambda *a, **k: (B.STALLED, 1.0, "meshing 3D..."))
    res = GF.GmshFea(tmp_path / "part.step").build(tmp_path, "b1", [], stall_s=1.0)
    assert not res.ok and "no progress" in res.error and "time" not in res.error


def test_no_turn_or_build_has_a_time_limit():
    from meshpipeline.engineer import session as S
    from meshpipeline.engineer.routes import gmsh_cfd, gmsh_fea
    caps = {f.name for f in dataclasses.fields(S.Caps)}
    assert not caps & {"time_budget_s", "build_budget_s"} and "stall_s" in caps
    # the counts stay: rebuilds, review send-backs, rounds
    assert {"rebuilds", "checker_sendbacks", "rounds"} <= caps
    assert S.Caps().stall_s == B.STALL_S == 20 * 60.0
    for route in (gmsh_fea.GmshFea, gmsh_cfd.GmshCfd):
        assert "budget_s" not in inspect.signature(route.build).parameters
