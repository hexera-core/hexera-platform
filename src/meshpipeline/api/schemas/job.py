# Responsibility: Declare the request and response shapes of the job and dispute endpoints.
# Boundaries: the wire contract; no behaviour.
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from meshpipeline.persistence.models import ArtifactType, JobStatus


class ArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    artifact_type: ArtifactType
    download_url: str
    size_bytes: int
    created_at: datetime
    # WHAT IT IS, in the user's words. The ENGINE declares it (Deliverable.label) -
    # the UI used to hardcode "OpenFOAM case" for every engine, which mislabelled a
    # gmsh Abaqus deck. A client renders this string; it never maps a type itself.
    label: str = ""


class DownloadLinkOut(BaseModel):
    """A freshly signed link for one deliverable, minted when the user clicks Download."""

    artifact_id: uuid.UUID
    download_url: str
    #: how long the link stays valid from now; it scales with the file's size
    expires_in_seconds: int
    size_bytes: int = 0


class JobStatus_(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: JobStatus
    current_attempt: int
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    ended_at: datetime | None = None
    artifacts: list[ArtifactOut] = []
    # A FAILED run can still have produced a mesh (gates passed, the reviewer just
    # would not sign it off - the bounded retry loop ran out). The user is entitled
    # to see it and judge it, so the status carries the review outcome and whether
    # there is anything to render. `mesh_available` NEVER implies validated.
    mesh_available: bool = False
    reviewer_verdict: str | None = None
    reviewer_reasoning: str = ""
    reviewer_findings: list[str] = []
    # The application-owned terminal verdict (deterministic message + sanitized facts), rendered
    # from durable state - never model prose. Present once the job is finalized; survives restart.
    final_message: str | None = None
    # WHAT THE CUSTOMER WAS GIVEN, as one parcel: every artifact with its integrity claim, the
    # caveats that came with it, and - when we repaired their geometry - which bytes the mesh was
    # actually built from. Composed from the durable artifact rows and the terminal record
    # (application/delivery_manifest.py), never from a live run, so it reads the same a year
    # later. None until a job has finalized.
    delivery_manifest: dict | None = None
    final_result: dict | None = None
    # WHAT THE REVIEW CAME TO, in one word (application/final_result.REVIEW_OUTCOMES): "passed",
    # "passed_with_notes" (the measured limits passed a valid mesh with some figures past a limit,
    # which review_concerns lists), "delivered_with_concerns" (a succeeded run whose review left points open - never a pass),
    # "review_inconclusive", or "wrong_problem" (the only way a review fails a run). None before
    # the run ends, or when no review outcome applies. `review_concerns` lists the open points.
    review_outcome: str | None = None
    review_concerns: list[str] = []
    # WORD-tmp1: the things the user typed, counted once (application/final_result.asks_of): {"missed", "total"} -
    # "asks_not_met" names this count on the result screen; None with nothing typed (total 0: not known on an older run)
    review_asks: dict | None = None
    # the AI reviewer's notes on a run the measured limits decided, each labelled
    # "Reviewer note: ..." - shown to the customer, deciding nothing (docs/RULES.md VER)
    review_notes: list[str] = []
    # VER-mark12: A CHANGE RUN'S ANSWER PER MARK ({ordinal, where, asked, status, said, measured, why_not}), read off
    # the durable record (application/mark_results) - the console rings each mark on the new mesh with its row. The
    # console read it here while it lived only inside `final_result`, so each row said "You asked: ..." alone (10 Dec).
    # [] on every run that is no change.
    mark_results: list[dict] = []
    # RESULT-8: the run a change run was made from (its own dispatch payload's), so "Before | After" reads the earlier
    # mesh after a reload too; None on every run that is no change
    changed_from: str | None = None
    # WHY THE OWNER CANCELLED, in their words. Set only on a `cancelled` job, and only when they
    # gave one; the closing line itself is the final_message, the same on every surface.
    cancel_reason: str | None = None
    # WHILE NO WORKER HAS THE JOB. The fleet scales to zero, so a fresh job can sit `pending` for
    # minutes while a VM boots. Set only in that state, from WORKER_WAKE_MINUTES, so the console
    # can say "waiting for a worker to start (about N minutes)" instead of a silent spinner;
    # None once a worker has started (or when the estimate is disabled).
    worker_wake_minutes: int | None = None
    # HOW MANY TIMES THE RUN WAS STARTED AGAIN because the worker running it stopped (0 normally) -
    # the console says "restarted once" beside the run time. Read off the reaper's durable re-run mark
    # (application/maintenance/cleanup.restarts_of), so it reads the same after the run ends.
    restarts: int = 0
    # WHAT THE USER CALLED THE FILE this run meshes - display only, never a path. The console
    # showed it from the upload it made itself, so a reload (or a run opened from a link) lost it;
    # it is read from the run's geometry source so every view of the run can name its file.
    geometry_filename: str | None = None
    # THE CONVERSATION THE RUN CAME FROM, by id. The session's own job link is rewritten by the
    # next run on it (agents/intake/message.py), so the durable direction is job -> session, read
    # off the dispatch payload that has carried it since the run launched. None for a job that
    # did not come out of an intake conversation (an API-key run has nothing to reread).
    session_id: str | None = None
    # THE REPAIR, AS FULLY AS THE MESH (CRS v5 beta, Decision 2; pipeline/repair_result.section):
    # `choice` (meshing | standalone | off), `ran`, `engine`, `outcome`, `problems` (each {id,
    # type, type_text, location {faces, bodies, points}, status, reason_text, change_mm,
    # over_allowed}), `counts`, `meshers_passing`/`meshers_total`, `max_change_mm`,
    # `allowed_change_mm`, `review_threshold_mm` (where review starts - a threshold, not a cap),
    # `volume_ratio`, `size_ratio`, `flags`, `seconds`, `spend_usd`,
    # `needs_review`, `auto_accepted`, `review_bypass`, `waiting_for_review`, `applied`,
    # `accepted_by_person`, `declined_by_person`. Plain words only.
    # Before the run ends it carries the choice the run was dispatched with and `ran: false`.
    repair: dict | None = None


class DisputePickedFace(BaseModel):
    id: str = Field(min_length=1, max_length=128)     # the engine's name for the CAD face (Face_k, Part_k_Face_j, Region_k)
    label: str = Field(default="", max_length=200)    # the chip's plain words


class DisputeFlag(BaseModel):
    x: float
    y: float
    z: float
    span: float | None = None    # view span around the spot (viewer-provided)
    patch: str = ""              # patch the click landed on, if known
    note: str = ""               # the user's concern at this spot
    # the surface's outward normal at the spot (optional): of two faces equally near the mark (an edge), the one
    # facing this way is the one meant (VER-10, cad/face_map.face_at)
    normal: list[float] | None = Field(default=None, min_length=3, max_length=3)
    # VER-mark5: CAD faces PICKED on the finished mesh (POST /simulation/{id}/faces/at): taken as the faces of this mark,
    # never re-guessed from the point (the point and span then only ring the spot on screen)
    faces: list[DisputePickedFace] | None = Field(default=None, max_length=20)
    # VER-mark1: the screen's one-click ask for this mark; the mark's own words (note) beat it when they say more
    ask: Literal["finer", "coarser", "size", "quality", "layers", "look"] | None = None
    # a size typed beside the button, in millimetres
    size_mm: float | None = Field(default=None, gt=0, le=1e6)


class DisputeIn(BaseModel):
    flags: list[DisputeFlag] = []
    comment: str = ""
    # "rebuild"  - the user wants a different mesh (re-review for targeted feedback,
    #              then always rebuild)
    # "accept"   - the user judges the EXISTING mesh good enough for their study, so
    #              the QUALITY BAR is amended (their statement joins the review brief)
    #              and the mesh is RE-REVIEWED against it. The verdict is then honoured:
    #              it can pass and deliver, or still fail. Validity is untouched - the
    #              executor gates already passed and are never user-overridable.
    mode: str = "rebuild"

    @model_validator(mode="after")
    def _accept_carries_no_rebuild_flags(self) -> DisputeIn:
        # THE INVARIANT. `accept` says "this mesh is good enough for my study": it re-reviews the
        # SAME mesh against an amended bar and never rebuilds. A spatial flag is a request to
        # change the mesh at that spot, so the two cannot be asked for in one request. Accepting
        # both would have told the reviewer "the rebuild will be judged against what you record
        # here" about a rebuild that never happens - a false promise made to the model.
        #
        # Refused rather than reinterpreted: silently dropping the flags would discard what the
        # engineer marked, and silently rebuilding would ignore what they said.
        if self.mode == "accept" and self.flags:
            raise ValueError(
                "accepting a mesh cannot carry flagged regions: accept re-reviews this mesh "
                "against your comment and never rebuilds it. Send mode=rebuild to have the "
                "flagged regions rebuilt, or accept with a comment alone.")
        return self


class DisputeFace(BaseModel):
    id: str                      # the engine's name for the CAD face (Face_k, Part_k_Face_j, Region_k)
    label: str = ""              # the chip's plain words ("Face 12 · round Ø15 mm")


class DisputeOut(BaseModel):
    # the NEW job, once the change's card was approved: for kind=change a new run of the same part with the change as
    # a requirement (VER-9); for kind=review the re-review of the same mesh (VER-11). None before that: sending a change
    # puts it on the part's card (`card`), and only the card's Proceed starts it (POST /chat/card/{session_id}/approve)
    job_id: uuid.UUID | None
    dispute_of: uuid.UUID        # the finished (parent) job the request was made on
    flags: int
    kind: str = "review"         # change | review | ask
    # what to say in the chat, written by the model under the plan step's guard (VER-12); "" for kind=review
    reply: str = ""
    # the CAD faces each mark was tied to, in mark order (kind=change and ask)
    faces: list[DisputeFace] = []
    marks_not_on_the_part: list[int] = []    # 1-based mark numbers that tied no face
    session_id: str | None = None            # the conversation the new run belongs to (the parent's)
    last_run_minutes: int | None = None
    card: dict[str, Any] | None = None       # the part's live card after it (contracts/workspace.LiveCard)


class CancelIn(BaseModel):
    # WHY, in the owner's words. Optional; kept on the job and shown back on its status. Clipped
    # here so the durable column's bound is the wire contract, not a truncation surprise later.
    reason: str = Field(default="", max_length=500)


class CancelOut(BaseModel):
    job_id: uuid.UUID
    status: JobStatus
    cancel_reason: str | None = None
    # True when the job was ALREADY cancelled and this call changed nothing. A repeat is answered
    # the same way rather than refused, so a retried click or a double-submit is harmless.
    already_cancelled: bool = False
