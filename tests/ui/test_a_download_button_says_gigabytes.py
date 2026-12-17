# Responsibility: Verify the size beside a download control steps up to GB and TB, so a multi-
# gigabyte deliverable reads as a size rather than as a five-digit megabyte count - and verify
# every size BELOW a gigabyte is unchanged, because fmtBytes labels 1024-based steps KB/MB and
# re-basing them would silently restate every size already on the page.
#
# MEASURED, job 79e1a3e4, 2026-12-16. The run delivered three files and the OpenFOAM case bundle
# is 23,109,692,670 bytes. fmtBytes stopped at MB, so the button for it read "22039.1 MB": the
# reader has to count digits to learn it is 21.5 GB. The other two rows (4,239,518 and
# 135,431,755) were already right, which is why nothing caught it - the defect only appears on the
# one row big enough to matter.
from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui

#: The three artifact sizes this job really delivered, plus the surface payload the viewer serves.
DELIVERED = {
    "repair_report": 4_239_518,
    "mesh": 135_431_755,
    "surface": 86_904_121,
    "mesh_bundle": 23_109_692_670,
}


def test_a_multi_gigabyte_deliverable_is_not_shown_as_five_digits_of_megabytes(live):
    out = live.evaluate(
        """(async () => {
      const { fmtBytes } = await import('/static/js/core/format.js');
      const sizes = %s;
      const shown = {};
      for (const [k, v] of Object.entries(sizes)) shown[k] = fmtBytes(v);
      return {
        shown,
        // every step, so a reader can see where the units turn over. Keyed by String(b)
        // because a JS number key would come back as an int and not match a literal here.
        steps: Object.fromEntries(
          [0, 512, 1023, 1024, 1048575, 1048576, 1073741824, 1099511627776]
            .map(b => [String(b), fmtBytes(b)])),
      };
    })()"""
        % str(DELIVERED).replace("'", '"')
    )

    shown = out["shown"]

    # THE DEFECT. The bundle is 21.5 GiB and must say so.
    assert shown["mesh_bundle"] == "21.5 GB", shown["mesh_bundle"]
    assert "MB" not in shown["mesh_bundle"], (
        f"the 23.1 GB case bundle still reads as megabytes: {shown['mesh_bundle']}")

    # NOT A DIGIT COUNT. No size on a real deliverable may need five digits to be read.
    for name, text in shown.items():
        mantissa = text.split(" ")[0].split(".")[0]
        assert len(mantissa) <= 4, f"{name} reads {text}: {len(mantissa)} digits before the point"

    # THE CONTROL, and it is the load-bearing half. Everything below a gigabyte is exactly what it
    # was, so this change restates no size already on the page.
    assert shown["repair_report"] == "4.0 MB", shown["repair_report"]
    assert shown["mesh"] == "129.2 MB", shown["mesh"]
    assert shown["surface"] == "82.9 MB", shown["surface"]

    steps = out["steps"]
    assert steps["0"] == "-", steps          # falsy stays a dash, not "0 B"
    assert steps["512"] == "512 B"
    assert steps["1023"] == "1023 B"
    assert steps["1024"] == "1.0 KB"
    assert steps["1048575"] == "1024.0 KB", (
        "the KB/MB turnover moved: this is 1024-based and labelled KB, as it has always been")
    assert steps["1048576"] == "1.0 MB"
    assert steps["1073741824"] == "1.0 GB"
    assert steps["1099511627776"] == "1.0 TB"
