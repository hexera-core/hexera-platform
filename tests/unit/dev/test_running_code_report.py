# Responsibility: Verify the "what is actually running" report is read-only and never renders an absence as a pass.
# Boundaries: the report's contract - whether the live stack happens to be current is the report's own output.
from __future__ import annotations

import ast
import importlib.util
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
REPORT = REPO / "devtools" / "env" / "running_code.py"


def _load(path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(f"_rc_{path.stem}_{id(path)}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The assertions live in functions so the pre-fix proof can call them against a stand-in module and
# show each one going the other way. A test that can only ever be pointed at the fixed file proves
# nothing about what it would have caught.


def assert_absence_is_not_currency(module) -> None:
    """An unstamped image, an `unknown` stamp and an uncomputable digest are READINGS, not passes.

    THE BUG THIS REFUSES, in the Makefile's own words: "An unreadable digest and an unstamped image
    are both the empty string, and comparing them agreed - so the one tree the digest refused to
    describe was the one tree that skipped its rebuild." A report that compares two absences and
    calls them equal tells the developer their edits are live when nothing was ever measured.
    """
    verdict, _ = module._describe("", "6c5e406a")
    assert verdict == module.Verdict.UNPROVABLE, \
        f"an UNSTAMPED image is reported as {verdict!r}, not as unprovable"

    verdict, _ = module._describe("unknown", "6c5e406a")
    assert verdict == module.Verdict.UNPROVABLE, \
        f"the Dockerfile's `unknown` default is reported as {verdict!r}, not as unprovable"

    verdict, _ = module._describe(None, "6c5e406a")
    assert verdict == module.Verdict.UNPROVABLE, \
        f"an image with no stamp key at all is reported as {verdict!r}, not as unprovable"

    # The two absences meeting. This is the exact comparison that agreed.
    verdict, _ = module._describe("", "")
    assert verdict != module.Verdict.MATCHES, \
        "an unstamped image compared against an uncomputable digest reports MATCHES"

    # A real digest that is not this tree's must not be softened into a warning.
    verdict, _ = module._describe("a" * 64, "b" * 64)
    assert verdict == module.Verdict.DIFFERS, \
        f"an image built from another tree is reported as {verdict!r}"

    # ...and the one case that may pass, so the check is not vacuously strict.
    verdict, _ = module._describe("c" * 64, "c" * 64)
    assert verdict == module.Verdict.MATCHES, \
        "an image built from exactly this tree is not reported as matching"


# Commands a read-only report may never issue, as (program, verb...) prefixes.
FORBIDDEN = (
    ("docker", "build"), ("docker", "pull"), ("docker", "run"), ("docker", "compose"),
    ("docker", "exec"), ("docker", "rm"), ("docker", "rmi"), ("docker", "stop"),
    ("gcloud", "run", "jobs", "replace"), ("gcloud", "run", "jobs", "update"),
    ("gcloud", "run", "jobs", "execute"), ("gcloud", "run", "jobs", "delete"),
    ("gcloud", "run", "deploy"), ("gcloud", "builds"),
    ("git", "checkout"), ("git", "add"), ("git", "commit"), ("git", "stash"), ("git", "reset"),
    ("make",),
)


def _spawned_commands(body: str) -> list[tuple[str, ...]]:
    """Every command the module spawns, as the literal prefix of its argv.

    ASSERTED ON THE CALL, NOT ON NEARBY TEXT. The first version of this check searched the whole
    file for the string "docker build" and failed on a COMMENT that explains what an unstamped
    image means - the same false positive tests/unit/dev/test_mesh_image_freshness.py records
    ("An earlier version of this test ... passed with the build-arg deleted, because it matched the
    word in a comment"). Prose cannot run a container; only a call can.

    The prefix stops at the first non-literal element, because that is the honest limit of what is
    knowable statically. `_docker(*args)` builds ["docker", *args], so its verb is a runtime value
    - which is exactly why the module carries a runtime allowlist, asserted separately by
    test_the_docker_allowlist_rejects_a_mutating_subcommand.
    """
    spawned: list[tuple[str, ...]] = []
    tree = ast.parse(body)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        assert name not in ("os.system", "os.popen"), f"the report shells out through {name}"
        for kw in node.keywords:
            if kw.arg == "shell":
                assert not (isinstance(kw.value, ast.Constant) and kw.value.value), \
                    "the report runs a command with shell=True"
        if name not in ("subprocess.run", "subprocess.Popen", "subprocess.check_output",
                        "subprocess.check_call", "subprocess.call"):
            continue
        assert node.args, f"{name} is called with no argument list to inspect"
        argv = node.args[0]
        assert isinstance(argv, ast.List), \
            f"{name} is called with a non-literal argv ({ast.unparse(argv)}), which cannot be checked"
        prefix: list[str] = []
        for element in argv.elts:
            if isinstance(element, ast.Constant) and isinstance(element.value, str):
                prefix.append(element.value)
            else:
                break
        spawned.append(tuple(prefix))
    return spawned


def assert_read_only(body: str) -> None:
    """It may not build, pull, start, replace, execute or commit anything.

    The incident: a stale-image warning in this repo once ran `make rebuild` while composing its
    own message, replacing four running services in the act of complaining about them. A diagnostic
    that mutates destroys the state it was asked to describe.
    """
    spawned = _spawned_commands(body)
    assert spawned, "no spawned command was found at all; this check is reading the wrong thing"
    for prefix in spawned:
        for bad in FORBIDDEN:
            assert prefix[: len(bad)] != bad, \
                f"the report runs `{' '.join(prefix)}`; a read-only report may not"


def assert_one_digest_authority(body: str) -> None:
    """The working-tree digest comes from tests/integration/source_digest.sh and nowhere else.

    The Makefile stamps that script's output into every image. A digest computed any other way here
    would make a correctly built image look stale, which is a false alarm in the same family as the
    false pass above.
    """
    assert "tests/integration/source_digest.sh" in body or '"source_digest.sh"' in body, \
        "the report does not take the working-tree digest from the one authority"
    for algo in ("sha256(", "hashlib", "sha256sum", "hash-object"):
        assert algo not in body, f"{algo!r} is a second digest implementation"


def assert_reads_the_application_job_name(body: str) -> None:
    """CLOUDRUN_JOB is tried BEFORE CLOUDRUN_MESH_JOB.

    MEASURED, 2026-11-29: this checkout's .env sets CLOUDRUN_JOB=dev-rehaan-mesh and leaves
    CLOUDRUN_MESH_JOB unset. CLOUDRUN_JOB is what the application reads (settings/providers.py,
    cloud_run_client.py, gce_vm.py); CLOUDRUN_MESH_JOB is the deploy scripts' name for the same
    job. Reading only the deploy-side name would report "no mesh job configured" about the job
    that is configured and running - this codebase has already shipped one reader/writer name
    mismatch ("gate" read against a "failed_gate" writer) and silently lost a guard to it.
    """
    assert "CLOUDRUN_JOB" in body, "the report never reads the application's job-name setting"
    app, deploy = body.index("CLOUDRUN_JOB"), body.rfind("CLOUDRUN_MESH_JOB")
    assert deploy == -1 or app < deploy, \
        "CLOUDRUN_MESH_JOB (the deploy-side name) is read before CLOUDRUN_JOB (the app's own)"


def assert_warns_the_viewer_payload_is_baked(body: str) -> None:
    """The warning that cost 20 minutes: a rebuild cannot change a delivery that already happened.

    api/v1/simulation.py::_viewer_data resolves VIEWER_LOGICAL_KEY to a stored artifact and
    json.loads it out of the object store. It computes nothing, so every service above can report
    MATCHES while a delivered job still shows the panel written at its delivery.
    """
    assert "viewer_data" in body, "the report never mentions the viewer_data artifact"
    assert "deliver" in body.lower(), "the report does not say the payload is baked at delivery"


def test_the_report_exists_and_is_executable_python():
    assert REPORT.exists(), f"{REPORT} is missing; there is no report to trust"
    _load(REPORT)


def test_absence_is_never_reported_as_currency():
    assert_absence_is_not_currency(_load(REPORT))


def test_the_report_only_reads():
    assert_read_only(REPORT.read_text())


def test_the_report_uses_the_one_digest_authority():
    assert_one_digest_authority(REPORT.read_text())


def test_the_report_reads_the_job_name_the_application_reads():
    assert_reads_the_application_job_name(REPORT.read_text())


def test_the_report_warns_the_viewer_payload_is_baked_at_delivery():
    assert_warns_the_viewer_payload_is_baked(REPORT.read_text())


def test_the_docker_allowlist_rejects_a_mutating_subcommand():
    """The allowlist is enforced at the call, not merely declared.

    `docker compose up` would be the mutating call a future edit reaches for, so the guard is
    asserted by trying it rather than by reading the tuple.
    """
    module = _load(REPORT)
    try:
        module._docker("compose", "up", "-d")
    except AssertionError as exc:
        assert "may only read" in str(exc)
    else:
        raise AssertionError("_docker ran a subcommand outside the read-only allowlist")
