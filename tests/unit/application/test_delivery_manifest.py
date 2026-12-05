# Responsibility: Verify the delivery manifest states only what the durable rows support, and names what is missing before a parcel is handed over.
from __future__ import annotations

from datetime import UTC, datetime

from meshpipeline.application.delivery_manifest import (
    DELIVERY_MANIFEST_VERSION,
    build,
    evidence_gaps,
)
from meshpipeline.persistence.models import ArtifactType

_WHEN = datetime(2026, 10, 4, 12, 0, tzinfo=UTC)


class _Row:
    def __init__(self, artifact_type, *, logical_key=None, checksum="abc123", size=1024,
                 attempt=0, generation=1):
        self.artifact_type = artifact_type
        self.logical_key = logical_key or artifact_type.value
        self.storage_key = f"jobs/j1/{self.logical_key}"
        self.checksum = checksum
        self.size_bytes = size
        self.delivery_attempt = attempt
        self.execution_generation = generation
        self.created_at = _WHEN


def _delivered(**over) -> dict:
    return {"status": "succeeded", "outcome_code": "success", "required_ready": True, **over}


def test_the_manifest_lists_every_artifact_with_its_integrity_claim():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered())

    assert manifest["manifest_version"] == DELIVERY_MANIFEST_VERSION
    entry = manifest["artifacts"][0]
    assert entry["class"] == "mesh_bundle"
    assert entry["checksum"] == "abc123" and entry["size_bytes"] == 1024
    # so a customer or a support engineer can prove the file they hold is the file we delivered
    assert entry["storage_key"] == "jobs/j1/mesh_bundle"
    assert entry["delivered_at"] == _WHEN.isoformat()


def test_the_viewer_payload_is_delivered_but_never_offered_as_a_download():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle),
                                             _Row(ArtifactType.viewer_data)],
                     final_result=_delivered())

    # it is what the VIEWER consumes; listing it would put an internal JSON blob in the
    # deliverables panel beside the engine case
    assert "viewer_data" in manifest["delivered_classes"]
    assert [e["class"] for e in manifest["customer_visible"]] == ["mesh_bundle"]


def test_the_repaired_file_is_offered_to_the_customer():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle),
                                             _Row(ArtifactType.repaired_cad),
                                             _Row(ArtifactType.repair_report)],
                     final_result=_delivered())

    # they paid for the fixed geometry as much as for the mesh built from it
    assert {e["class"] for e in manifest["customer_visible"]} == {
        "mesh_bundle", "repaired_cad", "repair_report"}


def test_the_manifest_says_which_bytes_the_mesh_was_built_from():
    lineage = {"original": {"source_id": "s1", "sha256": "a" * 64, "size_bytes": 10},
               "repaired": {"source_id": "s2", "sha256": "b" * 64, "size_bytes": 11},
               "engine_staged_for": "snappy"}
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered(repair_lineage=lineage))

    # "we fixed your file and meshed the fix" is a different claim from "we meshed your file"
    assert manifest["built_from_repaired_geometry"] is True
    assert manifest["source_identity"]["sha256"] == "a" * 64
    assert manifest["repair_lineage"]["engine_staged_for"] == "snappy"


def test_a_job_that_meshed_the_upload_claims_no_repair():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered())
    assert manifest["built_from_repaired_geometry"] is False
    assert manifest["repair_lineage"] == {} and manifest["source_identity"] == {}


def test_every_caveat_the_result_carries_is_in_the_parcel_too():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered(
                         requirement_caveats=[{"key": "wake_length", "measured": "4.2D"}],
                         optional_warnings=["mesh"]))

    # a customer reading what they were given must not have to find the caveats somewhere else
    assert manifest["requirement_caveats"][0]["key"] == "wake_length"
    assert manifest["optional_warnings"] == ["mesh"]


def test_readiness_is_taken_from_the_terminal_record_not_recomputed():
    # two authorities on whether a job delivered is one too many: the manifest repeats the
    # record's answer even when the rows might suggest another
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result={"required_ready": False, "missing_outputs": ["viewer_data"]})
    assert manifest["required_ready"] is False
    assert manifest["missing_outputs"] == ["viewer_data"]


def test_a_manifest_with_no_result_claims_nothing():
    manifest = build(job_id="j1", artifacts=[], final_result=None)
    assert manifest["required_ready"] is False
    assert manifest["artifacts"] == [] and manifest["delivered_classes"] == []
    assert manifest["built_from_repaired_geometry"] is False


def test_a_malformed_lineage_is_ignored_rather_than_crashing_a_read():
    # an older or hand-edited record must never break the page that shows a customer their files
    manifest = build(job_id="j1", artifacts=[], final_result={"repair_lineage": "not-a-mapping"})
    assert manifest["repair_lineage"] == {}
    assert manifest["built_from_repaired_geometry"] is False


# WHAT IS MISSING BEFORE WE HAND IT OVER


def test_a_complete_ordinary_delivery_has_no_gaps():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle),
                                             _Row(ArtifactType.viewer_data)],
                     final_result=_delivered())
    assert evidence_gaps(manifest) == []


def test_a_mesh_that_never_arrived_is_a_gap():
    manifest = build(job_id="j1", artifacts=[], final_result={"required_ready": False})
    assert any("required mesh deliverables" in g for g in evidence_gaps(manifest))


def test_a_repaired_delivery_without_the_repaired_file_is_incomplete():
    lineage = {"original": {"source_id": "s1", "sha256": "a" * 64}}
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered(repair_lineage=lineage))

    gaps = evidence_gaps(manifest)
    # the mesh arrived, so `required_ready` is satisfied - but a service that fixed a customer's
    # CAD and will not give it back has delivered half the work
    assert manifest["required_ready"] is True
    assert any("cannot download" in g for g in gaps)
    assert any("no report explains what changed" in g for g in gaps)


def test_a_repaired_delivery_with_its_evidence_is_complete():
    lineage = {"original": {"source_id": "s1", "sha256": "a" * 64}}
    manifest = build(job_id="j1",
                     artifacts=[_Row(ArtifactType.mesh_bundle), _Row(ArtifactType.repaired_cad),
                                _Row(ArtifactType.repair_report)],
                     final_result=_delivered(repair_lineage=lineage))
    assert evidence_gaps(manifest) == []


def test_a_repaired_delivery_that_cannot_name_the_original_is_incomplete():
    manifest = build(job_id="j1",
                     artifacts=[_Row(ArtifactType.mesh_bundle), _Row(ArtifactType.repaired_cad),
                                _Row(ArtifactType.repair_report)],
                     final_result=_delivered(repair_lineage={"engine_staged_for": "snappy"}))
    assert any("does not identify the original upload" in g for g in evidence_gaps(manifest))


def test_the_served_manifest_states_its_own_gaps():
    """`evidence_gaps` was never called by production code, so a repaired delivery whose repaired
    file failed to upload still served `required_ready: True` with no warning at all."""
    lineage = {"original": {"source_id": "s0", "sha256": "a" * 64}}
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle),
                                             _Row(ArtifactType.repair_report)],
                     final_result=_delivered(repair_lineage=lineage))
    assert manifest["required_ready"] is True
    assert any("cannot download" in g for g in manifest["evidence_gaps"])
    clean = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                  final_result=_delivered())
    assert clean["evidence_gaps"] == []


_SIMP = {"original": {"source_id": "s0", "sha256": "a" * 64}, "simplified": {"source_id": "s1", "sha256": "b" * 64},
         "features": ["hole1"], "estimated_change": -1e-5, "meshed": True}


def test_a_simplified_delivery_says_the_mesh_was_built_from_the_simplified_part():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle), _Row(ArtifactType.simplified_cad)],
                     final_result=_delivered(simplify_lineage=_SIMP))
    assert manifest["built_from_simplified_geometry"] is True and manifest["built_from_repaired_geometry"] is False
    assert manifest["source_identity"] == _SIMP["original"] and manifest["simplify_lineage"]["features"] == ["hole1"]
    assert evidence_gaps(manifest) == []


def test_a_simplified_delivery_without_the_simplified_file_is_incomplete():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered(simplify_lineage=_SIMP))
    assert any("simplified geometry the customer cannot download" in g for g in evidence_gaps(manifest))


def test_a_failed_simplified_run_is_not_told_it_lacks_the_simplified_file():
    # no mesh delivered: the STEP is not handed back on purpose, and the not-ready gap already says what is missing
    fr = _delivered(simplify_lineage=_SIMP)
    manifest = build(job_id="j1", artifacts=[], final_result={**fr, "required_ready": False})
    gaps = evidence_gaps(manifest)
    assert not any("simplified geometry the customer cannot download" in g for g in gaps)
    assert any("not all ready" in g for g in gaps)
    # ...and whatever the record says of the mesh, a run that did not succeed is handed none back: no gap
    failed = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)], final_result={**fr, "status": "failed"})
    assert not any("simplified geometry the customer cannot download" in g for g in evidence_gaps(failed))


def test_a_simplified_part_a_handback_repaired_is_still_simplified_geometry_and_names_the_upload():
    # the mesh came from the simplified part as a handback repaired it: both claims hold, it is handed back as the
    # repaired CAD, and the source is the customer's upload - never the simplified intermediate they never saw
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle), _Row(ArtifactType.repaired_cad),
                                             _Row(ArtifactType.repair_report)],
                     final_result=_delivered(simplify_lineage={**_SIMP, "meshed": False, "repaired_after": True},
                                             repair_lineage={"original": _SIMP["simplified"],
                                                             "upload": _SIMP["original"]}))
    assert manifest["built_from_simplified_geometry"] is True and manifest["built_from_repaired_geometry"] is True
    assert manifest["source_identity"] == _SIMP["original"]
    assert evidence_gaps(manifest) == []


def test_a_dispute_that_delivered_a_simplified_mesh_again_says_what_it_was_built_from():
    # accept mode: the same mesh, built from geometry another job simplified - said, with that job named; its STEP was
    # delivered there, so its absence here is no gap
    inherited = {k: _SIMP[k] for k in ("original", "simplified", "features", "estimated_change")}
    manifest = build(job_id="j2", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered(simplify_lineage={**inherited, "inherited_from": "j1"}))
    assert manifest["built_from_simplified_geometry"] is True
    assert manifest["simplify_lineage"]["inherited_from"] == "j1" and manifest["source_identity"] == _SIMP["original"]
    assert evidence_gaps(manifest) == []


def test_a_dispute_delivering_a_mesh_simplified_after_a_repair_names_the_customers_upload():
    # the parent repaired, then simplified: its record's `original` is the repaired part, a file the customer never
    # uploaded - the dispute (no repair of its own) names the upload the record carries
    inherited = {**{k: _SIMP[k] for k in ("simplified", "features", "estimated_change")},
                 "original": {"sha256": "r" * 64}, "upload": {"sha256": "u" * 64}, "inherited_from": "j1"}
    manifest = build(job_id="j2", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered(simplify_lineage=inherited))
    assert manifest["source_identity"] == {"sha256": "u" * 64}


def test_an_older_record_without_the_upload_still_names_the_repairs_original():
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle)],
                     final_result=_delivered(repair_lineage={"original": {"sha256": "a" * 64}}))
    assert manifest["source_identity"] == {"sha256": "a" * 64}


def test_after_a_repair_the_source_is_still_the_upload():
    upload = {"source_id": "s-up", "sha256": "c" * 64}
    manifest = build(job_id="j1", artifacts=[_Row(ArtifactType.mesh_bundle), _Row(ArtifactType.repaired_cad),
                                             _Row(ArtifactType.repair_report), _Row(ArtifactType.simplified_cad)],
                     final_result=_delivered(repair_lineage={"original": upload}, simplify_lineage=_SIMP))
    assert manifest["source_identity"] == upload and evidence_gaps(manifest) == []


def test_the_simplified_step_is_handed_back_only_on_a_run_that_delivers_a_mesh():
    # it is offered as the part the mesh was built from: a failed run built none
    import inspect

    import meshpipeline.application.pipeline_run as pr
    body = inspect.getsource(pr)
    at = body.index("await deliver_simplified_cad(")
    gate = body.rindex("if (final_status == JobStatus.succeeded and _simp_lineage.get(\"simplified_geometry\")", 0, at)
    assert at - gate < 2500
    # ...and AFTER the mesh delivery, whose failure downgrades the run
    assert body.index("_decision = apply_delivery(_decision, _delivery)") < gate
