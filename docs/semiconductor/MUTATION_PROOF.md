# Proving a test catches a defect, on this repo

2026-12-02, `rehaan/body-fitted`, WSL2 Ubuntu-24.04 on the laptop.

A regression proof was claimed and it was void. The method was: copy `src` and `tests` to
`/tmp/mut/<name>/`, reintroduce a defect into the copied module, run the test file from there, and
watch tests fail. Four defects were reintroduced that way and **all four passed 33/33**. A probe
inside that pytest run printed
`IMPORTED /home/rehaan/hexera-platform-semi/src/meshpipeline/engines/bodyfit/measure.py` while
`sys.path[0:3]` pointed at `/tmp/mut/...`.

## What the working method then found

15 defects, one at a time, run 2026-12-02 against the frozen snapshot

| file | md5 |
| --- | --- |
| `src/meshpipeline/engines/bodyfit/measure.py` | `f7508e17a4daaf0ab9eef78a2eaae1c7` |
| `devtools/semiconductor/bodyfit_engine_three.py` | `60381d915b70a0d4b07c6aa7bddababe` |
| `tests/.../test_the_face_arithmetic_is_vectorised_and_bit_identical.py` | `88c419ba0bdfea0aae541de155038adc` |
| `tests/.../test_a_stage_that_starts_reports_that_it_ended.py` | `7adb7c0ab3f6c4bb2fa3a7ed9c742f81` |

Controls on that snapshot: the arithmetic file 47 passed, the stage file 31 passed, nothing failing.

| defect | in | arith | stage |
| --- | --- | --- | --- |
| Newell sum replaced by `np.sum` over the vertex axis | measure | 9/47 | 0/31 |
| centroid taken as the first vertex | measure | 12/47 | 0/31 |
| only quads handled, other vertex counts dropped | measure | 10/47 | 0/31 |
| the parallel fallback made silent again | measure | 2/47 | 0/31 |
| both offsets guards removed | measure | 3/47 | 0/31 |
| the zero-area guard in `_unit_and_area` removed | measure | 3/47 | 0/31 |
| the `block` argument ignored, always `FACE_BLOCK` | measure | **0/33 before, 1/47 now** | 0/31 |
| `FACE_BLOCK = 1`, so one block per face again | measure | **0/33 before, 1/47 now** | 0/31 |
| a stage's end report removed on the success path | engine | 0/47 | 13/31 |
| elapsed taken from `time.time()` in `__exit__` | engine | 0/47 | 8/31 |
| `_now` itself returns the time of day | engine | 0/47 | 1/31 |
| a stage that raises leaves a dangling start line | engine | 0/47 | 1/31 |
| the pool finding measured and never said | engine | 0/47 | 4/31 |
| the `RATE_MIN_S` floor removed | engine | 0/47 | **0/14 before, 1/31 now** |
| no rate quoted at all | engine | 0/47 | **0/14 before, 2/31 now** |

The four in bold are the finding. They changed the implementation and NOTHING failed. Blocking
cannot move the answer, so none of the twelve bit-identical assertions can see it being wrong; and
no assertion read a rate off an end line at all. `FACE_BLOCK = 1` is the per-face Python loop this
whole file exists to keep out: MEASURED in WSL on 300,000 mixed faces at 0.03 m scale, 0.100 s at
2,992,892 faces/s against 19.249 s at 15,586 faces/s, 192x, with `np.array_equal` True on both the
centroids and the area vectors.

Four tests were added to close them, and each is now the only test in its file that catches its
defect:

| test added | catches | proof |
| --- | --- | --- |
| `test_the_default_makes_one_pass_over_five_thousand_faces_and_not_five_thousand` | `FACE_BLOCK = 1` | 0/33 before, 1/47 after, and it is the one |
| `test_the_block_argument_is_read_and_is_the_faces_per_pass` | `block` ignored | 0/33 before, 1/47 after, and it is the one |
| `test_a_stage_too_short_to_time_reports_its_count_and_not_a_rate` | the `RATE_MIN_S` floor removed | 0/14 before, 1/31 after, and it is the one |
| `test_a_stage_long_enough_to_time_does_quote_its_rate` | no rate quoted at all | 0/14 before, 2/31 after (the second is another lane's `test_a_pitch_stage_that_did_walk_the_mesh_does_report_a_rate`, added later the same day) |

The "before" columns were measured by putting the pre-splice copies of both test files back into
the base and re-running the same four mutations: `diff` says the only difference between those
copies and the spliced files is 70 added lines and no removed line.

The first two tests count `np.unique` calls, which `face_geometry` makes exactly once per block and
nowhere else, so the count IS the number of Python-level passes over the faces. Counting a call and
not the clock is deliberate: a wall-time assertion is a flake on a box that is also running a
16-rank solve.

## Why the obvious method measures the live tree

Two things, and the second is the one that bites.

1. The venv's editable install is a plain path line. `.venv/lib/python3.12/site-packages/__editable__.meshpipeline-0.1.pth` contains
   `/home/rehaan/hexera-platform-semi/src`, which `site` appends to `sys.path` at interpreter
   startup, before any of your code runs.
2. **`tests/unit/conftest.py` imports `meshpipeline` at module level** (`import
   meshpipeline.adapters.pipeline_execution.celery`, deliberately, so a broken stub fails loudly).
   pytest imports the conftest BEFORE it imports the test module, so by the time the test file's own
   `sys.path.insert(0, ROOT / "src")` runs, `meshpipeline` and every submodule it dragged in are
   already in `sys.modules`, pointing at the live tree. The test file's
   `from meshpipeline.engines.bodyfit import measure as M` then gets the live module straight back
   out of `sys.modules`.

So `sys.path` is right and the import is still wrong. Printing `sys.path` proves nothing.

## The method that works

Put the copy's `src` on **PYTHONPATH**, which lands at `sys.path[1]`, ahead of the `.pth` entry
that `site` appends at the end. The copy then wins at interpreter startup, before the conftest
runs.

```sh
LIVE=/home/rehaan/hexera-platform-semi
BASE=/tmp/mutlane/base

# 1. a base with its OWN pyproject.toml, so pytest's rootdir and conftest discovery stay inside it
rm -rf "$BASE" && mkdir -p "$BASE"
for p in src tests devtools ui pyproject.toml; do cp -a "$LIVE/$p" "$BASE/$p"; done
find "$BASE" -name __pycache__ -type d -prune -exec rm -rf {} +
cp -a "$BASE/src/meshpipeline/engines/bodyfit/measure.py" "$BASE/measure.py.pristine"

# 2. mutate the COPY, never the live file
#    (edit "$BASE/src/meshpipeline/engines/bodyfit/measure.py")

# 3. run the test file out of the copy, with the copy ahead of the editable install
cd "$BASE"
MUT_EXPECT_ROOT="$BASE" \
MUT_REQUIRE_SEEN=meshpipeline.engines.bodyfit.measure \
PYTHONPATH="$BASE/src:$BASE" \
"$LIVE/.venv/bin/python" -m pytest \
    tests/unit/engines/test_the_face_arithmetic_is_vectorised_and_bit_identical.py \
    -q --tb=no -rf -p no:cacheprovider -p probe_import

# 4. restore
cp -a "$BASE/measure.py.pristine" "$BASE/src/meshpipeline/engines/bodyfit/measure.py"
```

`$BASE` on PYTHONPATH as well as `$BASE/src`, because `tests/unit/conftest.py` imports
`tests.object_store_double` and `tests.capture_authority`.

The venv is the LIVE one and that is fine: nothing is imported from it except third-party
packages. The one path back to the live tree is the `.pth` entry, and PYTHONPATH sits in front of
it.

## The acceptance test: a probe inside the pytest process

**A mutation run is worthless without this.** `probe_import.py` goes at the base's root and is
loaded with `-p probe_import`. It reads `__file__` off the modules under test, from inside the
pytest process, and fails the run if any of them came from outside the copy:

```python
EXPECT = os.path.realpath(os.environ["MUT_EXPECT_ROOT"])

def _assert(when):
    bad = [f"{n} -> {sys.modules[n].__file__}" for n in sys.modules
           if (n.split(".")[0] == "meshpipeline" or n.startswith("bodyfit_engine_three"))
           and getattr(sys.modules[n], "__file__", None)
           and not os.path.realpath(sys.modules[n].__file__).startswith(EXPECT + os.sep)]
    assert not bad, f"PROBE-FAIL at {when}: {bad}"
```

Three hooks, and each one earns its place:

- `pytest_collection_finish` catches a module the TEST FILE imported, which is the leak above.
- `pytest_runtest_call` as a `hookwrapper`, checking after the test body, catches a module a
  FIXTURE loaded. `tests/unit/engines/test_an_unmeasured_cell_is_not_a_verdict_and_a_fail_is_not_an_exit_0.py`'s
  `engine` fixture loads the devtool with `importlib.util.spec_from_file_location` and pops it from
  `sys.modules` on teardown, so a check at teardown sees nothing and says nothing.
- `pytest_sessionfinish` asserts every name in `MUT_REQUIRE_SEEN` was loaded AT ALL. A module that
  was never imported cannot be the mutated copy, and a mutation nobody imported fails zero tests
  for a reason that has nothing to do with the tests. The two files need different values: the
  arithmetic file imports `measure` at module level, while the stage file reaches it only through
  the devtool its fixture loads.

The copy's `src` on PYTHONPATH makes the probe pass. Without it, the probe fails at collection
with the live path, which is the void proof reproduced on demand in 0.09 s.

## What was tried, and what each one measured

All five run the same unmutated arithmetic file out of `/tmp/mutlane/base` with `-p probe_import`.

| attempt | measured result |
| --- | --- |
| cwd in the copy, the test file's own `sys.path.insert`, no PYTHONPATH | **PROBE-FAIL at collection**, `measure` from `/home/rehaan/hexera-platform-semi/src/...`. The void proof, reproduced in 0.09 s. |
| the same plus `--import-mode=importlib` | **PROBE-FAIL at collection**, same live path. The leak is not about how pytest imports TEST modules. |
| the same plus `--rootdir=$BASE -c $BASE/pyproject.toml` | **PROBE-FAIL at collection**, same live path. Conftest discovery was never the problem; the conftest it finds is the copy's, and that copy still imports `meshpipeline` by name. |
| `PYTHONPATH=$BASE/src:$BASE`, cwd in the copy | **works.** `measure` from `/tmp/mutlane/base/src/...`, 35 passed in 1.46 s (the arithmetic file as it stood at the time of this comparison, before other lanes took it to 47). |
| `PYTHONPATH=$BASE/src:$BASE`, cwd in the LIVE tree, file given by absolute path | **works.** Same copy path, 35 passed in 1.46 s. So cwd is not the lever; PYTHONPATH is. `PYTHONPATH=$BASE/src` alone, with cwd in the copy, also works. |

Two further routes were not needed and so were not taken:

- copying `.venv` or the editable `.pth` into the base. PYTHONPATH already precedes the `.pth`
  entry: with PYTHONPATH set, `sys.path` is `['', '/tmp/mutlane/base/src', <stdlib>,
  <site-packages>, '/home/rehaan/hexera-platform-semi/src']`, copy at index 1 and live at index 6.
- mutating the LIVE module and restoring from a byte-exact backup. Other lanes edit this tree, and
  a mutated file on disk in the shared checkout is a defect injected into somebody else's test run.

## Two traps to keep in mind

- **`python -I` drops PYTHONPATH.** Do not use it here. The whole method is PYTHONPATH.
- **The tree moves under you.** Four lanes edited `measure.py` and
  `devtools/semiconductor/bodyfit_engine_three.py` during one sweep, and three string anchors for
  mutations stopped matching mid-run. Rebuild the base, record the md5 of what you froze, and quote
  it with the numbers. A sweep that straddles another lane's edit is not a measurement.

## Reproduce the sweep

The harness lives beside this file, in `docs/semiconductor/mutation/`:

| file | what it is |
| --- | --- |
| `mkcopy.sh` | builds the base and saves a `.pristine` of each file a defect is applied to |
| `probe_import.py` | the probe plugin above, copied into the base root and loaded with `-p probe_import` |
| `run_mutations.py` | the defect list, one applied at a time by exact string anchor, both test files run, restored after each |

```sh
cd /home/rehaan/hexera-platform-semi
mkdir -p /tmp/mutlane && cp docs/semiconductor/mutation/* /tmp/mutlane/
sh /tmp/mutlane/mkcopy.sh /tmp/mutlane/base
cp /tmp/mutlane/probe_import.py /tmp/mutlane/base/probe_import.py
.venv/bin/python /tmp/mutlane/run_mutations.py            # all of them, or name a few
```

15 defects across the two files take 63 s wall on this laptop. `run_mutations.py` refuses to report
a row whose probe failed, prints `ANCHOR-MISS` rather than a zero when a lane has moved the code a
defect anchors to, and subtracts any test listed in `KNOWN_FAIL`, which is where a failure that is
already red on the unmutated tree goes so it is not counted as a catch.
