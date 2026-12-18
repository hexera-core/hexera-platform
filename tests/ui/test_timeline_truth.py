# Responsibility: Verify the run box says what happened - four rows for every run, no tick beside a
# failure, a rebuild reads as sent back, only an attempt that ran a mesher is counted, and one ending.
from __future__ import annotations

import re

import pytest

pytestmark = pytest.mark.ui

# Plays events through the page's own dispatch into the page's own stage, then reads the box back as
# a user sees it: each row's name, its mark, its time, the lines in view and its folded steps.
PLAY = """
const { Stage } = await import('/static/js/render/stage.js');
const { dispatch, attemptsLabel } = await import('/static/js/core/events.js');
const play = (events) => { let c = null; for (const ev of events) c = dispatch(ev, Stage, c); return c; };
const MARKS = ['done', 'bad', 'back', 'warn', 'nomesh', 'skip', 'ended', 'active'];
const read = () => ({
  lanes: [...document.querySelectorAll('#tl .tl-node')].map(n => ({
    name: n.querySelector('.nm').textContent,
    mark: MARKS.filter(m => n.querySelector('.tl-dot').classList.contains(m)).join(' '),
    title: n.querySelector('.tl-dot').title,
    dur: n.querySelector('.dur').textContent,
    said: n.querySelector('.rr-said').textContent,
    text: n.querySelector('.tl-inner').textContent })),
  attempts: [...document.querySelectorAll('#tl .tl-att')].map(s => s.textContent),
  head: document.querySelector('.proc') ? [...document.querySelector('.proc').classList] : [],
  title: (document.querySelector('.proc-title') || {}).textContent || '',
  count: (document.querySelector('.proc') || {dataset: {}}).dataset.attempts || '',
  clock: (document.getElementById('proc-clock') || {}).textContent || '',
});
Stage.mount();
"""

ROWS = ["Checking your CAD", "Choosing the engine", "Designing the mesh", "Creating the mesh", "Reviewing the mesh"]


def run(page, body: str):
    return page.evaluate("(async () => {" + PLAY + body + "})()")


def attempt(n: int, *, built: bool, verdict: str | None = None) -> str:
    """One attempt's events, as the backend publishes them."""
    evs = [f"{{type:'attempt', stage:'builder', n:{n}, of:3}}",
           "{type:'note', stage:'builder', text:'Designing the mesh', tone:'info'}"]
    if built:
        evs += ["{type:'meshing', stage:'builder', engine:'snappy', budget_s:2400}",
                "{type:'meshed', stage:'builder', cells:3488033}"]
    # the backend's own closing line, said whether or not anything was built: the mark never reads it
    evs += ["{type:'note', stage:'builder', text:'Mesh built', tone:'info'}",
            "{type:'stage', stage:'executor'}",
            "{type:'note', stage:'executor', text:'Checking the mesh', tone:'info'}"]
    if verdict is None:
        evs.append("{type:'note', stage:'executor', text:'The mesh did not pass its checks', tone:'info'}")
    else:
        evs += ["{type:'check', stage:'executor', statement:'The mesh is structurally sound', ok:true}",
                "{type:'stage', stage:'reviewer'}",
                "{type:'rationale', stage:'reviewer', conclusion:'The reviewer asked for a rebuild.', because:'layers'}",
                f"{{type:'verdict', stage:'reviewer', verdict:'{verdict}'}}"]
    return ",".join(evs)


START = ("{type:'stage', stage:'engine_select'},"
         "{type:'note', stage:'engine_select', text:'Mesh engine: snappy', tone:'info'},")


def marks(out) -> list[tuple[str, str]]:
    return [(lane["name"], lane["mark"]) for lane in out["lanes"]]


def test_every_run_shows_the_same_rows_and_no_result_row(live):
    out = run(live, f"""
      play([{START}{attempt(1, built=True, verdict='PASS')}]);
      Stage.final({{pass:true, attempts:1, text:''}});
      return read();""")
    assert [lane["name"] for lane in out["lanes"]] == ROWS
    # one time per row, and nothing else counts: no "N steps" beside a name
    # (these events carry no time of their own, so each row's time reads empty: a time or nothing, never a count)
    assert all(re.fullmatch(r"(\d+ (s|min|h)( \d+ (s|min))?)?", lane["dur"]) for lane in out["lanes"]), out["lanes"]
    assert out["lanes"][1]["said"] == "snappy"
    # a run that said nothing about its design still shows the row, saying so
    assert out["lanes"][2]["mark"] == "skip" and "Nothing to design" in out["lanes"][2]["said"]
    assert out["lanes"][3]["said"] == "Mesh built: 3,488,033 cells."
    assert "Valid mesh: 1 of 1 check passed." in out["lanes"][4]["said"]


def test_a_review_that_sends_the_mesh_back_reads_sent_back_never_a_tick(live):
    # The Supra run of 2026-10-03: two reviews failed the mesh and asked for a rebuild, the third
    # left points open and the mesh was delivered with concerns. Each FAIL used to close with a
    # green tick beside it.
    out = run(live, f"""
      play([{START}{attempt(1, built=True, verdict='FAIL')},{attempt(2, built=True, verdict='FAIL')}]);
      const between = read();
      play([{{type:'attempt', stage:'builder', n:3, of:3}}]);
      const sent = read();
      Stage.mount();
      play([{START}{attempt(1, built=True, verdict='FAIL')},{attempt(2, built=True, verdict='FAIL')},
            {{type:'stage', stage:'outcome'}},
            {{type:'note', stage:'outcome', text:'Packaged your mesh', tone:'info'}}]);
      Stage.final({{pass:true, reviewOutcome:'delivered_with_concerns', attempts:2, text:''}});
      return {{between, sent, end: read()}};""")
    # while the rebuild runs, the review that sent it back says so - never a tick
    review = out["sent"]["lanes"][4]
    assert review["mark"] == "back" and review["title"] == "sent back for a rebuild", review
    # the new attempt says why in one line, under its own heading "Attempt N of M"
    assert "The last try stopped: the review asked for changes · building it again" in out["sent"]["lanes"][3]["said"]
    assert out["sent"]["lanes"][3]["said"].endswith("Attempt 3 of 3"), out["sent"]["lanes"][3]["said"]
    end = out["end"]
    assert marks(end) == [(ROWS[0], "skip"), (ROWS[1], "done"), (ROWS[2], "skip"),
                        (ROWS[3], "done"), (ROWS[4], "warn")], marks(end)
    assert end["attempts"].count("Attempt 2") == 3, "each row's steps set the second attempt apart"
    assert "Took 2 attempts." in end["lanes"][3]["said"]
    assert end["title"] == "Mesh ready, with concerns" and end["count"] == "2 attempts"
    assert "r-concerns" in end["head"], "the header's mark did not take the verdict's colour"


def test_a_failed_run_never_wears_a_tick_on_its_review_or_its_header(live):
    out = run(live, f"""
      play([{START}{attempt(1, built=True, verdict='FAIL')}]);
      Stage.final({{pass:false, attempts:1, text:''}});
      return read();""")
    assert marks(out) == [(ROWS[0], "skip"), (ROWS[1], "done"), (ROWS[2], "skip"),
                        (ROWS[3], "done"), (ROWS[4], "bad")], marks(out)
    assert out["title"] == "Run failed" and "r-fail" in out["head"]


def test_attempts_that_never_ran_a_mesher_are_not_counted_as_attempts(live):
    # The aorta STL runs of 2026-10-03: both attempts were refused before meshing, and the result
    # still said "2 attempts" under ticked "Mesh creation" lanes.
    out = run(live, f"""
      play([{START}{attempt(1, built=False)},{attempt(2, built=False)}]);
      Stage.final({{pass:false, attempts:2, text:''}});
      return read();""")
    assert out["count"] == "no mesh was built", out["count"]
    build = out["lanes"][3]
    assert build["mark"] == "nomesh" and "The last try stopped: nothing was built" in build["said"], build


def test_only_the_attempts_that_ran_a_mesher_are_counted(live):
    out = run(live, f"""
      play([{START}{attempt(1, built=True)},
            {{type:'note', stage:'builder', text:'The mesh came back with defects - reworking it', tone:'warn'}},
            {attempt(2, built=False)}]);
      Stage.final({{pass:false, attempts:2, text:''}});
      return read();""")
    assert out["count"] == "1 attempt", out["count"]


def test_the_attempt_count_says_what_was_built(live):
    out = live.evaluate("""(async () => {
      const { attemptsLabel } = await import('/static/js/core/events.js');
      return [attemptsLabel(true, 0, 2), attemptsLabel(true, 1, 2), attemptsLabel(true, 3, 3),
              attemptsLabel(false, 0, 2), attemptsLabel(false, 0, 0)];
    })()""")
    assert out == ["no mesh was built", "1 attempt", "3 attempts", "2 attempts", ""], \
        "a run the timeline never saw keeps the server's count; one it saw counts what it built"


def test_warnings_errors_and_failed_checks_mark_their_row(live):
    out = run(live, """
      play([{type:'stage', stage:'geometry_admission'},
            {type:'note', stage:'geometry_admission', text:'Input rejected', tone:'error'},
            {type:'stage', stage:'executor'},
            {type:'check', stage:'executor', statement:'Your geometry can be meshed by this engine', ok:false}]);
      Stage.final({pass:false, attempts:0, text:''});
      return read();""")
    assert marks(out)[0] == (ROWS[0], "bad") and marks(out)[4] == (ROWS[4], "bad"), marks(out)
    assert "Input rejected" in out["lanes"][0]["said"], "an error is said on its row, in view"
    assert "The check did not pass:Your geometry can be meshed by this engine" in out["lanes"][4]["said"]
    assert out["count"] == "", "a run with no attempt events invented a count"


def test_a_cancelled_run_stops_its_open_row_and_its_live_line(live):
    out = run(live, f"""
      play([{START}{{type:'attempt', stage:'builder', n:1, of:3}},
            {{type:'meshing', stage:'builder', engine:'snappy', budget_s:600}}]);
      // the one caption: inside the running step of "Creating the mesh"
      const saying = () => !!document.querySelector('[data-row=build] .rs-live .rr-now')
        || !document.querySelector('[data-row=build] .rr-live').hidden;
      const live = saying();
      Stage.final({{pass:false, cancelled:true, attempts:1, text:''}});
      return {{...read(), live, liveAfter: saying(),
               barOpen: Stage.meshBar !== null}};""")
    assert out["live"], "the running row did not say what it was doing"
    assert (ROWS[3], "ended") in marks(out), marks(out)
    assert out["title"] == "Run cancelled" and "r-cancelled" in out["head"]
    assert not out["barOpen"] and not out["liveAfter"], "the live line kept going after the run ended"
    assert out["lanes"][4]["said"] == "Not reached."


def test_a_run_ends_once_however_many_polls_see_it_end(live):
    out = run(live, """
      play([{type:'stage', stage:'builder'}]);
      Stage.final({pass:false, attempts:1, text:'it failed'});
      Stage.final({pass:false, attempts:1, text:'it failed'});
      return {boxes: document.querySelectorAll('.proc').length,
              said: [...document.querySelectorAll('#cc .im.assistant .txt')].filter(t => t.textContent === 'it failed').length};""")
    assert out == {"boxes": 1, "said": 1}, out


def test_a_new_run_on_the_same_page_starts_clean(live):
    # The last run ended mid-mesh on its first attempt. The next run must start from attempt 1 with
    # its own four rows, and its rebuild must be set apart.
    out = run(live, """
      play([{type:'attempt', stage:'builder', n:1, of:3},
            {type:'meshing', stage:'builder', engine:'snappy', budget_s:600}]);
      Stage.mount();
      play([{type:'attempt', stage:'builder', n:1, of:3},
            {type:'meshing', stage:'builder', engine:'snappy', budget_s:600},
            {type:'meshed', stage:'builder', cells:10},
            {type:'attempt', stage:'builder', n:2, of:3}]);
      return {...read(), boxes: document.querySelectorAll('.proc').length};""")
    assert out["boxes"] == 1 and len(out["lanes"]) == len(ROWS)
    assert out["attempts"] == ["Attempt 2"] * 3, out["attempts"]


def test_a_re_review_says_it_started(live):
    # The re-review's message was drawn and then wiped by the stage the new run mounted.
    out = live.evaluate("""(async () => {
      const real = window.fetch;
      window.fetch = async (url) => String(url).includes('/dispute')
        ? new Response(JSON.stringify({job_id:'job-rerun', dispute_of:'job-a', flags:0}), {status:200})
        : new Response(JSON.stringify({detail:'not here'}), {status:404});
      try {
        const D = await import('/static/js/viewer/dispute.js');
        D.acceptMesh('job-a', ['layers']);
        const ta = document.getElementById('v-acc-note');
        ta.value = '17% coverage is fine for a pressure study';
        ta.dispatchEvent(new Event('input'));
        document.getElementById('v-acc-go').click();
        await new Promise(r => setTimeout(r, 300));
        return [...document.querySelectorAll('#cc .im.assistant .txt')].map(t => t.textContent);
      } finally { window.fetch = real; }
    })()""")
    assert any("the same mesh" in t for t in out), out


def test_a_delivered_mesh_whose_checks_all_passed_never_wears_a_cross_on_its_review(live):
    # owner, 2026-12-01: "Reviewing the mesh" showed a red X over "All 11 checks passed" - the reviewer had asked for
    # one more pass that was never run, and the mesh was delivered. That request is a quiet note under a tick.
    out = run(live, f"""
      play([{START}{attempt(1, built=True, verdict='FAIL')}]);
      Stage.final({{pass:true, reviewOutcome:'passed', attempts:1, text:''}});
      const orb = document.querySelector('.proc .proc-orb');
      return {{...read(), orb: orb.innerHTML}};""")
    assert marks(out) == [(ROWS[0], "skip"), (ROWS[1], "done"), (ROWS[2], "skip"),
                        (ROWS[3], "done"), (ROWS[4], "done")], marks(out)
    # the row opens on the run's own verdict in a word, said once (core/run_format.verdictWords), never a cross
    assert out["lanes"][4]["said"] == "PassedValid mesh: 1 of 1 check passed.", out["lanes"][4]["said"]
    assert out["title"] == "Mesh ready" and "r-pass" in out["head"]
    # a finished run wears a finished mark - the tick - never the turning ring standing still
    assert "end-ring" in out["orb"] and "sp-arm" not in out["orb"], out["orb"]


def test_a_failed_runs_header_wears_a_cross(live):
    out = run(live, f"""
      play([{START}{attempt(1, built=True, verdict='FAIL')}]);
      Stage.final({{pass:false, attempts:1, text:''}});
      return document.querySelector('.proc .proc-orb').innerHTML;""")
    assert "end-ring" in out and "M8.6 8.6" in out, out


def test_creating_the_mesh_lists_the_meshers_steps_each_with_its_own_time(live):
    # owner, 2026-12-01: "Creating the mesh" said only "Meshing on the cloud mesher..." for the whole build
    out = run(live, f"""
      const t0 = Date.now() - 3600 * 1000, at = (s) => new Date(t0 + s * 1000).toISOString();
      const step = (text, s, kind) => ({{type:'narrate', stage:'builder', kind: kind || 'fill', text, ts: at(s)}});
      play([{START}{{type:'attempt', stage:'builder', n:1, of:3, ts: at(0)}},
            {{type:'meshing', stage:'builder', engine:'bodyfit', budget_s:2400, ts: at(10)}},
            step('Meshing the wall', 10, 'refine'), step('Mending the wall', 40, 'refine'),
            {{type:'narrate', stage:'builder', kind:'fill', text:'Still mending the wall · 1 min', ts: at(70)}},
            step('Filling the core with cubes', 100),
            {{...step('Filling the core with cubes', 130), n: 1200000, of: 3900000, unit: 'cells'}}]);
      const steps = () => [...document.querySelectorAll('#tl .tl-node[data-row=build] .rr-steps li')].map(
        li => [li.className, li.querySelector('.rs-t').textContent, (li.querySelector('.rs-d') || {{}}).textContent || '']);
      const running = steps();
      const line = document.querySelector('#tl .tl-node[data-row=build] .rs-live').textContent;
      play([{{type:'meshed', stage:'builder', cells: 3488033, ts: at(250)}}]);
      return {{running, line, built: steps()}};""")
    # each of the five steps once (the wall and its mending are both the surface; a heartbeat or a moving count is no
    # new step), the one running marked, the rest timed
    assert out["running"] == [["done", "Meshing the surface", "1 min 30 s"], ["now", "Filling the volume", ""]],         out["running"]
    # the caption under the running step says what the mesher is doing, the count and its total
    assert re.match(r"^Filling the core with cubes · 1\.2M of about 3\.9M cells · ", out["line"]), out["line"]
    assert out["built"][-1] == ["done", "Filling the volume", "2 min 30 s"], out["built"]
    assert "hex core" not in out["line"].lower()


def test_every_line_of_the_box_is_shown_once_when_its_rows_are_opened(live):
    # dev-areen job 735f7acb (4 Dec, a shell run): opened, "Creating the mesh" listed its steps a second time (dimmed)
    # with the builder's "Mesh built" under "Mesh built: 1,344 cells.", and "Designing the mesh" its own name
    out = run(live, f"""
      play([{START}{{type:'attempt', stage:'builder', n:1, of:3}},
            {{type:'stage', stage:'builder'}},
            {{type:'note', stage:'builder', text:'Designing the mesh', tone:'info'}},
            {{type:'narrate', stage:'builder', kind:'measure', text:'Measuring your part'}},
            {{type:'narrate', stage:'builder', kind:'say', text:'From your notes: global element size 4 mm.'}},
            {{type:'narrate', stage:'builder', kind:'machine', text:'Meshing on the standard machine'}},
            {{type:'meshing', stage:'builder', engine:'gmsh', budget_s:2400}},
            {{type:'narrate', stage:'builder', kind:'machine', text:'Getting the mesher ready'}},
            {{type:'narrate', stage:'builder', kind:'measure', text:'Making the mid-surface'}},
            {{type:'narrate', stage:'builder', kind:'refine', text:'Meshing the faces', n:0, of:5, unit:'faces'}},
            {{type:'note', stage:'builder', text:'Mesh built', tone:'info'}},
            {{type:'stage', stage:'executor'}},
            {{type:'meshed', stage:'executor', cells:1344, unit:'shell elements'}}]);
      document.querySelectorAll('#tl .tl-name').forEach(n => n.click());
      const row = (k) => document.querySelector(`#tl .tl-node[data-row=${{k}}]`);
      const lines = (k) => [...row(k).querySelectorAll('.rr-said li, .rr-said p, .rr-said .rs-t')]
        .filter(e => getComputedStyle(e).display !== 'none' && !e.querySelector('.rs-t'))
        .map(e => e.textContent.trim()).filter(Boolean);
      return {{build: lines('build'), design: lines('design'),
               designFolded: [...row('design').querySelectorAll('.tl-inner .e-info')].map(e => e.textContent.trim()),
               folded: [...row('build').querySelectorAll('.tl-inner .e-info')].map(e => e.textContent)}};""")
    # in view: the five steps' names as far as the build went, then what was built - each once
    build = out["build"]
    assert build == ["Getting the machine ready", "Meshing the surface", "Mesh built: 1,344 shell elements."], build
    # opened: the mesher's own words for those steps, each once, never the steps a second time
    folded = out["folded"]
    assert len(folded) == len(set(folded)) and not set(folded) & set(build), folded
    assert "Making the mid-surface" in folded and "Meshing the faces" in folded, folded
    design = out["design"]
    assert "Designing the mesh" not in design, design
    assert (design + out["designFolded"]).count("Measuring your part") == 1, (design, out["designFolded"])


def test_a_meshed_count_never_takes_a_steps_noun(live):
    # a step counted faces; the mesh is not "1,344 faces" - with no word on the event it is cells
    out = run(live, f"""
      play([{START}{{type:'meshing', stage:'builder', engine:'gmsh', budget_s:2400}},
            {{type:'narrate', stage:'builder', kind:'refine', text:'Meshing the faces', n:3, of:5, unit:'faces'}},
            {{type:'meshed', stage:'builder', cells:1344}}]);
      return read();""")
    assert out["lanes"][3]["said"].endswith("Mesh built: 1,344 cells."), out["lanes"][3]["said"]
