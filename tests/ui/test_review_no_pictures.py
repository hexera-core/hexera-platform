# Responsibility: Verify in a real browser that a review which looked at no picture says so in view where its pictures
# would be, and that a reused review's pictures (re-sent by the reviewer) show under the new attempt's review row.
# Boundaries: the console's own modules in the page, fed through the one event dispatch; no network.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_review_pictures import BLUE, RED, SETUP

pytestmark = pytest.mark.ui

NUMBERS_ONLY = "This check was made from the numbers only, with no pictures."


def test_a_review_with_no_pictures_says_so_in_view(live):
    out = live.evaluate("(async () => {" + SETUP + f"""
      Stage.ensureProc();
      ev({{type:'stage', stage:'reviewer'}});
      ev({{type:'note', stage:'reviewer', text:'{NUMBERS_ONLY}', tone:'info'}});
      const row = () => document.querySelector('.proc [data-row=review]');
      const lineSeen = () => [...row().querySelectorAll('.rr-line')].filter(seen).map(p => p.textContent);
      const running = lineSeen();
      ev({{type:'verdict', stage:'reviewer', verdict:'PASS', summary:''}});
      Stage.final({{pass:true, createdAt:'2026-11-13T02:51:00Z', endedAt:'2026-11-13T03:04:42Z', attempts:1}});
      // a delivered run's box folds to its header (owner, 14 Dec): opened, the review row says it in view
      document.querySelector('.proc .proc-head').click();
      return {{running, ended: lineSeen(), folded: !row().classList.contains('open'),
               slot: !!row().querySelector('.rr-pics-slot'), shots: pictures().count}};
    }})()""", timeout=60)
    assert out["folded"], out
    for when in ("running", "ended"):
        assert out[when].count(NUMBERS_ONLY) == 1, (when, out)
    assert out["shots"] == 0 and not out["slot"], out
    assert_clean(live, "a review with no pictures")


def test_a_reused_review_shows_its_pictures_under_the_new_attempt(live):
    out = live.evaluate("(async () => {" + SETUP + f"""
      Stage.ensureProc();
      ev({{type:'attempt', stage:'builder', n:1, of:4}});
      ev({{type:'stage', stage:'reviewer'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{RED}', caption:'Whole mesh'}});
      ev({{type:'verdict', stage:'reviewer', verdict:'FAIL', summary:'', rebuild:true}});
      ev({{type:'attempt', stage:'builder', n:2, of:4}});
      const cleared = pictures().count;
      ev({{type:'stage', stage:'reviewer'}});
      ev({{type:'note', stage:'reviewer', text:'This mesh is identical to one already reviewed in this run', tone:'info'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{RED}', caption:'Whole mesh'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{BLUE}', caption:'Wall, front'}});
      const caps = [...document.querySelectorAll('.proc .e-shot-cap')].map(c => c.textContent);
      return {{cleared, again: pictures(), caps}};
    }})()""", timeout=60)
    assert out["cleared"] == 0, out
    assert out["again"]["count"] == 2 and out["again"]["inView"] == 2 and out["again"]["inReviewRow"], out
    assert out["caps"] == ["Whole mesh", "Wall, front"], out
    assert_clean(live, "a reused review")
