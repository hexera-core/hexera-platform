# Responsibility: A size bound the engineer states about a mesh that exists ("less than 1.5 mm everywhere", "sizes only
# reach about 2-3 mm") checked against that mesh's measured smallest and largest element; and no internal build id
# ("b6") in what the user reads.
# Boundaries: the ENGINEER'S OWN TEXT only (its reply or report), never the user's words - which is why it lives
# outside engineer/, where no code may pattern-match (tests/unit/engineer/test_engineer_rules.py) - and only a claim
# over the whole mesh: a median, "most", a plan or a target is not checked here (engineer/numbers checks every
# number is in the record; this checks a bound is true).
# Collaborates with: engineer/session.py (the reply and the report, before the user reads them).
from __future__ import annotations

import re

#: an upper bound on sizes, the number after it (and a range's top: "about 2-3 mm")
_UPPER = (r"less than|smaller than|under|below|at most|no (?:more|bigger|larger) than|never (?:more|bigger|larger) "
          r"than|never (?:above|over)|up to|only (?:reach(?:es|ed)?|get(?:s)? to|go(?:es)? up to)")
#: a lower bound
_LOWER = r"more than|bigger than|larger than|at least|over|above|never (?:smaller|finer|less) than"
_NUM = r"(?:about |around |roughly |some )?(?P<a>\d+(?:\.\d+)?)(?:\s*(?:–|-|to)\s*(?P<b>\d+(?:\.\d+)?))?\s*mm\b"
_BOUND = re.compile(rf"\b(?:(?P<up>{_UPPER})|(?P<low>{_LOWER}))\s+{_NUM}", re.I)
#: the claim is over the whole mesh
_ALL = re.compile(r"\b(everywhere|every element|all (?:the )?elements|all (?:the )?sizes|sizes|element sizes|"
                  r"elements are|nowhere)\b", re.I)
#: ...not a part of it, a typical size, or a plan or a setting (read in the words before the bound only)
_PART = re.compile(r"\b(median|most|nearly|almost|typical|typically|average|mean|open|set|setting|cap|capped|target|"
                   r"aim|aiming|plan|planned|goal|asked|want|will|would|I'll|should|holes?|edges?|faces?|tips?|"
                   r"around the|near|at the|in the|on the)\b", re.I)
_CLAUSE = re.compile(r"(?<=[.;!?])\s+|,\s+but\s+|\s+-\s+")
#: an internal build id ("b6", "b12"): never in what the user reads
BUILD_ID = re.compile(r"\bb(\d{1,3})\b")
#: within this share a bound reads as met (sizes are said rounded)
SLACK = 0.03


def misses(text: str, *, size_min: float | None, size_max: float | None) -> list[str]:
    """Each whole-mesh size bound in `text` the measured sizes break: "'less than 1.5 mm everywhere': the largest
    element is 2.32 mm". [] when there is none or no measured size to hold it to."""
    out: list[str] = []
    for clause in _CLAUSE.split(str(text or "")):
        if not _ALL.search(clause):
            continue
        for m in _BOUND.finditer(clause):
            if _PART.search(clause[:m.start()]):
                continue
            a = float(m.group("a"))
            b = float(m.group("b")) if m.group("b") else a
            said = clause[m.start():m.end()].strip()
            if m.group("up") and size_max is not None and size_max > max(a, b) * (1 + SLACK):
                out.append(f"'{said}': the largest element measures {size_max:g} mm")
            elif m.group("low") and size_min is not None and size_min < min(a, b) * (1 - SLACK):
                out.append(f"'{said}': the smallest element measures {size_min:g} mm")
    return out


def build_ids(text: str) -> list[str]:
    """The internal build ids in `text` ("b6"), in order, once each."""
    return list(dict.fromkeys(m.group(0) for m in BUILD_ID.finditer(str(text or ""))))


def short_reason(text: str, limit: int = 110) -> str:
    """The engineer's reason for a rebuild as one short status line: its first sentence, build ids said as meshes,
    cut at a word."""
    t = without_build_ids(" ".join(str(text or "").split()))
    t = re.split(r"(?<=[.;!?])\s", t, maxsplit=1)[0].rstrip(".;!? ")
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0].rstrip(",;: ") + "…"
    return t[:1].lower() + t[1:] if t[:2] != t[:2].upper() else t


def without_build_ids(text: str) -> str:
    """The text with each build id said as a mesh ("b6" -> "mesh 6"): the last resort once the engineer was told."""
    return BUILD_ID.sub(lambda m: f"mesh {m.group(1)}", str(text or ""))
