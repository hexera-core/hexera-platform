# Responsibility: Verify RESULT-7 in a real browser - "Check against" on the result panel re-lists the quality rows on a solver's own default limits (true counts from the worker, each a jump to its elements), says in one line that the verdict is unchanged, starts on the solver the user's notes named, and the Report then downloads with that solver's table.
# Boundaries: the surfaces are the worker's own (a 1,944-hexahedra model through engines/solid_shape and render/solver_checks; the three-hex flow row through render/face_quality); only the network is stood in for. One screenshot when FEATURE_SHOTS names a folder.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_result_panel import _open
from test_worst_elements import _clear_of_card, _model, _past, _shot

pytestmark = pytest.mark.ui


def _panel(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const v = document.getElementById('viewer-{job}');
      const sel = v.querySelector('.rp-checksel'), d = v.querySelector('.rp-notes');
      return {{options: sel ? [...sel.options].map(o => [o.value, o.textContent]) : null, value: sel ? sel.value : null,
               note: (v.querySelector('.rp-checknote') || {{}}).textContent || '',
               groups: d ? [...d.querySelectorAll('.rp-gh')].map(x => x.textContent) : [],
               rows: d ? [...d.querySelectorAll('.rp-kind')].map(k => ({{tag: k.tagName, key: k.dataset.row || '',
                 title: (k.querySelector('b') || {{}}).textContent || '', cnt: (k.querySelector('.rp-cnt') || {{}}).textContent || '',
                 measured: (k.querySelector('.rp-c') || {{}}).textContent || ''}})) : [],
               verdict: (v.querySelector('.rp-verdict') || {{}}).textContent || ''}}; }})()""")


def _choose(live, job: str, value: str) -> None:
    live.evaluate(f"""(() => {{ const s = document.querySelector('#viewer-{job} .rp-checksel'); s.value = '{value}';
      s.dispatchEvent(new Event('change')); }})()""")


def test_a_model_is_rechecked_on_nastrans_limits_with_true_counts_and_jumps(live):
    surf, _by = _model(False)                  # 1,944 hexahedra, two corners lifted; checks attached as on the worker
    by = {s["key"]: {c["key"]: c for c in s["checks"]} for s in surf["quality_fields"]["solver_checks"]["solvers"]}
    warp = by["nastran"]["hex:warp_cos:<0.707"]
    assert warp["past"] > 0 and warp["of"] == 1944 and len(warp["places"]["worst"]) == warp["past"]
    job = "ca-hex"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    before = _panel(live, job)
    assert before["options"] == [["", "Hexera limits"], ["nastran", "Nastran"], ["abaqus", "Abaqus"]], before
    assert before["value"] == "" and before["note"] == "", before
    _choose(live, job, "nastran")
    on = _panel(live, job)
    # the rows are Nastran's: its checks past their limit, each with its true count; the verdict is untouched
    assert on["note"] == "The result stays judged on the run's own limits." and on["verdict"] == before["verdict"], on
    assert "Past Nastran's limits" in on["groups"], on
    row = next(r for r in on["rows"] if r["key"] == "check:nastran:hex:warp_cos:<0.707")
    assert row["tag"] == "BUTTON" and row["cnt"] == f"{warp['past']:,} hexahedra past Nastran's limit", on
    # the measured value with the limit beside it
    assert row["measured"].endswith(" · limit at least 0.707") and float(row["measured"].split(" ")[0]) == pytest.approx(
        warp["worst"], abs=1e-3), on
    assert row["title"].startswith("Face warp (cosine between corner normals), hexahedra"), on
    met = [r for r in on["rows"] if r["key"] == ""]
    assert met and met[-1]["title"].startswith("The other "), on
    live.evaluate(f"document.querySelector('#viewer-{job} .rp-past[data-row=\"check:nastran:hex:warp_cos:<0.707\"]').click()")
    live.wait_for(f"!window._vdbg['{job}:heat'].flying()", timeout=10, what="the glide to land")
    sel = live.evaluate(f"window._vdbg['{job}:heat'].selection()")
    assert sel["points"] == warp["past"] and sel["words"] == row["cnt"], sel
    _clear_of_card(live, job)
    _shot(live, "featureA_check_against_nastran.png")
    # back to our limits: the run's own rows again, nothing chosen
    _choose(live, job, "")
    back = _panel(live, job)
    assert back["note"] == "" and "Past a limit" in back["groups"], back
    assert live.evaluate(f"window._vdbg['{job}:heat'].selection()") is None
    assert_clean(live, "check against a solver")


def test_a_clean_pass_with_no_notes_still_offers_check_against(live):
    """Dev 13 Dec (chamfer block, 1,924 hexahedra, "Passed", no notes): the counts were in the payload but the lists
    block hid itself for having no Notes, and "Check against" with it. A clean mesh can still be checked against a
    solver: the choice shows, and choosing one lists its checks as met."""
    surf, _by = _model(False)
    surf["fea"]["check"]["rows"] = [r for r in surf["fea"]["check"]["rows"] if r.get("ok") is not False]
    surf["fea"]["hot_spots"] = []
    job = "ca-clean"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": []})
    assert live.evaluate(f"document.querySelector('#viewer-{job} .rp-notes')") is None   # nothing to note
    seen = live.evaluate(f"""(() => {{ const s = document.querySelector('#viewer-{job} .rp-checksel');
      return s ? s.getBoundingClientRect().height > 0 && getComputedStyle(s.closest('.v-dl')).display !== 'none'
               : null; }})()""")
    assert seen is True, seen
    _choose(live, job, "abaqus")
    on = _panel(live, job)
    assert on["note"] == "The result stays judged on the run's own limits." and on["groups"], on
    assert_clean(live, "check against on a clean pass")


def test_the_notes_naming_a_solver_start_there_and_the_report_carries_its_table(live, tmp_path):
    surf = _past(tmp_path)                    # one internal face at 68.2 degrees: past the run's 65, within checkMesh's 70
    files = [{"type": "signoff_report", "id": "a1", "url": "/x/signoff.html", "name": "signoff.html", "size": 10}]
    job = "ca-cfd"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": files, "notes": [],
                            "withNotes": ["From your notes: we solve it in OpenFOAM"]})
    p = _panel(live, job)
    assert p["options"] == [["", "Hexera limits"], ["openfoam", "OpenFOAM checkMesh"]] and p["value"] == "openfoam", p
    # checkMesh's 70 degrees: the face at 68.2 is within it (the run's 65 counted it); its skewness bar of 4 holds the
    # boundary faces too, where the run's own bar is 20
    keys = [r["key"] for r in p["rows"] if r["tag"] == "BUTTON"]
    assert keys == ["check:openfoam:face:skewness:>4"], p
    assert p["rows"][-1]["title"] == "The other 2 OpenFOAM checkMesh checks we measure are met", p
    # the Report asks the API for the page with checkMesh's table
    live.evaluate("""(() => { window.__asked = []; const of = window.fetch;
      window.fetch = (u, o) => { if (String(u).includes('signoff.html?check=')) { window.__asked.push(String(u));
        return Promise.resolve(new Response('<html></html>', {status: 200})); } return of(u, o); };
      URL.createObjectURL = () => 'blob:x'; })()""")
    live.evaluate(f"document.querySelector('#viewer-{job} .rp-signoff').click()")
    live.wait_for("window.__asked.length === 1", timeout=5, what="the report request")
    assert live.evaluate("window.__asked[0]") == f"/api/v1/simulation/{job}/signoff.html?check=openfoam"
    _choose(live, job, "")
    q = _panel(live, job)
    assert any(r["cnt"] == "1 face past the limit" for r in q["rows"]), q
