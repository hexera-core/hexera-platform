"""Reintroduce one defect at a time into a COPY of the tree and record how many tests fail.

Every run carries `-p probe_import`, which asserts FROM INSIDE the pytest process that the code
under test came out of the copy. A run whose probe fails is reported INVALID and never counted: a
measurement against the live tree is what made the 2026-12-02 proof void.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BASE = Path("/tmp/mutlane/base")
PY = "/home/rehaan/hexera-platform-semi/.venv/bin/python"

TARGETS = {
    "measure": ("src/meshpipeline/engines/bodyfit/measure.py", "measure.py.pristine"),
    "engine": ("devtools/semiconductor/bodyfit_engine_three.py", "engine.py.pristine"),
}

FILES = {
    "arith": "tests/unit/engines/test_the_face_arithmetic_is_vectorised_and_bit_identical.py",
    "stage": "tests/unit/engines/test_a_stage_that_starts_reports_that_it_ended.py",
}

#: What each file's run must have LOADED for its result to mean anything. The arithmetic file
#: imports `measure` at module level; the stage file loads the devtool in a fixture, and the
#: devtool imports `measure` itself.
REQUIRE_SEEN = {
    "arith": "meshpipeline.engines.bodyfit.measure",
    "stage": "bodyfit_engine_three,meshpipeline.engines.bodyfit.measure",
}

#: Tests FAILING ON THE UNMUTATED TREE, so not caused by any mutation here. Subtracted from every
#: row and never chased. Empty as of 2026-12-02 17:30, when the last entry
#: (`test_the_root_mesh_stage_says_what_makes_it_expensive`, which asserted the old `2.5 h` price
#: after ROOT_FACES_PER_S was re-measured to 4,928,052 faces/s) was fixed by its own lane. Check it
#: against your own control run before you trust a row: a stale entry here is subtracted from a
#: denominator AND from a catch, which reads as one fewer of both.
KNOWN_FAIL = {
    "arith": set(),
    "stage": set(),
}

D = []


def defect(name, target, *edits):
    D.append({"name": name, "target": target, "edits": list(edits)})


# ---------------------------------------------------------------- measure.py (the arithmetic)
defect(
    "newell-replaced-by-np-sum", "measure",
    ("""            N = np.zeros((len(rows), 3))
            for q in range(nv):
                A = V[:, q, :]
                B = V[:, (q + 1) % nv, :]
                N[:, 0] += (A[:, 1] - B[:, 1]) * (A[:, 2] + B[:, 2])
                N[:, 1] += (A[:, 2] - B[:, 2]) * (A[:, 0] + B[:, 0])
                N[:, 2] += (A[:, 0] - B[:, 0]) * (A[:, 1] + B[:, 1])
""",
     """            N = np.zeros((len(rows), 3))
            Vn = np.roll(V, -1, axis=1)
            N[:, 0] = ((V[:, :, 1] - Vn[:, :, 1]) * (V[:, :, 2] + Vn[:, :, 2])).sum(axis=1)
            N[:, 1] = ((V[:, :, 2] - Vn[:, :, 2]) * (V[:, :, 0] + Vn[:, :, 0])).sum(axis=1)
            N[:, 2] = ((V[:, :, 0] - Vn[:, :, 0]) * (V[:, :, 1] + Vn[:, :, 1])).sum(axis=1)
"""))

defect(
    "centroid-is-the-first-vertex", "measure",
    ("            cent[s0 + rows] = V.mean(axis=1)\n",
     "            cent[s0 + rows] = V[:, 0, :]\n"))

defect(
    "only-quads-handled", "measure",
    ("""        for nv in np.unique(grp):
            nv = int(nv)
            rows = np.nonzero(grp == nv)[0]
""",
     """        for nv in np.unique(grp):
            nv = int(nv)
            if nv != 4:
                continue
            rows = np.nonzero(grp == nv)[0]
"""))

defect(
    "parallel-fallback-silent-again", "measure",
    ("""    except Exception as e:  # noqa: BLE001 - any failure to parallelise falls back to answering slowly
        _note_parallel_fallback("the process pool raised", exc=e, workers=workers,
                                chunks=len(chunks))
        return None
""",
     """    except Exception:  # noqa: BLE001
        return None
"""))

defect(
    "offsets-guard-removed", "measure",
    ("""    if first < 0:
        # A NEGATIVE FIRST IS A WRAPPED RANGE, NOT A SHORT ONE, and it is the one case the old
        # per-face loop was SILENT about. MEASURED 2026-12-02 against a retyped copy of that loop
        # on 10 mixed faces, numpy 1.26.4 in WSL: `first=-1, count=3` raised nothing. `off[-1]` is
        # the LAST offset, so `conn[off[-1]:off[0]]` is an empty slice, and the face came back with
        # an all-NaN centroid and a zero area vector behind two RuntimeWarnings nobody reads
        # ("Mean of empty slice.", "invalid value encountered in divide"). NaN clears every bar in
        # `gates.py`, so this is refused here rather than wrapped.
        raise ValueError(f"face index {first} is negative, so it would read the offsets from the "
                         f"END of the list and come back as an empty vertex slice with a NaN "
                         f"centroid. A wrapped range is not a result")
""", ""),
    ("""    if first + count + 1 > len(off):
        # A RANGE THE OFFSETS DO NOT COVER IS AN ERROR, not a result. Here the per-face loop raised
        # IndexError, which was at least loud; a numpy slice silently comes back SHORT, and a short
        # slice would leave the tail of `cent` and `nvec` at the zeros they were initialised to -
        # faces at the origin with no area, which `offaxis_share` and `cell_from_patch_areas` would
        # then average in without a word.
        raise ValueError(f"faces [{first}, {first + count}) need {first + count + 1} offsets and "
                         f"{len(off)} were given. A short offset list is not a result: the faces "
                         f"past its end would read as zero-area faces at the origin")
""", ""))

defect(
    "zero-area-guard-removed", "measure",
    ("    unit = nvec / np.where(area[:, None] > 0, area[:, None], 1.0)\n",
     "    unit = nvec / area[:, None]\n"))

defect(
    "block-argument-ignored", "measure",
    ("    step = max(1, int(block))\n",
     "    step = max(1, int(FACE_BLOCK))\n"))

defect(
    "face-block-one-so-per-face-again", "measure",
    (re.compile(r"^FACE_BLOCK = [\d_]+$", re.M), "FACE_BLOCK = 1"))

# ---------------------------------------------------------------- the driver (the stage lines)
defect(
    "stage-end-report-removed", "engine",
    ("""        print(f"{self.label:<{_COL}} {tail}", flush=True)
        return False
""",
     """        if exc_type is not None:
            print(f"{self.label:<{_COL}} {tail}", flush=True)
        return False
"""))

defect(
    "elapsed-from-time-of-day", "engine",
    ("        self.elapsed = _now() - self._t0\n",
     "        self.elapsed = time.time() - self._t0\n"))

defect(
    "the-clock-itself-is-time-of-day", "engine",
    ("    return time.monotonic()\n", "    return time.time()\n"))

defect(
    "a-raise-leaves-a-dangling-start-line", "engine",
    ("""        else:
            tail = (f"FAILED after {_secs(self.elapsed)}: "
                    f"{exc_type.__name__}: {str(exc).splitlines()[0][:110] if str(exc) else ''}")
""",
     """        else:
            return False
"""))

defect(
    "pool-finding-not-reported", "engine",
    ("        wall_stage.say(_pool_finding(wall_stage, nw, err))\n",
     "        pass  # DEFECT: the finding is measured and never said\n"))

defect(
    "rate-floor-removed-a-microsecond-stage-quotes-a-rate", "engine",
    ("""            if self.units and self.elapsed >= RATE_MIN_S:
                tail += (f", {self.units:,} {self.unit}{src} at "
                         f"{self.units / self.elapsed:,.0f} {self.unit}/s")
            elif self.units:
                tail += f", {self.units:,} {self.unit}{src}"
""",
     """            if self.units:
                tail += (f", {self.units:,} {self.unit}{src} at "
                         f"{self.units / self.elapsed:,.0f} {self.unit}/s")
"""))

defect(
    "rate-never-quoted-at-all", "engine",
    ("""            if self.units and self.elapsed >= RATE_MIN_S:
                tail += (f", {self.units:,} {self.unit}{src} at "
                         f"{self.units / self.elapsed:,.0f} {self.unit}/s")
            elif self.units:
                tail += f", {self.units:,} {self.unit}{src}"
""",
     """            if self.units:
                tail += f", {self.units:,} {self.unit}{src}"
"""))


SUMMARY = re.compile(r"(\d+) (passed|failed|error|errors|skipped)")


def restore() -> None:
    for rel, pristine in TARGETS.values():
        shutil.copyfile(BASE / pristine, BASE / rel)


def apply_one(d: dict) -> None:
    rel, _ = TARGETS[d["target"]]
    p = BASE / rel
    src = p.read_text(encoding="utf-8")
    for old, new in d["edits"]:
        if isinstance(old, re.Pattern):
            src, n = old.subn(new, src)
        else:
            n = src.count(old)
            src = src.replace(old, new)
        if n != 1:
            raise SystemExit(f"{d['name']}: an anchor matched {n} time(s), not once")
    p.write_text(src, encoding="utf-8")


def run(which: str) -> dict:
    env = dict(os.environ)
    env["MUT_EXPECT_ROOT"] = str(BASE)
    env["PYTHONPATH"] = f"{BASE}/src:{BASE}"
    env["MUT_REQUIRE_SEEN"] = REQUIRE_SEEN[which]
    cp = subprocess.run(
        [PY, "-m", "pytest", FILES[which], "-q", "--tb=no", "-rf",
         "-p", "no:cacheprovider", "-p", "probe_import"],
        cwd=str(BASE), env=env, capture_output=True, text=True, timeout=900)
    out = cp.stdout + cp.stderr
    if "PROBE-FAIL" in out or "INTERNALERROR" in out:
        return {"valid": False, "out": out[-1500:]}
    counts = {k: 0 for k in ("passed", "failed", "error", "skipped")}
    tail = out.splitlines()[-1] if out.splitlines() else ""
    for num, word in SUMMARY.findall(tail):
        counts["error" if word.startswith("error") else word] += int(num)
    names = sorted({m.split("::")[-1].split(" ")[0]
                    for m in re.findall(r"^FAILED (\S+)", out, re.M)})
    probe = [ln for ln in out.splitlines() if ln.startswith("PROBE[finished]")]
    return {"valid": True, **counts, "names": names, "probe": probe,
            "total": counts["passed"] + counts["failed"] + counts["error"]}


def main() -> None:
    only = sys.argv[1:]
    restore()
    base = {w: run(w) for w in FILES}
    for w, r in base.items():
        if not r["valid"]:
            raise SystemExit(f"CONTROL {w} probe failed: {json.dumps(r)[:1200]}")
        extra = set(r["names"]) - KNOWN_FAIL[w]
        if extra:
            raise SystemExit(f"CONTROL {w} has unexpected failures: {sorted(extra)}")
    print("CONTROL " + json.dumps(
        {w: {"total": r["total"], "passed": r["passed"], "known_fail": sorted(r["names"])}
         for w, r in base.items()}))
    for w, r in base.items():
        for ln in r["probe"]:
            print(f"CONTROL {w} {ln}")
    for d in D:
        if only and d["name"] not in only:
            continue
        restore()
        try:
            apply_one(d)
        except SystemExit as e:
            print("ROW " + json.dumps({"defect": d["name"], "in": d["target"],
                                       "arith": "ANCHOR-MISS", "stage": "ANCHOR-MISS",
                                       "why": str(e)}))
            restore()
            continue
        res = {w: run(w) for w in FILES}
        restore()
        row = {"defect": d["name"], "in": d["target"]}
        for w, r in res.items():
            if not r["valid"]:
                row[w] = "INVALID"
                row[w + "_out"] = r["out"]
                continue
            caught = sorted(set(r["names"]) - KNOWN_FAIL[w])
            row[w] = f"{len(caught)}/{r['total'] - len(KNOWN_FAIL[w] & set(r['names']))}"
            row[w + "_caught"] = caught
        print("ROW " + json.dumps(row))
    restore()
    print("DONE")


if __name__ == "__main__":
    main()
