# Responsibility: Pin D5: an app deploy without `fleet` fails when a stated behaviour flag differs from what the worker
# group's current template carries, naming each flag and saying to tick fleet; with `fleet`, without the API, or with
# no worker group, it passes. The workflow runs the check in the provision job after gcloud is set up.
# Boundaries: drives deploy/gcp/scripts/check-worker-flags-agree.sh against a fake gcloud on PATH; nothing in the
# cloud is touched, and the fake records every call so a mutation would show.
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[3]
CHECK = ROOT / "deploy" / "gcp" / "scripts" / "check-worker-flags-agree.sh"
WF = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")

_FAKE_GCLOUD = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "${FAKE_CALLS:?}"
case "$*" in
  *"instance-groups managed describe"*)
    if [ -n "${FAKE_MIG_ERR:-}" ]; then echo "${FAKE_MIG_ERR}" >&2; exit 1; fi
    case "$*" in
      *"versions[0].instanceTemplate"*) printf '%s\n' "${FAKE_TEMPLATE_URL:-}" ;;
      *"value(instanceTemplate)"*) printf '%s\n' "${FAKE_TEMPLATE_URL:-}" ;;
      *) echo "workers" ;;
    esac ;;
  *"instance-templates describe"*)
    [ -n "${FAKE_TEMPLATE_JSON:-}" ] || exit 1
    printf '%s\n' "${FAKE_TEMPLATE_JSON}" ;;
  *) exit 2 ;;
esac
"""


def _flags() -> list[str]:
    out = []
    for line in (ROOT / "deploy" / "gcp" / "behaviour_flags.txt").read_text(encoding="utf-8").splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            out.append(name)
    return out


STATED = dict.fromkeys(_flags(), "on")


def _template(values: dict[str, str]) -> str:
    items = [{"key": "startup-script", "value": "#!/bin/bash\necho multi-line\n"}]
    items += [{"key": k.lower().replace("_", "-"), "value": v} for k, v in values.items()]
    return json.dumps({"name": "workers-tpl-abc", "properties": {"metadata": {"items": items}}})


def _run(tmp_path: Path, *, components: str, template: str | None = None, mig_err: str = "",
         stated: dict | None = None, mig: str = "workers") -> tuple[subprocess.CompletedProcess, list[str]]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    gcloud = bindir / "gcloud"
    gcloud.write_text(_FAKE_GCLOUD, encoding="utf-8")
    gcloud.chmod(0o755)
    calls = tmp_path / "calls.log"
    calls.touch()
    env = {
        "PATH": f"{bindir}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "GCP_PROJECT_ID": "fake-proj",
        "WORKER_MIG": mig,
        "WORKER_MIG_ZONE": "us-central1-a",
        "DEPLOY_COMPONENTS": components,
        "FAKE_CALLS": str(calls),
        "FAKE_TEMPLATE_URL": "https://compute.googleapis.com/compute/v1/projects/fake-proj/global/"
                             "instanceTemplates/workers-tpl-abc",
        "FAKE_MIG_ERR": mig_err,
        **(STATED if stated is None else stated),
    }
    if template is not None:
        env["FAKE_TEMPLATE_JSON"] = template
    out = subprocess.run(["bash", str(CHECK)], env=env, capture_output=True, text=True)
    return out, calls.read_text().splitlines()


def test_an_app_deploy_whose_workers_already_agree_passes(tmp_path):
    out, calls = _run(tmp_path, components="images,migrate,console,admin", template=_template(STATED))
    assert out.returncode == 0, out.stdout + out.stderr
    assert "already run every stated behaviour flag" in out.stdout
    assert all(" describe " in f" {c} " for c in calls), calls


def test_an_app_deploy_without_fleet_fails_naming_each_differing_flag(tmp_path):
    workers = dict(STATED, SHELL_AI_FIX="off", PUBLIC_TRACE_MODE="raw")
    out, _ = _run(tmp_path, components="images,storage,migrate", template=_template(workers))
    assert out.returncode == 1
    assert "::error::SHELL_AI_FIX: this deploy states 'on', but the workers" in out.stdout
    assert "::error::PUBLIC_TRACE_MODE:" in out.stdout and "run 'raw'" in out.stdout
    assert "CAD_REPAIR_ENABLED" not in out.stdout
    assert "Tick fleet to roll the workers onto these values." in out.stdout


def test_a_flag_the_workers_carry_no_value_for_counts_as_different(tmp_path):
    workers = {k: v for k, v in STATED.items() if k != "ALLOW_PUBLIC_RAW_TRACE"}
    out, _ = _run(tmp_path, components="images", template=_template(workers))
    assert out.returncode == 1
    assert "::error::ALLOW_PUBLIC_RAW_TRACE:" in out.stdout and "carry no value" in out.stdout


@pytest.mark.parametrize("components", ["images,queue,workers", "all", ""])
def test_a_deploy_that_rolls_the_fleet_needs_no_check(tmp_path, components):
    out, calls = _run(tmp_path, components=components, template=_template({}))
    assert out.returncode == 0 and calls == []


def test_a_deploy_that_leaves_the_api_alone_needs_no_check(tmp_path):
    out, calls = _run(tmp_path, components="console,admin", template=_template({}))
    assert out.returncode == 0 and calls == []


def test_no_fleet_or_no_group_yet_passes(tmp_path):
    out, calls = _run(tmp_path, components="images", mig="")
    assert out.returncode == 0 and calls == []
    out, _ = _run(tmp_path, components="images",
                  mig_err="ERROR: (gcloud.compute.instance-groups.managed.describe) Could not fetch resource:\n"
                          " - The resource 'projects/fake-proj/zones/us-central1-a/instanceGroupManagers/workers'"
                          " was not found")
    assert out.returncode == 0 and "No worker group" in out.stdout


def test_a_group_or_template_it_cannot_read_fails_closed(tmp_path):
    out, _ = _run(tmp_path, components="images", mig_err="ERROR: Required 'compute.instanceGroupManagers.get' permission")
    assert out.returncode == 1 and "Tick fleet to roll the workers onto these values." in out.stdout
    out, _ = _run(tmp_path, components="images", template=None)
    assert out.returncode == 1 and "Could not read the worker template" in out.stdout


def test_the_workflow_runs_it_after_gcloud_is_set_up_and_before_the_deploy():
    steps = WF[WF.index("\n    steps:", WF.index("\n  provision:")):]
    at = steps.index("- name: The API and the workers state the same behaviour flags")
    assert steps.index("uses: google-github-actions/setup-gcloud@") < at
    assert at < steps.index("- name: Provision the deployment (deploy/gcp/scripts/deploy.sh, non-interactive)")
    block = steps[at:steps.index("\n\n", at)]
    assert "DEPLOY_COMPONENTS: ${{ needs.target.outputs.components }}" in block
    assert "run: bash deploy/gcp/scripts/check-worker-flags-agree.sh" in block
