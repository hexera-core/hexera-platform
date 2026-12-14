# Responsibility: the mesh VM tells its container how many CPUs the PLAN bought it.
# Boundaries: reads the instances.insert body and the startup script; starts nothing.
from __future__ import annotations

from meshpipeline.adapters.mesh_execution.gce_vm import STARTUP_SCRIPT, instance_body
from meshpipeline.engines import determinism as det


def _meta(machine: str = "n2-highmem-32") -> dict:
    body = instance_body(name="n", zone="us-central1-a", machine=machine, image="img",
                         account="", input_uri="gs://i/a", output_uri="gs://o/b/r.tgz",
                         engine="bodyfit", timeout=60, disk_gb=200)
    return {i["key"]: i["value"] for i in body["metadata"]["items"]}


def test_the_container_is_told_the_cpus_the_plan_bought():
    """A 32-core VM meshed on 8 ranks for five hours because its container had no CPU quota at
    all: `job_cpu_quota` found none and `snappy_ranks` fell through to MESH_THREADS."""
    assert _meta()["mesh-cpus"] == "32"
    assert _meta("n2-highmem-16")["mesh-cpus"] == "16", "it follows the machine, not a constant"


def test_the_docker_run_passes_it_and_survives_its_absence():
    """The same shape the layer angle uses: absent, `get` yields nothing and the flag is omitted
    rather than passed empty, which would make docker refuse to start the mesher at all."""
    assert "CPUS=$(get instance/attributes/mesh-cpus)" in STARTUP_SCRIPT
    line = next(l for l in STARTUP_SCRIPT.splitlines() if l.startswith("docker run"))
    assert '${CPUS:+--cpus="$CPUS"}' in line, f"needs the omit-when-empty guard: {line!r}"


def test_a_quota_is_what_turns_eight_ranks_into_twelve(monkeypatch):
    """THE POINT OF THE CHANGE. With no quota the rank count is MESH_THREADS; with the plan's 32
    it is the hard_max. Both arms go through the real function, so this fails if `snappy_ranks`
    ever stops preferring the quota.

    UNPINNED ON PURPOSE. `snappy_ranks` prefers a pin to the quota, by design and uncapped, and
    `_SNAPPY_RANKS` is resolved from the environment when `determinism` is imported - so a
    developer with MESH_SNAPPY_RANKS exported (16, say) made this row read 16 against a cap of 12
    and report the pin working as a broken quota arm. `monkeypatch.delenv` cannot reach it after
    import, so the module-level value is what has to be cleared, exactly as
    `test_an_unpinned_count_still_comes_from_the_job_s_quota` does beside it. Clearing it is not a
    loosened assertion: what this row is about is the QUOTA arm, and the pin arm has its own rows
    in tests/unit/platform/test_a_pinned_snappy_rank_count_reaches_the_vm."""
    monkeypatch.setattr(det, "_SNAPPY_RANKS", None)
    without, why_without = det.snappy_ranks(None, 0)
    with_quota, why_with = det.snappy_ranks(32, 256 * (1 << 30))
    assert with_quota == det.SNAPPY_HARD_MAX_RANKS, (
        f"the plan's 32 cores should give the cap of {det.SNAPPY_HARD_MAX_RANKS}, got {with_quota}")
    assert with_quota > without, f"{with_quota} should beat {without} ({why_without})"
    assert "quota" in why_with, f"and should say so: {why_with!r}"


def test_the_cpu_count_is_not_read_from_the_host():
    """`deterministic: True` is a claim one input gives one mesh. The number handed to the
    container has to be the plan's machine, so that two runs of one job agree even on different
    hardware - which is why this reads the body and not os.cpu_count()."""
    import inspect

    from meshpipeline.adapters.mesh_execution import gce_vm
    src = inspect.getsource(gce_vm.instance_body)
    at = src.index('meta["mesh-cpus"]')
    assert "cpu_count" not in src, "the host's cores are not the plan's decision"
    assert "cores" in src[at:at + 120], "it must come from the machine table's `cores`"
