# Responsibility: Keep an unticked cad_simplify redeploy deployable - the live-setting check must read
#                 an unset opt-in as a stated intent to drop it - and keep the tick plumbed to the API,
#                 the worker fleet's metadata and the worker's env alike.
# Boundaries: runs the script's own droppable-list and check logic in bash; it calls no cloud.
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[3]
API = ROOT / "deploy" / "gcp" / "scripts" / "create-api-service.sh"
FLEET = ROOT / "deploy" / "gcp" / "scripts" / "create-worker-fleet.sh"
BOOT = ROOT / "deploy" / "gcp" / "worker" / "startup.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "deploy.yml"
FLAGS = ("CAD_SIMPLIFY_ENABLED",)


def _segment(start: str, end: str) -> str:
    text = API.read_text(encoding="utf-8")
    return text[text.index(start):text.index(end)]


def _undeclared(env: dict, live: list[str]) -> list[str]:
    """What the script's check would refuse to drop, for a live service carrying `live`."""
    lists = _segment("# UNTICKED IS A STATED INTENT TOO", "# The database this deployment migrated")
    loop = _segment("  undeclared=()", "  if [ ${#undeclared[@]} -gt 0 ]; then")
    script = "\n".join([
        "set -u", "DECLARED_ENV_NAMES=(SOMETHING_DECLARED)", "BILLING_OFF_DROPPABLE=()",
        lists, f"live_env_names='{chr(10).join(live)}'", loop,
        'printf "%s\\n" ${undeclared[@]+"${undeclared[@]}"}'])
    out = subprocess.run(["bash", "-c", script], env={"PATH": "/usr/bin:/bin", **env},
                         capture_output=True, text=True, check=True)
    return [line for line in out.stdout.splitlines() if line]


def test_an_unticked_redeploy_may_drop_the_simplify_flag_a_ticked_one_left():
    assert _undeclared({}, list(FLAGS)) == []


def test_a_ticked_deploy_still_declares_it_and_unrelated_drift_is_still_refused():
    # declared by API_ENV_PAIRS in the real script; here nothing declares it, so it shows up
    assert _undeclared({"CAD_SIMPLIFY_ENABLED": "true"}, list(FLAGS)) == list(FLAGS)
    assert _undeclared({}, ["SOMETHING_ELSE"]) == ["SOMETHING_ELSE"]


def test_the_tick_reaches_the_api_the_fleet_and_the_worker_env():
    wf = WORKFLOW.read_text(encoding="utf-8")
    # a personal opt-in only: neither shared dev nor production turns it on by itself
    line = next(x for x in wf.splitlines() if x.strip().startswith("CAD_SIMPLIFY_ENABLED:"))
    # keyed on the target, not the tick alone: a tick on a run aimed at shared dev or production states nothing there
    assert "needs.target.outputs.deployment_id != 'prod'" in line
    assert "needs.target.outputs.deployment_id != 'dev'" in line
    assert "inputs.cad_simplify && 'true' || ''" in line
    assert sum(1 for x in wf.splitlines() if x.strip().startswith("CAD_SIMPLIFY_ENABLED:")) == 1
    assert 'API_ENV_PAIRS+=("CAD_SIMPLIFY_ENABLED=${CAD_SIMPLIFY_ENABLED}")' in API.read_text(encoding="utf-8")
    assert 'WORKER_METADATA+=("cad-simplify-enabled=${CAD_SIMPLIFY_ENABLED}")' in FLEET.read_text(encoding="utf-8")
    assert '"cad-simplify-enabled:CAD_SIMPLIFY_ENABLED"' in BOOT.read_text(encoding="utf-8")


def test_the_api_never_carries_the_simplify_choice_to_an_older_fleet():
    # with the tick on, the API puts the customer's simplification choice in every dispatch: an older fleet refuses an
    # unknown key, so `app` with `cad_simplify` must bring `fleet` along
    wf = WORKFLOW.read_text(encoding="utf-8")
    assert "DISPATCH_CAD_SIMPLIFY: ${{ github.event.inputs.cad_simplify }}" in wf
    start = wf.index('            if [ -n "${DISPATCH_SLUG:-}" ] && [ "${DISPATCH_CAD_SIMPLIFY:-false}" = "true" ]')
    guard = wf[start:wf.index("            fi\n", start) + len("            fi\n")]

    def ok(app: str, fleet: str, simplify: str, slug: str = "raymond") -> bool:
        script = f'_app="{app}"; _fleet="{fleet}"\n{guard}\necho fine'
        out = subprocess.run(["bash", "-c", script], env={"PATH": "/usr/bin:/bin", "DISPATCH_CAD_SIMPLIFY": simplify,
                                                          "DISPATCH_SLUG": slug},
                             capture_output=True, text=True)
        return out.returncode == 0 and "fine" in out.stdout
    assert not ok("true", "false", "true")
    assert ok("true", "true", "true") and ok("true", "false", "false") and ok("false", "false", "true")
    # shared dev and production (no slug) never turn the setting on, so the tick there refuses nothing
    assert ok("true", "false", "true", slug="")


def test_the_reviewer_runs_in_shadow_wherever_simplification_is_on_and_reaches_the_worker():
    wf = WORKFLOW.read_text(encoding="utf-8")
    line = next(x for x in wf.splitlines() if x.strip().startswith("CAD_SIMPLIFY_REVIEWER:"))
    # shadow only - recorded, never acted on - and only where simplification itself is on (never shared dev or prod)
    assert "'shadow'" in line and "'live'" not in line
    assert "needs.target.outputs.deployment_id != 'prod'" in line and "needs.target.outputs.deployment_id != 'dev'" in line
    assert "inputs.cad_simplify" in line
    assert 'WORKER_METADATA+=("cad-simplify-reviewer=${CAD_SIMPLIFY_REVIEWER}")' in FLEET.read_text(encoding="utf-8")
    assert '"cad-simplify-reviewer:CAD_SIMPLIFY_REVIEWER"' in BOOT.read_text(encoding="utf-8")


def test_the_cfd_simplification_runs_in_shadow_wherever_simplification_is_on_and_reaches_the_worker():
    wf = WORKFLOW.read_text(encoding="utf-8")
    line = next(x for x in wf.splitlines() if x.strip().startswith("CAD_SIMPLIFY_CFD:"))
    # shadow only - checked and recorded, never acted on - and only where simplification is on (never shared dev or prod)
    assert "'shadow'" in line and "'live'" not in line
    assert "needs.target.outputs.deployment_id != 'prod'" in line and "needs.target.outputs.deployment_id != 'dev'" in line
    assert "inputs.cad_simplify" in line
    assert 'WORKER_METADATA+=("cad-simplify-cfd=${CAD_SIMPLIFY_CFD}")' in FLEET.read_text(encoding="utf-8")
    assert '"cad-simplify-cfd:CAD_SIMPLIFY_CFD"' in BOOT.read_text(encoding="utf-8")
