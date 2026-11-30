#!/usr/bin/env python3
# Responsibility: Turn a pip-audit JSON report into the tracking issue main's dependency audit keeps up to date.
# Owns: the issue's title and the wording of its body (one row per advisory).
# Boundaries: reads one report and prints; GitHub is called by the CI step around it, never from here.

# WHY AN ISSUE AND NOT A RED MAIN. An advisory published against a pin lands on nobody's commit: on
# main it used to fail the dependency audit, the gate, and therefore every deploy until somebody
# moved the pin (15 runs, the longest stretch Nov 14-19). On a pull request it still blocks - that
# is where a change can introduce one. On main it is reported here instead, so it is seen and owned
# without stopping a deploy that did not cause it.
from __future__ import annotations

import json
import sys
from pathlib import Path

TITLE = "Dependency audit: known vulnerabilities in main's pinned environment"


def advisories(report: dict) -> list[dict]:
    """One row per (package, advisory): name, version, id, aliases, fixed in."""
    rows = []
    for dep in report.get("dependencies") or []:
        for v in dep.get("vulns") or []:
            rows.append({"name": str(dep.get("name", "")), "version": str(dep.get("version", "")),
                         "id": str(v.get("id", "")), "aliases": [str(a) for a in v.get("aliases") or []],
                         "fixed": [str(f) for f in v.get("fix_versions") or []]})
    return sorted(rows, key=lambda r: (r["name"].lower(), r["id"]))


def body(rows: list[dict], *, sha: str, run_url: str) -> str:
    """The issue body: what the audit of `sha` found, newest run linked."""
    lines = [
        f"The dependency audit of `main` at `{sha[:12]}` found **{len(rows)}** known "
        f"{'vulnerability' if len(rows) == 1 else 'vulnerabilities'} ([run]({run_url})).",
        "",
        "On `main` this is a warning and does not block the deploy; on a pull request the audit still fails.",
        "Move the pin in `requirements/` (and `requirements/constraints.txt`) to a fixed version, then close this issue.",
        "",
        "| Package | Installed | Advisory | Also known as | Fixed in |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(f"| `{r['name']}` | {r['version']} | {r['id']} | {', '.join(r['aliases']) or '-'} "
                     f"| {', '.join(r['fixed']) or 'no fixed release yet'} |")
    lines += ["", "_Kept up to date by the `Dependency audit` lane of `ci.yml` (devtools/quality/audit_issue.py)._"]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    """audit_issue.py <report.json> <sha> <run url>: prints the body, or nothing (exit 1) when it found none.
    audit_issue.py --title: prints the issue's title."""
    if argv == ["--title"]:
        print(TITLE)
        return 0
    report, sha, run_url = argv
    try:
        rows = advisories(json.loads(Path(report).read_text()))
    except (OSError, ValueError) as exc:
        print(f"no readable pip-audit report at {report}: {exc}", file=sys.stderr)
        return 2
    if not rows:
        return 1
    sys.stdout.write(body(rows, sha=sha, run_url=run_url))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
