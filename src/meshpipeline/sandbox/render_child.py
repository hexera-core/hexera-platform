# Responsibility: Run the review's native rendering (VTK, EGL, gmsh) in a child process of its own, so a crash or a hang there costs the review and never the run.
# Owns: the child process, the request/answer protocol between it and the worker, the time limit on each call, and turning the child's death or silence into an ordinary render failure that names the signal.
# Boundaries: it runs whatever renderer session the review session hands it and decides nothing about the review; confinement, limits and evidence validation stay in sandbox/review_session.py.
# Collaborates with: sandbox/review_session.py (opens the session through it), agents/reviewer/render_runtime.py (runs the CAD comparison views through it).
"""THE RENDERER RUNS BESIDE THE WORKER, NOT IN IT.

dev, 3 Dec, an internal-flow tee on the body-fitted route: 262k cells, every measured gate passed,
and the review's renderer died inside native VTK/EGL code - `signal 11 (SIGSEGV)`. The renderer ran on
a thread of the worker process, so the segfault took the whole worker with it: the run vanished
mid-review, its lease ran out forty minutes later, and the job was meshed again from scratch. The same
renderer drew the same mesh fine on the retry: the crash is intermittent and native, so no Python
guard can catch it. Only a process boundary can.

So the renderer session lives in a child process. The worker sends it one request at a time (open the
session, read the scene, take a view, close) and waits for the answer, for no longer than the call's
time limit. A child that dies - a segfault, the kernel's OOM killer, anything - closes its end of the
pipe, and the worker sees that at once: the call raises ReviewRenderError(RENDERER_UNAVAILABLE) naming
the signal, the same failure an exception in the renderer always raised. A child that does not answer
within the limit is killed and reported the same way. The review then takes its render-failure path
(agents/reviewer/visual._render_failure_result) and the mesh the gates passed is delivered.

Everything the protocol carries is the review's own typed data (RenderContext, ResolvedArtifact,
EvidenceItem, SceneContext, ...), pickled between two processes running the same build. Images are
files in the job workspace, as before. The child's stdout is pointed at its stderr, so a native
library that prints can never corrupt the protocol, and its log lines reach the worker's log.
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
from multiprocessing.connection import Connection
from typing import Any, NoReturn

from meshpipeline.contracts.review_evidence import ReviewEvidenceFailure, ReviewRenderError

logger = logging.getLogger("meshpipeline.sandbox.render_child")

#: Off in the unit tier, whose fakes are patched into the worker's own process and would never reach
#: a child (tests/unit/conftest.py); the child's own tests turn it on.
ENABLED = True
#: The longest the opening may take: the child starts, imports the renderer and loads the mesh.
OPEN_LIMIT_S = 900.0
#: The longest any one later call may take - a view of the biggest mesh is seconds; a call past this
#: is a renderer that is stuck, and it is stopped.
CALL_LIMIT_S = 300.0
#: The longest the child is given to close its session before it is killed.
CLOSE_LIMIT_S = 30.0

#: The session methods the worker may call in the child (the ReviewRenderSession protocol).
SESSION_CALLS = frozenset({"capabilities", "scene_context", "opening_evidence", "execute"})


class RenderChildError(RuntimeError):
    """An ordinary exception the renderer raised in the child, carried back by name and message.
    The review's fault wrapper (render_runtime._renderer_faults) treats it as any renderer fault."""


def exit_words(code: int | None) -> str:
    """How a child ended, in words a log reader knows: "signal 11 (SIGSEGV)", "exit code 1"."""
    if code is None:
        return "still running"
    if code < 0:
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = "unknown signal"
        return f"signal {-code} ({name})"
    return f"exit code {code}"


class ChildRenderSession:
    """The worker's handle on a renderer session living in a child process. It has the session's own
    methods (capabilities, scene_context, opening_evidence, execute, close) and `call` for one native
    function (the CAD comparison views). Every method blocks until the child answers - it is called
    on the renderer's lane thread, never the event loop."""

    def __init__(self, proc: subprocess.Popen, send: Connection, recv: Connection, *,
                 call_limit_s: float = CALL_LIMIT_S) -> None:
        self._proc = proc
        self._send = send
        self._recv = recv
        self._call_limit_s = float(call_limit_s)
        self._dead: str = ""
        self._lock = threading.Lock()

    @classmethod
    def start(cls, renderer: Any, context: Any, artifacts: Any, *,
              open_limit_s: float | None = None, call_limit_s: float | None = None,
              env: dict[str, str] | None = None) -> ChildRenderSession:
        """Start the child and open the renderer session in it. Raises ReviewRenderError when the
        child cannot start, dies or does not answer; the renderer's own exception otherwise."""
        req_r, req_w = os.pipe()
        resp_r, resp_w = os.pipe()
        try:
            proc = subprocess.Popen(
                [sys.executable, "-m", "meshpipeline.sandbox.render_child", str(req_r), str(resp_w)],
                stdin=subprocess.DEVNULL, pass_fds=(req_r, resp_w), close_fds=True,
                env=env if env is not None else None)
        except OSError as exc:
            for fd in (req_r, req_w, resp_r, resp_w):
                os.close(fd)
            raise ReviewRenderError(ReviewEvidenceFailure.RENDERER_UNAVAILABLE,
                                    f"the renderer process could not start: {exc}") from exc
        os.close(req_r)
        os.close(resp_w)
        session = cls(proc, Connection(req_w, readable=False), Connection(resp_r, writable=False),
                      call_limit_s=CALL_LIMIT_S if call_limit_s is None else call_limit_s)
        try:
            # the worker's import path, so the child loads exactly the code the worker runs
            session._ask(("path", list(sys.path)), CLOSE_LIMIT_S)
            session._ask(("open", renderer, context, artifacts),
                         OPEN_LIMIT_S if open_limit_s is None else open_limit_s)
        except BaseException:
            session._stop()
            raise
        logger.info("render child: renderer session open in process %d", proc.pid)
        return session

    @property
    def pid(self) -> int:
        return self._proc.pid

    # the ReviewRenderSession protocol
    def capabilities(self):
        return self._ask(("capabilities", ()), self._call_limit_s)

    def scene_context(self):
        return self._ask(("scene_context", ()), self._call_limit_s)

    def opening_evidence(self):
        return self._ask(("opening_evidence", ()), self._call_limit_s)

    def execute(self, command):
        return self._ask(("execute", (command,)), self._call_limit_s)

    def call(self, fn, *args, limit_s: float | None = None):
        """Run one picklable native function in the child (the CAD comparison views)."""
        return self._ask(("call", fn, args), OPEN_LIMIT_S if limit_s is None else limit_s)

    def close(self) -> None:
        try:
            if not self._dead:
                self._ask(("close",), CLOSE_LIMIT_S)
        except Exception:  # noqa: BLE001 - the child is stopped below either way
            logger.warning("render child: the renderer session did not close cleanly", exc_info=True)
        finally:
            self._stop()

    # the protocol
    def _ask(self, request: tuple, limit_s: float) -> Any:
        with self._lock:
            if self._dead:
                raise ReviewRenderError(ReviewEvidenceFailure.RENDERER_UNAVAILABLE, self._dead)
            what = str(request[0])
            try:
                self._send.send(request)
            except (BrokenPipeError, EOFError, OSError):
                self._died(what)
            if not self._recv.poll(limit_s):
                self._dead = (f"the renderer did not answer '{what}' within {limit_s:.0f} s and was "
                              "stopped")
                self._stop()
                logger.error("render child: %s", self._dead)
                raise ReviewRenderError(ReviewEvidenceFailure.RENDERER_UNAVAILABLE, self._dead)
            try:
                kind, payload = self._recv.recv()
            except (EOFError, OSError):
                self._died(what)
        if kind == "ok":
            return payload
        if kind == "render_error":
            category, detail = payload
            raise ReviewRenderError(ReviewEvidenceFailure(category), detail)
        raise RenderChildError(str(payload))

    def _died(self, what: str) -> NoReturn:
        try:
            code = self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            code = self._proc.wait(timeout=10)
        self._dead = f"the renderer process stopped during '{what}' ({exit_words(code)})"
        logger.error("render child: %s", self._dead)
        self._stop()
        raise ReviewRenderError(ReviewEvidenceFailure.RENDERER_UNAVAILABLE, self._dead)

    def _stop(self) -> None:
        if not self._dead:
            self._dead = "the renderer session is closed"
        for conn in (self._send, self._recv):
            try:
                conn.close()
            except OSError:
                pass
        if self._proc.poll() is None:
            self._proc.kill()
        try:
            self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            logger.warning("render child: process %d did not exit after a kill", self._proc.pid)


def open_in_child(renderer: Any, context: Any, artifacts: Any) -> ChildRenderSession:
    """`renderer.open(context, artifacts)`, in a child process (the review session's opener)."""
    return ChildRenderSession.start(renderer, context, artifacts)


# #
# the child
# #

def _describe(exc: BaseException) -> tuple[str, Any]:
    if isinstance(exc, ReviewRenderError):
        return "render_error", (exc.category.value, exc.detail)
    return "error", f"{type(exc).__name__}: {exc}"


def serve(recv: Connection, send: Connection) -> None:
    """Answer the worker's requests until it closes the session or goes away."""
    session: Any = None
    while True:
        try:
            request = recv.recv()
        except (EOFError, OSError):
            break                                  # the worker is gone, or done with us
        op = request[0]
        try:
            if op == "path":
                sys.path[:] = [p for p in request[1] if isinstance(p, str)]
                result = None
            elif op == "open":
                _renderer, context, artifacts = request[1:]
                session = _renderer.open(context, artifacts)
                result = None
            elif op == "call":
                fn, args = request[1], request[2]
                result = fn(*args)
            elif op == "close":
                if session is not None:
                    session.close()
                send.send(("ok", None))
                break
            elif op in SESSION_CALLS and session is not None:
                result = getattr(session, op)(*request[1])
            else:
                raise RuntimeError(f"unknown renderer request {op!r}")
            send.send(("ok", result))
        except Exception as exc:  # noqa: BLE001 - every fault goes back to the worker by name
            logger.warning("render child: '%s' failed", op, exc_info=True)
            try:
                send.send(_describe(exc))
            except Exception:  # noqa: BLE001 - an exception that cannot travel goes as text
                send.send(("error", f"{type(exc).__name__}: {exc}"))


def main(argv: list[str]) -> int:
    # a native library that prints to stdout lands in the worker's log, never in the protocol
    os.dup2(2, 1)
    try:
        from meshpipeline.runtime.logging import setup_logging
        setup_logging()
    except Exception:  # noqa: BLE001 - logging as plain lines is enough
        logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    recv = Connection(int(argv[1]), writable=False)
    send = Connection(int(argv[2]), readable=False)
    serve(recv, send)
    logging.shutdown()
    # at once: native teardown at interpreter exit (VTK, EGL) has nothing left to do for anyone
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
