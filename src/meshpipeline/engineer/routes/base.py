# Responsibility: What every route gives the engineer - its scene facts, a build from commands, and the build's measured facts - and the one way a route's gmsh work runs (a child process, so a mesher crash costs one build, never the run).
# Boundaries: no decisions; a route that cannot carry a command out says so in the build's `applied` list.
# Collaborates with: engineer/routes/gmsh_fea.py, engineer/routes/cfd_routes.py, engineer/session.py.
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass
class BuildResult:
    """One build: whether the mesher made a mesh, the mesh file, its measured facts, and what became of every
    command (carried out, or not and why)."""

    build_id: str
    ok: bool
    seconds: float
    mesh_path: str = ""
    facts_path: str = ""
    arrays_path: str = ""
    elements: int = 0
    applied: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    engine: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("build_id", "ok", "seconds", "mesh_path", "facts_path",
                                               "arrays_path", "elements", "applied", "error", "engine", "notes")}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> BuildResult:
        keys = ("build_id", "ok", "seconds", "mesh_path", "facts_path", "arrays_path", "elements", "applied", "error",
                "engine", "notes")
        return cls(**{k: d.get(k) for k in keys if k in d})  # type: ignore[arg-type]


class Route(Protocol):
    """A mesher the engineer drives. `name` is the engine name the model chooses by (engineer/catalog.py)."""

    name: str
    purpose: str

    def scene(self, run_dir: Path) -> Path:
        """Write the scene facts (scene.json + scene.npz) for the CAD and return scene.json."""
        ...

    def build(self, run_dir: Path, build_id: str, controls: list[dict[str, Any]], *,
              budget_s: float) -> BuildResult:
        ...


def _child_env() -> dict[str, str]:
    """The build child's environment: this process's, forwarded whole by the one place that does so for a mesh run
    (fea_driver.shell_env, hash order pinned while determinism is on), plus this checkout's package root."""
    from meshpipeline.engines.fea_driver import shell_env
    env = shell_env()
    here = Path(__file__).resolve().parents[3]          # .../src
    env["PYTHONPATH"] = os.pathsep.join([str(here), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    return env


def run_child(module: str, args: list[str], *, budget_s: float, log: Path) -> tuple[int, float, str]:
    """Run `python -m module args...` with a hard time limit; returns (exit code, seconds, last lines of its log).
    Exit code -9 means it was stopped at the limit."""
    t0 = time.monotonic()
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen([sys.executable, "-m", module, *args], stdout=fh, stderr=subprocess.STDOUT,
                                env=_child_env(), start_new_session=(os.name != "nt"))
        try:
            code = proc.wait(timeout=max(1.0, float(budget_s)))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            code = -9
    tail = ""
    try:
        tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:])
    except OSError:
        pass
    return code, time.monotonic() - t0, tail


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    tmp.replace(path)
