# Responsibility: a pinned MESH_SNAPPY_RANKS reaches the mesh container on the GCE VM route, and
# an unpinned run dispatches exactly as it did before.
# Boundaries: reads the instances.insert body and the startup script, and calls the real
# `snappy_ranks`. Starts no VM and meshes nothing. What the rank count DOES to a mesh belongs to
# the determinism suite; this is about whether the number can be set at all.
"""THE EXPERIMENT THE CODE NAMED COULD NOT BE RUN AS NAMED.

`engines/determinism.SNAPPY_HARD_MAX_RANKS` carried, above the 12 it sets, an experiment that
would settle whether 12 is right - a plate case at MESH_SNAPPY_RANKS 8, 12, 16, 24 and 32 - and
called it "runnable today with no code change because a pinned MESH_SNAPPY_RANKS is not capped".

Both halves of that are true in this module and neither reached the machine. `MESH_SNAPPY_RANKS`
is a module-level read of the MESH CONTAINER's own environment, and nothing put it there:
`instance_body` wrote six values and the startup script, plus three conditional keys (the layer
angle, the return budget and the CPU count) and no rank key; the startup
script's `docker run` passed eight `-e` flags and none of them this, and no Dockerfile or deploy/
script sets it. A plate-sized mesh is dispatched down this route and no other, so every run of
that experiment would have been stamped `the job's CPU quota (32), at most 12` - which is what the
customer run in flight on 2026-12-14 was stamped.

So the pin now rides the seam the two optional knobs beside it already ride: the submitting side
reads it (`contracts/mesh_execution.submitting_snappy_ranks`), `instance_body` writes it onto the
instance as `snappy-ranks` ONLY when one is pinned, and the startup script reads that attribute
back into the container's `MESH_SNAPPY_RANKS`.

AN UNPINNED RUN IS THE THING THIS MUST NOT HAVE BROKEN. Every mesh this product dispatches goes
through `instance_body`, so a key written with an empty value would change all of them - the one
shape `submitting_layer_feature_angle` says the mesher must not be sent. The first test here is
that pin, and it compares the WHOLE key set rather than the new name alone.
"""
from __future__ import annotations

import pytest

from meshpipeline.adapters.mesh_execution.gce_vm import STARTUP_SCRIPT, instance_body
from meshpipeline.contracts import mesh_execution as ME
from meshpipeline.engines import determinism as det

#: What the attribute is called on the instance, and what the container must see it as. The two
#: spellings differ (metadata keys are kebab-case on this route) and the container's one is the
#: name `determinism` reads at import, so a typo in either is a pin that silently does nothing.
ATTRIBUTE = "snappy-ranks"
VARIABLE = "MESH_SNAPPY_RANKS"

#: Every metadata key an unpinned dispatch has carried, on a machine in the table. `cpus` is
#: passed explicitly so the set does not depend on `cpus_of` knowing the machine name.
UNPINNED_KEYS = frozenset({
    "mesh-image", "input-uri", "output-uri", "engine", "timeout", "mesh-contract",
    "startup-script", "return-cell-budget", "mesh-cpus",
})


@pytest.fixture(autouse=True)
def _no_inherited_knobs(monkeypatch):
    """settings/env.py loads the repository's own .env into this process, so a developer who has
    pinned either knob locally would otherwise be testing their deployment."""
    monkeypatch.delenv(VARIABLE, raising=False)
    monkeypatch.delenv(ME.LAYER_FEATURE_ANGLE_ENV, raising=False)


def _meta(**kw) -> dict:
    body = instance_body(name="n", zone="us-central1-a", machine="n2-highmem-32", image="img",
                         account="", input_uri="gs://i/a", output_uri="gs://o/b/r.tgz",
                         engine="bodyfit", timeout=60, disk_gb=200, cpus=32, **kw)
    return {i["key"]: i["value"] for i in body["metadata"]["items"]}


# ------------------------------------------------------------------ what must not change
def test_an_unpinned_run_carries_exactly_the_keys_it_always_carried():
    """THE REGRESSION GUARD, and the reason the new key is conditional. Compared as a whole set:
    a key appearing with an empty value would change every mesh dispatch this product makes."""
    assert set(_meta()) == UNPINNED_KEYS
    assert ATTRIBUTE not in _meta()


def test_an_absent_attribute_reads_as_no_pin_and_never_as_a_count():
    """`get` of a missing attribute is `curl -sf`, which prints nothing and fails quietly, so the
    container sees an empty variable. That has to parse as "unpinned", not as a rank count."""
    assert det._int_or_none("", VARIABLE) is None
    assert det._int_or_none("   ", VARIABLE) is None


def test_an_unpinned_count_still_comes_from_the_job_s_quota(monkeypatch):
    """What an unpinned plate run gets today, unchanged: the quota, capped at the hard max."""
    monkeypatch.setattr(det, "_SNAPPY_RANKS", None)
    ranks, basis = det.snappy_ranks(32, 256 * (1 << 30))
    assert ranks == det.SNAPPY_HARD_MAX_RANKS
    assert "quota" in basis


# ------------------------------------------------------------------ the pin, carried
def test_a_pin_rides_as_its_own_metadata_key(monkeypatch):
    """The experiment's five values, each as the submitting side would set it."""
    for value in ("8", "12", "16", "24", "32"):
        monkeypatch.setenv(VARIABLE, value)
        assert _meta()[ATTRIBUTE] == value


def test_the_pin_is_read_at_submit_time_and_stripped(monkeypatch):
    """Read per dispatch, not at import, so the experiment does not need the worker restarted
    between its runs - and whitespace an operator leaves in a shell export is not a parse error
    inside the container."""
    monkeypatch.setenv(VARIABLE, " 24 ")
    assert ME.submitting_snappy_ranks() == "24"
    assert _meta()[ATTRIBUTE] == "24"
    monkeypatch.setenv(VARIABLE, "")
    assert ME.submitting_snappy_ranks() == ""
    assert ATTRIBUTE not in _meta(), "an empty pin must leave the key off, not write it blank"


def test_the_startup_script_hands_the_attribute_to_the_container(monkeypatch):
    """The key is inert unless the container is told. Matched as the exact `-e`, because the
    attribute name and the variable name are different spellings of one knob and a typo in either
    end is a pin that quietly does nothing."""
    assert f'-e {VARIABLE}="$(get instance/attributes/{ATTRIBUTE})"' in STARTUP_SCRIPT
    # and it is on the mesher's own docker run, not in some later diagnostic block
    run = STARTUP_SCRIPT[STARTUP_SCRIPT.index("docker run"):STARTUP_SCRIPT.index("RC=${PIPESTATUS")]
    assert VARIABLE in run
    # the name the container must see is the one this module reads at import
    monkeypatch.setenv(VARIABLE, "16")
    assert det.optional_env(VARIABLE, "") == "16", "the mesher reads this exact name"
    assert ME.SNAPPY_RANKS_ENV == VARIABLE


# ------------------------------------------------------------------ what a pin then means
def test_a_pin_is_deliberately_not_capped_by_the_hard_max(monkeypatch):
    """THE WHOLE POINT OF CARRYING IT. 12 is an unmeasured guess and the experiment has to be able
    to exceed it; a cap here would make the table it asks for unobtainable."""
    monkeypatch.setattr(det, "_SNAPPY_RANKS", 32)
    ranks, basis = det.snappy_ranks(32, 0)
    assert ranks == 32 > det.SNAPPY_HARD_MAX_RANKS
    assert basis == f"pinned by {VARIABLE}=32"


def test_the_memory_guard_can_still_lower_a_pin(monkeypatch):
    """Left alone on purpose: every rank holds its own copy of the surface, so a pin that does not
    fit is an OOM kill of a finished snap rather than a measurement - and the basis says it."""
    monkeypatch.setattr(det, "_SNAPPY_RANKS", 32)
    ranks, basis = det.snappy_ranks(32, 24 * (1 << 30))
    assert ranks == 8
    assert "lowered from 32 to 8 by memory" in basis


def test_the_count_a_run_used_is_stamped_so_a_pin_can_be_audited(monkeypatch):
    """A rank count that cannot be read back off a finished run makes the experiment unreadable:
    five runs and no record of which was which. `bodyfit_ranks` carries both the count and the
    words that say a pin set it, and `engines/dispatch` puts the stamp in the result."""
    from meshpipeline.engines.bodyfit import native as N

    monkeypatch.setattr(det, "_SNAPPY_RANKS", 24)
    monkeypatch.setattr(det, "job_cpu_quota", lambda _d: 32)
    monkeypatch.setattr(det, "job_memory_bytes", lambda: 0)
    with det.recording() as rec:
        ranks, _why = N.mesh_ranks()
    assert ranks == 24
    stamped = det.stamp("bodyfit", record=rec)["settings"]["bodyfit_ranks"]
    assert stamped["value"] == 24
    assert stamped["basis"] == f"pinned by {VARIABLE}=24"
