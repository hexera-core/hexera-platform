# Responsibility: Say what a shell or surface run is doing while it runs - its steps in plain words, their counts, and
# its mesh so far - and carry that to the run's live line and viewer from the worker that waits on it.
# Owns: the run's own notes (in the run's process: a step, a whole mesh made, a quality pass kept, the frame file), the
# relay that reads them while that process works (in the waiting process), and the publication of the frames.
# Boundaries: decides nothing about the mesh and never raises into it: a note that cannot be written is a line not
# said. The run's side writes two small files into its workspace (engines/mesher_stage.STAGE_FILE, PREVIEW_FILE); the
# waiting side reads them and reports through contracts/mesh_progress. A frame reaches the exchange only through
# contracts/mesh_partial's writer, under a key artifact_keys.shell_frame_key derives.
# Collaborates with: engines/shell_run, engines/surface_run, engines/mixed_run (start), engines/gmsh/shell_adapter
# (its hooks; run_following polls the relay), engines/gmsh/shell_quality_passes (each kept pass), engines/fea_driver
# (watched: the build's start in the user's words, the sink), runtime/mesh_runner (the same notes on the mesh machine).
"""WHAT THE SHELL RUN IS DOING, SEEN.

A shell run used to be one silent process: the run box sat on "Designing the mesh" for twenty minutes while the
mesher made its mid-surface, meshed the faces, tried other meshes and spent the time left on quality passes. Now:

* the run's process notes each step as it starts (engines/mesher_stage.note - the channel the hex core already uses),
  with its own numbers where it has them: "Meshing the faces" 140 of 227, "First mesh done: 9,412 elements, 96%
  quads", "Quality pass 2: worst warpage 18.2 deg, 99.6% of elements within 15 deg";
* after its first whole mesh, and after a better mesh or a kept quality pass (at most once a minute), it writes a
  frame of the mesh so far (PREVIEW_FILE) in the shape the console's mesh-so-far viewer reads;
* the process waiting on it (shell_adapter.run_following) reads both every couple of seconds (Relay) and reports them
  through contracts/mesh_progress; `watched` turns the first report into the build's start ("Meshing on this machine
  (4 cores)" and the mesher's clock), every step into a line under "Creating the mesh", and every frame into an
  object in the exchange and a pointer on the stream.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: the frame of the mesh so far, beside the run's notes
PREVIEW_FILE = "mesh_preview.json"
#: a frame at most this often (a first mesh's frame is always written)
PREVIEW_EVERY_S = 60.0
#: up to this many elements a frame carries the mesh's own elements; past it, the skin drawn coarser
PREVIEW_MAX_ELEMENTS = 120_000
#: off: no frame is written (the steps are still said)
PREVIEWS = True
#: a count inside a step is noted at most this often
NOTE_EVERY_S = 2.0
#: the relay says "still ..." after this long with no new step
BEAT_AFTER_S = 300.0

# (the run's workspace and when it started; None: not a run that notes - a lab script, a test - so nothing is written)
_HERE: dict[str, Any] = {"ws": None, "t0": None, "noted_at": 0.0}


def start(workspace) -> None:
    """This process is a shell or surface run in `workspace`: its steps are noted there from now on."""
    _HERE.update(ws=str(workspace), t0=time.time(), noted_at=0.0)


def quiet() -> None:
    """This process notes nothing (a side attempt forked from a run - its meshes are not the run's)."""
    _HERE.update(ws=None)


def active() -> bool:
    return bool(_HERE.get("ws"))


def step(key: str, words: str = "", *, n: int | None = None, of: int | None = None, unit: str = "") -> None:
    """The run starts step `key` (contracts/narration.STAGES), with its own line `words` when it has numbers to say."""
    ws = _HERE.get("ws")
    if not ws:
        return
    try:
        from meshpipeline.engines.mesher_stage import note

        note(ws, key, key, n=n, of=of, unit=unit, words=words)
        _HERE["noted_at"] = time.monotonic()
    except Exception:  # noqa: BLE001 - a line not said
        pass


def count(key: str, n: int, of: int | None = None, unit: str = "") -> None:
    """A count moving inside step `key`, noted at most every NOTE_EVERY_S (the last one always)."""
    if not _HERE.get("ws"):
        return
    if of is None or n < of:
        if time.monotonic() - float(_HERE.get("noted_at") or 0.0) < NOTE_EVERY_S:
            return
    step(key, n=n, of=of, unit=unit)


def mesh_words(mesh) -> str:
    """ "9,412 elements, 96% quads" """
    n = int(getattr(mesh, "n_elements", 0) or 0)
    quads = getattr(mesh, "quads", None)
    q = 0 if quads is None else len(quads)
    if not n:
        return "no elements"
    if not q:
        return f"{n:,} elements, all triangles"
    return f"{n:,} elements, {math.floor(100.0 * q / n)}% quads"


def first_mesh(mesh) -> None:
    """The shell mesh's first whole mesh is made: said, and its frame written."""
    if not _HERE.get("ws"):
        return
    try:
        step("shell_first", f"First mesh done: {mesh_words(mesh)}")
        preview(mesh, force=True)
    except Exception:  # noqa: BLE001 - a line not said
        pass


def mesh_made(mesh, number: int, *, kept: bool) -> None:
    """Whole mesh `number` (2 on) of this shell mesh is made (shell_adapter._so_far); `kept`: the best so far - said
    with its counts and its frame; else the count of meshes tried moves."""
    if not _HERE.get("ws"):
        return
    try:
        if kept:
            step("shell_better", f"Mesh {number} is the best so far: {mesh_words(mesh)}")
            preview(mesh)
        else:
            step("shell_trying", n=int(number), unit="meshes made")
    except Exception:  # noqa: BLE001 - a line not said
        pass


def stops_words(stop_monotonic: float | None) -> str:
    """When the quality passes stop, as minutes into creating the mesh: "until about 40 min into creating the mesh" (""
    when unknown). WORD-tmp3: "stops by 12 min" beside a 40 min time limit did not say what the 12 counts from."""
    t0 = _HERE.get("t0")
    if stop_monotonic is None or t0 is None:
        return ""
    at = time.time() + (float(stop_monotonic) - time.monotonic())
    return f"until about {max(1, math.ceil((at - float(t0)) / 60.0))} min into creating the mesh"


def quality_begins(stop_monotonic: float | None) -> None:
    """The time left goes to quality passes, stopping at `stop_monotonic` (time.monotonic())."""
    by = stops_words(stop_monotonic)
    step("shell_more", f"Using the time left for more quality passes ({by})" if by else "")


def _value(v: float, deg: bool, *, exact: bool = False) -> str:
    """A figure as read: degrees to a tenth (a worst of 135.04 is not "135" when the line is 135), else 3 figures;
    `exact` (a limit): as few digits as it was set with."""
    if exact:
        return f"{float(v):.4g}" + ("\N{DEGREE SIGN}" if deg else "")
    return f"{float(v):.1f}\N{DEGREE SIGN}" if deg else f"{float(v):.3g}"


def pass_words(k: int, line: dict | None, past: dict | None, elements: int) -> str:
    """One kept quality pass in plain words. `line`: the first figure still past its limit (shell_quality_passes'
    lines_in_force row: name, bound, deg, kind), `past` its summary (worst, n); None: every figure inside."""
    if line is None or past is None:
        return f"Quality pass {k}: every figure inside its limit"
    n = int(past.get("n") or 0)
    if line.get("kind") == "solver" or past.get("worst") is None:
        return f"Quality pass {k}: {n:,} element{'' if n == 1 else 's'} still past the solver's limits"
    within = 100.0 * (1.0 - n / max(int(elements), 1))
    share = f"{math.floor(within * 10) / 10:.1f}".rstrip("0").rstrip(".")
    return (f"Quality pass {k}: {line['name']} {_value(past['worst'], bool(line.get('deg')))}, {share}% of elements "
            f"within {_value(line['bound'], bool(line.get('deg')), exact=True)}")


#: a kept quality pass is said at most this often (passes on a small part come ten a second); the last is always said
PASS_EVERY_S = 10.0


def pass_line(lines: list[dict], summary: list[dict], prev: list[dict] | None, elements: int) -> int | None:
    """Which figure a kept pass is said with: the first still past its limit that reads differently from before the
    pass (`prev`), else the first still past (SHMESH-100b: a pass that changed something never reads as the last one);
    None: every figure inside."""
    past = [j for j, s in enumerate(summary) if s.get("past")]
    if prev is not None and len(prev) == len(summary):
        for j in past:
            if pass_words(0, lines[j], summary[j], elements) != pass_words(0, lines[j], prev[j], elements):
                return j
    return past[0] if past else None


def quality_pass(k: int, mesh, lines: list[dict], summary: list[dict], prev: list[dict] | None = None) -> None:
    """Quality pass `k` was kept: said with the figure it changed (pass_line; at most every PASS_EVERY_S; the one held
    back is said by quality_end), and the mesh's frame."""
    if not _HERE.get("ws"):
        return
    try:
        n_el = int(mesh.n_elements)
        at = pass_line(lines, summary, prev, n_el)
        words = pass_words(k, lines[at] if at is not None else None, summary[at] if at is not None else None, n_el)
        now = time.monotonic()
        # WORD-tmp3: a pass whose figures read as the last one said is no news (S05-02: passes 5 to 13 said the same
        # worst warpage nine times) - held, so only the last is said when the passes stop
        tail = words.partition(":")[2]
        if now - float(_HERE.get("pass_at") or -1e9) >= PASS_EVERY_S and tail != _HERE.get("pass_tail"):
            _HERE.update(pass_at=now, pass_held=None, pass_tail=tail)
            step("shell_quality", words)
        else:
            _HERE["pass_held"] = words
        preview(mesh)
    except Exception:  # noqa: BLE001 - a line not said
        pass


def quality_end() -> None:
    """The quality passes stopped: the last kept pass is said, when it was held back."""
    held = _HERE.pop("pass_held", None)
    _HERE.pop("pass_at", None)
    _HERE.pop("pass_tail", None)
    if held:
        step("shell_quality", held)


# # the frame of the mesh so far

def frame_payload(mesh) -> dict | None:
    """The mesh so far in the shape the console's mesh-so-far viewer reads (render/viewer_pack.polymesh_response,
    saying it is a partial): its own quads and triangles up to PREVIEW_MAX_ELEMENTS, else its skin drawn coarser.
    Metres, as a delivered mesh. None when there is nothing to draw."""
    import numpy as np

    from meshpipeline.render.viewer_pack import polymesh_response

    xyz = np.asarray(mesh.xyz, dtype=float).reshape(-1, 3) / 1000.0
    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    n = len(Q) + len(T)
    if not n or not len(xyz):
        return None
    if n <= PREVIEW_MAX_ELEMENTS:
        polys = np.concatenate([np.column_stack([np.full(len(Q), 4, np.int64), Q]).ravel(),
                                np.column_stack([np.full(len(T), 3, np.int64), T]).ravel()]).astype(np.uint32)
        points = xyz.astype(np.float32)
    else:
        from meshpipeline.render.skin_mesh import _weld, simplified

        tris = np.concatenate([Q[:, [0, 1, 2]], Q[:, [0, 2, 3]], T]) if len(Q) else T
        verts, faces = _weld(simplified(xyz[tris], PREVIEW_MAX_ELEMENTS))
        if not len(faces):
            return None
        polys = np.column_stack([np.full(len(faces), 3, np.int64), faces]).ravel().astype(np.uint32)
        points, n = np.asarray(verts, dtype=np.float32), len(faces)
    resp = polymesh_response([{"name": "shell", "type": "wall", "face_count": int(n), "points": points.tobytes(),
                               "polys": polys.tobytes()}], None, {}, "m")
    if not resp:
        return None
    resp.update({"is_mesh": False, "partial": True, "stage": "shell"})
    return resp


def preview(mesh, *, force: bool = False) -> bool:
    """Write the frame of `mesh` (frame_payload) for the waiting process to publish - at most every PREVIEW_EVERY_S
    across this run's processes (read from the frame file's own time), always when `force`. Never raises."""
    ws = _HERE.get("ws")
    if not (PREVIEWS and ws):
        return False
    try:
        out = Path(ws) / PREVIEW_FILE
        if not force and out.exists() and time.time() - out.stat().st_mtime < PREVIEW_EVERY_S:
            return False
        payload = frame_payload(mesh)
        if payload is None:
            return False
        part = Path(ws) / f".{PREVIEW_FILE}.{os.getpid()}"
        part.write_text(json.dumps(payload))
        os.replace(part, out)
        return True
    except Exception as exc:  # noqa: BLE001 - a frame not drawn
        logger.info("shell progress: no frame of the mesh so far (%s)", type(exc).__name__)
        return False


# # the waiting side

class Relay:
    """What a running shell or surface run in `folder` has noted, read while its process works (`poll`) and reported
    through contracts/mesh_progress, in the order it was noted: each new step (a count moving inside a step: only the
    newest of a look), a heartbeat after BEAT_AFTER_S with none, and each new frame (as {"preview_path"}). Notes left
    by an earlier run in the same folder are cleared when it is made."""

    def __init__(self, folder) -> None:
        from meshpipeline.engines.mesher_stage import STAGE_FILE, STEPS_FILE

        self.folder = Path(folder)
        for name in (STAGE_FILE, STEPS_FILE, PREVIEW_FILE):
            with contextlib.suppress(OSError):
                (self.folder / name).unlink()
        self.offset = 0
        self.moved_at = self.beat_at = time.monotonic()
        self.frame_mark: int | None = None

    def poll(self) -> None:
        """One look. Never raises."""
        try:
            from meshpipeline.contracts import mesh_progress
            from meshpipeline.engines.mesher_stage import read_steps

            now = time.monotonic()
            steps, self.offset = read_steps(self.folder, self.offset)
            for st in coalesced(steps):
                self.moved_at = now
                mesh_progress.report(st)
            if not steps and now - self.moved_at > BEAT_AFTER_S and now - self.beat_at > BEAT_AFTER_S:
                self.beat_at = now
                mesh_progress.beat()
            p = self.folder / PREVIEW_FILE
            mark = p.stat().st_mtime_ns if p.exists() else None
            if mark is not None and mark != self.frame_mark:
                self.frame_mark = mark
                mesh_progress.report({"preview_path": str(p)})
        except Exception:  # noqa: BLE001 - a look that fails says nothing
            pass


def coalesced(steps: list[dict]) -> list[dict]:
    """`steps` in order, a run of counts inside one step kept as its newest only (the faces meshed, 12 then 40 then
    93 of 93, read in one look: one line, at 93)."""
    out: list[dict] = []
    for st in steps:
        same = out and (out[-1].get("key"), out[-1].get("words")) == (st.get("key"), st.get("words"))
        if same and st.get("n") is not None and out[-1].get("n") is not None:
            out[-1] = st
        else:
            out.append(st)
    return out


def run_id(job_id: str, workspace) -> str:
    """The 64-hex id a run's frames are kept under (artifact_keys.shell_frame_key): the job and its attempt's
    workspace, so a later attempt never writes over an earlier one's frames."""
    return hashlib.sha256(f"shell-frames:{job_id}:{Path(str(workspace)).resolve()}".encode()).hexdigest()


def machine_words() -> str:
    """Where a shell run on this machine meshes, in the user's words."""
    n = os.cpu_count() or 1
    return f"Meshing on this machine ({n} core{'' if n == 1 else 's'})"


@contextlib.asynccontextmanager
async def watched(workspace, publish, *, job_id: str, budget_s: float, engine: str = "gmsh",
                  machine: str | None = None):
    """THE SHELL RUN, SEEN. Inside this block, a shell or surface run started through shell_adapter.run_following (or
    the mesh machine's beacon) reports to the run's stream: its first note starts the build - the machine line
    (`machine`, else machine_words) and the mesher's clock (`budget_s`), which is when "Designing the mesh" ends and
    "Creating the mesh" starts - every step is a line under it (contracts/mesh_progress.publishing_sink, in
    contracts/narration's words or the step's own), and every frame is stored in the exchange (one live at a time)
    and pointed to. A run that notes nothing (a file that is not a surface after all) says nothing. With no publisher
    the block is only the block."""
    import asyncio

    from meshpipeline.artifact_keys import SHELL_FRAMES_MAX, shell_frame_key
    from meshpipeline.contracts import mesh_partial, mesh_progress
    from meshpipeline.contracts import narration as N

    if publish is None or getattr(publish, "amesh_stage", None) is None:
        yield
        return
    loop = asyncio.get_running_loop()
    prefix = mesh_progress.stage_op_prefix(workspace, 0) + ":shell"
    inner = mesh_progress.publishing_sink(publish, loop, op_prefix=prefix)
    rid = run_id(job_id, workspace)
    state: dict[str, Any] = {"begun": False, "frame": 0, "keys": []}

    async def _begin() -> None:
        await N.astep(publish, "machine", machine or machine_words(), op_id=f"{prefix}:machine")
        meshing = getattr(publish, "ameshing", None)
        if meshing is not None:
            await meshing(engine, int(budget_s), None, op_id=f"{prefix}:meshing")

    def _frame(path: str) -> None:
        if state["frame"] >= SHELL_FRAMES_MAX:
            return
        data = Path(path).read_bytes()
        state["frame"] += 1
        key = shell_frame_key(rid, state["frame"])
        if not mesh_partial.write_frame(key, data):
            return
        old, state["keys"] = state["keys"], [key]
        inner({"partial_key": key, "partial_stage": "shell"})
        for k in old:
            # (the newest frame is the one the viewer asks for: the one before it is no one's now)
            with contextlib.suppress(Exception):
                mesh_partial.drop_frame(k)

    def sink(stage: dict) -> None:
        if not state["begun"] and not stage.get("beat"):
            state["begun"] = True
            try:
                asyncio.run_coroutine_threadsafe(_begin(), loop).result(timeout=30)
            except Exception as exc:  # noqa: BLE001 - the steps are said all the same
                logger.info("shell progress: the build's start was not said (%s)", type(exc).__name__)
        if stage.get("preview_path"):
            try:
                _frame(str(stage["preview_path"]))
            except Exception as exc:  # noqa: BLE001 - a frame not shown
                logger.info("shell progress: a frame was not published (%s)", type(exc).__name__)
            return
        inner(stage)

    # the run's last steps are said before its mesh is (contracts/mesh_progress.settle)
    sink.settle = inner.settle      # type: ignore[attr-defined]
    try:
        with mesh_progress.relaying(sink):
            yield
    finally:
        for k in state["keys"]:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(mesh_partial.drop_frame, k)


__all__ = ["BEAT_AFTER_S", "PASS_EVERY_S", "PREVIEWS", "PREVIEW_EVERY_S", "PREVIEW_FILE", "PREVIEW_MAX_ELEMENTS", "Relay",
           "active", "coalesced", "count", "first_mesh", "frame_payload", "machine_words", "mesh_made", "mesh_words",
           "pass_words", "preview", "quality_begins", "quality_end", "quality_pass", "quiet", "run_id", "start", "step",
           "stops_words", "watched"]
