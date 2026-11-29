# Responsibility: the parallel GCS download must RUN inside a Celery prefork child, not fall back.
# Owns: the worker type `cloud_run_client._fetch` hands the SDK, and the proof that the ranges
# really are in flight together under the condition that used to kill them.
# Boundaries: `_fetch` alone. Which objects are fetched, and the floor that decides, belong to
# test_a_big_deliverable_travels_in_parallel beside this.
# Collaborates with: google.cloud.storage.transfer_manager (its own pool mapping), concurrent.futures.
"""The 22 GB handover's parallel path had never once executed in production.

OBSERVED LIVE, in the worker log of a real collection:

    the parallel download of jobs/.../bundle.tar.gz did not take
    (AssertionError: daemonic processes are not allowed to have children);
    fetching it in one stream instead

`transfer_manager.download_chunks_concurrently` defaults to `worker_type=PROCESS` - read off the
installed SDK, google-cloud-storage 2.18.2, whose signature is `worker_type='process'`. The
collection runs inside a Celery prefork child, which billiard starts with `daemon=True`, and
`multiprocessing.BaseProcess.start` opens with

    assert not _current_process._config.get('daemon'), \\
        'daemonic processes are not allowed to have children'

so `ProcessPoolExecutor.submit` could not start a single worker. The fallback to one stream saved
every run and hid the defect: the GCS->worker hop stayed at the 422.61 s / 54.7 MB/s measured on
job f55ef23e, and the 22.4 minutes that run spent moving one file three times were never reduced.

THE CONDITION IS REPRODUCED, NOT STUBBED. `daemonic` below sets that one flag on the test process,
which is the whole of what billiard does to a prefork child as far as `Process.start` is
concerned. Measured on this machine (start method "fork"): under the flag a real
`ProcessPoolExecutor` raises `AssertionError: daemonic processes are not allowed to have children`
and a real `ThreadPoolExecutor` runs. So these tests exercise the real pool classes, picked by the
SDK's own `_get_pool_class_and_requirements`, and nothing here decides for it which one to use.
"""
from __future__ import annotations

import concurrent.futures as cf
import importlib
import inspect
import multiprocessing
import sys
import threading
import time

import pytest

from meshpipeline.adapters.mesh_execution import cloud_run_client as C

#: Job f55ef23e's deliverable, which is the object this whole path exists for.
DELIVERED_BYTES = 23_109_660_219
#: 23,109,660,219 / 160 MiB, rounded up - the number of ranges the fetch has to put in flight.
DELIVERED_PARTS = 138


# ----------------------------------------------------------------- the production condition

@pytest.fixture
def daemonic():
    """This process, marked daemonic exactly the way a Celery prefork child is."""
    config = multiprocessing.current_process()._config
    had, before = "daemon" in config, config.get("daemon")
    config["daemon"] = True
    try:
        yield
    finally:
        # Restored by hand rather than by monkeypatch: the subject is a dict on a process object,
        # and leaving the flag set would stop every later test from spawning anything.
        if had:
            config["daemon"] = before
        else:
            config.pop("daemon", None)


@pytest.fixture
def transfer_manager(monkeypatch):
    """Hand `_fetch` a stand-in, then leave `google.cloud.storage` with NO `transfer_manager`.

    WHY THE SECOND HALF MATTERS, and it is not tidiness: `from google.cloud.storage import
    transfer_manager` reads the PACKAGE ATTRIBUTE first and falls back to `sys.modules` only when
    that attribute is absent. Importing the real submodule anywhere sets it for the rest of the
    session. test_a_big_deliverable_travels_in_parallel beside this patches `sys.modules` alone,
    so an import leaking out of this file would disarm its fakes - `_fetch` would reach the real
    SDK, its `_DlBlob` has no `.client`, and that file's parallel-path tests would fail inside a
    neighbour's teardown. So this patches both bindings and removes both on the way out.
    """
    import google.cloud.storage as pkg
    real = importlib.import_module("google.cloud.storage.transfer_manager")

    def install(fake):
        monkeypatch.setitem(sys.modules, "google.cloud.storage.transfer_manager", fake)
        monkeypatch.setattr(pkg, "transfer_manager", fake, raising=False)
        return fake

    yield real, install

    monkeypatch.undo()
    if hasattr(pkg, "transfer_manager"):
        delattr(pkg, "transfer_manager")
    sys.modules.pop("google.cloud.storage.transfer_manager", None)


class _Blob:
    """Only what `_fetch` touches: a name, a size it will reload, and the single-stream call it
    must NOT make once the parallel path works."""

    def __init__(self, size: int, name: str = "jobs/f55ef23e/bundle.tar.gz"):
        self.name = name
        self.size = size
        self.plain: str | None = None

    def reload(self):
        pass

    def download_to_filename(self, dest):
        self.plain = dest


class _SdkShaped:
    """A `transfer_manager` whose signature and pool choice are the SDK's, so this cannot drift.

    It models two things and no more: that `worker_type` selects the pool class through the SDK's
    own `_get_pool_class_and_requirements`, and that every range is submitted to that pool. The
    HTTP, the sparse write and the checksum are not modelled - they are not what broke.
    """

    #: How long the first wave of ranges may wait to meet each other. Generous, because the only
    #: thing that makes it elapse is ranges that CANNOT overlap, which is the failure being tested.
    MEET_TIMEOUT_S = 10

    def __init__(self, real):
        self._real = real
        self.PROCESS, self.THREAD = real.PROCESS, real.THREAD
        self.worker_type = None
        self.pool_class = None
        self.needs_pickling = None
        self.ranges: list[int] = []
        self.max_in_flight = 0
        self.parties = 0
        self._in_flight = 0
        self._started = 0
        self._gate: threading.Barrier | None = None
        self._lock = threading.Lock()

    def download_chunks_concurrently(self, blob, filename, chunk_size=None, download_kwargs=None,
                                     deadline=None, worker_type=None, max_workers=8, *,
                                     crc32c_checksum=True):
        # Defaulted here the way the SDK defaults it, so a caller that passes nothing is recorded
        # as having asked for processes rather than as having asked for nothing.
        self.worker_type = self._real.PROCESS if worker_type is None else worker_type
        self.pool_class, self.needs_pickling = \
            self._real._get_pool_class_and_requirements(self.worker_type)
        starts = list(range(0, blob.size, chunk_size))
        # A BARRIER RATHER THAN A SLEEP AND A MAXIMUM, so "they ran together" is decided and not
        # sampled. The first wave of ranges must all arrive before any of them may leave; ranges
        # that can only run one at a time break the barrier instead of quietly scoring 1.
        self.parties = min(max_workers, len(starts))
        self._gate = threading.Barrier(self.parties)
        with self.pool_class(max_workers=max_workers) as pool:
            futures = [pool.submit(self._one_range, start) for start in starts]
            for future in futures:
                future.result()

    def _one_range(self, start: int) -> int:
        with self._lock:
            self._in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)
            wave = self._started
            self._started += 1
        try:
            if wave < self.parties:
                self._gate.wait(timeout=self.MEET_TIMEOUT_S)
            else:
                time.sleep(0.001)
        finally:
            with self._lock:
                self._in_flight -= 1
                self.ranges.append(start)
        return start


# ----------------------------------------------------------------- the defect

def test_the_sdk_default_is_the_one_that_cannot_run_here():
    """The explicit worker type is load-bearing, not decoration. If a future SDK ever defaults to
    threads this fails, and whoever bumps it can read this and drop the argument."""
    real = importlib.import_module("google.cloud.storage.transfer_manager")
    try:
        default = inspect.signature(real.download_chunks_concurrently).parameters["worker_type"].default
        assert default == real.PROCESS, default
        assert real.PROCESS == "process" and real.THREAD == "thread"
    finally:
        # see the `transfer_manager` fixture: this import must not outlive the test
        import google.cloud.storage as pkg
        if hasattr(pkg, "transfer_manager"):
            delattr(pkg, "transfer_manager")
        sys.modules.pop("google.cloud.storage.transfer_manager", None)


def test_a_real_process_pool_cannot_start_under_the_flag(daemonic):
    """The premise, asserted rather than assumed: this is the live AssertionError, in process."""
    with pytest.raises(AssertionError) as caught:
        with cf.ProcessPoolExecutor(max_workers=2) as pool:
            pool.submit(abs, -1).result(timeout=10)
    assert "daemonic processes are not allowed to have children" in str(caught.value)
    # ...and the pool the fix uses is unaffected by the same flag
    with cf.ThreadPoolExecutor(max_workers=2) as pool:
        assert pool.submit(abs, -1).result(timeout=10) == 1


# ----------------------------------------------------------------- the fix

def test_the_deliverable_comes_down_in_parallel_inside_a_daemonic_worker(daemonic, transfer_manager):
    """THE REGRESSION. Before the worker type was named, this fell back to one stream every time
    and the 22 GB handover kept costing its full single-stream 422 s."""
    real, install = transfer_manager
    fake = install(_SdkShaped(real))
    blob = _Blob(DELIVERED_BYTES)

    C._fetch(blob, "/tmp/bundle.tar.gz")

    assert fake.worker_type == real.THREAD, "the fetch took the SDK default, which cannot run here"
    assert fake.pool_class is cf.ThreadPoolExecutor, fake.pool_class
    assert blob.plain is None, "it fell back to the single stream"
    assert len(fake.ranges) == DELIVERED_PARTS, len(fake.ranges)
    assert fake.max_in_flight > 1, (
        "the ranges ran one after another, so nothing was gained: "
        f"max in flight {fake.max_in_flight}")


def test_the_ranges_are_really_in_flight_together(daemonic, transfer_manager):
    """Eight ranges OPEN AT ONCE is the whole of the saving, so it is the thing asserted. The
    barrier inside the stand-in makes it a decision rather than a sample: all eight of the first
    wave must arrive before any may leave, and ranges that could only run one at a time would
    break it and fail this - a `max_in_flight > 1` check would pass on scheduling noise."""
    real, install = transfer_manager
    fake = install(_SdkShaped(real))
    blob = _Blob(DELIVERED_BYTES)

    C._fetch(blob, "/tmp/bundle.tar.gz")

    assert blob.plain is None, "the barrier broke and the fetch fell back to one stream"
    assert fake.parties == C._PARALLEL_DOWNLOAD_WORKERS, fake.parties
    assert fake.max_in_flight == C._PARALLEL_DOWNLOAD_WORKERS, fake.max_in_flight


def test_the_thread_path_pickles_no_client(daemonic, transfer_manager):
    """A secondary gain worth pinning. The PROCESS path has to serialise the storage client into
    each subprocess, which the SDK's own docstring calls "an approximation" that "may not capture
    every detail". The THREAD path shares the live client, so there is nothing to approximate."""
    real, install = transfer_manager
    fake = install(_SdkShaped(real))

    C._fetch(_Blob(DELIVERED_BYTES), "/tmp/bundle.tar.gz")

    assert fake.needs_pickling is False


def test_no_process_pool_is_constructed_anywhere_in_the_fetch(daemonic, transfer_manager,
                                                              monkeypatch):
    """Belt and braces for the thing the defect was: the explicit assertion the stream asked for.
    Any construction of a process pool on this path - by `_fetch`, by the SDK's pool mapping, or
    by anything either of them calls - is recorded here, and there must be none."""
    real, install = transfer_manager
    built: list[dict] = []
    watched = cf.ProcessPoolExecutor

    class _Watched(watched):
        def __init__(self, *args, **kwargs):
            built.append(dict(kwargs))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(cf, "ProcessPoolExecutor", _Watched)
    fake = install(_SdkShaped(real))

    C._fetch(_Blob(DELIVERED_BYTES), "/tmp/bundle.tar.gz")

    assert built == [], f"a process pool was built: {built}"
    assert fake.pool_class is cf.ThreadPoolExecutor


# ----------------------------------------------------------------- what the fix must not cost

def test_a_parallel_download_that_fails_still_fetches_the_bundle(daemonic, transfer_manager):
    """THE FALLBACK STAYS. It is what saved the delivery while this defect was live, and the mesh
    is never lost over the way its bytes travel."""
    real, install = transfer_manager

    class _Refusing(_SdkShaped):
        def download_chunks_concurrently(self, *_a, **_k):
            raise RuntimeError("ranges refused")

    install(_Refusing(real))
    blob = _Blob(DELIVERED_BYTES)

    C._fetch(blob, "/tmp/bundle.tar.gz")

    assert blob.plain == "/tmp/bundle.tar.gz", "nothing was fetched after the parallel path failed"


def test_an_except_handler_cannot_throw_on_a_blob_without_a_name(daemonic, transfer_manager):
    """The `label` fix stays too. A blob with no `name` once raised INSIDE the sizing handler, a
    second exception escaped `_fetch`, and seven tests across tests/unit/platform that asserted
    rc 0 or 1 read -3 instead. Here the fetch must still take the parallel path and name the
    destination in its place."""
    real, install = transfer_manager
    fake = install(_SdkShaped(real))

    class _Nameless(_Blob):
        def __init__(self):
            super().__init__(DELIVERED_BYTES)
            del self.name

        def reload(self):
            raise RuntimeError("no metadata")

    blob = _Nameless()
    C._fetch(blob, "/tmp/bundle.tar.gz")

    # unsizeable, so it is the single stream by design - and it got there without raising
    assert blob.plain == "/tmp/bundle.tar.gz"
    assert fake.worker_type is None, "an unsizeable blob was sent down the parallel path"


def test_a_small_object_builds_no_pool_at_all(daemonic, transfer_manager):
    """Below the floor nothing concurrent is set up, so the workspace archive beside the
    deliverable is unaffected by any of this."""
    real, install = transfer_manager
    fake = install(_SdkShaped(real))
    blob = _Blob(696 * 1024 * 1024)

    C._fetch(blob, "/tmp/workspace.tar.gz")

    assert blob.plain == "/tmp/workspace.tar.gz"
    assert fake.pool_class is None and fake.worker_type is None
