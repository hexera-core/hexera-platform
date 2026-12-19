# Responsibility: THE WORKSPACE CONTRACT, version workspace-v1 (spec Part 8): every shape the new mesh workspace's API and
#   chat push serve - builds, checks, fields, plot specs and series, histograms, outputs, the chat context, studies with
#   their rounds and workers, versions and their diffs, the push messages, the history additions and the viewer additions.
# Owns: the pydantic models of those shapes, and the version string. tests/fixtures/workspace/*.json are the contract's
#   own examples, word for word; tests/contract/test_workspace_contract.py checks these models against them.
# Boundaries: shapes only. Nothing here reads a record, measures a mesh or decides anything; a field Opus did not get from
#   the record is never filled here. A change to any shape is written in the spec's Part 8 and its change log first.
# Collaborates with: api/v1/workspace/*.py (serve them), application/build_ledger.py (fills Build), engineer/ws_registry.py
#   (emit_card / emit_view send Card and ViewShow). A shape change goes through the integration session; package 00 makes it.
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic import Field as PField

#: the contract's version (spec 8.9)
VERSION = "workspace-v1"

Number = int | float
#: a build's flat fact: a number for plots, or a word (an engine, an element kind)
Fact = int | float | str


class _Shape(BaseModel):
    """Every contract shape: no field outside the contract, so a drift on either side fails the contract test."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


# ------------------------------------------------------------------------------------------------------------ 8.3
CheckResult = Literal["passed", "failed", "not_measured"]
Op = Literal["<=", ">=", "<", ">", "=="]


class Check(_Shape):
    name: str
    field: str
    op: Op
    limit: Number
    value: Number | None
    result: CheckResult
    measure: str | None = None


class Field(_Shape):
    """What plots can use (GET /parts/{sid}/fields): a fact key with its label, unit and kind."""

    key: str
    label: str
    unit: str
    kind: Literal["setting", "measure"]
    better: Literal["high", "low"] | None = None


PlotKind = Literal["scatter", "line", "histogram", "bar"]


class PlotSpec(_Shape):
    kind: PlotKind
    x: str | None = None
    y: str | None = None
    colour_by: str | None = None
    lines_by: str | None = None
    builds: list[int] = PField(default_factory=list)
    checks: bool = True
    # what a histogram is of (a measure of GET .../spreads); left out: the mesh's own default, its element shape
    measure: str | None = None


class SeriesPoint(_Shape):
    build: int
    x: Fact | None
    y: Fact | None
    c: Fact | None = None
    line: Fact | None = None
    # the checks the build does not pass: failed or not measured
    fails: list[str] = PField(default_factory=list)
    # of those, the ones not measured (left out when none)
    unmeasured: list[str] = PField(default_factory=list)


class SeriesLimit(_Shape):
    field: str
    op: Op
    value: Number
    label: str


class SeriesSpread(_Shape):
    x: Fact
    y_min: Number
    y_max: Number
    n: int


class Series(_Shape):
    points: list[SeriesPoint]
    limits: list[SeriesLimit] = PField(default_factory=list)
    # present only when the same settings were built more than once
    spread: list[SeriesSpread] | None = None


class HistogramBin(_Shape):
    from_: Number = PField(alias="from")
    to: Number
    count: int
    band: Literal["past", "near", "ok"]
    # how many of them are past the limit, and how many are on the surface (the rest are inside the part)
    past: int | None = None
    seen: int | None = None


class Histogram(_Shape):
    measure: str
    limit: Number | None
    n: int
    bins: list[HistogramBin]
    # beside the counts (GET .../spreads fills them all): the words and unit shown, what is counted and where it was
    # measured, how many are past the limit, how the bars are spaced, whether an end bar holds values beyond it, and
    # whether the 3D view can show a bar's elements
    label: str | None = None
    unit: str | None = None
    noun: str | None = None
    where: Literal["whole", "wall", "surface"] | None = None
    past: int | None = None
    scale: Literal["linear", "log"] | None = None
    held_low: bool | None = None
    held_high: bool | None = None
    drawn: bool | None = None


class Spreads(_Shape):
    """GET /parts/{sid}/builds/{n}/spreads: every spread one build's mesh has, in the picker's order."""

    build: int
    default: str | None
    measures: list[Histogram]
    note: str


OutputKind = Literal["mesh", "bundle", "report", "pictures", "settings", "log"]


class Output(_Shape):
    kind: OutputKind
    label: str
    bytes: int | None
    url: str


class Context(_Shape):
    """Sent with a chat message: what the user has open. Every field is optional."""

    build: int | None = None
    step: str | None = None
    input: str | None = None
    version: str | None = None
    study: str | None = None


# ------------------------------------------------------------------------------------------------------------ 8.2
BuildStatus = Literal["building", "passed", "notes", "not_delivered", "stopped"]
WorkerMode = Literal["as_set", "fix", "free"]


class Step(_Shape):
    name: str
    seconds: Number | None
    reused: bool = False


class Try(_Shape):
    id: str
    kept: bool
    why: str = ""


class Picture(_Shape):
    url: str
    caption: str = ""


class BuildSummary(_Shape):
    """A row of GET /parts/{sid}/builds: every Build field except steps, tries and pictures."""

    number: int
    id: str
    job_id: str
    parent: int | None = None
    study_id: str | None = None
    round: int | None = None
    version: str | None = None
    status: BuildStatus
    status_words: str
    engine: str = ""
    started_by: Literal["user", "opus"] = "user"
    worker_mode: WorkerMode | None = None
    started_at: str | None = None
    ended_at: str | None = None
    seconds: Number | None = None
    # a key that was not measured is absent, never null or 0
    facts: dict[str, Fact] = PField(default_factory=dict)
    checks: list[Check] = PField(default_factory=list)
    fails: int = 0
    summary: str = ""


class Build(BuildSummary):
    steps: list[Step] = PField(default_factory=list)
    tries: list[Try] = PField(default_factory=list)
    pictures: list[Picture] = PField(default_factory=list)


class BuildList(_Shape):
    builds: list[BuildSummary]


# ------------------------------------------------------------------------------------------------------------ 8.4
class Aim(_Shape):
    field: str
    better: Literal["high", "low"]
    tolerance: Number | None = None


class Limit(_Shape):
    field: str
    op: Op
    value: Number


class Vary(_Shape):
    field: str
    from_: Number = PField(alias="from")
    to: Number


class Budget(_Shape):
    builds: int
    used: int = 0


class Estimate(_Shape):
    seconds: Number
    at_once: int


class Best(_Shape):
    build: int
    value: Number | None
    why: str = ""


WorkerState = Literal["waiting", "working", "done", "failed"]


class Worker(_Shape):
    build: int | None
    state: WorkerState
    doing: str = ""
    step: int | None = None
    of: int | None = None
    status: BuildStatus | None = None
    numbers: dict[str, Fact] = PField(default_factory=dict)
    since: str | None = None


class Round(_Shape):
    n: int
    why: str = ""
    workers: list[Worker] = PField(default_factory=list)


StudyKind = Literal["study", "family", "region_swarm"]
StudyStatus = Literal["waiting_proceed", "running", "ended", "stopped"]


class Study(_Shape):
    id: str
    kind: StudyKind
    name: str
    status: StudyStatus
    aim: Aim | None
    limits: list[Limit] = PField(default_factory=list)
    vary: list[Vary] = PField(default_factory=list)
    worker_mode: WorkerMode
    plan: str = ""
    budget: Budget
    estimate: Estimate | None = None
    card_numbers: list[str] = PField(default_factory=list)
    best: Best | None = None
    rounds: list[Round] = PField(default_factory=list)
    started_at: str | None = None
    ended_at: str | None = None


# ------------------------------------------------------------------------------------------------------------ 8.5
class Bundle(_Shape):
    files: list[str]
    bytes: int | None


class FamilyRole(_Shape):
    role: Literal["coarse", "medium", "fine"]
    set: str


class Version(_Shape):
    id: str
    name: str
    number: str
    latest: bool
    build: int
    follows: str | None = None
    note: str = ""
    key_numbers: dict[str, Fact] = PField(default_factory=dict)
    bundle: Bundle
    family: FamilyRole | None = None
    created_by: str = ""
    created_at: str | None = None


class Change(_Shape):
    field: str
    old: Fact | None
    new: Fact | None


class VersionDiff(_Shape):
    from_: str = PField(alias="from")
    to: str
    settings: list[Change] = PField(default_factory=list)
    numbers: list[Change] = PField(default_factory=list)


# ------------------------------------------------------------------------------------------------------------ 8.7
CardKind = Literal["build", "step", "compare", "version", "study", "plot", "family", "plan"]
#: a card that waits for the user's approval: "replaced" once a newer card went up (greyed, no button; Areen, 18 Dec)
CardState = Literal["waiting", "replaced"]


class Card(_Shape):
    kind: CardKind
    ref: int | str | list[int] | None
    title: str
    # filled by code from the record, never typed by Opus
    rows: list[list[str]] = PField(default_factory=list)
    more: int = 0
    buttons: list[str] = PField(default_factory=list)
    # a compare card shows two same-camera pictures; other cards leave it empty
    pictures: list[Picture] = PField(default_factory=list)
    # the study round a swarm card belongs to, so a reload puts the cards back in time order (None outside a study)
    round: int | None = None
    # ONE CARD WAITS (application/card_rule): "replaced" when a newer card took its place; None for any other card
    state: CardState | None = None


class CardStarted(_Shape):
    """What an approved card's Proceed started."""
    job_id: str | None = None
    study_id: str | None = None


class CardRepair(_Shape):
    """THE CARD'S REPAIR CHOICE (Areen, 18 Dec): mesh the CAD as it is ("direct", always the default) or repair it first.
    `suggested`: the part check found open edges, gaps or overlapping bodies (`why` says which); `locked`: shown as text
    only, nothing to choose (a version, a change to a delivered mesh, a study's or family's builds)."""
    choice: Literal["direct", "repair"] = "direct"
    suggested: bool = False
    why: str = ""
    locked: bool = False


class LiveCard(_Shape):
    """THE PART'S ONE LIVE CARD (Areen, 18 Dec): what will be built, changed in place by every message that changes the
    plan (the id stays, the revision goes up), started only by its Proceed (POST /chat/card/{sid}/approve)."""
    id: str
    revision: int
    kind: Literal["plan", "family", "study", "version", "change"]
    ref: int | str | None = None
    title: str
    rows: list[list[str]] = PField(default_factory=list)
    state: Literal["waiting", "approved"]
    can_approve: bool
    # the one thing missing before Proceed, in plain words; "" when it can be pressed
    missing: str = ""
    button: str = "Proceed"
    started: CardStarted | None = None
    # mesh the CAD as it is or repair it first (POST /chat/card/{sid}/repair); Proceed sends what this says
    repair: CardRepair = PField(default_factory=CardRepair)


class ViewShow(_Shape):
    window: Literal["viewer", "compare", "plot", "builds", "versions", "study", "pipeline"] = "viewer"
    builds: list[int] = PField(default_factory=list)
    colour_by: str | None = None
    range: list[Number] | None = None
    parts: list[str] | None = None
    camera: str | None = None
    step: str | None = None
    # window "plot" carries what to draw
    plot: PlotSpec | None = None


class PushView(_Shape):
    status: Literal["view"]
    show: ViewShow


class PushCard(_Shape):
    status: Literal["card"]
    card: Card


class PushStudy(_Shape):
    status: Literal["study"]
    study: Study


class PushWorker(_Shape):
    status: Literal["worker"]
    study_id: str
    worker: Worker


# ------------------------------------------------------------------------------------------------------------ 8.8
class Answered(_Shape):
    question: str
    choices: list[str] = PField(default_factory=list)
    answer: str | None = None


class HistoryAdditions(_Shape):
    """What each Opus message in /chat/history/{sid} gains (the message's own fields are today's)."""

    steps: list[str] = PField(default_factory=list)
    cards: list[Card] = PField(default_factory=list)
    answered: Answered | None = None


# ------------------------------------------------------------------------------------------------------------ 8.6
class MetricAddition(BaseModel):
    """A viewer metric's metadata as the payload carries it; today's fields stay as they are, so others are allowed."""

    model_config = ConfigDict(extra="allow")

    family: Literal["shape", "size"]


class QualityFieldAdditions(BaseModel):
    model_config = ConfigDict(extra="allow")

    metrics: dict[str, MetricAddition]
    patches: dict[str, dict[str, str]] = PField(default_factory=dict)


class Region(_Shape):
    name: str
    kind: Literal["part", "named_faces", "opening", "zone"]
    patches: list[str]


class ViewerAdditions(BaseModel):
    model_config = ConfigDict(extra="allow")

    quality_fields: QualityFieldAdditions | None = None
    regions: list[Region] = PField(default_factory=list)


#: the new per-face metrics a viewer payload may carry (8.6), each packed as "<metric>_b64" per patch
NEW_FACE_METRICS = ("first_layer_mm", "y_plus_est", "layers", "cad_gap_mm", "size")

#: the file the AI mesh engineer leaves in its attempt workspace for the build ledger to read at the job's end
#: (written by engines/fea_engineer.keep_for_ledger, read by application/build_ledger_db)
ENGINEER_FILE = "engineer_build.json"


__all__ = ["VERSION", "Aim", "Answered", "Best", "Budget", "Build", "BuildList", "BuildStatus", "BuildSummary",
           "Bundle", "Card", "CardStarted", "Change", "Check", "Context", "ENGINEER_FILE", "Estimate", "FamilyRole", "Field", "Histogram",
           "HistogramBin", "HistoryAdditions", "Limit", "LiveCard", "NEW_FACE_METRICS", "Output", "Picture", "PlotSpec",
           "PushCard", "PushStudy", "PushView", "PushWorker", "Region", "Round", "Series", "SeriesLimit",
           "SeriesPoint", "SeriesSpread", "Spreads", "Step", "Study", "Try", "Vary", "Version", "VersionDiff",
           "ViewShow", "ViewerAdditions", "Worker"]
