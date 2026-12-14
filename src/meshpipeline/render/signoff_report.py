# Responsibility: The sign-off report (RESULT-5): one self-contained HTML page for a delivered mesh that a reviewer
#                 prints to PDF and signs - the part, what was asked and how each ask came out, the size, the quality
#                 against its limits with the counts past them, the limits past, the reviewer's pictures, the build.
# Boundaries: Pure - facts in, HTML out. Nothing is judged here: every ask's status and words are the requirement
#             report's own (mesh_requirements.bucket / ask_said), every line past a limit and every notes line is the
#             closing message's own (final_result.signoff_lines), every count is the worker's spread (quality_spread).
#             Reading the workspace, storing and registering the page is application/signoff_delivery.py.
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from html import escape
from typing import Any

RULE = "RESULT-5"
#: the page's name in the workspace and in the Download menu's file
REPORT_FILE = "signoff_report.html"
#: the compact copy of the viewer payload the report reads at the end of the run (artifact_uploader writes it)
VIEW_FILE = "signoff_view.json"

#: NOTE-33's three outcomes, as the report prints them
STATUS_WORDS = {"met": "Met", "met_differently": "Met differently", "not_met": "Not met"}
_OP = {"<=": "at most", ">=": "at least", "==": "exactly", "<": "under", ">": "over"}
#: a flow mesh's closing-message rows and the measures their counts are kept under (render/quality_spread)
_FLOW_ROWS = {"max_non_ortho": "non_ortho", "max_skewness": "skewness", "max_aspect_ratio": "aspect_ratio"}


def _m(v: Any) -> Mapping:
    return v if isinstance(v, Mapping) else {}


def _l(v: Any) -> list:
    return list(v) if isinstance(v, (list, tuple)) else []


def _e(v: Any) -> str:
    return escape(str(v), quote=True)


def _num(v: Any) -> str:
    if v is None or isinstance(v, bool) or v == "":
        return "-"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e15:
            return f"{int(v):,}"
        return f"{v:.3g}"
    return str(v)


def _worst_num(v: Any, limit: Any) -> str:
    """A worst figure as _num says it - with more digits when that would read as the limit itself while it is not: a
    largest corner angle of 135.44 read "135" beside "at most 135" and "8 of 1,153 elements" past it."""
    said = _num(v)
    if (isinstance(v, float) and isinstance(limit, (int, float)) and not isinstance(limit, bool)
            and said == _num(limit) and v != float(limit)):
        for digits in (4, 5, 6, 7):
            said = f"{v:.{digits}g}"
            if said != _num(limit) and float(said) != float(limit):
                break
    return said


def _plural(n: int, noun: str) -> str:
    noun = str(noun or "element")
    if n == 1:
        return noun
    if noun.endswith(("x", "s", "sh", "ch")):
        return noun + "es"
    return noun + "s"


def past_words(n: int, noun: str = "element") -> str:
    """How many are past a limit, as the result panel says it (ui/js/viewer/result_panel.js pastWords)."""
    return f"{int(n):,} {_plural(int(n), noun)} past the limit"


# #
# THE COMPACT VIEW: what the report needs from the viewer payload, kept beside the workspace when the payload is built

def view_facts(payload: Mapping | None) -> dict:
    """The parts of a viewer payload the report reads (engines, the FEA check rows, the flow measures with their
    spreads), small enough to keep in the workspace: no patches, no places. Pure."""
    p = _m(payload)
    surface = _m(p.get("surface"))
    fea = _m(surface.get("fea"))
    out: dict = {"engine": str(p.get("engine") or "")}
    if fea:
        out["fea"] = {k: fea.get(k) for k in ("summary", "elements", "noun", "title", "shell", "element_words")
                      if fea.get(k) is not None}
        out["fea"]["rows"] = [{k: v for k, v in _m(r).items() if k != "places"}
                              for r in _l(_m(fea.get("check")).get("rows")) if isinstance(r, Mapping)]
        out["fea"]["outcome"] = _m(fea.get("check")).get("outcome")
    metrics = {}
    for key, met in _m(_m(surface.get("quality_fields")).get("metrics")).items():
        met = _m(met)
        sp = _m(met.get("spread"))
        metrics[str(key)] = {
            **{k: met.get(k) for k in ("label", "unit", "limit", "low", "min", "max", "n_over", "n_faces")
               if met.get(k) is not None},
            **({"spread": {k: sp.get(k) for k in ("noun", "n", "past", "measured_on") if sp.get(k) is not None}}
               if sp else {})}
    if metrics:
        out["metrics"] = metrics
    # RESULT-7: the elements counted against each solver's own default limits (render/solver_checks), without places
    checks = [{"key": str(_m(s).get("key") or ""), "name": str(_m(s).get("name") or ""),
               "checks": [{k: c.get(k) for k in ("words", "elements", "op", "limit", "unit", "past", "of", "worst")}
                          for c in (_m(x) for x in _l(_m(s).get("checks")))]}
              for s in _l(_m(_m(surface.get("quality_fields")).get("solver_checks")).get("solvers"))]
    if checks:
        out["solver_checks"] = [c for c in checks if c["key"] and c["checks"]]
    q = _m(p.get("quality"))
    if q.get("cell_count") is not None:
        out["cells"] = q.get("cell_count")
    return out


# #
# THE FACTS: the rows of the page, gathered from the result's own pieces

def asks_of(requirements: Mapping | None) -> list[dict]:
    """Every ask someone typed, in the closing message's order and words (mesh_requirements.asks_said keeps the same
    rows): {"id", "status" (met / met_differently / not_met), "words"}. A row we proposed ourselves is no ask, and a
    mark's ask is the change's own row. Pure."""
    from meshpipeline.engines.mesh_requirements import ask_said, bucket
    return [{"id": str(r.get("id") or ""), "status": bucket(r), "words": ask_said(r)}
            for r in _l(_m(requirements).get("rows"))
            if isinstance(r, Mapping) and r.get("asked") and r.get("proposed") is not True and not r.get("mark")]


def _without(line: str, said: Sequence[str]) -> str:
    """A notes line with the asks the table already lists taken out (each ask is printed once, in the table)."""
    s = str(line)
    for w in said:
        for form in (w, w.rstrip(".")):
            if form and form in s:
                s = s.replace(form, "")
                break
    s = re.sub(r"\.(\s*\.)+", ".", re.sub(r"\s+\.", ".", re.sub(r"[ \t]{2,}", " ", s))).strip()
    return no_empty_leads(s)


def no_empty_leads(text: str) -> str:
    """A line with every lead that has nothing after it taken out: "From your notes: Each part as you set it:" once the
    asks it led are listed elsewhere is "" - no sentence ends at a colon. Pure."""
    out = []
    for sentence in re.split(r"(?<=\.)\s+", str(text or "").strip()):
        t = sentence.strip()
        while t.endswith(":"):
            head = t[:-1].rstrip()
            cut = head.rfind(":")
            t = head[:cut + 1].strip() if cut >= 0 else ""
        if t:
            out.append(t)
    s = " ".join(out)
    return "" if s.rstrip(":. ") in ("From your notes", "From the plan you accepted") else s


def _quality_rows(view: Mapping) -> list[dict]:
    """The quality table: each measure with its limit, its worst figure and how many are past the limit, of how many
    (the worker's spread, RESULT-4). An FEA mesh's rows are its check's; a flow mesh's its measures'."""
    fea = _m(view.get("fea"))
    metrics = _m(view.get("metrics"))
    rows: list[dict] = []
    if fea:
        for r in _l(fea.get("rows")):
            r = _m(r)
            key = str(r.get("key") or "")
            if key.startswith("asked_") or r.get("op") == "empty":
                continue
            sp = _m(_m(metrics.get(str(r.get("metric") or ""))).get("spread"))
            past = r.get("past_count")
            if past is None and isinstance(r.get("past"), int) and not isinstance(r.get("past"), bool):
                past = int(r["past"])                  # a model's solid row: its own count, of all its elements
            if past is None and key.endswith("_nastran_past") and isinstance(r.get("measured"), (int, float)):
                past = int(r["measured"])
            if past is None and r.get("ok") is True:
                past = 0
            rows.append({"key": key, "label": str(r.get("label") or key),
                         "limit": f"{_OP.get(str(r.get('op')), str(r.get('op') or ''))} {_num(r.get('limit'))}".strip(),
                         "worst": _worst_num(r.get("measured"), r.get("limit")), "ok": r.get("ok"),
                         "past": past, "of": (sp.get("n") if sp.get("n") is not None else r.get("past_of"))
                         if past is not None else None,
                         "noun": str(sp.get("noun") or "element")})
        return rows
    for key, met in metrics.items():
        met = _m(met)
        if met.get("limit") is None:
            continue
        sp = _m(met.get("spread"))
        low = bool(met.get("low"))
        worst = met.get("min") if low else met.get("max")
        past = sp.get("past", met.get("n_over"))
        unit = str(met.get("unit") or "")
        rows.append({"key": key, "label": str(met.get("label") or key),
                     "limit": f"{'at least' if low else 'at most'} {_num(met.get('limit'))}"
                              + (unit if unit == "°" else f" {unit}" if unit else ""),
                     "worst": _num(worst), "ok": None if past is None else past == 0,
                     "past": past, "of": sp.get("n", met.get("n_faces")),
                     "noun": str(sp.get("noun") or "cell")})
    return rows


def facts_of(lines: Mapping, *, part: str, when: str, purpose: str, requirements: Mapping | None,
             view: Mapping | None, pictures: Sequence[Mapping] = (), build: str = "") -> dict:
    """The report's facts. `lines` is final_result.signoff_lines of the delivered result; `requirements` the
    manifest's requirement report; `view` view_facts of the viewer payload; `pictures` [{"src", "caption"}]. Pure."""
    view = _m(view)
    asks = asks_of(requirements)
    ask_ids = {a["id"] for a in asks if a["id"]}
    quality = _quality_rows(view)
    by_key = {q["key"]: q for q in quality}
    past = []
    for r in _l(lines.get("past")):
        r = _m(r)
        key = str(r.get("key") or "")
        if key.startswith("asked_") and key[len("asked_"):] in ask_ids:
            continue                                   # the ask's own row says it, marked not met
        q = by_key.get(key) or by_key.get(_FLOW_ROWS.get(key, ""))
        count = q.get("past") if q else None
        past.append({"key": key, "words": str(r.get("words") or ""),
                     "count": past_words(int(count), q["noun"]) if isinstance(count, int) and count > 0 else ""})
    notes = [x for x in (_without(n, [a["words"] for a in asks]) for n in _l(lines.get("notes"))) if x]
    fea = _m(view.get("fea"))
    kinds = str(fea.get("summary") or "")
    return {"part": str(part or "Your part"), "when": str(when or ""), "purpose": str(purpose or ""),
            "route": _route_words(view, lines), "verdict": str(lines.get("verdict") or ""),
            "asks": asks, "notes": notes, "checked": str(lines.get("checked") or ""),
            "size": str(lines.get("size") or ""), "kinds": kinds, "quality": quality, "past": past,
            "pictures": [dict(p) for p in pictures if _m(p).get("src")],
            "presets": [dict(s) for s in _l(view.get("solver_checks")) if isinstance(s, Mapping)],
            "engine": str(lines.get("engine") or ""), "build": str(build or "")}


def _route_words(view: Mapping, lines: Mapping) -> str:
    fea = _m(view.get("fea"))
    if fea:
        noun = str(fea.get("noun") or "")
        sh = fea.get("shell")
        if isinstance(sh, Mapping) and isinstance(sh.get("solid_elements"), int):
            # AN ANALYSIS MODEL (engines/model_route) rides the shell's block: named by the elements it holds - a
            # model of hexahedra is a solid mesh, never "Shell mesh (hexahedra)" (dev-areen, 12 Dec)
            plates, solids = int(sh.get("plate_elements") or 0), int(sh.get("solid_elements") or 0)
            # the kinds it holds, in the result's own words ("64 hexahedra, 30 wedges, 930 tetrahedra, 82 pyramids"
            # read as "hexahedra, wedges, tetrahedra, pyramids"): a mixed model is never a bare "Solid mesh"
            kinds = ", ".join(k for k in (re.sub(r"^[\d,.]+\s+", "", w.strip())
                                          for w in str(fea.get("element_words") or "").split(",")) if k and k[0].isalpha())
            said = kinds or (noun if noun and noun != "elements" else "")
            if solids and not plates:
                return f"Solid mesh ({said})" if said else "Solid mesh"
            if solids and plates:
                return "Shell and solid mesh" + (f" ({said})" if said else "")
        if fea.get("shell"):
            return "Shell mesh" + (f" ({noun})" if noun and "shell" not in noun else "")
        return f"Solid mesh ({noun})" if noun and noun != "elements" else "Solid mesh"
    eng = str(lines.get("engine") or "").removeprefix("Engine: ")
    return eng or "Flow mesh"


# #
# THE PAGE

_CSS = """
*{box-sizing:border-box}
body{margin:0;background:#fff;color:#000;font:12.5px/1.5 -apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
main{max-width:820px;margin:0 auto;padding:28px 28px 40px}
.brand{font-weight:600;font-size:11px;letter-spacing:.12em;text-transform:uppercase;margin:0 0 14px}
h1{font-size:20px;margin:0 0 6px}
h2{font-size:13.5px;margin:22px 0 6px;padding-bottom:3px;border-bottom:1px solid #000}
dl{display:grid;grid-template-columns:max-content 1fr;gap:2px 16px;margin:8px 0 0}
dt{color:#444}dd{margin:0}
table{width:100%;border-collapse:collapse;margin:4px 0}
th,td{text-align:left;vertical-align:top;padding:4px 8px 4px 0;border-bottom:1px solid #ccc}
th{font-weight:600;border-bottom:1px solid #000}
td.st{white-space:nowrap;font-weight:600;width:1%}
td.n{white-space:nowrap}
ul{margin:4px 0;padding-left:18px}li{margin:2px 0}
p{margin:4px 0}
.pics{display:grid;grid-template-columns:1fr 1fr;gap:10px}
figure{margin:0;break-inside:avoid}figure img{width:100%;border:1px solid #ccc}
figcaption{font-size:11px;color:#444}
footer{margin-top:26px;font-size:10px;color:#555}
.pre{display:none}.pre.on{display:block}.nj{font-size:10px;color:#555}
section,tr{break-inside:avoid}
@page{margin:16mm}
@media print{main{padding:0;max-width:none}}
"""


def _section(title: str, body: str) -> str:
    return f"<section><h2>{_e(title)}</h2>{body}</section>" if body else ""


def _asks_html(asks: Sequence[Mapping]) -> str:
    if not asks:
        return ""
    rows = "".join(f'<tr><td class="st">{_e(STATUS_WORDS.get(a["status"], a["status"]))}</td><td>{_e(a["words"])}</td></tr>'
                   for a in asks)
    return f"<table><thead><tr><th>Outcome</th><th>What you asked for, and what was built</th></tr></thead>{rows}</table>"


def _quality_html(rows: Sequence[Mapping]) -> str:
    if not rows:
        return ""
    def past(q: Mapping) -> str:
        n = q.get("past")
        if not isinstance(n, int):
            return "within the limit" if q.get("ok") is True else "-"
        of = q.get("of")
        return (f"{n:,} of {int(of):,} {_plural(int(of), q['noun'])}" if isinstance(of, int) and of > 0
                else f"{n:,} {_plural(n, q['noun'])}") if n else "none"
    body = "".join(f"<tr><td>{_e(q['label'])}</td><td class=\"n\">{_e(q['limit'])}</td>"
                   f"<td class=\"n\">{_e(q['worst'])}</td><td class=\"n\">{_e(past(q))}</td></tr>" for q in rows)
    return ("<table><thead><tr><th>Measure</th><th>Limit</th><th>Worst</th><th>Past the limit</th></tr></thead>"
            f"{body}</table>")


#: RESULT-7: the header's line before a solver is chosen, and after (with_check)
AGAINST_OWN = "The limits the run was judged with"


def _preset_html(s: Mapping) -> str:
    """One solver's table, hidden until the report is downloaded with that solver chosen (with_check)."""
    def num(v) -> str:
        return "-" if not isinstance(v, (int, float)) or isinstance(v, bool) else f"{float(v):.4g}"
    ops = {"<": "under", "<=": "not above", ">": "over", ">=": "at least"}
    rows = ""
    for c in (_m(x) for x in _l(s.get("checks"))):
        n, of = c.get("past"), c.get("of")
        unit = str(c.get("unit") or "")
        past = (f"{int(n):,} of {int(of):,} {c.get('elements') or ''}".strip() if isinstance(n, int) and n
                else "none")
        rows += (f"<tr><td>{_e(c.get('words'))} ({_e(c.get('elements'))})</td>"
                 f"<td class=\"n\">{_e(ops.get(str(c.get('op')), c.get('op')))} {_e(num(c.get('limit')))}{_e(unit)}</td>"
                 f"<td class=\"n\">{_e(num(c.get('worst')))}{_e(unit)}</td><td class=\"n\">{_e(past)}</td></tr>")
    name = str(s.get("name") or s.get("key") or "")
    return (f'<section class="pre" id="check-{_e(s.get("key"))}"><h2>Against {_e(name)}\'s own limits</h2>'
            "<table><thead><tr><th>Check</th><th>Past when</th><th>Worst</th><th>Past the limit</th></tr></thead>"
            f"{rows}</table><p>{_e(name)}'s published default limits, counted on every element. The result above "
            "stays on the limits the run was judged with.</p>"
            + (f'<p class="nj">Not judged here: {_e(s.get("not_judged"))}.</p>' if s.get("not_judged") else "")
            + "</section>")


def with_check(html: str, key: str, name: str) -> str:
    """RESULT-7: the stored page as downloaded with a solver chosen - its table shown and the header saying so. The page
    unchanged when it holds no table for that solver. Pure."""
    marker = f'<section class="pre" id="check-{_e(key)}">'
    if marker not in html:
        return html
    return (html.replace(marker, f'<section class="pre on" id="check-{_e(key)}">', 1)
            .replace(f"<dd>{_e(AGAINST_OWN)}</dd>", f"<dd>{_e(AGAINST_OWN)}, and {_e(name)}'s own limits (below)</dd>", 1))


def none_past_words(asks: Sequence[Mapping]) -> str:
    """"Limits past" with none of the table's limits past. An ask that was not met is said there, never as "no limit
    was past" under it (dev 14 Dec, bracket: "Aspect ratio under 2.7: not met" above, "No limit was past." here)."""
    n = sum(1 for a in asks if _m(a).get("status") == "not_met")
    if not n:
        return "No limit was past."
    return ("None of the limits in the table was past. "
            + ("The thing you asked for that was not met is listed above." if n == 1
               else f"The {n} things you asked for that were not met are listed above."))


def signoff_html(facts: Mapping) -> str:
    """The sign-off report page from facts_of. Plain black on white, the product's name once, prints to PDF. Pure."""
    f = _m(facts)
    head = [("Part", f.get("part")), ("Date", f.get("when")), ("Purpose", f.get("purpose")),
            ("Mesh", f.get("route")), ("Result", str(f.get("verdict") or "").split(": ", 1)[-1]),
            ("Checked against", AGAINST_OWN)]
    dl = "".join(f"<dt>{_e(k)}</dt><dd>{_e(v)}</dd>" for k, v in head if str(v or "").strip())
    asked = _asks_html(_l(f.get("asks")))
    notes = "".join(f"<p>{_e(n)}</p>" for n in _l(f.get("notes")))
    if f.get("checked"):
        notes += f"<p>{_e(f['checked'])}</p>"
    size = "".join(f"<p>{_e(x)}</p>" for x in str(f.get("size") or "").splitlines() if x.strip())
    if f.get("kinds"):
        size += f"<p>{_e(str(f['kinds'])[:1].upper() + str(f['kinds'])[1:])}.</p>".replace("..", ".")
    past = _l(f.get("past"))
    past_html = ("<ul>" + "".join(f"<li>{_e(p['words'])}" + (f" ({_e(p['count'])})" if p.get("count") else "") + "</li>"
                                  for p in past) + "</ul>") if past else f"<p>{_e(none_past_words(_l(f.get('asks'))))}</p>"
    pics = "".join(f'<figure><img src="{_e(p["src"])}" alt="{_e(p.get("caption") or "")}">'
                   f"<figcaption>{_e(p.get('caption') or '')}</figcaption></figure>" for p in _l(f.get("pictures")))
    build = " · ".join(x for x in (str(f.get("engine") or ""), f"Build {f['build']}" if f.get("build") else "") if x)
    return ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>Sign-off report · {_e(f.get('part') or '')}</title><style>{_CSS}</style></head><body><main>"
            "<p class=\"brand\">Hexera</p><h1>Mesh sign-off report</h1>"
            f"<dl>{dl}</dl>"
            + _section("What you asked for", asked + notes)
            + _section("Mesh size and element kinds", size)
            + _section("Quality against its limits", _quality_html(_l(f.get("quality"))))
            + _section("Limits past", past_html)
            + "".join(_preset_html(_m(s)) for s in _l(f.get("presets")))
            + _section("Pictures from the review", f'<div class="pics">{pics}</div>' if pics else "")
            + (f"<footer>{_e(build)}</footer>" if build else "")
            + "</main></body></html>\n")


__all__ = ["AGAINST_OWN", "REPORT_FILE", "RULE", "STATUS_WORDS", "VIEW_FILE", "asks_of", "facts_of", "no_empty_leads",
           "none_past_words", "past_words", "signoff_html", "view_facts", "with_check"]
