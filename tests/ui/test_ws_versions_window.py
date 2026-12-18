# Responsibility: Verify the version screens (package 08) in a real browser: the Versions window groups by name and
# marks the newest Latest, shows a family set as its coarse / medium / fine table, says the diff exactly as the
# VersionDiff record has it, downloads the bundle, and asks before Delete; the version card's Proceed sends the version
# as context and folds to "✓ Saved" once the record has it; the family card draws its table.
# Boundaries: the shipped page and modules; only the registry seam and the workspace API are stood in for (the harness
# in test_ws_studies_flow). Asserts what the page holds, never pixels.
from __future__ import annotations

import json

import pytest
from test_ws_studies_flow import setup, shot

pytestmark = pytest.mark.ui

H = 3600 * 1000
VERSIONS = [
    {"id": "v_9c", "name": "Wing", "number": "1.2", "latest": True, "build": 14, "follows": "v_77",
     "note": "Study best: base 4 mm, growth 1.2.", "key_numbers": {"cells": 3400000, "worst_shape": 0.23},
     "bundle": {"files": ["Fluent .msh", "Mesh report", "Settings", "6 pictures"], "bytes": 212000000},
     "family": None, "created_by": "Areen", "age_h": 1},
    {"id": "v_77", "name": "Wing", "number": "1.1", "latest": False, "build": 8, "follows": "v_50",
     "note": "Base 5 mm.", "key_numbers": {"cells": 4200000, "worst_shape": 0.2},
     "bundle": {"files": ["Fluent .msh"], "bytes": 180000000}, "family": None, "created_by": "Areen", "age_h": 48},
    {"id": "v_50", "name": "Wing", "number": "1.0", "latest": False, "build": 3, "follows": None,
     "note": "", "key_numbers": {"cells": 5000000}, "bundle": {"files": ["Fluent .msh"], "bytes": 160000000},
     "family": None, "created_by": "Areen", "age_h": 120},
    {"id": "v_b1", "name": "Bracket", "number": "1.0", "latest": True, "build": 2, "follows": None,
     "note": "", "key_numbers": {"cells": 120000}, "bundle": {"files": ["Abaqus .inp"], "bytes": 9000000},
     "family": None, "created_by": "Areen", "age_h": 170},
    {"id": "v_fc", "name": "Wing", "number": "1.0", "latest": False, "build": 20, "follows": None, "note": "",
     "key_numbers": {"cells": 1100000, "h_mm": 6.1, "worst_shape": 0.22}, "bundle": {"files": [], "bytes": 0},
     "family": {"role": "coarse", "set": "Wing family v1"}, "created_by": "Areen", "age_h": 0.5},
    {"id": "v_fm", "name": "Wing", "number": "1.0", "latest": False, "build": 21, "follows": None, "note": "",
     "key_numbers": {"cells": 2500000, "h_mm": 4.7, "worst_shape": 0.21}, "bundle": {"files": [], "bytes": 0},
     "family": {"role": "medium", "set": "Wing family v1"}, "created_by": "Areen", "age_h": 0.5},
    {"id": "v_ff", "name": "Wing", "number": "1.0", "latest": False, "build": 22, "follows": None, "note": "",
     "key_numbers": {"cells": 5600000, "h_mm": 3.6, "worst_shape": 0.19}, "bundle": {"files": [], "bytes": 0},
     "family": {"role": "fine", "set": "Wing family v1"}, "created_by": "Areen", "age_h": 0.5},
]
# the contract's VersionDiff example (8.5), plus the numbers row the sketch shows
DIFF = {"from": "1.1", "to": "1.2",
        "settings": [{"field": "base_size_mm", "old": 5.0, "new": 4.0}, {"field": "growth", "old": 1.25, "new": 1.2}],
        "numbers": [{"field": "cells", "old": 4200000, "new": 3400000}]}


def _load(live, versions=None):
    setup(live)
    live.evaluate(f"""(() => {{
      const now = Date.now();
      window.__T.versions = {{ versions: {json.dumps(versions if versions is not None else VERSIONS)}.map(v => {{
        const {{ age_h, ...rest }} = v; return {{ ...rest, created_at: new Date(now - age_h * {H}).toISOString() }}; }}) }};
      window.__T.diffs = {{ 'v_9c<v_77': {json.dumps(DIFF)} }};
      return true; }})()""")


def _open(live, args="{}"):
    live.evaluate(f"(async () => {{ window.__T.reg.openWindow('versions', {args}); "
                  "for (let i = 0; i < 4; i++) await window.__T.settle(); return true; })()")


WIN = "document.querySelector('.t-win-versions')"


def test_the_list_groups_by_name_with_the_newest_latest_and_a_family_table(live):
    _load(live)
    _open(live)
    got = live.evaluate(f"""(() => ({{
      groups: [...{WIN}.querySelectorAll('.ws-vgroup')].map(g => g.querySelector('.ws-vgroup-h').innerText.replace(/\\s+/g, ' ').trim()),
      wing: [...{WIN}.querySelectorAll('.ws-vgroup')][1].querySelector('.ws-vlist').innerText.split('\\n').map(s => s.trim()).filter(Boolean),
      family: [...{WIN}.querySelectorAll('.ws-famtable tr')].map(r => [...r.children].map(c => c.textContent)),
      selected: {WIN}.querySelector('.ws-vtitle').innerText.replace(/\\s+/g, ' ').trim(),
    }}))()""")
    # newest group first: the family set (30 min), then Wing (1 h), then Bracket
    assert got["groups"] == ["Wing family v1 3", "Wing 3", "Bracket 1"], got
    assert got["wing"] == ["v1.2", "LATEST", "1 h", "v1.1", "2 d", "v1.0", "5 d"], got
    assert got["family"] == [["Mesh", "Cells", "h (mm)", "Worst shape"], ["Coarse", "1.1 M", "6.1", "0.22"],
                             ["Medium", "2.5 M", "4.7", "0.21"], ["Fine", "5.6 M", "3.6", "0.19"]], got
    # the first version shown is the newest group's latest, else its first member
    assert got["selected"] == "Wing v1.0 Coarse", got


def test_the_diff_says_exactly_the_record(live):
    _load(live)
    _open(live, "{version: 'v_9c'}")
    got = live.evaluate(f"""(() => ({{
      title: {WIN}.querySelector('.ws-vtitle').innerText.replace(/\\s+/g, ' ').trim(),
      by: {WIN}.querySelector('.ws-vby').textContent,
      facts: {WIN}.querySelector('.ws-vfacts').innerText.replace(/\\s+/g, ' ').trim(),
      from: {WIN}.querySelector('.ws-vfrom .ws-vpick-l').textContent,
      native: !!{WIN}.querySelector('select'),
      rows: [...{WIN}.querySelectorAll('.ws-vdrow')].map(r => r.innerText.replace(/\\s+/g, ' ').trim()),
      dl: {WIN}.querySelector('.ws-vdl').textContent,
      calls: window.__T.calls.filter(c => c[0] === 'versionDiff'),
    }}))()""")
    assert got["title"] == "Wing v1.2 LATEST", got
    assert got["by"] == "From build #14 · Areen · 1 h ago", got
    assert got["facts"] == ("Key numbers Cells 3.4 M · Worst shape 0.23 "
                            "Bundle Fluent .msh · Mesh report · Settings · 6 pictures"), got
    assert got["from"] == "v1.1" and got["calls"] == [["versionDiff", "v_9c", "v_77"]], got
    assert got["native"] is False, "no native browser select in the window"
    assert got["rows"] == ["Base size 5 mm → 4 mm", "Growth 1.25 → 1.2", "Cells 4.2 M → 3.4 M"], got
    assert got["dl"] == "Download bundle · 212 MB", got
    for w in (1280, 1440, 1920, 2560):
        shot(live, "versions_window", w)


def test_changes_from_is_the_apps_own_drop_down(live):
    _load(live)
    _open(live, "{version: 'v_9c'}")
    got = live.evaluate(f"""(async () => {{
      const T = window.__T, root = {WIN}.querySelector('.ws-vfrom'), btn = root.querySelector('.ws-vpick-b');
      const list = root.querySelector('.ws-vpick-p');
      btn.click(); await T.settle();
      const open = {{ hidden: list.hidden, expanded: btn.getAttribute('aria-expanded'),
                     items: [...list.querySelectorAll('.ws-vpick-i')].map(b => b.textContent + (b.getAttribute('aria-selected') === 'true' ? '*' : '')),
                     focus: document.activeElement && document.activeElement.textContent }};
      root.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'ArrowDown', bubbles: true }}));
      document.activeElement.click(); await T.settle(); await T.settle();
      const picked = {{ label: root.querySelector('.ws-vpick-l').textContent, hidden: list.hidden,
                       calls: T.calls.filter(c => c[0] === 'versionDiff').map(c => c[2]) }};
      btn.click(); await T.settle();
      document.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Escape', bubbles: true }}));
      root.dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Escape', bubbles: true }})); await T.settle();
      const esc = list.hidden;
      btn.click(); await T.settle();
      document.body.dispatchEvent(new PointerEvent('pointerdown', {{ bubbles: true }})); await T.settle();
      return {{ open, picked, esc, outside: list.hidden }};
    }})()""")
    assert got["open"] == {"hidden": False, "expanded": "true", "items": ["v1.1*", "v1.0"], "focus": "v1.1"}, got
    assert got["picked"] == {"label": "v1.0", "hidden": True, "calls": ["v_77", "v_50"]}, got
    assert got["esc"] is True and got["outside"] is True, got


def test_download_asks_for_a_fresh_link(live):
    _load(live)
    _open(live, "{version: 'v_9c'}")
    got = live.evaluate(f"""(async () => {{
      {WIN}.querySelector('.ws-vdl').click();
      await window.__T.settle();
      const ok = window.__T.downloads.slice();
      window.__T.bundle = null;
      {WIN}.querySelector('.ws-vdl').click();
      await window.__T.settle();
      return {{ ok, msg: {WIN}.querySelector('.ws-vmsg').textContent }};
    }})()""")
    assert got["ok"] == ["/b/v_9c"], got
    assert got["msg"] == "The download link could not be made just now. Try again.", got


def test_delete_asks_first_and_the_version_leaves_the_list(live):
    _load(live)
    _open(live, "{version: 'v_77'}")
    got = live.evaluate(f"""(async () => {{
      const T = window.__T, W = {WIN};
      W.querySelector('.ws-vdel').click(); await T.settle();
      const asked = {{ shown: !W.querySelector('.ws-vconfirm').hidden,
        words: W.querySelector('.ws-vconfirm span').textContent,
        called: T.calls.some(c => c[0] === 'deleteVersion') }};
      W.querySelector('.ws-vdel-no').click(); await T.settle();
      const kept = W.querySelector('.ws-vconfirm').hidden && !W.querySelector('.ws-vactions').hidden;
      W.querySelector('.ws-vdel').click(); await T.settle();
      T.versions = {{ versions: T.versions.versions.filter(v => v.id !== 'v_77') }};
      W.querySelector('.ws-vdel-yes').click();
      for (let i = 0; i < 4; i++) await T.settle();
      return {{ asked, kept, calls: T.calls.filter(c => c[0] === 'deleteVersion'),
        wing: [...W.querySelectorAll('.ws-vgroup')][1].querySelector('.ws-vlist').innerText.split('\\n').map(s => s.trim()).filter(Boolean) }};
    }})()""")
    assert got["asked"] == {"shown": True, "words": "Delete Wing v1.1? Build #8 stays.", "called": False}, got
    assert got["kept"] is True, got
    assert got["calls"] == [["deleteVersion", "v_77"]], got
    assert got["wing"] == ["v1.2", "LATEST", "1 h", "v1.0", "5 d"], got


def test_the_window_buttons_mount_alone_still_fills_both_windows(live):
    # B1's window bar mounts a window without calling show(); only openWindow and tick changes call show
    _load(live)
    got = live.evaluate("""(async () => {
      const T = window.__T, out = {};
      for (const id of ['versions', 'study']) {
        const el = document.createElement('div');
        document.querySelector('.t-work').appendChild(el);
        T.windows[id].mount(el, {});
        for (let i = 0; i < 4; i++) await T.settle();
        out[id] = el.innerText.replace(/\\s+/g, ' ').trim();
        el.remove();
      }
      return out;
    })()""")
    assert got["versions"].startswith("Wing family v1 3"), got
    assert "Download bundle" in got["versions"], got
    assert got["study"].startswith("No study yet."), got


def test_empty_and_error_states(live):
    _load(live, versions=[])
    _open(live)
    empty = live.evaluate(f"{WIN}.innerText.replace(/\\s+/g, ' ').trim()")
    assert empty == ('No versions yet. When a build is the one to hand off, ask Opus in the chat, '
                     'for example "save #8 as the wing mesh".'), empty
    live.evaluate("(async () => { window.__T.versions = null; window.__T.reg.openWindow('versions', {}); "
                  "for (let i = 0; i < 4; i++) await window.__T.settle(); return true; })()")
    err = live.evaluate(f"{WIN}.innerText.replace(/\\s+/g, ' ').trim()")
    assert err == "Versions could not be read just now. Try again", err


def test_the_version_card_proceeds_with_the_version_and_folds_once_saved(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T;
      const card = { kind: 'version', ref: 'v_9c', title: 'Save as version?', buttons: ['proceed'], more: 0, rows: [
        ['Name', 'Wing'], ['Version', 'v1.2 (follows v1.1)'], ['From', 'Build #8'],
        ['Note', 'Base 4 mm, growth 1.2; 12 % fewer cells'], ['Bundle', 'Fluent mesh · report · settings · 6 pictures'],
        ['Key numbers', 'Cells 3.7 M · worst shape 0.20']] };
      T.drawCard(card); await T.settle();
      const rows = [...document.querySelectorAll('.ws-version-card .ws-row')].map(r => r.innerText.replace(/\\s+/g, ' ').trim());
      document.querySelector('.ws-version-card .ws-proceed').click(); await T.settle();
      const saving = document.querySelector('.ws-version-card .sv-card-state').textContent;
      T.savedVersions = { v_9c: { id: 'v_9c', name: 'Wing', number: '1.2' } };
      T.idle(); await T.settle();
      const state = document.querySelector('.ws-version-card .sv-card-state').innerText.replace(/\\s+/g, ' ').trim();
      document.querySelector('.ws-version-card .ws-open-versions').click(); await T.settle();
      return { rows, sent: T.sent, saving, state, opened: T.opened[0],
               folded: document.querySelector('.ws-version-card').classList.contains('ws-folded') };
    })()""")
    assert got["rows"][0] == "Name Wing" and len(got["rows"]) == 6, got
    assert got["sent"] == [{"text": "Proceed", "context": {"version": "v_9c"}}], got
    assert got["saving"] == "Saving…", got
    assert got["state"] == "✓ Saved Wing v1.2 · Open in Versions" and got["folded"] is True, got
    assert got["opened"] == ["versions", {"version": "v_9c"}], got


def test_the_family_card_draws_its_table_and_proceeds_with_the_study(live):
    setup(live)
    got = live.evaluate("""(async () => {
      const T = window.__T;
      T.drawCard({ kind: 'family', ref: 'st_fam', title: 'Mesh family · Wing', buttons: ['proceed'], more: 0, rows: [
        ['Mesh', 'Cells', 'h (mm)', 'Worst shape'], ['Coarse', '1.1 M', '6.1', '0.22'], ['Medium', '2.5 M', '4.7', '0.21'],
        ['Fine', '5.6 M', '3.6', '0.19'], ['Ratio', '1.30 · 1.30', '', '']] });
      for (let i = 0; i < 3; i++) await T.settle();
      const table = [...document.querySelectorAll('.ws-family-card tr')].map(r => [...r.children].map(c => c.textContent));
      document.querySelector('.ws-family-card .ws-proceed').click(); await T.settle();
      T.push({ status: 'study', study: { id: 'st_fam', kind: 'family', name: 'Wing family', status: 'running', rounds: [] } });
      await T.settle();
      return { table, sent: T.sent, state: document.querySelector('.ws-family-card .sv-card-state').innerText.replace(/\\s+/g, ' ').trim() };
    })()""")
    assert got["table"][0] == ["Mesh", "Cells", "h (mm)", "Worst shape"] and got["table"][3] == ["Fine", "5.6 M", "3.6", "0.19"], got
    assert got["sent"] == [{"text": "Proceed", "context": {"study": "st_fam"}}], got
    assert got["state"] == "✓ Started · Show the study", got
    for w in (1280, 1440, 1920, 2560):
        shot(live, "version_family_cards", w)
