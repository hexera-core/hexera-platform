# Responsibility: Verify in a real browser that the reviewer's pictures are in view on the run box's review row while it runs and after it ends, without opening the row's folded steps, each with its caption, that the row tells one story agreeing with the run's verdict, and that a replayed picture with no bytes draws nothing.
# Boundaries: the console's own modules in the page, fed through the one event dispatch; no network.
from __future__ import annotations

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

# two different 1x1 PNGs: the renderer tells pictures apart by their bytes
RED = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
BLUE = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPj/HwADBwIAMCbHYQAAAABJRU5ErkJggg=="

SETUP = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch } = await import('/static/js/core/events.js');
  Stage.mount();
  let cur = null;
  const ev = (e) => { cur = dispatch(e, Stage, cur); };
  const seen = (el) => { if (!el) return false; const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const pictures = () => { const row = document.querySelector('.proc [data-row=review]');
    const shots = [...document.querySelectorAll('.proc .e-shot')];
    return { count: shots.length, inView: shots.filter(seen).length,
             grid: seen(document.querySelector('.proc .e-shots')),
             folded: !!row && !row.classList.contains('open'),
             inReviewRow: shots.every(s => s.closest('.tl-node') === row) }; };
"""


def test_the_reviewers_pictures_are_in_view_without_opening_the_row(live):
    out = live.evaluate("(async () => {" + SETUP + f"""
      Stage.ensureProc();
      ev({{type:'stage', stage:'executor'}});
      ev({{type:'check', stage:'executor', statement:'Every element has positive volume', ok:true}});
      ev({{type:'stage', stage:'reviewer'}});
      ev({{type:'note', stage:'reviewer', text:'Inspecting the mesh against your brief', tone:'info'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{RED}'}});
      ev({{type:'tool_call', stage:'reviewer', id:'c1', agent:'reviewer', public_label:'Adjusted inspection view', status:'started'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{BLUE}'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{BLUE}'}});
      const running = pictures();
      ev({{type:'verdict', stage:'reviewer', verdict:'PASS', summary:''}});
      Stage.final({{pass:true, createdAt:'2026-11-13T02:51:00Z', endedAt:'2026-11-13T03:04:42Z', attempts:1}});
      return {{running, ended: pictures()}};
    }})()""", timeout=60)
    for when in ("running", "ended"):
        p = out[when]
        # the row's steps stay folded, and the pictures are seen anyway - the grid sits outside the fold
        assert p["folded"], when
        assert p["count"] == 2 and p["inView"] == 2 and p["grid"], (when, p)
    # while it runs they are in the review row; once delivered the box folds to its header and they stay in view as
    # its one row of thumbnails (owner, 14 Dec: the finished box lean)
    assert out["running"]["inReviewRow"]
    assert not out["ended"]["inReviewRow"]
    assert_clean(live, "a review with pictures")


def test_each_picture_carries_its_caption_in_view_and_enlarges_on_a_click(live):
    # owner, 3 Dec: two pictures with no words, one "a red part on white with no explanation of what it shows"
    out = live.evaluate("(async () => {" + SETUP + f"""
      Stage.ensureProc();
      ev({{type:'stage', stage:'reviewer'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{RED}', caption:'CAD vs mesh, whole body'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{BLUE}', caption:'Layers at the wall, y'}});
      const caps = [...document.querySelectorAll('.proc .e-shot')].map(b => ({{
        cap: (b.querySelector('.e-shot-cap') || {{}}).textContent || '', seen: seen(b.querySelector('.e-shot-cap')),
        label: b.getAttribute('aria-label'), alt: b.querySelector('img').alt}}));
      document.querySelector('.proc .e-shot').click();
      await new Promise(r => setTimeout(r, 50));
      const box = [...document.querySelectorAll('img')].some(i => i.closest('.proc') === null && i.src.includes('{RED}'));
      return {{caps, box}};
    }})()""", timeout=60)
    assert [c["cap"] for c in out["caps"]] == ["CAD vs mesh, whole body", "Layers at the wall, y"], out
    assert all(c["seen"] for c in out["caps"]), out
    assert out["caps"][0]["label"] == "Enlarge: CAD vs mesh, whole body" and out["caps"][0]["alt"], out
    assert out["box"], "a click on a picture did not open it large"


READ_ROW = """
  const row = () => document.querySelector('.proc [data-row=review]');
  const readRow = () => ({ said: [...row().querySelectorAll('.rr-said .rr-line')].map(p => p.textContent),
    items: [...row().querySelectorAll('.rr-said li')].map(li => li.textContent),
    all: row().textContent,
    mark: ['done', 'bad', 'back', 'warn'].filter(m => row().querySelector('.tl-dot').classList.contains(m)).join(' ') });
"""
CHECKS = [("The mesh is structurally sound", True), ("Every boundary you named exists in the mesh", True),
          ("The planned boundary-layer stack stands on the share of the wall the layer row needs (80%)", False)]


def _review_events(*, twice: bool, rebuild: bool) -> str:
    evs = ["{type:'stage', stage:'executor'}"]
    for s, ok in CHECKS:
        detail = "" if ok else ", detail:'The 10-layer boundary-layer stack stands on 26% of the wall'"
        evs.append(f"{{type:'check', stage:'executor', statement:'{s}', ok:{'true' if ok else 'false'}{detail}}}")
    if twice:     # the deployed executor published the refused gate a second time
        evs.append(f"{{type:'check', stage:'executor', statement:'{CHECKS[2][0]}', ok:false}}")
    evs += ["{type:'stage', stage:'reviewer'}",
            f"{{type:'screenshot', stage:'reviewer', image:'{RED}', caption:'CAD vs mesh, whole body'}}",
            "{type:'reasoning', stage:'reviewer', id:'r:1', agent:'reviewer', phase:'completed', duration_ms:8000,"
            " content:'I need to ensure the layer_stack requirements per the rubric.'}",
            "{type:'tool_call', stage:'reviewer', id:'c9', agent:'reviewer', public_label:'Finalized review findings',"
            " status:'started'}",
            "{type:'tool_result', stage:'reviewer', id:'t9', tool_call_id:'c9', agent:'reviewer',"
            " public_label:'Finalized review findings', status:'success', duration_ms:0}",
            "{type:'narrate', stage:'reviewer', kind:'say', text:'The review asked for one more pass.'}",
            "{type:'rationale', stage:'reviewer', conclusion:'The reviewer asked for a rebuild with a specific change.',"
            " because:'it named a change the mesh can take for: layers'}",
            f"{{type:'verdict', stage:'reviewer', verdict:'FAIL', summary:''{', rebuild:true' if rebuild else ''}}}"]
    return ",".join(evs)


FINAL = ("{pass:true, attempts:1, text:'', reviewOutcome:'passed_with_notes', verdict:'FAIL',"
         " concerns:['Worst face non-orthogonality: measured 77.1, limit at most 70 (97 faces past it)'],"
         " findings:['Cells degrade at sharp edges or where the layers meet the fill',"
         " 'The near-wall cells needed to resolve flow at the surface are missing'],"
         " notes:['Reviewer note: The near-wall cells needed to resolve flow at the surface are missing: Concern. The wall"
         " layers stand on 93.32% of the wall, a partial shortfall rather than total absence [evidence: v-003]. The"
         " layer_stack row says so too.', 'Reviewer note: Cells degrade at sharp edges or where the layers meet the"
         " fill']}")


def test_the_review_row_tells_one_story_that_agrees_with_the_runs_verdict(live):
    # dev-areen windsor CFD run, 3 Dec: a red cross, "2 of 10 checks failed" for one gate said twice, the model's own
    # reasoning and a "Finalized review findings" card, and "asked for one more pass" over a delivered mesh
    out = live.evaluate("(async () => {" + SETUP + READ_ROW + f"""
      Stage.ensureProc();
      for (const e of [{_review_events(twice=True, rebuild=True)}]) ev(e);
      Stage.final({FINAL});
      const noted = [...row().querySelectorAll('.rr-sub')].find(e => /reviewer noted/.test(e.textContent));
      const pic = document.querySelector('.proc .e-shot[title="CAD vs mesh, whole body"]');
      return {{...readRow(), notedBeforePics: !!noted && !!pic
               && !!(noted.compareDocumentPosition(pic) & Node.DOCUMENT_POSITION_FOLLOWING)}};
    }})()""", timeout=60)
    said = out["said"]
    # the run's verdict in a word or three leads (core/run_format.verdictWords), then what was checked
    assert said[:2] == ["Passed with notes", "Validity checks: 2 of 3 passed."], said
    assert "The 10-layer boundary-layer stack stands on 26% of the wall" in out["items"], out["items"]
    assert "Worst face non-orthogonality: measured 77.1, limit at most 70 (97 faces past it)" in out["items"]
    # the reviewer's own finding, never the canned failure title it contradicts (dev-areen tee, 3 Dec)
    assert "The wall layers stand on 93.32% of the wall, a partial shortfall rather than total absence" \
        in out["items"], out["items"]
    assert "Cells degrade at sharp edges or where the layers meet the fill" in out["items"], "a note with no finding"
    assert "are missing" not in out["all"] and "evidence" not in out["all"] and "v-003" not in out["all"]
    assert "It asked for one more pass; none was run, so this mesh was delivered." in said
    # what was noted comes before the pictures (owner, 6 Dec)
    # (once delivered the pictures sit in the folded box's thumbnail row, after the steps - owner, 14 Dec)
    assert out["notedBeforePics"], out["all"]
    assert out["mark"] == "warn", out["mark"]
    # nothing internal, nothing twice
    for word in ("layer_stack", "rubric", "Finalized review findings", "tool call", "the builder", "I need to"):
        assert word not in out["all"], word
    assert out["all"].count("Passed with notes") == 1 and "Delivered with notes." not in out["all"]
    assert out["all"].count("stands on 26% of the wall") == 1, out["all"]


def test_a_review_that_asked_for_no_rebuild_says_no_rebuild_line(live):
    out = live.evaluate("(async () => {" + SETUP + READ_ROW + f"""
      Stage.ensureProc();
      for (const e of [{_review_events(twice=False, rebuild=False)}]) ev(e);
      Stage.final({FINAL});
      return readRow();
    }})()""", timeout=60)
    assert not any("one more pass" in s for s in out["said"]), out["said"]
    assert out["said"][0] == "Passed with notes" and out["mark"] == "warn", out


def test_a_relaunched_run_counts_its_checks_once(live):
    # dev-areen tee, 3 Dec: "All 11 checks passed." became "All 22 checks passed." after the run was relaunched
    out = live.evaluate("(async () => {" + SETUP + READ_ROW + """
      Stage.ensureProc();
      for (let launch = 0; launch < 2; launch++) {
        ev({type:'stage', stage:'executor'});
        for (let i = 0; i < 11; i++) ev({type:'check', stage:'executor', statement:'Check ' + i, ok:true});
      }
      const running = readRow();
      ev({type:'check', stage:'executor', statement:'A late check', ok:true});
      ev({type:'stage', stage:'reviewer'});
      ev({type:'verdict', stage:'reviewer', verdict:'PASS', summary:''});
      return {running, reviewed: readRow(), turning: row().querySelector('.tl-dot').classList.contains('active'),
              live: (row().querySelector('.rr-now') || {}).textContent || ''};
    })()""", timeout=60)
    # while checks may still come they are counted so far, never "All"
    assert out["running"]["said"][0] == "11 validity checks passed so far.", out["running"]["said"]
    # s06, 3 Dec: "... and it passes." under a row still turning and saying "Reviewing the mesh…"
    assert out["reviewed"]["said"][0] == "Valid mesh: 12 of 12 checks passed.", out["reviewed"]["said"]
    assert not out["turning"] and not out["live"], out


def test_a_word_after_the_verdict_does_not_open_the_review_again(live):
    out = live.evaluate("(async () => {" + SETUP + READ_ROW + """
      Stage.ensureProc();
      ev({type:'stage', stage:'executor'});
      ev({type:'check', stage:'executor', statement:'Sound', ok:true});
      ev({type:'stage', stage:'reviewer'});
      ev({type:'verdict', stage:'reviewer', verdict:'PASS', summary:''});
      ev({type:'stage', stage:'outcome'});
      ev({type:'note', stage:'outcome', text:'Packaged your mesh - 5 file(s) ready to download', tone:'info'});
      return {turning: row().querySelector('.tl-dot').classList.contains('active'), mark: readRow().mark};
    })()""", timeout=60)
    assert out == {"turning": False, "mark": "done"}, out


def test_a_replayed_picture_with_no_bytes_draws_nothing(live):
    out = live.evaluate("(async () => {" + SETUP + """
      Stage.ensureProc();
      ev({type:'stage', stage:'reviewer'});
      ev({type:'screenshot', stage:'reviewer'});
      return pictures();
    })()""", timeout=60)
    assert out["count"] == 0 and not out["grid"]


def _see_through_webp() -> str:
    """A small see-through picture, as the reviewer sends a user's copy (PIC-look1): a copper square, nothing round it."""
    import base64
    import io

    from PIL import Image
    im = Image.new("RGBA", (8, 6), (0, 0, 0, 0))
    im.paste((176, 101, 58, 255), (2, 1, 6, 5))
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=80, alpha_quality=100)
    return base64.b64encode(buf.getvalue()).decode()


def test_a_users_copy_gets_the_viewports_gradient_behind_it_and_an_older_picture_none(live):
    # PIC-look1, 14 Dec: the user's copies come see-through, so the user's own viewport background shows behind them;
    # an older run's white pictures carry no mark and get nothing behind them
    copy = _see_through_webp()
    out = live.evaluate("(async () => {" + SETUP + f"""
      Stage.ensureProc();
      ev({{type:'stage', stage:'reviewer'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{copy}', caption:'Wall, front', look:'viewport'}});
      ev({{type:'screenshot', stage:'reviewer', image:'{RED}', caption:'Mesh, top'}});
      const imgs = [...document.querySelectorAll('.proc .e-shot img')];
      const shot = imgs.map(i => ({{look: i.classList.contains('e-look'), src: i.src.slice(0, 16),
        bg: getComputedStyle(i).backgroundImage, ok: i.complete && i.naturalWidth > 0}}));
      const box = document.getElementById('lb-img');
      document.querySelectorAll('.proc .e-shot')[0].click();
      await new Promise(r => setTimeout(r, 50));
      const big = {{look: box.classList.contains('e-look'), bg: getComputedStyle(box).backgroundImage}};
      document.querySelectorAll('.proc .e-shot')[1].click();
      await new Promise(r => setTimeout(r, 50));
      const old = {{look: box.classList.contains('e-look'), bg: getComputedStyle(box).backgroundImage}};
      return {{shot, big, old}};
    }})()""", timeout=60)
    copy_img, old_img = out["shot"]
    assert copy_img["look"] and copy_img["src"] == "data:image/webp;", out
    assert "linear-gradient" in copy_img["bg"], out
    assert not old_img["look"] and old_img["bg"] == "none", out
    # enlarged, the same: the copy on the gradient, the older picture on nothing
    assert out["big"]["look"] and "linear-gradient" in out["big"]["bg"], out
    assert not out["old"]["look"] and out["old"]["bg"] == "none", out
    assert_clean(live, "a user's copy and an older picture")
