# Responsibility: Give the unit tier its fixtures, doubles and durable-execution stand-ins.
# Boundaries: the tier's shared seams; a test needing a real service belongs in the integration tier.
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

# The API mounts /ui and /static at IMPORT time from STATIC_DIR (api/app.py). Point it at the
# repo's shipped frontend BEFORE any meshpipeline import so the whole-app HTTP smoke can
# exercise those routes on the real assembled app. setdefault: an explicit override still wins,
# and this is a no-op wherever STATIC_DIR is already the shipped UI (e.g. /srv/ui in-image).
os.environ.setdefault("STATIC_DIR", str(Path(__file__).resolve().parents[2] / "ui"))

# THE FEA FILL ON ONE THREAD, THE SAME MESH EVERY RUN (MESH-25). In production an FEA solid's volume is filled by
# HXT on every core of the job, and that fill may then differ slightly run to run (the founder's decision, 13 Nov:
# speed wins). Our tests hold meshes to exact counts and hashes, so they run the repeatable mode - set before any
# meshpipeline import (engines/determinism reads it at import). setdefault: a lab run of a suite in production
# mode (MESH_GMSH_THREADS=8) still can; the multi-thread path has its own tests (test_gmsh_multicore.py).
os.environ.setdefault("MESH_GMSH_THREADS", "1")
# THE SHELL CACHE OFF (cad/shell_cache): a test that holds up or breaks the extraction must see it run, never a result
# an earlier test kept for the same geometry; tests/unit/cad/test_shell_cache.py turns it on in a folder of its own.
os.environ["HEXERA_SHELL_CACHE"] = "off"

# THE RUNTIME DATA ROOTS, OFF THE CHECKOUT. settings/runtime.py defaults these to CWD-relative
# ./data and ./workspaces, and `api/v1/upload.py` binds AND mkdirs its jobs dir at IMPORT time -
# so merely importing the app under pytest created data/jobs/ in the repository, and the suite
# then left ~2000 job traces and mesh workspaces behind it. Set before any meshpipeline import
# so the import-time binding never sees the checkout. The per-test fixture below narrows this
# further; this level exists for whatever runs at import/collection.
_RUNTIME_TMP = Path(tempfile.mkdtemp(prefix="meshpipeline-unit-"))
os.environ.setdefault("DATA_ROOT", str(_RUNTIME_TMP / "data"))
os.environ.setdefault("JOBS_DIR", str(_RUNTIME_TMP / "data" / "jobs"))
os.environ.setdefault("CORPUS_DIR", str(_RUNTIME_TMP / "data" / "corpus"))
os.environ.setdefault("WORKSPACE_BASE", str(_RUNTIME_TMP / "workspaces"))

# THE OBJECT-STORE SETTINGS THIS TIER RUNS UNDER. Pinned, not `setdefault`ed: these deliberately
# OVERRIDE whatever the developer's shell exports, because the unit tier owns its own
# configuration and must not inherit a pointer to somebody's real bucket.
# Ambient values used to decide what a unit test talked to. After driving the integration stack -
# the ordinary state of a working shell - MINIO_* variables
# turned two upload tests into external-service tests that returned 503, and a malformed ambient
# bucket name failed the whole tier at import. Both are false signals: one fails a correct change,
# the other could pass a broken one against a store no assertion mentions.
# These values are syntactically valid so settings validation is deterministic, and they are never
# dialled: the store composed below is in-memory. Integration is unaffected - it exports its own
# isolated endpoint and composes the genuine adapter.
os.environ["MINIO_ENDPOINT"] = "unit-tier.invalid:9000"
os.environ["MINIO_ACCESS_KEY"] = "unit-tier-access"
os.environ["MINIO_SECRET_KEY"] = "unit-tier-secret"
os.environ["MINIO_BUCKET"] = "unit-tier-bucket"

# Tests import the product exclusively through the installed `meshpipeline` distribution - the
# package dir is NOT placed on sys.path (that would expose internal packages like `engines` as
# bogus top-level modules and defeat the src-layout). Only the LangGraph/Celery heavy-dep stubs
# below are set up here.


class _FakeStateGraph:
    def __init__(self, *a, **k): pass
    def add_node(self, *a, **k): pass
    def add_edge(self, *a, **k): pass
    def add_conditional_edges(self, *a, **k): pass
    def compile(self, *a, **k): return self

    async def aget_state(self, config=None):
        # A compiled graph answers this, and the execution entry asks BEFORE deciding whether it
        # needs geometry at all. The hermetic tier has no durable store, so the truthful answer is
        # an EMPTY thread - `created_at=None`, nothing pending. Omitting the method made every
        # hermetic run look like an unreadable checkpoint, which is a disposition no real empty
        # thread ever reports.
        return types.SimpleNamespace(next=(), values={}, tasks=(), created_at=None, config={})

class _FakeMemorySaver:
    pass

_lg               = types.ModuleType("langgraph")
_lg_graph         = types.ModuleType("langgraph.graph")
_lg_graph.StateGraph = _FakeStateGraph
# The REAL langgraph sentinel values. A stub that invents its own ("START"/"END") would let
# production code return the wrong sentinel and still pass the hermetic tier.
_lg_graph.START      = "__start__"
_lg_graph.END        = "__end__"
_lg_graph_msg        = types.ModuleType("langgraph.graph.message")
_lg_graph_msg.add_messages = lambda *a, **k: list(a[0]) if a else []
_lg_checkpoint       = types.ModuleType("langgraph.checkpoint")
# The REAL base class is what LangGraph's `compile()` type-checks against, and the product's
# ownership-fencing checkpointer subclasses it - so the stub has to provide it too, or the fenced
# wrapper cannot even be imported in the hermetic tier.
_lg_checkpoint_base  = types.ModuleType("langgraph.checkpoint.base")
class _FakeBaseCheckpointSaver:
    def __init__(self, *a, **k): self.serde = k.get("serde")
    @property
    def config_specs(self): return []
_lg_checkpoint_base.BaseCheckpointSaver = _FakeBaseCheckpointSaver
_lg_errors           = types.ModuleType("langgraph.errors")
class _FakeGraphInterrupt(Exception): pass
_lg_errors.GraphInterrupt = _FakeGraphInterrupt
_lg_checkpoint_mem   = types.ModuleType("langgraph.checkpoint.memory")
_lg_checkpoint_mem.MemorySaver = _FakeMemorySaver
_lg_checkpoint_pg    = types.ModuleType("langgraph.checkpoint.postgres")
_lg_checkpoint_pg_aio = types.ModuleType("langgraph.checkpoint.postgres.aio")
class _FakeAsyncPostgresSaver:
    # `from_conn_string` is an async context manager on the real saver, and production enters it
    # both to classify a thread and to run the graph. A double that returns a bare instance makes
    # the classification look like an unreadable checkpoint.
    @classmethod
    def from_conn_string(cls, *a, **k): return cls()
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def setup(self): pass
_lg_checkpoint_pg_aio.AsyncPostgresSaver = _FakeAsyncPostgresSaver

for _name, _mod in [
    ("langgraph",                          _lg),
    ("langgraph.graph",                    _lg_graph),
    ("langgraph.graph.message",            _lg_graph_msg),
    ("langgraph.checkpoint",               _lg_checkpoint),
    ("langgraph.checkpoint.base",          _lg_checkpoint_base),
    ("langgraph.errors",                   _lg_errors),
    ("langgraph.checkpoint.memory",        _lg_checkpoint_mem),
    ("langgraph.checkpoint.postgres",      _lg_checkpoint_pg),
    ("langgraph.checkpoint.postgres.aio",  _lg_checkpoint_pg_aio),
]:
    sys.modules.setdefault(_name, _mod)


# #
# RENDER DEPENDENCIES (pyvista / PIL) - THE ONE PLACE THEY MAY BE SUBSTITUTED.
# Modules under test import these at import time, and the app image does not carry them, so the
# tier needs a stand-in WHERE THEY ARE GENUINELY ABSENT. Eight test modules used to install that
# stand-in themselves, each at import time, each guarded only by `if "pyvista" not in
# sys.modules`. Seven of them tried the real import first; one did not - so whenever it was
# imported before anything had pulled in the real package, it replaced an INSTALLED pyvista with a
# five-attribute stub for the rest of the process. `test_consolidated_matrix.py` then failed 12
# tests with `module 'pyvista' has no attribute 'Cube'`, and which module won the race depended on
# collection order.
# The substitution belongs here, once, ahead of every test module, and it must never shadow a real
# package: a stub is installed ONLY when importing the real one raises ImportError.
# #
def _stub_if_absent(name: str, build) -> bool:
    import importlib

    try:
        importlib.import_module(name)
        return False
    except ImportError:
        for mod_name, mod in build().items():
            sys.modules.setdefault(mod_name, mod)
        return True


def _fake_pyvista() -> dict:
    pv = types.ModuleType("pyvista")
    pv.PolyData = object
    pv.Plotter = lambda **k: None
    pv.global_theme = types.SimpleNamespace(allow_empty_mesh=None)
    pv.Actor = object
    return {"pyvista": pv}


def _fake_pil() -> dict:
    pil = types.ModuleType("PIL")
    image = types.ModuleType("PIL.Image")
    image.fromarray = lambda *a, **k: types.SimpleNamespace(save=lambda *a, **k: None)
    pil.Image = image
    return {"PIL": pil, "PIL.Image": image}


#: Which render dependencies this process is running against - real or stubbed. Read by
#: tests/unit/infra/test_render_dependency_isolation.py, which is the control proving a stub can
#: never shadow an installed package.
RENDER_STUBS_INSTALLED = {
    "pyvista": _stub_if_absent("pyvista", _fake_pyvista),
    "PIL": _stub_if_absent("PIL", _fake_pil),
}

class _FakeCelery:
    def __init__(self, *a, **k):
        # RECORDED, not discarded. `update` used to swallow its keywords, which made every
        # setting in celery_app.py unassertable - a test could only check that configuration had
        # been attempted, never what it said. Keeping the keywords on `conf` is what lets a test
        # ask whether the broker actually carries the key prefix that isolates one deployment's
        # queues from another's.
        self.conf = types.SimpleNamespace()
        self.conf.update = lambda **kw: self.conf.__dict__.update(kw)
        # Bootsteps added to the worker or consumer blueprint, kept so a test can ask what is
        # wired in (runtime/celery_worker.py ConsumerHeartbeat).
        self.steps = {"worker": set(), "consumer": set()}
    def task(self, *a, **k):
        # the options too, for the same reason: a task's time limits are a contract the
        # application reads a check through, and a test must be able to hold them to it
        def _decorator(fn):
            fn.task_options = dict(k)
            return fn
        return _decorator

class _FakeSignal:
    # Receivers are kept, like the options above, so a test can ask what a signal is wired to.
    def __init__(self):
        self.receivers: list = []

    def connect(self, fn=None, **k):
        if fn is None:
            def _register(f):
                self.receivers.append(f)
                return f
            return _register
        self.receivers.append(fn)
        return fn

_celery_mod  = types.ModuleType("celery")
_celery_mod.Celery = _FakeCelery
_celery_signals = types.ModuleType("celery.signals")
_celery_signals.worker_process_init     = _FakeSignal()
_celery_signals.setup_logging           = _FakeSignal()
_celery_signals.worker_init             = _FakeSignal()
_celery_signals.worker_ready            = _FakeSignal()
_celery_signals.worker_process_shutdown = _FakeSignal()
_celery_signals.worker_shutting_down    = _FakeSignal()
_celery_exc = types.ModuleType("celery.exceptions")
class _FakeSoftTimeLimit(Exception): pass
class _FakeTimeLimit(Exception): pass
_celery_exc.SoftTimeLimitExceeded = _FakeSoftTimeLimit
_celery_exc.TimeLimitExceeded     = _FakeTimeLimit
_celery_bootsteps = types.ModuleType("celery.bootsteps")
class _FakeStartStopStep:
    requires: tuple = ()
    def __init__(self, parent, **kwargs):
        pass
_celery_bootsteps.StartStopStep = _FakeStartStopStep
_celery_mod.bootsteps = _celery_bootsteps
for _n, _m in [
    ("celery",            _celery_mod),
    ("celery.signals",    _celery_signals),
    ("celery.exceptions", _celery_exc),
    ("celery.bootsteps",  _celery_bootsteps),
]:
    sys.modules.setdefault(_n, _m)

os.environ.setdefault("DEEPSEEK_API_KEY",   "sk-test")
os.environ.setdefault("DEEPINFRA_API_KEY",   "sk-test")
os.environ.setdefault("POSTGRES_PASSWORD",   "test-password")
os.environ.setdefault("MESH_API_KEY",     "")

# LOUD on purpose: if worker.tasks stops importing under the stubs, every test
# session should fail here, not silently skip (a swallowed ImportError once
# masked a broken celery.signals stub for the whole local suite).
import functools as _functools

import pytest as _pytest

import meshpipeline.adapters.pipeline_execution.celery  # noqa: F401  side-effect: register `worker` package for tests

_MISSING = object()


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_RUNTIME_TMP, ignore_errors=True)


# SHMESH-140: A TEST THAT FORKS GMSH'S QUAD MESHER ITSELF, IN A PROCESS THAT CANNOT. gmsh's own CAD triangulation (its
# STL bounds, a quad mesh made in-process) leaves a process whose forked quad meshers wait forever; any earlier test
# can do that to this one. A shell RUN then starts its mesh in a fresh process (shell_adapter.SPAWN_WHEN_POISONED),
# but a test that forks the quad mesher on a model it built in memory cannot hand it over, and a function a shell
# test swapped in (monkeypatch) does not travel to that fresh process: a test marked forks_quad_mesher, or a shell or
# surface test that monkeypatches, is run in a fresh pytest process when this one cannot fork it, and its result is
# that run's.
_SHELL_TEST_FILES = ("test_shell_", "test_surface_", "test_mixed_")


def _shmesh140_fresh(item) -> bool:
    if item.get_closest_marker("forks_quad_mesher") is not None:
        return True
    return "monkeypatch" in getattr(item, "fixturenames", ()) and item.path.name.startswith(_SHELL_TEST_FILES)


@_pytest.hookimpl(tryfirst=True)
def pytest_pyfunc_call(pyfuncitem):
    if os.environ.get("SHMESH140_FRESH") == "1" or not _shmesh140_fresh(pyfuncitem):
        return None
    from meshpipeline.engines.gmsh import shell_quadqs as sqq

    if not sqq.fork_poisoned():
        return None
    import subprocess

    got = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", pyfuncitem.nodeid],
                         cwd=str(pyfuncitem.config.rootpath), env={**os.environ, "SHMESH140_FRESH": "1"},
                         capture_output=True, text=True, timeout=3600, check=False)
    assert got.returncode == 0, ("run in a fresh process (this one cannot fork gmsh's quad mesher, SHMESH-140): "
                                 + (got.stdout + got.stderr)[-3000:])
    return True


@_pytest.fixture(autouse=True)
def _runtime_paths_are_test_owned(tmp_path):
    from meshpipeline.settings import runtime as rtcfg

    root = tmp_path / "_runtime"
    jobs, corpus, workspaces = root / "data" / "jobs", root / "data" / "corpus", root / "workspaces"
    for d in (jobs, corpus, workspaces):
        d.mkdir(parents=True, exist_ok=True)

    targets: list[tuple[object, str, object]] = [
        (rtcfg, "DATA_ROOT", root / "data"),
        (rtcfg, "JOBS_DIR", jobs),
        (rtcfg, "CORPUS_DIR", str(corpus)),
        (rtcfg, "WORKSPACE_BASE", workspaces),
    ]
    try:
        from meshpipeline.api.v1 import upload as _upload
        targets.append((_upload, "_JOBS_DIR", jobs))
    except Exception:
        pass

    saved = [(mod, name, getattr(mod, name, _MISSING)) for mod, name, _ in targets]
    for mod, name, value in targets:
        setattr(mod, name, value)
    try:
        yield
    finally:
        for mod, name, old in saved:
            if old is _MISSING:
                delattr(mod, name)
            else:
                setattr(mod, name, old)


@_pytest.fixture(autouse=True)
def _crs_ports_composed():
    """The CRS engine reaches gs:// and the wave router through neutral ports (contracts/gcs_buckets.py,
    cad/repair_v4/model_route.set_wave_router_parts); the unit tier composes the real adapters, as a wave does."""
    try:
        from meshpipeline.adapters.mesh_execution.gcs_exchange import bind_gcs_buckets
        from meshpipeline.adapters.model_inference.crs_wave import wave_router_parts
        from meshpipeline.cad.repair_v4 import model_route
    except ImportError:
        yield
        return
    bind_gcs_buckets()
    model_route.set_wave_router_parts(wave_router_parts)
    yield


@_pytest.fixture(autouse=True)
def _repair_engine_is_v3_unless_a_test_says():
    """CRS v5 beta: the PRODUCT default engine is v5 (settings/cad_repair.py). The unit tier's repair tests were
    written against v3's report, and a v5 run here would only fail to start a kernel pool and fall back to v3 - so
    every unit test runs the v3 engine unless it sets CAD_REPAIR_ENGINE itself. The default is pinned on its own
    (tests/unit/cad/repair_v4/test_engine_dispatch.py, in a fresh interpreter)."""
    # NOT through `monkeypatch`: an autouse conftest fixture that requests it sets the monkeypatch instance up
    # before every test module's own autouse fixtures, so its env changes would be undone only AFTER their
    # teardowns - test_builder_settings's reload then ran with its bad value still set (main CI, a6a4c9bf1).
    import meshpipeline.settings.cad_repair as rcfg

    before = rcfg.CAD_REPAIR_ENGINE
    rcfg.CAD_REPAIR_ENGINE = "v3"
    try:
        yield
    finally:
        rcfg.CAD_REPAIR_ENGINE = before


@_pytest.fixture(autouse=True)
def _review_renders_in_this_process():
    """The review's renderer runs in a child process in the product (sandbox/render_child); the unit
    tier's render fakes are patched into THIS process and would never reach a child. Its own tests
    turn it on (tests/unit/sandbox/test_render_child.py). Set and put back by hand, as above."""
    from meshpipeline.sandbox import render_child

    before = render_child.ENABLED
    render_child.ENABLED = False
    try:
        yield
    finally:
        render_child.ENABLED = before


@_pytest.fixture(autouse=True)
def _model_clock_starts_at_zero():
    """progress_clock's native-run seconds are process-wide; a test that ran a mesher must not shift
    model_time() for whichever test the shard runs next."""
    from meshpipeline.contracts import progress_clock

    progress_clock.reset()
    yield
    progress_clock.reset()


@_pytest.fixture(autouse=True)
def _reset_circuit_breakers():
    try:
        from meshpipeline.adapters._shared import resilience
        resilience.reset_breakers()
    except Exception:
        pass
    yield
    try:
        from meshpipeline.adapters._shared import resilience
        resilience.reset_breakers()
    except Exception:
        pass



# the user stream
@_functools.lru_cache(maxsize=1)
def _publisher_protocol() -> frozenset:
    """The event names the production publisher calls through to, read from the wrapper itself
    rather than copied here - so a method added there is a name this double is held to."""
    from meshpipeline.application.execution_publisher import OwnershipCheckedPublisher
    return frozenset(name[1:] for name in dir(OwnershipCheckedPublisher)
                     if name.startswith("a") and not name.startswith("_")
                     and callable(getattr(OwnershipCheckedPublisher, name, None)))


class FakePublisher:

    def __init__(self, job_id: str = "", agent: str = "") -> None:
        self.job_id, self.agent, self.events = job_id, agent, []

    def emit(self, event) -> None:
        self.events.append(event)

    def _rec(self, type_: str, **data) -> None:
        self.events.append({"type": type_, "stage": self.agent, **data})

    def stage(self, op_id="") -> None:              self._rec("stage", op_id=op_id)
    def attempt(self, n, of, op_id="") -> None:     self._rec("attempt", n=n, of=of, op_id=op_id)
    def note(self, text, tone="info", op_id="") -> None:
        self._rec("note", text=text, tone=tone, op_id=op_id)
    def warn(self, text, op_id="") -> None:         self._rec("note", text=text, tone="warn",
                                                              op_id=op_id)
    def error(self, text, op_id="") -> None:        self._rec("note", text=text, tone="error",
                                                              op_id=op_id)
    def check(self, statement, *, ok, detail="") -> None:
        self._rec("check", statement=statement, ok=ok)
    def action(self, actions) -> None:              self._rec("action", actions=actions)
    # the production spelling (`arationale`/`areasoning` in application/execution_publisher.py),
    # not a convenient shorthand: a double whose signature differs raises a TypeError that the
    # user-stream callers swallow exactly as they swallow a missing method
    def reasoning(self, rid, phase, *, duration_ms=None, token_count=None, content=None,
                  status="active") -> None:
        self._rec("reasoning", id=rid, phase=phase, duration_ms=duration_ms,
                  token_count=token_count, content=content, status=status)
    def rationale(self, conclusion, because="") -> None:
        self._rec("rationale", conclusion=conclusion, because=because)
    def file(self, display_path, byte_count, operation="created", op_id="") -> None:
        self._rec("file", display_path=display_path, byte_count=byte_count,
                  operation=operation, op_id=op_id)
    def tool_call(self, cid, tool_name, arguments=None, status="started", op_id="") -> None:
        self._rec("tool_call", id=cid, tool_name=tool_name, status=status, op_id=op_id)
    def tool_result(self, rid, call_id, tool_name, result=None, status="success",
                    duration_ms=None, op_id="") -> None:
        self._rec("tool_result", id=rid, call_id=call_id, tool_name=tool_name, status=status,
                  duration_ms=duration_ms, op_id=op_id)
    def search(self, query) -> None:                self._rec("search", query=query)
    def screenshot(self, image_b64, op_id="", caption="", look="") -> None:
        self._rec("screenshot", op_id=op_id)
    # `history` and `op_id` are accepted because `ameshing`/`ameshed` pass them: a double that
    # refuses an argument the protocol sends raises a TypeError the callers swallow, which is the
    # same silent gap as a missing method. They are not recorded, so the event shape is unchanged.
    def meshing(self, engine, budget_s, history=None, op_id="") -> None:
        self._rec("meshing", engine=engine, budget_s=budget_s)
    def meshed(self, cells=None, op_id="", unit="") -> None: self._rec("meshed", cells=cells)
    def plan(self, cells=None, layers=None, refinements=None, op_id="") -> None:
        self._rec("plan", cells=cells, layers=layers, refinements=refinements, op_id=op_id)
    def mesh_stage(self, key, label, op_id="") -> None:
        self._rec("mesh_stage", key=key, label=label, op_id=op_id)
    def narrate(self, kind, text, *, n=None, of=None, unit="", op_id="") -> None:
        self._rec("narrate", kind=kind, text=text, n=n, of=of, unit=unit, op_id=op_id)
    def verdict(self, verdict, summary="", rebuild=False) -> None: self._rec("verdict", verdict=verdict)
    def closing(self, text, event_id="") -> None:
        # production passes the terminal identity so an early close and a later
        # outbox delivery are one event; the double must accept it
        self._rec("closing", text=text, event_id=event_id)

    def receipt(self, title, rows, op_id="") -> None:
        self._rec("receipt", title=title, op_id=op_id,
                  rows=[dict(r) for r in (rows or ())])

    def mesh_partial(self, phase, object_key, op_id="") -> None:
        self._rec("mesh_partial", phase=phase, object_key=object_key, op_id=op_id)

    def repair_progress(self, progress, op_id="") -> None:
        self._rec("repair_progress", progress=dict(progress), op_id=op_id)

    # A PROTOCOL METHOD THIS DOUBLE IS MISSING IS A TEST FAILURE, NEVER A SILENT PASS.
    #
    # Every `a<name>` wrapper in application/execution_publisher.py calls straight through to
    # `<name>` on this object, and the user stream is deliberately never load-bearing:
    # pipeline/repair_receipt.apublish and its siblings swallow `Exception` so a sick stream can
    # never fail a customer's run. Those two facts together meant a test routing a receipt through
    # this fake swallowed its own AttributeError and passed having published NOTHING - which is
    # how the Repair receipt reached review untested on the path that emits it.
    #
    # `pytest.fail` raises from BaseException, which `except Exception` does not catch, so the gap
    # surfaces in the test that has it rather than in production. The production handlers are
    # untouched: they still swallow everything a real publisher can raise.
    #
    # ONLY the protocol's own names. Callers probe this object with `getattr(publish, "...", None)`
    # for optional seams (engines/fea_driver.py, contracts/narration.py), and a double that
    # answered every attribute with a callable would turn those probes into false positives.
    # Anything else still raises AttributeError exactly as before.
    def __getattr__(self, name: str):
        if name.startswith("_") or name not in _publisher_protocol():
            raise AttributeError(name)

        def _unimplemented(*_a, **_kw):
            _pytest.fail(
                f"FakePublisher does not implement {name!r}, which the publisher protocol in "
                f"application/execution_publisher.py calls through to - and the production "
                f"callers swallow the AttributeError, so without this the test would have passed "
                f"having published nothing. Add it beside the others in conftest.",
                pytrace=False)

        return _unimplemented


def install_durable_execution_fakes(monkeypatch, run_module, *, published=None,
                                    owner=True, generation=1):
    import uuid as _uuid

    from meshpipeline.persistence import lease as _lease_mod
    from meshpipeline.persistence.repositories import (
        terminal_outbox_repository as _outbox_mod,
    )

    rows: list[dict] = []
    own = _lease_mod.ExecutionOwnership(
        job_id=_uuid.uuid4(), execution_generation=generation, worker_token=_uuid.uuid4(),
        backend="direct", pipeline_deadline_at=None)

    class _FakeLease:
        async def claim_execution(self, db, job_id, **kw):
            return (_lease_mod.ClaimResult.acquired_new_generation,
                    _lease_mod.ExecutionOwnership(
                        job_id=job_id, execution_generation=generation,
                        worker_token=own.worker_token, backend="direct",
                        pipeline_deadline_at=None))
        async def heartbeat(self, db, ownership, **kw):        return owner
        async def is_current_owner(self, db, ownership):       return owner
        async def lock_current_owner(self, db, ownership):
            return object() if owner else None                 # None = FENCED (writes nothing)
        async def release(self, db, ownership, **kw):          return None

    class _FakeOutbox:
        async def enqueue(self, db, *, job_id, execution_generation, terminal_status,
                          final_result_schema_version, event_payload, dedup_key=None):
            if any(r["job_id"] == str(job_id) for r in rows):
                return False                                   # dedup: one terminal event per job
            rows.append({"job_id": str(job_id), "payload": event_payload, "published": False})
            return True

    monkeypatch.setattr(_lease_mod, "LeaseRepository", _FakeLease)
    # the lease keeper renews through the REAL repository in a process of its own: a faked lease
    # has no keeper (its own tests start it: tests/unit/application/test_lease_keeper.py)
    from meshpipeline.application import lease_keeper as _keeper_mod
    monkeypatch.setattr(_keeper_mod, "ENABLED", False)
    monkeypatch.setattr(_outbox_mod, "TerminalOutboxRepository", _FakeOutbox)
    # terminal_finalize binds these at import, so patch its namespace too - otherwise the atomic
    # finalizer would still construct the REAL outbox repository against the faked session.
    from meshpipeline.application import terminal_finalize as _tf_mod
    monkeypatch.setattr(_tf_mod, "TerminalOutboxRepository", _FakeOutbox)
    monkeypatch.setattr(_tf_mod, "LeaseRepository", _FakeLease)

    async def _deliver(session_factory, job_id, **kw):
        for r in rows:
            if r["job_id"] == str(job_id) and not r["published"]:
                run_module._pub(str(job_id)).closing(str(r["payload"].get("closing_message") or ""))
                r["published"] = True
        return None

    from meshpipeline.application import outbox_publisher as _obp
    monkeypatch.setattr(_obp, "deliver_own_terminal_event", _deliver)
    return _pytest_ns(outbox_rows=rows, ownership=own, published=published)


def _pytest_ns(**kw):
    from types import SimpleNamespace
    return SimpleNamespace(**kw)


@_pytest.fixture(autouse=True)
def _compose_test_adapters():
    from meshpipeline.adapters.ws_ticket.memory import MemoryWsTicketStore
    from meshpipeline.contracts import (
        event_stream,
        model_inference,
        object_storage,
        search,
        training_export,
        ws_ticket,
    )

    # WS connection tickets: an in-memory single-use store (no Redis), so the ticket flow is
    # exercisable in the hermetic unit tier; ticket-specific tests re-inject their own.
    ws_ticket.set_ws_ticket_store(MemoryWsTicketStore())

    # LLM router: inject the real module so existing router monkeypatches still take effect.
    try:
        from meshpipeline.adapters.model_inference import router
        model_inference.set_model_router(router)
    except Exception:
        model_inference.set_model_router(None)

    # user event stream: the recording double (no Redis); event-inspecting tests hold their own.
    event_stream.set_publisher_factory(FakePublisher)

    # object store: an IN-MEMORY double, never the settings-selected concrete adapter. Composing
    # the concrete one made storage behaviour a function of the ambient environment - see the
    # pinned settings at the top of this file. A fresh instance per test, so nothing an earlier
    # test uploaded is visible to the next. Storage-specific tests still inject their own.
    from tests.object_store_double import InMemoryObjectStore

    from meshpipeline.adapters.object_storage.factory import _reset_for_tests as _rs_store
    _rs_store()
    object_storage.set_object_store(InMemoryObjectStore())

    # web search: the settings-selected concrete, constructed lazily so no network happens.
    try:
        from meshpipeline.adapters.search.factory import build_web_search_provider
        search.set_web_search_provider(build_web_search_provider())
    except Exception:
        search.set_web_search_provider(None)

    # training export: no-op by default; export-behaviour tests inject a capturing enqueuer.
    training_export.set_export_enqueuer(lambda *a, **k: None)
    yield


@_pytest.fixture(autouse=True)
def _no_live_step_ack():
    """CFDREQ-37: the sentence that says a typed answer back is asked of the intake's model from inside the chat's
    own turn; in the unit tier no live model is ever asked - the code's sentence is said, unless a test hands the
    call its own stand-in (step_ack._ask = step_ack._ask_model routes it to a patched call_intake_model).

    Set and put back by hand, NOT through `monkeypatch`: an autouse conftest fixture that requests monkeypatch
    sets it up before a module's own autouse fixtures, so the test's environment changes are undone only AFTER
    their teardown - test_builder_settings reloads its settings in teardown and met the bad values still set."""
    try:
        from meshpipeline.agents.intake import step_ack
    except Exception:  # noqa: BLE001 - a tier that cannot import the intake needs no guard
        yield
        return

    async def _none(*a, **k):
        raise RuntimeError("no live model in the unit tier")
    was = step_ack._ask
    step_ack._ask = _none
    try:
        yield
    finally:
        step_ack._ask = was


from tests.capture_authority import CAPTURE_OWNER  # re-exported for the suites


@_pytest.fixture()
def capture_authority(monkeypatch):
    from tests.capture_authority import InMemoryAuthority

    from meshpipeline.capture import scope as _scope
    auth = InMemoryAuthority().install(monkeypatch)
    with _scope.capture_scope(CAPTURE_OWNER, ""):
        yield auth


# --------------------------------------------------------------------------- cad: delivered-file check
#
# HERE, NOT IN tests/unit/cad/conftest.py: six test modules do `from conftest import ...` and expect
# THIS file under the module name `conftest`; a second conftest.py in a subdirectory without an
# __init__.py is imported under the same name and shadows it for whichever loads later, so those
# modules fail to collect (seen as 5 of 6 unit shards interrupted at collection).

_CAD_TIER = ("tests", "unit", "cad")


@_pytest.fixture
def real_export_check():
    """Request this fixture to run `delivery_check.export_check` for real in a cad unit test."""
    return True


@_pytest.fixture(autouse=True)
def _stub_export_check(request):
    """`session.try_package` re-reads every delivered file (delivery_check.export_check). On the
    stub shapes the cad tier uses that read can never succeed, and an unmeasured answer is - by
    design - a refusal, so every package would revert. Stubbed to "passes" for tests under
    tests/unit/cad/ unless a test asks for `real_export_check`; every other test is untouched."""
    parts = Path(str(request.node.path)).parts
    in_cad = any(parts[i:i + 3] == _CAD_TIER for i in range(len(parts) - 2))
    if not in_cad or "real_export_check" in request.fixturenames:
        return
    from meshpipeline.cad.repair import delivery_check

    # `monkeypatch` is fetched HERE, only for cad tests - never requested in the signature. An
    # autouse fixture that requests it for EVERY test instantiates monkeypatch first, so it tears
    # down LAST: a module's own reload-on-teardown fixture (tests/unit/agents/builder/
    # test_builder_settings.py) then re-imported its settings with the bad env still set.
    monkeypatch = request.getfixturevalue("monkeypatch")
    monkeypatch.setattr(delivery_check, "export_check", lambda *args, **kwargs: "")


@_pytest.fixture(autouse=True)
def _a_card_was_pressed(request):
    """NOTHING STARTS WITHOUT THE CARD'S PROCEED (contracts/start_gate): a run, a study or a version asked for outside a
    press is refused. A unit test of what comes AFTER the press (the dispatch, a round's builds) calls it directly, so
    the press is taken as given here. A module that tests the rule itself says `START_GATE = True` and meets the real
    gate. Put back by hand, not through monkeypatch (see the fixtures above)."""
    from meshpipeline.contracts import start_gate
    if getattr(request.module, "START_GATE", False):
        yield
        return
    names = ("require_job", "require_study", "require_version")
    held = {n: getattr(start_gate, n) for n in names}
    for n in names:
        setattr(start_gate, n, lambda *a, **k: None)
    yield
    for n, f in held.items():
        setattr(start_gate, n, f)
