# Responsibility: Renderers the render child's tests open in a real child process - one that answers, one that dies, one that hangs.
# Boundaries: module-level classes only, so the child can unpickle them by name (it is given the test's import path).
from __future__ import annotations

import os
import signal
import time

from meshpipeline.contracts.review_evidence import ReviewEvidenceFailure, ReviewRenderError


def segfault() -> None:
    """What a native crash in VTK/EGL looks like from outside: the process ends on signal 11."""
    os.kill(os.getpid(), signal.SIGSEGV)
    time.sleep(30)


class ScriptedSession:
    """`execute(command)` does what the command says; everything else answers plainly."""

    def capabilities(self):
        return ("caps", os.getpid())

    def scene_context(self):
        return {"has_geometry": True}

    def opening_evidence(self):
        return ()

    def execute(self, command):
        if command == "crash":
            segfault()
        if command == "hang":
            time.sleep(60)
        if command == "render_error":
            raise ReviewRenderError(ReviewEvidenceFailure.EVIDENCE_MISSING, "no volume to slice")
        if command == "value_error":
            raise ValueError("a bad camera value")
        return ("drew", command)

    def close(self):
        pass


class ScriptedRenderer:
    def open(self, context, artifacts):
        return ScriptedSession()


class CrashOnOpenRenderer:
    def open(self, context, artifacts):
        segfault()


class CrashingSession:
    """Every call dies the way the 3 Dec review did (signal 11 in native rendering code)."""

    def capabilities(self):
        segfault()

    def scene_context(self):
        segfault()

    def opening_evidence(self):
        segfault()

    def execute(self, command):
        segfault()

    def close(self):
        pass


class CrashingRenderer:
    def required_artifacts(self):
        return ()

    def open(self, context, artifacts):
        return CrashingSession()


def pid_of_this_process() -> int:
    return os.getpid()
