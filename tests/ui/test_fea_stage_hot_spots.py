# Responsibility: Verify an FEA part's stage shows EVERY hot spot its measurement found: a part with
# hundreds of them (Areen's F1 car had 208) has a mark on the part for each and a line for each in the
# panel, in one "Hot spots" section that is always shown, grouped by type (each type its own line with
# its count and range, opening on a click); clicking a mark opens the folds its line sits in and lights
# it. THE MARKS ARE QUIET: small flat marks of a fixed size on screen, shown only while their lines show
# in the panel (or a line is pointed at), merged into one mark with a count where they would overlap -
# which splits as the user zooms in - and what a mark is shows beside it only when pointed at or chosen.
# Boundaries: the skin is built through the worker's own code from a tube made here; the FEA view is
# the server's shape, built here. Only the network is stood in for.
from __future__ import annotations

import json
import math

import pytest
from conftest import assert_clean
from test_geometry_stage_open_ends import LENGTH, ORIGIN, R_IN, R_OUT, _open, _skin, _tube

pytestmark = pytest.mark.ui

KINDS = (("sharp_corner", "inside corner", 174), ("notch", "notch", 1), ("fillet", "fillet", 29), ("hole", "hole", 4))


def _spots(n_by_kind) -> list[dict]:
    """Hot spots spread along the tube's outer wall, sharpest first, the way the server sends them."""
    out, i = [], 0
    total = sum(n for _t, _s, n in n_by_kind)
    ox, oy, oz = ORIGIN
    for t, shape, n in n_by_kind:
        for _ in range(n):
            i += 1
            a = 2 * math.pi * i / total
            at = [1000 * (ox + LENGTH * i / (total + 1)), 1000 * (oy + R_OUT * math.cos(a)), 1000 * (oz + R_OUT * math.sin(a))]
            h = {"id": f"H{i}", "type": t, "shape": shape, "at_mm": at, "faces": [f"Face_{i}"],
                 "capped": t == "sharp_corner"}
            h.update({"angle_deg": 90.0} if t == "sharp_corner" else {"radius_mm": 2.0})
            out.append(h)
    return out


def _fea_check(spots: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for h in spots:
        counts[h["type"]] = counts.get(h["type"], 0) + 1
    return {"status": "ready", "named": True, "skin": True, "pictures": [], "proposal": {
        "part": "tube", "input_kind": "body-surface", "size_mm": [300.0, 100.0, 100.0], "unit": "mm",
        "unit_basis": "file", "notes": [], "openings": [], "faces": [], "holes": []},
        "fea": {"question": "Is this your part and are the units right?", "bodies": 1, "clean": True,
                "clean_summary": "watertight", "single_part_only": "", "can_proceed": True,
                "measure": {"measured": True, "basis": "cad", "thickness_min_mm": 10.0, "thickness_face": "Face_1",
                            "hot_spots": spots, "counts": counts, "more": 0, "summary": "many hot spots",
                            "notes": []}}}


def _state(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      const marks = [...root.querySelectorAll('.fea-spot')];
      const rows = [...root.querySelectorAll('.fea-spot-row')];
      const sec = root.querySelector('.fea-sec-spots');
      return {{marks: marks.length, rows: rows.length, shown: rows.filter((r) => !r.closest('[hidden]')).length,
               groups: [...root.querySelectorAll('.fea-spot-group')].map((g) =>
                 [g.dataset.type, Number(g.querySelector('.fea-spot-n').textContent)]),
               open: [...root.querySelectorAll('.fea-spot-group.open')].map((g) => g.dataset.type),
               sums: [...root.querySelectorAll('.fea-spot-sum')].map((b) => b.textContent),
               head: [...sec.querySelectorAll('.fea-sec-title > span')].map((e) => e.textContent),
               secOpen: !sec.closest('[hidden]'), wall: root.querySelector('.fea-wall').textContent,
               unsent: !!root.querySelector('.fea-spot-unsent')}}; }})()""")


def test_every_hot_spot_of_a_busy_part_has_a_mark_and_a_line(live):
    sid = "feaspots"
    spots = _spots(KINDS)
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _fea_check(spots))
    s = _state(live, sid)
    assert s["marks"] == 208                                  # every one marked
    assert s["rows"] == 208 and not s["unsent"]               # and every one listed
    assert s["groups"] == [["sharp_corner", 174], ["notch", 1], ["fillet", 29], ["hole", 4]]
    # ONE SECTION, ALWAYS SHOWN: its header says how many and that they are refined automatically; each type
    # is its own line with its range, and only those folds are closed - no line of the 208 shows until opened
    assert s["head"] == ["Hot spots", "208", "refined automatically"] and s["secOpen"] and s["shown"] == 0
    assert s["sums"] == ["90°, capped", "radius 2 mm", "radius 2 mm", "radius 2 mm"]
    assert s["wall"].startswith("10 mm")                       # the thinnest wall is a key fact, outside the fold
    # a mark clicked on the part opens the folds its line sits in, and lights it
    hidden = live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      root.querySelector('.fea-spot[data-spot="H200"]').click();
      const row = root.querySelector('.fea-spot-row[data-spot="H200"]');
      return [!!row.closest('[hidden]'), row.classList.contains('sel'),
              root.querySelector('.fea-spot[data-spot="H200"]').classList.contains('sel')]; }})()""")
    assert hidden == [False, True, True]
    s = _state(live, sid)
    assert s["secOpen"] and s["open"] == ["fillet"] and s["shown"] == 29
    # a type's line opens that type whole, and no other; a second click closes it
    grp = f"""document.querySelector('#gstage-{sid} .fea-spot-group[data-type="sharp_corner"] .fea-grp-btn').click()"""
    live.evaluate(grp)
    s = _state(live, sid)
    assert s["shown"] == 174 + 29 and s["open"] == ["sharp_corner", "fillet"]
    live.evaluate(grp)
    assert _state(live, sid)["shown"] == 29
    assert_clean(live, "an FEA stage with 208 hot spots")


def test_a_part_with_a_few_hot_spots_says_what_a_mark_is_only_when_pointed_at(live):
    sid = "feafew"
    spots = _spots((("hole", "hole", 3), ("fillet", "fillet", 2)))
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _fea_check(spots))
    s = _state(live, sid)
    assert s["marks"] == 5 and s["rows"] == 5 and s["shown"] == 0
    tags = live.evaluate(f"[...document.querySelectorAll('#gstage-{sid} .fea-spot')].map((m) => m.dataset.spot)")
    assert tags == ["H1", "H2", "H3", "H4", "H5"]
    # each line in a few words: its tag, its kind and size
    live.evaluate(f"""document.querySelector('#gstage-{sid} .fea-spot-group[data-type="hole"] .fea-grp-btn').click()""")
    line = live.evaluate(f"""document.querySelector('#gstage-{sid} .fea-spot-row[data-spot="H1"]').textContent""")
    assert " ".join(line.split()) == "H1hole · r 2 mm"
    assert _state(live, sid)["shown"] == 3
    # NO WORDS ON THE PART until a line is pointed at: then its mark says its tag and what it is
    words = f"""(() => {{ const m = document.querySelector('#gstage-{sid} .fea-spot[data-spot="H4"]'), l = m.querySelector('.vm-l');
      return [m.style.display !== 'none', getComputedStyle(l).display !== 'none', l.textContent]; }})()"""
    live.evaluate(f"window._vdbg['gstage:{sid}'].marks()")
    assert live.evaluate(words)[:2] == [False, False]                    # a fillet: its type is closed
    live.evaluate(f"""document.querySelector('#gstage-{sid} .fea-spot-row[data-spot="H4"]').dispatchEvent(new MouseEvent('mouseenter'))""")
    live.evaluate(f"window._vdbg['gstage:{sid}'].marks()")
    assert live.evaluate(words) == [True, True, "H4fillet"]
    live.evaluate(f"""document.querySelector('#gstage-{sid} .fea-spot-row[data-spot="H4"]').dispatchEvent(new MouseEvent('mouseleave'))""")
    live.evaluate(f"window._vdbg['gstage:{sid}'].marks()")
    assert live.evaluate(words)[:2] == [False, False]
    assert_clean(live, "an FEA stage with 5 hot spots")


def test_holes_of_every_shape_are_one_line_and_a_shell_says_what_it_refines(live):
    """s06 (3 Dec): an L bracket's 2 round holes and 3 slots read "Notches and grooves 6" and "Holes 2", and the
    header said "refined automatically" on a shell made at the user's 3 mm everywhere. A hole is any loop
    through the wall: one "Holes" line counting each shape; the header says what the shell route does."""
    sid = "feaslots"
    spots = _spots((("hole", "hole", 2), ("hole", "slot", 3), ("fillet", "fillet", 1)))
    check = _fea_check(spots)
    check["fea"]["measure"]["refine_words"] = "your 3 mm size is used everywhere"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), check)
    s = _state(live, sid)
    assert s["groups"] == [["hole", 5], ["fillet", 1]]
    assert s["sums"] == ["2 round, 3 slots · radius 2 mm", "radius 2 mm"]
    assert s["head"] == ["Hot spots", "6", "your 3 mm size is used everywhere"]
    live.evaluate(f"""document.querySelector('#gstage-{sid} .fea-spot-group[data-type="hole"] .fea-grp-btn').click()""")
    line = live.evaluate(f"""document.querySelector('#gstage-{sid} .fea-spot-row[data-spot="H3"]').textContent""")
    assert " ".join(line.split()) == "H3slot · r 2 mm"
    assert_clean(live, "an FEA stage with slots")


def _marks(live, sid: str) -> dict:
    return live.evaluate(f"window._vdbg['gstage:{sid}'].marks()")


def test_marks_follow_the_panel_and_merge_where_they_would_overlap(live):
    sid = "feamarks"
    _open(live, sid, _skin(_tube(R_OUT, R_IN)), _fea_check(_spots(KINDS)))
    root = f"document.getElementById('gstage-{sid}')"
    # EVERY TYPE CLOSED: the part is clean - hot spots are refined automatically, nothing to answer
    m = _marks(live, sid)
    assert m["marks"] == 208 and m["single"] == 0 and m["merged"] == [], m
    # pointing at a type's line shows that type's marks for as long as the pointer stays
    btn = f"""{root}.querySelector('.fea-spot-group[data-type="fillet"] .fea-grp-btn')"""
    live.evaluate(f"{btn}.dispatchEvent(new MouseEvent('mouseover', {{bubbles: true}}))")
    m = _marks(live, sid)
    assert m["single"] + sum(m["merged"]) == 29, m
    live.evaluate(f"{btn}.dispatchEvent(new MouseEvent('mouseout', {{bubbles: true}}))")
    assert _marks(live, sid)["single"] == 0
    # OPENED, the 174 corners are shown; where they would overlap they are one mark with a count
    live.evaluate(f"""{root}.querySelector('.fea-spot-group[data-type="sharp_corner"] .fea-grp-btn').click()""")
    before = _marks(live, sid)
    assert before["single"] + sum(before["merged"]) == 174 and before["merged"], before
    chips = live.evaluate(f"[...{root}.querySelectorAll('.vm-group')].filter((c) => c.style.display !== 'none').map((c) => Number(c.textContent))")
    assert sorted(chips) == sorted(before["merged"]), chips
    # a merged mark clicked zooms in on its marks: they come apart. How far apart one zoom takes
    # them depends on the panel's size in pixels, so what is asserted is that the clicked mark is
    # gone - no mark drawn after the zoom still holds every one of its members - while each of its
    # members is still drawn, alone or in a smaller merged mark.
    members = live.evaluate(f"""(() => {{
      const c = [...{root}.querySelectorAll('.vm-group')].find((c) => c.style.display !== 'none');
      window.__clicked = c._members.slice();
      const ids = c._members.map((m) => m.id); c.click(); return ids; }})()""")
    after = _marks(live, sid)
    still_one = live.evaluate(f"""[...{root}.querySelectorAll('.vm-group')]
      .filter((c) => c.style.display !== 'none')
      .some((c) => {json.dumps(members)}.every((id) => (c._members || []).some((m) => m.id === id)))""")
    assert len(members) > 1 and not still_one, (members, before, after)
    undrawn = live.evaluate(f"""window.__clicked.filter((m) => m.el.style.display === 'none'
      && ![...{root}.querySelectorAll('.vm-group')]
        .some((c) => c.style.display !== 'none' && (c._members || []).includes(m))).map((m) => m.id)""")
    assert undrawn == [], (undrawn, members, after)
    # the chosen mark stands on its own, never merged, in the crimson - and keeps its size on screen at any zoom
    h = f"window._vdbg['gstage:{sid}']"
    live.evaluate(f"""{h}.iso(); {root}.querySelector('.fea-spot-row[data-spot="H104"]').click()""")
    chosen = f"""(() => {{ {h}.marks(); const m = {root}.querySelector('.fea-spot[data-spot="H104"]'), r = m.getBoundingClientRect();
      return [m.style.display !== 'none', m.classList.contains('sel'), getComputedStyle(m, '::before').backgroundColor,
              Math.round(r.width), Math.round(r.height)]; }})()"""
    assert live.evaluate(chosen) == [True, True, "rgb(210, 19, 25)", 16, 16]
    live.evaluate(f"{h}.cam().zoom(2.5); {h}.render()")
    assert live.evaluate(chosen) == [True, True, "rgb(210, 19, 25)", 16, 16]
    assert_clean(live, "an FEA stage's marks")
