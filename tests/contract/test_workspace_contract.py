# Responsibility: Verify the workspace-v1 pydantic models (contracts/workspace.py) against the contract's own examples in
#   tests/fixtures/workspace/*.json, which Track B's mock layer reads - one shape per file, word for word from Part 8.
from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from meshpipeline.contracts import workspace as W

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "workspace"

#: every fixture file and the model it must validate as
SHAPES = {
    "build.json": W.Build,
    "builds.json": W.BuildList,
    "check.json": W.Check,
    "plot_spec.json": W.PlotSpec,
    "series.json": W.Series,
    "histogram.json": W.Histogram,
    "spreads.json": W.Spreads,
    "output.json": W.Output,
    "context.json": W.Context,
    "study.json": W.Study,
    "round.json": W.Round,
    "worker.json": W.Worker,
    "version.json": W.Version,
    "version_diff.json": W.VersionDiff,
    "push_view.json": W.PushView,
    "push_view_plot.json": W.PushView,
    "push_card.json": W.PushCard,
    "push_card_compare.json": W.PushCard,
    "push_card_round.json": W.PushCard,
    "push_card_replaced.json": W.PushCard,
    "push_study.json": W.PushStudy,
    "push_worker.json": W.PushWorker,
    "history_message.json": W.HistoryAdditions,
    "viewer_additions.json": W.ViewerAdditions,
}


def _load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_every_named_fixture_exists():
    have = {p.name for p in FIXTURES.glob("*.json")}
    assert set(SHAPES) | {"field.json"} <= have


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_fixture_validates(name):
    SHAPES[name].model_validate(_load(name))


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_round_trip_keeps_every_key(name):
    """What the model serves is the fixture: dumping by alias gives back the same keys and values."""
    raw = _load(name)
    model = SHAPES[name].model_validate(raw)
    dumped = model.model_dump(by_alias=True, mode="json", exclude_unset=True)
    assert dumped == raw


def test_fields_validate():
    for f in _load("field.json"):
        W.Field.model_validate(f)


def test_the_list_leaves_out_steps_tries_and_pictures():
    row = _load("builds.json")["builds"][0]
    for k in ("steps", "tries", "pictures"):
        assert k not in row
    with pytest.raises(ValidationError):
        W.BuildSummary.model_validate({**row, "steps": []})


def test_a_field_outside_the_contract_is_refused():
    with pytest.raises(ValidationError):
        W.Check.model_validate({**_load("check.json"), "colour": "red"})


def test_every_contract_name_exists():
    for name in ("Build", "Step", "Check", "Field", "PlotSpec", "Series", "Histogram", "Output", "Context", "Study",
                 "Round", "Worker", "Version", "VersionDiff", "Card", "ViewShow"):
        assert isinstance(getattr(W, name), type), name
    assert W.VERSION == "workspace-v1"


def test_a_card_without_a_round_leaves_it_out():
    card = W.Card.model_validate(_load("push_card.json")["card"])
    assert card.round is None
    assert "round" not in card.model_dump(by_alias=True, mode="json", exclude_unset=True)


def test_a_histogram_plot_names_its_measure():
    raw = {"kind": "histogram", "measure": "size", "builds": [], "checks": True}
    assert W.PlotSpec.model_validate(raw).measure == "size"
    assert W.PlotSpec.model_validate(_load("plot_spec.json")).measure is None


def test_status_words_are_closed():
    with pytest.raises(ValidationError):
        W.Build.model_validate({**_load("build.json"), "status": "done"})
