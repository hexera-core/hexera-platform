# Responsibility: WORD-tmp6, ONE MEASURED LAYER-COVERAGE FIGURE PER WALL in what the reviewer's note says: a guard in code
#       checks each sentence of a finding against the run's own measurement and the sentence that fails gives way to
#       the measured figure, said once.
# Owns: the guard (`check`), the measured sentence (`measured_words`), and the rewrite (`one_figure`).
# Boundaries: pure text in, text out; the figures are the run's quality record (engines/*/finalize: layer_coverage_pct,
#       per_patch_layers). Nothing here decides a verdict: the finding is shown, labelled, as before.
"""WHY (S09-12, C-10, 3 Dec): a reviewer note read "93.32% requested-cell coverage, mean 14.541 of 15 layers, and at
least one layer over 100% of wall area ... all 15 layers occur over 92.57%", and on a car "all 10 occur on 74.83% of
wall area and at least one layer on 90.42%" beside the chat's "26% of the wall". An engineer cannot tell how much of
the wall has a proper layer stack, and "over 100%" means nothing.

The model's words are kept where they hold. What a sentence may say about layer coverage, as in the plan step's guard
(agents/intake/plan_reply.check), is held to the facts:

- a share of the wall over 100% is refused;
- a coverage share that is not the run's measured figure (layer_coverage_pct, or one wall's own coverage_pct, within
  half a point) is refused - unless it is a bar the sentence states ("the check needs 80%");
- each refused sentence is dropped and the measured figure is said once, after what is kept: "Measured: wall layers
  cover 26% of the wall (body 24%, wheels 31%)." A kept sentence that states a coverage share goes too, so the
  figure is not said twice ("only 25.47%" beside "25%"). Which check refused is logged.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping

logger = logging.getLogger(__name__)

RULE = "WORD-tmp6"

#: a figure this close to the measured one is the measured one, rounded
SAME_PCT = 0.5
#: at most this many walls are named in the measured sentence
WALLS_NAMED = 4

_ABOUT_LAYERS = re.compile(r"\blayer|\bcoverage\b|\bcover(?:s|ed)?\b|\bprism", re.I)
_PCT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|per ?cent\b)", re.I)
# a share the sentence states as a bar, not as what was built ("the check needs 80%", "a threshold of 70%")
_BAR = re.compile(r"\b(?:needs?|needed|requires?|required|threshold|bar|limit|target|minimum|floor|aim(?:s|ed)?)\b"
                  r"[^.%]{0,24}$", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(])")


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _walls(q: Mapping) -> dict[str, float]:
    raw = q.get("per_patch_layers")
    per: Mapping = raw if isinstance(raw, Mapping) else {}
    out: dict[str, float] = {}
    for name, v in per.items():
        if isinstance(v, Mapping) and (_num(v.get("target")) or 0) > 0 and _num(v.get("coverage_pct")) is not None:
            out[str(name)] = float(v["coverage_pct"])
    return out


def facts(quality: Mapping | None) -> dict:
    """What the run measured: {"overall": the coverage the checks judge, or None; "walls": {wall: its coverage}}."""
    q = quality if isinstance(quality, Mapping) else {}
    return {"overall": _num(q.get("layer_coverage_pct")), "walls": _walls(q)}


def _pct_words(v: float) -> str:
    return f"{v:.0f}%" if v >= 1.0 else ("under 1%" if v > 0 else "0%")


def measured_words(f: Mapping) -> str:
    """The one measured sentence: "Measured: wall layers cover 26% of the wall (body 24%, wheels 31%)." "" with no
    measured figure."""
    overall = f.get("overall")
    if overall is None:
        return ""
    walls = f.get("walls") or {}
    each = ""
    if len(walls) > 1:
        named = sorted(walls.items(), key=lambda kv: kv[1])[:WALLS_NAMED]
        each = " (" + ", ".join(f"{n.replace('_', ' ')} {_pct_words(v)}" for n, v in named) \
            + (f", and {len(walls) - WALLS_NAMED} more" if len(walls) > WALLS_NAMED else "") + ")"
    return f"Measured: wall layers cover {_pct_words(float(overall))} of the wall{each}."


def check(sentence: str, f: Mapping) -> str:
    """Why a sentence may not stand ("" when it may): "over 100%" or "not the measured figure". Only a sentence about
    layer coverage with a share in it is held to the facts."""
    if not _ABOUT_LAYERS.search(sentence):
        return ""
    known = [x for x in [f.get("overall"), *(f.get("walls") or {}).values()] if x is not None]
    for m in _PCT.finditer(sentence):
        v = float(m.group(1).replace(",", "."))
        if v > 100.0:
            return "over 100%"
        if _BAR.search(sentence[:m.start()]):
            continue
        if not any(abs(v - k) <= SAME_PCT for k in known):
            return "not the measured figure"
    return ""


def one_figure(text: str, quality: Mapping | None) -> str:
    """The finding with every coverage sentence the guard refuses dropped and the measured figure said once after what
    is kept; the finding as it was when nothing was refused."""
    t = str(text or "").strip()
    if not t:
        return t
    f = facts(quality)
    kept: list = []
    refused: list = []
    for s in _SENTENCE.split(t):
        why = check(s, f)
        (refused if why else kept).append((s, why))
    if not refused:
        return t
    logger.info("%s: %d coverage sentence(s) refused (%s)", RULE, len(refused), ", ".join(w for _, w in refused))
    said = measured_words(f)
    if said:
        # the measured sentence says the figure: a kept sentence that states it too would say it twice
        kept = [(s, w) for s, w in kept if not _states_a_share(s)]
    return " ".join([s for s, _ in kept] + ([said] if said else [])).strip()


def _states_a_share(sentence: str) -> bool:
    """A sentence about layer coverage that states a share of the wall as built (not a bar it names)."""
    return bool(_ABOUT_LAYERS.search(sentence)) and any(
        not _BAR.search(sentence[:m.start()]) for m in _PCT.finditer(sentence))


__all__ = ["RULE", "check", "facts", "measured_words", "one_figure"]
