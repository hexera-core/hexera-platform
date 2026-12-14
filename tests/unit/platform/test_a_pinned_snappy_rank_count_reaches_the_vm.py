# Responsibility: a pinned MESH_SNAPPY_RANKS reaches the mesh container on the GCE VM route, and
# an unpinned run dispatches exactly as it did before.
# Boundaries: reads the instances.insert body, the startup script and docker-compose.yml's worker
# service, and calls the real `snappy_ranks`. Starts no VM, brings no stack up and meshes nothing.
# What the rank count DOES to a mesh belongs to the determinism suite; this is about whether the
# number can be set at all, from the operator's shell to the mesher's environment.
"""THE EXPERIMENT THE CODE NAMED COULD NOT BE RUN FROM THIS BRANCH.

`engines/determinism.SNAPPY_HARD_MAX_RANKS` carries, above the 12 it sets, an experiment that
would settle whether 12 is right - a plate case at MESH_SNAPPY_RANKS 8, 12, 16, 24 and 32 - and
calls it "runnable today with no code change because a pinned MESH_SNAPPY_RANKS is not capped".

THAT IS TRUE OF MAIN AND WAS FALSE OF THIS BRANCH ONLY, and an earlier version of this docstring
said it was false everywhere. `origin/main` carries the pin on both dispatch routes: `gce_vm` has
written a `mesh-snappy-ranks` metadata key and passed the matching `-e` since df21f8c15
(2026-11-05, PR #409), repacked into main's single `mesh-run` attribute by 28a8f34c1 (2026-11-19,
PR #487), and `cloud_run_client._trigger_job` sends it as a named container override. This branch
forked on 2026-10-26, before either, and never picked the carrier up - so from HERE a plate run
could only ever be stamped `the job's CPU quota (32), at most 12`, which is what the 2026-12-14
plate run 743e489f was stamped (`{'ranks': 12, 'why': "the job's CPU quota (32), at most 12"}` in
its bodyfit_report.json; that run was afterwards CANCELLED, its mesh refused on the wall_position
gate).

So the pin now rides the seam the two optional knobs beside it already ride, under main's name for
the key: the submitting side reads it (`contracts/mesh_execution.submitting_snappy_ranks`),
`instance_body` writes it onto the instance as `mesh-snappy-ranks` when one is pinned, and the
startup script reads that attribute back into the container's `MESH_SNAPPY_RANKS`. One spelling,
so that the merge with main resolves to ONE metadata key and ONE `-e` rather than two of each.

AN UNPINNED RUN IS THE THING THIS MUST NOT HAVE BROKEN. Every mesh this branch dispatches goes
through `instance_body`, so the first test here compares the WHOLE key set rather than the new
name alone. The key is written only when a pin exists, which keeps an unpinned body byte-identical
to what this branch submitted before; main writes the key unconditionally and sends an empty
string instead, which works just as well - `get` of an absent attribute and an attribute set to ""
both leave the container with an empty variable that `_int_or_none` reads as no pin, and main has
dispatched that shape since 2026-11-05. Neither shape is a correctness bound; the conditional one
is simply the shape that makes this comparison exact.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from meshpipeline.adapters.mesh_execution.gce_vm import STARTUP_SCRIPT, instance_body
from meshpipeline.contracts import mesh_execution as ME
from meshpipeline.engines import determinism as det

REPO = Path(__file__).resolve().parents[3]

#: What the attribute is called on the instance, and what the container must see it as. The two
#: spellings differ (metadata keys are kebab-case on this route) and the container's one is the
#: name `determinism` reads at import, so a typo in either is a pin that silently does nothing.
#: `mesh-snappy-ranks` is also `origin/main`'s name for the key, which is why it is this and not
#: the `snappy-ranks` the branch first used: one knob must not merge into two keys.
ATTRIBUTE = "mesh-snappy-ranks"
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
    """THE REGRESSION GUARD, and the reason the new key is conditional. Compared as a whole set,
    because the thing worth catching is a key appearing where none was expected - not this key in
    particular. An empty-valued key would not break a mesh (main dispatches that shape), but it
    would change the bytes of every dispatch this branch makes, which is a thing to do on purpose
    rather than by accident."""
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
    """Read per dispatch, not at import, so one worker process can serve several values of the
    experiment once it has been started with the pin in its environment - and whitespace an
    operator leaves in a shell export is not a parse error inside the container. NOT a claim that
    the sweep needs no restart: a containerised worker takes its environment at container start,
    and docker-compose.yml forwards `MESH_SNAPPY_RANKS` into that service, so changing the value
    there is still that worker's restart."""
    monkeypatch.setenv(VARIABLE, " 24 ")
    assert ME.submitting_snappy_ranks() == "24"
    assert _meta()[ATTRIBUTE] == "24"
    monkeypatch.setenv(VARIABLE, "")
    assert ME.submitting_snappy_ranks() == ""
    assert ATTRIBUTE not in _meta(), "an empty pin must leave the key off, not write it blank"


def test_the_startup_script_hands_the_attribute_to_the_container():
    """The key is inert unless the container is told. Matched as the exact `-e`, because the
    attribute name and the variable name are different spellings of one knob and a typo in either
    end is a pin that quietly does nothing."""
    assert f'-e {VARIABLE}="$(get instance/attributes/{ATTRIBUTE})"' in STARTUP_SCRIPT
    # and it is on the mesher's own docker run, not in some later diagnostic block
    run = STARTUP_SCRIPT[STARTUP_SCRIPT.index("docker run"):STARTUP_SCRIPT.index("RC=${PIPESTATUS")]
    assert VARIABLE in run


def test_the_dev_stack_can_put_the_pin_in_the_dispatching_worker():
    """THE PIN IS SET ON THE WORKER AND NOT ON THE VM, so a knob the worker's environment cannot
    be given is a knob with no route at all. `env_file: .env` carries only what is WRITTEN in .env;
    a value an operator exports into the shell that runs `docker compose up` reaches a service only
    through an explicit interpolation, which is why the layer angle beside it has one. Without the
    line this asserts, an operator who exports the pin and brings the stack up gets no metadata key
    and no pin, so all five runs of the sweep would come home stamped `the job's CPU quota (32), at
    most 12` - five identical numbers that read like a measurement, which is worse than not having
    run it.

    NO `:-` FALLBACK, matched exactly: the catalogue entry owns the default, and a second one here
    is what tests/unit/settings/test_config_parity and test_product_mode_authority refuse."""
    import yaml

    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text(encoding="utf-8"))
    worker = compose["services"]["worker"]["environment"]
    assert worker.get(VARIABLE) == f"${{{VARIABLE}}}", (
        f"docker-compose.yml's worker must interpolate {VARIABLE} on top of env_file, as it does "
        f"{ME.LAYER_FEATURE_ANGLE_ENV}; it has {worker.get(VARIABLE)!r}")
    angle = ME.LAYER_FEATURE_ANGLE_ENV
    assert worker.get(angle) == f"${{{angle}}}", (
        "the knob this one was modelled on is no longer forwarded either")


def _the_name_determinism_itself_asks_the_loader_for() -> str:
    """The string literal `engines/determinism` hands to `optional_env` for its module-level
    MESH_SNAPPY_RANKS, read out of its SYNTAX TREE and not out of this file.

    THE OBVIOUS VERSION OF THIS CHECK PROVES NOTHING. `det.optional_env(VARIABLE, "") == "16"`
    after `monkeypatch.setenv(VARIABLE, "16")` spells the name from HERE and then asks the loader
    for that same name, so it passes whatever `determinism` is spelled as: mutating determinism's
    own literal to `MESH_SNAPPY_RANKZ` in a copied tree left that assertion green while the pin was
    dead. Reading the literal is also exactly what `devtools/quality/config_inventory.py` does to
    decide whether a read is a resolved consumer of a declared name, so this asks the certifier's
    own question.
    """
    tree = ast.parse(Path(det.__file__).read_text(encoding="utf-8"))
    for node in tree.body:
        if not (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                and node.target.id == "MESH_SNAPPY_RANKS"):
            continue
        assert isinstance(node.value, ast.Call), "the pin is no longer read through a loader call"
        first = node.value.args[0]
        assert isinstance(first, ast.Constant) and isinstance(first.value, str), (
            "the name must be a literal, or config_inventory cannot resolve the read")
        return first.value
    raise AssertionError("engines/determinism no longer assigns MESH_SNAPPY_RANKS at module level")


def test_every_end_of_the_wire_spells_the_variable_the_same_way():
    """ONE KNOB, ONE NAME, CHECKED AT ALL THREE ENDS. The mesher asks the settings loader for a
    name written in `determinism`; the startup script sets a name in the container; and
    `contracts/mesh_execution` holds the seam's written spelling of it. Any two of those agreeing
    is not enough - a pin that is set under one name and read under another is silent, and the only
    symptom is a rank count that never changes."""
    assert _the_name_determinism_itself_asks_the_loader_for() == VARIABLE
    assert ME.SNAPPY_RANKS_ENV == VARIABLE
    assert f'-e {VARIABLE}="$(get ' in STARTUP_SCRIPT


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
