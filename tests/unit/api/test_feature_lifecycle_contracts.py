# Responsibility: Verify the lifecycle invariants a durable field or public route is only useful under.
# Boundaries: the typed request boundary, the reconstruction refusal, the dispatch record and the served route set.
from __future__ import annotations

import pathlib

import pytest

_FLAG = {"x": 0.9, "y": 0.1, "z": 0.0, "span": 0.05, "patch": "wing", "note": "collapsed"}


# accept never rebuilds, so it cannot carry rebuild flags

def test_accept_with_no_flags_is_accepted():
    from meshpipeline.api.schemas.job import DisputeIn

    body = DisputeIn(flags=[], comment="good enough for my study", mode="accept")
    assert body.mode == "accept" and body.flags == []


def test_accept_preserves_its_comment():
    from meshpipeline.api.schemas.job import DisputeIn

    body = DisputeIn(flags=[], comment="the wake is coarse but fine for this study", mode="accept")
    assert body.comment == "the wake is coarse but fine for this study"


@pytest.mark.parametrize("n", [1, 2])
def test_accept_with_flags_is_refused(n):
    from pydantic import ValidationError

    from meshpipeline.api.schemas.job import DisputeFlag, DisputeIn

    with pytest.raises(ValidationError) as exc:
        DisputeIn(flags=[DisputeFlag(**_FLAG) for _ in range(n)], comment="", mode="accept")
    text = str(exc.value)
    assert "accept" in text and "rebuild" in text
    # the refusal explains the product rule; it leaks no identifier, key or payload detail
    for leak in ("of_job_id", "owner", "job_id", "0.9", "wing", "collapsed"):
        assert leak not in text, f"the public refusal leaked {leak!r}"


def test_rebuild_with_flags_is_still_accepted():
    from meshpipeline.api.schemas.job import DisputeFlag, DisputeIn

    body = DisputeIn(flags=[DisputeFlag(**_FLAG)], comment="fix the root", mode="rebuild")
    assert len(body.flags) == 1 and body.flags[0].patch == "wing"


def test_the_shipped_ui_accept_action_sends_no_flags():
    import pathlib
    import re

    src = pathlib.Path("ui/js/viewer/dispute.js").read_text()
    accept = src[src.index("export function acceptMesh"):]
    call = re.search(r"disputeReview\([^)]*\)", accept)
    assert call, "acceptMesh no longer calls disputeReview"
    assert "flags: []" in call.group(0), f"the accept action sends flags: {call.group(0)}"


def test_the_shipped_ui_cancel_control_asks_before_it_calls():
    import pathlib
    import re

    src = pathlib.Path("ui/js/shell/cancel.js").read_text()
    body = src[src.index("export function confirmCancel"):]
    # the confirm step: the call is wired to a button inside a modal, never made on entry
    assert "modal(" in body and 'querySelector("#c-go")' in body and "cancelJob(" in body
    assert body.index("modal(") < body.index("cancelJob("), "cancelJob runs before the confirm modal"
    api = pathlib.Path("ui/js/api/endpoints.js").read_text()
    assert re.search(r"/api/v1/simulation/\$\{jobId\}/cancel", api), "the UI does not know the cancel route"
    # the control only appears on a LIVE run: the entrypoint reveals it where it attaches the stream
    main = pathlib.Path("ui/js/main.js").read_text()
    assert main.count("Stage.showCancel()") == 2, "the Cancel control is not revealed on both live paths"
    assert "isTerminalStatus(job.status)" in main


def test_a_hand_built_accept_payload_cannot_enter_the_review_graph():
    # DEFENCE IN DEPTH: a payload that never passed the schema still reaches the graph through
    # dispatch_payload. Entering with both would compose the human-flag axis and promise a rebuild
    # accept mode never performs.
    from meshpipeline.application.job_service import resolve_dispute_seed
    from meshpipeline.errors import SystemFailure

    class _Log:
        def warning(self, *a, **k): pass
        def info(self, *a, **k): pass

    bad = {"of_job_id": "p-1", "mode": "accept", "comment": "", "flags": [_FLAG]}
    with pytest.raises(SystemFailure) as exc:
        resolve_dispute_seed(bad, jlog=_Log())
    assert "accept" in str(exc.value)


def test_the_conditional_axis_is_never_composed_for_an_accepted_mesh():
    # The invariant's point: no accepted mesh can reach a rubric that promises a rebuild.
    from meshpipeline.contracts import human_flags as HF
    from meshpipeline.engines.quality_criteria import (
        HUMAN_FEEDBACK_AXIS_NAME,
        compose_review_rubric,
    )

    accept_no_flags = {"of_job_id": "p", "mode": "accept", "comment": "fine", "flags": []}
    axes = compose_review_rubric("gmsh", "external_cfd", accept_no_flags, HF.PHASE_PARENT)
    assert HUMAN_FEEDBACK_AXIS_NAME not in {a.name for a in axes}


# the served route set is the supported route set

def test_the_removed_quality_route_is_absent_from_the_served_surface():
    from meshpipeline.api.app import app

    paths = set(app.openapi()["paths"])
    assert "/api/v1/simulation/{job_id}/quality" not in paths
    # the surface route, which carries the same quality projection, is still served
    assert "/api/v1/simulation/{job_id}/surface" in paths


def test_the_served_routes_are_exactly_the_supported_set():
    from meshpipeline.api.app import app

    served = {(m.upper(), p)
              for p, ops in app.openapi()["paths"].items() for m in ops}
    expected = {
        ("GET", "/api/v1/api-keys"),             # the caller's own keys, minus the secret half
        ("POST", "/api/v1/api-keys"),            # mints a key; console session only
        ("DELETE", "/api/v1/api-keys/{key_id}"), # revokes a key; console session only
        ("GET", "/api/v1/chat"),                 # the caller's own conversations, keyset paged
        ("GET", "/api/v1/chat/history/{session_id}"),
        ("POST", "/api/v1/chat/message"),
        ("GET", "/api/v1/chat/engineer/{session_id}/{key}"),  # the console polls the AI mesh engineer's reply
        ("POST", "/api/v1/chat/engineer/{session_id}/stop"),  # the workspace chat's Stop
        # THE PART'S ONE LIVE CARD (api/v1/chat_card.py, CHAT-card1): read at any moment, and its Proceed - the only
        # request of the chat that starts a mesh, a family, a study or a version
        ("GET", "/api/v1/chat/card/{session_id}"),
        ("POST", "/api/v1/chat/card/{session_id}/approve"),
        ("POST", "/api/v1/chat/card/{session_id}/repair"),      # its repair choice: direct, or repair first
        ("POST", "/api/v1/chat/notes"),          # the console's notes box, kept word for word
        ("DELETE", "/api/v1/chat/notes/{session_id}/{note_id}"),  # PLAN-fea-46: Undo of an offer pressed
        ("POST", "/api/v1/chat/attachments"),    # a picture or text file attached in either box (NOTE-16)
        ("GET", "/api/v1/chat/attachments/{session_id}/{attachment_id}"),  # owner only, never sniffed
        ("GET", "/api/v1/client-config"),
        ("GET", "/api/v1/credits"),
        ("GET", "/api/v1/credits/history"),      # the org's credit ledger, keyset paged
        # BILLING, scoped to the caller's own organisation.
        ("GET", "/api/v1/billing"),              # the org's plan, status and period
        ("GET", "/api/v1/billing/plans"),        # the tiers this deployment can actually sell
        ("POST", "/api/v1/billing/checkout"),    # opens a hosted checkout for a purchasable tier
        ("POST", "/api/v1/billing/credits/checkout"), # opens hosted checkout for one-off credits
        ("POST", "/api/v1/billing/portal"),      # opens the provider's card/invoice/cancel surface
        ("POST", "/api/v1/billing/plan"),        # a hosted subscriber tier-change surface
        # THE CROSS-TENANT SURFACE, behind ADMIN_API_KEY rather than a tenant credential. Its
        # consumer is the admin console's Billing page, not a customer.
        ("GET", "/api/v1/admin/billing/organizations"),
        ("GET", "/api/v1/admin/billing/organizations/{organization_id}"),
        ("GET", "/api/v1/admin/billing/organizations/{organization_id}/invoices"),
        ("POST", "/api/v1/admin/billing/organizations/{organization_id}/invoices"),
        ("GET", "/api/v1/admin/billing/organizations/{organization_id}/ledger"),
        ("GET", "/api/v1/admin/billing/plans"),
        ("GET", "/api/v1/admin/billing/usage"),
        # The meter sweep, reachable over HTTP because the hosted deployment runs no Celery Beat -
        # its consumer is a scheduler, and without it debits never reach the provider.
        ("POST", "/api/v1/admin/billing/meter/sweep"),
        # LAUNCH OPS, cross-tenant and behind the same admin credential. Its consumer is the admin
        # console's Activity and Customers sections.
        ("GET", "/api/v1/admin/ops/activity"),
        ("GET", "/api/v1/admin/ops/jobs/{job_id}/why"),
        ("GET", "/api/v1/admin/ops/jobs/{job_id}/repair-trace"),  # dev diagnostics (lane D)
        ("GET", "/api/v1/admin/ops/jobs/{job_id}/run-log"),  # the admin console's run log view
        ("GET", "/api/v1/admin/ops/organizations"),
        ("GET", "/api/v1/admin/ops/organizations/{organization_id}"),
        ("POST", "/api/v1/admin/ops/organizations/{organization_id}/credit-grants"),
        ("POST", "/api/v1/admin/ops/organizations/{organization_id}/manual-plan"),
        # THE OPERATOR REPAIR QUEUE, cross-tenant behind the same admin credential, because the
        # people working it are this service's own staff and the queue is one list over every
        # customer's repair jobs. Its writes name the operator, who the shared credential cannot.
        ("GET", "/api/v1/admin/repair/queue"),
        ("GET", "/api/v1/admin/repair/throughput"),
        ("GET", "/api/v1/admin/repair/jobs/{job_id}"),
        ("POST", "/api/v1/admin/repair/jobs/{job_id}/assign"),
        ("POST", "/api/v1/admin/repair/jobs/{job_id}/decide"),
        # THE STANDALONE REPAIR JOB (CRS v3 Task 27): re-dispatch an existing job as a repair job.
        # Admin-only by design - no product endpoint builds a dispatch payload, so there is no
        # customer field to carry a goal. Its consumer is the operator, by hand, with the admin
        # credential; it has NO console or api-client caller yet. 409 unless
        # CAD_REPAIR_STANDALONE_JOBS is `live`.
        ("POST", "/api/v1/admin/repair/jobs/{job_id}/standalone"),
        # THE PROVIDER'S OWN CALLER. Not a capability a person invokes: it is authenticated by
        # signature rather than by any credential of ours, which is why it is listed apart.
        ("POST", "/api/v1/webhooks/stripe"),
        ("GET", "/api/v1/organization"),         # the caller's own organisation and its members
        # THE TEAM'S MESHING STANDARD (the console's Meshing settings), the caller's own organisation's
        ("GET", "/api/v1/organization/meshing-standard"),
        ("PUT", "/api/v1/organization/meshing-standard"),   # console session only; read once on save
        # CRS v5 beta "Bypass permission": whether the organisation's runs may auto-accept repairs
        # (the console's Meshing settings, PR 3); owner only, console session only, audited
        ("GET", "/api/v1/organization/repair-settings"),
        ("PUT", "/api/v1/organization/repair-settings"),
        # CRS v5 beta, Decision 2: the repair view (original + repaired CAD, pins, deviation) and
        # the repair report as HTML and JSON - the console's repair result (PR 3)
        ("GET", "/api/v1/simulation/{job_id}/repair/surfaces"),
        ("POST", "/api/v1/simulation/{job_id}/faces/at"),  # the CAD face under a click on a delivered mesh (chat chip)
        ("GET", "/api/v1/simulation/{job_id}/repair/report.html"),
        ("GET", "/api/v1/simulation/{job_id}/repair/report.json"),
        ("GET", "/api/v1/simulation"),           # the tenant's run list, keyset paged
        ("GET", "/api/v1/simulation/{job_id}"),
        # a NEW download link for one deliverable, minted at click time; its life scales with size
        ("GET", "/api/v1/simulation/{job_id}/artifacts/{artifact_id}/download"),
        ("POST", "/api/v1/simulation/{job_id}/dispute"),
        ("POST", "/api/v1/simulation/{job_id}/cancel"),  # the owner stops a run; 409 once finished
        ("GET", "/api/v1/simulation/{job_id}/review"),               # a parked run's unsure defects, grouped
        ("POST", "/api/v1/simulation/{job_id}/review/decision"),     # accept, leave, redirect or apply to a group
        ("POST", "/api/v1/simulation/{job_id}/review/run"),          # close the park and re-run with the decisions
        ("GET", "/api/v1/simulation/{job_id}/surface"),
        ("GET", "/api/v1/simulation/{job_id}/surface.vtk"),     # the viewer's ParaView export
        ("GET", "/api/v1/simulation/{job_id}/report.html"),     # the Mesh report, a download of its own
        ("GET", "/api/v1/simulation/{job_id}/signoff.html"),    # RESULT-7: the sign-off report with a solver's table
        ("POST", "/api/v1/upload/step-file"),
        # THE DIRECT UPLOAD for a file too large for a request body: begin (a signed PUT URL for
        # one object), then finish (the multipart route's checks on the bytes that arrived). The
        # console sends every large file this way; API clients follow the same three steps.
        ("POST", "/api/v1/upload/direct"),
        ("POST", "/api/v1/upload/direct/{upload_id}/finalize"),
        ("GET", "/api/v1/geometry/{session_id}/check"),          # the geometry check: proposal + pictures
        ("POST", "/api/v1/geometry/{session_id}/check/confirm"),  # what the user confirmed on the picture
        ("GET", "/api/v1/geometry/{session_id}/check/skin"),      # the part's skin, for the 3D stage
        ("GET", "/api/v1/geometry/{session_id}/check/parts"),     # which parts the notes mean (the checklist)
        ("POST", "/api/v1/geometry/{session_id}/check/parts"),    # the parts the user picked for one phrase
        ("GET", "/api/v1/geometry/{session_id}/check/parts/{name}.png"),  # the checklist card's pictures
        ("GET", "/api/v1/geometry/{session_id}/check/parts/model"),  # the checklist's model, turned in 3D
        ("POST", "/api/v1/geometry/{session_id}/check/parts/finalize"),  # Finalize notes: read the parts they name
        ("GET", "/api/v1/geometry/{session_id}/check/model"),     # the "Your model" panel (NOTE-spec1)
        ("POST", "/api/v1/geometry/{session_id}/check/model"),    # the user's edits on it (NOTE-spec3)
        ("POST", "/api/v1/geometry/{session_id}/check/model/read"),  # the user's words read into it
        ("POST", "/api/v1/geometry/{session_id}/check/faces/at"),  # NOTE-17: the face under a click on the stage
        ("GET", "/api/v1/geometry/{session_id}/check/shell-surface"),  # SHSTAGE-4: the mid-surface over the part
        ("GET", "/api/v1/geometry/{session_id}/check/edge-health"),  # VIEW-1: the part's edges by class
        ("GET", "/api/v1/geometry/{session_id}/check/plan-sizes"),   # VIEW-2: each face's planned size
        ("GET", "/api/v1/geometry/{session_id}/check/thickness"),    # VIEW-3: each face's measured wall
        ("POST", "/api/v1/geometry/{session_id}/check/retry"),    # run the scout or the naming again
        ("POST", "/api/v1/ws/ticket"),
        ("POST", "/api/v1/ws/chat-ticket"),
        ("GET", "/api/v1/simulation/{job_id}/section.bin"),   # an FEA solid's inside, for the viewer's Section   # the chat push: the engineer's status lines and reply ready
        # THE WORKSPACE BUILD LEDGER (workspace A1, api/v1/workspace/builds.py): the workspace's builds list, one
        # build, its outputs, the plot's fields and series, and one measure's spread - read by the workspace UI
        ("GET", "/api/v1/parts/{sid}/builds"),
        ("GET", "/api/v1/parts/{sid}/builds/{n}"),
        ("GET", "/api/v1/parts/{sid}/builds/{n}/outputs"),
        ("GET", "/api/v1/parts/{sid}/builds/{n}/histogram"),
        ("GET", "/api/v1/parts/{sid}/builds/{n}/spreads"),
        ("GET", "/api/v1/parts/{sid}/fields"),
        ("POST", "/api/v1/parts/{sid}/series"),
        # workspace measures (package 03): a build's surface and grid surface for the viewer, and one compare picture
        ("GET", "/api/v1/parts/{sid}/builds/{n}/surface"),
        ("GET", "/api/v1/parts/{sid}/builds/{n}/grid-surface"),
        ("GET", "/api/v1/parts/{sid}/builds/{n}/compare/{name}.png"),
        # workspace studies (package 04): a part's studies, one study, its Stop, and a picture a worker chose
        ("GET", "/api/v1/parts/{sid}/studies"),
        ("GET", "/api/v1/parts/{sid}/studies/{study_id}"),
        ("POST", "/api/v1/parts/{sid}/studies/{study_id}/stop"),
        ("GET", "/api/v1/parts/{sid}/studies/{study_id}/builds/{build}/pictures/{name}"),
        # workspace versions (package 06): a part's versions, one version, the diff with an earlier one, a fresh
        # bundle link, and the soft delete
        ("GET", "/api/v1/parts/{sid}/versions"),
        ("GET", "/api/v1/versions/{version_id}"),
        ("GET", "/api/v1/versions/{version_id}/diff"),
        ("GET", "/api/v1/versions/{version_id}/bundle"),
        ("DELETE", "/api/v1/versions/{version_id}"),
        # THE DATA-SUBJECT ROUTES (docs/compliance/dsar-runbook.md). Console session only - an API
        # key is refused both - because a leaked key must not export a tenant wholesale or erase it.
        ("GET", "/api/v1/account/export"),       # everything held about the caller, one JSON file
        ("POST", "/api/v1/account/erasure"),     # delete the account; typed address to confirm
    }
    v1 = {r for r in served if r[1].startswith("/api/v1/")}
    assert v1 == expected, (
        "the versioned API surface changed. Every route here is a supported capability with a "
        f"caller; adding one without a consumer is what made /quality dead code.\n"
        f"  added:   {sorted(v1 - expected)}\n  removed: {sorted(expected - v1)}")


def test_no_tracked_source_references_the_removed_endpoint():
    import subprocess

    # THIS FILE IS EXCLUDED, because it necessarily names the symbol it is asserting about - and a
    # search that matches itself never fails. A git failure is also a failure here: an empty result
    # from a command that did not run would be a vacuous pass, which is the shape of the very
    # problem this suite exists for.
    proc = subprocess.run(
        ["git", "grep", "-n", "get_quality", "--", "src", "tests", "ui", "docs",
         f":(exclude){pathlib.Path(__file__).name}", ":(exclude)*test_feature_lifecycle_contracts.py"],
        capture_output=True, text=True)
    assert proc.returncode in (0, 1), (
        f"the search itself failed ({proc.returncode}); an empty result would prove nothing: "
        f"{proc.stderr.strip()[:200]}")
    hits = proc.stdout.strip()
    assert hits == "", f"a caller of the removed endpoint survives:\n{hits}"


# durable lifecycle fields have a writer and a reader

def test_the_dispatch_bookkeeping_columns_have_a_writer():
    import inspect

    from meshpipeline.persistence.repositories.job_repository import JobRepository

    src = inspect.getsource(JobRepository.mark_launched)
    for field in ("pipeline_backend", "pipeline_submitted_at", "pipeline_dispatch_state"):
        assert field in src, f"{field} has no writer at the dispatch authority"


def test_the_acceptance_record_is_written_only_once():
    import inspect

    from meshpipeline.persistence.repositories.job_repository import JobRepository

    src = inspect.getsource(JobRepository.mark_launched)
    # the idempotency guard is what stops a redelivery moving the original acceptance moment
    assert "pipeline_submitted_at.is_(None)" in src


def test_the_reconciliation_claim_is_due_time_aware():
    import inspect

    from meshpipeline.persistence.repositories.reconciliation_repository import (
        ReconciliationRepository,
    )

    claim = inspect.getsource(ReconciliationRepository.claim_pending)
    assert "next_attempt_at" in claim, "the claim ignores the schedule the column exists for"
    assert "func.now()" in claim, "the due comparison must be made by the database, not the worker"
    assert "skip_locked=True" in claim, "concurrent claimers must still be mutually exclusive"


def test_the_source_cleanup_claim_honours_an_upload_hold():
    # A direct upload's bytes may still be arriving long after its intent was committed; a sweep
    # that claimed it anyway would close it as "absent" or delete the object mid-transfer.
    import inspect

    from meshpipeline.persistence.repositories.source_cleanup_repository import (
        SourceCleanupRepository,
    )

    claim = inspect.getsource(SourceCleanupRepository.claim_pending)
    assert "next_attempt_at" in claim, "the claim ignores the hold the column exists for"
    assert "is_(None)" in claim, "an intent with no hold (every multipart upload) must stay due"
    assert "func.now()" in claim, "the due comparison must be made by the database"
    assert "skip_locked=True" in claim, "concurrent claimers must still be mutually exclusive"
    record = inspect.getsource(SourceCleanupRepository.record_intent)
    assert "next_attempt_at" in record and "func.now()" in record


def test_the_retry_delay_is_a_catalogue_setting():
    import meshpipeline.settings.policy as polcfg
    from meshpipeline.settings.inventory import all_vars

    assert isinstance(polcfg.RECONCILE_RETRY_DELAY_SECONDS, int)
    assert polcfg.RECONCILE_RETRY_DELAY_SECONDS > 0
    names = {v.name for v in all_vars()}
    assert "RECONCILE_RETRY_DELAY_SECONDS" in names, "the setting is not in the one catalogue"
