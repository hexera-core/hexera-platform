# Responsibility: Publish each queue's depth, and the pipeline queue's demand (queued + running) the MIG autoscaler scales on, as per-group series.
# Owns: the metric names, the monitored resource that identifies each series, and the values they report.
# Boundaries: it measures and publishes once per invocation; it decides nothing about scaling and never touches a job.
"""Publish Celery queue depth to Cloud Monitoring as a single per-group time series.

The autoscaler cannot see into Redis. It scales on a metric, so something has to
put the queue's depth where it can read it. That is all this does.

WHY IT IS NOT ON THE FLEET. The previous exporter ran as a systemd unit beside
each worker, which made the fleet the only writer of the number that wakes the
fleet: at zero instances nobody reports a backlog and the group can never come
back. Decision 4 of the build-out plan is scale-to-zero in dev, so the publisher
had to move off the instances it scales. It now runs as a Cloud Run job that
Cloud Scheduler invokes, and it publishes whether or not any worker exists.

WHY ONE SERIES, NOT ONE PER INSTANCE. Every instance used to publish the SAME
group-wide total against its own `gce_instance` resource, and the autoscaler
averaged those identical series - so a backlog of one job read as "one job per
worker" no matter how many workers there were, and the group jumped to max on any
backlog instead of scaling proportionally. A single writer has no instance to
attribute the number to, so it publishes against a `generic_task` resource that
names the deployment and the queue. The autoscaler reads it with
`--stackdriver-metric-single-instance-assignment`, which divides the total by the
work one instance can carry - the arithmetic the per-instance arrangement could
not do.

WHICH QUEUES. QUEUE_NAME is the queue whose series the autoscaler's filter names -
the simulation queue, where one queued job is one instance's worth of work. QUEUE_NAMES
lists every queue one run measures, one series each, told apart by the `task_id` label.
The geometry-check queue's depth is one of them, and its checks count towards the
DEMAND published on QUEUE_NAME's series (GEOMETRY CHECKS COUNT TOO, below).

WHAT THE VALUE MEANS. The length of the Redis list Celery routes a queue's
tasks to: work QUEUED, not work in flight. A task a worker has already picked up
is out of the list, so a lone running job reports depth 0. That is the right
signal for scaling UP and the WRONG one for scaling down.

WHAT THE AUTOSCALER READS INSTEAD: DEMAND. Shared dev, 2026-09-29: the fleet
scaled in three times in two hours (05:41, 06:39, 07:32 UTC), each time to its
floor of 1, because a burst of queued jobs had drained and the depth read 0 -
while three mesh jobs were running on the VMs it deleted. Every one of them was
failed half an hour later as "worker lost". So the scaling queue gets a second
metric, `worker_demand` = queued + RUNNING, and that is what the autoscaler's
filter names (create-queue-depth-publisher.sh). A running job is counted by its
execution fence - the Redis mirror of its PostgreSQL claim, one key per owned
job, kept alive by the owner's heartbeat and gone within one lease of the owner
going away (src/meshpipeline/persistence/lease.py) - so a VM whose worker died
stops being counted without anyone having to notice. The depth series stays
exactly as it was: the admin console charts it, and it still means "queued".

GEOMETRY CHECKS COUNT TOO (1 Nov). The check used to ride along as a depth series only, on the
argument that a check is seconds of work and an instance minutes away. Measured on shared dev it was
three to ten minutes of work a check, two at a time per instance, and a fleet that counted none of it
left a backlog of uploads waiting on two slots - and a fleet at zero would never have woken for one. So
the demand the autoscaler reads is now the larger of what each queue needs: the simulation queue's
queued + running jobs, and the instances the geometry checks need - their queued + running count
(one key per running check, adapters/pipeline_execution/geometry_running.py) over the check slots
every instance carries (GEOMETRY_SLOTS_PER_INSTANCE, deploy/gcp/worker/startup.sh), in jobs'
units (JOBS_PER_INSTANCE, the autoscaler's single-instance assignment). The larger, not the sum: every
instance carries its simulation slot and its check slots side by side, so a running mesh job and two
running checks share one machine.

CHAT TURNS COUNT THE SAME WAY (18 Dec). They left the check queue for `engineer_talk` and a container of their
own (TALK_SLOTS_PER_INSTANCE slots an instance), so a message sent to a fleet at zero still wakes it: the third
number demand() takes the largest of.

WHY IT FAILS LOUDLY. The old exporter swallowed every error because it ran in a
loop beside a worker and the next tick would try again. This runs once per
invocation, so a swallowed failure would be a silent success: the job would go
green while the metric went stale and the fleet stopped scaling. Every failure
exits non-zero, which Cloud Scheduler records and retries.

WHY THE STANDARD LIBRARY. Deployment promotes the validated application image and
never builds one, so this program travels to the job in its spec rather than
inside the image - and may only use what that image already has: python, the
redis client, and urllib against the metadata server. `google-cloud-monitoring`
is not in requirements/runtime.txt, so the metric is written over the Monitoring
REST API directly.
"""
from __future__ import annotations

import datetime
import json
import logging
import os
import urllib.error
import urllib.request

logger = logging.getLogger("queue_depth_publisher")

#: The queue depth per queue - what is WAITING. Charted by the admin console. Custom metrics live
#: under this prefix by rule.
METRIC_TYPE = "custom.googleapis.com/hexera/queue_depth"

#: What the autoscaler is pointed at: the scaling queue's jobs that need a worker NOW - queued plus
#: running. Sized on this, the group never shrinks below the number of jobs in flight.
DEMAND_METRIC_TYPE = "custom.googleapis.com/hexera/worker_demand"

#: The key every running job's execution fence lives under, inside the deployment's keyspace:
#: `<REDIS_KEY_PREFIX>jobs:<job id>:eventfence` (src/meshpipeline/events/channels.py
#: fence_key_for). Restated rather than imported because this program may use only the standard
#: library and the redis client; tests/unit/deploy/test_worker_scale_in.py holds the two together.
FENCE_KEY_PATTERN = "jobs:*:eventfence"

#: The deployment's Redis keyspace (Celery's global_keyprefix and every other key). Empty on shared
#: dev and production; `dev-<slug>:` in a personal environment sharing the same instance.
REDIS_KEY_PREFIX = os.environ.get("REDIS_KEY_PREFIX", "")

#: The Celery queue the fleet is SIZED on (celery_app.py task_routes): the simulation queue, where
#: one queued job is one instance's worth of work. Celery on a Redis broker stores a queue as a
#: Redis LIST under the queue's own name, so its depth is the list's length.
QUEUE_NAME = os.environ.get("QUEUE_NAME", "simulation_jobs")


#: The geometry-check queue (celery_app.py task_routes), under the deployment's prefix: its queued checks and
#: its running ones count towards demand (see the module text). Empty: no checks counted.
GEOMETRY_QUEUE_NAME = os.environ.get("GEOMETRY_QUEUE_NAME", "")
#: How many checks one instance runs at once (the geometry container's --concurrency in startup.sh), and how
#: many simulation jobs one instance is worth to the autoscaler (its single-instance assignment).
GEOMETRY_SLOTS_PER_INSTANCE = max(1, int(os.environ.get("GEOMETRY_SLOTS_PER_INSTANCE", "2") or 2))
JOBS_PER_INSTANCE = max(1, int(os.environ.get("JOBS_PER_INSTANCE", "1") or 1))
#: One key per RUNNING check, kept alive by the check's own worker - restated from
#: src/meshpipeline/adapters/pipeline_execution/geometry_running.py (this program may import nothing of the
#: application); tests/unit/deploy/test_geometry_check_queue.py holds the two together.
RUNNING_CHECK_KEY_PATTERN = "fleet:geometry-running:*"
#: The chat's queue, its slots on one instance (the talk container's --concurrency in startup.sh) and one key per
#: RUNNING turn: the same three things as the checks' above, from the same places. Empty queue name: none counted.
TALK_QUEUE_NAME = os.environ.get("TALK_QUEUE_NAME", "")
TALK_SLOTS_PER_INSTANCE = max(1, int(os.environ.get("TALK_SLOTS_PER_INSTANCE", "128") or 128))
RUNNING_TALK_KEY_PATTERN = "fleet:talk-running:*"


def demand(sim_queued: int, sim_running: int, geo_queued: int = 0, geo_running: int = 0, *,
           slots: int | None = None, jobs_per_instance: int | None = None, talk_queued: int = 0,
           talk_running: int = 0, talk_slots: int | None = None) -> int:
    """What the fleet must carry, in jobs: the simulation queue's queued + running, or the instances the
    geometry checks or the chat turns need (queued + running over the slots one instance has), whichever is
    most."""
    slots = max(1, int(slots if slots is not None else GEOMETRY_SLOTS_PER_INSTANCE))
    per = max(1, int(jobs_per_instance if jobs_per_instance is not None else JOBS_PER_INSTANCE))
    checks = max(0, int(geo_queued)) + max(0, int(geo_running))
    instances_for_checks = -(-checks // slots)
    talks = max(0, int(talk_queued)) + max(0, int(talk_running))
    # (HALF of them: the next instance is asked for while this one still has room, so no chat waits out its boot)
    per_vm = max(1, int(talk_slots if talk_slots is not None else TALK_SLOTS_PER_INSTANCE) // 2)
    instances_for_talks = -(-talks // per_vm)
    return max(max(0, int(sim_queued)) + max(0, int(sim_running)), instances_for_checks * per,
               instances_for_talks * per)


def running_checks(client, prefix: str = "", pattern: str = RUNNING_CHECK_KEY_PATTERN) -> int:
    """How many geometry checks (or what `pattern` names) are running right now: one key per running one (SCAN,
    never KEYS)."""
    return len(set(client.scan_iter(match=_glob_escape(prefix) + pattern, count=500)))


def _queues(scaling_queue: str, listed: str) -> list[str]:
    # The scaling queue FIRST and ALWAYS, whatever the list says: a QUEUE_NAMES that forgot it must
    # not silence the one series the autoscaler reads. Ordered and de-duplicated after that.
    names = [scaling_queue] + [q.strip() for q in listed.split(",") if q.strip()]
    return list(dict.fromkeys(names))


#: Every queue this run measures, comma-separated in the environment: QUEUE_NAME and whatever
#: rides along with it - the geometry-check queue, whose backlog is worth seeing where the fleet's
#: is. One series each, told apart by the `task_id` label below; the autoscaler's filter names
#: QUEUE_NAME's, whose DEMAND counts the geometry checks too (demand()). Unset, this is QUEUE_NAME
#: alone: exactly what the publisher did before the second queue existed.
QUEUE_NAMES = _queues(QUEUE_NAME, os.environ.get("QUEUE_NAMES", ""))

#: The `generic_task` labels that IDENTIFY the series. The autoscaler's filter has to select
#: exactly one time series, and these four are what it selects on, so they are deployment state
#: rather than defaults: two deployments in one project publish two distinct series, and one
#: deployment's two queues publish two more.
METRIC_NAMESPACE = os.environ.get("METRIC_NAMESPACE", "")
METRIC_LOCATION = os.environ.get("METRIC_LOCATION", "")
METRIC_JOB = "queue-depth"

_METADATA_ROOT = "http://metadata.google.internal/computeMetadata/v1/"


def _metadata(path: str) -> str:
    req = urllib.request.Request(_METADATA_ROOT + path, headers={"Metadata-Flavor": "Google"})
    with urllib.request.urlopen(req, timeout=5) as resp:  # noqa: S310 - fixed metadata host
        return resp.read().decode()


def _access_token() -> str:
    # The job's own runtime identity, from the metadata server. No key material is placed in the
    # spec, in an environment variable, or on any disk this program can reach.
    token = json.loads(_metadata("instance/service-accounts/default/token"))["access_token"]
    return str(token)


# HOW LONG A COLD CONNECTION IS ALLOWED TO TAKE, and why it is not 5 seconds.
#
# This job runs on Cloud Run with Direct VPC egress, and the network interface is attached when the
# task starts - the first connection out of a cold task pays for that. Measured against Memorystore
# over private service access, from this job's own image, service account and egress settings: 11.2
# seconds to complete the TCP handshake, then an immediate +PONG. The 5 seconds this used to allow
# was less than half of it, so the publisher failed roughly four runs in five and succeeded only
# when the interface happened to attach quickly.
#
# It went unnoticed because the environment it has always run in does not have this cost: shared
# dev's Memorystore predates the provisioning script, was built in DIRECT_PEERING mode, and its
# publisher runs every two minutes and is never cold.
#
# 30s is measured headroom over 11.2s, not a guess, and it is bounded by the job's own task
# timeout. READ timeout stays low: once connected, an LLEN that takes seconds means something is
# wrong and waiting longer will not fix it. The two are separated for that reason.
REDIS_CONNECT_TIMEOUT_SECONDS = 30
REDIS_READ_TIMEOUT_SECONDS = 5
REDIS_CONNECT_ATTEMPTS = 3


def queue_depths(redis_url: str, queues: list[str] | None = None) -> dict[str, int]:
    import redis

    queues = list(queues if queues is not None else QUEUE_NAMES)
    # RETRIED, because the cost above is paid once per cold task and is variable rather than fixed.
    # A generous timeout alone leaves the run dependent on a single attempt; three attempts make an
    # unusually slow attach a slow success instead of a failed deploy. The last failure is re-raised
    # so a genuinely unreachable broker still fails loudly, with the real exception.
    last: Exception | None = None
    for attempt in range(1, REDIS_CONNECT_ATTEMPTS + 1):
        client = redis.from_url(
            redis_url,
            socket_connect_timeout=REDIS_CONNECT_TIMEOUT_SECONDS,
            socket_timeout=REDIS_READ_TIMEOUT_SECONDS,
        )
        try:
            # ONE connection for every queue. The cold attach is paid per connection, so a second
            # queue is a second LLEN on the connection already open, not a second attach.
            return {queue: int(client.llen(queue)) for queue in queues}
        except (redis.exceptions.TimeoutError, redis.exceptions.ConnectionError) as exc:
            last = exc
            logger.warning(
                "redis connect attempt %d/%d failed: %s: %s",
                attempt, REDIS_CONNECT_ATTEMPTS, type(exc).__name__, exc,
            )
        finally:
            client.close()
    assert last is not None
    raise last


def queue_depth(redis_url: str, queue: str = QUEUE_NAME) -> int:
    return queue_depths(redis_url, [queue])[queue]


def _glob_escape(text: str) -> str:
    # A prefix is a literal; Redis MATCH is a glob. Escaped, a prefix holding `*`, `?` or `[`
    # still matches only its own keys.
    return "".join("\\" + ch if ch in "*?[]\\" else ch for ch in text)


def fence_pattern(prefix: str = "") -> str:
    return _glob_escape(prefix) + FENCE_KEY_PATTERN


def running_jobs(client, prefix: str = "") -> int:
    """How many jobs a worker owns right now: one execution fence per owned job.

    SCAN, never KEYS: this runs against a Memorystore instance other environments share, and KEYS
    would block it for every key it holds. A key seen twice while the keyspace resizes under the
    scan is counted once."""
    return len(set(client.scan_iter(match=fence_pattern(prefix), count=500)))


def _on_one_connection(redis_url: str, work):
    """Run `work(client)` on ONE connection, retried like queue_depths - the cold attach is paid once."""
    import redis

    last: Exception | None = None
    for attempt in range(1, REDIS_CONNECT_ATTEMPTS + 1):
        client = redis.from_url(
            redis_url,
            socket_connect_timeout=REDIS_CONNECT_TIMEOUT_SECONDS,
            socket_timeout=REDIS_READ_TIMEOUT_SECONDS,
        )
        try:
            return work(client)
        except (redis.exceptions.TimeoutError, redis.exceptions.ConnectionError) as exc:
            last = exc
            logger.warning(
                "redis connect attempt %d/%d failed: %s: %s",
                attempt, REDIS_CONNECT_ATTEMPTS, type(exc).__name__, exc,
            )
        finally:
            client.close()
    assert last is not None
    raise last


def measure(redis_url: str, queues: list[str] | None = None,
            prefix: str | None = None) -> tuple[dict[str, int], int]:
    """(depth per queue, running jobs) on ONE connection - the cold attach is paid once."""
    queues = list(queues if queues is not None else QUEUE_NAMES)
    prefix = REDIS_KEY_PREFIX if prefix is None else prefix

    def _work(client) -> tuple[dict[str, int], int]:
        depths = {queue: int(client.llen(queue)) for queue in queues}
        return depths, running_jobs(client, prefix)
    return _on_one_connection(redis_url, _work)


# ---------------------------------------------------------------------------------------------
# WORK WAITING AND NOBODY CONSUMING IT
#
# Shared dev, 2026-10-16 06:58 to 10-19: the geometry worker's broker connection hung, the queue
# filled, and nothing said so for three days - this publisher measured the backlog every two
# minutes and reported it as an ordinary number. A depth alone cannot tell "busy" from "nobody is
# there". So every live consumer keeps a key per queue it is actually consuming, refreshed only while
# its event loop is turning (src/meshpipeline/runtime/worker_liveness.py), and this counts them.
#
# GRACE BEFORE THE ALERT. A fleet scaled to zero has no consumer by design until the autoscaler
# brings a VM up - minutes of boot, docker install and image pull - so work waiting with nobody on
# it is normal for a while. The first run that sees it records the moment in Redis; the alert fires
# once it has lasted NO_CONSUMER_GRACE_SECONDS, and the mark is cleared as soon as a consumer is
# back or the queue is empty.
#
# IT NEVER FAILS THE RUN. This job is also what a deploy runs to prove the fleet's signal works, and
# a stranded queue is exactly when a deploy must not be blocked. The alert is an ERROR log line
# (structured, so Cloud Logging carries its severity) and a `queue_consumers` series per queue.
# ---------------------------------------------------------------------------------------------

#: Restated from src/meshpipeline/runtime/worker_liveness.py (this program may not import the
#: application); tests/unit/runtime/test_worker_liveness.py holds the two together.
PRESENCE_KEY_TEMPLATE = "fleet:consumers:{queue}:{node}"
UNCONSUMED_SINCE_TEMPLATE = "fleet:unconsumed-since:{queue}"
NO_CONSUMER_GRACE_SECONDS = 600
CONSUMERS_METRIC_TYPE = "custom.googleapis.com/hexera/queue_consumers"


def _bare_queue(prefix: str, queue: str) -> str:
    """The queue as a worker names it. QUEUE_NAMES carries the Redis KEY - `dev-<slug>:simulation_jobs`
    in a personal environment - but a worker's presence key holds celery's own queue name, which has
    no prefix. Matching on the key doubled the prefix, so every personal environment reported
    0 live consumers beside running workers (dev-areen, 29 Nov) and raised NO CONSUMER falsely."""
    return queue[len(prefix):] if prefix and queue.startswith(prefix) else queue


def presence_pattern(prefix: str, queue: str) -> str:
    bare = _bare_queue(prefix, queue)
    return _glob_escape(prefix + PRESENCE_KEY_TEMPLATE.format(queue=bare, node="")) + "*"


def consumer_counts(client, queues: list[str], prefix: str = "") -> dict[str, int]:
    """How many live consumers each queue has: one presence key per consumer, expiring by itself."""
    return {queue: len(set(client.scan_iter(match=presence_pattern(prefix, queue), count=500)))
            for queue in queues}


def stranded_queues(client, depths: dict[str, int], consumers: dict[str, int], *, prefix: str = "",
                    now: float, grace: float = NO_CONSUMER_GRACE_SECONDS) -> list[dict]:
    """The queues that have held waiting work with no consumer for longer than `grace` - and, for
    every queue, keep or clear the mark of when that started."""
    stranded = []
    for queue, depth in depths.items():
        key = prefix + UNCONSUMED_SINCE_TEMPLATE.format(queue=queue)
        if depth <= 0 or consumers.get(queue, 0) > 0:
            client.delete(key)
            continue
        # NX: the FIRST run to see it owns the moment; a day's expiry so a mark can never outlive
        # the deployment it was about.
        client.set(key, str(int(now)), nx=True, ex=86400)
        raw = client.get(key)
        since = float(raw) if raw not in (None, b"", "") else now
        waited = max(0.0, now - since)
        if waited >= grace:
            stranded.append({"queue": queue, "waiting": int(depth), "seconds": int(waited)})
        else:
            logger.warning("queue %s has %d task(s) waiting and no live consumer yet (%ds; this is an "
                           "alert after %ds - a fleet waking from zero takes minutes)",
                           queue, depth, int(waited), int(grace))
    return stranded


def observe(redis_url: str, queues: list[str] | None = None, prefix: str | None = None, *,
            now: float | None = None) -> dict:
    """Everything one run reports, on ONE connection. The consumer check is advisory: a failure in
    it is logged and the depths and demand are still returned, because those are what scale the
    fleet."""
    queues = list(queues if queues is not None else QUEUE_NAMES)
    prefix = REDIS_KEY_PREFIX if prefix is None else prefix
    moment = datetime.datetime.now(datetime.UTC).timestamp() if now is None else now

    def _work(client) -> dict:
        depths = {queue: int(client.llen(queue)) for queue in queues}
        running = running_jobs(client, prefix)
        checks = 0
        if GEOMETRY_QUEUE_NAME:
            try:
                checks = running_checks(client, prefix)
            except Exception as exc:  # noqa: BLE001 - the simulation demand still publishes
                logger.warning("could not count the running geometry checks (%s: %s)", type(exc).__name__, exc)
        talks = 0
        if TALK_QUEUE_NAME:
            try:
                talks = running_checks(client, prefix, RUNNING_TALK_KEY_PATTERN)
            except Exception as exc:  # noqa: BLE001 - the simulation demand still publishes
                logger.warning("could not count the running chat turns (%s: %s)", type(exc).__name__, exc)
        consumers: dict[str, int] | None = None
        stranded: list[dict] = []
        try:
            consumers = consumer_counts(client, queues, prefix)
            stranded = stranded_queues(client, depths, consumers, prefix=prefix, now=moment)
        except Exception as exc:  # noqa: BLE001 - see the docstring
            logger.warning("could not check the queues' consumers (%s: %s) - depths still published",
                           type(exc).__name__, exc)
        return {"depths": depths, "running": running, "checks_running": checks, "talks_running": talks,
                "consumers": consumers, "stranded": stranded}
    return _on_one_connection(redis_url, _work)


def report_stranded(stranded: list[dict], *, namespace: str) -> None:
    for item in stranded:
        message = (f"NO CONSUMER: queue {item['queue']} in {namespace} has {item['waiting']} task(s) "
                   f"waiting and no live worker has consumed it for {item['seconds'] // 60} min. "
                   f"Its workers are gone or stuck (a hung broker connection looks like this): check "
                   f"the fleet's VMs and their containers' health.")
        logger.error(message)
        # One structured line on stdout, so Cloud Logging records it at ERROR severity and an alert
        # can match on `jsonPayload.alert="queue_without_consumer"`.
        print(json.dumps({"severity": "ERROR", "alert": "queue_without_consumer",
                          "namespace": namespace, "message": message, **item}), flush=True)


def build_consumer_series(consumers: dict[str, int], *, project_id: str, namespace: str,
                          location: str, end_time: str) -> list[dict]:
    # The same resource labels as each queue's depth series, so "depth > 0 and consumers == 0" is one
    # alert condition across two metrics of one resource.
    series = build_time_series(consumers, project_id=project_id, namespace=namespace,
                               location=location, end_time=end_time)
    for item in series:
        item["metric"] = {"type": CONSUMERS_METRIC_TYPE}
    return series


def build_time_series(depths: dict[str, int], *, project_id: str, namespace: str, location: str,
                      end_time: str) -> list[dict]:
    # One series per queue. They differ in `task_id` and nothing else, which is what lets one
    # autoscaler filter select exactly one of them and a dashboard show them side by side.
    return [{
        "metric": {"type": METRIC_TYPE},
        "resource": {
            "type": "generic_task",
            "labels": {
                "project_id": project_id,
                "location": location,
                "namespace": namespace,
                "job": METRIC_JOB,
                "task_id": queue,
            },
        },
        "metricKind": "GAUGE",
        "valueType": "DOUBLE",
        "points": [{
            "interval": {"endTime": end_time},
            "value": {"doubleValue": float(depth)},
        }],
    } for queue, depth in depths.items()]


def build_demand_series(queued: int, running: int, *, queue: str, project_id: str,
                        namespace: str, location: str, end_time: str, value: int | None = None) -> dict:
    # The same resource labels as the scaling queue's depth series - the autoscaler's filter names
    # them exactly as before - under the demand metric type, valued queued + running (or `value`: the
    # demand with the geometry checks counted, see demand()).
    return {
        "metric": {"type": DEMAND_METRIC_TYPE},
        "resource": {
            "type": "generic_task",
            "labels": {
                "project_id": project_id,
                "location": location,
                "namespace": namespace,
                "job": METRIC_JOB,
                "task_id": queue,
            },
        },
        "metricKind": "GAUGE",
        "valueType": "DOUBLE",
        "points": [{
            "interval": {"endTime": end_time},
            "value": {"doubleValue": float(int(queued) + int(running) if value is None else int(value))},
        }],
    }


def publish(depths: dict[str, int], *, project_id: str, namespace: str, location: str,
            running: int | None = None, consumers: dict[str, int] | None = None,
            checks_running: int = 0, talks_running: int = 0) -> None:
    # ONE write for every series: the same timestamp on each, and one request where a request per
    # series would multiply the chance of two writes to one series arriving out of order.
    now = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    end_time = now.isoformat().replace("+00:00", "Z")
    series = build_time_series(depths, project_id=project_id, namespace=namespace,
                               location=location, end_time=end_time)
    if running is not None:
        geo_queued = depths.get(GEOMETRY_QUEUE_NAME, 0) if GEOMETRY_QUEUE_NAME else 0
        talk_queued = depths.get(TALK_QUEUE_NAME, 0) if TALK_QUEUE_NAME else 0
        series.append(build_demand_series(
            depths.get(QUEUE_NAME, 0), running, queue=QUEUE_NAME, project_id=project_id,
            namespace=namespace, location=location, end_time=end_time,
            value=demand(depths.get(QUEUE_NAME, 0), running, geo_queued, checks_running,
                         talk_queued=talk_queued, talk_running=talks_running)))
    if consumers is not None:
        series.extend(build_consumer_series(consumers, project_id=project_id, namespace=namespace,
                                            location=location, end_time=end_time))
    body = {"timeSeries": series}
    req = urllib.request.Request(
        f"https://monitoring.googleapis.com/v3/projects/{project_id}/timeSeries",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {_access_token()}",
                 "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310 - fixed API host
            resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        # Two publishers can land in the same few seconds - the deploy's first run and the
        # scheduled tick, which is every two minutes. Cloud Monitoring then refuses the later
        # point ("written more frequently than the maximum sampling period" / "out of order").
        # The series already holds a point from that moment, which is all a run is for.
        if exc.code == 400 and _is_concurrent_write(detail):
            logger.warning("another publisher wrote these series moments ago; keeping its point (%s)",
                           detail[:300])
            return
        raise RuntimeError(f"Cloud Monitoring refused the write: HTTP {exc.code}: {detail[:1000]}") from exc


def _is_concurrent_write(detail: str) -> bool:
    d = detail.lower()
    return ("more frequently than the maximum sampling period" in d
            or "points must be written in order" in d
            or "out of order" in d)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    redis_url = os.environ["REDIS_URL"]
    namespace = METRIC_NAMESPACE or os.environ["METRIC_NAMESPACE"]   # KeyError names what is missing
    location = METRIC_LOCATION or os.environ["METRIC_LOCATION"]
    project_id = _metadata("project/project-id")

    seen = observe(redis_url)
    depths, running, consumers = seen["depths"], seen["running"], seen["consumers"]
    checks = int(seen.get("checks_running") or 0)
    talks = int(seen.get("talks_running") or 0)
    publish(depths, project_id=project_id, namespace=namespace, location=location,
            running=running, consumers=consumers, checks_running=checks, talks_running=talks)
    report_stranded(seen["stranded"], namespace=namespace)
    for queue, depth in depths.items():
        logger.info("queue_depth=%d published for %s/%s (queue %s, %s live consumer(s))", depth,
                    namespace, location, queue,
                    "?" if consumers is None else consumers.get(queue, 0))
    geo_queued = depths.get(GEOMETRY_QUEUE_NAME, 0) if GEOMETRY_QUEUE_NAME else 0
    talk_queued = depths.get(TALK_QUEUE_NAME, 0) if TALK_QUEUE_NAME else 0
    logger.info("worker_demand=%d published for %s/%s (queue %s: %d queued + %d running; geometry checks: "
                "%d queued + %d running over %d slots an instance; chat turns: %d queued + %d running over %d)",
                demand(depths.get(QUEUE_NAME, 0), running, geo_queued, checks, talk_queued=talk_queued,
                       talk_running=talks), namespace, location, QUEUE_NAME,
                depths.get(QUEUE_NAME, 0), running, geo_queued, checks, GEOMETRY_SLOTS_PER_INSTANCE,
                talk_queued, talks, TALK_SLOTS_PER_INSTANCE)


if __name__ == "__main__":
    main()
