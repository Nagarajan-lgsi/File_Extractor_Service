import logging
import os
from datetime import datetime, timezone

from flask import Flask

from sqlalchemy import insert

from app.config import DB_INSERT_BATCH_SIZE
from app.database import db, dbSession
from app.extractor import walkArchive
from app.models import ExtractedFile, Job

log = logging.getLogger(__name__)


def updateJobStatus(
    job_id: str,
    status: str,
    error: str | None = None,
    match_count: int = 0,
) -> None:
    try:
        with dbSession() as session:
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


def flushMatchBatch(records: list[dict]) -> None:
    with dbSession() as session:
        session.execute(insert(ExtractedFile), records)


def processExtractionJob(
    app: Flask,
    job_id: str,
    archive_path: str,
    source_name: str,
    pattern: str,
) -> None:
    with app.app_context():
        log.info(
            "[job=%s] Starting — source='%s' pattern='%s'",
            job_id,
            source_name,
            pattern,
        )
        updateJobStatus(job_id, "running")

        pending_batch: list[dict] = []
        total_matches: int = 0
        scan_timestamp = datetime.now(timezone.utc)

        try:
            for record in walkArchive(
                archive_path,
                source_name,
                0,
                pattern,
                job_id,
                source_name,
                scan_timestamp,
            ):
                pending_batch.append(record.asDict())
                if len(pending_batch) >= DB_INSERT_BATCH_SIZE:
                    flushMatchBatch(pending_batch)
                    total_matches += len(pending_batch)
                    pending_batch.clear()
                    log.debug(
                        "[job=%s] Batch flushed (running total: %d)",
                        job_id,
                        total_matches,
                    )

            if pending_batch:
                flushMatchBatch(pending_batch)
                total_matches += len(pending_batch)

            log.info("[job=%s] Completed — %d match(es)", job_id, total_matches)
            updateJobStatus(job_id, "completed", match_count=total_matches)

        except Exception as exc:
            log.error("[job=%s] Extraction failed: %s", job_id, exc)
            updateJobStatus(job_id, "failed", error=str(exc))

        finally:
            db.session.remove()
            try:
                os.unlink(archive_path)
            except OSError:
                pass
