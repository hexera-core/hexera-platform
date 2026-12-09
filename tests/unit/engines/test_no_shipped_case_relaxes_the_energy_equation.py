"""No case we ship may relax the energy equation, and a factor of 1 is not the same as absence.

THE MEASUREMENT. Single variable on one 121,500-cell mesh: the arms that carried an `h` entry in
`relaxationFactors` settled on a -21.45% energy imbalance, and the arms with no such entry closed
to +0.002%. The arithmetic was re-derived independently: the region interiors summed to +5.9514 W
against a 5.9609 W enthalpy deficit, 0.16% apart.

WHY A FACTOR OF 1 IS NOT A NO-OP, read off OpenFOAM-2412 `fvMatrix.C`. `relax(const scalar alpha)`
runs, in this order:

    forAll(D, celli) { D[celli] = max(mag(D[celli]), sumOff[celli]); }   // force dominance
    D /= alpha;                                                         // ...then relax
    S += (D - D0)*psi_.primitiveField();                                // and feed the source

`D0` is the diagonal before the dominance fix-up, which is not a function of alpha. So at alpha 1
the division does nothing and `(D - D0)*psi` is still added on every cell whose off-diagonal sum
exceeds its diagonal. That is a function of SKEWNESS, not of cell count, which is why a perfect-hex
control closes at any size and the 61.5M body-fitted plate, with 323,240 skewed faces and 323,159
of them on `fluid_to_solid`, does not.

ABSENCE IS THE ONLY SAFE STATE, because the lookup is the gate:

    void relax() { word name = psi_.select(mesh().data().isFinalIteration());
                   scalar relaxCoeff = 0;
                   if (psi_.mesh().relaxEquation(name, relaxCoeff)) relax(relaxCoeff); }

No matching entry, no call, no fix-up, no source. And `psi_.select(isFinalIteration())` is why both
`h` and `hFinal` have to be absent. OpenFOAM matches these keys as POSIX extended regexes, so a
`".*"` entry matches `h` as surely as writing `h` does.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

#: What OpenFOAM looks up for the energy equation, final iteration included.
ENERGY_NAMES = ("h", "hFinal", "e", "eFinal")


def _braced(text: str, at: int) -> str:
    r"""The contents of the brace group that opens at or after `at`, balanced.

    A regex cannot do this: `relaxationFactors { equations { ".*" 1; } }` has a nested group, and
    a lazy `\{(.*?)\}` stops at the inner closer while a greedy one runs to the end of the file.
    """
    start = text.find("{", at)
    if start < 0:
        return ""
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
    return ""


def _equations_keys(text: str) -> list[str]:
    """Every key inside a `relaxationFactors { equations { ... } }` block of a dictionary."""
    out: list[str] = []
    for m in re.finditer(r"relaxationFactors", text):
        block = _braced(text, m.end())
        eq = re.search(r"equations", block)
        if not eq:
            continue
        for entry in re.findall(r'("?[^\s";{}]+"?)\s+[-0-9.eE]+\s*;',
                                _braced(block, eq.end())):
            out.append(entry.strip('"'))
    return out


def _matches_energy(key: str) -> str:
    """The energy name this key would be looked up for, or "" - a literal or a POSIX ERE."""
    for name in ENERGY_NAMES:
        if key == name:
            return name
        try:
            if re.fullmatch(key, name):
                return name
        except re.error:
            continue
    return ""


def test_the_helpers_find_what_openfoam_would_look_up():
    """The reader has to agree with OpenFOAM's own matching, or the tests below prove nothing."""
    assert _equations_keys('relaxationFactors { equations { ".*" 1; } }') == [".*"]
    assert _equations_keys("relaxationFactors { equations { U 0.5; h 1.0; } }") == ["U", "h"]
    assert _equations_keys("relaxationFactors { equations { } }") == []
    assert _matches_energy(".*") == "h"
    assert _matches_energy("h") == "h"
    assert _matches_energy("(U|k|epsilon)") == ""
    assert _matches_energy("U") == ""


@pytest.fixture()
def written(tmp_path) -> dict[str, str]:
    from meshpipeline.engines.cfmesh_conjugate.solver_case import write_region_system
    wrote = write_region_system(tmp_path)
    assert wrote, "the scaffold wrote nothing"
    return {rel: (tmp_path / rel).read_text(encoding="utf-8")
            for rel in wrote if rel.endswith("fvSolution")}


def test_the_shipped_conjugate_case_relaxes_no_energy_equation(written):
    assert written, "no fvSolution was written"
    for rel, text in written.items():
        keys = _equations_keys(text)
        guilty = {k: _matches_energy(k) for k in keys if _matches_energy(k)}
        assert not guilty, (
            f"{rel} relaxes the energy equation through {guilty}: presence is the defect whatever "
            "number sits beside it, because relax() forces diagonal dominance before dividing by "
            "alpha and then feeds the difference into the source")


def test_the_block_is_empty_rather_than_carrying_a_factor_of_one(written):
    """A factor of 1 reads as "we thought about it and chose no relaxation" and is not that."""
    for rel, text in written.items():
        assert "relaxationFactors" in text, rel
        assert _equations_keys(text) == [], f"{rel} still names an equation: {text}"


def test_no_default_entry_either(written):
    """A `default` entry in an equations block applies to every equation, energy included, and is
    not a regex so the matcher above would not catch it."""
    for rel, text in written.items():
        at = text.find("relaxationFactors")
        assert at >= 0, rel
        assert "default" not in _braced(text, at + len("relaxationFactors")), rel


def test_no_engine_writes_an_energy_relaxation_without_saying_why():
    """The guard that stops this coming back somewhere else.

    Every `relaxationFactors` literal under engines/ is read, and any whose equations block could
    match the energy field has to be named here with the reason it is harmless. The one entry is
    the mesh-quality trial flow solve, which has no energy equation at all - there is no `h` field
    in it, so there is nothing for a `".*"` to match.
    """
    src = Path(__file__).resolve().parents[3] / "src" / "meshpipeline" / "engines"
    allowed = {"snappy_hexmesh.py": "the mesh-quality trial flow solve has no energy equation"}
    found: dict[str, list[str]] = {}
    for path in sorted(src.rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "relaxationFactors" not in text:
            continue
        # the sources write these as python string literals, so unescape the inner quotes
        keys = _equations_keys(text.replace('\\"', '"'))
        guilty = [k for k in keys if _matches_energy(k)]
        if guilty:
            found[path.name] = guilty
    unexpected = {k: v for k, v in found.items() if k not in allowed}
    assert not unexpected, (
        "these write a relaxation entry that OpenFOAM would look up for the energy equation: "
        f"{unexpected}. If one of them genuinely has no energy field, add it to `allowed` with "
        "the reason; otherwise remove the entry, because presence is the defect.")
