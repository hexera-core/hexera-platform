# Responsibility: Every number the engineer says is true: the numbers in a message it writes, and whether each one is in the job record (a measured mesh, a setting, a checklist bar, the part's measured facts, or the user's own words).
# Boundaries: provenance of OUR text only - it reads digits, never the meaning of anyone's words. No pattern library.
# Collaborates with: engineer/session.py (checks the plan line, every reply and the report before the user reads them).
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import numpy as np

#: a number right after a digit run that scales it ("111k", "1.2M")
_SCALE = {"k": 1e3, "K": 1e3, "M": 1e6}
#: the space that may stand between a number and its scale letter (plain, no-break, thin, narrow no-break)
_GAP = (" ", "\u00a0", "\u2009", "\u202f")
#: a scale written as a word after the number ("0.1 million", "63 thousand")
_SCALE_WORDS = {"thousand": 1e3, "million": 1e6, "billion": 1e9}
#: small whole numbers are counts ("2 elements through", "5 holes", "12 round a circle", "3 times"), allowed - unless
#: a unit follows: "8 mm", "5 %", "2x" are sizes and ratios, checked like any other number
SMALL_COUNT = 12
#: what makes a small whole number a measure rather than a count (the text right after it)
_UNITS = ("mm", "cm", "um", "µm", "m", "%", "×", "x", "°", "degrees", "deg")


def _unit_follows(s: str, j: int) -> bool:
    k = j
    while k < len(s) and s[k] == " ":
        k += 1
    for u in _UNITS:
        if s.startswith(u, k):
            e = k + len(u)
            if e >= len(s) or not (s[e].isalpha() or s[e].isdigit()) or u in ("%", "×", "°"):
                return True
    return False


def numbers_in(text: str) -> list[tuple[str, float, float]]:
    """(as written, value, the tolerance the writing implies) for each number in a message: 1.93 -> +-0.005,
    16,960 -> +-0.5, 17,000 -> +-500 (at most 5%), 111k -> +-500, 0.1 million -> +-5,000 (a scale is at most 5%)."""
    return [(raw, v, tol) for raw, v, tol, _unit in _scan(text)]


def _scan(text: str) -> list[tuple[str, float, float, bool]]:
    out: list[tuple[str, float, float, bool]] = []
    s = str(text or "")
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        starts = ch.isdigit() or (ch == "." and i + 1 < n and s[i + 1].isdigit()
                                  and not (i > 0 and s[i - 1].isalnum()))
        if not starts or (i > 0 and (s[i - 1].isalpha() or s[i - 1] == "_")):
            # a digit inside a name (F12, E7, b3, P1) is an id, not a number
            if ch.isdigit() or ch == ".":
                while i < n and (s[i].isalnum() or s[i] in "._"):
                    i += 1
            else:
                i += 1
            continue
        j = i
        while j < n and (s[j].isdigit() or s[j] in ".,"):
            j += 1
        raw = s[i:j].rstrip(".,")
        i = j if j > i else i + 1
        groups = raw.split(",")
        if len(groups) > 1 and all(len(g) == 3 and g.isdigit() for g in groups[1:-1]) \
                and len(groups[-1].split(".")[0]) == 3 and groups[0].isdigit() and len(groups[0]) <= 3:
            body = "".join(groups)
        else:
            body = groups[0]
        if body.count(".") > 1 or not body.strip("."):
            continue
        try:
            value = float(body)
        except ValueError:
            continue
        decimals = len(body.split(".")[1]) if "." in body else 0
        whole = body.split(".")[0]
        zeros = len(whole) - len(whole.rstrip("0")) if decimals == 0 and whole.strip("0") else 0
        tol = 0.5 * 10.0 ** (-decimals) if decimals else min(0.5 * 10.0 ** zeros, max(0.05 * value, 0.5))
        k = j
        scale, word = None, ""
        # (one space may stand between the number and its scale: "83.8 k", "1.2 M" - the chat's own way of writing them;
        # live 18 Dec: "83.8 k cells" was read as 83.8 and refused)
        g = k + 1 if k + 1 < n and s[k] in _GAP and s[k + 1] in _SCALE else k
        if g < n and s[g] in _SCALE and (g + 1 >= n or not s[g + 1].isalpha()):
            scale, word = _SCALE[s[g]], s[k:g + 1]
        else:
            m = k
            while m < n and s[m] == " ":
                m += 1
            for w, f in _SCALE_WORDS.items():
                e = m + len(w)
                if s[m:e].lower() == w and (e >= n or not s[e].isalpha()):
                    scale, word = f, s[k:e]
                    break
        if scale:
            value *= scale
            # the scale says how many figures were meant, never more slack than 5% ("0.1 million" is not 67,000)
            tol = max(min(tol * scale, 0.05 * value), 0.005 * value)
            raw += word
        out.append((raw, value, tol, _unit_follows(s, j)))
    return out


def values(obj: Any) -> Iterable[float]:
    """Every number in a record piece (dicts, lists, numbers; booleans are not numbers)."""
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, int | float):
        if np.isfinite(obj):
            yield float(obj)
        return
    if isinstance(obj, dict):
        for v in obj.values():
            yield from values(v)
        return
    if isinstance(obj, list | tuple):
        for v in obj:
            yield from values(v)
        return
    if isinstance(obj, str):
        for _raw, v, _tol in numbers_in(obj):
            yield v


def derived(pairs: Iterable[tuple[float, float]]) -> list[float]:
    """Numbers worked out from a before/after pair: the ratio both ways and the change in percent."""
    out: list[float] = []
    for a, b in pairs:
        if a and b and a > 0 and b > 0:
            out += [a / b, b / a, 100.0 * a / b, 100.0 * b / a, 100.0 * abs(1 - a / b), 100.0 * abs(1 - b / a)]
    return out


def unknown(message: str, allowed: Iterable[float]) -> list[str]:
    """The numbers in a message that are in none of the allowed numbers (within the precision they are written to)."""
    pool = np.unique(np.asarray([abs(v) for v in allowed], float)) if allowed is not None else np.zeros(0)
    missing: list[str] = []
    for raw, value, tol, unit in _scan(message):
        if value <= SMALL_COUNT and float(value).is_integer() and not unit:
            continue
        if len(pool):
            k = int(np.searchsorted(pool, value))
            near = [pool[x] for x in (k - 1, k) if 0 <= x < len(pool)]
            if any(abs(p - value) <= tol + 1e-9 * max(1.0, value) for p in near):
                continue
        missing.append(raw)
    return missing
