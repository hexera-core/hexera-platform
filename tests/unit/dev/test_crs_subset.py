"""CRS v5 fast loop: the bucket subsets, the honest-metric comparison and the runner's VM sizing. Hermetic: no gcloud,
no VM, no bucket - the comparison runs on rows written into tmp_path, the sizing on a quota dict."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

V4 = Path(__file__).resolve().parents[3] / "devtools/validation/v4_eval"
sys.path.insert(0, str(V4))
sys.path.insert(0, str(V4 / "snap"))
import crs_subset  # noqa: E402
import prep  # noqa: E402
import reprobe  # noqa: E402
import subset_compare  # noqa: E402

SUBSETS = V4 / "subsets"
CORPUS = V4.parent / "corpora/v4/provisional_v2"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError(f"a test reached a subprocess: {a!r}")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)


# ------------------------------------------------------------------------------------------------ the subsets

def _index() -> dict:
    return json.loads((SUBSETS / "index.json").read_text())["subsets"]


def test_every_subset_entry_is_the_provisional_entry_verbatim_and_loads_as_a_split():
    dev = {f["sha256"]: f for f in json.loads((CORPUS / "PROVISIONAL_dev_v2.json").read_text())["files"]}
    clean = {f["sha256"]: f for f in json.loads((CORPUS / "PROVISIONAL_clean_v2.json").read_text())["files"]}
    for name, v in _index().items():
        for role, pool in (("dev", dev), ("clean", clean)):
            if not v[role]:
                continue
            path = SUBSETS / v[role]
            body = json.loads(path.read_text())
            assert body["split"] == role, path
            assert len(reprobe.read_split(path)) == len(body["files"]), path  # ProbeRow(**entry): no extra key
            for f in body["files"]:
                assert f == pool[f["sha256"]], (name, f["sha256"][:12])
            assert set(body["notes"]) == {f["sha256"] for f in body["files"]}, path
        if v["dev"]:
            assert v["files"] == len(json.loads((SUBSETS / v["dev"]).read_text())["files"]), name


def test_the_subset_sizes_are_the_why_analysis_buckets():
    sizes = {k: v["files"] for k, v in _index().items()}
    assert sizes == {"crossing_sliver": 11, "low_quality": 32, "close_faces_thin_wall": 9, "close_faces_air_gap": 13,
                     "overlap_multibody": 22, "surface_crossing": 8, "timed_out": 14, "clean_control_10": 10,
                     "smoke": 15}


def test_close_faces_splits_into_thin_walls_and_air_gaps_with_no_file_in_both():
    thin = {f["sha256"] for f in json.loads((SUBSETS / "close_faces_thin_wall.json").read_text())["files"]}
    gap = {f["sha256"] for f in json.loads((SUBSETS / "close_faces_air_gap.json").read_text())["files"]}
    assert thin and gap and not thin & gap
    for sha, note in json.loads((SUBSETS / "close_faces_air_gap.json").read_text())["notes"].items():
        assert "close_faces" in note["classes_left"], sha[:12]


def test_smoke_takes_its_files_from_the_buckets_and_its_controls_from_the_ten():
    buckets = set()
    for name, v in _index().items():
        if v["dev"] and name != "smoke":
            buckets |= {f["sha256"] for f in json.loads((SUBSETS / v["dev"]).read_text())["files"]}
    smoke = json.loads((SUBSETS / "smoke.json").read_text())
    outside = [s for s in smoke["notes"] if s not in buckets]
    assert [smoke["notes"][s]["bucket"] for s in outside] == ["repaired_guard"]
    ten = {f["sha256"] for f in json.loads((SUBSETS / "clean_control_10.json").read_text())["files"]}
    five = {f["sha256"] for f in json.loads((SUBSETS / "smoke_clean_5.json").read_text())["files"]}
    assert len(five) == 5 and five <= ten


# ------------------------------------------------------------------------------------------------ the comparison

def _entry(i: int, split: str) -> dict:
    return {"family": None, "first_failing_layer": None if split == "clean" else "panel", "group": None,
            "kind": None, "kind_status": None, "name": f"{split}/f{i}.step", "sha256": f"{i:02x}" * 32,
            "source": "abc_fail", "verdict_summary": {"tier": "full", "clean": split == "clean"}}


def _row(e: dict, *, fixed: bool, in_clean: bool = False, inconclusive: bool = False, dev_mm: float = 0.0,
         volume: float = 1.0) -> dict:
    if inconclusive:
        return {"name": e["name"], "sha256": e["sha256"], "source": e["source"], "arm": "v5", "inconclusive": True,
                "model_usd": 0.0, "wall_s": 5.0, "reason": "no_verdict", "infrastructure_failed": True,
                "verdict_candidates": 0, "inconclusive_candidates": 1}
    out_pass = 4 if fixed else 1
    return {"name": e["name"], "sha256": e["sha256"], "source": e["source"], "arm": "v5", "inconclusive": False,
            "model_usd": 0.0, "wall_s": 5.0, "in_clean": in_clean, "in_panel_passes": 4 if in_clean else 1,
            "out_valid": True, "out_faithful_ok": True, "out_panel_passes": out_pass, "panel_size": 4,
            "out_tier": "full", "out_clean": fixed, "in_valid": True, "in_faithful_ok": True,
            "reason": "clean" if fixed else "patience", "verdict_candidates": 3, "inconclusive_candidates": 0,
            "out_max_dev_mm": dev_mm, "out_volume_ratio": volume}


def _write(out: Path, group: str, rows: list[dict], excluded: list[dict] = ()) -> None:
    d = out / group / "shard-1-of-1"
    d.mkdir(parents=True)
    (d / "rows.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (d / "EXCLUDED.json").write_text(json.dumps(list(excluded)))


@pytest.fixture
def paired(tmp_path):
    dev = [_entry(i, "dev") for i in range(1, 7)]
    clean = [_entry(i, "clean") for i in range(100, 103)]
    for name, files, split in (("dev.json", dev, "dev"), ("clean.json", clean, "clean")):
        (tmp_path / name).write_text(json.dumps({"split": split, "files": files}))
    ref, base = tmp_path / "ref", tmp_path / "base"
    # REF repairs f1, f2 (0.5 mm: review) and f3 (volume x1.4: gaming-flagged, NOT repaired); f4 inconclusive; f5 has
    # no row at all; f6 excluded. BASE repairs f1 and f4; f2 and f3 not. A REF clean control comes out broken.
    _write(ref, "dev_v5", [_row(dev[0], fixed=True), _row(dev[1], fixed=True, dev_mm=0.5),
                           _row(dev[2], fixed=True, volume=1.4), _row(dev[3], fixed=False, inconclusive=True)],
           [{"name": dev[5]["name"], "sha256": dev[5]["sha256"], "arm": "v5", "reason": "file_timeout: wall"}])
    _write(ref, "clean_v5", [_row(clean[0], fixed=True, in_clean=True), _row(clean[1], fixed=False, in_clean=True),
                             _row(clean[2], fixed=True, in_clean=True)])
    _write(base, "dev_v5", [_row(dev[0], fixed=True), _row(dev[1], fixed=False), _row(dev[2], fixed=False),
                            _row(dev[3], fixed=True), _row(dev[4], fixed=False), _row(dev[5], fixed=False)])
    _write(base, "clean_v5", [_row(c, fixed=True, in_clean=True) for c in clean])
    return tmp_path


def test_the_table_counts_repaired_of_broken_flips_regressions_and_unmeasured(paired):
    md, body = subset_compare.compare(subset_compare.Side("REF", paired / "ref", "v5"),
                                      subset_compare.Side("BASE", paired / "base", "v5"),
                                      paired / "dev.json", paired / "clean.json", "t")
    ref, base = body["sides"]
    assert (ref["repaired"], ref["broken"]) == (2, 3)          # f3 is clean but gaming-flagged: broken, not repaired
    assert ref["clean_but_gaming_flagged"] == 1 and ref["needs_review"] == 1
    assert ref["dev_unmeasured"] == {"inconclusive": 1, "excluded": 1, "refused": 0, "missing": 1}
    assert (base["repaired"], base["broken"]) == (2, 6)
    assert len(ref["clean_regressions"]) == 1 and base["clean_regressions"] == []
    by = {f["sha12"]: f for f in body["flips"]}
    assert by["020202020202"]["direction"] == "gain" and by["020202020202"]["measured_flip"]
    assert by["040404040404"]["REF"] == "inconclusive" and not by["040404040404"]["measured_flip"]
    assert "010101010101" not in by and "030303030303" not in by     # same status on both sides (f3 unrepaired on both)
    assert "**2 of 3**" in md and "**2 of 6**" in md and "REGRESSION (REF)" in md


def test_a_row_report_py_would_refuse_is_counted_as_refused_never_as_a_result(paired):
    bad = _row(_entry(2, "dev"), fixed=True)
    bad["out_clean"] = False  # contradicts valid + 4/4: report._row_from_dict refuses it
    d = paired / "ref" / "dev_v5" / "shard-1-of-1" / "rows.jsonl"
    d.write_text(d.read_text().replace(json.dumps(_row(_entry(2, "dev"), fixed=True, dev_mm=0.5)), json.dumps(bad)))
    _, body = subset_compare.compare(subset_compare.Side("REF", paired / "ref", "v5"),
                                     subset_compare.Side("BASE", paired / "base", "v5"),
                                     paired / "dev.json", paired / "clean.json", "t")
    assert body["sides"][0]["dev_unmeasured"]["refused"] == 1 and body["sides"][0]["repaired"] == 1


# ------------------------------------------------------------------------------------------------ the VM sizing

def _slots(size: int) -> int:
    return prep.slots_for(size, 4.0, prep.unit_threads(4, 1), 1.5)


def test_one_region_holds_a_side_when_it_can_and_prep_rebuilds_the_same_machines():
    free = {"us-west1": 100, "us-west4": 100}
    alloc = crs_subset.allocate(16, free, _slots)
    assert [(r, v, s) for r, v, s in alloc] == [("us-west1", 88, [56, 32])]
    assert free["us-west1"] == 12
    vms = prep.vms_for([{"region": "us-west1", "vcpu": 88, "zones": ["z"]}], "x", "", 4.0, prep.unit_threads(4, 1), 1.5)
    assert [v["vcpu"] for v in vms] == [56, 32] and sum(v["slots"] for v in vms) >= 16


def test_a_side_spreads_over_regions_when_none_holds_it_and_is_refused_when_all_cannot():
    free = {"us-west1": 60, "us-west4": 40}
    alloc = crs_subset.allocate(14, free, _slots)
    assert sum(_slots(s) for _, _, sizes in alloc for s in sizes) >= 14
    assert all(sizes == sorted(sizes, reverse=True) for _, _, sizes in alloc)
    with pytest.raises(SystemExit, match="REFUSED"):
        crs_subset.allocate(40, {"us-west1": 60}, _slots)


def test_a_us_region_wins_over_a_tighter_europe_fit():
    free = {"europe-west4": 88, "us-west3": 100}
    assert [r for r, _, _ in crs_subset.allocate(16, free, _slots)] == ["us-west3"]
    free = {"europe-west4": 100, "us-west1": 8}
    assert [r for r, _, _ in crs_subset.allocate(16, free, _slots)] == ["europe-west4"]


def test_a_side_waits_for_quota_then_takes_it(monkeypatch):
    looks = iter([{"us-west1": 0}, {"us-west1": 100}])
    monkeypatch.setattr(crs_subset, "free_quotas", lambda exclude, taken: next(looks))
    monkeypatch.setattr(crs_subset, "QUOTA_POLL_S", 0)
    assert [r for r, _, _ in crs_subset.allocate_waiting(16, _slots, set(), wait_min=5)] == ["us-west1"]
    monkeypatch.setattr(crs_subset, "free_quotas", lambda exclude, taken: {"us-west1": 0})
    with pytest.raises(SystemExit, match="REFUSED"):
        crs_subset.allocate_waiting(16, _slots, set(), wait_min=0)
    with pytest.raises(SystemExit, match="ref exited 1"):
        crs_subset.allocate_waiting(16, _slots, set(), wait_min=5, abort=lambda: "ref exited 1")


def test_the_second_side_is_given_the_quota_minus_the_first():
    assert crs_subset.spec_vcpu("us-west1:88:a,b us-west4:32:c us-west1:8:a") == {"us-west1": 96, "us-west4": 32}
    assert crs_subset.spec_vcpu("") == {}


def test_prior_walls_and_the_vm_prefix(tmp_path):
    p = tmp_path / "w.json"
    p.write_text(json.dumps({"walls": {"a" * 64: {"v5": 12.5}}}))
    assert prep.load_prior_walls(p) == {"a" * 64: {"v5": 12.5}}
    p.write_text("{}")
    with pytest.raises(SystemExit, match="REFUSED"):
        prep.load_prior_walls(p)
