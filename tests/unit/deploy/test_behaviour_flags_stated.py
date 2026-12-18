# Responsibility: Pin NODE-5 (no hidden off-switch): every behaviour flag in deploy/gcp/behaviour_flags.txt is a key of
# the provision job's env, a personal environment can never leave one empty, and the deploy's own check fails a slug
# deploy that does (shared dev and prod are warned, never changed). Dev-areen, 18 Dec: CAD repair was off because no
# input stated it, and runs said "repair is off here" with nobody having chosen that.
# Boundaries: static reads of the deploy workflow plus the check script run in bash; nothing in the cloud is touched.
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[3]
WF = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")
CHECK = ROOT / "deploy" / "gcp" / "scripts" / "check-behaviour-flags.sh"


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


def _expr(name: str) -> str:
    m = re.search(rf"^      {name}: \$\{{\{{ (.*) \}}\}}$", _provision_env(), re.M)
    assert m, f"{name} is not a key of the provision job's env"
    return m.group(1)


def _run(personal: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(CHECK), personal], env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env},
                          capture_output=True, text=True)


def test_every_listed_flag_is_a_provision_env_key():
    flags = _flags()
    assert len(flags) >= 6
    for name in flags:
        _expr(name)


@pytest.mark.parametrize("name", ["CAD_REPAIR_ENABLED", "CAD_REPAIR_REVIEW_ENABLED"])
def test_the_repair_switches_are_stated_false_never_empty(name):
    assert _expr(name).endswith("|| 'false'")


@pytest.mark.parametrize("name,default", [("FEA_LOCAL_REWORK", "off"), ("SHELL_LOCAL_REWORK", "on"),
                                          ("SHELL_AI_FIX", "off")])
def test_a_slug_without_its_variable_states_the_shipped_default(name, default):
    assert _expr(name) == (f"github.event.inputs.slug != '' && (vars[format('{name}_{{0}}', github.event.inputs.slug)]"
                           f" || '{default}') || ''")


def test_repair_is_on_by_default_on_a_personal_environment_and_a_v3_posture_turns_it_on():
    block = WF[WF.index("      cad_repair:\n"):WF.index("      cad_repair_review:\n")]
    assert "default: true" in block
    assert "needs.target.outputs.crs_v3 != ''" in _expr("CAD_REPAIR_ENABLED")


def test_prod_and_shared_dev_values_are_unchanged():
    # NODE-5 changes no shared value: prod and shared dev still state repair on
    assert _expr("CAD_REPAIR_ENABLED").startswith(
        "(needs.target.outputs.deployment_id == 'prod' || needs.target.outputs.deployment_id == 'dev' ||")


def test_the_check_runs_in_the_provision_job_before_the_deploy():
    steps = WF[WF.index("\n    steps:", WF.index("\n  provision:")):]
    at = steps.index("- name: Every behaviour flag is stated")
    assert at < steps.index("- name: Install the deploy driver's host tools")
    assert "check-behaviour-flags.sh \"${{ github.event.inputs.slug != '' && 'true' || 'false' }}\"" in steps


def test_a_slug_deploy_with_an_unstated_flag_fails_naming_it():
    env = {name: "x" for name in _flags()}
    env.pop("SHELL_AI_FIX")
    out = _run("true", env)
    assert out.returncode == 1 and "SHELL_AI_FIX" in out.stdout and "::error::" in out.stdout


def test_shared_dev_and_prod_are_warned_never_failed():
    out = _run("false", {})
    assert out.returncode == 0 and "::warning::CAD_REPAIR_ENABLED" in out.stdout


def test_a_fully_stated_deploy_passes():
    out = _run("true", {name: "x" for name in _flags()})
    assert out.returncode == 0 and "Every behaviour flag is stated." in out.stdout
