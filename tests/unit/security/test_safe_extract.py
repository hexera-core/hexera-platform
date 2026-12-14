# Responsibility: Verify archive extraction bounds every dimension and refuses every hostile entry shape.
from __future__ import annotations

import gzip
import io
import tarfile

import pytest

from meshpipeline.sandbox.safe_extract import (
    ExtractionLimits,
    WorkspaceExtractionError,
    default_limits,
    safe_extract_tar,
    validate_limits,
)


def _tar(entries, *, mode="w:gz"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for spec in entries:
            name, payload = spec
            if isinstance(payload, bytes):
                ti = tarfile.TarInfo(name)
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))
            else:                                   # payload is a (TarInfo)->None mutator
                ti = tarfile.TarInfo(name)
                payload(ti)
                tf.addfile(ti)
    buf.seek(0)
    return buf


_SMALL = ExtractionLimits(
    max_archive_bytes=10_000_000, max_entries=100, max_total_uncompressed_bytes=10_000_000,
    max_file_bytes=1_000_000, max_depth=10, max_path_len=200, max_ratio=100.0)


# happy path
def test_valid_archive_extracts(tmp_path):
    buf = _tar([("system/meshDict", b"maxCellSize 0.1;\n"), ("constant/x", b"nu 1;\n")])
    written = safe_extract_tar(fileobj=buf, dest=tmp_path / "ws", limits=_SMALL)
    assert (tmp_path / "ws" / "system" / "meshDict").read_bytes() == b"maxCellSize 0.1;\n"
    assert written == len(b"maxCellSize 0.1;\n") + len(b"nu 1;\n")


def test_exact_limits_pass(tmp_path):
    lim = ExtractionLimits(max_archive_bytes=10**9, max_entries=2, max_total_uncompressed_bytes=20,
                           max_file_bytes=10, max_depth=10, max_path_len=200, max_ratio=10**6)
    buf = _tar([("a", b"0123456789"), ("b", b"0123456789")])   # exactly 2 entries, 20 bytes, 10 each
    safe_extract_tar(fileobj=buf, dest=tmp_path / "ws", limits=lim)
    assert (tmp_path / "ws" / "a").read_bytes() == b"0123456789"


# each bound, one over
def _expect_reject(tmp_path, buf, limits, needle):
    dest = tmp_path / "ws"
    with pytest.raises(WorkspaceExtractionError) as ei:
        safe_extract_tar(fileobj=buf, dest=dest, limits=limits)
    assert not dest.exists() or not any(dest.iterdir()), "partial tree not removed"
    assert needle in str(ei.value).lower()


def test_over_total_bytes(tmp_path):
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_total_uncompressed_bytes": 15})
    _expect_reject(tmp_path, _tar([("a", b"0" * 20)]), lim, "total")


def test_over_entry_count(tmp_path):
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_entries": 1})
    _expect_reject(tmp_path, _tar([("a", b"x"), ("b", b"y")]), lim, "cap")


def test_oversized_individual_file(tmp_path):
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_file_bytes": 5})
    _expect_reject(tmp_path, _tar([("a", b"0" * 100)]), lim, "per-file")


def test_high_compression_ratio(tmp_path):
    # make ratio the binding constraint: per-file + total generous, ratio tight
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_ratio": 2.0,
                              "max_total_uncompressed_bytes": 10**9, "max_file_bytes": 10**9})
    buf = _tar([("a", b"0" * 5_000_000)])   # highly compressible → big ratio
    _expect_reject(tmp_path, buf, lim, "ratio")


def test_duplicate_path(tmp_path):
    _expect_reject(tmp_path, _tar([("a", b"x"), ("a", b"y")]), _SMALL, "duplicate")


def test_traversal_path(tmp_path):
    _expect_reject(tmp_path, _tar([("../evil", b"x")]), _SMALL, "traversal")


def test_absolute_path(tmp_path):
    _expect_reject(tmp_path, _tar([("/etc/passwd", b"x")]), _SMALL, "absolute")


def test_symlink_rejected(tmp_path):
    def _sym(ti):
        ti.type = tarfile.SYMTYPE
        ti.linkname = "/etc/passwd"
    _expect_reject(tmp_path, _tar([("link", _sym)]), _SMALL, "symlink")


def test_hardlink_rejected(tmp_path):
    def _lnk(ti):
        ti.type = tarfile.LNKTYPE
        ti.linkname = "a"
    _expect_reject(tmp_path, _tar([("a", b"x"), ("h", _lnk)]), _SMALL, "hard link")


def test_device_metadata_rejected(tmp_path):
    def _dev(ti):
        ti.type = tarfile.CHRTYPE
        ti.devmajor, ti.devminor = 1, 3
    _expect_reject(tmp_path, _tar([("dev", _dev)]), _SMALL, "device")


def test_setuid_rejected(tmp_path):
    import stat as _stat
    def _suid(ti):
        ti.size = 1
        ti.mode = 0o755 | _stat.S_ISUID
    # a setuid regular file
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo("x"); ti.size = 1; ti.mode = 0o755 | _stat.S_ISUID
        tf.addfile(ti, io.BytesIO(b"x"))
    buf.seek(0)
    _expect_reject(tmp_path, buf, _SMALL, "setuid")


def test_deeply_nested_path(tmp_path):
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_depth": 3})
    _expect_reject(tmp_path, _tar([("a/b/c/d/e", b"x")]), lim, "depth")


def test_very_long_name(tmp_path):
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_path_len": 20})
    _expect_reject(tmp_path, _tar([("a" * 300, b"x")]), lim, "longer")


def test_over_archive_bytes(tmp_path):
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_archive_bytes": 10})
    _expect_reject(tmp_path, _tar([("a", b"0" * 100000)]), lim, "over")


def test_corrupt_archive(tmp_path):
    _expect_reject(tmp_path, io.BytesIO(b"not a tar at all, definitely garbage bytes"),
                   _SMALL, "")   # any WorkspaceExtractionError message


def test_truncated_archive(tmp_path):
    full = _tar([("a", b"0" * 1000)]).getvalue()
    _expect_reject(tmp_path, io.BytesIO(full[: len(full) // 2]), _SMALL, "")


def test_many_tiny_files_over_count(tmp_path):
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_entries": 50})
    _expect_reject(tmp_path, _tar([(f"f{i}", b"x") for i in range(200)]), lim, "over")


# extracting over a destination that already holds the caller's files
def _occupied(tmp_path):
    dest = tmp_path / "ws"
    (dest / "system").mkdir(parents=True)
    (dest / "system" / "meshDict").write_bytes(b"caller plan")
    (dest / "records.json").write_bytes(b"caller records")
    return dest


def _staging_left(parent) -> list[str]:
    # the extractor stages beside the destination as .<name>.extract_*; none may outlive the call
    return [p.name for p in parent.iterdir() if ".extract_" in p.name]


def _tree(dest):
    return {p.relative_to(dest).as_posix(): p.read_bytes() if p.is_file() else None
            for p in sorted(dest.rglob("*"))}


@pytest.mark.parametrize(("buf", "over"), [
    pytest.param(lambda: _tar([("a", b"0" * 100000)]), {"max_archive_bytes": 10}, id="archive"),
    pytest.param(lambda: _tar([("a", b"x"), ("b", b"y")]), {"max_entries": 1}, id="entries"),
    pytest.param(lambda: _tar([("system/meshDict", b"0" * 100)]), {"max_file_bytes": 5},
                 id="per-file"),
    pytest.param(lambda: _tar([("a", b"0" * 20)]), {"max_total_uncompressed_bytes": 15},
                 id="total"),
    pytest.param(lambda: _tar([("system/meshDict", b"x"), ("../evil", b"x")]), {},
                 id="traversal"),
    pytest.param(lambda: io.BytesIO(b"not a tar at all, definitely garbage bytes"), {},
                 id="corrupt"),
])
def test_a_refusal_leaves_an_occupied_destination_exactly_as_it_was(buf, over, tmp_path):
    dest = _occupied(tmp_path)
    before = _tree(dest)
    with pytest.raises(WorkspaceExtractionError):
        safe_extract_tar(fileobj=buf(), dest=dest, limits=ExtractionLimits(
            **{**_SMALL.__dict__, **over}))
    assert _tree(dest) == before, "a refused archive changed or removed the caller's files"
    assert not _staging_left(tmp_path), "the staging directory was left"


def test_a_failure_moving_into_place_is_refused_and_staging_removed(tmp_path, monkeypatch):
    import meshpipeline.sandbox.safe_extract as se
    dest = _occupied(tmp_path)

    def _no_space(*_a, **_k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(se.shutil, "move", _no_space)
    with pytest.raises(WorkspaceExtractionError, match="moving members into place"):
        safe_extract_tar(fileobj=_tar([("new", b"x")]), dest=dest, limits=_SMALL)
    assert (dest / "records.json").read_bytes() == b"caller records"
    assert not _staging_left(tmp_path)


def test_a_valid_archive_merges_over_an_occupied_destination(tmp_path):
    dest = _occupied(tmp_path)
    written = safe_extract_tar(fileobj=_tar([("system/meshDict", b"remote plan"),
                                             ("constant/polyMesh/points", b"pts")]),
                               dest=dest, limits=_SMALL)
    assert written == len(b"remote plan") + len(b"pts")
    assert _tree(dest) == {
        "constant": None, "constant/polyMesh": None, "constant/polyMesh/points": b"pts",
        "records.json": b"caller records",                  # not in the archive: kept
        "system": None, "system/meshDict": b"remote plan",  # in the archive: replaced
    }
    assert not _staging_left(tmp_path)


@pytest.mark.parametrize("entries", [
    pytest.param([("records.json/inner", b"x")], id="directory-over-file"),
    pytest.param([("system", b"x")], id="file-over-directory"),
])
def test_a_type_conflict_with_the_destination_is_refused_before_anything_moves(entries, tmp_path):
    dest = _occupied(tmp_path)
    before = _tree(dest)
    with pytest.raises(WorkspaceExtractionError, match="would replace"):
        safe_extract_tar(fileobj=_tar([("zz_new", b"n"), *entries]), dest=dest, limits=_SMALL)
    assert _tree(dest) == before
    assert not _staging_left(tmp_path)


def test_a_symlink_already_in_the_destination_is_never_written_through(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    dest = _occupied(tmp_path)
    (dest / "constant").symlink_to(outside, target_is_directory=True)
    with pytest.raises(WorkspaceExtractionError, match="symlink"):
        safe_extract_tar(fileobj=_tar([("constant/polyMesh/points", b"pts")]), dest=dest,
                         limits=_SMALL)
    assert list(outside.iterdir()) == []
    assert (dest / "constant").is_symlink()


def test_an_empty_destination_is_still_removed_on_refusal(tmp_path):
    dest = tmp_path / "ws"
    dest.mkdir()
    with pytest.raises(WorkspaceExtractionError):
        safe_extract_tar(fileobj=_tar([("a", b"x"), ("b", b"y")]), dest=dest,
                         limits=ExtractionLimits(**{**_SMALL.__dict__, "max_entries": 1}))
    assert not dest.exists()


# error hygiene + config validation
def test_error_does_not_leak_archive_contents(tmp_path):
    secret = b"SUPER_SECRET_TOKEN_abc"
    lim = ExtractionLimits(**{**_SMALL.__dict__, "max_file_bytes": 3})
    with pytest.raises(WorkspaceExtractionError) as ei:
        safe_extract_tar(fileobj=_tar([("a", secret)]), dest=tmp_path / "ws", limits=lim)
    assert b"SUPER_SECRET" not in str(ei.value).encode()


@pytest.mark.parametrize("bad", ["max_entries", "max_total_uncompressed_bytes", "max_file_bytes",
                                 "max_archive_bytes", "max_depth", "max_path_len"])
def test_nonpositive_limit_is_rejected(bad):
    with pytest.raises(WorkspaceExtractionError):
        validate_limits(ExtractionLimits(**{**_SMALL.__dict__, bad: 0}))


def test_default_limits_are_sane():
    lim = default_limits()
    validate_limits(lim)
    assert lim.max_total_uncompressed_bytes > lim.max_file_bytes > 0
    assert not lim.allow_symlinks and not lim.allow_hardlinks


class _CountingReader:
    """A seekable file-like that remembers how many bytes were actually READ through it.

    `_extract_fresh` measures the archive with seek/tell before it opens it, and seeking reads
    nothing, so a count of read() bytes is a clean count of the compressed stream's passes.
    """

    def __init__(self, buf):
        self._buf = buf
        self.bytes_read = 0

    def read(self, n=-1):
        chunk = self._buf.read(n)
        self.bytes_read += len(chunk)
        return chunk

    def readinto(self, b):                       # gzip/tarfile may use the buffered form
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def seek(self, *a, **k):
        return self._buf.seek(*a, **k)

    def tell(self):
        return self._buf.tell()

    def seekable(self):
        return True

    def readable(self):
        return True

    def close(self):
        pass


def test_the_archive_is_inflated_once_and_not_twice(tmp_path):
    """A returned workspace is decompressed ONE time, not two.

    `mode="r:gz"` plus `getmembers()` walked every header by inflating the whole archive, then
    the write loop inflated it again: on job 93e92d71's 5,420,841,416 B return that was 58.7 s
    and 23.4 GB of zlib spent to learn 140 TarInfos, and it is the pass both of that job's
    SIGSEGVs died in - each leaving an EMPTY staging directory and an instruction pointer inside
    zlib's `inflate_fast`. This asserts the bytes actually read through the archive's own file
    handle, so restoring the second pass fails here rather than only showing up as a slower run.
    """
    import random
    # INCOMPRESSIBLE AND DETERMINISTIC. A repeating pattern compresses ~120x and trips the
    # ratio guard before the read count can be asserted; a fixed seed keeps the archive the
    # same on every run while leaving gzip nothing to find.
    payload = random.Random(20261213).randbytes(512 * 1024)
    buf = _tar([(f"constant/f{i}", payload) for i in range(8)])
    compressed = len(buf.getvalue())
    buf.seek(0)
    reader = _CountingReader(buf)

    written = safe_extract_tar(fileobj=reader, dest=tmp_path / "ws", limits=_SMALL)

    assert written == len(payload) * 8
    assert (tmp_path / "ws" / "constant" / "f0").read_bytes() == payload
    assert reader.bytes_read <= compressed * 1.2, (
        f"the archive was read {reader.bytes_read / compressed:.2f} times over "
        f"({reader.bytes_read} of {compressed} compressed bytes): the header pass is back")


def _raw_tar(entries):
    """Uncompressed tar bytes with the end-of-archive marker STRIPPED, so a following gzip
    member's blocks read as a continuation of the same tar stream."""
    buf = io.BytesIO()
    tf = tarfile.open(fileobj=buf, mode="w")
    for name, data in entries:
        ti = tarfile.TarInfo(name)
        ti.size = len(data)
        tf.addfile(ti, io.BytesIO(data))
    # EXACTLY where the end-of-archive marker would start. Stripping trailing NULs instead would
    # also eat the last member's own 512-block padding and corrupt the boundary.
    end = tf.offset
    tf.close()
    return buf.getvalue()[:end]


def test_a_truncated_return_is_refused_at_every_cut_point(tmp_path):
    """A SHORT DOWNLOAD MUST NEVER READ AS A COMPLETE MESH.

    tarfile's own streaming gzip mode (`r|gz`) drives `tarfile._Stream`, which inflates without
    ever reading the gzip CRC/length trailer: a truncated archive ends through StopIteration
    rather than raising, and the extraction returns SUCCESS having written only the members that
    happened to decompress. `_extract_over` then merges that partial tree over the attempt's live
    workspace, overwriting staged inputs - the exact outcome the staging design exists to prevent.

    Measured on this archive shape: `r:gz` refused all 99 cut points, `r|gz` reported success at
    three of them. This asserts every cut is refused.
    """
    import random as _random
    payload = _random.Random(99).randbytes(4096)
    buf = _tar([(f"constant/f{i}", payload) for i in range(60)])
    whole = buf.getvalue()

    accepted = []
    for pct in range(1, 100):
        cut = len(whole) * pct // 100
        dest = tmp_path / f"ws{pct}"
        try:
            safe_extract_tar(fileobj=io.BytesIO(whole[:cut]), dest=dest, limits=_SMALL)
            accepted.append(pct)
        except WorkspaceExtractionError:
            pass
        assert not dest.exists() or not any(dest.iterdir()), f"partial tree left at {pct}%"
    assert not accepted, f"a truncated archive extracted as complete at {accepted}% cut points"


def test_only_the_first_member_of_a_concatenated_gzip_is_not_the_whole_archive(tmp_path):
    """EVERY GUARD MUST SEE THE WHOLE FILE, not a prefix the sender chose.

    `tarfile._Stream` decodes only the FIRST member of a concatenated gzip stream, where
    `gzip.GzipFile` decodes all of them. Under `r|gz` an archive built as
    gzip(benign) || gzip(offending) extracted the benign prefix and returned success, while the
    ratio guard still counted the bytes of the parts it never inspected. Here the traversal in
    the second member has to be found.
    """
    head = gzip.compress(_raw_tar([("constant/ok1", b"x" * 100)]))
    tail = gzip.compress(_raw_tar([("../evil", b"y" * 100)]))
    dest = tmp_path / "ws"
    with pytest.raises(WorkspaceExtractionError) as ei:
        safe_extract_tar(fileobj=io.BytesIO(head + tail), dest=dest, limits=_SMALL)
    assert "traversal" in str(ei.value).lower(), str(ei.value)
    assert not dest.exists() or not any(dest.iterdir()), "partial tree not removed"
