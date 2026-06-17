"""Background extraction job runner."""

import logging
import os
from datetime import datetime, timezone

from sqlalchemy import insert

from app.config import DB_INSERT_BATCH_SIZE
from app.database import db_session
from app.extractor import walk_archive
from app.models import ExtractedFile, Job

log = logging.getLogger(__name__)


def update_job_status(
    job_id: str,
    status: str,
    error: str | None = None,
    match_count: int = 0,
) -> None:
    """Persist a job status transition to the database.

    Silently logs errors rather than raising, so a DB failure during
    cleanup does not mask the original extraction error.

    Args:
        job_id: UUID of the job to update.
        status: Target status (pending / running / completed / failed).
        error: Error message for failed jobs; None otherwise.
        match_count: Additional matches to add to the running total.
    """
    try:
        with db_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                log.error("[job=%s] Cannot update status — record not found", job_id)
                return
            job.status = status
            job.error = error
            if status in ("completed", "failed"):
                job.completed_at = datetime.now(timezone.utc)
                job.matches += match_count
    except Exception as exc:
        log.error("[job=%s] Status update to '%s' failed: %s", job_id, status, exc)


def flush_match_batch(records: list[dict]) -> None:
    """Bulk-INSERT a batch of match records in a single DB round-trip.

    Uses SQLAlchemy Core INSERT with a list of dicts for maximum
    throughput — equivalent to psycopg2's ``execute_values``.
    """
    with db_session() as session:
        session.execute(insert(ExtractedFile), records)


def process_extraction_job(
    job_id: str,
    archive_path: str,
    source_name: str,
    pattern: str,
) -> None:
    """Run an extraction job in a background thread.

    CONCURRENCY & BOUNDED RESOURCE USAGE:
    Runs concurrently as a background job submitted to the ThreadPoolExecutor. 
    Memory usage is bounded to O(batch_size) rather than O(total_matches) by flushing 
    matched records to the database in batches of ``DB_INSERT_BATCH_SIZE``.

    RACE CONDITIONS ON SHARED STATE:
    Avoided by keeping execution local to the worker thread and utilizing isolated,
    thread-local database sessions, ensuring threads do not modify shared state.

    CONNECTION POOLING & SAFE DB WRITES:
    Executes database operations using a thread-local session. Uses core bulk inserts 
    (`flush_match_batch`) to perform fast, batched DB writes in a single round-trip.

    CLEANUP OF TEMPORARY FILES:
    The temp file at *archive_path* (which was stored in the OS temp directory) is 
    guaranteed to be deleted inside the ``finally`` block on exit, whether the extraction 
    job completes successfully, fails, or raises an unexpected error.

    Args:
        job_id: UUID of the job record in the database.
        archive_path: Filesystem path to the uploaded archive temp file.
        source_name: Display name of the source archive.
        pattern: Glob pattern to match against virtual file paths.
    """
    log.info(
        "[job=%s] Starting — source='%s' pattern='%s'",
        job_id,
        source_name,
        pattern,
    )
    update_job_status(job_id, "running")

    pending_batch: list[dict] = []
    total_matches: int = 0
    scan_timestamp = datetime.now(timezone.utc)

    try:
        for record in walk_archive(
            archive_path,
            source_name,
            0,
            pattern,
            job_id,
            source_name,
            scan_timestamp,
        ):
            pending_batch.append(record.as_dict())
            if len(pending_batch) >= DB_INSERT_BATCH_SIZE:
                flush_match_batch(pending_batch)
                total_matches += len(pending_batch)
                pending_batch.clear()
                log.debug(
                    "[job=%s] Batch flushed (running total: %d)",
                    job_id,
                    total_matches,
                )

        if pending_batch:
            flush_match_batch(pending_batch)
            total_matches += len(pending_batch)

        log.info("[job=%s] Completed — %d match(es)", job_id, total_matches)
        update_job_status(job_id, "completed", match_count=total_matches)

    except Exception as exc:
        log.error("[job=%s] Extraction failed: %s", job_id, exc)
        update_job_status(job_id, "failed", error=str(exc))

    finally:
        try:
            os.unlink(archive_path)
        except OSError:
            pass
