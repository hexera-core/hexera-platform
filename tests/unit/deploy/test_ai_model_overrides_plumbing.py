# Responsibility: Pin every AI role's per-personal-environment model settings from the deploy workflow to the worker env and the API service.
# Boundaries: static reads of the deploy workflow, lib.sh, create-worker-fleet.sh, create-api-service.sh and startup.sh, plus runs
# of lib.sh's resolve_ai_models under bash; nothing in the cloud is touched.
from __future__ import annotations

import subprocess
from pathlib import Path

from meshpipeline.settings import inventory

REPO = Path(__file__).parents[3]
SCRIPTS = REPO / "deploy" / "gcp" / "scripts"
WORKFLOW = (REPO / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
LIB = (SCRIPTS / "lib.sh").read_text(encoding="utf-8")
FLEET = (SCRIPTS / "create-worker-fleet.sh").read_text(encoding="utf-8")
API = (SCRIPTS / "create-api-service.sh").read_text(encoding="utf-8")
STARTUP = (REPO / "deploy" / "gcp" / "worker" / "startup.sh").read_text(encoding="utf-8")

#: every role whose model a personal environment may move: the route matrix, plus the chat writer
ROLES = [row[1] for row in inventory.ROUTE_MATRIX] + ["CHAT"]
PARTS = ("PROVIDER", "MODEL", "EFFORT")


def _settings() -> list[str]:
    return [f"{role}_{part}" for role in ROLES for part in PARTS]


def test_the_roles_cover_the_route_matrix_and_the_chat_writer():
    assert set(ROLES) == {"INTAKE", "CHAT", "BUILDER", "VISUAL_REVIEWER", "SEARCH_SUMMARIZER", "PLANNER",
                          "SHELL_FIXER"}
    declared = LIB[LIB.index("AI_MODEL_ROLES=("):].split(")", 1)[0]
    assert set(declared.removeprefix("AI_MODEL_ROLES=(").split()) == set(ROLES), (
        "lib.sh's AI_MODEL_ROLES and settings/inventory.py ROUTE_MATRIX disagree: a role would be left on its shipped model")
    for name in _settings():
        inventory.get(name)  # KeyError: not a declared setting, so nothing would read it


def test_the_workflow_names_each_roles_per_slug_variable_for_personal_environments_only():
    for name in _settings() + ["AI_MODEL_ALL"]:
        line = (f"      {name}: ${{{{ github.event.inputs.slug != '' && "
                f"vars[format('{name}_{{0}}', github.event.inputs.slug)] || '' }}}}")
        assert line in WORKFLOW, f"deploy.yml never reads the repository variable {name}_<SLUG>"


def test_the_worker_fleet_and_startup_carry_every_role_setting():
    assert FLEET.index("resolve_ai_models") < FLEET.index('("intake-provider=')
    for name in _settings() + ["DEEPSEEK_MODEL", "REVIEWER_MODEL"]:
        key = name.lower().replace("_", "-")
        assert f'WORKER_METADATA+=("{key}=${{{name}}}")' in FLEET, f"create-worker-fleet.sh never writes `{key}`"
        assert f'"{key}:{name}"' in STARTUP, f"startup.sh never turns `{key}` into {name}"


def test_the_api_is_given_every_stated_role_setting_and_may_drop_an_unstated_one():
    at = API.index("resolve_ai_models\n")
    assert 'AI_MODEL_SETTINGS+=("${_role}_PROVIDER" "${_role}_MODEL" "${_role}_EFFORT")' in API
    assert 'API_ENV_PAIRS+=("${_name}=${!_name}")' in API[at:]
    assert 'OPT_IN_DROPPABLE+=("${_name}")' in API[at:]
    # before the declared names are compared against the live service
    assert at < API.index("live_env_names=")
    # API_EXTRA_ENV (API only) may not state one of them a second time
    assert at < API.index('also states as an AI model setting')


def _resolve(env: dict[str, str]) -> tuple[int, dict[str, str], str]:
    names = " ".join(_settings() + ["DEEPSEEK_MODEL", "REVIEWER_MODEL"])
    script = (f"source {SCRIPTS / 'lib.sh'}\n"
              'die() { echo "$*" >&2; exit 3; }\n'
              "resolve_ai_models\n"
              f'for n in {names}; do [ -z "${{!n:-}}" ] || echo "$n=${{!n}}"; done\n')
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30,
                          env={"PATH": "/usr/bin:/bin", **env})
    out = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    return done.returncode, out, done.stderr


def test_nothing_stated_changes_nothing():
    rc, out, err = _resolve({})
    assert rc == 0, err
    assert out == {}


def test_one_variable_moves_every_role_and_a_per_role_one_wins():
    rc, out, err = _resolve({"AI_MODEL_ALL": "anthropic/claude-opus-5-5",
                             "BUILDER_MODEL": "gpt-5.6-terra", "PLANNER_EFFORT": "xhigh"})
    assert rc == 0, err
    for role in ROLES:
        if role == "BUILDER":
            continue
        assert out[f"{role}_PROVIDER"] == "anthropic"
        assert out[f"{role}_MODEL"] == "claude-opus-5-5"
    # the builder stated its own model, so its route is left to it (provider unstated = shipped)
    assert out["BUILDER_MODEL"] == "gpt-5.6-terra" and "BUILDER_PROVIDER" not in out
    assert out["PLANNER_EFFORT"] == "xhigh"
    # the job record names the models actually used
    assert out["DEEPSEEK_MODEL"] == "claude-opus-5-5" and out["REVIEWER_MODEL"] == "claude-opus-5-5"


def test_a_malformed_all_models_value_stops_the_deploy():
    for bad in ("claude-opus-5-5", "anthropic/", "/claude-opus-5-5"):
        rc, _, err = _resolve({"AI_MODEL_ALL": bad})
        assert rc == 3, f"AI_MODEL_ALL={bad!r} was accepted"
        assert "provider/model" in err
