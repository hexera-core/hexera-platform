# Responsibility: an advisory row's stamp is not the word a gating refusal uses.
# Owns: render_report's status token and its dependence on `gating`.
# Boundaries: what each row MEASURES is quality_criteria's own business; this pins only the stamp.
"""Job af095180's reviewer was handed "[FAIL] ... (advisory)" for a row that cannot refuse a mesh.

`criteria.resolution_short` is `gating=False`. It has never refused a mesh and cannot. What the
reviewer read was

    - [FAIL] Every passage has the cells across it the flow fidelity asks for (advisory): ...

and it raised `passage_resolution` as a concern. The 13 in that sentence is not even this engine's
rule - it is 2 / VMTK's `edge_length_factor`, a tet mesher's default, and cfMesh corrects it UP to
15 - so the row is an unmet requirement in presentation and a note in fact.

WHAT IS PINNED HERE IS THE STAMP AND NOTHING ELSE. A gating row still reads PASS or FAIL, so
nothing that can refuse a mesh is softened; the tests below assert that in both directions,
because a change that quietly stopped a real failure saying FAIL would be far worse than the
defect it fixes.
"""
from __future__ import annotations

from meshpipeline.engines.quality_criteria import render_report


def _row(*, gating: bool, passed: bool | None, key: str = "k", label: str = "A row") -> dict:
    return {"key": key, "label": label, "measured": 10, "ok_when": ">= 13",
            "rationale": "because the flow rule says so", "evidence_url": "http://example/x",
            "gating": gating, "passed": passed}


def test_a_row_that_cannot_refuse_the_mesh_does_not_say_fail():
    """The defect. An advisory shortfall is a NOTE: the row has no power to refuse and the word
    FAIL claims otherwise to whoever reads it, which on this axis is a model."""
    out = render_report([_row(gating=False, passed=False, label="Passage resolution")])
    assert "[NOTE]" in out, f"an advisory shortfall is not stamped NOTE:\n{out}"
    assert "[FAIL]" not in out, f"an advisory row still borrows the gating word:\n{out}"
    # ...and it still says which kind of row it is, and still carries its measurement
    assert "(advisory)" in out and "measured=10" in out


def test_a_row_that_can_refuse_the_mesh_still_says_fail():
    """THE OTHER DIRECTION, which matters more. If this ever stops saying FAIL, a real refusal has
    been made to look like a note and the fix above has become a worse defect than the one it
    replaced."""
    out = render_report([_row(gating=True, passed=False, label="Negative volume cells")])
    assert "[FAIL]" in out, f"a GATING failure no longer says FAIL:\n{out}"
    assert "[NOTE]" not in out
    assert "(required)" in out


def test_a_passing_row_reads_the_same_either_way():
    """PASS is not ambiguous - a met bar is a met bar - so it is deliberately not renamed."""
    for gating in (True, False):
        out = render_report([_row(gating=gating, passed=True)])
        assert "[PASS]" in out, f"gating={gating}: {out}"


def test_an_unmeasured_row_reads_the_same_either_way():
    """None means nothing was measured, and that is already distinct from both outcomes."""
    for gating in (True, False):
        out = render_report([_row(gating=gating, passed=None)])
        assert "[n/a]" in out, f"gating={gating}: {out}"


def test_the_advisory_rows_can_be_left_out_entirely_as_before():
    """`include_advisory=False` is the existing way to get the gating rows alone, and the stamp
    change must not have disturbed it."""
    rows = [_row(gating=True, passed=False, key="g", label="Gating row"),
            _row(gating=False, passed=False, key="a", label="Advisory row")]
    out = render_report(rows, include_advisory=False)
    assert "Gating row" in out and "Advisory row" not in out
    assert "[FAIL]" in out and "[NOTE]" not in out
