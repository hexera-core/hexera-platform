# Responsibility: Start the pipeline worker: bind adapters per fork, and own the worker's logging, metrics and shutdown lifecycle.
# Boundaries: a process entry point.
from celery import bootsteps
from celery.signals import (
    setup_logging,
    worker_init,
    worker_process_init,
    worker_process_shutdown,
    worker_ready,
    worker_shutting_down,
)

from meshpipeline.adapters.pipeline_execution.celery_app import celery_app  # noqa: F401  (celery -A target)
from meshpipeline.runtime.observability.sentry import setup_sentry
from meshpipeline.settings import study as study_cfg


class ConsumerHeartbeat(bootsteps.StartStopStep):
    """The consumer's liveness beat (runtime/worker_liveness.py), driven by the consumer's OWN timer.

    `c.timer` is the event loop's timer, so the beat fires only while that loop turns - which it
    does only while the consumer is connected and reading the broker. A reconnect that never
    returns, a socket read that blocks forever, a wedged loop: each stops the beat, and the
    container's healthcheck sees it go stale. A consumer step, so a reconnect stops and restarts it
    with the rest of the consumer and the timer is never registered twice."""

    requires = ("celery.worker.consumer.tasks:Tasks",)

    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self._tref = None

    def start(self, c):
        from meshpipeline.runtime.worker_liveness import BEAT_SECONDS
        self._beat(c)
        self._tref = c.timer.call_repeatedly(BEAT_SECONDS, self._beat, (c,))

    def stop(self, c):
        if self._tref is not None:
            self._tref.cancel()
            self._tref = None

    shutdown = stop

    @staticmethod
    def _beat(c):
        from meshpipeline.runtime.worker_liveness import beat
        task_consumer = getattr(c, "task_consumer", None)
        queues = []
        if task_consumer is not None:
            queues = [q.name for q in getattr(task_consumer, "queues", ())
                      if task_consumer.consuming_from(q)]
        beat(node=str(getattr(c, "hostname", "") or ""), queues=queues)


celery_app.steps["consumer"].add(ConsumerHeartbeat)


@setup_logging.connect
def _configure_logging(**kwargs):
    # Connecting this signal stops Celery hijacking logging; we own the format
    # (human-readable, or JSON when LOG_FORMAT=json - same as the API).
    from meshpipeline.runtime.logging import setup_logging as _setup
    _setup()


def runs_threads(worker) -> bool:
    """Whether this worker runs its tasks as threads of one process (`--pool threads`: the chat's)."""
    return "thread" in str(getattr(worker, "pool_cls", "") or "")


def _compose_process() -> None:
    """What a process needs before it runs a task: the product contracts bound to their settings-selected concrete
    adapters (LLM router, event stream, object store, search, training export, mesh executor, pipeline launcher),
    and the probe a running job polls, to hand itself back to the queue once the main process has begun shutting
    down (application/worker_handoff.py)."""
    from meshpipeline.contracts.worker_drain import set_drain_probe
    from meshpipeline.runtime.composition import install_adapters
    from meshpipeline.runtime.worker_drain import drain_requested
    install_adapters()
    set_drain_probe(drain_requested)


def _load_chat() -> None:
    """A turn's own code, loaded before the first message rather than in it."""
    import importlib
    for name in ("application.engineer_chat", "application.engineer_part", "engineer.session", "engines.fea_engineer",
                 "engines.cfd_engineer", "engineer.routes.gmsh_fea", "engineer.routes.hexcore"):
        importlib.import_module(f"meshpipeline.{name}")


def _compose_thread_worker() -> None:
    """THE CHAT'S WORKER (18 Dec, Areen: a chat never waits for another): its turns are threads of this one process, a
    hundred and more at once, because a turn mostly waits on the model. There is no fork to compose, so the main process
    is; the pictures are drawn in processes of their own, so that no turn holds the others up or takes them down; and
    the model's SDK is loaded now, not in the first message."""
    import threading

    from meshpipeline.adapters.model_inference.providers import load_sdks
    from meshpipeline.engineer.drawing import set_runner
    from meshpipeline.runtime.drawing_child import in_child
    _compose_process()
    _load_chat()
    set_runner(in_child)
    threading.Thread(target=load_sdks, name="model-sdk", daemon=True).start()


@worker_init.connect
def _on_worker_init(sender=None, **kwargs):
    # Main process, before forking: clear stale per-pid metric files.
    from meshpipeline.runtime.metrics_server import reset_multiproc_dir
    reset_multiproc_dir()
    # ...and a drain marker a previous run of this container left under the same pid, which would
    # otherwise make every job this worker takes hand itself straight back (runtime/worker_drain).
    from meshpipeline.runtime.worker_drain import clear_drain
    clear_drain()
    # ...and a liveness heartbeat from the previous run, which would vouch for a consumer that has
    # not connected yet (runtime/worker_liveness).
    from meshpipeline.runtime.worker_liveness import clear_heartbeat
    clear_heartbeat()
    # Distributed tracing (no-op unless OTEL_TRACES_ENABLED=true): instruments Celery
    # (broker context propagation) + httpx, so a worker job continues the API's trace.
    from meshpipeline.runtime.observability.otel import setup_tracing
    setup_tracing()
    # (celery sends worker_process_init to a forked child alone)
    if runs_threads(sender):
        _compose_thread_worker()


@worker_process_init.connect
def _on_worker_process_init(**kwargs):
    # Each fork, before running tasks: runtime composition.
    _compose_process()


@worker_shutting_down.connect
def _on_worker_shutting_down(**kwargs):
    # Main process, the moment a shutdown begins: SIGTERM from `docker stop`, which is what the
    # fleet's shutdown script and docker's own stop on a VM deletion both send. Celery stops taking
    # new work by itself. This tells the job ALREADY running in a pool process, which a warm
    # shutdown would otherwise wait on for as long as the job takes - far longer than a VM that is
    # being deleted lives. Seeing the marker, the job hands itself back and the next worker runs it.
    from meshpipeline.runtime.worker_drain import request_drain
    request_drain()


class CeleryTap:
    """This worker's own view of its work, from inside its MAIN process (runtime/idle_retire.py).

    `celery.worker.state.reserved_requests` holds every task this worker has received and not yet
    finished - the running one included - and the main process keeps it even when the task runs in
    a prefork pool process. The consumer is the one `worker_ready` hands over; `call_soon` is
    kombu's thread-safe way into its event loop, and is exactly what `celery control
    cancel_consumer` / `add_consumer` do, without the broker round trip."""

    def __init__(self, consumer, queue: str = "simulation_jobs") -> None:
        self._consumer = consumer
        self._queue = queue

    def holding(self) -> int:
        from celery.worker import state
        return len(state.reserved_requests)

    def taking(self) -> bool:
        task_consumer = getattr(self._consumer, "task_consumer", None)
        return bool(task_consumer is not None and task_consumer.consuming_from(self._queue))

    def configured(self) -> bool:
        """Does this worker consume the sizing queue at all (`--queues simulation_jobs`)?"""
        if self.taking():
            return True
        try:
            selected = self._consumer.app.amqp.queues.consume_from
        except AttributeError:
            return False
        return bool(selected) and self._queue in selected

    def stop_taking(self) -> None:
        self._consumer.call_soon(self._consumer.cancel_task_queue, self._queue)

    def resume_taking(self) -> None:
        self._consumer.call_soon(self._consumer.add_task_queue, self._queue)

    def neighbour_holding(self, timeout: float = 3.0) -> int | None:
        """How many tasks the geometry and study workers on this VM hold - they go down with the VM too.

        Asked of `geometry@<this hostname>` and `study@<this hostname>` over celery's own inspect channel:
        deploy/gcp/worker/startup.sh gives every container the VM's hostname so those names are known here.
        A study worker's build runs for many minutes with no simulation job on the VM, and the VM must not
        be removed under it. None when nobody answers - on a VM with neither worker, or with both too
        broken to answer, which then have nothing running they could finish."""
        nodes = [node for _, node in _neighbours()]
        try:
            inspect = celery_app.control.inspect(destination=nodes, timeout=timeout)
            replies = inspect.active() or {}
            # a task received and not started yet goes down with the VM too
            reserved = inspect.reserved() or {}
        except Exception:  # noqa: BLE001 - an unanswerable question is "nobody answered"
            return None
        answered = [node for node in nodes if node in replies]
        if not answered:
            return None
        return sum(len(replies[node] or []) + len(reserved.get(node) or []) for node in answered)

    def neighbour_stop_taking(self, timeout: float = 3.0) -> None:
        """The geometry, chat and study workers on this VM take no new task (they keep the ones they hold). Never
        raises: a worker that does not answer is asked what it holds next, and staying is always safe."""
        for queue, node in _neighbours():
            try:
                celery_app.control.cancel_consumer(queue, destination=[node], reply=True, timeout=timeout)
            except Exception:  # noqa: BLE001 - see above
                pass

    def neighbour_resume_taking(self, timeout: float = 3.0) -> None:
        for queue, node in _neighbours():
            try:
                celery_app.control.add_consumer(queue, destination=[node], reply=True, timeout=timeout)
            except Exception:  # noqa: BLE001 - each worker's liveness check restarts a stuck one
                pass


#: The queue the geometry-check container consumes (celery_app task_routes; deploy/gcp/worker/startup.sh).
GEOMETRY_QUEUE = "geometry_checks"
#: The queue the chat container consumes (celery_app task_routes; deploy/gcp/worker/startup.sh).
TALK_QUEUE = "engineer_talk"
#: The queue the study container consumes (settings/study.STUDY_QUEUE; deploy/gcp/worker/startup.sh).
STUDY_QUEUE = study_cfg.STUDY_QUEUE


def _neighbours() -> list[tuple[str, str]]:
    """(queue, celery node) of every worker beside this one on the VM, the geometry worker first."""
    import socket
    host = socket.gethostname()
    return [(GEOMETRY_QUEUE, f"geometry@{host}"), (TALK_QUEUE, f"talk@{host}"), (STUDY_QUEUE, f"study@{host}")]


@worker_ready.connect
def _on_worker_ready(sender=None, **kwargs):
    # Main process: serve the aggregated multiprocess registry over HTTP.
    from meshpipeline.runtime.metrics_server import start_worker_metrics_server
    start_worker_metrics_server()
    # ...and, on a fleet VM, watch for idleness: the autoscaler only scales OUT, so an idle worker
    # removes its own VM from the group rather than letting the group pick a busy one
    # (runtime/idle_retire.py). `sender` is the consumer; a no-op everywhere but a fleet VM.
    from meshpipeline.runtime.idle_retire import SIZING_QUEUE, start_idle_retire
    start_idle_retire(CeleryTap(sender, SIZING_QUEUE))
    # ...and tell Redis which queues this consumer is working, for as long as its beat is fresh, so
    # a queue with work waiting and nobody on it is noticed (deploy/gcp/worker/queue_depth_publisher).
    from meshpipeline.runtime.worker_liveness import start_presence
    start_presence()
    # ...and check, as this worker's own identity, that it may run the mesh job and start the VM a plan
    # too big for it runs on (RUN-4): a missing grant is a loud ERROR at start, with its command, never
    # a customer's job refused "403" (job bf863215). Off the main thread; it never stops the worker.
    import threading

    from meshpipeline.adapters.mesh_execution.access_check import run_at_start
    threading.Thread(target=run_at_start, name="mesh-access-check", daemon=True).start()
    # ...and sweep this deployment's big-machine VMs that have nothing left to do (stopped, result written,
    # job ended) now and every quarter hour, whatever became of the worker that started them (RUN-4,
    # adapters/mesh_execution/vm_sweep.py; job 6cb2d606's VM billed for hours after its run)
    from meshpipeline.adapters.mesh_execution.vm_sweep import run_forever
    threading.Thread(target=run_forever, name="mesh-vm-sweep", daemon=True).start()


@worker_process_shutdown.connect
def _on_worker_process_shutdown(**kwargs):
    # Each fork on shutdown: flush its gauges.
    from meshpipeline.runtime.metrics_server import mark_process_dead
    mark_process_dead()


setup_sentry("worker")
