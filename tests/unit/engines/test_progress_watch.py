# Responsibility: Prove the progress watch (engines/progress_watch, WATCH-1..4) never stops a healthy slow step,
#                 stops a hung one at its window and a crawling one by its pace, stops a stuck child's whole
#                 process group, and leaves a healthy run's outputs untouched.
# Boundaries: fake clocks throughout; real child processes only for the process-group and output tests (short).
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

import pytest

from meshpipeline.engines import progress_watch as pw


class FakeClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s


# ------------------------------------------------------------------------------------------- the windows (WATCH-2)

def test_every_window_is_at_least_three_times_its_longest_healthy_quiet_and_the_floor():
    measured = {"cad_surface": 4040.0, "wrap": 1861.5, "plan": 1502.3, "fill": 707.2, "layers": 261.2,
                "check": 211.3}
    for name, quiet in measured.items():
        w = pw.STAGE_KINDS[name].window_s
        assert w >= 3 * quiet and w >= pw.FLOOR_S, name
        assert w % 60 == 0, name
    assert pw.FLOOR_S >= 900                        # never shorter than RUN-5's window
    # a kind with no evidence gets the LONGEST measured window, never a guessed shorter one
    for name in ("mesher", "volume_mesh", "shell", "thermal", "no_such_kind"):
        assert pw.kind_of(name).window_s == pw.LONGEST_WINDOW_S == pw.STAGE_KINDS["cad_surface"].window_s


def test_the_windows_come_from_one_table_and_a_fine_ticking_kind_may_go_down_to_300_s():
    for name, (quiet, fine) in pw.LONGEST_HEALTHY_QUIET_S.items():
        assert pw.STAGE_KINDS[name].window_s == pw._window(quiet, fine)
    assert pw._window(40.0, fine=True) == pw.FINE_FLOOR_S == 300.0      # 3 x 40 s = 120 s: the fine floor
    assert pw._window(40.0, fine=False) == pw.FLOOR_S                    # a coarse-ticking kind keeps 900 s
    assert pw._window(150.0, fine=True) == 480.0                         # 3 x 150 s, to the whole minute


# ------------------------------------------------------------------------------------- in-process loops (Watch)

def test_healthy_slow_loop_is_never_stopped():
    clk = FakeClock()
    w = pw.Watch("fill", clock=clk)                          # no counted plan: only the stall window judges
    gap = w.window_s - 1                                     # one token just inside every window
    for i in range(1, 200):                                  # 200 windows, about 5 days of fake time
        clk.advance(gap)
        assert w.stuck() is None
        w.tick(i * 50)
    assert w.record().facts() is None


def test_hung_loop_is_stopped_exactly_at_its_window():
    clk = FakeClock()
    w = pw.Watch("layers", clock=clk)
    w.tick(1)
    clk.advance(w.window_s - 0.001)
    assert w.stuck() is None
    clk.advance(0.002)
    assert w.stuck() is pw.Verdict.stalled
    rec = w.record()
    assert rec.why == "no_token" and rec.fired
    assert rec.sentence() == "The wall layer growth made no progress for 15 minutes, so the next approach was used."


def test_a_repeated_count_is_not_progress():
    clk = FakeClock()
    w = pw.Watch("check", clock=clk)
    assert w.tick(5)
    for _ in range(int(w.window_s // 10) + 2):
        clk.advance(10)
        assert not w.tick(5)                                 # the same count again: spinning, not moving
    assert w.stuck() is pw.Verdict.stalled


def test_crawl_is_detected_by_its_pace_and_only_after_the_long_stretch():
    clk = FakeClock()
    total = 50_000_000                                       # planned cells; slowest healthy fill: 16,262 /s
    w = pw.Watch("fill", total=total, clock=clk)
    done = 0
    fired_at = None
    for _ in range(200):
        clk.advance(60)
        done += 60 * 5                                       # 5 cells a second: tokens every minute
        w.tick(done)
        v = w.stuck()
        if v is not None:
            fired_at = clk.t - 1000.0
            assert v is pw.Verdict.crawling
            break
    assert fired_at is not None and fired_at >= pw.CRAWL_PACE_S
    rec = w.record()
    assert rec.projected_left_s > pw.CRAWL_FLOOR_S
    assert rec.sentence().startswith("The cell fill was moving so slowly that it would have needed about ")
    assert rec.facts()["rule"] == pw.CRAWL_RULE


def test_slow_but_finishing_inside_the_floor_is_not_a_crawl():
    clk = FakeClock()
    w = pw.Watch("fill", total=2_000_000, clock=clk)         # 2 M cells at 100 /s: 5.6 h, well inside 12 h
    done = 0
    while done < 2_000_000:
        clk.advance(60)
        done += 6000
        w.tick(min(done, 2_000_000))
        assert w.stuck() is None


def test_a_slow_step_within_the_multiple_of_its_plan_is_not_a_crawl():
    clk = FakeClock()
    total = 5e9                                              # a huge plan: 307,000 s at the slowest pace
    w = pw.Watch("fill", total=total, clock=clk)
    for i in range(1, 300):
        clk.advance(60)
        w.tick(i * 60 * 4000.0)                              # 4,000 /s: 14 days left, but < 20x the plan
        assert w.stuck() is None


def test_user_limit_stops_only_at_the_users_own_limit():
    clk = FakeClock()
    w = pw.Watch("volume_mesh", clock=clk, user_limit_s=3600)
    for _ in range(59):
        clk.advance(60)
        w.tick()
        assert w.stuck() is None
    clk.advance(60)
    assert w.stuck() is pw.Verdict.user_limit
    assert w.record().sentence("so the mesh made so far was kept") == (
        "The volume fill was stopped at the 60-minute limit you set, so the mesh made so far was kept.")


def test_step_stuck_carries_the_record_and_plain_words():
    clk = FakeClock()
    w = pw.Watch("wrap", clock=clk)
    clk.advance(w.window_s)
    assert w.stuck() is pw.Verdict.stalled
    err = pw.StepStuck(w.record())
    assert err.record.verdict == "stalled"
    for word in ("snappy", "gmsh", "Netgen", "HXT", "OpenCASCADE", "Traceback", "Error"):
        assert word not in str(err)


# ------------------------------------------------------------------------------------ child processes (ChildWatch)

def _append(path, text):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


def test_child_with_a_growing_log_is_never_stopped(tmp_path):
    clk = FakeClock()
    log = tmp_path / "log.mesher"
    log.write_text("")
    cw = pw.ChildWatch(None, "fill", logs=[log], clock=clk)
    gap = cw.watch.window_s - 5
    for i in range(300):
        clk.advance(gap)
        _append(log, f"Iteration {i} cells {1000 + i}\n")
        assert cw.poll() is None
    assert cw.record().facts() is None


def test_a_repeated_line_is_not_progress_but_a_new_counter_is(tmp_path):
    clk = FakeClock()
    log = tmp_path / "log"
    log.write_text("")
    cw = pw.ChildWatch(None, "check", logs=[log], clock=clk)
    _append(log, "Warning : same thing\n")
    assert cw.poll() is None
    for _ in range(8):
        clk.advance(100)
        _append(log, "Warning : same thing\n")              # the same line over and over
        assert cw.poll() is None
    clk.advance(100)
    _append(log, "Warning : same thing\n")
    assert cw.poll() is pw.Verdict.stalled                   # 900 s of the same line: the check's window
    _append(log, "Iteration 3\n")
    assert cw.poll() is pw.Verdict.stalled                   # a verdict once given stands


def test_output_files_growing_are_progress(tmp_path):
    clk = FakeClock()
    out = tmp_path / "out"
    out.mkdir()
    cw = pw.ChildWatch(None, "layers", outputs=[out], clock=clk)
    for i in range(50):
        clk.advance(cw.watch.window_s - 1)
        _append(out / "points", "x" * (i + 1))
        assert cw.poll() is None


def test_counter_against_its_total_detects_a_crawl(tmp_path):
    clk = FakeClock()
    log = tmp_path / "log"
    log.write_text("")
    cw = pw.ChildWatch(None, "fill", logs=[log], counters={"cells": r"cells (\d+)"}, total=50_000_000, clock=clk)
    v = None
    for i in range(1, 200):
        clk.advance(60)
        _append(log, f"cells {i * 300}\n")
        v = cw.poll()
        if v is not None:
            break
    assert v is pw.Verdict.crawling


def test_an_idle_quiet_child_is_stalled_sooner_but_a_busy_quiet_one_waits_its_window(tmp_path):
    clk = FakeClock()
    cpu = {"s": 10.0}
    busy = pw.ChildWatch(12345, "cad_surface", clock=clk, cpu_reader=lambda pid: cpu["s"])
    idle_cpu = pw.ChildWatch(12346, "cad_surface", clock=clk, cpu_reader=lambda pid: 10.0)
    for _ in range(int(pw.IDLE_WINDOW_S // 30) + 2):
        clk.advance(30)
        cpu["s"] += 30.0                                     # one full core, but no token
        assert busy.poll() is None
        idle_cpu.poll()
    assert idle_cpu.poll() is pw.Verdict.stalled and idle_cpu.record().why == "idle"
    # CPU is not progress: the busy one is still stopped at its own (long) window
    while busy.poll() is None:
        clk.advance(60)
        cpu["s"] += 60.0
    assert busy.record().why == "no_token"
    assert busy.record().seconds_quiet >= pw.STAGE_KINDS["cad_surface"].window_s


# --------------------------------------------------------------------------- the stuck child's process group

posix_only = pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:                                                     # a zombie is not alive
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().split(") ", 1)[1][0] != "Z"
    except OSError:
        return True


@posix_only
def test_hung_child_is_stopped_with_its_whole_process_group(tmp_path):
    clk = FakeClock()
    pidfile = tmp_path / "grandchild.pid"
    script = f"sleep 300 & echo $! > {pidfile}; echo started; wait"

    def fake_sleep(s):
        clk.advance(s if s < 5 else 120.0)                   # each look moves the fake clock 2 minutes
        time.sleep(0.01)

    started = time.monotonic()
    res = pw.run_watched(["sh", "-c", script], "check", log_path=tmp_path / "log", poll_s=5, clock=clk,
                         sleep=fake_sleep, cpu_reader=lambda pid: None)
    assert time.monotonic() - started < 30
    assert res.stopped and res.record.verdict == "stalled"
    assert res.record.stopped == "process group"
    assert res.record.seconds_quiet >= pw.STAGE_KINDS["check"].window_s
    deadline = time.monotonic() + 5
    gpid = int(pidfile.read_text().strip())
    while _alive(gpid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(gpid), "the child's own child was left running"
    facts = res.record.facts("so a coarser mesh was made")
    assert facts["words"] == "The mesh check made no progress for 16 minutes, so a coarser mesh was made."


@posix_only
def test_a_helper_the_child_started_in_its_own_session_is_stopped_too(tmp_path):
    pidfile = tmp_path / "helper.pid"
    code = ("import subprocess,sys,time\n"
            "p=subprocess.Popen(['sleep','300'], start_new_session=True)\n"
            "open(sys.argv[1],'w').write(str(p.pid))\n"
            "time.sleep(300)\n")
    proc = subprocess.Popen([sys.executable, "-c", code, str(pidfile)], **pw.new_group())
    try:
        deadline = time.monotonic() + 10
        while not (pidfile.exists() and pidfile.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        helper = int(pidfile.read_text().strip())
        assert pw.kill_group(proc, grace_s=1, sleep=time.sleep) == "process group"
        deadline = time.monotonic() + 5
        while _alive(helper) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _alive(helper), "a helper in its own session outlived the stop"
    finally:
        if proc.poll() is None:
            proc.kill()


@posix_only
def test_kill_group_never_signals_the_callers_own_group():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])   # same group as us
    try:
        assert pw.kill_group(proc, grace_s=1, sleep=time.sleep) == "process"
        assert proc.returncode == -signal.SIGTERM
    finally:
        if proc.poll() is None:
            proc.kill()


# ------------------------------------------------------------ a healthy run's outputs do not depend on the watch

def _writer(out_dir):
    code = ("import sys,hashlib\n"
            "p=sys.argv[1]\n"
            "h=hashlib.sha256()\n"
            "with open(p+'/mesh.txt','w') as f:\n"
            "    for i in range(2000):\n"
            "        line=f'cell {i} {i*i%97}\\n'; f.write(line); h.update(line.encode())\n"
            "        print('Iteration', i, flush=True) if i % 200 == 0 else None\n"
            "open(p+'/digest','w').write(h.hexdigest())\n")
    return [sys.executable, "-c", code, str(out_dir)]


@posix_only
def test_healthy_outputs_are_the_same_with_and_without_the_watch(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    subprocess.run(_writer(plain), check=True, stdout=subprocess.DEVNULL)
    outs = []
    for speed in (0.001, 100.0):                             # two very different (fake) machine speeds
        d = tmp_path / f"watched_{speed}"
        d.mkdir()
        clk = FakeClock()
        res = pw.run_watched(_writer(d), "volume_mesh", log_path=tmp_path / f"log_{speed}", outputs=[d],
                             poll_s=0.01, clock=clk, sleep=lambda s, c=clk, k=speed: (c.advance(k), time.sleep(s)))
        assert res.returncode == 0 and not res.stopped
        assert res.record.facts() is None and res.record.sentence() == ""
        outs.append(((d / "mesh.txt").read_bytes(), (d / "digest").read_text()))
    assert outs[0] == outs[1] == ((plain / "mesh.txt").read_bytes(), (plain / "digest").read_text())
