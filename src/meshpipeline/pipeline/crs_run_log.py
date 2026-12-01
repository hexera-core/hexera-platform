# Responsibility: Tie a job's CAD repair to its run log: every CRS engine event the repair emits (in this process, or
#                 read back from the v5 child's event log) goes to the job's run log while the repair runs.
# Owns: `start` (listen and relay) and the stop function it returns.
# Boundaries: diagnostics only. Never raises, never changes what the repair does or decides.
# Collaborates with: cad/repair_v5/events.py (the listener seam), contracts/run_log.py (CrsRelay, the store),
#                    pipeline/repair_attempt.py (the one caller).
from __future__ import annotations

import logging
from collections.abc import Callable

logger = logging.getLogger(__name__)


def start(job_id: str) -> Callable[[], None]:
    """Relay this process's CRS events into `job_id`'s run log until the returned function is called.

    ONE JOB PER PROCESS: the engine's listeners are process-wide, and a pipeline worker process runs one job at a
    time (Celery prefork), so every event heard here is this job's."""
    try:
        from meshpipeline.cad.repair_v5 import events as EV
        from meshpipeline.contracts import run_log

        relay = run_log.CrsRelay(str(job_id)).start()
        EV.add_listener(relay.push)
        run_log.record(job_id, "crs", "crs_relay_start")
    except Exception:  # noqa: BLE001 - a run log that cannot start costs nothing
        logger.debug("crs run log: could not start for job_id=%s", job_id, exc_info=True)
        return lambda: None

    def stop() -> None:
        try:
            EV.remove_listener(relay.push)
            relay.stop()
            run_log.record(job_id, "crs", "crs_relay_end", events=relay.count)
        except Exception:  # noqa: BLE001
            logger.debug("crs run log: stop failed for job_id=%s", job_id, exc_info=True)

    return stop
