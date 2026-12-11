"""THE LEDGER (plan 2026-12-05, step 3): one row per broken file of a run, grouped by what still blocks it.

    python devtools/validation/v4_eval/ledger.py <run dir> [--arm ref|base] [--out ledger]

Reads every `rows.jsonl` under `<run dir>/<arm>/out` and writes `<out>.json` (a row per file) and `<out>.md`:

* the score: on rows that carry the TARGET (owner decision 2026-12-05, `out_target`) the headline is MESHES WITH
  HEXERA (valid + Hexera's own mesh pass `product_fea` + same part) and "all 4 panel members pass" is the secondary
  line (panel + diagnostics; not measured without CRS_PANEL_DIAGNOSTICS); on older / portable rows it is CLEAN
  (valid + every panel member + same part). Always beside it: the proxy (valid + gmsh_prod + same part) and a
  per-mesher pass count on the outputs;
* every file not clean: which members fail on the output and how, the defect classes found / left unrepaired,
  why the rest were skipped, the wall it spent and the model cost;
* groups: files keyed by the BLOCKER - the unrepaired defect classes (or the failing members' error kinds when the
  repair recorded none), largest group first.

Per-member verdicts need rows from 2026-12-05 on (`in_panel` / `out_panel`); older rows give counts only.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

#: the cheap proxy for Hexera's own mesh pass (`assemble.PROXY_MEMBER`)
OUR_MESHER = "gmsh_prod"
#: Hexera's own mesh pass, the member that decides `clean` in `product` mode (`assemble.TARGET_MEMBER`)
TARGET_MEMBER = "product_fea"


def load(run: Path, arm: str) -> list[dict]:
    rows: dict[str, dict] = {}
    for path in sorted((run / arm / "out").rglob("rows.jsonl")):
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("sha256") and row.get("name"):
                rows[row["sha256"]] = row  # the last row of a file wins (a retried shard)
    return list(rows.values())


def same_part_ok(row: dict) -> bool | None:
    sp = row.get("same_part") or {}
    verdict = sp.get("verdict") if isinstance(sp, dict) else None
    ver = row.get("verifier") or {}
    said = ver.get("same_part") if isinstance(ver, dict) else None
    if said is not None:  # the verifier wins (CRS rule 3)
        return bool(said)
    return None if verdict is None else verdict == "pass"


def _all4(row: dict, prefix: str, valid: bool) -> bool | None:
    """SECONDARY: valid + all 4 panel members pass. The row's own `<prefix>_panel4_pass` when written; a row without
    a target (portable mode, rows before 2026-12-05) has the four in its panel; None when they were not measured."""
    if row.get(f"{prefix}_panel4_pass") is not None:
        return bool(row[f"{prefix}_panel4_pass"])
    if row.get(f"{prefix}_target") is None and row.get("panel_size") == 4:
        n = row.get(f"{prefix}_panel_passes")
        return valid and n == 4
    return None


def entry(row: dict) -> dict:
    # 2026-12-05: the four-mesher picture is the proxy in `out_panel` plus the diagnostics (in portable mode and on
    # older rows `out_panel` alone holds all four); the target is Hexera's own mesh pass, `product_fea`
    out_panel = {**(row.get("out_panel") or {}), **(row.get("out_diagnostics") or {})}
    in_panel = {**(row.get("in_panel") or {}), **(row.get("in_diagnostics") or {})}
    target = row.get("out_target")
    valid = bool(row.get("out_valid"))
    same = same_part_ok(row)
    n, size = row.get("out_panel_passes"), row.get("panel_size")
    all4 = _all4(row, "out", valid)
    all4_same = None if all4 is None else (all4 and same is not False)
    hexera = None if target is None else (valid and target == "pass" and same is not False)
    # THE HEADLINE: meshes with Hexera when the row carries the target, else (older / portable rows) all four pass
    clean = hexera if hexera is not None else bool(valid and n is not None and n == size and same is not False)
    ours = out_panel.get(OUR_MESHER)
    with_us = valid and ours == "pass" and same is not False if out_panel else None
    failing = {m: v for m, v in out_panel.items() if v != "pass"}
    if target is not None and target != "pass":
        failing = {TARGET_MEMBER: target, **failing}
    blockers = sorted((row.get("classes_unrepaired") or {}).keys()) or sorted(
        {v.split("/", 1)[1] if "/" in v else v for v in failing.values()}) or (
        ["invalid_output"] if not valid else ["same_part_failed"] if same is False else [])
    return {"name": row["name"], "sha": row["sha256"][:12], "clean": clean, "meshes_with_us": with_us,
            "target": target, "in_target": row.get("in_target"), "meshes_with_hexera": hexera,
            "all4": all4_same, "in_all4": _all4(row, "in", bool(row.get("in_valid"))),
            "target_mode": row.get("target_mode"),
            "valid": valid, "same_part": same, "panel": f"{n}/{size}", "out_panel": out_panel,
            "in_panel": in_panel, "in_panel_passes": row.get("in_panel_passes"),
            "failing": failing, "blockers": blockers, "classes_found": row.get("classes_found") or {},
            "classes_unrepaired": row.get("classes_unrepaired") or {}, "skipped_why": row.get("skipped_why") or {},
            "wall_s": row.get("wall_s"), "model_usd": row.get("model_usd"), "finish": row.get("finish"),
            "in_clean": bool(row.get("in_clean"))}


def render(entries: list[dict], run: Path, arm: str) -> str:
    dev = [e for e in entries if not e["in_clean"]]
    clean = sum(bool(e["clean"]) for e in dev)
    per = Counter(m for e in dev for m, v in e["out_panel"].items() if v == "pass")
    have_members = any(e["out_panel"] for e in dev)
    targeted = [e for e in dev if e["target"] is not None]
    lines = [f"# Ledger: {run.name} ({arm})", "", f"broken inputs: {len(dev)}"]
    if targeted:
        # 2026-12-05: the headline is the TARGET verdict; the four-mesher panel is the secondary line
        all4 = [e for e in dev if e["all4"] is not None]
        lines += [f"MESHES WITH HEXERA (valid + Hexera's own mesh pass, {TARGET_MEMBER}, + same part): **{clean}**"
                  + (f" ({len(dev) - len(targeted)} rows carry no target and count by all 4 members)"
                     if len(targeted) < len(dev) else ""),
                  "all 4 panel members pass (secondary; valid + every member + same part): "
                  + (f"{sum(bool(e['all4']) for e in all4)} of {len(all4)} rows measured" if all4
                     else "not measured (no diagnostics on these rows)")]
    else:
        lines.append(f"clean (valid + every member + same part): **{clean}**")
    if have_members:
        lines.append(f"meshes with the proxy (valid + {OUR_MESHER} + same part): "
                     f"**{sum(bool(e['meshes_with_us']) for e in dev)}**")
        lines.append("outputs passing each member: " + ", ".join(f"{m} {n}" for m, n in sorted(per.items())))
    else:
        lines.append("(rows carry no per-member verdicts: run predates 2026-12-05)")
    groups: dict[str, list[dict]] = defaultdict(list)
    for e in dev:
        if not e["clean"]:
            groups[" + ".join(e["blockers"]) or "unknown"].append(e)
    lines += ["", "## Groups (what still blocks the file)", "", f"| blocker | files | meshes with {OUR_MESHER} | sha |",
              "|---|---|---|---|"]
    for key, members in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"| {key} | {len(members)} | {sum(bool(e['meshes_with_us']) for e in members)} | "
                     + " ".join(e["sha"] for e in members) + " |")
    lines += ["", "## Files not clean", "", "| sha | name | valid | panel | failing | unrepaired | skipped | wall s |",
              "|---|---|---|---|---|---|---|---|"]
    for e in sorted((e for e in dev if not e["clean"]), key=lambda e: (e["blockers"], e["sha"])):
        lines.append(f"| {e['sha']} | {e['name'].rsplit('/', 1)[-1][:40]} | {e['valid']} | {e['panel']} | "
                     + ", ".join(f"{m}:{v}" for m, v in sorted(e["failing"].items()))
                     + f" | {json.dumps(e['classes_unrepaired'])} | {json.dumps(e['skipped_why'])} | {e['wall_s']} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    p.add_argument("--arm", default="ref")
    p.add_argument("--out", type=Path)
    a = p.parse_args(argv)
    rows = load(a.run, a.arm)
    if not rows:
        print(f"no rows under {a.run / a.arm / 'out'}", file=sys.stderr)
        return 1
    entries = [entry(r) for r in rows]
    out = a.out or (a.run / f"ledger-{a.arm}")
    out.with_suffix(".json").write_text(json.dumps(entries, indent=1, sort_keys=True))
    out.with_suffix(".md").write_text(render(entries, a.run, a.arm))
    print(out.with_suffix(".md"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
