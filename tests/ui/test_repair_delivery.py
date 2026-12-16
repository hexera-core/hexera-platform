# Responsibility: Verify a run that earned no result surface still hands over every deliverable it
#                 produced - the repaired CAD, and a mesh that was built but never passed a gate.
from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui

#: What the API returns for a run whose repair succeeded and whose mesh then failed. This is the
#: real shape: `terminalResult` maps every artifact row into `files`, so the repaired STEP and the
#: report are already on the page by the time the result card is drawn.
_REPAIRED_BUT_UNMESHED = """{
  pass:false, attempts:3, files:[
    {type:'repair_report', label:'Repair report', size:2048, url:'/d/report'},
    {type:'repaired_cad',  label:'Repaired geometry', size:29208, url:'/d/repaired'}]}"""


def test_repair_deliverables_are_picked_out_of_whatever_the_run_delivered(live):
    out = live.evaluate("""(async () => {
      const { repairDeliverables } = await import('/static/js/render/repair.js');
      return {
        // THE REPAIRED FILE LEADS. A customer whose CAD was fixed wants the geometry first and
        // the explanation second.
        both: repairDeliverables([
          {type:'repair_report', label:'r'}, {type:'repaired_cad', label:'c'}]).map(f => f.type),
        // A mesh run that repaired nothing has no repair panel to draw.
        meshOnly: repairDeliverables([{type:'mesh_bundle'}, {type:'video'}]).map(f => f.type),
        // Evidence with no geometry is still worth handing over: it explains what was found.
        reportOnly: repairDeliverables([{type:'repair_report'}]).map(f => f.type),
        empty: repairDeliverables([]).map(f => f.type),
        missing: repairDeliverables(null).map(f => f.type),
      };
    })()""")

    assert out["both"] == ["repaired_cad", "repair_report"], \
        f"the repaired geometry did not lead the panel: {out['both']}"
    assert out["meshOnly"] == [], "a run that repaired nothing offered a repair download"
    assert out["reportOnly"] == ["repair_report"]
    assert out["empty"] == [] and out["missing"] == []


def test_a_failed_run_that_repaired_the_geometry_still_offers_it(live):
    # THE REGRESSION THIS PINS. The whole deliverables panel used to be opened only when a mesh
    # was shown, so a run whose repair SUCCEEDED and whose mesh then failed told the customer
    # "Run ended - failed" and silently withheld the file we had already produced for them.
    out = live.evaluate("""(async () => {
      const { openRepairPanel } = await import('/static/js/render/repair.js');
      const anchor = document.createElement('div');
      document.body.appendChild(anchor);
      const drawn = openRepairPanel('job-1', anchor, __DATA__);
      const panel = document.getElementById('repair-job-1');
      const links = [...panel.querySelectorAll('a[download]')].map(
        a => ({href: a.getAttribute('href'), text: a.textContent.trim()}));
      // Asked twice - a re-render, a reconnect - it must not stack two panels on the page.
      openRepairPanel('job-1', anchor, __DATA__);
      const count = document.querySelectorAll('#repair-job-1').length;
      const text = panel.textContent;
      anchor.remove();
      return {drawn: !!drawn, links, count, text};
    })()""".replace("__DATA__", _REPAIRED_BUT_UNMESHED))

    assert out["drawn"] is True and out["count"] == 1, \
        f"the panel was drawn {out['count']} times"
    assert [link["href"] for link in out["links"]] == ["/d/repaired", "/d/report"], \
        f"the downloads are wrong or out of order: {out['links']}"
    # It must name what happened in the customer's terms. "Run ended - failed" is the mesh's
    # verdict; this panel is the only place the repair is mentioned at all.
    assert "repair" in out["text"].lower(), f"the panel never mentions the repair: {out['text']}"


def test_a_run_that_delivered_nothing_at_all_draws_no_panel(live):
    """An EMPTY panel is still a defect: a run that handed over nothing says so in its message.

    This row used to pass a delivered `mesh_bundle` and demand that nothing be drawn, which is the
    same withholding as the one above with the classes swapped - and it is what job 79e1a3e4 was
    served. A run holding only a mesh now draws the panel (the row below), so what is left to pin
    here is the real empty case: a record with no deliverables in it.
    """
    out = live.evaluate("""(async () => {
      const { openRepairPanel } = await import('/static/js/render/repair.js');
      const anchor = document.createElement('div');
      document.body.appendChild(anchor);
      const drawn = openRepairPanel('job-2', anchor,
        {pass:false, files:[{type:'video', url:'/d/clip'}]});
      const found = document.querySelectorAll('#repair-job-2').length;
      anchor.remove();
      return {drawn: !!drawn, found};
    })()""")

    assert out["drawn"] is False and out["found"] == 0, \
        "a failed run that delivered nothing drew an empty panel"


def test_a_failed_run_that_delivered_only_a_mesh_still_hands_it_over(live):
    """THE SECOND SHAPE OF JOB 79e1a3e4's DEFECT: no repair file, so no panel, so no mesh either.

    The panel used to open only when a repair row was present, so a failed run that delivered a
    mesh and nothing else handed the customer NOTHING while its message said the deliverables were
    ready to download. The solver case leads, as it does in the viewer.
    """
    out = live.evaluate("""(async () => {
      const { openRepairPanel, storedMeshDeliverables } = await import('/static/js/render/repair.js');
      const anchor = document.createElement('div');
      document.body.appendChild(anchor);
      const drawn = openRepairPanel('job-3', anchor, {pass:false, files:[
        {type:'mesh', label:'Surface preview (.msh)', size:135431755, url:'/d/mesh'},
        {type:'mesh_bundle', label:'OpenFOAM case (.tar.gz)', size:23109692670, url:'/d/bundle'}]});
      const panel = document.getElementById('repair-job-3');
      const links = [...panel.querySelectorAll('a[download]')].map((a) => a.getAttribute('href'));
      const text = panel.textContent;
      anchor.remove();
      return {drawn: !!drawn, links, text,
              order: storedMeshDeliverables([{type:'mesh'}, {type:'mesh_bundle'}]).map((f) => f.type)};
    })()""")

    assert out["drawn"] is True, "a failed run that delivered a mesh handed over nothing"
    assert out["links"] == ["/d/bundle", "/d/mesh"], \
        f"the solver case did not lead the mesh downloads: {out['links']}"
    assert out["order"] == ["mesh_bundle", "mesh"]
    # and it must not dress the file as a result: no verdict reached it.
    assert "no verdict" in out["text"], out["text"]
