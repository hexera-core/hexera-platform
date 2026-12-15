# Responsibility: Derive the object-storage keys a job's inputs, outputs and results live under.
# Boundaries: one place so a key is never spelled twice.
from __future__ import annotations

_PREFIX = "jobs"

#: The mesh phases a partial may be published for, stated HERE because these names become object
#: paths and this module is the one place a key is spelled. `engines/snappy/progressive` holds the
#: same vocabulary for the mesher's side; a test keeps the two from drifting.
PARTIAL_STAGES = ("castellated",)


def input_key(job: str) -> str:
    return f"{_PREFIX}/{job}/input.tar.gz"


def output_key(job: str) -> str:
    return f"{_PREFIX}/{job}/output.tar.gz"


def result_key(job: str) -> str:
    return f"{_PREFIX}/{job}/result.json"


def mesh_artifact_key(job: str) -> str:
    return f"{_PREFIX}/{job}/mesh.msh"


def review_seed_key(job: str) -> str:
    """What a second look at the delivered mesh needs, kept so any worker can take it (VER-17)."""
    return f"{_PREFIX}/{job}/review_seed.tar.gz"


def engineer_record_key(session: str) -> str:
    """The AI mesh engineer's job record for one conversation (engineer/record.py): every message, mesh, checklist,
    decision and verdict, read before Proceed, in every run and in every change after it."""
    return f"sessions/{session}/engineer/record.tar.gz"


def engineer_timings_key(session: str) -> str:
    """The engineer's timing lines for one conversation, beside its record (engineer/ports.TIMINGS): one JSON line
    per model call (role, effort, round, tokens, seconds) and per build (seconds, ok, error)."""
    return f"sessions/{session}/engineer/timings.jsonl"


def engineer_midrun_key(session: str, name: str) -> str:
    """The messages sent while a run was going (the user's words and pictures, the engineer's answer), each in its own
    slot beside the record until a run or the record takes it in; the claims that build one once, the runs whose
    engineer is done (engineer/record.py): sessions/<session>/engineer/midrun/<name>."""
    return f"sessions/{session}/engineer/midrun/{name}"


def engineer_chat_key(session: str, name: str) -> str:
    """The engineer's chat state for one conversation (application/engineer_chat.py): the reply owed, the plan."""
    return f"sessions/{session}/engineer/{name}"


def export_key(job: str, file_name: str) -> str:
    """One solver file of an FEA mesh (mesh once, export many): jobs/<job>/exports/<file>."""
    return f"{_PREFIX}/{job}/exports/{file_name}"


def repair_report_key(job: str, digest: str = "") -> str:
    """Where an inspection report's bytes live.

    KEYED BY CONTENT when a digest is given, because two writers can race for one job: a retry, or
    a worker whose lease was taken over. Sharing one key let the loser overwrite bytes a COMMITTED
    artifact row already pointed at, so a customer could download a report that did not match the
    record. Content-addressed, an identical re-delivery writes identical bytes to the same place
    and a differing one cannot reach the committed object at all.
    """
    return f"{_PREFIX}/{job}/repair_report-{digest[:16]}.json" if digest else \
        f"{_PREFIX}/{job}/repair_report.json"


def signoff_report_key(job: str, digest: str) -> str:
    """Where a delivered run's sign-off report (RESULT-5) lives. Content-addressed, as the repair report's."""
    return f"{_PREFIX}/{job}/signoff-report-{digest[:16]}.html"


def investigation_trace_key(job: str, digest: str) -> str:
    """Where a repair's investigation trace (JSONL, dev diagnostics) lives. Content-addressed."""
    return f"{_PREFIX}/{job}/investigation-trace-{digest[:16]}.jsonl"


def repaired_cad_key(job: str, digest: str, suffix: str = ".step") -> str:
    """Where repaired geometry's bytes live. Content-addressed, for the same reason."""
    safe = suffix if suffix.startswith(".") else f".{suffix}"
    return f"{_PREFIX}/{job}/repaired-{digest[:16]}{safe}"


def returned_cad_key(job: str, digest: str, suffix: str = ".step") -> str:
    """Where the customer's STEP handed back UNCHANGED (a repair passthrough) lives.
    Content-addressed, and never under a `repaired-` name: these bytes were not repaired."""
    safe = suffix if suffix.startswith(".") else f".{suffix}"
    return f"{_PREFIX}/{job}/returned-{digest[:16]}{safe}"


def held_cad_key(job: str, generation: int = 0) -> str:
    """Where a repaired part HELD FOR REVIEW lives (application/repair_held.py): the exact bytes the
    person reviews, never offered for download, and never under a `repaired-` name - until a person
    approves them these bytes are not the job's repaired CAD.

    ONE KEY PER EXECUTION GENERATION of the job, not content-addressed: account erasure derives every
    key from the job's id and its generation alone (application/privacy_service._erase_bytes), even
    when the park naming them never committed. Per generation, because a takeover fences the old
    generation for good: a replaced worker whose upload stalled writes under ITS generation's key,
    never over the repair the current generation parked."""
    return f"{_PREFIX}/{job}/held-repair-g{int(generation)}.cad"


def held_record_key(job: str, generation: int = 0) -> str:
    """Where the held repair's record (its repair report and result contract) lives. Keyed like
    `held_cad_key`."""
    return f"{_PREFIX}/{job}/held-repair-g{int(generation)}.json"


def held_keys(job: str, generations: int = 0) -> list[str]:
    """Every object a held repair of `job` may have left, through execution generation `generations`."""
    return [key for g in range(max(int(generations), 0) + 1)
            for key in (held_cad_key(job, g), held_record_key(job, g))]


def mesh_hints_key(job: str, digest: str) -> str:
    """Where a returned STEP's mesh-size hints sidecar lives. Content-addressed."""
    return f"{_PREFIX}/{job}/mesh-hints-{digest[:16]}.json"


def repair_viewer_key(job: str, digest: str) -> str:
    """Where the repair viewer's payload (application/repair_viewer.py) lives. Content-addressed."""
    return f"{_PREFIX}/{job}/repair-viewer-{digest[:16]}.json"


def result_key_beside(output_object_key: str) -> str:
    return output_object_key.rsplit("/", 1)[0] + "/result.json"


def progress_key_beside(output_object_key: str) -> str:
    """Where a running remote mesher says which stage it is at (runtime/mesh_runner's beacon)."""
    return output_object_key.rsplit("/", 1)[0] + "/progress.json"


def partial_key_beside(output_object_key: str, stage: str) -> str:
    """Where a running remote mesher leaves a boundary surface of the mesh-so-far.

    A SIBLING of the beacon and of the result, derived the same way, and deliberately NOT inside
    the beacon: the beacon is a tiny blob written on a 30-second timeout as a courtesy, and a few
    megabytes of geometry through it would make a mesh wait on a viewer frame.

    `stage` names the phase, so a second frame later cannot overwrite the first. It is restricted
    to the phase names this repo publishes rather than interpolated as given: this becomes an
    object path, and the keys beside it are the ones a run's own exchange is made of.
    """
    if stage not in PARTIAL_STAGES:
        raise ValueError(f"{stage!r} is not a published mesh phase; one of {PARTIAL_STAGES}")
    return f"{output_object_key.rsplit('/', 1)[0]}/partial-{stage}.json"


def is_partial_key(object_key: str) -> bool:
    """Whether `object_key` is a key THIS module could have derived for a partial.

    Checked again at the point of reading, even though the key comes from the run's own event log
    rather than from a request: a key is an object path, and one place deriving it is not the same
    as one place trusting it.
    """
    import re
    return bool(re.fullmatch(rf"{_PREFIX}/[0-9a-f]{{64}}/partial-(?:{'|'.join(PARTIAL_STAGES)})\.json",
                             str(object_key or "")))
