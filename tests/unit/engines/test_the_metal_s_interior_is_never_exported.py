# Responsibility: Verify the body-fitted review exports the COOLANT's interior and not the metal's,
# and that the drop which used to clean up after it still guards a third region.
# Boundaries: the argv and the drop. Nothing here runs foamToVTK.
#
# WHY THIS CHANGED, and it is a correction rather than a new idea. `_drop_unread_volumes` has always
# said what the waste was - "only the coolant's is ever read. On a cold plate the metal is most of
# the mesh, so this is the larger half of the export" - and could only delete the file afterwards,
# because `VOLUME_ARGV` carried a note saying the flag to avoid writing it did not exist: "The
# serial command takes no -region, so -allRegions is how a per-region tree is got at all."
#
# THAT NOTE IS FALSE ON THE DEPLOYED IMAGE, checked three ways rather than argued:
#   1. `foamToVTK -help` in mesh@sha256:bd444ec2fa19 - the digest the Cloud Run job points at -
#      prints "-region <name>  Use specified mesh region. Eg, -region gas" beside "-allRegions".
#   2. Probed in that image on a two-region case built and split inside it, with this exact argv:
#      `-allRegions` wrote VTK/case_0/internal.vtu and `-region fluid` wrote
#      VTK/fluid/case_0/internal.vtu - the path `review_volume` already reads.
#   3. THE SAME BINARY IS ALREADY DRIVEN THIS WAY IN THIS TREE - by cfmesh_conjugate, NOT by
#      bodyfit, which is what this note first claimed. Its decomposed arm exports every rank with
#      `-region fluid` (test_a_decomposed_delivery_still_has_an_interior asserts the flag is in
#      the command, and imports cfmesh_conjugate.foam_exec to do it). Same foamToVTK, so
#      the same binary on the same route was already taking it.
#
# AND IT NEEDS NOTHING NEW. The measurement recorded in test_the_mesh_uses_the_cores_the_plan_paid_for
# shows `-allRegions` ITSELF exits rc=1 with `cannot find file "<case>/system/fluid/fvSchemes"` when
# the region dictionaries are missing - the identical requirement `-region` has - and
# `_lift_region_dicts` already lifts them out of processor0.
#
# WHAT IT IS WORTH: log.foamToVTK on the delivered 69,313,632-cell run says `End: 681.11 s`, and the
# solid is 49-51% of that mesh by four bases from the same logs (cells 49.14%, faces 49.95%, points
# 51.26%, bytes 51.25%) - about 335-349 s spent writing a 2,696,249,210 B file that was then
# deleted. It also lowers the PEAK disk, which deleting afterwards explicitly could not.

from meshpipeline.engines.bodyfit.review_aids import (
    READ_VOLUME_REGION,
    VOLUME_ARGV,
    _drop_unread_volumes,
)

_INTERNAL = "internal.vtu"


def test_the_export_asks_for_the_coolant_by_name():
    """`-region fluid`, not `-allRegions`: the metal's copy is never written in the first place."""
    assert "-allRegions" not in VOLUME_ARGV
    assert "-region" in VOLUME_ARGV
    # the name is READ_VOLUME_REGION itself, so the flag and the reader can never drift apart
    assert VOLUME_ARGV[VOLUME_ARGV.index("-region") + 1] == READ_VOLUME_REGION


def test_a_region_flag_is_there_at_all_because_no_flag_reads_the_unsplit_block():
    """The half of the old note that was RIGHT. With no region flag the serial command reads the
    pre-split root mesh `splitMeshRegions -overwrite` leaves behind - every patch with both
    regions' face counts added together - which is the one mesh a review of a split must not be
    handed. So this is `-region <name>`, never nothing."""
    assert any(a.startswith("-region") for a in VOLUME_ARGV), VOLUME_ARGV


def test_the_drop_still_guards_a_third_region(tmp_path):
    """`_drop_unread_volumes` is kept, not deleted. A three-region delivery (the window case has
    chip beside fluid and solid) could still put a copy on the disk by some other path, and the
    review opens the coolant's and only the coolant's."""
    ws = tmp_path
    for region, size in (("fluid", 10), ("solid", 20), ("chip", 30)):
        d = ws / "VTK" / region / f"case_{region}"
        d.mkdir(parents=True)
        (d / _INTERNAL).write_bytes(b"x" * size)

    out: dict = {}
    _drop_unread_volumes(ws, {"fluid", "solid", "chip"}, out)

    assert (ws / "VTK" / "fluid" / "case_fluid" / _INTERNAL).is_file(), "the coolant's was dropped"
    assert not (ws / "VTK" / "solid" / "case_solid" / _INTERNAL).exists()
    assert not (ws / "VTK" / "chip" / "case_chip" / _INTERNAL).exists()
    assert out["volume_dropped_bytes"] == 50


def test_the_drop_records_nothing_when_the_export_wrote_only_the_coolant(tmp_path):
    """THE NEW NORMAL. With `-region fluid` there is nothing left to give back, so the report must
    not carry a dropped-bytes line claiming a saving that the export already made."""
    d = tmp_path / "VTK" / "fluid" / "case_0"
    d.mkdir(parents=True)
    (d / _INTERNAL).write_bytes(b"x" * 99)

    out: dict = {}
    _drop_unread_volumes(tmp_path, {"fluid", "solid"}, out)

    assert (d / _INTERNAL).is_file()
    assert "volume_dropped_bytes" not in out
    assert "volume_dropped" not in out
