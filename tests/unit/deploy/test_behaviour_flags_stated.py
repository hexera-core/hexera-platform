# Responsibility: Pin NODE-5 (no hidden off-switch): every behaviour flag in deploy/gcp/behaviour_flags.txt is a key of
# the provision job's env, no flag can evaluate to '' on any environment (a slug, shared dev, prod), and the deploy's own
# check fails any deploy that leaves one empty (D20). Pins the owner's values: SHELL_AI_FIX, FEA_LOCAL_REWORK and
# SHELL_LOCAL_REWORK 'on' (a slug variable may override), the mesh frame 'false', the trace 'safe' / 'false' (D21).
# Dev-areen, 18 Dec: CAD repair was off because no input stated it, and runs said "repair is off here" with nobody
# having chosen that.
# Boundaries: static reads of the deploy workflow and deploy scripts, plus the check script run in bash; nothing in the
# cloud is touched.
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[3]
WF = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
SCRIPTS = ROOT / "deploy" / "gcp" / "scripts"
CHECK = SCRIPTS / "check-behaviour-flags.sh"
API = (SCRIPTS / "create-api-service.sh").read_text(encoding="utf-8")
FLEET = (SCRIPTS / "create-worker-fleet.sh").read_text(encoding="utf-8")
STARTUP = (ROOT / "deploy" / "gcp" / "worker" / "startup.sh").read_text(encoding="utf-8")

#: flags the API never reads (grep under src/): the worker alone runs the shell AI fix loop
WORKER_ONLY = {"SHELL_AI_FIX"}


def _flags() -> list[str]:
    out = []
    for line in (ROOT / "deploy" / "gcp" / "behaviour_flags.txt").read_text(encoding="utf-8").splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            out.append(name)
    return out


def _provision_env() -> str:
    start = WF.index("\n  provision:")
    env = WF.index("\n    env:", start)
    return WF[env:WF.index("\n    steps:", env)]


def _value(name: str) -> str:
    """The flag's value in the provision env: the expression inside ${{ }}, or a quoted literal as-is."""
    m = re.search(rf"^      {name}: (.*)$", _provision_env(), re.M)
    assert m, f"{name} is not a key of the provision job's env"
    raw = m.group(1).strip()
    e = re.fullmatch(r"\$\{\{ (.*) \}\}", raw)
    return e.group(1) if e else raw


def _run(env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(CHECK)], env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env},
                          capture_output=True, text=True)


def test_every_listed_flag_is_a_provision_env_key():
    flags = _flags()
    assert len(flags) >= 8
    for name in flags:
        _value(name)


@pytest.mark.parametrize("name", _flags())
def test_no_flag_can_be_empty_on_any_environment(name):
    # A quoted literal, or an expression whose last fallback is a non-empty literal: `a && b || 'x'` is never ''.
    v = _value(name)
    assert re.fullmatch(r'"[^"]+"', v) or re.search(r"\|\| '[^']+'$", v), f"{name} may evaluate to '': {v}"


@pytest.mark.parametrize("name", ["SHELL_AI_FIX", "FEA_LOCAL_REWORK", "SHELL_LOCAL_REWORK"])
def test_the_local_changes_and_the_shell_ai_fix_are_on_everywhere_and_a_slug_may_override(name):
    assert _value(name) == (f"github.event.inputs.slug != '' && vars[format('{name}_{{0}}', github.event.inputs.slug)]"
                            " || 'on'")


def test_the_mesh_frame_is_off_everywhere_prod_included():
    # product rule: a mesh is shown only when it is done; no repository variable decides it
    assert _value("MESH_PROGRESSIVE_SNAPSHOT_ENABLED") == '"false"'
    assert "mesh_snapshots" not in WF


def test_the_trace_is_safe_and_raw_is_not_acknowledged_everywhere():
    # D21, the owner's decision
    assert _value("PUBLIC_TRACE_MODE") == '"safe"'
    assert _value("ALLOW_PUBLIC_RAW_TRACE") == '"false"'


@pytest.mark.parametrize("name", ["CAD_REPAIR_ENABLED", "CAD_REPAIR_REVIEW_ENABLED"])
def test_the_repair_switches_are_stated_false_never_empty(name):
    assert _value(name).endswith("|| 'false'")


def test_repair_is_on_by_default_on_a_personal_environment():
    block = WF[WF.index("      cad_repair:\n"):WF.index("      cad_repair_review:\n")]
    assert "default: true" in block
    assert "crs_v3" not in _value("CAD_REPAIR_ENABLED")      # the v3 set derives from crs_v3 alone, this from the target


def test_prod_and_shared_dev_still_state_repair_on():
    assert _value("CAD_REPAIR_ENABLED").startswith(
        "(needs.target.outputs.deployment_id == 'prod' || needs.target.outputs.deployment_id == 'dev' ||")


@pytest.mark.parametrize("name", _flags())
def test_every_flag_reaches_the_workers(name):
    key = name.lower().replace("_", "-")
    assert f'WORKER_METADATA+=("{key}=${{{name}}}")' in FLEET, f"create-worker-fleet.sh does not carry {name}"
    assert f'"{key}:{name}"' in STARTUP, f"startup.sh does not map {key} to {name}"


@pytest.mark.parametrize("name", [n for n in _flags() if n not in WORKER_ONLY])
def test_every_flag_the_api_reads_reaches_the_api(name):
    assert re.search(rf'"{name}=\$\{{{name}[:}}]', API), f"create-api-service.sh does not give the API {name}"


def test_api_extra_env_may_not_state_a_behaviour_flag_a_second_time():
    assert 'behaviour_flags.txt"' in API
    assert "API_EXTRA_ENV sets ${name}, which is a behaviour flag" in API


def test_the_check_runs_in_the_provision_job_before_the_deploy_on_every_environment():
    steps = WF[WF.index("\n    steps:", WF.index("\n  provision:")):]
    at = steps.index("- name: Every behaviour flag is stated")
    assert at < steps.index("- name: Install the deploy driver's host tools")
    assert "run: bash deploy/gcp/scripts/check-behaviour-flags.sh\n" in steps
    assert "check-behaviour-flags.sh \"" not in WF, "the check still takes a personal/shared argument"


@pytest.mark.parametrize("missing", ["SHELL_AI_FIX", "PUBLIC_TRACE_MODE", "MESH_PROGRESSIVE_SNAPSHOT_ENABLED"])
def test_a_deploy_with_an_unstated_flag_fails_naming_it(missing):
    env = dict.fromkeys(_flags(), "x")
    env.pop(missing)
    out = _run(env)
    assert out.returncode == 1 and f"::error::{missing} " in out.stdout


def test_an_empty_environment_fails_naming_every_flag():
    # there is no warn-only environment any more: shared dev and prod fail like a slug
    out = _run({})
    assert out.returncode == 1 and "::warning::" not in out.stdout
    for name in _flags():
        assert f"::error::{name} " in out.stdout


def test_a_fully_stated_deploy_passes():
    out = _run(dict.fromkeys(_flags(), "x"))
    assert out.returncode == 0 and "Every behaviour flag is stated." in out.stdout
