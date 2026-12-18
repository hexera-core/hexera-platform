# Responsibility: The viewer's colour key reads the panel's own numbers for every Colour by field (Areen, dev, 18 Dec: an
#                 "angle between faces" key read -14.7 deg at its top beside a spread drawn 5-70 deg): its two ends are
#                 the ends the spread under the card draws, its limit the spread's limit, never a padded scale, and
#                 nothing the measure cannot be (no negative angle or Jacobian).
# Boundaries: the shipped viewer with the backend's own payloads for a flow mesh and an FEA solid; only the network is
#             stood in for. Only the key is checked here: how faces are painted is test_heatmap's.
from __future__ import annotations

import pytest
from conftest import assert_clean
from test_heatmap import _fea_solid_payload, _open, _payload

pytestmark = pytest.mark.ui

READ = """(() => {
  const h = window._vdbg['__JOB__:heat'], out = {};
  for (const m of h.metrics) {
    h.set(m);
    const key = document.querySelector('#viewer-__JOB__ .v-key');
    const ticks = key ? [...key.querySelectorAll('.ticks > span')].map((s) => ({t: s.textContent, lim: s.classList.contains('lim'),
      at: parseFloat(s.style.bottom)})) : [];
    const axis = [...document.querySelectorAll('#viewer-__JOB__ .rc-axis span')].map((s) => s.textContent);
    out[m] = {ticks, axis, tick: !!(key && key.querySelector('.bar > i'))};
  }
  h.set(null);
  return out;
})()"""


def _num(t: str) -> float:
    return float(t.replace("limit", "").replace("ideal", "").replace("°", "").replace("mm", "").strip())


def _check(got: dict, *, fields: list[str]) -> None:
    assert sorted(got) == sorted(fields), got
    for m, g in got.items():
        ends = [t for t in g["ticks"] if not t["lim"]]
        lims = [t for t in g["ticks"] if t["lim"]]
        assert ends, (m, g)
        if m == "size":
            # the size of each face: no limit, the mesh's own range
            assert not lims and not g["tick"], (m, g)
            continue
        assert g["axis"], (m, "no spread under the card", g)
        lo_t, lim_t, hi_t = g["axis"]
        spread = {_num(lo_t), _num(hi_t)}
        if not lims:
            # a limit far above the whole mesh (aspect ratio's 1000 on a flow mesh): the colours span the mesh's own
            # range, so the key is that range, inside the spread's, with no limit drawn on it
            assert not g["tick"] and _num(lim_t) > max(_num(e["t"]) for e in ends), (m, g)
            assert all(min(spread) <= _num(e["t"]) <= max(spread) for e in ends), (m, g)
            continue
        # each end the key shows is one of the spread's two ends, in the same words; the limit the spread's limit
        for e in ends:
            assert _num(e["t"]) in spread, (m, e, g["axis"])
            assert e["t"] in (lo_t, hi_t.replace(" ideal", "")), (m, e, g["axis"])
        assert len(lims) == 1 and lims[0]["t"] == lim_t.replace("limit ", ""), (m, g)
        assert g["tick"] and 0 <= lims[0]["at"] <= 100, (m, g)
        # nothing the measure cannot be
        if m in ("min_dihedral", "scaled_jacobian", "aspect_ratio", "non_ortho", "skewness"):
            assert all(_num(t["t"]) >= 0 for t in g["ticks"]), (m, g)


def test_the_key_reads_the_spreads_own_ends_on_a_flow_mesh(live, tmp_path):
    _open(live, _payload(tmp_path), "key-cfd")
    got = live.evaluate(READ.replace("__JOB__", "key-cfd"))
    _check(got, fields=["non_ortho", "skewness", "aspect_ratio", "size"])
    assert_clean(live, "the key on a flow mesh")


def test_the_key_reads_the_spreads_own_ends_on_an_fea_solid(live):
    _open(live, _fea_solid_payload(), "key-fea")
    got = live.evaluate(READ.replace("__JOB__", "key-fea"))
    _check(got, fields=["aspect_ratio", "scaled_jacobian", "min_dihedral", "size"])
    # the angle between faces can never read below zero, and its ends are real angles of the mesh
    ang = [_num(t["t"]) for t in got["min_dihedral"]["ticks"]]
    assert min(ang) >= 0 and max(ang) <= 180, got["min_dihedral"]
    assert_clean(live, "the key on an FEA solid")
