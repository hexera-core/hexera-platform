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


#: KEYS[1] the list, KEYS[2] the seq counter; ARGV[1] keep, ARGV[2] ttl, ARGV[3..] the records' JSON objects. Each
#: record gets the next seq spliced in as its first key (the bytes Python produced are otherwise untouched, as in
#: adapters/event_stream/redis.py: a cjson round trip would turn `[]` into `{}`).
_APPEND_LUA = """
local n = #ARGV - 2
local last = redis.call('INCRBY', KEYS[2], n)
local first = last - n + 1
for i = 3, #ARGV do
  local body = string.sub(ARGV[i], 2)
  local sep = ','
  if body == '}' then sep = '' end
  redis.call('RPUSH', KEYS[1], '{"seq":' .. (first + i - 3) .. sep .. body)
end
redis.call('LTRIM', KEYS[1], -tonumber(ARGV[1]), -1)
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]))
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[2]))
return last
"""

#: a best-effort log never waits long on Redis
SOCKET_TIMEOUT_S = 2.0


class RedisRunLogStore:
    def __init__(self, client: Any = None) -> None:
        self._redis = client

    def _client(self):
        # cached: the CRS relay flushes every couple of seconds for the whole of a repair
        if self._redis is None:
            self._redis = sync_client(socket_timeout=SOCKET_TIMEOUT_S, socket_connect_timeout=SOCKET_TIMEOUT_S)
        return self._redis

    def append(self, job_id: str, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        try:
            # ONE SCRIPT: the seqs and the push are atomic, so the list's order IS seq order and a reader that has
            # seen seq N has seen every seq below it (two writers - the worker and the reaper - never interleave)
            bodies = [json.dumps({k: v for k, v in rec.items() if k != "seq"}, default=str) for rec in records]
            self._client().eval(_APPEND_LUA, 2, log_key(job_id), seq_key(job_id), str(JOB_KEEP), str(JOB_TTL_S),
                                *bodies)
        except Exception:
            # a dropped connection is not cached into every later call: the next append dials again
            self._redis = None
            raise

    def read(self, job_id: str, *, after: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        r = self._client()
        # WHERE seq `after` SITS. Seqs are contiguous (the append script takes them and pushes in one step) and the
        # list is trimmed from its head, so the record after `after` is at `after - first`. Read a little early
        # anyway (a trim between the two reads); the seq filter below drops what was read too early.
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
