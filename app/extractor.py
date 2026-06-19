import dataclasses
import fnmatch
import logging
import os
import re
from re import compile as reCompile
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

    job_id: str
    full_path: str
    file_name: str
    size: int
    nesting_depth: int
    extracted_at: datetime
    source_archive_name: str

    def asDict(self) -> dict:
        return {
            "job_id": self.job_id,
            "full_path": self.full_path,
            "file_name": self.file_name,
            "size": self.size,
            "nesting_depth": self.nesting_depth,
            "extracted_at": self.extracted_at,
            "source_archive_name": self.source_archive_name,
        }


def hasArchiveExtension(filename: str) -> bool:
    lower = filename.lower()
    for compound in (".tar.gz", ".tar.bz2", ".tar.xz"):
        if lower.endswith(compound):
            return True
    _, ext = os.path.splitext(lower)
    return ext in ARCHIVE_EXTENSIONS


def streamEntryToFile(source_fh, destination_path: str) -> None:
    with open(destination_path, "wb") as dest_fh:
        shutil.copyfileobj(source_fh, dest_fh, length=1 << 20)


def isSafeArchivePath(path: str) -> bool:
    if not path:
        return False
    # Check for absolute paths
    if os.path.isabs(path) or path.startswith("/") or path.startswith("\\") or ":" in path:
        return False
    # Check for directory traversal (escaping boundaries)
    normalized = os.path.normpath(path)
    if normalized.startswith("..") or "/.." in normalized or "\\.." in normalized:
        return False
    return True


def walkZipEntries(
    archive_path: str,
    virtual_prefix: str,
    depth: int,
    pattern: str,
    job_id: str,
    source_archive_name: str,
    timestamp: datetime,
    compiled_pattern: re.Pattern,
) -> Iterator[MatchRecord]:
    try:
        with zipfile.ZipFile(archive_path, "r") as zip_file:
            for entry_info in zip_file.infolist():
                if entry_info.is_dir():
                    continue

                if not isSafeArchivePath(entry_info.filename):
                    log.warning(
                        "[job=%s] Skipping path-traversal entry: '%s'",
                        job_id,
                        entry_info.filename,
                    )
                    continue

                if entry_info.file_size > 512 * 1024 * 1024:
                    log.warning(
                        "[job=%s] Skipping entry '%s' because its size (%d bytes) exceeds the limit",
                        job_id,
                        entry_info.filename,
                        entry_info.file_size,
                    )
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

                if hasArchiveExtension(basename) and depth < MAX_NESTING_DEPTH:
                    suffix = os.path.splitext(basename)[1] or ".tmp"
                    tmp_fd, tmp_path = tempfile.mkstemp(suffix=suffix)
                    os.close(tmp_fd)
                    try:
                        with zip_file.open(entry_info) as entry_fh:
                            streamEntryToFile(entry_fh, tmp_path)
                        yield from walkArchive(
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


def walkTarEntries(
    archive_path: str,
    virtual_prefix: str,
    depth: int,
    pattern: str,
    job_id: str,
    source_archive_name: str,
    timestamp: datetime,
    compiled_pattern: re.Pattern,
) -> Iterator[MatchRecord]:
    try:
        with tarfile.open(archive_path, "r:*") as tar_file:
            for member in tar_file:
                if not member.isfile():
                    continue

                if not isSafeArchivePath(member.name):
                    log.warning(
                        "[job=%s] Skipping path-traversal entry: '%s'",
                        job_id,
                        member.name,
                    )
                    continue

                if member.size > 512 * 1024 * 1024:
                    log.warning(
                        "[job=%s] Skipping entry '%s' because its size (%d bytes) exceeds the limit",
                        job_id,
                        member.name,
                        member.size,
                    )
                    continue

                safe_name = os.path.normpath(member.name).replace("\\", "/")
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

                if hasArchiveExtension(basename) and depth < MAX_NESTING_DEPTH:
                    suffix = os.path.splitext(basename)[1] or ".tmp"
                    tmp_fd, tmp_path = tempfile.mkstemp(suffix=suffix)
                    os.close(tmp_fd)
                    try:
                        entry_fh = tar_file.extractfile(member)
                        if entry_fh is not None:
                            streamEntryToFile(entry_fh, tmp_path)
                            yield from walkArchive(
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


def walkArchive(
    archive_path: str,
    virtual_prefix: str,
    depth: int,
    pattern: str,
    job_id: str,
    source_archive_name: str,
    timestamp: datetime,
    compiled_pattern: re.Pattern | None = None,
) -> Iterator[MatchRecord]:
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
            compiled_pattern = reCompile(fnmatch.translate(norm_pattern))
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
        yield from walkZipEntries(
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
        yield from walkTarEntries(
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
