# Responsibility: Keep each job's run log (contracts/run_log.py) in Redis: a capped, expiring list per job.
# Boundaries: storage only; the record shape and what is logged belong to the contract and its callers.
from __future__ import annotations

import json
from typing import Any

from meshpipeline.adapters._shared.redis_client import sync_client
from meshpipeline.redis_keys import k

#: the most records one job keeps (the newest win): a CRS run with the agent on says a few thousand things
JOB_KEEP = 20_000
#: a job's log outlives the job by a week, like its inference calls (adapters/inference_telemetry/redis.py)
JOB_TTL_S = 7 * 24 * 3600


def log_key(job_id: str) -> str:
    return k(f"job:{job_id}:run_log")


def seq_key(job_id: str) -> str:
    return k(f"job:{job_id}:run_log:seq")


class RedisRunLogStore:
    def __init__(self, client: Any = None) -> None:
        self._redis = client

    def _client(self):
        # cached: the CRS relay flushes every couple of seconds for the whole of a repair
        if self._redis is None:
            self._redis = sync_client()
        return self._redis

    def append(self, job_id: str, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        try:
            r = self._client()
            # the seqs first (INCRBY is atomic, so two writers - the worker and the reaper - never share one)
            last = int(r.incrby(seq_key(job_id), len(records)))
            first = last - len(records) + 1
            lines = [json.dumps({**rec, "seq": first + i}, default=str) for i, rec in enumerate(records)]
            p = r.pipeline()
            p.rpush(log_key(job_id), *lines)
            p.ltrim(log_key(job_id), -JOB_KEEP, -1)
            p.expire(log_key(job_id), JOB_TTL_S)
            p.expire(seq_key(job_id), JOB_TTL_S)
            p.execute()
        except Exception:
            # a dropped connection is not cached into every later call: the next append dials again
            self._redis = None
            raise

    def read(self, job_id: str, *, after: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        r = self._client()
        # WHERE seq `after` SITS. Seqs are contiguous and the list is trimmed from its head, so the record after
        # `after` is at about `after - first`. A seq taken whose push failed, or a push not yet landed, only makes
        # the guess EARLY (fewer records than seqs), and the seq filter below drops what was read too early.
        p = r.pipeline()
        p.llen(log_key(job_id))
        p.get(seq_key(job_id))
        length, last = p.execute()
        length, last = int(length or 0), int(last or 0)
        if length == 0:
            return []
        first = last - length + 1
        start = max(0, after - first + 1 - 64)
        out: list[dict[str, Any]] = []
        chunk = limit + 128
        while start < length and len(out) < limit:
            raw = r.lrange(log_key(job_id), start, start + chunk - 1) or []
            if not raw:
                break
            for item in raw:
                try:
                    rec = json.loads(item)
                except (TypeError, ValueError):
                    continue        # a malformed record must not hide the readable ones
                if isinstance(rec, dict) and int(rec.get("seq") or 0) > after:
                    out.append(rec)
                    if len(out) >= limit:
                        break
            start += len(raw)
        return out
