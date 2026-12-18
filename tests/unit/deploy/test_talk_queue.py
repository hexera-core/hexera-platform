# Responsibility: THE CHAT'S OWN QUEUE, END TO END (18 Dec): a message never waits for a geometry-check slot.
# Guards: the route, the fleet's and the compose stack's talk container, what stops and watches it, the fleet's
#   demand (queued + running turns wake a fleet at zero) and the running mark the publisher counts.
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
WORKER = REPO / "deploy" / "gcp" / "worker"
SCRIPTS = REPO / "deploy" / "gcp" / "scripts"
QUEUE = "engineer_talk"


def _publisher(monkeypatch, env: dict[str, str]):
    for key in ("QUEUE_NAME", "QUEUE_NAMES", "GEOMETRY_QUEUE_NAME", "TALK_QUEUE_NAME", "TALK_SLOTS_PER_INSTANCE"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location("queue_depth_publisher_talk", WORKER / "queue_depth_publisher.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_chat_turn_is_not_on_the_geometry_queue():
    from meshpipeline.adapters.pipeline_execution.celery_app import celery_app
    from meshpipeline.runtime import celery_worker
    routes = celery_app.conf.task_routes
    assert routes["worker.tasks.engineer_talk"] == {"queue": QUEUE}
    assert [t for t, r in routes.items() if r["queue"] == QUEUE] == ["worker.tasks.engineer_talk"]
    assert celery_worker.TALK_QUEUE == QUEUE
    # the part's first reading stays with the checks: it is work on the part, not an answer
    assert routes["worker.tasks.engineer_preread"] == {"queue": "geometry_checks"}


def test_every_vm_runs_a_talk_container_on_the_talk_queue_alone():
    startup = (WORKER / "startup.sh").read_text(encoding="utf-8")
    start = startup.index("docker run -d --name hexera-talk-worker ")
    block = startup[start:startup.index("\n\n", start)]
    assert f"--queues {QUEUE} " in block and "geometry_checks" not in block
    assert '--pool threads --concurrency "${TALK_WORKER_SLOTS}"' in block and "--prefetch-multiplier 1" in block
    assert "--hostname talk@%h" in block
    for needle in ('"${WORKER_IMAGE}"', "--env-file /etc/hexera/worker.env", '"${HEALTH_FLAGS[@]}"',
                   "-v /var/lib/hexera/workspaces:/srv/workspaces", "-v /var/lib/hexera/data:/srv/data",
                   "--restart always", '--stop-timeout "${GEOMETRY_STOP_TIMEOUT}"', '--hostname "${WORKER_HOSTNAME}"'):
        assert needle in block, needle
    assert startup.index("docker rm -f hexera-talk-worker") < start
    assert "md talk-worker-slots" in startup and "TALK_WORKER_SLOTS=128" in startup
    assert "hexera-talk-worker" in (WORKER / "shutdown.sh").read_text()
    assert "hexera-talk-worker:talk:" in (WORKER / "watchdog.sh").read_text()


def test_the_slots_are_one_number_from_the_template_to_the_demand():
    fleet = (SCRIPTS / "create-worker-fleet.sh").read_text()
    publisher = (SCRIPTS / "create-queue-depth-publisher.sh").read_text()
    assert 'TALK_WORKER_SLOTS="${TALK_WORKER_SLOTS:-128}"' in fleet
    assert '"talk-worker-slots=${TALK_WORKER_SLOTS}"' in fleet
    assert 'TALK_SLOTS_PER_INSTANCE="${TALK_WORKER_SLOTS:-128}"' in publisher
    manifest = (REPO / "deploy" / "gcp" / "cloud-run" / "queue-depth-job.yaml").read_text()
    for var in ("TALK_QUEUE_NAME", "TALK_SLOTS_PER_INSTANCE"):
        assert f"- name: {var}" in manifest and f"${{{var}}}" in manifest and var in publisher


def test_the_compose_stack_drains_the_talk_queue_too():
    services = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]
    command = " ".join(str(services["worker-talk"]["command"]).split())
    assert re.search(r"--queues\s+(\S+)", command).group(1) == QUEUE
    assert "--pool threads --concurrency 128" in command
    assert services["worker-talk"]["build"]["target"] == "pipeline"


class _Redis:
    def __init__(self, depths, keys):
        self.depths, self.keys, self.store = depths, keys, {}

    def llen(self, queue):
        return self.depths.get(queue, 0)

    def scan_iter(self, match, count):
        import fnmatch
        return iter([k for k in self.keys if fnmatch.fnmatchcase(k, match.replace("\\", ""))])

    def set(self, key, value, **_k):
        self.store[key] = value

    def get(self, key):
        return self.store.get(key)

    def delete(self, key):
        self.store.pop(key, None)

    def close(self):
        pass


def test_a_message_wakes_a_fleet_at_zero_and_a_running_turn_is_still_demand(monkeypatch):
    import sys
    import types

    from meshpipeline.adapters.pipeline_execution import geometry_running as gr
    env = {"QUEUE_NAME": "dev-x:simulation_jobs", "GEOMETRY_QUEUE_NAME": "dev-x:geometry_checks",
           "TALK_QUEUE_NAME": f"dev-x:{QUEUE}", "TALK_SLOTS_PER_INSTANCE": "8",
           "QUEUE_NAMES": f"dev-x:simulation_jobs,dev-x:geometry_checks,dev-x:{QUEUE}"}
    mod = _publisher(monkeypatch, env)
    assert mod.RUNNING_TALK_KEY_PATTERN == gr.RUNNING_TALK_KEY_TEMPLATE.format(task_id="*")

    def seen(depths, keys):
        client = _Redis(depths, keys)
        monkeypatch.setitem(sys.modules, "redis", types.SimpleNamespace(
            from_url=lambda *a, **k: client,
            exceptions=types.SimpleNamespace(TimeoutError=TimeoutError, ConnectionError=ConnectionError)))
        got = mod.observe("redis://broker", prefix="dev-x:", now=1000.0)
        sent = []
        monkeypatch.setattr(mod, "_access_token", lambda: "t")
        monkeypatch.setattr(mod, "build_demand_series", lambda *a, value=None, **k: sent.append(value) or {})
        monkeypatch.setattr(mod.urllib.request, "urlopen", lambda req, timeout=None: __import__("io").BytesIO(b"{}"))
        mod.publish(got["depths"], project_id="p", namespace="dev", location="z", running=got["running"],
                    checks_running=got["checks_running"], talks_running=got["talks_running"])
        return sent[0]
    assert seen({f"dev-x:{QUEUE}": 1}, []) == 1
    assert seen({}, ["dev-x:fleet:talk-running:engineer-talk-a", "fleet:talk-running:another-env"]) == 1
    # another instance is asked for once the chats fill half of this one's slots, before anybody could wait
    assert seen({f"dev-x:{QUEUE}": 2}, ["dev-x:fleet:talk-running:a", "dev-x:fleet:talk-running:b"]) == 1
    assert seen({f"dev-x:{QUEUE}": 3}, ["dev-x:fleet:talk-running:a", "dev-x:fleet:talk-running:b"]) == 2
    assert seen({}, []) == 0


def test_a_running_turn_takes_no_check_slot_in_the_count(monkeypatch):
    """The turn marks itself as a chat turn, so two turns no longer read as both check slots being busy."""
    from meshpipeline.adapters.pipeline_execution import celery as tasks
    from meshpipeline.adapters.pipeline_execution import geometry_running as gr
    from meshpipeline.application import engineer_chat
    client = _Redis({}, [])
    monkeypatch.setattr(gr, "_default_client", lambda: client)
    monkeypatch.setattr(gr, "_prefix", lambda: "")
    during = {}
    monkeypatch.setattr(engineer_chat, "run_talk", lambda **kw: during.update(client.store) or {"status": "done"})
    assert tasks.engineer_talk(session_id="s1", key="k1") == {"status": "done"}
    assert list(during) == ["fleet:talk-running:engineer-talk-s1-k1"] and client.store == {}
