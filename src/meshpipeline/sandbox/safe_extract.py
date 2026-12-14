# Responsibility: Extract an untrusted archive without letting it escape or exhaust the machine.
# Boundaries: bounded by size, entry count, compression ratio and member type, and confined to the destination.
from __future__ import annotations

import contextlib
import gzip
import shutil
import stat
import tarfile
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, NoReturn, cast

from meshpipeline.settings.env import optional_env


class WorkspaceExtractionError(Exception):
    pass


@dataclass(frozen=True)
class ExtractionLimits:
    max_archive_bytes: int              # compressed archive size ceiling
    max_entries: int                    # total member count
    max_total_uncompressed_bytes: int   # cumulative expanded size
    max_file_bytes: int                 # any single regular file
    max_depth: int                      # path component depth
    max_path_len: int                   # characters in a member name
    max_ratio: float                    # uncompressed / compressed (decompression-bomb guard)
    allow_symlinks: bool = False
    allow_hardlinks: bool = False


def default_limits() -> ExtractionLimits:
    return ExtractionLimits(
        max_archive_bytes=int(optional_env("WORKSPACE_ARCHIVE_MAX_BYTES", str(512 * 1024 * 1024))),
        max_entries=int(optional_env("WORKSPACE_ARCHIVE_MAX_ENTRIES", "20000")),
        max_total_uncompressed_bytes=int(
            optional_env("WORKSPACE_ARCHIVE_MAX_TOTAL_BYTES", str(4 * 1024 * 1024 * 1024))),
        max_file_bytes=int(optional_env("WORKSPACE_ARCHIVE_MAX_FILE_BYTES", str(1024 * 1024 * 1024))),
        max_depth=int(optional_env("WORKSPACE_ARCHIVE_MAX_DEPTH", "40")),
        max_path_len=int(optional_env("WORKSPACE_ARCHIVE_MAX_PATH_LEN", "1024")),
        max_ratio=float(optional_env("WORKSPACE_ARCHIVE_MAX_RATIO", "200.0")),
    )


def validate_limits(limits: ExtractionLimits) -> None:
    for name, v in (("max_archive_bytes", limits.max_archive_bytes),
                    ("max_entries", limits.max_entries),
                    ("max_total_uncompressed_bytes", limits.max_total_uncompressed_bytes),
                    ("max_file_bytes", limits.max_file_bytes),
                    ("max_depth", limits.max_depth),
                    ("max_path_len", limits.max_path_len)):
        if int(v) <= 0:
            raise WorkspaceExtractionError(f"extraction limit {name} must be positive, got {v!r}")
    if float(limits.max_ratio) <= 0:
        raise WorkspaceExtractionError(f"extraction limit max_ratio must be positive, got "
                                       f"{limits.max_ratio!r}")


def _reject(msg: str) -> NoReturn:
    raise WorkspaceExtractionError(msg)


def _safe_member_path(dest: Path, name: str, limits: ExtractionLimits) -> Path:
    if not name or name in (".", "./"):
        _reject("archive entry has an empty name")
    if len(name) > limits.max_path_len:
        _reject(f"archive entry path is longer than {limits.max_path_len} chars: {name[:60]}…")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):   # absolute / windows drive
        _reject(f"archive entry has an absolute path: {name!r}")
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        _reject(f"archive entry contains a '..' traversal: {name!r}")
    if len(parts) > limits.max_depth:
        _reject(f"archive entry exceeds max depth {limits.max_depth}: {name!r}")
    target = (dest / Path(*parts)).resolve()
    if not (target == dest.resolve() or dest.resolve() in target.parents):
        _reject(f"archive entry resolves outside the destination: {name!r}")
    return target


class _Running:
    """What the per-header validator carries between members: a count, the paths already seen,
    and the uncompressed bytes the headers have declared so far."""

    __slots__ = ("count", "declared", "seen")

    def __init__(self) -> None:
        self.count = 0
        self.declared = 0
        self.seen: set[str] = set()


def _validate_member(m: tarfile.TarInfo, dest: Path, limits: ExtractionLimits,
                     archive_bytes: int, run: _Running) -> None:
    """Every check the whole-archive validator made, applied as each header arrives.

    NONE OF THESE EVER NEEDED EVERY HEADER IN HAND. Each is either per-member - path safety,
    member type, mode bits, the per-file size cap - or a running total: the entry count, the
    duplicate-path set, the total uncompressed bytes, and the compression ratio. Collecting all
    of them first bought nothing but the order the rejections come in, and it cost a complete
    inflation of the archive before a single byte was written: measured at 58.7 s on job
    93e92d71's 5,420,841,416 B return (140 members, expanding to 23,398,069,489 B), for 140
    headers and 10 MB of RSS.

    THE BOMB GUARD STILL FIRES BEFORE THE BOMB IS WRITTEN, because it is checked against the
    sizes the headers DECLARE, and a decompression bomb declares them: the running total and the
    ratio are both tested here, before this member's data is read. A header that LIES about its
    size is caught by `actual != m.size` after the file is closed; the writer asks for at most
    `m.size` bytes, so a lying header cannot overflow anything in between. The mid-stream
    `written` cap in the loop can therefore never fire on this path - `written` never exceeds
    the declared running total, which was already tested here - and it is left where it is as an
    assertion rather than a live guard. Saying otherwise, as this note first did, credits a
    check that does no work.

    WHAT DID CHANGE IS PEAK DISK BEFORE A REFUSAL, and it is a real regression rather than a
    wash. The whole-archive form refused a bomb with ZERO bytes written, because it had every
    header before it wrote anything. Here the members before the offending header are already
    on disk, so an archive can occupy up to `max_total_uncompressed_bytes` - 55,450,905,600 B
    under the limits a real mesh return gets - before the header that crosses the cap arrives.
    Accepted deliberately: returns come from our own mesher rather than an arbitrary sender, so
    the live threat is corruption and not a crafted bomb, the writes land in `_extract_over`'s
    staging directory and are removed with it, and the collecting hosts carry hundreds of
    gigabytes. It is still the thing to revisit first if this ever extracts an untrusted
    archive.

    The rejection wording is kept, because it is what the security suite reads.
    """
    run.count += 1
    if run.count > limits.max_entries:
        _reject(f"archive has at least {run.count} entries, over the {limits.max_entries} cap")
    _safe_member_path(dest, m.name, limits)                     # path safety (raises on violation)
    norm = m.name.replace("\\", "/").rstrip("/")
    if norm in run.seen:
        _reject(f"archive has a duplicate entry path: {m.name!r}")
    run.seen.add(norm)
    if m.issym() and not limits.allow_symlinks:
        _reject(f"archive contains a symlink (disallowed): {m.name!r}")
    if m.islnk() and not limits.allow_hardlinks:
        _reject(f"archive contains a hard link (disallowed): {m.name!r}")
    if m.ischr() or m.isblk() or m.isfifo() or m.isdev():
        _reject(f"archive contains a device/FIFO special file: {m.name!r}")
    if m.mode & (stat.S_ISUID | stat.S_ISGID):
        _reject(f"archive entry has setuid/setgid bits: {m.name!r}")
    if m.isreg():
        if m.size > limits.max_file_bytes:
            _reject(f"archive entry {m.name!r} is {m.size} bytes, over the "
                    f"{limits.max_file_bytes} per-file cap")
        run.declared += m.size
        if run.declared > limits.max_total_uncompressed_bytes:
            _reject(f"archive expands to {run.declared} bytes, over the "
                    f"{limits.max_total_uncompressed_bytes} total cap "
                    f"(possible decompression bomb)")
        if archive_bytes > 0 and (run.declared / archive_bytes) > limits.max_ratio:
            _reject(f"archive compression ratio {run.declared / archive_bytes:.1f}x exceeds the "
                    f"{limits.max_ratio}x cap (possible decompression bomb)")


#: Naming what made an archive too big reads its headers, which means inflating it: no longer
#: than this, and only on the way to refusing it.
NAME_MEMBERS_BUDGET_S = 60.0


class _Deadlined:
    """A read-only stream that stops (raises TimeoutError) once `deadline` (monotonic) passes."""

    def __init__(self, src: BinaryIO, deadline: float):
        self._src, self._deadline = src, deadline

    def read(self, n: int = -1) -> bytes:
        import time
        if time.monotonic() > self._deadline:
            raise TimeoutError("archive header scan past its budget")
        return self._src.read(n)


def largest_members(*, path: str | Path | None = None, fileobj: BinaryIO | None = None,
                    n: int = 5, budget_s: float = NAME_MEMBERS_BUDGET_S) -> str:
    """'; largest files ...: a 410 MB, b 120 MB, ...' for an archive refused for its size - the
    files that made it too big, so the refusal says what to leave out ('' when the headers cannot
    be read). Streams the headers; nothing is written. Names are shown, never trusted."""
    import time
    sizes: list[tuple[int, str]] = []
    partial = False
    src: BinaryIO | None = None
    pos = None
    try:
        if path is not None:
            src = open(path, "rb")  # noqa: SIM115 - closed in finally
        elif fileobj is not None:
            src = fileobj
            pos = fileobj.tell()
            fileobj.seek(0)
        else:
            return ""
        # the deadline is held on every READ of the compressed stream, not between members: one
        # huge, highly compressed member is skipped by inflating it, and that must stop on time too
        deadline = time.monotonic() + budget_s
        with tarfile.open(fileobj=cast(BinaryIO, _Deadlined(src, deadline)), mode="r|gz") as tf:
            for m in tf:
                if m.isreg():
                    sizes.append((int(m.size), m.name[:80]))
    except Exception:  # noqa: BLE001 - a better message, never a different failure
        if not sizes:
            return ""
        partial = True
    finally:
        if path is not None and src is not None:
            src.close()
        elif fileobj is not None and pos is not None:
            try:
                fileobj.seek(pos)
            except (OSError, ValueError):
                pass
    if not sizes:
        return ""
    sizes.sort(reverse=True)
    names = ", ".join(f"{name} {size / 1e6:.0f} MB" for size, name in sizes[:n])
    return (f"; largest files (uncompressed{', first part read' if partial else ''}): {names}"
            f"; {len(sizes)} files, {sum(s for s, _ in sizes) / 1e6:.0f} MB in all")


def safe_extract_tar(*, fileobj: BinaryIO | None = None, path: str | Path | None = None,
                     dest: str | Path, limits: ExtractionLimits | None = None) -> int:
    # A destination that already HOLDS files belongs to the caller, and a refusal must never take
    # it: extracting straight into it meant the fail-closed cleanup below removed the caller's own
    # files with the partial tree. A returned mesh workspace is extracted over the attempt's
    # workspace - the staged inputs, the plan, the builder's records - and one archive that tripped
    # a limit wiped all of it, leaving the builder looping with nothing to work on. So that case
    # extracts into a fresh directory beside the destination and moves the members over only once
    # the whole archive has extracted. An absent or empty destination is extracted into directly
    # and removed on refusal, exactly as before.
    dest_p = Path(dest)
    if dest_p.is_dir() and any(dest_p.iterdir()):
        return _extract_over(fileobj=fileobj, path=path, dest=dest_p, limits=limits)
    return _extract_fresh(fileobj=fileobj, path=path, dest_p=dest_p, limits=limits)


def _extract_over(*, fileobj: BinaryIO | None, path: str | Path | None, dest: Path,
                  limits: ExtractionLimits | None) -> int:
    try:
        staging = Path(tempfile.mkdtemp(prefix=f".{dest.name}.extract_", dir=str(dest.parent)))
    except OSError as exc:
        raise WorkspaceExtractionError(
            f"archive extraction could not be staged: {type(exc).__name__}") from exc
    try:
        written = _extract_fresh(fileobj=fileobj, path=path, dest_p=staging, limits=limits)
        _check_merge(staging, dest, staging)        # every conflict refused before anything moves
        try:
            _move_over(staging, dest)
        except OSError as exc:
            raise WorkspaceExtractionError(
                f"archive extraction failed moving members into place: {type(exc).__name__}"
            ) from exc
        return written
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _check_merge(staged: Path, dest: Path, root: Path) -> None:
    for child in staged.iterdir():
        target = dest / child.name
        rel = child.relative_to(root).as_posix()
        if target.is_symlink():                     # never written through, wherever it points
            _reject(f"archive entry {rel!r} would land on a symlink in the destination")
        if child.is_dir():
            if target.is_dir():
                _check_merge(child, target, root)
            elif target.exists():
                _reject(f"archive directory {rel!r} would replace a file in the destination")
        elif target.is_dir():
            _reject(f"archive file {rel!r} would replace a directory in the destination")


def _move_over(staged: Path, dest: Path) -> None:
    # Same-named files are replaced and new ones added; files the archive does not carry stay.
    for child in sorted(staged.iterdir()):
        target = dest / child.name
        if child.is_dir() and target.is_dir():
            _move_over(child, target)
        else:
            shutil.move(str(child), str(target))


def _extract_fresh(*, fileobj: BinaryIO | None, path: str | Path | None, dest_p: Path,
                   limits: ExtractionLimits | None) -> int:
    lim = limits or default_limits()
    validate_limits(lim)
    dest_p.mkdir(parents=True, exist_ok=True)

    # compressed archive size (for the ratio/decompression-bomb guard)
    archive_bytes = 0
    if path is not None:
        archive_bytes = Path(path).stat().st_size
    elif fileobj is not None:
        try:
            cur = fileobj.tell()
            fileobj.seek(0, 2)
            archive_bytes = fileobj.tell()
            fileobj.seek(cur)
        except (OSError, ValueError):
            archive_bytes = 0
    if archive_bytes > lim.max_archive_bytes:
        _reject(f"archive is {archive_bytes} bytes, over the {lim.max_archive_bytes} cap"
                + largest_members(path=path, fileobj=fileobj))

    written = 0
    try:
        # ONE PASS, NOT TWO. `mode="r:gz"` plus `tf.getmembers()` inflated the ENTIRE archive to
        # walk its headers and then inflated it again to write the files: 23,398,069,489 B of
        # zlib twice over for one collection, the first pass measured at 58.7 s on job
        # 93e92d71's return and producing nothing but 140 TarInfos.
        #
        # THAT PASS IS WHERE THE WORKER DIED, TWICE, ON THE SAME CUSTOMER MESH. Both SIGSEGVs
        # (14:53:35Z and 18:55:51Z, 4 h 02 m apart) left their staging directory EMPTY - past
        # the mkdtemp, before the first `open(target, "wb")` - and both faulting instruction
        # pointers resolve inside zlib's `inflate_fast` in the python3.11 binary. The gap from
        # "collected ... (5.05 GiB)" to the crash was 48 s and 44 s against an enumeration
        # measured at 58.7 s. A finished 69,313,632-cell mesh, rc 0 and checkMesh clean on both
        # regions, was discarded each time. The fault address is the instruction pointer with a
        # single bit flipped (bit 23, then bit 30) and the cgroup never passed 6.91 GiB of its
        # 16 GiB, so the CAUSE is below this file and is not claimed here - but this pass was
        # the exposure, and removing it removes a full archive's worth of it.
        # THE GZIP LAYER IS EXPLICIT, AND `r|gz` IS NOT USED. Streaming tarfile's OWN gzip mode
        # drives `tarfile._Stream`, which inflates without ever reading the gzip trailer: a
        # TRUNCATED archive then ends through StopIteration instead of raising, and this function
        # returned SUCCESS having written only the members that happened to decompress. Measured
        # on a 60-member, 247,456 B archive cut at every 1% point: `r:gz` refused all 99 of them,
        # `r|gz` reported success at 3. `_extract_over` would then merge that partial tree over
        # the attempt's live workspace and overwrite staged inputs with it - the exact outcome
        # the staging design exists to prevent. `_Stream` also decodes only the FIRST member of a
        # CONCATENATED gzip stream, so every guard below would apply to a prefix the sender chose
        # while the ratio guard still counted the whole file's bytes.
        #
        # `gzip.GzipFile` does both correctly - it verifies the CRC and length trailer, and it
        # decodes every member - and it is still ONE forward pass over the compressed bytes,
        # which is the whole point of the change. `mode="r|"` reads the uncompressed tar from it
        # as a stream.
        with contextlib.ExitStack() as stack:
            raw = (stack.enter_context(open(path, "rb")) if path is not None
                   else cast("BinaryIO", fileobj))
            gz = stack.enter_context(gzip.GzipFile(fileobj=raw, mode="rb"))
            tf = stack.enter_context(tarfile.open(fileobj=gz, mode="r|"))
            run = _Running()
            members = iter(tf)
            while True:
                # ONLY the header advance is read as "malformed or truncated". A failure writing
                # a member is not the archive's fault and still falls to the handler below, which
                # is the split the two-pass form got from having a `getmembers()` to wrap.
                try:
                    m = next(members)
                except StopIteration:
                    break
                except (tarfile.TarError, OSError, EOFError) as exc:
                    _reject(f"archive is malformed or truncated: {type(exc).__name__}")
                _validate_member(m, dest_p, lim, archive_bytes, run)
                target = _safe_member_path(dest_p, m.name, lim)
                if m.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not m.isreg():
                    continue                                    # non-reg already rejected in validation
                target.parent.mkdir(parents=True, exist_ok=True)
                # IN STREAM MODE this handle is only good until the next header, which is why the
                # member is written here and not collected for later.
                src = tf.extractfile(m)
                if src is None:
                    _reject(f"archive entry {m.name!r} could not be read")
                remaining = m.size
                with open(target, "wb") as out:
                    while remaining > 0:
                        chunk = src.read(min(1024 * 1024, remaining))
                        if not chunk:
                            break
                        out.write(chunk)
                        remaining -= len(chunk)
                        written += len(chunk)
                        if written > lim.max_total_uncompressed_bytes:
                            _reject("archive wrote more than the total-bytes cap mid-stream")
                actual = target.stat().st_size
                if actual != m.size:
                    _reject(f"archive entry {m.name!r} wrote {actual} bytes, expected {m.size}")

            # THE TAR ENDS BEFORE THE GZIP STREAM DOES. tarfile stops at the two zero blocks, so
            # the trailer that proves the archive is whole - CRC32 and ISIZE - is still unread,
            # and a return truncated after its last member would pass silently. The two-pass form
            # got this for free by inflating everything; here it is one short read of the padding
            # that follows the marker, and it is what makes a truncated archive raise.
            try:
                while gz.read(1024 * 1024):
                    pass
            except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
                _reject(f"archive is malformed or truncated: {type(exc).__name__}")
    except WorkspaceExtractionError:
        shutil.rmtree(dest_p, ignore_errors=True)               # remove the partial tree, fail closed
        raise
    except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        # zlib.error IS IN THE LIST because gzip can surface a raw one on corrupt deflate data,
        # and an exception that is not caught here skips the rmtree above: the partial tree would
        # survive a failure, which is the one thing this function must never do.
        shutil.rmtree(dest_p, ignore_errors=True)
        raise WorkspaceExtractionError(
            f"archive extraction failed: {type(exc).__name__}") from exc
    return written


__all__ = ["WorkspaceExtractionError", "ExtractionLimits", "default_limits", "validate_limits",
           "safe_extract_tar", "largest_members", "NAME_MEMBERS_BUDGET_S"]
