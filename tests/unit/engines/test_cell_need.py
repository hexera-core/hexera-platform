"""RUN-18: a flow mesh is built to what the part needs, up to the size built without asking (20 M), routed by size;
past it the mesh is built to that size and the run says what the part needs, roughly how long, what is short and what
to type. A count the user typed wins."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from meshpipeline.engines import cell_need as CN


def _ask(**kw):
    return SimpleNamespace(**{"ceiling": None, "target": None, "floor": None, **kw})


def test_the_job_limit_is_the_build_without_asking_size_unless_the_user_typed_a_count(monkeypatch):
    import meshpipeline.settings.policy as polcfg
    monkeypatch.setattr(polcfg, "CELL_BUILD_WITHOUT_ASKING", 20_000_000)
    assert CN.job_limit() == 20_000_000 and CN.job_limit(_ask()) == 20_000_000
    # the user's count wins, below or above it (up to the largest machine)
    assert CN.job_limit(_ask(ceiling=5_000_000)) == 5_000_000
    assert CN.job_limit(_ask(target=45_000_000)) == 45_000_000
    # a floor alone raises ours, never lowers it
    assert CN.job_limit(_ask(floor=30_000_000)) == 30_000_000
    assert CN.job_limit(_ask(floor=1_000_000)) == 20_000_000


def test_a_count_past_the_largest_machine_is_held_to_it(monkeypatch):
    from meshpipeline.contracts import mesh_machine as MM
    assert CN.job_limit(_ask(target=10 ** 12)) == MM.ceiling_cells()


def test_the_8m_standard_machine_size_is_not_the_build_limit_any_more():
    import meshpipeline.settings.policy as polcfg
    assert polcfg.CELL_BUILD_WITHOUT_ASKING == 20_000_000 > polcfg.CELL_HARD_LIMIT == 8_000_000


@pytest.mark.parametrize("cells, words", [(1_500_000, "roughly 15 minutes"), (5_400_000, "roughly an hour"),
                                          (12_100_000, "roughly 2 hours"), (45_000_000, "roughly 8 hours")])
def test_the_rough_time_is_said_in_plain_words(cells, words):
    # about 1,500 cells a second: the aircraft of 30 Nov built 12.1 M in 2 h 19
    assert CN.time_words(cells) == words


def test_past_the_size_the_run_says_what_the_part_needs_what_is_short_and_what_to_type():
    said = CN.over_words(44_300_000, 20_000_000, theirs=False,
                         short="the thin parts (down to 1.37 mm thick) got about 1.2 cells across, not the 2 we aim for")
    assert said.startswith("A good mesh of this part needs about 44 million cells (roughly 8 hours).")
    assert "This run was built to 20 million cells, the size we build without asking: the thin parts" in said
    assert said.endswith("To build it fully, type a cell count in your notes, for example 45 million.")
    mine = CN.over_words(12_000_000, 5_000_000, theirs=True, short="")
    assert "built to the 5 million cells you set." in mine and "for example 12 million" in mine


def test_the_need_is_said_plainly():
    assert CN.need_words(12_340_000) == "this part needs about 12 million cells for a good mesh"
    assert CN.need_words(3_260_000) == "this part needs about 3.3 million cells for a good mesh"


class _Thin:
    """A thin plan as engines/thin_body leaves it: its cells, its full rule, held or not, its thinnest region."""

    def __init__(self, cells, full, held):
        self.cells, self.full_cells, self.held = cells, full, held

    def thinnest(self):
        return SimpleNamespace(thickness_m=0.00137)

    def thinnest_m(self):
        return 0.00137

    def across_at_thinnest(self):
        return 2.0 if not self.held else 0.67

    def note(self, *, base_cells=None, limit=None):
        return "the thin parts of your model (down to about 1.37 mm thick) are meshed with finer cells of their own"


def test_a_plan_that_fits_says_what_the_part_needs_and_records_it(tmp_path):
    live = CN.write_need(tmp_path, base_cells=4_000_000, thin=_Thin(8_000_000, 8_000_000, False), limit=20_000_000,
                         theirs=False)
    assert live.startswith("this part needs about 12 million cells for a good mesh; the thin parts")
    rec = CN.read_need(tmp_path)
    assert rec["need"] == 12_000_000 and rec["held"] is False and rec["limit"] == 20_000_000


def test_a_plan_held_under_the_need_says_what_is_short_and_what_to_type(tmp_path):
    # the full rule (40 M) past the size built without asking: built to 20 M, the thin parts at 0.67 across
    live = CN.write_need(tmp_path, base_cells=4_000_000, thin=_Thin(16_000_000, 40_000_000, True), limit=20_000_000,
                         theirs=False)
    assert live.startswith("A good mesh of this part needs about 44 million cells (roughly 8 hours). This run was "
                           "built to 20 million cells, the size we build without asking: the thin parts (down to "
                           "about 1.37 mm thick) got about 0.7 cells across the thinnest, not the 2 we aim for.")
    assert live.endswith("for example 44 million.")
    assert CN.read_need(tmp_path)["held"] is True
    assert CN.write_need(tmp_path, base_cells=1.0, thin=None, limit=1.0, theirs=False) == ""
