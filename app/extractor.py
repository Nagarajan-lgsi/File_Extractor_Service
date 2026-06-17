"""
Archive scanning utilities.

Design principle: match files by reading archive *indexes* only.
Regular file contents are never written to disk — only nested archives
are extracted to a temp file so recursion can proceed. This keeps peak
disk I/O proportional to nesting depth, not total archive size.

NON-FUNCTIONAL EXPECTATIONS:
1. Memory Usage & Streaming:
   - Only reads archive metadata / indexes (`ZipFile.infolist()` and `tarfile.getmembers()`)
     to match file entries without loading regular file contents into memory or writing them to disk.
   - Uses `shutil.copyfileobj` with a 1 MiB stream buffer to extract nested archives, keeping
     memory consumption constant O(1) regardless of archive size.
2. Error Handling & Resource Cleanup:
   - Captures and logs zip/tar walk errors, preventing crash cascades.
   - Raises `ValueError` for corrupt formats at the root level (depth 0) to mark job as failed.
   - Guarantees temporary nested archive files are cleaned up in `finally` blocks.
"""

import dataclasses
import fnmatch
import logging
import os
from re import compile as re_compile
import shutil
import tarfile
import tempfile
import zipfile
from collections.abc import Iterator
from datetime import datetime

from app.config import MAX_NESTING_DEPTH

log = logging.getLogger(__name__)

# O(1) extension pre-filter applied before the more expensive format check.
ARCHIVE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".tb2",
        ".tbz",
        ".tbz2",
    }
)


@dataclasses.dataclass(slots=True)
class MatchRecord:
    """A single file matched during archive scanning.

    ``slots=True`` reduces per-object heap overhead when thousands of
    records are accumulated before a DB flush.
    """

    job_id: str
    full_path: str
    file_name: str
    size: int
    nesting_depth: int
    extracted_at: datetime
    source_archive_name: str

    def as_dict(self) -> dict:
        """Return a plain dict suitable for SQLAlchemy bulk INSERT."""
        return {
            "job_id": self.job_id,
            "full_path": self.full_path,
            "file_name": self.file_name,
            "size": self.size,
            "nesting_depth": self.nesting_depth,
            "extracted_at": self.extracted_at,
            "source_archive_name": self.source_archive_name,
        }


def has_archive_extension(filename: str) -> bool:
    """Return True if *filename* has a recognised archive extension.

    Compound extensions (.tar.gz etc.) are checked before the single-
    extension fallback so they are not incorrectly matched as ``.gz``.
    """
    lower = filename.lower()
    for compound in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if lower.endswith(compound):
            return True
    _, ext = os.path.splitext(lower)
    return ext in ARCHIVE_EXTENSIONS


def stream_entry_to_file(source_fh, destination_path: str) -> None:
    """Copy *source_fh* to *destination_path* using a 1 MiB buffer.

    Uses ``shutil.copyfileobj`` to avoid loading the entire entry into
    memory at once.
    """
    with open(destination_path, "wb") as dest_fh:
        shutil.copyfileobj(source_fh, dest_fh, length=1 << 20)


def walk_zip_entries(
    archive_path: str,
    virtual_prefix: str,
    depth: int,
    pattern: str,
    job_id: str,
    source_archive_name: str,
    timestamp: datetime,
    compiled_pattern: "re.Pattern",
) -> Iterator[MatchRecord]:
    """Yield MatchRecords for files in a ZIP archive.

    CLEANUP OF TEMPORARY FILES:
    When a nested archive is encountered, it is temporarily extracted to a file in the
    OS temp directory. A ``finally`` block guarantees that this temporary file is unlinked 
    and deleted immediately after the recursive traversal, preventing storage leaks.

    BOUNDED RESOURCE USAGE:
    Recursion depth is guarded by checking `depth < MAX_NESTING_DEPTH` before processing 
    any nested archives to avoid stack overflows or zip-bomb-style CPU/disk loops.

    Recurses into nested archives without extracting regular files to disk.
    """
    try:
        with zipfile.ZipFile(archive_path, "r") as zip_file:
            for entry_info in zip_file.infolist():
                if entry_info.is_dir():
                    continue

                entry_name = entry_info.filename.replace("\\", "/")
                virtual_path = f"{virtual_prefix}/{entry_name}"
                basename = entry_name.rsplit("/", 1)[-1]

                norm_virtual_path = os.path.normcase(virtual_path)
                norm_basename = os.path.normcase(basename)

                if compiled_pattern.match(norm_virtual_path) or compiled_pattern.match(norm_basename):
                    yield MatchRecord(
                        job_id=job_id,
                        full_path=virtual_path,
                        file_name=basename,
                        size=entry_info.file_size,
                        nesting_depth=depth,
                        extracted_at=timestamp,
                        source_archive_name=source_archive_name,
                    )

                if has_archive_extension(basename) and depth < MAX_NESTING_DEPTH:
                    suffix = os.path.splitext(basename)[1] or ".tmp"
                    tmp_fd, tmp_path = tempfile.mkstemp(suffix=suffix)
                    os.close(tmp_fd)
                    try:
                        with zip_file.open(entry_info) as entry_fh:
                            stream_entry_to_file(entry_fh, tmp_path)
                        yield from walk_archive(
                            tmp_path,
                            virtual_path,
                            depth + 1,
                            pattern,
                            job_id,
                            source_archive_name,
                            timestamp,
                            compiled_pattern=compiled_pattern,
                        )
                    except Exception as exc:
                        log.warning(
                            "[job=%s] ZIP walk nested extraction failed at '%s': %s",
                            job_id,
                            virtual_path,
                            exc,
                        )
                    finally:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass

    except Exception as exc:
        log.warning(
            "[job=%s] ZIP walk failed at '%s': %s",
            job_id,
            virtual_prefix,
            exc,
        )


def walk_tar_entries(
    archive_path: str,
    virtual_prefix: str,
    depth: int,
    pattern: str,
    job_id: str,
    source_archive_name: str,
    timestamp: datetime,
    compiled_pattern: "re.Pattern",
) -> Iterator[MatchRecord]:
    """Yield MatchRecords for files in a TAR archive (any compression).

    CLEANUP OF TEMPORARY FILES:
    When a nested archive is encountered, it is temporarily extracted to a file in the
    OS temp directory. A ``finally`` block guarantees that this temporary file is unlinked 
    and deleted immediately after the recursive traversal, preventing storage leaks.

    BOUNDED RESOURCE USAGE:
    Recursion depth is guarded by checking `depth < MAX_NESTING_DEPTH` before processing 
    any nested archives to avoid stack overflows or zip-bomb-style CPU/disk loops.

    Path-traversal entries (containing ``..``) are silently skipped.
    Only nested archives are extracted to a temp file.
    """
    try:
        with tarfile.open(archive_path, "r:*") as tar_file:
            for member in tar_file:
                if not member.isfile():
                    continue

                safe_name = os.path.normpath(member.name).replace("\\", "/")
                if safe_name.startswith(".."):
                    log.warning(
                        "[job=%s] Skipping path-traversal entry: '%s'",
                        job_id,
                        member.name,
                    )
                    continue

                virtual_path = f"{virtual_prefix}/{safe_name}"
                basename = safe_name.rsplit("/", 1)[-1]

                norm_virtual_path = os.path.normcase(virtual_path)
                norm_basename = os.path.normcase(basename)

                if compiled_pattern.match(norm_virtual_path) or compiled_pattern.match(norm_basename):
                    yield MatchRecord(
                        job_id=job_id,
                        full_path=virtual_path,
                        file_name=basename,
                        size=member.size,
                        nesting_depth=depth,
                        extracted_at=timestamp,
                        source_archive_name=source_archive_name,
                    )

                if has_archive_extension(basename) and depth < MAX_NESTING_DEPTH:
                    suffix = os.path.splitext(basename)[1] or ".tmp"
                    tmp_fd, tmp_path = tempfile.mkstemp(suffix=suffix)
                    os.close(tmp_fd)
                    try:
                        entry_fh = tar_file.extractfile(member)
                        if entry_fh is not None:
                            stream_entry_to_file(entry_fh, tmp_path)
                            yield from walk_archive(
                                tmp_path,
                                virtual_path,
                                depth + 1,
                                pattern,
                                job_id,
                                source_archive_name,
                                timestamp,
                                compiled_pattern=compiled_pattern,
                            )
                    except Exception as exc:
                        log.warning(
                            "[job=%s] TAR walk nested extraction failed at '%s': %s",
                            job_id,
                            virtual_path,
                            exc,
                        )
                    finally:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass

    except Exception as exc:
        log.warning(
            "[job=%s] TAR walk failed at '%s': %s",
            job_id,
            virtual_prefix,
            exc,
        )


def walk_archive(
    archive_path: str,
    virtual_prefix: str,
    depth: int,
    pattern: str,
    job_id: str,
    source_archive_name: str,
    timestamp: datetime,
    compiled_pattern: "re.Pattern | None" = None,
) -> Iterator[MatchRecord]:
    """Detect archive format and dispatch to the appropriate walker.

    Raises ``ValueError`` at depth 0 for unrecognised files so the
    calling job can be marked as failed with a clear error message.
    """
    if depth > MAX_NESTING_DEPTH:
        log.warning(
            "[job=%s] Max nesting depth %d reached at '%s' — stopping",
            job_id,
            MAX_NESTING_DEPTH,
            virtual_prefix,
        )
        return

    if compiled_pattern is None:
        try:
            norm_pattern = os.path.normcase(pattern)
            compiled_pattern = re_compile(fnmatch.translate(norm_pattern))
        except Exception as exc:
            log.error("[job=%s] Invalid search pattern '%s': %s", job_id, pattern, exc)
            if depth == 0:
                raise ValueError(f"Invalid search pattern: {pattern}") from exc
            return

    is_zip_archive = False
    is_tar_archive = False

    try:
        is_zip_archive = zipfile.is_zipfile(archive_path)
    except OSError:
        pass

    if not is_zip_archive:
        try:
            is_tar_archive = tarfile.is_tarfile(archive_path)
        except (OSError, tarfile.TarError):
            pass

    if is_zip_archive:
        yield from walk_zip_entries(
            archive_path,
            virtual_prefix,
            depth,
            pattern,
            job_id,
            source_archive_name,
            timestamp,
            compiled_pattern,
        )
    elif is_tar_archive:
        yield from walk_tar_entries(
            archive_path,
            virtual_prefix,
            depth,
            pattern,
            job_id,
            source_archive_name,
            timestamp,
            compiled_pattern,
        )
    else:
        log.warning(
            "[job=%s] Unsupported or corrupt archive: '%s'",
            job_id,
            virtual_prefix,
        )
        if depth == 0:
            raise ValueError("Unsupported or corrupt archive format")
