#!/usr/bin/env python3
"""The honest-metric table for two sides of a paired run: REF against BASE on the same files.

    # paired commits (crs_subset.py): the v5 rows of two runs
    python devtools/validation/v4_eval/subset_compare.py --a REF=<run dir>/out:v5 --b BASE=<run dir>/out:v5 \\
        --dev-split <dev.json> --clean-split <clean.json> [--md table.md] [--json table.json]
    # paired arms (nightly_wave.sh): v5 against search_ai in ONE run
    python devtools/validation/v4_eval/subset_compare.py --a v5=<out>:v5 --b search_ai=<out>:search_ai ...

A side is `<label>=<out dir>:<arm>`; its rows are every `*/shard-*/rows.jsonl` (else `rows.partial.jsonl`) under the
out dir for that arm, and its exclusions every `EXCLUDED.json`. Every row goes through report.py's own row contract
(`report._row_from_dict`), so a row the report would refuse is counted as refused here, never as a result.

What it prints, and nothing else as a headline (BRIEF, "Honest metric"):
  * repaired X of N broken, per side: input broken, output valid + every panel member passes, and still the same
    part (CRS rule 3: the verifier, else `verdict.same_part`; `report.ArmRow.repaired`), with the old rule's count
    (`repaired_v0`: not gaming-flagged) beside it. N counts the dev files with a CONCLUSIVE row whose input is broken; an input-clean
    dev file is never counted;
  * per-file flips: dev files repaired on one side and conclusive but not repaired on the other, named;
  * clean-control regressions: clean-split files whose input was clean and whose output is not (must be 0);
  * inconclusive: rows marked inconclusive, EXCLUDED files, and files with no row at all, per side and split;
  * deviation spread of the repaired files (report.repaired_block: buckets, median, max, needs review > 0.1 mm);
  * CRS rule 7, each its own named list: repair gains (against the other side), rule-flips, verifier rescues and
    verifier vetoes (`report.rule_lists`), and the standing set's rotation swaps (the dev split's `rotations`).
"""
from __future__ import annotations

import argparse
import glob
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for p in (str(REPO / "src"), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import report  # noqa: E402 - needs the paths above


@dataclass
class Side:
    label: str
    out: Path
    arm: str
    rows: dict[str, Any] = field(default_factory=dict)       # sha256 -> report.ArmRow
    excluded: dict[str, dict] = field(default_factory=dict)  # sha256 -> EXCLUDED entry
    refused: dict[str, str] = field(default_factory=dict)    # sha256 -> why report.py refused the row


def parse_side(spec: str) -> Side:
    label, _, rest = spec.partition("=")
    out, _, arm = rest.rpartition(":")
    if not label or not out or not arm:
        raise SystemExit(f"a side is <label>=<out dir>:<arm>, not {spec!r}")
    return Side(label, Path(out), arm)


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def load(side: Side) -> Side:
    """The side's rows for its arm: a shard's rows.jsonl when it finished, else its rows.partial.jsonl."""
    for shard in sorted(glob.glob(str(side.out / "*" / "shard-*"))):
        d = Path(shard)
        if (d / "rows.jsonl").is_file():
            raw = _jsonl(d / "rows.jsonl")
        elif (d / "rows.json").is_file():
            raw = json.loads((d / "rows.json").read_text())
        elif (d / "rows.partial.jsonl").is_file():
            raw = _jsonl(d / "rows.partial.jsonl")
        else:
            raw = []
        for r in raw:
            if r.get("arm") != side.arm:
                continue
            try:
                side.rows[r["sha256"]] = report._row_from_dict(r)
            except report.ReportRefused as exc:
                side.refused[r["sha256"]] = str(exc)
        if (d / "EXCLUDED.json").is_file():
            for e in json.loads((d / "EXCLUDED.json").read_text()):
                if e.get("arm") == side.arm:
                    side.excluded.setdefault(e["sha256"], e)
    return side


def split_files(path: Path) -> dict[str, dict]:
    return {f["sha256"]: f for f in json.loads(path.read_text())["files"]}


def status(side: Side, sha: str) -> str:
    """One word per (side, file): repaired / unrepaired / clean_in / inconclusive / excluded / refused / missing."""
    if sha in side.rows:
        r = side.rows[sha]
        if r.inconclusive:
            return "inconclusive"
        if r.in_clean:
            return "clean_in"
        return "repaired" if r.repaired else "unrepaired"
    if sha in side.refused:
        return "refused"
    if sha in side.excluded:
        return "excluded"
    return "missing"


def summarize(side: Side, dev: dict[str, dict], clean: dict[str, dict], other: Side | None = None) -> dict[str, Any]:
    conclusive = [side.rows[s] for s in dev if s in side.rows and not side.rows[s].inconclusive]
    block = report.repaired_block(conclusive)
    lists = report.rule_lists(conclusive, baseline=other.rows if other is not None else None)
    words = {s: status(side, s) for s in dev}
    cwords = {s: status(side, s) for s in clean}
    regressions = sorted(s for s in clean if s in side.rows and not side.rows[s].inconclusive
                         and side.rows[s].in_clean and not side.rows[s].clean)
    drift = sorted(s for s in clean if s in side.rows and not side.rows[s].inconclusive and not side.rows[s].in_clean)
    def count(w: dict[str, str], k: str) -> int:
        return sum(1 for v in w.values() if v == k)
    return {
        "label": side.label, "arm": side.arm, "out": str(side.out),
        "headline": block["headline"], "repaired": block["repaired"], "broken": block["broken"],
        "repaired_old_rule": block["repaired_old_rule"], "clean_but_not_same_part": block["clean_but_not_same_part"],
        "delivered_with_reported_change": block["delivered_with_reported_change"],
        "same_part": lists,
        "clean_but_gaming_flagged": block["clean_but_gaming_flagged"], "needs_review": block["needs_review"],
        "deviation_mm": block["deviation_mm"], "review_above_mm": block["review_above_mm"],
        "dev_input_clean": count(words, "clean_in"),
        "dev_unmeasured": {k: count(words, k) for k in ("inconclusive", "excluded", "refused", "missing")},
        "clean_files": len(clean), "clean_conclusive": sum(1 for v in cwords.values() if v == "clean_in"),
        "clean_regressions": regressions, "clean_label_drift": drift,
        "clean_unmeasured": {k: count(cwords, k) for k in ("inconclusive", "excluded", "refused", "missing")},
        "refused_rows": dict(sorted(side.refused.items())),
        "excluded_reasons": {s[:12]: str(e.get("reason", ""))[:120] for s, e in sorted(side.excluded.items())
                             if s in dev or s in clean},
    }


def flips(a: Side, b: Side, dev: dict[str, dict]) -> list[dict]:
    """Dev files whose status differs between the sides, the measured flips (repaired <-> unrepaired) first."""
    out = []
    for s, f in sorted(dev.items(), key=lambda kv: kv[1]["name"]):
        sa, sb = status(a, s), status(b, s)
        if sa == sb:
            continue
        measured = {sa, sb} == {"repaired", "unrepaired"}
        out.append({"sha12": s[:12], "name": f["name"], a.label: sa, b.label: sb, "measured_flip": measured,
                    "direction": ("gain" if sa == "repaired" else "loss") if measured else "status"})
    return sorted(out, key=lambda x: (not x["measured_flip"], x["direction"], x["name"]))


def _dev_line(d: dict) -> str:
    dv = d["deviation_mm"]
    if not d["repaired"]:
        return "no repaired files"
    med = "-" if dv["median"] is None else f"{dv['median']:.3g}"
    mx = "-" if dv["max"] is None else f"{dv['max']:.3g}"
    nz = ", ".join(f"{k}: {v}" for k, v in dv["buckets"].items() if v)
    return f"median {med} mm, max {mx} mm; {nz or 'none measured'}; unmeasured {dv['unmeasured']}"


def markdown(title: str, sa: dict, sb: dict, fl: list[dict], n_dev: int, rotations: list[dict] | None = None) -> str:
    a, b = sa["label"], sb["label"]
    def unm(d: dict) -> str:
        return ", ".join(f"{k} {v}" for k, v in d.items() if v) or "0"
    gains = sum(1 for f in fl if f["measured_flip"] and f["direction"] == "gain")
    losses = sum(1 for f in fl if f["measured_flip"] and f["direction"] == "loss")
    lines = [f"# {title}", "",
             f"| | {a} ({sa['arm']}) | {b} ({sb['arm']}) |", "|---|---|---|",
             f"| **repaired of broken** (clean + same part or verifier rescue) | **{sa['repaired']} of {sa['broken']}** "
             f"| **{sb['repaired']} of {sb['broken']}** |",
             f"| repaired under the old rule (not gaming-flagged) | {sa['repaired_old_rule']} | {sb['repaired_old_rule']} |",
             f"| delivered with reported change (clean, same-part failed, verifier did not rescue) "
             f"| {sa['delivered_with_reported_change']} | {sb['delivered_with_reported_change']} |",
             f"| dev files in the subset | {n_dev} | {n_dev} |",
             f"| dev input clean (not counted) | {sa['dev_input_clean']} | {sb['dev_input_clean']} |",
             f"| dev unmeasured (inconclusive / excluded / refused / missing) | {unm(sa['dev_unmeasured'])} "
             f"| {unm(sb['dev_unmeasured'])} |",
             f"| repaired that would wait for review (> {sa['review_above_mm']:g} mm) | {sa['needs_review']} "
             f"| {sb['needs_review']} |",
             f"| deviation spread (repaired) | {_dev_line(sa)} | {_dev_line(sb)} |",
             f"| **clean-control regressions** (must be 0) | **{len(sa['clean_regressions'])}** of "
             f"{sa['clean_files']} | **{len(sb['clean_regressions'])}** of {sb['clean_files']} |",
             f"| clean control unmeasured | {unm(sa['clean_unmeasured'])} | {unm(sb['clean_unmeasured'])} |",
             f"| clean label drift (input judged broken) | {len(sa['clean_label_drift'])} "
             f"| {len(sb['clean_label_drift'])} |",
             "",
             f"**Per-file flips ({a} vs {b}):** {gains} gained, {losses} lost, "
             f"{sum(1 for f in fl if not f['measured_flip'])} status changes (one side unmeasured or input-clean).", ""]
    if fl:
        lines += [f"| file | {a} | {b} | |", "|---|---|---|---|"]
        lines += [f"| {f['sha12']} `{f['name']}` | {f[a]} | {f[b]} | {f['direction']} |" for f in fl]
        lines.append("")
    lines += ["**Same part (CRS rule 7): repair gains, rule-flips, verifier rescues and vetoes, and the outputs delivered "
              "with a reported change, each listed apart.**", ""]
    for d in (sa, sb):
        lines += report.same_part_lines(d["label"], d["same_part"]) + [""]
    lines += ["**Standing-set rotation swaps:**", ""] + report.rotations_lines(rotations or []) + [""]
    for d in (sa, sb):
        for s in d["clean_regressions"]:
            lines.append(f"- REGRESSION ({d['label']}): clean-control {s[:12]} came out not clean")
        for s, why in d["refused_rows"].items():
            lines.append(f"- refused row ({d['label']}): {s[:12]}: {why[:200]}")
        for s, why in d["excluded_reasons"].items():
            lines.append(f"- excluded ({d['label']}): {s}: {why}")
    return "\n".join(lines).rstrip() + "\n"


def compare(a: Side, b: Side, dev_split: Path, clean_split: Path, title: str) -> tuple[str, dict]:
    dev, clean = split_files(dev_split), split_files(clean_split)
    load(a)
    load(b)
    sa, sb = summarize(a, dev, clean, other=b), summarize(b, dev, clean, other=a)
    fl = flips(a, b, dev)
    rotations = report.rotations_of(json.loads(Path(dev_split).read_text()))
    body = {"title": title, "dev_split": str(dev_split), "clean_split": str(clean_split), "dev_files": len(dev),
            "sides": [sa, sb], "flips": fl, "rotations": rotations}
    return markdown(title, sa, sb, fl, len(dev), rotations), body


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--a", required=True, help="<label>=<out dir>:<arm> (REF)")
    p.add_argument("--b", required=True, help="<label>=<out dir>:<arm> (BASE)")
    p.add_argument("--dev-split", type=Path, required=True)
    p.add_argument("--clean-split", type=Path, required=True)
    p.add_argument("--title", default="CRS v5 paired run: honest metric")
    p.add_argument("--md", type=Path, default=None)
    p.add_argument("--json", type=Path, default=None)
    a = p.parse_args(argv)
    md, body = compare(parse_side(a.a), parse_side(a.b), a.dev_split, a.clean_split, a.title)
    if a.md:
        a.md.write_text(md)
    if a.json:
        a.json.write_text(json.dumps(body, indent=1, sort_keys=True, default=str) + "\n")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
