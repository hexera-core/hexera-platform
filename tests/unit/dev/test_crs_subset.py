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
                     "smoke": 15, "unrepaired_74": 74, "blockers_109": 109, "standing": 19,
                     "small_edge_11": 11, "lane_b_cluster": 12, "edge_through_face": 22}


def test_close_faces_splits_into_thin_walls_and_air_gaps_with_no_file_in_both():
    thin = {f["sha256"] for f in json.loads((SUBSETS / "close_faces_thin_wall.json").read_text())["files"]}
    gap = {f["sha256"] for f in json.loads((SUBSETS / "close_faces_air_gap.json").read_text())["files"]}
    assert thin and gap and not thin & gap
    for sha, note in json.loads((SUBSETS / "close_faces_air_gap.json").read_text())["notes"].items():
        assert "close_faces" in note["classes_left"], sha[:12]


def test_smoke_takes_its_files_from_the_buckets_and_its_controls_from_the_ten():
    buckets = set()
    for name, v in _index().items():
        # the measurement sets (unrepaired_74, blockers_109, standing, lane_b_cluster, edge_through_face) are not
        # why-analysis buckets
        if v["dev"] and name not in ("smoke", "unrepaired_74", "blockers_109", "standing", "lane_b_cluster",
                                     "edge_through_face"):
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


def _quota(fam: dict[tuple[str, str], int], cpus: dict[str, int] | None = None) -> crs_subset.Quota:
    """A quota with the given family frees; CPUS defaults to 200 in every region named."""
    regions = {r for r, _ in fam}
    return crs_subset.Quota(dict(fam), cpus if cpus is not None else dict.fromkeys(regions, 200))


def test_the_families_are_data_in_preference_order_with_one_slot_shape():
    f = prep.FAMILIES
    assert f["order"] == ["c2d", "n2d", "c2", "n2"]
    assert {v["quota_metric"] for v in f["families"].values()} == {"C2D_CPUS", "N2D_CPUS", "C2_CPUS", "N2_CPUS"}
    assert {v["gb_per_vcpu"] for v in f["families"].values()} == {4}   # same memory per slot on every family
    us = [r for r in f["regions"] if r.startswith("us-")]
    assert f["regions"][: len(us)] == us                               # every US region before any europe-* one
    assert {"us-east5", "us-south1"} <= set(us)
    assert not crs_subset.zones_of("us-south1", "c2d") and crs_subset.zones_of("us-south1", "n2d")
    for v in f["families"].values():
        assert v["ladder"] == tuple(sorted(v["ladder"], reverse=True))
        assert set(v["zones"]) <= set(f["regions"])
    assert crs_subset.family_order("n2d") == ["n2d"]
    with pytest.raises(SystemExit):
        crs_subset.family_order("m3")


def test_one_region_holds_a_side_when_it_can_and_prep_rebuilds_the_same_machines():
    q = _quota({("us-west1", "c2d"): 100, ("us-west4", "c2d"): 100})
    alloc = crs_subset.allocate(16, q, _slots)
    assert alloc == [("us-west1", "c2d", 88, [56, 32])]
    assert q.room("us-west1", "c2d") == 12 and q.cpus["us-west1"] == 112
    vms = prep.vms_for([{"region": "us-west1", "vcpu": 88, "zones": ["z"]}], "x", "", 4.0, prep.unit_threads(4, 1), 1.5)
    assert [v["vcpu"] for v in vms] == [56, 32] and sum(v["slots"] for v in vms) >= 16
    assert {v["family"] for v in vms} == {"c2d"} and vms[0]["machine"] == "c2d-standard-56"


def test_c2d_first_then_n2d_c2_n2_in_order():
    q = _quota({("us-west1", "n2d"): 200, ("us-west1", "c2"): 100, ("us-west1", "n2"): 200})
    assert [f for _, f, _, _ in crs_subset.allocate(16, q, _slots)] == ["n2d"]
    q = _quota({("us-west1", "c2"): 100, ("us-west1", "n2"): 200})
    assert [f for _, f, _, _ in crs_subset.allocate(16, q, _slots)] == ["c2"]
    q = _quota({("us-west1", "n2"): 200})
    alloc = crs_subset.allocate(16, q, _slots)
    assert [f for _, f, _, _ in alloc] == ["n2"] and sum(_slots(s) for s in alloc[0][3]) >= 16
    q = _quota({("us-west1", "c2d"): 100, ("us-west1", "n2d"): 200})
    assert [f for _, f, _, _ in crs_subset.allocate(16, q, _slots, ["n2d"])] == ["n2d"]   # --families n2d
    # the family order beats compactness: C2D over two regions before N2D in one
    q = _quota({("us-west1", "c2d"): 100, ("us-east4", "c2d"): 100, ("us-west4", "n2d"): 200})
    assert {f for _, f, _, _ in crs_subset.allocate(28, q, _slots)} == {"c2d"}


def test_the_region_wide_cpus_quota_is_shared_by_every_family():
    # us-west1: CPUS 100 in all. C2D 100 free but N2D's 100 cannot ALSO be used there
    q = _quota({("us-west1", "c2d"): 100, ("us-west1", "n2d"): 100}, {"us-west1": 100})
    crs_subset.allocate(16, q, _slots)                      # c2d 88
    assert q.room("us-west1", "n2d") == 12
    with pytest.raises(SystemExit, match="REFUSED"):
        crs_subset.allocate(16, q, _slots)


def test_every_us_region_and_family_before_europe():
    q = _quota({("europe-west4", "c2d"): 100, ("us-east5", "n2d"): 200})
    assert crs_subset.allocate(16, q, _slots)[0][:2] == ("us-east5", "n2d")
    q = _quota({("europe-west4", "c2d"): 88, ("us-west3", "c2d"): 100})
    assert [r for r, _, _, _ in crs_subset.allocate(16, q, _slots)] == ["us-west3"]
    q = _quota({("europe-west4", "c2d"): 100, ("us-west1", "c2d"): 8})
    assert [r for r, _, _, _ in crs_subset.allocate(16, q, _slots)] == ["europe-west4"]


def test_a_side_spreads_one_family_over_regions_then_mixes_families():
    q = _quota({("us-west1", "c2d"): 60, ("us-west4", "c2d"): 40})
    alloc = crs_subset.allocate(14, q, _slots)
    assert {f for _, f, _, _ in alloc} == {"c2d"} and sum(_slots(s) for *_, sizes in alloc for s in sizes) >= 14
    assert all(sizes == sorted(sizes, reverse=True) for *_, sizes in alloc)
    q = _quota({("us-west1", "c2d"): 60, ("us-west4", "n2d"): 40})
    alloc = crs_subset.allocate(14, q, _slots)
    assert [f for _, f, _, _ in alloc] == ["c2d", "n2d"]
    with pytest.raises(SystemExit, match="REFUSED"):
        crs_subset.allocate(40, _quota({("us-west1", "c2d"): 60}), _slots)


def test_a_family_is_never_placed_where_it_has_no_zones():
    q = _quota({("us-south1", "c2d"): 100, ("us-south1", "n2d"): 200})
    assert crs_subset.allocate(16, q, _slots)[0][:2] == ("us-south1", "n2d")


def test_a_pair_shares_one_family_when_one_holds_both():
    q = _quota({("us-west1", "c2d"): 100, ("us-east4", "c2d"): 100, ("us-west4", "n2d"): 200})
    ref, base = crs_subset.allocate_pair(16, q, _slots)
    assert {f for _, f, _, _ in ref} == {f for _, f, _, _ in base} == {"c2d"}
    assert {r for r, *_ in ref} != {r for r, *_ in base}


def test_a_pair_that_one_family_cannot_hold_starts_on_two_families_instead_of_failing_a_side():
    # C2D holds ONE side and N2D one side; the second side used to wait 60 min and refuse. Now it goes to N2D at the
    # same time as REF starts on C2D.
    q = _quota({("us-west1", "c2d"): 100, ("us-west4", "n2d"): 100})
    ref, base = crs_subset.allocate_pair(16, q, _slots)
    assert [f for _, f, _, _ in ref] == ["c2d"] and [f for _, f, _, _ in base] == ["n2d"]
    # when one family CAN hold both, the pair stays on it (like for like), here N2D 200
    q = _quota({("us-west1", "c2d"): 100, ("us-west4", "n2d"): 200})
    ref, base = crs_subset.allocate_pair(16, q, _slots)
    assert {f for _, f, _, _ in ref + base} == {"n2d"}
    with pytest.raises(SystemExit, match="both sides"):
        crs_subset.allocate_pair(16, _quota({("us-west1", "c2d"): 100}), _slots)


def test_a_pair_waits_on_the_whole_fleet_then_takes_it(monkeypatch):
    looks = iter([_quota({("us-west1", "c2d"): 100}), _quota({("us-west1", "c2d"): 100, ("us-east4", "c2"): 100})])
    monkeypatch.setattr(crs_subset, "free_quotas", lambda *a, **k: next(looks))
    monkeypatch.setattr(crs_subset, "QUOTA_POLL_S", 0)
    ref, base = crs_subset.allocate_pair_waiting(16, _slots, wait_min=5)
    assert ref[0][:2] == ("us-west1", "c2d") and base[0][:2] == ("us-east4", "c2")


def test_a_side_waits_for_quota_then_takes_it(monkeypatch):
    looks = iter([_quota({("us-west1", "c2d"): 0}), _quota({("us-west1", "c2d"): 100})])
    monkeypatch.setattr(crs_subset, "free_quotas", lambda exclude, taken: next(looks))
    monkeypatch.setattr(crs_subset, "QUOTA_POLL_S", 0)
    assert [r for r, *_ in crs_subset.allocate_waiting(16, _slots, set(), wait_min=5)] == ["us-west1"]
    monkeypatch.setattr(crs_subset, "free_quotas", lambda exclude, taken: _quota({("us-west1", "c2d"): 0}))
    with pytest.raises(SystemExit, match="REFUSED"):
        crs_subset.allocate_waiting(16, _slots, set(), wait_min=0)
    with pytest.raises(SystemExit, match="ref exited 1"):
        crs_subset.allocate_waiting(16, _slots, set(), wait_min=5, abort=lambda: "ref exited 1")


def test_free_quotas_reads_every_family_and_the_shared_cpus(monkeypatch):
    monkeypatch.setattr(crs_subset, "region_free", lambda r: {"CPUS": 150, "C2D_CPUS": 100, "N2D_CPUS": 200,
                                                              "C2_CPUS": 24, "N2_CPUS": 0})
    q = crs_subset.free_quotas(exclude={("us-west1", "c2d")}, taken={("us-west4", "n2d"): 64})
    assert q.room("us-west1", "c2d") == 0 and q.room("us-west1", "n2d") == 150 and q.room("us-west1", "c2") == 24
    assert q.room("us-west4", "n2d") == 86 and q.room("us-west4", "c2d") == 86 and q.room("us-west4", "n2") == 0


def test_specs_carry_the_family_and_prep_builds_that_family():
    alloc = [("us-west1", "n2d", 112, [64, 48]), ("us-east4", "c2d", 56, [56])]
    spec = crs_subset.regions_spec(alloc)
    assert spec.split()[0] == "us-west1:112:us-west1-a,us-west1-b,us-west1-c:n2d"
    assert crs_subset.spec_vcpu(spec) == {("us-west1", "n2d"): 112, ("us-east4", "c2d"): 56}
    assert crs_subset.spec_vcpu("us-west1:88:a,b us-west1:8:a") == {("us-west1", "c2d"): 96}   # no family = c2d
    assert crs_subset.spec_families(spec) == ["c2d", "n2d"]
    regions = prep.parse_regions(spec.split())
    vms = prep.vms_for(regions, "lbl", "202611301200", 4.0, prep.unit_threads(4, 1), 1.5)
    assert [(v["machine"], v["quota_metric"]) for v in vms] == [
        ("n2d-standard-64", "N2D_CPUS"), ("n2d-standard-48", "N2D_CPUS"), ("c2d-standard-56", "C2D_CPUS")]
    assert len({v["name"] for v in vms}) == 3 and max(len(v["name"]) for v in vms) <= 63
    # two families in ONE region never share a VM name
    two = prep.vms_for(prep.parse_regions(["us-west1:56:z:c2d", "us-west1:64:z:n2d"]), "l", "1", 4.0, 8, 1.5)
    assert len({v["name"] for v in two}) == 2
    with pytest.raises(SystemExit, match="no machine family"):
        prep.parse_regions(["us-west1:64:z:m3"])


def test_the_table_names_each_sides_machine_family(tmp_path):
    for side, fam, size in (("ref", "c2d", 56), ("base", "n2d", 64)):
        (tmp_path / side).mkdir()
        (tmp_path / side / "vm_plan.json").write_text(json.dumps({"vms": [
            {"region": "us-west1", "machine": f"{fam}-standard-{size}", "family": fam}]}))
    ref, base = (crs_subset.side_machines(tmp_path / s, "") for s in ("ref", "base"))
    assert ref["families"] == ["c2d"] and base["machines"] == {"us-west1 n2d-standard-64": 1}
    line = crs_subset.machines_line(ref, base)
    assert "REF c2d (us-west1 c2d-standard-56 x1)" in line and "different machine families" in line
    same = crs_subset.machines_line(ref, ref)
    assert "different" not in same
    assert crs_subset.side_machines(None, "us-west1:64:z:n2d")["families"] == ["n2d"]


def test_prior_walls_and_the_vm_prefix(tmp_path):
    p = tmp_path / "w.json"
    p.write_text(json.dumps({"walls": {"a" * 64: {"v5": 12.5}}}))
    assert prep.load_prior_walls(p) == {"a" * 64: {"v5": 12.5}}
    p.write_text("{}")
    with pytest.raises(SystemExit, match="REFUSED"):
        prep.load_prior_walls(p)


def test_the_standing_set_is_19_of_the_74_with_every_blocker_group_and_five_clean_controls():
    """The day-to-day iteration set (plan 2026-12-02, section 6): 19 of unrepaired_74, every blocker group present,
    the verifier case 782680a42964 included; its clean control is smoke_clean_5, 24 files in all."""
    standing = json.loads((SUBSETS / "standing.json").read_text())
    the_74 = {f["sha256"] for f in json.loads((SUBSETS / "unrepaired_74.json").read_text())["files"]}
    shas = {f["sha256"] for f in standing["files"]}
    assert len(shas) == 19 and shas <= the_74 and set(standing["notes"]) == shas
    groups = {n["group"] for n in standing["notes"].values()}
    assert {"shaft_in_bore", "crossing_sliver", "sliver_low_quality", "overlap", "thin_wall", "touching_contact",
            "periodic", "open_shell", "surface_crossing", "facet_crossing", "small_two_body", "verifier_case",
            "regression_watch"} <= groups
    assert any(s.startswith("782680a42964") for s in shas)
    clean = json.loads((SUBSETS / "smoke_clean_5.json").read_text())["files"]
    assert len(clean) == 5 and _index()["standing"] == {"clean": "smoke_clean_5.json", "dev": "standing.json",
                                                         "files": 19}
