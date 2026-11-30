# Responsibility: Verify the dependency audit blocks a pull request, warns on main, and keeps one tracking issue.
# Boundaries: reads ci.yml and runs devtools/quality/audit_issue.py on hand-written pip-audit reports; no network.
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "devtools" / "quality" / "audit_issue.py"
CI = REPO / ".github" / "workflows" / "ci.yml"

REPORT = {"dependencies": [
    {"name": "urllib3", "version": "1.26.4", "vulns": [
        {"id": "PYSEC-2021-108", "fix_versions": ["1.26.5"], "aliases": ["CVE-2021-33503"], "description": "x"}]},
    {"name": "Flask", "version": "2.0.0", "vulns": []},
    {"name": "opentelemetry-api", "version": "1.0", "vulns": [
        {"id": "GHSA-aaaa", "fix_versions": [], "aliases": [], "description": "y"}]},
], "fixes": []}


def _job() -> dict:
    return yaml.safe_load(CI.read_text())["jobs"]["dependency-scan"]


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


def test_the_audit_runs_on_pull_requests_and_blocks_there():
    job = _job()
    assert "full_ci" not in job["if"], "the audit no longer runs on pull requests"
    audit = next(s for s in job["steps"] if s.get("id") == "audit")
    # failing on a pull request is the verdict; elsewhere it is a warning
    assert audit["continue-on-error"] == "${{ github.event_name != 'pull_request' }}"


def test_on_main_a_finding_goes_to_the_tracking_issue_and_never_on_a_pull_request():
    job = _job()
    report = next(s for s in job["steps"] if "audit_issue.py --title" in (s.get("run") or ""))
    assert "github.event_name != 'pull_request'" in report["if"]
    assert job["permissions"] == {"contents": "read", "issues": "write"}


def test_the_issue_lists_each_advisory_once_with_its_fix(tmp_path):
    p = tmp_path / "audit.json"
    p.write_text(json.dumps(REPORT))
    r = _run(str(p), "0123456789abcdef", "https://example/run/1")
    assert r.returncode == 0, r.stderr
    rows = [ln for ln in r.stdout.splitlines() if ln.startswith("| `")]
    assert rows == [
        "| `opentelemetry-api` | 1.0 | GHSA-aaaa | - | no fixed release yet |",
        "| `urllib3` | 1.26.4 | PYSEC-2021-108 | CVE-2021-33503 | 1.26.5 |",
    ]
    assert "**2** known vulnerabilities" in r.stdout and "`0123456789ab`" in r.stdout
    assert "does not block the deploy" in r.stdout


def test_a_clean_report_opens_nothing(tmp_path):
    p = tmp_path / "audit.json"
    p.write_text(json.dumps({"dependencies": [{"name": "a", "version": "1", "vulns": []}], "fixes": []}))
    r = _run(str(p), "sha", "url")
    assert r.returncode == 1 and r.stdout == ""


def test_the_title_is_one_fixed_string():
    assert _run("--title").stdout.strip() == "Dependency audit: known vulnerabilities in main's pinned environment"
